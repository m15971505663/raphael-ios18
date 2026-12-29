"""Host tests for the T-M2-06 display portable core and board display facts.

These tests catch:
  - drift between boards/raphael/board.toml [display], the mirrored facts
    header and the public MIPI DSI/DCS/MDP protocol constants;
  - missing/unpinned Linux sources or missing source citations in the module;
  - missing board schema validation for display timing/brightness/resolution
    and missing sources;
  - wrong module/manifest/modules.toml wiring or libc/IOKit dependencies;
  - a C host test that silently passes on wrong command type/length, removed
    brightness limits, short sleep waits, broken row alignment, resolution
    matching, TE refresh enforcement, sequence ordering, brightness byte order,
    header facts drift or unpinned source paths.
"""
from __future__ import annotations

import copy
import importlib.machinery
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODULE_DIR = ROOT / "drivers" / "protocol" / "display-panel"
PUBLIC_HEADER = MODULE_DIR / "include" / "display_panel.h"
FACTS_HEADER = MODULE_DIR / "include" / "display_panel_facts.h"
SOURCE = MODULE_DIR / "src" / "display_panel.c"
HOST_TEST = MODULE_DIR / "tests" / "test_display_panel.c"
README = MODULE_DIR / "README.md"
MODULE_JSON = MODULE_DIR / "module.json"
BOARD = ROOT / "boards" / "raphael" / "board.toml"
MODULES = ROOT / "boards" / "raphael" / "modules.toml"
MANIFEST = ROOT / "kernel" / "subsystems" / "display" / "manifest.toml"
PINS = ROOT / "pins" / "linux-reference.toml"

CHECK_LOADER = importlib.machinery.SourceFileLoader(
    "raphael_check_display", str(ROOT / "tools" / "check")
)
CHECK_SPEC = importlib.util.spec_from_loader(CHECK_LOADER.name, CHECK_LOADER)
assert CHECK_SPEC is not None
check = importlib.util.module_from_spec(CHECK_SPEC)
sys.modules[CHECK_LOADER.name] = check
CHECK_LOADER.exec_module(check)

CONTRACT_LOADER = importlib.machinery.SourceFileLoader(
    "raphael_module_contract_display", str(ROOT / "kernel" / "module_contract.py")
)
CONTRACT_SPEC = importlib.util.spec_from_loader(CONTRACT_LOADER.name, CONTRACT_LOADER)
assert CONTRACT_SPEC is not None
contract = importlib.util.module_from_spec(CONTRACT_SPEC)
sys.modules[CONTRACT_LOADER.name] = contract
CONTRACT_LOADER.exec_module(contract)

MACRO_RE = re.compile(r"^#define[ \t]+([A-Z0-9_]+)[ \t]+([^\r\n]+?)[ \t]*$", re.MULTILINE)

