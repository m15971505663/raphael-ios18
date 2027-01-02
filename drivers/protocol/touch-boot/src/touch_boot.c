/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * GT9886 touch boot state machine implementation (T-M2-21).
 *
 * Freestanding C11: no system includes, no libc calls (block byte
 * operations are hand-rolled loops so -fno-builtin -ffreestanding objects
 * carry zero undefined symbols). Every hardware effect goes through the
 * injected touch_boot_ops callbacks under the caller's ctx pointer; a
 * non-zero callback return aborts immediately. See touch_boot.h for the
 * protocol sources and the deliberate deviations from the vendor driver
 * (no implicit bus retry, explicit doze reference counting, one doze wrap
 * per download).
 */
#include "touch_boot.h"

/* ------------------------------------------------------------------ */
/* Small freestanding helpers (no libc).                              */
/* ------------------------------------------------------------------ */

static uint8_t tb_sum_mod256(const uint8_t *p, size_t n)
{
    uint32_t sum = 0u;
    size_t i;

    for (i = 0u; i < n; i++) {
        sum += (uint32_t)p[i];
    }
    return (uint8_t)(sum & 0xFFu);
}

/* ------------------------------------------------------------------ */
/* Argument validation.                                               */
/* ------------------------------------------------------------------ */

static int tb_validate_board(const struct touch_boot_board *board)
{
    if (board == (const struct touch_boot_board *)0) {
        return TOUCH_BOOT_ERR_ARG;
    }
    if (board->i2c_addr7 == 0u || board->i2c_addr7 > 0x7Fu) {
        return TOUCH_BOOT_ERR_ARG;
    }
    if (board->i2c_max_transfer < TOUCH_BOOT_I2C_MAX_TRANSFER_MIN ||
        board->i2c_max_transfer > TOUCH_BOOT_I2C_MAX_TRANSFER_MAX) {
        return TOUCH_BOOT_ERR_ARG;
    }
    if (board->power_on_delay_us == 0u || board->reset_assert_us == 0u ||
        board->reset_release_ms == 0u) {
        return TOUCH_BOOT_ERR_ARG;
    }
    /* reset_release_ms * 1000 must stay representable in uint32_t. */
    if (board->reset_release_ms > 4294967u /* UINT32_MAX / 1000 */) {
        return TOUCH_BOOT_ERR_ARG;
    }
    if (board->reset_assert_level != 0 && board->reset_assert_level != 1) {
        return TOUCH_BOOT_ERR_ARG;
    }
    if (board->reset_release_level != 0 && board->reset_release_level != 1) {
        return TOUCH_BOOT_ERR_ARG;
    }
    if (board->reset_assert_level == board->reset_release_level) {
        return TOUCH_BOOT_ERR_ARG;
    }
    if (board->vdd_pin > TOUCH_BOOT_GPIO_PIN_MAX ||
        board->avdd_pin > TOUCH_BOOT_GPIO_PIN_MAX ||
        board->reset_pin > TOUCH_BOOT_GPIO_PIN_MAX) {
        return TOUCH_BOOT_ERR_ARG;
    }
    return TOUCH_BOOT_OK;
}

static int tb_validate_ops_gpio(const struct touch_boot_ops *ops)
{
    if (ops == (const struct touch_boot_ops *)0) {
        return TOUCH_BOOT_ERR_ARG;
    }
    if (ops->set_power == (int (*)(void *, uint32_t, int))0 ||
        ops->set_reset == (int (*)(void *, uint32_t, int))0 ||
        ops->delay_us == (int (*)(void *, uint32_t))0) {
        return TOUCH_BOOT_ERR_ARG;
    }
    return TOUCH_BOOT_OK;
}

