/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal SM8150/raphael PSCI 8-core bring-up and CPU topology contract
 * (T-M1-12).
 *
 * Scope: portable PSCI call wrapper (PSCI_VERSION, CPU_ON, AFFINITY_INFO,
 * SYSTEM_OFF, SYSTEM_RESET), CPU topology mapping (MPIDR/affinity, cluster,
 * capacity, frequency domain) and the secondary-core bring-up sequence. All
 * hardware facts come from boards/raphael/board.toml [cpu] and the pinned
 * mainline Linux commit adc218676eef25575469234709c2d87185ca223a
 * (pins/linux-reference.toml):
 *   - CPU nodes/cpu-map: arch/arm64/boot/dts/qcom/sm8150.dtsi:47-246,248-282
 *     (8 x qcom,kryo485; reg 0x0/0x100/0x200/0x300/0x400/0x500/0x600/0x700;
 *     capacity-dmips-mhz 488 for cores 0-3 and 1024 for cores 4-7;
 *     qcom,freq-domain 0/0/0/0/1/1/1/2; cpu-map single cluster0 with
 *     core0..core7).
 *   - PSCI node: sm8150.dtsi:627-629 ("arm,psci-1.0", method = "smc").
 *   - Frequency domains: sm8150.dtsi:4538-4550 (3 x qcom,cpufreq-hw
 *     domains freq-domain0/1/2).
 *   - PSCI function IDs and 64-bit function selection:
 *     include/uapi/linux/psci.h:26-48 and drivers/firmware/psci/psci.c:35-42.
 *     PSCI_VERSION/SYSTEM_OFF/SYSTEM_RESET use the 32-bit PSCI_0_2_FN IDs
 *     (uapi psci.h:33,41,42; psci.c:155-158,308-334); on arm64 CPU_ON and
 *     AFFINITY_INFO use the native 64-bit FN64 IDs (psci.c:38-39,216-232,
 *     252-256).
 *   - PSCI call arguments: drivers/firmware/psci/psci.c:111-131 (SMC/HVC x0
 *     function id, x1..x3 arguments, remaining registers zero),
 *     arch/arm64/kernel/psci.c:39-45 (secondary entry is the physical
 *     address), psci.c:216-232 (CPU_ON: target affinity, entry point,
 *     context id 0 in Linux), psci.c:252-256 and
 *     arch/arm64/kernel/psci.c:96-97 (AFFINITY_INFO: target affinity,
 *     lowest affinity level 0).
 *   - PSCI conduit selection from DT method "smc"/"hvc":
 *     drivers/firmware/psci/psci.c:270-306.
 *   - PSCI version encoding/probe floor and return values/affinity states:
 *     include/uapi/linux/psci.h:89-92,103-135;
 *     drivers/firmware/psci/psci.c:133-147,636-647.
 *   - CPUSS clock prerequisite consumed through soc/sm8150/clock-rpmh:
 *     gcc_cpuss_dvm_bus_clk/gcc_cpuss_gnoc_clk/gcc_cpuss_rbcpr_clk facts in
 *     boards/raphael/board.toml [clock] sourced from
 *     drivers/clk/qcom/gcc-sm8150.c:1342-1385.
 *
 * Pending evidence: the actual raphael ATF/PSCI firmware version, SMC
 * behavior, CPU_ON entry/context contract and secondary boot result have not
 * been verified on device (T-M1-16). The board DT declares method "smc"; this
 * module requires that conduit and does not implement the SMC/HVC instruction
 * itself (kernel glue supplies psci_call). cpufreq/DVFS is deliberately not
 * implemented here (SM8150 uses qcom,cpufreq-hw hardware DVFS with OPP tables
 * plus RPMh/LMH/thermal dependencies); no frequency table is hardcoded.
 *
 * The module is portable C11 with no MMIO, libc, allocation or locking.
 * Backend failures and PSCI errors propagate immediately; there are no
 * retries or delays.
 */
