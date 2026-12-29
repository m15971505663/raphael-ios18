/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal SM8150/raphael qcom,cpufreq-hw OSM hardware DVFS contract (T-M2-09).
 *
 * Scope: static board OPP table validation/lookup, hardware DVFS LUT
 * decode/read, exact-frequency selection and perf-state programming. All
 * numeric facts come from boards/raphael/board.toml [cpu.dvfs] and the pinned
 * mainline Linux commit adc218676eef25575469234709c2d87185ca223a
 * (pins/linux-reference.toml):
 *   - cpufreq_hw node (compatible qcom,sm8150-cpufreq-hw, qcom,cpufreq-hw;
 *     three 0x1400-byte frequency-domain regions at 0x18323000/0x18325800/
 *     0x18327800; clocks xo=RPMH_CXO_CLK, alternate=GPLL0):
 *     arch/arm64/boot/dts/qcom/sm8150.dtsi:4538-4550.
 *   - DT OPP tables (opp-hz frequencies only; no opp-microvolt in DTS):
 *     sm8150.dtsi:319-412 (cpu0_opp_table, 18), :414-502 (cpu4_opp_table,
 *     17), :504-607 (cpu7_opp_table, 20); CPU qcom,freq-domain/operating-
 *     points-v2 links are in the per-core blocks already cited in
 *     sm8150_cpu_facts.h.
 *   - qcom,cpufreq-hw register map and LUT geometry/bitfields:
 *     drivers/cpufreq/qcom-cpufreq-hw.c:22-32 (LUT_MAX_ENTRIES=40,
 *     LUT_SRC=GENMASK(31,30), LUT_L_VAL=GENMASK(7,0),
 *     LUT_CORE_COUNT=GENMASK(18,16), LUT_VOLT=GENMASK(11,0), CLK_HW_DIV=2,
 *     LUT_TURBO_IND=1, MAX_FREQ_DOMAINS=4), :399-407 (qcom_soc_data:
 *     enable 0x0, dcvs_ctrl 0xbc, freq_lut 0x110, volt_lut 0x114,
 *     perf_state 0x920, lut_row_size 32), :420-424 (compatible match),
 *     :238-267 (LUT row decode, xo*lval/1000 kHz, alternate/2/1000 kHz,
 *     volt*1000, duplicate end marker/turbo boost promotion), :542-549
 *     (enable bit 0, per-core DCVS bit 0), :121-125,160-161,192-196
 *     (perf-state write index/per-core stride 4/clamp to 39).
 *   - OSM L3 driver confirms the same OSM offsets/row size on SM8150:
 *     drivers/interconnect/qcom/osm-l3.c:18-27,207-221.
 *
 * Pending evidence (not hardcoded): the actual raphael hardware LUT rows
 * (frequencies beyond the DT map, turbo/boost rows), per-OPP voltages (DTS
 * has no opp-microvolt; LUT decode reports raw*1000 uV), the GPLL0 alternate
 * clock rate (injected by kernel glue as alternate_hz; xo_hz comes from
 * RPMH_CXO_CLK), per-core DCVS enable state and LMH/thermal throttling. No
 * thermal/governor/energy policy, LMH interrupt handling, interconnect (OSM
 * L3/DRAM) bandwidth scaling or RPMh vote is implemented here. The module is
 * portable C11 with no MMIO, libc, allocation or locking; kernel glue
 * injects struct sm8150_cpu_dvfs_backend and the runtime clock rates.
 * Backend failures propagate immediately without retries or delays.
 */
