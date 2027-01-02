/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for drivers/protocol/pmic-rtc (T-M2-24 PMIC RTC time core).
 *
 * Two modes:
 *   1. no arguments: self-test covering default config, NULL/callback
 *      validation, read_raw normal/wrap/equality/error branches, offset
 *      modulo-2^32 addition, read_time_tm, set_time exact callback order and
 *      register state for alarm-enabled and alarm-disabled paths, per-step
 *      error abort without later callbacks, compute_offset, Gregorian
 *      boundaries/leap-year rules, invalid dates and round trips.
 *   2. --harness: stdin line protocol driven by tests/test_pmic_rtc.py for
 *      board.toml address cross-checks and independent Python oracle
 *      comparisons over register scripts and >=10000 calendar dates.
 *
 * Every check prints the defect it catches on failure.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "pmic_rtc.h"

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

#define SENTINEL_U32 0xA5A5A5A5u
#define SIM_MAX_LOG 32u

typedef struct sim_call {
    char kind; /* 'R', 'W', 'M' */
    uint32_t addr;
    uint32_t len;
    uint8_t data[4];
    uint8_t mask;
    uint8_t bits;
    uint8_t old;
    int rc;
} sim_call_t;

typedef struct sim {
    pmic_rtc_cfg_t cfg;
    uint8_t rtc_blk[256];
    uint8_t alarm_blk[256];
    uint8_t bulk1[4];
    uint8_t bulk2[4];
    uint8_t lsb;
    uint32_t bulk_count;
    int calls;
    int err_call;
    int err_code;
    uint32_t n_log;
    sim_call_t log[SIM_MAX_LOG];
} sim_t;

static void put_le32(uint8_t out[4], uint32_t value)
{
    out[0] = (uint8_t)(value & 0xFFu);
    out[1] = (uint8_t)((value >> 8) & 0xFFu);
    out[2] = (uint8_t)((value >> 16) & 0xFFu);
    out[3] = (uint8_t)((value >> 24) & 0xFFu);
}

static void sim_init(sim_t *s, const pmic_rtc_cfg_t *cfg)
{
    memset(s, 0, sizeof(*s));
    s->cfg = *cfg;
}

static int sim_block_lookup(sim_t *s, uint32_t addr, uint32_t len,
                            uint8_t **block_out, uint32_t *off_out)
{
    uint32_t off;

    if (len == 0u || addr < 0x6000u || addr >= 0x6200u) {
        return 0;
    }
    if (addr >= 0x6000u && addr < 0x6100u) {
        off = addr - 0x6000u;
        if (off + len > 256u) {
            return 0;
        }
        *block_out = s->rtc_blk;
        *off_out = off;
        return 1;
    }
    if (addr >= 0x6100u && addr < 0x6200u) {
        off = addr - 0x6100u;
        if (off + len > 256u) {
            return 0;
        }
        *block_out = s->alarm_blk;
        *off_out = off;
        return 1;
    }
    return 0;
}

static sim_call_t *sim_new_log(sim_t *s, char kind, uint32_t addr, uint32_t len)
{
    sim_call_t *c;

    if (s->n_log >= SIM_MAX_LOG) {
        return NULL;
    }
    c = &s->log[s->n_log];
    s->n_log++;
    memset(c, 0, sizeof(*c));
    c->kind = kind;
    c->addr = addr;
    c->len = len;
    return c;
}

static int sim_read(void *user, uint32_t addr, uint8_t *buf, uint32_t len)
{
    sim_t *s = (sim_t *)user;
    sim_call_t *c;
    int call_no = ++s->calls;
    uint32_t i;

    c = sim_new_log(s, 'R', addr, len);
    if (s->err_call == call_no) {
        if (c != NULL) {
            c->rc = s->err_code;
        }
        return s->err_code;
    }
    if (len == PMIC_RTC_TIME_BYTES) {
        const uint8_t *src = (s->bulk_count == 0u) ? s->bulk1 : s->bulk2;
        s->bulk_count++;
        for (i = 0u; i < PMIC_RTC_TIME_BYTES; i++) {
            buf[i] = src[i];
            if (c != NULL) {
                c->data[i] = src[i];
            }
        }
        if (c != NULL) {
            c->rc = 0;
        }
        return 0;
    }
    if (len == 1u) {
        buf[0] = s->lsb;
        if (c != NULL) {
            c->data[0] = s->lsb;
            c->rc = 0;
        }
        return 0;
    }
    if (c != NULL) {
        c->rc = PMIC_RTC_ERR_ARG;
    }
    return PMIC_RTC_ERR_ARG;
}

static int sim_write(void *user, uint32_t addr, const uint8_t *buf, uint32_t len)
{
    sim_t *s = (sim_t *)user;
    sim_call_t *c;
    uint8_t *block = NULL;
    uint32_t off = 0u;
    int call_no = ++s->calls;
    uint32_t i;

    c = sim_new_log(s, 'W', addr, len);
    if (s->err_call == call_no) {
        if (c != NULL) {
            c->rc = s->err_code;
        }
        return s->err_code;
    }
    if (!sim_block_lookup(s, addr, len, &block, &off) || len > 4u) {
        if (c != NULL) {
            c->rc = PMIC_RTC_ERR_ARG;
        }
        return PMIC_RTC_ERR_ARG;
    }
    for (i = 0u; i < len; i++) {
        block[off + i] = buf[i];
        if (c != NULL) {
            c->data[i] = buf[i];
        }
    }
    if (c != NULL) {
        c->rc = 0;
    }
    return 0;
}

static int sim_rmw(void *user, uint32_t addr, uint8_t mask, uint8_t bits,
                   uint8_t *old_val_out)
{
    sim_t *s = (sim_t *)user;
    sim_call_t *c;
    uint8_t *block = NULL;
    uint32_t off = 0u;
    int call_no = ++s->calls;
    uint8_t old;

    c = sim_new_log(s, 'M', addr, 0u);
    if (c != NULL) {
        c->mask = mask;
        c->bits = bits;
    }
    if (s->err_call == call_no) {
        if (c != NULL) {
            c->rc = s->err_code;
        }
        return s->err_code;
    }
    if (!sim_block_lookup(s, addr, 1u, &block, &off)) {
        if (c != NULL) {
            c->rc = PMIC_RTC_ERR_ARG;
        }
        return PMIC_RTC_ERR_ARG;
    }
    old = block[off];
    block[off] = (uint8_t)((old & (uint8_t)(~mask)) | (bits & mask));
    if (old_val_out != NULL) {
        *old_val_out = old;
    }
    if (c != NULL) {
        c->old = old;
        c->rc = 0;
    }
    return 0;
}

