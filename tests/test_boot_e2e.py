"""Host tests for T-M1-17 boot-chain end-to-end integration and stage0 payloads.

These tests catch:
  - stage0 payload generator/parser defects: non-deterministic output, wrong
    header/region encoding, accepting malformed requests/regions/ADT bounds,
    overlap/overflow/alignment violations, rejecting valid maximum 32-region
    or endpoint-boundary payloads, or rejecting bad CLI input silently;
  - contract drift between Python payload constants and the C headers
    (raphael_boot_contract.h / stage0.h);
  - C end-to-end harness failures across stage0 -> boot/menu -> boot/darwin
    -> mock XNU entry: request priority, profile selection/fallback,
    unknown-profile explicit failure, handoff/bootargs/entry passing,
    failure paths that jump or mutate outputs;
  - generated payload bytes being rejected by the real C stage0 parser,
    malformed payload mutations being accepted, or generated payloads not
    driving the full C chain;
  - source mutations disabling request forwarding, profile priority,
    selection use, overlap/ADT validation, or failure no-jump behavior must
    make the host tests fail.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONTRACT_HEADER = ROOT / "boot" / "common" / "include" / "raphael_boot_contract.h"
STAGE0_HEADER = ROOT / "boot" / "stage0" / "include" / "stage0.h"
STAGE0_PAYLOAD = ROOT / "boot" / "stage0" / "payload.py"
STAGE0_SOURCE = ROOT / "boot" / "stage0" / "src" / "stage0.c"
MENU_SOURCE = ROOT / "boot" / "menu" / "src" / "boot_menu.c"
DARWIN_SOURCE = ROOT / "boot" / "darwin" / "src" / "darwin.c"
MENU_CONFIG = ROOT / "boot" / "menu" / "config.py"
DARWIN_CONFIG = ROOT / "boot" / "darwin" / "config.py"
E2E_DIR = ROOT / "boot" / "e2e"
E2E_TEST = E2E_DIR / "tests" / "test_e2e.c"
E2E_RUN_TESTS = E2E_DIR / "run_tests.sh"

INCLUDE_DIRS = [
    ROOT / "boot" / "common" / "include",
    ROOT / "boot" / "stage0" / "include",
    ROOT / "boot" / "menu" / "include",
    ROOT / "boot" / "darwin" / "include",
]

E2E_DAILY_BOOTARGS = 'console=ttyS0 label="hello world" flag'
E2E_DEBUG_BOOTARGS = "console=ttyS0 debug=1"

ERR_INVALID_ARGUMENT = -1
ERR_BAD_VERSION = -2
ERR_UNKNOWN_PROFILE = -5
ERR_INVALID_CONFIG = -6
ERR_BAD_ALIGNMENT = -7
ERR_OVERLAP = -8

_MODULE_COUNTER = 0


def _load_module_from(path: Path):
    global _MODULE_COUNTER
    _MODULE_COUNTER += 1
    name = f"raphael_boot_e2e_mod_{_MODULE_COUNTER}"
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


payload = _load_module_from(STAGE0_PAYLOAD)


def _compiler() -> str | None:
    return shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")


def _base_flags() -> list[str]:
    return [
        "-std=c11",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-O2",
        "-fno-builtin",
    ]


def _include_flags() -> list[str]:
    return [f"-I{d}" for d in INCLUDE_DIRS]


def _compile(compiler: str, sources: list[Path], output: Path) -> subprocess.CompletedProcess:
    cmd = [
        compiler,
        *_base_flags(),
        *_include_flags(),
        *[str(s) for s in sources],
        "-o",
        str(output),
    ]
    return subprocess.run(cmd, capture_output=True, text=True)


def _compile_and_run(
    compiler: str, sources: list[Path], output: Path
) -> subprocess.CompletedProcess:
    built = _compile(compiler, sources, output)
    if built.returncode != 0:
        return built
    return subprocess.run([str(output)], capture_output=True, text=True)


def _default_regions(mod=payload) -> list:
    return [
        mod.MemoryRegion(0x80000000, 0x200000, mod.KIND_BOOTLOADER, 0),
        mod.MemoryRegion(0x90000000, 0x100000, mod.KIND_USABLE, 0),
        mod.MemoryRegion(0x91000000, 0x40000, mod.KIND_ADT, 0),
        mod.MemoryRegion(0x92000000, 0x200000, mod.KIND_KERNEL, 0),
    ]


def _build_default(
    mod=payload,
    *,
    regions=None,
    next_entry=0x90000000,
    adt_base=0x91000000,
    adt_size=0x20000,
    request_kind=None,
    profile=None,
):
    return mod.build_payload(
        regions=_default_regions(mod) if regions is None else regions,
        next_entry=next_entry,
        adt_base=adt_base,
        adt_size=adt_size,
        request_kind=mod.REQUEST_NONE if request_kind is None else request_kind,
        profile=profile,
    )


def _max_region_layout(mod=payload, count: int = 32):
    regions = []
    for index in range(count):
        base = 0x40000000 + index * 0x100000
        kind = mod.KIND_RESERVED
        if index == 0:
            kind = mod.KIND_BOOTLOADER
        elif index == 1:
            kind = mod.KIND_ADT
        elif index == 2:
            kind = mod.KIND_KERNEL
        regions.append(mod.MemoryRegion(base, 0x100000, kind, 0))
    return regions


def _boundary_regions(mod=payload):
    return [
        mod.MemoryRegion(0x80000000, 0x1000, mod.KIND_BOOTLOADER, 0),
        mod.MemoryRegion(0x80001000, 0x1000, mod.KIND_ADT, 0),
        mod.MemoryRegion(0x80002000, 0x1000, mod.KIND_KERNEL, 0),
    ]


def _define_u(text: str, name: str) -> int:
    match = re.search(rf"^#define\s+{name}\s+([0-9A-Fa-fx]+)u?\s*$", text, re.M)
    assert match is not None, f"missing #define {name}"
    return int(match.group(1), 0)


class PayloadGeneratorTest(unittest.TestCase):
    def test_contract_constants_match_c_headers(self) -> None:
        contract_text = CONTRACT_HEADER.read_text(encoding="utf-8")
        stage0_text = STAGE0_HEADER.read_text(encoding="utf-8")
        self.assertEqual(
            payload.CONTRACT_VERSION,
            _define_u(contract_text, "RAPHAEL_BOOT_CONTRACT_VERSION"),
        )
        self.assertEqual(
            payload.PROFILE_NAME_MAX,
            _define_u(contract_text, "RAPHAEL_BOOT_PROFILE_NAME_MAX"),
        )
        self.assertEqual(
            payload.MAX_REGIONS,
            _define_u(contract_text, "RAPHAEL_BOOT_MAX_MEMORY_REGIONS"),
        )
        self.assertEqual(
            payload.PAYLOAD_MAGIC,
            _define_u(stage0_text, "RAPHAEL_STAGE0_PAYLOAD_MAGIC"),
        )
        self.assertEqual(
            payload.FORMAT_VERSION,
            _define_u(stage0_text, "RAPHAEL_STAGE0_FORMAT_VERSION"),
        )
        self.assertIn(
            "sizeof(raphael_stage0_payload_header_t) == 72u", stage0_text
        )
        self.assertIn("sizeof(raphael_boot_memory_region_t) == 24u", contract_text)
        self.assertEqual(payload.HEADER_SIZE, 72)
        self.assertEqual(payload.REGION_SIZE, 24)

    def test_generator_is_deterministic_and_layout_exact(self) -> None:
        none_first = _build_default()
        none_second = _build_default()
        self.assertEqual(none_first, none_second)
        self.assertEqual(len(none_first), 72 + 4 * 24)
        self.assertEqual(none_first[:4], b"RS01")
        header = struct.unpack_from("<IHHIIQQQII16sII", none_first, 0)
        self.assertEqual(
            header,
            (
                payload.PAYLOAD_MAGIC,
                1,
                72,
                168,
                0,
                0x90000000,
                0x91000000,
                0x20000,
                1,
                0,
                b"\0" * 16,
                4,
                0,
            ),
        )
        expected_regions = [
            (0x80000000, 0x200000, 2, 0),
            (0x90000000, 0x100000, 0, 0),
            (0x91000000, 0x40000, 4, 0),
            (0x92000000, 0x200000, 3, 0),
        ]
        for index, expected in enumerate(expected_regions):
            unpacked = struct.unpack_from(
                "<QQII", none_first, 72 + index * 24
            )
            self.assertEqual(unpacked, expected)
        parsed = payload.parse_payload(none_first)
        self.assertEqual(parsed.request_kind, payload.REQUEST_NONE)
        self.assertEqual(parsed.request_profile, "")
        self.assertEqual(parsed.next_entry, 0x90000000)
        self.assertEqual(parsed.adt_base, 0x91000000)
        self.assertEqual(parsed.adt_size, 0x20000)
        self.assertEqual(parsed.regions, tuple(_default_regions()))

        debug = _build_default(
            request_kind=payload.REQUEST_PROFILE, profile="debug"
        )
        self.assertEqual(debug, _build_default(request_kind="profile", profile="debug"))
        self.assertEqual(none_first[:44], debug[:44])
        self.assertEqual(none_first[72:], debug[72:])
        parsed_debug = payload.parse_payload(debug)
        self.assertEqual(parsed_debug.request_kind, payload.REQUEST_PROFILE)
        self.assertEqual(parsed_debug.request_profile, "debug")
        self.assertEqual(debug[44:48], struct.pack("<I", 1))

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            first = work / "first.bin"
            second = work / "second.bin"
            for out in (first, second):
                result = subprocess.run(
                    [
                        sys.executable,
                        str(STAGE0_PAYLOAD),
                        "generate",
                        "--layout-preset",
                        "integration",
                        "--adt-size",
                        "0x20000",
                        "--request",
                        "profile",
                        "--profile",
                        "daily",
                        "--output",
                        str(out),
                    ],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(result.returncode, 0, msg=result.stderr)
            self.assertEqual(first.read_bytes(), second.read_bytes())
            validated = subprocess.run(
                [sys.executable, str(STAGE0_PAYLOAD), "validate", str(first)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(validated.returncode, 0, msg=validated.stderr)
            self.assertIn("payload: OK", validated.stdout)
            bad_out = work / "bad.bin"
            bad = subprocess.run(
                [
                    sys.executable,
                    str(STAGE0_PAYLOAD),
                    "generate",
                    "--layout-preset",
                    "integration",
                    "--adt-size",
                    "0x20000",
                    "--request",
                    "profile",
                    "--profile",
                    "Bad!",
                    "--output",
                    str(bad_out),
                ],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn("payload: FAIL:", bad.stderr)
            self.assertFalse(bad_out.exists())

    def test_max_regions_and_boundary_acceptance(self) -> None:
        regions = _max_region_layout()
        data = payload.build_payload(
            regions=regions,
            next_entry=0x40000000,
            adt_base=0x40100000,
            adt_size=0x1000,
        )
        self.assertEqual(len(data), 72 + 32 * 24)
        parsed = payload.parse_payload(data)
        self.assertEqual(len(parsed.regions), 32)
        self.assertEqual(parsed.regions[0].kind, payload.KIND_BOOTLOADER)
        self.assertEqual(parsed.regions[31].kind, payload.KIND_RESERVED)

        boundary = payload.build_payload(
            regions=_boundary_regions(),
            next_entry=0x80000FFC,
            adt_base=0x80001000,
            adt_size=0x1000,
        )
        parsed_boundary = payload.parse_payload(boundary)
        self.assertEqual(parsed_boundary.next_entry, 0x80000FFC)
        self.assertEqual(parsed_boundary.adt_size, 0x1000)
        self.assertEqual(parsed_boundary.regions[2].base, 0x80002000)

        with self.assertRaises(payload.PayloadError):
            payload.build_payload(
                regions=_max_region_layout(count=33),
                next_entry=0x40000000,
                adt_base=0x40100000,
                adt_size=0x1000,
            )
        with self.assertRaises(payload.PayloadError):
            payload.build_payload(
                regions=_max_region_layout(count=0),
                next_entry=0x40000000,
                adt_base=0x40100000,
                adt_size=0x1000,
            )

    def test_generator_rejects_malformed_inputs(self) -> None:
        cases: list[tuple[str, dict]] = []

        def add(name: str, **overrides) -> None:
            cases.append((name, overrides))

        add("empty regions", regions=[])
        add("too many regions", regions=_max_region_layout(count=33))

        def regions_with(index: int, **changes):
            regions = _default_regions()
            region = regions[index]
            fields = {
                "base": region.base,
                "size": region.size,
                "kind": region.kind,
                "attributes": region.attributes,
            }
            fields.update(changes)
            regions[index] = payload.MemoryRegion(**fields)
            return regions

        add("zero region size", regions=regions_with(0, size=0))
        add("negative region size", regions=regions_with(0, size=-1))
        add("unknown region kind", regions=regions_with(0, kind=5))
        add("negative region kind", regions=regions_with(0, kind=-1))
        add("nonzero attributes", regions=regions_with(0, attributes=1))
        add(
            "region overflow",
            regions=regions_with(0, base=0xFFFFFFFFFFFFFFF0, size=0x100),
        )
        add(
            "overlapping regions",
            regions=regions_with(1, base=0x80000000),
        )

        add("zero next_entry", next_entry=0)
        add("misaligned next_entry", next_entry=0x90000002)
        add("next_entry outside", next_entry=0xA0000000)
        add("next_entry in ADT region", next_entry=0x91000000)
        add("next_entry in KERNEL region", next_entry=0x92000000)
        add("next_entry with <4 bytes left", next_entry=0x900FFFFE)

        add("zero adt_base", adt_base=0)
        add("zero adt_size", adt_size=0)
        add("misaligned adt_base", adt_base=0x91000002)
        add("adt outside region", adt_base=0x91040000)
        add("adt overflow", adt_base=0xFFFFFFFFFFFFFFF0, adt_size=0x100)
        add(
            "adt region wrong kind",
            regions=regions_with(2, kind=payload.KIND_RESERVED),
        )

        add("invalid request kind int", request_kind=2)
        add("invalid request kind str", request_kind="bogus")
        add("profile missing", request_kind="profile", profile=None)
        add("profile empty", request_kind="profile", profile="")
        add("profile too long", request_kind="profile", profile="a" * 16)
        add("profile uppercase", request_kind="profile", profile="Debug")
        add("profile hyphen", request_kind="profile", profile="bad-name")
        add("profile embedded NUL", request_kind="profile", profile="a\x00b")
        add("profile non-string", request_kind="profile", profile=123)
        add("none with profile", profile="daily")

        add("regions not list", regions="not-regions")
        add("region entry bad dict", regions=[{"base": 1, "size": 2}])
        add(
            "region entry unknown dict key",
            regions=[{"base": 1, "size": 2, "kind": 0, "extra": 0}],
        )
        add("region entry bad tuple", regions=[(1, 2)])
        add("region entry wrong type", regions=[object()])
        add("region bool field", regions=[{"base": True, "size": 2, "kind": 0}])

        valid = dict(
            regions=_default_regions(),
            next_entry=0x90000000,
            adt_base=0x91000000,
            adt_size=0x20000,
            request_kind="none",
            profile=None,
        )
        for name, overrides in cases:
            with self.subTest(name=name):
                args = dict(valid)
                args.update(overrides)
                with self.assertRaises(payload.PayloadError):
                    payload.build_payload(**args)

    def test_parser_rejects_malformed_payload_bytes(self) -> None:
        valid = _build_default()
        self.assertEqual(
            payload.parse_payload(valid).request_profile, ""
        )
        mutations: list[tuple[str, bytes]] = [
            ("empty", b""),
            ("short header", valid[:40]),
            ("truncated body", valid[:-1]),
            ("extra trailing byte", valid + b"\0"),
            ("bad magic", bytes([valid[0] ^ 0xFF]) + valid[1:]),
            ("bad format version", valid[:4] + struct.pack("<H", 2) + valid[6:]),
            ("bad header size", valid[:6] + struct.pack("<H", 71) + valid[8:]),
            ("bad total size", valid[:8] + struct.pack("<I", len(valid) + 1) + valid[12:]),
            ("nonzero flags", valid[:12] + struct.pack("<I", 1) + valid[16:]),
            (
                "bad request version",
                valid[:40] + struct.pack("<I", 2) + valid[44:],
            ),
            (
                "bad request kind",
                valid[:44] + struct.pack("<I", 2) + valid[48:],
            ),
            (
                "NONE with profile bytes",
                valid[:48] + b"daily" + b"\0" * 11 + valid[64:],
            ),
            (
                "PROFILE unterminated",
                valid[:44]
                + struct.pack("<I", 1)
                + b"a" * 16
                + valid[64:],
            ),
            (
                "PROFILE nonzero padding",
                valid[:44]
                + struct.pack("<I", 1)
                + b"debug\0x"
                + b"\0" * 8
                + valid[64:],
            ),
            (
                "PROFILE invalid chars",
                valid[:44]
                + struct.pack("<I", 1)
                + b"Bad-Name"
                + b"\0" * 7
                + valid[64:],
            ),
            (
                "nonzero reserved",
                valid[:68] + struct.pack("<I", 1) + valid[72:],
            ),
            (
                "region_count mismatch",
                valid[:64]
                + struct.pack("<I", 3)
                + valid[68:],
            ),
            (
                "zero region size",
                valid[:72 + 8] + b"\0" * 8 + valid[72 + 16:],
            ),
            (
                "unknown region kind",
                valid[:72 + 16]
                + struct.pack("<I", 5)
                + valid[72 + 20:],
            ),
            (
                "nonzero attributes",
                valid[:72 + 20]
                + struct.pack("<I", 1)
                + valid[72 + 24:],
            ),
            (
                "overlapping regions",
                valid[:72 + 24]
                + struct.pack("<Q", 0x80000000)
                + valid[72 + 32:],
            ),
            (
                "bad next_entry alignment",
                valid[:16] + struct.pack("<Q", 0x90000001) + valid[24:],
            ),
            (
                "bad adt alignment",
                valid[:24] + struct.pack("<Q", 0x91000002) + valid[32:],
            ),
            (
                "bad adt outside region",
                valid[:32] + struct.pack("<Q", 0xDEADBEEF) + valid[40:],
            ),
        ]
        # 33-region raw payload with matching total_size.
        regions33 = _max_region_layout(count=33)
        raw33 = bytearray(72 + 33 * 24)
        raw33[:72] = _build_default()[:72]
        struct.pack_into("<I", raw33, 8, len(raw33))
        struct.pack_into("<I", raw33, 64, 33)
        for index, region in enumerate(regions33):
            struct.pack_into(
                "<QQII", raw33, 72 + index * 24,
                region.base, region.size, region.kind, region.attributes,
            )
        mutations.append(("33 regions raw", bytes(raw33)))
        for name, raw in mutations:
            with self.subTest(name=name):
                with self.assertRaises(payload.PayloadError):
                    payload.parse_payload(raw)

    def test_integration_layout_is_deterministic_and_bounded(self) -> None:
        first = payload.build_integration_payload("daily", 0x20000)
        second = payload.build_integration_payload("daily", 0x20000)
        self.assertEqual(first, second)
        parsed = payload.parse_payload(first)
        self.assertEqual(parsed.request_kind, payload.REQUEST_PROFILE)
        self.assertEqual(parsed.request_profile, "daily")
        self.assertEqual(parsed.adt_base, payload.INTEGRATION_ADT_BASE)
        self.assertEqual(parsed.adt_size, 0x20000)
        self.assertEqual(len(parsed.regions), 4)
        with self.assertRaises(payload.PayloadError):
            payload.build_integration_payload("daily", 0)
        with self.assertRaises(payload.PayloadError):
            payload.build_integration_payload("daily", payload.INTEGRATION_ADT_MAX_SIZE + 1)
        self.assertIn("placeholder", payload.INTEGRATION_LAYOUT_NOTE)


class CEndToEndTest(unittest.TestCase):
    def test_c_e2e_host_passes(self) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            result = _compile_and_run(
                compiler,
                [STAGE0_SOURCE, MENU_SOURCE, DARWIN_SOURCE, E2E_TEST],
                work / "e2e_host",
            )
            self.assertEqual(
                result.returncode,
                0,
                msg=f"e2e_host must pass:\n{result.stderr}",
            )
            self.assertIn("e2e_host: PASS", result.stdout)

    def test_standalone_script_passes(self) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ)
            env["CC"] = compiler
            result = subprocess.run(
                [str(E2E_RUN_TESTS), tmp],
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(
                result.returncode,
                0,
                msg=f"boot/e2e/run_tests.sh must pass:\n{result.stderr}",
            )
            self.assertIn("e2e_host: PASS", result.stdout)
            self.assertTrue((Path(tmp) / "e2e_host").is_file())

    def _write_chain_probe(self, work: Path) -> Path:
        source = work / "chain_probe.c"
        source.write_text(
            r"""
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "boot_menu.h"
#include "darwin.h"
#include "stage0.h"

