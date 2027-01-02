/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for drivers/protocol/pmic-keys (T-M2-22 PC key debounce core).
 *
 * Two modes:
 *   1. no arguments: self-test covering init validation, PON priming/window/
 *      synthetic-press/saturation/time-regression branches, GPIO VOLUP
 *      priming/candidate confirm/cancel/boundary/active-low paths, queue FIFO
 *      and sticky overflow, GEN2/GEN1 hardware debounce formula samples and
 *      reboot-reason bitfield encode/decode.
 *   2. --harness: stdin line protocol driven by tests/test_pmic_keys.py for
 *      board.toml cross-checks, 256x2 hardware-formula comparison, reboot
 *      reason exhaustive round trips and the >=5000-step randomized model
 *      comparison.
 *
 * Every check prints the defect it catches on failure.
 */
#include <stdio.h>
#include <string.h>

#include "pmic_keys.h"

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

static void check_pop_ok(pmic_keys_ctx_t *ctx, uint32_t key, uint32_t pressed,
                         uint64_t now_us, int line)
{
    struct pmic_keys_event ev;
    int rc;

    ev.key = 0xFFu;
    ev.pressed = 0xFFu;
    ev.now_us = 0u;
    rc = pmic_keys_pop_event(ctx, &ev);
    if (rc != PMIC_KEYS_OK || ev.key != key || ev.pressed != pressed ||
        ev.now_us != now_us) {
        fprintf(stderr,
                "FAIL: line %d expected event key=%u pressed=%u now=%llu, "
                "got rc=%d key=%u pressed=%u now=%llu\n",
                line, key, pressed, (unsigned long long)now_us, rc,
                (unsigned)ev.key, (unsigned)ev.pressed,
                (unsigned long long)ev.now_us);
        g_fail++;
    }
}

static void check_pop_empty(pmic_keys_ctx_t *ctx, int line)
{
    struct pmic_keys_event ev;
    int rc;

    ev.key = 0xABu;
    ev.pressed = 0xCDu;
    ev.now_us = 0x1234u;
    rc = pmic_keys_pop_event(ctx, &ev);
    if (rc != PMIC_KEYS_ERR_EMPTY || ev.key != 0xABu ||
        ev.pressed != 0xCDu || ev.now_us != 0x1234u) {
        fprintf(stderr,
                "FAIL: line %d expected empty queue, got rc=%d key=%u "
                "pressed=%u now=%llu\n",
                line, rc, (unsigned)ev.key, (unsigned)ev.pressed,
                (unsigned long long)ev.now_us);
        g_fail++;
    }
}

#define POP_OK(ctx, key, pressed, now) \
    check_pop_ok((ctx), (key), (pressed), (now), __LINE__)
#define POP_EMPTY(ctx) check_pop_empty((ctx), __LINE__)

static struct pmic_keys_config make_cfg(uint32_t power_sw_us,
                                        uint32_t voldown_sw_us,
                                        uint32_t volup_debounce_us,
                                        bool volup_active_low,
                                        uint32_t enabled_mask)
{
    struct pmic_keys_config cfg;

    memset(&cfg, 0, sizeof(cfg));
    cfg.keys[PMIC_KEYS_KEY_POWER].sw_debounce_us = power_sw_us;
    cfg.keys[PMIC_KEYS_KEY_POWER].enabled = (enabled_mask & 0x1u) != 0u;
    cfg.keys[PMIC_KEYS_KEY_VOLDOWN].sw_debounce_us = voldown_sw_us;
    cfg.keys[PMIC_KEYS_KEY_VOLDOWN].enabled = (enabled_mask & 0x2u) != 0u;
    cfg.keys[PMIC_KEYS_KEY_VOLUP].debounce_us = volup_debounce_us;
    cfg.keys[PMIC_KEYS_KEY_VOLUP].active_low = volup_active_low;
    cfg.keys[PMIC_KEYS_KEY_VOLUP].enabled = (enabled_mask & 0x4u) != 0u;
    return cfg;
}

/* ------------------------------------------------------------------ */
/* Self-test sections.                                                */
/* ------------------------------------------------------------------ */

