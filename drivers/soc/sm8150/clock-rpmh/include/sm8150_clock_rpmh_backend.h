/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Real-device backend for the SM8150/raphael clock/RPMh module (T-M1-24):
 * GCC MMIO access plus RPMh RSC/TCS register transport and command DB image
 * binding.
 *
 * Source facts (pinned mainline commit in pins/linux-reference.toml):
 *   - GCC base/size 0x100000/0x1f0000, apps RSC base 0x18200000,
 *     3 x 0x10000 DRV windows, drv-id 2, tcs-offset 0xd00, tcs-config
 *     ACTIVE 2 / SLEEP 3 / WAKE 3 / CONTROL 1, cmd-db 0x85f20000/0x20000:
 *     boards/raphael/board.toml [clock] <- sm8150.dtsi:705-708,905-907,
 *     4444-4460.
 *   - RSC register map and version selection: drivers/soc/qcom/rpmh-rsc.c
 *       rpmh-rsc.c:41-46   RSC_DRV_ID offset 0; major/minor version fields
 *       rpmh-rsc.c:71-75   DRV_PRNT_CHLD_CONFIG NUM_TCS mask/shift (0x3f << 6*id) and
 *                NCPT mask/shift (0x1f << 27)
 *       rpmh-rsc.c:85-93   TCS_AMC_MODE_ENABLE BIT(16), TRIGGER BIT(24);
 *                CMD_MSGID_LEN 8, RESP_REQ BIT(8), WRITE BIT(16)
 *       rpmh-rsc.c:157-193 version 2.7 offsets (cmd stride 20; CONTROL 0x14,
 *                CMD_ENABLE 0x1c, CMD_MSGID 0x30, CMD_ADDR 0x34, CMD_DATA
 *                0x38) and version 3.0 offsets (cmd stride 24; CONTROL
 *                0x24, CMD_ENABLE 0x2c, CMD_MSGID 0x34, CMD_ADDR 0x38,
 *                CMD_DATA 0x3c); TCS stride 672; IRQ_ENABLE/STATUS/CLEAR
 *                0x00/0x04/0x08
 *       rpmh-rsc.c:230-248 write_tcs_reg_sync readback poll USEC_PER_SEC x 1us
 *       rpmh-rsc.c:383-406 __tcs_set_trigger AMC enable/trigger sequence
 *       rpmh-rsc.c:440-480 tcs_tx_done clears CMD_ENABLE and IRQ_CLEAR bit
 *       rpmh-rsc.c:495-525 __tcs_buffer_write command message format
 *       rpmh-rsc.c:645-688 rpmh_rsc_send_data active TCS trigger
 *       rpmh-rsc.c:705-745 sleep/wake TCS slot allocation (find_slots) and
 *                write_ctrl_data (no trigger for sleep/wake)
 *       rpmh-rsc.c:963-1025 probe_tcs_config sequential TCS group offsets/st bounds
 *       rpmh-rsc.c:1072-1082 RSC version read and register table selection
 *       rpmh-rsc.c:1120-1122 active TCS IRQ enable mask write
 *   - RPMH_TIMEOUT_MS=10000: drivers/soc/qcom/rpmh.c:25 (active completion
 *     timeout); poll step 1us follows the pinned rpmh-rsc.c udelay(1) loop.
 *   - TCS slot/command limits MAX_CMDS_PER_TCS=16, MAX_TCS_PER_TYPE=3,
 *     MAX_TCS_SLOTS=48: drivers/soc/qcom/rpmh-internal.h:14-18.
 *
 * The module uses direct volatile MMIO on caller-mapped GCC/RSC windows and
 * a caller-mapped command DB image. Interrupt delivery is replaced by a
 * bounded completion poll (no retry beyond the pinned timeout); errors
 * propagate immediately. Mapping (XNU ml_io_map) and timing are supplied by
 * the bring-up glue. Boot-time single-threaded use; not reentrant.
 */
#ifndef RAPHAEL_SM8150_CLOCK_RPMH_BACKEND_H
#define RAPHAEL_SM8150_CLOCK_RPMH_BACKEND_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "sm8150_clock_rpmh.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Board-derived window facts (boards/raphael/board.toml [clock]). */
#define SM8150_RPMH_RSC_DRV_WINDOW_SIZE 0x10000u
#define SM8150_RPMH_RSC_VERSION_OFFSET 0x00u
#define SM8150_RPMH_RSC_IRQ_ENABLE_OFFSET 0x00u
#define SM8150_RPMH_RSC_IRQ_STATUS_OFFSET 0x04u
#define SM8150_RPMH_RSC_IRQ_CLEAR_OFFSET 0x08u
#define SM8150_RPMH_RSC_PRNT_CHLD_CONFIG_OFFSET 0x0cu

/* RSC version/TCS configuration facts (rpmh-rsc.c lines above). */
#define SM8150_RPMH_RSC_MAJOR_VER_MASK 0xffu
#define SM8150_RPMH_RSC_MAJOR_VER_SHIFT 16u
#define SM8150_RPMH_RSC_MINOR_VER_MASK 0xffu
#define SM8150_RPMH_RSC_MINOR_VER_SHIFT 8u
#define SM8150_RPMH_RSC_NUM_TCS_MASK 0x3fu
#define SM8150_RPMH_RSC_NUM_TCS_SHIFT 6u
#define SM8150_RPMH_RSC_NCPT_MASK 0x1fu
#define SM8150_RPMH_RSC_NCPT_SHIFT 27u
#define SM8150_RPMH_RSC_TCS_STRIDE 672u

