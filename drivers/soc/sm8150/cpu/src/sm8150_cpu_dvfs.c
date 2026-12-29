/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal SM8150/raphael qcom,cpufreq-hw OSM hardware DVFS core (T-M2-09).
 *
 * Hardware facts are mirrored in boards/raphael/board.toml [cpu.dvfs] and
 * include/sm8150_cpu_dvfs_facts.h; source citations live in
 * include/sm8150_cpu_dvfs.h and README.md. Portable C11 only: no MMIO, no
 * libc, no allocation and no locking. Kernel glue supplies the MMIO backend
 * and the runtime xo/alternate clock rates; all failures propagate
 * immediately with no retries, delays or fallbacks.
 */
#include "sm8150_cpu_dvfs.h"
#include "sm8150_cpu_dvfs_facts.h"
#include "sm8150_cpu.h"

_Static_assert(SM8150_CPU_FREQ_DOMAIN_COUNT <= SM8150_CPU_DVFS_MAX_DOMAINS,
               "DVFS domains exceed driver maximum");
_Static_assert(SM8150_CPU_DVFS_DOMAIN0_CORE_COUNT +
                       SM8150_CPU_DVFS_DOMAIN1_CORE_COUNT +
                       SM8150_CPU_DVFS_DOMAIN2_CORE_COUNT ==
                   SM8150_CPU_CORE_COUNT,
               "DVFS domain core counts must cover all CPU cores");

static const uint64_t domain0_opps[] = {
    SM8150_CPU_DVFS_DOMAIN0_OPP0_HZ,  SM8150_CPU_DVFS_DOMAIN0_OPP1_HZ,
    SM8150_CPU_DVFS_DOMAIN0_OPP2_HZ,  SM8150_CPU_DVFS_DOMAIN0_OPP3_HZ,
    SM8150_CPU_DVFS_DOMAIN0_OPP4_HZ,  SM8150_CPU_DVFS_DOMAIN0_OPP5_HZ,
    SM8150_CPU_DVFS_DOMAIN0_OPP6_HZ,  SM8150_CPU_DVFS_DOMAIN0_OPP7_HZ,
    SM8150_CPU_DVFS_DOMAIN0_OPP8_HZ,  SM8150_CPU_DVFS_DOMAIN0_OPP9_HZ,
    SM8150_CPU_DVFS_DOMAIN0_OPP10_HZ, SM8150_CPU_DVFS_DOMAIN0_OPP11_HZ,
    SM8150_CPU_DVFS_DOMAIN0_OPP12_HZ, SM8150_CPU_DVFS_DOMAIN0_OPP13_HZ,
    SM8150_CPU_DVFS_DOMAIN0_OPP14_HZ, SM8150_CPU_DVFS_DOMAIN0_OPP15_HZ,
    SM8150_CPU_DVFS_DOMAIN0_OPP16_HZ, SM8150_CPU_DVFS_DOMAIN0_OPP17_HZ,
};

static const uint64_t domain1_opps[] = {
    SM8150_CPU_DVFS_DOMAIN1_OPP0_HZ,  SM8150_CPU_DVFS_DOMAIN1_OPP1_HZ,
    SM8150_CPU_DVFS_DOMAIN1_OPP2_HZ,  SM8150_CPU_DVFS_DOMAIN1_OPP3_HZ,
    SM8150_CPU_DVFS_DOMAIN1_OPP4_HZ,  SM8150_CPU_DVFS_DOMAIN1_OPP5_HZ,
    SM8150_CPU_DVFS_DOMAIN1_OPP6_HZ,  SM8150_CPU_DVFS_DOMAIN1_OPP7_HZ,
    SM8150_CPU_DVFS_DOMAIN1_OPP8_HZ,  SM8150_CPU_DVFS_DOMAIN1_OPP9_HZ,
    SM8150_CPU_DVFS_DOMAIN1_OPP10_HZ, SM8150_CPU_DVFS_DOMAIN1_OPP11_HZ,
    SM8150_CPU_DVFS_DOMAIN1_OPP12_HZ, SM8150_CPU_DVFS_DOMAIN1_OPP13_HZ,
    SM8150_CPU_DVFS_DOMAIN1_OPP14_HZ, SM8150_CPU_DVFS_DOMAIN1_OPP15_HZ,
    SM8150_CPU_DVFS_DOMAIN1_OPP16_HZ,
};