static raphael_boot_menu_config_t g_menu;
static raphael_boot_profile_t g_profiles[RAPHAEL_BOOT_MAX_PROFILES];
static char g_blob[128];
static uint32_t g_blob_len;
static raphael_boot_config_t g_boot_config;
static uint64_t g_kernel_entry;
static raphael_boot_menu_selection_t g_selection;
static _Alignas(RAPHAEL_BOOT_HANDOFF_ALIGN) raphael_darwin_prepared_t g_prepared;
static char g_bootargs[128];
static raphael_boot_result_t g_menu_status;
static raphael_boot_result_t g_darwin_status;
static uint32_t g_darwin_calls;
static uint32_t g_xnu_calls;
static uint64_t g_xnu_entry;
static raphael_boot_handoff_t g_xnu_handoff;
static char g_xnu_bootargs[128];
static uint32_t g_xnu_bootargs_size;

static void probe_text(char *dst, size_t cap, const char *src)
{
    size_t i = 0;
    memset(dst, 0, cap);
    while (i + 1u < cap && src[i] != '\0') {
        dst[i] = src[i];
        i++;
    }
}

static void probe_add_token(const char *token)
{
    size_t len = strlen(token);
    memcpy(g_blob + g_blob_len, token, len);
    g_blob_len += (uint32_t)len;
    g_blob[g_blob_len++] = '\0';
}

