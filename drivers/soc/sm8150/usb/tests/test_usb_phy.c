/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for drivers/soc/sm8150/usb HS PHY femto-v2 bring-up
 * (sm8150_usb_phy.c).
 *
 * These checks catch:
 *   - wrong override pair table/order or value/offset semantics;
 *   - reset assert/delay/deassert order, missing 100..150 us delay or reset
 *     failure swallowing;
 *   - wrong register offsets/masks/order (CFG0, UTMI_CTRL5, COMMON0/1/2,
 *     CTRL1/2, REFCLK_CTRL) or clobbering unrelated register bits;
 *   - read/write/delay/reset/power failure propagation and acceptance of
 *     invalid arguments.
 */
#include <stdio.h>
#include <string.h>

#include "sm8150_usb.h"
#include "sm8150_usb_phy.h"

struct phy_mock {
    uint32_t regs[SM8150_USB_HS_PHY_SIZE / 4u];
    int read_fail_at;
    int write_fail_at;
    int reset_fail_at;
    int delay_fail_at;
    int power_result;
    int reads;
    int writes;
    uint32_t write_offsets[256];
    uint32_t write_values[256];
    int resets;
    bool reset_assert[4];
    int delays;
    uint32_t delay_values[8];
    int powers;
    bool power_on[4];
    int order[64];
    int order_count;
};

static struct phy_mock mock;
static int failures;

static void check(int condition, const char *defect)
{
    if (!condition) {
        fprintf(stderr, "FAIL: %s\n", defect);
        failures++;
    }
}

static void mock_reset(void)
{
    memset(&mock, 0, sizeof(mock));
    mock.read_fail_at = -1;
    mock.write_fail_at = -1;
    mock.reset_fail_at = -1;
    mock.delay_fail_at = -1;
}

static void order_add(int code)
{
    if (mock.order_count < 64) {
        mock.order[mock.order_count++] = code;
    }
}

static int mock_read(void *ctx, uint32_t offset, uint32_t *value)
{
    (void)ctx;
    if (mock.reads == mock.read_fail_at) {
        mock.reads++;
        return 1;
    }
    mock.reads++;
    if ((offset & 3u) != 0u || offset + 4u > SM8150_USB_HS_PHY_SIZE) {
        return 1;
    }
    *value = mock.regs[offset / 4u];
    return 0;
}

static int mock_write(void *ctx, uint32_t offset, uint32_t value)
{
    (void)ctx;
    if (mock.writes == mock.write_fail_at) {
        mock.writes++;
        return 1;
    }
    if ((offset & 3u) != 0u || offset + 4u > SM8150_USB_HS_PHY_SIZE) {
        return 1;
    }
    if (mock.writes < 256) {
        mock.write_offsets[mock.writes] = offset;
        mock.write_values[mock.writes] = value;
    }
    mock.regs[offset / 4u] = value;
    mock.writes++;
    return 0;
}

static int mock_delay(void *ctx, uint32_t microseconds)
{
    (void)ctx;
    if (mock.delays == mock.delay_fail_at) {
        mock.delays++;
        return 1;
    }
    if (mock.delays < 8) {
        mock.delay_values[mock.delays] = microseconds;
    }
    mock.delays++;
    order_add(2);
    return 0;
}

static int mock_reset_line(void *ctx, const char *reset_name, bool assert)
{
    (void)ctx;
    if (mock.resets == mock.reset_fail_at) {
        mock.resets++;
        return 1;
    }
    check(reset_name != NULL &&
              strcmp(reset_name, SM8150_USB_PHY_RESET_NAME) == 0,
          "PHY reset must use GCC_QUSB2PHY_PRIM_BCR");
    if (mock.resets < 4) {
        mock.reset_assert[mock.resets] = assert;
    }
    mock.resets++;
    order_add(assert ? 1 : 3);
    return 0;
}

static int mock_power(void *ctx, bool on)
{
    (void)ctx;
    if (mock.powers < 4) {
        mock.power_on[mock.powers] = on;
    }
    mock.powers++;
    order_add(4);
    return mock.power_result;
}