static void test_init_and_errors(void)
{
    pmic_keys_ctx_t ctx;
    struct pmic_keys_config cfg;
    struct pmic_keys_config bad;
    struct pmic_keys_event ev;

    cfg = make_cfg(PMIC_KEYS_PON_DEFAULT_DEBOUNCE_US,
                   PMIC_KEYS_PON_DEFAULT_DEBOUNCE_US, 15000u, true, 0x7u);
    CHECK_EQ(pmic_keys_init((pmic_keys_ctx_t *)0, &cfg),
             PMIC_KEYS_ERR_ARG);
    CHECK_EQ(pmic_keys_init(&ctx, (const pmic_keys_config_t *)0),
             PMIC_KEYS_ERR_ARG);

    /* Invalid config leaves ctx untouched. */
    memset(&ctx, 0, sizeof(ctx));
    ctx.overflow = true;
    ctx.queue_count = 7u;
    ctx.queue_head = 3u;
    bad = make_cfg(2000001u, 0u, 15000u, true, 0x1u);
    CHECK_EQ(pmic_keys_init(&ctx, &bad), PMIC_KEYS_ERR_ARG);
    CHECK(ctx.overflow);
    CHECK_EQ(ctx.queue_count, 7u);
    CHECK_EQ(ctx.queue_head, 3u);

    bad = make_cfg(0u, 2000001u, 15000u, true, 0x2u);
    CHECK_EQ(pmic_keys_init(&ctx, &bad), PMIC_KEYS_ERR_ARG);
    bad = make_cfg(0u, 0u, 0u, true, 0x4u);
    CHECK_EQ(pmic_keys_init(&ctx, &bad), PMIC_KEYS_ERR_ARG);
    bad = make_cfg(0u, 0u, 2000001u, true, 0x4u);
    CHECK_EQ(pmic_keys_init(&ctx, &bad), PMIC_KEYS_ERR_ARG);
    /* Boundary values are accepted: PON 0/max, VOLUP max. */
    bad = make_cfg(0u, PMIC_KEYS_DEBOUNCE_MAX_US,
                   PMIC_KEYS_DEBOUNCE_MAX_US, true, 0x7u);
    CHECK_EQ(pmic_keys_init(&ctx, &bad), PMIC_KEYS_OK);

    /* All-disabled subset: inputs are ignored with OK, queue empty. */
    cfg = make_cfg(0u, 0u, 15000u, true, 0u);
    CHECK_EQ(pmic_keys_init(&ctx, &cfg), PMIC_KEYS_OK);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 1u, 100u),
             PMIC_KEYS_OK);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLDOWN, 2u, 100u),
             PMIC_KEYS_OK);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLUP, 0u, 100u),
             PMIC_KEYS_OK);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_NUM_KEYS, 0u, 100u),
             PMIC_KEYS_ERR_KEY);
    CHECK_EQ(pmic_keys_input((pmic_keys_ctx_t *)0, PMIC_KEYS_KEY_POWER, 1u,
                             1u),
             PMIC_KEYS_ERR_ARG);
    POP_EMPTY(&ctx);

    ev.key = 0u;
    ev.pressed = 0u;
    ev.now_us = 0u;
    CHECK_EQ(pmic_keys_pop_event(&ctx, (struct pmic_keys_event *)0),
             PMIC_KEYS_ERR_ARG);
    CHECK_EQ(pmic_keys_pop_event((pmic_keys_ctx_t *)0, &ev),
             PMIC_KEYS_ERR_ARG);
}

static void test_pon_priming_and_status_bits(void)
{
    pmic_keys_ctx_t ctx;
    struct pmic_keys_config cfg;

    cfg = make_cfg(100000u, 15625u, 15000u, true, 0x3u);
    CHECK_EQ(pmic_keys_init(&ctx, &cfg), PMIC_KEYS_OK);

    /* Unprimed pressed samples are ignored, no events, no priming. */
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 1u, 100u),
             PMIC_KEYS_OK);
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 1u, 200u),
             PMIC_KEYS_OK);
    POP_EMPTY(&ctx);
    /* First release primes silently. */
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 0u, 300u),
             PMIC_KEYS_OK);
    POP_EMPTY(&ctx);

    /* Primed press emits press at now_us. */
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 1u, 400u),
             PMIC_KEYS_OK);
    POP_OK(&ctx, PMIC_KEYS_KEY_POWER, 1u, 400u);
    POP_EMPTY(&ctx);
    /* Release opens the debounce window and emits release. */
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 0u, 500u),
             PMIC_KEYS_OK);
    POP_OK(&ctx, PMIC_KEYS_KEY_POWER, 0u, 500u);
    POP_EMPTY(&ctx);

    /* VOLDOWN extracts RESIN_N_SET (bit 1): raw=1 is NOT a press. */
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLDOWN, 2u, 100u),
             PMIC_KEYS_OK); /* unprimed pressed -> ignored */
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLDOWN, 0u, 200u),
             PMIC_KEYS_OK); /* release -> primes */
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLDOWN, 2u, 300u),
             PMIC_KEYS_OK);
    POP_OK(&ctx, PMIC_KEYS_KEY_VOLDOWN, 1u, 300u);
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLDOWN, 1u, 400u),
             PMIC_KEYS_OK);
    POP_OK(&ctx, PMIC_KEYS_KEY_VOLDOWN, 0u, 400u);
    POP_EMPTY(&ctx);
}

