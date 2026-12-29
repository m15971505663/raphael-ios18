/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for the T-M1-24 SPMI PMIC arbiter backend and platform binding.
 *
 * These checks catch: wrong arbiter version/APID/owner/channel offset math
 * (v5 vs v7), missing write-owner enforcement, wrong SPMI command encoding,
 * missing RDATA/WDATA byte packing, missing status DONE/error bit handling,
 * wrong timeout count/delay propagation, updates to caller output on failure,
 * and platform backend read/write/delay/trigger wiring to the portable core.
 */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "sm8150_platform.h"
#include "sm8150_platform_backend.h"

static int failures;

static void check(int condition, const char *defect)
{
    if (!condition) {
        fprintf(stderr, "FAIL: %s\n", defect);
        failures++;
    }
}

struct spmi_env {
    volatile uint32_t *core;
    volatile uint32_t *chnls;
    volatile uint32_t *obsrvr;
    volatile uint32_t *cnfg;
    uint32_t core_size;
    uint32_t chnls_size;
    uint32_t obsrvr_size;
    uint32_t cnfg_size;
    struct sm8150_spmi_arb_state state;
    int delay_calls;
    uint32_t last_delay_us;
    int delay_fail_at;
    volatile uint32_t *auto_base;
    uint32_t auto_offset;
    bool auto_done_once;
};

static void env_init(struct spmi_env *env)
{
    memset(env, 0, sizeof *env);
    env->core_size = SM8150_SPMI_ARB_CORE_SIZE;
    env->chnls_size = SM8150_SPMI_ARB_CHNLS_SIZE;
    env->obsrvr_size = SM8150_SPMI_ARB_OBSRVR_SIZE;
    env->cnfg_size = SM8150_SPMI_ARB_CNFG_SIZE;
    env->core = (volatile uint32_t *)calloc(env->core_size, 1u);
    env->chnls = (volatile uint32_t *)calloc(env->chnls_size, 1u);
    env->obsrvr = (volatile uint32_t *)calloc(env->obsrvr_size, 1u);
    env->cnfg = (volatile uint32_t *)calloc(env->cnfg_size, 1u);
}

static void env_free(struct spmi_env *env)
{
    free((void *)env->core);
    free((void *)env->chnls);
    free((void *)env->obsrvr);
    free((void *)env->cnfg);
}

static uint32_t *word(volatile uint32_t *base, uint32_t offset)
{
    return (uint32_t *)&base[offset / 4u];
}

static int env_delay(void *ctx, uint32_t microseconds)
{
    struct spmi_env *env = (struct spmi_env *)ctx;

    env->delay_calls++;
    env->last_delay_us = microseconds;
    if (env->delay_fail_at > 0 && env->delay_calls == env->delay_fail_at) {
        return -1;
    }
    if (env->auto_done_once && env->auto_base != NULL) {
        *word(env->auto_base, env->auto_offset +
                               SM8150_SPMI_ARB_STATUS_OFFSET) |=
            SM8150_SPMI_ARB_STATUS_DONE;
        env->auto_done_once = false;
    }
    return 0;
}

static struct sm8150_spmi_arb_hw env_hw(struct spmi_env *env)
{
    struct sm8150_spmi_arb_hw hw;

    memset(&hw, 0, sizeof hw);
    hw.core = env->core;
    hw.chnls = env->chnls;
    hw.obsrvr = env->obsrvr;
    hw.cnfg = env->cnfg;
    hw.core_size = env->core_size;
    hw.chnls_size = env->chnls_size;
    hw.obsrvr_size = env->obsrvr_size;
    hw.cnfg_size = env->cnfg_size;
    hw.ee = 0u;
    hw.delay_us = env_delay;
    hw.delay_ctx = env;
    return hw;
}

static void set_apid_v5(struct spmi_env *env, uint32_t apid, uint32_t ppid,
                        uint32_t owner)
{
    *word(env->core, 0x0900u + 4u * apid) = ppid << 8;
    *word(env->cnfg, 0x0700u + 4u * apid) = owner;
}

