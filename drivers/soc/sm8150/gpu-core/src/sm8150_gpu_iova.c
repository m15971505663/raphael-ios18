/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Deterministic IOVA interval allocator and thin ArmSmmu4KPaged bridge
 * (T-M3-PRE-07). Pure C11: no MMIO, no TLB operation, no locks, no dynamic
 * allocation and no libc. See include/sm8150_gpu_iova.h for the contract.
 */
#include "sm8150_gpu_iova.h"

#define SM8150_GPU_IOVA_PAGE SM8150_GPU_IOVA_PAGE_BYTES

static void iova_reset(struct sm8150_gpu_iova_alloc *alloc)
{
    alloc->window_start = 0;
    alloc->window_end = 0;
    alloc->align = 0;
    alloc->regions = NULL;
    alloc->capacity = 0;
    alloc->count = 0;
    alloc->used = NULL;
    alloc->used_capacity = 0;
    alloc->used_count = 0;
    alloc->allocated_bytes = 0;
    alloc->ready = false;
}

static void region_copy(struct sm8150_gpu_iova_region *dst,
    const struct sm8150_gpu_iova_region *src)
{
    dst->start = src->start;
    dst->bytes = src->bytes;
}

ArmSmmu4KStatus sm8150_gpu_iova_init(struct sm8150_gpu_iova_alloc *alloc,
    uint64_t window_start, uint64_t window_end, uint64_t align,
    struct sm8150_gpu_iova_region *regions, size_t capacity,
    struct sm8150_gpu_iova_region *used, size_t used_capacity)
{
    if (!alloc) {
        return ArmSmmu4KArgument;
    }
    iova_reset(alloc);
    if (!regions || !used || capacity == 0 || used_capacity == 0 || align == 0 ||
        (align & (align - 1u)) != 0 || (align & (SM8150_GPU_IOVA_PAGE - 1u)) != 0) {
        return ArmSmmu4KArgument;
    }
    if (window_end <= window_start ||
        (window_start & (SM8150_GPU_IOVA_PAGE - 1u)) != 0 ||
        (window_end & (SM8150_GPU_IOVA_PAGE - 1u)) != 0) {
        return ArmSmmu4KBadRange;
    }
    alloc->window_start = window_start;
    alloc->window_end = window_end;
    alloc->align = align;
    alloc->regions = regions;
    alloc->capacity = capacity;
    alloc->count = 1;
    alloc->regions[0].start = window_start;
    alloc->regions[0].bytes = window_end - window_start;
    alloc->used = used;
    alloc->used_capacity = used_capacity;
    alloc->used_count = 0;
    alloc->allocated_bytes = 0;
    alloc->ready = true;
    return ArmSmmu4KSuccess;
}

ArmSmmu4KStatus sm8150_gpu_iova_alloc_range(struct sm8150_gpu_iova_alloc *alloc,
    uint64_t bytes, uint64_t *out_iova)
{
    size_t i;
    size_t new_count;
    uint64_t mask;
    uint64_t aligned;
    uint64_t end;
    uint64_t region_end;
    uint64_t front;
    uint64_t back;

    if (!alloc || !out_iova) {
        return ArmSmmu4KArgument;
    }
    if (!alloc->ready) {
        return ArmSmmu4KStateMismatch;
    }
    if (bytes == 0 || (bytes & (SM8150_GPU_IOVA_PAGE - 1u)) != 0) {
        return ArmSmmu4KArgument;
    }
    if (bytes > alloc->window_end - alloc->window_start) {
        return ArmSmmu4KBadRange;
    }
    mask = alloc->align - 1u;
    for (i = 0; i < alloc->count; i++) {
        uint64_t start = alloc->regions[i].start;
        uint64_t region_bytes = alloc->regions[i].bytes;

        if (start > UINT64_MAX - mask || region_bytes > UINT64_MAX - start) {
            return ArmSmmu4KBadRange;
        }
        aligned = (start + mask) & ~mask;
        region_end = start + region_bytes;
        if (aligned >= region_end) {
            continue;
        }
        if (bytes > UINT64_MAX - aligned) {
            return ArmSmmu4KBadRange;
        }
        end = aligned + bytes;
        if (end > region_end || end > alloc->window_end) {
            continue;
        }
        front = aligned - start;
        back = region_end - end;
        new_count = alloc->count - 1u + (front ? 1u : 0u) + (back ? 1u : 0u);
        if (new_count > alloc->capacity) {
            return ArmSmmu4KCapacity;
        }
        if (alloc->used_count >= alloc->used_capacity) {
            return ArmSmmu4KCapacity;
        }
        alloc->used[alloc->used_count].start = aligned;
        alloc->used[alloc->used_count].bytes = bytes;
        alloc->used_count++;
        if (front && back) {
            size_t j;
            alloc->regions[i].start = start;
            alloc->regions[i].bytes = front;
            for (j = alloc->count; j > i + 1u; j--) {
                region_copy(&alloc->regions[j], &alloc->regions[j - 1u]);
            }
            alloc->regions[i + 1u].start = end;
            alloc->regions[i + 1u].bytes = back;
            alloc->count++;
        } else if (front) {
            alloc->regions[i].bytes = front;
        } else if (back) {
            alloc->regions[i].start = end;
            alloc->regions[i].bytes = back;
        } else {
            size_t j;
            for (j = i + 1u; j < alloc->count; j++) {
                region_copy(&alloc->regions[j - 1u], &alloc->regions[j]);
            }
            alloc->count--;
        }
        alloc->allocated_bytes += bytes;
        *out_iova = aligned;
        return ArmSmmu4KSuccess;
    }
    return ArmSmmu4KCapacity;
}

