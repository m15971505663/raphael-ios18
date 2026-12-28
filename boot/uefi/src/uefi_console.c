/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Minimal console abstraction for boot/uefi (T-M1-07). */
#include "uefi_console.h"

#include "uefi_mem.h"

static int console_valid(const uefi_console_t *console)
{
    return console != NULL && console->magic == UEFI_CONSOLE_MAGIC &&
           console->write != NULL;
}

uefi_status_t
uefi_console_init(uefi_console_t *console,
                  void *context,
                  uefi_console_write_fn write)
{
    if (console == NULL || write == NULL) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    console->magic = UEFI_CONSOLE_MAGIC;
    console->context = context;
    console->write = write;
    return UEFI_OK;
}

uefi_status_t
uefi_console_write(uefi_console_t *console, const char *data, uint32_t length)
{
    if (!console_valid(console)) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    if (length == 0u) {
        return UEFI_OK;
    }
    if (data == NULL) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    return console->write(console->context, data, length);
}

uefi_status_t uefi_console_puts(uefi_console_t *console, const char *text)
{
    size_t length;

    if (!console_valid(console) || text == NULL) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    length = uefi_strlen_bounded(text, (size_t)UINT32_MAX);
    if (length == 0u) {
        return UEFI_OK;
    }
    if (length == (size_t)UINT32_MAX) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    return uefi_console_write(console, text, (uint32_t)length);
}

uefi_status_t uefi_console_put_hex64(uefi_console_t *console, uint64_t value)
{
    static const char digits[] = "0123456789abcdef";
    char buffer[18];
    uint32_t index;

    if (!console_valid(console)) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    buffer[0] = '0';
    buffer[1] = 'x';
    for (index = 0u; index < 16u; index++) {
        uint32_t shift = (15u - index) * 4u;

        buffer[2u + index] = digits[(value >> shift) & 0x0fu];
    }
    return uefi_console_write(console, buffer, 18u);
}
