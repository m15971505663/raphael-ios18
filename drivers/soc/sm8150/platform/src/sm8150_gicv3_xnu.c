/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * XNU static-link glue for the SM8150 GICv3 Group 1 NS virtual-timer module
 * (T-M1-79). Compiled only into the macOS kernel object set (-arch arm64e
 * -mkernel, kernel/ci_modules.py) and linked into kernel.macho via the
 * external-module link hook; the XNU pe_fiq.c/sleh.c core/0014 patch calls
 * the three exported entry points.
 *
 * XNU symbols used:
 *   - ml_io_map(phys_addr, size): osfmk/arm64/machine_routines.c:1788-1794;
 *     exported from kernel.macho (docs/gic-timer-route-analysis.md:95), same
 *     extern pattern as drivers/board/raphael/bringup/src/raphael_xnu_glue.c.
 *   - ICC and MPIDR_EL1/CNTVCT_EL0/CNTFRQ_EL0 system registers through
 *     __builtin_arm_rsr64/__builtin_arm_wsr64 (pexpert/arm/pe_fiq.c and
 *     osfmk/arm64/sleh.c use the same builtins).
 *
 * Call context: sm8150_gicv3_fiq_init() runs on the boot CPU before other
 * cores start (T-M1-80 owns per-CPU redistributor work), so a simple
 * initialized flag without locks is sufficient.
 */
#include "sm8150_gicv3.h"

#include <stddef.h>

#if defined(__aarch64__) || defined(__arm64__)

extern uint64_t ml_io_map(uint64_t phys_addr, uint64_t size);

/* Injected transport context; the callbacks below address registers purely
 * through the (base_va, offset) pair, so the context carries no state. */
static uint8_t sm8150_gicv3_mmio_context;

static volatile uint32_t sm8150_gicv3_initialized = 0u;
static volatile uint32_t sm8150_gicv3_timer_irq_count_value = 0u;
static uint64_t sm8150_gicv3_gicd_va = 0u;
static uint64_t sm8150_gicv3_gicr_va = 0u;
static uint64_t sm8150_gicv3_gicr_pe_va = 0u;

static void sm8150_gicv3_isb(void)
{
    __asm__ volatile("isb sy" ::: "memory");
}

static void sm8150_gicv3_dsb(void)
{
    __asm__ volatile("dsb sy" ::: "memory");
}

static int sm8150_gicv3_mmio_read32(void *ctx, uint64_t base_va,
                                    uint32_t offset, uint32_t *value)
{
    (void)ctx;
    if (value == NULL) {
        return 1;
    }
    *value = *(volatile uint32_t *)(uintptr_t)(base_va + offset);
    return 0;
}

static int sm8150_gicv3_mmio_write32(void *ctx, uint64_t base_va,
                                     uint32_t offset, uint32_t value)
{
    (void)ctx;
    *(volatile uint32_t *)(uintptr_t)(base_va + offset) = value;
    sm8150_gicv3_dsb();
    return 0;
}

static int sm8150_gicv3_mmio_read64(void *ctx, uint64_t base_va,
                                    uint32_t offset, uint64_t *value)
{
    (void)ctx;
    if (value == NULL) {
        return 1;
    }
    /* One 64-bit load for GICR_TYPER, not two 32-bit halves. */
    *value = *(volatile uint64_t *)(uintptr_t)(base_va + offset);
    return 0;
}

static uint64_t sm8150_gicv3_read_counter_ticks(void)
{
    return __builtin_arm_rsr64("CNTVCT_EL0");
}

static uint64_t sm8150_gicv3_read_counter_freq(void)
{
    return __builtin_arm_rsr64("CNTFRQ_EL0");
}

