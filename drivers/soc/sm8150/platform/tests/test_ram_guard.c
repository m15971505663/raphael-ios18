/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for the T-M1-36 RAM auto-fastboot watchdog guard core.
 *
 * Each check names the defect it catches:
 *   - invalid arguments reaching any injected IO callback;
 *   - wrong pure timeout/ticks arithmetic (32764 Hz, 0xFFFFF tick cap);
 *   - wrong bootloader plan consumption or any immediate reset trigger;
 *   - wrong PON spare RMW masking (bit 0 preserved), revision-dependent
 *     enable register selection (rev 0 -> 0x85a, rev 1 -> 0x85b), reset
 *     type nibble update/high-bit preservation and delay range;
 *   - wrong watchdog arm order/addresses/values or missing barrier;
 *   - disarm writing a non-zero enable value;
 *   - failure paths that continue configuration, skip disarm or lose the
 *     original error status;
 *   - non-determinism/state leakage across repeated arm/disarm calls.
 */
#include <stdio.h>
#include <string.h>

#include "power_policy.h"
#include "sm8150_platform.h"
#include "sm8150_ram_guard.h"

enum mock_op_kind {
    MOCK_OP_SPMI_READ = 0,
    MOCK_OP_SPMI_WRITE = 1,
    MOCK_OP_WRITE32 = 2,
    MOCK_OP_DELAY = 3,
    MOCK_OP_BARRIER = 4,
};

struct mock_op {
    enum mock_op_kind kind;
    uint8_t usid;
    uint16_t addr;
    uint64_t waddr;
    uint32_t value;
    uint32_t min_us;
    uint32_t max_us;
    uint8_t data[8];
    size_t len;
    bool failed;
};

struct mock {
    uint8_t regs[0x1000];
    struct mock_op log[256];
    size_t log_count;
    size_t seq;
    size_t fail_at;
};

static struct mock mock;
static int failures;
static int checks_run;

static void check(int condition, const char *name)
{
    checks_run++;
    if (!condition) {
        fprintf(stderr, "FAIL %s\n", name);
        failures++;
    }
}

static void reset_mock(void)
{
    memset(&mock, 0, sizeof(mock));
}

static int mock_spmi_read(void *ctx, uint8_t usid, uint16_t addr,
                          uint8_t *buf, size_t len);
static int mock_spmi_write(void *ctx, uint8_t usid, uint16_t addr,
                           const uint8_t *data, size_t len);
static int mock_write32(void *ctx, uint64_t addr, uint32_t value);
static int mock_delay_us(void *ctx, uint32_t min_us, uint32_t max_us);
static int mock_barrier(void *ctx);

static void make_io(struct sm8150_ram_guard_io *io)
{
    memset(io, 0, sizeof(*io));
    io->ctx = &mock;
    io->spmi_read = mock_spmi_read;
    io->spmi_write = mock_spmi_write;
    io->write32 = mock_write32;
    io->delay_us = mock_delay_us;
    io->barrier = mock_barrier;
}

static const struct mock_op *op_at(size_t index)
{
    if (index >= mock.log_count || index >= 256u) {
        return NULL;
    }
    return &mock.log[index];
}

static bool has_op_kind(enum mock_op_kind kind)
{
    size_t index;

    for (index = 0u; index < mock.log_count; index++) {
        if (mock.log[index].kind == kind) {
            return true;
        }
    }
    return false;
}

static bool has_spmi_read(uint16_t addr)
{
    size_t index;

    for (index = 0u; index < mock.log_count; index++) {
        const struct mock_op *op = &mock.log[index];
        if (op->kind == MOCK_OP_SPMI_READ && op->addr == addr) {
            return true;
        }
    }
    return false;
}

static size_t count_spmi_writes(uint16_t addr)
{
    size_t index;
    size_t count = 0u;

    for (index = 0u; index < mock.log_count; index++) {
        const struct mock_op *op = &mock.log[index];
        if (op->kind == MOCK_OP_SPMI_WRITE && op->addr == addr) {
            count++;
        }
    }
    return count;
}

static bool has_write32(uint64_t waddr, uint32_t value, bool require_ok)
{
    size_t index;

    for (index = 0u; index < mock.log_count; index++) {
        const struct mock_op *op = &mock.log[index];
        if (op->kind == MOCK_OP_WRITE32 && op->waddr == waddr &&
            op->value == value && (!require_ok || !op->failed)) {
            return true;
        }
    }
    return false;
}

