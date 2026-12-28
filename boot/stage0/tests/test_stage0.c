/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for boot/common/include/raphael_boot_contract.h and
 * boot/stage0/src/stage0.c (T-M1-06).
 *
 * Each check prints the defect it catches:
 *   - one-shot PROFILE request not forwarded unchanged to the next stage
 *     (priority/request regression, e.g. silently downgraded to NONE);
 *   - malformed payloads or out-of-bounds lengths accepted (bad magic,
 *     header/format version, header_size/total_size mismatch, flags/reserved,
 *     oversized region_count, truncated/extra region bytes, zero-size/unknown
 *     region kinds, overflow, non-canonical request profile);
 *   - overlapping memory regions accepted;
 *   - next_entry outside executable memory map or misaligned/zero accepted;
 *   - ADT missing/overflowing/outside an ADT region accepted;
 *   - handoff contract version/struct_size/memory-map/ADT fields not set or
 *     reserved bytes not zeroed;
 *   - stage0 jumping to the next stage on any failure or mutating caller
 *     storage on failure;
 *   - NULL/misaligned arguments accepted.
 */
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "stage0.h"

#define TEST_REGION_COUNT 4u
#define TEST_PAYLOAD_MAX_BYTES 1024u

static int failures;

static void check(int condition, const char *defect)
{
    if (!condition) {
        fprintf(stderr, "FAIL: %s\n", defect);
        failures++;
    }
}

typedef struct payload_fixture {
    _Alignas(RAPHAEL_BOOT_HANDOFF_ALIGN) uint8_t bytes[TEST_PAYLOAD_MAX_BYTES];
    uint32_t size;
} payload_fixture_t;

static raphael_stage0_payload_header_t *fixture_header(payload_fixture_t *fixture)
{
    return (raphael_stage0_payload_header_t *)(void *)fixture->bytes;
}

static raphael_boot_memory_region_t *fixture_regions(payload_fixture_t *fixture)
{
    return (raphael_boot_memory_region_t *)(void *)(
        fixture->bytes + sizeof(raphael_stage0_payload_header_t));
}

static void set_profile_text(char *dst, size_t capacity, const char *text)
{
    size_t index = 0;

    memset(dst, 0, capacity);
    while (index + 1u < capacity && text[index] != '\0') {
        dst[index] = text[index];
        index++;
    }
}

static void fixture_init(payload_fixture_t *fixture)
{
    raphael_stage0_payload_header_t *header;
    raphael_boot_memory_region_t *regions;

    memset(fixture, 0, sizeof *fixture);
    fixture->size = (uint32_t)(sizeof(raphael_stage0_payload_header_t) +
                               TEST_REGION_COUNT *
                                   sizeof(raphael_boot_memory_region_t));
    header = fixture_header(fixture);
    header->magic = RAPHAEL_STAGE0_PAYLOAD_MAGIC;
    header->format_version = RAPHAEL_STAGE0_FORMAT_VERSION;
    header->header_size = (uint16_t)sizeof(raphael_stage0_payload_header_t);
    header->total_size = fixture->size;
    header->flags = 0u;
    header->next_entry = 0x90000000u;
    header->adt_base = 0x91000000u;
    header->adt_size = 0x20000u;
    header->request.version = RAPHAEL_BOOT_CONTRACT_VERSION;
    header->request.kind = RAPHAEL_BOOT_REQUEST_NONE;
    header->region_count = TEST_REGION_COUNT;
    header->reserved = 0u;

    regions = fixture_regions(fixture);
    regions[0].base = 0x80000000u;
    regions[0].size = 0x200000u;
    regions[0].kind = RAPHAEL_BOOT_MEMORY_BOOTLOADER;
    regions[0].attributes = 0u;
    regions[1].base = 0x90000000u;
    regions[1].size = 0x100000u;
    regions[1].kind = RAPHAEL_BOOT_MEMORY_USABLE;
    regions[1].attributes = 0u;
    regions[2].base = 0x91000000u;
    regions[2].size = 0x40000u;
    regions[2].kind = RAPHAEL_BOOT_MEMORY_ADT;
    regions[2].attributes = 0u;
    regions[3].base = 0x92000000u;
    regions[3].size = 0x200000u;
    regions[3].kind = RAPHAEL_BOOT_MEMORY_KERNEL;
    regions[3].attributes = 0u;
}