static void sim_make_regio(sim_t *s, pmic_rtc_regio_t *r)
{
    r->read = sim_read;
    r->write = sim_write;
    r->rmw = sim_rmw;
    r->user = s;
}

static void sim_script_read(sim_t *s, const uint8_t bulk1[4], uint8_t lsb,
                            const uint8_t bulk2[4])
{
    memcpy(s->bulk1, bulk1, 4u);
    memcpy(s->bulk2, bulk2, 4u);
    s->lsb = lsb;
    s->bulk_count = 0u;
}

static void check_call(const sim_call_t *c, char kind, uint32_t addr,
                       uint32_t len, int line)
{
    if (c->kind != kind || c->addr != addr || c->len != len || c->rc != 0) {
        fprintf(stderr,
                "FAIL: line %d expected call %c addr=0x%x len=%u rc=0, "
                "got %c addr=0x%x len=%u rc=%d\n",
                line, kind, (unsigned)addr, (unsigned)len, c->kind,
                (unsigned)c->addr, (unsigned)c->len, c->rc);
        g_fail++;
    }
}

static void test_default_and_null(void)
{
    pmic_rtc_cfg_t cfg;
    pmic_rtc_regio_t regio;
    pmic_rtc_regio_t bad;
    sim_t sim;
    uint32_t out32 = SENTINEL_U32;
    pmic_rtc_tm_t out_tm;
    uint8_t dummy[4] = {0u, 0u, 0u, 0u};

    memset(&cfg, 0, sizeof(cfg));
    pmic_rtc_cfg_pm8150_default(&cfg);
    CHECK_EQ(cfg.ctrl_addr, 0x6046u);
    CHECK_EQ(cfg.write_addr, 0x6040u);
    CHECK_EQ(cfg.read_addr, 0x6048u);
    CHECK_EQ(cfg.alarm_ctrl_addr, 0x6146u);
    pmic_rtc_cfg_pm8150_default(NULL);

    sim_init(&sim, &cfg);
    sim_make_regio(&sim, &regio);
    memset(&out_tm, 0x5A, sizeof(out_tm));

    /* NULL cfg / regio / output pointers. */
    CHECK_EQ(pmic_rtc_read_raw(NULL, &regio, &out32), PMIC_RTC_ERR_ARG);
    CHECK_EQ(pmic_rtc_read_raw(&cfg, NULL, &out32), PMIC_RTC_ERR_ARG);
    CHECK_EQ(pmic_rtc_read_raw(&cfg, &regio, NULL), PMIC_RTC_ERR_ARG);
    CHECK_EQ(pmic_rtc_read_time_secs(NULL, &regio, 0u, &out32),
             PMIC_RTC_ERR_ARG);
    CHECK_EQ(pmic_rtc_read_time_secs(&cfg, NULL, 0u, &out32),
             PMIC_RTC_ERR_ARG);
    CHECK_EQ(pmic_rtc_read_time_secs(&cfg, &regio, 0u, NULL),
             PMIC_RTC_ERR_ARG);
    CHECK_EQ(pmic_rtc_read_time_tm(NULL, &regio, 0u, &out_tm),
             PMIC_RTC_ERR_ARG);
    CHECK_EQ(pmic_rtc_read_time_tm(&cfg, NULL, 0u, &out_tm),
             PMIC_RTC_ERR_ARG);
    CHECK_EQ(pmic_rtc_read_time_tm(&cfg, &regio, 0u, NULL),
             PMIC_RTC_ERR_ARG);
    CHECK_EQ(pmic_rtc_set_time_secs(NULL, &regio, 1u), PMIC_RTC_ERR_ARG);
    CHECK_EQ(pmic_rtc_set_time_secs(&cfg, NULL, 1u), PMIC_RTC_ERR_ARG);
    CHECK_EQ(pmic_rtc_tm_to_unix(NULL, &out32), PMIC_RTC_ERR_ARG);
    CHECK_EQ(pmic_rtc_tm_to_unix(&out_tm, NULL), PMIC_RTC_ERR_ARG);
    CHECK_EQ(pmic_rtc_unix_to_tm(0u, NULL), PMIC_RTC_ERR_ARG);

    /* Each callback pointer is mandatory. */
    bad = regio;
    bad.read = NULL;
    CHECK_EQ(pmic_rtc_read_raw(&cfg, &bad, &out32), PMIC_RTC_ERR_ARG);
    CHECK_EQ(pmic_rtc_set_time_secs(&cfg, &bad, 1u), PMIC_RTC_ERR_ARG);
    bad = regio;
    bad.write = NULL;
    CHECK_EQ(pmic_rtc_set_time_secs(&cfg, &bad, 1u), PMIC_RTC_ERR_ARG);
    bad = regio;
    bad.rmw = NULL;
    CHECK_EQ(pmic_rtc_set_time_secs(&cfg, &bad, 1u), PMIC_RTC_ERR_ARG);

    /* Failed validation must not invoke callbacks or touch outputs. */
    CHECK_EQ(sim.calls, 0);
    CHECK_EQ(out32, SENTINEL_U32);
    CHECK_EQ(pmic_rtc_unix_to_tm(0u, &out_tm), PMIC_RTC_OK);
    CHECK_EQ(out_tm.year, 1970u);
    (void)dummy;
}

