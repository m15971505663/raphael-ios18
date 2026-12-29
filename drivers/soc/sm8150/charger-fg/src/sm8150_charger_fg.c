/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable PM8150B SMB5 charger and FG gen4 fuel-gauge core (T-M2-08).
 *
 * Sources, units and deliberate omissions are documented in
 * include/sm8150_charger_fg.h and README.md. This translation unit is pure
 * C11: no MMIO, SPMI transport, IOKit, allocation or libc calls.
 */
#include "sm8150_charger_fg.h"
#include "sm8150_charger_fg_facts.h"

__attribute__((used)) const char raphael_sm8150_charger_fg_marker[] =
    "raphael-ios18-sm8150-charger-fg-module";

#define PM8150B_USID \
    ((uint8_t)SM8150_CHARGER_FG_FACT_CHARGER_SPMI_USID)

static uint8_t bit_mask(unsigned int bit)
{
    return (uint8_t)(1u << bit);
}

static enum sm8150_charger_fg_status pmic_read_u8(
    const struct sm8150_charger_fg_backend *backend, uint16_t addr,
    uint8_t *value)
{
    if (backend->read(backend->ctx, PM8150B_USID, addr, value, 1u) != 0) {
        return SM8150_CHARGER_FG_ERR_TRANSPORT;
    }
    return SM8150_CHARGER_FG_OK;
}

static enum sm8150_charger_fg_status pmic_update_bits(
    const struct sm8150_charger_fg_backend *backend, uint16_t addr,
    uint8_t mask, uint8_t value)
{
    uint8_t old_value;
    uint8_t new_value;

    if (backend->read(backend->ctx, PM8150B_USID, addr, &old_value, 1u) != 0) {
        return SM8150_CHARGER_FG_ERR_TRANSPORT;
    }
    new_value = (uint8_t)((old_value & (uint8_t)~mask) | (value & mask));
    if (new_value == old_value) {
        return SM8150_CHARGER_FG_OK;
    }
    if (backend->write(backend->ctx, PM8150B_USID, addr, &new_value, 1u) != 0) {
        return SM8150_CHARGER_FG_ERR_TRANSPORT;
    }
    return SM8150_CHARGER_FG_OK;
}

/*
 * APSD result/type mapping follows smblib_get_apsd_result()
 * (smb5-lib.c:581-632) for the non-NABU SM8150 build: the result bits must
 * match the exact table entry, then QC_CHARGER_BIT selects HVDCP2 unless the
 * result is HVDCP3.
 */
static enum sm8150_charger_type charger_type_from_apsd(uint8_t apsd_status,
                                                       uint8_t apsd_result)
{
    uint8_t done_mask = bit_mask(SM8150_CHARGER_FG_FACT_SMB5_APSD_DTC_DONE_BIT);
    uint8_t qc_charger_mask =
        bit_mask(SM8150_CHARGER_FG_FACT_SMB5_APSD_QC_CHARGER_BIT);
    uint8_t sdp = (uint8_t)SM8150_CHARGER_FG_FACT_SMB5_APSD_SDP_BIT;
    uint8_t ocp = (uint8_t)SM8150_CHARGER_FG_FACT_SMB5_APSD_OCP_BIT;
    uint8_t cdp = (uint8_t)SM8150_CHARGER_FG_FACT_SMB5_APSD_CDP_BIT;
    uint8_t dcp = (uint8_t)SM8150_CHARGER_FG_FACT_SMB5_APSD_DCP_BIT;
    uint8_t floating = (uint8_t)SM8150_CHARGER_FG_FACT_SMB5_APSD_FLOAT_BIT;
    uint8_t qc2 = (uint8_t)SM8150_CHARGER_FG_FACT_SMB5_APSD_QC2_BIT;
    uint8_t qc3 = (uint8_t)SM8150_CHARGER_FG_FACT_SMB5_APSD_QC3_BIT;
    uint8_t mask = (uint8_t)SM8150_CHARGER_FG_FACT_SMB5_APSD_RESULT_MASK;
    uint8_t bits = (uint8_t)(apsd_result & mask);
    enum sm8150_charger_type type = SM8150_CHARGER_TYPE_UNKNOWN;

    if ((apsd_status & done_mask) == 0u) {
        return SM8150_CHARGER_TYPE_UNKNOWN;
    }
    if (bits == (uint8_t)(dcp | qc2)) {
        type = SM8150_CHARGER_TYPE_HVDCP2;
    } else if (bits == (uint8_t)(dcp | qc3)) {
        type = SM8150_CHARGER_TYPE_HVDCP3;
    } else if (bits == sdp) {
        type = SM8150_CHARGER_TYPE_SDP;
    } else if (bits == cdp) {
        type = SM8150_CHARGER_TYPE_CDP;
    } else if (bits == dcp) {
        type = SM8150_CHARGER_TYPE_DCP;
    } else if (bits == ocp) {
        type = SM8150_CHARGER_TYPE_OCP;
    } else if (bits == floating) {
        type = SM8150_CHARGER_TYPE_FLOAT;
    }
    if ((apsd_status & qc_charger_mask) != 0u &&
        type != SM8150_CHARGER_TYPE_HVDCP3) {
        type = SM8150_CHARGER_TYPE_HVDCP2;
    }
    return type;
}

