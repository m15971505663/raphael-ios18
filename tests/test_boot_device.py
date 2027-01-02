"""Host tests for T-M1-23/T-M1-27 real-device boot layout, Mach-O flatten
and ABL entry integration.

These tests catch:
  - board [boot]/[memory] fact parsing/validation defects and arm64 Image
    load-base alignment violations (dram_base, text_offset, 2 MiB base);
  - arm64 Image/device header encoding/decoding, deterministic gzip and
    memory-map planning defects (alignment, ordering, overlap, bounds);
  - linked boot/device image build regressions: non-deterministic bytes,
    wrong arm64 header branch/image_size/text_offset/flags, nonzero device
    header slot, missing symbols/undefined symbols or non-AArch64 ELF;
  - boot/integrate.py --target device manifest/image mismatch, non-canonical
    gzip, layout/region/slice tampering, bad boot v0 header fields and
    private/tracked path or failure-path regressions;
  - C stage1 planner defects (header/handoff/menu/darwin failures jumping or
    mutating caller output) via host tests and source mutations;
  - kernel Mach-O raw-copy regressions (segment VM-offset flatten, BSS
    zero-fill, LC_UNIXTHREAD/LC_MAIN entry, malformed/overlap/out-of-bounds/
    unsupported load command rejection) and XNU start.s bootstrap KVA
    mapping regressions (boot_args/ADT below kernel_end or outside
    [end_kern, topOfKernelData]).
"""
from __future__ import annotations

import copy
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "tools" / "build"
INTEGRATE = ROOT / "boot" / "integrate.py"
LAYOUT = ROOT / "boot" / "device" / "layout.py"
DEVICE_BUILD_SH = ROOT / "boot" / "device" / "build.sh"
DEVICE_RUN_TESTS = ROOT / "boot" / "device" / "run_tests.sh"
DEVICE_PLAN_C = ROOT / "boot" / "device" / "src" / "device_plan.c"
DEVICE_TEST_C = ROOT / "boot" / "device" / "tests" / "test_device.c"

IMAGE_BASE = 0x80080000
XNU_VIRT_BASE = 0xFFFFFE0006000000
XNU_TOP_OF_KERNEL_DATA = 0x80100000
XNU_ENTRY_OFFSET = 0x100
PHYS_BASE = 0x80000000


