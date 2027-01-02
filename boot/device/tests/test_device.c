/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for boot/device real-device stage1 planning (T-M1-23).
 *
 * Exercises the real freestanding stage0 parser + stage1 direct planner:
 *   - device image header validation (magic/version/size, payload bounds and
 *     alignment, XNU window containment, runtime load-base match);
 *   - stage0 payload -> handoff -> fixed one-shot PROFILE request ->
 *     DarwinLoader XNU boot_args -> jump (daily/debug requests; NONE/unknown
 *     fail closed, no UEFI runtime or boot/menu selection);
 *   - failure matrix (bad header/handoff/profile/darwin/memory map) returns
 *     the expected error, leaves caller output untouched and never invokes
 *     jump.
 *
 * Each check prints the defect it catches.
 */
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "raphael_device_image.h"
#include "stage0.h"

#define TEST_IMAGE_BASE ((uint64_t)0x80080000u)
#define TEST_PHYS_BASE ((uint64_t)0x80000000u)
#define TEST_MEM_SIZE ((uint64_t)0x10000000u)
#define TEST_MEM_SIZE_ACTUAL ((uint64_t)0x10000000u)
#define TEST_TOP_OF_KERNEL_DATA ((uint64_t)0x80100000u)
#define TEST_VIRT_BASE ((uint64_t)0xfffffe0007000000u)
#define TEST_BOOT_FLAGS ((uint64_t)0x3u)
#define TEST_IMAGE_SIZE ((uint64_t)0x7000u)
#define TEST_PAYLOAD_OFFSET ((uint64_t)0x2000u)
#define TEST_KERNEL_BASE ((uint64_t)0x80083000u)
#define TEST_KERNEL_REGION_SIZE ((uint64_t)0x1000u)
#define TEST_KERNEL_ENTRY (TEST_KERNEL_BASE + 0x100u)
#define TEST_KERNEL_TEXT_VMADDR \
    (TEST_VIRT_BASE + (TEST_KERNEL_BASE - TEST_PHYS_BASE))
#define TEST_ADT_BASE ((uint64_t)0x80084000u)
#define TEST_ADT_SIZE ((uint64_t)0x1000u)
#define TEST_HANDOFF_OFFSET ((uint64_t)0x5000u)
#define TEST_HANDOFF_BASE ((uint64_t)0x80085000u)
#define TEST_HANDOFF_SIZE ((uint64_t)0x2000u)
#define TEST_HANDOFF_END ((uint64_t)0x80087000u)
#define TEST_STAGE1_ENTRY (TEST_IMAGE_BASE + 0x80u)
#define TEST_PAYLOAD_REGIONS 5u
#define TEST_PAYLOAD_SIZE \
    ((uint32_t)(sizeof(raphael_stage0_payload_header_t) + \
                TEST_PAYLOAD_REGIONS * sizeof(raphael_boot_memory_region_t)))

#define TEST_DAILY_BOOTARGS "console=ttyS0 daily_only=1"
#define TEST_DEBUG_BOOTARGS "console=ttyS0 debug_only=1"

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

static int pattern_intact(const void *buffer, size_t size, unsigned char value)
{
    const unsigned char *bytes = (const unsigned char *)buffer;
    size_t index;

    for (index = 0; index < size; index++) {
        if (bytes[index] != value) {
            return 0;
        }
    }
    return 1;
}

static raphael_boot_profile_t g_profiles[3] = {
    { "daily", 2u },
    { "debug", 2u },
    { "recovery", 0u },
};
static const char g_bootargs_blob[] =
    "console=ttyS0\0daily_only=1\0console=ttyS0\0debug_only=1";

static raphael_boot_config_t make_boot_config(void)
{
    raphael_boot_config_t config;

    memset(&config, 0, sizeof config);
    config.version = RAPHAEL_BOOT_CONTRACT_VERSION;
    config.profile_count = 3u;
    config.profiles = g_profiles;
    config.bootargs.data = g_bootargs_blob;
    config.bootargs.size = (uint32_t)sizeof g_bootargs_blob;
    config.bootargs.reserved = 0u;
    return config;
}

static void make_header(raphael_device_image_header_t *header)
{
    memset(header, 0, sizeof *header);
    header->magic = RAPHAEL_DEVICE_IMAGE_MAGIC;
    header->version = RAPHAEL_DEVICE_IMAGE_VERSION;
    header->header_size = (uint16_t)sizeof *header;
    header->image_load_base = TEST_IMAGE_BASE;
    header->image_size = TEST_IMAGE_SIZE;
    header->payload_offset = TEST_PAYLOAD_OFFSET;
    header->payload_size = TEST_PAYLOAD_SIZE;
    header->kernel_entry = TEST_KERNEL_ENTRY;
    header->xnu_virt_base = TEST_VIRT_BASE;
    header->xnu_phys_base = TEST_PHYS_BASE;
    header->xnu_mem_size = TEST_MEM_SIZE;
    header->xnu_mem_size_actual = TEST_MEM_SIZE_ACTUAL;
    header->xnu_top_of_kernel_data = TEST_TOP_OF_KERNEL_DATA;
    header->xnu_boot_flags = TEST_BOOT_FLAGS;
    header->kernel_base = TEST_KERNEL_BASE;
    header->kernel_region_size = TEST_KERNEL_REGION_SIZE;
    header->kernel_text_vmaddr = TEST_KERNEL_TEXT_VMADDR;
    header->xnu_handoff_offset = TEST_HANDOFF_OFFSET;
    header->xnu_handoff_size = TEST_HANDOFF_SIZE;
}

static raphael_stage0_payload_header_t *
payload_header(uint8_t payload[256])
{
    return (raphael_stage0_payload_header_t *)(void *)payload;
}

static raphael_boot_memory_region_t *
payload_regions(uint8_t payload[256])
{
    return (raphael_boot_memory_region_t *)(void *)(
        payload + sizeof(raphael_stage0_payload_header_t));
}

