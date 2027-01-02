/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable PMIC key debounce / event state machine for raphael-ios18
 * (T-M2-22): PM8150 PON KPDPWR / RESIN keys and the PM8150 GPIO6 volume-up
 * key.
 *
 * Pure C11, freestanding: no MMIO, no SPMI, no allocation, no libc calls.
 * Hardware register reads/writes, GPIO electrical levels, IRQ/GPIO
 * notification and HID/IOHIDSystem event delivery stay in the future kernel
 * glue; this core only consumes masked status bits / raw levels and emits
 * debounced key events into a fixed caller-owned queue.
 *
 * Hardware/protocol sources (pinned Linux in pins/linux-reference.toml):
 *   - mainline commit adc218676eef25575469234709c2d87185ca223a:
 *       - drivers/input/misc/pm8941-pwrkey.c:33-36 PON_RT_STS = 0x10,
 *         PON_KPDPWR_N_SET = BIT(0) (0x1), PON_RESIN_N_SET = BIT(1) (0x2);
 *         status bit 1 means pressed (":167" sts &= status_bit).
 *       - pm8941-pwrkey.c:148-187 pm8941_pwrkey_irq software debounce:
 *         ignore while now < sw_debounce_end_time (and do NOT extend the
 *         window), refresh the end time only on a release, synthesize a
 *         press before a release when last_status was 0, then emit the
 *         current state.
 *       - pm8941-pwrkey.c:189-220 pm8941_pwrkey_sw_debounce_init:
 *         GEN2 (subtype >= PON_SUBTYPE_GEN2_PRIMARY 0x04, ":28,208") uses
 *         mask 0xf, otherwise 0x7; sw_debounce_time_us =
 *         (2 * 1000000ULL) / (1ULL << (mask - (val & mask))).
 *       - pm8941-pwrkey.c:245-260 probe default 15625 us and legal range
 *         1..2000000 us (the board key core also allows 0 = window off,
 *         explicitly documented in README.md).
 *       - drivers/input/misc/pm8941-pwrkey.c:419-437 pwrkey uses
 *         PON_KPDPWR_N_SET, resin uses PON_RESIN_N_SET.
 *       - arch/arm64/boot/dts/qcom/pm8150.dtsi:50,55-58,65-68 pon /
 *         pon_pwrkey / pon_resin nodes with debounce = <15625>.
 *       - drivers/power/reset/qcom-pon.c:15,17-18,20,37-41,72-75,88-94
 *         PON_SOFT_RB_SPARE 0x8f, GEN1_REASON_SHIFT 2, GEN2_REASON_SHIFT 1,
 *         NO_REASON_SHIFT 0, GENMASK(7, reason_shift), qcom,pm8998-pon
 *         selects GEN2_REASON_SHIFT.
 *   - raphael-dts commit 59220a048d04516e7fe1dfc094507930166a1e60:
 *       - arch/arm64/boot/dts/qcom/xiaomi/overlay/common/
 *         xiaomi-sm8150-common.dtsi:67-80 vol_up on pm8150_gpios GPIO6,
 *         GPIO_ACTIVE_LOW, KEY_VOLUMEUP, debounce-interval = <15> (ms).
 *   - boards/raphael/board.toml:661-678 [keys] is the runtime board truth
 *     fed by the caller (this header never hard-codes GPIO6 / keycodes).
 *
 * The "a key already pressed before the first observed release is not
 * trusted" priming strategy is inspired by the hardware-independent policy
 * in hackios-raphael/kernel/bsd/dev/hakios.buttons.c:14-28; that reference
 * is a POCO X5 Pro (redwood, PMK8350/PM7325) driver with different PON
 * generation / status bits / GPIO numbering and is NOT copied here.
 */
#ifndef RAPHAEL_PMIC_KEYS_H
#define RAPHAEL_PMIC_KEYS_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Fixed key slots and software event queue capacity (not a hardware limit). */
#define PMIC_KEYS_NUM_KEYS 3u
#define PMIC_KEYS_EVENT_QUEUE_CAP 16u