static void test_read_raw_sequence(void)
{
    pmic_rtc_cfg_t cfg;
    pmic_rtc_regio_t regio;
    sim_t sim;
    uint8_t b1[4];
    uint8_t b2[4];
    uint32_t raw;
    int rc;

    pmic_rtc_cfg_pm8150_default(&cfg);

    /* Normal LE32 decode, two calls (4B then 1B), no third read. */
    sim_init(&sim, &cfg);
    sim_make_regio(&sim, &regio);
    b1[0] = 0x01u; b1[1] = 0x02u; b1[2] = 0x03u; b1[3] = 0x04u;
    b2[0] = 0xAAu; b2[1] = 0xBBu; b2[2] = 0xCCu; b2[3] = 0xDDu;
    sim_script_read(&sim, b1, 0x10u, b2);
    raw = SENTINEL_U32;
    rc = pmic_rtc_read_raw(&cfg, &regio, &raw);
    CHECK_EQ(rc, PMIC_RTC_OK);
    CHECK_EQ(raw, 0x04030201u);
    CHECK_EQ(sim.calls, 2);
    CHECK_EQ(sim.n_log, 2u);
    check_call(&sim.log[0], 'R', 0x6048u, 4u, __LINE__);
    check_call(&sim.log[1], 'R', 0x6048u, 1u, __LINE__);
    CHECK_EQ(sim.log[0].data[0], 0x01u);
    CHECK_EQ(sim.log[0].data[1], 0x02u);
    CHECK_EQ(sim.log[0].data[2], 0x03u);
    CHECK_EQ(sim.log[0].data[3], 0x04u);
    CHECK_EQ(sim.log[1].data[0], 0x10u);

    /* Equality boundary lsb == buf[0] must NOT trigger the retry (catches < vs <=). */
    sim_init(&sim, &cfg);
    sim_make_regio(&sim, &regio);
    b1[0] = 0x80u; b1[1] = 0x11u; b1[2] = 0x22u; b1[3] = 0x33u;
    put_le32(b2, 0x00000000u);
    sim_script_read(&sim, b1, 0x80u, b2);
    raw = SENTINEL_U32;
    rc = pmic_rtc_read_raw(&cfg, &regio, &raw);
    CHECK_EQ(rc, PMIC_RTC_OK);
    CHECK_EQ(sim.calls, 2);
    CHECK_EQ(raw, 0x33221180u);

    /* lsb > buf[0] also keeps the first bulk value and two calls. */
    sim_init(&sim, &cfg);
    sim_make_regio(&sim, &regio);
    b1[0] = 0x10u; b1[1] = 0x00u; b1[2] = 0x00u; b1[3] = 0x00u;
    put_le32(b2, 0x12345678u);
    sim_script_read(&sim, b1, 0x11u, b2);
    raw = SENTINEL_U32;
    rc = pmic_rtc_read_raw(&cfg, &regio, &raw);
    CHECK_EQ(rc, PMIC_RTC_OK);
    CHECK_EQ(sim.calls, 2);
    CHECK_EQ(raw, 0x00000010u);

    /* Carry wrap: lsb < buf[0] triggers 4B -> 1B -> 4B and uses second bulk. */
    sim_init(&sim, &cfg);
    sim_make_regio(&sim, &regio);
    b1[0] = 0xFFu; b1[1] = 0xFFu; b1[2] = 0xFFu; b1[3] = 0xFFu;
    put_le32(b2, 0x01000000u);
    sim_script_read(&sim, b1, 0x00u, b2);
    raw = SENTINEL_U32;
    rc = pmic_rtc_read_raw(&cfg, &regio, &raw);
    CHECK_EQ(rc, PMIC_RTC_OK);
    CHECK_EQ(sim.calls, 3);
    CHECK_EQ(sim.n_log, 3u);
    check_call(&sim.log[0], 'R', 0x6048u, 4u, __LINE__);
    check_call(&sim.log[1], 'R', 0x6048u, 1u, __LINE__);
    check_call(&sim.log[2], 'R', 0x6048u, 4u, __LINE__);
    CHECK_EQ(sim.log[0].data[0], 0xFFu);
    CHECK_EQ(sim.log[1].data[0], 0x00u);
    CHECK_EQ(sim.log[2].data[0], 0x00u);
    CHECK_EQ(sim.log[2].data[1], 0x00u);
    CHECK_EQ(sim.log[2].data[2], 0x00u);
    CHECK_EQ(sim.log[2].data[3], 0x01u);
    CHECK_EQ(raw, 0x01000000u);

    /* Second wrap variant. */
    sim_init(&sim, &cfg);
    sim_make_regio(&sim, &regio);
    b1[0] = 0xFFu; b1[1] = 0x00u; b1[2] = 0x00u; b1[3] = 0x00u;
    put_le32(b2, 0x78563412u);
    sim_script_read(&sim, b1, 0xFEu, b2);
    raw = SENTINEL_U32;
    rc = pmic_rtc_read_raw(&cfg, &regio, &raw);
    CHECK_EQ(rc, PMIC_RTC_OK);
    CHECK_EQ(sim.calls, 3);
    CHECK_EQ(raw, 0x78563412u);

    /* Error injection at calls 1, 2, 3: exact passthrough, no extra calls,
     * output untouched. Call 2/3 use wrap script to prove no hidden retry. */
    {
        int k;

        for (k = 1; k <= 3; k++) {
            int injected = (k == 2) ? -77 : (-4 - k);

            sim_init(&sim, &cfg);
            sim_make_regio(&sim, &regio);
            b1[0] = 0xFFu; b1[1] = 0x00u; b1[2] = 0x00u; b1[3] = 0x00u;
            put_le32(b2, 0x00000001u);
            sim_script_read(&sim, b1, 0x00u, b2);
            sim.err_call = k;
            sim.err_code = injected;
            raw = SENTINEL_U32;
            rc = pmic_rtc_read_raw(&cfg, &regio, &raw);
            CHECK_EQ(rc, injected);
            CHECK_EQ(sim.calls, k);
            CHECK_EQ(sim.n_log, (uint32_t)k);
            CHECK_EQ(sim.log[k - 1].rc, injected);
            CHECK_EQ(raw, SENTINEL_U32);
        }
    }
}

