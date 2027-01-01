"""Host-side models for T-M1-PRE-10 early pmap tt allocation analysis.

Pure standard-library unittest; no network, no device, no dependency on
pre-existing files under /tmp.  A few contract tests read repository files
relative to the worktree root to keep the modelled constants anchored to the
checked-in RAPHAEL patches, board facts and bring-up driver headers.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# ---------------------------------------------------------------------------
# RAPHAEL 16 KiB / ARM_LARGE_MEMORY geometry (pinned XNU + core/0001)
# ---------------------------------------------------------------------------
PAGE_SIZE = 0x4000
HOST_PAGE_SIZE = 0x4000
LEAF_PAGE_SIZE_16K = 0x4000
LEAF_PAGE_SIZE_4K = 0x1000
TWO_MIB = 0x200000
ARM_TT_L1_SIZE = 0x1000000000  # 64 GiB for 16 KiB granule
ARM_TT_L2_SIZE = 0x02000000    # 32 MiB per L2 twig entry

G_PHYS_BASE = 0x80000000
G_VIRT_BASE = 0xFFFFFE0006000000
XNU_MEM_SIZE = 0xBE000000
TOP_OF_KERNEL_DATA = 0x81D68000
VSTART = 0xFFFFFE0008000000
L3_COVERED_END = VSTART + 0x08000000  # four full 32 MiB L3 twigs = 128 MiB

# ---------------------------------------------------------------------------
# Pre-pmap_startup virtual_space_start budget on exp24 guard branch
# ---------------------------------------------------------------------------
GUARD_FB_FRAME_ROUNDED = 0x9A4000  # round_page(RAPHAEL_EARLY_FB_FRAME_BYTES)
GUARD_FB_BARS = 7                  # 7 use_io_map=1 bars in arm_init
GUARD_FB_MAPS = 8                  # 7 bars + lazy raphael_post_step ps_fb map
VM_PAGE_FREE_TARGET_EARLY = 0      # vm_resident.c:489 initial value
EXTRA_TWIGS_FOR_EARLY_RESERVE = 1  # recommended fix option B

BRINGUP_WINDOWS = (
    ("fb", 0x9C000000, 0x9A3F80),
    ("gcc", 0x00100000, 0x1F0000),
    ("rsc_drv", 0x18220000, 0x10000),
    ("cmd_db", 0x85F20000, 0x20000),
    ("spmi_core", 0x0C440000, 0x1100),
    ("spmi_chnls", 0x0C600000, 0x2000000),
    ("spmi_obsrvr", 0x0E600000, 0x100000),
    ("spmi_cnfg", 0x0C40A000, 0x26000),
    ("ram_guard_wdt", 0x17C10000, 0x1000),
)

# D22AP ADT CPU nodes: cpu0..cpu5 carry *-impl-reg/coresight-reg; cpu6/7 are
# cloned by boot/adt/adtlib.py with those properties dropped. 2 clusters E/P.
CPU_PIO_CPUS_WITH_REGS = 6
CPU_PIO_IMPL_SIZE = 0x10000
CPU_PIO_CORESIGHT_SIZE = 0x40000
CPU_PIO_CLUSTERS = 2
CPU_PIO_ACC_IMPL_SIZE = 0x50000
CPU_PIO_CPM_IMPL_SIZE = 0x10000

GIC_REG_SIZE = 0x8000
TIMER_REG_SIZE = 0x1000

PERCPU_SECTION_ROUNDED = 0x4000
CPU_COUNT = 8
BUCKETS_PER_LOCK = 16
BUCKET_STRUCT_SIZE = 4     # vm_page_bucket_t = uint32 packed pointer
LCK_SPIN_SIZE = 16         # struct hslock(uintptr_t) + unsigned long


def round_page(value: int) -> int:
    if value < 0:
        raise ValueError("negative size")
    return (value + PAGE_SIZE - 1) & ~(PAGE_SIZE - 1)


def next_pow2_ge(value: int) -> int:
    if value <= 1:
        return 1
    return 1 << (value - 1).bit_length()


def mem_segments(mem_size: int = XNU_MEM_SIZE) -> int:
    return (mem_size + 0x0FFFFFFF) >> 28


def l3_declared_span(mem_size: int = XNU_MEM_SIZE, video_bytes: int = 0,
                     extra_twigs: int = 0) -> int:
    if extra_twigs < 0:
        raise ValueError("extra_twigs must not be negative")
    raw = ((2 + mem_segments(mem_size) * 10) << 20)
    raw += round_page(video_bytes)
    raw += extra_twigs * ARM_TT_L2_SIZE
    return (raw + TWO_MIB - 1) & ~(TWO_MIB - 1)


def l3_usable_span(mem_size: int = XNU_MEM_SIZE, video_bytes: int = 0,
                   extra_twigs: int = 0) -> int:
    """Actual L3 coverage: each l3 page covers a full 32 MiB L2 twig."""
    declared = l3_declared_span(mem_size, video_bytes, extra_twigs)
    if declared == 0:
        return 0
    twigs = (declared + ARM_TT_L2_SIZE - 1) // ARM_TT_L2_SIZE
    return twigs * ARM_TT_L2_SIZE


def page_table_subtable_slots(host_page_size: int, leaf_page_size: int) -> tuple[int, int]:
    """Return (subtable slots per host page, extra entries pushed to tt_entry_free)."""
    if leaf_page_size <= 0 or host_page_size < leaf_page_size:
        raise ValueError("invalid page sizes")
    if host_page_size % leaf_page_size != 0:
        raise ValueError("leaf size must divide host page size")
    ratio = host_page_size // leaf_page_size
    return ratio, ratio - 1


def bringup_budget(windows=BRINGUP_WINDOWS) -> int:
    return sum(round_page(size) for _, _phys, size in windows)


def gic_timer_budget() -> int:
    return round_page(GIC_REG_SIZE) + round_page(TIMER_REG_SIZE)


def cpu_pio_budget(cpus_with_regs: int = CPU_PIO_CPUS_WITH_REGS,
                   clusters: int = CPU_PIO_CLUSTERS) -> int:
    per_cpu = round_page(CPU_PIO_IMPL_SIZE) + round_page(CPU_PIO_CORESIGHT_SIZE)
    per_cluster = round_page(CPU_PIO_ACC_IMPL_SIZE) + round_page(CPU_PIO_CPM_IMPL_SIZE)
    return cpus_with_regs * per_cpu + clusters * per_cluster


def bucket_and_lock_steal_bytes(npages: int) -> tuple[int, int, int, int]:
    bucket_count = next_pow2_ge(npages)
    lock_count = (bucket_count + BUCKETS_PER_LOCK - 1) // BUCKETS_PER_LOCK
    return (
        bucket_count,
        lock_count,
        bucket_count * BUCKET_STRUCT_SIZE,
        lock_count * LCK_SPIN_SIZE,
    )


def percpu_steal_bytes(cpu_count: int = CPU_COUNT) -> int:
    if cpu_count <= 0:
        raise ValueError("cpu_count must be positive")
    return PERCPU_SECTION_ROUNDED * (cpu_count - 1)


def guard_ml_io_map_bytes(fb_maps: int = GUARD_FB_MAPS) -> int:
    if fb_maps < 0:
        raise ValueError("fb_maps must not be negative")
    return fb_maps * GUARD_FB_FRAME_ROUNDED


def virtual_space_breakdown(include_guard_bars: bool = True) -> dict[str, int]:
    npages_est = XNU_MEM_SIZE // PAGE_SIZE
    bucket_count, lock_count, buckets_bytes, locks_bytes = bucket_and_lock_steal_bytes(
        npages_est
    )
    parts = {
        "vstart": VSTART,
        "guard_io_map": guard_ml_io_map_bytes() if include_guard_bars else 0,
        "bringup": bringup_budget(),
        "gic_timer": gic_timer_budget(),
        "cpu_pio": cpu_pio_budget(),
        "percpu": percpu_steal_bytes(),
        "vm_page_buckets": buckets_bytes,
        "vm_page_bucket_locks": locks_bytes,
    }
    parts["bucket_count"] = bucket_count
    parts["lock_count"] = lock_count
    parts["pre_startup_total"] = sum(
        value for key, value in parts.items()
        if key not in ("vstart", "bucket_count", "lock_count")
    )
    parts["virtual_space_start"] = VSTART + parts["pre_startup_total"]
    return parts


def first_missing_l3_iteration(include_guard_bars: bool = True,
                               extra_twigs: int = 0,
                               mem_size: int = XNU_MEM_SIZE,
                               video_bytes: int = 0) -> tuple[int, int]:
    """Return (1-based pmap_enter iteration, val8 = iter >> 2) of first miss."""
    if mem_size % PAGE_SIZE:
        raise ValueError("mem_size must be page aligned")
    pre = virtual_space_breakdown(include_guard_bars)["pre_startup_total"]
    vs = VSTART + pre
    cov_end = VSTART + l3_usable_span(mem_size, video_bytes, extra_twigs)
    if vs >= cov_end:
        raise ValueError("virtual_space_start already outside L3 coverage")
    delta = cov_end - vs
    if delta % PAGE_SIZE:
        raise ValueError("coverage boundary not page aligned")
    pages_in_window = delta // PAGE_SIZE
    first = pages_in_window + 1
    return first, (first >> 2) & 0xFF


def vm_pages_steal_pages(npages: int, vm_page_struct_size: int = 48) -> tuple[int, int]:
    if npages <= 0 or vm_page_struct_size <= 0:
        raise ValueError("invalid npages/struct size")
    raw = npages * vm_page_struct_size
    return raw, (raw + PAGE_SIZE - 1) // PAGE_SIZE


# ---------------------------------------------------------------------------
# pmap_pte / pmap_expand models
# ---------------------------------------------------------------------------
L2_EMPTY = "empty"
L2_TABLE = "table"
L2_BLOCK = "block"


def pmap_ttne_model(l2_state: str, target_level: int, mach_assert: bool = False):
    if l2_state not in (L2_EMPTY, L2_TABLE, L2_BLOCK):
        raise ValueError(f"unknown L2 state: {l2_state!r}")
    if target_level not in (2, 3):
        raise ValueError("target_level must be 2 or 3")
    if target_level == 2:
        # pmap_ttne returns the L2 slot pointer without inspecting its type.
        return "l2_slot_ptr"
    if l2_state == L2_TABLE:
        return "l3_slot_ptr"
    if l2_state == L2_BLOCK:
        if mach_assert:
            raise AssertionError("pmap_ttne: Attempt to demote L2 block")
        return None
    return None


def pmap_expand_path(l2_state: str, mach_assert: bool = False) -> str:
    leaf = pmap_ttne_model(l2_state, 3, mach_assert)
    if leaf is None:
        return "pmap_tt_allocate"
    return "already_mapped"


def pmap_is_preemptible_model(preemption_count: int = 0,
                              interrupts_enabled: bool = False,
                              startup_phase: int = 5) -> bool:
    preemption_enabled = (preemption_count == 0) and interrupts_enabled
    return preemption_enabled or (startup_phase < 17)


def vm_page_wait_model(free_count: int, free_target: int, privileged: bool) -> str:
    if free_count < 0 or free_target < 0:
        raise ValueError("negative count")
    if privileged and free_count:
        return "immediate_true_privileged_free"
    if free_count >= free_target:
        return "immediate_true_free_ge_target"
    if privileged:
        return "would_assert_wait_privileged"
    return "would_assert_wait_normal"


def pmap_alloc_route_model(preemptible: bool, free_count: int, free_target: int,
                           privileged: bool = True) -> str:
    if not preemptible:
        return "outer_pmap_tt_allocate_resource_shortage"
    wait = vm_page_wait_model(free_count, free_target, privileged)
    if wait.startswith("immediate_true"):
        return "spin_in_vm_page_grab_vm_page_wait"
    return "would_block_in_vm_page_wait"


# ---------------------------------------------------------------------------
# Repository contract helpers
# ---------------------------------------------------------------------------
def _read_repo_text(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _define_int(rel: str, name: str) -> int:
    text = _read_repo_text(rel)
    match = re.search(rf"^#define\s+{re.escape(name)}\s+(0x[0-9A-Fa-f]+)[uU]?\b",
                      text, re.MULTILINE)
    if not match:
        raise AssertionError(f"missing #define {name} in {rel}")
    return int(match.group(1), 16)


class PageTableGeometryTests(unittest.TestCase):
    def test_raphael_16k_leaf_geometry_constants(self) -> None:
        self.assertEqual(PAGE_SIZE, 0x4000)
        self.assertEqual(LEAF_PAGE_SIZE_16K, 0x4000)
        self.assertEqual(ARM_TT_L2_SIZE, 0x02000000)
        self.assertEqual(ARM_TT_L1_SIZE, 0x1000000000)
        # 16 KiB page holds 2048 8-byte tt_entry_t entries and covers 32 MiB.
        self.assertEqual(PAGE_SIZE // 8, 2048)
        self.assertEqual((PAGE_SIZE // 8) * 0x4000, ARM_TT_L2_SIZE)

    def test_16k_leaf_has_single_entry_and_no_split_entries(self) -> None:
        slots, extras = page_table_subtable_slots(HOST_PAGE_SIZE, LEAF_PAGE_SIZE_16K)
        self.assertEqual((slots, extras), (1, 0))

    def test_16k_host_with_4k_leaf_would_split_into_four_subtables(self) -> None:
        slots, extras = page_table_subtable_slots(HOST_PAGE_SIZE, LEAF_PAGE_SIZE_4K)
        self.assertEqual((slots, extras), (4, 3))
        with self.assertRaises(ValueError):
            page_table_subtable_slots(LEAF_PAGE_SIZE_4K, LEAF_PAGE_SIZE_16K)


class VirtualSpaceGeometryTests(unittest.TestCase):
    def test_l3_declared_and_usable_span(self) -> None:
        # mem_segments=12 -> 122 MiB declared; last L3 table covers full 32 MiB twig -> 128 MiB.
        self.assertEqual(mem_segments(), 12)
        self.assertEqual(l3_declared_span(), 122 * 1024 * 1024)
        self.assertEqual(l3_usable_span(), 128 * 1024 * 1024)
        # Larger physical window bumps segment budget to 132 MiB -> still 5 twigs = 160 MiB.
        self.assertEqual(mem_segments(0xC1000000), 13)
        self.assertEqual(l3_declared_span(0xC1000000), 132 * 1024 * 1024)
        self.assertEqual(l3_usable_span(0xC1000000), 160 * 1024 * 1024)
        # Video bytes participate in the pinned formula.
        self.assertEqual(l3_declared_span(video_bytes=0x9A4000), 132 * 1024 * 1024)

    def test_bringup_budget_matches_window_list(self) -> None:
        self.assertEqual(bringup_budget(), 0x2CF4000)
        self.assertEqual(gic_timer_budget(), 0xC000)
        self.assertEqual(cpu_pio_budget(), 0x2A0000)
        self.assertEqual(percpu_steal_bytes(), 0x1C000)
        bucket_count, lock_count, buckets, locks = bucket_and_lock_steal_bytes(
            XNU_MEM_SIZE // PAGE_SIZE
        )
        self.assertEqual(bucket_count, 262144)
        self.assertEqual(lock_count, 16384)
        self.assertEqual(buckets, 0x100000)
        self.assertEqual(locks, 0x40000)

    def test_budget_breakdown_exact(self) -> None:
        parts = virtual_space_breakdown(include_guard_bars=True)
        self.assertEqual(parts["guard_io_map"], 0x4D20000)
        self.assertEqual(parts["bringup"], 0x2CF4000)
        self.assertEqual(parts["gic_timer"], 0xC000)
        self.assertEqual(parts["cpu_pio"], 0x2A0000)
        self.assertEqual(parts["percpu"] + parts["vm_page_buckets"] +
                         parts["vm_page_bucket_locks"], 0x15C000)
        self.assertEqual(parts["pre_startup_total"], 0x7E1C000)
        self.assertEqual(parts["virtual_space_start"], 0xFFFFFE000FE1C000)

    def test_guard_l5_iteration_and_val8(self) -> None:
        first, val8 = first_missing_l3_iteration(include_guard_bars=True)
        self.assertEqual(first, 122)
        self.assertEqual(val8, 30)
        self.assertEqual(0xFFFFFE000FE1C000 + 121 * PAGE_SIZE,
                         L3_COVERED_END)
        self.assertEqual(guard_ml_io_map_bytes(), GUARD_FB_MAPS * GUARD_FB_FRAME_ROUNDED)
        self.assertIn(first, range(120, 124))

    def test_formal_main_budget_does_not_cross_during_pmap_startup(self) -> None:
        parts = virtual_space_breakdown(include_guard_bars=False)
        self.assertEqual(parts["pre_startup_total"], 0x30FC000)
        self.assertEqual(parts["virtual_space_start"], 0xFFFFFE000B0FC000)
        first, _ = first_missing_l3_iteration(include_guard_bars=False)
        # npages from exp22 val8=23 lies in [188416, 196608); max 576 pages.
        for npages in (188416, 196607):
            _, pages = vm_pages_steal_pages(npages)
            self.assertLessEqual(pages, 576)
            self.assertGreater(first, pages)
        end = parts["virtual_space_start"] + 576 * PAGE_SIZE
        self.assertLess(end, L3_COVERED_END)
        self.assertEqual((L3_COVERED_END - end) // (1024 * 1024), 70)

    def test_extension_twig_fix_covers_guard_steal(self) -> None:
        extra = EXTRA_TWIGS_FOR_EARLY_RESERVE
        self.assertEqual(l3_usable_span(extra_twigs=extra), 160 * 1024 * 1024)
        parts = virtual_space_breakdown(include_guard_bars=True)
        _, max_pages = vm_pages_steal_pages(196607)
        end = parts["virtual_space_start"] + max_pages * PAGE_SIZE
        self.assertLessEqual(end, VSTART + l3_usable_span(extra_twigs=extra))
        first, _ = first_missing_l3_iteration(include_guard_bars=True,
                                              extra_twigs=extra)
        self.assertGreater(first, max_pages + 1)


class PmapPteAndExpandTests(unittest.TestCase):
    def test_pmap_pte_null_for_empty_and_release_block(self) -> None:
        self.assertIsNone(pmap_ttne_model(L2_EMPTY, 3))
        self.assertIsNone(pmap_ttne_model(L2_BLOCK, 3, mach_assert=False))
        with self.assertRaises(AssertionError):
            pmap_ttne_model(L2_BLOCK, 3, mach_assert=True)

    def test_pmap_pte_returns_slot_pointer_for_table_entry(self) -> None:
        # pmap_pte returns the address of the L3 slot, not the PTE value.
        self.assertEqual(pmap_ttne_model(L2_TABLE, 3), "l3_slot_ptr")

    def test_pmap_ttne_target_l2_does_not_inspect_l2_type(self) -> None:
        for state in (L2_EMPTY, L2_TABLE, L2_BLOCK):
            self.assertEqual(pmap_ttne_model(state, 2), "l2_slot_ptr")

    def test_pmap_expand_has_no_block_split_precondition(self) -> None:
        self.assertEqual(pmap_expand_path(L2_EMPTY), "pmap_tt_allocate")
        self.assertEqual(pmap_expand_path(L2_BLOCK, mach_assert=False),
                         "pmap_tt_allocate")
        self.assertEqual(pmap_expand_path(L2_TABLE), "already_mapped")
        with self.assertRaises(AssertionError):
            pmap_expand_path(L2_BLOCK, mach_assert=True)


class PreemptionAndWaitTests(unittest.TestCase):
    def test_preemption_and_startup_phase_truth(self) -> None:
        # startup_phase=STARTUP_SUB_PMAP_STEAL(5) < EARLY_BOOT(17) makes it true
        # even when interrupts are masked (preemption_enabled() itself is false).
        self.assertTrue(pmap_is_preemptible_model(
            preemption_count=0, interrupts_enabled=False, startup_phase=5))
        self.assertFalse(pmap_is_preemptible_model(
            preemption_count=0, interrupts_enabled=False, startup_phase=17))
        self.assertTrue(pmap_is_preemptible_model(
            preemption_count=0, interrupts_enabled=True, startup_phase=17))
        self.assertFalse(pmap_is_preemptible_model(
            preemption_count=1, interrupts_enabled=True, startup_phase=17))

    def test_vm_page_wait_returns_true_at_free_target_zero(self) -> None:
        target = VM_PAGE_FREE_TARGET_EARLY
        self.assertEqual(target, 0)
        result = vm_page_wait_model(free_count=0, free_target=target,
                                    privileged=True)
        self.assertEqual(result, "immediate_true_free_ge_target")

    def test_pmap_pages_alloc_zeroed_spins_in_vm_page_grab(self) -> None:
        preemptible = pmap_is_preemptible_model(
            preemption_count=0, interrupts_enabled=False, startup_phase=5)
        self.assertTrue(preemptible)
        route = pmap_alloc_route_model(
            preemptible=preemptible,
            free_count=0,
            free_target=VM_PAGE_FREE_TARGET_EARLY,
            privileged=True,
        )
        self.assertEqual(route, "spin_in_vm_page_grab_vm_page_wait")
        # The non-preemptible outer-shortage route is NOT the real path here;
        # both spin before code=10 could be posted.
        self.assertEqual(pmap_alloc_route_model(False, 0, 0, True),
                         "outer_pmap_tt_allocate_resource_shortage")

    def test_vm_pages_steal_size_matches_npages_l5_window(self) -> None:
        for npages, expected_pages in ((188416, 552), (196607, 576)):
            raw, pages = vm_pages_steal_pages(npages)
            self.assertEqual(raw, npages * 48)
            self.assertEqual(pages, expected_pages)
        with self.assertRaises(ValueError):
            vm_pages_steal_pages(0)


class RepoContractTests(unittest.TestCase):
    def test_core0001_raphael_macros(self) -> None:
        patch = _read_repo_text(
            "kernel/patches/xnu-11215.81.4/core/"
            "0001-adapt-darwinloader-boot-args-and-call-external-bringup.patch"
        )
        self.assertIn("#define __ARM_16K_PG__                   1", patch)
        self.assertIn("#undef  __ARM64_PMAP_SUBPAGE_L1__", patch)
        self.assertIn("#define NO_MONITOR                       1", patch)
        self.assertIn("pexpert/pexpert/arm64/RAPHAEL.h", patch)
        self.assertIn("#define MAX_CPUS                       8", patch)
        self.assertIn("ARM64_BOARD_CONFIG_RAPHAEL", patch)

    def test_board_toml_memory_and_display_facts(self) -> None:
        toml = _read_repo_text("boards/raphael/board.toml")
        self.assertIn('xnu_owned_size = "0xbe000000"', toml)
        self.assertIn('early_fb_base = "0x9c000000"', toml)
        self.assertIn('early_fb_width = 1080', toml)
        self.assertIn('early_fb_height = 2340', toml)
        self.assertIn('early_fb_stride = 4320', toml)

    def test_bringup_driver_constants_match_model(self) -> None:
        fb = _define_int(
            "drivers/common/early-stage/include/raphael_early_stage_facts.h",
            "RAPHAEL_EARLY_FB_FRAME_BYTES",
        )
        gcc = _define_int(
            "drivers/soc/sm8150/clock-rpmh/include/sm8150_clock_rpmh.h",
            "SM8150_CLOCK_GCC_SIZE",
        )
        rsc = _define_int(
            "drivers/soc/sm8150/clock-rpmh/include/sm8150_clock_rpmh_backend.h",
            "SM8150_RPMH_RSC_DRV_WINDOW_SIZE",
        )
        cmd = _define_int(
            "drivers/soc/sm8150/clock-rpmh/include/sm8150_clock_rpmh.h",
            "SM8150_RPMH_CMD_DB_SIZE",
        )
        spmi_core = _define_int(
            "drivers/soc/sm8150/platform/include/sm8150_platform_backend.h",
            "SM8150_SPMI_ARB_CORE_SIZE",
        )
        spmi_chnls = _define_int(
            "drivers/soc/sm8150/platform/include/sm8150_platform_backend.h",
            "SM8150_SPMI_ARB_CHNLS_SIZE",
        )
        spmi_obsrvr = _define_int(
            "drivers/soc/sm8150/platform/include/sm8150_platform_backend.h",
            "SM8150_SPMI_ARB_OBSRVR_SIZE",
        )
        spmi_cnfg = _define_int(
            "drivers/soc/sm8150/platform/include/sm8150_platform_backend.h",
            "SM8150_SPMI_ARB_CNFG_SIZE",
        )
        wdt = _define_int(
            "drivers/soc/sm8150/platform/include/sm8150_ram_guard.h",
            "SM8150_RAM_GUARD_WDT_WINDOW_SIZE",
        )
        parsed = (
            ("fb", 0, fb), ("gcc", 0, gcc), ("rsc", 0, rsc),
            ("cmd", 0, cmd), ("spmi_core", 0, spmi_core),
            ("spmi_chnls", 0, spmi_chnls), ("spmi_obsrvr", 0, spmi_obsrvr),
            ("spmi_cnfg", 0, spmi_cnfg), ("wdt", 0, wdt),
        )
        self.assertEqual(bringup_budget(parsed), bringup_budget(BRINGUP_WINDOWS))
        glue = _read_repo_text(
            "drivers/board/raphael/bringup/src/raphael_xnu_glue.c"
        )
        self.assertIn("ml_io_map(phys, size)", glue)


class MutationSafetyTests(unittest.TestCase):
    SOURCE = Path(__file__).resolve()

    def _run_mutated(self, old: str, new: str, test_name: str) -> None:
        source = self.SOURCE.read_text(encoding="utf-8")
        self.assertIn(old, source, f"mutation anchor not found: {old!r}")
        mutated = source.replace(old, new, 1)
        self.assertNotEqual(mutated, source)
        with tempfile.TemporaryDirectory(prefix="pre10-mut-") as tmp:
            tmp_path = Path(tmp)
            module_name = f"mutated_pre10_{abs(hash((old, new))) & 0xffffffff:08x}"
            module_path = tmp_path / f"{module_name}.py"
            module_path.write_text(mutated, encoding="utf-8")
            env = os.environ.copy()
            env["PYTHONPATH"] = str(tmp_path) + os.pathsep + env.get("PYTHONPATH", "")
            proc = subprocess.run(
                [sys.executable, "-m", "unittest", f"{module_name}.{test_name}"],
                cwd=tmp,
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            self.assertNotEqual(
                proc.returncode, 0,
                "mutated model unexpectedly passed:\n" + proc.stdout + proc.stderr,
            )

    def test_mutating_guard_fb_map_count_fails_l5_assertions(self) -> None:
        self._run_mutated(
            "GUARD_FB_MAPS = 8                  # 7 bars + lazy raphael_post_step ps_fb map",
            "GUARD_FB_MAPS = 7                  # mutated negative case",
            "VirtualSpaceGeometryTests.test_guard_l5_iteration_and_val8",
        )

    def test_mutating_free_target_fails_wait_assertions(self) -> None:
        self._run_mutated(
            "VM_PAGE_FREE_TARGET_EARLY = 0      # vm_resident.c:489 initial value",
            "VM_PAGE_FREE_TARGET_EARLY = 1      # mutated negative case",
            "PreemptionAndWaitTests.test_vm_page_wait_returns_true_at_free_target_zero",
        )

    def test_mutating_twig_reserve_fails_coverage_assertions(self) -> None:
        self._run_mutated(
            "EXTRA_TWIGS_FOR_EARLY_RESERVE = 1  # recommended fix option B",
            "EXTRA_TWIGS_FOR_EARLY_RESERVE = 0  # mutated negative case",
            "VirtualSpaceGeometryTests.test_extension_twig_fix_covers_guard_steal",
        )


if __name__ == "__main__":
    unittest.main()