#ifndef RAPHAEL_SM8150_CPU_H
#define RAPHAEL_SM8150_CPU_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Top-level board facts mirrored from boards/raphael/board.toml [cpu]. */
#define SM8150_CPU_CORE_COUNT 8u
#define SM8150_CPU_CLUSTER_COUNT 1u
#define SM8150_CPU_FREQ_DOMAIN_COUNT 3u
#define SM8150_CPU_COMPATIBLE "qcom,kryo485"
#define SM8150_CPU_ENABLE_METHOD "psci"
#define SM8150_CPU_PSCI_COMPATIBLE "arm,psci-1.0"
#define SM8150_CPU_PSCI_METHOD "smc"

/* PSCI function IDs (include/uapi/linux/psci.h:26-48; psci.c:35-42). */
#define SM8150_PSCI_FN_VERSION 0x84000000u
#define SM8150_PSCI_FN_CPU_ON 0xc4000003u
#define SM8150_PSCI_FN_AFFINITY_INFO 0xc4000004u
#define SM8150_PSCI_FN_SYSTEM_OFF 0x84000008u
#define SM8150_PSCI_FN_SYSTEM_RESET 0x84000009u

/* PSCI version encoding (include/uapi/linux/psci.h:103-114). */
#define SM8150_PSCI_VERSION_MAJOR_SHIFT 16u
#define SM8150_PSCI_VERSION_MINOR_MASK 0xffffu

/* PSCI return values (include/uapi/linux/psci.h:125-135). */
#define SM8150_PSCI_RET_SUCCESS 0
#define SM8150_PSCI_RET_NOT_SUPPORTED (-1)
#define SM8150_PSCI_RET_INVALID_PARAMS (-2)
#define SM8150_PSCI_RET_DENIED (-3)
#define SM8150_PSCI_RET_ALREADY_ON (-4)
#define SM8150_PSCI_RET_ON_PENDING (-5)
#define SM8150_PSCI_RET_INTERNAL_FAILURE (-6)
#define SM8150_PSCI_RET_NOT_PRESENT (-7)
#define SM8150_PSCI_RET_DISABLED (-8)
#define SM8150_PSCI_RET_INVALID_ADDRESS (-9)

/* PSCI affinity states (include/uapi/linux/psci.h:89-92). */
#define SM8150_PSCI_AFFINITY_ON 0u
#define SM8150_PSCI_AFFINITY_OFF 1u
#define SM8150_PSCI_AFFINITY_ON_PENDING 2u

enum sm8150_cpu_status {
    SM8150_CPU_OK = 0,
    SM8150_CPU_ERR_INVALID_ARGUMENT,
    SM8150_CPU_ERR_NOT_INITIALIZED,
    SM8150_CPU_ERR_INVALID_CORE,
    SM8150_CPU_ERR_BOOT_CORE,
    SM8150_CPU_ERR_BACKEND,
    SM8150_CPU_ERR_PSCI_VERSION,
    SM8150_CPU_ERR_NOT_SUPPORTED,
    SM8150_CPU_ERR_DENIED,
    SM8150_CPU_ERR_ALREADY_ON,
    SM8150_CPU_ERR_ON_PENDING,
    SM8150_CPU_ERR_INTERNAL,
    SM8150_CPU_ERR_NOT_PRESENT,
    SM8150_CPU_ERR_DISABLED,
    SM8150_CPU_ERR_INVALID_ADDRESS,
    SM8150_CPU_ERR_PSCI_ERROR,
    SM8150_CPU_ERR_CLOCK,
};

/* PSCI conduit from the DT method property (psci.c:270-306). */
enum sm8150_cpu_conduit {
    SM8150_CPU_CONDUIT_SMC = 0,
    SM8150_CPU_CONDUIT_HVC = 1,
};

enum sm8150_cpu_affinity_state {
    SM8150_CPU_AFFINITY_ON = SM8150_PSCI_AFFINITY_ON,
    SM8150_CPU_AFFINITY_OFF = SM8150_PSCI_AFFINITY_OFF,
    SM8150_CPU_AFFINITY_ON_PENDING = SM8150_PSCI_AFFINITY_ON_PENDING,
};

struct sm8150_cpu_topology {
    uint32_t index;
    uint64_t mpidr;
    uint32_t cluster;
    uint32_t capacity_dmips_mhz;
    uint32_t freq_domain;
};

/*
 * Backend hooks supplied by kernel glue. psci_call executes one SMC/HVC call
 * with x0=function_id, x1=arg0, x2=arg1, x3=arg2 (x4..x7 zero) and returns
 * the raw a0 value through *result. It returns 0 when the call was issued and
 * nonzero on transport failure. Failures propagate without retries.
 */
