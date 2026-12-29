/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * SM8150/raphael USB2 HS PHY (SNPS femto-v2) init sequence (T-M1-26).
 * All register offsets, masks, delays and ordering are sourced in
 * include/sm8150_usb_phy.h from the pinned mainline Linux commit
 * adc218676eef25575469234709c2d87185ca223a and pinned raphael-dts.
 */
#include "sm8150_usb_phy.h"

static const struct sm8150_usb_phy_override_write phy_overrides[] = {
    { .value = SM8150_USB_PHY_PARAM_OVERRIDE_0_VALUE,
      .offset = SM8150_USB_PHY_PARAM_OVERRIDE_0_OFFSET },
    { .value = SM8150_USB_PHY_PARAM_OVERRIDE_1_VALUE,
      .offset = SM8150_USB_PHY_PARAM_OVERRIDE_1_OFFSET },
};

_Static_assert(sizeof(phy_overrides) / sizeof(phy_overrides[0]) ==
                   SM8150_USB_PHY_PARAM_OVERRIDE_COUNT,
               "PHY override table size changed");

const struct sm8150_usb_phy_override_write *sm8150_usb_phy_overrides(size_t *count)
{
    if (count != NULL) {
        *count = SM8150_USB_PHY_PARAM_OVERRIDE_COUNT;
    }
    return phy_overrides;
}

static enum sm8150_usb_phy_status phy_read(const struct sm8150_usb_phy_hw *hw,
                                           uint32_t offset, uint32_t *value)
{
    if (hw->read32(hw->ctx, offset, value) != 0) {
        return SM8150_USB_PHY_ERR_MMIO;
    }
    return SM8150_USB_PHY_OK;
}

static enum sm8150_usb_phy_status phy_write(
    const struct sm8150_usb_phy_hw *hw, struct sm8150_usb_phy_state *state,
    uint32_t offset, uint32_t value)
{
    if (hw->write32(hw->ctx, offset, value) != 0) {
        return SM8150_USB_PHY_ERR_MMIO;
    }
    state->write_count++;
    return SM8150_USB_PHY_OK;
}

/* phy-qcom-snps-femto-v2.c:169-180: read, modify under mask, write, read
 * back to ensure the write completed. */
static enum sm8150_usb_phy_status phy_write_mask(
    const struct sm8150_usb_phy_hw *hw, struct sm8150_usb_phy_state *state,
    uint32_t offset, uint32_t mask, uint32_t value)
{
    uint32_t reg = 0u;
    uint32_t readback = 0u;
    enum sm8150_usb_phy_status status;

    status = phy_read(hw, offset, &reg);
    if (status != SM8150_USB_PHY_OK) {
        return status;
    }
    reg = (reg & ~mask) | (value & mask);
    status = phy_write(hw, state, offset, reg);
    if (status != SM8150_USB_PHY_OK) {
        return status;
    }
    return phy_read(hw, offset, &readback);
}

static enum sm8150_usb_phy_status phy_delay(
    const struct sm8150_usb_phy_hw *hw, uint32_t microseconds)
{
    if (hw->delay_us(hw->ctx, microseconds) != 0) {
        return SM8150_USB_PHY_ERR_DELAY;
    }
    return SM8150_USB_PHY_OK;
}

static enum sm8150_usb_phy_status phy_reset(
    const struct sm8150_usb_phy_hw *hw, bool assert_reset)
{
    if (hw->reset(hw->ctx, SM8150_USB_PHY_RESET_NAME, assert_reset) != 0) {
        return SM8150_USB_PHY_ERR_RESET;
    }
    return SM8150_USB_PHY_OK;
}

enum sm8150_usb_phy_status sm8150_usb_phy_init(
    struct sm8150_usb_phy_state *state, const struct sm8150_usb_phy_hw *hw)
{
    enum sm8150_usb_phy_status status;
    size_t index;

    if (state == NULL) {
        return SM8150_USB_PHY_ERR_INVALID_ARGUMENT;
    }
    state->initialized = false;
    state->write_count = 0u;
    state->override_count = 0u;
    if (hw == NULL || hw->read32 == NULL || hw->write32 == NULL ||
        hw->delay_us == NULL || hw->reset == NULL) {
        return SM8150_USB_PHY_ERR_INVALID_ARGUMENT;
    }
    if (hw->power_on != NULL && hw->power_on(hw->ctx, true) != 0) {
        return SM8150_USB_PHY_ERR_POWER;
    }

    /* phy-qcom-snps-femto-v2.c:403-415. */
    status = phy_reset(hw, true);
    if (status != SM8150_USB_PHY_OK) {
        return status;
    }
    status = phy_delay(hw, SM8150_USB_PHY_RESET_DELAY_MAX_US);
    if (status != SM8150_USB_PHY_OK) {
        return status;
    }
    status = phy_reset(hw, false);
    if (status != SM8150_USB_PHY_OK) {
        return status;
    }