static void setup_v5(struct spmi_env *env)
{
    struct sm8150_spmi_arb_hw hw;
    enum sm8150_spmi_arb_status status;

    env_init(env);
    *word(env->core, SM8150_SPMI_ARB_VERSION_OFFSET) = 0x50000000u;
    *word(env->core, SM8150_SPMI_ARB_FEATURES_OFFSET) = 3u;
    set_apid_v5(env, 0u, 0x008u, 0u); /* PON PPID (sid 0, addr>>8 = 0x08) */
    set_apid_v5(env, 1u, 0x060u, 0u); /* RTC PPID (sid 0, addr>>8 = 0x60) */
    set_apid_v5(env, 2u, 0x010u, 1u); /* other-EE owned PPID */
    hw = env_hw(env);
    status = sm8150_spmi_arb_init(&env->state, &hw);
    check(status == SM8150_SPMI_ARB_OK, "v5 arbiter init failed");
}

static void test_init_validation(void)
{
    struct spmi_env env;
    struct sm8150_spmi_arb_hw hw;
    struct sm8150_spmi_arb_state state;

    env_init(&env);
    *word(env.core, SM8150_SPMI_ARB_VERSION_OFFSET) = 0x40000000u;
    hw = env_hw(&env);
    check(sm8150_spmi_arb_init(&state, &hw) ==
              SM8150_SPMI_ARB_ERR_UNSUPPORTED,
          "arbiter v3 must be rejected as unsupported");
    *word(env.core, SM8150_SPMI_ARB_VERSION_OFFSET) = 0x50000000u;
    *word(env.core, SM8150_SPMI_ARB_FEATURES_OFFSET) = 0u;
    check(sm8150_spmi_arb_init(&state, &hw) == SM8150_SPMI_ARB_ERR_CONFIG,
          "zero APID count must be rejected");
    *word(env.core, SM8150_SPMI_ARB_FEATURES_OFFSET) = 513u;
    check(sm8150_spmi_arb_init(&state, &hw) == SM8150_SPMI_ARB_ERR_CONFIG,
          "APID count above 512 for v5 must be rejected");
    hw.ee = 6u;
    check(sm8150_spmi_arb_init(&state, &hw) ==
              SM8150_SPMI_ARB_ERR_INVALID_ARGUMENT,
          "EE above 5 must be rejected");
    hw = env_hw(&env);
    hw.core_size = SM8150_SPMI_ARB_CORE_SIZE - 4u;
    check(sm8150_spmi_arb_init(&state, &hw) ==
              SM8150_SPMI_ARB_ERR_INVALID_ARGUMENT,
          "undersized core window must be rejected");
    hw = env_hw(&env);
    hw.delay_us = NULL;
    check(sm8150_spmi_arb_init(&state, &hw) ==
              SM8150_SPMI_ARB_ERR_INVALID_ARGUMENT,
          "missing delay callback must be rejected");
    check(state.initialized == 0u,
          "failed init must leave state uninitialized");
    check(sm8150_spmi_arb_init(NULL, &hw) ==
              SM8150_SPMI_ARB_ERR_INVALID_ARGUMENT,
          "NULL state must be rejected");
    env_free(&env);
}

