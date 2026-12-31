/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable single-ring GPU scheduler/timeline core for the SM8150/Adreno 640
 * GPU subsystem (ADR-0004 B1, T-M3-PRE-03).
 *
 * This translation unit intentionally uses no MMIO, GMU/HFI/zap/CP or SMMU
 * register access, locks, IOKit, allocation or libc calls. It defines zero
 * external symbols so the object can be linked into the XNU kernel image
 * without any runtime library support.
 */
#include "sm8150_gpu_core.h"

__attribute__((used)) const char raphael_sm8150_gpu_core_marker[] =
    "raphael-sm8150-gpu-core-module";

static uint32_t next_generation(struct sm8150_gpu_core *core)
{
    core->generation_counter++;
    if (core->generation_counter == 0u) {
        core->generation_counter++;
    }
    return core->generation_counter;
}

static int32_t program_slot_for(const struct sm8150_gpu_core *core,
                                struct sm8150_gpu_handle handle)
{
    uint32_t index;
    const struct sm8150_gpu_program_slot *program;

    if (handle.index == 0u || handle.index > core->config_max_programs) {
        return -1;
    }
    index = handle.index - 1u;
    program = &core->programs[index];
    if (!program->in_use || !program->alive || program->generation != handle.generation) {
        return -1;
    }
    return (int32_t)index;
}

static int32_t queue_slot_for(const struct sm8150_gpu_core *core,
                              struct sm8150_gpu_handle handle)
{
    uint32_t index;
    const struct sm8150_gpu_queue_slot *queue;

    if (handle.index == 0u || handle.index > core->config_max_queues) {
        return -1;
    }
    index = handle.index - 1u;
    queue = &core->queues[index];
    if (!queue->in_use || !queue->alive || queue->generation != handle.generation) {
        return -1;
    }
    return (int32_t)index;
}

static int32_t event_slot_for(const struct sm8150_gpu_core *core,
                              struct sm8150_gpu_handle handle)
{
    uint32_t index;
    const struct sm8150_gpu_event_slot *event;

    if (handle.index == 0u || handle.index > core->config_max_events) {
        return -1;
    }
    index = handle.index - 1u;
    event = &core->events[index];
    if (!event->in_use || !event->alive || event->generation != handle.generation) {
        return -1;
    }
    return (int32_t)index;
}

static int32_t find_free_program_slot(const struct sm8150_gpu_core *core)
{
    uint32_t index;

    for (index = 0u; index < core->config_max_programs; index++) {
        if (!core->programs[index].in_use) {
            return (int32_t)index;
        }
    }
    return -1;
}

static int32_t find_free_queue_slot(const struct sm8150_gpu_core *core)
{
    uint32_t index;

    for (index = 0u; index < core->config_max_queues; index++) {
        if (!core->queues[index].in_use) {
            return (int32_t)index;
        }
    }
    return -1;
}

static int32_t find_free_event_slot(const struct sm8150_gpu_core *core)
{
    uint32_t index;

    for (index = 0u; index < core->config_max_events; index++) {
        if (!core->events[index].in_use) {
            return (int32_t)index;
        }
    }
    return -1;
}

static int32_t find_free_job_slot(const struct sm8150_gpu_core *core)
{
    uint32_t index;

    for (index = 0u; index < core->config_max_jobs; index++) {
        if (!core->jobs[index].in_use) {
            return (int32_t)index;
        }
    }
    return -1;
}

static void event_retain(struct sm8150_gpu_core *core, uint32_t event_slot)
{
    core->events[event_slot].refs++;
}

static void event_release_ref(struct sm8150_gpu_core *core, uint32_t event_slot)
{
    struct sm8150_gpu_event_slot *event = &core->events[event_slot];

    if (event->refs == 0u) {
        return;
    }
    event->refs--;
    if (event->refs != 0u) {
        return;
    }
    event->in_use = false;
    event->alive = false;
    event->generation = 0u;
    event->value = 0u;
    core->live_events_count--;
}

static void program_release_ref(struct sm8150_gpu_core *core, uint32_t program_slot)
{
    struct sm8150_gpu_program_slot *program = &core->programs[program_slot];

    if (program->refs == 0u) {
        return;
    }
    program->refs--;
    if (program->refs != 0u) {
        return;
    }
    program->in_use = false;
    program->alive = false;
    program->closed = false;
    program->render_server = false;
    program->generation = 0u;
    program->served_units = 0u;
    core->live_programs_count--;
}

