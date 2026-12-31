/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Deterministic IOVA interval allocator and thin ArmSmmu4KPaged bridge for
 * the SM8150/Adreno 640 GPU core (ADR-0004 B1, T-M3-PRE-07).
 *
 * Pure C11 logic: no MMIO, no TLB/TLBSYNC instruction, no locks, no dynamic
 * allocation and no libc calls. All storage is caller-provided:
 *   - struct sm8150_gpu_iova_alloc holds the window, alignment, the
 *     caller-supplied free-region array and the caller-supplied allocated-
 *     record array used for exact-match release;
 *   - struct sm8150_gpu_iova_bridge binds an initialized
 *     ArmSmmu4KPagedSpace to that allocator.
 *
 * The window bounds, alignment, capacity and all attribute values are
 * contract parameters, not SM8150 hardware constants. Hardware IOVA windows,
 * SMMU MMIO/TLBI/TLBSYNC sequencing and page lifetime policy are follow-up
 * tasks and are intentionally absent here.
 *
 * Serialization: like ArmSmmu4KPaged, every function expects the caller to
 * hold the space lock (this module adds no lock of its own).
 *
 * Map/unmap ordering:
 *   - sm8150_gpu_iova_map() validates arguments, allocates an IOVA first-fit
 *     from the bridge allocator, asks ArmSmmu4KPagedNeed(), reserves exactly
 *     that many table pages into the caller's zero-initialized reservation,
 *     commits with ArmSmmu4KPagedMap(), and cancels any leftover reservation
 *     pages on both success and failure. Any failure after the IOVA
 *     allocation releases that IOVA back to the allocator.
 *   - sm8150_gpu_iova_unmap() forwards to ArmSmmu4KPagedUnmap() and returns
 *     the exact IOVA range to the allocator only when the unmap succeeded.
 *     It never calls ArmSmmu4KPagedRelease(). The real hardware sequence is:
 *     Unmap (leaves cleared, empty tables unlinked) -> caller TLBI according
 *     to plan.kind (Pages or Asid, including plan.walk/plan.rolled_back) ->
 *     caller TLBSYNC -> ArmSmmu4KPagedRelease(space, retired, plan.retired).
 */
#ifndef RAPHAEL_SM8150_GPU_IOVA_H
#define RAPHAEL_SM8150_GPU_IOVA_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "ArmSmmu4KPaged.h"

