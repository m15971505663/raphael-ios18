/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Pure freestanding device boot chain planning (T-M1-23, layout/mapping
 * T-M1-27).
 *
 * Validates the embedded device header/handoff, hands the stage0 memory map
 * to the minimal UEFI runtime, runs boot/menu selection, maps the handoff to
 * XNU arm64 boot_args through boot/darwin and invokes the XNU entry jump on
 * success.  No libc, allocation, MMIO, timing, retries or board constants.
 * All failures leave caller storage untouched and never invoke the jump.
 *
 * Layout invariants (pinned XNU xnu-11215.81.4):
 *   - osfmk/arm64/start.s:560-583 adjusts virtBase/physBase by
 *     (kernel Mach-O header PA - physBase); xnu_virt_base +
 *     (kernel_base - phys_base) must equal the flattened kernel __TEXT
 *     vmaddr, so the bootstrap KVA mapping starts at the kernel header;
 *   - osfmk/arm64/start.s:585-619 maps physical memory from the kernel
 *     header upward; start.s:795-797 converts boot_args PA to KVA via
 *     (pa - physBase + virtBase);
 *   - osfmk/arm/arm_init.c:375,389 and pexpert/arm/pe_init.c:419-424,438-444
 *     dereference boot_args and deviceTreeP before arm_vm_init
 *     (arm_init.c:580); arm_vm_init.c:1599 maps [end_kern, topOfKernelData)
 *     as boot data.  Therefore the ADT and the post-kernel stage1/boot_args
 *     storage must start at or after kernel_end and end at or before
 *     topOfKernelData, and the stage0 memory map must describe them.
 */
#include "raphael_device_image.h"

#define DEVICE_ALIGN_MASK \
    ((uintptr_t)(RAPHAEL_BOOT_HANDOFF_ALIGN - 1u))
/* XNU arm64 PAGE_SHIFT_CONST = 12 (osfmk/mach/arm/vm_param.h:60). */
#define DEVICE_XNU_PAGE_SIZE 0x1000ull
#define DEVICE_U64_MAX 0xffffffffffffffffull

static void device_zero(void *destination, uint64_t size)
{
    uint8_t *bytes = (uint8_t *)destination;
    uint64_t index;

    for (index = 0u; index < size; index++) {
        bytes[index] = 0u;
    }
}

static void device_copy(void *destination, const void *source,
                        uint64_t size)
{
    uint8_t *out = (uint8_t *)destination;
    const uint8_t *in = (const uint8_t *)source;
    uint64_t index;

    for (index = 0u; index < size; index++) {
        out[index] = in[index];
    }
}

