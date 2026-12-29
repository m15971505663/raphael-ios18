#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Guest-side rootfs assembly for the one-shot QEMU VM (T-M2-18).

Runs as root inside the ephemeral initramfs VM built by image/vm/Dockerfile.
Inputs: private IPSW exposed read-only via 9p at /mnt/ipsw, the tool scripts
via /workspace/scripts, and a job description /workspace/vm-job.json.
Outputs: a sparse HFS+ image on the virtio block device configured by the
host plus /workspace/vm-result.json (deterministic, no private paths/key
material).

Pipeline:
  1. verify IPSW size/sha256 and parse BuildManifest.plist (OS,
     Cryptex1,SystemOS, Cryptex1,AppOS paths);
  2. format the target HFS+ image on the virtio block device and mount it
     read-write with the guest kernel HFS+ driver;
  3. for each Apple component: stream the ZIP member (AEA1 profile-1 decrypt
     for .aea, raw copy for plain .dmg), verify APFS NXSB magic, mount read-only
     with pinned apfs-fuse, walk the tree in sorted order, copy metadata
     (uid/gid/mode/symlink/hardlink/device node), rewrite non-NOP-space arm64e
     PAC instructions and re-sign modified Mach-O files ad-hoc with pinned
     ldid while preserving entitlements;
  4. apply image/firstboot.py minimal directories/symlinks/device nodes;
  5. unmount and emit vm-result.json.

APFS xattrs (including com.apple.decmpfs/ResourceFork on the decompressed
FUSE view) are intentionally not copied; firstboot records this limitation.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import plistlib
import re
import stat
import subprocess
import sys
import time
import zipfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import aea  # noqa: E402
import firstboot  # noqa: E402
import macho_sign  # noqa: E402
import pacstrip  # noqa: E402

SCHEMA_VERSION = 1
GUEST_CLOCK_EPOCH = 1735689600  # 2025-01-01T00:00:00Z; deterministic HFS+ times
APFS_MAGIC_OFFSET = 32
APFS_MAGIC = b"NXSB"
APFS_FUSE = "/opt/raphael/bin/apfs-fuse"
LDID = "/opt/raphael/bin/ldid"
MKFS_HFSPLUS = "/usr/sbin/mkfs.hfsplus"
MKFS_EXT4 = "/usr/sbin/mkfs.ext4"
UMOUNT = "/usr/bin/umount"
MACHO_MAGICS = frozenset(
    {0xFEEDFACF, 0xCFFAEDFE, 0xFEEDFACE, 0xCEFAEDFE, 0xBEBAFECA, 0xBFBAFECA}
)
MACHO_FILETYPE_KEXT = 11
IPSW_MOUNT = Path("/mnt/ipsw")
ROOT_MOUNT = Path("/mnt/root")
SCRATCH_MOUNT = Path("/mnt/scratch")
APFS_MOUNT = Path("/mnt/apfs")
APFS_MOUNT_WAIT_SECONDS = 120
COPY_CHUNK_BYTES = 4 * 1024 * 1024
RDATA_BLOCK = 0x80081272  # Linux BLKGETSIZE64 ioctl
COMPONENTS = (
    ("OS", "OS", ""),
    ("SystemOS", "Cryptex1,SystemOS", "private/preboot/Cryptexes/OS"),
    ("AppOS", "Cryptex1,AppOS", "private/preboot/Cryptexes/App"),
)
ZIP_PATH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*(?:/[A-Za-z0-9][A-Za-z0-9._+-]*)*$")


class GuestAssemblyError(RuntimeError):
    pass


def _log(message: str) -> None:
    print(f"[guest] {message}", flush=True)


def _sync() -> None:
    os.sync()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(COPY_CHUNK_BYTES), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _safe_name(value: object, label: str) -> str:
    if not isinstance(value, str) or not value or "/" in value or value in (".", ".."):
        raise GuestAssemblyError(f"invalid job field {label}")
    return value


