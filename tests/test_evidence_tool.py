"""Host tests for tools/evidence status aggregation and release manifest validation.

These tests catch:
  - non-deterministic status matrix output or wall-clock/private fields leaking
    into status/ JSON/markdown;
  - raw evidence notes/logs/camera contents being copied or printed;
  - accepting missing evidence.json / bad JSON / non-object / mismatched
    date/topic / invalid status types without an error or partial output;
  - skipping release manifest validation or accepting malformed manifests;
  - docs/SUBSYSTEMS.md drift (wrong status or missing subsystem row) not being
    detected, including a source mutation proving the check is load-bearing.
"""
from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
EVIDENCE = ROOT / "tools" / "evidence"
RELEASE = ROOT / "tools" / "release"

SHA_A = "a" * 64
SHA_B = "b" * 64
COMMIT = "c" * 40


def _load_release_module():
    loader = importlib.machinery.SourceFileLoader("raphael_test_release_mod", str(RELEASE))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


def valid_release_manifest() -> dict:
    return {
        "schema": 1,
        "version": "0.1.0",
        "date": "2026-12-29",
        "board": "raphael",
        "profile": "daily",
        "commit": COMMIT,
        "kernel": {
            "ci_run": "52527016793",
            "sha256": SHA_A,
            "xnu": {"version": "xnu-11215.81.4", "commit": COMMIT},
            "patch_tree_sha256": SHA_B,
            "modules_manifest_sha256": SHA_A,
        },
        "boot": {"sha256": SHA_B, "bootargs": []},
        "adt": {"sha256": SHA_A},
        "rootfs": {"base_sha256": SHA_B, "overlay_manifest_sha256": SHA_A},
        "runtime": {"version": "0.1.0", "manifest_sha256": SHA_B},
        "firmware_lock_sha256": SHA_A,
        "tests": {"host": "pass", "kernel_ci": "pass", "ram_smoke": "pass"},
        "rollback": {
            "previous_boot_sha256": SHA_A,
            "overlay_backup": "0.1.0",
            "notes": "tools/device flash-boot --image prev.img --confirm",
        },
    }


class EvidenceToolTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "repo"
        (self.root / "kernel" / "subsystems" / "alpha").mkdir(parents=True)
        (self.root / "kernel" / "subsystems" / "beta").mkdir(parents=True)
        (self.root / "docs").mkdir(parents=True)
        (self.root / "kernel/subsystems/alpha/manifest.toml").write_text(
            'schema_version = 1\nname = "alpha"\nstatus = "porting"\n'
            'description = "a"\ndepends = []\nmodules = []\nhost_tests = []\n'
            'device_smoke = ["smoke_alpha"]\nboot_args = []\n'
            'evidence = [{ date = "2026-12-29", kind = "host", ref = "调试记录/2026-12-29-alpha/evidence.json" }]\n'
            'next_action = "x"\nlimits = []\n',
            encoding="utf-8",
        )
        (self.root / "kernel/subsystems/beta/manifest.toml").write_text(
            'schema_version = 1\nname = "beta"\nstatus = "todo"\n'
            'description = "b"\ndepends = ["alpha"]\nmodules = []\nhost_tests = []\n'
            'device_smoke = []\nboot_args = []\nevidence = []\n'
            'next_action = "y"\nlimits = []\n',
            encoding="utf-8",
        )
        (self.root / "docs/SUBSYSTEMS.md").write_text(
            "| 子系统 | 状态 |\n| --- | --- |\n"
            "| `alpha` | porting | x |\n"
            "| `beta` | todo | y |\n",
            encoding="utf-8",
        )
        self.evidence_dir = Path(self.tmp.name) / "evidence"
        self._add_evidence(
            "2026-12-29-alpha",
            {
                "task": "T-M2-15",
                "date": "2026-12-29",
                "topic": "alpha",
                "verdict": "pass",
                "notes": "CANARY-EVIDENCE-NOTE-DO-NOT-COPY",
                "arbitrary": {"secret": "CANARY-NESTED"},
            },
        )
        (self.evidence_dir / "2026-12-29-alpha" / "logs").mkdir()
        (self.evidence_dir / "2026-12-29-alpha" / "logs/secret.log").write_text(
            "CANARY-LOG-CONTENT\n", encoding="utf-8"
        )
        self._add_evidence(
            "2026-12-28-beta",
            {
                "task": "T-M1-04",
                "result": "ok",
                "device_writes": False,
            },
        )
        (self.evidence_dir / "not-a-topic").mkdir()
        (self.evidence_dir / "not-a-topic/evidence.json").write_text(
            "{}", encoding="utf-8"
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _add_evidence(self, name: str, payload: object) -> Path:
        directory = self.evidence_dir / name
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / "evidence.json"
        if isinstance(payload, str):
            path.write_text(payload, encoding="utf-8")
        else:
            path.write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8"
            )
        return path

    def _run(
        self, args: list[str], script: Path = EVIDENCE
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(script), *args],
            capture_output=True,
            text=True,
            timeout=15,
        )

    def _release_manifest_file(self) -> Path:
        path = Path(self.tmp.name) / "release-manifest.json"
        path.write_text(
            json.dumps(valid_release_manifest(), ensure_ascii=False), encoding="utf-8"
        )
        return path

    def test_collect_is_deterministic_and_uses_safe_projection(self) -> None:
        release = self._release_manifest_file()
        out1 = Path(self.tmp.name) / "out1"
        out2 = Path(self.tmp.name) / "out2"
        args = [
            "--root",
            str(self.root),
            "--evidence-dir",
            str(self.evidence_dir),
            "--release-manifest",
            str(release),
            "--check-subsystems",
            "--json",
        ]
        cp1 = self._run([*args, "--out", str(out1)])
        cp2 = self._run([*args, "--out", str(out2)])
        self.assertEqual(cp1.returncode, 0, msg=cp1.stderr)
        self.assertEqual(cp2.returncode, 0, msg=cp2.stderr)
        self.assertEqual(
            (out1 / "evidence.json").read_bytes(), (out2 / "evidence.json").read_bytes()
        )
        self.assertEqual(
            (out1 / "SUBSYSTEMS.generated.md").read_bytes(),
            (out2 / "SUBSYSTEMS.generated.md").read_bytes(),
        )
        text = (out1 / "evidence.json").read_text(encoding="utf-8")
        markdown = (out1 / "SUBSYSTEMS.generated.md").read_text(encoding="utf-8")
        for canary in (
            "CANARY-EVIDENCE-NOTE-DO-NOT-COPY",
            "CANARY-NESTED",
            "CANARY-LOG-CONTENT",
        ):
            self.assertNotIn(canary, text)
            self.assertNotIn(canary, markdown)
            self.assertNotIn(canary, cp1.stdout + cp1.stderr)
        doc = json.loads(text)
        self.assertEqual(doc["schema_version"], 1)
        self.assertEqual(
            [e["dir"] for e in doc["evidence"]],
            ["2026-12-28-beta", "2026-12-29-alpha"],
        )
        by_dir = {e["dir"]: e for e in doc["evidence"]}
        self.assertEqual(by_dir["2026-12-29-alpha"]["status"], "pass")
        self.assertEqual(by_dir["2026-12-28-beta"]["status"], "pass")
        self.assertEqual(
            by_dir["2026-12-29-alpha"]["evidence_sha256"],
            hashlib.sha256(
                (self.evidence_dir / "2026-12-29-alpha/evidence.json").read_bytes()
            ).hexdigest(),
        )
        self.assertEqual(doc["summary"]["evidence_total"], 2)
        self.assertEqual(doc["summary"]["subsystem_total"], 2)
        self.assertEqual(doc["summary"]["release_total"], 1)
        self.assertEqual([s["name"] for s in doc["subsystems"]], ["alpha", "beta"])
        self.assertEqual(doc["releases"][0]["version"], "0.1.0")
        self.assertTrue(doc["checked_subsystems_docs"])
        self.assertIn("| `alpha` | porting |", markdown)
        self.assertIn("| `beta` | todo |", markdown)
        self.assertIn("0.1.0", markdown)
        self.assertIn("T-M2-15", markdown)

    def test_status_derivation_and_invalid_evidence_errors_aggregate(self) -> None:
        self._add_evidence("2026-12-27-bad", "{not valid json")
        self._add_evidence("2026-12-26-list", "[1, 2]")
        self._add_evidence(
            "2026-12-25-fields",
            {
                "task": "bad task",
                "date": "2026-12-24",
                "topic": "wrong-topic",
                "verdict": "maybe",
                "device_writes": "yes",
            },
        )
        (self.evidence_dir / "2026-12-23-missing").mkdir()
        out = Path(self.tmp.name) / "bad-out"
        cp = self._run(
            [
                "--root",
                str(self.root),
                "--evidence-dir",
                str(self.evidence_dir),
                "--out",
                str(out),
                "--json",
            ]
        )
        self.assertEqual(cp.returncode, 1)
        payload = json.loads(cp.stdout)
        self.assertFalse(payload["ok"])
        joined = "\n".join(payload["errors"])
        self.assertIn("invalid JSON in 2026-12-27-bad/evidence.json", joined)
        self.assertIn("2026-12-26-list/evidence.json: root must be a JSON object", joined)
        self.assertIn("2026-12-25-fields/evidence.json: invalid task field", joined)
        self.assertIn("date field does not match directory name", joined)
        self.assertIn("topic field does not match directory name", joined)
        self.assertIn("invalid verdict field", joined)
        self.assertIn("device_writes must be boolean", joined)
        self.assertIn("2026-12-23-missing: missing evidence.json", joined)
        self.assertFalse(out.exists())
        # No raw malformed content / canary printed in errors.
        self.assertNotIn("CANARY", cp.stdout + cp.stderr)

    def test_missing_evidence_dir_and_empty_evidence_dir(self) -> None:
        cp = self._run(
            [
                "--root",
                str(self.root),
                "--evidence-dir",
                str(Path(self.tmp.name) / "nope"),
                "--json",
            ]
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("evidence directory not found", cp.stdout)
        empty = Path(self.tmp.name) / "empty-evidence"
        empty.mkdir()
        out = Path(self.tmp.name) / "empty-out"
        ok = self._run(
            [
                "--root",
                str(self.root),
                "--evidence-dir",
                str(empty),
                "--out",
                str(out),
                "--json",
            ]
        )
        self.assertEqual(ok.returncode, 0, msg=ok.stderr)
        doc = json.loads((out / "evidence.json").read_text(encoding="utf-8"))
        self.assertEqual(doc["summary"]["evidence_total"], 0)
        self.assertIn("| — | — | — | — | — |", (out / "SUBSYSTEMS.generated.md").read_text(encoding="utf-8"))

    def test_subsystems_docs_mismatch_and_missing_row_fail(self) -> None:
        mismatched_root = Path(self.tmp.name) / "repo-mismatch"
        shutil.copytree(self.root, mismatched_root)
        (mismatched_root / "docs/SUBSYSTEMS.md").write_text(
            "| `alpha` | done | x |\n| `beta` | todo | y |\n", encoding="utf-8"
        )
        out = Path(self.tmp.name) / "mismatch-out"
        cp = self._run(
            [
                "--root",
                str(mismatched_root),
                "--evidence-dir",
                str(self.evidence_dir),
                "--out",
                str(out),
                "--check-subsystems",
                "--json",
            ]
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("subsystem alpha status done != manifest porting", cp.stdout)
        self.assertFalse(out.exists())

        missing_root = Path(self.tmp.name) / "repo-missing"
        shutil.copytree(self.root, missing_root)
        (missing_root / "docs/SUBSYSTEMS.md").write_text(
            "| `alpha` | porting | x |\n", encoding="utf-8"
        )
        cp = self._run(
            [
                "--root",
                str(missing_root),
                "--evidence-dir",
                str(self.evidence_dir),
                "--check-subsystems",
                "--json",
            ]
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("missing row for subsystem beta", cp.stdout)
        (missing_root / "docs/SUBSYSTEMS.md").unlink()
        cp = self._run(
            [
                "--root",
                str(missing_root),
                "--evidence-dir",
                str(self.evidence_dir),
                "--check-subsystems",
                "--json",
            ]
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("docs/SUBSYSTEMS.md not found", cp.stdout)

    def test_release_manifest_validation_errors_aggregate(self) -> None:
        manifest = valid_release_manifest()
        manifest["tests"]["ram_smoke"] = "pending"
        manifest["boot"]["bootargs"] = ["wifi_loud=1", "geoblock=1"]
        manifest["rollback"]["notes"] = "/home/user/private/notes"
        manifest["kernel"]["sha256"] = "xyz"
        path = Path(self.tmp.name) / "bad-release.json"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        cp = self._run(
            [
                "--root",
                str(self.root),
                "--evidence-dir",
                str(self.evidence_dir),
                "--release-manifest",
                str(path),
                "--out",
                str(Path(self.tmp.name) / "rel-out"),
                "--json",
            ]
        )
        self.assertEqual(cp.returncode, 1)
        payload = json.loads(cp.stdout)
        joined = "\n".join(payload["errors"])
        self.assertIn("manifest.tests.ram_smoke: release manifest requires pass", joined)
        self.assertIn("diagnostic bootarg forbidden in daily release", joined)
        self.assertIn("geoblock must be disabled", joined)
        self.assertIn("forbidden home directory path", joined)
        self.assertIn("manifest.kernel.sha256: must be a 64-char lowercase sha256", joined)

        bad_json = Path(self.tmp.name) / "bad.json"
        bad_json.write_text("{nope", encoding="utf-8")
        cp = self._run(
            [
                "--root",
                str(self.root),
                "--evidence-dir",
                str(self.evidence_dir),
                "--release-manifest",
                str(bad_json),
            ]
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("invalid JSON", cp.stderr)
        missing = self._run(
            [
                "--root",
                str(self.root),
                "--evidence-dir",
                str(self.evidence_dir),
                "--release-manifest",
                str(Path(self.tmp.name) / "missing.json"),
            ]
        )
        self.assertEqual(missing.returncode, 1)
        self.assertIn("release manifest not found", missing.stderr)

    def test_release_validator_direct_cases(self) -> None:
        release_mod = _load_release_module()
        manifest = valid_release_manifest()
        self.assertEqual(release_mod.validate_release_manifest(manifest), [])
        for label, mutate in (
            ("missing-root-key", lambda m: m.pop("rollback")),
            ("unknown-key", lambda m: m.__setitem__("extra", 1)),
            ("bad-schema", lambda m: m.__setitem__("schema", 2)),
            ("bad-profile", lambda m: m.__setitem__("profile", "staging")),
            ("bad-date", lambda m: m.__setitem__("date", "2026-02-30")),
            ("bad-bootarg-syntax", lambda m: m["boot"].__setitem__("bootargs", ["bad arg"])),
            ("duplicate-bootarg", lambda m: m["boot"].__setitem__("bootargs", ["a=1", "a=1"])),
            ("mac-note", lambda m: m["rollback"].__setitem__("notes", "aa:bb:cc:dd:ee:ff")),
            ("private-key", lambda m: m["rollback"].__setitem__("notes", "-----BEGIN " + "PRIVATE KEY-----")),
            ("inputs-path", lambda m: m["rollback"].__setitem__("notes", "inputs/secret")),
            ("legacy-ref", lambda m: m["rollback"].__setitem__("notes", "UniXNU-raphael-" + "next")),
            ("bad-overlay-backup", lambda m: m["rollback"].__setitem__("overlay_backup", "../x")),
            ("non-pass-host", lambda m: m["tests"].__setitem__("host", "fail")),
        ):
            with self.subTest(label=label):
                mutated = json.loads(json.dumps(manifest))
                mutate(mutated)
                self.assertNotEqual(release_mod.validate_release_manifest(mutated), [], msg=label)
        with self.assertRaises(Exception):
            release_mod.load_json_strict(self._bad_nan())

    def _bad_nan(self) -> Path:
        path = Path(self.tmp.name) / "nan.json"
        path.write_text('{"x": NaN}', encoding="utf-8")
        return path

    def test_evidence_check_mutation_is_load_bearing(self) -> None:
        mutated_tools = Path(self.tmp.name) / "mutated-tools"
        mutated_tools.mkdir()
        evidence_src = EVIDENCE.read_text(encoding="utf-8")
        release_src = RELEASE.read_text(encoding="utf-8")
        self.assertIn("elif found != expected:", evidence_src)
        mutated_evidence = mutated_tools / "evidence"
        mutated_release = mutated_tools / "release"
        mutated_evidence.write_text(
            evidence_src.replace("elif found != expected:", "elif False:"),
            encoding="utf-8",
        )
        mutated_release.write_text(release_src, encoding="utf-8")
        root = Path(self.tmp.name) / "repo-mut"
        shutil.copytree(self.root, root)
        (root / "docs/SUBSYSTEMS.md").write_text(
            "| `alpha` | done | x |\n| `beta` | todo | y |\n", encoding="utf-8"
        )
        cp = self._run(
            [
                "--root",
                str(root),
                "--evidence-dir",
                str(self.evidence_dir),
                "--out",
                str(Path(self.tmp.name) / "mut-out"),
                "--check-subsystems",
                "--json",
            ],
            script=mutated_evidence,
        )
        self.assertEqual(
            cp.returncode,
            0,
            msg="mutating the status mismatch guard must make the drift test accept",
        )


if __name__ == "__main__":
    unittest.main()