enum sm8150_charger_fg_status sm8150_charger_read_status(
    const struct sm8150_charger_fg_backend *backend,
    struct sm8150_charger_status *status)
{
    struct sm8150_charger_status result;
    uint8_t usbin_rt_sts;
    uint8_t power_path_status;
    uint8_t charge_status1;
    uint8_t icl_cfg;
    uint8_t icl_max_status;
    uint8_t aicl_icl_status;
    uint8_t apsd_status;
    uint8_t apsd_result;
    enum sm8150_charger_fg_status rc;

    if (backend == NULL || backend->read == NULL || status == NULL) {
        return SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT;
    }

    rc = pmic_read_u8(
        backend,
        (uint16_t)(SM8150_CHARGER_FG_FACT_SMB5_USBIN_BASE +
                   SM8150_CHARGER_FG_FACT_SMB5_INT_RT_STS_OFFSET),
        &usbin_rt_sts);
    if (rc != SM8150_CHARGER_FG_OK) {
        return rc;
    }
    rc = pmic_read_u8(
        backend,
        (uint16_t)(SM8150_CHARGER_FG_FACT_SMB5_DCDC_BASE +
                   SM8150_CHARGER_FG_FACT_SMB5_POWER_PATH_STATUS_OFFSET),
        &power_path_status);
    if (rc != SM8150_CHARGER_FG_OK) {
        return rc;
    }
    rc = pmic_read_u8(
        backend,
        (uint16_t)(SM8150_CHARGER_FG_FACT_SMB5_CHGR_BASE +
                   SM8150_CHARGER_FG_FACT_SMB5_BATT_CHARGER_STATUS_1_OFFSET),
        &charge_status1);
    if (rc != SM8150_CHARGER_FG_OK) {
        return rc;
    }
    rc = pmic_read_u8(
        backend,
        (uint16_t)(SM8150_CHARGER_FG_FACT_SMB5_USBIN_BASE +
                   SM8150_CHARGER_FG_FACT_SMB5_USBIN_CURRENT_LIMIT_CFG_OFFSET),
        &icl_cfg);
    if (rc != SM8150_CHARGER_FG_OK) {
        return rc;
    }
    rc = pmic_read_u8(
        backend,
        (uint16_t)(SM8150_CHARGER_FG_FACT_SMB5_DCDC_BASE +
                   SM8150_CHARGER_FG_FACT_SMB5_ICL_MAX_STATUS_OFFSET),
        &icl_max_status);
    if (rc != SM8150_CHARGER_FG_OK) {
        return rc;
    }
    rc = pmic_read_u8(
        backend,
        (uint16_t)(SM8150_CHARGER_FG_FACT_SMB5_DCDC_BASE +
                   SM8150_CHARGER_FG_FACT_SMB5_AICL_ICL_STATUS_OFFSET),
        &aicl_icl_status);
    if (rc != SM8150_CHARGER_FG_OK) {
        return rc;
    }
    rc = pmic_read_u8(
        backend,
        (uint16_t)(SM8150_CHARGER_FG_FACT_SMB5_USBIN_BASE +
                   SM8150_CHARGER_FG_FACT_SMB5_APSD_STATUS_OFFSET),
        &apsd_status);
    if (rc != SM8150_CHARGER_FG_OK) {
        return rc;
    }
    rc = pmic_read_u8(
        backend,
        (uint16_t)(SM8150_CHARGER_FG_FACT_SMB5_USBIN_BASE +
                   SM8150_CHARGER_FG_FACT_SMB5_APSD_RESULT_OFFSET),
        &apsd_result);
    if (rc != SM8150_CHARGER_FG_OK) {
        return rc;
    }

