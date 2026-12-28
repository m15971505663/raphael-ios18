/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal SM8150/raphael clock + RPMh resource-vote core (T-M1-11).
 *
 * Hardware facts are transcribed from boards/raphael/board.toml [clock] and
 * the pinned mainline Linux commit in pins/linux-reference.toml; citations
 * live in include/sm8150_clock_rpmh.h, the generated facts header and
 * README.md. Portable C11 only: no MMIO, no libc, no allocation, no locking.
 */
#include "sm8150_clock_rpmh.h"

__attribute__((used)) const char raphael_sm8150_clock_rpmh_marker[] =
    "raphael-ios18-sm8150-clock-rpmh-module";

enum clock_rcg_id {
    RCG_NONE = 0,
    RCG_UFS_PHY_AXI_CLK_SRC,
    RCG_UFS_PHY_ICE_CORE_CLK_SRC,
    RCG_UFS_PHY_UNIPRO_CORE_CLK_SRC,
    RCG_USB30_PRIM_MASTER_CLK_SRC,
    RCG_USB30_PRIM_MOCK_UTMI_CLK_SRC,
    RCG_COUNT,
};

enum clock_rate_table_id {
    RATE_UFS_PHY_AXI = 0,
    RATE_UFS_COMMON,
    RATE_USB30_PRIM_MASTER,
    RATE_USB30_PRIM_MOCK_UTMI,
    RATE_COUNT,
};

#include "sm8150_clock_rpmh_facts.h"

struct clock_rate_entry {
    uint32_t freq_hz;
    uint8_t src_cfg;
    uint8_t pre_div;
};

static const struct clock_rate_entry ufs_phy_axi_rates[] = {
    { SM8150_CLOCK_RATE_UFS_PHY_AXI_0_FREQ_HZ,
      SM8150_CLOCK_RATE_UFS_PHY_AXI_0_SRC_CFG,
      SM8150_CLOCK_RATE_UFS_PHY_AXI_0_PRE_DIV },
    { SM8150_CLOCK_RATE_UFS_PHY_AXI_1_FREQ_HZ,
      SM8150_CLOCK_RATE_UFS_PHY_AXI_1_SRC_CFG,
      SM8150_CLOCK_RATE_UFS_PHY_AXI_1_PRE_DIV },
    { SM8150_CLOCK_RATE_UFS_PHY_AXI_2_FREQ_HZ,
      SM8150_CLOCK_RATE_UFS_PHY_AXI_2_SRC_CFG,
      SM8150_CLOCK_RATE_UFS_PHY_AXI_2_PRE_DIV },
    { SM8150_CLOCK_RATE_UFS_PHY_AXI_3_FREQ_HZ,
      SM8150_CLOCK_RATE_UFS_PHY_AXI_3_SRC_CFG,
      SM8150_CLOCK_RATE_UFS_PHY_AXI_3_PRE_DIV },
    { SM8150_CLOCK_RATE_UFS_PHY_AXI_4_FREQ_HZ,
      SM8150_CLOCK_RATE_UFS_PHY_AXI_4_SRC_CFG,
      SM8150_CLOCK_RATE_UFS_PHY_AXI_4_PRE_DIV },
};

static const struct clock_rate_entry ufs_common_rates[] = {
    { SM8150_CLOCK_RATE_UFS_COMMON_0_FREQ_HZ,
      SM8150_CLOCK_RATE_UFS_COMMON_0_SRC_CFG,
      SM8150_CLOCK_RATE_UFS_COMMON_0_PRE_DIV },
    { SM8150_CLOCK_RATE_UFS_COMMON_1_FREQ_HZ,
      SM8150_CLOCK_RATE_UFS_COMMON_1_SRC_CFG,
      SM8150_CLOCK_RATE_UFS_COMMON_1_PRE_DIV },
    { SM8150_CLOCK_RATE_UFS_COMMON_2_FREQ_HZ,
      SM8150_CLOCK_RATE_UFS_COMMON_2_SRC_CFG,
      SM8150_CLOCK_RATE_UFS_COMMON_2_PRE_DIV },
    { SM8150_CLOCK_RATE_UFS_COMMON_3_FREQ_HZ,
      SM8150_CLOCK_RATE_UFS_COMMON_3_SRC_CFG,
      SM8150_CLOCK_RATE_UFS_COMMON_3_PRE_DIV },
};

static const struct clock_rate_entry usb30_master_rates[] = {
    { SM8150_CLOCK_RATE_USB30_PRIM_MASTER_0_FREQ_HZ,
      SM8150_CLOCK_RATE_USB30_PRIM_MASTER_0_SRC_CFG,
      SM8150_CLOCK_RATE_USB30_PRIM_MASTER_0_PRE_DIV },
    { SM8150_CLOCK_RATE_USB30_PRIM_MASTER_1_FREQ_HZ,
      SM8150_CLOCK_RATE_USB30_PRIM_MASTER_1_SRC_CFG,
      SM8150_CLOCK_RATE_USB30_PRIM_MASTER_1_PRE_DIV },
    { SM8150_CLOCK_RATE_USB30_PRIM_MASTER_2_FREQ_HZ,
      SM8150_CLOCK_RATE_USB30_PRIM_MASTER_2_SRC_CFG,
      SM8150_CLOCK_RATE_USB30_PRIM_MASTER_2_PRE_DIV },
    { SM8150_CLOCK_RATE_USB30_PRIM_MASTER_3_FREQ_HZ,
      SM8150_CLOCK_RATE_USB30_PRIM_MASTER_3_SRC_CFG,
      SM8150_CLOCK_RATE_USB30_PRIM_MASTER_3_PRE_DIV },
    { SM8150_CLOCK_RATE_USB30_PRIM_MASTER_4_FREQ_HZ,
      SM8150_CLOCK_RATE_USB30_PRIM_MASTER_4_SRC_CFG,
      SM8150_CLOCK_RATE_USB30_PRIM_MASTER_4_PRE_DIV },
};