static uint32_t build_payload(uint8_t payload[256],
                              uint32_t kind,
                              const char *profile)
{
    raphael_stage0_payload_header_t *header;
    raphael_boot_memory_region_t *regions;

    memset(payload, 0, 256u);
    header = payload_header(payload);
    regions = payload_regions(payload);
    header->magic = RAPHAEL_STAGE0_PAYLOAD_MAGIC;
    header->format_version = RAPHAEL_STAGE0_FORMAT_VERSION;
    header->header_size =
        (uint16_t)sizeof(raphael_stage0_payload_header_t);
    header->total_size = TEST_PAYLOAD_SIZE;
    header->flags = 0u;
    header->next_entry = TEST_STAGE1_ENTRY;
    header->adt_base = TEST_ADT_BASE;
    header->adt_size = TEST_ADT_SIZE;
    header->request.version = RAPHAEL_BOOT_CONTRACT_VERSION;
    header->request.kind = kind;
    if (profile != NULL) {
        set_text(header->request.profile, RAPHAEL_BOOT_PROFILE_NAME_MAX,
                 profile);
    }
    header->region_count = TEST_PAYLOAD_REGIONS;
    header->reserved = 0u;

    regions[0].base = TEST_IMAGE_BASE;
    regions[0].size = TEST_KERNEL_BASE - TEST_IMAGE_BASE;
    regions[0].kind = RAPHAEL_BOOT_MEMORY_BOOTLOADER;
    regions[1].base = TEST_KERNEL_BASE;
    regions[1].size = TEST_KERNEL_REGION_SIZE;
    regions[1].kind = RAPHAEL_BOOT_MEMORY_KERNEL;
    regions[2].base = TEST_ADT_BASE;
    regions[2].size = TEST_ADT_SIZE;
    regions[2].kind = RAPHAEL_BOOT_MEMORY_ADT;
    regions[3].base = TEST_HANDOFF_BASE;
    regions[3].size = TEST_HANDOFF_SIZE;
    regions[3].kind = RAPHAEL_BOOT_MEMORY_RESERVED;
    regions[4].base = TEST_HANDOFF_END;
    regions[4].size = 0x1000u;
    regions[4].kind = RAPHAEL_BOOT_MEMORY_USABLE;
    return TEST_PAYLOAD_SIZE;
}

static int make_context(uint8_t payload[256],
                        uint32_t kind,
                        const char *profile,
                        raphael_stage0_context_t *context)
{
    uint32_t size = build_payload(payload, kind, profile);

    return raphael_stage0_prepare(payload, size, context) == RAPHAEL_BOOT_OK;
}

static _Alignas(8) uint8_t g_payload[256];
static _Alignas(8) raphael_stage0_context_t g_context;
static _Alignas(8) raphael_device_stage1_state_t g_state;
static _Alignas(8) raphael_device_stage1_state_t g_prepared;

static int jump_count;
static uint64_t jump_entry;
static const raphael_xnu_boot_args_t *jump_boot_args;
static int prepared_count;
static int prepared_before_jump;

static void recording_jump(uint64_t entry,
                           const raphael_xnu_boot_args_t *boot_args)
{
    jump_count++;
    jump_entry = entry;
    jump_boot_args = boot_args;
}

static void recording_prepared(void *ctx)
{
    (void)ctx;
    prepared_count++;
    prepared_before_jump = (jump_count == 0);
}

static void expect_header_invalid(const raphael_device_image_header_t *header,
                                  const char *defect)
{
    memset(&g_state, 0xA5, sizeof g_state);
    check(raphael_device_stage1_prepare(header, &g_context.handoff,
                                        &g_context.request,
                                        &(raphael_boot_config_t){0},
                                        &g_state) != RAPHAEL_BOOT_OK,
          defect);
    check(pattern_intact(&g_state, sizeof g_state, 0xA5),
          "failure must leave out_state untouched (header check)");
}