    result.usb_plugin =
        (usbin_rt_sts &
         bit_mask(SM8150_CHARGER_FG_FACT_SMB5_USBIN_PLUGIN_RT_STS_BIT)) != 0u;
    result.power_path_usb_suspend =
        (power_path_status &
         bit_mask(SM8150_CHARGER_FG_FACT_SMB5_POWER_PATH_USBIN_SUSPEND_BIT)) !=
        0u;
    result.power_path_use_usbin =
        (power_path_status &
         bit_mask(SM8150_CHARGER_FG_FACT_SMB5_POWER_PATH_USE_USBIN_BIT)) != 0u;
    result.power_path_use_dcin =
        (power_path_status &
         bit_mask(SM8150_CHARGER_FG_FACT_SMB5_POWER_PATH_USE_DCIN_BIT)) != 0u;
    result.power_path_valid_input =
        (power_path_status &
         bit_mask(SM8150_CHARGER_FG_FACT_SMB5_POWER_PATH_VALID_INPUT_BIT)) != 0u;
    result.usb_online = result.power_path_use_usbin &&
                        result.power_path_valid_input;
    result.charge_state = (enum sm8150_charger_state)(
        charge_status1 &
        (uint8_t)SM8150_CHARGER_FG_FACT_SMB5_BATT_CHARGER_STATUS_MASK);
    result.icl_cfg_ua =
        (uint32_t)icl_cfg *
            SM8150_CHARGER_FG_FACT_SMB5_ICL_STEP_UA +
        SM8150_CHARGER_FG_FACT_SMB5_ICL_MIN_UA;
    result.icl_max_status_ua =
        (uint32_t)icl_max_status *
            SM8150_CHARGER_FG_FACT_SMB5_ICL_STEP_UA +
        SM8150_CHARGER_FG_FACT_SMB5_ICL_MIN_UA;
    result.icl_settled_ua =
        (uint32_t)aicl_icl_status *
            SM8150_CHARGER_FG_FACT_SMB5_ICL_STEP_UA +
        SM8150_CHARGER_FG_FACT_SMB5_ICL_MIN_UA;
    result.apsd_status = apsd_status;
    result.apsd_result = apsd_result;
    result.apsd_done =
        (apsd_status &
         bit_mask(SM8150_CHARGER_FG_FACT_SMB5_APSD_DTC_DONE_BIT)) != 0u;
    result.charger_type = charger_type_from_apsd(apsd_status, apsd_result);

    *status = result;
    return SM8150_CHARGER_FG_OK;
}

