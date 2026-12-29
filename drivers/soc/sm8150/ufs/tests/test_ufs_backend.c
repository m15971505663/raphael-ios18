/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for the T-M1-25 SM8150/raphael UFSHCI + QMP PHY read-only
 * backend.
 *
 * These checks catch:
 *   - board/header table drift (QMP PHY tables, register offsets, timing);
 *   - missing reset/QMP PHY/HCE/UIC/link-startup/make-operational sequencing;
 *   - any write of an out-of-window or misaligned register, wrong UTRD/UCD/
 *     PRDT field, wrong SCSI READ(10) CDB, wrong DMA direction/flush order;
 *   - accepted invalid arguments, misaligned DMA, overflow/out-of-range LBA,
 *     too-small buffer or writes (write path must always be write-protected);
 *   - swallowed reset/DMA/PHY/controller/UIC/transport/timeout errors.
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "sm8150_ufs_backend.h"

static uint32_t mock_controller[SM8150_UFS_CONTROLLER_SIZE / 4u];
static uint32_t mock_phy[SM8150_UFS_PHY_SIZE / 4u];
static uint8_t mock_dma[SM8150_UFS_DMA_SIZE] __attribute__((aligned(4096)));
static const uint64_t mock_dma_pa = 0x10000000ull;

struct mock_state {
    int reset_asserts;
    int reset_deasserts;
    int reset_fail;
    int delay_calls;
    uint64_t delay_total_us;
    int delay_fail_at;
    int power_calls;
    int power_result;
    int dma_alloc_calls;
    int dma_alloc_fail;
    int dma_misalign;
    int dma_flush_calls;
    int dma_invalidate_calls;
    int dma_flush_fail;
    int dma_invalidate_fail;
    int ctrl_read_fail;
    int ctrl_write_fail;
    int phy_read_fail;
    int phy_write_fail;
    int hce_stuck_off;
    int hce_disable_fail;
    int hcs_value;
    int pcs_never_ready;
    int pcs_started;
    int uic_no_complete;
    int uic_result_error;
    int doorbell_hold;
    int inject_ocs;
    int inject_response;
    int inject_status;
    int inject_residual;
    int utrlba_readback_bad;
    uint32_t uic_command_seen;
    uint32_t last_doorbell;
    uint32_t utrlclr_seen;
    uint32_t last_lba;
    uint32_t last_sector_count;
    uint8_t last_cdb[10];
    int transfers;
    int flush_before_doorbell;
};

static struct mock_state mock;
static int failures;

static void check(int condition, const char *defect)
{
    if (!condition) {
        fprintf(stderr, "FAIL: %s\n", defect);
        failures++;
    }
}

static int mock_delay(void *ctx, uint32_t microseconds)
{
    struct mock_state *m = (struct mock_state *)ctx;

    m->delay_calls++;
    m->delay_total_us += microseconds;
    if (m->delay_fail_at > 0 && m->delay_calls >= m->delay_fail_at) {
        return 1;
    }
    return 0;
}

static int mock_reset(void *ctx, bool assert_reset)
{
    struct mock_state *m = (struct mock_state *)ctx;

    if (m->reset_fail) {
        return 1;
    }
    if (assert_reset) {
        m->reset_asserts++;
    } else {
        m->reset_deasserts++;
    }
    return 0;
}

static int mock_power(void *ctx, bool on)
{
    (void)ctx;
    (void)on;
    mock.power_calls++;
    return mock.power_result;
}

static int mock_dma_alloc(void *ctx, size_t size, void **va, uint64_t *pa)
{
    struct mock_state *m = (struct mock_state *)ctx;

    m->dma_alloc_calls++;
    if (m->dma_alloc_fail || size > sizeof(mock_dma)) {
        return 1;
    }
    *va = m->dma_misalign ? (void *)(mock_dma + 1) : (void *)mock_dma;
    *pa = m->dma_misalign ? (mock_dma_pa + 1u) : mock_dma_pa;
    return 0;
}

static int mock_dma_flush(void *ctx, uint64_t pa, size_t size)
{
    struct mock_state *m = (struct mock_state *)ctx;

    m->dma_flush_calls++;
    if (m->dma_flush_fail || pa < mock_dma_pa ||
        pa - mock_dma_pa > sizeof(mock_dma) ||
        size > sizeof(mock_dma) - (size_t)(pa - mock_dma_pa)) {
        return 1;
    }
    return 0;
}

static int mock_dma_invalidate(void *ctx, uint64_t pa, size_t size)
{
    struct mock_state *m = (struct mock_state *)ctx;

    m->dma_invalidate_calls++;
    if (m->dma_invalidate_fail || pa < mock_dma_pa ||
        pa - mock_dma_pa > sizeof(mock_dma) ||
        size > sizeof(mock_dma) - (size_t)(pa - mock_dma_pa)) {
        return 1;
    }
    return 0;
}

