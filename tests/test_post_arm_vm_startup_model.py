# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Dual-implementation post-arm_vm_init startup sequence/gate model (T-M1-PRE-09).

Pure standard-library host model accompanying
docs/post-arm-vm-init-startup-analysis.md. Pinned XNU commit
d4514f0bc1d3f944c22d92e68b646ac3fb40d452 (pins/xnu.toml:19). This file reads
ONLY patch files inside this repository via Path(__file__).resolve().parents[1];
it never accesses network, /tmp, device nodes, or private inputs outside the repo.

Two independent implementations are cross-checked on identical inputs:
  - evaluate_closed(): fixed-point prerequisite closure + per-index set-slice
    closed-form gate formulas over the candidate subsequence;
  - simulate_steps(): step-by-step sequential simulator maintaining a mutable
    completed set and stopping at the first failing node.

Gate semantics: a "blocked" result means the model refuses to continue past a
stage whose safety prerequisite (feature gate, predecessor set or secondary-CPU
startup policy) is not satisfied; it is a startup-safety model, not a claim that
the exact same C instruction faults immediately (e.g. fiq_context_init only
unmasks CNTV_CTL_EL0 and returns while DAIF masks interrupts).

The suite also checks text.index() call order in the real repository patches and
proves five deliberately broken mutants are caught at fixed inputs.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from types import MappingProxyType
from typing import Mapping
import random
import unittest

# ---------------------------------------------------------------------------
# Sourced constants (every numeric/string constant carries its origin)
# ---------------------------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parents[1]

# STARTUP_SUB_* enum values (pinned osfmk/kern/startup.h:58-82, consecutive from 0).
STARTUP_SUB_NONE = 0  # osfmk/kern/startup.h:59
STARTUP_SUB_TUNABLES = 1  # osfmk/kern/startup.h:61
STARTUP_SUB_TIMEOUTS = 2  # osfmk/kern/startup.h:62
STARTUP_SUB_LOCKS = 3  # osfmk/kern/startup.h:63
STARTUP_SUB_KPRINTF = 4  # osfmk/kern/startup.h:64
STARTUP_SUB_PMAP_STEAL = 5  # osfmk/kern/startup.h:66
STARTUP_SUB_KMEM = 6  # osfmk/kern/startup.h:67
STARTUP_SUB_ZALLOC = 7  # osfmk/kern/startup.h:68
STARTUP_SUB_KTRACE = 8  # osfmk/kern/startup.h:69
STARTUP_SUB_PERCPU = 9  # osfmk/kern/startup.h:70
STARTUP_SUB_EVENT = 10  # osfmk/kern/startup.h:71
STARTUP_SUB_CODESIGNING = 11  # osfmk/kern/startup.h:73
STARTUP_SUB_OSLOG = 12  # osfmk/kern/startup.h:74
STARTUP_SUB_MACH_IPC = 13  # osfmk/kern/startup.h:75
STARTUP_SUB_THREAD_CALL = 14  # osfmk/kern/startup.h:76
STARTUP_SUB_SYSCTL = 15  # osfmk/kern/startup.h:77
STARTUP_SUB_EXCLAVES = 16  # osfmk/kern/startup.h:78
STARTUP_SUB_EARLY_BOOT = 17  # osfmk/kern/startup.h:79

# Native XNU boot-arg names (osfmk/arm64/machine_routines.c:1131-1132; arm_init.c:584).
BOOT_ARG_CPUS = "cpus"  # osfmk/arm64/machine_routines.c:1131
BOOT_ARG_CPUMASK = "cpumask"  # osfmk/arm64/machine_routines.c:1132
BOOT_ARG_SERIAL = "serial"  # osfmk/arm/arm_init.c:584
DEFAULT_CPUS_COUNT = 8  # osfmk/arm64/machine_routines.c:1125 default cpu_boot_arg = MAX_CPUS
SINGLE_CPU_COUNT = 1  # cpus=1 limits topology_info.num_cpus at machine_routines.c:1177
MAX_CPUS = 8  # core/0001 board_config.h RAPHAEL block MAX_CPUS (patch line 867)

# Key function names.
FN_KERNEL_STARTUP_INIT_UPTO = "kernel_startup_initialize_upto"  # osfmk/kern/startup.c:397
FN_RAPHAEL_KERNEL_BRINGUP = "raphael_kernel_bringup"  # core/0001 patch line 425/494
FN_FIQ_CONTEXT_INIT = "fiq_context_init"  # osfmk/arm64/machine_routines.c:2584
FN_PE_INIT_PLATFORM = "PE_init_platform"  # pexpert/arm/pe_init.c:412
FN_PE_INIT_FIQ = "pe_init_fiq"  # pexpert/arm/pe_fiq.c:174 (empty body without HAS_GIC_V3)

# Pinned osfmk/arm/arm_init.c call-site line numbers (unpatched pin commit above).
ARM_INIT_C_PATH = "osfmk/arm/arm_init.c"
ARM_VM_INIT_CALL_LINE = 566  # arm_vm_init(xmaxmem, args);
SERIAL_INIT_CALL_LINE = 579  # const unsigned int serial_exists = serial_init();
KPRINTF_UPTO_CALL_LINE = 580  # kernel_startup_initialize_upto(STARTUP_SUB_KPRINTF);
KPRINTF_BANNER_LINE = 581  # kprintf("kprintf initialized\n");
PE_CREATE_CONSOLE_LINE = 621  # PE_create_console();
PE_INIT_PRINTF_LINE = 624  # PE_init_printf(FALSE);
CPU_MACHINE_IDLE_INIT_LINE = 632  # cpu_machine_idle_init(TRUE);
PE_INIT_PLATFORM_LATE_LINE = 634  # PE_init_platform(TRUE, &BootCpuData);
CPU_CONFIG_PANIC_LINE = 638  # if (!cpu_config_correct) -> panic at :639
ML_MAP_CPU_PIO_LINE = 642  # ml_map_cpu_pio();
CPU_TIMEBASE_INIT_LINE = 650  # cpu_timebase_init(TRUE);
KPTIMER_CURCPU_UP_LINE = 654  # kptimer_curcpu_up() under #if KPERF (:652)
PE_INIT_CPU_LINE = 657  # PE_init_cpu();
FIQ_CONTEXT_INIT_LINE = 658  # fiq_context_init(TRUE);
EARLY_RANDOM_GUARD_LINE = 672  # __stack_chk_guard = (unsigned long)early_random();
STACK_GUARD_MASK_LINE = 676  # __stack_chk_guard &= ~(0xFFULL << 8);
MACHINE_STARTUP_LINE = 677  # machine_startup(args);

