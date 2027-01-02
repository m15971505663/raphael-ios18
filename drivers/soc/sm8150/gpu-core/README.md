# SM8150/Adreno 640 GPU single-ring core module

<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->

`drivers/soc/sm8150/gpu-core` is the first GPU subsystem external driver
module for `T-M3-PRE-03` under ADR-0004 B1. It is a pure C11 portable core
implementing the versioned GPU ABI handshake and the single-hardware-ring
job-boundary scheduler/timeline contract frozen by the `T-M3-PRE-01` research
model (`tests/gpu_pre/`). It contains no MMIO, GMU/HFI/zap/CP or SMMU access,
page tables, firmware loading, locking, IOKit, allocation, timing hardware or
libc calls; the module object references zero undefined external symbols.

## Files

- `include/sm8150_gpu_abi.h`: versioned ABI magic/version, result codes and
  `sm8150_gpu_abi_probe()` handshake declaration.
- `include/sm8150_gpu_core.h`: scheduler/timeline public API, fixed-capacity
  context storage (`struct sm8150_gpu_core`) and contract constants.
- `src/sm8150_gpu_core.c`: self-contained C11 implementation and module marker
  (`raphael_sm8150_gpu_core_marker`, string `raphael-sm8150-gpu-core-module`).
- `tests/test_gpu_core.c`: named-check host contract tests compiled and run by
  `./tools/build drivers` (`gpu_core_host`).
- `module.json`: module contract (`module.json` v1, subsystem `gpu`,
  `depends = []`, exported headers, `link_check` symbol
  `sm8150_gpu_core_init`).

## ABI and lifecycle contract

1. **Versioned handshake and handles.** `sm8150_gpu_abi_probe()` returns the
   ABI magic (`0x47505531`, "GPU1"), ABI version `1`, info struct size and
   core contract version `1`. `sm8150_gpu_config` and `sm8150_gpu_job_desc`
   carry `version`/`struct_size` and reject mismatches without mutating state.
   Capacity bounds and `hang_ticks` are validated against the fixed
   `SM8150_GPU_CORE_MAX_*_CAP` limits. The kernel context must be
   zero-initialized before the first `sm8150_gpu_core_init()`; repeated init is
   rejected (`SM8150_GPU_ERR_WRONG_STATE`). All objects use slot + generation
   handles; closing, destroying or releasing invalidates old handles and bumps
   the generation on reuse.
2. **Single ring and timeline.** At most one job is in flight and a running
   job is never preempted mid-job. `sm8150_gpu_core_step()` advances one work
   unit; only `sm8150_gpu_core_interrupt()` after the last work unit retires
   the job and applies queue `reached`/`fault` updates, event signals and
   program served-unit accounting. Event values are monotonic (backwards
   signal returns `SM8150_GPU_ERR_EVENT_BACKWARDS`).
3. **Readiness gates.** A job is ready only when its queue satisfies
   `reached >= job_value - 1` and every event wait satisfies
   `event.value >= wait.value`.
4. **Job-boundary ordering.** Ready render-server (Desktop) program jobs come
   first; then the non-render-server program with the smallest cumulative
   served `work_units`; then the queue with the oldest `served_seq`; then
   arrival order. `served_units` and `served_seq` are deterministic counters,
   never wall-clock reads.
5. **Hang detection and recovery.** `sm8150_gpu_core_tick()` uses an optional
   injected `sm8150_gpu_progress_probe` callback + `void *ctx` (or, when NULL,
   whether `step()` advanced since the previous probe). Reaching
   `config.hang_ticks` consecutive no-progress ticks sets `hung`, increments
   `ring_failures` and returns `false` exactly once per stall; further ticks
   stay silent until progress or recovery resets it.
   `sm8150_gpu_core_recover(blame)` skips (`fault_value`, `reached`, signal
   delivery) a culprit (`blame == true`), a job that already stood through one
   unblamed recovery (`stood == true`), or a job whose program is closed;
   otherwise it replays the in-flight job from work unit zero with
   `stood = true`. A closed program's job is never restarted.
