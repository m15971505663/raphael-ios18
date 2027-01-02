/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Pure freestanding DarwinLoader -> XNU arm64 boot_args mapping (T-M1-18).
 *
 * No libc calls, allocation, hardware access, timing, retries or diagnostic
 * switches. The mapping validates the shared DarwinLoader request and the
 * XNU kernel-managed window parameters, assembles the canonical bootargs
 * through the existing raphael_darwin_prepare[_fixed]() contract into a
 * bounded local buffer, and only then writes the caller buffer/output
 * structure. Any failure leaves caller storage and bootargs buffer untouched
 * and never invokes the jump callback.
 */
#include "xnu_boot_args.h"

#define DARWIN_XNU_ALIGN_MASK \
    ((uintptr_t)(RAPHAEL_XNU_BOOT_ARGS_ALIGN - 1u))

static void darwin_xnu_zero(void *destination, uint64_t size)
{
    uint8_t *bytes = (uint8_t *)destination;
    uint64_t index;

    for (index = 0u; index < size; index++) {
        bytes[index] = 0u;
    }
}

static void darwin_xnu_copy(void *destination, const void *source,
                            uint64_t size)
{
    uint8_t *out = (uint8_t *)destination;
    const uint8_t *in = (const uint8_t *)source;
    uint64_t index;

    for (index = 0u; index < size; index++) {
        out[index] = in[index];
    }
}

/*
 * Validate the XNU kernel-managed window and map the handoff ADT physical
 * range into the KVA expected by struct boot_args.deviceTreeP.
 *
 * Sources (pinned xnu-11215.81.4 commit d4514f0...):
 *   - pexpert/pexpert/arm64/boot.h:57-71 (field types/semantics)
 *   - osfmk/arm64/arm_vm_init.c:1863-1864 (virtBase/physBase)
 *   - osfmk/arm64/arm_vm_init.c:1879 (physBase + memSize extent)
 *   - osfmk/arm64/arm_vm_init.c:1881,1899,1976 (memSizeActual fallback,
 *     topOfKernelData physical boundary)
 *   - osfmk/arm64/arm_vm_init.c:1513-1538,1599-1601 (device tree lives in
 *     the KVA window ending at topOfKernelData)
 *   - pexpert/arm/pe_init.c:412-424 (deviceTreeP/Length consumed directly)
 */
static raphael_boot_result_t
darwin_xnu_validate_window(const raphael_boot_adt_region_t *adt,
                           uint64_t kernel_entry,
                           const raphael_xnu_boot_params_t *params,
                           uint64_t *out_device_tree_p)
{
    uint64_t phys_end;
    uint64_t adt_phys;
    uint64_t adt_end;
    uint64_t adt_kva;
    uint64_t offset;

    if (params->virt_base == 0u || params->phys_base == 0u ||
        params->mem_size == 0u) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (params->mem_size > 0xffffffffffffffffull - params->phys_base) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (params->mem_size > 0xffffffffffffffffull - params->virt_base) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    phys_end = params->phys_base + params->mem_size;
    if (params->top_of_kernel_data < params->phys_base ||
        params->top_of_kernel_data > phys_end) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if ((params->top_of_kernel_data & (RAPHAEL_XNU_PAGE_SIZE - 1u)) != 0u) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (params->mem_size_actual != 0u &&
        params->mem_size_actual < params->mem_size) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    if (adt->base == NULL) {
        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
    }
    if (adt->size == 0u || adt->size > 0xffffffffull) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    adt_phys = (uint64_t)(uintptr_t)adt->base;
    if (adt_phys < params->phys_base ||
        adt->size > 0xffffffffffffffffull - adt_phys) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    adt_end = adt_phys + adt->size;
    if (adt_end > params->top_of_kernel_data || adt_end > phys_end) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    /*
     * The entry must lie in the kernel-managed physical window; alignment
     * and KERNEL-region containment are validated by raphael_darwin_prepare.
     */
    if (kernel_entry < params->phys_base ||
        kernel_entry >= params->top_of_kernel_data) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    offset = adt_phys - params->phys_base;
    if (offset > 0xffffffffffffffffull - params->virt_base) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    adt_kva = params->virt_base + offset;
    if (adt_kva < params->virt_base ||
        adt->size > 0xffffffffffffffffull - adt_kva) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    *out_device_tree_p = adt_kva;
    return RAPHAEL_BOOT_OK;
}