static void test_pon_window_no_refresh(void)
{
    pmic_keys_ctx_t ctx;
    struct pmic_keys_config cfg;

    cfg = make_cfg(1000u, 0u, 15000u, true, 0x1u);
    CHECK_EQ(pmic_keys_init(&ctx, &cfg), PMIC_KEYS_OK);

    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 0u, 0u),
             PMIC_KEYS_OK); /* primes, no event */
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 1u, 10u),
             PMIC_KEYS_OK);
    POP_OK(&ctx, PMIC_KEYS_KEY_POWER, 1u, 10u);
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 0u, 100u),
             PMIC_KEYS_OK); /* end = 1100 */
    POP_OK(&ctx, PMIC_KEYS_KEY_POWER, 0u, 100u);
    POP_EMPTY(&ctx);

    /* Jitter inside [100, 1100) is ignored and must NOT extend end. */
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 1u, 500u),
             PMIC_KEYS_OK);
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 0u, 900u),
             PMIC_KEYS_OK);
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 1u, 1099u),
             PMIC_KEYS_OK);
    POP_EMPTY(&ctx);

    /* Exactly at end (1100) the window is over. */
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 1u, 1100u),
             PMIC_KEYS_OK);
    POP_OK(&ctx, PMIC_KEYS_KEY_POWER, 1u, 1100u);
    POP_EMPTY(&ctx);
    /* A release immediately after an accepted press must still work (the
     * press must not refresh the window). */
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 0u, 1150u),
             PMIC_KEYS_OK); /* end = 2150 */
    POP_OK(&ctx, PMIC_KEYS_KEY_POWER, 0u, 1150u);
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 1u, 2150u),
             PMIC_KEYS_OK);
    POP_OK(&ctx, PMIC_KEYS_KEY_POWER, 1u, 2150u);
    POP_EMPTY(&ctx);
}

static void test_pon_synthetic_press_and_window_off(void)
{
    pmic_keys_ctx_t ctx;
    struct pmic_keys_config cfg;

    /* sw_debounce_us == 0 disables the window entirely. */
    cfg = make_cfg(0u, 0u, 15000u, true, 0x1u);
    CHECK_EQ(pmic_keys_init(&ctx, &cfg), PMIC_KEYS_OK);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 0u, 0u),
             PMIC_KEYS_OK); /* primes, last_status = 0 */
    POP_EMPTY(&ctx);
    /* Release with last_status == 0 synthesizes press then release. */
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 0u, 1u),
             PMIC_KEYS_OK);
    POP_OK(&ctx, PMIC_KEYS_KEY_POWER, 1u, 1u);
    POP_OK(&ctx, PMIC_KEYS_KEY_POWER, 0u, 1u);
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 1u, 2u),
             PMIC_KEYS_OK);
    POP_OK(&ctx, PMIC_KEYS_KEY_POWER, 1u, 2u);
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 0u, 3u),
             PMIC_KEYS_OK); /* last_status was 1: no synthetic press */
    POP_OK(&ctx, PMIC_KEYS_KEY_POWER, 0u, 3u);
    POP_EMPTY(&ctx);

    /* Window refresh happens before the synthetic pair and now_us is shared. */
    cfg = make_cfg(1000u, 0u, 15000u, true, 0x1u);
    CHECK_EQ(pmic_keys_init(&ctx, &cfg), PMIC_KEYS_OK);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 0u, 0u),
             PMIC_KEYS_OK);
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 0u, 100u),
             PMIC_KEYS_OK); /* end = 1100, synthetic pair at 100 */
    POP_OK(&ctx, PMIC_KEYS_KEY_POWER, 1u, 100u);
    POP_OK(&ctx, PMIC_KEYS_KEY_POWER, 0u, 100u);
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 0u, 200u),
             PMIC_KEYS_OK); /* inside window: ignored */
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 0u, 1100u),
             PMIC_KEYS_OK);
    POP_OK(&ctx, PMIC_KEYS_KEY_POWER, 1u, 1100u);
    POP_OK(&ctx, PMIC_KEYS_KEY_POWER, 0u, 1100u);
    POP_EMPTY(&ctx);
}