static bool job_is_ready(const struct sm8150_gpu_core *core,
                         const struct sm8150_gpu_job_slot *job)
{
    const struct sm8150_gpu_queue_slot *queue = &core->queues[job->queue_slot];
    uint32_t index;

    if (queue->reached < job->value - 1u) {
        return false;
    }
    for (index = 0u; index < job->wait_count; index++) {
        const struct sm8150_gpu_event_slot *event =
            &core->events[job->waits[index].event_slot];
        if (event->value < job->waits[index].value) {
            return false;
        }
    }
    return true;
}

static bool job_is_sooner(const struct sm8150_gpu_core *core,
                          const struct sm8150_gpu_job_slot *a,
                          const struct sm8150_gpu_job_slot *b)
{
    const struct sm8150_gpu_program_slot *program_a = &core->programs[a->program_slot];
    const struct sm8150_gpu_program_slot *program_b = &core->programs[b->program_slot];
    const struct sm8150_gpu_queue_slot *queue_a = &core->queues[a->queue_slot];
    const struct sm8150_gpu_queue_slot *queue_b = &core->queues[b->queue_slot];

    if (program_a->render_server != program_b->render_server) {
        return program_a->render_server;
    }
    if (!program_a->render_server && a->program_slot != b->program_slot) {
        if (program_a->served_units != program_b->served_units) {
            return program_a->served_units < program_b->served_units;
        }
    }
    if (queue_a->served_seq != queue_b->served_seq) {
        return queue_a->served_seq < queue_b->served_seq;
    }
    return a->arrival < b->arrival;
}

static void start_job(struct sm8150_gpu_core *core, uint32_t job_slot)
{
    struct sm8150_gpu_job_slot *job = &core->jobs[job_slot];
    struct sm8150_gpu_queue_slot *queue = &core->queues[job->queue_slot];

    core->in_flight_slot = (int32_t)job_slot;
    job->work_done = 0u;
    job->finished = false;
    core->placement_seq++;
    queue->served_seq = core->placement_seq;
    core->no_progress_ticks = 0u;
    core->failure_notified = false;
    core->hung_flag = false;
    core->made_progress = false;
}

static void retire_job(struct sm8150_gpu_core *core, uint32_t job_slot)
{
    struct sm8150_gpu_job_slot *job = &core->jobs[job_slot];
    uint32_t queue_slot = job->queue_slot;
    uint32_t program_slot = job->program_slot;
    struct sm8150_gpu_queue_slot *queue = &core->queues[queue_slot];
    struct sm8150_gpu_program_slot *program = &core->programs[program_slot];
    uint32_t index;

    if (job->skipped || job->saw_fault) {
        queue->fault_value = job->value;
    }
    if (queue->reached < job->value) {
        queue->reached = job->value;
    }
    for (index = 0u; index < job->signal_count; index++) {
        struct sm8150_gpu_event_slot *event =
            &core->events[job->signals[index].event_slot];
        if (event->value < job->signals[index].value) {
            event->value = job->signals[index].value;
        }
    }
    if (!job->skipped) {
        program->served_units += (uint64_t)job->work_units;
    }
    for (index = 0u; index < job->wait_count; index++) {
        event_release_ref(core, job->waits[index].event_slot);
    }
    for (index = 0u; index < job->signal_count; index++) {
        event_release_ref(core, job->signals[index].event_slot);
    }
    program_release_ref(core, program_slot);

    job->in_use = false;
    job->skipped = false;
    job->saw_fault = false;
    job->stood = false;
    job->finished = false;
    job->program_slot = 0u;
    job->queue_slot = 0u;
    job->value = 0u;
    job->arrival = 0u;
    job->work_units = 0u;
    job->work_done = 0u;
    job->wait_count = 0u;
    for (index = 0u; index < SM8150_GPU_CORE_MAX_WAITS; index++) {
        job->waits[index].event_slot = 0u;
        job->waits[index].value = 0u;
    }
    job->signal_count = 0u;
    for (index = 0u; index < SM8150_GPU_CORE_MAX_SIGNALS; index++) {
        job->signals[index].event_slot = 0u;
        job->signals[index].value = 0u;
    }
    core->live_jobs_count--;
}

