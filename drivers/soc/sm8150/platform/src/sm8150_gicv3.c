/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable SM8150 GICv3 Group 1 NS virtual-timer programming state machine
 * (T-M1-79). Freestanding C11: no libc calls, no 64-bit division (the 1 s
 * deadline is a tick-delta comparison against tick_hz), no direct MMIO
 * dereference (transport is injected via struct sm8150_gicv3_mmio_ops) and
 * no global mutable state. Register offsets/fields cite pinned Linux
 * include/linux/irqchip/arm-gic-v3.h; sequence and policies follow the
 * T-M1-79 task card (GICR clear -> priority -> config -> enable-last).
 */
#include "sm8150_gicv3.h"

#include <stddef.h>

static int sm8150_gicv3_read32(const struct sm8150_gicv3_mmio_ops *ops,
                               void *ctx, uint64_t base_va, uint32_t offset,
                               uint32_t *value)
{
    if (ops->read32 == NULL) {
        return SM8150_GICV3_ERR_ARGS;
    }
    if (ops->read32(ctx, base_va, offset, value) != 0) {
        return SM8150_GICV3_ERR_MMIO;
    }
    return 0;
}

static int sm8150_gicv3_write32(const struct sm8150_gicv3_mmio_ops *ops,
                                void *ctx, uint64_t base_va, uint32_t offset,
                                uint32_t value)
{
    if (ops->write32 == NULL) {
        return SM8150_GICV3_ERR_ARGS;
    }
    if (ops->write32(ctx, base_va, offset, value) != 0) {
        return SM8150_GICV3_ERR_MMIO;
    }
    return 0;
}

static int sm8150_gicv3_read64(const struct sm8150_gicv3_mmio_ops *ops,
                               void *ctx, uint64_t base_va, uint32_t offset,
                               uint64_t *value)
{
    if (ops->read64 == NULL) {
        return SM8150_GICV3_ERR_ARGS;
    }
    if (ops->read64(ctx, base_va, offset, value) != 0) {
        return SM8150_GICV3_ERR_MMIO;
    }
    return 0;
}

static int sm8150_gicv3_check_common(const struct sm8150_gicv3_config *cfg,
                                     const struct sm8150_gicv3_mmio_ops *ops,
                                     void *ctx, uint64_t tick_hz)
{
    if (cfg == NULL || ops == NULL || ctx == NULL) {
        return SM8150_GICV3_ERR_ARGS;
    }
    if (ops->read32 == NULL || ops->write32 == NULL || ops->read64 == NULL) {
        return SM8150_GICV3_ERR_ARGS;
    }
    if (tick_hz == 0u) {
        return SM8150_GICV3_ERR_ARGS;
    }
    return 0;
}

int sm8150_gicv3_gicr_prepare_pe(const struct sm8150_gicv3_config *cfg,
                                 const struct sm8150_gicv3_mmio_ops *ops,
                                 void *ctx, uint64_t mpidr,
                                 uint64_t gicr_window_base_va,
                                 uint64_t *pe_offset_out)
{
    const uint32_t target_aff = (uint32_t)(mpidr & 0xFFFFu);
    uint64_t offset;

    if (pe_offset_out == NULL) {
        return SM8150_GICV3_ERR_ARGS;
    }
    *pe_offset_out = 0u;
    if (cfg == NULL || ops == NULL || ctx == NULL) {
        return SM8150_GICV3_ERR_ARGS;
    }
    if (ops->read64 == NULL || gicr_window_base_va == 0u ||
        cfg->gicr_pa == 0u || cfg->gicr_size == 0u) {
        return SM8150_GICV3_ERR_ARGS;
    }

    for (offset = 0u; offset < (uint64_t)cfg->gicr_size;
         offset += (uint64_t)SM8150_GICV3_GICR_PE_STRIDE) {
        uint64_t typer = 0u;
        uint32_t aff;
        int rc = sm8150_gicv3_read64(
            ops, ctx, gicr_window_base_va + offset,
            (uint32_t)SM8150_GICV3_GICR_TYPER_OFFSET, &typer);
        if (rc != 0) {
            return rc;
        }
        aff = (uint32_t)(typer >> SM8150_GICV3_GICR_TYPER_AFF_SHIFT) &
              SM8150_GICV3_GICR_TYPER_AFF_MASK;
        if (aff == target_aff) {
            *pe_offset_out = offset;
            return 0;
        }
        if ((typer & (uint64_t)SM8150_GICV3_GICR_TYPER_LAST_MASK) != 0u) {
            /* Last redistributor reached without a match. */
            return SM8150_GICV3_ERR_NO_PE;
        }
    }
    return SM8150_GICV3_ERR_NO_PE;
}

