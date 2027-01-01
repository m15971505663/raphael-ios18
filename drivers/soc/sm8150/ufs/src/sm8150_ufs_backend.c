/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * SM8150/raphael UFSHCI + QMP UFS PHY read-only backend (T-M1-25).
 *
 * All hardware offsets/bitfields/sequences/timeouts are cited in
 * include/sm8150_ufs_backend.h and README.md to the pinned mainline Linux
 * commit adc218676eef25575469234709c2d87185ca223a and board.toml [ufs].
 *
 * No libc, allocation, locks, retries or timings beyond the pinned Linux
 * bounds. Direct volatile MMIO to caller-mapped windows; DMA and cache
 * maintenance via the injected hardware hooks.
 */
#include "sm8150_ufs_backend.h"

#if defined(__GNUC__) || defined(__clang__)
#define UFS_COMPILER_BARRIER() __asm__ __volatile__("" ::: "memory")
#else
#define UFS_COMPILER_BARRIER() ((void)0)
#endif

static void ufs_zero_bytes(void *buffer, size_t size)
{
    volatile uint8_t *bytes = (volatile uint8_t *)buffer;
    size_t index;

    for (index = 0u; index < size; index++) {
        bytes[index] = 0u;
    }
}

static void ufs_copy_bytes(void *destination, const void *source, size_t size)
{
    volatile uint8_t *out = (volatile uint8_t *)destination;
    const uint8_t *in = (const uint8_t *)source;
    size_t index;

    for (index = 0u; index < size; index++) {
        out[index] = in[index];
    }
}

static void ufs_put_le16(uint8_t *data, uint16_t value)
{
    data[0] = (uint8_t)(value & 0xffu);
    data[1] = (uint8_t)(value >> 8);
}

static void ufs_put_le32(uint8_t *data, uint32_t value)
{
    data[0] = (uint8_t)(value & 0xffu);
    data[1] = (uint8_t)((value >> 8) & 0xffu);
    data[2] = (uint8_t)((value >> 16) & 0xffu);
    data[3] = (uint8_t)(value >> 24);
}

static void ufs_put_le64(uint8_t *data, uint64_t value)
{
    ufs_put_le32(data, (uint32_t)(value & 0xffffffffu));
    ufs_put_le32(data + 4, (uint32_t)(value >> 32));
}

static void ufs_put_be32(uint8_t *data, uint32_t value)
{
    data[0] = (uint8_t)(value >> 24);
    data[1] = (uint8_t)((value >> 16) & 0xffu);
    data[2] = (uint8_t)((value >> 8) & 0xffu);
    data[3] = (uint8_t)(value & 0xffu);
}

static uint32_t ufs_get_le32(const uint8_t *data)
{
    return (uint32_t)data[0] | ((uint32_t)data[1] << 8) |
           ((uint32_t)data[2] << 16) | ((uint32_t)data[3] << 24);
}

static enum sm8150_ufs_backend_status ufs_ctrl_read(
    const struct sm8150_ufs_backend_state *state, uint32_t offset,
    uint32_t *value)
{
    if (value == NULL || (offset & 3u) != 0u ||
        offset > state->hw.controller_size ||
        state->hw.controller_size - offset < 4u) {
        return SM8150_UFS_BACKEND_ERR_CONTROLLER;
    }
    *value = 0u;
    if (state->hw.ctrl_read(state->hw.ctx, offset, value) != 0) {
        return SM8150_UFS_BACKEND_ERR_CONTROLLER;
    }
    return SM8150_UFS_BACKEND_OK;
}

static enum sm8150_ufs_backend_status ufs_ctrl_write(
    const struct sm8150_ufs_backend_state *state, uint32_t offset,
    uint32_t value)
{
    if ((offset & 3u) != 0u || offset > state->hw.controller_size ||
        state->hw.controller_size - offset < 4u) {
        return SM8150_UFS_BACKEND_ERR_CONTROLLER;
    }
    return state->hw.ctrl_write(state->hw.ctx, offset, value) == 0
               ? SM8150_UFS_BACKEND_OK
               : SM8150_UFS_BACKEND_ERR_CONTROLLER;
}

static enum sm8150_ufs_backend_status ufs_phy_read(
    const struct sm8150_ufs_backend_state *state, uint32_t offset,
    uint32_t *value)
{
    if (value == NULL || (offset & 3u) != 0u ||
        offset > state->hw.phy_size || state->hw.phy_size - offset < 4u) {
        return SM8150_UFS_BACKEND_ERR_PHY;
    }
    *value = 0u;
    if (state->hw.phy_read(state->hw.ctx, offset, value) != 0) {
        return SM8150_UFS_BACKEND_ERR_PHY;
    }
    return SM8150_UFS_BACKEND_OK;
}

static enum sm8150_ufs_backend_status ufs_phy_write(
    const struct sm8150_ufs_backend_state *state, uint32_t offset,
    uint32_t value)
{
    if ((offset & 3u) != 0u || offset > state->hw.phy_size ||
        state->hw.phy_size - offset < 4u) {
        return SM8150_UFS_BACKEND_ERR_PHY;
    }
    return state->hw.phy_write(state->hw.ctx, offset, value) == 0
               ? SM8150_UFS_BACKEND_OK
               : SM8150_UFS_BACKEND_ERR_PHY;
}

static enum sm8150_ufs_backend_status ufs_phy_rmw(
    const struct sm8150_ufs_backend_state *state, uint32_t offset,
    uint32_t clear_mask, uint32_t set_mask)
{
    uint32_t value = 0u;
    enum sm8150_ufs_backend_status status =
        ufs_phy_read(state, offset, &value);

    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }
    value &= ~clear_mask;
    value |= set_mask;
    return ufs_phy_write(state, offset, value);
}

static enum sm8150_ufs_backend_status ufs_ctrl_rmw(
    const struct sm8150_ufs_backend_state *state, uint32_t offset,
    uint32_t clear_mask, uint32_t set_mask)
{
    uint32_t value = 0u;
    enum sm8150_ufs_backend_status status =
        ufs_ctrl_read(state, offset, &value);

    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }
    value &= ~clear_mask;
    value |= set_mask;
    return ufs_ctrl_write(state, offset, value);
}

static enum sm8150_ufs_backend_status ufs_delay(
    const struct sm8150_ufs_backend_state *state, uint32_t microseconds)
{
    if (state->hw.delay_us == NULL) {
        return SM8150_UFS_BACKEND_ERR_DELAY;
    }
    return state->hw.delay_us(state->hw.ctx, microseconds) == 0
               ? SM8150_UFS_BACKEND_OK
               : SM8150_UFS_BACKEND_ERR_DELAY;
}