static struct sm8150_usb_phy_hw make_hw(void)
{
    struct sm8150_usb_phy_hw hw;

    hw.ctx = NULL;
    hw.read32 = mock_read;
    hw.write32 = mock_write;
    hw.delay_us = mock_delay;
    hw.reset = mock_reset_line;
    hw.power_on = mock_power;
    return hw;
}

static uint32_t reg(uint32_t offset)
{
    return mock.regs[offset / 4u];
}

int main(void)
{
    struct sm8150_usb_phy_hw hw = make_hw();
    struct sm8150_usb_phy_state state;
    const struct sm8150_usb_phy_override_write *overrides;
    size_t count = 0u;
    uint32_t poll;

    overrides = sm8150_usb_phy_overrides(&count);
    check(overrides != NULL && count == 2u,
          "override table must expose two pairs");
    check(overrides[0].value == 0x83u && overrides[0].offset == 0x70u &&
              overrides[1].value == 0x2cu &&
              overrides[1].offset == 0x74u,
          "raphael qcom,param-override-seq pairs must be <value offset>");

    /* Zero-initialized registers: check every programmed mask/value. */
    mock_reset();
    memset(&state, 0, sizeof(state));
    check(sm8150_usb_phy_init(&state, &hw) == SM8150_USB_PHY_OK,
          "baseline PHY init must succeed");
    check(state.initialized, "PHY state must be initialized");
    check(state.override_count == 2u, "PHY must apply two overrides");
    check(mock.powers == 1 && mock.power_on[0],
          "PHY init must call optional power_on(true) first");
    check(mock.resets == 2 && mock.reset_assert[0] &&
              !mock.reset_assert[1],
          "PHY reset must assert then deassert");
    check(mock.order_count >= 4 && mock.order[0] == 4 &&
              mock.order[1] == 1 && mock.order[2] == 2 &&
              mock.order[3] == 3,
          "PHY order must be power -> assert -> delay -> deassert");
    check(mock.delays == 1 &&
              mock.delay_values[0] == SM8150_USB_PHY_RESET_DELAY_MAX_US,
          "PHY must wait the 100..150 us sourced reset delay");
    check(reg(SM8150_USB_PHY_CFG0_OFFSET) == 0u,
          "CFG0 override enable must be cleared at end");
    check(reg(SM8150_USB_PHY_UTMI_CTRL5_OFFSET) == 0u,
          "UTMI_CTRL5 POR must be toggled 1->0");
    check(reg(SM8150_USB_PHY_CTRL_COMMON0_OFFSET) == 0u,
          "COMMON0 FSEL must be cleared and SIDDQ left clear");
    check(reg(SM8150_USB_PHY_CTRL_COMMON1_OFFSET) == 0x30u,
          "COMMON1 must set PLLBTUNE and VBUSVLDEXTSEL0");
    check(reg(SM8150_USB_PHY_REFCLK_CTRL_OFFSET) == 0x2u,
          "REFCLK_CTRL must select default differential clock");
    check(reg(SM8150_USB_PHY_CTRL1_OFFSET) == 0x1u,
          "CTRL1 must set VBUSVLDEXT0");
    check(reg(SM8150_USB_PHY_OVERRIDE_X1_OFFSET) == 0x83u &&
              reg(SM8150_USB_PHY_OVERRIDE_X2_OFFSET) == 0x2cu,
          "override registers must receive full 32-bit writes");
    check(reg(SM8150_USB_PHY_CTRL_COMMON2_OFFSET) == 0x1u,
          "COMMON2 must set VREGBYPASS");
    check(reg(SM8150_USB_PHY_CTRL2_OFFSET) ==
              SM8150_USB_PHY_CTRL2_USB2_SUSPEND_N,
          "CTRL2 must set SUSPEND_N and clear SUSPEND_N_SEL");
    check(reg(SM8150_USB_PHY_UTMI_CTRL0_OFFSET) == 0x1u,
          "UTMI_CTRL0 must set SLEEPM");

    /* Preserve unrelated bits under masks. */
    mock_reset();
    for (poll = 0u; poll < SM8150_USB_HS_PHY_SIZE / 4u; poll++) {
        mock.regs[poll] = 0xffffffffu;
    }
    memset(&state, 0, sizeof(state));
    check(sm8150_usb_phy_init(&state, &hw) == SM8150_USB_PHY_OK,
          "patterned-register PHY init must succeed");
    check(reg(SM8150_USB_PHY_CTRL_COMMON0_OFFSET) == 0xffffff8bu,
          "COMMON0 mask must only clear FSEL and SIDDQ bits");
    check(reg(SM8150_USB_PHY_UTMI_CTRL5_OFFSET) == 0xfffffffdu,
          "UTMI_CTRL5 must only toggle POR bit");
    check(reg(SM8150_USB_PHY_CFG0_OFFSET) == 0xfffffffdu,
          "CFG0 must only toggle CMN override enable");
    check(reg(SM8150_USB_PHY_REFCLK_CTRL_OFFSET) == 0xfffffffeu,
          "REFCLK_CTRL mask must only select low two bits");
    check(reg(SM8150_USB_PHY_CTRL2_OFFSET) == 0xfffffff7u,
          "CTRL2 must set SUSPEND_N/SEL then clear SUSPEND_N_SEL");
    check(reg(SM8150_USB_PHY_OVERRIDE_X1_OFFSET) == 0x83u &&
              reg(SM8150_USB_PHY_OVERRIDE_X2_OFFSET) == 0x2cu,
          "full-width override writes replace the whole register");

    /* Failure propagation and invalid arguments. */
    mock_reset();
    check(sm8150_usb_phy_init(NULL, &hw) ==
              SM8150_USB_PHY_ERR_INVALID_ARGUMENT,
          "NULL state must be rejected");
    check(sm8150_usb_phy_init(&state, NULL) ==
              SM8150_USB_PHY_ERR_INVALID_ARGUMENT,
          "NULL hw must be rejected");
    {
        struct sm8150_usb_phy_hw bad = hw;
        bad.read32 = NULL;
        check(sm8150_usb_phy_init(&state, &bad) ==
                  SM8150_USB_PHY_ERR_INVALID_ARGUMENT,
              "missing read callback must be rejected");
        bad = hw;
        bad.reset = NULL;
        check(sm8150_usb_phy_init(&state, &bad) ==
                  SM8150_USB_PHY_ERR_INVALID_ARGUMENT,
              "missing reset callback must be rejected");
    }
    mock_reset();
    mock.power_result = 1;
    state.initialized = true;
    check(sm8150_usb_phy_init(&state, &hw) == SM8150_USB_PHY_ERR_POWER &&
              !state.initialized,
          "power_on failure must propagate");
    mock_reset();
    mock.reset_fail_at = 0;
    check(sm8150_usb_phy_init(&state, &hw) == SM8150_USB_PHY_ERR_RESET &&
              !state.initialized,
          "reset assert failure must propagate");
    mock_reset();
    mock.reset_fail_at = 1;
    check(sm8150_usb_phy_init(&state, &hw) == SM8150_USB_PHY_ERR_RESET,
          "reset deassert failure must propagate");
    mock_reset();
    mock.delay_fail_at = 0;
    check(sm8150_usb_phy_init(&state, &hw) == SM8150_USB_PHY_ERR_DELAY,
          "reset delay failure must propagate");
    mock_reset();
    mock.write_fail_at = 3;
    check(sm8150_usb_phy_init(&state, &hw) == SM8150_USB_PHY_ERR_MMIO,
          "PHY write failure must propagate");
    mock_reset();
    mock.read_fail_at = 5;
    check(sm8150_usb_phy_init(&state, &hw) == SM8150_USB_PHY_ERR_MMIO,
          "PHY read failure must propagate");

    if (failures != 0) {
        return 1;
    }
    printf("sm8150_usb_phy_host: all checks passed\n");
    return 0;
}
