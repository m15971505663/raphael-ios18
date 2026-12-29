/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for the T-M1-24 GCC MMIO + RPMh RSC/TCS/cmd-db backend.
 *
 * These checks catch: wrong RSC version/register offsets (2.7 vs 3.0),
 * missing/incorrect PRNT_CHLD_CONFIG decode or IRQ enable mask, wrong GCC
 * absolute-address bounds/translation, wrong active TCS message/buffer/trigger
 * or completion cleanup sequence, missing inflight conflict/busy detection,
 * missing delay failure propagation, wrong sleep/wake slot allocation/reuse
 * or trigger absence, wrong cmdb magic/resource binding, and portable
 * clock/RPMh integration regressions.
 */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "sm8150_clock_rpmh.h"
#include "sm8150_clock_rpmh_backend.h"

static int failures;

static void check(int condition, const char *defect)
{
    if (!condition) {
        fprintf(stderr, "FAIL: %s\n", defect);
        failures++;
    }
}

static const uint32_t kXoAddr = 0x00031234u;

struct clock_env {
    uint32_t *gcc;
    uint32_t *rsc;
    uint8_t cmd_db[256];
    struct sm8150_clock_rpmh_rsc rsc_state;
    struct sm8150_clock_rpmh_backend backend;
    int delay_calls;
    uint32_t last_delay_us;
    int delay_fail_at;
    bool auto_complete;
    uint32_t auto_tcs_id;
    uint32_t auto_irq_status_offset;
};

static void put_le16(uint8_t *data, uint16_t value)
{
    data[0] = (uint8_t)(value & 0xffu);
    data[1] = (uint8_t)((value >> 8) & 0xffu);
}

static void put_le32(uint8_t *data, uint32_t value)
{
    data[0] = (uint8_t)(value & 0xffu);
    data[1] = (uint8_t)((value >> 8) & 0xffu);
    data[2] = (uint8_t)((value >> 16) & 0xffu);
    data[3] = (uint8_t)((value >> 24) & 0xffu);
}

static size_t build_cmd_db(uint8_t *buf, size_t cap, const char *id,
                           uint32_t addr)
{
    size_t id_len = strlen(id);
    size_t total = SM8150_RPMH_CMD_DB_HEADER_SIZE +
                   SM8150_RPMH_CMD_DB_ENTRY_HDR_SIZE;

    if (total > cap || id_len > SM8150_RPMH_CMD_DB_ID_LEN) {
        return 0u;
    }
    memset(buf, 0, cap);
    put_le32(buf + 0u, 1u);
    buf[4] = SM8150_RPMH_CMD_DB_MAGIC_0;
    buf[5] = SM8150_RPMH_CMD_DB_MAGIC_1;
    buf[6] = SM8150_RPMH_CMD_DB_MAGIC_2;
    buf[7] = SM8150_RPMH_CMD_DB_MAGIC_3;
    put_le16(buf + 8u + 0u, 3u);
    put_le16(buf + 8u + 2u, 0u);
    put_le16(buf + 8u + 4u, 24u);
    put_le16(buf + 8u + 6u, 1u);
    memcpy(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE, id, id_len);
    put_le32(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE + 16u, addr);
    put_le16(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE + 20u, 0u);
    put_le16(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE + 22u, 0u);
    return total;
}

static uint32_t *rword(struct clock_env *env, uint32_t byte_offset)
{
    return &env->rsc[byte_offset / 4u];
}

static int env_delay(void *ctx, uint32_t microseconds)
{
    struct clock_env *env = (struct clock_env *)ctx;

    env->delay_calls++;
    env->last_delay_us = microseconds;
    if (env->delay_fail_at > 0 && env->delay_calls == env->delay_fail_at) {
        return -1;
    }
    if (env->auto_complete) {
        *rword(env, env->auto_irq_status_offset) |=
            (uint32_t)1u << env->auto_tcs_id;
        env->auto_complete = false;
    }
    return 0;
}

