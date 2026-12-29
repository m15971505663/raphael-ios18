/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * SM8150/raphael clock/RPMh concrete backend (T-M1-24): GCC MMIO address
 * translation over mapped GCC registers and RPMh RSC/TCS register transport
 * over the mapped drv-2 window + cmd-db image.
 *
 * All register offsets/bitfields/sequences/timeouts are cited in
 * include/sm8150_clock_rpmh_backend.h to pinned mainline rpmh-rsc.c/rpmh.c/
 * rpmh-internal.h. Direct volatile MMIO only; no libc, allocation or locks.
 */
#include "sm8150_clock_rpmh_backend.h"

static int rsc_read_checked(struct sm8150_clock_rpmh_rsc *rsc,
                            volatile uint32_t *base, uint32_t base_size,
                            uint32_t offset, uint32_t *value)
{
    (void)rsc;
    if (base == NULL || value == NULL || (offset & 3u) != 0u ||
        offset > base_size || base_size - offset < 4u) {
        return SM8150_RPMH_BACKEND_ERR_BOUNDS;
    }
    *value = base[offset / 4u];
    return SM8150_RPMH_BACKEND_OK;
}

static int rsc_write_checked(struct sm8150_clock_rpmh_rsc *rsc,
                             volatile uint32_t *base, uint32_t base_size,
                             uint32_t offset, uint32_t value)
{
    (void)rsc;
    if (base == NULL || (offset & 3u) != 0u || offset > base_size ||
        base_size - offset < 4u) {
        return SM8150_RPMH_BACKEND_ERR_BOUNDS;
    }
    base[offset / 4u] = value;
    return SM8150_RPMH_BACKEND_OK;
}

static uint32_t rsc_tcs_reg_offset(const struct sm8150_clock_rpmh_rsc *rsc,
                                   uint32_t tcs_id, uint32_t reg)
{
    return rsc->tcs_base_offset + SM8150_RPMH_RSC_TCS_STRIDE * tcs_id + reg;
}

static uint32_t rsc_tcs_cmd_offset(const struct sm8150_clock_rpmh_rsc *rsc,
                                   uint32_t tcs_id, uint32_t cmd_id,
                                   uint32_t reg)
{
    return rsc_tcs_reg_offset(rsc, tcs_id, reg) +
           rsc->reg_cmd_stride * cmd_id;
}

static int rsc_delay(struct sm8150_clock_rpmh_rsc *rsc,
                     uint32_t microseconds)
{
    if (rsc->delay_us == NULL) {
        return SM8150_RPMH_BACKEND_ERR_TRANSPORT;
    }
    return rsc->delay_us(rsc->delay_ctx, microseconds) == 0
               ? SM8150_RPMH_BACKEND_OK
               : SM8150_RPMH_BACKEND_ERR_TRANSPORT;
}

static int rsc_write_tcs_reg_sync(struct sm8150_clock_rpmh_rsc *rsc,
                                  uint32_t tcs_id, uint32_t reg,
                                  uint32_t value)
{
    uint32_t offset = rsc_tcs_reg_offset(rsc, tcs_id, reg);
    uint32_t attempt;
    int status;

    status = rsc_write_checked(rsc, rsc->rsc_drv, rsc->rsc_drv_size,
                               offset, value);
    if (status != SM8150_RPMH_BACKEND_OK) {
        return status;
    }
    for (attempt = 0u; attempt < SM8150_RPMH_RSC_SYNC_READBACK_US;
         attempt++) {
        uint32_t readback = 0u;

        status = rsc_read_checked(rsc, rsc->rsc_drv, rsc->rsc_drv_size,
                                  offset, &readback);
        if (status != SM8150_RPMH_BACKEND_OK) {
            return status;
        }
        if (readback == value) {
            return SM8150_RPMH_BACKEND_OK;
        }
        status = rsc_delay(rsc, SM8150_RPMH_RSC_POLL_STEP_US);
        if (status != SM8150_RPMH_BACKEND_OK) {
            return status;
        }
    }
    return SM8150_RPMH_BACKEND_ERR_TIMEOUT;
}

