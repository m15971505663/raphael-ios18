/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Pure freestanding stage0 payload parsing/handoff logic (T-M1-06).
 *
 * No libc calls, allocation, hardware access, timing or retries. All payload
 * fields are read with explicit little-endian byte loads so the parser never
 * trusts alignment, padding or unvalidated lengths; every declared length is
 * checked against payload_size before any bytes beyond the header are read.
 */
#include "stage0.h"

#define STAGE0_PAYLOAD_HEADER_SIZE ((uint64_t)sizeof(raphael_stage0_payload_header_t))
#define STAGE0_REGION_SIZE ((uint64_t)sizeof(raphael_boot_memory_region_t))
#define STAGE0_ALIGN_MASK ((uintptr_t)(RAPHAEL_BOOT_HANDOFF_ALIGN - 1u))

static uint16_t stage0_load_u16(const uint8_t *bytes)
{
    return (uint16_t)((uint16_t)bytes[0] | ((uint16_t)bytes[1] << 8));
}

static uint32_t stage0_load_u32(const uint8_t *bytes)
{
    return (uint32_t)bytes[0] |
           ((uint32_t)bytes[1] << 8) |
           ((uint32_t)bytes[2] << 16) |
           ((uint32_t)bytes[3] << 24);
}

static uint64_t stage0_load_u64(const uint8_t *bytes)
{
    return (uint64_t)stage0_load_u32(bytes) |
           ((uint64_t)stage0_load_u32(bytes + 4u) << 32);
}

static int stage0_bytes_are_zero(const uint8_t *bytes, uint32_t count)
{
    uint32_t index;

    for (index = 0; index < count; index++) {
        if (bytes[index] != 0u) {
            return 0;
        }
    }
    return 1;
}

static int stage0_request_profile_valid(uint32_t kind, const uint8_t *profile)
{
    uint32_t index;

    if (kind == RAPHAEL_BOOT_REQUEST_NONE) {
        return stage0_bytes_are_zero(profile, RAPHAEL_BOOT_PROFILE_NAME_MAX);
    }
    if (profile[0] == 0u) {
        return 0;
    }
    for (index = 0; index < RAPHAEL_BOOT_PROFILE_NAME_MAX; index++) {
        if (profile[index] == 0u) {
            for (index = index + 1u; index < RAPHAEL_BOOT_PROFILE_NAME_MAX;
                 index++) {
                if (profile[index] != 0u) {
                    return 0;
                }
            }
            return 1;
        }
    }
    return 0;
}

static int stage0_regions_overlap(uint64_t left_base,
                                  uint64_t left_size,
                                  uint64_t right_base,
                                  uint64_t right_size)
{
    uint64_t left_end = left_base + left_size;
    uint64_t right_end = right_base + right_size;

    return left_base < right_end && right_base < left_end;
}

static int stage0_region_contains(uint64_t region_base,
                                  uint64_t region_size,
                                  uint64_t base,
                                  uint64_t size)
{
    if (size > region_size || base < region_base) {
        return 0;
    }
    return (base - region_base) <= (region_size - size);
}

