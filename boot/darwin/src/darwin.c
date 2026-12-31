/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Pure freestanding DarwinLoader/DarwinBoot handoff logic (T-M1-08).
 *
 * No libc calls, allocation, hardware access, timing, retries or diagnostic
 * switches. Bootargs assembly, memory-map/ADT/entry validation and handoff
 * construction are deterministic functions of the caller-provided config and
 * boot/menu selection result. All failures leave caller output storage and
 * the bootargs buffer untouched.
 */
#include "darwin.h"

#define DARWIN_ALIGN_MASK ((uintptr_t)(RAPHAEL_BOOT_HANDOFF_ALIGN - 1u))
/* Apple ADT node headers/properties align to 4 bytes (boot/adt/adtlib.py). */
#define DARWIN_ADT_ALIGN 4u
/* AArch64 instruction alignment and minimum one instruction at the entry. */
#define DARWIN_ENTRY_ALIGN 4u
#define DARWIN_ENTRY_MIN_BYTES 4u

typedef struct darwin_token {
    const char *name;
    uint32_t name_len;
    const char *value;
    uint32_t value_len;
    int has_value;
} darwin_token_t;

typedef struct darwin_cursor {
    const char *data;
    uint32_t size;
    uint32_t offset;
} darwin_cursor_t;

static int darwin_profile_name_valid(const char name[RAPHAEL_BOOT_PROFILE_NAME_MAX])
{
    uint32_t index;
    int terminated = 0;

    if (name[0] == '\0') {
        return 0;
    }
    for (index = 0; index < RAPHAEL_BOOT_PROFILE_NAME_MAX; index++) {
        if (terminated) {
            if (name[index] != '\0') {
                return 0;
            }
        } else if (name[index] == '\0') {
            terminated = 1;
        }
    }
    return terminated;
}

static int darwin_name_equal(const char left[RAPHAEL_BOOT_PROFILE_NAME_MAX],
                             const char right[RAPHAEL_BOOT_PROFILE_NAME_MAX])
{
    uint32_t index;

    for (index = 0; index < RAPHAEL_BOOT_PROFILE_NAME_MAX; index++) {
        if (left[index] != right[index]) {
            return 0;
        }
        if (left[index] == '\0') {
            return 1;
        }
    }
    return 0;
}

static int darwin_bootarg_name_char_ok(uint8_t value)
{
    if ((value >= (uint8_t)'A' && value <= (uint8_t)'Z') ||
        (value >= (uint8_t)'a' && value <= (uint8_t)'z') ||
        (value >= (uint8_t)'0' && value <= (uint8_t)'9')) {
        return 1;
    }
    return value == (uint8_t)'_' || value == (uint8_t)'.' ||
           value == (uint8_t)'-';
}

/* Printable ASCII 0x20..0x7e only; controls/non-ASCII are rejected. */
static int darwin_bootarg_value_char_ok(uint8_t value)
{
    return value >= 0x20u && value <= 0x7eu;
}

static int darwin_bootarg_value_needs_quote(uint8_t value)
{
    return value == (uint8_t)' ' || value == (uint8_t)'"' ||
           value == (uint8_t)'\\';
}

static raphael_boot_result_t
darwin_parse_token(const char *data, uint32_t length, darwin_token_t *out)
{
    uint32_t index;
    uint32_t name_len;
    uint32_t value_start;
    int has_equals = 0;

    if (length == 0u) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    for (index = 0; index < length; index++) {
        if (data[index] == '=') {
            has_equals = 1;
            break;
        }
    }
    name_len = has_equals ? index : length;
    if (name_len == 0u) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    for (index = 0; index < name_len; index++) {
        if (!darwin_bootarg_name_char_ok((uint8_t)data[index])) {
            return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
        }
    }
    if (has_equals) {
        value_start = name_len + 1u;
        if (value_start >= length) {
            return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
        }
        for (index = value_start; index < length; index++) {
            if (!darwin_bootarg_value_char_ok((uint8_t)data[index])) {
                return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
            }
        }
    }
    if (out != NULL) {
        out->name = data;
        out->name_len = name_len;
        out->has_value = has_equals;
        if (has_equals) {
            out->value = data + name_len + 1u;
            out->value_len = length - (name_len + 1u);
        } else {
            out->value = NULL;
            out->value_len = 0u;
        }
    }
    return RAPHAEL_BOOT_OK;
}