static bool consume_default_progress(struct sm8150_gpu_core *core)
{
    bool progressed = core->made_progress;

    core->made_progress = false;
    return progressed;
}

enum sm8150_gpu_result sm8150_gpu_abi_probe(struct sm8150_gpu_abi_info *out)
{
    if (out == NULL) {
        return SM8150_GPU_ERR_INVALID_ARGUMENT;
    }
    out->magic = SM8150_GPU_ABI_MAGIC;
    out->abi_version = SM8150_GPU_ABI_VERSION;
    out->struct_size = (uint32_t)sizeof(struct sm8150_gpu_abi_info);
    out->core_version = SM8150_GPU_CORE_VERSION;
    return SM8150_GPU_OK;
}

enum sm8150_gpu_result sm8150_gpu_core_init(struct sm8150_gpu_core *core,
                                            const struct sm8150_gpu_config *config)
{
    uint32_t index;

    if (core == NULL || config == NULL) {
        return SM8150_GPU_ERR_INVALID_ARGUMENT;
    }
    if (core->initialized) {
        return SM8150_GPU_ERR_WRONG_STATE;
    }
    if (config->version != SM8150_GPU_CORE_VERSION) {
        return SM8150_GPU_ERR_BAD_CONFIG_VERSION;
    }
    if (config->struct_size != (uint32_t)sizeof(struct sm8150_gpu_config)) {
        return SM8150_GPU_ERR_BAD_CONFIG_SIZE;
    }
    if (config->max_jobs == 0u || config->max_jobs > SM8150_GPU_CORE_MAX_JOBS_CAP ||
        config->max_programs == 0u || config->max_programs > SM8150_GPU_CORE_MAX_PROGRAMS_CAP ||
        config->max_queues == 0u || config->max_queues > SM8150_GPU_CORE_MAX_QUEUES_CAP ||
        config->max_events == 0u || config->max_events > SM8150_GPU_CORE_MAX_EVENTS_CAP ||
        config->hang_ticks == 0u || config->hang_ticks > SM8150_GPU_CORE_MAX_HANG_TICKS) {
        return SM8150_GPU_ERR_INVALID_ARGUMENT;
    }

    core->config_max_jobs = config->max_jobs;
    core->config_max_programs = config->max_programs;
    core->config_max_queues = config->max_queues;
    core->config_max_events = config->max_events;
    core->config_hang_ticks = config->hang_ticks;
    core->generation_counter = 0u;
    core->arrival_seq = 0u;
    core->placement_seq = 0u;
    core->in_flight_slot = -1;
    core->no_progress_ticks = 0u;
    core->ring_failures_count = 0u;
    core->failure_notified = false;
    core->hung_flag = false;
    core->made_progress = false;
    core->live_programs_count = 0u;
    core->live_queues_count = 0u;
    core->live_events_count = 0u;
    core->live_jobs_count = 0u;
    core->progress_probe = NULL;
    core->progress_ctx = NULL;

    for (index = 0u; index < SM8150_GPU_CORE_MAX_PROGRAMS_CAP; index++) {
        core->programs[index].in_use = false;
        core->programs[index].alive = false;
        core->programs[index].closed = false;
        core->programs[index].render_server = false;
        core->programs[index].generation = 0u;
        core->programs[index].refs = 0u;
        core->programs[index].served_units = 0u;
    }
    for (index = 0u; index < SM8150_GPU_CORE_MAX_QUEUES_CAP; index++) {
        core->queues[index].in_use = false;
        core->queues[index].alive = false;
        core->queues[index].generation = 0u;
        core->queues[index].program_slot = 0u;
        core->queues[index].submitted = 0u;
        core->queues[index].reached = 0u;
        core->queues[index].fault_value = 0u;
        core->queues[index].served_seq = 0u;
    }
    for (index = 0u; index < SM8150_GPU_CORE_MAX_EVENTS_CAP; index++) {
        core->events[index].in_use = false;
        core->events[index].alive = false;
        core->events[index].generation = 0u;
        core->events[index].refs = 0u;
        core->events[index].value = 0u;
    }
    for (index = 0u; index < SM8150_GPU_CORE_MAX_JOBS_CAP; index++) {
        uint32_t sub_index;
        core->jobs[index].in_use = false;
        core->jobs[index].skipped = false;
        core->jobs[index].saw_fault = false;
        core->jobs[index].stood = false;
        core->jobs[index].finished = false;
        core->jobs[index].program_slot = 0u;
        core->jobs[index].queue_slot = 0u;
        core->jobs[index].value = 0u;
        core->jobs[index].arrival = 0u;
        core->jobs[index].work_units = 0u;
        core->jobs[index].work_done = 0u;
        core->jobs[index].wait_count = 0u;
        for (sub_index = 0u; sub_index < SM8150_GPU_CORE_MAX_WAITS; sub_index++) {
            core->jobs[index].waits[sub_index].event_slot = 0u;
            core->jobs[index].waits[sub_index].value = 0u;
        }
        core->jobs[index].signal_count = 0u;
        for (sub_index = 0u; sub_index < SM8150_GPU_CORE_MAX_SIGNALS; sub_index++) {
            core->jobs[index].signals[sub_index].event_slot = 0u;
            core->jobs[index].signals[sub_index].value = 0u;
        }
    }
    core->initialized = true;
    return SM8150_GPU_OK;
}

