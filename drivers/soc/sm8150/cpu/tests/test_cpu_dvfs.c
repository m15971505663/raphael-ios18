/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for the SM8150/raphael qcom,cpufreq-hw OSM hardware DVFS core.
 *
 * Each check names the defect it catches:
 *   - domain base/size/core-count mapping or OPP table frequencies drifting
 *     from the pinned sm8150.dtsi facts;
 *   - invalid domain/index/frequency accepted or outputs modified on failure;
 *   - init accepting NULL callbacks or hardware functions running before init;
 *   - LUT bitfield decode (source/l_value/core_count/voltage), clock-rate
 *     formula or zero-frequency/overflow handling wrong;
 *   - LUT read not stopping at duplicate end marker, not promoting a turbo
 *     row to boost, accepting unsorted/empty tables or swallowing read errors;
 *   - LUT/OPP cross-validation accepting unsupported frequencies;
 *   - probe/get_perf_state wrong enable/DCVS bits, perf-state clamp or error
 *     propagation;
 *   - perf-state write using the wrong address/value, ignoring per-core DCVS
 *     stride/core count, continuing after a write error or accepting an
 *     out-of-range index.
 */
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "sm8150_cpu_dvfs.h"

#define MOCK_REGION_SIZE 0x1400u
#define MOCK_WORD_COUNT (MOCK_REGION_SIZE / 4u)
#define MAX_ACCESSES 256u

static const uint32_t expected_bases[3] = {
    0x18323000u, 0x18325800u, 0x18327800u,
};
static const uint32_t expected_core_counts[3] = { 4u, 3u, 1u };

static const uint64_t expected_opps[3][20] = {
    {
        300000000ull,  403200000ull,  499200000ull,  576000000ull,
        672000000ull,  768000000ull,  844800000ull,  940800000ull,
        1036800000ull, 1113600000ull, 1209600000ull, 1305600000ull,
        1382400000ull, 1478400000ull, 1555200000ull, 1632000000ull,
        1708800000ull, 1785600000ull,
    },
    {
        710400000ull,  825600000ull,  940800000ull,  1056000000ull,
        1171200000ull, 1286400000ull, 1401600000ull, 1497600000ull,
        1612800000ull, 1708800000ull, 1804800000ull, 1920000000ull,
        2016000000ull, 2131200000ull, 2227200000ull, 2323200000ull,
        2419200000ull,
    },
    {
        825600000ull,  940800000ull,  1056000000ull, 1171200000ull,
        1286400000ull, 1401600000ull, 1497600000ull, 1612800000ull,
        1708800000ull, 1804800000ull, 1920000000ull, 2016000000ull,
        2131200000ull, 2227200000ull, 2323200000ull, 2419200000ull,
        2534400000ull, 2649600000ull, 2745600000ull, 2841600000ull,
    },
};
static const uint32_t expected_opp_counts[3] = { 18u, 17u, 20u };

struct mock_access {
    bool write;
    uint32_t address;
    uint32_t value;
};

struct mock_dvfs {
    uint32_t regs[3][MOCK_WORD_COUNT];
    struct mock_access accesses[MAX_ACCESSES];
    size_t access_count;
    bool fail_reads;
    uint32_t fail_read_address;
    bool fail_writes;
    uint32_t fail_write_address;
};

static struct mock_dvfs mock;
static struct sm8150_cpu_dvfs_backend backend;
static const struct sm8150_cpu_dvfs_clocks clocks = {
    19200000ull, 600000000ull,
};
static int failures;

static void check(int condition, const char *defect)
{
    if (!condition) {
        fprintf(stderr, "FAIL: %s\n", defect);
        failures++;
    }
}

static void record_access(bool write, uint32_t address, uint32_t value)
{
    if (mock.access_count < MAX_ACCESSES) {
        mock.accesses[mock.access_count].write = write;
        mock.accesses[mock.access_count].address = address;
        mock.accesses[mock.access_count].value = value;
        mock.access_count++;
    }
}

static bool mock_lookup(uint32_t address, uint32_t *domain, uint32_t *offset)
{
    uint32_t candidate;

    for (candidate = 0u; candidate < 3u; candidate++) {
        uint32_t base = expected_bases[candidate];

        if (address >= base && address - base < MOCK_REGION_SIZE &&
            ((address - base) % 4u) == 0u) {
            *domain = candidate;
            *offset = address - base;
            return true;
        }
    }
    return false;
}

static int mock_mmio_read(void *ctx, uint32_t address, uint32_t *value)
{
    struct mock_dvfs *m = (struct mock_dvfs *)ctx;
    uint32_t domain = 0u;
    uint32_t offset = 0u;

    record_access(false, address, 0u);
    if (m->fail_reads &&
        (m->fail_read_address == UINT32_MAX ||
         m->fail_read_address == address)) {
        return 1;
    }
    if (!mock_lookup(address, &domain, &offset)) {
        return 1;
    }
    *value = m->regs[domain][offset / 4u];
    return 0;
}

