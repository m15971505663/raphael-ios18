/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host contract tests for drivers/soc/sm8150/gpu-core/src/sm8150_gpu_core.c.
 *
 * Named checks map to source mutations in tests/test_gpu_core_module.py:
 *   desktop_job_boundary_priority: render-server (Desktop) priority removed
 *     or a running job preempted mid-job;
 *   wait_blocks_until_event_reached: event wait gate removed;
 *   queue_reached_blocks_later_same_queue_job: queue predecessor reached gate
 *     removed;
 *   fairness_least_served_program: least-served program fairness removed;
 *   queue_round_robin_at_boundary: queue served_seq round-robin removed;
 *   tick_reports_hang_once_at_threshold: hang_ticks threshold or single
 *     notification removed;
 *   recover_skips_closed_program_job: closed program skip removed;
 *   recover_stood_skipped_second_time: stood second-recovery skip removed.
 */
#include "sm8150_gpu_core.h"

#include <stdio.h>

static int g_failures = 0;
static int g_checks = 0;

#define EXPECT_NAMED(name, condition)                                  \
    do {                                                               \
        ++g_checks;                                                    \
        if (!(condition)) {                                            \
            ++g_failures;                                              \
            fprintf(stderr, "FAIL %s\n", (name));                      \
        }                                                              \
    } while (0)

static struct sm8150_gpu_config make_config(uint32_t max_jobs,
                                            uint32_t max_programs,
                                            uint32_t max_queues,
                                            uint32_t max_events,
                                            uint32_t hang_ticks)
{
    struct sm8150_gpu_config config;

    config.version = SM8150_GPU_CORE_VERSION;
    config.struct_size = (uint32_t)sizeof(config);
    config.max_jobs = max_jobs;
    config.max_programs = max_programs;
    config.max_queues = max_queues;
    config.max_events = max_events;
    config.hang_ticks = hang_ticks;
    return config;
}

static struct sm8150_gpu_config default_config(void)
{
    return make_config(64u, 8u, 16u, 16u, 2u);
}

static struct sm8150_gpu_job_desc make_job(struct sm8150_gpu_handle queue,
                                           uint32_t work_units)
{
    struct sm8150_gpu_job_desc job;
    uint32_t index;

    job.version = SM8150_GPU_CORE_VERSION;
    job.struct_size = (uint32_t)sizeof(job);
    job.queue = queue;
    job.work_units = work_units;
    job.wait_count = 0u;
    for (index = 0u; index < SM8150_GPU_CORE_MAX_WAITS; index++) {
        job.waits[index].event.index = 0u;
        job.waits[index].event.generation = 0u;
        job.waits[index].value = 0u;
    }
    job.signal_count = 0u;
    for (index = 0u; index < SM8150_GPU_CORE_MAX_SIGNALS; index++) {
        job.signals[index].event.index = 0u;
        job.signals[index].event.generation = 0u;
        job.signals[index].value = 0u;
    }
    return job;
}

static bool probe_from_flag(void *ctx)
{
    const bool *flag = (const bool *)ctx;
    return *flag;
}

static void test_abi_config_and_handles(void)
{
    struct sm8150_gpu_core core = {0};
    struct sm8150_gpu_abi_info abi;
    struct sm8150_gpu_config config;
    struct sm8150_gpu_handle program = {0u, 0u};
    struct sm8150_gpu_handle other = {0u, 0u};
    struct sm8150_gpu_handle third = {0u, 0u};
    struct sm8150_gpu_handle queue = {0u, 0u};
    struct sm8150_gpu_handle queue2 = {0u, 0u};
    struct sm8150_gpu_handle queue3 = {0u, 0u};
    struct sm8150_gpu_handle event = {0u, 0u};
    struct sm8150_gpu_handle event2 = {0u, 0u};
    struct sm8150_gpu_handle event3 = {0u, 0u};
    struct sm8150_gpu_handle invalid = {0u, 0u};
    struct sm8150_gpu_handle out = {0u, 0u};
    struct sm8150_gpu_queue_status status;
    uint64_t value = 0u;

    EXPECT_NAMED("abi_probe_null_rejected",
                 sm8150_gpu_abi_probe(NULL) == SM8150_GPU_ERR_INVALID_ARGUMENT);
    EXPECT_NAMED("abi_probe_versions",
                 sm8150_gpu_abi_probe(&abi) == SM8150_GPU_OK &&
                     abi.magic == SM8150_GPU_ABI_MAGIC &&
                     abi.abi_version == SM8150_GPU_ABI_VERSION &&
                     abi.struct_size == (uint32_t)sizeof(struct sm8150_gpu_abi_info) &&
                     abi.core_version == SM8150_GPU_CORE_VERSION);

    config = default_config();
    config.version = SM8150_GPU_CORE_VERSION + 1u;
    EXPECT_NAMED("config_version_mismatch_rejected",
                 sm8150_gpu_core_init(&core, &config) == SM8150_GPU_ERR_BAD_CONFIG_VERSION);
    config = default_config();
    config.struct_size = (uint32_t)(sizeof(config) - 1u);
    EXPECT_NAMED("config_size_mismatch_rejected",
                 sm8150_gpu_core_init(&core, &config) == SM8150_GPU_ERR_BAD_CONFIG_SIZE);
    config = default_config();
    config.max_jobs = 0u;
    EXPECT_NAMED("config_zero_capacity_rejected",
                 sm8150_gpu_core_init(&core, &config) == SM8150_GPU_ERR_INVALID_ARGUMENT);
    config = default_config();
    config.max_programs = SM8150_GPU_CORE_MAX_PROGRAMS_CAP + 1u;
    EXPECT_NAMED("config_oversize_programs_rejected",
                 sm8150_gpu_core_init(&core, &config) == SM8150_GPU_ERR_INVALID_ARGUMENT);
    config = default_config();
    config.max_queues = SM8150_GPU_CORE_MAX_QUEUES_CAP + 1u;
    EXPECT_NAMED("config_oversize_queues_rejected",
                 sm8150_gpu_core_init(&core, &config) == SM8150_GPU_ERR_INVALID_ARGUMENT);
    config = default_config();
    config.max_events = SM8150_GPU_CORE_MAX_EVENTS_CAP + 1u;
    EXPECT_NAMED("config_oversize_events_rejected",
                 sm8150_gpu_core_init(&core, &config) == SM8150_GPU_ERR_INVALID_ARGUMENT);
    config = default_config();
    config.max_jobs = SM8150_GPU_CORE_MAX_JOBS_CAP + 1u;
    EXPECT_NAMED("config_oversize_jobs_rejected",
                 sm8150_gpu_core_init(&core, &config) == SM8150_GPU_ERR_INVALID_ARGUMENT);
    config = default_config();
    config.hang_ticks = 0u;
    EXPECT_NAMED("config_zero_hang_ticks_rejected",
                 sm8150_gpu_core_init(&core, &config) == SM8150_GPU_ERR_INVALID_ARGUMENT);
    config = default_config();
    config.hang_ticks = SM8150_GPU_CORE_MAX_HANG_TICKS + 1u;
    EXPECT_NAMED("config_oversize_hang_ticks_rejected",
                 sm8150_gpu_core_init(&core, &config) == SM8150_GPU_ERR_INVALID_ARGUMENT);
    EXPECT_NAMED("failed_init_leaves_state_uninitialized",
                 !sm8150_gpu_core_initialized(&core) &&
                     sm8150_gpu_core_live_objects(&core) == 0u);
    EXPECT_NAMED("init_null_args_rejected",
                 sm8150_gpu_core_init(NULL, &config) == SM8150_GPU_ERR_INVALID_ARGUMENT &&
                     sm8150_gpu_core_init(&core, NULL) == SM8150_GPU_ERR_INVALID_ARGUMENT);

    config = default_config();
    EXPECT_NAMED("init_valid_config_ok",
                 sm8150_gpu_core_init(&core, &config) == SM8150_GPU_OK);
    EXPECT_NAMED("init_twice_rejected",
                 sm8150_gpu_core_init(&core, &config) == SM8150_GPU_ERR_WRONG_STATE);
    EXPECT_NAMED("initialized_flag", sm8150_gpu_core_initialized(&core));
    EXPECT_NAMED("null_out_arguments_rejected",
                 sm8150_gpu_core_open_program(&core, false, NULL) ==
                         SM8150_GPU_ERR_INVALID_ARGUMENT &&
                     sm8150_gpu_core_open_queue(&core, program, NULL) ==
                         SM8150_GPU_ERR_INVALID_ARGUMENT &&
                     sm8150_gpu_core_open_event(&core, 0u, NULL) ==
                         SM8150_GPU_ERR_INVALID_ARGUMENT &&
                     sm8150_gpu_core_queue_status(&core, queue, NULL) ==
                         SM8150_GPU_ERR_INVALID_ARGUMENT &&
                     sm8150_gpu_core_event_value(&core, event, NULL) ==
                         SM8150_GPU_ERR_INVALID_ARGUMENT);
    EXPECT_NAMED("set_probe_null_core_rejected",
                 sm8150_gpu_core_set_progress_probe(NULL, NULL, NULL) ==
                     SM8150_GPU_ERR_INVALID_ARGUMENT);

    EXPECT_NAMED("invalid_handle_rejected",
                 sm8150_gpu_core_open_queue(&core, invalid, &out) ==
                         SM8150_GPU_ERR_INVALID_HANDLE &&
                     sm8150_gpu_core_open_queue(
                         &core, (struct sm8150_gpu_handle){999u, 1u}, &out) ==
                         SM8150_GPU_ERR_INVALID_HANDLE &&
                     sm8150_gpu_core_queue_status(&core, invalid, &status) ==
                         SM8150_GPU_ERR_INVALID_HANDLE &&
                     sm8150_gpu_core_event_value(&core, invalid, &value) ==
                         SM8150_GPU_ERR_INVALID_HANDLE);

    EXPECT_NAMED("open_program_queue_event_ok",
                 sm8150_gpu_core_open_program(&core, false, &program) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_queue(&core, program, &queue) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_event(&core, 7u, &event) == SM8150_GPU_OK);
    EXPECT_NAMED("event_initial_value",
                 sm8150_gpu_core_event_value(&core, event, &value) == SM8150_GPU_OK &&
                     value == 7u);

    EXPECT_NAMED("close_program_rejects_repeat_and_stale_queue",
                 sm8150_gpu_core_open_program(&core, false, &other) == SM8150_GPU_OK &&
                     sm8150_gpu_core_close_program(&core, other) == SM8150_GPU_OK &&
                     sm8150_gpu_core_close_program(&core, other) ==
                         SM8150_GPU_ERR_INVALID_HANDLE &&
                     sm8150_gpu_core_open_queue(&core, other, &out) ==
                         SM8150_GPU_ERR_INVALID_HANDLE);
    EXPECT_NAMED("stale_program_handle_rejected",
                 sm8150_gpu_core_open_program(&core, false, &third) == SM8150_GPU_OK &&
                     third.index == other.index && third.generation != other.generation &&
                     sm8150_gpu_core_open_queue(&core, other, &out) ==
                         SM8150_GPU_ERR_INVALID_HANDLE);

    EXPECT_NAMED("released_event_handle_rejected_and_generation_bumped",
                 sm8150_gpu_core_open_event(&core, 0u, &event2) == SM8150_GPU_OK &&
                     sm8150_gpu_core_release_event(&core, event2) == SM8150_GPU_OK &&
                     sm8150_gpu_core_release_event(&core, event2) ==
                         SM8150_GPU_ERR_INVALID_HANDLE &&
                     sm8150_gpu_core_open_event(&core, 0u, &event3) == SM8150_GPU_OK &&
                     event3.index == event2.index &&
                     event3.generation != event2.generation &&
                     sm8150_gpu_core_signal_event(&core, event2, 1u) ==
                         SM8150_GPU_ERR_INVALID_HANDLE);
    EXPECT_NAMED("destroyed_queue_handle_rejected_and_generation_bumped",
                 sm8150_gpu_core_open_queue(&core, program, &queue2) == SM8150_GPU_OK &&
                     sm8150_gpu_core_destroy_queue(&core, queue2) == SM8150_GPU_OK &&
                     sm8150_gpu_core_destroy_queue(&core, queue2) ==
                         SM8150_GPU_ERR_INVALID_HANDLE &&
                     sm8150_gpu_core_open_queue(&core, program, &queue3) == SM8150_GPU_OK &&
                     queue3.index == queue2.index &&
                     queue3.generation != queue2.generation &&
                     sm8150_gpu_core_destroy_queue(&core, queue2) ==
                         SM8150_GPU_ERR_INVALID_HANDLE);

    EXPECT_NAMED("close_destroy_release_cleanup",
                 sm8150_gpu_core_close_program(&core, program) == SM8150_GPU_OK &&
                     sm8150_gpu_core_close_program(&core, program) ==
                         SM8150_GPU_ERR_INVALID_HANDLE &&
                     sm8150_gpu_core_destroy_queue(&core, queue) == SM8150_GPU_OK &&
                     sm8150_gpu_core_destroy_queue(&core, queue3) == SM8150_GPU_OK &&
                     sm8150_gpu_core_close_program(&core, third) == SM8150_GPU_OK &&
                     sm8150_gpu_core_release_event(&core, event) == SM8150_GPU_OK &&
                     sm8150_gpu_core_release_event(&core, event3) == SM8150_GPU_OK &&
                     sm8150_gpu_core_live_objects(&core) == 0u);
}

