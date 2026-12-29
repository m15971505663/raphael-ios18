/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * SM8150/raphael USB2 high-speed PHY (SNPS femto-v2) bring-up sequence
 * (T-M1-26).
 *
 * Hardware facts are mirrored from boards/raphael/board.toml [usb_phy] and
 * transcribed from the pinned mainline Linux commit
 * adc218676eef25575469234709c2d87185ca223a (pins/linux-reference.toml):
 *   - PHY compatible "qcom,sm8150-usb-hs-phy":
 *     arch/arm64/boot/dts/qcom/sm8150.dtsi:3450-3451;
 *   - register offsets/bitfields: drivers/phy/qualcomm/phy-qcom-snps-femto-v2.c:
 *     20-21 (UTMI_CTRL0/SLEEPM), 30-31 (UTMI_CTRL5/POR),
 *     33-36 (HS_PHY_CTRL_COMMON0/SIDDQ/FSEL_MASK),
 *     39-41 (HS_PHY_CTRL_COMMON1/VBUSVLDEXTSEL0/PLLBTUNE),
 *     43-44 (HS_PHY_CTRL_COMMON2/VREGBYPASS),
 *     46-47 (HS_PHY_CTRL1/VBUSVLDEXT0),
 *     49-52 (HS_PHY_CTRL2/AUTO_RESUME/SUSPEND_N/SUSPEND_N_SEL),
 *     54-58 (OVERRIDE_X0..X3/PARAM_OVRD_MASK),
 *     60-62 (CFG0/UTMI_PHY_DATAPATH_CTRL_OVERRIDE_EN/
 *      UTMI_PHY_CMN_CTRL_OVERRIDE_EN),
 *     64-66 (REFCLK_CTRL/REFCLK_SEL_MASK/REFCLK_SEL_DEFAULT);
 *   - write-mask read/modify/write/readback: phy-qcom-snps-femto-v2.c:169-180;
 *   - init order, reset delay usleep_range(100, 150): phy-qcom-snps-femto-v2.c:
 *     386-467 (reset lines 403-415, sequence lines 417-465);
 *   - regulator supply names (vdda-pll/vdda33/vdda18) are recorded in the
 *     pinned driver at :75-78 but have no raphael board mapping yet; the
 *     optional power_on hook lets the kernel glue supply that sequence when
 *     T-M1-16 evidence exists.
 *   - raphael qcom,param-override-seq pairs <value offset>:
 *     pinned raphael-dts arch/arm64/boot/dts/qcom/xiaomi/overlay/raphael/
 *     raphael-sm8150.dtsi:226-230, semantics (writel value to PHY base+offset)
 *     in pinned raphael-dts drivers/usb/phy/phy-msm-snps-hs.c:335-349,418-420.
 *
 * Portable C11 only: no libc, allocation, MMIO outside callbacks, locks or
 * IOKit. Failures propagate immediately with no retry.
 */