static raphael_boot_result_t
stage0_parse(const void *payload,
             uint64_t payload_size,
             raphael_stage0_context_t *context)
{
    const uint8_t *bytes = (const uint8_t *)payload;
    uint64_t expected_size;
    uint64_t adt_end;
    uint32_t header_magic;
    uint32_t header_total_size;
    uint32_t header_flags;
    uint32_t request_version;
    uint32_t request_kind;
    uint32_t region_count;
    uint16_t header_format_version;
    uint16_t header_size;
    uint64_t next_entry;
    uint64_t adt_base;
    uint64_t adt_size;
    const uint8_t *request_profile;
    uint32_t index;
    int next_entry_found = 0;
    int adt_found = 0;

    if (payload == NULL || payload_size == 0u || context == NULL) {
        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
    }
    if ((((uintptr_t)payload) & STAGE0_ALIGN_MASK) != 0u ||
        (((uintptr_t)context) & STAGE0_ALIGN_MASK) != 0u) {
        return RAPHAEL_BOOT_ERR_BAD_ALIGNMENT;
    }
    if (payload_size < STAGE0_PAYLOAD_HEADER_SIZE) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }

    header_magic = stage0_load_u32(bytes + 0u);
    header_format_version = stage0_load_u16(bytes + 4u);
    header_size = stage0_load_u16(bytes + 6u);
    header_total_size = stage0_load_u32(bytes + 8u);
    header_flags = stage0_load_u32(bytes + 12u);
    next_entry = stage0_load_u64(bytes + 16u);
    adt_base = stage0_load_u64(bytes + 24u);
    adt_size = stage0_load_u64(bytes + 32u);
    request_version = stage0_load_u32(bytes + 40u);
    request_kind = stage0_load_u32(bytes + 44u);
    request_profile = bytes + 48u;
    region_count = stage0_load_u32(bytes + 64u);

    if (header_magic != RAPHAEL_STAGE0_PAYLOAD_MAGIC) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (header_format_version != RAPHAEL_STAGE0_FORMAT_VERSION) {
        return RAPHAEL_BOOT_ERR_BAD_VERSION;
    }
    if (header_size != (uint16_t)STAGE0_PAYLOAD_HEADER_SIZE) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if ((uint64_t)header_total_size != payload_size) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (header_flags != 0u || stage0_load_u32(bytes + 68u) != 0u) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (request_version != RAPHAEL_BOOT_CONTRACT_VERSION) {
        return RAPHAEL_BOOT_ERR_BAD_VERSION;
    }
    if (request_kind != RAPHAEL_BOOT_REQUEST_NONE &&
        request_kind != RAPHAEL_BOOT_REQUEST_PROFILE) {
        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
    }
    if (!stage0_request_profile_valid(request_kind, request_profile)) {
        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
    }
    if (region_count == 0u ||
        region_count > RAPHAEL_BOOT_MAX_MEMORY_REGIONS) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    expected_size = STAGE0_PAYLOAD_HEADER_SIZE +
                    (uint64_t)region_count * STAGE0_REGION_SIZE;
    if (expected_size != (uint64_t)header_total_size) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }

    if (next_entry == 0u || (next_entry & 3u) != 0u) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (adt_size == 0u || adt_base == 0u) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    adt_end = adt_base + adt_size;
    if (adt_end < adt_base) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }

    for (index = 0; index < region_count; index++) {
        const uint8_t *region =
            bytes + STAGE0_PAYLOAD_HEADER_SIZE + (uint64_t)index * STAGE0_REGION_SIZE;
        uint64_t region_base = stage0_load_u64(region + 0u);
        uint64_t region_size = stage0_load_u64(region + 8u);
        uint32_t region_kind = stage0_load_u32(region + 16u);
        uint32_t region_attributes = stage0_load_u32(region + 20u);
        uint64_t region_end;
        uint32_t previous;

        if (region_size == 0u) {
            return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
        }
        if (region_kind > (uint32_t)RAPHAEL_BOOT_MEMORY_ADT) {
            return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
        }
        if (region_attributes != 0u) {
            return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
        }
        region_end = region_base + region_size;
        if (region_end < region_base) {
            return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
        }
        for (previous = 0; previous < index; previous++) {
            const uint8_t *other =
                bytes + STAGE0_PAYLOAD_HEADER_SIZE +
                (uint64_t)previous * STAGE0_REGION_SIZE;
            uint64_t other_base = stage0_load_u64(other + 0u);
            uint64_t other_size = stage0_load_u64(other + 8u);

            if (stage0_regions_overlap(region_base, region_size, other_base,
                                       other_size)) {
                return RAPHAEL_BOOT_ERR_OVERLAP;
            }
        }
        if (region_kind == (uint32_t)RAPHAEL_BOOT_MEMORY_USABLE ||
            region_kind == (uint32_t)RAPHAEL_BOOT_MEMORY_RESERVED ||
            region_kind == (uint32_t)RAPHAEL_BOOT_MEMORY_BOOTLOADER) {
            if (region_size >= 4u && next_entry >= region_base &&
                (next_entry - region_base) <= (region_size - 4u)) {
                next_entry_found = 1;
            }
        }
        if (region_kind == (uint32_t)RAPHAEL_BOOT_MEMORY_ADT &&
            stage0_region_contains(region_base, region_size, adt_base,
                                   adt_size)) {
            adt_found = 1;
        }
    }

    if (!next_entry_found || !adt_found) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }

    context->handoff.version = RAPHAEL_BOOT_CONTRACT_VERSION;
    context->handoff.struct_size = (uint32_t)sizeof(raphael_boot_handoff_t);
    context->handoff.memory_map.version = RAPHAEL_BOOT_CONTRACT_VERSION;
    context->handoff.memory_map.region_count = region_count;
    context->handoff.memory_map.regions =
        (const raphael_boot_memory_region_t *)(const void *)(bytes +
                                                            STAGE0_PAYLOAD_HEADER_SIZE);
    context->handoff.adt.base = (const void *)(uintptr_t)adt_base;
    context->handoff.adt.size = adt_size;
    context->handoff.config = NULL;
    for (index = 0; index < RAPHAEL_BOOT_PROFILE_NAME_MAX; index++) {
        context->handoff.selected_profile[index] = '\0';
    }
    context->handoff.reserved[0] = 0u;
    context->handoff.reserved[1] = 0u;
    context->request.version = RAPHAEL_BOOT_CONTRACT_VERSION;
    context->request.kind = request_kind;
    for (index = 0; index < RAPHAEL_BOOT_PROFILE_NAME_MAX; index++) {
        context->request.profile[index] = (char)request_profile[index];
    }
    context->next_entry = next_entry;
    return RAPHAEL_BOOT_OK;
}