static const struct clock_rate_entry usb30_mock_utmi_rates[] = {
    { SM8150_CLOCK_RATE_USB30_PRIM_MOCK_UTMI_0_FREQ_HZ,
      SM8150_CLOCK_RATE_USB30_PRIM_MOCK_UTMI_0_SRC_CFG,
      SM8150_CLOCK_RATE_USB30_PRIM_MOCK_UTMI_0_PRE_DIV },
    { SM8150_CLOCK_RATE_USB30_PRIM_MOCK_UTMI_1_FREQ_HZ,
      SM8150_CLOCK_RATE_USB30_PRIM_MOCK_UTMI_1_SRC_CFG,
      SM8150_CLOCK_RATE_USB30_PRIM_MOCK_UTMI_1_PRE_DIV },
    { SM8150_CLOCK_RATE_USB30_PRIM_MOCK_UTMI_2_FREQ_HZ,
      SM8150_CLOCK_RATE_USB30_PRIM_MOCK_UTMI_2_SRC_CFG,
      SM8150_CLOCK_RATE_USB30_PRIM_MOCK_UTMI_2_PRE_DIV },
};

struct clock_rate_table {
    const struct clock_rate_entry *entries;
    size_t count;
};

static const struct clock_rate_table rate_tables[RATE_COUNT] = {
    [RATE_UFS_PHY_AXI] = {
        ufs_phy_axi_rates,
        SM8150_CLOCK_RATE_UFS_PHY_AXI_COUNT,
    },
    [RATE_UFS_COMMON] = {
        ufs_common_rates,
        SM8150_CLOCK_RATE_UFS_COMMON_COUNT,
    },
    [RATE_USB30_PRIM_MASTER] = {
        usb30_master_rates,
        SM8150_CLOCK_RATE_USB30_PRIM_MASTER_COUNT,
    },
    [RATE_USB30_PRIM_MOCK_UTMI] = {
        usb30_mock_utmi_rates,
        SM8150_CLOCK_RATE_USB30_PRIM_MOCK_UTMI_COUNT,
    },
};

struct clock_rcg_desc {
    uint32_t cmd_rcgr;
    uint8_t hid_width;
    enum clock_rate_table_id rate_table;
};

static const struct clock_rcg_desc rcg_descs[RCG_COUNT] = {
    [RCG_UFS_PHY_AXI_CLK_SRC] = {
        SM8150_CLOCK_RCG_GCC_UFS_PHY_AXI_CLK_SRC_CMD_RCGR,
        SM8150_CLOCK_RCG_GCC_UFS_PHY_AXI_CLK_SRC_HID_WIDTH,
        SM8150_CLOCK_RCG_GCC_UFS_PHY_AXI_CLK_SRC_RATE_TABLE,
    },
    [RCG_UFS_PHY_ICE_CORE_CLK_SRC] = {
        SM8150_CLOCK_RCG_GCC_UFS_PHY_ICE_CORE_CLK_SRC_CMD_RCGR,
        SM8150_CLOCK_RCG_GCC_UFS_PHY_ICE_CORE_CLK_SRC_HID_WIDTH,
        SM8150_CLOCK_RCG_GCC_UFS_PHY_ICE_CORE_CLK_SRC_RATE_TABLE,
    },
    [RCG_UFS_PHY_UNIPRO_CORE_CLK_SRC] = {
        SM8150_CLOCK_RCG_GCC_UFS_PHY_UNIPRO_CORE_CLK_SRC_CMD_RCGR,
        SM8150_CLOCK_RCG_GCC_UFS_PHY_UNIPRO_CORE_CLK_SRC_HID_WIDTH,
        SM8150_CLOCK_RCG_GCC_UFS_PHY_UNIPRO_CORE_CLK_SRC_RATE_TABLE,
    },
    [RCG_USB30_PRIM_MASTER_CLK_SRC] = {
        SM8150_CLOCK_RCG_GCC_USB30_PRIM_MASTER_CLK_SRC_CMD_RCGR,
        SM8150_CLOCK_RCG_GCC_USB30_PRIM_MASTER_CLK_SRC_HID_WIDTH,
        SM8150_CLOCK_RCG_GCC_USB30_PRIM_MASTER_CLK_SRC_RATE_TABLE,
    },
    [RCG_USB30_PRIM_MOCK_UTMI_CLK_SRC] = {
        SM8150_CLOCK_RCG_GCC_USB30_PRIM_MOCK_UTMI_CLK_SRC_CMD_RCGR,
        SM8150_CLOCK_RCG_GCC_USB30_PRIM_MOCK_UTMI_CLK_SRC_HID_WIDTH,
        SM8150_CLOCK_RCG_GCC_USB30_PRIM_MOCK_UTMI_CLK_SRC_RATE_TABLE,
    },
};

struct clock_branch_desc {
    uint32_t enable_reg;
    uint32_t enable_mask;
    uint32_t halt_reg;
    uint32_t halt_check;
    uint32_t hwcg_reg;
    uint8_t hwcg_bit;
    bool critical;
    enum clock_rcg_id rcg;
};

