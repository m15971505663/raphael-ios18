/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Shared status/types for the self-developed minimal boot/uefi environment
 * (T-M1-07, docs/ARCHITECTURE.md 4.2, ADR-0003).
 *
 * No libc, allocation, hardware addresses or timing constants live here.
 */
#ifndef UEFI_TYPES_H
#define UEFI_TYPES_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
#define UEFI_STATIC_ASSERT(cond, msg) static_assert((cond), msg)
#else
#define UEFI_STATIC_ASSERT(cond, msg) _Static_assert((cond), msg)
#endif

typedef int32_t uefi_status_t;

#define UEFI_OK 0
#define UEFI_ERR_INVALID_ARGUMENT (-1)
#define UEFI_ERR_OUT_OF_BOUNDS (-2)
#define UEFI_ERR_OVERFLOW (-3)
#define UEFI_ERR_NOT_FOUND (-4)
#define UEFI_ERR_IO (-5)
#define UEFI_ERR_CORRUPT (-6)
#define UEFI_ERR_UNSUPPORTED (-7)
#define UEFI_ERR_BUFFER_TOO_SMALL (-8)
#define UEFI_ERR_CAPACITY (-9)
#define UEFI_ERR_OVERLAP (-10)
#define UEFI_ERR_ALREADY_EXISTS (-11)
#define UEFI_ERR_ALIGNMENT (-12)
#define UEFI_ERR_IS_DIRECTORY (-13)

typedef struct uefi_guid {
    uint8_t bytes[16];
} uefi_guid_t;

#endif /* UEFI_TYPES_H */