static void test_read_time_offset_and_tm(void)
{
    pmic_rtc_cfg_t cfg;
    pmic_rtc_regio_t regio;
    sim_t sim;
    uint8_t b1[4];
    uint8_t b2[4];
    uint32_t out;
    pmic_rtc_tm_t tm;
    int rc;

    pmic_rtc_cfg_pm8150_default(&cfg);

    /* raw = 0xFFFFFFFE, offset 5 wraps to 3 modulo 2^32. */
    sim_init(&sim, &cfg);
    sim_make_regio(&sim, &regio);
    put_le32(b1, 0xFFFFFFFEu);
    put_le32(b2, 0u);
    sim_script_read(&sim, b1, 0xFFu, b2);
    out = SENTINEL_U32;
    rc = pmic_rtc_read_time_secs(&cfg, &regio, 5u, &out);
    CHECK_EQ(rc, PMIC_RTC_OK);
    CHECK_EQ(sim.calls, 2);
    CHECK_EQ(out, 3u);

    /* raw = 100, offset = -16 (0xFFFFFFF0) -> 84. */
    sim_init(&sim, &cfg);
    sim_make_regio(&sim, &regio);
    put_le32(b1, 100u);
    put_le32(b2, 0u);
    sim_script_read(&sim, b1, 100u, b2);
    out = SENTINEL_U32;
    rc = pmic_rtc_read_time_secs(&cfg, &regio, 0xFFFFFFF0u, &out);
    CHECK_EQ(rc, PMIC_RTC_OK);
    CHECK_EQ(out, 84u);

    /* read_time_secs error passthrough. */
    sim_init(&sim, &cfg);
    sim_make_regio(&sim, &regio);
    put_le32(b1, 10u);
    put_le32(b2, 0u);
    sim_script_read(&sim, b1, 10u, b2);
    sim.err_call = 1;
    sim.err_code = -5;
    out = SENTINEL_U32;
    rc = pmic_rtc_read_time_secs(&cfg, &regio, 77u, &out);
    CHECK_EQ(rc, -5);
    CHECK_EQ(out, SENTINEL_U32);

    /* read_time_tm: raw 2024-02-29 00:00:00 with zero offset. */
    sim_init(&sim, &cfg);
    sim_make_regio(&sim, &regio);
    put_le32(b1, 1709164800u);
    put_le32(b2, 0u);
    sim_script_read(&sim, b1, 0x00u, b2);
    memset(&tm, 0x5A, sizeof(tm));
    rc = pmic_rtc_read_time_tm(&cfg, &regio, 0u, &tm);
    CHECK_EQ(rc, PMIC_RTC_OK);
    CHECK_EQ(tm.year, 2024u);
    CHECK_EQ(tm.mon, 2u);
    CHECK_EQ(tm.mday, 29u);
    CHECK_EQ(tm.hour, 0u);
    CHECK_EQ(tm.min, 0u);
    CHECK_EQ(tm.sec, 0u);
    CHECK_EQ(tm.wday, 4u);

    /* read_time_tm applies wrapping offset before conversion. */
    sim_init(&sim, &cfg);
    sim_make_regio(&sim, &regio);
    put_le32(b1, 0xFFFFFFF0u);
    put_le32(b2, 0u);
    sim_script_read(&sim, b1, 0xFFu, b2);
    memset(&tm, 0x5A, sizeof(tm));
    rc = pmic_rtc_read_time_tm(&cfg, &regio, 16u, &tm);
    CHECK_EQ(rc, PMIC_RTC_OK);
    CHECK_EQ(tm.year, 1970u);
    CHECK_EQ(tm.mon, 1u);
    CHECK_EQ(tm.mday, 1u);
    CHECK_EQ(tm.wday, 4u);

    /* read_time_tm error passthrough leaves output untouched. */
    sim_init(&sim, &cfg);
    sim_make_regio(&sim, &regio);
    put_le32(b1, 0u);
    put_le32(b2, 0u);
    sim_script_read(&sim, b1, 0u, b2);
    sim.err_call = 2;
    sim.err_code = -31;
    memset(&tm, 0x5A, sizeof(tm));
    rc = pmic_rtc_read_time_tm(&cfg, &regio, 0u, &tm);
    CHECK_EQ(rc, -31);
    CHECK_EQ(tm.year, 0x5A5Au);
}

static void sim_init_regs(sim_t *s, const pmic_rtc_cfg_t *cfg,
                          uint8_t alarm_ctrl, uint8_t ctrl,
                          const uint8_t write_init[4], int err_call,
                          int err_code)
{
    sim_init(s, cfg);
    s->alarm_blk[0x46] = alarm_ctrl;
    s->rtc_blk[0x46] = ctrl;
    memcpy(&s->rtc_blk[0x40], write_init, 4u);
    s->err_call = err_call;
    s->err_code = err_code;
}

static void check_log_entry(const sim_call_t *c, char kind, uint32_t addr,
                            uint8_t mask, uint8_t bits, uint8_t old,
                            int line)
{
    if (c->kind != kind || c->addr != addr || c->rc != 0 ||
        (kind == 'M' && (c->mask != mask || c->bits != bits || c->old != old))) {
        fprintf(stderr,
                "FAIL: line %d expected %c addr=0x%x mask=%02x bits=%02x "
                "old=%02x rc=0, got %c addr=0x%x mask=%02x bits=%02x old=%02x "
                "rc=%d\n",
                line, kind, (unsigned)addr, (unsigned)mask, (unsigned)bits,
                (unsigned)old, c->kind, (unsigned)c->addr, (unsigned)c->mask,
                (unsigned)c->bits, (unsigned)c->old, c->rc);
        g_fail++;
    }
}

static void check_log_write(const sim_call_t *c, uint32_t addr, uint32_t len,
                            const uint8_t *data, int line)
{
    uint32_t i;

    if (c->kind != 'W' || c->addr != addr || c->len != len || c->rc != 0) {
        fprintf(stderr,
                "FAIL: line %d expected W addr=0x%x len=%u rc=0, "
                "got %c addr=0x%x len=%u rc=%d\n",
                line, (unsigned)addr, (unsigned)len, c->kind,
                (unsigned)c->addr, (unsigned)c->len, c->rc);
        g_fail++;
        return;
    }
    for (i = 0u; i < len; i++) {
        if (c->data[i] != data[i]) {
            fprintf(stderr,
                    "FAIL: line %d write data[%u]=%02x want %02x\n",
                    line, (unsigned)i, (unsigned)c->data[i],
                    (unsigned)data[i]);
            g_fail++;
        }
    }
}

