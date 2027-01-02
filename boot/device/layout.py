#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Real-device boot image layout and container format helpers (T-M1-23/T-M1-27).

This module is shared by boot/device/build.py, boot/integrate.py and the
host tests.  It keeps the Python mirror of raphael_device_image_header_t
(version 2, 136 bytes, written at offset 0x40 after the 64-byte arm64 Image
header), the deterministic gzip codec, the strict Mach-O flatten wrapper
(boot/device/macho.py) and the page-aligned real-device layout planner
consistent with boards/raphael/board.toml and the shared C ABI.

Layout order (T-M1-27): linked chain -> stage0 payload -> flattened XNU
kernel -> ADT -> post-kernel stage1/boot_args handoff storage.  ADT and
boot_args physical addresses are >= kernel_end and <= topOfKernelData so they
lie inside the XNU arm64 bootstrap KVA mapping (osfmk/arm64/start.s:560-619,
795-797) and the [end_kern, topOfKernelData) boot-data window
(osfmk/arm64/arm_vm_init.c:1599).

Numbers used here come from boards/raphael/board.toml (validated by
tools/check) or are structural ABI constants (arm64 Image header size,
device header size/offset, XNU 4 KiB page alignment from
osfmk/mach/arm/vm_param.h:60, post-kernel handoff region reservation).
Unconfirmed runtime addresses (image load base, XNU virtBase/topOfKernelData,
XNU entry offset) are explicit planner arguments, never defaults.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import struct
import sys
import zlib
from dataclasses import dataclass
from pathlib import Path

DEVICE_HEADER_MAGIC = 0x56454452  # "RDEV" little-endian
DEVICE_HEADER_VERSION = 2
DEVICE_HEADER_SIZE = 136
DEVICE_HEADER_OFFSET = 64
ARM64_HEADER_SIZE = 64
ARM64_IMAGE_MAGIC = 0x644D5241
ARM64_NOP = 0xD503201F
# Must stay in sync with RAPHAEL_DEVICE_HANDOFF_REGION_SIZE in
# boot/device/include/raphael_device_image.h: post-kernel page-aligned
# storage for raphael_device_stage1_state_t (xnu_prepared/boot_args at
# offset 0).  Two 4 KiB pages hold the 2192-byte state with page alignment.
DEVICE_HANDOFF_REGION_SIZE = 8192
# XNU open-source osfmk/arm64/start.s create_l2_block_entries maps 32 MiB
# L2 block entries for the 16 KiB kernel page size (proc_reg.h:1340
# ARM_16K_TT_L2_SIZE = 0x02000000).  The block descriptor encodes only the
# physical block base and uses the virtual address offset within its own
# 32 MiB block, so the first KVA mapping entry is only correct when
# kernel_base and kernel_text_vmaddr have the same offset modulo this size.
XNU_BOOTSTRAP_L2_BLOCK_SIZE = 0x2000000
# XNU arm64 kernel page size: osfmk/arm64/proc_reg.h:1242 ARM_PGSHIFT = 14,
# :1246-1247 ARM_PGBYTES = (1 << ARM_PGSHIFT) = 0x4000, ARM_PGMASK = 0x3fff.
# arm_vm_init.c:1984 uses topOfKernelData as avail_start for early page-table
# allocations (alloc_ptpage at :1991/:1998), so it must be a 16 KiB kernel
# page multiple.  This is distinct from the Android bootimg page size
# (facts.page_size = 0x1000).
XNU_ARM64_PAGE_SIZE = 0x4000

# Must stay in sync with boot/common/include/raphael_boot_contract.h.
MEMORY_USABLE = 0
MEMORY_RESERVED = 1
MEMORY_BOOTLOADER = 2
MEMORY_KERNEL = 3
MEMORY_ADT = 4
MAX_MEMORY_REGIONS = 32

HEADER_FORMAT = "<IHH" + "Q" * 16
assert struct.calcsize(HEADER_FORMAT) == DEVICE_HEADER_SIZE
ARM64_HEADER_FORMAT = "<IIQQQQQQII"
assert struct.calcsize(ARM64_HEADER_FORMAT) == ARM64_HEADER_SIZE