static const struct clock_branch_desc branch_descs[SM8150_CLOCK_GCC_CPUSS_RBCPR + 1] = {
    [SM8150_CLOCK_GCC_UFS_PHY_AXI] = {
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_AXI_CLK_ENABLE_REG,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_AXI_CLK_ENABLE_MASK,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_AXI_CLK_HALT_REG,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_AXI_CLK_HALT_CHECK,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_AXI_CLK_HWCG_REG,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_AXI_CLK_HWCG_BIT,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_AXI_CLK_CRITICAL != 0u,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_AXI_CLK_RCG,
    },
    [SM8150_CLOCK_GCC_AGGRE_UFS_PHY_AXI] = {
        SM8150_CLOCK_BRANCH_GCC_AGGRE_UFS_PHY_AXI_CLK_ENABLE_REG,
        SM8150_CLOCK_BRANCH_GCC_AGGRE_UFS_PHY_AXI_CLK_ENABLE_MASK,
        SM8150_CLOCK_BRANCH_GCC_AGGRE_UFS_PHY_AXI_CLK_HALT_REG,
        SM8150_CLOCK_BRANCH_GCC_AGGRE_UFS_PHY_AXI_CLK_HALT_CHECK,
        SM8150_CLOCK_BRANCH_GCC_AGGRE_UFS_PHY_AXI_CLK_HWCG_REG,
        SM8150_CLOCK_BRANCH_GCC_AGGRE_UFS_PHY_AXI_CLK_HWCG_BIT,
        SM8150_CLOCK_BRANCH_GCC_AGGRE_UFS_PHY_AXI_CLK_CRITICAL != 0u,
        SM8150_CLOCK_BRANCH_GCC_AGGRE_UFS_PHY_AXI_CLK_RCG,
    },
    [SM8150_CLOCK_GCC_UFS_PHY_AHB] = {
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_AHB_CLK_ENABLE_REG,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_AHB_CLK_ENABLE_MASK,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_AHB_CLK_HALT_REG,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_AHB_CLK_HALT_CHECK,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_AHB_CLK_HWCG_REG,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_AHB_CLK_HWCG_BIT,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_AHB_CLK_CRITICAL != 0u,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_AHB_CLK_RCG,
    },
    [SM8150_CLOCK_GCC_UFS_PHY_UNIPRO_CORE] = {
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_UNIPRO_CORE_CLK_ENABLE_REG,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_UNIPRO_CORE_CLK_ENABLE_MASK,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_UNIPRO_CORE_CLK_HALT_REG,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_UNIPRO_CORE_CLK_HALT_CHECK,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_UNIPRO_CORE_CLK_HWCG_REG,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_UNIPRO_CORE_CLK_HWCG_BIT,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_UNIPRO_CORE_CLK_CRITICAL != 0u,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_UNIPRO_CORE_CLK_RCG,
    },
    [SM8150_CLOCK_GCC_UFS_PHY_TX_SYMBOL_0] = {
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_TX_SYMBOL_0_CLK_ENABLE_REG,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_TX_SYMBOL_0_CLK_ENABLE_MASK,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_TX_SYMBOL_0_CLK_HALT_REG,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_TX_SYMBOL_0_CLK_HALT_CHECK,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_TX_SYMBOL_0_CLK_HWCG_REG,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_TX_SYMBOL_0_CLK_HWCG_BIT,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_TX_SYMBOL_0_CLK_CRITICAL != 0u,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_TX_SYMBOL_0_CLK_RCG,
    },
    [SM8150_CLOCK_GCC_UFS_PHY_RX_SYMBOL_0] = {
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_RX_SYMBOL_0_CLK_ENABLE_REG,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_RX_SYMBOL_0_CLK_ENABLE_MASK,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_RX_SYMBOL_0_CLK_HALT_REG,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_RX_SYMBOL_0_CLK_HALT_CHECK,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_RX_SYMBOL_0_CLK_HWCG_REG,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_RX_SYMBOL_0_CLK_HWCG_BIT,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_RX_SYMBOL_0_CLK_CRITICAL != 0u,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_RX_SYMBOL_0_CLK_RCG,
    },
    [SM8150_CLOCK_GCC_UFS_PHY_RX_SYMBOL_1] = {
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_RX_SYMBOL_1_CLK_ENABLE_REG,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_RX_SYMBOL_1_CLK_ENABLE_MASK,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_RX_SYMBOL_1_CLK_HALT_REG,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_RX_SYMBOL_1_CLK_HALT_CHECK,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_RX_SYMBOL_1_CLK_HWCG_REG,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_RX_SYMBOL_1_CLK_HWCG_BIT,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_RX_SYMBOL_1_CLK_CRITICAL != 0u,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_RX_SYMBOL_1_CLK_RCG,
    },
    [SM8150_CLOCK_GCC_UFS_PHY_ICE_CORE] = {
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_ICE_CORE_CLK_ENABLE_REG,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_ICE_CORE_CLK_ENABLE_MASK,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_ICE_CORE_CLK_HALT_REG,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_ICE_CORE_CLK_HALT_CHECK,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_ICE_CORE_CLK_HWCG_REG,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_ICE_CORE_CLK_HWCG_BIT,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_ICE_CORE_CLK_CRITICAL != 0u,
        SM8150_CLOCK_BRANCH_GCC_UFS_PHY_ICE_CORE_CLK_RCG,
    },
    [SM8150_CLOCK_GCC_CFG_NOC_USB3_PRIM_AXI] = {
        SM8150_CLOCK_BRANCH_GCC_CFG_NOC_USB3_PRIM_AXI_CLK_ENABLE_REG,
        SM8150_CLOCK_BRANCH_GCC_CFG_NOC_USB3_PRIM_AXI_CLK_ENABLE_MASK,
        SM8150_CLOCK_BRANCH_GCC_CFG_NOC_USB3_PRIM_AXI_CLK_HALT_REG,
        SM8150_CLOCK_BRANCH_GCC_CFG_NOC_USB3_PRIM_AXI_CLK_HALT_CHECK,
        SM8150_CLOCK_BRANCH_GCC_CFG_NOC_USB3_PRIM_AXI_CLK_HWCG_REG,
        SM8150_CLOCK_BRANCH_GCC_CFG_NOC_USB3_PRIM_AXI_CLK_HWCG_BIT,
        SM8150_CLOCK_BRANCH_GCC_CFG_NOC_USB3_PRIM_AXI_CLK_CRITICAL != 0u,
        SM8150_CLOCK_BRANCH_GCC_CFG_NOC_USB3_PRIM_AXI_CLK_RCG,
    },
    [SM8150_CLOCK_GCC_USB30_PRIM_MASTER] = {
        SM8150_CLOCK_BRANCH_GCC_USB30_PRIM_MASTER_CLK_ENABLE_REG,
        SM8150_CLOCK_BRANCH_GCC_USB30_PRIM_MASTER_CLK_ENABLE_MASK,
        SM8150_CLOCK_BRANCH_GCC_USB30_PRIM_MASTER_CLK_HALT_REG,
        SM8150_CLOCK_BRANCH_GCC_USB30_PRIM_MASTER_CLK_HALT_CHECK,
        SM8150_CLOCK_BRANCH_GCC_USB30_PRIM_MASTER_CLK_HWCG_REG,
        SM8150_CLOCK_BRANCH_GCC_USB30_PRIM_MASTER_CLK_HWCG_BIT,
        SM8150_CLOCK_BRANCH_GCC_USB30_PRIM_MASTER_CLK_CRITICAL != 0u,
        SM8150_CLOCK_BRANCH_GCC_USB30_PRIM_MASTER_CLK_RCG,
    },
    [SM8150_CLOCK_GCC_AGGRE_USB3_PRIM_AXI] = {
        SM8150_CLOCK_BRANCH_GCC_AGGRE_USB3_PRIM_AXI_CLK_ENABLE_REG,
        SM8150_CLOCK_BRANCH_GCC_AGGRE_USB3_PRIM_AXI_CLK_ENABLE_MASK,
        SM8150_CLOCK_BRANCH_GCC_AGGRE_USB3_PRIM_AXI_CLK_HALT_REG,
        SM8150_CLOCK_BRANCH_GCC_AGGRE_USB3_PRIM_AXI_CLK_HALT_CHECK,
        SM8150_CLOCK_BRANCH_GCC_AGGRE_USB3_PRIM_AXI_CLK_HWCG_REG,
        SM8150_CLOCK_BRANCH_GCC_AGGRE_USB3_PRIM_AXI_CLK_HWCG_BIT,
        SM8150_CLOCK_BRANCH_GCC_AGGRE_USB3_PRIM_AXI_CLK_CRITICAL != 0u,
        SM8150_CLOCK_BRANCH_GCC_AGGRE_USB3_PRIM_AXI_CLK_RCG,
    },
    [SM8150_CLOCK_GCC_USB30_PRIM_SLEEP] = {
        SM8150_CLOCK_BRANCH_GCC_USB30_PRIM_SLEEP_CLK_ENABLE_REG,
        SM8150_CLOCK_BRANCH_GCC_USB30_PRIM_SLEEP_CLK_ENABLE_MASK,
        SM8150_CLOCK_BRANCH_GCC_USB30_PRIM_SLEEP_CLK_HALT_REG,
        SM8150_CLOCK_BRANCH_GCC_USB30_PRIM_SLEEP_CLK_HALT_CHECK,
        SM8150_CLOCK_BRANCH_GCC_USB30_PRIM_SLEEP_CLK_HWCG_REG,
        SM8150_CLOCK_BRANCH_GCC_USB30_PRIM_SLEEP_CLK_HWCG_BIT,
        SM8150_CLOCK_BRANCH_GCC_USB30_PRIM_SLEEP_CLK_CRITICAL != 0u,
        SM8150_CLOCK_BRANCH_GCC_USB30_PRIM_SLEEP_CLK_RCG,
    },
    [SM8150_CLOCK_GCC_USB30_PRIM_MOCK_UTMI] = {
        SM8150_CLOCK_BRANCH_GCC_USB30_PRIM_MOCK_UTMI_CLK_ENABLE_REG,
        SM8150_CLOCK_BRANCH_GCC_USB30_PRIM_MOCK_UTMI_CLK_ENABLE_MASK,
        SM8150_CLOCK_BRANCH_GCC_USB30_PRIM_MOCK_UTMI_CLK_HALT_REG,
        SM8150_CLOCK_BRANCH_GCC_USB30_PRIM_MOCK_UTMI_CLK_HALT_CHECK,
        SM8150_CLOCK_BRANCH_GCC_USB30_PRIM_MOCK_UTMI_CLK_HWCG_REG,
        SM8150_CLOCK_BRANCH_GCC_USB30_PRIM_MOCK_UTMI_CLK_HWCG_BIT,
        SM8150_CLOCK_BRANCH_GCC_USB30_PRIM_MOCK_UTMI_CLK_CRITICAL != 0u,
        SM8150_CLOCK_BRANCH_GCC_USB30_PRIM_MOCK_UTMI_CLK_RCG,
    },
    [SM8150_CLOCK_GCC_USB3_SEC_CLKREF] = {
        SM8150_CLOCK_BRANCH_GCC_USB3_SEC_CLKREF_CLK_ENABLE_REG,
        SM8150_CLOCK_BRANCH_GCC_USB3_SEC_CLKREF_CLK_ENABLE_MASK,
        SM8150_CLOCK_BRANCH_GCC_USB3_SEC_CLKREF_CLK_HALT_REG,
        SM8150_CLOCK_BRANCH_GCC_USB3_SEC_CLKREF_CLK_HALT_CHECK,
        SM8150_CLOCK_BRANCH_GCC_USB3_SEC_CLKREF_CLK_HWCG_REG,
        SM8150_CLOCK_BRANCH_GCC_USB3_SEC_CLKREF_CLK_HWCG_BIT,
        SM8150_CLOCK_BRANCH_GCC_USB3_SEC_CLKREF_CLK_CRITICAL != 0u,
        SM8150_CLOCK_BRANCH_GCC_USB3_SEC_CLKREF_CLK_RCG,
    },
    [SM8150_CLOCK_GCC_CPUSS_DVM_BUS] = {
        SM8150_CLOCK_BRANCH_GCC_CPUSS_DVM_BUS_CLK_ENABLE_REG,
        SM8150_CLOCK_BRANCH_GCC_CPUSS_DVM_BUS_CLK_ENABLE_MASK,
        SM8150_CLOCK_BRANCH_GCC_CPUSS_DVM_BUS_CLK_HALT_REG,
        SM8150_CLOCK_BRANCH_GCC_CPUSS_DVM_BUS_CLK_HALT_CHECK,
        SM8150_CLOCK_BRANCH_GCC_CPUSS_DVM_BUS_CLK_HWCG_REG,
        SM8150_CLOCK_BRANCH_GCC_CPUSS_DVM_BUS_CLK_HWCG_BIT,
        SM8150_CLOCK_BRANCH_GCC_CPUSS_DVM_BUS_CLK_CRITICAL != 0u,
        SM8150_CLOCK_BRANCH_GCC_CPUSS_DVM_BUS_CLK_RCG,
    },
    [SM8150_CLOCK_GCC_CPUSS_GNOC] = {
        SM8150_CLOCK_BRANCH_GCC_CPUSS_GNOC_CLK_ENABLE_REG,
        SM8150_CLOCK_BRANCH_GCC_CPUSS_GNOC_CLK_ENABLE_MASK,
        SM8150_CLOCK_BRANCH_GCC_CPUSS_GNOC_CLK_HALT_REG,
        SM8150_CLOCK_BRANCH_GCC_CPUSS_GNOC_CLK_HALT_CHECK,
        SM8150_CLOCK_BRANCH_GCC_CPUSS_GNOC_CLK_HWCG_REG,
        SM8150_CLOCK_BRANCH_GCC_CPUSS_GNOC_CLK_HWCG_BIT,
        SM8150_CLOCK_BRANCH_GCC_CPUSS_GNOC_CLK_CRITICAL != 0u,
        SM8150_CLOCK_BRANCH_GCC_CPUSS_GNOC_CLK_RCG,
    },
    [SM8150_CLOCK_GCC_CPUSS_RBCPR] = {
        SM8150_CLOCK_BRANCH_GCC_CPUSS_RBCPR_CLK_ENABLE_REG,
        SM8150_CLOCK_BRANCH_GCC_CPUSS_RBCPR_CLK_ENABLE_MASK,
        SM8150_CLOCK_BRANCH_GCC_CPUSS_RBCPR_CLK_HALT_REG,
        SM8150_CLOCK_BRANCH_GCC_CPUSS_RBCPR_CLK_HALT_CHECK,
        SM8150_CLOCK_BRANCH_GCC_CPUSS_RBCPR_CLK_HWCG_REG,
        SM8150_CLOCK_BRANCH_GCC_CPUSS_RBCPR_CLK_HWCG_BIT,
        SM8150_CLOCK_BRANCH_GCC_CPUSS_RBCPR_CLK_CRITICAL != 0u,
        SM8150_CLOCK_BRANCH_GCC_CPUSS_RBCPR_CLK_RCG,
    },
};