static bool has_write32_addr(uint64_t waddr)
{
    size_t index;

    for (index = 0u; index < mock.log_count; index++) {
        const struct mock_op *op = &mock.log[index];
        if (op->kind == MOCK_OP_WRITE32 && op->waddr == waddr) {
            return true;
        }
    }
    return false;
}

static bool last_two_are_disarm(void)
{
    const struct mock_op *disable;
    const struct mock_op *barrier;

    if (mock.log_count < 2u) {
        return false;
    }
    disable = op_at(mock.log_count - 2u);
    barrier = op_at(mock.log_count - 1u);
    return disable != NULL && barrier != NULL &&
           disable->kind == MOCK_OP_WRITE32 &&
           disable->waddr ==
               SM8150_RAM_GUARD_WDT_BASE + SM8150_RAM_GUARD_WDT_EN_OFFSET &&
           disable->value == SM8150_RAM_GUARD_WDT_DISABLE &&
           !disable->failed && barrier->kind == MOCK_OP_BARRIER &&
           !barrier->failed;
}

static bool only_wdt_write32_offsets(void)
{
    size_t index;

    for (index = 0u; index < mock.log_count; index++) {
        const struct mock_op *op = &mock.log[index];
        uint64_t offset;

        if (op->kind != MOCK_OP_WRITE32) {
            continue;
        }
        if (op->waddr < SM8150_RAM_GUARD_WDT_BASE) {
            return false;
        }
        offset = op->waddr - SM8150_RAM_GUARD_WDT_BASE;
        if (offset != SM8150_RAM_GUARD_WDT_EN_OFFSET &&
            offset != SM8150_RAM_GUARD_WDT_RST_OFFSET &&
            offset != SM8150_RAM_GUARD_WDT_BARK_TIME_OFFSET &&
            offset != SM8150_RAM_GUARD_WDT_BITE_TIME_OFFSET) {
            return false;
        }
    }
    return true;
}

static bool only_pon_spmi_write_addresses(void)
{
    size_t index;

    for (index = 0u; index < mock.log_count; index++) {
        const struct mock_op *op = &mock.log[index];

        if (op->kind != MOCK_OP_SPMI_WRITE) {
            continue;
        }
        if (op->addr !=
                (uint16_t)(PLATFORM_PON_BASE + PLATFORM_PON_SPARE_OFFSET) &&
            op->addr !=
                (uint16_t)(PLATFORM_PON_BASE +
                           PLATFORM_PON_RESET_CTL_OFFSET) &&
            op->addr !=
                (uint16_t)(PLATFORM_PON_BASE +
                           PLATFORM_PON_RESET_CTL2_OFFSET)) {
            return false;
        }
    }
    return true;
}

static int mock_spmi_read(void *ctx, uint8_t usid, uint16_t addr,
                          uint8_t *buf, size_t len)
{
    struct mock *m = (struct mock *)ctx;
    struct mock_op *op;
    size_t index;

    m->seq++;
    if (m->log_count >= 256u) {
        return -1;
    }
    op = &m->log[m->log_count++];
    memset(op, 0, sizeof(*op));
    op->kind = MOCK_OP_SPMI_READ;
    op->usid = usid;
    op->addr = addr;
    op->len = len;
    if (m->fail_at == m->seq) {
        op->failed = true;
        return -1;
    }
    for (index = 0u; index < len; index++) {
        uint8_t value = m->regs[(size_t)addr + index];
        buf[index] = value;
        if (index < sizeof(op->data)) {
            op->data[index] = value;
        }
    }
    return 0;
}

static int mock_spmi_write(void *ctx, uint8_t usid, uint16_t addr,
                           const uint8_t *data, size_t len)
{
    struct mock *m = (struct mock *)ctx;
    struct mock_op *op;
    size_t index;

    m->seq++;
    if (m->log_count >= 256u) {
        return -1;
    }
    op = &m->log[m->log_count++];
    memset(op, 0, sizeof(*op));
    op->kind = MOCK_OP_SPMI_WRITE;
    op->usid = usid;
    op->addr = addr;
    op->len = len;
    for (index = 0u; index < len && index < sizeof(op->data); index++) {
        op->data[index] = data[index];
    }
    if (m->fail_at == m->seq) {
        op->failed = true;
        return -1;
    }
    for (index = 0u; index < len; index++) {
        m->regs[(size_t)addr + index] = data[index];
    }
    return 0;
}

