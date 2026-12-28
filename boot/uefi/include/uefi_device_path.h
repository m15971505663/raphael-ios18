/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal device path parsing for boot/uefi (T-M1-07).
 *
 * Layout follows the UEFI 2.10 device path node encoding: a 4-byte
 * little-endian header {type, sub_type, length} followed by node payload,
 * terminated by an end node {0x7f, 0xff, length 4}. Only generic node walking
 * and Media/FilePath (type 0x04, subtype 0x04) UTF-16LE path extraction are
 * implemented; no other node payloads are interpreted.
 */
#ifndef UEFI_DEVICE_PATH_H
#define UEFI_DEVICE_PATH_H

#include "uefi_types.h"

#ifdef __cplusplus
extern "C" {
#endif

#define UEFI_DEVICE_PATH_TYPE_END 0x7fu
#define UEFI_DEVICE_PATH_SUBTYPE_END 0xffu
#define UEFI_DEVICE_PATH_TYPE_MEDIA 0x04u
#define UEFI_DEVICE_PATH_SUBTYPE_FILE_PATH 0x04u
#define UEFI_DEVICE_PATH_NODE_HEADER_SIZE 4u

/*
 * Validate a complete device path buffer: non-empty node list terminated by
 * exactly one 4-byte end node with no trailing bytes, every node length >= 4
 * and within bounds. Returns INVALID_ARGUMENT for NULL/zero size, CORRUPT for
 * malformed node structure.
 */
uefi_status_t uefi_device_path_validate(const void *buffer, uint32_t size);

/*
 * Decode the first Media/FilePath node to an ASCII path (UTF-16LE code units
 * in 0x20..0x7e only). capacity includes the trailing NUL; out_length
 * (optional) receives the number of characters excluding NUL. Returns:
 *   INVALID_ARGUMENT for NULL/zero-capacity arguments or empty path;
 *   CORRUPT for invalid device path/node layout or missing UTF-16 NUL;
 *   NOT_FOUND when no FilePath node exists;
 *   UNSUPPORTED for non-ASCII/control path characters;
 *   BUFFER_TOO_SMALL when capacity cannot hold path + NUL.
 * On failure out_path/out_length are untouched.
 */
uefi_status_t
uefi_device_path_file_path(const void *buffer,
                           uint32_t size,
                           char *out_path,
                           uint32_t capacity,
                           uint32_t *out_length);

#ifdef __cplusplus
}
#endif

#endif /* UEFI_DEVICE_PATH_H */
