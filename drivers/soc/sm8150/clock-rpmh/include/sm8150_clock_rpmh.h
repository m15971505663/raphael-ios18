/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal SM8150/raphael clock and RPMh resource-vote contract (T-M1-11).
 *
 * Scope: the minimal enable/disable, rate configuration and RPMh resource
 * vote interface needed by UFS, USB and CPU bring-up. Hardware values come
 * from boards/raphael/board.toml [clock] and the pinned mainline Linux commit
 * adc218676eef25575469234709c2d87185ca223a (pins/linux-reference.toml):
 *   - GCC/RPMh bases, RPMh RSC/TCS configuration and command DB region:
 *     arch/arm64/boot/dts/qcom/sm8150.dtsi:32-36,705-708,905-907,4444-4460.
 *   - GCC branch registers/halt/clock-gate bits and RCG rate tables:
 *     drivers/clk/qcom/gcc-sm8150.c:869-1047,1160-1385,2923-3293 and
 *     drivers/clk/qcom/clk-branch.c:17-136; clk-branch.h:25-67;
 *     clk-rcg.h:10-18; clk-rcg2.c:24-49,111-135,405-489;
 *     clk-regmap.c:48-85; common.c:28-42; clk-provider.h:30.
 *   - RPMh clock votes (resource "xo.lvl", on value 0x3, div 2, state masks
 *     0x7 / 0x6) and BCM command encoding:
 *     drivers/clk/qcom/clk-rpmh.c:18-19,72-115,137-211,234-249,344-345,466-480;
 *     include/soc/qcom/tcs.h:9-79.
 *   - Command DB lookup format/magic:
 *     drivers/soc/qcom/cmd-db.c:22-115,133-221; include/soc/qcom/cmd-db.h:12-20.
 *
 * The module is portable C11 with no MMIO/libc/allocation/locking. The
 * kernel glue provides MMIO read/write, delay, RPMh send and the mapped
 * command DB buffer. Backend failures propagate immediately; there are no
 * retries, polling timeouts or delays beyond the pinned Linux bounds
 * (branch halt loop 200 x 1 us; RCG update loop 500 x 1 us).
 */
#ifndef RAPHAEL_SM8150_CLOCK_RPMH_H
#define RAPHAEL_SM8150_CLOCK_RPMH_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Shared board facts, mirrored from boards/raphael/board.toml [clock]. */
#define SM8150_CLOCK_GCC_BASE 0x100000u
#define SM8150_CLOCK_GCC_SIZE 0x1f0000u
#define SM8150_RPMH_RSC_BASE 0x18200000u
#define SM8150_RPMH_RSC_DRV_STRIDE 0x10000u
#define SM8150_RPMH_RSC_DRV_COUNT 3u
#define SM8150_RPMH_RSC_DRV_ID 2u
#define SM8150_RPMH_RSC_TCS_OFFSET 0xd00u
#define SM8150_RPMH_TCS_ACTIVE 2u
#define SM8150_RPMH_TCS_SLEEP 3u
#define SM8150_RPMH_TCS_WAKE 3u
#define SM8150_RPMH_TCS_CONTROL 1u
#define SM8150_RPMH_CMD_DB_BASE 0x85f20000u
#define SM8150_RPMH_CMD_DB_SIZE 0x20000u
#define SM8150_CLOCK_XO_BOARD_HZ 38400000u
#define SM8150_RPMH_CXO_RESOURCE "xo.lvl"
#define SM8150_RPMH_CXO_ON_VALUE 0x3u
#define SM8150_RPMH_CXO_DIV 2u
#define SM8150_RPMH_CXO_VALID_STATE_MASK 0x7u
#define SM8150_RPMH_CXO_A_VALID_STATE_MASK 0x6u

/* RPMh protocol limits/encodings (include/soc/qcom/tcs.h:9-79). */
#define SM8150_RPMH_MAX_PAYLOAD 16u
#define SM8150_RPMH_BCM_COMMIT_SHIFT 30u
#define SM8150_RPMH_BCM_VALID_SHIFT 29u
#define SM8150_RPMH_BCM_VOTE_X_SHIFT 14u
#define SM8150_RPMH_BCM_VOTE_MASK 0x3fffu

/* Command DB format constants (drivers/soc/qcom/cmd-db.c:18-115). */
#define SM8150_RPMH_CMD_DB_MAGIC_0 0xdbu
#define SM8150_RPMH_CMD_DB_MAGIC_1 0x30u
#define SM8150_RPMH_CMD_DB_MAGIC_2 0x03u
#define SM8150_RPMH_CMD_DB_MAGIC_3 0x0cu
#define SM8150_RPMH_CMD_DB_MAX_SLV_ID 8u
#define SM8150_RPMH_CMD_DB_HEADER_SIZE 144u
#define SM8150_RPMH_CMD_DB_RSC_HDR_SIZE 16u
#define SM8150_RPMH_CMD_DB_ENTRY_HDR_SIZE 24u
#define SM8150_RPMH_CMD_DB_ID_LEN 8u

