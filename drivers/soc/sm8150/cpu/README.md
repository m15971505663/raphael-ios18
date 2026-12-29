# SM8150/raphael minimal CPU PSCI 8-core bring-up, topology and hardware DVFS (T-M1-12, T-M2-09)

<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->

`drivers/soc/sm8150/cpu` provides the minimal PSCI, CPU-topology and
`qcom,cpufreq-hw` OSM hardware DVFS portable support for SM8150/raphael
(8 cores, single `cpu-map` cluster0):

- `sm8150_cpu_init(backend)` / `sm8150_cpu_deinit()` — bind the PSCI call
  backend (DT-declared SMC conduit, kernel glue issues the SMC/HVC
  instruction) and probe `PSCI_VERSION` (rejects versions older than 0.2 and
  negative returns; failures leave the module uninitialized).
- `sm8150_cpu_core_count()` / `sm8150_cpu_cluster_count()` /
  `sm8150_cpu_freq_domain_count()` and `sm8150_cpu_get_topology()` /
  `sm8150_cpu_index_to_mpidr()` / `sm8150_cpu_mpidr_to_index()` — static board
  topology mapping (core index, MPIDR affinity, cluster, capacity-dmips-mhz,
  frequency domain).
- `sm8150_cpu_prepare_clocks()` — enable the three CPUSS prerequisite clocks
  (`gcc_cpuss_dvm_bus_clk`, `gcc_cpuss_gnoc_clk`, `gcc_cpuss_rbcpr_clk`)
  through `soc/sm8150/clock-rpmh`, stopping at the first failure.
- `sm8150_cpu_start_core(index, entry_point, context_id)` — issue
  `PSCI_0_2_FN64_CPU_ON` with the board MPIDR, non-zero physical entry point
  and context id; rejects core 0 (boot CPU), indexes >= 8 and bad arguments
  without calling the backend; maps PSCI return codes to specific errors.
- `sm8150_cpu_start_secondaries(entry_point, context_id, *started_mask)` —
  bring up cores 1..7 in ascending order, stop at the first error without
  retry, and report the successfully started mask (0xfe on full success).
- `sm8150_cpu_affinity_info(index, *state)` — `PSCI_0_2_FN64_AFFINITY_INFO`
  at affinity level 0, decoding ON/OFF/ON_PENDING and propagating errors
  without modifying the output on failure.
- `sm8150_cpu_system_off()` / `sm8150_cpu_system_reset()` and
  `sm8150_cpu_platform_trigger(ctx, poweroff)` — PSCI `SYSTEM_OFF` /
  `SYSTEM_RESET` wrappers; the trigger adapter matches
  `struct platform_backend.trigger` (`sm8150_platform.h`) so platform restart/
  poweroff paths can bind it directly.

Hardware DVFS (`include/sm8150_cpu_dvfs.h`) adds the minimal
`qcom,cpufreq-hw` OSM portable core (T-M2-09) without modifying the PSCI/
topology API above:

- `sm8150_cpu_dvfs_get_domain()` / `opp_count()` / `get_opp()` /
  `select_opp()` / `validate_opp_table()` — static per-domain register window,
  core mapping and DT OPP frequency table validation/exact lookup (1..40
  strictly increasing positive frequencies; invalid domains/indexes/
  frequencies rejected without modifying outputs).
- `sm8150_cpu_dvfs_decode_lut_entry()` — decode one LUT row: `LUT_SRC`
  (`31:30`), `LUT_L_VAL` (`7:0`), `LUT_CORE_COUNT` (`18:16`), `LUT_VOLT`
  (`11:0`); `src!=0` frequency = `xo_hz * lval` rounded through Linux kHz,
  `src==0` = `alternate_hz / 2`; voltage = raw field `* 1000 uV`.
- `sm8150_cpu_dvfs_read_lut()` — read up to 40 LUT rows at stride 32 bytes
  (freq LUT `0x110`, volt LUT `0x114`), stop at the duplicate-frequency end
  marker, mark turbo rows (`core_count==1`) invalid and promote a turbo row
  to `boost=true` when the following duplicate row terminates the table
  (Linux `qcom-cpufreq-hw.c:238-290`). Backend errors propagate immediately
  and leave the output untouched.
- `sm8150_cpu_dvfs_validate_lut()` — cross-check every decoded LUT frequency
  against the board DT OPP table (`ERR_OPP_MISMATCH` on unknown frequency).