static raphael_boot_result_t
darwin_xnu_commit(const raphael_darwin_prepared_t *staging,
                  const char *canonical,
                  uint64_t kernel_entry,
                  uint32_t device_tree_length,
                  uint64_t device_tree_p,
                  const raphael_xnu_boot_params_t *params,
                  char *caller_buffer,
                  uint64_t caller_capacity,
                  raphael_darwin_xnu_prepared_t *out_prepared)
{
    uint64_t copy_bytes;

    if (staging->bootargs.size > RAPHAEL_XNU_BOOT_ARGS_MAX_COMMAND_LINE ||
        staging->bootargs.reserved != 0u ||
        staging->bootargs.data != canonical) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }
    copy_bytes = (uint64_t)staging->bootargs.size + 1u;
    if (copy_bytes > caller_capacity) {
        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;
    }

    /* All validation passed: populate outputs deterministically. */
    darwin_xnu_zero(out_prepared, (uint64_t)sizeof *out_prepared);
    out_prepared->boot_args.Revision = RAPHAEL_XNU_BOOT_ARGS_USE_REVISION;
    out_prepared->boot_args.Version = RAPHAEL_XNU_BOOT_ARGS_USE_VERSION;
    out_prepared->boot_args.virtBase = params->virt_base;
    out_prepared->boot_args.physBase = params->phys_base;
    out_prepared->boot_args.memSize = params->mem_size;
    out_prepared->boot_args.topOfKernelData = params->top_of_kernel_data;
    out_prepared->boot_args.deviceTreeP = device_tree_p;
    out_prepared->boot_args.deviceTreeLength = device_tree_length;
    darwin_xnu_copy(out_prepared->boot_args.CommandLine, canonical,
                    copy_bytes);
    out_prepared->boot_args.bootFlags = params->boot_flags;
    out_prepared->boot_args.memSizeActual = params->mem_size_actual;
    out_prepared->boot_args.Video.v_baseAddr = RAPHAEL_XNU_VIDEO_BASE_ADDR;
    out_prepared->boot_args.Video.v_display = RAPHAEL_XNU_VIDEO_DISPLAY;
    out_prepared->boot_args.Video.v_rowBytes = RAPHAEL_XNU_VIDEO_ROW_BYTES;
    out_prepared->boot_args.Video.v_width = RAPHAEL_XNU_VIDEO_WIDTH;
    out_prepared->boot_args.Video.v_height = RAPHAEL_XNU_VIDEO_HEIGHT;
    out_prepared->boot_args.Video.v_depth = RAPHAEL_XNU_VIDEO_DEPTH;
    out_prepared->kernel_entry = kernel_entry;
    out_prepared->bootargs_length = staging->bootargs.size;
    out_prepared->reserved = 0u;
    darwin_xnu_copy(caller_buffer, canonical, copy_bytes);
    return RAPHAEL_BOOT_OK;
}

