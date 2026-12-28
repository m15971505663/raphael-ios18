/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for drivers/soc/sm8150/cpu.
 *
 * Each check names the defect it catches:
 *   - wrong PSCI function IDs (32-bit vs native 64-bit), version encoding or
 *     conduit/method facts;
 *   - wrong MPIDR/topology mapping, duplicate/unknown core, cluster/capacity/
 *     frequency-domain mismatch or accepting an out-of-range core;
 *   - init not probing PSCI_VERSION, accepting <0.2, wrong conduit or leaving
 *     state initialized after failure;
 *   - CPU_ON argument encoding (affinity, entry point, context id), rejecting
 *     the boot CPU / invalid cores / zero entry point before touching the
 *     backend, and swallowing PSCI return codes or backend failures;
 *   - AFFINITY_INFO state decoding/error propagation and output preservation;
 *   - secondary bring-up order, stopping at the first failure without
 *     retrying later cores and reporting the partial started mask;
 *   - CPUSS clock prerequisite enable/order/error propagation through the
 *     clock module;
 *   - PSCI SYSTEM_OFF/SYSTEM_RESET encoding and the platform trigger adapter
 *     signature/poweroff polarity.
 */
#include <stdio.h>
#include <string.h>

#include "sm8150_clock_rpmh.h"
#include "sm8150_cpu.h"
#include "sm8150_platform.h"

#define MAX_CALLS 32u

struct psci_call_record {
    uint32_t function_id;
    uint64_t arg0;
    uint64_t arg1;
    uint64_t arg2;
};

struct mock_psci {
    struct psci_call_record calls[MAX_CALLS];
    uint64_t results[MAX_CALLS];
    size_t count;
    int fail_callback_at;
};

struct clock_write_record {
    uint32_t address;
    uint32_t value;
};

struct clock_mock {
    struct clock_write_record writes[16];
    size_t write_count;
    uint32_t fail_write_address;
    bool fail_writes;
};

static struct mock_psci mock;
static struct sm8150_cpu_backend cpu_backend;
static struct clock_mock clock_mock;
static struct sm8150_clock_rpmh_backend clock_backend;
static uint8_t clock_cmd_db[256];
static size_t clock_cmd_db_size;
static int failures;

static void check(int condition, const char *defect)
{
    if (!condition) {
        fprintf(stderr, "FAIL: %s\n", defect);
        failures++;
    }
}

static void put_le16(uint8_t *data, uint16_t value)
{
    data[0] = (uint8_t)(value & 0xffu);
    data[1] = (uint8_t)(value >> 8);
}

static void put_le32(uint8_t *data, uint32_t value)
{
    data[0] = (uint8_t)(value & 0xffu);
    data[1] = (uint8_t)((value >> 8) & 0xffu);
    data[2] = (uint8_t)((value >> 16) & 0xffu);
    data[3] = (uint8_t)(value >> 24);
}

static size_t build_cmd_db(uint8_t *buf, size_t cap, const char *id,
                           uint32_t addr, const uint8_t *aux, size_t aux_len)
{
    size_t id_len = strlen(id);
    size_t total;

    if (id_len > SM8150_RPMH_CMD_DB_ID_LEN) {
        return 0u;
    }
    total = SM8150_RPMH_CMD_DB_HEADER_SIZE +
            SM8150_RPMH_CMD_DB_ENTRY_HDR_SIZE + aux_len;
    if (total > cap) {
        return 0u;
    }
    memset(buf, 0, total);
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
    put_le16(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE + 20u,
             (uint16_t)aux_len);
    put_le16(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE + 22u, 0u);
    if (aux_len != 0u) {
        memcpy(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE +
                   SM8150_RPMH_CMD_DB_ENTRY_HDR_SIZE,
               aux, aux_len);
    }
    return total;
}

static int clock_mmio_read(void *ctx, uint32_t address, uint32_t *value)
{
    (void)ctx;
    (void)address;
    *value = 0u;
    return 0;
}

static int clock_mmio_write(void *ctx, uint32_t address, uint32_t value)
{
    struct clock_mock *m = (struct clock_mock *)ctx;

    if (m->fail_writes &&
        (m->fail_write_address == UINT32_MAX ||
         m->fail_write_address == address)) {
        return 1;
    }
    if (m->write_count < sizeof(m->writes) / sizeof(m->writes[0])) {
        m->writes[m->write_count].address = address;
        m->writes[m->write_count].value = value;
        m->write_count++;
    }
    return 0;
}

