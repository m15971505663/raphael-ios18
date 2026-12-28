/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for drivers/soc/sm8150/clock-rpmh.
 *
 * Each check names the defect it catches:
 *   - command DB magic/header/entry bounds, id padding, aux payload bounds;
 *   - RPMh state/address parameter validation, BCM bit layout, single-vote
 *     forwarding and transport error propagation;
 *   - RPMh CXO/CXO_A peer-state aggregation, sleep/wake/active ordering and
 *     wait flags, failed-send state rollback, release to zero and deinit
 *     resetting last-sent state;
 *   - GCC branch enable/disable masks, halt checks (CLK_OFF, FSM status
 *     field value 2, hardware-gated skip, skip-halt clocks, critical-clock
 *     disable refusal), 200 x 1 us timeout and error propagation;
 *   - RCG CFG mask/divider/source programming, ceil rate selection, shared
 *     parent RCG mapping, CFG read/write and CMD_UPDATE polling, 500 x 1 us
 *     timeout, 0 Hz/invalid-id rejection and get_rate round-trip.
 */
#include <stdio.h>
#include <string.h>

#include "sm8150_clock_rpmh.h"

struct mock_write {
    uint32_t addr;
    uint32_t value;
};

struct mock_send {
    enum sm8150_rpmh_state state;
    uint32_t addr;
    uint32_t data;
    size_t count;
    bool wait;
};

struct mock {
    uint32_t regs[SM8150_CLOCK_GCC_SIZE / 4u];
    struct mock_write writes[256];
    size_t write_count;
    struct mock_send sends[64];
    size_t send_count;
    size_t read_ops;
    size_t write_ops;
    size_t send_calls;
    size_t delay_calls;
    uint32_t last_delay_us;
    uint32_t fail_read_addr;
    uint32_t fail_write_addr;
    size_t fail_delay_at;
    size_t fail_send_at;
    uint32_t auto_clear_cmd_addr;
    bool auto_clear_update;
};

static struct mock mock;
static int failures;

static void check(int condition, const char *defect)
{
    if (!condition) {
        fprintf(stderr, "FAIL: %s\n", defect);
        failures++;
    }
}

static void reset_mock(void)
{
    memset(&mock, 0, sizeof(mock));
    mock.fail_read_addr = UINT32_MAX;
    mock.fail_write_addr = UINT32_MAX;
}

static uint32_t gcc_addr(uint32_t offset)
{
    return SM8150_CLOCK_GCC_BASE + offset;
}

static int mock_reg_index(uint32_t address, size_t *index)
{
    if (address < SM8150_CLOCK_GCC_BASE ||
        address >= SM8150_CLOCK_GCC_BASE + SM8150_CLOCK_GCC_SIZE ||
        (address & 3u) != 0u) {
        return -1;
    }
    *index = (size_t)((address - SM8150_CLOCK_GCC_BASE) / 4u);
    return 0;
}

static int mock_read(void *ctx, uint32_t address, uint32_t *value)
{
    struct mock *m = (struct mock *)ctx;
    size_t index;

    (void)ctx;
    m->read_ops++;
    if (address == m->fail_read_addr || mock_reg_index(address, &index) != 0) {
        return 1;
    }
    if (m->auto_clear_update && address == m->auto_clear_cmd_addr &&
        (m->regs[index] & SM8150_CLOCK_RCG_CMD_UPDATE) != 0u) {
        m->regs[index] &= ~SM8150_CLOCK_RCG_CMD_UPDATE;
    }
    *value = m->regs[index];
    return 0;
}

static int mock_write(void *ctx, uint32_t address, uint32_t value)
{
    struct mock *m = (struct mock *)ctx;
    size_t index;

    (void)ctx;
    m->write_ops++;
    if (address == m->fail_write_addr || mock_reg_index(address, &index) != 0) {
        return 1;
    }
    m->regs[index] = value;
    if (m->write_count < sizeof(m->writes) / sizeof(m->writes[0])) {
        m->writes[m->write_count].addr = address;
        m->writes[m->write_count].value = value;
        m->write_count++;
    }
    return 0;
}

static int mock_delay(void *ctx, uint32_t microseconds)
{
    struct mock *m = (struct mock *)ctx;

    m->delay_calls++;
    m->last_delay_us = microseconds;
    if (m->fail_delay_at != 0u && m->delay_calls == m->fail_delay_at) {
        return 1;
    }
    return 0;
}

static int mock_send(void *ctx, enum sm8150_rpmh_state state,
                     const struct sm8150_rpmh_cmd *cmds, size_t count,
                     bool wait)
{
    struct mock *m = (struct mock *)ctx;

    m->send_calls++;
    if (m->fail_send_at != 0u && m->send_calls == m->fail_send_at) {
        return 1;
    }
    if (m->send_count < sizeof(m->sends) / sizeof(m->sends[0]) && count == 1u) {
        struct mock_send *entry = &m->sends[m->send_count];

        entry->state = state;
        entry->addr = cmds[0].addr;
        entry->data = cmds[0].data;
        entry->count = count;
        entry->wait = wait;
        m->send_count++;
    }
    return 0;
}

static void put_le16(uint8_t *data, uint16_t value)
{
    data[0] = (uint8_t)(value & 0xffu);
    data[1] = (uint8_t)(value >> 8);
}

static void put_le32(uint8_t *data, uint32_t value)
{
    data[0] = (uint8_t)(value & 0xffu);
    data[1] = (uint8_t)((value >> 8) & 0xffu);
    data[2] = (uint8_t)((value >> 16) & 0xffu);
    data[3] = (uint8_t)(value >> 24);
}

