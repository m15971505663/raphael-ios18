/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for boot/common/include/raphael_boot_contract.h and
 * boot/menu/src/boot_menu.c (T-M1-05).
 *
 * Each check prints the defect it catches:
 *   - one-shot boot request not outranking the default profile;
 *   - recovery/fallback candidates in the wrong order or a fallback duplicate
 *     of the primary being returned twice;
 *   - silent fallback to the default when a one-shot request names an
 *     unknown/empty profile instead of failing explicitly;
 *   - accepting empty configs, duplicate entries/fallbacks, unknown
 *     default/fallback profiles, bad config/request ABI versions, malformed
 *     names or out-of-range counts;
 *   - mutating *out_selection on any failure path;
 *   - contract/handoff field layout or error-code semantics regressions.
 */
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "boot_menu.h"
#include "raphael_boot_contract.h"

static int failures;

static void check(int condition, const char *defect)
{
    if (!condition) {
        fprintf(stderr, "FAIL: %s\n", defect);
        failures++;
    }
}

static void set_text(char *dst, size_t cap, const char *text)
{
    size_t index = 0;

    while (index + 1u < cap && text[index] != '\0') {
        dst[index] = text[index];
        index++;
    }
    if (cap > 0u) {
        dst[index] = '\0';
    }
}

static raphael_boot_menu_config_t make_config(void)
{
    raphael_boot_menu_config_t config;

    memset(&config, 0, sizeof config);
    config.version = RAPHAEL_BOOT_CONTRACT_VERSION;
    config.entry_count = 3u;
    set_text(config.entries[0].name, sizeof config.entries[0].name, "daily");
    set_text(config.entries[1].name, sizeof config.entries[1].name, "debug");
    set_text(config.entries[2].name, sizeof config.entries[2].name, "recovery");
    set_text(config.default_profile, sizeof config.default_profile, "daily");
    config.fallback_count = 1u;
    set_text(config.fallback_order[0], sizeof config.fallback_order[0],
             "recovery");
    return config;
}

static raphael_boot_request_t make_request(uint32_t kind, const char *profile)
{
    raphael_boot_request_t request;

    memset(&request, 0, sizeof request);
    request.version = RAPHAEL_BOOT_CONTRACT_VERSION;
    request.kind = kind;
    if (profile != NULL) {
        set_text(request.profile, sizeof request.profile, profile);
    }
    return request;
}

static void expect_selection(const raphael_boot_menu_config_t *config,
                             const raphael_boot_request_t *request,
                             const uint32_t *expected_indices,
                             uint32_t expected_count,
                             const char *defect)
{
    raphael_boot_menu_selection_t selection;
    raphael_boot_result_t status;
    uint32_t index;

    memset(&selection, 0, sizeof selection);
    status = boot_menu_select(config, request, &selection);
    check(status == RAPHAEL_BOOT_OK, defect);
    if (status != RAPHAEL_BOOT_OK) {
        return;
    }
    if (selection.version != RAPHAEL_BOOT_CONTRACT_VERSION) {
        fprintf(stderr, "FAIL: %s (selection version=%u)\n", defect,
                (unsigned)selection.version);
        failures++;
    }
    if (expected_count == 0u || selection.primary_index != expected_indices[0]) {
        fprintf(stderr, "FAIL: %s (primary=%u expected=%u)\n", defect,
                (unsigned)selection.primary_index,
                expected_count > 0u ? (unsigned)expected_indices[0] : 0u);
        failures++;
    }
    if (selection.candidate_count != expected_count) {
        fprintf(stderr, "FAIL: %s (candidate_count=%u expected=%u)\n", defect,
                (unsigned)selection.candidate_count, (unsigned)expected_count);
        failures++;
    }
    for (index = 0;
         index < expected_count && index < selection.candidate_count; index++) {
        if (selection.candidate_indices[index] != expected_indices[index]) {
            fprintf(stderr, "FAIL: %s (candidate[%u]=%u expected=%u)\n", defect,
                    (unsigned)index,
                    (unsigned)selection.candidate_indices[index],
                    (unsigned)expected_indices[index]);
            failures++;
        }
    }
}

static void expect_failure(const raphael_boot_menu_config_t *config,
                           const raphael_boot_request_t *request,
                           raphael_boot_result_t expected_status,
                           const char *defect)
{
    raphael_boot_menu_selection_t selection;
    raphael_boot_menu_selection_t sentinel;
    raphael_boot_result_t status;

    memset(&sentinel, 0xA5, sizeof sentinel);
    selection = sentinel;
    status = boot_menu_select(config, request, &selection);
    check(status == expected_status, defect);
    check(memcmp(&selection, &sentinel, sizeof selection) == 0,
          "failed boot_menu_select must leave out_selection untouched");
}

