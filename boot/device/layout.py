#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Real-device boot image layout and container format helpers (T-M1-23).

This module is shared by boot/device/build.py, boot/integrate.py and the
host tests.  It keeps the Python mirror of raphael_device_image_header_t
(written to the image at offset 0x40 after the 64-byte arm64 Image header),
the deterministic gzip codec and the page-aligned real-device layout planner
consistent with boards/raphael/board.toml and the shared C ABI.

Numbers used here come from boards/raphael/board.toml (validated by
tools/check) or are structural ABI constants (arm64 Image header size,
device header size/offset, page alignment for UEFI memory-map descriptors).
Unconfirmed runtime addresses (image load base, XNU virtBase/topOfKernelData,
XNU entry offset) are explicit planner arguments, never defaults.
"""
from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass

DEVICE_HEADER_MAGIC = 0x56454452  # "RDEV" little-endian
DEVICE_HEADER_VERSION = 1
DEVICE_HEADER_SIZE = 96
DEVICE_HEADER_OFFSET = 64
ARM64_HEADER_SIZE = 64
ARM64_IMAGE_MAGIC = 0x644D5241
ARM64_NOP = 0xD503201F

# Must stay in sync with boot/common/include/raphael_boot_contract.h.
MEMORY_USABLE = 0
MEMORY_RESERVED = 1
MEMORY_BOOTLOADER = 2
MEMORY_KERNEL = 3
MEMORY_ADT = 4
MAX_MEMORY_REGIONS = 32

HEADER_FORMAT = "<IHH" + "Q" * 11
assert struct.calcsize(HEADER_FORMAT) == DEVICE_HEADER_SIZE
ARM64_HEADER_FORMAT = "<IIQQQQQQII"
assert struct.calcsize(ARM64_HEADER_FORMAT) == ARM64_HEADER_SIZE


class DeviceLayoutError(ValueError):
    """Raised when device boot layout input/format is invalid."""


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
    adt_base: int
    adt_offset: int
    adt_size: int
    adt_region_size: int
    kernel_base: int
    kernel_offset: int
    kernel_size: int
    kernel_region_size: int
    kernel_entry: int
    kernel_entry_offset: int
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


def plan_layout(
    facts: BoardBootFacts,
    *,
    chain_size: int,
    chain_span_end: int,
    payload_size: int,
    adt_size: int,
    kernel_size: int,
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
    """Plan the deterministic page-aligned device image layout."""
    if not isinstance(facts, BoardBootFacts):
        raise DeviceLayoutError("facts must be BoardBootFacts")
    page = facts.page_size
    validate_image_base(facts, image_base)
    chain_size = require_int(chain_size, "chain_size", minimum=1)
    chain_span_end = require_int(chain_span_end, "chain_span_end", minimum=1)
    payload_size = require_int(payload_size, "payload_size", minimum=1)
    adt_size = require_int(adt_size, "adt_size", minimum=1)
    kernel_size = require_int(kernel_size, "kernel_size", minimum=1)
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
    if xnu_top_of_kernel_data & (page - 1):
        raise DeviceLayoutError("xnu_top_of_kernel_data must be page aligned")

    payload_offset = align_up(chain_span_end, page)
    if payload_offset > 0xFFFFFFFFFFFFFFFF - payload_size:
        raise DeviceLayoutError("payload_offset + payload_size overflows")
    adt_offset = align_up(payload_offset + payload_size, page)
    adt_base = image_base + adt_offset
    if adt_base > 0xFFFFFFFFFFFFFFFF:
        raise DeviceLayoutError("adt_base overflows 64 bits")
    adt_region_size = align_up(adt_size, page)
    kernel_base = adt_base + adt_region_size
    if kernel_base > 0xFFFFFFFFFFFFFFFF:
        raise DeviceLayoutError("kernel_base overflows 64 bits")
    kernel_region_size = align_up(kernel_size, page)
    kernel_end = kernel_base + kernel_region_size
    if kernel_end > 0xFFFFFFFFFFFFFFFF:
        raise DeviceLayoutError("kernel region overflows 64 bits")
    image_size = kernel_end - image_base
    if image_base + image_size > phys_end:
        raise DeviceLayoutError("device image does not fit inside the XNU physical window")
    if xnu_top_of_kernel_data < kernel_end:
        raise DeviceLayoutError(
            "xnu_top_of_kernel_data must be >= the end of the kernel region"
        )
    if xnu_entry_offset >= kernel_size:
        raise DeviceLayoutError("xnu_entry_offset lies outside the kernel slice")
    if xnu_entry_offset & 3:
        raise DeviceLayoutError("xnu_entry_offset must be 4-byte aligned")
    kernel_entry = kernel_base + xnu_entry_offset
    if kernel_entry < kernel_base or kernel_entry >= kernel_end:
        raise DeviceLayoutError("kernel_entry outside the kernel region")
    if kernel_entry >= xnu_top_of_kernel_data:
        raise DeviceLayoutError("kernel_entry must be below top_of_kernel_data")
    stage1_entry = image_base + stage1_offset
    if stage1_entry & 3:
        raise DeviceLayoutError("stage1 entry must be 4-byte aligned")

    regions: list[Region] = []
    if image_base > phys_base:
        regions.append(Region(phys_base, image_base - phys_base, MEMORY_USABLE))
    regions.append(Region(image_base, adt_base - image_base, MEMORY_BOOTLOADER))
    regions.append(Region(adt_base, kernel_base - adt_base, MEMORY_ADT))
    regions.append(Region(kernel_base, kernel_end - kernel_base, MEMORY_KERNEL))
    if phys_end > kernel_end:
        regions.append(Region(kernel_end, phys_end - kernel_end, MEMORY_USABLE))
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
        adt_base=adt_base,
        adt_offset=adt_offset,
        adt_size=adt_size,
        adt_region_size=adt_region_size,
        kernel_base=kernel_base,
        kernel_offset=kernel_base - image_base,
        kernel_size=kernel_size,
        kernel_region_size=kernel_region_size,
        kernel_entry=kernel_entry,
        kernel_entry_offset=xnu_entry_offset,
        xnu_virt_base=xnu_virt_base,
        xnu_phys_base=phys_base,
        xnu_mem_size=xnu_mem_size,
        xnu_mem_size_actual=xnu_mem_size_actual,
        xnu_top_of_kernel_data=xnu_top_of_kernel_data,
        xnu_boot_flags=xnu_boot_flags,
        regions=tuple(regions),
    )