# Patch file locations and line numbers inside this repository.
CORE_0001_PATCH_REL = "kernel/patches/xnu-11215.81.4/core/0001-adapt-darwinloader-boot-args-and-call-external-bringup.patch"
CORE_0001_BRINGUP_DECL_PATCH_LINE = 425  # +extern int raphael_kernel_bringup(boot_args *args);
CORE_0001_BRINGUP_CALL_PATCH_LINE = 494  # +int bringup_status = raphael_kernel_bringup(args);
CORE_0001_BRINGUP_PANIC_PATCH_LINE = 496  # +panic(...) on bringup_status != 0
CORE_0003_PATCH_REL = "kernel/patches/xnu-11215.81.4/core/0003-bind-read-only-ufs-root-to-hfs-mount.patch"
CORE_0003_ROOT_CALL_PATCH_LINE = 310  # int raphael_err = raphael_kernel_mount_root();
CORE_0004_PATCH_REL = "kernel/patches/xnu-11215.81.4/core/0004-start-usb-glue-before-root-mount.patch"
CORE_0004_USB_CALL_PATCH_LINE = 65  # int raphael_usb_err = raphael_kernel_usb_start();

# Band 0 bar coordinates (overnight instrumentation patch in sibling worktree
# worktrees/overnight-m1-guard/kernel/patches/xnu-11215.81.4/core/
# 0007-add-overnight-arm-init-checkpoint-bars-for-m1-window.patch lines 138,146,154;
# reference text only, never opened by this test).
BAR_BAND0 = 0
BAR_IDX_AFTER_VM_INIT = 5
BAR_IDX_AFTER_KPRINTF_LINE = 6
BAR_IDX_BEFORE_BRINGUP = 7

# Hardware/feature readiness gate tokens (model feature-set elements).
FEATURE_GIC = "gic_v3_ppi_and_router_ready"  # needs_gic gate (pe_fiq.c:173-176 no-op today)
FEATURE_TIMER = "timebase_counter_ticks_for_delay"  # needs_timer gate (rtclock.c:527 CNTVCT/WFE)
FEATURE_SMP = "smp_secondary_cpu_start_wired"  # needs_smp gate (cpu.c:946, IOCPU.cpp:101-107)
FEATURE_PREEMPT = "interrupts_preempt_path_safe"  # needs_preempt gate (startup.c:717,723)
FEATURE_UFS_POWER = "ufs_phy_gdsc_power_ready"  # needs_ufs_power gate (sm8150_ufs_root.c:181)
ALL_FEATURES = frozenset({
    FEATURE_GIC,
    FEATURE_TIMER,
    FEATURE_SMP,
    FEATURE_PREEMPT,
    FEATURE_UFS_POWER,
})

REASON_MISSING_PREREQ = "missing_prereq"
REASON_NEEDS_GIC = "needs_gic"
REASON_NEEDS_TIMER = "needs_timer"
REASON_NEEDS_SMP = "needs_smp"
REASON_NEEDS_PREEMPT = "needs_preempt"
REASON_NEEDS_UFS_POWER = "needs_ufs_power"


@dataclass(frozen=True)
class StageSpec:
    """One startup stage node in canonical topological spine order."""

    name: str
    source_ref: str  # relative <path>:<line> citation
    requires: tuple[str, ...]
    needs_gic: bool = False
    needs_timer: bool = False
    needs_smp: bool = False
    needs_preempt: bool = False
    needs_ufs_power: bool = False
    bar: tuple[int, int] | None = None  # band-0 bar lit immediately after completion