- `sm8150_cpu_dvfs_select_frequency()` — exact-frequency lookup returning the
  hardware LUT row index; zero/absent frequencies are rejected.
- `sm8150_cpu_dvfs_probe_domain()` / `get_perf_state()` — read enable bit 0
  (`ERR_NOT_ENABLED` when clear), per-core DCVS bit 0 and the perf-state
  register (raw index clamped to `LUT_MAX_ENTRIES-1`, Linux `:160-161`).
- `sm8150_cpu_dvfs_write_perf_state(domain, row_index, per_core_dcvs)` —
  validate row index `< 40` and write the selected index to `0x920`; when
  per-core DCVS is active also write `0x920 + i*4` for each additional core in
  the domain, stopping at the first backend failure.

The module is portable C11 with no MMIO, no SMC instruction, no libc, no
allocation and no locking. Kernel glue supplies `struct sm8150_cpu_backend`
(the raw SMC/HVC call returning a0), `struct sm8150_cpu_dvfs_backend` (MMIO
read/write callbacks), the runtime `xo_hz`/`alternate_hz` clock rates, the
secondary entry point and the clock/RPMh backend. Backend, PSCI and DVFS
failures propagate immediately; there are no retries, polling loops or delays.

## Files

- `include/sm8150_cpu.h` — public API, PSCI function IDs/version/return-code
  constants, topology structure, backend contract and source citations.
- `include/sm8150_cpu_facts.h` — per-core topology facts mirroring
  `boards/raphael/board.toml [[cpu.core]]` (tests verify it stays in sync).
- `include/sm8150_cpu_dvfs.h` — public DVFS API, register/bitfield constants,
  backend/clock/LUT/OPP types and source citations.
- `include/sm8150_cpu_dvfs_facts.h` — per-domain base/size/core-count and OPP
  frequency facts mirroring `boards/raphael/board.toml [cpu.dvfs]` and
  `[[cpu.dvfs.opp_table]]` (tests verify sync).
- `src/sm8150_cpu.c` — topology table, PSCI wrapper/validation, bring-up
  sequence, clock prerequisite call and platform trigger adapter.
- `src/sm8150_cpu_dvfs.c` — static OPP table validation/lookup, LUT decode/
  read/validation, frequency selection and perf-state read/write.
- `tests/test_cpu.c` — mock PSCI/clock/MMIO host tests (`sm8150_cpu_host`).
- `tests/test_cpu_dvfs.c` — mock MMIO DVFS host tests
  (`sm8150_cpu_dvfs_host`).
- `module.json` — module contract (`subsystem = "cpu"`, depends on
  `soc/sm8150/clock-rpmh` and `soc/sm8150/platform`, exports
  `include/sm8150_cpu.h`, `include/sm8150_cpu_backend.h`,
  `include/sm8150_cpu_dvfs.h`, link_check symbol `sm8150_cpu_init`, marker
  `raphael-ios18-sm8150-cpu-module`).

## Hardware sources

All numeric facts are mirrored in `boards/raphael/board.toml [cpu]` and
checked by `tests/test_cpu_driver.py` against the pinned mainline commit
`adc218676eef25575469234709c2d87185ca223a` (`pins/linux-reference.toml`):

- **CPU nodes / topology** — `arch/arm64/boot/dts/qcom/sm8150.dtsi:47-246`:
  eight `qcom,kryo485` CPUs, `enable-method = "psci"`, `reg =
  <0x0 0x0>, <0x0 0x100>, ..., <0x0 0x700>` (MPIDR values), `capacity-dmips-mhz`
  `488` for cores 0-3 / `1024` for cores 4-7, `qcom,freq-domain` `0` for cores
  0-3, `1` for cores 4-6 and `2` for core 7.
- **Cluster map** — `sm8150.dtsi:248-282`: `cpu-map` has one `cluster0`
  containing `core0`..`core7`.
- **PSCI node** — `sm8150.dtsi:627-629`: `compatible = "arm,psci-1.0"`,
  `method = "smc"`.
- **Frequency domains / OPP tables** — `sm8150.dtsi:4538-4550`:
  `qcom,sm8150-cpufreq-hw` with `freq-domain0/1/2` at `0x18323000`/
  `0x18325800`/`0x18327800` (0x1400 each); DT OPP tables `cpu0_opp_table`
  (`sm8150.dtsi:319-412`, 18 frequencies), `cpu4_opp_table` (`:414-502`, 17)
  and `cpu7_opp_table` (`:504-607`, 20) are transcribed to
  `board.toml [[cpu.dvfs.opp_table]]`. DTS has no `opp-microvolt` entries.
