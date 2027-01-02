/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for boot/darwin minimal DarwinLoader/DarwinBoot handoff (T-M1-08).
 *
 * Each check prints the defect it catches:
 *   - bootargs assembled in wrong order, with wrong separator, wrong quoting
 *     or wrong backslash/quote escaping;
 *   - accepting empty/duplicate/malformed tokens, illegal name/value bytes,
 *     token-count mismatches or non-canonical empty bootargs encoding;
 *   - selecting the wrong profile (menu selection/one-shot request result not
 *     honoured, selected profile missing from boot config silently accepted);
 *   - accepting bad memory-map versions/counts/kinds/attributes/overflow or
 *     overlapping regions (including RESERVED/ADT/KERNEL overlaps);
 *   - accepting NULL/unaligned/zero/overflowing/out-of-region ADT or a bad
 *     kernel entry outside a KERNEL region;
 *   - writing partial bootargs/out_prepared on failure or invoking the jump
 *     callback on failure;
 *   - handoff contract version/struct_size/field layout regressions.
 */
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "boot_menu.h"
#include "darwin.h"
#include "raphael_boot_contract.h"
#include "xnu_boot_args.h"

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

typedef struct boot_fixture {
    char blob[512];
    uint32_t blob_len;
    raphael_boot_profile_t profiles[RAPHAEL_BOOT_MAX_PROFILES];
    raphael_boot_config_t config;
} boot_fixture_t;

static void boot_fixture_reset(boot_fixture_t *fixture, uint32_t profile_count)
{
    memset(fixture, 0, sizeof *fixture);
    fixture->config.version = RAPHAEL_BOOT_CONTRACT_VERSION;
    fixture->config.profile_count = profile_count;
    fixture->config.profiles = fixture->profiles;
    fixture->config.bootargs.data = NULL;
    fixture->config.bootargs.size = 0u;
    fixture->config.bootargs.reserved = 0u;
}

static void boot_fixture_add_token(boot_fixture_t *fixture, const char *token)
{
    size_t length = strlen(token);

    if (fixture->blob_len + length + 1u > sizeof fixture->blob) {
        check(0, "test fixture blob overflow");
        return;
    }
    memcpy(fixture->blob + fixture->blob_len, token, length);
    fixture->blob_len += (uint32_t)length;
    fixture->blob[fixture->blob_len++] = '\0';
}

static void boot_fixture_finalize(boot_fixture_t *fixture)
{
    if (fixture->blob_len == 0u) {
        fixture->config.bootargs.data = NULL;
        fixture->config.bootargs.size = 0u;
    } else {
        fixture->config.bootargs.data = fixture->blob;
        fixture->config.bootargs.size = fixture->blob_len;
    }
}

static void boot_fixture_default(boot_fixture_t *fixture)
{
    boot_fixture_reset(fixture, 3u);
    set_text(fixture->profiles[0].name, sizeof fixture->profiles[0].name,
             "daily");
    fixture->profiles[0].bootargs_count = 3u;
    set_text(fixture->profiles[1].name, sizeof fixture->profiles[1].name,
             "debug");
    fixture->profiles[1].bootargs_count = 2u;
    set_text(fixture->profiles[2].name, sizeof fixture->profiles[2].name,
             "recovery");
    fixture->profiles[2].bootargs_count = 0u;
    boot_fixture_add_token(fixture, "z=1");
    boot_fixture_add_token(fixture, "flag");
    boot_fixture_add_token(fixture, "label=a b\"c\\d");
    boot_fixture_add_token(fixture, "wifi_loud=1");
    boot_fixture_add_token(fixture, "label=x");
    boot_fixture_finalize(fixture);
}

static void boot_fixture_single(boot_fixture_t *fixture,
                                const char *const *tokens,
                                uint32_t token_count)
{
    uint32_t index;

    boot_fixture_reset(fixture, 1u);
    set_text(fixture->profiles[0].name, sizeof fixture->profiles[0].name,
             "daily");
    fixture->profiles[0].bootargs_count = token_count;
    for (index = 0; index < token_count; index++) {
        boot_fixture_add_token(fixture, tokens[index]);
    }
    boot_fixture_finalize(fixture);
}

static void boot_fixture_raw_single(boot_fixture_t *fixture,
                                    const char *raw,
                                    uint32_t raw_size,
                                    uint32_t token_count)
{
    boot_fixture_reset(fixture, 1u);
    set_text(fixture->profiles[0].name, sizeof fixture->profiles[0].name,
             "daily");
    fixture->profiles[0].bootargs_count = token_count;
    memcpy(fixture->blob, raw, raw_size);
    fixture->blob_len = raw_size;
    fixture->config.bootargs.data = raw_size == 0u ? NULL : fixture->blob;
    fixture->config.bootargs.size = raw_size;
}

static void menu_default(raphael_boot_menu_config_t *menu)
{
    memset(menu, 0, sizeof *menu);
    menu->version = RAPHAEL_BOOT_CONTRACT_VERSION;
    menu->entry_count = 3u;
    set_text(menu->entries[0].name, sizeof menu->entries[0].name, "daily");
    set_text(menu->entries[1].name, sizeof menu->entries[1].name, "debug");
    set_text(menu->entries[2].name, sizeof menu->entries[2].name,
             "recovery");
    set_text(menu->default_profile, sizeof menu->default_profile, "daily");
    menu->fallback_count = 1u;
    set_text(menu->fallback_order[0], sizeof menu->fallback_order[0],
             "recovery");
}

static raphael_boot_menu_selection_t
select_profile(const raphael_boot_menu_config_t *menu, const char *requested)
{
    raphael_boot_request_t request;
    raphael_boot_menu_selection_t selection;
    raphael_boot_result_t status;

    memset(&request, 0, sizeof request);
    request.version = RAPHAEL_BOOT_CONTRACT_VERSION;
    request.kind = RAPHAEL_BOOT_REQUEST_NONE;
    if (requested != NULL) {
        request.kind = RAPHAEL_BOOT_REQUEST_PROFILE;
        set_text(request.profile, sizeof request.profile, requested);
    }
    memset(&selection, 0, sizeof selection);
    status = boot_menu_select(menu, &request, &selection);
    if (status != RAPHAEL_BOOT_OK) {
        fprintf(stderr, "FAIL: menu selection fixture (%s) status=%d\n",
                requested != NULL ? requested : "default", (int)status);
        failures++;
    }
    return selection;
}

typedef struct map_fixture {
    raphael_boot_memory_region_t regions[8];
    raphael_boot_memory_map_t map;
    raphael_boot_adt_region_t adt;
    uint64_t kernel_entry;
} map_fixture_t;

static void map_fixture_init(map_fixture_t *fixture,
                             void *adt_base,
                             uint64_t adt_size)
{
    memset(fixture, 0, sizeof *fixture);
    fixture->regions[0].base = 0x10000000u;
    fixture->regions[0].size = 0x100000u;
    fixture->regions[0].kind = RAPHAEL_BOOT_MEMORY_USABLE;
    fixture->regions[1].base = 0x20000000u;
    fixture->regions[1].size = 0x10000u;
    fixture->regions[1].kind = RAPHAEL_BOOT_MEMORY_RESERVED;
    fixture->regions[2].base = 0x80000000u;
    fixture->regions[2].size = 0x100000u;
    fixture->regions[2].kind = RAPHAEL_BOOT_MEMORY_BOOTLOADER;
    fixture->regions[3].base = 0x90000000u;
    fixture->regions[3].size = 0x100000u;
    fixture->regions[3].kind = RAPHAEL_BOOT_MEMORY_KERNEL;
    fixture->regions[4].base = (uint64_t)(uintptr_t)adt_base;
    fixture->regions[4].size = adt_size;
    fixture->regions[4].kind = RAPHAEL_BOOT_MEMORY_ADT;
    fixture->map.version = RAPHAEL_BOOT_CONTRACT_VERSION;
    fixture->map.region_count = 5u;
    fixture->map.regions = fixture->regions;
    fixture->adt.base = adt_base;
    fixture->adt.size = adt_size;
    fixture->kernel_entry = 0x90000000u;
}

typedef struct valid_context {
    _Alignas(8) uint8_t adt_storage[64];
    char bootargs_buffer[128];
    raphael_boot_menu_config_t menu;
    raphael_boot_menu_selection_t selection;
    boot_fixture_t boot;
    map_fixture_t map;
    raphael_darwin_request_t request;
} valid_context_t;

static void valid_context_init(valid_context_t *context)
{
    uint32_t index;

    memset(context, 0, sizeof *context);
    for (index = 0; index < sizeof context->adt_storage; index++) {
        context->adt_storage[index] = (uint8_t)(0x30u + index);
    }
    for (index = 0; index < sizeof context->bootargs_buffer; index++) {
        context->bootargs_buffer[index] = (char)0xEE;
    }
    menu_default(&context->menu);
    context->selection = select_profile(&context->menu, NULL);
    boot_fixture_default(&context->boot);
    map_fixture_init(&context->map, context->adt_storage,
                     (uint64_t)sizeof context->adt_storage);
    context->request.menu_config = &context->menu;
    context->request.selection = &context->selection;
    context->request.boot_config = &context->boot.config;
    context->request.memory_map = &context->map.map;
    context->request.adt = context->map.adt;
    context->request.kernel_entry = context->map.kernel_entry;
    context->request.bootargs_buffer = context->bootargs_buffer;
    context->request.bootargs_capacity = sizeof context->bootargs_buffer;
}

static void expect_assemble_failure(const raphael_boot_menu_config_t *menu,
                                    const raphael_boot_menu_selection_t *selection,
                                    const raphael_boot_config_t *config,
                                    raphael_boot_result_t expected,
                                    const char *defect)
{
    char buffer[128];
    char buffer_snapshot[128];
    raphael_boot_bootargs_t out;
    raphael_boot_bootargs_t out_snapshot;
    uint32_t count = 0x12345678u;
    raphael_boot_result_t status;

    memset(buffer, 0xCC, sizeof buffer);
    memcpy(buffer_snapshot, buffer, sizeof buffer);
    memset(&out, 0xDD, sizeof out);
    out_snapshot = out;
    status = raphael_darwin_assemble_bootargs(
        menu, selection, config, buffer, sizeof buffer, &out, &count);
    check(status == expected, defect);
    check(memcmp(buffer, buffer_snapshot, sizeof buffer) == 0 &&
              memcmp(&out, &out_snapshot, sizeof out) == 0 &&
              count == 0x12345678u,
          "failed bootargs assembly must leave outputs/buffer untouched");
}

static void expect_prepare_failure(const raphael_darwin_request_t *request,
                                   raphael_boot_result_t expected,
                                   const char *defect)
{
    _Alignas(8) raphael_darwin_prepared_t prepared;
    _Alignas(8) raphael_darwin_prepared_t snapshot;
    char buffer_snapshot[128];
    uint64_t copy_count = 0u;
    raphael_boot_result_t status;

    if (request->bootargs_buffer != NULL && request->bootargs_capacity > 0u) {
        copy_count = request->bootargs_capacity;
        if (copy_count > sizeof buffer_snapshot) {
            copy_count = sizeof buffer_snapshot;
        }
        memcpy(buffer_snapshot, request->bootargs_buffer, (size_t)copy_count);
    }
    memset(&prepared, 0xA5, sizeof prepared);
    snapshot = prepared;
    status = raphael_darwin_prepare(request, &prepared);
    check(status == expected, defect);
    check(memcmp(&prepared, &snapshot, sizeof prepared) == 0,
          "failed prepare must leave out_prepared untouched");
    if (copy_count > 0u) {
        check(memcmp(request->bootargs_buffer, buffer_snapshot,
                     (size_t)copy_count) == 0,
              "failed prepare must leave bootargs buffer untouched");
    }
}

typedef struct jump_record {
    uint32_t calls;
    uint64_t entry;
    const raphael_boot_handoff_t *handoff;
    const char *bootargs;
    uint32_t bootargs_size;
    char bootargs_copy[128];
} jump_record_t;

static jump_record_t *current_jump_record;

static void recording_jump(uint64_t entry,
                           const raphael_boot_handoff_t *handoff,
                           const char *bootargs,
                           uint32_t bootargs_size)
{
    jump_record_t *record = current_jump_record;

    record->calls++;
    record->entry = entry;
    record->handoff = handoff;
    record->bootargs = bootargs;
    record->bootargs_size = bootargs_size;
    if (bootargs_size + 1u < sizeof record->bootargs_copy) {
        memcpy(record->bootargs_copy, bootargs, bootargs_size);
        record->bootargs_copy[bootargs_size] = '\0';
    }
}

