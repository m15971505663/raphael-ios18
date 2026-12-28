/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal SM8150/raphael PSCI 8-core bring-up and topology core (T-M1-12).
 *
 * Hardware facts are transcribed from boards/raphael/board.toml [cpu] and the
 * pinned mainline Linux commit in pins/linux-reference.toml; citations live
 * in include/sm8150_cpu.h, include/sm8150_cpu_facts.h and README.md.
 * Portable C11 only: no MMIO, no SMC instruction, no libc, no allocation, no
 * locking. Kernel glue supplies the PSCI SMC/HVC call backend.
 */
#include "sm8150_cpu.h"
#include "sm8150_clock_rpmh.h"

__attribute__((used)) const char raphael_sm8150_cpu_marker[] =
    "raphael-ios18-sm8150-cpu-module";

#include "sm8150_cpu_facts.h"

static const struct sm8150_cpu_topology cpu_topology[SM8150_CPU_CORE_COUNT] = {
    {
        0u, SM8150_CPU_CORE0_MPIDR,
        SM8150_CPU_CORE0_CLUSTER,
        SM8150_CPU_CORE0_CAPACITY_DMIPS_MHZ,
        SM8150_CPU_CORE0_FREQ_DOMAIN,
    },
    {
        1u, SM8150_CPU_CORE1_MPIDR,
        SM8150_CPU_CORE1_CLUSTER,
        SM8150_CPU_CORE1_CAPACITY_DMIPS_MHZ,
        SM8150_CPU_CORE1_FREQ_DOMAIN,
    },
    {
        2u, SM8150_CPU_CORE2_MPIDR,
        SM8150_CPU_CORE2_CLUSTER,
        SM8150_CPU_CORE2_CAPACITY_DMIPS_MHZ,
        SM8150_CPU_CORE2_FREQ_DOMAIN,
    },
    {
        3u, SM8150_CPU_CORE3_MPIDR,
        SM8150_CPU_CORE3_CLUSTER,
        SM8150_CPU_CORE3_CAPACITY_DMIPS_MHZ,
        SM8150_CPU_CORE3_FREQ_DOMAIN,
    },
    {
        4u, SM8150_CPU_CORE4_MPIDR,
        SM8150_CPU_CORE4_CLUSTER,
        SM8150_CPU_CORE4_CAPACITY_DMIPS_MHZ,
        SM8150_CPU_CORE4_FREQ_DOMAIN,
    },
    {
        5u, SM8150_CPU_CORE5_MPIDR,
        SM8150_CPU_CORE5_CLUSTER,
        SM8150_CPU_CORE5_CAPACITY_DMIPS_MHZ,
        SM8150_CPU_CORE5_FREQ_DOMAIN,
    },
    {
        6u, SM8150_CPU_CORE6_MPIDR,
        SM8150_CPU_CORE6_CLUSTER,
        SM8150_CPU_CORE6_CAPACITY_DMIPS_MHZ,
        SM8150_CPU_CORE6_FREQ_DOMAIN,
    },
    {
        7u, SM8150_CPU_CORE7_MPIDR,
        SM8150_CPU_CORE7_CLUSTER,
        SM8150_CPU_CORE7_CAPACITY_DMIPS_MHZ,
        SM8150_CPU_CORE7_FREQ_DOMAIN,
    },
};

struct cpu_state {
    bool initialized;
    struct sm8150_cpu_backend backend;
    uint32_t psci_version;
};

static struct cpu_state cpu_state;

static void cpu_reset_state(void)
{
    cpu_state.initialized = false;
    cpu_state.backend.ctx = NULL;
    cpu_state.backend.conduit = SM8150_CPU_CONDUIT_SMC;
    cpu_state.backend.psci_call = NULL;
    cpu_state.psci_version = 0u;
}

static enum sm8150_cpu_status psci_result_to_status(uint64_t result)
{
    int32_t code = (int32_t)(uint32_t)result;

