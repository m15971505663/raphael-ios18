/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * SM8150 SMMUv2 MMIO/TLBI/TLBSYNC backend core (T-M3-01, debug-only).
 *
 * Pure C11 register-sequencing logic for the SM8150 (Adreno 640) SMMU behind
 * the ArmSmmu4KPaged bridge. Every hardware access goes through the injected
 * struct sm8150_smmu_io function pointers: this module never dereferences an
 * absolute MMIO address, never hardcodes a physical base, never touches the
 * boot/daily configuration and calls no libc function, so the kernel link
 * sees zero external undefined symbols.
 *
 * Register offsets are the ARM SMMUv2 architecture register layout (ARM IHI
 * 0062 context-bank and global register space), cross-checked against the
 * mechanism reference read for the master dispatch
 * (../onepluspad-2pro-macos/drivers/common/smmu/SmmuIdentity.h). The offsets
 * are architecture facts; SM8150 physical base addresses, bank counts and
 * page counts stay caller-supplied contract parameters.
 *
 * Sync primitive contract (like the reference identitySync):
 *   write(invalidate, 0xffffffff) -> write(sync, 0xffffffff) -> poll
 *   status bit 0 (TLBSYNC busy) at most max_polls times; still busy means
 *   SM8150_SMMU_ERR_TIMEOUT (never an infinite loop, never fake success).
 *
 * Unmap ordering contract with ArmSmmu4KPaged
 * (Unmap -> TLBI/TLBSYNC -> Release): the bridge unmaps through the
 * sm8150_gpu_iova bridge (ArmSmmu4KPagedUnmap leaves cleared, empty tables
 * unlinked), then runs the injected TLBI/TLBSYNC window, and calls
 * ArmSmmu4KPagedRelease only after the sync completed. A sync timeout skips
 * Release: the retired table pages stay pending (ArmSmmu4KPaged contract:
 * Release only after their TLBSYNC completed) and the caller may retry.
 *
 * Serialization: every function expects the caller to hold the space lock;
 * this module adds no lock of its own.
 */
#ifndef RAPHAEL_SM8150_SMMU_BACKEND_H
#define RAPHAEL_SM8150_SMMU_BACKEND_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "sm8150_gpu_iova.h"

