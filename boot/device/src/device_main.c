/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Device boot-chain entry glue (T-M1-23).
 *
 * Called by arch/aarch64/entry.S after ABL enters the arm64 Image header.
 * Uses the embedded stage0 payload and generated profile truth headers;
 * validation lives in device_plan.c and shared boot stages.
 */
#include "raphael_device_image.h"
#include "stage0.h"
#include "stage0_arch.h"
#include "darwin_arch.h"

#include "menu_config.h"
#include "darwin_config.h"

static const raphael_boot_menu_config_t device_menu_config =
    RAPHAEL_BOOT_MENU_GENERATED_CONFIG_INITIALIZER;
static const raphael_boot_config_t device_boot_config =
    RAPHAEL_BOOT_DARWIN_GENERATED_CONFIG_INITIALIZER;

static _Alignas(RAPHAEL_BOOT_HANDOFF_ALIGN)
    raphael_stage0_context_t device_stage0_context;
static const raphael_device_image_header_t *device_header;
static int64_t device_stage1_status = RAPHAEL_BOOT_ERR_INVALID_CONFIG;

/*
 * Stage1 entry reached by the stage0 next_entry ABI:
 *   x0 = const raphael_boot_handoff_t *
 *   x1 = const raphael_boot_request_t *
 * On failure returns to raphael_device_main (which returns to the entry
 * halt loop); on success raphael_darwin_arch_jump_xnu never returns.
 */
void raphael_device_stage1(const raphael_boot_handoff_t *handoff,
                           const raphael_boot_request_t *request)
{
    raphael_device_stage1_state_t *storage = NULL;
    raphael_boot_result_t status;

    status = raphael_device_handoff_storage(device_header, &storage);
    if (status != RAPHAEL_BOOT_OK) {
        device_stage1_status = (int64_t)status;
        return;
    }
    status = raphael_device_stage1_enter(
        device_header, handoff, request, &device_menu_config,
        &device_boot_config, storage, raphael_darwin_arch_jump_xnu);
    if (status != RAPHAEL_BOOT_OK) {
        device_stage1_status = (int64_t)status;
    }
}

int64_t raphael_device_main(uint64_t dtb_phys, uint64_t runtime_base)
{
    const raphael_device_image_header_t *header;
    const void *payload;
    raphael_boot_result_t status;

    (void)dtb_phys;
    if (runtime_base >
        0xffffffffffffffffull - RAPHAEL_DEVICE_IMAGE_HEADER_OFFSET) {
        return (int64_t)RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    header = (const raphael_device_image_header_t *)(uintptr_t)(
        runtime_base + RAPHAEL_DEVICE_IMAGE_HEADER_OFFSET);
    status = raphael_device_validate_header(header, runtime_base);
    if (status != RAPHAEL_BOOT_OK) {
        return (int64_t)status;
    }
    if (runtime_base > 0xffffffffffffffffull - header->payload_offset) {
        return (int64_t)RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    payload = (const void *)(uintptr_t)(
        runtime_base + header->payload_offset);
    status = raphael_stage0_prepare(payload, header->payload_size,
                                    &device_stage0_context);
    if (status != RAPHAEL_BOOT_OK) {
        return (int64_t)status;
    }
    if (device_stage0_context.next_entry !=
        (uint64_t)(uintptr_t)&raphael_device_stage1) {
        return (int64_t)RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    device_header = header;
    device_stage1_status = (int64_t)RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    raphael_stage0_arch_jump(device_stage0_context.next_entry,
                             &device_stage0_context.handoff,
                             &device_stage0_context.request);
    return device_stage1_status;
}
