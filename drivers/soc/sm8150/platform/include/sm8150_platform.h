/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal SM8150/raphael platform driver contract (T-M1-10).
 *
 * Scope: SPMI/PMIC register access, PON reset/spare-reason programming, RTC
 * seconds read/write and restart/poweroff/halt semantics. The portable core
 * executes power-policy plans (drivers/protocol/power-policy) and translates
 * them into the exact pinned Linux register operations; kernel glue supplies a
 * SPMI transport and (when available) a reset/poweroff trigger callback.
 *
 * All hardware facts below mirror boards/raphael/board.toml [power] and the
 * pinned mainline commit adc218676eef25575469234709c2d87185ca223a
 * (pins/linux-reference.toml):
 *   - PON registers/bitfields: drivers/input/misc/pm8941-pwrkey.c:39-45
 *     (PON_PS_HOLD_RST_CTL=0x5a, CTL2=0x5b, enable BIT(7), type mask 0x0f,
 *     warm=1/shutdown=4/hard=7), PON_REV2=0x01 at :21, revision 0 uses CTL
 *     and other revisions use CTL2 at :95-99, 100..1000 us sleep and notifier
 *     sequence at :95-145.
 *   - PON spare reason: drivers/power/reset/qcom-pon.c:15-18,37-40,88-95
 *     (PON_SOFT_RB_SPARE=0x8f, GEN2_REASON_SHIFT=1 for qcom,pm8998-pon,
 *     GENMASK(7, shift) read-modify-write).
 *   - PMIC/PON/RTC base addresses and SPMI USIDs: board.toml [power] sourced
 *     from arch/arm64/boot/dts/qcom/pm8150.dtsi:43-53,121-126 and the raphael
 *     DTS overlay overlay pm8150.dtsi:41-43,83-89 (0x100-byte blocks).
 *   - RTC register map and sequences: drivers/rtc/rtc-pm8xxx.c:23,25,27,
 *     121-150,188-237,429-437 (pm8941 regs, 4-byte little-endian seconds,
 *     carry re-read, alarm/RTC enable handling around writes).
 *   - SPMI extended commands/limits: include/linux/spmi.h:12,27-28 and
 *     drivers/spmi/spmi.c:185-194,262-271 (16-bit address, at most 8 bytes,
 *     SPMI_CMD_EXT_READL=0x38, SPMI_CMD_EXT_WRITEL=0x30). The Linux regmap
 *     SPMI split for addresses >0xff is documented in
 *     drivers/base/regmap/regmap-spmi.c:133-143,173-179 and
 *     drivers/mfd/qcom-spmi-pmic.c:246-251.
 *
 * Design boundaries:
 *   - The public SPMI read/write API is restricted to the explicit window
 *     table in src/sm8150_platform.c (PM8150 PON window read-only, RTC window
 *     read/write). PON writes are only reachable through the platform's own
 *     restart/halt/poweroff code; no other module can write PON/PS_HOLD
 *     through platform_spmi_write().
 *   - The reset/poweroff trigger is not implemented here because the pinned
 *     sources do not define the SoC reset/poweroff trigger path; the optional
 *     backend trigger callback is supplied by later boot/CPU integration.
 *     Without it, plan execution programs PON and returns
 *     PLATFORM_ERR_UNSUPPORTED at the trigger step.
 *   - No charging/fuel-gauge, clock/RPMh, CPU, storage or USB logic.
 */
#ifndef RAPHAEL_SM8150_PLATFORM_H
#define RAPHAEL_SM8150_PLATFORM_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* PM8150 SPMI identity and PON register window (board.toml [power]). */
#define PLATFORM_PM8150_USID 0u
#define PLATFORM_PON_BASE 0x800u
#define PLATFORM_PON_BLOCK_SIZE 0x100u

/* PON reset/spare-reason encodings (pm8941-pwrkey.c, qcom-pon.c). */
#define PLATFORM_PON_REV2_OFFSET 0x01u
#define PLATFORM_PON_SPARE_OFFSET 0x8fu
#define PLATFORM_PON_SPARE_TOP_BIT 7u
#define PLATFORM_PON_SPARE_REASON_SHIFT 1u
#define PLATFORM_PON_RESET_CTL_OFFSET 0x5au
#define PLATFORM_PON_RESET_CTL2_OFFSET 0x5bu
#define PLATFORM_PON_RESET_ENABLE_BIT 7u
#define PLATFORM_PON_RESET_TYPE_MASK 0x0fu
#define PLATFORM_PON_RESET_TYPE_WARM 1u
#define PLATFORM_PON_RESET_TYPE_SHUTDOWN 4u
#define PLATFORM_PON_RESET_TYPE_HARD 7u
#define PLATFORM_PON_ENABLE_DELAY_MIN_US 100u
#define PLATFORM_PON_ENABLE_DELAY_MAX_US 1000u