static int mock_write32(void *ctx, uint64_t addr, uint32_t value)
{
    struct mock *m = (struct mock *)ctx;
    struct mock_op *op;

    m->seq++;
    if (m->log_count >= 256u) {
        return -1;
    }
    op = &m->log[m->log_count++];
    memset(op, 0, sizeof(*op));
    op->kind = MOCK_OP_WRITE32;
    op->waddr = addr;
    op->value = value;
    if (m->fail_at == m->seq) {
        op->failed = true;
        return -1;
    }
    return 0;
}

static int mock_delay_us(void *ctx, uint32_t min_us, uint32_t max_us)
{
    struct mock *m = (struct mock *)ctx;
    struct mock_op *op;

    m->seq++;
    if (m->log_count >= 256u) {
        return -1;
    }
    op = &m->log[m->log_count++];
    memset(op, 0, sizeof(*op));
    op->kind = MOCK_OP_DELAY;
    op->min_us = min_us;
    op->max_us = max_us;
    if (m->fail_at == m->seq) {
        op->failed = true;
        return -1;
    }
    return 0;
}

static int mock_barrier(void *ctx)
{
    struct mock *m = (struct mock *)ctx;
    struct mock_op *op;

    m->seq++;
    if (m->log_count >= 256u) {
        return -1;
    }
    op = &m->log[m->log_count++];
    memset(op, 0, sizeof(*op));
    op->kind = MOCK_OP_BARRIER;
    if (m->fail_at == m->seq) {
        op->failed = true;
        return -1;
    }
    return 0;
}

static void test_argument_rejections(void)
{
    struct sm8150_ram_guard_io io;
    struct sm8150_ram_guard_io bad;

    make_io(&io);
    reset_mock();
    check(sm8150_ram_guard_arm(NULL, SM8150_RAM_GUARD_WDT_BASE, 30u) ==
                  SM8150_RAM_GUARD_ERR_INVALID_ARGUMENT &&
              mock.seq == 0u,
          "reject_null_io");
    reset_mock();
    bad = io;
    bad.spmi_read = NULL;
    check(sm8150_ram_guard_arm(&bad, SM8150_RAM_GUARD_WDT_BASE, 30u) ==
                  SM8150_RAM_GUARD_ERR_INVALID_ARGUMENT &&
              mock.seq == 0u,
          "reject_null_spmi_read");
    reset_mock();
    bad = io;
    bad.spmi_write = NULL;
    check(sm8150_ram_guard_arm(&bad, SM8150_RAM_GUARD_WDT_BASE, 30u) ==
                  SM8150_RAM_GUARD_ERR_INVALID_ARGUMENT &&
              mock.seq == 0u,
          "reject_null_spmi_write");
    reset_mock();
    bad = io;
    bad.write32 = NULL;
    check(sm8150_ram_guard_arm(&bad, SM8150_RAM_GUARD_WDT_BASE, 30u) ==
                  SM8150_RAM_GUARD_ERR_INVALID_ARGUMENT &&
              mock.seq == 0u,
          "reject_null_write32");
    reset_mock();
    bad = io;
    bad.delay_us = NULL;
    check(sm8150_ram_guard_arm(&bad, SM8150_RAM_GUARD_WDT_BASE, 30u) ==
                  SM8150_RAM_GUARD_ERR_INVALID_ARGUMENT &&
              mock.seq == 0u,
          "reject_null_delay_us");
    reset_mock();
    bad = io;
    bad.barrier = NULL;
    check(sm8150_ram_guard_arm(&bad, SM8150_RAM_GUARD_WDT_BASE, 30u) ==
                  SM8150_RAM_GUARD_ERR_INVALID_ARGUMENT &&
              mock.seq == 0u,
          "reject_null_barrier");
    reset_mock();
    check(sm8150_ram_guard_arm(&io, 0u, 30u) ==
                  SM8150_RAM_GUARD_ERR_INVALID_ARGUMENT &&
              mock.seq == 0u,
          "reject_wdt_base_zero");
    reset_mock();
    check(sm8150_ram_guard_arm(&io, SM8150_RAM_GUARD_WDT_BASE + 2u, 30u) ==
                  SM8150_RAM_GUARD_ERR_INVALID_ARGUMENT &&
              mock.seq == 0u,
          "reject_wdt_base_unaligned");
    reset_mock();
    check(sm8150_ram_guard_arm(&io, SM8150_RAM_GUARD_WDT_BASE, 0u) ==
                  SM8150_RAM_GUARD_ERR_INVALID_ARGUMENT &&
              mock.seq == 0u,
          "reject_timeout_zero");
    reset_mock();
    check(sm8150_ram_guard_arm(&io, SM8150_RAM_GUARD_WDT_BASE, 33u) ==
                  SM8150_RAM_GUARD_ERR_INVALID_ARGUMENT &&
              mock.seq == 0u,
          "reject_timeout_above_max");
    reset_mock();
    check(sm8150_ram_guard_disarm(NULL, SM8150_RAM_GUARD_WDT_BASE) ==
                  SM8150_RAM_GUARD_ERR_INVALID_ARGUMENT &&
              mock.seq == 0u,
          "reject_disarm_null_io");
    reset_mock();
    bad = io;
    bad.barrier = NULL;
    check(sm8150_ram_guard_disarm(&bad, SM8150_RAM_GUARD_WDT_BASE) ==
                  SM8150_RAM_GUARD_ERR_INVALID_ARGUMENT &&
              mock.seq == 0u,
          "reject_disarm_null_callback");
    reset_mock();
    check(sm8150_ram_guard_disarm(&io, 0u) ==
                  SM8150_RAM_GUARD_ERR_INVALID_ARGUMENT &&
              mock.seq == 0u,
          "reject_disarm_wdt_base_zero");
    reset_mock();
    check(sm8150_ram_guard_disarm(&io, SM8150_RAM_GUARD_WDT_BASE + 1u) ==
                  SM8150_RAM_GUARD_ERR_INVALID_ARGUMENT &&
              mock.seq == 0u,
          "reject_disarm_wdt_base_unaligned");
    reset_mock();
    check(mock.seq == 0u, "reject_calls_made_zero");
}

