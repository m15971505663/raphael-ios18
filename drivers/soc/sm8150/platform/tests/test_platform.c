/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for drivers/soc/sm8150/platform.
 *
 * Each check names the defect it catches:
 *   - init not probing PON_REV2/enabling RTC or not propagating failures;
 *   - wrong SPMI opcode/address/width/UUID encoding or length validation;
 *   - public SPMI write escaping onto the PON/PS_HOLD window (unauthorized
 *     PON write must be rejected without touching the transport);
 *   - wrong PON reset-type/spare-reason values, revision-dependent enable
 *     register, RMW masking, delay range or mode rejection;
 *   - halt/poweroff fallback ordering or trigger semantics (stop on success,
 *     fallback only on a failed primary trigger);
 *   - RTC read carry handling/endianness, RTC write sequence order, alarm
 *     restore, byte-boundary edges and error propagation at every step.
 */
#include <stdio.h>
#include <string.h>

#include "power_policy.h"
#include "sm8150_platform.h"

enum mock_op_kind {
    MOCK_OP_READ = 0,
    MOCK_OP_WRITE = 1,
    MOCK_OP_DELAY = 2,
    MOCK_OP_TRIGGER = 3,
};

struct mock_op {
    enum mock_op_kind kind;
    uint8_t opcode;
    uint8_t usid;
    uint16_t addr;
    size_t len;
    uint8_t data[8];
    uint32_t min_us;
    uint32_t max_us;
    bool poweroff;
    bool failed;
};

struct mock_mutation {
    uint16_t addr;
    uint8_t value;
};

struct mock {
    uint8_t regs[0x10000];
    struct mock_op log[256];
    size_t log_count;
    size_t op_seq;
    size_t fail_at;
    struct mock_mutation mutations[4];
    size_t mutation_count;
    size_t mutate_after_op;
    int trigger_results[4];
    size_t trigger_result_count;
    size_t trigger_calls;
};

static int failures;

static void check(int condition, const char *defect)
{
    if (!condition) {
        fprintf(stderr, "FAIL: %s\n", defect);
        failures++;
    }
}

static int mock_read(void *ctx, uint8_t opcode, uint8_t usid, uint16_t addr,
                     uint8_t *buf, size_t len)
{
    struct mock *mock = (struct mock *)ctx;
    struct mock_op *op;
    size_t index;

    mock->op_seq++;
    if (mock->log_count >= sizeof(mock->log) / sizeof(mock->log[0])) {
        return -1;
    }
    op = &mock->log[mock->log_count++];
    memset(op, 0, sizeof(*op));
    op->kind = MOCK_OP_READ;
    op->opcode = opcode;
    op->usid = usid;
    op->addr = addr;
    op->len = len;
    if (mock->fail_at == mock->op_seq) {
        op->failed = true;
        return -1;
    }
    for (index = 0u; index < len; index++) {
        uint8_t value = mock->regs[(size_t)addr + index];
        buf[index] = value;
        if (index < sizeof(op->data)) {
            op->data[index] = value;
        }
    }
    if (mock->mutate_after_op == mock->op_seq) {
        for (index = 0u; index < mock->mutation_count; index++) {
            mock->regs[mock->mutations[index].addr] =
                mock->mutations[index].value;
        }
    }
    return 0;
}

static int mock_write(void *ctx, uint8_t opcode, uint8_t usid, uint16_t addr,
                      const uint8_t *buf, size_t len)
{
    struct mock *mock = (struct mock *)ctx;
    struct mock_op *op;
    size_t index;

    mock->op_seq++;
    if (mock->log_count >= sizeof(mock->log) / sizeof(mock->log[0])) {
        return -1;
    }
    op = &mock->log[mock->log_count++];
    memset(op, 0, sizeof(*op));
    op->kind = MOCK_OP_WRITE;
    op->opcode = opcode;
    op->usid = usid;
    op->addr = addr;
    op->len = len;
    for (index = 0u; index < len && index < sizeof(op->data); index++) {
        op->data[index] = buf[index];
    }
    if (mock->fail_at == mock->op_seq) {
        op->failed = true;
        return -1;
    }
    for (index = 0u; index < len; index++) {
        mock->regs[(size_t)addr + index] = buf[index];
    }
    return 0;
}

static int mock_delay_us(void *ctx, uint32_t min_us, uint32_t max_us)
{
    struct mock *mock = (struct mock *)ctx;
    struct mock_op *op;

    mock->op_seq++;
    if (mock->log_count >= sizeof(mock->log) / sizeof(mock->log[0])) {
        return -1;
    }
    op = &mock->log[mock->log_count++];
    memset(op, 0, sizeof(*op));
    op->kind = MOCK_OP_DELAY;
    op->min_us = min_us;
    op->max_us = max_us;
    if (mock->fail_at == mock->op_seq) {
        op->failed = true;
        return -1;
    }
    return 0;
}

static int mock_trigger(void *ctx, bool poweroff)
{
    struct mock *mock = (struct mock *)ctx;
    struct mock_op *op;
    int result = 0;

    mock->op_seq++;
    if (mock->log_count >= sizeof(mock->log) / sizeof(mock->log[0])) {
        return -1;
    }
    op = &mock->log[mock->log_count++];
    memset(op, 0, sizeof(*op));
    op->kind = MOCK_OP_TRIGGER;
    op->poweroff = poweroff;
    if (mock->trigger_calls < mock->trigger_result_count) {
        result = mock->trigger_results[mock->trigger_calls];
    }
    mock->trigger_calls++;
    if (result != 0) {
        op->failed = true;
    }
    return result;
}