DISPLAY_FACT_MAP = {
    "DISPLAY_PANEL_FACT_WIDTH": "width",
    "DISPLAY_PANEL_FACT_HEIGHT": "height",
    "DISPLAY_PANEL_FACT_BPP": "bpp",
    "DISPLAY_PANEL_FACT_DSI_LANES": "dsi_lanes",
    "DISPLAY_PANEL_FACT_VDDIO_UV": "vddio_uv",
    "DISPLAY_PANEL_FACT_VCIE_UV": "vcie_uv",
    "DISPLAY_PANEL_FACT_RESET_GPIO": "reset_gpio",
    "DISPLAY_PANEL_FACT_TE_GPIO": "te_gpio",
    "DISPLAY_PANEL_FACT_BRIGHTNESS_MIN_LEVEL": "brightness_min_level",
    "DISPLAY_PANEL_FACT_BRIGHTNESS_MAX_LEVEL": "brightness_max_level",
    "DISPLAY_PANEL_FACT_BRIGHTNESS_REMAP_MAX_LEVEL": "brightness_remap_max_level",
    "DISPLAY_PANEL_FACT_RESET_ASSERT_MS": "reset_assert_ms",
    "DISPLAY_PANEL_FACT_RESET_DEASSERT_MS": "reset_deassert_ms",
    "DISPLAY_PANEL_FACT_SLEEP_OUT_DELAY_MS": "sleep_out_delay_ms",
    "DISPLAY_PANEL_FACT_SLEEP_IN_DELAY_MS": "sleep_in_delay_ms",
    "DISPLAY_PANEL_FACT_REFRESH_HZ": "refresh_hz",
    "DISPLAY_PANEL_FACT_PANEL_CLOCK_HZ": "panel_clock_hz",
    "DISPLAY_PANEL_FACT_H_FRONT_PORCH": "h_front_porch",
    "DISPLAY_PANEL_FACT_H_BACK_PORCH": "h_back_porch",
    "DISPLAY_PANEL_FACT_H_PULSE_WIDTH": "h_pulse_width",
    "DISPLAY_PANEL_FACT_V_FRONT_PORCH": "v_front_porch",
    "DISPLAY_PANEL_FACT_V_BACK_PORCH": "v_back_porch",
    "DISPLAY_PANEL_FACT_V_PULSE_WIDTH": "v_pulse_width",
}

REQUIRED_MAINLINE_PATHS = (
    "include/video/mipi_display.h",
    "drivers/gpu/drm/drm_mipi_dsi.c",
    "include/uapi/drm/drm_fourcc.h",
    "drivers/gpu/drm/drm_fourcc.c",
    "include/drm/drm_mipi_dsi.h",
    "drivers/gpu/drm/msm/msm_drv.h",
    "drivers/gpu/drm/msm/msm_fb.c",
    "drivers/gpu/drm/msm/disp/dpu1/dpu_formats.c",
    "drivers/gpu/drm/msm/disp/dpu1/dpu_hw_sspp.c",
    "drivers/gpu/drm/msm/disp/dpu1/dpu_hw_catalog.c",
    "drivers/gpu/drm/msm/dsi/dsi_host.c",
    "drivers/gpu/drm/drm_modes.c",
)

REQUIRED_RAPHAEL_DTS_PATHS = (
    "arch/arm64/boot/dts/qcom/xiaomi/overlay/common/display/"
    "dsi-panel-visionox-fhd-r66456-f11-cmd.dtsi",
    "arch/arm64/boot/dts/qcom/xiaomi/overlay/common/xiaomi-sm8150-common.dtsi",
    "arch/arm64/boot/dts/qcom/xiaomi/overlay/common/sm8150-sde-display.dtsi",
)


def _compiler() -> str | None:
    return shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")


def _macros(path: Path) -> dict[str, str]:
    return {
        name: value.strip()
        for name, value in MACRO_RE.findall(path.read_text(encoding="utf-8"))
    }


def _uint(text: str) -> int:
    value = text.strip()
    while value and value[-1] in "uUlL":
        value = value[:-1]
    return int(value, 0)


def _parse_value(value: object) -> int:
    if isinstance(value, str):
        return int(value, 16)
    assert type(value) is int
    return value


def _facts_sync_errors(display: dict, facts: dict[str, str]) -> list[str]:
    errors: list[str] = []
    for macro, field in DISPLAY_FACT_MAP.items():
        if macro not in facts:
            errors.append(f"missing {macro}")
            continue
        if field in ("width", "height"):
            board_value = display["resolution"][0 if field == "width" else 1]
            expected = board_value
        else:
            expected = _parse_value(display[field])
        actual = _uint(facts[macro])
        if actual != expected:
            errors.append(
                f"{macro}={facts[macro]} drifted from board [display].{field}={expected}"
            )
    if facts.get("DISPLAY_PANEL_FACT_INTERFACE_MODE") != "DISPLAY_PANEL_INTERFACE_CMD":
        errors.append("DISPLAY_PANEL_FACT_INTERFACE_MODE must mirror dsi_cmd_mode")
    if display.get("mode") != "dsi_cmd_mode":
        errors.append("board [display].mode must be dsi_cmd_mode for this panel")
    expected_te = "1" if display.get("te_enabled") else "0"
    if "DISPLAY_PANEL_FACT_TE_ENABLED" not in facts:
        errors.append("missing DISPLAY_PANEL_FACT_TE_ENABLED")
    elif _uint(facts["DISPLAY_PANEL_FACT_TE_ENABLED"]) != int(expected_te):
        errors.append("DISPLAY_PANEL_FACT_TE_ENABLED drifted from board te_enabled")
    return errors


