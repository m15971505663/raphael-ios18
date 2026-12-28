/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal SM8150/raphael platform driver: SPMI/PMIC access, PON/restart and
 * RTC semantics. All hardware values and sequences come from
 * boards/raphael/board.toml [power] and the pinned Linux sources referenced in
 * include/sm8150_platform.h and README.md.
 *
 * This translation unit is portable C11: no MMIO, no libc, no dynamic
 * allocation and no locking. The backend callbacks are the only hardware/ABI
 * glue; error propagation is immediate (no retries, no unsourced delays).
 */
#include "power_policy.h"
#include "sm8150_platform.h"

__attribute__((used)) const char raphael_sm8150_platform_marker[] =
    "raphael-ios18-sm8150-platform-module";

#define PLATFORM_PON_END \
    (PLATFORM_PON_BASE + PLATFORM_PON_BLOCK_SIZE - 1u)
#define PLATFORM_RTC_END \
    (PLATFORM_RTC_ALARM_BASE + PLATFORM_RTC_BLOCK_SIZE - 1u)
#define PLATFORM_PON_ENABLE_MASK \
    (1u << PLATFORM_PON_RESET_ENABLE_BIT)
#define PLATFORM_RTC_ENABLE_MASK \
    (1u << PLATFORM_RTC_ENABLE_BIT)
#define PLATFORM_RTC_ALARM_ENABLE_MASK \
    (1u << PLATFORM_RTC_ALARM_ENABLE_BIT)

struct platform_context {
    bool initialized;
    uint8_t pon_revision;
    struct platform_backend backend;
};

static struct platform_context platform_state;

struct platform_spmi_window {
    uint8_t usid;
    uint16_t start;
    uint16_t end;
    bool read_allowed;
    bool write_allowed;
};

/*
 * Whitelist for the public SPMI API. PON (0x800 block) is readable but not
 * publicly writable: only platform_reboot/halt/poweroff may program PS_HOLD
 * and the PON spare reason. RTC (0x6000+0x6100 blocks, board.toml [power])
 * is readable/writable for the platform surface and future consumers.
 */
static const struct platform_spmi_window platform_spmi_windows[] = {
    { PLATFORM_PM8150_USID, PLATFORM_PON_BASE, PLATFORM_PON_END, true, false },
    { PLATFORM_PM8150_USID, PLATFORM_RTC_BASE, PLATFORM_RTC_END, true, true },
};

static bool platform_spmi_bounds_valid(uint8_t usid, size_t len)
{
    return usid < PLATFORM_SPMI_MAX_SLAVE_ID && len >= 1u &&
           len <= PLATFORM_SPMI_MAX_EXT_LEN;
}

static bool platform_spmi_window_allows(uint8_t usid, uint16_t addr,
                                        size_t len, bool write)
{
    uint32_t end = (uint32_t)addr + (uint32_t)len - 1u;
    size_t index;

    for (index = 0u;
         index < sizeof(platform_spmi_windows) /
                     sizeof(platform_spmi_windows[0]);
         index++) {
        const struct platform_spmi_window *window =
            &platform_spmi_windows[index];
        bool allowed;

        if (window->usid != usid || (uint32_t)addr < window->start ||
            end > window->end) {
            continue;
        }
        allowed = write ? window->write_allowed : window->read_allowed;
        return allowed;
    }
    return false;
}

/*
 * SPMI extended register access (16-bit address, 1..8 bytes) using the
 * pinned mainline commands/limits: include/linux/spmi.h:12,27-28 and
 * drivers/spmi/spmi.c:185-194,262-271. Addresses above 0xff use the long
 * extended commands (drivers/base/regmap/regmap-spmi.c:133-143,173-179).
 */
static enum platform_status platform_spmi_raw_read(uint8_t usid,
                                                   uint16_t addr,
                                                   uint8_t *buf,
                                                   size_t len)
{
    if (buf == NULL || !platform_spmi_bounds_valid(usid, len) ||
        platform_state.backend.read == NULL) {
        return PLATFORM_ERR_INVALID_ARGUMENT;
    }
    if (platform_state.backend.read(platform_state.backend.ctx,
                                    PLATFORM_SPMI_CMD_EXT_READL, usid, addr,
                                    buf, len) != 0) {
        return PLATFORM_ERR_TRANSPORT;
    }
    return PLATFORM_OK;
}

