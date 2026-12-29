/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * SM8150/raphael SPMI PMIC arbiter transport backend (T-M1-24).
 * All register offsets, bitfields, command fields, APID mapping rules and
 * polling bounds are cited in include/sm8150_platform_backend.h to the
 * pinned mainline drivers/spmi/spmi-pmic-arb.c (v5/v7 generations).
 *
 * Direct volatile MMIO to caller-mapped windows; no libc, allocation, locks
 * or retries beyond the pinned 1000 x 1 us status poll.
 */
#include "sm8150_platform_backend.h"

static enum sm8150_spmi_arb_status spmi_read_checked(
    struct sm8150_spmi_arb_state *state, volatile uint32_t *base,
    uint32_t base_size, uint32_t offset, uint32_t *value)
{
    (void)state;
    if (base == NULL || value == NULL || (offset & 3u) != 0u ||
        offset > base_size || base_size - offset < 4u) {
        return SM8150_SPMI_ARB_ERR_BOUNDS;
    }
    *value = base[offset / 4u];
    return SM8150_SPMI_ARB_OK;
}

static enum sm8150_spmi_arb_status spmi_write_checked(
    struct sm8150_spmi_arb_state *state, volatile uint32_t *base,
    uint32_t base_size, uint32_t offset, uint32_t value)
{
    (void)state;
    if (base == NULL || (offset & 3u) != 0u || offset > base_size ||
        base_size - offset < 4u) {
        return SM8150_SPMI_ARB_ERR_BOUNDS;
    }
    base[offset / 4u] = value;
    return SM8150_SPMI_ARB_OK;
}

enum sm8150_spmi_arb_status sm8150_spmi_arb_init(
    struct sm8150_spmi_arb_state *state, const struct sm8150_spmi_arb_hw *hw)
{
    enum sm8150_spmi_arb_status status;
    uint32_t version = 0u;
    uint32_t features = 0u;
    uint32_t apid_count;
    uint32_t max_periphs;

    if (state == NULL) {
        return SM8150_SPMI_ARB_ERR_INVALID_ARGUMENT;
    }
    state->initialized = 0u;
    state->reserved[0] = 0u;
    state->reserved[1] = 0u;
    state->reserved[2] = 0u;
    state->ee = 0u;
    state->version = 0u;
    state->apid_count = 0u;
    state->core_size = 0u;
    state->chnls_size = 0u;
    state->obsrvr_size = 0u;
    state->cnfg_size = 0u;
    state->core = NULL;
    state->chnls = NULL;
    state->obsrvr = NULL;
    state->cnfg = NULL;
    state->delay_us = NULL;
    state->delay_ctx = NULL;

    if (hw == NULL || hw->core == NULL || hw->chnls == NULL ||
        hw->obsrvr == NULL || hw->cnfg == NULL ||
        hw->delay_us == NULL ||
        hw->core_size < SM8150_SPMI_ARB_CORE_SIZE ||
        hw->chnls_size < SM8150_SPMI_ARB_CHNLS_SIZE ||
        hw->obsrvr_size < SM8150_SPMI_ARB_OBSRVR_SIZE ||
        hw->cnfg_size < SM8150_SPMI_ARB_CNFG_SIZE ||
        hw->ee > SM8150_SPMI_ARB_MAX_EE) {
        return SM8150_SPMI_ARB_ERR_INVALID_ARGUMENT;
    }

    state->core = hw->core;
    state->chnls = hw->chnls;
    state->obsrvr = hw->obsrvr;
    state->cnfg = hw->cnfg;
    state->core_size = hw->core_size;
    state->chnls_size = hw->chnls_size;
    state->obsrvr_size = hw->obsrvr_size;
    state->cnfg_size = hw->cnfg_size;
    state->ee = hw->ee;
    state->delay_us = hw->delay_us;
    state->delay_ctx = hw->delay_ctx;

    status = spmi_read_checked(state, state->core, state->core_size,
                               SM8150_SPMI_ARB_VERSION_OFFSET, &version);
    if (status != SM8150_SPMI_ARB_OK) {
        return status;
    }
    state->version = version;
    if (version >= SM8150_SPMI_ARB_VERSION_V5_MIN &&
        version < SM8150_SPMI_ARB_VERSION_V7_MIN) {
        max_periphs = SM8150_SPMI_ARB_MAX_PERIPHS;
    } else {
        /* v1-v3 and v7 (APID map 0x2000+ does not fit the 0x1100 core window). */
        return SM8150_SPMI_ARB_ERR_UNSUPPORTED;
    }

