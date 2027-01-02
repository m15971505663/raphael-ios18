/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * SM8150 GICv3 Group 1 NS architectural virtual timer (PPI 19) programming
 * interface (T-M1-79).
 *
 * Layering: this header and src/sm8150_gicv3.c are portable freestanding
 * C11 (no libc, no direct MMIO dereference); the host mock and the XNU glue
 * inject MMIO access through struct sm8150_gicv3_mmio_ops. The XNU glue
 * (src/sm8150_gicv3_xnu.c) maps windows with ml_io_map and drives the
 * ICC_*_EL1 system registers.
 *
 * Hardware facts are owned by boards/raphael/board.toml [gic] (sources:
 * linux:mainline:arch/arm64/boot/dts/qcom/sm8150.dtsi:4366-4367,4604);
 * the *_DEFAULT macros below mirror those keys and are drift-checked by
 * tests/test_sm8150_gicv3.py.
 */
#ifndef SM8150_GICV3_H
#define SM8150_GICV3_H

#include <stdint.h>

/* ------------------------------------------------------------------ */
/* Architecture constants                                              */
/* ------------------------------------------------------------------ */

/* Distributor (GICD) register offsets and fields.
 * Sources: pinned Linux v6.12 include/linux/irqchip/arm-gic-v3.h
 * (GICD_CTLR :58,61,100-101 and GICD_PIDR2 layout). */
#define SM8150_GICV3_GICD_CTLR_OFFSET 0x0000u
#define SM8150_GICV3_GICD_PIDR2_OFFSET 0xFFE8u
/* NS-view GICD_CTLR write mask: bit0 EnableGrp1NS (0x1) + bit1 EnableGrp1A
 * (0x2) + bit4 ARE_NS (0x10). Same value as pinned Linux
 * drivers/irqchip/irq-gic-v3.c:987
 * (GICD_CTLR_ARE_NS | GICD_CTLR_ENABLE_G1A | GICD_CTLR_ENABLE_G1).
 * 0x10 is ARE_NS, NOT an enable bit; never use it alone. */
#define SM8150_GICV3_GICD_CTLR_SET_GROUP1NS_MASK 0x13u
/* GICD_CTLR RWP (Register Write Pending), bit 31 (arm-gic-v3.h:58). */
#define SM8150_GICV3_GICD_CTLR_RWP_MASK 0x80000000u
#define SM8150_GICV3_GICD_PIDR2_ARCH_MASK 0xF0u
#define SM8150_GICV3_GICD_PIDR2_ARCH_GICV3 0x30u
/* GICD_CTLR poll iteration budget: pure software fallback upper bound that
 * guarantees termination when the injected virtual clock is frozen (host
 * mock) or a hardware counter stalls; it is NOT a hardware timing basis.
 * The real deadline is the 1 s CNTVCT-based window below
 * (pinned pexpert/arm/pe_fiq.c:16 GICR_WAKE_TIMEOUT_NS = 1000000000ULL). */
#define SM8150_GICV3_POLL_MAX_ITERATIONS 1000000u

/* Redistributor (GICR) geometry and register offsets.
 * Sources: pinned Linux arm-gic-v3.h:22-30,230-238; SGI frame base is
 * RD base + SM8150_GICV3_SGI_FRAME_OFFSET; all GICR register offsets below
 * are PE-relative (GICR_<reg> = PE base + offset). */
#define SM8150_GICV3_GICR_PE_STRIDE 0x20000u
#define SM8150_GICV3_SGI_FRAME_OFFSET 0x10000u
#define SM8150_GICV3_GICR_TYPER_OFFSET 0x08u
#define SM8150_GICV3_GICR_TYPER_LAST_MASK 0x10u
/* GICR_TYPER AffinityValue lives in bits [63:32]; the low 16 bits hold
 * Aff1|Aff0, matching MPIDR_EL1 & 0xFFFF (machine_routines.c
 * ml_get_cpu_number affinity masking). */
#define SM8150_GICV3_GICR_TYPER_AFF_SHIFT 32u
#define SM8150_GICV3_GICR_TYPER_AFF_MASK 0xFFFFu
#define SM8150_GICV3_GICR_WAKER_OFFSET 0x14u
#define SM8150_GICV3_GICR_WAKER_PROCESSORSLEEP 0x2u
#define SM8150_GICV3_GICR_WAKER_CHILDRENASLEEP 0x4u
#define SM8150_GICV3_GICR_IGROUPR0_OFFSET 0x10080u
#define SM8150_GICV3_GICR_ISENABLER0_OFFSET 0x10100u
#define SM8150_GICV3_GICR_ICENABLER0_OFFSET 0x10180u
#define SM8150_GICV3_GICR_ICPENDR0_OFFSET 0x10280u
#define SM8150_GICV3_GICR_IPRIORITYR0_OFFSET 0x10400u
#define SM8150_GICV3_GICR_ICFGR1_OFFSET 0x10C04u
/* ICFGR1 holds the 2-bit config field for INTID 16+2*i; PPI 19 uses
 * field index 19-16 = 3, bits [7:6], cleared to 0 (level trigger,
 * sm8150.dtsi:4604 IRQ_TYPE_LEVEL_LOW). */