static void set_profile_request(payload_fixture_t *fixture, const char *profile)
{
    raphael_stage0_payload_header_t *header = fixture_header(fixture);

    header->request.kind = RAPHAEL_BOOT_REQUEST_PROFILE;
    set_profile_text(header->request.profile, RAPHAEL_BOOT_PROFILE_NAME_MAX,
                     profile);
}

static uint32_t jump_calls;
static uint64_t jump_entry;
static const raphael_boot_handoff_t *jump_handoff;
static const raphael_boot_request_t *jump_request;

static void record_jump(uint64_t entry,
                        const raphael_boot_handoff_t *handoff,
                        const raphael_boot_request_t *request)
{
    jump_calls++;
    jump_entry = entry;
    jump_handoff = handoff;
    jump_request = request;
}

static void reset_jump_record(void)
{
    jump_calls = 0u;
    jump_entry = 0u;
    jump_handoff = NULL;
    jump_request = NULL;
}

static int memory_is_zero(const void *pointer, size_t size)
{
    const uint8_t *bytes = (const uint8_t *)pointer;
    size_t index;

    for (index = 0; index < size; index++) {
        if (bytes[index] != 0u) {
            return 0;
        }
    }
    return 1;
}

static int memory_is_byte(const void *pointer, size_t size, uint8_t value)
{
    const uint8_t *bytes = (const uint8_t *)pointer;
    size_t index;

    for (index = 0; index < size; index++) {
        if (bytes[index] != value) {
            return 0;
        }
    }
    return 1;
}

static void expect_failure(payload_fixture_t *fixture,
                           const void *payload,
                           uint64_t payload_size,
                           raphael_boot_result_t expected,
                           const char *defect)
{
    raphael_stage0_context_t context;
    raphael_stage0_context_t sentinel;
    raphael_boot_result_t result;

    memset(&sentinel, 0xA5, sizeof sentinel);
    context = sentinel;
    result = raphael_stage0_prepare(payload, payload_size, &context);
    check(result == expected, defect);
    check(memcmp(&context, &sentinel, sizeof context) == 0,
          "failed stage0_prepare must leave caller context untouched");

    reset_jump_record();
    context = sentinel;
    result = raphael_stage0_enter(payload, payload_size, &context, record_jump);
    check(result == expected, defect);
    check(jump_calls == 0u,
          "failed stage0_enter must not jump to the next stage");
    check(memcmp(&context, &sentinel, sizeof context) == 0,
          "failed stage0_enter must leave caller context untouched");
    (void)fixture;
}