    status = spmi_read_checked(state, state->core, state->core_size,
                               SM8150_SPMI_ARB_FEATURES_OFFSET, &features);
    if (status != SM8150_SPMI_ARB_OK) {
        return status;
    }
    apid_count = features & SM8150_SPMI_ARB_FEATURES_PERIPH_MASK;
    if (apid_count == 0u || apid_count > max_periphs) {
        return SM8150_SPMI_ARB_ERR_CONFIG;
    }
    state->apid_count = apid_count;
    state->initialized = 1u;
    return SM8150_SPMI_ARB_OK;
}

/*
 * Resolve (sid, register address) to an APID and channel window offset.
 * Mirrors pmic_arb_read_apid_map_v5() selection: scan APIDs ascending and
 * select the last mapping owned by our EE if any, otherwise the first mapping
 * for the PPID; writes also require the selected APID owner to be our EE.
 */
static enum sm8150_spmi_arb_status spmi_arb_translate(
    struct sm8150_spmi_arb_state *state, uint8_t sid, uint16_t addr,
    bool write, uint32_t *offset_out)
{
    uint32_t ppid;
    uint32_t apid;
    bool found = false;
    bool chosen_owner_ours = false;
    uint32_t chosen_apid = 0u;
    uint32_t offset;
    const uint32_t map_base = SM8150_SPMI_ARB_V5_APID_MAP_OFFSET;
    const uint32_t owner_base = SM8150_SPMI_ARB_V5_APID_OWNER_OFFSET;

    if (state == NULL || offset_out == NULL) {
        return SM8150_SPMI_ARB_ERR_INVALID_ARGUMENT;
    }
    if (state->initialized == 0u || state->core == NULL ||
        state->delay_us == NULL) {
        return SM8150_SPMI_ARB_ERR_NOT_INITIALIZED;
    }
    if (sid > 0x0fu) {
        return SM8150_SPMI_ARB_ERR_INVALID_ARGUMENT;
    }
    ppid = ((uint32_t)sid << 8) | ((uint32_t)addr >> 8);
    if (ppid > SM8150_SPMI_ARB_PPID_MASK) {
        return SM8150_SPMI_ARB_ERR_INVALID_ARGUMENT;
    }

    for (apid = 0u; apid < state->apid_count; apid++) {
        uint32_t map_offset = map_base + 4u * apid;
        uint32_t owner_offset = owner_base + 4u * apid;
        uint32_t map_value = 0u;
        uint32_t owner_value = 0u;
        uint32_t map_ppid;
        uint32_t owner;
        enum sm8150_spmi_arb_status status;

        if (map_offset > state->core_size ||
            state->core_size - map_offset < 4u) {
            break;
        }
        if (owner_offset > state->cnfg_size ||
            state->cnfg_size - owner_offset < 4u) {
            return SM8150_SPMI_ARB_ERR_BOUNDS;
        }
        status = spmi_read_checked(state, state->core, state->core_size,
                                   map_offset, &map_value);
        if (status != SM8150_SPMI_ARB_OK) {
            return status;
        }
        if (map_value == 0u) {
            continue;
        }
        map_ppid = (map_value >> 8) & SM8150_SPMI_ARB_PPID_MASK;
        if (map_ppid != ppid) {
            continue;
        }
        status = spmi_read_checked(state, state->cnfg, state->cnfg_size,
                                   owner_offset, &owner_value);
        if (status != SM8150_SPMI_ARB_OK) {
            return status;
        }
        owner = owner_value & SM8150_SPMI_ARB_OWNER_MASK;
        if (!found || owner == state->ee) {
            chosen_apid = apid;
            chosen_owner_ours = owner == state->ee;
            found = true;
        }
    }
    if (!found) {
        return SM8150_SPMI_ARB_ERR_NO_ENTRY;
    }
    if (write && !chosen_owner_ours) {
        return SM8150_SPMI_ARB_ERR_NOT_ALLOWED;
    }

    if (write) {
        offset = SM8150_SPMI_ARB_V5_RW_APID_STRIDE * chosen_apid;
        if (offset > state->chnls_size ||
            state->chnls_size - offset < SM8150_SPMI_ARB_CHANNEL_REG_SPAN) {
            return SM8150_SPMI_ARB_ERR_BOUNDS;
        }
    } else {
        offset = SM8150_SPMI_ARB_V5_OBS_EE_STRIDE * state->ee +
                 SM8150_SPMI_ARB_V5_OBS_APID_STRIDE * chosen_apid;
        if (offset > state->obsrvr_size ||
            state->obsrvr_size - offset < SM8150_SPMI_ARB_CHANNEL_REG_SPAN) {
            return SM8150_SPMI_ARB_ERR_BOUNDS;
        }
    }
    *offset_out = offset;
    return SM8150_SPMI_ARB_OK;
}

static uint32_t spmi_fmt_cmd(uint32_t opcode, uint16_t addr, uint8_t bc)
{
    return (opcode << 27) | (((uint32_t)addr & 0xffu) << 4) |
           ((uint32_t)bc & 0x7u);
}