static void simulate_transfer(void)
{
    uint8_t *utrd = mock_dma + SM8150_UFS_DMA_UTRL_OFFSET;
    uint8_t *ucd = mock_dma + SM8150_UFS_DMA_UCD_OFFSET;
    uint8_t *cmd = ucd;
    uint8_t *rsp = ucd + SM8150_UFS_UCD_RESPONSE_OFFSET;
    uint8_t *bounce = mock_dma + SM8150_UFS_DMA_BOUNCE_OFFSET;
    uint32_t bytes;
    uint32_t lba;
    uint32_t count;
    uint32_t residual;

    if (mock.doorbell_hold) {
        return;
    }
    mock.transfers++;
    bytes = ((uint32_t)cmd[12] << 24) | ((uint32_t)cmd[13] << 16) |
            ((uint32_t)cmd[14] << 8) | (uint32_t)cmd[15];
    lba = ((uint32_t)cmd[18] << 24) | ((uint32_t)cmd[19] << 16) |
          ((uint32_t)cmd[20] << 8) | (uint32_t)cmd[21];
    count = ((uint32_t)cmd[23] << 8) | (uint32_t)cmd[24];
    mock.last_lba = lba;
    mock.last_sector_count = count;
    memcpy(mock.last_cdb, cmd + 16, sizeof(mock.last_cdb));
    /* init flush + descriptor flush + bounce flush must all precede doorbell. */
    mock.flush_before_doorbell = mock.dma_flush_calls >= 3 ? 1 : 0;
    for (uint32_t sector = 0u; sector < count; sector++) {
        for (uint32_t index = 0u; index < SM8150_UFS_SECTOR_SIZE; index++) {
            bounce[sector * SM8150_UFS_SECTOR_SIZE + index] =
                (uint8_t)((lba + sector) ^ (index & 0xffu));
        }
    }
    memset(rsp, 0, SM8150_UFS_UPIU_SIZE);
    rsp[0] = mock.inject_response
                 ? (uint8_t)mock.inject_response
                 : (uint8_t)SM8150_UFS_UPIU_TRANSACTION_RESPONSE;
    rsp[6] = 0u;
    rsp[7] = (uint8_t)mock.inject_status;
    residual = mock.inject_residual ? bytes : 0u;
    rsp[12] = (uint8_t)(residual >> 24);
    rsp[13] = (uint8_t)((residual >> 16) & 0xffu);
    rsp[14] = (uint8_t)((residual >> 8) & 0xffu);
    rsp[15] = (uint8_t)(residual & 0xffu);
    utrd[8] = (uint8_t)(mock.inject_ocs & SM8150_UFS_MASK_OCS);
    mock_controller[SM8150_UFS_REG_DOORBELL / 4u] = 0u;
}

static int mock_ctrl_read(void *ctx, uint32_t offset, uint32_t *value)
{
    struct mock_state *m = (struct mock_state *)ctx;

    if (m->ctrl_read_fail || (offset & 3u) != 0u ||
        offset + 4u > SM8150_UFS_CONTROLLER_SIZE) {
        return 1;
    }
    if (offset == SM8150_UFS_REG_HCS) {
        *value = (uint32_t)m->hcs_value;
        return 0;
    }
    if (offset == SM8150_UFS_REG_UTRLBA && m->utrlba_readback_bad) {
        *value = mock_controller[offset / 4u] ^ 0x4u;
        return 0;
    }
    *value = mock_controller[offset / 4u];
    return 0;
}

static int mock_ctrl_write(void *ctx, uint32_t offset, uint32_t value)
{
    struct mock_state *m = (struct mock_state *)ctx;

    if (m->ctrl_write_fail || (offset & 3u) != 0u ||
        offset + 4u > SM8150_UFS_CONTROLLER_SIZE) {
        return 1;
    }
    if (offset == SM8150_UFS_REG_HCE) {
        if ((value & SM8150_UFS_BIT_CONTROLLER_ENABLE) != 0u) {
            mock_controller[offset / 4u] = m->hce_stuck_off ? 0u : 1u;
        } else if (!m->hce_disable_fail) {
            mock_controller[offset / 4u] = 0u;
        }
        return 0;
    }
    if (offset == SM8150_UFS_REG_IS) {
        mock_controller[offset / 4u] &= ~value;
        return 0;
    }
    if (offset == SM8150_UFS_REG_UIC_COMMAND) {
        m->uic_command_seen = value;
        if (!m->uic_no_complete) {
            mock_controller[SM8150_UFS_REG_IS / 4u] |=
                SM8150_UFS_BIT_IS_UIC_COMMAND_COMPL;
            mock_controller[SM8150_UFS_REG_UIC_ARG2 / 4u] =
                m->uic_result_error ? 1u : 0u;
        }
        return 0;
    }
    if (offset == SM8150_UFS_REG_DOORBELL) {
        m->last_doorbell = value;
        mock_controller[offset / 4u] = value;
        if (value != 0u) {
            simulate_transfer();
        }
        return 0;
    }
    if (offset == SM8150_UFS_REG_UTRLCLR) {
        m->utrlclr_seen = value;
        return 0;
    }
    mock_controller[offset / 4u] = value;
    return 0;
}