/* Branch halt-check modes (drivers/clk/qcom/clk-branch.h:30-36,59-67). */
#define SM8150_CLOCK_HALT 0x0u
#define SM8150_CLOCK_HALT_VOTED 0x80u
#define SM8150_CLOCK_HALT_SKIP 0x3u
#define SM8150_CLOCK_CBCR_CLK_OFF 0x80000000u
#define SM8150_CLOCK_CBCR_NOC_FSM_STATUS 0x70000000u
#define SM8150_CLOCK_FSM_STATUS_ON 0x2u

/* RCG register offsets/fields (drivers/clk/qcom/clk-rcg2.c:24-49). */
#define SM8150_CLOCK_RCG_CMD_REG 0x0u
#define SM8150_CLOCK_RCG_CMD_UPDATE 0x1u
#define SM8150_CLOCK_RCG_CFG_REG 0x4u
#define SM8150_CLOCK_RCG_CFG_SRC_SEL_SHIFT 8u
#define SM8150_CLOCK_RCG_CFG_SRC_SEL_MASK 0x700u
#define SM8150_CLOCK_RCG_CFG_MODE_MASK 0x3000u
#define SM8150_CLOCK_RCG_CFG_HW_CLK_CTRL_MASK 0x100000u
/* Poll bounds/delays: clk-rcg2.c:123-135 (500 x 1 us); clk-branch.c:75-90
 * (200 x 1 us halt checks, 10 us voted-disable delay). */
#define SM8150_CLOCK_RCG_UPDATE_COUNT 500u
#define SM8150_CLOCK_BRANCH_HALT_COUNT 200u
#define SM8150_CLOCK_DELAY_US 1u
#define SM8150_CLOCK_HALT_VOTED_DELAY_US 10u

enum sm8150_clock_rpmh_status {
    SM8150_CLOCK_RPMH_OK = 0,
    SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
    SM8150_CLOCK_RPMH_ERR_NOT_INITIALIZED,
    SM8150_CLOCK_RPMH_ERR_NOT_FOUND,
    SM8150_CLOCK_RPMH_ERR_TRANSPORT,
    SM8150_CLOCK_RPMH_ERR_TIMEOUT,
    SM8150_CLOCK_RPMH_ERR_UNSUPPORTED,
    SM8150_CLOCK_RPMH_ERR_NOT_ALLOWED,
};

/* RPMh states: 0..2 (include/soc/qcom/tcs.h:22-26). */
enum sm8150_rpmh_state {
    SM8150_RPMH_SLEEP = 0,
    SM8150_RPMH_WAKE = 1,
    SM8150_RPMH_ACTIVE = 2,
};

struct sm8150_rpmh_cmd {
    uint32_t addr;
    uint32_t data;
};

/* Supported UFS/USB/CPU bring-up clocks (board.toml [clock.gcc_branch]). */
enum sm8150_clock_id {
    SM8150_CLOCK_GCC_UFS_PHY_AXI = 0,
    SM8150_CLOCK_GCC_AGGRE_UFS_PHY_AXI,
    SM8150_CLOCK_GCC_UFS_PHY_AHB,
    SM8150_CLOCK_GCC_UFS_PHY_UNIPRO_CORE,
    SM8150_CLOCK_GCC_UFS_PHY_TX_SYMBOL_0,
    SM8150_CLOCK_GCC_UFS_PHY_RX_SYMBOL_0,
    SM8150_CLOCK_GCC_UFS_PHY_RX_SYMBOL_1,
    SM8150_CLOCK_GCC_UFS_PHY_ICE_CORE,
    SM8150_CLOCK_GCC_CFG_NOC_USB3_PRIM_AXI,
    SM8150_CLOCK_GCC_USB30_PRIM_MASTER,
    SM8150_CLOCK_GCC_AGGRE_USB3_PRIM_AXI,
    SM8150_CLOCK_GCC_USB30_PRIM_SLEEP,
    SM8150_CLOCK_GCC_USB30_PRIM_MOCK_UTMI,
    SM8150_CLOCK_GCC_USB3_SEC_CLKREF,
    SM8150_CLOCK_GCC_CPUSS_DVM_BUS,
    SM8150_CLOCK_GCC_CPUSS_GNOC,
    SM8150_CLOCK_GCC_CPUSS_RBCPR,
    SM8150_CLOCK_RPMH_CXO,
    SM8150_CLOCK_RPMH_CXO_A,
    SM8150_CLOCK_COUNT,
};