6. **Reference-counted lifetime.** Queues and jobs hold references to their
   program; jobs hold references to their wait/signal events. Closed
   program/event handles are immediately invalid while referenced storage
   remains valid until the last job retires. Queue destruction fails with
   `SM8150_GPU_ERR_BUSY` while jobs remain. After all closes/destroys/releases
   and retirements, `sm8150_gpu_core_live_objects()` returns zero.

## Design basis and source boundaries

- ADR-0004 B1 (`docs/adr/0004-gpu-turnipmetal-style.md`) fixing single-ring +
  job-boundary priority + `progress()` hang detection until real Adreno 640
  preemption capability is proven by `T-M3-PRE-04`.
- Contract semantics from the repository's `T-M3-PRE-01` host model
  (`tests/gpu_pre/`) and `docs/gpu-pre-research.md` section 6; this module is an
  independent C11 implementation in `drivers/soc/sm8150/gpu-core/` and does not
  include or copy `tests/gpu_pre/`.
- The `sm8150_gpu_abi_probe()` version + `struct_size` handshake idea follows
  the upstream TurnipMetal `gpu_abi.h` convention pinned in
  `pins/gpu-userland.toml [turnipmetal]`; no upstream source file or code
  fragment is copied into this module.
- No constant here is an Adreno 640 hardware fact: capacities, `work_units`
  bounds, `hang_ticks` and ABI/core version `1` are contract limits only.
  Hardware timing, preemption revision and page/SMMU facts must be sourced
  later from `T-M3-PRE-04` evidence and `boards/raphael/board.toml`.

## Host tests and mutation coverage

- `./tools/build drivers` compiles `tests/test_gpu_core.c` with
  `-std=c11 -Wall -Wextra -Werror -O2` and runs it (141 named checks).
- `tests/test_gpu_core_module.py` verifies module/`modules.toml`/subsystem
  manifest wiring (module only in `debug`, absent from `daily` and
  `recovery`) and compiles/runs the C test directly against mutated module
  source copies. Each mutation must compile with rc 0 and exit non-zero with
  the specific `FAIL <name>` check:
  - `queue_predecessor_reached_removed` -> `queue_reached_blocks_later_same_queue_job`
  - `event_wait_removed` -> `wait_blocks_until_event_reached`
  - `desktop_priority_removed` -> `desktop_job_boundary_priority`
  - `fairness_least_served_removed` -> `fairness_least_served_program`
  - `queue_round_robin_removed` -> `queue_round_robin_at_boundary`
  - `hang_threshold_removed` -> `tick_reports_hang_once_at_threshold`
  - `hang_single_notification_removed` -> `tick_reports_hang_once_at_threshold`
  - `closed_program_skip_removed` -> `recover_skips_closed_program_job`
  - `stood_rule_removed` -> `recover_stood_skipped_second_time`

## Limits

- Portable host-tested core only: no GMU/HFI/zap/CP or SMMU MMIO, no page
  tables, no firmware loading and no real-device/L5 validation.
- Not part of the `daily` or `recovery` profiles; enabled only in `debug` for
  macOS `kernel.yml` L3 object compilation/link validation.
- Future GPU memory/residency/space/SMMU core and kernel glue are separate
  follow-up tasks after this module interface is frozen.

## Vendored ArmSmmu4KPaged MIT core

- `T-M3-PRE-05` selectively vendors the minimal pure C `ArmSmmu4KPaged` stage-1
  page-table core from TurnipMetal commit
  `c84ebbe5011923757825a0e3c980fcba08983913`
  (`https://github.com/yzddmr6/TurnipMetal`, pinned by
  `pins/gpu-userland.toml [turnipmetal]`): `include/ArmSmmu4K.h`,
  `include/ArmSmmu4KPaged.h` and `src/arm_smmu4k/ArmSmmu4KPaged.c` are byte-for-byte
  upstream copies with `local_modifications = []` recorded in `ORIGIN.toml`.