enum sm8150_charger_fg_status sm8150_charger_policy_input_limit(
    const struct sm8150_charger_status *status, uint32_t *icl_ua)
{
    uint32_t target_ua;
    uint32_t cap_ua = SM8150_CHARGER_FG_FACT_USB_ICL_UA;

    if (status == NULL || icl_ua == NULL) {
        return SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT;
    }
    switch (status->charger_type) {
    case SM8150_CHARGER_TYPE_SDP:
        target_ua = SM8150_CHARGER_FG_FACT_SMB5_SDP_UA;
        break;
    case SM8150_CHARGER_TYPE_CDP:
        target_ua = SM8150_CHARGER_FG_FACT_SMB5_CDP_UA;
        break;
    case SM8150_CHARGER_TYPE_DCP:
    case SM8150_CHARGER_TYPE_OCP:
        target_ua = SM8150_CHARGER_FG_FACT_SMB5_DCP_UA;
        break;
    case SM8150_CHARGER_TYPE_FLOAT:
        target_ua = SM8150_CHARGER_FG_FACT_SMB5_SDP_100MA_UA;
        break;
    case SM8150_CHARGER_TYPE_HVDCP2:
        target_ua = SM8150_CHARGER_FG_FACT_SMB5_HVDCP2_UA;
        break;
    case SM8150_CHARGER_TYPE_HVDCP3:
        target_ua = SM8150_CHARGER_FG_FACT_SMB5_HVDCP_UA;
        break;
    case SM8150_CHARGER_TYPE_UNKNOWN:
        target_ua = SM8150_CHARGER_FG_FACT_SMB5_SDP_100MA_UA;
        break;
    default:
        return SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT;
    }
    if (target_ua > cap_ua) {
        target_ua = cap_ua;
    }
    *icl_ua = target_ua;
    return SM8150_CHARGER_FG_OK;
}

static bool charger_write_allowed(uint16_t reg, uint8_t mask)
{
    if (reg ==
            (uint16_t)(SM8150_CHARGER_FG_FACT_SMB5_USBIN_BASE +
                       SM8150_CHARGER_FG_FACT_SMB5_USBIN_CMD_IL_OFFSET) &&
        mask ==
            bit_mask(SM8150_CHARGER_FG_FACT_SMB5_USBIN_SUSPEND_BIT)) {
        return true;
    }
    if (reg ==
            (uint16_t)(SM8150_CHARGER_FG_FACT_SMB5_CHGR_BASE +
                       SM8150_CHARGER_FG_FACT_SMB5_CHARGING_ENABLE_CMD_OFFSET) &&
        mask ==
            bit_mask(SM8150_CHARGER_FG_FACT_SMB5_CHARGING_ENABLE_CMD_BIT)) {
        return true;
    }
    return false;
}

enum sm8150_charger_fg_status sm8150_charger_write_masked(
    const struct sm8150_charger_fg_backend *backend, uint16_t reg,
    uint8_t mask, uint8_t value)
{
    if (backend == NULL || backend->read == NULL || backend->write == NULL ||
        mask == 0u) {
        return SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT;
    }
    if ((value & (uint8_t)~mask) != 0u) {
        return SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT;
    }
    if (!charger_write_allowed(reg, mask)) {
        return SM8150_CHARGER_FG_ERR_NOT_ALLOWED;
    }
    return pmic_update_bits(backend, reg, mask, value);
}

enum sm8150_charger_fg_status sm8150_charger_set_input_limit(
    const struct sm8150_charger_fg_backend *backend, uint32_t icl_ua)
{
    uint32_t min_ua = SM8150_CHARGER_FG_FACT_SMB5_ICL_MIN_UA;
    uint32_t max_ua = SM8150_CHARGER_FG_FACT_SMB5_ICL_MAX_UA;
    uint32_t step_ua = SM8150_CHARGER_FG_FACT_SMB5_ICL_STEP_UA;
    uint32_t cap_ua = SM8150_CHARGER_FG_FACT_USB_ICL_UA;
    uint32_t raw;
    uint8_t raw_u8;

    if (backend == NULL || backend->write == NULL) {
        return SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT;
    }
    if (icl_ua < min_ua || icl_ua > max_ua) {
        return SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT;
    }
    if (step_ua == 0u || ((icl_ua - min_ua) % step_ua) != 0u) {
        return SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT;
    }
    if (icl_ua > cap_ua) {
        return SM8150_CHARGER_FG_ERR_LIMIT;
    }
    raw = (icl_ua - min_ua) / step_ua;
    if (raw > 0xFFu) {
        return SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT;
    }
    raw_u8 = (uint8_t)raw;
    if (backend->write(
            backend->ctx, PM8150B_USID,
            (uint16_t)(SM8150_CHARGER_FG_FACT_SMB5_USBIN_BASE +
                       SM8150_CHARGER_FG_FACT_SMB5_USBIN_CURRENT_LIMIT_CFG_OFFSET),
            &raw_u8, 1u) != 0) {
        return SM8150_CHARGER_FG_ERR_TRANSPORT;
    }
    return SM8150_CHARGER_FG_OK;
}

