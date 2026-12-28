/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host end-to-end harness tests for the self-developed boot chain (T-M1-17).
 *
 * Chains the real freestanding C components:
 *   stage0 (payload parse/context) -> boot/menu (selection) ->
 *   boot/darwin (bootargs/memory/ADT handoff) -> mock XNU entry.
 *
 * Each check prints the defect it catches:
 *   - stage0 forwarding a wrong one-shot request, wrong next_entry/ADT/map
 *     fields or jumping on a malformed/out-of-bounds payload;
 *   - menu selecting the wrong profile (priority/fallback), silently
 *     falling back on an unknown PROFILE request, or mutating output on
 *     failure;
 *   - darwin emitting wrong bootargs/selected profile/handoff/entry or
 *     jumping/mutating outputs when its validation fails;
 *   - missing acceptance coverage for maximum 32 regions, endpoint
 *     boundaries, adjacent regions, alignment/version/duplicate/badarg
 *     negative cases.
 */
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "boot_menu.h"
#include "darwin.h"
#include "stage0.h"

#define E2E_PAYLOAD_MAX_BYTES 2048u
#define E2E_BOOTARGS_CAP 256u
#define E2E_BLOB_CAP 512u

#define E2E_BOOTLOADER_BASE ((uint64_t)0x80000000u)
#define E2E_BOOTLOADER_SIZE ((uint64_t)0x200000u)
#define E2E_USABLE_BASE ((uint64_t)0x90000000u)
#define E2E_USABLE_SIZE ((uint64_t)0x100000u)
#define E2E_ADT_BASE ((uint64_t)0x91000000u)
#define E2E_ADT_REGION_SIZE ((uint64_t)0x40000u)
#define E2E_ADT_SIZE ((uint64_t)0x20000u)
#define E2E_KERNEL_BASE ((uint64_t)0x92000000u)
#define E2E_KERNEL_SIZE ((uint64_t)0x200000u)
#define E2E_NEXT_ENTRY E2E_USABLE_BASE
#define E2E_KERNEL_ENTRY (E2E_KERNEL_BASE + 0x100u)

#define E2E_DAILY_BOOTARGS "console=ttyS0 label=\"hello world\" flag"
#define E2E_DEBUG_BOOTARGS "console=ttyS0 debug=1"

static int failures;

static void check(int condition, const char *defect)
{
    if (!condition) {
        fprintf(stderr, "FAIL: %s\n", defect);
        failures++;
    }
}

static void set_text(char *dst, size_t capacity, const char *text)
{
    size_t index = 0;

    if (capacity == 0u) {
        return;
    }
    memset(dst, 0, capacity);
    while (index + 1u < capacity && text[index] != '\0') {
        dst[index] = text[index];
        index++;
    }
    dst[index] = '\0';
}

static int string_equal(const char *left, const char *right)
{
    return strcmp(left, right) == 0;
}

static int bytes_all_equal(const unsigned char *data,
                           size_t size,
                           unsigned char value)
{
    size_t index;

    for (index = 0; index < size; index++) {
        if (data[index] != value) {
            return 0;
        }
    }
    return 1;
}

typedef struct e2e_payload {
    _Alignas(RAPHAEL_BOOT_HANDOFF_ALIGN) uint8_t bytes[E2E_PAYLOAD_MAX_BYTES];
    uint32_t size;
} e2e_payload_t;

static raphael_stage0_payload_header_t *
payload_header(e2e_payload_t *payload)
{
    return (raphael_stage0_payload_header_t *)(void *)payload->bytes;
}

static raphael_boot_memory_region_t *
payload_regions(e2e_payload_t *payload)
{
    return (raphael_boot_memory_region_t *)(void *)(
        payload->bytes + sizeof(raphael_stage0_payload_header_t));
}

static void payload_reset(e2e_payload_t *payload, uint32_t region_count)
{
    raphael_stage0_payload_header_t *header;

    memset(payload, 0, sizeof *payload);
    header = payload_header(payload);
    header->magic = RAPHAEL_STAGE0_PAYLOAD_MAGIC;
    header->format_version = RAPHAEL_STAGE0_FORMAT_VERSION;
    header->header_size =
        (uint16_t)sizeof(raphael_stage0_payload_header_t);
    header->total_size = (uint32_t)(sizeof(*header) +
                                    region_count *
                                        sizeof(raphael_boot_memory_region_t));
    header->flags = 0u;
    header->request.version = RAPHAEL_BOOT_CONTRACT_VERSION;
    header->request.kind = RAPHAEL_BOOT_REQUEST_NONE;
    header->region_count = region_count;
    header->reserved = 0u;
    payload->size = header->total_size;
}

static void payload_default(e2e_payload_t *payload)
{
    raphael_stage0_payload_header_t *header;
    raphael_boot_memory_region_t *regions;

    payload_reset(payload, 4u);
    header = payload_header(payload);
    header->next_entry = E2E_NEXT_ENTRY;
    header->adt_base = E2E_ADT_BASE;
    header->adt_size = E2E_ADT_SIZE;
    regions = payload_regions(payload);
    regions[0].base = E2E_BOOTLOADER_BASE;
    regions[0].size = E2E_BOOTLOADER_SIZE;
    regions[0].kind = RAPHAEL_BOOT_MEMORY_BOOTLOADER;
    regions[1].base = E2E_USABLE_BASE;
    regions[1].size = E2E_USABLE_SIZE;
    regions[1].kind = RAPHAEL_BOOT_MEMORY_USABLE;
    regions[2].base = E2E_ADT_BASE;
    regions[2].size = E2E_ADT_REGION_SIZE;
    regions[2].kind = RAPHAEL_BOOT_MEMORY_ADT;
    regions[3].base = E2E_KERNEL_BASE;
    regions[3].size = E2E_KERNEL_SIZE;
    regions[3].kind = RAPHAEL_BOOT_MEMORY_KERNEL;
}

static void payload_set_profile(e2e_payload_t *payload, const char *profile)
{
    raphael_stage0_payload_header_t *header = payload_header(payload);

    header->request.kind = RAPHAEL_BOOT_REQUEST_PROFILE;
    set_text(header->request.profile, RAPHAEL_BOOT_PROFILE_NAME_MAX, profile);
}

