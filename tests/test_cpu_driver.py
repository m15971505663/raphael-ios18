"""Host tests for the T-M1-12 SM8150/raphael PSCI CPU bring-up module.

These tests catch:
  - drift between boards/raphael/board.toml [cpu], the per-core facts header
    and the public SM8150_CPU_*/PSCI constants;
  - missing/unpinned Linux source citations for CPU topology, PSCI function
    IDs/encoding, conduit, version and error mapping;
  - missing validator rules for [cpu] sources, core count/index/MPIDR/name
    uniqueness, cluster/frequency-domain bounds and hex formats;
  - missing module wiring in modules.toml/cpu manifest/module.json or a
    platform/clock dependency cycle;
  - a C host test that silently passes when the topology MPIDR mapping, CPU_ON
    function ID, boot-core guard, PSCI < 0.2 rejection, PSCI error propagation
    or CPUSS clock error propagation is broken.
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
MODULE_DIR = ROOT / "drivers" / "soc" / "sm8150" / "cpu"
PUBLIC_HEADER = MODULE_DIR / "include" / "sm8150_cpu.h"
FACTS_HEADER = MODULE_DIR / "include" / "sm8150_cpu_facts.h"
SOURCE = MODULE_DIR / "src" / "sm8150_cpu.c"
HOST_TEST = MODULE_DIR / "tests" / "test_cpu.c"
BOARD = ROOT / "boards" / "raphael" / "board.toml"
MODULES = ROOT / "boards" / "raphael" / "modules.toml"
MANIFEST = ROOT / "kernel" / "subsystems" / "cpu" / "manifest.toml"
PINS = ROOT / "pins" / "linux-reference.toml"
CLOCK_DIR = ROOT / "drivers" / "soc" / "sm8150" / "clock-rpmh"
PLATFORM_DIR = ROOT / "drivers" / "soc" / "sm8150" / "platform"
POWER_POLICY_DIR = ROOT / "drivers" / "protocol" / "power-policy"

LOADER = importlib.machinery.SourceFileLoader("raphael_check_cpu", str(ROOT / "tools" / "check"))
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
EXPECTED_CORES = (
    (0, "cpu0", 0x0, 0, 488, 0),
    (1, "cpu1", 0x100, 0, 488, 0),
    (2, "cpu2", 0x200, 0, 488, 0),
    (3, "cpu3", 0x300, 0, 488, 0),
    (4, "cpu4", 0x400, 0, 1024, 1),
    (5, "cpu5", 0x500, 0, 1024, 1),
    (6, "cpu6", 0x600, 0, 1024, 1),
    (7, "cpu7", 0x700, 0, 1024, 2),
)


def _compiler() -> str | None:
    return shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")


def _macros(path: Path) -> dict[str, str]:
    return {name: value.strip() for name, value in MACRO_RE.findall(path.read_text(encoding="utf-8"))}


def _uint(text: str) -> int:
    value = text.strip()
    while value and value[-1] in "uUlL":
        value = value[:-1]
    return int(value, 0)


def _parse_int_value(value: object) -> int:
    if isinstance(value, str):
        return int(value, 16)
    assert type(value) is int
    return value


class CpuBoardAndHeaderSyncTest(unittest.TestCase):
    def setUp(self) -> None:
        self.board_data = tomllib.loads(BOARD.read_text(encoding="utf-8"))
        self.cpu = self.board_data["cpu"]
        self.public = _macros(PUBLIC_HEADER)
        self.facts = _macros(FACTS_HEADER)

    def test_repository_board_and_cpu_schema_valid(self) -> None:
        self.assertEqual(check.validate_board(ROOT), [])
        self.assertIn("cpu", self.board_data)

    def test_public_constants_match_board_toml(self) -> None:
        expected_ints = {
            "SM8150_CPU_CORE_COUNT": self.cpu["core_count"],
            "SM8150_CPU_CLUSTER_COUNT": self.cpu["cluster_count"],
            "SM8150_CPU_FREQ_DOMAIN_COUNT": self.cpu["freq_domain_count"],
        }
        for name, value in expected_ints.items():
            self.assertIn(name, self.public, msg=f"missing public macro {name}")
            self.assertEqual(
                _uint(self.public[name]),
                value,
                msg=f"{name} drifted from board.toml [cpu]",
            )
        expected_strings = {
            "SM8150_CPU_COMPATIBLE": self.cpu["compatible"],
            "SM8150_CPU_ENABLE_METHOD": self.cpu["enable_method"],
            "SM8150_CPU_PSCI_COMPATIBLE": self.cpu["psci_compatible"],
            "SM8150_CPU_PSCI_METHOD": self.cpu["psci_method"],
        }
        for name, value in expected_strings.items():
            self.assertIn(name, self.public, msg=f"missing public macro {name}")
            self.assertEqual(self.public[name], f'"{value}"', msg=f"{name} drifted from [cpu]")
        self.assertEqual(_uint(self.public["SM8150_PSCI_FN_VERSION"]), 0x84000000)
        self.assertEqual(_uint(self.public["SM8150_PSCI_FN_CPU_ON"]), 0xC4000003)
        self.assertEqual(_uint(self.public["SM8150_PSCI_FN_AFFINITY_INFO"]), 0xC4000004)
        self.assertEqual(_uint(self.public["SM8150_PSCI_FN_SYSTEM_OFF"]), 0x84000008)
        self.assertEqual(_uint(self.public["SM8150_PSCI_FN_SYSTEM_RESET"]), 0x84000009)
        self.assertEqual(_uint(self.public["SM8150_PSCI_VERSION_MAJOR_SHIFT"]), 16)
        self.assertEqual(_uint(self.public["SM8150_PSCI_VERSION_MINOR_MASK"]), 0xFFFF)
        self.assertEqual(self.public["SM8150_PSCI_RET_DENIED"], "(-3)")
        self.assertEqual(self.public["SM8150_PSCI_AFFINITY_ON_PENDING"], "2u")

    def test_facts_header_matches_board_toml(self) -> None:
        cores = self.cpu["core"]
        self.assertEqual(len(cores), self.cpu["core_count"])
        for core in cores:
            index = core["index"]
            prefix = f"SM8150_CPU_CORE{index}"
            self.assertEqual(
                _uint(self.facts[f"{prefix}_MPIDR"]),
                _parse_int_value(core["mpidr"]),
                msg=f"{prefix}_MPIDR drifted from board.toml",
            )
            self.assertEqual(
                _uint(self.facts[f"{prefix}_CLUSTER"]),
                core["cluster"],
                msg=f"{prefix}_CLUSTER drifted from board.toml",
            )
            self.assertEqual(
                _uint(self.facts[f"{prefix}_CAPACITY_DMIPS_MHZ"]),
                core["capacity_dmips_mhz"],
                msg=f"{prefix}_CAPACITY_DMIPS_MHZ drifted from board.toml",
            )
            self.assertEqual(
                _uint(self.facts[f"{prefix}_FREQ_DOMAIN"]),
                core["freq_domain"],
                msg=f"{prefix}_FREQ_DOMAIN drifted from board.toml",
            )

    def test_recorded_cpu_facts_match_pinned_dts(self) -> None:
        # Pin the DTS-derived table independently of the mirrored headers so a
        # silent change across board.toml and facts header is caught.
        self.assertEqual(self.cpu["core_count"], 8)
        self.assertEqual(self.cpu["cluster_count"], 1)
        self.assertEqual(self.cpu["freq_domain_count"], 3)
        self.assertEqual(self.cpu["compatible"], "qcom,kryo485")
        self.assertEqual(self.cpu["enable_method"], "psci")
        self.assertEqual(self.cpu["psci_compatible"], "arm,psci-1.0")
        self.assertEqual(self.cpu["psci_method"], "smc")
        # T-M1-16: sourced ADT timer/CPU clock facts (mainline sm8150.dtsi
        # timer@17c20000 clock-frequency and cpu0_opp_table max OPP).
        self.assertEqual(self.cpu["timebase_frequency_hz"], 19200000)
        self.assertEqual(self.cpu["cpu0_max_frequency_hz"], 1785600000)
        cores = self.cpu["core"]
        self.assertEqual(
            [
                (
                    c["index"],
                    c["name"],
                    int(c["mpidr"], 16),
                    c["cluster"],
                    c["capacity_dmips_mhz"],
                    c["freq_domain"],
                )
                for c in cores
            ],
            list(EXPECTED_CORES),
        )

    def test_cpu_sources_are_pinned_and_cited(self) -> None:
        pins = tomllib.loads(PINS.read_text(encoding="utf-8"))
        for rel in (
            "arch/arm64/boot/dts/qcom/sm8150.dtsi",
            "arch/arm64/kernel/psci.c",
            "drivers/firmware/psci/psci.c",
            "include/uapi/linux/psci.h",
            "include/linux/arm-smccc.h",
        ):
            self.assertIn(rel, pins["mainline"]["paths"], msg=f"missing pinned path {rel}")
        sources = dict(self.cpu["sources"])
        for key in (
            "core_count",
            "cluster_count",
            "freq_domain_count",
            "compatible",
            "enable_method",
            "psci_compatible",
            "psci_method",
            "timebase_frequency_hz",
            "cpu0_max_frequency_hz",
        ):
            self.assertIn(key, sources, msg=f"missing source for [cpu].{key}")
        for core in self.cpu["core"]:
            sources[f"core:{core['name']}"] = core["source"]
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
            "sm8150.dtsi:47-246",
            "sm8150.dtsi:248-282",
            "sm8150.dtsi:627-629",
            "sm8150.dtsi:4538-4550",
            "psci.h:26-48",
            "psci.h:125-135",
            "psci.c:35-42",
            "psci.c:111-131",
            "psci.c:216-232",
            "psci.c:270-306",
            "psci.c:636-647",
            "arch/arm64/kernel/psci.c:39-45",
            "gcc-sm8150.c:1342-1385",
        ):
            self.assertIn(citation, text, msg=f"missing source citation {citation}")

    def test_cpu_validator_failure_cases(self) -> None:
        base = copy.deepcopy(self.board_data)

        data = copy.deepcopy(base)
        del data["cpu"]["sources"]["core_count"]
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("missing source for core_count" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["cpu"]["core"][0]["source"] = (
            "linux:mainline:drivers/clk/qcom/not-in-pins.c:1"
        )
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("Linux path not listed in pins" in e for e in errors), errors)

        data = copy.deepcopy(base)
        del data["cpu"]["core"][0]["source"]
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("source is required" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["cpu"]["psci_method"] = "bogus"
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("unknown method" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["cpu"]["core_count"] = "8"
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("core_count must be a positive integer" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["cpu"]["core"].pop()
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("does not match core_count" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["cpu"]["core"][1]["index"] = 0
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("duplicate core index" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["cpu"]["core"][1]["index"] = 8
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("index out of range" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["cpu"]["core"][1]["name"] = "cpu0"
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("duplicate core name" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["cpu"]["core"][1]["mpidr"] = "0x0"
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("duplicate MPIDR" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["cpu"]["core"][1]["mpidr"] = "100"
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("mpidr must be a hex string" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["cpu"]["core"][1]["cluster"] = 1
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("cluster out of range" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["cpu"]["core"][1]["freq_domain"] = 3
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("freq_domain out of range" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["cpu"]["core"][1]["capacity_dmips_mhz"] = 0
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(
            any("capacity_dmips_mhz must be a positive integer" in e for e in errors),
            errors,
        )

        data = copy.deepcopy(base)
        del data["cpu"]["sources"]
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("[cpu].sources must be a table" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["cpu"]["sources"]["typo_field"] = "linux:mainline:arch/arm64/boot/dts/qcom/sm8150.dtsi:1"
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("does not name a field in [cpu]" in e for e in errors), errors)

    def test_module_wiring(self) -> None:
        module = json.loads((MODULE_DIR / "module.json").read_text(encoding="utf-8"))
        self.assertEqual(module["name"], "sm8150_cpu")
        self.assertEqual(module["subsystem"], "cpu")
        self.assertEqual(
            module["exports"],
            [
                "include/sm8150_cpu.h",
                "include/sm8150_cpu_backend.h",
                "include/sm8150_cpu_dvfs.h",
            ],
        )
        self.assertIn("src/sm8150_cpu_backend.c", module["sources"])
        self.assertIn("src/sm8150_cpu_dvfs.c", module["sources"])
        self.assertIn(
            {
                "name": "sm8150_cpu_backend_host",
                "sources": [
                    "tests/test_cpu_backend.c",
                    "src/sm8150_cpu_backend.c",
                    "src/sm8150_cpu.c",
                ],
            },
            module["tests"],
        )
        self.assertEqual(
            set(module["depends"]),
            {"soc/sm8150/clock-rpmh", "soc/sm8150/platform"},
        )
        self.assertEqual(module["link_check"]["symbol"], "sm8150_cpu_init")
        self.assertEqual(module["link_check"]["marker"], "raphael-ios18-sm8150-cpu-module")
        source_text = SOURCE.read_text(encoding="utf-8")
        self.assertIn(module["link_check"]["symbol"], source_text)
        self.assertIn(module["link_check"]["marker"], source_text)
        self.assertIn('#include "sm8150_cpu_facts.h"', source_text)
        self.assertIn('#include "sm8150_clock_rpmh.h"', source_text)
        test_text = HOST_TEST.read_text(encoding="utf-8")
        self.assertIn('#include "sm8150_cpu.h"', test_text)
        self.assertIn('#include "sm8150_clock_rpmh.h"', test_text)
        self.assertIn('#include "sm8150_platform.h"', test_text)
        modules = tomllib.loads(MODULES.read_text(encoding="utf-8"))["profiles"]
        for profile in ("daily", "debug", "recovery"):
            self.assertIn("soc/sm8150/cpu", modules[profile])
        manifest = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))
        self.assertEqual(manifest["status"], "porting")
        self.assertEqual(manifest["depends"], ["platform"])
        self.assertIn("soc/sm8150/cpu", manifest["modules"])
        self.assertIn("drivers/soc/sm8150/cpu/tests/test_cpu.c", manifest["host_tests"])
        self.assertIn("tests/test_cpu_driver.py", manifest["host_tests"])
        self.assertEqual(len(manifest["boot_args"]), 1)
        cpus_arg = manifest["boot_args"][0]
        self.assertEqual(cpus_arg["name"], "cpus")
        self.assertEqual(cpus_arg["kind"], "debug-only")
        self.assertEqual(cpus_arg["default"], "1")
        self.assertEqual(cpus_arg["owner"], "cpu")
        self.assertIsInstance(cpus_arg["description"], str)
        self.assertIn("machine_routines.c", cpus_arg["source"])
        self.assertTrue(any("cpufreq" in limit for limit in manifest["limits"]))
        self.assertEqual(check.validate_config_truth(ROOT), [])
        self.assertEqual(check.validate_board(ROOT), [])


class CpuHostTestFailabilityTest(unittest.TestCase):
    def _run_variant(self, mutator=None) -> subprocess.CompletedProcess:
        compiler = _compiler()
        assert compiler is not None
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            module = work / "cpu"
            shutil.copytree(MODULE_DIR, module)
            if mutator is not None:
                mutator(module)
            output = work / "cpu_host"
            built = subprocess.run(
                [
                    compiler,
                    "-std=c11",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-O2",
                    f"-I{module / 'include'}",
                    f"-I{CLOCK_DIR / 'include'}",
                    f"-I{PLATFORM_DIR / 'include'}",
                    f"-I{POWER_POLICY_DIR / 'include'}",
                    str(module / "tests" / "test_cpu.c"),
                    str(module / "src" / "sm8150_cpu.c"),
                    str(CLOCK_DIR / "src" / "sm8150_clock_rpmh.c"),
                    str(PLATFORM_DIR / "src" / "sm8150_platform.c"),
                    str(POWER_POLICY_DIR / "src" / "power_policy.c"),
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
            msg=f"baseline sm8150_cpu_host must pass:\n{result.stderr}",
        )
        self.assertIn("all checks passed", result.stdout)

    def _assert_mutation_fails(self, mutator, defect: str) -> None:
        if _compiler() is None:
            self.skipTest("no host C compiler available")
        result = self._run_variant(mutator)
        self.assertNotEqual(
            result.returncode,
            0,
            msg=f"sm8150_cpu_host must fail when {defect}",
        )
        self.assertIn("FAIL:", result.stderr)

    def test_host_test_fails_on_wrong_topology_mpidr(self) -> None:
        def mutate(module: Path) -> None:
            path = module / "include" / "sm8150_cpu_facts.h"
            text = path.read_text(encoding="utf-8")
            original = "#define SM8150_CPU_CORE1_MPIDR 0x100u"
            replacement = "#define SM8150_CPU_CORE1_MPIDR 0x200u"
            self.assertIn(original, text, msg="core1 MPIDR macro not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(mutate, "core1 MPIDR affinity mapping changes")

    def test_host_test_fails_on_wrong_cpu_on_function_id(self) -> None:
        def mutate(module: Path) -> None:
            path = module / "include" / "sm8150_cpu.h"
            text = path.read_text(encoding="utf-8")
            original = "#define SM8150_PSCI_FN_CPU_ON 0xc4000003u"
            replacement = "#define SM8150_PSCI_FN_CPU_ON 0x84000003u"
            self.assertIn(original, text, msg="CPU_ON function ID macro not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(mutate, "CPU_ON switches to the 32-bit function ID")

    def test_host_test_fails_on_opened_boot_core_guard(self) -> None:
        def mutate(module: Path) -> None:
            path = module / "src" / "sm8150_cpu.c"
            text = path.read_text(encoding="utf-8")
            original = "    if (index == 0u) {\n        return SM8150_CPU_ERR_BOOT_CORE;\n    }"
            replacement = (
                "    if (0u && index == 0u) {\n"
                "        return SM8150_CPU_ERR_BOOT_CORE;\n"
                "    }"
            )
            self.assertIn(original, text, msg="boot core guard not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(mutate, "CPU_ON boot-core rejection is opened")

    def test_host_test_fails_on_removed_psci_version_floor(self) -> None:
        def mutate(module: Path) -> None:
            path = module / "src" / "sm8150_cpu.c"
            text = path.read_text(encoding="utf-8")
            original = (
                "    if (sm8150_psci_version_major(version) == 0u &&\n"
                "        sm8150_psci_version_minor(version) < 2u) {\n"
                "        return SM8150_CPU_ERR_PSCI_VERSION;\n"
                "    }"
            )
            replacement = (
                "    if (0u && sm8150_psci_version_major(version) == 0u &&\n"
                "        sm8150_psci_version_minor(version) < 2u) {\n"
                "        return SM8150_CPU_ERR_PSCI_VERSION;\n"
                "    }"
            )
            self.assertIn(original, text, msg="PSCI version floor block not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(mutate, "PSCI < 0.2 rejection is removed")

    def test_host_test_fails_on_swallowed_psci_error(self) -> None:
        def mutate(module: Path) -> None:
            path = module / "src" / "sm8150_cpu.c"
            text = path.read_text(encoding="utf-8")
            original = (
                "    case SM8150_PSCI_RET_DENIED:\n"
                "        return SM8150_CPU_ERR_DENIED;"
            )
            replacement = (
                "    case SM8150_PSCI_RET_DENIED:\n"
                "        return SM8150_CPU_OK;"
            )
            self.assertIn(original, text, msg="PSCI DENIED mapping not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(mutate, "PSCI DENIED error is swallowed as success")

    def test_host_test_fails_on_swallowed_clock_error(self) -> None:
        def mutate(module: Path) -> None:
            path = module / "src" / "sm8150_cpu.c"
            text = path.read_text(encoding="utf-8")
            original = (
                "        if (sm8150_clock_enable(cpuss_clocks[index]) !=\n"
                "            SM8150_CLOCK_RPMH_OK) {\n"
                "            return SM8150_CPU_ERR_CLOCK;\n"
                "        }"
            )
            replacement = (
                "        if (sm8150_clock_enable(cpuss_clocks[index]) !=\n"
                "            SM8150_CLOCK_RPMH_OK) {\n"
                "            return SM8150_CPU_OK;\n"
                "        }"
            )
            self.assertIn(original, text, msg="CPUSS clock error block not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(mutate, "CPUSS clock failure is swallowed as success")


if __name__ == "__main__":
    unittest.main()
