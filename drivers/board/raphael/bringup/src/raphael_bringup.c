/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * raphael minimal bring-up glue (T-M1-24): validates the DarwinLoader XNU
 * boot_args, maps the SM8150 hardware windows through the supplied ops and
 * runs the T-M1-22 bring-up order over the real hardware backends:
 *   clock-rpmh (GCC MMIO + RPMh RSC/TCS + cmd-db)
 *   -> platform (SPMI PMIC arbiter + PON/RTC init + trigger binding)
 *   -> CPU (SMC conduit + PSCI version + CPUSS clocks).
 * Failures are logged to the kernel log ring and returned immediately.
 */
#include "raphael_bringup.h"

#include "raphael_early_stage.h"
#include "raphael_kernel_log.h"
#include "sm8150_clock_rpmh.h"
#include "sm8150_clock_rpmh_backend.h"
#include "sm8150_cpu.h"
#include "sm8150_platform.h"
#include "sm8150_platform_backend.h"
#include "sm8150_ram_guard.h"

__attribute__((used)) const char raphael_bringup_marker[] =
    "raphael-ios18-bringup-module";

struct raphael_bringup_state {
    uint8_t ready;
    uint8_t reserved[7];
    raphael_xnu_boot_args_t boot_args;
    struct sm8150_clock_rpmh_rsc rsc;
    struct sm8150_clock_rpmh_backend clock_backend;
    struct sm8150_spmi_arb_state spmi;
    struct sm8150_platform_backend platform;
    struct sm8150_cpu_backend cpu_backend;
};

static struct raphael_bringup_state bringup_state;

/*
 * T-M1-31 stage display: the XNU glue's map_mmio (ml_io_map) maps the sourced
 * ABL continuous-splash framebuffer early in arm_init (startup_phase <
 * STARTUP_SUB_KMEM -> io_map early VM_WIMG_IO mapping, osfmk/arm/io_map.c:
 * 88-135).  Mapping is best-effort: if it fails, bring-up continues with no
 * screen update and logs unchanged.
 */
static struct raphael_early_fb_view bringup_stage_fb;
static uint8_t bringup_stage_fb_ready;

static void bringup_stage_open(const struct raphael_bringup_ops *ops)
{
    volatile uint32_t *pixels = NULL;

    bringup_stage_fb_ready = 0u;
    if (ops->map_mmio(ops->ctx, (uint64_t)RAPHAEL_EARLY_FB_BASE,
                      (uint64_t)RAPHAEL_EARLY_FB_FRAME_BYTES,
                      &pixels) != 0 || pixels == NULL) {
        return;
    }
    if (raphael_early_fb_open_board(
            &bringup_stage_fb, pixels,
            (uint64_t)RAPHAEL_EARLY_FB_FRAME_BYTES) != RAPHAEL_EARLY_FB_OK) {
        return;
    }
    bringup_stage_fb_ready = 1u;
}

static void bringup_stage_show(enum raphael_early_stage stage)
{
    if (bringup_stage_fb_ready != 0u) {
        (void)raphael_early_stage_write(&bringup_stage_fb, stage);
    }
}

static void bringup_stage_fail(void)
{
    if (bringup_stage_fb_ready != 0u) {
        (void)raphael_early_stage_fail(&bringup_stage_fb);
    }
}

static enum raphael_bringup_status bringup_fail(
    enum raphael_bringup_status status, const char *message)
{
    bringup_stage_fail();
    (void)raphael_kernel_log_emit(RAPHAEL_KERNEL_LOG_ERROR, message);
    return status;
}

