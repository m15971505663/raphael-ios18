/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * PMIC key debounce / event state machine implementation (T-M2-22).
 *
 * Freestanding C11: no system includes beyond pmic_keys.h, no libc calls
 * (context clearing is a hand-written byte loop so -fno-builtin
 * -ffreestanding objects carry zero undefined symbols). No globals, no
 * allocation, no recursion.
 *
 * PON behavior follows pinned drivers/input/misc/pm8941-pwrkey.c
 * (adc218676eef25575469234709c2d87185ca223a):
 *   - pm8941_pwrkey_irq :148-187;
 *   - pm8941_pwrkey_sw_debounce_init :189-220 (formula :213-214);
 *   - probe default/range :245-260.
 * GPIO VOLUP uses the stable-sample confirmation state machine from the
 * task contract with board.toml [keys].volume_up_debounce_ms = 15
 * (xiaomi-sm8150-common.dtsi:67-80 debounce-interval = <15>).
 * Reboot reason field packing follows qcom-pon.c:15-41,72-94.
 */
#include "pmic_keys.h"

/* Software fixed upper bound for the reboot-reason shift (bits 7..shift). */
#define PK_REASON_SHIFT_MAX 7u
#define PK_REASON_FIELD_BITS 8u

static void pk_zero_bytes(void *p, size_t n)
{
    uint8_t *bytes = (uint8_t *)p;
    size_t i;

    for (i = 0u; i < n; i++) {
        bytes[i] = 0u;
    }
}

static uint64_t pk_add_saturating(uint64_t a, uint64_t b)
{
    if (UINT64_MAX - a < b) {
        return UINT64_MAX;
    }
    return a + b;
}

static int pk_validate_config(const pmic_keys_config_t *cfg)
{
    if (cfg == (const pmic_keys_config_t *)0) {
        return PMIC_KEYS_ERR_ARG;
    }
    /* PON keys: sw_debounce_us 0 disables the window; max from
     * pm8941-pwrkey.c:257-259 (2,000,000 us). */
    if (cfg->keys[PMIC_KEYS_KEY_POWER].sw_debounce_us >
        PMIC_KEYS_DEBOUNCE_MAX_US) {
        return PMIC_KEYS_ERR_ARG;
    }
    if (cfg->keys[PMIC_KEYS_KEY_VOLDOWN].sw_debounce_us >
        PMIC_KEYS_DEBOUNCE_MAX_US) {
        return PMIC_KEYS_ERR_ARG;
    }
    /* GPIO VOLUP: debounce_us must be in 1..2,000,000 us. */
    if (cfg->keys[PMIC_KEYS_KEY_VOLUP].debounce_us == 0u ||
        cfg->keys[PMIC_KEYS_KEY_VOLUP].debounce_us >
            PMIC_KEYS_DEBOUNCE_MAX_US) {
        return PMIC_KEYS_ERR_ARG;
    }
    return PMIC_KEYS_OK;
}

int pmic_keys_init(pmic_keys_ctx_t *ctx, const pmic_keys_config_t *cfg)
{
    uint32_t i;
    int rc;

    if (ctx == (pmic_keys_ctx_t *)0) {
        return PMIC_KEYS_ERR_ARG;
    }
    rc = pk_validate_config(cfg);
    if (rc != PMIC_KEYS_OK) {
        return rc;
    }

    pk_zero_bytes(ctx, sizeof(*ctx));
    for (i = 0u; i < PMIC_KEYS_NUM_KEYS; i++) {
        ctx->cfg[i].sw_debounce_us = cfg->keys[i].sw_debounce_us;
        ctx->cfg[i].debounce_us = cfg->keys[i].debounce_us;
        ctx->cfg[i].active_low = cfg->keys[i].active_low;
        ctx->cfg[i].enabled = cfg->keys[i].enabled;
    }
    return PMIC_KEYS_OK;
}

static int pk_push_event(pmic_keys_ctx_t *ctx, uint32_t key, bool pressed,
                         uint64_t now_us)
{
    uint32_t slot;
    struct pmic_keys_event *ev;

    if (ctx->queue_count >= PMIC_KEYS_EVENT_QUEUE_CAP) {
        ctx->overflow = true;
        return PMIC_KEYS_ERR_FULL;
    }
    slot = ctx->queue_head + ctx->queue_count;
    if (slot >= PMIC_KEYS_EVENT_QUEUE_CAP) {
        slot -= PMIC_KEYS_EVENT_QUEUE_CAP;
    }
    ev = &ctx->queue[slot];
    ev->key = (uint8_t)key;
    ev->pressed = pressed ? 1u : 0u;
    ev->now_us = now_us;
    ctx->queue_count++;
    return PMIC_KEYS_OK;
}

