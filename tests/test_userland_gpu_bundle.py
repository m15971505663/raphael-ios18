# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host-only tests for the B1 GPU plugin C header and deterministic bundle packer.

All builds happen inside tempfile.TemporaryDirectory(); no private SDK,
IPSW/rootfs image, network or Apple binary is read.  C compile checks use the
host C compiler on the freestanding contract header.
"""
from __future__ import annotations

import hashlib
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

REPO_ROOT = Path(__file__).resolve().parent.parent
HEADER_PATH = REPO_ROOT / "userland" / "gpu" / "include" / "mtl_plugin_contract.h"
PACK_SCRIPT = REPO_ROOT / "userland" / "gpu" / "pack_bundle.py"
CONTRACT_JSON = REPO_ROOT / "tests" / "gpu_ios18_spi_contract.json"

EXPECTED_ENTRY_NAMES = {
    "MTLCompilerCreate",
    "MTLCompilerDelete",
    "MTLCompilerBuildRequest",
    "MTLCompilerBuildRequestWithOptions",
    "MTLCompilerBuildRequestWithSerializedBitcode",
    "MTLCompilerReleaseReply",
}
EXPECTED_MACHO_NAMES = {"_" + name for name in EXPECTED_ENTRY_NAMES}
DEFAULT_BUNDLE_NAME = "RaphaelMetalPlugin"
DEFAULT_EXEC_NAME = "RaphaelMetalPlugin"
FIXTURE_BYTES = b"\x7fELFfake-host-fixture\x00\x01\x02"


def _host_c_compiler() -> str:
    for name in ("cc", "clang", "gcc"):
        path = shutil.which(name)
        if path:
            return path
    raise AssertionError("no host C compiler found (cc/clang/gcc)")


def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(PACK_SCRIPT), *args],
        capture_output=True,
        text=True,
        check=False,
    )


def _snapshot_tree(root: Path) -> dict[str, bytes | None]:
    snap: dict[str, bytes | None] = {}
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root).as_posix()
        if path.is_symlink():
            snap[rel] = ("symlink:" + os.readlink(path)).encode()
        elif path.is_dir():
            snap[rel + "/"] = None
        else:
            snap[rel] = path.read_bytes()
    return snap


class HeaderCompileTests(unittest.TestCase):
    def _compile_source(self, tmp: Path, name: str, code: str, *, link: bool = False):
        src = tmp / name
        src.write_text(code, encoding="utf-8")
        out = tmp / (src.stem + (".bin" if link else ".o"))
        cmd = [
            _host_c_compiler(),
            "-std=c11",
            "-ffreestanding",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-fno-builtin",
            "-Werror=incompatible-pointer-types",
            "-I",
            str(HEADER_PATH.parent),
            str(src),
        ]
        if link:
            cmd.extend(["-o", str(out)])
        else:
            cmd.extend(["-c", "-o", str(out)])
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        return proc, out

    def test_header_positive_compiles_types_and_path_rules(self):
        code = r"""
#include "mtl_plugin_contract.h"

static void *stub_create(const void *target_data, size_t size) {
    (void)target_data;
    (void)size;
    return (void *)0;
}

static void stub_delete(void *plugin) { (void)plugin; }

static void stub_release(void *plugin) { (void)plugin; }

static int stub_serialized(
    void *plugin,
    const void *key_bytes,
    size_t key_size,
    uint32_t flags_or_version,
    const void *bitcode,
    size_t bitcode_size,
    const void **binary,
    size_t *binary_size,
    const void **statistics,
    size_t *statistics_size,
    const void **compile_time,
    size_t *compile_time_size,
    const char **error) {
    (void)plugin;
    (void)key_bytes;
    (void)key_size;
    (void)flags_or_version;
    (void)bitcode;
    (void)bitcode_size;
    (void)binary;
    (void)binary_size;
    (void)statistics;
    (void)statistics_size;
    (void)compile_time;
    (void)compile_time_size;
    (void)error;
    return 0;
}