static int clock_delay(void *ctx, uint32_t microseconds)
{
    (void)ctx;
    (void)microseconds;
    return 0;
}

static int clock_rpmh_send(void *ctx, enum sm8150_rpmh_state state,
                           const struct sm8150_rpmh_cmd *cmds, size_t count,
                           bool wait_for_completion)
{
    (void)ctx;
    (void)state;
    (void)cmds;
    (void)count;
    (void)wait_for_completion;
    return 0;
}

static int setup_clock_backend(void)
{
    static const uint8_t cxo_aux[4] = { 0x40u, 0x42u, 0x0fu, 0x00u };

    memset(&clock_mock, 0, sizeof(clock_mock));
    memset(&clock_backend, 0, sizeof(clock_backend));
    clock_cmd_db_size = build_cmd_db(clock_cmd_db, sizeof(clock_cmd_db),
                                     "xo.lvl", 0x00031234u, cxo_aux,
                                     sizeof(cxo_aux));
    clock_backend.ctx = &clock_mock;
    clock_backend.mmio_read32 = clock_mmio_read;
    clock_backend.mmio_write32 = clock_mmio_write;
    clock_backend.delay_us = clock_delay;
    clock_backend.rpmh_send = clock_rpmh_send;
    clock_backend.cmd_db = clock_cmd_db;
    clock_backend.cmd_db_size = clock_cmd_db_size;
    return sm8150_clock_rpmh_init(&clock_backend) == SM8150_CLOCK_RPMH_OK;
}

static int mock_psci_call(void *ctx, uint32_t function_id, uint64_t arg0,
                          uint64_t arg1, uint64_t arg2, uint64_t *result)
{
    struct mock_psci *m = (struct mock_psci *)ctx;
    size_t index = m->count;

    m->count++;
    if (index < MAX_CALLS) {
        m->calls[index].function_id = function_id;
        m->calls[index].arg0 = arg0;
        m->calls[index].arg1 = arg1;
        m->calls[index].arg2 = arg2;
    }
    if (m->fail_callback_at == (int)m->count) {
        return 1;
    }
    if (index < MAX_CALLS) {
        *result = m->results[index];
    } else {
        *result = 0u;
    }
    return 0;
}

static void reset_mock_calls(void)
{
    memset(&mock.calls, 0, sizeof(mock.calls));
    memset(&mock.results, 0, sizeof(mock.results));
    mock.count = 0u;
    mock.fail_callback_at = 0;
}

static void setup_cpu_backend(void)
{
    memset(&cpu_backend, 0, sizeof(cpu_backend));
    cpu_backend.ctx = &mock;
    cpu_backend.conduit = SM8150_CPU_CONDUIT_SMC;
    cpu_backend.psci_call = mock_psci_call;
}

static enum sm8150_cpu_status init_cpu_with_version(uint32_t version)
{
    memset(&mock.calls, 0, sizeof(mock.calls));
    memset(&mock.results, 0, sizeof(mock.results));
    mock.count = 0u;
    mock.fail_callback_at = 0;
    mock.results[0] = (uint64_t)version;
    setup_cpu_backend();
    return sm8150_cpu_init(&cpu_backend);
}

static uint64_t psci_error_result(int32_t code)
{
    return (uint64_t)(uint32_t)code;
}

static uint64_t psci_error_result_sign_extended(int32_t code)
{
    return (uint64_t)(int64_t)code;
}

static void test_psci_encoding_and_version_helpers(void)
{
    check(SM8150_PSCI_FN_VERSION == 0x84000000u,
          "PSCI_VERSION must be the 32-bit 0x84000000 function ID");
    check(SM8150_PSCI_FN_CPU_ON == 0xc4000003u,
          "CPU_ON must use the arm64 native 64-bit 0xC4000003 function ID");
    check(SM8150_PSCI_FN_AFFINITY_INFO == 0xc4000004u,
          "AFFINITY_INFO must use the arm64 native 64-bit 0xC4000004 ID");
    check(SM8150_PSCI_FN_SYSTEM_OFF == 0x84000008u,
          "SYSTEM_OFF must be the 32-bit 0x84000008 function ID");
    check(SM8150_PSCI_FN_SYSTEM_RESET == 0x84000009u,
          "SYSTEM_RESET must be the 32-bit 0x84000009 function ID");
    check(sm8150_psci_version_major(0x00010000u) == 1u,
          "PSCI version 1.0 major decode");
    check(sm8150_psci_version_minor(0x00010000u) == 0u,
          "PSCI version 1.0 minor decode");
    check(sm8150_psci_version_major(0x00010001u) == 1u,
          "PSCI version 1.1 major decode");
    check(sm8150_psci_version_minor(0x00010001u) == 1u,
          "PSCI version 1.1 minor decode");
    check(sm8150_psci_version_major(0x00000002u) == 0u,
          "PSCI version 0.2 major decode");
    check(sm8150_psci_version_minor(0x00000002u) == 2u,
          "PSCI version 0.2 minor decode");
    check(sm8150_psci_version_major(0x0000ffffu) == 0u,
          "PSCI version major upper bits must be masked into major");
    check(sm8150_psci_version_minor(0x0000ffffu) == 0xffffu,
          "PSCI version minor mask");
    check(strcmp(SM8150_CPU_PSCI_METHOD, "smc") == 0,
          "SM8150 PSCI method from DT must be smc");
    check(strcmp(SM8150_CPU_ENABLE_METHOD, "psci") == 0,
          "CPU enable-method from DT must be psci");
}

