/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal profile selector for boot/menu (T-M1-05).
 *
 * The menu consumes a generated/host-provided configuration (profile entries,
 * default profile and ordered fallback list) plus an optional one-shot boot
 * request. Selection priority:
 *   1. one-shot request kind PROFILE (highest priority, explicit failure on
 *      unknown/empty/bad-version request; never silently falls back);
 *   2. configured default profile;
 *   3. ordered fallback candidates from the configuration (primary excluded).
 *
 * The selector performs no hardware access, no allocation and no libc calls;
 * all malformed/unknown configurations fail explicitly with a
 * raphael_boot_result_t code and leave *out_selection untouched.
 */
#ifndef RAPHAEL_BOOT_MENU_H
#define RAPHAEL_BOOT_MENU_H

#include <stdint.h>

#include "raphael_boot_contract.h"

#ifdef __cplusplus
extern "C" {
#endif

#define RAPHAEL_BOOT_MENU_ENTRY_MAX RAPHAEL_BOOT_MAX_PROFILES
#define RAPHAEL_BOOT_MENU_FALLBACK_MAX RAPHAEL_BOOT_MAX_FALLBACKS

typedef struct raphael_boot_menu_config {
    uint32_t version;
    uint32_t entry_count;
    raphael_boot_profile_t entries[RAPHAEL_BOOT_MENU_ENTRY_MAX];
    char default_profile[RAPHAEL_BOOT_PROFILE_NAME_MAX];
    uint32_t fallback_count;
    char fallback_order[RAPHAEL_BOOT_MENU_FALLBACK_MAX]
                       [RAPHAEL_BOOT_PROFILE_NAME_MAX];
} raphael_boot_menu_config_t;

/*
 * Selection result. candidate_indices[0] == primary_index; the remaining
 * entries are the configured fallback order with the primary removed.
 */
typedef struct raphael_boot_menu_selection {
    uint32_t version;
    uint32_t primary_index;
    uint32_t candidate_count;
    uint32_t candidate_indices[RAPHAEL_BOOT_MENU_ENTRY_MAX];
} raphael_boot_menu_selection_t;

RAPHAEL_BOOT_STATIC_ASSERT(RAPHAEL_BOOT_MENU_FALLBACK_MAX + 1u <=
                               RAPHAEL_BOOT_MENU_ENTRY_MAX,
                           "candidate list must fit primary plus all fallbacks");

/*
 * Validate config/request and select the boot candidate order.
 * request may be NULL (no one-shot request); a non-NULL request must carry
 * RAPHAEL_BOOT_CONTRACT_VERSION. Returns:
 *   RAPHAEL_BOOT_OK on success;
 *   RAPHAEL_BOOT_ERR_INVALID_ARGUMENT for NULL pointers/bad request kind;
 *   RAPHAEL_BOOT_ERR_BAD_VERSION for config/request ABI version mismatch;
 *   RAPHAEL_BOOT_ERR_EMPTY_CONFIG when entry_count == 0;
 *   RAPHAEL_BOOT_ERR_INVALID_CONFIG for structural bounds/name errors;
 *   RAPHAEL_BOOT_ERR_DUPLICATE_ENTRY for duplicate entry/fallback names;
 *   RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE for an unknown request/default/fallback.
 * On failure *out_selection is left untouched.
 */
raphael_boot_result_t
boot_menu_select(const raphael_boot_menu_config_t *config,
                 const raphael_boot_request_t *request,
                 raphael_boot_menu_selection_t *out_selection);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_BOOT_MENU_H */