static void env_alloc(struct clock_env *env, uint8_t major, uint32_t max_tcs,
                      uint32_t ncpt)
{
    uint32_t config;

    memset(env, 0, sizeof *env);
    env->gcc = (uint32_t *)calloc(SM8150_CLOCK_GCC_SIZE / 4u, sizeof(uint32_t));
    env->rsc = (uint32_t *)calloc(SM8150_RPMH_RSC_DRV_WINDOW_SIZE / 4u,
                                  sizeof(uint32_t));
    if (build_cmd_db(env->cmd_db, sizeof env->cmd_db, "xo.lvl", kXoAddr) == 0u) {
        fprintf(stderr, "cmd_db fixture build failed\n");
        failures++;
    }
    *rword(env, SM8150_RPMH_RSC_VERSION_OFFSET) =
        ((uint32_t)major << SM8150_RPMH_RSC_MAJOR_VER_SHIFT) |
        (1u << SM8150_RPMH_RSC_MINOR_VER_SHIFT);
    config = ((ncpt & SM8150_RPMH_RSC_NCPT_MASK)
              << SM8150_RPMH_RSC_NCPT_SHIFT) |
             ((max_tcs & SM8150_RPMH_RSC_NUM_TCS_MASK)
              << (SM8150_RPMH_RSC_NUM_TCS_SHIFT *
                  SM8150_RPMH_RSC_DRV_ID));
    *rword(env, SM8150_RPMH_RSC_PRNT_CHLD_CONFIG_OFFSET) = config;
}

static void env_free(struct clock_env *env)
{
    free(env->gcc);
    free(env->rsc);
}

static struct sm8150_clock_rpmh_hw env_hw(struct clock_env *env)
{
    struct sm8150_clock_rpmh_hw hw;

    memset(&hw, 0, sizeof hw);
    hw.gcc = (volatile uint32_t *)env->gcc;
    hw.gcc_size = SM8150_CLOCK_GCC_SIZE;
    hw.rsc_drv = (volatile uint32_t *)env->rsc;
    hw.rsc_drv_size = SM8150_RPMH_RSC_DRV_WINDOW_SIZE;
    hw.cmd_db = env->cmd_db;
    hw.cmd_db_size = sizeof env->cmd_db;
    hw.delay_us = env_delay;
    hw.delay_ctx = env;
    return hw;
}

static int env_bind(struct clock_env *env)
{
    struct sm8150_clock_rpmh_hw hw = env_hw(env);

    return sm8150_clock_rpmh_hw_bind(&env->rsc_state, &hw, &env->backend);
}

static int env_bind_and_init_portable(struct clock_env *env)
{
    int status = env_bind(env);

    if (status != SM8150_RPMH_BACKEND_OK) {
        return status;
    }
    return (int)sm8150_clock_rpmh_init(&env->backend);
}