static enum sm8150_spmi_arb_status spmi_wait_done(
    struct sm8150_spmi_arb_state *state, volatile uint32_t *base,
    uint32_t base_size, uint32_t offset)
{
    uint32_t attempt;
    uint32_t status_value = 0u;

    for (attempt = 0u; attempt < SM8150_SPMI_ARB_TIMEOUT_US; attempt++) {
        enum sm8150_spmi_arb_status status;

        status = spmi_read_checked(state, base, base_size,
                                   offset + SM8150_SPMI_ARB_STATUS_OFFSET,
                                   &status_value);
        if (status != SM8150_SPMI_ARB_OK) {
            return status;
        }
        if ((status_value & SM8150_SPMI_ARB_STATUS_DONE) != 0u) {
            if ((status_value & SM8150_SPMI_ARB_STATUS_DENIED) != 0u) {
                return SM8150_SPMI_ARB_ERR_NOT_ALLOWED;
            }
            if ((status_value &
                 (SM8150_SPMI_ARB_STATUS_FAILURE |
                  SM8150_SPMI_ARB_STATUS_DROPPED)) != 0u) {
                return SM8150_SPMI_ARB_ERR_TRANSPORT;
            }
            return SM8150_SPMI_ARB_OK;
        }
        if (state->delay_us(state->delay_ctx, 1u) != 0) {
            return SM8150_SPMI_ARB_ERR_DELAY;
        }
    }
    return SM8150_SPMI_ARB_ERR_TIMEOUT;
}

enum sm8150_spmi_arb_status sm8150_spmi_arb_read(
    struct sm8150_spmi_arb_state *state, uint8_t opcode, uint8_t sid,
    uint16_t addr, uint8_t *buf, size_t len)
{
    enum sm8150_spmi_arb_status status;
    uint32_t offset = 0u;
    uint32_t cmd;
    uint32_t data0 = 0u;
    uint32_t data1 = 0u;
    uint32_t first;
    uint32_t index;

    if (state == NULL || buf == NULL || len == 0u ||
        len > SM8150_SPMI_ARB_MAX_TRANS_BYTES) {
        return SM8150_SPMI_ARB_ERR_INVALID_ARGUMENT;
    }
    if (opcode < SM8150_SPMI_ARB_CMD_EXT_READL_MIN ||
        opcode > SM8150_SPMI_ARB_CMD_EXT_READL_MAX) {
        return SM8150_SPMI_ARB_ERR_INVALID_ARGUMENT;
    }
    status = spmi_arb_translate(state, sid, addr, false, &offset);
    if (status != SM8150_SPMI_ARB_OK) {
        return status;
    }
    cmd = spmi_fmt_cmd(SM8150_SPMI_ARB_OP_EXT_READL, addr,
                       (uint8_t)(len - 1u));
    status = spmi_write_checked(state, state->obsrvr, state->obsrvr_size,
                                offset + SM8150_SPMI_ARB_CMD_OFFSET, cmd);
    if (status != SM8150_SPMI_ARB_OK) {
        return status;
    }
    status = spmi_wait_done(state, state->obsrvr, state->obsrvr_size, offset);
    if (status != SM8150_SPMI_ARB_OK) {
        return status;
    }
    status = spmi_read_checked(state, state->obsrvr, state->obsrvr_size,
                               offset + SM8150_SPMI_ARB_RDATA0_OFFSET,
                               &data0);
    if (status != SM8150_SPMI_ARB_OK) {
        return status;
    }
    if (len > 4u) {
        status = spmi_read_checked(state, state->obsrvr, state->obsrvr_size,
                                   offset + SM8150_SPMI_ARB_RDATA1_OFFSET,
                                   &data1);
        if (status != SM8150_SPMI_ARB_OK) {
            return status;
        }
    }
    first = len < 4u ? (uint32_t)len : 4u;
    for (index = 0u; index < first; index++) {
        buf[index] = (uint8_t)((data0 >> (8u * index)) & 0xffu);
    }
    for (; index < len; index++) {
        buf[index] = (uint8_t)((data1 >> (8u * (index - 4u))) & 0xffu);
    }
    return SM8150_SPMI_ARB_OK;
}