static void test_contract_layout(void)
{
    raphael_darwin_request_t request;
    raphael_darwin_fixed_request_t fixed_request;
    raphael_darwin_prepared_t prepared;

    check(RAPHAEL_BOOT_CONTRACT_VERSION == 1u,
          "boot contract ABI version must stay 1");
    check(sizeof(raphael_darwin_request_t) == 72u &&
              offsetof(raphael_darwin_request_t, adt) == 32u &&
              offsetof(raphael_darwin_request_t, kernel_entry) == 48u,
          "darwin request ABI layout mismatch");
    check(sizeof(raphael_darwin_fixed_request_t) == 64u &&
              offsetof(raphael_darwin_fixed_request_t, boot_config) == 0u &&
              offsetof(raphael_darwin_fixed_request_t, request) == 8u &&
              offsetof(raphael_darwin_fixed_request_t, memory_map) == 16u &&
              offsetof(raphael_darwin_fixed_request_t, adt) == 24u &&
              offsetof(raphael_darwin_fixed_request_t, kernel_entry) == 40u &&
              offsetof(raphael_darwin_fixed_request_t, bootargs_buffer) == 48u &&
              offsetof(raphael_darwin_fixed_request_t, bootargs_capacity) == 56u,
          "darwin fixed-profile request ABI layout mismatch");
    check(sizeof(raphael_darwin_prepared_t) == 104u &&
              offsetof(raphael_darwin_prepared_t, handoff) == 0u &&
              offsetof(raphael_darwin_prepared_t, bootargs) == 72u &&
              offsetof(raphael_darwin_prepared_t, kernel_entry) == 88u &&
              offsetof(raphael_darwin_prepared_t, bootargs_count) == 96u,
          "darwin prepared ABI layout mismatch");
    check(sizeof(request) == 72u && sizeof(fixed_request) == 64u &&
              sizeof(prepared) == 104u,
          "darwin struct sizes changed");
}

static void test_default_and_one_shot_selection(void)
{
    valid_context_t context;
    _Alignas(8) raphael_darwin_prepared_t prepared;
    _Alignas(8) raphael_darwin_prepared_t first_prepared;
    _Alignas(8) raphael_darwin_prepared_t second_prepared;
    char first_buffer[sizeof context.bootargs_buffer];
    char second_buffer[sizeof context.bootargs_buffer];
    raphael_boot_result_t status;
    const char *daily_expected =
        "z=1 flag label=\"a b\\\"c\\\\d\"";
    raphael_boot_menu_selection_t debug_selection;
    raphael_boot_menu_selection_t recovery_selection;

    valid_context_init(&context);
    memset(&prepared, 0, sizeof prepared);
    status = raphael_darwin_prepare(&context.request, &prepared);
    check(status == RAPHAEL_BOOT_OK,
          "default daily profile handoff must succeed");
    if (status == RAPHAEL_BOOT_OK) {
        check(prepared.handoff.version == RAPHAEL_BOOT_CONTRACT_VERSION &&
                  prepared.handoff.struct_size ==
                      sizeof(raphael_boot_handoff_t),
              "handoff must carry contract version and exact struct_size");
        check(prepared.handoff.memory_map.version ==
                      RAPHAEL_BOOT_CONTRACT_VERSION &&
                  prepared.handoff.memory_map.region_count == 5u &&
                  prepared.handoff.memory_map.regions ==
                      context.map.map.regions &&
                  prepared.handoff.memory_map.regions[1].kind ==
                      RAPHAEL_BOOT_MEMORY_RESERVED,
              "handoff must preserve the validated memory map and reserved regions");
        check(prepared.handoff.adt.base == context.map.adt.base &&
                  prepared.handoff.adt.size == context.map.adt.size,
              "handoff must preserve ADT base/size unchanged");
        check(prepared.handoff.config == &context.boot.config,
              "handoff must reference the boot config");
        check(strcmp(prepared.handoff.selected_profile, "daily") == 0,
              "default selection must resolve to daily profile");
        check(prepared.handoff.reserved[0] == 0u &&
                  prepared.handoff.reserved[1] == 0u,
              "handoff reserved fields must be zero");
        check(prepared.bootargs.data == context.bootargs_buffer &&
                  prepared.bootargs.reserved == 0u &&
                  prepared.bootargs.size == strlen(daily_expected) &&
                  prepared.bootargs_count == 3u,
              "daily bootargs metadata mismatch");
        check(strcmp(context.bootargs_buffer, daily_expected) == 0,
              "daily bootargs order/quoting/escaping mismatch");
        check(prepared.kernel_entry == context.map.kernel_entry &&
                  prepared.reserved == 0u,
              "prepared kernel entry/reserved mismatch");
    }

    memset(first_buffer, 0x11, sizeof first_buffer);
    memset(second_buffer, 0x22, sizeof second_buffer);
    context.request.bootargs_buffer = first_buffer;
    context.request.bootargs_capacity = sizeof first_buffer;
    memset(&first_prepared, 0, sizeof first_prepared);
    check(raphael_darwin_prepare(&context.request, &first_prepared) ==
              RAPHAEL_BOOT_OK,
          "first deterministic prepare must succeed");
    context.request.bootargs_buffer = second_buffer;
    context.request.bootargs_capacity = sizeof second_buffer;
    memset(&second_prepared, 0, sizeof second_prepared);
    check(raphael_darwin_prepare(&context.request, &second_prepared) ==
              RAPHAEL_BOOT_OK,
          "second deterministic prepare must succeed");
    check(memcmp(&first_prepared.handoff, &second_prepared.handoff,
                 sizeof first_prepared.handoff) == 0 &&
              first_prepared.kernel_entry == second_prepared.kernel_entry &&
              first_prepared.bootargs.size ==
                  second_prepared.bootargs.size &&
              first_prepared.bootargs.reserved == 0u &&
              second_prepared.bootargs.reserved == 0u &&
              first_prepared.bootargs_count ==
                  second_prepared.bootargs_count &&
              first_prepared.reserved == 0u &&
              second_prepared.reserved == 0u &&
              first_prepared.bootargs.data == first_buffer &&
              second_prepared.bootargs.data == second_buffer &&
              strcmp(first_buffer, second_buffer) == 0,
          "identical inputs must produce byte-identical handoff/bootargs");

    context.request.bootargs_buffer = context.bootargs_buffer;
    context.request.bootargs_capacity = sizeof context.bootargs_buffer;
    memset(context.bootargs_buffer, 0, sizeof context.bootargs_buffer);

    debug_selection = select_profile(&context.menu, "debug");
    context.selection = debug_selection;
    memset(&prepared, 0, sizeof prepared);
    status = raphael_darwin_prepare(&context.request, &prepared);
    check(status == RAPHAEL_BOOT_OK,
          "one-shot debug selection handoff must succeed");
    if (status == RAPHAEL_BOOT_OK) {
        check(strcmp(prepared.handoff.selected_profile, "debug") == 0,
              "one-shot debug request must select debug profile");
        check(strcmp(context.bootargs_buffer, "wifi_loud=1 label=x") == 0 &&
                  prepared.bootargs_count == 2u,
              "debug bootargs must use debug profile token slice");
    }

    recovery_selection = select_profile(&context.menu, "recovery");
    context.selection = recovery_selection;
    memset(&prepared, 0, sizeof prepared);
    memset(context.bootargs_buffer, 0xEE, sizeof context.bootargs_buffer);
    status = raphael_darwin_prepare(&context.request, &prepared);
    check(status == RAPHAEL_BOOT_OK,
          "empty recovery profile handoff must succeed");
    if (status == RAPHAEL_BOOT_OK) {
        check(strcmp(prepared.handoff.selected_profile, "recovery") == 0,
              "recovery selection must populate selected_profile");
        check(prepared.bootargs.size == 0u &&
                  prepared.bootargs_count == 0u &&
                  prepared.bootargs.data == context.bootargs_buffer &&
                  context.bootargs_buffer[0] == '\0',
              "empty profile must yield empty NUL-terminated bootargs");
    }
}

static void test_bootargs_format_and_capacity(void)
{
    valid_context_t context;
    char buffer[256];
    raphael_boot_bootargs_t out;
    uint32_t count;
    const char *ordered_tokens[] = {"z=1", "a=2", "m", "-v",
                                    "name.with-dot_1=a_b-c.d:/@+="};
    const char *quoted_tokens[] = {"q=hello world", "r=he said \"hi\"",
                                   "s=C:\\path", "u=x=y",
                                   "v=eight \"\"\"\"\"\"\"\" quotes"};
    const char *expected_quoted =
        "q=\"hello world\" r=\"he said \\\"hi\\\"\" s=\"C:\\\\path\" "
        "u=x=y v=\"eight \\\"\\\"\\\"\\\"\\\"\\\"\\\"\\\" quotes\"";
    uint32_t needed;
    raphael_boot_result_t status;

    valid_context_init(&context);
    boot_fixture_single(&context.boot, ordered_tokens, 5u);
    context.selection = select_profile(&context.menu, NULL);
    memset(&out, 0xDD, sizeof out);
    count = 0u;
    status = raphael_darwin_assemble_bootargs(
        &context.menu, &context.selection, &context.boot.config, buffer,
        sizeof buffer, &out, &count);
    check(status == RAPHAEL_BOOT_OK,
          "ordered bootargs assembly must succeed");
    if (status == RAPHAEL_BOOT_OK) {
        const char *expected =
            "z=1 a=2 m -v name.with-dot_1=a_b-c.d:/@+=";
        check(strcmp(buffer, expected) == 0,
              "bootargs must preserve configured order and safe value bytes");
        check(out.data == buffer && out.size == strlen(expected) &&
                  out.reserved == 0u && count == 5u,
              "assembled bootargs metadata must match canonical string");
    }

    boot_fixture_single(&context.boot, quoted_tokens, 5u);
    memset(buffer, 0, sizeof buffer);
    memset(&out, 0xDD, sizeof out);
    count = 0u;
    status = raphael_darwin_assemble_bootargs(
        &context.menu, &context.selection, &context.boot.config, buffer,
        sizeof buffer, &out, &count);
    check(status == RAPHAEL_BOOT_OK,
          "quoted bootargs assembly must succeed");
    if (status == RAPHAEL_BOOT_OK) {
        check(strcmp(buffer, expected_quoted) == 0,
              "quoted values must escape quotes/backslashes canonically");
        check(out.size == strlen(expected_quoted) && count == 5u,
              "quoted bootargs length/count mismatch");
    }

    needed = (uint32_t)strlen(expected_quoted) + 1u;
    {
        char exact[256];
        char snapshot[256];
        memset(exact, 0xCC, sizeof exact);
        memcpy(snapshot, exact, sizeof exact);
        memset(&out, 0xDD, sizeof out);
        count = 0u;
        status = raphael_darwin_assemble_bootargs(
            &context.menu, &context.selection, &context.boot.config, exact,
            (uint64_t)needed, &out, &count);
        check(status == RAPHAEL_BOOT_OK &&
                  strcmp(exact, expected_quoted) == 0 &&
                  out.size == needed - 1u,
              "exact capacity including trailing NUL must be accepted");

        memset(exact, 0xCC, sizeof exact);
        memset(&out, 0xDD, sizeof out);
        count = 0x12345678u;
        status = raphael_darwin_assemble_bootargs(
            &context.menu, &context.selection, &context.boot.config, exact,
            (uint64_t)(needed - 1u), &out, &count);
        check(status == RAPHAEL_BOOT_ERR_INVALID_CONFIG &&
                  memcmp(exact, snapshot, sizeof exact) == 0 &&
                  count == 0x12345678u,
              "one-byte-short capacity must fail before writing buffer");
    }

    {
        const char *escape_tokens[] = {"x=\"\"\"\"\"\"\"\""};
        char tiny[16];
        char tiny_snapshot[16];
        memset(tiny, 0xCC, sizeof tiny);
        memcpy(tiny_snapshot, tiny, sizeof tiny);
        boot_fixture_single(&context.boot, escape_tokens, 1u);
        memset(&out, 0xDD, sizeof out);
        count = 0u;
        status = raphael_darwin_assemble_bootargs(
            &context.menu, &context.selection, &context.boot.config, tiny,
            sizeof tiny, &out, &count);
        check(status == RAPHAEL_BOOT_ERR_INVALID_CONFIG &&
                  memcmp(tiny, tiny_snapshot, sizeof tiny) == 0,
              "escaped bootargs length expansion must be accounted for");
    }

    boot_fixture_single(&context.boot, NULL, 0u);
    {
        char empty_buffer[2];
        memset(&out, 0xDD, sizeof out);
        count = 0x12345678u;
        memset(empty_buffer, 0xCC, sizeof empty_buffer);
        status = raphael_darwin_assemble_bootargs(
            &context.menu, &context.selection, &context.boot.config,
            empty_buffer, 1u, &out, &count);
        check(status == RAPHAEL_BOOT_OK && count == 0u &&
                  out.data == empty_buffer && out.size == 0u &&
                  empty_buffer[0] == '\0' && (uint8_t)empty_buffer[1] == 0xCC,
              "empty profile must emit only one trailing NUL byte");
        memset(empty_buffer, 0xCC, sizeof empty_buffer);
        memset(&out, 0xDD, sizeof out);
        count = 0x12345678u;
        status = raphael_darwin_assemble_bootargs(
            &context.menu, &context.selection, &context.boot.config,
            empty_buffer, 0u, &out, &count);
        check(status == RAPHAEL_BOOT_ERR_INVALID_CONFIG &&
                  (uint8_t)empty_buffer[0] == 0xCC &&
                  count == 0x12345678u,
              "zero capacity must not accept even empty bootargs");
    }

    {
        boot_fixture_t multi;
        boot_fixture_reset(&multi, 2u);
        set_text(multi.profiles[0].name, sizeof multi.profiles[0].name,
                 "daily");
        multi.profiles[0].bootargs_count = 1u;
        set_text(multi.profiles[1].name, sizeof multi.profiles[1].name,
                 "debug");
        multi.profiles[1].bootargs_count = 1u;
        boot_fixture_add_token(&multi, "a=1");
        boot_fixture_add_token(&multi, "a=2");
        boot_fixture_finalize(&multi);
        memset(buffer, 0, sizeof buffer);
        memset(&out, 0xDD, sizeof out);
        count = 0u;
        status = raphael_darwin_assemble_bootargs(
            &context.menu, &context.selection, &multi.config, buffer,
            sizeof buffer, &out, &count);
        check(status == RAPHAEL_BOOT_OK && strcmp(buffer, "a=1") == 0,
              "same boot-arg name in different profiles must be accepted");
        {
            raphael_boot_menu_selection_t debug_selection =
                select_profile(&context.menu, "debug");
            status = raphael_darwin_assemble_bootargs(
                &context.menu, &debug_selection, &multi.config, buffer,
                sizeof buffer, &out, &count);
            check(status == RAPHAEL_BOOT_OK &&
                      strcmp(buffer, "a=2") == 0,
                  "profile-specific token slice selection mismatch");
        }
    }
}

