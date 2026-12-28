/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Minimal device path validation/filepath decoding for boot/uefi (T-M1-07). */
#include "uefi_device_path.h"

static uint16_t device_path_load_u16(const uint8_t *bytes)
{
    return (uint16_t)((uint16_t)bytes[0] | ((uint16_t)bytes[1] << 8));
}

uefi_status_t uefi_device_path_validate(const void *buffer, uint32_t size)
{
    const uint8_t *bytes = (const uint8_t *)buffer;
    uint32_t offset = 0u;

    if (buffer == NULL || size == 0u) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    if (size < UEFI_DEVICE_PATH_NODE_HEADER_SIZE) {
        return UEFI_ERR_CORRUPT;
    }
    while (offset < size) {
        uint8_t type;
        uint8_t sub_type;
        uint16_t length;

        if ((size - offset) < UEFI_DEVICE_PATH_NODE_HEADER_SIZE) {
            return UEFI_ERR_CORRUPT;
        }
        type = bytes[offset];
        sub_type = bytes[offset + 1u];
        length = device_path_load_u16(bytes + offset + 2u);
        if (length < UEFI_DEVICE_PATH_NODE_HEADER_SIZE ||
            length > (size - offset)) {
            return UEFI_ERR_CORRUPT;
        }
        if (type == UEFI_DEVICE_PATH_TYPE_END ||
            sub_type == UEFI_DEVICE_PATH_SUBTYPE_END) {
            if (type != UEFI_DEVICE_PATH_TYPE_END ||
                sub_type != UEFI_DEVICE_PATH_SUBTYPE_END ||
                length != UEFI_DEVICE_PATH_NODE_HEADER_SIZE ||
                offset + UEFI_DEVICE_PATH_NODE_HEADER_SIZE != size) {
                return UEFI_ERR_CORRUPT;
            }
            return UEFI_OK;
        }
        offset += length;
    }
    return UEFI_ERR_CORRUPT;
}

uefi_status_t
uefi_device_path_file_path(const void *buffer,
                           uint32_t size,
                           char *out_path,
                           uint32_t capacity,
                           uint32_t *out_length)
{
    const uint8_t *bytes = (const uint8_t *)buffer;
    uint32_t offset = 0u;
    uefi_status_t status;

    if (buffer == NULL || out_path == NULL || capacity == 0u) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    status = uefi_device_path_validate(buffer, size);
    if (status != UEFI_OK) {
        return status;
    }

    while (offset < size) {
        uint8_t type = bytes[offset];
        uint8_t sub_type = bytes[offset + 1u];
        uint16_t length = device_path_load_u16(bytes + offset + 2u);

        if (type == UEFI_DEVICE_PATH_TYPE_END) {
            break;
        }
        if (type == UEFI_DEVICE_PATH_TYPE_MEDIA &&
            sub_type == UEFI_DEVICE_PATH_SUBTYPE_FILE_PATH) {
            const uint8_t *payload = bytes + offset +
                                     UEFI_DEVICE_PATH_NODE_HEADER_SIZE;
            uint32_t payload_size =
                (uint32_t)length - UEFI_DEVICE_PATH_NODE_HEADER_SIZE;
            uint32_t chars = 0u;
            uint32_t index;
            int found_nul = 0;

            if (payload_size < 2u || (payload_size % 2u) != 0u) {
                return UEFI_ERR_CORRUPT;
            }
            for (index = 0u; index < payload_size / 2u; index++) {
                uint16_t code = device_path_load_u16(payload + index * 2u);

                if (code == 0u) {
                    found_nul = 1;
                    break;
                }
                if (code < 0x20u || code > 0x7eu) {
                    return UEFI_ERR_UNSUPPORTED;
                }
                chars++;
            }
            if (!found_nul || chars == 0u) {
                return UEFI_ERR_CORRUPT;
            }
            if (chars >= capacity) {
                return UEFI_ERR_BUFFER_TOO_SMALL;
            }
            for (index = 0u; index < chars; index++) {
                uint16_t code = device_path_load_u16(payload + index * 2u);

                out_path[index] = (char)code;
            }
            out_path[chars] = '\0';
            if (out_length != NULL) {
                *out_length = chars;
            }
            return UEFI_OK;
        }
        offset += length;
    }
    return UEFI_ERR_NOT_FOUND;
}
