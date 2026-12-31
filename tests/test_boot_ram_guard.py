#!/usr/bin/env python3
"""Host tests for the T-M1-37 debug RAM watchdog guard wiring.

These tests catch:
  - default boot-chain source list drift (daily chain must stay byte-identical);
  - invalid --ram-guard-timeout-s values accepted or rejected late;
  - ram_guard_board.h values hand-copied instead of parsed from
    boards/raphael/board.toml [power];
  - guard chain undefined symbols or non-deterministic output;
  - metadata["config"] schema drift (must keep only darwin_config_sha256);
  - physical SPMI bases or a missing cntfrq==0 guard in device_ram_guard.c;
  - device_stage1_prepared arming failure returning to the XNU jump path.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD_PY = ROOT / "boot" / "device" / "build.py"
DEVICE_MAIN = ROOT / "boot" / "device" / "src" / "device_main.c"
DEVICE_RAM_GUARD = ROOT / "boot" / "device" / "src" / "device_ram_guard.c"

DEFAULT_SOURCES = [
    ("drivers/common/early-stage/src/raphael_early_stage.c", True),
    ("boot/device/src/device_plan.c", True),
    ("boot/device/src/device_mem.c", True),
    ("boot/device/src/device_main.c", True),
    ("boot/device/arch/aarch64/entry.S", False),
    ("boot/device/arch/aarch64/header.S", False),
    ("boot/stage0/src/stage0.c", True),
    ("boot/stage0/arch/aarch64/jump.S", False),
    ("boot/darwin/src/darwin.c", True),
    ("boot/darwin/src/darwin_xnu.c", True),
    ("boot/darwin/arch/aarch64/jump.S", False),
]

GUARD_SOURCES = [
    ("drivers/soc/sm8150/platform/src/sm8150_ram_guard.c", True),
    ("drivers/protocol/power-policy/src/power_policy.c", True),
    ("drivers/soc/sm8150/platform/src/sm8150_platform_backend.c", True),
    ("boot/device/src/device_ram_guard.c", True),
]


def _load_build_module():
    loader = importlib.machinery.SourceFileLoader(
        "raphael_device_build_tm137", str(BUILD_PY)
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    if spec is None:
        raise RuntimeError(f"cannot load {BUILD_PY}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    loader.exec_module(module)
    return module


BUILD = _load_build_module()


def _rel_sources(root: Path, entries):
    return [(str(path.relative_to(root)), is_c) for path, is_c in entries]


class BootRamGuardTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="raphael-tm137-")
        self.work = Path(self.tmp.name)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _compiler(self) -> str:
        try:
            return BUILD._compiler()
        except BUILD.DeviceBuildError:
            self.skipTest("no cross clang available")

    def _linker(self) -> str:
        try:
            return BUILD._linker()
        except BUILD.DeviceBuildError:
            self.skipTest("no lld linker available")

    def test_default_and_guard_source_lists_are_exact(self) -> None:
        self.assertEqual(
            _rel_sources(ROOT, BUILD._sources(ROOT)), DEFAULT_SOURCES
        )
        self.assertEqual(
            _rel_sources(ROOT, BUILD._ram_guard_sources(ROOT)),
            GUARD_SOURCES,
        )
        default_paths = {path for path, _ in DEFAULT_SOURCES}
        guard_paths = {path for path, _ in GUARD_SOURCES}
        self.assertEqual(default_paths & guard_paths, set())

    def test_ram_guard_timeout_validation(self) -> None:
        for valid in (1, 30, 32):
            self.assertEqual(
                BUILD._validate_ram_guard_timeout(valid), valid
            )
        for invalid in (0, 33, -1, True, False, "30", 30.0, None):
            with self.subTest(invalid=invalid):
                with self.assertRaises(BUILD.DeviceBuildError):
                    BUILD._validate_ram_guard_timeout(invalid)
        for invalid in (0, 33, -1, True, "30"):
            with self.subTest(build_invalid=invalid):
                out = self.work / f"reject-{invalid!r}"
                with self.assertRaises(BUILD.DeviceBuildError):
                    BUILD.build_chain(
                        ROOT,
                        output=out,
                        image_base=0x80080000,
                        ram_guard_timeout_s=invalid,
                    )
                self.assertFalse(out.exists())

    def test_ram_guard_board_header_parsed_from_board_toml(self) -> None:
        board = tomllib.loads(
            (ROOT / "boards" / "raphael" / "board.toml").read_text(
                encoding="utf-8"
            )
        )
        power = board["power"]
        header = BUILD._ram_guard_board_header(board)
        self.assertIn("boards/raphael/board.toml [power]", header)
        defines = {
            name: int(value, 16)
            for name, value in re.findall(
                r"^#define RAPHAEL_RAM_GUARD_([A-Z0-9_]+) 0x([0-9a-f]{8})u$",
                header,
                re.MULTILINE,
            )
        }
        expected = {
            "SPMI_ARB_CORE_BASE": int(power["spmi_arb_base"], 0),
            "SPMI_ARB_CORE_SIZE": int(power["spmi_arb_core_size"], 0),
            "SPMI_ARB_CHNLS_BASE": int(power["spmi_arb_chnls_base"], 0),
            "SPMI_ARB_CHNLS_SIZE": int(power["spmi_arb_chnls_size"], 0),
            "SPMI_ARB_OBSRVR_BASE": int(power["spmi_arb_obsrvr_base"], 0),
            "SPMI_ARB_OBSRVR_SIZE": int(power["spmi_arb_obsrvr_size"], 0),
            "SPMI_ARB_CNFG_BASE": int(power["spmi_arb_cnfg_base"], 0),
            "SPMI_ARB_CNFG_SIZE": int(power["spmi_arb_cnfg_size"], 0),
            "SPMI_ARB_EE": int(str(power["spmi_arb_ee"]), 0),
        }
        self.assertEqual(defines, expected)
        mutated = json.loads(json.dumps(board))
        mutated["power"]["spmi_arb_base"] = "0xc450000"
        self.assertNotEqual(
            BUILD._ram_guard_board_header(mutated), header,
            "header must follow board.toml [power] changes",
        )
        with self.assertRaises(BUILD.DeviceBuildError):
            mutated["power"].pop("spmi_arb_ee")
            BUILD._ram_guard_board_header(mutated)

    def test_guard_chain_links_symbols_and_is_deterministic(self) -> None:
        self._compiler()
        self._linker()
        default_out = self.work / "default"
        default_meta = BUILD.build_chain(
            ROOT, output=default_out, image_base=0x80080000
        )
        self.assertEqual(
            list(default_meta["config"].keys()), ["darwin_config_sha256"]
        )
        run1 = self.work / "guard-run1"
        run2 = self.work / "guard-run2"
        meta1 = BUILD.build_chain(
            ROOT, output=run1, image_base=0x80080000,
            ram_guard_timeout_s=30,
        )
        meta2 = BUILD.build_chain(
            ROOT, output=run2, image_base=0x80080000,
            ram_guard_timeout_s=30,
        )
        self.assertEqual(meta1, meta2)
        self.assertEqual(
            list(meta1["config"].keys()), ["darwin_config_sha256"]
        )
        self.assertGreater(meta1["chain"]["size"], default_meta["chain"]["size"])
        for name in (
            "raphael_device_chain.bin",
            "raphael_device_chain.elf",
            "raphael_device_chain.json",
        ):
            self.assertEqual(
                (run1 / name).read_bytes(), (run2 / name).read_bytes(),
                f"non-deterministic guard chain output: {name}",
            )
        symbols = BUILD._elf_symbols(
            (run1 / "raphael_device_chain.elf").read_bytes()
        )
        for required in (
            "raphael_device_ram_guard_arm_pre_jump",
            "sm8150_ram_guard_arm",
            "sm8150_spmi_arb_init",
            "sm8150_spmi_arb_read",
            "sm8150_spmi_arb_write",
            "power_policy_plan_restart",
        ):
            self.assertIn(required, symbols)
        default_symbols = BUILD._elf_symbols(
            (default_out / "raphael_device_chain.elf").read_bytes()
        )
        self.assertNotIn(
            "raphael_device_ram_guard_arm_pre_jump", default_symbols
        )
        self.assertNotIn("sm8150_ram_guard_arm", default_symbols)

    def test_guard_glue_uses_generated_board_header_and_timer_guard(self) -> None:
        source = DEVICE_RAM_GUARD.read_text(encoding="utf-8")
        self.assertIn('#include "ram_guard_board.h"', source)
        self.assertIn("RAPHAEL_RAM_GUARD_SPMI_ARB_CORE_BASE", source)
        for literal in (
            "0xc440000", "0xc600000", "0xe600000", "0xc40a000",
            "0x0c440000", "0x0c600000", "0x0e600000", "0x0c40a000",
        ):
            self.assertNotIn(literal, source.lower())
        self.assertIn("cntfrq_el0", source)
        self.assertIn("cntpct_el0", source)
        self.assertIn("frequency == 0u", source)
        self.assertIn('__asm__ volatile("dsb sy" ::: "memory");', source)
        self.assertIn("#ifndef RAPHAEL_RAM_GUARD_TIMEOUT_S", source)
        self.assertIn("#error", source)
        # The archive API is not portably compiled into the host tests, so
        # compile the glue for aarch64-none-elf alone with its generated
        # header and require an otherwise warning-free object.
        compiler = self._compiler()
        gen_dir = self.work / "gen"
        gen_dir.mkdir()
        board = tomllib.loads(
            (ROOT / "boards" / "raphael" / "board.toml").read_text(
                encoding="utf-8"
            )
        )
        (gen_dir / "ram_guard_board.h").write_text(
            BUILD._ram_guard_board_header(board), encoding="utf-8"
        )
        obj = self.work / "device_ram_guard.o"
        cmd = [
            compiler,
            "--target=aarch64-none-elf",
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-O2",
            "-ffreestanding",
            "-fno-builtin",
            "-fno-stack-protector",
            "-fno-asynchronous-unwind-tables",
            "-mgeneral-regs-only",
            "-mstrict-align",
            "-DRAPHAEL_RAM_GUARD_TIMEOUT_S=30",
            f"-I{gen_dir}",
            f"-I{ROOT / 'boot/device/include'}",
            f"-I{ROOT / 'drivers/soc/sm8150/platform/include'}",
            f"-I{ROOT / 'drivers/protocol/power-policy/include'}",
            "-c",
            str(DEVICE_RAM_GUARD),
            "-o",
            str(obj),
        ]
        built = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(built.returncode, 0, msg=built.stderr)

    def test_device_stage1_prepared_fails_stop_before_xnu_jump(self) -> None:
        source = DEVICE_MAIN.read_text(encoding="utf-8")
        start = source.index("static void device_stage1_prepared(void *ctx)")
        end = source.index("\n}\n", start) + len("\n}\n")
        body = source[start:end]
        # Anchors: guard arms before the light-green prepared stage is
        # painted; failure paints the failure stage, records a non-OK status
        # and halts in place rather than returning to the jump.
        order = [
            "#ifdef RAPHAEL_RAM_GUARD_TIMEOUT_S",
            "raphael_device_ram_guard_arm_pre_jump() != 0",
            "device_stage_fail();",
            "device_stage1_status = (int64_t)RAPHAEL_BOOT_ERR_INVALID_CONFIG;",
            "__asm__ volatile(\"wfe\" ::: \"memory\");",
            "#endif",
            "device_current_stage = RAPHAEL_DEVICE_FAULT_STAGE_STAGE1_PREPARED;",
            "device_stage_write(RAPHAEL_EARLY_STAGE_BOOT_STAGE1_PREPARED);",
        ]
        positions = []
        for token in order:
            self.assertEqual(body.count(token), 1, msg=token)
            positions.append(body.index(token))
        self.assertEqual(positions, sorted(positions))
        guarded = body[positions[1]:positions[5]]
        self.assertNotIn("return", guarded)
        self.assertIn("for (;;)", guarded)


if __name__ == "__main__":
    unittest.main()