enum sm8150_charger_fg_status sm8150_charger_set_input_suspend(
    const struct sm8150_charger_fg_backend *backend, bool suspend)
{
    uint8_t mask = bit_mask(SM8150_CHARGER_FG_FACT_SMB5_USBIN_SUSPEND_BIT);

    if (backend == NULL) {
        return SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT;
    }
    return sm8150_charger_write_masked(
        backend,
        (uint16_t)(SM8150_CHARGER_FG_FACT_SMB5_USBIN_BASE +
                   SM8150_CHARGER_FG_FACT_SMB5_USBIN_CMD_IL_OFFSET),
        mask, suspend ? mask : 0u);
}

enum sm8150_charger_fg_status sm8150_charger_set_charging_enable(
    const struct sm8150_charger_fg_backend *backend, bool enable)
{
    uint8_t mask =
        bit_mask(SM8150_CHARGER_FG_FACT_SMB5_CHARGING_ENABLE_CMD_BIT);

    if (backend == NULL) {
        return SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT;
    }
    return sm8150_charger_write_masked(
        backend,
        (uint16_t)(SM8150_CHARGER_FG_FACT_SMB5_CHGR_BASE +
                   SM8150_CHARGER_FG_FACT_SMB5_CHARGING_ENABLE_CMD_OFFSET),
        mask, enable ? mask : 0u);
}

enum sm8150_charger_fg_status sm8150_fg_read_status(
    const struct sm8150_charger_fg_backend *backend,
    struct sm8150_fg_status *status)
{
    struct sm8150_fg_status result;
    uint8_t soc_int_rt_sts;
    uint8_t batt_temp_sts;
    uint8_t sys_batt;
    uint8_t fg_sts;
    uint8_t batt_int_rt_sts;
    uint8_t rradc_int_rt_sts;
    enum sm8150_charger_fg_status rc;

    if (backend == NULL || backend->read == NULL || status == NULL) {
        return SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT;
    }

    rc = pmic_read_u8(
        backend,
        (uint16_t)(SM8150_CHARGER_FG_FACT_FG_BATT_SOC_BASE +
                   SM8150_CHARGER_FG_FACT_FG_BATT_SOC_INT_RT_STS_OFFSET),
        &soc_int_rt_sts);
    if (rc != SM8150_CHARGER_FG_OK) {
        return rc;
    }
    rc = pmic_read_u8(
        backend,
        (uint16_t)(SM8150_CHARGER_FG_FACT_FG_BATT_INFO_BASE +
                   SM8150_CHARGER_FG_FACT_FG_BATT_TEMP_STS_OFFSET),
        &batt_temp_sts);
    if (rc != SM8150_CHARGER_FG_OK) {
        return rc;
    }
    rc = pmic_read_u8(
        backend,
        (uint16_t)(SM8150_CHARGER_FG_FACT_FG_BATT_INFO_BASE +
                   SM8150_CHARGER_FG_FACT_FG_SYS_BATT_OFFSET),
        &sys_batt);
    if (rc != SM8150_CHARGER_FG_OK) {
        return rc;
    }
    rc = pmic_read_u8(
        backend,
        (uint16_t)(SM8150_CHARGER_FG_FACT_FG_BATT_INFO_BASE +
                   SM8150_CHARGER_FG_FACT_FG_FG_STS_OFFSET),
        &fg_sts);
    if (rc != SM8150_CHARGER_FG_OK) {
        return rc;
    }
    rc = pmic_read_u8(
        backend,
        (uint16_t)(SM8150_CHARGER_FG_FACT_FG_BATT_INFO_BASE +
                   SM8150_CHARGER_FG_FACT_FG_INT_RT_STS_OFFSET),
        &batt_int_rt_sts);
    if (rc != SM8150_CHARGER_FG_OK) {
        return rc;
    }
    rc = pmic_read_u8(
        backend,
        (uint16_t)(SM8150_CHARGER_FG_FACT_FG_RRADC_BASE +
                   SM8150_CHARGER_FG_FACT_FG_RRADC_INT_RT_STS_OFFSET),
        &rradc_int_rt_sts);
    if (rc != SM8150_CHARGER_FG_OK) {
        return rc;
    }

