"""Host tests for the T-M1-10 SM8150/raphael platform driver module.

These tests catch:
  - drift between boards/raphael/board.toml [power] facts and the exported
    PLATFORM_* constants;
  - missing/mis-pinned Linux sources or line-number citations for the PON,
    RTC and SPMI register/sequence facts;
  - missing module wiring in boards/raphael/modules.toml, platform manifest or
    module.json (enabled profiles, dependency, link_check marker/symbol);
  - a C host test that silently passes when the public PON write whitelist is
    opened, the PON reset-type encoding is wrong, the PON enable-register
    revision selection is wrong, or the RTC write byte order is changed.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODULE_DIR = ROOT / "drivers" / "soc" / "sm8150" / "platform"
PLATFORM_HEADER = MODULE_DIR / "include" / "sm8150_platform.h"
PLATFORM_SOURCE = MODULE_DIR / "src" / "sm8150_platform.c"
PLATFORM_TEST = MODULE_DIR / "tests" / "test_platform.c"
POWER_POLICY_DIR = ROOT / "drivers" / "protocol" / "power-policy"
BOARD = ROOT / "boards" / "raphael" / "board.toml"
MODULES = ROOT / "boards" / "raphael" / "modules.toml"
MANIFEST = ROOT / "kernel" / "subsystems" / "platform" / "manifest.toml"
PINS = ROOT / "pins" / "linux-reference.toml"

DEFINE_RE = re.compile(
    r"^#define\s+(PLATFORM_[A-Z0-9_]+)\s+(0x[0-9A-Fa-f]+|\d+)u\s*$",
    re.MULTILINE,
)
LINUX_REF_RE = re.compile(
    r"^linux:(mainline|raphael-dts):([A-Za-z0-9_./-]+\.(?:dts|dtsi|c|h)):"
    r"([1-9][0-9]*)(?:-([1-9][0-9]*))?$"
)


def _compiler() -> str | None:
    return shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")


def _header_defines() -> dict[str, int]:
    text = PLATFORM_HEADER.read_text(encoding="utf-8")
    return {name: int(value, 0) for name, value in DEFINE_RE.findall(text)}


def _copy_sources(target: Path) -> tuple[Path, Path]:
    platform = target / "drivers" / "soc" / "sm8150" / "platform"
    power_policy = target / "drivers" / "protocol" / "power-policy"
    for rel in (
        "include/sm8150_platform.h",
        "src/sm8150_platform.c",
        "tests/test_platform.c",
    ):
        destination = platform / rel
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(MODULE_DIR / rel, destination)
    for rel in ("include/power_policy.h", "src/power_policy.c"):
        destination = power_policy / rel
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(POWER_POLICY_DIR / rel, destination)
    return platform, power_policy


def _compile_and_run(root: Path, output: Path) -> subprocess.CompletedProcess:
    compiler = _compiler()
    assert compiler is not None
    platform = root / "drivers" / "soc" / "sm8150" / "platform"
    power_policy = root / "drivers" / "protocol" / "power-policy"
    built = subprocess.run(
        [
            compiler,
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-O2",
            f"-I{platform / 'include'}",
            f"-I{power_policy / 'include'}",
            str(platform / "tests" / "test_platform.c"),
            str(platform / "src" / "sm8150_platform.c"),
            str(power_policy / "src" / "power_policy.c"),
            "-o",
            str(output),
        ],
        capture_output=True,
        text=True,
    )
    if built.returncode != 0:
        return built
    return subprocess.run([str(output)], capture_output=True, text=True)


class PlatformConstantsAndSourcesTest(unittest.TestCase):
    def test_header_constants_match_board_toml(self) -> None:
        power = tomllib.loads(BOARD.read_text(encoding="utf-8"))["power"]
        defines = _header_defines()
        expected = {
            "PLATFORM_PM8150_USID": power["pmic_spmi_usid"],
            "PLATFORM_PON_BASE": int(power["pon_reg"], 16),
            "PLATFORM_PON_BLOCK_SIZE": int(power["pon_block_size"], 16),
            "PLATFORM_PON_REV2_OFFSET": int(power["pon_rev2_offset"], 16),
            "PLATFORM_PON_SPARE_OFFSET": int(power["pon_spare_offset"], 16),
            "PLATFORM_PON_SPARE_TOP_BIT": power["pon_spare_top_bit"],
            "PLATFORM_PON_SPARE_REASON_SHIFT": power["pon_spare_reason_shift"],
            "PLATFORM_PON_RESET_CTL_OFFSET": int(power["pon_reset_ctl_offset"], 16),
            "PLATFORM_PON_RESET_CTL2_OFFSET": int(power["pon_reset_ctl2_offset"], 16),
            "PLATFORM_PON_RESET_ENABLE_BIT": power["pon_reset_enable_bit"],
            "PLATFORM_PON_RESET_TYPE_MASK": int(power["pon_reset_type_mask"], 16),
            "PLATFORM_PON_RESET_TYPE_WARM": power["pon_reset_type_warm"],
            "PLATFORM_PON_RESET_TYPE_SHUTDOWN": power["pon_reset_type_shutdown"],
            "PLATFORM_PON_RESET_TYPE_HARD": power["pon_reset_type_hard"],
            "PLATFORM_PON_ENABLE_DELAY_MIN_US": power["pon_enable_delay_min_us"],
            "PLATFORM_PON_ENABLE_DELAY_MAX_US": power["pon_enable_delay_max_us"],
            "PLATFORM_RTC_BASE": int(power["rtc_reg"], 16),
            "PLATFORM_RTC_ALARM_BASE": int(power["rtc_alarm_reg"], 16),
            "PLATFORM_RTC_BLOCK_SIZE": int(power["rtc_block_size"], 16),
            "PLATFORM_RTC_CTRL_OFFSET": int(power["rtc_ctrl_offset"], 16),
            "PLATFORM_RTC_WRITE_OFFSET": int(power["rtc_write_offset"], 16),
            "PLATFORM_RTC_READ_OFFSET": int(power["rtc_read_offset"], 16),
            "PLATFORM_RTC_ALARM_CTRL_OFFSET": int(
                power["rtc_alarm_ctrl_offset"], 16
            ),
            "PLATFORM_RTC_ENABLE_BIT": power["rtc_enable_bit"],
            "PLATFORM_RTC_ALARM_ENABLE_BIT": power["rtc_alarm_enable_bit"],
            "PLATFORM_RTC_TIME_REG_BYTES": power["rtc_time_reg_bytes"],
        }
        for name, value in expected.items():
            self.assertIn(name, defines, msg=f"missing header constant {name}")
            self.assertEqual(
                defines[name],
                value,
                msg=f"{name} drifted from board.toml [power]",
            )
        self.assertEqual(defines["PLATFORM_SPMI_MAX_SLAVE_ID"], 16)
        self.assertEqual(defines["PLATFORM_SPMI_CMD_EXT_WRITEL"], 0x30)
        self.assertEqual(defines["PLATFORM_SPMI_CMD_EXT_READL"], 0x38)
        self.assertEqual(defines["PLATFORM_SPMI_MAX_EXT_LEN"], 8)

    def test_board_power_facts_have_pinned_sources(self) -> None:
        board = tomllib.loads(BOARD.read_text(encoding="utf-8"))
        pins = tomllib.loads(PINS.read_text(encoding="utf-8"))
        power = board["power"]
        sources = power["sources"]
        new_fields = (
            "pon_block_size",
            "pon_rev2_offset",
            "pon_spare_offset",
            "pon_spare_top_bit",
            "pon_spare_reason_shift",
            "pon_reset_ctl_offset",
            "pon_reset_ctl2_offset",
            "pon_reset_enable_bit",
            "pon_reset_type_mask",
            "pon_reset_type_warm",
            "pon_reset_type_shutdown",
            "pon_reset_type_hard",
            "pon_enable_delay_min_us",
            "pon_enable_delay_max_us",
            "rtc_block_size",
            "rtc_ctrl_offset",
            "rtc_write_offset",
            "rtc_read_offset",
            "rtc_alarm_ctrl_offset",
            "rtc_enable_bit",
            "rtc_alarm_enable_bit",
            "rtc_time_reg_bytes",
        )
        for field in new_fields:
            self.assertIn(field, power)
            self.assertIn(field, sources, msg=f"missing source for [power].{field}")
            ref = sources[field]
            match = LINUX_REF_RE.fullmatch(str(ref))
            self.assertIsNotNone(match, msg=f"not a pinned linux source: {ref}")
            pin, path, start, end = match.groups()
            self.assertIn(path, pins[pin]["paths"], msg=f"path not pinned: {path}")
            if end is not None:
                self.assertGreaterEqual(int(end), int(start))

    def test_pinned_linux_sources_and_citations(self) -> None:
        pins = tomllib.loads(PINS.read_text(encoding="utf-8"))
        mainline = pins["mainline"]
        self.assertEqual(
            mainline["commit"], "adc218676eef25575469234709c2d87185ca223a"
        )
        for rel in (
            "drivers/input/misc/pm8941-pwrkey.c",
            "drivers/power/reset/qcom-pon.c",
            "drivers/power/reset/reboot-mode.c",
            "drivers/rtc/rtc-pm8xxx.c",
            "drivers/spmi/spmi.c",
            "include/linux/spmi.h",
            "drivers/base/regmap/regmap-spmi.c",
            "drivers/mfd/qcom-spmi-pmic.c",
        ):
            self.assertIn(rel, mainline["paths"], msg=f"missing pinned path {rel}")
        self.assertIn(
            "arch/arm64/boot/dts/qcom/pm8150.dtsi",
            pins["raphael-dts"]["paths"],
        )
        combined = "\n".join(
            path.read_text(encoding="utf-8")
            for path in (PLATFORM_HEADER, PLATFORM_SOURCE, MODULE_DIR / "README.md")
        )
        for citation in (
            "pm8941-pwrkey.c:39-45",
            "pm8941-pwrkey.c:95-145",
            "pm8941-pwrkey.c:110-114",
            "qcom-pon.c:15-18",
            "qcom-pon.c:37-40",
            "rtc-pm8xxx.c:121-150",
            "rtc-pm8xxx.c:188-237",
            "rtc-pm8xxx.c:429-437",
            "include/linux/spmi.h:12,27-28",
            "spmi.c:185-194,262-271",
        ):
            self.assertIn(citation, combined, msg=f"missing citation {citation}")

    def test_module_manifest_and_enabled_profiles(self) -> None:
        module = json.loads((MODULE_DIR / "module.json").read_text(encoding="utf-8"))
        self.assertEqual(module["name"], "sm8150_platform")
        self.assertEqual(module["subsystem"], "platform")
        self.assertEqual(module["depends"], ["protocol/power-policy"])
        self.assertEqual(
            module["exports"],
            [
                "include/sm8150_platform.h",
                "include/sm8150_platform_backend.h",
                "include/sm8150_ram_guard.h",
                "include/sm8150_gicv3.h",
            ],
        )
        self.assertIn("src/sm8150_platform_backend.c", module["sources"])
        self.assertIn(
            {
                "name": "sm8150_platform_backend_host",
                "sources": [
                    "tests/test_platform_backend.c",
                    "src/sm8150_platform_backend.c",
                    "src/sm8150_platform.c",
                ],
            },
            module["tests"],
        )
        self.assertEqual(module["link_check"]["symbol"], "platform_reboot")
        self.assertEqual(
            module["link_check"]["marker"],
            "raphael-ios18-sm8150-platform-module",
        )
        source = PLATFORM_SOURCE.read_text(encoding="utf-8")
        self.assertIn(module["link_check"]["symbol"], source)
        self.assertIn(module["link_check"]["marker"], source)

        modules = tomllib.loads(MODULES.read_text(encoding="utf-8"))["profiles"]
        for profile in ("daily", "debug", "recovery"):
            self.assertIn("protocol/power-policy", modules[profile])
            self.assertIn("soc/sm8150/platform", modules[profile])
        manifest = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))
        self.assertIn("protocol/power-policy", manifest["modules"])
        self.assertIn("soc/sm8150/platform", manifest["modules"])
        self.assertIn(
            "drivers/soc/sm8150/platform/tests/test_platform.c",
            manifest["host_tests"],
        )
        self.assertIn("tests/test_platform_driver.py", manifest["host_tests"])
        self.assertEqual(manifest["boot_args"], [])


class PlatformHostTestFailabilityTest(unittest.TestCase):
    def _run_variant(self, mutator=None) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            platform, _ = _copy_sources(work)
            if mutator is not None:
                mutator(platform)
            return _compile_and_run(work, work / "platform_host")

    def test_baseline_passes(self) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        result = self._run_variant()
        self.assertEqual(
            result.returncode,
            0,
            msg=f"baseline sm8150_platform_host must pass:\n{result.stderr}",
        )
        self.assertIn("all checks passed", result.stdout)

    def _assert_mutation_fails(self, mutator, defect: str) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        result = self._run_variant(mutator)
        self.assertNotEqual(
            result.returncode,
            0,
            msg=f"sm8150_platform_host must fail when {defect}",
        )
        self.assertIn("FAIL:", result.stderr)

    def test_host_test_fails_on_public_pon_write_escape(self) -> None:
        def mutate(platform: Path) -> None:
            path = platform / "src" / "sm8150_platform.c"
            text = path.read_text(encoding="utf-8")
            original = (
                "    { PLATFORM_PM8150_USID, PLATFORM_PON_BASE, "
                "PLATFORM_PON_END, true, false },"
            )
            replacement = (
                "    { PLATFORM_PM8150_USID, PLATFORM_PON_BASE, "
                "PLATFORM_PON_END, true, true },"
            )
            self.assertIn(original, text, msg="PON whitelist row not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(mutate, "public PON writes are allowed")

    def test_host_test_fails_on_wrong_reset_type_encoding(self) -> None:
        def mutate(platform: Path) -> None:
            path = platform / "include" / "sm8150_platform.h"
            text = path.read_text(encoding="utf-8")
            original = "#define PLATFORM_PON_RESET_TYPE_HARD 7u"
            replacement = "#define PLATFORM_PON_RESET_TYPE_HARD 4u"
            self.assertIn(original, text, msg="reset-type constant not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(mutate, "hard reset type encoding changes")

    def test_host_test_fails_on_wrong_enable_register_revision(self) -> None:
        def mutate(platform: Path) -> None:
            path = platform / "src" / "sm8150_platform.c"
            text = path.read_text(encoding="utf-8")
            original = (
                "    uint16_t offset = platform_state.pon_revision == 0u\n"
                "                          ? (uint16_t)PLATFORM_PON_RESET_CTL_OFFSET\n"
                "                          : (uint16_t)PLATFORM_PON_RESET_CTL2_OFFSET;"
            )
            replacement = (
                "    uint16_t offset = (uint16_t)PLATFORM_PON_RESET_CTL2_OFFSET;"
            )
            self.assertIn(original, text, msg="enable register selection not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(
            mutate, "PON revision 0 uses CTL2 instead of RST_CTL"
        )

    def test_host_test_fails_on_rtc_write_order_swap(self) -> None:
        def mutate(platform: Path) -> None:
            path = platform / "src" / "sm8150_platform.c"
            text = path.read_text(encoding="utf-8")
            original = (
                "    status = platform_spmi_raw_write(PLATFORM_PM8150_USID, write_reg, &zero,\n"
                "                                     1u);\n"
                "    if (status != PLATFORM_OK) {\n"
                "        return status;\n"
                "    }\n"
                "    status = platform_spmi_raw_write(\n"
                "        PLATFORM_PM8150_USID, (uint16_t)(write_reg + 1u), &bytes[1],\n"
                "        sizeof(bytes) - 1u);\n"
                "    if (status != PLATFORM_OK) {\n"
                "        return status;\n"
                "    }\n"
            )
            replacement = (
                "    status = platform_spmi_raw_write(\n"
                "        PLATFORM_PM8150_USID, (uint16_t)(write_reg + 1u), &bytes[1],\n"
                "        sizeof(bytes) - 1u);\n"
                "    if (status != PLATFORM_OK) {\n"
                "        return status;\n"
                "    }\n"
                "    status = platform_spmi_raw_write(PLATFORM_PM8150_USID, write_reg, &zero,\n"
                "                                     1u);\n"
                "    if (status != PLATFORM_OK) {\n"
                "        return status;\n"
                "    }\n"
            )
            self.assertIn(original, text, msg="RTC write order block not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(mutate, "RTC bytes1..3 are written before LSB zero")


if __name__ == "__main__":
    unittest.main()