enum raphael_bringup_status raphael_boot_args_validate(
    const raphael_xnu_boot_args_t *args)
{
    uint64_t phys_end;
    uint64_t virt_end;
    uint64_t tree_end;
    uint32_t index;
    bool nul_found = false;

    if (args == NULL) {
        return RAPHAEL_BRINGUP_ERR_INVALID_ARGUMENT;
    }
    if (args->Revision != RAPHAEL_XNU_BOOT_ARGS_REVISION2 ||
        args->Version != RAPHAEL_XNU_BOOT_ARGS_VERSION2) {
        return RAPHAEL_BRINGUP_ERR_BOOT_ARGS;
    }
    if (args->virtBase == 0u || args->physBase == 0u ||
        args->memSize == 0u) {
        return RAPHAEL_BRINGUP_ERR_BOOT_ARGS;
    }
    if (args->memSize > 0xffffffffffffffffull - args->physBase ||
        args->memSize > 0xffffffffffffffffull - args->virtBase) {
        return RAPHAEL_BRINGUP_ERR_BOOT_ARGS;
    }
    phys_end = args->physBase + args->memSize;
    virt_end = args->virtBase + args->memSize;
    if (args->topOfKernelData < args->physBase ||
        args->topOfKernelData > phys_end) {
        return RAPHAEL_BRINGUP_ERR_BOOT_ARGS;
    }
    if (args->memSizeActual != 0u &&
        args->memSizeActual < args->memSize) {
        return RAPHAEL_BRINGUP_ERR_BOOT_ARGS;
    }
    if (args->deviceTreeP == 0u || args->deviceTreeLength == 0u ||
        args->deviceTreeP < args->virtBase ||
        args->deviceTreeP >= virt_end ||
        (uint64_t)args->deviceTreeLength >
            virt_end - args->deviceTreeP) {
        return RAPHAEL_BRINGUP_ERR_BOOT_ARGS;
    }
    tree_end = args->deviceTreeP + (uint64_t)args->deviceTreeLength;
    if (tree_end < args->deviceTreeP ||
        tree_end > virt_end) {
        return RAPHAEL_BRINGUP_ERR_BOOT_ARGS;
    }
    for (index = 0u; index < RAPHAEL_XNU_BOOT_LINE_LENGTH; index++) {
        if (args->CommandLine[index] == '\0') {
            nul_found = true;
            break;
        }
    }
    if (!nul_found) {
        return RAPHAEL_BRINGUP_ERR_BOOT_ARGS;
    }
    return RAPHAEL_BRINGUP_OK;
}

static enum raphael_bringup_status bringup_map_region(
    const struct raphael_bringup_ops *ops, uint64_t phys, uint64_t size,
    volatile uint32_t **out, const char *error_message)
{
    *out = NULL;
    if (ops->map_mmio(ops->ctx, phys, size, out) != 0 || *out == NULL) {
        return bringup_fail(RAPHAEL_BRINGUP_ERR_MAP, error_message);
    }
    return RAPHAEL_BRINGUP_OK;
}