static void test_single_ring_queue_timeline(void)
{
    struct sm8150_gpu_core core = {0};
    struct sm8150_gpu_config config = default_config();
    struct sm8150_gpu_handle program = {0u, 0u};
    struct sm8150_gpu_handle queue = {0u, 0u};
    struct sm8150_gpu_handle event = {0u, 0u};
    struct sm8150_gpu_handle event2 = {0u, 0u};
    struct sm8150_gpu_job_desc job1;
    struct sm8150_gpu_job_desc job2;
    struct sm8150_gpu_queue_status status;
    uint64_t value1 = 0u;
    uint64_t value2 = 0u;
    uint64_t event1 = 99u;
    uint64_t event2_value = 99u;

    EXPECT_NAMED("timeline_setup",
                 sm8150_gpu_core_init(&core, &config) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_program(&core, false, &program) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_queue(&core, program, &queue) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_event(&core, 0u, &event) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_event(&core, 0u, &event2) == SM8150_GPU_OK);

    job1 = make_job(queue, 1u);
    job1.signal_count = 1u;
    job1.signals[0].event = event;
    job1.signals[0].value = 10u;
    job2 = make_job(queue, 1u);
    job2.signal_count = 1u;
    job2.signals[0].event = event2;
    job2.signals[0].value = 20u;
    EXPECT_NAMED("submit_two_jobs_same_queue_fifo_values",
                 sm8150_gpu_core_submit_job(&core, &job1, &value1) == SM8150_GPU_OK &&
                     value1 == 1u &&
                     sm8150_gpu_core_submit_job(&core, &job2, &value2) == SM8150_GPU_OK &&
                     value2 == 2u);
    EXPECT_NAMED("queue_counts_submitted_before_run",
                 sm8150_gpu_core_queue_status(&core, queue, &status) == SM8150_GPU_OK &&
                     status.submitted == 2u && status.reached == 0u &&
                     status.fault_value == 0u);

    EXPECT_NAMED("retire_only_on_interrupt_and_signal_deferred",
                 sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_JOB_FINISHED &&
                     sm8150_gpu_core_ring_finished(&core) &&
                     sm8150_gpu_core_queue_status(&core, queue, &status) == SM8150_GPU_OK &&
                     status.reached == 0u &&
                     sm8150_gpu_core_event_value(&core, event, &event1) == SM8150_GPU_OK &&
                     event1 == 0u);
    EXPECT_NAMED("interrupt_retires_finished_job",
                 sm8150_gpu_core_interrupt(&core) == SM8150_GPU_OK &&
                     sm8150_gpu_core_interrupt(&core) == SM8150_GPU_ERR_WRONG_STATE &&
                     !sm8150_gpu_core_ring_busy(&core) &&
                     sm8150_gpu_core_queue_status(&core, queue, &status) == SM8150_GPU_OK &&
                     status.reached == 1u && status.fault_value == 0u &&
                     sm8150_gpu_core_event_value(&core, event, &event1) == SM8150_GPU_OK &&
                     event1 == 10u &&
                     sm8150_gpu_core_event_value(&core, event2, &event2_value) ==
                         SM8150_GPU_OK &&
                     event2_value == 0u);
    EXPECT_NAMED("second_job_fifo_and_signal",
                 sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_JOB_FINISHED &&
                     sm8150_gpu_core_interrupt(&core) == SM8150_GPU_OK &&
                     sm8150_gpu_core_queue_status(&core, queue, &status) == SM8150_GPU_OK &&
                     status.reached == 2u &&
                     sm8150_gpu_core_event_value(&core, event2, &event2_value) ==
                         SM8150_GPU_OK &&
                     event2_value == 20u);

    EXPECT_NAMED("event_never_goes_back",
                 sm8150_gpu_core_signal_event(&core, event2, 19u) ==
                         SM8150_GPU_ERR_EVENT_BACKWARDS &&
                     sm8150_gpu_core_event_value(&core, event2, &event2_value) ==
                         SM8150_GPU_OK &&
                     event2_value == 20u &&
                     sm8150_gpu_core_signal_event(&core, event2, 20u) == SM8150_GPU_OK &&
                     sm8150_gpu_core_signal_event(&core, event2, 21u) == SM8150_GPU_OK &&
                     sm8150_gpu_core_event_value(&core, event2, &event2_value) ==
                         SM8150_GPU_OK &&
                     event2_value == 21u);
    EXPECT_NAMED("released_event_handle_rejected",
                 sm8150_gpu_core_release_event(&core, event2) == SM8150_GPU_OK &&
                     sm8150_gpu_core_signal_event(&core, event2, 22u) ==
                         SM8150_GPU_ERR_INVALID_HANDLE &&
                     sm8150_gpu_core_event_value(&core, event2, &event2_value) ==
                         SM8150_GPU_ERR_INVALID_HANDLE);
    EXPECT_NAMED("timeline_cleanup",
                 sm8150_gpu_core_destroy_queue(&core, queue) == SM8150_GPU_OK &&
                     sm8150_gpu_core_close_program(&core, program) == SM8150_GPU_OK &&
                     sm8150_gpu_core_release_event(&core, event) == SM8150_GPU_OK &&
                     sm8150_gpu_core_live_objects(&core) == 0u);
}

