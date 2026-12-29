# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host tests for T-M2-04 image rootfs layout/orchestration.

These tests catch:
  - wrong root partition geometry/size calculations, overflowing or tiny
    partitions, overlapping boot/root ranges, bad filesystem/partition fields,
    or layout/manifest validators that accept tampered relationships;
  - missing/empty/bad ZIP IPSW inputs, wrong expected size/sha256, missing
    entry validation, or private inputs placed in tracked repository paths;
  - non-deterministic/unsafe container command construction (writable input
    mounts, network access, shell interpolation, missing isolation flags) and
    broken driver version/error/timeout propagation;
  - partial output publication, missing host fsck validation, manifest schema/
    hash/cache-key tampering, or wall-clock/private absolute path leakage;
  - missing tools/build rootfs subcommand behavior and container helper
    fingerprint/refusal checks (synthetic fixtures only, no private inputs).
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
import subprocess
import sys
import tempfile
import time
import tomllib
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LAYOUT = ROOT / "image" / "layout.py"
BUILD_ROOTFS = ROOT / "image" / "build_rootfs.py"
ASSEMBLE_SCRIPT = ROOT / "image" / "container" / "assemble_rootfs.sh"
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


FAKE_ENGINE = """#!{python}
import json, os, sys, time
from pathlib import Path
argv = sys.argv[1:]
mode = os.environ.get("FAKE_ENGINE_MODE", "success")
if argv[:1] == ["--version"]:
    rc = int(os.environ.get("FAKE_ENGINE_VERSION_RC", "0"))
    if rc:
        print("fake engine version failure", file=sys.stderr)
        sys.exit(rc)
    print(os.environ.get("FAKE_ENGINE_VERSION", "fake-docker 1.2.3"))
    sys.exit(0)
if argv[:1] == ["run"]:
    if os.environ.get("FAKE_ENGINE_SIMPLE") == "1":
        if mode == "fail":
            print("simulated simple failure", file=sys.stderr)
            sys.exit(7)
        if mode == "timeout":
            time.sleep(30)
        print("fake container simple ok")
        sys.exit(0)
    if os.environ.get("FAKE_ENGINE_ARGV_FILE"):
        Path(os.environ["FAKE_ENGINE_ARGV_FILE"]).write_text(
            json.dumps(argv), encoding="utf-8"
        )
    if mode == "fail":
        print("simulated container failure at " + os.environ.get("FAKE_ENGINE_WORK", "<work>"), file=sys.stderr)
        sys.exit(7)
    if mode == "timeout":
        time.sleep(30)
        sys.exit(0)
    host_work = None
    for idx, item in enumerate(argv):
        if item == "-v":
            spec = argv[idx + 1]
            parts = spec.split(":")
            if len(parts) >= 3 and parts[1] == "/workspace":
                host_work = Path(parts[0])
    out = argv[argv.index("--output") + 1]
    image_size = int(argv[argv.index("--image-size") + 1])
    name = out.rsplit("/", 1)[-1]
    if mode == "no_image":
        sys.exit(0)
    if host_work is None:
        print("no workspace mount", file=sys.stderr)
        sys.exit(9)
    path = host_work / name
    if mode == "wrong_size":
        path.write_bytes(b"short")
        sys.exit(0)
    with path.open("wb") as handle:
        handle.write(b"RAPHAEL-SYNTHETIC-ROOTFS\\n")
        handle.seek(image_size - 1)
        handle.write(b"\\0")
    print("fake container built " + name)
    sys.exit(0)
print("unexpected fake engine args: " + repr(argv), file=sys.stderr)
sys.exit(2)
"""

FAKE_FSCK = """#!{python}
import os, sys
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
"""