def _block_device_size(path: Path) -> int:
    import fcntl

    try:
        st = os.stat(path)
    except OSError as exc:
        raise GuestAssemblyError(f"cannot stat block device {path}: {exc.strerror}") from exc
    if not stat.S_ISBLK(st.st_mode):
        raise GuestAssemblyError(f"expected block device: {path}")
    fd = os.open(path, os.O_RDONLY)
    try:
        buf = bytearray(8)
        fcntl.ioctl(fd, RDATA_BLOCK, buf, True)
        return int.from_bytes(buf, "little")
    finally:
        os.close(fd)


def _load_job(path: Path) -> dict:
    try:
        job = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GuestAssemblyError(f"cannot read job file: {type(exc).__name__}") from exc
    if not isinstance(job, dict) or job.get("schema_version") != SCHEMA_VERSION:
        raise GuestAssemblyError("invalid job schema_version")
    allowed = {
        "schema_version",
        "ipsw_name",
        "ipsw_sha256",
        "ipsw_size",
        "volume_label",
        "root_image_bytes",
        "root_device",
        "scratch_device",
        "key_pem",
    }
    if set(job) != allowed:
        raise GuestAssemblyError("job has missing/unknown keys")
    _safe_name(job["ipsw_name"], "ipsw_name")
    if not isinstance(job["ipsw_sha256"], str) or not re.fullmatch(
        r"[0-9a-f]{64}", job["ipsw_sha256"]
    ):
        raise GuestAssemblyError("invalid job ipsw_sha256")
    for key in ("ipsw_size", "root_image_bytes"):
        if type(job[key]) is not int or job[key] <= 0:
            raise GuestAssemblyError(f"invalid job {key}")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", str(job["volume_label"])):
        raise GuestAssemblyError("invalid job volume_label")
    for key in ("root_device", "scratch_device"):
        if not isinstance(job[key], str) or not job[key].startswith("/dev/"):
            raise GuestAssemblyError(f"invalid job {key}")
    key_pem = job.get("key_pem")
    if key_pem is not None:
        _safe_name(key_pem, "key_pem")
    return job


def _parse_build_manifest(archive: zipfile.ZipFile) -> tuple[dict, dict[str, str]]:
    names = set(archive.namelist())
    if "BuildManifest.plist" not in names:
        raise GuestAssemblyError("IPSW missing BuildManifest.plist")
    try:
        manifest = plistlib.loads(archive.read("BuildManifest.plist"))
    except Exception as exc:
        raise GuestAssemblyError(f"invalid BuildManifest.plist: {type(exc).__name__}") from exc
    if not isinstance(manifest, dict):
        raise GuestAssemblyError("BuildManifest.plist root is not a dictionary")
    identities = manifest.get("BuildIdentities")
    if not isinstance(identities, list) or not identities:
        raise GuestAssemblyError("BuildManifest.plist has no BuildIdentities")
    component_paths: dict[str, str] = {}
    product_types: set[str] = set()
    for identity in identities:
        if not isinstance(identity, dict):
            continue
        product_type = identity.get("Ap,ProductType")
        if isinstance(product_type, str):
            product_types.add(product_type)
        entries = identity.get("Manifest")
        if not isinstance(entries, dict):
            continue
        for _role, key, _target in COMPONENTS:
            entry = entries.get(key)
            if not isinstance(entry, dict):
                continue
            info = entry.get("Info")
            if not isinstance(info, dict) or not isinstance(info.get("Path"), str):
                continue
            path = info["Path"]
            if not ZIP_PATH_RE.fullmatch(path) or ".." in path.split("/"):
                raise GuestAssemblyError(f"unsafe ZIP member path for {key}")
            if path not in names:
                raise GuestAssemblyError(f"BuildManifest references missing member for {key}")
            previous = component_paths.get(key)
            if previous is not None and previous != path:
                raise GuestAssemblyError(f"inconsistent BuildManifest member for {key}")
            component_paths[key] = path
    for _role, key, _target in COMPONENTS:
        if key not in component_paths:
            raise GuestAssemblyError(f"BuildManifest missing required component: {key}")
    if not product_types:
        raise GuestAssemblyError("BuildManifest missing Ap,ProductType")
    build = {
        "product_version": manifest.get("ProductVersion"),
        "product_build": manifest.get("ProductBuildVersion"),
        "product_type": sorted(product_types)[0] if len(product_types) == 1 else "multiple",
        "supported_product_types": manifest.get("SupportedProductTypes", []),
    }
    if not isinstance(build["product_version"], str) or not isinstance(
        build["product_build"], str
    ):
        raise GuestAssemblyError("BuildManifest missing ProductVersion/ProductBuildVersion")
    return build, component_paths