static const uint64_t domain2_opps[] = {
    SM8150_CPU_DVFS_DOMAIN2_OPP0_HZ,  SM8150_CPU_DVFS_DOMAIN2_OPP1_HZ,
    SM8150_CPU_DVFS_DOMAIN2_OPP2_HZ,  SM8150_CPU_DVFS_DOMAIN2_OPP3_HZ,
    SM8150_CPU_DVFS_DOMAIN2_OPP4_HZ,  SM8150_CPU_DVFS_DOMAIN2_OPP5_HZ,
    SM8150_CPU_DVFS_DOMAIN2_OPP6_HZ,  SM8150_CPU_DVFS_DOMAIN2_OPP7_HZ,
    SM8150_CPU_DVFS_DOMAIN2_OPP8_HZ,  SM8150_CPU_DVFS_DOMAIN2_OPP9_HZ,
    SM8150_CPU_DVFS_DOMAIN2_OPP10_HZ, SM8150_CPU_DVFS_DOMAIN2_OPP11_HZ,
    SM8150_CPU_DVFS_DOMAIN2_OPP12_HZ, SM8150_CPU_DVFS_DOMAIN2_OPP13_HZ,
    SM8150_CPU_DVFS_DOMAIN2_OPP14_HZ, SM8150_CPU_DVFS_DOMAIN2_OPP15_HZ,
    SM8150_CPU_DVFS_DOMAIN2_OPP16_HZ, SM8150_CPU_DVFS_DOMAIN2_OPP17_HZ,
    SM8150_CPU_DVFS_DOMAIN2_OPP18_HZ, SM8150_CPU_DVFS_DOMAIN2_OPP19_HZ,
};

_Static_assert(sizeof(domain0_opps) / sizeof(domain0_opps[0]) ==
                   SM8150_CPU_DVFS_DOMAIN0_OPP_COUNT,
               "domain0 OPP count mismatch");
_Static_assert(sizeof(domain1_opps) / sizeof(domain1_opps[0]) ==
                   SM8150_CPU_DVFS_DOMAIN1_OPP_COUNT,
               "domain1 OPP count mismatch");
_Static_assert(sizeof(domain2_opps) / sizeof(domain2_opps[0]) ==
                   SM8150_CPU_DVFS_DOMAIN2_OPP_COUNT,
               "domain2 OPP count mismatch");

struct sm8150_cpu_dvfs_fact_domain {
    uint32_t base;
    uint32_t size;
    uint32_t core_count;
};

static const struct sm8150_cpu_dvfs_fact_domain domain_facts[] = {
    {
        SM8150_CPU_DVFS_DOMAIN0_BASE,
        SM8150_CPU_DVFS_DOMAIN0_SIZE,
        SM8150_CPU_DVFS_DOMAIN0_CORE_COUNT,
    },
    {
        SM8150_CPU_DVFS_DOMAIN1_BASE,
        SM8150_CPU_DVFS_DOMAIN1_SIZE,
        SM8150_CPU_DVFS_DOMAIN1_CORE_COUNT,
    },
    {
        SM8150_CPU_DVFS_DOMAIN2_BASE,
        SM8150_CPU_DVFS_DOMAIN2_SIZE,
        SM8150_CPU_DVFS_DOMAIN2_CORE_COUNT,
    },
};

_Static_assert(sizeof(domain_facts) / sizeof(domain_facts[0]) ==
                   SM8150_CPU_FREQ_DOMAIN_COUNT,
               "DVFS domain fact count mismatch");

struct dvfs_state {
    bool initialized;
    struct sm8150_cpu_dvfs_backend backend;
};

static struct dvfs_state dvfs_state;

static void dvfs_reset_state(void)
{
    dvfs_state.initialized = false;
    dvfs_state.backend.ctx = NULL;
    dvfs_state.backend.mmio_read32 = NULL;
    dvfs_state.backend.mmio_write32 = NULL;
}

