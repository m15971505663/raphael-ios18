"""Host tests for tools/build preflight and runtime/build.py skeleton.

These tests catch preflight checks that fail to aggregate independent problems
(host/private inputs/pins/output path), non-deterministic runtime tar/manifest
output, overlay schema/path-traversal failures, and broken runtime CLI paths.
"""
from __future__ import annotations

import hashlib
import io
import json
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "tools" / "build"
RUNTIME_BUILD = ROOT / "runtime" / "build.py"


def _run(cmd: list[str]) -> tuple[int, str, str]:
    cp = subprocess.run(cmd, capture_output=True, text=True)
    return cp.returncode, cp.stdout, cp.stderr


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class BuildPreflightTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "tools").mkdir()
        shutil.copy2(ROOT / "tools" / "fetch-inputs", self.root / "tools" / "fetch-inputs")
        shutil.copytree(ROOT / "pins", self.root / "pins")
        (self.root / "artifacts").mkdir()
        self._write_tool("preflight", "print('{\"ok\": [\"fake host\"], \"warnings\": [], \"failures\": []}')\n")
        self._write_tool("inputs", "print('inputs: OK (0 entries checked)')\n")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _write_tool(self, name: str, body: str) -> Path:
        path = self.root / "tools" / name
        path.write_text("#!/usr/bin/env python3\n" + body, encoding="utf-8")
        return path

    def test_preflight_passes_with_valid_fixture(self) -> None:
        rc, out, err = _run([sys.executable, str(BUILD), "preflight", "--root", str(self.root)])
        self.assertEqual(rc, 0, msg=f"stdout={out}\nstderr={err}")
        self.assertIn("preflight: OK", out)
        self.assertIn("OK:   host preflight", out)
        self.assertIn("OK:   private inputs", out)
        self.assertIn("OK:   pins config", out)
        # No cache was fetched: this must be a warning, not a failure.
        self.assertIn("WARN: pins:", out)
        self.assertEqual(err, "")

    def test_preflight_aggregates_all_independent_failures(self) -> None:
        self._write_tool(
            "preflight",
            "import json, sys\n"
            "print(json.dumps({'ok': [], 'warnings': [], 'failures': ['missing ldid', 'no kvm']}))\n"
            "sys.exit(1)\n",
        )
        self._write_tool(
            "inputs",
            "import sys\nprint('FAIL: missing file: inputs/x', file=sys.stderr)\nsys.exit(1)\n",
        )
        shutil.rmtree(self.root / "pins")
        output_file = self.root / "not-a-directory"
        output_file.write_text("x", encoding="utf-8")
        rc, out, err = _run(
            [
                sys.executable,
                str(BUILD),
                "preflight",
                "--root",
                str(self.root),
                "--output",
                str(output_file),
            ]
        )
        self.assertEqual(rc, 1)
        self.assertIn("preflight: FAIL", out)
        joined = out + "\n" + err
        self.assertIn("FAIL: host: missing ldid", joined)
        self.assertIn("FAIL: host: no kvm", joined)
        self.assertIn("FAIL: inputs: FAIL: missing file: inputs/x", joined)
        self.assertIn("FAIL: pins: missing pins directory", joined)
        self.assertIn("FAIL: output: path exists and is not a directory", joined)

    def test_preflight_json_reports_failures(self) -> None:
        self._write_tool(
            "preflight",
            "import json, sys\n"
            "print(json.dumps({'ok': [], 'warnings': [], 'failures': ['bad host']}))\n"
            "sys.exit(1)\n",
        )
        rc, out, err = _run(
            [sys.executable, str(BUILD), "preflight", "--root", str(self.root), "--json"]
        )
        self.assertEqual(rc, 1)
        payload = json.loads(out)
        self.assertFalse(payload["ok"])
        self.assertTrue(any("bad host" in f for f in payload["failures"]))


class RuntimeBuildTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "runtime" / "src").mkdir(parents=True)
        shutil.copy2(RUNTIME_BUILD, self.root / "runtime" / "build.py")
        (self.root / "VERSION").write_text("0.1.0\n", encoding="utf-8")
        (self.root / "runtime" / "src" / "earlyfix.sh").write_text(
            "#!/bin/sh\necho earlyfix\n", encoding="utf-8"
        )
        (self.root / "runtime" / "overlay.toml").write_text(
            'schema_version = 1\n\n'
            '[[entry]]\n'
            'id = "earlyfix"\n'
            'kind = "file-replace"\n'
            'target = "/usr/local/libexec/raphael-earlyfix"\n'
            'source = "runtime/src/earlyfix.sh"\n'
            'owner = "root:wheel"\n'
            'mode = "0755"\n'
            'description = "test early fix"\n\n'
            '[[entry]]\n'
            'id = "tz"\n'
            'kind = "symlink"\n'
            'target = "/private/var/db/timezone/localtime"\n'
            'link_target = "/var/db/timezone/zoneinfo/Asia/Shanghai"\n'
            'owner = "root:wheel"\n',
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _build(self, name: str) -> Path:
        out = self.root / name
        rc, stdout, stderr = _run(
            [
                sys.executable,
                str(RUNTIME_BUILD),
                "build",
                "--root",
                str(self.root),
                "--version",
                "0.1.0",
                "--output",
                str(out),
            ]
        )
        self.assertEqual(rc, 0, msg=f"stdout={stdout}\nstderr={stderr}")
        return out

    def test_build_is_byte_deterministic_and_manifest_is_consistent(self) -> None:
        out1 = self._build("out1")
        out2 = self._build("out2")
        for name in ("manifest.json", "runtime.tar"):
            self.assertEqual(_sha256(out1 / name), _sha256(out2 / name))
        payload = out1 / "payload" / "usr" / "local" / "libexec" / "raphael-earlyfix"
        self.assertEqual(payload.read_bytes(), b"#!/bin/sh\necho earlyfix\n")

        manifest = json.loads((out1 / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema_version"], 1)
        self.assertEqual(manifest["version"], "0.1.0")
        self.assertEqual(len(manifest["entries"]), 2)
        by_id = {e["id"]: e for e in manifest["entries"]}
        self.assertEqual(by_id["earlyfix"]["sha256"], hashlib.sha256(payload.read_bytes()).hexdigest())
        self.assertEqual(by_id["earlyfix"]["mode"], "0755")
        self.assertEqual(by_id["tz"]["link_target"], "/var/db/timezone/zoneinfo/Asia/Shanghai")
        self.assertNotIn("_content", by_id["earlyfix"])

        with tarfile.open(out1 / "runtime.tar", "r") as tar:
            members = tar.getmembers()
            names = [m.name for m in members]
            self.assertEqual(
                names,
                ["payload/usr/local/libexec/raphael-earlyfix", "manifest.json"],
            )
            self.assertTrue(all(m.mtime == 0 and m.uid == 0 and m.gid == 0 for m in members))
            self.assertEqual(
                tar.extractfile("manifest.json").read(),
                (out1 / "manifest.json").read_bytes(),
            )

    def test_tools_build_runtime_matches_direct_build(self) -> None:
        direct = self._build("direct")
        via_tool = self.root / "via-tool"
        rc, out, err = _run(
            [
                sys.executable,
                str(BUILD),
                "runtime",
                "--root",
                str(self.root),
                "--version",
                "0.1.0",
                "--output",
                str(via_tool),
            ]
        )
        self.assertEqual(rc, 0, msg=f"stdout={out}\nstderr={err}")
        self.assertIn("==> runtime 0.1.0", out)
        self.assertEqual(_sha256(direct / "runtime.tar"), _sha256(via_tool / "runtime.tar"))
        self.assertEqual(_sha256(direct / "manifest.json"), _sha256(via_tool / "manifest.json"))

    def test_repository_overlay_requires_private_firmware_lock(self) -> None:
        repo = self.root / "repo-copy"
        shutil.copytree(
            ROOT / "runtime",
            repo / "runtime",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        (repo / "boards" / "raphael").mkdir(parents=True)
        shutil.copy2(
            ROOT / "boards" / "raphael" / "firmware.toml",
            repo / "boards" / "raphael" / "firmware.toml",
        )
        (repo / "VERSION").write_text("0.1.0\n", encoding="utf-8")
        out = self.root / "repo-out"
        rc, stdout, stderr = _run(
            [
                sys.executable,
                str(RUNTIME_BUILD),
                "build",
                "--root",
                str(repo),
                "--version",
                "0.1.0",
                "--output",
                str(out),
            ]
        )
        self.assertEqual(rc, 1, msg=f"stdout={stdout}\nstderr={stderr}")
        self.assertIn("missing local firmware lock", stderr)
        self.assertFalse(out.exists())

    def test_invalid_overlays_fail_cleanly(self) -> None:
        cases = {
            "bad-schema": "schema_version = 2\n",
            "unknown-kind": 'schema_version = 1\n[[entry]]\nid="x"\nkind="bogus"\ntarget="/a"\nowner="root"\n',
            "unsupported-kind": 'schema_version = 1\n[[entry]]\nid="x"\nkind="service-policy"\ntarget="/a"\nowner="root"\n',
            "traversal-target": (
                'schema_version = 1\n[[entry]]\nid="x"\nkind="symlink"\n'
                'target="/a/../b"\nlink_target="/c"\nowner="root"\n'
            ),
            "traversal-source": (
                'schema_version = 1\n[[entry]]\nid="x"\nkind="file-replace"\n'
                'target="/a"\nsource="../outside"\nowner="root"\nmode="0644"\n'
            ),
            "bad-mode": (
                'schema_version = 1\n[[entry]]\nid="x"\nkind="file-replace"\n'
                'target="/a"\nsource="runtime/src/earlyfix.sh"\nowner="root"\nmode="9999"\n'
            ),
            "duplicate-id": (
                'schema_version = 1\n[[entry]]\nid="x"\nkind="symlink"\ntarget="/a"\n'
                'link_target="/c"\nowner="root"\n'
                '[[entry]]\nid="x"\nkind="symlink"\ntarget="/b"\nlink_target="/c"\nowner="root"\n'
            ),
            "missing-source": (
                'schema_version = 1\n[[entry]]\nid="x"\nkind="file-replace"\n'
                'target="/a"\nsource="runtime/src/missing"\nowner="root"\nmode="0644"\n'
            ),
        }
        for name, overlay in cases.items():
            overlay_path = self.root / f"overlay-{name}.toml"
            overlay_path.write_text(overlay, encoding="utf-8")
            out = self.root / f"out-{name}"
            rc, stdout, stderr = _run(
                [
                    sys.executable,
                    str(RUNTIME_BUILD),
                    "build",
                    "--root",
                    str(self.root),
                    "--version",
                    "0.1.0",
                    "--overlay",
                    str(overlay_path),
                    "--output",
                    str(out),
                ]
            )
            self.assertEqual(rc, 1, msg=f"case {name}: stdout={stdout} stderr={stderr}")
            self.assertIn("runtime build: FAIL:", stderr)
            self.assertFalse(out.exists(), msg=f"case {name} must not leave partial output")


if __name__ == "__main__":
    unittest.main()