static size_t build_cmd_db(uint8_t *buf, size_t cap, const char *id,
                           uint32_t addr, const uint8_t *aux, size_t aux_len)
{
    size_t id_len = strlen(id);
    size_t total;

    if (id_len > SM8150_RPMH_CMD_DB_ID_LEN) {
        return 0u;
    }
    total = SM8150_RPMH_CMD_DB_HEADER_SIZE + SM8150_RPMH_CMD_DB_ENTRY_HDR_SIZE +
            aux_len;
    if (total > cap) {
        return 0u;
    }
    memset(buf, 0, total);
    put_le32(buf + 0u, 1u);
    buf[4] = SM8150_RPMH_CMD_DB_MAGIC_0;
    buf[5] = SM8150_RPMH_CMD_DB_MAGIC_1;
    buf[6] = SM8150_RPMH_CMD_DB_MAGIC_2;
    buf[7] = SM8150_RPMH_CMD_DB_MAGIC_3;
    /* rsc_hdr[0] at offset 8: ARC slave, one entry, aux at data+24. */
    put_le16(buf + 8u + 0u, 3u);
    put_le16(buf + 8u + 2u, 0u);
    put_le16(buf + 8u + 4u, 24u);
    put_le16(buf + 8u + 6u, 1u);
    memcpy(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE, id, id_len);
    put_le32(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE + 16u, addr);
    put_le16(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE + 20u,
             (uint16_t)aux_len);
    put_le16(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE + 22u, 0u);
    if (aux_len != 0u) {
        memcpy(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE +
                   SM8150_RPMH_CMD_DB_ENTRY_HDR_SIZE,
               aux, aux_len);
    }
    return total;
}

static uint8_t cmd_db[256];
static size_t cmd_db_size;
static struct sm8150_clock_rpmh_backend good_backend;
static const uint8_t cxo_aux[4] = { 0x40u, 0x42u, 0x0fu, 0x00u };
#define TEST_CXO_ADDR 0x00031234u

static void setup_good_backend(void)
{
    cmd_db_size = build_cmd_db(cmd_db, sizeof(cmd_db), "xo.lvl",
                               TEST_CXO_ADDR, cxo_aux, sizeof(cxo_aux));
    mock.fail_read_addr = UINT32_MAX;
    mock.fail_write_addr = UINT32_MAX;
    memset(&good_backend, 0, sizeof(good_backend));
    good_backend.ctx = &mock;
    good_backend.mmio_read32 = mock_read;
    good_backend.mmio_write32 = mock_write;
    good_backend.delay_us = mock_delay;
    good_backend.rpmh_send = mock_send;
    good_backend.cmd_db = cmd_db;
    good_backend.cmd_db_size = cmd_db_size;
}

static void test_cmd_db_and_bcm(void)
{
    uint8_t buffer[256];
    uint32_t addr;
    const uint8_t *aux;
    size_t aux_len;
    size_t size;
    uint8_t corrupt[256];

    size = build_cmd_db(buffer, sizeof(buffer), "xo.lvl", TEST_CXO_ADDR,
                        cxo_aux, sizeof(cxo_aux));
    check(size == 172u, "cmd-db builder size mismatch");
    check(sm8150_rpmh_cmd_db_lookup(buffer, size, "xo.lvl", &addr, &aux,
                                    &aux_len) == SM8150_CLOCK_RPMH_OK,
          "valid cmd-db lookup must succeed");
    check(addr == TEST_CXO_ADDR, "cmd-db address mismatch");
    check(aux_len == sizeof(cxo_aux) && memcmp(aux, cxo_aux, aux_len) == 0,
          "cmd-db aux payload/length mismatch");
    check(sm8150_rpmh_cmd_db_lookup(buffer, size, "abcdefgh", &addr, NULL,
                                    NULL) == SM8150_CLOCK_RPMH_ERR_NOT_FOUND,
          "unknown 8-byte resource must return NOT_FOUND");
    check(sm8150_rpmh_cmd_db_lookup(buffer, size, "xo.lvl", NULL, &aux,
                                    &aux_len) == SM8150_CLOCK_RPMH_OK &&
              aux_len == 4u,
          "lookup without addr output must succeed");
    check(sm8150_rpmh_cmd_db_lookup(buffer, size, "xo.lvlxxx", &addr, NULL,
                                    NULL) == SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "id longer than 8 bytes must be rejected");
    check(sm8150_rpmh_cmd_db_lookup(buffer, size, "", &addr, NULL, NULL) ==
              SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "empty resource id must be rejected");
    check(sm8150_rpmh_cmd_db_lookup(NULL, size, "xo.lvl", &addr, NULL,
                                    NULL) == SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "NULL command DB must be rejected");
    check(sm8150_rpmh_cmd_db_lookup(buffer, 143u, "xo.lvl", &addr, NULL,
                                    NULL) == SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "truncated command DB header must be rejected");

    memcpy(corrupt, buffer, size);
    corrupt[4] = 0x00u;
    check(sm8150_rpmh_cmd_db_lookup(corrupt, size, "xo.lvl", &addr, NULL,
                                    NULL) == SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "bad command DB magic must be rejected");

    memcpy(corrupt, buffer, size);
    put_le16(corrupt + 8u + 2u, 200u);
    check(sm8150_rpmh_cmd_db_lookup(corrupt, size, "xo.lvl", &addr, NULL,
                                    NULL) == SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "entry header past data region must be rejected");

    memcpy(corrupt, buffer, size);
    put_le16(corrupt + 8u + 6u, 2u);
    check(sm8150_rpmh_cmd_db_lookup(corrupt, size, "xo.lvl", &addr, NULL,
                                    NULL) == SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "entry count overflowing data region must be rejected");

    memcpy(corrupt, buffer, size);
    put_le16(corrupt + SM8150_RPMH_CMD_DB_HEADER_SIZE + 20u, 100u);
    check(sm8150_rpmh_cmd_db_lookup(corrupt, size, "xo.lvl", &addr, NULL,
                                    NULL) == SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "aux length past image must be rejected");

    memcpy(corrupt, buffer, size);
    put_le16(corrupt + SM8150_RPMH_CMD_DB_HEADER_SIZE + 22u, 100u);
    check(sm8150_rpmh_cmd_db_lookup(corrupt, size, "xo.lvl", &addr, NULL,
                                    NULL) == SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "aux offset past image must be rejected");

    check(sm8150_rpmh_bcm_cmd(true, true, 0x12u, 0x34u) == 0x60048034u,
          "BCM commit/valid/vote encoding mismatch");
    check(sm8150_rpmh_bcm_cmd(false, true, 0xffffu, 0xffffu) ==
              0x2fffffffu,
          "BCM vote masks must truncate to 14 bits");
    check(sm8150_rpmh_bcm_cmd(true, false, 0u, 0u) == 0x40000000u,
          "BCM commit-only encoding mismatch");
}