- **Hardware DVFS driver facts** — mainline `drivers/cpufreq/qcom-cpufreq-hw.c`:
  `:22-32` (`LUT_MAX_ENTRIES=40`, `LUT_SRC=GENMASK(31,30)`,
  `LUT_L_VAL=GENMASK(7,0)`, `LUT_CORE_COUNT=GENMASK(18,16)`,
  `LUT_VOLT=GENMASK(11,0)`, `CLK_HW_DIV=2`, `LUT_TURBO_IND=1`,
  `MAX_FREQ_DOMAINS=4`), `:399-407` (`qcom_soc_data`: enable `0x0`,
  dcvs_ctrl `0xbc`, freq_lut `0x110`, volt_lut `0x114`, perf_state `0x920`,
  lut_row_size `32`), `:420-424` (`qcom,cpufreq-hw` compatible), `:238-267`
  (LUT decode, `xo_rate*lval/1000`, `cpu_hw_rate/1000`, `volt*1000`,
  duplicate end marker), `:542-549` (enable bit 0 / per-core DCVS bit 0),
  `:121-125,160-161,192-196` (perf_state index write, clamp to 39,
  per-core stride 4). Mainline `drivers/interconnect/qcom/osm-l3.c:18-27,
  207-221` confirms the same OSM offsets/row size on SM8150.
- **Raphael board DTS** — the already pinned `raphael-dts` files
  `arch/arm64/boot/dts/qcom/xiaomi/base/sm8150.dtsi`,
  `.../overlay/raphael/raphael-sm8150.dtsi` and vendor
  `arch/arm64/boot/dts/qcom/sm8150.dtsi` were re-checked at commit
  `59220a048d04516e7fe1dfc094507930166a1e60` (HTTP 200) and contain no CPU,
  PSCI or cpufreq-hw overrides (vendor tree uses legacy OSM clock driver).
- **PSCI function IDs 64-bit native selection** —
  `include/uapi/linux/psci.h:26-48` (`PSCI_0_2_FN_BASE=0x84000000`,
  `PSCI_0_2_64BIT=0x40000000`, `CPU_ON` `PSCI_0_2_FN64(3)=0xC4000003`,
  `AFFINITY_INFO` `PSCI_0_2_FN64(4)=0xC4000004`, `PSCI_VERSION` `0x84000000`)
  and `drivers/firmware/psci/psci.c:35-42` (`PSCI_FN_NATIVE` selects FN64 on
  64-bit). `SYSTEM_OFF`/`SYSTEM_RESET` use the 32-bit `0x84000008`/`0x84000009`
  (`uapi/linux/psci.h:41-42`; `psci.c:308-334`).
- **PSCI call encoding** — `drivers/firmware/psci/psci.c:111-131` (SMC/HVC
  x0=function id, x1..x3=args, rest zero), `:216-232` (CPU_ON target affinity,
  entry point, context id 0 in Linux), `:252-256` and
  `arch/arm64/kernel/psci.c:96-97` (AFFINITY_INFO target affinity, level 0),
  `arch/arm64/kernel/psci.c:39-45` (secondary entry is the physical address).
- **Conduit/version/returns** — `drivers/firmware/psci/psci.c:270-306`
  (`method` `"smc"`/`"hvc"`), `include/uapi/linux/psci.h:103-114` (version
  encoding), `:125-135` (return values), `:89-92` (affinity states),
  `psci.c:133-147` (error mapping), `:636-647` (PSCI < 0.2 rejection).
- **CPUSS clock prerequisite** — `boards/raphael/board.toml [clock]` branches
  `gcc_cpuss_dvm_bus_clk`/`gcc_cpuss_gnoc_clk`/`gcc_cpuss_rbcpr_clk` sourced
  from `drivers/clk/qcom/gcc-sm8150.c:1342-1385`; consumed through
  `soc/sm8150/clock-rpmh`.

## Pending evidence / deliberate limits

- The actual raphael ATF/PSCI firmware version, SMC behavior, CPU_ON
  entry-point/context contract and secondary boot success are not verified on
  device yet (T-M1-16). The DT-declared conduit is `smc`; actual secure-world
  firmware behavior is pending evidence.
- The module does not execute `smc`/`hvc` itself and has no MMIO/ATF/secure
  world interaction; kernel glue supplies the PSCI call backend and the
  physical secondary entry point.