static void test_pon_time_regression_and_saturation(void)
{
    pmic_keys_ctx_t ctx;
    struct pmic_keys_config cfg;

    cfg = make_cfg(100u, 0u, 15000u, true, 0x1u);
    CHECK_EQ(pmic_keys_init(&ctx, &cfg), PMIC_KEYS_OK);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 0u, 1000u),
             PMIC_KEYS_OK);
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 1u, 2000u),
             PMIC_KEYS_OK);
    POP_OK(&ctx, PMIC_KEYS_KEY_POWER, 1u, 2000u);
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 0u, 3000u),
             PMIC_KEYS_OK); /* end = 3100 */
    POP_OK(&ctx, PMIC_KEYS_KEY_POWER, 0u, 3000u);
    POP_EMPTY(&ctx);
    /* Time regression is rejected and does not perturb state. */
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 1u, 2999u),
             PMIC_KEYS_ERR_TIME);
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 1u, 3100u),
             PMIC_KEYS_OK);
    POP_OK(&ctx, PMIC_KEYS_KEY_POWER, 1u, 3100u);
    POP_EMPTY(&ctx);

    /* Saturation near UINT64_MAX must not wrap the window end. */
    CHECK_EQ(pmic_keys_init(&ctx, &cfg), PMIC_KEYS_OK);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 0u, 0u),
             PMIC_KEYS_OK);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 1u, 1u),
             PMIC_KEYS_OK);
    POP_OK(&ctx, PMIC_KEYS_KEY_POWER, 1u, 1u);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 0u,
                             UINT64_MAX - 50u),
             PMIC_KEYS_OK); /* end saturates to UINT64_MAX */
    POP_OK(&ctx, PMIC_KEYS_KEY_POWER, 0u, UINT64_MAX - 50u);
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 1u, UINT64_MAX - 1u),
             PMIC_KEYS_OK); /* still < end -> ignored */
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 1u, UINT64_MAX),
             PMIC_KEYS_OK);
    POP_OK(&ctx, PMIC_KEYS_KEY_POWER, 1u, UINT64_MAX);
    POP_EMPTY(&ctx);
}

static void test_volup_state_machine(void)
{
    pmic_keys_ctx_t ctx;
    struct pmic_keys_config cfg;

    cfg = make_cfg(15625u, 15625u, 15000u, true, 0x4u);
    CHECK_EQ(pmic_keys_init(&ctx, &cfg), PMIC_KEYS_OK);

    /* Unprimed pressed (raw 0, active low) is ignored and stays unprimed. */
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLUP, 0u, 100u),
             PMIC_KEYS_OK);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLUP, 0u, 200u),
             PMIC_KEYS_OK);
    POP_EMPTY(&ctx);
    /* First release (raw 1) primes silently. */
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLUP, 1u, 300u),
             PMIC_KEYS_OK);
    POP_EMPTY(&ctx);

    /* 14999 us no event, exactly 15000 us emits press. */
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLUP, 0u, 1000u),
             PMIC_KEYS_OK);
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLUP, 0u, 15999u),
             PMIC_KEYS_OK);
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLUP, 0u, 16000u),
             PMIC_KEYS_OK);
    POP_OK(&ctx, PMIC_KEYS_KEY_VOLUP, 1u, 16000u);
    POP_EMPTY(&ctx);
    /* Holding stable emits nothing. */
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLUP, 0u, 30000u),
             PMIC_KEYS_OK);
    POP_EMPTY(&ctx);

    /* Release: 14999 no event, exactly 15000 emits release. */
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLUP, 1u, 40000u),
             PMIC_KEYS_OK);
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLUP, 1u, 54999u),
             PMIC_KEYS_OK);
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLUP, 1u, 55000u),
             PMIC_KEYS_OK);
    POP_OK(&ctx, PMIC_KEYS_KEY_VOLUP, 0u, 55000u);
    POP_EMPTY(&ctx);
    /* Stable hold after a commit must not generate a duplicate event. */
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLUP, 1u, 70000u),
             PMIC_KEYS_OK);
    POP_EMPTY(&ctx);

    /* Candidate cancellation restarts the full debounce interval. */
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLUP, 0u, 80000u),
             PMIC_KEYS_OK); /* candidate press since 80000 */
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLUP, 1u, 85000u),
             PMIC_KEYS_OK); /* back to stable -> cancel */
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLUP, 0u, 90000u),
             PMIC_KEYS_OK); /* new candidate since 90000 */
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLUP, 0u, 100000u),
             PMIC_KEYS_OK); /* elapsed 10000 */
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLUP, 0u, 104999u),
             PMIC_KEYS_OK); /* elapsed 14999 */
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLUP, 0u, 105000u),
             PMIC_KEYS_OK); /* elapsed 15000 */
    POP_OK(&ctx, PMIC_KEYS_KEY_VOLUP, 1u, 105000u);
    POP_EMPTY(&ctx);

    /* Time regression during a candidate must not commit or move its start. */
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLUP, 1u, 110000u),
             PMIC_KEYS_OK); /* release candidate since 110000 */
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLUP, 1u, 109999u),
             PMIC_KEYS_ERR_TIME);
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLUP, 1u, 124999u),
             PMIC_KEYS_OK);
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLUP, 1u, 125000u),
             PMIC_KEYS_OK);
    POP_OK(&ctx, PMIC_KEYS_KEY_VOLUP, 0u, 125000u);
    POP_EMPTY(&ctx);

    /* active_low == false: raw high means pressed. */
    cfg = make_cfg(0u, 0u, 15000u, false, 0x4u);
    CHECK_EQ(pmic_keys_init(&ctx, &cfg), PMIC_KEYS_OK);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLUP, 0u, 0u),
             PMIC_KEYS_OK); /* primes (low = released) */
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLUP, 1u, 100u),
             PMIC_KEYS_OK);
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLUP, 1u, 15100u),
             PMIC_KEYS_OK);
    POP_OK(&ctx, PMIC_KEYS_KEY_VOLUP, 1u, 15100u);
    POP_EMPTY(&ctx);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLUP, 0u, 20000u),
             PMIC_KEYS_OK);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_VOLUP, 0u, 35000u),
             PMIC_KEYS_OK);
    POP_OK(&ctx, PMIC_KEYS_KEY_VOLUP, 0u, 35000u);
    POP_EMPTY(&ctx);
}