static void test_init_and_validation(void)
{
    struct sm8150_clock_rpmh_backend bad;

    reset_mock();
    setup_good_backend();
    check(sm8150_clock_rpmh_init(NULL) ==
              SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "NULL backend must be rejected");
    bad = good_backend;
    bad.mmio_read32 = NULL;
    check(sm8150_clock_rpmh_init(&bad) ==
              SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "missing mmio_read32 must be rejected");
    bad = good_backend;
    bad.mmio_write32 = NULL;
    check(sm8150_clock_rpmh_init(&bad) ==
              SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "missing mmio_write32 must be rejected");
    bad = good_backend;
    bad.delay_us = NULL;
    check(sm8150_clock_rpmh_init(&bad) ==
              SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "missing delay_us must be rejected");
    bad = good_backend;
    bad.rpmh_send = NULL;
    check(sm8150_clock_rpmh_init(&bad) ==
              SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "missing rpmh_send must be rejected");
    bad = good_backend;
    bad.cmd_db = NULL;
    check(sm8150_clock_rpmh_init(&bad) ==
              SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "missing cmd_db must be rejected");
    bad = good_backend;
    bad.cmd_db_size = 0u;
    check(sm8150_clock_rpmh_init(&bad) ==
              SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "zero cmd_db_size must be rejected");

    /* Missing xo.lvl resource leaves module uninitialized. */
    cmd_db_size = build_cmd_db(cmd_db, sizeof(cmd_db), "xx.lvl",
                               TEST_CXO_ADDR, cxo_aux, sizeof(cxo_aux));
    good_backend.cmd_db_size = cmd_db_size;
    check(sm8150_clock_rpmh_init(&good_backend) ==
              SM8150_CLOCK_RPMH_ERR_NOT_FOUND,
          "missing xo.lvl resource must return NOT_FOUND");
    check(sm8150_clock_enable(SM8150_CLOCK_GCC_UFS_PHY_AXI) ==
              SM8150_CLOCK_RPMH_ERR_NOT_INITIALIZED,
          "failed init must leave module uninitialized");
    check(sm8150_rpmh_vote(SM8150_RPMH_ACTIVE, TEST_CXO_ADDR, 1u, true) ==
              SM8150_CLOCK_RPMH_ERR_NOT_INITIALIZED,
          "vote before init must return NOT_INITIALIZED");
    reset_mock();
    setup_good_backend();
    cmd_db_size = build_cmd_db(cmd_db, sizeof(cmd_db), "xo.lvl", 0u, cxo_aux,
                               0u);
    good_backend.cmd_db_size = cmd_db_size;
    check(sm8150_clock_rpmh_init(&good_backend) ==
              SM8150_CLOCK_RPMH_ERR_NOT_FOUND,
          "zero command DB address must be rejected as NOT_FOUND");
    reset_mock();
    setup_good_backend();
    cmd_db[4] = 0u;
    check(sm8150_clock_rpmh_init(&good_backend) ==
              SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "bad command DB magic must fail init");
    reset_mock();
    setup_good_backend();
    check(sm8150_clock_rpmh_init(&good_backend) == SM8150_CLOCK_RPMH_OK,
          "valid backend init must succeed");
    sm8150_clock_rpmh_deinit();
    check(sm8150_rpmh_vote(SM8150_RPMH_ACTIVE, TEST_CXO_ADDR, 1u, true) ==
              SM8150_CLOCK_RPMH_ERR_NOT_INITIALIZED,
          "deinit must clear initialized state");
    check(sm8150_clock_set_rate(SM8150_CLOCK_GCC_UFS_PHY_AXI, 300000000u) ==
              SM8150_CLOCK_RPMH_ERR_NOT_INITIALIZED,
          "set_rate after deinit must return NOT_INITIALIZED");
}

static void test_rpmh_vote(void)
{
    reset_mock();
    setup_good_backend();
    check(sm8150_clock_rpmh_init(&good_backend) == SM8150_CLOCK_RPMH_OK,
          "vote setup init failed");
    check(sm8150_rpmh_vote(SM8150_RPMH_ACTIVE, TEST_CXO_ADDR, 0x3u, true) ==
              SM8150_CLOCK_RPMH_OK,
          "active RPMh vote must succeed");
    check(mock.send_count == 1u, "active vote must issue one send");
    check(mock.sends[0].state == SM8150_RPMH_ACTIVE &&
              mock.sends[0].addr == TEST_CXO_ADDR &&
              mock.sends[0].data == 0x3u && mock.sends[0].count == 1u &&
              mock.sends[0].wait,
          "active vote payload/wait mismatch");
    check(sm8150_rpmh_vote(SM8150_RPMH_WAKE, TEST_CXO_ADDR + 4u, 0x0u,
                           false) == SM8150_CLOCK_RPMH_OK,
          "wake RPMh vote must succeed");
    check(mock.send_count == 2u && mock.sends[1].state == SM8150_RPMH_WAKE &&
              !mock.sends[1].wait && mock.sends[1].addr == TEST_CXO_ADDR + 4u,
          "wake vote payload/wait mismatch");
    check(sm8150_rpmh_vote((enum sm8150_rpmh_state)3, TEST_CXO_ADDR, 0u,
                           false) == SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "invalid RPMh state must be rejected");
    check(sm8150_rpmh_vote(SM8150_RPMH_SLEEP, 0u, 0u, false) ==
              SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "zero RPMh resource address must be rejected");
    check(mock.send_calls == 2u,
          "invalid RPMh votes must not call the backend");
    mock.fail_send_at = 3u;
    check(sm8150_rpmh_vote(SM8150_RPMH_SLEEP, TEST_CXO_ADDR, 0u, false) ==
              SM8150_CLOCK_RPMH_ERR_TRANSPORT,
          "RPMh send failure must propagate as TRANSPORT");
    check(mock.send_calls == 3u,
          "transport failure must not retry the send");
}