static void test_contract_and_layout(void)
{
    payload_fixture_t fixture;
    raphael_stage0_context_t context;

    check(RAPHAEL_BOOT_CONTRACT_VERSION == 1u,
          "boot contract ABI version must stay 1 for this task");
    check(RAPHAEL_STAGE0_FORMAT_VERSION == 1u,
          "stage0 payload format version must stay 1 for this task");
    check(RAPHAEL_STAGE0_PAYLOAD_MAGIC == 0x31305352u,
          "stage0 payload magic must be the fixed little-endian RS01 value");
    check(sizeof(raphael_stage0_payload_header_t) == 72u &&
              _Alignof(raphael_stage0_payload_header_t) ==
                  RAPHAEL_BOOT_HANDOFF_ALIGN,
          "stage0 payload header must stay 72 bytes and 8-byte aligned");
    check(offsetof(raphael_stage0_payload_header_t, next_entry) == 16u &&
              offsetof(raphael_stage0_payload_header_t, adt_base) == 24u &&
              offsetof(raphael_stage0_payload_header_t, adt_size) == 32u &&
              offsetof(raphael_stage0_payload_header_t, request) == 40u &&
              offsetof(raphael_stage0_payload_header_t, region_count) == 64u &&
              offsetof(raphael_stage0_payload_header_t, reserved) == 68u,
          "stage0 payload header field offsets changed");
    check(sizeof(raphael_stage0_context_t) == 104u &&
              _Alignof(raphael_stage0_context_t) == RAPHAEL_BOOT_HANDOFF_ALIGN &&
              offsetof(raphael_stage0_context_t, handoff) == 0u &&
              offsetof(raphael_stage0_context_t, request) == 72u &&
              offsetof(raphael_stage0_context_t, next_entry) == 96u,
          "stage0 context layout changed");

    fixture_init(&fixture);
    memset(&context, 0x5A, sizeof context);
    check(raphael_stage0_prepare(&fixture, fixture.size, &context) ==
              RAPHAEL_BOOT_OK,
          "canonical payload must be accepted");
    check(context.handoff.version == RAPHAEL_BOOT_CONTRACT_VERSION &&
              context.handoff.struct_size ==
                  (uint32_t)sizeof(raphael_boot_handoff_t),
          "handoff must carry contract version and exact struct_size");
    check(context.handoff.memory_map.version == RAPHAEL_BOOT_CONTRACT_VERSION &&
              context.handoff.memory_map.region_count == TEST_REGION_COUNT &&
              context.handoff.memory_map.regions ==
                  (const raphael_boot_memory_region_t *)(const void *)(
                      fixture.bytes + sizeof(raphael_stage0_payload_header_t)),
          "handoff memory_map must point at the validated payload region array");
    check(context.handoff.memory_map.regions[0].base == 0x80000000u &&
              context.handoff.memory_map.regions[2].kind ==
                  RAPHAEL_BOOT_MEMORY_ADT &&
              context.handoff.memory_map.regions[3].kind ==
                  RAPHAEL_BOOT_MEMORY_KERNEL,
          "handoff memory_map must preserve region base/kind fields");
    check((uintptr_t)context.handoff.adt.base == 0x91000000u &&
              context.handoff.adt.size == 0x20000u,
          "handoff ADT must preserve validated base/size");
    check(context.handoff.config == NULL,
          "stage0 must leave handoff config NULL for boot/menu to fill");
    check(memory_is_zero(context.handoff.selected_profile,
                         sizeof context.handoff.selected_profile),
          "stage0 must leave selected_profile zeroed for boot/menu");
    check(context.handoff.reserved[0] == 0u &&
              context.handoff.reserved[1] == 0u,
          "handoff reserved words must be zeroed");
    check(context.request.version == RAPHAEL_BOOT_CONTRACT_VERSION &&
              context.request.kind == RAPHAEL_BOOT_REQUEST_NONE &&
              memory_is_zero(context.request.profile,
                             sizeof context.request.profile),
          "no-request payload must produce a canonical NONE request");
    check(context.next_entry == 0x90000000u,
          "context must preserve the validated next-stage entry address");
}

static void test_valid_none_payload_and_jump(void)
{
    payload_fixture_t fixture;
    raphael_stage0_context_t context;
    raphael_stage0_context_t sentinel;

    fixture_init(&fixture);
    reset_jump_record();
    memset(&sentinel, 0xA5, sizeof sentinel);
    context = sentinel;
    check(raphael_stage0_prepare(&fixture, fixture.size, &context) ==
              RAPHAEL_BOOT_OK,
          "prepare must succeed on a canonical NONE-request payload");
    check(jump_calls == 0u,
          "stage0_prepare must not jump to the next stage");
    check(memcmp(&context, &sentinel, sizeof context) != 0,
          "successful stage0_prepare must populate caller context");

    reset_jump_record();
    context = sentinel;
    check(raphael_stage0_enter(&fixture, fixture.size, &context, record_jump) ==
              RAPHAEL_BOOT_OK,
          "enter must succeed on a canonical NONE-request payload");
    check(jump_calls == 1u,
          "successful stage0_enter must invoke the next-stage jump exactly once");
    check(jump_entry == 0x90000000u &&
              jump_handoff == &context.handoff &&
              jump_request == &context.request,
          "stage0_enter must pass validated entry/handoff/request to jump");
    check(jump_handoff->version == RAPHAEL_BOOT_CONTRACT_VERSION &&
              jump_handoff->struct_size ==
                  (uint32_t)sizeof(raphael_boot_handoff_t),
          "jump handoff must carry contract version and exact struct_size");
    check(jump_request->kind == RAPHAEL_BOOT_REQUEST_NONE,
          "jump request must stay NONE when payload has no one-shot request");
}