static void mock_reset_ops(struct mock *mock)
{
    mock->log_count = 0u;
    mock->op_seq = 0u;
    mock->fail_at = 0u;
    mock->mutation_count = 0u;
    mock->mutate_after_op = 0u;
    mock->trigger_result_count = 0u;
    mock->trigger_calls = 0u;
    memset(mock->trigger_results, 0, sizeof(mock->trigger_results));
}

static void mock_init_state(struct mock *mock, uint8_t pon_revision,
                            uint8_t rtc_ctrl)
{
    memset(mock, 0, sizeof(*mock));
    mock->regs[0x801] = pon_revision;
    mock->regs[0x6046] = rtc_ctrl;
}

static struct platform_backend mock_backend(struct mock *mock, bool with_trigger)
{
    struct platform_backend backend;

    backend.ctx = mock;
    backend.read = mock_read;
    backend.write = mock_write;
    backend.delay_us = mock_delay_us;
    backend.trigger = with_trigger ? mock_trigger : NULL;
    return backend;
}

static int init_ready(struct mock *mock, uint8_t pon_revision,
                      uint8_t rtc_ctrl, bool with_trigger)
{
    struct platform_backend backend;

    mock_init_state(mock, pon_revision, rtc_ctrl);
    backend = mock_backend(mock, with_trigger);
    return platform_init(&backend) == PLATFORM_OK;
}

static int op_is_read(const struct mock_op *op, uint16_t addr, size_t len)
{
    return op->kind == MOCK_OP_READ &&
           op->opcode == PLATFORM_SPMI_CMD_EXT_READL &&
           op->usid == PLATFORM_PM8150_USID && op->addr == addr &&
           op->len == len && !op->failed;
}

static int op_is_write(const struct mock_op *op, uint16_t addr,
                       const uint8_t *data, size_t len)
{
    return op->kind == MOCK_OP_WRITE &&
           op->opcode == PLATFORM_SPMI_CMD_EXT_WRITEL &&
           op->usid == PLATFORM_PM8150_USID && op->addr == addr &&
           op->len == len && !op->failed &&
           memcmp(op->data, data, len) == 0;
}

static int op_is_write_u8(const struct mock_op *op, uint16_t addr,
                          uint8_t value)
{
    return op_is_write(op, addr, &value, 1u);
}

static int op_is_delay(const struct mock_op *op, uint32_t min_us,
                       uint32_t max_us)
{
    return op->kind == MOCK_OP_DELAY && op->min_us == min_us &&
           op->max_us == max_us && !op->failed;
}

static int op_is_trigger(const struct mock_op *op, bool poweroff)
{
    return op->kind == MOCK_OP_TRIGGER && op->poweroff == poweroff &&
           !op->failed;
}

static int log_has_trigger(const struct mock *mock)
{
    size_t index;

    for (index = 0u; index < mock->log_count; index++) {
        if (mock->log[index].kind == MOCK_OP_TRIGGER) {
            return 1;
        }
    }
    return 0;
}

static void test_init_and_errors(void)
{
    struct mock mock;
    struct platform_backend backend;
    uint8_t value = 0x5au;

    /* Revision 0 + disabled RTC: read revision, read ctrl, write ctrl|EN. */
    mock_init_state(&mock, 0u, 0u);
    backend = mock_backend(&mock, true);
    check(platform_init(&backend) == PLATFORM_OK,
          "init must succeed with valid backend");
    check(mock.log_count == 3u,
          "init must perform revision read, RTC ctrl read and RTC enable write");
    if (mock.log_count == 3u) {
        check(op_is_read(&mock.log[0], 0x801, 1u),
              "init must read PON_REV2 at PON base+0x01 with EXT_READL");
        check(op_is_read(&mock.log[1], 0x6046, 1u),
              "init must read RTC control register 0x6046");
        check(op_is_write_u8(&mock.log[2], 0x6046, 0x80u),
              "init must set RTC enable bit 7 when RTC was disabled");
    }
    check(mock.regs[0x6046] == 0x80u,
          "init must leave RTC enable bit set");

    /* Revision 1 + already enabled RTC: no RTC write. */
    mock_init_state(&mock, 1u, 0x80u);
    backend = mock_backend(&mock, true);
    check(platform_init(&backend) == PLATFORM_OK,
          "init must succeed when RTC is already enabled");
    check(mock.log_count == 2u,
          "init must not write RTC ctrl when enable bit is already set");
    check(op_is_read(&mock.log[0], 0x801, 1u) &&
              op_is_read(&mock.log[1], 0x6046, 1u),
          "init must probe PON revision and read RTC ctrl once");

    /* Invalid backend arguments. */
    check(platform_init(NULL) == PLATFORM_ERR_INVALID_ARGUMENT,
          "NULL backend must be rejected");
    backend = mock_backend(&mock, true);
    backend.read = NULL;
    check(platform_init(&backend) == PLATFORM_ERR_INVALID_ARGUMENT,
          "backend without read must be rejected");
    backend = mock_backend(&mock, true);
    backend.write = NULL;
    check(platform_init(&backend) == PLATFORM_ERR_INVALID_ARGUMENT,
          "backend without write must be rejected");
    backend = mock_backend(&mock, true);
    backend.delay_us = NULL;
    check(platform_init(&backend) == PLATFORM_ERR_INVALID_ARGUMENT,
          "backend without delay_us must be rejected");

    /* Probe failures must propagate and leave platform uninitialized. */
    mock_init_state(&mock, 1u, 0x80u);
    backend = mock_backend(&mock, true);
    mock.fail_at = 1u;
    check(platform_init(&backend) == PLATFORM_ERR_TRANSPORT,
          "PON revision read failure must propagate from init");
    check(platform_reboot("normal") == PLATFORM_ERR_NOT_INITIALIZED,
          "failed init must leave platform uninitialized");

    mock_init_state(&mock, 1u, 0x80u);
    backend = mock_backend(&mock, true);
    mock.fail_at = 2u;
    check(platform_init(&backend) == PLATFORM_ERR_TRANSPORT,
          "RTC ctrl read failure must propagate from init");

    mock_init_state(&mock, 1u, 0x00u);
    backend = mock_backend(&mock, true);
    mock.fail_at = 3u;
    check(platform_init(&backend) == PLATFORM_ERR_TRANSPORT,
          "RTC enable write failure must propagate from init");
    check(platform_spmi_read(PLATFORM_PM8150_USID, 0x6000u, &value, 1u) ==
              PLATFORM_ERR_NOT_INITIALIZED,
          "public SPMI API must reject uninitialized platform");
    check(platform_rtc_get((uint32_t[]){0u}) == PLATFORM_ERR_NOT_INITIALIZED,
          "RTC get must reject uninitialized platform");
    check(platform_halt() == PLATFORM_ERR_NOT_INITIALIZED,
          "halt must reject uninitialized platform");
    check(platform_poweroff() == PLATFORM_ERR_NOT_INITIALIZED,
          "poweroff must reject uninitialized platform");
}