static void test_topology_mapping(void)
{
    uint32_t index;
    uint32_t mapped_index;
    uint64_t mpidr;
    struct sm8150_cpu_topology topo;
    struct sm8150_cpu_topology sentinel;

    check(sm8150_cpu_core_count() == 8u, "core count must be 8");
    check(sm8150_cpu_cluster_count() == 1u, "cluster count must be 1");
    check(sm8150_cpu_freq_domain_count() == 3u,
          "frequency domain count must be 3");

    memset(&sentinel, 0xa5, sizeof(sentinel));
    for (index = 0u; index < 8u; index++) {
        uint32_t expected_capacity = index < 4u ? 488u : 1024u;
        uint32_t expected_domain = index < 4u ? 0u : (index < 7u ? 1u : 2u);
        uint64_t expected_mpidr = (uint64_t)index * 0x100u;

        memset(&topo, 0, sizeof(topo));
        check(sm8150_cpu_get_topology(index, &topo) == SM8150_CPU_OK,
              "valid topology index must succeed");
        check(topo.index == index, "topology index field must match");
        check(topo.mpidr == expected_mpidr,
              "topology MPIDR must match DT reg affinity");
        check(topo.cluster == 0u, "all 8 cores belong to cluster0");
        check(topo.capacity_dmips_mhz == expected_capacity,
              "capacity-dmips-mhz must match DT per core");
        check(topo.freq_domain == expected_domain,
              "qcom,freq-domain must match DT per core");
        check(sm8150_cpu_index_to_mpidr(index, &mpidr) == SM8150_CPU_OK &&
                  mpidr == expected_mpidr,
              "index to MPIDR must match topology table");
        mapped_index = 0x55u;
        check(sm8150_cpu_mpidr_to_index(expected_mpidr, &mapped_index) ==
                      SM8150_CPU_OK &&
                  mapped_index == index,
              "MPIDR to index must map back to the core index");
    }

    memset(&topo, 0xa5, sizeof(topo));
    check(sm8150_cpu_get_topology(8u, &topo) == SM8150_CPU_ERR_INVALID_CORE,
          "topology index 8 must be rejected");
    check(memcmp(&topo, &sentinel, sizeof(topo)) == 0,
          "failed topology lookup must not modify output");
    check(sm8150_cpu_get_topology(UINT32_MAX, &topo) ==
              SM8150_CPU_ERR_INVALID_CORE,
          "topology UINT32_MAX must be rejected");
    check(sm8150_cpu_get_topology(0u, NULL) ==
              SM8150_CPU_ERR_INVALID_ARGUMENT,
          "topology NULL output must be rejected");

    mpidr = 0x1234u;
    check(sm8150_cpu_index_to_mpidr(8u, &mpidr) ==
              SM8150_CPU_ERR_INVALID_CORE,
          "index to MPIDR must reject index 8");
    check(mpidr == 0x1234u, "failed index to MPIDR must keep output");
    check(sm8150_cpu_index_to_mpidr(UINT32_MAX, &mpidr) ==
              SM8150_CPU_ERR_INVALID_CORE,
          "index to MPIDR must reject UINT32_MAX");
    check(sm8150_cpu_index_to_mpidr(0u, NULL) ==
              SM8150_CPU_ERR_INVALID_ARGUMENT,
          "index to MPIDR NULL output must be rejected");

    {
        static const uint64_t bad_mpidrs[] = {
            0x1u, 0x8u, 0x123u, 0x800u, 0x1000u, UINT64_MAX,
        };
        size_t i;
        for (i = 0u; i < sizeof(bad_mpidrs) / sizeof(bad_mpidrs[0]); i++) {
            index = 0x55u;
            check(sm8150_cpu_mpidr_to_index(bad_mpidrs[i], &index) ==
                      SM8150_CPU_ERR_INVALID_ARGUMENT,
                  "unknown MPIDR must be rejected");
            check(index == 0x55u,
                  "failed MPIDR lookup must keep output unchanged");
        }
    }
    check(sm8150_cpu_mpidr_to_index(0u, NULL) ==
              SM8150_CPU_ERR_INVALID_ARGUMENT,
          "MPIDR lookup NULL output must be rejected");
}