bool sm8150_gpu_core_initialized(const struct sm8150_gpu_core *core)
{
    return core != NULL && core->initialized;
}

enum sm8150_gpu_result sm8150_gpu_core_set_progress_probe(
    struct sm8150_gpu_core *core,
    sm8150_gpu_progress_probe probe,
    void *ctx)
{
    if (core == NULL) {
        return SM8150_GPU_ERR_INVALID_ARGUMENT;
    }
    if (!core->initialized) {
        return SM8150_GPU_ERR_WRONG_STATE;
    }
    core->progress_probe = probe;
    core->progress_ctx = ctx;
    return SM8150_GPU_OK;
}

enum sm8150_gpu_result sm8150_gpu_core_open_program(struct sm8150_gpu_core *core,
                                                    bool render_server,
                                                    struct sm8150_gpu_handle *out)
{
    int32_t slot;
    struct sm8150_gpu_program_slot *program;

    if (core == NULL || out == NULL) {
        return SM8150_GPU_ERR_INVALID_ARGUMENT;
    }
    if (!core->initialized) {
        return SM8150_GPU_ERR_WRONG_STATE;
    }
    if (core->live_programs_count >= core->config_max_programs) {
        return SM8150_GPU_ERR_NO_RESOURCES;
    }
    slot = find_free_program_slot(core);
    if (slot < 0) {
        return SM8150_GPU_ERR_NO_RESOURCES;
    }
    program = &core->programs[slot];
    program->in_use = true;
    program->alive = true;
    program->closed = false;
    program->render_server = render_server;
    program->generation = next_generation(core);
    program->refs = 1u;
    program->served_units = 0u;
    core->live_programs_count++;
    out->index = (uint32_t)slot + 1u;
    out->generation = program->generation;
    return SM8150_GPU_OK;
}

enum sm8150_gpu_result sm8150_gpu_core_close_program(struct sm8150_gpu_core *core,
                                                     struct sm8150_gpu_handle program)
{
    int32_t slot;
    uint32_t index;
    struct sm8150_gpu_program_slot *program_slot;

    if (core == NULL) {
        return SM8150_GPU_ERR_INVALID_ARGUMENT;
    }
    if (!core->initialized) {
        return SM8150_GPU_ERR_WRONG_STATE;
    }
    slot = program_slot_for(core, program);
    if (slot < 0) {
        return SM8150_GPU_ERR_INVALID_HANDLE;
    }
    program_slot = &core->programs[slot];
    program_slot->closed = true;
    for (index = 0u; index < core->config_max_jobs; index++) {
        struct sm8150_gpu_job_slot *job = &core->jobs[index];
        if (job->in_use && job->program_slot == (uint32_t)slot &&
            core->in_flight_slot != (int32_t)index) {
            job->skipped = true;
        }
    }
    program_slot->alive = false;
    program_release_ref(core, (uint32_t)slot);
    return SM8150_GPU_OK;
}

enum sm8150_gpu_result sm8150_gpu_core_open_queue(struct sm8150_gpu_core *core,
                                                  struct sm8150_gpu_handle program,
                                                  struct sm8150_gpu_handle *out)
{
    int32_t program_slot;
    int32_t slot;
    struct sm8150_gpu_queue_slot *queue;

