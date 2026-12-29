/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * raphael XNU boot_args ABI mirror, validation and minimal bring-up glue
 * contract (T-M1-24).
 *
 * Boot args ABI (verified in T-M1-18 against pinned XNU xnu-11215.81.4
 * commit d4514f0bc1d3f944c22d92e68b646ac3fb40d452, pins/xnu.toml):
 *   - pexpert/pexpert/arm64/boot.h:25,31-38,52-55,57-71:
 *     BOOT_LINE_LENGTH 1024; six uint64 Boot_Video fields; kBootArgsRevision2=2
 *     adds bootFlags; kBootArgsVersion2=2; struct boot_args layout (1152 B,
 *     align 8). osfmk/arm64/genassym.c:349-353 and the T-M1-18 offsets lock
 *     Revision/Version/virtBase/physBase/memSize/topOfKernelData/Video/
 *     machineType/deviceTreeP/deviceTreeLength/CommandLine/bootFlags/
 *     memSizeActual.
 *   - osfmk/arm64/start.s:460-472,481-486,795-797: x0 = physical boot_args
 *     pointer at entry; XNU consumes the structure natively and passes it to
 *     arm_init() (osfmk/arm/arm_init.c:353-369).
 *   - osfmk/arm/arm_init.c:545-563: /chosen dram-base/dram-size consumed;
 *     the T-M1-24 XNU patch falls back to boot_args->physBase and
 *     memSizeActual/memSize when the DarwinLoader ADT lacks those properties.
 *
 * Review note: boot/darwin/include/xnu_boot_args.h carries the same pinned
 * XNU ABI for the freestanding boot loader (which cannot include driver
 * module headers). tests/test_kernel_boot_glue.py cross-checks both mirrors
 * for size/offset/constant drift.
 *
 * Bring-up order follows the T-M1-22 host sequence:
 *   clock-rpmh backend bind + init (GCC MMIO + RPMh RSC/TCS + cmd-db)
 *   -> platform SPMI arbiter backend + platform_init (PON revision, RTC enable)
 *   -> CPU SMC conduit backend + PSCI version probe -> CPUSS clocks.
 * Every failure is logged to the kernel log ring and returned; there is no
 * retry or fallback. Boot-time single-threaded use; not reentrant.
 */
#ifndef RAPHAEL_BRINGUP_H
#define RAPHAEL_BRINGUP_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "sm8150_cpu_backend.h"