static void test_profile_request_forwarded_priority(void)
{
    static const char *const profiles[] = {"daily", "debug", "recovery",
                                           "abcdefghijklmno"};
    size_t profile_index;
    size_t index;

    for (profile_index = 0;
         profile_index < sizeof profiles / sizeof profiles[0];
         profile_index++) {
        payload_fixture_t fixture;
        raphael_stage0_context_t context;

        fixture_init(&fixture);
        set_profile_request(&fixture, profiles[profile_index]);
        memset(&context, 0, sizeof context);
        check(raphael_stage0_prepare(&fixture, fixture.size, &context) ==
                  RAPHAEL_BOOT_OK,
              "canonical PROFILE payload must be accepted");
        check(context.request.version == RAPHAEL_BOOT_CONTRACT_VERSION &&
                  context.request.kind == RAPHAEL_BOOT_REQUEST_PROFILE &&
                  strcmp(context.request.profile, profiles[profile_index]) == 0,
              "one-shot PROFILE request must be forwarded unchanged "
              "(highest-priority request must not be dropped or downgraded)");
        check(memory_is_zero(context.handoff.selected_profile,
                             sizeof context.handoff.selected_profile),
              "stage0 must not pre-select a profile before boot/menu");

        reset_jump_record();
        check(raphael_stage0_enter(&fixture, fixture.size, &context,
                                   record_jump) == RAPHAEL_BOOT_OK,
              "enter must succeed for canonical PROFILE payload");
        check(jump_calls == 1u && jump_request == &context.request &&
                  jump_request->kind == RAPHAEL_BOOT_REQUEST_PROFILE &&
                  strcmp(jump_request->profile,
                         profiles[profile_index]) == 0,
              "next-stage jump must receive the forwarded PROFILE request");

        for (index = 0; index < RAPHAEL_BOOT_PROFILE_NAME_MAX; index++) {
            if (profiles[profile_index][index] == '\0') {
                break;
            }
        }
        check(index == strlen(profiles[profile_index]) &&
                  index < RAPHAEL_BOOT_PROFILE_NAME_MAX,
              "profile fixture length must fit the contract bound");
    }
}

static void test_argument_and_alignment_failures(void)
{
    payload_fixture_t fixture;
    raphael_stage0_context_t context;
    raphael_stage0_context_t sentinel;
    uint64_t backing[20];
    raphael_stage0_context_t *misaligned =
        (raphael_stage0_context_t *)(void *)((uint8_t *)backing + 1u);
    raphael_boot_result_t result;

    fixture_init(&fixture);
    memset(&sentinel, 0xA5, sizeof sentinel);

    context = sentinel;
    check(raphael_stage0_prepare(NULL, fixture.size, &context) ==
              RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
          "NULL payload must fail as INVALID_ARGUMENT");
    check(memcmp(&context, &sentinel, sizeof context) == 0,
          "NULL payload failure must leave context untouched");
    check(raphael_stage0_prepare(&fixture, 0u, &context) ==
              RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
          "zero payload size must fail as INVALID_ARGUMENT");
    check(raphael_stage0_prepare(&fixture, fixture.size, NULL) ==
              RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
          "NULL output context must fail as INVALID_ARGUMENT");

    reset_jump_record();
    context = sentinel;
    check(raphael_stage0_enter(&fixture, fixture.size, &context, NULL) ==
              RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
          "NULL jump callback must fail as INVALID_ARGUMENT");
    check(jump_calls == 0u &&
              memcmp(&context, &sentinel, sizeof context) == 0,
          "NULL jump failure must not mutate context");
    check(raphael_stage0_enter(&fixture, fixture.size, NULL, record_jump) ==
              RAPHAEL_BOOT_ERR_INVALID_ARGUMENT &&
              jump_calls == 0u,
          "NULL context storage must fail as INVALID_ARGUMENT without jump");

    expect_failure(&fixture, fixture.bytes + 1u, fixture.size,
                   RAPHAEL_BOOT_ERR_BAD_ALIGNMENT,
                   "misaligned payload base must fail as BAD_ALIGNMENT");

    memset(backing, 0xA5, sizeof backing);
    result = raphael_stage0_prepare(&fixture, fixture.size, misaligned);
    check(result == RAPHAEL_BOOT_ERR_BAD_ALIGNMENT,
          "misaligned output context must fail as BAD_ALIGNMENT");
    check(memory_is_byte((const void *)backing, sizeof backing, 0xA5u),
          "misaligned output context must not be written");
    reset_jump_record();
    result = raphael_stage0_enter(&fixture, fixture.size, misaligned,
                                  record_jump);
    check(result == RAPHAEL_BOOT_ERR_BAD_ALIGNMENT &&
              jump_calls == 0u,
          "misaligned enter storage must fail without jumping");
    check(memory_is_byte((const void *)backing, sizeof backing, 0xA5u),
          "misaligned enter storage must not be written");
}

