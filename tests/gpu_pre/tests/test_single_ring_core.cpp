/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host contract tests for tests/gpu_pre/src/single_ring_gpu_core.cpp.
 *
 * Defects these checks catch (named so source mutation tests can identify the
 * check they broke):
 *   desktop_job_boundary_priority: render-server job not chosen first at a job
 *     boundary, or a running job being abandoned mid-job;
 *   wait_blocks_until_event_reached: a job started before its event wait;
 *   tick_reports_hang_once_at_threshold: tick not reporting a stall or
 *     reporting ring_failed repeatedly for the same stall;
 *   recover_skips_closed_program_job: recovery replaying a closed program's
 *     job (or fault/signal bookkeeping lost when a culprit is skipped);
 *   queue_reached_blocks_later_same_queue_job: a same-queue job without event
 *     waits overtakes an earlier job whose predecessor has not reached yet;
 *   queue_round_robin_at_boundary: queue round-robin (served_seq) fails to beat
 *     arrival order when the other queue's job arrived earlier;
 *   plus queue order, least-served fairness, replay/stood rules, handle
 *     generation, config version/length handshake, capacity limits and
 *     reference-counted cleanup.
 */
#include "single_ring_gpu_core.h"

#include <cstdio>
#include <cstdint>
#include <utility>
#include <vector>

using namespace gpu_pre;

namespace {

int failures = 0;
int checks = 0;

#define EXPECT_NAMED(name, condition)                                       \
    do {                                                                    \
        ++checks;                                                           \
        if (!(condition)) {                                                 \
            ++failures;                                                     \
            std::fprintf(stderr, "FAIL %s\n", (name));                      \
        }                                                                   \
    } while (0)

struct Fixture {
    SingleRingGpuCore core;
    Handle program;
    Handle queue;
    Handle event;