static bool opp_array_for_domain(uint32_t domain, const uint64_t **array,
                                 uint32_t *count)
{
    switch (domain) {
    case 0u:
        *array = domain0_opps;
        *count = SM8150_CPU_DVFS_DOMAIN0_OPP_COUNT;
        return true;
    case 1u:
        *array = domain1_opps;
        *count = SM8150_CPU_DVFS_DOMAIN1_OPP_COUNT;
        return true;
    case 2u:
        *array = domain2_opps;
        *count = SM8150_CPU_DVFS_DOMAIN2_OPP_COUNT;
        return true;
    default:
        return false;
    }
}

static bool opp_array_valid(const uint64_t *array, uint32_t count)
{
    uint32_t index;
    uint64_t previous = 0u;

    if (count == 0u || count > SM8150_CPU_DVFS_LUT_MAX_ENTRIES) {
        return false;
    }
    for (index = 0u; index < count; index++) {
        uint64_t frequency_hz = array[index];

        if (frequency_hz == 0u || frequency_hz <= previous) {
            return false;
        }
        previous = frequency_hz;
    }
    return true;
}

static bool domain_opp_table_valid(uint32_t domain, uint32_t *count)
{
    const uint64_t *array = NULL;
    uint32_t local_count = 0u;

    if (domain >= SM8150_CPU_FREQ_DOMAIN_COUNT ||
        !opp_array_for_domain(domain, &array, &local_count) ||
        !opp_array_valid(array, local_count)) {
        return false;
    }
    if (count != NULL) {
        *count = local_count;
    }
    return true;
}

static bool domain_facts_valid(uint32_t domain)
{
    const struct sm8150_cpu_dvfs_fact_domain *fact;
    uint64_t span_end;
    uint32_t opp_count = 0u;

    if (domain >= SM8150_CPU_FREQ_DOMAIN_COUNT ||
        domain >= sizeof(domain_facts) / sizeof(domain_facts[0])) {
        return false;
    }
    fact = &domain_facts[domain];
    if (fact->size < 4u ||
        fact->core_count == 0u || fact->core_count > SM8150_CPU_CORE_COUNT) {
        return false;
    }
    if ((uint64_t)fact->base + (uint64_t)fact->size - 1u > 0xffffffffull) {
        return false;
    }
    if (SM8150_CPU_DVFS_LUT_MAX_ENTRIES == 0u ||
        SM8150_CPU_DVFS_LUT_ROW_SIZE == 0u ||
        SM8150_CPU_DVFS_CLK_HW_DIV == 0u ||
        SM8150_CPU_DVFS_LUT_L_VAL_MASK == 0u) {
        return false;
    }
    if ((uint64_t)SM8150_CPU_DVFS_REG_ENABLE + 4u > fact->size ||
        (uint64_t)SM8150_CPU_DVFS_REG_DCVS_CTRL + 4u > fact->size ||
        (uint64_t)SM8150_CPU_DVFS_REG_PERF_STATE + 4u > fact->size) {
        return false;
    }
    span_end = (uint64_t)SM8150_CPU_DVFS_REG_FREQ_LUT +
               (uint64_t)(SM8150_CPU_DVFS_LUT_MAX_ENTRIES - 1u) *
                   (uint64_t)SM8150_CPU_DVFS_LUT_ROW_SIZE +
               4u;
    if (span_end > fact->size) {
        return false;
    }
    span_end = (uint64_t)SM8150_CPU_DVFS_REG_VOLT_LUT +
               (uint64_t)(SM8150_CPU_DVFS_LUT_MAX_ENTRIES - 1u) *
                   (uint64_t)SM8150_CPU_DVFS_LUT_ROW_SIZE +
               4u;
    if (span_end > fact->size) {
        return false;
    }
    span_end = (uint64_t)SM8150_CPU_DVFS_REG_PERF_STATE +
               (uint64_t)(fact->core_count - 1u) *
                   SM8150_CPU_DVFS_PERF_STATE_STRIDE +
               4u;
    if (span_end > fact->size) {
        return false;
    }
    if (!domain_opp_table_valid(domain, &opp_count)) {
        return false;
    }
    return true;
}

static bool all_facts_valid(void)
{
    uint32_t domain;

    for (domain = 0u; domain < SM8150_CPU_FREQ_DOMAIN_COUNT; domain++) {
        if (!domain_facts_valid(domain)) {
            return false;
        }
    }
    return true;
}