static void test_interrupt_requires_finished_job(void)
{
    struct sm8150_gpu_core core = {0};
    struct sm8150_gpu_config config = default_config();
    struct sm8150_gpu_handle program = {0u, 0u};
    struct sm8150_gpu_handle queue = {0u, 0u};
    struct sm8150_gpu_job_desc job;

    EXPECT_NAMED("finished_setup",
                 sm8150_gpu_core_init(&core, &config) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_program(&core, false, &program) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_queue(&core, program, &queue) == SM8150_GPU_OK);
    EXPECT_NAMED("idle_step_and_interrupt_rejected",
                 sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_IDLE &&
                     sm8150_gpu_core_interrupt(&core) == SM8150_GPU_ERR_WRONG_STATE &&
                     !sm8150_gpu_core_ring_busy(&core));
    job = make_job(queue, 2u);
    EXPECT_NAMED("submit_two_unit_job",
                 sm8150_gpu_core_submit_job(&core, &job, NULL) == SM8150_GPU_OK &&
                     sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_PROGRESSED &&
                     sm8150_gpu_core_ring_busy(&core) &&
                     sm8150_gpu_core_interrupt(&core) == SM8150_GPU_ERR_WRONG_STATE);
    EXPECT_NAMED("interrupt_after_last_unit",
                 sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_JOB_FINISHED &&
                     sm8150_gpu_core_interrupt(&core) == SM8150_GPU_OK &&
                     !sm8150_gpu_core_ring_busy(&core));
    EXPECT_NAMED("finished_cleanup",
                 sm8150_gpu_core_destroy_queue(&core, queue) == SM8150_GPU_OK &&
                     sm8150_gpu_core_close_program(&core, program) == SM8150_GPU_OK &&
                     sm8150_gpu_core_live_objects(&core) == 0u);
}

static void test_desktop_job_boundary_priority(void)
{
    struct sm8150_gpu_core core = {0};
    struct sm8150_gpu_config config = default_config();
    struct sm8150_gpu_handle desk = {0u, 0u};
    struct sm8150_gpu_handle desk_q = {0u, 0u};
    struct sm8150_gpu_handle app = {0u, 0u};
    struct sm8150_gpu_handle app_q = {0u, 0u};
    struct sm8150_gpu_handle app_next_q = {0u, 0u};
    struct sm8150_gpu_handle e_a = {0u, 0u};
    struct sm8150_gpu_handle e_a2 = {0u, 0u};
    struct sm8150_gpu_handle e_d = {0u, 0u};
    struct sm8150_gpu_job_desc warmup;
    struct sm8150_gpu_job_desc long_app;
    struct sm8150_gpu_job_desc next_app;
    struct sm8150_gpu_job_desc desk_job;
    uint64_t ed = 99u;
    uint64_t ea2 = 99u;
    uint32_t index;
    bool warmup_ok = true;
    enum sm8150_gpu_step_result r;
    enum sm8150_gpu_step_result after;

    EXPECT_NAMED("desktop_setup",
                 sm8150_gpu_core_init(&core, &config) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_program(&core, true, &desk) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_queue(&core, desk, &desk_q) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_program(&core, false, &app) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_queue(&core, app, &app_q) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_queue(&core, app, &app_next_q) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_event(&core, 0u, &e_a) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_event(&core, 0u, &e_a2) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_event(&core, 0u, &e_d) == SM8150_GPU_OK);

    warmup = make_job(desk_q, 5u);
    EXPECT_NAMED("desktop_warmup_submit",
                 sm8150_gpu_core_submit_job(&core, &warmup, NULL) == SM8150_GPU_OK);
    for (index = 0u; index < 4u; index++) {
        warmup_ok = warmup_ok &&
                    sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_PROGRESSED;
    }
    EXPECT_NAMED("desktop_warmup_progress", warmup_ok);
    EXPECT_NAMED("desktop_warmup_finish",
                 sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_JOB_FINISHED &&
                     sm8150_gpu_core_interrupt(&core) == SM8150_GPU_OK);

    long_app = make_job(app_q, 2u);
    long_app.signal_count = 1u;
    long_app.signals[0].event = e_a;
    long_app.signals[0].value = 1u;
    next_app = make_job(app_next_q, 1u);
    next_app.signal_count = 1u;
    next_app.signals[0].event = e_a2;
    next_app.signals[0].value = 7u;
    EXPECT_NAMED("app_jobs_submit",
                 sm8150_gpu_core_submit_job(&core, &long_app, NULL) == SM8150_GPU_OK &&
                     sm8150_gpu_core_submit_job(&core, &next_app, NULL) == SM8150_GPU_OK);
    EXPECT_NAMED("app_job_starts",
                 sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_PROGRESSED);

    desk_job = make_job(desk_q, 1u);
    desk_job.signal_count = 1u;
    desk_job.signals[0].event = e_d;
    desk_job.signals[0].value = 5u;
    EXPECT_NAMED("desktop_job_submitted_while_app_running",
                 sm8150_gpu_core_submit_job(&core, &desk_job, NULL) == SM8150_GPU_OK);

    r = sm8150_gpu_core_step(&core);
    EXPECT_NAMED("desktop_job_boundary_priority",
                 r == SM8150_GPU_STEP_JOB_FINISHED &&
                     sm8150_gpu_core_event_value(&core, e_d, &ed) == SM8150_GPU_OK &&
                     ed == 0u);
    EXPECT_NAMED("app_interrupt_ok",
                 sm8150_gpu_core_interrupt(&core) == SM8150_GPU_OK);

    after = sm8150_gpu_core_step(&core);
    EXPECT_NAMED("desktop_next_job_finished",
                 after == SM8150_GPU_STEP_JOB_FINISHED);
    EXPECT_NAMED("desktop_job_boundary_priority",
                 sm8150_gpu_core_interrupt(&core) == SM8150_GPU_OK &&
                     sm8150_gpu_core_event_value(&core, e_d, &ed) == SM8150_GPU_OK &&
                     ed == 5u &&
                     sm8150_gpu_core_event_value(&core, e_a2, &ea2) == SM8150_GPU_OK &&
                     ea2 == 0u);
    EXPECT_NAMED("app_second_job_runs_after_desktop",
                 sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_JOB_FINISHED &&
                     sm8150_gpu_core_interrupt(&core) == SM8150_GPU_OK &&
                     sm8150_gpu_core_event_value(&core, e_a2, &ea2) == SM8150_GPU_OK &&
                     ea2 == 7u);
    EXPECT_NAMED("desktop_cleanup",
                 sm8150_gpu_core_destroy_queue(&core, app_q) == SM8150_GPU_OK &&
                     sm8150_gpu_core_destroy_queue(&core, app_next_q) == SM8150_GPU_OK &&
                     sm8150_gpu_core_destroy_queue(&core, desk_q) == SM8150_GPU_OK &&
                     sm8150_gpu_core_close_program(&core, app) == SM8150_GPU_OK &&
                     sm8150_gpu_core_close_program(&core, desk) == SM8150_GPU_OK &&
                     sm8150_gpu_core_release_event(&core, e_a) == SM8150_GPU_OK &&
                     sm8150_gpu_core_release_event(&core, e_a2) == SM8150_GPU_OK &&
                     sm8150_gpu_core_release_event(&core, e_d) == SM8150_GPU_OK &&
                     sm8150_gpu_core_live_objects(&core) == 0u);
}