static raphael_boot_result_t
darwin_cursor_next(darwin_cursor_t *cursor, darwin_token_t *out)
{
    uint32_t end = cursor->offset;

    if (cursor->offset >= cursor->size) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    while (end < cursor->size && cursor->data[end] != '\0') {
        end++;
    }
    if (end >= cursor->size) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (darwin_parse_token(cursor->data + cursor->offset,
                           end - cursor->offset, out) != RAPHAEL_BOOT_OK) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    cursor->offset = end + 1u;
    return RAPHAEL_BOOT_OK;
}

static int darwin_token_names_equal(const darwin_token_t *left,
                                    const darwin_token_t *right)
{
    uint32_t index;

    if (left->name_len != right->name_len) {
        return 0;
    }
    for (index = 0; index < left->name_len; index++) {
        if (left->name[index] != right->name[index]) {
            return 0;
        }
    }
    return 1;
}

static raphael_boot_result_t
darwin_validate_boot_config(const raphael_boot_config_t *config)
{
    uint32_t profile_index;
    uint32_t token_index;
    darwin_cursor_t cursor;

    if (config == NULL) {
        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
    }
    if (config->version != RAPHAEL_BOOT_CONTRACT_VERSION) {
        return RAPHAEL_BOOT_ERR_BAD_VERSION;
    }
    if (config->profile_count == 0u) {
        return RAPHAEL_BOOT_ERR_EMPTY_CONFIG;
    }
    if (config->profile_count > RAPHAEL_BOOT_MAX_PROFILES) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (config->profiles == NULL) {
        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
    }
    for (profile_index = 0; profile_index < config->profile_count;
         profile_index++) {
        uint32_t other;

        if (!darwin_profile_name_valid(config->profiles[profile_index].name)) {
            return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
        }
        for (other = 0; other < profile_index; other++) {
            if (darwin_name_equal(config->profiles[other].name,
                                  config->profiles[profile_index].name)) {
                return RAPHAEL_BOOT_ERR_DUPLICATE_ENTRY;
            }
        }
    }
    if (config->bootargs.reserved != 0u) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (config->bootargs.size == 0u) {
        if (config->bootargs.data != NULL) {
            return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
        }
    } else if (config->bootargs.data == NULL) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }

    cursor.data = config->bootargs.data;
    cursor.size = config->bootargs.size;
    cursor.offset = 0u;
    for (profile_index = 0; profile_index < config->profile_count;
         profile_index++) {
        darwin_cursor_t profile_start = cursor;

        for (token_index = 0;
             token_index < config->profiles[profile_index].bootargs_count;
             token_index++) {
            darwin_token_t token;
            darwin_cursor_t previous = profile_start;
            uint32_t previous_index;

            if (darwin_cursor_next(&cursor, &token) != RAPHAEL_BOOT_OK) {
                return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
            }
            for (previous_index = 0; previous_index < token_index;
                 previous_index++) {
                darwin_token_t other_token;

                if (darwin_cursor_next(&previous, &other_token) !=
                    RAPHAEL_BOOT_OK) {
                    return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
                }
                if (darwin_token_names_equal(&other_token, &token)) {
                    return RAPHAEL_BOOT_ERR_DUPLICATE_ENTRY;
                }
            }
        }
    }
    if (cursor.offset != config->bootargs.size) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    return RAPHAEL_BOOT_OK;
}

static raphael_boot_result_t
darwin_resolve_profile(const raphael_boot_menu_config_t *menu_config,
                       const raphael_boot_menu_selection_t *selection,
                       const raphael_boot_config_t *config,
                       uint32_t *out_index)
{
    const char *selected_name;
    uint32_t index;

    if (menu_config->version != RAPHAEL_BOOT_CONTRACT_VERSION) {
        return RAPHAEL_BOOT_ERR_BAD_VERSION;
    }
    if (menu_config->entry_count == 0u) {
        return RAPHAEL_BOOT_ERR_EMPTY_CONFIG;
    }
    if (menu_config->entry_count > RAPHAEL_BOOT_MAX_PROFILES) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (selection->version != RAPHAEL_BOOT_CONTRACT_VERSION) {
        return RAPHAEL_BOOT_ERR_BAD_VERSION;
    }
    if (selection->primary_index >= menu_config->entry_count) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (selection->candidate_count == 0u ||
        selection->candidate_count > RAPHAEL_BOOT_MAX_PROFILES) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (selection->candidate_indices[0] != selection->primary_index) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    for (index = 0; index < selection->candidate_count; index++) {
        if (selection->candidate_indices[index] >= menu_config->entry_count) {
            return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
        }
    }
    selected_name = menu_config->entries[selection->primary_index].name;
    if (!darwin_profile_name_valid(selected_name)) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    for (index = 0; index < config->profile_count; index++) {
        if (darwin_name_equal(config->profiles[index].name, selected_name)) {
            *out_index = index;
            return RAPHAEL_BOOT_OK;
        }
    }
    return RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE;
}

