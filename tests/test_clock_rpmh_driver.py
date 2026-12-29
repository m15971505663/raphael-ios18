"""Host tests for the T-M1-11 SM8150/raphael clock + RPMh module.

These tests catch:
  - drift between boards/raphael/board.toml [clock] facts, the generated
    per-clock facts header and the public SM8150_* constants;
  - missing/unpinned Linux source citations for GCC, RPMh, cmd-db and clock
    register conventions;
  - missing validator rules for clock sources, duplicate/unknown clock
    mappings and rate-table width bounds;
  - missing module wiring in modules.toml/platform manifest/module.json;
  - a C host test that silently passes when critical-clock disable guard is
    opened, the FSM status value or CXO_A mask is wrong, RCG mode bits are
    not cleared, cmd-db payload bounds checks are removed, or rate ceil
    selection is reversed.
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
MODULE_DIR = ROOT / "drivers" / "soc" / "sm8150" / "clock-rpmh"
PUBLIC_HEADER = MODULE_DIR / "include" / "sm8150_clock_rpmh.h"
FACTS_HEADER = MODULE_DIR / "include" / "sm8150_clock_rpmh_facts.h"
SOURCE = MODULE_DIR / "src" / "sm8150_clock_rpmh.c"
HOST_TEST = MODULE_DIR / "tests" / "test_clock_rpmh.c"
BOARD = ROOT / "boards" / "raphael" / "board.toml"
MODULES = ROOT / "boards" / "raphael" / "modules.toml"
MANIFEST = ROOT / "kernel" / "subsystems" / "platform" / "manifest.toml"
PINS = ROOT / "pins" / "linux-reference.toml"

LOADER = importlib.machinery.SourceFileLoader("raphael_check_clock", str(ROOT / "tools" / "check"))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC is not None
check = importlib.util.module_from_spec(SPEC)
sys.modules[LOADER.name] = check
LOADER.exec_module(check)

MACRO_RE = re.compile(r"^#define[ \t]+([A-Z0-9_]+)[ \t]+([^\r\n]+?)[ \t]*$", re.MULTILINE)
LINUX_REF_RE = re.compile(
    r"^linux:(mainline|raphael-dts):([A-Za-z0-9_./-]+\.(?:dts|dtsi|c|h)):"
    r"([1-9][0-9]*)(?:-([1-9][0-9]*))?$"
)
HALT_VALUES = {
    "halt": 0,
    "halt_voted": 0x80,
    "halt_delay": 2,
    "halt_enable": 1,
    "skip": 3,
}


def _compiler() -> str | None:
    return shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")


def _macros(path: Path) -> dict[str, str]:
    return {name: value.strip() for name, value in MACRO_RE.findall(path.read_text(encoding="utf-8"))}


def _uint(text: str) -> int:
    value = text.strip()
    if value.endswith("u"):
        value = value[:-1]
    return int(value, 0)


def _parse_int_value(value: object) -> int:
    if isinstance(value, str):
        return int(value, 16)
    assert type(value) is int
    return value


class ClockBoardAndHeaderSyncTest(unittest.TestCase):
    def setUp(self) -> None:
        self.board_data = tomllib.loads(BOARD.read_text(encoding="utf-8"))
        self.clock = self.board_data["clock"]
        self.facts = _macros(FACTS_HEADER)
        self.public = _macros(PUBLIC_HEADER)

    def test_repository_board_and_clock_schema_valid(self) -> None:
        self.assertEqual(check.validate_board(ROOT), [])

    def test_shared_public_constants_match_board_toml(self) -> None:
        expected = {
            "SM8150_CLOCK_GCC_BASE": self.clock["gcc_base"],
            "SM8150_CLOCK_GCC_SIZE": self.clock["gcc_size"],
            "SM8150_RPMH_RSC_BASE": self.clock["rpmh_rsc_base"],
            "SM8150_RPMH_RSC_DRV_STRIDE": self.clock["rpmh_rsc_drv_stride"],
            "SM8150_RPMH_RSC_DRV_COUNT": self.clock["rpmh_rsc_drv_count"],
            "SM8150_RPMH_RSC_DRV_ID": self.clock["rpmh_rsc_drv_id"],
            "SM8150_RPMH_RSC_TCS_OFFSET": self.clock["rpmh_rsc_tcs_offset"],
            "SM8150_RPMH_TCS_ACTIVE": self.clock["rpmh_tcs_active"],
            "SM8150_RPMH_TCS_SLEEP": self.clock["rpmh_tcs_sleep"],
            "SM8150_RPMH_TCS_WAKE": self.clock["rpmh_tcs_wake"],
            "SM8150_RPMH_TCS_CONTROL": self.clock["rpmh_tcs_control"],
            "SM8150_RPMH_CMD_DB_BASE": self.clock["rpmh_cmd_db_base"],
            "SM8150_RPMH_CMD_DB_SIZE": self.clock["rpmh_cmd_db_size"],
            "SM8150_CLOCK_XO_BOARD_HZ": self.clock["xo_board_hz"],
            "SM8150_RPMH_CXO_ON_VALUE": self.clock["rpmh_cxo_on_value"],
            "SM8150_RPMH_CXO_DIV": self.clock["rpmh_cxo_div"],
            "SM8150_RPMH_CXO_VALID_STATE_MASK": self.clock[
                "rpmh_cxo_valid_state_mask"
            ],
            "SM8150_RPMH_CXO_A_VALID_STATE_MASK": self.clock[
                "rpmh_cxo_a_valid_state_mask"
            ],
        }
        for name, value in expected.items():
            self.assertIn(name, self.public, msg=f"missing public macro {name}")
            self.assertEqual(
                _uint(self.public[name]),
                _parse_int_value(value),
                msg=f"{name} drifted from board.toml [clock]",
            )
        self.assertEqual(
            self.public["SM8150_RPMH_CXO_RESOURCE"], f'"{self.clock["rpmh_cxo_resource"]}"'
        )
        self.assertEqual(_uint(self.public["SM8150_RPMH_MAX_PAYLOAD"]), 16)
        self.assertEqual(_uint(self.public["SM8150_CLOCK_FSM_STATUS_ON"]), 2)
        self.assertEqual(_uint(self.public["SM8150_RPMH_BCM_COMMIT_SHIFT"]), 30)
        self.assertEqual(_uint(self.public["SM8150_RPMH_BCM_VALID_SHIFT"]), 29)
        self.assertEqual(_uint(self.public["SM8150_RPMH_BCM_VOTE_X_SHIFT"]), 14)
        self.assertEqual(_uint(self.public["SM8150_RPMH_BCM_VOTE_MASK"]), 0x3FFF)
        self.assertEqual(_uint(self.public["SM8150_CLOCK_CBCR_CLK_OFF"]), 0x80000000)
        self.assertEqual(
            _uint(self.public["SM8150_CLOCK_CBCR_NOC_FSM_STATUS"]), 0x70000000
        )

    def test_facts_header_matches_board_toml(self) -> None:
        for branch in self.clock["gcc_branch"]:
            prefix = f"SM8150_CLOCK_BRANCH_{branch['name'].upper()}"
            self.assertEqual(
                _uint(self.facts[f"{prefix}_ENABLE_REG"]),
                int(branch["enable_reg"], 16),
                branch["name"],
            )
            self.assertEqual(
                _uint(self.facts[f"{prefix}_ENABLE_MASK"]),
                int(branch["enable_mask"], 16),
                branch["name"],
            )
            self.assertEqual(
                _uint(self.facts[f"{prefix}_HALT_REG"]),
                int(branch["halt_reg"], 16),
                branch["name"],
            )
            self.assertEqual(
                _uint(self.facts[f"{prefix}_HALT_CHECK"]),
                HALT_VALUES[branch["halt_check"]],
                branch["name"],
            )
            self.assertEqual(
                _uint(self.facts[f"{prefix}_HWCG_REG"]),
                int(branch["hwcg_reg"], 16),
                branch["name"],
            )
            self.assertEqual(
                _uint(self.facts[f"{prefix}_HWCG_BIT"]),
                branch["hwcg_bit"],
                branch["name"],
            )
            self.assertEqual(
                _uint(self.facts[f"{prefix}_CRITICAL"]),
                1 if branch["critical"] else 0,
                branch["name"],
            )
            expected_rcg = (
                "RCG_" + branch["rate_rcg"][4:].upper()
                if branch["rate_rcg"]
                else "RCG_NONE"
            )
            self.assertEqual(
                self.facts[f"{prefix}_RCG"], expected_rcg, branch["name"]
            )
        for rcg in self.clock["gcc_rcg"]:
            prefix = f"SM8150_CLOCK_RCG_{rcg['name'].upper()}"
            self.assertEqual(
                _uint(self.facts[f"{prefix}_CMD_RCGR"]),
                int(rcg["cmd_rcgr"], 16),
                rcg["name"],
            )
            self.assertEqual(
                _uint(self.facts[f"{prefix}_HID_WIDTH"]), rcg["hid_width"], rcg["name"]
            )
            self.assertEqual(
                self.facts[f"{prefix}_RATE_TABLE"],
                "RATE_" + rcg["rate_table"].upper(),
                rcg["name"],
            )
        for table in self.clock["rate_table"]:
            prefix = f"SM8150_CLOCK_RATE_{table['name'].upper()}"
            self.assertEqual(
                _uint(self.facts[f"{prefix}_COUNT"]), len(table["rates"]), table["name"]
            )
            for index, rate in enumerate(table["rates"]):
                self.assertEqual(
                    _uint(self.facts[f"{prefix}_{index}_FREQ_HZ"]),
                    rate["freq_hz"],
                    table["name"],
                )
                self.assertEqual(
                    _uint(self.facts[f"{prefix}_{index}_SRC_CFG"]),
                    rate["src_cfg"],
                    table["name"],
                )
                self.assertEqual(
                    _uint(self.facts[f"{prefix}_{index}_PRE_DIV"]),
                    rate["pre_div"],
                    table["name"],
                )

    def test_recorded_clock_facts_match_pinned_linux(self) -> None:
        # Pin the documented table facts independently of the C macros so a
        # silent change in both board.toml and generated header is caught.
        self.assertEqual(int(self.clock["gcc_base"], 0), 0x100000)
        self.assertEqual(int(self.clock["gcc_size"], 0), 0x1F0000)
        self.assertEqual(int(self.clock["rpmh_rsc_base"], 0), 0x18200000)
        self.assertEqual(int(self.clock["rpmh_rsc_tcs_offset"], 0), 0xD00)
        self.assertEqual(int(self.clock["rpmh_cmd_db_base"], 0), 0x85F20000)
        self.assertEqual(int(self.clock["rpmh_cmd_db_size"], 0), 0x20000)
        self.assertEqual(self.clock["xo_board_hz"], 38400000)
        self.assertEqual(self.clock["rpmh_cxo_resource"], "xo.lvl")
        self.assertEqual(int(self.clock["rpmh_cxo_on_value"], 16), 0x3)
        self.assertEqual(self.clock["rpmh_cxo_div"], 2)
        self.assertEqual(int(self.clock["rpmh_cxo_valid_state_mask"], 16), 0x7)
        self.assertEqual(int(self.clock["rpmh_cxo_a_valid_state_mask"], 16), 0x6)
        branches = {b["name"]: b for b in self.clock["gcc_branch"]}
        self.assertEqual(len(branches), 17)
        self.assertEqual(branches["gcc_cpuss_gnoc_clk"]["enable_reg"], "0x52004")
        self.assertEqual(branches["gcc_cpuss_gnoc_clk"]["enable_mask"], "0x400000")
        self.assertEqual(branches["gcc_cpuss_gnoc_clk"]["halt_reg"], "0x48004")
        self.assertEqual(branches["gcc_cpuss_gnoc_clk"]["halt_check"], "halt_voted")
        self.assertTrue(branches["gcc_cpuss_gnoc_clk"]["critical"])
        self.assertEqual(branches["gcc_usb3_sec_clkref_clk"]["enable_reg"], "0x8c028")
        tables = {t["name"]: t for t in self.clock["rate_table"]}
        self.assertEqual(
            [(r["freq_hz"], r["src_cfg"], r["pre_div"]) for r in tables["usb30_prim_master"]["rates"]],
            [
                (33333333, 6, 17),
                (66666667, 6, 8),
                (133333333, 1, 8),
                (200000000, 1, 5),
                (240000000, 1, 4),
            ],
        )
        self.assertEqual(
            [(r["freq_hz"], r["src_cfg"], r["pre_div"]) for r in tables["ufs_phy_axi"]["rates"]],
            [
                (25000000, 6, 23),
                (37500000, 6, 15),
                (75000000, 6, 7),
                (150000000, 1, 7),
                (300000000, 1, 3),
            ],
        )

    def test_clock_sources_are_pinned_and_cited(self) -> None:
        pins = tomllib.loads(PINS.read_text(encoding="utf-8"))
        for rel in (
            "drivers/clk/qcom/clk-rpmh.c",
            "drivers/clk/qcom/clk-rcg2.c",
            "drivers/clk/qcom/clk-branch.c",
            "drivers/clk/qcom/clk-branch.h",
            "drivers/clk/qcom/clk-rcg.h",
            "drivers/clk/qcom/clk-regmap.c",
            "drivers/clk/qcom/clk-regmap.h",
            "drivers/clk/qcom/common.c",
            "drivers/clk/clk.c",
            "drivers/soc/qcom/rpmh.c",
            "drivers/soc/qcom/rpmh-rsc.c",
            "drivers/soc/qcom/cmd-db.c",
            "include/soc/qcom/tcs.h",
            "include/soc/qcom/rpmh.h",
            "include/soc/qcom/cmd-db.h",
            "include/dt-bindings/clock/qcom,gcc-sm8150.h",
            "include/linux/clk-provider.h",
        ):
            self.assertIn(rel, pins["mainline"]["paths"], msg=f"missing pinned path {rel}")
        sources = dict(self.clock["sources"])
        for key in (
            "gcc_base",
            "gcc_size",
            "rpmh_rsc_base",
            "rpmh_rsc_drv_id",
            "rpmh_rsc_tcs_offset",
            "rpmh_tcs_active",
            "rpmh_tcs_control",
            "rpmh_cmd_db_base",
            "rpmh_cmd_db_size",
            "xo_board_hz",
            "rpmh_cxo_resource",
            "rpmh_cxo_on_value",
            "rpmh_cxo_div",
            "rpmh_cxo_valid_state_mask",
            "rpmh_cxo_a_valid_state_mask",
        ):
            self.assertIn(key, sources, msg=f"missing source for [clock].{key}")
        for branch in self.clock["gcc_branch"]:
            sources[f"branch:{branch['name']}"] = branch["source"]
        for rcg in self.clock["gcc_rcg"]:
            sources[f"rcg:{rcg['name']}"] = rcg["source"]
        for table in self.clock["rate_table"]:
            sources[f"table:{table['name']}"] = table["source"]
        for field, ref in sources.items():
            match = LINUX_REF_RE.fullmatch(str(ref))
            self.assertIsNotNone(match, msg=f"bad Linux source for {field}: {ref}")
            assert match is not None
            pin, path, start, end = match.groups()
            self.assertEqual(pin, "mainline", msg=f"unexpected pin for {field}")
            self.assertIn(path, pins[pin]["paths"], msg=f"path not pinned: {path}")
            if end is not None:
                self.assertGreaterEqual(int(end), int(start))
        text = "\n".join(
            path.read_text(encoding="utf-8")
            for path in (PUBLIC_HEADER, SOURCE, MODULE_DIR / "README.md")
        )
        for citation in (
            "gcc-sm8150.c:934-956",
            "gcc-sm8150.c:1003-1025",
            "gcc-sm8150.c:1342-1385",
            "clk-rpmh.c:137-211",
            "clk-rpmh.c:344-345",
            "clk-branch.c:17-136",
            "clk-rcg2.c:405-489",
            "cmd-db.c:18-115",
            "tcs.h:63-79",
            "sm8150.dtsi:4444-4460",
        ):
            self.assertIn(citation, text, msg=f"missing source citation {citation}")

    def test_clock_validator_failure_cases(self) -> None:
        base = copy.deepcopy(self.board_data)

        data = copy.deepcopy(base)
        del data["clock"]["sources"]["gcc_base"]
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("missing source for gcc_base" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["clock"]["gcc_branch"][0]["source"] = (
            "linux:mainline:drivers/clk/qcom/not-in-pins.c:1"
        )
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("Linux path not listed in pins" in e for e in errors), errors)

        data = copy.deepcopy(base)
        del data["clock"]["gcc_branch"][0]["source"]
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("source is required" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["clock"]["gcc_branch"][0]["halt_check"] = "bogus"
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("unknown mode" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["clock"]["gcc_rcg"][0]["rate_table"] = "missing_table"
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("unknown table" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["clock"]["gcc_branch"][0]["rate_rcg"] = "missing_rcg"
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("unknown RCG" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["clock"]["rate_table"][0]["rates"][0]["pre_div"] = 64
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("does not fit hid_width" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["clock"]["gcc_base"] = 0x100000
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("gcc_base must be a hex string" in e for e in errors), errors)

    def test_module_wiring(self) -> None:
        module = json.loads((MODULE_DIR / "module.json").read_text(encoding="utf-8"))
        self.assertEqual(module["name"], "sm8150_clock_rpmh")
        self.assertEqual(module["subsystem"], "platform")
        self.assertEqual(
            module["exports"],
            ["include/sm8150_clock_rpmh.h", "include/sm8150_clock_rpmh_backend.h"],
        )
        self.assertIn("src/sm8150_clock_rpmh_backend.c", module["sources"])
        self.assertIn(
            {
                "name": "sm8150_clock_rpmh_backend_host",
                "sources": [
                    "tests/test_clock_rpmh_backend.c",
                    "src/sm8150_clock_rpmh_backend.c",
                    "src/sm8150_clock_rpmh.c",
                ],
            },
            module["tests"],
        )
        self.assertEqual(module["link_check"]["symbol"], "sm8150_rpmh_vote")
        self.assertEqual(
            module["link_check"]["marker"],
            "raphael-ios18-sm8150-clock-rpmh-module",
        )
        source_text = SOURCE.read_text(encoding="utf-8")
        self.assertIn(module["link_check"]["symbol"], source_text)
        self.assertIn(module["link_check"]["marker"], source_text)
        self.assertIn('#include "sm8150_clock_rpmh_facts.h"', source_text)
        self.assertIn('#include "sm8150_clock_rpmh.h"', HOST_TEST.read_text(encoding="utf-8"))
        modules = tomllib.loads(MODULES.read_text(encoding="utf-8"))["profiles"]
        for profile in ("daily", "debug", "recovery"):
            self.assertIn("soc/sm8150/clock-rpmh", modules[profile])
        manifest = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))
        self.assertIn("soc/sm8150/clock-rpmh", manifest["modules"])
        self.assertIn(
            "drivers/soc/sm8150/clock-rpmh/tests/test_clock_rpmh.c",
            manifest["host_tests"],
        )
        self.assertIn("tests/test_clock_rpmh_driver.py", manifest["host_tests"])
        self.assertEqual(manifest["boot_args"], [])


class ClockHostTestFailabilityTest(unittest.TestCase):
    def _run_variant(self, mutator=None) -> subprocess.CompletedProcess:
        compiler = _compiler()
        assert compiler is not None
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            module = work / "clock-rpmh"
            shutil.copytree(MODULE_DIR, module)
            if mutator is not None:
                mutator(module)
            output = work / "clock_rpmh_host"
            built = subprocess.run(
                [
                    compiler,
                    "-std=c11",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-O2",
                    f"-I{module / 'include'}",
                    str(module / "tests" / "test_clock_rpmh.c"),
                    str(module / "src" / "sm8150_clock_rpmh.c"),
                    "-o",
                    str(output),
                ],
                capture_output=True,
                text=True,
            )
            if built.returncode != 0:
                return built
            return subprocess.run([str(output)], capture_output=True, text=True)

    def test_baseline_passes(self) -> None:
        if _compiler() is None:
            self.skipTest("no host C compiler available")
        result = self._run_variant()
        self.assertEqual(
            result.returncode,
            0,
            msg=f"baseline sm8150_clock_rpmh_host must pass:\n{result.stderr}",
        )
        self.assertIn("all checks passed", result.stdout)

    def _assert_mutation_fails(self, mutator, defect: str) -> None:
        if _compiler() is None:
            self.skipTest("no host C compiler available")
        result = self._run_variant(mutator)
        self.assertNotEqual(
            result.returncode,
            0,
            msg=f"sm8150_clock_rpmh_host must fail when {defect}",
        )
        self.assertIn("FAIL:", result.stderr)

    def test_host_test_fails_on_opened_critical_disable(self) -> None:
        def mutate(module: Path) -> None:
            path = module / "src" / "sm8150_clock_rpmh.c"
            text = path.read_text(encoding="utf-8")
            original = "    if (branch->critical) {\n        return SM8150_CLOCK_RPMH_ERR_NOT_ALLOWED;\n    }"
            replacement = (
                "    if (0 && branch->critical) {\n"
                "        return SM8150_CLOCK_RPMH_ERR_NOT_ALLOWED;\n"
                "    }"
            )
            self.assertIn(original, text, msg="critical disable guard not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(mutate, "critical clock disable guard is opened")

    def test_host_test_fails_on_wrong_fsm_status_value(self) -> None:
        def mutate(module: Path) -> None:
            path = module / "include" / "sm8150_clock_rpmh.h"
            text = path.read_text(encoding="utf-8")
            original = "#define SM8150_CLOCK_FSM_STATUS_ON 0x2u"
            replacement = "#define SM8150_CLOCK_FSM_STATUS_ON 0x1u"
            self.assertIn(original, text, msg="FSM status constant not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(mutate, "FSM status field value changes")

    def test_host_test_fails_on_wrong_cxo_a_mask(self) -> None:
        def mutate(module: Path) -> None:
            path = module / "include" / "sm8150_clock_rpmh.h"
            text = path.read_text(encoding="utf-8")
            original = "#define SM8150_RPMH_CXO_A_VALID_STATE_MASK 0x6u"
            replacement = "#define SM8150_RPMH_CXO_A_VALID_STATE_MASK 0x7u"
            self.assertIn(original, text, msg="CXO_A mask not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(mutate, "CXO_A valid-state mask changes")

    def test_host_test_fails_on_uncleared_rcg_mode_bits(self) -> None:
        def mutate(module: Path) -> None:
            path = module / "src" / "sm8150_clock_rpmh.c"
            text = path.read_text(encoding="utf-8")
            original = (
                "    uint32_t mask = hid_mask | SM8150_CLOCK_RCG_CFG_SRC_SEL_MASK |\n"
                "                    SM8150_CLOCK_RCG_CFG_MODE_MASK |\n"
                "                    SM8150_CLOCK_RCG_CFG_HW_CLK_CTRL_MASK;"
            )
            replacement = (
                "    uint32_t mask = hid_mask | SM8150_CLOCK_RCG_CFG_SRC_SEL_MASK |\n"
                "                    SM8150_CLOCK_RCG_CFG_HW_CLK_CTRL_MASK;"
            )
            self.assertIn(original, text, msg="RCG mask block not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(mutate, "RCG mode bits are no longer cleared")

    def test_host_test_fails_on_missing_cmd_db_bounds_check(self) -> None:
        def mutate(module: Path) -> None:
            path = module / "src" / "sm8150_clock_rpmh.c"
            text = path.read_text(encoding="utf-8")
            original = (
                "                if (payload_start > data_size ||\n"
                "                    (size_t)payload_len > data_size - payload_start) {"
            )
            replacement = (
                "                if (0 && (payload_start > data_size ||\n"
                "                    (size_t)payload_len > data_size - payload_start)) {"
            )
            self.assertIn(original, text, msg="cmd-db payload bounds block not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(mutate, "cmd-db aux payload bounds check is removed")

    def test_host_test_fails_on_reversed_rate_ceil_selection(self) -> None:
        def mutate(module: Path) -> None:
            path = module / "src" / "sm8150_clock_rpmh.c"
            text = path.read_text(encoding="utf-8")
            original = "        if (rate_hz <= table->entries[index].freq_hz) {"
            replacement = "        if (rate_hz >= table->entries[index].freq_hz) {"
            self.assertIn(original, text, msg="rate ceil comparison not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(mutate, "rate table ceil selection direction is reversed")


if __name__ == "__main__":
    unittest.main()
