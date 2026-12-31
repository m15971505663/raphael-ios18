/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable SM8150/raphael RAM-only auto-fastboot watchdog guard core
 * (T-M1-36).
 *
 * Pure C11 core: no libc, no global mutable state, no direct MMIO. All
 * hardware access goes through the injected callbacks in
 * struct sm8150_ram_guard_io. The core programs the PMIC PON bootloader
 * spare reason and PON reset type from the canonical power-policy restart
 * plan (without ever triggering an immediate reset), then arms the SoC
 * hardware watchdog so the board returns to fastboot after the requested
 * timeout.
 *
 * Sources (pinned Linux mainline commit
 * adc218676eef25575469234709c2d87185ca223a, pins/linux-reference.toml):
 *   - WDT base 0x17c10000 and window size 0x1000:
 *     arch/arm64/boot/dts/qcom/sm8150.dtsi:4378-4383 (watchdog@17c10000,
 *     compatible "qcom,apss-wdt-sm8150","qcom,kpss-wdt", no cpu-offset
 *     property, so drivers/watchdog/qcom-wdt.c:213-218 leaves offset 0).
 *   - kpss register layout: drivers/watchdog/qcom-wdt.c:25-31
 *     (WDT_RST=0x4, WDT_EN=0x8, WDT_STS=0xC, WDT_BARK_TIME=0x10,
 *     WDT_BITE_TIME=0x14); enable bit BIT(0): qcom-wdt.c:23.
 *   - sleep_clk 32764 Hz: arch/arm64/boot/dts/qcom/sm8150.dtsi:39-43
 *     (clock-frequency = <32764>, not 32768).
 *   - max_tick_count 0xFFFFF: drivers/watchdog/qcom-wdt.c:186-190;
 *     max_timeout_s = 0xFFFFF / 32764 = 32 matches qcom-wdt.c:266.
 *   - arm sequence: drivers/watchdog/qcom-wdt.c:75-85 (disable, reset,
 *     bark, bite, enable) with pretimeout == 0 so bark == bite;
 *     disarm sequence: qcom-wdt.c:87-92 (disable + barrier).
 *   - PON spare reason semantics: drivers/power/reset/qcom-pon.c:15-18,
 *     37-40,88-95; PON reset type/enable sequence:
 *     drivers/input/misc/pm8941-pwrkey.c:95-145; register macros and
 *     canonical plan come from "sm8150_platform.h" and "power_policy.h".
 */
#ifndef RAPHAEL_SM8150_RAM_GUARD_H
#define RAPHAEL_SM8150_RAM_GUARD_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* WDT physical base/window: arch/arm64/boot/dts/qcom/sm8150.dtsi:4378-4383 */
#define SM8150_RAM_GUARD_WDT_BASE 0x17c10000ull
#define SM8150_RAM_GUARD_WDT_WINDOW_SIZE 0x1000u
/* kpss layout: drivers/watchdog/qcom-wdt.c:25-31 */
#define SM8150_RAM_GUARD_WDT_RST_OFFSET 0x4u
#define SM8150_RAM_GUARD_WDT_EN_OFFSET 0x8u
#define SM8150_RAM_GUARD_WDT_STS_OFFSET 0xcu
#define SM8150_RAM_GUARD_WDT_BARK_TIME_OFFSET 0x10u
#define SM8150_RAM_GUARD_WDT_BITE_TIME_OFFSET 0x14u
/* Enable bit BIT(0): drivers/watchdog/qcom-wdt.c:23 */
#define SM8150_RAM_GUARD_WDT_ENABLE 1u
#define SM8150_RAM_GUARD_WDT_DISABLE 0u
/* Reset/first-count write value 1: drivers/watchdog/qcom-wdt.c:80,99 */
#define SM8150_RAM_GUARD_WDT_RST_VALUE 1u
/* sleep_clk rate: arch/arm64/boot/dts/qcom/sm8150.dtsi:39-43 */
#define SM8150_RAM_GUARD_SLEEP_CLK_HZ 32764u
/* max_tick_count: drivers/watchdog/qcom-wdt.c:186-190 */
#define SM8150_RAM_GUARD_WDT_MAX_TICK_COUNT 0xfffffu
/* qcom-wdt.c:266 integer division max_tick_count / rate = 32 */
#define SM8150_RAM_GUARD_MAX_TIMEOUT_S \
    (SM8150_RAM_GUARD_WDT_MAX_TICK_COUNT / SM8150_RAM_GUARD_SLEEP_CLK_HZ)

enum sm8150_ram_guard_status {
    SM8150_RAM_GUARD_OK = 0,
    SM8150_RAM_GUARD_ERR_INVALID_ARGUMENT,
    SM8150_RAM_GUARD_ERR_POLICY,
    SM8150_RAM_GUARD_ERR_SPMI,
    SM8150_RAM_GUARD_ERR_DELAY,
    SM8150_RAM_GUARD_ERR_WDT_IO,
    SM8150_RAM_GUARD_ERR_BARRIER,
};

/*
 * Injected IO callbacks. All return 0 on success and non-zero on failure;
 * failures are propagated immediately without retrying.
 *   - spmi_read/spmi_write: 1-byte PMIC register access (USID + 16-bit
 *     address), e.g. backed by the SPMI PMIC arbiter transport.
 *   - write32: 32-bit MMIO write for the watchdog registers.
 *   - delay_us: wait within [min_us, max_us] microseconds, same semantics
 *     as the platform backend delay_us (glue may sleep the upper bound).
 *   - barrier: ensure posted MMIO writes reach the device (glue implements
 *     the ARM architecture barrier, e.g. dsb sy).
 */
struct sm8150_ram_guard_io {
    void *ctx;
    int (*spmi_read)(void *ctx, uint8_t usid, uint16_t addr, uint8_t *buf,
                     size_t len);
    int (*spmi_write)(void *ctx, uint8_t usid, uint16_t addr,
                      const uint8_t *data, size_t len);
    int (*write32)(void *ctx, uint64_t addr, uint32_t value);
    int (*delay_us)(void *ctx, uint32_t min_us, uint32_t max_us);
    int (*barrier)(void *ctx);
};

/* max_tick_count / sleep_clk rate = 32 seconds (0xFFFFF / 32764). */
uint32_t sm8150_ram_guard_max_timeout_s(void);

/* timeout_s * 32764 ticks; pure arithmetic, no range check. */
uint64_t sm8150_ram_guard_timeout_ticks(uint32_t timeout_s);

/*
 * Validate arguments (including wdt_base alignment and timeout range
 * 1..max) before any IO, execute the power-policy bootloader plan's
 * SET_PON_REASON and SET_PON_RESET_TYPE steps (skipping TRIGGER_PON_RESET),
 * then arm the watchdog (bark == bite == timeout_s * 32764 ticks). Any
 * failure disarms the watchdog (WDT_EN=0 + barrier) and returns the
 * corresponding non-zero status.
 */
enum sm8150_ram_guard_status
sm8150_ram_guard_arm(const struct sm8150_ram_guard_io *io, uint64_t wdt_base,
                     uint32_t timeout_s);

/* Validate arguments, then write WDT_EN=0 and call barrier. */
enum sm8150_ram_guard_status
sm8150_ram_guard_disarm(const struct sm8150_ram_guard_io *io,
                        uint64_t wdt_base);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_SM8150_RAM_GUARD_H */
