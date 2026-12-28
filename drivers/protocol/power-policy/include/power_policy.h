/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable power policy for the raphael-ios18 platform subsystem.
 *
 * Pure C11 policy logic: no MMIO, no locking, no IOKit, no allocation, and no
 * kernel headers. The platform glue (T-M1-10) performs the actual SPMI/PON
 * register accesses and owns PS_HOLD.
 *
 * Fixed facts used by this module (mainline commit
 * adc218676eef25575469234709c2d87185ca223a, pinned in
 * pins/linux-reference.toml):
 *   - boards/raphael/board.toml [power].pon_bootloader_mode = "0x2"
 *     and [power].pon_recovery_mode = "0x1"; those values are sourced from
 *     Linux arch/arm64/boot/dts/qcom/pm8150.dtsi lines 52-53
 *     (mode-bootloader = <0x2>, mode-recovery = <0x1>).
 *   - Spare-reason write semantics: drivers/power/reset/qcom-pon.c lines
 *     15-18, 30-40 and 88-94 (qcom,pm8998-pon writes the reboot-mode magic
 *     into PON_SOFT_RB_SPARE using GEN2_REASON_SHIFT); lines 22-39, 42-53 of
 *     drivers/power/reset/reboot-mode.c treat normal/unknown mode as magic 0
 *     and skip the write.
 *   - Restart/halt reset-type semantics: drivers/input/misc/pm8941-pwrkey.c:116-128
 *     (SYS_HALT/SYS_POWER_OFF -> PON_PS_HOLD_TYPE_SHUTDOWN;
 *     SYS_RESTART without REBOOT_WARM -> PON_PS_HOLD_TYPE_HARD_RESET; lines
 *     121-127).
 *   - docs/ARCHITECTURE.md sections 5.3 and 5.5 define the policy surface:
 *     restart mode selection (normal/bootloader/recovery), PON reset type
 *     (warm/shutdown/hard), PON spare reason, and the halt/fallback plan.
 *
 * The semantic enum values below are NOT hardware register encodings.
 * Numeric register offsets/bitfields from pm8941-pwrkey.c lines 39-45 and
 * qcom-pon.c lines 15-18 are intentionally left to the T-M1-10 platform glue
 * (transcription into board.toml/driver and on-device validation are still
 * pending; see README.md and docs/STATUS.md "待取证项").
 */
#ifndef RAPHAEL_POWER_POLICY_H
#define RAPHAEL_POWER_POLICY_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/*
 * PON reboot-mode spare values proven by boards/raphael/board.toml [power]:
 *   - recovery   = 0x1 (pon_recovery_mode)
 *   - bootloader = 0x2 (pon_bootloader_mode)
 * NONE (0) is the policy sentinel for "request no reboot-mode magic"; it is
 * not a board-provided register value and this module does not program it.
 */
#define POWER_POLICY_PON_REASON_NONE       0x0u
#define POWER_POLICY_PON_REASON_RECOVERY   0x1u
#define POWER_POLICY_PON_REASON_BOOTLOADER 0x2u

#ifdef __cplusplus
static_assert(POWER_POLICY_PON_REASON_RECOVERY != POWER_POLICY_PON_REASON_BOOTLOADER,
              "bootloader and recovery PON reasons must stay distinct");
#else
_Static_assert(POWER_POLICY_PON_REASON_RECOVERY != POWER_POLICY_PON_REASON_BOOTLOADER,
               "bootloader and recovery PON reasons must stay distinct");
#endif

enum power_policy_status {
    POWER_POLICY_OK = 0,
    POWER_POLICY_ERR_INVALID_ARGUMENT = 1,
    POWER_POLICY_ERR_UNKNOWN_MODE = 2,
};

enum power_policy_restart_mode {
    POWER_POLICY_RESTART_NORMAL = 0,
    POWER_POLICY_RESTART_BOOTLOADER = 1,
    POWER_POLICY_RESTART_RECOVERY = 2,
};

/*
 * Abstract PON reset types (docs/ARCHITECTURE.md section 5.5). Semantic
 * mapping follows pinned drivers/input/misc/pm8941-pwrkey.c lines 116-128;
 * register encodings (lines 39-45) are owned by the T-M1-10 platform glue.
 */
