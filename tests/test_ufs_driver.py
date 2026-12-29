"""Host tests for the T-M1-13 SM8150/raphael UFS storage module.

These tests catch:
  - drift between boards/raphael/board.toml [storage], the public
    SM8150_UFS_* constants and the pinned DTS facts;
  - missing/unpinned Linux source citations for controller/PHY/reset fields;
  - missing validator rules for storage hex fields, nonzero window/PHY/lanes,
    32-bit window overflow, power-of-two sector size, hfsplus root_fs,
    distinct boot/root partition names, exact userdata write whitelist and
    LBA/size self-consistency;
  - missing module wiring in modules.toml/storage manifest/module.json or a
    dependency cycle with clock-rpmh;
  - a C host test that silently passes when block-size validation, out-of-range
    rejection, root_fs constraint, buffer boundary, controller/transport/mount
    error propagation, the default write lock, write whitelist/descriptor
    checks, unlock/relock, flush failure propagation or read-write mount
    read_only=false are broken.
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
MODULE_DIR = ROOT / "drivers" / "soc" / "sm8150" / "ufs"
PUBLIC_HEADER = MODULE_DIR / "include" / "sm8150_ufs.h"
SOURCE = MODULE_DIR / "src" / "sm8150_ufs.c"
HOST_TEST = MODULE_DIR / "tests" / "test_ufs.c"
BOARD = ROOT / "boards" / "raphael" / "board.toml"
MODULES = ROOT / "boards" / "raphael" / "modules.toml"
MANIFEST = ROOT / "kernel" / "subsystems" / "storage" / "manifest.toml"
PINS = ROOT / "pins" / "linux-reference.toml"
CLOCK_DIR = ROOT / "drivers" / "soc" / "sm8150" / "clock-rpmh"

LOADER = importlib.machinery.SourceFileLoader("raphael_check_ufs", str(ROOT / "tools" / "check"))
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
EVIDENCE_REF_RE = re.compile(r"^evidence:\d{4}-\d{2}-\d{2}-[a-z0-9][a-z0-9-]*$")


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
        return int(value, 0)
    assert type(value) is int
    return value


class UfsBoardAndHeaderSyncTest(unittest.TestCase):
    def setUp(self) -> None:
        self.board_data = tomllib.loads(BOARD.read_text(encoding="utf-8"))
        self.storage = self.board_data["storage"]
        self.public = _macros(PUBLIC_HEADER)

    def test_repository_board_and_storage_schema_valid(self) -> None:
        self.assertEqual(check.validate_board(ROOT), [])
        self.assertIn("storage", self.board_data)

    def test_public_constants_match_board_toml(self) -> None:
        expected_ints = {
            "SM8150_UFS_CONTROLLER_BASE": self.storage["controller_base"],
            "SM8150_UFS_CONTROLLER_SIZE": self.storage["controller_size"],
            "SM8150_UFS_PHY_BASE": self.storage["phy_base"],
            "SM8150_UFS_PHY_SIZE": self.storage["phy_size"],
            "SM8150_UFS_LANES_PER_DIRECTION": self.storage["lanes_per_direction"],
            "SM8150_UFS_BOOT_SIZE_BYTES": self.storage["boot_size_bytes"],
            "SM8150_UFS_ROOT_LBA_START": self.storage["root_lba_start"],
            "SM8150_UFS_ROOT_LBA_END": self.storage["root_lba_end"],
            "SM8150_UFS_ROOT_SIZE_BYTES": self.storage["root_size_bytes"],
            "SM8150_UFS_SECTOR_SIZE": self.storage["sector_size"],
        }
        for name, value in expected_ints.items():
            self.assertIn(name, self.public, msg=f"missing public macro {name}")
            self.assertEqual(
                _uint(self.public[name]),
                _parse_int_value(value),
                msg=f"{name} drifted from board.toml [storage]",
            )
        expected_strings = {
            "SM8150_UFS_ROOT_FS": self.storage["root_fs"],
            "SM8150_UFS_ROOT_PARTITION": self.storage["root_partition"],
            "SM8150_UFS_BOOT_PARTITION": self.storage["boot_partition"],
            "SM8150_UFS_RESET_NAME": self.storage["reset_name"],
        }
        self.assertIn("SM8150_UFS_WRITE_WHITELIST_PARTITION", self.public)
        self.assertEqual(
            self.public["SM8150_UFS_WRITE_WHITELIST_PARTITION"],
            f'"{self.storage["write_whitelist"][0]}"',
        )
        self.assertEqual(
            _uint(self.public["SM8150_UFS_LOGICAL_BLOCK_SIZE"]), 512
        )
        for name, value in expected_strings.items():
            self.assertIn(name, self.public, msg=f"missing public macro {name}")
            self.assertEqual(
                self.public[name],
                f'"{value}"',
                msg=f"{name} drifted from board.toml [storage]",
            )
        self.assertEqual(_uint(self.public["SM8150_UFS_READ_ONLY"]), 1)

    def test_recorded_storage_facts_match_pinned_dts(self) -> None:
        # Pin the DTS-derived values independently of board.toml/header so a
        # silent change in both is caught.
        self.assertEqual(int(self.storage["controller_base"], 0), 0x1D84000)
        self.assertEqual(int(self.storage["controller_size"], 0), 0x2500)
        self.assertEqual(int(self.storage["phy_base"], 0), 0x1D87000)
        self.assertEqual(int(self.storage["phy_size"], 0), 0x1000)
        self.assertEqual(self.storage["lanes_per_direction"], 2)
        self.assertEqual(self.storage["reset_name"], "GCC_UFS_PHY_BCR")
        self.assertEqual(self.storage["medium"], "ufs")
        self.assertEqual(self.storage["controller"], "qcom,sm8150-ufshc")
        self.assertEqual(self.storage["boot_partition"], "boot")
        self.assertEqual(int(self.storage["boot_size_bytes"], 0), 0x8000000)
        self.assertEqual(self.storage["root_partition"], "userdata")
        self.assertEqual(self.storage["root_fs"], "hfsplus")
        self.assertEqual(self.storage["root_lba_start"], 507904)
        self.assertEqual(self.storage["root_lba_end"], 123365370)
        self.assertEqual(int(self.storage["root_size_bytes"], 0), 0x752A7FB000)
        self.assertEqual(self.storage["sector_size"], 4096)
        self.assertEqual(self.storage["write_whitelist"], ["userdata"])
        self.assertEqual(
            (self.storage["root_lba_end"] - self.storage["root_lba_start"] + 1)
            * self.storage["sector_size"],
            int(self.storage["root_size_bytes"], 0),
        )

    def test_storage_sources_are_pinned_and_cited(self) -> None:
        pins = tomllib.loads(PINS.read_text(encoding="utf-8"))
        self.assertIn(
            "arch/arm64/boot/dts/qcom/sm8150.dtsi", pins["mainline"]["paths"]
        )
        self.assertIn(
            "arch/arm64/boot/dts/qcom/xiaomi/overlay/common/xiaomi-sm8150-common.dtsi",
            pins["raphael-dts"]["paths"],
        )
        sources = dict(self.storage["sources"])
        for key in (
            "medium",
            "controller",
            "controller_base",
            "controller_size",
            "phy_base",
            "phy_size",
            "lanes_per_direction",
            "reset_name",
            "boot_partition",
            "boot_size_bytes",
            "root_partition",
            "root_fs",
            "root_lba_start",
            "root_lba_end",
            "root_size_bytes",
            "sector_size",
        ):
            self.assertIn(key, sources, msg=f"missing source for [storage].{key}")
        for field in (
            "controller_base",
            "controller_size",
            "phy_base",
            "phy_size",
            "lanes_per_direction",
            "reset_name",
        ):
            ref = str(sources[field])
            match = LINUX_REF_RE.fullmatch(ref)
            self.assertIsNotNone(match, msg=f"bad Linux source for {field}: {ref}")
            assert match is not None
            pin, path, start, end = match.groups()
            self.assertEqual(pin, "mainline", msg=f"unexpected pin for {field}")
            self.assertIn(path, pins[pin]["paths"], msg=f"path not pinned: {path}")
            if end is not None:
                self.assertGreaterEqual(int(end), int(start))
        for field in (
            "boot_partition",
            "boot_size_bytes",
            "root_partition",
            "root_fs",
            "root_lba_start",
            "root_lba_end",
            "root_size_bytes",
            "sector_size",
        ):
            self.assertRegex(str(sources[field]), EVIDENCE_REF_RE)
        self.assertEqual(
            sources["write_whitelist"], "spec:docs/TASKS.md#T-M2-05"
        )
        text = "\n".join(
            path.read_text(encoding="utf-8")
            for path in (PUBLIC_HEADER, SOURCE, MODULE_DIR / "README.md")
        )
        for citation in (
            "sm8150.dtsi:2066-2068",
            "sm8150.dtsi:2069-2071",
            "sm8150.dtsi:2075",
            "sm8150.dtsi:2077-2078",
            "sm8150.dtsi:2082-2101",
            "sm8150.dtsi:2116-2118",
            "xiaomi-sm8150-common.dtsi:440-453",
        ):
            self.assertIn(citation, text, msg=f"missing source citation {citation}")
        self.assertIn("XNU", text)
        self.assertIn("no filesystem parser", text)

    def test_storage_validator_failure_cases(self) -> None:
        base = copy.deepcopy(self.board_data)

        data = copy.deepcopy(base)
        del data["storage"]["sources"]["controller_base"]
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("missing source for controller_base" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["storage"]["sources"]["phy_base"] = (
            "linux:mainline:arch/arm64/boot/dts/qcom/not-in-pins.dtsi:1"
        )
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("Linux path not listed in pins" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["storage"]["controller_base"] = 0x1D84000
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("controller_base must be a hex string" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["storage"]["controller_size"] = "0x0"
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("controller_size must be > 0" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["storage"]["phy_size"] = "0x0"
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("phy_size must be > 0" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["storage"]["controller_base"] = "0xfffff000"
        data["storage"]["controller_size"] = "0x2000"
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(
            any("controller_base+controller_size exceeds 32-bit range" in e for e in errors),
            errors,
        )

        data = copy.deepcopy(base)
        data["storage"]["phy_base"] = "0xfffff800"
        data["storage"]["phy_size"] = "0x1000"
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("phy_base+phy_size exceeds 32-bit range" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["storage"]["lanes_per_direction"] = 0
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(
            any("lanes_per_direction must be > 0" in e for e in errors), errors
        )

        data = copy.deepcopy(base)
        data["storage"]["reset_name"] = ""
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("[storage].reset_name must be a non-empty string" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["storage"]["sector_size"] = 3000
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("sector_size must be a power of two" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["storage"]["root_fs"] = "ext4"
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("root_fs must be hfsplus" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["storage"]["root_partition"] = "boot"
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(
            any("root_partition must differ from boot_partition" in e for e in errors),
            errors,
        )

        data = copy.deepcopy(base)
        data["storage"]["root_size_bytes"] = "0x0"
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("root_size_bytes must be > 0" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["storage"]["root_lba_end"] = data["storage"]["root_lba_start"] - 1
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("root_lba_end must be >= root_lba_start" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["storage"]["root_lba_end"] = data["storage"]["root_lba_end"] - 1
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("root_size_bytes" in e and "sector_size" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["storage"]["write_whitelist"] = []
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("write_whitelist must be a non-empty list" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["storage"]["write_whitelist"] = ["boot"]
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("write_whitelist must not include boot_partition" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["storage"]["write_whitelist"] = ["userdata", "system"]
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("write_whitelist must be exactly [root_partition]" in e for e in errors), errors)

        data = copy.deepcopy(base)
        data["storage"]["write_whitelist"] = ["userdata", "userdata"]
        errors = check.validate_board_data(data, ROOT)
        self.assertTrue(any("write_whitelist must not contain duplicates" in e for e in errors), errors)

    def test_module_wiring(self) -> None:
        module = json.loads((MODULE_DIR / "module.json").read_text(encoding="utf-8"))
        self.assertEqual(module["name"], "sm8150_ufs")
        self.assertEqual(module["subsystem"], "storage")
        self.assertEqual(module["exports"], ["include/sm8150_ufs.h"])
        self.assertEqual(module["depends"], ["soc/sm8150/clock-rpmh"])
        self.assertEqual(module["link_check"]["symbol"], "sm8150_ufs_init")
        self.assertEqual(
            module["link_check"]["marker"], "raphael-ios18-sm8150-ufs-rw-module"
        )
        source_text = SOURCE.read_text(encoding="utf-8")
        self.assertIn(module["link_check"]["symbol"], source_text)
        self.assertIn(module["link_check"]["marker"], source_text)
        self.assertIn("raphael-ios18-sm8150-ufs-module", source_text)
        self.assertIn('#include "sm8150_ufs.h"', source_text)
        self.assertIn('#include "sm8150_clock_rpmh.h"', source_text)
        test_text = HOST_TEST.read_text(encoding="utf-8")
        self.assertIn('#include "sm8150_ufs.h"', test_text)
        self.assertIn('#include "sm8150_clock_rpmh.h"', test_text)
        modules = tomllib.loads(MODULES.read_text(encoding="utf-8"))["profiles"]
        for profile in ("daily", "debug", "recovery"):
            self.assertIn("soc/sm8150/ufs", modules[profile])
        manifest = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))
        self.assertEqual(manifest["status"], "porting")
        self.assertEqual(manifest["depends"], ["platform"])
        self.assertIn("soc/sm8150/ufs", manifest["modules"])
        self.assertIn("drivers/soc/sm8150/ufs/tests/test_ufs.c", manifest["host_tests"])
        self.assertIn("tests/test_ufs_driver.py", manifest["host_tests"])
        self.assertEqual(manifest["boot_args"], [])
        self.assertTrue(
            any("read-only" in limit.lower() for limit in manifest["limits"])
        )
        self.assertTrue(any("HFS+" in limit for limit in manifest["limits"]))
        self.assertEqual(check.validate_config_truth(ROOT), [])
        self.assertEqual(check.validate_board(ROOT), [])


class UfsHostTestFailabilityTest(unittest.TestCase):
    def _run_variant(self, mutator=None) -> subprocess.CompletedProcess:
        compiler = _compiler()
        assert compiler is not None
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            module = work / "ufs"
            shutil.copytree(MODULE_DIR, module)
            if mutator is not None:
                mutator(module)
            output = work / "ufs_host"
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
                    str(module / "tests" / "test_ufs.c"),
                    str(module / "src" / "sm8150_ufs.c"),
                    str(CLOCK_DIR / "src" / "sm8150_clock_rpmh.c"),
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
            msg=f"baseline sm8150_ufs_host must pass:\n{result.stderr}",
        )
        self.assertIn("all checks passed", result.stdout)

    def _assert_mutation_fails(self, mutator, defect: str) -> None:
        if _compiler() is None:
            self.skipTest("no host C compiler available")
        result = self._run_variant(mutator)
        self.assertNotEqual(
            result.returncode,
            0,
            msg=f"sm8150_ufs_host must fail when {defect}",
        )
        self.assertIn("FAIL:", result.stderr)

    def test_host_test_fails_when_write_lock_opened(self) -> None:
        def mutate(module: Path) -> None:
            path = module / "src" / "sm8150_ufs.c"
            text = path.read_text(encoding="utf-8")
            original = (
                "    if (!ufs_state.initialized || !ufs_state.write_unlocked) {\n"
                "        return SM8150_UFS_ERR_WRITE_PROTECTED;\n"
                "    }"
            )
            replacement = (
                "    if (0) {\n"
                "        return SM8150_UFS_ERR_WRITE_PROTECTED;\n"
                "    }"
            )
            self.assertIn(original, text, msg="default write lock guard not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(mutate, "the default write lock is bypassed")

    def test_host_test_fails_when_write_whitelist_or_flush_broken(self) -> None:
        def mutate_name(module: Path) -> None:
            path = module / "src" / "sm8150_ufs.c"
            text = path.read_text(encoding="utf-8")
            original = (
                "        !strings_equal(partition->name,\n"
                "                       SM8150_UFS_WRITE_WHITELIST_PARTITION) ||"
            )
            replacement = "        0 ||"
            self.assertIn(original, text, msg="whitelist name check not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(mutate_name, "non-whitelisted partition name is writable")

        def mutate_write_bounds(module: Path) -> None:
            path = module / "src" / "sm8150_ufs.c"
            text = path.read_text(encoding="utf-8")
            original = (
                "    if (descriptor->lba < partition->lba_start ||\n"
                "        descriptor->lba > partition->lba_end) {\n"
                "        return SM8150_UFS_ERR_OUT_OF_RANGE;\n"
                "    }"
            )
            replacement = (
                "    if (descriptor->lba > partition->lba_end) {\n"
                "        return SM8150_UFS_ERR_OUT_OF_RANGE;\n"
                "    }"
            )
            self.assertIn(original, text, msg="write LBA lower-bound check not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(mutate_write_bounds, "write below root_lba_start is accepted")

        def mutate_unlock_callbacks(module: Path) -> None:
            path = module / "src" / "sm8150_ufs.c"
            text = path.read_text(encoding="utf-8")
            original = (
                "    if (ufs_state.backend.write_sectors == NULL ||\n"
                "        ufs_state.backend.flush == NULL) {\n"
                "        return SM8150_UFS_ERR_NOT_SUPPORTED;\n"
                "    }"
            )
            replacement = (
                "    if (0) {\n"
                "        return SM8150_UFS_ERR_NOT_SUPPORTED;\n"
                "    }"
            )
            self.assertIn(original, text, msg="unlock callback requirement not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(
            mutate_unlock_callbacks, "unlock succeeds without write/flush callbacks"
        )

        def mutate_flush_swallow(module: Path) -> None:
            path = module / "src" / "sm8150_ufs.c"
            text = path.read_text(encoding="utf-8")
            original = (
                "    if (ufs_state.backend.flush(ufs_state.backend.ctx) != 0) {\n"
                "        return SM8150_UFS_ERR_FLUSH;\n"
                "    }"
            )
            replacement = (
                "    if (ufs_state.backend.flush(ufs_state.backend.ctx) != 0) {\n"
                "        return SM8150_UFS_OK;\n"
                "    }"
            )
            self.assertIn(original, text, msg="flush error propagation not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(mutate_flush_swallow, "backend flush failure is swallowed")

        def mutate_write_swallow(module: Path) -> None:
            path = module / "src" / "sm8150_ufs.c"
            text = path.read_text(encoding="utf-8")
            original = (
                "    if (ufs_state.backend.write_sectors(\n"
                "            ufs_state.backend.ctx, lba, sector_count, buffer,\n"
                "            buffer_size) != 0) {\n"
                "        return SM8150_UFS_ERR_TRANSPORT;\n"
                "    }"
            )
            replacement = (
                "    if (ufs_state.backend.write_sectors(\n"
                "            ufs_state.backend.ctx, lba, sector_count, buffer,\n"
                "            buffer_size) != 0) {\n"
                "        return SM8150_UFS_OK;\n"
                "    }"
            )
            self.assertIn(original, text, msg="write error propagation not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(mutate_write_swallow, "backend write failure is swallowed")

        def mutate_rw_mount_flag(module: Path) -> None:
            path = module / "src" / "sm8150_ufs.c"
            text = path.read_text(encoding="utf-8")
            original = "    mount.read_only = false;"
            replacement = "    mount.read_only = true;"
            self.assertIn(original, text, msg="rw mount read_only=false not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(mutate_rw_mount_flag, "read-write mount requests read-only")

        def mutate_reset_lock(module: Path) -> None:
            path = module / "src" / "sm8150_ufs.c"
            text = path.read_text(encoding="utf-8")
            original = (
                "static void ufs_reset_state(void)\n"
                "{\n"
                "    ufs_state.initialized = false;\n"
                "    ufs_state.write_unlocked = false;"
            )
            replacement = (
                "static void ufs_reset_state(void)\n"
                "{\n"
                "    ufs_state.initialized = false;\n"
                "    ufs_state.write_unlocked = true;"
            )
            self.assertIn(original, text, msg="reset write lock not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(mutate_reset_lock, "reset/deinit leaves writes unlocked")

    def test_host_test_fails_when_lba_range_check_opened(self) -> None:
        def mutate(module: Path) -> None:
            path = module / "src" / "sm8150_ufs.c"
            text = path.read_text(encoding="utf-8")
            original = (
                "    if (descriptor->lba < partition->lba_start || "
                "descriptor->lba > partition->lba_end) {"
            )
            replacement = (
                "    if (descriptor->lba < partition->lba_start && "
                "descriptor->lba > partition->lba_end) {"
            )
            self.assertIn(original, text, msg="LBA range check not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(mutate, "out-of-range LBA rejection is bypassed")

    def test_host_test_fails_when_block_size_check_accepts(self) -> None:
        def mutate(module: Path) -> None:
            path = module / "src" / "sm8150_ufs.c"
            text = path.read_text(encoding="utf-8")
            original = "        return SM8150_UFS_ERR_INVALID_BLOCK_SIZE;"
            replacement = "        return SM8150_UFS_OK;"
            self.assertIn(original, text, msg="block-size error return not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(mutate, "invalid block size is accepted")

    def test_host_test_fails_when_root_fs_constraint_opened(self) -> None:
        def mutate(module: Path) -> None:
            path = module / "src" / "sm8150_ufs.c"
            text = path.read_text(encoding="utf-8")
            original = (
                "    if (!strings_equal(geometry->root_fs, SM8150_UFS_ROOT_FS)) {\n"
                "        return SM8150_UFS_ERR_ROOT_FS;\n"
                "    }"
            )
            replacement = (
                "    if (geometry->root_fs == NULL) {\n"
                "        return SM8150_UFS_ERR_ROOT_FS;\n"
                "    }"
            )
            self.assertIn(original, text, msg="root_fs constraint not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(mutate, "non-HFS+ root_fs is accepted")

    def test_host_test_fails_when_buffer_boundary_opened(self) -> None:
        def mutate(module: Path) -> None:
            path = module / "src" / "sm8150_ufs.c"
            text = path.read_text(encoding="utf-8")
            original = "        return SM8150_UFS_ERR_BUFFER_TOO_SMALL;"
            replacement = "        return SM8150_UFS_OK;"
            self.assertIn(original, text, msg="buffer boundary return not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(mutate, "too-small read buffer is accepted")

    def test_host_test_fails_when_controller_error_swallowed(self) -> None:
        def mutate(module: Path) -> None:
            path = module / "src" / "sm8150_ufs.c"
            text = path.read_text(encoding="utf-8")
            original = "        return SM8150_UFS_ERR_CONTROLLER;"
            replacement = "        return SM8150_UFS_OK;"
            self.assertIn(original, text, msg="controller error return not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(mutate, "controller init failure is swallowed")

    def test_host_test_fails_when_transport_or_mount_error_swallowed(self) -> None:
        def mutate_transport(module: Path) -> None:
            path = module / "src" / "sm8150_ufs.c"
            text = path.read_text(encoding="utf-8")
            original = "        return SM8150_UFS_ERR_TRANSPORT;"
            replacement = "        return SM8150_UFS_OK;"
            self.assertIn(original, text, msg="transport error return not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(
            mutate_transport, "block read transport failure is swallowed"
        )

        def mutate_mount(module: Path) -> None:
            path = module / "src" / "sm8150_ufs.c"
            text = path.read_text(encoding="utf-8")
            original = "        return SM8150_UFS_ERR_MOUNT;"
            replacement = "        return SM8150_UFS_OK;"
            self.assertIn(original, text, msg="mount error return not found")
            path.write_text(text.replace(original, replacement, 1), encoding="utf-8")

        self._assert_mutation_fails(mutate_mount, "HFS+ mount failure is swallowed")


if __name__ == "__main__":
    unittest.main()
