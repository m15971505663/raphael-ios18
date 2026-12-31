"""Host tests for kernel/manifest.py generic kernel CI manifest build/validation.

These tests catch hard-coded hello assumptions, module list/hash mismatches
between module.json/sources and the manifest, missing or false link_check
results, malformed manifest fields, missing kernel/object artifacts and CLI
validation failures.
"""
from __future__ import annotations

import copy
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST_TOOL = ROOT / "kernel" / "manifest.py"
COMMIT = "b" * 40
DXB_COMMIT = "c" * 40
GIT_COMMIT = "d" * 40
SHA = "a" * 64
BUILD_INFO = {
    "runner": "macos-15-intel",
    "host_macos": "15.8.3",
    "xcode_version": "Xcode 16.2",
    "target_macos": "15.3",
    "kernel_config": "RELEASE",
    "arch": "ARM64",
    "machine_config": "RAPHAEL",
}


def _load(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


manifest = _load("raphael_kernel_manifest_test", MANIFEST_TOOL)
contract = _load("raphael_module_contract_manifest_test", ROOT / "kernel" / "module_contract.py")


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class KernelManifestTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self._make_fixture()

    def _write(self, rel: str, data: str | bytes) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(data, bytes):
            path.write_bytes(data)
        else:
            path.write_text(data, encoding="utf-8")
        return path

    def _module_json(
        self,
        path: str,
        *,
        name: str,
        sources: list[str],
        depends: list[str] | None = None,
        exports: list[str] | None = None,
        include_dirs: list[str] | None = None,
        tests: list[dict] | None = None,
        symbol: str,
        marker: str,
    ) -> dict:
        data = {
            "schema_version": 1,
            "name": name,
            "subsystem": "core-kernel",
            "description": f"fixture module {name}",
            "sources": sources,
            "include_dirs": include_dirs or [],
            "depends": depends or [],
            "exports": exports or [],
            "tests": tests or [],
            "link_check": {"symbol": symbol, "marker": marker},
        }
        self._write(f"drivers/{path}/module.json", json.dumps(data, indent=2) + "\n")
        return data

    def _make_fixture(self) -> None:
        self._write(
            "pins/xnu.toml",
            "[xnu]\n"
            'version = "xnu-11215.81.4"\n'
            'tag = "xnu-11215.81.4"\n'
            f'commit = "{COMMIT}"\n\n'
            "[darwin-xnu-build]\n"
            f'commit = "{DXB_COMMIT}"\n',
        )
        self._write("kernel/patches/xnu-11215.81.4/series", "link/0001-test.patch\n")
        self._write("kernel/patches/xnu-11215.81.4/link/0001-test.patch", "patch body\n")
        self._write(
            "kernel/patches/xnu-11215.81.4/link/0001-test.patch.license",
            "SPDX-License-Identifier: APSL-2.0\n",
        )
        self._write("kernel/subsystems/core-kernel/manifest.toml", "schema_version = 1\n")
        self._module_json(
            "common/hello",
            name="hello",
            sources=["hello.c"],
            symbol="raphael_hello_probe",
            marker="raphael-ios18-hello-module",
        )
        self._write(
            "drivers/common/hello/hello.c",
            'const char raphael_hello_marker[] = "raphael-ios18-hello-module";\n'
            "int raphael_hello_probe(void) { return 0; }\n",
        )
        self._module_json(
            "protocol/extra",
            name="extra",
            sources=["src/extra.c"],
            depends=["common/hello"],
            exports=["include/extra.h"],
            include_dirs=["include"],
            symbol="raphael_extra_probe",
            marker="raphael-ios18-extra-module",
        )
        self._write(
            "drivers/protocol/extra/src/extra.c",
            'const char extra_marker[] = "raphael-ios18-extra-module";\n'
            "int raphael_extra_probe(void) { return 0; }\n",
        )
        self._write("drivers/protocol/extra/include/extra.h", "int raphael_extra_probe(void);\n")
        self._write(
            "boards/raphael/modules.toml",
            "schema_version = 1\n\n[profiles]\n"
            'daily = ["common/hello"]\n'
            'debug = ["protocol/extra", "common/hello"]\n'
            'recovery = ["common/hello"]\n',
        )
        self.kernel_path = self._write(
            "out/kernel.macho",
            b"\x7fKERNEL raphael-ios18-hello-module raphael-ios18-extra-module tail",
        )
        self.objects_dir = self.root / "kernel-ci" / "objects"
        hello_obj = self.objects_dir / contract.object_rel_path("common/hello", "hello.c")
        hello_obj.parent.mkdir(parents=True, exist_ok=True)
        hello_obj.write_bytes(b"\x7fOBJ _raphael_hello_probe\0")
        extra_obj = self.objects_dir / contract.object_rel_path("protocol/extra", "src/extra.c")
        extra_obj.parent.mkdir(parents=True, exist_ok=True)
        extra_obj.write_bytes(b"\x7fOBJ _raphael_extra_probe\0")
        self.hello_obj = hello_obj
        self.extra_obj = extra_obj

    def _make_daily_objects(self) -> Path:
        daily_dir = self.root / "kernel-ci" / "daily-objects"
        obj = daily_dir / contract.object_rel_path("common/hello", "hello.c")
        obj.parent.mkdir(parents=True, exist_ok=True)
        obj.write_bytes(self.hello_obj.read_bytes())
        return daily_dir

    def _build(self, output: Path | None = None) -> dict:
        return manifest.build_manifest(
            self.root,
            self.kernel_path,
            self.objects_dir,
            GIT_COMMIT,
            BUILD_INFO,
            output=output,
        )

    def test_valid_manifest_builds_passes_and_matches_hashes(self) -> None:
        result = self._build()
        self.assertEqual(manifest.validate_manifest(result, root=self.root), [])
        self.assertEqual(
            [m["path"] for m in result["modules"]], ["common/hello", "protocol/extra"]
        )
        self.assertEqual([m["name"] for m in result["modules"]], ["hello", "extra"])
        self.assertEqual(result["xnu"]["commit"], COMMIT)
        self.assertEqual(result["darwin_xnu_build"]["commit"], DXB_COMMIT)
        self.assertEqual(result["patch_series"]["patches"], ["link/0001-test.patch"])
        expected_patch_hash = hashlib.sha256()
        patches_dir = self.root / "kernel" / "patches" / "xnu-11215.81.4"
        expected_patch_hash.update((patches_dir / "series").read_bytes())
        expected_patch_hash.update((patches_dir / "link/0001-test.patch").read_bytes())
        expected_patch_hash.update((patches_dir / "link/0001-test.patch.license").read_bytes())
        self.assertEqual(result["patch_series"]["patch_tree_sha256"], expected_patch_hash.hexdigest())
        self.assertEqual(result["kernel"]["sha256"], _sha256(self.kernel_path))
        self.assertEqual(result["kernel"]["size"], self.kernel_path.stat().st_size)
        self.assertEqual(
            result["tests"], {"modules_built": True, "modules_linked": True}
        )
        hello = result["modules"][0]
        self.assertEqual(
            hello["module_json_sha256"],
            _sha256(self.root / "drivers/common/hello/module.json"),
        )
        self.assertEqual(len(hello["sources"]), 1)
        self.assertEqual(hello["sources"][0]["file"], "drivers/common/hello/hello.c")
        self.assertEqual(
            hello["sources"][0]["sha256"],
            _sha256(self.root / "drivers/common/hello/hello.c"),
        )
        self.assertEqual(hello["sources"][0]["object_sha256"], _sha256(self.hello_obj))
        self.assertEqual(hello["sources"][0]["object_size"], self.hello_obj.stat().st_size)
        self.assertTrue(hello["link_check"]["marker_found"])
        self.assertEqual(hello["link_check"]["symbol"], "raphael_hello_probe")

    def test_structural_failures(self) -> None:
        valid = self._build()

        def errors_for(mutator) -> list[str]:
            data = copy.deepcopy(valid)
            mutator(data)
            return manifest.validate_manifest(data)

        cases = [
            (lambda d: d.pop("git_commit"), "missing or empty git_commit"),
            (lambda d: d.__setitem__("schema_version", 2), "schema_version"),
            (lambda d: d["kernel"].__setitem__("sha256", "short"), "kernel: sha256"),
            (lambda d: d.__setitem__("modules", []), "modules must be a non-empty list"),
            (lambda d: d["modules"][0].__setitem__("name", d["modules"][1]["name"]), "duplicate module name"),
            (lambda d: d["modules"][0]["link_check"].__setitem__("marker_found", False), "marker_found must be true"),
            (
                lambda d: d["modules"][0]["sources"][0].__setitem__("object", "../escape.o"),
                "invalid object path",
            ),
            (
                lambda d: d["modules"][0]["sources"][0].__setitem__("file", "drivers/other/hello.c"),
                "must stay inside the module directory",
            ),
            (lambda d: d["modules"][0].__setitem__("module_json_sha256", "short"), "module_json_sha256"),
            (lambda d: d["tests"].__setitem__("modules_built", False), "tests.modules_built must be true"),
            (lambda d: d["tests"].__setitem__("modules_linked", False), "tests.modules_linked must be true"),
        ]
        for mutator, expected in cases:
            with self.subTest(expected=expected):
                errors = errors_for(mutator)
                self.assertTrue(any(expected in err for err in errors), errors)

    def test_missing_tables_fail_together(self) -> None:
        data = self._build()
        for key in ("xnu", "darwin_xnu_build", "patch_series", "build", "kernel", "tests"):
            data.pop(key)
        errors = manifest.validate_manifest(data)
        joined = "\n".join(errors)
        for key in ("xnu", "darwin_xnu_build", "patch_series", "build", "kernel", "tests"):
            self.assertIn(key, joined)

    def test_root_cross_checks_fail_on_mismatch(self) -> None:
        valid = self._build()

        def root_errors_for(mutator) -> list[str]:
            data = copy.deepcopy(valid)
            mutator(data)
            return manifest.validate_manifest(data, root=self.root)

        cases = [
            (lambda d: d["modules"].pop(), "modules list does not match enabled modules"),
            (lambda d: d["modules"][0].__setitem__("name", "other"), "name does not match module.json"),
            (
                lambda d: d["modules"][0].__setitem__("module_json_sha256", "0" * 64),
                "module_json_sha256 does not match module.json",
            ),
            (
                lambda d: d["modules"][0]["sources"][0].__setitem__("sha256", "0" * 64),
                "sha256 does not match source",
            ),
            (
                lambda d: d["modules"][0]["link_check"].__setitem__("marker", "other-marker"),
                "marker does not match module.json",
            ),
            (lambda d: d["patch_series"].__setitem__("patches", []), "patch_series.patches does not match"),
            (lambda d: d["patch_series"].__setitem__("patch_tree_sha256", "0" * 64), "patch_tree_sha256 does not match"),
            (lambda d: d["xnu"].__setitem__("commit", "e" * 40), "xnu.commit does not match pins/xnu.toml"),
            (
                lambda d: d["build"].__setitem__("machine_config", "VMAPPLE"),
                "build.machine_config must be 'RAPHAEL'",
            ),
        ]
        for mutator, expected in cases:
            with self.subTest(expected=expected):
                errors = root_errors_for(mutator)
                self.assertTrue(any(expected in err for err in errors), errors)

        # On-disk module source changes invalidate the manifest.
        self._write(
            "drivers/common/hello/hello.c",
            'const char raphael_hello_marker[] = "raphael-ios18-hello-module";\n'
            "int raphael_hello_probe(void) { return 1; }\n",
        )
        errors = manifest.validate_manifest(valid, root=self.root)
        self.assertTrue(any("sha256 does not match source" in err for err in errors), errors)

    def test_build_fails_on_missing_marker_symbol_or_object(self) -> None:
        self.kernel_path.write_bytes(b"\x7fKERNEL raphael-ios18-hello-module only")
        with self.assertRaises(manifest.ManifestError) as ctx:
            self._build()
        self.assertIn("raphael-ios18-extra-module", str(ctx.exception))
        self.kernel_path.write_bytes(
            b"\x7fKERNEL raphael-ios18-hello-module raphael-ios18-extra-module tail"
        )

        self.extra_obj.write_bytes(b"\x7fOBJ no symbol here")
        with self.assertRaises(manifest.ManifestError) as ctx:
            self._build()
        self.assertIn("link_check symbol 'raphael_extra_probe' not found", str(ctx.exception))
        self.extra_obj.write_bytes(b"\x7fOBJ _raphael_extra_probe\0")

        self.extra_obj.unlink()
        with self.assertRaises(manifest.ManifestError) as ctx:
            self._build()
        self.assertIn("missing module object for protocol/extra", str(ctx.exception))

        self.kernel_path.unlink()
        with self.assertRaises(manifest.ManifestError) as ctx:
            self._build()
        self.assertIn("missing kernel image", str(ctx.exception))

    def test_build_rejects_bad_inputs(self) -> None:
        with self.assertRaises(manifest.ManifestError):
            manifest.build_manifest(self.root, self.kernel_path, self.objects_dir, "short", BUILD_INFO)
        bad_info = dict(BUILD_INFO)
        bad_info.pop("runner")
        with self.assertRaises(manifest.ManifestError):
            manifest.build_manifest(self.root, self.kernel_path, self.objects_dir, GIT_COMMIT, bad_info)
        bad_info = dict(BUILD_INFO)
        bad_info["runner"] = "  "
        with self.assertRaises(manifest.ManifestError):
            manifest.build_manifest(self.root, self.kernel_path, self.objects_dir, GIT_COMMIT, bad_info)
        bad_info = dict(BUILD_INFO)
        bad_info["machine_config"] = "VMAPPLE"
        with self.assertRaises(manifest.ManifestError) as ctx:
            manifest.build_manifest(self.root, self.kernel_path, self.objects_dir, GIT_COMMIT, bad_info)
        self.assertIn("machine_config must be 'RAPHAEL'", str(ctx.exception))
        (self.root / "pins" / "xnu.toml").unlink()
        with self.assertRaises(manifest.ManifestError):
            self._build()

    def test_repository_manifest_build_smoke(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            objects = tmpdir / "objects"
            kernel_parts = [b"\x7fKERNEL"]
            for info in contract.enabled_module_specs(ROOT):
                symbol = info.data["link_check"]["symbol"]
                marker = info.data["link_check"]["marker"]
                for source_rel in info.data["sources"]:
                    obj = objects / contract.object_rel_path(info.path, source_rel)
                    obj.parent.mkdir(parents=True, exist_ok=True)
                    obj.write_bytes(f"\x7fOBJ _{symbol}\0".encode("utf-8"))
                kernel_parts.append(marker.encode("utf-8"))
            kernel = tmpdir / "kernel.macho"
            kernel.write_bytes(b" ".join(kernel_parts))
            out = tmpdir / "kernel-manifest.json"
            result = manifest.build_manifest(
                ROOT, kernel, objects, GIT_COMMIT, BUILD_INFO, output=out
            )
            self.assertEqual(manifest.validate_manifest(result, root=ROOT), [])
            self.assertEqual(result["build"]["machine_config"], "RAPHAEL")
            self.assertEqual(
                [m["path"] for m in result["modules"]],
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
            self.assertTrue(out.is_file())
            self.assertEqual(
                manifest.load_and_validate(out, root=ROOT), []
            )

    def test_cli_build_and_validate(self) -> None:
        out_file = self.root / "out" / "kernel-manifest.json"
        cmd = [
            sys.executable,
            str(MANIFEST_TOOL),
            "build",
            "--root",
            str(self.root),
            "--kernel",
            "out/kernel.macho",
            "--objects-dir",
            "kernel-ci/objects",
            "--output",
            str(out_file),
            "--git-commit",
            GIT_COMMIT,
            "--runner",
            BUILD_INFO["runner"],
            "--host-macos",
            BUILD_INFO["host_macos"],
            "--xcode-version",
            BUILD_INFO["xcode_version"],
            "--target-macos",
            BUILD_INFO["target_macos"],
            "--kernel-config",
            BUILD_INFO["kernel_config"],
            "--arch",
            BUILD_INFO["arch"],
            "--machine-config",
            BUILD_INFO["machine_config"],
        ]
        cp = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(cp.returncode, 0, msg=f"stdout={cp.stdout}\nstderr={cp.stderr}")
        self.assertTrue(out_file.is_file())
        cp = subprocess.run(
            [
                sys.executable,
                str(MANIFEST_TOOL),
                "validate",
                str(out_file),
                "--root",
                str(self.root),
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(cp.returncode, 0, cp.stderr)
        self.assertIn("kernel-manifest: OK", cp.stdout)

        bad = json.loads(out_file.read_text(encoding="utf-8"))
        bad["modules"][0]["link_check"]["marker_found"] = False
        out_file.write_text(json.dumps(bad), encoding="utf-8")
        cp = subprocess.run(
            [
                sys.executable,
                str(MANIFEST_TOOL),
                "validate",
                str(out_file),
                "--root",
                str(self.root),
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("FAIL:", cp.stderr)

    def test_profile_selection_build_and_validation(self) -> None:
        daily_objects = self._make_daily_objects()
        daily = manifest.build_manifest(
            self.root,
            self.kernel_path,
            daily_objects,
            GIT_COMMIT,
            BUILD_INFO,
            profile="daily",
        )
        self.assertEqual([m["path"] for m in daily["modules"]], ["common/hello"])
        self.assertEqual(
            manifest.validate_manifest(daily, root=self.root, profile="daily"), []
        )
        debug_errors = manifest.validate_manifest(daily, root=self.root, profile="debug")
        self.assertTrue(
            any("modules list does not match enabled modules" in err for err in debug_errors),
            debug_errors,
        )
        self.assertTrue(manifest.validate_manifest(daily, root=self.root))

        # The debug objects directory does not leak its extra module into a
        # daily-profile manifest.
        daily_with_shared_objects = manifest.build_manifest(
            self.root,
            self.kernel_path,
            self.objects_dir,
            GIT_COMMIT,
            BUILD_INFO,
            profile="daily",
        )
        self.assertEqual(
            [m["path"] for m in daily_with_shared_objects["modules"]],
            ["common/hello"],
        )

        debug = self._build()
        self.assertEqual(
            [m["path"] for m in debug["modules"]],
            ["common/hello", "protocol/extra"],
        )
        self.assertEqual(
            manifest.validate_manifest(debug, root=self.root, profile="debug"), []
        )
        self.assertEqual(manifest.validate_manifest(debug, root=self.root), [])
        daily_errors = manifest.validate_manifest(debug, root=self.root, profile="daily")
        self.assertTrue(
            any("modules list does not match enabled modules" in err for err in daily_errors),
            daily_errors,
        )

        # Daily and debug object directories are not interchangeable.
        with self.assertRaises(manifest.ManifestError) as ctx:
            manifest.build_manifest(
                self.root,
                self.kernel_path,
                daily_objects,
                GIT_COMMIT,
                BUILD_INFO,
                profile="debug",
            )
        self.assertIn("missing module object for protocol/extra", str(ctx.exception))
        with self.assertRaises(manifest.ManifestError) as ctx:
            manifest.build_manifest(
                self.root,
                self.kernel_path,
                self.objects_dir,
                GIT_COMMIT,
                BUILD_INFO,
                profile="bogus",
            )
        self.assertIn("unknown profile 'bogus'", str(ctx.exception))
        bogus_errors = manifest.validate_manifest(daily, root=self.root, profile="bogus")
        self.assertTrue(
            any("unknown profile 'bogus'" in err for err in bogus_errors), bogus_errors
        )

    def test_cli_build_and_validate_profile_selection(self) -> None:
        self._make_daily_objects()
        out_file = self.root / "out" / "daily-manifest.json"
        build_cmd = [
            sys.executable,
            str(MANIFEST_TOOL),
            "build",
            "--root",
            str(self.root),
            "--profile",
            "daily",
            "--kernel",
            "out/kernel.macho",
            "--objects-dir",
            "kernel-ci/daily-objects",
            "--output",
            str(out_file),
            "--git-commit",
            GIT_COMMIT,
            "--runner",
            BUILD_INFO["runner"],
            "--host-macos",
            BUILD_INFO["host_macos"],
            "--xcode-version",
            BUILD_INFO["xcode_version"],
            "--target-macos",
            BUILD_INFO["target_macos"],
            "--kernel-config",
            BUILD_INFO["kernel_config"],
            "--arch",
            BUILD_INFO["arch"],
            "--machine-config",
            BUILD_INFO["machine_config"],
        ]
        cp = subprocess.run(build_cmd, capture_output=True, text=True, timeout=60)
        self.assertEqual(cp.returncode, 0, msg=f"stdout={cp.stdout}\nstderr={cp.stderr}")
        data = json.loads(out_file.read_text(encoding="utf-8"))
        self.assertEqual([m["path"] for m in data["modules"]], ["common/hello"])

        validate_cmd = [
            sys.executable,
            str(MANIFEST_TOOL),
            "validate",
            str(out_file),
            "--root",
            str(self.root),
        ]
        ok = subprocess.run(
            validate_cmd + ["--profile", "daily"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertIn("kernel-manifest: OK", ok.stdout)
        bad = subprocess.run(
            validate_cmd + ["--profile", "debug"],
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(bad.returncode, 1)
        self.assertIn("FAIL: modules list does not match enabled modules", bad.stderr)
        default_bad = subprocess.run(
            validate_cmd, capture_output=True, text=True, timeout=60
        )
        self.assertEqual(default_bad.returncode, 1)


class KernelManifestMutationTest(unittest.TestCase):
    TEST_METHODS = (
        "KernelManifestTest.test_profile_selection_build_and_validation",
        "KernelManifestTest.test_cli_build_and_validate_profile_selection",
    )

    def _run_selected_tests(self, work: Path) -> subprocess.CompletedProcess[str]:
        env = dict(os.environ)
        env["RAPHAEL_KERNEL_MANIFEST_MUTATION_CHILD"] = "1"
        return subprocess.run(
            [
                sys.executable,
                str(work / "tests" / "test_kernel_manifest.py"),
                *self.TEST_METHODS,
            ],
            cwd=work,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def test_source_mutation_ignoring_profile_is_caught(self) -> None:
        source_text = MANIFEST_TOOL.read_text(encoding="utf-8")
        mutations = (
            (
                "build_manifest ignores profile",
                "    modules = MODULE_CONTRACT.enabled_module_specs(root, profile=profile)",
                "    modules = MODULE_CONTRACT.enabled_module_specs(root)",
            ),
            (
                "validate_manifest ignores profile",
                "        expected = MODULE_CONTRACT.enabled_module_specs(root, profile=profile)",
                "        expected = MODULE_CONTRACT.enabled_module_specs(root)",
            ),
        )
        for label, old, new in mutations:
            with self.subTest(mutation=label):
                self.assertEqual(source_text.count(old), 1, msg=label)
                with tempfile.TemporaryDirectory() as tmp:
                    work = Path(tmp)
                    (work / "kernel").mkdir(parents=True)
                    (work / "tests").mkdir(parents=True)
                    shutil.copy2(
                        ROOT / "kernel" / "module_contract.py",
                        work / "kernel" / "module_contract.py",
                    )
                    shutil.copy2(MANIFEST_TOOL, work / "kernel" / "manifest.py")
                    shutil.copy2(
                        ROOT / "tests" / "test_kernel_manifest.py",
                        work / "tests" / "test_kernel_manifest.py",
                    )
                    baseline = self._run_selected_tests(work)
                    self.assertEqual(baseline.returncode, 0, msg=baseline.stderr)
                    (work / "kernel" / "manifest.py").write_text(
                        source_text.replace(old, new, 1), encoding="utf-8"
                    )
                    mutated = self._run_selected_tests(work)
                    self.assertNotEqual(mutated.returncode, 0, msg=mutated.stderr)
                    self.assertIn("FAIL", mutated.stderr)


if __name__ == "__main__":
    unittest.main()