static void probe_init_fixtures(void)
{
    memset(&g_menu, 0, sizeof g_menu);
    g_menu.version = RAPHAEL_BOOT_CONTRACT_VERSION;
    g_menu.entry_count = 3u;
    probe_text(g_menu.entries[0].name, sizeof g_menu.entries[0].name, "daily");
    g_menu.entries[0].bootargs_count = 3u;
    probe_text(g_menu.entries[1].name, sizeof g_menu.entries[1].name, "debug");
    g_menu.entries[1].bootargs_count = 2u;
    probe_text(g_menu.entries[2].name, sizeof g_menu.entries[2].name, "recovery");
    g_menu.entries[2].bootargs_count = 0u;
    probe_text(g_menu.default_profile, sizeof g_menu.default_profile, "daily");
    g_menu.fallback_count = 1u;
    probe_text(g_menu.fallback_order[0], sizeof g_menu.fallback_order[0], "recovery");

    probe_text(g_profiles[0].name, sizeof g_profiles[0].name, "daily");
    g_profiles[0].bootargs_count = 3u;
    probe_text(g_profiles[1].name, sizeof g_profiles[1].name, "debug");
    g_profiles[1].bootargs_count = 2u;
    probe_text(g_profiles[2].name, sizeof g_profiles[2].name, "recovery");
    g_profiles[2].bootargs_count = 0u;
    probe_add_token("console=ttyS0");
    probe_add_token("label=hello world");
    probe_add_token("flag");
    probe_add_token("console=ttyS0");
    probe_add_token("debug=1");
    g_boot_config.version = RAPHAEL_BOOT_CONTRACT_VERSION;
    g_boot_config.profile_count = 3u;
    g_boot_config.profiles = g_profiles;
    g_boot_config.bootargs.data = g_blob;
    g_boot_config.bootargs.size = g_blob_len;
    g_boot_config.bootargs.reserved = 0u;
}