static void test_rpmh_clocks(void)
{
    reset_mock();
    setup_good_backend();
    check(sm8150_clock_rpmh_init(&good_backend) == SM8150_CLOCK_RPMH_OK,
          "RPMh clock setup init failed");
    check(sm8150_clock_enable(SM8150_CLOCK_RPMH_CXO) == SM8150_CLOCK_RPMH_OK,
          "CXO enable must succeed");
    check(mock.send_count == 3u, "CXO enable must send sleep/wake/active");
    check(mock.sends[0].state == SM8150_RPMH_SLEEP &&
              mock.sends[0].data == 0x3u && !mock.sends[0].wait &&
              mock.sends[0].addr == TEST_CXO_ADDR,
          "CXO sleep vote mismatch");
    check(mock.sends[1].state == SM8150_RPMH_WAKE &&
              mock.sends[1].data == 0x3u && !mock.sends[1].wait,
          "CXO wake vote mismatch");
    check(mock.sends[2].state == SM8150_RPMH_ACTIVE &&
              mock.sends[2].data == 0x3u && mock.sends[2].wait,
          "CXO active vote mismatch");
    check(sm8150_clock_enable(SM8150_CLOCK_RPMH_CXO_A) ==
              SM8150_CLOCK_RPMH_OK,
          "CXO_A enable must succeed");
    check(mock.send_count == 3u,
          "CXO_A enable with CXO already enabled must not resend unchanged aggregate");
    check(sm8150_clock_disable(SM8150_CLOCK_RPMH_CXO) == SM8150_CLOCK_RPMH_OK,
          "CXO disable with CXO_A active must succeed");
    check(mock.send_count == 4u && mock.sends[3].state == SM8150_RPMH_SLEEP &&
              mock.sends[3].data == 0u && !mock.sends[3].wait,
          "CXO disable with peer active must release only sleep state");
    check(sm8150_clock_disable(SM8150_CLOCK_RPMH_CXO_A) ==
              SM8150_CLOCK_RPMH_OK,
          "CXO_A disable must succeed");
    check(mock.send_count == 6u && mock.sends[4].state == SM8150_RPMH_WAKE &&
              mock.sends[4].data == 0u && !mock.sends[4].wait &&
              mock.sends[5].state == SM8150_RPMH_ACTIVE &&
              mock.sends[5].data == 0u && !mock.sends[5].wait,
          "final CXO_A disable must release wake/active without wait");

    /* CXO_A alone uses its 0x6 mask (wake + active; no sleep). */
    reset_mock();
    setup_good_backend();
    check(sm8150_clock_rpmh_init(&good_backend) == SM8150_CLOCK_RPMH_OK,
          "CXO_A setup init failed");
    check(sm8150_clock_enable(SM8150_CLOCK_RPMH_CXO_A) ==
              SM8150_CLOCK_RPMH_OK,
          "CXO_A-only enable must succeed");
    check(mock.send_count == 2u && mock.sends[0].state == SM8150_RPMH_WAKE &&
              mock.sends[0].wait == false &&
              mock.sends[1].state == SM8150_RPMH_ACTIVE &&
              mock.sends[1].wait == true,
          "CXO_A-only enable must send wake then active with proper wait flags");

    /* Failed active send restores prior state and does not update last sent. */
    reset_mock();
    setup_good_backend();
    check(sm8150_clock_rpmh_init(&good_backend) == SM8150_CLOCK_RPMH_OK,
          "CXO_A error setup init failed");
    mock.fail_send_at = 2u;
    check(sm8150_clock_enable(SM8150_CLOCK_RPMH_CXO_A) ==
              SM8150_CLOCK_RPMH_ERR_TRANSPORT,
          "CXO_A active send failure must propagate");
    check(mock.send_calls == 2u && mock.send_count == 1u,
          "failed active send must stop after wake send");
    check(sm8150_clock_disable(SM8150_CLOCK_RPMH_CXO_A) ==
              SM8150_CLOCK_RPMH_OK,
          "disable after failed enable must succeed");
    check(mock.send_calls == 2u,
          "failed enable must restore state to disabled (no release sends)");
    mock.fail_send_at = 0u;
    check(sm8150_clock_enable(SM8150_CLOCK_RPMH_CXO_A) ==
              SM8150_CLOCK_RPMH_OK,
          "retry after failed enable must succeed");
    check(mock.send_calls == 4u,
          "retry after partial failure must resend from wake state");
    {
        uint32_t rate = 0u;

        check(sm8150_clock_get_rate(SM8150_CLOCK_RPMH_CXO, &rate) ==
                  SM8150_CLOCK_RPMH_OK &&
                  rate == 19200000u,
              "CXO fixed rate must be xo_board/2 = 19200000 Hz");
        check(sm8150_clock_get_rate(SM8150_CLOCK_RPMH_CXO_A, &rate) ==
                  SM8150_CLOCK_RPMH_OK &&
                  rate == 19200000u,
              "CXO_A fixed rate must be 19200000 Hz");
    }
    check(sm8150_clock_set_rate(SM8150_CLOCK_RPMH_CXO, 19200000u) ==
              SM8150_CLOCK_RPMH_ERR_NOT_ALLOWED,
          "fixed RPMh clock rate set must be refused");
    check(sm8150_clock_set_rate(SM8150_CLOCK_RPMH_CXO_A, 1u) ==
              SM8150_CLOCK_RPMH_ERR_NOT_ALLOWED,
          "fixed RPMh clock rate set must be refused for CXO_A");

    /* Deinit resets last-sent tracking; re-init sends all states again. */
    reset_mock();
    setup_good_backend();
    check(sm8150_clock_rpmh_init(&good_backend) == SM8150_CLOCK_RPMH_OK,
          "reset setup init failed");
    check(sm8150_clock_enable(SM8150_CLOCK_RPMH_CXO) == SM8150_CLOCK_RPMH_OK,
          "reset CXO enable failed");
    check(mock.send_count == 3u, "CXO enable send count mismatch");
    sm8150_clock_rpmh_deinit();
    reset_mock();
    setup_good_backend();
    check(sm8150_clock_rpmh_init(&good_backend) == SM8150_CLOCK_RPMH_OK,
          "re-init failed");
    check(sm8150_clock_enable(SM8150_CLOCK_RPMH_CXO) == SM8150_CLOCK_RPMH_OK,
          "re-init CXO enable failed");
    check(mock.send_count == 3u,
          "re-init must reset RPMh clock last-sent state");
}