static void test_v5_read_write(void)
{
    struct spmi_env env;
    uint8_t buf[8];
    uint8_t expected_read[8] = { 0x11u, 0x22u, 0x33u, 0x44u,
                                 0x55u, 0x66u, 0x77u, 0x88u };
    const uint8_t write_data[8] = { 0x01u, 0x02u, 0x03u, 0x04u,
                                    0x05u, 0x06u, 0x07u, 0x08u };
    uint8_t denied[2] = { 0xa5u, 0xa5u };
    uint32_t expected_cmd;

    setup_v5(&env);
    /* Read with polling: status becomes DONE after first 1us delay. */
    *word(env.obsrvr, 0x18u) = 0x44332211u;
    *word(env.obsrvr, 0x1cu) = 0x88776655u;
    env.auto_base = env.obsrvr;
    env.auto_offset = 0u;
    env.auto_done_once = true;
    memset(buf, 0, sizeof buf);
    check(sm8150_spmi_arb_read(&env.state,
                               (uint8_t)PLATFORM_SPMI_CMD_EXT_READL, 0u,
                               0x0801u, buf, 6u) == SM8150_SPMI_ARB_OK,
          "v5 6-byte read failed");
    expected_cmd = (SM8150_SPMI_ARB_OP_EXT_READL << 27) |
                   ((0x01u) << 4) | 5u;
    check(*word(env.obsrvr, 0x00u) == expected_cmd,
          "v5 read command encoding wrong");
    check(memcmp(buf, expected_read, 6u) == 0,
          "v5 read byte unpacking wrong");
    check(env.delay_calls == 1 && env.last_delay_us == 1u,
          "status poll must delay 1 us once before DONE");

    /* Read immediate DONE path and 4-byte boundary. */
    env.auto_done_once = false;
    env.delay_calls = 0;
    *word(env.obsrvr, SM8150_SPMI_ARB_STATUS_OFFSET) =
        SM8150_SPMI_ARB_STATUS_DONE;
    *word(env.obsrvr, 0x00u) = 0u;
    memset(buf, 0, sizeof buf);
    check(sm8150_spmi_arb_read(&env.state,
                               (uint8_t)PLATFORM_SPMI_CMD_EXT_READL, 0u,
                               0x0801u, buf, 4u) == SM8150_SPMI_ARB_OK,
          "v5 4-byte read failed");
    check(memcmp(buf, expected_read, 4u) == 0,
          "v5 4-byte read unpacking wrong");
    check(env.delay_calls == 0,
          "immediate DONE must not delay");

    /* Write 6 bytes to apid0 (offset 0). */
    *word(env.chnls, SM8150_SPMI_ARB_STATUS_OFFSET) =
        SM8150_SPMI_ARB_STATUS_DONE;
    check(sm8150_spmi_arb_write(&env.state,
                                (uint8_t)PLATFORM_SPMI_CMD_EXT_WRITEL, 0u,
                                0x0801u, write_data, 6u) ==
              SM8150_SPMI_ARB_OK,
          "v5 6-byte write failed");
    expected_cmd = (SM8150_SPMI_ARB_OP_EXT_WRITEL << 27) |
                   ((0x01u) << 4) | 5u;
    check(*word(env.chnls, 0x00u) == expected_cmd,
          "v5 write command encoding wrong");
    check(*word(env.chnls, 0x10u) == 0x04030201u,
          "v5 WDATA0 byte packing wrong");
    check(*word(env.chnls, 0x14u) == 0x0605u,
          "v5 WDATA1 byte packing wrong");

    /* RTC address (PPID 0x060 -> apid1): read offset 0x80. */
    env.auto_done_once = false;
    *word(env.obsrvr, 0x80u + 0x08u) = SM8150_SPMI_ARB_STATUS_DONE;
    *word(env.obsrvr, 0x80u + 0x18u) = 0x00000080u;
    memset(buf, 0, sizeof buf);
    check(sm8150_spmi_arb_read(&env.state,
                               (uint8_t)PLATFORM_SPMI_CMD_EXT_READL, 0u,
                               0x6046u, buf, 1u) == SM8150_SPMI_ARB_OK,
          "v5 RTC read failed");
    check(buf[0] == 0x80u, "v5 RTC read byte wrong");
    check(*word(env.obsrvr, 0x80u) ==
              ((SM8150_SPMI_ARB_OP_EXT_READL << 27) | (0x46u << 4)),
          "v5 RTC read command/offset wrong");

    /* Other-EE owned PPID: write denied without touching chnls. */
    *word(env.chnls, 0x08u) = SM8150_SPMI_ARB_STATUS_DONE;
    *word(env.chnls, 0x00u) = 0xdeadbeefu;
    check(sm8150_spmi_arb_write(&env.state,
                                (uint8_t)PLATFORM_SPMI_CMD_EXT_WRITEL, 0u,
                                0x1000u, denied, 2u) ==
              SM8150_SPMI_ARB_ERR_NOT_ALLOWED,
          "write to other-EE APID must be rejected");
    check(*word(env.chnls, 0x00u) == 0xdeadbeefu,
          "denied write must not touch chnls command register");

    /* Unknown PPID and invalid arguments. */
    check(sm8150_spmi_arb_read(&env.state,
                               (uint8_t)PLATFORM_SPMI_CMD_EXT_READL, 0u,
                               0x0900u, buf, 1u) == SM8150_SPMI_ARB_ERR_NO_ENTRY,
          "unknown PPID must fail with NO_ENTRY");
    check(sm8150_spmi_arb_read(&env.state,
                               (uint8_t)PLATFORM_SPMI_CMD_EXT_READL, 0u,
                               0x0801u, NULL, 1u) ==
              SM8150_SPMI_ARB_ERR_INVALID_ARGUMENT,
          "NULL read buffer must be rejected");
    check(sm8150_spmi_arb_read(&env.state,
                               (uint8_t)PLATFORM_SPMI_CMD_EXT_READL, 0u,
                               0x0801u, buf, 9u) ==
              SM8150_SPMI_ARB_ERR_INVALID_ARGUMENT,
          "read len > 8 must be rejected");
    check(sm8150_spmi_arb_read(&env.state, 0x30u, 0u, 0x0801u, buf, 1u) ==
              SM8150_SPMI_ARB_ERR_INVALID_ARGUMENT,
          "write opcode passed to read must be rejected");
    env_free(&env);
}