static void payload_build_boundary(e2e_payload_t *payload)
{
    raphael_stage0_payload_header_t *header;
    raphael_boot_memory_region_t *regions;

    payload_reset(payload, 3u);
    header = payload_header(payload);
    regions = payload_regions(payload);
    /* next_entry is the last 4-byte instruction in region 0. */
    regions[0].base = 0x80000000u;
    regions[0].size = 0x1000u;
    regions[0].kind = RAPHAEL_BOOT_MEMORY_BOOTLOADER;
    /* Adjacent region starts exactly at the end of region 0. */
    regions[1].base = 0x80001000u;
    regions[1].size = 0x1000u;
    regions[1].kind = RAPHAEL_BOOT_MEMORY_ADT;
    regions[2].base = 0x80002000u;
    regions[2].size = 0x1000u;
    regions[2].kind = RAPHAEL_BOOT_MEMORY_KERNEL;
    header->next_entry = 0x80000000u + 0x1000u - 4u;
    header->adt_base = 0x80001000u;
    header->adt_size = 0x1000u; /* ADT exactly fills its region. */
}

static void payload_build_max_regions(e2e_payload_t *payload,
                                      uint32_t region_count,
                                      uint64_t *out_kernel_entry)
{
    raphael_stage0_payload_header_t *header;
    raphael_boot_memory_region_t *regions;
    uint32_t index;

    payload_reset(payload, region_count);
    header = payload_header(payload);
    regions = payload_regions(payload);
    for (index = 0; index < region_count; index++) {
        regions[index].base = 0x40000000u + (uint64_t)index * 0x100000u;
        regions[index].size = 0x100000u;
        regions[index].kind = RAPHAEL_BOOT_MEMORY_RESERVED;
        regions[index].attributes = 0u;
    }
    regions[0].kind = RAPHAEL_BOOT_MEMORY_BOOTLOADER;
    regions[1].kind = RAPHAEL_BOOT_MEMORY_ADT;
    regions[2].kind = RAPHAEL_BOOT_MEMORY_KERNEL;
    header->next_entry = regions[0].base;
    header->adt_base = regions[1].base;
    header->adt_size = 0x1000u;
    if (out_kernel_entry != NULL) {
        *out_kernel_entry = regions[2].base;
    }
}

typedef enum e2e_fault {
    E2E_FAULT_NONE = 0,
    E2E_FAULT_MENU_BAD_VERSION,
    E2E_FAULT_MENU_DUPLICATE_ENTRY,
    E2E_FAULT_MENU_UNKNOWN_DEFAULT,
    E2E_FAULT_DARWIN_ENTRY_MISALIGNED,
    E2E_FAULT_DARWIN_ENTRY_OUTSIDE,
    E2E_FAULT_DARWIN_ADT_UNALIGNED,
    E2E_FAULT_DARWIN_ADT_EMPTY,
    E2E_FAULT_DARWIN_MAP_VERSION,
    E2E_FAULT_DARWIN_MAP_OVERLAP,
    E2E_FAULT_DARWIN_DROP_PROFILE,
    E2E_FAULT_DARWIN_DUP_PROFILE,
    E2E_FAULT_DARWIN_BAD_BOOTARG,
    E2E_FAULT_DARWIN_BOOTARGS_TOO_SMALL,
} e2e_fault_t;

typedef struct e2e_chain {
    /* immutable-ish fixture configuration */
    raphael_boot_menu_config_t menu;
    raphael_boot_profile_t profiles[RAPHAEL_BOOT_MAX_PROFILES];
    char bootargs_blob[E2E_BLOB_CAP];
    uint32_t blob_len;
    raphael_boot_config_t boot_config;
    uint64_t kernel_entry;
    uint64_t bootargs_capacity;
    e2e_fault_t fault;

    /* working copies kept live while DarwinLoader runs */
    raphael_boot_menu_config_t work_menu;
    raphael_boot_profile_t work_profiles[RAPHAEL_BOOT_MAX_PROFILES];
    char work_blob[E2E_BLOB_CAP];
    raphael_boot_config_t work_boot_config;
    raphael_boot_memory_region_t work_regions[RAPHAEL_BOOT_MAX_MEMORY_REGIONS];
    raphael_boot_memory_map_t work_map;
    raphael_boot_adt_region_t work_adt;
    uint64_t work_kernel_entry;
    uint64_t work_capacity;

    /* observable stage outputs */
    raphael_boot_menu_selection_t selection;
    raphael_boot_menu_selection_t selection_before_menu;
    _Alignas(RAPHAEL_BOOT_HANDOFF_ALIGN) raphael_stage0_context_t context;
    raphael_stage0_context_t context_initial;
    _Alignas(RAPHAEL_BOOT_HANDOFF_ALIGN) raphael_darwin_prepared_t prepared;
    raphael_darwin_prepared_t prepared_initial;
    char bootargs_buffer[E2E_BOOTARGS_CAP];
    char bootargs_initial[E2E_BOOTARGS_CAP];

    raphael_boot_result_t stage0_status;
    raphael_boot_result_t menu_status;
    raphael_boot_result_t darwin_status;
    uint32_t stage0_jump_calls;
    uint64_t stage0_entry;
    raphael_boot_handoff_t stage0_handoff;
    raphael_boot_request_t stage0_request;
    const raphael_boot_config_t *stage0_handoff_config;
    int stage0_selected_profile_empty;
    uint32_t menu_calls;
    uint32_t darwin_calls;
    uint32_t xnu_jump_calls;
    uint64_t xnu_entry;
    raphael_boot_handoff_t xnu_handoff;
    const raphael_boot_handoff_t *xnu_handoff_ptr;
    const char *xnu_bootargs_ptr;
    char xnu_bootargs[E2E_BOOTARGS_CAP];
    uint32_t xnu_bootargs_size;
    int xnu_bootargs_overflow;
    int context_changed;
} e2e_chain_t;

static e2e_chain_t *active_chain;

