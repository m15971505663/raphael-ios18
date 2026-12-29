"""Host tests for tools/release and `tools/build release` skeleton (T-M2-15).

These tests catch:
  - release plan claiming ready when kernel/boot/runtime/rootfs artifact
    manifests are missing or malformed, or writing/fabricating artifacts;
  - non-deterministic plan JSON or leaked external/private paths;
  - release manifest validation weakening (missing/unknown keys, bad hashes,
    bad commits/dates, non-pass test gates, daily diagnostic bootargs,
    geoblock, private paths/MAC/keys/legacy refs, NaN JSON);
  - `tools/build release` pretending assembly is implemented instead of
    returning an explicit error;
  - regression in existing `tools/build runtime`/`rootfs` help surfaces.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "tools" / "build"
RELEASE = ROOT / "tools" / "release"

SHA_A = "a" * 64
SHA_B = "b" * 64
COMMIT = "d" * 40


def _run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=15)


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


class ReleaseToolTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "repo"
        (self.root / "boards" / "profiles").mkdir(parents=True)
        (self.root / "boards" / "raphael").mkdir(parents=True)
        (self.root / "pins").mkdir(parents=True)
        (self.root / "artifacts").mkdir(parents=True)
        (self.root / "VERSION").write_text("0.1.0\n", encoding="utf-8")
        (self.root / "boards/profiles/daily.toml").write_text(
            'schema_version = 1\nname = "daily"\npurpose = "test"\nbootargs = []\n',
            encoding="utf-8",
        )
        (self.root / "boards/profiles/debug.toml").write_text(
            'schema_version = 1\nname = "debug"\npurpose = "test"\nbootargs = []\n',
            encoding="utf-8",
        )
        (self.root / "boards/raphael/board.toml").write_text(
            'schema_version = 1\n[project]\nname = "raphael-ios18"\ndevice = "raphael"\nsoc = "sm8150"\n',
            encoding="utf-8",
        )
        (self.root / "pins/xnu.toml").write_text(
            f'[xnu]\nversion = "xnu-11215.81.4"\ncommit = "{COMMIT}"\n',
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _write_artifacts(self) -> None:
        boot_dir = self.root / "artifacts/boot/daily"
        boot_dir.mkdir(parents=True, exist_ok=True)
        (boot_dir / "boot-manifest.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "version": "0.1.0",
                    "profile": "daily",
                    "bootargs": [],
                    "image": {"sha256": SHA_A},
                }
            ),
            encoding="utf-8",
        )
        kernel_dir = self.root / "artifacts/kernel/0.1.0"
        kernel_dir.mkdir(parents=True, exist_ok=True)
        (kernel_dir / "kernel-manifest.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "git_commit": COMMIT,
                    "xnu": {"version": "xnu-11215.81.4", "commit": COMMIT},
                    "patch_series": {"patch_tree_sha256": SHA_B, "patches": []},
                    "kernel": {"sha256": SHA_A, "size": 1},
                    "modules": [],
                }
            ),
            encoding="utf-8",
        )
        runtime_dir = self.root / "artifacts/runtime/0.1.0"
        runtime_dir.mkdir(parents=True, exist_ok=True)
        (runtime_dir / "manifest.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "version": "0.1.0",
                    "overlay_sha256": SHA_A,
                    "firmware_rules_sha256": SHA_B,
                    "entries": [],
                }
            ),
            encoding="utf-8",
        )
        rootfs_dir = self.root / "artifacts/rootfs/0.1.0"
        rootfs_dir.mkdir(parents=True, exist_ok=True)
        (rootfs_dir / "manifest.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "kind": "raphael-rootfs-base",
                    "version": "0.1.0",
                    "commit": COMMIT,
                    "image": {"sha256": SHA_B},
                }
            ),
            encoding="utf-8",
        )

    def _plan(self, *extra: str) -> subprocess.CompletedProcess[str]:
        return _run(
            [
                sys.executable,
                str(BUILD),
                "release",
                "--dry-run",
                "--root",
                str(self.root),
                *extra,
            ]
        )

    def _snapshot(self) -> dict[str, bytes]:
        result: dict[str, bytes] = {}
        for path in sorted(self.root.rglob("*")):
            if path.is_file():
                result[path.relative_to(self.root).as_posix()] = path.read_bytes()
        return result

    def test_plan_missing_artifacts_not_ready_and_writes_nothing(self) -> None:
        before = self._snapshot()
        cp = self._plan("--profile", "daily", "--json")
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        plan = json.loads(cp.stdout)
        self.assertFalse(plan["ready"])
        self.assertEqual(plan["missing"], ["boot", "kernel", "rootfs", "runtime"])
        self.assertEqual(plan["assembly"], "not_implemented")
        self.assertEqual(plan["xnu"], {"version": "xnu-11215.81.4", "commit": COMMIT})
        self.assertEqual(self._snapshot(), before)
        second = self._plan("--profile", "daily", "--json")
        self.assertEqual(cp.stdout, second.stdout)
        human = self._plan("--profile", "daily")
        self.assertEqual(human.returncode, 0)
        self.assertIn("NOT READY", human.stdout)
        self.assertIn("assembly not implemented", human.stdout)

    def test_plan_ready_when_all_manifests_present(self) -> None:
        self._write_artifacts()
        before = self._snapshot()
        cp = self._plan("--profile", "daily", "--json")
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        plan = json.loads(cp.stdout)
        self.assertTrue(plan["ready"])
        self.assertEqual(plan["missing"], [])
        self.assertEqual(plan["board"], "raphael")
        inputs = plan["inputs"]
        self.assertTrue(inputs["boot"]["present"])
        self.assertEqual(inputs["boot"]["image_sha256"], SHA_A)
        self.assertEqual(inputs["kernel"]["kernel_sha256"], SHA_A)
        self.assertEqual(inputs["kernel"]["modules"], 0)
        self.assertEqual(inputs["runtime"]["entries"], 0)
        self.assertEqual(inputs["runtime"]["version"], "0.1.0")
        self.assertEqual(inputs["rootfs"]["image_sha256"], SHA_B)
        self.assertTrue(all("manifest_sha256" in entry for entry in inputs.values()))
        self.assertEqual(self._snapshot(), before)
        direct = _run(
            [sys.executable, str(RELEASE), "plan", "--root", str(self.root), "--profile", "daily", "--json"]
        )
        self.assertEqual(direct.returncode, 0)
        self.assertEqual(direct.stdout, cp.stdout)

    def test_plan_rejects_malformed_inputs_and_artifacts(self) -> None:
        self._write_artifacts()
        unknown = self._plan("--profile", "unknown")
        self.assertEqual(unknown.returncode, 1)
        self.assertIn("missing profile", unknown.stderr)

        bad_boot = self.root / "artifacts/boot/daily/boot-manifest.json"
        bad_boot.write_text("{not json", encoding="utf-8")
        cp = self._plan("--profile", "daily")
        self.assertEqual(cp.returncode, 1)
        self.assertIn("invalid JSON", cp.stderr)
        bad_boot.write_text(
            json.dumps({"profile": "daily", "image": {"sha256": "short"}}),
            encoding="utf-8",
        )
        cp = self._plan("--profile", "daily")
        self.assertEqual(cp.returncode, 1)
        self.assertIn("boot manifest: image.sha256", cp.stderr)
        self._write_artifacts()

        runtime = self.root / "artifacts/runtime/0.1.0/manifest.json"
        runtime.write_text(
            json.dumps({"schema_version": 1, "version": "9.9.9", "overlay_sha256": SHA_A, "entries": []}),
            encoding="utf-8",
        )
        cp = self._plan("--profile", "daily")
        self.assertEqual(cp.returncode, 1)
        self.assertIn("runtime manifest: version", cp.stderr)
        self._write_artifacts()

        rootfs = self.root / "artifacts/rootfs/0.1.0/manifest.json"
        rootfs.write_text(json.dumps({"schema_version": 2, "kind": "x", "version": "0.1.0"}), encoding="utf-8")
        cp = self._plan("--profile", "daily")
        self.assertEqual(cp.returncode, 1)
        self.assertIn("rootfs manifest: invalid schema_version/kind", cp.stderr)
        self._write_artifacts()

        kernel = self.root / "artifacts/kernel/0.1.0/kernel-manifest.json"
        kernel.write_text(
            json.dumps(
                {
                    "kernel": {"sha256": SHA_A},
                    "xnu": {"version": "xnu-11215.81.4", "commit": "short"},
                    "patch_series": {"patch_tree_sha256": SHA_B},
                    "modules": [],
                }
            ),
            encoding="utf-8",
        )
        cp = self._plan("--profile", "daily")
        self.assertEqual(cp.returncode, 1)
        self.assertIn("xnu.commit", cp.stderr)

    def test_explicit_artifact_manifest_paths(self) -> None:
        self._write_artifacts()
        alt = Path(self.tmp.name) / "external-artifacts"
        shutil.copytree(self.root / "artifacts", alt)
        shutil.rmtree(self.root / "artifacts")
        cp = self._plan(
            "--profile",
            "daily",
            "--boot-manifest",
            str(alt / "boot/daily/boot-manifest.json"),
            "--kernel-manifest",
            str(alt / "kernel/0.1.0/kernel-manifest.json"),
            "--runtime-manifest",
            str(alt / "runtime/0.1.0/manifest.json"),
            "--rootfs-manifest",
            str(alt / "rootfs/0.1.0/manifest.json"),
            "--json",
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        plan = json.loads(cp.stdout)
        self.assertTrue(plan["ready"])
        # External paths are displayed by basename only (no absolute path leak).
        for entry in plan["inputs"].values():
            self.assertNotIn("external-artifacts", entry["path"])
            self.assertNotIn("/tmp", entry["path"])
            self.assertFalse(entry["path"].startswith("/"))

    def test_build_release_requires_explicit_mode(self) -> None:
        cp = _run([sys.executable, str(BUILD), "release", "--root", str(self.root)])
        self.assertEqual(cp.returncode, 2)
        self.assertIn("assembly is not implemented", cp.stderr)
        self.assertIn("--dry-run", cp.stderr)
        self.assertIn("--validate-manifest", cp.stderr)
        cp = _run(
            [sys.executable, str(BUILD), "release", "--dry-run", "--root", str(self.root)]
        )
        self.assertEqual(cp.returncode, 2)
        self.assertIn("--profile is required", cp.stderr)

    def test_validate_release_manifest_success_and_mutations(self) -> None:
        valid_path = Path(self.tmp.name) / "valid.json"
        valid_path.write_text(json.dumps(valid_release_manifest()), encoding="utf-8")
        ok = _run(
            [
                sys.executable,
                str(BUILD),
                "release",
                "--validate-manifest",
                str(valid_path),
                "--json",
            ]
        )
        self.assertEqual(ok.returncode, 0, msg=ok.stderr)
        self.assertTrue(json.loads(ok.stdout)["ok"])

        cases = {
            "missing-key": lambda m: m.pop("rollback"),
            "unknown-key": lambda m: m.__setitem__("extra", True),
            "bad-schema": lambda m: m.__setitem__("schema", 2),
            "bad-version": lambda m: m.__setitem__("version", "bad version"),
            "bad-date": lambda m: m.__setitem__("date", "2026-13-01"),
            "bad-commit": lambda m: m.__setitem__("commit", "short"),
            "bad-kernel-sha": lambda m: m["kernel"].__setitem__("sha256", "xyz"),
            "bad-xnu-commit": lambda m: m["kernel"]["xnu"].__setitem__("commit", "x"),
            "bad-kernel-extra": lambda m: m["kernel"].__setitem__("extra", 1),
            "daily-diag-bootarg": lambda m: m["boot"].__setitem__("bootargs", ["wifi_loud=1"]),
            "geoblock-on": lambda m: m["boot"].__setitem__("bootargs", ["geoblock=1"]),
            "duplicate-bootarg": lambda m: m["boot"].__setitem__("bootargs", ["a=1", "a=1"]),
            "bad-bootarg-syntax": lambda m: m["boot"].__setitem__("bootargs", ["a=1;rm"]),
            "host-fail": lambda m: m["tests"].__setitem__("host", "fail"),
            "kernel-ci-pending": lambda m: m["tests"].__setitem__("kernel_ci", "pending"),
            "ram-smoke-not-run": lambda m: m["tests"].__setitem__("ram_smoke", "not_run"),
            "bad-adb": lambda m: m["adt"].__setitem__("sha256", "0" * 63),
            "bad-rootfs-sha": lambda m: m["rootfs"].__setitem__("base_sha256", "zz"),
            "bad-runtime-sha": lambda m: m["runtime"].__setitem__("manifest_sha256", "zz"),
            "bad-fw-lock-sha": lambda m: m.__setitem__("firmware_lock_sha256", "zz"),
            "bad-overlay-backup": lambda m: m["rollback"].__setitem__("overlay_backup", "../x"),
            "empty-notes": lambda m: m["rollback"].__setitem__("notes", " "),
            "home-path": lambda m: m["rollback"].__setitem__("notes", "/home/someone/x"),
            "mac-in-notes": lambda m: m["rollback"].__setitem__("notes", "aa:bb:cc:dd:ee:ff"),
            "private-key": lambda m: m["rollback"].__setitem__("notes", "-----BEGIN " + "PRIVATE KEY-----"),
            "inputs-path": lambda m: m["rollback"].__setitem__("notes", "inputs/private"),
            "lock-path": lambda m: m["rollback"].__setitem__("notes", "firmware.lock.toml"),
            "legacy-ref": lambda m: m["rollback"].__setitem__("notes", "UniXNU-raphael-" + "next"),
            "newline-notes": lambda m: m["rollback"].__setitem__("notes", "line1\nline2"),
        }
        for name, mutate in cases.items():
            with self.subTest(name=name):
                mutated = valid_release_manifest()
                mutate(mutated)
                path = Path(self.tmp.name) / f"{name}.json"
                path.write_text(json.dumps(mutated), encoding="utf-8")
                cp = _run(
                    [
                        sys.executable,
                        str(RELEASE),
                        "validate-manifest",
                        str(path),
                    ]
                )
                self.assertNotEqual(cp.returncode, 0, msg=name)
                self.assertIn("FAIL:", cp.stderr)

        for name, text in (
            ("invalid-json", "{not json"),
            ("nan-json", json.dumps(valid_release_manifest())[:-1] + ', "extra_nan": NaN}'),
            ("array-root", "[]"),
        ):
            with self.subTest(name=name):
                path = Path(self.tmp.name) / f"{name}.json"
                path.write_text(text, encoding="utf-8")
                cp = _run(
                    [
                        sys.executable,
                        str(BUILD),
                        "release",
                        "--validate-manifest",
                        str(path),
                        "--json",
                    ]
                )
                self.assertEqual(cp.returncode, 1, msg=name)
                self.assertFalse(json.loads(cp.stdout)["ok"])
        missing = _run(
            [
                sys.executable,
                str(RELEASE),
                "validate-manifest",
                str(Path(self.tmp.name) / "missing.json"),
            ]
        )
        self.assertEqual(missing.returncode, 1)
        self.assertIn("cannot read", missing.stderr)

    def test_release_validator_mutation_is_load_bearing(self) -> None:
        mutated_tools = Path(self.tmp.name) / "mutated-tools"
        mutated_tools.mkdir()
        source = RELEASE.read_text(encoding="utf-8")
        self.assertIn('elif value != "pass":', source)
        mutated = mutated_tools / "release"
        mutated.write_text(
            source.replace('elif value != "pass":', "elif False:"),
            encoding="utf-8",
        )
        manifest = valid_release_manifest()
        manifest["tests"]["host"] = "fail"
        path = Path(self.tmp.name) / "mutant.json"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        cp = _run([sys.executable, str(mutated), "validate-manifest", str(path)])
        self.assertEqual(
            cp.returncode,
            0,
            msg="removing the pass-enforcement branch must accept a failing manifest",
        )

    def test_help_surfaces_include_release_and_existing_commands(self) -> None:
        top = _run([sys.executable, str(BUILD), "--help"])
        self.assertEqual(top.returncode, 0)
        for command in ("preflight", "runtime", "drivers", "boot", "rootfs", "release"):
            self.assertIn(command, top.stdout)
        rel = _run([sys.executable, str(BUILD), "release", "--help"])
        self.assertEqual(rel.returncode, 0)
        self.assertIn("--dry-run", rel.stdout)
        self.assertIn("--validate-manifest", rel.stdout)
        self.assertIn("not implemented", rel.stdout)
        for command, flag in (
            ("runtime", "--firmware-lock"),
            ("rootfs", "--check-layout"),
            ("rootfs", "--dry-run"),
        ):
            cp = _run([sys.executable, str(BUILD), command, "--help"])
            self.assertEqual(cp.returncode, 0)
            self.assertIn(flag, cp.stdout)


if __name__ == "__main__":
    unittest.main()