static void test_bootargs_failure_paths(void)
{
    valid_context_t context;
    boot_fixture_t fixture;
    raphael_boot_bootargs_t out;
    uint32_t count;
    char buffer[64];

    valid_context_init(&context);
    boot_fixture_single(&context.boot, NULL, 0u);
    context.selection = select_profile(&context.menu, NULL);
    memset(buffer, 0xCC, sizeof buffer);
    {
        char buffer_snapshot[64];
        raphael_boot_bootargs_t out_snapshot;

        memcpy(buffer_snapshot, buffer, sizeof buffer);
        memset(&out, 0xDD, sizeof out);
        out_snapshot = out;
        count = 0x12345678u;

        check(raphael_darwin_assemble_bootargs(
                  NULL, &context.selection, &context.boot.config, buffer,
                  sizeof buffer, &out, &count) ==
                  RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
              "NULL menu_config must fail as INVALID_ARGUMENT");
        check(raphael_darwin_assemble_bootargs(
                  &context.menu, NULL, &context.boot.config, buffer,
                  sizeof buffer, &out, &count) ==
                  RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
              "NULL selection must fail as INVALID_ARGUMENT");
        check(raphael_darwin_assemble_bootargs(
                  &context.menu, &context.selection, NULL, buffer,
                  sizeof buffer, &out, &count) ==
                  RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
              "NULL boot config must fail as INVALID_ARGUMENT");
        check(raphael_darwin_assemble_bootargs(
                  &context.menu, &context.selection, &context.boot.config, NULL,
                  sizeof buffer, &out, &count) ==
                  RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
              "NULL bootargs buffer must fail as INVALID_ARGUMENT");
        check(raphael_darwin_assemble_bootargs(
                  &context.menu, &context.selection, &context.boot.config,
                  buffer, sizeof buffer, NULL, &count) ==
                  RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
              "NULL out_bootargs must fail as INVALID_ARGUMENT");
        check(raphael_darwin_assemble_bootargs(
                  &context.menu, &context.selection, &context.boot.config,
                  buffer, sizeof buffer, &out, NULL) ==
                  RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
              "NULL out_count must fail as INVALID_ARGUMENT");
        check(count == 0x12345678u &&
                  memcmp(buffer, buffer_snapshot, sizeof buffer) == 0 &&
                  memcmp(&out, &out_snapshot, sizeof out) == 0,
              "NULL-argument failures must not touch outputs");
    }

    boot_fixture_default(&fixture);
    context.boot = fixture;
    context.request.boot_config = &context.boot.config;

    fixture.config.version = 0u;
    context.boot = fixture;
    context.request.boot_config = &context.boot.config;
    expect_assemble_failure(&context.menu, &context.selection,
                            &context.boot.config,
                            RAPHAEL_BOOT_ERR_BAD_VERSION,
                            "bad boot config version must fail");

    boot_fixture_reset(&fixture, 0u);
    context.boot = fixture;
    context.request.boot_config = &context.boot.config;
    expect_assemble_failure(&context.menu, &context.selection,
                            &context.boot.config,
                            RAPHAEL_BOOT_ERR_EMPTY_CONFIG,
                            "empty boot config must fail as EMPTY_CONFIG");

    boot_fixture_default(&fixture);
    fixture.config.profile_count = RAPHAEL_BOOT_MAX_PROFILES + 1u;
    context.boot = fixture;
    context.request.boot_config = &context.boot.config;
    expect_assemble_failure(&context.menu, &context.selection,
                            &context.boot.config,
                            RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                            "profile_count above contract bound must fail");

    boot_fixture_default(&fixture);
    fixture.config.profiles = NULL;
    context.boot = fixture;
    context.request.boot_config = &context.boot.config;
    expect_assemble_failure(&context.menu, &context.selection,
                            &context.boot.config,
                            RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
                            "NULL profiles array must fail");

    boot_fixture_default(&fixture);
    set_text(fixture.profiles[1].name, sizeof fixture.profiles[1].name,
             "daily");
    context.boot = fixture;
    context.request.boot_config = &context.boot.config;
    expect_assemble_failure(&context.menu, &context.selection,
                            &context.boot.config,
                            RAPHAEL_BOOT_ERR_DUPLICATE_ENTRY,
                            "duplicate profile names must fail");

    boot_fixture_default(&fixture);
    fixture.profiles[0].name[0] = '\0';
    context.boot = fixture;
    context.request.boot_config = &context.boot.config;
    expect_assemble_failure(&context.menu, &context.selection,
                            &context.boot.config,
                            RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                            "empty profile name must fail");

    boot_fixture_default(&fixture);
    memset(fixture.profiles[0].name, 'a',
           sizeof fixture.profiles[0].name);
    context.boot = fixture;
    context.request.boot_config = &context.boot.config;
    expect_assemble_failure(&context.menu, &context.selection,
                            &context.boot.config,
                            RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                            "non-NUL-terminated profile name must fail");

    boot_fixture_default(&fixture);
    fixture.profiles[0].name[8] = 'x';
    context.boot = fixture;
    context.request.boot_config = &context.boot.config;
    expect_assemble_failure(&context.menu, &context.selection,
                            &context.boot.config,
                            RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                            "trailing garbage after profile name must fail");

    boot_fixture_default(&fixture);
    fixture.config.bootargs.reserved = 1u;
    context.boot = fixture;
    context.request.boot_config = &context.boot.config;
    expect_assemble_failure(&context.menu, &context.selection,
                            &context.boot.config,
                            RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                            "nonzero bootargs reserved field must fail");

    boot_fixture_default(&fixture);
    fixture.config.bootargs.data = fixture.blob;
    fixture.config.bootargs.size = 0u;
    context.boot = fixture;
    context.request.boot_config = &context.boot.config;
    expect_assemble_failure(&context.menu, &context.selection,
                            &context.boot.config,
                            RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                            "non-NULL data with zero size must fail");

    boot_fixture_default(&fixture);
    fixture.config.bootargs.data = NULL;
    context.boot = fixture;
    context.request.boot_config = &context.boot.config;
    expect_assemble_failure(&context.menu, &context.selection,
                            &context.boot.config,
                            RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                            "NULL data with nonzero size must fail");

    {
        const char *cases[][2] = {
            {"bad name=1", "boot-arg name with space must fail"},
            {"bad\"name=1", "boot-arg name with quote must fail"},
            {"bad\\name=1", "boot-arg name with backslash must fail"},
            {"bad\nname=1", "boot-arg name with newline must fail"},
            {"\x80=1", "boot-arg name with non-ASCII byte must fail"},
            {"=1", "empty boot-arg name must fail"},
            {"name=", "empty boot-arg value must fail"},
            {"name=a\tb", "boot-arg value with tab must fail"},
            {"name=a\nb", "boot-arg value with newline must fail"},
            {"name=a\x7f" "b", "boot-arg value with DEL must fail"},
            {"name=a\x80" "b", "boot-arg value with non-ASCII byte must fail"},
        };
        uint32_t index;

        for (index = 0; index < sizeof cases / sizeof cases[0]; index++) {
            boot_fixture_raw_single(&fixture, cases[index][0],
                                    (uint32_t)strlen(cases[index][0]), 1u);
            context.boot = fixture;
            context.request.boot_config = &context.boot.config;
            expect_assemble_failure(&context.menu, &context.selection,
                                    &context.boot.config,
                                    RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                                    cases[index][1]);
        }
    }

    {
        static const char raw_empty[] = "\0";
        static const char raw_double_nul[] = "a=1\0\0";
        static const char raw_missing_nul[] = "a=1";
        static const char raw_truncated[] = "a=1\0b";
        static const char raw_extra[] = "a=1\0b=2\0";
        static const char raw_dup_same[] = "a=1\0a=1\0";
        static const char raw_dup_diff[] = "a=1\0a=2\0";
        static const char raw_dup_flag[] = "a\0a=1\0";

        boot_fixture_raw_single(&fixture, raw_empty, 1u, 1u);
        context.boot = fixture;
        context.request.boot_config = &context.boot.config;
        expect_assemble_failure(&context.menu, &context.selection,
                                &context.boot.config,
                                RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                                "empty token / leading NUL must fail");

        boot_fixture_raw_single(&fixture, raw_double_nul, 5u, 2u);
        context.boot = fixture;
        context.request.boot_config = &context.boot.config;
        expect_assemble_failure(&context.menu, &context.selection,
                                &context.boot.config,
                                RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                                "double NUL / empty second token must fail");

        boot_fixture_raw_single(&fixture, raw_missing_nul, 3u, 1u);
        context.boot = fixture;
        context.request.boot_config = &context.boot.config;
        expect_assemble_failure(&context.menu, &context.selection,
                                &context.boot.config,
                                RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                                "missing final NUL must fail");

        boot_fixture_raw_single(&fixture, raw_truncated, 5u, 2u);
        context.boot = fixture;
        context.request.boot_config = &context.boot.config;
        expect_assemble_failure(&context.menu, &context.selection,
                                &context.boot.config,
                                RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                                "truncated second token must fail");

        boot_fixture_raw_single(&fixture, raw_extra, 8u, 1u);
        context.boot = fixture;
        context.request.boot_config = &context.boot.config;
        expect_assemble_failure(&context.menu, &context.selection,
                                &context.boot.config,
                                RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                                "trailing tokens beyond profile counts must fail");

        boot_fixture_raw_single(&fixture, raw_extra, 8u, 3u);
        context.boot = fixture;
        context.request.boot_config = &context.boot.config;
        expect_assemble_failure(&context.menu, &context.selection,
                                &context.boot.config,
                                RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                                "profile counts exceeding blob tokens must fail");

        boot_fixture_raw_single(&fixture, raw_dup_same, 10u, 2u);
        context.boot = fixture;
        context.request.boot_config = &context.boot.config;
        expect_assemble_failure(&context.menu, &context.selection,
                                &context.boot.config,
                                RAPHAEL_BOOT_ERR_DUPLICATE_ENTRY,
                                "duplicate identical boot-arg must fail");

        boot_fixture_raw_single(&fixture, raw_dup_diff, 10u, 2u);
        context.boot = fixture;
        context.request.boot_config = &context.boot.config;
        expect_assemble_failure(&context.menu, &context.selection,
                                &context.boot.config,
                                RAPHAEL_BOOT_ERR_DUPLICATE_ENTRY,
                                "duplicate boot-arg with different value must fail");

        boot_fixture_raw_single(&fixture, raw_dup_flag, 8u, 2u);
        context.boot = fixture;
        context.request.boot_config = &context.boot.config;
        expect_assemble_failure(&context.menu, &context.selection,
                                &context.boot.config,
                                RAPHAEL_BOOT_ERR_DUPLICATE_ENTRY,
                                "duplicate flag/value boot-arg must fail");
    }

    {
        boot_fixture_t multi;
        boot_fixture_reset(&multi, 2u);
        set_text(multi.profiles[0].name, sizeof multi.profiles[0].name,
                 "daily");
        multi.profiles[0].bootargs_count = 1u;
        set_text(multi.profiles[1].name, sizeof multi.profiles[1].name,
                 "debug");
        multi.profiles[1].bootargs_count = 2u;
        boot_fixture_add_token(&multi, "a=1");
        boot_fixture_add_token(&multi, "b=1");
        boot_fixture_add_token(&multi, "b=2");
        boot_fixture_finalize(&multi);
        context.boot = multi;
        context.selection = select_profile(&context.menu, NULL);
        context.request.boot_config = &context.boot.config;
        expect_assemble_failure(&context.menu, &context.selection,
                                &context.boot.config,
                                RAPHAEL_BOOT_ERR_DUPLICATE_ENTRY,
                                "duplicate boot-arg in unselected profile must fail config validation");
    }

    {
        raphael_boot_menu_config_t bad_menu;
        raphael_boot_menu_selection_t selection;

        boot_fixture_single(&context.boot, NULL, 0u);
        context.request.boot_config = &context.boot.config;
        menu_default(&bad_menu);
        selection = select_profile(&bad_menu, NULL);

        bad_menu.version = 2u;
        expect_assemble_failure(&bad_menu, &selection,
                                &context.boot.config,
                                RAPHAEL_BOOT_ERR_BAD_VERSION,
                                "bad menu config version must fail");

        menu_default(&bad_menu);
        bad_menu.entry_count = 0u;
        expect_assemble_failure(&bad_menu, &selection,
                                &context.boot.config,
                                RAPHAEL_BOOT_ERR_EMPTY_CONFIG,
                                "empty menu config must fail in assembly");

        menu_default(&bad_menu);
        bad_menu.entry_count = RAPHAEL_BOOT_MAX_PROFILES + 1u;
        expect_assemble_failure(&bad_menu, &selection,
                                &context.boot.config,
                                RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                                "menu entry_count above bound must fail");

        menu_default(&bad_menu);
        bad_menu.entries[0].name[0] = '\0';
        expect_assemble_failure(&bad_menu, &selection,
                                &context.boot.config,
                                RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                                "selected profile name invalid must fail");

        menu_default(&bad_menu);
        selection = select_profile(&bad_menu, NULL);
        selection.version = 0u;
        expect_assemble_failure(&bad_menu, &selection,
                                &context.boot.config,
                                RAPHAEL_BOOT_ERR_BAD_VERSION,
                                "bad selection version must fail");

        selection = select_profile(&bad_menu, NULL);
        selection.primary_index = bad_menu.entry_count;
        expect_assemble_failure(&bad_menu, &selection,
                                &context.boot.config,
                                RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                                "out-of-range selection primary_index must fail");

        selection = select_profile(&bad_menu, NULL);
        selection.candidate_count = 0u;
        expect_assemble_failure(&bad_menu, &selection,
                                &context.boot.config,
                                RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                                "zero selection candidate_count must fail");

        selection = select_profile(&bad_menu, NULL);
        selection.candidate_indices[0] = 1u;
        expect_assemble_failure(&bad_menu, &selection,
                                &context.boot.config,
                                RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                                "candidate_indices[0] != primary_index must fail");

        selection = select_profile(&bad_menu, NULL);
        selection.candidate_count = RAPHAEL_BOOT_MAX_PROFILES + 1u;
        expect_assemble_failure(&bad_menu, &selection,
                                &context.boot.config,
                                RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                                "selection candidate_count above bound must fail");

        selection = select_profile(&bad_menu, NULL);
        selection.candidate_count = 2u;
        selection.candidate_indices[1] = bad_menu.entry_count;
        expect_assemble_failure(&bad_menu, &selection,
                                &context.boot.config,
                                RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                                "out-of-range fallback candidate index must fail");

        boot_fixture_single(&context.boot, NULL, 0u);
        context.request.boot_config = &context.boot.config;
        selection = select_profile(&bad_menu, "debug");
        expect_assemble_failure(&bad_menu, &selection,
                                &context.boot.config,
                                RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE,
                                "selected profile absent from boot config must fail");
    }
}