static int mock_mmio_write(void *ctx, uint32_t address, uint32_t value)
{
    struct mock_dvfs *m = (struct mock_dvfs *)ctx;
    uint32_t domain = 0u;
    uint32_t offset = 0u;

    record_access(true, address, value);
    if (m->fail_writes &&
        (m->fail_write_address == UINT32_MAX ||
         m->fail_write_address == address)) {
        return 1;
    }
    if (!mock_lookup(address, &domain, &offset)) {
        return 1;
    }
    m->regs[domain][offset / 4u] = value;
    return 0;
}

static void mock_reset(void)
{
    memset(&mock, 0, sizeof mock);
    mock.fail_read_address = UINT32_MAX;
    mock.fail_write_address = UINT32_MAX;
    backend.ctx = &mock;
    backend.mmio_read32 = mock_mmio_read;
    backend.mmio_write32 = mock_mmio_write;
}

static void put_word(uint32_t domain, uint32_t offset, uint32_t value)
{
    mock.regs[domain][offset / 4u] = value;
}

static uint32_t get_word(uint32_t domain, uint32_t offset)
{
    return mock.regs[domain][offset / 4u];
}

static uint32_t freq_word(uint32_t src, uint32_t lval, uint32_t core_count)
{
    return ((src & 0x3u) << 30) | ((core_count & 0x7u) << 16) |
           (lval & 0xffu);
}

static uint32_t volt_word(uint32_t raw)
{
    return raw & 0xfffu;
}

static void put_lut_row(uint32_t domain, uint32_t row, uint32_t freq,
                        uint32_t volt)
{
    put_word(domain, 0x110u + row * 32u, freq);
    put_word(domain, 0x114u + row * 32u, volt);
}

static void test_static_domain_and_opp_facts(void)
{
    uint32_t domain;
    uint32_t index;

    for (domain = 0u; domain < 3u; domain++) {
        struct sm8150_cpu_dvfs_domain info;
        uint32_t count = 0u;

        memset(&info, 0, sizeof info);
        check(sm8150_cpu_dvfs_get_domain(domain, &info) ==
                  SM8150_CPU_DVFS_OK,
              "valid domain lookup failed");
        check(info.index == domain, "domain index wrong");
        check(info.base == expected_bases[domain],
              "domain base address wrong");
        check(info.size == 0x1400u, "domain region size wrong");
        check(info.core_count == expected_core_counts[domain],
              "domain core count mapping wrong");

        check(sm8150_cpu_dvfs_opp_count(domain, &count) ==
                  SM8150_CPU_DVFS_OK,
              "valid OPP count lookup failed");
        check(count == expected_opp_counts[domain],
              "domain OPP count wrong");
        for (index = 0u; index < count; index++) {
            struct sm8150_cpu_dvfs_opp opp;

            memset(&opp, 0, sizeof opp);
            check(sm8150_cpu_dvfs_get_opp(domain, index, &opp) ==
                      SM8150_CPU_DVFS_OK,
                  "valid OPP lookup failed");
            check(opp.frequency_hz == expected_opps[domain][index],
                  "OPP frequency drifted from pinned DTS table");
        }
        {
            struct sm8150_cpu_dvfs_opp untouched;

            untouched.frequency_hz = 0x1234u;
            check(sm8150_cpu_dvfs_get_opp(domain, count, &untouched) ==
                      SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT,
                  "out-of-range OPP index must be rejected");
            check(untouched.frequency_hz == 0x1234u,
                  "failed get_opp must leave output untouched");
        }
    }
    {
        struct sm8150_cpu_dvfs_domain untouched;
        uint32_t count = 0x55u;
        struct sm8150_cpu_dvfs_opp opp = { 0u };
        uint32_t index = 0x55u;

        memset(&untouched, 0xaa, sizeof untouched);
        check(sm8150_cpu_dvfs_get_domain(3u, &untouched) ==
                  SM8150_CPU_DVFS_ERR_INVALID_DOMAIN,
              "invalid domain must be rejected");
        check(untouched.base == 0xaaaaaaaaU,
              "failed get_domain must leave output untouched");
        check(sm8150_cpu_dvfs_get_domain(0u, NULL) ==
                  SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT,
              "NULL domain output must be rejected");
        check(sm8150_cpu_dvfs_opp_count(3u, &count) ==
                  SM8150_CPU_DVFS_ERR_INVALID_DOMAIN,
              "invalid domain opp_count must be rejected");
        check(count == 0x55u, "failed opp_count must leave output untouched");
        check(sm8150_cpu_dvfs_get_opp(0u, 0u, NULL) ==
                  SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT,
              "NULL opp output must be rejected");
        check(sm8150_cpu_dvfs_select_opp(0u, 300000000ull, &index) ==
                  SM8150_CPU_DVFS_OK &&
                  index == 0u,
              "select_opp first domain0 frequency failed");
        check(sm8150_cpu_dvfs_select_opp(0u, 1785600000ull, &index) ==
                  SM8150_CPU_DVFS_OK &&
                  index == 17u,
              "select_opp last domain0 frequency failed");
        check(sm8150_cpu_dvfs_select_opp(1u, 2419200000ull, &index) ==
                  SM8150_CPU_DVFS_OK &&
                  index == 16u,
              "select_opp last domain1 frequency failed");
        check(sm8150_cpu_dvfs_select_opp(2u, 2841600000ull, &index) ==
                  SM8150_CPU_DVFS_OK &&
                  index == 19u,
              "select_opp last domain2 frequency failed");
        index = 0x55u;
        check(sm8150_cpu_dvfs_select_opp(0u, 123456789ull, &index) ==
                  SM8150_CPU_DVFS_ERR_UNSUPPORTED_FREQ,
              "unsupported frequency must be rejected");
        check(index == 0x55u,
              "failed select_opp must leave index untouched");
        check(sm8150_cpu_dvfs_select_opp(0u, 0u, &index) ==
                  SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT,
              "zero select_opp frequency must be rejected");
        check(sm8150_cpu_dvfs_select_opp(3u, 300000000ull, &index) ==
                  SM8150_CPU_DVFS_ERR_INVALID_DOMAIN,
              "invalid domain select_opp must be rejected");
        check(sm8150_cpu_dvfs_get_opp(3u, 0u, &opp) ==
                  SM8150_CPU_DVFS_ERR_INVALID_DOMAIN,
              "invalid domain get_opp must be rejected");
    }
    {
        struct sm8150_cpu_dvfs_opp good[3] = {
            { 300000000ull }, { 403200000ull }, { 499200000ull },
        };
        struct sm8150_cpu_dvfs_opp bad[4] = {
            { 300000000ull }, { 300000000ull }, { 403200000ull },
            { 499200000ull },
        };
        struct sm8150_cpu_dvfs_opp unsorted[3] = {
            { 403200000ull }, { 300000000ull }, { 499200000ull },
        };
        struct sm8150_cpu_dvfs_opp zero[2] = { { 0ull }, { 1ull } };
        struct sm8150_cpu_dvfs_opp too_many[SM8150_CPU_DVFS_LUT_MAX_ENTRIES + 1];
        size_t index;

        check(sm8150_cpu_dvfs_validate_opp_table(good, 3u) ==
                  SM8150_CPU_DVFS_OK,
              "valid OPP table must pass");
        check(sm8150_cpu_dvfs_validate_opp_table(NULL, 1u) ==
                  SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT,
              "NULL OPP table must be rejected");
        check(sm8150_cpu_dvfs_validate_opp_table(good, 0u) ==
                  SM8150_CPU_DVFS_ERR_INVALID_TABLE,
              "empty OPP table must be rejected");
        check(sm8150_cpu_dvfs_validate_opp_table(bad, 4u) ==
                  SM8150_CPU_DVFS_ERR_INVALID_TABLE,
              "duplicate OPP frequency must be rejected");
        check(sm8150_cpu_dvfs_validate_opp_table(unsorted, 3u) ==
                  SM8150_CPU_DVFS_ERR_INVALID_TABLE,
              "unsorted OPP table must be rejected");
        check(sm8150_cpu_dvfs_validate_opp_table(zero, 2u) ==
                  SM8150_CPU_DVFS_ERR_INVALID_TABLE,
              "zero OPP frequency must be rejected");
        for (index = 0u; index < sizeof(too_many) / sizeof(too_many[0]);
             index++) {
            too_many[index].frequency_hz = (uint64_t)(index + 1u) * 1000u;
        }
        check(sm8150_cpu_dvfs_validate_opp_table(
                  too_many,
                  SM8150_CPU_DVFS_LUT_MAX_ENTRIES + 1u) ==
                  SM8150_CPU_DVFS_ERR_INVALID_TABLE,
              "OPP table larger than LUT_MAX_ENTRIES must be rejected");
    }
}