static void test_init_validation_and_version(void)
{
    struct sm8150_cpu_backend bad;
    uint32_t version = 0u;

    sm8150_cpu_deinit();
    check(sm8150_cpu_init(NULL) == SM8150_CPU_ERR_INVALID_ARGUMENT,
          "NULL backend must be rejected");
    memset(&bad, 0, sizeof(bad));
    bad.conduit = SM8150_CPU_CONDUIT_SMC;
    check(sm8150_cpu_init(&bad) == SM8150_CPU_ERR_INVALID_ARGUMENT,
          "missing psci_call must be rejected");

    memset(&mock, 0, sizeof(mock));
    setup_cpu_backend();
    cpu_backend.conduit = SM8150_CPU_CONDUIT_HVC;
    check(sm8150_cpu_init(&cpu_backend) == SM8150_CPU_ERR_NOT_SUPPORTED,
          "HVC conduit must be rejected because DT declares smc");
    check(mock.count == 0u,
          "rejected conduit must not invoke PSCI");

    check(init_cpu_with_version(0x00010000u) == SM8150_CPU_OK,
          "PSCI 1.0 init must succeed");
    check(mock.count == 1u, "init must probe PSCI_VERSION once");
    check(mock.calls[0].function_id == SM8150_PSCI_FN_VERSION,
          "init must call PSCI_VERSION");
    check(mock.calls[0].arg0 == 0u && mock.calls[0].arg1 == 0u &&
              mock.calls[0].arg2 == 0u,
          "PSCI_VERSION arguments must be zero");
    check(sm8150_cpu_psci_version(&version) == SM8150_CPU_OK &&
              version == 0x00010000u,
          "probed PSCI version must be returned");
    check(sm8150_cpu_psci_version(NULL) == SM8150_CPU_ERR_INVALID_ARGUMENT,
          "PSCI version NULL output must be rejected");
    sm8150_cpu_deinit();
    check(sm8150_cpu_psci_version(&version) ==
              SM8150_CPU_ERR_NOT_INITIALIZED,
          "version query after deinit must fail");

    check(init_cpu_with_version(0x00010001u) == SM8150_CPU_OK,
          "PSCI 1.1 init must succeed");
    check(sm8150_cpu_psci_version(&version) == SM8150_CPU_OK &&
              version == 0x00010001u,
          "PSCI 1.1 version must be stored");
    check(init_cpu_with_version(0x00000002u) == SM8150_CPU_OK,
          "PSCI 0.2 init must succeed");
    check(init_cpu_with_version(0x00000001u) ==
              SM8150_CPU_ERR_PSCI_VERSION,
          "PSCI older than 0.2 must be rejected");
    check(sm8150_cpu_psci_version(&version) ==
              SM8150_CPU_ERR_NOT_INITIALIZED,
          "rejected PSCI version must leave module uninitialized");
    check(init_cpu_with_version(0x00000000u) ==
              SM8150_CPU_ERR_PSCI_VERSION,
          "PSCI version 0.0 must be rejected");

    memset(&mock, 0, sizeof(mock));
    mock.results[0] = psci_error_result(SM8150_PSCI_RET_NOT_SUPPORTED);
    setup_cpu_backend();
    check(sm8150_cpu_init(&cpu_backend) == SM8150_CPU_ERR_NOT_SUPPORTED,
          "negative PSCI_VERSION return must propagate as NOT_SUPPORTED");

    memset(&mock, 0, sizeof(mock));
    mock.fail_callback_at = 1;
    setup_cpu_backend();
    check(sm8150_cpu_init(&cpu_backend) == SM8150_CPU_ERR_BACKEND,
          "version callback failure must propagate as BACKEND");

    sm8150_cpu_deinit();
    check(sm8150_cpu_start_core(1u, 0x80080000u, 0u) ==
              SM8150_CPU_ERR_NOT_INITIALIZED,
          "start_core before init must fail");
    check(sm8150_cpu_prepare_clocks() == SM8150_CPU_ERR_NOT_INITIALIZED,
          "prepare_clocks before init must fail");
    check(sm8150_cpu_start_secondaries(0x80080000u, 0u, NULL) ==
              SM8150_CPU_ERR_NOT_INITIALIZED,
          "start_secondaries before init must fail");
    check(sm8150_cpu_system_off() == SM8150_CPU_ERR_NOT_INITIALIZED,
          "system_off before init must fail");
    check(sm8150_cpu_system_reset() == SM8150_CPU_ERR_NOT_INITIALIZED,
          "system_reset before init must fail");
}

