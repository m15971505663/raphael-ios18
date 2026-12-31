/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable single-ring GPU scheduler/timeline core for the SM8150/Adreno 640
 * GPU subsystem (ADR-0004 B1, T-M3-PRE-03).
 *
 * Pure C11 logic: no MMIO, no GMU/HFI/zap/CP programming, no SMMU/page-table
 * access, no locking, no IOKit, no allocation and no libc calls. All state is
 * held in caller-provided struct sm8150_gpu_core storage with fixed pools
 * bounded by the SM8150_GPU_CORE_MAX_*_CAP constants. The caller must
 * zero-initialize the context before the first sm8150_gpu_core_init() call.
 *
 * Contract (mirrors the T-M3-PRE-01 tests/gpu_pre model, independently
 * implemented in C11):
 *   1. Versioned config/job descriptors and slot+generation handles.
 *   2. One hardware ring: at most one in-flight job, jobs are not preempted
 *      mid-job, step() advances one work unit, interrupt() retires only a
 *      completed job, events only increase, queue signals deliver on retire.
 *   3. Readiness gates: queue predecessor reached >= value - 1 and every
 *      event wait satisfied.
 *   4. Job-boundary order: ready render-server (Desktop) programs first, then
 *      the non-render-server program with the fewest served work units, then
 *      the queue with the oldest served_seq, then arrival order.
 *   5. Injectable progress probe hang detection (one ring_failed notification
 *      per stall at the hang_ticks threshold) and recover(blame) skip/replay
 *      rules including the stood and closed-program cases.
 *   6. Reference-counted program/event lifetime; all counts return to zero
 *      after close/destroy/release/retire.
 *
 * No threshold or capacity constant here is a hardware fact; hardware timing
 * and limits await per-device evidence (T-M3-PRE-04).
 */
#ifndef RAPHAEL_SM8150_GPU_CORE_H
#define RAPHAEL_SM8150_GPU_CORE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "sm8150_gpu_abi.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Scheduler contract version checked by config/descriptor handshakes. */
#define SM8150_GPU_CORE_VERSION 1u

/* Fixed pool capacities and descriptor bounds (contract limits, not HW). */
#define SM8150_GPU_CORE_MAX_JOBS_CAP 256u
#define SM8150_GPU_CORE_MAX_PROGRAMS_CAP 64u
#define SM8150_GPU_CORE_MAX_QUEUES_CAP 128u
#define SM8150_GPU_CORE_MAX_EVENTS_CAP 128u
#define SM8150_GPU_CORE_MAX_HANG_TICKS 1024u
#define SM8150_GPU_CORE_MAX_WORK_UNITS 4096u
#define SM8150_GPU_CORE_MAX_WAITS 4u
#define SM8150_GPU_CORE_MAX_SIGNALS 2u

struct sm8150_gpu_handle {
    uint32_t index;
    uint32_t generation;
};

struct sm8150_gpu_config {
    uint32_t version;
    uint32_t struct_size;
    uint32_t max_jobs;
    uint32_t max_programs;
    uint32_t max_queues;
    uint32_t max_events;
    uint32_t hang_ticks;
};

struct sm8150_gpu_event_wait {
    struct sm8150_gpu_handle event;
    uint64_t value;
};

struct sm8150_gpu_event_signal {
    struct sm8150_gpu_handle event;
    uint64_t value;
};

struct sm8150_gpu_job_desc {
    uint32_t version;
    uint32_t struct_size;
    struct sm8150_gpu_handle queue;
    uint32_t work_units;
    uint32_t wait_count;
    struct sm8150_gpu_event_wait waits[SM8150_GPU_CORE_MAX_WAITS];
    uint32_t signal_count;
    struct sm8150_gpu_event_signal signals[SM8150_GPU_CORE_MAX_SIGNALS];
};

enum sm8150_gpu_step_result {
    SM8150_GPU_STEP_IDLE = 0,
    SM8150_GPU_STEP_PROGRESSED = 1,
    SM8150_GPU_STEP_JOB_FINISHED = 2,
};

struct sm8150_gpu_recover_result {
    bool skipped_culprit;
    bool replayed;
    uint64_t fault_value;
};

struct sm8150_gpu_queue_status {
    uint64_t submitted;
    uint64_t reached;
    uint64_t fault_value;
};

/*
 * Optional caller progress probe used by tick(). Returns true when work
 * progressed since the previous probe; ctx is passed through unchanged.
 */
typedef bool (*sm8150_gpu_progress_probe)(void *ctx);

/* Internal slot storage; callers treat the pools as module-private state. */
struct sm8150_gpu_program_slot {
    bool in_use;
    bool alive;
    bool closed;
    bool render_server;
    uint32_t generation;
    uint32_t refs;
    uint64_t served_units;
};

struct sm8150_gpu_queue_slot {
    bool in_use;
    bool alive;
    uint32_t generation;
    uint32_t program_slot;
    uint64_t submitted;
    uint64_t reached;
    uint64_t fault_value;
    uint64_t served_seq;
};

struct sm8150_gpu_event_slot {
    bool in_use;
    bool alive;
    uint32_t generation;
    uint32_t refs;
    uint64_t value;
};

struct sm8150_gpu_job_wait_slot {
    uint32_t event_slot;
    uint64_t value;
};

struct sm8150_gpu_job_signal_slot {
    uint32_t event_slot;
    uint64_t value;
};