static void test_header_validation(void)
{
    raphael_device_image_header_t header;

    make_header(&header);
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_OK,
          "valid device header must be accepted");
    check(raphael_device_validate_header(NULL, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
          "NULL header must return INVALID_ARGUMENT");
    check(raphael_device_validate_header(&header, 0u) ==
              RAPHAEL_BOOT_ERR_BAD_ALIGNMENT,
          "NULL runtime base must return BAD_ALIGNMENT");
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE + 4u) ==
              RAPHAEL_BOOT_ERR_BAD_ALIGNMENT,
          "misaligned runtime base must return BAD_ALIGNMENT");
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE + 0x1000u) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "runtime base != header image_load_base must be rejected");

    header = (raphael_device_image_header_t){0};
    make_header(&header);
    header.magic ^= 1u;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "bad device header magic must be rejected");
    make_header(&header);
    header.version = RAPHAEL_DEVICE_IMAGE_VERSION + 1u;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_BAD_VERSION,
          "bad device header version must return BAD_VERSION");
    make_header(&header);
    header.header_size = 64u;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "bad device header size must be rejected");
    make_header(&header);
    header.image_load_base = 0u;
    check(raphael_device_validate_header(&header, 0u) ==
              RAPHAEL_BOOT_ERR_BAD_ALIGNMENT,
          "zero runtime base must be rejected before header fields");
    header.image_load_base = TEST_IMAGE_BASE;
    header.image_size = 0u;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "zero image size must be rejected");
    make_header(&header);
    header.image_load_base = 0xfffffffffffff000u;
    check(raphael_device_validate_header(&header,
                                         0xfffffffffffff000u) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "image_load_base + image_size overflow must be rejected");
    make_header(&header);
    header.payload_offset = 0x80u;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "payload offset inside image headers must be rejected");
    make_header(&header);
    header.payload_offset = TEST_PAYLOAD_OFFSET + 4u;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "misaligned payload offset must be rejected");
    make_header(&header);
    header.payload_size = 0u;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "zero payload size must be rejected");
    make_header(&header);
    header.payload_offset = TEST_IMAGE_SIZE;
    header.payload_size = 8u;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "payload beyond image must be rejected");
    make_header(&header);
    header.payload_size = TEST_IMAGE_SIZE - TEST_PAYLOAD_OFFSET + 1u;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "payload_size past image end must be rejected");
    make_header(&header);
    header.xnu_virt_base = 0u;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "zero xnu virt base must be rejected");
    make_header(&header);
    header.xnu_phys_base = 0u;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "zero xnu phys base must be rejected");
    make_header(&header);
    header.xnu_mem_size = 0u;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "zero xnu mem size must be rejected");
    make_header(&header);
    header.xnu_mem_size = 0xffffffffffffffffu;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "xnu phys/virt window overflow must be rejected");
    make_header(&header);
    header.image_load_base = 0x7ff00000u;
    check(raphael_device_validate_header(&header, 0x7ff00000u) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "image below xnu physical window must be rejected");
    make_header(&header);
    header.xnu_top_of_kernel_data = 0x80084000u;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "image extending past top_of_kernel_data must be rejected");
    make_header(&header);
    header.xnu_mem_size = 0x10000u;
    header.xnu_mem_size_actual = 0u;
    header.xnu_top_of_kernel_data = 0x80090000u;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "image past xnu physical window end must be rejected");
    make_header(&header);
    header.xnu_mem_size_actual = TEST_MEM_SIZE - 1u;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "non-zero mem_size_actual below mem_size must be rejected");
    make_header(&header);
    header.xnu_top_of_kernel_data = TEST_PHYS_BASE - 0x4000u;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "top_of_kernel_data below phys_base must be rejected");
    make_header(&header);
    header.kernel_entry = 0u;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "zero kernel entry must be rejected");

    /* T-M1-27 post-kernel layout / XNU bootstrap mapping invariants. */
    make_header(&header);
    header.kernel_base = 0u;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "zero kernel base must be rejected");
    make_header(&header);
    header.kernel_base = TEST_IMAGE_BASE + TEST_PAYLOAD_OFFSET;
    header.kernel_text_vmaddr =
        TEST_VIRT_BASE + (header.kernel_base - TEST_PHYS_BASE);
    header.kernel_entry = header.kernel_base + 0x100u;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "kernel overlapping the payload must be rejected");
    make_header(&header);
    header.kernel_entry = TEST_KERNEL_BASE + TEST_KERNEL_REGION_SIZE;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "kernel entry outside the flattened kernel region must be rejected");
    make_header(&header);
    header.kernel_text_vmaddr = TEST_VIRT_BASE + 0x123000u;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "kernel_text_vmaddr inconsistent with XNU start.s KVA base must be rejected");
    make_header(&header);
    header.kernel_base = TEST_PHYS_BASE - 0x1000u;
    header.kernel_text_vmaddr = TEST_VIRT_BASE;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "kernel base below xnu phys base must be rejected");
    make_header(&header);
    header.kernel_region_size = 0x3000u;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "kernel region overlapping ADT/handoff must be rejected");
    make_header(&header);
    header.xnu_handoff_offset = TEST_HANDOFF_OFFSET + 4u;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "misaligned xnu_handoff_offset must be rejected");
    make_header(&header);
    header.xnu_handoff_size = 8u;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "xnu_handoff_size smaller than stage1 state must be rejected");
    make_header(&header);
    header.xnu_handoff_offset = TEST_IMAGE_SIZE - TEST_HANDOFF_SIZE + 8u;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "handoff storage extending past image_size must be rejected");
    make_header(&header);
    header.xnu_handoff_offset = 0x3000u;
    header.xnu_handoff_size = TEST_IMAGE_SIZE - 0x3000u;
    header.image_size = TEST_IMAGE_SIZE;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "handoff storage overlapping the kernel region must be rejected");

    make_header(&header);
    header.image_load_base = 0u;
    header.payload_offset = 0x10u;
    header.image_size = 0u;
    header.xnu_virt_base = 0u;
    header.xnu_phys_base = 0u;
    header.xnu_mem_size = 0u;
    header.xnu_top_of_kernel_data = 0u;
    header.xnu_mem_size_actual = 1u;
    header.kernel_entry = 1u;
    expect_header_invalid(&header, "invalid header must fail stage1_prepare");
}