/*
 * Resolve the one-shot PROFILE request directly against boot_config without
 * boot/menu selection or fallback. NONE means no profile was embedded, which
 * is invalid for the fixed-profile device chain.
 */
static raphael_boot_result_t
darwin_resolve_fixed_profile(const raphael_boot_request_t *request,
                             const raphael_boot_config_t *config,
                             uint32_t *out_index)
{
    uint32_t index;

    if (request->version != RAPHAEL_BOOT_CONTRACT_VERSION) {
        return RAPHAEL_BOOT_ERR_BAD_VERSION;
    }
    if (request->kind == RAPHAEL_BOOT_REQUEST_NONE) {
        return RAPHAEL_BOOT_ERR_EMPTY_CONFIG;
    }
    if (request->kind != RAPHAEL_BOOT_REQUEST_PROFILE) {
        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
    }
    if (!darwin_profile_name_valid(request->profile)) {
        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
    }
    for (index = 0; index < config->profile_count; index++) {
        if (darwin_name_equal(config->profiles[index].name,
                              request->profile)) {
            *out_index = index;
            return RAPHAEL_BOOT_OK;
        }
    }
    return RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE;
}

static int darwin_token_needs_quotes(const darwin_token_t *token)
{
    uint32_t index;

    for (index = 0; index < token->value_len; index++) {
        if (darwin_bootarg_value_needs_quote((uint8_t)token->value[index])) {
            return 1;
        }
    }
    return 0;
}

static uint64_t darwin_token_emit_length(const darwin_token_t *token)
{
    uint64_t length;
    uint32_t index;

    if (!token->has_value) {
        return (uint64_t)token->name_len;
    }
    length = (uint64_t)token->name_len + 1u + (uint64_t)token->value_len;
    if (!darwin_token_needs_quotes(token)) {
        return length;
    }
    length += 2u;
    for (index = 0; index < token->value_len; index++) {
        char value = token->value[index];

        if (value == '"' || value == '\\') {
            length += 1u;
        }
    }
    return length;
}

static uint32_t darwin_token_emit(const darwin_token_t *token, char *out)
{
    uint32_t position = 0u;
    uint32_t index;

    for (index = 0; index < token->name_len; index++) {
        out[position++] = token->name[index];
    }
    if (!token->has_value) {
        return position;
    }
    out[position++] = '=';
    if (!darwin_token_needs_quotes(token)) {
        for (index = 0; index < token->value_len; index++) {
            out[position++] = token->value[index];
        }
        return position;
    }
    out[position++] = '"';
    for (index = 0; index < token->value_len; index++) {
        char value = token->value[index];

        if (value == '"' || value == '\\') {
            out[position++] = '\\';
        }
        out[position++] = value;
    }
    out[position++] = '"';
    return position;
}

static raphael_boot_result_t
darwin_advance_tokens(darwin_cursor_t *cursor, uint32_t count)
{
    uint32_t index;

    for (index = 0; index < count; index++) {
        darwin_token_t token;

        if (darwin_cursor_next(cursor, &token) != RAPHAEL_BOOT_OK) {
            return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
        }
    }
    return RAPHAEL_BOOT_OK;
}