static void test_payload_header_failures(void)
{
    payload_fixture_t fixture;
    raphael_stage0_payload_header_t *header;

    fixture_init(&fixture);
    header = fixture_header(&fixture);
    expect_failure(&fixture, &fixture,
                   sizeof(raphael_stage0_payload_header_t) - 1u,
                   RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "truncated payload header must fail as INVALID_CONFIG");

    fixture_init(&fixture);
    header = fixture_header(&fixture);
    header->magic = 0x31305353u;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "bad payload magic must fail as INVALID_CONFIG");

    fixture_init(&fixture);
    header = fixture_header(&fixture);
    header->format_version = 0u;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_BAD_VERSION,
                   "zero payload format version must fail as BAD_VERSION");
    header->format_version = RAPHAEL_STAGE0_FORMAT_VERSION + 1u;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_BAD_VERSION,
                   "newer payload format version must fail as BAD_VERSION");

    fixture_init(&fixture);
    header = fixture_header(&fixture);
    header->header_size = (uint16_t)(sizeof(*header) - 8u);
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "wrong header_size must fail as INVALID_CONFIG");
    header->header_size = (uint16_t)(sizeof(*header) + 8u);
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "oversized header_size must fail as INVALID_CONFIG");

    fixture_init(&fixture);
    header = fixture_header(&fixture);
    header->flags = 1u;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "non-zero payload flags must fail as INVALID_CONFIG");

    fixture_init(&fixture);
    header = fixture_header(&fixture);
    header->reserved = 1u;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "non-zero header reserved field must fail as INVALID_CONFIG");

    fixture_init(&fixture);
    expect_failure(&fixture, &fixture, (uint64_t)fixture.size + 8u,
                   RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "payload_size larger than declared total_size must fail "
                   "(trailing bytes rejected)");
    fixture_init(&fixture);
    expect_failure(&fixture, &fixture, (uint64_t)fixture.size - 8u,
                   RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "payload_size smaller than declared total_size must fail "
                   "(truncation rejected)");
    fixture_init(&fixture);
    header = fixture_header(&fixture);
    header->total_size = fixture.size + 8u;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "declared total_size mismatch must fail as INVALID_CONFIG");

    fixture_init(&fixture);
    header = fixture_header(&fixture);
    header->request.version = 0u;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_BAD_VERSION,
                   "zero request contract version must fail as BAD_VERSION");
    header->request.version = RAPHAEL_BOOT_CONTRACT_VERSION + 1u;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_BAD_VERSION,
                   "newer request contract version must fail as BAD_VERSION");

    fixture_init(&fixture);
    header = fixture_header(&fixture);
    header->request.kind = 2u;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
                   "unknown request kind must fail as INVALID_ARGUMENT");
    header->request.kind = 0xffffffffu;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
                   "reserved request kind must fail as INVALID_ARGUMENT");

    fixture_init(&fixture);
    header = fixture_header(&fixture);
    header->request.kind = RAPHAEL_BOOT_REQUEST_NONE;
    header->request.profile[0] = 'd';
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
                   "NONE request with non-empty profile must fail "
                   "as INVALID_ARGUMENT");

    fixture_init(&fixture);
    header = fixture_header(&fixture);
    header->request.kind = RAPHAEL_BOOT_REQUEST_PROFILE;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
                   "PROFILE request with empty profile name must fail "
                   "as INVALID_ARGUMENT");

    fixture_init(&fixture);
    header = fixture_header(&fixture);
    header->request.kind = RAPHAEL_BOOT_REQUEST_PROFILE;
    memset(header->request.profile, 'a', sizeof header->request.profile);
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
                   "PROFILE request without NUL terminator must fail "
                   "as INVALID_ARGUMENT");

    fixture_init(&fixture);
    set_profile_request(&fixture, "debug");
    header = fixture_header(&fixture);
    header->request.profile[RAPHAEL_BOOT_PROFILE_NAME_MAX - 1u] = 'x';
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
                   "PROFILE request with non-canonical bytes after NUL must "
                   "fail as INVALID_ARGUMENT");
}