#ifdef __cplusplus
extern "C" {
#endif

#define SM8150_SMMU_PAGE_BYTES UINT32_C(4096)

/*
 * Context bank register block, relative to cb_base = (pages + bank) * 4096
 * (ARM SMMUv2 context bank layout; SMMU register pages precede the banks).
 */
#define SM8150_SMMU_CB_SCTLR UINT32_C(0x0000)        /* SCTLR: bit 0 = M (enable) */
#define SM8150_SMMU_CB_TCR2 UINT32_C(0x0010)
#define SM8150_SMMU_CB_TTBR0 UINT32_C(0x0020)        /* TTBR0 low 32 bits */
#define SM8150_SMMU_CB_TTBR0_HI UINT32_C(0x0024)     /* TTBR0 high word: bits 31:16 ASID */
#define SM8150_SMMU_CB_TTBR1 UINT32_C(0x0028)
#define SM8150_SMMU_CB_TTBR1_HI UINT32_C(0x002c)     /* TTBR1 high word: bits 31:16 ASID */
#define SM8150_SMMU_CB_TCR UINT32_C(0x0030)
#define SM8150_SMMU_CB_CONTEXTIDR UINT32_C(0x0034)
#define SM8150_SMMU_CB_MAIR0 UINT32_C(0x0038)
#define SM8150_SMMU_CB_MAIR1 UINT32_C(0x003c)
#define SM8150_SMMU_CB_FSR UINT32_C(0x0058)
#define SM8150_SMMU_CB_FAR UINT32_C(0x0060)
#define SM8150_SMMU_CB_FSYNR0 UINT32_C(0x0068)
#define SM8150_SMMU_CB_TLBIALL UINT32_C(0x0618)      /* invalidate all TLB entries of the bank */
#define SM8150_SMMU_CB_TLBSYNC UINT32_C(0x07f0)      /* synchronize TLBI operations */
#define SM8150_SMMU_CB_TLBSTATUS UINT32_C(0x07f4)    /* bit 0 = SACTIVE (sync in progress) */

/*
 * Global register space offsets (ARM SMMUv2 global TLB invalidate/sync/status,
 * used when the caller drives the global window instead of a context bank).
 */
#define SM8150_SMMU_GLB_TLBIALL UINT32_C(0x0068)
#define SM8150_SMMU_GLB_TLBSYNC UINT32_C(0x0070)
#define SM8150_SMMU_GLB_TLBSTATUS UINT32_C(0x0074)

/* Global stream-match registers (relative to the SMMU region base). */
#define SM8150_SMMU_SMR_OFFSET(bank) (UINT32_C(0x0800) + UINT32_C(4) * (bank))
#define SM8150_SMMU_S2CR_OFFSET(bank) (UINT32_C(0x0c00) + UINT32_C(4) * (bank))
/* CBAR: bits 17:16 hold the context bank stage type (0 = stage-1 disabled). */
#define SM8150_SMMU_CBAR_OFFSET(bank) (UINT32_C(0x1000) + UINT32_C(4) * (bank))

_Static_assert(SM8150_SMMU_CB_TLBIALL == UINT32_C(0x618),
    "SMMUv2 context bank TLBIALL offset");
_Static_assert(SM8150_SMMU_CB_TLBSYNC == UINT32_C(0x7f0),
    "SMMUv2 context bank TLBSYNC offset");
_Static_assert(SM8150_SMMU_CB_TLBSTATUS == UINT32_C(0x7f4),
    "SMMUv2 context bank TLBSTATUS offset");
_Static_assert(SM8150_SMMU_CB_TTBR0 == UINT32_C(0x20) &&
        SM8150_SMMU_CB_TTBR0_HI == UINT32_C(0x24) &&
        SM8150_SMMU_CB_TTBR1 == UINT32_C(0x28) &&
        SM8150_SMMU_CB_TTBR1_HI == UINT32_C(0x2c),
    "SMMUv2 context bank TTBR offsets");
_Static_assert(SM8150_SMMU_GLB_TLBIALL == UINT32_C(0x68) &&
        SM8150_SMMU_GLB_TLBSYNC == UINT32_C(0x70) &&
        SM8150_SMMU_GLB_TLBSTATUS == UINT32_C(0x74),
    "SMMUv2 global TLBI/sync/status offsets");

/* Defensive scan bound so a bogus banks value cannot spin forever. */
#define SM8150_SMMU_BANKS_MAX UINT32_C(4096)
#define SM8150_SMMU_ASID_MAX UINT32_C(0xffff)
#define SM8150_SMMU_TLBI_VALUE UINT32_C(0xffffffff)
#define SM8150_SMMU_TLBSTATUS_BUSY UINT32_C(0x1)

typedef enum {
    SM8150_SMMU_OK = 0,
    SM8150_SMMU_ERR_ARGUMENT,      /* null callback/pointer or out-of-range input */
    SM8150_SMMU_ERR_OVERFLOW,      /* offset arithmetic would overflow uint32 */
    SM8150_SMMU_ERR_TIMEOUT,       /* max_polls exhausted with TLBSTATUS busy */
    SM8150_SMMU_ERR_BANK_DISABLED, /* context bank TLBI requested with SCTLR.M clear */
    SM8150_SMMU_ERR_ASID_CONFLICT, /* the claimed ASID is live in another active bank */
    SM8150_SMMU_ERR_UNMAP,         /* the bridge's ArmSmmu4KPagedUnmap failed */
} sm8150_smmu_status;

/*
 * Injected MMIO accessor pair. read32/write32 receive byte offsets relative
 * to the caller's SMMU region base; this module never computes an absolute
 * address. Both pointers are mandatory and checked for NULL.
 */
struct sm8150_smmu_io {
    void *ctx;
    uint32_t (*read32)(void *ctx, uint32_t offset);
    void (*write32)(void *ctx, uint32_t offset, uint32_t value);
};

/*
 * Context bank base offset (pages + bank) * 4096 with overflow checks.
 * Returns false (and leaves *out_base untouched) on overflow or null output.
 */
bool sm8150_smmu_cb_base_offset(uint32_t pages, uint32_t bank, uint32_t *out_base);

/*
 * Scan all context banks except skip_bank for a live ASID, following the
 * reference SmmuAsid mechanism: a bank only counts as active when
 * SCTLR.M (bit 0) is set and CBAR stage type (bits 17:16) is non-zero; the
 * TTBR words of inactive banks are never read. Active banks match when the
 * high 16 bits of TTBR0_HI or TTBR1_HI equal asid. Sets *out_in_use and
 * returns OK; argument/geometry problems return an error and leave
 * *out_in_use false. banks must be in 1..SM8150_SMMU_BANKS_MAX, pages >= 1,
 * skip_bank < banks, asid <= SM8150_SMMU_ASID_MAX.
 */
sm8150_smmu_status sm8150_smmu_as_id_in_use(const struct sm8150_smmu_io *io,
    uint32_t pages, uint32_t banks, uint32_t skip_bank, uint32_t asid,
    bool *out_in_use);

/* as_id_in_use expressed as a claim check: ASID_CONFLICT when live elsewhere. */
sm8150_smmu_status sm8150_smmu_context_bank_claim_asid(const struct sm8150_smmu_io *io,
    uint32_t pages, uint32_t banks, uint32_t skip_bank, uint32_t asid);

/*
 * Generic TLB invalidate + sync primitive: writes 0xffffffff to
 * invalidate_offset, then to sync_offset (in that order), then polls
 * status_offset bit 0 at most max_polls times. OK when the bit clears,
 * ERR_TIMEOUT when it is still set after max_polls polls (max_polls >= 1).
 */
sm8150_smmu_status sm8150_smmu_tlbi_sync(const struct sm8150_smmu_io *io,
    uint32_t invalidate_offset, uint32_t sync_offset, uint32_t status_offset,
    uint32_t max_polls);

/*
 * Context bank invalidate: runs the sync primitive over the bank-relative
 * TLBIALL/TLBSYNC/TLBSTATUS window (0x618/0x7f0/0x7f4). cb_base must be a
 * non-zero 4096 multiple.
 */
sm8150_smmu_status sm8150_smmu_context_bank_invalidate(const struct sm8150_smmu_io *io,
    uint32_t cb_base, uint32_t max_polls);

/*
 * Program a context bank TTBR0 and invalidate the bank's TLB: writes the low
 * 32 bits of ttbr_phys to TTBR0, (ttbr_phys >> 32) | (asid << 16) to
 * TTBR0_HI, then runs the context bank TLBI + TLBSYNC. ttbr_phys must be
 * 4096 aligned and asid <= 0xffff; a sync timeout propagates ERR_TIMEOUT.
 */
sm8150_smmu_status sm8150_smmu_context_bank_configure_ttbr(const struct sm8150_smmu_io *io,
    uint32_t cb_base, uint64_t ttbr_phys, uint32_t asid, uint32_t max_polls);

/* Optional bridge event trace (host contract tests; NULL disables). */
typedef enum {
    SM8150_SMMU_EVENT_UNMAP = 0, /* ArmSmmu4KPagedUnmap via the IOVA bridge succeeded */
    SM8150_SMMU_EVENT_RELEASE,   /* ArmSmmu4KPagedRelease is being called */
} sm8150_smmu_event;

struct sm8150_smmu_bridge {
    /* Bound IOVA bridge: initialized ArmSmmu4KPagedSpace + allocator. */
    struct sm8150_gpu_iova_bridge *iova;
    struct sm8150_smmu_io io;
    void (*trace)(void *trace_ctx, sm8150_smmu_event event); /* optional */
    void *trace_ctx;
};

typedef enum {
    SM8150_SMMU_BRIDGE_SYNC_CONTEXT_BANK = 0, /* cb_base + 0x618/0x7f0/0x7f4 */
    SM8150_SMMU_BRIDGE_SYNC_GLOBAL,           /* 0x68/0x70/0x74 */
} sm8150_smmu_bridge_sync;

/*
 * Unmap -> TLBI/TLBSYNC -> Release in the exact ArmSmmu4KPaged order:
 *  1. sm8150_gpu_iova_unmap (ArmSmmu4KPagedUnmap + IOVA release); failure
 *     returns SM8150_SMMU_ERR_UNMAP and touches no SMMU register.
 *  2. The sync window from `mode` (context bank: requires SCTLR.M set at
 *     cb_base, else SM8150_SMMU_ERR_BANK_DISABLED; global: 0x68/0x70/0x74).
 *  3. Only after the sync returned OK: ArmSmmu4KPagedRelease for the
 *     plan->retired table pages. A sync timeout skips Release and returns
 *     SM8150_SMMU_ERR_TIMEOUT (retired pages stay pending for a retry).
 * cb_base is ignored in global mode (pass 0). max_polls >= 1.
 */
sm8150_smmu_status sm8150_smmu_bridge_unmap_and_release(
    const struct sm8150_smmu_bridge *bridge, uint32_t cb_base,
    sm8150_smmu_bridge_sync mode, uint32_t max_polls,
    uint64_t iova, uint64_t bytes, const ArmSmmu4KPagedAttrs *expect,
    uint64_t *retired, size_t capacity, ArmSmmu4KPagedPlan *plan);

#ifdef __cplusplus
}
#endif

#endif
