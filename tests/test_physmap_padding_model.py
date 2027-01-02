"""Host proof/falsification model for PRE-MORTEM B1 physmap alignment padding
(T-M1-PRE-02).

The model reproduces the pinned XNU arm64 physmap setup used by the RAPHAEL
configuration (16 KiB pages, ARM_LARGE_MEMORY=1, XNU_MONITOR=0):

  - osfmk/arm64/arm_vm_init.c:1844-1845 ARM64_PHYSMAP_SLIDE_RANGE/MASK
  - osfmk/arm64/arm_vm_init.c:1863-1927 physmap_l1_entries, physmap_base/end
  - osfmk/arm64/arm_vm_init.c:1513-1542 arm_vm_physmap_slide (twig alignment)
  - osfmk/arm64/arm_vm_init.c:1621-1644 !XNU_MONITOR arm_vm_physmap_init
    (the assert at line 1637 compares the last PTOV entry end with physmap_end)

Two independent implementations are checked against each other:
  - closed_form_physmap_layout(): O(1) modular/offset arithmetic derived from
    the source formulas;
  - reference_physmap_layout(): step-by-step source control-flow simulation
    (physmap_l1_entries shift, slide normalization, the two
    arm_vm_physmap_slide calls, offset branches and ROUND_TWIG).
The test suite also fixes concrete numerical counterexamples, the exact
parameter-domain criterion for all-slide safety, and four deliberately broken
model mutants that the assertions must catch.

No XNU source, bare git cache, private input or device is read by this file.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import unittest

# ---------------------------------------------------------------------------
# Pinned constants (source: xnu commit d4514f0bc1d3f944c22d92e68b646ac3fb40d452)
# ---------------------------------------------------------------------------
PINNED_XNU_COMMIT = "d4514f0bc1d3f944c22d92e68b646ac3fb40d452"

# pexpert/pexpert/arm64/RAPHAEL.h:50 defines __ARM_16K_PG__=1 (added by
# kernel/patches/xnu-11215.81.4/core/0001-...patch); proc_reg.h:1233-1234
# selects ARM_PGSHIFT=14; vm_param.h:67-73 defines PAGE_SIZE/PAGE_MASK.
PAGE_SHIFT = 14
PAGE_SIZE = 1 << PAGE_SHIFT
PAGE_MASK = PAGE_SIZE - 1
ARM_PGBYTES = PAGE_SIZE
ARM_PGMASK = PAGE_MASK
assert ARM_PGBYTES == 0x4000 and ARM_PGMASK == 0x3FFF

# osfmk/arm64/proc_reg.h:1282-1284,1332-1334,1378-1381,1436-1437 (16K L1/L2).
ARM_TT_L1_SHIFT = 36
ARM_TT_L1_SIZE = 1 << ARM_TT_L1_SHIFT  # 0x1000000000 = 64 GiB per L1 entry
ARM_TT_L1_OFFMASK = ARM_TT_L1_SIZE - 1
ARM_TT_TWIG_SIZE = 0x02000000  # ARM_TT_L2_SIZE = 32 MiB
ARM_TT_TWIG_OFFMASK = ARM_TT_TWIG_SIZE - 1
ARM_TT_TWIG_SHIFT = 25
assert ARM_TT_L1_OFFMASK == 0xFFFFFFFFF
assert ARM_TT_TWIG_OFFMASK == 0x1FFFFFF
assert ARM_TT_L1_SIZE % ARM_TT_TWIG_SIZE == 0

# osfmk/arm64/arm_vm_init.c:369 PTOV_TABLE_SIZE.
PTOV_TABLE_SIZE = 8

# osfmk/arm64/arm_vm_init.c:1844-1845.
ARM64_PHYSMAP_SLIDE_RANGE = 1 << 30  # 1 GiB
ARM64_PHYSMAP_SLIDE_MASK = ARM64_PHYSMAP_SLIDE_RANGE - 1

# osfmk/mach/arm/vm_param.h:206,223 under XNU_KERNEL_PRIVATE &&
# ARM_LARGE_MEMORY: VM_MIN_KERNEL_ADDRESS = 0 - TiB(2).
VM_MIN_KERNEL_ADDRESS = 0xFFFFFE0000000000

# Configuration for the RAPHAEL kernel build:
# - ARM_LARGE_MEMORY=1: makedefs/MakeInc.def:349,353-358,361-363 selects
#   -DARM_LARGE_MEMORY=1 when PLATFORM=MacOSX (pinned build.sh uses
#   SDKROOT=macosx; MakeInc.cmd:120,146-150 resolves PLATFORM=MacOSX).
# - XNU_MONITOR: undefined by pexpert/pexpert/arm64/RAPHAEL.h:45-57 and by
#   the RAPHAEL block in board_config.h:240-257; only T6000/T6020/T8101/
#   T8103/T8112/T8122:T8130/T6030/T6031 define it (board_config.h:40-227).
#   #if XNU_MONITOR therefore evaluates to 0.
# - KASAN=0: config/MASTER.arm64.raphael has no config_kasan/KASAN config.
ARM_LARGE_MEMORY = 1
XNU_MONITOR = 0
CONFIG_KASAN = 0
assert (ARM_LARGE_MEMORY, XNU_MONITOR, CONFIG_KASAN) == (1, 0, 0)

# RAPHAEL retry-10 boot geometry (board.toml [boot]/[memory]; retry-10 layout
# evidence: kernel_base 0x81004000, xnu_virt_base 0xfffffe0006000000,
# xnu_top_of_kernel_data 0x81d5c000, kernel __TEXT vmaddr
# 0xfffffe0007004000; __PRELINK_TEXT is zero-vmsize metadata so
# segLOWEST = segTEXTB, arm_vm_init.c:2029-2030,1267-1283).
RAPHAEL_PHYS_BASE = 0x80000000
RAPHAEL_VIRT_BASE = 0xFFFFFE0006000000
RAPHAEL_KERNEL_BASE = 0x81004000
RAPHAEL_SEG_LOWEST = 0xFFFFFE0007004000
RAPHAEL_TOP_OF_KERNEL_DATA = 0x81D5C000
# boards/raphael/board.toml:55 [memory].xnu_owned_size (provisional baseline
# from docs/ARCHITECTURE.md A.1; real bootloader memSize to be measured).
RAPHAEL_XNU_OWNED_SIZE = 0xBE000000


def round_page(value: int) -> int:
    """XNU round_page() for non-negative byte counts."""
    return (value + PAGE_MASK) & ~PAGE_MASK


def round_twig(addr: int) -> int:
    """ROUND_TWIG() from arm_vm_init.c:1510."""
    return (addr + ARM_TT_TWIG_OFFMASK) & ~ARM_TT_TWIG_OFFMASK


def normalize_physmap_slide(raw_random: int) -> int:
    """arm_vm_init.c:1903 physmap_slide = early_random() & MASK & ~PAGE_MASK."""
    return raw_random & ARM64_PHYSMAP_SLIDE_MASK & ~PAGE_MASK


def validate_slide(slide: int) -> None:
    if type(slide) is not int:
        raise ValueError("slide must be an int")
    if slide < 0 or slide >= ARM64_PHYSMAP_SLIDE_RANGE:
        raise ValueError(f"slide out of range: {slide:#x}")
    if slide & PAGE_MASK:
        raise ValueError(f"slide is not page aligned: {slide:#x}")


@dataclass(frozen=True)
class PtovEntry:
    pa: int
    va: int
    len: int


@dataclass(frozen=True)
class PhysmapLayout:
    real_phys_size: int
    mem_size: int
    real_avail_end: int
    slide: int
    physmap_l1_entries: int
    physmap_base_unslid: int
    physmap_base: int
    physmap_end: int
    entries: tuple[PtovEntry, ...]
    last_va_end: int
    end_minus_physmap_end: int
    assert_condition_holds: bool
    assert_triggered: bool
    overflow_bytes: int
    margin_bytes: int


def _assemble_layout(
    *,
    real_phys_size: int,
    mem_size: int,
    real_avail_end: int,
    slide: int,
    physmap_l1_entries: int,
    physmap_base_unslid: int,
    physmap_base: int,
    physmap_end: int,
    entries: tuple[PtovEntry, ...],
) -> PhysmapLayout:
    last_end = entries[-1].va + entries[-1].len
    diff = last_end - physmap_end
    return PhysmapLayout(
        real_phys_size=real_phys_size,
        mem_size=mem_size,
        real_avail_end=real_avail_end,
        slide=slide,
        physmap_l1_entries=physmap_l1_entries,
        physmap_base_unslid=physmap_base_unslid,
        physmap_base=physmap_base,
        physmap_end=physmap_end,
        entries=entries,
        last_va_end=last_end,
        end_minus_physmap_end=diff,
        assert_condition_holds=last_end <= physmap_end,
        assert_triggered=last_end > physmap_end,
        overflow_bytes=max(0, diff),
        margin_bytes=max(0, -diff),
    )


def _window_values(
    real_phys_size: int,
    gphys_base: int,
    gvirt_base: int,
    seg_low: int,
    top_of_kernel_data: int,
) -> tuple[int, int]:
    if real_phys_size < 0:
        raise ValueError("real_phys_size must be >= 0")
    for name, value in (
        ("gphys_base", gphys_base),
        ("gvirt_base", gvirt_base),
        ("top_of_kernel_data", top_of_kernel_data),
    ):
        if value & PAGE_MASK:
            raise ValueError(f"{name} must be page aligned")
    if seg_low < gvirt_base:
        raise ValueError("seg_low must be >= gvirt_base")
    mem_size = ((gphys_base + real_phys_size) & ~PAGE_MASK) - gphys_base
    real_avail_end = gphys_base + mem_size
    if top_of_kernel_data < gphys_base or top_of_kernel_data > real_avail_end:
        raise ValueError(
            "top_of_kernel_data outside [gphys_base, real_avail_end]"
        )
    return mem_size, real_avail_end


def _simulate_ptov_entries(
    *,
    physmap_base: int,
    gphys_base: int,
    gvirt_base: int,
    seg_low: int,
    top_of_kernel_data: int,
    real_avail_end: int,
    use_twig_alignment: bool = True,
) -> tuple[PtovEntry, ...]:
    """Direct source-flow loop for the two !XNU_MONITOR arm_vm_physmap_slide
    calls at arm_vm_init.c:1628-1635."""
    segments = (
        (gvirt_base, seg_low - gvirt_base),
        (top_of_kernel_data - gphys_base + gvirt_base,
         real_avail_end - top_of_kernel_data),
    )
    table: list[PtovEntry] = []
    for index, (orig_va, raw_len) in enumerate(segments):
        if raw_len < 0:
            raise ValueError("negative arm_vm_physmap_slide length")
        if orig_va & ARM_PGMASK:
            raise AssertionError("orig_va is not page aligned (source assert)")
        pa = orig_va - gvirt_base + gphys_base
        if index == 0:
            va = physmap_base
        else:
            va = table[-1].va + table[-1].len
        if use_twig_alignment:
            orig_offset = pa & ARM_TT_TWIG_OFFMASK
            new_offset = va & ARM_TT_TWIG_OFFMASK
            if new_offset < orig_offset:
                va += orig_offset - new_offset
            elif new_offset > orig_offset:
                va = round_twig(va) + orig_offset
        if va & ARM_PGMASK:
            raise AssertionError("temp PTOV va is not page aligned (source assert)")
        length = round_page(raw_len)
        table.append(PtovEntry(pa=pa, va=va, len=length))
    return tuple(table)


def _walk_layout_with_l1(
    *,
    real_phys_size: int,
    slide: int,
    mem_size: int,
    real_avail_end: int,
    physmap_l1_entries: int,
    gphys_base: int,
    gvirt_base: int,
    seg_low: int,
    top_of_kernel_data: int,
    use_twig_alignment: bool = True,
) -> PhysmapLayout:
    physmap_base_unslid = VM_MIN_KERNEL_ADDRESS - (
        physmap_l1_entries << ARM_TT_L1_SHIFT
    )
    physmap_base = physmap_base_unslid + slide
    physmap_end = physmap_base + real_phys_size
    entries = _simulate_ptov_entries(
        physmap_base=physmap_base,
        gphys_base=gphys_base,
        gvirt_base=gvirt_base,
        seg_low=seg_low,
        top_of_kernel_data=top_of_kernel_data,
        real_avail_end=real_avail_end,
        use_twig_alignment=use_twig_alignment,
    )
    return _assemble_layout(
        real_phys_size=real_phys_size,
        mem_size=mem_size,
        real_avail_end=real_avail_end,
        slide=slide,
        physmap_l1_entries=physmap_l1_entries,
        physmap_base_unslid=physmap_base_unslid,
        physmap_base=physmap_base,
        physmap_end=physmap_end,
        entries=entries,
    )


def reference_physmap_layout(
    real_phys_size: int,
    raw_random: int,
    *,
    gphys_base: int = RAPHAEL_PHYS_BASE,
    gvirt_base: int = RAPHAEL_VIRT_BASE,
    seg_low: int = RAPHAEL_SEG_LOWEST,
    top_of_kernel_data: int = RAPHAEL_TOP_OF_KERNEL_DATA,
) -> PhysmapLayout:
    """Reference implementation mirroring the pinned C control flow."""
    slide = normalize_physmap_slide(raw_random)
    validate_slide(slide)
    mem_size, real_avail_end = _window_values(
        real_phys_size, gphys_base, gvirt_base, seg_low, top_of_kernel_data
    )
    if not ARM_LARGE_MEMORY:
        raise NotImplementedError("model covers RAPHAEL ARM_LARGE_MEMORY=1")
    if XNU_MONITOR:
        raise NotImplementedError("model covers RAPHAEL XNU_MONITOR=0")
    physmap_l1_entries = (
        (real_phys_size + ARM64_PHYSMAP_SLIDE_RANGE) >> ARM_TT_L1_SHIFT
    ) + 1
    return _walk_layout_with_l1(
        real_phys_size=real_phys_size,
        slide=slide,
        mem_size=mem_size,
        real_avail_end=real_avail_end,
        physmap_l1_entries=physmap_l1_entries,
        gphys_base=gphys_base,
        gvirt_base=gvirt_base,
        seg_low=seg_low,
        top_of_kernel_data=top_of_kernel_data,
    )


def _closed_form_layout_core(
    real_phys_size: int,
    slide: int,
    *,
    gphys_base: int,
    gvirt_base: int,
    seg_low: int,
    top_of_kernel_data: int,
    check_slide: bool,
) -> PhysmapLayout:
    if check_slide:
        validate_slide(slide)
    mem_size, real_avail_end = _window_values(
        real_phys_size, gphys_base, gvirt_base, seg_low, top_of_kernel_data
    )
    l1_entries = (
        (real_phys_size + ARM64_PHYSMAP_SLIDE_RANGE) >> ARM_TT_L1_SHIFT
    ) + 1
    base_unslid = VM_MIN_KERNEL_ADDRESS - (l1_entries << ARM_TT_L1_SHIFT)
    base = base_unslid + slide
    end = base + real_phys_size

    len0 = round_page(seg_low - gvirt_base)
    # First arm_vm_physmap_slide (orig pa = gphys_base, va seed = base).
    pad0 = (gphys_base - base) & ARM_TT_TWIG_OFFMASK
    va0 = base + pad0
    # Second call (orig pa = top_of_kernel_data, va seed = va0 + len0).
    pad1 = (top_of_kernel_data - (va0 + len0)) & ARM_TT_TWIG_OFFMASK
    va1 = va0 + len0 + pad1
    len1 = round_page(real_avail_end - top_of_kernel_data)
    entries = (
        PtovEntry(pa=gphys_base, va=va0, len=len0),
        PtovEntry(pa=top_of_kernel_data, va=va1, len=len1),
    )
    return _assemble_layout(
        real_phys_size=real_phys_size,
        mem_size=mem_size,
        real_avail_end=real_avail_end,
        slide=slide,
        physmap_l1_entries=l1_entries,
        physmap_base_unslid=base_unslid,
        physmap_base=base,
        physmap_end=end,
        entries=entries,
    )


def closed_form_physmap_layout(
    real_phys_size: int,
    slide: int,
    *,
    gphys_base: int = RAPHAEL_PHYS_BASE,
    gvirt_base: int = RAPHAEL_VIRT_BASE,
    seg_low: int = RAPHAEL_SEG_LOWEST,
    top_of_kernel_data: int = RAPHAEL_TOP_OF_KERNEL_DATA,
) -> PhysmapLayout:
    """Closed-form model: pad0=(gphys_base-base) mod T, pad1=(top-va0_end) mod T."""
    return _closed_form_layout_core(
        real_phys_size,
        slide,
        gphys_base=gphys_base,
        gvirt_base=gvirt_base,
        seg_low=seg_low,
        top_of_kernel_data=top_of_kernel_data,
        check_slide=True,
    )


def geometry_gap(
    *,
    gphys_base: int = RAPHAEL_PHYS_BASE,
    gvirt_base: int = RAPHAEL_VIRT_BASE,
    seg_low: int = RAPHAEL_SEG_LOWEST,
    top_of_kernel_data: int = RAPHAEL_TOP_OF_KERNEL_DATA,
) -> int:
    """G = (topOfKernelData - gPhysBase) - round_page(segLOWEST - gVirtBase)."""
    len0 = round_page(seg_low - gvirt_base)
    return (top_of_kernel_data - gphys_base) - len0


def all_slides_safe_boundary(
    *,
    gphys_base: int = RAPHAEL_PHYS_BASE,
    gvirt_base: int = RAPHAEL_VIRT_BASE,
    seg_low: int = RAPHAEL_SEG_LOWEST,
    top_of_kernel_data: int = RAPHAEL_TOP_OF_KERNEL_DATA,
) -> bool:
    """Precondition: RAPHAEL aligned geometry and gPhysBase twig aligned.

    For this configuration overflow = pad0 - (G // T) * T - r with
    pad0 in {0, PAGE_SIZE, ..., T - PAGE_SIZE}, so every page-aligned slide
    satisfies last_end <= physmap_end if and only if G >= ARM_TT_TWIG_SIZE.
    """
    return geometry_gap(
        gphys_base=gphys_base,
        gvirt_base=gvirt_base,
        seg_low=seg_low,
        top_of_kernel_data=top_of_kernel_data,
    ) >= ARM_TT_TWIG_SIZE


def overflow_domain_formula(
    real_phys_size: int,
    raw_random: int,
    *,
    gphys_base: int = RAPHAEL_PHYS_BASE,
    gvirt_base: int = RAPHAEL_VIRT_BASE,
    seg_low: int = RAPHAEL_SEG_LOWEST,
    top_of_kernel_data: int = RAPHAEL_TOP_OF_KERNEL_DATA,
) -> int:
    """Closed-form end_minus_physmap_end for aligned page-aligned boot bases."""
    slide = normalize_physmap_slide(raw_random)
    validate_slide(slide)
    mem_size = ((gphys_base + real_phys_size) & ~PAGE_MASK) - gphys_base
    r = real_phys_size - mem_size
    gap = geometry_gap(
        gphys_base=gphys_base,
        gvirt_base=gvirt_base,
        seg_low=seg_low,
        top_of_kernel_data=top_of_kernel_data,
    )
    # physmap_base_unslid is a multiple of TWIG_SIZE because both
    # VM_MIN_KERNEL_ADDRESS and ARM_TT_L1_SIZE are, so pad0 only depends on
    # (gphys_base - slide) mod TWIG_SIZE.
    pad0 = (gphys_base - slide) & ARM_TT_TWIG_OFFMASK
    return pad0 - (gap // ARM_TT_TWIG_SIZE) * ARM_TT_TWIG_SIZE - r


# ---------------------------------------------------------------------------
# Deliberately mutated models: each must be detected by the tests below.
# ---------------------------------------------------------------------------
def mutant_extra_physmap_padding_layout(
    real_phys_size: int,
    raw_random: int,
    **kwargs: int,
) -> PhysmapLayout:
    """Mutation (a): add PTOV_TABLE_SIZE * ARM_TT_TWIG_SIZE to physmap_end in
    the ARM_LARGE_MEMORY && !XNU_MONITOR branch (legacy !ARM_LARGE_MEMORY
    formula applied to the wrong branch)."""
    reference = reference_physmap_layout(real_phys_size, raw_random, **kwargs)
    padded_end = reference.physmap_end + PTOV_TABLE_SIZE * ARM_TT_TWIG_SIZE
    return replace(
        reference,
        physmap_end=padded_end,
        end_minus_physmap_end=reference.last_va_end - padded_end,
        assert_condition_holds=reference.last_va_end <= padded_end,
        assert_triggered=reference.last_va_end > padded_end,
        overflow_bytes=max(0, reference.last_va_end - padded_end),
        margin_bytes=max(0, padded_end - reference.last_va_end),
    )


def mutant_missing_l1_plus_one_layout(
    real_phys_size: int,
    raw_random: int,
    *,
    gphys_base: int = RAPHAEL_PHYS_BASE,
    gvirt_base: int = RAPHAEL_VIRT_BASE,
    seg_low: int = RAPHAEL_SEG_LOWEST,
    top_of_kernel_data: int = RAPHAEL_TOP_OF_KERNEL_DATA,
) -> PhysmapLayout:
    """Mutation (b): drop the '+ 1' L1 entry in physmap_l1_entries."""
    slide = normalize_physmap_slide(raw_random)
    validate_slide(slide)
    mem_size, real_avail_end = _window_values(
        real_phys_size, gphys_base, gvirt_base, seg_low, top_of_kernel_data
    )
    bad_l1 = (real_phys_size + ARM64_PHYSMAP_SLIDE_RANGE) >> ARM_TT_L1_SHIFT
    return _walk_layout_with_l1(
        real_phys_size=real_phys_size,
        slide=slide,
        mem_size=mem_size,
        real_avail_end=real_avail_end,
        physmap_l1_entries=bad_l1,
        gphys_base=gphys_base,
        gvirt_base=gvirt_base,
        seg_low=seg_low,
        top_of_kernel_data=top_of_kernel_data,
    )


def mutant_unaligned_slide_layout(
    real_phys_size: int,
    raw_random: int,
    *,
    gphys_base: int = RAPHAEL_PHYS_BASE,
    gvirt_base: int = RAPHAEL_VIRT_BASE,
    seg_low: int = RAPHAEL_SEG_LOWEST,
    top_of_kernel_data: int = RAPHAEL_TOP_OF_KERNEL_DATA,
) -> PhysmapLayout:
    """Mutation (c): omit '& ~PAGE_MASK' when normalizing physmap_slide."""
    bad_slide = raw_random & ARM64_PHYSMAP_SLIDE_MASK
    return _closed_form_layout_core(
        real_phys_size,
        bad_slide,
        gphys_base=gphys_base,
        gvirt_base=gvirt_base,
        seg_low=seg_low,
        top_of_kernel_data=top_of_kernel_data,
        check_slide=False,
    )


def mutant_no_twig_alignment_layout(
    real_phys_size: int,
    raw_random: int,
    *,
    gphys_base: int = RAPHAEL_PHYS_BASE,
    gvirt_base: int = RAPHAEL_VIRT_BASE,
    seg_low: int = RAPHAEL_SEG_LOWEST,
    top_of_kernel_data: int = RAPHAEL_TOP_OF_KERNEL_DATA,
) -> PhysmapLayout:
    """Mutation (d): skip the block/twig alignment branch in
    arm_vm_physmap_slide (lines 1528-1536)."""
    slide = normalize_physmap_slide(raw_random)
    validate_slide(slide)
    mem_size, real_avail_end = _window_values(
        real_phys_size, gphys_base, gvirt_base, seg_low, top_of_kernel_data
    )
    l1_entries = (
        (real_phys_size + ARM64_PHYSMAP_SLIDE_RANGE) >> ARM_TT_L1_SHIFT
    ) + 1
    return _walk_layout_with_l1(
        real_phys_size=real_phys_size,
        slide=slide,
        mem_size=mem_size,
        real_avail_end=real_avail_end,
        physmap_l1_entries=l1_entries,
        gphys_base=gphys_base,
        gvirt_base=gvirt_base,
        seg_low=seg_low,
        top_of_kernel_data=top_of_kernel_data,
        use_twig_alignment=False,
    )


# ---------------------------------------------------------------------------
# Test inputs
# ---------------------------------------------------------------------------
GIB = 1 << 30
R_BOUNDARIES = (
    0,
    1,
    PAGE_SIZE - 1,
    PAGE_SIZE,
    PAGE_SIZE + 1,
    2 * PAGE_SIZE,
    ARM_TT_TWIG_SIZE - PAGE_SIZE,
    ARM_TT_TWIG_SIZE - 1,
    ARM_TT_TWIG_SIZE,
    ARM_TT_TWIG_SIZE + PAGE_SIZE,
    2 * GIB - PAGE_SIZE,
    2 * GIB,
    2 * GIB + PAGE_SIZE,
    4 * GIB - PAGE_SIZE,
    4 * GIB,
    4 * GIB + PAGE_SIZE,
    RAPHAEL_XNU_OWNED_SIZE - PAGE_SIZE,
    RAPHAEL_XNU_OWNED_SIZE,
    RAPHAEL_XNU_OWNED_SIZE + PAGE_SIZE,
    RAPHAEL_XNU_OWNED_SIZE + 1,
    ARM_TT_L1_SIZE - ARM64_PHYSMAP_SLIDE_RANGE - PAGE_SIZE,
    ARM_TT_L1_SIZE - ARM64_PHYSMAP_SLIDE_RANGE,
    ARM_TT_L1_SIZE - ARM64_PHYSMAP_SLIDE_RANGE + PAGE_SIZE,
    ARM_TT_L1_SIZE - ARM64_PHYSMAP_SLIDE_RANGE + ARM_TT_TWIG_SIZE,
    2 * ARM_TT_L1_SIZE - ARM64_PHYSMAP_SLIDE_RANGE - PAGE_SIZE,
    2 * ARM_TT_L1_SIZE - ARM64_PHYSMAP_SLIDE_RANGE,
    2 * ARM_TT_L1_SIZE - ARM64_PHYSMAP_SLIDE_RANGE + PAGE_SIZE,
)
SLIDE_REPRESENTATIVES = (
    0,
    PAGE_SIZE,
    3 * PAGE_SIZE,
    ARM_TT_TWIG_SIZE - PAGE_SIZE,
    ARM_TT_TWIG_SIZE,
    ARM_TT_TWIG_SIZE + PAGE_SIZE,
    2 * ARM_TT_TWIG_SIZE - PAGE_SIZE,
    16 * ARM_TT_TWIG_SIZE + PAGE_SIZE,
    ARM64_PHYSMAP_SLIDE_RANGE - 2 * PAGE_SIZE,
    ARM64_PHYSMAP_SLIDE_RANGE - PAGE_SIZE,
)


def _degenerate_geometry() -> dict[str, int]:
    # Valid for every real_phys_size >= 0 (including R = 0): zero kernel gap.
    return dict(
        gphys_base=RAPHAEL_PHYS_BASE,
        gvirt_base=RAPHAEL_VIRT_BASE,
        seg_low=RAPHAEL_VIRT_BASE,
        top_of_kernel_data=RAPHAEL_PHYS_BASE,
    )


def _retry10_geometry() -> dict[str, int]:
    return dict(
        gphys_base=RAPHAEL_PHYS_BASE,
        gvirt_base=RAPHAEL_VIRT_BASE,
        seg_low=RAPHAEL_SEG_LOWEST,
        top_of_kernel_data=RAPHAEL_TOP_OF_KERNEL_DATA,
    )


class PhysmapModelConstantsTest(unittest.TestCase):
    def test_pinned_constant_self_consistency(self) -> None:
        self.assertEqual(PINNED_XNU_COMMIT, "d4514f0bc1d3f944c22d92e68b646ac3fb40d452")
        self.assertEqual(PAGE_SIZE, 16 * 1024)
        self.assertEqual(PAGE_MASK, PAGE_SIZE - 1)
        self.assertEqual(ARM_PGMASK, PAGE_MASK)
        self.assertEqual(ARM_TT_TWIG_SIZE, 32 * 1024 * 1024)
        self.assertEqual(ARM_TT_TWIG_OFFMASK, ARM_TT_TWIG_SIZE - 1)
        self.assertEqual(ARM_TT_L1_SIZE, 64 * GIB)
        self.assertEqual(ARM_TT_L1_SHIFT, 36)
        self.assertEqual(ARM_TT_L1_SIZE % ARM_TT_TWIG_SIZE, 0)
        self.assertEqual(PTOV_TABLE_SIZE, 8)
        self.assertEqual(ARM64_PHYSMAP_SLIDE_RANGE, GIB)
        self.assertEqual(ARM64_PHYSMAP_SLIDE_MASK, GIB - 1)
        self.assertEqual(VM_MIN_KERNEL_ADDRESS % ARM_TT_TWIG_SIZE, 0)
        self.assertEqual(VM_MIN_KERNEL_ADDRESS % ARM_TT_L1_SIZE, 0)
        self.assertEqual(ARM_LARGE_MEMORY, 1)
        self.assertEqual(XNU_MONITOR, 0)
        self.assertEqual(CONFIG_KASAN, 0)

    def test_slide_alignment_and_mask_consistency(self) -> None:
        self.assertEqual(normalize_physmap_slide(0), 0)
        self.assertEqual(normalize_physmap_slide(GIB - 1), GIB - PAGE_SIZE)
        self.assertEqual(normalize_physmap_slide(0x12345678), 0x12344000)
        self.assertEqual(normalize_physmap_slide(~0), GIB - PAGE_SIZE)
        for raw in (0, PAGE_SIZE - 1, 0x12345678, GIB - 1, ~0):
            slide = normalize_physmap_slide(raw)
            self.assertEqual(slide & PAGE_MASK, 0)
            self.assertLess(slide, ARM64_PHYSMAP_SLIDE_RANGE)
            validate_slide(slide)
        validate_slide(PAGE_SIZE)
        with self.assertRaises(ValueError):
            validate_slide(1)
        with self.assertRaises(ValueError):
            validate_slide(ARM64_PHYSMAP_SLIDE_RANGE)

    def test_retry10_geometry_consistency(self) -> None:
        self.assertEqual(
            RAPHAEL_VIRT_BASE + (RAPHAEL_KERNEL_BASE - RAPHAEL_PHYS_BASE),
            RAPHAEL_SEG_LOWEST,
        )
        self.assertEqual(RAPHAEL_PHYS_BASE % ARM_TT_TWIG_SIZE, 0)
        self.assertEqual(RAPHAEL_SEG_LOWEST % PAGE_SIZE, 0)
        self.assertEqual(RAPHAEL_TOP_OF_KERNEL_DATA % PAGE_SIZE, 0)
        self.assertEqual(
            geometry_gap(**_retry10_geometry()),
            0xD58000,
        )
        self.assertFalse(all_slides_safe_boundary(**_retry10_geometry()))


class PhysmapModelDualImplementationTest(unittest.TestCase):
    def test_closed_form_equals_reference_on_boundary_matrix(self) -> None:
        compared = 0
        for geometry_name, geometry in (
            ("degenerate", _degenerate_geometry()),
            ("retry10", _retry10_geometry()),
        ):
            for real_phys_size in R_BOUNDARIES:
                if geometry_name == "retry10":
                    # topOfKernelData is inside the window only when
                    # physBase + real_phys_size covers it.
                    if geometry["top_of_kernel_data"] > (
                        geometry["gphys_base"] + real_phys_size
                    ):
                        continue
                for raw in SLIDE_REPRESENTATIVES:
                    with self.subTest(
                        geometry=geometry_name,
                        real_phys_size=hex(real_phys_size),
                        raw=hex(raw),
                    ):
                        reference = reference_physmap_layout(
                            real_phys_size, raw, **geometry
                        )
                        closed = closed_form_physmap_layout(
                            real_phys_size,
                            normalize_physmap_slide(raw),
                            **geometry,
                        )
                        self.assertEqual(closed, reference)
                        self.assertEqual(
                            reference.end_minus_physmap_end,
                            overflow_domain_formula(
                                real_phys_size, raw, **geometry
                            ),
                        )
                        compared += 1
        # 27 R values x 10 slides x (degenerate + valid retry10 subset).
        self.assertGreater(compared, 400)

    def test_retry10_full_slide_enumeration(self) -> None:
        """Complete enumeration of all 65536 page-aligned slide values."""
        geometry = _retry10_geometry()
        real_phys_size = RAPHAEL_XNU_OWNED_SIZE
        triggered = 0
        safe_slides: list[int] = []
        max_overflow = 0
        min_positive_overflow: int | None = None
        max_last_end = 0
        slide_count = 0
        for slide in range(0, ARM64_PHYSMAP_SLIDE_RANGE, PAGE_SIZE):
            reference = reference_physmap_layout(
                real_phys_size, slide, **geometry
            )
            closed = closed_form_physmap_layout(
                real_phys_size, slide, **geometry
            )
            self.assertEqual(closed, reference)
            self.assertEqual(
                reference.end_minus_physmap_end,
                overflow_domain_formula(real_phys_size, slide, **geometry),
            )
            slide_count += 1
            if reference.assert_triggered:
                triggered += 1
                max_overflow = max(max_overflow, reference.end_minus_physmap_end)
                if reference.end_minus_physmap_end > 0:
                    if min_positive_overflow is None or (
                        reference.end_minus_physmap_end < min_positive_overflow
                    ):
                        min_positive_overflow = reference.end_minus_physmap_end
            else:
                safe_slides.append(slide)
            max_last_end = max(max_last_end, reference.last_va_end)

        self.assertEqual(slide_count, 65536)
        self.assertEqual(slide_count, ARM64_PHYSMAP_SLIDE_RANGE // PAGE_SIZE)
        self.assertEqual(triggered, 65504)
        self.assertEqual(len(safe_slides), 32)
        self.assertTrue(
            all(slide % ARM_TT_TWIG_SIZE == 0 for slide in safe_slides)
        )
        self.assertEqual(
            safe_slides,
            [k * ARM_TT_TWIG_SIZE for k in range(32)],
        )
        self.assertEqual(max_overflow, 0x1FFC000)
        self.assertEqual(min_positive_overflow, PAGE_SIZE)
        self.assertEqual(max_last_end, 0xFFFFFDF0FE000000)
        self.assertEqual(max_last_end, VM_MIN_KERNEL_ADDRESS - 0xF02000000)

    def test_retry10_concrete_counterexamples_and_margins(self) -> None:
        geometry = _retry10_geometry()
        real_phys_size = RAPHAEL_XNU_OWNED_SIZE

        safe = closed_form_physmap_layout(real_phys_size, 0, **geometry)
        self.assertEqual(safe.physmap_l1_entries, 1)
        self.assertEqual(safe.physmap_base_unslid, 0xFFFFFDF000000000)
        self.assertEqual(safe.physmap_base, 0xFFFFFDF000000000)
        self.assertEqual(safe.physmap_end, 0xFFFFFDF0BE000000)
        self.assertEqual(safe.last_va_end, 0xFFFFFDF0BE000000)
        self.assertFalse(safe.assert_triggered)
        self.assertTrue(safe.assert_condition_holds)
        self.assertEqual(safe.end_minus_physmap_end, 0)
        self.assertEqual(safe.margin_bytes, 0)
        self.assertEqual(safe.entries[0], PtovEntry(0x80000000, 0xFFFFFDF000000000, 0x1004000))
        self.assertEqual(safe.entries[1], PtovEntry(0x81D5C000, 0xFFFFFDF001D5C000, 0xBC2A4000))
        self.assertEqual(safe.real_avail_end, 0x13E000000)
        self.assertEqual(safe.mem_size, 0xBE000000)

        bad = closed_form_physmap_layout(real_phys_size, PAGE_SIZE, **geometry)
        self.assertEqual(bad.physmap_base, 0xFFFFFDF000004000)
        self.assertEqual(bad.physmap_end, 0xFFFFFDF0BE004000)
        self.assertEqual(bad.entries[0].va, 0xFFFFFDF002000000)
        self.assertEqual(bad.entries[1].va, 0xFFFFFDF003D5C000)
        self.assertEqual(bad.last_va_end, 0xFFFFFDF0C0000000)
        self.assertTrue(bad.assert_triggered)
        self.assertFalse(bad.assert_condition_holds)
        self.assertEqual(bad.overflow_bytes, 0x1FFC000)
        self.assertEqual(bad.end_minus_physmap_end, 0x1FFC000)
        self.assertEqual(bad.margin_bytes, 0)

        # Min/max overflow cases within the 65536-slide space.
        self.assertEqual(
            closed_form_physmap_layout(real_phys_size, 0x1FFC000, **geometry).overflow_bytes,
            PAGE_SIZE,
        )
        self.assertEqual(
            closed_form_physmap_layout(
                real_phys_size, ARM64_PHYSMAP_SLIDE_RANGE - PAGE_SIZE, **geometry
            ).overflow_bytes,
            PAGE_SIZE,
        )
        self.assertEqual(
            closed_form_physmap_layout(
                real_phys_size, 0x4000, **geometry
            ).overflow_bytes,
            0x1FFC000,
        )
        # max last_end is at slide = SLIDE_RANGE - PAGE_SIZE in this geometry.
        tail = closed_form_physmap_layout(
            real_phys_size, ARM64_PHYSMAP_SLIDE_RANGE - PAGE_SIZE, **geometry
        )
        self.assertEqual(tail.last_va_end, 0xFFFFFDF0FE000000)
        self.assertLess(tail.last_va_end, VM_MIN_KERNEL_ADDRESS)

    def test_universal_gap_boundary(self) -> None:
        geometry = _retry10_geometry()
        real_phys_size = RAPHAEL_XNU_OWNED_SIZE
        # G = 0xD58000 < TWIG_SIZE: not all slides safe.
        self.assertFalse(all_slides_safe_boundary(**geometry))
        self.assertEqual(geometry_gap(**geometry), 0xD58000)

        for gap in (
            0,
            PAGE_SIZE,
            ARM_TT_TWIG_SIZE - 2 * PAGE_SIZE,
            ARM_TT_TWIG_SIZE - PAGE_SIZE,
        ):
            top = (
                RAPHAEL_PHYS_BASE
                + (RAPHAEL_SEG_LOWEST - RAPHAEL_VIRT_BASE)
                + gap
            )
            geom = dict(geometry, top_of_kernel_data=top)
            self.assertFalse(all_slides_safe_boundary(**geom))
            triggered = 0
            max_overflow = 0
            for slide in range(0, ARM64_PHYSMAP_SLIDE_RANGE, PAGE_SIZE):
                layout = closed_form_physmap_layout(
                    real_phys_size, slide, **geom
                )
                if layout.assert_triggered:
                    triggered += 1
                    max_overflow = max(max_overflow, layout.overflow_bytes)
            with self.subTest(gap=hex(gap)):
                self.assertEqual(triggered, 65504)
                self.assertEqual(max_overflow, ARM_TT_TWIG_SIZE - PAGE_SIZE)

        for gap in (ARM_TT_TWIG_SIZE, ARM_TT_TWIG_SIZE + PAGE_SIZE):
            top = (
                RAPHAEL_PHYS_BASE
                + (RAPHAEL_SEG_LOWEST - RAPHAEL_VIRT_BASE)
                + gap
            )
            geom = dict(geometry, top_of_kernel_data=top)
            self.assertTrue(all_slides_safe_boundary(**geom))
            min_margin = None
            max_signed = None
            for slide in range(0, ARM64_PHYSMAP_SLIDE_RANGE, PAGE_SIZE):
                layout = closed_form_physmap_layout(
                    real_phys_size, slide, **geom
                )
                self.assertFalse(layout.assert_triggered)
                self.assertTrue(layout.assert_condition_holds)
                self.assertGreaterEqual(layout.margin_bytes, PAGE_SIZE)
                self.assertLess(layout.end_minus_physmap_end, 0)
                if min_margin is None or layout.margin_bytes < min_margin:
                    min_margin = layout.margin_bytes
                if max_signed is None or (
                    layout.end_minus_physmap_end > max_signed
                ):
                    max_signed = layout.end_minus_physmap_end
            with self.subTest(gap=hex(gap)):
                # At q >= 1 the worst case is pad0 = T - PAGE_SIZE, giving
                # end - physmap_end = -PAGE_SIZE.
                self.assertEqual(min_margin, PAGE_SIZE)
                self.assertEqual(max_signed, -PAGE_SIZE)

    def test_unaligned_real_phys_size_rounding(self) -> None:
        # real_phys_size not page aligned leaves tail r = R mod PAGE_SIZE in
        # physics memory but not in mem_size, changing overflow by -r; the
        # assert still triggers for every pad0 > r (including all pad0 >= P).
        geometry = _retry10_geometry()
        for delta in (1, 0x123, PAGE_SIZE - 1):
            real_phys_size = RAPHAEL_XNU_OWNED_SIZE + delta
            r = real_phys_size & PAGE_MASK
            self.assertEqual(r, delta)
            for slide in (0, PAGE_SIZE, 0x1FFC000):
                reference = reference_physmap_layout(
                    real_phys_size, slide, **geometry
                )
                closed = closed_form_physmap_layout(
                    real_phys_size, slide, **geometry
                )
                self.assertEqual(closed, reference)
                expected = (
                    ((RAPHAEL_PHYS_BASE - slide) & ARM_TT_TWIG_OFFMASK) - r
                )
                self.assertEqual(reference.end_minus_physmap_end, expected)
                if slide == 0:
                    self.assertFalse(reference.assert_triggered)
                    self.assertEqual(reference.end_minus_physmap_end, -r)
                else:
                    self.assertTrue(reference.assert_triggered)


class PhysmapModelMutationTest(unittest.TestCase):
    geometry = _retry10_geometry()
    real_phys_size = RAPHAEL_XNU_OWNED_SIZE

    def test_mutation_a_extra_padding_in_arm_large_memory_branch(self) -> None:
        raw = PAGE_SIZE
        ref = reference_physmap_layout(self.real_phys_size, raw, **self.geometry)
        mutant = mutant_extra_physmap_padding_layout(
            self.real_phys_size, raw, **self.geometry
        )
        self.assertNotEqual(mutant, ref)
        self.assertTrue(ref.assert_triggered)
        self.assertFalse(mutant.assert_triggered)
        self.assertEqual(ref.overflow_bytes, 0x1FFC000)
        self.assertEqual(mutant.overflow_bytes, 0)
        self.assertEqual(
            mutant.physmap_end - ref.physmap_end,
            PTOV_TABLE_SIZE * ARM_TT_TWIG_SIZE,
        )

    def test_mutation_b_missing_l1_plus_one(self) -> None:
        raw = 0
        ref = reference_physmap_layout(self.real_phys_size, raw, **self.geometry)
        mutant = mutant_missing_l1_plus_one_layout(
            self.real_phys_size, raw, **self.geometry
        )
        self.assertNotEqual(mutant, ref)
        self.assertEqual(ref.physmap_l1_entries, 1)
        self.assertEqual(mutant.physmap_l1_entries, 0)
        self.assertEqual(
            mutant.physmap_base_unslid - ref.physmap_base_unslid,
            ARM_TT_L1_SIZE,
        )
        self.assertEqual(
            mutant.physmap_base - ref.physmap_base,
            ARM_TT_L1_SIZE,
        )

    def test_mutation_c_missing_slide_page_mask(self) -> None:
        raw = 0x12345678
        ref = reference_physmap_layout(self.real_phys_size, raw, **self.geometry)
        mutant = mutant_unaligned_slide_layout(
            self.real_phys_size, raw, **self.geometry
        )
        ref_slide = normalize_physmap_slide(raw)
        bad_slide = raw & ARM64_PHYSMAP_SLIDE_MASK
        self.assertNotEqual(bad_slide, ref_slide)
        self.assertNotEqual(bad_slide & PAGE_MASK, 0)
        self.assertNotEqual(mutant, ref)
        self.assertEqual(mutant.slide, bad_slide)
        self.assertNotEqual(mutant.physmap_base, ref.physmap_base)
        self.assertNotEqual(mutant.physmap_end, ref.physmap_end)
        with self.assertRaises(ValueError):
            validate_slide(mutant.slide)

    def test_mutation_d_missing_twig_alignment(self) -> None:
        raw = PAGE_SIZE
        ref = reference_physmap_layout(self.real_phys_size, raw, **self.geometry)
        mutant = mutant_no_twig_alignment_layout(
            self.real_phys_size, raw, **self.geometry
        )
        self.assertNotEqual(mutant, ref)
        self.assertTrue(ref.assert_triggered)
        self.assertFalse(mutant.assert_triggered)
        self.assertEqual(ref.entries[0].va, 0xFFFFFDF002000000)
        self.assertEqual(mutant.entries[0].va, ref.physmap_base)
        self.assertNotEqual(mutant.last_va_end, ref.last_va_end)
        self.assertNotEqual(
            mutant.end_minus_physmap_end, ref.end_minus_physmap_end
        )


class PhysmapModelRealBootArgsTest(unittest.TestCase):
    def test_retry10_owned_size_boundary_l1_entries(self) -> None:
        # ARM64_PHYSMAP_SLIDE_RANGE 1 GiB + 2.96875 GiB = 3.96875 GiB << 64 GiB,
        # so retry-10 uses exactly one L1 entry; L1 transition happens when
        # real_phys_size + 1 GiB crosses 64 GiB.
        self.assertEqual(
            reference_physmap_layout(
                RAPHAEL_XNU_OWNED_SIZE, 0, **_retry10_geometry()
            ).physmap_l1_entries,
            1,
        )
        threshold = ARM_TT_L1_SIZE - ARM64_PHYSMAP_SLIDE_RANGE
        for r, expected_l1 in (
            (threshold - PAGE_SIZE, 1),
            (threshold, 2),
            (threshold + PAGE_SIZE, 2),
            (2 * ARM_TT_L1_SIZE - ARM64_PHYSMAP_SLIDE_RANGE - PAGE_SIZE, 2),
            (2 * ARM_TT_L1_SIZE - ARM64_PHYSMAP_SLIDE_RANGE, 3),
            (2 * ARM_TT_L1_SIZE - ARM64_PHYSMAP_SLIDE_RANGE + PAGE_SIZE, 3),
        ):
            with self.subTest(r=hex(r)):
                layout = reference_physmap_layout(r, 0, **_retry10_geometry())
                self.assertEqual(layout.physmap_l1_entries, expected_l1)
                closed = closed_form_physmap_layout(
                    r, 0, **_retry10_geometry()
                )
                self.assertEqual(closed, layout)


# ---------------------------------------------------------------------------
# T-M1-39 landed patch contract: evaluate the exported core/0007 patch formulas
# and cross-check against the step-by-step source reference model above.
# These checks catch removing the pad from only one of the two expressions.
# ---------------------------------------------------------------------------

import re as _re
from pathlib import Path as _Path

_CORE0007_SLUG = "core/0007-reserve-physmap-twig-alignment-padding-in-l1-range.patch"


def _patch_dir() -> "_Path":
    return _Path(__file__).resolve().parent.parent / "kernel" / "patches" / "xnu-11215.81.4"


def _read_core0007_patch_text() -> str:
    pd = _patch_dir()
    matches = sorted(p.name for p in (pd / "core").glob("0007-*.patch"))
    if matches != [_CORE0007_SLUG.rsplit("/", 1)[1]]:
        raise AssertionError(f"expected single core/0007 patch {_CORE0007_SLUG}, got {matches}")
    return (pd / _CORE0007_SLUG).read_text(encoding="utf-8")


def _extract_patch_formulas(patch_text: str) -> dict:
    diff_files = _re.findall(r"^diff --git a/(\S+) b/(\S+)$", patch_text, flags=_re.M)
    if diff_files != [("osfmk/arm64/arm_vm_init.c", "osfmk/arm64/arm_vm_init.c")]:
        raise AssertionError(f"unexpected patch target files: {diff_files}")

    lines = patch_text.splitlines()
    plus_body = [l[1:] for l in lines if l.startswith("+") and not l.startswith("+++")]
    minus_body = [l[1:] for l in lines if l.startswith("-") and not l.startswith("---")]
    plus_text = "\n".join(plus_body)
    minus_text = "\n".join(minus_body)

    for l in plus_body:
        if "static_memory_end" in l:
            raise AssertionError("patch must not modify static_memory_end")

    pads = _re.findall(r"unsigned long physmap_align_pad = ([^;]+);", plus_text)
    if len(pads) != 2:
        raise AssertionError(f"expected 2 physmap_align_pad declarations, got {len(pads)}")
    m_l1_new = _re.search(r"^\s*unsigned long physmap_l1_entries = ([^;]+);", plus_text, flags=_re.M)
    m_end_new = _re.search(r"^\s*physmap_end = ([^;]+);", plus_text, flags=_re.M)
    m_l1_old = _re.search(r"^\s*unsigned long physmap_l1_entries = ([^;]+);", minus_text, flags=_re.M)
    if not (m_l1_new and m_end_new and m_l1_old):
        raise AssertionError("missing physmap_l1_entries or physmap_end assignment lines in patch")
    return {
        "pad_no_monitor_rhs": pads[0],
        "pad_monitor_rhs": pads[1],
        "l1_new_rhs": m_l1_new.group(1),
        "end_new_rhs": m_end_new.group(1),
        "l1_old_rhs": m_l1_old.group(1),
    }


def _eval_int_expr(rhs: str, env: dict) -> int:
    if not _re.fullmatch(r"[0-9a-zA-Z_\s()+*>]+", rhs):
        raise AssertionError(f"unexpected characters in C integer expression: {rhs!r}")
    return int(eval(compile(rhs, "<patch-expr>", "eval"), {"__builtins__": {}}, dict(env)))


def _assert_patch_physmap_invariants(patch_text: str, xnu_monitor: int) -> None:
    """Numerically verify patched formulas against source reference PTOV layout."""
    f = _extract_patch_formulas(patch_text)
    const_env = {
        "PTOV_TABLE_SIZE": PTOV_TABLE_SIZE,
        "ARM_TT_TWIG_SIZE": ARM_TT_TWIG_SIZE,
        "ARM64_PHYSMAP_SLIDE_RANGE": ARM64_PHYSMAP_SLIDE_RANGE,
        "ARM_TT_L1_SHIFT": ARM_TT_L1_SHIFT,
    }
    pad = _eval_int_expr(f["pad_no_monitor_rhs" if xnu_monitor == 0 else "pad_monitor_rhs"], const_env)
    if xnu_monitor == 0:
        if pad != PTOV_TABLE_SIZE * ARM_TT_TWIG_SIZE:
            raise AssertionError(f"unexpected !XNU_MONITOR pad {pad:#x}")
        # All R must exceed kernel topOfKernelData offset above gphys_base
        # (0x81D5C000 - 0x80000000 = 0x1D5C000); 512 MiB is the smallest legal R.
        r_values = [
            0x20000000,
            0x40000000,
            RAPHAEL_XNU_OWNED_SIZE,
        ]
        # Critical L1 boundary band: R + pad + S straddling 64 GiB L1 boundary
        r_crit_base = ARM_TT_L1_SIZE - ARM64_PHYSMAP_SLIDE_RANGE - pad
        for off in (-2 * PAGE_SIZE, -PAGE_SIZE, -1, 0, PAGE_SIZE, 2 * PAGE_SIZE):
            r_values.append(r_crit_base + off)
    else:
        if pad != 0:
            raise AssertionError(f"XNU_MONITOR pad must be 0, got {pad}")
        r_values = [0x20000000, RAPHAEL_XNU_OWNED_SIZE, ARM_TT_L1_SIZE - ARM64_PHYSMAP_SLIDE_RANGE]

    raw_slides = (
        0,
        0xD58000,
        ARM64_PHYSMAP_SLIDE_RANGE // 2,
        ARM64_PHYSMAP_SLIDE_RANGE - 2 * PAGE_SIZE,
        ARM64_PHYSMAP_SLIDE_RANGE - PAGE_SIZE,
    )
    for r in r_values:
        for raw in raw_slides:
            slide = normalize_physmap_slide(raw)
            l1_new = _eval_int_expr(
                f["l1_new_rhs"],
                {**const_env, "real_phys_size": r, "physmap_align_pad": pad},
            )
            l1_old = _eval_int_expr(f["l1_old_rhs"], {**const_env, "real_phys_size": r})
            if xnu_monitor == 1:
                if l1_new != l1_old:
                    raise AssertionError("XNU_MONITOR=1 l1_entries changed")
                continue
            mem_size, real_avail_end = _window_values(
                r, RAPHAEL_PHYS_BASE, RAPHAEL_VIRT_BASE, RAPHAEL_SEG_LOWEST,
                RAPHAEL_TOP_OF_KERNEL_DATA,
            )
            layout = _walk_layout_with_l1(
                real_phys_size=r,
                slide=slide,
                mem_size=mem_size,
                real_avail_end=real_avail_end,
                physmap_l1_entries=l1_new,
                gphys_base=RAPHAEL_PHYS_BASE,
                gvirt_base=RAPHAEL_VIRT_BASE,
                seg_low=RAPHAEL_SEG_LOWEST,
                top_of_kernel_data=RAPHAEL_TOP_OF_KERNEL_DATA,
            )
            patched_end = _eval_int_expr(
                f["end_new_rhs"],
                {**const_env, "real_phys_size": r, "physmap_align_pad": pad, "physmap_base": layout.physmap_base},
            )
            if layout.last_va_end > patched_end:
                raise AssertionError(
                    f"PTOV last_va_end {layout.last_va_end:#x} exceeds patched physmap_end "
                    f"{patched_end:#x} (R={r:#x}, slide={slide:#x})"
                )
            round_l1_end = (patched_end + ARM_TT_L1_SIZE - 1) & ~(ARM_TT_L1_SIZE - 1)
            if round_l1_end > VM_MIN_KERNEL_ADDRESS:
                raise AssertionError(
                    f"ROUND_L1(physmap_end) {round_l1_end:#x} exceeds VM_MIN_KERNEL_ADDRESS "
                    f"{VM_MIN_KERNEL_ADDRESS:#x} (R={r:#x})"
                )


class PhysmapPatchLandingTest(unittest.TestCase):
    """Verify exported core/0007 patch closes PTOV overflow and is mutation-sensitive."""

    def test_series_and_license_entry_for_core0007(self) -> None:
        pd = _patch_dir()
        series_lines = [
            l.strip() for l in (pd / "series").read_text(encoding="utf-8").splitlines()
            if l.strip() and not l.lstrip().startswith("#")
        ]
        self.assertEqual(series_lines.count(_CORE0007_SLUG), 1)
        self.assertEqual(len(series_lines), 16)
        lic = (pd / (_CORE0007_SLUG + ".license")).read_text(encoding="utf-8")
        self.assertIn("SPDX-License-Identifier: APSL-2.0", lic)
        text = _read_core0007_patch_text()
        self.assertIn("core: reserve physmap twig alignment padding in L1 range", text)

    def test_patched_formulas_satisfy_ptov_and_l1_invariants(self) -> None:
        text = _read_core0007_patch_text()
        _assert_patch_physmap_invariants(text, xnu_monitor=0)
        _assert_patch_physmap_invariants(text, xnu_monitor=1)
        # Contrast on a known pre-patch overflow case: upstream model overflows,
        # patched physmap_end covers the PTOV end computed for the patched l1.
        r = RAPHAEL_XNU_OWNED_SIZE
        raw = 0xD58000
        before = reference_physmap_layout(r, raw)
        self.assertGreater(before.overflow_bytes, 0)
        f = _extract_patch_formulas(text)
        const_env = {
            "PTOV_TABLE_SIZE": PTOV_TABLE_SIZE,
            "ARM_TT_TWIG_SIZE": ARM_TT_TWIG_SIZE,
            "ARM64_PHYSMAP_SLIDE_RANGE": ARM64_PHYSMAP_SLIDE_RANGE,
            "ARM_TT_L1_SHIFT": ARM_TT_L1_SHIFT,
        }
        pad = _eval_int_expr(f["pad_no_monitor_rhs"], const_env)
        l1_new = _eval_int_expr(
            f["l1_new_rhs"], {**const_env, "real_phys_size": r, "physmap_align_pad": pad}
        )
        self.assertEqual(l1_new, before.physmap_l1_entries)  # normal R keeps 1 L1 slot
        mem_size, real_avail_end = _window_values(
            r, RAPHAEL_PHYS_BASE, RAPHAEL_VIRT_BASE, RAPHAEL_SEG_LOWEST,
            RAPHAEL_TOP_OF_KERNEL_DATA,
        )
        after_layout = _walk_layout_with_l1(
            real_phys_size=r, slide=before.slide, mem_size=mem_size,
            real_avail_end=real_avail_end, physmap_l1_entries=l1_new,
            gphys_base=RAPHAEL_PHYS_BASE, gvirt_base=RAPHAEL_VIRT_BASE,
            seg_low=RAPHAEL_SEG_LOWEST, top_of_kernel_data=RAPHAEL_TOP_OF_KERNEL_DATA,
        )
        patched_end = _eval_int_expr(
            f["end_new_rhs"],
            {**const_env, "real_phys_size": r, "physmap_align_pad": pad,
             "physmap_base": after_layout.physmap_base},
        )
        self.assertLessEqual(after_layout.last_va_end, patched_end)

    def test_mutation_l1_numerator_missing_pad_fails(self) -> None:
        import tempfile

        text = _read_core0007_patch_text()
        old = "+	unsigned long physmap_l1_entries = ((real_phys_size + physmap_align_pad + ARM64_PHYSMAP_SLIDE_RANGE)"
        new = "+	unsigned long physmap_l1_entries = ((real_phys_size + ARM64_PHYSMAP_SLIDE_RANGE)"
        self.assertEqual(text.count(old), 1)
        mutant = text.replace(old, new, 1)
        with tempfile.TemporaryDirectory() as td:
            mp = _Path(td) / "mutant-l1.patch"
            mp.write_text(mutant, encoding="utf-8")
            loaded = mp.read_text(encoding="utf-8")
        # Must be a valid numeric expression (not failing via syntax error):
        f = _extract_patch_formulas(loaded)
        _eval_int_expr(
            f["l1_new_rhs"],
            {"PTOV_TABLE_SIZE": PTOV_TABLE_SIZE, "ARM_TT_TWIG_SIZE": ARM_TT_TWIG_SIZE,
             "ARM64_PHYSMAP_SLIDE_RANGE": ARM64_PHYSMAP_SLIDE_RANGE, "ARM_TT_L1_SHIFT": ARM_TT_L1_SHIFT,
             "real_phys_size": RAPHAEL_XNU_OWNED_SIZE, "physmap_align_pad": 0x10000000},
        )
        with self.assertRaises(AssertionError):
            _assert_patch_physmap_invariants(loaded, xnu_monitor=0)

    def test_mutation_physmap_end_missing_pad_fails(self) -> None:
        import tempfile

        text = _read_core0007_patch_text()
        old = "+	physmap_end = physmap_base + real_phys_size + physmap_align_pad;"
        new = "+	physmap_end = physmap_base + real_phys_size;"
        self.assertEqual(text.count(old), 1)
        mutant = text.replace(old, new, 1)
        with tempfile.TemporaryDirectory() as td:
            mp = _Path(td) / "mutant-end.patch"
            mp.write_text(mutant, encoding="utf-8")
            loaded = mp.read_text(encoding="utf-8")
        f = _extract_patch_formulas(loaded)
        _eval_int_expr(
            f["end_new_rhs"],
            {"PTOV_TABLE_SIZE": PTOV_TABLE_SIZE, "ARM_TT_TWIG_SIZE": ARM_TT_TWIG_SIZE,
             "ARM64_PHYSMAP_SLIDE_RANGE": ARM64_PHYSMAP_SLIDE_RANGE, "ARM_TT_L1_SHIFT": ARM_TT_L1_SHIFT,
             "real_phys_size": RAPHAEL_XNU_OWNED_SIZE, "physmap_align_pad": 0x10000000,
             "physmap_base": VM_MIN_KERNEL_ADDRESS},
        )
        with self.assertRaises(AssertionError):
            _assert_patch_physmap_invariants(loaded, xnu_monitor=0)


if __name__ == "__main__":
    unittest.main()