static raphael_boot_result_t
darwin_assemble_checked(const raphael_boot_config_t *config,
                        uint32_t profile_index,
                        char *buffer,
                        uint64_t capacity,
                        raphael_boot_bootargs_t *out_bootargs,
                        uint32_t *out_count)
{
    const raphael_boot_profile_t *profile = &config->profiles[profile_index];
    darwin_cursor_t cursor;
    uint64_t needed = 1u;
    uint32_t index;
    uint32_t token_index;
    uint32_t written = 0u;

    cursor.data = config->bootargs.data;
    cursor.size = config->bootargs.size;
    cursor.offset = 0u;
    for (index = 0; index < profile_index; index++) {
        if (darwin_advance_tokens(&cursor,
                                  config->profiles[index].bootargs_count) !=
            RAPHAEL_BOOT_OK) {
            return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
        }
    }

    {
        darwin_cursor_t measure = cursor;

        for (token_index = 0; token_index < profile->bootargs_count;
             token_index++) {
            darwin_token_t token;
            uint64_t token_length;

            if (darwin_cursor_next(&measure, &token) != RAPHAEL_BOOT_OK) {
                return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
            }
            token_length = darwin_token_emit_length(&token);
            if (token_index > 0u) {
                if (needed > 0xffffffffffffffffull - 1u) {
                    return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
                }
                needed += 1u;
            }
            if (needed > 0xffffffffffffffffull - token_length) {
                return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
            }
            needed += token_length;
        }
    }
    if (needed - 1u > (uint64_t)0xffffffffu) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (needed > capacity) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }

    for (token_index = 0; token_index < profile->bootargs_count;
         token_index++) {
        darwin_token_t token;

        if (darwin_cursor_next(&cursor, &token) != RAPHAEL_BOOT_OK) {
            return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
        }
        if (token_index > 0u) {
            buffer[written++] = ' ';
        }
        written += darwin_token_emit(&token, buffer + written);
    }
    buffer[written] = '\0';
    out_bootargs->data = buffer;
    out_bootargs->size = (uint32_t)written;
    out_bootargs->reserved = 0u;
    *out_count = profile->bootargs_count;
    return RAPHAEL_BOOT_OK;
}

raphael_boot_result_t
raphael_darwin_assemble_bootargs(const raphael_boot_menu_config_t *menu_config,
                                 const raphael_boot_menu_selection_t *selection,
                                 const raphael_boot_config_t *boot_config,
                                 char *buffer,
                                 uint64_t capacity,
                                 raphael_boot_bootargs_t *out_bootargs,
                                 uint32_t *out_count)
{
    raphael_boot_result_t status;
    uint32_t profile_index;

    if (menu_config == NULL || selection == NULL || boot_config == NULL ||
        buffer == NULL || out_bootargs == NULL || out_count == NULL) {
        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
    }
    status = darwin_validate_boot_config(boot_config);
    if (status != RAPHAEL_BOOT_OK) {
        return status;
    }
    status = darwin_resolve_profile(menu_config, selection, boot_config,
                                    &profile_index);
    if (status != RAPHAEL_BOOT_OK) {
        return status;
    }
    return darwin_assemble_checked(boot_config, profile_index, buffer, capacity,
                                   out_bootargs, out_count);
}

static raphael_boot_result_t
darwin_validate_memory_map(const raphael_boot_memory_map_t *map)
{
    uint32_t index;

    if (map->version != RAPHAEL_BOOT_CONTRACT_VERSION) {
        return RAPHAEL_BOOT_ERR_BAD_VERSION;
    }
    if (map->region_count == 0u ||
        map->region_count > RAPHAEL_BOOT_MAX_MEMORY_REGIONS) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (map->regions == NULL) {
        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
    }
    for (index = 0; index < map->region_count; index++) {
        const raphael_boot_memory_region_t *region = &map->regions[index];
        uint64_t end;
        uint32_t previous;

        if (region->size == 0u) {
            return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
        }
        if (region->kind > (uint32_t)RAPHAEL_BOOT_MEMORY_ADT) {
            return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
        }
        if (region->attributes != 0u) {
            return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
        }
        end = region->base + region->size;
        if (end < region->base) {
            return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
        }
        for (previous = 0; previous < index; previous++) {
            const raphael_boot_memory_region_t *other = &map->regions[previous];
            uint64_t other_end = other->base + other->size;

            if (region->base < other_end && other->base < end) {
                return RAPHAEL_BOOT_ERR_OVERLAP;
            }
        }
    }
    return RAPHAEL_BOOT_OK;
}

static int darwin_region_contains(uint64_t region_base, uint64_t region_size,
                                  uint64_t base, uint64_t size)
{
    if (size > region_size || base < region_base) {
        return 0;
    }
    return (base - region_base) <= (region_size - size);
}