enum power_policy_pon_reset_type {
    POWER_POLICY_PON_RESET_WARM = 0,
    POWER_POLICY_PON_RESET_SHUTDOWN = 1,
    POWER_POLICY_PON_RESET_HARD = 2,
};

enum power_policy_plan_kind {
    POWER_POLICY_PLAN_RESTART = 0,
    POWER_POLICY_PLAN_HALT = 1,
};

enum power_policy_step_kind {
    POWER_POLICY_STEP_SET_PON_REASON = 0,
    POWER_POLICY_STEP_SET_PON_RESET_TYPE = 1,
    POWER_POLICY_STEP_TRIGGER_PON_RESET = 2,
};

/* Longest plan is halt: primary shutdown (2 steps) + fallback hard reset (2). */
#define POWER_POLICY_MAX_PLAN_STEPS 4u

struct power_policy_step {
    enum power_policy_step_kind kind;
    /*
     * Meaningful for SET_PON_RESET_TYPE and TRIGGER_PON_RESET. Unused fields
     * are zero-initialized in every plan (warm is the zero enum value).
     */
    enum power_policy_pon_reset_type reset_type;
    /* Meaningful for SET_PON_REASON; zero otherwise. */
    uint32_t pon_reason;
    /* True only for the fallback phase of a halt plan. */
    bool fallback;
};

struct power_policy_plan {
    enum power_policy_plan_kind kind;
    size_t step_count;
    struct power_policy_step steps[POWER_POLICY_MAX_PLAN_STEPS];
};

/*
 * Parse an exact lowercase restart mode name ("normal", "bootloader",
 * "recovery"). On failure *out_mode is left untouched.
 */
enum power_policy_status
power_policy_parse_restart_mode(const char *name,
                                enum power_policy_restart_mode *out_mode);

/* Return the canonical mode name, or NULL for an invalid enum value. */
const char *
power_policy_restart_mode_name(enum power_policy_restart_mode mode);

/*
 * Map a restart mode to the PON reboot-mode spare reason value:
 *   normal -> POWER_POLICY_PON_REASON_NONE (0, no magic write requested;
 *             pinned reboot-mode.c lines 22-39, 42-53 skip magic 0)
 *   bootloader -> 0x2, recovery -> 0x1 (board.toml [power], pm8150.dtsi:52-53;
 *             pinned qcom-pon.c lines 15-18, 30-40, 88-94 define the write)
 * On failure *out_reason is left untouched.
 */
enum power_policy_status
power_policy_pon_spare_reason(enum power_policy_restart_mode mode,
                              uint32_t *out_reason);

/*
 * Map a restart mode to the semantic PON reset type. Pinned Linux
 * pm8941-pwrkey.c lines 121-127 map SYS_RESTART without REBOOT_WARM to
 * PON_PS_HOLD_TYPE_HARD_RESET; M1 has no warm-requester mode, so all three
 * restart modes map to POWER_POLICY_PON_RESET_HARD. On failure *out_type is
 * left untouched.
 */
enum power_policy_status
power_policy_pon_reset_type_for_restart(enum power_policy_restart_mode mode,
                                        enum power_policy_pon_reset_type *out_type);

/* Return the semantic reset-type name, or NULL for an invalid enum value. */
const char *
power_policy_pon_reset_type_name(enum power_policy_pon_reset_type type);

/*
 * Build the ordered plan for platform_reboot(mode):
 *   - normal:     set reset type (hard) -> trigger
 *   - bootloader: set spare reason (0x2) -> set reset type (hard) -> trigger
 *   - recovery:   set spare reason (0x1) -> set reset type (hard) -> trigger
 * Unknown modes fail with POWER_POLICY_ERR_UNKNOWN_MODE and leave
 * *out_plan untouched.
 */
enum power_policy_status
power_policy_plan_restart(enum power_policy_restart_mode mode,
                          struct power_policy_plan *out_plan);

/*
 * Build the ordered halt plan:
 *   primary:  set reset type (shutdown) -> trigger reset
 *   fallback: set reset type (hard) -> trigger reset
 * The primary shutdown pair must execute before the fallback hard-reset pair.
 */
enum power_policy_status
power_policy_plan_halt(struct power_policy_plan *out_plan);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_POWER_POLICY_H */