int sm8150_gicv3_gicr_configure(const struct sm8150_gicv3_config *cfg,
                                const struct sm8150_gicv3_mmio_ops *ops,
                                void *ctx, uint64_t gicr_pe_base_va,
                                uint64_t now_ticks, uint64_t tick_hz)
{
    const uint64_t start_ticks = now_ticks;
    uint32_t waker;
    uint32_t icfgr1;
    uint32_t isenabler;
    uint32_t readback = 0u;
    uint32_t wake_polls = 0u;
    uint32_t field;
    uint32_t word_index;
    int rc;

    rc = sm8150_gicv3_check_common(cfg, ops, ctx, tick_hz);
    if (rc != 0) {
        return rc;
    }
    if (gicr_pe_base_va == 0u || cfg->gicr_pa == 0u || cfg->gicr_size == 0u) {
        return SM8150_GICV3_ERR_ARGS;
    }
    if (cfg->vtimer_intid < SM8150_GICV3_PPI_INTID_MIN ||
        cfg->vtimer_intid > SM8150_GICV3_PPI_INTID_MAX) {
        return SM8150_GICV3_ERR_ARGS;
    }

    /* Wake this PE's redistributor (pinned Linux irq-gic-v3.c
     * gic_init_redistributor wake sequence, rewritten). */
    rc = sm8150_gicv3_read32(ops, ctx, gicr_pe_base_va,
                             SM8150_GICV3_GICR_WAKER_OFFSET, &waker);
    if (rc != 0) {
        return rc;
    }
    waker &= ~(uint32_t)SM8150_GICV3_GICR_WAKER_PROCESSORSLEEP;
    rc = sm8150_gicv3_write32(ops, ctx, gicr_pe_base_va,
                              SM8150_GICV3_GICR_WAKER_OFFSET, waker);
    if (rc != 0) {
        return rc;
    }
    for (;;) {
        rc = sm8150_gicv3_read32(ops, ctx, gicr_pe_base_va,
                                 SM8150_GICV3_GICR_WAKER_OFFSET, &waker);
        if (rc != 0) {
            return rc;
        }
        if ((waker & SM8150_GICV3_GICR_WAKER_CHILDRENASLEEP) == 0u) {
            break;
        }
        wake_polls++;
        /* Dual bounded-poll exit: the 1 s CNTVCT tick window (the hardware
         * deadline, pe_fiq.c:16 GICR_WAKE_TIMEOUT_NS semantics expressed as
         * a division-free tick delta) plus a fixed iteration budget so a
         * frozen injected clock cannot spin forever. */
        if (now_ticks - start_ticks >= tick_hz ||
            wake_polls >= SM8150_GICV3_POLL_MAX_ITERATIONS) {
            return SM8150_GICV3_ERR_WAKER_TIMEOUT;
        }
    }

    /* Banked SGI/PPI frame: all 32 interrupts to Group 1. The NS view may
     * read this back as 0 on real hardware while delivery still works
     * (ios-raphael 0004 note), so no read-back assertion is made here. */
    rc = sm8150_gicv3_write32(ops, ctx, gicr_pe_base_va,
                              SM8150_GICV3_GICR_IGROUPR0_OFFSET, 0xFFFFFFFFu);
    if (rc != 0) {
        return rc;
    }
    /* Clearing (disable + de-pend) must precede the final ISENABLER0
     * enable; only the architectural vtimer PPI is enabled below. */
    rc = sm8150_gicv3_write32(ops, ctx, gicr_pe_base_va,
                              SM8150_GICV3_GICR_ICENABLER0_OFFSET,
                              0xFFFFFFFFu);
    if (rc != 0) {
        return rc;
    }
    rc = sm8150_gicv3_write32(ops, ctx, gicr_pe_base_va,
                              SM8150_GICV3_GICR_ICPENDR0_OFFSET, 0xFFFFFFFFu);
    if (rc != 0) {
        return rc;
    }
    for (word_index = 0u;
         word_index < SM8150_GICV3_GICR_IPRIORITYR0_WORD_COUNT;
         word_index++) {
        rc = sm8150_gicv3_write32(
            ops, ctx, gicr_pe_base_va,
            (uint32_t)(SM8150_GICV3_GICR_IPRIORITYR0_OFFSET +
                       word_index * 4u),
            SM8150_GICV3_PRIO_WORD);
        if (rc != 0) {
            return rc;
        }
    }
    /* PPI 19 config field (ICFGR1 field index vtimer_intid-16) to level
     * trigger (sm8150.dtsi:4604 IRQ_TYPE_LEVEL_LOW). */
    field = (cfg->vtimer_intid - SM8150_GICV3_PPI_INTID_MIN) *
            SM8150_GICV3_GICR_ICFGR1_PPI_FIELD_BITS;
    rc = sm8150_gicv3_read32(ops, ctx, gicr_pe_base_va,
                             SM8150_GICV3_GICR_ICFGR1_OFFSET, &icfgr1);
    if (rc != 0) {
        return rc;
    }
    icfgr1 &= ~(0x3u << field);
    rc = sm8150_gicv3_write32(ops, ctx, gicr_pe_base_va,
                              SM8150_GICV3_GICR_ICFGR1_OFFSET, icfgr1);
    if (rc != 0) {
        return rc;
    }
    /* Enable exactly the vtimer PPI bit (1u << 19 = 0x80000): no SGI bit
     * 1, no GICD SPI. */
    isenabler = 1u << cfg->vtimer_intid;
    rc = sm8150_gicv3_write32(ops, ctx, gicr_pe_base_va,
                              SM8150_GICV3_GICR_ISENABLER0_OFFSET, isenabler);
    if (rc != 0) {
        return rc;
    }
    rc = sm8150_gicv3_read32(ops, ctx, gicr_pe_base_va,
                             SM8150_GICV3_GICR_ISENABLER0_OFFSET, &readback);
    if (rc != 0) {
        return rc;
    }
    if (readback != isenabler) {
        return SM8150_GICV3_ERR_ISENABLER;
    }
    return 0;
}

