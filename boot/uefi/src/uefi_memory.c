/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Physical memory map builder/query for boot/uefi (T-M1-07). */
#include "uefi_memory.h"

#include "uefi_mem.h"

static int memory_map_valid(const uefi_memory_map_t *map)
{
    uint32_t index;

    if (map == NULL || map->version != UEFI_MEMORY_MAP_VERSION) {
        return 0;
    }
    if (map->region_count == 0u ||
        map->region_count > RAPHAEL_BOOT_MAX_MEMORY_REGIONS) {
        return 0;
    }
    for (index = 0; index < map->region_count; index++) {
        const raphael_boot_memory_region_t *region = &map->regions[index];

        if (region->size == 0u ||
            region->kind > (uint32_t)RAPHAEL_BOOT_MEMORY_ADT) {
            return 0;
        }
        if ((region->base & ((uint64_t)UEFI_PAGE_SIZE - 1u)) != 0u ||
            (region->size & ((uint64_t)UEFI_PAGE_SIZE - 1u)) != 0u) {
            return 0;
        }
        if (region->size > UINT64_MAX - region->base) {
            return 0;
        }
    }
    return 1;
}

uefi_status_t
uefi_memory_map_build(uefi_memory_map_t *out_map,
                      const raphael_boot_memory_region_t *descriptors,
                      uint32_t descriptor_count)
{
    uefi_memory_map_t temp;
    uint32_t index;
    uint32_t output_count;

    if (out_map == NULL || descriptors == NULL || descriptor_count == 0u) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    if (descriptor_count > RAPHAEL_BOOT_MAX_MEMORY_REGIONS) {
        return UEFI_ERR_CAPACITY;
    }

    uefi_memset(&temp, 0, sizeof temp);
    temp.version = UEFI_MEMORY_MAP_VERSION;
    temp.region_count = descriptor_count;

    for (index = 0; index < descriptor_count; index++) {
        const raphael_boot_memory_region_t *source = &descriptors[index];
        raphael_boot_memory_region_t *slot = &temp.regions[index];
        uint32_t insert;

        if (source->size == 0u ||
            source->kind > (uint32_t)RAPHAEL_BOOT_MEMORY_ADT) {
            return UEFI_ERR_INVALID_ARGUMENT;
        }
        if ((source->base & ((uint64_t)UEFI_PAGE_SIZE - 1u)) != 0u ||
            (source->size & ((uint64_t)UEFI_PAGE_SIZE - 1u)) != 0u) {
            return UEFI_ERR_ALIGNMENT;
        }
        if (source->size > UINT64_MAX - source->base) {
            return UEFI_ERR_OVERFLOW;
        }

        /* Insertion sort by base keeps the result deterministic. */
        insert = index;
        while (insert > 0u &&
               temp.regions[insert - 1u].base > source->base) {
            temp.regions[insert] = temp.regions[insert - 1u];
            insert--;
        }
        slot = &temp.regions[insert];
        slot->base = source->base;
        slot->size = source->size;
        slot->kind = source->kind;
        slot->attributes = source->attributes;
    }

    output_count = 0u;
    for (index = 0; index < descriptor_count; index++) {
        const raphael_boot_memory_region_t current = temp.regions[index];

        if (output_count > 0u) {
            raphael_boot_memory_region_t *previous =
                &temp.regions[output_count - 1u];
            uint64_t previous_end = previous->base + previous->size;

            if (current.base < previous_end) {
                return UEFI_ERR_OVERLAP;
            }
            if (current.base == previous_end &&
                current.kind == previous->kind &&
                current.attributes == previous->attributes) {
                previous->size += current.size;
                continue;
            }
        }
        temp.regions[output_count] = current;
        output_count++;
    }
    temp.region_count = output_count;

    uefi_memcpy(out_map, &temp, sizeof temp);
    return UEFI_OK;
}

uefi_status_t
uefi_memory_map_find_region(const uefi_memory_map_t *map,
                            uint64_t base,
                            uint64_t size,
                            const raphael_boot_memory_region_t **out_region)
{
    uint32_t index;

    if (map == NULL || out_region == NULL || size == 0u) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    if (size > UINT64_MAX - base) {
        return UEFI_ERR_OVERFLOW;
    }
    if (!memory_map_valid(map)) {
        return UEFI_ERR_CORRUPT;
    }
    for (index = 0; index < map->region_count; index++) {
        const raphael_boot_memory_region_t *region = &map->regions[index];

        if (base >= region->base &&
            (base - region->base) <= (region->size - size)) {
            *out_region = region;
            return UEFI_OK;
        }
    }
    return UEFI_ERR_OUT_OF_BOUNDS;
}

uefi_status_t
uefi_memory_map_contract_view(const uefi_memory_map_t *map,
                              raphael_boot_memory_map_t *out_view)
{
    if (map == NULL || out_view == NULL) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    if (!memory_map_valid(map)) {
        return UEFI_ERR_CORRUPT;
    }
    out_view->version = RAPHAEL_BOOT_CONTRACT_VERSION;
    out_view->region_count = map->region_count;
    out_view->regions = map->regions;
    return UEFI_OK;
}