static int mock_phy_read(void *ctx, uint32_t offset, uint32_t *value)
{
    struct mock_state *m = (struct mock_state *)ctx;

    if (m->phy_read_fail || (offset & 3u) != 0u ||
        offset + 4u > SM8150_UFS_PHY_SIZE) {
        return 1;
    }
    if (offset == SM8150_UFS_QMP_PCS_OFFSET +
                      SM8150_UFS_QMP_PCS_READY_STATUS_OFFSET) {
        *value = (!m->pcs_never_ready && m->pcs_started) ? 1u : 0u;
        return 0;
    }
    *value = mock_phy[offset / 4u];
    return 0;
}

static int mock_phy_write(void *ctx, uint32_t offset, uint32_t value)
{
    struct mock_state *m = (struct mock_state *)ctx;

    if (m->phy_write_fail || (offset & 3u) != 0u ||
        offset + 4u > SM8150_UFS_PHY_SIZE) {
        return 1;
    }
    if (offset == SM8150_UFS_QMP_PCS_OFFSET +
                      SM8150_UFS_QMP_PCS_START_OFFSET &&
        (value & SM8150_UFS_QMP_SERDES_START_MASK) != 0u) {
        m->pcs_started = 1;
    }
    mock_phy[offset / 4u] = value;
    return 0;
}

static void setup_mock(void)
{
    memset(&mock, 0, sizeof(mock));
    memset(mock_controller, 0, sizeof(mock_controller));
    memset(mock_phy, 0, sizeof(mock_phy));
    memset(mock_dma, 0, sizeof(mock_dma));
    mock.hcs_value = SM8150_UFS_BIT_DEVICE_PRESENT |
                     SM8150_UFS_BIT_UTRL_READY |
                     SM8150_UFS_BIT_UTMRL_READY |
                     SM8150_UFS_BIT_UIC_COMMAND_READY;
    mock_controller[SM8150_UFS_REG_CAPABILITIES / 4u] =
        (7u << 16) | 0x1fu;
    mock_controller[SM8150_UFS_REG_VERSION / 4u] = 0x00000300u;
    mock_controller[SM8150_UFS_REG_VENDOR_HW_VERSION / 4u] = 0x30000000u;
    mock_controller[SM8150_UFS_REG_VENDOR_CFG1 / 4u] =
        SM8150_UFS_BIT_UFS_PHY_SOFT_RESET;
    mock_phy[(SM8150_UFS_QMP_PCS_OFFSET +
              SM8150_UFS_QMP_PCS_SW_RESET_OFFSET) / 4u] =
        SM8150_UFS_QMP_SW_RESET_MASK;
}

static void setup_hw(struct sm8150_ufs_backend_hw *hw)
{
    memset(hw, 0, sizeof(*hw));
    hw->ctx = &mock;
    hw->controller_size = SM8150_UFS_CONTROLLER_SIZE;
    hw->phy_size = SM8150_UFS_PHY_SIZE;
    hw->delay_us = mock_delay;
    hw->reset_core = mock_reset;
    hw->power_on = NULL;
    hw->dma_alloc = mock_dma_alloc;
    hw->dma_flush = mock_dma_flush;
    hw->dma_invalidate = mock_dma_invalidate;
    hw->ctrl_read = mock_ctrl_read;
    hw->ctrl_write = mock_ctrl_write;
    hw->phy_read = mock_phy_read;
    hw->phy_write = mock_phy_write;
}

static int init_ok(struct sm8150_ufs_backend_state *state)
{
    struct sm8150_ufs_backend_hw hw;

    setup_mock();
    setup_hw(&hw);
    return sm8150_ufs_backend_init(state, &hw) == SM8150_UFS_BACKEND_OK;
}

static uint32_t phy_reg(uint32_t offset)
{
    return mock_phy[offset / 4u];
}

