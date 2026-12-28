"""Host tests for kernel/manifest.py manifest schema validation.

These tests catch malformed/partial kernel-manifest.json fields, bad hashes,
empty module lists, and a false hello link check result.
"""
from __future__ import annotations

import copy
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST_TOOL = ROOT / "kernel" / "manifest.py"

SPEC = importlib.util.spec_from_file_location("raphael_kernel_manifest", MANIFEST_TOOL)
assert SPEC is not None and SPEC.loader is not None
manifest = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(manifest)

SHA = "a" * 64
COMMIT = "b" * 40


def _valid_manifest() -> dict:
    return {
        "schema_version": 1,
        "git_commit": COMMIT,
        "xnu": {"version": "xnu-11215.81.4", "tag": "xnu-11215.81.4", "commit": COMMIT},
        "darwin_xnu_build": {"commit": COMMIT},
        "patch_series": {
            "patches": ["link/0001-add-external-module-object-link-hook.patch"],
            "patch_tree_sha256": SHA,
        },
        "build": {
            "runner": "macos-15-intel",
            "host_macos": "15.8.3",
            "xcode_version": "Xcode 16.4",
            "target_macos": "15.3",
            "kernel_config": "DEVELOPMENT",
            "arch": "ARM64",
            "machine_config": "VMAPPLE",
        },
        "kernel": {"file": "kernel.macho", "size": 1234, "sha256": SHA},
        "modules": [
            {
                "name": "hello",
                "subsystem": "core-kernel",
                "source": "drivers/common/hello/hello.c",
                "module_json_sha256": SHA,
                "source_sha256": SHA,
                "object_sha256": SHA,
                "object_size": 456,
                "marker": "raphael-ios18-hello-module",
            }
        ],
        "tests": {"hello_module_linked": True},
    }


class KernelManifestTest(unittest.TestCase):
    def test_valid_manifest_passes(self) -> None:
        self.assertEqual(manifest.validate_manifest(_valid_manifest()), [])

    def test_missing_or_bad_fields_fail(self) -> None:
        data = _valid_manifest()
        data.pop("git_commit")
        self.assertTrue(any("missing or empty git_commit" in e for e in manifest.validate_manifest(data)))

        data = _valid_manifest()
        data["schema_version"] = 2
        self.assertTrue(any("schema_version" in e for e in manifest.validate_manifest(data)))

        data = _valid_manifest()
        data["kernel"]["sha256"] = "short"
        self.assertTrue(any("kernel: sha256" in e for e in manifest.validate_manifest(data)))

        data = _valid_manifest()
        data["modules"] = []
        self.assertTrue(any("modules must be a non-empty list" in e for e in manifest.validate_manifest(data)))

        data = _valid_manifest()
        data["tests"]["hello_module_linked"] = False
        self.assertTrue(any("hello_module_linked" in e for e in manifest.validate_manifest(data)))

    def test_missing_tables_fail_together(self) -> None:
        data = _valid_manifest()
        for key in ("xnu", "darwin_xnu_build", "patch_series", "build", "kernel", "tests"):
            data.pop(key)
        errors = manifest.validate_manifest(data)
        joined = "\n".join(errors)
        for key in ("xnu", "darwin_xnu_build", "patch_series", "build", "kernel", "tests"):
            self.assertIn(key, joined)

    def test_cli_validate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "kernel-manifest.json"
            path.write_text(json.dumps(_valid_manifest()), encoding="utf-8")
            cp = subprocess.run(
                [sys.executable, str(MANIFEST_TOOL), "validate", str(path)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(cp.returncode, 0, cp.stderr)
            self.assertIn("kernel-manifest: OK", cp.stdout)

            bad = copy.deepcopy(_valid_manifest())
            bad["tests"]["hello_module_linked"] = False
            path.write_text(json.dumps(bad), encoding="utf-8")
            cp = subprocess.run(
                [sys.executable, str(MANIFEST_TOOL), "validate", str(path)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(cp.returncode, 1)
            self.assertIn("FAIL:", cp.stderr)


if __name__ == "__main__":
    unittest.main()