static int tb_validate_ops_i2c(const struct touch_boot_ops *ops)
{
    if (ops->i2c_read ==
        (int (*)(void *, uint8_t, uint16_t, uint8_t *, size_t))0) {
        return TOUCH_BOOT_ERR_ARG;
    }
    if (ops->i2c_write_frame ==
        (int (*)(void *, uint8_t, const uint8_t *, size_t))0) {
        return TOUCH_BOOT_ERR_ARG;
    }
    return TOUCH_BOOT_OK;
}

static int tb_validate_regs_state(const struct touch_boot_regs *regs,
                                  const struct touch_boot_state *st)
{
    if (regs == (const struct touch_boot_regs *)0 ||
        st == (struct touch_boot_state *)0) {
        return TOUCH_BOOT_ERR_ARG;
    }
    return TOUCH_BOOT_OK;
}

/* ------------------------------------------------------------------ */
/* Primitive protocol transactions.                                   */
/* ------------------------------------------------------------------ */

/*
 * Chunked register write. Every I2C transaction carries the 2-byte
 * big-endian register address followed by at most
 * board->i2c_max_transfer - 2 data bytes (vendor goodix_i2c_write_trans,
 * goodix_ts_i2c.c:444-495). The address-range precheck rejects the whole
 * download before the first byte is written if reg + payload_len would
 * leave the 16-bit register space.
 */
static int tb_write_reg_chunked(const struct touch_boot_ops *ops, void *ctx,
                                const struct touch_boot_board *board,
                                uint16_t reg, const uint8_t *payload,
                                size_t payload_len)
{
    uint8_t frame[TOUCH_BOOT_I2C_MAX_TRANSFER_MAX];
    const uint32_t chunk_max = board->i2c_max_transfer - 2u;
    size_t pos = 0u;
    int rc;

    if ((uint32_t)reg + (uint32_t)payload_len > 0x10000u) {
        return TOUCH_BOOT_ERR_ADDR_RANGE;
    }
    while (pos < payload_len) {
        size_t chunk = payload_len - pos;
        size_t frame_len;
        size_t i;

        if ((uint32_t)chunk > chunk_max) {
            chunk = (size_t)chunk_max;
        }
        frame[0] = (uint8_t)(((uint32_t)reg >> 8) & 0xFFu);
        frame[1] = (uint8_t)((uint32_t)reg & 0xFFu);
        for (i = 0u; i < chunk; i++) {
            frame[2u + i] = payload[pos + i];
        }
        frame_len = chunk + 2u;
        rc = ops->i2c_write_frame(ctx, board->i2c_addr7, frame, frame_len);
        if (rc != 0) {
            return rc;
        }
        reg = (uint16_t)(((uint32_t)reg + (uint32_t)chunk) & 0xFFFFu);
        pos += chunk;
    }
    return TOUCH_BOOT_OK;
}

/*
 * 3-byte command frame written to the command register; the on-wire
 * transaction is reg_hi, reg_lo, cmd, 0x00, (uint8_t)(0 - cmd) - 5 bytes
 * with the three command bytes summing to 0 mod 256
 * (goodix_cmds_init/goodix_send_command, goodix_ts_i2c.c:696-726).
 */
static int tb_write_cmd_frame(const struct touch_boot_ops *ops, void *ctx,
                              const struct touch_boot_board *board,
                              const struct touch_boot_regs *regs,
                              uint8_t cmd)
{
    uint8_t frame[5];
    int rc;

    frame[0] = (uint8_t)(((uint32_t)regs->command_addr >> 8) & 0xFFu);
    frame[1] = (uint8_t)((uint32_t)regs->command_addr & 0xFFu);
    frame[2] = cmd;
    frame[3] = 0x00u;
    frame[4] = (uint8_t)((0u - (uint32_t)cmd) & 0xFFu);
    rc = ops->i2c_write_frame(ctx, board->i2c_addr7, frame, 5u);
    if (rc != 0) {
        return rc;
    }
    return TOUCH_BOOT_OK;
}

/* ------------------------------------------------------------------ */
/* Doze disable / enable with explicit nesting reference count.       */
/* ------------------------------------------------------------------ */