static void test_memory_map_adt_entry_failures(void)
{
    valid_context_t context;

    valid_context_init(&context);
    context.request.menu_config = NULL;
    expect_prepare_failure(&context.request, RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
                           "NULL menu_config in prepare must fail");
    valid_context_init(&context);
    context.request.selection = NULL;
    expect_prepare_failure(&context.request, RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
                           "NULL selection in prepare must fail");
    valid_context_init(&context);
    context.request.boot_config = NULL;
    expect_prepare_failure(&context.request, RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
                           "NULL boot_config in prepare must fail");
    valid_context_init(&context);
    context.request.memory_map = NULL;
    expect_prepare_failure(&context.request, RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
                           "NULL memory_map in prepare must fail");
    valid_context_init(&context);
    context.request.bootargs_buffer = NULL;
    expect_prepare_failure(&context.request, RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
                           "NULL bootargs_buffer in prepare must fail");

    valid_context_init(&context);
    context.map.map.version = 0u;
    expect_prepare_failure(&context.request, RAPHAEL_BOOT_ERR_BAD_VERSION,
                           "bad memory map version must fail");

    valid_context_init(&context);
    context.map.map.region_count = 0u;
    expect_prepare_failure(&context.request, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                           "zero memory regions must fail");

    valid_context_init(&context);
    context.map.map.region_count = RAPHAEL_BOOT_MAX_MEMORY_REGIONS + 1u;
    expect_prepare_failure(&context.request, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                           "memory region_count above bound must fail");

    valid_context_init(&context);
    context.map.map.regions = NULL;
    expect_prepare_failure(&context.request, RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
                           "NULL memory regions pointer must fail");

    valid_context_init(&context);
    context.map.regions[0].size = 0u;
    expect_prepare_failure(&context.request, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                           "zero-size memory region must fail");

    valid_context_init(&context);
    context.map.regions[0].kind = 99u;
    expect_prepare_failure(&context.request, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                           "unknown memory region kind must fail");

    valid_context_init(&context);
    context.map.regions[0].attributes = 1u;
    expect_prepare_failure(&context.request, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                           "nonzero memory region attributes must fail");

    valid_context_init(&context);
    context.map.regions[0].base = 0xfffffffffffffff0ull;
    context.map.regions[0].size = 0x100u;
    expect_prepare_failure(&context.request, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                           "memory region base+size overflow must fail");

    valid_context_init(&context);
    context.map.regions[1].base =
        context.map.regions[0].base + 0x100u;
    context.map.regions[1].size = 0x1000u;
    expect_prepare_failure(&context.request, RAPHAEL_BOOT_ERR_OVERLAP,
                           "partially overlapping memory regions must fail");

    valid_context_init(&context);
    context.map.regions[2] = context.map.regions[0];
    expect_prepare_failure(&context.request, RAPHAEL_BOOT_ERR_OVERLAP,
                           "identical overlapping memory regions must fail");

    valid_context_init(&context);
    context.map.regions[1].base =
        context.map.regions[0].base + context.map.regions[0].size;
    {
        _Alignas(8) raphael_darwin_prepared_t prepared;
        check(raphael_darwin_prepare(&context.request, &prepared) ==
                  RAPHAEL_BOOT_OK,
              "adjacent memory regions must be accepted");
    }

    valid_context_init(&context);
    context.request.adt.base = NULL;
    expect_prepare_failure(&context.request, RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
                           "NULL ADT base must fail");

    valid_context_init(&context);
    context.request.adt.size = 0u;
    expect_prepare_failure(&context.request, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                           "zero ADT size must fail");

    valid_context_init(&context);
    context.request.adt.size = sizeof context.adt_storage + 1u;
    expect_prepare_failure(&context.request, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                           "ADT extending past its region must fail");

    valid_context_init(&context);
    context.request.adt.base = context.adt_storage + 1;
    context.request.adt.size = 8u;
    expect_prepare_failure(&context.request, RAPHAEL_BOOT_ERR_BAD_ALIGNMENT,
                           "misaligned ADT base must fail");

    valid_context_init(&context);
    context.request.adt.base =
        (const void *)(uintptr_t)0xfffffffffffffff8ull;
    context.request.adt.size = 0x100u;
    expect_prepare_failure(&context.request, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                           "ADT base+size overflow must fail");

    valid_context_init(&context);
    context.map.regions[4].base += 8u;
    context.map.regions[4].size -= 8u;
    expect_prepare_failure(&context.request, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                           "ADT base outside ADT region must fail");

    valid_context_init(&context);
    context.map.regions[4].kind = RAPHAEL_BOOT_MEMORY_RESERVED;
    expect_prepare_failure(&context.request, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                           "missing ADT-kind memory region must fail");

    valid_context_init(&context);
    context.request.kernel_entry = 0u;
    expect_prepare_failure(&context.request, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                           "zero kernel entry must fail");

    valid_context_init(&context);
    context.request.kernel_entry = 0x90000002u;
    expect_prepare_failure(&context.request, RAPHAEL_BOOT_ERR_BAD_ALIGNMENT,
                           "misaligned kernel entry must fail");

    valid_context_init(&context);
    context.request.kernel_entry = 0x80000000u;
    expect_prepare_failure(&context.request, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                           "kernel entry outside KERNEL region must fail");

    valid_context_init(&context);
    context.map.regions[3].size = 0x100002u;
    context.request.kernel_entry = 0x90000000u + 0x100000u;
    expect_prepare_failure(&context.request, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                           "kernel entry with fewer than 4 bytes left must fail");

    valid_context_init(&context);
    context.map.regions[3].kind = RAPHAEL_BOOT_MEMORY_USABLE;
    expect_prepare_failure(&context.request, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                           "kernel entry with no KERNEL region must fail");

    valid_context_init(&context);
    context.request.bootargs_capacity = 4u;
    expect_prepare_failure(&context.request, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                           "insufficient bootargs capacity in prepare must fail");

    valid_context_init(&context);
    context.request.bootargs_capacity = 0u;
    expect_prepare_failure(&context.request, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                           "zero bootargs capacity in prepare must fail");

    {
        raphael_boot_menu_selection_t debug_selection;
        boot_fixture_t single;

        valid_context_init(&context);
        boot_fixture_single(&single, NULL, 0u);
        context.boot = single;
        context.request.boot_config = &context.boot.config;
        debug_selection = select_profile(&context.menu, "debug");
        context.request.selection = &debug_selection;
        expect_prepare_failure(&context.request,
                               RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE,
                               "selected profile missing from boot config must fail");
    }

    {
        _Alignas(8) raphael_darwin_prepared_t prepared;

        valid_context_init(&context);
        check(raphael_darwin_prepare(NULL, &prepared) ==
                  RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
              "NULL request argument must fail");
        check(raphael_darwin_prepare(&context.request, NULL) ==
                  RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
              "NULL out_prepared argument must fail");
        {
            uint8_t storage[sizeof(raphael_darwin_prepared_t) + 8];
            uint8_t *misaligned = storage;
            while ((((uintptr_t)misaligned) & 7u) == 0u) {
                misaligned++;
            }
            check(raphael_darwin_prepare(
                      &context.request,
                      (raphael_darwin_prepared_t *)(void *)misaligned) ==
                      RAPHAEL_BOOT_ERR_BAD_ALIGNMENT,
                  "misaligned out_prepared must fail as BAD_ALIGNMENT");
        }
    }
}

