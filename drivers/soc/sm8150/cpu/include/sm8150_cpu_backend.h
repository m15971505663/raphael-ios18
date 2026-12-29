/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Real-device backend for the SM8150/raphael CPU module (T-M1-24):
 * PSCI SMC conduit call (arm64 smc #0) and platform trigger binding.
 *
 * Sources:
 *   - board.toml [cpu].psci_method = "smc" <- pinned sm8150.dtsi:627-629
 *     (PSCI node method = "smc").
 *   - PSCI SMC call arguments/return: pinned mainline
 *     drivers/firmware/psci/psci.c:123-131 (arm_smccc_smc(function_id,
 *     arg0, arg1, arg2, 0,0,0,0, &res), return res.a0); include/linux/
 *     arm-smccc.h:459,470,529-559 (SMCCC_SMC_INST "smc #0", x0..x7
 *     argument registers, x0..x3 result).
 *   - PSCI function IDs and x0..x3 ABI are already fixed in sm8150_cpu.h
 *     (include/uapi/linux/psci.h:26-48; drivers/firmware/psci/psci.c:
 *     111-131,308-334).
 *
 * The inline asm is only emitted for arm64 builds (macOS arm64e kernel CI
 * or an aarch64 cross compiler); on a host build sm8150_cpu_smc_call()
 * returns nonzero without issuing an instruction so host tests must use a
 * mock psci_call via sm8150_cpu_backend_init(). No retries or fallbacks.
 */
#ifndef RAPHAEL_SM8150_CPU_BACKEND_H
#define RAPHAEL_SM8150_CPU_BACKEND_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "sm8150_cpu.h"
#include "sm8150_platform.h"

#ifdef __cplusplus
extern "C" {
#endif

typedef int (*sm8150_psci_call_fn)(void *ctx, uint32_t function_id,
                                   uint64_t arg0, uint64_t arg1,
                                   uint64_t arg2, uint64_t *result);

/*
 * Fill a portable cpu backend with the DT-required SMC conduit and the
 * supplied call function. Returns 0 on success; invalid arguments zero the
 * output and return nonzero.
 */
int sm8150_cpu_backend_init(struct sm8150_cpu_backend *out,
                            sm8150_psci_call_fn call, void *ctx);

/*
 * Execute one SMC conduit call: x0=function_id, x1=arg0, x2=arg1, x3=arg2,
 * x4..x7=0; *result receives the returned x0. Returns 0 when the call was
 * issued, nonzero on invalid arguments or non-arm64 host builds.
 */
int sm8150_cpu_smc_call(void *ctx, uint32_t function_id, uint64_t arg0,
                        uint64_t arg1, uint64_t arg2, uint64_t *result);

/*
 * Bind the platform reset/poweroff trigger callback to the existing PSCI
 * SYSTEM_OFF/SYSTEM_RESET adapter (sm8150_cpu_platform_trigger,
 * sm8150_cpu.h:224-230). NULL backend is ignored.
 */
void sm8150_cpu_platform_trigger_bind(struct platform_backend *backend);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_SM8150_CPU_BACKEND_H */
