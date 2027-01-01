"""Host dual-implementation model for SM8150 GICv3 and arch timer routing (T-M1-PRE-04).

Pure standard-library host proof/falsification model accompanying
docs/gic-timer-route-analysis.md (XNU pin d4514f0bc1d3f944c22d92e68b646ac3fb40d452, Linux pin adc218676eef25575469234709c2d87185ca223a). No XNU source, Linux source, network, /tmp,
private input or device is read by this file. Every hardware/configuration
constant carries a pinned file:line citation in its trailing comment.

Two independent implementations are cross-checked:
  - closed-form arithmetic models (*_closed), and
  - reference interval/page/word-table/byte-parser simulations (*_reference).
Deliberately broken mutants verify that assertions catch specific route bugs.
"""
from __future__ import annotations

from dataclasses import dataclass
import unittest

# Pinned commits (pins/xnu.toml:19 and pins/linux-reference.toml:126).

# FDT bus cell widths (arch/arm64/boot/dts/qcom/sm8150.dtsi:26-27 root, :899-900 soc@0).
FDT_CELL_BYTES = 4  # DTS <...> cells are 32-bit big-endian words (arch/arm64/boot/dts/qcom/sm8150.dtsi:4366 8 cells = 32 bytes)
ROOT_ADDRESS_CELLS = 2  # arch/arm64/boot/dts/qcom/sm8150.dtsi:26
ROOT_SIZE_CELLS = 2  # arch/arm64/boot/dts/qcom/sm8150.dtsi:27
SOC_ADDRESS_CELLS = 2  # arch/arm64/boot/dts/qcom/sm8150.dtsi:899
SOC_SIZE_CELLS = 2  # arch/arm64/boot/dts/qcom/sm8150.dtsi:900
SOC_RANGES_IDENTITY_OFFSET = 0  # arch/arm64/boot/dts/qcom/sm8150.dtsi:901 ranges = <0 0 0 0 0x10 0> identity map

# GICv3 interrupt-controller@17a00000 node (arch/arm64/boot/dts/qcom/sm8150.dtsi:4362-4369).
GIC_COMPATIBLE = "arm,gic-v3"  # arch/arm64/boot/dts/qcom/sm8150.dtsi:4363
INTC_INTERRUPT_CELLS = 3  # arch/arm64/boot/dts/qcom/sm8150.dtsi:4365 (#interrupt-cells = <3>)
GICD_BASE = 0x17A00000  # arch/arm64/boot/dts/qcom/sm8150.dtsi:4366 reg[0] GICD address <0x0 0x17a00000 ...>
GICD_SIZE = 0x10000  # arch/arm64/boot/dts/qcom/sm8150.dtsi:4366 reg[0] GICD size <... 0x0 0x10000> (64 KiB)
GICR_BASE = 0x17A60000  # arch/arm64/boot/dts/qcom/sm8150.dtsi:4367 reg[1] GICR address <0x0 0x17a60000 ...>
GICR_SIZE = 0x100000  # arch/arm64/boot/dts/qcom/sm8150.dtsi:4367 reg[1] GICR size <... 0x0 0x100000> (1 MiB)
GICR_DTS_COMMENT_REDIST_COUNT = 8  # arch/arm64/boot/dts/qcom/sm8150.dtsi:4367 trailing comment "/* GICR * 8 */"
GIC_MAINT_PPI_NUMBER = 9  # arch/arm64/boot/dts/qcom/sm8150.dtsi:4368 interrupts = <GIC_PPI 9 IRQ_TYPE_LEVEL_HIGH> cell1

# Interrupt specifier cell constants (pinned mainline dt-bindings).
GIC_SPI = 0  # include/dt-bindings/interrupt-controller/arm-gic.h:13 (#define GIC_SPI 0)
GIC_PPI = 1  # include/dt-bindings/interrupt-controller/arm-gic.h:14 (#define GIC_PPI 1)
IRQ_TYPE_LEVEL_HIGH = 4  # include/dt-bindings/interrupt-controller/irq.h:17
IRQ_TYPE_LEVEL_LOW = 8  # include/dt-bindings/interrupt-controller/irq.h:18
IRQ_TYPE_SENSE_MASK = 0x0F  # include/linux/irq.h:85 (IRQ_TYPE_SENSE_MASK = 0x0000000f)

# SPI/PPI cell ranges and INTID bases (pinned GICv3 binding and Linux irqchip translation).
SPI_CELL_MIN = 0  # Documentation/devicetree/bindings/interrupt-controller/arm,gic-v3.yaml:51-52 (SPI [0-987])
SPI_CELL_MAX = 987  # Documentation/devicetree/bindings/interrupt-controller/arm,gic-v3.yaml:51-52
PPI_CELL_MIN = 0  # Documentation/devicetree/bindings/interrupt-controller/arm,gic-v3.yaml:51-52 (PPI [0-15])
PPI_CELL_MAX = 15  # Documentation/devicetree/bindings/interrupt-controller/arm,gic-v3.yaml:51-52
SPI_INTID_BASE = 32  # drivers/irqchip/irq-gic-v3.c:1630-1632 (type 0 SPI -> hwirq = param[1] + 32)
PPI_INTID_BASE = 16  # drivers/irqchip/irq-gic-v3.c:1633-1635 (type 1 PPI -> hwirq = param[1] + 16)
SGI_INTID_COUNT = 16  # drivers/irqchip/irq-gic-v3.c:91 (#define SGI_NR 16, INTIDs 0..15 are SGI)
BANKED_INTID_COUNT = 32  # drivers/irqchip/irq-gic-v3.c:1318-1319 (one GICR SGI IGROUPR0/ISENABLER0 word covers 32 INTIDs)
GIC_SPURIOUS_IRQ = 1023  # pexpert/pexpert/arm64/VMAPPLE.h:61 (and 1020-1023 above SPI max INTID 1019)

# GICR/GICD register offsets and frame geometry (standard GICv3 offsets, NOT Apple-specific).
GICR_CTLR_OFFSET = 0x0000  # include/linux/irqchip/arm-gic-v3.h:114 (GICR_CTLR = GICD_CTLR)
GICD_IGROUPR_OFFSET = 0x0080  # include/linux/irqchip/arm-gic-v3.h:22
GICD_ISENABLER_OFFSET = 0x0100  # include/linux/irqchip/arm-gic-v3.h:23
GICD_ICENABLER_OFFSET = 0x0180  # include/linux/irqchip/arm-gic-v3.h:24
GICR_PE_STRIDE = 0x20000  # pexpert/pexpert/arm64/VMAPPLE.h:63 (0x20000 = 128 KiB per redistributor RD+SGI region)
GICR_RD_FRAME_SIZE = 0x10000  # drivers/irqchip/irq-gic-v3.c:216 (SGI base = RD base + SZ_64K; RD frame is 64 KiB)
GICR_SGI_FRAME_OFFSET = 0x10000  # drivers/irqchip/irq-gic-v3.c:216 (gic_data_rdist_sgi_base = rd_base + SZ_64K)
GICR_TYPER_OFFSET = 0x08  # include/linux/irqchip/arm-gic-v3.h:116 and VMAPPLE.h:71 (64-bit register, pe_fiq.c:30-32,55)
GICR_WAKER_OFFSET = 0x14  # include/linux/irqchip/arm-gic-v3.h:118 and VMAPPLE.h:72 (32-bit register)
GICR_IGROUPR0_SGI_OFFSET = 0x0080  # include/linux/irqchip/arm-gic-v3.h:22,230 (RD-relative 0x10080 = VMAPPLE.h:73)
GICR_ISENABLER0_SGI_OFFSET = 0x0100  # include/linux/irqchip/arm-gic-v3.h:23,231 (RD-relative 0x10100 = VMAPPLE.h:74)
GICR_ICENABLER0_SGI_OFFSET = 0x0180  # include/linux/irqchip/arm-gic-v3.h:24,232 (SGI frame ICENABLER0)
GICD_BANK_WORD_BYTES = 4  # 32-bit bank registers accessed with _gic_write32/_gic_read32 (pexpert/arm/pe_fiq.c:24,36)
GICD_ISENABLER_WORD_COUNT = (GICD_ICENABLER_OFFSET - GICD_ISENABLER_OFFSET) // GICD_BANK_WORD_BYTES  # 0x80/4 = 32 words (arm-gic-v3.h:23-24)
GICD_IGROUPR_WORD_COUNT = (GICD_ISENABLER_OFFSET - GICD_IGROUPR_OFFSET) // GICD_BANK_WORD_BYTES  # 0x80/4 = 32 words (arm-gic-v3.h:22-23)
GROUP1_IRO_MASK_BIT = 1  # drivers/irqchip/irq-gic-v3.c:1317-1319 writes ~0 to GICR_IGROUPR0 to set non-secure Group-1 (bit 1 = Group 1, 0 = Group 0)

# Stock VMAPPLE pe_fiq.c hardcoded timer group/enable constants (wrong for SM8150 PPI numbers).
PE_FIQ_VMAPPLE_IGROUPR0 = 0x81FFFFFF  # pexpert/arm/pe_fiq.c:145 gicr_write32(GICR_IGROUPR0, 0x81FFFFFF)
PE_FIQ_VMAPPLE_ISENABLER0_MASK = 1 << 27  # pexpert/arm/pe_fiq.c:147-148 comment "Enable PPI 27", writes (1 << 27) INTID 27 bit

# XNU RAPHAEL page size and io_map mapping parameters.
RAPHAEL_PAGE_SHIFT = 14  # pexpert/pexpert/arm64/RAPHAEL.h:50 (__ARM_16K_PG__ = 1) + osfmk/arm64/proc_reg.h:1233-1234 (ARM_PGSHIFT=14)
RAPHAEL_PAGE_SIZE = 1 << RAPHAEL_PAGE_SHIFT  # 0x4000 = 16384 bytes (16 KiB kernel pages)
RAPHAEL_PAGE_MASK = RAPHAEL_PAGE_SIZE - 1  # osfmk/mach/arm/vm_param.h:67-73 PAGE_MASK / trunc_page mask (0x3FFF for 16 KiB pages)
PAGE_OFFSET_UNIT = 4  # osfmk/arm/io_map.c:95 start_offset byte granularity (4-byte aligned MMIO register offsets used for +/-4 boundary probes)
PAGE_SIZE_4K = 0x1000  # arch/arm64/boot/dts/qcom/sm8150.dtsi:4397-4398 4 KiB frame reg granularity (also generic 4 KiB granule test)

# XNU ADT property layout constants (native little-endian uint64 words, NOT Linux FDT u32 BE cells).
PIC_ADT_REG_TUPLE_BYTES = 16  # pexpert/arm/pe_identify_machine.c:209,220 reads *reg_prop and *(reg_prop+1) as uintptr_t (8 bytes each on arm64)
GIC_FIQ_ADT_REG_MIN_BYTES = 32  # pexpert/arm/pe_fiq.c:95 requires prop_size >= 4 * sizeof(uint64_t)
GIC_FIQ_ADT_REG_U64_WORDS = 4  # pexpert/arm/pe_fiq.c:101-104 indices [0..3] = GICD base, GICD size, GICR base, GICR size
CPU_TIMEBASE_U64_PROP_BYTES = 8  # pexpert/arm/pe_identify_machine.c:76 (if size == 8 reads uint64; else uint32 at :79)
XNU_U64_BYTES = 8  # pexpert/arm/pe_identify_machine.c:194 uintptr_t* on arm64 = 8-byte native LE words