static void test_bind_validation(void)
{
    struct clock_env env;
    struct sm8150_clock_rpmh_hw hw;
    struct sm8150_clock_rpmh_backend out;

    env_alloc(&env, 2u, 8u, 16u);
    check(env_bind(&env) == SM8150_RPMH_BACKEND_OK,
          "valid RSC bind failed");
    check(env.backend.ctx == &env.rsc_state &&
              env.backend.mmio_read32 != NULL &&
              env.backend.mmio_write32 != NULL &&
              env.backend.delay_us != NULL &&
              env.backend.rpmh_send != NULL &&
              env.backend.cmd_db == env.cmd_db &&
              env.backend.cmd_db_size == sizeof env.cmd_db,
          "backend callback table not filled correctly");
    check(env.rsc_state.version_major == 2u &&
              env.rsc_state.version_minor == 1u &&
              env.rsc_state.reg_cmd_stride == 20u &&
              env.rsc_state.reg_control == 0x14u &&
              env.rsc_state.reg_cmd_enable == 0x1cu,
          "RSC version 2.7 register selection wrong");
    check(*rword(&env, SM8150_RPMH_RSC_TCS_OFFSET +
                           SM8150_RPMH_RSC_IRQ_ENABLE_OFFSET) == 0x3u,
          "active TCS IRQ enable mask must be written at init");
    env_free(&env);

    env_alloc(&env, 3u, 8u, 16u);
    check(env_bind(&env) == SM8150_RPMH_BACKEND_OK,
          "valid RSC v3.0 bind failed");
    check(env.rsc_state.version_major == 3u &&
              env.rsc_state.reg_cmd_stride == 24u &&
              env.rsc_state.reg_control == 0x24u &&
              env.rsc_state.reg_cmd_enable == 0x2cu &&
              env.rsc_state.reg_cmd_msgid == 0x34u &&
              env.rsc_state.reg_cmd_addr == 0x38u &&
              env.rsc_state.reg_cmd_data == 0x3cu,
          "RSC version 3.0 register selection wrong");
    env_free(&env);

    env_alloc(&env, 2u, 7u, 16u);
    check(env_bind(&env) == SM8150_RPMH_BACKEND_ERR_CONFIG,
          "max_tcs below configured TCS total must fail");
    env_free(&env);

    env_alloc(&env, 2u, 8u, 0u);
    check(env_bind(&env) == SM8150_RPMH_BACKEND_ERR_CONFIG,
          "ncpt 0 must fail");
    env_free(&env);

    env_alloc(&env, 2u, 8u, 17u);
    check(env_bind(&env) == SM8150_RPMH_BACKEND_ERR_CONFIG,
          "ncpt above 16 must fail");
    env_free(&env);

    env_alloc(&env, 2u, 8u, 16u);
    hw = env_hw(&env);
    hw.rsc_drv = NULL;
    check(sm8150_clock_rpmh_hw_bind(&env.rsc_state, &hw, &out) ==
              SM8150_RPMH_BACKEND_ERR_INVALID_ARGUMENT,
          "missing rsc mapping must fail");
    hw = env_hw(&env);
    hw.gcc_size = SM8150_CLOCK_GCC_SIZE - 4u;
    check(sm8150_clock_rpmh_hw_bind(&env.rsc_state, &hw, &out) ==
              SM8150_RPMH_BACKEND_ERR_INVALID_ARGUMENT,
          "undersized gcc window must fail");
    hw = env_hw(&env);
    hw.cmd_db = NULL;
    check(sm8150_clock_rpmh_hw_bind(&env.rsc_state, &hw, &out) ==
              SM8150_RPMH_BACKEND_ERR_INVALID_ARGUMENT,
          "missing cmd_db must fail");
    hw = env_hw(&env);
    hw.delay_us = NULL;
    check(sm8150_clock_rpmh_hw_bind(&env.rsc_state, &hw, &out) ==
              SM8150_RPMH_BACKEND_ERR_INVALID_ARGUMENT,
          "missing delay callback must fail");
    check(sm8150_clock_rpmh_hw_bind(NULL, &hw, &out) ==
              SM8150_RPMH_BACKEND_ERR_INVALID_ARGUMENT,
          "NULL rsc state must fail");
    env_free(&env);
}