/* PON_RT_STS bit layout (pm8941-pwrkey.c:33-36). */
#define PMIC_KEYS_PON_RT_STS 0x10u
#define PMIC_KEYS_PON_KPDPWR_N_SET 0x1u
#define PMIC_KEYS_PON_RESIN_N_SET 0x2u
#define PMIC_KEYS_PON_STATUS_MASK 0x3u

/* PON debounce bounds (pm8941-pwrkey.c:245-260) and GEN2 threshold (:28,208).
 * The PON key core permits 0 us as the explicit "window disabled" setting. */
#define PMIC_KEYS_PON_DEFAULT_DEBOUNCE_US 15625u
#define PMIC_KEYS_PON_MIN_DEBOUNCE_US 1u
#define PMIC_KEYS_DEBOUNCE_MAX_US 2000000u
#define PMIC_KEYS_PON_SUBTYPE_GEN2_PRIMARY 0x04u

/* Reboot reason spare (qcom-pon.c:15-18,20,88-94). */
#define PMIC_KEYS_PON_SOFT_RB_SPARE 0x8Fu
#define PMIC_KEYS_PON_GEN1_REASON_SHIFT 2u
#define PMIC_KEYS_PON_GEN2_REASON_SHIFT 1u
#define PMIC_KEYS_PON_NO_REASON_SHIFT 0u

enum pmic_keys_key {
    PMIC_KEYS_KEY_POWER = 0,   /* PON KPDPWR, status bit KPDPWR_N_SET */
    PMIC_KEYS_KEY_VOLDOWN = 1, /* PON RESIN, status bit RESIN_N_SET */
    PMIC_KEYS_KEY_VOLUP = 2    /* PM8150 GPIO6 volume up, active low */
};

enum pmic_keys_status {
    PMIC_KEYS_OK = 0,
    PMIC_KEYS_ERR_ARG = -1,   /* NULL pointer or out-of-range parameter */
    PMIC_KEYS_ERR_KEY = -2,   /* key slot outside 0..PMIC_KEYS_NUM_KEYS-1 */
    PMIC_KEYS_ERR_TIME = -3,  /* now_us went backwards for this key */
    PMIC_KEYS_ERR_EMPTY = -4, /* pop_event on an empty queue */
    PMIC_KEYS_ERR_FULL = -5   /* event queue full; sticky overflow set */
};

/* One debounced key transition. key is enum pmic_keys_key, pressed is 0/1. */
struct pmic_keys_event {
    uint8_t key;
    uint8_t pressed;
    uint64_t now_us;
};

/*
 * Per-key configuration supplied by the caller.
 *   - PON keys (POWER/VOLDOWN): sw_debounce_us is the software debounce
 *     window from pm8941_pwrkey_irq (:148-187); 0 disables the window, the
 *     allowed range is 0..PMIC_KEYS_DEBOUNCE_MAX_US. debounce_us and
 *     active_low are unused for PON keys (PON status bits are active high:
 *     1 = pressed).
 *   - VOLUP: debounce_us is the stable sampling window in microseconds and
 *     must be 1..PMIC_KEYS_DEBOUNCE_MAX_US (board.toml 15 ms = 15000 us);
 *     active_low converts the raw pin electrical level to pressed
 *     (true: raw_level == 0 is pressed). sw_debounce_us is unused.
 *   - enabled == false: inputs for that key are ignored with OK and the key
 *     state stays in its initial unprimed state.
 */
struct pmic_keys_key_config {
    uint32_t sw_debounce_us;
    uint32_t debounce_us;
    bool active_low;
    bool enabled;
};

struct pmic_keys_config {
    struct pmic_keys_key_config keys[PMIC_KEYS_NUM_KEYS];
};

typedef struct pmic_keys_config pmic_keys_config_t;