struct sm8150_gpu_job_slot {
    bool in_use;
    bool skipped;
    bool saw_fault;
    bool stood;
    bool finished;
    uint32_t program_slot;
    uint32_t queue_slot;
    uint64_t value;
    uint64_t arrival;
    uint32_t work_units;
    uint32_t work_done;
    uint32_t wait_count;
    struct sm8150_gpu_job_wait_slot waits[SM8150_GPU_CORE_MAX_WAITS];
    uint32_t signal_count;
    struct sm8150_gpu_job_signal_slot signals[SM8150_GPU_CORE_MAX_SIGNALS];
};

struct sm8150_gpu_core {
    bool initialized;
    bool failure_notified;
    bool hung_flag;
    bool made_progress;
    uint32_t config_max_jobs;
    uint32_t config_max_programs;
    uint32_t config_max_queues;
    uint32_t config_max_events;
    uint32_t config_hang_ticks;
    uint32_t generation_counter;
    uint32_t no_progress_ticks;
    uint32_t ring_failures_count;
    int32_t in_flight_slot;
    uint64_t arrival_seq;
    uint64_t placement_seq;
    uint32_t live_programs_count;
    uint32_t live_queues_count;
    uint32_t live_events_count;
    uint32_t live_jobs_count;
    sm8150_gpu_progress_probe progress_probe;
    void *progress_ctx;
    struct sm8150_gpu_program_slot programs[SM8150_GPU_CORE_MAX_PROGRAMS_CAP];
    struct sm8150_gpu_queue_slot queues[SM8150_GPU_CORE_MAX_QUEUES_CAP];
    struct sm8150_gpu_event_slot events[SM8150_GPU_CORE_MAX_EVENTS_CAP];
    struct sm8150_gpu_job_slot jobs[SM8150_GPU_CORE_MAX_JOBS_CAP];
};

enum sm8150_gpu_result sm8150_gpu_core_init(struct sm8150_gpu_core *core,
                                            const struct sm8150_gpu_config *config);
bool sm8150_gpu_core_initialized(const struct sm8150_gpu_core *core);

enum sm8150_gpu_result sm8150_gpu_core_set_progress_probe(
    struct sm8150_gpu_core *core,
    sm8150_gpu_progress_probe probe,
    void *ctx);

enum sm8150_gpu_result sm8150_gpu_core_open_program(struct sm8150_gpu_core *core,
                                                    bool render_server,
                                                    struct sm8150_gpu_handle *out);
enum sm8150_gpu_result sm8150_gpu_core_close_program(struct sm8150_gpu_core *core,
                                                     struct sm8150_gpu_handle program);

enum sm8150_gpu_result sm8150_gpu_core_open_queue(struct sm8150_gpu_core *core,
                                                  struct sm8150_gpu_handle program,
                                                  struct sm8150_gpu_handle *out);
enum sm8150_gpu_result sm8150_gpu_core_destroy_queue(struct sm8150_gpu_core *core,
                                                     struct sm8150_gpu_handle queue);

enum sm8150_gpu_result sm8150_gpu_core_open_event(struct sm8150_gpu_core *core,
                                                  uint64_t initial_value,
                                                  struct sm8150_gpu_handle *out);
enum sm8150_gpu_result sm8150_gpu_core_signal_event(struct sm8150_gpu_core *core,
                                                    struct sm8150_gpu_handle event,
                                                    uint64_t value);
enum sm8150_gpu_result sm8150_gpu_core_release_event(struct sm8150_gpu_core *core,
                                                     struct sm8150_gpu_handle event);

enum sm8150_gpu_result sm8150_gpu_core_submit_job(struct sm8150_gpu_core *core,
                                                  const struct sm8150_gpu_job_desc *desc,
                                                  uint64_t *out_value);

enum sm8150_gpu_step_result sm8150_gpu_core_step(struct sm8150_gpu_core *core);
enum sm8150_gpu_result sm8150_gpu_core_interrupt(struct sm8150_gpu_core *core);
bool sm8150_gpu_core_tick(struct sm8150_gpu_core *core);
enum sm8150_gpu_result sm8150_gpu_core_recover(struct sm8150_gpu_core *core,
                                               bool blame,
                                               struct sm8150_gpu_recover_result *out);

bool sm8150_gpu_core_ring_busy(const struct sm8150_gpu_core *core);
bool sm8150_gpu_core_ring_finished(const struct sm8150_gpu_core *core);
bool sm8150_gpu_core_hung(const struct sm8150_gpu_core *core);
uint32_t sm8150_gpu_core_ring_failures(const struct sm8150_gpu_core *core);

enum sm8150_gpu_result sm8150_gpu_core_queue_status(
    const struct sm8150_gpu_core *core,
    struct sm8150_gpu_handle queue,
    struct sm8150_gpu_queue_status *out);
enum sm8150_gpu_result sm8150_gpu_core_event_value(const struct sm8150_gpu_core *core,
                                                   struct sm8150_gpu_handle event,
                                                   uint64_t *out);

uint32_t sm8150_gpu_core_live_programs(const struct sm8150_gpu_core *core);
uint32_t sm8150_gpu_core_live_queues(const struct sm8150_gpu_core *core);
uint32_t sm8150_gpu_core_live_events(const struct sm8150_gpu_core *core);
uint32_t sm8150_gpu_core_live_jobs(const struct sm8150_gpu_core *core);
uint32_t sm8150_gpu_core_live_objects(const struct sm8150_gpu_core *core);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_SM8150_GPU_CORE_H */