static void test_mmio_bounds(void)
{
    struct clock_env env;
    uint32_t value = 0u;

    env_alloc(&env, 2u, 8u, 16u);
    check(env_bind(&env) == SM8150_RPMH_BACKEND_OK, "bind failed");
    check(env.backend.mmio_write32(env.backend.ctx,
                                   SM8150_CLOCK_GCC_BASE + 0x77010u,
                                   0x12345678u) == SM8150_RPMH_BACKEND_OK,
          "valid GCC write failed");
    check(env.gcc[0x77010u / 4u] == 0x12345678u,
          "GCC write did not reach mapped word");
    check(env.backend.mmio_read32(env.backend.ctx,
                                  SM8150_CLOCK_GCC_BASE + 0x77010u,
                                  &value) == SM8150_RPMH_BACKEND_OK &&
              value == 0x12345678u,
          "valid GCC readback failed");
    check(env.backend.mmio_read32(env.backend.ctx,
                                  SM8150_CLOCK_GCC_BASE - 4u,
                                  &value) == SM8150_RPMH_BACKEND_ERR_INVALID_ARGUMENT,
          "address below GCC window must fail");
    check(env.backend.mmio_read32(env.backend.ctx,
                                  SM8150_CLOCK_GCC_BASE +
                                      SM8150_CLOCK_GCC_SIZE,
                                  &value) == SM8150_RPMH_BACKEND_ERR_BOUNDS,
          "address past GCC window must fail with BOUNDS");
    check(env.backend.mmio_read32(env.backend.ctx,
                                  SM8150_CLOCK_GCC_BASE + 0x77012u,
                                  &value) == SM8150_RPMH_BACKEND_ERR_BOUNDS,
          "unaligned GCC address must fail with BOUNDS");
    env_free(&env);
}

static void test_active_sync_async_busy(void)
{
    struct clock_env env;
    struct sm8150_rpmh_cmd cmd;

    env_alloc(&env, 2u, 8u, 16u);
    check(env_bind_and_init_portable(&env) == SM8150_CLOCK_RPMH_OK,
          "backend bind + portable clock init failed");

    /* Synchronous active vote: completion is signaled from delay callback. */
    env.auto_complete = true;
    env.auto_tcs_id = 0u;
    env.auto_irq_status_offset = SM8150_RPMH_RSC_TCS_OFFSET +
                                 SM8150_RPMH_RSC_IRQ_STATUS_OFFSET;
    check(sm8150_rpmh_vote(SM8150_RPMH_ACTIVE, kXoAddr, 0x77u, true) ==
              SM8150_CLOCK_RPMH_OK,
          "sync active RPMh vote failed");
    check(env.delay_calls == 1 && env.last_delay_us == 1u,
          "sync active vote must poll with 1us delay once");
    check(*rword(&env, 0xd00u + 0x30u) == 0x10108u,
          "active TCS CMD_MSGID must have LEN|WRITE|RESP_REQ");
    check(*rword(&env, 0xd00u + 0x34u) == kXoAddr,
          "active TCS CMD_ADDR wrong");
    check(*rword(&env, 0xd00u + 0x38u) == 0x77u,
          "active TCS CMD_DATA wrong");
    check(*rword(&env, 0xd00u + 0x14u) == 0x1010000u,
          "TCS trigger must leave AMC ENABLE|TRIGGER");
    check(*rword(&env, 0xd00u + 0x1cu) == 0u,
          "completed active TCS must clear CMD_ENABLE");
    check(*rword(&env, 0xd00u + 0x08u) == 1u,
          "completed active TCS must write IRQ_CLEAR bit");
    *rword(&env, 0xd00u + 0x04u) = 0u; /* emulate hardware IRQ status clear */

    /* Asynchronous active vote returns after trigger without polling. */
    env.delay_calls = 0;
    check(sm8150_rpmh_vote(SM8150_RPMH_ACTIVE, 0x123456u, 0x88u, false) ==
              SM8150_CLOCK_RPMH_OK,
          "async active RPMh vote failed");
    check(env.delay_calls == 0,
          "async active vote must not poll for completion");
    check(*rword(&env, 0xd00u + 0x30u) == 0x10008u,
          "async active CMD_MSGID must not set RESP_REQ");
    check(*rword(&env, 0xd00u + 0x34u) == 0x123456u &&
              *rword(&env, 0xd00u + 0x38u) == 0x88u,
          "async active command fields wrong");
    check(*rword(&env, 0xd00u + 0x1cu) == 1u,
          "async active TCS must stay enabled until completion");

    /* Same in-flight address conflicts -> busy (portable maps to TRANSPORT). */
    check(sm8150_rpmh_vote(SM8150_RPMH_ACTIVE, 0x123456u, 0x99u, false) ==
              SM8150_CLOCK_RPMH_ERR_TRANSPORT,
          "in-flight address conflict must fail as busy");
    check(*rword(&env, 0xfa0u + 0x1cu) == 0u,
          "conflicting active vote must not touch the second TCS");

    /* Different address uses second active TCS. */
    check(sm8150_rpmh_vote(SM8150_RPMH_ACTIVE, 0x123457u, 0xaau, false) ==
              SM8150_CLOCK_RPMH_OK,
          "second active TCS send failed");
    check(*rword(&env, 0xfa0u + 0x34u) == 0x123457u &&
              *rword(&env, 0xfa0u + 0x1cu) == 1u,
          "second active TCS command/register wrong");

    /* Both active TCSes in flight -> busy. */
    cmd.addr = 0x123458u;
    cmd.data = 0xbbu;
    check(env.backend.rpmh_send(env.backend.ctx, SM8150_RPMH_ACTIVE, &cmd,
                                1u, false) == SM8150_RPMH_BACKEND_ERR_BUSY,
          "all active TCSes in flight must report busy");
    env_free(&env);
}

