/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal freestanding memory primitives for the MMU-off linked boot chain
 * (T-M1-33).
 *
 * The boot chain compiles C with -mstrict-align because data accesses with
 * the MMU off are Device-nGnRnE and any unaligned multi-byte load/store
 * raises an Alignment fault (this was the T-M1-16 retry-5b/retry-6 early
 * exception after BOOT_ENTRY).  With strict alignment clang lowers large
 * struct copies to memcpy/memset/memmove calls instead of unaligned word
 * sequences, so the self-contained chain provides these three primitives.
 * Byte loops stay naturally aligned; no libc, allocation or unaligned access
 * is used.
 */
#include <stddef.h>

void *memcpy(void *destination, const void *source, size_t count)
{
    unsigned char *out = (unsigned char *)destination;
    const unsigned char *in = (const unsigned char *)source;
    size_t index;

    for (index = 0u; index < count; index++) {
        out[index] = in[index];
    }
    return destination;
}

void *memset(void *destination, int value, size_t count)
{
    unsigned char *out = (unsigned char *)destination;
    unsigned char byte = (unsigned char)value;
    size_t index;

    for (index = 0u; index < count; index++) {
        out[index] = byte;
    }
    return destination;
}

void *memmove(void *destination, const void *source, size_t count)
{
    unsigned char *out = (unsigned char *)destination;
    const unsigned char *in = (const unsigned char *)source;
    size_t index;

    if (out < in) {
        for (index = 0u; index < count; index++) {
            out[index] = in[index];
        }
    } else if (out > in) {
        index = count;
        while (index != 0u) {
            index--;
            out[index] = in[index];
        }
    }
    return destination;
}