static int rsc_tcs_trigger(struct sm8150_clock_rpmh_rsc *rsc,
                           uint32_t tcs_id, bool trigger)
{
    uint32_t offset = rsc_tcs_reg_offset(rsc, tcs_id, rsc->reg_control);
    uint32_t enable = 0u;
    int status;

    status = rsc_read_checked(rsc, rsc->rsc_drv, rsc->rsc_drv_size,
                              offset, &enable);
    if (status != SM8150_RPMH_BACKEND_OK) {
        return status;
    }
    enable &= ~SM8150_RPMH_RSC_TCS_AMC_TRIGGER;
    status = rsc_write_tcs_reg_sync(rsc, tcs_id, rsc->reg_control, enable);
    if (status != SM8150_RPMH_BACKEND_OK) {
        return status;
    }
    enable &= ~SM8150_RPMH_RSC_TCS_AMC_ENABLE;
    status = rsc_write_tcs_reg_sync(rsc, tcs_id, rsc->reg_control, enable);
    if (status != SM8150_RPMH_BACKEND_OK) {
        return status;
    }
    if (trigger) {
        enable = SM8150_RPMH_RSC_TCS_AMC_ENABLE;
        status = rsc_write_tcs_reg_sync(rsc, tcs_id, rsc->reg_control,
                                        enable);
        if (status != SM8150_RPMH_BACKEND_OK) {
            return status;
        }
        enable |= SM8150_RPMH_RSC_TCS_AMC_TRIGGER;
        status = rsc_write_checked(rsc, rsc->rsc_drv, rsc->rsc_drv_size,
                                   offset, enable);
        if (status != SM8150_RPMH_BACKEND_OK) {
            return status;
        }
    }
    return SM8150_RPMH_BACKEND_OK;
}

static int rsc_buffer_write(struct sm8150_clock_rpmh_rsc *rsc,
                            uint32_t tcs_id, uint32_t cmd_id_start,
                            const struct sm8150_rpmh_cmd *cmds,
                            uint32_t count, bool wait_for_completion)
{
    uint32_t msgid = SM8150_RPMH_RSC_CMD_MSGID_LEN |
                     SM8150_RPMH_RSC_CMD_MSGID_WRITE |
                     (wait_for_completion
                          ? SM8150_RPMH_RSC_CMD_MSGID_RESP_REQ
                          : 0u);
    uint32_t index;
    uint32_t enable_offset;
    uint32_t enable_bits = 0u;
    uint32_t current_enable = 0u;
    int status;

    if (cmd_id_start + count > rsc->ncpt) {
        return SM8150_RPMH_BACKEND_ERR_CONFIG;
    }
    for (index = 0u; index < count; index++) {
        uint32_t cmd_id = cmd_id_start + index;
        uint32_t offset;

        offset = rsc_tcs_cmd_offset(rsc, tcs_id, cmd_id,
                                    rsc->reg_cmd_msgid);
        status = rsc_write_checked(rsc, rsc->rsc_drv, rsc->rsc_drv_size,
                                   offset, msgid);
        if (status != SM8150_RPMH_BACKEND_OK) {
            return status;
        }
        offset = rsc_tcs_cmd_offset(rsc, tcs_id, cmd_id,
                                    rsc->reg_cmd_addr);
        status = rsc_write_checked(rsc, rsc->rsc_drv, rsc->rsc_drv_size,
                                   offset, cmds[index].addr);
        if (status != SM8150_RPMH_BACKEND_OK) {
            return status;
        }
        offset = rsc_tcs_cmd_offset(rsc, tcs_id, cmd_id,
                                    rsc->reg_cmd_data);
        status = rsc_write_checked(rsc, rsc->rsc_drv, rsc->rsc_drv_size,
                                   offset, cmds[index].data);
        if (status != SM8150_RPMH_BACKEND_OK) {
            return status;
        }
        enable_bits |= (uint32_t)1u << cmd_id;
    }
    enable_offset = rsc_tcs_reg_offset(rsc, tcs_id, rsc->reg_cmd_enable);
    status = rsc_read_checked(rsc, rsc->rsc_drv, rsc->rsc_drv_size,
                              enable_offset, &current_enable);
    if (status != SM8150_RPMH_BACKEND_OK) {
        return status;
    }
    return rsc_write_checked(rsc, rsc->rsc_drv, rsc->rsc_drv_size,
                             enable_offset, current_enable | enable_bits);
}