static void test_delay_failure_and_v3(void)
{
    struct clock_env env;
    struct sm8150_rpmh_cmd cmd;

    env_alloc(&env, 2u, 8u, 16u);
    check(env_bind_and_init_portable(&env) == SM8150_CLOCK_RPMH_OK,
          "bind+init failed");
    env.delay_fail_at = 1;
    check(sm8150_rpmh_vote(SM8150_RPMH_ACTIVE, kXoAddr, 0x11u, true) ==
              SM8150_CLOCK_RPMH_ERR_TRANSPORT,
          "delay failure during completion poll must propagate");
    check(env.delay_calls == 1,
          "delay failure must stop completion poll immediately");
    env_free(&env);

    env_alloc(&env, 3u, 8u, 16u);
    check(env_bind_and_init_portable(&env) == SM8150_CLOCK_RPMH_OK,
          "v3.0 bind+init failed");
    cmd.addr = kXoAddr;
    cmd.data = 0x33u;
    check(env.backend.rpmh_send(env.backend.ctx, SM8150_RPMH_ACTIVE, &cmd,
                                1u, false) == SM8150_RPMH_BACKEND_OK,
          "v3.0 active send failed");
    check(*rword(&env, 0xd00u + 0x34u) == 0x10008u &&
              *rword(&env, 0xd00u + 0x38u) == kXoAddr &&
              *rword(&env, 0xd00u + 0x3cu) == 0x33u,
          "v3.0 command register offsets wrong");
    check(*rword(&env, 0xd00u + 0x2cu) == 1u &&
              *rword(&env, 0xd00u + 0x24u) == 0x1010000u,
          "v3.0 CMD_ENABLE/CONTROL offsets wrong");
    env_free(&env);
}