ArmSmmu4KStatus sm8150_gpu_iova_free_range(struct sm8150_gpu_iova_alloc *alloc,
    uint64_t iova, uint64_t bytes)
{
    size_t i;
    size_t pos;
    size_t at;
    size_t count;
    size_t j;
    uint64_t end;
    bool prev_adjacent;
    bool next_adjacent;

    if (!alloc) {
        return ArmSmmu4KArgument;
    }
    if (!alloc->ready) {
        return ArmSmmu4KStateMismatch;
    }
    if (bytes == 0 || (iova & (SM8150_GPU_IOVA_PAGE - 1u)) != 0 ||
        (bytes & (SM8150_GPU_IOVA_PAGE - 1u)) != 0) {
        return ArmSmmu4KArgument;
    }
    if (iova < alloc->window_start || iova >= alloc->window_end ||
        bytes > UINT64_MAX - iova) {
        return ArmSmmu4KBadRange;
    }
    end = iova + bytes;
    if (end > alloc->window_end) {
        return ArmSmmu4KBadRange;
    }
    pos = alloc->used_count;
    for (i = 0; i < alloc->used_count; i++) {
        if (alloc->used[i].start == iova && alloc->used[i].bytes == bytes) {
            pos = i;
            break;
        }
    }
    if (pos == alloc->used_count) {
        return ArmSmmu4KStateMismatch;
    }
    count = alloc->count;
    at = 0;
    while (at < count && alloc->regions[at].start < iova) {
        at++;
    }
    prev_adjacent = at > 0 && alloc->regions[at - 1u].start + alloc->regions[at - 1u].bytes == iova;
    next_adjacent = at < count && end == alloc->regions[at].start;
    if (prev_adjacent && next_adjacent) {
        alloc->regions[at - 1u].bytes += bytes + alloc->regions[at].bytes;
        for (j = at + 1u; j < count; j++) {
            region_copy(&alloc->regions[j - 1u], &alloc->regions[j]);
        }
        alloc->count = count - 1u;
    } else if (prev_adjacent) {
        alloc->regions[at - 1u].bytes += bytes;
    } else if (next_adjacent) {
        alloc->regions[at].start = iova;
        alloc->regions[at].bytes += bytes;
    } else {
        if (count >= alloc->capacity) {
            return ArmSmmu4KCapacity;
        }
        for (j = count; j > at; j--) {
            region_copy(&alloc->regions[j], &alloc->regions[j - 1u]);
        }
        alloc->regions[at].start = iova;
        alloc->regions[at].bytes = bytes;
        alloc->count = count + 1u;
    }
    for (j = pos + 1u; j < alloc->used_count; j++) {
        region_copy(&alloc->used[j - 1u], &alloc->used[j]);
    }
    alloc->used_count--;
    alloc->allocated_bytes -= bytes;
    return ArmSmmu4KSuccess;
}

uint64_t sm8150_gpu_iova_allocated_bytes(const struct sm8150_gpu_iova_alloc *alloc)
{
    if (!alloc || !alloc->ready) {
        return 0;
    }
    return alloc->allocated_bytes;
}

uint64_t sm8150_gpu_iova_free_bytes(const struct sm8150_gpu_iova_alloc *alloc)
{
    if (!alloc || !alloc->ready) {
        return 0;
    }
    return alloc->window_end - alloc->window_start - alloc->allocated_bytes;
}

size_t sm8150_gpu_iova_free_regions(const struct sm8150_gpu_iova_alloc *alloc)
{
    if (!alloc || !alloc->ready) {
        return 0;
    }
    return alloc->count;
}