- Licence and origin: TurnipMetal `kernel/` files are MIT (upstream `NOTICE:11`);
  `ARM_SMMU4K_LICENSE.txt` preserves the upstream `kernel/ArmSmmu4K/LICENSE` MIT
  text. Per upstream `NOTICE:35-38`, `ArmSmmu4K.h` also originates from
  `https://github.com/UniXNU/ArmSmmu4K` commit
  `3ba92451bd44bb742d11758fbfcd3a446ecad685` (MIT), while `ArmSmmu4KPaged.h/.c`
  are authored in TurnipMetal (MIT). `ORIGIN.toml` records both origin chains.
- Why it links into the XNU module: the core is pure C11 with only
  `<stddef.h>`/`<stdint.h>`, no libc, no MMIO, no TLB instruction and no C++
  runtime; allocation, CPU mapping, cache publish and ownership are injected via
  the `ArmSmmu4KPagedPages` hooks and runs via `ArmSmmu4KPagedRuns`. Compiled
  with the kernel-style flags (`-fno-builtin -fno-stack-protector`), the object
  has zero undefined external symbols (`nm -u`), so it joins the existing
  `sm8150_gpu_core` module in the `debug` profile only (still absent from
  `daily` and `recovery`).
- Tests: `tests/test_arm_smmu4k_paged.c` is a hook-injected host C test
  (`tests/test_gpu_smmu4k_import.py` compiles/runs it, verifies `ORIGIN.toml`
  hashes/licence, checks `nm -u == 0` and runs six source mutations). It
  covers init/config rejection, reserve allocation rollback, map/unmap/trim/
  TLB plans, attribute encoding, shared subtrees and teardown live-page release.
- Limits: this is the table-building/planning core only. It does not touch
  SM8150 SMMU MMIO/registers, program hardware TLB broadcasts or shared-subtree
  firmware policy, and has no real-device/L5 validation; the ARM LPAE 4K-granule
  format is an architecture specification fact while IOVA windows and TLB
  timing constraints still need later hardware evidence.

## Self-written IOVA allocator and ArmSmmu4KPaged bridge

- `T-M3-PRE-07` adds `include/sm8150_gpu_iova.h`, `src/sm8150_gpu_iova.c`,
  `tests/test_gpu_iova.c` and `tests/test_gpu_iova_bridge.py` (BSD-2-Clause-Patent,
  self-written, not vendored; `ORIGIN.toml` is unchanged). The module stays
  `debug`-only and is absent from `daily` and `recovery`.
- `struct sm8150_gpu_iova_alloc` is a deterministic first-fit interval
  allocator over a caller-supplied window `[window_start, window_end)` with
  caller-supplied free-region and exact allocated-record arrays (no dynamic
  allocation). Free regions stay sorted by address; `alloc_range` aligns the
  region start up to `align`, rejects `bytes` that are zero/unaligned or larger
  than the window, rejects `aligned + bytes` overflow, and returns
  `ArmSmmu4KCapacity` without mutating any state when a split would exceed
  `capacity` (free slots or allocated-record slots). `free_range` requires an
  exact match against a live allocation record (partial, duplicate, unknown
  and out-of-window releases are rejected without change) and immediately
  merges adjacent free regions on both sides. `allocated_bytes`, `free_bytes`,
  `free_regions` and `owns_range` expose read-only invariants.
- `struct sm8150_gpu_iova_bridge` binds an initialized `ArmSmmu4KPagedSpace`
  to that allocator; `bridge_init` rejects a window outside the space's
  `iova_start..iova_end` (or `[0, 1 << input_bits)` when both are zero). All
  window bounds, alignment, capacity and attribute values are caller-supplied
  contract parameters, not SM8150 hardware constants.
- `sm8150_gpu_iova_map(bytes, runs, attrs, reservation, out_iova, plan)`:
  validates arguments and requires a zero-initialized caller reservation;
  allocates IOVA first-fit; calls `ArmSmmu4KPagedNeed` (failure frees IOVA);
  reserves the needed table pages (failure cancels and frees IOVA); calls
  `ArmSmmu4KPagedMap`; on any failure frees the IOVA and cancels leftover
  reservation pages, and on success also cancels leftover reservation pages so
  the reservation is empty on every return path (no table-page leak).