/* PM8150 RTC register window and fields (board.toml [power], rtc-pm8xxx.c). */
#define PLATFORM_RTC_BASE 0x6000u
#define PLATFORM_RTC_ALARM_BASE 0x6100u
#define PLATFORM_RTC_BLOCK_SIZE 0x100u
#define PLATFORM_RTC_CTRL_OFFSET 0x46u
#define PLATFORM_RTC_WRITE_OFFSET 0x40u
#define PLATFORM_RTC_READ_OFFSET 0x48u
#define PLATFORM_RTC_ALARM_CTRL_OFFSET 0x46u
#define PLATFORM_RTC_ENABLE_BIT 7u
#define PLATFORM_RTC_ALARM_ENABLE_BIT 7u
#define PLATFORM_RTC_TIME_REG_BYTES 4u

/* SPMI protocol constants (pinned include/linux/spmi.h:12,27-28, spmi.c). */
#define PLATFORM_SPMI_MAX_SLAVE_ID 16u
#define PLATFORM_SPMI_CMD_EXT_WRITEL 0x30u
#define PLATFORM_SPMI_CMD_EXT_READL 0x38u
#define PLATFORM_SPMI_MAX_EXT_LEN 8u

enum platform_status {
    PLATFORM_OK = 0,
    PLATFORM_ERR_INVALID_ARGUMENT,
    PLATFORM_ERR_NOT_INITIALIZED,
    PLATFORM_ERR_UNKNOWN_MODE,
    PLATFORM_ERR_NOT_ALLOWED,
    PLATFORM_ERR_TRANSPORT,
    PLATFORM_ERR_TRIGGER,
    PLATFORM_ERR_UNSUPPORTED,
};

/*
 * Backend hooks supplied by kernel glue. All callbacks return 0 on success and
 * nonzero on failure; failures are propagated without retrying.
 */
struct platform_backend {
    void *ctx;
    /* SPMI extended register read/write (opcode is PLATFORM_SPMI_CMD_EXT_*). */
    int (*read)(void *ctx, uint8_t opcode, uint8_t usid, uint16_t addr,
                uint8_t *buf, size_t len);
    int (*write)(void *ctx, uint8_t opcode, uint8_t usid, uint16_t addr,
                 const uint8_t *buf, size_t len);
    /* Wait range in microseconds for the PON PS_HOLD enable write spacing. */
    int (*delay_us)(void *ctx, uint32_t min_us, uint32_t max_us);
    /*
     * Optional reset/poweroff trigger. poweroff=true is requested for the
     * semantic shutdown reset type; false for hard reset/restart.
     */
    int (*trigger)(void *ctx, bool poweroff);
};

/*
 * Bind the backend, probe the PON revision (PON_REV2 at PON base+0x01) and
 * enable the RTC if disabled (rtc-pm8xxx.c:401-407,500-502). Requires
 * non-NULL read/write/delay_us callbacks; trigger is optional. On failure the
 * platform stays uninitialized. Boot-time single-threaded use; not reentrant.
 */
enum platform_status platform_init(const struct platform_backend *backend);

/*
 * Whitelisted SPMI read/write (16-bit extended register commands, length
 * 1..8). Allowed windows: PM8150 PON block (read-only) and RTC block
 * (read/write). Any other target or a PON write returns PLATFORM_ERR_NOT_ALLOWED
 * without calling the backend.
 */
enum platform_status platform_spmi_read(uint8_t usid, uint16_t addr,
                                        uint8_t *buf, size_t len);
enum platform_status platform_spmi_write(uint8_t usid, uint16_t addr,
                                         const uint8_t *buf, size_t len);

/*
 * Semantic restart/poweroff/halt entry points. They parse/select a
 * power-policy plan and execute its steps in order:
 *   - platform_reboot("normal"|"bootloader"|"recovery") builds the restart
 *     plan; "bootloader"/"recovery" program the PON spare reason first.
 *   - platform_halt()/platform_poweroff() build the halt plan (primary
 *     shutdown + fallback hard reset). Execution stops after a trigger
 *     callback succeeds; a failed primary trigger advances to the fallback.
 * Invalid mode names do not touch the bus. Returns PLATFORM_ERR_UNSUPPORTED
 * when the plan reaches a trigger step without a backend trigger callback.
 */
enum platform_status platform_reboot(const char *mode);
enum platform_status platform_poweroff(void);
enum platform_status platform_halt(void);

/*
 * RTC seconds (uint32_t little-endian hardware counter). rtc_get performs the
 * pinned carry re-read (rtc-pm8xxx.c:121-150); rtc_set executes the pinned
 * alarm/RTC disable, byte-order write and restore sequence
 * (rtc-pm8xxx.c:188-237). *seconds is left untouched on get failure.
 */
enum platform_status platform_rtc_get(uint32_t *seconds);
enum platform_status platform_rtc_set(uint32_t seconds);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_SM8150_PLATFORM_H */