# Canonical model stage order. Stages 0..8 cover arm_vm_init return through the
# raphael_kernel_bringup hook and machine_startup entry; stages 9..11 extend past
# machine_startup/kernel_bootstrap to model SMP, preemption and UFS gates that
# justify cpus=1 and single-variable progression.
STAGES: tuple[StageSpec, ...] = (
    StageSpec(
        name="arm_vm_init_done",
        source_ref=f"{ARM_INIT_C_PATH}:{ARM_VM_INIT_CALL_LINE}",
        requires=(),
        bar=(BAR_BAND0, BAR_IDX_AFTER_VM_INIT),  # bar_io(5) immediately after arm_vm_init
    ),
    StageSpec(
        name="serial_and_kprintf_upto",
        source_ref=f"{ARM_INIT_C_PATH}:{SERIAL_INIT_CALL_LINE}-{KPRINTF_UPTO_CALL_LINE}",
        requires=("arm_vm_init_done",),
        # serial_init runs at :579 (bar5 already lit); STARTUP_SUB_KPRINTF hook at :580
        # runs PE_init_kprintf (pexpert/arm/pe_kprintf.c:59-72). No GIC needed here.
    ),
    StageSpec(
        name="kprintf_banner",
        source_ref=f"{ARM_INIT_C_PATH}:{KPRINTF_BANNER_LINE}",
        requires=("serial_and_kprintf_upto",),
        # bar_io(6) is AFTER kprintf("kprintf initialized\n") (0007 patch lines 144-146).
        bar=(BAR_BAND0, BAR_IDX_AFTER_KPRINTF_LINE),
    ),
    StageSpec(
        name="console_printf_idle",
        source_ref=(
            f"{ARM_INIT_C_PATH}:{PE_CREATE_CONSOLE_LINE},"
            f"{PE_INIT_PRINTF_LINE},{CPU_MACHINE_IDLE_INIT_LINE}"
        ),
        requires=("kprintf_banner",),
    ),
    StageSpec(
        name="pe_platform_late",
        source_ref=f"{ARM_INIT_C_PATH}:{PE_INIT_PLATFORM_LATE_LINE}",
        requires=("console_printf_idle",),
        # Calls pe_arm_init_interrupts -> maps gPicBase/gTimerBase via ml_io_map and
        # pe_arm_init_timer overwrites rtclock_timebase_func with empty_funcs
        # (pe_identify_machine.c:247-271). Mapping alone needs no GIC hardware.
    ),
    StageSpec(
        name="timer_fiq_enable",
        source_ref=(
            f"{ARM_INIT_C_PATH}:{ML_MAP_CPU_PIO_LINE},"
            f"{CPU_TIMEBASE_INIT_LINE},{PE_INIT_CPU_LINE}-{FIQ_CONTEXT_INIT_LINE}"
        ),
        requires=("pe_platform_late",),
        # fiq_context_init -> _enable_virtual_timer unmasks CNTV_CTL_EL0
        # (machine_routines.c:2571-2580,2588) while PE_init_cpu -> pe_init_fiq is an
        # empty no-op (pe_fiq.c:173-176). Safety gate requires GIC route readiness.
        needs_gic=True,
    ),
    StageSpec(
        name="stack_guard_and_bar7",
        source_ref=f"{ARM_INIT_C_PATH}:{EARLY_RANDOM_GUARD_LINE}-{STACK_GUARD_MASK_LINE}",
        requires=("timer_fiq_enable",),
        bar=(BAR_BAND0, BAR_IDX_BEFORE_BRINGUP),  # bar_io(7) right before bringup call
    ),
    StageSpec(
        name="raphael_kernel_bringup",
        source_ref=f"{CORE_0001_PATCH_REL}:{CORE_0001_BRINGUP_CALL_PATCH_LINE}",
        requires=("stack_guard_and_bar7",),
        # xnu_delay_us wraps delay() (raphael_xnu_glue.c:45-53,61), which loops WFE on
        # mach_absolute_time() in machine_delay_until (osfmk/arm/rtclock.c:519-529).
        # SPMI/RPMh polls use delay_us (sm8150_platform_backend.c:253, clock.c:609) but
        # need NO GIC interrupt (polling mode) -> needs_timer=True, needs_gic=False.
        needs_timer=True,
    ),
    StageSpec(
        name="machine_startup_boundary",
        source_ref=f"{ARM_INIT_C_PATH}:{MACHINE_STARTUP_LINE}",
        requires=("raphael_kernel_bringup",),
        # Entry to machine_startup -> kernel_bootstrap (machine_routines.c:506-522).
    ),
    StageSpec(
        name="smp_secondary_start",
        source_ref="osfmk/arm64/machine_routines.c:1576,1727",
        requires=("machine_startup_boundary",),
        # If secondary startup is attempted: cpus=1 skips all non-boot CPUs in
        # ml_parse_cpu_topology (num_cpus=1), so cpus=1 satisfies the policy gate
        # without FEATURE_SMP; cpus>1 requires FEATURE_SMP wiring (otherwise
        # processor_boot -> cpu_start -> PE_cpu_start_internal IOCPU.cpp:101-107).
        needs_smp=True,
    ),
    StageSpec(
        name="early_boot_preempt",
        source_ref="osfmk/kern/startup.c:717,723",
        requires=("smp_secondary_start",),
        # kernel_startup_initialize_upto(STARTUP_SUB_EARLY_BOOT) and spllo() open
        # interrupts; safe continuation requires interrupt/IPI/preempt readiness.
        needs_preempt=True,
    ),
    StageSpec(
        name="ufs_root_mount",
        source_ref=f"{CORE_0003_PATCH_REL}:{CORE_0003_ROOT_CALL_PATCH_LINE}",
        requires=("early_boot_preempt",),
        # bsd_init -> raphael_kernel_mount_root panics on nonzero (0003:310-312);
        # UFS root path leaves hw.power_on = NULL (sm8150_ufs_root.c:181) so the
        # model requires explicit UFS PHY GDSC/power readiness feature.
        needs_ufs_power=True,
    ),
)

STAGES_BY_NAME: Mapping[str, StageSpec] = MappingProxyType(
    {spec.name: spec for spec in STAGES}
)
STAGE_NAMES: tuple[str, ...] = tuple(spec.name for spec in STAGES)

# Anchors present in the REAL core/0001 patch text, mapped to model stage names in
# canonical model order (indices 0, 6, 7, 8 of STAGE_NAMES).
PATCH_ANCHORS: tuple[tuple[str, str], ...] = (
    ("arm_vm_init_done", "arm_vm_init(xmaxmem, args);"),
    ("stack_guard_and_bar7", "__stack_chk_guard &= ~(0xFFULL << 8);"),
    ("raphael_kernel_bringup", "int bringup_status = raphael_kernel_bringup(args);"),
    ("machine_startup_boundary", "machine_startup(args);"),
)


@dataclass(frozen=True)
class ModelResult:
    can_reach: bool
    first_blocked: str | None
    stop_reason: str | None
    completed: tuple[str, ...]
    lit_bars: tuple[tuple[int, int], ...]


def _validate_inputs(
    target: str,
    cpus: int,
    order: tuple[str, ...] | list[str],
    specs: Mapping[str, StageSpec],
) -> None:
    if isinstance(cpus, bool) or not isinstance(cpus, int):
        raise ValueError("cpus must be an integer")
    # cpus=0 removes the running boot CPU and hits topology assert (machine_routines.c:1304).
    if cpus < SINGLE_CPU_COUNT or cpus > MAX_CPUS:
        raise ValueError(f"cpus out of supported model domain [1, {MAX_CPUS}]: {cpus}")
    if target not in specs:
        raise ValueError(f"unknown target stage: {target!r}")
    seen: set[str] = set()
    for name in order:
        if name not in specs:
            raise ValueError(f"unknown stage in order: {name!r}")
        if name in seen:
            raise ValueError(f"duplicate stage in order: {name!r}")
        seen.add(name)
    for spec in specs.values():
        for dep in spec.requires:
            if dep not in specs:
                raise ValueError(f"stage {spec.name!r} requires unknown stage {dep!r}")


# --- Implementation A: closed-form dependency and gate evaluator ------------