#ifndef RAPHAEL_SM8150_USB_PHY_H
#define RAPHAEL_SM8150_USB_PHY_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Board facts mirrored from boards/raphael/board.toml [usb_phy] (test-synced). */
#define SM8150_USB_PHY_COMPATIBLE "qcom,sm8150-usb-hs-phy"
#define SM8150_USB_PHY_RESET_DELAY_MIN_US 100u
#define SM8150_USB_PHY_RESET_DELAY_MAX_US 150u
#define SM8150_USB_PHY_UTMI_CTRL0_OFFSET 0x3cu
#define SM8150_USB_PHY_UTMI_CTRL0_SLEEPM 0x1u
#define SM8150_USB_PHY_UTMI_CTRL5_OFFSET 0x50u
#define SM8150_USB_PHY_UTMI_CTRL5_POR 0x2u
#define SM8150_USB_PHY_CTRL_COMMON0_OFFSET 0x54u
#define SM8150_USB_PHY_CTRL_COMMON0_SIDDQ 0x4u
#define SM8150_USB_PHY_CTRL_COMMON0_FSEL_MASK 0x70u
#define SM8150_USB_PHY_CTRL_COMMON1_OFFSET 0x58u
#define SM8150_USB_PHY_CTRL_COMMON1_VBUSVLDEXTSEL0 0x10u
#define SM8150_USB_PHY_CTRL_COMMON1_PLLBTUNE 0x20u
#define SM8150_USB_PHY_CTRL_COMMON2_OFFSET 0x5cu
#define SM8150_USB_PHY_CTRL_COMMON2_VREGBYPASS 0x1u
#define SM8150_USB_PHY_CTRL1_OFFSET 0x60u
#define SM8150_USB_PHY_CTRL1_VBUSVLDEXT0 0x1u
#define SM8150_USB_PHY_CTRL2_OFFSET 0x64u
#define SM8150_USB_PHY_CTRL2_USB2_AUTO_RESUME 0x1u
#define SM8150_USB_PHY_CTRL2_USB2_SUSPEND_N 0x4u
#define SM8150_USB_PHY_CTRL2_USB2_SUSPEND_N_SEL 0x8u
#define SM8150_USB_PHY_OVERRIDE_X0_OFFSET 0x6cu
#define SM8150_USB_PHY_OVERRIDE_X1_OFFSET 0x70u
#define SM8150_USB_PHY_OVERRIDE_X2_OFFSET 0x74u
#define SM8150_USB_PHY_OVERRIDE_X3_OFFSET 0x78u
#define SM8150_USB_PHY_PARAM_OVRD_MASK 0xffu
#define SM8150_USB_PHY_CFG0_OFFSET 0x94u
#define SM8150_USB_PHY_CFG0_DATAPATH_CTRL_OVERRIDE_EN 0x1u
#define SM8150_USB_PHY_CFG0_CMN_CTRL_OVERRIDE_EN 0x2u
#define SM8150_USB_PHY_REFCLK_CTRL_OFFSET 0xa0u
#define SM8150_USB_PHY_REFCLK_SEL_MASK 0x3u
#define SM8150_USB_PHY_REFCLK_SEL_DEFAULT 0x2u

#define SM8150_USB_PHY_PARAM_OVERRIDE_COUNT 2u
#define SM8150_USB_PHY_PARAM_OVERRIDE_0_VALUE 0x83u
#define SM8150_USB_PHY_PARAM_OVERRIDE_0_OFFSET 0x70u
#define SM8150_USB_PHY_PARAM_OVERRIDE_1_VALUE 0x2cu
#define SM8150_USB_PHY_PARAM_OVERRIDE_1_OFFSET 0x74u
#define SM8150_USB_PHY_RESET_NAME "GCC_QUSB2PHY_PRIM_BCR"

enum sm8150_usb_phy_status {
    SM8150_USB_PHY_OK = 0,
    SM8150_USB_PHY_ERR_INVALID_ARGUMENT,
    SM8150_USB_PHY_ERR_MMIO,
    SM8150_USB_PHY_ERR_DELAY,
    SM8150_USB_PHY_ERR_RESET,
    SM8150_USB_PHY_ERR_POWER,
};

struct sm8150_usb_phy_override_write {
    uint8_t value;
    uint8_t offset;
};

/* PHY MMIO/reset/delay callbacks supplied by the USB glue. Offsets are
 * relative to the HS PHY base (board.toml [usb].hs_phy_base, size 0x400). */
struct sm8150_usb_phy_hw {
    void *ctx;
    int (*read32)(void *ctx, uint32_t offset, uint32_t *value);
    int (*write32)(void *ctx, uint32_t offset, uint32_t value);
    int (*delay_us)(void *ctx, uint32_t microseconds);
    int (*reset)(void *ctx, const char *reset_name, bool assert_reset);
    int (*power_on)(void *ctx, bool on);
};

struct sm8150_usb_phy_state {
    bool initialized;
    uint32_t write_count;
    uint32_t override_count;
};

/*
 * Run the pinned femto-v2 init sequence once: optional power_on(true) ->
 * reset assert -> delay 150 us (upper bound of Linux usleep_range(100, 150))
 * -> reset deassert -> the ordered write_mask sequence from
 * phy-qcom-snps-femto-v2.c:417-465 with the raphael override pairs written
 * as full 32-bit PHY register writes at their sourced position. Each failure
 * propagates without retry and leaves state->initialized false.
 */
enum sm8150_usb_phy_status sm8150_usb_phy_init(
    struct sm8150_usb_phy_state *state,
    const struct sm8150_usb_phy_hw *hw);

/* Constant override table (test-synced with board.toml [usb_phy]). */
const struct sm8150_usb_phy_override_write *sm8150_usb_phy_overrides(size_t *count);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_SM8150_USB_PHY_H */