static void probe_xnu_jump(uint64_t entry,
                           const raphael_boot_handoff_t *handoff,
                           const char *bootargs,
                           uint32_t bootargs_size)
{
    g_xnu_calls++;
    g_xnu_entry = entry;
    if (handoff != NULL) {
        g_xnu_handoff = *handoff;
    } else {
        memset(&g_xnu_handoff, 0, sizeof g_xnu_handoff);
    }
    g_xnu_bootargs_size = bootargs_size;
    if (bootargs != NULL && bootargs_size < sizeof g_xnu_bootargs) {
        memcpy(g_xnu_bootargs, bootargs, bootargs_size);
        g_xnu_bootargs[bootargs_size] = '\0';
    } else {
        g_xnu_bootargs[0] = '\0';
    }
}

static void probe_stage0_jump(uint64_t entry,
                              const raphael_boot_handoff_t *handoff,
                              const raphael_boot_request_t *request)
{
    raphael_darwin_request_t req;
    (void)entry;
    if (handoff == NULL || request == NULL) {
        return;
    }
    g_menu_status = boot_menu_select(&g_menu, request, &g_selection);
    if (g_menu_status != RAPHAEL_BOOT_OK) {
        return;
    }
    memset(&req, 0, sizeof req);
    req.menu_config = &g_menu;
    req.selection = &g_selection;
    req.boot_config = &g_boot_config;
    req.memory_map = &handoff->memory_map;
    req.adt = handoff->adt;
    req.kernel_entry = g_kernel_entry;
    req.bootargs_buffer = g_bootargs;
    req.bootargs_capacity = sizeof g_bootargs;
    g_darwin_calls++;
    g_darwin_status = raphael_darwin_enter(&req, &g_prepared, probe_xnu_jump);
}