- `CPU_SUSPEND`, `CPU_OFF`, `MIGRATE`, idle states, hotplug/cpu-kill polling
  and PSCI v1.1 `SYSTEM_RESET2` are out of scope for 8-core bring-up.
- **DVFS pending device evidence / limits:** the portable core uses the pinned
  mainline OPP frequencies and register/LUT format, but the actual raphael
  hardware LUT rows (including any SM8150-AC/855+ boost rows), per-OPP
  voltages (DTS has no `opp-microvolt`), the real GPLL0 alternate clock rate
  (kernel glue must inject `alternate_hz`), enable/per-core DCVS state and
  LMH throttling are not verified on device; no frequency or voltage is
  invented beyond the pinned source. A zero LUT word decodes as the alternate
  clock rate, matching Linux `src==0` behavior.
- No thermal/energy policy, cpufreq governor, LMH interrupt/polling, OSM-L3/
  DRAM interconnect scaling, RPMh vote, boot-arg, retry or unsourced delay is
  added. No MMIO/clock-framework/device glue is implemented in the portable
  module.

## Verification

- `./tools/build drivers` compiles and runs `sm8150_cpu_host` alongside the
  other modules (dependency sources for clock/rpmh, platform and power-policy
  are linked automatically).
- `tests/test_cpu_driver.py` checks board/header/facts sync, pinned source
  citations, validator negative cases, module wiring and mutations that must
  fail the C host test (MPIDR mapping, CPU_ON function ID, boot-core rejection,
  PSCI < 0.2 rejection, DENIED error swallowing, CPUSS clock error
  swallowing).
- `tests/test_cpu_dvfs.py` checks `[cpu.dvfs]` board/facts/public-header sync,
  pinned `qcom-cpufreq-hw.c`/`osm-l3.c`/binding paths and citations, pure C11/
  no-libc constraints, freestanding aarch64 object/symbol checks, board
  schema negative cases and C host-test mutations (domain base, OPP
  frequency, LUT mask/voltage scale, register offsets, decode/order/turbo
  promotion, read/write error propagation, perf-state clamp, per-core stride,
  OPP mismatch and uninitialized/argument rejection must fail).

## Real-device SMC conduit and trigger binding (T-M1-24)

`include/sm8150_cpu_backend.h` + `src/sm8150_cpu_backend.c` provide the
concrete CPU backend glue:

- `sm8150_cpu_backend_init(out, call, ctx)` fills the portable
  `struct sm8150_cpu_backend` with the DT-required SMC conduit (`board.toml
  [cpu].psci_method = "smc"` <- pinned `sm8150.dtsi:627-629`) and the supplied
  call function (rejects NULL arguments and clears the output).
- `sm8150_cpu_smc_call()` issues the real arm64 `smc #0` instruction with
  `x0=function_id`, `x1=arg0`, `x2=arg1`, `x3=arg2`, `x4..x7=0` and returns
  the raw `x0` in `*result` (mirrors pinned Linux
  `drivers/firmware/psci/psci.c:123-131` and
  `include/linux/arm-smccc.h:459,470,529-559`). On non-arm64 host builds
  it returns nonzero without issuing an instruction, so host tests inject a
  mock `psci_call`.
- `sm8150_cpu_platform_trigger_bind()` binds `platform_backend.trigger` to
  the existing `sm8150_cpu_platform_trigger` adapter (PSCI `SYSTEM_OFF` for
  poweroff / `SYSTEM_RESET` for restart); `raphael_bringup` calls it after
  initializing the platform backend.
- `tests/test_cpu_backend.c` (`sm8150_cpu_backend_host`) verifies conduit/call
  wiring, argument rejection, PSCI version probe encoding and trigger
  binding producing SYSTEM_OFF/SYSTEM_RESET and propagating DENIED.
  `tests/test_kernel_boot_glue.py` cross-compiles the source for
  `aarch64-none-elf` and checks the generated assembly emits `smc #0` with
  `x4..x7` zeroed (with `nop`/nonzero-x4 mutations that must fail), compiles
  all new kernel sources freestanding, and mutates the trigger/conduit
  bindings.

Pending device evidence (T-M1-16): real raphael ATF/PSCI behavior, secondary
CPU entry/context path, CPU_ON/AFFINITY_INFO results and 8-core bring-up are
not validated here; the T-M2-09 DVFS portable core is host-tested only and
real LUT rows/voltages/alternate clock rate remain device/T-M2-16 evidence.
