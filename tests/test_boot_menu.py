"""Host tests for T-M1-05 boot contract and boot/menu selector.

These tests catch:
  - C selector regressions in one-shot request priority (request must outrank
    default), default/fallback order, duplicate primary/fallback handling, and
    explicit failure (no silent fallback) for unknown/empty/bad-version
    config or request inputs;
  - non-freestanding or warning-producing shared contract/selector builds;
  - C host test mutations that would hide wrong priority, reversed fallback
    order or silent fallback to the default profile;
  - host config generator drift from boards/profiles/menu.toml or from the
    contract header bounds, and invalid profile/policy accepted silently.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONTRACT = ROOT / "boot" / "common" / "include" / "raphael_boot_contract.h"
MENU_HEADER = ROOT / "boot" / "menu" / "include" / "boot_menu.h"
MENU_SOURCE = ROOT / "boot" / "menu" / "src" / "boot_menu.c"
MENU_TEST = ROOT / "boot" / "menu" / "tests" / "test_boot_menu.c"
MENU_CONFIG = ROOT / "boot" / "menu" / "config.py"
MENU_POLICY = ROOT / "boot" / "menu" / "menu.toml"
PROFILES_DIR = ROOT / "boards" / "profiles"
RUN_TESTS = ROOT / "boot" / "menu" / "run_tests.sh"

LOADER = importlib.machinery.SourceFileLoader(
    "raphael_boot_menu_config", str(MENU_CONFIG)
)
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC is not None
menu_config = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(menu_config)


def _compiler() -> str | None:
    return shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")


def _compile(
    compiler: str,
    include_dirs: list[Path],
    sources: list[Path],
    output: Path,
    extra_flags: tuple[str, ...] = (),
) -> subprocess.CompletedProcess:
    cmd = [
        compiler,
        "-std=c11",
        "-Wall",
        "-Wextra",
        "-Werror",
        "-O2",
        *[f"-I{d}" for d in include_dirs],
        *[str(s) for s in sources],
        *extra_flags,
        "-o",
        str(output),
    ]
    return subprocess.run(cmd, capture_output=True, text=True)


def _compile_and_run(
    include_dirs: list[Path],
    sources: list[Path],
    output: Path,
) -> subprocess.CompletedProcess:
    compiler = _compiler()
    assert compiler is not None
    built = _compile(compiler, include_dirs, sources, output)
    if built.returncode != 0:
        return built
    return subprocess.run([str(output)], capture_output=True, text=True)


class BootMenuCTest(unittest.TestCase):
    def test_c_selector_passes(self) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            result = _compile_and_run(
                [ROOT / "boot" / "common" / "include", ROOT / "boot" / "menu" / "include"],
                [MENU_SOURCE, MENU_TEST],
                work / "boot_menu_host",
            )
            self.assertEqual(
                result.returncode,
                0,
                msg=f"boot_menu_host must pass:\n{result.stderr}",
            )
            self.assertIn("boot_menu_host: PASS", result.stdout)

    def test_freestanding_header_and_selector_compile(self) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            probe = work / "probe.c"
            probe.write_text(
                '#include "boot_menu.h"\n'
                "int raphael_boot_probe(const raphael_boot_handoff_t *h) {\n"
                "    return h != 0 && h->version == RAPHAEL_BOOT_CONTRACT_VERSION;\n"
                "}\n",
                encoding="utf-8",
            )
            include_dirs = [
                ROOT / "boot" / "common" / "include",
                ROOT / "boot" / "menu" / "include",
            ]
            for source, out in (
                (probe, work / "probe.o"),
                (MENU_SOURCE, work / "boot_menu.o"),
            ):
                built = _compile(
                    compiler,
                    include_dirs,
                    [source],
                    out,
                    extra_flags=("-ffreestanding", "-c"),
                )
                self.assertEqual(
                    built.returncode,
                    0,
                    msg=f"freestanding C11 compile failed for {source.name}:\n{built.stderr}",
                )

    def test_standalone_script_passes(self) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            env = dict(os.environ)
            env["CC"] = compiler
            result = subprocess.run(
                [str(RUN_TESTS), tmp],
                capture_output=True,
                text=True,
                env=env,
            )
            self.assertEqual(
                result.returncode,
                0,
                msg=f"boot/menu/run_tests.sh must pass:\n{result.stderr}",
            )
            self.assertIn("boot_menu_host: PASS", result.stdout)
            self.assertTrue((Path(tmp) / "boot_menu_host").is_file())

    def _run_mutated_selector(self, mutated_source: str, label: str) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            mutated = work / "boot_menu.c"
            mutated.write_text(mutated_source, encoding="utf-8")
            result = _compile_and_run(
                [ROOT / "boot" / "common" / "include", ROOT / "boot" / "menu" / "include"],
                [mutated, MENU_TEST],
                work / f"boot_menu_{label}",
            )
            self.assertNotEqual(
                result.returncode,
                0,
                msg=f"boot_menu_host must fail when {label}",
            )
            self.assertIn("FAIL:", result.stderr)

    def test_priority_mutation_fails(self) -> None:
        source = MENU_SOURCE.read_text(encoding="utf-8")
        target = (
            "        if (!find_profile(config, request->profile, &requested_index)) {\n"
            "            return RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE;\n"
            "        }\n"
            "        primary_index = requested_index;\n"
        )
        replacement = (
            "        if (!find_profile(config, request->profile, &requested_index)) {\n"
            "            return RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE;\n"
            "        }\n"
            "        primary_index = default_index;\n"
            "        (void)requested_index;\n"
        )
        self.assertIn(target, source, msg="one-shot request priority block not found")
        self._run_mutated_selector(
            source.replace(target, replacement, 1),
            "the one-shot request stops outranking the default profile",
        )

    def test_silent_fallback_mutations_fail(self) -> None:
        source = MENU_SOURCE.read_text(encoding="utf-8")
        request_target = (
            "        if (!find_profile(config, request->profile, &requested_index)) {\n"
            "            return RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE;\n"
            "        }\n"
            "        primary_index = requested_index;\n"
        )
        request_replacement = (
            "        if (!find_profile(config, request->profile, &requested_index)) {\n"
            "            requested_index = default_index;\n"
            "        }\n"
            "        primary_index = requested_index;\n"
        )
        self.assertIn(request_target, source, msg="one-shot request resolution block not found")
        with self.subTest(defect="unknown one-shot request silently falls back to default"):
            self._run_mutated_selector(
                source.replace(request_target, request_replacement, 1),
                "unknown one-shot request silently falls back",
            )

        default_target = (
            "    if (!find_profile(config, config->default_profile, &default_index)) {\n"
            "        return RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE;\n"
            "    }\n"
        )
        default_replacement = (
            "    if (!find_profile(config, config->default_profile, &default_index)) {\n"
            "        default_index = 0u;\n"
            "    }\n"
        )
        self.assertIn(default_target, source, msg="default profile resolution block not found")
        with self.subTest(defect="unknown default profile silently selects first entry"):
            self._run_mutated_selector(
                source.replace(default_target, default_replacement, 1),
                "unknown default profile silently selects the first entry",
            )

    def test_fallback_order_mutation_fails(self) -> None:
        source = MENU_SOURCE.read_text(encoding="utf-8")
        marker = "        if (!find_profile(config, config->fallback_order[fallback_index],"
        self.assertIn(marker, source, msg="fallback candidate loop not found")
        self.assertEqual(
            source.count(marker), 1, msg="fallback candidate loop must be unique"
        )
        mutated = source.replace(
            "config->fallback_order[fallback_index]",
            "config->fallback_order[config->fallback_count - 1u - fallback_index]",
            1,
        )
        self.assertNotEqual(mutated, source)
        self._run_mutated_selector(
            mutated,
            "fallback candidate order is reversed",
        )

    def test_bad_version_mutation_fails(self) -> None:
        source = MENU_SOURCE.read_text(encoding="utf-8")
        target = (
            "    if (config->version != RAPHAEL_BOOT_CONTRACT_VERSION) {\n"
            "        return RAPHAEL_BOOT_ERR_BAD_VERSION;\n"
            "    }\n"
        )
        replacement = (
            "    if (config->version != RAPHAEL_BOOT_CONTRACT_VERSION) {\n"
            "        /* mutated: accept bad ABI version */\n"
            "    }\n"
        )
        self.assertIn(target, source, msg="config version check block not found")
        self._run_mutated_selector(
            source.replace(target, replacement, 1),
            "bad config ABI version is accepted",
        )


class BootMenuConfigTest(unittest.TestCase):
    def test_generator_limits_match_contract(self) -> None:
        text = CONTRACT.read_text(encoding="utf-8")
        defs = {
            name: int(value)
            for name, value in re.findall(
                r"^#define\s+RAPHAEL_BOOT_(PROFILE_NAME_MAX|MAX_PROFILES|MAX_FALLBACKS)\s+([0-9]+)u\s*$",
                text,
                re.MULTILINE,
            )
        }
        self.assertEqual(defs.get("PROFILE_NAME_MAX"), menu_config.PROFILE_NAME_MAX)
        self.assertEqual(defs.get("MAX_PROFILES"), menu_config.MAX_PROFILES)
        self.assertEqual(defs.get("MAX_FALLBACKS"), menu_config.MAX_FALLBACKS)

    def test_repository_config_generation_is_deterministic(self) -> None:
        result = subprocess.run(
            [sys.executable, str(MENU_CONFIG), "generate", "--root", str(ROOT)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, msg=result.stderr)
        second = subprocess.run(
            [sys.executable, str(MENU_CONFIG), "generate", "--root", str(ROOT)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(second.returncode, 0, msg=second.stderr)
        self.assertEqual(result.stdout, second.stdout)

        profiles = {}
        for path in sorted(PROFILES_DIR.glob("*.toml")):
            data = tomllib.loads(path.read_text(encoding="utf-8"))
            profiles[data["name"]] = len(data["bootargs"])
        policy = tomllib.loads(MENU_POLICY.read_text(encoding="utf-8"))
        header = result.stdout
        self.assertIn(f".entry_count = {len(profiles)}u,", header)
        for name, count in profiles.items():
            self.assertIn(
                f'{{ .name = "{name}", .bootargs_count = {count}u }},', header
            )
        self.assertIn(f'.default_profile = "{policy["default_profile"]}",', header)
        self.assertIn(f".fallback_count = {len(policy['fallback_order'])}u,", header)
        fallbacks = ", ".join(f'"{name}"' for name in policy["fallback_order"])
        self.assertIn(f".fallback_order = {{ {fallbacks} }},", header)
        self.assertNotIn(str(ROOT), header)

    def test_generated_config_compiles_and_selects(self) -> None:
        compiler = _compiler()
        if compiler is None:
            self.skipTest("no host C compiler available")
        policy = tomllib.loads(MENU_POLICY.read_text(encoding="utf-8"))
        default_profile = policy["default_profile"]
        fallbacks = policy["fallback_order"]
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            header_path = work / "menu_config.h"
            generated = subprocess.run(
                [
                    sys.executable,
                    str(MENU_CONFIG),
                    "generate",
                    "--root",
                    str(ROOT),
                    "--output",
                    str(header_path),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(generated.returncode, 0, msg=generated.stderr)
            self.assertTrue(header_path.is_file())
            fallback_check = ""
            if fallbacks:
                expected_fallback = fallbacks[0]
                fallback_check = (
                    "    if (selection.candidate_count < 2u ||\n"
                    f'        strcmp(config.entries[selection.candidate_indices[1]].name, "{expected_fallback}") != 0) {{\n'
                    "        return 3;\n"
                    "    }\n"
                )
            probe = work / "probe.c"
            probe.write_text(
                "#include <string.h>\n"
                '#include "boot_menu.h"\n'
                '#include "menu_config.h"\n'
                "int main(void) {\n"
                "    static const raphael_boot_menu_config_t config =\n"
                "        RAPHAEL_BOOT_MENU_GENERATED_CONFIG_INITIALIZER;\n"
                "    raphael_boot_menu_selection_t selection;\n"
                "    if (boot_menu_select(&config, 0, &selection) != RAPHAEL_BOOT_OK) {\n"
                "        return 1;\n"
                "    }\n"
                f'    if (strcmp(config.entries[selection.primary_index].name, "{default_profile}") != 0) {{\n'
                "        return 2;\n"
                "    }\n"
                f"{fallback_check}"
                "    return 0;\n"
                "}\n",
                encoding="utf-8",
            )
            result = _compile_and_run(
                [
                    ROOT / "boot" / "common" / "include",
                    ROOT / "boot" / "menu" / "include",
                    work,
                ],
                [MENU_SOURCE, probe],
                work / "probe",
            )
            self.assertEqual(
                result.returncode,
                0,
                msg=f"generated menu config probe failed:\n{result.stderr}",
            )

    def _write_fixture(
        self,
        root: Path,
        profiles: dict[str, str],
        policy_text: str | None,
        policy_name: str = "menu.toml",
    ) -> tuple[Path, Path]:
        profiles_dir = root / "profiles"
        profiles_dir.mkdir(parents=True, exist_ok=True)
        for name, text in profiles.items():
            (profiles_dir / f"{name}.toml").write_text(text, encoding="utf-8")
        policy_path = root / policy_name
        if policy_text is not None:
            policy_path.write_text(policy_text, encoding="utf-8")
        return profiles_dir, policy_path

    @staticmethod
    def _profile(name: str, bootargs: tuple[str, ...] = ()) -> str:
        return (
            "schema_version = 1\n"
            f'name = "{name}"\n'
            f'purpose = "fixture {name} profile"\n'
            f"bootargs = {json.dumps(list(bootargs))}\n"
        )

    @staticmethod
    def _policy(default: str = "daily", fallbacks: tuple[str, ...] = ("recovery",)) -> str:
        return (
            "schema_version = 1\n"
            f'default_profile = "{default}"\n'
            f"fallback_order = {json.dumps(list(fallbacks))}\n"
        )

    def test_generator_rejects_invalid_profiles_and_policy(self) -> None:
        valid_profiles = {
            "daily": self._profile("daily"),
            "recovery": self._profile("recovery"),
        }
        cases: list[tuple[str, dict[str, str], str | None, str]] = [
            ("missing profiles dir", {}, self._policy(), "profiles directory not found"),
            (
                "invalid profile TOML",
                {"daily": "schema_version = [", "recovery": self._profile("recovery")},
                self._policy(),
                "invalid TOML",
            ),
            (
                "profile schema version",
                {
                    "daily": self._profile("daily").replace("schema_version = 1", "schema_version = 2"),
                    "recovery": self._profile("recovery"),
                },
                self._policy(),
                "schema_version",
            ),
            (
                "profile name mismatch",
                {"daily": self._profile("recovery"), "recovery": self._profile("recovery")},
                self._policy(),
                "must match filename",
            ),
            (
                "profile bootargs type",
                {
                    "daily": self._profile("daily").replace("bootargs = []", 'bootargs = "x"'),
                    "recovery": self._profile("recovery"),
                },
                self._policy(),
                "bootargs",
            ),
            (
                "profile name invalid id",
                {"Daily": self._profile("Daily"), "recovery": self._profile("recovery")},
                self._policy(),
                "valid C/config id",
            ),
            (
                "policy missing",
                valid_profiles,
                None,
                "menu policy not found",
            ),
            (
                "policy bad schema version",
                valid_profiles,
                self._policy().replace("schema_version = 1", "schema_version = 9"),
                "schema_version",
            ),
            (
                "policy unknown default",
                valid_profiles,
                self._policy(default="bogus"),
                "default_profile",
            ),
            (
                "policy unknown fallback",
                valid_profiles,
                self._policy(fallbacks=("bogus",)),
                "fallback profile",
            ),
            (
                "policy duplicate fallback",
                valid_profiles,
                self._policy(fallbacks=("recovery", "recovery")),
                "duplicate fallback",
            ),
            (
                "policy too many fallbacks",
                valid_profiles,
                self._policy(fallbacks=("daily", "recovery", "daily", "recovery")),
                "fallback_order length",
            ),
        ]
        for label, profiles, policy_text, expected_error in cases:
            with self.subTest(case=label), tempfile.TemporaryDirectory() as tmp:
                work = Path(tmp)
                profiles_dir, policy_path = self._write_fixture(
                    work, profiles, policy_text
                )
                if label == "missing profiles dir":
                    shutil.rmtree(profiles_dir)
                with self.assertRaises(menu_config.ConfigError) as ctx:
                    menu_config.generate(profiles_dir, policy_path)
                self.assertIn(expected_error, "\n".join(ctx.exception.errors))

    def test_generator_rejects_profile_overflow(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            profiles = {
                name: self._profile(name)
                for name in ("daily", "debug", "recovery", "extra", "overflow")
            }
            profiles_dir, policy_path = self._write_fixture(
                work, profiles, self._policy()
            )
            with self.assertRaises(menu_config.ConfigError) as ctx:
                menu_config.generate(profiles_dir, policy_path)
            self.assertIn("exceeds contract bound", "\n".join(ctx.exception.errors))

    def test_generator_cli_failure_returns_nonzero(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            profiles_dir, policy_path = self._write_fixture(
                work,
                {"daily": self._profile("daily")},
                self._policy(default="bogus"),
            )
            result = subprocess.run(
                [
                    sys.executable,
                    str(MENU_CONFIG),
                    "generate",
                    "--profiles",
                    str(profiles_dir),
                    "--policy",
                    str(policy_path),
                ],
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("FAIL:", result.stderr)


if __name__ == "__main__":
    unittest.main()