static raphael_boot_result_t
device_validate_header_fields(const raphael_device_image_header_t *header)
{
    uint64_t payload_end;
    uint64_t phys_end;
    uint64_t kernel_end;
    uint64_t kernel_delta;
    uint64_t expected_text_vmaddr;
    uint64_t handoff_base;
    uint64_t handoff_end;
    uint64_t kernel_limit;

    if (header == NULL) {
        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
    }
    if (header->magic != RAPHAEL_DEVICE_IMAGE_MAGIC) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (header->version != RAPHAEL_DEVICE_IMAGE_VERSION) {
        return RAPHAEL_BOOT_ERR_BAD_VERSION;
    }
    if (header->header_size != (uint16_t)sizeof(*header)) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (header->image_load_base == 0u || header->image_size == 0u ||
        (header->image_load_base & (uint64_t)DEVICE_ALIGN_MASK) != 0u) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (header->image_load_base >
        DEVICE_U64_MAX - header->image_size) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (header->payload_offset <
            RAPHAEL_DEVICE_IMAGE_HEADER_OFFSET + sizeof(*header) ||
        (header->payload_offset & 7u) != 0u) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (header->payload_size == 0u ||
        header->payload_offset > header->image_size ||
        header->payload_size >
            header->image_size - header->payload_offset) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    payload_end = header->image_load_base + header->payload_offset +
                  header->payload_size;
    if (header->xnu_virt_base == 0u || header->xnu_phys_base == 0u ||
        header->xnu_mem_size == 0u) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (header->xnu_mem_size >
            DEVICE_U64_MAX - header->xnu_phys_base ||
        header->xnu_mem_size >
            DEVICE_U64_MAX - header->xnu_virt_base) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    phys_end = header->xnu_phys_base + header->xnu_mem_size;
    if (header->xnu_top_of_kernel_data < header->xnu_phys_base ||
        header->xnu_top_of_kernel_data > phys_end ||
        (header->xnu_top_of_kernel_data & (DEVICE_XNU_PAGE_SIZE - 1u)) != 0u) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (header->image_load_base < header->xnu_phys_base ||
        header->image_load_base + header->image_size >
            header->xnu_top_of_kernel_data) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (header->xnu_mem_size_actual != 0u &&
        header->xnu_mem_size_actual < header->xnu_mem_size) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }

    /* Flattened kernel region must follow the embedded payload. */
    if (header->kernel_base == 0u || header->kernel_region_size == 0u ||
        header->kernel_base < payload_end) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    kernel_limit = header->xnu_top_of_kernel_data;
    if (phys_end < kernel_limit) {
        kernel_limit = phys_end;
    }
    if (header->kernel_region_size >
        DEVICE_U64_MAX - header->kernel_base) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    kernel_end = header->kernel_base + header->kernel_region_size;
    if (kernel_end > kernel_limit) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (header->kernel_entry == 0u ||
        header->kernel_entry < header->kernel_base ||
        header->kernel_entry >= kernel_end ||
        header->kernel_entry >= header->xnu_top_of_kernel_data) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (header->kernel_text_vmaddr == 0u ||
        header->kernel_base < header->xnu_phys_base) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    kernel_delta = header->kernel_base - header->xnu_phys_base;
    if (kernel_delta >= header->xnu_mem_size) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    expected_text_vmaddr = header->xnu_virt_base + kernel_delta;
    if (expected_text_vmaddr < header->xnu_virt_base ||
        expected_text_vmaddr != header->kernel_text_vmaddr) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }

    /* Post-kernel stage1/boot_args storage inside the image. */
    if (header->xnu_handoff_offset == 0u ||
        header->xnu_handoff_size <
            (uint64_t)sizeof(raphael_device_stage1_state_t) ||
        (header->xnu_handoff_offset & 7u) != 0u ||
        (header->xnu_handoff_size & 7u) != 0u ||
        header->xnu_handoff_offset > header->image_size ||
        header->xnu_handoff_size >
            header->image_size - header->xnu_handoff_offset) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    handoff_base = header->image_load_base + header->xnu_handoff_offset;
    handoff_end = handoff_base + header->xnu_handoff_size;
    if (handoff_base < kernel_end ||
        handoff_end > header->xnu_top_of_kernel_data ||
        handoff_end > phys_end) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    return RAPHAEL_BOOT_OK;
}

raphael_boot_result_t
raphael_device_validate_header(const raphael_device_image_header_t *header,
                               uint64_t runtime_base)
{
    raphael_boot_result_t status;

    if (runtime_base == 0u ||
        (runtime_base & (uint64_t)(RAPHAEL_BOOT_HANDOFF_ALIGN - 1u)) != 0u) {
        return RAPHAEL_BOOT_ERR_BAD_ALIGNMENT;
    }
    status = device_validate_header_fields(header);
    if (status != RAPHAEL_BOOT_OK) {
        return status;
    }
    if (header->image_load_base != runtime_base) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    return RAPHAEL_BOOT_OK;
}