    switch (code) {
    case SM8150_PSCI_RET_SUCCESS:
        return SM8150_CPU_OK;
    case SM8150_PSCI_RET_NOT_SUPPORTED:
        return SM8150_CPU_ERR_NOT_SUPPORTED;
    case SM8150_PSCI_RET_INVALID_PARAMS:
        return SM8150_CPU_ERR_INVALID_ARGUMENT;
    case SM8150_PSCI_RET_DENIED:
        return SM8150_CPU_ERR_DENIED;
    case SM8150_PSCI_RET_ALREADY_ON:
        return SM8150_CPU_ERR_ALREADY_ON;
    case SM8150_PSCI_RET_ON_PENDING:
        return SM8150_CPU_ERR_ON_PENDING;
    case SM8150_PSCI_RET_INTERNAL_FAILURE:
        return SM8150_CPU_ERR_INTERNAL;
    case SM8150_PSCI_RET_NOT_PRESENT:
        return SM8150_CPU_ERR_NOT_PRESENT;
    case SM8150_PSCI_RET_DISABLED:
        return SM8150_CPU_ERR_DISABLED;
    case SM8150_PSCI_RET_INVALID_ADDRESS:
        return SM8150_CPU_ERR_INVALID_ADDRESS;
    default:
        return SM8150_CPU_ERR_PSCI_ERROR;
    }
}

static enum sm8150_cpu_status invoke_initialized(uint32_t function_id,
                                                 uint64_t arg0,
                                                 uint64_t arg1,
                                                 uint64_t arg2,
                                                 uint64_t *result)
{
    if (!cpu_state.initialized) {
        return SM8150_CPU_ERR_NOT_INITIALIZED;
    }
    if (cpu_state.backend.psci_call(cpu_state.backend.ctx, function_id,
                                    arg0, arg1, arg2, result) != 0) {
        return SM8150_CPU_ERR_BACKEND;
    }
    return SM8150_CPU_OK;
}

static const struct sm8150_cpu_topology *topology_for_index(uint32_t index)
{
    if (index >= SM8150_CPU_CORE_COUNT) {
        return NULL;
    }
    return &cpu_topology[index];
}

enum sm8150_cpu_status sm8150_cpu_init(
    const struct sm8150_cpu_backend *backend)
{
    uint64_t result = 0u;
    uint32_t version;

    cpu_reset_state();
    if (backend == NULL || backend->psci_call == NULL) {
        return SM8150_CPU_ERR_INVALID_ARGUMENT;
    }
    if (backend->conduit != SM8150_CPU_CONDUIT_SMC) {
        return SM8150_CPU_ERR_NOT_SUPPORTED;
    }
    if (backend->psci_call(backend->ctx, SM8150_PSCI_FN_VERSION, 0u, 0u, 0u,
                           &result) != 0) {
        return SM8150_CPU_ERR_BACKEND;
    }
    if ((int32_t)(uint32_t)result < 0) {
        return psci_result_to_status(result);
    }
    version = (uint32_t)result;
    if (sm8150_psci_version_major(version) == 0u &&
        sm8150_psci_version_minor(version) < 2u) {
        return SM8150_CPU_ERR_PSCI_VERSION;
    }
    cpu_state.backend = *backend;
    cpu_state.psci_version = version;
    cpu_state.initialized = true;
    return SM8150_CPU_OK;
}

void sm8150_cpu_deinit(void)
{
    cpu_reset_state();
}

enum sm8150_cpu_status sm8150_cpu_psci_version(uint32_t *version)
{
    if (!cpu_state.initialized) {
        return SM8150_CPU_ERR_NOT_INITIALIZED;
    }
    if (version == NULL) {
        return SM8150_CPU_ERR_INVALID_ARGUMENT;
    }
    *version = cpu_state.psci_version;
    return SM8150_CPU_OK;
}