    /* phy-qcom-snps-femto-v2.c:417-434. */
    status = phy_write_mask(hw, state, SM8150_USB_PHY_CFG0_OFFSET,
                            SM8150_USB_PHY_CFG0_CMN_CTRL_OVERRIDE_EN,
                            SM8150_USB_PHY_CFG0_CMN_CTRL_OVERRIDE_EN);
    if (status != SM8150_USB_PHY_OK) {
        return status;
    }
    status = phy_write_mask(hw, state, SM8150_USB_PHY_UTMI_CTRL5_OFFSET,
                            SM8150_USB_PHY_UTMI_CTRL5_POR,
                            SM8150_USB_PHY_UTMI_CTRL5_POR);
    if (status != SM8150_USB_PHY_OK) {
        return status;
    }
    status = phy_write_mask(hw, state, SM8150_USB_PHY_CTRL_COMMON0_OFFSET,
                            SM8150_USB_PHY_CTRL_COMMON0_FSEL_MASK, 0u);
    if (status != SM8150_USB_PHY_OK) {
        return status;
    }
    status = phy_write_mask(hw, state, SM8150_USB_PHY_CTRL_COMMON1_OFFSET,
                            SM8150_USB_PHY_CTRL_COMMON1_PLLBTUNE,
                            SM8150_USB_PHY_CTRL_COMMON1_PLLBTUNE);
    if (status != SM8150_USB_PHY_OK) {
        return status;
    }
    status = phy_write_mask(hw, state, SM8150_USB_PHY_REFCLK_CTRL_OFFSET,
                            SM8150_USB_PHY_REFCLK_SEL_MASK,
                            SM8150_USB_PHY_REFCLK_SEL_DEFAULT);
    if (status != SM8150_USB_PHY_OK) {
        return status;
    }
    status = phy_write_mask(hw, state, SM8150_USB_PHY_CTRL_COMMON1_OFFSET,
                            SM8150_USB_PHY_CTRL_COMMON1_VBUSVLDEXTSEL0,
                            SM8150_USB_PHY_CTRL_COMMON1_VBUSVLDEXTSEL0);
    if (status != SM8150_USB_PHY_OK) {
        return status;
    }
    status = phy_write_mask(hw, state, SM8150_USB_PHY_CTRL1_OFFSET,
                            SM8150_USB_PHY_CTRL1_VBUSVLDEXT0,
                            SM8150_USB_PHY_CTRL1_VBUSVLDEXT0);
    if (status != SM8150_USB_PHY_OK) {
        return status;
    }

    /* raphael qcom,param-override-seq: full 32-bit write value at offset
     * (phy-msm-snps-hs.c:335-349,418-420), placed where femto-v2 applies
     * update_seq_cfg (:436-442). */
    for (index = 0u; index < SM8150_USB_PHY_PARAM_OVERRIDE_COUNT; index++) {
        status = phy_write(hw, state, phy_overrides[index].offset,
                           phy_overrides[index].value);
        if (status != SM8150_USB_PHY_OK) {
            return status;
        }
        state->override_count++;
    }

    /* phy-qcom-snps-femto-v2.c:444-465. */
    status = phy_write_mask(hw, state, SM8150_USB_PHY_CTRL_COMMON2_OFFSET,
                            SM8150_USB_PHY_CTRL_COMMON2_VREGBYPASS,
                            SM8150_USB_PHY_CTRL_COMMON2_VREGBYPASS);
    if (status != SM8150_USB_PHY_OK) {
        return status;
    }
    status = phy_write_mask(
        hw, state, SM8150_USB_PHY_CTRL2_OFFSET,
        SM8150_USB_PHY_CTRL2_USB2_SUSPEND_N_SEL |
            SM8150_USB_PHY_CTRL2_USB2_SUSPEND_N,
        SM8150_USB_PHY_CTRL2_USB2_SUSPEND_N_SEL |
            SM8150_USB_PHY_CTRL2_USB2_SUSPEND_N);
    if (status != SM8150_USB_PHY_OK) {
        return status;
    }
    status = phy_write_mask(hw, state, SM8150_USB_PHY_UTMI_CTRL0_OFFSET,
                            SM8150_USB_PHY_UTMI_CTRL0_SLEEPM,
                            SM8150_USB_PHY_UTMI_CTRL0_SLEEPM);
    if (status != SM8150_USB_PHY_OK) {
        return status;
    }
    status = phy_write_mask(hw, state, SM8150_USB_PHY_CTRL_COMMON0_OFFSET,
                            SM8150_USB_PHY_CTRL_COMMON0_SIDDQ, 0u);
    if (status != SM8150_USB_PHY_OK) {
        return status;
    }
    status = phy_write_mask(hw, state, SM8150_USB_PHY_UTMI_CTRL5_OFFSET,
                            SM8150_USB_PHY_UTMI_CTRL5_POR, 0u);
    if (status != SM8150_USB_PHY_OK) {
        return status;
    }
    status = phy_write_mask(hw, state, SM8150_USB_PHY_CTRL2_OFFSET,
                            SM8150_USB_PHY_CTRL2_USB2_SUSPEND_N_SEL, 0u);
    if (status != SM8150_USB_PHY_OK) {
        return status;
    }
    status = phy_write_mask(hw, state, SM8150_USB_PHY_CFG0_OFFSET,
                            SM8150_USB_PHY_CFG0_CMN_CTRL_OVERRIDE_EN, 0u);
    if (status != SM8150_USB_PHY_OK) {
        return status;
    }

    state->initialized = true;
    return SM8150_USB_PHY_OK;
}