static void test_enter_jump_and_failure(void)
{
    valid_context_t context;
    _Alignas(8) raphael_darwin_prepared_t prepared;
    _Alignas(8) raphael_darwin_prepared_t expected_prepared;
    jump_record_t record;
    raphael_boot_result_t status;
    const char *daily_expected = "z=1 flag label=\"a b\\\"c\\\\d\"";

    valid_context_init(&context);
    memset(&prepared, 0, sizeof prepared);
    memset(&expected_prepared, 0, sizeof expected_prepared);
    check(raphael_darwin_prepare(&context.request, &expected_prepared) ==
              RAPHAEL_BOOT_OK,
          "baseline prepare must succeed");
    memset(context.bootargs_buffer, 0xEE, sizeof context.bootargs_buffer);
    memset(&record, 0, sizeof record);
    current_jump_record = &record;
    status = raphael_darwin_enter(&context.request, &prepared,
                                  recording_jump);
    check(status == RAPHAEL_BOOT_OK,
          "enter with valid request must succeed");
    check(record.calls == 1u,
          "successful enter must invoke jump callback exactly once");
    check(record.entry == context.map.kernel_entry &&
              record.handoff == &prepared.handoff &&
              record.bootargs == context.bootargs_buffer &&
              record.bootargs_size == strlen(daily_expected) &&
              strcmp(record.bootargs_copy, daily_expected) == 0,
          "jump callback must receive entry/handoff/canonical bootargs");
    check(memcmp(&prepared, &expected_prepared, sizeof prepared) == 0,
          "enter must populate same prepared handoff as prepare");

    {
        raphael_boot_menu_selection_t debug_selection =
            select_profile(&context.menu, "debug");
        context.selection = debug_selection;
        memset(&record, 0, sizeof record);
        current_jump_record = &record;
        memset(context.bootargs_buffer, 0xEE, sizeof context.bootargs_buffer);
        status = raphael_darwin_enter(&context.request, &prepared,
                                      recording_jump);
        check(status == RAPHAEL_BOOT_OK && record.calls == 1u &&
                  strcmp(record.bootargs_copy, "wifi_loud=1 label=x") == 0 &&
                  strcmp(prepared.handoff.selected_profile, "debug") == 0,
              "enter must honour boot/menu one-shot selection result");
    }

    valid_context_init(&context);
    context.request.adt.size = 0u;
    memset(&prepared, 0xA5, sizeof prepared);
    {
        _Alignas(8) raphael_darwin_prepared_t snapshot = prepared;
        char buffer_snapshot[sizeof context.bootargs_buffer];
        memcpy(buffer_snapshot, context.bootargs_buffer,
               sizeof buffer_snapshot);
        memset(&record, 0, sizeof record);
        current_jump_record = &record;
        status = raphael_darwin_enter(&context.request, &prepared,
                                      recording_jump);
        check(status == RAPHAEL_BOOT_ERR_INVALID_CONFIG,
              "enter with bad ADT must fail");
        check(record.calls == 0u,
              "failed enter must not invoke jump callback");
        check(memcmp(&prepared, &snapshot, sizeof prepared) == 0 &&
                  memcmp(context.bootargs_buffer, buffer_snapshot,
                         sizeof buffer_snapshot) == 0,
              "failed enter must leave storage/buffer untouched");
    }

    valid_context_init(&context);
    context.request.bootargs_capacity = 2u;
    memset(&prepared, 0xA5, sizeof prepared);
    {
        _Alignas(8) raphael_darwin_prepared_t snapshot = prepared;
        char buffer_snapshot[sizeof context.bootargs_buffer];
        memcpy(buffer_snapshot, context.bootargs_buffer,
               sizeof buffer_snapshot);
        memset(&record, 0, sizeof record);
        current_jump_record = &record;
        status = raphael_darwin_enter(&context.request, &prepared,
                                      recording_jump);
        check(status == RAPHAEL_BOOT_ERR_INVALID_CONFIG &&
                  record.calls == 0u,
              "enter with too-small bootargs buffer must fail without jump");
        check(memcmp(&prepared, &snapshot, sizeof prepared) == 0 &&
                  memcmp(context.bootargs_buffer, buffer_snapshot,
                         sizeof buffer_snapshot) == 0,
              "capacity failure must leave enter outputs untouched");
    }

    valid_context_init(&context);
    memset(&record, 0, sizeof record);
    current_jump_record = &record;
    check(raphael_darwin_enter(&context.request, &prepared, NULL) ==
              RAPHAEL_BOOT_ERR_INVALID_ARGUMENT &&
              record.calls == 0u,
          "NULL jump callback must fail without calling");
    check(raphael_darwin_enter(NULL, &prepared, recording_jump) ==
              RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
          "NULL enter request must fail");
    check(raphael_darwin_enter(&context.request, NULL, recording_jump) ==
              RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
          "NULL enter prepared storage must fail");
    {
        uint8_t storage[sizeof(raphael_darwin_prepared_t) + 8];
        uint8_t *misaligned = storage;
        while ((((uintptr_t)misaligned) & 7u) == 0u) {
            misaligned++;
        }
        memset(&record, 0, sizeof record);
        current_jump_record = &record;
        check(raphael_darwin_enter(
                  &context.request,
                  (raphael_darwin_prepared_t *)(void *)misaligned,
                  recording_jump) == RAPHAEL_BOOT_ERR_BAD_ALIGNMENT &&
                  record.calls == 0u,
              "misaligned enter prepared storage must fail as BAD_ALIGNMENT");
    }
}

/*
 * T-M1-18 XNU arm64 boot_args layout/mapping tests. Synthetic fixture
 * addresses are contract-shaped values, not device memory facts (device
 * window facts remain pending T-M1-16).
 */
#define XNU_TEST_ADT_BASE ((uint64_t)0x91000000u)
#define XNU_TEST_ADT_SIZE ((uint64_t)0x20000u)
#define XNU_TEST_ADT_REGION_SIZE ((uint64_t)0x40000u)
#define XNU_TEST_KERNEL_BASE ((uint64_t)0x92000000u)
#define XNU_TEST_KERNEL_SIZE ((uint64_t)0x200000u)
#define XNU_TEST_KERNEL_ENTRY ((uint64_t)0x92000100u)
#define XNU_TEST_PHYS_BASE ((uint64_t)0x80000000u)
#define XNU_TEST_MEM_SIZE ((uint64_t)0x20000000u)
#define XNU_TEST_TOP_OF_KERNEL_DATA ((uint64_t)0x94000000u)
#define XNU_TEST_VIRT_BASE ((uint64_t)0xfffffff007004000ull)
#define XNU_TEST_MEM_SIZE_ACTUAL ((uint64_t)0x20000000u)

typedef struct xnu_context {
    char bootargs_buffer[128];
    raphael_boot_menu_config_t menu;
    raphael_boot_menu_selection_t selection;
    boot_fixture_t boot;
    raphael_boot_memory_region_t regions[2];
    raphael_boot_memory_map_t map;
    raphael_boot_adt_region_t adt;
    raphael_darwin_request_t request;
    raphael_xnu_boot_params_t params;
} xnu_context_t;

static void xnu_context_init(xnu_context_t *context)
{
    memset(context, 0, sizeof *context);
    memset(context->bootargs_buffer, 0xEE, sizeof context->bootargs_buffer);
    menu_default(&context->menu);
    context->selection = select_profile(&context->menu, NULL);
    boot_fixture_default(&context->boot);
    context->regions[0].base = XNU_TEST_KERNEL_BASE;
    context->regions[0].size = XNU_TEST_KERNEL_SIZE;
    context->regions[0].kind = RAPHAEL_BOOT_MEMORY_KERNEL;
    context->regions[1].base = XNU_TEST_ADT_BASE;
    context->regions[1].size = XNU_TEST_ADT_REGION_SIZE;
    context->regions[1].kind = RAPHAEL_BOOT_MEMORY_ADT;
    context->map.version = RAPHAEL_BOOT_CONTRACT_VERSION;
    context->map.region_count = 2u;
    context->map.regions = context->regions;
    context->adt.base = (const void *)(uintptr_t)XNU_TEST_ADT_BASE;
    context->adt.size = XNU_TEST_ADT_SIZE;
    context->request.menu_config = &context->menu;
    context->request.selection = &context->selection;
    context->request.boot_config = &context->boot.config;
    context->request.memory_map = &context->map;
    context->request.adt = context->adt;
    context->request.kernel_entry = XNU_TEST_KERNEL_ENTRY;
    context->request.bootargs_buffer = context->bootargs_buffer;
    context->request.bootargs_capacity = sizeof context->bootargs_buffer;
    context->params.virt_base = XNU_TEST_VIRT_BASE;
    context->params.phys_base = XNU_TEST_PHYS_BASE;
    context->params.mem_size = XNU_TEST_MEM_SIZE;
    context->params.mem_size_actual = XNU_TEST_MEM_SIZE_ACTUAL;
    context->params.top_of_kernel_data = XNU_TEST_TOP_OF_KERNEL_DATA;
    context->params.boot_flags = 0u;
}

typedef struct xnu_jump_record {
    uint32_t calls;
    uint64_t entry;
    const raphael_xnu_boot_args_t *boot_args;
    raphael_xnu_boot_args_t copy;
} xnu_jump_record_t;

static xnu_jump_record_t *current_xnu_jump_record;

static void recording_xnu_jump(uint64_t entry,
                               const raphael_xnu_boot_args_t *boot_args)
{
    xnu_jump_record_t *record = current_xnu_jump_record;

    record->calls++;
    record->entry = entry;
    record->boot_args = boot_args;
    if (boot_args != NULL) {
        memcpy(&record->copy, boot_args, sizeof record->copy);
    } else {
        memset(&record->copy, 0, sizeof record->copy);
    }
}

static uint64_t xnu_expected_device_tree_p(void)
{
    return XNU_TEST_VIRT_BASE + (XNU_TEST_ADT_BASE - XNU_TEST_PHYS_BASE);
}

static void check_le64_at(const uint8_t *raw, size_t offset, uint64_t value,
                          const char *defect)
{
    uint32_t index;

    for (index = 0u; index < 8u; index++) {
        check(raw[offset + index] == (uint8_t)(value >> (8u * index)),
              defect);
    }
}

static void check_u32_le_at(const uint8_t *raw, size_t offset,
                            uint32_t value, const char *defect)
{
    uint32_t index;

    for (index = 0u; index < 4u; index++) {
        check(raw[offset + index] == (uint8_t)(value >> (8u * index)),
              defect);
    }
}

static void expect_xnu_prepare_failure(const xnu_context_t *context,
                                      raphael_boot_result_t expected,
                                      const char *defect)
{
    _Alignas(8) raphael_darwin_xnu_prepared_t prepared;
    _Alignas(8) raphael_darwin_xnu_prepared_t snapshot;
    char buffer_snapshot[128];
    uint64_t copy_count = context->request.bootargs_capacity;
    raphael_boot_result_t status;

    if (context->request.bootargs_buffer == NULL) {
        copy_count = 0u;
    }
    if (copy_count > sizeof buffer_snapshot) {
        copy_count = sizeof buffer_snapshot;
    }
    if (copy_count > 0u) {
        memcpy(buffer_snapshot, context->request.bootargs_buffer,
               (size_t)copy_count);
    }
    memset(&prepared, 0xA5, sizeof prepared);
    snapshot = prepared;
    status = raphael_darwin_xnu_prepare(&context->request, &context->params,
                                        &prepared);
    check(status == expected, defect);
    check(memcmp(&prepared, &snapshot, sizeof prepared) == 0,
          "failed xnu prepare must leave out_prepared untouched");
    if (copy_count > 0u) {
        check(memcmp(context->request.bootargs_buffer, buffer_snapshot,
                     (size_t)copy_count) == 0,
              "failed xnu prepare must leave bootargs buffer untouched");
    }
}

static void expect_xnu_enter_failure(const xnu_context_t *context,
                                     raphael_boot_result_t expected,
                                     const char *defect)
{
    _Alignas(8) raphael_darwin_xnu_prepared_t prepared;
    _Alignas(8) raphael_darwin_xnu_prepared_t snapshot;
    char buffer_snapshot[128];
    uint64_t copy_count = context->request.bootargs_capacity;
    xnu_jump_record_t record;
    raphael_boot_result_t status;

    if (context->request.bootargs_buffer == NULL) {
        copy_count = 0u;
    }
    if (copy_count > sizeof buffer_snapshot) {
        copy_count = sizeof buffer_snapshot;
    }
    if (copy_count > 0u) {
        memcpy(buffer_snapshot, context->request.bootargs_buffer,
               (size_t)copy_count);
    }
    memset(&prepared, 0xA5, sizeof prepared);
    snapshot = prepared;
    memset(&record, 0, sizeof record);
    current_xnu_jump_record = &record;
    status = raphael_darwin_xnu_enter(&context->request, &context->params,
                                      &prepared, recording_xnu_jump);
    check(status == expected, defect);
    check(record.calls == 0u,
          "failed xnu enter must not invoke the jump callback");
    check(memcmp(&prepared, &snapshot, sizeof prepared) == 0,
          "failed xnu enter must leave prepared storage untouched");
    if (copy_count > 0u) {
        check(memcmp(context->request.bootargs_buffer, buffer_snapshot,
                     (size_t)copy_count) == 0,
              "failed xnu enter must leave bootargs buffer untouched");
    }
}

static void long_boot_config(raphael_boot_profile_t *profile,
                             raphael_boot_config_t *config,
                             char *blob,
                             uint32_t value_len)
{
    uint32_t index;

    memset(profile, 0, sizeof *profile);
    set_text(profile->name, sizeof profile->name, "daily");
    profile->bootargs_count = 1u;
    blob[0] = 'a';
    blob[1] = '=';
    for (index = 0u; index < value_len; index++) {
        blob[2u + index] = 'b';
    }
    blob[2u + value_len] = '\0';
    memset(config, 0, sizeof *config);
    config->version = RAPHAEL_BOOT_CONTRACT_VERSION;
    config->profile_count = 1u;
    config->profiles = profile;
    config->bootargs.data = blob;
    config->bootargs.size = value_len + 3u;
    config->bootargs.reserved = 0u;
}

