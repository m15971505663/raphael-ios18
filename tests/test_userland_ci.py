"""Host tests for T-M2-19 plan B macOS CI userland build environment.

These tests catch:
  - a missing/misconfigured .github/workflows/userland.yml (wrong runner,
    missing trigger paths/dispatch/concurrency, missing pinned ldid download
    verification, missing --xcode-sdk/--verify/determinism checks, missing
    artifact upload, or hardcoded private paths/forbidden operations);
  - broken or missing synthetic example sources/manifest/entitlements/SPDX;
  - drift in the macOS ldid asset pin or the plan B pin/documentation markers.
"""
from __future__ import annotations

import importlib.util
import re
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW_REL = ".github/workflows/userland.yml"
MACOS_LDID_SHA256 = "d15baf446b7908b202210f3d852e8ba794c6fba4d7f83fe55f9db89b2a2ff9f6"
MACOS_LDID_SIZE = 3234544


def validate_workflow_text(text: str) -> list[str]:
    """Static policy checks for the userland workflow (no YAML dependency)."""
    errors: list[str] = []

    def require(pattern: str, label: str) -> None:
        if not re.search(pattern, text, re.MULTILINE):
            errors.append(f"workflow missing {label}")

    require(r"^name:\s*userland\s*$", "workflow name")
    require(r"^\s+runs-on:\s*macos-15-intel\s*$", "macos-15-intel runner")
    require(r"^\s+workflow_dispatch:\s*$", "workflow_dispatch trigger")
    require(r"^concurrency:\s*$", "concurrency block")
    require(r"^\s+cancel-in-progress:\s*true\s*$", "cancel-in-progress")
    require(r"uses:\s*actions/checkout@v4", "checkout action")
    require(r"uses:\s*actions/upload-artifact@v4", "upload-artifact action")
    require(r"^\s+name:\s*userland-examples\s*$", "userland-examples artifact")
    for trigger_path in (
        '"userland/**"',
        '"tools/build"',
        '"pins/tooling.toml"',
        '"pins/gpu-userland.toml"',
        '"tests/test_userland_*.py"',
        '"tests/test_pins.py"',
        '".github/workflows/userland.yml"',
    ):
        if trigger_path not in text:
            errors.append(f"workflow missing trigger path {trigger_path}")
    for marker, label in (
        ("--xcode-sdk", "xcode SDK mode flag"),
        ("userland/examples/targets.toml", "example manifest"),
        ("inputs/userland/toolchain/ldid_macosx_x86_64", "pinned ldid path"),
        ('["macosx_x86_64"]', "ldid macOS pin lookup"),
        ('["release_url"]', "ldid pin release URL extraction"),
        ('["sha256"]', "ldid pin sha256 extraction"),
        ('["size"]', "ldid pin size extraction"),
        ("assert len(data) == size", "ldid size verification"),
        ("assert hashlib.sha256(data).hexdigest() == sha", "ldid sha256 verification"),
        ("chmod 0755", "ldid executable bit"),
        ("--verify artifacts/userland-ci/run1", "run1 verification"),
        ("--verify artifacts/userland-ci/run2", "run2 verification"),
        ("diff -r artifacts/userland-ci/run1 artifacts/userland-ci/run2", "determinism diff"),
        ("bin/hello-example", "example executable artifact"),
        ("lib/libexample.dylib", "example dylib artifact"),
        ("manifest.json", "manifest artifact"),
        ("python3 -m unittest tests/test_userland_toolchain.py tests/test_userland_ci.py tests/test_pins.py -v", "userland host tests"),
        ("xcrun --sdk iphoneos --show-sdk-path", "iPhoneOS SDK discovery check"),
    ):
        if marker not in text:
            errors.append(f"workflow missing {label}")
    for forbidden, label in (
        (r"/Users/", "hardcoded macOS user path"),
        (r"/home/", "hardcoded Linux home path"),
        (r"~/", "home-relative private path"),
        (r"https://github\.com/ProcursusTeam/ldid", "hardcoded ldid URL instead of pin"),
        (r"\bsudo\b", "sudo usage"),
        (r"git add", "staging build artifacts"),
        (r"git push", "pushing from workflow"),
        (r"--insecure", "insecure TLS flag"),
        (r"curl\b[^\n]*\s-k\b", "curl TLS disable"),
        (r"secrets\.", "secret reference in public workflow"),
    ):
        if re.search(forbidden, text):
            errors.append(f"workflow forbidden {label}")
    runners = re.findall(r"^\s*runs-on:\s*(\S+)\s*$", text, re.MULTILINE)
    if not runners or any(runner != "macos-15-intel" for runner in runners):
        errors.append("workflow runner must be macos-15-intel only")
    return errors


