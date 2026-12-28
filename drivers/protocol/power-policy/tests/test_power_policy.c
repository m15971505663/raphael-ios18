/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Table-driven host tests for drivers/protocol/power-policy.
 *
 * Each check prints the defect it catches:
 *   - accepting/aliasing an invalid restart mode or mutating out params on error;
 *   - swapped or wrong PON spare reason values (bootloader 0x2 / recovery 0x1);
 *   - wrong semantic PON reset type mapping or accepting invalid reset types
 *     (pinned pm8941-pwrkey.c:116-128 expects SYS_RESTART non-warm -> HARD and
 *     SYS_HALT/SYS_POWER_OFF -> SHUTDOWN);
 *   - wrong restart plan step order or a spurious spare-reason write for normal;
 *   - halt/fallback priority errors (fallback reset before primary shutdown);
 *   - NULL argument handling and uninitialized unused plan slots.
 */
#include <stdio.h>
#include <string.h>

#include "power_policy.h"

static int failures;

static void check(int condition, const char *defect)
{
    if (!condition) {
        fprintf(stderr, "FAIL: %s\n", defect);
        failures++;
    }
}

static int strings_equal(const char *left, const char *right)
{
    return left != NULL && strcmp(left, right) == 0;
}

static void test_parse_restart_mode(void)
{
    static const struct {
        const char *name;
        enum power_policy_restart_mode mode;
    } valid[] = {
        {"normal", POWER_POLICY_RESTART_NORMAL},
        {"bootloader", POWER_POLICY_RESTART_BOOTLOADER},
        {"recovery", POWER_POLICY_RESTART_RECOVERY},
    };
    static const char *invalid_names[] = {
        "", "fastboot", "Normal", "BOOTLOADER", " bootloader", "recovery ",
        "sideload", "boot", "recovery=1",
    };
    enum power_policy_restart_mode mode = (enum power_policy_restart_mode)99;
    size_t index;

    for (index = 0; index < sizeof(valid) / sizeof(valid[0]); index++) {
        enum power_policy_restart_mode parsed =
            (enum power_policy_restart_mode)99;
        enum power_policy_status status =
            power_policy_parse_restart_mode(valid[index].name, &parsed);
        check(status == POWER_POLICY_OK,
              "valid restart mode must parse with POWER_POLICY_OK");
        check(parsed == valid[index].mode,
              "restart mode string mapped to the wrong enum value");
        check(power_policy_restart_mode_name(parsed) != NULL &&
                  strings_equal(power_policy_restart_mode_name(parsed), valid[index].name),
              "restart mode canonical name does not match parsed mode");
    }

    for (index = 0; index < sizeof(invalid_names) / sizeof(invalid_names[0]); index++) {
        enum power_policy_restart_mode parsed = (enum power_policy_restart_mode)99;
        enum power_policy_status status =
            power_policy_parse_restart_mode(invalid_names[index], &parsed);
        check(status == POWER_POLICY_ERR_UNKNOWN_MODE,
              "unknown or non-exact restart mode must be rejected with UNKNOWN_MODE");
        check(parsed == (enum power_policy_restart_mode)99,
              "failed restart mode parse must leave out_mode untouched");
    }

    check(power_policy_parse_restart_mode(NULL, &mode) == POWER_POLICY_ERR_INVALID_ARGUMENT,
          "NULL restart mode name must be rejected as INVALID_ARGUMENT");
    check(power_policy_parse_restart_mode("normal", NULL) == POWER_POLICY_ERR_INVALID_ARGUMENT,
          "NULL out_mode must be rejected as INVALID_ARGUMENT");
    check(power_policy_restart_mode_name((enum power_policy_restart_mode)99) == NULL,
          "invalid restart mode enum must not return a canonical name");
}