static void test_xnu_boot_args_layout(void)
{
    raphael_darwin_xnu_prepared_t prepared;

    check(sizeof(raphael_xnu_boot_video_t) == 48u &&
              _Alignof(raphael_xnu_boot_video_t) == 8u,
          "XNU Boot_Video ABI mirror size/alignment mismatch");
    check(sizeof(raphael_xnu_boot_args_t) == 1152u &&
              _Alignof(raphael_xnu_boot_args_t) == 8u &&
              RAPHAEL_XNU_BOOT_ARGS_SIZE == 1152u &&
              RAPHAEL_XNU_BOOT_ARGS_ALIGN == 8u,
          "XNU boot_args ABI mirror size/alignment mismatch");
    check(offsetof(raphael_xnu_boot_args_t, Revision) == 0u &&
              offsetof(raphael_xnu_boot_args_t, Version) == 2u &&
              offsetof(raphael_xnu_boot_args_t, virtBase) == 8u &&
              offsetof(raphael_xnu_boot_args_t, physBase) == 16u &&
              offsetof(raphael_xnu_boot_args_t, memSize) == 24u &&
              offsetof(raphael_xnu_boot_args_t, topOfKernelData) == 32u &&
              offsetof(raphael_xnu_boot_args_t, Video) == 40u &&
              offsetof(raphael_xnu_boot_args_t, machineType) == 88u &&
              offsetof(raphael_xnu_boot_args_t, deviceTreeP) == 96u &&
              offsetof(raphael_xnu_boot_args_t, deviceTreeLength) == 104u &&
              offsetof(raphael_xnu_boot_args_t, CommandLine) == 108u &&
              offsetof(raphael_xnu_boot_args_t, bootFlags) == 1136u &&
              offsetof(raphael_xnu_boot_args_t, memSizeActual) == 1144u,
          "XNU boot_args field offsets mismatch");
    check(offsetof(raphael_xnu_boot_video_t, v_baseAddr) == 0u &&
              offsetof(raphael_xnu_boot_video_t, v_display) == 8u &&
              offsetof(raphael_xnu_boot_video_t, v_rowBytes) == 16u &&
              offsetof(raphael_xnu_boot_video_t, v_width) == 24u &&
              offsetof(raphael_xnu_boot_video_t, v_height) == 32u &&
              offsetof(raphael_xnu_boot_video_t, v_depth) == 40u,
          "XNU Boot_Video field offsets mismatch");
    check(RAPHAEL_XNU_BOOT_LINE_LENGTH == 1024u &&
              RAPHAEL_XNU_BOOT_ARGS_MAX_COMMAND_LINE == 1023u &&
              RAPHAEL_XNU_BOOT_ARGS_USE_REVISION == 2u &&
              RAPHAEL_XNU_BOOT_ARGS_USE_VERSION == 2u &&
              RAPHAEL_XNU_BOOT_FLAG_DARK_BOOT == 1u,
          "XNU boot_args constants mismatch pinned boot.h");
    check(sizeof(raphael_xnu_boot_params_t) == 48u &&
              _Alignof(raphael_xnu_boot_params_t) == 8u &&
              offsetof(raphael_xnu_boot_params_t, virt_base) == 0u &&
              offsetof(raphael_xnu_boot_params_t, top_of_kernel_data) == 32u &&
              offsetof(raphael_xnu_boot_params_t, boot_flags) == 40u,
          "XNU boot params layout mismatch");
    check(sizeof(raphael_darwin_xnu_prepared_t) == 1168u &&
              _Alignof(raphael_darwin_xnu_prepared_t) == 8u &&
              offsetof(raphael_darwin_xnu_prepared_t, boot_args) == 0u &&
              offsetof(raphael_darwin_xnu_prepared_t, kernel_entry) == 1152u &&
              offsetof(raphael_darwin_xnu_prepared_t, bootargs_length) ==
                  1160u &&
              offsetof(raphael_darwin_xnu_prepared_t, reserved) == 1164u,
          "XNU prepared layout mismatch");
    check(&prepared.boot_args ==
              (raphael_xnu_boot_args_t *)(void *)&prepared,
          "prepared.boot_args must sit at offset 0 for x0 entry ABI");
}

static void test_xnu_mapping_fields_and_bytes(void)
{
    xnu_context_t context;
    _Alignas(8) raphael_darwin_xnu_prepared_t prepared;
    _Alignas(8) raphael_darwin_xnu_prepared_t second;
    char second_buffer[128];
    const char *daily_expected = "z=1 flag label=\"a b\\\"c\\\\d\"";
    const uint8_t *raw = (const uint8_t *)(const void *)&prepared;
    uint32_t index;
    raphael_boot_result_t status;

    xnu_context_init(&context);
    context.params.boot_flags = RAPHAEL_XNU_BOOT_FLAG_DARK_BOOT;
    memset(&prepared, 0xA5, sizeof prepared);
    status = raphael_darwin_xnu_prepare(&context.request, &context.params,
                                        &prepared);
    check(status == RAPHAEL_BOOT_OK,
          "valid XNU boot_args mapping must succeed");
    if (status == RAPHAEL_BOOT_OK) {
        check(prepared.boot_args.Revision ==
                      RAPHAEL_XNU_BOOT_ARGS_USE_REVISION &&
                  prepared.boot_args.Version ==
                      RAPHAEL_XNU_BOOT_ARGS_USE_VERSION,
              "boot_args revision/version must use revision2/version2");
        check(prepared.boot_args.virtBase == XNU_TEST_VIRT_BASE &&
                  prepared.boot_args.physBase == XNU_TEST_PHYS_BASE &&
                  prepared.boot_args.memSize == XNU_TEST_MEM_SIZE &&
                  prepared.boot_args.topOfKernelData ==
                      XNU_TEST_TOP_OF_KERNEL_DATA &&
                  prepared.boot_args.memSizeActual ==
                      XNU_TEST_MEM_SIZE_ACTUAL &&
                  prepared.boot_args.bootFlags ==
                      RAPHAEL_XNU_BOOT_FLAG_DARK_BOOT,
              "kernel window/bootFlags fields must map caller params");
        check(prepared.boot_args.Video.v_baseAddr == 0x9C000001ul &&
                  prepared.boot_args.Video.v_display == 1ul &&
                  prepared.boot_args.Video.v_rowBytes == 4320ul &&
                  prepared.boot_args.Video.v_width == 1080ul &&
                  prepared.boot_args.Video.v_height == 2340ul &&
                  prepared.boot_args.Video.v_depth == 32ul &&
                  prepared.boot_args.machineType == 0u,
              "mapped Video fields must match sourced display facts and machineType must be zero");
        check(prepared.boot_args.deviceTreeP ==
                      xnu_expected_device_tree_p(),
              "deviceTreeP must be ADT physical range mapped to KVA");
        check(prepared.boot_args.deviceTreeLength == XNU_TEST_ADT_SIZE,
              "deviceTreeLength must equal ADT size");
        check(strcmp(prepared.boot_args.CommandLine, daily_expected) == 0 &&
                  prepared.bootargs_length == strlen(daily_expected),
              "CommandLine must copy canonical selected bootargs");
        check(prepared.kernel_entry == XNU_TEST_KERNEL_ENTRY &&
                  prepared.reserved == 0u &&
                  strcmp(context.bootargs_buffer, daily_expected) == 0,
              "prepared entry/reserved/caller bootargs mismatch");
        check((const uint8_t *)(const void *)&prepared.boot_args == raw &&
                  (const void *)&prepared.boot_args.CommandLine ==
                      (const void *)(raw + 108u),
              "prepared boot_args/CommandLine pointer offsets mismatch");
        for (index = (uint32_t)strlen(daily_expected) + 1u;
             index < RAPHAEL_XNU_BOOT_LINE_LENGTH; index++) {
            check(prepared.boot_args.CommandLine[index] == '\0',
                  "CommandLine tail after NUL must be zero-padded");
        }
        check(raw[0] == 0x02u && raw[1] == 0x00u &&
                  raw[2] == 0x02u && raw[3] == 0x00u &&
                  raw[4] == 0x00u && raw[5] == 0x00u &&
                  raw[6] == 0x00u && raw[7] == 0x00u,
              "boot_args revision/version/padding little-endian bytes wrong");
        check_le64_at(raw, 8u, XNU_TEST_VIRT_BASE,
                      "virtBase little-endian bytes wrong");
        check_le64_at(raw, 16u, XNU_TEST_PHYS_BASE,
                      "physBase little-endian bytes wrong");
        check_le64_at(raw, 24u, XNU_TEST_MEM_SIZE,
                      "memSize little-endian bytes wrong");
        check_le64_at(raw, 32u, XNU_TEST_TOP_OF_KERNEL_DATA,
                      "topOfKernelData little-endian bytes wrong");
        check_le64_at(raw, 40u, 0x9C000001ul,
                      "Video.v_baseAddr little-endian bytes wrong");
        check_le64_at(raw, 48u, 1ul,
                      "Video.v_display little-endian bytes wrong");
        check_le64_at(raw, 56u, 4320ul,
                      "Video.v_rowBytes little-endian bytes wrong");
        check_le64_at(raw, 64u, 1080ul,
                      "Video.v_width little-endian bytes wrong");
        check_le64_at(raw, 72u, 2340ul,
                      "Video.v_height little-endian bytes wrong");
        check_le64_at(raw, 80u, 32ul,
                      "Video.v_depth little-endian bytes wrong");
        for (index = 88u; index < 96u; index++) {
            check(raw[index] == 0u,
                  "machineType/padding bytes must be zero");
        }
        check_le64_at(raw, 96u, xnu_expected_device_tree_p(),
                      "deviceTreeP little-endian bytes wrong");
        check_u32_le_at(raw, 104u, (uint32_t)XNU_TEST_ADT_SIZE,
                        "deviceTreeLength little-endian bytes wrong");
        check(memcmp(raw + 108u, daily_expected,
                     strlen(daily_expected)) == 0 &&
                  raw[108u + strlen(daily_expected)] == 0u,
              "CommandLine inline bytes mismatch");
        check_le64_at(raw, 1136u, RAPHAEL_XNU_BOOT_FLAG_DARK_BOOT,
                      "bootFlags little-endian bytes wrong");
        check_le64_at(raw, 1144u, XNU_TEST_MEM_SIZE_ACTUAL,
                      "memSizeActual little-endian bytes wrong");
        check(raw[108u + RAPHAEL_XNU_BOOT_LINE_LENGTH - 1u] == 0u,
              "CommandLine last byte must be zero");
    }

    memset(context.bootargs_buffer, 0x11, sizeof context.bootargs_buffer);
    memset(&second, 0x5A, sizeof second);
    context.request.bootargs_buffer = second_buffer;
    context.request.bootargs_capacity = sizeof second_buffer;
    memset(second_buffer, 0x22, sizeof second_buffer);
    status = raphael_darwin_xnu_prepare(&context.request, &context.params,
                                        &second);
    check(status == RAPHAEL_BOOT_OK &&
              memcmp(&prepared, &second, sizeof prepared) == 0 &&
              strcmp(second_buffer, daily_expected) == 0,
          "identical inputs must produce byte-identical boot_args output");

    /* CommandLine is inline: changing the caller buffer cannot alter it. */
    memset(second_buffer, 'X', sizeof second_buffer);
    check(strcmp(second.boot_args.CommandLine, daily_expected) == 0,
          "CommandLine must be copied inline, not referenced from buffer");

    /* Empty recovery profile -> empty NUL-terminated CommandLine. */
    xnu_context_init(&context);
    context.selection = select_profile(&context.menu, "recovery");
    memset(&prepared, 0xA5, sizeof prepared);
    status = raphael_darwin_xnu_prepare(&context.request, &context.params,
                                        &prepared);
    check(status == RAPHAEL_BOOT_OK &&
              prepared.bootargs_length == 0u &&
              context.bootargs_buffer[0] == '\0',
          "empty profile must map to empty CommandLine");
    if (status == RAPHAEL_BOOT_OK) {
        for (index = 0u; index < RAPHAEL_XNU_BOOT_LINE_LENGTH; index++) {
            check(prepared.boot_args.CommandLine[index] == '\0',
                  "empty CommandLine must be all zero bytes");
        }
        check(prepared.boot_args.deviceTreeP ==
                  xnu_expected_device_tree_p(),
              "empty profile must still map ADT deviceTreeP");
    }

    /* memSizeActual == 0 is XNU's fallback sentinel (arm_vm_init.c:1881). */
    xnu_context_init(&context);
    context.params.mem_size_actual = 0u;
    memset(&prepared, 0xA5, sizeof prepared);
    status = raphael_darwin_xnu_prepare(&context.request, &context.params,
                                        &prepared);
    check(status == RAPHAEL_BOOT_OK &&
              prepared.boot_args.memSizeActual == 0u,
          "zero memSizeActual fallback sentinel must map unchanged");
}

