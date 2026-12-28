/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal physical memory map builder/query for boot/uefi (T-M1-07).
 *
 * Regions use the shared raphael_boot_memory_region_t layout so the map can
 * later be handed to boot/menu and boot/darwin without translation. The
 * builder validates page alignment, overflow and overlap, sorts by base and
 * merges adjacent regions with identical kind/attributes.
 */
#ifndef UEFI_MEMORY_H
#define UEFI_MEMORY_H

#include "raphael_boot_contract.h"
#include "uefi_types.h"

#ifdef __cplusplus
extern "C" {
#endif

/*
 * UEFI 2.10 defines EFI_PAGE_SIZE as 4 KiB; physical memory map descriptors
 * describe page-granular ranges. This is an environment ABI constant, not a
 * board hardware value.
 */
#define UEFI_PAGE_SIZE 4096u
#define UEFI_MEMORY_MAP_VERSION RAPHAEL_BOOT_CONTRACT_VERSION

typedef struct uefi_memory_map {
    uint32_t version;
    uint32_t region_count;
    raphael_boot_memory_region_t regions[RAPHAEL_BOOT_MAX_MEMORY_REGIONS];
} uefi_memory_map_t;

/*
 * Build a sorted/merged memory map from descriptor_count descriptors.
 * Validation:
 *   - descriptor_count in [1, RAPHAEL_BOOT_MAX_MEMORY_REGIONS]
 *     (0/NULL -> INVALID_ARGUMENT, too many -> CAPACITY);
 *   - each size > 0 and kind <= RAPHAEL_BOOT_MEMORY_ADT (INVALID_ARGUMENT);
 *   - base and size page-aligned to UEFI_PAGE_SIZE (ALIGNMENT);
 *   - base + size must not overflow 64 bits (OVERFLOW);
 *   - overlapping ranges rejected (OVERLAP);
 *   - adjacent ranges with identical kind+attributes merged.
 * On failure *out_map is left untouched.
 */
uefi_status_t
uefi_memory_map_build(uefi_memory_map_t *out_map,
                      const raphael_boot_memory_region_t *descriptors,
                      uint32_t descriptor_count);

/*
 * Find the region completely containing [base, base + size).
 * size must be non-zero and base + size must not overflow. On success
 * *out_region points into map->regions; on failure *out_region is untouched.
 */
uefi_status_t
uefi_memory_map_find_region(const uefi_memory_map_t *map,
                            uint64_t base,
                            uint64_t size,
                            const raphael_boot_memory_region_t **out_region);

/*
 * Produce the shared contract view (version/region_count/regions pointer) of a
 * validated map. On failure *out_view is untouched.
 */
uefi_status_t uefi_memory_map_contract_view(const uefi_memory_map_t *map,
                                            raphael_boot_memory_map_t *out_view);

#ifdef __cplusplus
}
#endif

#endif /* UEFI_MEMORY_H */