static void test_pon_spare_reason(void)
{
    static const struct {
        enum power_policy_restart_mode mode;
        uint32_t expected;
        const char *defect;
    } vectors[] = {
        {POWER_POLICY_RESTART_NORMAL, POWER_POLICY_PON_REASON_NONE,
         "normal restart must map to no PON spare reason (0x0)"},
        {POWER_POLICY_RESTART_BOOTLOADER, POWER_POLICY_PON_REASON_BOOTLOADER,
         "bootloader restart must map to board.toml pon_bootloader_mode 0x2"},
        {POWER_POLICY_RESTART_RECOVERY, POWER_POLICY_PON_REASON_RECOVERY,
         "recovery restart must map to board.toml pon_recovery_mode 0x1"},
    };
    uint32_t reason = 0xdeadbeefu;
    size_t index;

    check(POWER_POLICY_PON_REASON_BOOTLOADER == 0x2u &&
              POWER_POLICY_PON_REASON_RECOVERY == 0x1u,
          "PON spare reason constants must match board.toml bootloader=0x2 recovery=0x1");
    for (index = 0; index < sizeof(vectors) / sizeof(vectors[0]); index++) {
        reason = 0xdeadbeefu;
        check(power_policy_pon_spare_reason(vectors[index].mode, &reason) ==
                  POWER_POLICY_OK,
              "valid mode must produce a PON spare reason");
        check(reason == vectors[index].expected, vectors[index].defect);
    }

    reason = 0xdeadbeefu;
    check(power_policy_pon_spare_reason((enum power_policy_restart_mode)99, &reason) ==
              POWER_POLICY_ERR_UNKNOWN_MODE,
          "invalid mode must be rejected by PON spare reason mapping");
    check(reason == 0xdeadbeefu,
          "failed PON spare reason mapping must leave out_reason untouched");
    check(power_policy_pon_spare_reason(POWER_POLICY_RESTART_NORMAL, NULL) ==
              POWER_POLICY_ERR_INVALID_ARGUMENT,
          "NULL out_reason must be rejected as INVALID_ARGUMENT");
}

static void test_pon_reset_type(void)
{
    static const enum power_policy_restart_mode modes[] = {
        POWER_POLICY_RESTART_NORMAL,
        POWER_POLICY_RESTART_BOOTLOADER,
        POWER_POLICY_RESTART_RECOVERY,
    };
    enum power_policy_pon_reset_type type = (enum power_policy_pon_reset_type)99;
    size_t index;

    for (index = 0; index < sizeof(modes) / sizeof(modes[0]); index++) {
        type = (enum power_policy_pon_reset_type)99;
        check(power_policy_pon_reset_type_for_restart(modes[index], &type) ==
                  POWER_POLICY_OK,
              "valid restart mode must map to a PON reset type");
        check(type == POWER_POLICY_PON_RESET_HARD,
              "restart modes must map to semantic hard reset per pinned pm8941-pwrkey.c:121-127 (SYS_RESTART non-REBOOT_WARM)");
        check(type != POWER_POLICY_PON_RESET_WARM && type != POWER_POLICY_PON_RESET_SHUTDOWN,
              "restart modes must not select warm/shutdown reset types without a requester/source");
    }
    type = (enum power_policy_pon_reset_type)99;
    check(power_policy_pon_reset_type_for_restart((enum power_policy_restart_mode)99, &type) ==
              POWER_POLICY_ERR_UNKNOWN_MODE,
          "invalid mode must be rejected by PON reset type mapping");
    check(type == (enum power_policy_pon_reset_type)99,
          "failed PON reset type mapping must leave out_type untouched");
    check(power_policy_pon_reset_type_for_restart(POWER_POLICY_RESTART_NORMAL, NULL) ==
              POWER_POLICY_ERR_INVALID_ARGUMENT,
          "NULL out_type must be rejected as INVALID_ARGUMENT");

    check(power_policy_pon_reset_type_name(POWER_POLICY_PON_RESET_WARM) != NULL &&
              strings_equal(power_policy_pon_reset_type_name(POWER_POLICY_PON_RESET_WARM),
                           "warm"),
          "warm reset semantic type name mismatch");
    check(power_policy_pon_reset_type_name(POWER_POLICY_PON_RESET_SHUTDOWN) != NULL &&
              strings_equal(power_policy_pon_reset_type_name(POWER_POLICY_PON_RESET_SHUTDOWN),
                           "shutdown"),
          "shutdown reset semantic type name mismatch");
    check(power_policy_pon_reset_type_name(POWER_POLICY_PON_RESET_HARD) != NULL &&
              strings_equal(power_policy_pon_reset_type_name(POWER_POLICY_PON_RESET_HARD),
                           "hard"),
          "hard reset semantic type name mismatch");
    check(power_policy_pon_reset_type_name((enum power_policy_pon_reset_type)99) == NULL,
          "invalid PON reset type enum must not return a name");
}