static void test_sleep_wake_slots(void)
{
    struct clock_env env;
    struct sm8150_rpmh_cmd cmd;
    uint32_t index;
    uint32_t tcs2 = SM8150_RPMH_RSC_TCS_OFFSET +
                    2u * SM8150_RPMH_RSC_TCS_STRIDE;
    uint32_t tcs3 = SM8150_RPMH_RSC_TCS_OFFSET +
                    3u * SM8150_RPMH_RSC_TCS_STRIDE;
    uint32_t tcs5 = SM8150_RPMH_RSC_TCS_OFFSET +
                    5u * SM8150_RPMH_RSC_TCS_STRIDE;

    env_alloc(&env, 2u, 8u, 2u);
    check(env_bind_and_init_portable(&env) == SM8150_CLOCK_RPMH_OK,
          "ncpt=2 bind+init failed");

    /* Sleep group offset = active(2), ncpt=2 => slots in tcs 2,3,4. */
    cmd.addr = 0x111u;
    cmd.data = 0x1u;
    check(env.backend.rpmh_send(env.backend.ctx, SM8150_RPMH_SLEEP, &cmd,
                                1u, false) == SM8150_RPMH_BACKEND_OK,
          "sleep send failed");
    check(*rword(&env, tcs2 + 0x30u) == 0x10008u &&
              *rword(&env, tcs2 + 0x34u) == 0x111u &&
              *rword(&env, tcs2 + 0x38u) == 0x1u,
          "sleep command placement/msgid wrong");
    check(*rword(&env, tcs2 + 0x1cu) == 1u,
          "sleep CMD_ENABLE bit0 not set");
    check(*rword(&env, tcs2 + 0x14u) == 0u,
          "sleep TCS must not be triggered by AP");

    /* Same address reuses its slot and updates data in place. */
    cmd.data = 0x2u;
    check(env.backend.rpmh_send(env.backend.ctx, SM8150_RPMH_SLEEP, &cmd,
                                1u, false) == SM8150_RPMH_BACKEND_OK,
          "sleep reuse send failed");
    check(*rword(&env, tcs2 + 0x38u) == 0x2u &&
              *rword(&env, tcs2 + 0x1cu) == 1u,
          "sleep same-address reuse must update slot 0 only");

    /* New address takes the next command slot (cmd_id 1). */
    cmd.addr = 0x222u;
    cmd.data = 0x3u;
    check(env.backend.rpmh_send(env.backend.ctx, SM8150_RPMH_SLEEP, &cmd,
                                1u, false) == SM8150_RPMH_BACKEND_OK,
          "sleep second slot send failed");
    check(*rword(&env, tcs2 + 0x30u + 20u) == 0x10008u &&
              *rword(&env, tcs2 + 0x34u + 20u) == 0x222u &&
              *rword(&env, tcs2 + 0x38u + 20u) == 0x3u &&
              *rword(&env, tcs2 + 0x1cu) == 3u,
          "sleep second command slot placement wrong");

    /* Third slot spills to tcs3 cmd0. */
    cmd.addr = 0x333u;
    check(env.backend.rpmh_send(env.backend.ctx, SM8150_RPMH_SLEEP, &cmd,
                                1u, false) == SM8150_RPMH_BACKEND_OK,
          "sleep third slot send failed");
    check(*rword(&env, tcs3 + 0x34u) == 0x333u &&
              *rword(&env, tcs3 + 0x1cu) == 1u,
          "sleep third slot must move to next TCS command 0");

    /* Fill remaining 3 slots, then one more must fail with NO_SPACE. */
    for (index = 0u; index < 3u; index++) {
        cmd.addr = 0x400u + index;
        check(env.backend.rpmh_send(env.backend.ctx, SM8150_RPMH_SLEEP, &cmd,
                                    1u, false) == SM8150_RPMH_BACKEND_OK,
              "sleep fill failed");
    }
    cmd.addr = 0x500u;
    check(env.backend.rpmh_send(env.backend.ctx, SM8150_RPMH_SLEEP, &cmd,
                                1u, false) == SM8150_RPMH_BACKEND_ERR_NO_SPACE,
          "sleep TCS slot exhaustion must report NO_SPACE");

    /* Wake group offset = active(2)+sleep(3) = 5; wait flag sets RESP_REQ. */
    cmd.addr = 0x666u;
    cmd.data = 0x4u;
    check(env.backend.rpmh_send(env.backend.ctx, SM8150_RPMH_WAKE, &cmd,
                                1u, true) == SM8150_RPMH_BACKEND_OK,
          "wake send failed");
    check(*rword(&env, tcs5 + 0x30u) == 0x10108u &&
              *rword(&env, tcs5 + 0x34u) == 0x666u &&
              *rword(&env, tcs5 + 0x38u) == 0x4u &&
              *rword(&env, tcs5 + 0x1cu) == 1u &&
              *rword(&env, tcs5 + 0x14u) == 0u,
          "wake TCS placement/msgid/trigger wrong");

    /* Argument validation. */
    cmd.addr = 0x777u;
    check(env.backend.rpmh_send(env.backend.ctx, SM8150_RPMH_SLEEP, &cmd,
                                3u, false) ==
              SM8150_RPMH_BACKEND_ERR_INVALID_ARGUMENT,
          "count above ncpt must be rejected");
    cmd.addr = 0u;
    check(env.backend.rpmh_send(env.backend.ctx, SM8150_RPMH_ACTIVE, &cmd,
                                1u, false) ==
              SM8150_RPMH_BACKEND_ERR_INVALID_ARGUMENT,
          "zero command address must be rejected");
    check(env.backend.rpmh_send(env.backend.ctx, (enum sm8150_rpmh_state)7,
                                &cmd, 1u, false) ==
              SM8150_RPMH_BACKEND_ERR_INVALID_ARGUMENT,
          "unknown RPMh state must be rejected");
    env_free(&env);
}