static enum platform_status platform_spmi_raw_write(uint8_t usid,
                                                    uint16_t addr,
                                                    const uint8_t *buf,
                                                    size_t len)
{
    if (buf == NULL || !platform_spmi_bounds_valid(usid, len) ||
        platform_state.backend.write == NULL) {
        return PLATFORM_ERR_INVALID_ARGUMENT;
    }
    if (platform_state.backend.write(platform_state.backend.ctx,
                                     PLATFORM_SPMI_CMD_EXT_WRITEL, usid,
                                     addr, buf, len) != 0) {
        return PLATFORM_ERR_TRANSPORT;
    }
    return PLATFORM_OK;
}

/*
 * regmap_update_bits equivalent: read the register, write only when the
 * masked value changes. Used for PON qcom-pon.c:37-40 and rtc-pm8xxx.c
 * update_bits calls (including the alarm-enable check at lines 197-198).
 */
static enum platform_status platform_update_bits(uint8_t usid, uint16_t addr,
                                                  uint8_t mask, uint8_t value,
                                                  uint8_t *old_out)
{
    uint8_t old;
    uint8_t updated;
    enum platform_status status;

    status = platform_spmi_raw_read(usid, addr, &old, 1u);
    if (status != PLATFORM_OK) {
        return status;
    }
    if (old_out != NULL) {
        *old_out = old;
    }
    updated = (uint8_t)((old & (uint8_t)~mask) | (value & mask));
    if (updated == old) {
        return PLATFORM_OK;
    }
    return platform_spmi_raw_write(usid, addr, &updated, 1u);
}

enum platform_status platform_init(const struct platform_backend *backend)
{
    uint8_t revision;
    enum platform_status status;

    if (backend == NULL || backend->read == NULL || backend->write == NULL ||
        backend->delay_us == NULL) {
        return PLATFORM_ERR_INVALID_ARGUMENT;
    }
    platform_state.initialized = false;
    platform_state.pon_revision = 0u;
    platform_state.backend = *backend;

    /*
     * Probe PON revision at PON base + PON_REV2 (0x01): pm8941-pwrkey.c:21
     * and :307-311. Revision 0 selects PON_PS_HOLD_RST_CTL for the enable
     * bit, other revisions select CTL2 (:95-99).
     */
    status = platform_spmi_raw_read(
        PLATFORM_PM8150_USID,
        (uint16_t)(PLATFORM_PON_BASE + PLATFORM_PON_REV2_OFFSET),
        &revision, 1u);
    if (status != PLATFORM_OK) {
        return status;
    }
    platform_state.pon_revision = revision;

    /*
     * Enable the RTC if disabled, as pm8xxx_rtc_enable does at probe
     * (rtc-pm8xxx.c:401-407,500-502).
     */
    status = platform_update_bits(
        PLATFORM_PM8150_USID,
        (uint16_t)(PLATFORM_RTC_BASE + PLATFORM_RTC_CTRL_OFFSET),
        (uint8_t)PLATFORM_RTC_ENABLE_MASK,
        (uint8_t)PLATFORM_RTC_ENABLE_MASK, NULL);
    if (status != PLATFORM_OK) {
        return status;
    }
    platform_state.initialized = true;
    return PLATFORM_OK;
}

enum platform_status platform_spmi_read(uint8_t usid, uint16_t addr,
                                        uint8_t *buf, size_t len)
{
    if (!platform_state.initialized) {
        return PLATFORM_ERR_NOT_INITIALIZED;
    }
    if (buf == NULL || !platform_spmi_bounds_valid(usid, len)) {
        return PLATFORM_ERR_INVALID_ARGUMENT;
    }
    if (!platform_spmi_window_allows(usid, addr, len, false)) {
        return PLATFORM_ERR_NOT_ALLOWED;
    }
    return platform_spmi_raw_read(usid, addr, buf, len);
}

enum platform_status platform_spmi_write(uint8_t usid, uint16_t addr,
                                         const uint8_t *buf, size_t len)
{
    if (!platform_state.initialized) {
        return PLATFORM_ERR_NOT_INITIALIZED;
    }
    if (buf == NULL || !platform_spmi_bounds_valid(usid, len)) {
        return PLATFORM_ERR_INVALID_ARGUMENT;
    }
    if (!platform_spmi_window_allows(usid, addr, len, true)) {
        return PLATFORM_ERR_NOT_ALLOWED;
    }
    return platform_spmi_raw_write(usid, addr, buf, len);
}