static int rsc_reap_completions(struct sm8150_clock_rpmh_rsc *rsc)
{
    uint32_t irq_status = 0u;
    uint32_t index;
    int status;

    status = rsc_read_checked(
        rsc, rsc->rsc_drv, rsc->rsc_drv_size,
        rsc->tcs_base_offset + SM8150_RPMH_RSC_IRQ_STATUS_OFFSET,
        &irq_status);
    if (status != SM8150_RPMH_BACKEND_OK) {
        return status;
    }
    for (index = 0u; index < rsc->active_count; index++) {
        uint32_t tcs_id = rsc->active_offset + index;
        uint32_t bit = (uint32_t)1u << tcs_id;

        if ((irq_status & bit) == 0u) {
            continue;
        }
        /* tcs_tx_done: clear CMD_ENABLE and ack IRQ_CLEAR bit. */
        status = rsc_write_checked(
            rsc, rsc->rsc_drv, rsc->rsc_drv_size,
            rsc_tcs_reg_offset(rsc, tcs_id, rsc->reg_cmd_enable), 0u);
        if (status != SM8150_RPMH_BACKEND_OK) {
            return status;
        }
        status = rsc_write_checked(
            rsc, rsc->rsc_drv, rsc->rsc_drv_size,
            rsc->tcs_base_offset + SM8150_RPMH_RSC_IRQ_CLEAR_OFFSET, bit);
        if (status != SM8150_RPMH_BACKEND_OK) {
            return status;
        }
    }
    return SM8150_RPMH_BACKEND_OK;
}

static int rsc_active_inflight_conflict(
    struct sm8150_clock_rpmh_rsc *rsc,
    const struct sm8150_rpmh_cmd *cmds, uint32_t count)
{
    uint32_t index;
    uint32_t tcs_index;

    for (tcs_index = 0u; tcs_index < rsc->active_count; tcs_index++) {
        uint32_t tcs_id = rsc->active_offset + tcs_index;
        uint32_t enable_offset =
            rsc_tcs_reg_offset(rsc, tcs_id, rsc->reg_cmd_enable);
        uint32_t enabled = 0u;
        uint32_t cmd_id;
        int status;

        status = rsc_read_checked(rsc, rsc->rsc_drv, rsc->rsc_drv_size,
                                  enable_offset, &enabled);
        if (status != SM8150_RPMH_BACKEND_OK) {
            return status;
        }
        for (cmd_id = 0u; cmd_id < SM8150_RPMH_RSC_MAX_CMDS_PER_TCS;
             cmd_id++) {
            uint32_t inflight_addr = 0u;

            if ((enabled & ((uint32_t)1u << cmd_id)) == 0u) {
                continue;
            }
            status = rsc_read_checked(
                rsc, rsc->rsc_drv, rsc->rsc_drv_size,
                rsc_tcs_cmd_offset(rsc, tcs_id, cmd_id,
                                   rsc->reg_cmd_addr),
                &inflight_addr);
            if (status != SM8150_RPMH_BACKEND_OK) {
                return status;
            }
            for (index = 0u; index < count; index++) {
                if (cmds[index].addr == inflight_addr) {
                    return SM8150_RPMH_BACKEND_ERR_BUSY;
                }
            }
        }
    }
    return SM8150_RPMH_BACKEND_OK;
}

