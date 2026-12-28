/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable power policy implementation for the platform subsystem.
 *
 * Sources and pending evidence are documented in include/power_policy.h and
 * README.md. This translation unit intentionally uses no MMIO, locks, IOKit,
 * allocation, or libc calls.
 */
#include "power_policy.h"

__attribute__((used)) const char raphael_power_policy_marker[] =
    "raphael-ios18-power-policy-module";

static bool string_equal(const char *left, const char *right)
{
    while (*left != '\0' && *left == *right) {
        left++;
        right++;
    }
    return *left == *right;
}

static bool restart_mode_is_valid(enum power_policy_restart_mode mode)
{
    return mode == POWER_POLICY_RESTART_NORMAL ||
           mode == POWER_POLICY_RESTART_BOOTLOADER ||
           mode == POWER_POLICY_RESTART_RECOVERY;
}

static void clear_plan(struct power_policy_plan *plan)
{
    size_t index;

    plan->kind = POWER_POLICY_PLAN_RESTART;
    plan->step_count = 0u;
    for (index = 0u; index < POWER_POLICY_MAX_PLAN_STEPS; index++) {
        struct power_policy_step *step = &plan->steps[index];
        step->kind = POWER_POLICY_STEP_SET_PON_REASON;
        step->reset_type = POWER_POLICY_PON_RESET_WARM;
        step->pon_reason = POWER_POLICY_PON_REASON_NONE;
        step->fallback = false;
    }
}

static void append_step(struct power_policy_plan *plan,
                        enum power_policy_step_kind kind,
                        enum power_policy_pon_reset_type reset_type,
                        uint32_t pon_reason,
                        bool fallback)
{
    struct power_policy_step *step = &plan->steps[plan->step_count];

    step->kind = kind;
    step->reset_type = reset_type;
    step->pon_reason = pon_reason;
    step->fallback = fallback;
    plan->step_count++;
}

enum power_policy_status
power_policy_parse_restart_mode(const char *name,
                                enum power_policy_restart_mode *out_mode)
{
    if (name == NULL || out_mode == NULL) {
        return POWER_POLICY_ERR_INVALID_ARGUMENT;
    }
    if (string_equal(name, "normal")) {
        *out_mode = POWER_POLICY_RESTART_NORMAL;
        return POWER_POLICY_OK;
    }
    if (string_equal(name, "bootloader")) {
        *out_mode = POWER_POLICY_RESTART_BOOTLOADER;
        return POWER_POLICY_OK;
    }
    if (string_equal(name, "recovery")) {
        *out_mode = POWER_POLICY_RESTART_RECOVERY;
        return POWER_POLICY_OK;
    }
    return POWER_POLICY_ERR_UNKNOWN_MODE;
}

const char *
power_policy_restart_mode_name(enum power_policy_restart_mode mode)
{
    switch (mode) {
    case POWER_POLICY_RESTART_NORMAL:
        return "normal";
    case POWER_POLICY_RESTART_BOOTLOADER:
        return "bootloader";
    case POWER_POLICY_RESTART_RECOVERY:
        return "recovery";
    default:
        return NULL;
    }
}

enum power_policy_status
power_policy_pon_spare_reason(enum power_policy_restart_mode mode,
                              uint32_t *out_reason)
{
    if (out_reason == NULL) {
        return POWER_POLICY_ERR_INVALID_ARGUMENT;
    }
    switch (mode) {
    case POWER_POLICY_RESTART_NORMAL:
        *out_reason = POWER_POLICY_PON_REASON_NONE;
        return POWER_POLICY_OK;
    case POWER_POLICY_RESTART_BOOTLOADER:
        *out_reason = POWER_POLICY_PON_REASON_BOOTLOADER;
        return POWER_POLICY_OK;
    case POWER_POLICY_RESTART_RECOVERY:
        *out_reason = POWER_POLICY_PON_REASON_RECOVERY;
        return POWER_POLICY_OK;
    default:
        return POWER_POLICY_ERR_UNKNOWN_MODE;
    }
}