raphael_boot_result_t
raphael_device_handoff_storage(const raphael_device_image_header_t *header,
                               raphael_device_stage1_state_t **out_storage)
{
    raphael_boot_result_t status;

    if (header == NULL || out_storage == NULL) {
        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
    }
    status = device_validate_header_fields(header);
    if (status != RAPHAEL_BOOT_OK) {
        return status;
    }
    *out_storage = (raphael_device_stage1_state_t *)(uintptr_t)(
        header->image_load_base + header->xnu_handoff_offset);
    return RAPHAEL_BOOT_OK;
}

static raphael_boot_result_t
device_map_uefi_status(uefi_status_t status)
{
    if (status == UEFI_OK) {
        return RAPHAEL_BOOT_OK;
    }
    if (status == UEFI_ERR_ALIGNMENT) {
        return RAPHAEL_BOOT_ERR_BAD_ALIGNMENT;
    }
    if (status == UEFI_ERR_OVERLAP) {
        return RAPHAEL_BOOT_ERR_OVERLAP;
    }
    return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
}

static raphael_boot_result_t
device_validate_handoff(const raphael_boot_handoff_t *handoff,
                        const raphael_boot_request_t *request)
{
    if (handoff == NULL || request == NULL) {
        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
    }
    if (handoff->version != RAPHAEL_BOOT_CONTRACT_VERSION ||
        handoff->struct_size != (uint32_t)sizeof(*handoff) ||
        handoff->memory_map.version != RAPHAEL_BOOT_CONTRACT_VERSION ||
        request->version != RAPHAEL_BOOT_CONTRACT_VERSION) {
        return RAPHAEL_BOOT_ERR_BAD_VERSION;
    }
    if (handoff->memory_map.region_count == 0u ||
        handoff->memory_map.region_count >
            RAPHAEL_BOOT_MAX_MEMORY_REGIONS ||
        handoff->memory_map.regions == NULL) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (handoff->adt.base == NULL || handoff->adt.size == 0u) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (request->kind != RAPHAEL_BOOT_REQUEST_NONE &&
        request->kind != RAPHAEL_BOOT_REQUEST_PROFILE) {
        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
    }
    return RAPHAEL_BOOT_OK;
}

static raphael_boot_result_t
device_validate_mapping(const raphael_device_image_header_t *header,
                        const raphael_boot_handoff_t *handoff)
{
    uint64_t kernel_end;
    uint64_t adt_phys;
    uint64_t adt_size;
    uint64_t adt_end;
    uint64_t handoff_base;
    uint64_t handoff_end;
    uint64_t phys_end;
    uint32_t index;
    int found_kernel = 0;
    int found_adt = 0;
    int found_handoff = 0;

    kernel_end = header->kernel_base + header->kernel_region_size;
    phys_end = header->xnu_phys_base + header->xnu_mem_size;
    handoff_base = header->image_load_base + header->xnu_handoff_offset;
    handoff_end = handoff_base + header->xnu_handoff_size;
    adt_phys = (uint64_t)(uintptr_t)handoff->adt.base;
    adt_size = handoff->adt.size;
    if (adt_size > DEVICE_U64_MAX - adt_phys) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    adt_end = adt_phys + adt_size;
    if (adt_phys < kernel_end || adt_phys < header->xnu_phys_base ||
        adt_end > header->xnu_top_of_kernel_data || adt_end > phys_end ||
        adt_end > handoff_base) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (handoff_base < kernel_end || handoff_end > header->xnu_top_of_kernel_data) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }

    for (index = 0u; index < handoff->memory_map.region_count; index++) {
        const raphael_boot_memory_region_t *region =
            &handoff->memory_map.regions[index];
        uint64_t region_end = region->base + region->size;

        if (region->kind == RAPHAEL_BOOT_MEMORY_KERNEL &&
            region->base == header->kernel_base &&
            region_end == kernel_end) {
            found_kernel = 1;
        }
        if (region->kind == RAPHAEL_BOOT_MEMORY_ADT &&
            region->base <= adt_phys && adt_end <= region_end) {
            found_adt = 1;
        }
        if (region->kind == RAPHAEL_BOOT_MEMORY_RESERVED &&
            region->base <= handoff_base && handoff_end <= region_end) {
            found_handoff = 1;
        }
    }
    if (!found_kernel || !found_adt || !found_handoff) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    return RAPHAEL_BOOT_OK;
}

