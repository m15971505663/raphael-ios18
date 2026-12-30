/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Real-device boot image ABI and stage1 runtime contract (T-M1-23/T-M1-27).
 *
 * The Android boot v0 kernel section contains a deterministic gzip stream
 * whose payload is an arm64 Linux Image (64-byte header, pinned Linux arm64
 * boot protocol Documentation/arch/arm64/booting.rst:75-86,135-140) followed
 * by the linked boot-chain executable and its embedded stage0 payload,
 * flattened XNU kernel (T-M1-27), ADT and post-kernel stage1/boot_args
 * storage.  The image header (raphael_device_image_header_t) lives at file
 * offset 64 (0x40), immediately after the arm64 Image header.
 *
 * XNU arm64 bootstrap mapping (pinned xnu-11215.81.4):
 *   - start.s:560-583 computes x18 = kernel header PA - physBase and adjusts
 *     virtBase/physBase so the KVA mapping starts at the kernel Mach-O
 *     header (virtBase + x18 must equal the kernel __TEXT vmaddr);
 *   - start.s:585-619 maps physical memory from the kernel header upward;
 *   - start.s:795-797 converts the boot_args physical address to KVA with
 *     (pa - physBase + virtBase);
 *   - arm_init.c:375,389 copies/deferences boot_args and PE_init_platform
 *     (pe_init.c:419-424,438-444) dereferences deviceTreeP before
 *     arm_vm_init (arm_init.c:580) maps the full kernel pmap.
 * Therefore ADT and boot_args/handoff storage must be placed at physical
 * addresses >= kernel_end (after the flattened kernel) and below
 * topOfKernelData, with deviceTreeP = virtBase + (adt_base - physBase) and
 * boot_args physical = virtBase + (boot_args_base - physBase).
 *
 * ABL entry contract (Linux arm64 boot protocol booting.rst:160-176):
 *   - ABL enters through the arm64 Image header at image start (code0
 *     branch -> raphael_device_entry);
 *   - x0 = physical address of the bootloader FDT, x1 = x2 = x3 = 0;
 *   - MMU off, DAIF masked, non-secure EL2/EL1.
 * The self-developed chain does not consume the ABL FDT: its Apple ADT and
 * stage0 payload are embedded in the image, and the device entry locates the
 * payload from the runtime image base instead of trusting ABL argument
 * registers.
 *
 * Memory-map handoff: stage0 validates the embedded payload (real DRAM map,
 * ADT/next_entry/one-shot PROFILE request) and jumps to raphael_device_stage1
 * with x0 = handoff, x1 = request.  Stage1 initializes the minimal UEFI
 * runtime memory map from the handoff, runs boot/menu selection, maps the
 * handoff into XNU arm64 boot_args via boot/darwin and transfers control
 * through the XNU entry ABI (x0 = boot_args).
 *
 * This header mirrors only the POD ABI/layout; no board addresses, timing
 * constants or hardware access live here.  Image load base and XNU window
 * parameters are supplied by boot/integrate.py as explicit build parameters
 * until T-M1-16 device evidence lands.
 */
#ifndef RAPHAEL_DEVICE_IMAGE_H
#define RAPHAEL_DEVICE_IMAGE_H

#include <stdint.h>

#include "boot_menu.h"
#include "raphael_boot_contract.h"
#include "uefi_runtime.h"
#include "xnu_boot_args.h"