    if (core == NULL || out == NULL) {
        return SM8150_GPU_ERR_INVALID_ARGUMENT;
    }
    if (!core->initialized) {
        return SM8150_GPU_ERR_WRONG_STATE;
    }
    program_slot = program_slot_for(core, program);
    if (program_slot < 0) {
        return SM8150_GPU_ERR_INVALID_HANDLE;
    }
    if (core->programs[program_slot].closed) {
        return SM8150_GPU_ERR_CLOSED;
    }
    if (core->live_queues_count >= core->config_max_queues) {
        return SM8150_GPU_ERR_NO_RESOURCES;
    }
    slot = find_free_queue_slot(core);
    if (slot < 0) {
        return SM8150_GPU_ERR_NO_RESOURCES;
    }
    queue = &core->queues[slot];
    queue->in_use = true;
    queue->alive = true;
    queue->generation = next_generation(core);
    queue->program_slot = (uint32_t)program_slot;
    queue->submitted = 0u;
    queue->reached = 0u;
    queue->fault_value = 0u;
    queue->served_seq = 0u;
    core->programs[program_slot].refs++;
    core->live_queues_count++;
    out->index = (uint32_t)slot + 1u;
    out->generation = queue->generation;
    return SM8150_GPU_OK;
}

enum sm8150_gpu_result sm8150_gpu_core_destroy_queue(struct sm8150_gpu_core *core,
                                                     struct sm8150_gpu_handle queue)
{
    int32_t slot;
    uint32_t index;
    uint32_t program_slot;
    struct sm8150_gpu_queue_slot *queue_slot;

    if (core == NULL) {
        return SM8150_GPU_ERR_INVALID_ARGUMENT;
    }
    if (!core->initialized) {
        return SM8150_GPU_ERR_WRONG_STATE;
    }
    slot = queue_slot_for(core, queue);
    if (slot < 0) {
        return SM8150_GPU_ERR_INVALID_HANDLE;
    }
    for (index = 0u; index < core->config_max_jobs; index++) {
        if (core->jobs[index].in_use && core->jobs[index].queue_slot == (uint32_t)slot) {
            return SM8150_GPU_ERR_BUSY;
        }
    }
    queue_slot = &core->queues[slot];
    program_slot = queue_slot->program_slot;
    queue_slot->in_use = false;
    queue_slot->alive = false;
    queue_slot->generation = 0u;
    queue_slot->program_slot = 0u;
    queue_slot->submitted = 0u;
    queue_slot->reached = 0u;
    queue_slot->fault_value = 0u;
    queue_slot->served_seq = 0u;
    core->live_queues_count--;
    program_release_ref(core, program_slot);
    return SM8150_GPU_OK;
}

enum sm8150_gpu_result sm8150_gpu_core_open_event(struct sm8150_gpu_core *core,
                                                  uint64_t initial_value,
                                                  struct sm8150_gpu_handle *out)
{
    int32_t slot;
    struct sm8150_gpu_event_slot *event;

    if (core == NULL || out == NULL) {
        return SM8150_GPU_ERR_INVALID_ARGUMENT;
    }
    if (!core->initialized) {
        return SM8150_GPU_ERR_WRONG_STATE;
    }
    if (core->live_events_count >= core->config_max_events) {
        return SM8150_GPU_ERR_NO_RESOURCES;
    }
    slot = find_free_event_slot(core);
    if (slot < 0) {
        return SM8150_GPU_ERR_NO_RESOURCES;
    }
    event = &core->events[slot];
    event->in_use = true;
    event->alive = true;
    event->generation = next_generation(core);
    event->refs = 1u;
    event->value = initial_value;
    core->live_events_count++;
    out->index = (uint32_t)slot + 1u;
    out->generation = event->generation;
    return SM8150_GPU_OK;
}

enum sm8150_gpu_result sm8150_gpu_core_signal_event(struct sm8150_gpu_core *core,
                                                    struct sm8150_gpu_handle event,
                                                    uint64_t value)
{
    int32_t slot;

    if (core == NULL) {
        return SM8150_GPU_ERR_INVALID_ARGUMENT;
    }
    if (!core->initialized) {
        return SM8150_GPU_ERR_WRONG_STATE;
    }
    slot = event_slot_for(core, event);
    if (slot < 0) {
        return SM8150_GPU_ERR_INVALID_HANDLE;
    }
    if (value < core->events[slot].value) {
        return SM8150_GPU_ERR_EVENT_BACKWARDS;
    }
    core->events[slot].value = value;
    return SM8150_GPU_OK;
}

