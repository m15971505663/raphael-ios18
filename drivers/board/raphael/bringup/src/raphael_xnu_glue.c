/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * XNU glue for raphael bring-up (T-M1-24): maps physical windows with
 * ml_io_map, wraps XNU delay() as the microsecond delay callback and binds
 * the real SMC conduit; exposes the raphael_kernel_bringup entry called by
 * the minimal XNU arm_init patch (osfmk/arm/arm_init.c).
 *
 * XNU symbols used (pinned xnu-11215.81.4 commit):
 *   - ml_io_map(phys_addr, size): osfmk/arm64/machine_routines.c:1788-1794,
 *     declared osfmk/arm/machine_routines.h:597-606; early-boot mapping path
 *     osfmk/arm/io_map.c:88-135 (startup_phase < STARTUP_SUB_KMEM uses
 *     virtual_space_start + pmap_map_bd, so the arm_init hook point after
 *     arm_vm_init() and before machine_startup() is valid).
 *   - delay(usec): osfmk/kern/clock.c:1632-1636, declared
 *     osfmk/kern/clock.h:337; timebase is initialized before the arm_init
 *     hook point (cpu_timebase_init(TRUE) at osfmk/arm/arm_init.c:650).
 * This file is compiled in macOS kernel CI (-mkernel arm64e); host tests
 * compile the orchestrator source without linking these XNU symbols.
 */
#include "raphael_bringup.h"

#include "sm8150_cpu_backend.h"

extern uint64_t ml_io_map(uint64_t phys_addr, uint64_t size);
extern void delay(int usec);

static int xnu_map_mmio(void *ctx, uint64_t phys, uint64_t size,
                        volatile uint32_t **out)
{
    uint64_t mapped;

    (void)ctx;
    if (out == NULL || size == 0u) {
        return 1;
    }
    *out = NULL;
    mapped = ml_io_map(phys, size);
    if (mapped == 0u) {
        return 1;
    }
    *out = (volatile uint32_t *)(uintptr_t)mapped;
    return 0;
}

static int xnu_delay_us(void *ctx, uint32_t microseconds)
{
    (void)ctx;
    if (microseconds > 0x7fffffffu) {
        return 1;
    }
    delay((int)microseconds);
    return 0;
}

int raphael_kernel_bringup(struct raphael_xnu_boot_args *args)
{
    struct raphael_bringup_ops ops;

    ops.ctx = NULL;
    ops.map_mmio = xnu_map_mmio;
    ops.delay_us = xnu_delay_us;
    ops.psci_call = sm8150_cpu_smc_call;
    return (int)raphael_bringup_init(&ops, args);
}