static enum sm8150_cpu_dvfs_status require_initialized(void)
{
    if (!dvfs_state.initialized ||
        dvfs_state.backend.mmio_read32 == NULL ||
        dvfs_state.backend.mmio_write32 == NULL) {
        return SM8150_CPU_DVFS_ERR_NOT_INITIALIZED;
    }
    return SM8150_CPU_DVFS_OK;
}

static enum sm8150_cpu_dvfs_status mmio_read32(uint32_t address,
                                               uint32_t *value)
{
    if (dvfs_state.backend.mmio_read32(dvfs_state.backend.ctx, address,
                                       value) != 0) {
        return SM8150_CPU_DVFS_ERR_TRANSPORT;
    }
    return SM8150_CPU_DVFS_OK;
}

static enum sm8150_cpu_dvfs_status mmio_write32(uint32_t address,
                                                uint32_t value)
{
    if (dvfs_state.backend.mmio_write32(dvfs_state.backend.ctx, address,
                                        value) != 0) {
        return SM8150_CPU_DVFS_ERR_TRANSPORT;
    }
    return SM8150_CPU_DVFS_OK;
}

static enum sm8150_cpu_dvfs_status decode_row(
    uint32_t freq_lut, uint32_t volt_lut,
    const struct sm8150_cpu_dvfs_clocks *clocks,
    struct sm8150_cpu_dvfs_decoded *out)
{
    uint32_t source;
    uint32_t l_value;
    uint32_t core_count;
    uint32_t volt_raw;
    uint64_t frequency_khz;
    uint64_t frequency_hz;
    uint64_t voltage_uv;

    if (clocks == NULL || out == NULL) {
        return SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT;
    }
    if (clocks->xo_hz == 0u || clocks->alternate_hz == 0u) {
        return SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT;
    }
    if (SM8150_CPU_DVFS_LUT_L_VAL_MASK == 0u ||
        SM8150_CPU_DVFS_CLK_HW_DIV == 0u) {
        return SM8150_CPU_DVFS_ERR_INVALID_TABLE;
    }
    source = (freq_lut >> SM8150_CPU_DVFS_LUT_SRC_SHIFT) &
             SM8150_CPU_DVFS_LUT_SRC_MASK;
    l_value = (freq_lut >> SM8150_CPU_DVFS_LUT_L_VAL_SHIFT) &
              SM8150_CPU_DVFS_LUT_L_VAL_MASK;
    core_count = (freq_lut >> SM8150_CPU_DVFS_LUT_CORE_COUNT_SHIFT) &
                 SM8150_CPU_DVFS_LUT_CORE_COUNT_MASK;
    volt_raw = (volt_lut >> SM8150_CPU_DVFS_LUT_VOLT_SHIFT) &
               SM8150_CPU_DVFS_LUT_VOLT_MASK;
    if (clocks->xo_hz > UINT64_MAX / (uint64_t)SM8150_CPU_DVFS_LUT_L_VAL_MASK) {
        return SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT;
    }
    if (source != 0u) {
        frequency_khz = (clocks->xo_hz * (uint64_t)l_value) / 1000u;
    } else {
        frequency_khz =
            (clocks->alternate_hz / SM8150_CPU_DVFS_CLK_HW_DIV) / 1000u;
    }
    if (frequency_khz > UINT64_MAX / 1000u) {
        return SM8150_CPU_DVFS_ERR_LUT_INVALID;
    }
    frequency_hz = frequency_khz * 1000u;
    voltage_uv = (uint64_t)volt_raw * SM8150_CPU_DVFS_VOLT_UV_PER_LSB;
    if (frequency_hz == 0u || voltage_uv > UINT32_MAX) {
        return SM8150_CPU_DVFS_ERR_LUT_INVALID;
    }
    out->source = source;
    out->l_value = l_value;
    out->core_count = core_count;
    out->frequency_hz = frequency_hz;
    out->voltage_uv = (uint32_t)voltage_uv;
    return SM8150_CPU_DVFS_OK;
}