enum sm8150_gpu_result sm8150_gpu_core_release_event(struct sm8150_gpu_core *core,
                                                     struct sm8150_gpu_handle event)
{
    int32_t slot;

    if (core == NULL) {
        return SM8150_GPU_ERR_INVALID_ARGUMENT;
    }
    if (!core->initialized) {
        return SM8150_GPU_ERR_WRONG_STATE;
    }
    slot = event_slot_for(core, event);
    if (slot < 0) {
        return SM8150_GPU_ERR_INVALID_HANDLE;
    }
    core->events[slot].alive = false;
    event_release_ref(core, (uint32_t)slot);
    return SM8150_GPU_OK;
}

enum sm8150_gpu_result sm8150_gpu_core_submit_job(struct sm8150_gpu_core *core,
                                                  const struct sm8150_gpu_job_desc *desc,
                                                  uint64_t *out_value)
{
    int32_t queue_slot;
    int32_t slot;
    uint32_t program_slot;
    uint32_t index;
    struct sm8150_gpu_job_slot *job;

    if (core == NULL || desc == NULL) {
        return SM8150_GPU_ERR_INVALID_ARGUMENT;
    }
    if (!core->initialized) {
        return SM8150_GPU_ERR_WRONG_STATE;
    }
    if (desc->version != SM8150_GPU_CORE_VERSION) {
        return SM8150_GPU_ERR_BAD_DESC_VERSION;
    }
    if (desc->struct_size != (uint32_t)sizeof(struct sm8150_gpu_job_desc)) {
        return SM8150_GPU_ERR_BAD_DESC_SIZE;
    }
    queue_slot = queue_slot_for(core, desc->queue);
    if (queue_slot < 0) {
        return SM8150_GPU_ERR_INVALID_HANDLE;
    }
    program_slot = core->queues[queue_slot].program_slot;
    if (core->programs[program_slot].closed) {
        return SM8150_GPU_ERR_CLOSED;
    }
    if (desc->work_units == 0u || desc->work_units > SM8150_GPU_CORE_MAX_WORK_UNITS) {
        return SM8150_GPU_ERR_INVALID_ARGUMENT;
    }
    if (desc->wait_count > SM8150_GPU_CORE_MAX_WAITS ||
        desc->signal_count > SM8150_GPU_CORE_MAX_SIGNALS) {
        return SM8150_GPU_ERR_INVALID_ARGUMENT;
    }
    for (index = 0u; index < desc->wait_count; index++) {
        if (event_slot_for(core, desc->waits[index].event) < 0) {
            return SM8150_GPU_ERR_INVALID_HANDLE;
        }
    }
    for (index = 0u; index < desc->signal_count; index++) {
        if (event_slot_for(core, desc->signals[index].event) < 0) {
            return SM8150_GPU_ERR_INVALID_HANDLE;
        }
    }
    if (core->live_jobs_count >= core->config_max_jobs) {
        return SM8150_GPU_ERR_NO_RESOURCES;
    }
    slot = find_free_job_slot(core);
    if (slot < 0) {
        return SM8150_GPU_ERR_NO_RESOURCES;
    }

    job = &core->jobs[slot];
    core->queues[queue_slot].submitted++;
    core->arrival_seq++;
    job->in_use = true;
    job->skipped = false;
    job->saw_fault = false;
    job->stood = false;
    job->finished = false;
    job->program_slot = program_slot;
    job->queue_slot = (uint32_t)queue_slot;
    job->value = core->queues[queue_slot].submitted;
    job->arrival = core->arrival_seq;
    job->work_units = desc->work_units;
    job->work_done = 0u;
    job->wait_count = desc->wait_count;
    for (index = 0u; index < SM8150_GPU_CORE_MAX_WAITS; index++) {
        job->waits[index].event_slot = 0u;
        job->waits[index].value = 0u;
    }
    for (index = 0u; index < desc->wait_count; index++) {
        int32_t event_slot = event_slot_for(core, desc->waits[index].event);
        job->waits[index].event_slot = (uint32_t)event_slot;
        job->waits[index].value = desc->waits[index].value;
        event_retain(core, (uint32_t)event_slot);
    }
    job->signal_count = desc->signal_count;
    for (index = 0u; index < SM8150_GPU_CORE_MAX_SIGNALS; index++) {
        job->signals[index].event_slot = 0u;
        job->signals[index].value = 0u;
    }
    for (index = 0u; index < desc->signal_count; index++) {
        int32_t event_slot = event_slot_for(core, desc->signals[index].event);
        job->signals[index].event_slot = (uint32_t)event_slot;
        job->signals[index].value = desc->signals[index].value;
        event_retain(core, (uint32_t)event_slot);
    }
    core->programs[program_slot].refs++;
    core->live_jobs_count++;
    if (out_value != NULL) {
        *out_value = job->value;
    }
    return SM8150_GPU_OK;
}