def _compile_and_run(
    include_dir: Path,
    source: Path,
    test_source: Path,
    out: Path,
) -> subprocess.CompletedProcess:
    compiler = _compiler()
    assert compiler is not None
    built = subprocess.run(
        [
            compiler,
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-O2",
            f"-I{include_dir}",
            str(test_source),
            str(source),
            "-o",
            str(out),
        ],
        capture_output=True,
        text=True,
    )
    if built.returncode != 0:
        return built
    return subprocess.run([str(out)], capture_output=True, text=True)


class DisplayBoardAndHeaderSyncTest(unittest.TestCase):
    def setUp(self) -> None:
        self.board_data = tomllib.loads(BOARD.read_text(encoding="utf-8"))
        self.display = self.board_data["display"]
        self.facts = _macros(FACTS_HEADER)
        self.public = _macros(PUBLIC_HEADER)

    def test_repository_board_and_display_schema_valid(self) -> None:
        self.assertEqual(check.validate_board(ROOT), [])

    def test_public_constants_match_board_and_mainline_values(self) -> None:
        expected_protocol = {
            "DISPLAY_PANEL_DSI_DCS_SHORT_WRITE": 0x05,
            "DISPLAY_PANEL_DSI_DCS_SHORT_WRITE_PARAM": 0x15,
            "DISPLAY_PANEL_DSI_DCS_LONG_WRITE": 0x39,
            "DISPLAY_PANEL_DSI_VC_MAX": 3,
            "DISPLAY_PANEL_DSI_MAX_PAYLOAD": 0xFFFF,
            "DISPLAY_PANEL_DCS_ENTER_SLEEP_MODE": 0x10,
            "DISPLAY_PANEL_DCS_EXIT_SLEEP_MODE": 0x11,
            "DISPLAY_PANEL_DCS_SET_DISPLAY_OFF": 0x28,
            "DISPLAY_PANEL_DCS_SET_DISPLAY_ON": 0x29,
            "DISPLAY_PANEL_DCS_SET_DISPLAY_BRIGHTNESS": 0x51,
            "DISPLAY_PANEL_ROW_ALIGN_PIXELS": 32,
            "DISPLAY_PANEL_MDP_MAX_WIDTH": 0x3FFF,
            "DISPLAY_PANEL_MDP_MAX_HEIGHT": 0x3FFF,
            "DISPLAY_PANEL_MDP_MAX_YSTRIDE": 0xFFFF,
            "DISPLAY_PANEL_MAX_COMMANDS": 8,
            "DISPLAY_PANEL_MAX_COMMAND_DATA": 64,
        }
        for name, expected in expected_protocol.items():
            self.assertIn(name, self.public, msg=f"missing public macro {name}")
            self.assertEqual(
                _uint(self.public[name]),
                expected,
                msg=f"{name} does not match pinned MIPI/DSI/MDP protocol value",
            )
        self.assertEqual(
            _uint(self.public["DISPLAY_PANEL_DCS_SET_DISPLAY_BRIGHTNESS"]),
            int(self.display["dcs_brightness"], 16),
        )
        self.assertEqual(
            _uint(self.public["DISPLAY_PANEL_DCS_EXIT_SLEEP_MODE"]),
            int(self.display["dcs_sleep_out"], 16),
        )
        self.assertEqual(
            _uint(self.public["DISPLAY_PANEL_DCS_SET_DISPLAY_ON"]),
            int(self.display["dcs_display_on"], 16),
        )
        self.assertEqual(
            _uint(self.public["DISPLAY_PANEL_DCS_SET_DISPLAY_OFF"]),
            int(self.display["dcs_display_off"], 16),
        )
        self.assertEqual(
            _uint(self.public["DISPLAY_PANEL_DCS_ENTER_SLEEP_MODE"]),
            int(self.display["dcs_sleep_in"], 16),
        )

    def test_facts_header_matches_board_toml(self) -> None:
        self.assertEqual(_facts_sync_errors(self.display, self.facts), [])

    def test_pins_and_source_citations(self) -> None:
        pins = tomllib.loads(PINS.read_text(encoding="utf-8"))
        mainline = pins["mainline"]
        self.assertEqual(
            mainline["commit"], "adc218676eef25575469234709c2d87185ca223a"
        )
        for rel in REQUIRED_MAINLINE_PATHS:
            self.assertIn(
                rel, mainline["paths"], msg=f"missing pinned mainline display path: {rel}"
            )
        raphael = pins["raphael-dts"]
        self.assertEqual(
            raphael["commit"], "59220a048d04516e7fe1dfc094507930166a1e60"
        )
        for rel in REQUIRED_RAPHAEL_DTS_PATHS:
            self.assertIn(
                rel, raphael["paths"], msg=f"missing pinned raphael display DTS path: {rel}"
            )

        header_text = PUBLIC_HEADER.read_text(encoding="utf-8")
        readme_text = README.read_text(encoding="utf-8")
        source_text = SOURCE.read_text(encoding="utf-8")
        for snippet in (
            "include/video/mipi_display.h:95-96,104-105,128",
            "drivers/gpu/drm/drm_mipi_dsi.c:548-576",
            "drivers/gpu/drm/drm_mipi_dsi.c:885-913",
            "drivers/gpu/drm/drm_mipi_dsi.c:1413-1434",
            "drivers/gpu/drm/msm/msm_drv.h:525-530",
            "drivers/gpu/drm/msm/disp/dpu1/dpu_formats.c:16-17,259-263",
            "drivers/gpu/drm/msm/disp/dpu1/dpu_hw_sspp.c:472-497",
            "include/uapi/drm/drm_fourcc.h:189,193",
            "drivers/gpu/drm/drm_fourcc.c:197-199",
            "include/drm/drm_mipi_dsi.h:234-248",
        ):
            self.assertIn(
                snippet,
                header_text,
                msg=f"public header must cite pinned source {snippet}",
            )
        for snippet in (
            "drivers/gpu/drm/msm/dsi/dsi_host.c:548-591",
            "drivers/gpu/drm/msm/dsi/dsi_host.c:1696-1719",
            "drivers/gpu/drm/drm_modes.c:1288-1306",
            "dsi-panel-visionox-fhd-r66456-f11-cmd.dtsi",
            "dsi-panel-visionox-fhd-r66456-f11-cmd.dtsi:103",
        ):
            self.assertIn(snippet, readme_text, msg=f"README must cite {snippet}")
        self.assertIn("raphael-ios18-display-panel-module", source_text)
        self.assertIn("display_panel_validate_sequence", source_text)

    def test_module_is_pure_c11_without_libc_or_hardware_io(self) -> None:
        header_text = PUBLIC_HEADER.read_text(encoding="utf-8")
        source_text = SOURCE.read_text(encoding="utf-8")
        code_text = re.sub(r"/\*.*?\*/", "", source_text, flags=re.DOTALL)
        code_text = re.sub(r"//[^\n]*", "", code_text)
        header_includes = sorted(
            re.findall(r"^\s*#\s*include\s+<([^>]+)>", header_text, re.MULTILINE)
        )
        self.assertEqual(header_includes, ["stdbool.h", "stddef.h", "stdint.h"])
        self.assertEqual(
            re.findall(r"^\s*#\s*include\s+<([^>]+)>", source_text, re.MULTILINE),
            [],
        )
        for forbidden in (
            "malloc",
            "calloc",
            "realloc",
            "free(",
            "pthread",
            "IOKit",
            "ml_io",
            "memcpy",
            "memset",
            "stdio.h",
            "stdlib.h",
            "string.h",
        ):
            self.assertNotIn(
                forbidden,
                code_text,
                msg=f"portable display module must not use {forbidden}",
            )

    def test_c_host_test_baseline_passes(self) -> None:
        if _compiler() is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            result = _compile_and_run(
                MODULE_DIR / "include",
                SOURCE,
                HOST_TEST,
                work / "display_panel_host",
            )
            self.assertEqual(
                result.returncode,
                0,
                msg=f"baseline display_panel_host must pass:\n{result.stderr}",
            )
            self.assertIn("PASS", result.stdout)

    def test_facts_sync_detects_drift(self) -> None:
        mutated = dict(self.facts)
        mutated["DISPLAY_PANEL_FACT_BRIGHTNESS_MAX_LEVEL"] = "2047u"
        errors = _facts_sync_errors(self.display, mutated)
        self.assertTrue(
            any("BRIGHTNESS_MAX_LEVEL" in err for err in errors),
            msg="facts header brightness max drift must be detected",
        )
        mutated = dict(self.facts)
        mutated["DISPLAY_PANEL_FACT_WIDTH"] = "1079u"
        errors = _facts_sync_errors(self.display, mutated)
        self.assertTrue(
            any("FACT_WIDTH" in err for err in errors),
            msg="facts header width drift must be detected",
        )
        mutated = dict(self.facts)
        mutated["DISPLAY_PANEL_FACT_TE_ENABLED"] = "0u"
        errors = _facts_sync_errors(self.display, mutated)
        self.assertTrue(any("TE_ENABLED" in err for err in errors))


class DisplayBoardSchemaNegativeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.data = tomllib.loads(BOARD.read_text(encoding="utf-8"))

    def validate(self, data: dict) -> list[str]:
        return check.validate_board_data(data, ROOT)

    def test_missing_new_display_fields_fail(self) -> None:
        for field in (
            "brightness_min_level",
            "brightness_max_level",
            "brightness_remap_max_level",
            "reset_assert_ms",
            "reset_deassert_ms",
            "sleep_out_delay_ms",
            "sleep_in_delay_ms",
            "refresh_hz",
            "panel_clock_hz",
            "h_front_porch",
            "h_back_porch",
            "h_pulse_width",
            "v_front_porch",
            "v_back_porch",
            "v_pulse_width",
        ):
            with self.subTest(field=field):
                data = copy.deepcopy(self.data)
                del data["display"][field]
                errors = self.validate(data)
                self.assertTrue(
                    any(
                        f"[display].{field} must be a non-negative integer" in err
                        for err in errors
                    ),
                    errors,
                )
        data = copy.deepcopy(self.data)
        del data["display"]["te_enabled"]
        errors = self.validate(data)
        self.assertTrue(
            any("[display].te_enabled must be a boolean" in err for err in errors),
            errors,
        )

    def test_missing_new_display_sources_fail(self) -> None:
        for field in (
            "brightness_min_level",
            "brightness_max_level",
            "brightness_remap_max_level",
            "reset_assert_ms",
            "reset_deassert_ms",
            "sleep_out_delay_ms",
            "sleep_in_delay_ms",
            "refresh_hz",
            "panel_clock_hz",
            "h_front_porch",
            "h_back_porch",
            "h_pulse_width",
            "v_front_porch",
            "v_back_porch",
            "v_pulse_width",
            "te_enabled",
        ):
            with self.subTest(field=field):
                data = copy.deepcopy(self.data)
                del data["display"]["sources"][field]
                errors = self.validate(data)
                self.assertTrue(
                    any(
                        f"[display.sources] missing source for {field}" in err
                        for err in errors
                    ),
                    errors,
                )

    def test_display_timing_brightness_resolution_bounds_fail(self) -> None:
        cases = (
            ("brightness_min_level", 4096, "brightness_min_level must not exceed"),
            ("brightness_max_level", 0, "brightness_max_level must be > 0"),
            ("brightness_max_level", 0x10000, "out of u16 DCS range"),
            ("brightness_remap_max_level", 0x10000, "out of u16 DCS range"),
            ("reset_assert_ms", 0, "reset_assert_ms must be > 0"),
            ("reset_deassert_ms", 0, "reset_deassert_ms must be > 0"),
            ("sleep_out_delay_ms", 0, "sleep_out_delay_ms must be > 0"),
            ("sleep_in_delay_ms", 0, "sleep_in_delay_ms must be > 0"),
            ("refresh_hz", 0, "refresh_hz must be > 0"),
            ("panel_clock_hz", 0, "panel_clock_hz must be > 0"),
            ("h_pulse_width", 0, "h_pulse_width must be > 0"),
            ("v_pulse_width", 0, "v_pulse_width must be > 0"),
            ("dsi_lanes", 5, "dsi_lanes must be in 1..4"),
            ("dsi_lanes", 0, "dsi_lanes must be in 1..4"),
            ("bpp", 32, "bpp must be 16, 18 or 24"),
        )
        for field, value, expected in cases:
            with self.subTest(field=field, value=value):
                data = copy.deepcopy(self.data)
                data["display"][field] = value
                errors = self.validate(data)
                self.assertTrue(
                    any(expected in err for err in errors), errors
                )
        data = copy.deepcopy(self.data)
        data["display"]["resolution"] = [1080, 0x4000]
        errors = self.validate(data)
        self.assertTrue(
            any("resolution exceeds DPU max 0x3FFF" in err for err in errors),
            errors,
        )

    def test_display_dcs_opcode_bounds_and_sources_fail(self) -> None:
        data = copy.deepcopy(self.data)
        data["display"]["dcs_brightness"] = "0x151"
        errors = self.validate(data)
        self.assertTrue(
            any("dcs_brightness must fit in one DCS command byte" in err for err in errors),
            errors,
        )
        data = copy.deepcopy(self.data)
        data["display"]["dcs_sleep_out"] = data["display"]["dcs_display_on"]
        errors = self.validate(data)
        self.assertTrue(
            any("dcs_* opcodes must be distinct" in err for err in errors), errors
        )
        data = copy.deepcopy(self.data)
        data["display"]["sources"]["refresh_hz"] = (
            "linux:mainline:drivers/gpu/drm/msm/not-pinned.c:1"
        )
        errors = self.validate(data)
        self.assertTrue(
            any(
                "Linux path not listed in pins/linux-reference.toml" in err
                for err in errors
            ),
            errors,
        )

    def test_unpinned_board_source_fails_on_temp_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "boards" / "raphael").mkdir(parents=True)
            shutil.copy2(BOARD, root / "boards" / "raphael" / "board.toml")
            shutil.copytree(ROOT / "pins", root / "pins")
            pins_path = root / "pins" / "linux-reference.toml"
            pins_text = pins_path.read_text(encoding="utf-8")
            needle = (
                '  "arch/arm64/boot/dts/qcom/xiaomi/overlay/common/display/'
                'dsi-panel-visionox-fhd-r66456-f11-cmd.dtsi",\n'
            )
            self.assertIn(needle, pins_text)
            pins_path.write_text(pins_text.replace(needle, "", 1), encoding="utf-8")
            errors = check.validate_board(root)
            self.assertTrue(
                any(
                    "[display.sources].panel" in err
                    and "Linux path not listed in pins/linux-reference.toml" in err
                    for err in errors
                ),
                errors,
            )