static int rsc_active_send(struct sm8150_clock_rpmh_rsc *rsc,
                           const struct sm8150_rpmh_cmd *cmds, uint32_t count,
                           bool wait_for_completion)
{
    uint32_t tcs_id = 0u;
    uint32_t selected = 0u;
    uint32_t index;
    uint32_t attempt;
    int status;

    status = rsc_reap_completions(rsc);
    if (status != SM8150_RPMH_BACKEND_OK) {
        return status;
    }
    status = rsc_active_inflight_conflict(rsc, cmds, count);
    if (status != SM8150_RPMH_BACKEND_OK) {
        return status;
    }
    for (index = 0u; index < rsc->active_count; index++) {
        uint32_t candidate = rsc->active_offset + index;
        uint32_t enabled = 0u;

        status = rsc_read_checked(
            rsc, rsc->rsc_drv, rsc->rsc_drv_size,
            rsc_tcs_reg_offset(rsc, candidate, rsc->reg_cmd_enable),
            &enabled);
        if (status != SM8150_RPMH_BACKEND_OK) {
            return status;
        }
        if (enabled == 0u) {
            tcs_id = candidate;
            selected = 1u;
            break;
        }
    }
    if (selected == 0u) {
        return SM8150_RPMH_BACKEND_ERR_BUSY;
    }
    status = rsc_buffer_write(rsc, tcs_id, 0u, cmds, count,
                              wait_for_completion);
    if (status != SM8150_RPMH_BACKEND_OK) {
        return status;
    }
    status = rsc_tcs_trigger(rsc, tcs_id, true);
    if (status != SM8150_RPMH_BACKEND_OK) {
        return status;
    }
    if (!wait_for_completion) {
        return SM8150_RPMH_BACKEND_OK;
    }
    for (attempt = 0u; attempt < SM8150_RPMH_RSC_TIMEOUT_US; attempt++) {
        uint32_t irq_status = 0u;
        uint32_t bit = (uint32_t)1u << tcs_id;

        status = rsc_read_checked(
            rsc, rsc->rsc_drv, rsc->rsc_drv_size,
            rsc->tcs_base_offset + SM8150_RPMH_RSC_IRQ_STATUS_OFFSET,
            &irq_status);
        if (status != SM8150_RPMH_BACKEND_OK) {
            return status;
        }
        if ((irq_status & bit) != 0u) {
            status = rsc_write_checked(
                rsc, rsc->rsc_drv, rsc->rsc_drv_size,
                rsc_tcs_reg_offset(rsc, tcs_id, rsc->reg_cmd_enable), 0u);
            if (status != SM8150_RPMH_BACKEND_OK) {
                return status;
            }
            return rsc_write_checked(
                rsc, rsc->rsc_drv, rsc->rsc_drv_size,
                rsc->tcs_base_offset + SM8150_RPMH_RSC_IRQ_CLEAR_OFFSET,
                bit);
        }
        status = rsc_delay(rsc, SM8150_RPMH_RSC_POLL_STEP_US);
        if (status != SM8150_RPMH_BACKEND_OK) {
            return status;
        }
    }
    return SM8150_RPMH_BACKEND_ERR_TIMEOUT;
}

static int rsc_sleep_wake_send(struct sm8150_clock_rpmh_rsc *rsc,
                               bool wake,
                               const struct sm8150_rpmh_cmd *cmds,
                               uint32_t count, bool wait_for_completion)
{
    uint8_t *used = wake ? rsc->wake_used : rsc->sleep_used;
    uint32_t *addr = wake ? rsc->wake_addr : rsc->sleep_addr;
    uint32_t group_offset = wake ? rsc->wake_offset : rsc->sleep_offset;
    uint32_t group_count = wake ? rsc->wake_count : rsc->sleep_count;
    uint32_t total_slots = group_count * rsc->ncpt;
    uint32_t slot = total_slots;
    uint32_t tcs_id;
    uint32_t cmd_id;
    uint32_t index;
    int status;

    if (total_slots > SM8150_RPMH_RSC_MAX_TCS_SLOTS) {
        return SM8150_RPMH_BACKEND_ERR_CONFIG;
    }
    if (count == 1u) {
        for (index = 0u; index < total_slots; index++) {
            if (used[index] != 0u && addr[index] == cmds[0].addr) {
                slot = index;
                break;
            }
        }
    }
    if (slot == total_slots) {
        uint32_t start = 0u;

        do {
            uint32_t candidate = total_slots;
            uint32_t end;

            for (index = start; index + count <= total_slots; index++) {
                uint32_t run;
                bool free_run = true;

                for (run = 0u; run < count; run++) {
                    if (used[index + run] != 0u) {
                        free_run = false;
                        break;
                    }
                }
                if (free_run) {
                    candidate = index;
                    break;
                }
            }
            if (candidate >= total_slots) {
                return SM8150_RPMH_BACKEND_ERR_NO_SPACE;
            }
            start += rsc->ncpt;
            end = candidate + count;
            if (end <= start) {
                slot = candidate;
                break;
            }
        } while (start <= total_slots);
        if (slot >= total_slots) {
            return SM8150_RPMH_BACKEND_ERR_NO_SPACE;
        }
    }
    tcs_id = group_offset + slot / rsc->ncpt;
    cmd_id = slot % rsc->ncpt;
    status = rsc_buffer_write(rsc, tcs_id, cmd_id, cmds, count,
                              wait_for_completion);
    if (status != SM8150_RPMH_BACKEND_OK) {
        return status;
    }
    for (index = 0u; index < count; index++) {
        used[slot + index] = 1u;
        addr[slot + index] = cmds[index].addr;
    }
    return SM8150_RPMH_BACKEND_OK;
}