/*
 * Internal per-key state. Public only so the caller can allocate the
 * context; field meanings are implementation details except overflow.
 */
struct pmic_keys_key_state {
    bool primed;
    bool last_status;
    bool stable_pressed;
    bool candidate_pressed;
    bool has_time;
    uint64_t sw_debounce_end_time_us;
    uint64_t candidate_since_us;
    uint64_t last_now_us;
};

struct pmic_keys_ctx {
    struct pmic_keys_key_config cfg[PMIC_KEYS_NUM_KEYS];
    struct pmic_keys_key_state state[PMIC_KEYS_NUM_KEYS];
    struct pmic_keys_event queue[PMIC_KEYS_EVENT_QUEUE_CAP];
    uint32_t queue_head;
    uint32_t queue_count;
    bool overflow;
};

typedef struct pmic_keys_ctx pmic_keys_ctx_t;

/*
 * Validate cfg and reset ctx to the initial unprimed state with an empty
 * event queue and overflow == false. On failure returns PMIC_KEYS_ERR_ARG
 * and leaves ctx untouched.
 */
int pmic_keys_init(pmic_keys_ctx_t *ctx, const pmic_keys_config_t *cfg);

/*
 * Feed one sampled input.
 *   - POWER/VOLDOWN: raw is PMIC_KEYS_PON_RT_STS (or an already masked
 *     status bit); the key's own bit (KPDPWR_N_SET / RESIN_N_SET) is
 *     extracted, non-zero means pressed.
 *   - VOLUP: raw is the raw GPIO electrical level (any non-zero is high)
 *     transformed with the key's active_low setting.
 * Returns PMIC_KEYS_OK, PMIC_KEYS_ERR_KEY, PMIC_KEYS_ERR_TIME (now_us is
 * smaller than the key's previous sample; no state is modified) or
 * PMIC_KEYS_ERR_FULL (an event could not be queued because the queue was
 * full; ctx->overflow is set sticky and the state transition still
 * completed / any earlier events of the same call were added in order).
 */
int pmic_keys_input(pmic_keys_ctx_t *ctx, uint32_t key, uint32_t raw,
                    uint64_t now_us);

/*
 * Pop the oldest event in FIFO order. Empty queue returns
 * PMIC_KEYS_ERR_EMPTY and leaves out_event untouched.
 */
int pmic_keys_pop_event(pmic_keys_ctx_t *ctx,
                        struct pmic_keys_event *out_event);

/*
 * PON hardware debounce register value to software debounce microseconds:
 *   mask = is_gen2 ? 0xf : 0x7
 *   result = (2 * 1000000ULL) / (1ULL << (mask - (dbc_reg_val & mask)))
 * Exact integer division (e.g. GEN2 val 0 -> 2000000 / 32768 == 61 us).
 */
uint32_t pmic_keys_hw_debounce_us(uint32_t dbc_reg_val, bool is_gen2);

/*
 * PON reboot reason bitfield packing (qcom-pon.c:37-41,72-75):
 *   GENMASK(7, reason_shift), width = 8 - reason_shift.
 * reason_shift == 0 (NO_REASON_SHIFT) and reason_shift > 7 are rejected;
 * magic must be < (1u << width) (no silent truncation). encode clears the
 * field in cur_byte and ORs (magic << reason_shift), preserving all other
 * bits, and reports the field mask through *out_field_mask. decode extracts
 * the field from byte. On error outputs are untouched and PMIC_KEYS_ERR_ARG
 * is returned (NULL pointers included).
 */
int pmic_keys_reboot_mode_encode(uint8_t reason_shift, uint8_t magic,
                                 uint8_t cur_byte, uint8_t *out_byte,
                                 uint8_t *out_field_mask);
int pmic_keys_reboot_mode_decode(uint8_t reason_shift, uint8_t byte,
                                 uint8_t *out_magic);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_PMIC_KEYS_H */
