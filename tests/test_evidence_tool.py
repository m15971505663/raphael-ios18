"""Host tests for tools/evidence status aggregation and release manifest validation.

These tests catch:
  - non-deterministic status matrix output or wall-clock/private fields leaking
    into status/ JSON/markdown;
  - raw evidence notes/logs/camera contents being copied or printed;
  - accepting malformed evidence.json fields / bad JSON / non-object without an
    error or partial output (date/topic naming drift and absent evidence.json in
    legacy dirs are warnings/skips under the new contract);
  - skipping release manifest validation or accepting malformed manifests;
  - docs/SUBSYSTEMS.md drift (wrong status or missing subsystem row, or tampered
    generated marker block) not being detected, including a source mutation
    proving the check is load-bearing;
  - --check or --render-subsystems-md writing files, or --write-subsystems-md
    altering text outside the marker block on failure or success.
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


def _load_evidence_module():
    loader = importlib.machinery.SourceFileLoader("raphael_test_evidence_mod", str(EVIDENCE))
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
        # New contract (T-FW-04): date/topic naming mismatches are warnings, and
        # directories without evidence.json are skipped unless --require-all-dirs
        # is passed; neither is an error. Format/type violations below stay errors.
        self.assertNotIn("date field", joined)
        self.assertNotIn("topic field", joined)
        self.assertNotIn("2026-12-23-missing: missing evidence.json", joined)
        self.assertIn("invalid verdict field", joined)
        self.assertIn("device_writes must be boolean", joined)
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

    def _marked_doc_text(self, inner: str) -> str:
        mod = _load_evidence_module()
        return (
            "# Header before markers\n\nProse `alpha` | done | must stay.\n\n"
            + mod.SUBSYSTEMS_BEGIN
            + "\n"
            + inner
            + "\n"
            + mod.SUBSYSTEMS_END
            + "\n\n## Footer\n\nKeep this paragraph byte-for-byte.\n"
        )

    def _tree_snapshot(self, base: Path) -> dict[str, bytes | None]:
        snapshot: dict[str, bytes | None] = {}
        for path in sorted(base.rglob("*")):
            rel = path.relative_to(base).as_posix()
            snapshot[rel] = path.read_bytes() if path.is_file() else None
        return snapshot

    def test_missing_evidence_json_skipped_by_default_and_strict_flag(self) -> None:
        (self.evidence_dir / "2026-12-23-missing").mkdir()
        (self.evidence_dir / "2026-12-24-legacy").mkdir()
        mod = _load_evidence_module()

        items, errors = mod.scan_evidence_dir(self.evidence_dir)
        self.assertEqual(errors, [])
        self.assertEqual(len(items), 2)
        items, errors, skipped, warnings = mod.scan_evidence_dir_detail(self.evidence_dir)
        self.assertEqual(errors, [])
        self.assertEqual(warnings, [])
        self.assertEqual(
            skipped, ["2026-12-23-missing", "2026-12-24-legacy"]
        )
        self.assertEqual(len(items), 2)

        _items, strict_errors, strict_skipped, _w = mod.scan_evidence_dir_detail(
            self.evidence_dir, strict_all_dirs=True
        )
        self.assertEqual(strict_skipped, [])
        self.assertIn("2026-12-23-missing: missing evidence.json", "\n".join(strict_errors))
        self.assertIn("2026-12-24-legacy: missing evidence.json", "\n".join(strict_errors))

        base_args = [
            "--root",
            str(self.root),
            "--evidence-dir",
            str(self.evidence_dir),
            "--check",
            "--json",
        ]
        default_check = self._run(base_args)
        self.assertEqual(default_check.returncode, 0, msg=default_check.stderr)
        payload = json.loads(default_check.stdout)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["skipped"], 2)
        self.assertEqual(
            payload["skipped_dirs"], ["2026-12-23-missing", "2026-12-24-legacy"]
        )
        self.assertFalse((self.root / "status").exists())

        strict_check = self._run([*base_args, "--require-all-dirs"])
        self.assertEqual(strict_check.returncode, 1)
        strict_payload = json.loads(strict_check.stdout)
        self.assertFalse(strict_payload["ok"])
        self.assertIn("missing evidence.json", "\n".join(strict_payload["errors"]))

        # --require-all-dirs also works in --out aggregation mode.
        out = Path(self.tmp.name) / "strict-out"
        out_cp = self._run(
            [
                "--root",
                str(self.root),
                "--evidence-dir",
                str(self.evidence_dir),
                "--out",
                str(out),
                "--require-all-dirs",
                "--json",
            ]
        )
        self.assertEqual(out_cp.returncode, 1)
        self.assertFalse(out.exists())

    def test_success_result_and_date_topic_drift_warn_and_bad_formats_error(self) -> None:
        self._add_evidence(
            "2026-12-30-tm1-34-xnu-start-markers",
            {
                "result": "success",
                "date": "2026-12-31",
                "topic": "baremetal-xnu-config",
            },
        )
        self._add_evidence(
            "2026-12-29-only-host",
            {"local_checks": {"tools_check": {"ok": True}}},
        )
        base_args = [
            "--root",
            str(self.root),
            "--evidence-dir",
            str(self.evidence_dir),
        ]
        out = Path(self.tmp.name) / "warn-out"
        cp = self._run([*base_args, "--out", str(out), "--json"])
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        doc = json.loads((out / "evidence.json").read_text(encoding="utf-8"))
        self.assertEqual(len(doc["warnings"]), 2)
        joined_warnings = "\n".join(doc["warnings"])
        self.assertIn("date field 2026-12-31 differs from directory name", joined_warnings)
        self.assertIn(
            "topic field baremetal-xnu-config differs from directory name", joined_warnings
        )
        by_dir = {e["dir"]: e["status"] for e in doc["evidence"]}
        self.assertEqual(by_dir["2026-12-30-tm1-34-xnu-start-markers"], "pass")
        self.assertEqual(by_dir["2026-12-29-only-host"], "host-pass")

        check_cp = self._run([*base_args, "--check", "--json"])
        self.assertEqual(check_cp.returncode, 0, msg=check_cp.stderr)
        check_doc = json.loads(check_cp.stdout)
        self.assertTrue(check_doc["ok"])
        self.assertEqual(check_doc["warning_count"], 2)
        self.assertEqual(len(check_doc["warnings"]), 2)

        # Format and enum validation must still reject malformed values.
        self._add_evidence("2026-12-24-bad-date", {"date": "not-a-date"})
        self._add_evidence("2026-12-24-bad-topic", {"topic": "Bad Topic!"})
        self._add_evidence("2026-12-24-bad-verdict", {"verdict": "bogus"})
        bad_check = self._run([*base_args, "--check", "--json"])
        self.assertEqual(bad_check.returncode, 1)
        bad_payload = json.loads(bad_check.stdout)
        self.assertFalse(bad_payload["ok"])
        errors_joined = "\n".join(bad_payload["errors"])
        self.assertIn("invalid date field", errors_joined)
        self.assertIn("invalid topic field", errors_joined)
        self.assertIn("invalid verdict field", errors_joined)

    def test_derive_status_separates_host_pass_and_explicit_results(self) -> None:
        mod = _load_evidence_module()
        self.assertEqual(
            mod._derive_status({"local_checks": {"tools_check": {"ok": True}}}),
            "host-pass",
        )
        self.assertEqual(
            mod._derive_status(
                {"local_checks": {"tools_check": {"ok": True}}, "verdict": "pass"}
            ),
            "pass",
        )
        self.assertEqual(
            mod._derive_status(
                {"local_checks": {"tools_check": {"ok": True}}, "result": "success"}
            ),
            "pass",
        )
        self.assertEqual(mod._derive_status({"result": "success"}), "pass")
        self.assertEqual(mod._derive_status({"verdict": "blocked"}), "blocked")
        self.assertEqual(mod._derive_status({}), "unknown")

    def test_evidence_security_guards_preserved_in_check_mode(self) -> None:
        (self.evidence_dir / "2026-12-20-symlink").mkdir()
        target = self.evidence_dir / "real.json"
        target.write_text("{}", encoding="utf-8")
        (self.evidence_dir / "2026-12-20-symlink/evidence.json").symlink_to(target)
        self._add_evidence("2026-12-20-oversize", " " * (1024 * 1024 + 1))
        self._add_evidence("2026-12-20-nan", '{"verdict": NaN}')
        self._add_evidence("2026-12-20-badbool", {"host_only": "false"})
        self._add_evidence("2026-12-20-badresult", {"result": "maybe"})
        cp = self._run(
            [
                "--root",
                str(self.root),
                "--evidence-dir",
                str(self.evidence_dir),
                "--check",
                "--json",
            ]
        )
        self.assertEqual(cp.returncode, 1)
        errors_joined = "\n".join(json.loads(cp.stdout)["errors"])
        self.assertIn("symlink is not allowed", errors_joined)
        self.assertIn("exceeds 1048576 bytes", errors_joined)
        self.assertIn("invalid JSON constant", errors_joined)
        self.assertIn("host_only must be boolean", errors_joined)
        self.assertIn("invalid result field", errors_joined)

    def test_render_subsystems_md_deterministic_and_writes_nothing(self) -> None:
        mod = _load_evidence_module()
        bare_root = Path(self.tmp.name) / "bare-repo"
        shutil.copytree(self.root / "kernel", bare_root / "kernel")
        parent_before = sorted(p.name for p in Path(self.tmp.name).iterdir())
        tree_before = self._tree_snapshot(bare_root)
        out_path = Path(self.tmp.name) / "must-not-be-created"
        args = [
            "--root",
            str(bare_root),
            "--render-subsystems-md",
            "--out",
            str(out_path),
        ]
        cp1 = self._run(args)
        cp2 = self._run(args)
        self.assertEqual(cp1.returncode, 0, msg=cp1.stderr)
        self.assertEqual(cp2.returncode, 0, msg=cp2.stderr)
        self.assertEqual(cp1.stdout, cp2.stdout)
        text = cp1.stdout
        self.assertTrue(text.startswith(mod.SUBSYSTEMS_BEGIN + "\n"))
        self.assertTrue(text.endswith(mod.SUBSYSTEMS_END + "\n"))
        self.assertEqual(text.count(mod.SUBSYSTEMS_BEGIN), 1)
        self.assertEqual(text.count(mod.SUBSYSTEMS_END), 1)
        self.assertIn("## Subsystems", text)
        self.assertIn("| `alpha` | porting |", text)
        self.assertIn("| `beta` | todo |", text)
        self.assertNotIn("## Evidence", text)
        self.assertNotIn("## Releases", text)
        self.assertFalse(out_path.exists())
        self.assertEqual(self._tree_snapshot(bare_root), tree_before)
        self.assertEqual(sorted(p.name for p in Path(self.tmp.name).iterdir()), parent_before)

        # Broken manifests must not emit a partial block on stdout.
        (bare_root / "kernel/subsystems/beta/manifest.toml").write_text(
            'name = "beta"\nstatus = "bogus"\n', encoding="utf-8"
        )
        broken = self._run(["--root", str(bare_root), "--render-subsystems-md"])
        self.assertNotEqual(broken.returncode, 0)
        self.assertEqual(broken.stdout, "")

    def test_write_subsystems_md_atomic_and_preserves_surrounding_text(self) -> None:
        mod = _load_evidence_module()
        docs = self.root / "docs/SUBSYSTEMS.md"
        original = self._marked_doc_text("stale placeholder\n| `alpha` | done | stale |")
        docs.write_text(original, encoding="utf-8")
        render = self._run(["--root", str(self.root), "--render-subsystems-md"])
        self.assertEqual(render.returncode, 0, msg=render.stderr)
        out_dir = Path(self.tmp.name) / "unused-out"

        cp = self._run(
            ["--root", str(self.root), "--write-subsystems-md", "--out", str(out_dir)]
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        written = docs.read_bytes()
        expected_block = render.stdout.encode("utf-8")
        expected_text = (
            original[: original.index(mod.SUBSYSTEMS_BEGIN)].encode("utf-8")
            + expected_block
            + original[original.index(mod.SUBSYSTEMS_END + "\n") + len(mod.SUBSYSTEMS_END + "\n"):].encode("utf-8")
        )
        self.assertEqual(written, expected_text)
        self.assertFalse(out_dir.exists())
        self.assertFalse((self.root / "status").exists())

        # Idempotent second write.
        cp2 = self._run(["--root", str(self.root), "--write-subsystems-md"])
        self.assertEqual(cp2.returncode, 0, msg=cp2.stderr)
        self.assertEqual(docs.read_bytes(), expected_text)

        # Failure cases must leave docs/SUBSYSTEMS.md byte-identical.
        bad_cases = {
            "no-markers": "# plain doc\n\n| `alpha` | porting | |\n",
            "missing-end": f"{mod.SUBSYSTEMS_BEGIN}\ninner\n",
            "duplicate-begin": (
                f"{mod.SUBSYSTEMS_BEGIN}\na\n{mod.SUBSYSTEMS_BEGIN}\nb\n{mod.SUBSYSTEMS_END}\n"
            ),
            "duplicate-end": (
                f"{mod.SUBSYSTEMS_BEGIN}\na\n{mod.SUBSYSTEMS_END}\nb\n{mod.SUBSYSTEMS_END}\n"
            ),
            "reversed": f"{mod.SUBSYSTEMS_END}\ninner\n{mod.SUBSYSTEMS_BEGIN}\n",
            "inline-marker": f"prefix {mod.SUBSYSTEMS_BEGIN}\nx\n{mod.SUBSYSTEMS_END}\n",
        }
        for label, bad_text in bad_cases.items():
            with self.subTest(label=label):
                docs.write_text(bad_text, encoding="utf-8")
                before = docs.read_bytes()
                bad_cp = self._run(["--root", str(self.root), "--write-subsystems-md"])
                self.assertNotEqual(bad_cp.returncode, 0, msg=label)
                self.assertTrue(bad_cp.stderr, msg=label)
                self.assertEqual(docs.read_bytes(), before, msg=label)

        docs.unlink()
        missing_cp = self._run(["--root", str(self.root), "--write-subsystems-md"])
        self.assertNotEqual(missing_cp.returncode, 0)
        self.assertFalse(docs.exists())

    def test_check_strictly_readonly_and_detects_block_tampering(self) -> None:
        mod = _load_evidence_module()
        docs = self.root / "docs/SUBSYSTEMS.md"
        docs.write_text(self._marked_doc_text("old placeholder"), encoding="utf-8")
        write_cp = self._run(["--root", str(self.root), "--write-subsystems-md"])
        self.assertEqual(write_cp.returncode, 0, msg=write_cp.stderr)

        before = self._tree_snapshot(self.root)
        out_dir = Path(self.tmp.name) / "check-out-must-not-exist"
        ok_cp = self._run(
            [
                "--root",
                str(self.root),
                "--out",
                str(out_dir),
                "--check",
                "--json",
            ]
        )
        self.assertEqual(ok_cp.returncode, 0, msg=ok_cp.stderr)
        self.assertTrue(json.loads(ok_cp.stdout)["ok"])
        self.assertFalse(out_dir.exists())
        self.assertEqual(self._tree_snapshot(self.root), before)

        good_block = self._run(["--root", str(self.root), "--render-subsystems-md"]).stdout
        for bad_row in ("| `alpha` | done |", "| `alpha` | not-a-valid-status! |"):
            with self.subTest(bad_row=bad_row):
                tampered = good_block.replace("| `alpha` | porting |", bad_row, 1)
                self.assertNotEqual(tampered, good_block)
                text = docs.read_text(encoding="utf-8")
                start = text.index(mod.SUBSYSTEMS_BEGIN)
                end = text.index(mod.SUBSYSTEMS_END) + len(mod.SUBSYSTEMS_END) + 1
                docs.write_text(text[:start] + tampered + text[end:], encoding="utf-8")
                bad_cp = self._run(
                    ["--root", str(self.root), "--out", str(out_dir), "--check"]
                )
                self.assertNotEqual(bad_cp.returncode, 0)
                self.assertIn("--write-subsystems-md", bad_cp.stdout + bad_cp.stderr)
                self.assertFalse(out_dir.exists())
                self.assertFalse((self.root / "status").exists())

        restore_cp = self._run(["--root", str(self.root), "--write-subsystems-md"])
        self.assertEqual(restore_cp.returncode, 0)
        ok_again = self._run(["--root", str(self.root), "--check"])
        self.assertEqual(ok_again.returncode, 0, msg=ok_again.stderr)

        # Without markers, --check falls back to legacy DOC_ROW_RE row checks.
        docs.write_text(
            "| `alpha` | done | x |\n| `beta` | todo | y |\n", encoding="utf-8"
        )
        legacy_bad = self._run(["--root", str(self.root), "--check"])
        self.assertNotEqual(legacy_bad.returncode, 0)
        self.assertIn("subsystem alpha status done != manifest porting", legacy_bad.stderr)

    def test_check_without_evidence_dir_still_checks_subsystems_doc(self) -> None:
        docs = self.root / "docs/SUBSYSTEMS.md"
        docs.write_text(self._marked_doc_text("placeholder"), encoding="utf-8")
        self.assertEqual(
            self._run(["--root", str(self.root), "--write-subsystems-md"]).returncode, 0
        )
        missing_ev = Path(self.tmp.name) / "absent-调试记录"
        args = [
            "--root",
            str(self.root),
            "--evidence-dir",
            str(missing_ev),
            "--check",
            "--json",
        ]
        ok_cp = self._run(args)
        self.assertEqual(ok_cp.returncode, 0, msg=ok_cp.stderr)
        ok_payload = json.loads(ok_cp.stdout)
        self.assertTrue(ok_payload["ok"])
        self.assertTrue(ok_payload["evidence_dir_absent_skipped"])
        self.assertTrue(ok_payload["summary"]["evidence_dir_absent_skipped"])
        self.assertFalse(missing_ev.exists())

        # Even with evidence_dir absent, a stale/corrupt marker block must fail.
        text = docs.read_text(encoding="utf-8").replace(
            "| `alpha` | porting |", "| `alpha` | done |", 1
        )
        docs.write_text(text, encoding="utf-8")
        bad_cp = self._run(args)
        self.assertNotEqual(bad_cp.returncode, 0)
        bad_payload = json.loads(bad_cp.stdout)
        self.assertFalse(bad_payload["ok"])
        self.assertTrue(bad_payload["evidence_dir_absent_skipped"])
        self.assertIn("--write-subsystems-md", "\n".join(bad_payload["errors"]))


if __name__ == "__main__":
    unittest.main()
