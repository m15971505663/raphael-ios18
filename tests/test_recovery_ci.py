"""Static policy tests for .github/workflows/recovery.yml (T-M2-02).

These tests catch:
  - wrong runner/trigger/concurrency/artifact configuration or missing
    workflow_dispatch;
  - unverified Dropbear archive/ldid downloads (missing pin field lookups,
    size/sha256 assertions, or gitignored cache paths);
  - missing Xcode SDK mode, synthetic authorized_keys fixture creation,
    double-build determinism diff, --verify calls or artifact upload;
  - committed key material/private paths/secrets, staging/pushing artifacts,
    hardcoded tool URLs or insecure TLS;
  - workflow mutations that weaken any of the above must fail validation.
"""
from __future__ import annotations

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW_REL = ".github/workflows/recovery.yml"

KEY_LITERAL_RE = re.compile(r"ssh-ed25519\s+AAAA[A-Za-z0-9+/=]{16,}")


def validate_recovery_workflow(text: str) -> list[str]:
    errors: list[str] = []

    def require(pattern: str, label: str) -> None:
        if not re.search(pattern, text, re.MULTILINE):
            errors.append(f"workflow missing {label}")

    require(r"^name:\s*recovery\s*$", "workflow name")
    require(r"^\s+runs-on:\s*macos-15-intel\s*$", "macos-15-intel runner")
    require(r"^\s+workflow_dispatch:\s*$", "workflow_dispatch trigger")
    require(r"^concurrency:\s*$", "concurrency block")
    require(r"^\s+cancel-in-progress:\s*true\s*$", "cancel-in-progress")
    require(r"uses:\s*actions/checkout@v4", "checkout action")
    require(r"uses:\s*actions/upload-artifact@v4", "upload-artifact action")
    require(r"^\s+name:\s*recovery-payload\s*$", "recovery-payload artifact")
    for trigger_path in (
        '"image/recovery/**"',
        '"boot/common/include/raphael_recovery_payload.h"',
        '"pins/tooling.toml"',
        '"userland/build_framework.py"',
        '"tools/build"',
        '"tools/fetch-inputs"',
        '"tests/test_recovery_*.py"',
        '".github/workflows/recovery.yml"',
    ):
        if trigger_path not in text:
            errors.append(f"workflow missing trigger path {trigger_path}")
    for marker, label in (
        ('["dropbear"]', "Dropbear pin lookup"),
        ('["archive_url"]', "Dropbear archive URL extraction"),
        ('["size"]', "Dropbear size extraction"),
        ('["archive_sha256"]', "Dropbear sha256 extraction"),
        ("research/inputs/releases/DROPBEAR_2024.86", "Dropbear gitignored cache path"),
        ("assert len(data) == size", "Dropbear/ldid size verification"),
        ("assert hashlib.sha256(data).hexdigest() == sha", "Dropbear/ldid sha256 verification"),
        ('["macosx_x86_64"]', "ldid macOS pin lookup"),
        ("inputs/userland/toolchain/ldid_macosx_x86_64", "pinned ldid path"),
        ("chmod 0755", "ldid executable bit"),
        ("inputs/recovery/authorized_keys", "gitignored authorized_keys fixture"),
        ("struct.pack", "synthetic key blob construction"),
        ("base64.b64encode", "synthetic key base64 construction"),
        ("--xcode-sdk", "xcode SDK mode flag"),
        ("--ldid inputs/userland/toolchain/ldid_macosx_x86_64", "pinned ldid passed to builder"),
        ("--authorized-keys inputs/recovery/authorized_keys", "fixture keys passed to builder"),
        ("--output artifacts/recovery-ci/run1", "run1 output"),
        ("--output artifacts/recovery-ci/run2", "run2 output"),
        ("--verify artifacts/recovery-ci/run1", "run1 verification"),
        ("--verify artifacts/recovery-ci/run2", "run2 verification"),
        ("diff -r artifacts/recovery-ci/run1 artifacts/recovery-ci/run2", "determinism diff"),
        ("python3 image/recovery/build.py verify", "independent verify command"),
        ("manifest.json", "manifest artifact"),
        ("raphael-recovery-*.tar", "tar artifact"),
        ("artifacts/recovery-ci/run1/payload/", "payload artifact"),
        ("include-hidden-files: true", "hidden authorized_keys included in artifact"),
        ("tests/test_recovery_payload.py", "recovery host tests"),
        ("xcrun --sdk iphoneos --show-sdk-path", "iPhoneOS SDK discovery check"),
    ):
        if marker not in text:
            errors.append(f"workflow missing {label}")
    for forbidden, label in (
        (r"/Users/", "hardcoded macOS user path"),
        (r"/home/", "hardcoded Linux home path"),
        (r"~/", "home-relative private path"),
        (r"secrets\.", "secret reference in public workflow"),
        (r"\bsudo\b", "sudo usage"),
        (r"git add", "staging build artifacts"),
        (r"git push", "pushing from workflow"),
        (r"--insecure", "insecure TLS flag"),
        (r"curl\b[^\n]*\s-k\b", "curl TLS disable"),
        (r"https://github\.com/ProcursusTeam/ldid", "hardcoded ldid URL instead of pin"),
        (r"codeload\.github\.com/mkj/dropbear", "hardcoded Dropbear URL instead of pin"),
    ):
        if re.search(forbidden, text):
            errors.append(f"workflow forbidden {label}")
    if KEY_LITERAL_RE.search(text):
        errors.append("workflow contains concrete authorized_keys material")
    if "OPENSSH PRIVATE KEY" in text:
        errors.append("workflow contains private key marker")
    runners = re.findall(r"^\s*runs-on:\s*(\S+)\s*$", text, re.MULTILINE)
    if not runners or any(runner != "macos-15-intel" for runner in runners):
        errors.append("workflow runner must be macos-15-intel only")
    return errors


