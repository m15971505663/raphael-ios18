/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Device boot-chain entry glue (T-M1-23, T-M1-32, T-M1-33).
 *
 * Called by arch/aarch64/entry.S after ABL enters the arm64 Image header.
 * Uses the embedded stage0 payload and the generated fixed-profile boot
 * config header; validation lives in device_plan.c and boot/darwin.
 * The direct chain compiles/links no UEFI runtime and no boot/menu selector.
 */
#include "raphael_device_image.h"
#include "raphael_early_stage.h"
#include "stage0.h"
#include "stage0_arch.h"
#include "darwin_arch.h"

#include "darwin_config.h"

#ifdef RAPHAEL_RAM_GUARD_TIMEOUT_S
#include "raphael_device_ram_guard.h"
#endif

static const raphael_boot_config_t device_boot_config =
    RAPHAEL_BOOT_DARWIN_GENERATED_CONFIG_INITIALIZER;

static _Alignas(RAPHAEL_BOOT_HANDOFF_ALIGN)
    raphael_stage0_context_t device_stage0_context;
static const raphael_device_image_header_t *device_header;
static int64_t device_stage1_status = RAPHAEL_BOOT_ERR_INVALID_CONFIG;

/*
 * Runtime image base published by entry.S before VBAR installation and the
 * active fault stage updated before each boot-chain operation.  The
 * exception reporter encodes both into the T-M1-33 fault page.
 */
volatile uint64_t raphael_device_runtime_base;
volatile uint32_t device_current_stage =
    RAPHAEL_DEVICE_FAULT_STAGE_UNKNOWN;

/*
 * T-M1-31/T-M1-32/T-M1-33 early stage indication on the ABL continuous-splash
 * framebuffer (physical base/facts from raphael_early_stage_facts.h, sourced
 * in boards/raphael/board.toml [display].early_fb_*; BGRX8888 scanout order
 * is encoded by the shared early-stage writer).  The boot chain runs with the
 * MMU off, so the sourced physical base is directly addressable; the writer
 * bounds every write to the active frame and is best-effort (failure to
 * open/write the framebuffer never changes boot validation results).
 */
static void device_stage_write(enum raphael_early_stage stage)
{
    struct raphael_early_fb_view view;

    if (raphael_early_fb_open_board(
            &view,
            (volatile uint32_t *)(uintptr_t)RAPHAEL_EARLY_FB_BASE,
            (uint64_t)RAPHAEL_EARLY_FB_FRAME_BYTES) != RAPHAEL_EARLY_FB_OK) {
        return;
    }
    (void)raphael_early_stage_write(&view, stage);
}

static void device_stage_fail(void)
{
    struct raphael_early_fb_view view;

    if (raphael_early_fb_open_board(
            &view,
            (volatile uint32_t *)(uintptr_t)RAPHAEL_EARLY_FB_BASE,
            (uint64_t)RAPHAEL_EARLY_FB_FRAME_BYTES) != RAPHAEL_EARLY_FB_OK) {
        return;
    }
    (void)raphael_early_stage_fail(&view);
}

static void device_stage_fail_reason(enum raphael_early_failure_reason reason)
{
    struct raphael_early_fb_view view;

    if (raphael_early_fb_open_board(
            &view,
            (volatile uint32_t *)(uintptr_t)RAPHAEL_EARLY_FB_BASE,
            (uint64_t)RAPHAEL_EARLY_FB_FRAME_BYTES) != RAPHAEL_EARLY_FB_OK) {
        return;
    }
    (void)raphael_early_stage_fail_reason(&view, reason);
}

/*
 * Exception vector handler C body (T-M1-32/T-M1-33): called from entry.S
 * with the exact vector slot, ESR/ELR/FAR/SPSR from the EL1 or EL2 bank
 * selected by CurrentEL, and the exception level.  It paints the persistent
 * machine-readable fault page (vector/stage/EL/ESR/ELR offset/FAR/SPSR/CRC)
 * and never returns (entry.S halts in a wfe loop afterwards).  Best-effort
 * painting only; any framebuffer failure still leaves the CPU halted.
 */
void raphael_device_exception_report(uint64_t vector_slot, uint64_t esr,
                                     uint64_t elr, uint64_t far,
                                     uint64_t spsr, uint64_t el)
{
    struct raphael_early_fb_view view;
    struct raphael_early_fault_record record;
    uint64_t base = raphael_device_runtime_base;
    uint64_t elr_offset = 0xffffffffull;

    if (elr >= base && (elr - base) < 0xffffffffull) {
        elr_offset = elr - base;
    }
    record.vector_slot = (uint32_t)vector_slot;
    record.stage = (uint32_t)device_current_stage;
    record.el = (uint32_t)el;
    record.esr = (uint32_t)esr;
    record.spsr = (uint32_t)spsr;
    record.elr_offset = (uint32_t)elr_offset;
    record.far = far;
    if (raphael_early_fb_open_board(
            &view,
            (volatile uint32_t *)(uintptr_t)RAPHAEL_EARLY_FB_BASE,
            (uint64_t)RAPHAEL_EARLY_FB_FRAME_BYTES) != RAPHAEL_EARLY_FB_OK) {
        return;
    }
    (void)raphael_early_stage_fault(&view, &record);
}