int main(int argc, char **argv)
{
    static _Alignas(RAPHAEL_BOOT_HANDOFF_ALIGN) unsigned char payload[2048];
    _Alignas(RAPHAEL_BOOT_HANDOFF_ALIGN) raphael_stage0_context_t context;
    raphael_boot_result_t stage0_status;
    FILE *file;
    size_t size;
    if (argc != 5) {
        return 2;
    }
    file = fopen(argv[1], "rb");
    if (file == NULL) {
        return 3;
    }
    size = fread(payload, 1u, sizeof payload, file);
    fclose(file);
    if (size == 0u || size == sizeof payload) {
        return 4;
    }
    probe_init_fixtures();
    g_kernel_entry = strtoull(argv[4], NULL, 0);
    stage0_status = raphael_stage0_enter(&payload, (uint64_t)size,
                                         &context, probe_stage0_jump);
    if (argv[2][0] == '!') {
        if (strcmp(argv[2], "!UNKNOWN_PROFILE") == 0) {
            if (stage0_status != RAPHAEL_BOOT_OK ||
                g_menu_status != RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE ||
                g_darwin_calls != 0u || g_xnu_calls != 0u) {
                return 10;
            }
            return 0;
        }
        if (strcmp(argv[2], "!DARWIN_BAD_ALIGNMENT") == 0) {
            if (stage0_status != RAPHAEL_BOOT_OK ||
                g_menu_status != RAPHAEL_BOOT_OK ||
                g_darwin_calls != 1u ||
                g_darwin_status != RAPHAEL_BOOT_ERR_BAD_ALIGNMENT ||
                g_xnu_calls != 0u) {
                return 11;
            }
            return 0;
        }
        return 12;
    }
    if (stage0_status != RAPHAEL_BOOT_OK ||
        g_menu_status != RAPHAEL_BOOT_OK ||
        g_darwin_status != RAPHAEL_BOOT_OK ||
        g_darwin_calls != 1u || g_xnu_calls != 1u) {
        return 20;
    }
    if (strcmp(g_xnu_handoff.selected_profile, argv[2]) != 0) {
        return 21;
    }
    if (g_xnu_handoff.version != RAPHAEL_BOOT_CONTRACT_VERSION ||
        g_xnu_handoff.struct_size != sizeof(raphael_boot_handoff_t)) {
        return 22;
    }
    if (strcmp(g_xnu_bootargs, argv[3]) != 0 ||
        g_xnu_bootargs_size != (uint32_t)strlen(argv[3])) {
        return 23;
    }
    if (g_xnu_entry != g_kernel_entry) {
        return 24;
    }
    if (g_xnu_handoff.adt.base != context.handoff.adt.base ||
        g_xnu_handoff.adt.size != context.handoff.adt.size) {
        return 25;
    }
    if (g_xnu_handoff.config != &g_boot_config) {
        return 26;
    }
    if (g_xnu_handoff.reserved[0] != 0u ||
        g_xnu_handoff.reserved[1] != 0u) {
        return 27;
    }
    return 0;
}
""",
            encoding="utf-8",
        )
        return source

    def _write_stage0_probe(self, work: Path) -> Path:
        source = work / "stage0_probe.c"
        source.write_text(
            r"""
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>