static void test_set_time_sequence(void)
{
    pmic_rtc_cfg_t cfg;
    pmic_rtc_regio_t regio;
    sim_t sim;
    uint8_t winit[4] = {0xAAu, 0xBBu, 0xCCu, 0xDDu};
    uint8_t data0 = 0x00u;
    uint8_t data1[3] = {0x56u, 0x34u, 0x12u};
    uint8_t data2 = 0x78u;
    int rc;

    pmic_rtc_cfg_pm8150_default(&cfg);

    /* Case A: alarm enabled, RTC enabled: exactly 7 callbacks in order. */
    sim_init_regs(&sim, &cfg, 0x80u, 0x80u, winit, 0, 0);
    sim_make_regio(&sim, &regio);
    rc = pmic_rtc_set_time_secs(&cfg, &regio, 0x12345678u);
    CHECK_EQ(rc, PMIC_RTC_OK);
    CHECK_EQ(sim.calls, 7);
    CHECK_EQ(sim.n_log, 7u);
    check_log_entry(&sim.log[0], 'M', 0x6146u, 0x80u, 0x00u, 0x80u, __LINE__);
    check_log_entry(&sim.log[1], 'M', 0x6046u, 0x80u, 0x00u, 0x80u, __LINE__);
    check_log_write(&sim.log[2], 0x6040u, 1u, &data0, __LINE__);
    check_log_write(&sim.log[3], 0x6041u, 3u, data1, __LINE__);
    check_log_write(&sim.log[4], 0x6040u, 1u, &data2, __LINE__);
    check_log_entry(&sim.log[5], 'M', 0x6046u, 0x80u, 0x80u, 0x00u, __LINE__);
    check_log_entry(&sim.log[6], 'M', 0x6146u, 0x80u, 0x80u, 0x00u, __LINE__);
    CHECK_EQ(sim.alarm_blk[0x46], 0x80u);
    CHECK_EQ(sim.rtc_blk[0x46], 0x80u);
    CHECK_EQ(sim.rtc_blk[0x40], 0x78u);
    CHECK_EQ(sim.rtc_blk[0x41], 0x56u);
    CHECK_EQ(sim.rtc_blk[0x42], 0x34u);
    CHECK_EQ(sim.rtc_blk[0x43], 0x12u);

    /* Case B: alarm disabled, RTC disabled, other bits preserved.
     * Only 6 callbacks: restore-alarm step must be omitted. */
    sim_init_regs(&sim, &cfg, 0x05u, 0x03u, winit, 0, 0);
    sim_make_regio(&sim, &regio);
    rc = pmic_rtc_set_time_secs(&cfg, &regio, 0x00000000u);
    CHECK_EQ(rc, PMIC_RTC_OK);
    CHECK_EQ(sim.calls, 6);
    CHECK_EQ(sim.n_log, 6u);
    check_log_entry(&sim.log[0], 'M', 0x6146u, 0x80u, 0x00u, 0x05u, __LINE__);
    check_log_entry(&sim.log[1], 'M', 0x6046u, 0x80u, 0x00u, 0x03u, __LINE__);
    check_log_write(&sim.log[2], 0x6040u, 1u, &data0, __LINE__);
    {
        uint8_t zeros[3] = {0x00u, 0x00u, 0x00u};
        check_log_write(&sim.log[3], 0x6041u, 3u, zeros, __LINE__);
    }
    check_log_write(&sim.log[4], 0x6040u, 1u, &data0, __LINE__);
    check_log_entry(&sim.log[5], 'M', 0x6046u, 0x80u, 0x80u, 0x03u, __LINE__);
    CHECK_EQ(sim.alarm_blk[0x46], 0x05u);
    CHECK_EQ(sim.rtc_blk[0x46], 0x83u);
    CHECK_EQ(sim.rtc_blk[0x40], 0x00u);
    CHECK_EQ(sim.rtc_blk[0x41], 0x00u);
    CHECK_EQ(sim.rtc_blk[0x42], 0x00u);
    CHECK_EQ(sim.rtc_blk[0x43], 0x00u);

    /* Case C: enabled path with non-enable bits preserved in both registers. */
    sim_init_regs(&sim, &cfg, 0x85u, 0x35u, winit, 0, 0);
    sim_make_regio(&sim, &regio);
    rc = pmic_rtc_set_time_secs(&cfg, &regio, 0xABCDEF01u);
    CHECK_EQ(rc, PMIC_RTC_OK);
    CHECK_EQ(sim.calls, 7);
    CHECK_EQ(sim.log[0].old, 0x85u);
    CHECK_EQ(sim.log[1].old, 0x35u);
    CHECK_EQ(sim.log[5].old, 0x35u);
    CHECK_EQ(sim.log[6].old, 0x05u);
    CHECK_EQ(sim.alarm_blk[0x46], 0x85u);
    CHECK_EQ(sim.rtc_blk[0x46], 0xB5u);
    CHECK_EQ(sim.rtc_blk[0x40], 0x01u);
    CHECK_EQ(sim.rtc_blk[0x41], 0xEFu);
    CHECK_EQ(sim.rtc_blk[0x42], 0xCDu);
    CHECK_EQ(sim.rtc_blk[0x43], 0xABu);

    /* Error injection at every step of the alarm-enabled 7-call path. */
    {
        sim_t base;

        sim_init_regs(&base, &cfg, 0x80u, 0x80u, winit, 0, 0);
        sim_make_regio(&base, &regio);
        rc = pmic_rtc_set_time_secs(&cfg, &regio, 0x12345678u);
        CHECK_EQ(rc, PMIC_RTC_OK);

        {
            const uint8_t exp_alarm[8] = {
                0x00u, 0x80u, 0x00u, 0x00u, 0x00u, 0x00u, 0x00u, 0x00u
            };
            const uint8_t exp_ctrl[8] = {
                0x00u, 0x80u, 0x80u, 0x00u, 0x00u, 0x00u, 0x00u, 0x80u
            };
            const uint8_t exp_write[8][4] = {
                {0x00u, 0x00u, 0x00u, 0x00u},
                {0xAAu, 0xBBu, 0xCCu, 0xDDu},
                {0xAAu, 0xBBu, 0xCCu, 0xDDu},
                {0xAAu, 0xBBu, 0xCCu, 0xDDu},
                {0x00u, 0xBBu, 0xCCu, 0xDDu},
                {0x00u, 0x56u, 0x34u, 0x12u},
                {0x78u, 0x56u, 0x34u, 0x12u},
                {0x78u, 0x56u, 0x34u, 0x12u}
            };
            int k;
            uint32_t i;

            for (k = 1; k <= 7; k++) {
                int injected = -10 - k;

                sim_init_regs(&sim, &cfg, 0x80u, 0x80u, winit, k, injected);
                sim_make_regio(&sim, &regio);
                rc = pmic_rtc_set_time_secs(&cfg, &regio, 0x12345678u);
                CHECK_EQ(rc, injected);
                CHECK_EQ(sim.calls, k);
                CHECK_EQ(sim.n_log, (uint32_t)k);
                CHECK_EQ(sim.log[k - 1].rc, injected);
                CHECK_EQ(sim.alarm_blk[0x46], exp_alarm[k]);
                CHECK_EQ(sim.rtc_blk[0x46], exp_ctrl[k]);
                for (i = 0u; i < 4u; i++) {
                    if (sim.rtc_blk[0x40u + i] != exp_write[k][i]) {
                        fprintf(stderr,
                                "FAIL: step %d write[%u]=%02x want %02x\n",
                                k, (unsigned)i,
                                (unsigned)sim.rtc_blk[0x40u + i],
                                (unsigned)exp_write[k][i]);
                        g_fail++;
                    }
                }
                /* Successful prefix entries equal the baseline log entries. */
                for (i = 0u; i + 1u < (uint32_t)k; i++) {
                    const sim_call_t *a = &sim.log[i];
                    const sim_call_t *b = &base.log[i];

                    if (a->kind != b->kind || a->addr != b->addr ||
                        a->len != b->len || a->rc != 0 ||
                        a->mask != b->mask || a->bits != b->bits ||
                        a->old != b->old ||
                        memcmp(a->data, b->data, 4u) != 0) {
                        fprintf(stderr,
                                "FAIL: step %d prefix log[%u] differs from "
                                "baseline\n", k, (unsigned)i);
                        g_fail++;
                    }
                }
            }
        }
    }

    /* Error injection on the alarm-disabled 6-call path: no phantom step 7. */
    {
        int k;

        for (k = 1; k <= 6; k++) {
            sim_init_regs(&sim, &cfg, 0x00u, 0x00u, winit, k, -40 - k);
            sim_make_regio(&sim, &regio);
            rc = pmic_rtc_set_time_secs(&cfg, &regio, 0x11223344u);
            CHECK_EQ(rc, -40 - k);
            CHECK_EQ(sim.calls, k);
            CHECK_EQ(sim.n_log, (uint32_t)k);
        }
    }
}