static void test_stage1_prepare_success(void)
{
    raphael_device_image_header_t header;
    raphael_boot_config_t config = make_boot_config();
    raphael_boot_result_t status;
    raphael_boot_profile_t saved_profiles[3];

    raphael_device_stage1_state_t *storage = NULL;

    make_header(&header);
    check(raphael_device_handoff_storage(&header, &storage) ==
              RAPHAEL_BOOT_OK &&
              (uint64_t)(uintptr_t)storage == TEST_HANDOFF_BASE,
          "handoff storage must resolve to image_base + xnu_handoff_offset");
    check(offsetof(raphael_device_stage1_state_t, xnu_prepared) == 0u &&
              (uintptr_t)&g_state.xnu_prepared.boot_args ==
                  (uintptr_t)&g_state &&
              sizeof(raphael_device_stage1_state_t) == 2192u,
          "stage1 state must keep boot_args at offset 0 without UEFI/menu state");
    storage = (raphael_device_stage1_state_t *)(uintptr_t)0x1234u;
    check(raphael_device_handoff_storage(NULL, &storage) ==
              RAPHAEL_BOOT_ERR_INVALID_ARGUMENT &&
              (uint64_t)(uintptr_t)storage == 0x1234u,
          "NULL header handoff storage lookup must fail without writing output");
    check(raphael_device_handoff_storage(&header, NULL) ==
              RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
          "NULL handoff storage output must return INVALID_ARGUMENT");
    {
        raphael_device_image_header_t bad = header;
        bad.kernel_text_vmaddr ^= 0x1000u;
        storage = (raphael_device_stage1_state_t *)(uintptr_t)0x1234u;
        check(raphael_device_handoff_storage(&bad, &storage) !=
                  RAPHAEL_BOOT_OK &&
                  (uint64_t)(uintptr_t)storage == 0x1234u,
              "invalid layout must fail handoff storage lookup untouched");
    }
    memcpy(saved_profiles, g_profiles, sizeof g_profiles);
    check(make_context(g_payload, RAPHAEL_BOOT_REQUEST_PROFILE, "daily",
                       &g_context),
          "daily stage0 payload/context must parse");

    memset(&g_state, 0xA5, sizeof g_state);
    status = raphael_device_stage1_prepare(&header, &g_context.handoff,
                                           &g_context.request, &config,
                                           &g_state);
    check(status == RAPHAEL_BOOT_OK,
          "valid daily stage1 preparation must succeed");
    check(g_state.xnu_prepared.kernel_entry == TEST_KERNEL_ENTRY,
          "prepared boot_args must carry the kernel entry");
    check(g_state.xnu_prepared.boot_args.Revision ==
              RAPHAEL_XNU_BOOT_ARGS_USE_REVISION &&
              g_state.xnu_prepared.boot_args.Version ==
                  RAPHAEL_XNU_BOOT_ARGS_USE_VERSION,
          "boot_args must carry XNU revision/version 2");
    check(g_state.xnu_prepared.boot_args.virtBase == TEST_VIRT_BASE &&
              g_state.xnu_prepared.boot_args.physBase == TEST_PHYS_BASE &&
              g_state.xnu_prepared.boot_args.memSize == TEST_MEM_SIZE &&
              g_state.xnu_prepared.boot_args.memSizeActual ==
                  TEST_MEM_SIZE_ACTUAL &&
              g_state.xnu_prepared.boot_args.topOfKernelData ==
                  TEST_TOP_OF_KERNEL_DATA &&
              g_state.xnu_prepared.boot_args.bootFlags == TEST_BOOT_FLAGS,
          "boot_args must map xnu window parameters from device header");
    check(g_state.xnu_prepared.boot_args.deviceTreeP ==
              TEST_VIRT_BASE + (TEST_ADT_BASE - TEST_PHYS_BASE),
          "deviceTreeP must map ADT physical base into the XNU KVA window");
    check(g_state.xnu_prepared.boot_args.deviceTreeLength == TEST_ADT_SIZE,
          "deviceTreeLength must equal the ADT size");
    check(g_state.xnu_prepared.bootargs_length == strlen(TEST_DAILY_BOOTARGS),
          "bootargs_length must match selected daily bootargs");
    check(strcmp(g_state.xnu_prepared.boot_args.CommandLine,
                 TEST_DAILY_BOOTARGS) == 0,
          "boot_args CommandLine must contain canonical daily bootargs");
    check(strcmp(g_state.bootargs_buffer, TEST_DAILY_BOOTARGS) == 0,
          "stage1 bootargs buffer must contain canonical daily bootargs");

    check(make_context(g_payload, RAPHAEL_BOOT_REQUEST_PROFILE, "debug",
                       &g_context),
          "debug stage0 payload/context must parse");
    memset(&g_state, 0xA5, sizeof g_state);
    status = raphael_device_stage1_prepare(&header, &g_context.handoff,
                                           &g_context.request, &config,
                                           &g_state);
    check(status == RAPHAEL_BOOT_OK,
          "valid debug stage1 preparation must succeed");
    check(strcmp(g_state.bootargs_buffer, TEST_DEBUG_BOOTARGS) == 0,
          "debug request must emit debug bootargs");
    check(strcmp(g_state.xnu_prepared.boot_args.CommandLine,
                 TEST_DEBUG_BOOTARGS) == 0,
          "debug request must emit debug XNU CommandLine");

    /* Direct chain has no menu/default: NONE fails closed. */
    check(make_context(g_payload, RAPHAEL_BOOT_REQUEST_NONE, NULL,
                       &g_context),
          "NONE stage0 payload/context must parse");
    memset(&g_state, 0xA5, sizeof g_state);
    status = raphael_device_stage1_prepare(&header, &g_context.handoff,
                                           &g_context.request, &config,
                                           &g_state);
    check(status == RAPHAEL_BOOT_ERR_EMPTY_CONFIG,
          "NONE request must fail closed without menu default");
    check(pattern_intact(&g_state, sizeof g_state, 0xA5),
          "NONE request failure must leave out_state untouched");

    memcpy(g_profiles, saved_profiles, sizeof g_profiles);
    g_profiles[0].name[0] = 'D';
    check(make_context(g_payload, RAPHAEL_BOOT_REQUEST_PROFILE, "daily",
                       &g_context),
          "profile-mismatch stage0 payload/context must parse");
    memset(&g_state, 0xA5, sizeof g_state);
    status = raphael_device_stage1_prepare(&header, &g_context.handoff,
                                           &g_context.request, &config,
                                           &g_state);
    check(status == RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE,
          "unmatched boot_config profile must fail stage1 preparation");
    memcpy(g_profiles, saved_profiles, sizeof g_profiles);
    check(pattern_intact(&g_state, sizeof g_state, 0xA5),
          "boot_config failure must leave out_state untouched");
}

static void test_stage1_enter_jump_and_failures(void)
{
    raphael_device_image_header_t header;
    raphael_boot_config_t config = make_boot_config();
    raphael_boot_result_t status;

    make_header(&header);
    check(make_context(g_payload, RAPHAEL_BOOT_REQUEST_PROFILE, "daily",
                       &g_context),
          "enter fixture must parse");
    memset(&g_prepared, 0xA5, sizeof g_prepared);
    jump_count = 0;
    jump_entry = 0u;
    jump_boot_args = NULL;
    status = raphael_device_stage1_enter(&header, &g_context.handoff,
                                         &g_context.request, &config,
                                         &g_prepared, recording_jump);
    check(status == RAPHAEL_BOOT_OK, "valid stage1_enter must succeed");
    check(jump_count == 1, "stage1_enter must invoke jump exactly once");
    check(jump_entry == TEST_KERNEL_ENTRY,
          "stage1_enter must jump to the header kernel entry");
    check(jump_boot_args == &g_prepared.xnu_prepared.boot_args,
          "stage1_enter must pass prepared boot_args pointer to XNU jump");
    check(jump_boot_args != NULL &&
              strcmp(jump_boot_args->CommandLine, TEST_DAILY_BOOTARGS) == 0,
          "stage1_enter jump boot_args must carry the selected bootargs");
    check(strcmp(g_prepared.bootargs_buffer, TEST_DAILY_BOOTARGS) == 0,
          "stage1_enter must copy full prepared state before jumping");

    /* Unknown one-shot profile must fail before jump and keep storage. */
    check(make_context(g_payload, RAPHAEL_BOOT_REQUEST_PROFILE, "ghost",
                       &g_context),
          "ghost profile payload must parse at stage0");
    memset(&g_prepared, 0xA5, sizeof g_prepared);
    jump_count = 0;
    status = raphael_device_stage1_enter(&header, &g_context.handoff,
                                         &g_context.request, &config,
                                         &g_prepared, recording_jump);
    check(status == RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE,
          "unknown one-shot profile must return UNKNOWN_PROFILE");
    check(jump_count == 0,
          "failed stage1_enter must never invoke the XNU jump");
    check(pattern_intact(&g_prepared, sizeof g_prepared, 0xA5),
          "failed stage1_enter must leave prepared storage untouched");

    /* Misaligned kernel entry reaches darwin validation and fails closed. */
    make_header(&header);
    header.kernel_entry = TEST_KERNEL_ENTRY + 2u;
    check(make_context(g_payload, RAPHAEL_BOOT_REQUEST_PROFILE, "daily",
                       &g_context),
          "misaligned-entry fixture must parse at stage0");
    memset(&g_prepared, 0xA5, sizeof g_prepared);
    jump_count = 0;
    status = raphael_device_stage1_enter(&header, &g_context.handoff,
                                         &g_context.request, &config,
                                         &g_prepared, recording_jump);
    check(status == RAPHAEL_BOOT_ERR_BAD_ALIGNMENT,
          "misaligned kernel entry must fail with BAD_ALIGNMENT");
    check(jump_count == 0 &&
              pattern_intact(&g_prepared, sizeof g_prepared, 0xA5),
          "darwin entry failure must not jump or mutate storage");

    make_header(&header);
    check(raphael_device_stage1_enter(NULL, &g_context.handoff,
                                      &g_context.request, &config,
                                      &g_prepared, recording_jump) ==
              RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
          "NULL header must return INVALID_ARGUMENT");
    check(raphael_device_stage1_enter(&header, &g_context.handoff,
                                      &g_context.request, &config,
                                      &g_prepared, NULL) ==
              RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
          "NULL jump must return INVALID_ARGUMENT");
    {
        uint8_t unaligned_storage[sizeof g_prepared + 1u];
        check(raphael_device_stage1_enter(
                  &header, &g_context.handoff, &g_context.request, &config,
                  (raphael_device_stage1_state_t *)(void *)(unaligned_storage +
                                                             1u),
                  recording_jump) == RAPHAEL_BOOT_ERR_BAD_ALIGNMENT,
              "misaligned prepared storage must return BAD_ALIGNMENT");
    }
}