static void test_spmi_whitelist_and_encoding(void)
{
    static const uint16_t pon_addrs[] = {0x800u, 0x85au, 0x85bu, 0x88fu,
                                         0x8ffu};
    static const uint8_t write_data[] = {0x12u, 0x34u};
    struct mock mock;
    uint8_t buf[8];
    uint8_t *null_buf = NULL;
    size_t index;

    check(init_ready(&mock, 1u, 0x80u, true),
          "test setup init must succeed");
    mock_reset_ops(&mock);
    mock.regs[0x6000] = 0xabu;
    mock.regs[0x6001] = 0xcdu;
    check(platform_spmi_read(PLATFORM_PM8150_USID, 0x6000u, buf, 2u) ==
              PLATFORM_OK,
          "whitelisted RTC read must succeed");
    check(buf[0] == 0xabu && buf[1] == 0xcdu,
          "SPMI read must copy register bytes into caller buffer");
    check(mock.log_count == 1u &&
              op_is_read(&mock.log[0], 0x6000u, 2u),
          "SPMI read must use EXT_READL opcode 0x38 with 16-bit address");

    check(platform_spmi_write(PLATFORM_PM8150_USID, 0x6000u, write_data,
                              2u) == PLATFORM_OK,
          "whitelisted RTC write must succeed");
    check(mock.log_count == 2u &&
              op_is_write(&mock.log[1], 0x6000u, write_data, 2u),
          "SPMI write must use EXT_WRITEL opcode 0x30 with 16-bit address");
    check(mock.regs[0x6000] == 0x12u && mock.regs[0x6001] == 0x34u,
          "SPMI write must update registers through backend");

    check(platform_spmi_read(PLATFORM_PM8150_USID, 0x85au, buf, 1u) ==
              PLATFORM_OK,
          "whitelisted PON read must be allowed");
    check(mock.log_count == 3u &&
              op_is_read(&mock.log[2], 0x85au, 1u),
          "PON read must use whitelisted window and EXT_READL");

    /* Unauthorized PON writes must be rejected before touching transport. */
    for (index = 0u; index < sizeof(pon_addrs) / sizeof(pon_addrs[0]);
         index++) {
        uint8_t value = 0x07u;
        size_t before = mock.log_count;

        check(platform_spmi_write(PLATFORM_PM8150_USID, pon_addrs[index],
                                  &value, 1u) == PLATFORM_ERR_NOT_ALLOWED,
              "public SPMI write to PON/PS_HOLD window must be denied");
        check(mock.log_count == before,
              "denied PON write must not call backend transport");
    }

    /* SID/address/length/buffer validation and window boundaries. */
    mock_reset_ops(&mock);
    check(platform_spmi_read(1u, 0x6000u, buf, 1u) ==
              PLATFORM_ERR_NOT_ALLOWED,
          "SPMI read on non-whitelisted USID must be denied");
    check(platform_spmi_write(1u, 0x6000u, write_data, 1u) ==
              PLATFORM_ERR_NOT_ALLOWED,
          "SPMI write on non-whitelisted USID must be denied");
    check(platform_spmi_read(PLATFORM_SPMI_MAX_SLAVE_ID, 0x6000u, buf, 1u) ==
              PLATFORM_ERR_INVALID_ARGUMENT,
          "USID >= SPMI_MAX_SLAVE_ID must be rejected as invalid");
    check(platform_spmi_read(PLATFORM_PM8150_USID, 0x5fffu, buf, 1u) ==
              PLATFORM_ERR_NOT_ALLOWED,
          "access below RTC window must be denied");
    check(platform_spmi_read(PLATFORM_PM8150_USID, 0x61ffu, buf, 2u) ==
              PLATFORM_ERR_NOT_ALLOWED,
          "access crossing RTC window end must be denied");
    check(platform_spmi_write(PLATFORM_PM8150_USID, 0x61ffu, write_data,
                              2u) == PLATFORM_ERR_NOT_ALLOWED,
          "write crossing RTC window end must be denied");
    check(platform_spmi_read(PLATFORM_PM8150_USID, 0x8ffu, buf, 2u) ==
              PLATFORM_ERR_NOT_ALLOWED,
          "read crossing PON window end must be denied");
    check(platform_spmi_read(PLATFORM_PM8150_USID, 0x8ffu, buf, 1u) ==
              PLATFORM_OK,
          "last byte of PON window must be readable");
    check(platform_spmi_read(PLATFORM_PM8150_USID, 0x6000u, null_buf, 1u) ==
              PLATFORM_ERR_INVALID_ARGUMENT,
          "NULL read buffer must be rejected");
    check(platform_spmi_write(PLATFORM_PM8150_USID, 0x6000u, null_buf, 1u) ==
              PLATFORM_ERR_INVALID_ARGUMENT,
          "NULL write buffer must be rejected");
    check(platform_spmi_read(PLATFORM_PM8150_USID, 0x6000u, buf, 0u) ==
              PLATFORM_ERR_INVALID_ARGUMENT,
          "zero-length SPMI access must be rejected");
    check(platform_spmi_read(PLATFORM_PM8150_USID, 0x6000u, buf, 9u) ==
              PLATFORM_ERR_INVALID_ARGUMENT,
          "SPMI access longer than 8 bytes must be rejected");
    check(platform_spmi_write(PLATFORM_PM8150_USID, 0x6000u, write_data, 9u) ==
              PLATFORM_ERR_INVALID_ARGUMENT,
          "SPMI write longer than 8 bytes must be rejected");
    check(mock.log_count == 1u,
          "rejected SPMI requests must not touch transport except valid edge read");

    /* Backend error propagation on public reads/writes. */
    mock_reset_ops(&mock);
    mock.fail_at = 1u;
    check(platform_spmi_read(PLATFORM_PM8150_USID, 0x6000u, buf, 1u) ==
              PLATFORM_ERR_TRANSPORT,
          "public SPMI read must propagate backend failure");
    check(mock.log_count == 1u && mock.log[0].failed,
          "failed public SPMI read must be attempted once");
    mock_reset_ops(&mock);
    mock.fail_at = 1u;
    check(platform_spmi_write(PLATFORM_PM8150_USID, 0x6000u, write_data,
                              1u) == PLATFORM_ERR_TRANSPORT,
          "public SPMI write must propagate backend failure");
    check(mock.log_count == 1u && mock.log[0].failed,
          "failed public SPMI write must be attempted once");
}

