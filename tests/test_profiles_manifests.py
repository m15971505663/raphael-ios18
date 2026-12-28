"""Host tests for profiles, modules.toml and subsystem manifest validation.

These tests catch duplicate boot-args, diagnostic boot-args leaking into the
daily profile, dependency cycles/unknown dependencies, missing boot-arg
owner/source fields, invalid module references, missing/unknown profiles and
malformed profile/modules/manifest schemas.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOADER = importlib.machinery.SourceFileLoader("raphael_check", str(ROOT / "tools" / "check"))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC is not None
check = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(check)


class ConfigTruthTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self._make_repo()

    def _write(self, rel: str, text: str) -> None:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def _profile_toml(self, name: str, bootargs: tuple[str, ...] = ()) -> str:
        return (
            "schema_version = 1\n"
            f'name = "{name}"\n'
            f'purpose = "fixture {name} profile"\n'
            f"bootargs = {json.dumps(list(bootargs))}\n"
        )

    def _write_profile(self, name: str, bootargs: tuple[str, ...] = ()) -> None:
        self._write(f"boards/profiles/{name}.toml", self._profile_toml(name, bootargs))

    def _manifest_toml(
        self,
        name: str,
        *,
        status: str = "todo",
        depends: tuple[str, ...] = (),
        modules: tuple[str, ...] = (),
        host_tests: tuple[str, ...] = (),
        device_smoke: tuple[str, ...] = (),
        boot_args_block: str = "",
        evidence_block: str = "",
        next_action: str = "fixture next action",
        limits: tuple[str, ...] = (),
        extra: str = "",
    ) -> str:
        lines = [
            "schema_version = 1",
            f'name = "{name}"',
            f'status = "{status}"',
            f'description = "fixture {name} subsystem"',
            f"depends = {json.dumps(list(depends))}",
            f"modules = {json.dumps(list(modules))}",
            f"host_tests = {json.dumps(list(host_tests))}",
            f"device_smoke = {json.dumps(list(device_smoke))}",
            f'next_action = "{next_action}"',
            f"limits = {json.dumps(list(limits))}",
        ]
        if not boot_args_block:
            lines.append("boot_args = []")
        if not evidence_block:
            lines.append("evidence = []")
        if extra:
            lines.append(extra.rstrip("\n"))
        if boot_args_block:
            lines.append(boot_args_block.rstrip("\n"))
        if evidence_block:
            lines.append(evidence_block.rstrip("\n"))
        return "\n".join(lines) + "\n"

    def _write_manifest(self, name: str, **kwargs: object) -> None:
        text = self._manifest_toml(name, **kwargs)  # type: ignore[arg-type]
        self._write(f"kernel/subsystems/{name}/manifest.toml", text)

    def _boot_arg(
        self,
        name: str,
        *,
        kind: str = "daily",
        default: str = "0",
        owner: str | None = "platform",
        source: str | None = "fixture source",
    ) -> str:
        lines = ["[[boot_args]]", f'name = "{name}"', f'kind = "{kind}"']
        if default is not None:
            lines.append(f'default = "{default}"')
        if owner is not None:
            lines.append(f'owner = "{owner}"')
        if source is not None:
            lines.append(f'source = "{source}"')
        return "\n".join(lines)

    def _make_repo(self) -> None:
        hello = self.root / "drivers" / "common" / "hello"
        hello.mkdir(parents=True)
        (hello / "module.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "name": "hello",
                    "subsystem": "core-kernel",
                    "description": "fixture hello module",
                    "sources": ["hello.c"],
                    "include_dirs": [],
                    "depends": [],
                    "exports": [],
                    "tests": [],
                    "link_check": {
                        "symbol": "raphael_hello_probe",
                        "marker": "raphael-hello-fixture",
                    },
                }
            )
            + "\n",
            encoding="utf-8",
        )
        (hello / "hello.c").write_text(
            'const char raphael_hello_marker[] = "raphael-hello-fixture";\n'
            "int raphael_hello_probe(void) { return 0; }\n",
            encoding="utf-8",
        )
        for name in check.PROFILE_NAMES:
            self._write_profile(name)
        self._write(
            "boards/raphael/modules.toml",
            "schema_version = 1\n\n[profiles]\n"
            'daily = ["common/hello"]\n'
            'debug = ["common/hello"]\n'
            'recovery = ["common/hello"]\n',
        )
        deps = {
            "core-kernel": (),
            "platform": ("core-kernel",),
            "cpu": ("platform",),
            "storage": ("platform",),
            "usb": ("platform",),
        }
        for name, depends in deps.items():
            if name == "core-kernel":
                self._write_manifest(name, status="porting", modules=("common/hello",))
            else:
                self._write_manifest(name, depends=depends)

    def _errors(self) -> list[str]:
        return check.validate_config_truth(self.root)

    def test_fixture_is_valid(self) -> None:
        self.assertEqual(self._errors(), [])

    def test_repository_config_truth_is_valid(self) -> None:
        self.assertEqual(check.validate_config_truth(ROOT), [])
        for name in check.PROFILE_NAMES:
            self.assertTrue((ROOT / "boards" / "profiles" / f"{name}.toml").is_file())
        self.assertTrue((ROOT / "boards" / "raphael" / "modules.toml").is_file())
        for name in check.REQUIRED_SUBSYSTEMS:
            self.assertTrue((ROOT / "kernel" / "subsystems" / name / "manifest.toml").is_file())

    def test_profile_schema_and_unknown_profile_fail(self) -> None:
        cases: list[tuple[str, list[str]]] = [
            (
                "schema_version = 2\nname = \"daily\"\npurpose = \"x\"\nbootargs = []\n",
                ["schema_version must be integer 1"],
            ),
            (
                "schema_version = \"1\"\nname = \"daily\"\npurpose = \"x\"\nbootargs = []\n",
                ["schema_version must be integer 1"],
            ),
            (
                "schema_version = 1\nname = \"daily\"\nbootargs = []\n",
                ["purpose must be a non-empty string"],
            ),
            (
                "schema_version = 1\nname = \"debug\"\npurpose = \"x\"\nbootargs = []\n",
                ["name 'debug' must match filename 'daily'"],
            ),
            (
                "schema_version = 1\nname = \"daily\"\npurpose = \"x\"\nbootargs = \"wifi\"\n",
                ["bootargs: must be a list of non-empty strings"],
            ),
            (
                "schema_version = 1\nname = \"daily\"\npurpose = \"x\"\n"
                "bootargs = []\nappend_bootargs = []\n",
                ["unknown field(s): append_bootargs"],
            ),
            (
                "schema_version = 1\nname = \"daily\"\npurpose = \"x\"\n",
                ["missing field 'bootargs'"],
            ),
            (
                "schema_version = 1\nname = \"daily\"\npurpose = \"x\"\nbootargs = [\"\"]\n",
                ["bootargs: must be a list of non-empty strings"],
            ),
        ]
        for text, expected in cases:
            with self.subTest(expected=expected):
                self._write("boards/profiles/daily.toml", text)
                errors = self._errors()
                self.assertTrue(any(expected[0] in err for err in errors), errors)

    def test_unknown_profile_file_and_missing_profile_fail(self) -> None:
        self._write_profile("extra")
        errors = self._errors()
        self.assertTrue(any("unknown profile 'extra'" in err for err in errors), errors)
        (self.root / "boards" / "profiles" / "extra.toml").unlink()
        (self.root / "boards" / "profiles" / "recovery.toml").unlink()
        errors = self._errors()
        self.assertTrue(any("missing profile: boards/profiles/recovery.toml" in err for err in errors), errors)

    def test_bootarg_kind_rules_and_profile_references(self) -> None:
        blocks = "\n\n".join(
            (
                self._boot_arg("wifi", kind="daily"),
                self._boot_arg("wifi_loud", kind="debug-only"),
                self._boot_arg("latency_probe", kind="diagnostic-temp"),
            )
        )
        self._write_manifest("platform", depends=("core-kernel",), boot_args_block=blocks)

        self._write_profile("daily", ("wifi",))
        self._write_profile("debug", ("wifi", "wifi_loud", "latency_probe"))
        self._write_profile("recovery", ("wifi", "wifi_loud"))
        self.assertEqual(self._errors(), [])

        self._write_profile("daily", ("wifi", "wifi_loud"))
        errors = self._errors()
        self.assertTrue(
            any("daily profile cannot reference 'debug-only' boot-arg 'wifi_loud'" in err for err in errors),
            errors,
        )

        self._write_profile("daily", ("latency_probe",))
        errors = self._errors()
        self.assertTrue(
            any("daily profile cannot reference 'diagnostic-temp' boot-arg" in err for err in errors),
            errors,
        )

        self._write_profile("daily", ("wifi_missing",))
        errors = self._errors()
        self.assertTrue(any("unknown boot-arg 'wifi_missing'" in err for err in errors), errors)

        self._write_profile("daily", ("wifi=0",))
        errors = self._errors()
        self.assertTrue(any("unknown boot-arg 'wifi=0'" in err for err in errors), errors)

    def test_daily_profile_rejects_diagnostic_args_and_duplicates(self) -> None:
        self._write_profile("daily", ("wifi_loud=1",))
        errors = self._errors()
        self.assertTrue(any("diagnostic bootarg forbidden in daily profile" in err for err in errors), errors)

        self._write_profile("daily", ("wifi", "wifi"))
        errors = self._errors()
        self.assertTrue(any("duplicate entry 'wifi'" in err for err in errors), errors)

    def test_duplicate_bootargs_fail(self) -> None:
        platform_block = self._boot_arg("shared")
        self._write_manifest("platform", depends=("core-kernel",), boot_args_block=platform_block)
        self._write_manifest("core-kernel", status="porting", boot_args_block=platform_block)
        errors = self._errors()
        self.assertTrue(any("duplicate boot-arg 'shared'" in err for err in errors), errors)

    def test_duplicate_bootarg_within_manifest_fails(self) -> None:
        block = "\n\n".join((self._boot_arg("dup"), self._boot_arg("dup")))
        self._write_manifest("platform", depends=("core-kernel",), boot_args_block=block)
        errors = self._errors()
        self.assertTrue(any("duplicate boot-arg 'dup'" in err for err in errors), errors)

    def test_bootarg_missing_owner_source_and_bad_fields_fail(self) -> None:
        missing_owner = self._boot_arg("no_owner", owner=None)
        self._write_manifest("platform", depends=("core-kernel",), boot_args_block=missing_owner)
        errors = self._errors()
        self.assertTrue(any("owner must be a non-empty string" in err for err in errors), errors)

        missing_source = self._boot_arg("no_source", source=None)
        self._write_manifest("platform", depends=("core-kernel",), boot_args_block=missing_source)
        errors = self._errors()
        self.assertTrue(any("source must be a non-empty string" in err for err in errors), errors)

        bad_kind = self._boot_arg("bad_kind", kind="temporary")
        self._write_manifest("platform", depends=("core-kernel",), boot_args_block=bad_kind)
        errors = self._errors()
        self.assertTrue(any("kind must be one of" in err for err in errors), errors)

        bad_default = (
            "[[boot_args]]\n"
            'name = "bad_default"\n'
            'kind = "daily"\n'
            "default = 0\n"
            'owner = "platform"\n'
            'source = "fixture source"\n'
        )
        self._write_manifest("platform", depends=("core-kernel",), boot_args_block=bad_default)
        errors = self._errors()
        self.assertTrue(any("default must be a string" in err for err in errors), errors)

        bad_name = self._boot_arg("bad=name")
        self._write_manifest("platform", depends=("core-kernel",), boot_args_block=bad_name)
        errors = self._errors()
        self.assertTrue(any("without whitespace or '='" in err for err in errors), errors)

        non_table = self._manifest_toml("platform", depends=("core-kernel",)).replace(
            "boot_args = []", 'boot_args = ["wifi"]'
        )
        self._write("kernel/subsystems/platform/manifest.toml", non_table)
        errors = self._errors()
        self.assertTrue(any("must be a table" in err for err in errors), errors)

    def test_dependency_cycle_and_unknown_dependency_fail(self) -> None:
        self._write_manifest("platform", depends=("core-kernel", "cpu"))
        self._write_manifest("cpu", depends=("platform",))
        errors = self._errors()
        self.assertTrue(any("dependency cycle detected" in err for err in errors), errors)

        self._write_manifest("platform", depends=("platform",))
        self._write_manifest("cpu", depends=("platform",))
        errors = self._errors()
        self.assertTrue(any("dependency cycle detected" in err for err in errors), errors)

        self._write_manifest("platform", depends=("core-kernel",))
        self._write_manifest("cpu", depends=("platform",))
        self._write_manifest("storage", depends=("display",))
        errors = self._errors()
        self.assertTrue(any("depends on unknown subsystem 'display'" in err for err in errors), errors)

    def test_module_reference_must_exist_and_stay_in_tree(self) -> None:
        self._write(
            "boards/raphael/modules.toml",
            "schema_version = 1\n\n[profiles]\n"
            'daily = ["common/missing"]\ndebug = []\nrecovery = []\n',
        )
        errors = self._errors()
        self.assertTrue(any("module not found: 'common/missing'" in err for err in errors), errors)

        self._write(
            "boards/raphael/modules.toml",
            "schema_version = 1\n\n[profiles]\n"
            'daily = ["../common/hello"]\ndebug = []\nrecovery = []\n',
        )
        errors = self._errors()
        self.assertTrue(any("invalid module reference path" in err for err in errors), errors)

        self._write(
            "boards/raphael/modules.toml",
            "schema_version = 1\n\n[profiles]\n"
            'daily = ["/etc/passwd"]\ndebug = []\nrecovery = []\n',
        )
        errors = self._errors()
        self.assertTrue(any("invalid module reference path" in err for err in errors), errors)

        self._write(
            "boards/raphael/modules.toml",
            "schema_version = 1\n\n[profiles]\n"
            'daily = ["common/hello"]\ndebug = []\nrecovery = []\n',
        )
        self._write_manifest("platform", depends=("core-kernel",), modules=("common/missing",))
        errors = self._errors()
        self.assertTrue(any("module not found: 'common/missing'" in err for err in errors), errors)

        self._write_manifest("platform", depends=("core-kernel",), modules=("common/hello",))
        self.assertEqual(self._errors(), [])

    def test_modules_toml_schema_fails(self) -> None:
        self._write("boards/raphael/modules.toml", "schema_version = 2\n[profiles]\n")
        errors = self._errors()
        self.assertTrue(any("schema_version must be integer 1" in err for err in errors), errors)

        self._write("boards/raphael/modules.toml", "schema_version = 1\n")
        errors = self._errors()
        self.assertTrue(any("missing table [profiles]" in err for err in errors), errors)

        self._write(
            "boards/raphael/modules.toml",
            "schema_version = 1\n\n[profiles]\n"
            'daily = ["common/hello"]\ndebug = []\nrecovery = []\nother = []\n',
        )
        errors = self._errors()
        self.assertTrue(any("unknown profile 'other'" in err for err in errors), errors)

        self._write(
            "boards/raphael/modules.toml",
            'schema_version = 1\n\n[profiles]\ndaily = ["common/hello"]\ndebug = []\n',
        )
        errors = self._errors()
        self.assertTrue(any("missing profile 'recovery'" in err for err in errors), errors)

        self._write(
            "boards/raphael/modules.toml",
            'schema_version = 1\n\n[profiles]\n'
            'daily = ["common/hello", "common/hello"]\n'
            'debug = "common/hello"\nrecovery = []\n',
        )
        errors = self._errors()
        self.assertTrue(any("duplicate entry 'common/hello'" in err for err in errors), errors)
        self.assertTrue(any("[profiles].debug: must be a list" in err for err in errors), errors)

        (self.root / "boards" / "raphael" / "modules.toml").unlink()
        errors = self._errors()
        self.assertTrue(any("missing required file: boards/raphael/modules.toml" in err for err in errors), errors)

    def test_manifest_missing_fields_and_bad_types_fail(self) -> None:
        base = self._manifest_toml("platform", depends=("core-kernel",))
        for field in (
            "schema_version",
            "name",
            "status",
            "description",
            "depends",
            "modules",
            "device_smoke",
            "boot_args",
            "evidence",
            "next_action",
            "limits",
        ):
            with self.subTest(field=field):
                lines = [
                    line
                    for line in base.splitlines()
                    if not line.startswith(f"{field} ")
                ]
                self._write("kernel/subsystems/platform/manifest.toml", "\n".join(lines) + "\n")
                errors = self._errors()
                self.assertTrue(any(f"missing field '{field}'" in err for err in errors), errors)

        no_tests = base.replace("host_tests = []\n", "")
        self._write("kernel/subsystems/platform/manifest.toml", no_tests)
        errors = self._errors()
        self.assertTrue(any("missing host_tests (or protocol_tests)" in err for err in errors), errors)

        protocol_tests = base.replace("host_tests = []", "protocol_tests = []")
        self._write("kernel/subsystems/platform/manifest.toml", protocol_tests)
        self.assertEqual(self._errors(), [])

        bad_status = base.replace('status = "todo"', 'status = "wip"')
        self._write("kernel/subsystems/platform/manifest.toml", bad_status)
        errors = self._errors()
        self.assertTrue(any("status must be one of" in err for err in errors), errors)

        bad_version = base.replace("schema_version = 1", 'schema_version = "1"')
        self._write("kernel/subsystems/platform/manifest.toml", bad_version)
        errors = self._errors()
        self.assertTrue(any("schema_version must be integer 1" in err for err in errors), errors)

        wrong_name = base.replace('name = "platform"', 'name = "cpu"')
        self._write("kernel/subsystems/platform/manifest.toml", wrong_name)
        errors = self._errors()
        self.assertTrue(any("must match directory 'platform'" in err for err in errors), errors)

        wrong_types = base.replace(
            'description = "fixture platform subsystem"', "description = 5"
        ).replace("depends = [\"core-kernel\"]", 'depends = "core-kernel"').replace(
            "device_smoke = []", 'device_smoke = "smoke"'
        ).replace("limits = []", 'limits = "none"')
        self._write("kernel/subsystems/platform/manifest.toml", wrong_types)
        errors = self._errors()
        self.assertTrue(any("description must be a non-empty string" in err for err in errors), errors)
        self.assertTrue(any("depends: must be a list of non-empty strings" in err for err in errors), errors)
        self.assertTrue(any("device_smoke: must be a list of non-empty strings" in err for err in errors), errors)
        self.assertTrue(any("limits: must be a list of non-empty strings" in err for err in errors), errors)

        unknown_field = base + 'unexpected = "x"\n'
        self._write("kernel/subsystems/platform/manifest.toml", unknown_field)
        errors = self._errors()
        self.assertTrue(any("unknown field(s): unexpected" in err for err in errors), errors)

    def test_manifest_evidence_validation(self) -> None:
        bad_evidence = (
            "[[evidence]]\n"
            'date = "2026/12/28"\n'
            'kind = ""\n'
            'ref = ""\n'
        )
        base = self._manifest_toml("platform", depends=("core-kernel",), evidence_block=bad_evidence)
        self._write("kernel/subsystems/platform/manifest.toml", base)
        errors = self._errors()
        self.assertTrue(any("date must be a YYYY-MM-DD string" in err for err in errors), errors)
        self.assertTrue(any("kind must be a non-empty string" in err for err in errors), errors)
        self.assertTrue(any("ref must be a non-empty string" in err for err in errors), errors)

        bad_date = (
            "[[evidence]]\n"
            'date = "2026-13-40"\n'
            'kind = "ci"\n'
            'ref = "docs/STATUS.md"\n'
        )
        self._write(
            "kernel/subsystems/platform/manifest.toml",
            self._manifest_toml("platform", depends=("core-kernel",), evidence_block=bad_date),
        )
        errors = self._errors()
        self.assertTrue(any("invalid date '2026-13-40'" in err for err in errors), errors)

        good_evidence = (
            "[[evidence]]\n"
            'date = "2026-12-28"\n'
            'kind = "ci"\n'
            'ref = "docs/STATUS.md"\n'
        )
        self._write(
            "kernel/subsystems/platform/manifest.toml",
            self._manifest_toml("platform", depends=("core-kernel",), evidence_block=good_evidence),
        )
        self.assertEqual(self._errors(), [])

    def test_missing_required_subsystem_manifest_fails(self) -> None:
        (self.root / "kernel" / "subsystems" / "cpu" / "manifest.toml").unlink()
        errors = self._errors()
        self.assertTrue(
            any("missing subsystem manifest: kernel/subsystems/cpu/manifest.toml" in err for err in errors),
            errors,
        )

    def test_bad_module_definition_fails_config_truth(self) -> None:
        module_json = self.root / "drivers" / "common" / "hello" / "module.json"
        data = json.loads(module_json.read_text(encoding="utf-8"))
        data["sources"] = ["missing.c"]
        module_json.write_text(json.dumps(data), encoding="utf-8")
        errors = self._errors()
        self.assertTrue(
            any(
                "drivers/common/hello/module.json: sources[0]: missing file 'missing.c'" in err
                for err in errors
            ),
            errors,
        )

    def test_invalid_toml_config_files_fail(self) -> None:
        self._write("boards/profiles/daily.toml", "not = [valid")
        self._write("boards/raphael/modules.toml", "not = [valid")
        self._write("kernel/subsystems/platform/manifest.toml", "not = [valid")
        errors = self._errors()
        self.assertTrue(any("invalid TOML boards/profiles/daily.toml" in err for err in errors), errors)
        self.assertTrue(any("invalid TOML boards/raphael/modules.toml" in err for err in errors), errors)
        self.assertTrue(
            any("invalid TOML kernel/subsystems/platform/manifest.toml" in err for err in errors),
            errors,
        )


if __name__ == "__main__":
    unittest.main()