int touch_boot_doze_disable(const struct touch_boot_ops *ops, void *ctx,
                            const struct touch_boot_board *board,
                            const struct touch_boot_regs *regs,
                            struct touch_boot_state *st)
{
    const uint8_t disable_byte = TOUCH_BOOT_DOZE_DISABLE_DATA;
    uint8_t status;
    uint32_t tries;
    int rc;

    rc = tb_validate_ops_gpio(ops);
    if (rc != TOUCH_BOOT_OK) {
        return rc;
    }
    rc = tb_validate_board(board);
    if (rc != TOUCH_BOOT_OK) {
        return rc;
    }
    rc = tb_validate_regs_state(regs, st);
    if (rc != TOUCH_BOOT_OK) {
        return rc;
    }
    if (st->disable_refs > 0u) {
        /* Already disabled: nested request, count it, no hardware access. */
        st->disable_refs++;
        return TOUCH_BOOT_OK;
    }

    /* First disable request: 0x30F0 = 0xAA, settle, then poll 0x3100 for
     * the 0xBB close-done flag (goodix_set_i2c_doze_mode, disable branch,
     * goodix_ts_i2c.c:518-575). The 0xAA request is re-sent whenever the
     * status reads back neither 0xAA nor 0xBB. A failed hardware step
     * leaves disable_refs at 0 (never marked as disabled on failure). */
    rc = tb_write_reg_chunked(ops, ctx, board, TOUCH_BOOT_REG_DOZE_CTRL,
                              &disable_byte, 1u);
    if (rc != 0) {
        return rc;
    }
    rc = ops->delay_us(ctx, TOUCH_BOOT_DOZE_SETTLE_DELAY_US);
    if (rc != 0) {
        return rc;
    }
    for (tries = 0u; tries < TOUCH_BOOT_WAIT_DOZE_RETRIES; tries++) {
        rc = ops->i2c_read(ctx, board->i2c_addr7, TOUCH_BOOT_REG_DOZE_STAT,
                           &status, 1u);
        if (rc != 0) {
            return rc;
        }
        if (status == TOUCH_BOOT_DOZE_CLOSE_OK_DATA) {
            st->disable_refs = 1u;
            return TOUCH_BOOT_OK;
        }
        if (status != TOUCH_BOOT_DOZE_DISABLE_DATA) {
            rc = tb_write_reg_chunked(ops, ctx, board,
                                      TOUCH_BOOT_REG_DOZE_CTRL,
                                      &disable_byte, 1u);
            if (rc != 0) {
                return rc;
            }
        }
        rc = ops->delay_us(ctx, TOUCH_BOOT_POLL_DELAY_US);
        if (rc != 0) {
            return rc;
        }
    }
    return TOUCH_BOOT_ERR_DOZE_DISABLE_TIMEOUT;
}

int touch_boot_doze_enable(const struct touch_boot_ops *ops, void *ctx,
                           const struct touch_boot_board *board,
                           const struct touch_boot_regs *regs,
                           struct touch_boot_state *st)
{
    const uint8_t enable_byte = TOUCH_BOOT_DOZE_ENABLE_DATA;
    int rc;

    rc = tb_validate_ops_gpio(ops);
    if (rc != TOUCH_BOOT_OK) {
        return rc;
    }
    rc = tb_validate_board(board);
    if (rc != TOUCH_BOOT_OK) {
        return rc;
    }
    rc = tb_validate_regs_state(regs, st);
    if (rc != TOUCH_BOOT_OK) {
        return rc;
    }
    if (st->disable_refs == 0u) {
        /* Unbalanced enable: nothing to re-enable, never touch hardware. */
        return TOUCH_BOOT_ERR_DOZE_UNBALANCED;
    }
    if (st->disable_refs > 1u) {
        st->disable_refs--;
        return TOUCH_BOOT_OK;
    }