static void test_priority_matrix(void)
{
    raphael_boot_menu_config_t config = make_config();
    raphael_boot_request_t request;
    const uint32_t daily_order[] = {0u, 2u};
    const uint32_t debug_order[] = {1u, 2u};
    const uint32_t recovery_order[] = {2u};

    expect_selection(&config, NULL, daily_order, 2u,
                     "no one-shot request must select the default daily profile "
                     "with recovery as ordered fallback");
    request = make_request(RAPHAEL_BOOT_REQUEST_NONE, NULL);
    expect_selection(&config, &request, daily_order, 2u,
                     "NONE one-shot request must select the default profile");
    request = make_request(RAPHAEL_BOOT_REQUEST_PROFILE, "daily");
    expect_selection(&config, &request, daily_order, 2u,
                     "explicit daily request must select daily and keep fallback");
    request = make_request(RAPHAEL_BOOT_REQUEST_PROFILE, "debug");
    expect_selection(&config, &request, debug_order, 2u,
                     "one-shot debug request must outrank the daily default");
    request = make_request(RAPHAEL_BOOT_REQUEST_PROFILE, "recovery");
    expect_selection(&config, &request, recovery_order, 1u,
                     "one-shot recovery request must select recovery once and "
                     "not duplicate it as its own fallback");

    request = make_request(RAPHAEL_BOOT_REQUEST_PROFILE, "bogus");
    expect_failure(&config, &request, RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE,
                   "unknown one-shot profile must fail explicitly instead of "
                   "silently falling back to the default");
    request = make_request(RAPHAEL_BOOT_REQUEST_PROFILE, "");
    expect_failure(&config, &request, RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
                   "empty profile name in one-shot request must fail explicitly");
    request = make_request(RAPHAEL_BOOT_REQUEST_PROFILE, "debug");
    request.version = RAPHAEL_BOOT_CONTRACT_VERSION + 1u;
    expect_failure(&config, &request, RAPHAEL_BOOT_ERR_BAD_VERSION,
                   "bad-version one-shot request must fail with BAD_VERSION");
    request = make_request(RAPHAEL_BOOT_REQUEST_PROFILE, "debug");
    request.version = 0u;
    expect_failure(&config, &request, RAPHAEL_BOOT_ERR_BAD_VERSION,
                   "zero-version one-shot request must fail with BAD_VERSION");
    request = make_request(9u, NULL);
    expect_failure(&config, &request, RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
                   "unknown one-shot request kind must fail as INVALID_ARGUMENT");

    expect_failure(NULL, NULL, RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
                   "NULL config must fail as INVALID_ARGUMENT");
    request = make_request(RAPHAEL_BOOT_REQUEST_NONE, NULL);
    {
        raphael_boot_result_t status =
            boot_menu_select(&config, &request, NULL);
        check(status == RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
              "NULL out_selection must fail as INVALID_ARGUMENT");
    }
}

static void test_default_and_fallback_order(void)
{
    raphael_boot_menu_config_t config = make_config();
    raphael_boot_request_t debug_request =
        make_request(RAPHAEL_BOOT_REQUEST_PROFILE, "debug");
    const uint32_t daily_debug_recovery[] = {0u, 1u, 2u};
    const uint32_t daily_recovery_debug[] = {0u, 2u, 1u};
    const uint32_t recovery_debug[] = {2u, 1u};
    const uint32_t debug_daily_recovery[] = {1u, 0u, 2u};
    const uint32_t daily_only[] = {0u};

    config.fallback_count = 2u;
    set_text(config.fallback_order[0], sizeof config.fallback_order[0], "debug");
    set_text(config.fallback_order[1], sizeof config.fallback_order[1],
             "recovery");
    expect_selection(&config, NULL, daily_debug_recovery, 3u,
                     "fallback order must preserve configured debug->recovery "
                     "after the default primary");

    config = make_config();
    config.fallback_count = 2u;
    set_text(config.fallback_order[0], sizeof config.fallback_order[0],
             "recovery");
    set_text(config.fallback_order[1], sizeof config.fallback_order[1], "debug");
    expect_selection(&config, NULL, daily_recovery_debug, 3u,
                     "fallback order must preserve configured recovery->debug "
                     "after the default primary");

    config = make_config();
    set_text(config.default_profile, sizeof config.default_profile, "recovery");
    config.fallback_count = 1u;
    set_text(config.fallback_order[0], sizeof config.fallback_order[0], "debug");
    expect_selection(&config, NULL, recovery_debug, 2u,
                     "default recovery profile must lead with debug fallback");
    {
        const uint32_t requested_debug[] = {1u};
        expect_selection(&config, &debug_request, requested_debug, 1u,
                         "one-shot debug must outrank a recovery default and "
                         "skip the duplicate fallback");
    }

    config = make_config();
    set_text(config.default_profile, sizeof config.default_profile, "debug");
    config.fallback_count = 2u;
    set_text(config.fallback_order[0], sizeof config.fallback_order[0], "daily");
    set_text(config.fallback_order[1], sizeof config.fallback_order[1],
             "recovery");
    expect_selection(&config, NULL, debug_daily_recovery, 3u,
                     "default debug profile must keep daily->recovery fallback");

    config = make_config();
    config.fallback_count = 0u;
    expect_selection(&config, NULL, daily_only, 1u,
                     "empty fallback list must yield only the primary candidate");

    config = make_config();
    config.fallback_count = 2u;
    set_text(config.fallback_order[0], sizeof config.fallback_order[0], "daily");
    set_text(config.fallback_order[1], sizeof config.fallback_order[1],
             "recovery");
    {
        const uint32_t order[] = {0u, 2u};
        expect_selection(&config, NULL, order, 2u,
                         "fallback entry equal to the primary must be skipped "
                         "instead of duplicated in candidate order");
    }
}