static void test_init_and_uninitialized_rejection(void)
{
    struct sm8150_cpu_dvfs_domain_info info;
    struct sm8150_cpu_dvfs_lut lut;
    uint32_t index = 0x77u;

    mock_reset();
    sm8150_cpu_dvfs_deinit();
    memset(&info, 0, sizeof info);
    memset(&lut, 0, sizeof lut);
    check(sm8150_cpu_dvfs_probe_domain(0u, &info) ==
              SM8150_CPU_DVFS_ERR_NOT_INITIALIZED,
          "probe before init must be rejected");
    check(sm8150_cpu_dvfs_get_perf_state(0u, &index) ==
              SM8150_CPU_DVFS_ERR_NOT_INITIALIZED,
          "get_perf_state before init must be rejected");
    check(sm8150_cpu_dvfs_read_lut(0u, &clocks, &lut) ==
              SM8150_CPU_DVFS_ERR_NOT_INITIALIZED,
          "read_lut before init must be rejected");
    check(sm8150_cpu_dvfs_write_perf_state(0u, 1u, false) ==
              SM8150_CPU_DVFS_ERR_NOT_INITIALIZED,
          "write_perf_state before init must be rejected");
    check(mock.access_count == 0u,
          "uninitialized DVFS calls must not touch the backend");
    check(sm8150_cpu_dvfs_init(NULL) ==
              SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT,
          "NULL backend must be rejected");
    {
        struct sm8150_cpu_dvfs_backend bad = { &mock, mock_mmio_read, NULL };

        check(sm8150_cpu_dvfs_init(&bad) ==
                  SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT,
              "backend with NULL write callback must be rejected");
        bad.mmio_read32 = NULL;
        bad.mmio_write32 = mock_mmio_write;
        check(sm8150_cpu_dvfs_init(&bad) ==
                  SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT,
              "backend with NULL read callback must be rejected");
    }
    check(sm8150_cpu_dvfs_get_perf_state(0u, &index) ==
              SM8150_CPU_DVFS_ERR_NOT_INITIALIZED,
          "failed init must leave module uninitialized");
    check(sm8150_cpu_dvfs_init(&backend) == SM8150_CPU_DVFS_OK,
          "valid backend init failed");
    check(sm8150_cpu_dvfs_get_perf_state(0u, &index) ==
              SM8150_CPU_DVFS_OK,
          "get_perf_state after init failed");
    sm8150_cpu_dvfs_deinit();
    check(sm8150_cpu_dvfs_get_perf_state(0u, &index) ==
              SM8150_CPU_DVFS_ERR_NOT_INITIALIZED,
          "deinit must return module to uninitialized state");
    mock_reset();
    check(sm8150_cpu_dvfs_init(&backend) == SM8150_CPU_DVFS_OK,
          "re-init after deinit failed");
}