static void test_pure_arithmetic(void)
{
    check(sm8150_ram_guard_max_timeout_s() == 32u, "max_timeout_is_32");
    check(sm8150_ram_guard_timeout_ticks(1u) == 32764ull,
          "ticks_one_second");
    check(sm8150_ram_guard_timeout_ticks(32u) == 1048448ull,
          "ticks_max_timeout");
    check(sm8150_ram_guard_timeout_ticks(32u) <=
              SM8150_RAM_GUARD_WDT_MAX_TICK_COUNT,
          "ticks_max_timeout_within_tick_limit");
    check(sm8150_ram_guard_timeout_ticks(33u) == 1081212ull,
          "ticks_above_max_computed_not_truncated");
    check(sm8150_ram_guard_timeout_ticks(0u) == 0ull, "ticks_zero_is_zero");
}

static void test_policy_plan_contract(void)
{
    struct power_policy_plan plan;

    memset(&plan, 0, sizeof(plan));
    check(power_policy_plan_restart(POWER_POLICY_RESTART_BOOTLOADER, &plan) ==
                  POWER_POLICY_OK &&
              plan.step_count == 3u,
          "plan_bootloader_step_count");
    check(plan.steps[0].kind == POWER_POLICY_STEP_SET_PON_REASON &&
              plan.steps[1].kind == POWER_POLICY_STEP_SET_PON_RESET_TYPE &&
              plan.steps[2].kind == POWER_POLICY_STEP_TRIGGER_PON_RESET,
          "plan_bootloader_step_kinds");
    check(plan.steps[0].pon_reason == POWER_POLICY_PON_REASON_BOOTLOADER,
          "plan_bootloader_reason_is_bootloader_magic");
    check(plan.steps[1].reset_type == POWER_POLICY_PON_RESET_HARD,
          "plan_bootloader_reset_type_is_hard");
}

