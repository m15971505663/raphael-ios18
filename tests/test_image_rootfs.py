# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host tests for T-M2-18 image rootfs layout, QEMU orchestration and manifest.

These tests catch:
  - wrong root partition geometry/size calculations or layout/manifest
    validators accepting tampered relationships;
  - missing/empty/bad ZIP IPSW inputs, AEA header parsing/key URL defects,
    wrong expected size/sha256, private inputs in tracked paths;
  - non-deterministic/unsafe QEMU command construction (network, shell,
    writable IPSW mount, colon/comma path injection), version probe and
    timeout/error propagation;
  - partial output publication, key-material leakage, missing QEMU VM result
    validation, missing host fsck validation, manifest schema/hash/cache-key
    tampering, or wall-clock/private absolute path leakage;
  - guest vm-result schema/stat consistency and firstboot count mismatches.
"""
from __future__ import annotations

import copy
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import tomllib
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LAYOUT = ROOT / "image" / "layout.py"
BUILD_ROOTFS = ROOT / "image" / "build_rootfs.py"
TOOLS_BUILD = ROOT / "tools" / "build"


def _load(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


layout_mod = _load("raphael_image_layout_tests", LAYOUT)
build_mod = _load("raphael_image_build_rootfs_tests", BUILD_ROOTFS)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _write_executable(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(0o755)


def _make_zip(path: Path, files: dict[str, bytes] | None = None) -> Path:
    files = files or {
        "BuildManifest.plist": b"synthetic-build-manifest\n",
        "payload/hello.txt": b"synthetic rootfs fixture\n",
    }
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_STORED) as archive:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_STORED
            info.external_attr = 0o644 << 16
            archive.writestr(info, files[name])
    return path


def _aea_header_bytes(key_url: str = "https://example.invalid/fcs-keys/test") -> bytes:
    entries = b""
    for key, value in (
        ("com.apple.wkms.url", b"https://example.invalid/wkms"),
        ("com.apple.wkms.fcs-key-url", key_url.encode("utf-8")),
        ("com.apple.wkms.fcs-response", b'{"enc-request":"AA==","wrapped-key":"AA=="}'),
    ):
        raw = key.encode("utf-8") + b"\0" + value
        entries += struct.pack("<I", len(raw) + 4) + raw
    return b"AEA1" + struct.pack("<I", 1) + struct.pack("<I", len(entries)) + entries


def _synthetic_ipsw(path: Path, *, with_aea: bool = True) -> dict[str, bytes]:
    if with_aea:
        files = {
            "BuildManifest.plist": b"synthetic\n",
            "094-31934-020.dmg.aea": _aea_header_bytes(),
            "094-32062-020.dmg.aea": _aea_header_bytes(),
            "094-32850-020.dmg": b"synthetic-appos\n",
        }
    else:
        files = {
            "BuildManifest.plist": b"synthetic\n",
            "OS.dmg": b"synthetic-os\n",
            "SystemOS.dmg": b"synthetic-sys\n",
            "AppOS.dmg": b"synthetic-app\n",
        }
    _make_zip(path, files)
    return files


BASE_BOARD = """schema_version = 1

[project]
name = "raphael-ios18"
device = "raphael"
soc = "sm8150"

[storage]
sector_size = 4096
boot_partition = "boot"
boot_size_bytes = "0x8000000"
root_partition = "userdata"
root_fs = "hfsplus"
root_lba_start = 2048
root_lba_end = 2175
root_size_bytes = "0x80000"