static void test_cpu_on_encoding_and_errors(void)
{
    uint32_t index;
    enum sm8150_cpu_status status;

    check(init_cpu_with_version(0x00010000u) == SM8150_CPU_OK,
          "init before CPU_ON tests must succeed");
    for (index = 1u; index < 8u; index++) {
        uint64_t entry = 0x80080000u + (uint64_t)index * 0x1000u;
        uint64_t context = 0x100u + index;

        reset_mock_calls();
        status = sm8150_cpu_start_core(index, entry, context);
        check(status == SM8150_CPU_OK,
              "CPU_ON on secondary core must succeed");
        check(mock.count == 1u, "CPU_ON must issue exactly one PSCI call");
        check(mock.calls[0].function_id == SM8150_PSCI_FN_CPU_ON,
              "CPU_ON function ID must be native 64-bit PSCI_0_2_FN64_CPU_ON");
        check(mock.calls[0].arg0 == (uint64_t)index * 0x100u,
              "CPU_ON target affinity must be the core MPIDR");
        check(mock.calls[0].arg1 == entry,
              "CPU_ON entry point argument must pass through");
        check(mock.calls[0].arg2 == context,
              "CPU_ON context id argument must pass through");
    }

    reset_mock_calls();
    check(sm8150_cpu_start_core(0u, 0x80080000u, 0u) ==
              SM8150_CPU_ERR_BOOT_CORE,
          "CPU_ON must reject the boot core");
    check(mock.count == 0u, "boot core rejection must not call PSCI");
    check(sm8150_cpu_start_core(8u, 0x80080000u, 0u) ==
              SM8150_CPU_ERR_INVALID_CORE,
          "CPU_ON must reject core index 8");
    check(sm8150_cpu_start_core(UINT32_MAX, 0x80080000u, 0u) ==
              SM8150_CPU_ERR_INVALID_CORE,
          "CPU_ON must reject UINT32_MAX core index");
    check(sm8150_cpu_start_core(1u, 0u, 0u) ==
              SM8150_CPU_ERR_INVALID_ARGUMENT,
          "CPU_ON must reject zero entry point");
    check(mock.count == 0u,
          "invalid CPU_ON arguments must not call PSCI");

    {
        static const struct {
            int32_t psci_code;
            enum sm8150_cpu_status expected;
        } cases[] = {
            { SM8150_PSCI_RET_NOT_SUPPORTED, SM8150_CPU_ERR_NOT_SUPPORTED },
            { SM8150_PSCI_RET_INVALID_PARAMS, SM8150_CPU_ERR_INVALID_ARGUMENT },
            { SM8150_PSCI_RET_DENIED, SM8150_CPU_ERR_DENIED },
            { SM8150_PSCI_RET_ALREADY_ON, SM8150_CPU_ERR_ALREADY_ON },
            { SM8150_PSCI_RET_ON_PENDING, SM8150_CPU_ERR_ON_PENDING },
            { SM8150_PSCI_RET_INTERNAL_FAILURE, SM8150_CPU_ERR_INTERNAL },
            { SM8150_PSCI_RET_NOT_PRESENT, SM8150_CPU_ERR_NOT_PRESENT },
            { SM8150_PSCI_RET_DISABLED, SM8150_CPU_ERR_DISABLED },
            { SM8150_PSCI_RET_INVALID_ADDRESS, SM8150_CPU_ERR_INVALID_ADDRESS },
        };
        size_t i;
        for (i = 0u; i < sizeof(cases) / sizeof(cases[0]); i++) {
            reset_mock_calls();
            mock.results[0] = psci_error_result(cases[i].psci_code);
            check(sm8150_cpu_start_core(1u, 0x80080000u, 0u) ==
                      cases[i].expected,
                  "CPU_ON PSCI return code must map to specific error");
            check(mock.count == 1u,
                  "CPU_ON error must not retry the PSCI call");
            reset_mock_calls();
            mock.results[0] =
                psci_error_result_sign_extended(cases[i].psci_code);
            check(sm8150_cpu_start_core(1u, 0x80080000u, 0u) ==
                      cases[i].expected,
                  "sign-extended PSCI return code must map identically");
        }
    }

    reset_mock_calls();
    mock.results[0] = psci_error_result(-42);
    check(sm8150_cpu_start_core(1u, 0x80080000u, 0u) ==
              SM8150_CPU_ERR_PSCI_ERROR,
          "unknown PSCI error code must map to PSCI_ERROR");
    reset_mock_calls();
    mock.results[0] = 7u;
    check(sm8150_cpu_start_core(1u, 0x80080000u, 0u) ==
              SM8150_CPU_ERR_PSCI_ERROR,
          "unexpected positive CPU_ON result must be rejected");
    reset_mock_calls();
    mock.fail_callback_at = 1;
    check(sm8150_cpu_start_core(1u, 0x80080000u, 0u) ==
              SM8150_CPU_ERR_BACKEND,
          "CPU_ON callback failure must propagate as BACKEND");
}

