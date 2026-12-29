"""Host tests for the T-M2-07 touch portable core and board touch facts.

These tests catch:
  - drift between boards/raphael/board.toml [touch], the mirrored facts
    header and public protocol constants/fixture sanity;
  - missing/unpinned Linux sources or missing source citations in the module;
  - missing board schema validation for touch bus/clock/GPIO/timing fields and
    missing sources or invalid bounds;
  - wrong module/manifest/modules.toml wiring or libc/IOKit dependencies;
  - a C host test that silently passes on accepted wrong config length/bad
    checksums/bad package metadata/frame length/count/checksum/state/bounds,
    wrong transform or key mapping.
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
MODULE_DIR = ROOT / "drivers" / "protocol" / "touch-core"
PUBLIC_HEADER = MODULE_DIR / "include" / "touch_core.h"
FACTS_HEADER = MODULE_DIR / "include" / "touch_core_facts.h"
SOURCE = MODULE_DIR / "src" / "touch_core.c"
HOST_TEST = MODULE_DIR / "tests" / "test_touch_core.c"
FIXTURES = MODULE_DIR / "tests" / "touch_core_fixtures.h"
README = MODULE_DIR / "README.md"
MODULE_JSON = MODULE_DIR / "module.json"
BOARD = ROOT / "boards" / "raphael" / "board.toml"
MODULES = ROOT / "boards" / "raphael" / "modules.toml"
MANIFEST = ROOT / "kernel" / "subsystems" / "touch" / "manifest.toml"
PINS = ROOT / "pins" / "linux-reference.toml"

CHECK_LOADER = importlib.machinery.SourceFileLoader(
    "raphael_check_touch", str(ROOT / "tools" / "check")
)
CHECK_SPEC = importlib.util.spec_from_loader(CHECK_LOADER.name, CHECK_LOADER)
assert CHECK_SPEC is not None
check = importlib.util.module_from_spec(CHECK_SPEC)
sys.modules[CHECK_LOADER.name] = check
CHECK_LOADER.exec_module(check)

CONTRACT_LOADER = importlib.machinery.SourceFileLoader(
    "raphael_module_contract_touch", str(ROOT / "kernel" / "module_contract.py")
)
CONTRACT_SPEC = importlib.util.spec_from_loader(CONTRACT_LOADER.name, CONTRACT_LOADER)
assert CONTRACT_SPEC is not None
contract = importlib.util.module_from_spec(CONTRACT_SPEC)
sys.modules[CONTRACT_LOADER.name] = contract
CONTRACT_LOADER.exec_module(contract)

MACRO_RE = re.compile(r"^#define[ \t]+([A-Z0-9_]+)[ \t]+([^\r\n]+?)[ \t]*$", re.MULTILINE)

TOUCH_FACT_STRING_MAP = {
    "TOUCH_CORE_FACT_IC": "ic",
    "TOUCH_CORE_FACT_COMPATIBLE": "compatible",
    "TOUCH_CORE_FACT_I2C_BUS": "i2c_bus",
    "TOUCH_CORE_FACT_I2C_BASE": "i2c_base",
    "TOUCH_CORE_FACT_I2C_SIZE": "i2c_size",
    "TOUCH_CORE_FACT_I2C_COMPATIBLE": "i2c_compatible",
    "TOUCH_CORE_FACT_I2C_CLOCK": "i2c_clock",
    "TOUCH_CORE_FACT_CFG_NAME": "cfg_name",
    "TOUCH_CORE_FACT_FW_NAME": "fw_name",
    "TOUCH_CORE_FACT_SENSOR0_LIMIT_NAME": "sensor0_limit_name",
    "TOUCH_CORE_FACT_SENSOR1_LIMIT_NAME": "sensor1_limit_name",
}
TOUCH_FACT_INT_MAP = {
    "TOUCH_CORE_FACT_I2C_ADDR": "i2c_addr",
    "TOUCH_CORE_FACT_I2C_CLOCK_HZ": "i2c_clock_hz",
    "TOUCH_CORE_FACT_I2C_IRQ_GIC_SPI": "i2c_irq_gic_spi",
    "TOUCH_CORE_FACT_I2C_MAX_TRANSFER": "i2c_max_transfer",
    "TOUCH_CORE_FACT_REGISTER_ADDR_BYTES": "register_addr_bytes",
    "TOUCH_CORE_FACT_RESET_GPIO": "reset_gpio",
    "TOUCH_CORE_FACT_IRQ_GPIO": "irq_gpio",
    "TOUCH_CORE_FACT_VDD_GPIO": "vdd_gpio",
    "TOUCH_CORE_FACT_AVDD_GPIO": "avdd_gpio",
    "TOUCH_CORE_FACT_IRQ_FLAGS": "irq_flags",
    "TOUCH_CORE_FACT_VTOUCH_LOAD": "vtouch_load",
    "TOUCH_CORE_FACT_PANEL_MAX_ID": "panel_max_id",
    "TOUCH_CORE_FACT_PANEL_MAX_X": "panel_max_x",
    "TOUCH_CORE_FACT_PANEL_MAX_Y": "panel_max_y",
    "TOUCH_CORE_FACT_PANEL_MAX_W": "panel_max_w",
    "TOUCH_CORE_FACT_PANEL_MAX_P": "panel_max_p",
    "TOUCH_CORE_FACT_PANEL_MAX_FOD": "panel_max_fod",
    "TOUCH_CORE_FACT_POWER_ON_DELAY_US": "power_on_delay_us",
    "TOUCH_CORE_FACT_POWER_OFF_DELAY_US": "power_off_delay_us",
    "TOUCH_CORE_FACT_RESET_ASSERT_US": "reset_assert_us",
    "TOUCH_CORE_FACT_RESET_RELEASE_MS": "reset_release_ms",
    "TOUCH_CORE_FACT_RESET_ASSERT_LEVEL": "reset_assert_level",
    "TOUCH_CORE_FACT_RESET_RELEASE_LEVEL": "reset_release_level",
    "TOUCH_CORE_FACT_IRQ_GPIO_INIT_LEVEL": "irq_gpio_init_level",
    "TOUCH_CORE_FACT_PINCTRL_ACTIVE_DRIVE_STRENGTH": "pinctrl_active_drive_strength",
    "TOUCH_CORE_FACT_PINCTRL_SUSPEND_INT_DRIVE_STRENGTH": "pinctrl_suspend_int_drive_strength",
    "TOUCH_CORE_FACT_PINCTRL_SUSPEND_RESET_DRIVE_STRENGTH": "pinctrl_suspend_reset_drive_strength",
}
TOUCH_FACT_BOOL_MAP = {
    "TOUCH_CORE_FACT_PINCTRL_ACTIVE_BIAS_PULL_UP": "pinctrl_active_bias_pull_up",
    "TOUCH_CORE_FACT_PINCTRL_SUSPEND_INT_INPUT_ENABLE": "pinctrl_suspend_int_input_enable",
    "TOUCH_CORE_FACT_PINCTRL_SUSPEND_RESET_BIAS_DISABLE": "pinctrl_suspend_reset_bias_disable",
    "TOUCH_CORE_FACT_PINCTRL_SUSPEND_RESET_OUTPUT_HIGH": "pinctrl_suspend_reset_output_high",
}

REQUIRED_MAINLINE_PATHS = (
    "drivers/input/touchscreen/goodix.c",
    "drivers/i2c/busses/i2c-qcom-geni.c",
    "arch/arm64/boot/dts/qcom/sm8150.dtsi",
)
REQUIRED_RAPHAEL_DTS_PATHS = (
    "arch/arm64/boot/dts/qcom/xiaomi/overlay/raphael/raphael-sm8150.dtsi",
    "arch/arm64/boot/dts/qcom/xiaomi/overlay/raphael/raphael-pinctrl.dtsi",
    "drivers/input/touchscreen/xiaomi/goodix_driver_gt9886/goodix_ts_core.h",
    "drivers/input/touchscreen/xiaomi/goodix_driver_gt9886/goodix_ts_core.c",
    "drivers/input/touchscreen/xiaomi/goodix_driver_gt9886/goodix_ts_i2c.c",
    "drivers/input/touchscreen/xiaomi/goodix_driver_gt9886/goodix_cfg_bin.h",
    "drivers/input/touchscreen/xiaomi/goodix_driver_gt9886/goodix_cfg_bin.c",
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


def _string_macro(value: str) -> str:
    value = value.strip()
    assert value.startswith('"') and value.endswith('"'), value
    return value[1:-1]


def _facts_sync_errors(touch: dict, facts: dict[str, str]) -> list[str]:
    errors: list[str] = []
    for macro, field in TOUCH_FACT_STRING_MAP.items():
        if macro not in facts:
            errors.append(f"missing {macro}")
            continue
        if _string_macro(facts[macro]) != touch.get(field):
            errors.append(
                f"{macro}={facts[macro]} drifted from board [touch].{field}={touch.get(field)!r}"
            )
    for macro, field in TOUCH_FACT_INT_MAP.items():
        if macro not in facts:
            errors.append(f"missing {macro}")
            continue
        expected = _parse_value(touch[field])
        actual = _uint(facts[macro])
        if actual != expected:
            errors.append(
                f"{macro}={facts[macro]} drifted from board [touch].{field}={expected}"
            )
    for macro, field in TOUCH_FACT_BOOL_MAP.items():
        if macro not in facts:
            errors.append(f"missing {macro}")
            continue
        expected = 1 if touch.get(field) else 0
        if _uint(facts[macro]) != expected:
            errors.append(
                f"{macro}={facts[macro]} drifted from board [touch].{field}={touch.get(field)!r}"
            )
    return errors


def _extract_c_array(name: str) -> bytes:
    text = FIXTURES.read_text(encoding="utf-8")
    match = re.search(
        rf"static const uint8_t {name}\[\d+\] = \{{(.*?)\}};", text, re.DOTALL
    )
    assert match is not None, name
    return bytes(int(part, 16) for part in re.findall(r"0x([0-9a-fA-F]{2})", match.group(1)))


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


class TouchBoardAndHeaderSyncTest(unittest.TestCase):
    def setUp(self) -> None:
        self.board_data = tomllib.loads(BOARD.read_text(encoding="utf-8"))
        self.touch = self.board_data["touch"]
        self.facts = _macros(FACTS_HEADER)
        self.public = _macros(PUBLIC_HEADER)

    def test_repository_board_and_touch_schema_valid(self) -> None:
        self.assertEqual(check.validate_board(ROOT), [])

    def test_public_constants_match_protocol_values(self) -> None:
        expected = {
            "TOUCH_CORE_GT9886_CFG_LEN": 784,
            "TOUCH_CORE_CFG_MAX_LEN": 1024,
            "TOUCH_CORE_CFG_HEAD_LEN": 4,
            "TOUCH_CORE_CFG_BAG_NUM_INDEX": 2,
            "TOUCH_CORE_CFG_BAG_START_INDEX": 4,
            "TOUCH_CORE_CFG_BIN_HEAD_LEN": 16,
            "TOUCH_CORE_CFG_BIN_VERSION_START_INDEX": 5,
            "TOUCH_CORE_CFG_BIN_OFFSET_LEN": 2,
            "TOUCH_CORE_CFG_PKG_CONST_INFO_LEN": 56,
            "TOUCH_CORE_CFG_PKG_REG_INFO_LEN": 65,
            "TOUCH_CORE_CFG_PKG_MAX": 4,
            "TOUCH_CORE_CFG_TYPE_NORMAL": 0x01,
            "TOUCH_CORE_CFG_TYPE_HIGH_SENSE": 0x03,
            "TOUCH_CORE_VERSION_MAX_LEN": 255,
            "TOUCH_CORE_PID_MAX_LEN": 8,
            "TOUCH_CORE_VID_MAX_LEN": 8,
            "TOUCH_CORE_MAX_SENSOR_ID": 5,
            "TOUCH_CORE_MAX_CONTACTS": 10,
            "TOUCH_CORE_CONTACT_SIZE": 8,
            "TOUCH_CORE_MAX_KEYS": 3,
            "TOUCH_CORE_EVENT_TOUCH": 0x80,
            "TOUCH_CORE_EVENT_REQUEST": 0x40,
            "TOUCH_CORE_EVENT_GESTURE": 0x20,
            "TOUCH_CORE_EVENT_HOTKNOT": 0x10,
            "TOUCH_CORE_STATE_COUNT_MASK": 0x0F,
            "TOUCH_CORE_STATE_HAVE_KEY": 0x10,
            "TOUCH_CORE_FRAME_HEADER_SIZE": 2,
            "TOUCH_CORE_FRAME_TRAILER_SIZE": 2,
            "TOUCH_CORE_FRAME_MAX_SIZE": 84,
        }
        for name, value in expected.items():
            self.assertIn(name, self.public, msg=f"missing public macro {name}")
            self.assertEqual(
                _uint(self.public[name]),
                value,
                msg=f"{name} does not match pinned GT9886 protocol value",
            )
        self.assertEqual(self.touch["compatible"], "goodix,gt9889")
        self.assertEqual(self.touch["i2c_addr"], 0x5D)

    def test_facts_header_matches_board_toml(self) -> None:
        self.assertEqual(_facts_sync_errors(self.touch, self.facts), [])

    def test_pins_and_source_citations(self) -> None:
        pins = tomllib.loads(PINS.read_text(encoding="utf-8"))
        mainline = pins["mainline"]
        self.assertEqual(
            mainline["commit"], "adc218676eef25575469234709c2d87185ca223a"
        )
        for rel in REQUIRED_MAINLINE_PATHS:
            self.assertIn(
                rel, mainline["paths"], msg=f"missing pinned mainline touch path: {rel}"
            )
        raphael = pins["raphael-dts"]
        self.assertEqual(
            raphael["commit"], "59220a048d04516e7fe1dfc094507930166a1e60"
        )
        for rel in REQUIRED_RAPHAEL_DTS_PATHS:
            self.assertIn(
                rel, raphael["paths"], msg=f"missing pinned raphael touch path: {rel}"
            )

        header_text = PUBLIC_HEADER.read_text(encoding="utf-8")
        readme_text = README.read_text(encoding="utf-8")
        source_text = SOURCE.read_text(encoding="utf-8")
        for snippet in (
            "drivers/input/touchscreen/goodix.c",
            "34-36, 43-44, 402-415, 440-456",
            "goodix_ts_i2c.c:32,2176-2181",
            "goodix_ts_i2c.c:1016-1101",
            "goodix_ts_i2c.c:1747-1811",
            "goodix_ts_i2c.c:1581-1597",
            "goodix_ts_core.h:76-79",
            "goodix_ts_core.h:62",
        ):
            self.assertIn(
                snippet,
                header_text,
                msg=f"public header must cite pinned source {snippet}",
            )
        for snippet in (
            "i2c-qcom-geni.c:149-153,796-801",
            "goodix_ts_i2c.c:1483-1486",
            "goodix_ts_core.c:1164-1165",
            "raphael-pinctrl.dtsi:206-249",
            "firmware/goodix_gt9886_cfg_f11.bin.ihex",
        ):
            self.assertIn(snippet, readme_text, msg=f"README must cite {snippet}")
        self.assertIn("raphael-ios18-touch-core-module", source_text)
        self.assertIn("touch_core_parse_frame", source_text)

    def test_module_is_pure_c11_without_libc_or_hardware_io(self) -> None:
        header_text = PUBLIC_HEADER.read_text(encoding="utf-8")
        source_text = SOURCE.read_text(encoding="utf-8")
        code_text = re.sub(r"/\*.*?\*/", "", source_text, flags=re.DOTALL)
        code_text = re.sub(r"//[^\n]*", "", code_text)
        header_includes = sorted(
            re.findall(r"^\s*#\s*include\s+<([^>]+)>", header_text, re.MULTILINE)
        )
        self.assertEqual(
            header_includes, ["stdbool.h", "stddef.h", "stdint.h"]
        )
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
                msg=f"portable touch module must not use {forbidden}",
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
                work / "touch_core_host",
            )
            self.assertEqual(
                result.returncode,
                0,
                msg=f"baseline touch_core_host must pass:\n{result.stderr}",
            )
            self.assertIn("PASS", result.stdout)

    def test_freestanding_arm64_object_marker_and_symbol(self) -> None:
        clang = shutil.which("clang")
        if clang is None:
            self.skipTest("clang for aarch64-none-elf not available")
        with tempfile.TemporaryDirectory() as tmp:
            obj = Path(tmp) / "touch_core.arm64.o"
            result = subprocess.run(
                [
                    clang,
                    "--target=aarch64-none-elf",
                    "-ffreestanding",
                    "-fno-builtin",
                    "-fno-stack-protector",
                    "-std=c11",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-O2",
                    f"-I{MODULE_DIR / 'include'}",
                    "-c",
                    str(SOURCE),
                    "-o",
                    str(obj),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(
                result.returncode,
                0,
                msg=f"aarch64-none-elf compile failed:\n{result.stderr}",
            )
            raw = obj.read_bytes()
            self.assertIn(b"touch_core_parse_frame", raw)
            self.assertIn(b"raphael-ios18-touch-core-module", raw)
            nm = shutil.which("llvm-nm") or shutil.which("nm")
            if nm is not None:
                symbols = subprocess.run(
                    [nm, "-u", str(obj)], capture_output=True, text=True
                )
                self.assertEqual(
                    symbols.returncode,
                    0,
                    msg=symbols.stderr,
                )
                self.assertEqual(
                    [line for line in symbols.stdout.splitlines() if line.strip()],
                    [],
                    msg="freestanding portable object must have no undefined symbols",
                )

    def test_synthetic_fixtures_are_self_consistent(self) -> None:
        cfg = _extract_c_array("TOUCH_CORE_TEST_CFG")
        self.assertEqual(len(cfg), 784)
        self.assertEqual(sum(cfg[:4]) & 0xFF, 0)
        start = 4
        for _ in range(cfg[2]):
            end = start + cfg[start + 1] + 3
            self.assertLessEqual(end, len(cfg))
            self.assertEqual(sum(cfg[start:end]) & 0xFF, 0)
            start = end
        self.assertEqual(start, 784)
        blob = _extract_c_array("TOUCH_CORE_TEST_CFG_BIN")
        self.assertEqual(len(blob), 1830)
        self.assertEqual(int.from_bytes(blob[:4], "little"), 1830)
        self.assertEqual(sum(blob[5:]) & 0xFF, blob[4])
        frame = _extract_c_array("TOUCH_CORE_TEST_FRAME_TWO_FINGERS")
        self.assertEqual(len(frame), 20)
        self.assertEqual(sum(frame) & 0xFF, 0)
        key_frame = _extract_c_array("TOUCH_CORE_TEST_FRAME_KEY")
        self.assertEqual(len(key_frame), 12)
        self.assertEqual(sum(key_frame) & 0xFF, 0)
        release = _extract_c_array("TOUCH_CORE_TEST_FRAME_RELEASE")
        self.assertEqual(len(release), 4)
        self.assertEqual(sum(release) & 0xFF, 0)

    def test_facts_sync_detects_drift(self) -> None:
        mutated = dict(self.facts)
        mutated["TOUCH_CORE_FACT_PANEL_MAX_X"] = "1080u"
        errors = _facts_sync_errors(self.touch, mutated)
        self.assertTrue(
            any("PANEL_MAX_X" in err for err in errors),
            msg="facts header panel max x drift must be detected",
        )
        mutated = dict(self.facts)
        mutated["TOUCH_CORE_FACT_I2C_CLOCK_HZ"] = "400000u"
        errors = _facts_sync_errors(self.touch, mutated)
        self.assertTrue(any("I2C_CLOCK_HZ" in err for err in errors))
        mutated = dict(self.facts)
        mutated["TOUCH_CORE_FACT_CFG_NAME"] = '"other.bin"'
        errors = _facts_sync_errors(self.touch, mutated)
        self.assertTrue(any("CFG_NAME" in err for err in errors))
        mutated = dict(self.facts)
        mutated["TOUCH_CORE_FACT_PINCTRL_ACTIVE_BIAS_PULL_UP"] = "0u"
        errors = _facts_sync_errors(self.touch, mutated)
        self.assertTrue(any("BIAS_PULL_UP" in err for err in errors))


class TouchBoardSchemaNegativeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.data = tomllib.loads(BOARD.read_text(encoding="utf-8"))

    def validate(self, data: dict) -> list[str]:
        return check.validate_board_data(data, ROOT)

    def test_missing_new_touch_fields_fail(self) -> None:
        cases = (
            ("i2c_size", "hex string"),
            ("i2c_compatible", "non-empty string"),
            ("i2c_clock", "non-empty string"),
            ("i2c_clock_hz", "non-negative integer"),
            ("i2c_irq_gic_spi", "non-negative integer"),
            ("i2c_max_transfer", "non-negative integer"),
            ("register_addr_bytes", "non-negative integer"),
            ("irq_flags", "non-negative integer"),
            ("vtouch_load", "non-negative integer"),
            ("panel_max_id", "non-negative integer"),
            ("panel_max_w", "non-negative integer"),
            ("panel_max_p", "non-negative integer"),
            ("panel_max_fod", "non-negative integer"),
            ("reset_assert_us", "non-negative integer"),
            ("reset_release_ms", "non-negative integer"),
            ("reset_assert_level", "non-negative integer"),
            ("reset_release_level", "non-negative integer"),
            ("irq_gpio_init_level", "non-negative integer"),
            ("pinctrl_active_drive_strength", "non-negative integer"),
            ("pinctrl_suspend_int_drive_strength", "non-negative integer"),
            ("pinctrl_suspend_reset_drive_strength", "non-negative integer"),
            ("sensor0_limit_name", "non-empty string"),
            ("sensor1_limit_name", "non-empty string"),
        )
        for field, message in cases:
            with self.subTest(field=field):
                data = copy.deepcopy(self.data)
                del data["touch"][field]
                errors = self.validate(data)
                self.assertTrue(
                    any(f"[touch].{field} must be a {message}" in e for e in errors),
                    (field, errors),
                )
        for field in (
            "pinctrl_active_bias_pull_up",
            "pinctrl_suspend_int_input_enable",
            "pinctrl_suspend_reset_bias_disable",
            "pinctrl_suspend_reset_output_high",
        ):
            with self.subTest(field=field):
                data = copy.deepcopy(self.data)
                del data["touch"][field]
                errors = self.validate(data)
                self.assertTrue(
                    any(f"[touch].{field} must be a boolean" in e for e in errors),
                    (field, errors),
                )

    def test_missing_new_touch_sources_fail(self) -> None:
        for field in (
            "i2c_size",
            "i2c_compatible",
            "i2c_clock",
            "i2c_clock_hz",
            "i2c_irq_gic_spi",
            "i2c_max_transfer",
            "register_addr_bytes",
            "irq_flags",
            "vtouch_load",
            "panel_max_id",
            "panel_max_w",
            "panel_max_p",
            "panel_max_fod",
            "sensor0_limit_name",
            "sensor1_limit_name",
            "reset_assert_us",
            "reset_release_ms",
            "reset_assert_level",
            "reset_release_level",
            "irq_gpio_init_level",
            "pinctrl_active_drive_strength",
            "pinctrl_active_bias_pull_up",
            "pinctrl_suspend_int_drive_strength",
            "pinctrl_suspend_int_input_enable",
            "pinctrl_suspend_reset_drive_strength",
            "pinctrl_suspend_reset_bias_disable",
            "pinctrl_suspend_reset_output_high",
        ):
            with self.subTest(field=field):
                data = copy.deepcopy(self.data)
                del data["touch"]["sources"][field]
                errors = self.validate(data)
                self.assertTrue(
                    any(
                        f"[touch.sources] missing source for {field}" in e
                        for e in errors
                    ),
                    (field, errors),
                )

    def test_touch_bounds_and_relations_fail(self) -> None:
        cases = (
            ("i2c_clock_hz", 12345, "GENI I2C clock map"),
            ("i2c_max_transfer", 0, "i2c_max_transfer must be > 0"),
            ("register_addr_bytes", 1, "register_addr_bytes must be 2"),
            ("panel_max_id", 11, "panel_max_id must not exceed 10"),
            ("panel_max_id", 0, "panel_max_id must be > 0"),
            ("panel_max_w", 256, "panel_max_w must fit in one byte"),
            ("panel_max_p", 0, "panel_max_p must be > 0"),
            ("panel_max_fod", 256, "panel_max_fod must fit in one byte"),
            ("reset_assert_us", 0, "reset_assert_us must be > 0"),
            ("reset_release_ms", 0, "reset_release_ms must be > 0"),
            ("reset_assert_level", 2, "reset_assert_level must be 0 or 1"),
            ("reset_release_level", 2, "reset_release_level must be 0 or 1"),
            ("irq_gpio_init_level", 2, "irq_gpio_init_level must be 0 or 1"),
            ("pinctrl_active_drive_strength", 0, "pinctrl_active_drive_strength must be > 0"),
            ("pinctrl_suspend_int_drive_strength", 0, "pinctrl_suspend_int_drive_strength must be > 0"),
            ("pinctrl_suspend_reset_drive_strength", 0, "pinctrl_suspend_reset_drive_strength must be > 0"),
        )
        for field, value, expected in cases:
            with self.subTest(field=field, value=value):
                data = copy.deepcopy(self.data)
                data["touch"][field] = value
                errors = self.validate(data)
                self.assertTrue(any(expected in e for e in errors), (field, errors))

        data = copy.deepcopy(self.data)
        data["touch"]["reset_release_level"] = 0
        errors = self.validate(data)
        self.assertTrue(
            any("reset_assert_level must differ" in e for e in errors), errors
        )
        data = copy.deepcopy(self.data)
        data["touch"]["avdd_gpio"] = data["touch"]["vdd_gpio"]
        errors = self.validate(data)
        self.assertTrue(
            any("reset/irq/vdd/avdd GPIO numbers must be distinct" in e for e in errors),
            errors,
        )
        data = copy.deepcopy(self.data)
        data["touch"]["i2c_size"] = "0x0"
        errors = self.validate(data)
        self.assertTrue(any("i2c_size must be > 0" in e for e in errors), errors)
        data = copy.deepcopy(self.data)
        data["touch"]["i2c_base"] = "0xfffff000"
        data["touch"]["i2c_size"] = "0x4000"
        errors = self.validate(data)
        self.assertTrue(any("i2c_base+i2c_size exceeds 32-bit range" in e for e in errors), errors)

    def test_touch_bad_source_fails(self) -> None:
        data = copy.deepcopy(self.data)
        data["touch"]["sources"]["i2c_clock_hz"] = (
            "linux:mainline:drivers/i2c/busses/not-pinned.c:1"
        )
        errors = self.validate(data)
        self.assertTrue(
            any("Linux path not listed in pins/linux-reference.toml" in e for e in errors),
            errors,
        )
        data = copy.deepcopy(self.data)
        data["touch"]["sources"]["irq_flags"] = "not-a-source"
        errors = self.validate(data)
        self.assertTrue(
            any("invalid source reference format" in e for e in errors), errors
        )

    def test_unpinned_pinctrl_source_fails_on_temp_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "boards" / "raphael").mkdir(parents=True)
            shutil.copy2(BOARD, root / "boards" / "raphael" / "board.toml")
            shutil.copytree(ROOT / "pins", root / "pins")
            pins_path = root / "pins" / "linux-reference.toml"
            pins_text = pins_path.read_text(encoding="utf-8")
            needle = (
                '  "arch/arm64/boot/dts/qcom/xiaomi/overlay/raphael/'
                'raphael-pinctrl.dtsi",\n'
            )
            self.assertIn(needle, pins_text)
            pins_path.write_text(pins_text.replace(needle, "", 1), encoding="utf-8")
            errors = check.validate_board(root)
            self.assertTrue(
                any(
                    "[touch.sources].pinctrl_active_drive_strength" in err
                    and "Linux path not listed in pins/linux-reference.toml" in err
                    for err in errors
                ),
                errors,
            )


class TouchModuleWiringTest(unittest.TestCase):
    def test_module_contract_and_manifest_wiring(self) -> None:
        self.assertEqual(contract.validate_modules(ROOT), [])
        modules = tomllib.loads(MODULES.read_text(encoding="utf-8"))["profiles"]
        for profile in ("daily", "debug", "recovery"):
            self.assertIn(
                "protocol/touch-core",
                modules[profile],
                msg=f"touch-core module must be enabled in {profile} profile",
            )
        enabled = {info.path: info for info in contract.enabled_module_specs(ROOT)}
        self.assertIn("protocol/touch-core", enabled)
        data = json.loads(MODULE_JSON.read_text(encoding="utf-8"))
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["name"], "touch_core")
        self.assertEqual(data["subsystem"], "touch")
        self.assertEqual(data["depends"], [])
        self.assertEqual(data["sources"], ["src/touch_core.c"])
        self.assertEqual(
            data["exports"],
            ["include/touch_core.h", "include/touch_core_facts.h"],
        )
        self.assertEqual(data["link_check"]["symbol"], "touch_core_parse_frame")
        self.assertEqual(
            data["link_check"]["marker"], "raphael-ios18-touch-core-module"
        )
        self.assertEqual(len(data["tests"]), 1)
        self.assertEqual(data["tests"][0]["name"], "touch_core_host")

        manifest = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema_version"], 1)
        self.assertEqual(manifest["name"], "touch")
        self.assertEqual(manifest["status"], "porting")
        self.assertIn("platform", manifest["depends"])
        self.assertIn("protocol/touch-core", manifest["modules"])
        self.assertIn(
            "drivers/protocol/touch-core/tests/test_touch_core.c",
            manifest["host_tests"],
        )
        self.assertIn("tests/test_touch_core.py", manifest["host_tests"])
        self.assertEqual(manifest["device_smoke"], [])
        self.assertEqual(manifest["boot_args"], [])
        self.assertEqual(manifest["evidence"], [])
        self.assertTrue(manifest["next_action"].strip())
        self.assertTrue(manifest["limits"])

    def test_no_duplicate_board_constants_in_public_api(self) -> None:
        header_text = PUBLIC_HEADER.read_text(encoding="utf-8")
        for literal in ("1079", "2339", "300000", "600000", "0x5d"):
            self.assertNotIn(
                literal,
                header_text,
                msg=f"board fact {literal} must live in facts header/board.toml, not public API",
            )


class TouchMutationTest(unittest.TestCase):
    def _baseline_compiles(self) -> bool:
        return _compiler() is not None

    def _mutate_source(self, old: str, new: str, defect: str) -> None:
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
                include, src / "touch_core.c", tests / "test_touch_core.c",
                work / "baseline",
            )
            self.assertEqual(
                baseline.returncode, 0, msg=f"baseline failed:\n{baseline.stderr}"
            )
            self.assertIn("PASS", baseline.stdout)
            (src / "touch_core.c").write_text(
                source_text.replace(old, new, 1), encoding="utf-8"
            )
            mutated = _compile_and_run(
                include, src / "touch_core.c", tests / "test_touch_core.c",
                work / "mutated",
            )
            self.assertNotEqual(
                mutated.returncode,
                0,
                msg=f"touch_core_host must fail when {defect}\nstdout={mutated.stdout}",
            )
            self.assertIn(
                "FAIL:",
                mutated.stderr,
                msg=f"mutation for {defect} must fail at runtime assertion:\n{mutated.stderr}",
            )

    def test_mutation_accepts_wrong_config_length(self) -> None:
        self._mutate_source(
            "    if (len != TOUCH_CORE_GT9886_CFG_LEN) {\n"
            "        return TOUCH_CORE_ERR_CONFIG_LENGTH;\n"
            "    }\n",
            "    (void)len;\n",
            "783/785-byte config is accepted",
        )

    def test_mutation_accepts_bad_config_bag_checksum(self) -> None:
        self._mutate_source(
            "        if (checksum != 0u) {\n"
            "            return TOUCH_CORE_ERR_CONFIG_CHECKSUM;\n"
            "        }\n",
            "        (void)checksum;\n",
            "corrupt 784-byte config bag checksum is accepted",
        )

    def test_mutation_accepts_uncovered_config_tail(self) -> None:
        self._mutate_source(
            "    if (bag_start != len) {\n"
            "        return TOUCH_CORE_ERR_CONFIG_BAG;\n"
            "    }\n",
            "    (void)bag_start;\n",
            "config bytes not covered by bags are accepted",
        )

    def test_mutation_accepts_bad_cfg_bin_checksum(self) -> None:
        self._mutate_source(
            "    if (checksum_u8(&bin[TOUCH_CORE_CFG_BIN_VERSION_START_INDEX],\n"
            "                    len - TOUCH_CORE_CFG_BIN_VERSION_START_INDEX) != bin[4]) {\n"
            "        return TOUCH_CORE_ERR_CFG_BIN_CHECKSUM;\n"
            "    }\n",
            "    (void)bin[4];\n",
            "corrupt cfg-bin checksum is accepted",
        )

    def test_mutation_accepts_non_normandy_package(self) -> None:
        self._mutate_source(
            '    if (!bytes_equal(&bin[offset + 4u], "normandy", 8u)) {\n'
            "        return TOUCH_CORE_ERR_CFG_BIN_PACKAGE;\n"
            "    }\n",
            '    if (bytes_equal(&bin[offset + 4u], "normandy", 8u) &&\n'
            "        bin[offset + 4u] == 0xFFu) {\n"
            "        return TOUCH_CORE_ERR_CFG_BIN_PACKAGE;\n"
            "    }\n",
            "non-normandy GT9886 package is accepted",
        )

    def test_mutation_accepts_bad_version_checksum(self) -> None:
        self._mutate_source(
            "    if (checksum_u8(block, len) != 0u) {\n"
            "        return TOUCH_CORE_ERR_VERSION_CHECKSUM;\n"
            "    }\n",
            "    (void)block;\n",
            "corrupt version block checksum is accepted",
        )

    def test_mutation_drops_frame_length_check(self) -> None:
        self._mutate_source(
            "    if (len != expected_len) {\n"
            "        return TOUCH_CORE_ERR_FRAME_LENGTH;\n"
            "    }\n",
            "    (void)expected_len;\n",
            "truncated/oversized frame length is accepted",
        )

    def test_mutation_accepts_bad_frame_checksum(self) -> None:
        self._mutate_source(
            "    if (checksum_u8(buf, len) != 0u) {\n"
            "        return TOUCH_CORE_ERR_CHECKSUM;\n"
            "    }\n",
            "    (void)buf;\n",
            "corrupt event frame checksum is accepted",
        )

    def test_mutation_drops_touch_count_limit(self) -> None:
        self._mutate_source(
            "    if (count > facts->panel_max_id || count > TOUCH_CORE_MAX_CONTACTS) {\n"
            "        return TOUCH_CORE_ERR_TOUCH_COUNT;\n"
            "    }\n",
            "    if (count > TOUCH_CORE_MAX_CONTACTS) {\n"
            "        return TOUCH_CORE_ERR_TOUCH_COUNT;\n"
            "    }\n",
            "contact count above panel_max_id is accepted",
        )

    def test_mutation_accepts_contact_id_out_of_range(self) -> None:
        self._mutate_source(
            "        if (contact_id >= facts->panel_max_id) {\n"
            "            return TOUCH_CORE_ERR_CONTACT_STATE;\n"
            "        }\n",
            "        (void)contact_id;\n",
            "contact id equal to panel_max_id is accepted",
        )

    def test_mutation_accepts_duplicate_contact_id(self) -> None:
        self._mutate_source(
            "            if (parsed.contacts[previous].id == contact_id) {\n"
            "                return TOUCH_CORE_ERR_CONTACT_STATE;\n"
            "            }\n",
            "            (void)previous;\n",
            "duplicate contact ids are accepted",
        )

    def test_mutation_drops_coordinate_bounds(self) -> None:
        self._mutate_source(
            "        if (parsed.contacts[index].x > facts->panel_max_x ||\n"
            "            parsed.contacts[index].y > facts->panel_max_y ||\n"
            "            parsed.contacts[index].w > facts->panel_max_w ||\n"
            "            parsed.contacts[index].overlap > facts->panel_max_fod ||\n"
            "            parsed.contacts[index].area > facts->panel_max_p) {\n"
            "            return TOUCH_CORE_ERR_CONTACT_BOUNDS;\n"
            "        }\n",
            "        if (0) {\n"
            "            return TOUCH_CORE_ERR_CONTACT_BOUNDS;\n"
            "        }\n",
            "contact coordinates/width/overlap/area bounds are dropped",
        )

    def test_mutation_breaks_coordinate_inversion(self) -> None:
        self._mutate_source(
            "        x = max_x - x;\n",
            "        x = x + 1u;\n",
            "x2x coordinate inversion is wrong",
        )

    def test_mutation_maps_all_keys_to_first_code(self) -> None:
        self._mutate_source(
            "            parsed.codes[parsed.pressed_count] = keymap->codes[index];\n",
            "            parsed.codes[parsed.pressed_count] = keymap->codes[0];\n",
            "key bits map to the wrong keymap code",
        )


if __name__ == "__main__":
    unittest.main()
