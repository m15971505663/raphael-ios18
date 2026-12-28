/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Freestanding memory/string primitives for boot/uefi (T-M1-07).
 * Implemented with explicit byte loops so cross-compiled objects need no
 * libc/builtin runtime symbols.
 */
#ifndef UEFI_MEM_H
#define UEFI_MEM_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

void *uefi_memcpy(void *destination, const void *source, size_t count);
void *uefi_memmove(void *destination, const void *source, size_t count);
void *uefi_memset(void *destination, int value, size_t count);
int uefi_memcmp(const void *left, const void *right, size_t count);

/*
 * Bounded string length: returns the index of the first NUL, or max_count
 * when no NUL exists in the first max_count bytes.
 */
size_t uefi_strlen_bounded(const char *text, size_t max_count);

#ifdef __cplusplus
}
#endif

#endif /* UEFI_MEM_H */