struct rpmh_clock_state {
    uint32_t state;
    uint32_t aggr_state;
    uint32_t last_sent_aggr_state;
    uint32_t valid_state_mask;
    enum sm8150_clock_id peer;
};

struct clock_rpmh_context {
    bool initialized;
    struct sm8150_clock_rpmh_backend backend;
    uint32_t cxo_addr;
    struct rpmh_clock_state rpmh_clocks[2];
};

static struct clock_rpmh_context clock_state;

static void clock_rpmh_reset_state(void)
{
    clock_state.initialized = false;
    clock_state.backend.ctx = NULL;
    clock_state.backend.mmio_read32 = NULL;
    clock_state.backend.mmio_write32 = NULL;
    clock_state.backend.delay_us = NULL;
    clock_state.backend.rpmh_send = NULL;
    clock_state.backend.cmd_db = NULL;
    clock_state.backend.cmd_db_size = 0u;
    clock_state.cxo_addr = 0u;
    clock_state.rpmh_clocks[0].state = 0u;
    clock_state.rpmh_clocks[0].aggr_state = 0u;
    clock_state.rpmh_clocks[0].last_sent_aggr_state = 0u;
    clock_state.rpmh_clocks[0].valid_state_mask =
        SM8150_RPMH_CXO_VALID_STATE_MASK;
    clock_state.rpmh_clocks[0].peer = SM8150_CLOCK_RPMH_CXO_A;
    clock_state.rpmh_clocks[1].state = 0u;
    clock_state.rpmh_clocks[1].aggr_state = 0u;
    clock_state.rpmh_clocks[1].last_sent_aggr_state = 0u;
    clock_state.rpmh_clocks[1].valid_state_mask =
        SM8150_RPMH_CXO_A_VALID_STATE_MASK;
    clock_state.rpmh_clocks[1].peer = SM8150_CLOCK_RPMH_CXO;
}

