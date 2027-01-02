"""Host tests for the T-M2-09 SM8150/raphael OSM hardware DVFS core.

These tests catch:
  - drift between boards/raphael/board.toml [cpu.dvfs], the mirrored facts
    header and public DVFS constants/domain/OPP tables;
  - missing/unpinned mainline cpufreq-hw/OSM/binding paths or missing source
    citations in the module;
  - missing board schema validation for DVFS scalar fields/sources/bitfields/
    domain windows/OPP tables or inconsistent core domain mapping;
  - wrong module/manifest/test wiring or libc/MMIO/IOKit dependencies;
  - a C host test that silently passes on wrong domain bases/OPP tables/LUT
    masks/registers, uninitialized calls, swallowed transport errors, broken
    LUT termination/turbo promotion/OPP cross-check/perf-state clamp or
    per-core stride writes.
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
PUBLIC_HEADER = MODULE_DIR / "include" / "sm8150_cpu_dvfs.h"
FACTS_HEADER = MODULE_DIR / "include" / "sm8150_cpu_dvfs_facts.h"
SOURCE = MODULE_DIR / "src" / "sm8150_cpu_dvfs.c"
CORE_SOURCE = MODULE_DIR / "src" / "sm8150_cpu.c"
HOST_TEST = MODULE_DIR / "tests" / "test_cpu_dvfs.c"
README = MODULE_DIR / "README.md"
MODULE_JSON = MODULE_DIR / "module.json"
BOARD = ROOT / "boards" / "raphael" / "board.toml"
MODULES = ROOT / "boards" / "raphael" / "modules.toml"
MANIFEST = ROOT / "kernel" / "subsystems" / "cpu" / "manifest.toml"
PINS = ROOT / "pins" / "linux-reference.toml"

CHECK_LOADER = importlib.machinery.SourceFileLoader(
    "raphael_check_cpu_dvfs", str(ROOT / "tools" / "check")
)
CHECK_SPEC = importlib.util.spec_from_loader(CHECK_LOADER.name, CHECK_LOADER)
assert CHECK_SPEC is not None
check = importlib.util.module_from_spec(CHECK_SPEC)
sys.modules[CHECK_LOADER.name] = check
CHECK_LOADER.exec_module(check)

CONTRACT_LOADER = importlib.machinery.SourceFileLoader(
    "raphael_module_contract_cpu_dvfs", str(ROOT / "kernel" / "module_contract.py")
)
CONTRACT_SPEC = importlib.util.spec_from_loader(CONTRACT_LOADER.name, CONTRACT_LOADER)
assert CONTRACT_SPEC is not None
contract = importlib.util.module_from_spec(CONTRACT_SPEC)
sys.modules[CONTRACT_LOADER.name] = contract
CONTRACT_LOADER.exec_module(contract)

MACRO_RE = re.compile(r"^#define[ \t]+([A-Z0-9_]+)[ \t]+([^\r\n]+?)[ \t]*$", re.MULTILINE)

PUBLIC_FACT_MAP = {
    "SM8150_CPU_DVFS_MAX_DOMAINS": "max_freq_domains",
    "SM8150_CPU_DVFS_LUT_MAX_ENTRIES": "lut_max_entries",
    "SM8150_CPU_DVFS_LUT_ROW_SIZE": "lut_row_size",
    "SM8150_CPU_DVFS_REG_ENABLE": "reg_enable",
    "SM8150_CPU_DVFS_REG_DCVS_CTRL": "reg_dcvs_ctrl",
    "SM8150_CPU_DVFS_REG_FREQ_LUT": "reg_freq_lut",
    "SM8150_CPU_DVFS_REG_VOLT_LUT": "reg_volt_lut",
    "SM8150_CPU_DVFS_REG_PERF_STATE": "reg_perf_state",
    "SM8150_CPU_DVFS_ENABLE_BIT": "enable_bit",
    "SM8150_CPU_DVFS_PER_CORE_DCVS_BIT": "per_core_dcvs_bit",
    "SM8150_CPU_DVFS_LUT_SRC_SHIFT": "lut_src_shift",
    "SM8150_CPU_DVFS_LUT_SRC_MASK": "lut_src_mask",
    "SM8150_CPU_DVFS_LUT_L_VAL_SHIFT": "lut_l_val_shift",
    "SM8150_CPU_DVFS_LUT_L_VAL_MASK": "lut_l_val_mask",
    "SM8150_CPU_DVFS_LUT_CORE_COUNT_SHIFT": "lut_core_count_shift",
    "SM8150_CPU_DVFS_LUT_CORE_COUNT_MASK": "lut_core_count_mask",
    "SM8150_CPU_DVFS_LUT_VOLT_SHIFT": "lut_volt_shift",
    "SM8150_CPU_DVFS_LUT_VOLT_MASK": "lut_volt_mask",
    "SM8150_CPU_DVFS_LUT_TURBO_IND": "lut_turbo_ind",
    "SM8150_CPU_DVFS_VOLT_UV_PER_LSB": "lut_volt_uv_per_lsb",
    "SM8150_CPU_DVFS_PERF_STATE_STRIDE": "perf_state_stride",
    "SM8150_CPU_DVFS_CLK_HW_DIV": "clk_hw_div",
}

REQUIRED_MAINLINE_PATHS = (
    "drivers/cpufreq/qcom-cpufreq-hw.c",
    "drivers/interconnect/qcom/osm-l3.c",
    "include/dt-bindings/interconnect/qcom,osm-l3.h",
    "Documentation/devicetree/bindings/cpufreq/cpufreq-qcom-hw.yaml",
    "arch/arm64/boot/dts/qcom/sm8150.dtsi",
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


def _board_int(value: object) -> int:
    if isinstance(value, str):
        return int(value, 16)
    assert type(value) is int, value
    return value


def _sync_errors(
    cpu: dict, public: dict[str, str], facts: dict[str, str]
) -> list[str]:
    errors: list[str] = []
    dvfs = cpu["dvfs"]
    for macro, field in PUBLIC_FACT_MAP.items():
        if macro not in public:
            errors.append(f"missing public macro {macro}")
            continue
        expected = _board_int(dvfs[field])
        actual = _uint(public[macro])
        if actual != expected:
            errors.append(
                f"{macro}={public[macro]} drifted from board [cpu.dvfs].{field}={expected}"
            )
    for domain in dvfs["domain"]:
        index = domain["index"]
        prefix = f"SM8150_CPU_DVFS_DOMAIN{index}"
        for suffix, field in (
            ("BASE", "base"),
            ("SIZE", "size"),
            ("CORE_COUNT", "core_count"),
        ):
            macro = f"{prefix}_{suffix}"
            if macro not in facts:
                errors.append(f"missing facts macro {macro}")
                continue
            expected = _board_int(domain[field])
            actual = _uint(facts[macro])
            if actual != expected:
                errors.append(
                    f"{macro}={facts[macro]} drifted from board domain{index}.{field}={expected}"
                )
    for table in dvfs["opp_table"]:
        domain = table["domain"]
        frequencies = table["frequencies_hz"]
        macro = f"SM8150_CPU_DVFS_DOMAIN{domain}_OPP_COUNT"
        if macro not in facts:
            errors.append(f"missing facts macro {macro}")
        elif _uint(facts[macro]) != len(frequencies):
            errors.append(
                f"{macro}={facts[macro]} drifted from {len(frequencies)} frequencies"
            )
        for index, frequency in enumerate(frequencies):
            macro = f"SM8150_CPU_DVFS_DOMAIN{domain}_OPP{index}_HZ"
            if macro not in facts:
                errors.append(f"missing facts macro {macro}")
                continue
            if _uint(facts[macro]) != frequency:
                errors.append(
                    f"{macro}={facts[macro]} drifted from board frequency {frequency}"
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


class CpuDvfsBoardAndFactsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.board_data = tomllib.loads(BOARD.read_text(encoding="utf-8"))
        self.cpu = self.board_data["cpu"]
        self.dvfs = self.cpu["dvfs"]
        self.public = _macros(PUBLIC_HEADER)
        self.facts = _macros(FACTS_HEADER)
        self.header_text = PUBLIC_HEADER.read_text(encoding="utf-8")
        self.source_text = SOURCE.read_text(encoding="utf-8")
        self.readme_text = README.read_text(encoding="utf-8")

    def test_repository_board_and_dvfs_schema_valid(self) -> None:
        self.assertEqual(check.validate_board(ROOT), [])
        self.assertIn("dvfs", self.cpu)

    def test_public_and_facts_headers_match_board_toml(self) -> None:
        self.assertEqual(_sync_errors(self.cpu, self.public, self.facts), [])
        self.assertEqual(self.dvfs["hw_compatible"], "qcom,sm8150-cpufreq-hw")
        self.assertEqual(self.dvfs["driver_compatible"], "qcom,cpufreq-hw")
        self.assertEqual(len(self.dvfs["domain"]), self.cpu["freq_domain_count"])
        self.assertEqual(
            [domain["base"] for domain in self.dvfs["domain"]],
            ["0x18323000", "0x18325800", "0x18327800"],
        )
        self.assertEqual(
            [table["frequencies_hz"] for table in self.dvfs["opp_table"]],
            [
                [
                    300000000, 403200000, 499200000, 576000000, 672000000,
                    768000000, 844800000, 940800000, 1036800000, 1113600000,
                    1209600000, 1305600000, 1382400000, 1478400000, 1555200000,
                    1632000000, 1708800000, 1785600000,
                ],
                [
                    710400000, 825600000, 940800000, 1056000000, 1171200000,
                    1286400000, 1401600000, 1497600000, 1612800000, 1708800000,
                    1804800000, 1920000000, 2016000000, 2131200000, 2227200000,
                    2323200000, 2419200000,
                ],
                [
                    825600000, 940800000, 1056000000, 1171200000, 1286400000,
                    1401600000, 1497600000, 1612800000, 1708800000, 1804800000,
                    1920000000, 2016000000, 2131200000, 2227200000, 2323200000,
                    2419200000, 2534400000, 2649600000, 2745600000, 2841600000,
                ],
            ],
        )

    def test_sync_detects_drift(self) -> None:
        public = dict(self.public)
        public["SM8150_CPU_DVFS_LUT_ROW_SIZE"] = "31u"
        self.assertTrue(
            any("LUT_ROW_SIZE" in err for err in _sync_errors(self.cpu, public, self.facts))
        )
        facts = dict(self.facts)
        facts["SM8150_CPU_DVFS_DOMAIN1_BASE"] = "0x18325804u"
        self.assertTrue(
            any("DOMAIN1_BASE" in err for err in _sync_errors(self.cpu, self.public, facts))
        )
        facts = dict(self.facts)
        facts["SM8150_CPU_DVFS_DOMAIN2_OPP19_HZ"] = "2841600001ull"
        self.assertTrue(
            any("OPP19_HZ" in err for err in _sync_errors(self.cpu, self.public, facts))
        )
        facts = dict(self.facts)
        facts.pop("SM8150_CPU_DVFS_DOMAIN0_OPP0_HZ")
        self.assertTrue(
            any("OPP0_HZ" in err for err in _sync_errors(self.cpu, self.public, facts))
        )

    def test_pins_and_source_citations(self) -> None:
        pins = tomllib.loads(PINS.read_text(encoding="utf-8"))
        mainline = pins["mainline"]
        self.assertEqual(mainline["commit"], "adc218676eef25575469234709c2d87185ca223a")
        for rel in REQUIRED_MAINLINE_PATHS:
            self.assertIn(rel, mainline["paths"], msg=f"missing pinned path: {rel}")
        for snippet in (
            "drivers/cpufreq/qcom-cpufreq-hw.c:22-32",
            ":399-407",
            ":420-424",
            ":238-267",
            ":542-549",
            ":121-125,160-161,192-196",
            "sm8150.dtsi:4538-4550",
            "sm8150.dtsi:319-412",
            ":414-502",
            ":504-607",
            "osm-l3.c:18-27,207-221",
        ):
            self.assertIn(snippet, self.header_text, msg=f"header must cite {snippet}")
        for snippet in (
            "sm8150.dtsi:4538-4550",
            "sm8150.dtsi:319-412",
            ":414-502",
            ":504-607",
            ":22-32",
            ":399-407",
            ":238-267",
            ":542-549",
            ":121-125,160-161,192-196",
            "osm-l3.c:18-27",
            "qcom-cpufreq-hw.c",
        ):
            self.assertIn(snippet, self.readme_text, msg=f"README must cite {snippet}")
        self.assertIn("raphael-ios18-sm8150-cpu-module", CORE_SOURCE.read_text(encoding="utf-8"))
        self.assertIn("sm8150_cpu_dvfs_init", self.source_text)

    def test_module_is_pure_c11_without_libc_or_mmio_helpers(self) -> None:
        header_includes = sorted(
            re.findall(r"^\s*#\s*include\s+<([^>]+)>", self.header_text, re.MULTILINE)
        )
        self.assertEqual(header_includes, ["stdbool.h", "stddef.h", "stdint.h"])
        source_includes = re.findall(
            r"^\s*#\s*include\s+<([^>]+)>", self.source_text, re.MULTILINE
        )
        self.assertEqual(source_includes, [])
        code_text = re.sub(r"/\*.*?\*/", "", self.source_text, flags=re.DOTALL)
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
                msg=f"portable DVFS module must not use {forbidden}",
            )
        self.assertNotIn("0x18323000", self.source_text)
        self.assertNotIn("0x18325800", self.source_text)
        self.assertNotIn("0x18327800", self.source_text)

    def test_c_host_test_baseline_passes(self) -> None:
        if _compiler() is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            result = _compile_and_run(
                MODULE_DIR / "include", SOURCE, HOST_TEST, work / "sm8150_cpu_dvfs_host"
            )
            self.assertEqual(
                result.returncode,
                0,
                msg=f"baseline sm8150_cpu_dvfs_host must pass:\n{result.stderr}",
            )
            self.assertIn("all checks passed", result.stdout)

    def test_freestanding_arm64_object_symbols_and_marker(self) -> None:
        clang = shutil.which("clang")
        if clang is None:
            self.skipTest("clang for aarch64-none-elf not available")
        with tempfile.TemporaryDirectory() as tmp:
            obj = Path(tmp) / "sm8150_cpu_dvfs.arm64.o"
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
            self.assertIn(b"sm8150_cpu_dvfs_init", raw)
            self.assertIn(b"sm8150_cpu_dvfs_write_perf_state", raw)
            self.assertIn(b"sm8150_cpu_dvfs_read_lut", raw)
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
            module = json.loads(MODULE_JSON.read_text(encoding="utf-8"))
            self.assertIn(
                module["link_check"]["marker"],
                CORE_SOURCE.read_text(encoding="utf-8"),
            )


class CpuDvfsBoardSchemaNegativeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.data = tomllib.loads(BOARD.read_text(encoding="utf-8"))

    def validate(self, data: dict) -> list[str]:
        return check.validate_board_data(data, ROOT)

    def assert_error(self, data: dict, expected: str) -> None:
        errors = self.validate(data)
        self.assertTrue(
            any(expected in err for err in errors),
            msg=f"expected {expected!r}, got {errors}",
        )

    def test_missing_fields_sources_and_types_fail(self) -> None:
        data = copy.deepcopy(self.data)
        del data["cpu"]["dvfs"]
        self.assert_error(data, "[cpu.dvfs] must be a table")

        data = copy.deepcopy(self.data)
        del data["cpu"]["dvfs"]["lut_max_entries"]
        self.assert_error(data, "lut_max_entries must be a non-negative integer")

        data = copy.deepcopy(self.data)
        data["cpu"]["dvfs"]["enable_bit"] = "0"
        self.assert_error(data, "enable_bit must be a non-negative integer")

        data = copy.deepcopy(self.data)
        data["cpu"]["dvfs"]["reg_enable"] = "0"
        self.assert_error(data, "reg_enable must be a hex string")

        data = copy.deepcopy(self.data)
        data["cpu"]["dvfs"]["lut_row_size"] = 0
        self.assert_error(data, "lut_row_size must be a positive integer")

        data = copy.deepcopy(self.data)
        del data["cpu"]["dvfs"]["sources"]
        self.assert_error(data, "[cpu.dvfs].sources must be a table")

        data = copy.deepcopy(self.data)
        del data["cpu"]["dvfs"]["sources"]["lut_src_shift"]
        self.assert_error(data, "missing source for lut_src_shift")

        data = copy.deepcopy(self.data)
        data["cpu"]["dvfs"]["sources"]["typo_field"] = (
            "linux:mainline:drivers/cpufreq/qcom-cpufreq-hw.c:1"
        )
        self.assert_error(data, "does not name a field in [cpu.dvfs]")

        data = copy.deepcopy(self.data)
        data["cpu"]["dvfs"]["sources"]["reg_enable"] = (
            "linux:mainline:drivers/cpufreq/not-pinned.c:1"
        )
        self.assert_error(data, "Linux path not listed in pins")

        data = copy.deepcopy(self.data)
        data["cpu"]["dvfs"]["sources"]["reg_enable"] = "bad"
        self.assert_error(data, "invalid source reference format")

    def test_bitfield_and_scalar_relation_failures(self) -> None:
        cases = (
            ("max_freq_domains", 2, "must be >= [cpu].freq_domain_count"),
            ("lut_row_size", 30, "multiple of 4"),
            ("lut_src_mask", "0x5", "contiguous mask"),
            ("lut_src_shift", 31, "exceeds a 32-bit LUT word"),
            ("lut_turbo_ind", 8, "must fit in lut_core_count_mask"),
            ("lut_max_entries", "40", "must be a non-negative integer"),
        )
        for field, value, expected in cases:
            with self.subTest(field=field):
                data = copy.deepcopy(self.data)
                data["cpu"]["dvfs"][field] = value
                self.assert_error(data, expected)

    def test_domain_and_core_mapping_failures(self) -> None:
        data = copy.deepcopy(self.data)
        data["cpu"]["dvfs"]["domain"].pop()
        self.assert_error(data, "domain count (2) does not match")

        data = copy.deepcopy(self.data)
        data["cpu"]["dvfs"]["domain"][1]["index"] = 0
        self.assert_error(data, "duplicate domain index 0")

        data = copy.deepcopy(self.data)
        data["cpu"]["dvfs"]["domain"][0]["base"] = "18323000"
        self.assert_error(data, "base must be a hex string")

        data = copy.deepcopy(self.data)
        data["cpu"]["dvfs"]["domain"][1]["base"] = "0x18323000"
        self.assert_error(data, "regions overlap")

        data = copy.deepcopy(self.data)
        data["cpu"]["dvfs"]["domain"][1]["core_count"] = 4
        self.assert_error(data, "does not match core freq_domain count")

        data = copy.deepcopy(self.data)
        data["cpu"]["dvfs"]["domain"][0]["size"] = "0x100"
        self.assert_error(data, "outside domain 0 region")

        data = copy.deepcopy(self.data)
        del data["cpu"]["dvfs"]["domain"][0]["reg_source"]
        self.assert_error(data, "reg_source is required")

        data = copy.deepcopy(self.data)
        data["cpu"]["dvfs"]["domain"][0]["core_source"] = (
            "linux:mainline:arch/arm64/boot/dts/qcom/not-pinned.dtsi:1"
        )
        self.assert_error(data, "Linux path not listed in pins")

    def test_opp_table_failures(self) -> None:
        data = copy.deepcopy(self.data)
        data["cpu"]["dvfs"]["opp_table"].pop()
        self.assert_error(data, "missing OPP table(s) for domain(s): [2]")

        data = copy.deepcopy(self.data)
        data["cpu"]["dvfs"]["opp_table"][1]["domain"] = 0
        self.assert_error(data, "duplicate OPP table for domain 0")

        data = copy.deepcopy(self.data)
        freqs = data["cpu"]["dvfs"]["opp_table"][0]["frequencies_hz"]
        freqs[0], freqs[1] = freqs[1], freqs[0]
        self.assert_error(data, "must be strictly increasing")

        data = copy.deepcopy(self.data)
        data["cpu"]["dvfs"]["opp_table"][0]["frequencies_hz"][1] = 300000000
        self.assert_error(data, "must be strictly increasing")

        data = copy.deepcopy(self.data)
        data["cpu"]["dvfs"]["opp_table"][0]["frequencies_hz"][0] = 0
        self.assert_error(data, "frequencies_hz[0] must be a positive integer")

        data = copy.deepcopy(self.data)
        data["cpu"]["dvfs"]["opp_table"][0]["frequencies_hz"] = "300000000"
        self.assert_error(data, "frequencies_hz must be a non-empty list")

        data = copy.deepcopy(self.data)
        del data["cpu"]["dvfs"]["opp_table"][0]["source"]
        self.assert_error(data, ".source is required")

        data = copy.deepcopy(self.data)
        data["cpu"]["dvfs"]["lut_max_entries"] = 2
        self.assert_error(data, "exceeds lut_max_entries")


class CpuDvfsModuleWiringTest(unittest.TestCase):
    def test_module_contract_and_manifest_wiring(self) -> None:
        self.assertEqual(contract.validate_modules(ROOT), [])
        modules = tomllib.loads(MODULES.read_text(encoding="utf-8"))["profiles"]
        for profile in ("daily", "debug", "recovery"):
            self.assertIn("soc/sm8150/cpu", modules[profile])
        enabled = {info.path: info for info in contract.enabled_module_specs(ROOT)}
        info = enabled["soc/sm8150/cpu"]
        self.assertEqual(info.data["name"], "sm8150_cpu")
        self.assertEqual(info.data["subsystem"], "cpu")
        self.assertIn("src/sm8150_cpu_dvfs.c", info.data["sources"])
        self.assertIn("include/sm8150_cpu_dvfs.h", info.data["exports"])
        self.assertIn("include/sm8150_cpu.h", info.data["exports"])
        self.assertIn("include/sm8150_cpu_backend.h", info.data["exports"])
        self.assertEqual(
            set(info.data["depends"]), {"soc/sm8150/clock-rpmh", "soc/sm8150/platform"}
        )
        self.assertIn(
            {
                "name": "sm8150_cpu_dvfs_host",
                "sources": [
                    "tests/test_cpu_dvfs.c",
                    "src/sm8150_cpu_dvfs.c",
                ],
            },
            info.data["tests"],
        )
        manifest = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema_version"], 1)
        self.assertEqual(manifest["name"], "cpu")
        self.assertEqual(manifest["status"], "porting")
        self.assertEqual(manifest["depends"], ["platform"])
        self.assertIn("soc/sm8150/cpu", manifest["modules"])
        self.assertIn(
            "drivers/soc/sm8150/cpu/tests/test_cpu_dvfs.c", manifest["host_tests"]
        )
        self.assertIn("tests/test_cpu_dvfs.py", manifest["host_tests"])
        self.assertEqual(manifest["device_smoke"], [])
        self.assertEqual(len(manifest["boot_args"]), 1)
        cpus_arg = manifest["boot_args"][0]
        self.assertEqual(cpus_arg["name"], "cpus")
        self.assertEqual(cpus_arg["kind"], "debug-only")
        self.assertEqual(cpus_arg["default"], "1")
        self.assertEqual(cpus_arg["owner"], "cpu")
        self.assertIsInstance(cpus_arg["description"], str)
        self.assertIn("machine_routines.c", cpus_arg["source"])
        self.assertEqual(manifest["evidence"], [])
        self.assertIn("DVFS", manifest["next_action"])
        joined_limits = "\n".join(manifest["limits"])
        self.assertIn("cpufreq/DVFS", joined_limits)
        self.assertIn("opp-microvolt", joined_limits)
        self.assertIn("LMH", joined_limits)


class CpuDvfsMutationTest(unittest.TestCase):
    def _mutate(self, file_rel: str, old: str, new: str, defect: str) -> None:
        if _compiler() is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            copytree = shutil.copytree
            copytree(MODULE_DIR / "include", work / "include")
            copytree(MODULE_DIR / "src", work / "src")
            copytree(MODULE_DIR / "tests", work / "tests")
            baseline = _compile_and_run(
                work / "include",
                work / "src" / "sm8150_cpu_dvfs.c",
                work / "tests" / "test_cpu_dvfs.c",
                work / "baseline",
            )
            self.assertEqual(
                baseline.returncode,
                0,
                msg=f"baseline failed:\n{baseline.stderr}",
            )
            self.assertIn("all checks passed", baseline.stdout)
            target = work / file_rel
            text = target.read_text(encoding="utf-8")
            self.assertIn(old, text, msg=f"mutation anchor not found for {defect}")
            target.write_text(text.replace(old, new, 1), encoding="utf-8")
            mutated = _compile_and_run(
                work / "include",
                work / "src" / "sm8150_cpu_dvfs.c",
                work / "tests" / "test_cpu_dvfs.c",
                work / "mutated",
            )
            self.assertNotEqual(
                mutated.returncode,
                0,
                msg=f"sm8150_cpu_dvfs_host must fail when {defect}\n"
                f"stdout={mutated.stdout}",
            )
            self.assertIn(
                "FAIL:",
                mutated.stderr,
                msg=f"mutation for {defect} must fail at a runtime assertion:\n"
                f"{mutated.stderr}",
            )

    def test_mutation_wrong_domain_base_fact(self) -> None:
        self._mutate(
            "include/sm8150_cpu_dvfs_facts.h",
            "#define SM8150_CPU_DVFS_DOMAIN0_BASE 0x18323000u",
            "#define SM8150_CPU_DVFS_DOMAIN0_BASE 0x18324000u",
            "domain0 register base is wrong",
        )

    def test_mutation_wrong_domain1_base_fact(self) -> None:
        self._mutate(
            "include/sm8150_cpu_dvfs_facts.h",
            "#define SM8150_CPU_DVFS_DOMAIN1_BASE 0x18325800u",
            "#define SM8150_CPU_DVFS_DOMAIN1_BASE 0x18325804u",
            "domain1 register base/core mapping is wrong",
        )

    def test_mutation_wrong_opp_frequency_fact(self) -> None:
        self._mutate(
            "include/sm8150_cpu_dvfs_facts.h",
            "#define SM8150_CPU_DVFS_DOMAIN0_OPP0_HZ 300000000ull",
            "#define SM8150_CPU_DVFS_DOMAIN0_OPP0_HZ 300000001ull",
            "a board OPP frequency is corrupted",
        )

    def test_mutation_wrong_lut_l_val_mask(self) -> None:
        self._mutate(
            "include/sm8150_cpu_dvfs.h",
            "#define SM8150_CPU_DVFS_LUT_L_VAL_MASK 0xffu",
            "#define SM8150_CPU_DVFS_LUT_L_VAL_MASK 0xfeu",
            "LUT L_VAL field mask is wrong",
        )

    def test_mutation_wrong_voltage_scale(self) -> None:
        self._mutate(
            "include/sm8150_cpu_dvfs.h",
            "#define SM8150_CPU_DVFS_VOLT_UV_PER_LSB 1000u",
            "#define SM8150_CPU_DVFS_VOLT_UV_PER_LSB 1001u",
            "LUT voltage scaling is wrong",
        )

    def test_mutation_wrong_lut_register_offset(self) -> None:
        self._mutate(
            "src/sm8150_cpu_dvfs.c",
            "            base + SM8150_CPU_DVFS_REG_FREQ_LUT +\n"
            "                row * SM8150_CPU_DVFS_LUT_ROW_SIZE,\n",
            "            base + SM8150_CPU_DVFS_REG_FREQ_LUT + 4u +\n"
            "                row * SM8150_CPU_DVFS_LUT_ROW_SIZE,\n",
            "LUT frequency register offset is wrong",
        )

    def test_mutation_swallowed_init_callback_validation(self) -> None:
        self._mutate(
            "src/sm8150_cpu_dvfs.c",
            "    if (backend == NULL || backend->mmio_read32 == NULL ||\n"
            "        backend->mmio_write32 == NULL) {\n"
            "        return SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT;\n"
            "    }",
            "    if (backend == NULL) {\n"
            "        return SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT;\n"
            "    }",
            "NULL backend callbacks are accepted",
        )

    def test_mutation_wrong_uninitialized_status(self) -> None:
        self._mutate(
            "src/sm8150_cpu_dvfs.c",
            "        return SM8150_CPU_DVFS_ERR_NOT_INITIALIZED;",
            "        return SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT;",
            "uninitialized rejection status is changed",
        )

    def test_mutation_swallowed_read_error(self) -> None:
        self._mutate(
            "src/sm8150_cpu_dvfs.c",
            "    if (dvfs_state.backend.mmio_read32(dvfs_state.backend.ctx, address,\n"
            "                                       value) != 0) {\n"
            "        return SM8150_CPU_DVFS_ERR_TRANSPORT;\n"
            "    }",
            "    if (dvfs_state.backend.mmio_read32(dvfs_state.backend.ctx, address,\n"
            "                                       value) != 0) {\n"
            "        return SM8150_CPU_DVFS_OK;\n"
            "    }",
            "backend read failure is swallowed",
        )

    def test_mutation_swallowed_write_error(self) -> None:
        self._mutate(
            "src/sm8150_cpu_dvfs.c",
            "    if (dvfs_state.backend.mmio_write32(dvfs_state.backend.ctx, address,\n"
            "                                        value) != 0) {\n"
            "        return SM8150_CPU_DVFS_ERR_TRANSPORT;\n"
            "    }",
            "    if (dvfs_state.backend.mmio_write32(dvfs_state.backend.ctx, address,\n"
            "                                        value) != 0) {\n"
            "        return SM8150_CPU_DVFS_OK;\n"
            "    }",
            "backend write failure is swallowed",
        )

    def test_mutation_lut_end_marker_disabled(self) -> None:
        self._mutate(
            "src/sm8150_cpu_dvfs.c",
            "        if (row > 0u && decoded.frequency_hz == previous_frequency) {",
            "        if (0u && row > 0u && decoded.frequency_hz == previous_frequency) {",
            "duplicate end-marker detection is disabled",
        )

    def test_mutation_turbo_promotion_disabled(self) -> None:
        self._mutate(
            "src/sm8150_cpu_dvfs.c",
            "            if (previous_invalid) {",
            "            if (0u && previous_invalid) {",
            "turbo row boost promotion is disabled",
        )

    def test_mutation_wrong_frequency_selection(self) -> None:
        self._mutate(
            "src/sm8150_cpu_dvfs.c",
            "        if (lut->entries[index].frequency_hz == frequency_hz) {",
            "        if (lut->entries[index].frequency_hz != frequency_hz) {",
            "LUT frequency selection comparison is inverted",
        )

    def test_mutation_opp_cross_check_disabled(self) -> None:
        self._mutate(
            "src/sm8150_cpu_dvfs.c",
            "        if (!domain_contains_frequency(domain,\n"
            "                                       lut->entries[index].frequency_hz)) {\n"
            "            return SM8150_CPU_DVFS_ERR_OPP_MISMATCH;\n"
            "        }",
            "        if (!domain_contains_frequency(domain,\n"
            "                                       lut->entries[index].frequency_hz)) {\n"
            "            return SM8150_CPU_DVFS_OK;\n"
            "        }",
            "LUT/OPP cross-check failure is swallowed",
        )

    def test_mutation_perf_state_clamp_disabled(self) -> None:
        self._mutate(
            "src/sm8150_cpu_dvfs.c",
            "    if (clamped > SM8150_CPU_DVFS_LUT_MAX_ENTRIES - 1u) {",
            "    if (0u && clamped > SM8150_CPU_DVFS_LUT_MAX_ENTRIES - 1u) {",
            "perf_state index clamp is disabled",
        )

    def test_mutation_per_core_write_loop_disabled(self) -> None:
        self._mutate(
            "src/sm8150_cpu_dvfs.c",
            "    if (per_core_dcvs) {",
            "    if (0u && per_core_dcvs) {",
            "per-core DCVS perf_state writes are disabled",
        )

    def test_mutation_domain_validation_disabled(self) -> None:
        self._mutate(
            "src/sm8150_cpu_dvfs.c",
            "    if (out == NULL) {\n"
            "        return SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT;\n"
            "    }\n"
            "    if (domain >= SM8150_CPU_FREQ_DOMAIN_COUNT) {\n"
            "        return SM8150_CPU_DVFS_ERR_INVALID_DOMAIN;\n"
            "    }",
            "    if (out == NULL) {\n"
            "        return SM8150_CPU_DVFS_ERR_INVALID_ARGUMENT;\n"
            "    }\n"
            "    if (0u && domain >= SM8150_CPU_FREQ_DOMAIN_COUNT) {\n"
            "        return SM8150_CPU_DVFS_ERR_INVALID_DOMAIN;\n"
            "    }",
            "invalid domain rejection is disabled",
        )

    def test_mutation_opp_table_order_check_disabled(self) -> None:
        self._mutate(
            "src/sm8150_cpu_dvfs.c",
            "    for (index = 0u; index < count; index++) {\n"
            "        uint64_t frequency_hz = opps[index].frequency_hz;\n\n"
            "        if (frequency_hz == 0u || frequency_hz <= previous) {",
            "    for (index = 0u; index < count; index++) {\n"
            "        uint64_t frequency_hz = opps[index].frequency_hz;\n\n"
            "        if (frequency_hz == 0u || frequency_hz < previous) {",
            "OPP duplicate/order validation is disabled",
        )


if __name__ == "__main__":
    unittest.main()