static void test_fairness_and_queue_round_robin(void)
{
    struct sm8150_gpu_core core = {0};
    struct sm8150_gpu_config config = default_config();
    struct sm8150_gpu_handle p1 = {0u, 0u};
    struct sm8150_gpu_handle p2 = {0u, 0u};
    struct sm8150_gpu_handle p3 = {0u, 0u};
    struct sm8150_gpu_handle q1a = {0u, 0u};
    struct sm8150_gpu_handle q1b = {0u, 0u};
    struct sm8150_gpu_handle q2 = {0u, 0u};
    struct sm8150_gpu_handle q3a = {0u, 0u};
    struct sm8150_gpu_handle q3b = {0u, 0u};
    struct sm8150_gpu_handle e_a = {0u, 0u};
    struct sm8150_gpu_handle e_b = {0u, 0u};
    struct sm8150_gpu_handle e_c = {0u, 0u};
    struct sm8150_gpu_handle e1 = {0u, 0u};
    struct sm8150_gpu_handle e2 = {0u, 0u};
    struct sm8150_gpu_handle e3 = {0u, 0u};
    struct sm8150_gpu_job_desc a;
    struct sm8150_gpu_job_desc b;
    struct sm8150_gpu_job_desc c;
    struct sm8150_gpu_job_desc r1;
    struct sm8150_gpu_job_desc r2;
    struct sm8150_gpu_job_desc r3;
    uint64_t ea = 0u;
    uint64_t eb = 0u;
    uint64_t ec = 0u;
    uint64_t v1 = 0u;
    uint64_t v2 = 0u;
    uint64_t v3 = 0u;

    EXPECT_NAMED("fairness_setup",
                 sm8150_gpu_core_init(&core, &config) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_program(&core, false, &p1) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_program(&core, false, &p2) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_queue(&core, p1, &q1a) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_queue(&core, p1, &q1b) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_queue(&core, p2, &q2) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_event(&core, 0u, &e_a) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_event(&core, 0u, &e_b) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_event(&core, 0u, &e_c) == SM8150_GPU_OK);
    a = make_job(q1a, 1u);
    a.signal_count = 1u;
    a.signals[0].event = e_a;
    a.signals[0].value = 1u;
    b = make_job(q1b, 1u);
    b.signal_count = 1u;
    b.signals[0].event = e_b;
    b.signals[0].value = 1u;
    c = make_job(q2, 1u);
    c.signal_count = 1u;
    c.signals[0].event = e_c;
    c.signals[0].value = 1u;
    EXPECT_NAMED("fairness_submit",
                 sm8150_gpu_core_submit_job(&core, &a, NULL) == SM8150_GPU_OK &&
                     sm8150_gpu_core_submit_job(&core, &b, NULL) == SM8150_GPU_OK &&
                     sm8150_gpu_core_submit_job(&core, &c, NULL) == SM8150_GPU_OK);
    EXPECT_NAMED("fairness_first_arrival_ran",
                 sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_JOB_FINISHED &&
                     sm8150_gpu_core_interrupt(&core) == SM8150_GPU_OK &&
                     sm8150_gpu_core_event_value(&core, e_a, &ea) == SM8150_GPU_OK &&
                     ea == 1u);
    EXPECT_NAMED("fairness_least_served_program",
                 sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_JOB_FINISHED &&
                     sm8150_gpu_core_interrupt(&core) == SM8150_GPU_OK &&
                     sm8150_gpu_core_event_value(&core, e_c, &ec) == SM8150_GPU_OK &&
                     ec == 1u &&
                     sm8150_gpu_core_event_value(&core, e_b, &eb) == SM8150_GPU_OK &&
                     eb == 0u);
    EXPECT_NAMED("fairness_remaining_job",
                 sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_JOB_FINISHED &&
                     sm8150_gpu_core_interrupt(&core) == SM8150_GPU_OK &&
                     sm8150_gpu_core_event_value(&core, e_b, &eb) == SM8150_GPU_OK &&
                     eb == 1u);
    EXPECT_NAMED("fairness_cleanup",
                 sm8150_gpu_core_destroy_queue(&core, q1a) == SM8150_GPU_OK &&
                     sm8150_gpu_core_destroy_queue(&core, q1b) == SM8150_GPU_OK &&
                     sm8150_gpu_core_destroy_queue(&core, q2) == SM8150_GPU_OK &&
                     sm8150_gpu_core_close_program(&core, p1) == SM8150_GPU_OK &&
                     sm8150_gpu_core_close_program(&core, p2) == SM8150_GPU_OK &&
                     sm8150_gpu_core_release_event(&core, e_a) == SM8150_GPU_OK &&
                     sm8150_gpu_core_release_event(&core, e_b) == SM8150_GPU_OK &&
                     sm8150_gpu_core_release_event(&core, e_c) == SM8150_GPU_OK &&
                     sm8150_gpu_core_live_objects(&core) == 0u);

    EXPECT_NAMED("round_robin_setup",
                 sm8150_gpu_core_open_program(&core, false, &p3) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_queue(&core, p3, &q3a) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_queue(&core, p3, &q3b) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_event(&core, 0u, &e1) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_event(&core, 0u, &e2) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_event(&core, 0u, &e3) == SM8150_GPU_OK);
    r1 = make_job(q3a, 1u);
    r1.signal_count = 1u;
    r1.signals[0].event = e1;
    r1.signals[0].value = 1u;
    r2 = make_job(q3b, 1u);
    r2.signal_count = 1u;
    r2.signals[0].event = e2;
    r2.signals[0].value = 1u;
    r3 = make_job(q3a, 1u);
    r3.signal_count = 1u;
    r3.signals[0].event = e3;
    r3.signals[0].value = 1u;
    /* r3 (q3a) is submitted before r2 (q3b) so arrival order prefers r3 at
     * the next boundary; only queue served_seq round-robin picks r2 first. */
    EXPECT_NAMED("round_robin_submit",
                 sm8150_gpu_core_submit_job(&core, &r1, NULL) == SM8150_GPU_OK &&
                     sm8150_gpu_core_submit_job(&core, &r3, NULL) == SM8150_GPU_OK &&
                     sm8150_gpu_core_submit_job(&core, &r2, NULL) == SM8150_GPU_OK);
    EXPECT_NAMED("round_robin_first",
                 sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_JOB_FINISHED &&
                     sm8150_gpu_core_interrupt(&core) == SM8150_GPU_OK &&
                     sm8150_gpu_core_event_value(&core, e1, &v1) == SM8150_GPU_OK &&
                     v1 == 1u);
    EXPECT_NAMED("queue_round_robin_at_boundary",
                 sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_JOB_FINISHED &&
                     sm8150_gpu_core_interrupt(&core) == SM8150_GPU_OK &&
                     sm8150_gpu_core_event_value(&core, e2, &v2) == SM8150_GPU_OK &&
                     v2 == 1u &&
                     sm8150_gpu_core_event_value(&core, e3, &v3) == SM8150_GPU_OK &&
                     v3 == 0u);
    EXPECT_NAMED("round_robin_third",
                 sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_JOB_FINISHED &&
                     sm8150_gpu_core_interrupt(&core) == SM8150_GPU_OK &&
                     sm8150_gpu_core_event_value(&core, e3, &v3) == SM8150_GPU_OK &&
                     v3 == 1u);
    EXPECT_NAMED("round_robin_cleanup",
                 sm8150_gpu_core_destroy_queue(&core, q3a) == SM8150_GPU_OK &&
                     sm8150_gpu_core_destroy_queue(&core, q3b) == SM8150_GPU_OK &&
                     sm8150_gpu_core_close_program(&core, p3) == SM8150_GPU_OK &&
                     sm8150_gpu_core_release_event(&core, e1) == SM8150_GPU_OK &&
                     sm8150_gpu_core_release_event(&core, e2) == SM8150_GPU_OK &&
                     sm8150_gpu_core_release_event(&core, e3) == SM8150_GPU_OK &&
                     sm8150_gpu_core_live_objects(&core) == 0u);
}

static void test_wait_gate(void)
{
    struct sm8150_gpu_core core = {0};
    struct sm8150_gpu_config config = default_config();
    struct sm8150_gpu_handle p = {0u, 0u};
    struct sm8150_gpu_handle q_wait = {0u, 0u};
    struct sm8150_gpu_handle q_other = {0u, 0u};
    struct sm8150_gpu_handle gate = {0u, 0u};
    struct sm8150_gpu_handle done = {0u, 0u};
    struct sm8150_gpu_handle blocked = {0u, 0u};
    struct sm8150_gpu_job_desc waits;
    struct sm8150_gpu_job_desc releases;
    struct sm8150_gpu_job_desc other;
    struct sm8150_gpu_job_desc waits_again;
    struct sm8150_gpu_job_desc other2;
    enum sm8150_gpu_step_result first;
    enum sm8150_gpu_step_result second;
    enum sm8150_gpu_step_result third;
    enum sm8150_gpu_step_result fourth;
    uint64_t gate_value = 0u;
    uint64_t done_value = 0u;
    uint64_t blocked_value = 0u;

    EXPECT_NAMED("wait_setup",
                 sm8150_gpu_core_init(&core, &config) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_program(&core, false, &p) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_queue(&core, p, &q_wait) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_queue(&core, p, &q_other) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_event(&core, 0u, &gate) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_event(&core, 0u, &done) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_event(&core, 0u, &blocked) == SM8150_GPU_OK);

    waits = make_job(q_wait, 2u);
    waits.wait_count = 1u;
    waits.waits[0].event = gate;
    waits.waits[0].value = 3u;
    waits.signal_count = 1u;
    waits.signals[0].event = done;
    waits.signals[0].value = 1u;
    releases = make_job(q_other, 1u);
    releases.signal_count = 1u;
    releases.signals[0].event = gate;
    releases.signals[0].value = 3u;
    other = make_job(q_other, 1u);
    other.signal_count = 1u;
    other.signals[0].event = blocked;
    other.signals[0].value = 1u;

    EXPECT_NAMED("wait_jobs_submit",
                 sm8150_gpu_core_submit_job(&core, &waits, NULL) == SM8150_GPU_OK &&
                     sm8150_gpu_core_submit_job(&core, &other, NULL) == SM8150_GPU_OK &&
                     sm8150_gpu_core_submit_job(&core, &releases, NULL) == SM8150_GPU_OK);
    first = sm8150_gpu_core_step(&core);
    EXPECT_NAMED("wait_blocks_until_event_reached",
                 first == SM8150_GPU_STEP_JOB_FINISHED &&
                     sm8150_gpu_core_interrupt(&core) == SM8150_GPU_OK &&
                     sm8150_gpu_core_event_value(&core, gate, &gate_value) == SM8150_GPU_OK &&
                     gate_value == 0u &&
                     sm8150_gpu_core_event_value(&core, done, &done_value) == SM8150_GPU_OK &&
                     done_value == 0u);
    EXPECT_NAMED("wait_other_ready_job_runs",
                 sm8150_gpu_core_event_value(&core, blocked, &blocked_value) == SM8150_GPU_OK &&
                     blocked_value == 1u);
    second = sm8150_gpu_core_step(&core);
    EXPECT_NAMED("wait_release_signaled_gate",
                 second == SM8150_GPU_STEP_JOB_FINISHED &&
                     sm8150_gpu_core_interrupt(&core) == SM8150_GPU_OK &&
                     sm8150_gpu_core_event_value(&core, gate, &gate_value) == SM8150_GPU_OK &&
                     gate_value == 3u &&
                     sm8150_gpu_core_event_value(&core, done, &done_value) == SM8150_GPU_OK &&
                     done_value == 0u);
    third = sm8150_gpu_core_step(&core);
    EXPECT_NAMED("wait_job_starts_after_gate",
                 third == SM8150_GPU_STEP_PROGRESSED &&
                     sm8150_gpu_core_event_value(&core, done, &done_value) == SM8150_GPU_OK &&
                     done_value == 0u);
    fourth = sm8150_gpu_core_step(&core);
    EXPECT_NAMED("wait_job_completes",
                 fourth == SM8150_GPU_STEP_JOB_FINISHED &&
                     sm8150_gpu_core_interrupt(&core) == SM8150_GPU_OK &&
                     sm8150_gpu_core_event_value(&core, done, &done_value) == SM8150_GPU_OK &&
                     done_value == 1u);

    waits_again = make_job(q_wait, 1u);
    waits_again.wait_count = 1u;
    waits_again.waits[0].event = gate;
    waits_again.waits[0].value = 10u;
    other2 = make_job(q_other, 1u);
    other2.signal_count = 1u;
    other2.signals[0].event = blocked;
    other2.signals[0].value = 2u;
    EXPECT_NAMED("wait_still_blocked_submit",
                 sm8150_gpu_core_submit_job(&core, &waits_again, NULL) == SM8150_GPU_OK &&
                     sm8150_gpu_core_submit_job(&core, &other2, NULL) == SM8150_GPU_OK);
    EXPECT_NAMED("wait_other_job_runs_again",
                 sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_JOB_FINISHED &&
                     sm8150_gpu_core_interrupt(&core) == SM8150_GPU_OK &&
                     sm8150_gpu_core_event_value(&core, blocked, &blocked_value) ==
                         SM8150_GPU_OK &&
                     blocked_value == 2u && !sm8150_gpu_core_ring_busy(&core));
    EXPECT_NAMED("wait_still_blocked_not_runnable",
                 sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_IDLE &&
                     sm8150_gpu_core_destroy_queue(&core, q_wait) == SM8150_GPU_ERR_BUSY);
    EXPECT_NAMED("wait_cleanup",
                 sm8150_gpu_core_signal_event(&core, gate, 10u) == SM8150_GPU_OK &&
                     sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_JOB_FINISHED &&
                     sm8150_gpu_core_interrupt(&core) == SM8150_GPU_OK &&
                     sm8150_gpu_core_destroy_queue(&core, q_wait) == SM8150_GPU_OK &&
                     sm8150_gpu_core_destroy_queue(&core, q_other) == SM8150_GPU_OK &&
                     sm8150_gpu_core_close_program(&core, p) == SM8150_GPU_OK &&
                     sm8150_gpu_core_release_event(&core, gate) == SM8150_GPU_OK &&
                     sm8150_gpu_core_release_event(&core, done) == SM8150_GPU_OK &&
                     sm8150_gpu_core_release_event(&core, blocked) == SM8150_GPU_OK &&
                     sm8150_gpu_core_live_objects(&core) == 0u);
}