    Result setup(bool render_server = false)
    {
        Result r = core.init(make_config());
        if (r != Result::Ok) return r;
        if ((r = core.open_program(render_server, &program)) != Result::Ok) return r;
        if ((r = core.open_queue(program, &queue)) != Result::Ok) return r;
        return core.open_event(0, &event);
    }
};

Result submit_job(SingleRingGpuCore &core, const JobDesc &desc, uint64_t *value = nullptr)
{
    return core.submit_job(desc, value);
}

void test_config_and_handles()
{
    SingleRingGpuCore core;
    Config bad = make_config();
    bad.version = kCoreVersion + 1;
    EXPECT_NAMED("config_version_mismatch_rejected",
                 core.init(bad) == Result::BadConfigVersion);
    bad = make_config();
    bad.struct_size = static_cast<uint32_t>(sizeof(Config) - 1);
    EXPECT_NAMED("config_size_mismatch_rejected", core.init(bad) == Result::BadConfigSize);
    bad = make_config();
    bad.max_jobs = 0;
    EXPECT_NAMED("config_zero_capacity_rejected", core.init(bad) == Result::InvalidArgument);
    bad = make_config();
    bad.max_programs = kModelMaxProgramsCap + 1;
    EXPECT_NAMED("config_oversize_capacity_rejected",
                 core.init(bad) == Result::InvalidArgument);
    bad = make_config();
    bad.hang_ticks = 0;
    EXPECT_NAMED("config_zero_hang_ticks_rejected",
                 core.init(bad) == Result::InvalidArgument);
    EXPECT_NAMED("init_valid_config_ok", core.init(make_config()) == Result::Ok);
    EXPECT_NAMED("init_twice_rejected", core.init(make_config()) == Result::WrongState);
    EXPECT_NAMED("initialized_flag", core.initialized());

    Handle program{};
    Handle other{};
    Handle queue{};
    Handle event{};
    Handle invalid{};
    EXPECT_NAMED("invalid_handle_rejected",
                 core.open_queue(invalid, &queue) == Result::InvalidHandle &&
                     core.open_queue(Handle{999, 1}, &queue) == Result::InvalidHandle);
    EXPECT_NAMED("open_program_event_queue_ok",
                 core.open_program(false, &program) == Result::Ok &&
                     core.open_queue(program, &queue) == Result::Ok &&
                     core.open_event(7, &event) == Result::Ok);
    uint64_t value = 0;
    EXPECT_NAMED("event_initial_value", core.event_value(event, &value) == Result::Ok && value == 7);

    EXPECT_NAMED("open_second_program_close_reuse_generation",
                 core.open_program(false, &other) == Result::Ok &&
                     core.close_program(other) == Result::Ok &&
                     core.close_program(other) == Result::InvalidHandle);
    Handle third{};
    EXPECT_NAMED("stale_program_handle_rejected",
                 core.open_program(false, &third) == Result::Ok &&
                     third.index == other.index &&
                     third.generation != other.generation &&
                     core.open_queue(other, &queue) == Result::InvalidHandle);

    EXPECT_NAMED("close_destroy_release_cleanup",
                 core.close_program(program) == Result::Ok &&
                     core.destroy_queue(queue) == Result::Ok &&
                     core.release_event(event) == Result::Ok &&
                     core.close_program(third) == Result::Ok &&
                     core.live_objects() == 0);
}

void test_queue_order_and_events()
{
    Fixture fx;
    EXPECT_NAMED("fixture_setup", fx.setup() == Result::Ok);
    Handle e2{};
    EXPECT_NAMED("second_event_open", fx.core.open_event(0, &e2) == Result::Ok);

    JobDesc j1 = make_job(fx.queue, 1);
    j1.signal_count = 1;
    j1.signals[0] = {fx.event, 10};
    JobDesc j2 = make_job(fx.queue, 1);
    j2.signal_count = 1;
    j2.signals[0] = {e2, 20};
    uint64_t v1 = 0;
    uint64_t v2 = 0;
    EXPECT_NAMED("submit_two_jobs_same_queue",
                 submit_job(fx.core, j1, &v1) == Result::Ok && v1 == 1 &&
                     submit_job(fx.core, j2, &v2) == Result::Ok && v2 == 2);
    QueueStatus status{};
    EXPECT_NAMED("queue_counts_submitted", fx.core.queue_status(fx.queue, &status) == Result::Ok &&
                                              status.submitted == 2 && status.reached == 0);

    uint64_t ev1 = 99;
    uint64_t ev2 = 99;
    EXPECT_NAMED("queue_runs_fifo_first_job",
                 fx.core.step() == StepResult::JobFinished &&
                     fx.core.queue_status(fx.queue, &status) == Result::Ok &&
                     status.reached == 0 &&
                     fx.core.event_value(fx.event, &ev1) == Result::Ok && ev1 == 0);
    EXPECT_NAMED("interrupt_requires_finished_job",
                 fx.core.interrupt() == Result::Ok && fx.core.interrupt() == Result::WrongState);
    EXPECT_NAMED("first_job_signals_and_reaches",
                 fx.core.queue_status(fx.queue, &status) == Result::Ok &&
                     status.reached == 1 && status.fault_value == 0 &&
                     fx.core.event_value(fx.event, &ev1) == Result::Ok && ev1 == 10 &&
                     fx.core.event_value(e2, &ev2) == Result::Ok && ev2 == 0);
    EXPECT_NAMED("queue_runs_fifo_second_job",
                 fx.core.step() == StepResult::JobFinished && fx.core.interrupt() == Result::Ok &&
                     fx.core.queue_status(fx.queue, &status) == Result::Ok &&
                     status.reached == 2 && fx.core.event_value(e2, &ev2) == Result::Ok &&
                     ev2 == 20);

    EXPECT_NAMED("event_never_goes_back",
                 fx.core.signal_event(e2, 19) == Result::EventBackwards &&
                     fx.core.event_value(e2, &ev2) == Result::Ok && ev2 == 20 &&
                     fx.core.signal_event(e2, 20) == Result::Ok &&
                     fx.core.signal_event(e2, 21) == Result::Ok &&
                     fx.core.event_value(e2, &ev2) == Result::Ok && ev2 == 21);
    EXPECT_NAMED("released_event_handle_rejected",
                 fx.core.release_event(e2) == Result::Ok &&
                     fx.core.signal_event(e2, 22) == Result::InvalidHandle &&
                     fx.core.event_value(e2, &ev2) == Result::InvalidHandle);
    EXPECT_NAMED("events_and_handles_cleanup",
                 fx.core.destroy_queue(fx.queue) == Result::Ok &&
                     fx.core.close_program(fx.program) == Result::Ok &&
                     fx.core.release_event(fx.event) == Result::Ok && fx.core.live_objects() == 0);
}

void test_desktop_job_boundary_priority()
{
    SingleRingGpuCore core;
    Handle desk{}, desk_q{}, app{}, app_q{}, app_next_q{}, e_a{}, e_a2{}, e_d{};
    EXPECT_NAMED("desktop_setup",
                 core.init(make_config()) == Result::Ok &&
                     core.open_program(true, &desk) == Result::Ok &&
                     core.open_queue(desk, &desk_q) == Result::Ok &&
                     core.open_program(false, &app) == Result::Ok &&
                     core.open_queue(app, &app_q) == Result::Ok &&
                     core.open_queue(app, &app_next_q) == Result::Ok &&
                     core.open_event(0, &e_a) == Result::Ok &&
                     core.open_event(0, &e_a2) == Result::Ok &&
                     core.open_event(0, &e_d) == Result::Ok);

    /* Give the render-server program a large served_units count so that a
     * scheduler without the render-server rule would prefer the application. */
    JobDesc warmup = make_job(desk_q, 5);
    EXPECT_NAMED("desktop_warmup_submit", submit_job(core, warmup) == Result::Ok);
    for (int i = 0; i < 4; ++i) {
        EXPECT_NAMED("desktop_warmup_progress", core.step() == StepResult::Progressed);
    }
    EXPECT_NAMED("desktop_warmup_finish",
                 core.step() == StepResult::JobFinished && core.interrupt() == Result::Ok);

    JobDesc long_app = make_job(app_q, 2);
    long_app.signal_count = 1;
    long_app.signals[0] = {e_a, 1};
    JobDesc next_app = make_job(app_next_q, 1);
    next_app.signal_count = 1;
    next_app.signals[0] = {e_a2, 7};
    EXPECT_NAMED("app_jobs_submit",
                 submit_job(core, long_app) == Result::Ok &&
                     submit_job(core, next_app) == Result::Ok);
    EXPECT_NAMED("app_job_starts", core.step() == StepResult::Progressed);

    JobDesc desk_job = make_job(desk_q, 1);
    desk_job.signal_count = 1;
    desk_job.signals[0] = {e_d, 5};
    EXPECT_NAMED("desktop_job_submitted_while_app_running",
                 submit_job(core, desk_job) == Result::Ok);

    uint64_t ed = 99;
    uint64_t ea2 = 99;
    const StepResult r = core.step();
    EXPECT_NAMED("desktop_job_boundary_priority",
                 r == StepResult::JobFinished &&
                     core.event_value(e_d, &ed) == Result::Ok && ed == 0);
    EXPECT_NAMED("app_interrupt_ok", core.interrupt() == Result::Ok);

    const StepResult after = core.step();
    EXPECT_NAMED("desktop_next_job_finished", after == StepResult::JobFinished);
    EXPECT_NAMED("desktop_job_boundary_priority",
                 core.interrupt() == Result::Ok &&
                     core.event_value(e_d, &ed) == Result::Ok && ed == 5 &&
                     core.event_value(e_a2, &ea2) == Result::Ok && ea2 == 0);
    EXPECT_NAMED("app_second_job_runs_after_desktop",
                 core.step() == StepResult::JobFinished && core.interrupt() == Result::Ok &&
                     core.event_value(e_a2, &ea2) == Result::Ok && ea2 == 7);

    EXPECT_NAMED("desktop_cleanup",
                 core.destroy_queue(app_q) == Result::Ok &&
                     core.destroy_queue(app_next_q) == Result::Ok &&
                     core.destroy_queue(desk_q) == Result::Ok &&
                     core.close_program(app) == Result::Ok &&
                     core.close_program(desk) == Result::Ok &&
                     core.release_event(e_a) == Result::Ok &&
                     core.release_event(e_a2) == Result::Ok &&
                     core.release_event(e_d) == Result::Ok && core.live_objects() == 0);
}

void test_fairness_and_queue_round_robin()
{
    SingleRingGpuCore core;
    Handle p1{}, p2{}, q1a{}, q1b{}, q2{}, e_a{}, e_b{}, e_c{};
    EXPECT_NAMED("fairness_setup",
                 core.init(make_config()) == Result::Ok &&
                     core.open_program(false, &p1) == Result::Ok &&
                     core.open_program(false, &p2) == Result::Ok &&
                     core.open_queue(p1, &q1a) == Result::Ok &&
                     core.open_queue(p1, &q1b) == Result::Ok &&
                     core.open_queue(p2, &q2) == Result::Ok &&
                     core.open_event(0, &e_a) == Result::Ok &&
                     core.open_event(0, &e_b) == Result::Ok &&
                     core.open_event(0, &e_c) == Result::Ok);
    JobDesc a = make_job(q1a, 1);
    a.signal_count = 1;
    a.signals[0] = {e_a, 1};
    JobDesc b = make_job(q1b, 1);
    b.signal_count = 1;
    b.signals[0] = {e_b, 1};
    JobDesc c = make_job(q2, 1);
    c.signal_count = 1;
    c.signals[0] = {e_c, 1};
    EXPECT_NAMED("fairness_submit",
                 submit_job(core, a) == Result::Ok && submit_job(core, b) == Result::Ok &&
                     submit_job(core, c) == Result::Ok);

    uint64_t ea = 0, eb = 0, ec = 0;
    EXPECT_NAMED("fairness_first_arrival_ran",
                 core.step() == StepResult::JobFinished && core.interrupt() == Result::Ok &&
                     core.event_value(e_a, &ea) == Result::Ok && ea == 1);
    EXPECT_NAMED("fairness_least_served_program",
                 core.step() == StepResult::JobFinished && core.interrupt() == Result::Ok &&
                     core.event_value(e_c, &ec) == Result::Ok && ec == 1 &&
                     core.event_value(e_b, &eb) == Result::Ok && eb == 0);
    EXPECT_NAMED("fairness_remaining_job",
                 core.step() == StepResult::JobFinished && core.interrupt() == Result::Ok &&
                     core.event_value(e_b, &eb) == Result::Ok && eb == 1);
    EXPECT_NAMED("fairness_cleanup",
                 core.destroy_queue(q1a) == Result::Ok &&
                     core.destroy_queue(q1b) == Result::Ok &&
                     core.destroy_queue(q2) == Result::Ok &&
                     core.close_program(p1) == Result::Ok &&
                     core.close_program(p2) == Result::Ok &&
                     core.release_event(e_a) == Result::Ok &&
                     core.release_event(e_b) == Result::Ok &&
                     core.release_event(e_c) == Result::Ok && core.live_objects() == 0);

    Handle p3{}, q3a{}, q3b{}, e1{}, e2{}, e3{};
    EXPECT_NAMED("round_robin_setup",
                 core.open_program(false, &p3) == Result::Ok &&
                     core.open_queue(p3, &q3a) == Result::Ok &&
                     core.open_queue(p3, &q3b) == Result::Ok &&
                     core.open_event(0, &e1) == Result::Ok &&
                     core.open_event(0, &e2) == Result::Ok &&
                     core.open_event(0, &e3) == Result::Ok);
    JobDesc r1 = make_job(q3a, 1);
    r1.signal_count = 1;
    r1.signals[0] = {e1, 1};
    JobDesc r2 = make_job(q3b, 1);
    r2.signal_count = 1;
    r2.signals[0] = {e2, 1};
    JobDesc r3 = make_job(q3a, 1);
    r3.signal_count = 1;
    r3.signals[0] = {e3, 1};
    /* Submit r3 (q3a) before r2 (q3b) so arrival order prefers r3 at the next
     * boundary; only queue round-robin (q3b served_seq < q3a served_seq after r1
     * runs) can place r2 ahead of r3. */
    EXPECT_NAMED("round_robin_submit",
                 submit_job(core, r1) == Result::Ok && submit_job(core, r3) == Result::Ok &&
                     submit_job(core, r2) == Result::Ok);
    uint64_t v1 = 0, v2 = 0, v3 = 0;
    EXPECT_NAMED("round_robin_first",
                 core.step() == StepResult::JobFinished && core.interrupt() == Result::Ok &&
                     core.event_value(e1, &v1) == Result::Ok && v1 == 1);
    EXPECT_NAMED("queue_round_robin_at_boundary",
                 core.step() == StepResult::JobFinished && core.interrupt() == Result::Ok &&
                     core.event_value(e2, &v2) == Result::Ok && v2 == 1 &&
                     core.event_value(e3, &v3) == Result::Ok && v3 == 0);
    EXPECT_NAMED("round_robin_third",
                 core.step() == StepResult::JobFinished && core.interrupt() == Result::Ok &&
                     core.event_value(e3, &v3) == Result::Ok && v3 == 1);
    EXPECT_NAMED("round_robin_cleanup",
                 core.destroy_queue(q3a) == Result::Ok &&
                     core.destroy_queue(q3b) == Result::Ok &&
                     core.close_program(p3) == Result::Ok &&
                     core.release_event(e1) == Result::Ok &&
                     core.release_event(e2) == Result::Ok &&
                     core.release_event(e3) == Result::Ok && core.live_objects() == 0);
}

void test_wait_gate()
{
    SingleRingGpuCore core;
    Handle p{}, q_wait{}, q_other{}, gate{}, done{}, blocked{};
    EXPECT_NAMED("wait_setup",
                 core.init(make_config()) == Result::Ok &&
                     core.open_program(false, &p) == Result::Ok &&
                     core.open_queue(p, &q_wait) == Result::Ok &&
                     core.open_queue(p, &q_other) == Result::Ok &&
                     core.open_event(0, &gate) == Result::Ok &&
                     core.open_event(0, &done) == Result::Ok &&
                     core.open_event(0, &blocked) == Result::Ok);

    JobDesc waits = make_job(q_wait, 2);
    waits.wait_count = 1;
    waits.waits[0] = {gate, 3};
    waits.signal_count = 1;
    waits.signals[0] = {done, 1};
    JobDesc releases = make_job(q_other, 1);
    releases.signal_count = 1;
    releases.signals[0] = {gate, 3};
    JobDesc other = make_job(q_other, 1);
    other.signal_count = 1;
    other.signals[0] = {blocked, 1};

    /* The waiting job is submitted first but must not start until gate >= 3. */
    EXPECT_NAMED("wait_jobs_submit",
                 submit_job(core, waits) == Result::Ok && submit_job(core, other) == Result::Ok &&
                     submit_job(core, releases) == Result::Ok);
    const StepResult first = core.step();
    uint64_t gate_value = 0, done_value = 0, blocked_value = 0;
    EXPECT_NAMED("wait_blocks_until_event_reached",
                 first == StepResult::JobFinished && core.interrupt() == Result::Ok &&
                     core.event_value(gate, &gate_value) == Result::Ok && gate_value == 0 &&
                     core.event_value(done, &done_value) == Result::Ok && done_value == 0);
    EXPECT_NAMED("wait_other_ready_job_runs",
                 core.event_value(blocked, &blocked_value) == Result::Ok && blocked_value == 1);
    const StepResult second = core.step();
    EXPECT_NAMED("wait_release_signaled_gate",
                 second == StepResult::JobFinished && core.interrupt() == Result::Ok &&
                     core.event_value(gate, &gate_value) == Result::Ok && gate_value == 3 &&
                     core.event_value(done, &done_value) == Result::Ok && done_value == 0);
    const StepResult third = core.step();
    EXPECT_NAMED("wait_job_starts_after_gate",
                 third == StepResult::Progressed &&
                     core.event_value(done, &done_value) == Result::Ok && done_value == 0);
    const StepResult fourth = core.step();
    EXPECT_NAMED("wait_job_completes",
                 fourth == StepResult::JobFinished && core.interrupt() == Result::Ok &&
                     core.event_value(done, &done_value) == Result::Ok && done_value == 1);

    /* A still-blocked job does not hold another queue's ready job up. */
    JobDesc waits_again = make_job(q_wait, 1);
    waits_again.wait_count = 1;
    waits_again.waits[0] = {gate, 10};
    JobDesc other2 = make_job(q_other, 1);
    other2.signal_count = 1;
    other2.signals[0] = {blocked, 2};
    EXPECT_NAMED("wait_still_blocked_submit",
                 submit_job(core, waits_again) == Result::Ok &&
                     submit_job(core, other2) == Result::Ok);
    EXPECT_NAMED("wait_other_job_runs_again",
                 core.step() == StepResult::JobFinished && core.interrupt() == Result::Ok &&
                     core.event_value(blocked, &blocked_value) == Result::Ok &&
                     blocked_value == 2 && core.ring_busy() == false);
    EXPECT_NAMED("wait_still_blocked_not_runnable",
                 core.step() == StepResult::Idle && core.destroy_queue(q_wait) == Result::Busy);
    EXPECT_NAMED("wait_cleanup",
                 core.signal_event(gate, 10) == Result::Ok &&
                     core.step() == StepResult::JobFinished && core.interrupt() == Result::Ok &&
                     core.destroy_queue(q_wait) == Result::Ok &&
                     core.destroy_queue(q_other) == Result::Ok &&
                     core.close_program(p) == Result::Ok &&
                     core.release_event(gate) == Result::Ok &&
                     core.release_event(done) == Result::Ok &&
                     core.release_event(blocked) == Result::Ok && core.live_objects() == 0);
}

void test_queue_reached_dependency_gate()
{
    SingleRingGpuCore core;
    Handle p{}, q{}, gate{}, j1_done{}, j2_done{};
    EXPECT_NAMED("queue_gate_setup",
                 core.init(make_config()) == Result::Ok &&
                     core.open_program(false, &p) == Result::Ok &&
                     core.open_queue(p, &q) == Result::Ok &&
                     core.open_event(0, &gate) == Result::Ok &&
                     core.open_event(0, &j1_done) == Result::Ok &&
                     core.open_event(0, &j2_done) == Result::Ok);

    JobDesc j1 = make_job(q, 1);
    j1.wait_count = 1;
    j1.waits[0] = {gate, 1};
    j1.signal_count = 1;
    j1.signals[0] = {j1_done, 1};
    /* j2 has no event wait of its own; only the queue predecessor reached gate
     * (q->reached >= j2.value - 1) can stop it overtaking blocked j1. */
    JobDesc j2 = make_job(q, 1);
    j2.signal_count = 1;
    j2.signals[0] = {j2_done, 1};
    uint64_t v1 = 0, v2 = 0;
    EXPECT_NAMED("queue_gate_submit_two",
                 submit_job(core, j1, &v1) == Result::Ok && v1 == 1 &&
                     submit_job(core, j2, &v2) == Result::Ok && v2 == 2);

    uint64_t j2_val = 99;
    EXPECT_NAMED("queue_reached_blocks_later_same_queue_job",
                 core.step() == StepResult::Idle && !core.ring_busy() &&
                     core.event_value(j2_done, &j2_val) == Result::Ok && j2_val == 0);

    QueueStatus status{};
    EXPECT_NAMED("queue_gate_predecessor_first",
                 core.signal_event(gate, 1) == Result::Ok &&
                     core.step() == StepResult::JobFinished &&
                     core.interrupt() == Result::Ok &&
                     core.queue_status(q, &status) == Result::Ok &&
                     status.reached == 1 && core.event_value(j2_done, &j2_val) == Result::Ok &&
                     j2_val == 0);
    EXPECT_NAMED("queue_gate_successor_after_predecessor",
                 core.step() == StepResult::JobFinished &&
                     core.interrupt() == Result::Ok &&
                     core.queue_status(q, &status) == Result::Ok &&
                     status.reached == 2 && core.event_value(j2_done, &j2_val) == Result::Ok &&
                     j2_val == 1);
    EXPECT_NAMED("queue_gate_cleanup",
                 core.destroy_queue(q) == Result::Ok &&
                     core.close_program(p) == Result::Ok &&
                     core.release_event(gate) == Result::Ok &&
                     core.release_event(j1_done) == Result::Ok &&
                     core.release_event(j2_done) == Result::Ok && core.live_objects() == 0);
}

void test_tick_hang()
{
    {
        SingleRingGpuCore core;
        Handle p{}, q{};
        EXPECT_NAMED("tick_setup",
                     core.init(make_config(64, 8, 16, 16, 2)) == Result::Ok &&
                         core.open_program(false, &p) == Result::Ok &&
                         core.open_queue(p, &q) == Result::Ok);
        EXPECT_NAMED("tick_job_submit",
                     submit_job(core, make_job(q, 10)) == Result::Ok &&
                         core.step() == StepResult::Progressed);
        EXPECT_NAMED("tick_reports_hang_once_at_threshold",
                     core.tick() == true && core.tick() == true && core.tick() == false &&
                         core.ring_failures() == 1 && core.hung() && core.ring_busy() &&
                         core.tick() == true && core.ring_failures() == 1);
        RecoverResult rr{};
        EXPECT_NAMED("tick_hang_recover",
                     core.recover(true, &rr) == Result::Ok && rr.skipped_culprit &&
                         rr.replayed == false && core.hung() == false && core.ring_busy() == false);
        EXPECT_NAMED("tick_cleanup",
                     core.destroy_queue(q) == Result::Ok && core.close_program(p) == Result::Ok &&
                         core.live_objects() == 0);
    }
    {
        SingleRingGpuCore core;
        Handle p{}, q{};
        EXPECT_NAMED("tick_custom_setup",
                     core.init(make_config(64, 8, 16, 16, 3)) == Result::Ok &&
                         core.open_program(false, &p) == Result::Ok &&
                         core.open_queue(p, &q) == Result::Ok &&
                         submit_job(core, make_job(q, 5)) == Result::Ok &&
                         core.step() == StepResult::Progressed);
        bool probe = false;
        core.set_progress_probe([&probe]() { return probe; });
        EXPECT_NAMED("tick_custom_probe_threshold_and_reset",
                     core.tick() == true && core.tick() == true && core.tick() == false &&
                         core.ring_failures() == 1 && core.tick() == true &&
                         core.ring_failures() == 1);
        probe = true;
        EXPECT_NAMED("tick_custom_probe_progress_resets",
                     core.tick() == true && core.ring_failures() == 1 && !core.hung());
        probe = false;
        EXPECT_NAMED("tick_custom_probe_second_hang",
                     core.tick() == true && core.tick() == true && core.tick() == false &&
                         core.ring_failures() == 2);
        RecoverResult rr{};
        EXPECT_NAMED("tick_custom_cleanup",
                     core.recover(true, &rr) == Result::Ok &&
                         core.destroy_queue(q) == Result::Ok &&
                         core.close_program(p) == Result::Ok && core.live_objects() == 0);
    }
    {
        SingleRingGpuCore core;
        Handle p{}, q{};
        EXPECT_NAMED("tick_finite_setup",
                     core.init(make_config(64, 8, 16, 16, 2)) == Result::Ok &&
                         core.open_program(false, &p) == Result::Ok &&
                         core.open_queue(p, &q) == Result::Ok &&
                         submit_job(core, make_job(q, 4)) == Result::Ok);
        bool healthy = true;
        for (int i = 0; i < 3; ++i) {
            healthy = healthy && core.step() == StepResult::Progressed && core.tick() == true;
        }
        healthy = healthy && core.step() == StepResult::JobFinished && core.tick() == true;
        EXPECT_NAMED("tick_finite_job_never_reports_hang",
                     healthy && core.ring_failures() == 0 && !core.hung() &&
                         core.interrupt() == Result::Ok && core.destroy_queue(q) == Result::Ok &&
                         core.close_program(p) == Result::Ok && core.live_objects() == 0);
    }
}

void test_recover_rules()
{
    {
        SingleRingGpuCore core;
        Handle p{}, q{}, e{};
        EXPECT_NAMED("recover_replay_setup",
                     core.init(make_config()) == Result::Ok &&
                         core.open_program(false, &p) == Result::Ok &&
                         core.open_queue(p, &q) == Result::Ok &&
                         core.open_event(0, &e) == Result::Ok);
        JobDesc job = make_job(q, 3);
        job.signal_count = 1;
        job.signals[0] = {e, 9};
        EXPECT_NAMED("recover_replay_submit",
                     submit_job(core, job) == Result::Ok &&
                         core.step() == StepResult::Progressed);
        RecoverResult rr{};
        EXPECT_NAMED("recover_replay_unblamed_job",
                     core.recover(false, &rr) == Result::Ok && !rr.skipped_culprit &&
                         rr.replayed && !core.ring_busy());
        QueueStatus status{};
        EXPECT_NAMED("recover_replay_queue_unchanged",
                     core.queue_status(q, &status) == Result::Ok && status.reached == 0 &&
                         status.fault_value == 0);
        uint64_t ev = 0;
        EXPECT_NAMED("recover_replay_reruns_from_start",
                     core.step() == StepResult::Progressed &&
                         core.step() == StepResult::Progressed &&
                         core.step() == StepResult::JobFinished && core.interrupt() == Result::Ok &&
                         core.event_value(e, &ev) == Result::Ok && ev == 9);

        /* The same job stood through one unblamed recovery; the next unblamed
         * recovery must treat it as the culprit. */
        JobDesc job2 = make_job(q, 5);
        job2.signal_count = 1;
        job2.signals[0] = {e, 10};
        EXPECT_NAMED("recover_stood_submit",
                     submit_job(core, job2) == Result::Ok &&
                         core.step() == StepResult::Progressed &&
                         core.recover(false, &rr) == Result::Ok && rr.replayed &&
                         core.step() == StepResult::Progressed);
        EXPECT_NAMED("recover_stood_skipped_second_time",
                     core.recover(false, &rr) == Result::Ok && rr.skipped_culprit &&
                         rr.fault_value == 2 && core.event_value(e, &ev) == Result::Ok &&
                         ev == 10 && core.queue_status(q, &status) == Result::Ok &&
                         status.reached == 2 && status.fault_value == 2 &&
                         core.step() == StepResult::Idle);
        EXPECT_NAMED("recover_replay_cleanup",
                     core.destroy_queue(q) == Result::Ok && core.close_program(p) == Result::Ok &&
                         core.release_event(e) == Result::Ok && core.live_objects() == 0);
    }
    {
        SingleRingGpuCore core;
        Handle p_bad{}, q_bad{}, p_good{}, q_good{}, done_bad{}, done_good{};
        EXPECT_NAMED("recover_blame_setup",
                     core.init(make_config()) == Result::Ok &&
                         core.open_program(false, &p_bad) == Result::Ok &&
                         core.open_queue(p_bad, &q_bad) == Result::Ok &&
                         core.open_program(false, &p_good) == Result::Ok &&
                         core.open_queue(p_good, &q_good) == Result::Ok &&
                         core.open_event(0, &done_bad) == Result::Ok &&
                         core.open_event(0, &done_good) == Result::Ok);
        JobDesc bad = make_job(q_bad, 10);
        bad.signal_count = 1;
        bad.signals[0] = {done_bad, 7};
        JobDesc good = make_job(q_good, 1);
        good.signal_count = 1;
        good.signals[0] = {done_good, 1};
        EXPECT_NAMED("recover_blame_submit",
                     submit_job(core, bad) == Result::Ok && submit_job(core, good) == Result::Ok &&
                         core.step() == StepResult::Progressed);
        RecoverResult rr{};
        EXPECT_NAMED("recover_blame_skips_culprit_and_signals",
                     core.recover(true, &rr) == Result::Ok && rr.skipped_culprit &&
                         rr.fault_value == 1 && !rr.replayed);
        QueueStatus status{};
        uint64_t ev = 0;
        EXPECT_NAMED("recover_blame_marks_fault_and_reached",
                     core.queue_status(q_bad, &status) == Result::Ok && status.reached == 1 &&
                         status.fault_value == 1 && core.event_value(done_bad, &ev) == Result::Ok &&
                         ev == 7 && core.ring_busy() == false);
        EXPECT_NAMED("recover_blame_other_program_continues",
                     core.step() == StepResult::JobFinished && core.interrupt() == Result::Ok &&
                         core.event_value(done_good, &ev) == Result::Ok && ev == 1);
        EXPECT_NAMED("recover_blame_cleanup",
                     core.destroy_queue(q_bad) == Result::Ok &&
                         core.destroy_queue(q_good) == Result::Ok &&
                         core.close_program(p_bad) == Result::Ok &&
                         core.close_program(p_good) == Result::Ok &&
                         core.release_event(done_bad) == Result::Ok &&
                         core.release_event(done_good) == Result::Ok && core.live_objects() == 0);
    }
    {
        SingleRingGpuCore core;
        Handle p{}, q{}, e{};
        EXPECT_NAMED("recover_closed_setup",
                     core.init(make_config()) == Result::Ok &&
                         core.open_program(false, &p) == Result::Ok &&
                         core.open_queue(p, &q) == Result::Ok &&
                         core.open_event(0, &e) == Result::Ok);
        JobDesc job = make_job(q, 5);
        job.signal_count = 1;
        job.signals[0] = {e, 1};
        EXPECT_NAMED("recover_closed_job_in_flight",
                     submit_job(core, job) == Result::Ok &&
                         core.step() == StepResult::Progressed &&
                         core.close_program(p) == Result::Ok);
        RecoverResult rr{};
        uint64_t ev = 0;
        QueueStatus status{};
        EXPECT_NAMED("recover_skips_closed_program_job",
                     core.recover(false, &rr) == Result::Ok && rr.skipped_culprit &&
                         !rr.replayed && rr.fault_value == 1 && core.ring_busy() == false &&
                         core.queue_status(q, &status) == Result::Ok && status.reached == 1 &&
                         status.fault_value == 1 && core.event_value(e, &ev) == Result::Ok &&
                         ev == 1 && core.step() == StepResult::Idle);
        EXPECT_NAMED("recover_closed_cleanup",
                     core.destroy_queue(q) == Result::Ok && core.release_event(e) == Result::Ok &&
                         core.live_objects() == 0);
    }
}

void test_close_and_refcounts()
{
    {
        SingleRingGpuCore core;
        EXPECT_NAMED("close_setup",
                     core.init(make_config(2, 2, 2, 2)) == Result::Ok);
        Handle p{}, q{}, e{}, job_e{};
        EXPECT_NAMED("close_open_objects",
                     core.open_program(false, &p) == Result::Ok &&
                         core.open_queue(p, &q) == Result::Ok &&
                         core.open_event(0, &e) == Result::Ok &&
                         core.open_event(0, &job_e) == Result::Ok);
        JobDesc job = make_job(q, 2);
        job.signal_count = 1;
        job.signals[0] = {job_e, 5};
        EXPECT_NAMED("close_submit",
                     submit_job(core, job) == Result::Ok && core.live_jobs() == 1);
        EXPECT_NAMED("close_program_marks_pending_skipped",
                     core.close_program(p) == Result::Ok &&
                         core.destroy_queue(q) == Result::Busy);
        QueueStatus status{};
        EXPECT_NAMED("close_pending_skipped_finishes_without_work",
                     core.step() == StepResult::JobFinished &&
                         core.queue_status(q, &status) == Result::Ok);
        uint64_t ev = 0;
        EXPECT_NAMED("close_pending_skipped_retires",
                     core.interrupt() == Result::Ok && core.live_jobs() == 0 &&
                         core.queue_status(q, &status) == Result::Ok && status.reached == 1 &&
                         status.fault_value == 1 && core.event_value(job_e, &ev) == Result::Ok &&
                         ev == 5);
        EXPECT_NAMED("close_cleanup",
                     core.destroy_queue(q) == Result::Ok &&
                         core.release_event(e) == Result::Ok &&
                         core.release_event(job_e) == Result::Ok &&
                         core.destroy_queue(q) == Result::InvalidHandle &&
                         core.release_event(e) == Result::InvalidHandle &&
                         core.close_program(p) == Result::InvalidHandle &&
                         core.live_objects() == 0);
    }
    {
        SingleRingGpuCore core;
        Handle p{}, q{}, e{};
        EXPECT_NAMED("closed_submit_setup",
                     core.init(make_config()) == Result::Ok &&
                         core.open_program(false, &p) == Result::Ok &&
                         core.open_queue(p, &q) == Result::Ok &&
                         core.open_event(0, &e) == Result::Ok &&
                         core.close_program(p) == Result::Ok);
        EXPECT_NAMED("submit_to_closed_program_queue_rejected",
                     submit_job(core, make_job(q, 1)) == Result::Closed &&
                         core.destroy_queue(q) == Result::Ok &&
                         core.release_event(e) == Result::Ok && core.live_objects() == 0);
    }
    {
        SingleRingGpuCore core;
        Handle p{}, q{}, e{};
        EXPECT_NAMED("event_ref_setup",
                     core.init(make_config()) == Result::Ok &&
                         core.open_program(false, &p) == Result::Ok &&
                         core.open_queue(p, &q) == Result::Ok &&
                         core.open_event(0, &e) == Result::Ok);
        JobDesc job = make_job(q, 1);
        job.signal_count = 1;
        job.signals[0] = {e, 1};
        EXPECT_NAMED("event_released_while_job_holds_ref",
                     submit_job(core, job) == Result::Ok &&
                         core.release_event(e) == Result::Ok && core.live_events() == 1 &&
                         core.signal_event(e, 2) == Result::InvalidHandle);
        EXPECT_NAMED("event_ref_freed_after_retire",
                     core.step() == StepResult::JobFinished && core.interrupt() == Result::Ok &&
                         core.live_events() == 0 && core.destroy_queue(q) == Result::Ok &&
                         core.close_program(p) == Result::Ok && core.live_objects() == 0);
    }
    {
        SingleRingGpuCore core;
        EXPECT_NAMED("limits_setup", core.init(make_config(1, 1, 1, 1)) == Result::Ok);
        Handle p{}, p2{}, q{}, q2{}, e{}, e2{};
        EXPECT_NAMED("limits_program_capacity",
                     core.open_program(false, &p) == Result::Ok &&
                         core.open_program(false, &p2) == Result::NoResources &&
                         core.live_programs() == 1);
        EXPECT_NAMED("limits_queue_capacity",
                     core.open_queue(p, &q) == Result::Ok &&
                         core.open_queue(p, &q2) == Result::NoResources &&
                         core.live_queues() == 1);
        EXPECT_NAMED("limits_event_capacity",
                     core.open_event(0, &e) == Result::Ok &&
                         core.open_event(0, &e2) == Result::NoResources &&
                         core.live_events() == 1);
        uint64_t value = 0;
        EXPECT_NAMED("limits_job_capacity",
                     submit_job(core, make_job(q, 1), &value) == Result::Ok && value == 1 &&
                         submit_job(core, make_job(q, 1)) == Result::NoResources);

        JobDesc desc = make_job(q, 1);
        desc.version = kCoreVersion + 1;
        EXPECT_NAMED("desc_version_mismatch_rejected",
                     core.submit_job(desc) == Result::BadDescVersion);
        desc = make_job(q, 1);
        desc.struct_size = static_cast<uint32_t>(sizeof(JobDesc) - 1);
        EXPECT_NAMED("desc_size_mismatch_rejected",
                     core.submit_job(desc) == Result::BadDescSize);
        desc = make_job(q, 0);
        EXPECT_NAMED("desc_zero_work_rejected",
                     core.submit_job(desc) == Result::InvalidArgument);
        desc = make_job(q, kModelMaxWorkUnits + 1);
        EXPECT_NAMED("desc_oversize_work_rejected",
                     core.submit_job(desc) == Result::InvalidArgument);
        desc = make_job(q, 1);
        desc.wait_count = kMaxWaits + 1;
        EXPECT_NAMED("desc_oversize_wait_count_rejected",
                     core.submit_job(desc) == Result::InvalidArgument);
        desc = make_job(q, 1);
        desc.signal_count = kMaxSignals + 1;
        EXPECT_NAMED("desc_oversize_signal_count_rejected",
                     core.submit_job(desc) == Result::InvalidArgument);
        desc = make_job(q, 1);
        desc.wait_count = 1;
        desc.waits[0] = {Handle{123, 4}, 1};
        EXPECT_NAMED("desc_invalid_wait_handle_rejected",
                     core.submit_job(desc) == Result::InvalidHandle);
        desc = make_job(q, 1);
        desc.signal_count = 1;
        desc.signals[0] = {Handle{123, 4}, 1};
        EXPECT_NAMED("desc_invalid_signal_handle_rejected",
                     core.submit_job(desc) == Result::InvalidHandle);
        EXPECT_NAMED("failed_submits_do_not_corrupt_state",
                     core.live_jobs() == 1 && core.step() == StepResult::JobFinished &&
                         core.interrupt() == Result::Ok && core.destroy_queue(q) == Result::Ok &&
                         core.close_program(p) == Result::Ok && core.release_event(e) == Result::Ok &&
                         core.live_objects() == 0);
    }
}

std::vector<int> run_deterministic_trace()
{
    std::vector<int> trace;
    SingleRingGpuCore core;
    Handle p1{}, p2{}, q1{}, q2{}, e1{}, e2{};
    if (core.init(make_config()) != Result::Ok ||
        core.open_program(false, &p1) != Result::Ok ||
        core.open_program(true, &p2) != Result::Ok ||
        core.open_queue(p1, &q1) != Result::Ok || core.open_queue(p2, &q2) != Result::Ok ||
        core.open_event(0, &e1) != Result::Ok || core.open_event(0, &e2) != Result::Ok) {
        return {-1};
    }
    JobDesc job1 = make_job(q1, 2);
    job1.signal_count = 1;
    job1.signals[0] = {e1, 1};
    JobDesc job2 = make_job(q2, 1);
    job2.signal_count = 1;
    job2.signals[0] = {e2, 1};
    if (submit_job(core, job1) != Result::Ok || submit_job(core, job2) != Result::Ok) {
        return {-2};
    }
    bool progressed = true;
    while (progressed) {
        const StepResult r = core.step();
        trace.push_back(static_cast<int>(r));
        progressed = false;
        if (r != StepResult::Idle) {
            progressed = true;
            if (r == StepResult::JobFinished) {
                trace.push_back(100 + static_cast<int>(core.interrupt()));
            }
        }
    }
    uint64_t v1 = 0, v2 = 0;
    if (core.event_value(e1, &v1) == Result::Ok) trace.push_back(static_cast<int>(v1));
    if (core.event_value(e2, &v2) == Result::Ok) trace.push_back(static_cast<int>(v2));
    return trace;
}

void test_determinism()
{
    const std::vector<int> a = run_deterministic_trace();
    const std::vector<int> b = run_deterministic_trace();
    EXPECT_NAMED("deterministic_trace_repeatable", !a.empty() && a == b && a[0] != -1);
}

}  // namespace

int main()
{
    test_config_and_handles();
    test_queue_order_and_events();
    test_desktop_job_boundary_priority();
    test_fairness_and_queue_round_robin();
    test_wait_gate();
    test_queue_reached_dependency_gate();
    test_tick_hang();
    test_recover_rules();
    test_close_and_refcounts();
    test_determinism();
    if (failures == 0) {
        std::printf("gpu_pre_core: ok (%d checks)\n", checks);
        return 0;
    }
    std::fprintf(stderr, "gpu_pre_core: %d/%d checks failed\n", failures, checks);
    return 1;
}