class UserlandCiTest(unittest.TestCase):
    def test_repository_workflow_is_valid_and_mutations_fail(self) -> None:
        path = ROOT / WORKFLOW_REL
        self.assertTrue(path.is_file(), msg=f"missing {WORKFLOW_REL}")
        text = path.read_text(encoding="utf-8")
        self.assertEqual(validate_workflow_text(text), [])

        mutations = (
            (r"runs-on: macos-15-intel", "runs-on: ubuntu-24.04", "macos-15-intel runner"),
            (r"workflow_dispatch:", "# workflow_dispatch removed", "workflow_dispatch trigger"),
            (r'"tools/build"', '"other"', "trigger path"),
            (r"assert hashlib\.sha256\(data\)\.hexdigest\(\) == sha", "pass", "sha256 verification"),
            (r"assert len\(data\) == size", "pass", "size verification"),
            (r"--xcode-sdk", "--sdk-root /Users/example/sdk", "xcode SDK mode flag"),
            (r"--verify artifacts/userland-ci/run1", "true", "run1 verification"),
            (r"diff -r artifacts/userland-ci/run1 artifacts/userland-ci/run2", "true", "determinism diff"),
            (r"uses: actions/upload-artifact@v4", "uses: actions/github-script@v7", "upload-artifact action"),
            (r'name: userland-examples', 'name: other-artifact', "userland-examples artifact"),
            (r"chmod 0755 \"\$LDID_PATH\"", "chmod 0755 \"$LDID_PATH\"\nsudo true", "sudo usage"),
            (r"actions/checkout@v4", "actions/checkout@v4\n          git add artifacts", "staging build artifacts"),
        )
        for pattern, replacement, needle in mutations:
            with self.subTest(needle=needle, replacement=replacement[:40]):
                count = 0 if pattern == r"--xcode-sdk" else 1
                mutated = re.sub(pattern, replacement, text, count=count)
                if needle == "xcode SDK mode flag" and "/Users/" in replacement:
                    pass
                self.assertNotEqual(mutated, text, msg=f"mutation anchor missing: {pattern}")
                errors = validate_workflow_text(mutated)
                self.assertTrue(any(needle in e for e in errors), msg=f"{needle}: {errors}")

    def test_examples_sources_manifest_and_entitlements(self) -> None:
        examples = ROOT / "userland" / "examples"
        required = (
            examples / "hello.c",
            examples / "libexample.c",
            examples / "include" / "example.h",
            examples / "hello.entitlements.plist",
            examples / "targets.toml",
            examples / "README.md",
        )
        for path in required:
            self.assertTrue(path.is_file(), msg=f"missing {path.relative_to(ROOT)}")
        for rel in (
            "userland/examples/hello.c",
            "userland/examples/libexample.c",
            "userland/examples/include/example.h",
        ):
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertIn("SPDX-License-Identifier: BSD-2-Clause-Patent", text, msg=rel)
        for path in examples.rglob("*"):
            if path.is_file():
                self.assertNotIn(
                    path.suffix,
                    {".o", ".a", ".dylib", ".so", ".bin", ".macho"},
                    msg=f"prebuilt binary in examples: {path}",
                )

        spec = importlib.util.spec_from_file_location(
            "raphael_userland_framework_ci", ROOT / "userland" / "build_framework.py"
        )
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        targets, errors = module.load_manifest(ROOT, examples / "targets.toml")
        self.assertEqual(errors, [])
        assert targets is not None
        self.assertEqual([t["name"] for t in targets], ["example-dylib", "hello-example"])
        by_name = {t["name"]: t for t in targets}
        self.assertEqual(by_name["hello-example"]["kind"], "executable")
        self.assertEqual(by_name["hello-example"]["output"], "bin/hello-example")
        self.assertEqual(
            by_name["hello-example"]["entitlements_rel"],
            "userland/examples/hello.entitlements.plist",
        )
        self.assertEqual(by_name["example-dylib"]["kind"], "dylib")
        self.assertEqual(by_name["example-dylib"]["output"], "lib/libexample.dylib")
        self.assertEqual(by_name["example-dylib"]["install_name"], "@rpath/libexample.dylib")
        self.assertEqual(by_name["example-dylib"]["include_dirs"], ["userland/examples/include"])

    def test_macos_ldid_pin_and_plan_b_documentation(self) -> None:
        tooling = tomllib.loads((ROOT / "pins" / "tooling.toml").read_text(encoding="utf-8"))
        ldid = tooling["ldid"]
        macos = ldid["macosx_x86_64"]
        self.assertEqual(macos["sha256"], MACOS_LDID_SHA256)
        self.assertEqual(macos["size"], MACOS_LDID_SIZE)
        self.assertEqual(macos["platform"], "macosx-x86_64")
        self.assertEqual(macos["asset"], "ldid_macosx_x86_64")
        self.assertEqual(macos["license"], "AGPL-3.0")
        self.assertTrue(macos["release_url"].startswith("https://"))
        self.assertIn(ldid["tag"], macos["release_url"])
        userland = tooling["userland_toolchain"]
        self.assertEqual(userland["status"], "ready")
        self.assertEqual(userland["macos_runner"], "macos-15-intel")
        self.assertEqual(userland["macos_runner_mode"], "xcode-iphoneos-sdk")
        self.assertEqual(userland["macos_runner_linker"], "xcode-ld")
        self.assertEqual(userland["macos_runner_ldid_asset"], "macosx_x86_64")

        toolchain_doc = (ROOT / "userland" / "TOOLCHAIN.md").read_text(encoding="utf-8")
        for marker in (
            "方案 B",
            ".github/workflows/userland.yml",
            "macos-15-intel",
            "xcrun --sdk iphoneos --show-sdk-path",
            "ldid_macosx_x86_64",
            "d15baf44",
            "T-M2-19",
            "T-M2-02",
            "T-M2-11",
            "T-M2-12",
            "iPhoneOS SDK",
            "libSystem.tbd",
        ):
            self.assertIn(marker, toolchain_doc)
        readme = (ROOT / "userland" / "README.md").read_text(encoding="utf-8")
        for marker in ("--xcode-sdk", "--xcrun", "--verify", "userland/examples/targets.toml", "xcode"):
            self.assertIn(marker, readme)
        host = (ROOT / "docs" / "HOST-SETUP.md").read_text(encoding="utf-8")
        for marker in ("--xcode-sdk", "userland.yml", "ldid_macosx_x86_64", "macos-15-intel"):
            self.assertIn(marker, host)
        status = (ROOT / "docs" / "STATUS.md").read_text(encoding="utf-8")
        self.assertIn("T-M2-19", status)
        subsystems = (ROOT / "docs" / "SUBSYSTEMS.md").read_text(encoding="utf-8")
        self.assertIn("T-M2-19", subsystems)


if __name__ == "__main__":
    unittest.main()