static void test_restart_plan(void)
{
    static const struct {
        enum power_policy_restart_mode mode;
        uint32_t reason;
        int has_reason_step;
    } vectors[] = {
        {POWER_POLICY_RESTART_NORMAL, POWER_POLICY_PON_REASON_NONE, 0},
        {POWER_POLICY_RESTART_BOOTLOADER, POWER_POLICY_PON_REASON_BOOTLOADER, 1},
        {POWER_POLICY_RESTART_RECOVERY, POWER_POLICY_PON_REASON_RECOVERY, 1},
    };
    struct power_policy_plan plan;
    size_t index;

    for (index = 0; index < sizeof(vectors) / sizeof(vectors[0]); index++) {
        size_t pos = 0;
        size_t expected_count = vectors[index].has_reason_step ? 3u : 2u;

        memset(&plan, 0xaa, sizeof(plan));
        check(power_policy_plan_restart(vectors[index].mode, &plan) == POWER_POLICY_OK,
              "valid restart mode must produce a plan");
        check(plan.kind == POWER_POLICY_PLAN_RESTART,
              "restart plan must be marked POWER_POLICY_PLAN_RESTART");
        check(plan.step_count == expected_count,
              "restart plan step count must match mode (normal=2, bootloader/recovery=3)");

        if (vectors[index].has_reason_step) {
            check(plan.steps[0].kind == POWER_POLICY_STEP_SET_PON_REASON,
                  "bootloader/recovery plan must program PON spare reason first");
            check(plan.steps[0].pon_reason == vectors[index].reason,
                  "restart plan PON spare reason value mismatch");
            check(!plan.steps[0].fallback,
                  "restart spare-reason step must not be marked fallback");
            pos = 1u;
        } else {
            if (plan.step_count > 0u) {
                check(plan.steps[0].kind != POWER_POLICY_STEP_SET_PON_REASON,
                      "normal restart must not program a PON spare-reason magic");
            }
        }
        if (plan.step_count > pos) {
            check(plan.steps[pos].kind == POWER_POLICY_STEP_SET_PON_RESET_TYPE,
                  "restart plan must set PON reset type before triggering reset");
            check(plan.steps[pos].reset_type == POWER_POLICY_PON_RESET_HARD,
                  "restart plan reset-type step must use semantic hard reset");
            check(!plan.steps[pos].fallback,
                  "restart reset-type step must not be marked fallback");
        }
        if (plan.step_count > pos + 1u) {
            check(plan.steps[pos + 1u].kind == POWER_POLICY_STEP_TRIGGER_PON_RESET,
                  "restart plan must trigger PON reset last");
            check(plan.steps[pos + 1u].reset_type == POWER_POLICY_PON_RESET_HARD,
                  "restart trigger step must carry the hard reset type");
            check(!plan.steps[pos + 1u].fallback,
                  "restart trigger step must not be marked fallback");
        }
        /* Unused slots must be deterministically cleared, not sentinel garbage. */
        for (pos = plan.step_count; pos < POWER_POLICY_MAX_PLAN_STEPS; pos++) {
            check(plan.steps[pos].fallback == false &&
                      plan.steps[pos].pon_reason == POWER_POLICY_PON_REASON_NONE &&
                      plan.steps[pos].kind == POWER_POLICY_STEP_SET_PON_REASON,
                  "unused restart plan slots must be cleared deterministically");
        }
    }

    plan.kind = POWER_POLICY_PLAN_HALT;
    plan.step_count = 7u;
    plan.steps[0].kind = POWER_POLICY_STEP_TRIGGER_PON_RESET;
    plan.steps[0].pon_reason = 0x12345678u;
    check(power_policy_plan_restart((enum power_policy_restart_mode)99, &plan) ==
              POWER_POLICY_ERR_UNKNOWN_MODE,
          "invalid restart mode must be rejected by plan builder");
    check(plan.kind == POWER_POLICY_PLAN_HALT && plan.step_count == 7u &&
              plan.steps[0].kind == POWER_POLICY_STEP_TRIGGER_PON_RESET &&
              plan.steps[0].pon_reason == 0x12345678u,
          "failed restart plan build must leave out_plan untouched");
    check(power_policy_plan_restart(POWER_POLICY_RESTART_NORMAL, NULL) ==
              POWER_POLICY_ERR_INVALID_ARGUMENT,
          "NULL out_plan must be rejected by restart plan builder");
}

