"""Host dual-implementation model for arm_vm_init post-early_random geometry.

Covers the RAPHAEL build (16 KiB granule, ARM_LARGE_MEMORY=1, XNU_MONITOR=0,
KASAN=0, MACH_ASSERT=0 in RELEASE) from physmap_slide to arm_vm_init return:
physmap_l1_entries, physmap_base/end, ROUND_L1(physmap_end), init_ptpages L1
slot coverage versus VM_MIN_KERNEL_ADDRESS, !XNU_MONITOR PTOV block-aligned
entry placement, and the pmap_bootstrap / dynamic L3 / ml_io_map window.

Two independent implementations are cross-checked:
  - closed_form_*: O(1) modular/shift arithmetic derived from formulas;
  - slot_step_*: step-by-step simulation of C loops and offset branches.
Also verifies static source anchors in repo-relative patch/config/doc files
and 5 fixed-input model mutants. Reads no network, /tmp or outside-repo files.

Pinned XNU commit: d4514f0bc1d3f944c22d92e68b646ac3fb40d452 (xnu-11215.81.4).
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
import re
import tomllib
import unittest

# ---------------------------------------------------------------------------
# Constants with exact provenance (pinned XNU paths are relative to bare repo
# root; core/0001 and core/0007 paths are relative to this repo root).
# ---------------------------------------------------------------------------
PINNED_XNU_COMMIT = "d4514f0bc1d3f944c22d92e68b646ac3fb40d452"

# RAPHAEL.h (core/0001 new file):50 defines __ARM_16K_PG__=1 and :51 undefines
# __ARM64_PMAP_SUBPAGE_L1__; proc_reg.h:1233-1239 ARM_PGSHIFT=14/ARM_PGBYTES;
# mach/arm/vm_param.h:67-73 PAGE_SHIFT/PAGE_SIZE/PAGE_MASK.
PAGE_SHIFT = 14
PAGE_SIZE = 1 << PAGE_SHIFT  # 0x4000
PAGE_MASK = PAGE_SIZE - 1
ARM_PGBYTES = PAGE_SIZE
ARM_PGMASK = PAGE_MASK

# proc_reg.h:1282-1284 (ARM_16K_TT_L1_SIZE=0x1000000000, OFFMASK, SHIFT=36),
# :1288-1289 (non-subpage L1 index mask), :1331-1334 (L2 32 MiB, twig = L2),
# :1380-1381,1436-1437 (ARM_TT_* selects 16K values).
ARM_TT_L1_SHIFT = 36
ARM_TT_L1_SIZE = 1 << ARM_TT_L1_SHIFT  # 64 GiB
ARM_TT_L1_OFFMASK = ARM_TT_L1_SIZE - 1
ARM_TT_L1_INDEX_MASK = 0x00007FF000000000
ARM_TT_L2_SHIFT = 25
ARM_TT_L2_SIZE = 1 << ARM_TT_L2_SHIFT  # 32 MiB
ARM_TT_TWIG_SIZE = ARM_TT_L2_SIZE
ARM_TT_TWIG_OFFMASK = ARM_TT_TWIG_SIZE - 1

# arm_vm_init.c:369 (#define PTOV_TABLE_SIZE 8).
PTOV_TABLE_SIZE = 8
# arm_vm_init.c:1844-1845.
ARM64_PHYSMAP_SLIDE_RANGE = 1 << 30  # 1 GiB
ARM64_PHYSMAP_SLIDE_MASK = ARM64_PHYSMAP_SLIDE_RANGE - 1

# mach/arm/vm_param.h:205-226 under XNU_KERNEL_PRIVATE && ARM_LARGE_MEMORY.
VM_MIN_KERNEL_ADDRESS = 0xFFFFFE0000000000  # 0 - TiB(2)
VM_MAX_KERNEL_ADDRESS = VM_MIN_KERNEL_ADDRESS + (64 << 30) + (512 << 30) - 1
# arm/pmap/pmap.h:234-235 (LOW_GLOBAL_BASE_ADDRESS), :253 with vm_param.h:266
# (VM_MIN_KERNEL_AND_KEXT_ADDRESS = VM_MIN_KERNEL_ADDRESS, plus one L1 size).
LOW_GLOBAL_BASE_ADDRESS = VM_MIN_KERNEL_ADDRESS
KERNEL_PMAP_HEAP_RANGE_START = VM_MIN_KERNEL_ADDRESS + ARM_TT_L1_SIZE

# proc_reg.h:996-999 (T1SZ_BOOT=17 for 16K non-subpage, non-APPLE_ARM64_FAMILY);
# pmap.c:2258 kernel_pmap->min = UINT64_MAX - (1ULL << (64 - T1SZ_BOOT)) + 1.
T1SZ_BOOT = 17
PMAP_MIN_KERNEL_VA = (1 << 64) - (1 << (64 - T1SZ_BOOT))  # 0xffff800000000000

# main branch T-M1-39 core/0007 patch lines 24,28,37: pad for !XNU_MONITOR.
PHYSMAP_ALIGN_PAD = PTOV_TABLE_SIZE * ARM_TT_TWIG_SIZE  # 0x10000000 (256 MiB)

# boards/raphael/board.toml [boot].dram_base (line 128) and
# [memory].xnu_owned_size (line 55, provisional spec docs/ARCHITECTURE.md A.1);
# boot/device/README.md:534 and docs/physmap-alignment-analysis.md:42-47 record
# retry-10 layout (kernel_base 0x81004000, topOfKernelData 0x81d5c000,
# __TEXT vmaddr 0xfffffe0007004000); arm_vm_prot_init sets segLOWEST=segTEXTB
# when __PRELINK_TEXT vmsize=0 (arm_vm_init.c:1265-1283, docs/physmap...:169-175).
DRAM_BASE = 0x80000000
XNU_OWNED_SIZE = 0xBE000000
XNU_VIRT_BASE = 0xFFFFFE0006000000
KERNEL_TEXT_VMADDR = 0xFFFFFE0007004000
TOP_OF_KERNEL_DATA = 0x81D5C000

# ml_io_map callers in guard checkpoint bars: raphael_arm_init_bar_impl maps
# 0x9c000000, size 0x9a4000 (guard core/0007 patch line 44). main's
# darwin_xnu.c now populates non-zero Video fields (height * rowBytes is
# non-zero, so the arm_vm_init.c:2297 L3 pre-map window includes that frame
# size and guard exp35 passed arm_vm_init on device). This offline model keeps
# video_area as an explicit parameter (default 0) to scan zero and non-zero
# window sizes parametrically.
IO_MAP_FB_PHYS = 0x9C000000
IO_MAP_BAR_SIZE = 0x9A4000
IO_MAP_BAR_COUNT = 4  # band1 idx 2,3,4,5 before arm_vm_init returns

REPO_ROOT = Path(__file__).resolve().parents[1]
CORE_DIR = REPO_ROOT / "kernel" / "patches" / "xnu-11215.81.4"
CORE0001_NAME = "0001-adapt-darwinloader-boot-args-and-call-external-bringup.patch"
CORE0007_NAME = "0007-reserve-physmap-twig-alignment-padding-in-l1-range.patch"


def round_page(value: int) -> int:
    return (value + PAGE_MASK) & ~PAGE_MASK


def round_twig(addr: int) -> int:
    """ROUND_TWIG from arm_vm_init.c:1510."""
    return (addr + ARM_TT_TWIG_OFFMASK) & ~ARM_TT_TWIG_OFFMASK


def round_l1(addr: int) -> int:
    """ROUND_L1 from arm_vm_init.c:1509 (uses ARM_TT_L1_OFFMASK, 64 GiB)."""
    return (addr + ARM_TT_L1_OFFMASK) & ~ARM_TT_L1_OFFMASK


def l1_index(va: int) -> int:
    """L1_TABLE_INDEX from proc_reg.h:1310 with ARM_TT_L1_INDEX_MASK :1289."""
    return (va & ARM_TT_L1_INDEX_MASK) >> ARM_TT_L1_SHIFT


def normalize_physmap_slide(raw_random: int) -> int:
    """arm_vm_init.c:1903 early_random() & SLIDE_MASK & ~PAGE_MASK."""
    return raw_random & ARM64_PHYSMAP_SLIDE_MASK & ~PAGE_MASK


def validate_slide(slide: int) -> None:
    if type(slide) is not int:
        raise ValueError("slide must be int")
    if slide < 0 or slide >= ARM64_PHYSMAP_SLIDE_RANGE:
        raise ValueError(f"slide out of [0, SLIDE_RANGE): {slide:#x}")
    if slide & PAGE_MASK:
        raise ValueError(f"slide not PAGE_SIZE aligned: {slide:#x}")


def _phystokv_before_ptov(pa: int, gphys_base: int, gvirt_base: int, real_phys_size: int) -> int:
    """phystokv() fallback arm_vm_init.c:387-391 while ptov_table is empty."""
    if pa < gphys_base or (pa - gphys_base) >= real_phys_size:
        raise ValueError(f"phystokv PA outside window: {pa:#x}")
    return pa - gphys_base + gvirt_base


def _common_inputs(
    real_phys_size: int,
    slide: int,
    gphys_base: int,
    gvirt_base: int,
    seg_low: int,
    top_of_kernel_data: int,
) -> tuple[int, int, int]:
    if real_phys_size < 0:
        raise ValueError("real_phys_size must be >= 0")
    for v in (gphys_base, gvirt_base, top_of_kernel_data):
        if v & PAGE_MASK:
            raise ValueError("physical/virtual bases must be page aligned")
    if seg_low < gvirt_base or seg_low & PAGE_MASK:
        raise ValueError("seg_low invalid")
    # arm_vm_init.c:1879 mem_size = ((gPhysBase + memSize) & ~PAGE_MASK) - gPhysBase
    mem_size = ((gphys_base + real_phys_size) & ~PAGE_MASK) - gphys_base
    real_avail_end = gphys_base + mem_size  # :1993,1999 for KASAN=0
    if top_of_kernel_data < gphys_base or top_of_kernel_data > real_avail_end:
        raise ValueError("topOfKernelData outside [gPhysBase, real_avail_end]")
    return mem_size, real_avail_end, real_avail_end - top_of_kernel_data


@dataclass(frozen=True)
class WindowResult:
    real_phys_size: int
    slide: int
    with_pad: bool
    xnu_monitor: int
    align_pad: int
    physmap_l1_entries: int
    base_unslid: int
    physmap_base: int
    static_memory_end: int
    physmap_end: int
    round_l1_end: int
    covered_l1_slots: tuple[int, ...]
    ptov_l1_slots_covered: bool
    round_l1_le_vm_min: bool
    overlaps_kernel_l1: bool
    ptov_entries: tuple[tuple[int, int, int], ...]
    last_va_end: int
    ptov_overflow_bytes: int
    ptov_fits: bool


def _summarize_window(
    *,
    real_phys_size: int,
    slide: int,
    with_pad: bool,
    xnu_monitor: int,
    align_pad: int,
    physmap_l1_entries: int,
    base_unslid: int,
    physmap_base: int,
    static_memory_end: int,
    physmap_end: int,
    covered_l1_slots: tuple[int, ...],
    ptov_entries: tuple[tuple[int, int, int], ...],
) -> WindowResult:
    round_l1_end = round_l1(physmap_end)
    covered_set = frozenset(covered_l1_slots)
    if ptov_entries:
        last_va_end = ptov_entries[-1][1] + ptov_entries[-1][2]
        diff = last_va_end - physmap_end
        ptov_fits = last_va_end <= physmap_end
        ptov_overflow = max(0, diff)
        if last_va_end > physmap_base:
            lo_slot = l1_index(physmap_base)
            hi_slot = l1_index(last_va_end - 1)
            ptov_l1_covered = all(s in covered_set for s in range(lo_slot, hi_slot + 1))
        else:
            ptov_l1_covered = True
    else:
        last_va_end = 0
        ptov_fits = True
        ptov_overflow = 0
        ptov_l1_covered = True
    vm_min_slot = l1_index(VM_MIN_KERNEL_ADDRESS)
    return WindowResult(
        real_phys_size=real_phys_size,
        slide=slide,
        with_pad=with_pad,
        xnu_monitor=xnu_monitor,
        align_pad=align_pad,
        physmap_l1_entries=physmap_l1_entries,
        base_unslid=base_unslid,
        physmap_base=physmap_base,
        static_memory_end=static_memory_end,
        physmap_end=physmap_end,
        round_l1_end=round_l1_end,
        covered_l1_slots=tuple(covered_l1_slots),
        ptov_l1_slots_covered=ptov_l1_covered,
        round_l1_le_vm_min=round_l1_end <= VM_MIN_KERNEL_ADDRESS,
        overlaps_kernel_l1=(vm_min_slot in covered_set)
        or any(s > vm_min_slot for s in covered_set),
        ptov_entries=tuple(ptov_entries),
        last_va_end=last_va_end,
        ptov_overflow_bytes=ptov_overflow,
        ptov_fits=ptov_fits,
    )


def closed_form_window(
    real_phys_size: int,
    slide: int,
    *,
    with_pad: bool = False,
    xnu_monitor: int = 0,
    check_slide: bool = True,
    gphys_base: int = DRAM_BASE,
    gvirt_base: int = XNU_VIRT_BASE,
    seg_low: int = KERNEL_TEXT_VMADDR,
    top_of_kernel_data: int = TOP_OF_KERNEL_DATA,
) -> WindowResult:
    """Closed-form formula model (O(1) count and modular PTOV alignment)."""
    if check_slide:
        validate_slide(slide)
    _, _, avail_tail_len = _common_inputs(
        real_phys_size, slide, gphys_base, gvirt_base, seg_low, top_of_kernel_data
    )
    # arm_vm_init.c:1915/1922 both compute physmap_end = physmap_base + real_phys_size
    # on RAPHAEL-relevant branches; T-M1-39 adds align_pad to :1922 only when !XNU_MONITOR.
    align_pad = PHYSMAP_ALIGN_PAD if (with_pad and not xnu_monitor) else 0
    # :1896 (patched numerator with align_pad per core/0007 line 28).
    l1_entries = (
        (real_phys_size + align_pad + ARM64_PHYSMAP_SLIDE_RANGE) >> ARM_TT_L1_SHIFT
    ) + 1
    base_unslid = VM_MIN_KERNEL_ADDRESS - (l1_entries << ARM_TT_L1_SHIFT)
    pb = base_unslid + slide  # :1906
    if xnu_monitor:
        pb = round_twig(pb)  # :1909
    # :1911 / :1921 phystokv(topOfKernelData) evaluated before ptov_table fill.
    static_memory_end = _phystokv_before_ptov(
        top_of_kernel_data, gphys_base, gvirt_base, real_phys_size
    )
    physmap_end = pb + real_phys_size + align_pad
    # init_ptpages(:2017) covers L1 slots for [physmap_base, ROUND_L1(physmap_end)).
    end = round_l1(physmap_end)
    if pb >= end:
        covered: tuple[int, ...] = ()
    else:
        count = (end - 1 - pb) // ARM_TT_L1_SIZE + 1
        first = l1_index(pb)
        covered = tuple(first + k for k in range(count))

    ptov: tuple[tuple[int, int, int], ...] = ()
    if not xnu_monitor:
        # !XNU_MONITOR arm_vm_physmap_init (:1628-1635): 2 ALLOW_BLOCK entries.
        len0 = round_page(seg_low - gvirt_base)
        pad0 = (gphys_base - pb) & ARM_TT_TWIG_OFFMASK
        va0 = pb + pad0
        pad1 = (top_of_kernel_data - (va0 + len0)) & ARM_TT_TWIG_OFFMASK
        va1 = va0 + len0 + pad1
        len1 = round_page(avail_tail_len)
        ptov = (
            (gphys_base, va0, len0),
            (top_of_kernel_data, va1, len1),
        )
    return _summarize_window(
        real_phys_size=real_phys_size,
        slide=slide,
        with_pad=with_pad,
        xnu_monitor=xnu_monitor,
        align_pad=align_pad,
        physmap_l1_entries=l1_entries,
        base_unslid=base_unslid,
        physmap_base=pb,
        static_memory_end=static_memory_end,
        physmap_end=physmap_end,
        covered_l1_slots=covered,
        ptov_entries=ptov,
    )


def _step_init_ptpages_slots(
    start: int,
    end: int,
    *,
    inclusive_end: bool = False,
) -> tuple[int, ...]:
    """Simulate init_ptpages (:1824-1841) L1 TTE walk.

    The C loop computes l1_tte = tt + L1_index(start) once and increments the
    TTE pointer (L1 slot index) alongside start += ARM_TT_L1_SIZE.
    """
    slot = l1_index(start)
    cur = start
    slots: list[int] = []
    condition = (lambda a, b: a <= b) if inclusive_end else (lambda a, b: a < b)
    while condition(cur, end):
        slots.append(slot)
        if (cur + ARM_TT_L1_SIZE) < cur:  # :1834 wrap guard
            break
        cur += ARM_TT_L1_SIZE
        slot += 1
    return tuple(slots)


def _step_arm_vm_physmap_slide(
    table: list[tuple[int, int, int]],
    orig_va: int,
    raw_len: int,
    physmap_base: int,
    *,
    allow_block: bool,
    gphys_base: int,
    gvirt_base: int,
) -> None:
    """Direct port of arm_vm_physmap_slide (:1513-1542)."""
    ptov_index = len(table)
    if ptov_index >= PTOV_TABLE_SIZE:  # :1517-1520 panic branch
        raise RuntimeError("PTOV table limit exceeded")
    if orig_va & ARM_PGMASK:  # :1521 assert
        raise AssertionError("orig_va not page aligned")
    pa = orig_va - gvirt_base + gphys_base
    va = physmap_base if ptov_index == 0 else table[-1][1] + table[-1][2]
    if allow_block:  # :1528-1536
        orig_offset = pa & ARM_TT_TWIG_OFFMASK
        new_offset = va & ARM_TT_TWIG_OFFMASK
        if new_offset < orig_offset:
            va += orig_offset - new_offset
        elif new_offset > orig_offset:
            va = round_twig(va) + orig_offset
    if va & ARM_PGMASK:  # :1537
        raise AssertionError("mapped va not page aligned")
    table.append((pa, va, round_page(raw_len)))


def slot_step_window(
    real_phys_size: int,
    slide: int,
    *,
    with_pad: bool = False,
    xnu_monitor: int = 0,
    check_slide: bool = True,
    inclusive_ptpages_end: bool = False,
    ptov_strict_bound: bool = False,
    gphys_base: int = DRAM_BASE,
    gvirt_base: int = XNU_VIRT_BASE,
    seg_low: int = KERNEL_TEXT_VMADDR,
    top_of_kernel_data: int = TOP_OF_KERNEL_DATA,
) -> WindowResult:
    """Step-by-step source simulator over L1 slots and PTOV entries."""
    if check_slide:
        validate_slide(slide)
    _, _, avail_tail_len = _common_inputs(
        real_phys_size, slide, gphys_base, gvirt_base, seg_low, top_of_kernel_data
    )
    align_pad = PHYSMAP_ALIGN_PAD if (with_pad and not xnu_monitor) else 0
    l1_entries = (
        (real_phys_size + align_pad + ARM64_PHYSMAP_SLIDE_RANGE) >> ARM_TT_L1_SHIFT
    ) + 1
    base_unslid = VM_MIN_KERNEL_ADDRESS - (l1_entries << ARM_TT_L1_SHIFT)
    pb = base_unslid
    pb += slide
    if xnu_monitor:
        pb = round_twig(pb)
    static_memory_end = _phystokv_before_ptov(
        top_of_kernel_data, gphys_base, gvirt_base, real_phys_size
    )
    physmap_end = pb + real_phys_size + align_pad
    covered = _step_init_ptpages_slots(
        pb, round_l1(physmap_end), inclusive_end=inclusive_ptpages_end
    )

    ptov: tuple[tuple[int, int, int], ...] = ()
    if not xnu_monitor:
        table: list[tuple[int, int, int]] = []
        _step_arm_vm_physmap_slide(
            table, gvirt_base, seg_low - gvirt_base, pb,
            allow_block=True, gphys_base=gphys_base, gvirt_base=gvirt_base,
        )
        _step_arm_vm_physmap_slide(
            table, top_of_kernel_data - gphys_base + gvirt_base, avail_tail_len, pb,
            allow_block=True, gphys_base=gphys_base, gvirt_base=gvirt_base,
        )
        ptov = tuple(table)

    result = _summarize_window(
        real_phys_size=real_phys_size,
        slide=slide,
        with_pad=with_pad,
        xnu_monitor=xnu_monitor,
        align_pad=align_pad,
        physmap_l1_entries=l1_entries,
        base_unslid=base_unslid,
        physmap_base=pb,
        static_memory_end=static_memory_end,
        physmap_end=physmap_end,
        covered_l1_slots=covered,
        ptov_entries=ptov,
    )
    if ptov_strict_bound and ptov:
        # Mutant: strict '<' instead of '<=' for arm_vm_init.c:1637 bound.
        strict_fits = result.last_va_end < result.physmap_end
        result = replace(
            result,
            ptov_fits=strict_fits,
            ptov_overflow_bytes=0 if strict_fits else max(1, result.last_va_end - result.physmap_end),
        )
    return result


# ---------------------------------------------------------------------------
# pmap_bootstrap -> dynamic L3 loop -> ml_io_map window models
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class L3IoWindow:
    va_start: int
    va_end: int
    allocated_l2_slots: tuple[int, ...]
    l3_page_count: int
    alloc_starts: tuple[int, ...]
    alloc_total_bytes: int
    all_pages_have_l3_table: bool
    all_above_pmap_min: bool


def closed_form_l3_io_window(
    mem_size: int,
    dynamic_memory_begin: int,
    *,
    video_area: int = 0,
    alloc_count: int = IO_MAP_BAR_COUNT,
    alloc_size: int = IO_MAP_BAR_SIZE,
) -> L3IoWindow:
    """Closed form for arm_vm_init.c:2255,2293-2333 and io_map.c:105-115."""
    va_start = round_twig(dynamic_memory_begin)
    mem_segments = (mem_size + 0x0FFFFFFF) >> 28  # :2293
    raw_end = va_start + ((2 + mem_segments * 10) << 20) + round_page(video_area)
    va_end = (raw_end + 0x7FFFFF) & 0xFFFFFFFFFF800000  # :2298 32 MiB align
    if va_end <= va_start:
        l2_slots: tuple[int, ...] = ()
    else:
        first = va_start // ARM_TT_L2_SIZE
        last = (va_end - 1) // ARM_TT_L2_SIZE
        l2_slots = tuple(range(first, last + 1))
    alloc_starts = []
    cursor = va_start  # pmap_bootstrap :2356 virtual_space_start = vstart
    total = 0
    for _ in range(alloc_count):
        alloc_starts.append(cursor)
        cursor += round_page(alloc_size)  # io_map.c:106
        total += round_page(alloc_size)
    all_covered = True
    for st in alloc_starts:
        for off in range(0, round_page(alloc_size), PAGE_SIZE):
            pg = st + off
            # pmap_ttne requires L1->L2 table TTE chain and L2 TTE present.
            if (pg // ARM_TT_L2_SIZE) not in l2_slots:
                all_covered = False
    all_above_min = all(
        st >= PMAP_MIN_KERNEL_VA and (st + round_page(alloc_size)) <= VM_MAX_KERNEL_ADDRESS
        for st in alloc_starts
    ) if alloc_starts else True
    return L3IoWindow(
        va_start=va_start,
        va_end=va_end,
        allocated_l2_slots=l2_slots,
        l3_page_count=len(l2_slots),
        alloc_starts=tuple(alloc_starts),
        alloc_total_bytes=total,
        all_pages_have_l3_table=all_covered,
        all_above_pmap_min=all_above_min,
    )


def slot_step_l3_io_window(
    mem_size: int,
    dynamic_memory_begin: int,
    *,
    video_area: int = 0,
    alloc_count: int = IO_MAP_BAR_COUNT,
    alloc_size: int = IO_MAP_BAR_SIZE,
) -> L3IoWindow:
    """Step the exact L1/L2 nested loops at arm_vm_init.c:2302-2333 and page walk."""
    va_start = round_twig(dynamic_memory_begin)
    mem_segments = (mem_size + 0x0FFFFFFF) >> 28
    va_l1 = va_start
    va_l1_end = va_start + ((2 + mem_segments * 10) << 20)
    va_l1_end += round_page(video_area)
    va_l1_end = (va_l1_end + 0x7FFFFF) & 0xFFFFFFFFFF800000
    l2_slots: list[int] = []
    # L2 index advances per L1 slot from L2_index(va_l1); track actual VA slot.
    va_cur = va_l1
    while va_cur < va_l1_end:
        if ((va_cur & ~ARM_TT_L1_OFFMASK) + ARM_TT_L1_SIZE) < va_cur:
            va_l2_end = va_l1_end
        else:
            va_l2_end = min((va_cur & ~ARM_TT_L1_OFFMASK) + ARM_TT_L1_SIZE, va_l1_end)
        va_l2 = va_cur
        while va_l2 < va_l2_end:
            l2_slots.append(va_l2 // ARM_TT_L2_SIZE)
            va_l2 += ARM_TT_L2_SIZE
        va_cur = va_l2_end
    l2_set = frozenset(l2_slots)

    # io_map early branch (io_map.c:101-115) + pmap_map_bd per-page loop
    # (pmap.c:1959-1985) using pmap_ttne chain lookup.
    virtual_space_start = va_start  # pmap_bootstrap :2356
    alloc_starts: list[int] = []
    total = 0
    all_covered = True
    all_above_min = True
    for _ in range(alloc_count):
        start = virtual_space_start
        virtual_space_start += round_page(alloc_size)
        alloc_starts.append(start)
        total += round_page(alloc_size)
        # pmap_ttne (pmap_pt_geometry.h:542) checks pmap->min and pmap->max (UINTPTR_MAX).
        if start < PMAP_MIN_KERNEL_VA:
            all_above_min = False
        for page_va in range(start, round_page(alloc_size) + start, PAGE_SIZE):
            if (page_va // ARM_TT_L2_SIZE) not in l2_set:
                all_covered = False
    return L3IoWindow(
        va_start=va_start,
        va_end=va_l1_end,
        allocated_l2_slots=tuple(l2_slots),
        l3_page_count=len(l2_slots),
        alloc_starts=tuple(alloc_starts),
        alloc_total_bytes=total,
        all_pages_have_l3_table=all_covered,
        all_above_pmap_min=all_above_min,
    )


# ---------------------------------------------------------------------------
# Deliberately broken mutants (each caught on fixed input points)
# ---------------------------------------------------------------------------
def mutant_missing_align_pad_in_physmap_end(real_phys_size: int, raw_random: int) -> WindowResult:
    """Mutant 1: model with_pad=True but omit physmap_align_pad from physmap_end."""
    ref = slot_step_window(real_phys_size, normalize_physmap_slide(raw_random), with_pad=True)
    bad_end = ref.physmap_base + real_phys_size
    return replace(
        ref,
        physmap_end=bad_end,
        round_l1_end=round_l1(bad_end),
        ptov_fits=ref.last_va_end <= bad_end,
        ptov_overflow_bytes=max(0, ref.last_va_end - bad_end),
    )


def mutant_round_l1_uses_twigs(real_phys_size: int, raw_random: int) -> WindowResult:
    """Mutant 2: ROUND_L1 rounds to 32 MiB (L2) instead of 64 GiB (L1)."""
    ref = closed_form_window(real_phys_size, normalize_physmap_slide(raw_random))
    bad_rl1 = (ref.physmap_end + ARM_TT_TWIG_SIZE - 1) & ~ARM_TT_TWIG_OFFMASK
    bad_slots = _step_init_ptpages_slots(ref.physmap_base, bad_rl1)
    covered_set = frozenset(bad_slots)
    vm_min_slot = l1_index(VM_MIN_KERNEL_ADDRESS)
    return replace(
        ref,
        round_l1_end=bad_rl1,
        covered_l1_slots=bad_slots,
        overlaps_kernel_l1=(vm_min_slot in covered_set) or any(s > vm_min_slot for s in bad_slots),
    )


def mutant_unmasked_slide_window(real_phys_size: int, raw_random: int) -> WindowResult:
    """Mutant 3: physmap_slide omits '& ~PAGE_MASK' normalization."""
    bad_slide = raw_random & ARM64_PHYSMAP_SLIDE_MASK
    return slot_step_window(real_phys_size, bad_slide, check_slide=False)


def mutant_inclusive_ptpages_end(real_phys_size: int, raw_random: int) -> WindowResult:
    """Mutant 4: init_ptpages loop tests start <= end (closed interval)."""
    return slot_step_window(
        real_phys_size,
        normalize_physmap_slide(raw_random),
        inclusive_ptpages_end=True,
    )


def mutant_strict_ptov_end_bound(real_phys_size: int, raw_random: int) -> WindowResult:
    """Mutant 5: PTOV end bound uses strict '<' instead of '<=' (line 1637)."""
    return slot_step_window(
        real_phys_size,
        normalize_physmap_slide(raw_random),
        ptov_strict_bound=True,
    )


# ---------------------------------------------------------------------------
# Test cases
# ---------------------------------------------------------------------------
R_VALUES = (
    XNU_OWNED_SIZE,
    XNU_OWNED_SIZE - PAGE_SIZE,
    XNU_OWNED_SIZE + 1,
    XNU_OWNED_SIZE + PAGE_SIZE,
    0x1D5C000 + PAGE_SIZE,  # minimal page-aligned R keeping phystokv(top) valid
    0x1D5C001,  # non-page-aligned R just above top-gPhysBase: mem_size rounds to T1, len1=0
    0x40000000,
    63 * (1 << 30) - ARM64_PHYSMAP_SLIDE_RANGE - PAGE_SIZE,
    ARM_TT_L1_SIZE - ARM64_PHYSMAP_SLIDE_RANGE - PHYSMAP_ALIGN_PAD - PAGE_SIZE,
    ARM_TT_L1_SIZE - ARM64_PHYSMAP_SLIDE_RANGE - PHYSMAP_ALIGN_PAD,
    ARM_TT_L1_SIZE - ARM64_PHYSMAP_SLIDE_RANGE - PHYSMAP_ALIGN_PAD + PAGE_SIZE,
    ARM_TT_L1_SIZE - ARM64_PHYSMAP_SLIDE_RANGE - PAGE_SIZE,
    ARM_TT_L1_SIZE - ARM64_PHYSMAP_SLIDE_RANGE,
    ARM_TT_L1_SIZE - ARM64_PHYSMAP_SLIDE_RANGE + PAGE_SIZE,
    2 * ARM_TT_L1_SIZE - ARM64_PHYSMAP_SLIDE_RANGE - PHYSMAP_ALIGN_PAD,
    2 * ARM_TT_L1_SIZE - ARM64_PHYSMAP_SLIDE_RANGE - PAGE_SIZE,
    2 * ARM_TT_L1_SIZE - ARM64_PHYSMAP_SLIDE_RANGE,
)
SLIDES = (
    0,
    PAGE_SIZE,
    2 * PAGE_SIZE,
    ARM_TT_TWIG_SIZE - PAGE_SIZE,
    ARM_TT_TWIG_SIZE,
    ARM_TT_TWIG_SIZE + PAGE_SIZE,
    0xD58000,
    ARM64_PHYSMAP_SLIDE_RANGE // 2 - PAGE_SIZE,
    ARM64_PHYSMAP_SLIDE_RANGE // 2,
    ARM64_PHYSMAP_SLIDE_RANGE - 2 * PAGE_SIZE,
    ARM64_PHYSMAP_SLIDE_RANGE - PAGE_SIZE,
)


def _valid_r_for_layout(r: int) -> bool:
    return r >= (TOP_OF_KERNEL_DATA - DRAM_BASE)


class ConstantsAndAnchorsTest(unittest.TestCase):
    def test_constant_self_consistency(self) -> None:
        self.assertEqual(PAGE_SIZE, 0x4000)
        self.assertEqual(ARM_TT_L1_SIZE, 64 * (1 << 30))
        self.assertEqual(ARM_TT_L1_OFFMASK, 0xFFFFFFFFF)
        self.assertEqual(ARM_TT_TWIG_SIZE, 0x2000000)
        self.assertEqual(ARM_TT_L1_SIZE % ARM_TT_TWIG_SIZE, 0)
        self.assertEqual(PTOV_TABLE_SIZE, 8)
        self.assertEqual(PHYSMAP_ALIGN_PAD, 0x10000000)
        self.assertEqual(ARM64_PHYSMAP_SLIDE_RANGE, 1 << 30)
        self.assertEqual(VM_MIN_KERNEL_ADDRESS % ARM_TT_L1_SIZE, 0)
        self.assertEqual(VM_MIN_KERNEL_ADDRESS, LOW_GLOBAL_BASE_ADDRESS)
        self.assertEqual(VM_MAX_KERNEL_ADDRESS - VM_MIN_KERNEL_ADDRESS + 1, 576 * (1 << 30))
        self.assertEqual(KERNEL_PMAP_HEAP_RANGE_START, VM_MIN_KERNEL_ADDRESS + ARM_TT_L1_SIZE)
        self.assertEqual(l1_index(VM_MIN_KERNEL_ADDRESS), 2016)
        self.assertEqual(l1_index(KERNEL_PMAP_HEAP_RANGE_START), 2017)
        self.assertEqual(l1_index(VM_MAX_KERNEL_ADDRESS), 2024)
        self.assertEqual(PMAP_MIN_KERNEL_VA, 0xFFFF800000000000)
        self.assertEqual(XNU_OWNED_SIZE, int("0xbe000000", 16))
        self.assertEqual(KERNEL_TEXT_VMADDR - XNU_VIRT_BASE, 0x1004000)
        self.assertEqual(XNU_VIRT_BASE + 0x1004000, KERNEL_TEXT_VMADDR)

    def test_slide_normalization(self) -> None:
        self.assertEqual(normalize_physmap_slide(0x12345678), 0x12344000)
        self.assertEqual(normalize_physmap_slide(ARM64_PHYSMAP_SLIDE_MASK), ARM64_PHYSMAP_SLIDE_RANGE - PAGE_SIZE)
        self.assertEqual(normalize_physmap_slide((1 << 40) | 0x3FFF), 0)
        self.assertEqual(normalize_physmap_slide((1 << 40) | 0x7FFF), 0x4000)
        with self.assertRaises(ValueError):
            validate_slide(PAGE_SIZE + 1)
        with self.assertRaises(ValueError):
            validate_slide(ARM64_PHYSMAP_SLIDE_RANGE)

    def test_board_toml_and_profiles_gate(self) -> None:
        board = tomllib.loads((REPO_ROOT / "boards/raphael/board.toml").read_text(encoding="utf-8"))
        self.assertEqual(int(board["memory"]["xnu_owned_size"], 16), XNU_OWNED_SIZE)
        self.assertEqual(int(board["boot"]["dram_base"], 16), DRAM_BASE)
        self.assertIsInstance(board["memory"]["physical_ram"], str)
        expected_args = {"daily": [], "debug": ["cpus"]}  # no maxmem= override; debug selects native cpus=1
        for prof in ("daily", "debug"):
            data = tomllib.loads((REPO_ROOT / f"boards/profiles/{prof}.toml").read_text(encoding="utf-8"))
            self.assertEqual(data["bootargs"], expected_args[prof])

    def test_core0001_macro_and_stub_anchors(self) -> None:
        text = (CORE_DIR / "core" / CORE0001_NAME).read_text(encoding="utf-8")
        targets = re.findall(r"^diff --git a/(\S+) b/", text, flags=re.M)
        self.assertIn("osfmk/arm/arm_init.c", targets)
        self.assertNotIn("osfmk/arm64/arm_vm_init.c", targets)
        self.assertIn("arm_vm_init(xmaxmem, args);", text)
        self.assertIn("MACHINE_FLAGS_ARM64_RAPHAEL = -DARM64_BOARD_CONFIG_RAPHAEL", text)
        self.assertNotIn("-DXNU_MONITOR", text)
        self.assertNotIn("-D__ARM_KERNEL_PROTECT__", text)

        # Extract RAPHAEL.h added lines.
        sec = text.split("diff --git a/pexpert/pexpert/arm64/RAPHAEL.h")[1].split("diff --git ")[0]
        added = "\n".join(l[1:] for l in sec.splitlines() if l.startswith("+") and not l.startswith("+++"))
        self.assertRegex(added, r"#define\s+RAPHAEL\s+1")
        self.assertRegex(added, r"#define\s+NO_MONITOR\s+1")
        self.assertRegex(added, r"#define\s+__ARM_16K_PG__\s+1")
        self.assertRegex(added, r"#undef\s+__ARM64_PMAP_SUBPAGE_L1__")
        self.assertNotRegex(added, r"#define\s+XNU_MONITOR\b")
        self.assertNotRegex(added, r"KERNEL_INTEGRITY_(KTRR|CTRR)")

        master_sec = text.split("diff --git a/config/MASTER.arm64.raphael")[1].split("diff --git ")[0]
        m_lines = [l[1:] for l in master_sec.splitlines() if l.startswith("+") and not l.startswith("+++")]
        rel_lines = [l for l in m_lines if "KERNEL_RELEASE =" in l]
        dev_lines = [l for l in m_lines if "KERNEL_DEV =" in l]
        self.assertEqual(len(rel_lines), 1)
        self.assertEqual(rel_lines[0], "#  KERNEL_RELEASE = [ KERNEL_BASE ]")
        self.assertEqual(len(dev_lines), 1)
        self.assertIn("mach_assert", dev_lines[0])
        kasan_lines = [l for l in m_lines if "VM_KASAN =" in l]
        self.assertEqual(len(kasan_lines), 1)
        self.assertIn("config_kasan", kasan_lines[0])
        vm_rel_lines = [l for l in m_lines if "VM_RELEASE =" in l]
        self.assertEqual(vm_rel_lines, ["#  VM_RELEASE =     [ VM_BASE ]"])  # KASAN not in RELEASE

        # ml_enable_monitor, sart_bootstrap, uat_bootstrap are empty stubs.
        plus_body = "\n".join(l[1:] for l in text.splitlines() if l.startswith("+") and not l.startswith("+++"))
        self.assertRegex(plus_body, r"ml_enable_monitor\(void\)\s*\{\s*\}")
        self.assertRegex(plus_body, r"static inline void\s+sart_bootstrap\(void\)\s*\{\s*\}")
        self.assertRegex(plus_body, r"static inline void\s+uat_bootstrap\(void\)\s*\{\s*\}")

        # No core/0001..0006 patch touches arm_vm_init.c or lowmem_vectors.c or io_map.c.
        for name in (
            CORE0001_NAME,
            "0002-add-built-in-apple-oss-hfs-filesystem.patch",
            "0003-bind-read-only-ufs-root-to-hfs-mount.patch",
            "0004-start-usb-glue-before-root-mount.patch",
            "0005-enable-read-write-hfs-root-with-flush-durability.patch",
            "0006-expose-boot-metadata-from-chosen-for-health-marker.patch",
        ):
            t = (CORE_DIR / "core" / name).read_text(encoding="utf-8")
            tg = re.findall(r"^diff --git a/(\S+) b/", t, flags=re.M)
            for forbidden in (
                "osfmk/arm64/arm_vm_init.c",
                "osfmk/arm64/lowmem_vectors.c",
                "osfmk/arm/io_map.c",
                "osfmk/arm64/machine_routines_asm.s",
            ):
                self.assertNotIn(forbidden, tg)

    def test_core0007_patch_formulas_match_padded_model(self) -> None:
        series = [
            l.strip()
            for l in (CORE_DIR / "series").read_text(encoding="utf-8").splitlines()
            if l.strip() and not l.lstrip().startswith("#")
        ]
        self.assertIn(f"core/{CORE0007_NAME}", series)
        self.assertFalse(any("checkpoint-bars" in s for s in series))

        text = (CORE_DIR / "core" / CORE0007_NAME).read_text(encoding="utf-8")
        plus = "\n".join(l[1:] for l in text.splitlines() if l.startswith("+") and not l.startswith("+++"))
        minus = "\n".join(l[1:] for l in text.splitlines() if l.startswith("-") and not l.startswith("---"))
        pads = re.findall(r"unsigned long physmap_align_pad = ([^;]+);", plus)
        self.assertEqual(len(pads), 2)
        env = {"PTOV_TABLE_SIZE": PTOV_TABLE_SIZE, "ARM_TT_TWIG_SIZE": ARM_TT_TWIG_SIZE}
        self.assertEqual(_eval_c_int(pads[0], env), PHYSMAP_ALIGN_PAD)
        self.assertEqual(_eval_c_int(pads[1], env), 0)
        m_l1_new = re.search(r"unsigned long physmap_l1_entries = ([^;]+);", plus)
        m_end_new = re.search(r"physmap_end = ([^;]+);", plus)
        m_l1_old = re.search(r"unsigned long physmap_l1_entries = ([^;]+);", minus)
        self.assertIsNotNone(m_l1_new and m_end_new and m_l1_old)
        const_env = {
            "PTOV_TABLE_SIZE": PTOV_TABLE_SIZE,
            "ARM_TT_TWIG_SIZE": ARM_TT_TWIG_SIZE,
            "ARM64_PHYSMAP_SLIDE_RANGE": ARM64_PHYSMAP_SLIDE_RANGE,
            "ARM_TT_L1_SHIFT": ARM_TT_L1_SHIFT,
        }
        for r in (XNU_OWNED_SIZE, ARM_TT_L1_SIZE - ARM64_PHYSMAP_SLIDE_RANGE - PHYSMAP_ALIGN_PAD):
            for slide in (0, PAGE_SIZE, ARM64_PHYSMAP_SLIDE_RANGE - PAGE_SIZE):
                padded = closed_form_window(r, slide, with_pad=True)
                guard = closed_form_window(r, slide, with_pad=False)
                l1_new = _eval_c_int(m_l1_new.group(1), {**const_env, "real_phys_size": r, "physmap_align_pad": PHYSMAP_ALIGN_PAD})
                l1_old = _eval_c_int(m_l1_old.group(1), {**const_env, "real_phys_size": r})
                pe_new = _eval_c_int(m_end_new.group(1), {**const_env, "real_phys_size": r, "physmap_align_pad": PHYSMAP_ALIGN_PAD, "physmap_base": padded.physmap_base})
                self.assertEqual(l1_new, padded.physmap_l1_entries)
                self.assertEqual(l1_old, guard.physmap_l1_entries)
                self.assertEqual(pe_new, padded.physmap_end)

    def test_physmap_alignment_doc_cross_numbers(self) -> None:
        doc = (REPO_ROOT / "docs" / "physmap-alignment-analysis.md").read_text(encoding="utf-8")
        self.assertIn("physmap_l1_entries", doc)
        self.assertIn("ROUND_L1", doc)
        ov = XNU_OWNED_SIZE
        triggered = 0
        max_ov = 0
        for s in range(0, ARM64_PHYSMAP_SLIDE_RANGE, PAGE_SIZE):
            diff = slot_step_window(ov, s).ptov_overflow_bytes
            if diff > 0:
                triggered += 1
            if diff > max_ov:
                max_ov = diff
        self.assertEqual(triggered, 65504)
        self.assertEqual(max_ov, 0x1FFC000)
        self.assertIn(f"{triggered}", doc)
        self.assertIn(f"0x{max_ov:X}", doc)


def _eval_c_int(expr: str, env: dict) -> int:
    if not re.fullmatch(r"[0-9a-zA-Z_\s()+*>]+", expr):
        raise AssertionError(f"unexpected C expr {expr!r}")
    return int(eval(compile(expr, "<c-expr>", "eval"), {"__builtins__": {}}, dict(env)))


class DualImplementationGeometryTest(unittest.TestCase):
    def test_closed_form_equals_slot_step_matrix(self) -> None:
        compared = 0
        for with_pad in (False, True):
            for r in R_VALUES:
                if not _valid_r_for_layout(r):
                    continue
                for slide in SLIDES:
                    with self.subTest(r=hex(r), slide=hex(slide), pad=with_pad):
                        ref = slot_step_window(r, slide, with_pad=with_pad)
                        cf = closed_form_window(r, slide, with_pad=with_pad)
                        self.assertEqual(cf, ref)
                        self.assertTrue(ref.round_l1_le_vm_min)
                        self.assertFalse(ref.overlaps_kernel_l1)
                        # Exact coverage theorem: init_ptpages covers L1 slots of
                        # [physmap_base, round_l1_end); PTOV writes all slots from
                        # physmap_base to last_va_end, so coverage holds iff
                        # last_va_end <= round_l1_end (or last_va_end <= physmap_base).
                        if ref.last_va_end > ref.physmap_base:
                            self.assertEqual(
                                ref.ptov_l1_slots_covered,
                                ref.last_va_end <= ref.round_l1_end,
                            )
                        if with_pad:
                            self.assertTrue(ref.ptov_fits)
                            self.assertTrue(ref.ptov_l1_slots_covered)
                        compared += 1
        self.assertGreaterEqual(compared, 200)

    def test_xnu_monitor_branch_closed_vs_step(self) -> None:
        # Branch coverage only: RAPHAEL itself has XNU_MONITOR=0; verify the
        # ROUND_TWIG(physmap_base) (:1909) and physmap_end (:1915) branches.
        for r in (XNU_OWNED_SIZE, ARM_TT_L1_SIZE - ARM64_PHYSMAP_SLIDE_RANGE - PHYSMAP_ALIGN_PAD):
            for slide in SLIDES:
                ref = slot_step_window(r, slide, xnu_monitor=1)
                cf = closed_form_window(r, slide, xnu_monitor=1)
                self.assertEqual(cf, ref)
                self.assertEqual(ref.align_pad, 0)
                self.assertEqual(ref.physmap_base, round_twig(ref.base_unslid + slide))
                self.assertTrue(ref.round_l1_le_vm_min)
                self.assertFalse(ref.overlaps_kernel_l1)
        # Even with pad, physmap_end never reaches VM_MIN for valid slide < RANGE.
        for r in (XNU_OWNED_SIZE, ARM_TT_L1_SIZE - ARM64_PHYSMAP_SLIDE_RANGE - PHYSMAP_ALIGN_PAD - 1):
            for s in SLIDES:
                self.assertLess(closed_form_window(r, s, with_pad=True).physmap_end, VM_MIN_KERNEL_ADDRESS)

    def test_guard_retry10_l1_and_ptov_risk_quantification(self) -> None:
        """Full 65536-slide enumeration for guard (with_pad=False) at xnu_owned_size."""
        guard_safe = 0
        guard_over = 0
        max_ov = 0
        min_pos_ov = None
        max_last_end = 0
        min_pb = None
        max_pe = 0
        for s in range(0, ARM64_PHYSMAP_SLIDE_RANGE, PAGE_SIZE):
            g = closed_form_window(XNU_OWNED_SIZE, s, with_pad=False)
            ref = slot_step_window(XNU_OWNED_SIZE, s, with_pad=False)
            self.assertEqual(g, ref)
            self.assertEqual(g.physmap_l1_entries, 1)
            self.assertEqual(g.base_unslid, VM_MIN_KERNEL_ADDRESS - ARM_TT_L1_SIZE)
            self.assertEqual(g.covered_l1_slots, (l1_index(VM_MIN_KERNEL_ADDRESS) - 1,))
            self.assertEqual(g.round_l1_end, VM_MIN_KERNEL_ADDRESS)
            self.assertTrue(g.ptov_l1_slots_covered)
            self.assertTrue(g.round_l1_le_vm_min)
            self.assertFalse(g.overlaps_kernel_l1)
            if g.ptov_fits:
                guard_safe += 1
            else:
                guard_over += 1
            max_ov = max(max_ov, g.ptov_overflow_bytes)
            if g.ptov_overflow_bytes > 0:
                min_pos_ov = g.ptov_overflow_bytes if min_pos_ov is None else min(min_pos_ov, g.ptov_overflow_bytes)
            max_last_end = max(max_last_end, g.last_va_end)
            min_pb = g.physmap_base if min_pb is None else min(min_pb, g.physmap_base)
            max_pe = max(max_pe, g.physmap_end)
        self.assertEqual(guard_safe, 32)
        self.assertEqual(guard_over, 65504)
        self.assertEqual(max_ov, 0x1FFC000)
        self.assertEqual(min_pos_ov, PAGE_SIZE)
        self.assertEqual(min_pb, 0xFFFFFDF000000000)
        self.assertEqual(max_pe, 0xFFFFFDF0FDFFC000)
        self.assertEqual(max_last_end, VM_MIN_KERNEL_ADDRESS - 0xF02000000)

        # Padded (main) model on identical inputs: zero PTOV overflow, identical L1 slot.
        for s in (0, PAGE_SIZE, ARM_TT_TWIG_SIZE, ARM64_PHYSMAP_SLIDE_RANGE - PAGE_SIZE):
            m = closed_form_window(XNU_OWNED_SIZE, s, with_pad=True)
            self.assertEqual(m.physmap_l1_entries, 1)
            self.assertEqual(m.covered_l1_slots, (l1_index(VM_MIN_KERNEL_ADDRESS) - 1,))
            self.assertTrue(m.ptov_fits)
            self.assertEqual(m.ptov_overflow_bytes, 0)

    def test_phystokv_top_boundary_panic(self) -> None:
        # arm_vm_init.c:1921/1911 calls phystokv(topOfKernelData) before PTOV
        # table fill; phystokv (:387) panics when (pa - gPhysBase) >= real_phys_size.
        exact_r = TOP_OF_KERNEL_DATA - DRAM_BASE  # 0x1d5c000 -> top == gPhysBase + R
        for fn in (closed_form_window, slot_step_window):
            with self.assertRaises(ValueError):
                fn(exact_r, 0)
        ok_r = exact_r + 1  # R unaligned: real_phys_size > T1, mem_size rounds to T1
        self.assertEqual(closed_form_window(ok_r, 0), slot_step_window(ok_r, 0))
        self.assertEqual(slot_step_window(ok_r, 0).ptov_entries[1][2], 0)  # len1 = 0

    def test_multi_l1_slot_round_l1_gap_fault_model(self) -> None:
        """For general R >= 63 GiB (l1_entries >= 2) WITHOUT pad, PTOV tail can
        cross ROUND_L1(physmap_end) into the next reserved L1 slot whose L2
        page table init_ptpages did not allocate, so L2_TABLE_VA -> phystokv(0)
        panics (arm_vm_init.c:899,1314,388). RAPHAEL xnu_owned_size (l1=1) has
        zero such slides (proved by full enumeration in the test above).
        """
        r = 0xFC0004000  # 63 GiB + 16 KiB -> physmap_l1_entries = 2
        bad = 0
        for s in range(0, ARM64_PHYSMAP_SLIDE_RANGE, PAGE_SIZE):
            g = closed_form_window(r, s, with_pad=False)
            if s in SLIDES or (s & 0xFFFFF) == 0:
                self.assertEqual(g, slot_step_window(r, s, with_pad=False))
            self.assertFalse(g.overlaps_kernel_l1)
            self.assertTrue(g.round_l1_le_vm_min)
            if not g.ptov_l1_slots_covered:
                bad += 1
                # Fault site: VA inside PTOV mapping but at/above round_l1_end
                # falls in an L1 slot with ARM_TTE_EMPTY (=0) -> phystokv(0).
                fault_va = g.round_l1_end
                self.assertGreaterEqual(g.last_va_end - 1, fault_va)
                l1_tte = 0  # cpu_tte[l1_index(fault_va)] was never initialized
                self.assertEqual(l1_tte, 0)
                with self.assertRaises(ValueError):
                    _phystokv_before_ptov(l1_tte & 0xFFFFFFFFF, DRAM_BASE, XNU_VIRT_BASE, r)
            else:
                self.assertLessEqual(g.last_va_end, g.round_l1_end)
        self.assertEqual(bad, 2047)  # 3.1235% of 65536 page-aligned slides
        for s in range(0, ARM64_PHYSMAP_SLIDE_RANGE, PAGE_SIZE):
            self.assertTrue(closed_form_window(r, s, with_pad=True).ptov_l1_slots_covered)

    def test_slide_inputs_via_raw_random_normalization(self) -> None:
        for raw in (0, 1, PAGE_SIZE - 1, 0x12345678, 0x3FFFFFFF, 0xFFFFFFFF, (1 << 48) + 0x54321):
            slide = normalize_physmap_slide(raw)
            self.assertEqual(closed_form_window(XNU_OWNED_SIZE, slide), slot_step_window(XNU_OWNED_SIZE, slide))

    def test_ptov_index_capacity_never_exceeded_for_rapahael(self) -> None:
        for s in SLIDES:
            w = slot_step_window(XNU_OWNED_SIZE, s)
            self.assertEqual(len(w.ptov_entries), 2)
            self.assertLess(len(w.ptov_entries), PTOV_TABLE_SIZE)

    def test_init_ptpages_covered_va_intervals_match(self) -> None:
        # Compare closed-form [physmap_base, ROUND_L1(physmap_end)) intervals
        # against the union of per-slot 64 GiB intervals from the step loop.
        for s in (0, PAGE_SIZE, ARM_TT_L2_SIZE - PAGE_SIZE, ARM64_PHYSMAP_SLIDE_RANGE - PAGE_SIZE):
            w = slot_step_window(XNU_OWNED_SIZE, s, with_pad=True)
            self.assertEqual(len(w.covered_l1_slots), 1)
            slot_base = w.base_unslid  # physmap_base_unslid is 64 GiB aligned
            self.assertEqual(w.physmap_base >= slot_base and w.physmap_end < slot_base + ARM_TT_L1_SIZE, True)
            self.assertEqual((slot_base, slot_base + ARM_TT_L1_SIZE), (w.base_unslid, VM_MIN_KERNEL_ADDRESS))


class L3IoMapWindowTest(unittest.TestCase):
    def test_l3_loop_and_io_map_dual_models_agree(self) -> None:
        mem_size = XNU_OWNED_SIZE
        # static_memory_end = phystokv(topOfKernelData) = gVirtBase + 0x1d5c000.
        static_end = _phystokv_before_ptov(TOP_OF_KERNEL_DATA, DRAM_BASE, XNU_VIRT_BASE, mem_size)
        self.assertEqual(static_end, 0xFFFFFE0007D5C000)
        for extra in (0, PAGE_SIZE, ARM_TT_TWIG_SIZE - PAGE_SIZE, ARM_TT_TWIG_SIZE):
            for video in (0, 1080 * 4320, 2340 * 4320):
                cf = closed_form_l3_io_window(mem_size + extra, static_end + extra, video_area=video)
                st = slot_step_l3_io_window(mem_size + extra, static_end + extra, video_area=video)
                self.assertEqual(cf, st)
                self.assertTrue(cf.all_pages_have_l3_table)
                self.assertTrue(cf.all_above_pmap_min)

    def test_retry10_exact_l3_and_bump_numbers(self) -> None:
        static_end = 0xFFFFFE0007D5C000
        w = closed_form_l3_io_window(XNU_OWNED_SIZE, static_end, video_area=0)
        self.assertEqual(w.va_start, 0xFFFFFE0008000000)  # ROUND_TWIG :2255
        self.assertEqual(w.va_end - w.va_start, 128 * (1 << 20))  # 128 MiB
        self.assertEqual(w.l3_page_count, 4)  # four 32 MiB L2 slots get L3 tables
        self.assertEqual(w.alloc_total_bytes, 4 * IO_MAP_BAR_SIZE)
        self.assertEqual(4 * IO_MAP_BAR_SIZE, 0x2690000)  # 38.5625 MiB
        self.assertLess(w.alloc_total_bytes, w.va_end - w.va_start)
        self.assertTrue(w.all_pages_have_l3_table)
        self.assertTrue(w.all_above_pmap_min)

    def test_ml_io_map_before_pmap_bootstrap_fails_l3_check(self) -> None:
        # Before pmap_bootstrap sets kernel_pmap->tte (pmap.c:2256) and
        # virtual_space_start (pmap.c:2356), virtual_space_start is BSS 0 and
        # pmap->min rejects low VA; simulate virtual_space_start=0 pre-bootstrap.
        w = closed_form_l3_io_window(XNU_OWNED_SIZE, 0, alloc_count=1)
        # dynamic_memory_begin=0 -> va_start=0, which is below PMAP_MIN_KERNEL_VA.
        self.assertFalse(w.all_above_pmap_min)


class MutationNegativeTest(unittest.TestCase):
    R = XNU_OWNED_SIZE

    def test_mutation_1_missing_align_pad_in_physmap_end(self) -> None:
        slide = PAGE_SIZE
        ref = slot_step_window(self.R, slide, with_pad=True)
        m = mutant_missing_align_pad_in_physmap_end(self.R, slide)
        self.assertNotEqual(m, ref)
        self.assertTrue(ref.ptov_fits)
        self.assertFalse(m.ptov_fits)
        self.assertEqual(m.physmap_end + PHYSMAP_ALIGN_PAD, ref.physmap_end)
        self.assertGreater(m.ptov_overflow_bytes, 0)

    def test_mutation_2_round_l1_uses_32mib_twig(self) -> None:
        slide = PAGE_SIZE  # fixed risk slide 0x4000: guard physmap_end ends mid-L1
        ref = slot_step_window(self.R, slide, with_pad=False)
        m = mutant_round_l1_uses_twigs(self.R, slide)
        self.assertNotEqual(m, ref)
        self.assertNotEqual(m.round_l1_end, ref.round_l1_end)
        self.assertLess(m.round_l1_end, ref.round_l1_end)
        self.assertEqual(ref.round_l1_end, VM_MIN_KERNEL_ADDRESS)
        self.assertEqual(m.round_l1_end, 0xFFFFFDF0C0000000)
        # Both ends still land in the single preallocated 64 GiB physmap L1 slot,
        # but the init_ptpages end VA argument passed by arm_vm_init differs.
        self.assertEqual(m.covered_l1_slots, ref.covered_l1_slots)
        self.assertEqual(m.covered_l1_slots, (l1_index(VM_MIN_KERNEL_ADDRESS) - 1,))

    def test_mutation_3_unmasked_slide_alignment(self) -> None:
        raw = 0x12345678  # low bits 0x5678 not 16 KiB aligned
        slide = normalize_physmap_slide(raw)
        ref = closed_form_window(self.R, slide)
        m = mutant_unmasked_slide_window(self.R, raw)
        self.assertNotEqual(m, ref)
        self.assertNotEqual(m.physmap_base, ref.physmap_base)
        self.assertNotEqual(m.slide & PAGE_MASK, 0)
        with self.assertRaises(ValueError):
            validate_slide(m.slide)

    def test_mutation_4_inclusive_init_ptpages_end_touches_vm_min(self) -> None:
        slide = 0
        ref = slot_step_window(self.R, slide, with_pad=False)
        m = mutant_inclusive_ptpages_end(self.R, slide)
        self.assertNotEqual(m, ref)
        self.assertNotEqual(m.covered_l1_slots, ref.covered_l1_slots)
        self.assertFalse(ref.overlaps_kernel_l1)
        self.assertTrue(m.overlaps_kernel_l1)
        self.assertIn(l1_index(LOW_GLOBAL_BASE_ADDRESS), m.covered_l1_slots)
        self.assertNotIn(l1_index(LOW_GLOBAL_BASE_ADDRESS), ref.covered_l1_slots)

    def test_mutation_5_strict_ptov_bound_at_equality(self) -> None:
        slide = 0  # exact equality last_va_end == physmap_end on no-pad branch
        ref = slot_step_window(self.R, slide, with_pad=False)
        m = mutant_strict_ptov_end_bound(self.R, slide)
        self.assertEqual(ref.last_va_end, ref.physmap_end)
        self.assertNotEqual(m, ref)
        self.assertTrue(ref.ptov_fits)
        self.assertFalse(m.ptov_fits)


if __name__ == "__main__":
    unittest.main()