static uint16_t read_le16(const uint8_t *data)
{
    return (uint16_t)((uint16_t)data[0] | ((uint16_t)data[1] << 8));
}

static uint32_t read_le32(const uint8_t *data)
{
    return (uint32_t)data[0] | ((uint32_t)data[1] << 8) |
           ((uint32_t)data[2] << 16) | ((uint32_t)data[3] << 24);
}

enum sm8150_clock_rpmh_status sm8150_rpmh_cmd_db_lookup(
    const uint8_t *db, size_t size, const char *id, uint32_t *addr,
    const uint8_t **aux, size_t *aux_len)
{
    size_t id_len = 0u;
    size_t data_size;
    const uint8_t *data;
    size_t rsc_index;

    if (db == NULL || id == NULL || size < SM8150_RPMH_CMD_DB_HEADER_SIZE) {
        return SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT;
    }
    while (id[id_len] != '\0') {
        id_len++;
        if (id_len > SM8150_RPMH_CMD_DB_ID_LEN) {
            return SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT;
        }
    }
    if (id_len == 0u) {
        return SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT;
    }
    if (db[4] != SM8150_RPMH_CMD_DB_MAGIC_0 ||
        db[5] != SM8150_RPMH_CMD_DB_MAGIC_1 ||
        db[6] != SM8150_RPMH_CMD_DB_MAGIC_2 ||
        db[7] != SM8150_RPMH_CMD_DB_MAGIC_3) {
        return SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT;
    }

    data_size = size - SM8150_RPMH_CMD_DB_HEADER_SIZE;
    data = db + SM8150_RPMH_CMD_DB_HEADER_SIZE;
    for (rsc_index = 0u; rsc_index < SM8150_RPMH_CMD_DB_MAX_SLV_ID;
         rsc_index++) {
        size_t rsc_offset =
            8u + rsc_index * SM8150_RPMH_CMD_DB_RSC_HDR_SIZE;
        uint16_t slv_id = read_le16(db + rsc_offset);
        uint16_t header_offset = read_le16(db + rsc_offset + 2u);
        uint16_t data_offset = read_le16(db + rsc_offset + 4u);
        uint16_t count = read_le16(db + rsc_offset + 6u);
        size_t entry_index;

        if (slv_id == 0u) {
            break;
        }
        if ((size_t)header_offset > data_size ||
            (size_t)count >
                (data_size - (size_t)header_offset) /
                    SM8150_RPMH_CMD_DB_ENTRY_HDR_SIZE) {
            return SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT;
        }
        for (entry_index = 0u; entry_index < (size_t)count; entry_index++) {
            const uint8_t *entry =
                data + header_offset +
                entry_index * SM8150_RPMH_CMD_DB_ENTRY_HDR_SIZE;
            size_t byte_index;
            bool match = true;

            for (byte_index = 0u; byte_index < SM8150_RPMH_CMD_DB_ID_LEN;
                 byte_index++) {
                uint8_t expected =
                    byte_index < id_len ? (uint8_t)id[byte_index] : 0u;
                if (entry[byte_index] != expected) {
                    match = false;
                    break;
                }
            }
            if (!match) {
                continue;
            }
            {
                uint32_t entry_addr = read_le32(entry + 16u);
                uint16_t payload_len = read_le16(entry + 20u);
                uint16_t payload_offset = read_le16(entry + 22u);
                size_t payload_start =
                    (size_t)data_offset + (size_t)payload_offset;

                if (payload_start > data_size ||
                    (size_t)payload_len > data_size - payload_start) {
                    return SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT;
                }
                if (addr != NULL) {
                    *addr = entry_addr;
                }
                if (aux != NULL) {
                    *aux = data + payload_start;
                }
                if (aux_len != NULL) {
                    *aux_len = payload_len;
                }
                return SM8150_CLOCK_RPMH_OK;
            }
        }
    }
    return SM8150_CLOCK_RPMH_ERR_NOT_FOUND;
}