static void test_constants_and_tables(void)
{
    check(SM8150_UFS_REG_CAPABILITIES == 0x00u &&
              SM8150_UFS_REG_HCS == 0x30u &&
              SM8150_UFS_REG_HCE == 0x34u &&
              SM8150_UFS_REG_UTRLBA == 0x50u &&
              SM8150_UFS_REG_DOORBELL == 0x58u &&
              SM8150_UFS_REG_UTRLCLR == 0x5cu &&
              SM8150_UFS_REG_UTMRLBA == 0x70u &&
              SM8150_UFS_REG_UIC_COMMAND == 0x90u &&
              SM8150_UFS_REG_VENDOR_CFG1 == 0xdcu &&
              SM8150_UFS_REG_VENDOR_HW_VERSION == 0xe4u,
          "UFSHCI/vendor register offsets must match pinned ufshci.h/ufs-qcom.h");
    check(SM8150_UFS_RESET_REGISTER == 0x77000u &&
              SM8150_UFS_RESET_MASK == 0x1u,
          "GCC_UFS_PHY_BCR offset/mask must match gcc-sm8150.c/reset.c");
    check(SM8150_UFS_QMP_SERDES_COUNT == 24u &&
              sm8150_ufs_qmp_serdes[0].offset == 0x094u &&
              sm8150_ufs_qmp_serdes[0].value == 0xd9u &&
              sm8150_ufs_qmp_serdes[23].offset == 0x1b8u &&
              sm8150_ufs_qmp_serdes[23].value == 0x23u,
          "sm8150 QMP serdes table must match phy-qcom-qmp-ufs.c");
    check(SM8150_UFS_QMP_TX_COUNT == 6u &&
              sm8150_ufs_qmp_tx[0].offset == 0x0d8u &&
              sm8150_ufs_qmp_tx[0].value == 0x06u &&
              sm8150_ufs_qmp_tx[5].offset == 0x0b8u &&
              sm8150_ufs_qmp_tx[5].value == 0x0cu,
          "sm8150 QMP TX table must match phy-qcom-qmp-ufs.c");
    check(SM8150_UFS_QMP_RX_COUNT == 34u &&
              sm8150_ufs_qmp_rx[0].offset == 0x120u &&
              sm8150_ufs_qmp_rx[0].value == 0x24u &&
              sm8150_ufs_qmp_rx[33].offset == 0x1a8u &&
              sm8150_ufs_qmp_rx[33].value == 0xb1u,
          "sm8150 QMP RX table must match phy-qcom-qmp-ufs.c");
    check(SM8150_UFS_QMP_PCS_COUNT == 7u &&
              sm8150_ufs_qmp_pcs[0].offset == 0x158u &&
              sm8150_ufs_qmp_pcs[0].value == 0x6du &&
              sm8150_ufs_qmp_pcs[6].offset == 0x1e0u &&
              sm8150_ufs_qmp_pcs[6].value == 0x02u,
          "sm8150 QMP PCS table must match phy-qcom-qmp-ufs.c");
    check(SM8150_UFS_QMP_HS_G4_RX_COUNT == 16u &&
              sm8150_ufs_qmp_hs_g4_rx[0].offset == 0x034u &&
              sm8150_ufs_qmp_hs_g4_rx[0].value == 0x5au &&
              sm8150_ufs_qmp_hs_g4_pcs[1].offset == 0x060u &&
              sm8150_ufs_qmp_hs_g4_pcs[1].value == 0x0au,
          "sm8150 HS-G4 overlay tables must match phy-qcom-qmp-ufs.c");
    check(SM8150_UFS_QMP_RESET_ASSERT_DELAY_US == 200u &&
              SM8150_UFS_QMP_RESET_DEASSERT_DELAY_US == 1000u &&
              SM8150_UFS_HCE_ENABLE_DELAY_US == 1000u &&
              SM8150_UFS_UIC_POLL_COUNT == 1000u &&
              SM8150_UFS_QMP_READY_POLL_COUNT == 50u,
          "timing bounds must match board.toml [ufs] and pinned Linux");
}