# D22AP template ADT facts (read-only local base ADT facts; excerpts in evidence logs/adt-d22ap-facts.txt).
# Underlying XNU accessor logic: pexpert/arm/pe_identify_machine.c:170-177,198-209.
D22AP_SOC_PHYS_FROM_RANGES1 = 0x200000000  # pe_identify_machine.c:177 takes ranges_prop[1] (second u64 LE); D22AP /arm-io ranges[1] = 0x200000000
D22AP_AIC_REG_U64_0 = 0x32100000  # D22AP /arm-io/aic reg first u64 LE (device interrupt-controller="master"); pe_identify_machine.c:206,209 adds soc_phys
D22AP_AIC_TIME_REG_U64_0 = 0x32108000  # D22AP /arm-io/aic-timebase reg first u64 LE (device_type="timer"); pe_identify_machine.c:217,220 adds soc_phys

# SM8150 arch timer (arm,armv8-timer) PPI list (arch/arm64/boot/dts/qcom/sm8150.dtsi:4600-4606).
# Slot order per Documentation/devicetree/bindings/timer/arm,arch_timer.yaml:38-41 and include/clocksource/arm_arch_timer.h:32-35.
ARCH_TIMER_SEC_PHYS_SLOT = 0  # Documentation/devicetree/bindings/timer/arm,arch_timer.yaml:38 (secure timer irq)
ARCH_TIMER_NONSEC_PHYS_SLOT = 1  # Documentation/devicetree/bindings/timer/arm,arch_timer.yaml:39 (non-secure timer irq)
ARCH_TIMER_VIRT_SLOT = 2  # Documentation/devicetree/bindings/timer/arm,arch_timer.yaml:40 (virtual timer irq; XNU CNTV timer)
ARCH_TIMER_HYP_SLOT = 3  # Documentation/devicetree/bindings/timer/arm,arch_timer.yaml:41 (hypervisor timer irq)
SM8150_TIMER_PPI_CELLS = (  # arch/arm64/boot/dts/qcom/sm8150.dtsi:4602-4605 (cell0 GIC_PPI=1, IRQ_TYPE_LEVEL_LOW=8)
    (GIC_PPI, 1, IRQ_TYPE_LEVEL_LOW),  # arch/arm64/boot/dts/qcom/sm8150.dtsi:4602 -> INTID 16+1 = 17 (sec phys)
    (GIC_PPI, 2, IRQ_TYPE_LEVEL_LOW),  # arch/arm64/boot/dts/qcom/sm8150.dtsi:4603 -> INTID 16+2 = 18 (non-sec phys)
    (GIC_PPI, 3, IRQ_TYPE_LEVEL_LOW),  # arch/arm64/boot/dts/qcom/sm8150.dtsi:4604 -> INTID 16+3 = 19 (virtual timer)
    (GIC_PPI, 0, IRQ_TYPE_LEVEL_LOW),  # arch/arm64/boot/dts/qcom/sm8150.dtsi:4605 -> INTID 16+0 = 16 (hyp phys)
)
SM8150_VIRT_TIMER_INTID = 19  # arch/arm64/boot/dts/qcom/sm8150.dtsi:4604 decoded 16 + 3
SM8150_NS_PHYS_TIMER_INTID = 18  # arch/arm64/boot/dts/qcom/sm8150.dtsi:4603 decoded 16 + 2
VMAPPLE_VTIMER_INTID = 27  # pexpert/arm/pe_fiq.c:147-148 bit 27 in GICR_ISENABLER0 corresponds to INTID 27

# Timer frequency facts (no timebase-frequency in arm,armv8-timer node; MMIO timer clock-frequency matches CNTFRQ).
TIMEBASE_FREQ_HZ = 19200000  # arch/arm64/boot/dts/qcom/sm8150.dtsi:4391 clock-frequency = <19200000>; boards/raphael/board.toml:1256 timebase_frequency_hz = 19200000
MMIO_TIMER_BASE = 0x17C20000  # arch/arm64/boot/dts/qcom/sm8150.dtsi:4390 timer@17c20000 reg base
MMIO_TIMER_SIZE = 0x1000  # arch/arm64/boot/dts/qcom/sm8150.dtsi:4390 timer@17c20000 reg size


@dataclass(frozen=True)
class RouteRequest:
    gic_compatible: str = GIC_COMPATIBLE
    is_apple_aic: bool = False
    gicd_base: int = GICD_BASE
    gicd_size: int = GICD_SIZE
    gicr_base: int = GICR_BASE
    gicr_size: int = GICR_SIZE
    rdist_index: int = 0
    rdist_affinity_ok: bool = True
    rdist_wake_ok: bool = True
    timer_ppi_cells: tuple = (GIC_PPI, 3, IRQ_TYPE_LEVEL_LOW)
    pmap_ready_after_arm_vm_init: bool = True
    ack_eoi_hook_ready: bool = True
    group0_fiq_delivery_ok: bool = True
    timebase_hz: int = TIMEBASE_FREQ_HZ


@dataclass(frozen=True)
class RoutePlan:
    enabled: bool
    reason: str
    timer_intid: int
    gicr_pe_base: int
    isenabler_pa: int
    isenabler_value: int
    igroupr0_clear_mask: int


def _disabled(reason: str) -> RoutePlan:
    # Safety invariant: any unmet precondition yields zero PPI enable bits and zero group masks.
    return RoutePlan(False, reason, -1, -1, -1, 0, 0)


# ---------------------------------------------------------------------------
# 1. FDT big-endian reg window decode (closed-form vs byte-stream parser)
# ---------------------------------------------------------------------------

def fdt_reg_windows_closed(raw: bytes, addr_cells: int, size_cells: int) -> list[tuple[int, int]]:
    if addr_cells < 1 or size_cells < 1:
        raise ValueError("address/size cells must be >= 1")
    tuple_bytes = (addr_cells + size_cells) * FDT_CELL_BYTES
    if len(raw) % tuple_bytes != 0:
        raise ValueError("reg byte length not a multiple of address+size cells")
    windows = []
    for off in range(0, len(raw), tuple_bytes):
        cells = [
            int.from_bytes(raw[off + 4 * i:off + 4 * (i + 1)], "big")
            for i in range(addr_cells + size_cells)
        ]
        pa = sum(c << (32 * (addr_cells - 1 - i)) for i, c in enumerate(cells[:addr_cells]))
        size = sum(c << (32 * (size_cells - 1 - i)) for i, c in enumerate(cells[addr_cells:]))
        windows.append((pa, size))
    return windows


def fdt_reg_windows_reference(raw: bytes, addr_cells: int, size_cells: int) -> list[tuple[int, int]]:
    if addr_cells < 1 or size_cells < 1:
        raise ValueError("address/size cells must be >= 1")
    stride = (addr_cells + size_cells) * 4
    if len(raw) % stride != 0:
        raise ValueError("reg byte length not a multiple of address+size cells")
    # Parse byte stream by repeated base-256 accumulation (no int.from_bytes).
    cell_values = []
    pos = 0
    while pos < len(raw):
        acc = 0
        for b in raw[pos:pos + 4]:
            acc = acc * 256 + b
        cell_values.append(acc)
        pos += 4
    result = []
    entry_cells = addr_cells + size_cells
    for base_idx in range(0, len(cell_values), entry_cells):
        group = cell_values[base_idx:base_idx + entry_cells]
        # Horner-style left-to-right folding of 32-bit words.
        pa = 0
        for c in group[:addr_cells]:
            pa = pa * (1 << 32) + c
        size = 0
        for c in group[addr_cells:]:
            size = size * (1 << 32) + c
        result.append((pa, size))
    return result


# ---------------------------------------------------------------------------
# 2. MMIO rounded physical spans, interval containment/overlap (page walker vs math)
# ---------------------------------------------------------------------------