int sm8150_gicv3_gicd_configure(const struct sm8150_gicv3_config *cfg,
                                const struct sm8150_gicv3_mmio_ops *ops,
                                void *ctx, uint64_t gicd_base_va,
                                uint64_t now_ticks, uint64_t tick_hz)
{
    const uint64_t start_ticks = now_ticks;
    uint32_t pidr2 = 0u;
    uint32_t ctlr;
    uint32_t rwp_polls = 0u;
    int rc;

    rc = sm8150_gicv3_check_common(cfg, ops, ctx, tick_hz);
    if (rc != 0) {
        return rc;
    }
    if (gicd_base_va == 0u || cfg->gicd_pa == 0u || cfg->gicd_size == 0u) {
        return SM8150_GICV3_ERR_ARGS;
    }

    /* GICv3 architecture check before any write (pinned Linux
     * arm-gic-v3.h:100-101 GIC_PIDR2_ARCH_MASK/GIC_PIDR2_ARCH_GICV3). */
    rc = sm8150_gicv3_read32(ops, ctx, gicd_base_va,
                             SM8150_GICV3_GICD_PIDR2_OFFSET, &pidr2);
    if (rc != 0) {
        return rc;
    }
    if ((pidr2 & SM8150_GICV3_GICD_PIDR2_ARCH_MASK) !=
        SM8150_GICV3_GICD_PIDR2_ARCH_GICV3) {
        return SM8150_GICV3_ERR_PIDR2;
    }

    /* Enable Group 1 NS: ARE_NS + EnableGrp1A + EnableGrp1NS (0x13), the
     * same NS-view value as pinned Linux irq-gic-v3.c:987. 0x10 is
     * ARE_NS, not an enable bit. */
    rc = sm8150_gicv3_read32(ops, ctx, gicd_base_va,
                             SM8150_GICV3_GICD_CTLR_OFFSET, &ctlr);
    if (rc != 0) {
        return rc;
    }
    ctlr |= SM8150_GICV3_GICD_CTLR_SET_GROUP1NS_MASK;
    rc = sm8150_gicv3_write32(ops, ctx, gicd_base_va,
                              SM8150_GICV3_GICD_CTLR_OFFSET, ctlr);
    if (rc != 0) {
        return rc;
    }
    for (;;) {
        rc = sm8150_gicv3_read32(ops, ctx, gicd_base_va,
                                 SM8150_GICV3_GICD_CTLR_OFFSET, &ctlr);
        if (rc != 0) {
            return rc;
        }
        if ((ctlr & SM8150_GICV3_GICD_CTLR_RWP_MASK) == 0u) {
            return 0;
        }
        rwp_polls++;
        /* Dual bounded-poll exit (1 s tick window + software iteration
         * budget against a frozen injected clock). */
        if (now_ticks - start_ticks >= tick_hz ||
            rwp_polls >= SM8150_GICV3_POLL_MAX_ITERATIONS) {
            return SM8150_GICV3_ERR_RWP_TIMEOUT;
        }
    }
}

uint64_t sm8150_gicv3_sgi1r_value(uint64_t target_aff, uint32_t sgi_intid)
{
    uint64_t tlist = 1ULL << (target_aff & 0xFu);
    uint64_t aff1 = ((target_aff >> 8) & 0xFFu) << 16;
    uint64_t sgi = ((uint64_t)sgi_intid & 0xFu) << 24;
    uint64_t aff2 = ((target_aff >> 16) & 0xFFu) << 32;
    uint64_t rs = ((target_aff >> 4) & 0xFu) << 44;
    uint64_t aff3 = ((target_aff >> 24) & 0xFFu) << 48;

    return tlist | aff1 | sgi | aff2 | rs | aff3;
}
