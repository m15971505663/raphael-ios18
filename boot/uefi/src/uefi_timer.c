/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Minimal monotonic timer abstraction for boot/uefi (T-M1-07). */
#include "uefi_timer.h"

static int timer_valid(const uefi_timer_t *timer)
{
    return timer != NULL && timer->magic == UEFI_TIMER_MAGIC &&
           timer->read_ms != NULL;
}

uefi_status_t
uefi_timer_init(uefi_timer_t *timer,
                void *context,
                uefi_timer_read_fn read_ms)
{
    if (timer == NULL || read_ms == NULL) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    timer->magic = UEFI_TIMER_MAGIC;
    timer->context = context;
    timer->read_ms = read_ms;
    return UEFI_OK;
}

uefi_status_t uefi_timer_now_ms(const uefi_timer_t *timer, uint64_t *out_ms)
{
    uint64_t value = 0u;
    uefi_status_t status;

    if (!timer_valid(timer) || out_ms == NULL) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    status = timer->read_ms(timer->context, &value);
    if (status != UEFI_OK) {
        return status;
    }
    *out_ms = value;
    return UEFI_OK;
}

uint64_t uefi_timer_elapsed_ms(uint64_t start_ms, uint64_t now_ms)
{
    return now_ms - start_ms;
}

int uefi_timer_expired(uint64_t start_ms, uint64_t now_ms, uint64_t timeout_ms)
{
    return uefi_timer_elapsed_ms(start_ms, now_ms) >= timeout_ms;
}
