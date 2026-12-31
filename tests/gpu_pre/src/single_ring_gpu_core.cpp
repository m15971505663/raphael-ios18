/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include "single_ring_gpu_core.h"

#include <limits>
#include <utility>
#include <vector>

namespace gpu_pre {

struct SingleRingGpuCore::Impl {
    struct Program {
        uint32_t generation = 0;
        size_t slot = 0;
        bool alive = false;
        bool closed = false;
        bool render_server = false;
        uint32_t refs = 0;
        uint64_t served_units = 0;
    };

    struct Queue {
        uint32_t generation = 0;
        size_t slot = 0;
        bool alive = false;
        Program *program = nullptr;
        uint64_t submitted = 0;
        uint64_t reached = 0;
        uint64_t fault_value = 0;
        uint64_t served_seq = 0;
    };

    struct Event {
        uint32_t generation = 0;
        size_t slot = 0;
        bool alive = false;
        uint64_t value = 0;
        uint32_t refs = 0;
    };

    struct WaitRef {
        Event *event = nullptr;
        uint64_t value = 0;
    };

    struct SignalRef {
        Event *event = nullptr;
        uint64_t value = 0;
    };

    struct Job {
        size_t slot = 0;
        Program *program = nullptr;
        Queue *queue = nullptr;
        uint64_t value = 0;
        uint64_t arrival = 0;
        uint32_t work_units = 0;
        uint32_t work_done = 0;
        std::vector<WaitRef> waits;
        std::vector<SignalRef> signals;
        bool skipped = false;
        bool saw_fault = false;
        bool stood = false;
        bool finished = false;
    };

    Config config;
    bool initialized = false;
    uint32_t generation_counter = 0;
    uint64_t arrival_seq = 0;
    uint64_t placement_seq = 0;

    std::vector<std::unique_ptr<Program>> programs;
    std::vector<std::unique_ptr<Queue>> queues;
    std::vector<std::unique_ptr<Event>> events;
    std::vector<std::unique_ptr<Job>> jobs;

    size_t live_programs_count = 0;
    size_t live_queues_count = 0;
    size_t live_events_count = 0;
    size_t live_jobs_count = 0;

    Job *in_flight = nullptr;
    uint32_t no_progress_ticks = 0;
    uint32_t ring_failures_count = 0;
    bool failure_notified = false;
    bool hung_flag = false;
    bool made_progress = false;
    ProgressProbe progress_probe;

    uint32_t next_generation()
    {
        ++generation_counter;
        if (generation_counter == 0) ++generation_counter;
        return generation_counter;
    }

    template <typename T>
    static size_t slot_for(std::vector<std::unique_ptr<T>> &pool)
    {
        for (size_t i = 0; i < pool.size(); ++i) {
            if (!pool[i]) return i;
        }
        pool.push_back(nullptr);
        return pool.size() - 1;
    }

    Program *program_for(Handle handle) const
    {
        if (handle.index == 0 || handle.index > programs.size()) return nullptr;
        Program *program = programs[handle.index - 1].get();
        if (!program || !program->alive || program->generation != handle.generation) {
            return nullptr;
        }
        return program;
    }

    Queue *queue_for(Handle handle) const
    {
        if (handle.index == 0 || handle.index > queues.size()) return nullptr;
        Queue *queue = queues[handle.index - 1].get();
        if (!queue || !queue->alive || queue->generation != handle.generation) {
            return nullptr;
        }
        return queue;
    }

    Event *event_for(Handle handle) const
    {
        if (handle.index == 0 || handle.index > events.size()) return nullptr;
        Event *event = events[handle.index - 1].get();
        if (!event || !event->alive || event->generation != handle.generation) {
            return nullptr;
        }
        return event;
    }

    void retain_event(Event *event) { ++event->refs; }

    void release_event_ref(Event *event)
    {
        if (!event || event->refs == 0) return;
        --event->refs;
        if (event->refs != 0) return;
        const size_t slot = event->slot;
        events[slot].reset();
        --live_events_count;
    }

    void release_program_ref(Program *program)
    {
        if (!program || program->refs == 0) return;
        --program->refs;
        if (program->refs != 0) return;
        const size_t slot = program->slot;
        programs[slot].reset();
        --live_programs_count;
    }

    bool ready(const Job &job) const
    {
        if (job.queue->reached < job.value - 1) return false;
        for (const WaitRef &wait : job.waits) {
            if (wait.event->value < wait.value) return false;
        }
        return true;
    }