static void test_reboot_modes(void)
{
    static const char *bad_modes[] = {"", "fastboot", "Normal", " normal",
                                      "recovery=1"};
    struct mock mock;
    struct platform_backend backend;
    size_t index;

    /* normal: no spare write, hard reset type 7, enable bit set. */
    check(init_ready(&mock, 1u, 0x80u, true),
          "reboot setup init must succeed");
    mock_reset_ops(&mock);
    mock.regs[0x85a] = 0xa0u;
    mock.regs[0x85b] = 0x80u;
    mock.regs[0x88f] = 0x01u;
    check(platform_reboot("normal") == PLATFORM_OK,
          "normal reboot must succeed");
    check(mock.log_count == 8u,
          "normal reboot must execute clear-enable read/write, delay, type RMW, enable read/write and trigger");
    if (mock.log_count >= 9u) {
        check(op_is_read(&mock.log[0], 0x85bu, 1u),
              "normal reboot must read revision-selected enable register");
        check(op_is_write_u8(&mock.log[1], 0x85bu, 0x00u),
              "normal reboot must clear PS_HOLD enable bit if set");
        check(op_is_delay(&mock.log[2], 100u, 1000u),
              "normal reboot must wait the pinned 100..1000 us PON spacing");
        check(op_is_read(&mock.log[3], 0x85au, 1u),
              "normal reboot must read PON_PS_HOLD_RST_CTL before type update");
        check(op_is_write_u8(&mock.log[4], 0x85au, 0xa7u),
              "normal reboot must write hard reset type 7 preserving upper bits");
        check(op_is_read(&mock.log[5], 0x85bu, 1u),
              "normal reboot must read enable register before re-enabling");
        check(op_is_write_u8(&mock.log[6], 0x85bu, 0x80u),
              "normal reboot must re-enable PS_HOLD in CTL2");
        check(op_is_trigger(&mock.log[7], false),
              "normal reboot must trigger reset with poweroff=false");
    }
    check(mock.regs[0x88f] == 0x01u,
          "normal reboot must not write PON spare reason");
    check(mock.regs[0x85a] == 0xa7u && mock.regs[0x85b] == 0x80u,
          "normal reboot must leave PON reset type/enable in hard-reset state");

    /*
     * bootloader: spare reason 0x2 << 1 = 0x04 preserving bit0; then hard
     * reset sequence (RMW mask lower nibble, enable clear/re-set).
     */
    check(init_ready(&mock, 1u, 0x80u, true),
          "bootloader setup init must succeed");
    mock_reset_ops(&mock);
    mock.regs[0x85a] = 0xa0u;
    mock.regs[0x85b] = 0x80u;
    mock.regs[0x88f] = 0x01u;
    check(platform_reboot("bootloader") == PLATFORM_OK,
          "bootloader reboot must succeed");
    check(mock.log_count == 10u,
          "bootloader reboot must program spare reason then reset sequence");
    if (mock.log_count >= 10u) {
        check(op_is_read(&mock.log[0], 0x88fu, 1u),
              "bootloader reboot must read PON_SOFT_RB_SPARE before write");
        check(op_is_write_u8(&mock.log[1], 0x88fu, 0x05u),
              "bootloader reboot must write reason 0x2 shifted by 1 preserving bit0");
        check(op_is_read(&mock.log[2], 0x85bu, 1u) &&
                  op_is_write_u8(&mock.log[3], 0x85bu, 0x00u),
              "bootloader reboot must clear PS_HOLD enable");
        check(op_is_delay(&mock.log[4], 100u, 1000u),
              "bootloader reboot must delay 100..1000 us");
        check(op_is_write_u8(&mock.log[6], 0x85au, 0xa7u),
              "bootloader reboot must set hard reset type 7 masked into RST_CTL");
        check(op_is_write_u8(&mock.log[8], 0x85bu, 0x80u),
              "bootloader reboot must re-enable PS_HOLD");
        check(op_is_trigger(&mock.log[9], false),
              "bootloader reboot must trigger reset");
    }
    check(mock.regs[0x88f] == 0x05u,
          "bootloader reboot must leave spare reason 0x2 in bits 7:1");

    /* recovery: spare reason 0x1 << 1 = 0x02 preserving bit0. */
    check(init_ready(&mock, 1u, 0x80u, true),
          "recovery setup init must succeed");
    mock_reset_ops(&mock);
    mock.regs[0x88f] = 0x01u;
    check(platform_reboot("recovery") == PLATFORM_OK,
          "recovery reboot must succeed");
    check(mock.log_count == 9u && mock.log_count >= 2u &&
              op_is_write_u8(&mock.log[1], 0x88fu, 0x03u),
          "recovery reboot must write reason 0x1 shifted by 1 preserving bit0");
    check(mock.log[mock.log_count - 1u].kind == MOCK_OP_TRIGGER &&
              mock.log[mock.log_count - 1u].poweroff == false,
          "recovery reboot must end with reset trigger");
    check(mock.regs[0x88f] == 0x03u,
          "recovery reboot must leave spare reason 0x1 in bits 7:1");

    /* Revision 0 uses PON_PS_HOLD_RST_CTL for enable instead of CTL2. */
    check(init_ready(&mock, 0u, 0x80u, true),
          "revision 0 setup init must succeed");
    mock_reset_ops(&mock);
    mock.regs[0x85a] = 0x00u;
    mock.regs[0x85b] = 0x00u;
    check(platform_reboot("normal") == PLATFORM_OK,
          "revision 0 normal reboot must succeed");
    check(mock.log_count == 7u,
          "revision 0 normal reboot must perform reset sequence on CTL register");
    for (index = 0u; index < mock.log_count; index++) {
        check(mock.log[index].addr != 0x85bu,
              "revision 0 reboot must not touch PON_PS_HOLD_RST_CTL2");
    }
    check(mock.regs[0x85a] == 0x87u && mock.regs[0x85b] == 0x00u,
          "revision 0 reboot must set enable/type in PON_PS_HOLD_RST_CTL");

    /* Invalid mode names and NULL must not touch the bus. */
    check(init_ready(&mock, 1u, 0x80u, true),
          "invalid mode setup init must succeed");
    mock_reset_ops(&mock);
    check(platform_reboot(NULL) == PLATFORM_ERR_INVALID_ARGUMENT,
          "NULL reboot mode must be rejected");
    for (index = 0u; index < sizeof(bad_modes) / sizeof(bad_modes[0]);
         index++) {
        check(platform_reboot(bad_modes[index]) == PLATFORM_ERR_UNKNOWN_MODE,
              "unknown/inexact restart mode must be rejected");
    }
    check(mock.log_count == 0u,
          "invalid reboot modes must not touch SPMI transport");

    /* Missing trigger callback returns UNSUPPORTED after PON programming. */
    mock_init_state(&mock, 1u, 0x80u);
    backend = mock_backend(&mock, false);
    check(platform_init(&backend) == PLATFORM_OK,
          "init without trigger callback must succeed");
    mock_reset_ops(&mock);
    check(platform_reboot("normal") == PLATFORM_ERR_UNSUPPORTED,
          "missing trigger callback must return UNSUPPORTED at trigger step");
    check(mock.log_count == 6u && !log_has_trigger(&mock),
          "missing trigger callback must still perform PON programming only");

    /* Trigger failure on a restart plan propagates without fallback. */
    check(init_ready(&mock, 1u, 0x80u, true),
          "trigger failure setup init must succeed");
    mock_reset_ops(&mock);
    mock.trigger_results[0] = -1;
    mock.trigger_result_count = 1u;
    check(platform_reboot("normal") == PLATFORM_ERR_TRIGGER,
          "failed restart trigger must return PLATFORM_ERR_TRIGGER");
    check(mock.log_count == 7u && log_has_trigger(&mock),
          "failed restart trigger must attempt trigger once after PON setup");

    /* PON transport failures abort before trigger. */
    check(init_ready(&mock, 1u, 0x80u, true),
          "pon failure setup init must succeed");
    mock_reset_ops(&mock);
    mock.fail_at = 1u;
    check(platform_reboot("normal") == PLATFORM_ERR_TRANSPORT,
          "enable-register read failure must propagate");
    check(mock.log_count == 1u && !log_has_trigger(&mock),
          "enable read failure must abort before trigger");

    check(init_ready(&mock, 1u, 0x80u, true),
          "pon failure setup init must succeed");
    mock_reset_ops(&mock);
    mock.fail_at = 2u; /* delay */
    check(platform_reboot("normal") == PLATFORM_ERR_TRANSPORT,
          "PON enable delay failure must propagate");
    check(mock.log_count == 2u && !log_has_trigger(&mock),
          "PON delay failure must abort before reset type update/trigger");

    check(init_ready(&mock, 1u, 0x80u, true),
          "pon failure setup init must succeed");
    mock_reset_ops(&mock);
    mock.fail_at = 4u; /* write reset type */
    check(platform_reboot("normal") == PLATFORM_ERR_TRANSPORT,
          "reset type write failure must propagate");
    check(mock.log_count == 4u && !log_has_trigger(&mock),
          "reset type write failure must abort before re-enable/trigger");

    check(init_ready(&mock, 1u, 0x80u, true),
          "pon failure setup init must succeed");
    mock_reset_ops(&mock);
    mock.fail_at = 6u; /* re-enable write */
    check(platform_reboot("normal") == PLATFORM_ERR_TRANSPORT,
          "PS_HOLD re-enable write failure must propagate");
    check(mock.log_count == 6u && !log_has_trigger(&mock),
          "re-enable write failure must abort before trigger");
}