static void test_config_failures(void)
{
    raphael_boot_menu_config_t config;

    config = make_config();
    config.entry_count = 0u;
    expect_failure(&config, NULL, RAPHAEL_BOOT_ERR_EMPTY_CONFIG,
                   "empty menu config must fail explicitly with EMPTY_CONFIG");

    config = make_config();
    set_text(config.entries[1].name, sizeof config.entries[1].name, "daily");
    expect_failure(&config, NULL, RAPHAEL_BOOT_ERR_DUPLICATE_ENTRY,
                   "duplicate profile entries must fail with DUPLICATE_ENTRY");

    config = make_config();
    config.version = 0u;
    expect_failure(&config, NULL, RAPHAEL_BOOT_ERR_BAD_VERSION,
                   "zero-version menu config must fail with BAD_VERSION");
    config.version = RAPHAEL_BOOT_CONTRACT_VERSION + 1u;
    expect_failure(&config, NULL, RAPHAEL_BOOT_ERR_BAD_VERSION,
                   "newer-version menu config must fail with BAD_VERSION");
    config.version = 99u;
    expect_failure(&config, NULL, RAPHAEL_BOOT_ERR_BAD_VERSION,
                   "unknown-version menu config must fail with BAD_VERSION");

    config = make_config();
    config.entry_count = RAPHAEL_BOOT_MENU_ENTRY_MAX + 1u;
    expect_failure(&config, NULL, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "entry_count above ABI bound must fail as INVALID_CONFIG");

    config = make_config();
    config.fallback_count = RAPHAEL_BOOT_MENU_FALLBACK_MAX + 1u;
    expect_failure(&config, NULL, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "fallback_count above ABI bound must fail as INVALID_CONFIG");

    config = make_config();
    set_text(config.default_profile, sizeof config.default_profile, "sideload");
    expect_failure(&config, NULL, RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE,
                   "default profile missing from entries must fail with "
                   "UNKNOWN_PROFILE instead of using the first entry");

    config = make_config();
    config.default_profile[0] = '\0';
    expect_failure(&config, NULL, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "empty default profile name must fail as INVALID_CONFIG");

    config = make_config();
    set_text(config.fallback_order[0], sizeof config.fallback_order[0],
             "sideload");
    expect_failure(&config, NULL, RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE,
                   "unknown fallback profile must fail with UNKNOWN_PROFILE "
                   "instead of being dropped silently");

    config = make_config();
    config.fallback_count = 2u;
    set_text(config.fallback_order[0], sizeof config.fallback_order[0],
             "recovery");
    set_text(config.fallback_order[1], sizeof config.fallback_order[1],
             "recovery");
    expect_failure(&config, NULL, RAPHAEL_BOOT_ERR_DUPLICATE_ENTRY,
                   "duplicate fallback entries must fail with DUPLICATE_ENTRY");

    config = make_config();
    config.entries[0].name[0] = '\0';
    expect_failure(&config, NULL, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "empty entry name must fail as INVALID_CONFIG");

    config = make_config();
    memset(config.entries[0].name, 'a', sizeof config.entries[0].name);
    expect_failure(&config, NULL, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "non-NUL-terminated entry name must fail as INVALID_CONFIG "
                   "instead of reading past the fixed field");

    config = make_config();
    config.fallback_order[0][0] = '\0';
    expect_failure(&config, NULL, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "empty fallback name must fail as INVALID_CONFIG");
}