- `sm8150_gpu_iova_unmap(iova, bytes, expect, retired, capacity, plan)`
  forwards to `ArmSmmu4KPagedUnmap` and returns the exact IOVA range to the
  allocator only when the unmap succeeded; failures including
  `StateMismatch` leave the IOVA owned. The bridge never calls
  `ArmSmmu4KPagedRelease`. Real hardware ordering is: `Unmap` -> caller TLBI
  per `plan.kind` (`Pages`/`Asid`, including `walk`/`rolled_back`) -> caller
  `TLBSYNC` -> `ArmSmmu4KPagedRelease`. Like the vendored core, the bridge adds
  no lock; the caller serializes access to the space.
- Tests: `test_gpu_iova.c` covers init rejection, first-fit/alignment,
  exact-match free and adjacent merge, Capacity state preservation, window
  bounds and `aligned + bytes` overflow, bridge init/roundtrip/Lookup,
  map failures (Need/Reserve/malformed and partial runs) with IOVA and page
  rollback, unmap attribute-mismatch and external-mapping paths, and
  simulated TLBSYNC + `ArmSmmu4KPagedRelease`/`Teardown` with zero live mock
  pages. `test_gpu_iova_bridge.py` compiles with the kernel-style flags
  (`-fno-builtin -fno-stack-protector -Wall -Wextra -Werror`), enforces the
  `nm -u` whitelist (`ArmSmmu4KPagedNeed/Reserve/Cancel/Map/Unmap` only) and
  empty `nm -u` after `ld -r` with `ArmSmmu4KPaged.o`, and runs eight source
  mutations:
  - `alloc_align_round_up_removed` -> `alloc_aligns_up_within_region`
  - `alloc_window_end_boundary_off_by_one` -> `alloc_exact_window_fill_allowed`
  - `free_merge_adjacent_removed` -> `free_merges_adjacent_regions`
  - `alloc_capacity_failure_mutates_state` -> `alloc_capacity_failure_preserves_state`
  - `bridge_map_failure_iova_leak` -> `bridge_map_malformed_run_returns_iova`
  - `bridge_map_failure_cancel_removed` -> `bridge_map_malformed_run_returns_reserved_pages`
  - `bridge_unmap_releases_iova_on_failure` -> `bridge_unmap_mismatch_keeps_iova`
  - `alloc_overflow_check_removed` -> `alloc_rejects_aligned_end_overflow`
- Limits: no SM8150 SMMU MMIO, no hardware TLBI/TLBSYNC timing, no GPU memory
  residency/space/page lifetime policy, no real-device or L5 validation; IOVA
  windows and alignment are contract parameters awaiting hardware evidence.

### T-M3-01 SMMU backend core (debug-only)

`src/sm8150_smmu_backend.c` (`sm8150_smmu_backend.h`, T-M3-01) adds the
debug-only SM8150 SMMUv2 register-sequencing core: ARM IHI 0062 context-bank
offset constants, the `identitySync`-style `TLBI -> TLBSYNC -> TLBSTATUS`
primitive with a hard `max_polls` budget, the active-stage-1 ASID conflict
scan, TTBR0/ASID programming and the `sm8150_smmu_bridge_unmap_and_release`
sequence (Unmap -> TLBI/TLBSYNC -> Release; a sync timeout skips Release).
All MMIO goes through injected `read32`/`write32` callbacks — no absolute
address, no physical base, no libc (zero undefined symbols after `ld -r`
with `sm8150_gpu_iova.o` + `ArmSmmu4KPaged.o`). Host tests:
`tests/test_smmu_backend.c` driven by `tests/test_gpu_smmu_backend.py`
(offset/order/timeout contract, 4 mutations, sanitizer builds); real SMMU
MMIO timing and ASID allocation on hardware remain unverified.