static void test_portable_clock_gcc_and_cxo(void)
{
    struct clock_env env;
    uint32_t tcs2 = SM8150_RPMH_RSC_TCS_OFFSET +
                    2u * SM8150_RPMH_RSC_TCS_STRIDE;
    uint32_t tcs5 = SM8150_RPMH_RSC_TCS_OFFSET +
                    5u * SM8150_RPMH_RSC_TCS_STRIDE;

    env_alloc(&env, 2u, 8u, 16u);
    check(env_bind_and_init_portable(&env) == SM8150_CLOCK_RPMH_OK,
          "bind+init failed");
    check(sm8150_clock_enable(SM8150_CLOCK_GCC_CPUSS_DVM_BUS) ==
              SM8150_CLOCK_RPMH_OK,
          "GCC CPUSS DVM clock enable failed");
    check(env.gcc[0x48190u / 4u] == 1u,
          "GCC enable write did not reach 0x48190");

    /* CXO enable votes sleep/wake/active through the real RSC backend. */
    env.auto_complete = true;
    env.auto_tcs_id = 0u;
    env.auto_irq_status_offset = SM8150_RPMH_RSC_TCS_OFFSET +
                                 SM8150_RPMH_RSC_IRQ_STATUS_OFFSET;
    check(sm8150_clock_enable(SM8150_CLOCK_RPMH_CXO) ==
              SM8150_CLOCK_RPMH_OK,
          "RPMh CXO enable failed");
    check(env.delay_calls == 1,
          "CXO active vote must wait with one completion poll delay");
    check(*rword(&env, tcs2 + 0x34u) == kXoAddr &&
              *rword(&env, tcs2 + 0x38u) == SM8150_RPMH_CXO_ON_VALUE,
          "CXO sleep vote command wrong");
    check(*rword(&env, tcs5 + 0x34u) == kXoAddr &&
              *rword(&env, tcs5 + 0x38u) == SM8150_RPMH_CXO_ON_VALUE,
          "CXO wake vote command wrong");
    check(*rword(&env, 0xd00u + 0x34u) == kXoAddr &&
              *rword(&env, 0xd00u + 0x38u) == SM8150_RPMH_CXO_ON_VALUE &&
              *rword(&env, 0xd00u + 0x30u) == 0x10108u,
          "CXO active vote command/msgid wrong");
    env_free(&env);
}

int main(void)
{
    test_bind_validation();
    test_mmio_bounds();
    test_active_sync_async_busy();
    test_delay_failure_and_v3();
    test_sleep_wake_slots();
    test_portable_clock_gcc_and_cxo();
    if (failures != 0) {
        fprintf(stderr, "sm8150_clock_rpmh_backend_host: %d failure(s)\n",
                failures);
        return 1;
    }
    printf("sm8150_clock_rpmh_backend_host: all checks passed\n");
    return 0;
}