#ifndef RAPHAEL_SM8150_CPU_DVFS_H
#define RAPHAEL_SM8150_CPU_DVFS_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Scalar board facts mirrored from boards/raphael/board.toml [cpu.dvfs]. */
#define SM8150_CPU_DVFS_MAX_DOMAINS 4u
#define SM8150_CPU_DVFS_LUT_MAX_ENTRIES 40u
#define SM8150_CPU_DVFS_LUT_ROW_SIZE 32u
#define SM8150_CPU_DVFS_REG_ENABLE 0x0u
#define SM8150_CPU_DVFS_REG_DCVS_CTRL 0xbcu
#define SM8150_CPU_DVFS_REG_FREQ_LUT 0x110u
#define SM8150_CPU_DVFS_REG_VOLT_LUT 0x114u
#define SM8150_CPU_DVFS_REG_PERF_STATE 0x920u
#define SM8150_CPU_DVFS_ENABLE_BIT 0u
#define SM8150_CPU_DVFS_PER_CORE_DCVS_BIT 0u
#define SM8150_CPU_DVFS_LUT_SRC_SHIFT 30u
#define SM8150_CPU_DVFS_LUT_SRC_MASK 0x3u
#define SM8150_CPU_DVFS_LUT_L_VAL_SHIFT 0u
#define SM8150_CPU_DVFS_LUT_L_VAL_MASK 0xffu
#define SM8150_CPU_DVFS_LUT_CORE_COUNT_SHIFT 16u
#define SM8150_CPU_DVFS_LUT_CORE_COUNT_MASK 0x7u
#define SM8150_CPU_DVFS_LUT_VOLT_SHIFT 0u
#define SM8150_CPU_DVFS_LUT_VOLT_MASK 0xfffu
#define SM8150_CPU_DVFS_LUT_TURBO_IND 1u
#define SM8150_CPU_DVFS_VOLT_UV_PER_LSB 1000u
#define SM8150_CPU_DVFS_CLK_HW_DIV 2u
#define SM8150_CPU_DVFS_PERF_STATE_STRIDE 4u

enum sm8150_cpu_dvfs_status {
    SM8150_CPU_DVFS_OK = 0,
    SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT,
    SM8150_CPU_DVFS_ERR_NOT_INITIALIZED,
    SM8150_CPU_DVFS_ERR_INVALID_DOMAIN,
    SM8150_CPU_DVFS_ERR_INVALID_TABLE,
    SM8150_CPU_DVFS_ERR_LUT_INVALID,
    SM8150_CPU_DVFS_ERR_NOT_ENABLED,
    SM8150_CPU_DVFS_ERR_UNSUPPORTED_FREQ,
    SM8150_CPU_DVFS_ERR_OPP_MISMATCH,
    SM8150_CPU_DVFS_ERR_TRANSPORT,
};

/*
 * MMIO backend supplied by kernel glue. address is the absolute physical
 * address (frequency-domain base from board facts plus register offset).
 * Callbacks return 0 on success and nonzero on failure; failures propagate
 * immediately without retrying.
 */
struct sm8150_cpu_dvfs_backend {
    void *ctx;
    int (*mmio_read32)(void *ctx, uint32_t address, uint32_t *value);
    int (*mmio_write32)(void *ctx, uint32_t address, uint32_t value);
};

/*
 * Runtime clock rates from the clock framework: xo_hz is the "xo" clock
 * (RPMH_CXO_CLK), alternate_hz is the "alternate" clock (GPLL0) before the
 * driver's CLK_HW_DIV (2). Both must be non-zero.
 */
struct sm8150_cpu_dvfs_clocks {
    uint64_t xo_hz;
    uint64_t alternate_hz;
};

/* One OPP-table entry (DT opp-hz). */
struct sm8150_cpu_dvfs_opp {
    uint64_t frequency_hz;
};

/* Static frequency-domain facts (board [cpu.dvfs.domain]). */
struct sm8150_cpu_dvfs_domain {
    uint32_t index;
    uint32_t base;
    uint32_t size;
    uint32_t core_count;
};

/* Live domain probe result (enable + per-core DCVS bits). */
struct sm8150_cpu_dvfs_domain_info {
    uint32_t index;
    uint32_t core_count;
    bool per_core_dcvs;
};

/* Decoded single raw LUT row (freq_lut and volt_lut words). */
struct sm8150_cpu_dvfs_decoded {
    uint32_t source;
    uint32_t l_value;
    uint32_t core_count;
    uint64_t frequency_hz;
    uint32_t voltage_uv;
};

/* Valid hardware LUT entry with its LUT row index (used for perf_state). */
struct sm8150_cpu_dvfs_lut_entry {
    uint32_t row_index;
    uint64_t frequency_hz;
    uint32_t voltage_uv;
    bool boost;
};

struct sm8150_cpu_dvfs_lut {
    uint32_t count;
    struct sm8150_cpu_dvfs_lut_entry entries[SM8150_CPU_DVFS_LUT_MAX_ENTRIES];
};

/*
 * Bind the MMIO backend. NULL backend or missing callbacks return
 * ERR_INVALID_ARGUMENT and leave the module uninitialized; an invalid static
 * board table returns ERR_INVALID_TABLE and also leaves it uninitialized.
 * Re-initializing resets state.
 */
enum sm8150_cpu_dvfs_status sm8150_cpu_dvfs_init(
    const struct sm8150_cpu_dvfs_backend *backend);
