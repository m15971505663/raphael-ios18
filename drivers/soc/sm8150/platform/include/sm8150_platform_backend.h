/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Real-device backend for the SM8150/raphael platform module (T-M1-24):
 * SPMI PMIC arbiter v5 transport over mapped MMIO plus the platform trigger
 * binding.
 *
 * Hardware facts:
 *   - Arbiter base windows and EE: boards/raphael/board.toml [power]
 *     spmi_arb_* <- pinned mainline sm8150.dtsi:4195-4211
 *     (core 0xc440000/0x1100, chnls 0xc600000/0x2000000,
 *      obsrvr 0xe600000/0x100000, cnfg 0xc40a000/0x26000, ee=0).
 *   - PON enable delay upper bound: board.toml [power].pon_enable_delay_*
 *     <- pinned mainline drivers/input/misc/pm8941-pwrkey.c:110-114.
 *   - Register offsets, bitfields, opcodes, command format, limits, APID
 *     mapping/ownership tables and polling bounds: pinned mainline
 *     drivers/spmi/spmi-pmic-arb.c:
 *       spmi-pmic-arb.c:23-31  PMIC_ARB_VERSION 0x0000, V5_MIN 0x50000000,
 *               V7_MIN 0x70000000, PMIC_ARB_FEATURES 0x0004,
 *               PERIPH mask GENMASK(10,0) 0x7ff
 *       spmi-pmic-arb.c:36-42  CMD 0x00, CONFIG 0x04, STATUS 0x08, WDATA0 0x10,
 *               WDATA1 0x14, RDATA0 0x18, RDATA1 0x1c
 *       spmi-pmic-arb.c:59-67  ownership mask 0x7; status DONE bit0, FAILURE bit1,
 *               DENIED bit2, DROPPED bit3
 *       spmi-pmic-arb.c:70-88  8-byte max transfer; EXT_WRITEL opcode 0, EXT_READL 1
 *       spmi-pmic-arb.c:102-105 max 512 peripherals (v5), timeout 1000 us
 *       spmi-pmic-arb.c:290-339 status poll 1000 x udelay(1) and error mapping
 *       spmi-pmic-arb.c:387-416,468-498 extended opcode range mapping to arb opcodes
 *       spmi-pmic-arb.c:1163-1237 v5/v7 APID->PPID map scan and owner selection
 *       spmi-pmic-arb.c:1265-1299 v5 APID init from FEATURES count
 *       spmi-pmic-arb.c:1305-1334 v5 channel offsets (RW 0x10000*apid,
 *                 OBS 0x10000*ee + 0x80*apid) and write-owner check
 *       spmi-pmic-arb.c:1432-1435 v2/v5/v7 command word
 *       spmi-pmic-arb.c:1625-1639 v5 version ops table
 *       spmi-pmic-arb.c:1637 v5 APID map offset 0x900; :1651 owner cnfg+0x700+4*n
 *       spmi-pmic-arb.c:1797-1866 probe version detection/EE bounds (0..5)
 *
 * The module performs real register accesses through mapped volatile MMIO
 * pointers. Page-table mapping (XNU ml_io_map) and timing are supplied by the
 * bring-up glue; failures propagate immediately without retries. SM8150's
 * board SPMI core window is 0x1100 bytes (sm8150.dtsi:4197): the v5 APID map
 * (0x900 + 4*511 = 0x10fc) fits it, while v7 requires 0x2000+4*APID
 * (spmi-pmic-arb.c:1653) and does not fit; v1/v2/v3/v7 are therefore rejected
 * as unsupported rather than guessed.
 */
#ifndef RAPHAEL_SM8150_PLATFORM_BACKEND_H
#define RAPHAEL_SM8150_PLATFORM_BACKEND_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "sm8150_platform.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Board facts mirrored from boards/raphael/board.toml [power]. */
#define SM8150_SPMI_ARB_CORE_BASE 0x0c440000u
#define SM8150_SPMI_ARB_CORE_SIZE 0x1100u
#define SM8150_SPMI_ARB_CHNLS_BASE 0x0c600000u
#define SM8150_SPMI_ARB_CHNLS_SIZE 0x2000000u
#define SM8150_SPMI_ARB_OBSRVR_BASE 0x0e600000u
#define SM8150_SPMI_ARB_OBSRVR_SIZE 0x100000u
#define SM8150_SPMI_ARB_CNFG_BASE 0x0c40a000u
#define SM8150_SPMI_ARB_CNFG_SIZE 0x26000u
#define SM8150_SPMI_ARB_EE 0u