static void test_queue_reached_dependency_gate(void)
{
    struct sm8150_gpu_core core = {0};
    struct sm8150_gpu_config config = default_config();
    struct sm8150_gpu_handle p = {0u, 0u};
    struct sm8150_gpu_handle q = {0u, 0u};
    struct sm8150_gpu_handle gate = {0u, 0u};
    struct sm8150_gpu_handle j1_done = {0u, 0u};
    struct sm8150_gpu_handle j2_done = {0u, 0u};
    struct sm8150_gpu_job_desc j1;
    struct sm8150_gpu_job_desc j2;
    struct sm8150_gpu_queue_status status;
    uint64_t v1 = 0u;
    uint64_t v2 = 0u;
    uint64_t j2_value = 99u;

    EXPECT_NAMED("queue_gate_setup",
                 sm8150_gpu_core_init(&core, &config) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_program(&core, false, &p) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_queue(&core, p, &q) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_event(&core, 0u, &gate) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_event(&core, 0u, &j1_done) == SM8150_GPU_OK &&
                     sm8150_gpu_core_open_event(&core, 0u, &j2_done) == SM8150_GPU_OK);

    j1 = make_job(q, 1u);
    j1.wait_count = 1u;
    j1.waits[0].event = gate;
    j1.waits[0].value = 1u;
    j1.signal_count = 1u;
    j1.signals[0].event = j1_done;
    j1.signals[0].value = 1u;
    j2 = make_job(q, 1u);
    j2.signal_count = 1u;
    j2.signals[0].event = j2_done;
    j2.signals[0].value = 1u;
    EXPECT_NAMED("queue_gate_submit_two",
                 sm8150_gpu_core_submit_job(&core, &j1, &v1) == SM8150_GPU_OK &&
                     v1 == 1u &&
                     sm8150_gpu_core_submit_job(&core, &j2, &v2) == SM8150_GPU_OK &&
                     v2 == 2u);
    EXPECT_NAMED("queue_reached_blocks_later_same_queue_job",
                 sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_IDLE &&
                     !sm8150_gpu_core_ring_busy(&core) &&
                     sm8150_gpu_core_event_value(&core, j2_done, &j2_value) == SM8150_GPU_OK &&
                     j2_value == 0u);
    EXPECT_NAMED("queue_gate_predecessor_first",
                 sm8150_gpu_core_signal_event(&core, gate, 1u) == SM8150_GPU_OK &&
                     sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_JOB_FINISHED &&
                     sm8150_gpu_core_interrupt(&core) == SM8150_GPU_OK &&
                     sm8150_gpu_core_queue_status(&core, q, &status) == SM8150_GPU_OK &&
                     status.reached == 1u &&
                     sm8150_gpu_core_event_value(&core, j2_done, &j2_value) == SM8150_GPU_OK &&
                     j2_value == 0u);
    EXPECT_NAMED("queue_gate_successor_after_predecessor",
                 sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_JOB_FINISHED &&
                     sm8150_gpu_core_interrupt(&core) == SM8150_GPU_OK &&
                     sm8150_gpu_core_queue_status(&core, q, &status) == SM8150_GPU_OK &&
                     status.reached == 2u &&
                     sm8150_gpu_core_event_value(&core, j2_done, &j2_value) == SM8150_GPU_OK &&
                     j2_value == 1u);
    EXPECT_NAMED("queue_gate_cleanup",
                 sm8150_gpu_core_destroy_queue(&core, q) == SM8150_GPU_OK &&
                     sm8150_gpu_core_close_program(&core, p) == SM8150_GPU_OK &&
                     sm8150_gpu_core_release_event(&core, gate) == SM8150_GPU_OK &&
                     sm8150_gpu_core_release_event(&core, j1_done) == SM8150_GPU_OK &&
                     sm8150_gpu_core_release_event(&core, j2_done) == SM8150_GPU_OK &&
                     sm8150_gpu_core_live_objects(&core) == 0u);
}

static void test_tick_hang(void)
{
    {
        struct sm8150_gpu_core core = {0};
        struct sm8150_gpu_config config = make_config(64u, 8u, 16u, 16u, 2u);
        struct sm8150_gpu_handle p = {0u, 0u};
        struct sm8150_gpu_handle q = {0u, 0u};
        struct sm8150_gpu_job_desc job = make_job(q, 10u);
        struct sm8150_gpu_recover_result rr;
        rr.skipped_culprit = false;
        rr.replayed = false;
        rr.fault_value = 0u;

        EXPECT_NAMED("tick_setup",
                     sm8150_gpu_core_init(&core, &config) == SM8150_GPU_OK &&
                         sm8150_gpu_core_open_program(&core, false, &p) == SM8150_GPU_OK &&
                         sm8150_gpu_core_open_queue(&core, p, &q) == SM8150_GPU_OK);
        job = make_job(q, 10u);
        EXPECT_NAMED("tick_job_submit",
                     sm8150_gpu_core_submit_job(&core, &job, NULL) == SM8150_GPU_OK &&
                         sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_PROGRESSED);
        EXPECT_NAMED("tick_reports_hang_once_at_threshold",
                     sm8150_gpu_core_tick(&core) &&
                         sm8150_gpu_core_tick(&core) &&
                         !sm8150_gpu_core_tick(&core) &&
                         sm8150_gpu_core_ring_failures(&core) == 1u &&
                         sm8150_gpu_core_hung(&core) &&
                         sm8150_gpu_core_ring_busy(&core) &&
                         sm8150_gpu_core_tick(&core) &&
                         sm8150_gpu_core_ring_failures(&core) == 1u);
        EXPECT_NAMED("tick_hang_recover",
                     sm8150_gpu_core_recover(&core, true, &rr) == SM8150_GPU_OK &&
                         rr.skipped_culprit && !rr.replayed &&
                         !sm8150_gpu_core_hung(&core) &&
                         !sm8150_gpu_core_ring_busy(&core));
        EXPECT_NAMED("tick_cleanup",
                     sm8150_gpu_core_destroy_queue(&core, q) == SM8150_GPU_OK &&
                         sm8150_gpu_core_close_program(&core, p) == SM8150_GPU_OK &&
                         sm8150_gpu_core_live_objects(&core) == 0u);
    }
    {
        struct sm8150_gpu_core core = {0};
        struct sm8150_gpu_config config = make_config(64u, 8u, 16u, 16u, 3u);
        struct sm8150_gpu_handle p = {0u, 0u};
        struct sm8150_gpu_handle q = {0u, 0u};
        struct sm8150_gpu_job_desc job;
        struct sm8150_gpu_recover_result rr;
        bool probe = false;

        EXPECT_NAMED("tick_custom_setup",
                     sm8150_gpu_core_init(&core, &config) == SM8150_GPU_OK &&
                         sm8150_gpu_core_open_program(&core, false, &p) == SM8150_GPU_OK &&
                         sm8150_gpu_core_open_queue(&core, p, &q) == SM8150_GPU_OK);
        job = make_job(q, 5u);
        EXPECT_NAMED("tick_custom_submit",
                     sm8150_gpu_core_submit_job(&core, &job, NULL) == SM8150_GPU_OK &&
                         sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_PROGRESSED &&
                         sm8150_gpu_core_set_progress_probe(
                             &core, probe_from_flag, &probe) == SM8150_GPU_OK);
        EXPECT_NAMED("tick_custom_probe_threshold_and_reset",
                     sm8150_gpu_core_tick(&core) &&
                         sm8150_gpu_core_tick(&core) &&
                         !sm8150_gpu_core_tick(&core) &&
                         sm8150_gpu_core_ring_failures(&core) == 1u &&
                         sm8150_gpu_core_tick(&core) &&
                         sm8150_gpu_core_ring_failures(&core) == 1u);
        probe = true;
        EXPECT_NAMED("tick_custom_probe_progress_resets",
                     sm8150_gpu_core_tick(&core) &&
                         sm8150_gpu_core_ring_failures(&core) == 1u &&
                         !sm8150_gpu_core_hung(&core));
        probe = false;
        EXPECT_NAMED("tick_custom_probe_second_hang",
                     sm8150_gpu_core_tick(&core) &&
                         sm8150_gpu_core_tick(&core) &&
                         !sm8150_gpu_core_tick(&core) &&
                         sm8150_gpu_core_ring_failures(&core) == 2u);
        rr.skipped_culprit = false;
        rr.replayed = false;
        rr.fault_value = 0u;
        EXPECT_NAMED("tick_custom_cleanup",
                     sm8150_gpu_core_recover(&core, true, &rr) == SM8150_GPU_OK &&
                         sm8150_gpu_core_destroy_queue(&core, q) == SM8150_GPU_OK &&
                         sm8150_gpu_core_close_program(&core, p) == SM8150_GPU_OK &&
                         sm8150_gpu_core_live_objects(&core) == 0u);
    }
    {
        struct sm8150_gpu_core core = {0};
        struct sm8150_gpu_config config = make_config(64u, 8u, 16u, 16u, 2u);
        struct sm8150_gpu_handle p = {0u, 0u};
        struct sm8150_gpu_handle q = {0u, 0u};
        struct sm8150_gpu_job_desc job;
        bool healthy = true;
        uint32_t index;

        EXPECT_NAMED("tick_finite_setup",
                     sm8150_gpu_core_init(&core, &config) == SM8150_GPU_OK &&
                         sm8150_gpu_core_open_program(&core, false, &p) == SM8150_GPU_OK &&
                         sm8150_gpu_core_open_queue(&core, p, &q) == SM8150_GPU_OK);
        job = make_job(q, 4u);
        EXPECT_NAMED("tick_finite_submit",
                     sm8150_gpu_core_submit_job(&core, &job, NULL) == SM8150_GPU_OK);
        for (index = 0u; index < 3u; index++) {
            healthy = healthy &&
                      sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_PROGRESSED &&
                      sm8150_gpu_core_tick(&core);
        }
        healthy = healthy &&
                  sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_JOB_FINISHED &&
                  sm8150_gpu_core_tick(&core);
        EXPECT_NAMED("tick_finite_job_never_reports_hang",
                     healthy && sm8150_gpu_core_ring_failures(&core) == 0u &&
                         !sm8150_gpu_core_hung(&core) &&
                         sm8150_gpu_core_interrupt(&core) == SM8150_GPU_OK &&
                         sm8150_gpu_core_destroy_queue(&core, q) == SM8150_GPU_OK &&
                         sm8150_gpu_core_close_program(&core, p) == SM8150_GPU_OK &&
                         sm8150_gpu_core_live_objects(&core) == 0u);
    }
}