FAKE_UNZIP = """#!/bin/sh
if [ -n "${FAKE_UNZIP_MARKER:-}" ]; then
    : > "$FAKE_UNZIP_MARKER"
fi
if [ "${FAKE_UNZIP_MODE:-ok}" = "fail" ]; then
    echo "fake unzip failure" >&2
    exit 1
fi
out=""
while [ $# -gt 0 ]; do
    case "$1" in
        -d) out="$2"; shift 2 ;;
        -q) shift ;;
        *) shift ;;
    esac
done
[ -n "$out" ] || exit 2
mkdir -p "$out"
printf 'synthetic' > "$out/payload.txt"
exit 0
"""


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

        def add(label: str, mutate, needle: str, *, use_boot: bool = True) -> None:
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
        add("boot-overlap", lambda s, b: (b.update(partition_lba_start=100, partition_lba_end=3000), s.__setitem__("boot_size_bytes", hex(2901 * 4096)), None)[2], "overlap")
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

        storage = base_storage()
        with self.assertRaises(layout_mod.LayoutError) as ctx:
            layout_mod.compute_layout(storage, base_boot(), image_size_bytes=256 * 1024)
        self.assertIn("must equal the root partition size", str(ctx.exception))
        with self.assertRaises(layout_mod.LayoutError):
            layout_mod.compute_layout(object(), base_boot())

    def test_validate_layout_dict_catches_tampering(self) -> None:
        valid = layout_mod.compute_layout(base_storage(), base_boot()).to_manifest_dict()
        self.assertEqual(layout_mod.validate_layout_dict(valid), [])
        mutations = []

        def mutate(label: str, fn) -> None:
            data = copy.deepcopy(valid)
            fn(data)
            mutations.append((label, data))

        mutate("schema", lambda d: d.__setitem__("schema_version", 2))
        mutate("sector", lambda d: d.__setitem__("sector_size", 1000))
        mutate("fs", lambda d: d.__setitem__("root_fs", "apfs"))
        mutate("partition", lambda d: d.__setitem__("root_partition", ""))
        mutate("lba", lambda d: d.__setitem__("root_lba_end", d["root_lba_start"] - 1))
        mutate("sectors", lambda d: d.__setitem__("partition_sectors", d["partition_sectors"] + 1))
        mutate("partition-size", lambda d: d.__setitem__("partition_size_bytes", d["partition_size_bytes"] + 4096))
        mutate("image-size", lambda d: d.__setitem__("image_size_bytes", d["image_size_bytes"] - 4096))
        mutate("sparse", lambda d: d.__setitem__("sparse", False))
        mutate("header-offset", lambda d: d["hfsplus"].__setitem__("volume_header_offset", 2048))
        mutate("header-size", lambda d: d["hfsplus"].__setitem__("volume_header_size", 256))
        mutate("alternate", lambda d: d["hfsplus"].__setitem__("alternate_volume_header_offset", 0))
        mutate("missing-key", lambda d: d.pop("sparse"))
        mutate("extra-key", lambda d: d.__setitem__("extra", 1))
        for label, data in mutations:
            with self.subTest(label=label):
                self.assertTrue(layout_mod.validate_layout_dict(data), label)

    def test_layout_cli_and_bad_board_failures(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            board_path = root / "boards" / "raphael" / "board.toml"
            board_path.parent.mkdir(parents=True)
            board_path.write_text(BASE_BOARD, encoding="utf-8")
            cp = subprocess.run(
                [sys.executable, str(LAYOUT), "validate", "--root", str(root)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(cp.returncode, 0, msg=cp.stderr)
            self.assertIn("layout: OK", cp.stdout)
            cp = subprocess.run(
                [sys.executable, str(LAYOUT), "show", "--root", str(root), "--json"],
                capture_output=True,
                text=True,
            )
            self.assertEqual(cp.returncode, 0, msg=cp.stderr)
            payload = json.loads(cp.stdout)
            self.assertEqual(payload["layout"]["image_size_bytes"], 512 * 1024)
            board_path.write_text(BASE_BOARD.replace("root_fs = \"hfsplus\"", "root_fs = \"apfs\""), encoding="utf-8")
            cp = subprocess.run(
                [sys.executable, str(LAYOUT), "validate", "--root", str(root)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(cp.returncode, 1)
            self.assertIn("layout: FAIL", cp.stderr)


class IpswInspectionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.zip_path = _make_zip(self.dir / "synthetic.ipsw")
        self.data = self.zip_path.read_bytes()
        self.digest = _sha256(self.data)

    def test_inspect_ipsw_valid_and_fingerprint_mismatches(self) -> None:
        info = build_mod.inspect_ipsw(
            self.zip_path,
            expected_sha256=self.digest,
            expected_size=len(self.data),
        )
        self.assertEqual(info.size, len(self.data))
        self.assertEqual(info.sha256, self.digest)
        self.assertEqual(info.format, "zip")
        with self.assertRaises(build_mod.RootfsBuildError) as ctx:
            build_mod.inspect_ipsw(self.zip_path, expected_sha256="0" * 64)
        self.assertIn("sha256 mismatch", str(ctx.exception))
        with self.assertRaises(build_mod.RootfsBuildError) as ctx:
            build_mod.inspect_ipsw(self.zip_path, expected_size=len(self.data) + 1)
        self.assertIn("size mismatch", str(ctx.exception))
        with self.assertRaises(build_mod.RootfsBuildError):
            build_mod.inspect_ipsw(self.zip_path, expected_sha256="BAD")
        with self.assertRaises(build_mod.RootfsBuildError):
            build_mod.inspect_ipsw(self.zip_path, expected_size=0)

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
        truncated = self.dir / "truncated.ipsw"
        truncated.write_bytes(self.data[: len(self.data) // 2])
        with self.assertRaises(build_mod.RootfsBuildError):
            build_mod.inspect_ipsw(truncated)
        no_entries = self.dir / "no-entries.ipsw"
        with zipfile.ZipFile(no_entries, "w"):
            pass
        with self.assertRaises(build_mod.RootfsBuildError) as ctx:
            build_mod.inspect_ipsw(no_entries)
        self.assertIn("no entries", str(ctx.exception))


class ContainerDriverTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        _write_executable(self.bin / "docker", FAKE_ENGINE.format(python=sys.executable))

    def _call_command(self, **overrides):
        layout = layout_mod.compute_layout(base_storage(), base_boot())
        kwargs = dict(
            engine_path=str(self.bin / "docker"),
            container_image="ubuntu:24.04",
            ipsw_path=self.root / "inputs" / "private.ipsw",
            assembly_script=self.root / "image" / "assemble_rootfs.sh",
            work_dir=self.root / "artifacts" / ".work",
            layout=layout,
            ipsw=build_mod.IpswInfo(size=1234, sha256="a" * 64),
            image_name="rootfs-base-0.1.0.img",
            uid=1000,
            gid=1000,
        )
        kwargs.update(overrides)
        return build_mod.build_container_command(**kwargs)

    def test_command_construction_is_deterministic_and_isolated(self) -> None:
        first = self._call_command()
        second = self._call_command()
        self.assertEqual(first, second)
        self.assertIsInstance(first, tuple)
        joined = "\x00".join(first)
        for expected in (
            "run",
            "--rm",
            "--pull=never",
            "--network",
            "none",
            "--read-only",
            "--cap-drop",
            "ALL",
            "--security-opt",
            "no-new-privileges",
            "--user",
            "1000:1000",
            "--workdir",
            "/workspace",
            "--entrypoint",
            "/bin/bash",
            "ubuntu:24.04",
            "/opt/raphael/assemble_rootfs.sh",
            "--ipsw-sha256",
            "a" * 64,
            "--ipsw-size",
            "1234",
            "--image-size",
            str(512 * 1024),
            "--sector-size",
            "4096",
            "--volume-label",
            "raphael",
        ):
            self.assertIn(expected, first)
        self.assertIn(f"{self.root}/inputs/private.ipsw:/input/ipsw:ro", first)
        self.assertIn(f"{self.root}/artifacts/.work:/workspace:rw", first)
        self.assertIn(f"{self.root}/image/assemble_rootfs.sh:/opt/raphael/assemble_rootfs.sh:ro", first)
        self.assertNotIn("sh", first)
        self.assertNotIn("-c", first)
        self.assertNotIn("/inputs/private.ipsw:rw", joined)

    def test_command_rejects_colon_paths_and_bad_names(self) -> None:
        with self.assertRaises(build_mod.RootfsBuildError) as ctx:
            self._call_command(ipsw_path=self.root / "a:b.ipsw")
        self.assertIn("contains ':'", str(ctx.exception))
        with self.assertRaises(build_mod.RootfsBuildError):
            self._call_command(work_dir=self.root / "a:b")
        with self.assertRaises(build_mod.RootfsBuildError):
            self._call_command(image_name="../escape.img")
        with self.assertRaises(build_mod.RootfsBuildError):
            self._call_command(container_image="")

    def test_driver_version_run_and_error_propagation(self) -> None:
        env = dict(os.environ)
        env["PATH"] = str(self.bin)
        env["FAKE_ENGINE_VERSION"] = "fake-docker 9.9"
        env["FAKE_ENGINE_SIMPLE"] = "1"
        old_env = dict(os.environ)
        os.environ.clear()
        os.environ.update(env)
        try:
            driver = build_mod.ContainerDriver("docker", "ubuntu:24.04")
            self.assertEqual(driver.name, "docker")
            self.assertEqual(driver.version(), "fake-docker 9.9")
            result = driver.run([driver.executable, "run"], timeout=5)
            self.assertEqual(result.returncode, 0)
            self.assertFalse(result.timed_out)
            os.environ["FAKE_ENGINE_MODE"] = "fail"
            result = driver.run([driver.executable, "run"], timeout=5)
            self.assertEqual(result.returncode, 7)
            self.assertIn("simulated", result.stderr)
            os.environ["FAKE_ENGINE_MODE"] = "timeout"
            started = time.monotonic()
            result = driver.run([driver.executable, "run"], timeout=1)
            self.assertTrue(result.timed_out)
            self.assertLess(time.monotonic() - started, 8)
            os.environ["FAKE_ENGINE_MODE"] = "success"
            os.environ["FAKE_ENGINE_VERSION_RC"] = "3"
            with self.assertRaises(build_mod.RootfsBuildError) as ctx:
                driver.version()
            self.assertIn("version probe failed", str(ctx.exception))
        finally:
            os.environ.clear()
            os.environ.update(old_env)
        with self.assertRaises(build_mod.RootfsBuildError):
            build_mod.ContainerDriver(str(self.root / "missing-engine"), "ubuntu:24.04")
        with self.assertRaises(build_mod.RootfsBuildError):
            build_mod._resolve_engine("definitely-not-a-real-engine-xyz")


class RootfsFixture(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        (self.root / "boards" / "raphael").mkdir(parents=True)
        (self.root / "boards" / "raphael" / "board.toml").write_text(
            BASE_BOARD, encoding="utf-8"
        )
        (self.root / "VERSION").write_text("0.1.0\n", encoding="utf-8")
        (self.root / "image" / "container").mkdir(parents=True)
        shutil.copy2(LAYOUT, self.root / "image" / "layout.py")
        shutil.copy2(BUILD_ROOTFS, self.root / "image" / "build_rootfs.py")
        shutil.copy2(ASSEMBLE_SCRIPT, self.root / "image" / "container" / "assemble_rootfs.sh")
        (self.root / "inputs").mkdir()
        (self.root / "artifacts").mkdir()
        self.ipsw = _make_zip(self.root / "inputs" / "synthetic.ipsw")
        self.ipsw_data = self.ipsw.read_bytes()
        self.ipsw_sha = _sha256(self.ipsw_data)
        self.ipsw_size = len(self.ipsw_data)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.engine = self.bin / "docker"
        _write_executable(self.engine, FAKE_ENGINE.format(python=sys.executable))
        _write_executable(self.bin / "fsck.hfsplus", FAKE_FSCK.format(python=sys.executable))
        self.env = dict(os.environ)
        self.env["PATH"] = str(self.bin)
        self.env["FAKE_ENGINE_MODE"] = "success"
        self.env["FAKE_ENGINE_VERSION"] = "fake-docker 1.2.3"
        self.env["FAKE_FSCK_MODE"] = "ok"
        self.env["FAKE_ENGINE_ARGV_FILE"] = str(self.root / "engine-argv.json")

    def cli(
        self,
        extra: list[str],
        *,
        env: dict[str, str] | None = None,
        timeout: int = 30,
    ) -> subprocess.CompletedProcess:
        cmd = [sys.executable, str(BUILD_ROOTFS), *extra]
        return subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            env=env if env is not None else self.env,
            timeout=timeout,
        )

    def build_args(self, output: Path | None = None, *extra: str) -> list[str]:
        out = output if output is not None else self.root / "artifacts" / "rootfs" / "0.1.0"
        return [
            "build",
            "--root",
            str(self.root),
            "--ipsw",
            str(self.ipsw),
            "--expected-sha256",
            self.ipsw_sha,
            "--expected-size",
            str(self.ipsw_size),
            "--output",
            str(out),
            "--git-commit",
            "b" * 40,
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
        self.assertIn(str(512 * 1024), cp.stdout)
        self.assertFalse(out.exists())
        self.assertFalse((self.root / "artifacts" / "rootfs").exists())
        self.assertFalse((self.root / "engine-argv.json").exists())
        cp_json = self.cli(self.build_args(out, "--dry-run", "--json"))
        self.assertEqual(cp_json.returncode, 0, msg=cp_json.stderr)
        plan = json.loads(cp_json.stdout)
        self.assertTrue(plan["dry_run"])
        self.assertEqual(plan["writes"], "none")
        self.assertEqual(plan["ipsw"]["sha256"], self.ipsw_sha)
        self.assertEqual(plan["ipsw"]["size"], self.ipsw_size)
        self.assertEqual(plan["layout"]["image_size_bytes"], 512 * 1024)
        self.assertEqual(plan["container"]["network"], "none")
        self.assertIn("--read-only", plan["container"]["command"])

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
        self.assertEqual((out1 / "manifest.json").read_bytes(), (out2 / "manifest.json").read_bytes())
        self.assertEqual(manifest1, manifest2)
        self.assertEqual(build_mod.validate_manifest(manifest1, image_path=out1 / image_name), [])
        self.assertEqual(manifest1["schema_version"], 1)
        self.assertEqual(manifest1["kind"], "raphael-rootfs-base")
        self.assertEqual(manifest1["version"], "0.1.0")
        self.assertEqual(manifest1["commit"], "b" * 40)
        self.assertEqual(manifest1["ipsw"], {
            "size": self.ipsw_size,
            "sha256": self.ipsw_sha,
            "format": "zip",
        })
        self.assertEqual(manifest1["layout"]["image_size_bytes"], 512 * 1024)
        self.assertEqual(manifest1["image"]["filename"], image_name)
        self.assertEqual(manifest1["image"]["size"], 512 * 1024)
        self.assertEqual(manifest1["image"]["sha256"], _sha256(image1))
        self.assertEqual(
            manifest1["inputs"]["board"]["sha256"],
            _sha256((self.root / "boards" / "raphael" / "board.toml").read_bytes()),
        )
        self.assertEqual(
            manifest1["inputs"]["assembly_script"]["sha256"],
            _sha256(ASSEMBLE_SCRIPT.read_bytes()),
        )
        self.assertEqual(manifest1["container"]["engine"], "docker")
        self.assertEqual(manifest1["container"]["engine_version"], "fake-docker 1.2.3")
        self.assertEqual(manifest1["container"]["network"], "none")
        self.assertEqual(manifest1["tools"]["fsck_hfsplus"], "fsck.hfsplus: version fake-1.0")
        text = (out1 / "manifest.json").read_text(encoding="utf-8")
        self.assertNotIn(str(self.root), text)
        argv = json.loads((self.root / "engine-argv.json").read_text())
        self.assertIn("--read-only", argv)
        self.assertIn("--network", argv)
        self.assertIn("none", argv)
        self.assertIn("--rm", argv)

    def test_build_failures_do_not_publish_partial_output(self) -> None:
        cases = [
            ("fail", "container build failed (rc=7)"),
            ("no_image", "did not produce expected image file"),
            ("wrong_size", "produced image size mismatch"),
        ]
        for index, (mode, needle) in enumerate(cases):
            with self.subTest(mode=mode):
                env = dict(self.env)
                env["FAKE_ENGINE_MODE"] = mode
                out = self.root / "artifacts" / f"fail-{index}"
                cp = self.cli(self.build_args(out), env=env)
                self.assertEqual(cp.returncode, 1)
                self.assertIn("rootfs build: FAIL:", cp.stderr)
                self.assertIn(needle, cp.stderr)
                self.assertFalse(out.exists())
        env = dict(self.env)
        env["FAKE_FSCK_MODE"] = "fail"
        out = self.root / "artifacts" / "fsck-fail"
        cp = self.cli(self.build_args(out), env=env)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("fsck.hfsplus validation failed", cp.stderr)
        self.assertFalse(out.exists())
        leftovers = [
            p.name
            for p in (self.root / "artifacts").iterdir()
            if p.name.startswith(".fail-") or p.name.startswith(".fsck-")
        ]
        self.assertEqual(leftovers, [])

    def test_failed_build_preserves_existing_output_directory(self) -> None:
        out = self.root / "artifacts" / "existing"
        out.mkdir()
        sentinel = out / "sentinel.txt"
        sentinel.write_text("keep\n", encoding="utf-8")
        env = dict(self.env)
        env["FAKE_ENGINE_MODE"] = "fail"
        cp = self.cli(self.build_args(out), env=env)
        self.assertEqual(cp.returncode, 1)
        self.assertEqual(sentinel.read_text(encoding="utf-8"), "keep\n")

    def test_build_timeout_missing_fsck_and_missing_engine(self) -> None:
        env = dict(self.env)
        env["FAKE_ENGINE_MODE"] = "timeout"
        out = self.root / "artifacts" / "timeout"
        cp = self.cli(self.build_args(out, "--timeout", "1"), env=env, timeout=20)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("timed out after 1s", cp.stderr)
        self.assertFalse(out.exists())

        no_fsck_bin = self.root / "bin-no-fsck"
        no_fsck_bin.mkdir()
        shutil.copy2(self.engine, no_fsck_bin / "docker")
        env2 = dict(self.env)
        env2["PATH"] = str(no_fsck_bin)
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
        self.assertIn("container engine not found", cp.stderr)
        self.assertFalse(out3.exists())

    def test_bad_ipsw_and_fingerprint_fail_before_engine(self) -> None:
        out = self.root / "artifacts" / "bad"
        # missing input
        args = self.build_args(out)
        args[args.index("--ipsw") + 1] = str(self.root / "inputs" / "missing.ipsw")
        cp = self.cli(args)
        self.assertEqual(cp.returncode, 1)
        self.assertFalse(out.exists())
        # wrong expected sha
        args = self.build_args(out)
        args[args.index("--expected-sha256") + 1] = "0" * 64
        cp = self.cli(args)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("sha256 mismatch", cp.stderr)
        self.assertFalse(out.exists())
        # wrong expected size
        args = self.build_args(out)
        args[args.index("--expected-size") + 1] = str(self.ipsw_size + 1)
        cp = self.cli(args)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("size mismatch", cp.stderr)
        # bad zip
        bad_zip = self.root / "inputs" / "bad.ipsw"
        bad_zip.write_bytes(b"not a zip")
        args = self.build_args(out)
        args[args.index("--ipsw") + 1] = str(bad_zip)
        args[args.index("--expected-sha256") + 1] = _sha256(bad_zip.read_bytes())
        args[args.index("--expected-size") + 1] = str(bad_zip.stat().st_size)
        cp = self.cli(args)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("invalid IPSW ZIP", cp.stderr)
        self.assertFalse((self.root / "engine-argv.json").exists())

    def test_tracked_input_and_output_paths_are_rejected(self) -> None:
        tracked_zip = self.root / "image" / "fake.ipsw"
        tracked_zip.parent.mkdir(parents=True, exist_ok=True)
        _make_zip(tracked_zip)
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

        # Outside the repository root is allowed for private inputs.
        outside = self.root.parent / f"outside-{os.getpid()}.ipsw"
        try:
            _make_zip(outside)
            cp = self.cli(
                [
                    "build",
                    "--root",
                    str(self.root),
                    "--ipsw",
                    str(outside),
                    "--expected-sha256",
                    _sha256(outside.read_bytes()),
                    "--expected-size",
                    str(outside.stat().st_size),
                    "--output",
                    str(out),
                    "--git-commit",
                    "b" * 40,
                    "--dry-run",
                ]
            )
            self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        finally:
            outside.unlink(missing_ok=True)

    def test_validate_manifest_cli_and_tamper_mutations(self) -> None:
        out, manifest = self.build_success(self.root / "artifacts" / "valid")
        image = out / "rootfs-base-0.1.0.img"
        manifest_path = out / "manifest.json"
        cp = self.cli(
            ["validate-manifest", "--manifest", str(manifest_path), "--image", str(image)]
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertIn("rootfs manifest: OK", cp.stdout)
        cp = self.cli(
            ["validate-manifest", "--manifest", str(manifest_path), "--image", str(image), "--json"]
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertTrue(json.loads(cp.stdout)["ok"])

        # Mutations must all be rejected by validate_manifest.
        mutations: list[tuple[str, dict]] = []

        def mutate(label: str, fn) -> None:
            bad = copy.deepcopy(manifest)
            fn(bad)
            mutations.append((label, bad))

        mutate("schema", lambda m: m.__setitem__("schema_version", 2))
        mutate("kind", lambda m: m.__setitem__("kind", "other"))
        mutate("version", lambda m: m.__setitem__("version", "bad version"))
        mutate("commit", lambda m: m.__setitem__("commit", "short"))
        mutate("time-policy", lambda m: m.__setitem__("time_policy", "clock based"))
        mutate("board-json-hash", lambda m: m["inputs"]["board"].__setitem__("sha256", "0" * 64))
        mutate("assembly-path", lambda m: m["inputs"]["assembly_script"].__setitem__("path", "x"))
        mutate("ipsw-hash", lambda m: m["ipsw"].__setitem__("sha256", "0" * 64))
        mutate("ipsw-size", lambda m: m["ipsw"].__setitem__("size", 0))
        mutate("ipsw-format", lambda m: m["ipsw"].__setitem__("format", "dmg"))
        mutate("layout-size", lambda m: m["layout"].__setitem__("image_size_bytes", 1))
        mutate("layout-missing", lambda m: m["layout"].pop("sparse"))
        mutate("container-network", lambda m: m["container"].__setitem__("network", "bridge"))
        mutate("container-engine", lambda m: m["container"].__setitem__("engine", ""))
        mutate("tools-version", lambda m: m["tools"].__setitem__("build_rootfs", 99))
        mutate("tools-fsck", lambda m: m["tools"].__setitem__("fsck_hfsplus", ""))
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
                cp = self.cli(
                    [
                        "validate-manifest",
                        "--manifest",
                        str(bad_path),
                        "--image",
                        str(image),
                    ]
                )
                self.assertEqual(cp.returncode, 1, msg=label)

        # Image tampering and missing image are rejected too.
        tampered_image = out / "tampered.img"
        tampered_image.write_bytes(image.read_bytes()[:-1])
        self.assertTrue(build_mod.validate_manifest(manifest, image_path=tampered_image))
        self.assertTrue(
            build_mod.validate_manifest(manifest, image_path=out / "missing.img")
        )

    def test_tools_build_rootfs_subcommand(self) -> None:
        cp = subprocess.run(
            [sys.executable, str(TOOLS_BUILD), "rootfs", "--check-layout", "--root", str(self.root)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertIn("layout: OK", cp.stdout)

        cp = subprocess.run(
            [
                sys.executable,
                str(TOOLS_BUILD),
                "rootfs",
                "--root",
                str(self.root),
                "--ipsw",
                str(self.ipsw),
                "--expected-sha256",
                self.ipsw_sha,
                "--expected-size",
                str(self.ipsw_size),
                "--git-commit",
                "b" * 40,
                "--output",
                str(self.root / "artifacts" / "tools-dry"),
                "--dry-run",
            ],
            capture_output=True,
            text=True,
            env=self.env,
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertIn("dry-run: no artifacts written", cp.stdout)
        self.assertFalse((self.root / "artifacts" / "tools-dry").exists())

        out, _ = self.build_success(self.root / "artifacts" / "tools-valid")
        cp = subprocess.run(
            [
                sys.executable,
                str(TOOLS_BUILD),
                "rootfs",
                "--validate-manifest",
                str(out / "manifest.json"),
                "--image",
                str(out / "rootfs-base-0.1.0.img"),
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertIn("rootfs manifest: OK", cp.stdout)

        cp = subprocess.run(
            [sys.executable, str(TOOLS_BUILD), "rootfs", "--root", str(self.root)],
            capture_output=True,
            text=True,
            env=self.env,
        )
        self.assertEqual(cp.returncode, 2)
        self.assertIn("--ipsw is required", cp.stderr)

        cp = subprocess.run(
            [sys.executable, str(TOOLS_BUILD), "--help"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertIn("rootfs", cp.stdout)


class ContainerHelperScriptTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        for tool in ("sha256sum", "stat", "mktemp", "rm", "cat", "mkdir"):
            src = shutil.which(tool)
            assert src is not None
            (self.bin / tool).symlink_to(src)
        self.unzip = self.bin / "unzip"
        _write_executable(self.unzip, FAKE_UNZIP)
        self.ipsw = _make_zip(self.root / "synthetic.ipsw")
        self.data = self.ipsw.read_bytes()
        self.sha = _sha256(self.data)
        self.env = dict(os.environ)
        self.env["PATH"] = str(self.bin)
        self.marker = self.root / "unzip-called"

    def run_script(self, extra: list[str] | None = None, env: dict[str, str] | None = None):
        args = [
            "--ipsw",
            str(self.ipsw),
            "--ipsw-sha256",
            self.sha,
            "--ipsw-size",
            str(len(self.data)),
            "--output",
            "/workspace/rootfs-base-0.1.0.img",
            "--image-size",
            str(512 * 1024),
            "--sector-size",
            "4096",
            "--volume-label",
            "raphael",
        ]
        if extra is not None:
            args = extra
        return subprocess.run(
            ["/bin/bash", str(ASSEMBLE_SCRIPT), *args],
            capture_output=True,
            text=True,
            env=env if env is not None else self.env,
        )

    def test_script_is_executable_and_syntax_valid(self) -> None:
        self.assertTrue(ASSEMBLE_SCRIPT.stat().st_mode & stat.S_IXUSR)
        cp = subprocess.run(["/bin/bash", "-n", str(ASSEMBLE_SCRIPT)], capture_output=True, text=True)
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)

    def test_script_missing_tool_and_bad_fingerprint(self) -> None:
        env = dict(self.env)
        env["FAKE_UNZIP_MARKER"] = str(self.marker)
        bad_sha = [
            "--ipsw", str(self.ipsw), "--ipsw-sha256", "0" * 64,
            "--ipsw-size", str(len(self.data)),
            "--output", "/workspace/rootfs-base-0.1.0.img",
            "--image-size", str(512 * 1024), "--sector-size", "4096",
            "--volume-label", "raphael",
        ]
        cp = self.run_script(bad_sha, env)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("IPSW sha256 mismatch", cp.stderr)
        self.assertFalse(self.marker.exists())
        self.assertFalse(Path("/workspace/rootfs-base-0.1.0.img").exists())

        bad_size = list(bad_sha)
        bad_size[3] = self.sha
        bad_size[5] = str(len(self.data) + 1)
        cp = self.run_script(bad_size, env)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("IPSW size mismatch", cp.stderr)
        self.assertFalse(self.marker.exists())

        (self.bin / "unzip").unlink()
        cp = self.run_script(env=env)
        self.assertEqual(cp.returncode, 3)
        self.assertIn("missing required container tool: unzip", cp.stderr)

    def test_script_unpacks_then_explicitly_refuses_incomplete_image(self) -> None:
        env = dict(self.env)
        env["FAKE_UNZIP_MARKER"] = str(self.marker)
        cp = self.run_script(env=env)
        self.assertEqual(cp.returncode, 4)
        self.assertIn("unsupported", cp.stderr)
        self.assertIn("refusing to publish incomplete rootfs", cp.stderr)
        self.assertTrue(self.marker.exists())

        self.marker.unlink(missing_ok=True)
        env["FAKE_UNZIP_MODE"] = "fail"
        cp = self.run_script(env=env)
        self.assertEqual(cp.returncode, 2)
        self.assertIn("IPSW unpack failed", cp.stderr)
        self.assertTrue(self.marker.exists())

    def test_script_argument_validation(self) -> None:
        cp = self.run_script(extra=["--unknown"])
        self.assertEqual(cp.returncode, 2)
        cp = self.run_script(extra=["--ipsw", "/x"])
        self.assertEqual(cp.returncode, 2)
        self.assertIn("--ipsw-sha256", cp.stderr)


if __name__ == "__main__":
    unittest.main()