enum sm8150_gpu_step_result sm8150_gpu_core_step(struct sm8150_gpu_core *core)
{
    int32_t best_slot = -1;
    uint32_t index;
    struct sm8150_gpu_job_slot *job;

    if (core == NULL || !core->initialized) {
        return SM8150_GPU_STEP_IDLE;
    }
    if (core->in_flight_slot < 0) {
        for (index = 0u; index < core->config_max_jobs; index++) {
            struct sm8150_gpu_job_slot *candidate = &core->jobs[index];
            if (!candidate->in_use || !job_is_ready(core, candidate)) {
                continue;
            }
            if (best_slot < 0 ||
                job_is_sooner(core, candidate, &core->jobs[best_slot])) {
                best_slot = (int32_t)index;
            }
        }
        if (best_slot < 0) {
            return SM8150_GPU_STEP_IDLE;
        }
        start_job(core, (uint32_t)best_slot);
    }
    job = &core->jobs[core->in_flight_slot];
    if (job->finished) {
        return SM8150_GPU_STEP_JOB_FINISHED;
    }
    if (job->skipped) {
        job->finished = true;
        return SM8150_GPU_STEP_JOB_FINISHED;
    }
    job->work_done++;
    core->made_progress = true;
    if (job->work_done >= job->work_units) {
        job->finished = true;
        return SM8150_GPU_STEP_JOB_FINISHED;
    }
    return SM8150_GPU_STEP_PROGRESSED;
}

enum sm8150_gpu_result sm8150_gpu_core_interrupt(struct sm8150_gpu_core *core)
{
    int32_t slot;

    if (core == NULL) {
        return SM8150_GPU_ERR_INVALID_ARGUMENT;
    }
    if (!core->initialized) {
        return SM8150_GPU_ERR_WRONG_STATE;
    }
    if (core->in_flight_slot < 0 || !core->jobs[core->in_flight_slot].finished) {
        return SM8150_GPU_ERR_WRONG_STATE;
    }
    slot = core->in_flight_slot;
    core->in_flight_slot = -1;
    retire_job(core, (uint32_t)slot);
    core->no_progress_ticks = 0u;
    core->failure_notified = false;
    core->hung_flag = false;
    core->made_progress = false;
    return SM8150_GPU_OK;
}

bool sm8150_gpu_core_tick(struct sm8150_gpu_core *core)
{
    bool progressed;

    if (core == NULL || !core->initialized) {
        return true;
    }
    if (core->in_flight_slot < 0 || core->jobs[core->in_flight_slot].finished) {
        return true;
    }
    if (core->progress_probe != NULL) {
        progressed = core->progress_probe(core->progress_ctx);
    } else {
        progressed = consume_default_progress(core);
    }
    if (progressed) {
        core->no_progress_ticks = 0u;
        core->failure_notified = false;
        core->hung_flag = false;
        return true;
    }
    if (core->no_progress_ticks < UINT32_MAX) {
        core->no_progress_ticks++;
    }
    if (!core->failure_notified && core->no_progress_ticks >= core->config_hang_ticks) {
        core->failure_notified = true;
        core->hung_flag = true;
        core->ring_failures_count++;
        return false;
    }
    return true;
}

enum sm8150_gpu_result sm8150_gpu_core_recover(struct sm8150_gpu_core *core,
                                               bool blame,
                                               struct sm8150_gpu_recover_result *out)
{
    bool skipped = false;
    bool replayed = false;
    uint64_t fault_value = 0u;