static enum raphael_early_failure_reason
device_stage1_failure_reason(enum raphael_device_stage1_step step)
{
    switch (step) {
    case RAPHAEL_DEVICE_STAGE1_STEP_VALIDATE:
        return RAPHAEL_EARLY_FAILURE_STAGE1_VALIDATE;
    case RAPHAEL_DEVICE_STAGE1_STEP_DARWIN:
        return RAPHAEL_EARLY_FAILURE_STAGE1_DARWIN;
    case RAPHAEL_DEVICE_STAGE1_STEP_MAPPING:
        return RAPHAEL_EARLY_FAILURE_STAGE1_MAPPING;
    case RAPHAEL_DEVICE_STAGE1_STEP_COUNT:
        break;
    }
    return RAPHAEL_EARLY_FAILURE_STAGE1_VALIDATE;
}

static void device_stage1_prepared(void *ctx)
{
    (void)ctx;
#ifdef RAPHAEL_RAM_GUARD_TIMEOUT_S
    if (raphael_device_ram_guard_arm_pre_jump() != 0) {
        device_stage_fail();
        device_stage1_status = (int64_t)RAPHAEL_BOOT_ERR_INVALID_CONFIG;
        for (;;) {
            __asm__ volatile("wfe" ::: "memory");
        }
    }
#endif
    device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_STAGE1_PREPARED;
    device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_STAGE1_PREPARED);
}

/*
 * Stage1 entry reached by the stage0 next_entry ABI:
 *   x0 = const raphael_boot_handoff_t *
 *   x1 = const raphael_boot_request_t *
 * The green BOOT_STAGE1_READY stage is written immediately on entry so
 * "reached stage1" is persistent while handoff storage and prepare run; the
 * light-green BOOT_STAGE1_PREPARED stage replaces it only after prepare
 * succeeds, immediately before the XNU jump.  On failure the persistent
 * failure-reason color + top failure band identifies the failing stage1
 * sub-step.  On failure returns to raphael_device_main (which returns to the
 * entry halt loop); on success raphael_darwin_arch_jump_xnu never returns.
 */
void raphael_device_stage1(const raphael_boot_handoff_t *handoff,
                           const raphael_boot_request_t *request)
{
    raphael_device_stage1_state_t *storage = NULL;
    raphael_boot_result_t status;
    enum raphael_device_stage1_step failed_step =
        RAPHAEL_DEVICE_STAGE1_STEP_COUNT;

    device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_STAGE1_READY);
    device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_STAGE1_HANDOFF;
    status = raphael_device_handoff_storage(device_header, &storage);
    if (status != RAPHAEL_BOOT_OK) {
        device_stage_fail_reason(RAPHAEL_EARLY_FAILURE_STAGE1_HANDOFF);
        device_stage1_status = (int64_t)status;
        return;
    }
    device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_STAGE1_PREPARE;
    status = raphael_device_stage1_enter_observed_steps(
        device_header, handoff, request, &device_boot_config, storage,
        raphael_darwin_arch_jump_xnu, device_stage1_prepared, NULL, &failed_step);
    if (status != RAPHAEL_BOOT_OK) {
        device_stage_fail_reason(device_stage1_failure_reason(failed_step));
        device_stage1_status = (int64_t)status;
    }
}

int64_t raphael_device_main(uint64_t dtb_phys, uint64_t runtime_base)
{
    const raphael_device_image_header_t *header;
    const void *payload;
    raphael_boot_result_t status;

    (void)dtb_phys;
    device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_BOOT_ENTRY;
    device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_ENTRY);
    if (runtime_base >
        0xffffffffffffffffull - RAPHAEL_DEVICE_IMAGE_HEADER_OFFSET) {
        device_stage_fail();
        return (int64_t)RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    header = (const raphael_device_image_header_t *)(uintptr_t)(
        runtime_base + RAPHAEL_DEVICE_IMAGE_HEADER_OFFSET);
    device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_HEADER_VALIDATE;
    status = raphael_device_validate_header(header, runtime_base);
    if (status != RAPHAEL_BOOT_OK) {
        device_stage_fail();
        return (int64_t)status;
    }
    device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_HEADER_OK;
    device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_HEADER_OK);
    if (runtime_base > 0xffffffffffffffffull - header->payload_offset) {
        device_stage_fail();
        return (int64_t)RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    payload = (const void *)(uintptr_t)(
        runtime_base + header->payload_offset);
    device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_PAYLOAD_PREPARE;
    status = raphael_stage0_prepare(payload, header->payload_size,
                                    &device_stage0_context);
    if (status != RAPHAEL_BOOT_OK) {
        device_stage_fail();
        return (int64_t)status;
    }
    if (device_stage0_context.next_entry !=
        (uint64_t)(uintptr_t)&raphael_device_stage1) {
        device_stage_fail();
        return (int64_t)RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_PAYLOAD_OK;
    device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_PAYLOAD_OK);
    device_header = header;
    device_stage1_status = (int64_t)RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    raphael_stage0_arch_jump(device_stage0_context.next_entry,
                             &device_stage0_context.handoff,
                             &device_stage0_context.request);
    return device_stage1_status;
}
