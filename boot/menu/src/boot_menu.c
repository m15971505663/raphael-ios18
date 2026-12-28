/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal boot menu profile selector (T-M1-05).
 *
 * Pure C11 freestanding logic: no libc calls, no allocation, no hardware
 * access. The selection order is deterministic and fail-closed: malformed
 * configurations and unknown one-shot requests return explicit errors
 * instead of falling back silently.
 */
#include "boot_menu.h"

static int profile_name_valid(const char name[RAPHAEL_BOOT_PROFILE_NAME_MAX])
{
    uint32_t index;

    if (name[0] == '\0') {
        return 0;
    }
    for (index = 0; index < RAPHAEL_BOOT_PROFILE_NAME_MAX; index++) {
        if (name[index] == '\0') {
            return 1;
        }
    }
    return 0;
}

static int profile_name_equal(const char *left, const char *right)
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

static int find_profile(const raphael_boot_menu_config_t *config,
                        const char *name,
                        uint32_t *out_index)
{
    uint32_t index;

    for (index = 0; index < config->entry_count; index++) {
        if (profile_name_equal(config->entries[index].name, name)) {
            if (out_index != NULL) {
                *out_index = index;
            }
            return 1;
        }
    }
    return 0;
}

raphael_boot_result_t
boot_menu_select(const raphael_boot_menu_config_t *config,
                 const raphael_boot_request_t *request,
                 raphael_boot_menu_selection_t *out_selection)
{
    raphael_boot_menu_selection_t selection;
    uint32_t default_index;
    uint32_t primary_index;
    uint32_t index;
    uint32_t fallback_index;

    if (config == NULL || out_selection == NULL) {
        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
    }
    if (config->version != RAPHAEL_BOOT_CONTRACT_VERSION) {
        return RAPHAEL_BOOT_ERR_BAD_VERSION;
    }
    if (config->entry_count == 0u) {
        return RAPHAEL_BOOT_ERR_EMPTY_CONFIG;
    }
    if (config->entry_count > RAPHAEL_BOOT_MENU_ENTRY_MAX) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }

    for (index = 0; index < config->entry_count; index++) {
        uint32_t other;

        if (!profile_name_valid(config->entries[index].name)) {
            return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
        }
        for (other = 0; other < index; other++) {
            if (profile_name_equal(config->entries[other].name,
                                   config->entries[index].name)) {
                return RAPHAEL_BOOT_ERR_DUPLICATE_ENTRY;
            }
        }
    }

    if (request != NULL) {
        if (request->version != RAPHAEL_BOOT_CONTRACT_VERSION) {
            return RAPHAEL_BOOT_ERR_BAD_VERSION;
        }
        if (request->kind != RAPHAEL_BOOT_REQUEST_NONE &&
            request->kind != RAPHAEL_BOOT_REQUEST_PROFILE) {
            return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
        }
    }

    if (!profile_name_valid(config->default_profile)) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (!find_profile(config, config->default_profile, &default_index)) {
        return RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE;
    }

    if (config->fallback_count > RAPHAEL_BOOT_MENU_FALLBACK_MAX) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    for (index = 0; index < config->fallback_count; index++) {
        uint32_t other;

        if (!profile_name_valid(config->fallback_order[index])) {
            return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
        }
        if (!find_profile(config, config->fallback_order[index], NULL)) {
            return RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE;
        }
        for (other = 0; other < index; other++) {
            if (profile_name_equal(config->fallback_order[other],
                                   config->fallback_order[index])) {
                return RAPHAEL_BOOT_ERR_DUPLICATE_ENTRY;
            }
        }
    }

    primary_index = default_index;
    if (request != NULL && request->kind == RAPHAEL_BOOT_REQUEST_PROFILE) {
        uint32_t requested_index;

        if (!profile_name_valid(request->profile)) {
            return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
        }
        if (!find_profile(config, request->profile, &requested_index)) {
            return RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE;
        }
        primary_index = requested_index;
    }

    selection.version = RAPHAEL_BOOT_CONTRACT_VERSION;
    selection.primary_index = primary_index;
    selection.candidate_count = 0u;
    for (index = 0; index < RAPHAEL_BOOT_MENU_ENTRY_MAX; index++) {
        selection.candidate_indices[index] = 0u;
    }

    selection.candidate_indices[selection.candidate_count++] = primary_index;
    for (fallback_index = 0; fallback_index < config->fallback_count;
         fallback_index++) {
        uint32_t fallback_entry = 0u;
        uint32_t duplicate = 0u;

        if (!find_profile(config, config->fallback_order[fallback_index],
                          &fallback_entry)) {
            return RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE;
        }
        for (index = 0; index < selection.candidate_count; index++) {
            if (selection.candidate_indices[index] == fallback_entry) {
                duplicate = 1u;
                break;
            }
        }
        if (duplicate) {
            continue;
        }
        selection.candidate_indices[selection.candidate_count++] = fallback_entry;
    }

    *out_selection = selection;
    return RAPHAEL_BOOT_OK;
}