static uint16_t platform_pon_enable_reg(void)
{
    /*
     * pm8941-pwrkey.c:95-99: revision 0 has PON_PS_HOLD_ENABLE in
     * PON_PS_HOLD_RST_CTL; other revisions have it in PON_PS_HOLD_RST_CTL2.
     */
    uint16_t offset = platform_state.pon_revision == 0u
                          ? (uint16_t)PLATFORM_PON_RESET_CTL_OFFSET
                          : (uint16_t)PLATFORM_PON_RESET_CTL2_OFFSET;
    return (uint16_t)(PLATFORM_PON_BASE + offset);
}

static enum platform_status platform_pon_set_spare_reason(uint32_t reason)
{
    uint32_t mask;
    uint32_t shifted;

    /*
     * qcom-pon.c:15-18,37-40: update GENMASK(7, shift) in
     * PON_SOFT_RB_SPARE with magic << shift. Reject a reason that does not
     * fit the masked field instead of silently truncating it.
     */
    if (PLATFORM_PON_SPARE_TOP_BIT < PLATFORM_PON_SPARE_REASON_SHIFT ||
        PLATFORM_PON_SPARE_TOP_BIT > 7u) {
        return PLATFORM_ERR_INVALID_ARGUMENT;
    }
    mask = ((1u << (PLATFORM_PON_SPARE_TOP_BIT + 1u)) - 1u) &
           ~((1u << PLATFORM_PON_SPARE_REASON_SHIFT) - 1u);
    if (reason > (mask >> PLATFORM_PON_SPARE_REASON_SHIFT)) {
        return PLATFORM_ERR_INVALID_ARGUMENT;
    }
    shifted = reason << PLATFORM_PON_SPARE_REASON_SHIFT;
    if ((shifted & ~mask) != 0u) {
        return PLATFORM_ERR_INVALID_ARGUMENT;
    }
    return platform_update_bits(
        PLATFORM_PM8150_USID,
        (uint16_t)(PLATFORM_PON_BASE + PLATFORM_PON_SPARE_OFFSET),
        (uint8_t)mask, (uint8_t)shifted, NULL);
}

static enum platform_status
platform_pon_reset_type_value(enum power_policy_pon_reset_type type,
                              uint8_t *out_value)
{
    uint8_t value;

    switch (type) {
    case POWER_POLICY_PON_RESET_WARM:
        value = (uint8_t)PLATFORM_PON_RESET_TYPE_WARM;
        break;
    case POWER_POLICY_PON_RESET_SHUTDOWN:
        value = (uint8_t)PLATFORM_PON_RESET_TYPE_SHUTDOWN;
        break;
    case POWER_POLICY_PON_RESET_HARD:
        value = (uint8_t)PLATFORM_PON_RESET_TYPE_HARD;
        break;
    default:
        return PLATFORM_ERR_INVALID_ARGUMENT;
    }
    if ((value & (uint8_t)~PLATFORM_PON_RESET_TYPE_MASK) != 0u) {
        return PLATFORM_ERR_INVALID_ARGUMENT;
    }
    *out_value = value;
    return PLATFORM_OK;
}

static enum platform_status
platform_pon_program_reset_type(enum power_policy_pon_reset_type type)
{
    uint8_t value;
    uint16_t enable_reg;
    enum platform_status status;

    status = platform_pon_reset_type_value(type, &value);
    if (status != PLATFORM_OK) {
        return status;
    }

    /*
     * pm8941-pwrkey.c:95-145: clear PS_HOLD enable, wait 100..1000 us,
     * update the reset type in PON_PS_HOLD_RST_CTL (mask 0x0f), then set the
     * enable bit again.
     */
    enable_reg = platform_pon_enable_reg();
    status = platform_update_bits(PLATFORM_PM8150_USID, enable_reg,
                                  (uint8_t)PLATFORM_PON_ENABLE_MASK, 0u,
                                  NULL);
    if (status != PLATFORM_OK) {
        return status;
    }
    if (platform_state.backend.delay_us(
            platform_state.backend.ctx,
            PLATFORM_PON_ENABLE_DELAY_MIN_US,
            PLATFORM_PON_ENABLE_DELAY_MAX_US) != 0) {
        return PLATFORM_ERR_TRANSPORT;
    }
    status = platform_update_bits(
        PLATFORM_PM8150_USID,
        (uint16_t)(PLATFORM_PON_BASE + PLATFORM_PON_RESET_CTL_OFFSET),
        (uint8_t)PLATFORM_PON_RESET_TYPE_MASK, value, NULL);
    if (status != PLATFORM_OK) {
        return status;
    }
    return platform_update_bits(PLATFORM_PM8150_USID, enable_reg,
                                (uint8_t)PLATFORM_PON_ENABLE_MASK,
                                (uint8_t)PLATFORM_PON_ENABLE_MASK, NULL);
}

