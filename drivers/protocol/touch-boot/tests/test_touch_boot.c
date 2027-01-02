/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for the GT9886 touch boot state machine (T-M2-21).
 *
 * The mock hardware records every injected call as an event
 * (GPIO_PWR / GPIO_RST / DELAY / REG_READ / REG_WRITE with the complete
 * on-wire I2C write frames) and replays a pre-filled read script, so the
 * tests assert exact wire bytes (big-endian register addresses, 254-byte
 * chunking, 3-byte command frames), exact event ordering, poll bounds
 * (10/30), the doze disable_refs nesting semantics, and fail-fast behaviour
 * on injected I2C/GPIO/delay errors.
 *
 * --dump mode: prints the event stream of one power-on + send_raw run as
 * text lines (PWR/RST/DELAY/RD/WR + RESULT), used by tests/test_touch_boot.py
 * to compare the C machine against an independent Python reference model
 * over random valid 784-byte configs and scripted edge scenarios.
 */
#include <stdio.h>
#include <string.h>

#include "touch_boot.h"

static int g_fail = 0;

#define CHECK(cond)                                                          \
    do {                                                                     \
        if (!(cond)) {                                                       \
            fprintf(stderr, "FAIL: %s:%d: %s\n", __FILE__, __LINE__, #cond); \
            g_fail++;                                                        \
        }                                                                    \
    } while (0)

#define CHECK_EQ(a, b)                                                       \
    do {                                                                     \
        long long va_ = (long long)(a);                                      \
        long long vb_ = (long long)(b);                                      \
        if (va_ != vb_) {                                                    \
            fprintf(stderr, "FAIL: %s:%d: %s == %lld, want %lld\n",          \
                    __FILE__, __LINE__, #a, va_, vb_);                       \
            g_fail++;                                                        \
        }                                                                    \
    } while (0)

/* ------------------------------------------------------------------ */
/* Mock hardware.                                                     */
/* ------------------------------------------------------------------ */

#define TB_MOCK_MAX_EVENTS 700
#define TB_MOCK_MAX_BYTES 520
#define TB_MOCK_MAX_SCRIPT 256

enum {
    TB_EV_PWR = 0,
    TB_EV_RST,
    TB_EV_DELAY,
    TB_EV_RD,
    TB_EV_WR
};

struct tb_event {
    int type;
    uint32_t arg0; /* PWR/RST: pin; DELAY: us; RD: register */
    uint32_t arg1; /* PWR/RST: level; RD: len */
    uint8_t addr7; /* RD/WR: i2c address */
    size_t len;
    uint8_t bytes[TB_MOCK_MAX_BYTES];
};

struct tb_mock {
    struct tb_event ev[TB_MOCK_MAX_EVENTS];
    size_t nev;
    uint8_t script[TB_MOCK_MAX_SCRIPT];
    size_t script_len;
    size_t script_pos;
    int fail_at; /* 1-based event ordinal that fails after logging; 0 never */
    int fail_code;
};

static void mock_init(struct tb_mock *m)
{
    memset(m, 0, sizeof(*m));
}

static void mock_set_script(struct tb_mock *m, const uint8_t *script,
                            size_t len)
{
    memcpy(m->script, script, len);
    m->script_len = len;
    m->script_pos = 0;
}

static int mock_record(struct tb_mock *m, int type, uint32_t arg0,
                       uint32_t arg1, uint8_t addr7, const uint8_t *data,
                       size_t len)
{
    struct tb_event *e;

    if (m->nev >= TB_MOCK_MAX_EVENTS) {
        fprintf(stderr, "FAIL: mock event log overflow\n");
        g_fail++;
        return -999;
    }
    e = &m->ev[m->nev++];
    e->type = type;
    e->arg0 = arg0;
    e->arg1 = arg1;
    e->addr7 = addr7;
    e->len = len;
    if (len > 0u && data != NULL) {
        memcpy(e->bytes, data, len);
    }
    if (m->fail_at > 0 && (size_t)m->fail_at == m->nev) {
        return m->fail_code;
    }
    return 0;
}

static int mock_set_power(void *ctx, uint32_t pin_id, int level)
{
    return mock_record((struct tb_mock *)ctx, TB_EV_PWR, pin_id,
                       (uint32_t)level, 0u, NULL, 0u);
}

static int mock_set_reset(void *ctx, uint32_t pin_id, int level)
{
    return mock_record((struct tb_mock *)ctx, TB_EV_RST, pin_id,
                       (uint32_t)level, 0u, NULL, 0u);
}

static int mock_delay_us(void *ctx, uint32_t us)
{
    return mock_record((struct tb_mock *)ctx, TB_EV_DELAY, us, 0u, 0u, NULL,
                       0u);
}

static int mock_i2c_read(void *ctx, uint8_t addr7, uint16_t reg, uint8_t *out,
                         size_t len)
{
    struct tb_mock *m = (struct tb_mock *)ctx;
    uint8_t buf[TB_MOCK_MAX_BYTES];
    size_t i;

    for (i = 0u; i < len; i++) {
        buf[i] = (m->script_pos + i < m->script_len)
                     ? m->script[m->script_pos + i]
                     : 0u;
    }
    m->script_pos += len;
    for (i = 0u; i < len && i < TB_MOCK_MAX_BYTES; i++) {
        out[i] = buf[i];
    }
    return mock_record(m, TB_EV_RD, (uint32_t)reg, (uint32_t)len, addr7, buf,
                       len);
}

static int mock_i2c_write_frame(void *ctx, uint8_t addr7,
                                const uint8_t *frame, size_t frame_len)
{
    return mock_record((struct tb_mock *)ctx, TB_EV_WR, (uint32_t)frame_len,
                       0u, addr7, frame, frame_len);
}

static const struct touch_boot_ops mock_ops = {
    mock_set_power,
    mock_set_reset,
    mock_delay_us,
    mock_i2c_read,
    mock_i2c_write_frame,
};

/* ------------------------------------------------------------------ */
/* Board / regs fixtures (values mirrored from board.toml [touch]).   */
/* ------------------------------------------------------------------ */

static struct touch_boot_board tb_board(void)
{
    struct touch_boot_board b;

    memset(&b, 0, sizeof(b));
    b.i2c_addr7 = 93u;          /* 0x5D */
    b.i2c_max_transfer = 256u;
    b.power_on_delay_us = 300000u;
    b.reset_assert_us = 2000u;
    b.reset_release_ms = 100u;
    b.reset_assert_level = 0;
    b.reset_release_level = 1;
    b.vdd_pin = 98u;
    b.avdd_pin = 100u;
    b.reset_pin = 54u;
    return b;
}

static struct touch_boot_regs tb_regs(void)
{
    struct touch_boot_regs r;

    r.cfg_addr = 0x8047u;
    r.command_addr = 0x8046u;
    return r;
}

/* ------------------------------------------------------------------ */
/* Expected-event builder.                                            */
/* ------------------------------------------------------------------ */

static struct tb_event g_exp[TB_MOCK_MAX_EVENTS];
static size_t g_expn;

static void exp_reset(void)
{
    g_expn = 0u;
}

static void exp_add(int type, uint32_t arg0, uint32_t arg1, uint8_t addr7,
                    const uint8_t *data, size_t len)
{
    struct tb_event *e = &g_exp[g_expn++];

    e->type = type;
    e->arg0 = arg0;
    e->arg1 = arg1;
    e->addr7 = addr7;
    e->len = len;
    if (len > 0u && data != NULL) {
        memcpy(e->bytes, data, len);
    }
}

static void exp_pwr(uint32_t pin, int level)
{
    exp_add(TB_EV_PWR, pin, (uint32_t)level, 0u, NULL, 0u);
}

static void exp_rst(uint32_t pin, int level)
{
    exp_add(TB_EV_RST, pin, (uint32_t)level, 0u, NULL, 0u);
}

static void exp_delay(uint32_t us)
{
    exp_add(TB_EV_DELAY, us, 0u, 0u, NULL, 0u);
}

static void exp_rd(uint16_t reg, const uint8_t *data, size_t len)
{
    exp_add(TB_EV_RD, (uint32_t)reg, (uint32_t)len, 93u, data, len);
}

static void exp_wr(const uint8_t *frame, size_t len)
{
    exp_add(TB_EV_WR, (uint32_t)len, 0u, 93u, frame, len);
}

static void dump_event(FILE *out, const struct tb_event *e)
{
    static const char *names[] = { "PWR", "RST", "DELAY", "RD", "WR" };
    size_t i;

    fprintf(out, "  %s", names[e->type]);
    if (e->type == TB_EV_PWR || e->type == TB_EV_RST) {
        fprintf(out, " pin=%u level=%u", e->arg0, e->arg1);
    } else if (e->type == TB_EV_DELAY) {
        fprintf(out, " us=%u", e->arg0);
    } else if (e->type == TB_EV_RD) {
        fprintf(out, " reg=%04X len=%u data=", (unsigned)e->arg0, e->arg1);
        for (i = 0u; i < e->len; i++) {
            fprintf(out, "%02X", e->bytes[i]);
        }
    } else {
        fprintf(out, " frame=");
        for (i = 0u; i < e->len; i++) {
            fprintf(out, "%02X", e->bytes[i]);
        }
    }
    fprintf(out, "\n");
}

static void exp_events_match(const struct tb_mock *m)
{
    size_t i;

    if (m->nev != g_expn) {
        fprintf(stderr, "FAIL: event count %u != expected %u\n",
                (unsigned)m->nev, (unsigned)g_expn);
        fprintf(stderr, "actual:\n");
        for (i = 0u; i < m->nev; i++) {
            dump_event(stderr, &m->ev[i]);
        }
        fprintf(stderr, "expected:\n");
        for (i = 0u; i < g_expn; i++) {
            dump_event(stderr, &g_exp[i]);
        }
        g_fail++;
        return;
    }
    for (i = 0u; i < g_expn; i++) {
        const struct tb_event *a = &m->ev[i];
        const struct tb_event *e = &g_exp[i];

        if (a->type != e->type || a->arg0 != e->arg0 || a->arg1 != e->arg1 ||
            a->addr7 != e->addr7 || a->len != e->len ||
            (e->len > 0u && memcmp(a->bytes, e->bytes, e->len) != 0)) {
            fprintf(stderr, "FAIL: event %u mismatch\n", (unsigned)i);
            fprintf(stderr, "actual:\n");
            dump_event(stderr, a);
            fprintf(stderr, "expected:\n");
            dump_event(stderr, e);
            g_fail++;
            return;
        }
    }
}

/* ------------------------------------------------------------------ */
/* Helpers.                                                           */
/* ------------------------------------------------------------------ */

static uint8_t sum_mod256(const uint8_t *p, size_t n)
{
    uint32_t sum = 0u;
    size_t i;

    for (i = 0u; i < n; i++) {
        sum += (uint32_t)p[i];
    }
    return (uint8_t)(sum & 0xFFu);
}

/* Build a valid 784-byte normandy config: nonzero cfg[0], head sum 0,
 * bag_count = cfg[2], bags of cfg[pos+1]+3 bytes each summing to 0 and
 * covering exactly 784 bytes. Deterministic content. */
static void build_valid_cfg(uint8_t *cfg)
{
    size_t pos = 4u;
    size_t count = 0u;

    memset(cfg, 0, 784u);
    cfg[0] = 0x5Au;
    cfg[1] = 0x11u;
    while (pos < 784u) {
        size_t remaining = 784u - pos;
        size_t bag_len = (remaining > 36u) ? 33u : remaining;
        size_t i;

        cfg[pos] = (uint8_t)(count + 1u);
        cfg[pos + 1u] = (uint8_t)(bag_len - 3u);
        for (i = 2u; i + 1u < bag_len; i++) {
            cfg[pos + i] = (uint8_t)(0x40u + i);
        }
        cfg[pos + bag_len - 1u] =
            (uint8_t)((0x100u - (uint32_t)sum_mod256(&cfg[pos],
                                                     bag_len - 1u)) & 0xFFu);
        pos += bag_len;
        count++;
    }
    cfg[2] = (uint8_t)count;
    cfg[3] = (uint8_t)((0x100u -
                        (uint32_t)sum_mod256(cfg, 3u)) & 0xFFu);
}

static size_t count_ev(const struct tb_mock *m, int type)
{
    size_t i;
    size_t n = 0u;

    for (i = 0u; i < m->nev; i++) {
        if (m->ev[i].type == type) {
            n++;
        }
    }
    return n;
}

static size_t count_delay(const struct tb_mock *m, uint32_t us)
{
    size_t i;
    size_t n = 0u;

    for (i = 0u; i < m->nev; i++) {
        if (m->ev[i].type == TB_EV_DELAY && m->ev[i].arg0 == us) {
            n++;
        }
    }
    return n;
}

/* Count WR frames with a given payload length. */
static size_t count_wr_len(const struct tb_mock *m, size_t len)
{
    size_t i;
    size_t n = 0u;

    for (i = 0u; i < m->nev; i++) {
        if (m->ev[i].type == TB_EV_WR && m->ev[i].len == len) {
            n++;
        }
    }
    return n;
}

/* Count WR command frames carrying the given opcode byte. */
static size_t count_wr_cmd(const struct tb_mock *m, uint8_t cmd)
{
    size_t i;
    size_t n = 0u;

    for (i = 0u; i < m->nev; i++) {
        if (m->ev[i].type == TB_EV_WR && m->ev[i].len == 5u &&
            m->ev[i].bytes[2] == cmd) {
            n++;
        }
    }
    return n;
}

/* ------------------------------------------------------------------ */
/* Scenario event helpers.                                            */
/* ------------------------------------------------------------------ */

/* Doze disable with an immediately successful status read (0xBB). */
static void expect_doze_disable_ok(void)
{
    const uint8_t wr_aa[3] = { 0x30u, 0xF0u, 0xAAu };
    const uint8_t rd_bb = 0xBBu;

    exp_wr(wr_aa, 3u);
    exp_delay(TOUCH_BOOT_DOZE_SETTLE_DELAY_US);
    exp_rd(0x3100u, &rd_bb, 1u);
}

static void expect_cmd_frame(uint8_t cmd)
{
    uint8_t frame[5];

    frame[0] = 0x80u;
    frame[1] = 0x46u;
    frame[2] = cmd;
    frame[3] = 0x00u;
    frame[4] = (uint8_t)(0x100u - (uint32_t)cmd);
    exp_wr(frame, 5u);
}

static void expect_cfg_writes(uint16_t cfg_addr, const uint8_t *cfg,
                              size_t cfg_len, uint32_t max_transfer)
{
    const uint32_t chunk_max = max_transfer - 2u;
    size_t pos = 0u;
    uint16_t reg = cfg_addr;

    while (pos < cfg_len) {
        uint8_t frame[TB_MOCK_MAX_BYTES];
        size_t chunk = cfg_len - pos;
        size_t i;

        if ((uint32_t)chunk > chunk_max) {
            chunk = (size_t)chunk_max;
        }
        frame[0] = (uint8_t)(((uint32_t)reg >> 8) & 0xFFu);
        frame[1] = (uint8_t)((uint32_t)reg & 0xFFu);
        for (i = 0u; i < chunk; i++) {
            frame[2u + i] = cfg[pos + i];
        }
        exp_wr(frame, chunk + 2u);
        reg = (uint16_t)(((uint32_t)reg + (uint32_t)chunk) & 0xFFFFu);
        pos += chunk;
    }
}

static void expect_doze_enable_ok(void)
{
    const uint8_t wr_cc[3] = { 0x30u, 0xF0u, 0xCCu };

    exp_wr(wr_cc, 3u);
}

/* ------------------------------------------------------------------ */
/* Tests.                                                             */
/* ------------------------------------------------------------------ */

static void test_power_on_and_reset(void)
{
    struct tb_mock m;
    struct touch_boot_state st;
    struct touch_boot_board board = tb_board();
    int rc;

    memset(&st, 0, sizeof(st));
    mock_init(&m);
    rc = touch_boot_power_on_and_reset(&mock_ops, &m, &board, &st);
    CHECK_EQ(rc, TOUCH_BOOT_OK);
    CHECK_EQ(st.powered, 1);
    CHECK_EQ(st.disable_refs, 0u);

    exp_reset();
    exp_pwr(98u, 1);
    exp_pwr(100u, 1);
    exp_delay(300000u);
    exp_rst(54u, 0);
    exp_delay(2000u);
    exp_rst(54u, 1);
    exp_delay(100000u);
    exp_events_match(&m);

    /* Idempotent second call: zero new events. */
    rc = touch_boot_power_on_and_reset(&mock_ops, &m, &board, &st);
    CHECK_EQ(rc, TOUCH_BOOT_OK);
    CHECK_EQ(m.nev, 7u);
    CHECK_EQ(st.powered, 1);

    /* Idempotency wins over a NULLed-out ops struct. */
    {
        struct touch_boot_ops broken = mock_ops;
        broken.set_power = NULL;
        broken.set_reset = NULL;
        broken.delay_us = NULL;
        rc = touch_boot_power_on_and_reset(&broken, &m, &board, &st);
        CHECK_EQ(rc, TOUCH_BOOT_OK);
        CHECK_EQ(m.nev, 7u);
    }

    /* Every step failing mid-sequence aborts and keeps powered == 0. */
    {
        int step;
        for (step = 1; step <= 7; step++) {
            struct tb_mock fm;
            struct touch_boot_state fst;

            memset(&fst, 0, sizeof(fst));
            mock_init(&fm);
            fm.fail_at = step;
            fm.fail_code = -77;
            rc = touch_boot_power_on_and_reset(&mock_ops, &fm, &board, &fst);
            CHECK_EQ(rc, -77);
            CHECK_EQ(fst.powered, 0);
            CHECK_EQ(fst.disable_refs, 0u);
            CHECK_EQ(fm.nev, (size_t)step);
        }
    }
}

static void test_power_on_validation_negatives(void)
{
    struct touch_boot_board bad = tb_board();
    struct touch_boot_board variants[18];
    size_t n = 0u;
    size_t i;
    struct touch_boot_ops broken = mock_ops;

    variants[n++] = bad;
    variants[n - 1].i2c_addr7 = 0u;
    variants[n++] = bad;
    variants[n - 1].i2c_addr7 = 128u;
    variants[n++] = bad;
    variants[n - 1].i2c_max_transfer = 31u;
    variants[n++] = bad;
    variants[n - 1].i2c_max_transfer = 513u;
    variants[n++] = bad;
    variants[n - 1].power_on_delay_us = 0u;
    variants[n++] = bad;
    variants[n - 1].reset_assert_us = 0u;
    variants[n++] = bad;
    variants[n - 1].reset_release_ms = 0u;
    variants[n++] = bad;
    variants[n - 1].reset_release_ms = 4294968u; /* UINT32_MAX/1000 + 1 */
    variants[n++] = bad;
    variants[n - 1].reset_assert_level = 2;
    variants[n++] = bad;
    variants[n - 1].reset_release_level = 2;
    variants[n++] = bad;
    variants[n - 1].reset_assert_level = 1;
    variants[n - 1].reset_release_level = 1;
    variants[n++] = bad;
    variants[n - 1].vdd_pin = 1024u;
    variants[n++] = bad;
    variants[n - 1].avdd_pin = 1024u;
    variants[n++] = bad;
    variants[n - 1].reset_pin = 1024u;
    variants[n++] = bad;
    variants[n - 1].reset_release_ms = 4294968u;
    variants[n - 1].vdd_pin = 1024u;

    for (i = 0u; i < n; i++) {
        struct tb_mock m;
        struct touch_boot_state st;
        int rc;

        memset(&st, 0, sizeof(st));
        mock_init(&m);
        rc = touch_boot_power_on_and_reset(&mock_ops, &m, &variants[i], &st);
        CHECK_EQ(rc, TOUCH_BOOT_ERR_ARG);
        CHECK_EQ(m.nev, 0u);
        CHECK_EQ(st.powered, 0);
    }

    /* NULL GPIO/delay callbacks with valid board: rejected before any call. */
    {
        struct tb_mock m;
        struct touch_boot_state st;
        int rc;

        memset(&st, 0, sizeof(st));
        mock_init(&m);
        broken.set_power = NULL;
        rc = touch_boot_power_on_and_reset(&broken, &m, &bad, &st);
        CHECK_EQ(rc, TOUCH_BOOT_ERR_ARG);
        CHECK_EQ(m.nev, 0u);
        broken = mock_ops;
        broken.delay_us = NULL;
        rc = touch_boot_power_on_and_reset(&broken, &m, &bad, &st);
        CHECK_EQ(rc, TOUCH_BOOT_ERR_ARG);
        CHECK_EQ(m.nev, 0u);
    }
}

static void test_validate_cfg_paths(void)
{
    uint8_t cfg[784];
    uint8_t scratch[800];

    build_valid_cfg(cfg);
    CHECK_EQ(touch_boot_validate_cfg(cfg, 784u), TOUCH_BOOT_OK);
    CHECK_EQ(touch_boot_validate_cfg(NULL, 784u), TOUCH_BOOT_ERR_ARG);
    CHECK_EQ(touch_boot_validate_cfg(cfg, 0u), TOUCH_BOOT_ERR_CFG_LENGTH);
    CHECK_EQ(touch_boot_validate_cfg(cfg, 783u), TOUCH_BOOT_ERR_CFG_LENGTH);
    CHECK_EQ(touch_boot_validate_cfg(cfg, 785u), TOUCH_BOOT_ERR_CFG_LENGTH);

    memset(scratch, 0, sizeof(scratch));
    CHECK_EQ(touch_boot_validate_cfg(scratch, 784u), TOUCH_BOOT_ERR_CFG_EMPTY);

    scratch[0] = 0x5Au;
    CHECK_EQ(touch_boot_validate_cfg(scratch, 784u), TOUCH_BOOT_ERR_CFG_HEAD);

    memcpy(scratch, cfg, 784u);
    scratch[3] = (uint8_t)(scratch[3] ^ 0x01u);
    CHECK_EQ(touch_boot_validate_cfg(scratch, 784u), TOUCH_BOOT_ERR_CFG_HEAD);

    /* Bag length overruns the config end (last bag at pos 763 with
     * bag_len 258 -> 1021 > 784). */
    memcpy(scratch, cfg, 784u);
    scratch[764] = 0xFFu;
    CHECK_EQ(touch_boot_validate_cfg(scratch, 784u), TOUCH_BOOT_ERR_CFG_BAG);

    /* Truncated bag header at the end of the walk (pos + 1 >= 784):
     * shrink the final bag (pos 763, len 21) to 20 bytes with a fixed
     * checksum so the walk ends at pos 783, then ask cfg[2] for one more
     * bag than the bytes can hold. */
    memcpy(scratch, cfg, 784u);
    scratch[764] = 17u; /* final bag: cfg[764] + 3 = 20 bytes */
    scratch[782] = (uint8_t)((0x100u -
                              (uint32_t)sum_mod256(&scratch[763], 19u)) &
                             0xFFu);
    scratch[2] = (uint8_t)(cfg[2] + 1u);
    scratch[3] = (uint8_t)((0x100u - (uint32_t)sum_mod256(scratch, 3u)) &
                           0xFFu);
    CHECK_EQ(touch_boot_validate_cfg(scratch, 784u), TOUCH_BOOT_ERR_CFG_BAG);

    /* Bag inner checksum corruption (not head, not length byte). */
    memcpy(scratch, cfg, 784u);
    scratch[6] = (uint8_t)(scratch[6] ^ 0xFFu);
    CHECK_EQ(touch_boot_validate_cfg(scratch, 784u),
             TOUCH_BOOT_ERR_CFG_BAG_CHECKSUM);

    /* Fewer bags than needed: walk ends before 784 (uncovered tail). */
    memcpy(scratch, cfg, 784u);
    scratch[2] = (uint8_t)(cfg[2] - 1u);
    scratch[3] = (uint8_t)((0x100u - (uint32_t)sum_mod256(scratch, 3u)) &
                           0xFFu);
    CHECK_EQ(touch_boot_validate_cfg(scratch, 784u), TOUCH_BOOT_ERR_CFG_BAG);
}

static void test_command_frames_values(void)
{
    uint8_t cfg_small[32];
    uint8_t cfg_large[33];
    uint8_t script[8];
    struct tb_mock m;
    struct touch_boot_state st;
    struct touch_boot_board board = tb_board();
    struct touch_boot_regs regs = tb_regs();
    size_t i;
    int rc;

    for (i = 0u; i < 32u; i++) {
        cfg_small[i] = (uint8_t)(0x10u + i);
    }
    for (i = 0u; i < 33u; i++) {
        cfg_large[i] = (uint8_t)(0x30u + i);
    }

    /* Small path sends 0x81 as the last frame; no 0x80 / 0x83 anywhere. */
    memset(&st, 0, sizeof(st));
    mock_init(&m);
    script[0] = 0xBBu;
    script[1] = 0xFFu;
    mock_set_script(&m, script, 2u);
    rc = touch_boot_send_raw(&mock_ops, &m, &board, &regs, &st, cfg_small,
                             32u);
    CHECK_EQ(rc, TOUCH_BOOT_OK);
    CHECK_EQ(count_wr_cmd(&m, TOUCH_BOOT_CMD_SEND_SMALL_CFG), 1u);
    CHECK_EQ(count_wr_cmd(&m, TOUCH_BOOT_CMD_START_SEND_CFG), 0u);
    CHECK_EQ(count_wr_cmd(&m, TOUCH_BOOT_CMD_END_SEND_CFG), 0u);
    /* Exact wire bytes of the last protocol frame (the 0x81 command; the
     * final event is the doze enable write): reg_hi reg_lo cmd 0x00 sum. */
    CHECK_EQ(m.ev[m.nev - 2u].len, 5u);
    CHECK_EQ(m.ev[m.nev - 2u].bytes[0], 0x80u);
    CHECK_EQ(m.ev[m.nev - 2u].bytes[1], 0x46u);
    CHECK_EQ(m.ev[m.nev - 2u].bytes[2], 0x81u);
    CHECK_EQ(m.ev[m.nev - 2u].bytes[3], 0x00u);
    CHECK_EQ(m.ev[m.nev - 2u].bytes[4], 0x7Fu);

    /* Large path sends 0x80 then 0x83; never 0x81. */
    memset(&st, 0, sizeof(st));
    mock_init(&m);
    script[0] = 0xBBu;
    script[1] = 0xFFu;
    script[2] = 0x82u;
    script[3] = 0x00u;
    script[4] = 0x00u;
    script[5] = 0xFFu;
    mock_set_script(&m, script, 6u);
    rc = touch_boot_send_raw(&mock_ops, &m, &board, &regs, &st, cfg_large,
                             33u);
    CHECK_EQ(rc, TOUCH_BOOT_OK);
    CHECK_EQ(count_wr_cmd(&m, TOUCH_BOOT_CMD_START_SEND_CFG), 1u);
    CHECK_EQ(count_wr_cmd(&m, TOUCH_BOOT_CMD_END_SEND_CFG), 1u);
    CHECK_EQ(count_wr_cmd(&m, TOUCH_BOOT_CMD_SEND_SMALL_CFG), 0u);
    /* 0x80 frame: {0x80, 0x00, 0x80} payload on reg 0x8046. */
    {
        size_t k;
        int found80 = 0;
        int found83 = 0;

        for (k = 0u; k < m.nev; k++) {
            const struct tb_event *e = &m.ev[k];
            if (e->type == TB_EV_WR && e->len == 5u &&
                e->bytes[2] == TOUCH_BOOT_CMD_START_SEND_CFG) {
                found80 = 1;
                CHECK_EQ(e->bytes[0], 0x80u);
                CHECK_EQ(e->bytes[1], 0x46u);
                CHECK_EQ(e->bytes[3], 0x00u);
                CHECK_EQ(e->bytes[4], 0x80u);
            }
            if (e->type == TB_EV_WR && e->len == 5u &&
                e->bytes[2] == TOUCH_BOOT_CMD_END_SEND_CFG) {
                found83 = 1;
                CHECK_EQ(e->bytes[0], 0x80u);
                CHECK_EQ(e->bytes[1], 0x46u);
                CHECK_EQ(e->bytes[3], 0x00u);
                CHECK_EQ(e->bytes[4], 0x7Du);
            }
        }
        CHECK_EQ(found80, 1);
        CHECK_EQ(found83, 1);
    }
}

static void test_large_flow_exact_sequence(void)
{
    uint8_t cfg[784];
    const uint8_t script[] = { 0xBBu, 0xFFu, 0x82u, 0x00u, 0x00u, 0xFFu };
    struct tb_mock m;
    struct touch_boot_state st;
    struct touch_boot_board board = tb_board();
    struct touch_boot_regs regs = tb_regs();
    int rc;

    build_valid_cfg(cfg);
    memset(&st, 0, sizeof(st));
    mock_init(&m);
    mock_set_script(&m, script, sizeof(script));

    rc = touch_boot_send_config(&mock_ops, &m, &board, &regs, &st, cfg, 784u);
    CHECK_EQ(rc, TOUCH_BOOT_OK);
    CHECK_EQ(st.disable_refs, 0u);
    CHECK_EQ(st.powered, 0);

    exp_reset();
    expect_doze_disable_ok();
    exp_rd(0x8046u, &script[1], 1u); /* command flag 0xFF */
    expect_cmd_frame(TOUCH_BOOT_CMD_START_SEND_CFG);
    exp_rd(0x8046u, &script[2], 3u); /* 0x82 00 00 */
    expect_cfg_writes(0x8047u, cfg, 784u, 256u);
    expect_cmd_frame(TOUCH_BOOT_CMD_END_SEND_CFG);
    exp_rd(0x8046u, &script[5], 1u);
    expect_doze_enable_ok();
    exp_events_match(&m);

    /* Chunking: 784 = 254*3 + 22 -> 4 transactions. */
    CHECK_EQ(count_wr_len(&m, 256u), 3u);
    CHECK_EQ(count_wr_len(&m, 24u), 1u);
    /* First chunk starts at cfg_addr big-endian. */
    {
        size_t i;
        int seen_first = 0;
        int seen_last = 0;

        for (i = 0u; i < m.nev; i++) {
            const struct tb_event *e = &m.ev[i];
            if (e->type == TB_EV_WR && e->len == 256u && !seen_first) {
                seen_first = 1;
                CHECK_EQ(e->bytes[0], 0x80u);
                CHECK_EQ(e->bytes[1], 0x47u);
                CHECK_EQ(e->bytes[2], cfg[0]);
                CHECK_EQ(e->bytes[255], cfg[253]);
            }
            if (e->type == TB_EV_WR && e->len == 24u) {
                seen_last = 1;
                /* 0x8047 + 762 = 0x8341 */
                CHECK_EQ(e->bytes[0], 0x83u);
                CHECK_EQ(e->bytes[1], 0x41u);
                CHECK_EQ(e->bytes[2], cfg[762]);
                CHECK_EQ(e->bytes[23], cfg[783]);
            }
        }
        CHECK_EQ(seen_first, 1);
        CHECK_EQ(seen_last, 1);
    }
}

static void test_large_flow_prepare_anomaly_resend(void)
{
    uint8_t cfg[784];
    /* First 3-byte command read returns an anomalous 0x00 flag: the 0x80
     * command frame must be re-sent before the next poll. */
    const uint8_t script[] = { 0xBBu, 0xFFu, 0x00u, 0x00u, 0x00u,
                               0x82u, 0x00u, 0x00u, 0xFFu };
    struct tb_mock m;
    struct touch_boot_state st;
    struct touch_boot_board board = tb_board();
    struct touch_boot_regs regs = tb_regs();
    int rc;

    build_valid_cfg(cfg);
    memset(&st, 0, sizeof(st));
    mock_init(&m);
    mock_set_script(&m, script, sizeof(script));

    rc = touch_boot_send_config(&mock_ops, &m, &board, &regs, &st, cfg, 784u);
    CHECK_EQ(rc, TOUCH_BOOT_OK);

    exp_reset();
    expect_doze_disable_ok();
    exp_rd(0x8046u, &script[1], 1u);
    expect_cmd_frame(TOUCH_BOOT_CMD_START_SEND_CFG);
    exp_rd(0x8046u, &script[2], 3u); /* anomalous 00 00 00 */
    expect_cmd_frame(TOUCH_BOOT_CMD_START_SEND_CFG); /* re-send */
    exp_delay(TOUCH_BOOT_POLL_DELAY_US);
    exp_rd(0x8046u, &script[5], 3u); /* 0x82 00 00 */
    expect_cfg_writes(0x8047u, cfg, 784u, 256u);
    expect_cmd_frame(TOUCH_BOOT_CMD_END_SEND_CFG);
    exp_rd(0x8046u, &script[8], 1u);
    expect_doze_enable_ok();
    exp_events_match(&m);
    CHECK_EQ(count_wr_cmd(&m, TOUCH_BOOT_CMD_START_SEND_CFG), 2u);
}

static void test_small_large_threshold(void)
{
    uint8_t cfg[33];
    const uint8_t script[] = { 0xBBu, 0xFFu, 0x82u, 0x00u, 0x00u, 0xFFu };
    struct tb_mock m;
    struct touch_boot_state st;
    struct touch_boot_board board = tb_board();
    struct touch_boot_regs regs = tb_regs();
    size_t i;
    int rc;

    for (i = 0u; i < 33u; i++) {
        cfg[i] = (uint8_t)(0x60u + i);
    }

    /* 32 bytes -> small: no 0x80 handshake, no 0x83, no prepare poll. */
    memset(&st, 0, sizeof(st));
    mock_init(&m);
    mock_set_script(&m, script, 2u);
    rc = touch_boot_send_raw(&mock_ops, &m, &board, &regs, &st, cfg, 32u);
    CHECK_EQ(rc, TOUCH_BOOT_OK);
    CHECK_EQ(count_wr_cmd(&m, TOUCH_BOOT_CMD_START_SEND_CFG), 0u);
    CHECK_EQ(count_wr_cmd(&m, TOUCH_BOOT_CMD_SEND_CFG_PREPARE_OK), 0u);
    CHECK_EQ(count_ev(&m, TB_EV_RD), 2u); /* doze status + command flag */
    CHECK_EQ(count_wr_len(&m, 34u), 1u);  /* 32 + 2 address bytes */

    /* 33 bytes -> large: 0x80, one 3-byte prepare poll, 0x83. */
    memset(&st, 0, sizeof(st));
    mock_init(&m);
    mock_set_script(&m, script, sizeof(script));
    rc = touch_boot_send_raw(&mock_ops, &m, &board, &regs, &st, cfg, 33u);
    CHECK_EQ(rc, TOUCH_BOOT_OK);
    CHECK_EQ(count_wr_cmd(&m, TOUCH_BOOT_CMD_START_SEND_CFG), 1u);
    CHECK_EQ(count_wr_cmd(&m, TOUCH_BOOT_CMD_END_SEND_CFG), 1u);
    CHECK_EQ(count_ev(&m, TB_EV_RD), 4u); /* doze, free, 3B prepare, free */
    CHECK_EQ(count_wr_len(&m, 35u), 1u);  /* 33 + 2 address bytes */
}

static void test_send_config_rejects_invalid_without_io(void)
{
    uint8_t cfg[784];
    struct tb_mock m;
    struct touch_boot_state st;
    struct touch_boot_board board = tb_board();
    struct touch_boot_regs regs = tb_regs();
    int rc;

    build_valid_cfg(cfg);
    cfg[1] = (uint8_t)(cfg[1] + 1u); /* head sum broken, rest untouched */

    memset(&st, 0, sizeof(st));
    mock_init(&m);
    rc = touch_boot_send_config(&mock_ops, &m, &board, &regs, &st, cfg, 784u);
    CHECK_EQ(rc, TOUCH_BOOT_ERR_CFG_HEAD);
    CHECK_EQ(m.nev, 0u); /* zero I2C/GPIO/delay calls */
    CHECK_EQ(st.disable_refs, 0u);
}

static void test_command_free_poll_bounds(void)
{
    uint8_t cfg[32];
    uint8_t script[TB_MOCK_MAX_SCRIPT];
    struct tb_mock m;
    struct touch_boot_state st;
    struct touch_boot_board board = tb_board();
    struct touch_boot_regs regs = tb_regs();
    size_t i;
    int rc;

    memset(cfg, 0x7Eu, sizeof(cfg));

    /* 9 misses then 0xFF on the 10th poll: success with 9 inter-poll
     * delays. */
    memset(&st, 0, sizeof(st));
    mock_init(&m);
    script[0] = 0xBBu;
    for (i = 1u; i <= 9u; i++) {
        script[i] = 0x00u;
    }
    script[10] = 0xFFu;
    mock_set_script(&m, script, 11u);
    rc = touch_boot_send_raw(&mock_ops, &m, &board, &regs, &st, cfg, 32u);
    CHECK_EQ(rc, TOUCH_BOOT_OK);
    CHECK_EQ(count_delay(&m, TOUCH_BOOT_POLL_DELAY_US), 9u);
    CHECK_EQ(m.script_pos, 11u);

    /* 10 misses: command-free timeout; the download error wins over the
     * doze enable restore, but the restore still runs. */
    memset(&st, 0, sizeof(st));
    mock_init(&m);
    script[0] = 0xBBu;
    for (i = 1u; i <= 10u; i++) {
        script[i] = 0x00u;
    }
    mock_set_script(&m, script, 11u);
    rc = touch_boot_send_raw(&mock_ops, &m, &board, &regs, &st, cfg, 32u);
    CHECK_EQ(rc, TOUCH_BOOT_ERR_CMD_NOT_READY);
    CHECK_EQ(count_delay(&m, TOUCH_BOOT_POLL_DELAY_US), 10u);
    CHECK_EQ(count_wr_cmd(&m, TOUCH_BOOT_CMD_SEND_SMALL_CFG), 0u);
    CHECK_EQ(count_wr_cmd(&m, TOUCH_BOOT_CMD_START_SEND_CFG), 0u);
    CHECK_EQ(st.disable_refs, 0u);
    CHECK_EQ(m.ev[m.nev - 1u].type, TB_EV_WR);
    CHECK_EQ(m.ev[m.nev - 1u].len, 3u);
    CHECK_EQ(m.ev[m.nev - 1u].bytes[2], TOUCH_BOOT_DOZE_ENABLE_DATA);
}

static void test_prepare_poll_bounds(void)
{
    uint8_t cfg[33];
    uint8_t script[TB_MOCK_MAX_SCRIPT];
    struct tb_mock m;
    struct touch_boot_state st;
    struct touch_boot_board board = tb_board();
    struct touch_boot_regs regs = tb_regs();
    size_t i;
    int rc;

    memset(cfg, 0x6Eu, sizeof(cfg));

    /* 29 anomalous misses then 0x82 on the 30th poll: success; every miss
     * with an anomalous flag re-sends the 0x80 command frame. */
    memset(&st, 0, sizeof(st));
    mock_init(&m);
    script[0] = 0xBBu;
    script[1] = 0xFFu;
    for (i = 0u; i < 29u; i++) {
        script[2u + i * 3u] = 0x00u;
        script[3u + i * 3u] = 0x00u;
        script[4u + i * 3u] = 0x00u;
    }
    script[2u + 29u * 3u] = 0x82u;
    script[3u + 29u * 3u] = 0x00u;
    script[4u + 29u * 3u] = 0x00u;
    script[2u + 30u * 3u] = 0xFFu;
    mock_set_script(&m, script, 2u + 31u * 3u);
    rc = touch_boot_send_raw(&mock_ops, &m, &board, &regs, &st, cfg, 33u);
    CHECK_EQ(rc, TOUCH_BOOT_OK);
    CHECK_EQ(count_delay(&m, TOUCH_BOOT_POLL_DELAY_US), 29u);
    CHECK_EQ(count_wr_cmd(&m, TOUCH_BOOT_CMD_START_SEND_CFG), 30u);
    CHECK_EQ(count_wr_len(&m, 35u), 1u);

    /* 30 anomalous misses: prepare timeout; enable restore still runs. */
    memset(&st, 0, sizeof(st));
    mock_init(&m);
    script[0] = 0xBBu;
    script[1] = 0xFFu;
    for (i = 0u; i < 30u; i++) {
        script[2u + i * 3u] = 0x00u;
        script[3u + i * 3u] = 0x00u;
        script[4u + i * 3u] = 0x00u;
    }
    mock_set_script(&m, script, 2u + 30u * 3u);
    rc = touch_boot_send_raw(&mock_ops, &m, &board, &regs, &st, cfg, 33u);
    CHECK_EQ(rc, TOUCH_BOOT_ERR_CFG_PREPARE_TIMEOUT);
    CHECK_EQ(count_delay(&m, TOUCH_BOOT_POLL_DELAY_US), 30u);
    CHECK_EQ(count_wr_cmd(&m, TOUCH_BOOT_CMD_START_SEND_CFG), 31u);
    CHECK_EQ(count_wr_len(&m, 35u), 0u);
    CHECK_EQ(st.disable_refs, 0u);
    CHECK_EQ(m.ev[m.nev - 1u].len, 3u);
    CHECK_EQ(m.ev[m.nev - 1u].bytes[2], TOUCH_BOOT_DOZE_ENABLE_DATA);
}

static void test_cfg_addr_range_preflight(void)
{
    uint8_t cfg[784];
    uint8_t script[] = { 0xBBu, 0xFFu, 0x82u, 0x00u, 0x00u, 0xFFu };
    struct tb_mock m;
    struct touch_boot_state st;
    struct touch_boot_board board = tb_board();
    struct touch_boot_regs regs = tb_regs();
    int rc;

    build_valid_cfg(cfg);

    /* cfg_addr 0xFFFF + 784 leaves the 16-bit register space: rejected
     * before any config byte is written. */
    regs.cfg_addr = 0xFFFFu;
    memset(&st, 0, sizeof(st));
    mock_init(&m);
    mock_set_script(&m, script, sizeof(script));
    rc = touch_boot_send_config(&mock_ops, &m, &board, &regs, &st, cfg, 784u);
    CHECK_EQ(rc, TOUCH_BOOT_ERR_ADDR_RANGE);
    CHECK_EQ(count_wr_len(&m, 256u), 0u);
    CHECK_EQ(count_wr_len(&m, 24u), 0u);
    CHECK_EQ(count_wr_cmd(&m, TOUCH_BOOT_CMD_END_SEND_CFG), 0u);
    CHECK_EQ(st.disable_refs, 0u);
    CHECK_EQ(m.ev[m.nev - 1u].len, 3u);
    CHECK_EQ(m.ev[m.nev - 1u].bytes[2], TOUCH_BOOT_DOZE_ENABLE_DATA);

    /* Exact fit: 0x10000 - 784 = 0xFCD0 succeeds; last chunk starts at
     * 0xFCD0 + 762 = 0xFFCA. */
    regs.cfg_addr = 0xFCD0u;
    memset(&st, 0, sizeof(st));
    mock_init(&m);
    mock_set_script(&m, script, sizeof(script));
    rc = touch_boot_send_config(&mock_ops, &m, &board, &regs, &st, cfg, 784u);
    CHECK_EQ(rc, TOUCH_BOOT_OK);
    CHECK_EQ(count_wr_len(&m, 256u), 3u);
    CHECK_EQ(count_wr_len(&m, 24u), 1u);
    {
        size_t i;
        int seen = 0;

        for (i = 0u; i < m.nev; i++) {
            const struct tb_event *e = &m.ev[i];
            if (e->type == TB_EV_WR && e->len == 24u) {
                seen = 1;
                CHECK_EQ(e->bytes[0], 0xFFu);
                CHECK_EQ(e->bytes[1], 0xCAu);
            }
        }
        CHECK_EQ(seen, 1);
    }
}

static void test_doze_refcount_semantics(void)
{
    const uint8_t script[] = { 0xBBu };
    struct tb_mock m;
    struct touch_boot_state st;
    struct touch_boot_board board = tb_board();
    struct touch_boot_regs regs = tb_regs();
    int rc;

    memset(&st, 0, sizeof(st));
    mock_init(&m);
    mock_set_script(&m, script, sizeof(script));

    /* Unbalanced enable with no prior disable: error, zero events. */
    rc = touch_boot_doze_enable(&mock_ops, &m, &board, &regs, &st);
    CHECK_EQ(rc, TOUCH_BOOT_ERR_DOZE_UNBALANCED);
    CHECK_EQ(m.nev, 0u);

    /* disable #1: hardware sequence runs. */
    rc = touch_boot_doze_disable(&mock_ops, &m, &board, &regs, &st);
    CHECK_EQ(rc, TOUCH_BOOT_OK);
    CHECK_EQ(st.disable_refs, 1u);
    CHECK_EQ(m.nev, 3u);

    /* disable #2 and #3: nested, no hardware access. */
    rc = touch_boot_doze_disable(&mock_ops, &m, &board, &regs, &st);
    CHECK_EQ(rc, TOUCH_BOOT_OK);
    CHECK_EQ(st.disable_refs, 2u);
    CHECK_EQ(m.nev, 3u);
    rc = touch_boot_doze_disable(&mock_ops, &m, &board, &regs, &st);
    CHECK_EQ(rc, TOUCH_BOOT_OK);
    CHECK_EQ(st.disable_refs, 3u);
    CHECK_EQ(m.nev, 3u);

    /* enable #1 and #2: nested, only decrement. */
    rc = touch_boot_doze_enable(&mock_ops, &m, &board, &regs, &st);
    CHECK_EQ(rc, TOUCH_BOOT_OK);
    CHECK_EQ(st.disable_refs, 2u);
    CHECK_EQ(m.nev, 3u);
    rc = touch_boot_doze_enable(&mock_ops, &m, &board, &regs, &st);
    CHECK_EQ(rc, TOUCH_BOOT_OK);
    CHECK_EQ(st.disable_refs, 1u);
    CHECK_EQ(m.nev, 3u);

    /* enable #3: last nesting level (1 -> 0), 0xCC write, count cleared. */
    rc = touch_boot_doze_enable(&mock_ops, &m, &board, &regs, &st);
    CHECK_EQ(rc, TOUCH_BOOT_OK);
    CHECK_EQ(st.disable_refs, 0u);
    CHECK_EQ(m.nev, 4u);
    CHECK_EQ(m.ev[3u].type, TB_EV_WR);
    CHECK_EQ(m.ev[3u].len, 3u);
    CHECK_EQ(m.ev[3u].bytes[2], TOUCH_BOOT_DOZE_ENABLE_DATA);

    /* enable #4: unbalanced again. */
    rc = touch_boot_doze_enable(&mock_ops, &m, &board, &regs, &st);
    CHECK_EQ(rc, TOUCH_BOOT_ERR_DOZE_UNBALANCED);
    CHECK_EQ(m.nev, 4u);
}

static void test_doze_failures_do_not_pollute_refs(void)
{
    struct tb_mock m;
    struct touch_boot_state st;
    struct touch_boot_board board = tb_board();
    struct touch_boot_regs regs = tb_regs();
    int rc;

    /* Disable timeout: 10 polls all read 0x00 (neither 0xAA nor 0xBB) so
     * every round re-sends 0xAA; disable_refs must stay 0. */
    memset(&st, 0, sizeof(st));
    mock_init(&m);
    rc = touch_boot_doze_disable(&mock_ops, &m, &board, &regs, &st);
    CHECK_EQ(rc, TOUCH_BOOT_ERR_DOZE_DISABLE_TIMEOUT);
    CHECK_EQ(st.disable_refs, 0u);
    CHECK_EQ(m.nev, 32u); /* WR AA, DELAY, then 10x (RD, WR AA, DELAY) */
    CHECK_EQ(count_wr_len(&m, 3u), 11u);
    CHECK_EQ(count_ev(&m, TB_EV_RD), 10u);
    rc = touch_boot_doze_enable(&mock_ops, &m, &board, &regs, &st);
    CHECK_EQ(rc, TOUCH_BOOT_ERR_DOZE_UNBALANCED);
    CHECK_EQ(m.nev, 32u);

    /* Disable with a failing initial write: no state change. */
    memset(&st, 0, sizeof(st));
    mock_init(&m);
    m.fail_at = 1;
    m.fail_code = -77;
    rc = touch_boot_doze_disable(&mock_ops, &m, &board, &regs, &st);
    CHECK_EQ(rc, -77);
    CHECK_EQ(st.disable_refs, 0u);
    CHECK_EQ(m.nev, 1u);

    /* Disable with a failing status read: no state change, no retries. */
    memset(&st, 0, sizeof(st));
    mock_init(&m);
    m.fail_at = 3;
    m.fail_code = -78;
    rc = touch_boot_doze_disable(&mock_ops, &m, &board, &regs, &st);
    CHECK_EQ(rc, -78);
    CHECK_EQ(st.disable_refs, 0u);
    CHECK_EQ(m.nev, 3u);

    /* Enable whose 0xCC write fails: disable_refs stays 1; a retry works. */
    memset(&st, 0, sizeof(st));
    mock_init(&m);
    {
        const uint8_t script[] = { 0xBBu };

        mock_set_script(&m, script, 1u);
    }
    rc = touch_boot_doze_disable(&mock_ops, &m, &board, &regs, &st);
    CHECK_EQ(rc, TOUCH_BOOT_OK);
    CHECK_EQ(st.disable_refs, 1u);
    m.fail_at = 4;
    m.fail_code = -79;
    rc = touch_boot_doze_enable(&mock_ops, &m, &board, &regs, &st);
    CHECK_EQ(rc, -79);
    CHECK_EQ(st.disable_refs, 1u);
    m.fail_at = 0;
    rc = touch_boot_doze_enable(&mock_ops, &m, &board, &regs, &st);
    CHECK_EQ(rc, TOUCH_BOOT_OK);
    CHECK_EQ(st.disable_refs, 0u);
    CHECK_EQ(m.nev, 5u);

    /* Nested pair where the outer enable fails: inner enable still later
     * drives hardware and the counts never go negative or stale. */
    memset(&st, 0, sizeof(st));
    mock_init(&m);
    {
        const uint8_t script[] = { 0xBBu };

        mock_set_script(&m, script, 1u);
    }
    rc = touch_boot_doze_disable(&mock_ops, &m, &board, &regs, &st);
    CHECK_EQ(rc, TOUCH_BOOT_OK);
    rc = touch_boot_doze_disable(&mock_ops, &m, &board, &regs, &st);
    CHECK_EQ(rc, TOUCH_BOOT_OK);
    CHECK_EQ(st.disable_refs, 2u);
    rc = touch_boot_doze_enable(&mock_ops, &m, &board, &regs, &st);
    CHECK_EQ(rc, TOUCH_BOOT_OK);
    CHECK_EQ(st.disable_refs, 1u);
    CHECK_EQ(m.nev, 3u); /* nested enable touched no hardware */
    m.fail_at = 4;
    m.fail_code = -80;
    rc = touch_boot_doze_enable(&mock_ops, &m, &board, &regs, &st);
    CHECK_EQ(rc, -80);
    CHECK_EQ(st.disable_refs, 1u);
    m.fail_at = 0;
    rc = touch_boot_doze_enable(&mock_ops, &m, &board, &regs, &st);
    CHECK_EQ(rc, TOUCH_BOOT_OK);
    CHECK_EQ(st.disable_refs, 0u);
    CHECK_EQ(m.nev, 5u);
}

static void test_i2c_fail_fast_no_retry(void)
{
    uint8_t cfg[784];
    const uint8_t script[] = { 0xBBu, 0xFFu, 0x82u, 0x00u, 0x00u, 0xFFu };
    struct tb_mock m;
    struct touch_boot_state st;
    struct touch_boot_board board = tb_board();
    struct touch_boot_regs regs = tb_regs();
    int rc;

    build_valid_cfg(cfg);

    /* Second config chunk write fails: abort immediately, no third chunk,
     * no retry; the doze enable restore still runs afterwards. */
    memset(&st, 0, sizeof(st));
    mock_init(&m);
    mock_set_script(&m, script, sizeof(script));
    m.fail_at = 8; /* 1 WR AA, 2 DELAY, 3 RD BB, 4 RD FF, 5 WR 0x80,
                    * 6 RD 82.., 7 WR chunk#1, 8 WR chunk#2 */
    m.fail_code = -42;
    rc = touch_boot_send_config(&mock_ops, &m, &board, &regs, &st, cfg, 784u);
    CHECK_EQ(rc, -42);
    CHECK_EQ(m.nev, 9u); /* 8 failing + 1 enable write, no retries */
    CHECK_EQ(count_wr_len(&m, 256u), 2u);
    CHECK_EQ(st.disable_refs, 0u);

    /* Status read fails during doze disable: abort immediately, no enable
     * restore (the disable never succeeded), no download. */
    memset(&st, 0, sizeof(st));
    mock_init(&m);
    mock_set_script(&m, script, sizeof(script));
    m.fail_at = 3;
    m.fail_code = -43;
    rc = touch_boot_send_config(&mock_ops, &m, &board, &regs, &st, cfg, 784u);
    CHECK_EQ(rc, -43);
    CHECK_EQ(m.nev, 3u);
    CHECK_EQ(st.disable_refs, 0u);

    /* Read error during the prepare handshake: fail fast. */
    memset(&st, 0, sizeof(st));
    mock_init(&m);
    mock_set_script(&m, script, sizeof(script));
    m.fail_at = 6;
    m.fail_code = -44;
    rc = touch_boot_send_config(&mock_ops, &m, &board, &regs, &st, cfg, 784u);
    CHECK_EQ(rc, -44);
    CHECK_EQ(m.nev, 7u); /* 6 failing + 1 enable write */
    CHECK_EQ(count_wr_len(&m, 256u), 0u);
    CHECK_EQ(st.disable_refs, 0u);
}

/* ------------------------------------------------------------------ */
/* --dump mode: one scripted run printed as an event stream.          */
/* ------------------------------------------------------------------ */

static int hex_val(int c)
{
    if (c >= '0' && c <= '9') {
        return c - '0';
    }
    if (c >= 'a' && c <= 'f') {
        return c - 'a' + 10;
    }
    if (c >= 'A' && c <= 'F') {
        return c - 'A' + 10;
    }
    return -1;
}

static size_t parse_hex_blob(const char *text, uint8_t *out, size_t cap)
{
    size_t n = 0u;

    while (text != NULL && *text != '\0') {
        int hi;
        int lo;

        if (*text == ',') {
            text++;
            continue;
        }
        hi = hex_val((unsigned char)text[0]);
        if (hi < 0 || text[1] == '\0') {
            break;
        }
        lo = hex_val((unsigned char)text[1]);
        if (lo < 0) {
            break;
        }
        if (n < cap) {
            out[n] = (uint8_t)((hi << 4) | lo);
        }
        n++;
        text += 2;
    }
    return n;
}

static int run_dump(int argc, char **argv)
{
    static uint8_t cfg[1024];
    static uint8_t script[TB_MOCK_MAX_SCRIPT];
    struct tb_mock m;
    struct touch_boot_state st;
    struct touch_boot_board board = tb_board();
    struct touch_boot_regs regs = tb_regs();
    size_t cfg_len;
    size_t script_len;
    size_t i;
    int rc;

    if (argc < 3) {
        fprintf(stderr, "usage: %s --dump <cfg-hex> [read-script-hex]\n",
                argv[0]);
        return 2;
    }
    cfg_len = parse_hex_blob(argv[2], cfg, sizeof(cfg));
    script_len = (argc >= 4) ? parse_hex_blob(argv[3], script,
                                              sizeof(script)) : 0u;

    memset(&st, 0, sizeof(st));
    mock_init(&m);
    mock_set_script(&m, script, script_len);

    (void)touch_boot_power_on_and_reset(&mock_ops, &m, &board, &st);
    rc = touch_boot_send_raw(&mock_ops, &m, &board, &regs, &st, cfg, cfg_len);

    for (i = 0u; i < m.nev; i++) {
        const struct tb_event *e = &m.ev[i];
        size_t k;

        switch (e->type) {
        case TB_EV_PWR:
            printf("PWR %u %u\n", e->arg0, e->arg1);
            break;
        case TB_EV_RST:
            printf("RST %u %u\n", e->arg0, e->arg1);
            break;
        case TB_EV_DELAY:
            printf("DELAY %u\n", e->arg0);
            break;
        case TB_EV_RD:
            printf("RD %04X %u ", e->arg0, e->arg1);
            for (k = 0u; k < e->len; k++) {
                printf("%02X", e->bytes[k]);
            }
            printf("\n");
            break;
        default:
            printf("WR %u ", (unsigned)e->len);
            for (k = 0u; k < e->len; k++) {
                printf("%02X", e->bytes[k]);
            }
            printf("\n");
            break;
        }
    }
    printf("RESULT %d %u %d\n", rc, (unsigned)st.disable_refs, st.powered);
    fflush(stdout);
    return 0;
}

int main(int argc, char **argv)
{
    if (argc >= 2 && strcmp(argv[1], "--dump") == 0) {
        return run_dump(argc, argv);
    }

    test_power_on_and_reset();
    test_power_on_validation_negatives();
    test_validate_cfg_paths();
    test_command_frames_values();
    test_large_flow_exact_sequence();
    test_large_flow_prepare_anomaly_resend();
    test_small_large_threshold();
    test_send_config_rejects_invalid_without_io();
    test_command_free_poll_bounds();
    test_prepare_poll_bounds();
    test_cfg_addr_range_preflight();
    test_doze_refcount_semantics();
    test_doze_failures_do_not_pollute_refs();
    test_i2c_fail_fast_no_retry();

    if (g_fail == 0) {
        printf("PASS test_touch_boot\n");
        return 0;
    }
    fprintf(stderr, "%d check failure(s)\n", g_fail);
    return 1;
}