static void test_stage1_prepare_failures(void)
{
    raphael_device_image_header_t header;
    raphael_boot_config_t config = make_boot_config();
    raphael_boot_handoff_t bad_handoff;
    raphael_boot_request_t bad_request;
    raphael_boot_memory_region_t overlap_regions[5];

    make_header(&header);
    check(make_context(g_payload, RAPHAEL_BOOT_REQUEST_PROFILE, "daily",
                       &g_context),
          "failure fixture must parse at stage0");

    memset(&g_state, 0xA5, sizeof g_state);
    check(raphael_device_stage1_prepare(NULL, &g_context.handoff,
                                        &g_context.request, &config,
                                        &g_state) ==
              RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
          "NULL header must return INVALID_ARGUMENT");
    check(raphael_device_stage1_prepare(&header, &g_context.handoff,
                                        &g_context.request, NULL,
                                        &g_state) ==
              RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
          "NULL boot config must return INVALID_ARGUMENT");
    check(raphael_device_stage1_prepare(&header, &g_context.handoff,
                                        &g_context.request, &config,
                                        NULL) ==
              RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
          "NULL out_state must return INVALID_ARGUMENT");
    {
        uint8_t unaligned_state[sizeof g_state + 1u];
        check(raphael_device_stage1_prepare(
                  &header, &g_context.handoff, &g_context.request, &config,
                  (raphael_device_stage1_state_t *)(void *)(unaligned_state +
                                                             1u)) ==
                  RAPHAEL_BOOT_ERR_BAD_ALIGNMENT,
              "misaligned out_state must return BAD_ALIGNMENT");
    }
    check(pattern_intact(&g_state, sizeof g_state, 0xA5),
          "argument failures must leave out_state untouched");

    bad_handoff = g_context.handoff;
    bad_handoff.version = RAPHAEL_BOOT_CONTRACT_VERSION + 1u;
    memset(&g_state, 0xA5, sizeof g_state);
    check(raphael_device_stage1_prepare(&header, &bad_handoff,
                                        &g_context.request, &config,
                                        &g_state) ==
              RAPHAEL_BOOT_ERR_BAD_VERSION,
          "bad handoff version must return BAD_VERSION");
    bad_handoff = g_context.handoff;
    bad_handoff.struct_size = 8u;
    check(raphael_device_stage1_prepare(&header, &bad_handoff,
                                        &g_context.request, &config,
                                        &g_state) ==
              RAPHAEL_BOOT_ERR_BAD_VERSION,
          "bad handoff struct_size must return BAD_VERSION");
    bad_handoff = g_context.handoff;
    bad_handoff.memory_map.version = 2u;
    check(raphael_device_stage1_prepare(&header, &bad_handoff,
                                        &g_context.request, &config,
                                        &g_state) ==
              RAPHAEL_BOOT_ERR_BAD_VERSION,
          "bad memory map version must return BAD_VERSION");
    bad_request = g_context.request;
    bad_request.version = RAPHAEL_BOOT_CONTRACT_VERSION + 1u;
    check(raphael_device_stage1_prepare(&header, &g_context.handoff,
                                        &bad_request, &config,
                                        &g_state) ==
              RAPHAEL_BOOT_ERR_BAD_VERSION,
          "bad request version must return BAD_VERSION");
    bad_handoff = g_context.handoff;
    bad_handoff.memory_map.region_count = 0u;
    check(raphael_device_stage1_prepare(&header, &bad_handoff,
                                        &g_context.request, &config,
                                        &g_state) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "zero memory-map region count must fail");
    bad_handoff = g_context.handoff;
    bad_handoff.memory_map.region_count =
        RAPHAEL_BOOT_MAX_MEMORY_REGIONS + 1u;
    check(raphael_device_stage1_prepare(&header, &bad_handoff,
                                        &g_context.request, &config,
                                        &g_state) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "too many memory-map regions must fail");
    bad_handoff = g_context.handoff;
    bad_handoff.memory_map.regions = NULL;
    check(raphael_device_stage1_prepare(&header, &bad_handoff,
                                        &g_context.request, &config,
                                        &g_state) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "NULL memory-map regions must fail");
    bad_handoff = g_context.handoff;
    bad_handoff.adt.base = NULL;
    check(raphael_device_stage1_prepare(&header, &bad_handoff,
                                        &g_context.request, &config,
                                        &g_state) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "NULL ADT base must fail");
    bad_handoff = g_context.handoff;
    bad_handoff.adt.size = 0u;
    check(raphael_device_stage1_prepare(&header, &bad_handoff,
                                        &g_context.request, &config,
                                        &g_state) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "zero ADT size must fail");
    bad_request = g_context.request;
    bad_request.kind = 2u;
    check(raphael_device_stage1_prepare(&header, &g_context.handoff,
                                        &bad_request, &config,
                                        &g_state) ==
              RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
          "invalid request kind must return INVALID_ARGUMENT");
    check(pattern_intact(&g_state, sizeof g_state, 0xA5),
          "handoff validation failures must leave out_state untouched");

    /* Direct memory-map validation (alignment locally, overlap in darwin). */
    memcpy(overlap_regions, payload_regions(g_payload),
           sizeof overlap_regions);
    overlap_regions[1].base = overlap_regions[0].base + 0x1000u;
    bad_handoff = g_context.handoff;
    bad_handoff.memory_map.regions = overlap_regions;
    check(raphael_device_stage1_prepare(&header, &bad_handoff,
                                        &g_context.request, &config,
                                        &g_state) == RAPHAEL_BOOT_ERR_OVERLAP,
          "overlapping memory-map regions must return OVERLAP");
    memcpy(overlap_regions, payload_regions(g_payload),
           sizeof overlap_regions);
    overlap_regions[0].size = 0x1001u;
    bad_handoff = g_context.handoff;
    bad_handoff.memory_map.regions = overlap_regions;
    check(raphael_device_stage1_prepare(&header, &bad_handoff,
                                        &g_context.request, &config,
                                        &g_state) ==
              RAPHAEL_BOOT_ERR_BAD_ALIGNMENT,
          "misaligned memory-map region must return BAD_ALIGNMENT");
    check(pattern_intact(&g_state, sizeof g_state, 0xA5),
          "memory-map failures must leave out_state untouched");

    /* Layout/mapping cross-check failures (T-M1-27). */
    memcpy(overlap_regions, payload_regions(g_payload),
           sizeof overlap_regions);
    overlap_regions[3].kind = RAPHAEL_BOOT_MEMORY_USABLE;
    bad_handoff = g_context.handoff;
    bad_handoff.memory_map.regions = overlap_regions;
    check(raphael_device_stage1_prepare(&header, &bad_handoff,
                                        &g_context.request, &config,
                                        &g_state) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "memory map without RESERVED boot_args region must be rejected");
    check(pattern_intact(&g_state, sizeof g_state, 0xA5),
          "missing RESERVED region must leave out_state untouched");
    memcpy(overlap_regions, payload_regions(g_payload),
           sizeof overlap_regions);
    overlap_regions[1].kind = RAPHAEL_BOOT_MEMORY_RESERVED;
    bad_handoff = g_context.handoff;
    bad_handoff.memory_map.regions = overlap_regions;
    check(raphael_device_stage1_prepare(&header, &bad_handoff,
                                        &g_context.request, &config,
                                        &g_state) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "memory map without KERNEL region must be rejected");
    check(pattern_intact(&g_state, sizeof g_state, 0xA5),
          "missing KERNEL region must leave out_state untouched");

    /* ADT below kernel_end must fail even when darwin window checks pass. */
    memcpy(overlap_regions, payload_regions(g_payload),
           sizeof overlap_regions);
    overlap_regions[0].size = 0x2000u;
    overlap_regions[2].base = 0x80082000u;
    overlap_regions[2].size = 0x1000u;
    bad_handoff = g_context.handoff;
    bad_handoff.memory_map.regions = overlap_regions;
    bad_handoff.adt.base = (const void *)(uintptr_t)0x80082000u;
    bad_handoff.adt.size = TEST_ADT_SIZE;
    check(raphael_device_stage1_prepare(&header, &bad_handoff,
                                        &g_context.request, &config,
                                        &g_state) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "ADT below kernel_end must be rejected by layout mapping checks");
    check(pattern_intact(&g_state, sizeof g_state, 0xA5),
          "ADT-below-kernel failure must leave out_state untouched");

    /* Fixed-profile DarwinLoader failures propagate with untouched output. */
    {
        raphael_boot_config_t bad_config = config;
        raphael_boot_profile_t bad_profiles[3];

        check(make_context(g_payload, RAPHAEL_BOOT_REQUEST_NONE, NULL,
                           &g_context),
              "NONE fixture must parse");
        memset(&g_state, 0xA5, sizeof g_state);
        check(raphael_device_stage1_prepare(&header, &g_context.handoff,
                                            &g_context.request, &config,
                                            &g_state) ==
                  RAPHAEL_BOOT_ERR_EMPTY_CONFIG,
              "NONE request must return EMPTY_CONFIG");
        check(pattern_intact(&g_state, sizeof g_state, 0xA5),
              "NONE request failure must leave out_state untouched");
        check(make_context(g_payload, RAPHAEL_BOOT_REQUEST_PROFILE, "daily",
                           &g_context),
              "daily fixture must parse again");

        bad_config.version = RAPHAEL_BOOT_CONTRACT_VERSION + 1u;
        check(raphael_device_stage1_prepare(&header, &g_context.handoff,
                                            &g_context.request, &bad_config,
                                            &g_state) ==
                  RAPHAEL_BOOT_ERR_BAD_VERSION,
              "bad boot_config version must return BAD_VERSION");
        memcpy(bad_profiles, g_profiles, sizeof bad_profiles);
        set_text(bad_profiles[0].name, RAPHAEL_BOOT_PROFILE_NAME_MAX,
                 "other");
        bad_config = config;
        bad_config.profiles = bad_profiles;
        check(raphael_device_stage1_prepare(&header, &g_context.handoff,
                                            &g_context.request, &bad_config,
                                            &g_state) ==
                  RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE,
              "unmatched boot_config profile must return UNKNOWN_PROFILE");
    }
    bad_handoff = g_context.handoff;
    bad_handoff.adt.base = (const void *)(uintptr_t)(TEST_ADT_BASE + 1u);
    check(raphael_device_stage1_prepare(&header, &bad_handoff,
                                        &g_context.request, &config,
                                        &g_state) == RAPHAEL_BOOT_ERR_BAD_ALIGNMENT,
          "misaligned ADT base must return BAD_ALIGNMENT");
    bad_handoff = g_context.handoff;
    bad_handoff.adt.size = TEST_ADT_SIZE + 1u;
    check(raphael_device_stage1_prepare(&header, &bad_handoff,
                                        &g_context.request, &config,
                                        &g_state) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "ADT larger than its memory-map region must fail");
    make_header(&header);
    header.kernel_entry = TEST_PHYS_BASE - 4u;
    check(raphael_device_stage1_prepare(&header, &g_context.handoff,
                                        &g_context.request, &config,
                                        &g_state) != RAPHAEL_BOOT_OK,
          "kernel entry below physical window must fail");
    make_header(&header);
    header.kernel_entry = TEST_KERNEL_ENTRY + 2u;
    check(raphael_device_stage1_prepare(&header, &g_context.handoff,
                                        &g_context.request, &config,
                                        &g_state) == RAPHAEL_BOOT_ERR_BAD_ALIGNMENT,
          "misaligned kernel entry must return BAD_ALIGNMENT");
    check(pattern_intact(&g_state, sizeof g_state, 0xA5),
          "darwin failures must leave out_state untouched");
}