static void test_contract_handoff_layout(void)
{
    raphael_boot_memory_region_t regions[2];
    raphael_boot_memory_map_t map;
    raphael_boot_adt_region_t adt;
    raphael_boot_config_t config;
    raphael_boot_profile_t profile;
    raphael_boot_handoff_t handoff;

    check(RAPHAEL_BOOT_CONTRACT_VERSION == 1u,
          "boot contract ABI version must stay 1 for this task");
    check(RAPHAEL_BOOT_OK == 0 &&
              RAPHAEL_BOOT_ERR_INVALID_ARGUMENT < 0 &&
              RAPHAEL_BOOT_ERR_BAD_VERSION < 0 &&
              RAPHAEL_BOOT_ERR_EMPTY_CONFIG < 0 &&
              RAPHAEL_BOOT_ERR_DUPLICATE_ENTRY < 0 &&
              RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE < 0 &&
              RAPHAEL_BOOT_ERR_INVALID_CONFIG < 0 &&
              RAPHAEL_BOOT_ERR_BAD_ALIGNMENT < 0 &&
              RAPHAEL_BOOT_ERR_OVERLAP < 0,
          "boot error codes must be negative results with OK == 0");
    check(RAPHAEL_BOOT_ERR_INVALID_ARGUMENT != RAPHAEL_BOOT_ERR_BAD_VERSION &&
              RAPHAEL_BOOT_ERR_BAD_VERSION != RAPHAEL_BOOT_ERR_EMPTY_CONFIG &&
              RAPHAEL_BOOT_ERR_EMPTY_CONFIG != RAPHAEL_BOOT_ERR_DUPLICATE_ENTRY &&
              RAPHAEL_BOOT_ERR_DUPLICATE_ENTRY != RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE &&
              RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE != RAPHAEL_BOOT_ERR_INVALID_CONFIG &&
              RAPHAEL_BOOT_ERR_INVALID_CONFIG != RAPHAEL_BOOT_ERR_BAD_ALIGNMENT &&
              RAPHAEL_BOOT_ERR_BAD_ALIGNMENT != RAPHAEL_BOOT_ERR_OVERLAP,
          "boot error codes must remain distinct");

    memset(regions, 0, sizeof regions);
    regions[0].base = 0x80000000u;
    regions[0].size = 0x1000u;
    regions[0].kind = RAPHAEL_BOOT_MEMORY_KERNEL;
    regions[1].base = 0x90000000u;
    regions[1].size = 0x2000u;
    regions[1].kind = RAPHAEL_BOOT_MEMORY_ADT;
    map.version = RAPHAEL_BOOT_CONTRACT_VERSION;
    map.region_count = 2u;
    map.regions = regions;
    adt.base = &regions[1];
    adt.size = 4u;
    memset(&profile, 0, sizeof profile);
    set_text(profile.name, sizeof profile.name, "daily");
    profile.bootargs_count = 0u;
    memset(&config, 0, sizeof config);
    config.version = RAPHAEL_BOOT_CONTRACT_VERSION;
    config.profile_count = 1u;
    config.profiles = &profile;
    config.bootargs.data = NULL;
    config.bootargs.size = 0u;
    config.bootargs.reserved = 0u;

    memset(&handoff, 0, sizeof handoff);
    handoff.version = RAPHAEL_BOOT_CONTRACT_VERSION;
    handoff.struct_size = (uint32_t)sizeof handoff;
    handoff.memory_map = map;
    handoff.adt = adt;
    handoff.config = &config;
    set_text(handoff.selected_profile, sizeof handoff.selected_profile, "daily");

    check(handoff.version == RAPHAEL_BOOT_CONTRACT_VERSION &&
              handoff.struct_size == sizeof(raphael_boot_handoff_t),
          "handoff must carry contract version and exact struct size");
    check(handoff.memory_map.region_count == 2u &&
              handoff.memory_map.regions[0].kind == RAPHAEL_BOOT_MEMORY_KERNEL &&
              handoff.adt.base == &regions[1] && handoff.adt.size == 4u,
          "handoff must preserve memory-map and ADT location/size fields");
    check(handoff.config == &config &&
              strcmp(handoff.selected_profile, "daily") == 0,
          "handoff must preserve config pointer and selected profile name");
}

int main(void)
{
    test_priority_matrix();
    test_default_and_fallback_order();
    test_config_failures();
    test_contract_handoff_layout();

    if (failures != 0) {
        fprintf(stderr, "boot_menu_host: FAIL (%d failure(s))\n", failures);
        return 1;
    }
    printf("boot_menu_host: PASS\n");
    return 0;
}