def _run(argv: list[str], *, timeout: int = 600) -> subprocess.CompletedProcess:
    try:
        cp = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        raise GuestAssemblyError(
            f"command failed to run: {Path(argv[0]).name} ({type(exc).__name__})"
        ) from exc
    if cp.returncode != 0:
        detail = (cp.stderr or cp.stdout or "").strip().splitlines()
        tail = detail[-1][:240] if detail else ""
        raise GuestAssemblyError(
            f"command failed: {Path(argv[0]).name} rc={cp.returncode}"
            + (f": {tail}" if tail else "")
        )
    return cp


def _set_clock_fixed() -> None:
    try:
        time.clock_settime(time.CLOCK_REALTIME, GUEST_CLOCK_EPOCH)
    except (AttributeError, OSError) as exc:
        raise GuestAssemblyError(f"cannot set deterministic guest clock: {type(exc).__name__}") from exc


def _verify_ipsw(path: Path, expected_size: int, expected_sha: str) -> None:
    if not path.is_file() or path.is_symlink():
        raise GuestAssemblyError("IPSW input is missing or not a regular file")
    actual_size = path.stat().st_size
    if actual_size != expected_size:
        raise GuestAssemblyError(
            f"IPSW size mismatch in guest: got {actual_size}, expected {expected_size}"
        )
    digest = _sha256_file(path)
    if digest != expected_sha:
        raise GuestAssemblyError("IPSW sha256 mismatch in guest")


def _extract_apfs_raw(
    archive: zipfile.ZipFile,
    member: str,
    raw_path: Path,
    key_pem: bytes | None,
) -> dict:
    if raw_path.exists():
        raw_path.unlink()
    partial = raw_path.with_name(raw_path.name + ".partial")
    if partial.exists():
        partial.unlink()
    source = archive.getinfo(member)
    if source.flag_bits & 0x1:
        raise GuestAssemblyError(f"ZIP member is encrypted at ZIP layer: {member}")
    with archive.open(source, "r") as stream:
        if member.endswith(".aea"):
            if key_pem is None:
                raise GuestAssemblyError("AEA image requires a key PEM in the job")
            stats = aea.decrypt_stream(stream, raw_path, key_pem)
            result = {
                "source_format": "aea",
                "aea": {
                    "compression": stats.compression,
                    "checksum": stats.checksum,
                    "clusters": stats.clusters,
                    "compressed_segments": stats.compressed_segments,
                    "stored_segments": stats.stored_segments,
                    "padding_bytes": stats.padding_bytes,
                },
            }
        else:
            with partial.open("wb") as out:
                while True:
                    chunk = stream.read(COPY_CHUNK_BYTES)
                    if not chunk:
                        break
                    out.write(chunk)
                out.flush()
                os.fsync(out.fileno())
            os.replace(partial, raw_path)
            result = {"source_format": "raw-apfs"}
    if not raw_path.is_file():
        raise GuestAssemblyError("raw APFS extraction produced no file")
    with raw_path.open("rb") as handle:
        handle.seek(APFS_MAGIC_OFFSET)
        magic = handle.read(4)
    if magic != APFS_MAGIC:
        raise GuestAssemblyError("extracted image is not a raw APFS container (NXSB missing)")
    result["raw_size"] = raw_path.stat().st_size
    result["raw_sha256"] = _sha256_file(raw_path)
    return result