static void test_init_sequence_and_registers(void)
{
    struct sm8150_ufs_backend_state state;
    struct sm8150_ufs_backend_hw hw;

    setup_mock();
    setup_hw(&hw);
    hw.power_on = mock_power;
    check(sm8150_ufs_backend_init(&state, &hw) == SM8150_UFS_BACKEND_OK,
          "valid backend init must succeed");
    check(state.initialized == 1u && state.nutrs == 32u &&
              state.nutmrs == 8u &&
              state.capabilities == ((7u << 16) | 0x1fu) &&
              state.version == 0x00000300u,
          "init must record capabilities/version/slot counts");
    check(mock.reset_asserts == 1 && mock.reset_deasserts == 1,
          "GCC UFS PHY reset must assert once and deassert once");
    check(mock.power_calls == 1, "optional power_on hook must be called");
    check(mock.delay_total_us >= 200u + 1000u + 1000u + 1000u,
          "reset/PCS/HCE delays must follow pinned Linux bounds");
    check(phy_reg(0x094u) == 0xd9u && phy_reg(0x158u) == 0x11u,
          "QMP serdes base table must be programmed");
    check(phy_reg(0x400u + 0x084u) == 0x75u &&
              phy_reg(0x400u + 0x0d8u) == 0x06u &&
              phy_reg(0x800u + 0x084u) == 0x75u &&
              phy_reg(0x600u + 0x034u) == 0x5au &&
              phy_reg(0xa00u + 0x034u) == 0x5au,
          "QMP TX/RX lane1/lane2 base+HS-G4 tables must be programmed");
    check(phy_reg(0xc00u + 0x030u) == 0x10u &&
              phy_reg(0xc00u + 0x158u) == 0x6du,
          "QMP PCS base+HS-G4 tables must be programmed");
    check((phy_reg(0xc04u) & SM8150_UFS_QMP_SW_PWRDN_MASK) != 0u,
          "QMP PCS POWER_DOWN_CONTROL must set SW_PWRDN during init");
    check((phy_reg(0xc08u) & SM8150_UFS_QMP_SW_RESET_MASK) == 0u,
          "QMP PCS SW_RESET must be cleared before SerDes start");
    check((phy_reg(0xc00u) & SM8150_UFS_QMP_SERDES_START_MASK) != 0u,
          "QMP PCS START_CTRL must set SERDES_START");
    check((mock_controller[SM8150_UFS_REG_VENDOR_CFG1 / 4u] &
           SM8150_UFS_BIT_UFS_PHY_SOFT_RESET) == 0u &&
              (mock_controller[SM8150_UFS_REG_VENDOR_CFG1 / 4u] &
               SM8150_UFS_BIT_QUNIPRO_SEL) != 0u,
          "vendor CFG1 soft reset must clear and QUNIPRO_SEL must set");
    check((mock_controller[SM8150_UFS_REG_HCE / 4u] &
           SM8150_UFS_BIT_CONTROLLER_ENABLE) != 0u,
          "HCE must be enabled");
    check(mock.uic_command_seen == SM8150_UFS_UIC_OPCODE_DME_LINK_STARTUP,
          "UIC command must be DME_LINK_STARTUP (0x16)");
    check(mock_controller[SM8150_UFS_REG_IE / 4u] == 0u,
          "polled path must disable interrupt enable");
    check(mock_controller[SM8150_UFS_REG_UTRLBA / 4u] ==
                  (uint32_t)(mock_dma_pa & 0xffffffffu) &&
              mock_controller[SM8150_UFS_REG_UTRLBA_H / 4u] == 0u &&
              mock_controller[SM8150_UFS_REG_UTMRLBA / 4u] ==
                  (uint32_t)((mock_dma_pa + SM8150_UFS_DMA_UTMRL_OFFSET) &
                             0xffffffffu) &&
              mock_controller[SM8150_UFS_REG_UTMRLRSR / 4u] == 1u &&
              mock_controller[SM8150_UFS_REG_UTRLRSR / 4u] == 1u,
          "UTRL/UTMRL base addresses and run-stop registers must be set");

    /* Major >= 5 clears QUNIPRO_G4_SEL in CFG0. */
    setup_mock();
    setup_hw(&hw);
    mock_controller[SM8150_UFS_REG_VENDOR_HW_VERSION / 4u] = 0x50000000u;
    mock_controller[SM8150_UFS_REG_VENDOR_CFG0 / 4u] =
        SM8150_UFS_BIT_QUNIPRO_G4_SEL;
    check(sm8150_ufs_backend_init(&state, &hw) == SM8150_UFS_BACKEND_OK &&
              (mock_controller[SM8150_UFS_REG_VENDOR_CFG0 / 4u] &
               SM8150_UFS_BIT_QUNIPRO_G4_SEL) == 0u,
          "vendor major >= 5 must clear QUNIPRO_G4_SEL");
    sm8150_ufs_backend_deinit(&state);
    check(state.initialized == 0u,
          "deinit must clear backend state");
}