static raphael_boot_result_t
darwin_validate_adt(const raphael_boot_memory_map_t *map,
                    const raphael_boot_adt_region_t *adt)
{
    uint64_t base;
    uint64_t end;
    uint32_t index;
    int found = 0;

    if (adt->base == NULL) {
        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
    }
    if (adt->size == 0u) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    base = (uint64_t)(uintptr_t)adt->base;
    if ((base & (uint64_t)(DARWIN_ADT_ALIGN - 1u)) != 0u) {
        return RAPHAEL_BOOT_ERR_BAD_ALIGNMENT;
    }
    end = base + adt->size;
    if (end < base) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    for (index = 0; index < map->region_count; index++) {
        const raphael_boot_memory_region_t *region = &map->regions[index];

        if (region->kind == (uint32_t)RAPHAEL_BOOT_MEMORY_ADT &&
            darwin_region_contains(region->base, region->size, base,
                                   adt->size)) {
            found = 1;
        }
    }
    if (!found) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    return RAPHAEL_BOOT_OK;
}

static raphael_boot_result_t
darwin_validate_entry(const raphael_boot_memory_map_t *map, uint64_t entry)
{
    uint32_t index;
    int found = 0;

    if (entry == 0u) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if ((entry & (uint64_t)(DARWIN_ENTRY_ALIGN - 1u)) != 0u) {
        return RAPHAEL_BOOT_ERR_BAD_ALIGNMENT;
    }
    for (index = 0; index < map->region_count; index++) {
        const raphael_boot_memory_region_t *region = &map->regions[index];

        if (region->kind == (uint32_t)RAPHAEL_BOOT_MEMORY_KERNEL &&
            region->size >= DARWIN_ENTRY_MIN_BYTES && entry >= region->base &&
            (entry - region->base) <=
                (region->size - DARWIN_ENTRY_MIN_BYTES)) {
            found = 1;
        }
    }
    if (!found) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    return RAPHAEL_BOOT_OK;
}

static void darwin_prepared_copy(raphael_darwin_prepared_t *destination,
                                 const raphael_darwin_prepared_t *source)
{
    uint32_t index;

    destination->handoff.version = source->handoff.version;
    destination->handoff.struct_size = source->handoff.struct_size;
    destination->handoff.memory_map.version =
        source->handoff.memory_map.version;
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
    destination->bootargs.data = source->bootargs.data;
    destination->bootargs.size = source->bootargs.size;
    destination->bootargs.reserved = source->bootargs.reserved;
    destination->kernel_entry = source->kernel_entry;
    destination->bootargs_count = source->bootargs_count;
    destination->reserved = source->reserved;
}

static raphael_boot_result_t
darwin_build_prepared(const raphael_boot_config_t *boot_config,
                      uint32_t profile_index,
                      const raphael_boot_memory_map_t *memory_map,
                      raphael_boot_adt_region_t adt,
                      uint64_t kernel_entry,
                      char *bootargs_buffer,
                      uint64_t bootargs_capacity,
                      raphael_darwin_prepared_t *out_prepared)
{
    raphael_boot_result_t status;
    raphael_boot_bootargs_t bootargs;
    uint32_t bootargs_count = 0u;
    uint32_t index;
    raphael_darwin_prepared_t local;

    status = darwin_validate_memory_map(memory_map);
    if (status != RAPHAEL_BOOT_OK) {
        return status;
    }
    status = darwin_validate_adt(memory_map, &adt);
    if (status != RAPHAEL_BOOT_OK) {
        return status;
    }
    status = darwin_validate_entry(memory_map, kernel_entry);
    if (status != RAPHAEL_BOOT_OK) {
        return status;
    }
    status = darwin_assemble_checked(boot_config, profile_index,
                                     bootargs_buffer, bootargs_capacity,
                                     &bootargs, &bootargs_count);
    if (status != RAPHAEL_BOOT_OK) {
        return status;
    }

    local.handoff.version = RAPHAEL_BOOT_CONTRACT_VERSION;
    local.handoff.struct_size = (uint32_t)sizeof(raphael_boot_handoff_t);
    local.handoff.memory_map.version = RAPHAEL_BOOT_CONTRACT_VERSION;
    local.handoff.memory_map.region_count = memory_map->region_count;
    local.handoff.memory_map.regions = memory_map->regions;
    local.handoff.adt.base = adt.base;
    local.handoff.adt.size = adt.size;
    local.handoff.config = boot_config;
    for (index = 0; index < RAPHAEL_BOOT_PROFILE_NAME_MAX; index++) {
        local.handoff.selected_profile[index] =
            boot_config->profiles[profile_index].name[index];
    }
    local.handoff.reserved[0] = 0u;
    local.handoff.reserved[1] = 0u;
    local.bootargs.data = bootargs.data;
    local.bootargs.size = bootargs.size;
    local.bootargs.reserved = 0u;
    local.kernel_entry = kernel_entry;
    local.bootargs_count = bootargs_count;
    local.reserved = 0u;

    darwin_prepared_copy(out_prepared, &local);
    return RAPHAEL_BOOT_OK;
}