static void test_affinity_info(void)
{
    enum sm8150_cpu_affinity_state state;
    enum sm8150_cpu_affinity_state sentinel = (enum sm8150_cpu_affinity_state)0x5a;

    check(init_cpu_with_version(0x00010000u) == SM8150_CPU_OK,
          "init before AFFINITY_INFO tests must succeed");
    reset_mock_calls();
    mock.results[0] = SM8150_PSCI_AFFINITY_ON;
    check(sm8150_cpu_affinity_info(4u, &state) == SM8150_CPU_OK &&
              state == SM8150_CPU_AFFINITY_ON,
          "AFFINITY_INFO state ON must decode");
    check(mock.count == 1u &&
              mock.calls[0].function_id == SM8150_PSCI_FN_AFFINITY_INFO &&
              mock.calls[0].arg0 == 0x400u &&
              mock.calls[0].arg1 == 0u && mock.calls[0].arg2 == 0u,
          "AFFINITY_INFO must use 64-bit ID, core MPIDR and level 0");

    reset_mock_calls();
    mock.results[0] = SM8150_PSCI_AFFINITY_OFF;
    check(sm8150_cpu_affinity_info(1u, &state) == SM8150_CPU_OK &&
              state == SM8150_CPU_AFFINITY_OFF,
          "AFFINITY_INFO state OFF must decode");
    reset_mock_calls();
    mock.results[0] = SM8150_PSCI_AFFINITY_ON_PENDING;
    check(sm8150_cpu_affinity_info(7u, &state) == SM8150_CPU_OK &&
              state == SM8150_CPU_AFFINITY_ON_PENDING,
          "AFFINITY_INFO state ON_PENDING must decode");

    reset_mock_calls();
    mock.results[0] = psci_error_result(SM8150_PSCI_RET_DENIED);
    state = sentinel;
    check(sm8150_cpu_affinity_info(2u, &state) == SM8150_CPU_ERR_DENIED,
          "AFFINITY_INFO PSCI error must propagate");
    check(state == sentinel,
          "failed AFFINITY_INFO must not modify output state");
    reset_mock_calls();
    mock.results[0] = 3u;
    state = sentinel;
    check(sm8150_cpu_affinity_info(2u, &state) ==
              SM8150_CPU_ERR_PSCI_ERROR,
          "unknown affinity state must be rejected");
    check(state == sentinel,
          "unknown affinity state must not modify output");
    reset_mock_calls();
    mock.fail_callback_at = 1;
    check(sm8150_cpu_affinity_info(2u, &state) == SM8150_CPU_ERR_BACKEND,
          "AFFINITY_INFO callback failure must propagate");
    reset_mock_calls();
    check(sm8150_cpu_affinity_info(8u, &state) ==
              SM8150_CPU_ERR_INVALID_CORE,
          "AFFINITY_INFO must reject core index 8");
    check(sm8150_cpu_affinity_info(2u, NULL) ==
              SM8150_CPU_ERR_INVALID_ARGUMENT,
          "AFFINITY_INFO must reject NULL output");
    check(mock.count == 0u,
          "invalid AFFINITY_INFO arguments must not call PSCI");
}