static void test_queue_fifo_and_sticky_overflow(void)
{
    pmic_keys_ctx_t ctx;
    struct pmic_keys_config cfg;
    uint32_t i;

    cfg = make_cfg(0u, 0u, 15000u, true, 0x1u);
    CHECK_EQ(pmic_keys_init(&ctx, &cfg), PMIC_KEYS_OK);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 0u, 0u),
             PMIC_KEYS_OK); /* primes, last_status = 0 */
    POP_EMPTY(&ctx);

    /* Eight release samples each synthesize press+release = 16 events. */
    for (i = 1u; i <= 8u; i++) {
        CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 0u, (uint64_t)i),
                 PMIC_KEYS_OK);
    }
    CHECK_EQ(ctx.queue_count, PMIC_KEYS_EVENT_QUEUE_CAP);
    CHECK(!ctx.overflow);

    /* 17th event pair cannot be queued: explicit error + sticky flag. */
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 0u, 100u),
             PMIC_KEYS_ERR_FULL);
    CHECK(ctx.overflow);
    CHECK_EQ(ctx.queue_count, PMIC_KEYS_EVENT_QUEUE_CAP);

    /* Pop one event, then a synthetic pair partially fits (15 -> 16). */
    POP_OK(&ctx, PMIC_KEYS_KEY_POWER, 1u, 1u);
    CHECK_EQ(ctx.queue_count, PMIC_KEYS_EVENT_QUEUE_CAP - 1u);
    CHECK_EQ(pmic_keys_input(&ctx, PMIC_KEYS_KEY_POWER, 0u, 101u),
             PMIC_KEYS_ERR_FULL);
    CHECK(ctx.overflow);
    CHECK_EQ(ctx.queue_count, PMIC_KEYS_EVENT_QUEUE_CAP);

    /* FIFO order: remainder of original 16 then the partial new press. */
    POP_OK(&ctx, PMIC_KEYS_KEY_POWER, 0u, 1u);
    for (i = 2u; i <= 8u; i++) {
        POP_OK(&ctx, PMIC_KEYS_KEY_POWER, 1u, (uint64_t)i);
        POP_OK(&ctx, PMIC_KEYS_KEY_POWER, 0u, (uint64_t)i);
    }
    POP_OK(&ctx, PMIC_KEYS_KEY_POWER, 1u, 101u);
    POP_EMPTY(&ctx);
    CHECK(ctx.overflow); /* sticky until init */

    /* Re-init clears queue and overflow flag. */
    CHECK_EQ(pmic_keys_init(&ctx, &cfg), PMIC_KEYS_OK);
    CHECK(!ctx.overflow);
    CHECK_EQ(ctx.queue_count, 0u);
    POP_EMPTY(&ctx);
}