static void test_arm_rev0_sequence(void)
{
    struct sm8150_ram_guard_io io;
    enum sm8150_ram_guard_status status;
    const struct mock_op *op;
    const uint64_t base = SM8150_RAM_GUARD_WDT_BASE;
    const uint32_t ticks = 30u * SM8150_RAM_GUARD_SLEEP_CLK_HZ;

    make_io(&io);
    reset_mock();
    mock.regs[0x88f] = 0x81u;
    mock.regs[0x801] = 0x00u;
    mock.regs[0x85a] = 0x83u;
    status = sm8150_ram_guard_arm(&io, base, 30u);
    check(status == SM8150_RAM_GUARD_OK, "arm_rev0_returns_ok");
    check(mock.log_count == 16u, "arm_rev0_sequence_len");

    op = op_at(0);
    check(op != NULL && op->kind == MOCK_OP_SPMI_READ && op->usid == 0u &&
              op->addr == 0x88fu && op->len == 1u,
          "arm_rev0_spare_read");
    op = op_at(1);
    check(op != NULL && op->kind == MOCK_OP_SPMI_WRITE && op->usid == 0u &&
              op->addr == 0x88fu && op->data[0] == 0x05u,
          "arm_rev0_spare_rmw_preserves_bit0");
    op = op_at(2);
    check(op != NULL && op->kind == MOCK_OP_SPMI_READ &&
              op->addr == 0x801u && op->data[0] == 0x00u,
          "arm_rev0_rev2_read");
    op = op_at(3);
    check(op != NULL && op->kind == MOCK_OP_SPMI_READ &&
              op->addr == 0x85au,
          "arm_rev0_enable_register_read");
    op = op_at(4);
    check(op != NULL && op->kind == MOCK_OP_SPMI_WRITE &&
              op->addr == 0x85au && op->data[0] == 0x03u,
          "arm_rev0_enable_register_cleared");
    op = op_at(5);
    check(op != NULL && op->kind == MOCK_OP_DELAY && op->min_us == 100u &&
              op->max_us == 1000u,
          "arm_rev0_delay_range_exact");
    op = op_at(6);
    check(op != NULL && op->kind == MOCK_OP_SPMI_READ &&
              op->addr == 0x85au && op->data[0] == 0x03u,
          "arm_rev0_reset_type_read");
    op = op_at(7);
    check(op != NULL && op->kind == MOCK_OP_SPMI_WRITE &&
              op->addr == 0x85au && op->data[0] == 0x07u,
          "arm_rev0_reset_type_written");
    op = op_at(8);
    check(op != NULL && op->kind == MOCK_OP_SPMI_READ &&
              op->addr == 0x85au && op->data[0] == 0x07u,
          "arm_rev0_enable_register_reread");
    op = op_at(9);
    check(op != NULL && op->kind == MOCK_OP_SPMI_WRITE &&
              op->addr == 0x85au && op->data[0] == 0x87u,
          "arm_rev0_enable_register_set");
    op = op_at(10);
    check(op != NULL && op->kind == MOCK_OP_WRITE32 &&
              op->waddr == base + SM8150_RAM_GUARD_WDT_EN_OFFSET &&
              op->value == SM8150_RAM_GUARD_WDT_DISABLE,
          "arm_rev0_wdt_disable_first");
    op = op_at(11);
    check(op != NULL && op->kind == MOCK_OP_WRITE32 &&
              op->waddr == base + SM8150_RAM_GUARD_WDT_RST_OFFSET &&
              op->value == SM8150_RAM_GUARD_WDT_RST_VALUE,
          "arm_rev0_wdt_rst_step");
    op = op_at(12);
    check(op != NULL && op->kind == MOCK_OP_WRITE32 &&
              op->waddr == base + SM8150_RAM_GUARD_WDT_BARK_TIME_OFFSET &&
              op->value == ticks,
          "arm_rev0_wdt_bark_ticks");
    op = op_at(13);
    check(op != NULL && op->kind == MOCK_OP_WRITE32 &&
              op->waddr == base + SM8150_RAM_GUARD_WDT_BITE_TIME_OFFSET &&
              op->value == ticks,
          "arm_rev0_wdt_bite_ticks");
    op = op_at(14);
    check(op != NULL && op->kind == MOCK_OP_WRITE32 &&
              op->waddr == base + SM8150_RAM_GUARD_WDT_EN_OFFSET &&
              op->value == SM8150_RAM_GUARD_WDT_ENABLE,
          "arm_rev0_wdt_enable_last");
    op = op_at(15);
    check(op != NULL && op->kind == MOCK_OP_BARRIER && !op->failed,
          "arm_rev0_barrier_present");
    check(only_wdt_write32_offsets(), "arm_rev0_no_immediate_reset_io");
    check(only_pon_spmi_write_addresses(),
          "arm_rev0_pon_write_addresses");
}