static void append_token(e2e_chain_t *chain, const char *token)
{
    size_t length = strlen(token);

    if (chain->blob_len + length + 1u > sizeof chain->bootargs_blob) {
        check(0, "test fixture bootargs blob overflow");
        return;
    }
    memcpy(chain->bootargs_blob + chain->blob_len, token, length);
    chain->blob_len += (uint32_t)length;
    chain->bootargs_blob[chain->blob_len++] = '\0';
}

static void menu_fixture_init(raphael_boot_menu_config_t *menu)
{
    memset(menu, 0, sizeof *menu);
    menu->version = RAPHAEL_BOOT_CONTRACT_VERSION;
    menu->entry_count = 3u;
    set_text(menu->entries[0].name, sizeof menu->entries[0].name, "daily");
    menu->entries[0].bootargs_count = 3u;
    set_text(menu->entries[1].name, sizeof menu->entries[1].name, "debug");
    menu->entries[1].bootargs_count = 2u;
    set_text(menu->entries[2].name, sizeof menu->entries[2].name, "recovery");
    menu->entries[2].bootargs_count = 0u;
    set_text(menu->default_profile, sizeof menu->default_profile, "daily");
    menu->fallback_count = 1u;
    set_text(menu->fallback_order[0], sizeof menu->fallback_order[0],
             "recovery");
}

static void chain_init(e2e_chain_t *chain)
{
    memset(chain, 0, sizeof *chain);
    menu_fixture_init(&chain->menu);
    chain->profiles[0].bootargs_count = 3u;
    set_text(chain->profiles[0].name, sizeof chain->profiles[0].name, "daily");
    chain->profiles[1].bootargs_count = 2u;
    set_text(chain->profiles[1].name, sizeof chain->profiles[1].name, "debug");
    chain->profiles[2].bootargs_count = 0u;
    set_text(chain->profiles[2].name, sizeof chain->profiles[2].name,
             "recovery");
    append_token(chain, "console=ttyS0");
    append_token(chain, "label=hello world");
    append_token(chain, "flag");
    append_token(chain, "console=ttyS0");
    append_token(chain, "debug=1");
    chain->boot_config.version = RAPHAEL_BOOT_CONTRACT_VERSION;
    chain->boot_config.profile_count = 3u;
    chain->boot_config.profiles = chain->profiles;
    chain->boot_config.bootargs.data = chain->bootargs_blob;
    chain->boot_config.bootargs.size = chain->blob_len;
    chain->boot_config.bootargs.reserved = 0u;
    chain->kernel_entry = E2E_KERNEL_ENTRY;
    chain->bootargs_capacity = sizeof chain->bootargs_buffer;
    chain->fault = E2E_FAULT_NONE;
}

static void xnu_jump_cb(uint64_t entry,
                        const raphael_boot_handoff_t *handoff,
                        const char *bootargs,
                        uint32_t bootargs_size)
{
    e2e_chain_t *chain = active_chain;

    if (chain == NULL) {
        return;
    }
    chain->xnu_jump_calls++;
    chain->xnu_entry = entry;
    if (handoff != NULL) {
        chain->xnu_handoff = *handoff;
    } else {
        memset(&chain->xnu_handoff, 0, sizeof chain->xnu_handoff);
    }
    chain->xnu_handoff_ptr = handoff;
    chain->xnu_bootargs_ptr = bootargs;
    chain->xnu_bootargs_size = bootargs_size;
    if (bootargs != NULL && bootargs_size < sizeof chain->xnu_bootargs) {
        memcpy(chain->xnu_bootargs, bootargs, bootargs_size);
        chain->xnu_bootargs[bootargs_size] = '\0';
    } else {
        chain->xnu_bootargs_overflow = 1;
        chain->xnu_bootargs[0] = '\0';
    }
}

static void apply_menu_fault(e2e_chain_t *chain)
{
    switch (chain->fault) {
    case E2E_FAULT_MENU_BAD_VERSION:
        chain->work_menu.version = 0u;
        break;
    case E2E_FAULT_MENU_DUPLICATE_ENTRY:
        chain->work_menu.entries[1] = chain->work_menu.entries[0];
        break;
    case E2E_FAULT_MENU_UNKNOWN_DEFAULT:
        set_text(chain->work_menu.default_profile,
                 sizeof chain->work_menu.default_profile, "bogus");
        break;
    default:
        break;
    }
}

static void apply_darwin_fault(e2e_chain_t *chain)
{
    const char *selected_name =
        chain->work_menu
            .entries[chain->selection.primary_index]
            .name;
    uint32_t index;

    switch (chain->fault) {
    case E2E_FAULT_DARWIN_ENTRY_MISALIGNED:
        chain->work_kernel_entry += 2u;
        break;
    case E2E_FAULT_DARWIN_ENTRY_OUTSIDE:
        chain->work_kernel_entry = 0x93000000u;
        break;
    case E2E_FAULT_DARWIN_ADT_UNALIGNED:
        chain->work_adt.base = (const void *)(uintptr_t)(
            (uint64_t)(uintptr_t)chain->work_adt.base + 2u);
        break;
    case E2E_FAULT_DARWIN_ADT_EMPTY:
        chain->work_adt.size = 0u;
        break;
    case E2E_FAULT_DARWIN_MAP_VERSION:
        chain->work_map.version = 0u;
        break;
    case E2E_FAULT_DARWIN_MAP_OVERLAP:
        if (chain->work_map.region_count >= 2u) {
            chain->work_regions[1].base = chain->work_regions[0].base;
        }
        break;
    case E2E_FAULT_DARWIN_DROP_PROFILE:
        for (index = 0; index < chain->work_boot_config.profile_count;
             index++) {
            if (string_equal(chain->work_profiles[index].name,
                             selected_name)) {
                set_text(chain->work_profiles[index].name,
                         sizeof chain->work_profiles[index].name, "nope");
            }
        }
        break;
    case E2E_FAULT_DARWIN_DUP_PROFILE:
        if (chain->work_boot_config.profile_count >= 2u) {
            memcpy(chain->work_profiles[1].name,
                   chain->work_profiles[0].name,
                   sizeof chain->work_profiles[1].name);
        }
        break;
    case E2E_FAULT_DARWIN_BAD_BOOTARG:
        chain->work_blob[0] = '=';
        break;
    case E2E_FAULT_DARWIN_BOOTARGS_TOO_SMALL:
        chain->work_capacity = 1u;
        break;
    default:
        break;
    }
}

