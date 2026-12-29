/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable SM8150/raphael PM8150B SMB5 charger and FG gen4 fuel-gauge core
 * (T-M2-08).
 *
 * Pure C11 logic: no MMIO, SPMI transport, I2C, locks, IOKit, allocation or
 * libc calls. Board facts (register addresses/offsets, bit positions, ICL
 * step/range/limits and conversion coefficients) live in
 * include/sm8150_charger_fg_facts.h mirrored from boards/raphael/board.toml
 * [power]; kernel glue supplies the SPMI byte read/write callbacks.
 *
 * Pinned sources (pins/linux-reference.toml):
 *   - Mainline Linux v6.12 has no qcom SMB5/FG gen4 driver, so the pinned
 *     raphael-dts vendor commit 59220a048d04516e7fe1dfc094507930166a1e60 is
 *     authoritative for the PM8150B register map and conversions:
 *       drivers/power/supply/qcom/smb5-reg.h:18-25,36-47,67-68,134-147,
 *         208-227,239-246,322;
 *       drivers/power/supply/qcom/smb5-lib.h:225,242-256;
 *       drivers/power/supply/qcom/smb5-lib.c:98-101,420-441,581-632,
 *         750-805,2153-2169,2718-2734,2903-2931,5022-5124;
 *       drivers/power/supply/qcom/qpnp-smb5.c:128-163,383-389,688-691;
 *       arch/arm64/boot/dts/qcom/pm8150b.dtsi:22-24,381-456;
 *       arch/arm64/boot/dts/qcom/xiaomi/overlay/raphael/raphael-sm8150.dtsi:
 *         21-38,40-116 (qcom,usb-icl-ua = 2800000 at line 42);
 *       drivers/power/supply/qcom/fg-reg.h:21-22,54-60,77-110,245-264;
 *       drivers/power/supply/qcom/fg-core.h:93-94;
 *       drivers/power/supply/qcom/fg-util.c:28,882-945,997-1080;
 *       drivers/power/supply/qcom/qpnp-fg-gen4.c:33-40,411-615,792-817,
 *         6650-6660,6698-6715.
 *
 * SMB5 behavior modeled (PM8150B parameters, qpnp-smb5.c:128-163):
 *   - Read USBIN plugin (USBIN_INT_RT_STS bit 4, smb5-lib.c:5022-5036),
 *     power-path USBIN/DCIN/suspend/valid-input flags and USB online
 *     (USE_USBIN && VALID_INPUT, smb5-lib.c:5114-5124), battery charger
 *     state (3-bit BATTERY_CHARGER_STATUS_1, smb5-lib.c:2718-2734 and
 *     charge type mapping smb5-lib.c:2903-2931), APSD charger type
 *     (smb5-lib.c:581-632) and configured/max/settled ICL in microamps
 *     (raw * 50000 + 0, qpnp-smb5.c:143-163, smb5-lib.c:420-441).
 *   - Minimal input policy only: map the detected APSD type to the pinned
 *     SDP/CDP/DCP/FLOAT/HVDCP limits (smb5-lib.h:242-256,225;
 *     smb5-lib.c:8621-8642) capped by the board qcom,usb-icl-ua value.
 *   - Writable surface is limited to USBIN_CURRENT_LIMIT_CFG (validated range
 *     and 50000 uA step), USBIN_CMD_IL suspend bit and CHARGING_ENABLE_CMD
 *     enable bit (full RMW/mask checks; all other registers/masks/bits are
 *     rejected without touching the backend).
 *
 * FG gen4 behavior modeled:
 *   - Read status bits (battery-missing, SOIC ready/empty, JEITA temp flags,
 *     battery info flags and GEN4 interrupt bits) and validate the
 *     battery-missing/temperature-available state;
 *   - Read MSOC shadow (BATT_SOC_FG_MONOTONIC_SOC + CP shadow, raw 0..255 ->
 *     0..100 %), VBATT (LSB/MSB + CP copy -> microvolts, ratio 122070/1000)
 *     and IBATT (LSB/MSB + CP copy -> signed microamps, ratio 488281/1000)
 *     using the pinned 5-attempt shadow compare loop (fg-util.c:28,882-945,
 *     997-1080);
 *   - Decode an FG SRAM battery-temperature raw word (10-bit signed, 0.25 C
 *     per LSB -> deci-degC, qpnp-fg-gen4.c:792-817); SRAM/IMA reads are left
 *     to the future kernel glue, so this is a pure conversion entry point.
 *
 * Deliberately not encoded (pending evidence / later tasks): charge curves,
 * JEITA/thermal thresholds and behavior, step charging, fuel-gauge battery
 * profile/calibration, QNOVO, VADC USBIN voltage/current conversions, FG IMA
 * SRAM access, PM8150B v1/v2 revision-specific SRAM/byte-order workarounds,
 * the vendor Xiaomi report_full smoothing branch, and any SPMI/MMIO/IRQ
 * kernel glue. Error returns leave output parameters untouched. No retries
 * exist except the pin-sourced 5-attempt FG shadow compare loops.
 */