enum sm8150_spmi_arb_status sm8150_spmi_arb_write(
    struct sm8150_spmi_arb_state *state, uint8_t opcode, uint8_t sid,
    uint16_t addr, const uint8_t *buf, size_t len)
{
    enum sm8150_spmi_arb_status status;
    uint32_t offset = 0u;
    uint32_t cmd;
    uint32_t data0 = 0u;
    uint32_t data1 = 0u;
    uint32_t first;
    uint32_t index;

    if (state == NULL || buf == NULL || len == 0u ||
        len > SM8150_SPMI_ARB_MAX_TRANS_BYTES) {
        return SM8150_SPMI_ARB_ERR_INVALID_ARGUMENT;
    }
    if (opcode < SM8150_SPMI_ARB_CMD_EXT_WRITEL_MIN ||
        opcode > SM8150_SPMI_ARB_CMD_EXT_WRITEL_MAX) {
        return SM8150_SPMI_ARB_ERR_INVALID_ARGUMENT;
    }
    status = spmi_arb_translate(state, sid, addr, true, &offset);
    if (status != SM8150_SPMI_ARB_OK) {
        return status;
    }
    first = len < 4u ? (uint32_t)len : 4u;
    for (index = 0u; index < first; index++) {
        data0 |= (uint32_t)buf[index] << (8u * index);
    }
    for (index = 4u; index < len; index++) {
        data1 |= (uint32_t)buf[index] << (8u * (index - 4u));
    }
    cmd = spmi_fmt_cmd(SM8150_SPMI_ARB_OP_EXT_WRITEL, addr,
                       (uint8_t)(len - 1u));
    status = spmi_write_checked(state, state->chnls, state->chnls_size,
                                offset + SM8150_SPMI_ARB_WDATA0_OFFSET,
                                data0);
    if (status != SM8150_SPMI_ARB_OK) {
        return status;
    }
    if (len > 4u) {
        status = spmi_write_checked(state, state->chnls, state->chnls_size,
                                    offset + SM8150_SPMI_ARB_WDATA1_OFFSET,
                                    data1);
        if (status != SM8150_SPMI_ARB_OK) {
            return status;
        }
    }
    status = spmi_write_checked(state, state->chnls, state->chnls_size,
                                offset + SM8150_SPMI_ARB_CMD_OFFSET, cmd);
    if (status != SM8150_SPMI_ARB_OK) {
        return status;
    }
    return spmi_wait_done(state, state->chnls, state->chnls_size, offset);
}

static int platform_backend_read(void *ctx, uint8_t opcode, uint8_t usid,
                                 uint16_t addr, uint8_t *buf, size_t len)
{
    struct sm8150_platform_backend *binding =
        (struct sm8150_platform_backend *)ctx;

    if (binding == NULL || binding->spmi == NULL || buf == NULL) {
        return 1;
    }
    return sm8150_spmi_arb_read(binding->spmi, opcode, usid, addr, buf,
                                len) == SM8150_SPMI_ARB_OK
               ? 0
               : 1;
}

static int platform_backend_write(void *ctx, uint8_t opcode, uint8_t usid,
                                  uint16_t addr, const uint8_t *buf,
                                  size_t len)
{
    struct sm8150_platform_backend *binding =
        (struct sm8150_platform_backend *)ctx;

    if (binding == NULL || binding->spmi == NULL || buf == NULL) {
        return 1;
    }
    return sm8150_spmi_arb_write(binding->spmi, opcode, usid, addr, buf,
                                 len) == SM8150_SPMI_ARB_OK
               ? 0
               : 1;
}

static int platform_backend_delay(void *ctx, uint32_t min_us,
                                  uint32_t max_us)
{
    struct sm8150_platform_backend *binding =
        (struct sm8150_platform_backend *)ctx;

    if (binding == NULL || binding->spmi == NULL ||
        binding->spmi->delay_us == NULL || min_us > max_us ||
        max_us > 0x7fffffffu) {
        return 1;
    }
    /* Early boot single-threaded wait: use the pinned upper bound. */
    return binding->spmi->delay_us(binding->spmi->delay_ctx, max_us) == 0
               ? 0
               : 1;
}

static int platform_backend_trigger(void *ctx, bool poweroff)
{
    struct sm8150_platform_backend *binding =
        (struct sm8150_platform_backend *)ctx;

    if (binding == NULL || binding->trigger == NULL) {
        return 1;
    }
    return binding->trigger(binding->trigger_ctx, poweroff);
}

int sm8150_platform_backend_init(struct sm8150_platform_backend *binding,
                                 struct sm8150_spmi_arb_state *spmi,
                                 int (*trigger)(void *ctx, bool poweroff),
                                 void *trigger_ctx)
{
    if (binding == NULL || spmi == NULL || spmi->initialized == 0u ||
        spmi->delay_us == NULL) {
        return 1;
    }
    binding->spmi = spmi;
    binding->trigger = trigger;
    binding->trigger_ctx = trigger_ctx;
    binding->backend.ctx = binding;
    binding->backend.read = platform_backend_read;
    binding->backend.write = platform_backend_write;
    binding->backend.delay_us = platform_backend_delay;
    binding->backend.trigger =
        trigger != NULL ? platform_backend_trigger : NULL;
    return 0;
}