static void stage0_jump_cb(uint64_t entry,
                           const raphael_boot_handoff_t *handoff,
                           const raphael_boot_request_t *request)
{
    e2e_chain_t *chain = active_chain;
    raphael_darwin_request_t darwin_request;
    uint32_t index;

    if (chain == NULL) {
        return;
    }
    chain->stage0_jump_calls++;
    chain->stage0_entry = entry;
    if (handoff == NULL || request == NULL) {
        return;
    }
    chain->stage0_handoff = *handoff;
    chain->stage0_request = *request;
    chain->stage0_handoff_config = handoff->config;
    chain->stage0_selected_profile_empty = 1;
    for (index = 0; index < RAPHAEL_BOOT_PROFILE_NAME_MAX; index++) {
        if (handoff->selected_profile[index] != '\0') {
            chain->stage0_selected_profile_empty = 0;
        }
    }

    /* boot/menu consumes the one-shot request from stage0. */
    chain->work_menu = chain->menu;
    apply_menu_fault(chain);
    chain->menu_calls++;
    chain->menu_status =
        boot_menu_select(&chain->work_menu, request, &chain->selection);
    if (chain->menu_status != RAPHAEL_BOOT_OK) {
        return;
    }

    /* boot/darwin consumes the validated handoff map/ADT + menu selection. */
    chain->work_map = handoff->memory_map;
    for (index = 0;
         index < handoff->memory_map.region_count &&
         index < RAPHAEL_BOOT_MAX_MEMORY_REGIONS;
         index++) {
        chain->work_regions[index] = handoff->memory_map.regions[index];
    }
    chain->work_map.regions = chain->work_regions;
    chain->work_adt = handoff->adt;

    memcpy(chain->work_profiles, chain->profiles, sizeof chain->work_profiles);
    memcpy(chain->work_blob, chain->bootargs_blob, sizeof chain->work_blob);
    chain->work_boot_config = chain->boot_config;
    chain->work_boot_config.profiles = chain->work_profiles;
    if (chain->boot_config.bootargs.size == 0u) {
        chain->work_boot_config.bootargs.data = NULL;
    } else {
        chain->work_boot_config.bootargs.data = chain->work_blob;
    }
    chain->work_kernel_entry = chain->kernel_entry;
    chain->work_capacity = chain->bootargs_capacity;
    apply_darwin_fault(chain);

    memset(&darwin_request, 0, sizeof darwin_request);
    darwin_request.menu_config = &chain->work_menu;
    darwin_request.selection = &chain->selection;
    darwin_request.boot_config = &chain->work_boot_config;
    darwin_request.memory_map = &chain->work_map;
    darwin_request.adt = chain->work_adt;
    darwin_request.kernel_entry = chain->work_kernel_entry;
    darwin_request.bootargs_buffer = chain->bootargs_buffer;
    darwin_request.bootargs_capacity = chain->work_capacity;

    chain->darwin_calls++;
    chain->darwin_status =
        raphael_darwin_enter(&darwin_request, &chain->prepared, xnu_jump_cb);
}

static void chain_prepare_sentinels(e2e_chain_t *chain)
{
    memset(&chain->context, 0xA5, sizeof chain->context);
    chain->context_initial = chain->context;
    memset(&chain->prepared, 0xA5, sizeof chain->prepared);
    chain->prepared_initial = chain->prepared;
    memset(chain->bootargs_buffer, 0xEE, sizeof chain->bootargs_buffer);
    memcpy(chain->bootargs_initial, chain->bootargs_buffer,
           sizeof chain->bootargs_initial);
    memset(&chain->selection, 0x5A, sizeof chain->selection);
    chain->selection_before_menu = chain->selection;
}

static void chain_reset_records(e2e_chain_t *chain)
{
    chain->stage0_status = RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    chain->menu_status = RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    chain->darwin_status = RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    chain->stage0_jump_calls = 0u;
    chain->stage0_entry = 0u;
    memset(&chain->stage0_handoff, 0, sizeof chain->stage0_handoff);
    memset(&chain->stage0_request, 0, sizeof chain->stage0_request);
    chain->stage0_handoff_config = NULL;
    chain->stage0_selected_profile_empty = 0;
    chain->menu_calls = 0u;
    chain->darwin_calls = 0u;
    chain->xnu_jump_calls = 0u;
    chain->xnu_entry = 0u;
    memset(&chain->xnu_handoff, 0, sizeof chain->xnu_handoff);
    chain->xnu_handoff_ptr = NULL;
    chain->xnu_bootargs_ptr = NULL;
    memset(chain->xnu_bootargs, 0, sizeof chain->xnu_bootargs);
    chain->xnu_bootargs_size = 0u;
    chain->xnu_bootargs_overflow = 0;
    chain->context_changed = 0;
}

static void chain_run(e2e_chain_t *chain,
                      const void *payload,
                      uint64_t payload_size)
{
    chain_prepare_sentinels(chain);
    chain_reset_records(chain);
    active_chain = chain;
    chain->stage0_status =
        raphael_stage0_enter(payload, payload_size, &chain->context,
                             stage0_jump_cb);
    active_chain = NULL;
    chain->context_changed =
        memcmp(&chain->context, &chain->context_initial,
               sizeof chain->context) != 0;
}

static void expect_prepared_untouched(const e2e_chain_t *chain,
                                      const char *defect)
{
    check(memcmp(&chain->prepared, &chain->prepared_initial,
                 sizeof chain->prepared) == 0,
          defect);
    check(memcmp(chain->bootargs_buffer, chain->bootargs_initial,
                 sizeof chain->bootargs_buffer) == 0,
          defect);
}