static void test_xnu_commandline_limits_and_capacity(void)
{
    xnu_context_t context;
    raphael_boot_profile_t profile;
    raphael_boot_config_t config;
    char blob[1100];
    char buffer[1100];
    char snapshot[1100];
    _Alignas(8) raphael_darwin_xnu_prepared_t prepared;
    _Alignas(8) raphael_darwin_xnu_prepared_t prepared_snapshot;
    raphael_boot_result_t status;

    xnu_context_init(&context);
    context.request.bootargs_buffer = buffer;
    context.request.bootargs_capacity = sizeof buffer;

    /* Longest CommandLine accepted by char CommandLine[1024]: 1023 chars. */
    long_boot_config(&profile, &config, blob, 1021u);
    context.request.boot_config = &config;
    memset(buffer, 0xCC, sizeof buffer);
    memset(&prepared, 0xA5, sizeof prepared);
    status = raphael_darwin_xnu_prepare(&context.request, &context.params,
                                        &prepared);
    check(status == RAPHAEL_BOOT_OK &&
              prepared.bootargs_length ==
                  RAPHAEL_XNU_BOOT_ARGS_MAX_COMMAND_LINE &&
              strlen(prepared.boot_args.CommandLine) ==
                  RAPHAEL_XNU_BOOT_ARGS_MAX_COMMAND_LINE &&
              prepared.boot_args.CommandLine[1023] == '\0' &&
              strcmp(buffer, prepared.boot_args.CommandLine) == 0,
          "exact 1023-char CommandLine must fit boot_args");

    /* 1024 chars must fail before touching output/buffer. */
    long_boot_config(&profile, &config, blob, 1022u);
    context.request.boot_config = &config;
    memset(buffer, 0xCC, sizeof buffer);
    memcpy(snapshot, buffer, sizeof buffer);
    memset(&prepared, 0xA5, sizeof prepared);
    prepared_snapshot = prepared;
    status = raphael_darwin_xnu_prepare(&context.request, &context.params,
                                        &prepared);
    check(status == RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "1024-char CommandLine must fail INVALID_CONFIG");
    check(memcmp(buffer, snapshot, sizeof buffer) == 0 &&
              memcmp(&prepared, &prepared_snapshot, sizeof prepared) == 0,
          "over-long CommandLine failure must leave outputs untouched");

    /* Caller capacity must include the trailing NUL. */
    long_boot_config(&profile, &config, blob, 1021u);
    context.request.boot_config = &config;
    context.request.bootargs_capacity =
        RAPHAEL_XNU_BOOT_LINE_LENGTH - 1u; /* needs 1024 */
    memset(buffer, 0xCC, sizeof buffer);
    memcpy(snapshot, buffer, sizeof buffer);
    memset(&prepared, 0xA5, sizeof prepared);
    prepared_snapshot = prepared;
    status = raphael_darwin_xnu_prepare(&context.request, &context.params,
                                        &prepared);
    check(status == RAPHAEL_BOOT_ERR_INVALID_CONFIG &&
              memcmp(buffer, snapshot, sizeof buffer) == 0 &&
              memcmp(&prepared, &prepared_snapshot, sizeof prepared) == 0,
          "capacity excluding NUL must fail untouched");

    context.request.bootargs_capacity = RAPHAEL_XNU_BOOT_LINE_LENGTH;
    memset(buffer, 0xCC, sizeof buffer);
    memset(&prepared, 0xA5, sizeof prepared);
    status = raphael_darwin_xnu_prepare(&context.request, &context.params,
                                        &prepared);
    check(status == RAPHAEL_BOOT_OK &&
              prepared.bootargs_length ==
                  RAPHAEL_XNU_BOOT_ARGS_MAX_COMMAND_LINE,
          "exact 1024-byte caller capacity must fit max CommandLine");

    /* Zero capacity must not accept even an empty bootargs string. */
    xnu_context_init(&context);
    context.selection = select_profile(&context.menu, "recovery");
    context.request.bootargs_capacity = 0u;
    expect_xnu_prepare_failure(&context, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                               "zero bootargs capacity must fail");
    context.request.bootargs_capacity = 1u;
    memset(&prepared, 0xA5, sizeof prepared);
    status = raphael_darwin_xnu_prepare(&context.request, &context.params,
                                        &prepared);
    check(status == RAPHAEL_BOOT_OK && prepared.bootargs_length == 0u &&
              context.bootargs_buffer[0] == '\0',
          "single-byte capacity must accept empty CommandLine");
}

static void test_xnu_window_and_bad_input_failures(void)
{
    xnu_context_t context;
    _Alignas(8) raphael_darwin_xnu_prepared_t prepared;
    _Alignas(8) raphael_darwin_xnu_prepared_t snapshot;
    char buffer_snapshot[128];
    raphael_boot_result_t status;
    xnu_jump_record_t record;
    uint8_t misaligned_storage[sizeof(raphael_darwin_xnu_prepared_t) + 8];
    uint8_t *misaligned = misaligned_storage;

    xnu_context_init(&context);
    context.request.bootargs_buffer = NULL;
    expect_xnu_prepare_failure(&context, RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
                               "NULL caller bootargs buffer must fail");
    xnu_context_init(&context);
    context.request.menu_config = NULL;
    expect_xnu_prepare_failure(&context, RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
                               "NULL menu_config must fail");
    xnu_context_init(&context);
    context.request.selection = NULL;
    expect_xnu_prepare_failure(&context, RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
                               "NULL selection must fail");
    xnu_context_init(&context);
    context.request.boot_config = NULL;
    expect_xnu_prepare_failure(&context, RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
                               "NULL boot_config must fail");
    xnu_context_init(&context);
    context.request.memory_map = NULL;
    expect_xnu_prepare_failure(&context, RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
                               "NULL memory_map must fail");

    xnu_context_init(&context);
    check(raphael_darwin_xnu_prepare(NULL, &context.params, &prepared) ==
              RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
          "NULL request in xnu_prepare must fail");
    check(raphael_darwin_xnu_prepare(&context.request, NULL, &prepared) ==
              RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
          "NULL boot params in xnu_prepare must fail");
    check(raphael_darwin_xnu_prepare(&context.request, &context.params, NULL) ==
              RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
          "NULL output in xnu_prepare must fail");

    while ((((uintptr_t)misaligned) & 7u) == 0u) {
        misaligned++;
    }
    {
        _Alignas(8) raphael_darwin_xnu_prepared_t before;
        memset(&before, 0x5C, sizeof before);
        memcpy(misaligned_storage, &before, sizeof before);
        status = raphael_darwin_xnu_prepare(
            &context.request, &context.params,
            (raphael_darwin_xnu_prepared_t *)(void *)misaligned);
        check(status == RAPHAEL_BOOT_ERR_BAD_ALIGNMENT,
              "misaligned xnu_prepare output must fail BAD_ALIGNMENT");
        check(memcmp(misaligned_storage, &before, sizeof before) == 0,
              "misaligned xnu_prepare output must stay untouched");
    }

    xnu_context_init(&context);
    context.params.virt_base = 0u;
    expect_xnu_prepare_failure(&context, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                               "zero virt_base must fail");
    xnu_context_init(&context);
    context.params.phys_base = 0u;
    expect_xnu_prepare_failure(&context, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                               "zero phys_base must fail");
    xnu_context_init(&context);
    context.params.mem_size = 0u;
    expect_xnu_prepare_failure(&context, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                               "zero mem_size must fail");
    xnu_context_init(&context);
    context.params.phys_base = 0xfffffffffffff000ull;
    context.params.mem_size = 0x2000u;
    expect_xnu_prepare_failure(&context, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                               "phys_base+mem_size overflow must fail");
    xnu_context_init(&context);
    context.params.virt_base = 0xfffffffffffff000ull;
    context.params.mem_size = 0x2000u;
    expect_xnu_prepare_failure(&context, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                               "virt_base+mem_size overflow must fail");
    xnu_context_init(&context);
    context.params.top_of_kernel_data = XNU_TEST_PHYS_BASE - 0x4000u;
    expect_xnu_prepare_failure(&context, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                               "top_of_kernel_data below phys_base must fail");
    xnu_context_init(&context);
    context.params.top_of_kernel_data =
        XNU_TEST_PHYS_BASE + XNU_TEST_MEM_SIZE + 0x4000u;
    expect_xnu_prepare_failure(&context, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                               "top_of_kernel_data past phys extent must fail");
    xnu_context_init(&context);
    context.params.top_of_kernel_data = XNU_TEST_TOP_OF_KERNEL_DATA + 0x1000u;
    expect_xnu_prepare_failure(&context, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                               "top_of_kernel_data must be 16 KiB aligned: 4 KiB-only rejected");
    xnu_context_init(&context);
    context.params.top_of_kernel_data = XNU_TEST_TOP_OF_KERNEL_DATA + 0x2000u;
    expect_xnu_prepare_failure(&context, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                               "top_of_kernel_data must be 16 KiB aligned: 8 KiB-only rejected");
    xnu_context_init(&context);
    context.params.mem_size_actual = XNU_TEST_MEM_SIZE - 1u;
    expect_xnu_prepare_failure(&context, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                               "nonzero mem_size_actual < mem_size must fail");
    xnu_context_init(&context);
    context.regions[0].base = XNU_TEST_PHYS_BASE - 0x1000u;
    context.regions[0].size = 0x1000u;
    context.request.kernel_entry = XNU_TEST_PHYS_BASE - 0x100u;
    expect_xnu_prepare_failure(&context, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                               "kernel_entry in KERNEL region but below phys_base must fail");
    xnu_context_init(&context);
    context.regions[0].base = XNU_TEST_TOP_OF_KERNEL_DATA;
    context.regions[0].size = 0x1000u;
    context.request.kernel_entry = XNU_TEST_TOP_OF_KERNEL_DATA + 0x100u;
    expect_xnu_prepare_failure(&context, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                               "kernel_entry in KERNEL region at top_of_kernel_data must fail");
    xnu_context_init(&context);
    context.regions[1].base = XNU_TEST_PHYS_BASE - 0x1000u;
    context.regions[1].size = 0x2000u;
    context.request.adt.base =
        (const void *)(uintptr_t)(XNU_TEST_PHYS_BASE - 0x1000u);
    context.request.adt.size = 0x1000u;
    expect_xnu_prepare_failure(&context, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                               "ADT base below phys_base must fail");
    xnu_context_init(&context);
    context.regions[0].base = 0x90000000u;
    context.regions[0].size = 0x100000u;
    context.request.kernel_entry = 0x90000100u;
    context.params.top_of_kernel_data = XNU_TEST_ADT_BASE;
    expect_xnu_prepare_failure(&context, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                               "ADT range crossing top_of_kernel_data must fail");
    xnu_context_init(&context);
    context.request.adt.size = 0x100000000ull;
    expect_xnu_prepare_failure(&context, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                               "ADT size beyond uint32 deviceTreeLength must fail");
    xnu_context_init(&context);
    context.request.adt.base = NULL;
    expect_xnu_prepare_failure(&context, RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
                               "NULL ADT base must fail");
    xnu_context_init(&context);
    context.request.adt.size = 0u;
    expect_xnu_prepare_failure(&context, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                               "zero ADT size must fail");

    /* Shared darwin contract failures propagate with untouched outputs. */
    xnu_context_init(&context);
    context.request.kernel_entry = XNU_TEST_KERNEL_ENTRY + 2u;
    expect_xnu_prepare_failure(&context, RAPHAEL_BOOT_ERR_BAD_ALIGNMENT,
                               "misaligned kernel_entry must fail");
    xnu_context_init(&context);
    context.regions[1].base = XNU_TEST_KERNEL_BASE + 0x1000u;
    expect_xnu_prepare_failure(&context, RAPHAEL_BOOT_ERR_OVERLAP,
                               "overlapping map regions must fail");
    xnu_context_init(&context);
    context.selection = select_profile(&context.menu, "debug");
    {
        boot_fixture_t single;
        boot_fixture_single(&single, NULL, 0u);
        context.boot = single;
        context.request.boot_config = &context.boot.config;
    }
    expect_xnu_prepare_failure(&context, RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE,
                               "unknown selected profile must fail");

    /* Enter failures: no jump, no output/buffer mutation. */
    xnu_context_init(&context);
    context.params.phys_base = 0u;
    expect_xnu_enter_failure(&context, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                             "enter with bad params must fail without jump");
    xnu_context_init(&context);
    context.request.adt.size = 0u;
    expect_xnu_enter_failure(&context, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                             "enter with bad ADT must fail without jump");
    xnu_context_init(&context);
    context.request.bootargs_capacity = 2u;
    expect_xnu_enter_failure(&context, RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                             "enter with small capacity must fail without jump");

    xnu_context_init(&context);
    memset(&prepared, 0xA5, sizeof prepared);
    snapshot = prepared;
    memcpy(buffer_snapshot, context.bootargs_buffer,
           sizeof buffer_snapshot);
    memset(&record, 0, sizeof record);
    current_xnu_jump_record = &record;
    check(raphael_darwin_xnu_enter(&context.request, &context.params,
                                   &prepared, NULL) ==
              RAPHAEL_BOOT_ERR_INVALID_ARGUMENT &&
              record.calls == 0u,
          "NULL xnu jump callback must fail without calling");
    check(raphael_darwin_xnu_enter(NULL, &context.params, &prepared,
                                   recording_xnu_jump) ==
              RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
          "NULL enter request must fail");
    check(raphael_darwin_xnu_enter(&context.request, NULL, &prepared,
                                   recording_xnu_jump) ==
              RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
          "NULL enter params must fail");
    check(raphael_darwin_xnu_enter(&context.request, &context.params, NULL,
                                   recording_xnu_jump) ==
              RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
          "NULL enter prepared storage must fail");
    check(memcmp(&prepared, &snapshot, sizeof prepared) == 0 &&
              memcmp(context.bootargs_buffer, buffer_snapshot,
                     sizeof buffer_snapshot) == 0,
          "NULL enter arg failures must leave outputs untouched");

    memset(misaligned_storage, 0x5C, sizeof misaligned_storage);
    {
        _Alignas(8) raphael_darwin_xnu_prepared_t before;
        memset(&before, 0x5C, sizeof before);
        memcpy(misaligned_storage, &before, sizeof before);
        memset(&record, 0, sizeof record);
        current_xnu_jump_record = &record;
        check(raphael_darwin_xnu_enter(
                  &context.request, &context.params,
                  (raphael_darwin_xnu_prepared_t *)(void *)misaligned,
                  recording_xnu_jump) == RAPHAEL_BOOT_ERR_BAD_ALIGNMENT &&
                  record.calls == 0u,
              "misaligned enter storage must fail without jump");
        check(memcmp(misaligned_storage, &before, sizeof before) == 0,
              "misaligned enter storage must stay untouched");
    }

    /* Successful enter populates storage and jumps once with boot_args. */
    xnu_context_init(&context);
    context.params.boot_flags = RAPHAEL_XNU_BOOT_FLAG_DARK_BOOT;
    memset(&prepared, 0xA5, sizeof prepared);
    memset(&record, 0, sizeof record);
    current_xnu_jump_record = &record;
    status = raphael_darwin_xnu_enter(&context.request, &context.params,
                                      &prepared, recording_xnu_jump);
    check(status == RAPHAEL_BOOT_OK && record.calls == 1u &&
              record.entry == XNU_TEST_KERNEL_ENTRY &&
              record.boot_args == &prepared.boot_args &&
              record.boot_args == (const raphael_xnu_boot_args_t *)(const void *)&prepared &&
              memcmp(&record.copy, &prepared.boot_args,
                     sizeof prepared.boot_args) == 0,
          "xnu_enter must jump once with entry and prepared boot_args pointer");
    if (status == RAPHAEL_BOOT_OK) {
        _Alignas(8) raphael_darwin_xnu_prepared_t expected;
        check(raphael_darwin_xnu_prepare(&context.request, &context.params,
                                         &expected) == RAPHAEL_BOOT_OK &&
                  memcmp(&prepared, &expected, sizeof prepared) == 0 &&
                  strcmp(prepared.boot_args.CommandLine,
                         "z=1 flag label=\"a b\\\"c\\\\d\"") == 0,
              "xnu_enter prepared state must equal xnu_prepare output");
    }
}