def _load_module_from(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


layout = _load_module_from("raphael_device_test_layout", LAYOUT)
integrate = _load_module_from("raphael_device_test_integrate", INTEGRATE)
bootimg = _load_module_from(
    "raphael_device_test_bootimg", ROOT / "boot" / "pack" / "bootimg.py"
)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _prop(key: str, value: bytes) -> bytes:
    key_raw = key.encode("utf-8") + b"\0"
    key_raw = key_raw.ljust(32, b"\0")
    return key_raw + struct.pack("<I", len(value)) + value + b"\0" * ((-len(value)) & 3)


def _node(props: list[tuple[str, bytes]], children: list[bytes]) -> bytes:
    out = struct.pack("<II", len(props), len(children))
    for key, value in props:
        out += _prop(key, value)
    return out + b"".join(children)


def _s(value: str) -> bytes:
    return value.encode("utf-8") + b"\0"


def synthetic_adt(
    *,
    model: str = "iPhone10,3",
    target_type: str = "D22",
    target_sub_type: str = "D22AP",
    compatible: tuple[str, ...] = ("D22AP", "iPhone10,3", "AppleARM"),
    product_name: str = "iPhone X",
    crypto_hash_method: str = "sha2-384",
) -> bytes:
    product = _node(
        [("name", _s("product")), ("product-name", _s(product_name))], []
    )
    chosen = _node(
        [("name", _s("chosen")), ("crypto-hash-method", _s(crypto_hash_method))],
        [],
    )
    root = _node(
        [
            ("name", _s("device-tree")),
            ("model", _s(model)),
            ("target-type", _s(target_type)),
            ("target-sub-type", _s(target_sub_type)),
            ("compatible", b"".join(_s(item) for item in compatible)),
            ("device_type", _s("bootrom")),
        ],
        [product, chosen],
    )
    return root


MACHO_HEADER_SIZE = 32
MACHO_SEGMENT_CMD_SIZE = 72
MACHO_SEGMENT_COUNT = 5
MACHO_ENTRY_CMD_OFFSET = MACHO_HEADER_SIZE + MACHO_SEGMENT_CMD_SIZE * MACHO_SEGMENT_COUNT
SYNTHETIC_TEXT_VMADDR = 0xFFFFFE0006085000


IDENTITY_MODEL = "RAPHAEL"
IDENTITY_COMPATIBLE = ("qcom,sm8150-cdp", "qcom,sm8150", "qcom,cdp")
IDENTITY_BOARD_ID = (0x28, 0x0)
IDENTITY_MSM_ID = (0x153, 0x20000)


def _u32s(*values: int) -> bytes:
    return struct.pack(f">{len(values)}I", *values)


def _fdt_encode_tree(
    root: tuple[str, list[tuple[str, bytes]], list[tuple]],
    *,
    boot_cpuid_phys: int = 0,
    rsvmap: tuple[tuple[int, int], ...] = (),
    version: int = 17,
    last_comp_version: int = 16,
) -> bytes:
    """Encode a synthetic FDT tree tuple (independent of production code)."""
    strings = bytearray()
    offsets: dict[str, int] = {}

    def add_string(name: str) -> int:
        if name not in offsets:
            offsets[name] = len(strings)
            strings.extend(name.encode("ascii") + b"\0")
        return offsets[name]

    tokens = bytearray()

    def emit(node: tuple[str, list[tuple[str, bytes]], list[tuple]]) -> None:
        name, props, children = node
        tokens.extend(struct.pack(">I", 1))
        raw = name.encode("ascii") + b"\0"
        tokens.extend(raw + b"\0" * ((-len(raw)) & 3))
        for prop_name, value in props:
            tokens.extend(struct.pack(">III", 3, len(value), add_string(prop_name)))
            tokens.extend(value + b"\0" * ((-len(value)) & 3))
        for child in children:
            emit(child)
        tokens.extend(struct.pack(">I", 2))

    emit(root)
    tokens.extend(struct.pack(">I", 9))
    off_rsvmap = 40
    rsv = bytearray()
    for addr, size in rsvmap:
        rsv.extend(struct.pack(">QQ", addr, size))
    rsv.extend(b"\0" * 16)
    off_struct = off_rsvmap + len(rsv)
    off_strings = off_struct + len(tokens)
    totalsize = off_strings + len(strings)
    header = struct.pack(
        ">10I",
        0xD00DFEED,
        totalsize,
        off_struct,
        off_strings,
        off_rsvmap,
        version,
        last_comp_version,
        boot_cpuid_phys,
        len(strings),
        len(tokens),
    )
    return header + bytes(rsv) + bytes(tokens) + bytes(strings)


def _identity_props(
    *,
    model: str = IDENTITY_MODEL,
    compatible: tuple[str, ...] = IDENTITY_COMPATIBLE,
    board_id: tuple[int, ...] = IDENTITY_BOARD_ID,
    msm_id: tuple[int, ...] | None = IDENTITY_MSM_ID,
) -> list[tuple[str, bytes]]:
    props: list[tuple[str, bytes]] = [
        ("model", _s(model)),
        ("compatible", b"".join(_s(item) for item in compatible)),
        ("qcom,board-id", _u32s(*board_id)),
    ]
    if msm_id is not None:
        props.append(("qcom,msm-id", _u32s(*msm_id)))
    return props


def synthetic_fdt(
    *,
    model: bytes = b"RAPHAEL\0",
    extra_prop: tuple[str, bytes] | None = None,
    version: int = 17,
    last_comp_version: int = 16,
    compatible: tuple[str, ...] = IDENTITY_COMPATIBLE,
    board_id: tuple[int, ...] = IDENTITY_BOARD_ID,
    msm_id: tuple[int, ...] | None = IDENTITY_MSM_ID,
) -> bytes:
    """Build a minimal valid RAPHAEL-identity FDT (version 17) fixture."""
    props: list[tuple[str, bytes]] = [("model", model)]
    if extra_prop is not None:
        props.append(extra_prop)
    if compatible:
        props.append(("compatible", b"".join(_s(item) for item in compatible)))
    if board_id:
        props.append(("qcom,board-id", _u32s(*board_id)))
    if msm_id is not None:
        props.append(("qcom,msm-id", _u32s(*msm_id)))
    return _fdt_encode_tree(
        ("", props, []),
        version=version,
        last_comp_version=last_comp_version,
    )


def synthetic_base_fdt(
    *,
    model: str = "Qualcomm Technologies, Inc. SM8150 v2 SoC",
    compatible: tuple[str, ...] = ("qcom,sm8150",),
    board_id: tuple[int, ...] = (0x0, 0x0),
    msm_id: tuple[int, ...] | None = (0x153, 0x20000),
) -> bytes:
    """Synthetic generic base FDT with labels/phandles for overlay tests."""
    props = _identity_props(
        model=model,
        compatible=compatible,
        board_id=board_id,
        msm_id=msm_id,
    )
    props.append(("#address-cells", _u32s(1)))
    props.append(("#size-cells", _u32s(1)))
    intc = (
        "intc",
        [("phandle", _u32s(1)), ("compatible", _s("qcom,intc"))],
        [],
    )
    pin0 = (
        "pin@0",
        [("phandle", _u32s(3)), ("status", _s("okay"))],
        [],
    )
    pinctrl = (
        "pinctrl@2",
        [("phandle", _u32s(2)), ("compatible", _s("qcom,pinctrl"))],
        [pin0],
    )
    serial = (
        "serial@4",
        [
            ("phandle", _u32s(4)),
            ("pinctrl-0", _u32s(2, 3)),
            ("status", _s("okay")),
        ],
        [],
    )
    soc = (
        "soc",
        [("phandle", _u32s(5)), ("compatible", _s("simple-bus"))],
        [intc, pinctrl, serial],
    )
    symbols = (
        "__symbols__",
        [
            ("intc", _s("/soc/intc")),
            ("pinctrl", _s("/soc/pinctrl@2")),
            ("pin0", _s("/soc/pinctrl@2/pin@0")),
            ("i2c0", _s("/soc/serial@4")),
        ],
        [],
    )
    return _fdt_encode_tree(("", props, [soc, symbols]))


def synthetic_overlay_fdt(
    *,
    model: str = IDENTITY_MODEL,
    compatible: tuple[str, ...] = IDENTITY_COMPATIBLE,
    board_id: tuple[int, ...] = IDENTITY_BOARD_ID,
    msm_id: tuple[int, ...] | None = None,
    extra_root_prop: tuple[str, bytes] | None = None,
) -> bytes:
    """Synthetic DTBO overlay exercising fixups/local refs/symbols/merge."""
    root_props = _identity_props(
        model=model,
        compatible=compatible,
        board_id=board_id,
        msm_id=msm_id,
    )
    if extra_root_prop is not None:
        root_props.append(extra_root_prop)
    newdev = (
        "newdev@5",
        [
            ("phandle", _u32s(0x20)),
            ("compatible", _s("qcom,newdev")),
            ("pinctrl-0", _u32s(0x10)),
            ("base-handle", _u32s(0xFFFFFFFF)),
            ("local-fixup-ref", _u32s(0x20)),
        ],
        [],
    )
    fragment0 = (
        "fragment@0",
        [("target", _u32s(5))],
        [
            (
                "__overlay__",
                [("newprop", _s("added")), ("soc-extra", _u32s(7))],
                [newdev],
            )
        ],
    )
    fragment1 = (
        "fragment@1",
        [("target-path", _s("/soc/pinctrl@2"))],
        [
            (
                "__overlay__",
                [("status", _s("disabled"))],
                [
                    (
                        "pin@0",
                        [
                            ("phandle", _u32s(0x10)),
                            ("status", _s("disabled")),
                        ],
                        [],
                    )
                ],
            )
        ],
    )
    symbols = (
        "__symbols__",
        [
            ("newdev", _s("/fragment@0/__overlay__/newdev@5")),
        ],
        [],
    )
    fixups = (
        "__fixups__",
        [
            ("i2c0", _s("/fragment@0/__overlay__/newdev@5:base-handle:0")),
        ],
        [],
    )
    local_fixups = (
        "__local_fixups__",
        [],
        [
            (
                "fragment@0",
                [],
                [
                    (
                        "__overlay__",
                        [],
                        [
                            (
                                "newdev@5",
                                [
                                    ("pinctrl-0", _u32s(0)),
                                    ("local-fixup-ref", _u32s(0)),
                                ],
                                [],
                            )
                        ],
                    )
                ],
            )
        ],
    )
    return _fdt_encode_tree(
        (
            "",
            root_props,
            [fragment0, fragment1, symbols, fixups, local_fixups],
        )
    )


def synthetic_dtbo(overlays: list[bytes], *, version: int = 0) -> bytes:
    """Build a synthetic Qualcomm DTBO table image."""
    header_size = 32
    entry_size = 32
    count = len(overlays)
    entries_offset = header_size
    table_end = entries_offset + count * entry_size
    offsets: list[int] = []
    cursor = (table_end + 4095) & ~4095
    for overlay in overlays:
        offsets.append(cursor)
        cursor += len(overlay)
    total_size = cursor
    out = bytearray(total_size)
    struct.pack_into(
        ">8I",
        out,
        0,
        0xD7B7AB1E,
        total_size,
        header_size,
        entry_size,
        count,
        entries_offset,
        4096,
        version,
    )
    for index, (overlay, offset) in enumerate(zip(overlays, offsets)):
        struct.pack_into(
            ">IIII", out, entries_offset + index * entry_size, len(overlay), offset, 0, 0
        )
        out[offset:offset + len(overlay)] = overlay
    return bytes(out)


def synthetic_stock_boot(base_fdts: list[bytes], *, max_size: int | None = None) -> bytes:
    """Build a synthetic stock Android boot v0 image with appended FDTS."""
    flat = b"stock-kernel-flat-fixture" * 8
    kernel = layout.deterministic_gzip(flat) + b"".join(base_fdts)
    image = bootimg.pack_boot_image(
        kernel=kernel,
        ramdisk=b"STOCK-RAMDISK",
        header_version=0,
        base=0,
        kernel_offset=0x8000,
        ramdisk_offset=0x0,
        tags_offset=0x100,
        page_size=4096,
        name="raphael",
        cmdline="",
        extra_cmdline="",
        max_size=max_size,
    )
    return image


def synthetic_macho(
    *,
    text_vmaddr: int = SYNTHETIC_TEXT_VMADDR,
    entry_source: str = "lc_unixthread",
    entry_offset: int = 0x3100,
    data_filesize: int = 0x1000,
    text_exec_filesize: int = 0x1000,
) -> bytes:
    """Build a compact Mach-O 64 LE AArch64 fixture with VM/file deltas.

    Segments (VM order): __TEXT, __DATA (BSS tail), __TEXT_EXEC, __CTF
    (unmapped file-only), __LINKEDIT.  File offsets are deliberately
    different from VM offsets so a raw copy cannot satisfy flattened layout.
    """
    file_size = 0x7000
    image = bytearray(file_size)
    for index in range(file_size):
        image[index] = (index * 7 + 3) & 0xFF
    normal_prot = 5 if entry_source == "lc_main" else 1
    segments = [
        ("__TEXT", text_vmaddr, 0x1000, 0x0, 0x1000, normal_prot, normal_prot),
        ("__DATA", text_vmaddr + 0x1000, 0x2000, 0x2000, 0x1000, 3, 3),
        ("__TEXT_EXEC", text_vmaddr + 0x3000, 0x1000, 0x4000, text_exec_filesize, 5, 5),
        ("__CTF", text_vmaddr + 0x4000, 0x0, 0x5000, 0x800, 1, 1),
        ("__LINKEDIT", text_vmaddr + 0x4000, 0x1000, 0x6000, 0x800, 1, 1),
    ]
    image[0x2000:0x3000] = bytes((0xA0 + (i & 0x0F)) for i in range(0x1000))
    image[0x4000:0x5000] = bytes((0x50 + (i & 0x0F)) for i in range(0x1000))
    image[0x5000:0x5800] = bytes((0xC0 + (i & 0x0F)) for i in range(0x800))
    image[0x6000:0x6800] = bytes((0x10 + (i & 0x0F)) for i in range(0x800))
    entry_cmd = bytearray()
    if entry_source == "lc_unixthread":
        entry_cmd = bytearray(288)
        struct.pack_into("<IIII", entry_cmd, 0, 0x5, 288, 6, 68)
        struct.pack_into("<Q", entry_cmd, 16 + 32 * 8, text_vmaddr + entry_offset)
    elif entry_source == "lc_main":
        entry_cmd = bytearray(24)
        struct.pack_into("<IIQQ", entry_cmd, 0, 0x80000028, 24, entry_offset, 0)
    else:
        raise ValueError(entry_source)
    uuid_cmd = struct.pack("<II16s", 0x1B, 24, bytes(range(16)))
    commands = bytearray()
    for name, vmaddr, vmsize, fileoff, filesize, initprot, maxprot in segments:
        raw_name = name.encode("ascii")
        raw_name = raw_name + b"\0" * (16 - len(raw_name))
        commands += struct.pack(
            "<II16sQQQQIIII",
            0x19,
            72,
            raw_name,
            vmaddr,
            vmsize,
            fileoff,
            filesize,
            maxprot,
            initprot,
            0,
            0,
        )
    commands += entry_cmd + uuid_cmd
    struct.pack_into(
        "<IIIIIIII",
        image,
        0,
        0xFEEDFACF,
        0x0100000C,
        0x00000002,
        2,
        MACHO_SEGMENT_COUNT + 2,
        len(commands),
        0,
        0,
    )
    image[32:32 + len(commands)] = commands
    return bytes(image)


BOARD_TEMPLATE = """schema_version = 1

[project]
name = "raphael-ios18"
device = "raphael"
soc = "sm8150"

[adt]
model = "iPhone10,3"
target_type = "D22"
target_sub_type = "D22AP"
compatible = ["D22AP", "iPhone10,3", "AppleARM"]
product_name = "iPhone X"
crypto_hash_method = "sha2-384"
unique_chip_id = "required"

[memory]
xnu_owned_size = "0x10000000"

[storage]
sector_size = 4096
boot_size_bytes = "0x8000000"

[boot]
page_size = 4096
header_version = 0
kernel_addr = "0x8000"
ramdisk_addr = "0x0"
second_addr = "0x0"
tags_addr = "0x100"
dtb_addr = "0x0"
dram_base = "0x80000000"
arm64_text_offset = "0x80000"
arm64_image_flags = "0xa"
arm64_image_base_align = "0x200000"
fdt_model = "RAPHAEL"
fdt_compatible = ["qcom,sm8150-cdp", "qcom,sm8150", "qcom,cdp"]
fdt_board_id = ["0x28", "0x0"]
fdt_msm_id = ["0x153", "0x20000"]
"""

PROFILES = {
    "daily": ["console", "raphael_boot_mode"],
    "debug": ["console", "raphael_debug"],
    "recovery": [],
}

SUBSYSTEM_MANIFEST = """schema_version = 1
name = "core-kernel"
status = "porting"
description = "fixture subsystem"
depends = []
modules = ["common/sample"]
host_tests = []
device_smoke = []
boot_args = [
  { name = "console", kind = "daily", default = "ttyS0", owner = "core-kernel", source = "fixture" },
  { name = "raphael_boot_mode", kind = "daily", default = "quiet mode", owner = "core-kernel", source = "fixture" },
  { name = "raphael_debug", kind = "debug-only", default = "1", owner = "core-kernel", source = "fixture" },
]
evidence = []
next_action = "fixture"
limits = []
"""

SAMPLE_MODULE_JSON = {
    "schema_version": 1,
    "name": "sample",
    "subsystem": "core-kernel",
    "description": "fixture module",
    "sources": ["sample.c"],
    "include_dirs": [],
    "depends": [],
    "exports": [],
    "tests": [],
    "link_check": {
        "symbol": "raphael_sample_probe",
        "marker": "raphael-sample-marker",
    },
}


def _compiler() -> str | None:
    for name in ("clang", "clang-18", "gcc", "cc"):
        found = shutil.which(name)
        if found:
            return found
    return None


def _cross_tools() -> tuple[str, str, str] | None:
    clang = shutil.which("clang") or shutil.which("clang-18")
    ld_lld = (
        shutil.which("ld.lld")
        or shutil.which("ld.lld-18")
        or shutil.which("lld")
    )
    nm_tool = shutil.which("llvm-nm") or shutil.which("nm")
    if not (clang and ld_lld and nm_tool):
        return None
    return clang, ld_lld, nm_tool


def _elf_header(data: bytes) -> tuple[bool, bool, int, int, int]:
    if data[:4] != b"\x7fELF":
        raise AssertionError("not ELF")
    (e_type, e_machine) = struct.unpack_from("<HH", data, 16)
    e_entry = struct.unpack_from("<Q", data, 24)[0]
    return (len(data) > 0 and data[4] == 2, data[5] == 1, e_type, e_machine, e_entry)


def _all_symbols(nm_tool: str, path: Path) -> dict[str, int]:
    cp = subprocess.run([nm_tool, str(path)], capture_output=True, text=True)
    if cp.returncode != 0:
        raise AssertionError(cp.stderr)
    symbols: dict[str, int] = {}
    for line in cp.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 3:
            symbols[parts[2]] = int(parts[0], 16)
    return symbols


def _a64_branch_target(word: int, pc: int) -> int | None:
    """Decode an AArch64 B/BL immediate (word & 0x7c000000 == 0x14000000)."""
    if (word & 0x7C000000) not in (0x14000000, 0x94000000):
        return None
    imm = word & 0x03FFFFFF
    if imm & 0x02000000:
        imm -= 0x04000000
    return pc + (imm << 2)


def _undefined_symbols(nm_tool: str, path: Path) -> set[str]:
    cp = subprocess.run(
        [nm_tool, "--undefined-only", str(path)], capture_output=True, text=True
    )
    if cp.returncode != 0:
        raise AssertionError(cp.stderr)
    names: set[str] = set()
    for line in cp.stdout.splitlines():
        parts = line.split()
        if parts:
            names.add(parts[-1])
    return names


def _elf_exec_sections(elf: bytes) -> list[bytes]:
    """Return executable section payloads from a linked ELF64."""
    if len(elf) < 64 or elf[:4] != b"\x7fELF" or elf[4] != 2:
        raise AssertionError("not an ELF64 image")
    e_shoff = struct.unpack_from("<Q", elf, 40)[0]
    e_shentsize = struct.unpack_from("<H", elf, 58)[0]
    e_shnum = struct.unpack_from("<H", elf, 60)[0]
    sections: list[bytes] = []
    for index in range(e_shnum):
        off = e_shoff + index * e_shentsize
        _name, sh_type, sh_flags, _addr, sh_offset, sh_size = struct.unpack_from(
            "<IIQQQQ", elf, off
        )
        if (sh_flags & 0x4) and sh_type != 8 and sh_size:
            sections.append(elf[sh_offset : sh_offset + sh_size])
    return sections


def _unaligned_load_store_count(elf: bytes) -> list[tuple[int, int]]:
    """Find unscaled AArch64 LDUR/STUR immediates not naturally aligned.

    The boot chain runs with the MMU off (Device-nGnRnE data): an unaligned
    multi-byte access raises an Alignment fault.  Clang emits LDUR/STUR for
    unaligned structure copies when -mstrict-align is missing; this scanner
    catches such instructions in linked executable sections.
    """
    bad: list[tuple[int, int]] = []
    for data in _elf_exec_sections(elf):
        for offset in range(0, len(data) - 3, 4):
            word = struct.unpack_from("<I", data, offset)[0]
            if (word & 0x3F200C00) != 0x38000000:
                continue
            opc = (word >> 22) & 0x3
            if opc not in (0, 1):
                continue
            size = 1 << ((word >> 30) & 0x3)
            imm9 = (word >> 12) & 0x1FF
            if imm9 & 0x100:
                imm9 -= 0x200
            if imm9 % size != 0:
                bad.append((offset, word))
    return bad


class BootDeviceLayoutUnitTest(unittest.TestCase):
    def setUp(self) -> None:
        self.board = {
            "boot": {
                "page_size": 4096,
                "header_version": 0,
                "kernel_addr": "0x8000",
                "ramdisk_addr": "0x0",
                "second_addr": "0x0",
                "tags_addr": "0x100",
                "dram_base": "0x80000000",
                "arm64_text_offset": "0x80000",
                "arm64_image_flags": "0xa",
                "arm64_image_base_align": "0x200000",
            },
            "memory": {"xnu_owned_size": "0x10000000"},
        }
        self.facts = layout.parse_board_boot_facts(self.board)

    def _plan_kwargs(self, **overrides):
        kwargs = dict(
            chain_size=0x3000,
            chain_span_end=0x4000,
            payload_size=0x100,
            adt_size=0x1000,
            kernel_size=0x2000,
            kernel_text_vmaddr=XNU_VIRT_BASE + (0x80085000 - PHYS_BASE),
            handoff_size=layout.DEVICE_HANDOFF_REGION_SIZE,
            image_base=IMAGE_BASE,
            entry_offset=0xD0,
            stage1_offset=0x200,
            xnu_virt_base=XNU_VIRT_BASE,
            xnu_top_of_kernel_data=XNU_TOP_OF_KERNEL_DATA,
            xnu_mem_size=0x10000000,
            xnu_mem_size_actual=0,
            xnu_boot_flags=0,
            xnu_entry_offset=0x100,
        )
        kwargs.update(overrides)
        return kwargs

    def test_board_facts_and_image_base_validation(self) -> None:
        repo_board = tomllib.loads(
            (ROOT / "boards/raphael/board.toml").read_text(encoding="utf-8")
        )
        repo_facts = layout.parse_board_boot_facts(repo_board)
        self.assertEqual(repo_facts.page_size, 4096)
        self.assertEqual(repo_facts.header_version, 0)
        self.assertEqual(repo_facts.dram_base, 0x80000000)
        self.assertEqual(repo_facts.arm64_text_offset, 0x80000)
        self.assertEqual(repo_facts.arm64_image_flags, 0xA)
        self.assertEqual(repo_facts.arm64_image_base_align, 0x200000)
        self.assertEqual(repo_facts.xnu_owned_size, 0xBE000000)

        self.assertEqual(self.facts.page_size, 4096)
        self.assertEqual(self.facts.kernel_addr, 0x8000)
        self.assertEqual(self.facts.tags_addr, 0x100)
        self.assertEqual(self.facts.dram_base, 0x80080000 - 0x80000)
        self.assertEqual(self.facts.xnu_owned_size, 0x10000000)

        invalid_boards = []
        bad = copy.deepcopy(self.board)
        bad["boot"]["page_size"] = 3000
        invalid_boards.append(("page not pow2", bad))
        bad = copy.deepcopy(self.board)
        bad["boot"]["header_version"] = 2
        invalid_boards.append(("v2 header", bad))
        bad = copy.deepcopy(self.board)
        bad["boot"]["dram_base"] = "0x80000001"
        invalid_boards.append(("dram misaligned", bad))
        bad = copy.deepcopy(self.board)
        bad["boot"]["arm64_image_base_align"] = "0x300000"
        invalid_boards.append(("base align not pow2", bad))
        bad = copy.deepcopy(self.board)
        bad["boot"]["arm64_text_offset"] = "0x200000"
        invalid_boards.append(("text offset >= base align", bad))
        bad = copy.deepcopy(self.board)
        bad["boot"]["arm64_image_flags"] = "0xa"
        bad["boot"]["dram_base"] = 0x10
        invalid_boards.append(("hex expected", bad))
        bad = copy.deepcopy(self.board)
        bad["memory"]["xnu_owned_size"] = "0x0"
        invalid_boards.append(("zero xnu size", bad))
        bad = copy.deepcopy(self.board)
        del bad["boot"]["dram_base"]
        invalid_boards.append(("missing dram base", bad))
        bad = copy.deepcopy(self.board)
        del bad["memory"]
        invalid_boards.append(("missing memory", bad))
        for label, data in invalid_boards:
            with self.subTest(label=label):
                with self.assertRaises(layout.DeviceLayoutError):
                    layout.parse_board_boot_facts(data)

        self.assertEqual(layout.validate_image_base(self.facts, IMAGE_BASE), IMAGE_BASE)
        for bad_base in (
            0,
            -1,
            True,
            IMAGE_BASE + 1,
            0x80000000,
            0x80100000,
            0x80000001,
        ):
            with self.subTest(base=bad_base):
                with self.assertRaises(layout.DeviceLayoutError):
                    layout.validate_image_base(self.facts, bad_base)

    def test_arm64_header_device_header_and_gzip_codecs(self) -> None:
        header = layout.build_arm64_header(
            entry_offset=0xA0,
            text_offset=0x80000,
            flags=0xA,
            image_size=0x4000,
        )
        parsed = layout.parse_arm64_header(header)
        self.assertEqual(parsed.code0, 0x14000028)
        self.assertEqual(parsed.code1, layout.ARM64_NOP)
        self.assertEqual(parsed.text_offset, 0x80000)
        self.assertEqual(parsed.image_size, 0x4000)
        self.assertEqual(parsed.flags, 0xA)
        self.assertEqual(parsed.magic, layout.ARM64_IMAGE_MAGIC)
        self.assertEqual(parsed.res5, 0)
        self.assertEqual(layout.branch_target_offset(parsed.code0), 0xA0)
        self.assertEqual(layout.branch_target_offset(0x14000000 | 0x03FFFFFF), -4)
        for bad_entry in (1, 2, 1 << 27, 1 << 28):
            with self.subTest(entry=bad_entry):
                with self.assertRaises(layout.DeviceLayoutError):
                    layout.build_arm64_header(
                        entry_offset=bad_entry,
                        text_offset=0,
                        flags=0,
                        image_size=0x1000,
                    )
        with self.assertRaises(layout.DeviceLayoutError):
            layout.build_arm64_header(
                entry_offset=0, text_offset=0, flags=0, image_size=0
            )
        with self.assertRaises(layout.DeviceLayoutError):
            layout.parse_arm64_header(header[:63])
        bad_header = bytearray(header)
        bad_header[56:60] = b"XXXX"
        with self.assertRaises(layout.DeviceLayoutError):
            layout.parse_arm64_header(bytes(bad_header))
        bad_header = bytearray(header)
        struct.pack_into("<Q", bad_header, 48, 1)
        with self.assertRaises(layout.DeviceLayoutError):
            layout.parse_arm64_header(bytes(bad_header))
        with self.assertRaises(layout.DeviceLayoutError):
            layout.branch_target_offset(0x54000000)

        device_header = layout.DeviceHeader(
            image_load_base=IMAGE_BASE,
            image_size=0x13000,
            payload_offset=0xE000,
            payload_size=168,
            kernel_entry=0x80090100,
            xnu_virt_base=XNU_VIRT_BASE,
            xnu_phys_base=PHYS_BASE,
            xnu_mem_size=0x10000000,
            xnu_mem_size_actual=0,
            xnu_top_of_kernel_data=XNU_TOP_OF_KERNEL_DATA,
            xnu_boot_flags=0,
            kernel_base=0x80090000,
            kernel_region_size=0x1000,
            kernel_text_vmaddr=XNU_VIRT_BASE + 0x90000,
            xnu_handoff_offset=0x12000,
            xnu_handoff_size=layout.DEVICE_HANDOFF_REGION_SIZE,
        )
        raw = layout.pack_device_header(device_header)
        self.assertEqual(len(raw), layout.DEVICE_HEADER_SIZE)
        self.assertEqual(len(raw), 136)
        self.assertEqual(struct.unpack_from("<I", raw, 0)[0], layout.DEVICE_HEADER_MAGIC)
        self.assertEqual(layout.parse_device_header(raw), device_header)
        for mutate in ("magic", "version", "size"):
            bad = bytearray(raw)
            if mutate == "magic":
                bad[0] ^= 1
            elif mutate == "version":
                struct.pack_into("<H", bad, 4, 99)
            else:
                struct.pack_into("<H", bad, 6, 64)
            with self.subTest(header=mutate):
                with self.assertRaises(layout.DeviceLayoutError):
                    layout.parse_device_header(bytes(bad))
        with self.assertRaises(layout.DeviceLayoutError):
            layout.parse_device_header(raw[: layout.DEVICE_HEADER_SIZE - 1])
        with self.assertRaises(layout.DeviceLayoutError):
            layout.pack_device_header(
                layout.DeviceHeader(
                    image_load_base=True,
                    image_size=1,
                    payload_offset=0,
                    payload_size=1,
                    kernel_entry=1,
                    xnu_virt_base=1,
                    xnu_phys_base=1,
                    xnu_mem_size=1,
                    xnu_mem_size_actual=0,
                    xnu_top_of_kernel_data=1,
                    xnu_boot_flags=0,
                    kernel_base=1,
                    kernel_region_size=1,
                    kernel_text_vmaddr=1,
                    xnu_handoff_offset=1,
                    xnu_handoff_size=1,
                )
            )

        blob = b"raphael-device-gzip-fixture" * 100
        gz = layout.deterministic_gzip(blob)
        self.assertEqual(gz[:10], b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x02\xff")
        self.assertEqual(gz, layout.deterministic_gzip(blob))
        self.assertEqual(layout.deterministic_gunzip(gz), blob)
        self.assertEqual(layout.deterministic_gunzip(bytearray(gz)), blob)
        for bad in (b"", b"not-gzip", gz[:-1], gz + b"\0", gz[:10] + b"\0" * 8):
            with self.subTest(gz=bad[:12]):
                with self.assertRaises(layout.DeviceLayoutError):
                    layout.deterministic_gunzip(bad)
        with self.assertRaises(layout.DeviceLayoutError):
            layout.deterministic_gzip("text")  # type: ignore[arg-type]

    def test_region_validation_and_layout_planner(self) -> None:
        layout.check_regions(
            [
                layout.Region(0x80000000, 0x1000, layout.MEMORY_BOOTLOADER),
                layout.Region(0x80001000, 0x1000, layout.MEMORY_ADT),
            ],
            4096,
        )
        bad_regions = [
            [],
            [layout.Region(0x80000000, 0x1000, 9)],
            [layout.Region(0x80000001, 0x1000, 0)],
            [layout.Region(0x80000000, 0x1001, 0)],
            [layout.Region(0x80000000, 0, 0)],
            [
                layout.Region(0x80000000, 0x2000, 0),
                layout.Region(0x80001000, 0x1000, 2),
            ],
            [
                layout.Region(0x80000000 + i * 0x1000, 0x1000, 0)
                for i in range(33)
            ],
            [layout.Region(0xFFFFFFFFFFFFF000, 0x2000, 0)],
        ]
        for regions in bad_regions:
            with self.subTest(regions=len(regions)):
                with self.assertRaises(layout.DeviceLayoutError):
                    layout.check_regions(regions, 4096)

        plan = layout.plan_layout(self.facts, **self._plan_kwargs())
        self.assertEqual(plan.image_load_base, IMAGE_BASE)
        self.assertEqual(plan.payload_offset, 0x4000)
        self.assertEqual(plan.payload_offset % 4096, 0)
        self.assertEqual(plan.kernel_offset, 0x5000)
        self.assertEqual(plan.kernel_base, 0x80085000)
        self.assertEqual(plan.kernel_region_size, 0x2000)
        self.assertEqual(plan.kernel_entry, plan.kernel_base + 0x100)
        self.assertEqual(plan.adt_offset, 0x7000)
        self.assertEqual(plan.adt_base, 0x80087000)
        self.assertEqual(plan.adt_base, plan.kernel_base + plan.kernel_region_size)
        self.assertEqual(plan.adt_region_size, 0x1000)
        self.assertEqual(plan.handoff_offset, 0x8000)
        self.assertEqual(plan.handoff_base, 0x80088000)
        self.assertEqual(plan.handoff_size, 0x2000)
        self.assertEqual(plan.handoff_end, 0x8008A000)
        self.assertEqual(plan.image_size, 0xA000)
        self.assertEqual(plan.xnu_phys_base, PHYS_BASE)
        self.assertEqual(plan.stage1_entry, IMAGE_BASE + 0x200)
        self.assertEqual(plan.bootstrap_kva_start, plan.kernel_text_vmaddr)
        self.assertEqual(plan.bootstrap_phys_start, plan.kernel_base)
        self.assertEqual(plan.bootstrap_phys_end, PHYS_BASE + 0x10000000)
        self.assertEqual(plan.end_kern_phys, plan.kernel_base + 0x2000)
        self.assertEqual(
            plan.end_kern_kva, plan.kernel_text_vmaddr + plan.kernel_region_size
        )
        self.assertEqual(plan.device_tree_phys, plan.adt_base)
        self.assertEqual(
            plan.device_tree_kva, XNU_VIRT_BASE + (plan.adt_base - PHYS_BASE)
        )
        self.assertEqual(plan.boot_args_phys, plan.handoff_base)
        self.assertEqual(
            plan.boot_args_kva, XNU_VIRT_BASE + (plan.handoff_base - PHYS_BASE)
        )
        self.assertGreaterEqual(plan.boot_args_phys, plan.end_kern_phys)
        self.assertGreaterEqual(plan.device_tree_phys, plan.end_kern_phys)
        self.assertLessEqual(plan.handoff_end, plan.xnu_top_of_kernel_data)
        self.assertEqual(
            [(r.kind, r.base, r.size) for r in plan.regions],
            [
                (layout.MEMORY_USABLE, PHYS_BASE, IMAGE_BASE - PHYS_BASE),
                (layout.MEMORY_BOOTLOADER, IMAGE_BASE, 0x5000),
                (layout.MEMORY_KERNEL, plan.kernel_base, 0x2000),
                (layout.MEMORY_ADT, plan.adt_base, 0x1000),
                (layout.MEMORY_RESERVED, plan.handoff_base, 0x2000),
                (
                    layout.MEMORY_USABLE,
                    plan.handoff_end,
                    PHYS_BASE + 0x10000000 - plan.handoff_end,
                ),
            ],
        )
        layout.check_regions(plan.regions, 4096)

        bad_args = [
            ("chain_size zero", {"chain_size": 0}),
            ("chain_size > span", {"chain_size": 0x4001}),
            ("entry misaligned", {"entry_offset": 0xD2}),
            ("entry before header", {"entry_offset": 0x40}),
            ("entry outside chain", {"entry_offset": 0x3000}),
            ("stage1 misaligned", {"stage1_offset": 0x202}),
            ("stage1 before header", {"stage1_offset": 0x40}),
            ("stage1 outside chain", {"stage1_offset": 0x3000}),
            ("adt too large", {"adt_size": 0x100000000}),
            ("phys overflow", {"xnu_mem_size": 0xFFFFFFFFFFFFFFFF}),
            (
                "virt overflow",
                {"xnu_virt_base": 0xFFFFFFFFFFFFF000, "xnu_mem_size": 0x2000},
            ),
            ("actual below mem", {"xnu_mem_size_actual": 0xFFF}),
            ("top below phys", {"xnu_top_of_kernel_data": PHYS_BASE - 0x4000}),
            (
                "top above window",
                {"xnu_top_of_kernel_data": PHYS_BASE + 0x10000000 + 0x4000},
            ),
            (
                "top misaligned",
                {"xnu_top_of_kernel_data": XNU_TOP_OF_KERNEL_DATA + 1},
            ),
            (
                "top 4KiB-only aligned",
                {"xnu_top_of_kernel_data": XNU_TOP_OF_KERNEL_DATA + 0x1000},
            ),
            (
                "top 8KiB-only aligned",
                {"xnu_top_of_kernel_data": XNU_TOP_OF_KERNEL_DATA + 0x2000},
            ),
            (
                "top below image end",
                {"xnu_top_of_kernel_data": 0x80088000},
            ),
            ("image exceeds phys window", {"xnu_mem_size": 0x10000}),
            ("entry offset outside kernel", {"xnu_entry_offset": 0x2000}),
            ("entry offset misaligned", {"xnu_entry_offset": 0x102}),
            ("image base misaligned", {"image_base": IMAGE_BASE + 1}),
            (
                "image base 2m misaligned",
                {"image_base": 0x80100000},
            ),
            (
                "virt base does not map kernel __TEXT",
                {"xnu_virt_base": 0xFFFFFE0006F47000},
            ),
            (
                "kernel text vmaddr unaligned",
                {"kernel_text_vmaddr": SYNTHETIC_TEXT_VMADDR + 1},
            ),
            ("zero handoff size", {"handoff_size": 0}),
        ]
        for label, overrides in bad_args:
            with self.subTest(label=label):
                with self.assertRaises(layout.DeviceLayoutError):
                    layout.plan_layout(self.facts, **self._plan_kwargs(**overrides))
        # The planner has no "ADT before kernel" knob: deterministic order
        # never puts ADT or boot_args below kernel_end (old T-M1-16 layout).
        smaller = layout.plan_layout(
            self.facts, **self._plan_kwargs(kernel_size=0x1000)
        )
        self.assertGreaterEqual(
            smaller.adt_base, smaller.kernel_base + smaller.kernel_region_size
        )
        self.assertGreaterEqual(
            smaller.handoff_base, smaller.adt_base + smaller.adt_region_size
        )
        # start.s create_l2_block_entries encodes only the physical 32 MiB
        # block base and relies on the virtual address offset inside its own
        # L2 block; kernel_base and kernel_text_vmaddr must share that offset.
        self.assertEqual(
            plan.kernel_base & (layout.XNU_BOOTSTRAP_L2_BLOCK_SIZE - 1),
            plan.kernel_text_vmaddr & (layout.XNU_BOOTSTRAP_L2_BLOCK_SIZE - 1),
        )
        padded = layout.plan_layout(
            self.facts,
            **self._plan_kwargs(
                kernel_text_vmaddr=SYNTHETIC_TEXT_VMADDR + 0x100000,
                xnu_top_of_kernel_data=0x80200000,
            ),
        )
        self.assertEqual(padded.kernel_offset, 0x105000)
        self.assertEqual(
            padded.xnu_virt_base
            + (padded.kernel_base - padded.xnu_phys_base),
            padded.kernel_text_vmaddr,
        )
        self.assertEqual(
            padded.kernel_base & (layout.XNU_BOOTSTRAP_L2_BLOCK_SIZE - 1),
            padded.kernel_text_vmaddr & (layout.XNU_BOOTSTRAP_L2_BLOCK_SIZE - 1),
        )

    def test_xnu_page_size_constants_in_sync_across_layers(self) -> None:
        layout_text = LAYOUT.read_text(encoding="utf-8")
        plan_text = DEVICE_PLAN_C.read_text(encoding="utf-8")
        darwin_header = (
            ROOT / "boot" / "darwin" / "include" / "xnu_boot_args.h"
        ).read_text(encoding="utf-8")
        darwin_source = (
            ROOT / "boot" / "darwin" / "src" / "darwin_xnu.c"
        ).read_text(encoding="utf-8")

        values = []
        patterns = [
            (layout_text, r"^XNU_ARM64_PAGE_SIZE = (0x[0-9a-fA-F]+)$"),
            (
                plan_text,
                r"^#define DEVICE_XNU_PT_PAGE_SIZE (0x[0-9a-fA-F]+)ull$",
            ),
            (
                darwin_header,
                r"^#define RAPHAEL_XNU_PAGE_SIZE (0x[0-9a-fA-F]+)UL$",
            ),
        ]
        for text, pattern in patterns:
            match = re.search(pattern, text, re.MULTILINE)
            self.assertIsNotNone(match, msg=f"missing constant matching {pattern}")
            assert match is not None
            values.append(int(match.group(1), 16))
        self.assertEqual(values, [0x4000, 0x4000, 0x4000])
        self.assertIn("#define DEVICE_XNU_PAGE_SIZE 0x1000ull", plan_text)

        layout_checks = [
            line for line in layout_text.splitlines() if "xnu_top_of_kernel_data &" in line
        ]
        self.assertEqual(len(layout_checks), 1)
        self.assertIn("XNU_ARM64_PAGE_SIZE", layout_checks[0])
        self.assertNotIn("facts.page_size", layout_checks[0])

        plan_checks = [
            line
            for line in plan_text.splitlines()
            if "header->xnu_top_of_kernel_data &" in line
        ]
        self.assertEqual(len(plan_checks), 1)
        self.assertIn("DEVICE_XNU_PT_PAGE_SIZE", plan_checks[0])
        self.assertNotIn("DEVICE_XNU_PAGE_SIZE", plan_checks[0])

        darwin_checks = [
            line
            for line in darwin_source.splitlines()
            if "params->top_of_kernel_data &" in line
        ]
        self.assertEqual(len(darwin_checks), 1)
        self.assertIn("RAPHAEL_XNU_PAGE_SIZE", darwin_checks[0])

        region_checks = [
            line
            for line in plan_text.splitlines()
            if "region->base &" in line and "DEVICE_XNU_PAGE_SIZE" in line
        ]
        self.assertEqual(len(region_checks), 1)


class BootDeviceFdtTest(unittest.TestCase):
    """T-M1-28 flattened FDT and appended-kernel-section validation tests.

    Catches malformed/truncated/duplicated appended FDT acceptance, wrong
    magic/version/block bounds, missing structure tokens, FDT bytes being
    consumed inside the gzip stream, and duplicate/trailing FDT sequences.
    """

    def test_parse_valid_fdt_and_reject_malformed(self) -> None:
        good = synthetic_fdt()
        info = bootimg.parse_fdt(good)
        self.assertEqual(info.totalsize, len(good))
        self.assertEqual(info.version, 17)
        self.assertEqual(info.last_comp_version, 16)
        self.assertEqual(info.off_mem_rsvmap, 40)
        self.assertEqual(info.off_dt_struct, 56)
        self.assertEqual(info.off_dt_strings + info.size_dt_strings, len(good))

        mutations: dict[str, bytes] = {}
        bad = bytearray(good)
        bad[0:4] = b"BAD!"
        mutations["bad magic"] = bytes(bad)
        mutations["short header"] = good[:39]
        bad = bytearray(good)
        struct.pack_into(">I", bad, 4, len(good) + 1)
        mutations["totalsize beyond bytes"] = bytes(bad)
        mutations["trailing bytes"] = good + b"tail"
        mutations["duplicate fdt in one blob"] = good + good
        bad = bytearray(good)
        struct.pack_into(">I", bad, 20, 18)
        mutations["bad version"] = bytes(bad)
        bad = bytearray(good)
        struct.pack_into(">I", bad, 24, 17)
        mutations["bad last_comp_version"] = bytes(bad)
        bad = bytearray(good)
        struct.pack_into(">I", bad, 8, 58)
        mutations["misaligned struct offset"] = bytes(bad)
        bad = bytearray(good)
        struct.pack_into(">I", bad, 12, 57)
        mutations["misaligned strings offset"] = bytes(bad)
        bad = bytearray(good)
        struct.pack_into(">I", bad, 16, 41)
        mutations["misaligned rsvmap offset"] = bytes(bad)
        bad = bytearray(good)
        bad[40:56] = b"\x01" * 16
        mutations["rsvmap no terminator"] = bytes(bad)
        bad = bytearray(good)
        bad[-1] = ord("X")
        mutations["strings not NUL terminated"] = bytes(bad)
        bad = bytearray(good)
        struct.pack_into(">I", bad, 56, 0x99)
        mutations["unknown structure token"] = bytes(bad)
        bad = bytearray(good)
        end_struct = 56 + struct.unpack_from(">I", good, 36)[0]
        struct.pack_into(">I", bad, end_struct - 4, 4)
        mutations["missing end token"] = bytes(bad)
        bad = bytearray(good)
        struct.pack_into(">I", bad, end_struct - 8, 4)
        mutations["unclosed node"] = bytes(bad)
        bad = bytearray(good)
        struct.pack_into(">I", bad, 68, 0x100000)
        mutations["property length out of bounds"] = bytes(bad)
        bad = bytearray(good)
        struct.pack_into(">I", bad, 72, 0xFFFF)
        mutations["property name offset out of bounds"] = bytes(bad)
        for label, raw in mutations.items():
            with self.subTest(label=label):
                with self.assertRaises(bootimg.BootPackError):
                    bootimg.parse_fdt(raw)

    def test_gzip_split_and_appended_fdt_sequence(self) -> None:
        flat = b"flat-image-fixture" * 8
        gzip_stream = layout.deterministic_gzip(flat)
        fdt_a = synthetic_fdt(model=b"a\0")
        fdt_b = synthetic_fdt(model=b"bb\0")
        stream, trailing = bootimg.split_gzip_stream(
            gzip_stream + fdt_a + fdt_b
        )
        self.assertEqual(stream, gzip_stream)
        self.assertEqual(trailing, fdt_a + fdt_b)
        infos = bootimg.parse_appended_fdts(trailing)
        self.assertEqual([info.totalsize for info in infos], [len(fdt_a), len(fdt_b)])

        failures = {
            "empty trailing": b"",
            "non-fdt trailing": b"JUNK" * 8,
            "truncated fdt": fdt_a[:-1],
            "fdt count/size overrun": fdt_a + fdt_b[:8],
            "junk between fdts": fdt_a + b"JUNK" + fdt_b,
            "duplicate fdt": fdt_a + fdt_a,
        }
        for label, trailing_bytes in failures.items():
            with self.subTest(label=label):
                with self.assertRaises(bootimg.BootPackError):
                    bootimg.parse_appended_fdts(trailing_bytes)
        with self.assertRaises(bootimg.BootPackError):
            bootimg.split_gzip_stream(gzip_stream[:-1])
        with self.assertRaises(bootimg.BootPackError):
            bootimg.split_gzip_stream(fdt_a + gzip_stream)
        with self.assertRaises(bootimg.BootPackError):
            bootimg.split_gzip_stream(b"not-gzip")


class BootDeviceFdtOverlayTest(unittest.TestCase):
    """T-M1-29 FDT overlay/local fixup/symbol/DTBO/stock-boot tests."""

    def setUp(self) -> None:
        self.fdt = integrate.DEVICE_FDT
        board_data = tomllib.loads(
            (ROOT / "boards" / "raphael" / "board.toml").read_text(
                encoding="utf-8"
            )
        )
        self.expected = self.fdt.parse_board_fdt_identity(board_data)
        self.assertEqual(
            self.expected.as_manifest(),
            {
                "model": IDENTITY_MODEL,
                "compatible": list(IDENTITY_COMPATIBLE),
                "board_id": ["0x28", "0x0"],
                "msm_id": ["0x153", "0x20000"],
            },
        )

    def _node(self, root, path: str):
        if path == "/":
            return root
        current = root
        for part in path[1:].split("/"):
            matches = [child for child in current.children if child.name == part]
            self.assertEqual(len(matches), 1, msg=f"missing/duplicate node {path}")
            current = matches[0]
        return current

    def _nodes(self, root) -> dict[str, object]:
        result = {}

        def walk(node, prefix: str) -> None:
            result[prefix] = node
            for child in node.children:
                walk(child, prefix + "/" + child.name)

        walk(root, "")
        result["/"] = result.pop("")
        return result

    def _minimal_overlay(self, children: list[tuple]) -> bytes:
        return _fdt_encode_tree(("", _identity_props(), children))

    def test_parse_serialize_identity_and_tree_strictness(self) -> None:
        base = synthetic_fdt()
        tree, _ = self.fdt.parse_tree(base)
        encoded = self.fdt.serialize_tree(tree)
        tree2, info = self.fdt.parse_tree(encoded)
        self.assertEqual(self.fdt.serialize_tree(tree2), encoded)
        self.assertEqual(info.totalsize, len(encoded))
        self.assertEqual(info.version, 17)
        self.assertEqual(info.last_comp_version, 16)
        self.assertEqual(
            self.fdt.read_identity(tree2.root).as_manifest(),
            self.expected.as_manifest(),
        )
        self.fdt.validate_tree_integrity(tree2)
        base = synthetic_base_fdt()

        duplicate_prop = _fdt_encode_tree(
            ("", [("model", _s("RAPHAEL")), ("model", _s("X"))], [])
        )
        with self.assertRaises(self.fdt.FdtError) as ctx:
            self.fdt.parse_tree(duplicate_prop)
        self.assertIn("duplicate FDT property", str(ctx.exception))

        duplicate_child = _fdt_encode_tree(
            ("", [("model", _s("X"))], [("a", [], []), ("a", [], [])])
        )
        with self.assertRaises(self.fdt.FdtError) as ctx:
            self.fdt.parse_tree(duplicate_child)
        self.assertIn("duplicate sibling FDT node", str(ctx.exception))

        for raw, needle in (
            (b"BAD!" + base[4:], "bad FDT magic"),
            (base[:-1], "truncated"),
            (base + b"tail", "trailing"),
        ):
            with self.subTest(needle=needle):
                with self.assertRaises(self.fdt.FdtError) as ctx:
                    self.fdt.describe_fdt_data(raw)
                self.assertIn(needle, str(ctx.exception))

        generic = synthetic_base_fdt()
        with self.assertRaises(self.fdt.FdtError) as ctx:
            self.fdt.describe_fdt_data(generic, expected=self.expected)
        self.assertIn("model mismatch", str(ctx.exception))

        wrong_board = synthetic_fdt(
            compatible=IDENTITY_COMPATIBLE,
            board_id=(0x29, 0x0),
            msm_id=IDENTITY_MSM_ID,
        )
        with self.assertRaises(self.fdt.FdtError) as ctx:
            self.fdt.describe_fdt_data(wrong_board, expected=self.expected)
        self.assertIn("qcom,board-id mismatch", str(ctx.exception))

        no_msm = _fdt_encode_tree(
            ("", _identity_props(msm_id=None), [])
        )
        with self.assertRaises(self.fdt.FdtError) as ctx:
            self.fdt.describe_fdt_data(no_msm)
        self.assertIn("missing qcom,msm-id", str(ctx.exception))

        no_identity = _fdt_encode_tree(("", [("model", _s("RAPHAEL"))], []))
        with self.assertRaises(self.fdt.FdtError) as ctx:
            self.fdt.describe_fdt_data(no_identity)
        self.assertIn("missing compatible", str(ctx.exception))

    def test_overlay_apply_semantics_metadata_and_symbols(self) -> None:
        base = synthetic_base_fdt()
        overlay = synthetic_overlay_fdt()
        result = self.fdt.apply_overlay_data(
            base, overlay, expected=self.expected
        )
        again = self.fdt.apply_overlay_data(
            base, overlay, expected=self.expected
        )
        self.assertEqual(result.data, again.data)
        self.assertEqual(result.header, again.header)
        self.assertEqual(result.summary, again.summary)
        self.assertEqual(
            result.identity.as_manifest(), self.expected.as_manifest()
        )

        tree, info = self.fdt.parse_tree(result.data)
        self.fdt.validate_tree_integrity(tree)
        root = tree.root
        self.assertEqual(
            self.fdt.read_identity(root).as_manifest(),
            {
                "model": "RAPHAEL",
                "compatible": list(IDENTITY_COMPATIBLE),
                "board_id": ["0x28", "0x0"],
                "msm_id": ["0x153", "0x20000"],
            },
        )
        self.assertEqual(root.props["#address-cells"], _u32s(1))
        self.assertEqual(root.props["qcom,msm-id"], _u32s(0x153, 0x20000))
        self.assertEqual(root.props["qcom,board-id"], _u32s(0x28, 0x0))
        self.assertEqual(
            [child.name for child in root.children], ["soc", "__symbols__"]
        )
        nodes = self._nodes(root)
        for path in (
            "/soc",
            "/soc/intc",
            "/soc/pinctrl@2",
            "/soc/pinctrl@2/pin@0",
            "/soc/serial@4",
            "/soc/newdev@5",
        ):
            self.assertIn(path, nodes)
        soc = nodes["/soc"]
        self.assertEqual(soc.props["newprop"], _s("added"))
        self.assertEqual(soc.props["soc-extra"], _u32s(7))
        newdev = nodes["/soc/newdev@5"]
        self.assertEqual(newdev.props["phandle"], _u32s(0x25))
        self.assertEqual(newdev.props["base-handle"], _u32s(4))
        self.assertEqual(newdev.props["pinctrl-0"], _u32s(3))
        self.assertEqual(newdev.props["local-fixup-ref"], _u32s(0x25))
        pin = nodes["/soc/pinctrl@2/pin@0"]
        self.assertEqual(pin.props["phandle"], _u32s(3))
        self.assertEqual(pin.props["status"], _s("disabled"))
        serial = nodes["/soc/serial@4"]
        self.assertEqual(serial.props["pinctrl-0"], _u32s(2, 3))
        symbols = nodes["/__symbols__"]
        self.assertEqual(symbols.props["newdev"], _s("/soc/newdev@5"))
        self.assertEqual(symbols.props["i2c0"], _s("/soc/serial@4"))
        self.assertEqual(symbols.props["pin0"], _s("/soc/pinctrl@2/pin@0"))
        self.assertNotIn("/__fixups__", nodes)
        self.assertNotIn("/__local_fixups__", nodes)
        self.assertEqual(result.header["totalsize"], len(result.data))
        self.assertEqual(result.summary["nodes"], 8)
        self.assertGreater(result.summary["properties"], 20)

    def test_overlay_and_dtbo_negative_mutations(self) -> None:
        base = synthetic_base_fdt()
        overlay = synthetic_overlay_fdt()
        unrelated = synthetic_overlay_fdt(
            model="OTHER", board_id=(0x29, 0x0)
        )

        def must_fail(label: str, fn, needle: str | None = None) -> None:
            with self.subTest(mutation=label):
                with self.assertRaises(self.fdt.FdtError) as ctx:
                    fn()
                if needle is not None:
                    self.assertIn(needle, str(ctx.exception))

        # Wrong base: msm-id mismatch, no base, or ambiguous matching bases.
        wrong_base = synthetic_base_fdt(msm_id=(0x153, 0x10000))
        must_fail(
            "wrong base msm-id",
            lambda: self.fdt.generate_from_stock(
                synthetic_stock_boot([wrong_base]),
                synthetic_dtbo([overlay]),
                self.expected,
            ),
            "no base FDT matching expected qcom,msm-id",
        )
        must_fail(
            "duplicate matching base",
            lambda: self.fdt.generate_from_stock(
                synthetic_stock_boot(
                    [base, synthetic_base_fdt(model="Other SM8150 v2")]
                ),
                synthetic_dtbo([overlay]),
                self.expected,
            ),
            "multiple base FDTs",
        )

        # Wrong / missing / duplicate overlays.
        must_fail(
            "wrong overlay board-id",
            lambda: self.fdt.generate_from_stock(
                synthetic_stock_boot([base]),
                synthetic_dtbo([unrelated]),
                self.expected,
            ),
            "no RAPHAEL overlay",
        )
        must_fail(
            "wrong overlay model",
            lambda: self.fdt.generate_from_stock(
                synthetic_stock_boot([base]),
                synthetic_dtbo(
                    [synthetic_overlay_fdt(model="NOT-RAPHAEL")]
                ),
                self.expected,
            ),
            "no RAPHAEL overlay",
        )
        must_fail(
            "wrong overlay compatible",
            lambda: self.fdt.generate_from_stock(
                synthetic_stock_boot([base]),
                synthetic_dtbo(
                    [synthetic_overlay_fdt(compatible=("qcom,other",))]
                ),
                self.expected,
            ),
            "no RAPHAEL overlay",
        )
        must_fail(
            "missing dtbo entries",
            lambda: self.fdt.parse_dtbo_table(synthetic_dtbo([])),
            "no entries",
        )
        must_fail(
            "duplicate dtbo entry",
            lambda: self.fdt.generate_from_stock(
                synthetic_stock_boot([base]),
                synthetic_dtbo([overlay, overlay]),
                self.expected,
            ),
            "duplicates",
        )
        must_fail(
            "multiple matching overlays",
            lambda: self.fdt.generate_from_stock(
                synthetic_stock_boot([base]),
                synthetic_dtbo(
                    [
                        overlay,
                        synthetic_overlay_fdt(
                            extra_root_prop=("distinct", _s("yes"))
                        ),
                    ]
                ),
                self.expected,
            ),
            "multiple RAPHAEL overlays",
        )
        must_fail(
            "overlay msm-id mismatch",
            lambda: self.fdt.generate_from_stock(
                synthetic_stock_boot([base]),
                synthetic_dtbo(
                    [
                        synthetic_overlay_fdt(
                            msm_id=(0x169, 0x20000)
                        )
                    ]
                ),
                self.expected,
            ),
            "no RAPHAEL overlay",
        )

        # Stock boot validation, checksum and trailing-byte failures.
        good_stock = synthetic_stock_boot([base])
        flat = b"stock-kernel-flat-fixture" * 8
        no_fdt_kernel = layout.deterministic_gzip(flat)
        no_fdt_boot = bootimg.pack_boot_image(
            kernel=no_fdt_kernel,
            ramdisk=b"STOCK-RAMDISK",
            header_version=0,
            base=0,
            kernel_offset=0x8000,
            ramdisk_offset=0x0,
            tags_offset=0x100,
            page_size=4096,
            name="raphael",
            cmdline="",
            extra_cmdline="",
            max_size=None,
        )
        must_fail(
            "stock boot missing appended FDT",
            lambda: self.fdt.parse_stock_boot_fdts(no_fdt_boot),
            "no appended FDT",
        )
        bad_crc = bytearray(good_stock)
        kernel_off = 4096
        gzip_len = len(no_fdt_kernel)
        bad_crc[kernel_off + gzip_len - 1] ^= 0xFF
        must_fail(
            "bad gzip checksum",
            lambda: self.fdt.parse_stock_boot_fdts(bytes(bad_crc)),
            "validation failed",
        )
        bad_id = bytearray(good_stock)
        bad_id[576] ^= 0x01
        must_fail(
            "bad boot image id checksum",
            lambda: self.fdt.parse_stock_boot_fdts(bytes(bad_id)),
            "id SHA-1 mismatch",
        )
        must_fail(
            "stock boot nonzero trailing bytes",
            lambda: self.fdt.parse_stock_boot_fdts(good_stock + b"\x01"),
            "non-zero trailing",
        )
        padded = good_stock + b"\0" * 4096
        parsed = self.fdt.parse_stock_boot_fdts(padded)
        self.assertEqual(len(parsed.bases), 1)
        self.assertEqual(parsed.header_version, 0)
        self.assertEqual(parsed.page_size, 4096)
        self.assertEqual(parsed.sha256, _sha256(padded))
        must_fail(
            "stock boot bad magic",
            lambda: self.fdt.parse_stock_boot_fdts(b"BAD!" + good_stock[4:]),
            "bad magic",
        )

        # DTBO header/table bounds and checksum-like consistency failures.
        good_dtbo = bytearray(synthetic_dtbo([overlay]))

        def mutate_dtbo(offset: int, fmt: str, value: int, needle: str) -> None:
            raw = bytearray(good_dtbo)
            struct.pack_into(fmt, raw, offset, value)
            must_fail(
                f"dtbo {needle}",
                lambda: self.fdt.parse_dtbo_table(bytes(raw)),
                needle,
            )

        mutate_dtbo(0, ">I", 0, "bad DTBO magic")
        mutate_dtbo(4, ">I", len(good_dtbo) + 1, "total_size is out of bounds")
        mutate_dtbo(8, ">I", 16, "header_size is out of bounds")
        mutate_dtbo(12, ">I", 16, "entry_size")
        mutate_dtbo(16, ">I", 0, "no entries")
        mutate_dtbo(20, ">I", 16, "entries_offset precedes")
        mutate_dtbo(24, ">I", 1000, "page_size")
        mutate_dtbo(28, ">I", 1, "unsupported DTBO table version")
        entry_offset = 32
        mutate_dtbo(entry_offset + 4, ">I", 32, "overlaps the table header")
        mutate_dtbo(
            entry_offset + 4,
            ">I",
            len(good_dtbo) - 10,
            "exceeds total_size",
        )
        # Truncated entry FDT (shrink entry and total size).
        raw = bytearray(good_dtbo)
        dt_size, dt_off = struct.unpack_from(">II", raw, entry_offset)
        struct.pack_into(">I", raw, entry_offset, dt_size - 1)
        struct.pack_into(">I", raw, 4, dt_off + dt_size - 1)
        must_fail(
            "dtbo entry truncated FDT",
            lambda: self.fdt.parse_dtbo_table(bytes(raw[: dt_off + dt_size - 1])),
        )
        # Overlapping entries.
        two = bytearray(
            synthetic_dtbo(
                [overlay, synthetic_overlay_fdt(extra_root_prop=("x", _s("y")))]
            )
        )
        size0, off0 = struct.unpack_from(">II", two, entry_offset)
        struct.pack_into(">I", two, entry_offset + 32 + 4, off0)
        must_fail(
            "dtbo entry overlap",
            lambda: self.fdt.parse_dtbo_table(bytes(two)),
            "overlaps another entry",
        )

        # Overlay application structural failures.
        fixed_fragment = (
            "fragment@0",
            [("target-path", _s("/soc"))],
            [("__overlay__", [("x", _s("y"))], [])],
        )
        must_fail(
            "fragment target-path missing",
            lambda: self.fdt.apply_overlay_data(
                base,
                self._minimal_overlay(
                    [
                        (
                            "fragment@0",
                            [("target-path", _s("/no/such/node"))],
                            [("__overlay__", [], [])],
                        )
                    ]
                ),
            ),
            "FDT path not found",
        )
        must_fail(
            "fragment target phandle missing",
            lambda: self.fdt.apply_overlay_data(
                base,
                self._minimal_overlay(
                    [
                        (
                            "fragment@0",
                            [("target", _u32s(0x99))],
                            [("__overlay__", [], [])],
                        )
                    ]
                ),
            ),
            "target phandle",
        )
        must_fail(
            "fragment unresolved target",
            lambda: self.fdt.apply_overlay_data(
                base,
                self._minimal_overlay(
                    [
                        (
                            "fragment@0",
                            [("target", _u32s(0xFFFFFFFF))],
                            [("__overlay__", [], [])],
                        )
                    ]
                ),
            ),
            "unresolved",
        )
        must_fail(
            "fragment without target",
            lambda: self.fdt.apply_overlay_data(
                base,
                self._minimal_overlay(
                    [("fragment@0", [], [("__overlay__", [], [])])]
                ),
            ),
            "no target",
        )
        # Add dev node prop so fixup reaches the missing-symbol check.
        missing_symbol = self._minimal_overlay(
            [
                (
                    "fragment@0",
                    [("target-path", _s("/soc"))],
                    [
                        (
                            "__overlay__",
                            [],
                            [("dev", [("prop", _u32s(0xFFFFFFFF))], [])],
                        )
                    ],
                ),
                (
                    "__fixups__",
                    [
                        (
                            "missing_label",
                            _s("/fragment@0/__overlay__/dev:prop:0"),
                        )
                    ],
                    [],
                ),
            ]
        )
        must_fail(
            "fixup symbol missing",
            lambda: self.fdt.apply_overlay_data(base, missing_symbol),
            "missing overlay fixup symbol",
        )
        fixup_oob = self._minimal_overlay(
            [
                (
                    "fragment@0",
                    [("target-path", _s("/soc"))],
                    [
                        (
                            "__overlay__",
                            [],
                            [("dev", [("prop", _u32s(0xFFFFFFFF))], [])],
                        )
                    ],
                ),
                (
                    "__fixups__",
                    [
                        (
                            "i2c0",
                            _s("/fragment@0/__overlay__/dev:prop:8"),
                        )
                    ],
                    [],
                ),
            ]
        )
        must_fail(
            "fixup offset out of bounds",
            lambda: self.fdt.apply_overlay_data(base, fixup_oob),
            "exceeds property value",
        )
        local_oob = self._minimal_overlay(
            [
                (
                    "fragment@0",
                    [("target-path", _s("/soc"))],
                    [
                        (
                            "__overlay__",
                            [],
                            [
                                (
                                    "dev",
                                    [
                                        ("phandle", _u32s(0x20)),
                                        ("prop", _u32s(0x20)),
                                    ],
                                    [],
                                )
                            ],
                        )
                    ],
                ),
                (
                    "__local_fixups__",
                    [],
                    [
                        (
                            "fragment@0",
                            [],
                            [
                                (
                                    "__overlay__",
                                    [],
                                    [
                                        (
                                            "dev",
                                            [("prop", _u32s(4))],
                                            [],
                                        )
                                    ],
                                )
                            ],
                        )
                    ],
                ),
            ]
        )
        must_fail(
            "local fixup offset out of bounds",
            lambda: self.fdt.apply_overlay_data(base, local_oob),
            "exceeds property value",
        )
        bad_symbol = self._minimal_overlay(
            [
                fixed_fragment,
                (
                    "__symbols__",
                    [("bad", _s("/fragment@99/__overlay__/dev"))],
                    [],
                ),
            ]
        )
        must_fail(
            "overlay symbol missing fragment",
            lambda: self.fdt.apply_overlay_data(base, bad_symbol),
            "missing fragment",
        )
        duplicate_phandle_base = _fdt_encode_tree(
            (
                "",
                _identity_props(),
                [
                    ("a", [("phandle", _u32s(7))], []),
                    ("b", [("phandle", _u32s(7))], []),
                ],
            )
        )
        must_fail(
            "duplicate base phandle",
            lambda: self.fdt.apply_overlay_data(
                duplicate_phandle_base,
                self._minimal_overlay(
                    [
                        (
                            "fragment@0",
                            [("target-path", _s("/"))],
                            [("__overlay__", [("z", _s("y"))], [])],
                        )
                    ]
                ),
            ),
            "duplicate FDT phandle",
        )
        must_fail(
            "result identity mismatch",
            lambda: self.fdt.apply_overlay_data(
                base,
                synthetic_overlay_fdt(board_id=(0x29, 0x0)),
                expected=self.expected,
            ),
            "qcom,board-id mismatch",
        )

    def test_stock_boot_dtbo_selection_and_provenance(self) -> None:
        base0 = synthetic_base_fdt()
        base1 = synthetic_base_fdt(
            model="Qualcomm Technologies, Inc. SM8150 v1 SoC",
            msm_id=(0x153, 0x10000),
        )
        unrelated = synthetic_overlay_fdt(model="OTHER", board_id=(0x29, 0x0))
        overlay = synthetic_overlay_fdt()
        stock = synthetic_stock_boot([base1, base0])
        dtbo = synthetic_dtbo([unrelated, overlay])
        generated = self.fdt.generate_from_stock(
            stock, dtbo, self.expected
        )
        again = self.fdt.generate_from_stock(stock, dtbo, self.expected)
        self.assertEqual(generated.data, again.data)
        self.assertEqual(generated.provenance, again.provenance)
        self.assertEqual(
            generated.identity.as_manifest(), self.expected.as_manifest()
        )
        provenance = generated.provenance
        self.assertEqual(
            provenance["rule"],
            "libfdt-overlay-apply-v1+root-metadata",
        )
        self.assertEqual(provenance["stock_boot"]["base_fdt_index"], 1)
        self.assertEqual(
            provenance["stock_boot"]["base_fdt_sha256"], _sha256(base0)
        )
        self.assertEqual(provenance["dtbo"]["entry_count"], 2)
        self.assertEqual(provenance["overlay"]["index"], 1)
        self.assertEqual(
            provenance["overlay"]["sha256"], _sha256(overlay)
        )
        self.assertEqual(
            provenance["overlay"]["identity"]["board_id"], ["0x28", "0x0"]
        )
        self.assertEqual(
            provenance["overlay"]["identity"]["msm_id"], []
        )
        self.assertEqual(provenance["stock_boot"]["sha256"], _sha256(stock))
        self.assertEqual(provenance["dtbo"]["sha256"], _sha256(dtbo))
        self.assertNotIn("/", json.dumps(provenance))
        self.assertEqual(
            generated.summary,
            self.fdt.describe_fdt_data(generated.data)["summary"],
        )
        # Trailing partition bytes after total_size are allowed (stock dtbo).
        parsed = self.fdt.parse_dtbo_table(dtbo + b"\xAA" * 64)
        self.assertEqual(parsed.entry_count, 2)
        self.assertEqual(parsed.sha256, _sha256(dtbo + b"\xAA" * 64))

    def test_cli_generate_inspect_and_path_policy(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "boards" / "raphael").mkdir(parents=True)
            (root / "inputs").mkdir()
            (root / "boards" / "raphael" / "board.toml").write_text(
                '[boot]\n'
                'fdt_model = "RAPHAEL"\n'
                'fdt_compatible = ["qcom,sm8150-cdp", "qcom,sm8150", "qcom,cdp"]\n'
                'fdt_board_id = ["0x28", "0x0"]\n'
                'fdt_msm_id = ["0x153", "0x20000"]\n',
                encoding="utf-8",
            )
            stock = synthetic_stock_boot([synthetic_base_fdt()])
            dtbo = synthetic_dtbo([synthetic_overlay_fdt()])
            stock_path = root / "inputs" / "stock_boot.img"
            dtbo_path = root / "inputs" / "dtbo.img"
            stock_path.write_bytes(stock)
            dtbo_path.write_bytes(dtbo)
            out_a = root / "artifacts" / "out-a.dtb"
            man_a = root / "artifacts" / "out-a.json"
            out_b = root / "artifacts" / "out-b.dtb"
            man_b = root / "artifacts" / "out-b.json"
            tool = ROOT / "boot" / "device" / "fdt.py"

            def run(*args: str) -> subprocess.CompletedProcess:
                return subprocess.run(
                    [sys.executable, str(tool), *args],
                    capture_output=True,
                    text=True,
                )

            cp = run(
                "generate",
                "--root",
                str(root),
                "--stock-boot",
                str(stock_path),
                "--dtbo",
                str(dtbo_path),
                "--output",
                str(out_a),
                "--manifest",
                str(man_a),
            )
            self.assertEqual(cp.returncode, 0, msg=cp.stderr)
            cp2 = run(
                "generate",
                "--root",
                str(root),
                "--stock-boot",
                str(stock_path),
                "--dtbo",
                str(dtbo_path),
                "--output",
                str(out_b),
                "--manifest",
                str(man_b),
            )
            self.assertEqual(cp2.returncode, 0, msg=cp2.stderr)
            self.assertEqual(out_a.read_bytes(), out_b.read_bytes())
            self.assertEqual(man_a.read_bytes(), man_b.read_bytes())
            manifest = json.loads(man_a.read_text(encoding="utf-8"))
            self.assertEqual(manifest["kind"], "raphael-fdt")
            self.assertEqual(manifest["size"], len(out_a.read_bytes()))
            self.assertEqual(
                manifest["sha256"], _sha256(out_a.read_bytes())
            )
            self.assertEqual(
                manifest["identity"],
                {
                    "model": "RAPHAEL",
                    "compatible": list(IDENTITY_COMPATIBLE),
                    "board_id": ["0x28", "0x0"],
                    "msm_id": ["0x153", "0x20000"],
                },
            )
            self.assertNotIn(str(root), man_a.read_text(encoding="utf-8"))
            self.assertNotIn("/home", man_a.read_text(encoding="utf-8"))

            cp = run(
                "inspect",
                "--root",
                str(root),
                "--fdt",
                str(out_a),
            )
            self.assertEqual(cp.returncode, 0, msg=cp.stderr)
            info = json.loads(cp.stdout)
            self.assertEqual(info["identity"], manifest["identity"])
            self.assertEqual(info["header"], manifest["header"])
            self.assertEqual(info["summary"], manifest["summary"])

            wrong_fdt = root / "inputs" / "generic.dtb"
            wrong_fdt.write_bytes(synthetic_base_fdt())
            cp = run(
                "inspect",
                "--root",
                str(root),
                "--fdt",
                str(wrong_fdt),
            )
            self.assertEqual(cp.returncode, 1)
            self.assertIn("model mismatch", cp.stderr)

            tracked_out = root / "boards" / "raphael" / "out.dtb"
            cp = run(
                "generate",
                "--root",
                str(root),
                "--stock-boot",
                str(stock_path),
                "--dtbo",
                str(dtbo_path),
                "--output",
                str(tracked_out),
                "--manifest",
                str(man_a),
            )
            self.assertEqual(cp.returncode, 1)
            self.assertIn("tracked repository path", cp.stderr)
            self.assertFalse(tracked_out.exists())

            tracked_input = root / "boards" / "raphael" / "stock.img"
            tracked_input.write_bytes(stock)
            cp = run(
                "generate",
                "--root",
                str(root),
                "--stock-boot",
                str(tracked_input),
                "--dtbo",
                str(dtbo_path),
                "--output",
                str(out_a),
                "--manifest",
                str(man_a),
            )
            self.assertEqual(cp.returncode, 1)
            self.assertIn("tracked repository path", cp.stderr)

            cp = run(
                "generate",
                "--root",
                str(root),
                "--stock-boot",
                str(stock_path),
                "--dtbo",
                str(dtbo_path),
                "--output",
                str(out_a),
                "--manifest",
                str(out_a),
            )
            self.assertEqual(cp.returncode, 1)
            self.assertIn("different paths", cp.stderr)

            cp = run(
                "generate",
                "--root",
                str(root),
                "--stock-boot",
                str(root / "inputs" / "missing.img"),
                "--dtbo",
                str(dtbo_path),
                "--output",
                str(out_a),
                "--manifest",
                str(man_a),
            )
            self.assertEqual(cp.returncode, 1)
            self.assertIn("missing", cp.stderr)


class BootDeviceMachOTest(unittest.TestCase):
    def test_flatten_relocates_segments_zero_fills_bss_and_skips_ctf(self) -> None:
        raw = synthetic_macho()
        image = layout.parse_kernel_image(raw)
        self.assertEqual(image.text_vmaddr, SYNTHETIC_TEXT_VMADDR)
        self.assertEqual(image.entry_source, "lc_unixthread")
        self.assertEqual(image.entry_offset, 0x3100)
        self.assertEqual(image.entry_va, SYNTHETIC_TEXT_VMADDR + 0x3100)
        self.assertEqual(image.flattened_size, 0x5000)
        flat = image.flattened
        # Raw copy must not satisfy VM-offset placement.
        self.assertNotEqual(flat, raw[: len(flat)])
        data_from_file = raw[0x2000:0x3000]
        self.assertEqual(flat[0x1000:0x2000], data_from_file)
        self.assertNotEqual(raw[0x1000:0x2000], data_from_file)
        # BSS tail of __DATA (vmsize 0x2000, filesize 0x1000) is zero-filled.
        self.assertEqual(flat[0x2000:0x3000], b"\0" * 0x1000)
        self.assertEqual(flat[0x3000:0x4000], raw[0x4000:0x5000])
        self.assertEqual(flat[0x4000:0x4800], raw[0x6000:0x6800])
        self.assertEqual(flat[0x4800:0x5000], b"\0" * 0x800)
        ctf = [seg for seg in image.segments if seg.name == "__CTF"]
        self.assertEqual(len(ctf), 1)
        self.assertFalse(ctf[0].mapped)
        self.assertIsNone(ctf[0].vm_offset)
        self.assertEqual(ctf[0].filesize, 0x800)
        by_name = {seg.name: seg for seg in image.segments}
        self.assertEqual(by_name["__DATA"].vm_offset, 0x1000)
        self.assertEqual(by_name["__DATA"].zero_fill_size, 0x1000)
        self.assertEqual(by_name["__TEXT"].vm_offset, 0)

    def test_lc_main_entry_and_zero_fill_entry_rejection(self) -> None:
        raw = synthetic_macho(
            entry_source="lc_main", entry_offset=0x100
        )
        image = layout.parse_kernel_image(raw)
        self.assertEqual(image.entry_source, "lc_main")
        self.assertEqual(image.entry_offset, 0x100)
        self.assertEqual(image.entry_va, SYNTHETIC_TEXT_VMADDR + 0x100)
        bad = synthetic_macho(
            text_exec_filesize=0x800, entry_offset=0x3900
        )
        with self.assertRaises(layout.DeviceLayoutError):
            layout.parse_kernel_image(bad)

    def test_bad_macho_inputs_are_rejected(self) -> None:
        raw = synthetic_macho()
        seg_offsets = [
            MACHO_HEADER_SIZE + i * MACHO_SEGMENT_CMD_SIZE
            for i in range(MACHO_SEGMENT_COUNT)
        ]

        def patched(mutate) -> bytes:
            data = bytearray(raw)
            mutate(data)
            return bytes(data)

        invalid_inputs = {
            "truncated": b"",
            "bad magic": patched(lambda d: struct.pack_into("<I", d, 0, 0x12345678)),
            "bad cputype": patched(lambda d: struct.pack_into("<I", d, 4, 0x01000007)),
            "bad filetype": patched(lambda d: struct.pack_into("<I", d, 12, 6)),
            "dylib in cache": patched(
                lambda d: struct.pack_into("<I", d, 24, 0x80000000)
            ),
            "unsupported load command": patched(
                lambda d: struct.pack_into("<I", d, MACHO_HEADER_SIZE, 0xDEADBEEF)
            ),
            "missing __TEXT": patched(
                lambda d: d.__setitem__(slice(seg_offsets[0] + 8, seg_offsets[0] + 14), b"__TEXZ")
            ),
            "duplicate segment": patched(
                lambda d: d.__setitem__(slice(seg_offsets[1] + 8, seg_offsets[1] + 14), b"__TEXT")
            ),
            "overlapping mapped segments": patched(
                lambda d: struct.pack_into("<Q", d, seg_offsets[1] + 24, SYNTHETIC_TEXT_VMADDR)
            ),
            "misaligned vmaddr": patched(
                lambda d: struct.pack_into(
                    "<Q", d, seg_offsets[1] + 24, SYNTHETIC_TEXT_VMADDR + 0x1100
                )
            ),
            "segment file range out of bounds": patched(
                lambda d: struct.pack_into("<Q", d, seg_offsets[1] + 48, 0x100000)
            ),
            "vmsize zero non-CTF file metadata": patched(
                lambda d: d.__setitem__(
                    slice(seg_offsets[3] + 8, seg_offsets[3] + 14), b"__CTZ\0"
                )
            ),
            "entry outside mapped segment": patched(
                lambda d: struct.pack_into(
                    "<Q",
                    d,
                    MACHO_ENTRY_CMD_OFFSET + 16 + 32 * 8,
                    SYNTHETIC_TEXT_VMADDR + 0x6000,
                )
            ),
            "entry in non-executable segment": patched(
                lambda d: struct.pack_into(
                    "<Q",
                    d,
                    MACHO_ENTRY_CMD_OFFSET + 16 + 32 * 8,
                    SYNTHETIC_TEXT_VMADDR + 0x1100,
                )
            ),
            "entry misaligned": patched(
                lambda d: struct.pack_into(
                    "<Q",
                    d,
                    MACHO_ENTRY_CMD_OFFSET + 16 + 32 * 8,
                    SYNTHETIC_TEXT_VMADDR + 0x3102,
                )
            ),
            "missing entry": patched(
                lambda d: struct.pack_into("<I", d, MACHO_ENTRY_CMD_OFFSET, 0x29)
            ),
            "unsupported unixthread flavor": patched(
                lambda d: struct.pack_into("<I", d, MACHO_ENTRY_CMD_OFFSET + 8, 1)
            ),
            "file ranges overlap": patched(
                lambda d: struct.pack_into("<Q", d, seg_offsets[4] + 40, 0x5000)
            ),
        }
        for label, data in invalid_inputs.items():
            with self.subTest(label=label):
                with self.assertRaises(layout.DeviceLayoutError):
                    layout.parse_kernel_image(data)

        with self.assertRaises(layout.DeviceLayoutError):
            layout.parse_kernel_image("not bytes")  # type: ignore[arg-type]


class BootDeviceXnuMappingTest(unittest.TestCase):
    def test_xnu_start_s_mapping_formula_places_boot_args_and_adt(self) -> None:
        pins = tomllib.loads((ROOT / "pins/xnu.toml").read_text(encoding="utf-8"))
        boot_args = pins["boot_args"]
        self.assertIn(
            "osfmk/arm64/start.s:560-583,585-619,795-797",
            boot_args["bootstrap_mapping_source"],
        )
        self.assertIn(
            "osfmk/arm/arm_init.c:375,389,580",
            boot_args["bootstrap_dereference_source"],
        )
        self.assertIn(
            "pexpert/arm/pe_init.c:419-424,438-444",
            boot_args["bootstrap_dereference_source"],
        )
        facts = layout.parse_board_boot_facts(
            {
                "boot": {
                    "page_size": 4096,
                    "header_version": 0,
                    "kernel_addr": "0x8000",
                    "ramdisk_addr": "0x0",
                    "second_addr": "0x0",
                    "tags_addr": "0x100",
                    "dram_base": "0x80000000",
                    "arm64_text_offset": "0x80000",
                    "arm64_image_flags": "0xa",
                    "arm64_image_base_align": "0x200000",
                },
                "memory": {"xnu_owned_size": "0x10000000"},
            }
        )
        plan = layout.plan_layout(
            facts,
            chain_size=0x3000,
            chain_span_end=0x4000,
            payload_size=0x100,
            adt_size=0x1000,
            kernel_size=0x2000,
            kernel_text_vmaddr=XNU_VIRT_BASE + 0x85000,
            handoff_size=layout.DEVICE_HANDOFF_REGION_SIZE,
            image_base=IMAGE_BASE,
            entry_offset=0xD0,
            stage1_offset=0x200,
            xnu_virt_base=XNU_VIRT_BASE,
            xnu_top_of_kernel_data=XNU_TOP_OF_KERNEL_DATA,
            xnu_mem_size=0x10000000,
            xnu_mem_size_actual=0,
            xnu_boot_flags=0,
            xnu_entry_offset=0x100,
        )
        # start.s:560-583: x18 = kernel Mach-O header PA - physBase;
        # x22 = virtBase + x18 must be the kernel __TEXT vmaddr.
        x18 = plan.kernel_base - plan.xnu_phys_base
        self.assertEqual(plan.xnu_virt_base + x18, plan.kernel_text_vmaddr)
        self.assertEqual(plan.bootstrap_kva_start, plan.kernel_text_vmaddr)
        # start.s:585-619: bootstrap KVA mapping spans memSize - x18 from
        # kernel header upward.
        mapped_phys_end = plan.kernel_base + (plan.xnu_mem_size - x18)
        self.assertEqual(mapped_phys_end, plan.xnu_phys_base + plan.xnu_mem_size)
        self.assertGreaterEqual(plan.boot_args_phys, plan.kernel_base)
        self.assertGreaterEqual(plan.device_tree_phys, plan.kernel_base)
        self.assertGreaterEqual(plan.boot_args_phys, plan.end_kern_phys)
        self.assertGreaterEqual(plan.device_tree_phys, plan.end_kern_phys)
        self.assertLessEqual(plan.handoff_end, plan.xnu_top_of_kernel_data)
        self.assertLessEqual(plan.xnu_top_of_kernel_data, mapped_phys_end)
        # start.s:795-797 / darwin_xnu.c: adt/deviceTreeP KVA =
        # pa - physBase + virtBase and must be >= mapped KVA start.
        self.assertEqual(
            plan.device_tree_kva,
            plan.adt_base - plan.xnu_phys_base + plan.xnu_virt_base,
        )
        self.assertEqual(
            plan.boot_args_kva,
            plan.handoff_base - plan.xnu_phys_base + plan.xnu_virt_base,
        )
        self.assertGreaterEqual(plan.device_tree_kva, plan.bootstrap_kva_start)
        self.assertGreaterEqual(plan.boot_args_kva, plan.bootstrap_kva_start)
        # arm_vm_init.c:1599 maps [end_kern, topOfKernelData) as boot data.
        self.assertGreaterEqual(plan.device_tree_kva, plan.end_kern_kva)
        self.assertGreaterEqual(plan.boot_args_kva, plan.end_kern_kva)
        top_kva = plan.xnu_top_of_kernel_data - plan.xnu_phys_base + plan.xnu_virt_base
        self.assertLessEqual(plan.boot_args_kva + plan.handoff_size, top_kva)

    def test_local_pinned_xnu_source_anchors_if_worktree_present(self) -> None:
        candidates = sorted(
            (ROOT / "kernel" / "worktree").glob("*/osfmk/arm64/start.s")
        )
        if not candidates:
            self.skipTest("pinned XNU worktree not present locally")
        xnu_root = candidates[-1].parents[2]
        start_s = candidates[-1].read_text(encoding="utf-8")
        arm_init = (xnu_root / "osfmk" / "arm" / "arm_init.c").read_text(
            encoding="utf-8"
        )
        pe_init = (xnu_root / "pexpert" / "arm" / "pe_init.c").read_text(
            encoding="utf-8"
        )
        proc_reg = (xnu_root / "osfmk" / "arm64" / "proc_reg.h").read_text(
            encoding="utf-8"
        )
        self.assertIn("sub\t\tx18, x0, x23", start_s)
        self.assertIn("add\t\tx22, x22, x18", start_s)
        self.assertIn("add\t\tx23, x23, x18", start_s)
        self.assertIn("create_bootstrap_mapping x14, x15, x5, x3, x2", start_s)
        self.assertIn("add\t\tx0, x20, x22", start_s)
        self.assertIn("sub\t\tx0, x0, x23", start_s)
        self.assertIn("const_boot_args = *args;", arm_init)
        self.assertIn("PE_init_platform(FALSE, args);", arm_init)
        self.assertIn("arm_vm_init(xmaxmem, args);", arm_init)
        self.assertIn("PE_state.deviceTreeHead = boot_args_ptr->deviceTreeP;", pe_init)
        self.assertIn("SecureDTInit(PE_state.deviceTreeHead, PE_state.deviceTreeSize);", pe_init)
        self.assertIn("extern void raphael_early_stage_mark_xnu_entry(void);", arm_init)
        self.assertLess(
            arm_init.index("raphael_early_stage_mark_xnu_entry();"),
            arm_init.index("arm_slide_rebase_and_sign_image();"),
        )
        self.assertLess(
            arm_init.index("arm_slide_rebase_and_sign_image();"),
            arm_init.index("PE_init_platform(FALSE, args);"),
        )
        self.assertLess(
            arm_init.index("PE_init_platform(FALSE, args);"),
            arm_init.index("arm_vm_init(xmaxmem, args);"),
        )
        self.assertIn("ARM_TTE_BLOCK_ATTRINDX(CACHE_ATTRINDX_WRITEBACK)", proc_reg)
        self.assertIn("MSR_SCTLR_EL1_X0", start_s)
        self.assertIn("MSR_TTBR1_EL1_X0", start_s)


def _device_derived_params(
    root: Path,
    chain_meta: Path,
    kernel_path: Path,
    adt_path: Path,
    image_base: int = IMAGE_BASE,
) -> dict:
    """Derive explicit device CLI parameters from fixture inputs + layout."""
    meta = json.loads(chain_meta.read_text(encoding="utf-8"))
    board_data = tomllib.loads(
        (root / "boards" / "raphael" / "board.toml").read_text(encoding="utf-8")
    )
    facts = layout.parse_board_boot_facts(board_data)
    kernel_raw = kernel_path.read_bytes()
    kernel_image = layout.parse_kernel_image(kernel_raw)
    adt_raw = adt_path.read_bytes()
    boot_adt = integrate.inject_boot_metadata(
        adt_raw, "0.1.0", _sha256(kernel_raw)
    )
    entry_offset = int(meta["symbols"]["entry_offset"], 16)
    stage1_offset = int(meta["symbols"]["stage1_offset"], 16)
    static_file_size = int(meta["symbols"]["static_file_size"])
    span_end = int(meta["symbols"]["static_span_end_offset"], 16)
    payload_size = (
        integrate.STAGE0_PAYLOAD.HEADER_SIZE
        + integrate.STAGE0_PAYLOAD.REGION_SIZE * 6
    )
    payload_offset = layout.align_up(span_end, facts.page_size)
    kernel_offset_min = layout.align_up(
        payload_offset + payload_size, facts.page_size
    )
    desired_offset = (
        kernel_image.text_vmaddr - image_base
    ) % layout.XNU_BOOTSTRAP_L2_BLOCK_SIZE
    kernel_offset = kernel_offset_min + (
        (desired_offset - kernel_offset_min) % layout.XNU_BOOTSTRAP_L2_BLOCK_SIZE
    )
    kernel_base = image_base + kernel_offset
    xnu_virt_base = kernel_image.text_vmaddr - (kernel_base - facts.dram_base)
    kwargs = dict(
        chain_size=static_file_size,
        chain_span_end=span_end,
        payload_size=payload_size,
        adt_size=len(boot_adt),
        kernel_size=len(kernel_image.flattened),
        kernel_text_vmaddr=kernel_image.text_vmaddr,
        handoff_size=layout.DEVICE_HANDOFF_REGION_SIZE,
        image_base=image_base,
        entry_offset=entry_offset,
        stage1_offset=stage1_offset,
        xnu_virt_base=xnu_virt_base,
        xnu_top_of_kernel_data=facts.dram_base + facts.xnu_owned_size,
        xnu_mem_size=facts.xnu_owned_size,
        xnu_mem_size_actual=0,
        xnu_boot_flags=0,
        xnu_entry_offset=kernel_image.entry_offset,
    )
    top = layout.align_up(
        layout.plan_layout(facts, **kwargs).handoff_end,
        layout.XNU_ARM64_PAGE_SIZE,
    )
    kwargs["xnu_top_of_kernel_data"] = top
    plan = layout.plan_layout(facts, **kwargs)
    return {
        "plan": plan,
        "xnu_virt_base": xnu_virt_base,
        "xnu_top_of_kernel_data": top,
        "xnu_entry_offset": kernel_image.entry_offset,
        "boot_adt_bytes": boot_adt,
        "kernel_image": kernel_image,
        "payload_size": payload_size,
    }


class DeviceFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.inputs = self.root / "inputs"
        self.inputs.mkdir(parents=True)
        self._write_fixture_config()
        self.kernel_bytes = synthetic_macho()
        self.kernel_image = layout.parse_kernel_image(self.kernel_bytes)
        self.kernel_flat = self.kernel_image.flattened
        self.adt_bytes = synthetic_adt()
        self.boot_adt_bytes = integrate.inject_boot_metadata(
            self.adt_bytes, "0.1.0", _sha256(self.kernel_bytes)
        )
        self.fdt_bytes = synthetic_fdt()
        self.paths = {
            "kernel": self.inputs / "kernel.macho",
            "adt": self.inputs / "kernel.adt",
            "fdt": self.inputs / "device.dtb",
        }
        self.paths["kernel"].write_bytes(self.kernel_bytes)
        self.paths["adt"].write_bytes(self.adt_bytes)
        self.paths["fdt"].write_bytes(self.fdt_bytes)

    def _write(self, rel: str, text: str) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def _write_fixture_config(self) -> None:
        self._write("VERSION", "0.1.0\n")
        self._write("boards/raphael/board.toml", BOARD_TEMPLATE)
        self._write(
            "boards/raphael/modules.toml",
            "schema_version = 1\n\n[profiles]\n"
            'daily = ["common/sample"]\n'
            'debug = ["common/sample"]\n'
            'recovery = ["common/sample"]\n',
        )
        for name, bootargs in PROFILES.items():
            rendered = ", ".join(f'"{item}"' for item in bootargs)
            self._write(
                f"boards/profiles/{name}.toml",
                "schema_version = 1\n"
                f'name = "{name}"\n'
                'purpose = "fixture profile"\n'
                f"bootargs = [{rendered}]\n",
            )
        self._write(
            "kernel/subsystems/core-kernel/manifest.toml", SUBSYSTEM_MANIFEST
        )
        self._write(
            "drivers/common/sample/module.json",
            json.dumps(SAMPLE_MODULE_JSON, indent=2) + "\n",
        )
        self._write(
            "drivers/common/sample/sample.c",
            'const char raphael_sample_marker[] = "raphael-sample-marker";\n'
            "int raphael_sample_probe(void) { return 0; }\n",
        )

    def build_chain(
        self,
        output: Path,
        *,
        image_base: int = IMAGE_BASE,
        use_fixture_config: bool = True,
    ) -> subprocess.CompletedProcess:
        tools = _cross_tools()
        env = dict(os.environ)
        if tools is not None:
            env["CC"], env["LD"], env["NM"] = tools
        args = [
            str(DEVICE_BUILD_SH),
            str(output),
            "--image-base",
            hex(image_base),
        ]
        if use_fixture_config:
            args += ["--config-root", str(self.root)]
        return subprocess.run(
            args,
            capture_output=True,
            text=True,
            env=env,
        )

    def build_device_image(
        self,
        output: Path,
        *,
        chain_bin: Path,
        chain_meta: Path,
        overrides: dict[str, str] | None = None,
        extra: list[str] | None = None,
        profile: str = "daily",
        git_commit: str | None = "a" * 40,
        kernel: Path | None = None,
        adt: Path | None = None,
        fdt: Path | None = None,
        stock_boot: Path | None = None,
        dtbo: Path | None = None,
        root: Path | None = None,
    ) -> subprocess.CompletedProcess:
        actual_root = root if root is not None else self.root
        actual_kernel = kernel if kernel is not None else self.paths["kernel"]
        actual_adt = adt if adt is not None else self.paths["adt"]
        actual_fdt = fdt if fdt is not None else self.paths["fdt"]
        try:
            derived = _device_derived_params(
                actual_root, chain_meta, actual_kernel, actual_adt
            )
            xnu_virt_base = derived["xnu_virt_base"]
            xnu_top = derived["xnu_top_of_kernel_data"]
            xnu_entry_offset = derived["xnu_entry_offset"]
        except Exception:  # noqa: BLE001 - failure-path CLI tests exercise errors
            xnu_virt_base = XNU_VIRT_BASE
            xnu_top = XNU_TOP_OF_KERNEL_DATA
            xnu_entry_offset = XNU_ENTRY_OFFSET
            try:
                kimg = layout.parse_kernel_image(actual_kernel.read_bytes())
                xnu_entry_offset = kimg.entry_offset
                meta = json.loads(chain_meta.read_text(encoding="utf-8"))
                facts = layout.parse_board_boot_facts(
                    tomllib.loads(
                        (
                            actual_root / "boards" / "raphael" / "board.toml"
                        ).read_text(encoding="utf-8")
                    )
                )
                payload_size = (
                    integrate.STAGE0_PAYLOAD.HEADER_SIZE
                    + integrate.STAGE0_PAYLOAD.REGION_SIZE * 6
                )
                payload_offset = layout.align_up(
                    int(meta["symbols"]["static_span_end_offset"], 16),
                    facts.page_size,
                )
                kernel_offset_min = layout.align_up(
                    payload_offset + payload_size, facts.page_size
                )
                desired_offset = (
                    kimg.text_vmaddr - IMAGE_BASE
                ) % layout.XNU_BOOTSTRAP_L2_BLOCK_SIZE
                kernel_offset = kernel_offset_min + (
                    (desired_offset - kernel_offset_min)
                    % layout.XNU_BOOTSTRAP_L2_BLOCK_SIZE
                )
                xnu_virt_base = kimg.text_vmaddr - (
                    (IMAGE_BASE + kernel_offset) - facts.dram_base
                )
                xnu_top = facts.dram_base + facts.xnu_owned_size
            except Exception:  # noqa: BLE001
                pass
        args = [
            sys.executable,
            str(BUILD),
            "boot",
            "--target",
            "device",
            "--root",
            str(actual_root),
            "--profile",
            profile,
            "--kernel",
            str(actual_kernel),
            "--adt",
            str(actual_adt),
            "--boot-chain",
            str(chain_bin),
            "--boot-chain-meta",
            str(chain_meta),
        ]
        if stock_boot is not None or dtbo is not None:
            if stock_boot is not None:
                args += ["--stock-boot", str(stock_boot)]
            if dtbo is not None:
                args += ["--dtbo", str(dtbo)]
        else:
            args += ["--fdt", str(actual_fdt)]
        args += [
            "--image-base",
            hex(IMAGE_BASE),
            "--xnu-virt-base",
            hex(xnu_virt_base),
            "--xnu-top-of-kernel-data",
            hex(xnu_top),
            "--xnu-entry-offset",
            hex(xnu_entry_offset),
            "--output",
            str(output),
        ]
        if git_commit is not None:
            args += ["--git-commit", git_commit]
        if extra:
            args += extra
        if overrides:
            for flag, value in overrides.items():
                args[args.index(flag) + 1] = value
        return subprocess.run(args, capture_output=True, text=True)


class BootDeviceChainBuildTest(DeviceFixture):
    def test_build_chain_is_deterministic_and_links_valid_aarch64_image(self) -> None:
        tools = _cross_tools()
        if tools is None:
            self.skipTest("clang/ld.lld/nm for aarch64-none-elf not available")
        _, _, nm_tool = tools
        first = self.root / "artifacts" / "chain1"
        second = self.root / "artifacts" / "chain2"
        cp1 = self.build_chain(first)
        self.assertEqual(cp1.returncode, 0, msg=cp1.stderr)
        cp2 = self.build_chain(second)
        self.assertEqual(cp2.returncode, 0, msg=cp2.stderr)
        self.assertIn("raphael_device_chain.bin", cp1.stdout)
        for name in (
            "raphael_device_chain.bin",
            "raphael_device_chain.json",
            "raphael_device_chain.elf",
        ):
            self.assertEqual(
                (first / name).read_bytes(),
                (second / name).read_bytes(),
                msg=f"{name} must be byte-identical across two builds",
            )

        chain = (first / "raphael_device_chain.bin").read_bytes()
        meta = json.loads(
            (first / "raphael_device_chain.json").read_text(encoding="utf-8")
        )
        self.assertEqual(meta["schema_version"], 1)
        self.assertEqual(meta["tool"], "boot/device/build.py")
        self.assertEqual(meta["target"], "device")
        self.assertEqual(meta["image_load_base"], hex(IMAGE_BASE))
        self.assertEqual(
            meta["board"]["sha256"],
            _sha256((self.root / "boards/raphael/board.toml").read_bytes()),
        )
        span_end = int(meta["symbols"]["static_span_end_offset"], 16)
        expected_placeholder = layout.align_up(span_end, 4096)
        self.assertEqual(
            meta["arm64_header"],
            {
                "text_offset": "0x80000",
                "flags": "0xa",
                "base_align": "0x200000",
                "image_size_placeholder": hex(expected_placeholder),
            },
        )
        self.assertEqual(meta["chain"]["size"], len(chain))
        self.assertEqual(meta["chain"]["sha256"], _sha256(chain))
        darwin_header = integrate.DARWIN_CONFIG.generate(
            self.root / "boards/profiles", self.root / "kernel/subsystems"
        )
        self.assertEqual(
            meta["config"],
            {"darwin_config_sha256": _sha256(darwin_header.encode("utf-8"))},
        )
        self.assertNotIn("menu_config_sha256", meta["config"])
        self.assertEqual(meta["symbols"]["device_header_offset"], "0x40")
        entry_offset = int(meta["symbols"]["entry_offset"], 16)
        stage1_offset = int(meta["symbols"]["stage1_offset"], 16)
        span_end = int(meta["symbols"]["static_span_end_offset"], 16)
        header_end = layout.DEVICE_HEADER_OFFSET + layout.DEVICE_HEADER_SIZE
        self.assertEqual(meta["symbols"]["static_file_size"], len(chain))
        self.assertGreaterEqual(entry_offset, header_end)
        self.assertGreaterEqual(stage1_offset, header_end)
        self.assertLess(entry_offset, len(chain))
        self.assertLess(stage1_offset, len(chain))
        self.assertGreaterEqual(span_end, len(chain))
        arm64 = layout.parse_arm64_header(chain)
        self.assertEqual(arm64.text_offset, 0x80000)
        self.assertEqual(arm64.flags, 0xA)
        self.assertEqual(arm64.image_size, expected_placeholder)
        self.assertEqual(
            layout.branch_target_offset(arm64.code0), entry_offset
        )
        self.assertEqual(
            chain[layout.DEVICE_HEADER_OFFSET:header_end], b"\0" * layout.DEVICE_HEADER_SIZE
        )

        elf = (first / "raphael_device_chain.elf").read_bytes()
        is_64, is_le, e_type, e_machine, e_entry = _elf_header(elf)
        self.assertTrue(is_64 and is_le)
        self.assertEqual(e_type, 2)
        self.assertEqual(e_machine, 183)
        self.assertEqual(e_entry, IMAGE_BASE + entry_offset)
        symbols = _all_symbols(nm_tool, first / "raphael_device_chain.elf")
        for symbol in (
            "raphael_device_entry",
            "raphael_device_main",
            "raphael_device_stage1",
            "raphael_device_stage1_prepare",
            "raphael_device_stage1_prepare_observed",
            "raphael_device_stage1_enter",
            "raphael_device_stage1_enter_observed",
            "raphael_device_stage1_enter_observed_steps",
            "raphael_device_exception_report",
            "raphael_device_exception_vectors",
            "raphael_early_stage_write",
            "raphael_early_stage_fail",
            "raphael_early_stage_fail_reason",
            "raphael_early_stage_fault",
            "raphael_early_stage_rgb",
            "raphael_early_fb_encode_color",
            "raphael_early_fault_encode",
            "raphael_early_fault_crc16",
            "raphael_early_stage_write_xnu_entry",
            "raphael_early_stage_mark_xnu_entry",
            "raphael_early_stage_color",
            "raphael_device_runtime_base",
            "device_current_stage",
            "memcpy",
            "memset",
            "memmove",
            "raphael_device_validate_header",
            "raphael_device_handoff_storage",
            "raphael_darwin_prepare_fixed",
            "raphael_darwin_xnu_prepare_fixed",
            "raphael_stage0_arch_jump",
            "raphael_darwin_arch_jump_xnu",
            "raphael_device_image_header_blob",
            "__bss_start",
            "__bss_end",
            "__image_span_end",
        ):
            self.assertIn(symbol, symbols, msg=f"missing symbol {symbol}")
        for removed in (
            "boot_menu_select",
            "uefi_runtime_init",
            "uefi_memory_map_build",
        ):
            self.assertNotIn(
                removed,
                symbols,
                msg=f"direct device chain must not link {removed}",
            )
        self.assertEqual(
            symbols["raphael_device_entry"], IMAGE_BASE + entry_offset
        )
        self.assertEqual(
            symbols["raphael_device_stage1"], IMAGE_BASE + stage1_offset
        )
        self.assertEqual(
            symbols["__image_span_end"], IMAGE_BASE + span_end
        )
        # T-M1-32/T-M1-33 exception vectors: 2 KiB aligned VBAR target, 16
        # 128-byte slots each encoding its exact slot index in x0 (mov x0,#i)
        # and branching to the shared handler.
        vector_addr = symbols["raphael_device_exception_vectors"]
        self.assertEqual(vector_addr % 2048, 0, msg="VBAR must be 2 KiB aligned")
        vector_offset = vector_addr - IMAGE_BASE
        self.assertGreaterEqual(vector_offset, entry_offset)
        self.assertLessEqual(vector_offset + 2048, len(chain))
        handler_targets: set[int] = set()
        for index in range(16):
            slot_offset = vector_offset + index * 128
            mov_word = struct.unpack_from("<I", chain, slot_offset)[0]
            self.assertEqual(
                mov_word & 0xFFE0001F,
                0xD2800000,
                msg=f"vector slot {index} must start with movz x0,#slot",
            )
            self.assertEqual(
                (mov_word >> 5) & 0xFFFF,
                index,
                msg=f"vector slot {index} must encode its exact slot index",
            )
            branch_word = struct.unpack_from("<I", chain, slot_offset + 4)[0]
            target = _a64_branch_target(
                branch_word, vector_addr + index * 128 + 4
            )
            self.assertIsNotNone(
                target, msg=f"vector slot {index} must branch to handler"
            )
            self.assertGreaterEqual(
                target,
                vector_addr + 2048,
                msg="shared exception handler must follow the 2 KiB table",
            )
            self.assertLess(target, IMAGE_BASE + span_end)
            handler_targets.add(target)
        self.assertEqual(
            len(handler_targets), 1,
            msg="all 16 vector slots must share one common handler",
        )
        # Entry publishes runtime base then installs VBAR_EL1 and
        # conditionally VBAR_EL2 after SPSel/stack setup and before main.
        entry_words = [
            struct.unpack_from("<I", chain, entry_offset + 4 * i)[0]
            for i in range(0x70 // 4)
        ]
        expected_order = (
            0xD5034FDF,  # msr daifset, #0xf
            0xD50041BF,  # msr spsel, #1
            0xF9000034,  # str x20, [x1] (runtime base publish)
            0xD5384240,  # mrs x0, CurrentEL
            0xD518C001,  # msr vbar_el1, x1
            0xD51CC001,  # msr vbar_el2, x1
            0xD5033FDF,  # isb
        )
        positions = []
        for word_value in expected_order:
            self.assertIn(word_value, entry_words)
            positions.append(entry_words.index(word_value))
        self.assertEqual(positions, sorted(positions))
        # T-M1-33 root-cause regression: the linked chain must contain no
        # unaligned unscaled load/store instruction (strict alignment).
        self.assertEqual(
            _unaligned_load_store_count(elf),
            [],
            msg="linked boot chain must not contain unaligned LDUR/STUR accesses",
        )
        build_py = (ROOT / "boot" / "device" / "build.py").read_text(encoding="utf-8")
        self.assertIn('"-mstrict-align"', build_py)
        self.assertIn('"src" / "device_mem.c"', build_py)
        for forbidden in (
            "boot_menu.c",
            "uefi_runtime.c",
            "menu_config.h",
            "MENU_CONFIG",
        ):
            self.assertNotIn(forbidden, build_py)
        self.assertEqual(
            _undefined_symbols(nm_tool, first / "raphael_device_chain.elf"),
            set(),
            msg="linked device chain must have no undefined symbols",
        )

    def test_strict_alignment_mutation_catches_old_unaligned_behavior(self) -> None:
        tools = _cross_tools()
        if tools is None:
            self.skipTest("clang/ld.lld/nm for aarch64-none-elf not available")
        clang, ld_lld, nm_tool = tools
        wrapper = self.root / "no_strict_align_cc.py"
        wrapper.write_text(
            "#!/usr/bin/env python3\n"
            "import os, sys\n"
            f"args = [a for a in sys.argv[1:] if a != '-mstrict-align']\n"
            f"os.execv({clang!r}, [{clang!r}] + args)\n",
            encoding="utf-8",
        )
        wrapper.chmod(0o755)
        out = self.root / "artifacts" / "chain-no-strict-align"
        env = dict(os.environ)
        env["CC"], env["LD"], env["NM"] = str(wrapper), ld_lld, nm_tool
        cp = subprocess.run(
            [
                str(DEVICE_BUILD_SH),
                str(out),
                "--image-base",
                hex(IMAGE_BASE),
                "--config-root",
                str(self.root),
            ],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        elf = (out / "raphael_device_chain.elf").read_bytes()
        bad = _unaligned_load_store_count(elf)
        self.assertGreater(
            len(bad), 0,
            msg="removing -mstrict-align must recreate unaligned LDUR/STUR and be caught",
        )
        self.assertEqual(_undefined_symbols(nm_tool, out / "raphael_device_chain.elf"), set())

    def test_build_chain_failure_paths(self) -> None:
        tools = _cross_tools()
        if tools is None:
            self.skipTest("clang/ld.lld for aarch64-none-elf not available")
        out = self.root / "artifacts" / "no-base"
        cp = subprocess.run(
            [
                str(DEVICE_BUILD_SH),
                str(out),
                "--config-root",
                str(self.root),
            ],
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(cp.returncode, 0)
        self.assertIn("--image-base", cp.stderr)
        self.assertFalse(out.exists())
        for bad_base in (IMAGE_BASE + 1, 0x80100000, 0):
            with self.subTest(base=bad_base):
                out = self.root / "artifacts" / f"bad-base-{bad_base:x}"
                cp = self.build_chain(out, image_base=bad_base)
                self.assertNotEqual(cp.returncode, 0)
                self.assertFalse(out.exists())
        board = self.root / "boards/raphael/board.toml"
        original = board.read_text(encoding="utf-8")
        board.write_text(
            original.replace(
                'arm64_image_base_align = "0x200000"',
                'arm64_image_base_align = "0x300000"',
            ),
            encoding="utf-8",
        )
        out = self.root / "artifacts" / "bad-board"
        cp = self.build_chain(out)
        self.assertNotEqual(cp.returncode, 0)
        self.assertIn("power of two", cp.stderr)
        self.assertFalse(out.exists())
        board.write_text(original, encoding="utf-8")

    def test_host_c_device_planner_and_source_mutations(self) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        # The standalone host test entry must pass untouched.
        cp = subprocess.run(
            [str(DEVICE_RUN_TESTS), str(self.root / "artifacts" / "device-host")],
            capture_output=True,
            text=True,
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertIn("device_host: all checks passed", cp.stdout)

        base_source = DEVICE_PLAN_C.read_text(encoding="utf-8")
        mutations = [
            (
                "runtime load-base mismatch accepted",
                "    if (header->image_load_base != runtime_base) {\n"
                "        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;\n"
                "    }\n",
                "    if (header->image_load_base != runtime_base) {\n"
                "        return RAPHAEL_BOOT_OK;\n"
                "    }\n",
            ),
            (
                "bad handoff version accepted",
                "    if (handoff->version != RAPHAEL_BOOT_CONTRACT_VERSION ||\n",
                "    if (handoff->version == 0u ||\n",
            ),
            (
                "failed stage1 still jumps",
                "    status = raphael_device_stage1_prepare_observed(\n"
                "        header, handoff, request, boot_config, &local, out_failed_step);\n"
                "    if (status != RAPHAEL_BOOT_OK) {\n"
                "        return status;\n"
                "    }\n",
                "    status = raphael_device_stage1_prepare_observed(\n"
                "        header, handoff, request, boot_config, &local, out_failed_step);\n"
                "    if (status != RAPHAEL_BOOT_OK) {\n"
                "        jump(0u, NULL);\n"
                "        return status;\n"
                "    }\n",
            ),
            (
                "failed step always reported as VALIDATE",
                "    if (out_failed_step != NULL) {\n"
                "        *out_failed_step = step;\n"
                "    }\n",
                "    (void)step;\n"
                "    if (out_failed_step != NULL) {\n"
                "        *out_failed_step = RAPHAEL_DEVICE_STAGE1_STEP_VALIDATE;\n"
                "    }\n",
            ),
            (
                "memory-map alignment failure reported as MAPPING step",
                "    status = device_validate_memory_map_alignment(&handoff->memory_map);\n"
                "    if (status != RAPHAEL_BOOT_OK) {\n"
                "        return device_stage1_fail(status,\n"
                "                                  RAPHAEL_DEVICE_STAGE1_STEP_DARWIN,\n"
                "                                  out_failed_step);\n"
                "    }\n",
                "    status = device_validate_memory_map_alignment(&handoff->memory_map);\n"
                "    if (status != RAPHAEL_BOOT_OK) {\n"
                "        return device_stage1_fail(status,\n"
                "                                  RAPHAEL_DEVICE_STAGE1_STEP_MAPPING,\n"
                "                                  out_failed_step);\n"
                "    }\n",
            ),
            (
                "direct memory-map alignment check disabled",
                "    status = device_validate_memory_map_alignment(&handoff->memory_map);\n",
                "    (void)device_validate_memory_map_alignment(&handoff->memory_map);\n"
                "    status = RAPHAEL_BOOT_OK;\n",
            ),
            (
                "enter_observed_steps drops failure step",
                "    status = raphael_device_stage1_prepare_observed(\n"
                "        header, handoff, request, boot_config, &local, out_failed_step);\n",
                "    status = raphael_device_stage1_prepare_observed(\n"
                "        header, handoff, request, boot_config, &local, NULL);\n",
            ),
            (
                "kernel entry outside flattened kernel accepted",
                "    if (header->kernel_entry == 0u ||\n"
                "        header->kernel_entry < header->kernel_base ||\n"
                "        header->kernel_entry >= kernel_end ||\n"
                "        header->kernel_entry >= header->xnu_top_of_kernel_data) {\n"
                "        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;\n"
                "    }\n",
                "    if (header->kernel_entry == 0u ||\n"
                "        header->kernel_entry < header->kernel_base ||\n"
                "        header->kernel_entry >= header->xnu_top_of_kernel_data) {\n"
                "        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;\n"
                "    }\n",
            ),
            (
                "xnu start.s kernel_text_vmaddr relation checked",
                "    if (expected_text_vmaddr < header->xnu_virt_base ||\n"
                "        expected_text_vmaddr != header->kernel_text_vmaddr) {\n"
                "        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;\n"
                "    }\n",
                "    if (expected_text_vmaddr < header->xnu_virt_base) {\n"
                "        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;\n"
                "    }\n",
            ),
            (
                "handoff storage must follow kernel_end",
                "    if (handoff_base < kernel_end ||\n"
                "        handoff_end > header->xnu_top_of_kernel_data ||\n"
                "        handoff_end > phys_end) {\n"
                "        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;\n"
                "    }\n",
                "    if (handoff_end > header->xnu_top_of_kernel_data ||\n"
                "        handoff_end > phys_end) {\n"
                "        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;\n"
                "    }\n",
            ),
            (
                "handoff storage minimum state size checked",
                "    if (header->xnu_handoff_offset == 0u ||\n"
                "        header->xnu_handoff_size <\n"
                "            (uint64_t)sizeof(raphael_device_stage1_state_t) ||\n",
                "    if (header->xnu_handoff_offset == 0u ||\n",
            ),
            (
                "handoff storage pointer uses header offset",
                "    *out_storage = (raphael_device_stage1_state_t *)(uintptr_t)(\n"
                "        header->image_load_base + header->xnu_handoff_offset);\n",
                "    *out_storage = (raphael_device_stage1_state_t *)(uintptr_t)(\n"
                "        header->image_load_base);\n",
            ),
            (
                "ADT must be at or after kernel_end",
                "    if (adt_phys < kernel_end || adt_phys < header->xnu_phys_base ||\n",
                "    if (adt_phys < header->xnu_phys_base ||\n",
            ),
            (
                "topOfKernelData 16 KiB page-table alignment check degraded to 4 KiB",
                "(DEVICE_XNU_PT_PAGE_SIZE - 1u)",
                "(DEVICE_XNU_PAGE_SIZE - 1u)",
            ),
            (
                "topOfKernelData 16 KiB page-table page-size macro value wrong",
                "#define DEVICE_XNU_PT_PAGE_SIZE 0x4000ull",
                "#define DEVICE_XNU_PT_PAGE_SIZE 0x1000ull",
            ),
            (
                "RESERVED boot_args memory-map region required",
                "    if (!found_kernel || !found_adt || !found_handoff) {\n"
                "        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;\n"
                "    }\n",
                "    if (!found_kernel || !found_adt) {\n"
                "        (void)found_handoff;\n"
                "        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;\n"
                "    }\n",
            ),
        ]
        include_flags = [
            f"-I{ROOT / 'boot/common/include'}",
            f"-I{ROOT / 'boot/stage0/include'}",
            # boot/darwin.h still declares the host/E2E menu-based staging
            # API; no boot/menu source is compiled or linked here.
            f"-I{ROOT / 'boot/menu/include'}",
            f"-I{ROOT / 'boot/darwin/include'}",
            f"-I{ROOT / 'boot/device/include'}",
        ]
        common_sources = [
            str(ROOT / "boot/stage0/src/stage0.c"),
            str(ROOT / "boot/darwin/src/darwin.c"),
            str(ROOT / "boot/darwin/src/darwin_xnu.c"),
            str(DEVICE_TEST_C),
        ]
        for label, old, new in mutations:
            with self.subTest(mutation=label):
                self.assertEqual(base_source.count(old), 1, msg=label)
                mutated_source = self.root / "mutated_device_plan.c"
                mutated_source.write_text(
                    base_source.replace(old, new, 1), encoding="utf-8"
                )
                exe = self.root / "device_host_mutated"
                build_cmd = [
                    compiler,
                    "-std=c11",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-O2",
                    "-fno-builtin",
                    *include_flags,
                    str(mutated_source),
                    *common_sources,
                    "-o",
                    str(exe),
                ]
                built = subprocess.run(build_cmd, capture_output=True, text=True)
                self.assertEqual(
                    built.returncode,
                    0,
                    msg=f"mutated source must compile ({label}):\n{built.stderr}",
                )
                run = subprocess.run([str(exe)], capture_output=True, text=True)
                self.assertNotEqual(
                    run.returncode,
                    0,
                    msg=f"host test must catch mutation: {label}",
                )


class BootDeviceIntegrateTest(DeviceFixture):
    def setUp(self) -> None:
        super().setUp()
        chain_dir = self.root / "artifacts" / "boot-device" / "daily"
        cp = self.build_chain(chain_dir)
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.chain_bin = chain_dir / "raphael_device_chain.bin"
        self.chain_meta = chain_dir / "raphael_device_chain.json"
        self.meta = json.loads(self.chain_meta.read_text(encoding="utf-8"))
        self.derived = _device_derived_params(
            self.root,
            self.chain_meta,
            self.paths["kernel"],
            self.paths["adt"],
        )
        self.plan = self.derived["plan"]
        self.xnu_virt_base = self.derived["xnu_virt_base"]
        self.xnu_top_of_kernel_data = self.derived["xnu_top_of_kernel_data"]
        self.xnu_entry_offset = self.derived["xnu_entry_offset"]

    def _build(self, out: Path, **kwargs) -> subprocess.CompletedProcess:
        return self.build_device_image(
            out,
            chain_bin=kwargs.pop("chain_bin", self.chain_bin),
            chain_meta=kwargs.pop("chain_meta", self.chain_meta),
            **kwargs,
        )

    def _repack_with_kernel_section(
        self,
        manifest: dict,
        *,
        kernel_section: bytes,
        gzip_stream: bytes,
        fdt_bytes: bytes | None,
        fdt_meta: dict | None = None,
        drop_fdt: bool = False,
        validate_pack: bool = True,
    ) -> tuple[dict, bytes]:
        facts = layout.parse_board_boot_facts(
            tomllib.loads(
                (self.root / "boards/raphael/board.toml").read_text(encoding="utf-8")
            )
        )
        bootargs = manifest["bootargs"]
        image_bytes = integrate.BOOTIMG.pack_boot_image(
            kernel=kernel_section,
            ramdisk=integrate.DEVICE_RAMDISK,
            header_version=0,
            base=0,
            kernel_offset=facts.kernel_addr,
            ramdisk_offset=facts.ramdisk_addr,
            tags_offset=facts.tags_addr,
            page_size=facts.page_size,
            name="raphael",
            cmdline=" ".join(bootargs),
            extra_cmdline="",
            max_size=0x8000000,
        )
        parsed = (
            integrate.BOOTIMG.validate_boot_image(image_bytes)
            if validate_pack
            else None
        )
        bad = copy.deepcopy(manifest)
        bad["image"]["size"] = len(image_bytes)
        bad["image"]["sha256"] = _sha256(image_bytes)
        bad["image"]["boot_id_sha1"] = parsed.id.hex() if parsed else "0" * 40
        bad["image"]["sections"]["kernel"]["size"] = len(kernel_section)
        bad["image"]["sections"]["kernel"]["sha256"] = _sha256(kernel_section)
        bad["device_image"]["compressed_size"] = len(gzip_stream)
        bad["device_image"]["compressed_sha256"] = _sha256(gzip_stream)
        bad["device_image"]["kernel_section"] = {
            "size": len(kernel_section),
            "sha256": _sha256(kernel_section),
        }
        if drop_fdt:
            bad["device_image"].pop("fdt", None)
        else:
            if fdt_meta is None:
                assert fdt_bytes is not None
                fdt_meta = copy.deepcopy(manifest["device_image"]["fdt"])
                fdt_meta.update(
                    {
                        "offset": len(gzip_stream),
                        "size": len(fdt_bytes),
                        "sha256": _sha256(fdt_bytes),
                        "magic": "0xd00dfeed",
                    }
                )
                try:
                    desc = integrate.DEVICE_FDT.describe_fdt_data(fdt_bytes)
                except Exception:  # noqa: BLE001 - invalid FDT rejection tests
                    pass
                else:
                    fdt_meta.update(
                        {
                            "identity": desc["identity"],
                            "header": desc["header"],
                            "summary": desc["summary"],
                        }
                    )
            bad["device_image"]["fdt"] = fdt_meta
        return bad, image_bytes

    def test_device_target_end_to_end_and_manifest_cross_checks(self) -> None:
        out1 = self.root / "artifacts" / "boot-out1"
        out2 = self.root / "artifacts" / "boot-out2"
        cp1 = self._build(out1)
        self.assertEqual(cp1.returncode, 0, msg=cp1.stderr)
        cp2 = self._build(out2)
        self.assertEqual(cp2.returncode, 0, msg=cp2.stderr)
        image_name = "boot-raphael-daily-device-0.1.0.img"
        self.assertEqual(
            sorted(path.name for path in out1.iterdir()),
            sorted([image_name, "boot-manifest.json"]),
        )
        image_bytes = (out1 / image_name).read_bytes()
        manifest_bytes = (out1 / "boot-manifest.json").read_bytes()
        self.assertEqual(image_bytes, (out2 / image_name).read_bytes())
        self.assertEqual(
            manifest_bytes, (out2 / "boot-manifest.json").read_bytes()
        )
        self.assertNotIn(str(self.root), manifest_bytes.decode("utf-8"))
        self.assertNotIn(str(ROOT), manifest_bytes.decode("utf-8"))

        manifest = json.loads(manifest_bytes.decode("utf-8"))
        self.assertEqual(
            integrate.validate_boot_manifest(manifest, image_bytes), []
        )
        self.assertEqual(manifest["schema_version"], 1)
        self.assertEqual(manifest["target"], "device")
        self.assertEqual(manifest["profile"], "daily")
        self.assertEqual(manifest["commit"], "a" * 40)
        self.assertEqual(
            manifest["board"]["sha256"],
            _sha256((self.root / "boards/raphael/board.toml").read_bytes()),
        )
        self.assertEqual(manifest["kernel"]["size"], len(self.kernel_bytes))
        self.assertEqual(
            manifest["kernel"]["sha256"], _sha256(self.kernel_bytes)
        )
        flattened = manifest["kernel"]["flattened"]
        self.assertEqual(flattened["size"], len(self.kernel_flat))
        self.assertEqual(flattened["sha256"], _sha256(self.kernel_flat))
        self.assertEqual(
            flattened["entry_offset"], hex(self.kernel_image.entry_offset)
        )
        self.assertEqual(flattened["entry_va"], hex(self.kernel_image.entry_va))
        self.assertEqual(
            flattened["text_vmaddr"], hex(self.kernel_image.text_vmaddr)
        )
        self.assertEqual(flattened["entry_source"], "lc_unixthread")
        self.assertGreaterEqual(len(flattened["segments"]), 3)
        self.assertEqual(
            _sha256(self.kernel_flat), _sha256(self.kernel_image.flattened)
        )
        self.assertNotEqual(self.kernel_flat, self.kernel_bytes)
        self.assertEqual(manifest["adt"]["size"], len(self.boot_adt_bytes))
        self.assertEqual(manifest["adt"]["sha256"], _sha256(self.boot_adt_bytes))
        self.assertEqual(
            manifest["components"]["boot_chain"],
            {
                "size": len(self.chain_bin.read_bytes()),
                "sha256": _sha256(self.chain_bin.read_bytes()),
            },
        )
        self.assertEqual(
            manifest["bootargs"],
            ["console=ttyS0", 'raphael_boot_mode="quiet mode"'],
        )
        self.assertEqual(
            manifest["image"]["cmdline"],
            'console=ttyS0 raphael_boot_mode="quiet mode"',
        )
        self.assertEqual(manifest["image"]["boot_header_version"], 0)
        self.assertEqual(manifest["image"]["page_size"], 4096)
        self.assertEqual(
            manifest["image"]["addresses"],
            {
                "kernel": "0x8000",
                "ramdisk": "0x0",
                "second": "0x0",
                "tags": "0x100",
            },
        )
        device_image = manifest["device_image"]
        self.assertEqual(
            device_image["arm64_header"],
            {
                "text_offset": "0x80000",
                "flags": "0xa",
                "base_align": "0x200000",
                "image_size": device_image["size"],
                "magic": f"0x{layout.ARM64_IMAGE_MAGIC:08x}",
            },
        )
        entry_offset = int(self.meta["symbols"]["entry_offset"], 16)
        stage1_offset = int(self.meta["symbols"]["stage1_offset"], 16)
        stage1_entry = IMAGE_BASE + stage1_offset
        plan = self.plan
        self.assertEqual(plan.payload_size, manifest["device_image"]["layout"]["payload"]["size"])
        layout_manifest = device_image["layout"]
        self.assertEqual(layout_manifest["image_load_base"], hex(IMAGE_BASE))
        self.assertEqual(layout_manifest["image_size"], plan.image_size)
        self.assertEqual(layout_manifest["entry_offset"], hex(entry_offset))
        self.assertEqual(layout_manifest["stage1_offset"], hex(stage1_offset))
        self.assertEqual(layout_manifest["stage1_entry"], hex(stage1_entry))
        self.assertEqual(
            layout_manifest["payload"]["offset"], hex(plan.payload_offset)
        )
        self.assertEqual(
            layout_manifest["payload"]["next_entry"], hex(stage1_entry)
        )
        self.assertEqual(layout_manifest["adt"]["base"], hex(plan.adt_base))
        self.assertEqual(layout_manifest["adt"]["offset"], hex(plan.adt_offset))
        self.assertEqual(layout_manifest["adt"]["region_size"], plan.adt_region_size)
        self.assertEqual(
            layout_manifest["kernel"]["base"], hex(plan.kernel_base)
        )
        self.assertEqual(
            layout_manifest["kernel"]["offset"], hex(plan.kernel_offset)
        )
        self.assertEqual(
            layout_manifest["kernel"]["size"], len(self.kernel_flat)
        )
        self.assertEqual(
            layout_manifest["kernel"]["region_size"], plan.kernel_region_size
        )
        self.assertEqual(
            layout_manifest["kernel"]["entry"], hex(plan.kernel_entry)
        )
        self.assertEqual(
            layout_manifest["kernel"]["entry_offset"],
            hex(self.kernel_image.entry_offset),
        )
        self.assertEqual(
            layout_manifest["kernel"]["text_vmaddr"],
            hex(self.kernel_image.text_vmaddr),
        )
        self.assertEqual(
            layout_manifest["kernel"]["raw_sha256"], _sha256(self.kernel_bytes)
        )
        self.assertEqual(
            layout_manifest["kernel"]["raw_size"], len(self.kernel_bytes)
        )
        self.assertEqual(
            layout_manifest["kernel"]["sha256"], _sha256(self.kernel_flat)
        )
        self.assertEqual(
            layout_manifest["handoff"],
            {
                "offset": hex(plan.handoff_offset),
                "base": hex(plan.handoff_base),
                "size": plan.handoff_size,
                "region_end": hex(plan.handoff_end),
            },
        )
        self.assertEqual(
            layout_manifest["xnu"],
            {
                "virt_base": hex(self.xnu_virt_base),
                "phys_base": hex(PHYS_BASE),
                "mem_size": "0x10000000",
                "mem_size_actual": "0x0",
                "top_of_kernel_data": hex(self.xnu_top_of_kernel_data),
                "boot_flags": "0x0",
                "kernel_text_vmaddr": hex(self.kernel_image.text_vmaddr),
                "bootstrap_kva_start": hex(plan.bootstrap_kva_start),
                "bootstrap_phys_start": hex(plan.bootstrap_phys_start),
                "bootstrap_phys_end": hex(plan.bootstrap_phys_end),
                "end_kern_phys": hex(plan.end_kern_phys),
                "end_kern_kva": hex(plan.end_kern_kva),
                "device_tree_phys": hex(plan.device_tree_phys),
                "device_tree_kva": hex(plan.device_tree_kva),
                "device_tree_length": len(self.boot_adt_bytes),
                "boot_args_phys": hex(plan.boot_args_phys),
                "boot_args_kva": hex(plan.boot_args_kva),
                "boot_args_region_end": hex(plan.handoff_end),
            },
        )
        self.assertEqual(
            layout_manifest["memory_map"],
            [
                {"base": hex(r.base), "size": hex(r.size), "kind": r.kind}
                for r in plan.regions
            ],
        )
        self.assertGreaterEqual(plan.adt_base, plan.kernel_base + plan.kernel_region_size)
        self.assertGreaterEqual(plan.handoff_base, plan.kernel_base + plan.kernel_region_size)
        self.assertGreaterEqual(
            int(layout_manifest["xnu"]["boot_args_kva"], 16),
            int(layout_manifest["xnu"]["bootstrap_kva_start"], 16),
        )

        parsed_image = integrate.BOOTIMG.validate_boot_image(
            image_bytes, max_size=0x8000000
        )
        self.assertEqual(parsed_image.header_version, 0)
        self.assertEqual(parsed_image.page_size, 4096)
        self.assertEqual(parsed_image.ramdisk, integrate.DEVICE_RAMDISK)
        self.assertEqual(parsed_image.second, b"")
        self.assertEqual(parsed_image.dtb, b"")
        self.assertEqual(parsed_image.cmdline, manifest["image"]["cmdline"])
        self.assertEqual(parsed_image.extra_cmdline, "")
        self.assertEqual(parsed_image.id.hex(), manifest["image"]["boot_id_sha1"])
        self.assertEqual(
            parsed_image.kernel,
            (out1 / image_name).read_bytes()[
                parsed_image.summary()["sections"]["kernel"]["offset"]:
                parsed_image.summary()["sections"]["kernel"]["offset"]
                + len(parsed_image.kernel)
            ],
        )
        kernel_section = parsed_image.kernel
        gzip_stream, appended_fdt = integrate.BOOTIMG.split_gzip_stream(
            kernel_section
        )
        self.assertEqual(
            kernel_section, gzip_stream + self.fdt_bytes
        )
        self.assertEqual(appended_fdt, self.fdt_bytes)
        self.assertEqual(
            len(kernel_section), device_image["kernel_section"]["size"]
        )
        self.assertEqual(
            _sha256(kernel_section), device_image["kernel_section"]["sha256"]
        )
        fdt_desc = integrate.DEVICE_FDT.describe_fdt_data(self.fdt_bytes)
        self.assertEqual(
            device_image["fdt"],
            {
                "source": "explicit-file",
                "offset": len(gzip_stream),
                "size": len(self.fdt_bytes),
                "sha256": _sha256(self.fdt_bytes),
                "magic": "0xd00dfeed",
                "identity": fdt_desc["identity"],
                "header": fdt_desc["header"],
                "summary": fdt_desc["summary"],
            },
        )
        self.assertEqual(len(gzip_stream), device_image["compressed_size"])
        self.assertEqual(_sha256(gzip_stream), device_image["compressed_sha256"])
        self.assertEqual(gzip_stream[:2], b"\x1f\x8b")
        self.assertEqual(
            len(gzip_stream) + len(self.fdt_bytes), len(kernel_section)
        )
        flat = layout.deterministic_gunzip(gzip_stream)
        self.assertEqual(len(flat), device_image["size"])
        self.assertEqual(_sha256(flat), device_image["sha256"])
        self.assertEqual(gzip_stream, layout.deterministic_gzip(flat))
        fdt_info = bootimg.parse_fdt(appended_fdt)
        self.assertEqual(fdt_info.totalsize, len(self.fdt_bytes))
        flat_arm64 = layout.parse_arm64_header(flat)
        self.assertEqual(flat_arm64.text_offset, 0x80000)
        self.assertEqual(flat_arm64.flags, 0xA)
        self.assertEqual(flat_arm64.image_size, len(flat))
        self.assertEqual(
            layout.branch_target_offset(flat_arm64.code0), entry_offset
        )
        flat_header = layout.parse_device_header(
            flat[0x40:0x40 + layout.DEVICE_HEADER_SIZE]
        )
        self.assertEqual(flat_header.image_load_base, IMAGE_BASE)
        self.assertEqual(flat_header.image_size, len(flat))
        self.assertEqual(flat_header.payload_offset, plan.payload_offset)
        self.assertEqual(flat_header.kernel_entry, plan.kernel_entry)
        self.assertEqual(flat_header.xnu_virt_base, self.xnu_virt_base)
        self.assertEqual(flat_header.xnu_phys_base, PHYS_BASE)
        self.assertEqual(flat_header.xnu_mem_size, 0x10000000)
        self.assertEqual(flat_header.xnu_top_of_kernel_data, self.xnu_top_of_kernel_data)
        self.assertEqual(flat_header.kernel_base, plan.kernel_base)
        self.assertEqual(flat_header.kernel_region_size, plan.kernel_region_size)
        self.assertEqual(flat_header.kernel_text_vmaddr, self.kernel_image.text_vmaddr)
        self.assertEqual(flat_header.xnu_handoff_offset, plan.handoff_offset)
        self.assertEqual(flat_header.xnu_handoff_size, plan.handoff_size)
        payload_bytes = flat[
            plan.payload_offset:plan.payload_offset + plan.payload_size
        ]
        self.assertEqual(
            _sha256(payload_bytes),
            device_image["layout"]["payload"]["sha256"],
        )
        parsed_payload = integrate.STAGE0_PAYLOAD.parse_payload(payload_bytes)
        self.assertEqual(
            parsed_payload.request_kind, integrate.STAGE0_PAYLOAD.REQUEST_PROFILE
        )
        self.assertEqual(parsed_payload.request_profile, "daily")
        self.assertEqual(parsed_payload.adt_size, len(self.boot_adt_bytes))
        self.assertEqual(parsed_payload.next_entry, plan.stage1_entry)
        self.assertEqual(parsed_payload.adt_base, plan.adt_base)
        self.assertEqual(
            [
                (r.base, r.size, r.kind)
                for r in parsed_payload.regions
            ],
            [(r.base, r.size, r.kind) for r in plan.regions],
        )
        self.assertEqual(
            flat[plan.adt_offset:plan.adt_offset + len(self.boot_adt_bytes)],
            self.boot_adt_bytes,
        )
        self.assertEqual(
            flat[plan.kernel_offset:plan.kernel_offset + len(self.kernel_flat)],
            self.kernel_flat,
        )
        self.assertEqual(
            flat[
                plan.handoff_offset:plan.handoff_offset + plan.handoff_size
            ],
            b"\0" * plan.handoff_size,
        )
        reconstructed = bytearray(flat[: device_image["layout"]["static_file_size"]])
        struct.pack_into(
            "<Q",
            reconstructed,
            16,
            int(device_image["layout"]["image_size_placeholder"], 16),
        )
        reconstructed[
            layout.DEVICE_HEADER_OFFSET:
            layout.DEVICE_HEADER_OFFSET + layout.DEVICE_HEADER_SIZE
        ] = b"\0" * layout.DEVICE_HEADER_SIZE
        self.assertEqual(
            _sha256(bytes(reconstructed)),
            manifest["components"]["boot_chain"]["sha256"],
        )

    def test_manifest_tampering_and_noncanonical_gzip_are_rejected(self) -> None:
        out = self.root / "artifacts" / "tamper"
        cp = self._build(out)
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        image_bytes = (out / "boot-raphael-daily-device-0.1.0.img").read_bytes()
        manifest = json.loads(
            (out / "boot-manifest.json").read_text(encoding="utf-8")
        )
        self.assertEqual(integrate.validate_boot_manifest(manifest, image_bytes), [])

        def set_path(obj, path, value):
            target = obj
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value

        mutations = [
            ("schema", ("schema_version",), 2),
            ("target", ("target",), "host"),
            ("profile", ("profile",), "debug"),
            ("commit", ("commit",), "not-a-commit"),
            ("board hash format", ("board", "sha256"), "not-a-sha"),
            ("kernel size", ("kernel", "size"), manifest["kernel"]["size"] + 1),
            ("kernel hash", ("kernel", "sha256"), "0" * 64),
            ("adt size", ("adt", "size"), manifest["adt"]["size"] + 1),
            ("adt hash", ("adt", "sha256"), "0" * 64),
            (
                "component size",
                ("components", "boot_chain", "size"),
                manifest["components"]["boot_chain"]["size"] + 1,
            ),
            (
                "component hash",
                ("components", "boot_chain", "sha256"),
                "0" * 64,
            ),
            ("extra component", ("components", "stage0"), {"size": 1, "sha256": "0" * 64}),
            ("bootargs", ("bootargs",), ["console=ttyS0"]),
            ("modules hash", ("enabled_modules_sha256",), "0" * 64),
            ("image file", ("image", "file"), "bad"),
            ("image size", ("image", "size"), manifest["image"]["size"] + 1),
            ("image hash", ("image", "sha256"), "0" * 64),
            ("boot header version", ("image", "boot_header_version"), 2),
            ("page size", ("image", "page_size"), 8192),
            ("boot id", ("image", "boot_id_sha1"), "0" * 40),
            ("cmdline", ("image", "cmdline"), "x"),
            ("extra cmdline", ("image", "extra_cmdline"), "x"),
            ("address kernel", ("image", "addresses", "kernel"), "0x0"),
            ("address ramdisk", ("image", "addresses", "ramdisk"), "0x1000"),
            (
                "section kernel hash",
                ("image", "sections", "kernel", "sha256"),
                "0" * 64,
            ),
            (
                "section kernel offset",
                ("image", "sections", "kernel", "offset"),
                manifest["image"]["sections"]["kernel"]["offset"] + 4096,
            ),
            (
                "section ramdisk offset",
                ("image", "sections", "ramdisk", "offset"),
                manifest["image"]["sections"]["ramdisk"]["offset"] + 4096,
            ),
            (
                "section kernel size",
                ("image", "sections", "kernel", "size"),
                manifest["image"]["sections"]["kernel"]["size"] + 1,
            ),
            ("ramdisk hash", ("image", "sections", "ramdisk", "sha256"), "0" * 64),
            ("time policy", ("time_policy",), ""),
            ("build env", ("build_environment", "python"), ""),
            ("device image size", ("device_image", "size"), manifest["device_image"]["size"] + 1),
            ("device image hash", ("device_image", "sha256"), "0" * 64),
            (
                "device compressed size",
                ("device_image", "compressed_size"),
                manifest["device_image"]["compressed_size"] + 1,
            ),
            (
                "device compressed hash",
                ("device_image", "compressed_sha256"),
                "0" * 64,
            ),
            (
                "device kernel_section size",
                ("device_image", "kernel_section", "size"),
                manifest["device_image"]["kernel_section"]["size"] + 1,
            ),
            (
                "device kernel_section hash",
                ("device_image", "kernel_section", "sha256"),
                "0" * 64,
            ),
            (
                "device fdt missing",
                ("device_image", "fdt"),
                None,
            ),
            (
                "device fdt source",
                ("device_image", "fdt", "source"),
                "other",
            ),
            (
                "device fdt offset",
                ("device_image", "fdt", "offset"),
                manifest["device_image"]["fdt"]["offset"] + 1,
            ),
            (
                "device fdt size",
                ("device_image", "fdt", "size"),
                manifest["device_image"]["fdt"]["size"] + 1,
            ),
            (
                "device fdt hash",
                ("device_image", "fdt", "sha256"),
                "0" * 64,
            ),
            (
                "device fdt magic",
                ("device_image", "fdt", "magic"),
                "0x0",
            ),
            (
                "device fdt identity model",
                ("device_image", "fdt", "identity", "model"),
                "SM8150",
            ),
            (
                "device fdt identity board-id",
                ("device_image", "fdt", "identity", "board_id"),
                ["0x0", "0x0"],
            ),
            (
                "device fdt identity msm-id",
                ("device_image", "fdt", "identity", "msm_id"),
                ["0x153", "0x10000"],
            ),
            (
                "device fdt header totalsize",
                ("device_image", "fdt", "header", "totalsize"),
                manifest["device_image"]["fdt"]["header"]["totalsize"] + 1,
            ),
            (
                "device fdt summary nodes",
                ("device_image", "fdt", "summary", "nodes"),
                manifest["device_image"]["fdt"]["summary"]["nodes"] + 1,
            ),
            (
                "arm64 text offset",
                ("device_image", "arm64_header", "text_offset"),
                "0x0",
            ),
            (
                "arm64 flags",
                ("device_image", "arm64_header", "flags"),
                "0x0",
            ),
            (
                "arm64 base align",
                ("device_image", "arm64_header", "base_align"),
                "0x300000",
            ),
            (
                "arm64 magic",
                ("device_image", "arm64_header", "magic"),
                "0x0",
            ),
            (
                "arm64 image size",
                ("device_image", "arm64_header", "image_size"),
                manifest["device_image"]["size"] + 1,
            ),
            (
                "layout image load base",
                ("device_image", "layout", "image_load_base"),
                hex(IMAGE_BASE + 0x1000),
            ),
            (
                "layout image size",
                ("device_image", "layout", "image_size"),
                manifest["device_image"]["size"] + 1,
            ),
            (
                "layout entry offset",
                ("device_image", "layout", "entry_offset"),
                "0xa4",
            ),
            (
                "layout stage1_offset",
                ("device_image", "layout", "stage1_offset"),
                "0x204",
            ),
            (
                "layout stage1 entry",
                ("device_image", "layout", "stage1_entry"),
                "0x80080004",
            ),
            (
                "layout header offset",
                ("device_image", "layout", "device_header_offset"),
                "0x0",
            ),
            (
                "layout static file size",
                ("device_image", "layout", "static_file_size"),
                manifest["device_image"]["layout"]["static_file_size"] + 1,
            ),
            (
                "layout span end",
                ("device_image", "layout", "static_span_end_offset"),
                "0x4",
            ),
            (
                "layout placeholder",
                ("device_image", "layout", "image_size_placeholder"),
                "0x1000",
            ),
            (
                "layout config darwin",
                ("device_image", "layout", "config", "darwin_config_sha256"),
                "0" * 64,
            ),
            (
                "layout payload offset",
                ("device_image", "layout", "payload", "offset"),
                "0x1000",
            ),
            (
                "layout payload size",
                ("device_image", "layout", "payload", "size"),
                manifest["device_image"]["layout"]["payload"]["size"] + 1,
            ),
            (
                "layout payload hash",
                ("device_image", "layout", "payload", "sha256"),
                "0" * 64,
            ),
            (
                "layout payload next entry",
                ("device_image", "layout", "payload", "next_entry"),
                "0x80080004",
            ),
            (
                "layout payload adt base",
                ("device_image", "layout", "payload", "adt_base"),
                "0x80080000",
            ),
            (
                "layout payload adt size",
                ("device_image", "layout", "payload", "adt_size"),
                manifest["device_image"]["layout"]["payload"]["adt_size"] + 1,
            ),
            (
                "layout adt base",
                ("device_image", "layout", "adt", "base"),
                "0x80080000",
            ),
            (
                "layout adt offset",
                ("device_image", "layout", "adt", "offset"),
                "0x1000",
            ),
            (
                "layout adt size",
                ("device_image", "layout", "adt", "size"),
                manifest["device_image"]["layout"]["adt"]["size"] + 1,
            ),
            (
                "layout adt region size",
                ("device_image", "layout", "adt", "region_size"),
                manifest["device_image"]["layout"]["adt"]["region_size"] + 1,
            ),
            (
                "layout adt region end",
                ("device_image", "layout", "adt", "region_end"),
                hex(
                    int(
                        manifest["device_image"]["layout"]["adt"]["region_end"], 16
                    )
                    + 0x1000
                ),
            ),
            (
                "layout adt hash",
                ("device_image", "layout", "adt", "sha256"),
                "0" * 64,
            ),
            (
                "layout kernel base",
                ("device_image", "layout", "kernel", "base"),
                "0x80080000",
            ),
            (
                "layout kernel offset",
                ("device_image", "layout", "kernel", "offset"),
                "0x1000",
            ),
            (
                "layout kernel size",
                ("device_image", "layout", "kernel", "size"),
                manifest["device_image"]["layout"]["kernel"]["size"] + 1,
            ),
            (
                "layout kernel region size",
                ("device_image", "layout", "kernel", "region_size"),
                manifest["device_image"]["layout"]["kernel"]["region_size"] + 1,
            ),
            (
                "layout kernel region end",
                ("device_image", "layout", "kernel", "region_end"),
                "0x80090000",
            ),
            (
                "layout kernel entry",
                ("device_image", "layout", "kernel", "entry"),
                "0x80080000",
            ),
            (
                "layout kernel entry offset",
                ("device_image", "layout", "kernel", "entry_offset"),
                "0x200",
            ),
            (
                "layout kernel hash",
                ("device_image", "layout", "kernel", "sha256"),
                "0" * 64,
            ),
            (
                "layout xnu virt",
                ("device_image", "layout", "xnu", "virt_base"),
                "0x0",
            ),
            (
                "layout xnu phys",
                ("device_image", "layout", "xnu", "phys_base"),
                "0x0",
            ),
            (
                "layout xnu mem size",
                ("device_image", "layout", "xnu", "mem_size"),
                "0x0",
            ),
            (
                "layout xnu mem actual",
                ("device_image", "layout", "xnu", "mem_size_actual"),
                "0x1000",
            ),
            (
                "layout xnu top",
                ("device_image", "layout", "xnu", "top_of_kernel_data"),
                "0x0",
            ),
            (
                "layout xnu boot flags",
                ("device_image", "layout", "xnu", "boot_flags"),
                "0x1",
            ),
            (
                "flattened size",
                ("kernel", "flattened", "size"),
                manifest["kernel"]["flattened"]["size"] + 1,
            ),
            (
                "flattened sha256",
                ("kernel", "flattened", "sha256"),
                "0" * 64,
            ),
            (
                "flattened entry offset",
                ("kernel", "flattened", "entry_offset"),
                "0x200",
            ),
            (
                "flattened entry va",
                ("kernel", "flattened", "entry_va"),
                "0x0",
            ),
            (
                "flattened entry source",
                ("kernel", "flattened", "entry_source"),
                "stub",
            ),
            (
                "flattened text vmaddr",
                ("kernel", "flattened", "text_vmaddr"),
                "0x0",
            ),
            (
                "flattened segments empty",
                ("kernel", "flattened", "segments"),
                [],
            ),
            (
                "flattened __TEXT mapped flag",
                ("kernel", "flattened", "segments", 0, "mapped"),
                False,
            ),
            (
                "layout kernel raw sha",
                ("device_image", "layout", "kernel", "raw_sha256"),
                "0" * 64,
            ),
            (
                "layout kernel raw size",
                ("device_image", "layout", "kernel", "raw_size"),
                manifest["device_image"]["layout"]["kernel"]["raw_size"] + 1,
            ),
            (
                "layout kernel text vmaddr",
                ("device_image", "layout", "kernel", "text_vmaddr"),
                "0x0",
            ),
            (
                "layout handoff offset",
                ("device_image", "layout", "handoff", "offset"),
                "0x1000",
            ),
            (
                "layout handoff base",
                ("device_image", "layout", "handoff", "base"),
                "0x80080000",
            ),
            (
                "layout handoff size",
                ("device_image", "layout", "handoff", "size"),
                manifest["device_image"]["layout"]["handoff"]["size"] + 4096,
            ),
            (
                "layout handoff region end",
                ("device_image", "layout", "handoff", "region_end"),
                "0x80080000",
            ),
            (
                "layout xnu kernel text vmaddr",
                ("device_image", "layout", "xnu", "kernel_text_vmaddr"),
                "0x0",
            ),
            (
                "layout xnu bootstrap kva start",
                ("device_image", "layout", "xnu", "bootstrap_kva_start"),
                "0x0",
            ),
            (
                "layout xnu end kern kva",
                ("device_image", "layout", "xnu", "end_kern_kva"),
                "0x0",
            ),
            (
                "layout xnu device tree kva",
                ("device_image", "layout", "xnu", "device_tree_kva"),
                "0x0",
            ),
            (
                "layout xnu boot args phys",
                ("device_image", "layout", "xnu", "boot_args_phys"),
                "0x80080000",
            ),
            (
                "layout xnu boot args kva",
                ("device_image", "layout", "xnu", "boot_args_kva"),
                "0x0",
            ),
            (
                "layout xnu device tree length",
                ("device_image", "layout", "xnu", "device_tree_length"),
                manifest["device_image"]["layout"]["xnu"]["device_tree_length"] + 1,
            ),
        ]
        for label, path, value in mutations:
            with self.subTest(mutation=label):
                bad = copy.deepcopy(manifest)
                set_path(bad, path, value)
                self.assertNotEqual(
                    integrate.validate_boot_manifest(bad, image_bytes),
                    [],
                    msg=f"manifest tamper not rejected: {label}",
                )

        # Region list tampering: overlap, misalignment, missing region.
        for label, mutate_regions in (
            ("overlap", lambda regions: regions.__setitem__(
                1, {"base": regions[0]["base"], "size": regions[1]["size"], "kind": 2}
            )),
            ("misaligned", lambda regions: regions[0].__setitem__(
                "size", hex(int(regions[0]["size"], 16) + 1)
            )),
            ("missing", lambda regions: regions.pop()),
            ("missing boot_args reserved", lambda regions: regions.pop(4)),
            ("reserved kind", lambda regions: regions[4].__setitem__("kind", 0)),
            ("extra", lambda regions: regions.append({"base": "0x1000", "size": "0x1000", "kind": 0})),
        ):
            with self.subTest(mutation=f"memory_map {label}"):
                bad = copy.deepcopy(manifest)
                mutate_regions(bad["device_image"]["layout"]["memory_map"])
                self.assertNotEqual(
                    integrate.validate_boot_manifest(bad, image_bytes), []
                )

        # Image byte tamper.
        tampered = bytearray(image_bytes)
        tampered[0] ^= 0xFF
        self.assertNotEqual(
            integrate.validate_boot_manifest(manifest, bytes(tampered)), []
        )

        # Non-canonical gzip stream (valid gzip, same flat image) must be
        # rejected even when manifest hashes/id are recomputed.
        parsed = integrate.BOOTIMG.validate_boot_image(image_bytes)
        gzip_stream, appended_fdt = integrate.BOOTIMG.split_gzip_stream(
            parsed.kernel
        )
        flat = layout.deterministic_gunzip(gzip_stream)
        noncanonical = bytearray(layout.deterministic_gzip(flat))
        noncanonical[4:8] = struct.pack("<I", 12345)  # nonzero mtime
        bad_manifest, bad_image = self._repack_with_kernel_section(
            manifest,
            kernel_section=bytes(noncanonical) + appended_fdt,
            gzip_stream=bytes(noncanonical),
            fdt_bytes=appended_fdt,
        )
        errors = integrate.validate_boot_manifest(bad_manifest, bad_image)
        self.assertTrue(
            any("canonical deterministic gzip" in err for err in errors),
            errors,
        )

    def test_appended_fdt_and_old_image_rejections(self) -> None:
        out = self.root / "artifacts" / "fdt-rejections"
        cp = self._build(out)
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        image_bytes = (out / "boot-raphael-daily-device-0.1.0.img").read_bytes()
        manifest = json.loads(
            (out / "boot-manifest.json").read_text(encoding="utf-8")
        )
        parsed = integrate.BOOTIMG.validate_boot_image(image_bytes)
        gzip_stream, fdt_bytes = integrate.BOOTIMG.split_gzip_stream(
            parsed.kernel
        )
        flat = layout.deterministic_gunzip(gzip_stream)

        # Old T-M1-27-style image with no appended FDT must fail both the
        # generic boot image validator and manifest validation.
        no_fdt_image = integrate.BOOTIMG.pack_boot_image(
            kernel=gzip_stream,
            ramdisk=integrate.DEVICE_RAMDISK,
            header_version=0,
            base=0,
            kernel_offset=0x8000,
            ramdisk_offset=0x0,
            tags_offset=0x100,
            page_size=4096,
            name="raphael",
            cmdline=manifest["image"]["cmdline"],
            extra_cmdline="",
            max_size=0x8000000,
        )
        with self.assertRaises(integrate.BOOTIMG.BootPackError) as ctx:
            integrate.BOOTIMG.validate_boot_image(no_fdt_image)
        self.assertIn("no appended FDT", str(ctx.exception))
        bad_manifest, bad_image = self._repack_with_kernel_section(
            manifest,
            kernel_section=gzip_stream,
            gzip_stream=gzip_stream,
            fdt_bytes=None,
            drop_fdt=True,
            validate_pack=False,
        )
        errors = integrate.validate_boot_manifest(bad_manifest, bad_image)
        self.assertTrue(
            any("appended FDT" in err or "device_image.fdt" in err for err in errors),
            errors,
        )

        # Bad magic.
        bad_fdt = b"BAD!" + fdt_bytes[4:]
        bad_section = gzip_stream + bad_fdt
        with self.assertRaises(integrate.BOOTIMG.BootPackError):
            integrate.BOOTIMG.validate_boot_image(
                integrate.BOOTIMG.pack_boot_image(
                    kernel=bad_section,
                    ramdisk=integrate.DEVICE_RAMDISK,
                    header_version=0,
                    base=0,
                    kernel_offset=0x8000,
                    ramdisk_offset=0x0,
                    tags_offset=0x100,
                    page_size=4096,
                    name="raphael",
                    cmdline=manifest["image"]["cmdline"],
                    extra_cmdline="",
                    max_size=0x8000000,
                )
            )
        bad_manifest, bad_image = self._repack_with_kernel_section(
            manifest,
            kernel_section=bad_section,
            gzip_stream=gzip_stream,
            fdt_bytes=bad_fdt,
            validate_pack=False,
        )
        errors = integrate.validate_boot_manifest(bad_manifest, bad_image)
        self.assertTrue(any("FDT" in err for err in errors), errors)

        # Header totalsize beyond appended length (length out of bounds).
        bad_fdt = bytearray(fdt_bytes)
        struct.pack_into(">I", bad_fdt, 4, len(fdt_bytes) + 4096)
        bad_fdt = bytes(bad_fdt)
        bad_manifest, bad_image = self._repack_with_kernel_section(
            manifest,
            kernel_section=gzip_stream + bad_fdt,
            gzip_stream=gzip_stream,
            fdt_bytes=bad_fdt,
            validate_pack=False,
        )
        errors = integrate.validate_boot_manifest(bad_manifest, bad_image)
        self.assertTrue(any("FDT" in err for err in errors), errors)

        # Tail truncation (one byte removed from FDT).
        bad_fdt = fdt_bytes[:-1]
        bad_manifest, bad_image = self._repack_with_kernel_section(
            manifest,
            kernel_section=gzip_stream + bad_fdt,
            gzip_stream=gzip_stream,
            fdt_bytes=bad_fdt,
            validate_pack=False,
        )
        errors = integrate.validate_boot_manifest(bad_manifest, bad_image)
        self.assertTrue(any("FDT" in err for err in errors), errors)

        # Duplicate FDT appended (gzip + fdt + fdt); generic validator
        # rejects duplicate blobs and manifest size/hash rejects extras.
        duplicated_section = gzip_stream + fdt_bytes + fdt_bytes
        with self.assertRaises(integrate.BOOTIMG.BootPackError) as ctx:
            integrate.BOOTIMG.validate_boot_image(
                integrate.BOOTIMG.pack_boot_image(
                    kernel=duplicated_section,
                    ramdisk=integrate.DEVICE_RAMDISK,
                    header_version=0,
                    base=0,
                    kernel_offset=0x8000,
                    ramdisk_offset=0x0,
                    tags_offset=0x100,
                    page_size=4096,
                    name="raphael",
                    cmdline=manifest["image"]["cmdline"],
                    extra_cmdline="",
                    max_size=0x8000000,
                )
            )
        self.assertIn("duplicate appended FDT", str(ctx.exception))
        bad_manifest, bad_image = self._repack_with_kernel_section(
            manifest,
            kernel_section=duplicated_section,
            gzip_stream=gzip_stream,
            fdt_bytes=fdt_bytes,
            validate_pack=False,
        )
        errors = integrate.validate_boot_manifest(bad_manifest, bad_image)
        self.assertNotEqual(errors, [])

        # Wrong order: FDT before the gzip stream must fail manifest
        # validation (gzip stream not at kernel section start).
        bad_manifest, bad_image = self._repack_with_kernel_section(
            manifest,
            kernel_section=fdt_bytes + gzip_stream,
            gzip_stream=gzip_stream,
            fdt_bytes=fdt_bytes,
            validate_pack=False,
        )
        errors = integrate.validate_boot_manifest(bad_manifest, bad_image)
        self.assertTrue(
            any("gzip stream is invalid" in err for err in errors), errors
        )

        # Junk between gzip stream and FDT must fail too.
        bad_section = gzip_stream + b"JUNK" + fdt_bytes
        with self.assertRaises(integrate.BOOTIMG.BootPackError):
            integrate.BOOTIMG.validate_boot_image(
                integrate.BOOTIMG.pack_boot_image(
                    kernel=bad_section,
                    ramdisk=integrate.DEVICE_RAMDISK,
                    header_version=0,
                    base=0,
                    kernel_offset=0x8000,
                    ramdisk_offset=0x0,
                    tags_offset=0x100,
                    page_size=4096,
                    name="raphael",
                    cmdline=manifest["image"]["cmdline"],
                    extra_cmdline="",
                    max_size=0x8000000,
                )
            )
        bad_manifest, bad_image = self._repack_with_kernel_section(
            manifest,
            kernel_section=bad_section,
            gzip_stream=gzip_stream,
            fdt_bytes=fdt_bytes,
            validate_pack=False,
        )
        errors = integrate.validate_boot_manifest(bad_manifest, bad_image)
        self.assertNotEqual(errors, [])

        # The gzip stream must not have swallowed the FDT into its payload.
        bad_manifest, bad_image = self._repack_with_kernel_section(
            manifest,
            kernel_section=gzip_stream + fdt_bytes,
            gzip_stream=gzip_stream,
            fdt_bytes=fdt_bytes,
        )
        bad_manifest["device_image"]["size"] = len(flat) + len(fdt_bytes)
        bad_manifest["device_image"]["sha256"] = _sha256(flat + fdt_bytes)
        errors = integrate.validate_boot_manifest(bad_manifest, bad_image)
        self.assertNotEqual(errors, [])

    def test_raphael_fdt_overlay_generation_and_manifest_checks(self) -> None:
        base0 = synthetic_base_fdt()
        base1 = synthetic_base_fdt(
            model="Qualcomm Technologies, Inc. SM8150 v1 SoC",
            msm_id=(0x153, 0x10000),
        )
        overlay = synthetic_overlay_fdt()
        unrelated = synthetic_overlay_fdt(model="OTHER", board_id=(0x29, 0x0))
        stock_bytes = synthetic_stock_boot([base1, base0])
        dtbo_bytes = synthetic_dtbo([unrelated, overlay])
        stock_path = self.inputs / "stock_boot.img"
        dtbo_path = self.inputs / "dtbo.img"
        stock_path.write_bytes(stock_bytes)
        dtbo_path.write_bytes(dtbo_bytes)

        out1 = self.root / "artifacts" / "fdt-overlay-out1"
        out2 = self.root / "artifacts" / "fdt-overlay-out2"
        cp1 = self._build(out1, stock_boot=stock_path, dtbo=dtbo_path)
        self.assertEqual(cp1.returncode, 0, msg=cp1.stderr)
        cp2 = self._build(out2, stock_boot=stock_path, dtbo=dtbo_path)
        self.assertEqual(cp2.returncode, 0, msg=cp2.stderr)
        image_name = "boot-raphael-daily-device-0.1.0.img"
        image_bytes = (out1 / image_name).read_bytes()
        manifest_bytes = (out1 / "boot-manifest.json").read_bytes()
        self.assertEqual(image_bytes, (out2 / image_name).read_bytes())
        self.assertEqual(
            manifest_bytes, (out2 / "boot-manifest.json").read_bytes()
        )
        self.assertNotIn(str(self.root), manifest_bytes.decode("utf-8"))
        self.assertNotIn(str(ROOT), manifest_bytes.decode("utf-8"))
        manifest = json.loads(manifest_bytes.decode("utf-8"))
        self.assertEqual(
            integrate.validate_boot_manifest(
                manifest, image_bytes, root=self.root
            ),
            [],
        )
        self.assertEqual(
            integrate.validate_boot_manifest(manifest, image_bytes), []
        )
        device_image = manifest["device_image"]
        fdt = device_image["fdt"]
        self.assertEqual(fdt["source"], "stock-boot+dtbo-overlay")
        expected = integrate.DEVICE_FDT.parse_board_fdt_identity(
            tomllib.loads(
                (ROOT / "boards" / "raphael" / "board.toml").read_text(
                    encoding="utf-8"
                )
            )
        )
        self.assertEqual(
            fdt["identity"], expected.as_manifest(require_msm=True)
        )
        provenance = fdt["provenance"]
        self.assertEqual(
            provenance["rule"],
            "libfdt-overlay-apply-v1+root-metadata",
        )
        self.assertEqual(provenance["stock_boot"]["base_fdt_index"], 1)
        self.assertEqual(
            provenance["stock_boot"]["base_fdt_sha256"], _sha256(base0)
        )
        self.assertEqual(provenance["dtbo"]["entry_count"], 2)
        self.assertEqual(provenance["overlay"]["index"], 1)
        self.assertEqual(
            provenance["overlay"]["sha256"], _sha256(overlay)
        )
        parsed_image = integrate.BOOTIMG.validate_boot_image(
            image_bytes, max_size=0x8000000
        )
        gzip_stream, appended_fdt = integrate.BOOTIMG.split_gzip_stream(
            parsed_image.kernel
        )
        generated = integrate.DEVICE_FDT.generate_from_stock(
            stock_bytes, dtbo_bytes, expected
        )
        self.assertEqual(appended_fdt, generated.data)
        self.assertEqual(fdt["size"], len(generated.data))
        self.assertEqual(fdt["sha256"], _sha256(generated.data))
        self.assertEqual(
            fdt["header"],
            integrate.DEVICE_FDT.describe_fdt_data(generated.data)["header"],
        )
        self.assertEqual(fdt["offset"], len(gzip_stream))

        def must_reject(
            label: str, mutate, *, root: Path | None = self.root
        ) -> None:
            bad = copy.deepcopy(manifest)
            mutate(bad)
            errors = integrate.validate_boot_manifest(
                bad, image_bytes, root=root
            )
            self.assertNotEqual(errors, [], msg=f"tamper not rejected: {label}")

        def set_path(obj, path, value) -> None:
            target = obj
            for key in path[:-1]:
                target = target[key]
            target[path[-1]] = value

        def drop_path(obj, path) -> None:
            target = obj
            for key in path[:-1]:
                target = target[key]
            target.pop(path[-1], None)

        tamper_paths = (
            ("fdt identity model", ("device_image", "fdt", "identity", "model"), "SM8150"),
            ("fdt identity board-id", ("device_image", "fdt", "identity", "board_id"), ["0x29", "0x0"]),
            ("fdt identity msm-id", ("device_image", "fdt", "identity", "msm_id"), ["0x153", "0x10000"]),
            ("fdt identity compatible", ("device_image", "fdt", "identity", "compatible"), ["qcom,other"]),
            ("fdt header totalsize", ("device_image", "fdt", "header", "totalsize"), fdt["header"]["totalsize"] + 1),
            ("fdt header version", ("device_image", "fdt", "header", "version"), 16),
            ("fdt summary nodes", ("device_image", "fdt", "summary", "nodes"), fdt["summary"]["nodes"] + 1),
            ("fdt summary properties", ("device_image", "fdt", "summary", "properties"), fdt["summary"]["properties"] + 1),
            ("fdt summary root_children", ("device_image", "fdt", "summary", "root_children"), 0),
            ("provenance rule", ("device_image", "fdt", "provenance", "rule"), "other"),
            (
                "provenance base index",
                ("device_image", "fdt", "provenance", "stock_boot", "base_fdt_index"),
                0,
            ),
            (
                "provenance stock sha",
                ("device_image", "fdt", "provenance", "stock_boot", "sha256"),
                "0" * 64,
            ),
            (
                "provenance base identity msm",
                (
                    "device_image",
                    "fdt",
                    "provenance",
                    "stock_boot",
                    "base_fdt_identity",
                    "msm_id",
                ),
                ["0x153", "0x10000"],
            ),
            (
                "provenance dtbo count",
                ("device_image", "fdt", "provenance", "dtbo", "entry_count"),
                1,
            ),
            (
                "provenance dtbo total",
                ("device_image", "fdt", "provenance", "dtbo", "total_size"),
                1,
            ),
            (
                "provenance overlay index",
                ("device_image", "fdt", "provenance", "overlay", "index"),
                2,
            ),
            (
                "provenance overlay identity board-id",
                (
                    "device_image",
                    "fdt",
                    "provenance",
                    "overlay",
                    "identity",
                    "board_id",
                ),
                ["0x29", "0x0"],
            ),
            (
                "provenance overlay identity msm",
                (
                    "device_image",
                    "fdt",
                    "provenance",
                    "overlay",
                    "identity",
                    "msm_id",
                ),
                ["0x153", "0x10000"],
            ),
            (
                "provenance overlay sha",
                ("device_image", "fdt", "provenance", "overlay", "sha256"),
                "0" * 64,
            ),
        )
        for label, path, value in tamper_paths:
            with self.subTest(mutation=label):
                must_reject(label, lambda bad, p=path, v=value: set_path(bad, p, v))

        must_reject(
            "fdt source unknown",
            lambda bad: set_path(
                bad, ("device_image", "fdt", "source"), "unknown-source"
            ),
        )
        must_reject(
            "fdt source stock missing provenance",
            lambda bad: drop_path(bad, ("device_image", "fdt", "provenance")),
        )
        must_reject(
            "fdt provenance digest tamper",
            lambda bad: set_path(
                bad, ("device_image", "fdt", "provenance_sha256"), "0" * 64
            ),
        )
        must_reject(
            "fdt extra provenance field",
            lambda bad: set_path(
                bad, ("device_image", "fdt", "provenance", "extra"), 1
            ),
        )
        must_reject(
            "fdt extra identity field",
            lambda bad: set_path(
                bad, ("device_image", "fdt", "identity", "extra"), "x"
            ),
        )
        must_reject(
            "fdt source explicit with provenance",
            lambda bad: set_path(
                bad, ("device_image", "fdt", "source"), "explicit-file"
            ),
        )
        must_reject(
            "old manifest missing FDT schema fields",
            lambda bad: [
                drop_path(bad, ("device_image", "fdt", key))
                for key in (
                    "identity",
                    "header",
                    "summary",
                    "provenance",
                    "provenance_sha256",
                )
            ],
        )
        # Old generic base FDT appended + consistently updated explicit-file
        # manifest metadata must be rejected against board.toml identity.
        generic_fdt = synthetic_base_fdt()
        generic_desc = integrate.DEVICE_FDT.describe_fdt_data(generic_fdt)
        bad_manifest, bad_image = self._repack_with_kernel_section(
            manifest,
            kernel_section=gzip_stream + generic_fdt,
            gzip_stream=gzip_stream,
            fdt_bytes=generic_fdt,
            fdt_meta={
                "source": "explicit-file",
                "offset": len(gzip_stream),
                "size": len(generic_fdt),
                "sha256": _sha256(generic_fdt),
                "magic": "0xd00dfeed",
                "identity": generic_desc["identity"],
                "header": generic_desc["header"],
                "summary": generic_desc["summary"],
            },
        )
        errors = integrate.validate_boot_manifest(
            bad_manifest, bad_image, root=self.root
        )
        self.assertTrue(
            any("FDT identity" in err for err in errors), errors
        )

        # Legacy stock base FDT #0 (generic board-id 0) via --fdt must fail.
        generic_path = self.inputs / "legacy-base.dtb"
        generic_path.write_bytes(generic_fdt)
        out_bad = self.root / "artifacts" / "legacy-fdt-explicit"
        cp = self._build(out_bad, fdt=generic_path)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("FDT validation failed", cp.stderr)
        self.assertFalse(out_bad.exists())

        # Input contract failures.
        out_pair = self.root / "artifacts" / "stock-without-dtbo"
        cp = self._build(out_pair, stock_boot=stock_path)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("must be provided together", cp.stderr)
        self.assertFalse(out_pair.exists())
        out_pair2 = self.root / "artifacts" / "dtbo-without-stock"
        cp = self._build(out_pair2, dtbo=dtbo_path)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("must be provided together", cp.stderr)
        self.assertFalse(out_pair2.exists())
        out_both = self.root / "artifacts" / "both-fdt-sources"
        cp = self._build(
            out_both,
            stock_boot=stock_path,
            dtbo=dtbo_path,
            extra=["--fdt", str(self.paths["fdt"])],
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("not both", cp.stderr)
        self.assertFalse(out_both.exists())

        tracked_stock = self.root / "boards" / "raphael" / "stock.img"
        tracked_stock.write_bytes(stock_bytes)
        out_tracked = self.root / "artifacts" / "tracked-stock"
        cp = self._build(out_tracked, stock_boot=tracked_stock, dtbo=dtbo_path)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("tracked repository path", cp.stderr)
        self.assertFalse(out_tracked.exists())

        bad_dtbo_path = self.inputs / "bad-dtbo.img"
        bad_dtbo_path.write_bytes(b"BAD!" + dtbo_bytes[4:])
        out_bad_dtbo = self.root / "artifacts" / "bad-dtbo"
        cp = self._build(out_bad_dtbo, stock_boot=stock_path, dtbo=bad_dtbo_path)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("bad DTBO magic", cp.stderr)
        self.assertFalse(out_bad_dtbo.exists())

        wrong_base_stock = self.inputs / "wrong-base-stock.img"
        wrong_base_stock.write_bytes(synthetic_stock_boot([base1]))
        out_wrong_base = self.root / "artifacts" / "wrong-base-stock"
        cp = self._build(
            out_wrong_base, stock_boot=wrong_base_stock, dtbo=dtbo_path
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("no base FDT matching", cp.stderr)
        self.assertFalse(out_wrong_base.exists())

        only_unrelated = self.inputs / "unrelated.dtbo"
        only_unrelated.write_bytes(synthetic_dtbo([unrelated]))
        out_no_overlay = self.root / "artifacts" / "no-raphael-overlay"
        cp = self._build(
            out_no_overlay, stock_boot=stock_path, dtbo=only_unrelated
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("no RAPHAEL overlay", cp.stderr)
        self.assertFalse(out_no_overlay.exists())

        # Host target rejects the device-only stock-boot/dtbo flags.
        cp = subprocess.run(
            [
                sys.executable,
                str(BUILD),
                "boot",
                "--target",
                "host",
                "--root",
                str(self.root),
                "--profile",
                "daily",
                "--stock-boot",
                str(stock_path),
                "--dtbo",
                str(dtbo_path),
                "--git-commit",
                "a" * 40,
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("device-only options require --target device", cp.stderr)

    def test_repository_config_with_synthetic_inputs_builds(self) -> None:
        board = tomllib.loads(
            (ROOT / "boards/raphael/board.toml").read_text(encoding="utf-8")
        )
        adt_cfg = board["adt"]
        adt = synthetic_adt(
            model=adt_cfg["model"],
            target_type=adt_cfg["target_type"],
            target_sub_type=adt_cfg["target_sub_type"],
            compatible=tuple(adt_cfg["compatible"]),
            product_name=adt_cfg["product_name"],
            crypto_hash_method=adt_cfg["crypto_hash_method"],
        )
        kernel_path = self.inputs / "repo-kernel.macho"
        adt_path = self.inputs / "repo.adt"
        kernel_path.write_bytes(self.kernel_bytes)
        adt_path.write_bytes(adt)
        chain_dir = self.root / "artifacts" / "repo-chain"
        cp = self.build_chain(chain_dir, use_fixture_config=False)
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        out = self.root / "artifacts" / "repo-device-out"
        cp = self.build_device_image(
            out,
            root=ROOT,
            kernel=kernel_path,
            adt=adt_path,
            chain_bin=chain_dir / "raphael_device_chain.bin",
            chain_meta=chain_dir / "raphael_device_chain.json",
            git_commit="b" * 40,
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        manifest = json.loads(
            (out / "boot-manifest.json").read_text(encoding="utf-8")
        )
        image_bytes = (out / manifest["image"]["file"]).read_bytes()
        self.assertEqual(integrate.validate_boot_manifest(manifest, image_bytes), [])
        self.assertEqual(manifest["profile"], "daily")
        self.assertEqual(
            manifest["board"]["sha256"],
            _sha256((ROOT / "boards/raphael/board.toml").read_bytes()),
        )
        self.assertEqual(manifest["bootargs"], [])
        self.assertEqual(manifest["image"]["cmdline"], "")
        self.assertIn(
            "common/hello",
            [entry["path"] for entry in manifest["enabled_modules"]],
        )
        self.assertEqual(
            manifest["device_image"]["layout"]["xnu"]["phys_base"],
            "0x80000000",
        )

    def test_device_target_failure_paths(self) -> None:
        # Missing required explicit parameters.
        args = [
            sys.executable,
            str(BUILD),
            "boot",
            "--target",
            "device",
            "--root",
            str(self.root),
            "--profile",
            "daily",
            "--kernel",
            str(self.paths["kernel"]),
            "--adt",
            str(self.paths["adt"]),
            "--boot-chain",
            str(self.chain_bin),
            "--boot-chain-meta",
            str(self.chain_meta),
            "--image-base",
            hex(IMAGE_BASE),
            "--output",
            str(self.root / "artifacts" / "missing-virt"),
            "--git-commit",
            "a" * 40,
        ]
        cp = subprocess.run(args, capture_output=True, text=True)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("device target requires --xnu-virt-base", cp.stderr)
        self.assertFalse((self.root / "artifacts" / "missing-virt").exists())

        # Missing explicit --fdt with all other explicit params present.
        out = self.root / "artifacts" / "missing-fdt"
        cp = subprocess.run(
            [
                sys.executable,
                str(BUILD),
                "boot",
                "--target",
                "device",
                "--root",
                str(self.root),
                "--profile",
                "daily",
                "--kernel",
                str(self.paths["kernel"]),
                "--adt",
                str(self.paths["adt"]),
                "--boot-chain",
                str(self.chain_bin),
                "--boot-chain-meta",
                str(self.chain_meta),
                "--image-base",
                hex(IMAGE_BASE),
                "--xnu-virt-base",
                hex(self.xnu_virt_base),
                "--xnu-top-of-kernel-data",
                hex(self.xnu_top_of_kernel_data),
                "--xnu-entry-offset",
                hex(self.xnu_entry_offset),
                "--output",
                str(out),
                "--git-commit",
                "a" * 40,
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("device target requires --fdt", cp.stderr)
        self.assertFalse(out.exists())

        # Invalid FDT content, missing file and tracked FDT path fail before
        # writing output.
        bad_fdt = self.inputs / "bad-magic.dtb"
        bad_fdt.write_bytes(b"BAD!" + self.fdt_bytes[4:])
        out = self.root / "artifacts" / "bad-fdt"
        cp = self._build(out, fdt=bad_fdt)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("FDT validation failed", cp.stderr)
        self.assertFalse(out.exists())

        truncated_fdt = self.inputs / "truncated.dtb"
        truncated_fdt.write_bytes(self.fdt_bytes[:-1])
        out = self.root / "artifacts" / "truncated-fdt"
        cp = self._build(out, fdt=truncated_fdt)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("FDT validation failed", cp.stderr)
        self.assertFalse(out.exists())

        out = self.root / "artifacts" / "missing-fdt-file"
        cp = self._build(out, fdt=self.inputs / "missing.dtb")
        self.assertEqual(cp.returncode, 1)
        self.assertIn("missing input fdt", cp.stderr)
        self.assertFalse(out.exists())

        tracked_fdt = self.root / "boards" / "raphael" / "tracked.dtb"
        tracked_fdt.write_bytes(self.fdt_bytes)
        out = self.root / "artifacts" / "tracked-fdt"
        cp = self._build(out, fdt=tracked_fdt)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("must not be inside a tracked repository path", cp.stderr)
        self.assertFalse(out.exists())

        cp = subprocess.run(
            [
                sys.executable,
                str(BUILD),
                "boot",
                "--target",
                "host",
                "--root",
                str(self.root),
                "--profile",
                "daily",
                "--fdt",
                str(self.paths["fdt"]),
                "--git-commit",
                "a" * 40,
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("device-only options require --target device", cp.stderr)

        out = self.root / "artifacts" / "stage0-conflict"
        cp = self._build(out, extra=["--stage0", str(self.paths["kernel"])])
        self.assertEqual(cp.returncode, 1)
        self.assertIn("not used by --target device", cp.stderr)
        self.assertFalse(out.exists())

        out = self.root / "artifacts" / "host-device-opt"
        cp = subprocess.run(
            [
                sys.executable,
                str(BUILD),
                "boot",
                "--target",
                "host",
                "--root",
                str(self.root),
                "--profile",
                "daily",
                "--image-base",
                hex(IMAGE_BASE),
                "--git-commit",
                "a" * 40,
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("device-only options require --target device", cp.stderr)

        out = self.root / "artifacts" / "bad-base"
        cp = self._build(
            out, overrides={"--image-base": hex(IMAGE_BASE + 1)}
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("image_load_base does not match --image-base", cp.stderr)
        self.assertFalse(out.exists())

        out = self.root / "artifacts" / "bad-profile"
        cp = self._build(out, profile="ghost")
        self.assertEqual(cp.returncode, 1)
        self.assertIn("unknown profile", cp.stderr)
        self.assertFalse(out.exists())

        bad_adt = self.inputs / "bad.adt"
        bad_adt.write_bytes(b"not-an-adt")
        out = self.root / "artifacts" / "bad-adt"
        cp = self._build(out, adt=bad_adt)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("ADT validation failed", cp.stderr)
        self.assertFalse(out.exists())

        bad_kernel = self.inputs / "bad-kernel.macho"
        bad_kernel.write_bytes(b"RAW-KERNEL-TEXT-NOT-MACH-O")
        out = self.root / "artifacts" / "bad-kernel"
        cp = self._build(out, kernel=bad_kernel)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("kernel Mach-O invalid", cp.stderr)
        self.assertFalse(out.exists())

        out = self.root / "artifacts" / "bad-entry-offset"
        cp = self._build(
            out, overrides={"--xnu-entry-offset": hex(0x200)}
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn(
            "--xnu-entry-offset does not match kernel Mach-O entry offset",
            cp.stderr,
        )
        self.assertFalse(out.exists())

        out = self.root / "artifacts" / "bad-virt-base"
        cp = self._build(
            out, overrides={"--xnu-virt-base": "0xfffffe0006f47000"}
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("xnu_virt_base + (kernel_base - phys_base)", cp.stderr)
        self.assertFalse(out.exists())

        out = self.root / "artifacts" / "bad-top"
        bad_top = (self.plan.handoff_end - 1) & ~(
            layout.XNU_ARM64_PAGE_SIZE - 1
        )
        cp = self._build(
            out,
            overrides={
                "--xnu-top-of-kernel-data": hex(bad_top)
            },
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn(
            "xnu_top_of_kernel_data must be >= the end of the device image",
            cp.stderr,
        )
        self.assertFalse(out.exists())

        # Metadata tampering: chain byte, image base, board/config hashes.
        tampered_chain = self.root / "artifacts" / "tampered-chain.bin"
        chain_bytes = bytearray(self.chain_bin.read_bytes())
        chain_bytes[-1] ^= 0xFF
        tampered_chain.write_bytes(bytes(chain_bytes))
        out = self.root / "artifacts" / "tampered-chain-out"
        cp = self._build(out, chain_bin=tampered_chain)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("does not match metadata hash", cp.stderr)
        self.assertFalse(out.exists())

        meta = json.loads(self.chain_meta.read_text(encoding="utf-8"))
        for label, mutate, expected in (
            (
                "image base",
                lambda m: m.__setitem__("image_load_base", hex(IMAGE_BASE + 0x200000)),
                "image_load_base does not match",
            ),
            (
                "board hash",
                lambda m: m["board"].__setitem__("sha256", "0" * 64),
                "board hash mismatch",
            ),
            (
                "config hash",
                lambda m: m["config"].__setitem__(
                    "darwin_config_sha256", "0" * 64
                ),
                "config hashes do not match",
            ),
            (
                "arm64 facts",
                lambda m: m["arm64_header"].__setitem__("flags", "0x0"),
                "arm64 facts mismatch",
            ),
            (
                "symbol offset",
                lambda m: m["symbols"].__setitem__("entry_offset", "0xa2"),
                "boot chain arm64 header does not match",
            ),
        ):
            with self.subTest(metadata=label):
                bad_meta = copy.deepcopy(meta)
                mutate(bad_meta)
                meta_path = self.root / "artifacts" / f"meta-{label.replace(' ', '-')}.json"
                meta_path.write_text(
                    json.dumps(bad_meta, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8",
                )
                out = self.root / "artifacts" / f"meta-out-{label.replace(' ', '-')}"
                cp = self._build(out, chain_meta=meta_path)
                self.assertEqual(cp.returncode, 1)
                self.assertIn(expected, cp.stderr)
                self.assertFalse(out.exists())

        # Missing input and oversize boot partition.
        out = self.root / "artifacts" / "missing-chain"
        cp = self._build(out, chain_bin=self.root / "inputs" / "missing.bin")
        self.assertEqual(cp.returncode, 1)
        self.assertIn("missing input boot_chain", cp.stderr)

        board = self.root / "boards/raphael/board.toml"
        original = board.read_text(encoding="utf-8")
        board.write_text(
            original.replace(
                'boot_size_bytes = "0x8000000"',
                'boot_size_bytes = "0x1000"',
            ),
            encoding="utf-8",
        )
        small_chain_dir = self.root / "artifacts" / "small-board-chain"
        chain_cp = self.build_chain(small_chain_dir)
        self.assertEqual(chain_cp.returncode, 0, msg=chain_cp.stderr)
        out = self.root / "artifacts" / "oversize"
        cp = self._build(
            out,
            chain_bin=small_chain_dir / "raphael_device_chain.bin",
            chain_meta=small_chain_dir / "raphael_device_chain.json",
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("exceeds max size", cp.stderr)
        self.assertFalse(out.exists())
        board.write_text(original, encoding="utf-8")


CHAINED_FIXTURE_TEXT_VMADDR = 0x0000010000000000
CHAINED_FIXTURE_DATA_CONST_FILEOFF = 0x5000
CHAINED_FIXTURE_DATA_FILEOFF = 0xC000
CHAINED_FIXTURE_DATAOFF = 0xF000
# Flattened SHA-256 of synthetic_macho() from pre-change macho.py (T-M1-27).
SYNTHETIC_MACHO_FLATTENED_SHA256 = (
    "8db2402f92af7b8051fb9ca7e80a58a3b20f1b71cdd7f36c548361ba430b9a38"
)


def _enc_chain_rebase(target: int, next_step: int, *, auth: bool = False) -> int:
    word = ((1 << 63) if auth else 0) | (next_step << 51) | target
    if auth:
        word |= 0x5A << 32  # non-zero diversity bits: decoder uses target:32 only
    return word


def synthetic_chained_macho(*, with_fixups_cmd: bool = True) -> tuple[bytes, dict]:
    """Build multi-segment kernel Mach-O with ARM64E_KERNEL (7) rebase chains.

    Segments (LC order): __TEXT (idx 0), __DATA_CONST (idx 1, 4 pages), __DATA
    (idx 2, 2 pages).  File offsets differ from VM offsets so applying fixups to
    raw file offsets instead of flattened VM offsets cannot pass.  seg_info_offset
    entries are relative to dyld_chained_starts_in_image start (nonzero
    starts_offset and padded gap between segment structs verify the base).
    """
    text_vm = CHAINED_FIXTURE_TEXT_VMADDR
    dc_fo = CHAINED_FIXTURE_DATA_CONST_FILEOFF
    data_fo = CHAINED_FIXTURE_DATA_FILEOFF
    dataoff = CHAINED_FIXTURE_DATAOFF
    image = bytearray(0x10000)

    for i in range(0x4000):
        image[dc_fo + i] = (i * 7 + 0x11) & 0xFF
    for i in range(0x2000):
        image[data_fo + i] = (i * 5 + 0x23) & 0xFF
    struct.pack_into("<I", image, 0x100, 0xD503201F)  # nop at LC_MAIN entry

    def dc_pack(offset: int, value: int) -> None:
        struct.pack_into("<Q", image, dc_fo + offset, value)

    def data_pack(offset: int, value: int) -> None:
        struct.pack_into("<Q", image, data_fo + offset, value)

    # __DATA_CONST page 0 (page_start = 0x20, byte offset not index):
    # chain slots at 0x20 -> +4 (next=1) -> 0x24 -> +8 (next=2) -> 0x2C
    # -> +20 (next=5) -> 0x40 (next=0).  Because slot 0's 8-byte store writes
    # high 32 bits of (text_vm + 0x4600) == 0x100 into bytes 0x24..0x27, slot at
    # 0x24 decodes target 0x100 (in __TEXT) and its next=2 comes from bytes at
    # 0x28..0x2B (outside slot 0's store).  Decoy at 0x20*4 = 0x80 is a valid
    # chain word that must NOT be visited (catches page_start*4 mutation cleanly).
    dc_pack(0x2C, _enc_chain_rebase(0x4700, 5))
    dc_pack(0x40, _enc_chain_rebase(0x4800, 0))
    struct.pack_into("<I", image, dc_fo + 0x28, (2 << 51) >> 32)
    dc_pack(0x20, _enc_chain_rebase(0x4600, 1))
    dc_pack(0x80, _enc_chain_rebase(0x4A00, 0))

    # __DATA_CONST page 1 (page_start 0xFFFF) has no chain; left pattern-filled.

    # __DATA_CONST page 2 (page_start = 0x200): synthetic topology_info at page
    # offset 0x1EC so .cpus at struct +0x14 lands at 0x200.  .cpus next=2 -> 0x208
    # auth=1 chain tail (next=0, target low 32 = 0x8320).  Decoy at 0x200*4=0x800.
    dc_pack(0x2200, _enc_chain_rebase(0x8120, 2))
    dc_pack(0x2208, _enc_chain_rebase(0x8320, 0, auth=True))
    dc_pack(0x2800, _enc_chain_rebase(0x4B00, 0))

    # __DATA_CONST page 3 (page_start = 0x100): bits 43..50 set on auth=0 link
    # (outside 43-bit target mask, inside non-next field) plus decoy at 0x100*4.
    dc_pack(0x3100, _enc_chain_rebase(0x8400, 2) | (0x15 << 43))
    dc_pack(0x3108, _enc_chain_rebase(0x8500, 0))
    dc_pack(0x3400, _enc_chain_rebase(0x4C00, 0))

    # __DATA page 0 (page_start = 0x18): next=3 (12-byte step) then next=0.
    data_pack(0x18, _enc_chain_rebase(0x4900, 3))
    data_pack(0x24, _enc_chain_rebase(0x8700, 0))

    # dyld_chained_fixups_header + starts_in_image (at payload + 32).
    starts_offset = 32
    sio1 = 4 + 4 * 3  # 16: seg_info_offset array ends here
    sio2 = 48  # aligned gap after 30-byte segment 1 struct (16+30=46)
    payload = bytearray(128)
    struct.pack_into("<7I", payload, 0, 0, starts_offset, 0, 0, 0, 1, 0)
    struct.pack_into("<I3I", payload, starts_offset, 3, 0, sio1, sio2)
    seg1_rel = starts_offset + sio1
    seg2_rel = starts_offset + sio2
    struct.pack_into("<IHHQIH4H", payload, seg1_rel, 30, 0x1000, 7, 0x4000, 0, 4, 0x20, 0xFFFF, 0x200, 0x100)
    struct.pack_into("<IHHQIH2H", payload, seg2_rel, 26, 0x1000, 7, 0x8000, 0, 2, 0x18, 0xFFFF)
    image[dataoff:dataoff + len(payload)] = payload

    segments = [
        ("__TEXT", text_vm, 0x1000, 0x0, 0x1000, 5, 5),
        ("__DATA_CONST", text_vm + 0x4000, 0x4000, dc_fo, 0x4000, 3, 3),
        ("__DATA", text_vm + 0x8000, 0x2000, data_fo, 0x2000, 3, 3),
    ]
    commands = bytearray()
    for name, vmaddr, vmsize, fileoff, filesize, initprot, maxprot in segments:
        raw_name = name.encode("ascii").ljust(16, b"\0")
        commands += struct.pack(
            "<II16sQQQQIIII",
            0x19, 72, raw_name, vmaddr, vmsize, fileoff, filesize,
            maxprot, initprot, 0, 0,
        )
    commands += struct.pack("<IIQQ", 0x80000028, 24, 0x100, 0)  # LC_MAIN
    fx_cmd_offset = 32 + len(commands)
    if with_fixups_cmd:
        commands += struct.pack("<IIII", 0x80000034, 16, dataoff, len(payload))
    struct.pack_into(
        "<8I", image, 0, 0xFEEDFACF, 0x0100000C, 2, 2,
        (3 + 1 + (1 if with_fixups_cmd else 0)), len(commands), 0, 0,
    )
    image[32:32 + len(commands)] = commands

    meta = {
        "text_vm": text_vm,
        "dataoff": dataoff,
        "datasize": len(payload),
        "fx_cmd_offset": fx_cmd_offset if with_fixups_cmd else 0,
        "starts_raw": dataoff + starts_offset,
        "seg1_struct_raw": dataoff + seg1_rel,
        "seg2_struct_raw": dataoff + seg2_rel,
        "seg1_sio_raw": dataoff + starts_offset + 4 + 4,
        "dc_fo": dc_fo,
        "data_fo": data_fo,
    }
    return bytes(image), meta


_MACHO_REBASE_MUTATION_RUNNER = r"""
import importlib.machinery
import importlib.util
from pathlib import Path
import sys
import unittest

root, mut_path = sys.argv[1], sys.argv[2]
sys.path.insert(0, root)
test_loader = importlib.machinery.SourceFileLoader(
    "mut_target_test_boot_device", str(Path(root) / "tests" / "test_boot_device.py")
)
test_spec = importlib.util.spec_from_loader(test_loader.name, test_loader)
tbd = importlib.util.module_from_spec(test_spec)
sys.modules[test_loader.name] = tbd
test_loader.exec_module(tbd)

loader = importlib.machinery.SourceFileLoader("raphael_device_macho_mut", mut_path)
spec = importlib.util.spec_from_loader(loader.name, loader)
module = importlib.util.module_from_spec(spec)
sys.modules[loader.name] = module
loader.exec_module(module)

tbd.MachOChainedRebaseTest.macho_module = module
suite = unittest.TestSuite(tbd.MachOChainedRebaseTest(name) for name in sys.argv[3:])
result = unittest.TextTestRunner(verbosity=2).run(suite)
sys.exit(0 if result.wasSuccessful() else 1)
"""


class MachOChainedRebaseTest(unittest.TestCase):
    macho_module = layout.MACHO

    def _parse(self, raw: bytes):
        return self.macho_module.parse_kernel_image(raw)

    def test_rebase_chain_steps_and_non_chain_neighbors(self) -> None:
        raw, meta = synthetic_chained_macho()
        text_vm = meta["text_vm"]
        image = self._parse(raw)
        flat = image.flattened
        self.assertEqual(image.text_vmaddr, text_vm)
        self.assertEqual(image.flattened_size, 0xA000)

        # Page 0 chain: steps 1, 2, 5 and terminal 0.
        expected_slots = {
            0x4020: text_vm + 0x4600,
            0x4024: text_vm + 0x100,  # low 32 from slot 0 high dword (0x100)
            0x402C: text_vm + 0x4700,
            0x4040: text_vm + 0x4800,
        }
        for off, expected in expected_slots.items():
            self.assertEqual(
                struct.unpack_from("<Q", flat, off)[0],
                expected,
                f"slot 0x{off:x}",
            )

        # Non-chain slots (before, between, after chain links and decoy) keep
        # exact original file bytes.
        for start, length in (
            (0x4000, 0x20),
            (0x4034, 0x0C),
            (0x4048, 0x38),  # up to 0x4080 decoy
            (0x4080, 8),     # decoy at 0x20*4 is never on the chain
        ):
            self.assertEqual(
                flat[start:start + length],
                raw[meta["dc_fo"] + (start - 0x4000):meta["dc_fo"] + (start - 0x4000) + length],
                f"untouched range 0x{start:x}",
            )

        # __DATA segment chain (segment_offset 0x8000) with next=3 and cross-segment target.
        self.assertEqual(struct.unpack_from("<Q", flat, 0x8018)[0], text_vm + 0x4900)
        self.assertEqual(struct.unpack_from("<Q", flat, 0x8024)[0], text_vm + 0x8700)
        self.assertEqual(
            flat[0x8000:0x8018], raw[meta["data_fo"]:meta["data_fo"] + 0x18]
        )

    def test_rebase_multiple_pages_and_starts(self) -> None:
        raw, meta = synthetic_chained_macho()
        text_vm = meta["text_vm"]
        flat = self._parse(raw).flattened
        dc_fo = meta["dc_fo"]

        # __DATA_CONST page 1 has page_start 0xFFFF and must be byte-identical.
        self.assertEqual(
            flat[0x5000:0x6000], raw[dc_fo + 0x1000:dc_fo + 0x2000]
        )
        # __DATA page 1 also 0xFFFF.
        self.assertEqual(
            flat[0x9000:0xA000], raw[meta["data_fo"] + 0x1000:meta["data_fo"] + 0x2000]
        )

        # topology_info analogue: struct at page offset 0x1EC, .cpus at +0x14 = 0x200.
        cpus_slot = 0x4000 + 0x2000 + 0x1EC + 0x14
        self.assertEqual(cpus_slot, 0x6200)
        cpus_ptr = struct.unpack_from("<Q", flat, cpus_slot)[0]
        self.assertEqual(cpus_ptr, text_vm + 0x8120)
        data_seg = next(s for s in self._parse(raw).segments if s.name == "__DATA")
        self.assertLessEqual(data_seg.vmaddr, cpus_ptr)
        self.assertLess(cpus_ptr, data_seg.vmaddr + data_seg.vmsize)
        # Following auth=1 chain tail (next=0): low 32 target, high auth bits ignored.
        self.assertEqual(struct.unpack_from("<Q", flat, 0x6208)[0], text_vm + 0x8320)

        # Page 3 nonzero byte page_start 0x100 with 43-bit mask on auth=0 word.
        self.assertEqual(struct.unpack_from("<Q", flat, 0x7100)[0], text_vm + 0x8400)
        self.assertEqual(struct.unpack_from("<Q", flat, 0x7108)[0], text_vm + 0x8500)

        # Decoys at ps*4 offsets must remain untouched (byte offset != *4 index).
        for page_base, decoy_page_off in ((0x4000, 0x80), (0x6000, 0x800), (0x7000, 0x400)):
            off = page_base + decoy_page_off
            self.assertEqual(
                flat[off:off + 8], raw[dc_fo + (off - 0x4000):dc_fo + (off - 0x4000) + 8]
            )

        # Non-chain gap between .cpus struct fields and adjacent slots untouched.
        self.assertEqual(
            flat[0x6210:0x6300], raw[dc_fo + 0x2210:dc_fo + 0x2300]
        )

    def test_no_fixups_command_and_empty_chains_preserve_flatten_bytes(self) -> None:
        raw_plain = synthetic_macho()
        plain_flat = self._parse(raw_plain).flattened
        self.assertEqual(
            _sha256(plain_flat), SYNTHETIC_MACHO_FLATTENED_SHA256
        )

        def assemble_from_segments(src: bytes) -> bytes:
            expected = bytearray(0xA000)
            for vm_off, fileoff, filesize in (
                (0, 0, 0x1000),
                (0x4000, CHAINED_FIXTURE_DATA_CONST_FILEOFF, 0x4000),
                (0x8000, CHAINED_FIXTURE_DATA_FILEOFF, 0x2000),
            ):
                expected[vm_off:vm_off + filesize] = src[fileoff:fileoff + filesize]
            return bytes(expected)

        raw_no_cmd, _ = synthetic_chained_macho(with_fixups_cmd=False)
        no_cmd_flat = self._parse(raw_no_cmd).flattened
        self.assertEqual(no_cmd_flat, assemble_from_segments(raw_no_cmd))

        raw_empty, meta = synthetic_chained_macho(with_fixups_cmd=True)
        d = bytearray(raw_empty)
        seg1 = meta["seg1_struct_raw"] + 22
        for page in (0, 2, 3):
            struct.pack_into("<H", d, seg1 + 2 * page, 0xFFFF)
        seg2 = meta["seg2_struct_raw"] + 22
        struct.pack_into("<H", d, seg2, 0xFFFF)
        empty_img = self._parse(bytes(d))
        # All-0xFFFF chains modify zero bytes of the flattened image.
        self.assertEqual(empty_img.flattened, assemble_from_segments(bytes(d)))
        # Segment bodies outside the Mach-O header/load commands match no-LC build.
        self.assertEqual(
            empty_img.flattened[0x1000:], no_cmd_flat[0x1000:]
        )

    def test_chained_rebase_rejects_invalid_headers_and_segments(self) -> None:
        cases: dict[str, object] = {}

        def fx_version(d: bytearray, m: dict) -> None:
            struct.pack_into("<I", d, m["dataoff"], 1)

        def imports_nonzero(d: bytearray, m: dict) -> None:
            struct.pack_into("<I", d, m["dataoff"] + 16, 1)

        def pointer_format_wrong(d: bytearray, m: dict) -> None:
            struct.pack_into("<H", d, m["seg1_struct_raw"] + 6, 6)

        def multi_start(d: bytearray, m: dict) -> None:
            struct.pack_into("<H", d, m["seg1_struct_raw"] + 22, 0x8000)

        def data_range_oob(d: bytearray, m: dict) -> None:
            struct.pack_into("<I", d, m["fx_cmd_offset"] + 12, len(d))

        def dataoff_oob(d: bytearray, m: dict) -> None:
            struct.pack_into("<I", d, m["fx_cmd_offset"] + 8, len(d))

        def segment_offset_mismatch(d: bytearray, m: dict) -> None:
            struct.pack_into("<Q", d, m["seg1_struct_raw"] + 8, 0x5000)

        def segment_size_too_small(d: bytearray, m: dict) -> None:
            struct.pack_into("<I", d, m["seg1_struct_raw"], 21)

        def segment_struct_oob(d: bytearray, m: dict) -> None:
            struct.pack_into("<I", d, m["seg1_struct_raw"], 0x10000)

        def seg_count_too_large(d: bytearray, m: dict) -> None:
            struct.pack_into("<I", d, m["starts_raw"], 99)

        def sio_outside_payload(d: bytearray, m: dict) -> None:
            struct.pack_into("<I", d, m["seg1_sio_raw"], 0x10000)

        cases = {
            "fixups_version_nonzero": fx_version,
            "imports_count_nonzero": imports_nonzero,
            "pointer_format_not_7": pointer_format_wrong,
            "page_start_multi_start_flag": multi_start,
            "dataoff_plus_datasize_oob": data_range_oob,
            "dataoff_oob": dataoff_oob,
            "segment_offset_mismatch": segment_offset_mismatch,
            "segment_size_below_header": segment_size_too_small,
            "segment_struct_exceeds_datasize": segment_struct_oob,
            "seg_count_exceeds_lc_segments": seg_count_too_large,
            "seg_info_offset_outside_payload": sio_outside_payload,
        }
        for label, mutate in cases.items():
            with self.subTest(case=label):
                raw, meta = synthetic_chained_macho()
                d = bytearray(raw)
                mutate(d, meta)  # type: ignore[operator]
                with self.assertRaises(self.macho_module.MachOError):
                    self._parse(bytes(d))

    def test_chained_rebase_rejects_invalid_chain_links_and_targets(self) -> None:
        def bind_link(d: bytearray, m: dict) -> None:
            struct.pack_into("<Q", d, m["dc_fo"] + 0x20, (1 << 62) | _enc_chain_rebase(0x4600, 0))

        def entry_past_page_end(d: bytearray, m: dict) -> None:
            struct.pack_into("<H", d, m["seg1_struct_raw"] + 22 + 2 * 3, 0xFFC)

        def entry_unaligned(d: bytearray, m: dict) -> None:
            struct.pack_into("<H", d, m["seg1_struct_raw"] + 22 + 2 * 3, 0x21)

        def chain_step_leaves_page(d: bytearray, m: dict) -> None:
            struct.pack_into("<Q", d, m["dc_fo"] + 0x3100, _enc_chain_rebase(0x8400, 0x7FF))

        def non_terminating_chain_step_guard(d: bytearray, m: dict) -> None:
            for slot in range(0x100, 0x1000, 8):
                struct.pack_into("<Q", d, m["dc_fo"] + 0x3000 + slot, _enc_chain_rebase(0x8400, 2))

        def target_outside_mapped(d: bytearray, m: dict) -> None:
            struct.pack_into("<Q", d, m["dc_fo"] + 0x3100, _enc_chain_rebase(0x50000, 0))

        def target_in_unmapped_gap(d: bytearray, m: dict) -> None:
            struct.pack_into("<Q", d, m["dc_fo"] + 0x3100, _enc_chain_rebase(0x2000, 0))

        cases = {
            "bind_bit_set": bind_link,
            "page_start_slot_straddles_page_end": entry_past_page_end,
            "page_start_not_4byte_aligned": entry_unaligned,
            "chain_next_step_outside_page": chain_step_leaves_page,
            "non_terminating_chain_step_guard": non_terminating_chain_step_guard,
            "target_beyond_mapped_segments": target_outside_mapped,
            "target_in_unmapped_segment_gap": target_in_unmapped_gap,
        }
        for label, mutate in cases.items():
            with self.subTest(case=label):
                raw, meta = synthetic_chained_macho()
                d = bytearray(raw)
                mutate(d, meta)  # type: ignore[operator]
                with self.assertRaises(self.macho_module.MachOError):
                    self._parse(bytes(d))

    def test_rebase_source_mutations_fail(self) -> None:
        source = (ROOT / "boot" / "device" / "macho.py").read_text(encoding="utf-8")
        mutations = [
            (
                "page_start_times_4",
                "entry_vm = page_base + page_start",
                "entry_vm = page_base + page_start * 4",
                (
                    "test_rebase_multiple_pages_and_starts",
                    "test_rebase_chain_steps_and_non_chain_neighbors",
                ),
            ),
            (
                "stride_next_times_8",
                "entry_vm += next_step * 4",
                "entry_vm += next_step * 8",
                (
                    "test_rebase_chain_steps_and_non_chain_neighbors",
                    "test_rebase_multiple_pages_and_starts",
                ),
            ),
            (
                "write_target_without_text_base",
                'struct.pack_into("<Q", flattened, off, target_va)',
                'struct.pack_into("<Q", flattened, off, target)',
                (
                    "test_rebase_chain_steps_and_non_chain_neighbors",
                    "test_rebase_multiple_pages_and_starts",
                ),
            ),
        ]
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        with tempfile.TemporaryDirectory(prefix="macho-rebase-mut-") as tmp:
            for label, old, new, method_names in mutations:
                with self.subTest(mutation=label):
                    for name in method_names:
                        self.assertNotIn("mutation", name)
                    self.assertEqual(source.count(old), 1, label)
                    mutated = source.replace(old, new, 1)
                    path = Path(tmp) / f"macho_{label}.py"
                    # Must compile cleanly; syntax errors cannot count as caught bugs.
                    compile(mutated, str(path), "exec")
                    path.write_text(mutated, encoding="utf-8")
                    cp = subprocess.run(
                        [sys.executable, "-c", _MACHO_REBASE_MUTATION_RUNNER, str(ROOT), str(path), *method_names],
                        cwd=ROOT,
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=60,
                    )
                    combined = cp.stdout + cp.stderr
                    self.assertNotEqual(cp.returncode, 0, msg=f"{label} unexpectedly passed")
                    self.assertIn("Ran ", combined, msg=combined)
                    self.assertTrue(
                        "AssertionError" in combined or "FAIL" in combined,
                        msg=f"{label}: {combined[-2000:]}",
                    )


if __name__ == "__main__":
    unittest.main()