bool sm8150_gpu_iova_owns_range(const struct sm8150_gpu_iova_alloc *alloc,
    uint64_t iova, uint64_t bytes)
{
    size_t i;

    if (!alloc || !alloc->ready || bytes == 0) {
        return false;
    }
    for (i = 0; i < alloc->used_count; i++) {
        if (alloc->used[i].start == iova && alloc->used[i].bytes == bytes) {
            return true;
        }
    }
    return false;
}

ArmSmmu4KStatus sm8150_gpu_iova_bridge_init(struct sm8150_gpu_iova_bridge *bridge,
    ArmSmmu4KPagedSpace *space, struct sm8150_gpu_iova_alloc *alloc)
{
    uint64_t space_lo;
    uint64_t space_hi;

    if (!bridge) {
        return ArmSmmu4KArgument;
    }
    bridge->space = NULL;
    bridge->alloc = NULL;
    if (!space || !alloc || !space->prepared || !alloc->ready) {
        return ArmSmmu4KArgument;
    }
    if (space->config.input_bits < 32u || space->config.input_bits > 48u) {
        return ArmSmmu4KArgument;
    }
    if (space->config.iova_start == 0 && space->config.iova_end == 0) {
        space_lo = 0;
        space_hi = UINT64_C(1) << space->config.input_bits;
    } else {
        space_lo = space->config.iova_start;
        space_hi = space->config.iova_end;
    }
    if (alloc->window_start < space_lo || alloc->window_end > space_hi) {
        return ArmSmmu4KBadRange;
    }
    bridge->space = space;
    bridge->alloc = alloc;
    return ArmSmmu4KSuccess;
}

ArmSmmu4KStatus sm8150_gpu_iova_map(struct sm8150_gpu_iova_bridge *bridge,
    uint64_t bytes, const ArmSmmu4KPagedRuns *runs,
    const ArmSmmu4KPagedAttrs *attrs, ArmSmmu4KPagedReservation *reservation,
    uint64_t *out_iova, ArmSmmu4KPagedPlan *plan)
{
    ArmSmmu4KStatus status;
    uint64_t iova = 0;
    size_t need = 0;

    if (!bridge || !bridge->space || !bridge->alloc || !runs || !attrs ||
        !reservation || !out_iova || !plan) {
        return ArmSmmu4KArgument;
    }
    if (reservation->pages != 0 || reservation->head != 0 || reservation->tail != 0) {
        return ArmSmmu4KArgument;
    }
    if (bytes == 0 || (bytes & (SM8150_GPU_IOVA_PAGE - 1u)) != 0) {
        return ArmSmmu4KArgument;
    }
    status = sm8150_gpu_iova_alloc_range(bridge->alloc, bytes, &iova);
    if (status != ArmSmmu4KSuccess) {
        return status;
    }
    status = ArmSmmu4KPagedNeed(bridge->space, iova, bytes, &need);
    if (status != ArmSmmu4KSuccess) {
        (void)sm8150_gpu_iova_free_range(bridge->alloc, iova, bytes);
        return status;
    }
    status = ArmSmmu4KPagedReserve(bridge->space, need, reservation);
    if (status != ArmSmmu4KSuccess) {
        ArmSmmu4KPagedCancel(bridge->space, reservation);
        (void)sm8150_gpu_iova_free_range(bridge->alloc, iova, bytes);
        return status;
    }
    status = ArmSmmu4KPagedMap(bridge->space, reservation, iova, bytes, runs, attrs, plan);
    if (status != ArmSmmu4KSuccess) {
        (void)sm8150_gpu_iova_free_range(bridge->alloc, iova, bytes);
        ArmSmmu4KPagedCancel(bridge->space, reservation);
        return status;
    }
    ArmSmmu4KPagedCancel(bridge->space, reservation);
    *out_iova = iova;
    return ArmSmmu4KSuccess;
}

ArmSmmu4KStatus sm8150_gpu_iova_unmap(struct sm8150_gpu_iova_bridge *bridge,
    uint64_t iova, uint64_t bytes, const ArmSmmu4KPagedAttrs *expect,
    uint64_t *retired, size_t capacity, ArmSmmu4KPagedPlan *plan)
{
    ArmSmmu4KStatus status;

    if (!bridge || !bridge->space || !bridge->alloc || !plan) {
        return ArmSmmu4KArgument;
    }
    status = ArmSmmu4KPagedUnmap(bridge->space, iova, bytes, expect, retired, capacity, plan);
    if (status == ArmSmmu4KSuccess)
        (void)sm8150_gpu_iova_free_range(bridge->alloc, iova, bytes);
    return status;
}