static raphael_boot_result_t
device_stage1_fail(raphael_boot_result_t status,
                   enum raphael_device_stage1_step step,
                   enum raphael_device_stage1_step *out_failed_step)
{
    if (out_failed_step != NULL) {
        *out_failed_step = step;
    }
    return status;
}

raphael_boot_result_t
raphael_device_stage1_prepare_observed(
    const raphael_device_image_header_t *header,
    const raphael_boot_handoff_t *handoff,
    const raphael_boot_request_t *request,
    const raphael_boot_menu_config_t *menu_config,
    const raphael_boot_config_t *boot_config,
    raphael_device_stage1_state_t *out_state,
    enum raphael_device_stage1_step *out_failed_step)
{
    raphael_device_stage1_state_t local;
    raphael_boot_result_t status;
    uefi_runtime_config_t runtime_config;
    raphael_darwin_request_t darwin_request;
    raphael_xnu_boot_params_t boot_params;

    if (out_state == NULL || menu_config == NULL || boot_config == NULL ||
        header == NULL) {
        return device_stage1_fail(RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
                                  RAPHAEL_DEVICE_STAGE1_STEP_VALIDATE,
                                  out_failed_step);
    }
    if ((((uintptr_t)out_state) & DEVICE_ALIGN_MASK) != 0u) {
        return device_stage1_fail(RAPHAEL_BOOT_ERR_BAD_ALIGNMENT,
                                  RAPHAEL_DEVICE_STAGE1_STEP_VALIDATE,
                                  out_failed_step);
    }
    status = device_validate_header_fields(header);
    if (status != RAPHAEL_BOOT_OK) {
        return device_stage1_fail(status,
                                  RAPHAEL_DEVICE_STAGE1_STEP_VALIDATE,
                                  out_failed_step);
    }
    status = device_validate_handoff(handoff, request);
    if (status != RAPHAEL_BOOT_OK) {
        return device_stage1_fail(status,
                                  RAPHAEL_DEVICE_STAGE1_STEP_VALIDATE,
                                  out_failed_step);
    }
    device_zero(&local, (uint64_t)sizeof local);

    /* Minimal UEFI runtime backend: hand the stage0 map to uefi_memory. */
    runtime_config.regions = handoff->memory_map.regions;
    runtime_config.region_count = handoff->memory_map.region_count;
    status = device_map_uefi_status(
        uefi_runtime_init(&local.runtime, &runtime_config));
    if (status != RAPHAEL_BOOT_OK) {
        return device_stage1_fail(status,
                                  RAPHAEL_DEVICE_STAGE1_STEP_RUNTIME,
                                  out_failed_step);
    }

    status = boot_menu_select(menu_config, request, &local.selection);
    if (status != RAPHAEL_BOOT_OK) {
        return device_stage1_fail(status, RAPHAEL_DEVICE_STAGE1_STEP_MENU,
                                  out_failed_step);
    }

    device_zero(&darwin_request, (uint64_t)sizeof darwin_request);
    darwin_request.menu_config = menu_config;
    darwin_request.selection = &local.selection;
    darwin_request.boot_config = boot_config;
    darwin_request.memory_map = &handoff->memory_map;
    darwin_request.adt = handoff->adt;
    darwin_request.kernel_entry = header->kernel_entry;
    darwin_request.bootargs_buffer = local.bootargs_buffer;
    darwin_request.bootargs_capacity =
        (uint64_t)sizeof local.bootargs_buffer;