static void test_region_and_bounds_failures(void)
{
    payload_fixture_t fixture;
    raphael_stage0_payload_header_t *header;
    raphael_boot_memory_region_t *regions;

    fixture_init(&fixture);
    header = fixture_header(&fixture);
    header->region_count = 0u;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "zero memory region_count must fail as INVALID_CONFIG");

    fixture_init(&fixture);
    header = fixture_header(&fixture);
    header->region_count = RAPHAEL_BOOT_MAX_MEMORY_REGIONS + 1u;
    fixture.size = (uint32_t)(sizeof(*header) + header->region_count *
                                                     sizeof(raphael_boot_memory_region_t));
    header->total_size = fixture.size;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "region_count above contract bound must fail "
                   "as INVALID_CONFIG");

    fixture_init(&fixture);
    header = fixture_header(&fixture);
    header->region_count = TEST_REGION_COUNT - 1u;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "region_count not matching payload length must fail "
                   "(unparsed trailing bytes rejected)");

    fixture_init(&fixture);
    regions = fixture_regions(&fixture);
    regions[1].size = 0u;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "zero-size memory region must fail as INVALID_CONFIG");

    fixture_init(&fixture);
    regions = fixture_regions(&fixture);
    regions[0].kind = (uint32_t)RAPHAEL_BOOT_MEMORY_ADT + 1u;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "unknown memory region kind must fail as INVALID_CONFIG");

    fixture_init(&fixture);
    regions = fixture_regions(&fixture);
    regions[0].attributes = 1u;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "non-zero memory region attributes must fail as "
                   "INVALID_CONFIG");

    fixture_init(&fixture);
    regions = fixture_regions(&fixture);
    regions[0].base = 0xfffffffffffffff0u;
    regions[0].size = 0x100u;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "memory region base+size overflow must fail as "
                   "INVALID_CONFIG");

    fixture_init(&fixture);
    regions = fixture_regions(&fixture);
    regions[2].base = 0x90080000u;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_OVERLAP,
                   "overlapping memory regions must fail as OVERLAP");
}

static void test_next_entry_and_adt_failures(void)
{
    payload_fixture_t fixture;
    raphael_stage0_payload_header_t *header;
    raphael_boot_memory_region_t *regions;

    fixture_init(&fixture);
    header = fixture_header(&fixture);
    header->next_entry = 0u;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "zero next_entry must fail as INVALID_CONFIG");

    fixture_init(&fixture);
    header = fixture_header(&fixture);
    header->next_entry = 0x90000002u;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "misaligned next_entry must fail as INVALID_CONFIG");

    fixture_init(&fixture);
    header = fixture_header(&fixture);
    header->next_entry = 0xa0000000u;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "next_entry outside every memory region must fail as "
                   "INVALID_CONFIG");

    fixture_init(&fixture);
    header = fixture_header(&fixture);
    header->next_entry = 0x91000000u;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "next_entry inside the ADT region must fail as "
                   "INVALID_CONFIG");

    fixture_init(&fixture);
    header = fixture_header(&fixture);
    header->next_entry = 0x92000000u;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "next_entry inside the kernel region must fail as "
                   "INVALID_CONFIG");

    fixture_init(&fixture);
    header = fixture_header(&fixture);
    regions = fixture_regions(&fixture);
    regions[1].size = 0x100002u;
    header->next_entry = 0x90100000u;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "next_entry without four instruction bytes inside its "
                   "region must fail as INVALID_CONFIG");

    fixture_init(&fixture);
    header = fixture_header(&fixture);
    header->adt_base = 0u;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "zero ADT base must fail as INVALID_CONFIG");

    fixture_init(&fixture);
    header = fixture_header(&fixture);
    header->adt_size = 0u;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "zero ADT size must fail as INVALID_CONFIG");

    fixture_init(&fixture);
    header = fixture_header(&fixture);
    header->adt_base = 0xfffffffffffffff0u;
    header->adt_size = 0x100u;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "ADT base+size overflow must fail as INVALID_CONFIG");

    fixture_init(&fixture);
    header = fixture_header(&fixture);
    header->adt_base = 0x90000000u;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "ADT outside an ADT-kind memory region must fail as "
                   "INVALID_CONFIG");

    fixture_init(&fixture);
    header = fixture_header(&fixture);
    header->adt_base = 0x9103f000u;
    header->adt_size = 0x2000u;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "ADT partially outside its ADT region must fail as "
                   "INVALID_CONFIG");

    fixture_init(&fixture);
    regions = fixture_regions(&fixture);
    regions[2].kind = RAPHAEL_BOOT_MEMORY_RESERVED;
    expect_failure(&fixture, &fixture, fixture.size,
                   RAPHAEL_BOOT_ERR_INVALID_CONFIG,
                   "ADT not covered by an ADT-kind region must fail as "
                   "INVALID_CONFIG");
}