#define SM8150_GICV3_GICR_ICFGR1_PPI_FIELD_BITS 2u

/* Fixed policy constants. */
/* 1 s bounded-poll deadline, from pinned pexpert/arm/pe_fiq.c:16
 * GICR_WAKE_TIMEOUT_NS (1000000000ULL). Applied as a tick delta
 * (now_ticks - start_ticks >= tick_hz) so freestanding builds never need
 * a 64-bit division. */
#define SM8150_GICV3_WAKE_TIMEOUT_NS 1000000000ULL
/* Redistributor priority byte/word from ios-raphael patch 0004 GICR
 * priority programming (0xA0 = Group 1 NS medium-low priority). */
#define SM8150_GICV3_PRIO_BYTE 0xA0u
#define SM8150_GICV3_PRIO_WORD 0xA0A0A0A0u
#define SM8150_GICV3_GICR_IPRIORITYR0_WORD_COUNT 8u
/* GICv3 spurious INTID window (ICC_IAR1_EL1 returns 1020..1023). */
#define SM8150_GICV3_SPURIOUS_INTID_MIN 1020u
#define SM8150_GICV3_SPURIOUS_INTID_MAX 1023u
/* ICC_IAR1_EL1 INTID field width. */
#define SM8150_GICV3_IAR_INTID_MASK 0xFFFFFFu
/* Architectural PPI INTID range (16..31). Only these may be enabled in
 * the banked GICR_ISENABLER0. */
#define SM8150_GICV3_PPI_INTID_MIN 16u
#define SM8150_GICV3_PPI_INTID_MAX 31u

/* ------------------------------------------------------------------ */
/* Board defaults (mirror boards/raphael/board.toml [gic]; drift-checked
 * by tests/test_sm8150_gicv3.py against the TOML values).             */
/* ------------------------------------------------------------------ */
/* board.toml [gic].gicd_base = "0x17a00000"
 * (sm8150.dtsi:4366). */
#define SM8150_GICV3_GICD_PA_DEFAULT 0x17A00000ULL
/* board.toml [gic].gicd_size = "0x10000" (sm8150.dtsi:4366). */
#define SM8150_GICV3_GICD_SIZE_DEFAULT 0x10000ULL
/* board.toml [gic].gicr_base = "0x17a60000"
 * (sm8150.dtsi:4367). */
#define SM8150_GICV3_GICR_PA_DEFAULT 0x17A60000ULL
/* board.toml [gic].gicr_size = "0x100000" (sm8150.dtsi:4367). */
#define SM8150_GICV3_GICR_SIZE_DEFAULT 0x100000ULL
/* board.toml [gic].virtual_timer_intid = 19
 * (sm8150.dtsi:4604 /soc/timer GIC_PPI 3 => 16 + 3). */
#define SM8150_GICV3_VTIMER_INTID_DEFAULT 19u

/* ------------------------------------------------------------------ */
/* Error codes (negative, mutually distinct)                           */
/* ------------------------------------------------------------------ */
#define SM8150_GICV3_ERR_ARGS (-1) /* NULL/zero/range-invalid input */
#define SM8150_GICV3_ERR_NO_PE (-2) /* no GICR_TYPER match before LAST */
#define SM8150_GICV3_ERR_WAKER_TIMEOUT (-3) /* ChildrenAsleep poll deadline */
#define SM8150_GICV3_ERR_ISENABLER (-4) /* ISENABLER0 readback mismatch */
#define SM8150_GICV3_ERR_PIDR2 (-5) /* GICD_PIDR2 arch != GICv3 */
#define SM8150_GICV3_ERR_RWP_TIMEOUT (-6) /* GICD_CTLR.RWP poll deadline */
#define SM8150_GICV3_ERR_MMIO (-7) /* injected ops callback failed */
#define SM8150_GICV3_ERR_SRE (-8) /* ICC_SRE_EL1.SRE readback mismatch */
#define SM8150_GICV3_ERR_UNSUPPORTED (-9) /* glue stub on non-arm64 host */

/* ------------------------------------------------------------------ */
/* Portable API                                                        */
/* ------------------------------------------------------------------ */

/* Board configuration; physical addresses/sizes come from board.toml
 * [gic] (mirrored by the *_DEFAULT macros). The portable layer never
 * hardcodes a physical address. */
struct sm8150_gicv3_config {
    uint64_t gicd_pa;
    uint64_t gicd_size;
    uint64_t gicr_pa;
    uint64_t gicr_size;
    uint32_t vtimer_intid;
};