static enum sm8150_ufs_backend_status ufs_poll_bits(
    const struct sm8150_ufs_backend_state *state, uint32_t reg,
    uint32_t mask, uint32_t expected, uint32_t interval_us,
    uint32_t max_polls)
{
    uint32_t attempt;

    for (attempt = 0u; attempt < max_polls; attempt++) {
        uint32_t value = 0u;
        enum sm8150_ufs_backend_status status =
            ufs_ctrl_read(state, reg, &value);

        if (status != SM8150_UFS_BACKEND_OK) {
            return status;
        }
        if ((value & mask) == (expected & mask)) {
            return SM8150_UFS_BACKEND_OK;
        }
        status = ufs_delay(state, interval_us);
        if (status != SM8150_UFS_BACKEND_OK) {
            return status;
        }
    }
    return SM8150_UFS_BACKEND_ERR_TIMEOUT;
}

static enum sm8150_ufs_backend_status ufs_phy_write_table(
    const struct sm8150_ufs_backend_state *state, uint32_t block_offset,
    const struct sm8150_ufs_qmp_entry *table, size_t count)
{
    size_t index;

    for (index = 0u; index < count; index++) {
        uint32_t offset = block_offset + table[index].offset;
        enum sm8150_ufs_backend_status status =
            ufs_phy_write(state, offset, table[index].value);
        if (status != SM8150_UFS_BACKEND_OK) {
            return status;
        }
    }
    return SM8150_UFS_BACKEND_OK;
}

static enum sm8150_ufs_backend_status ufs_phy_init_sequence(
    struct sm8150_ufs_backend_state *state)
{
    enum sm8150_ufs_backend_status status;
    const uint32_t lanes = SM8150_UFS_LANES_PER_DIRECTION;

    /* qmp_ufs_com_init(): put PCS in power down while programming tables. */
    status = ufs_phy_rmw(state,
                         SM8150_UFS_QMP_PCS_OFFSET +
                             SM8150_UFS_QMP_PCS_POWER_DOWN_CONTROL_OFFSET,
                         0u, SM8150_UFS_QMP_SW_PWRDN_MASK);
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }

    /* qmp_ufs_init_registers(): serdes -> tx/rx lanes -> pcs. */
    status = ufs_phy_write_table(state, SM8150_UFS_QMP_SERDES_OFFSET,
                                 sm8150_ufs_qmp_serdes,
                                 SM8150_UFS_QMP_SERDES_COUNT);
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }
    status = ufs_phy_write_table(state, SM8150_UFS_QMP_TX_OFFSET,
                                 sm8150_ufs_qmp_tx, SM8150_UFS_QMP_TX_COUNT);
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }
    status = ufs_phy_write_table(state, SM8150_UFS_QMP_RX_OFFSET,
                                 sm8150_ufs_qmp_rx, SM8150_UFS_QMP_RX_COUNT);
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }
    if (lanes >= 2u) {
        status = ufs_phy_write_table(state, SM8150_UFS_QMP_TX2_OFFSET,
                                     sm8150_ufs_qmp_tx,
                                     SM8150_UFS_QMP_TX_COUNT);
        if (status != SM8150_UFS_BACKEND_OK) {
            return status;
        }
        status = ufs_phy_write_table(state, SM8150_UFS_QMP_RX2_OFFSET,
                                     sm8150_ufs_qmp_rx,
                                     SM8150_UFS_QMP_RX_COUNT);
        if (status != SM8150_UFS_BACKEND_OK) {
            return status;
        }
    }
    status = ufs_phy_write_table(state, SM8150_UFS_QMP_PCS_OFFSET,
                                 sm8150_ufs_qmp_pcs,
                                 SM8150_UFS_QMP_PCS_COUNT);
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }

    /* HS-G4 overlay for the sm8150 max supported gear (HS-G4). */
    status = ufs_phy_write_table(state, SM8150_UFS_QMP_TX_OFFSET,
                                 sm8150_ufs_qmp_hs_g4_tx,
                                 SM8150_UFS_QMP_HS_G4_TX_COUNT);
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }
    status = ufs_phy_write_table(state, SM8150_UFS_QMP_RX_OFFSET,
                                 sm8150_ufs_qmp_hs_g4_rx,
                                 SM8150_UFS_QMP_HS_G4_RX_COUNT);
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }
    if (lanes >= 2u) {
        status = ufs_phy_write_table(state, SM8150_UFS_QMP_TX2_OFFSET,
                                     sm8150_ufs_qmp_hs_g4_tx,
                                     SM8150_UFS_QMP_HS_G4_TX_COUNT);
        if (status != SM8150_UFS_BACKEND_OK) {
            return status;
        }
        status = ufs_phy_write_table(state, SM8150_UFS_QMP_RX2_OFFSET,
                                     sm8150_ufs_qmp_hs_g4_rx,
                                     SM8150_UFS_QMP_HS_G4_RX_COUNT);
        if (status != SM8150_UFS_BACKEND_OK) {
            return status;
        }
    }
    status = ufs_phy_write_table(state, SM8150_UFS_QMP_PCS_OFFSET,
                                 sm8150_ufs_qmp_hs_g4_pcs,
                                 SM8150_UFS_QMP_HS_G4_PCS_COUNT);
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }

    /* qmp_ufs_power_on(): deassert PHY soft reset (HC CFG1 bit 1). */
    status = ufs_ctrl_rmw(state, SM8150_UFS_REG_VENDOR_CFG1,
                          SM8150_UFS_BIT_UFS_PHY_SOFT_RESET, 0u);
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }
    {
        uint32_t dummy = 0u;
        status = ufs_ctrl_read(state, SM8150_UFS_REG_VENDOR_CFG1, &dummy);
        if (status != SM8150_UFS_BACKEND_OK) {
            return status;
        }
    }
    status = ufs_delay(state, SM8150_UFS_QMP_RESET_DEASSERT_DELAY_US);
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }

    /* Clear PCS SW_RESET, then start SerDes and poll PCS_READY. */
    status = ufs_phy_rmw(state,
                         SM8150_UFS_QMP_PCS_OFFSET +
                             SM8150_UFS_QMP_PCS_SW_RESET_OFFSET,
                         SM8150_UFS_QMP_SW_RESET_MASK, 0u);
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }
    status = ufs_phy_rmw(state,
                         SM8150_UFS_QMP_PCS_OFFSET +
                             SM8150_UFS_QMP_PCS_START_OFFSET,
                         0u, SM8150_UFS_QMP_SERDES_START_MASK);
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }
    {
        uint32_t attempt;
        uint32_t value = 0u;

        for (attempt = 0u;
             attempt < SM8150_UFS_QMP_READY_POLL_COUNT;
             attempt++) {
            status = ufs_phy_read(
                state,
                SM8150_UFS_QMP_PCS_OFFSET +
                    SM8150_UFS_QMP_PCS_READY_STATUS_OFFSET,
                &value);
            if (status != SM8150_UFS_BACKEND_OK) {
                return status;
            }
            if ((value & SM8150_UFS_QMP_PCS_READY_MASK) != 0u) {
                return SM8150_UFS_BACKEND_OK;
            }
            status = ufs_delay(state, SM8150_UFS_QMP_POLL_INTERVAL_US);
            if (status != SM8150_UFS_BACKEND_OK) {
                return status;
            }
        }
        return SM8150_UFS_BACKEND_ERR_TIMEOUT;
    }
}