def _closed_block_reason(
    name: str,
    done_set: frozenset[str],
    cpus: int,
    ready: frozenset[str],
    specs: Mapping[str, StageSpec],
) -> str | None:
    spec = specs[name]
    rules = (
        (not all(dep in done_set for dep in spec.requires), REASON_MISSING_PREREQ),
        (spec.needs_gic and FEATURE_GIC not in ready, REASON_NEEDS_GIC),
        (spec.needs_timer and FEATURE_TIMER not in ready, REASON_NEEDS_TIMER),
        (spec.needs_smp and cpus > SINGLE_CPU_COUNT and FEATURE_SMP not in ready, REASON_NEEDS_SMP),
        (spec.needs_preempt and FEATURE_PREEMPT not in ready, REASON_NEEDS_PREEMPT),
        (spec.needs_ufs_power and FEATURE_UFS_POWER not in ready, REASON_NEEDS_UFS_POWER),
    )
    return next((reason for is_bad, reason in rules if is_bad), None)


def evaluate_closed(
    target: str,
    cpus: int = DEFAULT_CPUS_COUNT,
    ready_features: frozenset[str] | set[str] = frozenset(),
    order: tuple[str, ...] = STAGE_NAMES,
    specs: Mapping[str, StageSpec] = STAGES_BY_NAME,
) -> ModelResult:
    """Closed-form reachability/gate model via slice-derived done sets."""
    _validate_inputs(target, cpus, order, specs)
    ready = frozenset(ready_features)

    # Fixed-point transitive prerequisite closure via set unions (no mutable
    # execution cursor).
    required = {target}
    while True:
        expanded = required | {dep for item in required for dep in specs[item].requires}
        if expanded == required:
            break
        required = expanded

    candidates = tuple(name for name in order if name in required)
    # In sequential early-stop execution, completed nodes before index i are
    # exactly candidates[:i]; express each index's gate verdict closed-form.
    slice_done = tuple(frozenset(candidates[:i]) for i in range(len(candidates)))
    verdicts = tuple(
        _closed_block_reason(candidates[i], slice_done[i], cpus, ready, specs)
        for i in range(len(candidates))
    )
    failed_indices = tuple(i for i, reason in enumerate(verdicts) if reason is not None)
    stop_idx = failed_indices[0] if failed_indices else len(candidates)

    completed = candidates[:stop_idx]
    first_blocked = candidates[stop_idx] if stop_idx < len(candidates) else None
    stop_reason = verdicts[stop_idx] if stop_idx < len(candidates) else None
    # Closed-form reach predicate: target is reached iff it is the last remaining
    # required candidate and no candidate before completion failed. (Any required
    # node after target in candidates is a transitive prerequisite of target that
    # would not yet be in slice_done at target's index, forcing a failure there.)
    can_reach = bool(candidates) and candidates[-1] == target and stop_idx == len(candidates)
    lit_bars = tuple(specs[n].bar for n in completed if specs[n].bar is not None)
    return ModelResult(can_reach, first_blocked, stop_reason, completed, lit_bars)


# --- Implementation B: step-by-step execution simulator ---------------------

def _sim_collect_needed(name: str, specs: Mapping[str, StageSpec], acc: set[str]) -> None:
    """DFS dependency collection (deliberately different from fixed-point BFS)."""
    if name in acc:
        return
    acc.add(name)
    for dep in specs[name].requires:
        _sim_collect_needed(dep, specs, acc)


def simulate_steps(
    target: str,
    cpus: int = DEFAULT_CPUS_COUNT,
    ready_features: frozenset[str] | set[str] = frozenset(),
    order: tuple[str, ...] = STAGE_NAMES,
    specs: Mapping[str, StageSpec] = STAGES_BY_NAME,
) -> ModelResult:
    """Sequential step simulator with explicit completed set and early break."""
    _validate_inputs(target, cpus, order, specs)
    ready = frozenset(ready_features)

    needed: set[str] = set()
    _sim_collect_needed(target, specs, needed)
    candidates = [name for name in order if name in needed]

    done: set[str] = set()
    completed: list[str] = []
    bars: list[tuple[int, int]] = []
    first_blocked: str | None = None
    stop_reason: str | None = None

    for name in candidates:
        spec = specs[name]
        missing = [dep for dep in spec.requires if dep not in done]
        reason: str | None = None
        if missing:
            reason = REASON_MISSING_PREREQ
        elif spec.needs_gic and FEATURE_GIC not in ready:
            reason = REASON_NEEDS_GIC
        elif spec.needs_timer and FEATURE_TIMER not in ready:
            reason = REASON_NEEDS_TIMER
        elif spec.needs_smp:
            if cpus == SINGLE_CPU_COUNT:
                pass  # num_cpus==1: no non-boot CPU in topology to start
            elif FEATURE_SMP not in ready:
                reason = REASON_NEEDS_SMP
        if reason is None and spec.needs_preempt and FEATURE_PREEMPT not in ready:
            reason = REASON_NEEDS_PREEMPT
        if reason is None and spec.needs_ufs_power and FEATURE_UFS_POWER not in ready:
            reason = REASON_NEEDS_UFS_POWER

        if reason is not None:
            first_blocked = name
            stop_reason = reason
            break
        done.add(name)
        completed.append(name)
        if spec.bar is not None:
            bars.append(spec.bar)

    can_reach = target in done
    return ModelResult(can_reach, first_blocked, stop_reason, tuple(completed), tuple(bars))


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------