static void test_decode_lut_entry(void)
{
    struct sm8150_cpu_dvfs_decoded decoded;
    struct sm8150_cpu_dvfs_clocks bad_clocks;

    memset(&decoded, 0, sizeof decoded);
    check(sm8150_cpu_dvfs_decode_lut_entry(freq_word(1u, 21u, 2u),
                                           volt_word(800u), &clocks,
                                           &decoded) ==
              SM8150_CPU_DVFS_OK,
          "valid XO LUT row decode failed");
    check(decoded.source == 1u && decoded.l_value == 21u &&
              decoded.core_count == 2u,
          "LUT row bitfields decoded wrongly");
    check(decoded.frequency_hz == 403200000ull,
          "XO frequency formula wrong");
    check(decoded.voltage_uv == 800000u,
          "LUT voltage scaling wrong");

    check(sm8150_cpu_dvfs_decode_lut_entry(freq_word(0u, 255u, 4u),
                                           volt_word(0xfffu), &clocks,
                                           &decoded) ==
              SM8150_CPU_DVFS_OK,
          "valid alternate LUT row decode failed");
    check(decoded.source == 0u && decoded.l_value == 255u &&
              decoded.core_count == 4u,
          "alternate row bitfields decoded wrongly");
    check(decoded.frequency_hz == 300000000ull,
          "alternate/CLK_HW_DIV formula wrong");
    check(decoded.voltage_uv == 4095000u,
          "max LUT voltage decode wrong");

    check(sm8150_cpu_dvfs_decode_lut_entry(freq_word(3u, 93u, 7u),
                                           volt_word(0x123u), &clocks,
                                           &decoded) ==
              SM8150_CPU_DVFS_OK,
          "non-zero source=3 LUT row decode failed");
    check(decoded.source == 3u && decoded.l_value == 93u &&
              decoded.core_count == 7u,
          "max field extraction wrong");
    check(decoded.frequency_hz == 1785600000ull,
          "source!=0 XO frequency decode wrong");
    check(decoded.voltage_uv == 0x123u * 1000u,
          "voltage raw scaling wrong");

    decoded.frequency_hz = 0xfeedu;
    bad_clocks.xo_hz = 0u;
    bad_clocks.alternate_hz = 600000000ull;
    check(sm8150_cpu_dvfs_decode_lut_entry(freq_word(1u, 21u, 2u),
                                           volt_word(800u), &bad_clocks,
                                           &decoded) ==
              SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT,
          "zero xo_hz must be rejected");
    check(decoded.frequency_hz == 0xfeedu,
          "failed decode must leave output untouched");
    bad_clocks.xo_hz = 19200000ull;
    bad_clocks.alternate_hz = 0u;
    check(sm8150_cpu_dvfs_decode_lut_entry(freq_word(0u, 1u, 4u),
                                           volt_word(800u), &bad_clocks,
                                           &decoded) ==
              SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT,
          "zero alternate_hz must be rejected");
    check(sm8150_cpu_dvfs_decode_lut_entry(freq_word(0u, 1u, 4u),
                                           volt_word(800u), &clocks, NULL) ==
              SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT,
          "NULL decoded output must be rejected");
    check(sm8150_cpu_dvfs_decode_lut_entry(freq_word(1u, 0u, 4u),
                                           volt_word(800u), &clocks,
                                           &decoded) ==
              SM8150_CPU_DVFS_ERR_LUT_INVALID,
          "zero LUT frequency must be rejected");
    bad_clocks.xo_hz = UINT64_MAX;
    bad_clocks.alternate_hz = 600000000ull;
    check(sm8150_cpu_dvfs_decode_lut_entry(freq_word(1u, 255u, 4u),
                                           volt_word(800u), &bad_clocks,
                                           &decoded) ==
              SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT,
          "overflowing xo/l_value multiplication must be rejected");
}