static void test_compute_offset(void)
{
    CHECK_EQ(pmic_rtc_compute_offset(0xFFFFFFF0u, 0x00000010u), 0x20u);
    CHECK_EQ(pmic_rtc_compute_offset(100u, 50u), 0xFFFFFFCEu);
    CHECK_EQ(pmic_rtc_compute_offset(0u, 0u), 0u);
    CHECK_EQ(pmic_rtc_compute_offset(0xFFFFFFFFu, 0u), 1u);
    CHECK_EQ((uint32_t)(100u + pmic_rtc_compute_offset(100u, 50u)), 50u);
    CHECK_EQ((uint32_t)(0xFFFFFFF0u +
                        pmic_rtc_compute_offset(0xFFFFFFF0u, 0x10u)),
             0x10u);
}

static void make_tm(pmic_rtc_tm_t *tm, uint16_t y, uint8_t mon, uint8_t mday,
                    uint8_t h, uint8_t mi, uint8_t s, uint8_t wday)
{
    tm->year = y;
    tm->mon = mon;
    tm->mday = mday;
    tm->hour = h;
    tm->min = mi;
    tm->sec = s;
    tm->wday = wday;
}

static void test_calendar(void)
{
    pmic_rtc_tm_t tm;
    pmic_rtc_tm_t out;
    uint32_t secs;
    uint32_t a;
    uint32_t b;
    int rc;
    uint32_t i;

    /* Fixed boundaries (verified against Python datetime oracle). */
    {
        struct {
            uint16_t y;
            uint8_t mo;
            uint8_t d;
            uint8_t h;
            uint8_t mi;
            uint8_t s;
            uint32_t want;
            uint8_t wday;
        } good[] = {
            {1970u, 1u, 1u, 0u, 0u, 0u, 0u, 4u},
            {2000u, 1u, 1u, 0u, 0u, 0u, 946684800u, 6u},
            {2000u, 2u, 29u, 0u, 0u, 0u, 951782400u, 2u},
            {2024u, 2u, 29u, 0u, 0u, 0u, 1709164800u, 4u},
            {2100u, 2u, 28u, 0u, 0u, 0u, 4107456000u, 0u},
            {2100u, 3u, 1u, 0u, 0u, 0u, 4107542400u, 1u},
            {2100u, 12u, 31u, 23u, 59u, 59u, 4133980799u, 5u},
            {2106u, 2u, 7u, 6u, 28u, 15u, 0xFFFFFFFFu, 0u}
        };

        for (i = 0u; i < sizeof(good) / sizeof(good[0]); i++) {
            /* Input wday is deliberately garbage: tm_to_unix must ignore it. */
            make_tm(&tm, good[i].y, good[i].mo, good[i].d, good[i].h,
                    good[i].mi, good[i].s, 0xAAu);
            secs = SENTINEL_U32;
            rc = pmic_rtc_tm_to_unix(&tm, &secs);
            CHECK_EQ(rc, PMIC_RTC_OK);
            CHECK_EQ(secs, good[i].want);
            memset(&out, 0x5A, sizeof(out));
            rc = pmic_rtc_unix_to_tm(good[i].want, &out);
            CHECK_EQ(rc, PMIC_RTC_OK);
            CHECK_EQ(out.year, good[i].y);
            CHECK_EQ(out.mon, good[i].mo);
            CHECK_EQ(out.mday, good[i].d);
            CHECK_EQ(out.hour, good[i].h);
            CHECK_EQ(out.min, good[i].mi);
            CHECK_EQ(out.sec, good[i].s);
            CHECK_EQ(out.wday, good[i].wday);
        }
    }

    /* 2100 is not a leap year: Feb 28 -> Mar 1 is exactly 86400 seconds. */
    make_tm(&tm, 2100u, 2u, 28u, 0u, 0u, 0u, 0u);
    CHECK_EQ(pmic_rtc_tm_to_unix(&tm, &a), PMIC_RTC_OK);
    make_tm(&tm, 2100u, 3u, 1u, 0u, 0u, 0u, 0u);
    CHECK_EQ(pmic_rtc_tm_to_unix(&tm, &b), PMIC_RTC_OK);
    CHECK_EQ(b - a, 86400u);
    /* 2000 is a leap year: Feb 28 -> Mar 1 is 2 days. */
    make_tm(&tm, 2000u, 2u, 28u, 0u, 0u, 0u, 0u);
    CHECK_EQ(pmic_rtc_tm_to_unix(&tm, &a), PMIC_RTC_OK);
    make_tm(&tm, 2000u, 3u, 1u, 0u, 0u, 0u, 0u);
    CHECK_EQ(pmic_rtc_tm_to_unix(&tm, &b), PMIC_RTC_OK);
    CHECK_EQ(b - a, 2u * 86400u);

    /* Output sanity for midnight boundaries. */
    {
        uint32_t s2;
        pmic_rtc_tm_t t2;

        CHECK_EQ(pmic_rtc_unix_to_tm(86399u, &t2), PMIC_RTC_OK);
        CHECK_EQ(t2.year, 1970u);
        CHECK_EQ(t2.mon, 1u);
        CHECK_EQ(t2.mday, 1u);
        CHECK_EQ(t2.hour, 23u);
        CHECK_EQ(t2.min, 59u);
        CHECK_EQ(t2.sec, 59u);
        CHECK_EQ(t2.wday, 4u);
        CHECK_EQ(pmic_rtc_tm_to_unix(&t2, &s2), PMIC_RTC_OK);
        CHECK_EQ(s2, 86399u);

        CHECK_EQ(pmic_rtc_unix_to_tm(86400u, &t2), PMIC_RTC_OK);
        CHECK_EQ(t2.mday, 2u);
        CHECK_EQ(t2.wday, 5u);
    }

    /* Extra round trips. */
    {
        const uint32_t vals[] = {123456789u, 0x7FFFFFFFu, 0xFFFFFFFEu,
                                 4127583599u};

        for (i = 0u; i < sizeof(vals) / sizeof(vals[0]); i++) {
            CHECK_EQ(pmic_rtc_unix_to_tm(vals[i], &out), PMIC_RTC_OK);
            CHECK_EQ(pmic_rtc_tm_to_unix(&out, &b), PMIC_RTC_OK);
            CHECK_EQ(b, vals[i]);
        }
    }

    /* Invalid dates: ERR_DATE and output untouched. */
    {
        struct {
            uint16_t y;
            uint8_t mo;
            uint8_t d;
            uint8_t h;
            uint8_t mi;
            uint8_t s;
        } bad[] = {
            {1969u, 12u, 31u, 23u, 59u, 59u},
            {2106u, 2u, 8u, 0u, 0u, 0u},
            {2107u, 1u, 1u, 0u, 0u, 0u},
            {65535u, 12u, 31u, 23u, 59u, 59u},
            {2024u, 0u, 1u, 0u, 0u, 0u},
            {2024u, 13u, 1u, 0u, 0u, 0u},
            {2024u, 1u, 0u, 0u, 0u, 0u},
            {2024u, 1u, 32u, 0u, 0u, 0u},
            {2023u, 2u, 29u, 0u, 0u, 0u},
            {2025u, 2u, 29u, 0u, 0u, 0u},
            {2100u, 2u, 29u, 0u, 0u, 0u},
            {2024u, 2u, 30u, 0u, 0u, 0u},
            {2023u, 4u, 31u, 0u, 0u, 0u},
            {2023u, 6u, 31u, 0u, 0u, 0u},
            {2023u, 9u, 31u, 0u, 0u, 0u},
            {2023u, 11u, 31u, 0u, 0u, 0u},
            {2024u, 1u, 1u, 24u, 0u, 0u},
            {2024u, 1u, 1u, 0u, 60u, 0u},
            {2024u, 1u, 1u, 0u, 0u, 60u}
        };

        for (i = 0u; i < sizeof(bad) / sizeof(bad[0]); i++) {
            make_tm(&tm, bad[i].y, bad[i].mo, bad[i].d, bad[i].h,
                    bad[i].mi, bad[i].s, 0u);
            secs = SENTINEL_U32;
            rc = pmic_rtc_tm_to_unix(&tm, &secs);
            CHECK_EQ(rc, PMIC_RTC_ERR_DATE);
            CHECK_EQ(secs, SENTINEL_U32);
        }
    }
}