def _load_macho_module():
    path = Path(__file__).resolve().parent / "macho.py"
    if not path.is_file():
        raise RuntimeError(f"missing device Mach-O helper: {path}")
    loader = importlib.machinery.SourceFileLoader("raphael_device_macho", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    if spec is None:
        raise RuntimeError(f"cannot load device Mach-O helper: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    loader.exec_module(module)
    return module


MACHO = _load_macho_module()


class DeviceLayoutError(ValueError):
    """Raised when device boot layout input/format is invalid."""


def parse_kernel_image(data: bytes | bytearray | memoryview):
    """Parse and flatten a kernel Mach-O (T-M1-27)."""
    try:
        return MACHO.parse_kernel_image(data)
    except MACHO.MachOError as exc:
        raise DeviceLayoutError(f"kernel Mach-O: {exc}") from exc


@dataclass(frozen=True)
class Region:
    base: int
    size: int
    kind: int


@dataclass(frozen=True)
class DeviceHeader:
    image_load_base: int
    image_size: int
    payload_offset: int
    payload_size: int
    kernel_entry: int
    xnu_virt_base: int
    xnu_phys_base: int
    xnu_mem_size: int
    xnu_mem_size_actual: int
    xnu_top_of_kernel_data: int
    xnu_boot_flags: int
    kernel_base: int
    kernel_region_size: int
    kernel_text_vmaddr: int
    xnu_handoff_offset: int
    xnu_handoff_size: int

    def to_bytes(self) -> bytes:
        return struct.pack(
            HEADER_FORMAT,
            DEVICE_HEADER_MAGIC,
            DEVICE_HEADER_VERSION,
            DEVICE_HEADER_SIZE,
            self.image_load_base,
            self.image_size,
            self.payload_offset,
            self.payload_size,
            self.kernel_entry,
            self.xnu_virt_base,
            self.xnu_phys_base,
            self.xnu_mem_size,
            self.xnu_mem_size_actual,
            self.xnu_top_of_kernel_data,
            self.xnu_boot_flags,
            self.kernel_base,
            self.kernel_region_size,
            self.kernel_text_vmaddr,
            self.xnu_handoff_offset,
            self.xnu_handoff_size,
        )


@dataclass(frozen=True)
class Arm64Header:
    code0: int
    code1: int
    text_offset: int
    image_size: int
    flags: int
    magic: int
    res5: int

    def to_bytes(self) -> bytes:
        return struct.pack(
            ARM64_HEADER_FORMAT,
            self.code0,
            self.code1,
            self.text_offset,
            self.image_size,
            self.flags,
            0,
            0,
            0,
            self.magic,
            self.res5,
        )


@dataclass(frozen=True)
class BoardBootFacts:
    page_size: int
    header_version: int
    kernel_addr: int
    ramdisk_addr: int
    second_addr: int
    tags_addr: int
    dram_base: int
    arm64_text_offset: int
    arm64_image_flags: int
    arm64_image_base_align: int
    xnu_owned_size: int


@dataclass(frozen=True)
class LayoutPlan:
    page_size: int
    image_load_base: int
    image_size: int
    arm64_text_offset: int
    arm64_image_flags: int
    arm64_image_base_align: int
    entry_offset: int
    stage1_offset: int
    stage1_entry: int
    payload_offset: int
    payload_size: int
    kernel_base: int
    kernel_offset: int
    kernel_size: int
    kernel_region_size: int
    kernel_entry: int
    kernel_entry_offset: int
    kernel_text_vmaddr: int
    adt_base: int
    adt_offset: int
    adt_size: int
    adt_region_size: int
    handoff_offset: int
    handoff_base: int
    handoff_size: int
    handoff_end: int
    boot_args_phys: int
    boot_args_kva: int
    device_tree_phys: int
    device_tree_kva: int
    bootstrap_kva_start: int
    bootstrap_phys_start: int
    bootstrap_phys_end: int
    end_kern_phys: int
    end_kern_kva: int
    xnu_virt_base: int
    xnu_phys_base: int
    xnu_mem_size: int
    xnu_mem_size_actual: int
    xnu_top_of_kernel_data: int
    xnu_boot_flags: int
    regions: tuple[Region, ...]


# ---------------------------------------------------------------------------
# Strict integer/string helpers (no bool-as-int, no negative/overflow values)


def require_int(value: object, label: str, *, minimum: int = 0) -> int:
    if type(value) is not int:
        raise DeviceLayoutError(f"{label} must be an integer")
    if value < minimum:
        raise DeviceLayoutError(f"{label} must be >= {minimum}")
    if value > 0xFFFFFFFFFFFFFFFF:
        raise DeviceLayoutError(f"{label} must fit in 64 bits")
    return value


def parse_hex_int(text: object, label: str) -> int:
    if not isinstance(text, str) or not text.startswith("0x"):
        raise DeviceLayoutError(f"{label} must be a 0x... hex string")
    try:
        value = int(text, 16)
    except ValueError as exc:
        raise DeviceLayoutError(f"{label} is not a hex integer: {text!r}") from exc
    if value < 0 or value > 0xFFFFFFFFFFFFFFFF:
        raise DeviceLayoutError(f"{label} must fit in 64 bits")
    return value


def align_up(value: int, alignment: int) -> int:
    require_int(value, "align_up value")
    if type(alignment) is not int or alignment <= 0 or (alignment & (alignment - 1)):
        raise DeviceLayoutError("alignment must be a positive power of two")
    return (value + alignment - 1) & ~(alignment - 1)


def parse_board_boot_facts(board_data: object) -> BoardBootFacts:
    """Extract sourced [boot]/[memory] facts needed by the device layout."""
    if not isinstance(board_data, dict):
        raise DeviceLayoutError("board data must be an object")
    boot = board_data.get("boot")
    memory = board_data.get("memory")
    if not isinstance(boot, dict):
        raise DeviceLayoutError("board.toml missing [boot] table")
    if not isinstance(memory, dict):
        raise DeviceLayoutError("board.toml missing [memory] table")

    def need_int(name: str) -> int:
        value = boot.get(name)
        if type(value) is not int or value < 0:
            raise DeviceLayoutError(f"[boot].{name} must be a non-negative integer")
        return value

    page_size = need_int("page_size")
    if page_size <= 0 or (page_size & (page_size - 1)) != 0:
        raise DeviceLayoutError("[boot].page_size must be a power of two")
    header_version = need_int("header_version")
    if header_version != 0:
        raise DeviceLayoutError(
            "[boot].header_version must be 0 (stock v0 is the ABL-accepted header)"
        )
    xnu_size_raw = memory.get("xnu_owned_size")
    xnu_owned_size = parse_hex_int(xnu_size_raw, "[memory].xnu_owned_size")
    if xnu_owned_size == 0:
        raise DeviceLayoutError("[memory].xnu_owned_size must be > 0")
    facts = BoardBootFacts(
        page_size=page_size,
        header_version=header_version,
        kernel_addr=parse_hex_int(boot.get("kernel_addr"), "[boot].kernel_addr"),
        ramdisk_addr=parse_hex_int(boot.get("ramdisk_addr"), "[boot].ramdisk_addr"),
        second_addr=parse_hex_int(boot.get("second_addr"), "[boot].second_addr"),
        tags_addr=parse_hex_int(boot.get("tags_addr"), "[boot].tags_addr"),
        dram_base=parse_hex_int(boot.get("dram_base"), "[boot].dram_base"),
        arm64_text_offset=parse_hex_int(
            boot.get("arm64_text_offset"), "[boot].arm64_text_offset"
        ),
        arm64_image_flags=parse_hex_int(
            boot.get("arm64_image_flags"), "[boot].arm64_image_flags"
        ),
        arm64_image_base_align=parse_hex_int(
            boot.get("arm64_image_base_align"), "[boot].arm64_image_base_align"
        ),
        xnu_owned_size=xnu_owned_size,
    )
    if facts.dram_base & (page_size - 1):
        raise DeviceLayoutError("[boot].dram_base must be page aligned")
    align = facts.arm64_image_base_align
    if align <= 0 or (align & (align - 1)) != 0:
        raise DeviceLayoutError("[boot].arm64_image_base_align must be a power of two")
    if facts.arm64_text_offset >= align:
        raise DeviceLayoutError(
            "[boot].arm64_text_offset must be smaller than arm64_image_base_align"
        )
    if facts.arm64_image_flags > 0xFFFFFFFFFFFFFFFF:
        raise DeviceLayoutError("[boot].arm64_image_flags must fit in 64 bits")
    return facts


def validate_image_base(facts: BoardBootFacts, image_base: int) -> int:
    """Validate the explicit arm64 Image load address against sourced facts."""
    require_int(image_base, "image_base", minimum=1)
    if image_base & (facts.page_size - 1):
        raise DeviceLayoutError("image_base must be page aligned")
    if image_base < facts.arm64_text_offset:
        raise DeviceLayoutError(
            "image_base must be >= arm64_text_offset"
        )
    base_2m = image_base - facts.arm64_text_offset
    if base_2m < facts.dram_base:
        raise DeviceLayoutError(
            "image_base - arm64_text_offset must be >= dram_base"
        )
    if base_2m % facts.arm64_image_base_align:
        raise DeviceLayoutError(
            "image_base - arm64_text_offset must be aligned to "
            "arm64_image_base_align"
        )
    return image_base


# ---------------------------------------------------------------------------
# arm64 Image header / device header / deterministic gzip codecs


def build_arm64_header(
    *, entry_offset: int, text_offset: int, flags: int, image_size: int
) -> bytes:
    require_int(entry_offset, "entry_offset")
    require_int(text_offset, "text_offset")
    require_int(flags, "flags")
    require_int(image_size, "image_size", minimum=1)
    if entry_offset & 3:
        raise DeviceLayoutError("entry_offset must be 4-byte aligned")
    if entry_offset >= (1 << 27):
        raise DeviceLayoutError("entry_offset exceeds arm64 Image header branch range")
    code0 = 0x14000000 | ((entry_offset >> 2) & 0x03FFFFFF)
    return Arm64Header(
        code0=code0,
        code1=ARM64_NOP,
        text_offset=text_offset,
        image_size=image_size,
        flags=flags,
        magic=ARM64_IMAGE_MAGIC,
        res5=0,
    ).to_bytes()


def parse_arm64_header(data: bytes | bytearray | memoryview) -> Arm64Header:
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise DeviceLayoutError("arm64 header must be bytes-like")
    raw = bytes(data)
    if len(raw) < ARM64_HEADER_SIZE:
        raise DeviceLayoutError("truncated arm64 Image header")
    (
        code0,
        code1,
        text_offset,
        image_size,
        flags,
        res2,
        res3,
        res4,
        magic,
        res5,
    ) = struct.unpack_from(ARM64_HEADER_FORMAT, raw, 0)
    if magic != ARM64_IMAGE_MAGIC:
        raise DeviceLayoutError(
            f"bad arm64 Image magic 0x{magic:08x} (expected 0x{ARM64_IMAGE_MAGIC:08x})"
        )
    if res2 != 0 or res3 != 0 or res4 != 0:
        raise DeviceLayoutError("arm64 Image reserved fields must be zero")
    return Arm64Header(code0, code1, text_offset, image_size, flags, magic, res5)


def branch_target_offset(code0: int) -> int:
    """Decode a direct arm64 B instruction into a signed byte offset."""
    if (code0 & 0xFC000000) != 0x14000000:
        raise DeviceLayoutError("code0 is not an unconditional arm64 B instruction")
    imm26 = code0 & 0x03FFFFFF
    if imm26 & 0x02000000:
        imm26 -= 0x04000000
    return imm26 * 4


def pack_device_header(header: DeviceHeader) -> bytes:
    if not isinstance(header, DeviceHeader):
        raise DeviceLayoutError("header must be DeviceHeader")
    for label, value in (
        ("image_load_base", header.image_load_base),
        ("image_size", header.image_size),
        ("payload_offset", header.payload_offset),
        ("payload_size", header.payload_size),
        ("kernel_entry", header.kernel_entry),
        ("xnu_virt_base", header.xnu_virt_base),
        ("xnu_phys_base", header.xnu_phys_base),
        ("xnu_mem_size", header.xnu_mem_size),
        ("xnu_mem_size_actual", header.xnu_mem_size_actual),
        ("xnu_top_of_kernel_data", header.xnu_top_of_kernel_data),
        ("xnu_boot_flags", header.xnu_boot_flags),
        ("kernel_base", header.kernel_base),
        ("kernel_region_size", header.kernel_region_size),
        ("kernel_text_vmaddr", header.kernel_text_vmaddr),
        ("xnu_handoff_offset", header.xnu_handoff_offset),
        ("xnu_handoff_size", header.xnu_handoff_size),
    ):
        require_int(value, label)
    return header.to_bytes()


def parse_device_header(data: bytes | bytearray | memoryview) -> DeviceHeader:
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise DeviceLayoutError("device header must be bytes-like")
    raw = bytes(data)
    if len(raw) < DEVICE_HEADER_SIZE:
        raise DeviceLayoutError("truncated device image header")
    (
        magic,
        version,
        header_size,
        image_load_base,
        image_size,
        payload_offset,
        payload_size,
        kernel_entry,
        xnu_virt_base,
        xnu_phys_base,
        xnu_mem_size,
        xnu_mem_size_actual,
        xnu_top_of_kernel_data,
        xnu_boot_flags,
        kernel_base,
        kernel_region_size,
        kernel_text_vmaddr,
        xnu_handoff_offset,
        xnu_handoff_size,
    ) = struct.unpack_from(HEADER_FORMAT, raw, 0)
    if magic != DEVICE_HEADER_MAGIC:
        raise DeviceLayoutError(
            f"bad device header magic 0x{magic:08x} "
            f"(expected 0x{DEVICE_HEADER_MAGIC:08x})"
        )
    if version != DEVICE_HEADER_VERSION:
        raise DeviceLayoutError(
            f"bad device header version {version} (expected {DEVICE_HEADER_VERSION})"
        )
    if header_size != DEVICE_HEADER_SIZE:
        raise DeviceLayoutError(
            f"bad device header size {header_size} (expected {DEVICE_HEADER_SIZE})"
        )
    return DeviceHeader(
        image_load_base=image_load_base,
        image_size=image_size,
        payload_offset=payload_offset,
        payload_size=payload_size,
        kernel_entry=kernel_entry,
        xnu_virt_base=xnu_virt_base,
        xnu_phys_base=xnu_phys_base,
        xnu_mem_size=xnu_mem_size,
        xnu_mem_size_actual=xnu_mem_size_actual,
        xnu_top_of_kernel_data=xnu_top_of_kernel_data,
        xnu_boot_flags=xnu_boot_flags,
        kernel_base=kernel_base,
        kernel_region_size=kernel_region_size,
        kernel_text_vmaddr=kernel_text_vmaddr,
        xnu_handoff_offset=xnu_handoff_offset,
        xnu_handoff_size=xnu_handoff_size,
    )


def deterministic_gzip(data: bytes) -> bytes:
    """Fixed-header/level gzip wrapper (mtime=0, no host metadata)."""
    if not isinstance(data, (bytes, bytearray)):
        raise DeviceLayoutError("gzip input must be bytes")
    raw = bytes(data)
    compressor = zlib.compressobj(level=9, method=zlib.DEFLATED, wbits=-15)
    deflated = compressor.compress(raw) + compressor.flush()
    header = b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x02\xff"
    trailer = struct.pack("<II", zlib.crc32(raw) & 0xFFFFFFFF, len(raw) & 0xFFFFFFFF)
    return header + deflated + trailer


def deterministic_gunzip(data: bytes | bytearray | memoryview) -> bytes:
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise DeviceLayoutError("gzip data must be bytes-like")
    raw = bytes(data)
    if len(raw) < 18 or raw[:2] != b"\x1f\x8b":
        raise DeviceLayoutError("not a gzip stream")
    decompressor = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        out = decompressor.decompress(raw) + decompressor.flush()
    except zlib.error as exc:
        raise DeviceLayoutError(f"invalid gzip stream: {exc}") from exc
    if not decompressor.eof or decompressor.unused_data:
        raise DeviceLayoutError("gzip stream is truncated or has trailing data")
    return out


# ---------------------------------------------------------------------------
# Layout planner


def check_regions(regions: list[Region] | tuple[Region, ...], page_size: int) -> None:
    if not (1 <= len(regions) <= MAX_MEMORY_REGIONS):
        raise DeviceLayoutError(
            f"memory region count must be 1..{MAX_MEMORY_REGIONS}"
        )
    previous_end = 0
    for index, region in enumerate(regions):
        base = require_int(region.base, f"regions[{index}].base")
        size = require_int(region.size, f"regions[{index}].size", minimum=1)
        if region.kind not in (
            MEMORY_USABLE,
            MEMORY_RESERVED,
            MEMORY_BOOTLOADER,
            MEMORY_KERNEL,
            MEMORY_ADT,
        ):
            raise DeviceLayoutError(f"regions[{index}].kind is invalid")
        if base & (page_size - 1) or size & (page_size - 1):
            raise DeviceLayoutError(
                f"regions[{index}] base/size must be page aligned to {page_size}"
            )
        if base + size > 0xFFFFFFFFFFFFFFFF:
            raise DeviceLayoutError(f"regions[{index}] overflows 64-bit address")
        if index > 0 and base < previous_end:
            raise DeviceLayoutError(f"regions[{index}] overlaps previous region")
        previous_end = base + size


def _add_u64(a: int, b: int, label: str) -> int:
    if a > 0xFFFFFFFFFFFFFFFF - b:
        raise DeviceLayoutError(f"{label} overflows 64 bits")
    return a + b


def plan_layout(
    facts: BoardBootFacts,
    *,
    chain_size: int,
    chain_span_end: int,
    payload_size: int,
    adt_size: int,
    kernel_size: int,
    kernel_text_vmaddr: int,
    handoff_size: int,
    image_base: int,
    entry_offset: int,
    stage1_offset: int,
    xnu_virt_base: int,
    xnu_top_of_kernel_data: int,
    xnu_mem_size: int,
    xnu_mem_size_actual: int,
    xnu_boot_flags: int,
    xnu_entry_offset: int,
) -> LayoutPlan:
    """Plan the deterministic page-aligned device image layout.

    Layout order (T-M1-27): linked chain -> stage0 payload -> flattened XNU
    kernel -> ADT -> post-kernel stage1/boot_args storage.  ADT and boot_args
    physical addresses are >= kernel_end so they fall inside the XNU arm64
    bootstrap KVA mapping (start.s:560-619) and the
    [end_kern, topOfKernelData) boot-data window (arm_vm_init.c:1599).
    """
    if not isinstance(facts, BoardBootFacts):
        raise DeviceLayoutError("facts must be BoardBootFacts")
    page = facts.page_size
    validate_image_base(facts, image_base)
    chain_size = require_int(chain_size, "chain_size", minimum=1)
    chain_span_end = require_int(chain_span_end, "chain_span_end", minimum=1)
    payload_size = require_int(payload_size, "payload_size", minimum=1)
    adt_size = require_int(adt_size, "adt_size", minimum=1)
    kernel_size = require_int(kernel_size, "kernel_size", minimum=1)
    kernel_text_vmaddr = require_int(
        kernel_text_vmaddr, "kernel_text_vmaddr", minimum=1
    )
    handoff_size = require_int(handoff_size, "handoff_size", minimum=1)
    entry_offset = require_int(entry_offset, "entry_offset")
    stage1_offset = require_int(stage1_offset, "stage1_offset")
    xnu_virt_base = require_int(xnu_virt_base, "xnu_virt_base", minimum=1)
    xnu_top_of_kernel_data = require_int(
        xnu_top_of_kernel_data, "xnu_top_of_kernel_data", minimum=1
    )
    xnu_mem_size = require_int(xnu_mem_size, "xnu_mem_size", minimum=1)
    xnu_mem_size_actual = require_int(xnu_mem_size_actual, "xnu_mem_size_actual")
    xnu_boot_flags = require_int(xnu_boot_flags, "xnu_boot_flags")
    xnu_entry_offset = require_int(xnu_entry_offset, "xnu_entry_offset")

    if chain_size > chain_span_end:
        raise DeviceLayoutError("chain_size exceeds chain_span_end")
    if (
        entry_offset
        < DEVICE_HEADER_OFFSET + DEVICE_HEADER_SIZE
        or entry_offset & 3
        or stage1_offset < DEVICE_HEADER_OFFSET + DEVICE_HEADER_SIZE
        or stage1_offset & 3
    ):
        raise DeviceLayoutError(
            "entry/stage1 offsets must be 4-byte aligned after image headers"
        )
    if entry_offset >= chain_size:
        raise DeviceLayoutError("entry_offset lies outside the linked code image")
    if stage1_offset >= chain_size:
        raise DeviceLayoutError("stage1_offset lies outside the linked code image")
    if adt_size > 0xFFFFFFFF:
        raise DeviceLayoutError("ADT size exceeds XNU deviceTreeLength (u32)")

    phys_base = facts.dram_base
    if xnu_mem_size > 0xFFFFFFFFFFFFFFFF - phys_base:
        raise DeviceLayoutError("xnu phys_base + mem_size overflows 64 bits")
    if xnu_mem_size > 0xFFFFFFFFFFFFFFFF - xnu_virt_base:
        raise DeviceLayoutError("xnu virt_base + mem_size overflows 64 bits")
    phys_end = phys_base + xnu_mem_size
    if xnu_mem_size_actual != 0 and xnu_mem_size_actual < xnu_mem_size:
        raise DeviceLayoutError("xnu_mem_size_actual must be 0 or >= xnu_mem_size")
    if xnu_top_of_kernel_data < phys_base or xnu_top_of_kernel_data > phys_end:
        raise DeviceLayoutError(
            "xnu_top_of_kernel_data must be within [phys_base, phys_base+mem_size]"
        )
    if xnu_top_of_kernel_data & (XNU_ARM64_PAGE_SIZE - 1):
        raise DeviceLayoutError(
            "xnu_top_of_kernel_data must be 16 KiB page aligned (0x4000)"
        )

    payload_offset = align_up(chain_span_end, page)
    payload_end = _add_u64(payload_offset, payload_size, "payload end")
    kernel_offset_min = align_up(payload_end, page)
    if kernel_text_vmaddr & (page - 1):
        raise DeviceLayoutError(
            "kernel_text_vmaddr must be page aligned for bootstrap block mapping"
        )
    desired_kernel_offset = (
        kernel_text_vmaddr - image_base
    ) % XNU_BOOTSTRAP_L2_BLOCK_SIZE
    kernel_offset = kernel_offset_min + (
        (desired_kernel_offset - kernel_offset_min) % XNU_BOOTSTRAP_L2_BLOCK_SIZE
    )
    kernel_base = _add_u64(image_base, kernel_offset, "kernel_base")
    if (kernel_base & (XNU_BOOTSTRAP_L2_BLOCK_SIZE - 1)) != (
        kernel_text_vmaddr & (XNU_BOOTSTRAP_L2_BLOCK_SIZE - 1)
    ):
        raise DeviceLayoutError(
            "kernel_base and kernel_text_vmaddr must share the same 32 MiB "
            "bootstrap block offset for open-source start.s L2 block mapping"
        )
    kernel_region_size = align_up(kernel_size, page)
    kernel_end = _add_u64(kernel_base, kernel_region_size, "kernel region end")
    kernel_region_offset_end = kernel_offset + kernel_region_size
    adt_offset = align_up(kernel_region_offset_end, page)
    adt_base = _add_u64(image_base, adt_offset, "adt_base")
    adt_region_size = align_up(adt_size, page)
    adt_region_end_offset = _add_u64(
        adt_offset, adt_region_size, "ADT region offset end"
    )
    handoff_offset = align_up(adt_region_end_offset, page)
    handoff_base = _add_u64(image_base, handoff_offset, "handoff_base")
    handoff_region_size = align_up(handoff_size, page)
    handoff_end = _add_u64(handoff_base, handoff_region_size, "handoff region end")
    image_size = _add_u64(handoff_offset, handoff_region_size, "image_size")
    image_end = _add_u64(image_base, image_size, "image end")
    if image_end > phys_end:
        raise DeviceLayoutError("device image does not fit inside the XNU physical window")
    if xnu_top_of_kernel_data < image_end:
        raise DeviceLayoutError(
            "xnu_top_of_kernel_data must be >= the end of the device image "
            "(including ADT and boot_args storage)"
        )

    # XNU start.s:560-583 computes x18 = kernel header PA - physBase and
    # adjusts virtBase/physBase to the kernel header; x22 must therefore equal
    # the linked __TEXT vmaddr of the flattened kernel.
    if kernel_base < phys_base:
        raise DeviceLayoutError("kernel_base is below xnu_phys_base")
    kernel_phys_delta = kernel_base - phys_base
    if kernel_phys_delta >= xnu_mem_size:
        raise DeviceLayoutError("kernel_base lies outside the XNU memory window")
    boot_text_kva = _add_u64(
        xnu_virt_base, kernel_phys_delta, "virt_base + kernel header delta"
    )
    if boot_text_kva != kernel_text_vmaddr:
        raise DeviceLayoutError(
            "xnu_virt_base + (kernel_base - phys_base) must equal the kernel "
            "__TEXT vmaddr (start.s:560-583 bootstrap KVA base)"
        )
    if kernel_end > phys_end:
        raise DeviceLayoutError("kernel region exceeds the XNU physical window")
    if kernel_end > xnu_top_of_kernel_data:
        raise DeviceLayoutError(
            "xnu_top_of_kernel_data must be >= the end of the kernel region"
        )
    if xnu_entry_offset >= kernel_size:
        raise DeviceLayoutError("xnu_entry_offset lies outside the kernel slice")
    if xnu_entry_offset & 3:
        raise DeviceLayoutError("xnu_entry_offset must be 4-byte aligned")
    kernel_entry = _add_u64(kernel_base, xnu_entry_offset, "kernel_entry")
    if kernel_entry >= kernel_end:
        raise DeviceLayoutError("kernel_entry outside the kernel region")
    if kernel_entry >= xnu_top_of_kernel_data:
        raise DeviceLayoutError("kernel_entry must be below top_of_kernel_data")

    if adt_base < kernel_end:
        raise DeviceLayoutError("ADT must follow the flattened kernel region")
    adt_end = _add_u64(adt_base, adt_size, "ADT end")
    adt_region_end = _add_u64(adt_base, adt_region_size, "ADT region end")
    if adt_end > xnu_top_of_kernel_data or adt_end > phys_end:
        raise DeviceLayoutError(
            "ADT end must fit inside [kernel_end, top_of_kernel_data]"
        )
    if handoff_base < adt_region_end:
        raise DeviceLayoutError("handoff storage must follow the ADT region")
    if handoff_end > xnu_top_of_kernel_data or handoff_end > phys_end:
        raise DeviceLayoutError(
            "boot_args handoff storage must fit below xnu_top_of_kernel_data"
        )
    if handoff_end > image_end:
        raise DeviceLayoutError("handoff storage exceeds the device image")

    device_tree_kva = _add_u64(
        xnu_virt_base, adt_base - phys_base, "deviceTreeP KVA"
    )
    boot_args_kva = _add_u64(
        xnu_virt_base, handoff_base - phys_base, "boot_args KVA"
    )
    end_kern_kva = _add_u64(
        kernel_text_vmaddr, kernel_region_size, "end_kern KVA"
    )
    mapped_kva_end = xnu_virt_base + xnu_mem_size
    if device_tree_kva < boot_text_kva or boot_args_kva < boot_text_kva:
        raise DeviceLayoutError(
            "deviceTreeP/boot_args KVA must be within the XNU bootstrap mapping"
        )
    if device_tree_kva < end_kern_kva or boot_args_kva < end_kern_kva:
        raise DeviceLayoutError(
            "deviceTreeP/boot_args KVA must be >= end_kern KVA"
        )
    if boot_args_kva + handoff_region_size > mapped_kva_end:
        raise DeviceLayoutError("boot_args KVA exceeds the XNU memory window")

    stage1_entry = _add_u64(image_base, stage1_offset, "stage1 entry")
    if stage1_entry & 3:
        raise DeviceLayoutError("stage1 entry must be 4-byte aligned")

    regions: list[Region] = []
    if image_base > phys_base:
        regions.append(Region(phys_base, image_base - phys_base, MEMORY_USABLE))
    regions.append(Region(image_base, kernel_base - image_base, MEMORY_BOOTLOADER))
    regions.append(Region(kernel_base, kernel_region_size, MEMORY_KERNEL))
    regions.append(Region(adt_base, adt_region_size, MEMORY_ADT))
    regions.append(Region(handoff_base, handoff_region_size, MEMORY_RESERVED))
    if phys_end > handoff_end:
        regions.append(
            Region(handoff_end, phys_end - handoff_end, MEMORY_USABLE)
        )
    check_regions(regions, page)

    return LayoutPlan(
        page_size=page,
        image_load_base=image_base,
        image_size=image_size,
        arm64_text_offset=facts.arm64_text_offset,
        arm64_image_flags=facts.arm64_image_flags,
        arm64_image_base_align=facts.arm64_image_base_align,
        entry_offset=entry_offset,
        stage1_offset=stage1_offset,
        stage1_entry=stage1_entry,
        payload_offset=payload_offset,
        payload_size=payload_size,
        kernel_base=kernel_base,
        kernel_offset=kernel_offset,
        kernel_size=kernel_size,
        kernel_region_size=kernel_region_size,
        kernel_entry=kernel_entry,
        kernel_entry_offset=xnu_entry_offset,
        kernel_text_vmaddr=kernel_text_vmaddr,
        adt_base=adt_base,
        adt_offset=adt_offset,
        adt_size=adt_size,
        adt_region_size=adt_region_size,
        handoff_offset=handoff_offset,
        handoff_base=handoff_base,
        handoff_size=handoff_region_size,
        handoff_end=handoff_end,
        boot_args_phys=handoff_base,
        boot_args_kva=boot_args_kva,
        device_tree_phys=adt_base,
        device_tree_kva=device_tree_kva,
        bootstrap_kva_start=boot_text_kva,
        bootstrap_phys_start=kernel_base,
        bootstrap_phys_end=phys_end,
        end_kern_phys=kernel_end,
        end_kern_kva=end_kern_kva,
        xnu_virt_base=xnu_virt_base,
        xnu_phys_base=phys_base,
        xnu_mem_size=xnu_mem_size,
        xnu_mem_size_actual=xnu_mem_size_actual,
        xnu_top_of_kernel_data=xnu_top_of_kernel_data,
        xnu_boot_flags=xnu_boot_flags,
        regions=tuple(regions),
    )
