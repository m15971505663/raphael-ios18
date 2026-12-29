# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host tests for the QEMU guest rootfs assembler and toolchain manifest.

These tests catch:
  - job/BuildManifest validation gaps (missing/extra keys, unsafe paths,
    inconsistent components, missing zip members);
  - raw APFS extraction/AEA dispatch and NXSB magic checks;
  - guest tree copy metadata regressions (mode/owner, symlink, hardlink,
    Mach-O PAC rewrite + re-sign invocation, stats/result schema);
  - failure handling/unmount/error-result propagation;
  - toolchain pin/Dockerfile drift and toolchain hash validation.
"""
from __future__ import annotations

import contextlib
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import plistlib
import stat
import struct
import subprocess
import sys
import tempfile
import tomllib
import types
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "image") not in sys.path:
    sys.path.insert(0, str(ROOT / "image"))
GUEST = ROOT / "image" / "vm" / "guest_assemble.py"
TOOLCHAIN = ROOT / "image" / "vm" / "build_toolchain.py"
FIRSTBOOT = ROOT / "image" / "firstboot.py"
DOCKERFILE = ROOT / "image" / "vm" / "Dockerfile"
PIN_FILE = ROOT / "pins" / "tooling.toml"
VM_INIT = ROOT / "image" / "vm" / "vm_init.sh"


def _load(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


guest = _load("raphael_image_guest_tests", GUEST)
toolchain = _load("raphael_image_toolchain_tests", TOOLCHAIN)
firstboot = _load("raphael_image_firstboot_for_guest_tests", FIRSTBOOT)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _raw_apfs(payload: bytes = b"apfs") -> bytes:
    data = bytearray(max(64, len(payload)))
    data[32:36] = b"NXSB"
    data[36:36 + len(payload)] = payload
    return bytes(data)


def _build_manifest(components: dict[str, str], *, second: dict[str, str] | None = None) -> bytes:
    def identity(paths: dict[str, str], product: str = "18.7.8") -> dict:
        manifest = {}
        for key, path in paths.items():
            manifest[key] = {"Info": {"Path": path}}
        return {
            "Ap,ProductType": "iPhone11,8",
            "Ap,OSLongVersion": "22.8.352.0.0,0",
            "Manifest": manifest,
        }

    doc = {
        "ProductVersion": "18.7.8",
        "ProductBuildVersion": "22H352",
        "SupportedProductTypes": ["iPhone11,8"],
        "BuildIdentities": [
            identity(components),
            identity(second if second is not None else components),
        ],
    }
    return plistlib.dumps(doc, fmt=plistlib.FMT_XML, sort_keys=True)


COMPONENTS = {
    "OS": "094-31934-020.dmg.aea",
    "Cryptex1,SystemOS": "094-32062-020.dmg.aea",
    "Cryptex1,AppOS": "094-32850-020.dmg",
}


def _make_ipsw(path: Path, *, raw_components: bool = False, extra: dict[str, bytes] | None = None, manifest_bytes: bytes | None = None, omit: str | None = None) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    paths = dict(COMPONENTS)
    if raw_components:
        for key, value in list(paths.items()):
            paths[key] = value[:-len(".aea")] if value.endswith(".aea") else value
    if manifest_bytes is None:
        manifest_bytes = _build_manifest(paths)
    files["BuildManifest.plist"] = manifest_bytes
    for key, member in paths.items():
        if omit == key:
            continue
        files[member] = _raw_apfs(key.encode())
    if extra:
        files.update(extra)
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as archive:
        for name in sorted(files):
            archive.writestr(name, files[name])
    return files


def _make_macho_with_retab(filetype: int = 2) -> bytes:
    # Minimal thin 64-bit arm64e Mach-O with one instruction section containing
    # retab (0xD65F0FFF) and an LC_CODE_SIGNATURE pointing at a fake blob.
    code = struct.pack("<I", 0xD65F0FFF)
    code_offset = 0x400
    sig_offset = code_offset + len(code)
    sig = b"\xfa\xde\x0c\xc0" + b"\0" * 12
    sect = bytearray(80)
    sect[0:16] = b"__text".ljust(16, b"\0")
    sect[16:32] = b"__TEXT".ljust(16, b"\0")
    struct.pack_into("<QQ", sect, 32, 0x100000000, len(code))
    struct.pack_into("<I", sect, 48, code_offset)
    struct.pack_into("<I", sect, 64, 0x80000400)
    seg_size = 72 + 80
    seg = bytearray(seg_size)
    struct.pack_into("<II", seg, 0, 0x19, seg_size)
    seg[8:24] = b"__TEXT".ljust(16, b"\0")
    struct.pack_into("<QQQQ", seg, 24, 0x100000000, 0x1000000, 0, sig_offset + len(sig))
    struct.pack_into("<II", seg, 56, 7, 7)
    struct.pack_into("<II", seg, 64, 1, 0)
    seg[72:152] = sect
    sig_cmd = struct.pack("<IIII", 0x1D, 16, sig_offset, len(sig))
    cmds = bytes(seg) + sig_cmd
    header = struct.pack(
        "<IIIIIIII",
        0xFEEDFACF,
        0x0100000C,
        0x80000002,
        filetype,
        2,
        len(cmds),
        0x200085,
        0,
    )
    data = bytearray(sig_offset + len(sig))
    data[: len(header)] = header
    data[32:32 + len(cmds)] = cmds
    data[code_offset:code_offset + len(code)] = code
    data[sig_offset:sig_offset + len(sig)] = sig
    return bytes(data)


FAKE_LDID = r'''#!__PYTHON__
import json
import sys
from pathlib import Path
args = sys.argv[1:]
log = Path(__file__).with_name("ldid-calls.jsonl")
with log.open("a", encoding="utf-8") as handle:
    handle.write(json.dumps(args) + "\n")
if args[:1] == ["-e"]:
    sys.exit(0)
if args[:1] == ["-Cadhoc"]:
    sys.exit(0)
sys.exit(9)
'''


class GuestPureFunctionTest(unittest.TestCase):
    def test_load_job_validation(self) -> None:
        valid = {
            "schema_version": 1,
            "ipsw_name": "input.ipsw",
            "ipsw_sha256": "a" * 64,
            "ipsw_size": 123,
            "volume_label": "raphael",
            "root_image_bytes": 4096,
            "root_device": "/dev/vda",
            "scratch_device": "/dev/vdb",
            "key_pem": "aea-key.pem",
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "job.json"
            path.write_text(json.dumps(valid), encoding="utf-8")
            self.assertEqual(guest._load_job(path), valid)
            bad_cases = []
            for mutate in (
                lambda j: j.__setitem__("schema_version", 2),
                lambda j: j.pop("ipsw_name"),
                lambda j: j.__setitem__("extra", 1),
                lambda j: j.__setitem__("ipsw_name", "../x"),
                lambda j: j.__setitem__("ipsw_sha256", "bad"),
                lambda j: j.__setitem__("ipsw_size", 0),
                lambda j: j.__setitem__("volume_label", "bad label"),
                lambda j: j.__setitem__("root_device", "/tmp/x"),
                lambda j: j.__setitem__("key_pem", "../key"),
            ):
                bad = dict(valid)
                mutate(bad)
                bad_cases.append(bad)
            for index, bad in enumerate(bad_cases):
                path.write_text(json.dumps(bad), encoding="utf-8")
                with self.subTest(index=index):
                    with self.assertRaises(guest.GuestAssemblyError):
                        guest._load_job(path)
            path.write_text("{bad json", encoding="utf-8")
            with self.assertRaises(guest.GuestAssemblyError):
                guest._load_job(path)
            with self.assertRaises(guest.GuestAssemblyError):
                guest._load_job(Path(tmp) / "missing.json")

    def test_parse_build_manifest_success_and_failures(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ipsw = Path(tmp) / "s.ipsw"
            _make_ipsw(ipsw)
            with zipfile.ZipFile(ipsw) as archive:
                build, paths = guest._parse_build_manifest(archive)
            self.assertEqual(build["product_version"], "18.7.8")
            self.assertEqual(build["product_build"], "22H352")
            self.assertEqual(build["product_type"], "iPhone11,8")
            self.assertEqual(paths, COMPONENTS)
            # Inconsistent paths across identities fail.
            ipsw2 = Path(tmp) / "inconsistent.ipsw"
            alt = dict(COMPONENTS)
            alt["OS"] = "other.dmg.aea"
            manifest = _build_manifest(COMPONENTS, second=alt)
            _make_ipsw(ipsw2, manifest_bytes=manifest, extra={"other.dmg.aea": _raw_apfs()})
            with zipfile.ZipFile(ipsw2) as archive:
                with self.assertRaises(guest.GuestAssemblyError) as ctx:
                    guest._parse_build_manifest(archive)
                self.assertIn("inconsistent", str(ctx.exception))
            # Missing required component fails.
            ipsw3 = Path(tmp) / "missing.ipsw"
            missing = {k: v for k, v in COMPONENTS.items() if k != "Cryptex1,AppOS"}
            _make_ipsw(ipsw3, manifest_bytes=_build_manifest(missing))
            with zipfile.ZipFile(ipsw3) as archive:
                with self.assertRaises(guest.GuestAssemblyError) as ctx:
                    guest._parse_build_manifest(archive)
                self.assertIn("missing required component", str(ctx.exception))
            # Manifest reference to an absent member fails similarly.
            ipsw3b = Path(tmp) / "missing-member.ipsw"
            _make_ipsw(ipsw3b, omit="Cryptex1,AppOS")
            with zipfile.ZipFile(ipsw3b) as archive:
                with self.assertRaises(guest.GuestAssemblyError) as ctx:
                    guest._parse_build_manifest(archive)
                self.assertIn("missing member", str(ctx.exception))
            # Unsafe path / missing member member fails.
            for bad_path in ("../evil.dmg", "/abs.dmg.aea", "a/b/../c.dmg"):
                ipsw_bad = Path(tmp) / f"bad-{abs(hash(bad_path))}.ipsw"
                paths = dict(COMPONENTS)
                paths["OS"] = bad_path
                _make_ipsw(ipsw_bad, manifest_bytes=_build_manifest(paths))
                with zipfile.ZipFile(ipsw_bad) as archive:
                    with self.assertRaises(guest.GuestAssemblyError):
                        guest._parse_build_manifest(archive)
            ipsw4 = Path(tmp) / "nomanifest.ipsw"
            with zipfile.ZipFile(ipsw4, "w") as archive:
                archive.writestr("x", b"y")
            with zipfile.ZipFile(ipsw4) as archive:
                with self.assertRaises(guest.GuestAssemblyError) as ctx:
                    guest._parse_build_manifest(archive)
                self.assertIn("BuildManifest.plist", str(ctx.exception))

    def test_extract_apfs_raw_plain_and_aea_dispatch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ipsw = root / "s.ipsw"
            _make_ipsw(ipsw, raw_components=True)
            raw_path = root / "out.raw"
            with zipfile.ZipFile(ipsw) as archive:
                info = guest._extract_apfs_raw(archive, "094-31934-020.dmg", raw_path, None)
            self.assertEqual(info["source_format"], "raw-apfs")
            self.assertEqual(info["raw_size"], raw_path.stat().st_size)
            self.assertEqual(info["raw_sha256"], _sha256(raw_path.read_bytes()))
            # Non-APFS magic rejected.
            bad_zip = root / "bad.zip"
            with zipfile.ZipFile(bad_zip, "w") as archive:
                archive.writestr("bad.dmg", b"not apfs")
            with zipfile.ZipFile(bad_zip) as archive:
                with self.assertRaises(guest.GuestAssemblyError) as ctx:
                    guest._extract_apfs_raw(archive, "bad.dmg", raw_path, None)
                self.assertIn("NXSB", str(ctx.exception))
            # AEA without key rejected.
            ipsw_aea = root / "aea.ipsw"
            _make_ipsw(ipsw_aea)
            with zipfile.ZipFile(ipsw_aea) as archive:
                with self.assertRaises(guest.GuestAssemblyError) as ctx:
                    guest._extract_apfs_raw(archive, "094-31934-020.dmg.aea", raw_path, None)
                self.assertIn("key PEM", str(ctx.exception))
            # AEA dispatch uses aea.decrypt_stream stats.
            original = guest.aea.decrypt_stream

            def fake_decrypt(stream, out_path, pem):
                data = stream.read()
                out_path.write_bytes(_raw_apfs(b"decrypted:" + data))
                return types.SimpleNamespace(
                    compression="e",
                    checksum="sha256",
                    clusters=2,
                    compressed_segments=3,
                    stored_segments=1,
                    padding_bytes=4,
                )

            guest.aea.decrypt_stream = fake_decrypt
            try:
                with zipfile.ZipFile(ipsw_aea) as archive:
                    info = guest._extract_apfs_raw(
                        archive, "094-31934-020.dmg.aea", raw_path, b"key-bytes"
                    )
            finally:
                guest.aea.decrypt_stream = original
            self.assertEqual(info["source_format"], "aea")
            self.assertEqual(info["aea"]["clusters"], 2)
            self.assertEqual(info["aea"]["compression"], "e")
            self.assertEqual(info["raw_sha256"], _sha256(raw_path.read_bytes()))


class _FakeMount:
    sources: list[Path] = []
    fail_index: int | None = None
    calls: int = 0

    def __init__(self, image_path: Path, mountpoint: Path, log_path: Path) -> None:
        self.image_path = image_path
        self.mountpoint = mountpoint
        self.log_path = log_path
        self.index = _FakeMount.calls
        _FakeMount.calls += 1

    def __enter__(self) -> "_FakeMount":
        if _FakeMount.fail_index is not None and self.index == _FakeMount.fail_index:
            raise guest.GuestAssemblyError("simulated apfs mount failure")
        source = _FakeMount.sources[self.index]
        self.mountpoint = source
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None


class GuestAssemblePipelineTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.ipsw_mount = self.base / "ipsw"
        self.root_mount = self.base / "rootmnt"
        self.scratch_mount = self.base / "scratchmnt"
        self.apfs_mount = self.base / "apfsmnt"
        for path in (self.ipsw_mount, self.root_mount, self.scratch_mount, self.apfs_mount):
            path.mkdir()
        self.ipsw = self.ipsw_mount / "input.ipsw"
        _make_ipsw(self.ipsw, raw_components=True)
        self.ipsw_bytes = self.ipsw.read_bytes()
        self.workspace = self.base / "workspace"
        self.workspace.mkdir()
        self.job_path = self.workspace / "vm-job.json"
        job = {
            "schema_version": 1,
            "ipsw_name": "input.ipsw",
            "ipsw_sha256": _sha256(self.ipsw_bytes),
            "ipsw_size": len(self.ipsw_bytes),
            "volume_label": "raphael",
            "root_image_bytes": 4096,
            "root_device": "/dev/vda",
            "scratch_device": "/dev/vdb",
            "key_pem": None,
        }
        self.job_path.write_text(json.dumps(job), encoding="utf-8")
        # Fake source APFS trees.
        self.sources = []
        for index, name in enumerate(("OS", "SystemOS", "AppOS")):
            src = self.base / f"apfs-{name}" / "root"
            src.mkdir(parents=True)
            if name == "OS":
                (src / "sbin").mkdir(mode=0o755)
                bom = _make_macho_with_retab()
                (src / "sbin" / "testbin").write_bytes(bom)
                os.chmod(src / "sbin" / "testbin", 0o755)
                (src / "sbin" / "launchd").write_bytes(b"#!/bin/sh\n")
                os.chmod(src / "sbin" / "launchd", 0o755)
                (src / "System" / "Library" / "Extensions" / "Test.kext").mkdir(parents=True)
                kext = _make_macho_with_retab(filetype=11)
                (src / "System" / "Library" / "Extensions" / "Test.kext" / "Test").write_bytes(kext)
                os.chmod(src / "System" / "Library" / "Extensions" / "Test.kext" / "Test", 0o755)
                (src / "private").mkdir(mode=0o755)
                (src / "private" / "etc").mkdir(mode=0o755)
                (src / "private" / "etc" / "hello.txt").write_text("hello\n", encoding="utf-8")
                os.chmod(src / "private" / "etc" / "hello.txt", 0o640)
                os.link(src / "private" / "etc" / "hello.txt", src / "private" / "etc" / "hello-link.txt")
                os.symlink("private/etc", src / "etc")
                (src / "private" / "var").mkdir(mode=0o755)
                (src / "private" / "var" / "tmp").mkdir(mode=0o1777)
                os.chmod(src / "private" / "var" / "tmp", 0o1777)
            elif name == "SystemOS":
                (src / "usr").mkdir(mode=0o755)
                (src / "usr" / "sys.txt").write_text("sys\n", encoding="utf-8")
            else:
                (src / "app.txt").write_text("app\n", encoding="utf-8")
            self.sources.append(src.parent)
        self.ldid = self.base / "ldid"
        self.ldid.write_text(FAKE_LDID.replace("__PYTHON__", sys.executable), encoding="utf-8")
        self.ldid.chmod(0o755)
        self.commands: list[list[str]] = []
        self.firstboot_summary = None

    @contextlib.contextmanager
    def patched(self, *, fail_mount: int | None = None):
        orig = {
            "IPSW_MOUNT": guest.IPSW_MOUNT,
            "ROOT_MOUNT": guest.ROOT_MOUNT,
            "SCRATCH_MOUNT": guest.SCRATCH_MOUNT,
            "APFS_MOUNT": guest.APFS_MOUNT,
            "LDID": guest.LDID,
            "_block_device_size": guest._block_device_size,
            "_run": guest._run,
            "_set_clock_fixed": guest._set_clock_fixed,
            "_ApfsMount": guest._ApfsMount,
            "firstboot_apply": guest.firstboot.apply_firstboot,
            "sync": guest._sync,
        }
        guest.IPSW_MOUNT = self.ipsw_mount
        guest.ROOT_MOUNT = self.root_mount
        guest.SCRATCH_MOUNT = self.scratch_mount
        guest.APFS_MOUNT = self.apfs_mount
        guest.LDID = str(self.ldid)
        guest._block_device_size = lambda path: (
            4096 if str(path).endswith("vda") else 8 * 1024**3
        )
        guest._run = lambda argv, timeout=600: (
            self.commands.append(list(argv))
            or subprocess.CompletedProcess(argv, 0, "", "")
        )
        guest._set_clock_fixed = lambda: None
        _FakeMount.sources = self.sources
        _FakeMount.fail_index = fail_mount
        _FakeMount.calls = 0
        guest._ApfsMount = _FakeMount
        plan = firstboot.plan_summary()

        def fake_firstboot(root, **kwargs):
            self.firstboot_summary = {
                "schema_version": 1,
                "entries": plan["entries"],
                "created": 4,
                "checked": plan["entries"] - 4,
                "directories": plan["directories"],
                "symlinks": plan["symlinks"],
                "device_nodes": plan["device_nodes"],
                "ok": True,
            }
            return self.firstboot_summary

        guest.firstboot.apply_firstboot = fake_firstboot
        guest._sync = lambda: None
        try:
            yield
        finally:
            guest.IPSW_MOUNT = orig["IPSW_MOUNT"]
            guest.ROOT_MOUNT = orig["ROOT_MOUNT"]
            guest.SCRATCH_MOUNT = orig["SCRATCH_MOUNT"]
            guest.APFS_MOUNT = orig["APFS_MOUNT"]
            guest.LDID = orig["LDID"]
            guest._block_device_size = orig["_block_device_size"]
            guest._run = orig["_run"]
            guest._set_clock_fixed = orig["_set_clock_fixed"]
            guest._ApfsMount = orig["_ApfsMount"]
            guest.firstboot.apply_firstboot = orig["firstboot_apply"]
            guest._sync = orig["sync"]

    def test_full_guest_pipeline_copies_rewrites_and_signs(self) -> None:
        with self.patched():
            result = guest.assemble(self.job_path, self.workspace)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(len(result["components"]), 3)
        os_stats = result["components"][0]["stats"]
        self.assertEqual(os_stats["macho_files"], 2)
        self.assertEqual(os_stats["macho_modified"], 1)
        self.assertEqual(os_stats["macho_resigned"], 1)
        self.assertEqual(os_stats["macho_kexts_preserved"], 1)
        self.assertEqual(os_stats["pac_rewritten"], {"retab": 1})
        self.assertEqual(os_stats["hardlinks"], 1)
        self.assertEqual(os_stats["symlinks"], 1)
        self.assertGreaterEqual(os_stats["files"], 2)
        self.assertEqual(result["firstboot"]["entries"], 15)
        self.assertEqual(
            result["limitations"],
            {
                "xattrs_preserved": False,
                "hardlinks_preserved": True,
                "kext_binaries_preserved": True,
            },
        )
        # Copied tree: metadata, hardlink, symlink, rewritten PAC word.
        testbin = self.root_mount / "sbin" / "testbin"
        self.assertTrue(testbin.is_file())
        self.assertEqual(testbin.stat().st_mode & 0o7777, 0o755)
        data = testbin.read_bytes()
        self.assertEqual(struct.unpack_from("<I", data, 0x400)[0], 0xD65F03C0)
        kext = self.root_mount / "System" / "Library" / "Extensions" / "Test.kext" / "Test"
        self.assertTrue(kext.is_file())
        self.assertEqual(kext.read_bytes(), _make_macho_with_retab(filetype=11))
        hello = self.root_mount / "private" / "etc" / "hello.txt"
        link = self.root_mount / "private" / "etc" / "hello-link.txt"
        self.assertTrue(hello.is_file())
        self.assertEqual(hello.stat().st_ino, link.stat().st_ino)
        self.assertEqual(hello.stat().st_mode & 0o7777, 0o640)
        self.assertEqual(os.readlink(self.root_mount / "etc"), "private/etc")
        self.assertEqual(
            (self.root_mount / "private/preboot/Cryptexes/OS/usr/sys.txt").read_text(),
            "sys\n",
        )
        self.assertEqual(
            (self.root_mount / "private/preboot/Cryptexes/App/app.txt").read_text(),
            "app\n",
        )
        # Fake ldid signed the rewritten binary.
        calls = [json.loads(line) for line in (self.base / "ldid-calls.jsonl").read_text().splitlines()]
        self.assertTrue(any(args[0] == "-e" for args in calls))
        self.assertTrue(any(args[0] == "-Cadhoc" for args in calls))
        self.assertFalse(any(str(args[-1]).endswith("Test.kext/Test") for args in calls))
        # Mount/format/unmount command sequence.
        flat = [" ".join(cmd) for cmd in self.commands]
        self.assertTrue(any("mkfs.hfsplus -v raphael /dev/vda" in x for x in flat))
        self.assertTrue(any("mkfs.ext4" in x for x in flat))
        self.assertTrue(any("mount -t hfsplus -o rw /dev/vda" in x for x in flat))
        self.assertEqual(sum(1 for cmd in self.commands if cmd[0] == guest.UMOUNT), 2)

    def test_guest_pipeline_mount_failure_propagates_and_unmounts(self) -> None:
        with self.patched(fail_mount=1):
            with self.assertRaises(guest.GuestAssemblyError) as ctx:
                guest.assemble(self.job_path, self.workspace)
        self.assertIn("simulated apfs mount failure", str(ctx.exception))
        flat = [" ".join(cmd) for cmd in self.commands]
        self.assertEqual(sum(1 for cmd in self.commands if cmd[0] == guest.UMOUNT), 2)

    def test_guest_pipeline_missing_launchd_entry_fails_and_unmounts(self) -> None:
        (self.base / "apfs-OS" / "root" / "sbin" / "launchd").unlink()
        with self.patched():
            with self.assertRaises(guest.firstboot.FirstbootError) as ctx:
                guest.assemble(self.job_path, self.workspace)
        self.assertIn("missing boot entry", str(ctx.exception))
        flat = [" ".join(cmd) for cmd in self.commands]
        self.assertEqual(sum(1 for cmd in self.commands if cmd[0] == guest.UMOUNT), 2)

    def test_guest_main_writes_error_result_and_returns_nonzero(self) -> None:
        bad_job = self.base / "bad-job" / "vm-job.json"
        bad_job.parent.mkdir()
        bad_job.write_text("{}", encoding="utf-8")
        rc = guest.main(["--job", str(bad_job)])
        self.assertEqual(rc, 1)
        result = json.loads((bad_job.parent / "vm-result.json").read_text())
        self.assertEqual(result["status"], "error")
        self.assertIn("job", result["error"].lower())


class ToolchainTest(unittest.TestCase):
    def setUp(self) -> None:
        self.pins = tomllib.loads(PIN_FILE.read_text(encoding="utf-8"))["rootfs_toolchain"]

    def test_pins_and_dockerfile_are_consistent(self) -> None:
        dockerfile = DOCKERFILE.read_text(encoding="utf-8")
        expected_args = {
            "APFS_FUSE_COMMIT": self.pins["apfs_fuse_commit"],
            "APFS_FUSE_SHA256": self.pins["apfs_fuse_sha256"],
            "LZFSE_COMMIT": self.pins["lzfse_commit"],
            "LZFSE_SHA256": self.pins["lzfse_sha256"],
            "LZFSE_PY_URL": self.pins["lzfse_python_url"],
            "LZFSE_PY_SHA256": self.pins["lzfse_python_sha256"],
            "LDID_URL": self.pins["ldid_url"],
            "LDID_SHA256": self.pins["ldid_sha256"],
        }
        for key, value in expected_args.items():
            self.assertIn(f"ARG {key}={value}", dockerfile, f"Dockerfile drift for {key}")
        self.assertIn(f"ARG BASE_IMAGE={self.pins['base_image']}", dockerfile)
        self.assertIn(f"linux-image-{self.pins['kernel_version']}=", dockerfile)
        self.assertIn(self.pins["kernel_package_version"], dockerfile)
        for package, version in self.pins["packages"].items():
            self.assertIn(f"{package}={version}", dockerfile, f"Dockerfile missing pin {package}")
        self.assertEqual(self.pins["apfs_fuse_license"], "GPL-2.0")
        self.assertEqual(self.pins["ldid_license"], "AGPL-3.0")
        req_path = ROOT / self.pins["host_test_requirements"]
        self.assertEqual(_sha256(req_path.read_bytes()), self.pins["host_test_requirements_sha256"])
        self.assertIn(self.pins["apfs_fuse_commit"], self.pins["apfs_fuse_archive_url"])
        self.assertIn(self.pins["lzfse_commit"], self.pins["lzfse_archive_url"])
        # vm_init.sh must be valid bash and reference required mounts/tools.
        cp = subprocess.run(["bash", "-n", str(VM_INIT)], capture_output=True, text=True)
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        init_text = VM_INIT.read_text(encoding="utf-8")
        for needle in ("RAPHAEL_VM_OK", "RAPHAEL_VM_FAIL", "guest_assemble.py", "/mnt/ipsw"):
            self.assertIn(needle, init_text)
        self.assertTrue(VM_INIT.stat().st_mode & stat.S_IXUSR)

    def test_validate_toolchain_accepts_fixture_and_rejects_tampering(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "tc"
            d.mkdir()
            (d / "vmlinuz").write_bytes(b"vmlinuz")
            (d / "initramfs.cpio.zst").write_bytes(b"initramfs")
            manifest = {
                "schema_version": 1,
                "kind": "raphael-rootfs-vm-toolchain",
                "name": self.pins["name"],
                "tag": self.pins["tag"],
                "docker": {
                    "engine": "docker",
                    "engine_version": "29",
                    "image_tag": f"{self.pins['name']}:{self.pins['tag']}",
                    "image_id": "sha256:" + "1" * 64,
                },
                "base_image": self.pins["base_image"],
                "kernel": {
                    "filename": "vmlinuz",
                    "size": 7,
                    "sha256": _sha256(b"vmlinuz"),
                },
                "initramfs": {
                    "filename": "initramfs.cpio.zst",
                    "size": 9,
                    "sha256": _sha256(b"initramfs"),
                },
                "tools": {
                    "apfs_fuse_commit": self.pins["apfs_fuse_commit"],
                    "lzfse_commit": self.pins["lzfse_commit"],
                    "ldid_sha256": self.pins["ldid_sha256"],
                },
                "packages": {"pinned": dict(self.pins["packages"])},
                "guest": {"memory_mib": 2048, "scratch_bytes": 1 << 34},
            }
            (d / "toolchain.json").write_text(json.dumps(manifest), encoding="utf-8")
            loaded, errors = toolchain.validate_toolchain(d, pins=self.pins)
            self.assertEqual(errors, [])
            self.assertEqual(loaded["tag"], self.pins["tag"])
            # Mutations must fail.
            mutations = []
            for label, mutate in (
                ("schema", lambda m: m.__setitem__("schema_version", 2)),
                ("kind", lambda m: m.__setitem__("kind", "other")),
                ("missing-file", lambda m: None),
                ("base-image", lambda m: m.__setitem__("base_image", "ubuntu:24.04")),
                ("tag", lambda m: m["docker"].__setitem__("image_tag", "bad")),
                ("kernel-hash", lambda m: m["kernel"].__setitem__("sha256", "0" * 64)),
                ("initramfs-size", lambda m: m["initramfs"].__setitem__("size", 1)),
                ("ldid-hash", lambda m: m["tools"].__setitem__("ldid_sha256", "0" * 64)),
                ("apfs-commit", lambda m: m["tools"].__setitem__("apfs_fuse_commit", "0" * 40)),
                ("lzfse-commit", lambda m: m["tools"].__setitem__("lzfse_commit", "0" * 40)),
                ("extra-key", lambda m: m.__setitem__("extra", 1)),
            ):
                bad = json.loads(json.dumps(manifest))
                mutate(bad)
                mutations.append((label, bad))
            for label, bad in mutations:
                with self.subTest(label=label):
                    if label == "missing-file":
                        (d / "vmlinuz").unlink()
                    else:
                        (d / "toolchain.json").write_text(json.dumps(bad), encoding="utf-8")
                    _, errs = toolchain.validate_toolchain(d, pins=self.pins)
                    self.assertTrue(errs, label)
                    if label == "missing-file":
                        (d / "vmlinuz").write_bytes(b"vmlinuz")
            # Symlink manifest/file rejected.
            (d / "toolchain.json").write_text(json.dumps(manifest), encoding="utf-8")
            (d / "vmlinuz").unlink()
            (d / "vmlinuz").symlink_to(d / "initramfs.cpio.zst")
            _, errs = toolchain.validate_toolchain(d, pins=self.pins)
            self.assertTrue(errs)
            self.assertTrue(toolchain.validate_toolchain(Path(tmp) / "missing", pins=self.pins)[1])

    def test_load_pins_required_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "pins").mkdir()
            (root / "pins" / "tooling.toml").write_text("[rootfs_toolchain]\nname='x'\n", encoding="utf-8")
            with self.assertRaises(toolchain.ToolchainError):
                toolchain.load_pins(root)
            shutil_pins = PIN_FILE.read_text(encoding="utf-8")
            (root / "pins" / "tooling.toml").write_text(shutil_pins, encoding="utf-8")
            loaded = toolchain.load_pins(root)
            self.assertEqual(loaded["name"], self.pins["name"])
            tampered = shutil_pins.replace(
                f'ldid_sha256 = "{self.pins["ldid_sha256"]}"',
                f'ldid_sha256 = "{"0" * 64}"',
            )
            (root / "pins" / "tooling.toml").write_text(tampered, encoding="utf-8")
            # tampered hash still syntactically valid but must differ from real pin check below
            self.assertNotEqual(toolchain.load_pins(root)["ldid_sha256"], self.pins["ldid_sha256"])


if __name__ == "__main__":
    unittest.main()
