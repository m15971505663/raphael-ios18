/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable GT9886 touch boot state machine for the raphael-ios18 touch
 * subsystem (T-M2-21): power-on + hard reset sequencing, doze disable/enable
 * reference counting, 784-byte normandy config validation and the large/small
 * config download handshake over I2C.
 *
 * Pure C11, freestanding: no allocation, no recursion, no libc calls, fixed
 * bounded buffers. All hardware effects (GPIO, delays, I2C transfers) are
 * injected through the touch_boot_ops callbacks under a caller-owned context
 * pointer, so the whole state machine is host-testable with a mock and can
 * later be wired to the GENI I2C / GPIO glue by a platform task.
 *
 * Register/command protocol facts for the Goodix GT9886 vendor driver
 * (drivers/input/touchscreen/xiaomi/goodix_driver_gt9886/goodix_ts_i2c.c of
 * the pinned raphael-dts tree, commit 59220a048d04516e7fe1dfc094507930166a1e60
 * in pins/linux-reference.toml; independently reimplemented, not copied):
 *   - goodix_ts_i2c.c:34-39  I2C_MAX_TRANSFER_SIZE 256, TS_ADDR_LENGTH 2,
 *     TS_WAIT_CFG_READY_RETRY_TIMES 30, TS_WAIT_CMD_FREE_RETRY_TIMES 10;
 *   - goodix_ts_i2c.c:444-495 goodix_i2c_write_trans: one register write is
 *     split into chunks of at most max_transfer - 2 data bytes; every I2C
 *     write transaction starts with the 2-byte BIG-ENDIAN register address
 *     (frame[0] = reg >> 8, frame[1] = reg & 0xFF) followed by the chunk;
 *   - goodix_ts_i2c.c:46-47,79-81,518-575 doze control 0x30F0 (0xAA disable
 *     request, 0xCC enable) and status 0x3100 (0xBB close-done);
 *   - goodix_ts_i2c.c:62-65,82,696-726 3-byte command frames written to the
 *     command register: {cmd, 0x00, (uint8_t)(0 - cmd)} so the three bytes
 *     sum to 0 modulo 256 (0x80 -> 0x80, 0x81 -> 0x7F, 0x83 -> 0x7D);
 *   - goodix_ts_i2c.c:856-934 wait_cfg_cmd_ready (<=30 polls of 3 command
 *     bytes, anomalous flag re-sends the command) and goodix_send_small_
 *     config / goodix_send_large_config poll bounds (<=10 for command free);
 *   - goodix_ts_i2c.c:937-1014 large path 0x80 -> wait 0x82 -> config ->
 *     0x83 -> wait command free; small path writes config then sends 0x81
 *     and never sends 0x83;
 *   - goodix_ts_i2c.c:1045-1095,1104-1156 784-byte normandy config validity
 *     (head sum, bag walk, exact 784-byte coverage) and goodix_send_config
 *     (>32 bytes -> large, else small; doze disable before, enable after);
 *   - goodix_ts_core.c:1175-1186 idempotent power-on (vdd then avdd high).
 *
 * Deliberate deviations from the vendor code (documented, tested):
 *   - NO implicit bus retry. The vendor retries I2C transfers up to
 *     GOODIX_BUS_RETRY_TIMES on transfer failure; here a callback returning
 *     non-zero aborts the state machine immediately with that error code
 *     (AGENTS rule: no unfounded implicit retry/backoff). Only the protocol
 *     states the vendor explicitly re-drives are re-driven (anomalous
 *     command flag re-sends the command frame, doze status != 0xAA/0xBB
 *     re-sends the 0xAA request), and every poll loop keeps the vendor
 *     bounds 10/30.
 *   - The doze disable/enable wrap happens ONCE around the config download
 *     (goodix_send_config semantics), not around every single-byte register
 *     access like the vendor NORMANDY goodix_i2c_read/goodix_i2c_write
 *     wrappers (goodix_ts_i2c.c:590-608): explicit control, no recursive
 *     side effects.
 *   - The doze enable write (0xCC) is a single transfer; the vendor's
 *     10-attempt retry loop on that write is not reproduced (same
 *     no-implicit-retry rule).
 *   - The vendor doze reference counter is replaced by an explicitly defined
 *     disable_refs nesting count with exact semantics; see
 *     touch_boot_doze_disable / touch_boot_doze_enable and README.md.
 *
 * The cfg/command register addresses come from the caller (touch_boot_regs;
 * feed them from touch-core's cfg package reg_info - e.g. cfg 0x8047 /
 * command 0x8046 style values) - no IC-specific address is hard-coded here.
 * Version block parsing stays in touch-core; this module downloads an
 * already validated config payload.
 */
#ifndef RAPHAEL_TOUCH_BOOT_H
#define RAPHAEL_TOUCH_BOOT_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* GT9886 normandy config length (matches touch-core TOUCH_CORE_GT9886_CFG_LEN). */
#define TOUCH_BOOT_GT9886_CFG_LEN 784u

