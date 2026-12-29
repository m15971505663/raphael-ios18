"""Host tests for T-M2-11 userland base tools (fbsopen/sbswake/sweettouch/sweetreboot/sweetdhcp).

These tests catch:
  - missing/broken target manifest, source/header/README/entitlements files,
    SPDX omissions, prebuilt binaries, private paths or Apple SDK headers;
  - wrong/missing entitlements keys, values or tool-to-entitlements wiring;
  - broken workflow tool build/verify/determinism/artifact steps;
  - C core regressions in argument validation, coordinate/event plan encoding,
    reboot mode mapping, MIB/plist/DHCP wire codecs (direct C suite plus
    per-tool source mutations that must fail);
  - a build framework that cannot accept/sign/verify the real five targets
    (fake toolchain fixture) or that fails to reject tampered output.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FRAMEWORK_REL = "userland/build_framework.py"
RUN_TESTS_REL = "userland/tools/tests/run_tests.sh"
WORKFLOW_REL = ".github/workflows/userland.yml"

TOOL_SPECS = {
    "fbsopen": {
        "output": "bin/fbsopen",
        "entitlements": "userland/tools/entitlements/fbsopen.plist",
        "sources": [
            "userland/tools/common/src/raphael_tool_util.c",
            "userland/tools/fbsopen/src/fbsopen_core.c",
            "userland/tools/fbsopen/src/fbsopen_main.c",
        ],
        "include_dirs": [
            "userland/tools/common/include",
            "userland/tools/fbsopen/include",
        ],
        "readme": "userland/tools/fbsopen/README.md",
        "entitlements_keys": {
            "com.apple.frontboard.launchapplications",
            "com.apple.private.security.no-sandbox",
            "platform-application",
        },
        "glue_symbols": (
            "FBSOpenApplicationOptionKeyUnlockDevice",
            "FBSOpenApplicationOptionKeyPromptUnlockDevice",
            "optionsWithDictionary:",
            "serviceWithDefaultShellEndpoint",
            "openApplication:withOptions:completion:",
        ),
    },
    "sbswake": {
        "output": "bin/sbswake",
        "entitlements": "userland/tools/entitlements/sbswake.plist",
        "sources": [
            "userland/tools/common/src/raphael_tool_util.c",
            "userland/tools/sbswake/src/sbswake_core.c",
            "userland/tools/sbswake/src/sbswake_main.c",
        ],
        "include_dirs": [
            "userland/tools/common/include",
            "userland/tools/sbswake/include",
        ],
        "readme": "userland/tools/sbswake/README.md",
        "entitlements_keys": {
            "com.apple.private.security.no-sandbox",
            "platform-application",
        },
        "glue_symbols": ("SBSGetScreenLockStatus", "SBSUndimScreen"),
    },
    "sweettouch": {
        "output": "bin/sweettouch",
        "entitlements": "userland/tools/entitlements/sweettouch.plist",
        "sources": [
            "userland/tools/common/src/raphael_tool_util.c",
            "userland/tools/sweettouch/src/sweettouch_core.c",
            "userland/tools/sweettouch/src/sweettouch_main.c",
        ],
        "include_dirs": [
            "userland/tools/common/include",
            "userland/tools/sweettouch/include",
        ],
        "readme": "userland/tools/sweettouch/README.md",
        "entitlements_keys": {
            "com.apple.private.security.no-sandbox",
            "platform-application",
        },
        "glue_symbols": (
            "IOHIDEventSystemClientCreate",
            "IOHIDEventSystemClientDispatchEvent",
            "IOHIDEventCreateDigitizerEvent",
            "IOHIDEventCreateDigitizerFingerEvent",
        ),
    },
    "sweetreboot": {
        "output": "bin/sweetreboot",
        "entitlements": "userland/tools/entitlements/sweetreboot.plist",
        "sources": [
            "userland/tools/sweetreboot/src/sweetreboot_core.c",
            "userland/tools/sweetreboot/src/sweetreboot_main.c",
        ],
        "include_dirs": [
            "userland/tools/sweetreboot/include",
        ],
        "readme": "userland/tools/sweetreboot/README.md",
        "entitlements_keys": {
            "com.apple.private.security.no-sandbox",
            "platform-application",
        },
        "glue_symbols": ("kern.sweet_reboot_mode",),
    },
    "sweetdhcp": {
        "output": "bin/sweetdhcp",
        "entitlements": "userland/tools/entitlements/sweetdhcp.plist",
        "sources": [
            "userland/tools/sweetdhcp/src/sweetdhcp_core.c",
            "userland/tools/sweetdhcp/src/sweetdhcp_main.c",
        ],
        "include_dirs": [
            "userland/tools/sweetdhcp/include",
        ],
        "readme": "userland/tools/sweetdhcp/README.md",
        "entitlements_keys": {
            "com.apple.private.security.no-sandbox",
            "platform-application",
        },
        "glue_symbols": (
            "com.apple.network.IPConfiguration",
            "bootstrap_look_up",
            "mach_msg",
        ),
    },
}

PRIVATE_PATTERNS = (
    ("private input path", re.compile(r"(?:^|/)inputs/")),
    ("private lock file", re.compile(r"(?:device|firmware)\.lock\.toml")),
    ("home path", re.compile(r"(?:/home/|/Users/|~[/\\]\.ssh)")),
    ("real MAC", re.compile(r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:])")),
    ("private key block", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
)

FORBIDDEN_SDK_INCLUDE = re.compile(
    r'#\s*include\s*[<"](?:CoreFoundation|Foundation|FrontBoardServices|SpringBoardServices|IOKit|IOSurface|objc|mach)/'
)


def _load_framework(root: Path = ROOT):
    spec = importlib.util.spec_from_file_location(
        f"raphael_userland_tools_fw_{abs(hash(str(root)))}", root / FRAMEWORK_REL
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def validate_targets_manifest(root: Path) -> list[str]:
    """Validate the real tools target manifest through the build framework."""
    errors: list[str] = []
    framework = _load_framework(root)
    manifest = root / "userland" / "targets.toml"
    targets, manifest_errors = framework.load_manifest(root, manifest)
    errors.extend(f"target manifest: {err}" for err in manifest_errors)
    if targets is None:
        return errors
    names = [target["name"] for target in targets]
    missing = sorted(set(TOOL_SPECS) - set(names))
    if missing:
        errors.append(f"missing base tool targets: {missing}")
        return errors
    by_name = {target["name"]: target for target in targets}
    for name, spec in TOOL_SPECS.items():
        target = by_name[name]
        if target["kind"] != "executable":
            errors.append(f"{name}: kind must be executable")
        if target["output"] != spec["output"]:
            errors.append(f"{name}: output mismatch {target['output']!r}")
        if target["install_name"] is not None:
            errors.append(f"{name}: executable must not set install_name")
        if target["entitlements_rel"] != spec["entitlements"]:
            errors.append(f"{name}: entitlements mismatch {target['entitlements_rel']!r}")
        got_sources = [rel for rel, _abs in target["sources"]]
        if got_sources != spec["sources"]:
            errors.append(f"{name}: sources mismatch {got_sources}")
        if target["include_dirs"] != spec["include_dirs"]:
            errors.append(f"{name}: include_dirs mismatch {target['include_dirs']}")
    return errors


def validate_entitlements(root: Path) -> list[str]:
    errors: list[str] = []
    for name, spec in TOOL_SPECS.items():
        path = root / spec["entitlements"]
        if not path.is_file():
            errors.append(f"{name}: missing entitlements {spec['entitlements']}")
            continue
        try:
            obj = plistlib.loads(path.read_bytes())
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{name}: invalid entitlements plist: {exc}")
            continue
        if not isinstance(obj, dict):
            errors.append(f"{name}: entitlements root must be dict")
            continue
        if set(obj) != spec["entitlements_keys"]:
            errors.append(
                f"{name}: entitlements keys {sorted(obj)} != {sorted(spec['entitlements_keys'])}"
            )
        if any(value is not True for value in obj.values()):
            errors.append(f"{name}: all entitlements values must be true")
    return errors


def validate_tool_sources(root: Path) -> list[str]:
    errors: list[str] = []
    tools_dir = root / "userland" / "tools"
    if not tools_dir.is_dir():
        return ["missing userland/tools"]
    allowed_suffixes = {".c", ".h", ".md", ".sh", ".plist"}
    for path in sorted(tools_dir.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(root).as_posix()
        if path.suffix not in allowed_suffixes:
            errors.append(f"unexpected file type in userland/tools: {rel}")
            continue
        text = path.read_text(encoding="utf-8")
        for label, pattern in PRIVATE_PATTERNS:
            if pattern.search(text):
                errors.append(f"{rel}: {label}")
        if path.suffix in {".c", ".h"}:
            if not text.startswith("/* SPDX-License-Identifier: BSD-2-Clause-Patent */"):
                errors.append(f"{rel}: missing SPDX header")
            if FORBIDDEN_SDK_INCLUDE.search(text):
                errors.append(f"{rel}: Apple SDK/framework header include is forbidden")
            code_only = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
            code_only = re.sub(r"//[^\n]*", "", code_only)
            if re.search(r"\b(?:system|popen)\s*\(", code_only):
                errors.append(f"{rel}: shell execution is forbidden")
        if path.suffix == ".sh" and "SPDX-License-Identifier: BSD-2-Clause-Patent" not in text:
            errors.append(f"{rel}: missing SPDX header")
    for name, spec in TOOL_SPECS.items():
        for rel in (*spec["sources"], spec["readme"], spec["entitlements"]):
            if not (root / rel).is_file():
                errors.append(f"{name}: missing {rel}")
        readme = root / spec["readme"]
        if readme.is_file():
            text = readme.read_text(encoding="utf-8")
            if "Evidence" not in text and "evidence" not in text:
                errors.append(f"{name}: README missing evidence references")
            if "Exit codes" not in text:
                errors.append(f"{name}: README missing exit codes")
        main_rel = next((rel for rel in spec["sources"] if rel.endswith("_main.c")), None)
        if main_rel is None:
            errors.append(f"{name}: missing main source")
            continue
        combined_text = (root / main_rel).read_text(encoding="utf-8")
        include_dir = root / "userland" / "tools" / name / "include"
        if include_dir.is_dir():
            for header in sorted(include_dir.glob("*.h")):
                combined_text += "\n" + header.read_text(encoding="utf-8")
        for symbol in spec["glue_symbols"]:
            if symbol not in combined_text:
                errors.append(f"{name}: glue missing symbol {symbol!r}")
    tools_readme = tools_dir / "README.md"
    if not tools_readme.is_file():
        errors.append("missing userland/tools/README.md")
    else:
        text = tools_readme.read_text(encoding="utf-8")
        for name in TOOL_SPECS:
            if f"`{name}" not in text:
                errors.append(f"userland/tools/README.md missing {name} contract")
    return errors


def validate_workflow_text(text: str) -> list[str]:
    errors: list[str] = []

    def require(pattern: str, label: str) -> None:
        if not re.search(pattern, text, re.MULTILINE):
            errors.append(f"workflow missing {label}")

    require(r"tests/test_userland_tools\.py -v", "userland tools host test step")
    matches = re.findall(r"--manifest\s+userland/targets\.toml", text)
    if len(matches) < 2:
        errors.append("workflow must build userland/targets.toml twice")
    require(r"--verify artifacts/userland-tools-ci/run1", "tools run1 verify")
    require(r"--verify artifacts/userland-tools-ci/run2", "tools run2 verify")
    require(r"diff -r artifacts/userland-tools-ci/run1 artifacts/userland-tools-ci/run2",
        "tools determinism diff")
    require(r"name:\s*userland-tools\s*$", "userland-tools artifact")
    for name in TOOL_SPECS:
        require(re.escape(f"artifacts/userland-tools-ci/run1/bin/{name}"),
            f"{name} artifact path")
    for label, pattern in (
        ("hardcoded macOS home", r"/Users/"),
        ("hardcoded Linux home", r"/home/"),
        ("sudo usage", r"\bsudo\b"),
        ("git staging", r"git add"),
        ("git push", r"git push"),
        ("secret reference", r"secrets\."),
        ("SDK root override", r"--sdk-root"),
    ):
        if re.search(pattern, text):
            errors.append(f"workflow forbidden {label}")
    runners = re.findall(r"^\s*runs-on:\s*(\S+)\s*$", text, re.MULTILINE)
    if not runners or any(runner != "macos-15-intel" for runner in runners):
        errors.append("workflow runner must be macos-15-intel only")
    return errors


def _run_c_tests(tools_root: Path, out_dir: Path) -> tuple[int, str, str]:
    cp = subprocess.run(
        ["bash", str(tools_root / "tests" / "run_tests.sh"), str(out_dir)],
        capture_output=True,
        text=True,
        env=dict(os.environ),
    )
    return cp.returncode, cp.stdout, cp.stderr


class UserlandToolsTest(unittest.TestCase):
    def test_portable_tool_core_tests_pass(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rc, out, err = _run_c_tests(ROOT / "userland" / "tools", Path(tmp))
            self.assertEqual(rc, 0, msg=f"stdout={out}\nstderr={err}")
            self.assertIn("tools_host: PASS", out)
            match = re.search(r"tools_host: PASS \((\d+) checks\)", out)
            self.assertIsNotNone(match)
            self.assertGreaterEqual(int(match.group(1)), 150)

    def test_target_manifest_entitlements_and_sources(self) -> None:
        self.assertEqual(validate_targets_manifest(ROOT), [])
        self.assertEqual(validate_entitlements(ROOT), [])
        self.assertEqual(validate_tool_sources(ROOT), [])

    def test_manifest_and_entitlements_mutations_fail(self) -> None:
        framework = _load_framework(ROOT)
        manifest_text = (ROOT / "userland" / "targets.toml").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copytree(ROOT / "pins", root / "pins")
            shutil.copytree(ROOT / "userland" / "tools", root / "userland" / "tools")
            shutil.copytree(ROOT / "userland" / "safari", root / "userland" / "safari")
            shutil.copy2(ROOT / "userland" / "targets.toml", root / "userland" / "targets.toml")
            mutations = (
                ('"userland/tools/fbsopen/src/fbsopen_main.c"',
                 '"userland/tools/fbsopen/src/missing.c"', "missing source file"),
                ('entitlements = "userland/tools/entitlements/fbsopen.plist"',
                 'entitlements = "inputs/fbsopen.plist"', "private entitlements path"),
                ('output = "bin/sbswake"', 'output = "bin/fbsopen"', "duplicate output path"),
                ('entitlements = "userland/tools/entitlements/sweettouch.plist"',
                 'entitlements = "userland/tools/entitlements/missing.plist"', "missing entitlements file"),
            )
            for old, new, label in mutations:
                with self.subTest(label=label):
                    mutated = manifest_text.replace(old, new, 1)
                    self.assertNotEqual(mutated, manifest_text, msg=f"anchor missing: {label}")
                    (root / "userland" / "targets.toml").write_text(mutated, encoding="utf-8")
                    targets, errors = framework.load_manifest(
                        root, root / "userland" / "targets.toml"
                    )
                    self.assertTrue(errors, msg=f"{label}: expected manifest rejection")
                    self.assertIsNone(targets)

            # Entitlement plist mutations must be rejected by validation logic.
            ent_path = root / "userland" / "tools" / "entitlements" / "sweetdhcp.plist"
            good = plistlib.loads(ent_path.read_bytes())
            bad_cases = (
                {"platform-application": False},
                {"platform-application": "true"},
                {"platform-application": True, "com.apple.extra": True},
                {"com.apple.private.security.no-sandbox": True},
            )
            for bad in bad_cases:
                with self.subTest(entitlements=bad):
                    mutated_ent = root / "userland" / "tools" / "entitlements" / "sweetdhcp.plist"
                    mutated_ent.write_bytes(plistlib.dumps(bad))
                    errors = validate_entitlements(root)
                    self.assertTrue(any("sweetdhcp" in err for err in errors), msg=errors)
            ent_path.write_bytes(plistlib.dumps(good))
            self.assertEqual(validate_entitlements(root), [])

    def test_source_mutations_make_c_tests_fail(self) -> None:
        mutations = (
            (
                "fbsopen/src/fbsopen_core.c",
                "return saw_dot && label_has_char;",
                "return label_has_char && (saw_dot || true);",
                "fbsopen accepts non-reverse-DNS bundle id",
            ),
            (
                "sbswake/src/sbswake_core.c",
                'if (argc == 2 && argv[1] != NULL && strcmp(argv[1], "u") == 0) {',
                "if (argc == 2 && argv[1] != NULL) {",
                "sbswake accepts arbitrary argument as undim",
            ),
            (
                "sweettouch/src/sweettouch_core.c",
                "if (x > SWEETTOUCH_LOGICAL_WIDTH || y > SWEETTOUCH_LOGICAL_HEIGHT) {",
                "if (0) {",
                "sweettouch accepts out-of-range tap coordinates",
            ),
            (
                "sweetreboot/src/sweetreboot_core.c",
                '} else if (strcmp(value, "bootloader") == 0 || strcmp(value, "fastboot") == 0) {',
                '} else if (strcmp(value, "bootloader") == 0) {',
                "sweetreboot drops documented fastboot alias",
            ),
            (
                "sweetdhcp/src/sweetdhcp_core.c",
                "store_le32(&request[20], SWEETDHCP_MIB_SET_SERVICE);",
                "store_le32(&request[20], 20010u);",
                "sweetdhcp sends wrong IPConfiguration routine id",
            ),
            (
                "sweetdhcp/src/sweetdhcp_core.c",
                "if (name[0] == '-' || name[0] == '.') {",
                "if (0) {",
                "sweetdhcp accepts option-like interface name",
            ),
        )
        for rel_src, old, new, defect in mutations:
            with self.subTest(defect=defect), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                shutil.copytree(ROOT / "userland" / "tools", root / "userland" / "tools")
                src_path = root / "userland" / "tools" / rel_src
                text = src_path.read_text(encoding="utf-8")
                self.assertIn(old, text, msg=f"mutation anchor missing for {defect}")
                src_path.write_text(text.replace(old, new, 1), encoding="utf-8")
                rc, out, err = _run_c_tests(
                    root / "userland" / "tools", root / "out"
                )
                self.assertNotEqual(rc, 0, msg=f"{defect}: C tests unexpectedly passed")
                self.assertIn("FAIL", out, msg=f"{defect}: no FAIL diagnostic:\n{out}\n{err}")

    def test_workflow_tool_steps_and_mutations(self) -> None:
        workflow = ROOT / WORKFLOW_REL
        self.assertTrue(workflow.is_file())
        text = workflow.read_text(encoding="utf-8")
        self.assertEqual(validate_workflow_text(text), [])
        mutations = (
            ("--manifest userland/targets.toml", "--manifest userland/examples/targets.toml",
             "userland/targets.toml"),
            ("diff -r artifacts/userland-tools-ci/run1 artifacts/userland-tools-ci/run2",
             "true", "tools determinism diff"),
            ("--verify artifacts/userland-tools-ci/run1", "true", "tools run1 verify"),
            ("name: userland-tools", "name: other-tools", "userland-tools artifact"),
            ("tests/test_userland_tools.py -v", "tests/test_pins.py -v",
             "userland tools host test step"),
        )
        for old, new, needle in mutations:
            with self.subTest(needle=needle):
                self.assertIn(old, text, msg=f"workflow anchor missing: {old}")
                mutated = text.replace(old, new, 1)
                errors = validate_workflow_text(mutated)
                self.assertTrue(
                    any(needle in err for err in errors),
                    msg=f"{needle} not detected: {errors}",
                )

    def test_fake_toolchain_builds_real_targets_and_verifies(self) -> None:
        tc_spec = importlib.util.spec_from_file_location(
            "raphael_tools_fake_toolchain", ROOT / "tests" / "test_userland_toolchain.py"
        )
        tc_module = importlib.util.module_from_spec(tc_spec)
        assert tc_spec.loader is not None
        tc_spec.loader.exec_module(tc_module)
        fixture = tc_module.FakeFixture()
        self.addCleanup(fixture.cleanup)
        tools_dst = fixture.root / "userland" / "tools"
        shutil.copytree(ROOT / "userland" / "tools", tools_dst, dirs_exist_ok=True)
        shutil.copytree(
            ROOT / "userland" / "safari",
            fixture.root / "userland" / "safari",
            dirs_exist_ok=True,
        )
        shutil.copy2(ROOT / "userland" / "targets.toml", fixture.root / "userland" / "targets.toml")
        manifest = fixture.root / "userland" / "targets.toml"
        out1 = fixture.root / "artifacts" / "userland-tools-run1"
        out2 = fixture.root / "artifacts" / "userland-tools-run2"
        for out in (out1, out2):
            rc, stdout, stderr = fixture.run_framework(
                "build",
                "--root", str(fixture.root),
                "--manifest", str(manifest),
                "--output", str(out),
            )
            self.assertEqual(rc, 0, msg=f"build failed: {stdout}\n{stderr}")
        framework = _load_framework(fixture.root)
        for out in (out1, out2):
            result = framework.verify_userland_output(fixture.root, out)
            self.assertTrue(result["ok"])
            names = [item["name"] for item in result["targets"]]
            self.assertTrue(set(TOOL_SPECS).issubset(names), msg=names)
            manifest_obj = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
            by_name = {t["name"]: t for t in manifest_obj["targets"]}
            for name, spec in TOOL_SPECS.items():
                self.assertEqual(by_name[name]["output"], spec["output"])
                self.assertIsNotNone(by_name[name]["entitlements"])
                expected_ent_sha = hashlib.sha256(
                    (fixture.root / spec["entitlements"]).read_bytes()
                ).hexdigest()
                self.assertEqual(by_name[name]["entitlements"]["sha256"], expected_ent_sha)
                self.assertEqual(
                    by_name[name]["signature"]["code_signature"]["code_directory_flags"] & 2,
                    2,
                )
                self.assertTrue(by_name[name]["signature"]["code_signature"]["adhoc"])
        for rel in [spec["output"] for spec in TOOL_SPECS.values()] + ["manifest.json"]:
            self.assertEqual(
                (out1 / rel).read_bytes(), (out2 / rel).read_bytes(),
                msg=f"non-deterministic fake build output: {rel}",
            )
        # Tampering with a signed artifact must break independent verification.
        target = out1 / "bin" / "sweetdhcp"
        data = bytearray(target.read_bytes())
        data[-1] ^= 0xFF
        target.write_bytes(bytes(data))
        with self.assertRaises(framework.UserlandBuildError):
            framework.verify_userland_output(fixture.root, out1)


if __name__ == "__main__":
    unittest.main()
