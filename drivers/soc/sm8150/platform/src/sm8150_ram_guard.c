/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable SM8150/raphael RAM-only auto-fastboot watchdog guard core
 * (T-M1-36). See include/sm8150_ram_guard.h for the contract and pinned
 * source citations.
 *
 * Translation unit rules: C11 only, no libc, no global mutable state, no
 * direct MMIO. Every hardware access uses struct sm8150_ram_guard_io
 * callbacks. Failures abort the remaining sequence, attempt the watchdog
 * disarm sequence and propagate the original error; nothing is retried.
 */
#include <stdbool.h>

#include "sm8150_ram_guard.h"

#include "power_policy.h"
#include "sm8150_platform.h"

/* PON enable bit mask (pm8941-pwrkey.c:41, bit 7). */
#define RAM_GUARD_PON_ENABLE_MASK \
    (1u << PLATFORM_PON_RESET_ENABLE_BIT)

static bool ram_guard_io_valid(const struct sm8150_ram_guard_io *io)
{
    return io != NULL && io->spmi_read != NULL && io->spmi_write != NULL &&
           io->write32 != NULL && io->delay_us != NULL &&
           io->barrier != NULL;
}

static bool ram_guard_wdt_base_valid(uint64_t wdt_base)
{
    return wdt_base != 0u && (wdt_base & 3u) == 0u;
}

/*
 * PON_SOFT_RB_SPARE masked read-modify-write: qcom-pon.c:15-18,37-40 and
 * src/sm8150_platform.c:238-265. Reject a reason that does not fit the
 * masked field instead of truncating it.
 */
static enum sm8150_ram_guard_status
ram_guard_set_pon_spare_reason(const struct sm8150_ram_guard_io *io,
                               uint32_t reason)
{
    uint32_t mask;
    uint32_t shifted;
    uint8_t old_value = 0u;
    uint8_t new_value;
    uint16_t addr;

    if (PLATFORM_PON_SPARE_TOP_BIT < PLATFORM_PON_SPARE_REASON_SHIFT ||
        PLATFORM_PON_SPARE_TOP_BIT > 7u) {
        return SM8150_RAM_GUARD_ERR_INVALID_ARGUMENT;
    }
    mask = ((1u << (PLATFORM_PON_SPARE_TOP_BIT + 1u)) - 1u) &
           ~((1u << PLATFORM_PON_SPARE_REASON_SHIFT) - 1u);
    if (reason > (mask >> PLATFORM_PON_SPARE_REASON_SHIFT)) {
        return SM8150_RAM_GUARD_ERR_INVALID_ARGUMENT;
    }
    shifted = reason << PLATFORM_PON_SPARE_REASON_SHIFT;
    if ((shifted & ~mask) != 0u) {
        return SM8150_RAM_GUARD_ERR_INVALID_ARGUMENT;
    }
    addr = (uint16_t)(PLATFORM_PON_BASE + PLATFORM_PON_SPARE_OFFSET);
    if (io->spmi_read(io->ctx, PLATFORM_PM8150_USID, addr, &old_value, 1u) !=
        0) {
        return SM8150_RAM_GUARD_ERR_SPMI;
    }
    new_value =
        (uint8_t)((old_value & (uint8_t)~mask) | (uint8_t)shifted);
    if (io->spmi_write(io->ctx, PLATFORM_PM8150_USID, addr, &new_value, 1u) !=
        0) {
        return SM8150_RAM_GUARD_ERR_SPMI;
    }
    return SM8150_RAM_GUARD_OK;
}

/*
 * Semantic reset type to PON_PS_HOLD_RST_CTL low-nibble encoding,
 * mirroring src/sm8150_platform.c:268-292 and pm8941-pwrkey.c:42-45.
 */
static enum sm8150_ram_guard_status
ram_guard_reset_type_value(enum power_policy_pon_reset_type type,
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
        return SM8150_RAM_GUARD_ERR_INVALID_ARGUMENT;
    }
    if ((value & (uint8_t)~PLATFORM_PON_RESET_TYPE_MASK) != 0u) {
        return SM8150_RAM_GUARD_ERR_INVALID_ARGUMENT;
    }
    *out_value = value;
    return SM8150_RAM_GUARD_OK;
}

/*
 * PON reset-type programming without platform_state:
 * pm8941-pwrkey.c:95-145 and src/sm8150_platform.c:293-333.
 *   1. read PON_REV2 and select the enable register (rev 0 -> RST_CTL,
 *      other revisions -> RST_CTL2, pm8941-pwrkey.c:95-99)
 *   2. clear the PS_HOLD enable bit
 *   3. delay the pinned 100..1000 us range
 *   4. update the reset type nibble in PON_PS_HOLD_RST_CTL
 *   5. re-set the PS_HOLD enable bit
 */
static enum sm8150_ram_guard_status
ram_guard_program_pon_reset_type(const struct sm8150_ram_guard_io *io,
                                 enum power_policy_pon_reset_type type)
{
    uint8_t type_value;
    uint8_t pon_rev2 = 0u;
    uint8_t reg_value;
    uint8_t updated;
    uint16_t rev2_addr;
    uint16_t reset_ctl_addr;
    uint16_t enable_offset;
    uint16_t enable_reg;
    enum sm8150_ram_guard_status status;