static bool lut_structure_valid(const struct sm8150_cpu_dvfs_lut *lut)
{
    uint32_t index;
    uint32_t previous_row = 0u;
    uint64_t previous_frequency = 0u;

    if (lut == NULL || lut->count == 0u ||
        lut->count > SM8150_CPU_DVFS_LUT_MAX_ENTRIES) {
        return false;
    }
    for (index = 0u; index < lut->count; index++) {
        const struct sm8150_cpu_dvfs_lut_entry *entry = &lut->entries[index];

        if (entry->row_index >= SM8150_CPU_DVFS_LUT_MAX_ENTRIES) {
            return false;
        }
        if (index > 0u && entry->row_index <= previous_row) {
            return false;
        }
        if (entry->frequency_hz == 0u ||
            entry->frequency_hz <= previous_frequency) {
            return false;
        }
        if ((uint64_t)entry->voltage_uv >
            (uint64_t)SM8150_CPU_DVFS_LUT_VOLT_MASK *
                SM8150_CPU_DVFS_VOLT_UV_PER_LSB) {
            return false;
        }
        previous_row = entry->row_index;
        previous_frequency = entry->frequency_hz;
    }
    return true;
}

static bool domain_contains_frequency(uint32_t domain, uint64_t frequency_hz)
{
    const uint64_t *array = NULL;
    uint32_t count = 0u;
    uint32_t index;

    if (!opp_array_for_domain(domain, &array, &count)) {
        return false;
    }
    for (index = 0u; index < count; index++) {
        if (array[index] == frequency_hz) {
            return true;
        }
    }
    return false;
}

enum sm8150_cpu_dvfs_status sm8150_cpu_dvfs_init(
    const struct sm8150_cpu_dvfs_backend *backend)
{
    dvfs_reset_state();
    if (backend == NULL || backend->mmio_read32 == NULL ||
        backend->mmio_write32 == NULL) {
        return SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT;
    }
    if (!all_facts_valid()) {
        return SM8150_CPU_DVFS_ERR_INVALID_TABLE;
    }
    dvfs_state.backend = *backend;
    dvfs_state.initialized = true;
    return SM8150_CPU_DVFS_OK;
}

void sm8150_cpu_dvfs_deinit(void)
{
    dvfs_reset_state();
}

enum sm8150_cpu_dvfs_status sm8150_cpu_dvfs_get_domain(
    uint32_t domain, struct sm8150_cpu_dvfs_domain *out)
{
    if (out == NULL) {
        return SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT;
    }
    if (domain >= SM8150_CPU_FREQ_DOMAIN_COUNT) {
        return SM8150_CPU_DVFS_ERR_INVALID_DOMAIN;
    }
    if (!domain_facts_valid(domain)) {
        return SM8150_CPU_DVFS_ERR_INVALID_TABLE;
    }
    out->index = domain;
    out->base = domain_facts[domain].base;
    out->size = domain_facts[domain].size;
    out->core_count = domain_facts[domain].core_count;
    return SM8150_CPU_DVFS_OK;
}

enum sm8150_cpu_dvfs_status sm8150_cpu_dvfs_opp_count(uint32_t domain,
                                                       uint32_t *count)
{
    uint32_t local_count = 0u;

    if (count == NULL) {
        return SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT;
    }
    if (domain >= SM8150_CPU_FREQ_DOMAIN_COUNT) {
        return SM8150_CPU_DVFS_ERR_INVALID_DOMAIN;
    }
    if (!domain_opp_table_valid(domain, &local_count)) {
        return SM8150_CPU_DVFS_ERR_INVALID_TABLE;
    }
    *count = local_count;
    return SM8150_CPU_DVFS_OK;
}

enum sm8150_cpu_dvfs_status sm8150_cpu_dvfs_get_opp(
    uint32_t domain, uint32_t index, struct sm8150_cpu_dvfs_opp *out)
{
    const uint64_t *array = NULL;
    uint32_t count = 0u;

    if (out == NULL) {
        return SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT;
    }
    if (domain >= SM8150_CPU_FREQ_DOMAIN_COUNT) {
        return SM8150_CPU_DVFS_ERR_INVALID_DOMAIN;
    }
    if (!domain_opp_table_valid(domain, &count)) {
        return SM8150_CPU_DVFS_ERR_INVALID_TABLE;
    }
    if (index >= count || !opp_array_for_domain(domain, &array, &count)) {
        return SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT;
    }
    out->frequency_hz = array[index];
    return SM8150_CPU_DVFS_OK;
}

