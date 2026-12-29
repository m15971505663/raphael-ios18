/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for the T-M1-24 kernel log ring/sink contract.
 *
 * These checks catch: lost/reordered records, uncounted ring overflow,
 * missing NUL termination/truncation, invalid level/text accepted, sink
 * failure silently dropping or double-sending records, flush retrying
 * internally after a failure, and no-sink flush dropping pending records.
 */
#include <stdio.h>
#include <string.h>

#include "raphael_kernel_log.h"

static int failures;

static void check(int condition, const char *defect)
{
    if (!condition) {
        fprintf(stderr, "FAIL: %s\n", defect);
        failures++;
    }
}

struct sink_state {
    int calls;
    int fail_at_call;
    uint32_t sequences[64];
    uint32_t levels[64];
    char texts[64][RAPHAEL_KERNEL_LOG_TEXT_MAX];
};

static int test_sink(void *ctx, const struct raphael_kernel_log_record *record)
{
    struct sink_state *state = (struct sink_state *)ctx;

    state->calls++;
    if (state->fail_at_call > 0 && state->calls == state->fail_at_call) {
        return -1;
    }
    if (state->calls <= 64) {
        state->sequences[state->calls - 1] = record->sequence;
        state->levels[state->calls - 1] = record->level;
        memset(state->texts[state->calls - 1], 0, RAPHAEL_KERNEL_LOG_TEXT_MAX);
        memcpy(state->texts[state->calls - 1], record->text,
               strlen(record->text) + 1u);
    }
    return 0;
}

static void test_emit_pop_and_overflow(void)
{
    struct raphael_kernel_log_record record;
    uint32_t index;
    char long_text[RAPHAEL_KERNEL_LOG_TEXT_MAX + 32u];

    raphael_kernel_log_reset();
    check(raphael_kernel_log_pending() == 0u,
          "reset did not leave log empty");
    check(raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_ERR_EMPTY,
          "pop of empty log must fail with ERR_EMPTY");
    check(raphael_kernel_log_emit(RAPHAEL_KERNEL_LOG_INFO, NULL) ==
              RAPHAEL_KERNEL_LOG_ERR_INVALID_ARGUMENT,
          "NULL text must be rejected");
    check(raphael_kernel_log_emit((enum raphael_kernel_log_level)7, "x") ==
              RAPHAEL_KERNEL_LOG_ERR_INVALID_ARGUMENT,
          "unknown level must be rejected");
    check(raphael_kernel_log_pending() == 0u,
          "invalid emit must not enqueue a record");

    check(raphael_kernel_log_emit(RAPHAEL_KERNEL_LOG_INFO, "first") ==
              RAPHAEL_KERNEL_LOG_OK,
          "first emit failed");
    check(raphael_kernel_log_emit(RAPHAEL_KERNEL_LOG_WARN, "second") ==
              RAPHAEL_KERNEL_LOG_OK,
          "second emit failed");
    check(raphael_kernel_log_pending() == 2u &&
              raphael_kernel_log_next_sequence() == 2u,
          "pending/sequence counters wrong after two emits");

    for (index = 0u; index < RAPHAEL_KERNEL_LOG_TEXT_MAX + 16u; index++) {
        long_text[index] = 'a';
    }
    long_text[RAPHAEL_KERNEL_LOG_TEXT_MAX + 16u] = '\0';
    check(raphael_kernel_log_emit(RAPHAEL_KERNEL_LOG_ERROR, long_text) ==
              RAPHAEL_KERNEL_LOG_OK,
          "long text emit failed");
    check(raphael_kernel_log_pending() == 3u,
          "long text not enqueued");

    check(raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_OK &&
              record.sequence == 0u &&
              record.level == RAPHAEL_KERNEL_LOG_INFO &&
              strcmp(record.text, "first") == 0,
          "FIFO pop #1 lost/reordered record");
    check(raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_OK &&
              record.sequence == 1u &&
              record.level == RAPHAEL_KERNEL_LOG_WARN &&
              strcmp(record.text, "second") == 0,
          "FIFO pop #2 lost/reordered record");
    check(raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_OK &&
              record.sequence == 2u &&
              record.level == RAPHAEL_KERNEL_LOG_ERROR,
          "FIFO pop #3 lost/reordered record");
    check(strlen(record.text) == RAPHAEL_KERNEL_LOG_TEXT_MAX - 1u,
          "long text was not truncated to capacity-1");
    check(raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_ERR_EMPTY,
          "queue should be empty after popping three records");

    raphael_kernel_log_reset();
    for (index = 0u; index < 40u; index++) {
        char text[16u];
        text[0] = 'x';
        text[1] = (char)('0' + (index % 10u));
        text[2] = '\0';
        check(raphael_kernel_log_emit(RAPHAEL_KERNEL_LOG_INFO, text) ==
                  RAPHAEL_KERNEL_LOG_OK,
              "ring fill emit failed");
    }
    check(raphael_kernel_log_pending() == RAPHAEL_KERNEL_LOG_CAPACITY,
          "ring must hold exactly capacity pending records");
    check(raphael_kernel_log_dropped() ==
              40u - RAPHAEL_KERNEL_LOG_CAPACITY,
          "overflow drops must be counted");
    check(raphael_kernel_log_next_sequence() == RAPHAEL_KERNEL_LOG_CAPACITY,
          "dropped records must not consume sequence numbers");
    check(raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_OK &&
              record.sequence == 0u && strcmp(record.text, "x0") == 0,
          "ring overflow must keep the oldest records");
}