static void test_init_failures(void)
{
    struct sm8150_ufs_backend_state state;
    struct sm8150_ufs_backend_hw hw;
    struct sm8150_ufs_backend_hw bad;

    setup_mock();
    setup_hw(&hw);
    check(sm8150_ufs_backend_init(NULL, &hw) ==
              SM8150_UFS_BACKEND_ERR_INVALID_ARGUMENT,
          "NULL state must be rejected");
    check(sm8150_ufs_backend_init(&state, NULL) ==
              SM8150_UFS_BACKEND_ERR_INVALID_ARGUMENT,
          "NULL hw must be rejected");
    bad = hw;
    bad.ctrl_read = NULL;
    check(sm8150_ufs_backend_init(&state, &bad) ==
              SM8150_UFS_BACKEND_ERR_INVALID_ARGUMENT,
          "missing ctrl_read must be rejected");
    bad = hw;
    bad.phy_write = NULL;
    check(sm8150_ufs_backend_init(&state, &bad) ==
              SM8150_UFS_BACKEND_ERR_INVALID_ARGUMENT,
          "missing phy_write must be rejected");
    bad = hw;
    bad.dma_alloc = NULL;
    check(sm8150_ufs_backend_init(&state, &bad) ==
              SM8150_UFS_BACKEND_ERR_INVALID_ARGUMENT,
          "missing dma_alloc must be rejected");
    bad = hw;
    bad.controller_size = SM8150_UFS_CONTROLLER_SIZE - 4u;
    check(sm8150_ufs_backend_init(&state, &bad) ==
              SM8150_UFS_BACKEND_ERR_INVALID_ARGUMENT,
          "undersized controller window must be rejected");
    bad = hw;
    bad.phy_size = SM8150_UFS_PHY_SIZE - 4u;
    check(sm8150_ufs_backend_init(&state, &bad) ==
              SM8150_UFS_BACKEND_ERR_INVALID_ARGUMENT,
          "undersized PHY window must be rejected");

    setup_mock();
    mock.reset_fail = 1;
    check(sm8150_ufs_backend_init(&state, &hw) ==
              SM8150_UFS_BACKEND_ERR_RESET && state.initialized == 0u,
          "reset assert failure must propagate as RESET");
    setup_mock();
    mock.delay_fail_at = 1;
    check(sm8150_ufs_backend_init(&state, &hw) ==
              SM8150_UFS_BACKEND_ERR_DELAY && state.initialized == 0u,
          "delay failure must propagate as DELAY");
    setup_mock();
    mock.dma_alloc_fail = 1;
    check(sm8150_ufs_backend_init(&state, &hw) ==
              SM8150_UFS_BACKEND_ERR_DMA && state.initialized == 0u,
          "DMA allocation failure must propagate as DMA");
    setup_mock();
    mock.dma_misalign = 1;
    check(sm8150_ufs_backend_init(&state, &hw) ==
              SM8150_UFS_BACKEND_ERR_DMA && state.initialized == 0u,
          "misaligned DMA allocation must be rejected");
    setup_mock();
    mock.phy_write_fail = 1;
    check(sm8150_ufs_backend_init(&state, &hw) ==
              SM8150_UFS_BACKEND_ERR_PHY && state.initialized == 0u,
          "PHY MMIO error must propagate as PHY");
    setup_mock();
    mock.phy_read_fail = 1;
    check(sm8150_ufs_backend_init(&state, &hw) ==
              SM8150_UFS_BACKEND_ERR_PHY && state.initialized == 0u,
          "PHY read error must propagate as PHY");
    setup_mock();
    mock.pcs_never_ready = 1;
    check(sm8150_ufs_backend_init(&state, &hw) ==
              SM8150_UFS_BACKEND_ERR_TIMEOUT && state.initialized == 0u,
          "PCS_READY timeout must propagate as TIMEOUT");
    setup_mock();
    mock.hce_disable_fail = 1;
    mock_controller[SM8150_UFS_REG_HCE / 4u] = 1u;
    check(sm8150_ufs_backend_init(&state, &hw) ==
              SM8150_UFS_BACKEND_ERR_TIMEOUT && state.initialized == 0u,
          "HCE disable timeout must propagate");
    setup_mock();
    mock.hce_stuck_off = 1;
    check(sm8150_ufs_backend_init(&state, &hw) ==
              SM8150_UFS_BACKEND_ERR_CONTROLLER && state.initialized == 0u,
          "HCE enable timeout must propagate");
    setup_mock();
    mock.uic_no_complete = 1;
    check(sm8150_ufs_backend_init(&state, &hw) ==
              SM8150_UFS_BACKEND_ERR_TIMEOUT && state.initialized == 0u,
          "UIC completion timeout must propagate");
    setup_mock();
    mock.uic_result_error = 1;
    check(sm8150_ufs_backend_init(&state, &hw) ==
              SM8150_UFS_BACKEND_ERR_UIC && state.initialized == 0u,
          "UIC command error result must propagate");
    setup_mock();
    mock.hcs_value &= ~SM8150_UFS_BIT_UIC_COMMAND_READY;
    check(sm8150_ufs_backend_init(&state, &hw) ==
              SM8150_UFS_BACKEND_ERR_TIMEOUT && state.initialized == 0u,
          "missing HCS.UIC_COMMAND_READY must timeout");
    setup_mock();
    mock.hcs_value = SM8150_UFS_BIT_UTRL_READY |
                     SM8150_UFS_BIT_UTMRL_READY |
                     SM8150_UFS_BIT_UIC_COMMAND_READY;
    check(sm8150_ufs_backend_init(&state, &hw) ==
              SM8150_UFS_BACKEND_ERR_CONTROLLER && state.initialized == 0u,
          "missing DEVICE_PRESENT after link startup must fail");
    setup_mock();
    mock.hcs_value = SM8150_UFS_BIT_DEVICE_PRESENT |
                     SM8150_UFS_BIT_UTMRL_READY |
                     SM8150_UFS_BIT_UIC_COMMAND_READY;
    check(sm8150_ufs_backend_init(&state, &hw) ==
              SM8150_UFS_BACKEND_ERR_CONTROLLER && state.initialized == 0u,
          "missing UTRL ready list status must fail");
    setup_mock();
    mock.utrlba_readback_bad = 1;
    check(sm8150_ufs_backend_init(&state, &hw) ==
              SM8150_UFS_BACKEND_ERR_CONTROLLER && state.initialized == 0u,
          "UTRL base readback mismatch must fail");
    setup_mock();
    mock.ctrl_write_fail = 1;
    check(sm8150_ufs_backend_init(&state, &hw) ==
              SM8150_UFS_BACKEND_ERR_CONTROLLER && state.initialized == 0u,
          "controller write error must propagate");
    setup_mock();
    setup_hw(&hw);
    hw.power_on = mock_power;
    mock.power_result = 1;
    check(sm8150_ufs_backend_init(&state, &hw) ==
              SM8150_UFS_BACKEND_ERR_RESET && state.initialized == 0u,
          "power_on failure must propagate as RESET");
}