int pmic_keys_pop_event(pmic_keys_ctx_t *ctx,
                        struct pmic_keys_event *out_event)
{
    struct pmic_keys_event *ev;

    if (ctx == (pmic_keys_ctx_t *)0 ||
        out_event == (struct pmic_keys_event *)0) {
        return PMIC_KEYS_ERR_ARG;
    }
    if (ctx->queue_count == 0u) {
        return PMIC_KEYS_ERR_EMPTY;
    }
    ev = &ctx->queue[ctx->queue_head];
    out_event->key = ev->key;
    out_event->pressed = ev->pressed;
    out_event->now_us = ev->now_us;
    ctx->queue_head++;
    if (ctx->queue_head >= PMIC_KEYS_EVENT_QUEUE_CAP) {
        ctx->queue_head = 0u;
    }
    ctx->queue_count--;
    return PMIC_KEYS_OK;
}

/*
 * Per-key monotonic time gate. A backwards timestamp is a parameter/time
 * error and must leave every other field of the key state untouched.
 */
static int pk_touch_time(struct pmic_keys_key_state *key_state,
                         uint64_t now_us)
{
    if (key_state->has_time && now_us < key_state->last_now_us) {
        return PMIC_KEYS_ERR_TIME;
    }
    key_state->last_now_us = now_us;
    key_state->has_time = true;
    return PMIC_KEYS_OK;
}

/*
 * PON key path: pm8941_pwrkey_irq (:148-187) semantics plus the priming
 * rule from the task contract.
 *   - unprimed + pressed: ignore (no state change),
 *   - unprimed + released: primed = true, last_status = false, no event,
 *   - primed: ignore while inside the release-opened debounce window;
 *     release refreshes the window end (saturating at UINT64_MAX);
 *     if last_status == 0 and we see a release, synthesize a press event
 *     first; then emit the current state. All emitted events use now_us.
 */
static int pk_pon_input(pmic_keys_ctx_t *ctx, uint32_t key, uint32_t raw,
                        uint64_t now_us)
{
    const struct pmic_keys_key_config *key_cfg = &ctx->cfg[key];
    struct pmic_keys_key_state *key_state = &ctx->state[key];
    uint32_t status_bit;
    bool pressed;
    int rc;
    int emit_rc;

    status_bit = (key == PMIC_KEYS_KEY_POWER) ? PMIC_KEYS_PON_KPDPWR_N_SET
                                              : PMIC_KEYS_PON_RESIN_N_SET;
    pressed = (raw & status_bit) != 0u;

    rc = pk_touch_time(key_state, now_us);
    if (rc != PMIC_KEYS_OK) {
        return rc;
    }

    if (!key_state->primed) {
        if (!pressed) {
            key_state->primed = true;
            key_state->last_status = false;
        }
        return PMIC_KEYS_OK;
    }

    /* pm8941-pwrkey.c:154-160: ignore inside the window, never refresh it. */
    if (key_cfg->sw_debounce_us != 0u &&
        now_us < key_state->sw_debounce_end_time_us) {
        return PMIC_KEYS_OK;
    }

    /* pm8941-pwrkey.c:169-171: only a release opens/extends the window. */
    if (key_cfg->sw_debounce_us != 0u && !pressed) {
        key_state->sw_debounce_end_time_us =
            pk_add_saturating(now_us, (uint64_t)key_cfg->sw_debounce_us);
    }

    rc = PMIC_KEYS_OK;
    /* pm8941-pwrkey.c:177-180: release without a seen press emits press
     * first, then the release below. */
    if (!key_state->last_status && !pressed) {
        rc = pk_push_event(ctx, key, true, now_us);
    }
    key_state->last_status = pressed;
    emit_rc = pk_push_event(ctx, key, pressed, now_us);
    if (rc == PMIC_KEYS_OK) {
        rc = emit_rc;
    }
    return rc;
}

/*
 * GPIO VOLUP path: stable-sample confirmation with candidate cancellation.
 *   - unprimed: a pressed sample keeps stable_pressed = true and stays
 *     unprimed with no event; a released sample primes with stable=false,
 *     candidate=false and no event,
 *   - primed: a sample equal to stable cancels any candidate and emits
 *     nothing; a sample different from stable that differs from the active
 *     candidate starts a new candidate; a repeated different sample commits
 *     once now_us - candidate_since_us >= debounce_us, emitting a single
 *     pressed/released event (no PON-style synthetic press).
 */