static void test_recover_rules(void)
{
    {
        struct sm8150_gpu_core core = {0};
        struct sm8150_gpu_config config = default_config();
        struct sm8150_gpu_handle p = {0u, 0u};
        struct sm8150_gpu_handle q = {0u, 0u};
        struct sm8150_gpu_handle e = {0u, 0u};
        struct sm8150_gpu_job_desc job;
        struct sm8150_gpu_job_desc job2;
        struct sm8150_gpu_recover_result rr;
        struct sm8150_gpu_queue_status status;
        uint64_t ev = 0u;

        EXPECT_NAMED("recover_replay_setup",
                     sm8150_gpu_core_init(&core, &config) == SM8150_GPU_OK &&
                         sm8150_gpu_core_open_program(&core, false, &p) == SM8150_GPU_OK &&
                         sm8150_gpu_core_open_queue(&core, p, &q) == SM8150_GPU_OK &&
                         sm8150_gpu_core_open_event(&core, 0u, &e) == SM8150_GPU_OK);
        job = make_job(q, 3u);
        job.signal_count = 1u;
        job.signals[0].event = e;
        job.signals[0].value = 9u;
        EXPECT_NAMED("recover_replay_submit",
                     sm8150_gpu_core_submit_job(&core, &job, NULL) == SM8150_GPU_OK &&
                         sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_PROGRESSED);
        rr.skipped_culprit = false;
        rr.replayed = false;
        rr.fault_value = 0u;
        EXPECT_NAMED("recover_replay_unblamed_job",
                     sm8150_gpu_core_recover(&core, false, &rr) == SM8150_GPU_OK &&
                         !rr.skipped_culprit && rr.replayed &&
                         !sm8150_gpu_core_ring_busy(&core));
        EXPECT_NAMED("recover_replay_queue_unchanged",
                     sm8150_gpu_core_queue_status(&core, q, &status) == SM8150_GPU_OK &&
                         status.reached == 0u && status.fault_value == 0u);
        EXPECT_NAMED("recover_replay_reruns_from_start",
                     sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_PROGRESSED &&
                         sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_PROGRESSED &&
                         sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_JOB_FINISHED &&
                         sm8150_gpu_core_interrupt(&core) == SM8150_GPU_OK &&
                         sm8150_gpu_core_event_value(&core, e, &ev) == SM8150_GPU_OK &&
                         ev == 9u);

        job2 = make_job(q, 5u);
        job2.signal_count = 1u;
        job2.signals[0].event = e;
        job2.signals[0].value = 10u;
        EXPECT_NAMED("recover_stood_submit",
                     sm8150_gpu_core_submit_job(&core, &job2, NULL) == SM8150_GPU_OK &&
                         sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_PROGRESSED &&
                         sm8150_gpu_core_recover(&core, false, &rr) == SM8150_GPU_OK &&
                         rr.replayed &&
                         sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_PROGRESSED);
        EXPECT_NAMED("recover_stood_skipped_second_time",
                     sm8150_gpu_core_recover(&core, false, &rr) == SM8150_GPU_OK &&
                         rr.skipped_culprit && !rr.replayed && rr.fault_value == 2u &&
                         sm8150_gpu_core_event_value(&core, e, &ev) == SM8150_GPU_OK &&
                         ev == 10u &&
                         sm8150_gpu_core_queue_status(&core, q, &status) == SM8150_GPU_OK &&
                         status.reached == 2u && status.fault_value == 2u &&
                         sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_IDLE);
        EXPECT_NAMED("recover_replay_cleanup",
                     sm8150_gpu_core_destroy_queue(&core, q) == SM8150_GPU_OK &&
                         sm8150_gpu_core_close_program(&core, p) == SM8150_GPU_OK &&
                         sm8150_gpu_core_release_event(&core, e) == SM8150_GPU_OK &&
                         sm8150_gpu_core_live_objects(&core) == 0u);
    }
    {
        struct sm8150_gpu_core core = {0};
        struct sm8150_gpu_config config = default_config();
        struct sm8150_gpu_handle p_bad = {0u, 0u};
        struct sm8150_gpu_handle q_bad = {0u, 0u};
        struct sm8150_gpu_handle p_good = {0u, 0u};
        struct sm8150_gpu_handle q_good = {0u, 0u};
        struct sm8150_gpu_handle done_bad = {0u, 0u};
        struct sm8150_gpu_handle done_good = {0u, 0u};
        struct sm8150_gpu_job_desc bad;
        struct sm8150_gpu_job_desc good;
        struct sm8150_gpu_recover_result rr;
        struct sm8150_gpu_queue_status status;
        uint64_t ev = 0u;

        EXPECT_NAMED("recover_blame_setup",
                     sm8150_gpu_core_init(&core, &config) == SM8150_GPU_OK &&
                         sm8150_gpu_core_open_program(&core, false, &p_bad) ==
                             SM8150_GPU_OK &&
                         sm8150_gpu_core_open_queue(&core, p_bad, &q_bad) == SM8150_GPU_OK &&
                         sm8150_gpu_core_open_program(&core, false, &p_good) ==
                             SM8150_GPU_OK &&
                         sm8150_gpu_core_open_queue(&core, p_good, &q_good) == SM8150_GPU_OK &&
                         sm8150_gpu_core_open_event(&core, 0u, &done_bad) == SM8150_GPU_OK &&
                         sm8150_gpu_core_open_event(&core, 0u, &done_good) == SM8150_GPU_OK);
        bad = make_job(q_bad, 10u);
        bad.signal_count = 1u;
        bad.signals[0].event = done_bad;
        bad.signals[0].value = 7u;
        good = make_job(q_good, 1u);
        good.signal_count = 1u;
        good.signals[0].event = done_good;
        good.signals[0].value = 1u;
        EXPECT_NAMED("recover_blame_submit",
                     sm8150_gpu_core_submit_job(&core, &bad, NULL) == SM8150_GPU_OK &&
                         sm8150_gpu_core_submit_job(&core, &good, NULL) == SM8150_GPU_OK &&
                         sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_PROGRESSED);
        rr.skipped_culprit = false;
        rr.replayed = true;
        rr.fault_value = 0u;
        EXPECT_NAMED("recover_blame_skips_culprit_and_signals",
                     sm8150_gpu_core_recover(&core, true, &rr) == SM8150_GPU_OK &&
                         rr.skipped_culprit && rr.fault_value == 1u && !rr.replayed);
        EXPECT_NAMED("recover_blame_marks_fault_and_reached",
                     sm8150_gpu_core_queue_status(&core, q_bad, &status) == SM8150_GPU_OK &&
                         status.reached == 1u && status.fault_value == 1u &&
                         sm8150_gpu_core_event_value(&core, done_bad, &ev) == SM8150_GPU_OK &&
                         ev == 7u && !sm8150_gpu_core_ring_busy(&core));
        EXPECT_NAMED("recover_blame_other_program_continues",
                     sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_JOB_FINISHED &&
                         sm8150_gpu_core_interrupt(&core) == SM8150_GPU_OK &&
                         sm8150_gpu_core_event_value(&core, done_good, &ev) == SM8150_GPU_OK &&
                         ev == 1u);
        EXPECT_NAMED("recover_blame_cleanup",
                     sm8150_gpu_core_destroy_queue(&core, q_bad) == SM8150_GPU_OK &&
                         sm8150_gpu_core_destroy_queue(&core, q_good) == SM8150_GPU_OK &&
                         sm8150_gpu_core_close_program(&core, p_bad) == SM8150_GPU_OK &&
                         sm8150_gpu_core_close_program(&core, p_good) == SM8150_GPU_OK &&
                         sm8150_gpu_core_release_event(&core, done_bad) == SM8150_GPU_OK &&
                         sm8150_gpu_core_release_event(&core, done_good) == SM8150_GPU_OK &&
                         sm8150_gpu_core_live_objects(&core) == 0u);
    }
    {
        struct sm8150_gpu_core core = {0};
        struct sm8150_gpu_config config = default_config();
        struct sm8150_gpu_handle p = {0u, 0u};
        struct sm8150_gpu_handle q = {0u, 0u};
        struct sm8150_gpu_handle e = {0u, 0u};
        struct sm8150_gpu_job_desc job;
        struct sm8150_gpu_recover_result rr;
        struct sm8150_gpu_queue_status status;
        uint64_t ev = 0u;

        EXPECT_NAMED("recover_closed_setup",
                     sm8150_gpu_core_init(&core, &config) == SM8150_GPU_OK &&
                         sm8150_gpu_core_open_program(&core, false, &p) == SM8150_GPU_OK &&
                         sm8150_gpu_core_open_queue(&core, p, &q) == SM8150_GPU_OK &&
                         sm8150_gpu_core_open_event(&core, 0u, &e) == SM8150_GPU_OK);
        job = make_job(q, 5u);
        job.signal_count = 1u;
        job.signals[0].event = e;
        job.signals[0].value = 1u;
        EXPECT_NAMED("recover_closed_job_in_flight",
                     sm8150_gpu_core_submit_job(&core, &job, NULL) == SM8150_GPU_OK &&
                         sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_PROGRESSED &&
                         sm8150_gpu_core_close_program(&core, p) == SM8150_GPU_OK);
        rr.skipped_culprit = false;
        rr.replayed = true;
        rr.fault_value = 0u;
        EXPECT_NAMED("recover_skips_closed_program_job",
                     sm8150_gpu_core_recover(&core, false, &rr) == SM8150_GPU_OK &&
                         rr.skipped_culprit && !rr.replayed && rr.fault_value == 1u &&
                         !sm8150_gpu_core_ring_busy(&core) &&
                         sm8150_gpu_core_queue_status(&core, q, &status) == SM8150_GPU_OK &&
                         status.reached == 1u && status.fault_value == 1u &&
                         sm8150_gpu_core_event_value(&core, e, &ev) == SM8150_GPU_OK &&
                         ev == 1u && sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_IDLE);
        EXPECT_NAMED("recover_closed_cleanup",
                     sm8150_gpu_core_destroy_queue(&core, q) == SM8150_GPU_OK &&
                         sm8150_gpu_core_release_event(&core, e) == SM8150_GPU_OK &&
                         sm8150_gpu_core_live_objects(&core) == 0u);
    }
}