    bool sooner(const Job &a, const Job &b) const
    {
        if (a.program->render_server != b.program->render_server)
            return a.program->render_server;
        if (!a.program->render_server && a.program != b.program) {
            if (a.program->served_units != b.program->served_units)
                return a.program->served_units < b.program->served_units;
        }
        if (a.queue->served_seq != b.queue->served_seq)
            return a.queue->served_seq < b.queue->served_seq;
        return a.arrival < b.arrival;
    }

    void start_job(Job *job)
    {
        in_flight = job;
        job->work_done = 0;
        job->finished = false;
        job->queue->served_seq = ++placement_seq;
        no_progress_ticks = 0;
        failure_notified = false;
        hung_flag = false;
        made_progress = false;
    }

    void retire_job(Job *job)
    {
        Queue *queue = job->queue;
        Program *program = job->program;
        if (job->skipped || job->saw_fault) queue->fault_value = job->value;
        if (queue->reached < job->value) queue->reached = job->value;
        for (SignalRef &signal : job->signals) {
            if (signal.value > signal.event->value) signal.event->value = signal.value;
        }
        if (!job->skipped) program->served_units += job->work_units;
        for (WaitRef &wait : job->waits) release_event_ref(wait.event);
        for (SignalRef &signal : job->signals) release_event_ref(signal.event);
        release_program_ref(program);
        const size_t slot = job->slot;
        jobs[slot].reset();
        --live_jobs_count;
    }