enum raphael_bringup_status raphael_bringup_init(
    const struct raphael_bringup_ops *ops,
    const raphael_xnu_boot_args_t *args)
{
    volatile uint32_t *gcc = NULL;
    volatile uint32_t *rsc = NULL;
    volatile uint32_t *cmd_db = NULL;
    volatile uint32_t *spmi_core = NULL;
    volatile uint32_t *spmi_chnls = NULL;
    volatile uint32_t *spmi_obsrvr = NULL;
    volatile uint32_t *spmi_cnfg = NULL;
    volatile uint32_t *wdt_regs = NULL;
    volatile uint32_t *wdt_en;
    struct sm8150_clock_rpmh_hw clock_hw;
    struct sm8150_spmi_arb_hw spmi_hw;
    enum raphael_bringup_status status;
    uint64_t rsc_phys;

    bringup_state.ready = 0u;
    bringup_stage_fb_ready = 0u;
    for (uint32_t index = 0u; index < sizeof(bringup_state.boot_args);
         index++) {
        ((uint8_t *)&bringup_state.boot_args)[index] = 0u;
    }
    raphael_kernel_log_reset();
    if (ops == NULL || ops->map_mmio == NULL || ops->delay_us == NULL ||
        ops->psci_call == NULL) {
        return bringup_fail(RAPHAEL_BRINGUP_ERR_INVALID_ARGUMENT,
                            "bringup: invalid ops");
    }
    status = raphael_boot_args_validate(args);
    if (status != RAPHAEL_BRINGUP_OK) {
        return bringup_fail(status, "bringup: boot_args invalid");
    }
    bringup_state.boot_args = *args;
    bringup_stage_open(ops);
    bringup_stage_show(RAPHAEL_EARLY_STAGE_XNU_BOOT_ARGS);
    (void)raphael_kernel_log_emit(RAPHAEL_KERNEL_LOG_INFO,
                                  "bringup: boot_args accepted");

    status = bringup_map_region(ops, SM8150_CLOCK_GCC_BASE,
                                SM8150_CLOCK_GCC_SIZE, &gcc,
                                "bringup: map gcc failed");
    if (status != RAPHAEL_BRINGUP_OK) {
        return status;
    }
    rsc_phys = (uint64_t)SM8150_RPMH_RSC_BASE +
               (uint64_t)SM8150_RPMH_RSC_DRV_ID *
                   SM8150_RPMH_RSC_DRV_STRIDE;
    status = bringup_map_region(ops, rsc_phys,
                                SM8150_RPMH_RSC_DRV_WINDOW_SIZE, &rsc,
                                "bringup: map rsc failed");
    if (status != RAPHAEL_BRINGUP_OK) {
        return status;
    }
    status = bringup_map_region(ops, SM8150_RPMH_CMD_DB_BASE,
                                SM8150_RPMH_CMD_DB_SIZE, &cmd_db,
                                "bringup: map cmd_db failed");
    if (status != RAPHAEL_BRINGUP_OK) {
        return status;
    }
    status = bringup_map_region(ops, SM8150_SPMI_ARB_CORE_BASE,
                                SM8150_SPMI_ARB_CORE_SIZE, &spmi_core,
                                "bringup: map spmi core failed");
    if (status != RAPHAEL_BRINGUP_OK) {
        return status;
    }
    status = bringup_map_region(ops, SM8150_SPMI_ARB_CHNLS_BASE,
                                SM8150_SPMI_ARB_CHNLS_SIZE, &spmi_chnls,
                                "bringup: map spmi chnls failed");
    if (status != RAPHAEL_BRINGUP_OK) {
        return status;
    }
    status = bringup_map_region(ops, SM8150_SPMI_ARB_OBSRVR_BASE,
                                SM8150_SPMI_ARB_OBSRVR_SIZE, &spmi_obsrvr,
                                "bringup: map spmi obsrvr failed");
    if (status != RAPHAEL_BRINGUP_OK) {
        return status;
    }
    status = bringup_map_region(ops, SM8150_SPMI_ARB_CNFG_BASE,
                                SM8150_SPMI_ARB_CNFG_SIZE, &spmi_cnfg,
                                "bringup: map spmi cnfg failed");
    if (status != RAPHAEL_BRINGUP_OK) {
        return status;
    }

    for (uint32_t index = 0u; index < sizeof clock_hw; index++) {
        ((uint8_t *)&clock_hw)[index] = 0u;
    }
    clock_hw.gcc = gcc;
    clock_hw.gcc_size = SM8150_CLOCK_GCC_SIZE;
    clock_hw.rsc_drv = rsc;
    clock_hw.rsc_drv_size = SM8150_RPMH_RSC_DRV_WINDOW_SIZE;
    clock_hw.cmd_db = (const uint8_t *)(uintptr_t)cmd_db;
    clock_hw.cmd_db_size = SM8150_RPMH_CMD_DB_SIZE;
    clock_hw.delay_us = ops->delay_us;
    clock_hw.delay_ctx = ops->ctx;
    if (sm8150_clock_rpmh_hw_bind(&bringup_state.rsc, &clock_hw,
                                  &bringup_state.clock_backend) !=
        SM8150_RPMH_BACKEND_OK) {
        return bringup_fail(RAPHAEL_BRINGUP_ERR_CLOCK,
                            "bringup: clock backend bind failed");
    }
    if (sm8150_clock_rpmh_init(&bringup_state.clock_backend) !=
        SM8150_CLOCK_RPMH_OK) {
        return bringup_fail(RAPHAEL_BRINGUP_ERR_CLOCK,
                            "bringup: clock-rpmh init failed");
    }
    (void)raphael_kernel_log_emit(RAPHAEL_KERNEL_LOG_INFO,
                                  "bringup: clock-rpmh init ok");
    bringup_stage_show(RAPHAEL_EARLY_STAGE_XNU_CLOCK_RPMH);

    for (uint32_t index = 0u; index < sizeof spmi_hw; index++) {
        ((uint8_t *)&spmi_hw)[index] = 0u;
    }
    spmi_hw.core = spmi_core;
    spmi_hw.chnls = spmi_chnls;
    spmi_hw.obsrvr = spmi_obsrvr;
    spmi_hw.cnfg = spmi_cnfg;
    spmi_hw.core_size = SM8150_SPMI_ARB_CORE_SIZE;
    spmi_hw.chnls_size = SM8150_SPMI_ARB_CHNLS_SIZE;
    spmi_hw.obsrvr_size = SM8150_SPMI_ARB_OBSRVR_SIZE;
    spmi_hw.cnfg_size = SM8150_SPMI_ARB_CNFG_SIZE;
    spmi_hw.ee = SM8150_SPMI_ARB_EE;
    spmi_hw.delay_us = ops->delay_us;
    spmi_hw.delay_ctx = ops->ctx;
    if (sm8150_spmi_arb_init(&bringup_state.spmi, &spmi_hw) !=
        SM8150_SPMI_ARB_OK) {
        return bringup_fail(RAPHAEL_BRINGUP_ERR_PLATFORM,
                            "bringup: spmi arb init failed");
    }
    if (sm8150_platform_backend_init(&bringup_state.platform,
                                     &bringup_state.spmi, NULL, NULL) != 0) {
        return bringup_fail(RAPHAEL_BRINGUP_ERR_PLATFORM,
                            "bringup: platform backend bind failed");
    }
    sm8150_cpu_platform_trigger_bind(&bringup_state.platform.backend);
    if (bringup_state.platform.backend.trigger == NULL) {
        return bringup_fail(RAPHAEL_BRINGUP_ERR_PLATFORM,
                            "bringup: platform trigger bind failed");
    }
    if (platform_init(&bringup_state.platform.backend) != PLATFORM_OK) {
        return bringup_fail(RAPHAEL_BRINGUP_ERR_PLATFORM,
                            "bringup: platform init failed");
    }
    (void)raphael_kernel_log_emit(RAPHAEL_KERNEL_LOG_INFO,
                                  "bringup: platform init ok");
    bringup_stage_show(RAPHAEL_EARLY_STAGE_XNU_PLATFORM);

    if (sm8150_cpu_backend_init(&bringup_state.cpu_backend,
                                ops->psci_call, ops->ctx) != 0) {
        return bringup_fail(RAPHAEL_BRINGUP_ERR_CPU,
                            "bringup: cpu backend init failed");
    }
    if (sm8150_cpu_init(&bringup_state.cpu_backend) != SM8150_CPU_OK) {
        return bringup_fail(RAPHAEL_BRINGUP_ERR_CPU,
                            "bringup: cpu psci init failed");
    }
    if (sm8150_cpu_prepare_clocks() != SM8150_CPU_OK) {
        return bringup_fail(RAPHAEL_BRINGUP_ERR_CPUSS_CLOCK,
                            "bringup: cpu clock prepare failed");
    }
    (void)raphael_kernel_log_emit(RAPHAEL_KERNEL_LOG_INFO,
                                  "bringup: cpu init ok");
    bringup_stage_show(RAPHAEL_EARLY_STAGE_XNU_CPU);
    status = bringup_map_region(ops, SM8150_RAM_GUARD_WDT_BASE,
                                SM8150_RAM_GUARD_WDT_WINDOW_SIZE,
                                &wdt_regs, "bringup: map wdt failed");
    if (status != RAPHAEL_BRINGUP_OK) {
        return status;
    }
    wdt_en = (volatile uint32_t *)(
        (volatile uint8_t *)(uintptr_t)wdt_regs +
        SM8150_RAM_GUARD_WDT_EN_OFFSET);
    if ((*wdt_en & SM8150_RAM_GUARD_WDT_ENABLE) != 0u) {
        *wdt_en = SM8150_RAM_GUARD_WDT_DISABLE;
        (void)raphael_kernel_log_emit(
            RAPHAEL_KERNEL_LOG_INFO,
            "bringup: ram guard watchdog disarmed");
    }
    bringup_state.ready = 1u;
    (void)raphael_kernel_log_emit(RAPHAEL_KERNEL_LOG_INFO,
                                  "bringup: ready");
    bringup_stage_show(RAPHAEL_EARLY_STAGE_XNU_READY);
    return RAPHAEL_BRINGUP_OK;
}

const raphael_xnu_boot_args_t *raphael_bringup_boot_args(void)
{
    if (bringup_state.ready == 0u) {
        return NULL;
    }
    return &bringup_state.boot_args;
}
