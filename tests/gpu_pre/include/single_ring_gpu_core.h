/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Single-ring GPU schedule contract model (T-M3-PRE-01).
 *
 * Self-contained C++17 host fixture: no IOKit, no Apple headers, no threads,
 * no wall clock and no network.  One hardware ring runs at most one job at a
 * time; a job runs to its end and cannot be preempted mid-job.  Software
 * chooses the next job only at a job boundary:
 *   1. ready jobs of a render-server program first;
 *   2. then the program with the least served work units;
 *   3. then the queue that was served least recently;
 *   4. then submission arrival order.
 * A job is ready only after its queue predecessor retired and every event wait
 * has been reached.  All thresholds/limits are explicit fixture inputs; none
 * is a hardware constant.
 */
#ifndef GPU_PRE_SINGLE_RING_GPU_CORE_H
#define GPU_PRE_SINGLE_RING_GPU_CORE_H

#include <cstddef>
#include <cstdint>
#include <functional>
#include <memory>

namespace gpu_pre {

/* Version of this host contract (handshake checked in Config and JobDesc). */
constexpr uint32_t kCoreVersion = 1;

/* Fixture capacity bounds, not device facts. */
constexpr uint32_t kModelMaxJobsCap = 1024;
constexpr uint32_t kModelMaxProgramsCap = 64;
constexpr uint32_t kModelMaxQueuesCap = 256;
constexpr uint32_t kModelMaxEventsCap = 256;
constexpr uint32_t kModelMaxHangTicks = 1024;
constexpr uint32_t kModelMaxWorkUnits = 4096;
constexpr uint32_t kMaxWaits = 4;
constexpr uint32_t kMaxSignals = 2;

enum class Result : uint32_t {
    Ok = 0,
    WrongState,
    BadConfigVersion,
    BadConfigSize,
    BadDescVersion,
    BadDescSize,
    InvalidArgument,
    InvalidHandle,
    Closed,
    NoResources,
    Busy,
    EventBackwards,
};

struct Handle {
    uint32_t index = 0;
    uint32_t generation = 0;
};

inline bool operator==(const Handle &a, const Handle &b)
{
    return a.index == b.index && a.generation == b.generation;
}
inline bool operator!=(const Handle &a, const Handle &b) { return !(a == b); }

struct Config {
    uint32_t version = 0;
    uint32_t struct_size = 0;
    uint32_t max_jobs = 0;
    uint32_t max_programs = 0;
    uint32_t max_queues = 0;
    uint32_t max_events = 0;
    uint32_t hang_ticks = 0;
};

inline Config make_config(uint32_t max_jobs = 64, uint32_t max_programs = 8,
                          uint32_t max_queues = 16, uint32_t max_events = 16,
                          uint32_t hang_ticks = 2)
{
    Config config;
    config.version = kCoreVersion;
    config.struct_size = static_cast<uint32_t>(sizeof(Config));
    config.max_jobs = max_jobs;
    config.max_programs = max_programs;
    config.max_queues = max_queues;
    config.max_events = max_events;
    config.hang_ticks = hang_ticks;
    return config;
}

struct WaitOn {
    Handle event;
    uint64_t value = 0;
};

struct SignalOn {
    Handle event;
    uint64_t value = 0;
};

struct JobDesc {
    uint32_t version = 0;
    uint32_t struct_size = 0;
    Handle queue;
    uint32_t work_units = 0;
    uint32_t wait_count = 0;
    WaitOn waits[kMaxWaits];
    uint32_t signal_count = 0;
    SignalOn signals[kMaxSignals];
};

inline JobDesc make_job(Handle queue, uint32_t work_units)
{
    JobDesc job;
    job.version = kCoreVersion;
    job.struct_size = static_cast<uint32_t>(sizeof(JobDesc));
    job.queue = queue;
    job.work_units = work_units;
    return job;
}

enum class StepResult : uint32_t {
    Idle = 0,
    Progressed,
    JobFinished,
};

struct RecoverResult {
    bool skipped_culprit = false;
    bool replayed = false;
    uint64_t fault_value = 0;
};

struct QueueStatus {
    uint64_t submitted = 0;
    uint64_t reached = 0;
    uint64_t fault_value = 0;
};

using ProgressProbe = std::function<bool()>;

class SingleRingGpuCore {
public:
    SingleRingGpuCore();
    ~SingleRingGpuCore();
    SingleRingGpuCore(const SingleRingGpuCore &) = delete;
    SingleRingGpuCore &operator=(const SingleRingGpuCore &) = delete;

    Result init(const Config &config);
    bool initialized() const;

    /* Empty probe means "did step() advance a work unit since the last probe". */
    void set_progress_probe(ProgressProbe probe);

    Result open_program(bool render_server, Handle *out);
    Result close_program(Handle program);

    Result open_queue(Handle program, Handle *out);
    Result destroy_queue(Handle queue);

    Result open_event(uint64_t initial_value, Handle *out);
    Result signal_event(Handle event, uint64_t value);
    Result release_event(Handle event);

    Result submit_job(const JobDesc &desc, uint64_t *out_value = nullptr);

    /* Advances the running job by one work unit, or places the next ready job
     * when the ring is free.  A skipped job finishes without work. */
    StepResult step();
    /* Retires the job whose last work unit ran.  Rejects with WrongState when
     * there is no finished job awaiting its fence interrupt. */
    Result interrupt();
    /* Asks the progress probe; returns false only on the first tick that makes
     * consecutive no-progress ticks reach Config::hang_ticks. */
    bool tick();
    /* Recovery after the ring stopped: skips the culprit when blame is true,
     * it stood there before, or its program is closed; otherwise replays it. */
    Result recover(bool blame, RecoverResult *out = nullptr);

    bool ring_busy() const;
    bool ring_finished() const;
    bool hung() const;
    uint32_t ring_failures() const;

    Result queue_status(Handle queue, QueueStatus *out) const;
    Result event_value(Handle event, uint64_t *out) const;

    size_t live_programs() const;
    size_t live_queues() const;
    size_t live_events() const;
    size_t live_jobs() const;
    size_t live_objects() const;

private:
    struct Impl;
    std::unique_ptr<Impl> impl_;
};

}  // namespace gpu_pre

#endif  /* GPU_PRE_SINGLE_RING_GPU_CORE_H */
