/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * SM8150 SMMUv2 MMIO/TLBI/TLBSYNC backend core implementation (T-M3-01,
 * debug-only). See sm8150_smmu_backend.h for the register-offset provenance
 * (ARM SMMUv2 / IHI 0062, cross-checked against the read-only mechanism
 * reference), the sync primitive contract and the bridge ordering contract.
 *
 * Freestanding C11: no libc call, no absolute address, no allocation; all
 * MMIO flows through the injected struct sm8150_smmu_io pointers. Every
 * function checks its arguments so a bogus caller can neither loop forever
 * nor read registers outside the intended window.
 */
#include "sm8150_smmu_backend.h"

bool sm8150_smmu_cb_base_offset(uint32_t pages, uint32_t bank, uint32_t *out_base)
{
    uint32_t index;

    if (!out_base) {
        return false;
    }
    if (pages > UINT32_MAX - bank) {
        return false;
    }
    index = pages + bank;
    if (index > UINT32_MAX / SM8150_SMMU_PAGE_BYTES) {
        return false;
    }
    *out_base = index * SM8150_SMMU_PAGE_BYTES;
    return true;
}

sm8150_smmu_status sm8150_smmu_as_id_in_use(const struct sm8150_smmu_io *io,
    uint32_t pages, uint32_t banks, uint32_t skip_bank, uint32_t asid,
    bool *out_in_use)
{
    uint32_t bank;

    if (!io || !io->read32 || !out_in_use) {
        return SM8150_SMMU_ERR_ARGUMENT;
    }
    if (pages == 0u || banks == 0u || banks > SM8150_SMMU_BANKS_MAX) {
        return SM8150_SMMU_ERR_ARGUMENT;
    }
    if (skip_bank >= banks || asid > SM8150_SMMU_ASID_MAX) {
        return SM8150_SMMU_ERR_ARGUMENT;
    }
    *out_in_use = false;
    for (bank = 0u; bank < banks; ++bank) {
        uint32_t cb_base = 0u;
        uint32_t sctlr;
        uint32_t cbar;
        uint32_t ttbr0_hi;
        uint32_t ttbr1_hi;

        if (bank == skip_bank) {
            continue;
        }
        if (!sm8150_smmu_cb_base_offset(pages, bank, &cb_base)) {
            return SM8150_SMMU_ERR_OVERFLOW;
        }
        sctlr = io->read32(io->ctx, cb_base + SM8150_SMMU_CB_SCTLR);
        cbar = io->read32(io->ctx, SM8150_SMMU_CBAR_OFFSET(bank));
        /*
         * Active stage-1 bank only (SmmuAsid mechanism): SCTLR.M (bit 0) set
         * and CBAR.TYPE (bits 17:16) non-zero. Inactive banks are skipped
         * without touching their TTBR words.
         */
        if ((sctlr & 1u) == 0u || ((cbar >> 16) & 3u) == 0u) {
            continue;
        }
        ttbr0_hi = io->read32(io->ctx, cb_base + SM8150_SMMU_CB_TTBR0_HI);
        ttbr1_hi = io->read32(io->ctx, cb_base + SM8150_SMMU_CB_TTBR1_HI);
        if ((ttbr0_hi >> 16) == asid || (ttbr1_hi >> 16) == asid) {
            *out_in_use = true;
            return SM8150_SMMU_OK;
        }
    }
    return SM8150_SMMU_OK;
}

sm8150_smmu_status sm8150_smmu_context_bank_claim_asid(const struct sm8150_smmu_io *io,
    uint32_t pages, uint32_t banks, uint32_t skip_bank, uint32_t asid)
{
    bool in_use = false;
    sm8150_smmu_status status =
        sm8150_smmu_as_id_in_use(io, pages, banks, skip_bank, asid, &in_use);

    if (status != SM8150_SMMU_OK) {
        return status;
    }
    return in_use ? SM8150_SMMU_ERR_ASID_CONFLICT : SM8150_SMMU_OK;
}

sm8150_smmu_status sm8150_smmu_tlbi_sync(const struct sm8150_smmu_io *io,
    uint32_t invalidate_offset, uint32_t sync_offset, uint32_t status_offset,
    uint32_t max_polls)
{
    uint32_t poll;

    if (!io || !io->read32 || !io->write32) {
        return SM8150_SMMU_ERR_ARGUMENT;
    }
    if (max_polls == 0u) {
        return SM8150_SMMU_ERR_ARGUMENT;
    }
    /* Fixed order (SmmuIdentity identitySync contract): invalidate, then sync. */
    io->write32(io->ctx, invalidate_offset, SM8150_SMMU_TLBI_VALUE);
    io->write32(io->ctx, sync_offset, SM8150_SMMU_TLBI_VALUE);
    for (poll = 0u; poll < max_polls; ++poll) {
        if ((io->read32(io->ctx, status_offset) & SM8150_SMMU_TLBSTATUS_BUSY) == 0u) {
            return SM8150_SMMU_OK;
        }
    }
    return SM8150_SMMU_ERR_TIMEOUT;
}