#ifdef __cplusplus
extern "C" {
#endif

#define RAPHAEL_XNU_BOOT_LINE_LENGTH 1024u
#define RAPHAEL_XNU_BOOT_ARGS_REVISION2 2u
#define RAPHAEL_XNU_BOOT_ARGS_VERSION2 2u
#define RAPHAEL_XNU_BOOT_ARGS_SIZE 1152u
#define RAPHAEL_XNU_BOOT_ARGS_ALIGN 8u
#define RAPHAEL_XNU_BOOT_VIDEO_SIZE 48u

typedef struct raphael_xnu_boot_video {
    uint64_t v_baseAddr;
    uint64_t v_display;
    uint64_t v_rowBytes;
    uint64_t v_width;
    uint64_t v_height;
    uint64_t v_depth;
} raphael_xnu_boot_video_t;

typedef struct raphael_xnu_boot_args {
    uint16_t Revision;
    uint16_t Version;
    uint64_t virtBase;
    uint64_t physBase;
    uint64_t memSize;
    uint64_t topOfKernelData;
    raphael_xnu_boot_video_t Video;
    uint32_t machineType;
    uint64_t deviceTreeP;
    uint32_t deviceTreeLength;
    char CommandLine[RAPHAEL_XNU_BOOT_LINE_LENGTH];
    uint64_t bootFlags;
    uint64_t memSizeActual;
} raphael_xnu_boot_args_t;

_Static_assert(sizeof(raphael_xnu_boot_video_t) ==
                   RAPHAEL_XNU_BOOT_VIDEO_SIZE,
               "raphael_xnu_boot_video_t ABI size changed");
_Static_assert(sizeof(raphael_xnu_boot_args_t) ==
                   RAPHAEL_XNU_BOOT_ARGS_SIZE &&
                   _Alignof(raphael_xnu_boot_args_t) ==
                       RAPHAEL_XNU_BOOT_ARGS_ALIGN,
               "raphael_xnu_boot_args_t ABI layout changed");
_Static_assert(offsetof(raphael_xnu_boot_args_t, Revision) == 0u &&
                   offsetof(raphael_xnu_boot_args_t, Version) == 2u &&
                   offsetof(raphael_xnu_boot_args_t, virtBase) == 8u &&
                   offsetof(raphael_xnu_boot_args_t, physBase) == 16u &&
                   offsetof(raphael_xnu_boot_args_t, memSize) == 24u &&
                   offsetof(raphael_xnu_boot_args_t, topOfKernelData) == 32u &&
                   offsetof(raphael_xnu_boot_args_t, Video) == 40u &&
                   offsetof(raphael_xnu_boot_args_t, machineType) == 88u &&
                   offsetof(raphael_xnu_boot_args_t, deviceTreeP) == 96u &&
                   offsetof(raphael_xnu_boot_args_t, deviceTreeLength) == 104u &&
                   offsetof(raphael_xnu_boot_args_t, CommandLine) == 108u &&
                   offsetof(raphael_xnu_boot_args_t, bootFlags) == 1136u &&
                   offsetof(raphael_xnu_boot_args_t, memSizeActual) == 1144u,
               "raphael_xnu_boot_args_t field offsets changed");

enum raphael_bringup_status {
    RAPHAEL_BRINGUP_OK = 0,
    RAPHAEL_BRINGUP_ERR_INVALID_ARGUMENT,
    RAPHAEL_BRINGUP_ERR_BOOT_ARGS,
    RAPHAEL_BRINGUP_ERR_MAP,
    RAPHAEL_BRINGUP_ERR_CLOCK,
    RAPHAEL_BRINGUP_ERR_PLATFORM,
    RAPHAEL_BRINGUP_ERR_CPU,
    RAPHAEL_BRINGUP_ERR_CPUSS_CLOCK,
};

/*
 * Backend hooks supplied by the XNU glue:
 *   - map_mmio maps one physical MMIO/command-DB window and returns a
 *     volatile base pointer (XNU ml_io_map in raphael_xnu_glue.c);
 *   - delay_us waits at least the requested microseconds;
 *   - psci_call executes one PSCI SMC call (sm8150_cpu_smc_call on device).
 */
struct raphael_bringup_ops {
    void *ctx;
    int (*map_mmio)(void *ctx, uint64_t phys, uint64_t size,
                    volatile uint32_t **out);
    int (*delay_us)(void *ctx, uint32_t microseconds);
    sm8150_psci_call_fn psci_call;
};

/*
 * Validate the DarwinLoader-provided XNU arm64 boot_args (Revision/Version 2,
 * non-zero/non-overflowing memory window, topOfKernelData in window,
 * memSizeActual constraint, ADT pointer/length inside the virtual window,
 * NUL-terminated CommandLine). Returns RAPHAEL_BRINGUP_OK or
 * RAPHAEL_BRINGUP_ERR_BOOT_ARGS/ERR_INVALID_ARGUMENT.
 */
enum raphael_bringup_status raphael_boot_args_validate(
    const raphael_xnu_boot_args_t *args);

/*
 * Validate boot_args/ops, map the SM8150 windows, initialize the clock/RPMh,
 * platform and CPU backends and run the minimal bring-up order. Stops at the
 * first failure, records an error in the kernel log ring and returns the
 * corresponding status; no retry/fallback. On success stores a copy of
 * boot_args and marks the module ready.
 */
enum raphael_bringup_status raphael_bringup_init(
    const struct raphael_bringup_ops *ops,
    const raphael_xnu_boot_args_t *args);

/* Validated boot_args copy after successful bring-up; NULL otherwise. */
const raphael_xnu_boot_args_t *raphael_bringup_boot_args(void);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_BRINGUP_H */