enum sm8150_cpu_dvfs_status sm8150_cpu_dvfs_select_opp(
    uint32_t domain, uint64_t frequency_hz, uint32_t *index)
{
    const uint64_t *array = NULL;
    uint32_t count = 0u;
    uint32_t candidate;

    if (index == NULL || frequency_hz == 0u) {
        return SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT;
    }
    if (domain >= SM8150_CPU_FREQ_DOMAIN_COUNT) {
        return SM8150_CPU_DVFS_ERR_INVALID_DOMAIN;
    }
    if (!domain_opp_table_valid(domain, &count) ||
        !opp_array_for_domain(domain, &array, &count)) {
        return SM8150_CPU_DVFS_ERR_INVALID_TABLE;
    }
    for (candidate = 0u; candidate < count; candidate++) {
        if (array[candidate] == frequency_hz) {
            *index = candidate;
            return SM8150_CPU_DVFS_OK;
        }
    }
    return SM8150_CPU_DVFS_ERR_UNSUPPORTED_FREQ;
}

enum sm8150_cpu_dvfs_status sm8150_cpu_dvfs_validate_opp_table(
    const struct sm8150_cpu_dvfs_opp *opps, size_t count)
{
    size_t index;
    uint64_t previous = 0u;

    if (opps == NULL) {
        return SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT;
    }
    if (count == 0u || count > SM8150_CPU_DVFS_LUT_MAX_ENTRIES) {
        return SM8150_CPU_DVFS_ERR_INVALID_TABLE;
    }
    for (index = 0u; index < count; index++) {
        uint64_t frequency_hz = opps[index].frequency_hz;

        if (frequency_hz == 0u || frequency_hz <= previous) {
            return SM8150_CPU_DVFS_ERR_INVALID_TABLE;
        }
        previous = frequency_hz;
    }
    return SM8150_CPU_DVFS_OK;
}

enum sm8150_cpu_dvfs_status sm8150_cpu_dvfs_decode_lut_entry(
    uint32_t freq_lut, uint32_t volt_lut,
    const struct sm8150_cpu_dvfs_clocks *clocks,
    struct sm8150_cpu_dvfs_decoded *out)
{
    return decode_row(freq_lut, volt_lut, clocks, out);
}

enum sm8150_cpu_dvfs_status sm8150_cpu_dvfs_select_frequency(
    const struct sm8150_cpu_dvfs_lut *lut, uint64_t frequency_hz,
    uint32_t *row_index)
{
    uint32_t index;

    if (lut == NULL || row_index == NULL || frequency_hz == 0u) {
        return SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT;
    }
    if (!lut_structure_valid(lut)) {
        return SM8150_CPU_DVFS_ERR_INVALID_TABLE;
    }
    for (index = 0u; index < lut->count; index++) {
        if (lut->entries[index].frequency_hz == frequency_hz) {
            *row_index = lut->entries[index].row_index;
            return SM8150_CPU_DVFS_OK;
        }
    }
    return SM8150_CPU_DVFS_ERR_UNSUPPORTED_FREQ;
}

enum sm8150_cpu_dvfs_status sm8150_cpu_dvfs_probe_domain(
    uint32_t domain, struct sm8150_cpu_dvfs_domain_info *out)
{
    enum sm8150_cpu_dvfs_status status;
    uint32_t base;
    uint32_t value = 0u;
    struct sm8150_cpu_dvfs_domain_info info;

    status = require_initialized();
    if (status != SM8150_CPU_DVFS_OK) {
        return status;
    }
    if (out == NULL) {
        return SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT;
    }
    if (domain >= SM8150_CPU_FREQ_DOMAIN_COUNT) {
        return SM8150_CPU_DVFS_ERR_INVALID_DOMAIN;
    }
    if (!domain_facts_valid(domain)) {
        return SM8150_CPU_DVFS_ERR_INVALID_TABLE;
    }
    base = domain_facts[domain].base;
    status = mmio_read32(base + SM8150_CPU_DVFS_REG_ENABLE, &value);
    if (status != SM8150_CPU_DVFS_OK) {
        return status;
    }
    if (((value >> SM8150_CPU_DVFS_ENABLE_BIT) & 1u) == 0u) {
        return SM8150_CPU_DVFS_ERR_NOT_ENABLED;
    }
    status = mmio_read32(base + SM8150_CPU_DVFS_REG_DCVS_CTRL, &value);
    if (status != SM8150_CPU_DVFS_OK) {
        return status;
    }
    info.index = domain;
    info.core_count = domain_facts[domain].core_count;
    info.per_core_dcvs =
        ((value >> SM8150_CPU_DVFS_PER_CORE_DCVS_BIT) & 1u) != 0u;
    *out = info;
    return SM8150_CPU_DVFS_OK;
}