static void test_arm_rev1_sequence(void)
{
    struct sm8150_ram_guard_io io;
    enum sm8150_ram_guard_status status;
    const struct mock_op *op;
    const uint64_t base = SM8150_RAM_GUARD_WDT_BASE;
    const uint32_t ticks = 20u * SM8150_RAM_GUARD_SLEEP_CLK_HZ;

    make_io(&io);
    reset_mock();
    mock.regs[0x88f] = 0x81u;
    mock.regs[0x801] = 0x01u;
    mock.regs[0x85a] = 0x32u;
    mock.regs[0x85b] = 0x83u;
    status = sm8150_ram_guard_arm(&io, base, 20u);
    check(status == SM8150_RAM_GUARD_OK, "arm_rev1_returns_ok");
    check(mock.log_count == 16u, "arm_rev1_sequence_len");

    op = op_at(2);
    check(op != NULL && op->kind == MOCK_OP_SPMI_READ &&
              op->addr == 0x801u && op->data[0] == 0x01u,
          "arm_rev1_rev2_read");
    op = op_at(3);
    check(op != NULL && op->kind == MOCK_OP_SPMI_READ &&
              op->addr == 0x85bu && op->data[0] == 0x83u,
          "arm_rev1_enable_register_read");
    op = op_at(4);
    check(op != NULL && op->kind == MOCK_OP_SPMI_WRITE &&
              op->addr == 0x85bu && op->data[0] == 0x03u,
          "arm_rev1_uses_ctl2_for_enable");
    op = op_at(7);
    check(op != NULL && op->kind == MOCK_OP_SPMI_WRITE &&
              op->addr == 0x85au && op->data[0] == 0x37u,
          "arm_rev1_reset_type_preserves_high_bits");
    op = op_at(9);
    check(op != NULL && op->kind == MOCK_OP_SPMI_WRITE &&
              op->addr == 0x85bu && op->data[0] == 0x83u,
          "arm_rev1_enable_register_set");
    check(op_at(10) != NULL &&
              op_at(10)->kind == MOCK_OP_WRITE32 &&
              op_at(10)->waddr ==
                  base + SM8150_RAM_GUARD_WDT_EN_OFFSET &&
              op_at(10)->value == SM8150_RAM_GUARD_WDT_DISABLE &&
              op_at(11) != NULL &&
              op_at(11)->kind == MOCK_OP_WRITE32 &&
              op_at(11)->waddr ==
                  base + SM8150_RAM_GUARD_WDT_RST_OFFSET &&
              op_at(11)->value == SM8150_RAM_GUARD_WDT_RST_VALUE &&
              op_at(12) != NULL &&
              op_at(12)->kind == MOCK_OP_WRITE32 &&
              op_at(12)->waddr ==
                  base + SM8150_RAM_GUARD_WDT_BARK_TIME_OFFSET &&
              op_at(12)->value == ticks && op_at(13) != NULL &&
              op_at(13)->kind == MOCK_OP_WRITE32 &&
              op_at(13)->waddr ==
                  base + SM8150_RAM_GUARD_WDT_BITE_TIME_OFFSET &&
              op_at(13)->value == ticks && op_at(14) != NULL &&
              op_at(14)->kind == MOCK_OP_WRITE32 &&
              op_at(14)->waddr ==
                  base + SM8150_RAM_GUARD_WDT_EN_OFFSET &&
              op_at(14)->value == SM8150_RAM_GUARD_WDT_ENABLE &&
              op_at(15) != NULL &&
              op_at(15)->kind == MOCK_OP_BARRIER,
          "arm_rev1_wdt_sequence_exact");
    check(only_wdt_write32_offsets() && only_pon_spmi_write_addresses(),
          "arm_rev1_no_immediate_reset_io");
}

static void test_disarm(void)
{
    struct sm8150_ram_guard_io io;
    const struct mock_op *op;

    make_io(&io);
    reset_mock();
    check(sm8150_ram_guard_disarm(&io, SM8150_RAM_GUARD_WDT_BASE) ==
              SM8150_RAM_GUARD_OK,
          "disarm_returns_ok");
    check(mock.log_count == 2u, "disarm_sequence_len");
    op = op_at(0);
    check(op != NULL && op->kind == MOCK_OP_WRITE32 &&
              op->waddr == SM8150_RAM_GUARD_WDT_BASE +
                               SM8150_RAM_GUARD_WDT_EN_OFFSET &&
              op->value == SM8150_RAM_GUARD_WDT_DISABLE,
          "disarm_writes_disable_zero");
    op = op_at(1);
    check(op != NULL && op->kind == MOCK_OP_BARRIER && !op->failed,
          "disarm_barrier_present");
}