static void run_c_self_tests(void)
{
    test_default_and_null();
    test_read_raw_sequence();
    test_read_time_offset_and_tm();
    test_set_time_sequence();
    test_compute_offset();
    test_calendar();
}

/* ------------------------------------------------------------------ */
/* --harness line protocol for tests/test_pmic_rtc.py                 */
/* ------------------------------------------------------------------ */

static void format_call(char *out, size_t cap, const sim_call_t *c)
{
    static const char hex[] = "0123456789abcdef";

    if (c->kind == 'R' || c->kind == 'W') {
        if (c->rc == 0) {
            char data[9];
            uint32_t i;

            for (i = 0u; i < c->len && i < 4u; i++) {
                data[2u * i] = hex[(c->data[i] >> 4) & 0x0Fu];
                data[2u * i + 1u] = hex[c->data[i] & 0x0Fu];
            }
            data[2u * c->len] = '\0';
            snprintf(out, cap, "%c:0x%x:%u:%s", c->kind,
                     (unsigned)c->addr, (unsigned)c->len, data);
        } else {
            snprintf(out, cap, "%c:0x%x:%u:err=%d", c->kind,
                     (unsigned)c->addr, (unsigned)c->len, c->rc);
        }
        return;
    }
    if (c->rc == 0) {
        snprintf(out, cap, "M:0x%x:mask=%02x:bits=%02x:old=%02x",
                 (unsigned)c->addr, (unsigned)c->mask, (unsigned)c->bits,
                 (unsigned)c->old);
    } else {
        snprintf(out, cap, "M:0x%x:mask=%02x:bits=%02x:err=%d",
                 (unsigned)c->addr, (unsigned)c->mask, (unsigned)c->bits,
                 c->rc);
    }
}

static int parse_hex_bytes(const char *s, uint8_t *out, size_t n)
{
    size_t i;

    if (strlen(s) != 2u * n) {
        return 0;
    }
    for (i = 0u; i < n; i++) {
        unsigned int hi;
        unsigned int lo;
        char a = s[2u * i];
        char b = s[2u * i + 1u];

        if (a >= '0' && a <= '9') {
            hi = (unsigned int)(a - '0');
        } else if (a >= 'a' && a <= 'f') {
            hi = (unsigned int)(a - 'a') + 10u;
        } else if (a >= 'A' && a <= 'F') {
            hi = (unsigned int)(a - 'A') + 10u;
        } else {
            return 0;
        }
        if (b >= '0' && b <= '9') {
            lo = (unsigned int)(b - '0');
        } else if (b >= 'a' && b <= 'f') {
            lo = (unsigned int)(b - 'a') + 10u;
        } else if (b >= 'A' && b <= 'F') {
            lo = (unsigned int)(b - 'A') + 10u;
        } else {
            return 0;
        }
        out[i] = (uint8_t)((hi << 4) | lo);
    }
    return 1;
}