static void stage0_context_copy(raphael_stage0_context_t *destination,
                                const raphael_stage0_context_t *source)
{
    uint32_t index;

    destination->handoff.version = source->handoff.version;
    destination->handoff.struct_size = source->handoff.struct_size;
    destination->handoff.memory_map.version = source->handoff.memory_map.version;
    destination->handoff.memory_map.region_count =
        source->handoff.memory_map.region_count;
    destination->handoff.memory_map.regions =
        source->handoff.memory_map.regions;
    destination->handoff.adt.base = source->handoff.adt.base;
    destination->handoff.adt.size = source->handoff.adt.size;
    destination->handoff.config = source->handoff.config;
    for (index = 0; index < RAPHAEL_BOOT_PROFILE_NAME_MAX; index++) {
        destination->handoff.selected_profile[index] =
            source->handoff.selected_profile[index];
    }
    destination->handoff.reserved[0] = source->handoff.reserved[0];
    destination->handoff.reserved[1] = source->handoff.reserved[1];
    destination->request.version = source->request.version;
    destination->request.kind = source->request.kind;
    for (index = 0; index < RAPHAEL_BOOT_PROFILE_NAME_MAX; index++) {
        destination->request.profile[index] = source->request.profile[index];
    }
    destination->next_entry = source->next_entry;
}

raphael_boot_result_t
raphael_stage0_prepare(const void *payload,
                       uint64_t payload_size,
                       raphael_stage0_context_t *out_context)
{
    raphael_stage0_context_t local;
    raphael_boot_result_t result;

    if (out_context == NULL) {
        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
    }
    if ((((uintptr_t)out_context) & STAGE0_ALIGN_MASK) != 0u) {
        return RAPHAEL_BOOT_ERR_BAD_ALIGNMENT;
    }
    result = stage0_parse(payload, payload_size, &local);
    if (result != RAPHAEL_BOOT_OK) {
        return result;
    }
    stage0_context_copy(out_context, &local);
    return RAPHAEL_BOOT_OK;
}

raphael_boot_result_t
raphael_stage0_enter(const void *payload,
                     uint64_t payload_size,
                     raphael_stage0_context_t *context_storage,
                     raphael_stage0_jump_fn jump)
{
    raphael_stage0_context_t local;
    raphael_boot_result_t result;

    if (jump == NULL || context_storage == NULL) {
        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
    }
    if ((((uintptr_t)context_storage) & STAGE0_ALIGN_MASK) != 0u) {
        return RAPHAEL_BOOT_ERR_BAD_ALIGNMENT;
    }
    result = stage0_parse(payload, payload_size, &local);
    if (result != RAPHAEL_BOOT_OK) {
        return result;
    }
    stage0_context_copy(context_storage, &local);
    jump(context_storage->next_entry, &context_storage->handoff,
         &context_storage->request);
    return RAPHAEL_BOOT_OK;
}
