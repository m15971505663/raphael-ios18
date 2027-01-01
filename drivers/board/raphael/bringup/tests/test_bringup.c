/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for the T-M1-24 raphael bring-up glue.
 *
 * These checks catch: missing/incomplete boot_args validation (revision,
 * version, window overflow/bounds, ADT range, command line NUL), map request
 * drift from board facts, wrong bring-up ordering (clock -> platform -> CPU
 * -> CPUSS clocks), swallowed backend failures, missing platform trigger
 * binding, missing CPU/clock/RPMh register programming, and log/ready state
 * corruption on failure.
 */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "raphael_bringup.h"
#include "raphael_early_stage.h"
#include "raphael_kernel_log.h"
#include "sm8150_clock_rpmh.h"
#include "sm8150_clock_rpmh_backend.h"
#include "sm8150_platform_backend.h"
#include "sm8150_ram_guard.h"

static int failures;

static void check(int condition, const char *defect)
{
    if (!condition) {
        fprintf(stderr, "FAIL: %s\n", defect);
        failures++;
    }
}

static const uint32_t kXoAddr = 0x00031234u;

struct map_rec {
    uint64_t phys;
    uint64_t size;
    uint32_t *mem;
};

struct bringup_env {
    uint32_t *fb;
    uint32_t *gcc;
    uint32_t *rsc;
    uint8_t *cmd_db;
    uint32_t *spmi_core;
    uint32_t *spmi_chnls;
    uint32_t *spmi_obsrvr;
    uint32_t *spmi_cnfg;
    uint32_t *wdt;
    struct map_rec maps[16];
    uint32_t map_calls;
    uint32_t map_unexpected;
    int map_fail_at;
    int delay_calls;
    int psci_calls;
    uint32_t last_psci_fn;
    uint64_t version_result;
    int psci_transport_fail;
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

static uint32_t *w(uint32_t *base, uint32_t byte_offset)
{
    return &base[byte_offset / 4u];
}

static void build_cmd_db(uint8_t *buf, size_t cap, const char *id,
                         uint32_t addr)
{
    size_t id_len = strlen(id);
    size_t total = SM8150_RPMH_CMD_DB_HEADER_SIZE +
                   SM8150_RPMH_CMD_DB_ENTRY_HDR_SIZE;

    if (total > cap || id_len > SM8150_RPMH_CMD_DB_ID_LEN) {
        failures++;
        return;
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
}

static void env_alloc(struct bringup_env *env)
{
    memset(env, 0, sizeof *env);
    env->fb = (uint32_t *)calloc(RAPHAEL_EARLY_FB_FRAME_BYTES, 1u);
    env->gcc = (uint32_t *)calloc(SM8150_CLOCK_GCC_SIZE, 1u);
    env->rsc = (uint32_t *)calloc(SM8150_RPMH_RSC_DRV_WINDOW_SIZE, 1u);
    env->cmd_db = (uint8_t *)calloc(SM8150_RPMH_CMD_DB_SIZE, 1u);
    env->spmi_core = (uint32_t *)calloc(SM8150_SPMI_ARB_CORE_SIZE, 1u);
    env->spmi_chnls = (uint32_t *)calloc(SM8150_SPMI_ARB_CHNLS_SIZE, 1u);
    env->spmi_obsrvr = (uint32_t *)calloc(SM8150_SPMI_ARB_OBSRVR_SIZE, 1u);
    env->spmi_cnfg = (uint32_t *)calloc(SM8150_SPMI_ARB_CNFG_SIZE, 1u);
    env->wdt = (uint32_t *)calloc(SM8150_RAM_GUARD_WDT_WINDOW_SIZE, 1u);
    if (env->fb == NULL || env->gcc == NULL || env->rsc == NULL ||
        env->cmd_db == NULL || env->spmi_core == NULL ||
        env->spmi_chnls == NULL || env->spmi_obsrvr == NULL ||
        env->spmi_cnfg == NULL || env->wdt == NULL) {
        fprintf(stderr, "fixture allocation failed\n");
        failures++;
    }
}

static void env_free(struct bringup_env *env)
{
    free(env->fb);
    free(env->gcc);
    free(env->rsc);
    free(env->cmd_db);
    free(env->spmi_core);
    free(env->spmi_chnls);
    free(env->spmi_obsrvr);
    free(env->spmi_cnfg);
    free(env->wdt);
}

static void env_prepare_success(struct bringup_env *env)
{
    uint32_t index;

    env_alloc(env);
    *w(env->wdt, SM8150_RAM_GUARD_WDT_EN_OFFSET) =
        SM8150_RAM_GUARD_WDT_ENABLE;
    env->version_result = 0x00010000u; /* PSCI 1.0 */
    /* RSC v2.7, max_tcs 8 for drv-2, ncpt 16. */
    *w(env->rsc, SM8150_RPMH_RSC_VERSION_OFFSET) =
        (2u << SM8150_RPMH_RSC_MAJOR_VER_SHIFT) |
        (1u << SM8150_RPMH_RSC_MINOR_VER_SHIFT);
    *w(env->rsc, SM8150_RPMH_RSC_PRNT_CHLD_CONFIG_OFFSET) =
        (16u << SM8150_RPMH_RSC_NCPT_SHIFT) |
        (8u << (SM8150_RPMH_RSC_NUM_TCS_SHIFT *
                SM8150_RPMH_RSC_DRV_ID));
    build_cmd_db(env->cmd_db, SM8150_RPMH_CMD_DB_SIZE, "xo.lvl", kXoAddr);

    /* SPMI v5: APID0 PPID 0x008 (PON), APID1 PPID 0x060 (RTC). */
    *w(env->spmi_core, SM8150_SPMI_ARB_VERSION_OFFSET) =
        SM8150_SPMI_ARB_VERSION_V5_MIN;
    *w(env->spmi_core, SM8150_SPMI_ARB_FEATURES_OFFSET) = 3u;
    *w(env->spmi_core, 0x0900u + 0u) = 0x008u << 8;
    *w(env->spmi_core, 0x0900u + 4u) = 0x060u << 8;
    *w(env->spmi_core, 0x0900u + 8u) = 0x010u << 8;
    *w(env->spmi_cnfg, 0x0700u + 0u) = 0u;
    *w(env->spmi_cnfg, 0x0700u + 4u) = 0u;
    *w(env->spmi_cnfg, 0x0700u + 8u) = 1u;
    *w(env->spmi_obsrvr, 0x00u + SM8150_SPMI_ARB_STATUS_OFFSET) =
        SM8150_SPMI_ARB_STATUS_DONE;
    *w(env->spmi_obsrvr, 0x00u + SM8150_SPMI_ARB_RDATA0_OFFSET) = 2u;
    *w(env->spmi_obsrvr, 0x80u + SM8150_SPMI_ARB_STATUS_OFFSET) =
        SM8150_SPMI_ARB_STATUS_DONE;
    *w(env->spmi_obsrvr, 0x80u + SM8150_SPMI_ARB_RDATA0_OFFSET) = 0x80u;
    *w(env->spmi_chnls, 0x00u + SM8150_SPMI_ARB_STATUS_OFFSET) =
        SM8150_SPMI_ARB_STATUS_DONE;
    for (index = 0u; index < SM8150_CLOCK_GCC_SIZE / 4u; index++) {
        env->gcc[index] = 0u;
    }
}

static int fake_map(void *ctx, uint64_t phys, uint64_t size,
                    volatile uint32_t **out)
{
    struct bringup_env *env = (struct bringup_env *)ctx;
    static const struct {
        uint64_t phys;
        uint64_t size;
    } expected[] = {
        { RAPHAEL_EARLY_FB_BASE, RAPHAEL_EARLY_FB_FRAME_BYTES },
        { SM8150_CLOCK_GCC_BASE, SM8150_CLOCK_GCC_SIZE },
        { SM8150_RPMH_RSC_BASE + SM8150_RPMH_RSC_DRV_ID *
                                      SM8150_RPMH_RSC_DRV_STRIDE,
          SM8150_RPMH_RSC_DRV_WINDOW_SIZE },
        { SM8150_RPMH_CMD_DB_BASE, SM8150_RPMH_CMD_DB_SIZE },
        { SM8150_SPMI_ARB_CORE_BASE, SM8150_SPMI_ARB_CORE_SIZE },
        { SM8150_SPMI_ARB_CHNLS_BASE, SM8150_SPMI_ARB_CHNLS_SIZE },
        { SM8150_SPMI_ARB_OBSRVR_BASE, SM8150_SPMI_ARB_OBSRVR_SIZE },
        { SM8150_SPMI_ARB_CNFG_BASE, SM8150_SPMI_ARB_CNFG_SIZE },
        { SM8150_RAM_GUARD_WDT_BASE, SM8150_RAM_GUARD_WDT_WINDOW_SIZE },
    };
    uint32_t index;
    uint32_t *base = NULL;

    env->map_calls++;
    if (env->map_fail_at > 0 &&
        env->map_calls == (uint32_t)env->map_fail_at) {
        return 1;
    }
    for (index = 0u; index < sizeof expected / sizeof expected[0];
         index++) {
        if (expected[index].phys == phys &&
            expected[index].size == size) {
            break;
        }
    }
    if (index >= sizeof expected / sizeof expected[0]) {
        env->map_unexpected++;
        return 1;
    }
    switch (index) {
    case 0: base = env->fb; break;
    case 1: base = env->gcc; break;
    case 2: base = env->rsc; break;
    case 3: base = (uint32_t *)(void *)env->cmd_db; break;
    case 4: base = env->spmi_core; break;
    case 5: base = env->spmi_chnls; break;
    case 6: base = env->spmi_obsrvr; break;
    case 7: base = env->spmi_cnfg; break;
    case 8: base = env->wdt; break;
    default: break;
    }
    if (env->map_calls <= 16u) {
        env->maps[env->map_calls - 1u].phys = phys;
        env->maps[env->map_calls - 1u].size = size;
        env->maps[env->map_calls - 1u].mem = base;
    }
    *out = (volatile uint32_t *)base;
    return 0;
}

static int fake_delay(void *ctx, uint32_t microseconds)
{
    struct bringup_env *env = (struct bringup_env *)ctx;

    (void)microseconds;
    env->delay_calls++;
    return 0;
}

static int fake_psci(void *ctx, uint32_t function_id, uint64_t arg0,
                     uint64_t arg1, uint64_t arg2, uint64_t *result)
{
    struct bringup_env *env = (struct bringup_env *)ctx;

    env->psci_calls++;
    env->last_psci_fn = function_id;
    (void)arg0;
    (void)arg1;
    (void)arg2;
    if (env->psci_transport_fail) {
        return 1;
    }
    if (function_id == SM8150_PSCI_FN_VERSION) {
        *result = env->version_result;
    } else {
        *result = 0u;
    }
    return 0;
}

static struct raphael_bringup_ops make_ops(struct bringup_env *env)
{
    struct raphael_bringup_ops ops;

    ops.ctx = env;
    ops.map_mmio = fake_map;
    ops.delay_us = fake_delay;
    ops.psci_call = fake_psci;
    return ops;
}

static void make_boot_args(raphael_xnu_boot_args_t *args)
{
    memset(args, 0, sizeof *args);
    args->Revision = RAPHAEL_XNU_BOOT_ARGS_REVISION2;
    args->Version = RAPHAEL_XNU_BOOT_ARGS_VERSION2;
    args->virtBase = 0xfffffe0007000000ull;
    args->physBase = 0x80000000ull;
    args->memSize = 0xbe000000ull;
    args->topOfKernelData = 0x84000000ull;
    args->deviceTreeP = args->virtBase + 0x800000ull;
    args->deviceTreeLength = 0x10000u;
    strcpy(args->CommandLine, "raphael");
    args->bootFlags = 0u;
    args->memSizeActual = 0u;
}


static uint32_t stage_color(enum raphael_early_stage stage)
{
    return raphael_early_stage_color(stage);
}

static int fb_all_color(const struct bringup_env *env, uint32_t color)
{
    uint32_t words = RAPHAEL_EARLY_FB_FRAME_BYTES / 4u;
    uint32_t index;

    if (env->fb == NULL) {
        return 0;
    }
    for (index = 0u; index < words; index++) {
        if (env->fb[index] != color) {
            return 0;
        }
    }
    return 1;
}

static int fb_stage_with_failure_band(const struct bringup_env *env,
                                      enum raphael_early_stage stage)
{
    uint32_t words = RAPHAEL_EARLY_FB_FRAME_BYTES / 4u;
    uint32_t band_words =
        (RAPHAEL_EARLY_FB_FAILURE_BAND_ROWS * RAPHAEL_EARLY_FB_STRIDE_BYTES) /
        4u;
    uint32_t index;

    if (env->fb == NULL || band_words >= words) {
        return 0;
    }
    for (index = 0u; index < band_words; index++) {
        if (env->fb[index] != stage_color(RAPHAEL_EARLY_STAGE_FAILURE)) {
            return 0;
        }
    }
    for (index = band_words; index < words; index++) {
        if (env->fb[index] != stage_color(stage)) {
            return 0;
        }
    }
    return 1;
}

static void test_boot_args_validation(void)
{
    raphael_xnu_boot_args_t base;
    raphael_xnu_boot_args_t bad;
    struct bringup_env env;
    struct raphael_bringup_ops ops;

    make_boot_args(&base);
    check(raphael_boot_args_validate(NULL) ==
              RAPHAEL_BRINGUP_ERR_INVALID_ARGUMENT,
          "NULL boot_args must be rejected");
    check(raphael_boot_args_validate(&base) == RAPHAEL_BRINGUP_OK,
          "valid boot_args must pass");

    bad = base;
    bad.Revision = 1u;
    check(raphael_boot_args_validate(&bad) == RAPHAEL_BRINGUP_ERR_BOOT_ARGS,
          "revision != 2 must be rejected");
    bad = base;
    bad.Version = 1u;
    check(raphael_boot_args_validate(&bad) == RAPHAEL_BRINGUP_ERR_BOOT_ARGS,
          "version != 2 must be rejected");
    bad = base;
    bad.virtBase = 0u;
    check(raphael_boot_args_validate(&bad) == RAPHAEL_BRINGUP_ERR_BOOT_ARGS,
          "zero virtBase must be rejected");
    bad = base;
    bad.physBase = 0u;
    check(raphael_boot_args_validate(&bad) == RAPHAEL_BRINGUP_ERR_BOOT_ARGS,
          "zero physBase must be rejected");
    bad = base;
    bad.memSize = 0u;
    check(raphael_boot_args_validate(&bad) == RAPHAEL_BRINGUP_ERR_BOOT_ARGS,
          "zero memSize must be rejected");
    bad = base;
    bad.physBase = 0xffffffffffff0000ull;
    bad.memSize = 0x20000ull;
    check(raphael_boot_args_validate(&bad) == RAPHAEL_BRINGUP_ERR_BOOT_ARGS,
          "physBase+memSize overflow must be rejected");
    bad = base;
    bad.topOfKernelData = bad.physBase - 1u;
    check(raphael_boot_args_validate(&bad) == RAPHAEL_BRINGUP_ERR_BOOT_ARGS,
          "topOfKernelData below physBase must be rejected");
    bad = base;
    bad.topOfKernelData = bad.physBase + bad.memSize + 1u;
    check(raphael_boot_args_validate(&bad) == RAPHAEL_BRINGUP_ERR_BOOT_ARGS,
          "topOfKernelData above phys window must be rejected");
    bad = base;
    bad.memSizeActual = bad.memSize - 1u;
    check(raphael_boot_args_validate(&bad) == RAPHAEL_BRINGUP_ERR_BOOT_ARGS,
          "memSizeActual below memSize must be rejected");
    bad = base;
    bad.deviceTreeP = bad.virtBase - 1u;
    check(raphael_boot_args_validate(&bad) == RAPHAEL_BRINGUP_ERR_BOOT_ARGS,
          "ADT below virtual window must be rejected");
    bad = base;
    bad.deviceTreeLength = 0u;
    check(raphael_boot_args_validate(&bad) == RAPHAEL_BRINGUP_ERR_BOOT_ARGS,
          "zero ADT length must be rejected");
    bad = base;
    bad.deviceTreeP = bad.virtBase + bad.memSize;
    check(raphael_boot_args_validate(&bad) == RAPHAEL_BRINGUP_ERR_BOOT_ARGS,
          "ADT at window end must be rejected");
    bad = base;
    bad.deviceTreeP = bad.virtBase + bad.memSize - 4u;
    bad.deviceTreeLength = 8u;
    check(raphael_boot_args_validate(&bad) == RAPHAEL_BRINGUP_ERR_BOOT_ARGS,
          "ADT extending past virtual window must be rejected");
    bad = base;
    memset(bad.CommandLine, 'a', sizeof bad.CommandLine);
    check(raphael_boot_args_validate(&bad) == RAPHAEL_BRINGUP_ERR_BOOT_ARGS,
          "unterminated CommandLine must be rejected");

    env_alloc(&env);
    ops = make_ops(&env);
    check(raphael_bringup_init(NULL, &base) ==
              RAPHAEL_BRINGUP_ERR_INVALID_ARGUMENT,
          "NULL ops must be rejected");
    check(raphael_bringup_init(&ops, &bad) ==
              RAPHAEL_BRINGUP_ERR_BOOT_ARGS,
          "invalid boot_args must fail bring-up with BOOT_ARGS");
    check(env.map_calls == 0u && env.psci_calls == 0,
          "invalid boot_args must not map or call PSCI");
    check(raphael_bringup_boot_args() == NULL,
          "failed bring-up must not expose boot_args");
    env_free(&env);
}

static void test_success_path(void)
{
    struct bringup_env env;
    struct raphael_bringup_ops ops;
    raphael_xnu_boot_args_t args;
    const raphael_xnu_boot_args_t *copy;
    struct raphael_kernel_log_record record;

    env_prepare_success(&env);
    make_boot_args(&args);
    ops = make_ops(&env);
    check(raphael_bringup_init(&ops, &args) == RAPHAEL_BRINGUP_OK,
          "successful bring-up failed");
    check(env.map_calls == 9u && env.map_unexpected == 0u,
          "bring-up must map the framebuffer plus exactly the 8 sourced windows");
    check(env.maps[0].phys == RAPHAEL_EARLY_FB_BASE &&
              env.maps[0].size == RAPHAEL_EARLY_FB_FRAME_BYTES &&
              env.maps[1].phys == SM8150_CLOCK_GCC_BASE &&
              env.maps[1].size == SM8150_CLOCK_GCC_SIZE &&
              env.maps[2].phys == SM8150_RPMH_RSC_BASE +
                                       2u * SM8150_RPMH_RSC_DRV_STRIDE &&
              env.maps[2].size == SM8150_RPMH_RSC_DRV_WINDOW_SIZE &&
              env.maps[3].phys == SM8150_RPMH_CMD_DB_BASE &&
              env.maps[3].size == SM8150_RPMH_CMD_DB_SIZE &&
              env.maps[4].phys == SM8150_SPMI_ARB_CORE_BASE &&
              env.maps[5].phys == SM8150_SPMI_ARB_CHNLS_BASE &&
              env.maps[6].phys == SM8150_SPMI_ARB_OBSRVR_BASE &&
              env.maps[7].phys == SM8150_SPMI_ARB_CNFG_BASE &&
              env.maps[8].phys == SM8150_RAM_GUARD_WDT_BASE &&
              env.maps[8].size == SM8150_RAM_GUARD_WDT_WINDOW_SIZE,
          "map order/addresses/sizes drifted from board facts");
    check((*w(env.wdt, SM8150_RAM_GUARD_WDT_EN_OFFSET) &
               SM8150_RAM_GUARD_WDT_ENABLE) != 0u,
          "experiment branch must keep RAM guard watchdog armed");
    check(fb_all_color(&env, stage_color(RAPHAEL_EARLY_STAGE_XNU_READY)),
          "successful bring-up must leave the XNU ready stage color");
    check(env.psci_calls == 1 &&
              env.last_psci_fn == SM8150_PSCI_FN_VERSION,
          "bring-up must probe PSCI_VERSION once via SMC conduit");
    check(env.gcc[0x48190u / 4u] == 1u &&
              env.gcc[0x52004u / 4u] == 0x400000u &&
              env.gcc[0x48008u / 4u] == 1u,
          "CPUSS clocks were not enabled through GCC MMIO backend");
    check(*w(env.spmi_obsrvr, 0x00u) ==
              ((SM8150_SPMI_ARB_OP_EXT_READL << 27) | (0x01u << 4)),
          "platform_init did not read PON_REV2 via SPMI arbiter");
    check(*w(env.spmi_obsrvr, 0x80u) ==
              ((SM8150_SPMI_ARB_OP_EXT_READL << 27) | (0x46u << 4)),
          "platform_init did not read RTC ctrl via SPMI arbiter");
    copy = raphael_bringup_boot_args();
    check(copy != NULL && copy->virtBase == args.virtBase &&
              copy->physBase == args.physBase &&
              copy->memSize == args.memSize &&
              copy->deviceTreeP == args.deviceTreeP &&
              copy->deviceTreeLength == args.deviceTreeLength &&
              strcmp(copy->CommandLine, "raphael") == 0,
          "bring-up must expose the validated boot_args copy");
    check(raphael_kernel_log_pending() == 6u,
          "successful bring-up must record six milestone records");
    check(raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_OK &&
              strcmp(record.text, "bringup: boot_args accepted") == 0,
          "first bring-up log record wrong");
    check(raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_OK &&
              strcmp(record.text, "bringup: clock-rpmh init ok") == 0,
          "second bring-up log record wrong");
    check(raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_OK &&
              strcmp(record.text, "bringup: platform init ok") == 0,
          "third bring-up log record wrong");
    check(raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_OK &&
              strcmp(record.text, "bringup: cpu init ok") == 0,
          "fourth bring-up log record wrong");
    check(raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_OK &&
              strcmp(record.text, "bringup: ram guard watchdog kept armed") == 0,
          "fifth bring-up log record wrong");
    check(raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_OK &&
              strcmp(record.text, "bringup: ready") == 0,
          "sixth bring-up log record wrong");
    env_free(&env);
}

static void test_invalid_ops(void)
{
    struct bringup_env env;
    struct raphael_bringup_ops ops;
    raphael_xnu_boot_args_t args;

    env_prepare_success(&env);
    make_boot_args(&args);
    ops = make_ops(&env);
    ops.map_mmio = NULL;
    check(raphael_bringup_init(&ops, &args) ==
              RAPHAEL_BRINGUP_ERR_INVALID_ARGUMENT,
          "NULL map callback must be rejected");
    ops = make_ops(&env);
    ops.delay_us = NULL;
    check(raphael_bringup_init(&ops, &args) ==
              RAPHAEL_BRINGUP_ERR_INVALID_ARGUMENT,
          "NULL delay callback must be rejected");
    ops = make_ops(&env);
    ops.psci_call = NULL;
    check(raphael_bringup_init(&ops, &args) ==
              RAPHAEL_BRINGUP_ERR_INVALID_ARGUMENT,
          "NULL psci callback must be rejected");
    check(env.map_calls == 0u && env.psci_calls == 0,
          "invalid ops must not map or call PSCI");
    env_free(&env);
}

static void test_map_failure(void)
{
    struct bringup_env env;
    struct raphael_bringup_ops ops;
    raphael_xnu_boot_args_t args;
    struct raphael_kernel_log_record record;

    env_prepare_success(&env);
    make_boot_args(&args);
    env.map_fail_at = 5; /* SPMI core mapping (1 = framebuffer map) */
    ops = make_ops(&env);
    check(raphael_bringup_init(&ops, &args) == RAPHAEL_BRINGUP_ERR_MAP,
          "map failure must return ERR_MAP");
    check(env.map_calls == 5u && env.psci_calls == 0,
          "map failure must stop before clock/PSCI work");
    check(fb_stage_with_failure_band(&env,
                                     RAPHAEL_EARLY_STAGE_XNU_BOOT_ARGS),
          "map failure must keep boot_args color plus failure band");
    check(raphael_kernel_log_pending() == 2u,
          "map failure must log accepted + error records");
    check(raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_OK &&
              raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_OK &&
              record.level == RAPHAEL_KERNEL_LOG_ERROR &&
              strcmp(record.text, "bringup: map spmi core failed") == 0,
          "map failure log record wrong");
    check(raphael_bringup_boot_args() == NULL,
          "map failure must keep ready state clear");
    env_free(&env);
}

static void test_clock_failure(void)
{
    struct bringup_env env;
    struct raphael_bringup_ops ops;
    raphael_xnu_boot_args_t args;
    struct raphael_kernel_log_record record;

    env_prepare_success(&env);
    make_boot_args(&args);
    env.cmd_db[4] = 0u; /* corrupt cmd-db magic */
    ops = make_ops(&env);
    check(raphael_bringup_init(&ops, &args) ==
              RAPHAEL_BRINGUP_ERR_CLOCK,
          "bad cmd-db must fail clock-rpmh init");
    check(env.map_calls == 8u && env.psci_calls == 0,
          "clock failure must stop before platform/CPU");
    check(fb_stage_with_failure_band(&env,
                                     RAPHAEL_EARLY_STAGE_XNU_BOOT_ARGS),
          "clock failure must keep boot_args color plus failure band");
    check(raphael_kernel_log_pending() == 2u &&
              raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_OK &&
              raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_OK &&
              record.level == RAPHAEL_KERNEL_LOG_ERROR &&
              strcmp(record.text, "bringup: clock-rpmh init failed") == 0,
          "clock failure must propagate and log error");
    env_free(&env);
}

static void test_platform_failure(void)
{
    struct bringup_env env;
    struct raphael_bringup_ops ops;
    raphael_xnu_boot_args_t args;
    struct raphael_kernel_log_record record;

    env_prepare_success(&env);
    make_boot_args(&args);
    *w(env.spmi_obsrvr, 0x00u + SM8150_SPMI_ARB_STATUS_OFFSET) =
        SM8150_SPMI_ARB_STATUS_DONE | SM8150_SPMI_ARB_STATUS_FAILURE;
    ops = make_ops(&env);
    check(raphael_bringup_init(&ops, &args) ==
              RAPHAEL_BRINGUP_ERR_PLATFORM,
          "SPMI failure must fail platform init");
    check(env.map_calls == 8u && env.psci_calls == 0,
          "platform failure must stop before CPU init");
    check(fb_stage_with_failure_band(&env,
                                     RAPHAEL_EARLY_STAGE_XNU_CLOCK_RPMH),
          "platform failure must keep clock-rpmh color plus failure band");
    check(raphael_kernel_log_pending() == 3u &&
              raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_OK &&
              raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_OK &&
              raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_OK &&
              record.level == RAPHAEL_KERNEL_LOG_ERROR &&
              strcmp(record.text, "bringup: platform init failed") == 0,
          "platform failure must propagate and log error");
    env_free(&env);
}

static void test_cpu_failures(void)
{
    struct bringup_env env;
    struct raphael_bringup_ops ops;
    raphael_xnu_boot_args_t args;
    struct raphael_kernel_log_record record;

    env_prepare_success(&env);
    make_boot_args(&args);
    env.version_result = (uint64_t)(uint32_t)(int32_t)(-1);
    ops = make_ops(&env);
    check(raphael_bringup_init(&ops, &args) == RAPHAEL_BRINGUP_ERR_CPU,
          "unsupported PSCI version must fail CPU init");
    check(env.psci_calls == 1 && env.last_psci_fn == SM8150_PSCI_FN_VERSION &&
              env.map_calls == 8u,
          "CPU failure must probe PSCI once after mappings");
    check(fb_stage_with_failure_band(&env,
                                     RAPHAEL_EARLY_STAGE_XNU_PLATFORM),
          "CPU failure must keep platform color plus failure band");
    check(raphael_kernel_log_pending() == 4u &&
              raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_OK &&
              raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_OK &&
              raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_OK &&
              raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_OK &&
              record.level == RAPHAEL_KERNEL_LOG_ERROR &&
              strcmp(record.text, "bringup: cpu psci init failed") == 0,
          "CPU failure must propagate and log error");
    env_free(&env);

    env_prepare_success(&env);
    env.psci_transport_fail = 1;
    ops = make_ops(&env);
    check(raphael_bringup_init(&ops, &args) == RAPHAEL_BRINGUP_ERR_CPU,
          "PSCI transport failure must fail CPU init");
    env_free(&env);
}

static void test_cpuss_clock_failure(void)
{
    struct bringup_env env;
    struct raphael_bringup_ops ops;
    raphael_xnu_boot_args_t args;
    struct raphael_kernel_log_record record;

    env_prepare_success(&env);
    make_boot_args(&args);
    /* Keep CLK_OFF set in the GCC branch status so halt polling never
     * observes the enabled state and exhausts the pinned 200 x 1us loop. */
    env.gcc[0x48190u / 4u] = 0x80000000u;
    ops = make_ops(&env);
    check(raphael_bringup_init(&ops, &args) ==
              RAPHAEL_BRINGUP_ERR_CPUSS_CLOCK,
          "CPUSS clock halt timeout must fail bring-up");
    check(env.delay_calls == 200 && env.psci_calls == 1,
          "CPUSS clock failure must exhaust 200 x 1us halt poll and stop");
    check(fb_stage_with_failure_band(&env,
                                     RAPHAEL_EARLY_STAGE_XNU_PLATFORM),
          "CPUSS clock failure must keep platform color plus failure band");
    check(raphael_kernel_log_pending() == 4u &&
              raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_OK &&
              raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_OK &&
              raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_OK &&
              raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_OK &&
              record.level == RAPHAEL_KERNEL_LOG_ERROR &&
              strcmp(record.text,
                     "bringup: cpu clock prepare failed") == 0,
          "CPUSS clock failure must propagate and log error");
    env_free(&env);
}


static void test_fb_map_failure_ignored(void)
{
    struct bringup_env env;
    struct raphael_bringup_ops ops;
    raphael_xnu_boot_args_t args;

    env_prepare_success(&env);
    make_boot_args(&args);
    env.map_fail_at = 1; /* framebuffer mapping only */
    ops = make_ops(&env);
    check(raphael_bringup_init(&ops, &args) == RAPHAEL_BRINGUP_OK,
          "framebuffer map failure must not fail bring-up");
    check(env.map_calls == 9u && env.psci_calls == 1,
          "framebuffer map failure must still map hardware windows and probe PSCI");
    check(fb_all_color(&env, 0u),
          "failed framebuffer mapping must leave no stage writes");
    env_free(&env);
}

static void test_disarmed_watchdog_untouched(void)
{
    struct bringup_env env;
    struct raphael_bringup_ops ops;
    raphael_xnu_boot_args_t args;

    env_prepare_success(&env);
    *w(env.wdt, SM8150_RAM_GUARD_WDT_EN_OFFSET) = 0u;
    make_boot_args(&args);
    ops = make_ops(&env);
    check(raphael_bringup_init(&ops, &args) == RAPHAEL_BRINGUP_OK,
          "bring-up with unarmed watchdog failed");
    check(env.map_calls == 9u && env.map_unexpected == 0u,
          "unarmed watchdog bring-up must still map the wdt window");
    check(*w(env.wdt, SM8150_RAM_GUARD_WDT_EN_OFFSET) ==
              SM8150_RAM_GUARD_WDT_DISABLE,
          "unarmed watchdog must remain disabled");
    check(raphael_kernel_log_pending() == 5u,
          "unarmed watchdog must not log a disarm record");
    env_free(&env);
}

int main(void)
{
    test_boot_args_validation();
    test_invalid_ops();
    test_success_path();
    test_map_failure();
    test_clock_failure();
    test_platform_failure();
    test_cpu_failures();
    test_cpuss_clock_failure();
    test_fb_map_failure_ignored();
    test_disarmed_watchdog_untouched();
    if (failures != 0) {
        fprintf(stderr, "raphael_bringup_host: %d failure(s)\n", failures);
        return 1;
    }
    printf("raphael_bringup_host: all checks passed\n");
    return 0;
}
