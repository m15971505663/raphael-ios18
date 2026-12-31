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