static void test_hw_debounce(void)
{
    CHECK_EQ(pmic_keys_hw_debounce_us(0u, true), 61u);
    CHECK_EQ(pmic_keys_hw_debounce_us(1u, true), 122u);
    CHECK_EQ(pmic_keys_hw_debounce_us(15u, true), 2000000u);
    CHECK_EQ(pmic_keys_hw_debounce_us(16u, true), 61u);
    CHECK_EQ(pmic_keys_hw_debounce_us(0xFFFFFFFFu, true), 2000000u);
    CHECK_EQ(pmic_keys_hw_debounce_us(0u, false), 15625u);
    CHECK_EQ(pmic_keys_hw_debounce_us(7u, false), 2000000u);
    CHECK_EQ(pmic_keys_hw_debounce_us(8u, false), 15625u);
    CHECK_EQ(pmic_keys_hw_debounce_us(0xFFFFFFFFu, false), 2000000u);
}

static void test_reboot_reason(void)
{
    uint8_t out;
    uint8_t mask;
    uint8_t magic;
    static const uint8_t curs[4] = { 0x00u, 0xFFu, 0x5Au, 0xA5u };
    uint32_t shift;
    uint32_t width;
    uint32_t limit;
    uint32_t m;

    out = 0xAAu;
    mask = 0x55u;
    CHECK_EQ(pmic_keys_reboot_mode_encode(1u, 0u, 0xFFu, &out, &mask),
             PMIC_KEYS_OK);
    CHECK_EQ(out, 0x01u);
    CHECK_EQ(mask, 0xFEu);
    CHECK_EQ(pmic_keys_reboot_mode_encode(1u, 0x7Fu, 0x00u, &out, &mask),
             PMIC_KEYS_OK);
    CHECK_EQ(out, 0xFEu);
    CHECK_EQ(mask, 0xFEu);

    out = 0xAAu;
    mask = 0x55u;
    CHECK_EQ(pmic_keys_reboot_mode_encode(1u, 0x80u, 0xFFu, &out, &mask),
             PMIC_KEYS_ERR_ARG);
    CHECK_EQ(out, 0xAAu);
    CHECK_EQ(mask, 0x55u);
    CHECK_EQ(pmic_keys_reboot_mode_encode(0u, 0u, 0u, &out, &mask),
             PMIC_KEYS_ERR_ARG);
    CHECK_EQ(pmic_keys_reboot_mode_encode(8u, 0u, 0u, &out, &mask),
             PMIC_KEYS_ERR_ARG);
    CHECK_EQ(pmic_keys_reboot_mode_encode(255u, 0u, 0u, &out, &mask),
             PMIC_KEYS_ERR_ARG);
    CHECK_EQ(out, 0xAAu);
    CHECK_EQ(mask, 0x55u);

    CHECK_EQ(pmic_keys_reboot_mode_encode(7u, 0u, 0xFFu, &out, &mask),
             PMIC_KEYS_OK);
    CHECK_EQ(out, 0x7Fu);
    CHECK_EQ(mask, 0x80u);
    CHECK_EQ(pmic_keys_reboot_mode_encode(7u, 1u, 0x00u, &out, &mask),
             PMIC_KEYS_OK);
    CHECK_EQ(out, 0x80u);
    out = 0x11u;
    mask = 0x22u;
    CHECK_EQ(pmic_keys_reboot_mode_encode(7u, 2u, 0x00u, &out, &mask),
             PMIC_KEYS_ERR_ARG);
    CHECK_EQ(out, 0x11u);
    CHECK_EQ(mask, 0x22u);

    CHECK_EQ(pmic_keys_reboot_mode_encode(3u, 0x15u, 0x5Fu, &out, &mask),
             PMIC_KEYS_OK);
    CHECK_EQ(mask, 0xF8u);
    CHECK_EQ(out, 0xAFu);
    magic = 0xAAu;
    CHECK_EQ(pmic_keys_reboot_mode_decode(3u, 0xAFu, &magic), PMIC_KEYS_OK);
    CHECK_EQ(magic, 0x15u);

    for (shift = 1u; shift <= 7u; shift++) {
        width = 8u - shift;
        limit = 1u << width;
        for (m = 0u; m < limit; m++) {
            uint32_t ci;

            for (ci = 0u; ci < 4u; ci++) {
                uint8_t expected_mask = (uint8_t)(((1u << width) - 1u)
                                                  << shift);

                CHECK_EQ(pmic_keys_reboot_mode_encode(
                             (uint8_t)shift, (uint8_t)m, curs[ci], &out,
                             &mask),
                         PMIC_KEYS_OK);
                CHECK_EQ(mask, expected_mask);
                CHECK_EQ(out,
                         (uint8_t)((curs[ci] & (uint8_t)(~expected_mask)) |
                                   (uint8_t)(m << shift)));
                magic = 0xEEu;
                CHECK_EQ(pmic_keys_reboot_mode_decode((uint8_t)shift, out,
                                                      &magic),
                         PMIC_KEYS_OK);
                CHECK_EQ(magic, m);
            }
        }
    }

    magic = 0xAAu;
    CHECK_EQ(pmic_keys_reboot_mode_decode(0u, 0xFEu, &magic),
             PMIC_KEYS_ERR_ARG);
    CHECK_EQ(magic, 0xAAu);
    CHECK_EQ(pmic_keys_reboot_mode_decode(8u, 0xFFu, &magic),
             PMIC_KEYS_ERR_ARG);
    CHECK_EQ(magic, 0xAAu);
    CHECK_EQ(pmic_keys_reboot_mode_decode(1u, 0xFEu, (uint8_t *)0),
             PMIC_KEYS_ERR_ARG);
    CHECK_EQ(pmic_keys_reboot_mode_encode(1u, 0u, 0u, (uint8_t *)0, &mask),
             PMIC_KEYS_ERR_ARG);
    CHECK_EQ(pmic_keys_reboot_mode_encode(1u, 0u, 0u, &out, (uint8_t *)0),
             PMIC_KEYS_ERR_ARG);
}