#include "stage0.h"

int main(int argc, char **argv)
{
    static _Alignas(RAPHAEL_BOOT_HANDOFF_ALIGN) unsigned char payload[2048];
    _Alignas(RAPHAEL_BOOT_HANDOFF_ALIGN) raphael_stage0_context_t context;
    raphael_boot_result_t result;
    FILE *file;
    size_t size;
    if (argc != 2) {
        return 2;
    }
    file = fopen(argv[1], "rb");
    if (file == NULL) {
        return 3;
    }
    size = fread(payload, 1u, sizeof payload, file);
    fclose(file);
    if (size == 0u || size == sizeof payload) {
        return 4;
    }
    result = raphael_stage0_prepare(payload, (uint64_t)size, &context);
    printf("%d\n", (int)result);
    return 0;
}
""",
            encoding="utf-8",
        )
        return source

    def test_generated_payloads_drive_real_stage0_menu_darwin_chain(self) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            chain_probe = self._write_chain_probe(work)
            stage0_probe = self._write_stage0_probe(work)
            chain_exe = work / "chain_probe"
            stage0_exe = work / "stage0_probe"
            built = _compile(
                compiler,
                [STAGE0_SOURCE, MENU_SOURCE, DARWIN_SOURCE, chain_probe],
                chain_exe,
            )
            self.assertEqual(built.returncode, 0, msg=built.stderr)
            built = _compile(compiler, [STAGE0_SOURCE, stage0_probe], stage0_exe)
            self.assertEqual(built.returncode, 0, msg=built.stderr)

            max_regions = _max_region_layout()
            scenarios = [
                (
                    "none-daily",
                    _build_default(),
                    "daily",
                    E2E_DAILY_BOOTARGS,
                    "0x92000100",
                ),
                (
                    "profile-debug",
                    _build_default(
                        request_kind=payload.REQUEST_PROFILE, profile="debug"
                    ),
                    "debug",
                    E2E_DEBUG_BOOTARGS,
                    "0x92000100",
                ),
                (
                    "profile-recovery",
                    _build_default(
                        request_kind=payload.REQUEST_PROFILE, profile="recovery"
                    ),
                    "recovery",
                    "",
                    "0x92000100",
                ),
                (
                    "max-regions-debug",
                    payload.build_payload(
                        regions=max_regions,
                        next_entry=0x40000000,
                        adt_base=0x40100000,
                        adt_size=0x1000,
                        request_kind=payload.REQUEST_PROFILE,
                        profile="debug",
                    ),
                    "debug",
                    E2E_DEBUG_BOOTARGS,
                    "0x40200000",
                ),
            ]
            for name, data, expected_profile, expected_bootargs, entry in scenarios:
                with self.subTest(scenario=name):
                    path = work / f"{name}.bin"
                    path.write_bytes(data)
                    result = subprocess.run(
                        [
                            str(chain_exe),
                            str(path),
                            expected_profile,
                            expected_bootargs,
                            entry,
                        ],
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(
                        result.returncode,
                        0,
                        msg=f"chain probe failed for {name}: rc={result.returncode} "
                        f"stderr={result.stderr}",
                    )
                    parsed = payload.parse_payload(data)
                    expected_request = "" if name == "none-daily" else expected_profile
                    self.assertEqual(parsed.request_profile, expected_request)

            unknown_path = work / "unknown.bin"
            unknown_path.write_bytes(
                _build_default(
                    request_kind=payload.REQUEST_PROFILE, profile="bogus"
                )
            )
            result = subprocess.run(
                [
                    str(chain_exe),
                    str(unknown_path),
                    "!UNKNOWN_PROFILE",
                    "-",
                    "0x92000100",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, msg=result.stderr)

            misaligned_adt = bytearray(_build_default())
            struct.pack_into("<Q", misaligned_adt, 24, 0x91000002)
            misaligned_path = work / "misaligned-adt.bin"
            misaligned_path.write_bytes(bytes(misaligned_adt))
            result = subprocess.run(
                [
                    str(chain_exe),
                    str(misaligned_path),
                    "!DARWIN_BAD_ALIGNMENT",
                    "-",
                    "0x92000100",
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, msg=result.stderr)

            # Malformed payload mutations must be rejected by the real stage0
            # C parser with the exact contract error code.
            base = bytearray(
                _build_default(request_kind=payload.REQUEST_PROFILE, profile="debug")
            )
            stage0_mutations = [
                ("magic", 0, b"\xFF\xFF\xFF\xFF", ERR_INVALID_CONFIG),
                ("format", 4, struct.pack("<H", 2), ERR_BAD_VERSION),
                ("header_size", 6, struct.pack("<H", 71), ERR_INVALID_CONFIG),
                (
                    "total_size",
                    8,
                    struct.pack("<I", len(base) + 1),
                    ERR_INVALID_CONFIG,
                ),
                ("flags", 12, struct.pack("<I", 1), ERR_INVALID_CONFIG),
                ("request_version", 40, struct.pack("<I", 2), ERR_BAD_VERSION),
                ("request_kind", 44, struct.pack("<I", 2), ERR_INVALID_ARGUMENT),
                ("region_count", 64, struct.pack("<I", 33), ERR_INVALID_CONFIG),
                ("reserved", 68, struct.pack("<I", 1), ERR_INVALID_CONFIG),
                (
                    "next_entry_alignment",
                    16,
                    struct.pack("<Q", 0x90000001),
                    ERR_INVALID_CONFIG,
                ),
                (
                    "overlap",
                    72 + 24,
                    struct.pack("<Q", 0x80000000),
                    ERR_OVERLAP,
                ),
            ]
            for name, offset, replacement, expected_status in stage0_mutations:
                with self.subTest(mutation=name):
                    mutated = bytearray(base)
                    mutated[offset:offset + len(replacement)] = replacement
                    path = work / f"mutated-{name}.bin"
                    path.write_bytes(bytes(mutated))
                    result = subprocess.run(
                        [str(stage0_exe), str(path)],
                        capture_output=True,
                        text=True,
                    )
                    self.assertEqual(result.returncode, 0, msg=result.stderr)
                    self.assertEqual(
                        int(result.stdout.strip()),
                        expected_status,
                        msg=f"mutation {name} returned wrong status",
                    )

    def test_repository_generated_boot_configs_drive_chain(self) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            menu_header = work / "menu_config.h"
            darwin_header = work / "darwin_config.h"
            for tool, output in (
                (MENU_CONFIG, menu_header),
                (DARWIN_CONFIG, darwin_header),
            ):
                generated = subprocess.run(
                    [
                        sys.executable,
                        str(tool),
                        "generate",
                        "--root",
                        str(ROOT),
                        "--output",
                        str(output),
                    ],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(generated.returncode, 0, msg=generated.stderr)
            probe = work / "repo_probe.c"
            probe.write_text(
                r"""
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "boot_menu.h"
#include "darwin.h"
#include "menu_config.h"
#include "darwin_config.h"
#include "stage0.h"