    if (core == NULL) {
        return SM8150_GPU_ERR_INVALID_ARGUMENT;
    }
    if (!core->initialized) {
        return SM8150_GPU_ERR_WRONG_STATE;
    }
    if (core->in_flight_slot >= 0) {
        uint32_t slot = (uint32_t)core->in_flight_slot;
        struct sm8150_gpu_job_slot *job = &core->jobs[slot];
        bool skip = blame || job->stood || core->programs[job->program_slot].closed;

        if (skip) {
            job->skipped = true;
            job->saw_fault = true;
            fault_value = job->value;
            core->in_flight_slot = -1;
            retire_job(core, slot);
            skipped = true;
        } else {
            job->stood = true;
            job->work_done = 0u;
            job->finished = false;
            core->in_flight_slot = -1;
            replayed = true;
        }
    }
    core->no_progress_ticks = 0u;
    core->failure_notified = false;
    core->hung_flag = false;
    core->made_progress = false;
    if (out != NULL) {
        out->skipped_culprit = skipped;
        out->replayed = replayed;
        out->fault_value = fault_value;
    }
    return SM8150_GPU_OK;
}

bool sm8150_gpu_core_ring_busy(const struct sm8150_gpu_core *core)
{
    return core != NULL && core->initialized && core->in_flight_slot >= 0;
}

bool sm8150_gpu_core_ring_finished(const struct sm8150_gpu_core *core)
{
    return core != NULL && core->initialized && core->in_flight_slot >= 0 &&
           core->jobs[core->in_flight_slot].finished;
}

bool sm8150_gpu_core_hung(const struct sm8150_gpu_core *core)
{
    return core != NULL && core->initialized && core->hung_flag;
}

uint32_t sm8150_gpu_core_ring_failures(const struct sm8150_gpu_core *core)
{
    return core != NULL && core->initialized ? core->ring_failures_count : 0u;
}

enum sm8150_gpu_result sm8150_gpu_core_queue_status(
    const struct sm8150_gpu_core *core,
    struct sm8150_gpu_handle queue,
    struct sm8150_gpu_queue_status *out)
{
    int32_t slot;

    if (core == NULL || out == NULL) {
        return SM8150_GPU_ERR_INVALID_ARGUMENT;
    }
    if (!core->initialized) {
        return SM8150_GPU_ERR_WRONG_STATE;
    }
    slot = queue_slot_for(core, queue);
    if (slot < 0) {
        return SM8150_GPU_ERR_INVALID_HANDLE;
    }
    out->submitted = core->queues[slot].submitted;
    out->reached = core->queues[slot].reached;
    out->fault_value = core->queues[slot].fault_value;
    return SM8150_GPU_OK;
}

enum sm8150_gpu_result sm8150_gpu_core_event_value(const struct sm8150_gpu_core *core,
                                                   struct sm8150_gpu_handle event,
                                                   uint64_t *out)
{
    int32_t slot;

    if (core == NULL || out == NULL) {
        return SM8150_GPU_ERR_INVALID_ARGUMENT;
    }
    if (!core->initialized) {
        return SM8150_GPU_ERR_WRONG_STATE;
    }
    slot = event_slot_for(core, event);
    if (slot < 0) {
        return SM8150_GPU_ERR_INVALID_HANDLE;
    }
    *out = core->events[slot].value;
    return SM8150_GPU_OK;
}

uint32_t sm8150_gpu_core_live_programs(const struct sm8150_gpu_core *core)
{
    return core != NULL && core->initialized ? core->live_programs_count : 0u;
}

uint32_t sm8150_gpu_core_live_queues(const struct sm8150_gpu_core *core)
{
    return core != NULL && core->initialized ? core->live_queues_count : 0u;
}

uint32_t sm8150_gpu_core_live_events(const struct sm8150_gpu_core *core)
{
    return core != NULL && core->initialized ? core->live_events_count : 0u;
}

uint32_t sm8150_gpu_core_live_jobs(const struct sm8150_gpu_core *core)
{
    return core != NULL && core->initialized ? core->live_jobs_count : 0u;
}

uint32_t sm8150_gpu_core_live_objects(const struct sm8150_gpu_core *core)
{
    if (core == NULL || !core->initialized) {
        return 0u;
    }
    return core->live_programs_count + core->live_queues_count +
           core->live_events_count + core->live_jobs_count;
}