    result.soc_ready =
        (soc_int_rt_sts & bit_mask(SM8150_CHARGER_FG_FACT_FG_SOC_READY_BIT)) !=
        0u;
    result.msoc_empty =
        (soc_int_rt_sts & bit_mask(SM8150_CHARGER_FG_FACT_FG_MSOC_EMPTY_BIT)) !=
        0u;
    result.temp_too_hot =
        (batt_temp_sts &
         bit_mask(SM8150_CHARGER_FG_FACT_FG_BATT_TEMP_TOO_HOT_BIT)) != 0u;
    result.temp_hot =
        (batt_temp_sts &
         bit_mask(SM8150_CHARGER_FG_FACT_FG_BATT_TEMP_HOT_BIT)) != 0u;
    result.temp_cold =
        (batt_temp_sts &
         bit_mask(SM8150_CHARGER_FG_FACT_FG_BATT_TEMP_COLD_BIT)) != 0u;
    result.temp_too_cold =
        (batt_temp_sts &
         bit_mask(SM8150_CHARGER_FG_FACT_FG_BATT_TEMP_TOO_COLD_BIT)) != 0u;
    result.temp_delta =
        (batt_temp_sts &
         bit_mask(SM8150_CHARGER_FG_FACT_FG_BATT_TEMP_DELTA_BIT)) != 0u;
    result.temp_available =
        (batt_temp_sts &
         bit_mask(SM8150_CHARGER_FG_FACT_FG_BATT_TEMP_AVAIL_BIT)) != 0u;
    result.batt_rem_latch =
        (sys_batt &
         bit_mask(SM8150_CHARGER_FG_FACT_FG_BATT_REM_LATCH_BIT)) != 0u;
    result.batt_missing_hw =
        (sys_batt &
         bit_mask(SM8150_CHARGER_FG_FACT_FG_BATT_MISSING_HW_BIT)) != 0u;
    result.batt_missing_alg =
        (sys_batt &
         bit_mask(SM8150_CHARGER_FG_FACT_FG_BATT_MISSING_ALG_BIT)) != 0u;
    result.batt_missing_cmp =
        (sys_batt &
         bit_mask(SM8150_CHARGER_FG_FACT_FG_BATT_MISSING_CMP_BIT)) != 0u;
    result.fg_wd_reset =
        (fg_sts & bit_mask(SM8150_CHARGER_FG_FACT_FG_WD_RESET_BIT)) != 0u;
    result.fg_crg_trm =
        (fg_sts & bit_mask(SM8150_CHARGER_FG_FACT_FG_CRG_TRM_BIT)) != 0u;
    result.bt_attn =
        (batt_int_rt_sts &
         bit_mask(SM8150_CHARGER_FG_FACT_FG_GEN4_BT_ATTN_BIT)) != 0u;
    result.wdog_expired =
        (batt_int_rt_sts &
         bit_mask(SM8150_CHARGER_FG_FACT_FG_GEN4_WDOG_EXP_BIT)) != 0u;
    result.esr_delta =
        (batt_int_rt_sts &
         bit_mask(SM8150_CHARGER_FG_FACT_FG_GEN4_ESR_DELTA_BIT)) != 0u;
    result.esr_pulse_pre =
        (batt_int_rt_sts &
         bit_mask(SM8150_CHARGER_FG_FACT_FG_GEN4_ESR_PULSE_PRE_BIT)) != 0u;
    result.vbt_prd_delta =
        (batt_int_rt_sts &
         bit_mask(SM8150_CHARGER_FG_FACT_FG_GEN4_VBT_PRD_DELTA_BIT)) != 0u;
    result.vbt_low =
        (batt_int_rt_sts &
         bit_mask(SM8150_CHARGER_FG_FACT_FG_GEN4_VBT_LOW_BIT)) != 0u;
    result.battery_missing =
        (rradc_int_rt_sts &
         bit_mask(SM8150_CHARGER_FG_FACT_FG_RRADC_BT_MISS_BIT)) != 0u;