    boot_params.virt_base = header->xnu_virt_base;
    boot_params.phys_base = header->xnu_phys_base;
    boot_params.mem_size = header->xnu_mem_size;
    boot_params.mem_size_actual = header->xnu_mem_size_actual;
    boot_params.top_of_kernel_data = header->xnu_top_of_kernel_data;
    boot_params.boot_flags = header->xnu_boot_flags;
    status = raphael_darwin_xnu_prepare(&darwin_request, &boot_params,
                                        &local.xnu_prepared);
    if (status != RAPHAEL_BOOT_OK) {
        return device_stage1_fail(status, RAPHAEL_DEVICE_STAGE1_STEP_DARWIN,
                                  out_failed_step);
    }
    status = device_validate_mapping(header, handoff);
    if (status != RAPHAEL_BOOT_OK) {
        return device_stage1_fail(status,
                                  RAPHAEL_DEVICE_STAGE1_STEP_MAPPING,
                                  out_failed_step);
    }

    device_copy(out_state, &local, (uint64_t)sizeof local);
    return RAPHAEL_BOOT_OK;
}

raphael_boot_result_t
raphael_device_stage1_prepare(const raphael_device_image_header_t *header,
                              const raphael_boot_handoff_t *handoff,
                              const raphael_boot_request_t *request,
                              const raphael_boot_menu_config_t *menu_config,
                              const raphael_boot_config_t *boot_config,
                              raphael_device_stage1_state_t *out_state)
{
    return raphael_device_stage1_prepare_observed(
        header, handoff, request, menu_config, boot_config, out_state, NULL);
}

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
    enum raphael_device_stage1_step *out_failed_step)
{
    raphael_device_stage1_state_t local;
    raphael_boot_result_t status;

    if (prepared_storage == NULL || jump == NULL) {
        return device_stage1_fail(RAPHAEL_BOOT_ERR_INVALID_ARGUMENT,
                                  RAPHAEL_DEVICE_STAGE1_STEP_VALIDATE,
                                  out_failed_step);
    }
    if ((((uintptr_t)prepared_storage) & DEVICE_ALIGN_MASK) != 0u) {
        return device_stage1_fail(RAPHAEL_BOOT_ERR_BAD_ALIGNMENT,
                                  RAPHAEL_DEVICE_STAGE1_STEP_VALIDATE,
                                  out_failed_step);
    }
    status = raphael_device_stage1_prepare_observed(
        header, handoff, request, menu_config, boot_config, &local,
        out_failed_step);
    if (status != RAPHAEL_BOOT_OK) {
        return status;
    }
    device_copy(prepared_storage, &local, (uint64_t)sizeof local);
    if (on_prepared != NULL) {
        on_prepared(on_prepared_ctx);
    }
    jump(prepared_storage->xnu_prepared.kernel_entry,
         &prepared_storage->xnu_prepared.boot_args);
    return RAPHAEL_BOOT_OK;
}

raphael_boot_result_t
raphael_device_stage1_enter_observed(
    const raphael_device_image_header_t *header,
    const raphael_boot_handoff_t *handoff,
    const raphael_boot_request_t *request,
    const raphael_boot_menu_config_t *menu_config,
    const raphael_boot_config_t *boot_config,
    raphael_device_stage1_state_t *prepared_storage,
    raphael_darwin_xnu_jump_fn jump,
    raphael_device_stage1_prepared_fn on_prepared, void *on_prepared_ctx)
{
    return raphael_device_stage1_enter_observed_steps(
        header, handoff, request, menu_config, boot_config, prepared_storage,
        jump, on_prepared, on_prepared_ctx, NULL);
}

raphael_boot_result_t
raphael_device_stage1_enter(const raphael_device_image_header_t *header,
                            const raphael_boot_handoff_t *handoff,
                            const raphael_boot_request_t *request,
                            const raphael_boot_menu_config_t *menu_config,
                            const raphael_boot_config_t *boot_config,
                            raphael_device_stage1_state_t *prepared_storage,
                            raphael_darwin_xnu_jump_fn jump)
{
    return raphael_device_stage1_enter_observed(
        header, handoff, request, menu_config, boot_config, prepared_storage,
        jump, NULL, NULL);
}