    /* Last nesting level: write 0x30F0 = 0xCC once (single transfer - the
     * vendor's retry loop is deliberately not reproduced) and only clear
     * the reference count after success. */
    rc = tb_write_reg_chunked(ops, ctx, board, TOUCH_BOOT_REG_DOZE_CTRL,
                              &enable_byte, 1u);
    if (rc != 0) {
        return rc;
    }
    st->disable_refs = 0u;
    return TOUCH_BOOT_OK;
}

/* ------------------------------------------------------------------ */
/* Poll helpers.                                                      */
/* ------------------------------------------------------------------ */

/* Wait for the command flag to read 0xFF (free): at most 10 one-byte polls
 * with a 10 ms delay after every miss (goodix_ts_i2c.c:890-934 step 1 and
 * :937-1014 step 6). */
static int tb_wait_command_idle(const struct touch_boot_ops *ops, void *ctx,
                                const struct touch_boot_board *board,
                                const struct touch_boot_regs *regs)
{
    uint8_t flag;
    uint32_t tries;
    int rc;

    for (tries = 0u; tries < TOUCH_BOOT_WAIT_CMD_FREE_RETRIES; tries++) {
        rc = ops->i2c_read(ctx, board->i2c_addr7, regs->command_addr, &flag,
                           1u);
        if (rc != 0) {
            return rc;
        }
        if (flag == TOUCH_BOOT_CMD_REG_READY) {
            return TOUCH_BOOT_OK;
        }
        rc = ops->delay_us(ctx, TOUCH_BOOT_POLL_DELAY_US);
        if (rc != 0) {
            return rc;
        }
    }
    return TOUCH_BOOT_ERR_CMD_NOT_READY;
}

/*
 * Wait for the config-prepare handshake: read 3 command bytes per round,
 * accept when buf[0] == 0x82; when buf[0] is an anomalous value (neither
 * 0x82 nor the 0x80 command we just sent) re-send the 0x80 command frame;
 * at most 30 rounds with a 10 ms delay per miss
 * (goodix_wait_cfg_cmd_ready, goodix_ts_i2c.c:856-887).
 */
static int tb_wait_cfg_cmd_ready(const struct touch_boot_ops *ops, void *ctx,
                                 const struct touch_boot_board *board,
                                 const struct touch_boot_regs *regs)
{
    uint8_t buf[3];
    uint32_t tries;
    int rc;

    for (tries = 0u; tries < TOUCH_BOOT_WAIT_CFG_READY_RETRIES; tries++) {
        rc = ops->i2c_read(ctx, board->i2c_addr7, regs->command_addr, buf,
                           3u);
        if (rc != 0) {
            return rc;
        }
        if (buf[0] == TOUCH_BOOT_CMD_SEND_CFG_PREPARE_OK) {
            return TOUCH_BOOT_OK;
        }
        if (buf[0] != TOUCH_BOOT_CMD_START_SEND_CFG) {
            rc = tb_write_cmd_frame(ops, ctx, board, regs,
                                    TOUCH_BOOT_CMD_START_SEND_CFG);
            if (rc != 0) {
                return rc;
            }
        }
        rc = ops->delay_us(ctx, TOUCH_BOOT_POLL_DELAY_US);
        if (rc != 0) {
            return rc;
        }
    }
    return TOUCH_BOOT_ERR_CFG_PREPARE_TIMEOUT;
}

/* ------------------------------------------------------------------ */
/* Config download (large / small paths).                             */
/* ------------------------------------------------------------------ */

