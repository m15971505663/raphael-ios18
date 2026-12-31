"""Host tests for the driver module contract (module.json v1) validation.

These tests catch malformed module.json declarations, missing sources/exports/
include directories/test sources, absolute paths and path traversal/symlink
escapes, duplicate module names, missing subsystem manifests, unknown
dependencies, dependency cycles, undeclared/non-exported cross-module includes,
bad link_check declarations and enabled-profile dependency gaps.
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
import importlib.machinery  # noqa: E402
import importlib.util  # noqa: E402
import sys  # noqa: E402

LOADER = importlib.machinery.SourceFileLoader(
    "raphael_module_contract_test", str(ROOT / "kernel" / "module_contract.py")
)
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC is not None
contract = importlib.util.module_from_spec(SPEC)
sys.modules[LOADER.name] = contract
LOADER.exec_module(contract)


class ModuleContractTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self._make_base()

    def _write(self, rel: str, text: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def _make_base(self) -> None:
        self._write("kernel/subsystems/core-kernel/manifest.toml", "schema_version = 1\n")
        self._write(
            "boards/raphael/modules.toml",
            "schema_version = 1\n\n[profiles]\n"
            "daily = []\ndebug = []\nrecovery = []\n",
        )

    def _default_module(self, path: str, name: str | None = None) -> dict:
        module_name = name or path.split("/")[-1].replace("-", "_")
        return {
            "schema_version": 1,
            "name": module_name,
            "subsystem": "core-kernel",
            "description": f"fixture module {module_name}",
            "sources": ["module.c"],
            "include_dirs": [],
            "depends": [],
            "exports": [],
            "tests": [],
            "link_check": {
                "symbol": f"raphael_{module_name}_probe",
                "marker": f"raphael-{module_name}-marker",
            },
        }

    def _write_module(
        self,
        path: str,
        *,
        data: dict | None = None,
        name: str | None = None,
        files: dict[str, str] | None = None,
    ) -> Path:
        module_dir = self.root / "drivers" / path
        module_dir.mkdir(parents=True, exist_ok=True)
        payload = data if data is not None else self._default_module(path, name)
        payload_name = payload.get("name") if isinstance(payload.get("name"), str) else "fixture"
        symbol = f"raphael_{payload_name}_probe"
        marker = f"raphael-{payload_name}-marker"
        default_files = {
            "module.c": (
                f'const char fixture_marker[] = "{marker}";\n'
                f"int {symbol}(void) {{ return 0; }}\n"
            )
        }
        for rel, text in (files if files is not None else default_files).items():
            target = module_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        (module_dir / "module.json").write_text(
            json.dumps(payload, indent=2) + "\n", encoding="utf-8"
        )
        return module_dir

    def _enable(self, *profile_modules: tuple[str, list[str]]) -> None:
        profiles = {"daily": [], "debug": [], "recovery": []}
        for profile, modules in profile_modules:
            profiles[profile] = modules
        lines = ["schema_version = 1", "", "[profiles]"]
        for profile in ("daily", "debug", "recovery"):
            lines.append(f"{profile} = {json.dumps(profiles[profile])}")
        self._write("boards/raphael/modules.toml", "\n".join(lines) + "\n")

    def _errors(self) -> list[str]:
        return contract.validate_modules(self.root)

    def test_repository_modules_valid_and_enabled(self) -> None:
        self.assertEqual(contract.validate_modules(ROOT), [])
        enabled = contract.enabled_module_specs(ROOT)
        self.assertEqual(
            [info.path for info in enabled],
            [
                "common/early-stage",
                "common/kernel-log",
                "soc/sm8150/clock-rpmh",
                "protocol/power-policy",
                "soc/sm8150/platform",
                "soc/sm8150/cpu",
                "board/raphael/bringup",
                "common/hello",
                "protocol/display-panel",
                "protocol/touch-core",
                "soc/sm8150/charger-fg",
                "soc/sm8150/gpu-core",
                "soc/sm8150/ufs",
                "soc/sm8150/usb",
            ],
        )
        by_path = {info.path: info for info in enabled}
        self.assertEqual(by_path["common/hello"].data["name"], "hello")
        self.assertEqual(by_path["common/kernel-log"].data["name"], "kernel_log")
        self.assertEqual(by_path["protocol/display-panel"].data["name"], "display_panel")
        self.assertEqual(by_path["protocol/display-panel"].data["subsystem"], "display")
        self.assertEqual(by_path["protocol/touch-core"].data["name"], "touch_core")
        self.assertEqual(by_path["protocol/touch-core"].data["subsystem"], "touch")
        self.assertEqual(by_path["soc/sm8150/charger-fg"].data["name"], "sm8150_charger_fg")
        self.assertEqual(by_path["soc/sm8150/charger-fg"].data["subsystem"], "platform")
        self.assertEqual(
            by_path["soc/sm8150/clock-rpmh"].data["name"], "sm8150_clock_rpmh"
        )
        self.assertEqual(by_path["soc/sm8150/platform"].data["name"], "sm8150_platform")
        self.assertEqual(by_path["soc/sm8150/cpu"].data["name"], "sm8150_cpu")
        self.assertEqual(by_path["soc/sm8150/ufs"].data["name"], "sm8150_ufs")
        self.assertEqual(by_path["soc/sm8150/usb"].data["name"], "sm8150_usb")
        self.assertEqual(by_path["board/raphael/bringup"].data["name"], "raphael_bringup")
        self.assertIn("protocol/power-policy", by_path["soc/sm8150/platform"].data["depends"])
        self.assertIn("soc/sm8150/platform", by_path["soc/sm8150/cpu"].data["depends"])
        self.assertIn("soc/sm8150/clock-rpmh", by_path["soc/sm8150/cpu"].data["depends"])
        self.assertIn("soc/sm8150/clock-rpmh", by_path["soc/sm8150/ufs"].data["depends"])
        self.assertIn("soc/sm8150/clock-rpmh", by_path["soc/sm8150/usb"].data["depends"])
        self.assertIn("common/kernel-log", by_path["board/raphael/bringup"].data["depends"])
        self.assertIn("soc/sm8150/cpu", by_path["board/raphael/bringup"].data["depends"])

    def test_valid_two_module_fixture_passes(self) -> None:
        self._write_module(
            "common/a",
            data={
                **self._default_module("common/a"),
                "include_dirs": ["include"],
                "exports": ["include/a.h"],
            },
            files={
                "module.c": (
                    'const char raphael_a_marker[] = "raphael-a-marker";\n'
                    "int raphael_a_probe(void) { return 0; }\n"
                ),
                "include/a.h": "int raphael_a_probe(void);\n",
            },
        )
        self._write_module(
            "protocol/b",
            data={
                **self._default_module("protocol/b"),
                "depends": ["common/a"],
                "tests": [{"name": "b_test", "sources": ["tests/test_b.c"]}],
            },
            files={
                "module.c": (
                    '#include <a.h>\n'
                    'const char raphael_b_marker[] = "raphael-b-marker";\n'
                    "int raphael_b_probe(void) { return 0; }\n"
                ),
                "tests/test_b.c": "int main(void) { return 0; }\n",
            },
        )
        self._enable(("daily", ["common/a", "protocol/b"]), ("debug", ["common/a", "protocol/b"]))
        self.assertEqual(self._errors(), [])
        enabled = contract.enabled_module_specs(self.root)
        self.assertEqual([info.path for info in enabled], ["common/a", "protocol/b"])

    def test_malformed_module_json_fails(self) -> None:
        base = self._default_module("common/bad")

        def check(mutator, expected: str, *, files: dict[str, str] | None = None) -> None:
            payload = json.loads(json.dumps(base))
            mutator(payload)
            module_dir = self.root / "drivers" / "common" / "bad"
            if module_dir.exists():
                shutil.rmtree(module_dir)
            self._write_module("common/bad", data=payload, files=files)
            errors = self._errors()
            self.assertTrue(any(expected in err for err in errors), errors)

        check(lambda d: d.pop("description"), "missing field 'description'")
        check(lambda d: d.__setitem__("schema_version", 2), "schema_version must be integer 1")
        check(lambda d: d.__setitem__("schema_version", "1"), "schema_version must be integer 1")
        check(lambda d: d.__setitem__("extra", 1), "unknown field(s): extra")
        check(lambda d: d.__setitem__("name", "Bad-Name"), "invalid module name")
        check(lambda d: d.__setitem__("description", "  "), "description must be a non-empty string")
        check(lambda d: d.__setitem__("subsystem", "missing"), "subsystem manifest not found")
        check(lambda d: d.__setitem__("sources", []), "sources: must not be empty")
        check(lambda d: d.__setitem__("sources", "module.c"), "sources: must be a list")
        check(lambda d: d.__setitem__("tests", {}), "tests must be a list of test targets")
        check(
            lambda d: d.__setitem__("tests", [{"name": "t", "sources": ["missing.c"]}]),
            "missing file 'missing.c'",
        )
        check(
            lambda d: d.__setitem__(
                "tests", [{"name": "t", "sources": ["module.c"]}, {"name": "t", "sources": ["module.c"]}]
            ),
            "duplicate test name 't'",
        )
        check(
            lambda d: d.__setitem__("link_check", {"symbol": "raphael_bad_probe"}),
            "link_check.marker must be a non-empty string",
        )
        check(
            lambda d: d.__setitem__("link_check", {"symbol": "not-an-identifier", "marker": "m"}),
            "link_check.symbol is not a valid identifier",
        )
        check(
            lambda d: d.__setitem__("link_check", {"symbol": "missing_symbol", "marker": "raphael-bad-marker"}),
            "link_check.symbol 'missing_symbol' not found in module sources",
        )
        check(
            lambda d: d.__setitem__("link_check", {"symbol": "raphael_bad_probe", "marker": "missing-marker"}),
            "link_check.marker 'missing-marker' not found in module sources",
        )

        # Invalid JSON is reported as parse failure, not silently skipped.
        (self.root / "drivers" / "common" / "bad" / "module.json").write_text("{", encoding="utf-8")
        errors = self._errors()
        self.assertTrue(any("invalid JSON drivers/common/bad/module.json" in err for err in errors), errors)

    def test_missing_sources_exports_include_dirs_and_test_sources_fail(self) -> None:
        cases = [
            ({"sources": ["missing.c"]}, "missing file 'missing.c'"),
            ({"sources": ["module.txt"]}, "unsupported suffix for 'module.txt'"),
            ({"exports": ["include/missing.h"]}, "missing file 'include/missing.h'"),
            ({"exports": ["module.c"]}, "unsupported suffix for 'module.c'"),
            ({"include_dirs": ["missing_dir"]}, "missing directory 'missing_dir'"),
            (
                {"tests": [{"name": "t", "sources": ["tests/missing.c"]}]},
                "missing file 'tests/missing.c'",
            ),
        ]
        for overrides, expected in cases:
            with self.subTest(expected=expected):
                payload = {**self._default_module("common/bad"), **overrides}
                self._write_module("common/bad", data=payload)
                errors = self._errors()
                self.assertTrue(any(expected in err for err in errors), errors)

    def test_path_traversal_absolute_and_symlink_escape_fail(self) -> None:
        (self.root / "outside.c").write_text("int outside(void) { return 0; }\n", encoding="utf-8")
        outside_h = self.root / "outside.h"
        outside_h.write_text("int outside(void);\n", encoding="utf-8")
        cases = [
            ({"sources": ["../outside.c"]}, "path traversal not allowed"),
            ({"sources": ["/etc/passwd"]}, "absolute path not allowed"),
            ({"sources": ["..\\outside.c"]}, "absolute path not allowed"),
            ({"include_dirs": [".."]}, "path traversal not allowed"),
            ({"include_dirs": ["/tmp"]}, "absolute path not allowed"),
            ({"exports": ["../outside.h"]}, "path traversal not allowed"),
            ({"exports": ["/tmp/outside.h"]}, "absolute path not allowed"),
            (
                {"tests": [{"name": "t", "sources": ["../outside.c"]}]},
                "path traversal not allowed",
            ),
            ({"depends": ["../common/a"]}, "path traversal not allowed"),
        ]
        for overrides, expected in cases:
            with self.subTest(expected=expected, overrides=overrides):
                payload = {**self._default_module("common/bad"), **overrides}
                self._write_module("common/bad", data=payload)
                errors = self._errors()
                self.assertTrue(any(expected in err for err in errors), errors)

        # A symlink inside the module pointing outside must not pass as a source.
        payload = {**self._default_module("common/bad"), "sources": ["escape.c"]}
        self._write_module("common/bad", data=payload)
        os.symlink(outside_h, self.root / "drivers" / "common" / "bad" / "escape.c")
        errors = self._errors()
        self.assertTrue(any("path escapes module directory" in err for err in errors), errors)

    def test_duplicate_module_name_fails(self) -> None:
        self._write_module("common/one", data=self._default_module("common/one", "dup"))
        self._write_module("common/two", data=self._default_module("common/two", "dup"))
        errors = self._errors()
        self.assertTrue(any("duplicate module name 'dup'" in err for err in errors), errors)

    def test_unknown_dependency_and_cycles_fail(self) -> None:
        payload = {
            **self._default_module("common/a"),
            "depends": ["common/missing"],
        }
        self._write_module("common/a", data=payload)
        errors = self._errors()
        self.assertTrue(any("unknown dependency module 'common/missing'" in err for err in errors), errors)

        self._write_module(
            "common/a", data={**self._default_module("common/a"), "depends": ["common/b"]}
        )
        self._write_module(
            "common/b", data={**self._default_module("common/b"), "depends": ["common/a"]}
        )
        errors = self._errors()
        self.assertTrue(any("module dependency cycle detected" in err for err in errors), errors)

        self._write_module(
            "common/a", data={**self._default_module("common/a"), "depends": ["common/a"]}
        )
        self._write_module("common/b", data=self._default_module("common/b"))
        errors = self._errors()
        self.assertTrue(any("module dependency cycle detected" in err for err in errors), errors)

    def test_cross_module_include_requires_declared_dependency_and_export(self) -> None:
        self._write_module(
            "common/a",
            data={
                **self._default_module("common/a"),
                "include_dirs": ["include"],
                "exports": ["include/a.h"],
            },
            files={
                "module.c": (
                    'const char raphael_a_marker[] = "raphael-a-marker";\n'
                    "int raphael_a_probe(void) { return 0; }\n"
                ),
                "include/a.h": "int raphael_a_probe(void);\n",
                "include/internal.h": "int a_internal(void);\n",
            },
        )
        include_line = '#include "../../common/a/include/a.h"\n'
        payload = self._default_module("protocol/b")
        self._write_module(
            "protocol/b",
            data=payload,
            files={
                "module.c": (
                    include_line
                    + 'const char raphael_b_marker[] = "raphael-b-marker";\n'
                    + "int raphael_b_probe(void) { return 0; }\n"
                )
            },
        )
        errors = self._errors()
        self.assertTrue(
            any(
                "includes '../../common/a/include/a.h' from module 'common/a' "
                "without declaring it in depends" in err
                for err in errors
            ),
            errors,
        )

        # Declaring the dependency but including a non-exported header still fails.
        payload["depends"] = ["common/a"]
        self._write_module(
            "protocol/b",
            data=payload,
            files={
                "module.c": (
                    '#include "../../common/a/include/internal.h"\n'
                    'const char raphael_b_marker[] = "raphael-b-marker";\n'
                    "int raphael_b_probe(void) { return 0; }\n"
                )
            },
        )
        errors = self._errors()
        self.assertTrue(any("not an exported header of module 'common/a'" in err for err in errors), errors)

        # Unresolved angle include matching an exported basename also requires depends.
        payload["depends"] = []
        self._write_module(
            "protocol/b",
            data=payload,
            files={
                "module.c": (
                    "#include <a.h>\n"
                    'const char raphael_b_marker[] = "raphael-b-marker";\n'
                    "int raphael_b_probe(void) { return 0; }\n"
                )
            },
        )
        errors = self._errors()
        self.assertTrue(any("without declaring it in depends" in err for err in errors), errors)

        payload["depends"] = ["common/a"]
        self._write_module(
            "protocol/b",
            data=payload,
            files={
                "module.c": (
                    "#include <a.h>\n"
                    'const char raphael_b_marker[] = "raphael-b-marker";\n'
                    "int raphael_b_probe(void) { return 0; }\n"
                )
            },
        )
        self.assertEqual(self._errors(), [])

    def test_enabled_profile_requires_dependency_closure(self) -> None:
        self._write_module("common/a")
        self._write_module(
            "protocol/b", data={**self._default_module("protocol/b"), "depends": ["common/a"]}
        )
        self._enable(
            ("daily", ["protocol/b"]),
            ("debug", ["common/a", "protocol/b"]),
            ("recovery", ["common/a", "protocol/b"]),
        )
        errors = self._errors()
        self.assertTrue(
            any(
                "[profiles].daily enables 'protocol/b' but its dependency 'common/a' "
                "is not enabled" in err
                for err in errors
            ),
            errors,
        )

    def test_subsystem_manifest_missing_fails(self) -> None:
        self._write_module("platform/x", data={**self._default_module("platform/x"), "subsystem": "platform"})
        errors = self._errors()
        self.assertTrue(
            any(
                "subsystem manifest not found: kernel/subsystems/platform/manifest.toml" in err
                for err in errors
            ),
            errors,
        )


if __name__ == "__main__":
    unittest.main()