static void test_status_polling_and_errors(void)
{
    struct spmi_env env;
    uint8_t buf[2];
    struct sm8150_spmi_arb_state tampered;

    setup_v5(&env);
    memset(buf, 0xa5, sizeof buf);
    /* Timeout after exactly 1000 x 1us polls; buffer untouched. */
    check(sm8150_spmi_arb_read(&env.state,
                               (uint8_t)PLATFORM_SPMI_CMD_EXT_READL, 0u,
                               0x0801u, buf, 2u) ==
              SM8150_SPMI_ARB_ERR_TIMEOUT,
          "stuck status must time out");
    check(env.delay_calls == (int)SM8150_SPMI_ARB_TIMEOUT_US,
          "timeout poll must run exactly 1000 x 1us iterations");
    check(buf[0] == 0xa5u && buf[1] == 0xa5u,
          "failed read must not modify buffer");

    /* Delay callback failure propagates immediately. */
    env.delay_calls = 0;
    env.delay_fail_at = 2;
    check(sm8150_spmi_arb_read(&env.state,
                               (uint8_t)PLATFORM_SPMI_CMD_EXT_READL, 0u,
                               0x0801u, buf, 2u) == SM8150_SPMI_ARB_ERR_DELAY,
          "delay failure must propagate");
    check(env.delay_calls == 2,
          "delay failure must stop polling immediately");

    /* Status error bits with DONE. */
    env.delay_fail_at = 0;
    env.delay_calls = 0;
    *word(env.obsrvr, SM8150_SPMI_ARB_STATUS_OFFSET) =
        SM8150_SPMI_ARB_STATUS_DONE | SM8150_SPMI_ARB_STATUS_DENIED;
    check(sm8150_spmi_arb_read(&env.state,
                               (uint8_t)PLATFORM_SPMI_CMD_EXT_READL, 0u,
                               0x0801u, buf, 2u) ==
              SM8150_SPMI_ARB_ERR_NOT_ALLOWED,
          "DENIED status must map to NOT_ALLOWED");
    *word(env.obsrvr, SM8150_SPMI_ARB_STATUS_OFFSET) =
        SM8150_SPMI_ARB_STATUS_DONE | SM8150_SPMI_ARB_STATUS_FAILURE;
    check(sm8150_spmi_arb_read(&env.state,
                               (uint8_t)PLATFORM_SPMI_CMD_EXT_READL, 0u,
                               0x0801u, buf, 2u) ==
              SM8150_SPMI_ARB_ERR_TRANSPORT,
          "FAILURE status must map to TRANSPORT");
    *word(env.obsrvr, SM8150_SPMI_ARB_STATUS_OFFSET) =
        SM8150_SPMI_ARB_STATUS_DONE | SM8150_SPMI_ARB_STATUS_DROPPED;
    check(sm8150_spmi_arb_read(&env.state,
                               (uint8_t)PLATFORM_SPMI_CMD_EXT_READL, 0u,
                               0x0801u, buf, 2u) ==
              SM8150_SPMI_ARB_ERR_TRANSPORT,
          "DROPPED status must map to TRANSPORT");

    /* Bounds check on a corrupted/short window state. */
    tampered = env.state;
    tampered.obsrvr_size = 0x10u;
    check(sm8150_spmi_arb_read(&tampered,
                               (uint8_t)PLATFORM_SPMI_CMD_EXT_READL, 0u,
                               0x0801u, buf, 2u) == SM8150_SPMI_ARB_ERR_BOUNDS,
          "channel beyond mapped obsrvr window must fail with BOUNDS");
    env_free(&env);
}