static void test_close_and_refcounts(void)
{
    {
        struct sm8150_gpu_core core = {0};
        struct sm8150_gpu_config config = make_config(2u, 2u, 2u, 2u, 2u);
        struct sm8150_gpu_handle p = {0u, 0u};
        struct sm8150_gpu_handle q = {0u, 0u};
        struct sm8150_gpu_handle e = {0u, 0u};
        struct sm8150_gpu_handle job_e = {0u, 0u};
        struct sm8150_gpu_job_desc job;
        struct sm8150_gpu_queue_status status;
        uint64_t ev = 0u;

        EXPECT_NAMED("close_setup",
                     sm8150_gpu_core_init(&core, &config) == SM8150_GPU_OK);
        EXPECT_NAMED("close_open_objects",
                     sm8150_gpu_core_open_program(&core, false, &p) == SM8150_GPU_OK &&
                         sm8150_gpu_core_open_queue(&core, p, &q) == SM8150_GPU_OK &&
                         sm8150_gpu_core_open_event(&core, 0u, &e) == SM8150_GPU_OK &&
                         sm8150_gpu_core_open_event(&core, 0u, &job_e) == SM8150_GPU_OK);
        job = make_job(q, 2u);
        job.signal_count = 1u;
        job.signals[0].event = job_e;
        job.signals[0].value = 5u;
        EXPECT_NAMED("close_submit",
                     sm8150_gpu_core_submit_job(&core, &job, NULL) == SM8150_GPU_OK &&
                         sm8150_gpu_core_live_jobs(&core) == 1u);
        EXPECT_NAMED("close_program_marks_pending_skipped",
                     sm8150_gpu_core_close_program(&core, p) == SM8150_GPU_OK &&
                         sm8150_gpu_core_destroy_queue(&core, q) == SM8150_GPU_ERR_BUSY);
        EXPECT_NAMED("close_pending_skipped_finishes_without_work",
                     sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_JOB_FINISHED &&
                         sm8150_gpu_core_queue_status(&core, q, &status) == SM8150_GPU_OK);
        EXPECT_NAMED("close_pending_skipped_retires",
                     sm8150_gpu_core_interrupt(&core) == SM8150_GPU_OK &&
                         sm8150_gpu_core_live_jobs(&core) == 0u &&
                         sm8150_gpu_core_queue_status(&core, q, &status) == SM8150_GPU_OK &&
                         status.reached == 1u && status.fault_value == 1u &&
                         sm8150_gpu_core_event_value(&core, job_e, &ev) == SM8150_GPU_OK &&
                         ev == 5u);
        EXPECT_NAMED("close_cleanup",
                     sm8150_gpu_core_destroy_queue(&core, q) == SM8150_GPU_OK &&
                         sm8150_gpu_core_release_event(&core, e) == SM8150_GPU_OK &&
                         sm8150_gpu_core_release_event(&core, job_e) == SM8150_GPU_OK &&
                         sm8150_gpu_core_destroy_queue(&core, q) ==
                             SM8150_GPU_ERR_INVALID_HANDLE &&
                         sm8150_gpu_core_release_event(&core, e) ==
                             SM8150_GPU_ERR_INVALID_HANDLE &&
                         sm8150_gpu_core_close_program(&core, p) ==
                             SM8150_GPU_ERR_INVALID_HANDLE &&
                         sm8150_gpu_core_live_objects(&core) == 0u);
    }
    {
        struct sm8150_gpu_core core = {0};
        struct sm8150_gpu_config config = default_config();
        struct sm8150_gpu_handle p = {0u, 0u};
        struct sm8150_gpu_handle q = {0u, 0u};
        struct sm8150_gpu_handle e = {0u, 0u};
        struct sm8150_gpu_job_desc job;

        EXPECT_NAMED("closed_submit_setup",
                     sm8150_gpu_core_init(&core, &config) == SM8150_GPU_OK &&
                         sm8150_gpu_core_open_program(&core, false, &p) == SM8150_GPU_OK &&
                         sm8150_gpu_core_open_queue(&core, p, &q) == SM8150_GPU_OK &&
                         sm8150_gpu_core_open_event(&core, 0u, &e) == SM8150_GPU_OK &&
                         sm8150_gpu_core_close_program(&core, p) == SM8150_GPU_OK);
        job = make_job(q, 1u);
        EXPECT_NAMED("submit_to_closed_program_queue_rejected",
                     sm8150_gpu_core_submit_job(&core, &job, NULL) == SM8150_GPU_ERR_CLOSED &&
                         sm8150_gpu_core_destroy_queue(&core, q) == SM8150_GPU_OK &&
                         sm8150_gpu_core_release_event(&core, e) == SM8150_GPU_OK &&
                         sm8150_gpu_core_live_objects(&core) == 0u);
    }
    {
        struct sm8150_gpu_core core = {0};
        struct sm8150_gpu_config config = default_config();
        struct sm8150_gpu_handle p = {0u, 0u};
        struct sm8150_gpu_handle q = {0u, 0u};
        struct sm8150_gpu_handle e = {0u, 0u};
        struct sm8150_gpu_job_desc job;

        EXPECT_NAMED("event_ref_setup",
                     sm8150_gpu_core_init(&core, &config) == SM8150_GPU_OK &&
                         sm8150_gpu_core_open_program(&core, false, &p) == SM8150_GPU_OK &&
                         sm8150_gpu_core_open_queue(&core, p, &q) == SM8150_GPU_OK &&
                         sm8150_gpu_core_open_event(&core, 0u, &e) == SM8150_GPU_OK);
        job = make_job(q, 1u);
        job.signal_count = 1u;
        job.signals[0].event = e;
        job.signals[0].value = 1u;
        EXPECT_NAMED("event_released_while_job_holds_ref",
                     sm8150_gpu_core_submit_job(&core, &job, NULL) == SM8150_GPU_OK &&
                         sm8150_gpu_core_release_event(&core, e) == SM8150_GPU_OK &&
                         sm8150_gpu_core_live_events(&core) == 1u &&
                         sm8150_gpu_core_signal_event(&core, e, 2u) ==
                             SM8150_GPU_ERR_INVALID_HANDLE);
        EXPECT_NAMED("event_ref_freed_after_retire",
                     sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_JOB_FINISHED &&
                         sm8150_gpu_core_interrupt(&core) == SM8150_GPU_OK &&
                         sm8150_gpu_core_live_events(&core) == 0u &&
                         sm8150_gpu_core_destroy_queue(&core, q) == SM8150_GPU_OK &&
                         sm8150_gpu_core_close_program(&core, p) == SM8150_GPU_OK &&
                         sm8150_gpu_core_live_objects(&core) == 0u);
    }
    {
        struct sm8150_gpu_core core = {0};
        struct sm8150_gpu_config config = make_config(1u, 1u, 1u, 1u, 2u);
        struct sm8150_gpu_handle p = {0u, 0u};
        struct sm8150_gpu_handle p2 = {0u, 0u};
        struct sm8150_gpu_handle q = {0u, 0u};
        struct sm8150_gpu_handle q2 = {0u, 0u};
        struct sm8150_gpu_handle e = {0u, 0u};
        struct sm8150_gpu_handle e2 = {0u, 0u};
        struct sm8150_gpu_job_desc desc;
        uint64_t value = 0u;

        EXPECT_NAMED("limits_setup",
                     sm8150_gpu_core_init(&core, &config) == SM8150_GPU_OK);
        EXPECT_NAMED("limits_program_capacity",
                     sm8150_gpu_core_open_program(&core, false, &p) == SM8150_GPU_OK &&
                         sm8150_gpu_core_open_program(&core, false, &p2) ==
                             SM8150_GPU_ERR_NO_RESOURCES &&
                         sm8150_gpu_core_live_programs(&core) == 1u);
        EXPECT_NAMED("limits_queue_capacity",
                     sm8150_gpu_core_open_queue(&core, p, &q) == SM8150_GPU_OK &&
                         sm8150_gpu_core_open_queue(&core, p, &q2) ==
                             SM8150_GPU_ERR_NO_RESOURCES &&
                         sm8150_gpu_core_live_queues(&core) == 1u);
        EXPECT_NAMED("limits_event_capacity",
                     sm8150_gpu_core_open_event(&core, 0u, &e) == SM8150_GPU_OK &&
                         sm8150_gpu_core_open_event(&core, 0u, &e2) ==
                             SM8150_GPU_ERR_NO_RESOURCES &&
                         sm8150_gpu_core_live_events(&core) == 1u);
        desc = make_job(q, 1u);
        EXPECT_NAMED("limits_job_capacity",
                     sm8150_gpu_core_submit_job(&core, &desc, &value) == SM8150_GPU_OK &&
                         value == 1u &&
                         sm8150_gpu_core_submit_job(&core, &desc, NULL) ==
                             SM8150_GPU_ERR_NO_RESOURCES);

        desc = make_job(q, 1u);
        desc.version = SM8150_GPU_CORE_VERSION + 1u;
        EXPECT_NAMED("desc_version_mismatch_rejected",
                     sm8150_gpu_core_submit_job(&core, &desc, NULL) ==
                         SM8150_GPU_ERR_BAD_DESC_VERSION);
        desc = make_job(q, 1u);
        desc.struct_size = (uint32_t)(sizeof(desc) - 1u);
        EXPECT_NAMED("desc_size_mismatch_rejected",
                     sm8150_gpu_core_submit_job(&core, &desc, NULL) ==
                         SM8150_GPU_ERR_BAD_DESC_SIZE);
        desc = make_job(q, 0u);
        EXPECT_NAMED("desc_zero_work_rejected",
                     sm8150_gpu_core_submit_job(&core, &desc, NULL) ==
                         SM8150_GPU_ERR_INVALID_ARGUMENT);
        desc = make_job(q, SM8150_GPU_CORE_MAX_WORK_UNITS + 1u);
        EXPECT_NAMED("desc_oversize_work_rejected",
                     sm8150_gpu_core_submit_job(&core, &desc, NULL) ==
                         SM8150_GPU_ERR_INVALID_ARGUMENT);
        desc = make_job(q, 1u);
        desc.wait_count = SM8150_GPU_CORE_MAX_WAITS + 1u;
        EXPECT_NAMED("desc_oversize_wait_count_rejected",
                     sm8150_gpu_core_submit_job(&core, &desc, NULL) ==
                         SM8150_GPU_ERR_INVALID_ARGUMENT);
        desc = make_job(q, 1u);
        desc.signal_count = SM8150_GPU_CORE_MAX_SIGNALS + 1u;
        EXPECT_NAMED("desc_oversize_signal_count_rejected",
                     sm8150_gpu_core_submit_job(&core, &desc, NULL) ==
                         SM8150_GPU_ERR_INVALID_ARGUMENT);
        desc = make_job(q, 1u);
        desc.wait_count = 1u;
        desc.waits[0].event.index = 123u;
        desc.waits[0].event.generation = 4u;
        desc.waits[0].value = 1u;
        EXPECT_NAMED("desc_invalid_wait_handle_rejected",
                     sm8150_gpu_core_submit_job(&core, &desc, NULL) ==
                         SM8150_GPU_ERR_INVALID_HANDLE);
        desc = make_job(q, 1u);
        desc.signal_count = 1u;
        desc.signals[0].event.index = 123u;
        desc.signals[0].event.generation = 4u;
        desc.signals[0].value = 1u;
        EXPECT_NAMED("desc_invalid_signal_handle_rejected",
                     sm8150_gpu_core_submit_job(&core, &desc, NULL) ==
                         SM8150_GPU_ERR_INVALID_HANDLE);
        EXPECT_NAMED("failed_submits_do_not_corrupt_state",
                     sm8150_gpu_core_live_jobs(&core) == 1u &&
                         sm8150_gpu_core_step(&core) == SM8150_GPU_STEP_JOB_FINISHED &&
                         sm8150_gpu_core_interrupt(&core) == SM8150_GPU_OK &&
                         sm8150_gpu_core_destroy_queue(&core, q) == SM8150_GPU_OK &&
                         sm8150_gpu_core_close_program(&core, p) == SM8150_GPU_OK &&
                         sm8150_gpu_core_release_event(&core, e) == SM8150_GPU_OK &&
                         sm8150_gpu_core_live_objects(&core) == 0u);
    }
}