static void test_sink_flush_and_failure(void)
{
    struct sink_state state;
    struct raphael_kernel_log_sink sink;
    struct raphael_kernel_log_record record;
    uint32_t index;

    memset(&state, 0, sizeof state);
    sink.ctx = &state;
    sink.emit = test_sink;

    raphael_kernel_log_reset();
    check(raphael_kernel_log_flush() == RAPHAEL_KERNEL_LOG_OK,
          "flush of empty queue without sink must be OK");
    check(raphael_kernel_log_emit(RAPHAEL_KERNEL_LOG_INFO, "boot") ==
              RAPHAEL_KERNEL_LOG_OK,
          "emit before sink failed");
    check(raphael_kernel_log_flush() == RAPHAEL_KERNEL_LOG_ERR_NO_SINK,
          "flush with pending records and no sink must fail");
    check(raphael_kernel_log_pending() == 1u,
          "failed no-sink flush must keep records queued");

    raphael_kernel_log_set_sink(&sink);
    check(raphael_kernel_log_emit(RAPHAEL_KERNEL_LOG_INFO, "one") ==
              RAPHAEL_KERNEL_LOG_OK,
          "emit one failed");
    check(raphael_kernel_log_emit(RAPHAEL_KERNEL_LOG_INFO, "two") ==
              RAPHAEL_KERNEL_LOG_OK,
          "emit two failed");
    state.fail_at_call = 2;
    check(raphael_kernel_log_flush() == RAPHAEL_KERNEL_LOG_ERR_SINK,
          "sink failure must propagate");
    check(state.calls == 2,
          "flush must stop at first sink failure without internal retry");
    check(raphael_kernel_log_pending() == 2u,
          "failed record and later records must remain queued");

    /* No internal retry happened; caller explicitly flushes again. */
    check(state.calls == 2,
          "flush must not retry on its own after returning");
    state.fail_at_call = 0;
    check(raphael_kernel_log_flush() == RAPHAEL_KERNEL_LOG_OK,
          "retry flush after clearing failure should succeed");
    check(state.calls == 4,
          "retry must re-send the failed record and the remaining record");
    check(state.sequences[0] == 0u && state.sequences[2] == 1u &&
              state.sequences[3] == 2u,
          "failed record must be re-sent first, then later records in order");
    check(strcmp(state.texts[0], "boot") == 0 &&
              strcmp(state.texts[2], "one") == 0 &&
              strcmp(state.texts[3], "two") == 0,
          "flush ordering/text mismatch");
    check(raphael_kernel_log_pending() == 0u,
          "successful flush must release all records");
    check(raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_ERR_EMPTY,
          "log must be empty after successful flush");

    /* Clearing sink keeps new records queued. */
    raphael_kernel_log_set_sink(NULL);
    for (index = 0u; index < 3u; index++) {
        check(raphael_kernel_log_emit(RAPHAEL_KERNEL_LOG_INFO, "queued") ==
                  RAPHAEL_KERNEL_LOG_OK,
              "emit after sink clear failed");
    }
    check(raphael_kernel_log_flush() == RAPHAEL_KERNEL_LOG_ERR_NO_SINK &&
              raphael_kernel_log_pending() == 3u,
          "cleared sink must fail flush and preserve records");
}

int main(void)
{
    test_emit_pop_and_overflow();
    test_sink_flush_and_failure();
    if (failures != 0) {
        fprintf(stderr, "kernel_log_host: %d failure(s)\n", failures);
        return 1;
    }
    printf("kernel_log_host: all checks passed\n");
    return 0;
}