#ifdef __cplusplus
extern "C" {
#endif

#define SM8150_GPU_IOVA_PAGE_BYTES UINT64_C(4096)

/* One free interval or one exact allocated record [start, start + bytes). */
struct sm8150_gpu_iova_region {
    uint64_t start;
    uint64_t bytes;
};

/* Caller zero-initializes before sm8150_gpu_iova_init(). */
struct sm8150_gpu_iova_alloc {
    uint64_t window_start;
    uint64_t window_end;
    uint64_t align;
    struct sm8150_gpu_iova_region *regions;
    size_t capacity;
    size_t count;
    struct sm8150_gpu_iova_region *used;
    size_t used_capacity;
    size_t used_count;
    uint64_t allocated_bytes;
    bool ready;
};

struct sm8150_gpu_iova_bridge {
    ArmSmmu4KPagedSpace *space;
    struct sm8150_gpu_iova_alloc *alloc;
};

/*
 * Initialize the allocator over [window_start, window_end).
 * Requirements: window_end > window_start, both 4096 aligned; align nonzero,
 * power of two and a multiple of 4096; regions/used non-null; capacity >= 1
 * and used_capacity >= 1. On any failure the context is left not-ready
 * (ready == false) and no array is modified.
 */
ArmSmmu4KStatus sm8150_gpu_iova_init(struct sm8150_gpu_iova_alloc *alloc,
    uint64_t window_start, uint64_t window_end, uint64_t align,
    struct sm8150_gpu_iova_region *regions, size_t capacity,
    struct sm8150_gpu_iova_region *used, size_t used_capacity);

/*
 * First-fit allocation of bytes (nonzero, 4096 aligned) at the lowest
 * align_up(free.start, align) address that fits. Returns ArmSmmu4KArgument for
 * bad arguments, ArmSmmu4KBadRange for arithmetic overflow or a request
 * larger than the window, ArmSmmu4KCapacity when no free region fits or the
 * free/used arrays are full, ArmSmmu4KStateMismatch when not initialized.
 * On failure neither the free array nor the used array changes.
 */
ArmSmmu4KStatus sm8150_gpu_iova_alloc_range(struct sm8150_gpu_iova_alloc *alloc,
    uint64_t bytes, uint64_t *out_iova);

/*
 * Exact-match release of [iova, iova + bytes). Partial ranges, duplicates and
 * unknown ranges return ArmSmmu4KStateMismatch and leave the state unchanged.
 * The released range is merged with adjacent free regions immediately.
 */
ArmSmmu4KStatus sm8150_gpu_iova_free_range(struct sm8150_gpu_iova_alloc *alloc,
    uint64_t iova, uint64_t bytes);

uint64_t sm8150_gpu_iova_allocated_bytes(const struct sm8150_gpu_iova_alloc *alloc);
uint64_t sm8150_gpu_iova_free_bytes(const struct sm8150_gpu_iova_alloc *alloc);
size_t sm8150_gpu_iova_free_regions(const struct sm8150_gpu_iova_alloc *alloc);
/* True only when [iova, iova + bytes) is an exact live allocation record. */
bool sm8150_gpu_iova_owns_range(const struct sm8150_gpu_iova_alloc *alloc,
    uint64_t iova, uint64_t bytes);

/*
 * Bind an initialized ArmSmmu4KPagedSpace and an initialized allocator. The
 * allocator window must lie inside the space's mapping range (config
 * iova_start..iova_end, or [0, 1 << input_bits) when both are zero).
 */
ArmSmmu4KStatus sm8150_gpu_iova_bridge_init(struct sm8150_gpu_iova_bridge *bridge,
    ArmSmmu4KPagedSpace *space, struct sm8150_gpu_iova_alloc *alloc);

/*
 * Map bytes at the first-fit IOVA from the bridge allocator.
 * reservation must point to caller-provided zero-initialized storage and is
 * left empty (pages == 0) on return in every path. On success *out_iova is the
 * allocated IOVA and *plan is the ArmSmmu4KPagedMap plan (normally None).
 * On failure the IOVA is returned to the allocator, leftover reservation pages
 * are cancelled back to the page hooks, and the table core is left consistent
 * (per ArmSmmu4KPagedMap rollback semantics).
 */
ArmSmmu4KStatus sm8150_gpu_iova_map(struct sm8150_gpu_iova_bridge *bridge,
    uint64_t bytes, const ArmSmmu4KPagedRuns *runs,
    const ArmSmmu4KPagedAttrs *attrs, ArmSmmu4KPagedReservation *reservation,
    uint64_t *out_iova, ArmSmmu4KPagedPlan *plan);

/*
 * Unmap an exactly mapped range through ArmSmmu4KPagedUnmap(). The IOVA range
 * is returned to the allocator only on ArmSmmu4KSuccess. Never calls
 * ArmSmmu4KPagedRelease(); the caller must complete the hardware TLBI +
 * TLBSYNC implied by plan, then call ArmSmmu4KPagedRelease().
 */
ArmSmmu4KStatus sm8150_gpu_iova_unmap(struct sm8150_gpu_iova_bridge *bridge,
    uint64_t iova, uint64_t bytes, const ArmSmmu4KPagedAttrs *expect,
    uint64_t *retired, size_t capacity, ArmSmmu4KPagedPlan *plan);

#ifdef __cplusplus
}
#endif

#endif