void sm8150_cpu_dvfs_deinit(void);

/* Static board facts (no backend/init required). */
enum sm8150_cpu_dvfs_status sm8150_cpu_dvfs_get_domain(
    uint32_t domain, struct sm8150_cpu_dvfs_domain *out);
enum sm8150_cpu_dvfs_status sm8150_cpu_dvfs_opp_count(
    uint32_t domain, uint32_t *count);
enum sm8150_cpu_dvfs_status sm8150_cpu_dvfs_get_opp(
    uint32_t domain, uint32_t index, struct sm8150_cpu_dvfs_opp *out);
enum sm8150_cpu_dvfs_status sm8150_cpu_dvfs_select_opp(
    uint32_t domain, uint64_t frequency_hz, uint32_t *index);

/*
 * Validate a positive, strictly increasing OPP frequency table (1..40
 * entries). Returns ERR_INVALID_TABLE for zero/duplicate/unsorted/dangling
 * entries; *out untouched semantics do not apply (no output).
 */
enum sm8150_cpu_dvfs_status sm8150_cpu_dvfs_validate_opp_table(
    const struct sm8150_cpu_dvfs_opp *opps, size_t count);

/*
 * Decode one LUT row. src!=0 selects xo_hz*l_value (Linux kHz truncation),
 * src==0 selects alternate_hz/CLK_HW_DIV; voltage is LUT_VOLT*1000 uV.
 * Zero/overflowing clock configurations return ERR_INVALID_ARGUMENT; a
 * zero or truncated-to-zero frequency returns ERR_LUT_INVALID. The output is
 * written only on success.
 */
enum sm8150_cpu_dvfs_status sm8150_cpu_dvfs_decode_lut_entry(
    uint32_t freq_lut, uint32_t volt_lut,
    const struct sm8150_cpu_dvfs_clocks *clocks,
    struct sm8150_cpu_dvfs_decoded *out);

/*
 * Exact-frequency lookup in a structurally valid LUT. Returns
 * ERR_UNSUPPORTED_FREQ when the frequency is absent; zero frequency is
 * ERR_INVALID_ARGUMENT; *row_index untouched on failure.
 */
enum sm8150_cpu_dvfs_status sm8150_cpu_dvfs_select_frequency(
    const struct sm8150_cpu_dvfs_lut *lut, uint64_t frequency_hz,
    uint32_t *row_index);

/*
 * Live hardware operations (require a successful init). Domain/argument
 * validation happens before any backend access. Probe reads enable bit 0
 * (ERR_NOT_ENABLED when clear) and dcvs_ctrl bit 0. get_perf_state reads
 * reg_perf_state and clamps the raw index to LUT_MAX_ENTRIES-1 (Linux
 * :160-161). read_lut reads freq/volt LUT rows (stride 32) up to 40 rows,
 * stops at the duplicate-frequency end marker, rejects turbo rows unless a
 * following duplicate promotes the previous row to a boost entry, and
 * rejects empty/unsorted/zero tables. Output parameters are untouched on
 * failure.
 */
enum sm8150_cpu_dvfs_status sm8150_cpu_dvfs_probe_domain(
    uint32_t domain, struct sm8150_cpu_dvfs_domain_info *out);
enum sm8150_cpu_dvfs_status sm8150_cpu_dvfs_get_perf_state(
    uint32_t domain, uint32_t *index);
enum sm8150_cpu_dvfs_status sm8150_cpu_dvfs_read_lut(
    uint32_t domain, const struct sm8150_cpu_dvfs_clocks *clocks,
    struct sm8150_cpu_dvfs_lut *out);

/*
 * Cross-check a structurally valid LUT against the board OPP table: every
 * LUT frequency (including boost) must exist in the domain's DT OPP table,
 * otherwise ERR_OPP_MISMATCH. No backend access.
 */
enum sm8150_cpu_dvfs_status sm8150_cpu_dvfs_validate_lut(
    uint32_t domain, const struct sm8150_cpu_dvfs_lut *lut);

/*
 * Program reg_perf_state with a LUT row index (0..39). When per_core_dcvs is
 * true the same index is also written to reg_perf_state + i*4 for each
 * additional core in the domain (core_count from board facts). Writes stop
 * at the first backend failure and return ERR_TRANSPORT.
 */
enum sm8150_cpu_dvfs_status sm8150_cpu_dvfs_write_perf_state(
    uint32_t domain, uint32_t row_index, bool per_core_dcvs);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_SM8150_CPU_DVFS_H */