static void expect_stage0_failure(e2e_chain_t *chain,
                                  const void *payload,
                                  uint64_t payload_size,
                                  raphael_boot_result_t expected,
                                  const char *defect)
{
    chain->fault = E2E_FAULT_NONE;
    chain_run(chain, payload, payload_size);
    check(chain->stage0_status == expected, defect);
    check(!chain->context_changed, defect);
    check(chain->stage0_jump_calls == 0u && chain->menu_calls == 0u &&
              chain->darwin_calls == 0u && chain->xnu_jump_calls == 0u,
          defect);
    expect_prepared_untouched(chain, defect);
}

static void expect_menu_failure(e2e_chain_t *chain,
                                raphael_boot_result_t expected,
                                const char *defect)
{
    check(chain->stage0_status == RAPHAEL_BOOT_OK, defect);
    check(chain->context_changed, defect);
    check(chain->stage0_jump_calls == 1u, defect);
    check(chain->menu_calls == 1u && chain->menu_status == expected, defect);
    check(memcmp(&chain->selection, &chain->selection_before_menu,
                 sizeof chain->selection) == 0,
          defect);
    check(chain->darwin_calls == 0u && chain->xnu_jump_calls == 0u, defect);
    expect_prepared_untouched(chain, defect);
}

static void expect_darwin_failure(e2e_chain_t *chain,
                                  raphael_boot_result_t expected,
                                  const char *defect)
{
    check(chain->stage0_status == RAPHAEL_BOOT_OK, defect);
    check(chain->context_changed, defect);
    check(chain->stage0_jump_calls == 1u, defect);
    check(chain->menu_calls == 1u &&
              chain->menu_status == RAPHAEL_BOOT_OK,
          defect);
    check(chain->darwin_calls == 1u && chain->darwin_status == expected,
          defect);
    check(chain->xnu_jump_calls == 0u, defect);
    expect_prepared_untouched(chain, defect);
}

static void expect_success(e2e_chain_t *chain,
                           const char *profile,
                           const char *bootargs,
                           uint32_t expected_regions,
                           uint64_t expected_next_entry,
                           uint64_t expected_kernel_entry,
                           const char *defect)
{
    uint32_t expected_size = (uint32_t)strlen(bootargs);

    check(chain->stage0_status == RAPHAEL_BOOT_OK, defect);
    check(chain->context_changed, defect);
    check(chain->stage0_jump_calls == 1u &&
              chain->stage0_entry == expected_next_entry,
          defect);
    check(chain->stage0_handoff_config == NULL &&
              chain->stage0_selected_profile_empty,
          defect);
    check(chain->menu_calls == 1u &&
              chain->menu_status == RAPHAEL_BOOT_OK,
          defect);
    check(chain->selection.version == RAPHAEL_BOOT_CONTRACT_VERSION, defect);
    check(string_equal(
              chain->work_menu.entries[chain->selection.primary_index].name,
              profile),
          defect);
    check(chain->darwin_calls == 1u &&
              chain->darwin_status == RAPHAEL_BOOT_OK,
          defect);
    check(chain->xnu_jump_calls == 1u, defect);
    check(chain->xnu_entry == expected_kernel_entry, defect);
    check(chain->xnu_handoff_ptr == &chain->prepared.handoff, defect);
    check(chain->xnu_bootargs_ptr == chain->bootargs_buffer, defect);
    check(!chain->xnu_bootargs_overflow, defect);
    check(chain->xnu_bootargs_size == expected_size, defect);
    check(string_equal(chain->xnu_bootargs, bootargs), defect);
    check(chain->prepared.bootargs.data == chain->bootargs_buffer &&
              chain->prepared.bootargs.size == expected_size,
          defect);
    check(chain->prepared.kernel_entry == expected_kernel_entry, defect);
    check(chain->xnu_handoff.version == RAPHAEL_BOOT_CONTRACT_VERSION &&
              chain->xnu_handoff.struct_size ==
                  (uint32_t)sizeof(raphael_boot_handoff_t),
          defect);
    check(chain->xnu_handoff.memory_map.version ==
                  RAPHAEL_BOOT_CONTRACT_VERSION &&
              chain->xnu_handoff.memory_map.region_count == expected_regions,
          defect);
    check(chain->xnu_handoff.adt.base ==
                  chain->stage0_handoff.adt.base &&
              chain->xnu_handoff.adt.size ==
                  chain->stage0_handoff.adt.size,
          defect);
    check(chain->xnu_handoff.config == &chain->work_boot_config, defect);
    check(string_equal(chain->xnu_handoff.selected_profile, profile),
          defect);
    check(chain->xnu_handoff.reserved[0] == 0u &&
              chain->xnu_handoff.reserved[1] == 0u,
          defect);
    check(chain->context.handoff.memory_map.region_count == expected_regions,
          defect);
}

static void test_success_none_default_daily(void)
{
    e2e_chain_t chain;
    e2e_payload_t payload;

    chain_init(&chain);
    payload_default(&payload);
    chain_run(&chain, &payload, payload.size);
    expect_success(&chain, "daily", E2E_DAILY_BOOTARGS, 4u, E2E_NEXT_ENTRY,
                   E2E_KERNEL_ENTRY,
                   "NONE payload must default to daily profile end-to-end");
    check(chain.stage0_request.kind == RAPHAEL_BOOT_REQUEST_NONE &&
              chain.stage0_request.version == RAPHAEL_BOOT_CONTRACT_VERSION &&
              bytes_all_equal((const unsigned char *)chain.stage0_request.profile,
                              RAPHAEL_BOOT_PROFILE_NAME_MAX, 0u),
          "stage0 must forward the NONE request unchanged");
    check(chain.selection.primary_index == 0u &&
              chain.selection.candidate_count == 2u &&
              chain.selection.candidate_indices[0] == 0u &&
              chain.selection.candidate_indices[1] == 2u,
          "daily selection must keep recovery as the next fallback candidate");
}