static void test_read_lut_select_and_validate(void)
{
    struct sm8150_cpu_dvfs_lut lut;
    struct sm8150_cpu_dvfs_lut sentinel;
    uint32_t row_index = 0x55u;

    mock_reset();
    check(sm8150_cpu_dvfs_init(&backend) == SM8150_CPU_DVFS_OK,
          "init for read_lut failed");
    put_lut_row(0u, 0u, freq_word(0u, 0u, 4u), volt_word(800u));
    put_lut_row(0u, 1u, freq_word(1u, 21u, 4u), volt_word(850u));
    put_lut_row(0u, 2u, freq_word(1u, 26u, 4u), volt_word(900u));
    put_lut_row(0u, 3u, freq_word(1u, 26u, 4u), volt_word(901u));
    memset(&lut, 0, sizeof lut);
    check(sm8150_cpu_dvfs_read_lut(0u, &clocks, &lut) ==
              SM8150_CPU_DVFS_OK,
          "valid domain0 LUT read failed");
    check(lut.count == 3u, "duplicate end marker must stop table");
    check(lut.entries[0].row_index == 0u &&
              lut.entries[0].frequency_hz == 300000000ull &&
              lut.entries[0].voltage_uv == 800000u &&
              !lut.entries[0].boost,
          "LUT entry0 decode wrong");
    check(lut.entries[1].row_index == 1u &&
              lut.entries[1].frequency_hz == 403200000ull &&
              lut.entries[1].voltage_uv == 850000u &&
              !lut.entries[1].boost,
          "LUT entry1 decode wrong");
    check(lut.entries[2].row_index == 2u &&
              lut.entries[2].frequency_hz == 499200000ull &&
              lut.entries[2].voltage_uv == 900000u &&
              !lut.entries[2].boost,
          "LUT entry2 decode wrong");
    check(mock.access_count == 8u,
          "LUT read must stop after the duplicate end marker row");
    check(mock.accesses[0].address == expected_bases[0] + 0x110u &&
              mock.accesses[1].address == expected_bases[0] + 0x114u &&
              mock.accesses[2].address == expected_bases[0] + 0x130u &&
              mock.accesses[6].address == expected_bases[0] + 0x170u &&
              mock.accesses[7].address == expected_bases[0] + 0x174u,
          "LUT read register addresses/strides wrong");

    check(sm8150_cpu_dvfs_select_frequency(&lut, 403200000ull, &row_index) ==
              SM8150_CPU_DVFS_OK &&
              row_index == 1u,
          "select_frequency must return the LUT row index");
    check(sm8150_cpu_dvfs_select_frequency(&lut, 300000000ull, &row_index) ==
              SM8150_CPU_DVFS_OK &&
              row_index == 0u,
          "select_frequency first row failed");
    check(sm8150_cpu_dvfs_select_frequency(&lut, 499200000ull, &row_index) ==
              SM8150_CPU_DVFS_OK &&
              row_index == 2u,
          "select_frequency last row failed");
    row_index = 0x55u;
    check(sm8150_cpu_dvfs_select_frequency(&lut, 576000000ull, &row_index) ==
              SM8150_CPU_DVFS_ERR_UNSUPPORTED_FREQ,
          "frequency absent from LUT must be rejected");
    check(row_index == 0x55u,
          "failed select_frequency must leave output untouched");
    check(sm8150_cpu_dvfs_select_frequency(&lut, 0u, &row_index) ==
              SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT,
          "zero select_frequency must be rejected");
    check(sm8150_cpu_dvfs_select_frequency(NULL, 403200000ull, &row_index) ==
              SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT,
          "NULL LUT selection must be rejected");
    sentinel = lut;
    sentinel.count = 0u;
    check(sm8150_cpu_dvfs_select_frequency(&sentinel, 403200000ull,
                                           &row_index) ==
              SM8150_CPU_DVFS_ERR_INVALID_TABLE,
          "empty LUT selection must be rejected");

    check(sm8150_cpu_dvfs_validate_lut(0u, &lut) == SM8150_CPU_DVFS_OK,
          "LUT matching board OPP table must validate");
    check(sm8150_cpu_dvfs_validate_lut(1u, &lut) ==
              SM8150_CPU_DVFS_ERR_OPP_MISMATCH,
          "domain/LUT mismatch must be rejected");
    sentinel = lut;
    sentinel.entries[1].frequency_hz = 384000000ull;
    check(sm8150_cpu_dvfs_validate_lut(0u, &sentinel) ==
              SM8150_CPU_DVFS_ERR_OPP_MISMATCH,
          "LUT frequency absent from board OPP table must be rejected");
    sentinel = lut;
    sentinel.count = 0u;
    check(sm8150_cpu_dvfs_validate_lut(0u, &sentinel) ==
              SM8150_CPU_DVFS_ERR_INVALID_TABLE,
          "empty LUT validation must fail");
    sentinel = lut;
    sentinel.entries[2].frequency_hz = 403200000ull;
    check(sm8150_cpu_dvfs_validate_lut(0u, &sentinel) ==
              SM8150_CPU_DVFS_ERR_INVALID_TABLE,
          "duplicate LUT frequencies must be rejected");
    sentinel = lut;
    sentinel.entries[0].voltage_uv = 4095001u;
    check(sm8150_cpu_dvfs_validate_lut(0u, &sentinel) ==
              SM8150_CPU_DVFS_ERR_INVALID_TABLE,
          "LUT voltage outside 12-bit scale must be rejected");
    sentinel = lut;
    sentinel.entries[0].row_index = 40u;
    check(sm8150_cpu_dvfs_validate_lut(0u, &sentinel) ==
              SM8150_CPU_DVFS_ERR_INVALID_TABLE,
          "LUT row index >= 40 must be rejected");
    check(sm8150_cpu_dvfs_validate_lut(0u, NULL) ==
              SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT,
          "NULL LUT validation must be rejected");
    check(sm8150_cpu_dvfs_validate_lut(3u, &lut) ==
              SM8150_CPU_DVFS_ERR_INVALID_DOMAIN,
          "invalid domain LUT validation must be rejected");
    sm8150_cpu_dvfs_deinit();
}

