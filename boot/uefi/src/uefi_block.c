/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Read-only block device abstraction for boot/uefi (T-M1-07). */
#include "uefi_block.h"

uefi_status_t uefi_block_validate(const uefi_block_device_t *device)
{
    if (device == NULL || device->read_blocks == NULL) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    if (device->block_size == 0u || device->block_count == 0u) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    if ((device->block_size & (device->block_size - 1u)) != 0u) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    return UEFI_OK;
}

uefi_status_t
uefi_block_read(const uefi_block_device_t *device,
                uint64_t lba,
                uint32_t count,
                void *buffer,
                uint64_t buffer_size)
{
    uint64_t required_bytes;
    uefi_status_t status;

    status = uefi_block_validate(device);
    if (status != UEFI_OK) {
        return status;
    }
    if (count == 0u || buffer == NULL) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    required_bytes = (uint64_t)count * (uint64_t)device->block_size;
    if (buffer_size < required_bytes) {
        return UEFI_ERR_BUFFER_TOO_SMALL;
    }
    if (lba >= device->block_count ||
        (uint64_t)count > device->block_count - lba) {
        return UEFI_ERR_OUT_OF_BOUNDS;
    }
    status = device->read_blocks(device->context, lba, count, buffer);
    if (status != UEFI_OK) {
        return status;
    }
    return UEFI_OK;
}