class DisplayModuleWiringTest(unittest.TestCase):
    def test_module_contract_and_manifest_wiring(self) -> None:
        self.assertEqual(contract.validate_modules(ROOT), [])
        modules = tomllib.loads(MODULES.read_text(encoding="utf-8"))["profiles"]
        for profile in ("daily", "debug", "recovery"):
            self.assertIn(
                "protocol/display-panel",
                modules[profile],
                msg=f"display-panel module must be enabled in {profile} profile",
            )
        enabled = {info.path: info for info in contract.enabled_module_specs(ROOT)}
        self.assertIn("protocol/display-panel", enabled)
        data = json.loads(MODULE_JSON.read_text(encoding="utf-8"))
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["name"], "display_panel")
        self.assertEqual(data["subsystem"], "display")
        self.assertEqual(data["depends"], [])
        self.assertEqual(data["sources"], ["src/display_panel.c"])
        self.assertEqual(
            data["exports"],
            ["include/display_panel.h", "include/display_panel_facts.h"],
        )
        self.assertEqual(data["link_check"]["symbol"], "display_panel_validate_sequence")
        self.assertEqual(
            data["link_check"]["marker"], "raphael-ios18-display-panel-module"
        )
        self.assertEqual(len(data["tests"]), 1)
        self.assertEqual(data["tests"][0]["name"], "display_panel_host")

        manifest = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema_version"], 1)
        self.assertEqual(manifest["name"], "display")
        self.assertIn(manifest["status"], ("porting", "todo"))
        self.assertIn("platform", manifest["depends"])
        self.assertIn("protocol/display-panel", manifest["modules"])
        self.assertIn(
            "drivers/protocol/display-panel/tests/test_display_panel.c",
            manifest["host_tests"],
        )
        self.assertIn("tests/test_display_panel.py", manifest["host_tests"])
        self.assertEqual(manifest["device_smoke"], [])
        self.assertEqual(manifest["boot_args"], [])
        self.assertEqual(manifest["evidence"], [])
        self.assertTrue(manifest["next_action"].strip())
        self.assertTrue(manifest["limits"])

    def test_no_duplicate_board_constants_in_public_api(self) -> None:
        header_text = PUBLIC_HEADER.read_text(encoding="utf-8")
        for literal in ("1080", "2340", "4095", "2047", "1100000000"):
            self.assertNotIn(
                literal,
                header_text,
                msg=f"board fact {literal} must live in facts header/board.toml, not public API",
            )