[boot]
partition_lba_start = 81920
partition_lba_end = 114687
"""


def base_storage() -> dict:
    return {
        "sector_size": 4096,
        "boot_partition": "boot",
        "boot_size_bytes": "0x8000000",
        "root_partition": "userdata",
        "root_fs": "hfsplus",
        "root_lba_start": 2048,
        "root_lba_end": 2175,
        "root_size_bytes": "0x80000",
    }


def base_boot() -> dict:
    return {"partition_lba_start": 81920, "partition_lba_end": 114687}


FAKE_QEMU = r'''#!__PYTHON__
import hashlib
import json
import os
import sys
import time
from pathlib import Path

args = sys.argv[1:]
mode = os.environ.get("FAKE_QEMU_MODE", "success")
if args == ["--version"]:
    if mode == "version_fail":
        print("simulated qemu version failure", file=sys.stderr)
        sys.exit(3)
    print(os.environ.get("FAKE_QEMU_VERSION", "QEMU emulator version fake-8.2.2"))
    sys.exit(0)
marker = os.environ.get("FAKE_QEMU_ARGV_FILE")
if marker:
    Path(marker).write_text(json.dumps(args), encoding="utf-8")
if os.environ.get("FAKE_QEMU_SIMPLE") == "1":
    if mode == "fail":
        print("simulated simple failure", file=sys.stderr)
        sys.exit(7)
    if mode == "timeout":
        time.sleep(30)
    print("fake qemu simple ok")
    sys.exit(0)
if mode == "timeout":
    time.sleep(30)
    sys.exit(0)
drives = []
virtfs = []
for idx, item in enumerate(args):
    if item == "-drive":
        drives.append(args[idx + 1])
    elif item == "-virtfs":
        virtfs.append(args[idx + 1])

def opt_value(spec, key):
    for part in spec.split(","):
        if part.startswith(key + "="):
            return part[len(key) + 1:]
    return None

workspace = None
for spec in virtfs:
    if opt_value(spec, "mount_tag") == "workspace":
        workspace = Path(opt_value(spec, "path"))
if workspace is None or len(drives) < 2:
    print("fake qemu: missing workspace/drives", file=sys.stderr)
    sys.exit(9)
root_spec = drives[0]
if not root_spec.startswith("file="):
    print("unexpected root drive spec", file=sys.stderr)
    sys.exit(9)
root_path = Path(root_spec[len("file="):].split(",")[0])
if mode == "fail":
    print("simulated qemu failure at " + str(workspace), file=sys.stderr)
    print("[guest] synthetic failure", file=sys.stderr)
    sys.exit(7)
job = json.loads((workspace / "vm-job.json").read_text(encoding="utf-8"))
if mode == "no_image":
    if root_path.exists():
        root_path.unlink()
    print("RAPHAEL_VM_OK")
    sys.exit(0)
if mode == "wrong_size":
    root_path.write_bytes(b"short")
else:
    size = job["root_image_bytes"]
    payload = b"RAPHAEL-SYNTHETIC-ROOTFS\n"
    with root_path.open("wb") as handle:
        handle.write(payload)
        handle.seek(size - 1)
        handle.write(b"\0")
if mode == "no_marker":
    sys.exit(0)
if mode == "no_result":
    print("[guest] synthetic missing result")
    print("RAPHAEL_VM_OK")
    sys.exit(0)
sys.path.insert(0, str(workspace / "scripts"))
import firstboot
summary = firstboot.plan_summary()
entries = summary["entries"]
created = min(4, entries)
checked = entries - created
keyed = job.get("key_pem") is not None

def component(role, member, is_aea):
    entry = {
        "component": role,
        "member": member,
        "source_format": "aea" if is_aea else "raw-apfs",
        "raw_size": 4096,
        "raw_sha256": "b" * 64,
        "stats": {
            "files": 3,
            "directories": 2,
            "symlinks": 1,
            "special_files": 0,
            "hardlinks": 0,
            "bytes_written": 1234,
            "macho_files": 1,
            "macho_modified": 1,
            "macho_resigned": 1,
            "macho_kexts_preserved": 0,
            "pac_rewritten": {"retab": 1},
            "pac_hint_space_untouched": 2,
        },
    }
    if is_aea:
        entry["aea"] = {
            "compression": "e",
            "checksum": "sha256",
            "clusters": 2,
            "compressed_segments": 3,
            "stored_segments": 1,
            "padding_bytes": 16,
        }
    return entry

if keyed:
    components = [
        component("OS", "094-31934-020.dmg.aea", True),
        component("SystemOS", "094-32062-020.dmg.aea", True),
        component("AppOS", "094-32850-020.dmg", False),
    ]
else:
    components = [
        component("OS", "OS.dmg", False),
        component("SystemOS", "SystemOS.dmg", False),
        component("AppOS", "AppOS.dmg", False),
    ]
result = {
    "schema_version": 1,
    "status": "ok",
    "guest_clock_epoch": 1735689600,
    "ipsw_build": {
        "product_version": "18.7.8",
        "product_build": "22H352",
        "product_type": "iPhone11,8",
    },
    "components": components,
    "firstboot": {
        "entries": entries,
        "directories": summary["directories"],
        "symlinks": summary["symlinks"],
        "device_nodes": summary["device_nodes"],
        "created": created,
        "checked": checked,
    },
    "limitations": {
        "xattrs_preserved": False,
        "hardlinks_preserved": True,
        "kext_binaries_preserved": True,
    },
}
if mode == "bad_result":
    result = {"schema_version": 1, "status": "error", "error": "simulated error"}
elif mode == "tamper_result":
    result["components"][0]["stats"]["macho_resigned"] = 0
elif mode == "tamper_firstboot":
    result["firstboot"]["created"] += 1
elif mode == "bad_json_result":
    (workspace / "vm-result.json").write_text("{not json", encoding="utf-8")
    print("RAPHAEL_VM_OK")
    sys.exit(0)
elif mode == "symlink_result":
    target = workspace / "outside-result.json"
    target.write_text("{}", encoding="utf-8")
    (workspace / "vm-result.json").symlink_to(target)
    print("RAPHAEL_VM_OK")
    sys.exit(0)
(workspace / "vm-result.json").write_text(
    json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    encoding="utf-8",
)
print("[guest] synthetic assembly completed")
print("RAPHAEL_VM_OK")
sys.exit(0)
'''

FAKE_FSCK = r'''#!__PYTHON__
import os
import sys
args = sys.argv[1:]
if "-v" in args:
    if os.environ.get("FAKE_FSCK_VERSION_RC", "0") != "0":
        sys.exit(int(os.environ["FAKE_FSCK_VERSION_RC"]))
    print("fsck.hfsplus: version fake-1.0")
    sys.exit(0)
if os.environ.get("FAKE_FSCK_MODE", "ok") == "fail":
    print("** fake fsck failure", file=sys.stderr)
    sys.exit(1)
sys.exit(0)
'''


class LayoutTest(unittest.TestCase):
    def test_real_board_layout_matches_storage_facts(self) -> None:
        board = layout_mod.load_board_layout(ROOT)
        raw = (ROOT / "boards" / "raphael" / "board.toml").read_bytes()
        data = tomllib.loads(raw.decode("utf-8"))
        storage = data["storage"]
        layout = board.layout
        sectors = storage["root_lba_end"] - storage["root_lba_start"] + 1
        expected_size = sectors * storage["sector_size"]
        self.assertEqual(board.board_sha256, hashlib.sha256(raw).hexdigest())
        self.assertEqual(board.device, data["project"]["device"])
        self.assertEqual(layout.root_partition, storage["root_partition"])
        self.assertEqual(layout.root_fs, "hfsplus")
        self.assertEqual(layout.sector_size, storage["sector_size"])
        self.assertEqual(layout.root_lba_start, storage["root_lba_start"])
        self.assertEqual(layout.root_lba_end, storage["root_lba_end"])
        self.assertEqual(layout.partition_sectors, sectors)
        self.assertEqual(layout.partition_size_bytes, expected_size)
        self.assertEqual(layout.image_size_bytes, expected_size)
        self.assertEqual(int(storage["root_size_bytes"], 0), expected_size)
        self.assertTrue(layout.sparse)
        self.assertEqual(layout.volume_header_offset, 1024)
        self.assertEqual(layout.volume_header_size, 512)
        self.assertEqual(layout.alternate_volume_header_offset, expected_size - 1024)
        self.assertEqual(layout_mod.validate_layout_dict(layout.to_manifest_dict()), [])

    def test_fixture_layout_computation_and_validation(self) -> None:
        layout = layout_mod.compute_layout(base_storage(), base_boot())
        self.assertEqual(layout.partition_sectors, 128)
        self.assertEqual(layout.partition_size_bytes, 512 * 1024)
        self.assertEqual(layout.image_size_bytes, 512 * 1024)
        self.assertEqual(layout.alternate_volume_header_offset, 512 * 1024 - 1024)
        payload = layout.to_manifest_dict()
        self.assertEqual(layout_mod.validate_layout_dict(payload), [])
        self.assertEqual(
            layout_mod.compute_layout(base_storage(), base_boot(), image_size_bytes=512 * 1024),
            layout,
        )

    def test_invalid_geometry_partition_and_size_fail(self) -> None:
        cases: list[tuple[str, dict, dict, str]] = []

        def add(label: str, mutate, needle: str) -> None:
            storage = base_storage()
            boot = base_boot()
            result = mutate(storage, boot)
            cases.append((label, storage, boot if result is None else result, needle))

        add("sector-zero", lambda s, b: s.__setitem__("sector_size", 0), "power of two")
        add("sector-non-pow2", lambda s, b: s.__setitem__("sector_size", 4000), "power of two")
        add("sector-too-small", lambda s, b: s.__setitem__("sector_size", 256), "power of two")
        add("lba-reversed", lambda s, b: s.__setitem__("root_lba_end", 100), "root_lba_end")
        add("size-mismatch", lambda s, b: s.__setitem__("root_size_bytes", "0x81000"), "does not match")
        add("size-malformed", lambda s, b: s.__setitem__("root_size_bytes", "xyz"), "invalid integer")
        add("root-fs", lambda s, b: s.__setitem__("root_fs", "apfs"), "unsupported filesystem")
        add("bad-partition", lambda s, b: s.__setitem__("root_partition", "../bad"), "invalid partition name")
        add("same-boot-name", lambda s, b: s.__setitem__("boot_partition", "userdata"), "must differ")
        add(
            "boot-overlap",
            lambda s, b: (b.update(partition_lba_start=100, partition_lba_end=3000), s.__setitem__("boot_size_bytes", hex(2901 * 4096)), None)[2],
            "overlap",
        )
        add("boot-size", lambda s, b: s.__setitem__("boot_size_bytes", "0x1000"), "boot_size_bytes")
        add("boot-half-range", lambda s, b: (b.pop("partition_lba_start"), None)[1], "must both be set")
        add("missing-size-field", lambda s, b: s.pop("root_size_bytes"), "missing")
        add("too-small", lambda s, b: (s.update(root_lba_start=0, root_lba_end=99, root_size_bytes="0x64000"), None)[1], "below HFS+ minimum")
        add("lba-overflow", lambda s, b: s.__setitem__("root_lba_end", (1 << 64) - 1), "overflows")
        for label, storage, boot, needle in cases:
            with self.subTest(label=label):
                with self.assertRaises(layout_mod.LayoutError) as ctx:
                    layout_mod.compute_layout(storage, boot)
                self.assertIn(needle, str(ctx.exception))
        with self.assertRaises(layout_mod.LayoutError):
            layout_mod.compute_layout(base_storage(), base_boot(), image_size_bytes=256 * 1024)
        with self.assertRaises(layout_mod.LayoutError):
            layout_mod.compute_layout(object(), base_boot())

    def test_validate_layout_dict_catches_tampering(self) -> None:
        valid = layout_mod.compute_layout(base_storage(), base_boot()).to_manifest_dict()
        self.assertEqual(layout_mod.validate_layout_dict(valid), [])
        mutations = [
            ("schema", lambda d: d.__setitem__("schema_version", 2)),
            ("sector", lambda d: d.__setitem__("sector_size", 1000)),
            ("fs", lambda d: d.__setitem__("root_fs", "apfs")),
            ("partition", lambda d: d.__setitem__("root_partition", "")),
            ("lba", lambda d: d.__setitem__("root_lba_end", d["root_lba_start"] - 1)),
            ("sectors", lambda d: d.__setitem__("partition_sectors", d["partition_sectors"] + 1)),
            ("partition-size", lambda d: d.__setitem__("partition_size_bytes", d["partition_size_bytes"] + 4096)),
            ("image-size", lambda d: d.__setitem__("image_size_bytes", d["image_size_bytes"] - 4096)),
            ("sparse", lambda d: d.__setitem__("sparse", False)),
            ("header-offset", lambda d: d["hfsplus"].__setitem__("volume_header_offset", 2048)),
            ("header-size", lambda d: d["hfsplus"].__setitem__("volume_header_size", 256)),
            ("alternate", lambda d: d["hfsplus"].__setitem__("alternate_volume_header_offset", 0)),
            ("missing-key", lambda d: d.pop("sparse")),
            ("extra-key", lambda d: d.__setitem__("extra", 1)),
        ]
        for label, mutate in mutations:
            with self.subTest(label=label):
                data = copy.deepcopy(valid)
                mutate(data)
                self.assertTrue(layout_mod.validate_layout_dict(data))

    def test_layout_cli_and_bad_board_failures(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            board_path = root / "boards" / "raphael" / "board.toml"
            board_path.parent.mkdir(parents=True)
            board_path.write_text(BASE_BOARD, encoding="utf-8")
            cp = subprocess.run([sys.executable, str(LAYOUT), "validate", "--root", str(root)], capture_output=True, text=True)
            self.assertEqual(cp.returncode, 0, msg=cp.stderr)
            self.assertIn("layout: OK", cp.stdout)
            cp = subprocess.run([sys.executable, str(LAYOUT), "show", "--root", str(root), "--json"], capture_output=True, text=True)
            self.assertEqual(cp.returncode, 0, msg=cp.stderr)
            self.assertEqual(json.loads(cp.stdout)["layout"]["image_size_bytes"], 512 * 1024)
            board_path.write_text(BASE_BOARD.replace('root_fs = "hfsplus"', 'root_fs = "apfs"'), encoding="utf-8")
            cp = subprocess.run([sys.executable, str(LAYOUT), "validate", "--root", str(root)], capture_output=True, text=True)
            self.assertEqual(cp.returncode, 1)
            self.assertIn("layout: FAIL", cp.stderr)


class IpswInspectionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_inspect_ipsw_valid_and_fingerprint_mismatches(self) -> None:
        self.zip_path = _make_zip(self.dir / "synthetic.ipsw")
        self.data = self.zip_path.read_bytes()
        self.digest = _sha256(self.data)
        info = build_mod.inspect_ipsw(self.zip_path, expected_sha256=self.digest, expected_size=len(self.data))
        self.assertEqual(info.size, len(self.data))
        self.assertEqual(info.sha256, self.digest)
        self.assertEqual(info.format, "zip")
        self.assertEqual(info.aea_members, 0)
        self.assertIsNone(info.aea_key_url)
        with self.assertRaises(build_mod.RootfsBuildError) as ctx:
            build_mod.inspect_ipsw(self.zip_path, expected_sha256="0" * 64)
        self.assertIn("sha256 mismatch", str(ctx.exception))
        with self.assertRaises(build_mod.RootfsBuildError) as ctx:
            build_mod.inspect_ipsw(self.zip_path, expected_size=len(self.data) + 1)
        self.assertIn("size mismatch", str(ctx.exception))
        with self.assertRaises(build_mod.RootfsBuildError):
            build_mod.inspect_ipsw(self.zip_path, expected_sha256="BAD")

    def test_inspect_ipsw_aea_headers_and_failures(self) -> None:
        ipsw = self.dir / "aea.ipsw"
        _synthetic_ipsw(ipsw, with_aea=True)
        info = build_mod.inspect_ipsw(ipsw)
        self.assertEqual(info.aea_members, 2)
        self.assertEqual(info.aea_key_url, "https://example.invalid/fcs-keys/test")
        # Different key URLs across AEA members rejected.
        bad = self.dir / "diff.ipsw"
        _make_zip(
            bad,
            {
                "a.dmg.aea": _aea_header_bytes("https://example.invalid/k1"),
                "b.dmg.aea": _aea_header_bytes("https://example.invalid/k2"),
            },
        )
        with self.assertRaises(build_mod.RootfsBuildError) as ctx:
            build_mod.inspect_ipsw(bad)
        self.assertIn("multiple distinct AEA key URLs", str(ctx.exception))
        # Non-https key URL rejected.
        http_bad = self.dir / "http.ipsw"
        _make_zip(http_bad, {"a.dmg.aea": _aea_header_bytes("http://example.invalid/k")})
        with self.assertRaises(build_mod.RootfsBuildError) as ctx:
            build_mod.inspect_ipsw(http_bad)
        self.assertIn("must be https", str(ctx.exception))
        # Truncated AEA header rejected.
        trunc = self.dir / "trunc.ipsw"
        _make_zip(trunc, {"a.dmg.aea": b"AEA1"})
        with self.assertRaises(build_mod.RootfsBuildError) as ctx:
            build_mod.inspect_ipsw(trunc)
        self.assertIn("invalid AEA member header", str(ctx.exception))
        # Missing key URL field rejected.
        entries = b""
        raw = b"x" + b"\0" + b"y"
        entries = struct.pack("<I", len(raw) + 4) + raw
        nokey = self.dir / "nokey.ipsw"
        _make_zip(nokey, {"a.dmg.aea": b"AEA1" + struct.pack("<I", 1) + struct.pack("<I", len(entries)) + entries})
        with self.assertRaises(build_mod.RootfsBuildError) as ctx:
            build_mod.inspect_ipsw(nokey)
        self.assertIn("missing com.apple.wkms.fcs-key-url", str(ctx.exception))

    def test_inspect_ipsw_missing_bad_and_empty_inputs(self) -> None:
        with self.assertRaises(build_mod.RootfsBuildError):
            build_mod.inspect_ipsw(self.dir / "missing.ipsw")
        with self.assertRaises(build_mod.RootfsBuildError):
            build_mod.inspect_ipsw(self.dir)
        empty = self.dir / "empty.ipsw"
        empty.write_bytes(b"")
        with self.assertRaises(build_mod.RootfsBuildError):
            build_mod.inspect_ipsw(empty)
        garbage = self.dir / "garbage.ipsw"
        garbage.write_bytes(b"not a zip file")
        with self.assertRaises(build_mod.RootfsBuildError) as ctx:
            build_mod.inspect_ipsw(garbage)
        self.assertIn("invalid IPSW ZIP", str(ctx.exception))
        no_entries = self.dir / "no-entries.ipsw"
        with zipfile.ZipFile(no_entries, "w"):
            pass
        with self.assertRaises(build_mod.RootfsBuildError):
            build_mod.inspect_ipsw(no_entries)
        symlink = self.dir / "link.ipsw"
        target = _make_zip(self.dir / "target.ipsw")
        symlink.symlink_to(target)
        with self.assertRaises(build_mod.RootfsBuildError) as ctx:
            build_mod.inspect_ipsw(symlink)
        self.assertIn("regular file", str(ctx.exception))


class QemuCommandAndDriverTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        _write_executable(self.bin / "qemu-system-x86_64", FAKE_QEMU.replace("__PYTHON__", sys.executable))

    def _call_command(self, **overrides):
        layout = layout_mod.compute_layout(base_storage(), base_boot())
        kwargs = dict(
            engine_path=str(self.bin / "qemu-system-x86_64"),
            vmlinuz_path=self.root / "toolchain" / "vmlinuz",
            initramfs_path=self.root / "toolchain" / "initramfs.cpio.zst",
            ipsw_path=self.root / "inputs" / "private.ipsw",
            work_dir=self.root / "artifacts" / ".work",
            layout=layout,
            image_name="rootfs-base-0.1.0.img",
            guest_memory_mib=2048,
            scratch_bytes=16 * 1024**3,
        )
        kwargs.update(overrides)
        return build_mod.build_qemu_command(**kwargs)

    def test_command_construction_is_deterministic_and_isolated(self) -> None:
        first = self._call_command()
        second = self._call_command()
        self.assertEqual(first, second)
        self.assertIsInstance(first, tuple)
        for expected in (
            "-accel", "kvm", "-m", "2048", "-smp", "2",
            "-display", "none", "-serial", "stdio", "-monitor", "none",
            "-no-reboot", "-nic", "none",
            "-kernel", str(self.root / "toolchain" / "vmlinuz"),
            "-initrd", str(self.root / "toolchain" / "initramfs.cpio.zst"),
        ):
            self.assertIn(expected, first)
        root_drive = [a for a in first if a.startswith("file=") and "index=0" in a]
        scratch_drive = [a for a in first if a.startswith("file=") and "index=1" in a]
        self.assertEqual(len(root_drive), 1)
        self.assertEqual(len(scratch_drive), 1)
        virtfs = [first[i + 1] for i, a in enumerate(first) if a == "-virtfs"]
        self.assertEqual(len(virtfs), 2)
        workspace = [v for v in virtfs if "mount_tag=workspace" in v]
        ipsw_share = [v for v in virtfs if "mount_tag=ipsw" in v]
        self.assertEqual(len(workspace), 1)
        self.assertEqual(len(ipsw_share), 1)
        self.assertIn("readonly=on", ipsw_share[0])
        self.assertNotIn("readonly", workspace[0])
        self.assertIn("-nic", first)
        self.assertNotIn("sh", first)
        self.assertNotIn("-c", first)

    def test_command_rejects_colon_and_bad_names_and_escapes_commas(self) -> None:
        with self.assertRaises(build_mod.RootfsBuildError) as ctx:
            self._call_command(ipsw_path=self.root / "inputs" / "a:b.ipsw")
        self.assertIn("contains ':'", str(ctx.exception))
        with self.assertRaises(build_mod.RootfsBuildError):
            self._call_command(work_dir=self.root / "artifacts" / "a:b")
        with self.assertRaises(build_mod.RootfsBuildError):
            self._call_command(image_name="../escape.img")
        with self.assertRaises(build_mod.RootfsBuildError):
            self._call_command(guest_memory_mib=0)
        with self.assertRaises(build_mod.RootfsBuildError):
            self._call_command(scratch_bytes=-1)
        # Commas in IPSW/workspace paths are legal after QEMU option escaping.
        cmd = self._call_command(ipsw_path=self.root / "inputs,dir" / "a.ipsw")
        ipsw_virtfs = [cmd[i + 1] for i, a in enumerate(cmd) if a == "-virtfs" and "mount_tag=ipsw" in cmd[i + 1]]
        self.assertEqual(len(ipsw_virtfs), 1)
        self.assertIn("inputs,,dir", ipsw_virtfs[0])
        cmd2 = self._call_command(work_dir=self.root / "artifacts" / "a,b")
        self.assertIn("a,,b", " ".join(cmd2))
        # Comma in non-option kernel path is passed literally.
        cmd3 = self._call_command(vmlinuz_path=self.root / "a,b" / "vmlinuz")
        self.assertIn(str(self.root / "a,b" / "vmlinuz"), cmd3)

    def test_driver_version_run_and_error_propagation(self) -> None:
        toolchain = {"guest": {"memory_mib": 1, "scratch_bytes": 1}}
        env = dict(os.environ)
        env["PATH"] = str(self.bin)
        env["FAKE_QEMU_VERSION"] = "QEMU emulator version fake-9.9"
        old_env = dict(os.environ)
        os.environ.clear()
        os.environ.update(env)
        try:
            driver = build_mod.QemuVmDriver("qemu-system-x86_64", toolchain)
            self.assertEqual(driver.name, "qemu-system-x86_64")
            self.assertEqual(driver.version(), "QEMU emulator version fake-9.9")
            os.environ["FAKE_QEMU_SIMPLE"] = "1"
            result = driver.run([driver.executable, "-accel", "kvm"], timeout=5)
            self.assertEqual(result.returncode, 0)
            self.assertFalse(result.timed_out)
            os.environ["FAKE_QEMU_MODE"] = "fail"
            result = driver.run([driver.executable, "-accel", "kvm"], timeout=5)
            self.assertEqual(result.returncode, 7)
            self.assertIn("simulated", result.stderr)
            os.environ["FAKE_QEMU_MODE"] = "timeout"
            started = __import__("time").monotonic()
            result = driver.run([driver.executable, "-accel", "kvm"], timeout=1)
            self.assertTrue(result.timed_out)
            self.assertLess(__import__("time").monotonic() - started, 8)
            os.environ["FAKE_QEMU_MODE"] = "success"
            os.environ["FAKE_QEMU_VERSION"] = ""
            # empty version output must fail probe
            os.environ["FAKE_QEMU_MODE"] = "version_fail"
            with self.assertRaises(build_mod.RootfsBuildError) as ctx:
                driver.version()
            self.assertIn("version probe failed", str(ctx.exception))
        finally:
            os.environ.clear()
            os.environ.update(old_env)
        with self.assertRaises(build_mod.RootfsBuildError):
            build_mod.QemuVmDriver(str(self.root / "missing-engine"), toolchain)
        with self.assertRaises(build_mod.RootfsBuildError):
            build_mod._resolve_engine("definitely-not-a-real-engine-xyz")


class RootfsFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "boards" / "raphael").mkdir(parents=True)
        (self.root / "boards" / "raphael" / "board.toml").write_text(BASE_BOARD, encoding="utf-8")
        (self.root / "VERSION").write_text("0.1.0\n", encoding="utf-8")
        (self.root / "pins").mkdir()
        shutil.copy2(ROOT / "pins" / "tooling.toml", self.root / "pins" / "tooling.toml")
        shutil.copytree(
            ROOT / "image",
            self.root / "image",
            ignore=shutil.ignore_patterns("__pycache__", "tests"),
        )
        (self.root / "inputs").mkdir()
        (self.root / "artifacts").mkdir()
        self.pins = tomllib.loads(
            (ROOT / "pins" / "tooling.toml").read_text(encoding="utf-8")
        )["rootfs_toolchain"]
        self.toolchain_dir = self.root / "artifacts" / "toolchain" / "rootfs-vm"
        self.toolchain_dir.mkdir(parents=True)
        self.vmlinuz = b"fake-vmlinuz\n"
        self.initramfs = b"fake-initramfs\n"
        (self.toolchain_dir / "vmlinuz").write_bytes(self.vmlinuz)
        (self.toolchain_dir / "initramfs.cpio.zst").write_bytes(self.initramfs)
        modules = {
            f"m{i}.ko": hashlib.sha256(f"mod{i}".encode()).hexdigest() for i in range(6)
        }
        self.toolchain_manifest = {
            "schema_version": 1,
            "kind": "raphael-rootfs-vm-toolchain",
            "name": self.pins["name"],
            "tag": self.pins["tag"],
            "docker": {
                "engine": "docker",
                "engine_version": "fake-docker 29",
                "image_tag": f"{self.pins['name']}:{self.pins['tag']}",
                "image_id": "sha256:" + "1" * 64,
            },
            "base_image": self.pins["base_image"],
            "kernel": {
                "filename": "vmlinuz",
                "version": self.pins["kernel_version"],
                "package_version": self.pins["kernel_package_version"],
                "size": len(self.vmlinuz),
                "sha256": _sha256(self.vmlinuz),
            },
            "initramfs": {
                "filename": "initramfs.cpio.zst",
                "format": "newc-cpio+zstd",
                "size": len(self.initramfs),
                "sha256": _sha256(self.initramfs),
                "modules": modules,
            },
            "tools": {
                "apfs_fuse_commit": self.pins["apfs_fuse_commit"],
                "lzfse_commit": self.pins["lzfse_commit"],
                "ldid_sha256": self.pins["ldid_sha256"],
                "ldid_banner": "Link Identity Editor v2.1.5-procursus8",
                "apfs_fuse_sha256": "a" * 64,
            },
            "packages": {
                "pinned": dict(self.pins["packages"]),
                "installed_count": 100,
                "all_sha256": "c" * 64,
            },
            "guest": {"memory_mib": 512, "scratch_bytes": 2 * 1024 * 1024},
        }
        (self.toolchain_dir / "toolchain.json").write_text(
            json.dumps(self.toolchain_manifest, ensure_ascii=False, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        # Synthetic IPSW with two AEA members + one raw APFS DMG component.
        self.ipsw = self.root / "inputs" / "synthetic.ipsw"
        _synthetic_ipsw(self.ipsw, with_aea=True)
        self.ipsw_data = self.ipsw.read_bytes()
        self.ipsw_sha = _sha256(self.ipsw_data)
        self.ipsw_size = len(self.ipsw_data)
        self.key_pem = self.root / "inputs" / "synthetic-key.pem"
        pem_bytes = (
            b"-----BEGIN " + b"PRIVATE KEY-----\n" + b"A" * 120
            + b"\n-----END " + b"PRIVATE KEY-----\n"
        )
        self.key_pem.write_bytes(pem_bytes)
        os.chmod(self.key_pem, 0o600)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.qemu = self.bin / "qemu-system-x86_64"
        _write_executable(self.qemu, FAKE_QEMU.replace("__PYTHON__", sys.executable))
        _write_executable(self.bin / "fsck.hfsplus", FAKE_FSCK.replace("__PYTHON__", sys.executable))
        self.env = dict(os.environ)
        self.env["PATH"] = f"{self.bin}:/usr/bin:/bin"
        self.env["FAKE_QEMU_MODE"] = "success"
        self.env["FAKE_QEMU_VERSION"] = "QEMU emulator version fake-8.2.2"
        self.env["FAKE_FSCK_MODE"] = "ok"
        self.env["FAKE_QEMU_ARGV_FILE"] = str(self.root / "qemu-argv.json")

    def cli(self, extra: list[str], *, env: dict[str, str] | None = None, timeout: int = 30):
        cmd = [sys.executable, str(self.root / "image" / "build_rootfs.py"), *extra]
        return subprocess.run(
            cmd, capture_output=True, text=True, env=env if env is not None else self.env, timeout=timeout
        )

    def build_args(self, output: Path | None = None, *extra: str) -> list[str]:
        out = output if output is not None else self.root / "artifacts" / "rootfs" / "0.1.0"
        return [
            "build",
            "--root", str(self.root),
            "--ipsw", str(self.ipsw),
            "--expected-sha256", self.ipsw_sha,
            "--expected-size", str(self.ipsw_size),
            "--output", str(out),
            "--git-commit", "b" * 40,
            "--aea-key-pem", str(self.key_pem),
            *extra,
        ]

    def build_success(self, output: Path) -> tuple[Path, dict]:
        cp = self.cli(self.build_args(output))
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
        return output, manifest


class BuildOrchestrationTest(RootfsFixture):
    def test_dry_run_writes_nothing_and_reports_plan(self) -> None:
        out = self.root / "artifacts" / "rootfs" / "dry"
        cp = self.cli(self.build_args(out, "--dry-run"))
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertIn("==> rootfs base 0.1.0 (dry-run)", cp.stdout)
        self.assertIn("dry-run: no artifacts written", cp.stdout)
        self.assertIn("network=none", cp.stdout)
        self.assertIn("accel=kvm", cp.stdout)
        self.assertIn(str(512 * 1024), cp.stdout)
        self.assertFalse(out.exists())
        self.assertFalse((self.root / "artifacts" / "rootfs").exists())
        self.assertFalse((self.root / "qemu-argv.json").exists())
        cp_json = self.cli(self.build_args(out, "--dry-run", "--json"))
        self.assertEqual(cp_json.returncode, 0, msg=cp_json.stderr)
        plan = json.loads(cp_json.stdout)
        self.assertTrue(plan["dry_run"])
        self.assertEqual(plan["writes"], "none")
        self.assertEqual(plan["ipsw"]["sha256"], self.ipsw_sha)
        self.assertEqual(plan["ipsw"]["aea_members"], 2)
        self.assertEqual(plan["layout"]["image_size_bytes"], 512 * 1024)
        self.assertEqual(plan["vm"]["network"], "none")
        self.assertEqual(plan["vm"]["accel"], "kvm")
        self.assertIn("-nic", plan["vm"]["command"])
        self.assertNotIn(str(self.ipsw), " ".join(plan["vm"]["command"]))
        self.assertNotIn(str(self.ipsw), json.dumps(plan))
        self.assertNotIn("synthetic-key", json.dumps(plan))

    def test_build_success_is_deterministic_and_manifest_valid(self) -> None:
        out1 = self.root / "artifacts" / "out1"
        out2 = self.root / "artifacts" / "out2"
        _, manifest1 = self.build_success(out1)
        _, manifest2 = self.build_success(out2)
        image_name = "rootfs-base-0.1.0.img"
        self.assertEqual(
            sorted(p.name for p in out1.iterdir()),
            sorted([image_name, "manifest.json"]),
        )
        image1 = (out1 / image_name).read_bytes()
        image2 = (out2 / image_name).read_bytes()
        self.assertEqual(image1, image2)
        self.assertEqual(len(image1), 512 * 1024)
        self.assertEqual((out1 / "manifest.json").read_bytes(), (out2 / "manifest.json").read_bytes())
        self.assertEqual(manifest1, manifest2)
        self.assertEqual(build_mod.validate_manifest(manifest1, image_path=out1 / image_name), [])
        self.assertEqual(manifest1["schema_version"], 2)
        self.assertEqual(manifest1["kind"], "raphael-rootfs-base")
        self.assertEqual(manifest1["version"], "0.1.0")
        self.assertEqual(manifest1["commit"], "b" * 40)
        self.assertEqual(manifest1["ipsw"]["aea_members"], 2)
        self.assertEqual(manifest1["ipsw_build"], {
            "product_version": "18.7.8",
            "product_build": "22H352",
            "product_type": "iPhone11,8",
        })
        self.assertEqual(manifest1["layout"]["image_size_bytes"], 512 * 1024)
        self.assertEqual(manifest1["vm"]["accel"], "kvm")
        self.assertEqual(manifest1["vm"]["toolchain"]["tag"], self.pins["tag"])
        self.assertEqual(manifest1["vm"]["toolchain"]["kernel_sha256"], _sha256(self.vmlinuz))
        self.assertEqual(manifest1["vm"]["toolchain"]["initramfs_sha256"], _sha256(self.initramfs))
        self.assertEqual(manifest1["tools"]["guest"]["apfs_fuse_commit"], self.pins["apfs_fuse_commit"])
        self.assertEqual(manifest1["tools"]["guest"]["ldid_sha256"], self.pins["ldid_sha256"])
        self.assertEqual(manifest1["tools"]["guest"]["docker_image_id"], "sha256:" + "1" * 64)
        self.assertEqual(len(manifest1["assembly"]["components"]), 3)
        self.assertEqual(manifest1["assembly"]["components"][0]["component"], "OS")
        self.assertEqual(manifest1["assembly"]["components"][0]["source_format"], "aea")
        self.assertEqual(manifest1["assembly"]["components"][2]["source_format"], "raw-apfs")
        self.assertEqual(
            manifest1["assembly"]["firstboot"]["entries"], 15
        )
        self.assertFalse(manifest1["assembly"]["limitations"]["xattrs_preserved"])
        self.assertTrue(manifest1["assembly"]["limitations"]["hardlinks_preserved"])
        self.assertTrue(manifest1["assembly"]["limitations"]["kext_binaries_preserved"])
        self.assertEqual(manifest1["image"]["filename"], image_name)
        self.assertEqual(manifest1["image"]["size"], 512 * 1024)
        self.assertEqual(manifest1["image"]["sha256"], _sha256(image1))
        self.assertEqual(
            manifest1["inputs"]["board"]["sha256"],
            _sha256((self.root / "boards" / "raphael" / "board.toml").read_bytes()),
        )
        expected_scripts = sorted(p for _k, p in build_mod.ASSEMBLER_SCRIPTS)
        self.assertEqual([s["path"] for s in manifest1["inputs"]["scripts"]], expected_scripts)
        text = (out1 / "manifest.json").read_text(encoding="utf-8")
        self.assertNotIn(str(self.root), text)
        self.assertNotIn("PRIVATE KEY", text)
        self.assertNotIn("synthetic-key", text)
        argv = json.loads((self.root / "qemu-argv.json").read_text())
        self.assertIn("-accel", argv)
        self.assertIn("kvm", argv)
        self.assertIn("-nic", argv)
        self.assertIn("none", argv)
        self.assertIn("-no-reboot", argv)
        self.assertNotIn("synthetic-key", " ".join(argv))
        # Guest scripts staged into workdir are removed before publication.
        self.assertFalse((out1 / "scripts").exists())
        self.assertFalse((out1 / "vm-job.json").exists())
        self.assertFalse((out1 / "vm-result.json").exists())
        self.assertFalse((out1 / "scratch.img").exists())
        self.assertFalse((out1 / "aea-key.pem").exists())

    def test_non_aea_ipsw_build_without_key(self) -> None:
        ipsw = self.root / "inputs" / "plain.ipsw"
        _synthetic_ipsw(ipsw, with_aea=False)
        data = ipsw.read_bytes()
        out = self.root / "artifacts" / "plain"
        args = [
            "build", "--root", str(self.root), "--ipsw", str(ipsw),
            "--expected-sha256", _sha256(data), "--expected-size", str(len(data)),
            "--output", str(out), "--git-commit", "c" * 40,
        ]
        cp = self.cli(args)
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["ipsw"]["aea_members"], 0)
        self.assertTrue(all(c["source_format"] == "raw-apfs" for c in manifest["assembly"]["components"]))
        self.assertEqual(build_mod.validate_manifest(manifest, image_path=out / "rootfs-base-0.1.0.img"), [])

    def test_build_failures_do_not_publish_partial_output(self) -> None:
        cases = [
            ("fail", "QEMU build failed (rc=7)"),
            ("no_image", "did not produce expected image file"),
            ("wrong_size", "produced image size mismatch"),
            ("no_marker", "guest did not report success"),
            ("no_result", "guest did not produce vm-result.json"),
            ("bad_result", "guest result failed validation"),
            ("tamper_result", "guest result failed validation"),
            ("tamper_firstboot", "guest result failed validation"),
            ("bad_json_result", "vm-result.json unreadable"),
            ("symlink_result", "guest did not produce vm-result.json"),
        ]
        for index, (mode, needle) in enumerate(cases):
            with self.subTest(mode=mode):
                env = dict(self.env)
                env["FAKE_QEMU_MODE"] = mode
                out = self.root / "artifacts" / f"fail-{index}"
                cp = self.cli(self.build_args(out), env=env)
                self.assertEqual(cp.returncode, 1)
                self.assertIn("rootfs build: FAIL:", cp.stderr)
                self.assertIn(needle, cp.stderr)
                self.assertNotIn(str(self.root), cp.stderr)
                self.assertFalse(out.exists())
        env = dict(self.env)
        env["FAKE_FSCK_MODE"] = "fail"
        out = self.root / "artifacts" / "fsck-fail"
        cp = self.cli(self.build_args(out), env=env)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("fsck.hfsplus validation failed", cp.stderr)
        self.assertFalse(out.exists())
        leftovers = [
            p.name for p in (self.root / "artifacts").iterdir()
            if p.name.startswith(".fail-") or p.name.startswith(".fsck-")
        ]
        self.assertEqual(leftovers, [])

    def test_failed_build_preserves_existing_output_directory(self) -> None:
        out = self.root / "artifacts" / "existing"
        out.mkdir()
        sentinel = out / "sentinel.txt"
        sentinel.write_text("keep\n", encoding="utf-8")
        env = dict(self.env)
        env["FAKE_QEMU_MODE"] = "fail"
        cp = self.cli(self.build_args(out), env=env)
        self.assertEqual(cp.returncode, 1)
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep\n")

    def test_build_timeout_missing_fsck_and_missing_engine(self) -> None:
        env = dict(self.env)
        env["FAKE_QEMU_MODE"] = "timeout"
        out = self.root / "artifacts" / "timeout"
        cp = self.cli(self.build_args(out, "--timeout", "1"), env=env, timeout=20)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("timed out after 1s", cp.stderr)
        self.assertFalse(out.exists())
        no_fsck_bin = self.root / "bin-no-fsck"
        no_fsck_bin.mkdir()
        shutil.copy2(self.qemu, no_fsck_bin / "qemu-system-x86_64")
        env2 = dict(self.env)
        env2["PATH"] = f"{no_fsck_bin}:/usr/bin:/bin"
        out2 = self.root / "artifacts" / "no-fsck"
        cp = self.cli(self.build_args(out2), env=env2)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("missing host fsck.hfsplus", cp.stderr)
        self.assertFalse(out2.exists())
        empty_bin = self.root / "empty-bin"
        empty_bin.mkdir()
        env3 = dict(self.env)
        env3["PATH"] = str(empty_bin)
        out3 = self.root / "artifacts" / "no-engine"
        cp = self.cli(self.build_args(out3), env=env3)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("QEMU engine not found", cp.stderr)
        self.assertFalse(out3.exists())

    def test_key_and_toolchain_failures(self) -> None:
        out = self.root / "artifacts" / "keybad"
        args = self.build_args(out)
        args[args.index("--aea-key-pem") + 1] = str(self.root / "inputs" / "missing.pem")
        cp = self.cli(args)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("AEA key PEM path must be a regular file", cp.stderr)
        bad_key = self.root / "inputs" / "bad.pem"
        bad_key.write_text("not a key", encoding="utf-8")
        args = self.build_args(out)
        args[args.index("--aea-key-pem") + 1] = str(bad_key)
        cp = self.cli(args)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("not a valid PEM private key", cp.stderr)
        self.assertFalse(out.exists())
        # Corrupt toolchain hash -> validation failure before QEMU.
        (self.toolchain_dir / "vmlinuz").write_bytes(b"tampered")
        cp = self.cli(self.build_args(out))
        self.assertEqual(cp.returncode, 1)
        self.assertIn("VM toolchain validation failed", cp.stderr)
        self.assertFalse(out.exists())
        # Missing toolchain directory.
        shutil.rmtree(self.toolchain_dir)
        cp = self.cli(self.build_args(out))
        self.assertEqual(cp.returncode, 1)
        self.assertIn("VM toolchain directory missing", cp.stderr)
        self.assertFalse(out.exists())

    def test_bad_ipsw_and_fingerprint_fail_before_engine(self) -> None:
        out = self.root / "artifacts" / "bad"
        args = self.build_args(out)
        args[args.index("--ipsw") + 1] = str(self.root / "inputs" / "missing.ipsw")
        cp = self.cli(args)
        self.assertEqual(cp.returncode, 1)
        self.assertFalse(out.exists())
        args = self.build_args(out)
        args[args.index("--expected-sha256") + 1] = "0" * 64
        cp = self.cli(args)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("sha256 mismatch", cp.stderr)
        self.assertFalse(out.exists())
        args = self.build_args(out)
        args[args.index("--expected-size") + 1] = str(self.ipsw_size + 1)
        cp = self.cli(args)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("size mismatch", cp.stderr)
        bad_zip = self.root / "inputs" / "bad.ipsw"
        bad_zip.write_bytes(b"not a zip")
        args = self.build_args(out)
        args[args.index("--ipsw") + 1] = str(bad_zip)
        args[args.index("--expected-sha256") + 1] = _sha256(bad_zip.read_bytes())
        args[args.index("--expected-size") + 1] = str(bad_zip.stat().st_size)
        cp = self.cli(args)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("invalid IPSW ZIP", cp.stderr)
        self.assertFalse(out.exists())
        self.assertFalse((self.root / "qemu-argv.json").exists())

    def test_tracked_input_and_output_paths_are_rejected(self) -> None:
        tracked_zip = self.root / "image" / "fake.ipsw"
        _synthetic_ipsw(tracked_zip, with_aea=True)
        out = self.root / "artifacts" / "path-check"
        args = self.build_args(out)
        args[args.index("--ipsw") + 1] = str(tracked_zip)
        args[args.index("--expected-sha256") + 1] = _sha256(tracked_zip.read_bytes())
        args[args.index("--expected-size") + 1] = str(tracked_zip.stat().st_size)
        cp = self.cli(args)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("tracked repository path", cp.stderr)
        self.assertFalse(out.exists())
        bad_out = self.root / "boards" / "out"
        cp = self.cli(self.build_args(bad_out))
        self.assertEqual(cp.returncode, 1)
        self.assertIn("tracked repository path", cp.stderr)
        self.assertFalse(bad_out.exists())
        # Symlink output rejected.
        target = self.root / "artifacts" / "real-out"
        target.mkdir()
        link = self.root / "artifacts" / "link-out"
        link.symlink_to(target)
        cp = self.cli(self.build_args(link))
        self.assertEqual(cp.returncode, 1)
        self.assertIn("must not be a symlink", cp.stderr)
        # Tracked key PEM rejected.
        tracked_key = self.root / "image" / "fake.pem"
        tracked_key.write_bytes(self.key_pem.read_bytes())
        args = self.build_args(out)
        args[args.index("--aea-key-pem") + 1] = str(tracked_key)
        cp = self.cli(args)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("tracked repository path", cp.stderr)
        self.assertFalse(out.exists())

    def test_validate_manifest_cli_and_tamper_mutations(self) -> None:
        out, manifest = self.build_success(self.root / "artifacts" / "valid")
        image = out / "rootfs-base-0.1.0.img"
        manifest_path = out / "manifest.json"
        cp = self.cli(["validate-manifest", "--manifest", str(manifest_path), "--image", str(image)])
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertIn("rootfs manifest: OK", cp.stdout)
        cp = self.cli(["validate-manifest", "--manifest", str(manifest_path), "--image", str(image), "--json"])
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertTrue(json.loads(cp.stdout)["ok"])
        mutations: list[tuple[str, dict]] = []

        def mutate(label: str, fn) -> None:
            bad = copy.deepcopy(manifest)
            fn(bad)
            mutations.append((label, bad))

        mutate("schema", lambda m: m.__setitem__("schema_version", 1))
        mutate("kind", lambda m: m.__setitem__("kind", "other"))
        mutate("version", lambda m: m.__setitem__("version", "bad version"))
        mutate("commit", lambda m: m.__setitem__("commit", "short"))
        mutate("time-policy", lambda m: m.__setitem__("time_policy", "clock based"))
        mutate("board-hash", lambda m: m["inputs"]["board"].__setitem__("sha256", "0" * 64))
        mutate("board-path", lambda m: m["inputs"]["board"].__setitem__("path", "x"))
        mutate("scripts-path", lambda m: m["inputs"]["scripts"][0].__setitem__("path", "image/x.py"))
        mutate("scripts-hash", lambda m: m["inputs"]["scripts"][0].__setitem__("sha256", "0" * 64))
        mutate("scripts-order", lambda m: m["inputs"]["scripts"].reverse())
        mutate("scripts-count", lambda m: m["inputs"]["scripts"].pop())
        mutate("ipsw-hash", lambda m: m["ipsw"].__setitem__("sha256", "0" * 64))
        mutate("ipsw-size", lambda m: m["ipsw"].__setitem__("size", 0))
        mutate("ipsw-format", lambda m: m["ipsw"].__setitem__("format", "dmg"))
        mutate("ipsw-aea-count", lambda m: m["ipsw"].__setitem__("aea_members", 1))
        mutate("ipsw-build", lambda m: m["ipsw_build"].__setitem__("product_build", ""))
        mutate("layout-size", lambda m: m["layout"].__setitem__("image_size_bytes", 1))
        mutate("layout-missing", lambda m: m["layout"].pop("sparse"))
        mutate("vm-engine", lambda m: m["vm"].__setitem__("engine", ""))
        mutate("vm-accel", lambda m: m["vm"].__setitem__("accel", "tcg"))
        mutate("vm-toolchain", lambda m: m["vm"]["toolchain"].__setitem__("kernel_sha256", "0" * 64))
        mutate("vm-toolchain-json", lambda m: m["vm"]["toolchain"].__setitem__("toolchain_json_sha256", "0" * 64))
        mutate("tools-version", lambda m: m["tools"].__setitem__("build_rootfs", 99))
        mutate("tools-fsck", lambda m: m["tools"].__setitem__("fsck_hfsplus", ""))
        mutate("tools-guest-ldid", lambda m: m["tools"]["guest"].__setitem__("ldid_sha256", "0" * 64))
        mutate("tools-guest-docker", lambda m: m["tools"]["guest"].__setitem__("docker_image_id", "sha256:xx"))
        mutate("tools-guest-mismatch", lambda m: m["tools"]["guest"].__setitem__("vmlinuz_sha256", "0" * 64))
        mutate("component-role", lambda m: m["assembly"]["components"][0].__setitem__("component", "AppOS"))
        mutate("component-member", lambda m: m["assembly"]["components"][0].__setitem__("member", "../x.dmg.aea"))
        mutate("component-format", lambda m: m["assembly"]["components"][0].__setitem__("source_format", "raw-apfs"))
        mutate("component-aea-count", lambda m: m["assembly"]["components"][1].pop("aea"))
        mutate("component-raw-size", lambda m: m["assembly"]["components"][0].__setitem__("raw_size", 0))
        mutate("component-pac-count", lambda m: m["assembly"]["components"][0]["stats"].__setitem__("macho_resigned", 0))
        mutate("component-pac-map", lambda m: m["assembly"]["components"][0]["stats"].__setitem__("pac_rewritten", {"Bad": 1}))
        mutate("firstboot-sum", lambda m: m["assembly"]["firstboot"].__setitem__("directories", 1))
        mutate("firstboot-entries", lambda m: m["assembly"]["firstboot"].__setitem__("entries", 0))
        mutate("limits-xattr", lambda m: m["assembly"]["limitations"].__setitem__("xattrs_preserved", True))
        mutate("limits-kext", lambda m: m["assembly"]["limitations"].__setitem__("kext_binaries_preserved", False))
        mutate("stats-kext", lambda m: m["assembly"]["components"][0]["stats"].__setitem__("macho_kexts_preserved", 2))
        mutate("image-filename", lambda m: m["image"].__setitem__("filename", "other.img"))
        mutate("image-size", lambda m: m["image"].__setitem__("size", 1))
        mutate("image-sha", lambda m: m["image"].__setitem__("sha256", "0" * 64))
        mutate("image-sparse", lambda m: m["image"].__setitem__("sparse", False))
        mutate("cache-key", lambda m: m.__setitem__("cache_key", "0" * 64))
        mutate("missing-top", lambda m: m.pop("ipsw"))
        mutate("extra-top", lambda m: m.__setitem__("extra", 1))
        for label, bad in mutations:
            with self.subTest(label=label):
                self.assertTrue(build_mod.validate_manifest(bad, image_path=image), label)
                bad_path = out / f"bad-{label}.json"
                bad_path.write_text(json.dumps(bad), encoding="utf-8")
                cp = self.cli(["validate-manifest", "--manifest", str(bad_path), "--image", str(image)])
                self.assertEqual(cp.returncode, 1, msg=label)
        tampered_image = out / "tampered.img"
        tampered_image.write_bytes(image.read_bytes()[:-1])
        self.assertTrue(build_mod.validate_manifest(manifest, image_path=tampered_image))
        self.assertTrue(build_mod.validate_manifest(manifest, image_path=out / "missing.img"))
        link = out / "link.img"
        link.symlink_to(image)
        self.assertTrue(build_mod.validate_manifest(manifest, image_path=link))

    def test_tools_build_rootfs_subcommand(self) -> None:
        cp = subprocess.run(
            [sys.executable, str(TOOLS_BUILD), "rootfs", "--check-layout", "--root", str(self.root)],
            capture_output=True, text=True,
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertIn("layout: OK", cp.stdout)
        cp = subprocess.run(
            [
                sys.executable, str(TOOLS_BUILD), "rootfs",
                "--root", str(self.root),
                "--ipsw", str(self.ipsw),
                "--expected-sha256", self.ipsw_sha,
                "--expected-size", str(self.ipsw_size),
                "--git-commit", "b" * 40,
                "--output", str(self.root / "artifacts" / "tools-dry"),
                "--dry-run",
            ],
            capture_output=True, text=True, env=self.env,
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertIn("dry-run: no artifacts written", cp.stdout)
        self.assertFalse((self.root / "artifacts" / "tools-dry").exists())
        out, _ = self.build_success(self.root / "artifacts" / "tools-valid")
        cp = subprocess.run(
            [
                sys.executable, str(TOOLS_BUILD), "rootfs",
                "--validate-manifest", str(out / "manifest.json"),
                "--image", str(out / "rootfs-base-0.1.0.img"),
            ],
            capture_output=True, text=True,
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertIn("rootfs manifest: OK", cp.stdout)
        cp = subprocess.run(
            [sys.executable, str(TOOLS_BUILD), "rootfs", "--root", str(self.root)],
            capture_output=True, text=True, env=self.env,
        )
        self.assertEqual(cp.returncode, 2)
        self.assertIn("--ipsw is required", cp.stderr)
        cp = subprocess.run([sys.executable, str(TOOLS_BUILD), "--help"], capture_output=True, text=True)
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertIn("rootfs", cp.stdout)


if __name__ == "__main__":
    unittest.main()