/*
 * Backend hooks supplied by kernel glue. Return 0 on success and nonzero on
 * failure; failures propagate without retries.
 *   - mmio_read32/write32 take the absolute physical offset (GCC base already
 *     included by the module).
 *   - delay_us waits at least the requested microseconds (Linux udelay).
 *   - rpmh_send submits one state request; wait_for_completion is true only
 *     for the synchronous active-only path (clk-rpmh.c:143-170).
 *   - cmd_db/cmd_db_size point at the mapped aop_cmd_db region.
 */
struct sm8150_clock_rpmh_backend {
    void *ctx;
    int (*mmio_read32)(void *ctx, uint32_t address, uint32_t *value);
    int (*mmio_write32)(void *ctx, uint32_t address, uint32_t value);
    int (*delay_us)(void *ctx, uint32_t microseconds);
    int (*rpmh_send)(void *ctx, enum sm8150_rpmh_state state,
                     const struct sm8150_rpmh_cmd *cmds, size_t count,
                     bool wait_for_completion);
    const uint8_t *cmd_db;
    size_t cmd_db_size;
};

/*
 * Bind the backend and resolve resource "xo.lvl" from the command DB. On
 * failure (NULL callbacks, invalid magic/table or missing resource) the
 * module stays uninitialized. Boot-time single-threaded use; not reentrant.
 * Re-initializing resets RPMh clock vote state as well.
 */
enum sm8150_clock_rpmh_status sm8150_clock_rpmh_init(
    const struct sm8150_clock_rpmh_backend *backend);

/* Release module state (subsequent operations return NOT_INITIALIZED). */
void sm8150_clock_rpmh_deinit(void);

/*
 * RPMh single-resource vote: validates state/address and forwards one command
 * to rpmh_send. wait_for_completion maps to rpmh_write (true) vs
 * rpmh_write_async (false). Address 0 is rejected.
 */
enum sm8150_clock_rpmh_status sm8150_rpmh_vote(enum sm8150_rpmh_state state,
                                               uint32_t addr, uint32_t data,
                                               bool wait_for_completion);

/* Encode a BCM TCS command (include/soc/qcom/tcs.h:63-79). */
uint32_t sm8150_rpmh_bcm_cmd(bool commit, bool valid, uint16_t vote_x,
                             uint16_t vote_y);

/*
 * Look up a resource id in a command DB image (drivers/soc/qcom/cmd-db.c).
 * id must be 1..8 ASCII bytes (padded with NUL to the 8-byte key field).
 * aux/aux_len are optional; bounds of the aux payload are verified.
 */
enum sm8150_clock_rpmh_status sm8150_rpmh_cmd_db_lookup(
    const uint8_t *db, size_t size, const char *id, uint32_t *addr,
    const uint8_t **aux, size_t *aux_len);

/*
 * Clock enable/disable. GCC branch clocks use the pinned enable mask and
 * halt-check sequence (critical clocks refuse disable with NOT_ALLOWED:
 * include/linux/clk-provider.h:30, drivers/clk/clk.c:1203-1205). RPMh clocks
 * CXO/CXO_A aggregate peer state masks and send changed sleep/wake/active
 * votes exactly as clk-rpmh.c:137-211/245-249, with state restored on send
 * failure.
 */
enum sm8150_clock_rpmh_status sm8150_clock_enable(enum sm8150_clock_id id);
enum sm8150_clock_rpmh_status sm8150_clock_disable(enum sm8150_clock_id id);

/*
 * Configure a GCC RCG-backed clock to the first table rate >= rate_hz
 * (qcom_find_freq CEIL semantics, common.c:28-42) by programming CFG and
 * updating CMD_RCGR (clk-rcg2.c:405-489). Fractional M/N/D tables are not
 * used by the supported clocks and are not implemented. RPMh/fixed clocks
 * and fixed branches return NOT_ALLOWED/UNSUPPORTED respectively.
 */
enum sm8150_clock_rpmh_status sm8150_clock_set_rate(enum sm8150_clock_id id,
                                                    uint32_t rate_hz);

/*
 * Read the configured rate for RCG-backed clocks (matches CFG source+divider
 * against the pinned table) and the fixed RPMh CXO/CXO_A rate
 * (XO_BOARD_HZ / RPMH_CXO_DIV). Fixed branches without a table return
 * UNSUPPORTED.
 */
enum sm8150_clock_rpmh_status sm8150_clock_get_rate(enum sm8150_clock_id id,
                                                    uint32_t *rate_hz);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_SM8150_CLOCK_RPMH_H */