struct sm8150_cpu_backend {
    void *ctx;
    enum sm8150_cpu_conduit conduit;
    int (*psci_call)(void *ctx, uint32_t function_id, uint64_t arg0,
                     uint64_t arg1, uint64_t arg2, uint64_t *result);
};

/*
 * Bind the backend, require the DT-declared SMC conduit and probe
 * PSCI_VERSION. A return value whose low 32-bit signed value is negative is a
 * PSCI error; versions older than 0.2 are rejected (psci.c:636-647). On
 * failure the module stays uninitialized. Re-initializing resets state.
 */
enum sm8150_cpu_status sm8150_cpu_init(const struct sm8150_cpu_backend *backend);
void sm8150_cpu_deinit(void);

/* Return the probed raw PSCI version. */
enum sm8150_cpu_status sm8150_cpu_psci_version(uint32_t *version);
uint32_t sm8150_psci_version_major(uint32_t version);
uint32_t sm8150_psci_version_minor(uint32_t version);

/* Static board topology accessors (valid before init). */
uint32_t sm8150_cpu_core_count(void);
uint32_t sm8150_cpu_cluster_count(void);
uint32_t sm8150_cpu_freq_domain_count(void);
enum sm8150_cpu_status sm8150_cpu_get_topology(
    uint32_t index, struct sm8150_cpu_topology *out);
enum sm8150_cpu_status sm8150_cpu_index_to_mpidr(uint32_t index,
                                                  uint64_t *mpidr);
enum sm8150_cpu_status sm8150_cpu_mpidr_to_index(uint64_t mpidr,
                                                  uint32_t *index);

/*
 * Enable the three CPUSS prerequisite clocks (dvm_bus, gnoc, rbcpr) through
 * soc/sm8150/clock-rpmh. Requires an initialized CPU module and an
 * initialized clock/RPMh backend; stops at the first failure and returns
 * SM8150_CPU_ERR_CLOCK without attempting later clocks.
 */
enum sm8150_cpu_status sm8150_cpu_prepare_clocks(void);

/*
 * Bring up one secondary core via PSCI CPU_ON with the core's board MPIDR,
 * caller-supplied entry point and context id. Core 0 is the boot CPU and is
 * rejected (SM8150_CPU_ERR_BOOT_CORE); indexes >= 8 are rejected
 * (SM8150_CPU_ERR_INVALID_CORE); a zero entry point is rejected. PSCI return
 * values map to the specific error status.
 */
enum sm8150_cpu_status sm8150_cpu_start_core(uint32_t index,
                                              uint64_t entry_point,
                                              uint64_t context_id);

/*
 * Bring up all secondary cores 1..7 in ascending order with the same entry
 * point/context id. Stops at the first error without retrying or touching
 * later cores; *started_mask receives the bitmask of cores whose CPU_ON
 * returned success so far (including on failure). On success it is 0xfe.
 */
enum sm8150_cpu_status sm8150_cpu_start_secondaries(uint64_t entry_point,
                                                    uint64_t context_id,
                                                    uint32_t *started_mask);

/*
 * Query PSCI AFFINITY_INFO for a core at affinity level 0 (psci.c:252-256,
 * arch/arm64/kernel/psci.c:96-97). *state is written only on success.
 */
enum sm8150_cpu_status sm8150_cpu_affinity_info(
    uint32_t index, enum sm8150_cpu_affinity_state *state);

/*
 * PSCI SYSTEM_OFF / SYSTEM_RESET wrappers (psci.c:308-334). Used by the
 * platform backend trigger adapter below; errors propagate without retries.
 */
enum sm8150_cpu_status sm8150_cpu_system_off(void);
enum sm8150_cpu_status sm8150_cpu_system_reset(void);

/*
 * Adapter matching struct platform_backend.trigger (sm8150_platform.h):
 * poweroff=true invokes SYSTEM_OFF, false invokes SYSTEM_RESET. ctx is ignored
 * so it can share the platform backend's context; returns 0 when the PSCI
 * call reported success and nonzero otherwise.
 */
int sm8150_cpu_platform_trigger(void *ctx, bool poweroff);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_SM8150_CPU_H */