enum sm8150_cpu_dvfs_status sm8150_cpu_dvfs_get_perf_state(
    uint32_t domain, uint32_t *index)
{
    enum sm8150_cpu_dvfs_status status;
    uint32_t raw = 0u;
    uint32_t clamped;

    status = require_initialized();
    if (status != SM8150_CPU_DVFS_OK) {
        return status;
    }
    if (index == NULL) {
        return SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT;
    }
    if (domain >= SM8150_CPU_FREQ_DOMAIN_COUNT) {
        return SM8150_CPU_DVFS_ERR_INVALID_DOMAIN;
    }
    if (!domain_facts_valid(domain)) {
        return SM8150_CPU_DVFS_ERR_INVALID_TABLE;
    }
    status = mmio_read32(domain_facts[domain].base +
                             SM8150_CPU_DVFS_REG_PERF_STATE,
                         &raw);
    if (status != SM8150_CPU_DVFS_OK) {
        return status;
    }
    clamped = raw;
    if (clamped > SM8150_CPU_DVFS_LUT_MAX_ENTRIES - 1u) {
        clamped = SM8150_CPU_DVFS_LUT_MAX_ENTRIES - 1u;
    }
    *index = clamped;
    return SM8150_CPU_DVFS_OK;
}

enum sm8150_cpu_dvfs_status sm8150_cpu_dvfs_read_lut(
    uint32_t domain, const struct sm8150_cpu_dvfs_clocks *clocks,
    struct sm8150_cpu_dvfs_lut *out)
{
    enum sm8150_cpu_dvfs_status status;
    struct sm8150_cpu_dvfs_lut result;
    uint32_t base;
    uint32_t row;
    uint64_t previous_frequency = 0u;
    uint32_t previous_index = 0u;
    bool previous_invalid = false;

    status = require_initialized();
    if (status != SM8150_CPU_DVFS_OK) {
        return status;
    }
    if (out == NULL || clocks == NULL) {
        return SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT;
    }
    if (clocks->xo_hz == 0u || clocks->alternate_hz == 0u) {
        return SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT;
    }
    if (domain >= SM8150_CPU_FREQ_DOMAIN_COUNT) {
        return SM8150_CPU_DVFS_ERR_INVALID_DOMAIN;
    }
    if (!domain_facts_valid(domain)) {
        return SM8150_CPU_DVFS_ERR_INVALID_TABLE;
    }
    base = domain_facts[domain].base;
    result.count = 0u;
    for (row = 0u; row < SM8150_CPU_DVFS_LUT_MAX_ENTRIES; row++) {
        uint32_t freq_word = 0u;
        uint32_t volt_word = 0u;
        struct sm8150_cpu_dvfs_decoded decoded;

        status = mmio_read32(
            base + SM8150_CPU_DVFS_REG_FREQ_LUT +
                row * SM8150_CPU_DVFS_LUT_ROW_SIZE,
            &freq_word);
        if (status != SM8150_CPU_DVFS_OK) {
            return status;
        }
        status = mmio_read32(
            base + SM8150_CPU_DVFS_REG_VOLT_LUT +
                row * SM8150_CPU_DVFS_LUT_ROW_SIZE,
            &volt_word);
        if (status != SM8150_CPU_DVFS_OK) {
            return status;
        }
        status = decode_row(freq_word, volt_word, clocks, &decoded);
        if (status != SM8150_CPU_DVFS_OK) {
            return status;
        }
        if (row > 0u && decoded.frequency_hz == previous_frequency) {
            if (previous_invalid) {
                if (result.count >= SM8150_CPU_DVFS_LUT_MAX_ENTRIES) {
                    return SM8150_CPU_DVFS_ERR_LUT_INVALID;
                }
                result.entries[result.count].row_index = previous_index;
                result.entries[result.count].frequency_hz = previous_frequency;
                result.entries[result.count].voltage_uv = decoded.voltage_uv;
                result.entries[result.count].boost = true;
                result.count++;
            }
            break;
        }
        if (decoded.frequency_hz != previous_frequency &&
            decoded.core_count != SM8150_CPU_DVFS_LUT_TURBO_IND) {
            if (result.count >= SM8150_CPU_DVFS_LUT_MAX_ENTRIES) {
                return SM8150_CPU_DVFS_ERR_LUT_INVALID;
            }
            result.entries[result.count].row_index = row;
            result.entries[result.count].frequency_hz = decoded.frequency_hz;
            result.entries[result.count].voltage_uv = decoded.voltage_uv;
            result.entries[result.count].boost = false;
            result.count++;
            previous_invalid = false;
        } else if (decoded.core_count == SM8150_CPU_DVFS_LUT_TURBO_IND) {
            previous_invalid = true;
        }
        previous_frequency = decoded.frequency_hz;
        previous_index = row;
    }
    if (result.count == 0u || !lut_structure_valid(&result)) {
        return SM8150_CPU_DVFS_ERR_LUT_INVALID;
    }
    out->count = result.count;
    for (row = 0u; row < result.count; row++) {
        out->entries[row] = result.entries[row];
    }
    return SM8150_CPU_DVFS_OK;
}