static enum platform_status platform_execute_plan(
    const struct power_policy_plan *plan)
{
    size_t index;

    for (index = 0u; index < plan->step_count; index++) {
        const struct power_policy_step *step = &plan->steps[index];
        enum platform_status status = PLATFORM_OK;

        switch (step->kind) {
        case POWER_POLICY_STEP_SET_PON_REASON:
            status = platform_pon_set_spare_reason(step->pon_reason);
            if (status != PLATFORM_OK) {
                return status;
            }
            break;
        case POWER_POLICY_STEP_SET_PON_RESET_TYPE:
            status = platform_pon_program_reset_type(step->reset_type);
            if (status != PLATFORM_OK) {
                return status;
            }
            break;
        case POWER_POLICY_STEP_TRIGGER_PON_RESET: {
            bool poweroff =
                step->reset_type == POWER_POLICY_PON_RESET_SHUTDOWN;
            bool later_fallback = false;
            size_t next;

            if (platform_state.backend.trigger == NULL) {
                return PLATFORM_ERR_UNSUPPORTED;
            }
            if (platform_state.backend.trigger(
                    platform_state.backend.ctx, poweroff) == 0) {
                return PLATFORM_OK;
            }
            if (step->fallback) {
                return PLATFORM_ERR_TRIGGER;
            }
            for (next = index + 1u; next < plan->step_count; next++) {
                if (plan->steps[next].fallback) {
                    later_fallback = true;
                    break;
                }
            }
            if (!later_fallback) {
                return PLATFORM_ERR_TRIGGER;
            }
            break;
        }
        default:
            return PLATFORM_ERR_INVALID_ARGUMENT;
        }
    }
    return PLATFORM_OK;
}

enum platform_status platform_reboot(const char *mode)
{
    enum power_policy_restart_mode parsed;
    struct power_policy_plan plan;
    enum power_policy_status policy_status;

    if (mode == NULL) {
        return PLATFORM_ERR_INVALID_ARGUMENT;
    }
    if (!platform_state.initialized) {
        return PLATFORM_ERR_NOT_INITIALIZED;
    }
    policy_status = power_policy_parse_restart_mode(mode, &parsed);
    if (policy_status != POWER_POLICY_OK) {
        return PLATFORM_ERR_UNKNOWN_MODE;
    }
    policy_status = power_policy_plan_restart(parsed, &plan);
    if (policy_status != POWER_POLICY_OK) {
        return PLATFORM_ERR_UNKNOWN_MODE;
    }
    return platform_execute_plan(&plan);
}

enum platform_status platform_halt(void)
{
    struct power_policy_plan plan;
    enum power_policy_status policy_status;

    if (!platform_state.initialized) {
        return PLATFORM_ERR_NOT_INITIALIZED;
    }
    policy_status = power_policy_plan_halt(&plan);
    if (policy_status != POWER_POLICY_OK) {
        return PLATFORM_ERR_INVALID_ARGUMENT;
    }
    return platform_execute_plan(&plan);
}

enum platform_status platform_poweroff(void)
{
    /*
     * Pinned pm8941-pwrkey.c:116-120 maps SYS_HALT and SYS_POWER_OFF to the
     * same PON SHUTDOWN reset type; power-policy exposes one halt plan, so
     * poweroff and halt execute the same semantic plan.
     */
    return platform_halt();
}

enum platform_status platform_rtc_get(uint32_t *seconds)
{
    uint8_t value[PLATFORM_RTC_TIME_REG_BYTES];
    uint8_t lsb;
    uint16_t read_reg;
    uint32_t result = 0u;
    size_t index;
    enum platform_status status;

    if (seconds == NULL) {
        return PLATFORM_ERR_INVALID_ARGUMENT;
    }
    if (!platform_state.initialized) {
        return PLATFORM_ERR_NOT_INITIALIZED;
    }
    read_reg = (uint16_t)(PLATFORM_RTC_BASE + PLATFORM_RTC_READ_OFFSET);