#ifdef __cplusplus
extern "C" {
#endif

/* "RDEV" stored little-endian (bytes 0x52 0x44 0x45 0x56). */
#define RAPHAEL_DEVICE_IMAGE_MAGIC 0x56454452u
#define RAPHAEL_DEVICE_IMAGE_VERSION 2u
#define RAPHAEL_DEVICE_ARM64_HEADER_SIZE 64u
#define RAPHAEL_DEVICE_IMAGE_HEADER_OFFSET RAPHAEL_DEVICE_ARM64_HEADER_SIZE
#define RAPHAEL_DEVICE_ARM64_IMAGE_MAGIC 0x644d5241u /* "ARM\x64" LE */
/*
 * Page-aligned post-kernel stage1/boot_args storage reservation (two 4 KiB
 * pages; holds the 6544-byte stage1 state with boot_args at offset 0).
 * Python mirror: DEVICE_HANDOFF_REGION_SIZE in boot/device/layout.py.
 */
#define RAPHAEL_DEVICE_HANDOFF_REGION_SIZE 8192u

/*
 * Fixed device boot image header (136 bytes, 8-byte aligned).  Offsets and
 * sizes are absolute/relative as named; Python mirror: boot/device/layout.py.
 */
typedef struct raphael_device_image_header {
    uint32_t magic;
    uint16_t version;
    uint16_t header_size;
    uint64_t image_load_base;
    uint64_t image_size;
    uint64_t payload_offset;
    uint64_t payload_size;
    uint64_t kernel_entry;
    uint64_t xnu_virt_base;
    uint64_t xnu_phys_base;
    uint64_t xnu_mem_size;
    uint64_t xnu_mem_size_actual;
    uint64_t xnu_top_of_kernel_data;
    uint64_t xnu_boot_flags;
    uint64_t kernel_base;
    uint64_t kernel_region_size;
    uint64_t kernel_text_vmaddr;
    uint64_t xnu_handoff_offset;
    uint64_t xnu_handoff_size;
} raphael_device_image_header_t;

RAPHAEL_BOOT_STATIC_ASSERT(sizeof(raphael_device_image_header_t) == 136u &&
                               RAPHAEL_BOOT_ALIGNOF(raphael_device_image_header_t) == 8u,
                           "device image header ABI layout changed");
RAPHAEL_BOOT_STATIC_ASSERT(
    offsetof(raphael_device_image_header_t, magic) == 0u &&
        offsetof(raphael_device_image_header_t, version) == 4u &&
        offsetof(raphael_device_image_header_t, header_size) == 6u &&
        offsetof(raphael_device_image_header_t, image_load_base) == 8u &&
        offsetof(raphael_device_image_header_t, image_size) == 16u &&
        offsetof(raphael_device_image_header_t, payload_offset) == 24u &&
        offsetof(raphael_device_image_header_t, payload_size) == 32u &&
        offsetof(raphael_device_image_header_t, kernel_entry) == 40u &&
        offsetof(raphael_device_image_header_t, xnu_virt_base) == 48u &&
        offsetof(raphael_device_image_header_t, xnu_phys_base) == 56u &&
        offsetof(raphael_device_image_header_t, xnu_mem_size) == 64u &&
        offsetof(raphael_device_image_header_t, xnu_mem_size_actual) == 72u &&
        offsetof(raphael_device_image_header_t, xnu_top_of_kernel_data) == 80u &&
        offsetof(raphael_device_image_header_t, xnu_boot_flags) == 88u &&
        offsetof(raphael_device_image_header_t, kernel_base) == 96u &&
        offsetof(raphael_device_image_header_t, kernel_region_size) == 104u &&
        offsetof(raphael_device_image_header_t, kernel_text_vmaddr) == 112u &&
        offsetof(raphael_device_image_header_t, xnu_handoff_offset) == 120u &&
        offsetof(raphael_device_image_header_t, xnu_handoff_size) == 128u,
    "device image header field offsets changed");

/*
 * Stage1 observable state kept live across the XNU jump.  The accepted
 * handoff/request pointers from stage0 stay caller-owned; stage1 copies
 * validated results here only on success.  xnu_prepared is placed first so
 * raphael_xnu_boot_args_t starts at offset 0 of the post-kernel handoff
 * storage: the pointer passed to XNU is exactly the storage physical base.
 */
typedef struct raphael_device_stage1_state {
    raphael_darwin_xnu_prepared_t xnu_prepared;
    char bootargs_buffer[RAPHAEL_XNU_BOOT_LINE_LENGTH];
    uefi_runtime_t runtime;
    raphael_boot_menu_selection_t selection;
} raphael_device_stage1_state_t;

RAPHAEL_BOOT_STATIC_ASSERT(
    offsetof(raphael_device_stage1_state_t, xnu_prepared) == 0u &&
        offsetof(raphael_device_stage1_state_t, bootargs_buffer) == 1168u &&
        sizeof(raphael_device_stage1_state_t) <=
            RAPHAEL_DEVICE_HANDOFF_REGION_SIZE &&
        RAPHAEL_BOOT_ALIGNOF(raphael_device_stage1_state_t) == 8u,
    "stage1 state must fit post-kernel handoff storage with boot_args at offset 0");

/*
 * Fine-grained boot-chain fault stages (T-M1-33).  device_current_stage is
 * updated before each boot-chain operation and encoded into the on-screen
 * fault page, so an exception between two stage-color checkpoints (e.g.
 * between BOOT_ENTRY and BOOT_HEADER_OK) reports the exact active operation.
 * Values are mirrored by tools/decode-stage-fault.py and tests.
 */
enum raphael_device_fault_stage {
    RAPHAEL_DEVICE_FAULT_STAGE_UNKNOWN = 0,
    RAPHAEL_DEVICE_FAULT_STAGE_BOOT_ENTRY = 1,
    RAPHAEL_DEVICE_FAULT_STAGE_HEADER_VALIDATE = 2,
    RAPHAEL_DEVICE_FAULT_STAGE_HEADER_OK = 3,
    RAPHAEL_DEVICE_FAULT_STAGE_PAYLOAD_PREPARE = 4,
    RAPHAEL_DEVICE_FAULT_STAGE_PAYLOAD_OK = 5,
    RAPHAEL_DEVICE_FAULT_STAGE_STAGE1_HANDOFF = 6,
    RAPHAEL_DEVICE_FAULT_STAGE_STAGE1_PREPARE = 7,
    RAPHAEL_DEVICE_FAULT_STAGE_STAGE1_PREPARED = 8,
    RAPHAEL_DEVICE_FAULT_STAGE_COUNT = 9
};

/*
 * Validate the device image header fields and that runtime_base (the actual
 * address where the image is executing) equals header->image_load_base.
 * Enforces the post-kernel layout (kernel/ADT/handoff ordering, boot_args
 * and deviceTree KVA consistency with XNU start.s bootstrap mapping) so a
 * raw/old layout cannot reach the XNU jump.
 * On failure returns INVALID_ARGUMENT/INVALID_CONFIG/BAD_ALIGNMENT.
 */
raphael_boot_result_t
raphael_device_validate_header(const raphael_device_image_header_t *header,
                               uint64_t runtime_base);

/*
 * Return the post-kernel stage1/boot_args storage pointer inside the loaded
 * image (image_load_base + xnu_handoff_offset).  Validates the header layout
 * fields first; on failure leaves *out_storage untouched.  The pointer is
 * never dereferenced by host tests.
 */
raphael_boot_result_t
raphael_device_handoff_storage(const raphael_device_image_header_t *header,
                               raphael_device_stage1_state_t **out_storage);

/*
 * Stage1 preparation sub-steps (T-M1-32).  On failure the planner reports
 * which step failed through the optional out_failed_step parameter so the
 * device glue can draw the persistent failure-reason stage color (the normal
 * stage1-ready green remains until prepare succeeds).
 */
enum raphael_device_stage1_step {
    RAPHAEL_DEVICE_STAGE1_STEP_VALIDATE = 0,
    RAPHAEL_DEVICE_STAGE1_STEP_RUNTIME = 1,
    RAPHAEL_DEVICE_STAGE1_STEP_MENU = 2,
    RAPHAEL_DEVICE_STAGE1_STEP_DARWIN = 3,
    RAPHAEL_DEVICE_STAGE1_STEP_MAPPING = 4,
    RAPHAEL_DEVICE_STAGE1_STEP_COUNT = 5
};

/*
 * Stage1 preparation: validate the stage0 handoff/request, initialize the
 * UEFI runtime memory map from the handoff, run boot/menu selection,
 * validate the memory map/ADT/kernel entry through boot/darwin and fill the
 * XNU arm64 boot_args mapping.  On any failure *out_state is left untouched
 * and, when out_failed_step is non-NULL, it receives the failing step; on
 * success out_failed_step is left untouched.
 */
raphael_boot_result_t
raphael_device_stage1_prepare_observed(
    const raphael_device_image_header_t *header,
    const raphael_boot_handoff_t *handoff,
    const raphael_boot_request_t *request,
    const raphael_boot_menu_config_t *menu_config,
    const raphael_boot_config_t *boot_config,
    raphael_device_stage1_state_t *out_state,
    enum raphael_device_stage1_step *out_failed_step);

/* Wrapper that does not request the failing step (T-M1-23 API, unchanged). */
raphael_boot_result_t
raphael_device_stage1_prepare(const raphael_device_image_header_t *header,
                              const raphael_boot_handoff_t *handoff,
                              const raphael_boot_request_t *request,
                              const raphael_boot_menu_config_t *menu_config,
                              const raphael_boot_config_t *boot_config,
                              raphael_device_stage1_state_t *out_state);

/*
 * Optional notification invoked after successful stage1 preparation and the
 * copy into *prepared_storage, immediately before the XNU jump. It must not
 * fail the boot (used by the device glue to draw the T-M1-31 stage color).
 */
typedef void (*raphael_device_stage1_prepared_fn)(void *ctx);

/*
 * Prepare and invoke jump(kernel_entry, &boot_args) exactly once on success.
 * On any failure *prepared_storage is untouched, on_prepared is not invoked
 * and jump is not called.  observed_steps also returns the failing prepare
 * step when out_failed_step is non-NULL (untouched on success).
 */
raphael_boot_result_t
raphael_device_stage1_enter_observed_steps(
    const raphael_device_image_header_t *header,
    const raphael_boot_handoff_t *handoff,
    const raphael_boot_request_t *request,
    const raphael_boot_menu_config_t *menu_config,
    const raphael_boot_config_t *boot_config,
    raphael_device_stage1_state_t *prepared_storage,
    raphael_darwin_xnu_jump_fn jump,
    raphael_device_stage1_prepared_fn on_prepared, void *on_prepared_ctx,
    enum raphael_device_stage1_step *out_failed_step);

/*
 * T-M1-23 observed wrapper without failing-step output; same semantics as
 * raphael_device_stage1_enter_observed_steps() with out_failed_step=NULL.
 */
raphael_boot_result_t
raphael_device_stage1_enter_observed(
    const raphael_device_image_header_t *header,
    const raphael_boot_handoff_t *handoff,
    const raphael_boot_request_t *request,
    const raphael_boot_menu_config_t *menu_config,
    const raphael_boot_config_t *boot_config,
    raphael_device_stage1_state_t *prepared_storage,
    raphael_darwin_xnu_jump_fn jump,
    raphael_device_stage1_prepared_fn on_prepared, void *on_prepared_ctx);

/*
 * Wrapper for callers that do not observe the prepared state; same failure
 * and jump semantics as raphael_device_stage1_enter_observed().
 */
raphael_boot_result_t
raphael_device_stage1_enter(const raphael_device_image_header_t *header,
                            const raphael_boot_handoff_t *handoff,
                            const raphael_boot_request_t *request,
                            const raphael_boot_menu_config_t *menu_config,
                            const raphael_boot_config_t *boot_config,
                            raphael_device_stage1_state_t *prepared_storage,
                            raphael_darwin_xnu_jump_fn jump);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_DEVICE_IMAGE_H */