static void test_stage1_observed_callback(void)
{
    raphael_device_image_header_t header;
    raphael_boot_config_t config = make_boot_config();
    raphael_boot_result_t status;

    make_header(&header);
    check(make_context(g_payload, RAPHAEL_BOOT_REQUEST_PROFILE, "daily",
                       &g_context),
          "observed fixture must parse");
    memset(&g_prepared, 0xA5, sizeof g_prepared);
    jump_count = 0;
    prepared_count = 0;
    prepared_before_jump = 0;
    status = raphael_device_stage1_enter_observed(
        &header, &g_context.handoff, &g_context.request, &config,
        &g_prepared, recording_jump, recording_prepared, NULL);
    check(status == RAPHAEL_BOOT_OK,
          "observed stage1_enter must succeed");
    check(prepared_count == 1 && prepared_before_jump == 1 &&
              jump_count == 1,
          "prepared callback must run once after prepare and before jump");
    check(strcmp(g_prepared.xnu_prepared.boot_args.CommandLine,
                 TEST_DAILY_BOOTARGS) == 0,
          "prepared storage must be copied before prepared callback");

    /* Failure must not invoke prepared callback or jump. */
    check(make_context(g_payload, RAPHAEL_BOOT_REQUEST_PROFILE, "ghost",
                       &g_context),
          "observed ghost payload must parse");
    memset(&g_prepared, 0xA5, sizeof g_prepared);
    jump_count = 0;
    prepared_count = 0;
    prepared_before_jump = 0;
    status = raphael_device_stage1_enter_observed(
        &header, &g_context.handoff, &g_context.request, &config,
        &g_prepared, recording_jump, recording_prepared, NULL);
    check(status == RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE,
          "observed failure must return UNKNOWN_PROFILE");
    check(prepared_count == 0 && jump_count == 0 &&
              pattern_intact(&g_prepared, sizeof g_prepared, 0xA5),
          "failed observed enter must not callback/jump/mutate storage");
}