static enum sm8150_ufs_backend_status ufs_reset_sequence(
    struct sm8150_ufs_backend_state *state)
{
    enum sm8150_ufs_backend_status status;

    if (state->hw.reset_core == NULL) {
        return SM8150_UFS_BACKEND_ERR_RESET;
    }
    if (state->hw.reset_core(state->hw.ctx, true) != 0) {
        return SM8150_UFS_BACKEND_ERR_RESET;
    }
    status = ufs_delay(state, SM8150_UFS_QMP_RESET_ASSERT_DELAY_US);
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }
    if (state->hw.reset_core(state->hw.ctx, false) != 0) {
        return SM8150_UFS_BACKEND_ERR_RESET;
    }
    return ufs_delay(state, SM8150_UFS_QMP_RESET_DEASSERT_DELAY_US);
}

static enum sm8150_ufs_backend_status ufs_select_unipro_mode(
    struct sm8150_ufs_backend_state *state)
{
    uint32_t version = 0u;
    enum sm8150_ufs_backend_status status =
        ufs_ctrl_read(state, SM8150_UFS_REG_VENDOR_HW_VERSION, &version);

    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }
    status = ufs_ctrl_rmw(state, SM8150_UFS_REG_VENDOR_CFG1, 0u,
                          SM8150_UFS_BIT_QUNIPRO_SEL);
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }
    if (((version >> SM8150_UFS_HW_MAJOR_SHIFT) &
         SM8150_UFS_HW_MAJOR_MASK) >= 5u) {
        status = ufs_ctrl_rmw(state, SM8150_UFS_REG_VENDOR_CFG0,
                              SM8150_UFS_BIT_QUNIPRO_G4_SEL, 0u);
    }
    return status;
}

static enum sm8150_ufs_backend_status ufs_hce_enable(
    struct sm8150_ufs_backend_state *state)
{
    uint32_t attempt;
    enum sm8150_ufs_backend_status status;

    for (attempt = 0u; attempt <= SM8150_UFS_HCE_ENABLE_RETRIES; attempt++) {
        uint32_t hce = 0u;
        uint32_t inner;

        status = ufs_ctrl_read(state, SM8150_UFS_REG_HCE, &hce);
        if (status != SM8150_UFS_BACKEND_OK) {
            return status;
        }
        if ((hce & SM8150_UFS_BIT_CONTROLLER_ENABLE) != 0u) {
            /* ufshcd_hba_stop(): disable then wait for HCE == 0. */
            status = ufs_ctrl_write(state, SM8150_UFS_REG_HCE,
                                    SM8150_UFS_BIT_CONTROLLER_DISABLE);
            if (status != SM8150_UFS_BACKEND_OK) {
                return status;
            }
            status = ufs_poll_bits(state, SM8150_UFS_REG_HCE,
                                   SM8150_UFS_BIT_CONTROLLER_ENABLE, 0u,
                                   SM8150_UFS_HCE_DISABLE_POLL_INTERVAL_US,
                                   SM8150_UFS_HCE_DISABLE_POLL_COUNT);
            if (status != SM8150_UFS_BACKEND_OK) {
                return status;
            }
        }
        status = ufs_ctrl_write(state, SM8150_UFS_REG_HCE,
                                SM8150_UFS_BIT_CONTROLLER_ENABLE);
        if (status != SM8150_UFS_BACKEND_OK) {
            return status;
        }
        status = ufs_delay(state, SM8150_UFS_HCE_ENABLE_DELAY_US);
        if (status != SM8150_UFS_BACKEND_OK) {
            return status;
        }
        for (inner = 0u; inner <= SM8150_UFS_HCE_ENABLE_POLL_COUNT;
             inner++) {
            status = ufs_ctrl_read(state, SM8150_UFS_REG_HCE, &hce);
            if (status != SM8150_UFS_BACKEND_OK) {
                return status;
            }
            if ((hce & SM8150_UFS_BIT_CONTROLLER_ENABLE) != 0u) {
                return SM8150_UFS_BACKEND_OK;
            }
            status = ufs_delay(state,
                               SM8150_UFS_HCE_ENABLE_POLL_INTERVAL_US);
            if (status != SM8150_UFS_BACKEND_OK) {
                return status;
            }
        }
    }
    return SM8150_UFS_BACKEND_ERR_CONTROLLER;
}

static enum sm8150_ufs_backend_status ufs_uic_link_startup(
    struct sm8150_ufs_backend_state *state)
{
    enum sm8150_ufs_backend_status status;
    uint32_t value = 0u;
    uint32_t attempt;

    /* ufshcd_ready_for_uic_cmd(): HCS.UIC_COMMAND_READY, 500us x 500ms. */
    status = ufs_poll_bits(state, SM8150_UFS_REG_HCS,
                           SM8150_UFS_BIT_UIC_COMMAND_READY,
                           SM8150_UFS_BIT_UIC_COMMAND_READY,
                           SM8150_UFS_UIC_POLL_INTERVAL_US,
                           SM8150_UFS_UIC_POLL_COUNT);
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }
    status = ufs_ctrl_write(state, SM8150_UFS_REG_UIC_ARG1, 0u);
    if (status == SM8150_UFS_BACKEND_OK) {
        status = ufs_ctrl_write(state, SM8150_UFS_REG_UIC_ARG2, 0u);
    }
    if (status == SM8150_UFS_BACKEND_OK) {
        status = ufs_ctrl_write(state, SM8150_UFS_REG_UIC_ARG3, 0u);
    }
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }
    status = ufs_ctrl_write(state, SM8150_UFS_REG_UIC_COMMAND,
                            SM8150_UFS_UIC_OPCODE_DME_LINK_STARTUP);
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }
    for (attempt = 0u; attempt < SM8150_UFS_UIC_POLL_COUNT; attempt++) {
        status = ufs_ctrl_read(state, SM8150_UFS_REG_IS, &value);
        if (status != SM8150_UFS_BACKEND_OK) {
            return status;
        }
        if ((value & SM8150_UFS_BIT_IS_UIC_COMMAND_COMPL) != 0u) {
            break;
        }
        status = ufs_delay(state, SM8150_UFS_UIC_POLL_INTERVAL_US);
        if (status != SM8150_UFS_BACKEND_OK) {
            return status;
        }
    }
    if (attempt == SM8150_UFS_UIC_POLL_COUNT) {
        return SM8150_UFS_BACKEND_ERR_TIMEOUT;
    }
    /* Acknowledge observed interrupt status bits (write-1-to-clear). */
    status = ufs_ctrl_write(state, SM8150_UFS_REG_IS, value);
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }
    status = ufs_ctrl_read(state, SM8150_UFS_REG_UIC_ARG2, &value);
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }
    if ((value & SM8150_UFS_UIC_RESULT_MASK) != 0u) {
        state->last_response = value & SM8150_UFS_UIC_RESULT_MASK;
        return SM8150_UFS_BACKEND_ERR_UIC;
    }
    status = ufs_ctrl_read(state, SM8150_UFS_REG_HCS, &value);
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }
    if ((value & SM8150_UFS_BIT_DEVICE_PRESENT) == 0u) {
        return SM8150_UFS_BACKEND_ERR_CONTROLLER;
    }
    return SM8150_UFS_BACKEND_OK;
}

