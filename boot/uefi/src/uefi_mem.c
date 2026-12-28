/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Freestanding memory/string primitives for boot/uefi (T-M1-07). */
#include "uefi_mem.h"

void *uefi_memcpy(void *destination, const void *source, size_t count)
{
    uint8_t *dst = (uint8_t *)destination;
    const uint8_t *src = (const uint8_t *)source;
    size_t index;

    for (index = 0; index < count; index++) {
        dst[index] = src[index];
    }
    return destination;
}

void *uefi_memmove(void *destination, const void *source, size_t count)
{
    uint8_t *dst = (uint8_t *)destination;
    const uint8_t *src = (const uint8_t *)source;
    size_t index;

    if (dst == src || count == 0u) {
        return destination;
    }
    if (dst < src) {
        for (index = 0; index < count; index++) {
            dst[index] = src[index];
        }
    } else {
        for (index = count; index > 0u; index--) {
            dst[index - 1u] = src[index - 1u];
        }
    }
    return destination;
}

void *uefi_memset(void *destination, int value, size_t count)
{
    uint8_t *dst = (uint8_t *)destination;
    uint8_t byte = (uint8_t)value;
    size_t index;

    for (index = 0; index < count; index++) {
        dst[index] = byte;
    }
    return destination;
}

int uefi_memcmp(const void *left, const void *right, size_t count)
{
    const uint8_t *a = (const uint8_t *)left;
    const uint8_t *b = (const uint8_t *)right;
    size_t index;

    for (index = 0; index < count; index++) {
        if (a[index] != b[index]) {
            return (int)a[index] - (int)b[index];
        }
    }
    return 0;
}

size_t uefi_strlen_bounded(const char *text, size_t max_count)
{
    size_t index;

    for (index = 0; index < max_count; index++) {
        if (text[index] == '\0') {
            return index;
        }
    }
    return max_count;
}
