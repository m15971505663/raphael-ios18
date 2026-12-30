# raphael kernel bring-up glue (T-M1-24)

<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->

`drivers/board/raphael/bringup` is the XNU-side boot integration module:

- `include/raphael_bringup.h` mirrors the pinned XNU arm64 `boot_args` ABI
  (`1152 B`, align 8, fields/offsets verified in T-M1-18 against
  `xnu-11215.81.4` commit `d4514f0bc1d3f944c22d92e68b646ac3fb40d452`:
  `pexpert/pexpert/arm64/boot.h:25,31-38,52-55,57-71`,
  `osfmk/arm64/genassym.c:349-353`, entry `x0=boot_args` at
  `osfmk/arm64/start.s:460-472,481-486,795-797`) and validates the
  DarwinLoader handoff: Revision/Version 2, non-zero/overflow-free
  `virtBase`/`physBase`/`memSize`, `topOfKernelData` inside the physical
  window, `memSizeActual == 0 || >= memSize`, ADT pointer/length inside the
  virtual window, NUL-terminated `CommandLine` within 1024 bytes.
- `src/raphael_bringup.c` maps the sourced SM8150 windows through the ops
  callback, then runs the minimal bring-up order from T-M1-22:
  1. clock/RPMh: RSC probe + IRQ enable, `sm8150_clock_rpmh_init` (cmd-db
     `xo.lvl` lookup);
  2. platform: SPMI PMIC arbiter v5 init, `platform_init` (PON revision and
     RTC enable) with the platform trigger bound to the CPU PSCI adapter;
  3. CPU: SMC conduit backend init, PSCI version probe,
     `sm8150_cpu_prepare_clocks()` (three CPUSS GCC clocks).
  Every failure is recorded in `drivers/common/kernel-log` and returned
  unchanged; no retry/fallback exists. On success a validated copy of
  `boot_args` is exposed through `raphael_bringup_boot_args()` for follow-up
  glue (T-M1-25/26).
- T-M1-31 early stage colors: after `boot_args` validation the module asks the
  existing `ops->map_mmio` (`ml_io_map` early `VM_WIMG_IO` path; the hook runs
  after `arm_vm_init` while `startup_phase < STARTUP_SUB_KMEM`) to map the
  sourced ABL splash framebuffer (`boards/raphael/board.toml
  [display].early_fb_*`, active frame `0x9a3f80` bytes at `0x9c000000`) and
  updates the shared stage color (`drivers/common/early-stage`):
  `XNU_BOOT_ARGS` (blue) -> `XNU_CLOCK_RPMH` (magenta) ->
  `XNU_PLATFORM` (orange) -> `XNU_CPU` (purple) -> `XNU_READY` (teal).
  Failure of framebuffer mapping is ignored (boot semantics/log unchanged);
  any bring-up failure draws a red failure stripe over the last successful
  stage color. No new boot-arg/switch; the map window is best-effort and adds
  one `map_mmio` call when the framebuffer mapping succeeds/fails.
- T-M1-32 earliest marker: the `core/0001` patch calls the external
  `raphael_early_stage_mark_xnu_entry()` (implemented in
  `drivers/common/early-stage`, not in this module) at `arm_init()` entry,
  before `PE_init_platform()`/`arm_vm_init()` and long before this bring-up
  hook, so `XNU_BOOT_ARGS` blue can appear twice (earliest arm_init marker
  via the start.s V=P Write-Back mapping + cache clean, then this hook's
  `ml_io_map` `VM_WIMG_IO` write); the duplicate blue is intentional and
  idempotent. The bring-up API/behavior/order/log messages remain unchanged.
- `src/raphael_xnu_glue.c` provides the symbol `raphael_kernel_bringup`
  called by the exported XNU patch
  `kernel/patches/xnu-11215.81.4/core/0001-adapt-darwinloader-boot-args-and-call-external-bringup.patch`
  from `osfmk/arm/arm_init.c` after `arm_vm_init()`/timebase/console setup and
  before `machine_startup()` (pinned `osfmk/arm/arm_init.c:659-677`). It maps
  windows with XNU `ml_io_map` (`osfmk/arm64/machine_routines.c:1788-1794`,
  early path `osfmk/arm/io_map.c:88-135`), wraps `delay()` as the
  microsecond wait callback (`osfmk/kern/clock.c:1632-1636`) and binds the
  real arm64 `smc #0` PSCI conduit.