/* PMIC arbiter register/field facts (spmi-pmic-arb.c lines above). */
#define SM8150_SPMI_ARB_VERSION_OFFSET 0x0000u
#define SM8150_SPMI_ARB_FEATURES_OFFSET 0x0004u
#define SM8150_SPMI_ARB_FEATURES_PERIPH_MASK 0x07ffu
#define SM8150_SPMI_ARB_VERSION_V5_MIN 0x50000000u
#define SM8150_SPMI_ARB_VERSION_V7_MIN 0x70000000u
#define SM8150_SPMI_ARB_CMD_OFFSET 0x00u
#define SM8150_SPMI_ARB_CONFIG_OFFSET 0x04u
#define SM8150_SPMI_ARB_STATUS_OFFSET 0x08u
#define SM8150_SPMI_ARB_WDATA0_OFFSET 0x10u
#define SM8150_SPMI_ARB_WDATA1_OFFSET 0x14u
#define SM8150_SPMI_ARB_RDATA0_OFFSET 0x18u
#define SM8150_SPMI_ARB_RDATA1_OFFSET 0x1cu
#define SM8150_SPMI_ARB_STATUS_DONE (1u << 0)
#define SM8150_SPMI_ARB_STATUS_FAILURE (1u << 1)
#define SM8150_SPMI_ARB_STATUS_DENIED (1u << 2)
#define SM8150_SPMI_ARB_STATUS_DROPPED (1u << 3)
#define SM8150_SPMI_ARB_MAX_TRANS_BYTES 8u
#define SM8150_SPMI_ARB_OP_EXT_WRITEL 0u
#define SM8150_SPMI_ARB_OP_EXT_READL 1u
#define SM8150_SPMI_ARB_CMD_EXT_WRITEL_MIN 0x30u
#define SM8150_SPMI_ARB_CMD_EXT_WRITEL_MAX 0x37u
#define SM8150_SPMI_ARB_CMD_EXT_READL_MIN 0x38u
#define SM8150_SPMI_ARB_CMD_EXT_READL_MAX 0x3fu
#define SM8150_SPMI_ARB_TIMEOUT_US 1000u
#define SM8150_SPMI_ARB_MAX_PERIPHS 512u
#define SM8150_SPMI_ARB_MAX_EE 5u
#define SM8150_SPMI_ARB_PPID_MASK 0x0fffu
#define SM8150_SPMI_ARB_OWNER_MASK 0x0007u
#define SM8150_SPMI_ARB_CHANNEL_REG_SPAN 0x20u
#define SM8150_SPMI_ARB_V5_APID_MAP_OFFSET 0x0900u
#define SM8150_SPMI_ARB_V5_APID_OWNER_OFFSET 0x0700u
#define SM8150_SPMI_ARB_V5_RW_APID_STRIDE 0x10000u
#define SM8150_SPMI_ARB_V5_OBS_EE_STRIDE 0x10000u
#define SM8150_SPMI_ARB_V5_OBS_APID_STRIDE 0x80u

enum sm8150_spmi_arb_status {
    SM8150_SPMI_ARB_OK = 0,
    SM8150_SPMI_ARB_ERR_INVALID_ARGUMENT,
    SM8150_SPMI_ARB_ERR_NOT_INITIALIZED,
    SM8150_SPMI_ARB_ERR_UNSUPPORTED,
    SM8150_SPMI_ARB_ERR_CONFIG,
    SM8150_SPMI_ARB_ERR_BOUNDS,
    SM8150_SPMI_ARB_ERR_NO_ENTRY,
    SM8150_SPMI_ARB_ERR_NOT_ALLOWED,
    SM8150_SPMI_ARB_ERR_TRANSPORT,
    SM8150_SPMI_ARB_ERR_TIMEOUT,
    SM8150_SPMI_ARB_ERR_DELAY,
};

struct sm8150_spmi_arb_hw {
    volatile uint32_t *core;
    volatile uint32_t *chnls;
    volatile uint32_t *obsrvr;
    volatile uint32_t *cnfg;
    uint32_t core_size;
    uint32_t chnls_size;
    uint32_t obsrvr_size;
    uint32_t cnfg_size;
    uint32_t ee;
    int (*delay_us)(void *ctx, uint32_t microseconds);
    void *delay_ctx;
};

struct sm8150_spmi_arb_state {
    uint8_t initialized;
    uint8_t reserved[3];
    uint32_t ee;
    uint32_t version;
    uint32_t apid_count;
    uint32_t core_size;
    uint32_t chnls_size;
    uint32_t obsrvr_size;
    uint32_t cnfg_size;
    volatile uint32_t *core;
    volatile uint32_t *chnls;
    volatile uint32_t *obsrvr;
    volatile uint32_t *cnfg;
    int (*delay_us)(void *ctx, uint32_t microseconds);
    void *delay_ctx;
};

struct sm8150_platform_backend {
    struct platform_backend backend;
    struct sm8150_spmi_arb_state *spmi;
    int (*trigger)(void *ctx, bool poweroff);
    void *trigger_ctx;
};

/*
 * Probe and bind the v5 arbiter (reads PMIC_ARB_VERSION and FEATURES).
 * Requires non-NULL mapped windows, sizes at least the board window sizes,
 * ee <= 5 and a delay callback. Returns ERR_UNSUPPORTED for generations
 * outside v5 (including v7, whose APID map does not fit the SM8150 window).
 */
enum sm8150_spmi_arb_status sm8150_spmi_arb_init(
    struct sm8150_spmi_arb_state *state, const struct sm8150_spmi_arb_hw *hw);

/*
 * SPMI extended register read/write (1..8 bytes, 16-bit register address).
 * opcode is the Linux SPMI_CMD_EXT_READL/WRITEL range: 0x38..0x3f read,
 * 0x30..0x37 write. Writes enforce the APID write-EE ownership check.
 * Failures never modify the caller buffer/output.
 */
enum sm8150_spmi_arb_status sm8150_spmi_arb_read(
    struct sm8150_spmi_arb_state *state, uint8_t opcode, uint8_t sid,
    uint16_t addr, uint8_t *buf, size_t len);
enum sm8150_spmi_arb_status sm8150_spmi_arb_write(
    struct sm8150_spmi_arb_state *state, uint8_t opcode, uint8_t sid,
    uint16_t addr, const uint8_t *buf, size_t len);

/*
 * Build the portable struct platform_backend bound to the SPMI arbiter.
 * delay_us uses the maximum of the requested range (early boot single-threaded
 * wait; Linux usleep_range min..max). trigger may be NULL. Returns 0 on
 * success, nonzero on invalid arguments.
 */
int sm8150_platform_backend_init(struct sm8150_platform_backend *binding,
                                 struct sm8150_spmi_arb_state *spmi,
                                 int (*trigger)(void *ctx, bool poweroff),
                                 void *trigger_ctx);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_SM8150_PLATFORM_BACKEND_H */