static void test_turbo_boost_promotion(void)
{
    struct sm8150_cpu_dvfs_lut lut;
    uint32_t row_index = 0x55u;

    mock_reset();
    check(sm8150_cpu_dvfs_init(&backend) == SM8150_CPU_DVFS_OK,
          "init for turbo LUT failed");
    put_lut_row(1u, 0u, freq_word(1u, 37u, 4u), volt_word(700u));
    put_lut_row(1u, 1u, freq_word(1u, 43u, 1u), volt_word(800u));
    put_lut_row(1u, 2u, freq_word(1u, 43u, 4u), volt_word(801u));
    memset(&lut, 0, sizeof lut);
    check(sm8150_cpu_dvfs_read_lut(1u, &clocks, &lut) ==
              SM8150_CPU_DVFS_OK,
          "turbo LUT read failed");
    check(lut.count == 2u, "turbo duplicate must yield two entries");
    check(lut.entries[0].row_index == 0u &&
              lut.entries[0].frequency_hz == 710400000ull &&
              lut.entries[0].voltage_uv == 700000u &&
              !lut.entries[0].boost,
          "turbo table first entry wrong");
    check(lut.entries[1].row_index == 1u &&
              lut.entries[1].frequency_hz == 825600000ull &&
              lut.entries[1].voltage_uv == 801000u &&
              lut.entries[1].boost,
          "turbo row must be promoted to boost using duplicate row voltage");
    check(mock.access_count == 6u,
          "turbo duplicate must stop after 3 rows");
    check(sm8150_cpu_dvfs_validate_lut(1u, &lut) == SM8150_CPU_DVFS_OK,
          "turbo LUT matching domain1 OPP table must validate");
    check(sm8150_cpu_dvfs_select_frequency(&lut, 825600000ull, &row_index) ==
              SM8150_CPU_DVFS_OK &&
              row_index == 1u,
          "boost entry selection must return its original LUT row");
    sm8150_cpu_dvfs_deinit();
}

static void test_read_lut_failure_paths(void)
{
    struct sm8150_cpu_dvfs_lut lut;
    struct mock_dvfs saved;

    mock_reset();
    check(sm8150_cpu_dvfs_init(&backend) == SM8150_CPU_DVFS_OK,
          "init for read failure tests failed");
    put_lut_row(0u, 0u, freq_word(1u, 21u, 4u), volt_word(800u));
    put_lut_row(0u, 1u, freq_word(1u, 26u, 4u), volt_word(900u));
    memset(&lut, 0xaa, sizeof lut);
    mock.fail_reads = true;
    mock.fail_read_address = expected_bases[0] + 0x110u + 32u;
    check(sm8150_cpu_dvfs_read_lut(0u, &clocks, &lut) ==
              SM8150_CPU_DVFS_ERR_TRANSPORT,
          "LUT frequency read failure must propagate");
    check(mock.access_count == 3u,
          "read failure must stop immediately without reading later rows");
    check(lut.count == 0xaaaaaaaaU,
          "failed read_lut must leave output untouched");

    mock_reset();
    check(sm8150_cpu_dvfs_init(&backend) == SM8150_CPU_DVFS_OK,
          "re-init for volt failure test failed");
    put_lut_row(0u, 0u, freq_word(1u, 21u, 4u), volt_word(800u));
    mock.fail_reads = true;
    mock.fail_read_address = expected_bases[0] + 0x114u;
    memset(&lut, 0x55, sizeof lut);
    check(sm8150_cpu_dvfs_read_lut(0u, &clocks, &lut) ==
              SM8150_CPU_DVFS_ERR_TRANSPORT,
          "LUT voltage read failure must propagate");
    check(mock.access_count == 2u,
          "voltage read failure must stop immediately");
    check(lut.count == 0x55555555U,
          "failed volt read must leave output untouched");

    mock_reset();
    check(sm8150_cpu_dvfs_init(&backend) == SM8150_CPU_DVFS_OK,
          "re-init for zero-frequency row test failed");
    put_lut_row(0u, 0u, freq_word(1u, 0u, 4u), volt_word(0u));
    memset(&lut, 0xaa, sizeof lut);
    check(sm8150_cpu_dvfs_read_lut(0u, &clocks, &lut) ==
              SM8150_CPU_DVFS_ERR_LUT_INVALID,
          "zero-frequency LUT row must be rejected");
    check(lut.count == 0xaaaaaaaaU,
          "zero-frequency LUT failure must leave output untouched");

    mock_reset();
    check(sm8150_cpu_dvfs_init(&backend) == SM8150_CPU_DVFS_OK,
          "re-init for unsorted table test failed");
    put_lut_row(0u, 0u, freq_word(1u, 21u, 4u), volt_word(800u));
    put_lut_row(0u, 1u, freq_word(1u, 26u, 4u), volt_word(900u));
    /* Row 2 lower than row 1 is not a duplicate and must fail ordering. */
    put_lut_row(0u, 2u, freq_word(0u, 0u, 4u), volt_word(800u));
    put_lut_row(0u, 3u, freq_word(0u, 0u, 4u), volt_word(801u));
    memset(&lut, 0x33, sizeof lut);
    check(sm8150_cpu_dvfs_read_lut(0u, &clocks, &lut) ==
              SM8150_CPU_DVFS_ERR_LUT_INVALID,
          "unsorted LUT frequencies must be rejected");
    check(lut.count == 0x33333333U,
          "unsorted LUT failure must leave output untouched");

    saved = mock;
    memset(&lut, 0x44, sizeof lut);
    mock.fail_writes = false;
    check(sm8150_cpu_dvfs_read_lut(0u, NULL, &lut) ==
              SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT,
          "NULL clocks must be rejected");
    check(sm8150_cpu_dvfs_read_lut(0u, &clocks, NULL) ==
              SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT,
          "NULL LUT output must be rejected");
    check(sm8150_cpu_dvfs_read_lut(3u, &clocks, &lut) ==
              SM8150_CPU_DVFS_ERR_INVALID_DOMAIN,
          "invalid domain read_lut must be rejected");
    check(lut.count == 0x44444444U,
          "invalid args must leave LUT output untouched");
    mock = saved;
    sm8150_cpu_dvfs_deinit();
}