static int backend_mmio_read32(void *ctx, uint32_t address, uint32_t *value)
{
    struct sm8150_clock_rpmh_rsc *rsc =
        (struct sm8150_clock_rpmh_rsc *)ctx;
    uint32_t offset;

    if (rsc == NULL || rsc->initialized == 0u || value == NULL ||
        rsc->gcc == NULL || address < SM8150_CLOCK_GCC_BASE) {
        return SM8150_RPMH_BACKEND_ERR_INVALID_ARGUMENT;
    }
    offset = address - SM8150_CLOCK_GCC_BASE;
    if ((offset & 3u) != 0u || offset > rsc->gcc_size ||
        rsc->gcc_size - offset < 4u) {
        return SM8150_RPMH_BACKEND_ERR_BOUNDS;
    }
    *value = rsc->gcc[offset / 4u];
    return SM8150_RPMH_BACKEND_OK;
}

static int backend_mmio_write32(void *ctx, uint32_t address, uint32_t value)
{
    struct sm8150_clock_rpmh_rsc *rsc =
        (struct sm8150_clock_rpmh_rsc *)ctx;
    uint32_t offset;

    if (rsc == NULL || rsc->initialized == 0u || rsc->gcc == NULL ||
        address < SM8150_CLOCK_GCC_BASE) {
        return SM8150_RPMH_BACKEND_ERR_INVALID_ARGUMENT;
    }
    offset = address - SM8150_CLOCK_GCC_BASE;
    if ((offset & 3u) != 0u || offset > rsc->gcc_size ||
        rsc->gcc_size - offset < 4u) {
        return SM8150_RPMH_BACKEND_ERR_BOUNDS;
    }
    rsc->gcc[offset / 4u] = value;
    return SM8150_RPMH_BACKEND_OK;
}

static int backend_delay_us(void *ctx, uint32_t microseconds)
{
    struct sm8150_clock_rpmh_rsc *rsc =
        (struct sm8150_clock_rpmh_rsc *)ctx;

    if (rsc == NULL || rsc->initialized == 0u) {
        return SM8150_RPMH_BACKEND_ERR_NOT_INITIALIZED;
    }
    return rsc_delay(rsc, microseconds);
}

static int backend_rpmh_send(void *ctx, enum sm8150_rpmh_state state,
                             const struct sm8150_rpmh_cmd *cmds, size_t count,
                             bool wait_for_completion)
{
    struct sm8150_clock_rpmh_rsc *rsc =
        (struct sm8150_clock_rpmh_rsc *)ctx;
    uint32_t index;

    if (rsc == NULL || rsc->initialized == 0u || cmds == NULL) {
        return SM8150_RPMH_BACKEND_ERR_INVALID_ARGUMENT;
    }
    if (count == 0u || count > SM8150_RPMH_MAX_PAYLOAD ||
        count > rsc->ncpt) {
        return SM8150_RPMH_BACKEND_ERR_INVALID_ARGUMENT;
    }
    for (index = 0u; index < (uint32_t)count; index++) {
        if (cmds[index].addr == 0u) {
            return SM8150_RPMH_BACKEND_ERR_INVALID_ARGUMENT;
        }
    }
    switch (state) {
    case SM8150_RPMH_SLEEP:
        return rsc_sleep_wake_send(rsc, false, cmds, (uint32_t)count,
                                   wait_for_completion);
    case SM8150_RPMH_WAKE:
        return rsc_sleep_wake_send(rsc, true, cmds, (uint32_t)count,
                                   wait_for_completion);
    case SM8150_RPMH_ACTIVE:
        return rsc_active_send(rsc, cmds, (uint32_t)count,
                               wait_for_completion);
    default:
        return SM8150_RPMH_BACKEND_ERR_INVALID_ARGUMENT;
    }
}