int touch_boot_send_raw(const struct touch_boot_ops *ops, void *ctx,
                        const struct touch_boot_board *board,
                        const struct touch_boot_regs *regs,
                        struct touch_boot_state *st, const uint8_t *cfg,
                        size_t cfg_len)
{
    int rc;
    int restore_rc;

    rc = tb_validate_ops_gpio(ops);
    if (rc != TOUCH_BOOT_OK) {
        return rc;
    }
    rc = tb_validate_ops_i2c(ops);
    if (rc != TOUCH_BOOT_OK) {
        return rc;
    }
    rc = tb_validate_board(board);
    if (rc != TOUCH_BOOT_OK) {
        return rc;
    }
    rc = tb_validate_regs_state(regs, st);
    if (rc != TOUCH_BOOT_OK) {
        return rc;
    }
    if (cfg == (const uint8_t *)0 || cfg_len == 0u) {
        return TOUCH_BOOT_ERR_ARG;
    }

    rc = touch_boot_doze_disable(ops, ctx, board, regs, st);
    if (rc != TOUCH_BOOT_OK) {
        /* Disable never succeeded: no download, no enable restore. */
        return rc;
    }

    if (cfg_len > (size_t)TOUCH_BOOT_CFG_SMALL_MAX) {
        /* Large path (> 32 bytes): command free -> 0x80 -> wait 0x82 ->
         * chunked config -> 0x83 -> command free
         * (goodix_send_large_config, goodix_ts_i2c.c:937-1014). */
        rc = tb_wait_command_idle(ops, ctx, board, regs);
        if (rc == TOUCH_BOOT_OK) {
            rc = tb_write_cmd_frame(ops, ctx, board, regs,
                                    TOUCH_BOOT_CMD_START_SEND_CFG);
        }
        if (rc == TOUCH_BOOT_OK) {
            rc = tb_wait_cfg_cmd_ready(ops, ctx, board, regs);
        }
        if (rc == TOUCH_BOOT_OK) {
            rc = tb_write_reg_chunked(ops, ctx, board, regs->cfg_addr, cfg,
                                      cfg_len);
        }
        if (rc == TOUCH_BOOT_OK) {
            rc = tb_write_cmd_frame(ops, ctx, board, regs,
                                    TOUCH_BOOT_CMD_END_SEND_CFG);
        }
        if (rc == TOUCH_BOOT_OK) {
            rc = tb_wait_command_idle(ops, ctx, board, regs);
        }
    } else {
        /* Small path (<= 32 bytes): command free -> chunked config -> 0x81;
         * the 0x83 end command is never sent
         * (goodix_send_small_config, goodix_ts_i2c.c:890-934). */
        rc = tb_wait_command_idle(ops, ctx, board, regs);
        if (rc == TOUCH_BOOT_OK) {
            rc = tb_write_reg_chunked(ops, ctx, board, regs->cfg_addr, cfg,
                                      cfg_len);
        }
        if (rc == TOUCH_BOOT_OK) {
            rc = tb_write_cmd_frame(ops, ctx, board, regs,
                                    TOUCH_BOOT_CMD_SEND_SMALL_CFG);
        }
    }

    /* Always attempt the doze restore, win or lose; the download error
     * wins over a later enable error (goodix_send_config error merging,
     * goodix_ts_i2c.c:1104-1156). */
    restore_rc = touch_boot_doze_enable(ops, ctx, board, regs, st);
    if (rc != TOUCH_BOOT_OK) {
        return rc;
    }
    return restore_rc;
}

int touch_boot_send_config(const struct touch_boot_ops *ops, void *ctx,
                           const struct touch_boot_board *board,
                           const struct touch_boot_regs *regs,
                           struct touch_boot_state *st, const uint8_t *cfg,
                           size_t cfg_len)
{
    int rc;

    rc = touch_boot_validate_cfg(cfg, cfg_len);
    if (rc != TOUCH_BOOT_OK) {
        /* Zero callback calls on a rejected config. */
        return rc;
    }
    return touch_boot_send_raw(ops, ctx, board, regs, st, cfg, cfg_len);
}

/* ------------------------------------------------------------------ */
/* Power on + hard reset (idempotent).                                */
/* ------------------------------------------------------------------ */