    *status = result;
    return SM8150_CHARGER_FG_OK;
}

enum sm8150_charger_fg_status sm8150_fg_validate_status(
    const struct sm8150_fg_status *status)
{
    if (status == NULL) {
        return SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT;
    }
    if (status->battery_missing || status->batt_missing_hw ||
        status->batt_missing_alg || status->batt_missing_cmp) {
        return SM8150_CHARGER_FG_ERR_BATTERY_MISSING;
    }
    if (!status->temp_available) {
        return SM8150_CHARGER_FG_ERR_TEMP_UNAVAILABLE;
    }
    return SM8150_CHARGER_FG_OK;
}

static uint32_t div_round_closest_u32(uint32_t numerator, uint32_t denominator)
{
    return (numerator + denominator / 2u) / denominator;
}

enum sm8150_charger_fg_status sm8150_fg_read_msoc(
    const struct sm8150_charger_fg_backend *backend, uint8_t *percent,
    uint8_t *raw_soc)
{
    uint8_t shadow[2];
    unsigned int tries;
    unsigned int max_tries = SM8150_CHARGER_FG_FACT_FG_SHADOW_READ_MAX_TRIES;
    uint32_t full_capacity = SM8150_CHARGER_FG_FACT_FG_FULL_CAPACITY_PCT;
    uint32_t full_raw = SM8150_CHARGER_FG_FACT_FG_FULL_SOC_RAW;
    uint8_t raw;
    uint32_t scaled;

    if (backend == NULL || backend->read == NULL || percent == NULL ||
        raw_soc == NULL) {
        return SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT;
    }
    for (tries = 0u; tries < max_tries; tries++) {
        if (backend->read(
                backend->ctx, PM8150B_USID,
                (uint16_t)(SM8150_CHARGER_FG_FACT_FG_BATT_SOC_BASE +
                           SM8150_CHARGER_FG_FACT_FG_MONOTONIC_SOC_OFFSET),
                shadow, 2u) != 0) {
            return SM8150_CHARGER_FG_ERR_TRANSPORT;
        }
        if (shadow[0] == shadow[1]) {
            break;
        }
    }
    if (tries == max_tries) {
        return SM8150_CHARGER_FG_ERR_SHADOW_MISMATCH;
    }
    raw = shadow[0];
    if (raw == (uint8_t)full_raw) {
        scaled = full_capacity;
    } else if (raw == 0u) {
        scaled = 0u;
    } else {
        scaled = div_round_closest_u32(
                     (uint32_t)(raw - 1u) * (full_capacity - 2u),
                     full_raw - 2u) +
                 1u;
    }
    *percent = (uint8_t)scaled;
    *raw_soc = raw;
    return SM8150_CHARGER_FG_OK;
}

static enum sm8150_charger_fg_status fg_read_shadow_u16(
    const struct sm8150_charger_fg_backend *backend, uint16_t base,
    uint16_t offset, uint16_t cp_offset, uint16_t *value)
{
    uint8_t buf[2];
    uint8_t cp[2];
    unsigned int tries;
    unsigned int max_tries = SM8150_CHARGER_FG_FACT_FG_SHADOW_READ_MAX_TRIES;

    for (tries = 0u; tries < max_tries; tries++) {
        if (backend->read(backend->ctx, PM8150B_USID,
                          (uint16_t)(base + offset), buf, 2u) != 0) {
            return SM8150_CHARGER_FG_ERR_TRANSPORT;
        }
        if (backend->read(backend->ctx, PM8150B_USID,
                          (uint16_t)(base + cp_offset), cp, 2u) != 0) {
            return SM8150_CHARGER_FG_ERR_TRANSPORT;
        }
        if (buf[0] == cp[0] && buf[1] == cp[1]) {
            *value = (uint16_t)((uint16_t)buf[0] |
                                ((uint16_t)buf[1] << 8));
            return SM8150_CHARGER_FG_OK;
        }
    }
    return SM8150_CHARGER_FG_ERR_SHADOW_MISMATCH;
}