static void test_probe_and_perf_state(void)
{
    struct sm8150_cpu_dvfs_domain_info info;
    uint32_t index = 0x55u;

    mock_reset();
    check(sm8150_cpu_dvfs_init(&backend) == SM8150_CPU_DVFS_OK,
          "init for probe tests failed");
    put_word(0u, 0x0u, 1u);
    put_word(0u, 0xbcu, 1u);
    memset(&info, 0, sizeof info);
    check(sm8150_cpu_dvfs_probe_domain(0u, &info) == SM8150_CPU_DVFS_OK,
          "domain probe failed when enabled");
    check(info.index == 0u && info.core_count == 4u && info.per_core_dcvs,
          "domain probe enable/per-core DCVS decode wrong");
    check(mock.access_count == 2u &&
              mock.accesses[0].address == expected_bases[0] + 0x0u &&
              mock.accesses[1].address == expected_bases[0] + 0xbcu,
          "probe register addresses wrong");
    put_word(0u, 0xbcu, 0u);
    check(sm8150_cpu_dvfs_probe_domain(0u, &info) == SM8150_CPU_DVFS_OK,
          "domain probe without per-core DCVS failed");
    check(!info.per_core_dcvs, "per-core DCVS bit clear must decode false");
    put_word(0u, 0x0u, 0u);
    memset(&info, 0xaa, sizeof info);
    mock.access_count = 0u;
    check(sm8150_cpu_dvfs_probe_domain(0u, &info) ==
              SM8150_CPU_DVFS_ERR_NOT_ENABLED,
          "disabled domain must be rejected");
    check(mock.access_count == 1u,
          "disabled domain must not read dcvs_ctrl");
    check(info.index == 0xaaaaaaaaU,
          "failed probe must leave output untouched");

    mock_reset();
    check(sm8150_cpu_dvfs_init(&backend) == SM8150_CPU_DVFS_OK,
          "re-init for probe error tests failed");
    mock.fail_reads = true;
    mock.fail_read_address = expected_bases[0] + 0x0u;
    check(sm8150_cpu_dvfs_probe_domain(0u, &info) ==
              SM8150_CPU_DVFS_ERR_TRANSPORT,
          "enable read failure must propagate");
    mock_reset();
    check(sm8150_cpu_dvfs_init(&backend) == SM8150_CPU_DVFS_OK,
          "re-init for dcvs read error failed");
    put_word(0u, 0x0u, 1u);
    mock.fail_reads = true;
    mock.fail_read_address = expected_bases[0] + 0xbcu;
    check(sm8150_cpu_dvfs_probe_domain(0u, &info) ==
              SM8150_CPU_DVFS_ERR_TRANSPORT,
          "dcvs_ctrl read failure must propagate");
    mock.access_count = 0u;
    check(sm8150_cpu_dvfs_probe_domain(3u, &info) ==
              SM8150_CPU_DVFS_ERR_INVALID_DOMAIN,
          "invalid domain probe must be rejected");
    check(mock.access_count == 0u,
          "invalid domain probe must not touch backend");
    check(sm8150_cpu_dvfs_probe_domain(0u, NULL) ==
              SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT,
          "NULL probe output must be rejected");

    mock_reset();
    check(sm8150_cpu_dvfs_init(&backend) == SM8150_CPU_DVFS_OK,
          "re-init for perf_state tests failed");
    put_word(0u, 0x920u, 7u);
    index = 0x55u;
    check(sm8150_cpu_dvfs_get_perf_state(0u, &index) ==
              SM8150_CPU_DVFS_OK &&
              index == 7u,
          "perf_state read wrong");
    check(mock.access_count == 1u &&
              mock.accesses[0].address == expected_bases[0] + 0x920u,
          "perf_state read address wrong");
    put_word(0u, 0x920u, 0xffffffffu);
    check(sm8150_cpu_dvfs_get_perf_state(0u, &index) ==
              SM8150_CPU_DVFS_OK &&
              index == 39u,
          "perf_state index must clamp to LUT_MAX_ENTRIES-1");
    put_word(0u, 0x920u, 40u);
    check(sm8150_cpu_dvfs_get_perf_state(0u, &index) ==
              SM8150_CPU_DVFS_OK &&
              index == 39u,
          "perf_state index 40 must clamp to 39");
    mock.fail_reads = true;
    mock.fail_read_address = expected_bases[0] + 0x920u;
    index = 0x55u;
    check(sm8150_cpu_dvfs_get_perf_state(0u, &index) ==
              SM8150_CPU_DVFS_ERR_TRANSPORT,
          "perf_state read failure must propagate");
    check(index == 0x55u, "failed perf_state read must leave output untouched");
    mock.access_count = 0u;
    check(sm8150_cpu_dvfs_get_perf_state(3u, &index) ==
              SM8150_CPU_DVFS_ERR_INVALID_DOMAIN,
          "invalid domain perf_state read must be rejected");
    check(mock.access_count == 0u,
          "invalid domain perf_state read must not touch backend");
    check(sm8150_cpu_dvfs_get_perf_state(0u, NULL) ==
              SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT,
          "NULL perf_state output must be rejected");
    sm8150_cpu_dvfs_deinit();
}