static void test_reads_and_write_lock(void)
{
    struct sm8150_ufs_backend_state state;
    uint8_t sector[SM8150_UFS_SECTOR_SIZE];
    uint8_t two[SM8150_UFS_SECTOR_SIZE * 2u];
    uint8_t small[16];
    uint8_t *large;

    check(init_ok(&state), "backend init for read test must succeed");
    memset(sector, 0, sizeof(sector));
    check(sm8150_ufs_backend_read_sectors(&state, 0x1234u, 1u, sector,
                                          sizeof(sector)) ==
              SM8150_UFS_BACKEND_OK,
          "single-sector read must succeed");
    for (uint32_t i = 0u; i < SM8150_UFS_SECTOR_SIZE; i++) {
        if (sector[i] != (uint8_t)((0x1234u ^ (i & 0xffu)) & 0xffu)) {
            check(0, "single-sector bounce data must be copied");
            break;
        }
    }
    check(mock.last_lba == 0x1234u && mock.last_sector_count == 1u &&
              mock.last_cdb[0] == 0x28u &&
              mock.last_doorbell == 1u,
          "READ(10) CDB and doorbell slot must match");
    check(mock.flush_before_doorbell == 1 &&
              mock.dma_invalidate_calls >= 2,
          "DMA descriptors/bounce must be flushed before doorbell and invalidated after");

    memset(two, 0, sizeof(two));
    check(sm8150_ufs_backend_read_sectors(&state, 0x2000u, 2u, two,
                                          sizeof(two)) ==
              SM8150_UFS_BACKEND_OK,
          "two-sector read must succeed");
    check(mock.last_sector_count == 2u &&
              two[SM8150_UFS_SECTOR_SIZE] ==
                  (uint8_t)((0x2001u ^ 0u) & 0xffu),
          "multi-sector CDB count and second sector data must match");

    large = (uint8_t *)malloc(65u * SM8150_UFS_SECTOR_SIZE);
    check(large != NULL, "large read buffer allocation must succeed");
    if (large != NULL) {
        mock.transfers = 0;
        check(sm8150_ufs_backend_read_sectors(&state, 0x100u, 65u, large,
                                              65u * SM8150_UFS_SECTOR_SIZE) ==
                  SM8150_UFS_BACKEND_OK &&
                  mock.transfers == 2 &&
                  mock.last_lba == 0x140u &&
                  mock.last_sector_count == 1u,
              "reads over 64 sectors must split into 256 KiB commands");
        free(large);
    }

    memset(sector, 0, sizeof(sector));
    check(sm8150_ufs_backend_read_sectors(&state, UINT32_MAX, 1u, sector,
                                          sizeof(sector)) ==
              SM8150_UFS_BACKEND_OK,
          "LBA UINT32_MAX with one sector must be accepted");
    check(sm8150_ufs_backend_read_sectors(&state, UINT32_MAX, 2u, two,
                                          sizeof(two)) ==
              SM8150_UFS_BACKEND_ERR_OUT_OF_RANGE,
          "32-bit LBA overflow must be rejected");
    check(sm8150_ufs_backend_read_sectors(&state, 0x100000000ull, 1u,
                                          sector, sizeof(sector)) ==
              SM8150_UFS_BACKEND_ERR_OUT_OF_RANGE,
          "LBA above 32-bit READ(10) range must be rejected");
    check(sm8150_ufs_backend_read_sectors(&state, 0u, 0u, sector,
                                          sizeof(sector)) ==
              SM8150_UFS_BACKEND_ERR_INVALID_ARGUMENT,
          "zero sector count must be rejected");
    check(sm8150_ufs_backend_read_sectors(&state, 0u, 1u, NULL,
                                          sizeof(sector)) ==
              SM8150_UFS_BACKEND_ERR_INVALID_ARGUMENT,
          "NULL read buffer must be rejected");
    check(sm8150_ufs_backend_read_sectors(&state, 0u, 1u, small,
                                          sizeof(small)) ==
              SM8150_UFS_BACKEND_ERR_BUFFER_TOO_SMALL,
          "too-small read buffer must be rejected");
    check(sm8150_ufs_backend_read_sectors(NULL, 0u, 1u, sector,
                                          sizeof(sector)) ==
              SM8150_UFS_BACKEND_ERR_INVALID_ARGUMENT,
          "NULL backend state must be rejected");

    {
        uint32_t doorbell = mock_controller[SM8150_UFS_REG_DOORBELL / 4u];
        uint32_t transfers = (uint32_t)mock.transfers;
        check(sm8150_ufs_backend_write_sectors(&state, 0u, 1u, sector,
                                               sizeof(sector)) ==
                  SM8150_UFS_BACKEND_ERR_WRITE_PROTECTED,
              "write path must always return WRITE_PROTECTED");
        check(mock_controller[SM8150_UFS_REG_DOORBELL / 4u] == doorbell &&
                  (uint32_t)mock.transfers == transfers,
              "rejected write must never touch the controller");
    }

    sm8150_ufs_backend_deinit(&state);
    check(sm8150_ufs_backend_read_sectors(&state, 0u, 1u, sector,
                                          sizeof(sector)) ==
              SM8150_UFS_BACKEND_ERR_NOT_INITIALIZED,
          "read after deinit must fail as NOT_INITIALIZED");
}