uint32_t sm8150_rpmh_bcm_cmd(bool commit, bool valid, uint16_t vote_x,
                             uint16_t vote_y)
{
    uint32_t cmd = 0u;

    if (commit) {
        cmd |= (uint32_t)1u << SM8150_RPMH_BCM_COMMIT_SHIFT;
    }
    if (valid) {
        cmd |= (uint32_t)1u << SM8150_RPMH_BCM_VALID_SHIFT;
    }
    cmd |= (uint32_t)(vote_x & SM8150_RPMH_BCM_VOTE_MASK)
           << SM8150_RPMH_BCM_VOTE_X_SHIFT;
    cmd |= (uint32_t)(vote_y & SM8150_RPMH_BCM_VOTE_MASK);
    return cmd;
}

enum sm8150_clock_rpmh_status sm8150_clock_rpmh_init(
    const struct sm8150_clock_rpmh_backend *backend)
{
    enum sm8150_clock_rpmh_status status;
    uint32_t addr = 0u;

    clock_rpmh_reset_state();
    if (backend == NULL || backend->mmio_read32 == NULL ||
        backend->mmio_write32 == NULL || backend->delay_us == NULL ||
        backend->rpmh_send == NULL || backend->cmd_db == NULL ||
        backend->cmd_db_size == 0u) {
        return SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT;
    }
    status = sm8150_rpmh_cmd_db_lookup(
        backend->cmd_db, backend->cmd_db_size, SM8150_RPMH_CXO_RESOURCE,
        &addr, NULL, NULL);
    if (status != SM8150_CLOCK_RPMH_OK) {
        return status;
    }
    if (addr == 0u) {
        return SM8150_CLOCK_RPMH_ERR_NOT_FOUND;
    }
    clock_state.backend = *backend;
    clock_state.cxo_addr = addr;
    clock_state.initialized = true;
    return SM8150_CLOCK_RPMH_OK;
}

void sm8150_clock_rpmh_deinit(void)
{
    clock_rpmh_reset_state();
}

enum sm8150_clock_rpmh_status sm8150_rpmh_vote(enum sm8150_rpmh_state state,
                                               uint32_t addr, uint32_t data,
                                               bool wait_for_completion)
{
    struct sm8150_rpmh_cmd cmd;

    if (!clock_state.initialized) {
        return SM8150_CLOCK_RPMH_ERR_NOT_INITIALIZED;
    }
    if ((unsigned int)state > (unsigned int)SM8150_RPMH_ACTIVE ||
        addr == 0u) {
        return SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT;
    }
    cmd.addr = addr;
    cmd.data = data;
    if (clock_state.backend.rpmh_send(clock_state.backend.ctx, state, &cmd,
                                      1u, wait_for_completion) != 0) {
        return SM8150_CLOCK_RPMH_ERR_TRANSPORT;
    }
    return SM8150_CLOCK_RPMH_OK;
}

static enum sm8150_clock_rpmh_status mmio_read(uint32_t offset,
                                               uint32_t *value)
{
    if (clock_state.backend.mmio_read32(
            clock_state.backend.ctx, SM8150_CLOCK_GCC_BASE + offset,
            value) != 0) {
        return SM8150_CLOCK_RPMH_ERR_TRANSPORT;
    }
    return SM8150_CLOCK_RPMH_OK;
}

static enum sm8150_clock_rpmh_status mmio_write(uint32_t offset,
                                                uint32_t value)
{
    if (clock_state.backend.mmio_write32(
            clock_state.backend.ctx, SM8150_CLOCK_GCC_BASE + offset,
            value) != 0) {
        return SM8150_CLOCK_RPMH_ERR_TRANSPORT;
    }
    return SM8150_CLOCK_RPMH_OK;
}

static enum sm8150_clock_rpmh_status mmio_update_bits(uint32_t offset,
                                                      uint32_t mask,
                                                      uint32_t value)
{
    uint32_t old_value;
    uint32_t new_value;
    enum sm8150_clock_rpmh_status status;

    status = mmio_read(offset, &old_value);
    if (status != SM8150_CLOCK_RPMH_OK) {
        return status;
    }
    new_value = (old_value & ~mask) | (value & mask);
    if (new_value == old_value) {
        return SM8150_CLOCK_RPMH_OK;
    }
    return mmio_write(offset, new_value);
}

static enum sm8150_clock_rpmh_status clock_delay(uint32_t microseconds)
{
    if (clock_state.backend.delay_us(clock_state.backend.ctx,
                                     microseconds) != 0) {
        return SM8150_CLOCK_RPMH_ERR_TRANSPORT;
    }
    return SM8150_CLOCK_RPMH_OK;
}

static enum sm8150_clock_rpmh_status branch_check_halt(
    const struct clock_branch_desc *desc, bool enabling, bool *halted)
{
    uint32_t value;
    uint32_t masked;
    enum sm8150_clock_rpmh_status status;
    bool invert = desc->halt_check == 1u;

    status = mmio_read(desc->halt_reg, &value);
    if (status != SM8150_CLOCK_RPMH_OK) {
        return status;
    }
    masked = value &
             (SM8150_CLOCK_CBCR_CLK_OFF | SM8150_CLOCK_CBCR_NOC_FSM_STATUS);
    if (enabling) {
        *halted =
            ((masked & SM8150_CLOCK_CBCR_CLK_OFF) ==
             (invert ? SM8150_CLOCK_CBCR_CLK_OFF : 0u)) ||
            (((masked & SM8150_CLOCK_CBCR_NOC_FSM_STATUS) >> 28) ==
             SM8150_CLOCK_FSM_STATUS_ON);
    } else {
        *halted =
            ((masked & SM8150_CLOCK_CBCR_CLK_OFF) ==
             (invert ? 0u : SM8150_CLOCK_CBCR_CLK_OFF));
    }
    return SM8150_CLOCK_RPMH_OK;
}