static void test_success_profile_priority_debug(void)
{
    e2e_chain_t chain;
    e2e_payload_t payload;

    chain_init(&chain);
    payload_default(&payload);
    payload_set_profile(&payload, "debug");
    chain_run(&chain, &payload, payload.size);
    expect_success(&chain, "debug", E2E_DEBUG_BOOTARGS, 4u, E2E_NEXT_ENTRY,
                   E2E_KERNEL_ENTRY,
                   "PROFILE debug payload must outrank the daily default");
    check(chain.stage0_request.kind == RAPHAEL_BOOT_REQUEST_PROFILE &&
              string_equal(chain.stage0_request.profile, "debug"),
          "stage0 must forward PROFILE debug unchanged to boot/menu");
    check(chain.selection.primary_index == 1u &&
              chain.selection.candidate_count == 2u &&
              chain.selection.candidate_indices[0] == 1u &&
              chain.selection.candidate_indices[1] == 2u,
          "debug selection must exclude duplicate primary from fallbacks");
}

static void test_success_profile_recovery(void)
{
    e2e_chain_t chain;
    e2e_payload_t payload;

    chain_init(&chain);
    payload_default(&payload);
    payload_set_profile(&payload, "recovery");
    chain_run(&chain, &payload, payload.size);
    expect_success(&chain, "recovery", "", 4u, E2E_NEXT_ENTRY,
                   E2E_KERNEL_ENTRY,
                   "PROFILE recovery payload must select recovery");
    check(chain.bootargs_buffer[0] == '\0' &&
              chain.prepared.bootargs.size == 0u &&
              chain.prepared.bootargs_count == 0u,
          "empty recovery profile must hand off empty NUL-terminated bootargs");
    check(chain.selection.primary_index == 2u &&
              chain.selection.candidate_count == 1u &&
              chain.selection.candidate_indices[0] == 2u,
          "recovery primary must not be duplicated as its own fallback");
}

static void test_unknown_profile_explicit_failure(void)
{
    e2e_chain_t chain;
    e2e_payload_t payload;

    chain_init(&chain);
    payload_default(&payload);
    payload_set_profile(&payload, "bogus");
    chain_run(&chain, &payload, payload.size);
    expect_menu_failure(&chain, RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE,
                        "unknown PROFILE request must fail explicitly without "
                        "falling back to daily");
    check(chain.stage0_request.kind == RAPHAEL_BOOT_REQUEST_PROFILE &&
              string_equal(chain.stage0_request.profile, "bogus"),
          "stage0 must forward the unknown one-shot profile to boot/menu");
}

static void test_max_regions_and_33_rejected(void)
{
    e2e_chain_t chain;
    e2e_payload_t payload;
    raphael_boot_memory_region_t *regions;
    raphael_stage0_payload_header_t *header;
    uint64_t kernel_entry = 0u;

    chain_init(&chain);
    payload_build_max_regions(&payload, RAPHAEL_BOOT_MAX_MEMORY_REGIONS,
                              &kernel_entry);
    chain.kernel_entry = kernel_entry;
    chain_run(&chain, &payload, payload.size);
    expect_success(&chain, "daily", E2E_DAILY_BOOTARGS,
                   RAPHAEL_BOOT_MAX_MEMORY_REGIONS,
                   payload_header(&payload)->next_entry, kernel_entry,
                   "maximum 32 adjacent regions must pass the whole chain");
    check(chain.stage0_handoff.memory_map.region_count ==
              RAPHAEL_BOOT_MAX_MEMORY_REGIONS,
          "stage0 handoff must preserve the maximum region count");

    payload_build_max_regions(&payload, RAPHAEL_BOOT_MAX_MEMORY_REGIONS + 1u,
                              NULL);
    expect_stage0_failure(&chain, &payload, payload.size,
                          RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                          "33 regions must be rejected by stage0");

    /* Keep header/table consistent but drop one region's presence. */
    payload_build_max_regions(&payload, RAPHAEL_BOOT_MAX_MEMORY_REGIONS,
                              NULL);
    header = payload_header(&payload);
    regions = payload_regions(&payload);
    header->region_count = 0u;
    header->total_size = (uint32_t)sizeof(*header);
    payload.size = header->total_size;
    (void)regions;
    expect_stage0_failure(&chain, &payload, payload.size,
                          RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                          "zero-region payload must be rejected by stage0");
}

static void test_boundary_acceptance(void)
{
    e2e_chain_t chain;
    e2e_payload_t payload;

    chain_init(&chain);
    payload_build_boundary(&payload);
    chain.kernel_entry = 0x80002000u;
    chain_run(&chain, &payload, payload.size);
    expect_success(&chain, "daily", E2E_DAILY_BOOTARGS, 3u,
                   payload_header(&payload)->next_entry, 0x80002000u,
                   "endpoint boundaries (last 4 bytes entry, ADT exact fill, "
                   "adjacent regions) must be accepted");

    payload_build_boundary(&payload);
    payload_header(&payload)->next_entry =
        payload_header(&payload)->next_entry + 1u;
    expect_stage0_failure(&chain, &payload, payload.size,
                          RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                          "misaligned boundary next_entry must be rejected");
}