static int xnu_calls;
static char selected[RAPHAEL_BOOT_PROFILE_NAME_MAX];
static char bootargs[64];
static uint32_t bootargs_size;
static raphael_boot_result_t menu_status;
static raphael_boot_result_t darwin_status;

static void repo_xnu_jump(uint64_t entry,
                          const raphael_boot_handoff_t *handoff,
                          const char *args,
                          uint32_t args_size)
{
    (void)entry;
    xnu_calls++;
    if (handoff != NULL) {
        memcpy(selected, handoff->selected_profile, sizeof selected);
    }
    bootargs_size = args_size;
    if (args != NULL && args_size < sizeof bootargs) {
        memcpy(bootargs, args, args_size);
        bootargs[bootargs_size] = '\0';
    }
}

static void repo_stage0_jump(uint64_t entry,
                             const raphael_boot_handoff_t *handoff,
                             const raphael_boot_request_t *request)
{
    static const raphael_boot_menu_config_t menu =
        RAPHAEL_BOOT_MENU_GENERATED_CONFIG_INITIALIZER;
    static const raphael_boot_config_t cfg =
        RAPHAEL_BOOT_DARWIN_GENERATED_CONFIG_INITIALIZER;
    raphael_boot_menu_selection_t selection;
    raphael_darwin_request_t req;
    static _Alignas(RAPHAEL_BOOT_HANDOFF_ALIGN) raphael_darwin_prepared_t prepared;
    static char buffer[64];
    (void)entry;
    menu_status = boot_menu_select(&menu, request, &selection);
    if (menu_status != RAPHAEL_BOOT_OK) {
        return;
    }
    memset(&req, 0, sizeof req);
    req.menu_config = &menu;
    req.selection = &selection;
    req.boot_config = &cfg;
    req.memory_map = &handoff->memory_map;
    req.adt = handoff->adt;
    req.kernel_entry = 0x92000100u;
    req.bootargs_buffer = buffer;
    req.bootargs_capacity = sizeof buffer;
    darwin_status = raphael_darwin_enter(&req, &prepared, repo_xnu_jump);
}