static int sm8150_gicv3_cpu_interface_init(void)
{
    uint64_t sre;
    uint64_t icc_ctlr;

    /* Enable system-register interface and confirm SRE stuck. */
    sre = __builtin_arm_rsr64("ICC_SRE_EL1");
    sre |= 0x1u;
    __builtin_arm_wsr64("ICC_SRE_EL1", sre);
    sm8150_gicv3_isb();
    sre = __builtin_arm_rsr64("ICC_SRE_EL1");
    if ((sre & 0x1u) == 0u) {
        return SM8150_GICV3_ERR_SRE;
    }

    __builtin_arm_wsr64("ICC_BPR1_EL1", 0ull);
    __builtin_arm_wsr64("ICC_PMR_EL1", 0xFFull);

    /* EOIMode = bit 1 (0x2): clearing it makes one ICC_EOIR1_EL1 write do
     * priority drop + deactivate (pinned Linux arm-gic-v3.h:548-551
     * ICC_CTLR_EL1_EOImode_SHIFT = 1; pe_fiq.c's ICC_CTLR_EOIMODE 0x1 is
     * bit 0 CBPR and must not be used here). */
    icc_ctlr = __builtin_arm_rsr64("ICC_CTLR_EL1");
    icc_ctlr &= ~0x2ull;
    __builtin_arm_wsr64("ICC_CTLR_EL1", icc_ctlr);
    sm8150_gicv3_isb();

    /* Group 1 NS enable only; ICC_IGRPEN0_EL1 stays off so Group 0 (ATF
     * Secure FIQ) routing is untouched. */
    __builtin_arm_wsr64("ICC_IGRPEN1_EL1", 1ull);
    sm8150_gicv3_isb();
    return 0;
}

int sm8150_gicv3_fiq_init(void)
{
    static const struct sm8150_gicv3_config config = {
        SM8150_GICV3_GICD_PA_DEFAULT,
        SM8150_GICV3_GICD_SIZE_DEFAULT,
        SM8150_GICV3_GICR_PA_DEFAULT,
        SM8150_GICV3_GICR_SIZE_DEFAULT,
        SM8150_GICV3_VTIMER_INTID_DEFAULT,
    };
    static const struct sm8150_gicv3_mmio_ops ops = {
        &sm8150_gicv3_mmio_context,
        sm8150_gicv3_mmio_read32,
        sm8150_gicv3_mmio_write32,
        sm8150_gicv3_mmio_read64,
    };
    const uint64_t tick_hz = sm8150_gicv3_read_counter_freq();
    const uint64_t now_ticks = sm8150_gicv3_read_counter_ticks();
    const uint64_t mpidr = __builtin_arm_rsr64("MPIDR_EL1") & 0xFFFFull;
    uint64_t pe_offset = 0u;
    int rc;

    /* Single boot-CPU context; later calls are no-ops until T-M1-80 adds
     * per-CPU redistributor handling. */
    if (sm8150_gicv3_initialized != 0u) {
        return 0;
    }

    if (tick_hz == 0u) {
        return SM8150_GICV3_ERR_ARGS;
    }

    sm8150_gicv3_gicd_va = ml_io_map(config.gicd_pa, config.gicd_size);
    if (sm8150_gicv3_gicd_va == 0u) {
        return SM8150_GICV3_ERR_MMIO;
    }
    sm8150_gicv3_gicr_va = ml_io_map(config.gicr_pa, config.gicr_size);
    if (sm8150_gicv3_gicr_va == 0u) {
        return SM8150_GICV3_ERR_MMIO;
    }

    rc = sm8150_gicv3_gicd_configure(&config, &ops, ops.ctx,
                                     sm8150_gicv3_gicd_va, now_ticks,
                                     tick_hz);
    if (rc != 0) {
        return rc;
    }

    rc = sm8150_gicv3_gicr_prepare_pe(&config, &ops, ops.ctx, mpidr,
                                      sm8150_gicv3_gicr_va, &pe_offset);
    if (rc != 0) {
        return rc;
    }
    rc = sm8150_gicv3_gicr_configure(&config, &ops, ops.ctx,
                                     sm8150_gicv3_gicr_va + pe_offset,
                                     now_ticks, tick_hz);
    if (rc != 0) {
        return rc;
    }

    rc = sm8150_gicv3_cpu_interface_init();
    if (rc != 0) {
        return rc;
    }

    sm8150_gicv3_isb();
    sm8150_gicv3_gicr_pe_va = sm8150_gicv3_gicr_va + pe_offset;
    sm8150_gicv3_initialized = 1u;
    return 0;
}