static enum sm8150_ufs_backend_status ufs_make_operational(
    struct sm8150_ufs_backend_state *state)
{
    uint32_t value = 0u;
    uint64_t utrl_pa = state->dma_pa + SM8150_UFS_DMA_UTRL_OFFSET;
    uint64_t utmrl_pa = state->dma_pa + SM8150_UFS_DMA_UTMRL_OFFSET;
    enum sm8150_ufs_backend_status status;

    /* Polled operation: disable interrupt enable after clearing status. */
    status = ufs_ctrl_read(state, SM8150_UFS_REG_IS, &value);
    if (status == SM8150_UFS_BACKEND_OK) {
        status = ufs_ctrl_write(state, SM8150_UFS_REG_IS, value);
    }
    if (status == SM8150_UFS_BACKEND_OK) {
        status = ufs_ctrl_write(state, SM8150_UFS_REG_IE, 0u);
    }
    if (status == SM8150_UFS_BACKEND_OK) {
        status = ufs_ctrl_write(state, SM8150_UFS_REG_UTRLBA,
                                (uint32_t)(utrl_pa & 0xffffffffu));
    }
    if (status == SM8150_UFS_BACKEND_OK) {
        status = ufs_ctrl_write(state, SM8150_UFS_REG_UTRLBA_H,
                                (uint32_t)(utrl_pa >> 32));
    }
    if (status == SM8150_UFS_BACKEND_OK) {
        status = ufs_ctrl_write(state, SM8150_UFS_REG_UTMRLBA,
                                (uint32_t)(utmrl_pa & 0xffffffffu));
    }
    if (status == SM8150_UFS_BACKEND_OK) {
        status = ufs_ctrl_write(state, SM8150_UFS_REG_UTMRLBA_H,
                                (uint32_t)(utmrl_pa >> 32));
    }
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }
    status = ufs_ctrl_read(state, SM8150_UFS_REG_HCS, &value);
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }
    if ((value & (SM8150_UFS_BIT_UTRL_READY |
                  SM8150_UFS_BIT_UTMRL_READY |
                  SM8150_UFS_BIT_UIC_COMMAND_READY)) !=
        (SM8150_UFS_BIT_UTRL_READY | SM8150_UFS_BIT_UTMRL_READY |
         SM8150_UFS_BIT_UIC_COMMAND_READY)) {
        return SM8150_UFS_BACKEND_ERR_CONTROLLER;
    }
    status = ufs_ctrl_write(state, SM8150_UFS_REG_UTMRLRSR, 1u);
    if (status == SM8150_UFS_BACKEND_OK) {
        status = ufs_ctrl_write(state, SM8150_UFS_REG_UTRLRSR, 1u);
    }
    if (status == SM8150_UFS_BACKEND_OK) {
        /* Verify the host took our descriptor list base. */
        uint32_t low = 0u;
        uint32_t high = 0u;
        status = ufs_ctrl_read(state, SM8150_UFS_REG_UTRLBA, &low);
        if (status == SM8150_UFS_BACKEND_OK) {
            status = ufs_ctrl_read(state, SM8150_UFS_REG_UTRLBA_H, &high);
        }
        if (status == SM8150_UFS_BACKEND_OK &&
            (low != (uint32_t)(utrl_pa & 0xffffffffu) ||
             high != (uint32_t)(utrl_pa >> 32))) {
            return SM8150_UFS_BACKEND_ERR_CONTROLLER;
        }
    }
    return status;
}