def mmio_span_closed(pa: int, size: int, page_size: int) -> tuple[int, int]:
    # Formula from osfmk/arm/io_map.c:95-99,105-115: start_offset = pa - trunc_page(pa), alloc_size = round_page(size + start_offset).
    if page_size <= 0 or (page_size & (page_size - 1)) != 0 or size <= 0 or pa < 0:
        raise ValueError("invalid page_size/size/pa")
    start_offset = pa & (RAPHAEL_PAGE_MASK if page_size == RAPHAEL_PAGE_SIZE else page_size - 1)
    span_start = pa - start_offset
    alloc_size = ((size + start_offset + page_size - 1) // page_size) * page_size
    return (span_start, span_start + alloc_size)


def mmio_span_reference(pa: int, size: int, page_size: int) -> tuple[int, int]:
    # Enumerate concrete pages touched by [pa, pa+size), verify page adjacency, and derive hull interval.
    if page_size <= 0 or (page_size & (page_size - 1)) != 0 or size <= 0 or pa < 0:
        raise ValueError("invalid page_size/size/pa")
    first_page = pa - (pa % page_size)
    last_byte = pa + size - 1
    pages = []
    cursor = first_page
    while cursor <= last_byte:
        pages.append((cursor, cursor + page_size))
        cursor += page_size
    for prev, nxt in zip(pages, pages[1:]):
        if prev[1] != nxt[0]:
            raise ValueError("non-contiguous page mapping")
    return (pages[0][0], pages[-1][1])


def intervals_overlap_closed(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    if a_start > a_end or b_start > b_end or a_start < 0 or b_start < 0:
        raise ValueError("invalid half-open interval")
    return a_start < b_end and b_start < a_end


def intervals_overlap_reference(a_start: int, a_end: int, b_start: int, b_end: int) -> bool:
    # Decompose the union of endpoints into elementary sub-intervals and test strict interior membership in both.
    if a_start > a_end or b_start > b_end or a_start < 0 or b_start < 0:
        raise ValueError("invalid half-open interval")
    cuts = sorted({a_start, a_end, b_start, b_end})
    for lo, hi in zip(cuts, cuts[1:]):
        if lo == hi:
            continue
        mid = (lo + hi) // 2
        in_a = a_start <= mid < a_end
        in_b = b_start <= mid < b_end
        if in_a and in_b:
            return True
    return False


def interval_contains_closed(outer_lo: int, outer_hi: int, inner_lo: int, inner_hi: int) -> bool:
    if outer_lo > outer_hi or inner_lo > inner_hi:
        raise ValueError("invalid interval")
    return outer_lo <= inner_lo and inner_hi <= outer_hi


def interval_contains_reference(outer_lo: int, outer_hi: int, inner_lo: int, inner_hi: int) -> bool:
    # Build elementary sub-segments of [inner_lo, inner_hi) induced by outer boundaries and check each lies in outer.
    if outer_lo > outer_hi or inner_lo > inner_hi:
        raise ValueError("invalid interval")
    if inner_lo == inner_hi:
        return outer_lo <= inner_lo <= outer_hi
    points = sorted({p for p in (outer_lo, outer_hi, inner_lo, inner_hi) if inner_lo <= p <= inner_hi} | {inner_lo, inner_hi})
    for seg_lo, seg_hi in zip(points, points[1:]):
        probe = seg_lo  # half-open segment left endpoint
        if not (outer_lo <= probe and probe + 1 <= outer_hi and seg_hi <= outer_hi):
            return False
    return True


# ---------------------------------------------------------------------------
# 3. GIC register frame/slot address & bank-0 bit models
# ---------------------------------------------------------------------------

def _pe_stride_for_page(page_size: int) -> int:
    if page_size <= 0 or (page_size & (page_size - 1)) != 0 or GICR_PE_STRIDE % page_size != 0:
        raise ValueError("GICR PE stride not a whole multiple of page_size")
    return GICR_PE_STRIDE // page_size


def gicr_pe_base_closed(gicr_base: int, gicr_size: int, rdist_index: int, page_size: int = RAPHAEL_PAGE_SIZE) -> int:
    pages_per_pe = _pe_stride_for_page(page_size)
    if rdist_index < 0 or gicr_size < GICR_PE_STRIDE or rdist_index * GICR_PE_STRIDE + GICR_PE_STRIDE > gicr_size:
        raise ValueError("redistributor index outside GICR reg window")
    page_index = rdist_index * pages_per_pe
    return gicr_base + page_index * page_size


def gicr_pe_base_reference(gicr_base: int, gicr_size: int, rdist_index: int, page_size: int = RAPHAEL_PAGE_SIZE) -> int:
    _pe_stride_for_page(page_size)
    if rdist_index < 0 or gicr_size < GICR_PE_STRIDE:
        raise ValueError("invalid GICR size or redistributor index")
    # Walk whole 128 KiB redistributor windows page by page to locate the target PE base.
    addr = gicr_base
    end_limit = gicr_base + gicr_size
    for _ in range(rdist_index):
        steps = 0
        pe_end = addr + GICR_PE_STRIDE
        while addr < pe_end:
            addr += page_size
            steps += 1
        if steps * page_size != GICR_PE_STRIDE:
            raise ValueError("page walk did not land on next PE boundary")
    if addr < gicr_base or addr + GICR_PE_STRIDE > end_limit:
        raise ValueError("redistributor window exceeds GICR reg range")
    return addr


def gicd_banked_reg_closed(gicd_base: int, gicd_size: int, reg_kind: str, bank_word_index: int) -> int:
    offsets = {
        "igroupr": (GICD_IGROUPR_OFFSET, GICD_IGROUPR_WORD_COUNT),
        "isenabler": (GICD_ISENABLER_OFFSET, GICD_ISENABLER_WORD_COUNT),
        "icenabler": (GICD_ICENABLER_OFFSET, GICD_IGROUPR_WORD_COUNT),
    }
    if reg_kind not in offsets:
        raise ValueError("unknown GICD banked register")
    base_off, word_count = offsets[reg_kind]
    if bank_word_index < 0 or bank_word_index >= word_count:
        raise ValueError("bank word index out of range")
    addr = gicd_base + base_off + bank_word_index * GICD_BANK_WORD_BYTES
    if addr + GICD_BANK_WORD_BYTES > gicd_base + gicd_size:
        raise ValueError("GICD register outside GICD MMIO window")
    return addr


def _build_reference_gic_slots(gicd_base: int, gicd_size: int, gicr_base: int, gicr_size: int) -> list[tuple[int, int, int, str]]:
    # Explicitly enumerate (start_pa, end_pa, access_width, tag) byte intervals for every valid GIC register slot.
    slots = []
    gicd_banks = (
        ("igroupr", GICD_IGROUPR_OFFSET, GICD_IGROUPR_WORD_COUNT),
        ("isenabler", GICD_ISENABLER_OFFSET, GICD_ISENABLER_WORD_COUNT),
        ("icenabler", GICD_ICENABLER_OFFSET, GICD_IGROUPR_WORD_COUNT),
    )
    for kind, base_off, words in gicd_banks:
        for w in range(words):
            s = gicd_base + base_off + w * GICD_BANK_WORD_BYTES
            if s + GICD_BANK_WORD_BYTES <= gicd_base + gicd_size:
                slots.append((s, s + GICD_BANK_WORD_BYTES, GICD_BANK_WORD_BYTES, f"gicd_{kind}_{w}"))
    if gicr_size % GICR_PE_STRIDE != 0:
        # Partial trailing redistributor: still allow only slots that fit whole inside GICR window.
        pe_bases = []
        b = gicr_base
        while b + GICR_PE_STRIDE <= gicr_base + gicr_size:
            pe_bases.append(b)
            b += GICR_PE_STRIDE
    else:
        pe_bases = [gicr_base + i * GICR_PE_STRIDE for i in range(gicr_size // GICR_PE_STRIDE)]
    for pe_base in pe_bases:
        for rd_off, width, tag in (
            (GICR_CTLR_OFFSET, 4, "gicr_ctlr"),
            (GICR_TYPER_OFFSET, 8, "gicr_typer"),
            (GICR_WAKER_OFFSET, 4, "gicr_waker"),
        ):
            if rd_off + width <= GICR_RD_FRAME_SIZE:
                slots.append((pe_base + rd_off, pe_base + rd_off + width, width, tag))
        for sgi_off, tag in (
            (GICR_IGROUPR0_SGI_OFFSET, "gicr_igroupr0"),
            (GICR_ISENABLER0_SGI_OFFSET, "gicr_isenabler0"),
            (GICR_ICENABLER0_SGI_OFFSET, "gicr_icenabler0"),
        ):
            s = pe_base + GICR_SGI_FRAME_OFFSET + sgi_off
            if s + 4 <= pe_base + GICR_PE_STRIDE:
                slots.append((s, s + 4, 4, tag))
    return slots


def _reference_find_slot(slots: list[tuple[int, int, int, str]], pa: int, width: int) -> int:
    if pa < 0 or width <= 0:
        raise ValueError("invalid MMIO access address/width")
    for start_pa, end_pa, slot_width, _tag in slots:
        if pa == start_pa and width == slot_width and end_pa - start_pa == slot_width:
            return start_pa
    raise ValueError("unaligned, mis-sized or non-register MMIO slot access")


def gicd_banked_reg_reference(gicd_base: int, gicd_size: int, reg_kind: str, bank_word_index: int) -> int:
    tag_prefix = {"igroupr": "gicd_igroupr_", "isenabler": "gicd_isenabler_", "icenabler": "gicd_icenabler_"}.get(reg_kind)
    if tag_prefix is None:
        raise ValueError("unknown GICD banked register")
    target_tag = f"{tag_prefix}{bank_word_index}"
    slots = _build_reference_gic_slots(gicd_base, gicd_size, 0, 0)
    matching = [s for s in slots if s[3] == target_tag]
    if not matching:
        raise ValueError("bank word index out of range or window too small")
    start_pa, end_pa, _w, _t = matching[0]
    return _reference_find_slot(slots, start_pa, end_pa - start_pa)


def gicr_rd_reg_closed(gicr_base: int, gicr_size: int, rdist_index: int, rd_offset: int, width: int) -> int:
    allowed = {
        (GICR_CTLR_OFFSET, 4): "gicr_ctlr",
        (GICR_TYPER_OFFSET, 8): "gicr_typer",
        (GICR_WAKER_OFFSET, 4): "gicr_waker",
    }
    if (rd_offset, width) not in allowed:
        raise ValueError("unaligned or unsupported GICR RD access")
    pe_base = gicr_pe_base_closed(gicr_base, gicr_size, rdist_index)
    return pe_base + rd_offset


def gicr_rd_reg_reference(gicr_base: int, gicr_size: int, rdist_index: int, rd_offset: int, width: int) -> int:
    if rdist_index < 0:
        raise ValueError("negative redistributor index")
    try:
        pe_base = gicr_pe_base_reference(gicr_base, gicr_size, rdist_index)
    except ValueError:
        raise ValueError("redistributor outside GICR window") from None
    tag_map = {(GICR_CTLR_OFFSET, 4): "gicr_ctlr", (GICR_TYPER_OFFSET, 8): "gicr_typer", (GICR_WAKER_OFFSET, 4): "gicr_waker"}
    target_tag = tag_map.get((rd_offset, width))
    if target_tag is None:
        raise ValueError("unsupported RD register/width")
    slots = _build_reference_gic_slots(0, 0, gicr_base, gicr_size)
    matching = [s for s in slots if s[3] == target_tag and s[0] == pe_base + rd_offset]
    if not matching:
        raise ValueError("RD slot not present in PE window")
    return _reference_find_slot(matching, pe_base + rd_offset, width)


def gicr_sgi_bank0_reg_closed(gicr_base: int, gicr_size: int, rdist_index: int, offset_in_pe: int, width: int = 4) -> int:
    sgi_bank0_offsets = {
        GICR_SGI_FRAME_OFFSET + GICR_IGROUPR0_SGI_OFFSET: "igroupr0",
        GICR_SGI_FRAME_OFFSET + GICR_ISENABLER0_SGI_OFFSET: "isenabler0",
        GICR_SGI_FRAME_OFFSET + GICR_ICENABLER0_SGI_OFFSET: "icenabler0",
    }
    if width != 4 or offset_in_pe not in sgi_bank0_offsets:
        raise ValueError("only GICR SGI bank-0 32-bit register slots exist for INTIDs 0..31")
    pe_base = gicr_pe_base_closed(gicr_base, gicr_size, rdist_index)
    return pe_base + offset_in_pe


def gicr_sgi_bank0_reg_reference(gicr_base: int, gicr_size: int, rdist_index: int, offset_in_pe: int, width: int = 4) -> int:
    if rdist_index < 0:
        raise ValueError("negative redistributor index")
    pe_base = gicr_pe_base_reference(gicr_base, gicr_size, rdist_index)
    tag_names = {
        GICR_SGI_FRAME_OFFSET + GICR_IGROUPR0_SGI_OFFSET: "gicr_igroupr0",
        GICR_SGI_FRAME_OFFSET + GICR_ISENABLER0_SGI_OFFSET: "gicr_isenabler0",
        GICR_SGI_FRAME_OFFSET + GICR_ICENABLER0_SGI_OFFSET: "gicr_icenabler0",
    }
    target_tag = tag_names.get(offset_in_pe)
    if target_tag is None or width != 4:
        raise ValueError("not a bank-0 SGI register slot")
    slots = [s for s in _build_reference_gic_slots(0, 0, gicr_base, gicr_size) if s[3] == target_tag and s[0] == pe_base + offset_in_pe]
    if not slots:
        raise ValueError("SGI slot outside GICR window")
    return _reference_find_slot(slots, pe_base + offset_in_pe, width)


def banked_isenabler_closed(gicr_base: int, gicr_size: int, rdist_index: int, intid: int) -> tuple[int, int]:
    if intid < 0 or intid >= BANKED_INTID_COUNT:
        raise ValueError("banked SGI/PPI register only covers INTIDs 0..31")
    pa = gicr_sgi_bank0_reg_closed(
        gicr_base, gicr_size, rdist_index,
        GICR_SGI_FRAME_OFFSET + GICR_ISENABLER0_SGI_OFFSET,
    )
    return (pa, 1 << intid)


def banked_isenabler_reference(gicr_base: int, gicr_size: int, rdist_index: int, intid: int) -> tuple[int, int]:
    # Precompute 32 single-bit masks by repeated doubling and select by index after interval-slot resolution.
    masks = []
    bit_val = 1
    for _ in range(BANKED_INTID_COUNT):
        masks.append(bit_val)
        bit_val *= 2
    if intid < 0 or intid >= len(masks):
        raise ValueError("banked INTID out of range")
    pa = gicr_sgi_bank0_reg_reference(
        gicr_base, gicr_size, rdist_index,
        GICR_SGI_FRAME_OFFSET + GICR_ISENABLER0_SGI_OFFSET,
    )
    return (pa, masks[intid])


# ---------------------------------------------------------------------------
# 4. PPI/SPI INTID cells encode/decode (arithmetic vs FDT byte/table parser)
# ---------------------------------------------------------------------------

def intid_from_cells_closed(cells: tuple[int, ...]) -> tuple[int, int, int]:
    if len(cells) < INTC_INTERRUPT_CELLS:
        raise ValueError("at least 3 interrupt cells required (irq-gic-v3.c:1626-1627)")
    kind, num, flags = cells[0], cells[1], cells[2]
    if kind == GIC_PPI:
        if not (PPI_CELL_MIN <= num <= PPI_CELL_MAX):
            raise ValueError("PPI cell1 outside binding [0-15]")
        intid = PPI_INTID_BASE + num
    elif kind == GIC_SPI:
        if not (SPI_CELL_MIN <= num <= SPI_CELL_MAX):
            raise ValueError("SPI cell1 outside binding [0-987]")
        intid = SPI_INTID_BASE + num
    else:
        raise ValueError("unsupported/reserved interrupt type cell0")
    return (intid, kind, flags & IRQ_TYPE_SENSE_MASK)


def encode_fdt_cells_reference(kind: int, num: int, flags: int) -> bytes:
    # Build a 3-cell 12-byte big-endian FDT interrupt specifier via divmod byte emission.
    out = bytearray()
    for value in (kind, num, flags):
        if value < 0 or value >= (1 << 32):
            raise ValueError("cell value does not fit u32")
        bytes_le = []
        rem = value
        for _ in range(4):
            rem, r = divmod(rem, 256)
            bytes_le.append(r)
        for b in reversed(bytes_le):
            out.append(b)
    return bytes(out)


def intid_from_fdt_bytes_reference(raw: bytes) -> tuple[int, int, int]:
    # Independent FDT parser: require exact 3-cell byte length, decode via byte shifts, look up prebuilt tables.
    expected_bytes = INTC_INTERRUPT_CELLS * FDT_CELL_BYTES
    if len(raw) != expected_bytes:
        raise ValueError("FDT specifier byte length mismatch for #interrupt-cells=3")
    vals = []
    for cell_idx in range(INTC_INTERRUPT_CELLS):
        chunk = raw[cell_idx * 4:(cell_idx + 1) * 4]
        v = (chunk[0] << 24) | (chunk[1] << 16) | (chunk[2] << 8) | chunk[3]
        vals.append(v)
    kind, num, flags = vals
    ppi_table = {n: PPI_INTID_BASE + n for n in range(PPI_CELL_MIN, PPI_CELL_MAX + 1)}
    spi_table = {n: SPI_INTID_BASE + n for n in range(SPI_CELL_MIN, SPI_CELL_MAX + 1)}
    if kind == GIC_PPI and num in ppi_table:
        return (ppi_table[num], GIC_PPI, flags & 0x0F)
    if kind == GIC_SPI and num in spi_table:
        return (spi_table[num], GIC_SPI, flags & 0x0F)
    raise ValueError("reserved/unsupported type or out-of-range cell1")


def group_index_closed(igroupr_word: int, intid: int) -> int:
    # IGROUPR bit 1 = Group 1 (irq-gic-v3.c:1317-1319 writes ~0 for Group 1), bit 0 = Group 0.
    if not (0 <= intid < BANKED_INTID_COUNT):
        raise ValueError("intid not in IGROUPR0 bank")
    return (igroupr_word >> intid) & 1


def group_index_reference(igroupr_word: int, intid: int) -> int:
    labels = []
    mask = 1
    for _ in range(BANKED_INTID_COUNT):
        labels.append(GROUP1_IRO_MASK_BIT if (igroupr_word & mask) else 0)
        mask += mask
    if intid < 0 or intid >= len(labels):
        raise ValueError("intid not in IGROUPR0 bank")
    return labels[intid]


def igroupr_clear_bit_closed(igroupr_word: int, intid: int) -> int:
    if not (0 <= intid < BANKED_INTID_COUNT):
        raise ValueError("intid not in IGROUPR0 bank")
    return igroupr_word & ~(1 << intid)


def igroupr_clear_bit_reference(igroupr_word: int, intid: int) -> int:
    if not (0 <= intid < BANKED_INTID_COUNT):
        raise ValueError("intid not in IGROUPR0 bank")
    # Rebuild the 32-bit word bit-by-bit from a per-bit flag list with target index forced to 0 (Group 0).
    bit_flags = [1 if (igroupr_word & (1 << i)) else 0 for i in range(BANKED_INTID_COUNT)]
    bit_flags[intid] = 0
    value = 0
    for flag in reversed(bit_flags):
        value = value * 2 + flag
    return value


# ---------------------------------------------------------------------------
# 5. XNU ADT native little-endian u64 reg decode (pe_identify_machine vs pe_fiq.c)
# ---------------------------------------------------------------------------

def xnu_pic_timer_pa_closed(reg_bytes: bytes, soc_phys: int) -> tuple[int, int]:
    # pe_identify_machine.c:202 soc_phys==0 fails; :209/:220 read two uintptr_t (u64 LE) words.
    if soc_phys == 0 or len(reg_bytes) < PIC_ADT_REG_TUPLE_BYTES:
        raise ValueError("soc_phys==0 or reg property smaller than two u64 words")
    off = int.from_bytes(reg_bytes[0:8], "little")
    length = int.from_bytes(reg_bytes[8:16], "little")
    return (soc_phys + off, length)


def xnu_pic_timer_pa_reference(reg_bytes: bytes, soc_phys: int) -> tuple[int, int]:
    if soc_phys == 0 or len(reg_bytes) < 16:
        raise ValueError("soc_phys==0 or short reg property")
    words = []
    for base in (0, 8):
        chunk = reg_bytes[base:base + 8]
        acc = 0
        for idx, byte in enumerate(chunk):
            acc += byte * (256 ** idx)
        words.append(acc)
    return (soc_phys + words[0], words[1])


def pe_fiq_gic_pa_closed(reg_bytes: bytes, soc_phys: int) -> tuple[int, int, int, int]:
    # pe_fiq.c:95-104 checks prop_size < 4*sizeof(uint64_t) -> panic, then reads u64 LE words [0..3], :107,114 adds soc_base_phys.
    if len(reg_bytes) < GIC_FIQ_ADT_REG_MIN_BYTES:
        raise ValueError("reg property smaller than 32 bytes")
    w = [int.from_bytes(reg_bytes[XNU_U64_BYTES * i:XNU_U64_BYTES * (i + 1)], "little") for i in range(GIC_FIQ_ADT_REG_U64_WORDS)]
    return (soc_phys + w[0], w[1], soc_phys + w[2], w[3])


def pe_fiq_gic_pa_reference(reg_bytes: bytes, soc_phys: int) -> tuple[int, int, int, int]:
    if len(reg_bytes) < 32:
        raise ValueError("reg property smaller than 32 bytes")
    u64s = []
    for i in range(4):
        chunk = reg_bytes[8 * i:8 * (i + 1)]
        val = 0
        shift = 0
        for byte in chunk:
            val |= byte << shift
            shift += 8
        u64s.append(val)
    return (soc_phys + u64s[0], u64s[1], soc_phys + u64s[2], u64s[3])


def encode_u64_le_words_reference(words: list[int]) -> bytes:
    out = bytearray()
    for w in words:
        if w < 0 or w >= (1 << 64):
            raise ValueError("word does not fit u64")
        q = w
        for _ in range(XNU_U64_BYTES):
            out.append(q % 256)
            q //= 256
    return bytes(out)


def xnu_cpu_timebase_closed(raw: bytes) -> int:
    # pe_identify_machine.c:76-80: size == 8 -> uint64 LE else uint32 LE.
    if len(raw) == CPU_TIMEBASE_U64_PROP_BYTES:
        return int.from_bytes(raw, "little")
    if len(raw) < 4:
        raise ValueError("timebase-frequency property shorter than u32")
    return int.from_bytes(raw[:4], "little")


def xnu_cpu_timebase_reference(raw: bytes) -> int:
    if len(raw) == CPU_TIMEBASE_U64_PROP_BYTES:
        return sum(b << (8 * i) for i, b in enumerate(raw))
    if len(raw) < 4:
        raise ValueError("short timebase-frequency property")
    val = 0
    for shift, b in zip((24, 16, 8, 0), reversed(raw[:4])):
        val |= b << shift
    return val


# ---------------------------------------------------------------------------
# 6. GICD/GICR mapped window coverage model (for gPicBase/mapping length checks)
# ---------------------------------------------------------------------------

def gic_mapped_windows_closed(
    gicd_pa: int, gicd_size: int, gicr_pa: int, gicr_size: int,
    mapped_gicr_size: int | None = None, rdist_index: int = 0,
    page_size: int = RAPHAEL_PAGE_SIZE,
) -> tuple[bool, bool, bool, bool]:
    eff_mapped_gicr = gicr_size if mapped_gicr_size is None else mapped_gicr_size
    d_span = mmio_span_closed(gicd_pa, gicd_size, page_size)
    r_span = mmio_span_closed(gicr_pa, eff_mapped_gicr, page_size)
    overlap = intervals_overlap_closed(d_span[0], d_span[1], r_span[0], r_span[1])
    covers_d = interval_contains_closed(d_span[0], d_span[1], gicd_pa, gicd_pa + gicd_size)
    pe_lo = gicr_pa + rdist_index * GICR_PE_STRIDE
    pe_hi = pe_lo + GICR_PE_STRIDE
    covers_pe = interval_contains_closed(r_span[0], r_span[1], pe_lo, pe_hi) and 0 <= rdist_index
    all_ok = (not overlap) and covers_d and covers_pe
    return (not overlap, covers_d, covers_pe, all_ok)


def gic_mapped_windows_reference(
    gicd_pa: int, gicd_size: int, gicr_pa: int, gicr_size: int,
    mapped_gicr_size: int | None = None, rdist_index: int = 0,
    page_size: int = RAPHAEL_PAGE_SIZE,
) -> tuple[bool, bool, bool, bool]:
    eff_mapped_gicr = gicr_size if mapped_gicr_size is None else mapped_gicr_size
    d_span = mmio_span_reference(gicd_pa, gicd_size, page_size)
    r_span = mmio_span_reference(gicr_pa, eff_mapped_gicr, page_size)
    overlap = intervals_overlap_reference(d_span[0], d_span[1], r_span[0], r_span[1])
    covers_d = interval_contains_reference(d_span[0], d_span[1], gicd_pa, gicd_pa + gicd_size)
    pe_lo = gicr_pa + rdist_index * GICR_PE_STRIDE
    pe_hi = pe_lo + GICR_PE_STRIDE
    covers_pe = interval_contains_reference(r_span[0], r_span[1], pe_lo, pe_hi) and 0 <= rdist_index
    all_ok = (not overlap) and covers_d and covers_pe
    return (not overlap, covers_d, covers_pe, all_ok)


# ---------------------------------------------------------------------------
# 7. Proposed minimal enable path planner (closed-form gates vs state machine)
# ---------------------------------------------------------------------------

_ROUTE_STAGES = (
    "compatible", "windows", "pmap", "redist", "timebase", "ppi", "hook", "group0_fiq",
)


def _route_intid_plan(req: RouteRequest) -> int:
    decoded = intid_from_cells_closed(req.timer_ppi_cells)
    if decoded[1] != GIC_PPI:
        raise ValueError("timer interrupt must be PPI type")
    if decoded[2] not in (IRQ_TYPE_LEVEL_HIGH, IRQ_TYPE_LEVEL_LOW):
        raise ValueError("arch timer PPI must be level triggered")
    return decoded[0]


def plan_gic_timer_route_closed(req: RouteRequest) -> RoutePlan:
    if req.gic_compatible != GIC_COMPATIBLE or req.is_apple_aic:
        return _disabled("not_gicv3")
    windows_ok = False
    try:
        gicr_pe_base_closed(req.gicr_base, req.gicr_size, req.rdist_index)
        windows_ok = not intervals_overlap_closed(
            req.gicd_base, req.gicd_base + req.gicd_size,
            req.gicr_base, req.gicr_base + req.gicr_size,
        ) and req.gicd_size > 0 and req.gicr_size > 0
    except ValueError:
        windows_ok = False
    if not windows_ok:
        return _disabled("bad_mmio_windows")
    if not req.pmap_ready_after_arm_vm_init:
        return _disabled("pmap_not_ready")
    if not (req.rdist_affinity_ok and req.rdist_wake_ok):
        return _disabled("redist_not_ready")
    if req.timebase_hz <= 0:
        return _disabled("bad_timebase")
    try:
        intid = _route_intid_plan(req)
        pe_base = gicr_pe_base_closed(req.gicr_base, req.gicr_size, req.rdist_index)
        isen_pa = gicr_sgi_bank0_reg_closed(
            req.gicr_base, req.gicr_size, req.rdist_index,
            GICR_SGI_FRAME_OFFSET + GICR_ISENABLER0_SGI_OFFSET,
        )
    except ValueError:
        return _disabled("bad_timer_ppi")
    if not req.ack_eoi_hook_ready:
        return _disabled("no_ack_eoi_hook")
    if not req.group0_fiq_delivery_ok:
        return _disabled("group0_fiq_unverified")
    return RoutePlan(
        enabled=True,
        reason="ok",
        timer_intid=intid,
        gicr_pe_base=pe_base,
        isenabler_pa=isen_pa,
        isenabler_value=1 << intid,
        igroupr0_clear_mask=1 << intid,
    )


def plan_gic_timer_route_reference(req: RouteRequest) -> RoutePlan:
    # Explicit stage-table state machine: each stage produces a verdict record; first failing stage terminates.
    state = "init"
    outcomes: dict[str, tuple[bool, str]] = {}

    # Stage 1: compatible
    c_ok = (req.gic_compatible == GIC_COMPATIBLE) and (not req.is_apple_aic)
    outcomes["compatible"] = (c_ok, "not_gicv3")
    state = "compatible" if c_ok else "failed"

    # Stage 2: windows
    w_ok = False
    if state != "failed":
        try:
            lo_d = req.gicd_base
            hi_d = req.gicd_size + lo_d
            lo_r = req.gicr_base
            hi_r = req.gicr_size + lo_r
            no_ov = not intervals_overlap_reference(lo_d, hi_d, lo_r, hi_r)
            pe_ok = interval_contains_reference(
                lo_r, hi_r,
                gicr_pe_base_reference(req.gicr_base, req.gicr_size, req.rdist_index),
                gicr_pe_base_reference(req.gicr_base, req.gicr_size, req.rdist_index) + GICR_PE_STRIDE,
            ) and req.gicd_size > 0 and req.gicr_size > 0
            w_ok = no_ov and pe_ok
        except ValueError:
            w_ok = False
        outcomes["windows"] = (w_ok, "bad_mmio_windows")
        state = "windows" if w_ok else "failed"

    # Stage 3: pmap (ml_io_map availability after arm_vm_init/pmap_bootstrap)
    if state != "failed":
        outcomes["pmap"] = (bool(req.pmap_ready_after_arm_vm_init), "pmap_not_ready")
        state = "pmap" if req.pmap_ready_after_arm_vm_init else "failed"

    # Stage 4: redistributor affinity/wake
    if state != "failed":
        r_ok = all([req.rdist_affinity_ok, req.rdist_wake_ok])
        outcomes["redist"] = (r_ok, "redist_not_ready")
        state = "redist" if r_ok else "failed"

    # Stage 5: timebase
    if state != "failed":
        t_ok = req.timebase_hz > 0
        outcomes["timebase"] = (t_ok, "bad_timebase")
        state = "timebase" if t_ok else "failed"

    # Stage 6: PPI decode and register slot resolution via reference byte parser and interval slot table
    decoded_ref = None
    pe_base_ref = -1
    isen_pa_ref = -1
    p_ok = False
    if state != "failed":
        try:
            raw = encode_fdt_cells_reference(*req.timer_ppi_cells[:3]) if len(req.timer_ppi_cells) >= 3 else b""
            decoded_ref = intid_from_fdt_bytes_reference(raw)
            sense = decoded_ref[2]
            if decoded_ref[1] == GIC_PPI and sense in (IRQ_TYPE_LEVEL_HIGH, IRQ_TYPE_LEVEL_LOW):
                pe_base_ref = gicr_pe_base_reference(req.gicr_base, req.gicr_size, req.rdist_index)
                isen_pa_ref = gicr_sgi_bank0_reg_reference(
                    req.gicr_base, req.gicr_size, req.rdist_index,
                    GICR_SGI_FRAME_OFFSET + GICR_ISENABLER0_SGI_OFFSET,
                )
                p_ok = True
        except ValueError:
            p_ok = False
        outcomes["ppi"] = (p_ok, "bad_timer_ppi")
        state = "ppi" if p_ok else "failed"

    # Stage 7: ACK/EOI hook
    if state != "failed":
        outcomes["hook"] = (bool(req.ack_eoi_hook_ready), "no_ack_eoi_hook")
        state = "hook" if req.ack_eoi_hook_ready else "failed"

    # Stage 8: Group 0 FIQ delivery verified
    if state != "failed":
        outcomes["group0_fiq"] = (bool(req.group0_fiq_delivery_ok), "group0_fiq_unverified")
        state = "group0_fiq" if req.group0_fiq_delivery_ok else "failed"

    for stage_name in _ROUTE_STAGES:
        if stage_name not in outcomes:
            break
        ok, reason = outcomes[stage_name]
        if not ok:
            return _disabled(reason)

    assert state == "group0_fiq" and decoded_ref is not None
    intid = decoded_ref[0]
    # Reference single-bit mask built by repeated doubling in a bit-position loop.
    mask_bits = 1
    for _ in range(intid):
        mask_bits *= 2
    # isenabler_value and igroupr0_clear_mask are both the single bit for INTID (enable bit / IGROUPR bit to clear).
    return RoutePlan(True, "ok", intid, pe_base_ref, isen_pa_ref, mask_bits, mask_bits)


# ---------------------------------------------------------------------------
# Test suite
# ---------------------------------------------------------------------------

class GicTimerRouteModelTest(unittest.TestCase):
    def assert_both_ok(self, closed_fn, ref_fn, *args):
        self.assertEqual(closed_fn(*args), ref_fn(*args))

    def assert_both_err(self, closed_fn, ref_fn, *args):
        with self.assertRaises(ValueError):
            closed_fn(*args)
        with self.assertRaises(ValueError):
            ref_fn(*args)

    def assert_cells_consistent(self, cells):
        try:
            expected = intid_from_cells_closed(cells)
        except ValueError:
            with self.assertRaises(ValueError):
                intid_from_cells_closed(cells)
            if len(cells) < 3:
                with self.assertRaises(ValueError):
                    intid_from_fdt_bytes_reference(b"\x00" * (len(cells) * 4))
            else:
                with self.assertRaises(ValueError):
                    intid_from_fdt_bytes_reference(encode_fdt_cells_reference(*cells[:3]))
            return
        raw = encode_fdt_cells_reference(*cells[:3])
        got_ref = intid_from_fdt_bytes_reference(raw)
        self.assertEqual(expected, got_ref)

    def test_dts_intc_windows_decode_from_fdt_bytes(self):
        # Build the exact 32-byte FDT reg byte stream from DTS <0x0 0x17a00000 0x0 0x10000>, <0x0 0x17a60000 0x0 0x100000>.
        raw = b""
        for w in (0x0, 0x17A00000, 0x0, 0x10000, 0x0, 0x17A60000, 0x0, 0x100000):
            raw += w.to_bytes(4, "big")
        self.assertEqual(len(raw), 32)
        closed = fdt_reg_windows_closed(raw, SOC_ADDRESS_CELLS, SOC_SIZE_CELLS)
        ref = fdt_reg_windows_reference(raw, SOC_ADDRESS_CELLS, SOC_SIZE_CELLS)
        self.assertEqual(closed, ref)
        self.assertEqual(closed, [(GICD_BASE, GICD_SIZE), (GICR_BASE, GICR_SIZE)])
        # Root and soc bus offsets: soc ranges identity offset keeps PAs unchanged.
        shifted = fdt_reg_windows_closed(raw, SOC_ADDRESS_CELLS + 0, SOC_SIZE_CELLS)
        self.assertEqual(shifted, closed)
        # Malformed byte lengths must fail in both decoders; empty reg yields empty list in both.
        self.assert_both_ok(fdt_reg_windows_closed, fdt_reg_windows_reference, b"", 2, 2)
        self.assertEqual(fdt_reg_windows_closed(b"", ROOT_ADDRESS_CELLS, ROOT_SIZE_CELLS), [])
        for bad in (raw[:-4], raw + b"\x00", raw + b"\x00" * 8, b"\x00" * 33):
            self.assert_both_err(fdt_reg_windows_closed, fdt_reg_windows_reference, bad, 2, 2)
        self.assert_both_err(fdt_reg_windows_closed, fdt_reg_windows_reference, raw, 0, 2)
        # Root identity bus offset (soc ranges = <0 0 0 0 0x10 0>) keeps PAs unchanged.
        self.assertEqual(SOC_RANGES_IDENTITY_OFFSET, 0)
        self.assert_both_ok(
            fdt_reg_windows_closed, fdt_reg_windows_reference,
            raw, SOC_ADDRESS_CELLS, SOC_SIZE_CELLS,
        )

    def test_gic_windows_non_overlap_and_within_dts_reg(self):
        self.assert_both_ok(
            intervals_overlap_closed, intervals_overlap_reference,
            GICD_BASE, GICD_BASE + GICD_SIZE, GICR_BASE, GICR_BASE + GICR_SIZE,
        )
        self.assertFalse(intervals_overlap_closed(GICD_BASE, GICD_BASE + GICD_SIZE, GICR_BASE, GICR_BASE + GICR_SIZE))
        self.assertTrue(interval_contains_closed(GICR_BASE, GICR_BASE + GICR_SIZE, GICR_BASE, GICR_BASE + GICR_DTS_COMMENT_REDIST_COUNT * GICR_PE_STRIDE))
        self.assertEqual(GICR_DTS_COMMENT_REDIST_COUNT * GICR_PE_STRIDE, GICR_SIZE)
        # Redistributor 0..7 windows mutually disjoint and inside DTS GICR span.
        pe_spans = []
        for idx in range(GICR_DTS_COMMENT_REDIST_COUNT):
            self.assert_both_ok(gicr_pe_base_closed, gicr_pe_base_reference, GICR_BASE, GICR_SIZE, idx, RAPHAEL_PAGE_SIZE)
            pe_base = gicr_pe_base_closed(GICR_BASE, GICR_SIZE, idx)
            self.assertTrue(interval_contains_reference(GICR_BASE, GICR_BASE + GICR_SIZE, pe_base, pe_base + GICR_PE_STRIDE))
            pe_spans.append((pe_base, pe_base + GICR_PE_STRIDE))
        for i, (alo, ahi) in enumerate(pe_spans):
            for blo, bhi in pe_spans[i + 1:]:
                self.assertFalse(intervals_overlap_reference(alo, ahi, blo, bhi))
        # MMIO timer frame (arm,armv7-timer-mem) also disjoint from GICD/GICR.
        self.assertFalse(intervals_overlap_closed(GICD_BASE, GICD_BASE + GICD_SIZE, MMIO_TIMER_BASE, MMIO_TIMER_BASE + MMIO_TIMER_SIZE))
        self.assertFalse(intervals_overlap_closed(GICR_BASE, GICR_BASE + GICR_SIZE, MMIO_TIMER_BASE, MMIO_TIMER_BASE + MMIO_TIMER_SIZE))

    def test_mmio_span_page_rounding_boundary_matrix(self):
        for page_size in (RAPHAEL_PAGE_SIZE, PAGE_SIZE_4K):
            self.assertGreaterEqual(page_size, 0x1000)
            bases = [GICD_BASE, GICR_BASE, GICR_BASE + 3 * GICR_PE_STRIDE, GICR_BASE + 0x1234]
            deltas = (-PAGE_OFFSET_UNIT, -1, 0, 1, 3, PAGE_OFFSET_UNIT)
            for base in bases:
                for boundary in (base, (base // page_size) * page_size):
                    for d in deltas:
                        pa = boundary + d
                        for size in (4, 16, page_size - 4, page_size, page_size + 4, GICD_SIZE, GICR_SIZE):
                            if pa < 0:
                                continue
                            self.assert_both_ok(mmio_span_closed, mmio_span_reference, pa, size, page_size)
            # Containment of requested interval inside mapped span across page offsets.
            for pa_off in (0, 4, page_size - 4, page_size - 1, page_size, page_size + 4):
                pa = GICR_BASE + pa_off
                lo, hi = mmio_span_closed(pa, GICR_SIZE, page_size)
                rlo, rhi = mmio_span_reference(pa, GICR_SIZE, page_size)
                self.assertTrue(interval_contains_closed(lo, hi, pa, pa + GICR_SIZE))
                self.assertTrue(interval_contains_reference(rlo, rhi, pa, pa + GICR_SIZE))

    def test_gicd_banked_registers_alignment_and_boundaries(self):
        for kind in ("isenabler", "icenabler", "igroupr"):
            for word in (0, 1, 15, 30, 31):
                self.assert_both_ok(gicd_banked_reg_closed, gicd_banked_reg_reference, GICD_BASE, GICD_SIZE, kind, word)
            for bad_word in (-4, -1, 32, 33):
                self.assert_both_err(gicd_banked_reg_closed, gicd_banked_reg_reference, GICD_BASE, GICD_SIZE, kind, bad_word)
        # Boundary offsets relative to GICD window end and base: closed-form interval math vs page/containment reference.
        for d in (-4, -1, 0, 1, 4, GICD_SIZE - 4, GICD_SIZE - 1, GICD_SIZE, GICD_SIZE + 4):
            addr = GICD_BASE + d
            c = interval_contains_closed(GICD_BASE, GICD_BASE + GICD_SIZE, addr, addr + 4)
            r = interval_contains_reference(GICD_BASE, GICD_BASE + GICD_SIZE, addr, addr + 4)
            self.assertEqual(c, r)
        self.assert_both_err(gicd_banked_reg_closed, gicd_banked_reg_reference, GICD_BASE, GICD_SIZE, "unknown", 0)

    def test_gicr_rd_registers_64bit_alignment_and_pe_stride(self):
        for rdist_index in range(GICR_DTS_COMMENT_REDIST_COUNT):
            self.assert_both_ok(gicr_rd_reg_closed, gicr_rd_reg_reference, GICR_BASE, GICR_SIZE, rdist_index, GICR_TYPER_OFFSET, 8)
            self.assert_both_ok(gicr_rd_reg_closed, gicr_rd_reg_reference, GICR_BASE, GICR_SIZE, rdist_index, GICR_WAKER_OFFSET, 4)
            self.assert_both_ok(gicr_rd_reg_closed, gicr_rd_reg_reference, GICR_BASE, GICR_SIZE, rdist_index, GICR_CTLR_OFFSET, 4)
            # Expected numeric offsets match VMAPPLE.h standard GICv3 offsets (0x08, 0x14, 0x00).
            self.assertEqual(
                gicr_rd_reg_closed(GICR_BASE, GICR_SIZE, rdist_index, GICR_TYPER_OFFSET, 8),
                GICR_BASE + rdist_index * 0x20000 + 0x08,
            )
        # Misaligned 64-bit TYPER access at +0x04/+0x0C/+0x09, wrong width on WAKER, cross-frame and out-of-range indices.
        for bad_off, bad_w in (
            (0x04, 8), (0x0C, 8), (0x09, 8), (0x0A, 8),
            (GICR_WAKER_OFFSET, 8), (GICR_WAKER_OFFSET + 1, 4), (GICR_WAKER_OFFSET + 2, 4),
            (GICR_TYPER_OFFSET, 4), (GICR_RD_FRAME_SIZE, 4), (GICR_RD_FRAME_SIZE - 2, 4),
            (0x10080, 4), (-4, 4),
        ):
            self.assert_both_err(gicr_rd_reg_closed, gicr_rd_reg_reference, GICR_BASE, GICR_SIZE, 0, bad_off, bad_w)
        for bad_idx in (-1, GICR_DTS_COMMENT_REDIST_COUNT, GICR_DTS_COMMENT_REDIST_COUNT + 1):
            self.assert_both_err(gicr_rd_reg_closed, gicr_rd_reg_reference, GICR_BASE, GICR_SIZE, bad_idx, GICR_WAKER_OFFSET, 4)
        # Reduced GICR window (e.g. only 2 redistributors mapped) rejects PE index 2 in both.
        for bad_idx in (2, 7):
            self.assert_both_err(gicr_rd_reg_closed, gicr_rd_reg_reference, GICR_BASE, 2 * GICR_PE_STRIDE, bad_idx, GICR_WAKER_OFFSET, 4)

    def test_gicr_sgi_bank0_slots_and_sgi_vs_rd_offset_trap(self):
        expected_isen_pa = GICR_BASE + GICR_ISENABLER0_SGI_OFFSET + GICR_SGI_FRAME_OFFSET  # 0x17a60100 + 0x10000
        for rdist_index in range(GICR_DTS_COMMENT_REDIST_COUNT):
            for off in (
                GICR_SGI_FRAME_OFFSET + GICR_IGROUPR0_SGI_OFFSET,
                GICR_SGI_FRAME_OFFSET + GICR_ISENABLER0_SGI_OFFSET,
                GICR_SGI_FRAME_OFFSET + GICR_ICENABLER0_SGI_OFFSET,
            ):
                self.assert_both_ok(gicr_sgi_bank0_reg_closed, gicr_sgi_bank0_reg_reference, GICR_BASE, GICR_SIZE, rdist_index, off, 4)
        self.assertEqual(
            gicr_sgi_bank0_reg_closed(GICR_BASE, GICR_SIZE, 0, GICR_SGI_FRAME_OFFSET + GICR_ISENABLER0_SGI_OFFSET),
            expected_isen_pa,
        )
        # RD-relative 0x80/0x100 mistaken as SGI offset, SGI bank 1 (+4 on ISENABLER0), unaligned byte offsets all rejected.
        for bad_off, bad_w in (
            (GICR_IGROUPR0_SGI_OFFSET, 4),
            (GICR_ISENABLER0_SGI_OFFSET, 4),
            (GICR_SGI_FRAME_OFFSET + GICR_ISENABLER0_SGI_OFFSET + 4, 4),  # 0x10104 is not a GICR SGI bank-0 slot
            (GICR_SGI_FRAME_OFFSET + GICR_IGROUPR0_SGI_OFFSET, 8),
            (GICR_SGI_FRAME_OFFSET + GICR_ISENABLER0_SGI_OFFSET + 1, 4),
            (GICR_SGI_FRAME_OFFSET + GICR_ISENABLER0_SGI_OFFSET + 2, 4),
            (GICR_SGI_FRAME_OFFSET + GICR_ISENABLER0_SGI_OFFSET - 4, 4),
            (GICR_RD_FRAME_SIZE - 4, 4),
        ):
            self.assert_both_err(gicr_sgi_bank0_reg_closed, gicr_sgi_bank0_reg_reference, GICR_BASE, GICR_SIZE, 0, bad_off, bad_w)

    def test_banked_intids_0_to_31_and_out_of_range(self):
        # INTIDs 0..15 are SGI (SGI_NR=16 at drivers/irqchip/irq-gic-v3.c:91), 16..31 are PPI.
        for intid in range(SGI_INTID_COUNT, BANKED_INTID_COUNT):
            # INTIDs 16..31 (at or above SGI_INTID_COUNT) map to PPI cell1 intid - SGI_INTID_COUNT.
            cell1 = intid - SGI_INTID_COUNT
            self.assertEqual(intid_from_cells_closed((GIC_PPI, cell1, IRQ_TYPE_LEVEL_LOW))[0], intid)
            self.assertEqual(intid_from_fdt_bytes_reference(encode_fdt_cells_reference(GIC_PPI, cell1, IRQ_TYPE_LEVEL_LOW))[0], intid)
        with self.assertRaises(ValueError):
            intid_from_cells_closed((GIC_SPI, GIC_SPURIOUS_IRQ - SPI_INTID_BASE, IRQ_TYPE_LEVEL_HIGH))
        for rdist_index in (0, 1, 7):
            for intid in range(BANKED_INTID_COUNT):  # INTIDs 0..15 SGI + 16..31 PPI (32-word bank)
                self.assert_both_ok(banked_isenabler_closed, banked_isenabler_reference, GICR_BASE, GICR_SIZE, rdist_index, intid)
                _, mask = banked_isenabler_closed(GICR_BASE, GICR_SIZE, rdist_index, intid)
                self.assertEqual(mask, 1 << intid)
            for bad_intid in (-4, -1, 32, 33, 987, 1023):
                self.assert_both_err(banked_isenabler_closed, banked_isenabler_reference, GICR_BASE, GICR_SIZE, rdist_index, bad_intid)

    def test_ppi_spi_cells_encoding_and_spi32_boundary(self):
        # PPI cell1 boundaries 0..15 -> INTID 16..31; SPI cell1 0/987 -> INTID 32/1019.
        for ppi_num in range(PPI_CELL_MIN, PPI_CELL_MAX + 1):
            for flags in (IRQ_TYPE_LEVEL_LOW, IRQ_TYPE_LEVEL_HIGH, 1):
                self.assert_cells_consistent((GIC_PPI, ppi_num, flags))
                got = intid_from_cells_closed((GIC_PPI, ppi_num, flags))
                self.assertEqual(got, (ppi_num + 16, GIC_PPI, flags & IRQ_TYPE_SENSE_MASK))
        for spi_num in (0, 1, 32, 133, 584, 986, SPI_CELL_MAX):
            self.assert_cells_consistent((GIC_SPI, spi_num, IRQ_TYPE_LEVEL_HIGH))
            got = intid_from_cells_closed((GIC_SPI, spi_num, IRQ_TYPE_LEVEL_HIGH))
            self.assertEqual(got, (spi_num + 32, GIC_SPI, IRQ_TYPE_LEVEL_HIGH))
        # Explicit boundaries: PPI cell1 15 -> INTID 31; PPI 16 invalid; SPI cell1 0 -> INTID 32; SPI 988 invalid.
        self.assertEqual(intid_from_cells_closed((GIC_PPI, 15, 8))[0], 31)
        self.assertEqual(intid_from_cells_closed((GIC_SPI, 0, 4))[0], 32)
        for bad_cells in (
            (GIC_PPI, 16, 8), (GIC_PPI, 31, 8), (GIC_PPI, -1, 8),
            (GIC_SPI, 988, 4), (GIC_SPI, -1, 4),
            (4, 0, 4), (5, 1, 4), (2, 0, 4), (3, 0, 4), (-1, 0, 4),
            (1, 1), (0, 1), (), (1,),
        ):
            self.assert_cells_consistent(bad_cells)
            with self.assertRaises(ValueError):
                intid_from_cells_closed(bad_cells)
        # GIC maintenance interrupt <GIC_PPI 9 IRQ_TYPE_LEVEL_HIGH> at sm8150.dtsi:4368 -> INTID 25.
        self.assertEqual(intid_from_cells_closed((GIC_PPI, GIC_MAINT_PPI_NUMBER, IRQ_TYPE_LEVEL_HIGH)), (25, GIC_PPI, IRQ_TYPE_LEVEL_HIGH))
        # Flags sense mask strips non-sense bits like Linux param[2] & IRQ_TYPE_SENSE_MASK (irq-gic-v3.c:1656).
        self.assert_cells_consistent((GIC_PPI, 3, IRQ_TYPE_LEVEL_LOW | 0x100))

    def test_sm8150_arch_timer_ppi_facts_and_pe_fiq_mismatch(self):
        # Four arch timer slots from sm8150.dtsi:4602-4605 in binding order sec-phys, phys, virt, hyp.
        expected_intids = (17, 18, 19, 16)
        got_intids = tuple(intid_from_cells_closed(c)[0] for c in SM8150_TIMER_PPI_CELLS)
        self.assertEqual(got_intids, expected_intids)
        self.assertEqual(intid_from_cells_closed(SM8150_TIMER_PPI_CELLS[ARCH_TIMER_SEC_PHYS_SLOT])[0], 17)
        self.assertEqual(intid_from_cells_closed(SM8150_TIMER_PPI_CELLS[ARCH_TIMER_HYP_SLOT])[0], 16)
        for cells in SM8150_TIMER_PPI_CELLS:
            self.assert_cells_consistent(cells)
        self.assertEqual(
            intid_from_cells_closed(SM8150_TIMER_PPI_CELLS[ARCH_TIMER_VIRT_SLOT])[0],
            SM8150_VIRT_TIMER_INTID,
        )
        self.assertEqual(
            intid_from_cells_closed(SM8150_TIMER_PPI_CELLS[ARCH_TIMER_NONSEC_PHYS_SLOT])[0],
            SM8150_NS_PHYS_TIMER_INTID,
        )
        # SM8150 virt PPI is INTID 19, not VMAPPLE's INTID 27 enabled by stock pe_fiq.c:148.
        self.assertNotEqual(SM8150_VIRT_TIMER_INTID, VMAPPLE_VTIMER_INTID)
        stock_mask = PE_FIQ_VMAPPLE_ISENABLER0_MASK
        self.assertEqual(stock_mask, 1 << 27)
        self.assertEqual(stock_mask & (1 << SM8150_VIRT_TIMER_INTID), 0)
        # Group bits in stock GICR_IGROUPR0 = 0x81FFFFFF: bit=1 means Group 1, bit=0 means Group 0 (irq-gic-v3.c:1317-1319).
        for intid in range(BANKED_INTID_COUNT):
            self.assertEqual(group_index_closed(PE_FIQ_VMAPPLE_IGROUPR0, intid), group_index_reference(PE_FIQ_VMAPPLE_IGROUPR0, intid))
        # INTID 27 is bit 27 == 0 (Group 0) so stock IAR0 group-0 vtimer works on Apple; SM8150 timer INTIDs 16..19 have bit 1 (Group 1).
        self.assertEqual(group_index_closed(PE_FIQ_VMAPPLE_IGROUPR0, VMAPPLE_VTIMER_INTID), 0)
        for sm_intid in (16, 17, 18, 19):
            self.assertEqual(group_index_closed(PE_FIQ_VMAPPLE_IGROUPR0, sm_intid), 1)
        # Proposed per-PE RMW clearing only target INTID 19 group bit to 0 preserves all other bits.
        for old_word in (0xFFFFFFFF, 0x81FFFFFF, 0x12345678):
            self.assertEqual(igroupr_clear_bit_closed(old_word, SM8150_VIRT_TIMER_INTID), igroupr_clear_bit_reference(old_word, SM8150_VIRT_TIMER_INTID))
            self.assertEqual(group_index_closed(igroupr_clear_bit_closed(old_word, SM8150_VIRT_TIMER_INTID), SM8150_VIRT_TIMER_INTID), 0)

    def test_xnu_adt_u64_le_reg_vs_dts_pa_and_soc_base(self):
        # Build native LE u64 ADT reg properties (as stored in D22AP base ADT / read by XNU pointer casts).
        good_gic_fdt_reg = encode_u64_le_words_reference([GICD_BASE, GICD_SIZE, GICR_BASE, GICR_SIZE])
        self.assert_both_ok(pe_fiq_gic_pa_closed, pe_fiq_gic_pa_reference, good_gic_fdt_reg, 0)
        self.assert_both_ok(pe_fiq_gic_pa_closed, pe_fiq_gic_pa_reference, good_gic_fdt_reg, D22AP_SOC_PHYS_FROM_RANGES1)
        # With soc_base_phys=0, absolute PAs decode to exact GICD/GICR windows; with D22AP soc_phys 0x200000000, they do NOT.
        pa0 = pe_fiq_gic_pa_closed(good_gic_fdt_reg, 0)
        self.assertEqual(pa0, (GICD_BASE, GICD_SIZE, GICR_BASE, GICR_SIZE))
        pa_soc = pe_fiq_gic_pa_closed(good_gic_fdt_reg, D22AP_SOC_PHYS_FROM_RANGES1)
        self.assertEqual(pa_soc[0], D22AP_SOC_PHYS_FROM_RANGES1 + GICD_BASE)
        self.assertFalse(interval_contains_closed(GICD_BASE, GICD_BASE + GICD_SIZE, pa_soc[0], pa_soc[0] + pa_soc[1]))
        self.assertFalse(interval_contains_reference(GICD_BASE, GICD_BASE + GICD_SIZE, pa_soc[0], pa_soc[0] + pa_soc[1]))

        # pe_fiq reg minimum size boundary: 32 accepted, 31 rejected in both.
        self.assert_both_ok(pe_fiq_gic_pa_closed, pe_fiq_gic_pa_reference, good_gic_fdt_reg[:32], 0)
        for n in (0, 8, 24, 31):
            self.assert_both_err(pe_fiq_gic_pa_closed, pe_fiq_gic_pa_reference, good_gic_fdt_reg[:n], 0)

        # pe_identify_machine / gPicBase mapping on D22AP ADT (soc_phys = 0x200000000, aic reg u64[0] = 0x32100000).
        aic_reg = encode_u64_le_words_reference([D22AP_AIC_REG_U64_0, 0x8000])
        aic_time_reg = encode_u64_le_words_reference([D22AP_AIC_TIME_REG_U64_0, 0x1000])
        self.assert_both_ok(xnu_pic_timer_pa_closed, xnu_pic_timer_pa_reference, aic_reg, D22AP_SOC_PHYS_FROM_RANGES1)
        self.assert_both_ok(xnu_pic_timer_pa_closed, xnu_pic_timer_pa_reference, aic_time_reg, D22AP_SOC_PHYS_FROM_RANGES1)
        pic_pa, pic_len = xnu_pic_timer_pa_closed(aic_reg, D22AP_SOC_PHYS_FROM_RANGES1)
        timer_pa, timer_len = xnu_pic_timer_pa_closed(aic_time_reg, D22AP_SOC_PHYS_FROM_RANGES1)
        self.assertEqual((pic_pa, pic_len), (0x232100000, 0x8000))
        self.assertEqual((timer_pa, timer_len), (0x232108000, 0x1000))
        self.assertNotEqual(pic_pa, GICD_BASE)
        self.assertNotEqual(timer_pa, GICR_BASE)
        # 16-byte tuple length boundary and soc_phys==0 guard.
        for n in (0, 12, 15):
            self.assert_both_err(xnu_pic_timer_pa_closed, xnu_pic_timer_pa_reference, aic_reg[:n], D22AP_SOC_PHYS_FROM_RANGES1)
        self.assert_both_err(xnu_pic_timer_pa_closed, xnu_pic_timer_pa_reference, aic_reg, 0)

    def test_gic_mapped_window_coverage_dual(self):
        # Both 4 KiB and 16 KiB pages, various redistributor indices, mapped window lengths and overlapping bases.
        for page_size in (RAPHAEL_PAGE_SIZE, PAGE_SIZE_4K):
            for rdist_index in (-1, 0, 1, 3, 7, 8):
                for mapped_len in (None, GICD_SIZE, 2 * GICR_PE_STRIDE, GICR_SIZE):
                    for gicr_base in (GICR_BASE, GICR_BASE + 4, GICR_BASE - GICD_SIZE):
                        self.assertEqual(
                            gic_mapped_windows_closed(GICD_BASE, GICD_SIZE, gicr_base, GICR_SIZE, mapped_len, rdist_index, page_size),
                            gic_mapped_windows_reference(GICD_BASE, GICD_SIZE, gicr_base, GICR_SIZE, mapped_len, rdist_index, page_size),
                        )

    def test_minimal_route_planner_dual_and_preconditions(self):
        base_req = RouteRequest()
        plan_c = plan_gic_timer_route_closed(base_req)
        plan_r = plan_gic_timer_route_reference(base_req)
        self.assertEqual(plan_c, plan_r)
        self.assertTrue(plan_c.enabled)
        self.assertEqual(plan_c.reason, "ok")
        # Core report conclusion: SM8150 virtual timer INTID 19, GICR SGI ISENABLER0 at GICR+0x10100, mask 1<<19 only.
        self.assertEqual(plan_c.timer_intid, SM8150_VIRT_TIMER_INTID)
        self.assertEqual(plan_c.gicr_pe_base, GICR_BASE)
        self.assertEqual(plan_c.isenabler_pa, GICR_BASE + 0x10100)
        self.assertEqual(plan_c.isenabler_value, 1 << 19)
        self.assertNotEqual(plan_c.isenabler_value, 1 << 27)
        self.assertEqual(plan_c.igroupr0_clear_mask, 1 << 19)

        # Matrix of rdist indices and single-field precondition violations -> both implementations agree on RoutePlan.
        requests = []
        for idx in range(GICR_DTS_COMMENT_REDIST_COUNT):
            r = RouteRequest(rdist_index=idx)
            requests.append(r)
            expected_plan = plan_gic_timer_route_closed(r)
            self.assertEqual(expected_plan.gicr_pe_base, GICR_BASE + idx * GICR_PE_STRIDE)
            self.assertEqual(expected_plan.isenabler_pa, GICR_BASE + idx * GICR_PE_STRIDE + 0x10100)
        requests.extend([
            RouteRequest(gic_compatible="apple,aic"),
            RouteRequest(is_apple_aic=True),
            RouteRequest(rdist_index=-1),
            RouteRequest(rdist_index=GICR_DTS_COMMENT_REDIST_COUNT),
            RouteRequest(gicd_size=0),
            RouteRequest(gicr_size=GICD_SIZE, rdist_index=1),  # GICR window only 64 KiB cannot hold PE index 1 (0x20000 stride)
            RouteRequest(gicr_base=GICD_BASE + 0x8000),  # GICD and GICR windows overlap
            RouteRequest(pmap_ready_after_arm_vm_init=False),
            RouteRequest(rdist_affinity_ok=False),
            RouteRequest(rdist_wake_ok=False),
            RouteRequest(timebase_hz=0),
            RouteRequest(timebase_hz=-1),
            RouteRequest(timer_ppi_cells=(GIC_SPI, 3, IRQ_TYPE_LEVEL_LOW)),  # SPI not per-PE PPI
            RouteRequest(timer_ppi_cells=(GIC_PPI, 16, IRQ_TYPE_LEVEL_LOW)),  # out-of-range PPI cell1
            RouteRequest(timer_ppi_cells=(1,)),  # 1 cell -> rejected
            RouteRequest(timer_ppi_cells=(1, 3)),  # 2 cells -> rejected
            RouteRequest(timer_ppi_cells=(1, 3, IRQ_TYPE_LEVEL_LOW, 0x1234)),  # 4th affinity phandle cell ignored
            RouteRequest(timer_ppi_cells=(GIC_PPI, 3, 2)),  # edge/falling non-level flag rejected
            RouteRequest(ack_eoi_hook_ready=False),
            RouteRequest(group0_fiq_delivery_ok=False),  # hardware FIQ routing prerequisite unmet -> must NOT enable PPI
            RouteRequest(pmap_ready_after_arm_vm_init=False, ack_eoi_hook_ready=False),  # first failing stage reason deterministic
        ])
        for req in requests:
            c = plan_gic_timer_route_closed(req)
            r = plan_gic_timer_route_reference(req)
            self.assertEqual(c, r)
            if not c.enabled:
                self.assertEqual(c.isenabler_value, 0)
                self.assertEqual(c.igroupr0_clear_mask, 0)
        self.assertEqual(plan_gic_timer_route_closed(RouteRequest(pmap_ready_after_arm_vm_init=False, ack_eoi_hook_ready=False)).reason, "pmap_not_ready")
        self.assertEqual(plan_gic_timer_route_closed(RouteRequest(ack_eoi_hook_ready=False, group0_fiq_delivery_ok=False)).reason, "no_ack_eoi_hook")
        self.assertEqual(plan_gic_timer_route_closed(RouteRequest(timebase_hz=0, ack_eoi_hook_ready=False)).reason, "bad_timebase")

    def test_preconditions_match_board_and_arm_vm_stages(self):
        # Firmware-provided frequency 19.2 MHz matches board.toml [cpu].timebase_frequency_hz and MMIO clock-frequency.
        # pe_identify_machine.c:70-80 timebase-frequency width selection (u64 for size==8 else u32).
        for raw_prop in (
            TIMEBASE_FREQ_HZ.to_bytes(8, "little"),
            TIMEBASE_FREQ_HZ.to_bytes(4, "little"),
            (0).to_bytes(8, "little"),  # D22AP template placeholder 0 -> rtclock panic
        ):
            self.assert_both_ok(xnu_cpu_timebase_closed, xnu_cpu_timebase_reference, raw_prop)
        self.assertEqual(xnu_cpu_timebase_closed(TIMEBASE_FREQ_HZ.to_bytes(8, "little")), TIMEBASE_FREQ_HZ)
        self.assertEqual(xnu_cpu_timebase_closed((0).to_bytes(8, "little")), 0)
        self.assert_both_err(xnu_cpu_timebase_closed, xnu_cpu_timebase_reference, b"\x00\x00")
        # Unaligned / wrong-sized memory accesses around GIC window boundaries are consistently rejected.
        for off in (GICD_SIZE - 4, GICD_SIZE - 3, GICD_SIZE - 2, GICD_SIZE - 1, GICD_SIZE, GICD_SIZE + 4):
            c = interval_contains_closed(GICD_BASE, GICD_BASE + GICD_SIZE, GICD_BASE + off, GICD_BASE + off + 4)
            r = interval_contains_reference(GICD_BASE, GICD_BASE + GICD_SIZE, GICD_BASE + off, GICD_BASE + off + 4)
            self.assertEqual(c, r)

    # -----------------------------------------------------------------------
    # Mutation negative tests: each fixes concrete inputs guaranteed to differ.
    # -----------------------------------------------------------------------

    def test_mutation_1_ppi_plus32_spi_offset(self):
        # Mutant treats PPI cell1 like SPI cell1 and adds SPI base 32 instead of PPI base 16.
        def mutant_intid(cells):
            kind, num, flags = cells[:3]
            if kind == GIC_PPI:
                return (32 + num, kind, flags & IRQ_TYPE_SENSE_MASK)  # BUG: +32 instead of +16
            return intid_from_cells_closed(cells)

        for fixed_cells, expected in (
            ((GIC_PPI, 3, IRQ_TYPE_LEVEL_LOW), 19),
            ((GIC_PPI, 0, IRQ_TYPE_LEVEL_LOW), 16),
            ((GIC_PPI, 15, IRQ_TYPE_LEVEL_LOW), 31),
        ):
            ref = intid_from_fdt_bytes_reference(encode_fdt_cells_reference(*fixed_cells))
            mut = mutant_intid(fixed_cells)
            self.assertNotEqual(mut, ref)
            self.assertNotEqual(mut[0], expected)
            self.assertEqual(ref[0], expected)

    def test_mutation_2_gicr_missing_page_index_and_wrong_sgi_frame(self):
        # (b1) Mutant drops page_index * page_size in GICR redistributor base computation.
        def mutant_pe_base(gicr_base, gicr_size, rdist_index, page_size):
            _pe_stride_for_page(page_size)
            if rdist_index < 0 or gicr_size < GICR_PE_STRIDE:
                raise ValueError("bad")
            page_index = rdist_index * (GICR_PE_STRIDE // page_size)
            _ = page_index  # BUG: omitted page_index * page_size term below
            return gicr_base + 0 * page_size

        fixed_idx = 3
        for page_size in (RAPHAEL_PAGE_SIZE, PAGE_SIZE_4K):
            ref_base = gicr_pe_base_reference(GICR_BASE, GICR_SIZE, fixed_idx, page_size)
            mut_base = mutant_pe_base(GICR_BASE, GICR_SIZE, fixed_idx, page_size)
            self.assertNotEqual(mut_base, ref_base)
            self.assertEqual(mut_base, GICR_BASE)
        # Redistributor 0 is NOT affected by this bug (boundary control point).
        self.assertEqual(mutant_pe_base(GICR_BASE, GICR_SIZE, 0, RAPHAEL_PAGE_SIZE), gicr_pe_base_reference(GICR_BASE, GICR_SIZE, 0))

        # (b2) Mutant uses 4 KiB page frame offset instead of 64 KiB SGI frame base (0x10000) for IGROUPR0/ISENABLER0.
        bad_sgi_frame_offset = PAGE_SIZE_4K
        correct_isen_off_in_pe = GICR_SGI_FRAME_OFFSET + GICR_ISENABLER0_SGI_OFFSET  # 0x10100
        mutant_isen_off_in_pe = bad_sgi_frame_offset + GICR_ISENABLER0_SGI_OFFSET  # 0x1100 (wrong!)
        self.assertNotEqual(mutant_isen_off_in_pe, correct_isen_off_in_pe)
        self.assertNotEqual(
            gicr_pe_base_closed(GICR_BASE, GICR_SIZE, 1) + mutant_isen_off_in_pe,
            gicr_sgi_bank0_reg_closed(GICR_BASE, GICR_SIZE, 1, correct_isen_off_in_pe),
        )
        with self.assertRaises(ValueError):
            gicr_sgi_bank0_reg_reference(GICR_BASE, GICR_SIZE, 1, mutant_isen_off_in_pe, 4)

    def test_mutation_3_gicr_window_length_uses_gicd_length(self):
        # Mutant maps gPicBase with GICD size (0x10000) instead of GICR window size (0x100000).
        mutant_mapped_gicr_size = GICD_SIZE  # BUG: GICD length used for GICR/redistributor window
        # Fixed input: redistributor index 1 starts at offset 0x20000, beyond GICD length 0x10000 but inside real GICR size.
        ref_ok = gic_mapped_windows_closed(GICD_BASE, GICD_SIZE, GICR_BASE, GICR_SIZE, GICR_SIZE, rdist_index=1)
        mut_ok = gic_mapped_windows_closed(GICD_BASE, GICD_SIZE, GICR_BASE, GICR_SIZE, mutant_mapped_gicr_size, rdist_index=1)
        ref_ok_alt = gic_mapped_windows_reference(GICD_BASE, GICD_SIZE, GICR_BASE, GICR_SIZE, GICR_SIZE, rdist_index=1)
        self.assertNotEqual(mut_ok, ref_ok)
        self.assertEqual(ref_ok, ref_ok_alt)
        self.assertFalse(mut_ok[2])
        self.assertFalse(mut_ok[3])
        self.assertTrue(ref_ok[3])
        # Even redistributor index 0's full PE window (RD+SGI = 0x20000) exceeds GICD size 0x10000; both models agree on mutant input.
        mut_idx0_closed = gic_mapped_windows_closed(GICD_BASE, GICD_SIZE, GICR_BASE, GICR_SIZE, mutant_mapped_gicr_size, rdist_index=0)
        mut_idx0_ref = gic_mapped_windows_reference(GICD_BASE, GICD_SIZE, GICR_BASE, GICR_SIZE, mutant_mapped_gicr_size, rdist_index=0)
        self.assertEqual(mut_idx0_closed, mut_idx0_ref)
        self.assertFalse(mut_idx0_closed[2])  # GICD_SIZE (0x10000) < GICR_PE_STRIDE (0x20000)

    def test_mutation_4_planner_hardcodes_apple_ppi27_enable_mask(self):
        # Mutant planner emits Apple VMAPPLE INTID 27 mask (1 << 27) instead of SM8150 virt PPI INTID 19 mask.
        def mutant_planner(req):
            good = plan_gic_timer_route_closed(req)
            if not good.enabled:
                return good
            return RoutePlan(
                True, "ok", VMAPPLE_VTIMER_INTID, good.gicr_pe_base,
                good.isenabler_pa, PE_FIQ_VMAPPLE_ISENABLER0_MASK, 1 << VMAPPLE_VTIMER_INTID,
            )

        fixed_req = RouteRequest(timer_ppi_cells=SM8150_TIMER_PPI_CELLS[ARCH_TIMER_VIRT_SLOT])
        ref_plan = plan_gic_timer_route_reference(fixed_req)
        mut_plan = mutant_planner(fixed_req)
        self.assertNotEqual(mut_plan, ref_plan)
        self.assertNotEqual(mut_plan.timer_intid, ref_plan.timer_intid)
        self.assertNotEqual(mut_plan.isenabler_value, ref_plan.isenabler_value)
        self.assertEqual(ref_plan.timer_intid, 19)
        self.assertEqual(mut_plan.isenabler_value, 1 << 27)
        self.assertFalse(mut_plan.isenabler_value & (1 << SM8150_VIRT_TIMER_INTID))


if __name__ == "__main__":
    unittest.main()