#ifndef RAPHAEL_SM8150_CHARGER_FG_H
#define RAPHAEL_SM8150_CHARGER_FG_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/*
 * SPMI byte-access backend supplied by kernel glue. read/write return 0 on
 * success and nonzero on failure; the core propagates failures without
 * retrying and never calls write for read-only operations.
 */
struct sm8150_charger_fg_backend {
    void *ctx;
    int (*read)(void *ctx, uint8_t usid, uint16_t addr, uint8_t *buf,
                size_t len);
    int (*write)(void *ctx, uint8_t usid, uint16_t addr, const uint8_t *buf,
                 size_t len);
};

enum sm8150_charger_fg_status {
    SM8150_CHARGER_FG_OK = 0,
    SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT,
    SM8150_CHARGER_FG_ERR_TRANSPORT,
    SM8150_CHARGER_FG_ERR_NOT_ALLOWED,
    SM8150_CHARGER_FG_ERR_LIMIT,
    SM8150_CHARGER_FG_ERR_SHADOW_MISMATCH,
    SM8150_CHARGER_FG_ERR_BATTERY_MISSING,
    SM8150_CHARGER_FG_ERR_TEMP_UNAVAILABLE,
};

/* BATTERY_CHARGER_STATUS_1_REG low 3-bit state (smb5-reg.h:38-47). */
enum sm8150_charger_state {
    SM8150_CHARGER_STATE_INHIBIT = 0,
    SM8150_CHARGER_STATE_TRICKLE = 1,
    SM8150_CHARGER_STATE_PRE = 2,
    SM8150_CHARGER_STATE_FULLON = 3,
    SM8150_CHARGER_STATE_TAPER = 4,
    SM8150_CHARGER_STATE_TERMINATE = 5,
    SM8150_CHARGER_STATE_PAUSE = 6,
    SM8150_CHARGER_STATE_DISABLE = 7,
};

/* APSD charger classification (smb5-lib.c:532-632). */
enum sm8150_charger_type {
    SM8150_CHARGER_TYPE_UNKNOWN = 0,
    SM8150_CHARGER_TYPE_SDP,
    SM8150_CHARGER_TYPE_CDP,
    SM8150_CHARGER_TYPE_DCP,
    SM8150_CHARGER_TYPE_OCP,
    SM8150_CHARGER_TYPE_FLOAT,
    SM8150_CHARGER_TYPE_HVDCP2,
    SM8150_CHARGER_TYPE_HVDCP3,
};

struct sm8150_charger_status {
    bool usb_plugin;
    bool power_path_usb_suspend;
    bool power_path_use_usbin;
    bool power_path_use_dcin;
    bool power_path_valid_input;
    bool usb_online;
    enum sm8150_charger_state charge_state;
    enum sm8150_charger_type charger_type;
    bool apsd_done;
    uint8_t apsd_status;
    uint8_t apsd_result;
    uint32_t icl_cfg_ua;
    uint32_t icl_max_status_ua;
    uint32_t icl_settled_ua;
};

struct sm8150_fg_status {
    bool soc_ready;
    bool msoc_empty;
    bool temp_available;
    bool temp_delta;
    bool temp_too_cold;
    bool temp_cold;
    bool temp_hot;
    bool temp_too_hot;
    bool batt_rem_latch;
    bool batt_missing_hw;
    bool batt_missing_alg;
    bool batt_missing_cmp;
    bool fg_wd_reset;
    bool fg_crg_trm;
    bool bt_attn;
    bool wdog_expired;
    bool esr_delta;
    bool esr_pulse_pre;
    bool vbt_prd_delta;
    bool vbt_low;
    bool battery_missing;
};

/*
 * Read the PM8150B SMB5 status snapshot with eight single-byte SPMI reads at
 * the fixed addresses/order derived from the board facts: USBIN_INT_RT_STS,
 * POWER_PATH_STATUS, BATTERY_CHARGER_STATUS_1, USBIN_CURRENT_LIMIT_CFG,
 * ICL_MAX_STATUS, AICL_ICL_STATUS, APSD_STATUS, APSD_RESULT_STATUS.
 * No writes. On any failure *status is left untouched.
 */
enum sm8150_charger_fg_status sm8150_charger_read_status(
    const struct sm8150_charger_fg_backend *backend,
    struct sm8150_charger_status *status);

/*
 * Minimal input-current policy: translate the decoded APSD charger type into
 * a target ICL in microamps:
 *   SDP 500 mA, CDP 1500 mA, DCP/OCP 1600 mA, FLOAT 100 mA, HVDCP2 1500 mA,
 *   HVDCP3 2800 mA, UNKNOWN 100 mA; capped at board usb_icl_ua (2.8 A).
 * This is an input-limit selection only (no charge voltage/current curve,
 * JEITA/thermal or PD policy). On failure *icl_ua is untouched.
 */
enum sm8150_charger_fg_status sm8150_charger_policy_input_limit(
    const struct sm8150_charger_status *status, uint32_t *icl_ua);

