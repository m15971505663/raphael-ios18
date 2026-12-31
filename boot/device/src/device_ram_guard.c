/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Device boot-chain RAM watchdog guard IO glue (T-M1-37).
 *
 * Links the portable sm8150_ram_guard core into the debug boot chain with
 * physical (MMU-off) SPMI/MMIO access:
 *   - SPMI PMIC arbiter windows come from the generated ram_guard_board.h
 *     (boards/raphael/board.toml [power]); sm8150_platform_backend.c
 *     performs the v5 transport/APID map/ownership checks.
 *   - Watchdog MMIO writes are direct volatile physical stores because the
 *     boot chain runs with the MMU off (Device-nGnRnE), same as the
 *     early-stage framebuffer writer (boot/device/build.py notes).
 *   - delay/barrier use the ARM generic timer and dsb sy.
 */
#include "raphael_device_ram_guard.h"

#include "sm8150_platform.h"
#include "sm8150_platform_backend.h"
#include "sm8150_ram_guard.h"

#include "ram_guard_board.h"

#ifndef RAPHAEL_RAM_GUARD_TIMEOUT_S
#error "device_ram_guard.c requires RAPHAEL_RAM_GUARD_TIMEOUT_S from build.py"
#endif

static uint64_t ram_guard_read_cntpct(void)
{
    uint64_t value;

    __asm__ volatile("mrs %0, cntpct_el0" : "=r"(value));
    return value;
}

static uint64_t ram_guard_read_cntfrq(void)
{
    uint64_t value;

    __asm__ volatile("mrs %0, cntfrq_el0" : "=r"(value));
    return value;
}

static int ram_guard_delay_us(void *ctx, uint32_t microseconds)
{
    uint64_t frequency;
    uint64_t ticks;
    uint64_t start;
    uint64_t elapsed;

    (void)ctx;
    frequency = ram_guard_read_cntfrq();
    if (frequency == 0u) {
        return -1;
    }
    if (microseconds == 0u) {
        return 0;
    }
    if (frequency > 0xffffffffffffffffull / (uint64_t)microseconds) {
        return -1;
    }
    ticks = (frequency * (uint64_t)microseconds) / 1000000ull;
    if (ticks > 0x7fffffffffffffffull) {
        return -1;
    }
    start = ram_guard_read_cntpct();
    elapsed = 0u;
    while (elapsed < ticks) {
        elapsed = ram_guard_read_cntpct() - start;
    }
    return 0;
}

static int ram_guard_spmi_read(void *ctx, uint8_t usid, uint16_t addr,
                               uint8_t *buf, size_t len)
{
    struct sm8150_spmi_arb_state *state =
        (struct sm8150_spmi_arb_state *)ctx;

    /* The backend derives the byte count from len and only range-checks
     * opcode (0x38..0x3f read, 0x30..0x37 write; sm8150_platform_backend.c:
     * 276-285,335-351), so 1-byte accesses use the ext-read/write opcode. */
    return sm8150_spmi_arb_read(state, (uint8_t)PLATFORM_SPMI_CMD_EXT_READL,
                                usid, addr, buf, len) ==
                   SM8150_SPMI_ARB_OK
               ? 0
               : -1;
}

static int ram_guard_spmi_write(void *ctx, uint8_t usid, uint16_t addr,
                                const uint8_t *data, size_t len)
{
    struct sm8150_spmi_arb_state *state =
        (struct sm8150_spmi_arb_state *)ctx;

    return sm8150_spmi_arb_write(state, (uint8_t)PLATFORM_SPMI_CMD_EXT_WRITEL,
                                 usid, addr, data, len) ==
                   SM8150_SPMI_ARB_OK
               ? 0
               : -1;
}

static int ram_guard_write32(void *ctx, uint64_t addr, uint32_t value)
{
    (void)ctx;
    /* MMU off (Device-nGnRnE): physical MMIO is directly addressable. */
    *(volatile uint32_t *)(uintptr_t)addr = value;
    return 0;
}

static int ram_guard_delay_range(void *ctx, uint32_t min_us,
                                 uint32_t max_us)
{
    if (min_us > max_us) {
        return -1;
    }
    /* Early boot single-threaded wait: use the upper bound (matches
     * sm8150_platform_backend.c platform_backend_delay). */
    return ram_guard_delay_us(ctx, max_us) == 0 ? 0 : -1;
}

static int ram_guard_barrier(void *ctx)
{
    (void)ctx;
    __asm__ volatile("dsb sy" ::: "memory");
    __asm__ volatile("isb" ::: "memory");
    return 0;
}

int raphael_device_ram_guard_arm_pre_jump(void)
{
    struct sm8150_spmi_arb_state state;
    struct sm8150_spmi_arb_hw hw;
    struct sm8150_ram_guard_io io;
    uint8_t *byte;
    size_t index;

    byte = (uint8_t *)&state;
    for (index = 0u; index < sizeof state; index++) {
        byte[index] = 0u;
    }
    byte = (uint8_t *)&hw;
    for (index = 0u; index < sizeof hw; index++) {
        byte[index] = 0u;
    }
    byte = (uint8_t *)&io;
    for (index = 0u; index < sizeof io; index++) {
        byte[index] = 0u;
    }

    hw.core = (volatile uint32_t *)(uintptr_t)
        RAPHAEL_RAM_GUARD_SPMI_ARB_CORE_BASE;
    hw.core_size = RAPHAEL_RAM_GUARD_SPMI_ARB_CORE_SIZE;
    hw.chnls = (volatile uint32_t *)(uintptr_t)
        RAPHAEL_RAM_GUARD_SPMI_ARB_CHNLS_BASE;
    hw.chnls_size = RAPHAEL_RAM_GUARD_SPMI_ARB_CHNLS_SIZE;
    hw.obsrvr = (volatile uint32_t *)(uintptr_t)
        RAPHAEL_RAM_GUARD_SPMI_ARB_OBSRVR_BASE;
    hw.obsrvr_size = RAPHAEL_RAM_GUARD_SPMI_ARB_OBSRVR_SIZE;
    hw.cnfg = (volatile uint32_t *)(uintptr_t)
        RAPHAEL_RAM_GUARD_SPMI_ARB_CNFG_BASE;
    hw.cnfg_size = RAPHAEL_RAM_GUARD_SPMI_ARB_CNFG_SIZE;
    hw.ee = RAPHAEL_RAM_GUARD_SPMI_ARB_EE;
    hw.delay_us = ram_guard_delay_us;
    hw.delay_ctx = NULL;
    if (sm8150_spmi_arb_init(&state, &hw) != SM8150_SPMI_ARB_OK) {
        return -1;
    }

    io.ctx = &state;
    io.spmi_read = ram_guard_spmi_read;
    io.spmi_write = ram_guard_spmi_write;
    io.write32 = ram_guard_write32;
    io.delay_us = ram_guard_delay_range;
    io.barrier = ram_guard_barrier;
    if (sm8150_ram_guard_arm(&io, SM8150_RAM_GUARD_WDT_BASE,
                             (uint32_t)RAPHAEL_RAM_GUARD_TIMEOUT_S) !=
        SM8150_RAM_GUARD_OK) {
        return -1;
    }
    return 0;
}