static void test_fixed_profile_prepare_and_xnu(void)
{
    valid_context_t context;
    raphael_darwin_fixed_request_t fixed;
    raphael_darwin_prepared_t prepared;
    raphael_darwin_prepared_t prepared_snapshot;
    raphael_boot_request_t profile;
    char buffer_snapshot[128];
    raphael_boot_result_t status;

    valid_context_init(&context);
    memset(&fixed, 0, sizeof fixed);
    memset(&profile, 0, sizeof profile);
    profile.version = RAPHAEL_BOOT_CONTRACT_VERSION;
    profile.kind = RAPHAEL_BOOT_REQUEST_PROFILE;
    set_text(profile.profile, sizeof profile.profile, "debug");
    fixed.boot_config = &context.boot.config;
    fixed.request = &profile;
    fixed.memory_map = &context.map.map;
    fixed.adt = context.map.adt;
    fixed.kernel_entry = context.map.kernel_entry;
    fixed.bootargs_buffer = context.bootargs_buffer;
    fixed.bootargs_capacity = sizeof context.bootargs_buffer;

    memset(&prepared, 0, sizeof prepared);
    memset(context.bootargs_buffer, 0, sizeof context.bootargs_buffer);
    status = raphael_darwin_prepare_fixed(&fixed, &prepared);
    check(status == RAPHAEL_BOOT_OK,
          "fixed-profile debug prepare must succeed without boot/menu");
    check(strcmp(prepared.handoff.selected_profile, "debug") == 0 &&
              strcmp(context.bootargs_buffer, "wifi_loud=1 label=x") == 0 &&
              prepared.bootargs_count == 2u &&
              prepared.kernel_entry == context.map.kernel_entry &&
              prepared.handoff.config == &context.boot.config &&
              prepared.handoff.adt.base == context.map.adt.base &&
              prepared.handoff.adt.size == context.map.adt.size,
          "fixed-profile debug handoff fields/bootargs mismatch");

    set_text(profile.profile, sizeof profile.profile, "daily");
    memset(&prepared, 0, sizeof prepared);
    memset(context.bootargs_buffer, 0, sizeof context.bootargs_buffer);
    status = raphael_darwin_prepare_fixed(&fixed, &prepared);
    check(status == RAPHAEL_BOOT_OK &&
              strcmp(prepared.handoff.selected_profile, "daily") == 0 &&
              strcmp(context.bootargs_buffer,
                     "z=1 flag label=\"a b\\\"c\\\\d\"") == 0,
          "fixed-profile daily prepare must use embedded request profile");

    /* Failure must leave prepared/buffer untouched. */
    profile.kind = RAPHAEL_BOOT_REQUEST_NONE;
    profile.profile[0] = '\0';
    memset(&prepared, 0xA5, sizeof prepared);
    prepared_snapshot = prepared;
    memset(buffer_snapshot, 0x5A, sizeof buffer_snapshot);
    memcpy(context.bootargs_buffer, buffer_snapshot,
           sizeof buffer_snapshot);
    status = raphael_darwin_prepare_fixed(&fixed, &prepared);
    check(status == RAPHAEL_BOOT_ERR_EMPTY_CONFIG,
          "fixed-profile NONE request must fail closed as EMPTY_CONFIG");
    check(memcmp(&prepared, &prepared_snapshot, sizeof prepared) == 0 &&
              memcmp(context.bootargs_buffer, buffer_snapshot,
                     sizeof buffer_snapshot) == 0,
          "failed fixed-profile NONE prepare must not mutate outputs");

    profile.kind = RAPHAEL_BOOT_REQUEST_PROFILE;
    set_text(profile.profile, sizeof profile.profile, "ghost");
    status = raphael_darwin_prepare_fixed(&fixed, &prepared);
    check(status == RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE &&
              memcmp(&prepared, &prepared_snapshot, sizeof prepared) == 0 &&
              memcmp(context.bootargs_buffer, buffer_snapshot,
                     sizeof buffer_snapshot) == 0,
          "fixed-profile unknown request must fail as UNKNOWN_PROFILE");

    profile.version = RAPHAEL_BOOT_CONTRACT_VERSION + 1u;
    check(raphael_darwin_prepare_fixed(&fixed, &prepared) ==
              RAPHAEL_BOOT_ERR_BAD_VERSION,
          "fixed-profile bad request version must fail as BAD_VERSION");
    profile.version = RAPHAEL_BOOT_CONTRACT_VERSION;
    profile.kind = 7u;
    check(raphael_darwin_prepare_fixed(&fixed, &prepared) ==
              RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
          "fixed-profile bad request kind must fail as INVALID_ARGUMENT");
    profile.kind = RAPHAEL_BOOT_REQUEST_PROFILE;
    profile.profile[0] = '\0';
    check(raphael_darwin_prepare_fixed(&fixed, &prepared) ==
              RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
          "fixed-profile empty request profile must fail as INVALID_ARGUMENT");

    fixed.boot_config = NULL;
    check(raphael_darwin_prepare_fixed(&fixed, &prepared) ==
              RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
          "fixed-profile NULL boot config must fail as INVALID_ARGUMENT");
    fixed.boot_config = &context.boot.config;
    fixed.request = NULL;
    check(raphael_darwin_prepare_fixed(&fixed, &prepared) ==
              RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
          "fixed-profile NULL request must fail as INVALID_ARGUMENT");
    fixed.request = &profile;
    {
        uint8_t misaligned[sizeof prepared + 1u];
        check(raphael_darwin_prepare_fixed(
                  &fixed,
                  (raphael_darwin_prepared_t *)(void *)(misaligned + 1u)) ==
                  RAPHAEL_BOOT_ERR_BAD_ALIGNMENT,
              "fixed-profile misaligned output must fail as BAD_ALIGNMENT");
    }

    /* Fixed-profile XNU mapping with synthetic window facts. */
    {
        xnu_context_t xnu_context;
        raphael_xnu_boot_params_t params;
        raphael_darwin_fixed_request_t xnu_fixed;
        _Alignas(8) raphael_darwin_xnu_prepared_t xnu_prepared;
        _Alignas(8) raphael_darwin_xnu_prepared_t xnu_snapshot;
        char xnu_buffer_snapshot[128];
        raphael_boot_request_t xnu_profile;

        xnu_context_init(&xnu_context);
        params = xnu_context.params;
        memset(&xnu_profile, 0, sizeof xnu_profile);
        xnu_profile.version = RAPHAEL_BOOT_CONTRACT_VERSION;
        xnu_profile.kind = RAPHAEL_BOOT_REQUEST_PROFILE;
        set_text(xnu_profile.profile, sizeof xnu_profile.profile, "daily");
        xnu_fixed.boot_config = &xnu_context.boot.config;
        xnu_fixed.request = &xnu_profile;
        xnu_fixed.memory_map = &xnu_context.map;
        xnu_fixed.adt = xnu_context.adt;
        xnu_fixed.kernel_entry = xnu_context.request.kernel_entry;
        xnu_fixed.bootargs_buffer = xnu_context.bootargs_buffer;
        xnu_fixed.bootargs_capacity = sizeof xnu_context.bootargs_buffer;

        memset(&xnu_prepared, 0xA5, sizeof xnu_prepared);
        memcpy(xnu_buffer_snapshot, xnu_context.bootargs_buffer,
               sizeof xnu_buffer_snapshot);
        status = raphael_darwin_xnu_prepare_fixed(&xnu_fixed, &params,
                                                  &xnu_prepared);
        check(status == RAPHAEL_BOOT_OK &&
                  xnu_prepared.boot_args.Revision ==
                      RAPHAEL_XNU_BOOT_ARGS_USE_REVISION &&
                  xnu_prepared.boot_args.Version ==
                      RAPHAEL_XNU_BOOT_ARGS_USE_VERSION &&
                  xnu_prepared.boot_args.deviceTreeP ==
                      xnu_expected_device_tree_p() &&
                  xnu_prepared.boot_args.deviceTreeLength ==
                      (uint32_t)xnu_context.adt.size &&
                  xnu_prepared.boot_args.virtBase ==
                      XNU_TEST_VIRT_BASE &&
                  xnu_prepared.kernel_entry ==
                      XNU_TEST_KERNEL_ENTRY &&
                  strcmp(xnu_prepared.boot_args.CommandLine,
                         "z=1 flag label=\"a b\\\"c\\\\d\"") == 0 &&
                  strcmp(xnu_context.bootargs_buffer,
                         "z=1 flag label=\"a b\\\"c\\\\d\"") == 0,
              "fixed-profile XNU prepare mapping/CommandLine mismatch");

        set_text(xnu_profile.profile, sizeof xnu_profile.profile, "ghost");
        memset(&xnu_prepared, 0xA5, sizeof xnu_prepared);
        xnu_snapshot = xnu_prepared;
        memcpy(xnu_buffer_snapshot, xnu_context.bootargs_buffer,
               sizeof xnu_buffer_snapshot);
        status = raphael_darwin_xnu_prepare_fixed(&xnu_fixed, &params,
                                                  &xnu_prepared);
        check(status == RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE &&
                  memcmp(&xnu_prepared, &xnu_snapshot,
                         sizeof xnu_prepared) == 0 &&
                  memcmp(xnu_context.bootargs_buffer, xnu_buffer_snapshot,
                         sizeof xnu_buffer_snapshot) == 0,
              "failed fixed-profile XNU prepare must not mutate outputs");
        check(raphael_darwin_xnu_prepare_fixed(NULL, &params,
                                               &xnu_prepared) ==
                  RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
              "fixed-profile XNU NULL request must fail");
    }
}

int main(void)
{
    test_contract_layout();
    test_default_and_one_shot_selection();
    test_fixed_profile_prepare_and_xnu();
    test_bootargs_format_and_capacity();
    test_bootargs_failure_paths();
    test_memory_map_adt_entry_failures();
    test_enter_jump_and_failure();
    test_xnu_boot_args_layout();
    test_xnu_mapping_fields_and_bytes();
    test_xnu_commandline_limits_and_capacity();
    test_xnu_window_and_bad_input_failures();

    if (failures != 0) {
        fprintf(stderr, "darwin_host: FAIL (%d failure(s))\n", failures);
        return 1;
    }
    printf("darwin_host: PASS\n");
    return 0;
}