/* Injected MMIO transport. All registers are addressed as a 64-bit
 * virtual window base plus a 32-bit register offset; implementations use
 * plain integer bookkeeping (host mock) or volatile dereference of the
 * mapped window (XNU glue). Callbacks return 0 on success, non-zero on
 * transport failure (surfaced as SM8150_GICV3_ERR_MMIO). */
struct sm8150_gicv3_mmio_ops {
    void *ctx;
    int (*read32)(void *ctx, uint64_t base_va, uint32_t offset,
                  uint32_t *value);
    int (*write32)(void *ctx, uint64_t base_va, uint32_t offset,
                   uint32_t value);
    int (*read64)(void *ctx, uint64_t base_va, uint32_t offset,
                  uint64_t *value);
};

/*
 * Scan the GICR window [0, cfg->gicr_size) in SM8150_GICV3_GICR_PE_STRIDE
 * steps and return the offset of the redistributor whose GICR_TYPER
 * AffinityValue matches mpidr & 0xFFFF. Scanning stops at
 * SM8150_GICV3_GICR_TYPER_LAST_MASK; offsets never read past
 * cfg->gicr_size. On success *pe_offset_out receives the PE offset
 * relative to gicr_window_base_va.
 *
 * Returns 0, or a negative SM8150_GICV3_ERR_* code.
 */
int sm8150_gicv3_gicr_prepare_pe(const struct sm8150_gicv3_config *cfg,
                                 const struct sm8150_gicv3_mmio_ops *ops,
                                 void *ctx, uint64_t mpidr,
                                 uint64_t gicr_window_base_va,
                                 uint64_t *pe_offset_out);

/*
 * Program the redistributor SGI/PPI frame for one PE located at
 * gicr_pe_base_va (window base + offset from sm8150_gicv3_gicr_prepare_pe):
 * wake GICR_WAKER (bounded by now_ticks + tick_hz ticks and
 * SM8150_GICV3_POLL_MAX_ITERATIONS), then in order:
 * IGROUPR0 = 0xFFFFFFFF (Group 1; never read-back asserted, the NS view
 * may read 0), ICENABLER0 = 0xFFFFFFFF, ICPENDR0 = 0xFFFFFFFF, the 8
 * IPRIORITYR0 words = SM8150_GICV3_PRIO_WORD, ICFGR1 PPI field for
 * vtimer_intid cleared (level trigger), and finally
 * ISENABLER0 = (1u << vtimer_intid) with a read-back check. No SGI bit
 * and no SPI is enabled here.
 *
 * Returns 0, or a negative SM8150_GICV3_ERR_* code; failures never
 * perform the later MMIO steps.
 */
int sm8150_gicv3_gicr_configure(const struct sm8150_gicv3_config *cfg,
                                const struct sm8150_gicv3_mmio_ops *ops,
                                void *ctx, uint64_t gicr_pe_base_va,
                                uint64_t now_ticks, uint64_t tick_hz);

/*
 * Validate and enable the distributor NS view at gicd_base_va:
 * check cfg/gicd_base_va/tick_hz arguments, read GICD_PIDR2 and require
 * the GICv3 architecture value, then GICD_CTLR read-modify-write
 * |= SM8150_GICV3_GICD_CTLR_SET_GROUP1NS_MASK, then a bounded poll for
 * RWP (SM8150_GICV3_GICD_CTLR_RWP_MASK) clearing with the same
 * tick deadline / iteration budget contract as above. A PIDR2 mismatch
 * never reaches the GICD_CTLR write; a RWP timeout is an error.
 *
 * Returns 0, or a negative SM8150_GICV3_ERR_* code.
 */
int sm8150_gicv3_gicd_configure(const struct sm8150_gicv3_config *cfg,
                                const struct sm8150_gicv3_mmio_ops *ops,
                                void *ctx, uint64_t gicd_base_va,
                                uint64_t now_ticks, uint64_t tick_hz);

/*
 * Pure ICC_SGI1R_EL1 1:1 target value packing (pinned Linux arm-gic-v3.h:590-602
 * field shifts and irq-gic-v3.c:1385-1400 gic_send_sgi formula, clean-room):
 *   tlist = 1 << (target_aff & 0xF) at bits [15:0],
 *   Aff1 = (target_aff >> 8) & 0xFF at bits [23:16],
 *   SGI_ID = sgi_intid & 0xF at bits [27:24],
 *   Aff2 = (target_aff >> 16) & 0xFF at bits [39:32],
 *   RS = (target_aff >> 4) & 0xF at bits [47:44],
 *   Aff3 = (target_aff >> 24) & 0xFF at bits [55:48],
 *   IRQ routing mode (bit 40) = 0 (1:1 target list).
 */
uint64_t sm8150_gicv3_sgi1r_value(uint64_t target_aff, uint32_t sgi_intid);

/* Kernel-linked helpers (implemented in sm8150_gicv3_xnu.c, T-M1-81). */
int sm8150_gicv3_enable_ipi_sgi1(void);
int sm8150_gicv3_send_sgi1(uint64_t target_aff);

#endif /* SM8150_GICV3_H */
