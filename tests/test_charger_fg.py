"""Host tests for the T-M2-08 PM8150B SMB5/FG gen4 portable core and board facts.

These tests catch:
  - drift between boards/raphael/board.toml [power], the mirrored facts
    header and the board schema validator;
  - missing/unpinned raphael-dts qcom SMB5/FG gen4 sources or missing source
    citations;
  - missing module/manifest/modules.toml wiring or libc/IOKit dependencies;
  - board schema negative cases for missing fields/sources, wrong types,
    invalid register ranges/bitfields, ICL bounds/alignment and FG conversion
    constants;
  - a C host test that silently passes on wrong registers/bitfields/status
    masks, unaligned/out-of-cap ICL writes, unauthorized writes, swallowed
    transport errors, wrong shadow retry/conversions or wrong policy limits.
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
MODULE_DIR = ROOT / "drivers" / "soc" / "sm8150" / "charger-fg"
PUBLIC_HEADER = MODULE_DIR / "include" / "sm8150_charger_fg.h"
FACTS_HEADER = MODULE_DIR / "include" / "sm8150_charger_fg_facts.h"
SOURCE = MODULE_DIR / "src" / "sm8150_charger_fg.c"
HOST_TEST = MODULE_DIR / "tests" / "test_charger_fg.c"
README = MODULE_DIR / "README.md"
MODULE_JSON = MODULE_DIR / "module.json"
BOARD = ROOT / "boards" / "raphael" / "board.toml"
MODULES = ROOT / "boards" / "raphael" / "modules.toml"
MANIFEST = ROOT / "kernel" / "subsystems" / "platform" / "manifest.toml"
PINS = ROOT / "pins" / "linux-reference.toml"

CHECK_LOADER = importlib.machinery.SourceFileLoader(
    "raphael_check_charger_fg", str(ROOT / "tools" / "check")
)
CHECK_SPEC = importlib.util.spec_from_loader(CHECK_LOADER.name, CHECK_LOADER)
assert CHECK_SPEC is not None
check = importlib.util.module_from_spec(CHECK_SPEC)
sys.modules[CHECK_LOADER.name] = check
CHECK_LOADER.exec_module(check)

CONTRACT_LOADER = importlib.machinery.SourceFileLoader(
    "raphael_module_contract_charger_fg", str(ROOT / "kernel" / "module_contract.py")
)
CONTRACT_SPEC = importlib.util.spec_from_loader(CONTRACT_LOADER.name, CONTRACT_LOADER)
assert CONTRACT_SPEC is not None
contract = importlib.util.module_from_spec(CONTRACT_SPEC)
sys.modules[CONTRACT_LOADER.name] = contract
CONTRACT_LOADER.exec_module(contract)

MACRO_RE = re.compile(
    r"^#define[ \t]+(SM8150_CHARGER_FG_FACT_[A-Z0-9_]+)[ \t]+([^\r\n]+?)[ \t]*$",
    re.MULTILINE,
)

FACT_BOARD_FIELDS = (
    check.POWER_CHARGER_FG_HEX_FIELDS
    + check.POWER_CHARGER_FG_INT_FIELDS
    + ("charger_spmi_usid", "usb_icl_ua")
)

REQUIRED_RAPHAEL_DTS_PATHS = (
    "drivers/power/supply/qcom/smb5-reg.h",
    "drivers/power/supply/qcom/smb5-lib.h",
    "drivers/power/supply/qcom/smb5-lib.c",
    "drivers/power/supply/qcom/qpnp-smb5.c",
    "drivers/power/supply/qcom/fg-reg.h",
    "drivers/power/supply/qcom/fg-core.h",
    "drivers/power/supply/qcom/fg-util.c",
    "drivers/power/supply/qcom/qpnp-fg-gen4.c",
    "arch/arm64/boot/dts/qcom/pm8150b.dtsi",
    "arch/arm64/boot/dts/qcom/xiaomi/overlay/raphael/raphael-sm8150.dtsi",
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


def _board_int(power: dict, field: str) -> int:
    value = power[field]
    if isinstance(value, str):
        return int(value, 16)
    assert type(value) is int, (field, value)
    return value


def _facts_sync_errors(power: dict, facts: dict[str, str]) -> list[str]:
    errors: list[str] = []
    for field in FACT_BOARD_FIELDS:
        macro = "SM8150_CHARGER_FG_FACT_" + field.upper()
        if macro not in facts:
            errors.append(f"missing {macro}")
            continue
        expected = _board_int(power, field)
        actual = _uint(facts[macro])
        if actual != expected:
            errors.append(
                f"{macro}={facts[macro]} drifted from board [power].{field}={expected}"
            )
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


class ChargerFgBoardAndFactsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.board_data = tomllib.loads(BOARD.read_text(encoding="utf-8"))
        self.power = self.board_data["power"]
        self.facts = _macros(FACTS_HEADER)
        self.public = PUBLIC_HEADER.read_text(encoding="utf-8")
        self.source = SOURCE.read_text(encoding="utf-8")
        self.readme = README.read_text(encoding="utf-8")

    def test_repository_board_and_charger_schema_valid(self) -> None:
        self.assertEqual(check.validate_board(ROOT), [])

    def test_facts_header_matches_board_toml(self) -> None:
        self.assertEqual(_facts_sync_errors(self.power, self.facts), [])
        self.assertIn("SM8150_CHARGER_FG_FACT_USB_ICL_UA", self.facts)
        self.assertIn("SM8150_CHARGER_FG_FACT_CHARGER_SPMI_USID", self.facts)

    def test_facts_sync_detects_drift(self) -> None:
        mutated = dict(self.facts)
        mutated["SM8150_CHARGER_FG_FACT_SMB5_USBIN_CURRENT_LIMIT_CFG_OFFSET"] = "0x71u"
        self.assertTrue(
            any(
                "SMB5_USBIN_CURRENT_LIMIT_CFG_OFFSET" in err
                for err in _facts_sync_errors(self.power, mutated)
            )
        )
        mutated = dict(self.facts)
        mutated["SM8150_CHARGER_FG_FACT_FG_IBATT_UA_NUMR"] = "488282u"
        self.assertTrue(
            any(
                "FG_IBATT_UA_NUMR" in err
                for err in _facts_sync_errors(self.power, mutated)
            )
        )
        mutated = dict(self.facts)
        mutated.pop("SM8150_CHARGER_FG_FACT_FG_BATT_TEMP_SIGN_INDEX")
        self.assertTrue(
            any(
                "FG_BATT_TEMP_SIGN_INDEX" in err
                for err in _facts_sync_errors(self.power, mutated)
            )
        )

    def test_pins_and_source_citations(self) -> None:
        pins = tomllib.loads(PINS.read_text(encoding="utf-8"))
        mainline = pins["mainline"]
        self.assertEqual(
            mainline["commit"], "adc218676eef25575469234709c2d87185ca223a"
        )
        raphael = pins["raphael-dts"]
        self.assertEqual(
            raphael["commit"], "59220a048d04516e7fe1dfc094507930166a1e60"
        )
        for rel in REQUIRED_RAPHAEL_DTS_PATHS:
            self.assertIn(
                rel, raphael["paths"], msg=f"missing pinned raphael-dts path: {rel}"
            )

        combined_header = self.public
        for snippet in (
            "Mainline Linux v6.12 has no qcom SMB5/FG gen4 driver",
            "smb5-reg.h:18-25,36-47,67-68,134-147",
            "smb5-lib.h:242-256",
            "smb5-lib.c:581-632",
            "qpnp-smb5.c:128-163,383-389,688-691",
            "fg-reg.h:21-22,54-60,77-110,245-264",
            "fg-util.c:28,882-945,997-1080",
            "qpnp-fg-gen4.c:33-40,411-615,792-817",
        ):
            self.assertIn(
                snippet,
                combined_header,
                msg=f"public header must cite pinned source {snippet}",
            )
        for snippet in (
            "smb5-lib.h:225,242-256",
            "smb5-lib.c:8621-8642",
            "raphael-sm8150.dtsi:40-42",
            "fg-core.h:93-94",
            "fg-reg.h:245-264",
            "qpnp-fg-gen4.c:152-153,792-817",
        ):
            self.assertIn(snippet, self.readme, msg=f"README must cite {snippet}")
        self.assertIn("raphael-ios18-sm8150-charger-fg-module", self.source)
        self.assertIn("sm8150_charger_read_status", self.source)

    def test_module_is_pure_c11_without_libc_or_hardware_io(self) -> None:
        header_includes = sorted(
            re.findall(
                r"^\s*#\s*include\s+<([^>]+)>",
                self.public,
                re.MULTILINE,
            )
        )
        self.assertEqual(header_includes, ["stdbool.h", "stddef.h", "stdint.h"])
        self.assertEqual(
            re.findall(r"^\s*#\s*include\s+<([^>]+)>", self.source, re.MULTILINE),
            [],
        )
        code_text = re.sub(r"/\*.*?\*/", "", self.source, flags=re.DOTALL)
        code_text = re.sub(r"//[^\n]*", "", code_text)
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
                msg=f"portable charger/fg module must not use {forbidden}",
            )
        self.assertNotIn("0x1370", self.public)
        self.assertNotIn("0x4009", self.public)
        self.assertNotIn("0x41a0", self.public.lower())

    def test_c_host_test_baseline_passes(self) -> None:
        if _compiler() is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            result = _compile_and_run(
                MODULE_DIR / "include",
                SOURCE,
                HOST_TEST,
                work / "sm8150_charger_fg_host",
            )
            self.assertEqual(
                result.returncode,
                0,
                msg=f"baseline sm8150_charger_fg_host must pass:\n{result.stderr}",
            )
            self.assertIn("all checks passed", result.stdout)

    def test_freestanding_arm64_object_marker_and_symbol(self) -> None:
        clang = shutil.which("clang")
        if clang is None:
            self.skipTest("clang for aarch64-none-elf not available")
        with tempfile.TemporaryDirectory() as tmp:
            obj = Path(tmp) / "sm8150_charger_fg.arm64.o"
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
            self.assertIn(b"sm8150_charger_read_status", raw)
            self.assertIn(b"raphael-ios18-sm8150-charger-fg-module", raw)
            nm = shutil.which("llvm-nm") or shutil.which("nm")
            if nm is not None:
                symbols = subprocess.run(
                    [nm, "-u", str(obj)], capture_output=True, text=True
                )
                self.assertEqual(symbols.returncode, 0, msg=symbols.stderr)
                self.assertEqual(
                    [line for line in symbols.stdout.splitlines() if line.strip()],
                    [],
                    msg="freestanding portable object must have no undefined symbols",
                )


class ChargerFgBoardSchemaNegativeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.data = tomllib.loads(BOARD.read_text(encoding="utf-8"))

    def validate(self, data: dict) -> list[str]:
        return check.validate_board_data(data, ROOT)

    def test_missing_new_power_fields_and_sources_fail(self) -> None:
        for field, expected in (
            ("smb5_usbin_base", "[power].smb5_usbin_base must be a hex string"),
            ("fg_vbatt_lsb_offset", "[power].fg_vbatt_lsb_offset must be a hex string"),
            ("smb5_icl_step_ua", "[power].smb5_icl_step_ua must be a non-negative integer"),
            ("fg_batt_temp_deci_denr", "[power].fg_batt_temp_deci_denr must be a non-negative integer"),
        ):
            with self.subTest(field=field):
                data = copy.deepcopy(self.data)
                del data["power"][field]
                errors = self.validate(data)
                self.assertTrue(any(expected in e for e in errors), (field, errors))
                data = copy.deepcopy(self.data)
                del data["power"]["sources"][field]
                errors = self.validate(data)
                self.assertTrue(
                    any(f"[power.sources] missing source for {field}" in e for e in errors),
                    (field, errors),
                )

    def test_power_charger_fg_bounds_and_relations_fail(self) -> None:
        cases = (
            ("smb5_chgr_base", "0x1001", "must be 0x100-aligned"),
            ("fg_batt_temp_sign_index", 16, "out of 0..15 range"),
            ("smb5_apsd_qc3_bit", "0x40", "outside smb5_apsd_result_mask"),
            ("smb5_icl_max_ua", 5000001, "must align to smb5_icl_min_ua"),
            ("usb_icl_ua", 2800001, "must align to smb5_icl_step_ua"),
            ("fg_monotonic_soc_cp_offset", "0x0b", "must be fg_monotonic_soc_offset + 1"),
        )
        # Fix qc3 outside mask by shrinking the result mask in the same case.
        data = copy.deepcopy(self.data)
        data["power"]["smb5_apsd_result_mask"] = "0x3f"
        errors = self.validate(data)
        self.assertTrue(any("outside smb5_apsd_result_mask" in e for e in errors), errors)

        for field, value, expected in cases:
            if field == "smb5_apsd_qc3_bit":
                continue
            with self.subTest(field=field, value=value):
                data = copy.deepcopy(self.data)
                data["power"][field] = value
                errors = self.validate(data)
                self.assertTrue(any(expected in e for e in errors), (field, errors))

    def test_power_charger_fg_bad_source_fails(self) -> None:
        data = copy.deepcopy(self.data)
        data["power"]["sources"]["smb5_icl_step_ua"] = (
            "linux:raphael-dts:drivers/power/supply/qcom/not-pinned.h:1"
        )
        errors = self.validate(data)
        self.assertTrue(
            any("Linux path not listed in pins/linux-reference.toml" in e for e in errors),
            errors,
        )
        data = copy.deepcopy(self.data)
        data["power"]["sources"]["fg_ibatt_ua_numr"] = "bad-source"
        errors = self.validate(data)
        self.assertTrue(
            any("invalid source reference format" in e for e in errors), errors
        )


class ChargerFgModuleWiringTest(unittest.TestCase):
    def test_module_contract_and_manifest_wiring(self) -> None:
        self.assertEqual(contract.validate_modules(ROOT), [])
        modules = tomllib.loads(MODULES.read_text(encoding="utf-8"))["profiles"]
        for profile in ("daily", "debug", "recovery"):
            self.assertIn(
                "soc/sm8150/charger-fg",
                modules[profile],
                msg=f"charger-fg module must be enabled in {profile} profile",
            )
        enabled = {info.path: info for info in contract.enabled_module_specs(ROOT)}
        self.assertIn("soc/sm8150/charger-fg", enabled)
        data = json.loads(MODULE_JSON.read_text(encoding="utf-8"))
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["name"], "sm8150_charger_fg")
        self.assertEqual(data["subsystem"], "platform")
        self.assertEqual(data["depends"], [])
        self.assertEqual(data["sources"], ["src/sm8150_charger_fg.c"])
        self.assertEqual(
            data["exports"],
            [
                "include/sm8150_charger_fg.h",
                "include/sm8150_charger_fg_facts.h",
            ],
        )
        self.assertEqual(data["link_check"]["symbol"], "sm8150_charger_read_status")
        self.assertEqual(
            data["link_check"]["marker"], "raphael-ios18-sm8150-charger-fg-module"
        )
        self.assertEqual(len(data["tests"]), 1)
        self.assertEqual(data["tests"][0]["name"], "sm8150_charger_fg_host")

        manifest = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema_version"], 1)
        self.assertEqual(manifest["name"], "platform")
        self.assertEqual(manifest["status"], "porting")
        self.assertIn("soc/sm8150/charger-fg", manifest["modules"])
        self.assertIn(
            "drivers/soc/sm8150/charger-fg/tests/test_charger_fg.c",
            manifest["host_tests"],
        )
        self.assertIn("tests/test_charger_fg.py", manifest["host_tests"])
        self.assertEqual(manifest["device_smoke"], [])
        self.assertEqual(manifest["boot_args"], [])
        self.assertEqual(manifest["evidence"], [])
        self.assertIn("charger", manifest["next_action"].lower())
        joined_limits = "\n".join(manifest["limits"])
        self.assertIn("Charging curves", joined_limits)
        self.assertIn("T-M2-16", joined_limits)
        self.assertNotIn("charger/fuel gauge are out of scope (M2)", joined_limits)


class ChargerFgMutationTest(unittest.TestCase):
    def _mutate(
        self,
        file_rel: str,
        old: str,
        new: str,
        defect: str,
    ) -> None:
        if _compiler() is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            include = work / "include"
            src = work / "src"
            tests = work / "tests"
            shutil.copytree(MODULE_DIR / "include", include)
            shutil.copytree(MODULE_DIR / "src", src)
            shutil.copytree(MODULE_DIR / "tests", tests)
            baseline = _compile_and_run(
                include,
                src / "sm8150_charger_fg.c",
                tests / "test_charger_fg.c",
                work / "baseline",
            )
            self.assertEqual(
                baseline.returncode, 0, msg=f"baseline failed:\n{baseline.stderr}"
            )
            self.assertIn("all checks passed", baseline.stdout)
            target = work / file_rel
            text = target.read_text(encoding="utf-8")
            self.assertIn(old, text, msg=f"mutation anchor not found for {defect}")
            target.write_text(text.replace(old, new, 1), encoding="utf-8")
            mutated = _compile_and_run(
                include,
                src / "sm8150_charger_fg.c",
                tests / "test_charger_fg.c",
                work / "mutated",
            )
            self.assertNotEqual(
                mutated.returncode,
                0,
                msg=f"sm8150_charger_fg_host must fail when {defect}\n"
                f"stdout={mutated.stdout}",
            )
            self.assertIn(
                "FAIL:",
                mutated.stderr,
                msg=f"mutation for {defect} must fail at runtime assertion:\n"
                f"{mutated.stderr}",
            )

    def test_mutation_wrong_smb5_status_register(self) -> None:
        self._mutate(
            "src/sm8150_charger_fg.c",
            "        (uint16_t)(SM8150_CHARGER_FG_FACT_SMB5_USBIN_BASE +\n"
            "                   SM8150_CHARGER_FG_FACT_SMB5_INT_RT_STS_OFFSET),\n"
            "        &usbin_rt_sts);",
            "        (uint16_t)(SM8150_CHARGER_FG_FACT_SMB5_USBIN_BASE +\n"
            "                   SM8150_CHARGER_FG_FACT_SMB5_INT_RT_STS_OFFSET + 1u),\n"
            "        &usbin_rt_sts);",
            "SMB5 status read uses the wrong USBIN_INT_RT_STS register",
        )

    def test_mutation_wrong_smb5_status_bit(self) -> None:
        self._mutate(
            "src/sm8150_charger_fg.c",
            "         bit_mask(SM8150_CHARGER_FG_FACT_SMB5_USBIN_PLUGIN_RT_STS_BIT)) != 0u;",
            "         bit_mask(SM8150_CHARGER_FG_FACT_SMB5_USBIN_PLUGIN_RT_STS_BIT + 1u)) != 0u;",
            "USBIN plugin uses the wrong status bit",
        )

    def test_mutation_wrong_gen4_fg_bitfield(self) -> None:
        self._mutate(
            "src/sm8150_charger_fg.c",
            "         bit_mask(SM8150_CHARGER_FG_FACT_FG_GEN4_WDOG_EXP_BIT)) != 0u;",
            "         bit_mask(SM8150_CHARGER_FG_FACT_FG_GEN4_WDOG_EXP_BIT + 1u)) != 0u;",
            "FG GEN4 watchdog-expired bit is decoded from the wrong bit",
        )

    def test_mutation_wrong_charge_status_mask(self) -> None:
        self._mutate(
            "include/sm8150_charger_fg_facts.h",
            "#define SM8150_CHARGER_FG_FACT_SMB5_BATT_CHARGER_STATUS_MASK 0x07u",
            "#define SM8150_CHARGER_FG_FACT_SMB5_BATT_CHARGER_STATUS_MASK 0x0fu",
            "SMB5 charge status mask accepts bits outside the 3-bit state",
        )

    def test_mutation_wrong_icl_conversion_step(self) -> None:
        self._mutate(
            "include/sm8150_charger_fg_facts.h",
            "#define SM8150_CHARGER_FG_FACT_SMB5_ICL_STEP_UA              50000u",
            "#define SM8150_CHARGER_FG_FACT_SMB5_ICL_STEP_UA              25000u",
            "SMB5 ICL step/raw conversion constant is wrong",
        )

    def test_mutation_allows_unaligned_icl_unit(self) -> None:
        self._mutate(
            "src/sm8150_charger_fg.c",
            "    if (step_ua == 0u || ((icl_ua - min_ua) % step_ua) != 0u) {\n"
            "        return SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT;\n"
            "    }\n",
            "    if (step_ua == 0u) {\n"
            "        return SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT;\n"
            "    }\n",
            "unaligned ICL microamp request is accepted",
        )

    def test_mutation_drops_board_icl_cap(self) -> None:
        self._mutate(
            "src/sm8150_charger_fg.c",
            "    if (icl_ua > cap_ua) {\n"
            "        return SM8150_CHARGER_FG_ERR_LIMIT;\n"
            "    }\n",
            "    if (icl_ua > cap_ua && cap_ua == 0u) {\n"
            "        return SM8150_CHARGER_FG_ERR_LIMIT;\n"
            "    }\n",
            "ICL request above board qcom,usb-icl-ua cap is accepted",
        )

    def test_mutation_unauthorized_write_escape(self) -> None:
        self._mutate(
            "src/sm8150_charger_fg.c",
            "    return false;\n}\n\nenum sm8150_charger_fg_status sm8150_charger_write_masked(",
            "    return true;\n}\n\nenum sm8150_charger_fg_status sm8150_charger_write_masked(",
            "unauthorized SMB5 register/mask write is allowed",
        )

    def test_mutation_swallowed_transport_error(self) -> None:
        self._mutate(
            "src/sm8150_charger_fg.c",
            "    if (backend->read(backend->ctx, PM8150B_USID, addr, value, 1u) != 0) {\n"
            "        return SM8150_CHARGER_FG_ERR_TRANSPORT;\n"
            "    }\n",
            "    if (backend->read(backend->ctx, PM8150B_USID, addr, value, 1u) != 0) {\n"
            "        return SM8150_CHARGER_FG_OK;\n"
            "    }\n",
            "SMB5/FG transport read error is swallowed",
        )

    def test_mutation_wrong_fg_shadow_retry_count(self) -> None:
        self._mutate(
            "include/sm8150_charger_fg_facts.h",
            "#define SM8150_CHARGER_FG_FACT_FG_SHADOW_READ_MAX_TRIES      5u",
            "#define SM8150_CHARGER_FG_FACT_FG_SHADOW_READ_MAX_TRIES      4u",
            "FG shadow compare retries fewer than the pinned five attempts",
        )

    def test_mutation_drops_ibatt_sign_extension(self) -> None:
        self._mutate(
            "src/sm8150_charger_fg.c",
            "    signed_raw = (int32_t)(int16_t)raw;",
            "    signed_raw = (int32_t)raw;",
            "negative FG IBATT samples lose sign extension",
        )

    def test_mutation_drops_temp_sign_extension(self) -> None:
        self._mutate(
            "src/sm8150_charger_fg.c",
            "    if ((value & (int32_t)(1u << sign_index)) != 0) {\n"
            "        value -= (int32_t)(1u << (sign_index + 1u));\n"
            "    }\n",
            "    if (0) {\n"
            "        value -= (int32_t)(1u << (sign_index + 1u));\n"
            "    }\n",
            "negative FG battery temperature loses sign extension",
        )

    def test_mutation_wrong_input_policy_limit(self) -> None:
        self._mutate(
            "src/sm8150_charger_fg.c",
            "    case SM8150_CHARGER_TYPE_DCP:\n"
            "    case SM8150_CHARGER_TYPE_OCP:\n"
            "        target_ua = SM8150_CHARGER_FG_FACT_SMB5_DCP_UA;\n"
            "        break;\n",
            "    case SM8150_CHARGER_TYPE_DCP:\n"
            "    case SM8150_CHARGER_TYPE_OCP:\n"
            "        target_ua = SM8150_CHARGER_FG_FACT_SMB5_SDP_100MA_UA;\n"
            "        break;\n",
            "DCP/OCP input policy picks the wrong microamp limit",
        )


if __name__ == "__main__":
    unittest.main()