enum sm8150_cpu_dvfs_status sm8150_cpu_dvfs_validate_lut(
    uint32_t domain, const struct sm8150_cpu_dvfs_lut *lut)
{
    uint32_t index;

    if (lut == NULL) {
        return SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT;
    }
    if (domain >= SM8150_CPU_FREQ_DOMAIN_COUNT) {
        return SM8150_CPU_DVFS_ERR_INVALID_DOMAIN;
    }
    if (!domain_facts_valid(domain)) {
        return SM8150_CPU_DVFS_ERR_INVALID_TABLE;
    }
    if (!lut_structure_valid(lut)) {
        return SM8150_CPU_DVFS_ERR_INVALID_TABLE;
    }
    for (index = 0u; index < lut->count; index++) {
        if (!domain_contains_frequency(domain,
                                       lut->entries[index].frequency_hz)) {
            return SM8150_CPU_DVFS_ERR_OPP_MISMATCH;
        }
    }
    return SM8150_CPU_DVFS_OK;
}

enum sm8150_cpu_dvfs_status sm8150_cpu_dvfs_write_perf_state(
    uint32_t domain, uint32_t row_index, bool per_core_dcvs)
{
    enum sm8150_cpu_dvfs_status status;
    uint32_t base;
    uint32_t core;
    uint32_t address;

    status = require_initialized();
    if (status != SM8150_CPU_DVFS_OK) {
        return status;
    }
    if (domain >= SM8150_CPU_FREQ_DOMAIN_COUNT) {
        return SM8150_CPU_DVFS_ERR_INVALID_DOMAIN;
    }
    if (!domain_facts_valid(domain)) {
        return SM8150_CPU_DVFS_ERR_INVALID_TABLE;
    }
    if (row_index >= SM8150_CPU_DVFS_LUT_MAX_ENTRIES) {
        return SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT;
    }
    base = domain_facts[domain].base;
    address = base + SM8150_CPU_DVFS_REG_PERF_STATE;
    status = mmio_write32(address, row_index);
    if (status != SM8150_CPU_DVFS_OK) {
        return status;
    }
    if (per_core_dcvs) {
        for (core = 1u; core < domain_facts[domain].core_count; core++) {
            address = base + SM8150_CPU_DVFS_REG_PERF_STATE +
                      core * SM8150_CPU_DVFS_PERF_STATE_STRIDE;
            status = mmio_write32(address, row_index);
            if (status != SM8150_CPU_DVFS_OK) {
                return status;
            }
        }
    }
    return SM8150_CPU_DVFS_OK;
}
