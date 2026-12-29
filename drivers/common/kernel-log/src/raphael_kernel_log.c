/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal fixed-capacity kernel boot log ring and sink implementation
 * (T-M1-24). Portable C11: no libc, allocation, MMIO or locking. The
 * transport glue (T-M1-26) owns the sink callback and flush scheduling.
 */
#include "raphael_kernel_log.h"

__attribute__((used)) const char raphael_kernel_log_marker[] =
    "raphael-ios18-kernel-log-module";

struct kernel_log_state {
    struct raphael_kernel_log_record records[RAPHAEL_KERNEL_LOG_CAPACITY];
    uint32_t head;
    uint32_t count;
    uint32_t next_sequence;
    uint32_t dropped;
    struct raphael_kernel_log_sink sink;
    uint8_t sink_registered;
};

static struct kernel_log_state kernel_log;

void raphael_kernel_log_reset(void)
{
    uint32_t index;

    kernel_log.head = 0u;
    kernel_log.count = 0u;
    kernel_log.next_sequence = 0u;
    kernel_log.dropped = 0u;
    kernel_log.sink.ctx = NULL;
    kernel_log.sink.emit = NULL;
    kernel_log.sink_registered = 0u;
    for (index = 0u; index < RAPHAEL_KERNEL_LOG_CAPACITY; index++) {
        kernel_log.records[index].sequence = 0u;
        kernel_log.records[index].level = 0u;
        kernel_log.records[index].reserved[0] = 0u;
        kernel_log.records[index].reserved[1] = 0u;
        kernel_log.records[index].reserved[2] = 0u;
        kernel_log.records[index].text[0] = '\0';
    }
}

enum raphael_kernel_log_status raphael_kernel_log_emit(
    enum raphael_kernel_log_level level, const char *text)
{
    struct raphael_kernel_log_record *record;
    uint32_t slot;
    size_t index;

    if (text == NULL ||
        (level != RAPHAEL_KERNEL_LOG_INFO &&
         level != RAPHAEL_KERNEL_LOG_WARN &&
         level != RAPHAEL_KERNEL_LOG_ERROR)) {
        return RAPHAEL_KERNEL_LOG_ERR_INVALID_ARGUMENT;
    }
    if (kernel_log.count >= RAPHAEL_KERNEL_LOG_CAPACITY) {
        kernel_log.dropped++;
        return RAPHAEL_KERNEL_LOG_OK;
    }
    slot = (kernel_log.head + kernel_log.count) %
           RAPHAEL_KERNEL_LOG_CAPACITY;
    record = &kernel_log.records[slot];
    record->sequence = kernel_log.next_sequence;
    record->level = (uint8_t)level;
    record->reserved[0] = 0u;
    record->reserved[1] = 0u;
    record->reserved[2] = 0u;
    for (index = 0u; index + 1u < RAPHAEL_KERNEL_LOG_TEXT_MAX &&
                     text[index] != '\0';
         index++) {
        record->text[index] = text[index];
    }
    record->text[index] = '\0';
    kernel_log.next_sequence++;
    kernel_log.count++;
    return RAPHAEL_KERNEL_LOG_OK;
}

uint32_t raphael_kernel_log_pending(void)
{
    return kernel_log.count;
}

uint32_t raphael_kernel_log_dropped(void)
{
    return kernel_log.dropped;
}

uint32_t raphael_kernel_log_next_sequence(void)
{
    return kernel_log.next_sequence;
}

enum raphael_kernel_log_status raphael_kernel_log_pop(
    struct raphael_kernel_log_record *out)
{
    if (out == NULL) {
        return RAPHAEL_KERNEL_LOG_ERR_INVALID_ARGUMENT;
    }
    if (kernel_log.count == 0u) {
        return RAPHAEL_KERNEL_LOG_ERR_EMPTY;
    }
    *out = kernel_log.records[kernel_log.head];
    kernel_log.head =
        (kernel_log.head + 1u) % RAPHAEL_KERNEL_LOG_CAPACITY;
    kernel_log.count--;
    return RAPHAEL_KERNEL_LOG_OK;
}

void raphael_kernel_log_set_sink(const struct raphael_kernel_log_sink *sink)
{
    if (sink == NULL || sink->emit == NULL) {
        kernel_log.sink.ctx = NULL;
        kernel_log.sink.emit = NULL;
        kernel_log.sink_registered = 0u;
        return;
    }
    kernel_log.sink = *sink;
    kernel_log.sink_registered = 1u;
}

enum raphael_kernel_log_status raphael_kernel_log_flush(void)
{
    if (kernel_log.sink_registered == 0u ||
        kernel_log.sink.emit == NULL) {
        return kernel_log.count == 0u ? RAPHAEL_KERNEL_LOG_OK
                                      : RAPHAEL_KERNEL_LOG_ERR_NO_SINK;
    }
    while (kernel_log.count > 0u) {
        const struct raphael_kernel_log_record *record =
            &kernel_log.records[kernel_log.head];
        if (kernel_log.sink.emit(kernel_log.sink.ctx, record) != 0) {
            return RAPHAEL_KERNEL_LOG_ERR_SINK;
        }
        kernel_log.head =
            (kernel_log.head + 1u) % RAPHAEL_KERNEL_LOG_CAPACITY;
        kernel_log.count--;
    }
    return RAPHAEL_KERNEL_LOG_OK;
}