static void test_halt_plan(void)
{
    struct power_policy_plan plan;

    memset(&plan, 0xaa, sizeof(plan));
    check(power_policy_plan_halt(&plan) == POWER_POLICY_OK,
          "halt plan builder must succeed with a valid out_plan");
    check(plan.kind == POWER_POLICY_PLAN_HALT,
          "halt plan must be marked POWER_POLICY_PLAN_HALT");
    check(plan.step_count == 4u,
          "halt plan must contain primary shutdown pair and fallback hard-reset pair");

    check(plan.steps[0].kind == POWER_POLICY_STEP_SET_PON_RESET_TYPE &&
              plan.steps[0].reset_type == POWER_POLICY_PON_RESET_SHUTDOWN &&
              !plan.steps[0].fallback,
          "halt plan must set shutdown reset type first as primary phase per pinned pm8941-pwrkey.c:117-120");
    check(plan.steps[1].kind == POWER_POLICY_STEP_TRIGGER_PON_RESET &&
              plan.steps[1].reset_type == POWER_POLICY_PON_RESET_SHUTDOWN &&
              !plan.steps[1].fallback,
          "halt plan must trigger the primary shutdown reset before any fallback");
    check(plan.steps[2].kind == POWER_POLICY_STEP_SET_PON_RESET_TYPE &&
              plan.steps[2].reset_type == POWER_POLICY_PON_RESET_HARD &&
              plan.steps[2].fallback,
          "halt plan fallback must set hard reset type after primary shutdown per pinned pm8941-pwrkey.c:121-127");
    check(plan.steps[3].kind == POWER_POLICY_STEP_TRIGGER_PON_RESET &&
              plan.steps[3].reset_type == POWER_POLICY_PON_RESET_HARD &&
              plan.steps[3].fallback,
          "halt plan fallback must trigger hard reset last and be marked fallback");

    check(power_policy_plan_halt(NULL) == POWER_POLICY_ERR_INVALID_ARGUMENT,
          "NULL out_plan must be rejected by halt plan builder");
}

int main(void)
{
    test_parse_restart_mode();
    test_pon_spare_reason();
    test_pon_reset_type();
    test_restart_plan();
    test_halt_plan();

    if (failures != 0) {
        fprintf(stderr, "power_policy_host: %d check(s) failed\n", failures);
        return 1;
    }
    printf("power_policy_host: all checks passed\n");
    return 0;
}