static int pk_gpio_input(pmic_keys_ctx_t *ctx, uint32_t key, uint32_t raw,
                         uint64_t now_us)
{
    const struct pmic_keys_key_config *key_cfg = &ctx->cfg[key];
    struct pmic_keys_key_state *key_state = &ctx->state[key];
    bool pressed;
    int rc;

    pressed = key_cfg->active_low ? (raw == 0u) : (raw != 0u);

    rc = pk_touch_time(key_state, now_us);
    if (rc != PMIC_KEYS_OK) {
        return rc;
    }

    if (!key_state->primed) {
        if (!pressed) {
            key_state->primed = true;
            key_state->stable_pressed = false;
            key_state->candidate_pressed = false;
            key_state->candidate_since_us = now_us;
        } else {
            key_state->stable_pressed = true;
        }
        return PMIC_KEYS_OK;
    }

    if (pressed == key_state->stable_pressed) {
        key_state->candidate_pressed = key_state->stable_pressed;
        key_state->candidate_since_us = now_us;
        return PMIC_KEYS_OK;
    }

    if (pressed != key_state->candidate_pressed) {
        key_state->candidate_pressed = pressed;
        key_state->candidate_since_us = now_us;
        return PMIC_KEYS_OK;
    }

    if ((now_us - key_state->candidate_since_us) >=
        (uint64_t)key_cfg->debounce_us) {
        key_state->stable_pressed = key_state->candidate_pressed;
        key_state->candidate_since_us = now_us;
        return pk_push_event(ctx, key, key_state->stable_pressed, now_us);
    }
    return PMIC_KEYS_OK;
}

int pmic_keys_input(pmic_keys_ctx_t *ctx, uint32_t key, uint32_t raw,
                    uint64_t now_us)
{
    if (ctx == (pmic_keys_ctx_t *)0) {
        return PMIC_KEYS_ERR_ARG;
    }
    if (key >= PMIC_KEYS_NUM_KEYS) {
        return PMIC_KEYS_ERR_KEY;
    }
    if (!ctx->cfg[key].enabled) {
        return PMIC_KEYS_OK;
    }
    if (key == PMIC_KEYS_KEY_VOLUP) {
        return pk_gpio_input(ctx, key, raw, now_us);
    }
    return pk_pon_input(ctx, key, raw, now_us);
}

uint32_t pmic_keys_hw_debounce_us(uint32_t dbc_reg_val, bool is_gen2)
{
    const uint32_t mask = is_gen2 ? 0xFu : 0x7u;
    const uint32_t exponent = mask - (dbc_reg_val & mask);
    const uint64_t us = 2000000ULL / (1ULL << exponent);

    return (uint32_t)us;
}

static int pk_reason_field_mask(uint8_t reason_shift, uint8_t *out_mask)
{
    uint32_t width;
    uint32_t mask;

    if (reason_shift == 0u || reason_shift > PK_REASON_SHIFT_MAX) {
        return PMIC_KEYS_ERR_ARG;
    }
    width = PK_REASON_FIELD_BITS - (uint32_t)reason_shift;
    mask = ((1u << width) - 1u) << (uint32_t)reason_shift;
    *out_mask = (uint8_t)mask;
    return PMIC_KEYS_OK;
}

int pmic_keys_reboot_mode_encode(uint8_t reason_shift, uint8_t magic,
                                 uint8_t cur_byte, uint8_t *out_byte,
                                 uint8_t *out_field_mask)
{
    uint8_t mask = 0u;
    uint32_t width;
    int rc;

    if (out_byte == (uint8_t *)0 || out_field_mask == (uint8_t *)0) {
        return PMIC_KEYS_ERR_ARG;
    }
    rc = pk_reason_field_mask(reason_shift, &mask);
    if (rc != PMIC_KEYS_OK) {
        return rc;
    }
    width = PK_REASON_FIELD_BITS - (uint32_t)reason_shift;
    if ((uint32_t)magic >= (1u << width)) {
        return PMIC_KEYS_ERR_ARG;
    }
    *out_byte = (uint8_t)((cur_byte & (uint8_t)(~mask)) |
                          (uint8_t)((uint32_t)magic << reason_shift));
    *out_field_mask = mask;
    return PMIC_KEYS_OK;
}

int pmic_keys_reboot_mode_decode(uint8_t reason_shift, uint8_t byte,
                                 uint8_t *out_magic)
{
    uint8_t mask = 0u;
    int rc;

    if (out_magic == (uint8_t *)0) {
        return PMIC_KEYS_ERR_ARG;
    }
    rc = pk_reason_field_mask(reason_shift, &mask);
    if (rc != PMIC_KEYS_OK) {
        return rc;
    }
    *out_magic = (uint8_t)((byte & mask) >> reason_shift);
    return PMIC_KEYS_OK;
}