enum sm8150_ufs_backend_status sm8150_ufs_backend_init(
    struct sm8150_ufs_backend_state *state,
    const struct sm8150_ufs_backend_hw *hw)
{
    enum sm8150_ufs_backend_status status;
    uint32_t capabilities = 0u;
    uint32_t version = 0u;
    void *dma_va = NULL;
    uint64_t dma_pa = 0u;

    if (state == NULL) {
        return SM8150_UFS_BACKEND_ERR_INVALID_ARGUMENT;
    }
    ufs_zero_bytes(state, sizeof(*state));
    if (hw == NULL ||
        hw->controller_size < SM8150_UFS_CONTROLLER_SIZE ||
        hw->phy_size < SM8150_UFS_PHY_SIZE || hw->delay_us == NULL ||
        hw->reset_core == NULL || hw->dma_alloc == NULL ||
        hw->dma_free == NULL ||
        hw->dma_flush == NULL || hw->dma_invalidate == NULL ||
        hw->ctrl_read == NULL || hw->ctrl_write == NULL ||
        hw->phy_read == NULL || hw->phy_write == NULL) {
        return SM8150_UFS_BACKEND_ERR_INVALID_ARGUMENT;
    }
    state->hw = *hw;
    state->dma_size = SM8150_UFS_DMA_SIZE;

    if (state->hw.power_on != NULL &&
        state->hw.power_on(state->hw.ctx, true) != 0) {
        return SM8150_UFS_BACKEND_ERR_RESET;
    }
    status = ufs_reset_sequence(state);
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }
    status = ufs_phy_init_sequence(state);
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }
    status = ufs_select_unipro_mode(state);
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }

    status = ufs_ctrl_read(state, SM8150_UFS_REG_CAPABILITIES, &capabilities);
    if (status == SM8150_UFS_BACKEND_OK) {
        status = ufs_ctrl_read(state, SM8150_UFS_REG_VERSION, &version);
    }
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }
    state->capabilities = capabilities;
    state->version = version;
    state->nutrs = (capabilities & SM8150_UFS_MASK_TRANSFER_REQ_SLOTS) + 1u;
    state->nutmrs = ((capabilities >> 16) &
                     SM8150_UFS_MASK_TASK_MGMT_SLOTS) + 1u;
    if (state->nutrs == 0u ||
        state->nutrs > SM8150_UFS_MAX_TRANSFER_REQ_SLOTS ||
        state->nutmrs == 0u ||
        state->nutmrs > SM8150_UFS_MAX_TASK_MGMT_SLOTS) {
        return SM8150_UFS_BACKEND_ERR_CONFIG;
    }

    if (state->hw.dma_alloc(state->hw.ctx, state->dma_size, &dma_va,
                            &dma_pa) != 0 ||
        dma_va == NULL || dma_pa == 0u) {
        return SM8150_UFS_BACKEND_ERR_DMA;
    }
    if (((uintptr_t)dma_va & (SM8150_UFS_UTRL_ALIGN - 1u)) != 0u ||
        (dma_pa & (SM8150_UFS_UTRL_ALIGN - 1u)) != 0u ||
        dma_pa > UINT64_MAX - (uint64_t)state->dma_size) {
        state->hw.dma_free(state->hw.ctx, dma_va, state->dma_size);
        return SM8150_UFS_BACKEND_ERR_DMA;
    }
    /* CAP_64AS=0: entire block must end below 4 GiB; overflow rejected above. */
    if ((state->capabilities & SM8150_UFS_CAP_64_ADDRESSING) == 0u &&
        dma_pa + (uint64_t)state->dma_size - 1u > UINT32_MAX) {
        state->hw.dma_free(state->hw.ctx, dma_va, state->dma_size);
        return SM8150_UFS_BACKEND_ERR_DMA;
    }
    state->dma_va = dma_va;
    state->dma_pa = dma_pa;
    ufs_zero_bytes(state->dma_va, state->dma_size);
    UFS_COMPILER_BARRIER();
    if (state->hw.dma_flush(state->hw.ctx, state->dma_pa,
                            state->dma_size) != 0) {
        state->hw.dma_free(state->hw.ctx, dma_va, state->dma_size);
        state->dma_va = NULL;
        state->dma_pa = 0u;
        return SM8150_UFS_BACKEND_ERR_DMA;
    }

    status = ufs_hce_enable(state);
    if (status != SM8150_UFS_BACKEND_OK) {
        state->hw.dma_free(state->hw.ctx, dma_va, state->dma_size);
        state->dma_va = NULL;
        state->dma_pa = 0u;
        return status;
    }
    status = ufs_uic_link_startup(state);
    if (status != SM8150_UFS_BACKEND_OK) {
        state->hw.dma_free(state->hw.ctx, dma_va, state->dma_size);
        state->dma_va = NULL;
        state->dma_pa = 0u;
        return status;
    }
    status = ufs_make_operational(state);
    if (status != SM8150_UFS_BACKEND_OK) {
        state->hw.dma_free(state->hw.ctx, dma_va, state->dma_size);
        state->dma_va = NULL;
        state->dma_pa = 0u;
        return status;
    }
    state->initialized = 1u;
    return SM8150_UFS_BACKEND_OK;
}

void sm8150_ufs_backend_deinit(struct sm8150_ufs_backend_state *state)
{
    if (state != NULL) {
        ufs_zero_bytes(state, sizeof(*state));
    }
}

static enum sm8150_ufs_backend_status ufs_finish_transfer(
    struct sm8150_ufs_backend_state *state, const uint8_t *utrd,
    const uint8_t *rsp_upiu)
{
    enum sm8150_ufs_backend_status status;
    uint32_t is_value = 0u;
    uint32_t ocs;

    status = ufs_ctrl_read(state, SM8150_UFS_REG_IS, &is_value);
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }
    if (is_value != 0u) {
        status = ufs_ctrl_write(state, SM8150_UFS_REG_IS, is_value);
        if (status != SM8150_UFS_BACKEND_OK) {
            return status;
        }
    }

    ocs = ufs_get_le32(utrd + 8u) & SM8150_UFS_MASK_OCS;
    state->last_ocs = ocs;
    state->last_response = rsp_upiu[6];
    state->last_status = rsp_upiu[7];
    if (ocs != SM8150_UFS_OCS_SUCCESS ||
        rsp_upiu[0] != SM8150_UFS_UPIU_TRANSACTION_RESPONSE ||
        rsp_upiu[6] != 0u || rsp_upiu[7] != 0u) {
        return SM8150_UFS_BACKEND_ERR_TRANSPORT;
    }
    {
        uint32_t residual = ((uint32_t)rsp_upiu[12] << 24) |
                            ((uint32_t)rsp_upiu[13] << 16) |
                            ((uint32_t)rsp_upiu[14] << 8) |
                            (uint32_t)rsp_upiu[15];
        if (residual != 0u) {
            return SM8150_UFS_BACKEND_ERR_TRANSPORT;
        }
    }
    return SM8150_UFS_BACKEND_OK;
}

static enum sm8150_ufs_backend_status ufs_wait_doorbell(
    struct sm8150_ufs_backend_state *state, uint32_t mask)
{
    uint32_t attempt;

    for (attempt = 0u; attempt < SM8150_UFS_CMD_COMPLETE_POLL_COUNT;
         attempt++) {
        uint32_t doorbell = 0u;
        enum sm8150_ufs_backend_status status =
            ufs_ctrl_read(state, SM8150_UFS_REG_DOORBELL, &doorbell);
        if (status != SM8150_UFS_BACKEND_OK) {
            return status;
        }
        if ((doorbell & mask) == 0u) {
            return SM8150_UFS_BACKEND_OK;
        }
        status = ufs_delay(state,
                           SM8150_UFS_CMD_COMPLETE_POLL_INTERVAL_US);
        if (status != SM8150_UFS_BACKEND_OK) {
            return status;
        }
    }
    return SM8150_UFS_BACKEND_ERR_TIMEOUT;
}