/* Version 2.7 / 3.0 TCS register offsets. */
#define SM8150_RPMH_RSC_CMD_STRIDE_VER2_7 20u
#define SM8150_RPMH_RSC_CMD_STRIDE_VER3_0 24u
#define SM8150_RPMH_RSC_CONTROL_VER2_7 0x14u
#define SM8150_RPMH_RSC_CONTROL_VER3_0 0x24u
#define SM8150_RPMH_RSC_CMD_ENABLE_VER2_7 0x1cu
#define SM8150_RPMH_RSC_CMD_ENABLE_VER3_0 0x2cu
#define SM8150_RPMH_RSC_CMD_MSGID_VER2_7 0x30u
#define SM8150_RPMH_RSC_CMD_MSGID_VER3_0 0x34u
#define SM8150_RPMH_RSC_CMD_ADDR_VER2_7 0x34u
#define SM8150_RPMH_RSC_CMD_ADDR_VER3_0 0x38u
#define SM8150_RPMH_RSC_CMD_DATA_VER2_7 0x38u
#define SM8150_RPMH_RSC_CMD_DATA_VER3_0 0x3cu

/* TCS/command fields and timing bounds (rpmh-rsc.c / rpmh.c / internal.h). */
#define SM8150_RPMH_RSC_TCS_AMC_ENABLE (1u << 16)
#define SM8150_RPMH_RSC_TCS_AMC_TRIGGER (1u << 24)
#define SM8150_RPMH_RSC_CMD_MSGID_LEN 8u
#define SM8150_RPMH_RSC_CMD_MSGID_RESP_REQ (1u << 8)
#define SM8150_RPMH_RSC_CMD_MSGID_WRITE (1u << 16)
#define SM8150_RPMH_RSC_MAX_CMDS_PER_TCS 16u
#define SM8150_RPMH_RSC_MAX_TCS_PER_TYPE 3u
#define SM8150_RPMH_RSC_MAX_TCS_SLOTS 48u
#define SM8150_RPMH_RSC_SYNC_READBACK_US 1000000u
#define SM8150_RPMH_RSC_POLL_STEP_US 1u
#define SM8150_RPMH_RSC_TIMEOUT_MS 10000u
#define SM8150_RPMH_RSC_TIMEOUT_US (SM8150_RPMH_RSC_TIMEOUT_MS * 1000u)
#define SM8150_RPMH_RSC_MAX_TCS_BITS 32u

enum sm8150_clock_rpmh_backend_status {
    SM8150_RPMH_BACKEND_OK = 0,
    SM8150_RPMH_BACKEND_ERR_INVALID_ARGUMENT,
    SM8150_RPMH_BACKEND_ERR_NOT_INITIALIZED,
    SM8150_RPMH_BACKEND_ERR_UNSUPPORTED,
    SM8150_RPMH_BACKEND_ERR_CONFIG,
    SM8150_RPMH_BACKEND_ERR_BOUNDS,
    SM8150_RPMH_BACKEND_ERR_BUSY,
    SM8150_RPMH_BACKEND_ERR_TIMEOUT,
    SM8150_RPMH_BACKEND_ERR_TRANSPORT,
    SM8150_RPMH_BACKEND_ERR_NO_SPACE,
};

struct sm8150_clock_rpmh_hw {
    volatile uint32_t *gcc;
    uint32_t gcc_size;
    volatile uint32_t *rsc_drv;
    uint32_t rsc_drv_size;
    const uint8_t *cmd_db;
    uint32_t cmd_db_size;
    int (*delay_us)(void *ctx, uint32_t microseconds);
    void *delay_ctx;
};

struct sm8150_clock_rpmh_rsc {
    uint8_t initialized;
    uint8_t version_major;
    uint8_t version_minor;
    uint8_t reserved;
    uint32_t version_raw;
    uint32_t reg_cmd_stride;
    uint32_t reg_control;
    uint32_t reg_cmd_enable;
    uint32_t reg_cmd_msgid;
    uint32_t reg_cmd_addr;
    uint32_t reg_cmd_data;
    uint32_t active_offset;
    uint32_t active_count;
    uint32_t sleep_offset;
    uint32_t sleep_count;
    uint32_t wake_offset;
    uint32_t wake_count;
    uint32_t ncpt;
    uint32_t tcs_base_offset;
    uint32_t gcc_size;
    uint32_t rsc_drv_size;
    uint32_t cmd_db_size;
    volatile uint32_t *gcc;
    volatile uint32_t *rsc_drv;
    const uint8_t *cmd_db;
    int (*delay_us)(void *ctx, uint32_t microseconds);
    void *delay_ctx;
    uint8_t sleep_used[SM8150_RPMH_RSC_MAX_TCS_SLOTS];
    uint32_t sleep_addr[SM8150_RPMH_RSC_MAX_TCS_SLOTS];
    uint8_t wake_used[SM8150_RPMH_RSC_MAX_TCS_SLOTS];
    uint32_t wake_addr[SM8150_RPMH_RSC_MAX_TCS_SLOTS];
};

/*
 * Probe the RSC driver window (version/config/IRQ enable) and fill a portable
 * sm8150_clock_rpmh_backend bound to this hardware state. Returns 0 on
 * success and a nonzero status on any validation/probe failure (state/out
 * are not usable after failure).
 */
int sm8150_clock_rpmh_hw_bind(struct sm8150_clock_rpmh_rsc *rsc,
                              const struct sm8150_clock_rpmh_hw *hw,
                              struct sm8150_clock_rpmh_backend *out);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_SM8150_CLOCK_RPMH_BACKEND_H */
