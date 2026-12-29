# SM8150/raphael minimal CPU PSCI 8-core bring-up and topology (T-M1-12)

<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->

`drivers/soc/sm8150/cpu` provides the minimal PSCI and CPU-topology support
for SM8150/raphael (8 cores, single `cpu-map` cluster0):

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

The module is portable C11 with no MMIO, no SMC instruction, no libc, no
allocation and no locking. Kernel glue supplies `struct sm8150_cpu_backend`
(the raw SMC/HVC call returning a0), the secondary entry point and the clock/
RPMh backend. Backend and PSCI failures propagate immediately; there are no
retries, polling loops or delays.

## Files

- `include/sm8150_cpu.h` — public API, PSCI function IDs/version/return-code
  constants, topology structure, backend contract and source citations.
- `include/sm8150_cpu_facts.h` — per-core topology facts mirroring
  `boards/raphael/board.toml [[cpu.core]]` (tests verify it stays in sync).
- `src/sm8150_cpu.c` — topology table, PSCI wrapper/validation, bring-up
  sequence, clock prerequisite call and platform trigger adapter.
- `tests/test_cpu.c` — mock PSCI/clock/MMIO host tests (`sm8150_cpu_host`).
- `module.json` — module contract (`subsystem = "cpu"`, depends on
  `soc/sm8150/clock-rpmh` and `soc/sm8150/platform`, exports
  `include/sm8150_cpu.h`, link_check symbol `sm8150_cpu_init`, marker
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
- **Frequency domains** — `sm8150.dtsi:4538-4550`: `qcom,sm8150-cpufreq-hw`
  with `freq-domain0/1/2` at `0x18323000`/`0x18325800`/`0x18327800` (topology
  assignment only; no rates stored).
- **Raphael board DTS** — the already pinned `raphael-dts` files
  `arch/arm64/boot/dts/qcom/xiaomi/base/sm8150.dtsi` and
  `.../overlay/raphael/raphael-sm8150.dtsi` were re-checked at commit
  `59220a048d04516e7fe1dfc094507930166a1e60` (HTTP 200) and contain no CPU,
  PSCI or cpufreq overrides.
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
- **cpufreq/DVFS is not implemented.** SM8150 uses `qcom,cpufreq-hw` hardware
  DVFS with three frequency domains, OPP tables (`sm8150.dtsi:319-620`) and
  RPMh/LMH/thermal dependencies; no frequency table, voltage or performance
  state register is hardcoded here. The minimal safe path is registered as a
  follow-up task; frequency-domain assignments are recorded for topology only.
- No thermal/energy policy, cpufreq governor, boot-arg, retry or unsourced
  delay is added.

## Verification

- `./tools/build drivers` compiles and runs `sm8150_cpu_host` alongside the
  other modules (dependency sources for clock/rpmh, platform and power-policy
  are linked automatically).
- `tests/test_cpu_driver.py` checks board/header/facts sync, pinned source
  citations, validator negative cases, module wiring and mutations that must
  fail the C host test (MPIDR mapping, CPU_ON function ID, boot-core rejection,
  PSCI < 0.2 rejection, DENIED error swallowing, CPUSS clock error
  swallowing).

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
not validated here; cpufreq/DVFS remains out of scope.