uint32_t sm8150_psci_version_major(uint32_t version)
{
    return version >> SM8150_PSCI_VERSION_MAJOR_SHIFT;
}

uint32_t sm8150_psci_version_minor(uint32_t version)
{
    return version & SM8150_PSCI_VERSION_MINOR_MASK;
}

uint32_t sm8150_cpu_core_count(void)
{
    return SM8150_CPU_CORE_COUNT;
}

uint32_t sm8150_cpu_cluster_count(void)
{
    return SM8150_CPU_CLUSTER_COUNT;
}

uint32_t sm8150_cpu_freq_domain_count(void)
{
    return SM8150_CPU_FREQ_DOMAIN_COUNT;
}

enum sm8150_cpu_status sm8150_cpu_get_topology(
    uint32_t index, struct sm8150_cpu_topology *out)
{
    const struct sm8150_cpu_topology *entry = topology_for_index(index);

    if (out == NULL) {
        return SM8150_CPU_ERR_INVALID_ARGUMENT;
    }
    if (entry == NULL) {
        return SM8150_CPU_ERR_INVALID_CORE;
    }
    *out = *entry;
    out->index = index;
    return SM8150_CPU_OK;
}

enum sm8150_cpu_status sm8150_cpu_index_to_mpidr(uint32_t index,
                                                  uint64_t *mpidr)
{
    const struct sm8150_cpu_topology *entry = topology_for_index(index);

    if (mpidr == NULL) {
        return SM8150_CPU_ERR_INVALID_ARGUMENT;
    }
    if (entry == NULL) {
        return SM8150_CPU_ERR_INVALID_CORE;
    }
    *mpidr = entry->mpidr;
    return SM8150_CPU_OK;
}

enum sm8150_cpu_status sm8150_cpu_mpidr_to_index(uint64_t mpidr,
                                                  uint32_t *index)
{
    uint32_t candidate;

    if (index == NULL) {
        return SM8150_CPU_ERR_INVALID_ARGUMENT;
    }
    for (candidate = 0u; candidate < SM8150_CPU_CORE_COUNT; candidate++) {
        if (cpu_topology[candidate].mpidr == mpidr) {
            *index = candidate;
            return SM8150_CPU_OK;
        }
    }
    return SM8150_CPU_ERR_INVALID_ARGUMENT;
}

enum sm8150_cpu_status sm8150_cpu_prepare_clocks(void)
{
    static const enum sm8150_clock_id cpuss_clocks[] = {
        SM8150_CLOCK_GCC_CPUSS_DVM_BUS,
        SM8150_CLOCK_GCC_CPUSS_GNOC,
        SM8150_CLOCK_GCC_CPUSS_RBCPR,
    };
    size_t index;

    if (!cpu_state.initialized) {
        return SM8150_CPU_ERR_NOT_INITIALIZED;
    }
    for (index = 0u; index < sizeof(cpuss_clocks) / sizeof(cpuss_clocks[0]);
         index++) {
        if (sm8150_clock_enable(cpuss_clocks[index]) !=
            SM8150_CLOCK_RPMH_OK) {
            return SM8150_CPU_ERR_CLOCK;
        }
    }
    return SM8150_CPU_OK;
}

enum sm8150_cpu_status sm8150_cpu_start_core(uint32_t index,
                                              uint64_t entry_point,
                                              uint64_t context_id)
{
    const struct sm8150_cpu_topology *entry;
    uint64_t result = 0u;
    enum sm8150_cpu_status status;

    if (!cpu_state.initialized) {
        return SM8150_CPU_ERR_NOT_INITIALIZED;
    }
    entry = topology_for_index(index);
    if (entry == NULL) {
        return SM8150_CPU_ERR_INVALID_CORE;
    }
    if (index == 0u) {
        return SM8150_CPU_ERR_BOOT_CORE;
    }
    if (entry_point == 0u) {
        return SM8150_CPU_ERR_INVALID_ARGUMENT;
    }
    status = invoke_initialized(SM8150_PSCI_FN_CPU_ON, entry->mpidr,
                                entry_point, context_id, &result);
    if (status != SM8150_CPU_OK) {
        return status;
    }
    return psci_result_to_status(result);
}