static enum sm8150_ufs_backend_status ufs_read_chunk(
    struct sm8150_ufs_backend_state *state, uint64_t lba,
    uint32_t sector_count)
{
    uint8_t *dma = (uint8_t *)state->dma_va;
    uint8_t *utrd = dma + SM8150_UFS_DMA_UTRL_OFFSET;
    uint8_t *ucd = dma + SM8150_UFS_DMA_UCD_OFFSET;
    uint8_t *cmd_upiu = ucd + SM8150_UFS_UCD_CMD_OFFSET;
    uint8_t *rsp_upiu = ucd + SM8150_UFS_UCD_RESPONSE_OFFSET;
    uint8_t *prdt = ucd + SM8150_UFS_UCD_PRDT_OFFSET;
    uint64_t ucd_pa = state->dma_pa + SM8150_UFS_DMA_UCD_OFFSET;
    uint64_t bounce_pa = state->dma_pa + SM8150_UFS_DMA_BOUNCE_OFFSET;
    uint32_t bytes = sector_count * SM8150_UFS_SECTOR_SIZE;
    uint32_t clear_mask = 1u;
    enum sm8150_ufs_backend_status status;

    if (bytes > SM8150_UFS_PRDT_MAX_BYTES) {
        return SM8150_UFS_BACKEND_ERR_INVALID_ARGUMENT;
    }
    ufs_zero_bytes(utrd, 32u);
    ufs_zero_bytes(ucd, SM8150_UFS_UPIU_SIZE + SM8150_UFS_UPIU_SIZE +
                            SM8150_UFS_PRDT_ENTRY_SIZE);

    /* UPIU Command header: transaction/flags/lun/tag/command set. */
    cmd_upiu[0] = SM8150_UFS_UPIU_TRANSACTION_COMMAND;
    cmd_upiu[1] = SM8150_UFS_UPIU_FLAGS_READ;
    cmd_upiu[2] = 0u;
    cmd_upiu[3] = 0u;
    cmd_upiu[4] = 0u;
    cmd_upiu[5] = 0u;
    cmd_upiu[6] = 0u;
    cmd_upiu[7] = 0u;
    cmd_upiu[8] = 0u;
    cmd_upiu[9] = 0u;
    cmd_upiu[10] = 0u;
    cmd_upiu[11] = 0u;
    ufs_put_be32(cmd_upiu + 12, bytes);
    /* SCSI READ(10): opcode 0x28, 32-bit LBA, 16-bit transfer length. */
    cmd_upiu[16] = SM8150_UFS_SCSI_READ_10_OPCODE;
    cmd_upiu[17] = 0u;
    cmd_upiu[18] = (uint8_t)((lba >> 24) & 0xffu);
    cmd_upiu[19] = (uint8_t)((lba >> 16) & 0xffu);
    cmd_upiu[20] = (uint8_t)((lba >> 8) & 0xffu);
    cmd_upiu[21] = (uint8_t)(lba & 0xffu);
    cmd_upiu[22] = 0u;
    cmd_upiu[23] = (uint8_t)((sector_count >> 8) & 0xffu);
    cmd_upiu[24] = (uint8_t)(sector_count & 0xffu);
    cmd_upiu[25] = 0u;

    /* UTRD DW0: command_type=1, data_direction=DEVICE_TO_HOST, interrupt=0. */
    ufs_put_le32(utrd + 0u,
                 (1u << 28) | (SM8150_UFS_UTP_DEVICE_TO_HOST << 25));
    ufs_put_le32(utrd + 4u, 0u);
    ufs_put_le32(utrd + 8u, SM8150_UFS_OCS_INVALID_COMMAND_STATUS);
    ufs_put_le32(utrd + 12u, 0u);
    ufs_put_le64(utrd + 16u, ucd_pa);
    /* response_upiu_length/offset in DWORDS then prd_table length/offset. */
    ufs_put_le16(utrd + 24u, (uint16_t)(SM8150_UFS_UPIU_SIZE / 4u));
    ufs_put_le16(utrd + 26u, (uint16_t)(SM8150_UFS_UPIU_SIZE / 4u));
    ufs_put_le16(utrd + 28u, 1u);
    ufs_put_le16(utrd + 30u,
                 (uint16_t)(SM8150_UFS_UCD_PRDT_OFFSET / 4u));

    /* PRDT entry: 64-bit address, reserved, 0-based byte count. */
    ufs_put_le64(prdt + 0u, bounce_pa);
    ufs_put_le32(prdt + 8u, 0u);
    ufs_put_le32(prdt + 12u, bytes - 1u);

    UFS_COMPILER_BARRIER();
    if (state->hw.dma_flush(state->hw.ctx, state->dma_pa,
                            SM8150_UFS_DMA_UTRL_OFFSET +
                                SM8150_UFS_DMA_UCD_OFFSET + 0x1000u) != 0) {
        return SM8150_UFS_BACKEND_ERR_DMA;
    }
    if (state->hw.dma_flush(state->hw.ctx, bounce_pa, bytes) != 0) {
        return SM8150_UFS_BACKEND_ERR_DMA;
    }
    status = ufs_ctrl_write(state, SM8150_UFS_REG_DOORBELL, 1u);
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }
    status = ufs_wait_doorbell(state, 1u);
    if (status != SM8150_UFS_BACKEND_OK) {
        /* ufshcd_utrl_clear(): write ~mask to clear a timed-out slot. */
        (void)ufs_ctrl_write(state, SM8150_UFS_REG_UTRLCLR,
                             ~(uint32_t)clear_mask);
        (void)ufs_wait_doorbell(state, 1u);
        return status;
    }
    UFS_COMPILER_BARRIER();
    if (state->hw.dma_invalidate(state->hw.ctx, state->dma_pa,
                                 SM8150_UFS_DMA_UTRL_OFFSET +
                                     SM8150_UFS_DMA_UCD_OFFSET + 0x1000u) !=
            0 ||
        state->hw.dma_invalidate(state->hw.ctx, bounce_pa, bytes) != 0) {
        return SM8150_UFS_BACKEND_ERR_DMA;
    }
    return ufs_finish_transfer(state, utrd, rsp_upiu);
}