static int run_deterministic_trace(int *trace, int max_entries)
{
    struct sm8150_gpu_core core = {0};
    struct sm8150_gpu_config config = default_config();
    struct sm8150_gpu_handle p1 = {0u, 0u};
    struct sm8150_gpu_handle p2 = {0u, 0u};
    struct sm8150_gpu_handle q1 = {0u, 0u};
    struct sm8150_gpu_handle q2 = {0u, 0u};
    struct sm8150_gpu_handle e1 = {0u, 0u};
    struct sm8150_gpu_handle e2 = {0u, 0u};
    struct sm8150_gpu_job_desc job1;
    struct sm8150_gpu_job_desc job2;
    int count = 0;
    bool keep_going = true;
    uint64_t v1 = 0u;
    uint64_t v2 = 0u;

    if (sm8150_gpu_core_init(&core, &config) != SM8150_GPU_OK ||
        sm8150_gpu_core_open_program(&core, false, &p1) != SM8150_GPU_OK ||
        sm8150_gpu_core_open_program(&core, true, &p2) != SM8150_GPU_OK ||
        sm8150_gpu_core_open_queue(&core, p1, &q1) != SM8150_GPU_OK ||
        sm8150_gpu_core_open_queue(&core, p2, &q2) != SM8150_GPU_OK ||
        sm8150_gpu_core_open_event(&core, 0u, &e1) != SM8150_GPU_OK ||
        sm8150_gpu_core_open_event(&core, 0u, &e2) != SM8150_GPU_OK) {
        return -1;
    }
    job1 = make_job(q1, 2u);
    job1.signal_count = 1u;
    job1.signals[0].event = e1;
    job1.signals[0].value = 1u;
    job2 = make_job(q2, 1u);
    job2.signal_count = 1u;
    job2.signals[0].event = e2;
    job2.signals[0].value = 1u;
    if (sm8150_gpu_core_submit_job(&core, &job1, NULL) != SM8150_GPU_OK ||
        sm8150_gpu_core_submit_job(&core, &job2, NULL) != SM8150_GPU_OK) {
        return -2;
    }
    while (keep_going && count + 4 < max_entries) {
        enum sm8150_gpu_step_result r = sm8150_gpu_core_step(&core);
        trace[count++] = (int)r;
        keep_going = r != SM8150_GPU_STEP_IDLE;
        if (r == SM8150_GPU_STEP_JOB_FINISHED) {
            trace[count++] = 100 + (int)sm8150_gpu_core_interrupt(&core);
        }
    }
    if (sm8150_gpu_core_event_value(&core, e1, &v1) == SM8150_GPU_OK) {
        trace[count++] = (int)v1;
    }
    if (sm8150_gpu_core_event_value(&core, e2, &v2) == SM8150_GPU_OK) {
        trace[count++] = (int)v2;
    }
    return count;
}

static void test_determinism(void)
{
    int trace_a[64];
    int trace_b[64];
    int count_a = run_deterministic_trace(trace_a, 64);
    int count_b = run_deterministic_trace(trace_b, 64);
    int index;
    bool equal = count_a > 0 && count_a == count_b;

    if (equal) {
        for (index = 0; index < count_a; index++) {
            if (trace_a[index] != trace_b[index]) {
                equal = false;
            }
        }
    }
    EXPECT_NAMED("deterministic_trace_repeatable", equal);
}

int main(void)
{
    test_abi_config_and_handles();
    test_single_ring_queue_timeline();
    test_interrupt_requires_finished_job();
    test_desktop_job_boundary_priority();
    test_fairness_and_queue_round_robin();
    test_wait_gate();
    test_queue_reached_dependency_gate();
    test_tick_hang();
    test_recover_rules();
    test_close_and_refcounts();
    test_determinism();
    if (g_failures == 0) {
        printf("sm8150_gpu_core: ok (%d checks)\n", g_checks);
        return 0;
    }
    fprintf(stderr, "sm8150_gpu_core: %d/%d checks failed\n", g_failures, g_checks);
    return 1;
}