enum sm8150_cpu_status sm8150_cpu_start_secondaries(uint64_t entry_point,
                                                    uint64_t context_id,
                                                    uint32_t *started_mask)
{
    uint32_t mask = 0u;
    uint32_t index;

    if (!cpu_state.initialized) {
        return SM8150_CPU_ERR_NOT_INITIALIZED;
    }
    if (started_mask == NULL) {
        return SM8150_CPU_ERR_INVALID_ARGUMENT;
    }
    if (entry_point == 0u) {
        return SM8150_CPU_ERR_INVALID_ARGUMENT;
    }
    for (index = 1u; index < SM8150_CPU_CORE_COUNT; index++) {
        enum sm8150_cpu_status status =
            sm8150_cpu_start_core(index, entry_point, context_id);
        if (status != SM8150_CPU_OK) {
            *started_mask = mask;
            return status;
        }
        mask |= (uint32_t)1u << index;
    }
    *started_mask = mask;
    return SM8150_CPU_OK;
}

enum sm8150_cpu_status sm8150_cpu_affinity_info(
    uint32_t index, enum sm8150_cpu_affinity_state *state)
{
    const struct sm8150_cpu_topology *entry;
    uint64_t result = 0u;
    enum sm8150_cpu_status status;

    if (!cpu_state.initialized) {
        return SM8150_CPU_ERR_NOT_INITIALIZED;
    }
    entry = topology_for_index(index);
    if (entry == NULL) {
        return SM8150_CPU_ERR_INVALID_CORE;
    }
    if (state == NULL) {
        return SM8150_CPU_ERR_INVALID_ARGUMENT;
    }
    status = invoke_initialized(SM8150_PSCI_FN_AFFINITY_INFO, entry->mpidr,
                                0u, 0u, &result);
    if (status != SM8150_CPU_OK) {
        return status;
    }
    if ((int32_t)(uint32_t)result < 0) {
        return psci_result_to_status(result);
    }
    switch ((uint32_t)result) {
    case SM8150_PSCI_AFFINITY_ON:
        *state = SM8150_CPU_AFFINITY_ON;
        return SM8150_CPU_OK;
    case SM8150_PSCI_AFFINITY_OFF:
        *state = SM8150_CPU_AFFINITY_OFF;
        return SM8150_CPU_OK;
    case SM8150_PSCI_AFFINITY_ON_PENDING:
        *state = SM8150_CPU_AFFINITY_ON_PENDING;
        return SM8150_CPU_OK;
    default:
        return SM8150_CPU_ERR_PSCI_ERROR;
    }
}

static enum sm8150_cpu_status psci_system_call(uint32_t function_id)
{
    uint64_t result = 0u;
    enum sm8150_cpu_status status;

    status = invoke_initialized(function_id, 0u, 0u, 0u, &result);
    if (status != SM8150_CPU_OK) {
        return status;
    }
    return psci_result_to_status(result);
}

enum sm8150_cpu_status sm8150_cpu_system_off(void)
{
    return psci_system_call(SM8150_PSCI_FN_SYSTEM_OFF);
}

enum sm8150_cpu_status sm8150_cpu_system_reset(void)
{
    return psci_system_call(SM8150_PSCI_FN_SYSTEM_RESET);
}

int sm8150_cpu_platform_trigger(void *ctx, bool poweroff)
{
    enum sm8150_cpu_status status;

    (void)ctx;
    status = poweroff ? sm8150_cpu_system_off()
                      : sm8150_cpu_system_reset();
    return status == SM8150_CPU_OK ? 0 : 1;
}