/* ------------------------------------------------------------------ */
/* Harness mode (line protocol for tests/test_pmic_keys.py).          */
/* ------------------------------------------------------------------ */

static pmic_keys_ctx_t g_harness_ctx;

static void print_events(const char *prefix, int rc, size_t nev,
                         const struct pmic_keys_event *evs)
{
    size_t i;

    if (rc >= 0) {
        printf("%s %d %zu", prefix, rc, nev);
    } else {
        printf("%s %d %zu", prefix, rc, nev);
    }
    for (i = 0u; i < nev; i++) {
        printf(" %u:%u:%llu", (unsigned)evs[i].key,
               (unsigned)evs[i].pressed, (unsigned long long)evs[i].now_us);
    }
    printf("\n");
}

static void harness_drain_and_print(const char *prefix)
{
    struct pmic_keys_event evs[PMIC_KEYS_EVENT_QUEUE_CAP];
    size_t nev = 0u;
    struct pmic_keys_event ev;

    while (nev < PMIC_KEYS_EVENT_QUEUE_CAP &&
           pmic_keys_pop_event(&g_harness_ctx, &ev) == PMIC_KEYS_OK) {
        evs[nev] = ev;
        nev++;
    }
    print_events(prefix, PMIC_KEYS_OK, nev, evs);
}