int sm8150_clock_rpmh_hw_bind(struct sm8150_clock_rpmh_rsc *rsc,
                              const struct sm8150_clock_rpmh_hw *hw,
                              struct sm8150_clock_rpmh_backend *out)
{
    uint32_t version_raw = 0u;
    uint32_t config = 0u;
    uint32_t max_tcs;
    uint32_t ncpt;
    uint32_t total_tcs;
    uint32_t active_mask;
    uint32_t index;
    int status;

    if (rsc == NULL || out == NULL) {
        return SM8150_RPMH_BACKEND_ERR_INVALID_ARGUMENT;
    }
    rsc->initialized = 0u;
    rsc->version_major = 0u;
    rsc->version_minor = 0u;
    rsc->reserved = 0u;
    rsc->version_raw = 0u;
    rsc->gcc = NULL;
    rsc->rsc_drv = NULL;
    rsc->cmd_db = NULL;
    rsc->delay_us = NULL;
    rsc->delay_ctx = NULL;
    rsc->gcc_size = 0u;
    rsc->rsc_drv_size = 0u;
    rsc->cmd_db_size = 0u;
    for (index = 0u; index < SM8150_RPMH_RSC_MAX_TCS_SLOTS; index++) {
        rsc->sleep_used[index] = 0u;
        rsc->sleep_addr[index] = 0u;
        rsc->wake_used[index] = 0u;
        rsc->wake_addr[index] = 0u;
    }
    if (hw == NULL || out == NULL || hw->gcc == NULL ||
        hw->rsc_drv == NULL || hw->delay_us == NULL || hw->cmd_db == NULL ||
        hw->gcc_size < SM8150_CLOCK_GCC_SIZE ||
        hw->rsc_drv_size < SM8150_RPMH_RSC_DRV_WINDOW_SIZE ||
        hw->cmd_db_size == 0u) {
        return SM8150_RPMH_BACKEND_ERR_INVALID_ARGUMENT;
    }

    rsc->gcc = hw->gcc;
    rsc->gcc_size = hw->gcc_size;
    rsc->rsc_drv = hw->rsc_drv;
    rsc->rsc_drv_size = hw->rsc_drv_size;
    rsc->cmd_db = hw->cmd_db;
    rsc->cmd_db_size = hw->cmd_db_size;
    rsc->delay_us = hw->delay_us;
    rsc->delay_ctx = hw->delay_ctx;
    rsc->tcs_base_offset = SM8150_RPMH_RSC_TCS_OFFSET;

    status = rsc_read_checked(rsc, rsc->rsc_drv, rsc->rsc_drv_size,
                              SM8150_RPMH_RSC_VERSION_OFFSET, &version_raw);
    if (status != SM8150_RPMH_BACKEND_OK) {
        return status;
    }
    rsc->version_raw = version_raw;
    rsc->version_major = (uint8_t)((version_raw >>
                                    SM8150_RPMH_RSC_MAJOR_VER_SHIFT) &
                                   SM8150_RPMH_RSC_MAJOR_VER_MASK);
    rsc->version_minor = (uint8_t)((version_raw >>
                                    SM8150_RPMH_RSC_MINOR_VER_SHIFT) &
                                   SM8150_RPMH_RSC_MINOR_VER_MASK);
    if (rsc->version_major == 3u) {
        rsc->reg_cmd_stride = SM8150_RPMH_RSC_CMD_STRIDE_VER3_0;
        rsc->reg_control = SM8150_RPMH_RSC_CONTROL_VER3_0;
        rsc->reg_cmd_enable = SM8150_RPMH_RSC_CMD_ENABLE_VER3_0;
        rsc->reg_cmd_msgid = SM8150_RPMH_RSC_CMD_MSGID_VER3_0;
        rsc->reg_cmd_addr = SM8150_RPMH_RSC_CMD_ADDR_VER3_0;
        rsc->reg_cmd_data = SM8150_RPMH_RSC_CMD_DATA_VER3_0;
    } else {
        rsc->reg_cmd_stride = SM8150_RPMH_RSC_CMD_STRIDE_VER2_7;
        rsc->reg_control = SM8150_RPMH_RSC_CONTROL_VER2_7;
        rsc->reg_cmd_enable = SM8150_RPMH_RSC_CMD_ENABLE_VER2_7;
        rsc->reg_cmd_msgid = SM8150_RPMH_RSC_CMD_MSGID_VER2_7;
        rsc->reg_cmd_addr = SM8150_RPMH_RSC_CMD_ADDR_VER2_7;
        rsc->reg_cmd_data = SM8150_RPMH_RSC_CMD_DATA_VER2_7;
    }