class DisplayMutationTest(unittest.TestCase):
    def _baseline_compiles(self) -> bool:
        return _compiler() is not None

    def _mutate_source(
        self, old: str, new: str, defect: str
    ) -> None:
        if not self._baseline_compiles():
            self.skipTest("no host C compiler available")
        source_text = SOURCE.read_text(encoding="utf-8")
        self.assertIn(old, source_text, msg=f"mutation anchor not found for {defect}")
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            include = work / "include"
            src = work / "src"
            tests = work / "tests"
            shutil.copytree(MODULE_DIR / "include", include)
            shutil.copytree(MODULE_DIR / "src", src)
            shutil.copytree(MODULE_DIR / "tests", tests)
            baseline = _compile_and_run(
                include, src / "display_panel.c", tests / "test_display_panel.c",
                work / "baseline",
            )
            self.assertEqual(
                baseline.returncode, 0, msg=f"baseline failed:\n{baseline.stderr}"
            )
            (src / "display_panel.c").write_text(
                source_text.replace(old, new, 1), encoding="utf-8"
            )
            mutated = _compile_and_run(
                include, src / "display_panel.c", tests / "test_display_panel.c",
                work / "mutated",
            )
            self.assertNotEqual(
                mutated.returncode,
                0,
                msg=f"display_panel_host must fail when {defect}",
            )
            self.assertIn(
                "FAIL:",
                mutated.stderr,
                msg=f"mutation for {defect} must fail at runtime assertion:\n{mutated.stderr}",
            )

    def test_mutation_accepts_wrong_short_write_length(self) -> None:
        self._mutate_source(
            "    case DISPLAY_PANEL_DSI_DCS_SHORT_WRITE:\n"
            "        if (command->data_len != 1u) {\n"
            "            return DISPLAY_PANEL_ERR_COMMAND_LENGTH;\n"
            "        }\n"
            "        break;\n",
            "    case DISPLAY_PANEL_DSI_DCS_SHORT_WRITE:\n"
            "        break;\n",
            "wrong short-write length is accepted",
        )

    def test_mutation_accepts_unsupported_packet_type(self) -> None:
        self._mutate_source(
            "    default:\n"
            "        return DISPLAY_PANEL_ERR_UNSUPPORTED_COMMAND;\n"
            "    }\n",
            "    default:\n"
            "        break;\n"
            "    }\n",
            "unsupported DSI packet type is accepted",
        )

    def test_mutation_drops_brightness_limit(self) -> None:
        self._mutate_source(
            "    if (!brightness_level_valid(facts, level)) {\n"
            "        return DISPLAY_PANEL_ERR_BRIGHTNESS_RANGE;\n"
            "    }\n",
            "    (void)brightness_level_valid(facts, level);\n",
            "brightness above/facts max is accepted",
        )

    def test_mutation_swaps_brightness_byte_order(self) -> None:
        self._mutate_source(
            "    command.data[1] = (uint8_t)((level >> 8) & 0xFFu);\n"
            "    command.data[2] = (uint8_t)(level & 0xFFu);\n",
            "    command.data[1] = (uint8_t)(level & 0xFFu);\n"
            "    command.data[2] = (uint8_t)((level >> 8) & 0xFFu);\n",
            "DCS 0x51 byte order is little-endian",
        )

    def test_mutation_accepts_short_sleep_wait(self) -> None:
        self._mutate_source(
            "            if (command->wait_ms < facts->sleep_out_delay_ms) {\n"
            "                return DISPLAY_PANEL_ERR_TIMING;\n"
            "            }\n",
            "            (void)command->wait_ms;\n",
            "sleep-out wait shorter than panel delay is accepted",
        )

    def test_mutation_accepts_wrong_sequence_order(self) -> None:
        self._mutate_source(
            "        if (!(index_brightness < index_sleep_out &&\n"
            "              index_sleep_out < index_display_on)) {\n",
            "        if (index_brightness < 0 || index_display_on < 0) {\n",
            "display-on before sleep-out ordering is accepted",
        )

    def test_mutation_drops_row_alignment(self) -> None:
        self._mutate_source(
            "    aligned_width = ((config->width + DISPLAY_PANEL_ROW_ALIGN_PIXELS - 1u) /\n"
            "                     DISPLAY_PANEL_ROW_ALIGN_PIXELS) *\n"
            "                    DISPLAY_PANEL_ROW_ALIGN_PIXELS;\n",
            "    aligned_width = config->width;\n",
            "MDP 32-pixel row alignment requirement is dropped",
        )

    def test_mutation_accepts_resolution_mismatch(self) -> None:
        self._mutate_source(
            "        config->height > DISPLAY_PANEL_MDP_MAX_HEIGHT ||\n"
            "        config->width != facts->width || config->height != facts->height) {\n",
            "        config->height > DISPLAY_PANEL_MDP_MAX_HEIGHT) {\n",
            "scanout resolution different from panel facts is accepted",
        )

    def test_mutation_drops_te_refresh_requirement(self) -> None:
        self._mutate_source(
            "    if (facts->te_enabled && config->refresh_mode != DISPLAY_PANEL_REFRESH_TE) {\n"
            "        return DISPLAY_PANEL_ERR_REFRESH_MODE;\n"
            "    }\n",
            "    (void)facts->te_enabled;\n",
            "continuous refresh accepted when panel TE is enabled",
        )


if __name__ == "__main__":
    unittest.main()