- The XNU patch also consumes the DarwinLoader `boot_args` for the
  `/chosen` DRAM properties required by `arm_init.c:545-563`: when the
  D22AP-derived ADT omits `dram-base`/`dram-size` (it does not carry iBoot's
  properties), it falls back to `boot_args->physBase` and
  `memSizeActual ? memSizeActual : memSize`; existing Apple ADT behavior is
  unchanged.

## Sources and limits

All register/address facts come from `boards/raphael/board.toml` `[power]`
`spmi_arb_*` / `[clock]` and the pinned mainline Linux commit
`adc218676eef25575469234709c2d87185ca223a`:
`drivers/spmi/spmi-pmic-arb.c` (v5 PMIC arbiter), `drivers/soc/qcom/rpmh-rsc.c`
(RSC register map v2.7/v3.0, trigger/completion sequence), `rpmh.c` (10 s
completion timeout), `rpmh-internal.h` (slot limits), `clk-rpmh.c`/`cmd-db.c`
(existing facts), `drivers/firmware/psci/psci.c` and
`include/linux/arm-smccc.h` (SMC island). Full line citations are in each
backend header and checked by `tests/test_kernel_boot_glue.py`.

Deliberate limits / pending device evidence (T-M1-16):
- No on-device execution was performed in T-M1-24; actual SMC/ATF PSCI
  behavior, SPMI arbiter version/APID map, RPMh RSC version/TCS completion,
  PON/RTC registers, GCC halt bits and `delay()`/timebase validity on raphael
  remain unverified until T-M1-16.
- RPMh completion uses a bounded register poll (10 s timeout from pinned
  Linux) instead of RSC interrupts; SPMI uses the 1000 x 1 us status poll and
  has no interrupt controller support. Both are boot-time single-threaded.
- Only SPMI PMIC arbiter v5 long extended commands (`0x30..0x37`/`0x38..0x3f`)
  are implemented; v1-v3/v7 are rejected (SM8150 core window 0x1100 fits v5
  APID map 0x900+4*511=0x10fc, not v7's 0x2000+ map).
- XNU boot_args still carry provisional window values (`xnu_owned_size`,
  explicit `topOfKernelData`); the `/chosen` DRAM fallback reports the XNU
  window, not measured full DRAM size; ADT `arm-io`/`/cpus` contents from the
  D22AP template may require later real-device adaptation.
- No UFS/HFS+ glue (T-M1-25), USB/ECM/UDP 5140 sink (T-M1-26), cpufreq/DVFS,
  display/GPU or charging logic is implemented here; the kernel log ring has
  no transport sink bound until T-M1-26.

## Tests

- C host test `tests/test_bringup.c` (`raphael_bringup_host`) validates the
  boot_args matrix, full success path with synthetic MMIO/cmd-db/SPMI/SMC,
  exact map windows/order, CPUSS GCC writes, SPMI PON/RTC transactions, log
  milestones, and per-stage failure propagation (map, clock, platform, CPU,
  CPUSS clock halt timeout); `tools/build drivers` runs it together with the
  backend tests.
- `tools/build drivers` runs `kernel_log_host`,
  `sm8150_platform_backend_host`, `sm8150_clock_rpmh_backend_host`,
  `sm8150_cpu_backend_host` and `raphael_bringup_host` alongside existing
  module tests.
- `tests/test_kernel_boot_glue.py` (part of `./tools/check`) checks board
  facts/validator negatives/header sync/pinned citations, boot_args ABI sync
  with `boot/darwin`, exported XNU patch/series/license + pins, freestanding
  aarch64 compile of all new kernel sources, SMC `smc #0`/x4..x7-zero
  machine-code checks with mutations, module wiring and 16 source mutations
  across the five host tests (all must fail).