/*
 * Strictly whitelisted masked write: only USBIN_CMD_IL bit USBIN_SUSPEND_BIT
 * (suspend/resume) and CHARGING_ENABLE_CMD bit CHARGING_ENABLE_CMD_BIT
 * (enable/disable) are writable, with mask equal to that single bit and value
 * either 0 or mask. All other registers/masks/values return ERR_NOT_ALLOWED
 * (or ERR_INVALID_ARGUMENT for a value outside mask) without backend access.
 * Performs regmap_update_bits-equivalent read-modify-write and skips the
 * write when the value does not change.
 */
enum sm8150_charger_fg_status sm8150_charger_write_masked(
    const struct sm8150_charger_fg_backend *backend, uint16_t reg,
    uint8_t mask, uint8_t value);

/*
 * Program USBIN_CURRENT_LIMIT_CFG from a microamp request. The request must
 * be within [smb5_icl_min_ua, smb5_icl_max_ua], aligned to smb5_icl_step_ua
 * (50000 uA) and not exceed the board usb_icl_ua cap (2800000 uA); otherwise
 * ERR_INVALID_ARGUMENT/ERR_LIMIT is returned without touching the backend.
 * The register write raw value is (icl_ua - min) / step (fits one byte).
 */
enum sm8150_charger_fg_status sm8150_charger_set_input_limit(
    const struct sm8150_charger_fg_backend *backend, uint32_t icl_ua);

/* Set/clear USBIN_CMD_IL.USBIN_SUSPEND_BIT through the whitelisted write. */
enum sm8150_charger_fg_status sm8150_charger_set_input_suspend(
    const struct sm8150_charger_fg_backend *backend, bool suspend);

/* Set/clear CHARGING_ENABLE_CMD.CHARGING_ENABLE_CMD_BIT (1 = enabled). */
enum sm8150_charger_fg_status sm8150_charger_set_charging_enable(
    const struct sm8150_charger_fg_backend *backend, bool enable);

/*
 * Read the FG gen4 status snapshot (six single-byte reads: BATT_SOC_INT_RT_STS,
 * BATT_INFO_BATT_TEMP_STS, BATT_INFO_SYS_BATT, BATT_INFO_FG_STS,
 * BATT_INFO_INT_RT_STS GEN4 bits, ADC_RR_INT_RT_STS battery-missing bit).
 * No writes. On failure *status is left untouched.
 */
enum sm8150_charger_fg_status sm8150_fg_read_status(
    const struct sm8150_charger_fg_backend *backend,
    struct sm8150_fg_status *status);

/*
 * Validate a status snapshot: any battery-missing indicator (ADC_RR bit or
 * SYS_BATT hardware/algorithm/compare missing bits) returns
 * ERR_BATTERY_MISSING, then a missing temperature-available flag returns
 * ERR_TEMP_UNAVAILABLE. Hot/cold/JEITA status flags are reported for policy
 * owners but are not threshold policies here.
 */
enum sm8150_charger_fg_status sm8150_fg_validate_status(
    const struct sm8150_fg_status *status);

/*
 * Read battery state of charge from the monotonic SOC shadow pair
 * (batt_soc_base + monotonic offset, two bytes: value and copy). The two
 * bytes must match within smb5/fg shadow_read_max_tries attempts (5);
 * otherwise ERR_SHADOW_MISMATCH. Raw 255 -> 100 %, raw 0 -> 0 %, otherwise
 * round_closest((raw - 1) * (100 - 2) / (255 - 2)) + 1 (fg-util.c:911-945).
 * Leaves both outputs untouched on failure.
 */
enum sm8150_charger_fg_status sm8150_fg_read_msoc(
    const struct sm8150_charger_fg_backend *backend, uint8_t *percent,
    uint8_t *raw_soc);

/*
 * Read battery voltage from BATT_INFO_VBATT_LSB (two little-endian bytes)
 * and its CP shadow pair, requiring five-attempt byte equality
 * (fg-util.c:1041-1081). Conversion: raw * 122070 / 1000 microvolts.
 * Register order follows the pinned v2.0+ fg-reg.h:245-264 layout; the
 * v1.1 swapped MSB/LSB layout is pending device revision evidence.
 */
enum sm8150_charger_fg_status sm8150_fg_read_voltage(
    const struct sm8150_charger_fg_backend *backend, uint32_t *microvolts);

/*
 * Read signed battery current from BATT_INFO_IBATT_LSB (two little-endian
 * bytes, sign bit 15) and its CP shadow pair with the same five-attempt
 * compare loop (fg-util.c:997-1039). Conversion: sign_extend(raw, 15) *
 * 488281 / 1000 microamps (truncating division).
 */
enum sm8150_charger_fg_status sm8150_fg_read_current(
    const struct sm8150_charger_fg_backend *backend, int32_t *microamps);

/*
 * Convert a 10-bit signed FG SRAM battery-temperature raw word to
 * deci-degC: sign_extend(raw, 9) * 100 / 40 (qpnp-fg-gen4.c:792-817).
 * Caller obtains the raw word from the FG SRAM/IMA path (not implemented).
 */
enum sm8150_charger_fg_status sm8150_fg_decode_batt_temp(
    uint16_t raw, int32_t *deci_celsius);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_SM8150_CHARGER_FG_H */