static void test_bound_acceptance(void)
{
    payload_fixture_t fixture;
    raphael_stage0_payload_header_t *header;
    raphael_boot_memory_region_t *regions;
    raphael_stage0_context_t context;
    uint32_t index;

    /* 32 regions (contract maximum), adjacent (touching ends allowed). */
    memset(&fixture, 0, sizeof fixture);
    header = fixture_header(&fixture);
    fixture.size = (uint32_t)(sizeof(*header) +
                              RAPHAEL_BOOT_MAX_MEMORY_REGIONS *
                                  sizeof(raphael_boot_memory_region_t));
    header->magic = RAPHAEL_STAGE0_PAYLOAD_MAGIC;
    header->format_version = RAPHAEL_STAGE0_FORMAT_VERSION;
    header->header_size = (uint16_t)sizeof(*header);
    header->total_size = fixture.size;
    header->next_entry = 0x80010000u;
    header->adt_base = 0x80020000u;
    header->adt_size = 0x1000u;
    header->request.version = RAPHAEL_BOOT_CONTRACT_VERSION;
    header->request.kind = RAPHAEL_BOOT_REQUEST_NONE;
    header->region_count = RAPHAEL_BOOT_MAX_MEMORY_REGIONS;
    regions = fixture_regions(&fixture);
    for (index = 0; index < RAPHAEL_BOOT_MAX_MEMORY_REGIONS; index++) {
        regions[index].base = 0x80000000u + (uint64_t)index * 0x10000u;
        regions[index].size = 0x10000u;
        regions[index].kind = RAPHAEL_BOOT_MEMORY_RESERVED;
        regions[index].attributes = 0u;
    }
    regions[0].kind = RAPHAEL_BOOT_MEMORY_BOOTLOADER;
    regions[1].kind = RAPHAEL_BOOT_MEMORY_USABLE;
    regions[2].kind = RAPHAEL_BOOT_MEMORY_ADT;
    memset(&context, 0, sizeof context);
    check(raphael_stage0_prepare(&fixture, fixture.size, &context) ==
              RAPHAEL_BOOT_OK,
          "contract-maximum 32 adjacent regions must be accepted");
    check(context.handoff.memory_map.region_count ==
              RAPHAEL_BOOT_MAX_MEMORY_REGIONS,
          "handoff must preserve the maximum region count");

    /* next_entry exactly four bytes before the region end is accepted. */
    fixture_init(&fixture);
    header = fixture_header(&fixture);
    header->next_entry = 0x900ffffcu;
    memset(&context, 0, sizeof context);
    check(raphael_stage0_prepare(&fixture, fixture.size, &context) ==
              RAPHAEL_BOOT_OK &&
              context.next_entry == 0x900ffffcu,
          "next_entry with exactly four instruction bytes left must be accepted");

    /* ADT filling its region exactly is accepted. */
    fixture_init(&fixture);
    header = fixture_header(&fixture);
    header->adt_size = 0x40000u;
    memset(&context, 0, sizeof context);
    check(raphael_stage0_prepare(&fixture, fixture.size, &context) ==
              RAPHAEL_BOOT_OK &&
              context.handoff.adt.size == 0x40000u,
          "ADT exactly matching its ADT region size must be accepted");

    /* Adjacent regions touching at an endpoint are not overlapping. */
    fixture_init(&fixture);
    regions = fixture_regions(&fixture);
    regions[2].base = 0x90100000u;
    header = fixture_header(&fixture);
    header->next_entry = 0x90000000u;
    header->adt_base = 0x90100000u;
    memset(&context, 0, sizeof context);
    check(raphael_stage0_prepare(&fixture, fixture.size, &context) ==
              RAPHAEL_BOOT_OK,
          "adjacent regions touching at an endpoint must not be rejected "
          "as OVERLAP");
}

int main(void)
{
    test_contract_and_layout();
    test_valid_none_payload_and_jump();
    test_profile_request_forwarded_priority();
    test_argument_and_alignment_failures();
    test_payload_header_failures();
    test_region_and_bounds_failures();
    test_next_entry_and_adt_failures();
    test_bound_acceptance();

    if (failures != 0) {
        fprintf(stderr, "stage0_host: FAIL (%d failure(s))\n", failures);
        return 1;
    }
    printf("stage0_host: PASS\n");
    return 0;
}