class _ApfsMount:
    def __init__(self, image_path: Path, mountpoint: Path, log_path: Path) -> None:
        self.image_path = image_path
        self.mountpoint = mountpoint
        self.log_path = log_path
        self.proc: subprocess.Popen | None = None

    def __enter__(self) -> "_ApfsMount":
        self.mountpoint.mkdir(parents=True, exist_ok=True)
        log = self.log_path.open("wb")
        try:
            self.proc = subprocess.Popen(
                [APFS_FUSE, "-d", "1", str(self.image_path), str(self.mountpoint)],
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        except OSError as exc:
            log.close()
            raise GuestAssemblyError(f"cannot start apfs-fuse: {type(exc).__name__}") from exc
        finally:
            # The child inherited its own descriptor; parent can close.
            log.close()
        root_path = self.mountpoint / "root"
        deadline = time.monotonic() + APFS_MOUNT_WAIT_SECONDS
        while time.monotonic() < deadline:
            if root_path.is_dir():
                return self
            rc = self.proc.poll()
            if rc is not None:
                detail = self._log_tail()
                raise GuestAssemblyError(
                    f"apfs-fuse exited before mounting (rc={rc})"
                    + (f": {detail}" if detail else "")
                )
            time.sleep(0.05)
        self._terminate()
        raise GuestAssemblyError("apfs-fuse mount did not become ready within bound")

    def _log_tail(self) -> str:
        try:
            text = self.log_path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            return ""
        lines = [line for line in text.splitlines() if line.strip()]
        return lines[-1][:240] if lines else ""

    def _terminate(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, 15)
            except ProcessLookupError:
                pass
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(self.proc.pid, 9)
                except ProcessLookupError:
                    pass
                self.proc.wait(timeout=10)

    def __exit__(self, exc_type, exc, tb) -> None:
        try:
            _run([UMOUNT, str(self.mountpoint)], timeout=120)
        except GuestAssemblyError:
            # Ensure daemon is stopped before propagating/returning.
            self._terminate()
            if exc_type is None:
                raise
        finally:
            if self.proc is not None:
                try:
                    self.proc.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    self._terminate()
            try:
                self.log_path.unlink()
            except FileNotFoundError:
                pass


def _is_macho_magic(head: bytes) -> bool:
    if len(head) < 4:
        return False
    return int.from_bytes(head[:4], "little") in MACHO_MAGICS


def _apply_owner_mode(dest: Path, st: os.stat_result) -> None:
    os.lchown(dest, st.st_uid, st.st_gid)
    if not stat.S_ISLNK(st.st_mode):
        os.chmod(dest, stat.S_IMODE(st.st_mode))


def _apply_times(dest: Path, st: os.stat_result, *, is_symlink: bool = False) -> None:
    ns = (st.st_atime_ns, st.st_mtime_ns)
    try:
        if is_symlink:
            os.utime(dest, ns=ns, follow_symlinks=False)
        else:
            os.utime(dest, ns=ns)
    except (OSError, NotImplementedError):
        if not is_symlink:
            raise


class _TreeCopier:
    def __init__(self, root_mount: Path) -> None:
        self.root_mount = root_mount
        self.stats = {
            "files": 0,
            "directories": 0,
            "symlinks": 0,
            "special_files": 0,
            "hardlinks": 0,
            "bytes_written": 0,
            "macho_files": 0,
            "macho_modified": 0,
            "macho_resigned": 0,
            "macho_kexts_preserved": 0,
            "pac_rewritten": {},
            "pac_hint_space_untouched": 0,
        }
        self.seen_inodes: dict[tuple[int, int], Path] = {}

    def _merge_pac(self, stats: pacstrip.PacStats) -> None:
        for key, value in stats.rewritten.items():
            self.stats["pac_rewritten"][key] = self.stats["pac_rewritten"].get(key, 0) + value
        self.stats["pac_hint_space_untouched"] += stats.hint_space_untouched

    def copy_tree(self, source_root: Path, target_root: Path) -> dict:
        if not source_root.is_dir():
            raise GuestAssemblyError("APFS volume root directory missing")
        target_root.mkdir(parents=True, exist_ok=True)
        root_stat = os.stat(source_root, follow_symlinks=False)
        self._copy_dir_contents(source_root, target_root)
        _apply_owner_mode(target_root, root_stat)
        _apply_times(target_root, root_stat)
        stats = dict(self.stats)
        stats["pac_rewritten"] = dict(sorted(self.stats["pac_rewritten"].items()))
        return stats

    def _copy_dir_contents(self, source_dir: Path, target_dir: Path) -> None:
        try:
            names = sorted(os.listdir(source_dir), key=os.fsencode)
        except OSError as exc:
            raise GuestAssemblyError(
                f"cannot list APFS source directory ({type(exc).__name__})"
            ) from exc
        for name in names:
            src = source_dir / name
            dst = target_dir / name
            try:
                st = os.lstat(src)
            except OSError as exc:
                raise GuestAssemblyError(
                    f"cannot stat APFS source entry ({type(exc).__name__})"
                ) from exc
            mode = st.st_mode
            if stat.S_ISDIR(mode):
                if dst.exists() or dst.is_symlink():
                    if not dst.is_dir() or dst.is_symlink():
                        raise GuestAssemblyError("destination directory conflict")
                else:
                    dst.mkdir(mode=0o700)
                self.stats["directories"] += 1
                self._copy_dir_contents(src, dst)
                _apply_owner_mode(dst, st)
                _apply_times(dst, st)
            elif stat.S_ISLNK(mode):
                link_target = os.readlink(src)
                if dst.exists() or dst.is_symlink():
                    if not dst.is_symlink() or os.readlink(dst) != link_target:
                        raise GuestAssemblyError("destination symlink conflict")
                else:
                    os.symlink(link_target, dst)
                os.lchown(dst, st.st_uid, st.st_gid)
                _apply_times(dst, st, is_symlink=True)
                self.stats["symlinks"] += 1
            elif stat.S_ISREG(mode):
                if st.st_nlink > 1:
                    key = (st.st_dev, st.st_ino)
                    existing = self.seen_inodes.get(key)
                    if existing is not None:
                        if dst.exists() or dst.is_symlink():
                            raise GuestAssemblyError("destination hardlink conflict")
                        os.link(existing, dst)
                        self.stats["hardlinks"] += 1
                        continue
                    self.seen_inodes[key] = dst
                self._copy_regular_file(src, dst, st)
                self.stats["files"] += 1
            elif stat.S_ISFIFO(mode):
                if dst.exists():
                    raise GuestAssemblyError("destination fifo conflict")
                os.mkfifo(dst, stat.S_IMODE(mode))
                _apply_owner_mode(dst, st)
                _apply_times(dst, st)
                self.stats["special_files"] += 1
            elif stat.S_ISCHR(mode) or stat.S_ISBLK(mode):
                if dst.exists():
                    raise GuestAssemblyError("destination device conflict")
                os.mknod(dst, mode, st.st_rdev)
                _apply_owner_mode(dst, st)
                _apply_times(dst, st)
                self.stats["special_files"] += 1
            else:
                raise GuestAssemblyError("unsupported APFS file type in rootfs")

    def _copy_regular_file(self, src: Path, dst: Path, st: os.stat_result) -> None:
        if dst.exists() or dst.is_symlink():
            raise GuestAssemblyError("destination file conflict")
        with src.open("rb") as handle:
            head = handle.read(4)
            if _is_macho_magic(head):
                data = head + handle.read()
                self.stats["macho_files"] += 1
                if pacstrip.macho_contains_filetype(data, MACHO_FILETYPE_KEXT):
                    # Pinned ldid rejects MH_KEXT_BUNDLE ("Unsupported Mach-O
                    # type"); Apple kexts are not loaded by this port's custom
                    # kernel, so preserve their original signed/PAC bytes.
                    dst.write_bytes(data)
                    self.stats["bytes_written"] += len(data)
                    self.stats["macho_kexts_preserved"] += 1
                else:
                    try:
                        rewritten, pac_stats = pacstrip.rewrite_macho_bytes(
                            data, label="rootfs-macho", strict=True
                        )
                    except pacstrip.PacStripError as exc:
                        raise GuestAssemblyError(str(exc)) from exc
                    self._merge_pac(pac_stats)
                    dst.write_bytes(rewritten)
                    self.stats["bytes_written"] += len(rewritten)
                    if rewritten != data:
                        self.stats["macho_modified"] += 1
                        try:
                            macho_sign.resign_adhoc(Path(dst), Path(LDID))
                        except macho_sign.MachoSignError as exc:
                            raise GuestAssemblyError(str(exc)) from exc
                        self.stats["macho_resigned"] += 1
            else:
                with dst.open("wb") as out:
                    out.write(head)
                    self.stats["bytes_written"] += len(head)
                    while True:
                        chunk = handle.read(COPY_CHUNK_BYTES)
                        if not chunk:
                            break
                        out.write(chunk)
                        self.stats["bytes_written"] += len(chunk)
        _apply_owner_mode(dst, st)
        _apply_times(dst, st)


def _read_key_pem(job: dict, workspace: Path) -> bytes | None:
    key_name = job.get("key_pem")
    if key_name is None:
        return None
    path = workspace / str(key_name)
    if not path.is_file() or path.is_symlink():
        raise GuestAssemblyError("AEA key PEM file missing in workspace")
    data = path.read_bytes()
    if not data:
        raise GuestAssemblyError("AEA key PEM file is empty")
    return data


def _unmount(mountpoint: Path) -> None:
    _run([UMOUNT, str(mountpoint)], timeout=120)


def assemble(job_path: Path, workspace: Path) -> dict:
    started = time.monotonic()
    job = _load_job(job_path)
    _set_clock_fixed()
    ipsW_path = IPSW_MOUNT / job["ipsw_name"]
    _log("verifying IPSW fingerprint")
    _verify_ipsw(ipsW_path, job["ipsw_size"], job["ipsw_sha256"])
    key_pem = _read_key_pem(job, workspace)

    root_device = Path(job["root_device"])
    scratch_device = Path(job["scratch_device"])
    root_size = _block_device_size(root_device)
    if root_size != job["root_image_bytes"]:
        raise GuestAssemblyError(
            f"root block device size mismatch: got {root_size}, expected {job['root_image_bytes']}"
        )
    scratch_size = _block_device_size(scratch_device)
    if scratch_size < 8 * 1024**3:
        raise GuestAssemblyError("scratch block device is unexpectedly small")

    root_mount = ROOT_MOUNT
    scratch_mount = SCRATCH_MOUNT
    for path in (root_mount, scratch_mount, APFS_MOUNT):
        path.mkdir(parents=True, exist_ok=True)

    _log("formatting HFS+ rootfs image")
    _run([MKFS_HFSPLUS, "-v", job["volume_label"], str(root_device)], timeout=600)
    _log("formatting ext4 scratch image")
    _run([MKFS_EXT4, "-F", "-q", "-L", "raphael-scratch", str(scratch_device)], timeout=600)

    archive = None
    root_mounted = False
    scratch_mounted = False
    components_result: list[dict] = []
    failure: BaseException | None = None
    try:
        _run(["/usr/bin/mount", "-t", "hfsplus", "-o", "rw", str(root_device), str(root_mount)])
        root_mounted = True
        _run(["/usr/bin/mount", "-t", "ext4", "-o", "rw,nosuid,nodev", str(scratch_device), str(scratch_mount)])
        scratch_mounted = True
        try:
            archive = zipfile.ZipFile(ipsW_path, "r")
        except (OSError, zipfile.BadZipFile) as exc:
            raise GuestAssemblyError(f"cannot open IPSW ZIP: {type(exc).__name__}") from exc
        build, component_paths = _parse_build_manifest(archive)
        build_summary = {
            "product_version": build["product_version"],
            "product_build": build["product_build"],
            "product_type": build["product_type"],
        }
        for role, manifest_key, target_rel in COMPONENTS:
            member = component_paths[manifest_key]
            step_start = time.monotonic()
            _log(f"extracting {role} from {member}")
            raw_path = scratch_mount / f"{role}.raw"
            raw_info = _extract_apfs_raw(archive, member, raw_path, key_pem)
            _log(
                f"{role}: raw APFS {raw_info['raw_size']} B "
                f"sha256={raw_info['raw_sha256'][:16]} ({time.monotonic() - step_start:.1f}s)"
            )
            mountpoint = APFS_MOUNT
            apfs_log = Path("/tmp") / f"apfs-{role}.log"
            target_root = root_mount / target_rel if target_rel else root_mount
            if target_rel:
                target_root.mkdir(parents=True, exist_ok=True)
            try:
                with _ApfsMount(raw_path, mountpoint, apfs_log) as mount:
                    copier = _TreeCopier(root_mount)
                    stats = copier.copy_tree(mount.mountpoint / "root", target_root)
            finally:
                try:
                    raw_path.unlink()
                except FileNotFoundError:
                    pass
            entry = {
                "component": role,
                "member": member,
                **raw_info,
                "stats": stats,
            }
            components_result.append(entry)
            _log(
                f"{role}: files={stats['files']} dirs={stats['directories']} "
                f"symlinks={stats['symlinks']} macho={stats['macho_files']} "
                f"modified={stats['macho_modified']} resigned={stats['macho_resigned']} "
                f"pac_rewritten={sum(stats['pac_rewritten'].values())} "
                f"({time.monotonic() - step_start:.1f}s)"
            )

        _log("applying minimal firstboot entries")
        firstboot_summary = firstboot.apply_firstboot(root_mount)
        if not firstboot_summary.get("ok"):
            raise GuestAssemblyError("firstboot application did not report ok")
        firstboot.verify_boot_prerequisites(root_mount)
        _log("verified /sbin/launchd entry and marker directory")

        _log("syncing and unmounting rootfs")
        _sync()
    except BaseException as exc:
        failure = exc
        raise
    finally:
        if archive is not None:
            archive.close()
        if root_mounted:
            try:
                _unmount(root_mount)
            except GuestAssemblyError:
                if failure is None:
                    raise
                _log("warning: rootfs unmount failed after error")
        if scratch_mounted:
            try:
                _unmount(scratch_mount)
            except GuestAssemblyError:
                if failure is None:
                    raise
                _log("warning: scratch unmount failed after error")

    elapsed = round(time.monotonic() - started, 1)
    result = {
        "schema_version": SCHEMA_VERSION,
        "status": "ok",
        "guest_clock_epoch": GUEST_CLOCK_EPOCH,
        "ipsw_build": build_summary,
        "components": components_result,
        "firstboot": {
            "entries": firstboot_summary["entries"],
            "directories": firstboot_summary["directories"],
            "symlinks": firstboot_summary["symlinks"],
            "device_nodes": firstboot_summary["device_nodes"],
            "created": firstboot_summary["created"],
            "checked": firstboot_summary["checked"],
        },
        "limitations": {
            "xattrs_preserved": False,
            "hardlinks_preserved": True,
            "kext_binaries_preserved": True,
        },
    }
    _log(f"assembly completed in {elapsed}s")
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Guest-side rootfs assembly (T-M2-18).")
    parser.add_argument("--job", required=True)
    args = parser.parse_args(argv)
    job_path = Path(args.job)
    workspace = job_path.parent
    result_path = workspace / "vm-result.json"
    try:
        result = assemble(job_path, workspace)
    except Exception as exc:  # noqa: BLE001 - convert all failures to marker
        message = str(exc)
        if len(message) > 500:
            message = message[:500]
        print(f"guest_assemble: FAIL: {message}", file=sys.stderr, flush=True)
        failure = {
            "schema_version": SCHEMA_VERSION,
            "status": "error",
            "error": message,
        }
        try:
            result_path.write_text(
                json.dumps(failure, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
        except OSError:
            pass
        return 1
    result_path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