static void run_harness_line(char *line)
{
    if (strncmp(line, "INIT ", 5) == 0) {
        unsigned int p_sw = 0u;
        unsigned int d_sw = 0u;
        unsigned int u_deb = 0u;
        unsigned int u_low = 0u;
        unsigned int mask = 0u;
        struct pmic_keys_config cfg;
        int rc;

        if (sscanf(line, "INIT %u %u %u %u %u", &p_sw, &d_sw, &u_deb,
                   &u_low, &mask) != 5) {
            printf("INIT -100\n");
            return;
        }
        memset(&cfg, 0, sizeof(cfg));
        cfg.keys[PMIC_KEYS_KEY_POWER].sw_debounce_us = (uint32_t)p_sw;
        cfg.keys[PMIC_KEYS_KEY_POWER].enabled = (mask & 1u) != 0u;
        cfg.keys[PMIC_KEYS_KEY_VOLDOWN].sw_debounce_us = (uint32_t)d_sw;
        cfg.keys[PMIC_KEYS_KEY_VOLDOWN].enabled = (mask & 2u) != 0u;
        cfg.keys[PMIC_KEYS_KEY_VOLUP].debounce_us = (uint32_t)u_deb;
        cfg.keys[PMIC_KEYS_KEY_VOLUP].active_low = u_low != 0u;
        cfg.keys[PMIC_KEYS_KEY_VOLUP].enabled = (mask & 4u) != 0u;
        rc = pmic_keys_init(&g_harness_ctx, &cfg);
        printf("INIT %d\n", rc);
    } else if (strncmp(line, "HWDB ", 5) == 0) {
        unsigned int val = 0u;
        unsigned int gen2 = 0u;

        if (sscanf(line, "HWDB %u %u", &val, &gen2) != 2) {
            printf("HWDB -100\n");
            return;
        }
        printf("HWDB %u\n", pmic_keys_hw_debounce_us((uint32_t)val,
                                                     gen2 != 0u));
    } else if (strncmp(line, "ENC ", 4) == 0) {
        unsigned int shift = 0u;
        unsigned int magic_in = 0u;
        unsigned int cur = 0u;
        uint8_t out = 0xAAu;
        uint8_t mask = 0x55u;
        int rc;

        if (sscanf(line, "ENC %u %u %u", &shift, &magic_in, &cur) != 3) {
            printf("ENC -100 170 85\n");
            return;
        }
        rc = pmic_keys_reboot_mode_encode((uint8_t)shift,
                                          (uint8_t)magic_in, (uint8_t)cur,
                                          &out, &mask);
        printf("ENC %d %u %u\n", rc, (unsigned)out, (unsigned)mask);
    } else if (strncmp(line, "DEC ", 4) == 0) {
        unsigned int shift = 0u;
        unsigned int byte_in = 0u;
        uint8_t magic = 0xAAu;
        int rc;

        if (sscanf(line, "DEC %u %u", &shift, &byte_in) != 2) {
            printf("DEC -100 170\n");
            return;
        }
        rc = pmic_keys_reboot_mode_decode((uint8_t)shift, (uint8_t)byte_in,
                                          &magic);
        printf("DEC %d %u\n", rc, (unsigned)magic);
    } else if (strncmp(line, "IN ", 3) == 0) {
        unsigned int key = 0u;
        unsigned int raw = 0u;
        unsigned long long now_in = 0u;
        int rc;

        if (sscanf(line, "IN %u %u %llu", &key, &raw, &now_in) != 3) {
            printf("IN -100 0\n");
            return;
        }
        rc = pmic_keys_input(&g_harness_ctx, (uint32_t)key, (uint32_t)raw,
                             (uint64_t)now_in);
        printf("IN %d %u\n", rc, g_harness_ctx.overflow ? 1u : 0u);
    } else if (strncmp(line, "POP", 3) == 0) {
        struct pmic_keys_event ev;
        int rc;

        ev.key = 0xFFu;
        ev.pressed = 0xFFu;
        ev.now_us = 0xDEADu;
        rc = pmic_keys_pop_event(&g_harness_ctx, &ev);
        printf("POP %d %u %u %llu\n", rc, (unsigned)ev.key,
               (unsigned)ev.pressed, (unsigned long long)ev.now_us);
    } else if (strncmp(line, "DRAIN", 5) == 0) {
        harness_drain_and_print("DRAIN");
    } else if (strncmp(line, "STEP ", 5) == 0) {
        unsigned int key = 0u;
        unsigned int raw = 0u;
        unsigned long long now_in = 0u;
        struct pmic_keys_event evs[PMIC_KEYS_EVENT_QUEUE_CAP];
        size_t nev = 0u;
        struct pmic_keys_event ev;
        int rc;

        if (sscanf(line, "STEP %u %u %llu", &key, &raw, &now_in) != 3) {
            printf("STEP -100 0 0\n");
            return;
        }
        rc = pmic_keys_input(&g_harness_ctx, (uint32_t)key, (uint32_t)raw,
                             (uint64_t)now_in);
        while (nev < PMIC_KEYS_EVENT_QUEUE_CAP &&
               pmic_keys_pop_event(&g_harness_ctx, &ev) == PMIC_KEYS_OK) {
            evs[nev] = ev;
            nev++;
        }
        printf("STEP %d %u %zu", rc, g_harness_ctx.overflow ? 1u : 0u, nev);
        {
            size_t i;

            for (i = 0u; i < nev; i++) {
                printf(" %u:%u:%llu", (unsigned)evs[i].key,
                       (unsigned)evs[i].pressed,
                       (unsigned long long)evs[i].now_us);
            }
        }
        printf("\n");
    } else {
        printf("UNKNOWN\n");
    }
    fflush(stdout);
}

static void run_harness(void)
{
    char line[512];

    memset(&g_harness_ctx, 0, sizeof(g_harness_ctx));
    while (fgets(line, sizeof(line), stdin) != NULL) {
        size_t len = strlen(line);

        while (len > 0u &&
               (line[len - 1u] == '\n' || line[len - 1u] == '\r')) {
            line[--len] = '\0';
        }
        if (len == 0u) {
            continue;
        }
        run_harness_line(line);
    }
}

int main(int argc, char **argv)
{
    if (argc > 1 && strcmp(argv[1], "--harness") == 0) {
        run_harness();
        return 0;
    }

    test_init_and_errors();
    test_pon_priming_and_status_bits();
    test_pon_window_no_refresh();
    test_pon_synthetic_press_and_window_off();
    test_pon_time_regression_and_saturation();
    test_volup_state_machine();
    test_queue_fifo_and_sticky_overflow();
    test_hw_debounce();
    test_reboot_reason();

    if (g_fail != 0) {
        fprintf(stderr, "FAIL: %d check(s) failed\n", g_fail);
        return 1;
    }
    printf("PMIC-KEYS-TEST-OK\n");
    return 0;
}