class PostArmVmStartupModelTests(unittest.TestCase):
    """Cross-checks, source contract assertions, and model mutation proofs."""

    def test_startup_sub_enum_values_and_phase_order(self) -> None:
        """Catch wrong STARTUP_SUB_* numbering or wrong arm_vm_init phase assumption."""
        values = [
            STARTUP_SUB_NONE, STARTUP_SUB_TUNABLES, STARTUP_SUB_TIMEOUTS,
            STARTUP_SUB_LOCKS, STARTUP_SUB_KPRINTF, STARTUP_SUB_PMAP_STEAL,
            STARTUP_SUB_KMEM, STARTUP_SUB_ZALLOC, STARTUP_SUB_KTRACE,
            STARTUP_SUB_PERCPU, STARTUP_SUB_EVENT, STARTUP_SUB_CODESIGNING,
            STARTUP_SUB_OSLOG, STARTUP_SUB_MACH_IPC, STARTUP_SUB_THREAD_CALL,
            STARTUP_SUB_SYSCTL, STARTUP_SUB_EXCLAVES, STARTUP_SUB_EARLY_BOOT,
        ]
        self.assertEqual(values, list(range(18)))
        # kernel_startup_bootstrap (arm_init.c:485 -> startup.c:284) already sets
        # startup_phase to STARTUP_SUB_LOCKS before arm_vm_init.
        self.assertEqual(STARTUP_SUB_LOCKS, 3)
        self.assertEqual(STARTUP_SUB_KPRINTF, 4)
        self.assertEqual(STARTUP_SUB_KMEM, 6)
        self.assertTrue(STARTUP_SUB_LOCKS < STARTUP_SUB_KPRINTF < STARTUP_SUB_KMEM)
        self.assertTrue(STARTUP_SUB_KPRINTF < STARTUP_SUB_EARLY_BOOT)

    def test_canonical_source_refs_and_names_are_well_formed(self) -> None:
        """Catch typos in model stage names, relative citations or constants."""
        self.assertEqual(len(STAGES), len(STAGE_NAMES))
        self.assertEqual(len(set(STAGE_NAMES)), len(STAGE_NAMES))
        self.assertEqual(BOOT_ARG_CPUS, "cpus")
        self.assertEqual(BOOT_ARG_CPUMASK, "cpumask")
        self.assertEqual(BOOT_ARG_SERIAL, "serial")
        self.assertEqual(DEFAULT_CPUS_COUNT, 8)
        for spec in STAGES:
            self.assertFalse(spec.source_ref.startswith("/"), spec.source_ref)
            self.assertNotIn(" ", spec.source_ref)
            self.assertIn(":", spec.source_ref)
        self.assertEqual(FN_RAPHAEL_KERNEL_BRINGUP, "raphael_kernel_bringup")
        self.assertEqual(FN_KERNEL_STARTUP_INIT_UPTO, "kernel_startup_initialize_upto")
        self.assertEqual(FN_FIQ_CONTEXT_INIT, "fiq_context_init")
        self.assertEqual(FN_PE_INIT_PLATFORM, "PE_init_platform")
        self.assertEqual(FN_PE_INIT_FIQ, "pe_init_fiq")
        self.assertEqual(STAGES_BY_NAME["raphael_kernel_bringup"].name, FN_RAPHAEL_KERNEL_BRINGUP)
        # Verify known pinned call-line ordering within arm_init.c matches model order.
        self.assertLess(ARM_VM_INIT_CALL_LINE, SERIAL_INIT_CALL_LINE)
        self.assertLess(SERIAL_INIT_CALL_LINE, KPRINTF_UPTO_CALL_LINE)
        self.assertLess(KPRINTF_UPTO_CALL_LINE, KPRINTF_BANNER_LINE)
        self.assertLess(KPRINTF_BANNER_LINE, PE_CREATE_CONSOLE_LINE)
        self.assertLess(PE_CREATE_CONSOLE_LINE, PE_INIT_PLATFORM_LATE_LINE)
        self.assertLess(PE_INIT_PLATFORM_LATE_LINE, FIQ_CONTEXT_INIT_LINE)
        self.assertLess(FIQ_CONTEXT_INIT_LINE, EARLY_RANDOM_GUARD_LINE)
        self.assertLess(STACK_GUARD_MASK_LINE, MACHINE_STARTUP_LINE)
        self.assertLess(CORE_0001_BRINGUP_DECL_PATCH_LINE, CORE_0001_BRINGUP_CALL_PATCH_LINE)

    def test_dual_implementations_agree_full_feature_and_cpus_matrix(self) -> None:
        """Catch divergence between closed-form evaluator and step simulator."""
        targets = list(STAGE_NAMES)
        feature_sets = []
        base = tuple(sorted(ALL_FEATURES))
        for mask in range(1 << len(ALL_FEATURES)):
            feature_sets.append(frozenset(base[i] for i in range(len(base)) if mask & (1 << i)))
        self.assertEqual(len(feature_sets), 32)
        self.assertIn(tuple(sorted(ALL_FEATURES)), sorted(tuple(sorted(f)) for f in feature_sets))
        for cpus in (1, 2, 8):
            for ready in feature_sets:
                for target in targets:
                    closed = evaluate_closed(target, cpus, ready)
                    sim = simulate_steps(target, cpus, ready)
                    self.assertEqual(closed, sim, (cpus, ready, target))

    def test_dual_agree_on_shuffled_and_partial_orders_and_missing_prereqs(self) -> None:
        """Catch order-dependent assumptions or silent missing-prerequisite acceptance."""
        rng = random.Random(20270101)
        ready_pool = [frozenset(), frozenset({FEATURE_TIMER}),
                      frozenset({FEATURE_GIC, FEATURE_TIMER}), ALL_FEATURES]
        for trial in range(120):
            shuffled = list(STAGE_NAMES)
            rng.shuffle(shuffled)
            # Half the trials drop 1..3 stages to model missing prerequisites in input.
            if trial % 2 == 1:
                drop = rng.sample(range(len(shuffled)), k=1 + trial % 3)
                for idx in sorted(drop, reverse=True):
                    shuffled.pop(idx)
            order = tuple(shuffled)
            for cpus in (1, 2, 8):
                for ready in ready_pool:
                    for target in (STAGE_NAMES[trial % len(STAGE_NAMES)], "kprintf_banner"):
                        closed = evaluate_closed(target, cpus, ready, order=order)
                        sim = simulate_steps(target, cpus, ready, order=order)
                        self.assertEqual(closed, sim, (trial, target, cpus, order))

    def test_canonical_raphael_progression_stops_and_bar_expectations(self) -> None:
        """Pin down model behavior on explicit feature sets (non-vacuous baselines)."""
        # 1. With GIC ready + timer running + cpus=1, bringup hook itself is reached
        #    (polling bringup needs_timer but not needs_gic once past timer_fiq gate).
        r1_closed = evaluate_closed("raphael_kernel_bringup", cpus=1,
                                    ready_features={FEATURE_GIC, FEATURE_TIMER})
        self.assertTrue(r1_closed.can_reach)
        self.assertIsNone(r1_closed.first_blocked)
        self.assertEqual(r1_closed.lit_bars[-1], (BAR_BAND0, BAR_IDX_BEFORE_BRINGUP))

        # 2. Without GIC route, model blocks at timer_fiq_enable: bar5 and bar6 are
        #    already lit (both precede :642-:658), while bar7 is still dark.
        r2 = evaluate_closed("raphael_kernel_bringup", cpus=1,
                             ready_features={FEATURE_TIMER})
        self.assertFalse(r2.can_reach)
        self.assertEqual(r2.first_blocked, "timer_fiq_enable")
        self.assertEqual(r2.stop_reason, REASON_NEEDS_GIC)
        self.assertEqual(r2.lit_bars, ((BAR_BAND0, BAR_IDX_AFTER_VM_INIT),
                                      (BAR_BAND0, BAR_IDX_AFTER_KPRINTF_LINE)))
        self.assertEqual(r2, simulate_steps("raphael_kernel_bringup", 1, {FEATURE_TIMER}))

        # 3. Between serial_init/kprintf_upto and kprintf_banner completion, bar5 is
        #    lit while bar6 is still dark (proves blind window :579-:581 before bar6).
        partial_order = ("arm_vm_init_done", "serial_and_kprintf_upto")
        r3a_closed = evaluate_closed("serial_and_kprintf_upto", cpus=1,
                                     ready_features={FEATURE_GIC, FEATURE_TIMER},
                                     order=partial_order)
        r3a_sim = simulate_steps("serial_and_kprintf_upto", cpus=1,
                                 ready_features={FEATURE_GIC, FEATURE_TIMER},
                                 order=partial_order)
        self.assertEqual(r3a_closed, r3a_sim)
        self.assertTrue(r3a_closed.can_reach)
        self.assertEqual(r3a_closed.lit_bars, ((BAR_BAND0, BAR_IDX_AFTER_VM_INIT),))
        r3b = evaluate_closed("kprintf_banner", cpus=1,
                              ready_features={FEATURE_GIC, FEATURE_TIMER})
        self.assertTrue(r3b.can_reach)
        self.assertEqual(r3b.lit_bars[-1], (BAR_BAND0, BAR_IDX_AFTER_KPRINTF_LINE))

        # 4. cpus=8 without SMP wiring blocks at smp_secondary_start (after bringup);
        #    cpus=1 passes that gate without FEATURE_SMP but needs PREEMPT for spllo.
        feats_no_smp = {FEATURE_GIC, FEATURE_TIMER, FEATURE_PREEMPT, FEATURE_UFS_POWER}
        r8 = evaluate_closed("early_boot_preempt", cpus=8, ready_features=feats_no_smp)
        self.assertFalse(r8.can_reach)
        self.assertEqual(r8.first_blocked, "smp_secondary_start")
        self.assertEqual(r8.stop_reason, REASON_NEEDS_SMP)
        r8_one = evaluate_closed("ufs_root_mount", cpus=1, ready_features=feats_no_smp)
        self.assertTrue(r8_one.can_reach)
        self.assertEqual(r8_one, simulate_steps("ufs_root_mount", 1, feats_no_smp))

        # 5. UFS GDSC/power gate blocks root mount even with GIC/timer/SMP/preempt.
        feats_no_ufs = {FEATURE_GIC, FEATURE_TIMER, FEATURE_SMP, FEATURE_PREEMPT}
        r_ufs = evaluate_closed("ufs_root_mount", cpus=1, ready_features=feats_no_ufs)
        self.assertFalse(r_ufs.can_reach)
        self.assertEqual(r_ufs.first_blocked, "ufs_root_mount")
        self.assertEqual(r_ufs.stop_reason, REASON_NEEDS_UFS_POWER)

    def test_invalid_inputs_raise_in_both_implementations(self) -> None:
        """Catch silent acceptance of cpus=0/negative/over-MAX or malformed order."""
        for bad_cpus in (0, -1, 9, True, "1"):
            for fn in (evaluate_closed, simulate_steps):
                with self.assertRaises(ValueError):
                    fn("raphael_kernel_bringup", cpus=bad_cpus)  # type: ignore[arg-type]
        for fn in (evaluate_closed, simulate_steps):
            with self.assertRaises(ValueError):
                fn("no_such_stage")
            with self.assertRaises(ValueError):
                fn("kprintf_banner", order=("no_such_stage",))
            with self.assertRaises(ValueError):
                fn("kprintf_banner", order=("arm_vm_init_done", "arm_vm_init_done"))
        # Valid boundary cpus values do not raise.
        self.assertTrue(evaluate_closed("arm_vm_init_done", cpus=MAX_CPUS).can_reach)

    # --- Source contract static checks against real repository patches -------

    def _load_patch(self, rel: str) -> str:
        path = REPO_ROOT / rel
        self.assertTrue(path.is_file(), f"missing repository patch: {rel}")
        return path.read_text(encoding="utf-8")

    def test_source_contract_core_0001_anchor_order(self) -> None:
        """Catch patch reordering of arm_vm_init/bringup/stack guard/machine_startup."""
        core_dir = REPO_ROOT / "kernel/patches/xnu-11215.81.4/core"
        matches = [
            p for p in sorted(core_dir.glob("*.patch"))
            if "arm_vm_init(xmaxmem, args)" in p.read_text(encoding="utf-8")
            and "raphael_kernel_bringup(" in p.read_text(encoding="utf-8")
        ]
        self.assertEqual(len(matches), 1, [p.name for p in matches])
        self.assertEqual(matches[0].name, Path(CORE_0001_PATCH_REL).name)
        text = matches[0].read_text(encoding="utf-8")

        # >=4 model-referenced call anchors in canonical order.
        self.assertGreaterEqual(len(PATCH_ANCHORS), 4)
        model_indices = [STAGE_NAMES.index(stage) for stage, _ in PATCH_ANCHORS]
        self.assertEqual(model_indices, sorted(model_indices))
        self.assertEqual(len(set(model_indices)), len(model_indices))
        for idx in range(len(PATCH_ANCHORS) - 1):
            stage_a, anchor_a = PATCH_ANCHORS[idx]
            stage_b, anchor_b = PATCH_ANCHORS[idx + 1]
            self.assertLess(STAGE_NAMES.index(stage_a), STAGE_NAMES.index(stage_b))
            self.assertTrue(text.index(anchor_a) < text.index(anchor_b),
                            (stage_a, stage_b))

        # Also check post-bringup patch text includes the non-zero panic path and
        # machine_startup AFTER the bringup call in the arm_init diff body.
        arm_init_section = text[text.index("diff --git a/osfmk/arm/arm_init.c"):]
        arm_init_section = arm_init_section[:arm_init_section.index("diff --git a/osfmk/arm/pmap/pmap.c")]
        self.assertTrue(
            arm_init_section.index("int bringup_status = raphael_kernel_bringup(args);")
            < arm_init_section.index('panic("%s: raphael kernel bringup failed (%d)"')
            < arm_init_section.index("machine_startup(args);")
        )

        # Non-vacuity: reversing a known-ordered anchor pair must fail index check.
        with self.assertRaises(AssertionError):
            self.assertTrue(
                text.index("machine_startup(args);") < text.index("arm_vm_init(xmaxmem, args);")
            )

    def test_source_contract_core_0003_0004_bsd_hooks_order(self) -> None:
        """Catch wrong assumption that UFS/USB hooks live in raphael_kernel_bringup."""
        p3 = self._load_patch(CORE_0003_PATCH_REL)
        p4 = self._load_patch(CORE_0004_PATCH_REL)
        # core/0003 places raphael_kernel_mount_root AFTER inittodr(0) in bsd_init,
        # replacing vfs_mountroot; core/0004 places USB start BEFORE inittodr/mount.
        i_inittodr_3 = p3.rindex("\tbsd_init_kprintf(\"calling inittodr\\n\");")
        i_mount_call = p3.index("int raphael_err = raphael_kernel_mount_root();")
        self.assertTrue(i_inittodr_3 < i_mount_call)
        i_usb_call = p4.index("int raphael_usb_err = raphael_kernel_usb_start();")
        i_inittodr_4 = p4.index("\tbsd_init_kprintf(\"calling inittodr\\n\");")
        self.assertTrue(i_usb_call < i_inittodr_4)
        # Model anchors for UFS live in core/0003, not in core/0001 bringup call body.
        self.assertIn(CORE_0003_PATCH_REL, STAGES_BY_NAME["ufs_root_mount"].source_ref)
        self.assertNotIn("raphael_kernel_mount_root", self._load_patch(CORE_0001_PATCH_REL))

    # --- >=3 model mutation negatives (5 provided) ---------------------------

    def test_mutant_1_cpus_one_exemption_removed_causes_false_smp_block(self) -> None:
        """Mutant ignores cpus=1 exemption on needs_smp gate -> false block caught."""
        target = "smp_secondary_start"
        cpus = 1
        ready = {FEATURE_GIC, FEATURE_TIMER}  # intentionally no FEATURE_SMP

        base_closed = evaluate_closed(target, cpus, ready)
        base_sim = simulate_steps(target, cpus, ready)
        self.assertTrue(base_closed.can_reach)
        self.assertTrue(base_sim.can_reach)

        # Mutant simulator drops the `cpus == 1` short-circuit for needs_smp.
        def mutant_sim_needs_smp_ignores_cpus_one() -> ModelResult:
            specs = STAGES_BY_NAME
            done: set[str] = set()
            completed: list[str] = []
            bars: list[tuple[int, int]] = []
            # Canonical prefix up to target as the candidate chain.
            order = STAGE_NAMES[:STAGE_NAMES.index(target) + 1]
            for name in order:
                spec = specs[name]
                if not set(spec.requires).issubset(done):
                    return ModelResult(False, name, REASON_MISSING_PREREQ, tuple(completed), tuple(bars))
                if spec.needs_gic and FEATURE_GIC not in ready:
                    return ModelResult(False, name, REASON_NEEDS_GIC, tuple(completed), tuple(bars))
                if spec.needs_timer and FEATURE_TIMER not in ready:
                    return ModelResult(False, name, REASON_NEEDS_TIMER, tuple(completed), tuple(bars))
                # MUTATION: removed `cpus != SINGLE_CPU_COUNT` condition here.
                if spec.needs_smp and FEATURE_SMP not in ready:
                    return ModelResult(False, name, REASON_NEEDS_SMP, tuple(completed), tuple(bars))
                if spec.needs_preempt and FEATURE_PREEMPT not in ready:
                    return ModelResult(False, name, REASON_NEEDS_PREEMPT, tuple(completed), tuple(bars))
                done.add(name)
                completed.append(name)
                if spec.bar is not None:
                    bars.append(spec.bar)
            return ModelResult(target in done, None, None, tuple(completed), tuple(bars))

        mutant = mutant_sim_needs_smp_ignores_cpus_one()
        self.assertFalse(mutant.can_reach)
        self.assertEqual(mutant.first_blocked, "smp_secondary_start")
        self.assertNotEqual(mutant.can_reach, base_sim.can_reach)
        self.assertNotEqual(mutant.first_blocked, base_sim.first_blocked)
        self.assertNotEqual(mutant, base_closed)

    def test_mutant_2_removing_needs_gic_on_fiq_stage_erases_block(self) -> None:
        """Mutant specs drop needs_gic on timer_fiq_enable -> blocked stage vanishes."""
        target = "raphael_kernel_bringup"
        cpus = 1
        ready = {FEATURE_TIMER}  # GIC intentionally NOT ready

        base_closed = evaluate_closed(target, cpus, ready)
        base_sim = simulate_steps(target, cpus, ready)
        self.assertFalse(base_closed.can_reach)
        self.assertEqual(base_closed.first_blocked, "timer_fiq_enable")
        self.assertEqual(base_closed.lit_bars, ((BAR_BAND0, BAR_IDX_AFTER_VM_INIT),
                                               (BAR_BAND0, BAR_IDX_AFTER_KPRINTF_LINE)))

        mutant_specs = dict(STAGES_BY_NAME)
        mutant_specs["timer_fiq_enable"] = replace(
            mutant_specs["timer_fiq_enable"], needs_gic=False
        )
        mutant_closed = evaluate_closed(target, cpus, ready, specs=mutant_specs)
        mutant_sim = simulate_steps(target, cpus, ready, specs=mutant_specs)

        self.assertTrue(mutant_closed.can_reach)
        self.assertTrue(mutant_sim.can_reach)
        self.assertIsNone(mutant_closed.first_blocked)
        self.assertEqual(mutant_closed.lit_bars[-1], (BAR_BAND0, BAR_IDX_BEFORE_BRINGUP))
        # Cross-implementation check: mutant closed disagrees with intact simulator.
        self.assertNotEqual(mutant_closed, base_sim)
        self.assertNotEqual(mutant_closed.can_reach, base_closed.can_reach)
        self.assertNotEqual(mutant_closed.lit_bars, base_closed.lit_bars)
        # Both intact engines agree on the mutant spec, so two baseline engines
        # cross-checking each other would NOT catch this spec drift alone; the
        # fixed expected baseline assertions above (lit bar 6 vs 7) do catch it.
        self.assertEqual(mutant_closed, mutant_sim)
        self.assertNotEqual(mutant_sim, base_sim)

    def test_mutant_3_swapped_kprintf_order_and_dependency_blind_closed_model(self) -> None:
        """Swap kprintf banner with its prerequisite; blind closed model misses it."""
        # Swapping positions 1 and 2 puts kprintf_banner before serial_and_kprintf_upto.
        swapped_order = list(STAGE_NAMES)
        swapped_order[1], swapped_order[2] = swapped_order[2], swapped_order[1]
        swapped_order = tuple(swapped_order)
        ready = {FEATURE_GIC, FEATURE_TIMER}

        # Both intact models detect missing_prereq at kprintf_banner and agree.
        ref_closed = evaluate_closed("kprintf_banner", 1, ready, order=swapped_order)
        ref_sim = simulate_steps("kprintf_banner", 1, ready, order=swapped_order)
        self.assertEqual(ref_closed, ref_sim)
        self.assertFalse(ref_sim.can_reach)
        self.assertEqual(ref_sim.first_blocked, "kprintf_banner")
        self.assertEqual(ref_sim.stop_reason, REASON_MISSING_PREREQ)

        # Mutant closed model ignores `requires` (dependency-blind) on same input.
        def mutant_closed_ignore_requires() -> ModelResult:
            candidates = tuple(n for n in swapped_order if n in ("arm_vm_init_done", "serial_and_kprintf_upto", "kprintf_banner"))
            # MUTATION: no prerequisite check at all; gate list empty for these nodes.
            completed = candidates
            return ModelResult(
                can_reach="kprintf_banner" in completed,
                first_blocked=None,
                stop_reason=None,
                completed=completed,
                lit_bars=tuple(STAGES_BY_NAME[n].bar for n in completed if STAGES_BY_NAME[n].bar is not None),
            )

        mutant = mutant_closed_ignore_requires()
        self.assertTrue(mutant.can_reach)  # mutant wrongly claims kprintf reached
        self.assertEqual(mutant.lit_bars[-1], (BAR_BAND0, BAR_IDX_AFTER_KPRINTF_LINE))
        self.assertNotEqual(mutant.can_reach, ref_sim.can_reach)
        self.assertNotEqual(mutant.first_blocked, ref_sim.first_blocked)
        self.assertNotEqual(mutant, ref_closed)

    def test_mutant_4_preempt_and_ufs_gates_removed_change_stop_points(self) -> None:
        """Removing needs_preempt/needs_ufs_power shifts first_blocked downstream."""
        target = "ufs_root_mount"
        cpus = 1
        ready = {FEATURE_GIC, FEATURE_TIMER, FEATURE_UFS_POWER}  # preempt missing

        base = simulate_steps(target, cpus, ready)
        self.assertFalse(base.can_reach)
        self.assertEqual(base.first_blocked, "early_boot_preempt")
        self.assertEqual(base.stop_reason, REASON_NEEDS_PREEMPT)

        mutant_specs = dict(STAGES_BY_NAME)
        mutant_specs["early_boot_preempt"] = replace(
            mutant_specs["early_boot_preempt"], needs_preempt=False
        )
        mutant = evaluate_closed(target, cpus, ready, specs=mutant_specs)
        self.assertTrue(mutant.can_reach)
        self.assertIsNone(mutant.first_blocked)
        self.assertNotEqual(mutant.first_blocked, base.first_blocked)
        self.assertNotEqual(mutant, base)

    def test_mutant_5_smp_feature_forced_present_cannot_distinguish_wiring(self) -> None:
        """Mutant hardcodes FEATURE_SMP present -> cpus=8 without SMP wiring mis-passes."""
        target = "smp_secondary_start"
        cpus = 8
        ready = {FEATURE_GIC, FEATURE_TIMER}  # SMP wiring missing

        base_closed = evaluate_closed(target, cpus, ready)
        self.assertFalse(base_closed.can_reach)
        self.assertEqual(base_closed.stop_reason, REASON_NEEDS_SMP)

        # Mutant injects FEATURE_SMP into the ready set before evaluating.
        mutant_ready = set(ready) | {FEATURE_SMP}
        mutant_closed = evaluate_closed(target, cpus, mutant_ready)
        mutant_sim = simulate_steps(target, cpus, ready, specs=dict(STAGES_BY_NAME))
        self.assertTrue(mutant_closed.can_reach)
        self.assertFalse(mutant_sim.can_reach)
        self.assertNotEqual(mutant_closed.can_reach, mutant_sim.can_reach)
        self.assertNotEqual(mutant_closed.first_blocked, mutant_sim.first_blocked)
        self.assertNotEqual(mutant_closed, base_closed)


if __name__ == "__main__":
    unittest.main()