    bool consume_default_progress()
    {
        const bool progressed = made_progress;
        made_progress = false;
        return progressed;
    }
};

SingleRingGpuCore::SingleRingGpuCore() : impl_(new Impl()) {}
SingleRingGpuCore::~SingleRingGpuCore() = default;

Result SingleRingGpuCore::init(const Config &config)
{
    if (impl_->initialized) return Result::WrongState;
    if (config.version != kCoreVersion) return Result::BadConfigVersion;
    if (config.struct_size != sizeof(Config)) return Result::BadConfigSize;
    if (config.max_jobs == 0 || config.max_jobs > kModelMaxJobsCap ||
        config.max_programs == 0 || config.max_programs > kModelMaxProgramsCap ||
        config.max_queues == 0 || config.max_queues > kModelMaxQueuesCap ||
        config.max_events == 0 || config.max_events > kModelMaxEventsCap ||
        config.hang_ticks == 0 || config.hang_ticks > kModelMaxHangTicks) {
        return Result::InvalidArgument;
    }
    impl_->config = config;
    impl_->initialized = true;
    return Result::Ok;
}

bool SingleRingGpuCore::initialized() const { return impl_->initialized; }

void SingleRingGpuCore::set_progress_probe(ProgressProbe probe)
{
    impl_->progress_probe = std::move(probe);
}

Result SingleRingGpuCore::open_program(bool render_server, Handle *out)
{
    if (!out) return Result::InvalidArgument;
    if (!impl_->initialized) return Result::WrongState;
    if (impl_->live_programs_count >= impl_->config.max_programs) {
        return Result::NoResources;
    }
    const size_t slot = Impl::slot_for(impl_->programs);
    std::unique_ptr<Impl::Program> program(new Impl::Program());
    program->generation = impl_->next_generation();
    program->slot = slot;
    program->alive = true;
    program->render_server = render_server;
    program->refs = 1;
    out->index = static_cast<uint32_t>(slot + 1);
    out->generation = program->generation;
    impl_->programs[slot] = std::move(program);
    ++impl_->live_programs_count;
    return Result::Ok;
}

Result SingleRingGpuCore::close_program(Handle handle)
{
    if (!impl_->initialized) return Result::WrongState;
    Impl::Program *program = impl_->program_for(handle);
    if (!program) return Result::InvalidHandle;
    program->closed = true;
    for (std::unique_ptr<Impl::Job> &slot : impl_->jobs) {
        if (slot && slot->program == program && slot.get() != impl_->in_flight) {
            slot->skipped = true;
        }
    }
    program->alive = false;
    impl_->release_program_ref(program);
    return Result::Ok;
}

Result SingleRingGpuCore::open_queue(Handle program_handle, Handle *out)
{
    if (!out) return Result::InvalidArgument;
    if (!impl_->initialized) return Result::WrongState;
    Impl::Program *program = impl_->program_for(program_handle);
    if (!program) return Result::InvalidHandle;
    if (program->closed) return Result::Closed;
    if (impl_->live_queues_count >= impl_->config.max_queues) {
        return Result::NoResources;
    }
    const size_t slot = Impl::slot_for(impl_->queues);
    std::unique_ptr<Impl::Queue> queue(new Impl::Queue());
    queue->generation = impl_->next_generation();
    queue->slot = slot;
    queue->alive = true;
    queue->program = program;
    ++program->refs;
    out->index = static_cast<uint32_t>(slot + 1);
    out->generation = queue->generation;
    impl_->queues[slot] = std::move(queue);
    ++impl_->live_queues_count;
    return Result::Ok;
}

Result SingleRingGpuCore::destroy_queue(Handle handle)
{
    if (!impl_->initialized) return Result::WrongState;
    Impl::Queue *queue = impl_->queue_for(handle);
    if (!queue) return Result::InvalidHandle;
    for (const std::unique_ptr<Impl::Job> &slot : impl_->jobs) {
        if (slot && slot->queue == queue) return Result::Busy;
    }
    queue->alive = false;
    Impl::Program *program = queue->program;
    const size_t slot = queue->slot;
    impl_->queues[slot].reset();
    --impl_->live_queues_count;
    impl_->release_program_ref(program);
    return Result::Ok;
}

Result SingleRingGpuCore::open_event(uint64_t initial_value, Handle *out)
{
    if (!out) return Result::InvalidArgument;
    if (!impl_->initialized) return Result::WrongState;
    if (impl_->live_events_count >= impl_->config.max_events) {
        return Result::NoResources;
    }
    const size_t slot = Impl::slot_for(impl_->events);
    std::unique_ptr<Impl::Event> event(new Impl::Event());
    event->generation = impl_->next_generation();
    event->slot = slot;
    event->alive = true;
    event->value = initial_value;
    event->refs = 1;
    out->index = static_cast<uint32_t>(slot + 1);
    out->generation = event->generation;
    impl_->events[slot] = std::move(event);
    ++impl_->live_events_count;
    return Result::Ok;
}

Result SingleRingGpuCore::signal_event(Handle handle, uint64_t value)
{
    if (!impl_->initialized) return Result::WrongState;
    Impl::Event *event = impl_->event_for(handle);
    if (!event) return Result::InvalidHandle;
    if (value < event->value) return Result::EventBackwards;
    event->value = value;
    return Result::Ok;
}

Result SingleRingGpuCore::release_event(Handle handle)
{
    if (!impl_->initialized) return Result::WrongState;
    Impl::Event *event = impl_->event_for(handle);
    if (!event) return Result::InvalidHandle;
    event->alive = false;
    impl_->release_event_ref(event);
    return Result::Ok;
}

Result SingleRingGpuCore::submit_job(const JobDesc &desc, uint64_t *out_value)
{
    if (!impl_->initialized) return Result::WrongState;
    if (desc.version != kCoreVersion) return Result::BadDescVersion;
    if (desc.struct_size != sizeof(JobDesc)) return Result::BadDescSize;
    Impl::Queue *queue = impl_->queue_for(desc.queue);
    if (!queue) return Result::InvalidHandle;
    if (queue->program->closed) return Result::Closed;
    if (desc.work_units == 0 || desc.work_units > kModelMaxWorkUnits) {
        return Result::InvalidArgument;
    }
    if (desc.wait_count > kMaxWaits || desc.signal_count > kMaxSignals) {
        return Result::InvalidArgument;
    }
    for (uint32_t i = 0; i < desc.wait_count; ++i) {
        if (!impl_->event_for(desc.waits[i].event)) return Result::InvalidHandle;
    }
    for (uint32_t i = 0; i < desc.signal_count; ++i) {
        if (!impl_->event_for(desc.signals[i].event)) return Result::InvalidHandle;
    }
    if (impl_->live_jobs_count >= impl_->config.max_jobs) return Result::NoResources;

    const size_t slot = Impl::slot_for(impl_->jobs);
    std::unique_ptr<Impl::Job> job(new Impl::Job());
    job->slot = slot;
    job->program = queue->program;
    job->queue = queue;
    job->value = ++queue->submitted;
    job->arrival = ++impl_->arrival_seq;
    job->work_units = desc.work_units;
    for (uint32_t i = 0; i < desc.wait_count; ++i) {
        Impl::Event *event = impl_->event_for(desc.waits[i].event);
        impl_->retain_event(event);
        job->waits.push_back({event, desc.waits[i].value});
    }
    for (uint32_t i = 0; i < desc.signal_count; ++i) {
        Impl::Event *event = impl_->event_for(desc.signals[i].event);
        impl_->retain_event(event);
        job->signals.push_back({event, desc.signals[i].value});
    }
    ++queue->program->refs;
    if (out_value) *out_value = job->value;
    impl_->jobs[slot] = std::move(job);
    ++impl_->live_jobs_count;
    return Result::Ok;
}

StepResult SingleRingGpuCore::step()
{
    if (!impl_->initialized) return StepResult::Idle;
    if (impl_->in_flight == nullptr) {
        Impl::Job *best = nullptr;
        for (std::unique_ptr<Impl::Job> &slot : impl_->jobs) {
            if (!slot || !impl_->ready(*slot)) continue;
            if (!best || impl_->sooner(*slot, *best)) best = slot.get();
        }
        if (!best) return StepResult::Idle;
        impl_->start_job(best);
    }
    Impl::Job &job = *impl_->in_flight;
    if (job.finished) return StepResult::JobFinished;
    if (job.skipped) {
        job.finished = true;
        return StepResult::JobFinished;
    }
    ++job.work_done;
    impl_->made_progress = true;
    if (job.work_done >= job.work_units) {
        job.finished = true;
        return StepResult::JobFinished;
    }
    return StepResult::Progressed;
}

Result SingleRingGpuCore::interrupt()
{
    if (!impl_->initialized) return Result::WrongState;
    if (impl_->in_flight == nullptr || !impl_->in_flight->finished) {
        return Result::WrongState;
    }
    Impl::Job *job = impl_->in_flight;
    impl_->in_flight = nullptr;
    impl_->retire_job(job);
    impl_->no_progress_ticks = 0;
    impl_->failure_notified = false;
    impl_->hung_flag = false;
    impl_->made_progress = false;
    return Result::Ok;
}

bool SingleRingGpuCore::tick()
{
    if (!impl_->initialized) return true;
    if (impl_->in_flight == nullptr || impl_->in_flight->finished) return true;
    const bool progressed = impl_->progress_probe
                                ? impl_->progress_probe()
                                : impl_->consume_default_progress();
    if (progressed) {
        impl_->no_progress_ticks = 0;
        impl_->failure_notified = false;
        impl_->hung_flag = false;
        return true;
    }
    if (impl_->no_progress_ticks < std::numeric_limits<uint32_t>::max()) {
        ++impl_->no_progress_ticks;
    }
    if (!impl_->failure_notified && impl_->no_progress_ticks >= impl_->config.hang_ticks) {
        impl_->failure_notified = true;
        impl_->hung_flag = true;
        ++impl_->ring_failures_count;
        return false;
    }
    return true;
}

Result SingleRingGpuCore::recover(bool blame, RecoverResult *out)
{
    if (!impl_->initialized) return Result::WrongState;
    RecoverResult result;
    if (impl_->in_flight != nullptr) {
        Impl::Job *job = impl_->in_flight;
        const bool skip = blame || job->stood || job->program->closed;
        if (skip) {
            job->skipped = true;
            job->saw_fault = true;
            const uint64_t fault_value = job->value;
            impl_->in_flight = nullptr;
            impl_->retire_job(job);
            result.skipped_culprit = true;
            result.fault_value = fault_value;
        } else {
            job->stood = true;
            job->work_done = 0;
            job->finished = false;
            impl_->in_flight = nullptr;
            result.replayed = true;
        }
    }
    impl_->no_progress_ticks = 0;
    impl_->failure_notified = false;
    impl_->hung_flag = false;
    impl_->made_progress = false;
    if (out) *out = result;
    return Result::Ok;
}

bool SingleRingGpuCore::ring_busy() const { return impl_->in_flight != nullptr; }
bool SingleRingGpuCore::ring_finished() const
{
    return impl_->in_flight != nullptr && impl_->in_flight->finished;
}
bool SingleRingGpuCore::hung() const { return impl_->hung_flag; }
uint32_t SingleRingGpuCore::ring_failures() const { return impl_->ring_failures_count; }

Result SingleRingGpuCore::queue_status(Handle handle, QueueStatus *out) const
{
    if (!out) return Result::InvalidArgument;
    if (!impl_->initialized) return Result::WrongState;
    Impl::Queue *queue = impl_->queue_for(handle);
    if (!queue) return Result::InvalidHandle;
    out->submitted = queue->submitted;
    out->reached = queue->reached;
    out->fault_value = queue->fault_value;
    return Result::Ok;
}

Result SingleRingGpuCore::event_value(Handle handle, uint64_t *out) const
{
    if (!out) return Result::InvalidArgument;
    if (!impl_->initialized) return Result::WrongState;
    Impl::Event *event = impl_->event_for(handle);
    if (!event) return Result::InvalidHandle;
    *out = event->value;
    return Result::Ok;
}

size_t SingleRingGpuCore::live_programs() const { return impl_->live_programs_count; }
size_t SingleRingGpuCore::live_queues() const { return impl_->live_queues_count; }
size_t SingleRingGpuCore::live_events() const { return impl_->live_events_count; }
size_t SingleRingGpuCore::live_jobs() const { return impl_->live_jobs_count; }
size_t SingleRingGpuCore::live_objects() const
{
    return impl_->live_programs_count + impl_->live_queues_count +
           impl_->live_events_count + impl_->live_jobs_count;
}

}  // namespace gpu_pre