raphael_boot_result_t
raphael_darwin_xnu_prepare(const raphael_darwin_request_t *request,
                           const raphael_xnu_boot_params_t *boot_params,
                           raphael_darwin_xnu_prepared_t *out_prepared)
{
    raphael_boot_result_t status;
    raphael_darwin_request_t local_request;
    raphael_darwin_prepared_t staging;
    raphael_xnu_boot_params_t params;
    uint64_t device_tree_p = 0u;
    /*
     * Larger than CommandLine on purpose: raphael_darwin_prepare() can then
     * produce an over-long canonical string and the explicit XNU length-limit
     * check below rejects it before any caller output is touched.
     */
    char canonical[RAPHAEL_XNU_BOOT_LINE_LENGTH + 64u];

    if (request == NULL || boot_params == NULL || out_prepared == NULL) {
        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
    }
    if ((((uintptr_t)out_prepared) & DARWIN_XNU_ALIGN_MASK) != 0u) {
        return RAPHAEL_BOOT_ERR_BAD_ALIGNMENT;
    }
    if (request->menu_config == NULL || request->selection == NULL ||
        request->boot_config == NULL || request->memory_map == NULL ||
        request->bootargs_buffer == NULL) {
        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
    }
    params = *boot_params;
    status = darwin_xnu_validate_window(&request->adt, request->kernel_entry,
                                        &params, &device_tree_p);
    if (status != RAPHAEL_BOOT_OK) {
        return status;
    }

    /*
     * Assemble into a bounded local buffer first so an over-long canonical
     * bootargs string or an undersized caller capacity cannot modify the
     * caller buffer before failing.
     */
    local_request = *request;
    local_request.bootargs_buffer = canonical;
    local_request.bootargs_capacity = (uint64_t)sizeof canonical;
    status = raphael_darwin_prepare(&local_request, &staging);
    if (status != RAPHAEL_BOOT_OK) {
        return status;
    }
    return darwin_xnu_commit(&staging, canonical, request->kernel_entry,
                             (uint32_t)request->adt.size, device_tree_p,
                             &params, request->bootargs_buffer,
                             request->bootargs_capacity, out_prepared);
}

raphael_boot_result_t
raphael_darwin_xnu_prepare_fixed(
    const raphael_darwin_fixed_request_t *request,
    const raphael_xnu_boot_params_t *boot_params,
    raphael_darwin_xnu_prepared_t *out_prepared)
{
    raphael_boot_result_t status;
    raphael_darwin_fixed_request_t local_request;
    raphael_darwin_prepared_t staging;
    raphael_xnu_boot_params_t params;
    uint64_t device_tree_p = 0u;
    char canonical[RAPHAEL_XNU_BOOT_LINE_LENGTH + 64u];

    if (request == NULL || boot_params == NULL || out_prepared == NULL) {
        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
    }
    if ((((uintptr_t)out_prepared) & DARWIN_XNU_ALIGN_MASK) != 0u) {
        return RAPHAEL_BOOT_ERR_BAD_ALIGNMENT;
    }
    if (request->boot_config == NULL || request->request == NULL ||
        request->memory_map == NULL || request->bootargs_buffer == NULL) {
        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
    }
    params = *boot_params;
    status = darwin_xnu_validate_window(&request->adt, request->kernel_entry,
                                        &params, &device_tree_p);
    if (status != RAPHAEL_BOOT_OK) {
        return status;
    }

    local_request = *request;
    local_request.bootargs_buffer = canonical;
    local_request.bootargs_capacity = (uint64_t)sizeof canonical;
    status = raphael_darwin_prepare_fixed(&local_request, &staging);
    if (status != RAPHAEL_BOOT_OK) {
        return status;
    }
    return darwin_xnu_commit(&staging, canonical, request->kernel_entry,
                             (uint32_t)request->adt.size, device_tree_p,
                             &params, request->bootargs_buffer,
                             request->bootargs_capacity, out_prepared);
}

raphael_boot_result_t
raphael_darwin_xnu_enter(const raphael_darwin_request_t *request,
                         const raphael_xnu_boot_params_t *boot_params,
                         raphael_darwin_xnu_prepared_t *prepared_storage,
                         raphael_darwin_xnu_jump_fn jump)
{
    raphael_darwin_xnu_prepared_t local;
    raphael_boot_result_t status;

    if (request == NULL || boot_params == NULL || prepared_storage == NULL ||
        jump == NULL) {
        return RAPHAEL_BOOT_ERR_INVALID_ARGUMENT;
    }
    if ((((uintptr_t)prepared_storage) & DARWIN_XNU_ALIGN_MASK) != 0u) {
        return RAPHAEL_BOOT_ERR_BAD_ALIGNMENT;
    }
    status = raphael_darwin_xnu_prepare(request, boot_params, &local);
    if (status != RAPHAEL_BOOT_OK) {
        return status;
    }
    darwin_xnu_copy(prepared_storage, &local, (uint64_t)sizeof local);
    jump(prepared_storage->kernel_entry,
         &prepared_storage->boot_args);
    return RAPHAEL_BOOT_OK;
}