raphael_boot_result_t
raphael_darwin_prepare(const raphael_darwin_request_t *request,
                       raphael_darwin_prepared_t *out_prepared)
{
    raphael_boot_result_t status;
    uint32_t profile_index = 0u;

    if (request == NULL || out_prepared == NULL) {
        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
    }
    if ((((uintptr_t)out_prepared) & DARWIN_ALIGN_MASK) != 0u) {
        return RAPHAEL_BOOT_ERR_BAD_ALIGNMENT;
    }
    if (request->menu_config == NULL || request->selection == NULL ||
        request->boot_config == NULL || request->memory_map == NULL ||
        request->bootargs_buffer == NULL) {
        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
    }
    status = darwin_validate_boot_config(request->boot_config);
    if (status != RAPHAEL_BOOT_OK) {
        return status;
    }
    status = darwin_resolve_profile(request->menu_config, request->selection,
                                    request->boot_config, &profile_index);
    if (status != RAPHAEL_BOOT_OK) {
        return status;
    }
    return darwin_build_prepared(
        request->boot_config, profile_index, request->memory_map,
        request->adt, request->kernel_entry, request->bootargs_buffer,
        request->bootargs_capacity, out_prepared);
}

raphael_boot_result_t
raphael_darwin_prepare_fixed(const raphael_darwin_fixed_request_t *request,
                             raphael_darwin_prepared_t *out_prepared)
{
    raphael_boot_result_t status;
    uint32_t profile_index = 0u;

    if (request == NULL || out_prepared == NULL) {
        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
    }
    if ((((uintptr_t)out_prepared) & DARWIN_ALIGN_MASK) != 0u) {
        return RAPHAEL_BOOT_ERR_BAD_ALIGNMENT;
    }
    if (request->boot_config == NULL || request->request == NULL ||
        request->memory_map == NULL || request->bootargs_buffer == NULL) {
        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
    }
    status = darwin_validate_boot_config(request->boot_config);
    if (status != RAPHAEL_BOOT_OK) {
        return status;
    }
    status = darwin_resolve_fixed_profile(request->request, request->boot_config,
                                          &profile_index);
    if (status != RAPHAEL_BOOT_OK) {
        return status;
    }
    return darwin_build_prepared(
        request->boot_config, profile_index, request->memory_map,
        request->adt, request->kernel_entry, request->bootargs_buffer,
        request->bootargs_capacity, out_prepared);
}

raphael_boot_result_t
raphael_darwin_enter(const raphael_darwin_request_t *request,
                     raphael_darwin_prepared_t *prepared_storage,
                     raphael_darwin_jump_fn jump)
{
    raphael_darwin_prepared_t local;
    raphael_boot_result_t status;

    if (request == NULL || prepared_storage == NULL || jump == NULL) {
        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
    }
    if ((((uintptr_t)prepared_storage) & DARWIN_ALIGN_MASK) != 0u) {
        return RAPHAEL_BOOT_ERR_BAD_ALIGNMENT;
    }
    status = raphael_darwin_prepare(request, &local);
    if (status != RAPHAEL_BOOT_OK) {
        return status;
    }
    darwin_prepared_copy(prepared_storage, &local);
    jump(prepared_storage->kernel_entry, &prepared_storage->handoff,
         prepared_storage->bootargs.data, prepared_storage->bootargs.size);
    return RAPHAEL_BOOT_OK;
}