/* Doze control/status registers and handshake values (GT9886 vendor driver). */
#define TOUCH_BOOT_REG_DOZE_CTRL 0x30F0u
#define TOUCH_BOOT_REG_DOZE_STAT 0x3100u
#define TOUCH_BOOT_DOZE_DISABLE_DATA 0xAAu
#define TOUCH_BOOT_DOZE_CLOSE_OK_DATA 0xBBu
#define TOUCH_BOOT_DOZE_ENABLE_DATA 0xCCu

/* Command register opcodes and the ready flag. */
#define TOUCH_BOOT_CMD_START_SEND_CFG 0x80u
#define TOUCH_BOOT_CMD_SEND_SMALL_CFG 0x81u
#define TOUCH_BOOT_CMD_SEND_CFG_PREPARE_OK 0x82u
#define TOUCH_BOOT_CMD_END_SEND_CFG 0x83u
#define TOUCH_BOOT_CMD_REG_READY 0xFFu

/* Vendor poll bounds: command-free waits <=10 rounds, config-prepare <=30. */
#define TOUCH_BOOT_WAIT_CMD_FREE_RETRIES 10u
#define TOUCH_BOOT_WAIT_CFG_READY_RETRIES 30u
#define TOUCH_BOOT_WAIT_DOZE_RETRIES 10u

/* Inter-poll delay and the settle delay after the first 0xAA request. */
#define TOUCH_BOOT_POLL_DELAY_US 10000u
#define TOUCH_BOOT_DOZE_SETTLE_DELAY_US 1000u

/* Config download size threshold: length > 32 goes through the large path. */
#define TOUCH_BOOT_CFG_SMALL_MAX 32u

/* Software sanity window for the injected max I2C transfer size. The board
 * uses 256 (chunk = 254 data bytes); the internal frame buffer is sized for
 * the window maximum so chunk + 2 address bytes always fit. */
#define TOUCH_BOOT_I2C_MAX_TRANSFER_MIN 32u
#define TOUCH_BOOT_I2C_MAX_TRANSFER_MAX 512u

/* Logical GPIO pin ids must stay in a sane controller range. */
#define TOUCH_BOOT_GPIO_PIN_MAX 1023u

/* Status codes. Callback errors are propagated verbatim, so callbacks must
 * return negative codes of their own; the codes below are the state
 * machine's own outcomes. */
enum touch_boot_status {
    TOUCH_BOOT_OK = 0,
    TOUCH_BOOT_ERR_ARG = -1,               /* NULL pointer / bad parameter */
    TOUCH_BOOT_ERR_CFG_LENGTH = -2,        /* config length != 784 */
    TOUCH_BOOT_ERR_CFG_EMPTY = -3,         /* cfg[0] == 0 */
    TOUCH_BOOT_ERR_CFG_HEAD = -4,          /* first 4 bytes sum != 0 mod 256 */
    TOUCH_BOOT_ERR_CFG_BAG = -5,           /* bag walk out of bounds / tail */
    TOUCH_BOOT_ERR_CFG_BAG_CHECKSUM = -6,  /* a bag's bytes do not sum to 0 */
    TOUCH_BOOT_ERR_ADDR_RANGE = -7,        /* cfg_addr + len beyond 0x10000 */
    TOUCH_BOOT_ERR_CMD_NOT_READY = -8,     /* command flag never reached 0xFF */
    TOUCH_BOOT_ERR_CFG_PREPARE_TIMEOUT = -9, /* never reached 0x82 in 30 polls */
    TOUCH_BOOT_ERR_DOZE_DISABLE_TIMEOUT = -10, /* 0x3100 never became 0xBB */
    TOUCH_BOOT_ERR_DOZE_UNBALANCED = -11   /* enable without a prior disable */
};

/*
 * Injected hardware operations. Every callback returns 0 on success and a
 * negative error code on failure; a non-zero return aborts the state
 * machine immediately (no implicit retry). All of them receive the caller's
 * ctx pointer unchanged.
 */
struct touch_boot_ops {
    /* Drive a power GPIO to level (0/1). */
    int (*set_power)(void *ctx, uint32_t pin_id, int level);
    /* Drive the reset GPIO to level (0/1). */
    int (*set_reset)(void *ctx, uint32_t pin_id, int level);
    /* Busy-wait equivalent sleep of us microseconds (exact integer). */
    int (*delay_us)(void *ctx, uint32_t us);
    /* Read len bytes starting at the 16-bit register reg into out. */
    int (*i2c_read)(void *ctx, uint8_t addr7, uint16_t reg, uint8_t *out,
                    size_t len);
    /* Execute one I2C write transaction: frame is the complete on-wire
     * payload - frame[0] = reg >> 8, frame[1] = reg & 0xFF, followed by the
     * data bytes - so mocks record and assert the exact wire bytes. */
    int (*i2c_write_frame)(void *ctx, uint8_t addr7, const uint8_t *frame,
                           size_t frame_len);
};