sm8150_smmu_status sm8150_smmu_context_bank_invalidate(const struct sm8150_smmu_io *io,
    uint32_t cb_base, uint32_t max_polls)
{
    if (!io) {
        return SM8150_SMMU_ERR_ARGUMENT;
    }
    if (cb_base == 0u || (cb_base % SM8150_SMMU_PAGE_BYTES) != 0u) {
        return SM8150_SMMU_ERR_ARGUMENT;
    }
    return sm8150_smmu_tlbi_sync(io, cb_base + SM8150_SMMU_CB_TLBIALL,
        cb_base + SM8150_SMMU_CB_TLBSYNC, cb_base + SM8150_SMMU_CB_TLBSTATUS,
        max_polls);
}

sm8150_smmu_status sm8150_smmu_context_bank_configure_ttbr(const struct sm8150_smmu_io *io,
    uint32_t cb_base, uint64_t ttbr_phys, uint32_t asid, uint32_t max_polls)
{
    if (!io || !io->write32) {
        return SM8150_SMMU_ERR_ARGUMENT;
    }
    if (cb_base == 0u || (cb_base % SM8150_SMMU_PAGE_BYTES) != 0u) {
        return SM8150_SMMU_ERR_ARGUMENT;
    }
    if ((ttbr_phys % SM8150_SMMU_PAGE_BYTES) != 0u) {
        return SM8150_SMMU_ERR_ARGUMENT;
    }
    if (asid > SM8150_SMMU_ASID_MAX) {
        return SM8150_SMMU_ERR_ARGUMENT;
    }
    io->write32(io->ctx, cb_base + SM8150_SMMU_CB_TTBR0,
        (uint32_t)(ttbr_phys & UINT32_C(0xffffffff)));
    /* TTBR0 high word: table address bits 63:32 with ASID in bits 31:16. */
    io->write32(io->ctx, cb_base + SM8150_SMMU_CB_TTBR0_HI,
        (uint32_t)(ttbr_phys >> 32) | (asid << 16));
    return sm8150_smmu_context_bank_invalidate(io, cb_base, max_polls);
}

sm8150_smmu_status sm8150_smmu_bridge_unmap_and_release(
    const struct sm8150_smmu_bridge *bridge, uint32_t cb_base,
    sm8150_smmu_bridge_sync mode, uint32_t max_polls,
    uint64_t iova, uint64_t bytes, const ArmSmmu4KPagedAttrs *expect,
    uint64_t *retired, size_t capacity, ArmSmmu4KPagedPlan *plan)
{
    sm8150_smmu_status sync;
    uint32_t invalidate_offset;
    uint32_t sync_offset;
    uint32_t status_offset;

    if (!bridge || !bridge->iova || !bridge->iova->space || !bridge->iova->alloc ||
        !bridge->io.read32 || !bridge->io.write32 || !retired || !plan ||
        max_polls == 0u) {
        return SM8150_SMMU_ERR_ARGUMENT;
    }
    if (mode == SM8150_SMMU_BRIDGE_SYNC_CONTEXT_BANK) {
        /* A context-bank sync against a disabled bank is a caller bug. */
        if (cb_base == 0u || (cb_base % SM8150_SMMU_PAGE_BYTES) != 0u ||
            (bridge->io.read32(bridge->io.ctx, cb_base + SM8150_SMMU_CB_SCTLR) & 1u) == 0u) {
            return SM8150_SMMU_ERR_BANK_DISABLED;
        }
        invalidate_offset = cb_base + SM8150_SMMU_CB_TLBIALL;
        sync_offset = cb_base + SM8150_SMMU_CB_TLBSYNC;
        status_offset = cb_base + SM8150_SMMU_CB_TLBSTATUS;
    } else if (mode == SM8150_SMMU_BRIDGE_SYNC_GLOBAL) {
        invalidate_offset = SM8150_SMMU_GLB_TLBIALL;
        sync_offset = SM8150_SMMU_GLB_TLBSYNC;
        status_offset = SM8150_SMMU_GLB_TLBSTATUS;
    } else {
        return SM8150_SMMU_ERR_ARGUMENT;
    }
    if (sm8150_gpu_iova_unmap(bridge->iova, iova, bytes, expect, retired, capacity,
            plan) != ArmSmmu4KSuccess) {
        return SM8150_SMMU_ERR_UNMAP;
    }
    if (bridge->trace) {
        bridge->trace(bridge->trace_ctx, SM8150_SMMU_EVENT_UNMAP);
    }
    sync = sm8150_smmu_tlbi_sync(&bridge->io, invalidate_offset, sync_offset,
        status_offset, max_polls);
    if (sync != SM8150_SMMU_OK) {
        /* Skip Release: the retired pages wait for a completed TLBSYNC. */
        return sync;
    }
    ArmSmmu4KPagedRelease(bridge->iova->space, retired, plan->retired);
    if (bridge->trace) {
        bridge->trace(bridge->trace_ctx, SM8150_SMMU_EVENT_RELEASE);
    }
    return SM8150_SMMU_OK;
}