static void test_halt_poweroff_fallback(void)
{
    struct mock mock;
    struct platform_backend backend;

    /* Primary shutdown succeeds: stop after first trigger, no fallback. */
    check(init_ready(&mock, 1u, 0x80u, true),
          "halt setup init must succeed");
    mock_reset_ops(&mock);
    check(platform_poweroff() == PLATFORM_OK,
          "poweroff must succeed when primary shutdown trigger succeeds");
    check(mock.log_count == 7u,
          "poweroff success must execute primary shutdown pair only");
    if (mock.log_count == 7u) {
        check(op_is_write_u8(&mock.log[3], 0x85au, 0x04u),
              "poweroff must program shutdown reset type 4");
        check(op_is_write_u8(&mock.log[5], 0x85bu, 0x80u),
              "poweroff must re-enable PS_HOLD before trigger");
        check(op_is_trigger(&mock.log[6], true),
              "poweroff primary trigger must request poweroff=true");
    }
    check(mock.trigger_calls == 1u && mock.regs[0x85a] == 0x04u,
          "successful poweroff must not execute fallback hard reset");

    /* Primary trigger fails -> fallback hard reset executes and succeeds. */
    check(init_ready(&mock, 1u, 0x80u, true),
          "halt fallback setup init must succeed");
    mock_reset_ops(&mock);
    mock.trigger_results[0] = -1;
    mock.trigger_results[1] = 0;
    mock.trigger_result_count = 2u;
    check(platform_halt() == PLATFORM_OK,
          "halt must succeed when fallback hard-reset trigger succeeds");
    check(mock.log_count == 15u,
          "halt fallback must execute primary shutdown pair then hard-reset pair");
    check(mock.trigger_calls == 2u,
          "halt fallback must invoke trigger twice");
    if (mock.log_count == 15u) {
        check(op_is_write_u8(&mock.log[3], 0x85au, 0x04u),
              "halt primary must program shutdown type 4");
        check(op_is_trigger(&mock.log[6], true) == 0 &&
                  mock.log[6].kind == MOCK_OP_TRIGGER &&
                  mock.log[6].poweroff == true && mock.log[6].failed,
              "halt primary trigger must request poweroff and fail first");
        check(op_is_delay(&mock.log[9], 100u, 1000u),
              "halt fallback must repeat PON enable delay");
        check(op_is_write_u8(&mock.log[11], 0x85au, 0x07u),
              "halt fallback must program hard reset type 7");
        check(op_is_write_u8(&mock.log[13], 0x85bu, 0x80u),
              "halt fallback must re-enable PS_HOLD");
        check(op_is_trigger(&mock.log[14], false),
              "halt fallback trigger must request reset (poweroff=false)");
    }
    check(mock.regs[0x85a] == 0x07u && mock.regs[0x85b] == 0x80u,
          "halt fallback must leave hard-reset PON state");

    /* Both trigger attempts fail -> error after fallback. */
    check(init_ready(&mock, 1u, 0x80u, true),
          "halt failure setup init must succeed");
    mock_reset_ops(&mock);
    mock.trigger_results[0] = -1;
    mock.trigger_results[1] = -1;
    mock.trigger_result_count = 2u;
    check(platform_halt() == PLATFORM_ERR_TRIGGER,
          "halt must return TRIGGER error when primary and fallback fail");
    check(mock.trigger_calls == 2u && mock.log_count == 15u,
          "halt must attempt both primary and fallback triggers once");

    /* Missing trigger callback aborts at primary trigger without fallback. */
    mock_init_state(&mock, 1u, 0x80u);
    backend = mock_backend(&mock, false);
    check(platform_init(&backend) == PLATFORM_OK,
          "halt init without trigger must succeed");
    mock_reset_ops(&mock);
    check(platform_halt() == PLATFORM_ERR_UNSUPPORTED,
          "halt without trigger callback must return UNSUPPORTED");
    check(mock.log_count == 6u && !log_has_trigger(&mock) &&
              mock.regs[0x85a] == 0x04u,
          "halt without trigger must program primary shutdown then stop");
}

