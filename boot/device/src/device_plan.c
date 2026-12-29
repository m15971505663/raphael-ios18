/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Pure freestanding device boot chain planning (T-M1-23).
 *
 * Validates the embedded device header/handoff, hands the stage0 memory map
 * to the minimal UEFI runtime, runs boot/menu selection, maps the handoff to
 * XNU arm64 boot_args through boot/darwin and invokes the XNU entry jump on
 * success.  No libc, allocation, MMIO, timing, retries or board constants.
 * All failures leave caller storage untouched and never invoke the jump.
 */
#include "raphael_device_image.h"

#define DEVICE_ALIGN_MASK \
    ((uintptr_t)(RAPHAEL_BOOT_HANDOFF_ALIGN - 1u))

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
    if (header->image_load_base == 0u || header->image_size == 0u) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (header->image_load_base >
        0xffffffffffffffffull - header->image_size) {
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
    if (header->xnu_virt_base == 0u || header->xnu_phys_base == 0u ||
        header->xnu_mem_size == 0u) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (header->xnu_mem_size >
            0xffffffffffffffffull - header->xnu_phys_base ||
        header->xnu_mem_size >
            0xffffffffffffffffull - header->xnu_virt_base) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (header->image_load_base < header->xnu_phys_base ||
        header->image_load_base + header->image_size >
            header->xnu_phys_base + header->xnu_mem_size ||
        header->image_load_base + header->image_size >
            header->xnu_top_of_kernel_data) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (header->xnu_top_of_kernel_data < header->xnu_phys_base ||
        header->xnu_top_of_kernel_data >
            header->xnu_phys_base + header->xnu_mem_size) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (header->xnu_mem_size_actual != 0u &&
        header->xnu_mem_size_actual < header->xnu_mem_size) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (header->kernel_entry == 0u) {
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

raphael_boot_result_t
raphael_device_stage1_prepare(const raphael_device_image_header_t *header,
                              const raphael_boot_handoff_t *handoff,
                              const raphael_boot_request_t *request,
                              const raphael_boot_menu_config_t *menu_config,
                              const raphael_boot_config_t *boot_config,
                              raphael_device_stage1_state_t *out_state)
{
    raphael_device_stage1_state_t local;
    raphael_boot_result_t status;
    uefi_runtime_config_t runtime_config;
    raphael_darwin_request_t darwin_request;
    raphael_xnu_boot_params_t boot_params;

    if (out_state == NULL || menu_config == NULL || boot_config == NULL ||
        header == NULL) {
        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
    }
    if ((((uintptr_t)out_state) & DEVICE_ALIGN_MASK) != 0u) {
        return RAPHAEL_BOOT_ERR_BAD_ALIGNMENT;
    }
    status = device_validate_header_fields(header);
    if (status != RAPHAEL_BOOT_OK) {
        return status;
    }
    status = device_validate_handoff(handoff, request);
    if (status != RAPHAEL_BOOT_OK) {
        return status;
    }
    device_zero(&local, (uint64_t)sizeof local);

    /* Minimal UEFI runtime backend: hand the stage0 map to uefi_memory. */
    runtime_config.regions = handoff->memory_map.regions;
    runtime_config.region_count = handoff->memory_map.region_count;
    status = device_map_uefi_status(
        uefi_runtime_init(&local.runtime, &runtime_config));
    if (status != RAPHAEL_BOOT_OK) {
        return status;
    }

    status = boot_menu_select(menu_config, request, &local.selection);
    if (status != RAPHAEL_BOOT_OK) {
        return status;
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
        return status;
    }

    device_copy(out_state, &local, (uint64_t)sizeof local);
    return RAPHAEL_BOOT_OK;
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
    raphael_device_stage1_state_t local;
    raphael_boot_result_t status;

    if (prepared_storage == NULL || jump == NULL) {
        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
    }
    if ((((uintptr_t)prepared_storage) & DEVICE_ALIGN_MASK) != 0u) {
        return RAPHAEL_BOOT_ERR_BAD_ALIGNMENT;
    }
    status = raphael_device_stage1_prepare(header, handoff, request,
                                           menu_config, boot_config, &local);
    if (status != RAPHAEL_BOOT_OK) {
        return status;
    }
    device_copy(prepared_storage, &local, (uint64_t)sizeof local);
    jump(prepared_storage->xnu_prepared.kernel_entry,
         &prepared_storage->xnu_prepared.boot_args);
    return RAPHAEL_BOOT_OK;
}
