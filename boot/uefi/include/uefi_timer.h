/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal monotonic timer abstraction for boot/uefi (T-M1-07).
 *
 * The read callback supplies milliseconds from a monotonic counter; no
 * hardware timer register/tick frequency is assumed here. Hardware timer
 * setup belongs to the platform integration and will reference board.toml /
 * pinned Linux sources when added.
 */
#ifndef UEFI_TIMER_H
#define UEFI_TIMER_H

#include "uefi_types.h"

#ifdef __cplusplus
extern "C" {
#endif

#define UEFI_TIMER_MAGIC 0x524d4954u /* "TIMR" little-endian */

typedef uefi_status_t (*uefi_timer_read_fn)(void *context, uint64_t *out_ms);

typedef struct uefi_timer {
    uint32_t magic;
    void *context;
    uefi_timer_read_fn read_ms;
} uefi_timer_t;

uefi_status_t uefi_timer_init(uefi_timer_t *timer,
                              void *context,
                              uefi_timer_read_fn read_ms);

uefi_status_t uefi_timer_now_ms(const uefi_timer_t *timer, uint64_t *out_ms);

/* Wrap-safe unsigned elapsed time: (now - start) modulo 2^64. */
uint64_t uefi_timer_elapsed_ms(uint64_t start_ms, uint64_t now_ms);

/* Wrap-safe deadline check: elapsed >= timeout_ms. */
int uefi_timer_expired(uint64_t start_ms, uint64_t now_ms, uint64_t timeout_ms);

#ifdef __cplusplus
}
#endif

#endif /* UEFI_TIMER_H */
