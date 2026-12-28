/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal console abstraction for boot/uefi (T-M1-07).
 * Output is delegated to a caller-registered callback; this layer performs no
 * hardware access and propagates callback status unchanged.
 */
#ifndef UEFI_CONSOLE_H
#define UEFI_CONSOLE_H

#include "uefi_types.h"

#ifdef __cplusplus
extern "C" {
#endif

#define UEFI_CONSOLE_MAGIC 0x534e4f43u /* "CONS" little-endian */

typedef uefi_status_t (*uefi_console_write_fn)(void *context,
                                               const char *data,
                                               uint32_t length);

typedef struct uefi_console {
    uint32_t magic;
    void *context;
    uefi_console_write_fn write;
} uefi_console_t;

uefi_status_t uefi_console_init(uefi_console_t *console,
                                void *context,
                                uefi_console_write_fn write);

uefi_status_t uefi_console_write(uefi_console_t *console,
                                 const char *data,
                                 uint32_t length);

uefi_status_t uefi_console_puts(uefi_console_t *console, const char *text);

/* Write "0x" followed by exactly 16 lowercase hex digits. */
uefi_status_t uefi_console_put_hex64(uefi_console_t *console, uint64_t value);

#ifdef __cplusplus
}
#endif

#endif /* UEFI_CONSOLE_H */