enum power_policy_status
power_policy_pon_reset_type_for_restart(enum power_policy_restart_mode mode,
                                        enum power_policy_pon_reset_type *out_type)
{
    if (out_type == NULL) {
        return POWER_POLICY_ERR_INVALID_ARGUMENT;
    }
    if (!restart_mode_is_valid(mode)) {
        return POWER_POLICY_ERR_UNKNOWN_MODE;
    }
    /*
     * Pinned Linux mainline adc21867... (pins/linux-reference.toml)
     * drivers/input/misc/pm8941-pwrkey.c:116-128:
     *   SYS_HALT / SYS_POWER_OFF -> PON_PS_HOLD_TYPE_SHUTDOWN (lines 117-120)
     *   SYS_RESTART / default:
     *     reboot_mode == REBOOT_WARM -> PON_PS_HOLD_TYPE_WARM_RESET
     *     otherwise -> PON_PS_HOLD_TYPE_HARD_RESET (lines 121-127)
     * M1 restart modes are non-warm SYS_RESTART requests and no M1 input
     * selects REBOOT_WARM, so all three map to the semantic hard reset type.
     */
    *out_type = POWER_POLICY_PON_RESET_HARD;
    return POWER_POLICY_OK;
}

const char *
power_policy_pon_reset_type_name(enum power_policy_pon_reset_type type)
{
    switch (type) {
    case POWER_POLICY_PON_RESET_WARM:
        return "warm";
    case POWER_POLICY_PON_RESET_SHUTDOWN:
        return "shutdown";
    case POWER_POLICY_PON_RESET_HARD:
        return "hard";
    default:
        return NULL;
    }
}

enum power_policy_status
power_policy_plan_restart(enum power_policy_restart_mode mode,
                          struct power_policy_plan *out_plan)
{
    uint32_t reason;
    enum power_policy_pon_reset_type reset_type;
    enum power_policy_status status;
    struct power_policy_plan plan;

    if (out_plan == NULL) {
        return POWER_POLICY_ERR_INVALID_ARGUMENT;
    }
    status = power_policy_pon_spare_reason(mode, &reason);
    if (status != POWER_POLICY_OK) {
        return status;
    }
    status = power_policy_pon_reset_type_for_restart(mode, &reset_type);
    if (status != POWER_POLICY_OK) {
        return status;
    }

    clear_plan(&plan);
    plan.kind = POWER_POLICY_PLAN_RESTART;
    if (reason != POWER_POLICY_PON_REASON_NONE) {
        append_step(&plan, POWER_POLICY_STEP_SET_PON_REASON,
                    POWER_POLICY_PON_RESET_WARM, reason, false);
    }
    append_step(&plan, POWER_POLICY_STEP_SET_PON_RESET_TYPE,
                reset_type, POWER_POLICY_PON_REASON_NONE, false);
    append_step(&plan, POWER_POLICY_STEP_TRIGGER_PON_RESET,
                reset_type, POWER_POLICY_PON_REASON_NONE, false);
    *out_plan = plan;
    return POWER_POLICY_OK;
}

enum power_policy_status
power_policy_plan_halt(struct power_policy_plan *out_plan)
{
    struct power_policy_plan plan;

    if (out_plan == NULL) {
        return POWER_POLICY_ERR_INVALID_ARGUMENT;
    }

    clear_plan(&plan);
    plan.kind = POWER_POLICY_PLAN_HALT;
    /*
     * Primary shutdown follows pinned pm8941-pwrkey.c:117-120
     * (SYS_HALT/SYS_POWER_OFF -> PON_PS_HOLD_TYPE_SHUTDOWN); the fallback
     * hard reset follows lines 121-127 (SYS_RESTART non-REBOOT_WARM ->
     * PON_PS_HOLD_TYPE_HARD_RESET).
     */
    append_step(&plan, POWER_POLICY_STEP_SET_PON_RESET_TYPE,
                POWER_POLICY_PON_RESET_SHUTDOWN, POWER_POLICY_PON_REASON_NONE, false);
    append_step(&plan, POWER_POLICY_STEP_TRIGGER_PON_RESET,
                POWER_POLICY_PON_RESET_SHUTDOWN, POWER_POLICY_PON_REASON_NONE, false);
    append_step(&plan, POWER_POLICY_STEP_SET_PON_RESET_TYPE,
                POWER_POLICY_PON_RESET_HARD, POWER_POLICY_PON_REASON_NONE, true);
    append_step(&plan, POWER_POLICY_STEP_TRIGGER_PON_RESET,
                POWER_POLICY_PON_RESET_HARD, POWER_POLICY_PON_REASON_NONE, true);
    *out_plan = plan;
    return POWER_POLICY_OK;
}