static void test_rtc_get(void)
{
    struct mock mock;
    uint32_t seconds = 0xdeadbeefu;

    check(init_ready(&mock, 1u, 0x80u, true),
          "RTC get setup init must succeed");
    mock_reset_ops(&mock);
    mock.regs[0x6048] = 0x44u;
    mock.regs[0x6049] = 0x33u;
    mock.regs[0x604a] = 0x22u;
    mock.regs[0x604b] = 0x11u;
    check(platform_rtc_get(&seconds) == PLATFORM_OK,
          "RTC get must succeed");
    check(seconds == 0x11223344u,
          "RTC get must decode 4 little-endian seconds registers");
    check(mock.log_count == 2u &&
              op_is_read(&mock.log[0], 0x6048u, 4u) &&
              op_is_read(&mock.log[1], 0x6048u, 1u),
          "RTC get must bulk-read 4 bytes then re-read LSB with EXT_READL");

    /* Zero and max uint32 boundaries. */
    mock_reset_ops(&mock);
    memset(&mock.regs[0x6048], 0, 4u);
    seconds = 1u;
    check(platform_rtc_get(&seconds) == PLATFORM_OK && seconds == 0u,
          "RTC get must return 0 for all-zero registers");
    mock_reset_ops(&mock);
    memset(&mock.regs[0x6048], 0xff, 4u);
    seconds = 0u;
    check(platform_rtc_get(&seconds) == PLATFORM_OK && seconds == 0xffffffffu,
          "RTC get must return UINT32_MAX for all-ones registers");
    check(mock.log_count == 2u,
          "RTC get must not repeat read when LSB did not wrap");

    /* Carry between bulk read and LSB read triggers a second bulk read. */
    mock_reset_ops(&mock);
    memset(&mock.regs[0x6048], 0, 4u);
    mock.regs[0x6048] = 0xffu;
    mock.mutate_after_op = 1u;
    mock.mutations[0].addr = 0x6048u;
    mock.mutations[0].value = 0x00u;
    mock.mutations[1].addr = 0x6049u;
    mock.mutations[1].value = 0x01u;
    mock.mutation_count = 2u;
    seconds = 0xdeadbeefu;
    check(platform_rtc_get(&seconds) == PLATFORM_OK,
          "RTC get must succeed across LSB carry");
    check(seconds == 0x00000100u,
          "RTC get must re-read 4 bytes when LSB carry is detected");
    check(mock.log_count == 3u &&
              op_is_read(&mock.log[2], 0x6048u, 4u),
          "RTC get carry path must perform a second 4-byte bulk read");

    /* Error propagation at each read, leaving output untouched. */
    check(init_ready(&mock, 1u, 0x80u, true),
          "RTC get error setup init must succeed");
    mock_reset_ops(&mock);
    mock.fail_at = 1u;
    seconds = 0xdeadbeefu;
    check(platform_rtc_get(&seconds) == PLATFORM_ERR_TRANSPORT,
          "RTC get must propagate bulk-read failure");
    check(seconds == 0xdeadbeefu && mock.log_count == 1u,
          "failed RTC get must leave seconds untouched and stop");
    mock_reset_ops(&mock);
    mock.fail_at = 2u;
    seconds = 0xdeadbeefu;
    check(platform_rtc_get(&seconds) == PLATFORM_ERR_TRANSPORT,
          "RTC get must propagate LSB-read failure");
    check(seconds == 0xdeadbeefu && mock.log_count == 2u,
          "failed LSB read must leave seconds untouched and stop");
    mock_reset_ops(&mock);
    memset(&mock.regs[0x6048], 0, 4u);
    mock.regs[0x6048] = 0xffu;
    mock.mutations[0].addr = 0x6048u;
    mock.mutations[0].value = 0x00u;
    mock.mutation_count = 1u;
    mock.mutate_after_op = 1u;
    mock.fail_at = 3u;
    seconds = 0xdeadbeefu;
    check(platform_rtc_get(&seconds) == PLATFORM_ERR_TRANSPORT,
          "RTC get must propagate carry re-read failure");
    check(seconds == 0xdeadbeefu && mock.log_count == 3u,
          "failed carry re-read must leave seconds untouched and stop");
    check(platform_rtc_get(NULL) == PLATFORM_ERR_INVALID_ARGUMENT,
          "RTC get NULL output pointer must be rejected");
}