static void test_stage0_invalid_payloads(void)
{
    e2e_chain_t chain;
    e2e_payload_t payload;
    raphael_stage0_payload_header_t *header;
    raphael_boot_memory_region_t *regions;

    chain_init(&chain);

    payload_default(&payload);
    payload_header(&payload)->magic = 0x12345678u;
    expect_stage0_failure(&chain, &payload, payload.size,
                          RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                          "bad payload magic must be rejected");

    payload_default(&payload);
    payload_header(&payload)->format_version = 2u;
    expect_stage0_failure(&chain, &payload, payload.size,
                          RAPHAEL_BOOT_ERR_BAD_VERSION,
                          "bad payload format version must be rejected");

    payload_default(&payload);
    payload_header(&payload)->request.version = 2u;
    expect_stage0_failure(&chain, &payload, payload.size,
                          RAPHAEL_BOOT_ERR_BAD_VERSION,
                          "bad request contract version must be rejected");

    payload_default(&payload);
    expect_stage0_failure(&chain, &payload, payload.size - 1u,
                          RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                          "truncated payload must be rejected");

    payload_default(&payload);
    expect_stage0_failure(&chain, &payload, payload.size + 8u,
                          RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                          "payload size larger than total_size must be rejected");

    payload_default(&payload);
    payload_header(&payload)->flags = 1u;
    expect_stage0_failure(&chain, &payload, payload.size,
                          RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                          "non-zero payload flags must be rejected");

    payload_default(&payload);
    payload_header(&payload)->reserved = 1u;
    expect_stage0_failure(&chain, &payload, payload.size,
                          RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                          "non-zero payload reserved field must be rejected");

    payload_default(&payload);
    payload_header(&payload)->region_count = 0u;
    payload_header(&payload)->total_size =
        (uint32_t)sizeof(raphael_stage0_payload_header_t);
    payload.size = payload_header(&payload)->total_size;
    expect_stage0_failure(&chain, &payload, payload.size,
                          RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                          "zero region_count must be rejected");

    payload_default(&payload);
    regions = payload_regions(&payload);
    regions[0].size = 0u;
    expect_stage0_failure(&chain, &payload, payload.size,
                          RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                          "zero-size region must be rejected");

    payload_default(&payload);
    regions = payload_regions(&payload);
    regions[1].kind = 5u;
    expect_stage0_failure(&chain, &payload, payload.size,
                          RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                          "unknown region kind must be rejected");

    payload_default(&payload);
    regions = payload_regions(&payload);
    regions[1].attributes = 1u;
    expect_stage0_failure(&chain, &payload, payload.size,
                          RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                          "non-zero region attributes must be rejected");

    payload_default(&payload);
    regions = payload_regions(&payload);
    regions[1].base = 0xfffffffffffff000u;
    regions[1].size = 0x2000u;
    expect_stage0_failure(&chain, &payload, payload.size,
                          RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                          "region base+size overflow must be rejected");

    payload_default(&payload);
    regions = payload_regions(&payload);
    regions[1].base = regions[0].base;
    expect_stage0_failure(&chain, &payload, payload.size,
                          RAPHAEL_BOOT_ERR_OVERLAP,
                          "overlapping regions must be rejected");

    payload_default(&payload);
    header = payload_header(&payload);
    header->next_entry = E2E_NEXT_ENTRY + 1u;
    expect_stage0_failure(&chain, &payload, payload.size,
                          RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                          "misaligned next_entry must be rejected");

    payload_default(&payload);
    payload_header(&payload)->next_entry = 0u;
    expect_stage0_failure(&chain, &payload, payload.size,
                          RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                          "zero next_entry must be rejected");

    payload_default(&payload);
    payload_header(&payload)->next_entry = E2E_KERNEL_BASE;
    expect_stage0_failure(&chain, &payload, payload.size,
                          RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                          "next_entry inside KERNEL region must be rejected");

    payload_default(&payload);
    payload_header(&payload)->next_entry =
        payload_header(&payload)->adt_base;
    expect_stage0_failure(&chain, &payload, payload.size,
                          RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                          "next_entry inside ADT region must be rejected");

    payload_default(&payload);
    payload_header(&payload)->next_entry =
        E2E_USABLE_BASE + E2E_USABLE_SIZE - 3u;
    expect_stage0_failure(&chain, &payload, payload.size,
                          RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                          "next_entry without 4 instruction bytes must be rejected");

    payload_default(&payload);
    payload_header(&payload)->next_entry = 0xa0000000u;
    expect_stage0_failure(&chain, &payload, payload.size,
                          RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                          "next_entry outside every region must be rejected");

    payload_default(&payload);
    payload_header(&payload)->adt_base = 0u;
    expect_stage0_failure(&chain, &payload, payload.size,
                          RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                          "zero ADT base must be rejected");

    payload_default(&payload);
    payload_header(&payload)->adt_size = 0u;
    expect_stage0_failure(&chain, &payload, payload.size,
                          RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                          "zero ADT size must be rejected");

    payload_default(&payload);
    payload_header(&payload)->adt_base = E2E_ADT_BASE + E2E_ADT_REGION_SIZE;
    expect_stage0_failure(&chain, &payload, payload.size,
                          RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                          "ADT outside its region must be rejected");

    payload_default(&payload);
    payload_header(&payload)->adt_base = 0xfffffffffffff000u;
    payload_header(&payload)->adt_size = 0x2000u;
    expect_stage0_failure(&chain, &payload, payload.size,
                          RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                          "ADT overflow must be rejected");

    payload_default(&payload);
    regions = payload_regions(&payload);
    regions[2].kind = RAPHAEL_BOOT_MEMORY_RESERVED;
    expect_stage0_failure(&chain, &payload, payload.size,
                          RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                          "ADT not covered by an ADT region must be rejected");

    payload_default(&payload);
    payload_header(&payload)->request.kind = 2u;
    expect_stage0_failure(&chain, &payload, payload.size,
                          RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
                          "invalid request kind must be rejected");

    payload_default(&payload);
    payload_header(&payload)->request.profile[0] = 'x';
    expect_stage0_failure(&chain, &payload, payload.size,
                          RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
                          "NONE request with a profile name must be rejected");

    payload_default(&payload);
    payload_header(&payload)->request.kind = RAPHAEL_BOOT_REQUEST_PROFILE;
    expect_stage0_failure(&chain, &payload, payload.size,
                          RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
                          "PROFILE request with an empty name must be rejected");

    payload_default(&payload);
    payload_set_profile(&payload, "toolongprofilename");
    memset(payload_header(&payload)->request.profile, 'a',
           RAPHAEL_BOOT_PROFILE_NAME_MAX);
    expect_stage0_failure(&chain, &payload, payload.size,
                          RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
                          "unterminated 16-byte PROFILE name must be rejected");

    payload_default(&payload);
    payload_set_profile(&payload, "debug");
    payload_header(&payload)->request.profile[7] = 'x';
    expect_stage0_failure(&chain, &payload, payload.size,
                          RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
                          "non-zero profile padding after NUL must be rejected");

    payload_default(&payload);
    expect_stage0_failure(&chain, payload.bytes + 1u, payload.size,
                          RAPHAEL_BOOT_ERR_BAD_ALIGNMENT,
                          "misaligned payload pointer must be rejected");
}