static void test_duplicate_apid_and_bounds(void)
{
    struct spmi_env env;
    struct sm8150_spmi_arb_hw hw;
    uint8_t buf[1];
    uint8_t value = 0x5au;

    env_init(&env);
    *word(env.core, SM8150_SPMI_ARB_VERSION_OFFSET) = 0x50000000u;
    *word(env.core, SM8150_SPMI_ARB_FEATURES_OFFSET) = 2u;
    /* Same PPID mapped twice: apid0 owned by EE1, apid1 owned by EE0. */
    set_apid_v5(&env, 0u, 0x008u, 1u);
    set_apid_v5(&env, 1u, 0x008u, 0u);
    hw = env_hw(&env);
    check(sm8150_spmi_arb_init(&env.state, &hw) == SM8150_SPMI_ARB_OK,
          "v5 arbiter init with duplicate APIDs failed");
    *word(env.obsrvr, 0x80u + 0x08u) = SM8150_SPMI_ARB_STATUS_DONE;
    *word(env.obsrvr, 0x80u + 0x18u) = 0x33u;
    check(sm8150_spmi_arb_read(&env.state,
                               (uint8_t)PLATFORM_SPMI_CMD_EXT_READL, 0u,
                               0x0801u, buf, 1u) == SM8150_SPMI_ARB_OK,
          "read via EE-owned duplicate APID failed");
    check(buf[0] == 0x33u, "duplicate APID read data wrong");
    check(*word(env.obsrvr, 0x80u) ==
              ((SM8150_SPMI_ARB_OP_EXT_READL << 27) | (0x01u << 4)),
          "duplicate APID lookup must select EE-owned apid1 offset 0x80");
    *word(env.chnls, 0x10000u + 0x08u) = SM8150_SPMI_ARB_STATUS_DONE;
    check(sm8150_spmi_arb_write(&env.state,
                                (uint8_t)PLATFORM_SPMI_CMD_EXT_WRITEL, 0u,
                                0x0801u, &value, 1u) == SM8150_SPMI_ARB_OK,
          "write via EE-owned duplicate APID failed");
    check(*word(env.chnls, 0x10000u) ==
              ((SM8150_SPMI_ARB_OP_EXT_WRITEL << 27) | (0x01u << 4)),
          "write must use 0x10000*apid channel offset");
    check(*word(env.chnls, 0x10000u + 0x10u) == 0x5au,
          "WDATA0 packing wrong");
    env_free(&env);

    env_init(&env);
    *word(env.core, SM8150_SPMI_ARB_VERSION_OFFSET) = 0x70000000u;
    hw = env_hw(&env);
    check(sm8150_spmi_arb_init(&env.state, &hw) ==
              SM8150_SPMI_ARB_ERR_UNSUPPORTED,
          "v7 arbiter must be rejected because its map does not fit the window");
    env_free(&env);
}