int main(int argc, char **argv)
{
    static _Alignas(RAPHAEL_BOOT_HANDOFF_ALIGN) unsigned char payload[1024];
    _Alignas(RAPHAEL_BOOT_HANDOFF_ALIGN) raphael_stage0_context_t context;
    FILE *file;
    size_t size;
    if (argc != 2) {
        return 2;
    }
    file = fopen(argv[1], "rb");
    if (file == NULL) {
        return 3;
    }
    size = fread(payload, 1u, sizeof payload, file);
    fclose(file);
    if (size == 0u || size == sizeof payload) {
        return 4;
    }
    if (raphael_stage0_enter(&payload, (uint64_t)size, &context,
                             repo_stage0_jump) != RAPHAEL_BOOT_OK) {
        return 5;
    }
    if (menu_status != RAPHAEL_BOOT_OK ||
        darwin_status != RAPHAEL_BOOT_OK || xnu_calls != 1) {
        return 6;
    }
    if (strcmp(selected, "debug") != 0) {
        return 7;
    }
    if (bootargs_size != 6u || strcmp(bootargs, "cpus=1") != 0) {
        return 8;
    }
    return 0;
}
""",
                encoding="utf-8",
            )
            exe = work / "repo_probe"
            # Compile needs the generated headers on the include path.
            built = subprocess.run(
                [
                    compiler,
                    *_base_flags(),
                    *_include_flags(),
                    f"-I{work}",
                    str(STAGE0_SOURCE),
                    str(MENU_SOURCE),
                    str(DARWIN_SOURCE),
                    str(probe),
                    "-o",
                    str(exe),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(built.returncode, 0, msg=built.stderr)
            payload_path = work / "repo-debug.bin"
            payload_path.write_bytes(
                _build_default(
                    request_kind=payload.REQUEST_PROFILE, profile="debug"
                )
            )
            result = subprocess.run(
                [str(exe), str(payload_path)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, msg=result.stderr)


class E2EMutationTest(unittest.TestCase):
    def _run_mutated_chain(self, target_path: Path, target: str, replacement: str, defect: str) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        source = target_path.read_text(encoding="utf-8")
        self.assertEqual(
            source.count(target),
            1,
            msg=f"mutation target not unique: {defect}",
        )
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            mutated = work / target_path.name
            mutated.write_text(source.replace(target, replacement, 1), encoding="utf-8")
            sources = []
            for path in (STAGE0_SOURCE, MENU_SOURCE, DARWIN_SOURCE, E2E_TEST):
                sources.append(mutated if path == target_path else path)
            result = _compile_and_run(compiler, sources, work / "e2e_mutated")
            if result.returncode == 0 and "e2e_host: PASS" in result.stdout:
                self.fail(f"e2e_host must fail when {defect}")
            self.assertNotEqual(
                result.returncode,
                0,
                msg=f"e2e_host must fail when {defect}",
            )
            self.assertIn("FAIL:", result.stderr)

    def test_c_source_mutations_fail(self) -> None:
        cases = [
            (
                STAGE0_SOURCE,
                "    context->request.kind = request_kind;\n",
                "    context->request.kind = RAPHAEL_BOOT_REQUEST_NONE;\n",
                "the one-shot PROFILE request is downgraded to NONE",
            ),
            (
                STAGE0_SOURCE,
                "    result = stage0_parse(payload, payload_size, &local);\n"
                "    if (result != RAPHAEL_BOOT_OK) {\n"
                "        return result;\n"
                "    }\n"
                "    stage0_context_copy(context_storage, &local);\n",
                "    result = stage0_parse(payload, payload_size, &local);\n"
                "    if (result != RAPHAEL_BOOT_OK) {\n"
                "        jump(0u, NULL, NULL);\n"
                "        return result;\n"
                "    }\n"
                "    stage0_context_copy(context_storage, &local);\n",
                "stage0 jumps after a payload validation failure",
            ),
            (
                MENU_SOURCE,
                "        if (!find_profile(config, request->profile, &requested_index)) {\n"
                "            return RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE;\n"
                "        }\n"
                "        primary_index = requested_index;\n",
                "        if (!find_profile(config, request->profile, &requested_index)) {\n"
                "            return RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE;\n"
                "        }\n"
                "        primary_index = default_index;\n"
                "        (void)requested_index;\n",
                "one-shot PROFILE priority is ignored by boot/menu",
            ),
            (
                DARWIN_SOURCE,
                "    selected_name = menu_config->entries[selection->primary_index].name;\n",
                "    selected_name = menu_config->entries[0].name;\n",
                "menu selection is ignored by boot/darwin",
            ),
            (
                DARWIN_SOURCE,
                "    status = raphael_darwin_prepare(request, &local);\n"
                "    if (status != RAPHAEL_BOOT_OK) {\n"
                "        return status;\n"
                "    }\n"
                "    darwin_prepared_copy(prepared_storage, &local);\n",
                "    status = raphael_darwin_prepare(request, &local);\n"
                "    if (status != RAPHAEL_BOOT_OK) {\n"
                "        jump(0u, NULL, \"\", 0u);\n"
                "        return status;\n"
                "    }\n"
                "    darwin_prepared_copy(prepared_storage, &local);\n",
                "darwin jumps to XNU after a handoff failure",
            ),
        ]
        for target_path, target, replacement, defect in cases:
            with self.subTest(defect=defect):
                self._run_mutated_chain(target_path, target, replacement, defect)

    def _load_mutated_payload(self, work: Path, name: str, target: str, replacement: str):
        source = STAGE0_PAYLOAD.read_text(encoding="utf-8")
        self.assertEqual(
            source.count(target),
            1,
            msg=f"payload mutation target not unique: {name}",
        )
        path = work / f"mutated_{name}.py"
        path.write_text(source.replace(target, replacement, 1), encoding="utf-8")
        return _load_module_from(path)

    def test_payload_generator_mutations_fail(self) -> None:
        def assert_generator_contract(mod) -> None:
            if mod.PAYLOAD_MAGIC != 0x31305352:
                raise AssertionError("payload magic drift")
            data = _build_default(mod)
            if data[:4] != b"RS01":
                raise AssertionError("generated payload must start with RS01")
            if struct.unpack_from("<I", data, 0)[0] != 0x31305352:
                raise AssertionError("generated magic field mismatch")

        def assert_overlap_rejected(mod) -> None:
            regions = _default_regions(mod)
            regions[3] = mod.MemoryRegion(
                regions[2].base, regions[2].size, mod.KIND_KERNEL, 0
            )
            try:
                _build_default(mod, regions=regions)
            except mod.PayloadError:
                return
            raise AssertionError("overlapping regions were accepted")

        def assert_adt_containment_rejected(mod) -> None:
            regions = _default_regions(mod)
            regions[2] = mod.MemoryRegion(
                0x91000000, 0x40000, mod.KIND_RESERVED, 0
            )
            try:
                _build_default(mod, regions=regions)
            except mod.PayloadError:
                return
            raise AssertionError("ADT outside ADT-kind region was accepted")

        assert_generator_contract(payload)
        assert_overlap_rejected(payload)
        assert_adt_containment_rejected(payload)

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            mutated_magic = self._load_mutated_payload(
                work,
                "magic",
                'PAYLOAD_MAGIC = 0x31305352  # "RS01" little-endian',
                'PAYLOAD_MAGIC = 0x31305353  # "RS01" little-endian',
            )
            with self.assertRaises(AssertionError):
                assert_generator_contract(mutated_magic)

            mutated_overlap = self._load_mutated_payload(
                work,
                "overlap",
                "            if region.base < other_end and other.base < end:\n",
                "            if False:\n",
            )
            with self.assertRaises(AssertionError):
                assert_overlap_rejected(mutated_overlap)

            mutated_adt = self._load_mutated_payload(
                work,
                "adt",
                "    adt_ok = False\n",
                "    adt_ok = True\n",
            )
            with self.assertRaises(AssertionError):
                assert_adt_containment_rejected(mutated_adt)


if __name__ == "__main__":
    unittest.main()