static void test_fault_injection(void)
{
    struct sm8150_ram_guard_io io;
    const uint64_t base = SM8150_RAM_GUARD_WDT_BASE;

    make_io(&io);

    /* (a) PON spare write failure (op 2). */
    reset_mock();
    mock.regs[0x88f] = 0x81u;
    mock.fail_at = 2u;
    check(sm8150_ram_guard_arm(&io, base, 30u) ==
              SM8150_RAM_GUARD_ERR_SPMI,
          "fault_spare_write_returns_error");
    check(!has_spmi_read(0x801u) && !has_spmi_read(0x85au),
          "fault_spare_write_no_rev2_io");
    check(has_write32(base + SM8150_RAM_GUARD_WDT_EN_OFFSET,
                      SM8150_RAM_GUARD_WDT_DISABLE, true),
          "fault_spare_write_disarms");
    check(last_two_are_disarm(), "fault_spare_write_rollback_sequence");

    /* (b) PON reset-type clear-enable write failure on rev 1 (op 5). */
    reset_mock();
    mock.regs[0x801] = 0x01u;
    mock.regs[0x85a] = 0x32u;
    mock.regs[0x85b] = 0x83u;
    mock.fail_at = 5u;
    check(sm8150_ram_guard_arm(&io, base, 30u) ==
              SM8150_RAM_GUARD_ERR_SPMI,
          "fault_clear_enable_returns_error");
    check(!has_op_kind(MOCK_OP_DELAY),
          "fault_clear_enable_no_delay");
    check(count_spmi_writes(0x85au) == 0u,
          "fault_clear_enable_no_reset_ctl_write");
    check(has_write32(base + SM8150_RAM_GUARD_WDT_EN_OFFSET,
                      SM8150_RAM_GUARD_WDT_DISABLE, true) &&
              last_two_are_disarm(),
          "fault_clear_enable_disarms");

    /* (c) PON enable delay failure (op 6). */
    reset_mock();
    mock.regs[0x88f] = 0x81u;
    mock.regs[0x85a] = 0x83u;
    mock.fail_at = 6u;
    check(sm8150_ram_guard_arm(&io, base, 30u) ==
              SM8150_RAM_GUARD_ERR_DELAY,
          "fault_delay_returns_error");
    check(count_spmi_writes(0x85au) == 1u &&
              !has_write32(base + SM8150_RAM_GUARD_WDT_EN_OFFSET,
                           SM8150_RAM_GUARD_WDT_ENABLE, false),
          "fault_delay_no_reset_type_write");
    check(has_write32(base + SM8150_RAM_GUARD_WDT_EN_OFFSET,
                      SM8150_RAM_GUARD_WDT_DISABLE, true) &&
              last_two_are_disarm(),
          "fault_delay_disarms");

    /* (d) WDT final enable write failure (op 15). */
    reset_mock();
    mock.regs[0x88f] = 0x81u;
    mock.regs[0x85a] = 0x83u;
    mock.fail_at = 15u;
    check(sm8150_ram_guard_arm(&io, base, 30u) ==
              SM8150_RAM_GUARD_ERR_WDT_IO,
          "fault_wdt_enable_returns_error");
    check(!has_write32(base + SM8150_RAM_GUARD_WDT_EN_OFFSET,
                       SM8150_RAM_GUARD_WDT_ENABLE, true),
          "fault_wdt_enable_no_armed_enable");
    check(has_write32(base + SM8150_RAM_GUARD_WDT_EN_OFFSET,
                      SM8150_RAM_GUARD_WDT_DISABLE, true),
          "fault_wdt_enable_disarms");
    check(last_two_are_disarm(),
          "fault_wdt_enable_rollback_sequence");

    /* (e) WDT bite-time write failure (op 14). */
    reset_mock();
    mock.regs[0x88f] = 0x81u;
    mock.regs[0x85a] = 0x83u;
    mock.fail_at = 14u;
    check(sm8150_ram_guard_arm(&io, base, 30u) ==
              SM8150_RAM_GUARD_ERR_WDT_IO,
          "fault_wdt_bite_returns_error");
    check(!has_write32(base + SM8150_RAM_GUARD_WDT_EN_OFFSET,
                       SM8150_RAM_GUARD_WDT_ENABLE, false),
          "fault_wdt_bite_no_enable_one");
    check(has_write32(base + SM8150_RAM_GUARD_WDT_EN_OFFSET,
                      SM8150_RAM_GUARD_WDT_DISABLE, true) &&
              last_two_are_disarm(),
          "fault_wdt_bite_disarms");

    /* (f) WDT reset write failure (op 12). */
    reset_mock();
    mock.regs[0x88f] = 0x81u;
    mock.regs[0x85a] = 0x83u;
    mock.fail_at = 12u;
    check(sm8150_ram_guard_arm(&io, base, 30u) ==
              SM8150_RAM_GUARD_ERR_WDT_IO,
          "fault_wdt_rst_returns_error");
    check(!has_write32_addr(base + SM8150_RAM_GUARD_WDT_BARK_TIME_OFFSET) &&
              !has_write32_addr(base + SM8150_RAM_GUARD_WDT_BITE_TIME_OFFSET) &&
              !has_write32(base + SM8150_RAM_GUARD_WDT_EN_OFFSET,
                           SM8150_RAM_GUARD_WDT_ENABLE, false),
          "fault_wdt_rst_no_bark_or_enable");
    check(has_write32(base + SM8150_RAM_GUARD_WDT_EN_OFFSET,
                      SM8150_RAM_GUARD_WDT_DISABLE, true) &&
              last_two_are_disarm(),
          "fault_wdt_rst_disarms");
}