struct trigger_state {
    int calls;
    bool last_poweroff;
};

static int mock_trigger(void *ctx, bool poweroff)
{
    struct trigger_state *state = (struct trigger_state *)ctx;

    state->calls++;
    state->last_poweroff = poweroff;
    return 0;
}

static void test_platform_binding_and_reboot(void)
{
    struct spmi_env env;
    struct sm8150_platform_backend binding;
    struct trigger_state trigger;
    uint32_t rtc_control;

    /* Extra APIDs for PON spare/control are resolved via PPID 0x008/0x060. */
    setup_v5(&env);
    /* PON rev2 read returns 2; RTC ctrl read returns 0x80 (enable set). */
    *word(env.obsrvr, 0x18u) = 2u;
    *word(env.obsrvr, 0x08u) = SM8150_SPMI_ARB_STATUS_DONE;
    *word(env.obsrvr, 0x80u + 0x18u) = 0x00000080u;
    *word(env.obsrvr, 0x80u + 0x08u) = SM8150_SPMI_ARB_STATUS_DONE;
    *word(env.chnls, 0x08u) = SM8150_SPMI_ARB_STATUS_DONE;

    memset(&trigger, 0, sizeof trigger);
    check(sm8150_platform_backend_init(&binding, &env.state, mock_trigger,
                                       &trigger) == 0,
          "platform backend bind failed");
    check(binding.backend.read != NULL && binding.backend.write != NULL &&
              binding.backend.delay_us != NULL &&
              binding.backend.trigger != NULL,
          "platform backend callbacks not filled");
    check(platform_init(&binding.backend) == PLATFORM_OK,
          "platform_init through SPMI backend failed");
    check(*word(env.obsrvr, 0x00u) ==
              ((SM8150_SPMI_ARB_OP_EXT_READL << 27) | (0x01u << 4)),
          "platform_init did not read PON_REV2 via correct SPMI command");
    check(*word(env.obsrvr, 0x80u) ==
              ((SM8150_SPMI_ARB_OP_EXT_READL << 27) | (0x46u << 4)),
          "platform_init did not read RTC ctrl via correct SPMI command");

    /* Trigger callback path through platform_reboot("bootloader"). */
    rtc_control = *word(env.obsrvr, 0x80u);
    (void)rtc_control;
    check(platform_reboot("bootloader") == PLATFORM_OK,
          "platform_reboot bootloader through SPMI backend failed");
    check(trigger.calls == 1 && trigger.last_poweroff == false,
          "platform trigger callback binding wrong for hard reset");
    check(*word(env.chnls, 0x00u) != 0u,
          "platform reboot must write PON registers via chnls channel");

    /* Delay range uses the pinned upper bound. */
    env.delay_calls = 0;
    env.last_delay_us = 0u;
    check(binding.backend.delay_us(binding.backend.ctx, 100u, 1000u) == 0,
          "platform backend delay failed");
    check(env.delay_calls == 1 && env.last_delay_us == 1000u,
          "platform backend delay must use max bound usleep_range");
    check(binding.backend.delay_us(binding.backend.ctx, 1000u, 100u) != 0,
          "inverted delay range must be rejected");
    check(binding.backend.delay_us(NULL, 0u, 0u) != 0,
          "NULL ctx delay must be rejected");
    check(sm8150_platform_backend_init(NULL, &env.state, NULL, NULL) != 0,
          "NULL binding must be rejected");
    check(sm8150_platform_backend_init(&binding, NULL, NULL, NULL) != 0,
          "NULL SPMI state must be rejected");
    env_free(&env);
}

int main(void)
{
    test_init_validation();
    test_v5_read_write();
    test_status_polling_and_errors();
    test_duplicate_apid_and_bounds();
    test_platform_binding_and_reboot();
    if (failures != 0) {
        fprintf(stderr, "sm8150_platform_backend_host: %d failure(s)\n",
                failures);
        return 1;
    }
    printf("sm8150_platform_backend_host: all checks passed\n");
    return 0;
}