int touch_boot_power_on_and_reset(const struct touch_boot_ops *ops, void *ctx,
                                  const struct touch_boot_board *board,
                                  struct touch_boot_state *st)
{
    int rc;

    if (ops == (const struct touch_boot_ops *)0 ||
        st == (struct touch_boot_state *)0) {
        return TOUCH_BOOT_ERR_ARG;
    }
    if (st->powered != 0) {
        /* Idempotent: no GPIO or delay call happens again. */
        return TOUCH_BOOT_OK;
    }
    rc = tb_validate_ops_gpio(ops);
    if (rc != TOUCH_BOOT_OK) {
        return rc;
    }
    rc = tb_validate_board(board);
    if (rc != TOUCH_BOOT_OK) {
        return rc;
    }

    /* goodix_ts_power_on (goodix_ts_core.c:1175-1186): vdd then avdd high,
     * board power-on delay, then the hard reset pulse from board facts. */
    rc = ops->set_power(ctx, board->vdd_pin, 1);
    if (rc != 0) {
        return rc;
    }
    rc = ops->set_power(ctx, board->avdd_pin, 1);
    if (rc != 0) {
        return rc;
    }
    rc = ops->delay_us(ctx, board->power_on_delay_us);
    if (rc != 0) {
        return rc;
    }
    rc = ops->set_reset(ctx, board->reset_pin, board->reset_assert_level);
    if (rc != 0) {
        return rc;
    }
    rc = ops->delay_us(ctx, board->reset_assert_us);
    if (rc != 0) {
        return rc;
    }
    rc = ops->set_reset(ctx, board->reset_pin, board->reset_release_level);
    if (rc != 0) {
        return rc;
    }
    rc = ops->delay_us(ctx, board->reset_release_ms * 1000u);
    if (rc != 0) {
        return rc;
    }

    st->powered = 1;
    return TOUCH_BOOT_OK;
}

/* ------------------------------------------------------------------ */
/* 784-byte normandy config validation.                               */
/* ------------------------------------------------------------------ */

int touch_boot_validate_cfg(const uint8_t *cfg, size_t len)
{
    const size_t cfg_len = (size_t)TOUCH_BOOT_GT9886_CFG_LEN;
    size_t pos;
    size_t bag_count;
    size_t bag;

    if (cfg == (const uint8_t *)0) {
        return TOUCH_BOOT_ERR_ARG;
    }
    if (len != cfg_len) {
        return TOUCH_BOOT_ERR_CFG_LENGTH;
    }
    if (cfg[0] == 0u) {
        return TOUCH_BOOT_ERR_CFG_EMPTY;
    }
    if (tb_sum_mod256(cfg, 4u) != 0u) {
        return TOUCH_BOOT_ERR_CFG_HEAD;
    }

    /* Bag walk (goodix_check_cfg_valid, goodix_ts_i2c.c:1045-1095): exactly
     * cfg[2] bags starting at offset 4; each bag is cfg[pos + 1] + 3 bytes,
     * must stay in bounds and sum to 0 mod 256; the walk must cover exactly
     * 784 bytes (no uncovered tail, no overrun). */
    bag_count = (size_t)cfg[2];
    pos = 4u;
    for (bag = 0u; bag < bag_count; bag++) {
        size_t bag_len;

        if (pos + 1u >= cfg_len) {
            return TOUCH_BOOT_ERR_CFG_BAG;
        }
        bag_len = (size_t)cfg[pos + 1u] + 3u;
        if (pos + bag_len > cfg_len) {
            return TOUCH_BOOT_ERR_CFG_BAG;
        }
        if (tb_sum_mod256(&cfg[pos], bag_len) != 0u) {
            return TOUCH_BOOT_ERR_CFG_BAG_CHECKSUM;
        }
        pos += bag_len;
    }
    if (pos != cfg_len) {
        return TOUCH_BOOT_ERR_CFG_BAG;
    }
    return TOUCH_BOOT_OK;
}