    /*
     * rtc-pm8xxx.c:121-150: bulk-read 4 bytes, re-read the LSB and repeat the
     * bulk read when a carry occurred; result is little-endian
     * (get_unaligned_le32).
     */
    status = platform_spmi_raw_read(PLATFORM_PM8150_USID, read_reg, value,
                                    sizeof(value));
    if (status != PLATFORM_OK) {
        return status;
    }
    status = platform_spmi_raw_read(PLATFORM_PM8150_USID, read_reg, &lsb,
                                    1u);
    if (status != PLATFORM_OK) {
        return status;
    }
    if (lsb < value[0]) {
        status = platform_spmi_raw_read(PLATFORM_PM8150_USID, read_reg,
                                        value, sizeof(value));
        if (status != PLATFORM_OK) {
            return status;
        }
    }
    for (index = 0u; index < sizeof(value); index++) {
        result |= (uint32_t)value[index] << (8u * index);
    }
    *seconds = result;
    return PLATFORM_OK;
}

enum platform_status platform_rtc_set(uint32_t seconds)
{
    uint8_t bytes[PLATFORM_RTC_TIME_REG_BYTES];
    uint8_t zero = 0u;
    uint8_t old_alarm;
    uint16_t ctrl_reg;
    uint16_t alarm_ctrl_reg;
    uint16_t write_reg;
    size_t index;
    enum platform_status status;

    if (!platform_state.initialized) {
        return PLATFORM_ERR_NOT_INITIALIZED;
    }
    for (index = 0u; index < sizeof(bytes); index++) {
        bytes[index] = (uint8_t)(seconds >> (8u * index));
    }
    ctrl_reg =
        (uint16_t)(PLATFORM_RTC_BASE + PLATFORM_RTC_CTRL_OFFSET);
    alarm_ctrl_reg =
        (uint16_t)(PLATFORM_RTC_ALARM_BASE +
                   PLATFORM_RTC_ALARM_CTRL_OFFSET);
    write_reg =
        (uint16_t)(PLATFORM_RTC_BASE + PLATFORM_RTC_WRITE_OFFSET);

    /*
     * rtc-pm8xxx.c:188-237 (__pm8xxx_rtc_set_time):
     *  1. disable alarm if enabled and remember its state
     *  2. disable RTC if enabled
     *  3. write 0x00 to LSB
     *  4. write Byte[1..3] as one bulk write
     *  5. write Byte[0]
     *  6. enable RTC
     *  7. restore alarm enable if it was set
     * Any transport error aborts the remaining sequence.
     */
    status = platform_update_bits(
        PLATFORM_PM8150_USID, alarm_ctrl_reg,
        (uint8_t)PLATFORM_RTC_ALARM_ENABLE_MASK, 0u, &old_alarm);
    if (status != PLATFORM_OK) {
        return status;
    }
    status = platform_update_bits(
        PLATFORM_PM8150_USID, ctrl_reg, (uint8_t)PLATFORM_RTC_ENABLE_MASK,
        0u, NULL);
    if (status != PLATFORM_OK) {
        return status;
    }
    status = platform_spmi_raw_write(PLATFORM_PM8150_USID, write_reg, &zero,
                                     1u);
    if (status != PLATFORM_OK) {
        return status;
    }
    status = platform_spmi_raw_write(
        PLATFORM_PM8150_USID, (uint16_t)(write_reg + 1u), &bytes[1],
        sizeof(bytes) - 1u);
    if (status != PLATFORM_OK) {
        return status;
    }
    status = platform_spmi_raw_write(PLATFORM_PM8150_USID, write_reg,
                                     &bytes[0], 1u);
    if (status != PLATFORM_OK) {
        return status;
    }
    status = platform_update_bits(
        PLATFORM_PM8150_USID, ctrl_reg, (uint8_t)PLATFORM_RTC_ENABLE_MASK,
        (uint8_t)PLATFORM_RTC_ENABLE_MASK, NULL);
    if (status != PLATFORM_OK) {
        return status;
    }
    if ((old_alarm & (uint8_t)PLATFORM_RTC_ALARM_ENABLE_MASK) != 0u) {
        status = platform_update_bits(
            PLATFORM_PM8150_USID, alarm_ctrl_reg,
            (uint8_t)PLATFORM_RTC_ALARM_ENABLE_MASK,
            (uint8_t)PLATFORM_RTC_ALARM_ENABLE_MASK, NULL);
        if (status != PLATFORM_OK) {
            return status;
        }
    }
    return PLATFORM_OK;
}