    status = ram_guard_reset_type_value(type, &type_value);
    if (status != SM8150_RAM_GUARD_OK) {
        return status;
    }
    rev2_addr = (uint16_t)(PLATFORM_PON_BASE + PLATFORM_PON_REV2_OFFSET);
    if (io->spmi_read(io->ctx, PLATFORM_PM8150_USID, rev2_addr, &pon_rev2,
                      1u) != 0) {
        return SM8150_RAM_GUARD_ERR_SPMI;
    }
    enable_offset = pon_rev2 == 0u
                        ? (uint16_t)PLATFORM_PON_RESET_CTL_OFFSET
                        : (uint16_t)PLATFORM_PON_RESET_CTL2_OFFSET;
    enable_reg = (uint16_t)(PLATFORM_PON_BASE + enable_offset);
    reset_ctl_addr =
        (uint16_t)(PLATFORM_PON_BASE + PLATFORM_PON_RESET_CTL_OFFSET);

    if (io->spmi_read(io->ctx, PLATFORM_PM8150_USID, enable_reg, &reg_value,
                      1u) != 0) {
        return SM8150_RAM_GUARD_ERR_SPMI;
    }
    updated = (uint8_t)(reg_value & (uint8_t)~RAM_GUARD_PON_ENABLE_MASK);
    if (io->spmi_write(io->ctx, PLATFORM_PM8150_USID, enable_reg, &updated,
                       1u) != 0) {
        return SM8150_RAM_GUARD_ERR_SPMI;
    }
    if (io->delay_us(io->ctx, PLATFORM_PON_ENABLE_DELAY_MIN_US,
                     PLATFORM_PON_ENABLE_DELAY_MAX_US) != 0) {
        return SM8150_RAM_GUARD_ERR_DELAY;
    }
    if (io->spmi_read(io->ctx, PLATFORM_PM8150_USID, reset_ctl_addr,
                      &reg_value, 1u) != 0) {
        return SM8150_RAM_GUARD_ERR_SPMI;
    }
    updated = (uint8_t)((reg_value & (uint8_t)~PLATFORM_PON_RESET_TYPE_MASK) |
                        (uint8_t)(type_value & PLATFORM_PON_RESET_TYPE_MASK));
    if (io->spmi_write(io->ctx, PLATFORM_PM8150_USID, reset_ctl_addr,
                       &updated, 1u) != 0) {
        return SM8150_RAM_GUARD_ERR_SPMI;
    }
    if (io->spmi_read(io->ctx, PLATFORM_PM8150_USID, enable_reg, &reg_value,
                      1u) != 0) {
        return SM8150_RAM_GUARD_ERR_SPMI;
    }
    updated = (uint8_t)(reg_value | (uint8_t)RAM_GUARD_PON_ENABLE_MASK);
    if (io->spmi_write(io->ctx, PLATFORM_PM8150_USID, enable_reg, &updated,
                       1u) != 0) {
        return SM8150_RAM_GUARD_ERR_SPMI;
    }
    return SM8150_RAM_GUARD_OK;
}

static enum sm8150_ram_guard_status
ram_guard_wdt_disarm_sequence(const struct sm8150_ram_guard_io *io,
                              uint64_t wdt_base)
{
    uint32_t value = SM8150_RAM_GUARD_WDT_DISABLE;

    if (io->write32(io->ctx, wdt_base + SM8150_RAM_GUARD_WDT_EN_OFFSET,
                    value) != 0) {
        return SM8150_RAM_GUARD_ERR_WDT_IO;
    }
    if (io->barrier(io->ctx) != 0) {
        return SM8150_RAM_GUARD_ERR_BARRIER;
    }
    return SM8150_RAM_GUARD_OK;
}

static void ram_guard_rollback_wdt(const struct sm8150_ram_guard_io *io,
                                   uint64_t wdt_base)
{
    (void)ram_guard_wdt_disarm_sequence(io, wdt_base);
}

static enum sm8150_ram_guard_status
ram_guard_wdt_write32(const struct sm8150_ram_guard_io *io, uint64_t wdt_base,
                      uint32_t offset, uint32_t value)
{
    if (io->write32(io->ctx, wdt_base + (uint64_t)offset, value) != 0) {
        return SM8150_RAM_GUARD_ERR_WDT_IO;
    }
    return SM8150_RAM_GUARD_OK;
}

/*
 * qcom-wdt.c:75-85 qcom_wdt_start with pretimeout == 0 (bark == bite):
 * disable -> reset -> bark time -> bite time -> enable -> barrier.
 */