static void test_read_error_paths(void)
{
    struct sm8150_ufs_backend_state state;
    uint8_t sector[SM8150_UFS_SECTOR_SIZE];

    check(init_ok(&state), "backend init for error tests must succeed");
    mock.inject_ocs = 5;
    check(sm8150_ufs_backend_read_sectors(&state, 1u, 1u, sector,
                                          sizeof(sector)) ==
              SM8150_UFS_BACKEND_ERR_TRANSPORT,
          "non-zero OCS must propagate as TRANSPORT");
    setup_mock();
    check(init_ok(&state), "re-init for response error must succeed");
    mock.inject_response = 0x3f;
    check(sm8150_ufs_backend_read_sectors(&state, 1u, 1u, sector,
                                          sizeof(sector)) ==
              SM8150_UFS_BACKEND_ERR_TRANSPORT,
          "non-RESPONSE UPIU must propagate as TRANSPORT");
    setup_mock();
    check(init_ok(&state), "re-init for status error must succeed");
    mock.inject_status = 2;
    check(sm8150_ufs_backend_read_sectors(&state, 1u, 1u, sector,
                                          sizeof(sector)) ==
              SM8150_UFS_BACKEND_ERR_TRANSPORT,
          "non-GOOD SCSI status must propagate as TRANSPORT");
    setup_mock();
    check(init_ok(&state), "re-init for residual error must succeed");
    mock.inject_residual = 1;
    check(sm8150_ufs_backend_read_sectors(&state, 1u, 1u, sector,
                                          sizeof(sector)) ==
              SM8150_UFS_BACKEND_ERR_TRANSPORT,
          "non-zero residual transfer count must propagate as TRANSPORT");
    setup_mock();
    check(init_ok(&state), "re-init for timeout test must succeed");
    mock.doorbell_hold = 1;
    check(sm8150_ufs_backend_read_sectors(&state, 1u, 1u, sector,
                                          sizeof(sector)) ==
              SM8150_UFS_BACKEND_ERR_TIMEOUT,
          "doorbell timeout must propagate as TIMEOUT");
    check(mock.utrlclr_seen == ~(uint32_t)1u,
          "timed-out transfer must clear slot 0 via UTRLCLR ~1");
    setup_mock();
    check(init_ok(&state), "re-init for flush error must succeed");
    mock.dma_flush_fail = 1;
    check(sm8150_ufs_backend_read_sectors(&state, 1u, 1u, sector,
                                          sizeof(sector)) ==
              SM8150_UFS_BACKEND_ERR_DMA,
          "DMA flush failure must propagate as DMA");
    setup_mock();
    check(init_ok(&state), "re-init for invalidate error must succeed");
    mock.dma_invalidate_fail = 1;
    check(sm8150_ufs_backend_read_sectors(&state, 1u, 1u, sector,
                                          sizeof(sector)) ==
              SM8150_UFS_BACKEND_ERR_DMA,
          "DMA invalidate failure must propagate as DMA");
    setup_mock();
    check(init_ok(&state), "re-init for ctrl write error must succeed");
    mock.ctrl_write_fail = 1;
    check(sm8150_ufs_backend_read_sectors(&state, 1u, 1u, sector,
                                          sizeof(sector)) ==
              SM8150_UFS_BACKEND_ERR_CONTROLLER,
          "doorbell MMIO error must propagate as CONTROLLER");
    sm8150_ufs_backend_deinit(&state);
}

int main(void)
{
    test_constants_and_tables();
    test_init_sequence_and_registers();
    test_init_failures();
    test_reads_and_write_lock();
    test_read_error_paths();

    if (failures != 0) {
        fprintf(stderr, "%d check(s) failed\n", failures);
        return 1;
    }
    printf("sm8150_ufs_backend_host: all checks passed\n");
    return 0;
}