uint32_t sm8150_gicv3_irq_ack(void)
{
    uint64_t iar = __builtin_arm_rsr64("ICC_IAR1_EL1");
    uint32_t intid = (uint32_t)(iar & SM8150_GICV3_IAR_INTID_MASK);

    sm8150_gicv3_isb();
    if (intid == SM8150_GICV3_VTIMER_INTID_DEFAULT) {
        /* Guard probe counter: proves the vtimer PPI keeps firing. */
        sm8150_gicv3_timer_irq_count_value++;
    }
    return intid;
}

void sm8150_gicv3_irq_eoi(uint32_t intid)
{
    __builtin_arm_wsr64("ICC_EOIR1_EL1", (uint64_t)intid);
    sm8150_gicv3_isb();
}

uint32_t sm8150_gicv3_timer_irq_count(void)
{
    return sm8150_gicv3_timer_irq_count_value;
}


int sm8150_gicv3_enable_ipi_sgi1(void)
{
    uint32_t want = (1u << SM8150_GICV3_VTIMER_INTID_DEFAULT) | (1u << 1);
    volatile uint32_t *isenabler;
    uint32_t readback;

    if (sm8150_gicv3_initialized == 0u || sm8150_gicv3_gicr_pe_va == 0u) {
        return SM8150_GICV3_ERR_ARGS;
    }
    /* GICR ISENABLER0 priority word0 was already set to 0xA0A0A0A0 by
     * gicr_configure and IGROUPR0 set all SGIs/PPIs Group 1; just set the
     * SGI1 enable bit alongside PPI19 and confirm the NS readback. */
    isenabler = (volatile uint32_t *)(uintptr_t)(sm8150_gicv3_gicr_pe_va +
        (uint64_t)SM8150_GICV3_GICR_ISENABLER0_OFFSET);
    sm8150_gicv3_dsb();
    *isenabler = want;
    sm8150_gicv3_dsb();
    readback = *isenabler;
    if (readback != want) {
        return SM8150_GICV3_ERR_ISENABLER;
    }
    return 0;
}

int sm8150_gicv3_send_sgi1(uint64_t target_aff)
{
    uint64_t val = sm8150_gicv3_sgi1r_value(target_aff, 1u);

    __asm__ volatile("dsb ishst" ::: "memory");
    __asm__ volatile("msr ICC_SGI1R_EL1, %0" :: "r"(val) : "memory");
    sm8150_gicv3_isb();
    return 0;
}

#else /* !arm64: host stubs, so compiling this file anywhere stays clean */

int sm8150_gicv3_fiq_init(void)
{
    return SM8150_GICV3_ERR_UNSUPPORTED;
}

uint32_t sm8150_gicv3_irq_ack(void)
{
    return SM8150_GICV3_SPURIOUS_INTID_MAX;
}

void sm8150_gicv3_irq_eoi(uint32_t intid)
{
    (void)intid;
}

uint32_t sm8150_gicv3_timer_irq_count(void)
{
    return 0u;
}


int sm8150_gicv3_enable_ipi_sgi1(void)
{
    return SM8150_GICV3_ERR_UNSUPPORTED;
}

int sm8150_gicv3_send_sgi1(uint64_t target_aff)
{
    (void)target_aff;
    return SM8150_GICV3_ERR_UNSUPPORTED;
}

#endif /* defined(__aarch64__) || defined(__arm64__) */