static void test_start_secondaries(void)
{
    uint32_t mask;
    uint32_t index;

    check(init_cpu_with_version(0x00010000u) == SM8150_CPU_OK,
          "init before start_secondaries tests must succeed");
    reset_mock_calls();
    mask = 0xdeadbeefu;
    check(sm8150_cpu_start_secondaries(0x80080000u, 0x42u, &mask) ==
              SM8150_CPU_OK,
          "starting all secondary cores must succeed");
    check(mask == 0xfeu,
          "all secondary cores 1..7 must be marked started (0xfe)");
    check(mock.count == 7u,
          "start_secondaries must issue exactly 7 CPU_ON calls");
    for (index = 1u; index < 8u; index++) {
        check(mock.calls[index - 1u].function_id == SM8150_PSCI_FN_CPU_ON &&
                  mock.calls[index - 1u].arg0 == (uint64_t)index * 0x100u &&
                  mock.calls[index - 1u].arg1 == 0x80080000u &&
                  mock.calls[index - 1u].arg2 == 0x42u,
              "secondaries must be started in ascending MPIDR order with shared args");
    }

    check(init_cpu_with_version(0x00010000u) == SM8150_CPU_OK,
          "re-init before partial failure test must succeed");
    reset_mock_calls();
    mock.results[2] =
        psci_error_result(SM8150_PSCI_RET_ALREADY_ON);
    mask = 0xdeadbeefu;
    check(sm8150_cpu_start_secondaries(0x80080000u, 0u, &mask) ==
              SM8150_CPU_ERR_ALREADY_ON,
          "CPU_ON error during bring-up must propagate");
    check(mask == 0x06u,
          "partial started mask must include cores before the failure");
    check(mock.count == 3u,
          "start_secondaries must stop at the failed core without retry");

    check(init_cpu_with_version(0x00010000u) == SM8150_CPU_OK,
          "re-init before callback failure test must succeed");
    reset_mock_calls();
    mock.fail_callback_at = 2;
    mask = 0xdeadbeefu;
    check(sm8150_cpu_start_secondaries(0x80080000u, 0u, &mask) ==
              SM8150_CPU_ERR_BACKEND,
          "backend failure during bring-up must propagate");
    check(mask == 0x02u,
          "backend failure must report only the previously started core");
    check(mock.count == 2u,
          "backend failure must stop without calling later cores");

    reset_mock_calls();
    mask = 0xdeadbeefu;
    check(sm8150_cpu_start_secondaries(0u, 0u, &mask) ==
              SM8150_CPU_ERR_INVALID_ARGUMENT,
          "start_secondaries must reject zero entry point");
    check(mask == 0xdeadbeefu && mock.count == 0u,
          "zero entry point must not change output or call PSCI");
    check(sm8150_cpu_start_secondaries(0x80080000u, 0u, NULL) ==
              SM8150_CPU_ERR_INVALID_ARGUMENT,
          "start_secondaries must reject NULL mask");
    check(mock.count == 0u,
          "NULL mask rejection must not call PSCI");
}

static void test_clock_prerequisite(void)
{
    static const uint32_t expected_regs[3] = {
        SM8150_CLOCK_GCC_BASE + 0x48190u,
        SM8150_CLOCK_GCC_BASE + 0x52004u,
        SM8150_CLOCK_GCC_BASE + 0x48008u,
    };
    static const uint32_t expected_masks[3] = { 0x1u, 0x400000u, 0x1u };
    size_t index;

    sm8150_cpu_deinit();
    sm8150_clock_rpmh_deinit();
    check(init_cpu_with_version(0x00010000u) == SM8150_CPU_OK,
          "init before clock prerequisite tests must succeed");
    check(sm8150_cpu_prepare_clocks() == SM8150_CPU_ERR_CLOCK,
          "prepare_clocks must fail when clock backend is uninitialized");

    check(setup_clock_backend(),
          "clock mock backend init must succeed");
    check(sm8150_cpu_prepare_clocks() == SM8150_CPU_OK,
          "prepare_clocks must succeed with initialized clock backend");
    check(clock_mock.write_count == 3u,
          "prepare_clocks must enable exactly three CPUSS clocks");
    for (index = 0u; index < 3u; index++) {
        check(clock_mock.writes[index].address == expected_regs[index] &&
                  clock_mock.writes[index].value == expected_masks[index],
              "CPUSS clock enable order/mask must match board clock facts");
    }

    check(init_cpu_with_version(0x00010000u) == SM8150_CPU_OK,
          "re-init with clock error test must succeed");
    check(setup_clock_backend(),
          "clock mock re-init must succeed");
    clock_mock.fail_writes = true;
    clock_mock.fail_write_address =
        SM8150_CLOCK_GCC_BASE + 0x52004u;
    check(sm8150_cpu_prepare_clocks() == SM8150_CPU_ERR_CLOCK,
          "clock failure must propagate as SM8150_CPU_ERR_CLOCK");
    check(clock_mock.write_count == 1u,
          "clock failure must stop before later CPUSS clocks");

    sm8150_clock_rpmh_deinit();
    sm8150_cpu_deinit();
}

