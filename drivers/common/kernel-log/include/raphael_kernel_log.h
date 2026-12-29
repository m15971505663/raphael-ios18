/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal kernel boot log ring and sink contract (T-M1-24).
 *
 * Purpose: provide a small, host-testable log queue that the kernel bring-up
 * glue records boot milestones into. The USB CDC-ECM / UDP 5140 transport
 * glue (T-M1-26) will register a sink through raphael_kernel_log_set_sink()
 * and drain the queue with raphael_kernel_log_flush(); no boot-arg or
 * diagnostic switch is introduced here.
 *
 * Design limits:
 *   - fixed-capacity, no allocation, no libc, no locking (single-threaded
 *     early boot use; not reentrant);
 *   - records are kept in FIFO order; when full, new records are dropped and
 *     counted (no silent overwrite of earlier boot milestones);
 *   - sink failures propagate and leave unsent records queued; there is no
 *     internal retry loop (the sink owner decides when to drain again).
 */
#ifndef RAPHAEL_KERNEL_LOG_H
#define RAPHAEL_KERNEL_LOG_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Fixed internal ring dimensions (project design, not hardware timing). */
#define RAPHAEL_KERNEL_LOG_CAPACITY 32u
#define RAPHAEL_KERNEL_LOG_TEXT_MAX 96u

enum raphael_kernel_log_level {
    RAPHAEL_KERNEL_LOG_INFO = 0,
    RAPHAEL_KERNEL_LOG_WARN = 1,
    RAPHAEL_KERNEL_LOG_ERROR = 2,
};

enum raphael_kernel_log_status {
    RAPHAEL_KERNEL_LOG_OK = 0,
    RAPHAEL_KERNEL_LOG_ERR_INVALID_ARGUMENT,
    RAPHAEL_KERNEL_LOG_ERR_EMPTY,
    RAPHAEL_KERNEL_LOG_ERR_NO_SINK,
    RAPHAEL_KERNEL_LOG_ERR_SINK,
};

struct raphael_kernel_log_record {
    uint32_t sequence;
    uint8_t level;
    uint8_t reserved[3];
    char text[RAPHAEL_KERNEL_LOG_TEXT_MAX];
};

/*
 * Sink callback: returns 0 when the record was accepted and nonzero on
 * transport failure. The record pointer is valid only for the call.
 */
typedef int (*raphael_kernel_log_sink_fn)(
    void *ctx, const struct raphael_kernel_log_record *record);

struct raphael_kernel_log_sink {
    void *ctx;
    raphael_kernel_log_sink_fn emit;
};

/* Reset queue/statistics/sink to the empty boot state. */
void raphael_kernel_log_reset(void);

/*
 * Append a record (text truncated to RAPHAEL_KERNEL_LOG_TEXT_MAX - 1 chars and
 * always NUL terminated). Returns OK when recorded or when the record was
 * dropped because the ring is full (dropped counter increments); invalid
 * arguments return ERR_INVALID_ARGUMENT without touching state.
 */
enum raphael_kernel_log_status raphael_kernel_log_emit(
    enum raphael_kernel_log_level level, const char *text);

/* Queue inspection counters. */
uint32_t raphael_kernel_log_pending(void);
uint32_t raphael_kernel_log_dropped(void);
uint32_t raphael_kernel_log_next_sequence(void);

/* Remove and return the oldest queued record (used by sinks and tests). */
enum raphael_kernel_log_status raphael_kernel_log_pop(
    struct raphael_kernel_log_record *out);

/*
 * Register/clear the push sink. Registering a sink does not flush by itself.
 * NULL or a NULL emit callback clears the sink.
 */
void raphael_kernel_log_set_sink(const struct raphael_kernel_log_sink *sink);

/*
 * Push all queued records oldest-first to the registered sink. Stops at the
 * first sink failure and returns ERR_SINK while keeping the failed record and
 * all later records queued. With no sink: returns OK for an empty queue and
 * ERR_NO_SINK when records are pending (records remain queued).
 */
enum raphael_kernel_log_status raphael_kernel_log_flush(void);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_KERNEL_LOG_H */