    status = rsc_read_checked(
        rsc, rsc->rsc_drv, rsc->rsc_drv_size,
        SM8150_RPMH_RSC_PRNT_CHLD_CONFIG_OFFSET, &config);
    if (status != SM8150_RPMH_BACKEND_OK) {
        return status;
    }
    max_tcs = (config >> (SM8150_RPMH_RSC_NUM_TCS_SHIFT *
                          SM8150_RPMH_RSC_DRV_ID)) &
              SM8150_RPMH_RSC_NUM_TCS_MASK;
    ncpt = (config >> SM8150_RPMH_RSC_NCPT_SHIFT) &
           SM8150_RPMH_RSC_NCPT_MASK;
    if (ncpt == 0u || ncpt > SM8150_RPMH_RSC_MAX_CMDS_PER_TCS) {
        return SM8150_RPMH_BACKEND_ERR_CONFIG;
    }
    if (SM8150_RPMH_TCS_ACTIVE == 0u ||
        SM8150_RPMH_TCS_ACTIVE > SM8150_RPMH_RSC_MAX_TCS_PER_TYPE ||
        SM8150_RPMH_TCS_SLEEP == 0u ||
        SM8150_RPMH_TCS_SLEEP > SM8150_RPMH_RSC_MAX_TCS_PER_TYPE ||
        SM8150_RPMH_TCS_WAKE == 0u ||
        SM8150_RPMH_TCS_WAKE > SM8150_RPMH_RSC_MAX_TCS_PER_TYPE) {
        return SM8150_RPMH_BACKEND_ERR_CONFIG;
    }
    rsc->active_count = SM8150_RPMH_TCS_ACTIVE;
    rsc->sleep_count = SM8150_RPMH_TCS_SLEEP;
    rsc->wake_count = SM8150_RPMH_TCS_WAKE;
    rsc->active_offset = 0u;
    rsc->sleep_offset = rsc->active_count;
    rsc->wake_offset = rsc->sleep_offset + rsc->sleep_count;
    rsc->ncpt = ncpt;
    total_tcs = rsc->active_count + rsc->sleep_count + rsc->wake_count;
    if (total_tcs == 0u || total_tcs > max_tcs ||
        total_tcs >= SM8150_RPMH_RSC_MAX_TCS_BITS) {
        return SM8150_RPMH_BACKEND_ERR_CONFIG;
    }
    if (SM8150_RPMH_RSC_TCS_STRIDE * total_tcs >
        rsc->rsc_drv_size - rsc->tcs_base_offset) {
        return SM8150_RPMH_BACKEND_ERR_BOUNDS;
    }

    active_mask = (((uint32_t)1u << rsc->active_count) - 1u)
                  << rsc->active_offset;
    status = rsc_write_checked(
        rsc, rsc->rsc_drv, rsc->rsc_drv_size,
        rsc->tcs_base_offset + SM8150_RPMH_RSC_IRQ_ENABLE_OFFSET,
        active_mask);
    if (status != SM8150_RPMH_BACKEND_OK) {
        return status;
    }

    rsc->initialized = 1u;
    out->ctx = rsc;
    out->mmio_read32 = backend_mmio_read32;
    out->mmio_write32 = backend_mmio_write32;
    out->delay_us = backend_delay_us;
    out->rpmh_send = backend_rpmh_send;
    out->cmd_db = rsc->cmd_db;
    out->cmd_db_size = rsc->cmd_db_size;
    return SM8150_RPMH_BACKEND_OK;
}