static void test_branch_clocks(void)
{
    static const struct {
        enum sm8150_clock_id id;
        uint32_t enable_reg;
        uint32_t mask;
    } branches[] = {
        { SM8150_CLOCK_GCC_UFS_PHY_AXI, 0x77010u, 0x1u },
        { SM8150_CLOCK_GCC_AGGRE_UFS_PHY_AXI, 0x770c0u, 0x1u },
        { SM8150_CLOCK_GCC_UFS_PHY_AHB, 0x77014u, 0x1u },
        { SM8150_CLOCK_GCC_UFS_PHY_UNIPRO_CORE, 0x77058u, 0x1u },
        { SM8150_CLOCK_GCC_UFS_PHY_TX_SYMBOL_0, 0x77018u, 0x1u },
        { SM8150_CLOCK_GCC_UFS_PHY_RX_SYMBOL_0, 0x7701cu, 0x1u },
        { SM8150_CLOCK_GCC_UFS_PHY_RX_SYMBOL_1, 0x770acu, 0x1u },
        { SM8150_CLOCK_GCC_UFS_PHY_ICE_CORE, 0x7705cu, 0x1u },
        { SM8150_CLOCK_GCC_CFG_NOC_USB3_PRIM_AXI, 0xf078u, 0x1u },
        { SM8150_CLOCK_GCC_USB30_PRIM_MASTER, 0xf010u, 0x1u },
        { SM8150_CLOCK_GCC_AGGRE_USB3_PRIM_AXI, 0xf07cu, 0x1u },
        { SM8150_CLOCK_GCC_USB30_PRIM_SLEEP, 0xf014u, 0x1u },
        { SM8150_CLOCK_GCC_USB30_PRIM_MOCK_UTMI, 0xf018u, 0x1u },
        { SM8150_CLOCK_GCC_USB3_SEC_CLKREF, 0x8c028u, 0x1u },
        { SM8150_CLOCK_GCC_CPUSS_DVM_BUS, 0x48190u, 0x1u },
        { SM8150_CLOCK_GCC_CPUSS_GNOC, 0x52004u, 0x400000u },
        { SM8150_CLOCK_GCC_CPUSS_RBCPR, 0x48008u, 0x1u },
    };
    size_t index;

    for (index = 0u; index < sizeof(branches) / sizeof(branches[0]); index++) {
        size_t reg_index;

        reset_mock();
        setup_good_backend();
        check(sm8150_clock_rpmh_init(&good_backend) == SM8150_CLOCK_RPMH_OK,
              "branch setup init failed");
        check(sm8150_clock_enable(branches[index].id) ==
                  SM8150_CLOCK_RPMH_OK,
              "branch enable must succeed");
        check(mock_reg_index(gcc_addr(branches[index].enable_reg),
                             &reg_index) == 0 &&
                  (mock.regs[reg_index] & branches[index].mask) ==
                      branches[index].mask,
              "branch enable must set the pinned mask at the pinned address");
        mock.regs[reg_index] |= SM8150_CLOCK_CBCR_CLK_OFF;
        if (branches[index].id == SM8150_CLOCK_GCC_CPUSS_DVM_BUS ||
            branches[index].id == SM8150_CLOCK_GCC_CPUSS_GNOC) {
            check(sm8150_clock_disable(branches[index].id) ==
                      SM8150_CLOCK_RPMH_ERR_NOT_ALLOWED,
                  "critical branch disable must be refused");
            check((mock.regs[reg_index] & branches[index].mask) ==
                      branches[index].mask,
                  "refused critical disable must leave enable bit set");
        } else {
            check(sm8150_clock_disable(branches[index].id) ==
                      SM8150_CLOCK_RPMH_OK,
                  "branch disable must succeed");
            check((mock.regs[reg_index] & branches[index].mask) == 0u,
                  "branch disable must clear the pinned mask");
        }
    }

    /* Critical CPUSS clocks refuse disable before touching registers. */
    reset_mock();
    setup_good_backend();
    check(sm8150_clock_rpmh_init(&good_backend) == SM8150_CLOCK_RPMH_OK,
          "critical setup init failed");
    check(sm8150_clock_disable(SM8150_CLOCK_GCC_CPUSS_DVM_BUS) ==
              SM8150_CLOCK_RPMH_ERR_NOT_ALLOWED,
          "critical DVM clock disable must be refused");
    check(sm8150_clock_disable(SM8150_CLOCK_GCC_CPUSS_GNOC) ==
              SM8150_CLOCK_RPMH_ERR_NOT_ALLOWED,
          "critical GNOC clock disable must be refused");
    check(mock.read_ops == 0u && mock.write_ops == 0u,
          "critical clock disable must not access registers");

    /* Hardware-gated branch skips halt wait even with CLK_OFF set. */
    reset_mock();
    setup_good_backend();
    check(sm8150_clock_rpmh_init(&good_backend) == SM8150_CLOCK_RPMH_OK,
          "hwcg setup init failed");
    {
        size_t idx = (gcc_addr(0x77010u) - SM8150_CLOCK_GCC_BASE) / 4u;

        mock.regs[idx] = 0x80000002u; /* CLK_OFF | hwcg bit 1 */
        check(sm8150_clock_enable(SM8150_CLOCK_GCC_UFS_PHY_AXI) ==
                  SM8150_CLOCK_RPMH_OK,
              "hardware-gated branch enable must succeed without halt timeout");
        check(mock.delay_calls == 0u, "hwcg skip must not delay");
        check(mock.regs[idx] == 0x80000003u,
              "hardware-gated enable must set enable bit while preserving status");
    }

    /* FSM_STATUS_ON is field value 2 (clk-branch.h:61); field 1 must not pass. */
    reset_mock();
    setup_good_backend();
    check(sm8150_clock_rpmh_init(&good_backend) == SM8150_CLOCK_RPMH_OK,
          "fsm setup init failed");
    {
        size_t idx = (gcc_addr(0x77010u) - SM8150_CLOCK_GCC_BASE) / 4u;

        mock.regs[idx] = 0xa0000000u; /* CLK_OFF | FSM field == 2 */
        check(sm8150_clock_enable(SM8150_CLOCK_GCC_UFS_PHY_AXI) ==
                  SM8150_CLOCK_RPMH_OK,
              "FSM status field 2 must satisfy enable halt check");
        check(mock.delay_calls == 0u,
              "FSM status field 2 must succeed on first halt check");
    }
    reset_mock();
    setup_good_backend();
    check(sm8150_clock_rpmh_init(&good_backend) == SM8150_CLOCK_RPMH_OK,
          "fsm negative setup init failed");
    {
        size_t idx = (gcc_addr(0x77010u) - SM8150_CLOCK_GCC_BASE) / 4u;

        mock.regs[idx] = 0x90000000u; /* CLK_OFF | FSM field == 1 */
        check(sm8150_clock_enable(SM8150_CLOCK_GCC_UFS_PHY_AXI) ==
                  SM8150_CLOCK_RPMH_ERR_TIMEOUT,
              "FSM status field 1 must not satisfy enable halt check");
        check(mock.delay_calls == SM8150_CLOCK_BRANCH_HALT_COUNT,
              "stuck branch must poll exactly 200 times");
        check(mock.last_delay_us == 1u,
              "branch halt polling delay must be 1 us");
    }

    /* Delay/read/write failures propagate without retry. */
    reset_mock();
    setup_good_backend();
    check(sm8150_clock_rpmh_init(&good_backend) == SM8150_CLOCK_RPMH_OK,
          "halt-error setup init failed");
    mock.fail_delay_at = 1u;
    {
        size_t idx = (gcc_addr(0x77010u) - SM8150_CLOCK_GCC_BASE) / 4u;

        mock.regs[idx] = 0x80000000u;
    }
    check(sm8150_clock_enable(SM8150_CLOCK_GCC_UFS_PHY_AXI) ==
              SM8150_CLOCK_RPMH_ERR_TRANSPORT,
          "delay failure during halt wait must propagate as TRANSPORT");
    check(mock.delay_calls == 1u, "delay failure must stop immediately");

    reset_mock();
    setup_good_backend();
    check(sm8150_clock_rpmh_init(&good_backend) == SM8150_CLOCK_RPMH_OK,
          "read-error setup init failed");
    mock.fail_read_addr = gcc_addr(0x77010u);
    check(sm8150_clock_enable(SM8150_CLOCK_GCC_UFS_PHY_AXI) ==
              SM8150_CLOCK_RPMH_ERR_TRANSPORT,
          "enable register read failure must propagate");
    check(mock.write_ops == 0u,
          "read failure must not perform the enable write");

    reset_mock();
    setup_good_backend();
    check(sm8150_clock_rpmh_init(&good_backend) == SM8150_CLOCK_RPMH_OK,
          "write-error setup init failed");
    mock.fail_write_addr = gcc_addr(0x77010u);
    check(sm8150_clock_enable(SM8150_CLOCK_GCC_UFS_PHY_AXI) ==
              SM8150_CLOCK_RPMH_ERR_TRANSPORT,
          "enable register write failure must propagate");
    check(mock.delay_calls == 0u,
          "write failure must stop before halt wait");

    reset_mock();
    setup_good_backend();
    check(sm8150_clock_rpmh_init(&good_backend) == SM8150_CLOCK_RPMH_OK,
          "invalid-id setup init failed");
    check(sm8150_clock_enable((enum sm8150_clock_id)SM8150_CLOCK_COUNT) ==
              SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "out-of-range clock id must be rejected");
    check(sm8150_clock_disable((enum sm8150_clock_id)SM8150_CLOCK_COUNT) ==
              SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "out-of-range clock id disable must be rejected");
    check(sm8150_clock_set_rate((enum sm8150_clock_id)SM8150_CLOCK_COUNT,
                                1000000u) ==
              SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "out-of-range set_rate id must be rejected");
    check(sm8150_clock_get_rate((enum sm8150_clock_id)SM8150_CLOCK_COUNT,
                                &(uint32_t){0}) ==
              SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "out-of-range get_rate id must be rejected");
    check(sm8150_clock_get_rate(SM8150_CLOCK_GCC_UFS_PHY_AXI, NULL) ==
              SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "NULL rate output must be rejected");
}