_Static_assert(
    _Generic(&stub_create, mtl_compiler_create_fn: 1, default: 0),
    "mtl_compiler_create_fn signature mismatch");
_Static_assert(
    _Generic(&stub_delete, mtl_compiler_delete_fn: 1, default: 0),
    "mtl_compiler_delete_fn signature mismatch");
_Static_assert(
    _Generic(&stub_release, mtl_compiler_release_reply_fn: 1, default: 0),
    "mtl_compiler_release_reply_fn must be single-argument");
_Static_assert(
    _Generic(&stub_serialized, mtl_compiler_build_serialized_fn: 1, default: 0),
    "mtl_compiler_build_serialized_fn must have 13 matching parameters");

static mtl_compiler_create_fn typed_create = stub_create;
static mtl_compiler_delete_fn typed_delete = stub_delete;
static mtl_compiler_release_reply_fn typed_release = stub_release;
static mtl_compiler_build_serialized_fn typed_serialized = stub_serialized;

int main(void) {
    (void)typed_create;
    (void)typed_delete;
    (void)typed_release;
    (void)typed_serialized;
    if (!mtl_compiler_plugin_path_allowed("/System/Library/Extensions/Foo.bundle")) return 1;
    if (!mtl_compiler_plugin_path_allowed("/System/Library/PrivateFrameworks/AGX.framework")) return 2;
    if (mtl_compiler_plugin_path_allowed("/System/Library/Extensions/../Foo.bundle")) return 3;
    if (mtl_compiler_plugin_path_allowed("/System/Library/Extensions/a/../b.bundle")) return 4;
    if (mtl_compiler_plugin_path_allowed("/System/Library/Extensions/Foo.dylib")) return 5;
    if (mtl_compiler_plugin_path_allowed("/tmp/Foo.bundle")) return 6;
    if (mtl_compiler_plugin_path_allowed("")) return 7;
    if (mtl_compiler_plugin_path_allowed((const char *)0)) return 8;
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            proc, out = self._compile_source(tmp, "positive.c", code, link=True)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            run = subprocess.run([str(out)], capture_output=True, text=True, check=False)
            self.assertEqual(run.returncode, 0, f"path validator returned {run.returncode}")

    def test_header_static_contract_text(self):
        text = HEADER_PATH.read_text(encoding="utf-8")
        lines = text.splitlines()
        self.assertEqual(lines[0], "/* SPDX-License-Identifier: BSD-2-Clause-Patent */")
        self.assertNotIn("MTL4", text)
        for forbidden in ("chipID", "chip_id", "serviceFlags", "openGLServiceFlags"):
            self.assertNotIn(forbidden, text)
        self.assertNotIn("#include <objc", text)
        includes = set(re.findall(r"^\s*#\s*include\s*<([^>]+)>", text, re.M))
        self.assertEqual(includes, {"stddef.h", "stdint.h"})
        self.assertNotIn('#include "', text)

        for marker in (
            '"IOAcceleratorES"',
            '"MetalPluginName"',
            '"MetalPluginClassName"',
            '"/System/Library/Extensions/"',
            '"/System/Library/PrivateFrameworks/"',
            '".framework"',
            '".bundle"',
            '"initWithAcceleratorPort:"',
            '"initWithAcceleratorPort:options:"',
            "#define MTL_COMPILER_PLUGIN_DLOPEN_MODE 5",
            "#define MTL_PLUGIN_DEVICE_INIT_SELECTOR \"initWithAcceleratorPort:\"",
        ):
            self.assertIn(marker, text)

        for macro, value in (
            ("MTL_COMPILER_ENTRY_CREATE", "MTLCompilerCreate"),
            ("MTL_COMPILER_ENTRY_DELETE", "MTLCompilerDelete"),
            ("MTL_COMPILER_ENTRY_BUILD_REQUEST", "MTLCompilerBuildRequest"),
            ("MTL_COMPILER_ENTRY_BUILD_REQUEST_WITH_OPTIONS", "MTLCompilerBuildRequestWithOptions"),
            ("MTL_COMPILER_ENTRY_BUILD_REQUEST_SERIALIZED", "MTLCompilerBuildRequestWithSerializedBitcode"),
            ("MTL_COMPILER_ENTRY_RELEASE_REPLY", "MTLCompilerReleaseReply"),
        ):
            self.assertRegex(text, rf'#define {macro} "{re.escape(value)}"')

        for line in lines:
            if "typedef" in line:
                self.assertNotIn("MTLCompilerBuildRequest", line)
                self.assertNotIn("BuildRequestWithOptions", line)
        self.assertIsNone(re.search(r"#define\s+\w*(?:SERVICE_FLAGS|serviceFlags)\b", text))

        for typedef_name in (
            "mtl_compiler_create_fn",
            "mtl_compiler_delete_fn",
            "mtl_compiler_release_reply_fn",
            "mtl_compiler_build_serialized_fn",
        ):
            self.assertIn(typedef_name, text)

    def test_contract_entry_names_match_json(self):
        contract = json.loads(CONTRACT_JSON.read_text(encoding="utf-8"))
        json_names = set()
        for fn in contract["functions"].values():
            name = fn.get("name") if isinstance(fn, dict) else None
            if isinstance(name, str) and name.startswith("_MTLCompiler"):
                json_names.add(name)
        self.assertEqual(json_names, EXPECTED_MACHO_NAMES)

        header_text = HEADER_PATH.read_text(encoding="utf-8")
        entry_names = set(re.findall(r'#define MTL_COMPILER_ENTRY_\w+ "([^"]+)"', header_text))
        self.assertEqual(entry_names, EXPECTED_ENTRY_NAMES)
        self.assertEqual(entry_names, {name[1:] for name in json_names})
        symbol_names = set(re.findall(r'#define MTL_COMPILER_SYMBOL_\w+ "([^"]+)"', header_text))
        self.assertEqual(symbol_names, json_names)

    def test_negative_c_two_arg_release_reply_rejected(self):
        code = r"""
#include "mtl_plugin_contract.h"
static void bad_release(void *plugin, void *unused) {
    (void)plugin;
    (void)unused;
}
int main(void) {
    mtl_compiler_release_reply_fn target = bad_release;
    (void)target;
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmpdir:
            proc, _ = self._compile_source(Path(tmpdir), "neg_release.c", code)
            self.assertNotEqual(proc.returncode, 0, "two-arg release reply was accepted")

    def test_negative_c_twelve_param_serialized_rejected(self):
        code = r"""
#include "mtl_plugin_contract.h"
static int bad_serialized(
    void *plugin,
    const void *key_bytes,
    size_t key_size,
    uint32_t flags_or_version,
    const void *bitcode,
    size_t bitcode_size,
    const void **binary,
    size_t *binary_size,
    const void **statistics,
    size_t *statistics_size,
    const void **compile_time,
    const char **error) {
    (void)plugin; (void)key_bytes; (void)key_size; (void)flags_or_version;
    (void)bitcode; (void)bitcode_size; (void)binary; (void)binary_size;
    (void)statistics; (void)statistics_size; (void)compile_time; (void)error;
    return 0;
}
int main(void) {
    mtl_compiler_build_serialized_fn target = bad_serialized;
    (void)target;
    return 0;
}
"""
        with tempfile.TemporaryDirectory() as tmpdir:
            proc, _ = self._compile_source(Path(tmpdir), "neg_serialized.c", code)
            self.assertNotEqual(proc.returncode, 0, "12-param serialized function was accepted")

    def test_negative_c_undefined_build_options_typedef_rejected(self):
        code = r"""
#include "mtl_plugin_contract.h"
static mtl_compiler_build_request_with_options_fn missing_symbol;
int main(void) {
    return missing_symbol == (mtl_compiler_build_request_with_options_fn)0 ? 0 : 0;
}
"""
        with tempfile.TemporaryDirectory() as tmpdir:
            proc, _ = self._compile_source(Path(tmpdir), "neg_options_typedef.c", code)
            self.assertNotEqual(proc.returncode, 0, "undefined BuildRequestWithOptions typedef compiled")


class BundleTests(unittest.TestCase):
    @staticmethod
    def _write_fixture(root: Path, name: str = DEFAULT_EXEC_NAME, data: bytes = FIXTURE_BYTES) -> Path:
        input_dir = root / "input"
        input_dir.mkdir(exist_ok=True)
        path = input_dir / name
        path.write_bytes(data)
        return path

    def _build_ok(self, tmp: Path, *, name: str = DEFAULT_BUNDLE_NAME, extra: tuple[str, ...] = (), out_dir: str = "out"):
        executable = self._write_fixture(tmp)
        out = tmp / out_dir
        proc = _run_cli(
            "build",
            "--bundle-name",
            name,
            "--executable",
            str(executable),
            "--output-dir",
            str(out),
            *extra,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return out / f"{name}.bundle", out / f"{name}.bundle.manifest.json"

    def _assert_fail(self, proc: subprocess.CompletedProcess[str], expected_fragment: str | None = None):
        combined = proc.stdout + proc.stderr
        self.assertNotEqual(proc.returncode, 0, combined)
        self.assertIn("FAIL", combined)
        if expected_fragment is not None:
            self.assertIn(expected_fragment, combined)

    def _rewrite_plist(self, bundle: Path, mutate):
        plist_path = bundle / "Info.plist"
        info = plistlib.loads(plist_path.read_bytes())
        mutate(info)
        plist_path.write_bytes(plistlib.dumps(info, fmt=plistlib.FMT_XML, sort_keys=True))

    def test_build_default_layout_and_verify(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            bundle, manifest_path = self._build_ok(tmp)
            self.assertEqual(sorted(p.name for p in bundle.iterdir()), ["Info.plist", DEFAULT_EXEC_NAME])
            self.assertEqual((bundle / DEFAULT_EXEC_NAME).read_bytes(), FIXTURE_BYTES)
            self.assertTrue(manifest_path.is_file())
            self.assertEqual(manifest_path.parent, bundle.parent)
            self.assertNotIn(manifest_path, list(bundle.iterdir()))

            info = plistlib.loads((bundle / "Info.plist").read_bytes())
            self.assertEqual(
                set(info),
                {
                    "CFBundleName",
                    "CFBundleIdentifier",
                    "CFBundleExecutable",
                    "CFBundlePackageType",
                    "CFBundleVersion",
                    "CFBundleShortVersionString",
                },
            )
            self.assertEqual(info["CFBundleName"], DEFAULT_BUNDLE_NAME)
            self.assertEqual(info["CFBundleIdentifier"], "org.raphael.gpu.raphaelmetalplugin")
            self.assertEqual(info["CFBundleExecutable"], DEFAULT_EXEC_NAME)
            self.assertEqual(info["CFBundlePackageType"], "BNDL")
            self.assertEqual(info["CFBundleVersion"], "1.0")
            self.assertEqual(info["CFBundleShortVersionString"], "1.0")
            self.assertNotIn("NSPrincipalClass", info)
            self.assertNotIn("MetalPluginName", info)
            self.assertNotIn("MetalPluginClassName", info)

            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(manifest["schema"], "raphael-ios18-gpu-bundle-manifest-v1")
            self.assertEqual(manifest["bundle_name"], DEFAULT_BUNDLE_NAME)
            info_digest = hashlib.sha256((bundle / "Info.plist").read_bytes()).hexdigest()
            exec_digest = hashlib.sha256(FIXTURE_BYTES).hexdigest()
            self.assertEqual(manifest["info_plist_sha256"], info_digest)
            self.assertEqual(
                manifest["files"],
                sorted(
                    [
                        {"path": "Info.plist", "size": (bundle / "Info.plist").stat().st_size, "sha256": info_digest},
                        {"path": DEFAULT_EXEC_NAME, "size": len(FIXTURE_BYTES), "sha256": exec_digest},
                    ],
                    key=lambda item: item["path"],
                ),
            )
            text = manifest_path.read_text(encoding="utf-8")
            self.assertNotIn(str(tmp), text)
            self.assertNotIn(str(REPO_ROOT), text)

            verify = _run_cli("verify", "--bundle", str(bundle))
            self.assertEqual(verify.returncode, 0, verify.stderr)

    def test_build_principal_class_and_overrides(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            bundle, manifest_path = self._build_ok(
                tmp,
                extra=(
                    "--principal-class",
                    "RaphaelMetalDevice",
                    "--bundle-id",
                    "com.example.raphael.gpu",
                    "--version",
                    "2.3.4",
                ),
            )
            info = plistlib.loads((bundle / "Info.plist").read_bytes())
            self.assertEqual(info["NSPrincipalClass"], "RaphaelMetalDevice")
            self.assertEqual(info["CFBundleIdentifier"], "com.example.raphael.gpu")
            self.assertEqual(info["CFBundleVersion"], "2.3.4")
            self.assertEqual(info["CFBundleShortVersionString"], "2.3.4")
            verify = _run_cli("verify", "--bundle", str(bundle), "--manifest", str(manifest_path))
            self.assertEqual(verify.returncode, 0, verify.stderr)

    def test_build_deterministic_across_output_dirs(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            out1, manifest1 = self._build_ok(tmp, out_dir="out1")
            out2, manifest2 = self._build_ok(tmp, out_dir="out2")
            self.assertEqual(_snapshot_tree(out1), _snapshot_tree(out2))
            self.assertEqual(manifest1.read_bytes(), manifest2.read_bytes())
            self.assertEqual(
                (out1 / "Info.plist").read_bytes(),
                (out2 / "Info.plist").read_bytes(),
            )

    def test_verify_no_manifest_structure_only(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            bundle, manifest_path = self._build_ok(tmp)
            manifest_path.unlink()
            structure_only = _run_cli("verify", "--bundle", str(bundle), "--no-manifest")
            self.assertEqual(structure_only.returncode, 0, structure_only.stderr)
            default_verify = _run_cli("verify", "--bundle", str(bundle))
            self._assert_fail(default_verify, "manifest")

    # --- negative build cases ------------------------------------------------

    def test_negative_build_bundle_name_with_slash(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            executable = self._write_fixture(tmp)
            proc = _run_cli(
                "build",
                "--bundle-name",
                "bad/name",
                "--executable",
                str(executable),
                "--output-dir",
                str(tmp / "out"),
            )
            self._assert_fail(proc, "bundle-name")

    def test_negative_build_bundle_name_with_dotdot(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            executable = self._write_fixture(tmp)
            proc = _run_cli(
                "build",
                "--bundle-name",
                "bad..name",
                "--executable",
                str(executable),
                "--output-dir",
                str(tmp / "out"),
            )
            self._assert_fail(proc, "bundle-name")

    def test_negative_build_invalid_principal_class(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            executable = self._write_fixture(tmp)
            proc = _run_cli(
                "build",
                "--bundle-name",
                DEFAULT_BUNDLE_NAME,
                "--executable",
                str(executable),
                "--output-dir",
                str(tmp / "out"),
                "--principal-class",
                "1BadClass",
            )
            self._assert_fail(proc, "principal-class")

    def test_negative_build_invalid_executable_name(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            executable = self._write_fixture(tmp, name="bad name")
            proc = _run_cli(
                "build",
                "--bundle-name",
                DEFAULT_BUNDLE_NAME,
                "--executable",
                str(executable),
                "--output-dir",
                str(tmp / "out"),
            )
            self._assert_fail(proc, "executable file name")

    def test_negative_build_empty_executable(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            executable = self._write_fixture(tmp, data=b"")
            proc = _run_cli(
                "build",
                "--bundle-name",
                DEFAULT_BUNDLE_NAME,
                "--executable",
                str(executable),
                "--output-dir",
                str(tmp / "out"),
            )
            self._assert_fail(proc, "empty")

    def test_negative_build_existing_output_rejected(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            self._build_ok(tmp)
            executable = tmp / "input" / DEFAULT_EXEC_NAME
            proc = _run_cli(
                "build",
                "--bundle-name",
                DEFAULT_BUNDLE_NAME,
                "--executable",
                str(executable),
                "--output-dir",
                str(tmp / "out"),
            )
            self._assert_fail(proc, "already exists")

    # --- negative verify cases -----------------------------------------------

    def test_negative_verify_plist_metal_plugin_name_key(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            bundle, _ = self._build_ok(tmp)
            self._rewrite_plist(bundle, lambda info: info.__setitem__("MetalPluginName", "Evil"))
            proc = _run_cli("verify", "--bundle", str(bundle))
            self._assert_fail(proc, "MetalPluginName")

    def test_negative_verify_plist_metal_plugin_class_name_key(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            bundle, _ = self._build_ok(tmp)
            self._rewrite_plist(bundle, lambda info: info.__setitem__("MetalPluginClassName", "EvilClass"))
            proc = _run_cli("verify", "--bundle", str(bundle))
            self._assert_fail(proc, "MetalPluginClassName")

    def test_negative_verify_tampered_executable_with_manifest(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            bundle, _ = self._build_ok(tmp)
            (bundle / DEFAULT_EXEC_NAME).write_bytes(FIXTURE_BYTES + b"tamper")
            proc = _run_cli("verify", "--bundle", str(bundle))
            self._assert_fail(proc, "mismatch")

    def test_negative_verify_deleted_executable(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            bundle, _ = self._build_ok(tmp)
            (bundle / DEFAULT_EXEC_NAME).unlink()
            proc = _run_cli("verify", "--bundle", str(bundle))
            self._assert_fail(proc, "missing")

    def test_negative_verify_extra_file(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            bundle, _ = self._build_ok(tmp)
            (bundle / "extra.txt").write_text("unexpected", encoding="utf-8")
            proc = _run_cli("verify", "--bundle", str(bundle))
            self._assert_fail(proc, "extra")

    def test_negative_verify_non_bndl_package_type(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            bundle, _ = self._build_ok(tmp)
            self._rewrite_plist(bundle, lambda info: info.__setitem__("CFBundlePackageType", "EXEC"))
            proc = _run_cli("verify", "--bundle", str(bundle))
            self._assert_fail(proc, "CFBundlePackageType")

    def test_negative_verify_missing_manifest(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            bundle, manifest_path = self._build_ok(tmp)
            manifest_path.unlink()
            proc = _run_cli("verify", "--bundle", str(bundle))
            self._assert_fail(proc, "manifest")

    def test_negative_verify_symlink_in_bundle(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            bundle, _ = self._build_ok(tmp)
            os.symlink("Info.plist", bundle / "evil")
            proc = _run_cli("verify", "--bundle", str(bundle))
            self._assert_fail(proc, "symlink")

    def test_negative_verify_subdirectory_in_bundle(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            bundle, _ = self._build_ok(tmp)
            (bundle / "subdir").mkdir()
            proc = _run_cli("verify", "--bundle", str(bundle))
            self._assert_fail(proc, "subdirectories")

    def test_negative_verify_invalid_principal_class_in_plist(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            bundle, _ = self._build_ok(tmp)
            self._rewrite_plist(bundle, lambda info: info.__setitem__("NSPrincipalClass", "Bad-Class"))
            proc = _run_cli("verify", "--bundle", str(bundle))
            self._assert_fail(proc, "NSPrincipalClass")

    def test_negative_verify_modified_plist_manifest_hash(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            bundle, _ = self._build_ok(tmp)
            self._rewrite_plist(bundle, lambda info: info.__setitem__("CFBundleIdentifier", "org.raphael.gpu.changed"))
            proc = _run_cli("verify", "--bundle", str(bundle))
            self._assert_fail(proc, "info_plist_sha256")


if __name__ == "__main__":
    unittest.main()
