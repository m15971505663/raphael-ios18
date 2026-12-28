"""Host tests for the power-policy portable module constants and failability.

These tests catch:
  - drift between boards/raphael/board.toml [power] PON mode values and the
    exported POWER_POLICY_PON_REASON_* constants;
  - a C host test that silently passes when the bootloader/recovery mapping is
    swapped (wrong PON spare reason -> wrong boot mode);
  - a C host test that silently passes when the halt fallback phase is ordered
    before the primary shutdown phase (wrong halt/fallback priority).
"""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODULE_DIR = ROOT / "drivers" / "protocol" / "power-policy"
HEADER = MODULE_DIR / "include" / "power_policy.h"
SOURCE = MODULE_DIR / "src" / "power_policy.c"
TEST_SOURCE = MODULE_DIR / "tests" / "test_power_policy.c"
BOARD = ROOT / "boards" / "raphael" / "board.toml"

REASON_RE = re.compile(
    r"^#define\s+POWER_POLICY_PON_REASON_(NONE|BOOTLOADER|RECOVERY)\s+"
    r"(0x[0-9A-Fa-f]+)u\s*$",
    re.MULTILINE,
)


def _compiler() -> str | None:
    return shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")


def _header_reasons() -> dict[str, int]:
    text = HEADER.read_text(encoding="utf-8")
    return {name: int(value, 16) for name, value in REASON_RE.findall(text)}


def _compile_and_run(include_dir: Path, source: Path, test_source: Path, out: Path) -> subprocess.CompletedProcess:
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


class PowerPolicyConstantsTest(unittest.TestCase):
    def test_header_constants_match_board_toml(self) -> None:
        board = tomllib.loads(BOARD.read_text(encoding="utf-8"))
        power = board["power"]
        reasons = _header_reasons()
        self.assertEqual(
            reasons.get("BOOTLOADER"),
            int(power["pon_bootloader_mode"], 16),
            msg="POWER_POLICY_PON_REASON_BOOTLOADER drifted from board.toml pon_bootloader_mode",
        )
        self.assertEqual(
            reasons.get("RECOVERY"),
            int(power["pon_recovery_mode"], 16),
            msg="POWER_POLICY_PON_REASON_RECOVERY drifted from board.toml pon_recovery_mode",
        )
        self.assertEqual(reasons.get("NONE"), 0)

    def test_reset_type_mapping_source_is_pinned_and_cited(self) -> None:
        pins = tomllib.loads(
            (ROOT / "pins" / "linux-reference.toml").read_text(encoding="utf-8")
        )
        mainline = pins["mainline"]
        self.assertEqual(
            mainline["commit"], "adc218676eef25575469234709c2d87185ca223a"
        )
        for rel in (
            "drivers/input/misc/pm8941-pwrkey.c",
            "drivers/power/reset/qcom-pon.c",
            "drivers/power/reset/reboot-mode.c",
        ):
            self.assertIn(
                rel,
                mainline["paths"],
                msg=f"missing pinned Linux reset/PON source path: {rel}",
            )
        for path in (HEADER, SOURCE, MODULE_DIR / "README.md"):
            text = path.read_text(encoding="utf-8")
            self.assertIn(
                "pm8941-pwrkey.c:116-128",
                text,
                msg=f"{path.relative_to(ROOT)} must cite pinned pm8941-pwrkey.c:116-128 reset-type mapping",
            )

    def test_host_test_fails_on_swapped_reason_mapping(self) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            include = work / "include"
            src = work / "src"
            tests = work / "tests"
            include.mkdir()
            src.mkdir()
            tests.mkdir()
            header_text = HEADER.read_text(encoding="utf-8")
            source_text = SOURCE.read_text(encoding="utf-8")
            test_text = TEST_SOURCE.read_text(encoding="utf-8")
            (include / "power_policy.h").write_text(header_text, encoding="utf-8")
            (src / "power_policy.c").write_text(source_text, encoding="utf-8")
            (tests / "test_power_policy.c").write_text(test_text, encoding="utf-8")
            baseline = _compile_and_run(
                include,
                src / "power_policy.c",
                tests / "test_power_policy.c",
                work / "baseline",
            )
            self.assertEqual(
                baseline.returncode,
                0,
                msg=f"baseline power_policy_host must pass:\n{baseline.stderr}",
            )

            swapped = header_text.replace(
                "#define POWER_POLICY_PON_REASON_RECOVERY   0x1u",
                "#define POWER_POLICY_PON_REASON_RECOVERY   0x2u",
            ).replace(
                "#define POWER_POLICY_PON_REASON_BOOTLOADER 0x2u",
                "#define POWER_POLICY_PON_REASON_BOOTLOADER 0x1u",
            )
            self.assertNotEqual(swapped, header_text, msg="expected header constants not found")
            (include / "power_policy.h").write_text(swapped, encoding="utf-8")
            mutated = _compile_and_run(
                include,
                src / "power_policy.c",
                tests / "test_power_policy.c",
                work / "swapped",
            )
            self.assertNotEqual(
                mutated.returncode,
                0,
                msg="power_policy_host must fail when bootloader/recovery PON reasons are swapped",
            )
            self.assertIn("FAIL:", mutated.stderr)

    def test_host_test_fails_on_fallback_before_primary(self) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            include = work / "include"
            src = work / "src"
            tests = work / "tests"
            include.mkdir()
            src.mkdir()
            tests.mkdir()
            (include / "power_policy.h").write_text(
                HEADER.read_text(encoding="utf-8"), encoding="utf-8"
            )
            (tests / "test_power_policy.c").write_text(
                TEST_SOURCE.read_text(encoding="utf-8"), encoding="utf-8"
            )
            source_text = SOURCE.read_text(encoding="utf-8")
            primary = (
                "    append_step(&plan, POWER_POLICY_STEP_SET_PON_RESET_TYPE,\n"
                "                POWER_POLICY_PON_RESET_SHUTDOWN, POWER_POLICY_PON_REASON_NONE, false);\n"
                "    append_step(&plan, POWER_POLICY_STEP_TRIGGER_PON_RESET,\n"
                "                POWER_POLICY_PON_RESET_SHUTDOWN, POWER_POLICY_PON_REASON_NONE, false);\n"
            )
            fallback = (
                "    append_step(&plan, POWER_POLICY_STEP_SET_PON_RESET_TYPE,\n"
                "                POWER_POLICY_PON_RESET_HARD, POWER_POLICY_PON_REASON_NONE, true);\n"
                "    append_step(&plan, POWER_POLICY_STEP_TRIGGER_PON_RESET,\n"
                "                POWER_POLICY_PON_RESET_HARD, POWER_POLICY_PON_REASON_NONE, true);\n"
            )
            self.assertIn(primary, source_text, msg="halt primary block not found in source")
            self.assertIn(fallback, source_text, msg="halt fallback block not found in source")
            mutated_source = source_text.replace(primary + fallback, fallback + primary)
            self.assertNotEqual(mutated_source, source_text)
            (src / "power_policy.c").write_text(mutated_source, encoding="utf-8")
            mutated = _compile_and_run(
                include,
                src / "power_policy.c",
                tests / "test_power_policy.c",
                work / "reordered",
            )
            self.assertNotEqual(
                mutated.returncode,
                0,
                msg="power_policy_host must fail when halt fallback precedes primary shutdown",
            )
            self.assertIn("FAIL:", mutated.stderr)


if __name__ == "__main__":
    unittest.main()