static void test_stage1_failed_step_reporting(void)
{
    raphael_device_image_header_t header;
    raphael_boot_config_t config = make_boot_config();
    raphael_boot_handoff_t bad_handoff;
    raphael_boot_memory_region_t regions[5];
    enum raphael_device_stage1_step failed =
        (enum raphael_device_stage1_step)99;
    raphael_boot_result_t status;

    make_header(&header);
    check(make_context(g_payload, RAPHAEL_BOOT_REQUEST_PROFILE, "daily",
                       &g_context),
          "failed-step fixture must parse");
    memset(&g_state, 0xA5, sizeof g_state);
    failed = (enum raphael_device_stage1_step)99;
    status = raphael_device_stage1_prepare_observed(
        &header, &g_context.handoff, &g_context.request, &config,
        &g_state, &failed);
    check(status == RAPHAEL_BOOT_OK,
          "observed valid stage1 preparation must succeed");
    check(failed == (enum raphael_device_stage1_step)99,
          "successful prepare must leave failed-step output untouched");

    /* Header validation failure -> VALIDATE. */
    make_header(&header);
    header.kernel_text_vmaddr ^= 0x1000u;
    failed = RAPHAEL_DEVICE_STAGE1_STEP_COUNT;
    status = raphael_device_stage1_prepare_observed(
        &header, &g_context.handoff, &g_context.request, &config,
        &g_state, &failed);
    check(status != RAPHAEL_BOOT_OK &&
              failed == RAPHAEL_DEVICE_STAGE1_STEP_VALIDATE,
          "header validation failure must report VALIDATE step");

    /* Handoff validation failure -> VALIDATE. */
    make_header(&header);
    bad_handoff = g_context.handoff;
    bad_handoff.version = RAPHAEL_BOOT_CONTRACT_VERSION + 1u;
    failed = RAPHAEL_DEVICE_STAGE1_STEP_COUNT;
    status = raphael_device_stage1_prepare_observed(
        &header, &bad_handoff, &g_context.request, &config,
        &g_state, &failed);
    check(status == RAPHAEL_BOOT_ERR_BAD_VERSION &&
              failed == RAPHAEL_DEVICE_STAGE1_STEP_VALIDATE,
          "handoff validation failure must report VALIDATE step");

    /* Direct memory-map alignment failure -> DARWIN. */
    memcpy(regions, payload_regions(g_payload), sizeof regions);
    regions[0].size = 0x1001u;
    bad_handoff = g_context.handoff;
    bad_handoff.memory_map.regions = regions;
    failed = RAPHAEL_DEVICE_STAGE1_STEP_COUNT;
    status = raphael_device_stage1_prepare_observed(
        &header, &bad_handoff, &g_context.request, &config,
        &g_state, &failed);
    check(status == RAPHAEL_BOOT_ERR_BAD_ALIGNMENT &&
              failed == RAPHAEL_DEVICE_STAGE1_STEP_DARWIN,
          "memory-map alignment failure must report DARWIN step");

    /* Overlapping memory-map failure (darwin validator) -> DARWIN. */
    memcpy(regions, payload_regions(g_payload), sizeof regions);
    regions[1].base = regions[0].base + 0x1000u;
    bad_handoff = g_context.handoff;
    bad_handoff.memory_map.regions = regions;
    failed = RAPHAEL_DEVICE_STAGE1_STEP_COUNT;
    status = raphael_device_stage1_prepare_observed(
        &header, &bad_handoff, &g_context.request, &config,
        &g_state, &failed);
    check(status == RAPHAEL_BOOT_ERR_OVERLAP &&
              failed == RAPHAEL_DEVICE_STAGE1_STEP_DARWIN,
          "memory-map overlap failure must report DARWIN step");

    /* Missing-profile failure -> DARWIN. */
    {
        check(make_context(g_payload, RAPHAEL_BOOT_REQUEST_NONE, NULL,
                           &g_context),
              "failed-step NONE fixture must parse");
        failed = RAPHAEL_DEVICE_STAGE1_STEP_COUNT;
        status = raphael_device_stage1_prepare_observed(
            &header, &g_context.handoff, &g_context.request, &config,
            &g_state, &failed);
        check(status == RAPHAEL_BOOT_ERR_EMPTY_CONFIG &&
                  failed == RAPHAEL_DEVICE_STAGE1_STEP_DARWIN,
              "NONE fixed-profile request must report DARWIN step");
        check(make_context(g_payload, RAPHAEL_BOOT_REQUEST_PROFILE, "daily",
                           &g_context),
              "failed-step daily fixture must parse again");
    }

    /* Darwin boot_args prepare failure -> DARWIN. */
    make_header(&header);
    header.kernel_entry = TEST_KERNEL_ENTRY + 2u;
    failed = RAPHAEL_DEVICE_STAGE1_STEP_COUNT;
    status = raphael_device_stage1_prepare_observed(
        &header, &g_context.handoff, &g_context.request, &config,
        &g_state, &failed);
    check(status == RAPHAEL_BOOT_ERR_BAD_ALIGNMENT &&
              failed == RAPHAEL_DEVICE_STAGE1_STEP_DARWIN,
          "darwin entry failure must report DARWIN step");

    /* Layout/mapping cross-check failure -> MAPPING. */
    make_header(&header);
    memcpy(regions, payload_regions(g_payload), sizeof regions);
    regions[3].kind = RAPHAEL_BOOT_MEMORY_USABLE;
    bad_handoff = g_context.handoff;
    bad_handoff.memory_map.regions = regions;
    failed = RAPHAEL_DEVICE_STAGE1_STEP_COUNT;
    status = raphael_device_stage1_prepare_observed(
        &header, &bad_handoff, &g_context.request, &config,
        &g_state, &failed);
    check(status == RAPHAEL_BOOT_ERR_INVALID_CONFIG &&
              failed == RAPHAEL_DEVICE_STAGE1_STEP_MAPPING,
          "missing RESERVED region must report MAPPING step");

    /* Observed-steps enter: unknown profile reports DARWIN; no callback/jump. */
    check(make_context(g_payload, RAPHAEL_BOOT_REQUEST_PROFILE, "ghost",
                       &g_context),
          "observed-steps ghost payload must parse");
    memset(&g_prepared, 0xA5, sizeof g_prepared);
    jump_count = 0;
    prepared_count = 0;
    failed = RAPHAEL_DEVICE_STAGE1_STEP_COUNT;
    status = raphael_device_stage1_enter_observed_steps(
        &header, &g_context.handoff, &g_context.request, &config,
        &g_prepared, recording_jump, recording_prepared, NULL, &failed);
    check(status == RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE &&
              failed == RAPHAEL_DEVICE_STAGE1_STEP_DARWIN,
          "unknown profile must report DARWIN step through enter_observed_steps");
    check(jump_count == 0 && prepared_count == 0 &&
              pattern_intact(&g_prepared, sizeof g_prepared, 0xA5),
          "failed observed-steps enter must not callback/jump/mutate storage");

    /* Observed-steps success leaves failed-step sentinel untouched. */
    check(make_context(g_payload, RAPHAEL_BOOT_REQUEST_PROFILE, "daily",
                       &g_context),
          "observed-steps daily payload must parse");
    memset(&g_prepared, 0xA5, sizeof g_prepared);
    jump_count = 0;
    prepared_count = 0;
    prepared_before_jump = 0;
    failed = (enum raphael_device_stage1_step)99;
    status = raphael_device_stage1_enter_observed_steps(
        &header, &g_context.handoff, &g_context.request, &config,
        &g_prepared, recording_jump, recording_prepared, NULL, &failed);
    check(status == RAPHAEL_BOOT_OK && failed ==
              (enum raphael_device_stage1_step)99,
          "successful observed-steps enter must leave failed-step untouched");
    check(jump_count == 1 && prepared_count == 1 &&
              prepared_before_jump == 1,
          "observed-steps success must callback once before jump");
}