static void test_system_calls_and_platform_trigger(void)
{
    struct platform_backend platform;

    sm8150_cpu_deinit();
    check(init_cpu_with_version(0x00010000u) == SM8150_CPU_OK,
          "init before system call tests must succeed");
    reset_mock_calls();
    check(sm8150_cpu_system_off() == SM8150_CPU_OK,
          "SYSTEM_OFF must report success");
    check(mock.count == 1u &&
              mock.calls[0].function_id == SM8150_PSCI_FN_SYSTEM_OFF &&
              mock.calls[0].arg0 == 0u && mock.calls[0].arg1 == 0u &&
              mock.calls[0].arg2 == 0u,
          "SYSTEM_OFF must use 32-bit ID with zero arguments");
    reset_mock_calls();
    check(sm8150_cpu_system_reset() == SM8150_CPU_OK,
          "SYSTEM_RESET must report success");
    check(mock.count == 1u &&
              mock.calls[0].function_id == SM8150_PSCI_FN_SYSTEM_RESET &&
              mock.calls[0].arg0 == 0u && mock.calls[0].arg1 == 0u &&
              mock.calls[0].arg2 == 0u,
          "SYSTEM_RESET must use 32-bit ID with zero arguments");

    reset_mock_calls();
    mock.results[0] = psci_error_result(SM8150_PSCI_RET_DENIED);
    check(sm8150_cpu_system_off() == SM8150_CPU_ERR_DENIED,
          "SYSTEM_OFF PSCI error must propagate");
    reset_mock_calls();
    mock.fail_callback_at = 1;
    check(sm8150_cpu_system_reset() == SM8150_CPU_ERR_BACKEND,
          "SYSTEM_RESET callback failure must propagate");

    memset(&platform, 0, sizeof(platform));
    platform.trigger = sm8150_cpu_platform_trigger;
    check(platform.trigger != NULL,
          "CPU trigger adapter must match platform trigger signature");
    reset_mock_calls();
    check(platform.trigger(platform.ctx, true) == 0,
          "platform trigger poweroff=true must succeed");
    check(mock.count == 1u &&
              mock.calls[0].function_id == SM8150_PSCI_FN_SYSTEM_OFF,
          "platform trigger poweroff=true must invoke SYSTEM_OFF");
    reset_mock_calls();
    check(platform.trigger(platform.ctx, false) == 0,
          "platform trigger poweroff=false must succeed");
    check(mock.count == 1u &&
              mock.calls[0].function_id == SM8150_PSCI_FN_SYSTEM_RESET,
          "platform trigger poweroff=false must invoke SYSTEM_RESET");
    reset_mock_calls();
    mock.results[0] = psci_error_result(SM8150_PSCI_RET_DENIED);
    check(platform.trigger(platform.ctx, true) != 0,
          "platform trigger must return nonzero on PSCI failure");
    reset_mock_calls();
    mock.fail_callback_at = 1;
    check(platform.trigger(platform.ctx, false) != 0,
          "platform trigger must return nonzero on backend failure");

    sm8150_cpu_deinit();
    reset_mock_calls();
    check(sm8150_cpu_platform_trigger(NULL, true) != 0,
          "uninitialized platform trigger must fail");
    check(mock.count == 0u,
          "uninitialized platform trigger must not call PSCI");
}

int main(void)
{
    test_psci_encoding_and_version_helpers();
    test_topology_mapping();
    test_init_validation_and_version();
    test_cpu_on_encoding_and_errors();
    test_affinity_info();
    test_start_secondaries();
    test_clock_prerequisite();
    test_system_calls_and_platform_trigger();

    if (failures != 0) {
        fprintf(stderr, "%d check(s) failed\n", failures);
        return 1;
    }
    printf("sm8150_cpu_host: all checks passed\n");
    return 0;
}