enum sm8150_charger_fg_status sm8150_fg_read_voltage(
    const struct sm8150_charger_fg_backend *backend, uint32_t *microvolts)
{
    uint16_t raw;
    uint64_t value;
    enum sm8150_charger_fg_status rc;

    if (backend == NULL || backend->read == NULL || microvolts == NULL) {
        return SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT;
    }
    rc = fg_read_shadow_u16(
        backend, (uint16_t)SM8150_CHARGER_FG_FACT_FG_BATT_INFO_BASE,
        (uint16_t)SM8150_CHARGER_FG_FACT_FG_VBATT_LSB_OFFSET,
        (uint16_t)SM8150_CHARGER_FG_FACT_FG_VBATT_CP_LSB_OFFSET, &raw);
    if (rc != SM8150_CHARGER_FG_OK) {
        return rc;
    }
    value = ((uint64_t)raw * SM8150_CHARGER_FG_FACT_FG_VBATT_UV_NUMR) /
            SM8150_CHARGER_FG_FACT_FG_VBATT_UV_DENR;
    *microvolts = (uint32_t)value;
    return SM8150_CHARGER_FG_OK;
}

enum sm8150_charger_fg_status sm8150_fg_read_current(
    const struct sm8150_charger_fg_backend *backend, int32_t *microamps)
{
    uint16_t raw;
    int32_t signed_raw;
    int64_t value;
    enum sm8150_charger_fg_status rc;

    if (backend == NULL || backend->read == NULL || microamps == NULL) {
        return SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT;
    }
    rc = fg_read_shadow_u16(
        backend, (uint16_t)SM8150_CHARGER_FG_FACT_FG_BATT_INFO_BASE,
        (uint16_t)SM8150_CHARGER_FG_FACT_FG_IBATT_LSB_OFFSET,
        (uint16_t)SM8150_CHARGER_FG_FACT_FG_IBATT_CP_LSB_OFFSET, &raw);
    if (rc != SM8150_CHARGER_FG_OK) {
        return rc;
    }
    signed_raw = (int32_t)(int16_t)raw;
    value = ((int64_t)signed_raw * SM8150_CHARGER_FG_FACT_FG_IBATT_UA_NUMR) /
            SM8150_CHARGER_FG_FACT_FG_IBATT_UA_DENR;
    *microamps = (int32_t)value;
    return SM8150_CHARGER_FG_OK;
}

enum sm8150_charger_fg_status sm8150_fg_decode_batt_temp(
    uint16_t raw, int32_t *deci_celsius)
{
    uint32_t sign_index = SM8150_CHARGER_FG_FACT_FG_BATT_TEMP_SIGN_INDEX;
    uint32_t mask;
    int32_t value;
    int32_t numerator = SM8150_CHARGER_FG_FACT_FG_BATT_TEMP_DECI_NUMR;
    int32_t denominator = SM8150_CHARGER_FG_FACT_FG_BATT_TEMP_DECI_DENR;

    if (deci_celsius == NULL || sign_index > 15u) {
        return SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT;
    }
    mask = (1u << (sign_index + 1u)) - 1u;
    value = (int32_t)((uint32_t)raw & mask);
    if ((value & (int32_t)(1u << sign_index)) != 0) {
        value -= (int32_t)(1u << (sign_index + 1u));
    }
    *deci_celsius = (value * numerator) / denominator;
    return SM8150_CHARGER_FG_OK;
}