static void test_loop_determinism(void)
{
    struct sm8150_ram_guard_io io;
    const uint64_t base = SM8150_RAM_GUARD_WDT_BASE;
    bool loop_ok = true;
    size_t iteration;
    size_t index;

    make_io(&io);
    for (iteration = 0u; iteration < 100u; iteration++) {
        uint32_t timeout_s = (iteration % 2u == 0u) ? 1u : 32u;
        uint64_t ticks = (timeout_s == 1u) ? 32764ull : 1048448ull;
        const struct mock_op *op;

        reset_mock();
        mock.regs[0x88f] = 0x81u;
        mock.regs[0x801] = 0x00u;
        mock.regs[0x85a] = 0x83u;
        if (sm8150_ram_guard_arm(&io, base, timeout_s) !=
                SM8150_RAM_GUARD_OK ||
            mock.log_count != 16u) {
            loop_ok = false;
        }
        op = op_at(12);
        if (op == NULL || op->kind != MOCK_OP_WRITE32 ||
            op->waddr != base + SM8150_RAM_GUARD_WDT_BARK_TIME_OFFSET ||
            op->value != ticks) {
            loop_ok = false;
        }
        op = op_at(13);
        if (op == NULL || op->kind != MOCK_OP_WRITE32 ||
            op->waddr != base + SM8150_RAM_GUARD_WDT_BITE_TIME_OFFSET ||
            op->value != ticks) {
            loop_ok = false;
        }
        op = op_at(14);
        if (op == NULL || op->kind != MOCK_OP_WRITE32 ||
            op->value != SM8150_RAM_GUARD_WDT_ENABLE ||
            op_at(15) == NULL || op_at(15)->kind != MOCK_OP_BARRIER) {
            loop_ok = false;
        }
        for (index = 0u; index < mock.log_count; index++) {
            if (mock.log[index].failed) {
                loop_ok = false;
            }
        }
        reset_mock();
        if (sm8150_ram_guard_disarm(&io, base) != SM8150_RAM_GUARD_OK ||
            mock.log_count != 2u || !last_two_are_disarm() ||
            !has_write32(base + SM8150_RAM_GUARD_WDT_EN_OFFSET,
                         SM8150_RAM_GUARD_WDT_DISABLE, true) ||
            !only_pon_spmi_write_addresses()) {
            loop_ok = false;
        }
    }
    check(loop_ok, "loop_arm_disarm_deterministic_1_32");
}

int main(void)
{
    test_argument_rejections();
    test_pure_arithmetic();
    test_policy_plan_contract();
    test_arm_rev0_sequence();
    test_arm_rev1_sequence();
    test_disarm();
    test_fault_injection();
    test_loop_determinism();
    if (failures != 0) {
        fprintf(stderr, "sm8150_ram_guard: %d of %d checks failed\n",
                failures, checks_run);
        return 1;
    }
    printf("sm8150_ram_guard: ok (%d checks)\n", checks_run);
    return 0;
}
