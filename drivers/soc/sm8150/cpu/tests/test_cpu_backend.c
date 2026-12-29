/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for the T-M1-24 CPU backend (PSCI SMC call binding and platform
 * trigger adapter binding).
 *
 * These checks catch: missing conduit enforcement, wrong ctx/call wiring,
 * invalid arguments accepted, platform trigger not bound to PSCI
 * SYSTEM_OFF/SYSTEM_RESET, and trigger state mismatch.
 */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "sm8150_cpu.h"
#include "sm8150_cpu_backend.h"
#include "sm8150_platform.h"

static int failures;

static void check(int condition, const char *defect)
{
    if (!condition) {
        fprintf(stderr, "FAIL: %s\n", defect);
        failures++;
    }
}

struct psci_mock {
    int calls;
    uint32_t last_function;
    uint64_t last_arg0;
    uint64_t last_arg1;
    uint64_t last_arg2;
    uint64_t result;
};

static int mock_psci_call(void *ctx, uint32_t function_id, uint64_t arg0,
                          uint64_t arg1, uint64_t arg2, uint64_t *result)
{
    struct psci_mock *mock = (struct psci_mock *)ctx;

    mock->calls++;
    mock->last_function = function_id;
    mock->last_arg0 = arg0;
    mock->last_arg1 = arg1;
    mock->last_arg2 = arg2;
    if (result != NULL) {
        *result = mock->result;
    }
    return 0;
}

static void test_backend_init_validation(void)
{
    struct sm8150_cpu_backend backend;
    struct psci_mock mock;

    memset(&mock, 0, sizeof mock);
    memset(&backend, 0xaa, sizeof backend);
    check(sm8150_cpu_backend_init(&backend, mock_psci_call, &mock) == 0,
          "valid CPU backend init failed");
    check(backend.ctx == &mock &&
              backend.conduit == SM8150_CPU_CONDUIT_SMC &&
              backend.psci_call == mock_psci_call,
          "CPU backend fields wrong after init");
    check(sm8150_cpu_backend_init(NULL, mock_psci_call, &mock) != 0,
          "NULL output must fail");
    check(sm8150_cpu_backend_init(&backend, NULL, &mock) != 0 &&
              backend.psci_call == NULL && backend.ctx == NULL &&
              backend.conduit == SM8150_CPU_CONDUIT_SMC,
          "NULL call must fail and clear output");
    check(sm8150_cpu_smc_call(NULL, SM8150_PSCI_FN_VERSION, 0u, 0u, 0u,
                              NULL) != 0,
          "SMC call with NULL result must fail");
}

static void test_platform_trigger_binding(void)
{
    struct sm8150_cpu_backend backend;
    struct psci_mock mock;
    struct platform_backend platform;

    memset(&mock, 0, sizeof mock);
    memset(&platform, 0, sizeof platform);
    mock.result = 0u; /* PSCI success for SYSTEM_OFF/RESET */
    check(sm8150_cpu_backend_init(&backend, mock_psci_call, &mock) == 0,
          "backend init failed");
    mock.result = 0x00010000u;
    check(sm8150_cpu_init(&backend) == SM8150_CPU_OK,
          "portable cpu init with mock PSCI failed");
    check(mock.calls == 1 &&
              mock.last_function == SM8150_PSCI_FN_VERSION &&
              mock.last_arg0 == 0u && mock.last_arg1 == 0u &&
              mock.last_arg2 == 0u,
          "PSCI_VERSION probe encoding wrong");

    sm8150_cpu_platform_trigger_bind(&platform);
    check(platform.trigger == sm8150_cpu_platform_trigger,
          "platform trigger must bind to sm8150_cpu_platform_trigger");
    mock.result = 0u;
    mock.calls = 0;
    check(platform.trigger(platform.ctx, true) == 0,
          "platform trigger SYSTEM_OFF must succeed");
    check(mock.calls == 1 &&
              mock.last_function == SM8150_PSCI_FN_SYSTEM_OFF,
          "poweroff trigger must issue PSCI SYSTEM_OFF");
    check(platform.trigger(platform.ctx, false) == 0,
          "platform trigger SYSTEM_RESET must succeed");
    check(mock.calls == 2 &&
              mock.last_function == SM8150_PSCI_FN_SYSTEM_RESET,
          "restart trigger must issue PSCI SYSTEM_RESET");

    /* PSCI failure must propagate as nonzero trigger status. */
    mock.result = (uint64_t)(uint32_t)(int32_t)SM8150_PSCI_RET_DENIED;
    check(platform.trigger(platform.ctx, true) != 0,
          "denied PSCI SYSTEM_OFF must propagate as trigger failure");
    sm8150_cpu_platform_trigger_bind(NULL);
    sm8150_cpu_deinit();
}

int main(void)
{
    test_backend_init_validation();
    test_platform_trigger_binding();
    if (failures != 0) {
        fprintf(stderr, "sm8150_cpu_backend_host: %d failure(s)\n", failures);
        return 1;
    }
    printf("sm8150_cpu_backend_host: all checks passed\n");
    return 0;
}