static enum sm8150_ram_guard_status
ram_guard_wdt_arm_sequence(const struct sm8150_ram_guard_io *io,
                           uint64_t wdt_base, uint32_t timeout_s)
{
    uint32_t ticks = (uint32_t)sm8150_ram_guard_timeout_ticks(timeout_s);
    enum sm8150_ram_guard_status status;

    status = ram_guard_wdt_write32(io, wdt_base,
                                   SM8150_RAM_GUARD_WDT_EN_OFFSET,
                                   SM8150_RAM_GUARD_WDT_DISABLE);
    if (status != SM8150_RAM_GUARD_OK) {
        ram_guard_rollback_wdt(io, wdt_base);
        return status;
    }
    status = ram_guard_wdt_write32(io, wdt_base,
                                   SM8150_RAM_GUARD_WDT_RST_OFFSET,
                                   SM8150_RAM_GUARD_WDT_RST_VALUE);
    if (status != SM8150_RAM_GUARD_OK) {
        ram_guard_rollback_wdt(io, wdt_base);
        return status;
    }
    status = ram_guard_wdt_write32(io, wdt_base,
                                   SM8150_RAM_GUARD_WDT_BARK_TIME_OFFSET,
                                   ticks);
    if (status != SM8150_RAM_GUARD_OK) {
        ram_guard_rollback_wdt(io, wdt_base);
        return status;
    }
    status = ram_guard_wdt_write32(io, wdt_base,
                                   SM8150_RAM_GUARD_WDT_BITE_TIME_OFFSET,
                                   ticks);
    if (status != SM8150_RAM_GUARD_OK) {
        ram_guard_rollback_wdt(io, wdt_base);
        return status;
    }
    status = ram_guard_wdt_write32(io, wdt_base,
                                   SM8150_RAM_GUARD_WDT_EN_OFFSET,
                                   SM8150_RAM_GUARD_WDT_ENABLE);
    if (status != SM8150_RAM_GUARD_OK) {
        ram_guard_rollback_wdt(io, wdt_base);
        return status;
    }
    if (io->barrier(io->ctx) != 0) {
        ram_guard_rollback_wdt(io, wdt_base);
        return SM8150_RAM_GUARD_ERR_BARRIER;
    }
    return SM8150_RAM_GUARD_OK;
}

uint32_t sm8150_ram_guard_max_timeout_s(void)
{
    return SM8150_RAM_GUARD_MAX_TIMEOUT_S;
}

uint64_t sm8150_ram_guard_timeout_ticks(uint32_t timeout_s)
{
    return (uint64_t)timeout_s * (uint64_t)SM8150_RAM_GUARD_SLEEP_CLK_HZ;
}

enum sm8150_ram_guard_status
sm8150_ram_guard_arm(const struct sm8150_ram_guard_io *io, uint64_t wdt_base,
                     uint32_t timeout_s)
{
    struct power_policy_plan plan;
    enum power_policy_status policy_status;
    enum sm8150_ram_guard_status status;
    size_t index;
    bool saw_reset_type = false;

    if (!ram_guard_io_valid(io) || !ram_guard_wdt_base_valid(wdt_base) ||
        timeout_s < 1u ||
        timeout_s > SM8150_RAM_GUARD_MAX_TIMEOUT_S) {
        return SM8150_RAM_GUARD_ERR_INVALID_ARGUMENT;
    }

    policy_status =
        power_policy_plan_restart(POWER_POLICY_RESTART_BOOTLOADER, &plan);
    if (policy_status != POWER_POLICY_OK ||
        plan.kind != POWER_POLICY_PLAN_RESTART ||
        plan.step_count > POWER_POLICY_MAX_PLAN_STEPS) {
        return SM8150_RAM_GUARD_ERR_POLICY;
    }

    for (index = 0u; index < plan.step_count; index++) {
        const struct power_policy_step *step = &plan.steps[index];

        switch (step->kind) {
        case POWER_POLICY_STEP_SET_PON_REASON:
            status = ram_guard_set_pon_spare_reason(io, step->pon_reason);
            if (status != SM8150_RAM_GUARD_OK) {
                ram_guard_rollback_wdt(io, wdt_base);
                return status;
            }
            break;
        case POWER_POLICY_STEP_SET_PON_RESET_TYPE:
            status = ram_guard_program_pon_reset_type(io, step->reset_type);
            if (status != SM8150_RAM_GUARD_OK) {
                ram_guard_rollback_wdt(io, wdt_base);
                return status;
            }
            saw_reset_type = true;
            break;
        case POWER_POLICY_STEP_TRIGGER_PON_RESET:
            /* RAM-only guard: never trigger an immediate PON reset. */
            break;
        default:
            ram_guard_rollback_wdt(io, wdt_base);
            return SM8150_RAM_GUARD_ERR_POLICY;
        }
    }
    if (!saw_reset_type) {
        ram_guard_rollback_wdt(io, wdt_base);
        return SM8150_RAM_GUARD_ERR_POLICY;
    }
    return ram_guard_wdt_arm_sequence(io, wdt_base, timeout_s);
}

enum sm8150_ram_guard_status
sm8150_ram_guard_disarm(const struct sm8150_ram_guard_io *io,
                        uint64_t wdt_base)
{
    if (!ram_guard_io_valid(io) || !ram_guard_wdt_base_valid(wdt_base)) {
        return SM8150_RAM_GUARD_ERR_INVALID_ARGUMENT;
    }
    return ram_guard_wdt_disarm_sequence(io, wdt_base);
}