class RecoveryCiTest(unittest.TestCase):
    def test_workflow_is_valid_and_mutations_fail(self) -> None:
        path = ROOT / WORKFLOW_REL
        self.assertTrue(path.is_file(), msg=f"missing {WORKFLOW_REL}")
        text = path.read_text(encoding="utf-8")
        self.assertEqual(validate_recovery_workflow(text), [])

        mutations = [
            (r"runs-on: macos-15-intel", "runs-on: ubuntu-24.04", "macos-15-intel runner"),
            (r"workflow_dispatch:", "# workflow_dispatch removed", "workflow_dispatch trigger"),
            (r'"tools/build"', '"other-path"', "trigger path"),
            (r'"image/recovery/\*\*"', '"other/**"', "trigger path"),
            (r"assert len\(data\) == size", "pass", "size verification"),
            (r"assert hashlib\.sha256\(data\)\.hexdigest\(\) == sha", "pass", "sha256 verification"),
            (r"--xcode-sdk", "--sdk-root /Users/example/sdk", "xcode SDK mode flag"),
            (r"--verify artifacts/recovery-ci/run1", "true", "run1 verification"),
            (r"diff -r artifacts/recovery-ci/run1 artifacts/recovery-ci/run2", "true", "determinism diff"),
            (r"uses: actions/upload-artifact@v4", "uses: actions/github-script@v7", "upload-artifact action"),
            (r"name: recovery-payload", "name: other-artifact", "recovery-payload artifact"),
            (r"chmod 0755 \"\$LDID_PATH\"", 'chmod 0755 "$LDID_PATH"\nsudo true', "sudo usage"),
            (r"actions/checkout@v4", "actions/checkout@v4\n          git add artifacts", "staging build artifacts"),
            (r"base64\.b64encode", "base64.b64decode", "synthetic key base64 construction"),
            (r"include-hidden-files: true", "include-hidden-files: false", "hidden authorized_keys included in artifact"),
        ]
        for pattern, replacement, needle in mutations:
            with self.subTest(needle=needle, replacement=replacement[:40]):
                if pattern in (r"--xcode-sdk", r"assert len\(data\) == size", r"assert hashlib\.sha256\(data\)\.hexdigest\(\) == sha"):
                    mutated = re.sub(pattern, replacement, text)
                else:
                    mutated = re.sub(pattern, replacement, text, count=1)
                errors = validate_recovery_workflow(mutated)
                if needle == "xcode SDK mode flag" and "/Users/" in replacement:
                    # either the forbidden path or the missing xcode marker
                    # must be reported
                    self.assertTrue(any("xcode SDK" in e or "/Users/" in e for e in errors), errors)
                else:
                    self.assertTrue(
                        any(needle in e for e in errors),
                        msg=f"{needle}: expected error, got {errors}",
                    )


if __name__ == "__main__":
    unittest.main()