static enum sm8150_clock_rpmh_status branch_wait(
    const struct clock_branch_desc *desc, bool enabling)
{
    enum sm8150_clock_rpmh_status status;
    bool voted = (desc->halt_check & SM8150_CLOCK_HALT_VOTED) != 0u;
    uint32_t count;

    if (desc->halt_check == SM8150_CLOCK_HALT_SKIP) {
        return SM8150_CLOCK_RPMH_OK;
    }
    if (desc->hwcg_reg != 0u) {
        uint32_t value;

        status = mmio_read(desc->hwcg_reg, &value);
        if (status != SM8150_CLOCK_RPMH_OK) {
            return status;
        }
        if ((value & ((uint32_t)1u << desc->hwcg_bit)) != 0u) {
            return SM8150_CLOCK_RPMH_OK;
        }
    }
    if (desc->halt_check == 2u || (!enabling && voted)) {
        return clock_delay(SM8150_CLOCK_HALT_VOTED_DELAY_US);
    }
    if (desc->halt_check == 1u || desc->halt_check == SM8150_CLOCK_HALT ||
        (enabling && voted)) {
        for (count = 0u; count < SM8150_CLOCK_BRANCH_HALT_COUNT; count++) {
            bool halted = false;

            status = branch_check_halt(desc, enabling, &halted);
            if (status != SM8150_CLOCK_RPMH_OK) {
                return status;
            }
            if (halted) {
                return SM8150_CLOCK_RPMH_OK;
            }
            status = clock_delay(SM8150_CLOCK_DELAY_US);
            if (status != SM8150_CLOCK_RPMH_OK) {
                return status;
            }
        }
        return SM8150_CLOCK_RPMH_ERR_TIMEOUT;
    }
    return SM8150_CLOCK_RPMH_OK;
}

static enum sm8150_clock_rpmh_status rpmh_clock_send_aggregate(
    struct rpmh_clock_state *clock, size_t index)
{
    struct sm8150_rpmh_cmd cmd;
    struct rpmh_clock_state *peer =
        &clock_state.rpmh_clocks[1u - index];
    uint32_t command_state = clock->aggr_state;
    unsigned int rpmh_state;

    cmd.addr = clock_state.cxo_addr;
    cmd.data = 0u;
    for (rpmh_state = (unsigned int)SM8150_RPMH_SLEEP;
         rpmh_state <= (unsigned int)SM8150_RPMH_ACTIVE; rpmh_state++) {
        uint32_t bit = (uint32_t)1u << rpmh_state;

        if ((clock->last_sent_aggr_state & bit) ==
            (clock->aggr_state & bit)) {
            continue;
        }
        if ((command_state & bit) != 0u) {
            cmd.data = SM8150_RPMH_CXO_ON_VALUE;
        }
        {
            bool wait = command_state != 0u &&
                        rpmh_state == (unsigned int)SM8150_RPMH_ACTIVE;
            if (clock_state.backend.rpmh_send(
                    clock_state.backend.ctx,
                    (enum sm8150_rpmh_state)rpmh_state, &cmd, 1u, wait) !=
                0) {
                return SM8150_CLOCK_RPMH_ERR_TRANSPORT;
            }
        }
    }
    clock->last_sent_aggr_state = clock->aggr_state;
    peer->last_sent_aggr_state = clock->aggr_state;
    return SM8150_CLOCK_RPMH_OK;
}

static enum sm8150_clock_rpmh_status rpmh_clock_apply(size_t index,
                                                      bool enable)
{
    struct rpmh_clock_state *clock = &clock_state.rpmh_clocks[index];
    struct rpmh_clock_state *peer =
        &clock_state.rpmh_clocks[1u - index];
    uint32_t old_state = clock->state;
    uint32_t old_aggr = clock->aggr_state;
    uint32_t old_peer_aggr = peer->aggr_state;
    enum sm8150_clock_rpmh_status status;

    clock->state = enable ? clock->valid_state_mask : 0u;
    clock->aggr_state = clock->state | peer->state;
    peer->aggr_state = clock->aggr_state;
    status = rpmh_clock_send_aggregate(clock, index);
    if (status != SM8150_CLOCK_RPMH_OK) {
        clock->state = old_state;
        clock->aggr_state = old_aggr;
        peer->aggr_state = old_peer_aggr;
        return status;
    }
    return SM8150_CLOCK_RPMH_OK;
}

static const struct clock_branch_desc *branch_for(enum sm8150_clock_id id)
{
    if ((unsigned int)id > (unsigned int)SM8150_CLOCK_GCC_CPUSS_RBCPR) {
        return NULL;
    }
    return &branch_descs[id];
}

static const struct clock_rcg_desc *rcg_for_branch(
    const struct clock_branch_desc *branch)
{
    if (branch->rcg == RCG_NONE) {
        return NULL;
    }
    return &rcg_descs[branch->rcg];
}

static const struct clock_rate_entry *find_rate_entry(
    const struct clock_rate_table *table, uint32_t rate_hz)
{
    size_t index;

    for (index = 0u; index < table->count; index++) {
        if (rate_hz <= table->entries[index].freq_hz) {
            return &table->entries[index];
        }
    }
    return &table->entries[table->count - 1u];
}

static enum sm8150_clock_rpmh_status rcg_configure(
    const struct clock_rcg_desc *rcg, const struct clock_rate_entry *entry)
{
    uint32_t hid_mask = ((uint32_t)1u << rcg->hid_width) - 1u;
    uint32_t mask = hid_mask | SM8150_CLOCK_RCG_CFG_SRC_SEL_MASK |
                    SM8150_CLOCK_RCG_CFG_MODE_MASK |
                    SM8150_CLOCK_RCG_CFG_HW_CLK_CTRL_MASK;
    uint32_t value =
        ((uint32_t)entry->pre_div & hid_mask) |
        (((uint32_t)entry->src_cfg << SM8150_CLOCK_RCG_CFG_SRC_SEL_SHIFT) &
         SM8150_CLOCK_RCG_CFG_SRC_SEL_MASK);
    uint32_t old_cfg;
    uint32_t new_cfg;
    enum sm8150_clock_rpmh_status status;
    uint32_t count;

    status = mmio_read(rcg->cmd_rcgr + SM8150_CLOCK_RCG_CFG_REG, &old_cfg);
    if (status != SM8150_CLOCK_RPMH_OK) {
        return status;
    }
    new_cfg = (old_cfg & ~mask) | value;
    status = mmio_write(rcg->cmd_rcgr + SM8150_CLOCK_RCG_CFG_REG, new_cfg);
    if (status != SM8150_CLOCK_RPMH_OK) {
        return status;
    }
    status = mmio_update_bits(rcg->cmd_rcgr + SM8150_CLOCK_RCG_CMD_REG,
                              SM8150_CLOCK_RCG_CMD_UPDATE,
                              SM8150_CLOCK_RCG_CMD_UPDATE);
    if (status != SM8150_CLOCK_RPMH_OK) {
        return status;
    }
    for (count = 0u; count < SM8150_CLOCK_RCG_UPDATE_COUNT; count++) {
        uint32_t cmd_value;

        status = mmio_read(rcg->cmd_rcgr + SM8150_CLOCK_RCG_CMD_REG,
                           &cmd_value);
        if (status != SM8150_CLOCK_RPMH_OK) {
            return status;
        }
        if ((cmd_value & SM8150_CLOCK_RCG_CMD_UPDATE) == 0u) {
            return SM8150_CLOCK_RPMH_OK;
        }
        status = clock_delay(SM8150_CLOCK_DELAY_US);
        if (status != SM8150_CLOCK_RPMH_OK) {
            return status;
        }
    }
    return SM8150_CLOCK_RPMH_ERR_TIMEOUT;
}

