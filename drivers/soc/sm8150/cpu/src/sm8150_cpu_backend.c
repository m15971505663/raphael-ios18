/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * SM8150/raphael CPU backend (T-M1-24): PSCI SMC conduit call and platform
 * trigger binding. Sources are cited in include/sm8150_cpu_backend.h.
 */
#include "sm8150_cpu_backend.h"

int sm8150_cpu_backend_init(struct sm8150_cpu_backend *out,
                            sm8150_psci_call_fn call, void *ctx)
{
    if (out == NULL) {
        return 1;
    }
    out->ctx = NULL;
    out->conduit = SM8150_CPU_CONDUIT_SMC;
    out->psci_call = NULL;
    if (call == NULL) {
        return 1;
    }
    out->ctx = ctx;
    out->conduit = SM8150_CPU_CONDUIT_SMC;
    out->psci_call = call;
    return 0;
}

#if defined(__aarch64__) || defined(__arm64__)
int sm8150_cpu_smc_call(void *ctx, uint32_t function_id, uint64_t arg0,
                        uint64_t arg1, uint64_t arg2, uint64_t *result)
{
    register uint64_t x0 __asm__("x0") = function_id;
    register uint64_t x1 __asm__("x1") = arg0;
    register uint64_t x2 __asm__("x2") = arg1;
    register uint64_t x3 __asm__("x3") = arg2;
    register uint64_t x4 __asm__("x4") = 0u;
    register uint64_t x5 __asm__("x5") = 0u;
    register uint64_t x6 __asm__("x6") = 0u;
    register uint64_t x7 __asm__("x7") = 0u;

    (void)ctx;
    if (result == NULL) {
        return 1;
    }
    __asm__ volatile(
        "smc #0\n"
        : "+r"(x0), "+r"(x1), "+r"(x2), "+r"(x3)
        : "r"(x4), "r"(x5), "r"(x6), "r"(x7)
        : "memory");
    *result = x0;
    return 0;
}
#else
int sm8150_cpu_smc_call(void *ctx, uint32_t function_id, uint64_t arg0,
                        uint64_t arg1, uint64_t arg2, uint64_t *result)
{
    (void)ctx;
    (void)function_id;
    (void)arg0;
    (void)arg1;
    (void)arg2;
    (void)result;
    return 1;
}
#endif

void sm8150_cpu_platform_trigger_bind(struct platform_backend *backend)
{
    if (backend == NULL) {
        return;
    }
    backend->trigger = sm8150_cpu_platform_trigger;
}