static void print_logs(const sim_t *s)
{
    uint32_t i;
    char token[96];

    for (i = 0u; i < s->n_log; i++) {
        format_call(token, sizeof(token), &s->log[i]);
        printf(" %s", token);
    }
}

static int run_harness(void)
{
    char line[512];
    pmic_rtc_cfg_t cfg;

    pmic_rtc_cfg_pm8150_default(&cfg);

    while (fgets(line, sizeof(line), stdin) != NULL) {
        unsigned int u1, u2, u3, u4, u5, u6;
        unsigned int u7;
        int i1, i2;

        if (strncmp(line, "DEF", 3u) == 0 &&
            (line[3] == '\n' || line[3] == '\0' || line[3] == ' ')) {
            printf("DEF %u %u %u %u\n", (unsigned)cfg.ctrl_addr,
                   (unsigned)cfg.write_addr, (unsigned)cfg.read_addr,
                   (unsigned)cfg.alarm_ctrl_addr);
            continue;
        }
        if (sscanf(line, "T2U %u %u %u %u %u %u", &u1, &u2, &u3, &u4, &u5,
                   &u6) == 6) {
            pmic_rtc_tm_t tm;
            uint32_t out = SENTINEL_U32;
            int rc;

            if (u1 > 65535u) {
                printf("T2U %d %u\n", PMIC_RTC_ERR_DATE, (unsigned)out);
                continue;
            }
            make_tm(&tm, (uint16_t)u1, (uint8_t)u2, (uint8_t)u3,
                    (uint8_t)u4, (uint8_t)u5, (uint8_t)u6, 0u);
            rc = pmic_rtc_tm_to_unix(&tm, &out);
            printf("T2U %d %u\n", rc, (unsigned)out);
            continue;
        }
        if (sscanf(line, "U2T %u", &u1) == 1) {
            pmic_rtc_tm_t tm;
            int rc;

            memset(&tm, 0, sizeof(tm));
            rc = pmic_rtc_unix_to_tm((uint32_t)u1, &tm);
            printf("U2T %d %u %u %u %u %u %u %u\n", rc,
                   (unsigned)tm.year, (unsigned)tm.mon, (unsigned)tm.mday,
                   (unsigned)tm.hour, (unsigned)tm.min, (unsigned)tm.sec,
                   (unsigned)tm.wday);
            continue;
        }
        if (sscanf(line, "OFF %u %u", &u1, &u2) == 2) {
            printf("OFF %u\n",
                   (unsigned)pmic_rtc_compute_offset((uint32_t)u1,
                                                     (uint32_t)u2));
            continue;
        }
        {
            char cmd[8];
            char tok1[20];
            char tok2[12];
            char tok3[20];
            unsigned int off = 0u;
            int is_rts = 0;

            if (sscanf(line, "%7s", cmd) == 1 &&
                (strcmp(cmd, "READ") == 0 || strcmp(cmd, "RTS") == 0)) {
                int parsed;

                if (strcmp(cmd, "READ") == 0) {
                    parsed = sscanf(line, "%7s %19s %11s %19s %d %d", cmd,
                                    tok1, tok2, tok3, &i1, &i2);
                    if (parsed != 6) {
                        fprintf(stderr, "harness: bad READ: %s", line);
                        return 1;
                    }
                } else {
                    is_rts = 1;
                    parsed = sscanf(line, "%7s %19s %11s %19s %u %d %d", cmd,
                                    tok1, tok2, tok3, &off, &i1, &i2);
                    if (parsed != 7) {
                        fprintf(stderr, "harness: bad RTS: %s", line);
                        return 1;
                    }
                }
                {
                    uint8_t b1[4];
                    uint8_t b2[4];
                    uint8_t lsb_bytes[1];
                    sim_t sim;
                    pmic_rtc_regio_t regio;
                    uint32_t out = SENTINEL_U32;
                    int rc;

                    if (!parse_hex_bytes(tok1, b1, 4u) ||
                        !parse_hex_bytes(tok2, lsb_bytes, 1u) ||
                        !parse_hex_bytes(tok3, b2, 4u)) {
                        printf("BADHEX\n");
                        continue;
                    }
                    sim_init(&sim, &cfg);
                    sim_make_regio(&sim, &regio);
                    sim_script_read(&sim, b1, lsb_bytes[0], b2);
                    sim.err_call = i1;
                    sim.err_code = i2;
                    if (!is_rts) {
                        rc = pmic_rtc_read_raw(&cfg, &regio, &out);
                        printf("READ %d %u", rc, (unsigned)out);
                    } else {
                        rc = pmic_rtc_read_time_secs(&cfg, &regio,
                                                     (uint32_t)off, &out);
                        printf("RTS %d %u", rc, (unsigned)out);
                    }
                    print_logs(&sim);
                    printf("\n");
                }
                continue;
            }
        }
        if (sscanf(line, "SET %u %u %u %u %u %u %u %d %d", &u1, &u2, &u3,
                   &u4, &u5, &u6, &u7, &i1, &i2) == 9) {
            uint8_t winit[4];
            sim_t sim;
            pmic_rtc_regio_t regio;
            int rc;

            winit[0] = (uint8_t)u3;
            winit[1] = (uint8_t)u4;
            winit[2] = (uint8_t)u5;
            winit[3] = (uint8_t)u6;
            sim_init_regs(&sim, &cfg, (uint8_t)u1, (uint8_t)u2, winit, i1,
                          i2);
            sim_make_regio(&sim, &regio);
            rc = pmic_rtc_set_time_secs(&cfg, &regio, (uint32_t)u7);
            printf("SET %d %u %u %u %u %u %u", rc,
                   (unsigned)sim.alarm_blk[0x46], (unsigned)sim.rtc_blk[0x46],
                   (unsigned)sim.rtc_blk[0x40], (unsigned)sim.rtc_blk[0x41],
                   (unsigned)sim.rtc_blk[0x42], (unsigned)sim.rtc_blk[0x43]);
            print_logs(&sim);
            printf("\n");
            continue;
        }
        fprintf(stderr, "harness: unrecognized line: %s", line);
        return 1;
    }
    return 0;
}

int main(int argc, char **argv)
{
    if (argc > 1 && strcmp(argv[1], "--harness") == 0) {
        return run_harness();
    }
    run_c_self_tests();
    if (g_fail == 0) {
        printf("PMIC-RTC-TEST-OK\n");
        return 0;
    }
    fprintf(stderr, "FAIL: %d check(s) failed\n", g_fail);
    return 1;
}