enum sm8150_clock_rpmh_status sm8150_clock_enable(enum sm8150_clock_id id)
{
    const struct clock_branch_desc *branch;
    enum sm8150_clock_rpmh_status status;

    if (!clock_state.initialized) {
        return SM8150_CLOCK_RPMH_ERR_NOT_INITIALIZED;
    }
    if ((unsigned int)id >= (unsigned int)SM8150_CLOCK_COUNT) {
        return SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT;
    }
    if (id == SM8150_CLOCK_RPMH_CXO ||
        id == SM8150_CLOCK_RPMH_CXO_A) {
        return rpmh_clock_apply(id == SM8150_CLOCK_RPMH_CXO ? 0u : 1u,
                                true);
    }
    branch = branch_for(id);
    if (branch == NULL) {
        return SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT;
    }
    status = mmio_update_bits(branch->enable_reg, branch->enable_mask,
                              branch->enable_mask);
    if (status != SM8150_CLOCK_RPMH_OK) {
        return status;
    }
    return branch_wait(branch, true);
}

enum sm8150_clock_rpmh_status sm8150_clock_disable(enum sm8150_clock_id id)
{
    const struct clock_branch_desc *branch;
    enum sm8150_clock_rpmh_status status;

    if (!clock_state.initialized) {
        return SM8150_CLOCK_RPMH_ERR_NOT_INITIALIZED;
    }
    if ((unsigned int)id >= (unsigned int)SM8150_CLOCK_COUNT) {
        return SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT;
    }
    if (id == SM8150_CLOCK_RPMH_CXO ||
        id == SM8150_CLOCK_RPMH_CXO_A) {
        return rpmh_clock_apply(id == SM8150_CLOCK_RPMH_CXO ? 0u : 1u,
                                false);
    }
    branch = branch_for(id);
    if (branch == NULL) {
        return SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT;
    }
    if (branch->critical) {
        return SM8150_CLOCK_RPMH_ERR_NOT_ALLOWED;
    }
    status = mmio_update_bits(branch->enable_reg, branch->enable_mask, 0u);
    if (status != SM8150_CLOCK_RPMH_OK) {
        return status;
    }
    return branch_wait(branch, false);
}

enum sm8150_clock_rpmh_status sm8150_clock_set_rate(enum sm8150_clock_id id,
                                                    uint32_t rate_hz)
{
    const struct clock_branch_desc *branch;
    const struct clock_rcg_desc *rcg;

    if (!clock_state.initialized) {
        return SM8150_CLOCK_RPMH_ERR_NOT_INITIALIZED;
    }
    if ((unsigned int)id >= (unsigned int)SM8150_CLOCK_COUNT ||
        rate_hz == 0u) {
        return SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT;
    }
    if (id == SM8150_CLOCK_RPMH_CXO ||
        id == SM8150_CLOCK_RPMH_CXO_A) {
        return SM8150_CLOCK_RPMH_ERR_NOT_ALLOWED;
    }
    branch = branch_for(id);
    if (branch == NULL) {
        return SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT;
    }
    rcg = rcg_for_branch(branch);
    if (rcg == NULL) {
        return SM8150_CLOCK_RPMH_ERR_UNSUPPORTED;
    }
    {
        const struct clock_rate_table *table =
            &rate_tables[rcg->rate_table];
        const struct clock_rate_entry *entry =
            find_rate_entry(table, rate_hz);

        return rcg_configure(rcg, entry);
    }
}

enum sm8150_clock_rpmh_status sm8150_clock_get_rate(enum sm8150_clock_id id,
                                                    uint32_t *rate_hz)
{
    const struct clock_branch_desc *branch;
    const struct clock_rcg_desc *rcg;
    const struct clock_rate_table *table;
    uint32_t cfg;
    uint32_t hid_mask;
    uint8_t src_cfg;
    uint8_t pre_div;
    size_t index;
    enum sm8150_clock_rpmh_status status;

    if (!clock_state.initialized) {
        return SM8150_CLOCK_RPMH_ERR_NOT_INITIALIZED;
    }
    if (rate_hz == NULL ||
        (unsigned int)id >= (unsigned int)SM8150_CLOCK_COUNT) {
        return SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT;
    }
    if (id == SM8150_CLOCK_RPMH_CXO ||
        id == SM8150_CLOCK_RPMH_CXO_A) {
        *rate_hz = SM8150_CLOCK_XO_BOARD_HZ / SM8150_RPMH_CXO_DIV;
        return SM8150_CLOCK_RPMH_OK;
    }
    branch = branch_for(id);
    if (branch == NULL) {
        return SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT;
    }
    rcg = rcg_for_branch(branch);
    if (rcg == NULL) {
        return SM8150_CLOCK_RPMH_ERR_UNSUPPORTED;
    }
    status = mmio_read(rcg->cmd_rcgr + SM8150_CLOCK_RCG_CFG_REG, &cfg);
    if (status != SM8150_CLOCK_RPMH_OK) {
        return status;
    }
    hid_mask = ((uint32_t)1u << rcg->hid_width) - 1u;
    pre_div = (uint8_t)(cfg & hid_mask);
    src_cfg = (uint8_t)((cfg & SM8150_CLOCK_RCG_CFG_SRC_SEL_MASK) >>
                        SM8150_CLOCK_RCG_CFG_SRC_SEL_SHIFT);
    table = &rate_tables[rcg->rate_table];
    for (index = 0u; index < table->count; index++) {
        if (table->entries[index].src_cfg == src_cfg &&
            table->entries[index].pre_div == pre_div) {
            *rate_hz = table->entries[index].freq_hz;
            return SM8150_CLOCK_RPMH_OK;
        }
    }
    return SM8150_CLOCK_RPMH_ERR_NOT_FOUND;
}