static void test_write_perf_state(void)
{
    mock_reset();
    check(sm8150_cpu_dvfs_init(&backend) == SM8150_CPU_DVFS_OK,
          "init for write tests failed");
    check(sm8150_cpu_dvfs_write_perf_state(0u, 2u, false) ==
              SM8150_CPU_DVFS_OK,
          "single-domain perf_state write failed");
    check(mock.access_count == 1u && mock.accesses[0].write &&
              mock.accesses[0].address == expected_bases[0] + 0x920u &&
              mock.accesses[0].value == 2u &&
              get_word(0u, 0x920u) == 2u,
          "perf_state write address/value wrong");

    {
        uint32_t domains[3] = { 0u, 1u, 2u };
        uint32_t d;

        for (d = 0u; d < 3u; d++) {
            uint32_t domain = domains[d];
            uint32_t count = expected_core_counts[domain];
            uint32_t i;

            mock_reset();
            check(sm8150_cpu_dvfs_init(&backend) == SM8150_CPU_DVFS_OK,
                  "re-init for per-core write test failed");
            check(sm8150_cpu_dvfs_write_perf_state(domain, 5u, true) ==
                      SM8150_CPU_DVFS_OK,
                  "per-core perf_state write failed");
            check(mock.access_count == count,
                  "per-core perf_state write count wrong");
            for (i = 0u; i < count; i++) {
                check(mock.accesses[i].write &&
                          mock.accesses[i].address ==
                              expected_bases[domain] + 0x920u + i * 4u &&
                          mock.accesses[i].value == 5u,
                      "per-core perf_state stride/address/value wrong");
                check(get_word(domain, 0x920u + i * 4u) == 5u,
                      "per-core perf_state register value not written");
            }
        }
    }

    mock_reset();
    check(sm8150_cpu_dvfs_init(&backend) == SM8150_CPU_DVFS_OK,
          "re-init for write failure tests failed");
    mock.access_count = 0u;
    check(sm8150_cpu_dvfs_write_perf_state(0u, 40u, false) ==
              SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT,
          "perf_state row index >= 40 must be rejected");
    check(mock.access_count == 0u,
          "rejected perf_state index must not touch backend");
    check(sm8150_cpu_dvfs_write_perf_state(3u, 1u, false) ==
              SM8150_CPU_DVFS_ERR_INVALID_DOMAIN,
          "invalid domain perf_state write must be rejected");
    check(mock.access_count == 0u,
          "invalid domain write must not touch backend");

    mock_reset();
    check(sm8150_cpu_dvfs_init(&backend) == SM8150_CPU_DVFS_OK,
          "re-init for write error propagation failed");
    mock.fail_writes = true;
    mock.fail_write_address = expected_bases[0] + 0x928u;
    check(sm8150_cpu_dvfs_write_perf_state(0u, 5u, true) ==
              SM8150_CPU_DVFS_ERR_TRANSPORT,
          "perf_state write failure must propagate");
    check(mock.access_count == 3u,
          "perf_state write failure must stop at the failing core write");
    check(mock.accesses[2].address == expected_bases[0] + 0x928u,
          "failing per-core write address wrong");
    check(get_word(0u, 0x92cu) == 0u,
          "writes after the failure must not be attempted");
    sm8150_cpu_dvfs_deinit();
}

int main(void)
{
    test_static_domain_and_opp_facts();
    test_init_and_uninitialized_rejection();
    test_decode_lut_entry();
    test_read_lut_select_and_validate();
    test_turbo_boost_promotion();
    test_read_lut_failure_paths();
    test_probe_and_perf_state();
    test_write_perf_state();
    if (failures != 0) {
        fprintf(stderr, "sm8150_cpu_dvfs_host: %d failure(s)\n", failures);
        return 1;
    }
    printf("sm8150_cpu_dvfs_host: all checks passed\n");
    return 0;
}