static enum sm8150_ufs_backend_status ufs_write_chunk(
    struct sm8150_ufs_backend_state *state, uint64_t lba,
    uint32_t sector_count, const void *buffer)
{
    uint8_t *dma = (uint8_t *)state->dma_va;
    uint8_t *utrd = dma + SM8150_UFS_DMA_UTRL_OFFSET;
    uint8_t *ucd = dma + SM8150_UFS_DMA_UCD_OFFSET;
    uint8_t *cmd_upiu = ucd + SM8150_UFS_UCD_CMD_OFFSET;
    uint8_t *rsp_upiu = ucd + SM8150_UFS_UCD_RESPONSE_OFFSET;
    uint8_t *prdt = ucd + SM8150_UFS_UCD_PRDT_OFFSET;
    uint8_t *bounce = dma + SM8150_UFS_DMA_BOUNCE_OFFSET;
    uint64_t ucd_pa = state->dma_pa + SM8150_UFS_DMA_UCD_OFFSET;
    uint64_t bounce_pa = state->dma_pa + SM8150_UFS_DMA_BOUNCE_OFFSET;
    uint32_t bytes = sector_count * SM8150_UFS_SECTOR_SIZE;
    uint32_t clear_mask = 1u;
    enum sm8150_ufs_backend_status status;

    if (bytes > SM8150_UFS_PRDT_MAX_BYTES) {
        return SM8150_UFS_BACKEND_ERR_INVALID_ARGUMENT;
    }
    ufs_zero_bytes(utrd, 32u);
    ufs_zero_bytes(ucd, SM8150_UFS_UPIU_SIZE + SM8150_UFS_UPIU_SIZE +
                            SM8150_UFS_PRDT_ENTRY_SIZE);

    /* UPIU Command header for a host-to-device SCSI WRITE(10). */
    cmd_upiu[0] = SM8150_UFS_UPIU_TRANSACTION_COMMAND;
    cmd_upiu[1] = SM8150_UFS_UPIU_FLAGS_WRITE;
    ufs_put_be32(cmd_upiu + 12, bytes);
    cmd_upiu[16] = SM8150_UFS_SCSI_WRITE_10_OPCODE;
    cmd_upiu[17] = 0u;
    cmd_upiu[18] = (uint8_t)((lba >> 24) & 0xffu);
    cmd_upiu[19] = (uint8_t)((lba >> 16) & 0xffu);
    cmd_upiu[20] = (uint8_t)((lba >> 8) & 0xffu);
    cmd_upiu[21] = (uint8_t)(lba & 0xffu);
    cmd_upiu[22] = 0u;
    cmd_upiu[23] = (uint8_t)((sector_count >> 8) & 0xffu);
    cmd_upiu[24] = (uint8_t)(sector_count & 0xffu);
    cmd_upiu[25] = 0u;

    ufs_copy_bytes(bounce, buffer, bytes);

    /* UTRD DW0: command_type=1, data_direction=HOST_TO_DEVICE, interrupt=0. */
    ufs_put_le32(utrd + 0u,
                 (1u << 28) | (SM8150_UFS_UTP_HOST_TO_DEVICE << 25));
    ufs_put_le32(utrd + 4u, 0u);
    ufs_put_le32(utrd + 8u, SM8150_UFS_OCS_INVALID_COMMAND_STATUS);
    ufs_put_le32(utrd + 12u, 0u);
    ufs_put_le64(utrd + 16u, ucd_pa);
    ufs_put_le16(utrd + 24u, (uint16_t)(SM8150_UFS_UPIU_SIZE / 4u));
    ufs_put_le16(utrd + 26u, (uint16_t)(SM8150_UFS_UPIU_SIZE / 4u));
    ufs_put_le16(utrd + 28u, 1u);
    ufs_put_le16(utrd + 30u,
                 (uint16_t)(SM8150_UFS_UCD_PRDT_OFFSET / 4u));
    ufs_put_le64(prdt + 0u, bounce_pa);
    ufs_put_le32(prdt + 8u, 0u);
    ufs_put_le32(prdt + 12u, bytes - 1u);

    UFS_COMPILER_BARRIER();
    if (state->hw.dma_flush(state->hw.ctx, state->dma_pa,
                            SM8150_UFS_DMA_UTRL_OFFSET +
                                SM8150_UFS_DMA_UCD_OFFSET + 0x1000u) != 0) {
        return SM8150_UFS_BACKEND_ERR_DMA;
    }
    if (state->hw.dma_flush(state->hw.ctx, bounce_pa, bytes) != 0) {
        return SM8150_UFS_BACKEND_ERR_DMA;
    }
    status = ufs_ctrl_write(state, SM8150_UFS_REG_DOORBELL, 1u);
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }
    status = ufs_wait_doorbell(state, 1u);
    if (status != SM8150_UFS_BACKEND_OK) {
        (void)ufs_ctrl_write(state, SM8150_UFS_REG_UTRLCLR,
                             ~(uint32_t)clear_mask);
        (void)ufs_wait_doorbell(state, 1u);
        return status;
    }
    UFS_COMPILER_BARRIER();
    if (state->hw.dma_invalidate(state->hw.ctx, state->dma_pa,
                                 SM8150_UFS_DMA_UTRL_OFFSET +
                                     SM8150_UFS_DMA_UCD_OFFSET + 0x1000u) !=
            0 ||
        state->hw.dma_invalidate(state->hw.ctx, bounce_pa, bytes) != 0) {
        return SM8150_UFS_BACKEND_ERR_DMA;
    }
    return ufs_finish_transfer(state, utrd, rsp_upiu);
}

static enum sm8150_ufs_backend_status ufs_flush_chunk(
    struct sm8150_ufs_backend_state *state)
{
    uint8_t *dma = (uint8_t *)state->dma_va;
    uint8_t *utrd = dma + SM8150_UFS_DMA_UTRL_OFFSET;
    uint8_t *ucd = dma + SM8150_UFS_DMA_UCD_OFFSET;
    uint8_t *cmd_upiu = ucd + SM8150_UFS_UCD_CMD_OFFSET;
    uint8_t *rsp_upiu = ucd + SM8150_UFS_UCD_RESPONSE_OFFSET;
    uint64_t ucd_pa = state->dma_pa + SM8150_UFS_DMA_UCD_OFFSET;
    uint32_t clear_mask = 1u;
    enum sm8150_ufs_backend_status status;

    ufs_zero_bytes(utrd, 32u);
    ufs_zero_bytes(ucd, SM8150_UFS_UPIU_SIZE + SM8150_UFS_UPIU_SIZE +
                            SM8150_UFS_PRDT_ENTRY_SIZE);

    /* SCSI SYNCHRONIZE CACHE(10): opcode 0x35, remaining CDB bytes zero. */
    cmd_upiu[0] = SM8150_UFS_UPIU_TRANSACTION_COMMAND;
    cmd_upiu[1] = SM8150_UFS_UPIU_FLAGS_NONE;
    cmd_upiu[16] = SM8150_UFS_SCSI_SYNCHRONIZE_CACHE_OPCODE;

    /* UTRD DW0: command_type=1, data_direction=NO_DATA_TRANSFER. */
    ufs_put_le32(utrd + 0u,
                 (1u << 28) | (SM8150_UFS_UTP_NO_DATA_TRANSFER << 25));
    ufs_put_le32(utrd + 8u, SM8150_UFS_OCS_INVALID_COMMAND_STATUS);
    ufs_put_le64(utrd + 16u, ucd_pa);
    ufs_put_le16(utrd + 24u, (uint16_t)(SM8150_UFS_UPIU_SIZE / 4u));
    ufs_put_le16(utrd + 26u, (uint16_t)(SM8150_UFS_UPIU_SIZE / 4u));
    ufs_put_le16(utrd + 28u, 0u);
    ufs_put_le16(utrd + 30u, 0u);

