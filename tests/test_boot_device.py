"""Host tests for T-M1-23 real-device boot layout and ABL entry integration.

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
    mutating caller output) via host tests and source mutations.
"""
from __future__ import annotations

import copy
import hashlib
import importlib.machinery
import importlib.util
import json
import os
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
XNU_VIRT_BASE = 0xFFFFFE0007000000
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
            image_base=IMAGE_BASE,
            entry_offset=0xA0,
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
        )
        raw = layout.pack_device_header(device_header)
        self.assertEqual(len(raw), 96)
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
            layout.parse_device_header(raw[:95])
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
        self.assertEqual(plan.adt_offset, layout.align_up(0x4000 + 0x100, 4096))
        self.assertEqual(plan.adt_base, IMAGE_BASE + plan.adt_offset)
        self.assertEqual(plan.adt_region_size, 0x1000)
        self.assertEqual(plan.kernel_base, plan.adt_base + 0x1000)
        self.assertEqual(plan.kernel_region_size, 0x2000)
        self.assertEqual(plan.image_size, plan.kernel_offset + 0x2000)
        self.assertEqual(plan.kernel_entry, plan.kernel_base + 0x100)
        self.assertEqual(plan.xnu_phys_base, PHYS_BASE)
        self.assertEqual(plan.stage1_entry, IMAGE_BASE + 0x200)
        self.assertEqual(
            [(r.kind, r.base, r.size) for r in plan.regions],
            [
                (layout.MEMORY_USABLE, PHYS_BASE, IMAGE_BASE - PHYS_BASE),
                (
                    layout.MEMORY_BOOTLOADER,
                    IMAGE_BASE,
                    plan.adt_base - IMAGE_BASE,
                ),
                (layout.MEMORY_ADT, plan.adt_base, 0x1000),
                (layout.MEMORY_KERNEL, plan.kernel_base, 0x2000),
                (
                    layout.MEMORY_USABLE,
                    plan.kernel_base + 0x2000,
                    PHYS_BASE + 0x10000000 - (plan.kernel_base + 0x2000),
                ),
            ],
        )
        layout.check_regions(plan.regions, 4096)

        bad_args = [
            ("chain_size zero", {"chain_size": 0}),
            ("chain_size > span", {"chain_size": 0x4001}),
            ("entry misaligned", {"entry_offset": 0xA2}),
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
            ("top below phys", {"xnu_top_of_kernel_data": PHYS_BASE - 0x1000}),
            (
                "top above window",
                {"xnu_top_of_kernel_data": PHYS_BASE + 0x10000000 + 0x1000},
            ),
            (
                "top misaligned",
                {"xnu_top_of_kernel_data": XNU_TOP_OF_KERNEL_DATA + 1},
            ),
            (
                "top below kernel end",
                {"xnu_top_of_kernel_data": 0x80087000},
            ),
            ("image exceeds phys window", {"xnu_mem_size": 0x10000}),
            ("entry offset outside kernel", {"xnu_entry_offset": 0x2000}),
            ("entry offset misaligned", {"xnu_entry_offset": 0x102}),
            ("image base misaligned", {"image_base": IMAGE_BASE + 1}),
            (
                "image base 2m misaligned",
                {"image_base": 0x80100000},
            ),
        ]
        for label, overrides in bad_args:
            with self.subTest(label=label):
                with self.assertRaises(layout.DeviceLayoutError):
                    layout.plan_layout(self.facts, **self._plan_kwargs(**overrides))


class DeviceFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.inputs = self.root / "inputs"
        self.inputs.mkdir(parents=True)
        self._write_fixture_config()
        self.kernel_bytes = b"DEVICE-KERNEL-FIXTURE-" + bytes(range(256)) * 9
        self.assertGreater(len(self.kernel_bytes), XNU_ENTRY_OFFSET)
        self.adt_bytes = synthetic_adt()
        self.boot_adt_bytes = integrate.inject_boot_metadata(
            self.adt_bytes, "0.1.0", _sha256(self.kernel_bytes)
        )
        self.paths = {
            "kernel": self.inputs / "kernel.macho",
            "adt": self.inputs / "kernel.adt",
        }
        self.paths["kernel"].write_bytes(self.kernel_bytes)
        self.paths["adt"].write_bytes(self.adt_bytes)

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
            "boot/menu/menu.toml",
            "schema_version = 1\n"
            'default_profile = "daily"\n'
            'fallback_order = ["recovery"]\n',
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
        root: Path | None = None,
    ) -> subprocess.CompletedProcess:
        args = [
            sys.executable,
            str(BUILD),
            "boot",
            "--target",
            "device",
            "--root",
            str(root if root is not None else self.root),
            "--profile",
            profile,
            "--kernel",
            str(kernel if kernel is not None else self.paths["kernel"]),
            "--adt",
            str(adt if adt is not None else self.paths["adt"]),
            "--boot-chain",
            str(chain_bin),
            "--boot-chain-meta",
            str(chain_meta),
            "--image-base",
            hex(IMAGE_BASE),
            "--xnu-virt-base",
            hex(XNU_VIRT_BASE),
            "--xnu-top-of-kernel-data",
            hex(XNU_TOP_OF_KERNEL_DATA),
            "--xnu-entry-offset",
            hex(XNU_ENTRY_OFFSET),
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
        menu_header = integrate.MENU_CONFIG.generate(
            self.root / "boards/profiles", self.root / "boot/menu/menu.toml"
        )
        darwin_header = integrate.DARWIN_CONFIG.generate(
            self.root / "boards/profiles", self.root / "kernel/subsystems"
        )
        self.assertEqual(
            meta["config"]["menu_config_sha256"],
            _sha256(menu_header.encode("utf-8")),
        )
        self.assertEqual(
            meta["config"]["darwin_config_sha256"],
            _sha256(darwin_header.encode("utf-8")),
        )
        self.assertEqual(meta["symbols"]["device_header_offset"], "0x40")
        entry_offset = int(meta["symbols"]["entry_offset"], 16)
        stage1_offset = int(meta["symbols"]["stage1_offset"], 16)
        span_end = int(meta["symbols"]["static_span_end_offset"], 16)
        self.assertEqual(meta["symbols"]["static_file_size"], len(chain))
        self.assertGreaterEqual(entry_offset, 0xA0)
        self.assertGreaterEqual(stage1_offset, 0xA0)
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
        self.assertEqual(chain[0x40:0xA0], b"\0" * 96)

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
            "raphael_device_stage1_enter",
            "raphael_device_validate_header",
            "raphael_stage0_arch_jump",
            "raphael_darwin_arch_jump_xnu",
            "raphael_device_image_header_blob",
            "__bss_start",
            "__bss_end",
            "__image_span_end",
        ):
            self.assertIn(symbol, symbols, msg=f"missing symbol {symbol}")
        self.assertEqual(
            symbols["raphael_device_entry"], IMAGE_BASE + entry_offset
        )
        self.assertEqual(
            symbols["raphael_device_stage1"], IMAGE_BASE + stage1_offset
        )
        self.assertEqual(
            symbols["__image_span_end"], IMAGE_BASE + span_end
        )
        self.assertEqual(
            _undefined_symbols(nm_tool, first / "raphael_device_chain.elf"),
            set(),
            msg="linked device chain must have no undefined symbols",
        )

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
                "    status = raphael_device_stage1_prepare(header, handoff, request,\n"
                "                                           menu_config, boot_config, &local);\n"
                "    if (status != RAPHAEL_BOOT_OK) {\n"
                "        return status;\n"
                "    }\n",
                "    status = raphael_device_stage1_prepare(header, handoff, request,\n"
                "                                           menu_config, boot_config, &local);\n"
                "    if (status != RAPHAEL_BOOT_OK) {\n"
                "        jump(0u, NULL);\n"
                "        return status;\n"
                "    }\n",
            ),
            (
                "image past top_of_kernel_data accepted",
                "    if (header->image_load_base < header->xnu_phys_base ||\n"
                "        header->image_load_base + header->image_size >\n"
                "            header->xnu_phys_base + header->xnu_mem_size ||\n"
                "        header->image_load_base + header->image_size >\n"
                "            header->xnu_top_of_kernel_data) {\n"
                "        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;\n"
                "    }\n",
                "    if (header->image_load_base < header->xnu_phys_base) {\n"
                "        return RAPHAEL_BOOT_ERR_INVALID_CONFIG;\n"
                "    }\n",
            ),
        ]
        include_flags = [
            f"-I{ROOT / 'boot/common/include'}",
            f"-I{ROOT / 'boot/stage0/include'}",
            f"-I{ROOT / 'boot/menu/include'}",
            f"-I{ROOT / 'boot/darwin/include'}",
            f"-I{ROOT / 'boot/uefi/include'}",
            f"-I{ROOT / 'boot/device/include'}",
        ]
        common_sources = [
            str(ROOT / "boot/stage0/src/stage0.c"),
            str(ROOT / "boot/menu/src/boot_menu.c"),
            str(ROOT / "boot/darwin/src/darwin.c"),
            str(ROOT / "boot/darwin/src/darwin_xnu.c"),
            str(ROOT / "boot/uefi/src/uefi_mem.c"),
            str(ROOT / "boot/uefi/src/uefi_memory.c"),
            str(ROOT / "boot/uefi/src/uefi_device_path.c"),
            str(ROOT / "boot/uefi/src/uefi_handle.c"),
            str(ROOT / "boot/uefi/src/uefi_runtime.c"),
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

    def _build(self, out: Path, **kwargs) -> subprocess.CompletedProcess:
        return self.build_device_image(
            out,
            chain_bin=kwargs.pop("chain_bin", self.chain_bin),
            chain_meta=kwargs.pop("chain_meta", self.chain_meta),
            **kwargs,
        )

    def _repack_with_kernel(
        self, manifest: dict, compressed: bytes
    ):
        facts = layout.parse_board_boot_facts(
            tomllib.loads(
                (self.root / "boards/raphael/board.toml").read_text(encoding="utf-8")
            )
        )
        bootargs = manifest["bootargs"]
        image_bytes = integrate.BOOTIMG.pack_boot_image(
            kernel=compressed,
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
        parsed = integrate.BOOTIMG.validate_boot_image(image_bytes)
        bad = copy.deepcopy(manifest)
        bad["image"]["size"] = len(image_bytes)
        bad["image"]["sha256"] = _sha256(image_bytes)
        bad["image"]["boot_id_sha1"] = parsed.id.hex()
        bad["image"]["sections"]["kernel"]["size"] = len(compressed)
        bad["image"]["sections"]["kernel"]["sha256"] = _sha256(compressed)
        bad["device_image"]["compressed_size"] = len(compressed)
        bad["device_image"]["compressed_sha256"] = _sha256(compressed)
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
        plan = layout.plan_layout(
            layout.parse_board_boot_facts(
                tomllib.loads(
                    (self.root / "boards/raphael/board.toml").read_text(
                        encoding="utf-8"
                    )
                )
            ),
            chain_size=len(self.chain_bin.read_bytes()),
            chain_span_end=int(
                self.meta["symbols"]["static_span_end_offset"], 16
            ),
            payload_size=manifest["device_image"]["layout"]["payload"]["size"],
            adt_size=len(self.boot_adt_bytes),
            kernel_size=len(self.kernel_bytes),
            image_base=IMAGE_BASE,
            entry_offset=entry_offset,
            stage1_offset=stage1_offset,
            xnu_virt_base=XNU_VIRT_BASE,
            xnu_top_of_kernel_data=XNU_TOP_OF_KERNEL_DATA,
            xnu_mem_size=0x10000000,
            xnu_mem_size_actual=0,
            xnu_boot_flags=0,
            xnu_entry_offset=XNU_ENTRY_OFFSET,
        )
        self.assertEqual(device_image["layout"]["image_load_base"], hex(IMAGE_BASE))
        self.assertEqual(device_image["layout"]["image_size"], plan.image_size)
        self.assertEqual(device_image["layout"]["entry_offset"], hex(entry_offset))
        self.assertEqual(device_image["layout"]["stage1_offset"], hex(stage1_offset))
        self.assertEqual(device_image["layout"]["stage1_entry"], hex(stage1_entry))
        self.assertEqual(
            device_image["layout"]["payload"]["offset"],
            hex(plan.payload_offset),
        )
        self.assertEqual(
            device_image["layout"]["payload"]["next_entry"],
            hex(stage1_entry),
        )
        self.assertEqual(
            device_image["layout"]["adt"]["base"], hex(plan.adt_base)
        )
        self.assertEqual(
            device_image["layout"]["adt"]["offset"], hex(plan.adt_offset)
        )
        self.assertEqual(
            device_image["layout"]["kernel"]["base"], hex(plan.kernel_base)
        )
        self.assertEqual(
            device_image["layout"]["kernel"]["offset"], hex(plan.kernel_offset)
        )
        self.assertEqual(
            device_image["layout"]["kernel"]["entry"], hex(plan.kernel_entry)
        )
        self.assertEqual(
            device_image["layout"]["kernel"]["entry_offset"],
            hex(XNU_ENTRY_OFFSET),
        )
        self.assertEqual(
            device_image["layout"]["xnu"],
            {
                "virt_base": hex(XNU_VIRT_BASE),
                "phys_base": hex(PHYS_BASE),
                "mem_size": "0x10000000",
                "mem_size_actual": "0x0",
                "top_of_kernel_data": hex(XNU_TOP_OF_KERNEL_DATA),
                "boot_flags": "0x0",
            },
        )
        self.assertEqual(
            device_image["layout"]["memory_map"],
            [
                {"base": hex(r.base), "size": hex(r.size), "kind": r.kind}
                for r in plan.regions
            ],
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
        compressed = parsed_image.kernel
        self.assertEqual(len(compressed), device_image["compressed_size"])
        self.assertEqual(_sha256(compressed), device_image["compressed_sha256"])
        self.assertEqual(compressed[:2], b"\x1f\x8b")
        flat = layout.deterministic_gunzip(compressed)
        self.assertEqual(len(flat), device_image["size"])
        self.assertEqual(_sha256(flat), device_image["sha256"])
        self.assertEqual(compressed, layout.deterministic_gzip(flat))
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
        self.assertEqual(flat_header.xnu_virt_base, XNU_VIRT_BASE)
        self.assertEqual(flat_header.xnu_phys_base, PHYS_BASE)
        self.assertEqual(flat_header.xnu_mem_size, 0x10000000)
        self.assertEqual(flat_header.xnu_top_of_kernel_data, XNU_TOP_OF_KERNEL_DATA)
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
            flat[plan.kernel_offset:plan.kernel_offset + len(self.kernel_bytes)],
            self.kernel_bytes,
        )
        reconstructed = bytearray(flat[: device_image["layout"]["static_file_size"]])
        struct.pack_into(
            "<Q",
            reconstructed,
            16,
            int(device_image["layout"]["image_size_placeholder"], 16),
        )
        reconstructed[0x40:0xA0] = b"\0" * 96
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
                "layout config menu",
                ("device_image", "layout", "config", "menu_config_sha256"),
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
        flat = layout.deterministic_gunzip(parsed.kernel)
        noncanonical = bytearray(layout.deterministic_gzip(flat))
        noncanonical[4:8] = struct.pack("<I", 12345)  # nonzero mtime
        bad_manifest, bad_image = self._repack_with_kernel(
            manifest, bytes(noncanonical)
        )
        errors = integrate.validate_boot_manifest(bad_manifest, bad_image)
        self.assertTrue(
            any("canonical deterministic gzip" in err for err in errors),
            errors,
        )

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
                    "menu_config_sha256", "0" * 64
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


if __name__ == "__main__":
    unittest.main()