static void test_xnu_top_of_kernel_data_16k_alignment(void)
{
    raphael_device_image_header_t header;

    /* Baseline and a 16 KiB-aligned neighbour remain valid (range checks pass). */
    make_header(&header);
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_OK,
          "16 KiB aligned top_of_kernel_data baseline must be accepted");
    header.xnu_top_of_kernel_data = TEST_TOP_OF_KERNEL_DATA + 0x4000u;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_OK,
          "16 KiB aligned top_of_kernel_data +0x4000 must be accepted");

    /* 4 KiB-only aligned top values break XNU arm_vm_init page tables. */
    make_header(&header);
    header.xnu_top_of_kernel_data = TEST_TOP_OF_KERNEL_DATA + 0x1000u;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "top_of_kernel_data must be 16 KiB aligned: 4 KiB-only +0x1000 rejected");
    make_header(&header);
    header.xnu_top_of_kernel_data = TEST_TOP_OF_KERNEL_DATA + 0x2000u;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "top_of_kernel_data must be 16 KiB aligned: 8 KiB-only +0x2000 rejected");
    make_header(&header);
    header.xnu_top_of_kernel_data = TEST_TOP_OF_KERNEL_DATA + 0x6000u;
    check(raphael_device_validate_header(&header, TEST_IMAGE_BASE) ==
              RAPHAEL_BOOT_ERR_INVALID_CONFIG,
          "top_of_kernel_data must be 16 KiB aligned: 4 KiB-only +0x6000 rejected");
}

int main(void)
{
    test_header_validation();
    test_xnu_top_of_kernel_data_16k_alignment();
    test_stage1_prepare_success();
    test_stage1_enter_jump_and_failures();
    test_stage1_observed_callback();
    test_stage1_failed_step_reporting();
    test_stage1_prepare_failures();
    if (failures != 0) {
        fprintf(stderr, "device_host: %d failure(s)\n", failures);
        return 1;
    }
    printf("device_host: all checks passed\n");
    return 0;
}