    UFS_COMPILER_BARRIER();
    if (state->hw.dma_flush(state->hw.ctx, state->dma_pa,
                            SM8150_UFS_DMA_UTRL_OFFSET +
                                SM8150_UFS_DMA_UCD_OFFSET + 0x1000u) != 0) {
        return SM8150_UFS_BACKEND_ERR_DMA;
    }
    status = ufs_ctrl_write(state, SM8150_UFS_REG_DOORBELL, 1u);
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }
    status = ufs_wait_doorbell(state, 1u);
    if (status != SM8150_UFS_BACKEND_OK) {
        (void)ufs_ctrl_write(state, SM8150_UFS_REG_UTRLCLR,
                             ~(uint32_t)clear_mask);
        (void)ufs_wait_doorbell(state, 1u);
        return status;
    }
    UFS_COMPILER_BARRIER();
    if (state->hw.dma_invalidate(state->hw.ctx, state->dma_pa,
                                 SM8150_UFS_DMA_UTRL_OFFSET +
                                     SM8150_UFS_DMA_UCD_OFFSET + 0x1000u) !=
        0) {
        return SM8150_UFS_BACKEND_ERR_DMA;
    }
    return ufs_finish_transfer(state, utrd, rsp_upiu);
}

enum sm8150_ufs_backend_status sm8150_ufs_backend_read_sectors(
    struct sm8150_ufs_backend_state *state, uint64_t lba,
    uint32_t sector_count, void *buffer, size_t buffer_size)
{
    uint8_t *out = (uint8_t *)buffer;
    uint8_t *bounce;
    uint32_t done = 0u;

    if (state == NULL) {
        return SM8150_UFS_BACKEND_ERR_INVALID_ARGUMENT;
    }
    if (state->initialized == 0u || state->dma_va == NULL) {
        return SM8150_UFS_BACKEND_ERR_NOT_INITIALIZED;
    }
    if (sector_count == 0u || buffer == NULL) {
        return SM8150_UFS_BACKEND_ERR_INVALID_ARGUMENT;
    }
    if (lba > UINT32_MAX ||
        (uint64_t)sector_count - 1u > UINT32_MAX - lba) {
        return SM8150_UFS_BACKEND_ERR_OUT_OF_RANGE;
    }
    if ((uint64_t)sector_count > SIZE_MAX / SM8150_UFS_SECTOR_SIZE ||
        buffer_size < (size_t)sector_count * SM8150_UFS_SECTOR_SIZE) {
        return SM8150_UFS_BACKEND_ERR_BUFFER_TOO_SMALL;
    }
    bounce = (uint8_t *)state->dma_va + SM8150_UFS_DMA_BOUNCE_OFFSET;
    while (done < sector_count) {
        uint32_t chunk = sector_count - done;
        enum sm8150_ufs_backend_status status;
        uint32_t index;

        if (chunk > SM8150_UFS_READ_CHUNK_MAX_SECTORS) {
            chunk = SM8150_UFS_READ_CHUNK_MAX_SECTORS;
        }
        status = ufs_read_chunk(state, lba + done, chunk);
        if (status != SM8150_UFS_BACKEND_OK) {
            return status;
        }
        for (index = 0u; index < chunk * SM8150_UFS_SECTOR_SIZE; index++) {
            out[(done * SM8150_UFS_SECTOR_SIZE) + index] =
                bounce[index];
        }
        done += chunk;
        state->command_count++;
    }
    return SM8150_UFS_BACKEND_OK;
}

enum sm8150_ufs_backend_status sm8150_ufs_backend_set_writable(
    struct sm8150_ufs_backend_state *state, bool writable)
{
    if (state == NULL) {
        return SM8150_UFS_BACKEND_ERR_INVALID_ARGUMENT;
    }
    if (!writable) {
        state->writable = 0u;
        return SM8150_UFS_BACKEND_OK;
    }
    if (state->initialized == 0u || state->dma_va == NULL) {
        return SM8150_UFS_BACKEND_ERR_NOT_INITIALIZED;
    }
    state->writable = 1u;
    return SM8150_UFS_BACKEND_OK;
}

enum sm8150_ufs_backend_status sm8150_ufs_backend_write_sectors(
    struct sm8150_ufs_backend_state *state, uint64_t lba,
    uint32_t sector_count, const void *buffer, size_t buffer_size)
{
    const uint8_t *in = (const uint8_t *)buffer;
    uint32_t done = 0u;

    if (state == NULL) {
        return SM8150_UFS_BACKEND_ERR_INVALID_ARGUMENT;
    }
    if (state->initialized == 0u || state->dma_va == NULL) {
        return SM8150_UFS_BACKEND_ERR_NOT_INITIALIZED;
    }
    if (state->writable == 0u) {
        return SM8150_UFS_BACKEND_ERR_WRITE_PROTECTED;
    }
    if (sector_count == 0u || buffer == NULL) {
        return SM8150_UFS_BACKEND_ERR_INVALID_ARGUMENT;
    }
    if (lba > UINT32_MAX ||
        (uint64_t)sector_count - 1u > UINT32_MAX - lba) {
        return SM8150_UFS_BACKEND_ERR_OUT_OF_RANGE;
    }
    if ((uint64_t)sector_count > SIZE_MAX / SM8150_UFS_SECTOR_SIZE ||
        buffer_size < (size_t)sector_count * SM8150_UFS_SECTOR_SIZE) {
        return SM8150_UFS_BACKEND_ERR_BUFFER_TOO_SMALL;
    }
    while (done < sector_count) {
        uint32_t chunk = sector_count - done;
        enum sm8150_ufs_backend_status status;

        if (chunk > SM8150_UFS_READ_CHUNK_MAX_SECTORS) {
            chunk = SM8150_UFS_READ_CHUNK_MAX_SECTORS;
        }
        status = ufs_write_chunk(state, lba + done, chunk,
                                 in + (size_t)done * SM8150_UFS_SECTOR_SIZE);
        if (status != SM8150_UFS_BACKEND_OK) {
            return status;
        }
        done += chunk;
        state->command_count++;
    }
    return SM8150_UFS_BACKEND_OK;
}

enum sm8150_ufs_backend_status sm8150_ufs_backend_flush(
    struct sm8150_ufs_backend_state *state)
{
    enum sm8150_ufs_backend_status status;

    if (state == NULL) {
        return SM8150_UFS_BACKEND_ERR_INVALID_ARGUMENT;
    }
    if (state->initialized == 0u || state->dma_va == NULL) {
        return SM8150_UFS_BACKEND_ERR_NOT_INITIALIZED;
    }
    if (state->writable == 0u) {
        return SM8150_UFS_BACKEND_ERR_WRITE_PROTECTED;
    }
    status = ufs_flush_chunk(state);
    if (status != SM8150_UFS_BACKEND_OK) {
        return status;
    }
    state->command_count++;
    return SM8150_UFS_BACKEND_OK;
}