/*
 * Board-level facts (mirror boards/raphael/board.toml [touch]; the caller
 * feeds them, the C code never hard-codes them as the only truth).
 * Validation rules: i2c_addr7 in 1..0x7F; i2c_max_transfer in
 * [TOUCH_BOOT_I2C_MAX_TRANSFER_MIN, TOUCH_BOOT_I2C_MAX_TRANSFER_MAX];
 * the three delays > 0; reset levels are 0/1 and differ; pin ids
 * <= TOUCH_BOOT_GPIO_PIN_MAX.
 */
struct touch_boot_board {
    uint8_t i2c_addr7;
    uint32_t i2c_max_transfer;
    uint32_t power_on_delay_us;
    uint32_t reset_assert_us;
    uint32_t reset_release_ms;
    int reset_assert_level;
    int reset_release_level;
    uint32_t vdd_pin;
    uint32_t avdd_pin;
    uint32_t reset_pin;
};

/* IC register addresses for this download session (caller-supplied). */
struct touch_boot_regs {
    uint16_t cfg_addr;     /* config download start register */
    uint16_t command_addr; /* command / handshake register */
};

/*
 * Caller-owned mutable state; zero-initialise before first use.
 * disable_refs is the explicit doze-disable nesting count:
 *   0              doze is logically enabled (power-on default)
 *   >0             doze is logically disabled, nested depth disable_refs
 * Hardware is only touched on the 0 -> 1 (disable) and 1 -> 0 (enable)
 * transitions; a failed hardware sequence leaves disable_refs unchanged.
 */
struct touch_boot_state {
    int powered;             /* 0 until power_on_and_reset succeeded */
    uint32_t disable_refs;   /* doze-disable nesting count */
};

/* Power on (vdd, avdd high, board delays) and hard reset (assert, wait,
 * release, wait). Idempotent: if st->powered is already non-zero it returns
 * TOUCH_BOOT_OK without any callback call. On success st->powered = 1; on
 * any callback failure the error propagates immediately, st->powered stays 0
 * and no further callbacks run. */
int touch_boot_power_on_and_reset(const struct touch_boot_ops *ops, void *ctx,
                                  const struct touch_boot_board *board,
                                  struct touch_boot_state *st);

/* Validate a 784-byte normandy config: length == 784, cfg[0] != 0, the first
 * 4 bytes sum to 0 mod 256, then bag_count = cfg[2] bags starting at offset
 * 4, each bag cfg[pos + 1] + 3 bytes long, in bounds, summing to 0 mod 256,
 * with the walk ending exactly at 784 (no uncovered tail, no overrun). */
int touch_boot_validate_cfg(const uint8_t *cfg, size_t len);

/* Disable doze (close 0x30F0 = 0xAA and wait for 0x3100 == 0xBB). With
 * disable_refs == 0 the hardware sequence runs and disable_refs becomes 1
 * only after success; with disable_refs > 0 it just increments the count
 * without touching hardware. Any hardware failure propagates and leaves
 * disable_refs unchanged. */
int touch_boot_doze_disable(const struct touch_boot_ops *ops, void *ctx,
                            const struct touch_boot_board *board,
                            const struct touch_boot_regs *regs,
                            struct touch_boot_state *st);

/* Re-enable doze. disable_refs == 0 is an unbalanced call (error, no
 * hardware access); disable_refs > 1 just decrements; disable_refs == 1
 * writes 0x30F0 = 0xCC once and only on success clears disable_refs to 0. */
int touch_boot_doze_enable(const struct touch_boot_ops *ops, void *ctx,
                           const struct touch_boot_board *board,
                           const struct touch_boot_regs *regs,
                           struct touch_boot_state *st);

/* Download a pre-validated config of any length: doze disable, small path
 * (<= TOUCH_BOOT_CFG_SMALL_MAX bytes: write config then command 0x81) or
 * large path (> 32 bytes: wait command free, 0x80, wait 0x82, chunked
 * config write, 0x83, wait command free), then doze enable restore. Error
 * merging: the download error wins over a later doze-enable error; a doze
 * disable failure returns immediately without attempting the download or
 * the enable. No config validation here - see touch_boot_send_config. */
int touch_boot_send_raw(const struct touch_boot_ops *ops, void *ctx,
                        const struct touch_boot_board *board,
                        const struct touch_boot_regs *regs,
                        struct touch_boot_state *st, const uint8_t *cfg,
                        size_t cfg_len);

/* touch_boot_send_raw preceded by touch_boot_validate_cfg; a validation
 * failure returns before any callback runs (zero I2C/GPIO/delay calls). */
int touch_boot_send_config(const struct touch_boot_ops *ops, void *ctx,
                           const struct touch_boot_board *board,
                           const struct touch_boot_regs *regs,
                           struct touch_boot_state *st, const uint8_t *cfg,
                           size_t cfg_len);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_TOUCH_BOOT_H */