static void test_direct_argument_failures(void)
{
    e2e_payload_t payload;
    _Alignas(RAPHAEL_BOOT_HANDOFF_ALIGN)
    uint8_t context_storage[sizeof(raphael_stage0_context_t) + 8u];
    raphael_stage0_context_t *misaligned_context;
    raphael_stage0_context_t context;
    raphael_boot_result_t result;

    payload_default(&payload);
    memset(context_storage, 0xA5, sizeof context_storage);
    misaligned_context =
        (raphael_stage0_context_t *)(void *)(context_storage + 4u);
    active_chain = NULL;
    result = raphael_stage0_enter(&payload, payload.size, misaligned_context,
                                  stage0_jump_cb);
    check(result == RAPHAEL_BOOT_ERR_BAD_ALIGNMENT,
          "misaligned context storage must be rejected");
    check(bytes_all_equal(context_storage, sizeof context_storage, 0xA5u),
          "misaligned context failure must not mutate caller storage");

    memset(&context, 0xA5, sizeof context);
    result = raphael_stage0_enter(NULL, payload.size, &context, stage0_jump_cb);
    check(result == RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
          "NULL payload pointer must be rejected");
    result = raphael_stage0_enter(&payload, 0u, &context, stage0_jump_cb);
    check(result == RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
          "zero payload size must be rejected");
    result = raphael_stage0_enter(&payload, payload.size, &context, NULL);
    check(result == RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
          "NULL stage0 jump callback must be rejected");
    check(bytes_all_equal((const unsigned char *)&context, sizeof context,
                          0xA5u),
          "stage0 argument failures must not mutate caller storage");
}

static void test_menu_failures(void)
{
    e2e_chain_t chain;
    e2e_payload_t payload;

    chain_init(&chain);
    payload_default(&payload);

    chain.fault = E2E_FAULT_MENU_BAD_VERSION;
    chain_run(&chain, &payload, payload.size);
    expect_menu_failure(&chain, RAPHAEL_BOOT_ERR_BAD_VERSION,
                        "menu bad config version must stop before darwin/xnu");

    chain.fault = E2E_FAULT_MENU_DUPLICATE_ENTRY;
    chain_run(&chain, &payload, payload.size);
    expect_menu_failure(&chain, RAPHAEL_BOOT_ERR_DUPLICATE_ENTRY,
                        "menu duplicate entry must stop before darwin/xnu");

    chain.fault = E2E_FAULT_MENU_UNKNOWN_DEFAULT;
    chain_run(&chain, &payload, payload.size);
    expect_menu_failure(&chain, RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE,
                        "menu unknown default must stop before darwin/xnu");
}

static void test_darwin_failures(void)
{
    e2e_chain_t chain;
    e2e_payload_t payload;

    chain_init(&chain);
    payload_default(&payload);

    chain.fault = E2E_FAULT_DARWIN_ENTRY_MISALIGNED;
    chain_run(&chain, &payload, payload.size);
    expect_darwin_failure(&chain, RAPHAEL_BOOT_ERR_BAD_ALIGNMENT,
                          "darwin misaligned kernel entry must not jump");

    chain.fault = E2E_FAULT_DARWIN_ENTRY_OUTSIDE;
    chain_run(&chain, &payload, payload.size);
    expect_darwin_failure(&chain, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                          "darwin entry outside KERNEL region must not jump");

    chain.fault = E2E_FAULT_DARWIN_ADT_UNALIGNED;
    chain_run(&chain, &payload, payload.size);
    expect_darwin_failure(&chain, RAPHAEL_BOOT_ERR_BAD_ALIGNMENT,
                          "darwin misaligned ADT base must not jump");

    chain.fault = E2E_FAULT_DARWIN_ADT_EMPTY;
    chain_run(&chain, &payload, payload.size);
    expect_darwin_failure(&chain, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                          "darwin empty ADT must not jump");

    chain.fault = E2E_FAULT_DARWIN_MAP_VERSION;
    chain_run(&chain, &payload, payload.size);
    expect_darwin_failure(&chain, RAPHAEL_BOOT_ERR_BAD_VERSION,
                          "darwin bad memory-map version must not jump");

    chain.fault = E2E_FAULT_DARWIN_MAP_OVERLAP;
    chain_run(&chain, &payload, payload.size);
    expect_darwin_failure(&chain, RAPHAEL_BOOT_ERR_OVERLAP,
                          "darwin overlapping memory map must not jump");

    chain.fault = E2E_FAULT_DARWIN_DROP_PROFILE;
    chain_run(&chain, &payload, payload.size);
    expect_darwin_failure(&chain, RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE,
                          "darwin missing selected profile must not jump");

    chain.fault = E2E_FAULT_DARWIN_DUP_PROFILE;
    chain_run(&chain, &payload, payload.size);
    expect_darwin_failure(&chain, RAPHAEL_BOOT_ERR_DUPLICATE_ENTRY,
                          "darwin duplicate boot profile must not jump");

    chain.fault = E2E_FAULT_DARWIN_BAD_BOOTARG;
    chain_run(&chain, &payload, payload.size);
    expect_darwin_failure(&chain, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                          "darwin malformed bootarg must not jump");

    chain.fault = E2E_FAULT_DARWIN_BOOTARGS_TOO_SMALL;
    chain_run(&chain, &payload, payload.size);
    expect_darwin_failure(&chain, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                          "darwin too-small bootargs buffer must not jump");
}

int main(void)
{
    test_success_none_default_daily();
    test_success_profile_priority_debug();
    test_success_profile_recovery();
    test_unknown_profile_explicit_failure();
    test_max_regions_and_33_rejected();
    test_boundary_acceptance();
    test_stage0_invalid_payloads();
    test_direct_argument_failures();
    test_menu_failures();
    test_darwin_failures();

    if (failures != 0) {
        fprintf(stderr, "e2e_host: FAIL (%d failure(s))\n", failures);
        return 1;
    }
    printf("e2e_host: PASS\n");
    return 0;
}