static void test_rtc_set(void)
{
    static const uint8_t bytes_11223344[3] = {0x33u, 0x22u, 0x11u};
    static const uint8_t bytes_ffffffff[3] = {0xffu, 0xffu, 0xffu};
    static const uint8_t zeros[3] = {0x00u, 0x00u, 0x00u};
    struct mock mock;
    size_t fail_index;
    size_t reference_ops;

    /* Alarm + RTC enabled: full 11-operation sequence and restore. */
    check(init_ready(&mock, 1u, 0x80u, true),
          "RTC set setup init must succeed");
    mock.regs[0x6146] = 0x80u;
    mock_reset_ops(&mock);
    check(platform_rtc_set(0x11223344u) == PLATFORM_OK,
          "RTC set must succeed");
    reference_ops = mock.log_count;
    check(reference_ops == 11u,
          "RTC set must perform alarm/RTC disable, three writes, enable, alarm restore");
    if (reference_ops == 11u) {
        check(op_is_read(&mock.log[0], 0x6146u, 1u) &&
                  op_is_write_u8(&mock.log[1], 0x6146u, 0x00u),
              "RTC set must disable alarm and remember enabled state");
        check(op_is_read(&mock.log[2], 0x6046u, 1u) &&
                  op_is_write_u8(&mock.log[3], 0x6046u, 0x00u),
              "RTC set must disable RTC ctrl before writing counters");
        check(op_is_write_u8(&mock.log[4], 0x6040u, 0x00u),
              "RTC set must write 0x00 to LSB first");
        check(op_is_write(&mock.log[5], 0x6041u, bytes_11223344, 3u),
              "RTC set must write bytes 1..3 in one 3-byte EXT_WRITEL");
        check(op_is_write_u8(&mock.log[6], 0x6040u, 0x44u),
              "RTC set must write LSB byte 0 last");
        check(op_is_read(&mock.log[7], 0x6046u, 1u) &&
                  op_is_write_u8(&mock.log[8], 0x6046u, 0x80u),
              "RTC set must re-enable RTC ctrl");
        check(op_is_read(&mock.log[9], 0x6146u, 1u) &&
                  op_is_write_u8(&mock.log[10], 0x6146u, 0x80u),
              "RTC set must restore alarm enable if it was set");
    }
    check(mock.regs[0x6040] == 0x44u && mock.regs[0x6041] == 0x33u &&
              mock.regs[0x6042] == 0x22u && mock.regs[0x6043] == 0x11u,
          "RTC set must leave little-endian seconds in write regs 0x6040..0x6043");
    check(mock.regs[0x6046] == 0x80u && mock.regs[0x6146] == 0x80u,
          "RTC set must restore RTC and alarm enable bits");

    /* Disabled alarm: no alarm write at all, max value boundary. */
    check(init_ready(&mock, 1u, 0x80u, true),
          "RTC set alarm-off setup init must succeed");
    mock.regs[0x6146] = 0x00u;
    mock_reset_ops(&mock);
    check(platform_rtc_set(0xffffffffu) == PLATFORM_OK,
          "RTC set max seconds must succeed");
    check(mock.log_count == 8u,
          "RTC set with alarm disabled must skip alarm clear/restore writes");
    if (mock.log_count == 8u) {
        check(op_is_write_u8(&mock.log[3], 0x6040u, 0x00u) &&
                  op_is_write(&mock.log[4], 0x6041u, bytes_ffffffff, 3u) &&
                  op_is_write_u8(&mock.log[5], 0x6040u, 0xffu),
              "RTC set max value must write 0 then ff ff ff then ff");
    }
    check(mock.regs[0x6146] == 0x00u,
          "RTC set must not modify alarm ctrl when alarm was disabled");

    /* RTC initially disabled: disable step does not write, final enable does. */
    check(init_ready(&mock, 1u, 0x80u, true),
          "RTC set disabled setup init must succeed");
    mock.regs[0x6046] = 0x00u;
    mock_reset_ops(&mock);
    check(platform_rtc_set(0u) == PLATFORM_OK,
          "RTC set zero seconds must succeed");
    check(mock.log_count == 7u,
          "RTC set initially-disabled RTC must skip ctrl clear write");
    if (mock.log_count == 7u) {
        check(op_is_write_u8(&mock.log[2], 0x6040u, 0x00u) &&
                  op_is_write(&mock.log[3], 0x6041u, zeros, 3u) &&
                  op_is_write_u8(&mock.log[4], 0x6040u, 0x00u),
              "RTC set zero must write 0 bytes in pinned order");
        check(op_is_read(&mock.log[5], 0x6046u, 1u) &&
                  op_is_write_u8(&mock.log[6], 0x6046u, 0x80u),
              "RTC set initially-disabled RTC must re-enable at the end");
    }
    check(mock.regs[0x6046] == 0x80u && mock.regs[0x6146] == 0x00u,
          "RTC set must leave RTC enabled and alarm untouched");

    /* Propagate failure at every step of the 11-operation sequence. */
    for (fail_index = 1u; fail_index <= 11u; fail_index++) {
        check(init_ready(&mock, 1u, 0x80u, true),
              "RTC error loop init must succeed");
        mock.regs[0x6146] = 0x80u;
        mock_reset_ops(&mock);
        mock.fail_at = fail_index;
        check(platform_rtc_set(0x11223344u) == PLATFORM_ERR_TRANSPORT,
              "RTC set must propagate failure at every step");
        check(mock.log_count == fail_index,
              "RTC set failure must stop immediately without later operations");
    }
}

int main(void)
{
    test_init_and_errors();
    test_spmi_whitelist_and_encoding();
    test_reboot_modes();
    test_halt_poweroff_fallback();
    test_rtc_get();
    test_rtc_set();

    if (failures != 0) {
        fprintf(stderr, "sm8150_platform_host: %d check(s) failed\n",
                failures);
        return 1;
    }
    printf("sm8150_platform_host: all checks passed\n");
    return 0;
}