static void test_rcg_rates(void)
{
    static const struct {
        enum sm8150_clock_id id;
        uint32_t cfg_reg;
        uint32_t cmd_reg;
        uint32_t requested;
        uint32_t expected_cfg;
    } cases[] = {
        { SM8150_CLOCK_GCC_UFS_PHY_AXI, 0x77024u, 0x77020u, 300000000u, 0x103u },
        { SM8150_CLOCK_GCC_AGGRE_UFS_PHY_AXI, 0x77024u, 0x77020u, 150000000u, 0x107u },
        { SM8150_CLOCK_GCC_UFS_PHY_ICE_CORE, 0x77064u, 0x77060u, 300000000u, 0x103u },
        { SM8150_CLOCK_GCC_UFS_PHY_UNIPRO_CORE, 0x7707cu, 0x77078u, 75000000u, 0x607u },
        { SM8150_CLOCK_GCC_CFG_NOC_USB3_PRIM_AXI, 0xf020u, 0xf01cu, 133333333u, 0x108u },
        { SM8150_CLOCK_GCC_USB30_PRIM_MASTER, 0xf020u, 0xf01cu, 200000000u, 0x105u },
        { SM8150_CLOCK_GCC_AGGRE_USB3_PRIM_AXI, 0xf020u, 0xf01cu, 240000000u, 0x104u },
        { SM8150_CLOCK_GCC_USB30_PRIM_MOCK_UTMI, 0xf038u, 0xf034u, 19200000u, 0x001u },
        { SM8150_CLOCK_GCC_USB30_PRIM_MOCK_UTMI, 0xf038u, 0xf034u, 30000000u, 0x609u },
    };
    size_t index;

    for (index = 0u; index < sizeof(cases) / sizeof(cases[0]); index++) {
        size_t cfg_index;
        size_t cmd_index;
        uint32_t cfg_value;

        reset_mock();
        setup_good_backend();
        check(sm8150_clock_rpmh_init(&good_backend) == SM8150_CLOCK_RPMH_OK,
              "rate setup init failed");
        mock.auto_clear_update = true;
        mock.auto_clear_cmd_addr = gcc_addr(cases[index].cmd_reg);
        check(mock_reg_index(gcc_addr(cases[index].cfg_reg), &cfg_index) == 0,
              "mock cfg index");
        mock.regs[cfg_index] =
            (index == 0u) ? (0x80000000u | 0x0010371fu) : 0u;
        check(sm8150_clock_set_rate(cases[index].id,
                                    cases[index].requested) ==
                  SM8150_CLOCK_RPMH_OK,
              "set_rate must succeed");
        cfg_value = mock.regs[cfg_index];
        if (index == 0u) {
            cfg_value &= ~0x80000000u;
        }
        check(cfg_value == cases[index].expected_cfg,
              "set_rate CFG source/divider encoding mismatch");
        check(mock_reg_index(gcc_addr(cases[index].cmd_reg), &cmd_index) == 0,
              "mock cmd index");
        check((mock.regs[cmd_index] & SM8150_CLOCK_RCG_CMD_UPDATE) == 0u,
              "CMD_UPDATE bit must clear after update");
        check(mock.write_ops >= 2u,
              "set_rate must write CFG and trigger CMD_UPDATE");
    }

    /* Preserve unrelated CFG bits and clear mode/hw_ctrl bits. */
    reset_mock();
    setup_good_backend();
    check(sm8150_clock_rpmh_init(&good_backend) == SM8150_CLOCK_RPMH_OK,
          "cfg preserve init failed");
    mock.auto_clear_update = true;
    mock.auto_clear_cmd_addr = gcc_addr(0x77020u);
    {
        size_t cfg_index = (gcc_addr(0x77024u) - SM8150_CLOCK_GCC_BASE) / 4u;

        mock.regs[cfg_index] = 0x80000000u | 0x3000u | 0x00100000u | 0x700u |
                               0x1fu;
        check(sm8150_clock_set_rate(SM8150_CLOCK_GCC_UFS_PHY_AXI,
                                    300000000u) == SM8150_CLOCK_RPMH_OK,
              "cfg preserve set_rate failed");
        check(mock.regs[cfg_index] == (0x80000000u | 0x103u),
              "set_rate must preserve unrelated cfg bits and clear masked fields");
    }

    /* Ceil semantics: 30 MHz -> 37.5 MHz; above max -> fastest rate. */
    reset_mock();
    setup_good_backend();
    check(sm8150_clock_rpmh_init(&good_backend) == SM8150_CLOCK_RPMH_OK,
          "ceil init failed");
    mock.auto_clear_update = true;
    mock.auto_clear_cmd_addr = gcc_addr(0x77020u);
    {
        size_t cfg_index = (gcc_addr(0x77024u) - SM8150_CLOCK_GCC_BASE) / 4u;
        uint32_t rate = 0u;

        check(sm8150_clock_set_rate(SM8150_CLOCK_GCC_UFS_PHY_AXI,
                                    30000000u) == SM8150_CLOCK_RPMH_OK,
              "ceil set_rate failed");
        check(mock.regs[cfg_index] == 0x60fu,
              "30 MHz must select 37.5 MHz entry (src 6, pre_div 15)");
        check(sm8150_clock_get_rate(SM8150_CLOCK_GCC_UFS_PHY_AXI, &rate) ==
                  SM8150_CLOCK_RPMH_OK && rate == 37500000u,
              "get_rate must match configured CFG back to table rate");
        check(sm8150_clock_get_rate(SM8150_CLOCK_GCC_AGGRE_UFS_PHY_AXI,
                                    &rate) == SM8150_CLOCK_RPMH_OK &&
                  rate == 37500000u,
              "get_rate on leaf sharing parent RCG must read same CFG");
        check(sm8150_clock_set_rate(SM8150_CLOCK_GCC_UFS_PHY_AXI,
                                    1000000000u) == SM8150_CLOCK_RPMH_OK,
              "above-max set_rate failed");
        check(mock.regs[cfg_index] == 0x103u,
              "above-max rate must select fastest 300 MHz entry");
    }

    check(sm8150_clock_set_rate(SM8150_CLOCK_GCC_UFS_PHY_AXI, 0u) ==
              SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "zero rate must be rejected");
    check(sm8150_clock_set_rate(SM8150_CLOCK_GCC_UFS_PHY_AHB, 1000000u) ==
              SM8150_CLOCK_RPMH_ERR_UNSUPPORTED,
          "fixed branch rate set must be UNSUPPORTED");
    check(sm8150_clock_set_rate(SM8150_CLOCK_GCC_USB30_PRIM_SLEEP,
                                1000000u) == SM8150_CLOCK_RPMH_ERR_UNSUPPORTED,
          "fixed USB sleep clock rate set must be UNSUPPORTED");
    check(sm8150_clock_get_rate(SM8150_CLOCK_GCC_UFS_PHY_AHB,
                                &(uint32_t){0}) ==
              SM8150_CLOCK_RPMH_ERR_UNSUPPORTED,
          "fixed branch rate query must be UNSUPPORTED");

    /* Unknown CFG value -> NOT_FOUND; CFG read failure propagates. */
    reset_mock();
    setup_good_backend();
    check(sm8150_clock_rpmh_init(&good_backend) == SM8150_CLOCK_RPMH_OK,
          "unknown cfg init failed");
    {
        size_t cfg_index = (gcc_addr(0x77024u) - SM8150_CLOCK_GCC_BASE) / 4u;
        uint32_t rate = 0u;

        mock.regs[cfg_index] = 0x50eu;
        check(sm8150_clock_get_rate(SM8150_CLOCK_GCC_UFS_PHY_AXI, &rate) ==
                  SM8150_CLOCK_RPMH_ERR_NOT_FOUND,
              "unmatched CFG value must return NOT_FOUND");
        mock.fail_read_addr = gcc_addr(0x77024u);
        check(sm8150_clock_get_rate(SM8150_CLOCK_GCC_UFS_PHY_AXI, &rate) ==
                  SM8150_CLOCK_RPMH_ERR_TRANSPORT,
              "CFG read failure during get_rate must propagate");
    }

    /* CFG read/write failure, CMD_UPDATE timeout, delay failure. */
    reset_mock();
    setup_good_backend();
    check(sm8150_clock_rpmh_init(&good_backend) == SM8150_CLOCK_RPMH_OK,
          "rcg error init failed");
    mock.fail_read_addr = gcc_addr(0x77024u);
    check(sm8150_clock_set_rate(SM8150_CLOCK_GCC_UFS_PHY_AXI,
                                300000000u) == SM8150_CLOCK_RPMH_ERR_TRANSPORT,
          "CFG read failure during set_rate must propagate");
    check(mock.write_ops == 0u,
          "CFG read failure must not write CFG");

    reset_mock();
    setup_good_backend();
    check(sm8150_clock_rpmh_init(&good_backend) == SM8150_CLOCK_RPMH_OK,
          "rcg write error init failed");
    mock.fail_write_addr = gcc_addr(0x77024u);
    check(sm8150_clock_set_rate(SM8150_CLOCK_GCC_UFS_PHY_AXI,
                                300000000u) == SM8150_CLOCK_RPMH_ERR_TRANSPORT,
          "CFG write failure must propagate");
    check(mock.delay_calls == 0u,
          "CFG write failure must stop before CMD_UPDATE");

    reset_mock();
    setup_good_backend();
    check(sm8150_clock_rpmh_init(&good_backend) == SM8150_CLOCK_RPMH_OK,
          "rcg timeout init failed");
    mock.auto_clear_update = false;
    check(sm8150_clock_set_rate(SM8150_CLOCK_GCC_UFS_PHY_AXI,
                                300000000u) == SM8150_CLOCK_RPMH_ERR_TIMEOUT,
          "stuck CMD_UPDATE must return TIMEOUT");
    check(mock.delay_calls == SM8150_CLOCK_RCG_UPDATE_COUNT,
          "stuck CMD_UPDATE must poll exactly 500 times");
    check(mock.last_delay_us == 1u,
          "RCG update polling delay must be 1 us");

    reset_mock();
    setup_good_backend();
    check(sm8150_clock_rpmh_init(&good_backend) == SM8150_CLOCK_RPMH_OK,
          "rcg delay error init failed");
    mock.auto_clear_update = false;
    mock.fail_delay_at = 1u;
    check(sm8150_clock_set_rate(SM8150_CLOCK_GCC_UFS_PHY_AXI,
                                300000000u) == SM8150_CLOCK_RPMH_ERR_TRANSPORT,
          "delay failure during RCG update must propagate");
    check(mock.delay_calls == 1u,
          "RCG delay failure must stop immediately");
}

int main(void)
{
    test_cmd_db_and_bcm();
    test_init_and_validation();
    test_rpmh_vote();
    test_rpmh_clocks();
    test_branch_clocks();
    test_rcg_rates();
    if (failures != 0) {
        return 1;
    }
    printf("sm8150_clock_rpmh_host: all checks passed\n");
    return 0;
}
