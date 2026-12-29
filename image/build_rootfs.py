#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""IPSW -> bootable sparse HFS+ rootfs base image orchestration (T-M2-18).

Flow (docs/ARCHITECTURE.md 6.1, ADR-0006):

  1. plan: load boards/raphael/board.toml geometry via image/layout.py,
     validate the private IPSW path (under gitignored inputs/ or outside
     tracked repository paths), verify size/sha256/ZIP container fingerprint
     and AEA1 headers, validate the pinned QEMU/KVM toolchain directory and
     probe qemu-system-x86_64 + host fsck.hfsplus;
  2. build: create a private temporary workspace under the gitignored output
     directory, create sparse rootfs/scratch images, stage the assembler
     scripts/job/key into the 9p workspace, launch the one-shot QEMU/KVM VM
     (ADR-0006; guest is root inside the VM, host needs no sudo/loop), validate
     the guest result JSON, sparse HFS+ image (size + fsck.hfsplus -n), build a
     deterministic manifest.json and atomically publish the output directory;
     any failure removes the temporary workspace (including key material) and
     leaves no partial output.

``--dry-run`` runs stage 1 only and never writes artifacts or fetches AEA keys.
The VM performs Apple AEA decryption, raw APFS extraction (apfs-fuse), arm64e
PAC instruction rewriting (image/pacstrip.py), ad-hoc re-signing with
preserved entitlements (image/macho_sign.py), HFS+ population with
directory/permission/symlink/device-node preservation and minimal firstboot
initialization (image/firstboot.py).  Unsupported/unknown layouts fail
explicitly; no incomplete image is ever published.
"""
from __future__ import annotations

import argparse
import dataclasses
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, Sequence

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent

SCHEMA_VERSION = 2
BUILD_TOOL_VERSION = 2
KIND = "raphael-rootfs-base"
MANIFEST_NAME = "manifest.json"
BOARD_REL = "boards/raphael/board.toml"
DEFAULT_QEMU_ENGINE = "qemu-system-x86_64"
DEFAULT_VM_TOOLCHAIN = "artifacts/toolchain/rootfs-vm"
VOLUME_LABEL = "raphael"
DEFAULT_BUILD_TIMEOUT_SECONDS = 4 * 60 * 60
VERSION_PROBE_TIMEOUT_SECONDS = 10
FSCK_TIMEOUT_SECONDS = 60 * 60
MAX_STDERR_CHARS = 1200
MAX_AE_KEY_BYTES = 64 * 1024
QEMU_ACCEL = "kvm"
QEMU_SMP = 2
QEMU_APPEND = "console=ttyS0 rdinit=/init panic=-1 quiet loglevel=3"
IMAGE_NAME_RE = re.compile(r"^rootfs-base-[A-Za-z0-9][A-Za-z0-9._+-]*\.img$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
MEMBER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
DOCKER_IMAGE_ID_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
ALLOWED_LOCAL_PREFIXES = ("inputs", "artifacts")

ASSEMBLER_SCRIPTS = (
    ("aea_decrypt", "image/aea.py"),
    ("board_layout", "image/layout.py"),
    ("firstboot", "image/firstboot.py"),
    ("guest_assembler", "image/vm/guest_assemble.py"),
    ("macho_sign", "image/macho_sign.py"),
    ("orchestrator", "image/build_rootfs.py"),
    ("pacstrip", "image/pacstrip.py"),
)
EXPECTED_SCRIPT_PATHS = tuple(sorted(path for _key, path in ASSEMBLER_SCRIPTS))
COMPONENT_ROLES = ("OS", "SystemOS", "AppOS")
STATS_KEYS = frozenset(
    (
        "files",
        "directories",
        "symlinks",
        "special_files",
        "hardlinks",
        "bytes_written",
        "macho_files",
        "macho_modified",
        "macho_resigned",
        "macho_kexts_preserved",
        "pac_rewritten",
        "pac_hint_space_untouched",
    )
)
TIMESTAMPS = (
    "deterministic: no wall-clock timestamps; JSON keys sorted; manifest "
    "excludes private absolute input paths and key material"
)

_LayoutMod = None
_AeaMod = None
_ToolchainMod = None
_FirstbootMod = None


def _load_module(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    if spec is None:
        raise RuntimeError(f"cannot load module: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


def _load_layout_module():
    global _LayoutMod
    if _LayoutMod is None:
        _LayoutMod = _load_module("raphael_image_layout", HERE / "layout.py")
    return _LayoutMod


def _load_aea_module():
    global _AeaMod
    if _AeaMod is None:
        _AeaMod = _load_module("raphael_image_aea", HERE / "aea.py")
    return _AeaMod


def _load_toolchain_module():
    global _ToolchainMod
    if _ToolchainMod is None:
        _ToolchainMod = _load_module(
            "raphael_image_build_toolchain", HERE / "vm" / "build_toolchain.py"
        )
    return _ToolchainMod


def _load_firstboot_module():
    global _FirstbootMod
    if _FirstbootMod is None:
        _FirstbootMod = _load_module("raphael_image_firstboot", HERE / "firstboot.py")
    return _FirstbootMod


class RootfsBuildError(RuntimeError):
    """A user-facing rootfs build/orchestration failure."""


@dataclass(frozen=True)
class IpswInfo:
    size: int
    sha256: str
    format: str = "zip"
    aea_members: int = 0
    aea_key_url: str | None = None


@dataclass(frozen=True)
class DriverResult:
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False


@dataclass(frozen=True)
class BuildPlan:
    root: Path
    version: str
    commit: str
    board_sha256: str
    device: str
    layout: object
    ipsw_path: Path
    ipsw: IpswInfo
    script_inputs: tuple[dict, ...]
    toolchain_dir: Path
    toolchain: dict
    toolchain_json_sha256: str
    engine_name: str
    engine_version: str
    fsck_path: str
    fsck_version: str
    output_dir: Path
    image_name: str
    work_dir: Path | None = None


@dataclass(frozen=True)
class BuildResult:
    dry_run: bool
    output_dir: Path
    image_path: Path | None
    manifest_path: Path | None
    manifest: dict | None
    manifest_sha256: str | None
    plan: dict
    guest_log: str = ""


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sanitize_text(
    text: str,
    replacements: Sequence[tuple[str, str]] = (),
    *,
    limit: int = MAX_STDERR_CHARS,
) -> str:
    value = text.strip()
    for old, new in replacements:
        if old:
            value = value.replace(old, new)
    if len(value) > limit:
        value = "..." + value[-limit:]
    return value


def _repo_relative(root: Path, path: Path) -> Path | None:
    try:
        return path.resolve().relative_to(root.resolve())
    except ValueError:
        return None


def _is_ignored_repo_path(root: Path, rel: Path) -> bool:
    parts = rel.parts
    if not parts:
        return False
    if parts[0] in ALLOWED_LOCAL_PREFIXES:
        return True
    if not (root / ".git").exists():
        return False
    cp = subprocess.run(
        ["git", "-C", str(root), "check-ignore", "-q", "--", rel.as_posix()],
        capture_output=True,
    )
    return cp.returncode == 0


def _require_local_or_outside(root: Path, path: Path, label: str) -> None:
    rel = _repo_relative(root, path)
    if rel is None:
        return
    if not _is_ignored_repo_path(root, rel):
        raise RootfsBuildError(
            f"{label} must not be inside a tracked repository path: {rel.as_posix()} "
            "(private inputs/outputs must stay under gitignored inputs/ or artifacts/)"
        )


def _resolve_path(root: Path, value: str | None, default_rel: str | None = None) -> Path:
    if value is None:
        if default_rel is None:
            raise RootfsBuildError("missing required path argument")
        path = root / default_rel
    else:
        path = Path(value)
        if not path.is_absolute():
            path = root / path
    return path.resolve()


def _load_version(root: Path, override: str | None = None) -> str:
    if override is not None:
        version = override
    else:
        path = root / "VERSION"
        if not path.is_file():
            raise RootfsBuildError(f"missing VERSION file: {path}")
        version = path.read_text(encoding="utf-8").strip()
    if not VERSION_RE.fullmatch(version):
        raise RootfsBuildError(f"invalid VERSION string: {version!r}")
    return version


def _resolve_commit(root: Path, override: str | None) -> str:
    if override is not None:
        if not COMMIT_RE.fullmatch(override):
            raise RootfsBuildError("--git-commit must be a 40-char lowercase hex commit")
        return override
    try:
        cp = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RootfsBuildError(
            f"cannot determine git commit for {root}: {exc} (pass --git-commit)"
        ) from exc
    if cp.returncode != 0:
        raise RootfsBuildError(
            f"cannot determine git commit for {root} (pass --git-commit)"
        )
    commit = cp.stdout.strip()
    if not COMMIT_RE.fullmatch(commit):
        raise RootfsBuildError(f"git rev-parse returned invalid commit: {commit!r}")
    return commit


def _load_board(root: Path):
    layout_mod = _load_layout_module()
    try:
        return layout_mod.load_board_layout(root)
    except layout_mod.LayoutError as exc:
        raise RootfsBuildError(f"board layout validation failed: {exc}") from exc


def _collect_script_inputs(root: Path) -> tuple[dict, ...]:
    result = []
    for _key, rel in ASSEMBLER_SCRIPTS:
        path = root / rel
        if not path.is_file():
            raise RootfsBuildError(f"missing rootfs assembler script: {rel}")
        result.append({"path": rel, "sha256": _sha256_file(path)})
    result.sort(key=lambda entry: entry["path"])
    return tuple(result)


def inspect_ipsw(
    path: Path,
    *,
    expected_sha256: str | None = None,
    expected_size: int | None = None,
) -> IpswInfo:
    """Validate IPSW fingerprint, ZIP entries and AEA header key URL(s)."""
    if expected_sha256 is not None:
        if not isinstance(expected_sha256, str) or not SHA256_RE.fullmatch(expected_sha256):
            raise RootfsBuildError(
                "--expected-sha256 must be a 64-char lowercase hex sha256"
            )
    if expected_size is not None:
        if type(expected_size) is not int or expected_size <= 0:
            raise RootfsBuildError("--expected-size must be a positive integer")
    if not path.exists():
        raise RootfsBuildError(f"IPSW input does not exist: {path}")
    if not path.is_file() or path.is_symlink():
        raise RootfsBuildError(f"IPSW input is not a regular file: {path}")
    size = path.stat().st_size
    if size <= 0:
        raise RootfsBuildError(f"IPSW input is empty: {path}")
    if expected_size is not None and size != expected_size:
        raise RootfsBuildError(
            f"IPSW size mismatch: got {size}, expected {expected_size}"
        )
    digest = _sha256_file(path)
    if expected_sha256 is not None and digest != expected_sha256:
        raise RootfsBuildError("IPSW sha256 mismatch")
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            aea_names = sorted(name for name in names if name.endswith(".aea"))
            key_urls: set[str] = set()
            if aea_names:
                aea_mod = _load_aea_module()
                for member in aea_names:
                    try:
                        with archive.open(member, "r") as stream:
                            header = aea_mod.parse_header(stream)
                    except (aea_mod.AeaError, OSError, zipfile.BadZipFile, RuntimeError) as exc:
                        raise RootfsBuildError(
                            f"invalid AEA member header in IPSW: {member}: {exc}"
                        ) from exc
                    raw_url = header.fields.get("com.apple.wkms.fcs-key-url")
                    if raw_url is None:
                        raise RootfsBuildError(
                            f"AEA member missing com.apple.wkms.fcs-key-url: {member}"
                        )
                    try:
                        key_url = raw_url.decode("utf-8")
                    except UnicodeDecodeError as exc:
                        raise RootfsBuildError(
                            f"AEA member has invalid wkms key URL encoding: {member}"
                        ) from exc
                    if not key_url.startswith("https://"):
                        raise RootfsBuildError("AEA wkms key URL must be https")
                    key_urls.add(key_url)
    except RootfsBuildError:
        raise
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError) as exc:
        raise RootfsBuildError(f"invalid IPSW ZIP container: {exc}") from exc
    if not names:
        raise RootfsBuildError("invalid IPSW ZIP container: archive has no entries")
    if len(key_urls) > 1:
        raise RootfsBuildError(
            "IPSW contains multiple distinct AEA key URLs; unsupported (expected one per release)"
        )
    return IpswInfo(
        size=size,
        sha256=digest,
        format="zip",
        aea_members=len(aea_names),
        aea_key_url=next(iter(key_urls)) if key_urls else None,
    )


def _load_vm_toolchain(root: Path, value: str | None) -> tuple[Path, dict, str]:
    directory = _resolve_path(root, value, DEFAULT_VM_TOOLCHAIN)
    _require_local_or_outside(root, directory, "VM toolchain")
    if not directory.is_dir():
        raise RootfsBuildError(
            "VM toolchain directory missing (run image/vm/build_toolchain.py build first): "
            f"{directory.name or directory}"
        )
    toolchain_mod = _load_toolchain_module()
    try:
        pins = toolchain_mod.load_pins(root)
    except toolchain_mod.ToolchainError as exc:
        raise RootfsBuildError(f"VM toolchain pins invalid: {exc}") from exc
    manifest, errors = toolchain_mod.validate_toolchain(directory, pins=pins)
    if errors or manifest is None:
        raise RootfsBuildError(
            "VM toolchain validation failed: " + "; ".join(errors or ["unknown error"])
        )
    return directory, manifest, _sha256_file(directory / "toolchain.json")


def _resolve_engine(engine: str) -> str:
    if not isinstance(engine, str) or not engine.strip():
        raise RootfsBuildError("QEMU engine must be a non-empty command")
    if "/" in engine:
        candidate = Path(engine)
        if not candidate.is_file() or not os.access(candidate, os.X_OK):
            raise RootfsBuildError(f"QEMU engine is not executable: {engine}")
        return str(candidate.resolve())
    found = shutil.which(engine)
    if not found:
        raise RootfsBuildError(f"QEMU engine not found in PATH: {engine}")
    return found


def _probe_version(
    executable: str, label: str, *, replacements: Sequence[tuple[str, str]] = ()
) -> str:
    try:
        cp = subprocess.run(
            [executable, "--version"],
            capture_output=True,
            text=True,
            timeout=VERSION_PROBE_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RootfsBuildError(f"{label} version probe failed: {exc}") from exc
    if cp.returncode != 0:
        detail = _sanitize_text(cp.stderr or cp.stdout, replacements, limit=200)
        raise RootfsBuildError(
            f"{label} version probe failed (rc={cp.returncode}): {detail}"
        )
    lines = (cp.stdout or cp.stderr).strip().splitlines()
    if not lines or not lines[0].strip():
        raise RootfsBuildError(f"{label} version probe returned no version string")
    return lines[0].strip()[:200]


def probe_host_fsck() -> tuple[str, str]:
    path = shutil.which("fsck.hfsplus")
    if not path:
        raise RootfsBuildError(
            "missing host fsck.hfsplus (hfsprogs) for rootfs output validation"
        )
    try:
        cp = subprocess.run(
            [path, "-v"],
            capture_output=True,
            text=True,
            timeout=VERSION_PROBE_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RootfsBuildError(f"fsck.hfsplus version probe failed: {exc}") from exc
    if cp.returncode != 0:
        detail = _sanitize_text(cp.stderr or cp.stdout, limit=200)
        raise RootfsBuildError(
            f"fsck.hfsplus version probe failed (rc={cp.returncode}): {detail}"
        )
    lines = (cp.stdout or cp.stderr).strip().splitlines()
    if not lines:
        raise RootfsBuildError("fsck.hfsplus version probe returned no version string")
    return path, lines[0].strip()[:200]


def _run_process(argv: Sequence[str], *, timeout: int) -> DriverResult:
    try:
        proc = subprocess.Popen(
            list(argv),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
    except OSError as exc:
        raise RootfsBuildError(f"cannot start QEMU engine: {exc}") from exc
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
        return DriverResult(proc.returncode, stdout, stderr, False)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        stdout, stderr = proc.communicate()
        returncode = proc.returncode if proc.returncode is not None else -9
        return DriverResult(returncode, stdout, stderr, True)


def _reject_qemu_path(value: Path, label: str) -> None:
    text = str(value)
    if ":" in text or "\n" in text or "\r" in text:
        raise RootfsBuildError(
            f"{label} path contains ':' or a newline and cannot be passed safely to QEMU"
        )


def _escape_qemu_opt_path(value: Path) -> str:
    # QEMU's comma-separated option parser escapes literal commas by doubling.
    return str(value).replace(",", ",,")


def build_qemu_command(
    *,
    engine_path: str,
    vmlinuz_path: Path,
    initramfs_path: Path,
    ipsw_path: Path,
    work_dir: Path,
    layout,
    image_name: str,
    guest_memory_mib: int,
    scratch_bytes: int,
) -> tuple[str, ...]:
    """Construct a deterministic one-shot QEMU/KVM invocation (no shell)."""
    if not IMAGE_NAME_RE.fullmatch(image_name):
        raise RootfsBuildError(f"invalid rootfs image filename: {image_name!r}")
    if type(guest_memory_mib) is not int or guest_memory_mib <= 0:
        raise RootfsBuildError("invalid guest memory size")
    if type(scratch_bytes) is not int or scratch_bytes <= 0:
        raise RootfsBuildError("invalid scratch disk size")
    _reject_qemu_path(ipsw_path, "IPSW input")
    _reject_qemu_path(ipsw_path.parent, "IPSW directory")
    _reject_qemu_path(work_dir, "VM workspace")
    root_image = work_dir / image_name
    scratch = work_dir / "scratch.img"
    _reject_qemu_path(root_image, "rootfs image")
    _reject_qemu_path(scratch, "scratch image")
    for label, path in (("kernel", vmlinuz_path), ("initramfs", initramfs_path)):
        if ":" in str(path) or "\n" in str(path) or "\r" in str(path):
            raise RootfsBuildError(
                f"{label} path contains ':' or a newline and cannot be passed safely to QEMU"
            )
    escaped_root = _escape_qemu_opt_path(root_image)
    escaped_scratch = _escape_qemu_opt_path(scratch)
    escaped_work = _escape_qemu_opt_path(work_dir)
    escaped_ipsw = _escape_qemu_opt_path(ipsw_path.parent)
    return (
        engine_path,
        "-accel",
        QEMU_ACCEL,
        "-m",
        str(guest_memory_mib),
        "-smp",
        str(QEMU_SMP),
        "-display",
        "none",
        "-serial",
        "stdio",
        "-monitor",
        "none",
        "-no-reboot",
        "-nic",
        "none",
        "-kernel",
        str(vmlinuz_path),
        "-initrd",
        str(initramfs_path),
        "-append",
        QEMU_APPEND,
        "-drive",
        f"file={escaped_root},format=raw,if=virtio,index=0",
        "-drive",
        f"file={escaped_scratch},format=raw,if=virtio,index=1",
        "-virtfs",
        f"local,path={escaped_work},mount_tag=workspace,security_model=none,multidevs=remap",
        "-virtfs",
        f"local,path={escaped_ipsw},mount_tag=ipsw,security_model=none,readonly=on,multidevs=remap",
    )


class QemuVmDriver:
    """One-shot QEMU/KVM VM driver (ADR-0006)."""

    def __init__(self, engine: str, toolchain: dict) -> None:
        self.requested_engine = engine
        self.executable = _resolve_engine(engine)
        self.name = Path(engine).name
        self.toolchain = toolchain

    def version(self) -> str:
        return _probe_version(
            self.executable,
            f"QEMU engine {self.name!r}",
            replacements=((self.executable, "<qemu>"),),
        )

    def command(self, plan: BuildPlan) -> tuple[str, ...]:
        if plan.work_dir is None:
            raise RootfsBuildError("internal error: build plan has no work directory")
        return build_qemu_command(
            engine_path=self.executable,
            vmlinuz_path=plan.toolchain_dir / "vmlinuz",
            initramfs_path=plan.toolchain_dir / "initramfs.cpio.zst",
            ipsw_path=plan.ipsw_path,
            work_dir=plan.work_dir,
            layout=plan.layout,
            image_name=plan.image_name,
            guest_memory_mib=plan.toolchain["guest"]["memory_mib"],
            scratch_bytes=plan.toolchain["guest"]["scratch_bytes"],
        )

    def run(self, argv: Sequence[str], *, timeout: int) -> DriverResult:
        return _run_process(argv, timeout=timeout)


class BuildDriver(Protocol):
    name: str

    def version(self) -> str: ...

    def command(self, plan: BuildPlan) -> tuple[str, ...]: ...

    def run(self, argv: Sequence[str], *, timeout: int) -> DriverResult: ...


def _check_output_path(root: Path, output: Path) -> None:
    if output.exists() and not output.is_dir():
        raise RootfsBuildError(f"output path is not a directory: {output}")
    if output.is_symlink():
        raise RootfsBuildError(f"output path must not be a symlink: {output}")
    _require_local_or_outside(root, output, "output")


def plan_build(
    root: Path,
    *,
    ipsw: str,
    expected_sha256: str | None = None,
    expected_size: int | None = None,
    output: str | None = None,
    git_commit: str | None = None,
    version: str | None = None,
    qemu_engine: str = DEFAULT_QEMU_ENGINE,
    vm_toolchain: str | None = None,
    aea_key_pem: str | None = None,
    driver: BuildDriver | None = None,
) -> tuple[BuildPlan, BuildDriver]:
    root = Path(root).resolve()
    version_str = _load_version(root, version)
    commit = _resolve_commit(root, git_commit)
    board = _load_board(root)
    script_inputs = _collect_script_inputs(root)
    toolchain_dir, toolchain_manifest, toolchain_json_sha = _load_vm_toolchain(
        root, vm_toolchain
    )
    ipsw_path = Path(ipsw)
    if not ipsw_path.is_absolute():
        ipsw_path = root / ipsw_path
    ipsw_path = ipsw_path.resolve()
    _require_local_or_outside(root, ipsw_path, "IPSW input")
    info = inspect_ipsw(
        ipsw_path,
        expected_sha256=expected_sha256,
        expected_size=expected_size,
    )
    if aea_key_pem is not None:
        key_path = Path(aea_key_pem)
        if not key_path.is_absolute():
            key_path = root / key_path
        key_path = key_path.resolve()
        _require_local_or_outside(root, key_path, "AEA key PEM")
    if output is None:
        output_dir = root / "artifacts" / "rootfs" / version_str
    else:
        output_dir = Path(output)
        if not output_dir.is_absolute():
            output_dir = root / output_dir
        if output_dir.is_symlink():
            raise RootfsBuildError(f"output path must not be a symlink: {output_dir}")
    output_dir = output_dir.resolve()
    _check_output_path(root, output_dir)
    if driver is None:
        driver = QemuVmDriver(qemu_engine, toolchain_manifest)
    engine_version = driver.version()
    fsck_path, fsck_version = probe_host_fsck()
    image_name = f"rootfs-base-{version_str}.img"
    plan = BuildPlan(
        root=root,
        version=version_str,
        commit=commit,
        board_sha256=board.board_sha256,
        device=board.device,
        layout=board.layout,
        ipsw_path=ipsw_path,
        ipsw=info,
        script_inputs=script_inputs,
        toolchain_dir=toolchain_dir,
        toolchain=toolchain_manifest,
        toolchain_json_sha256=toolchain_json_sha,
        engine_name=getattr(driver, "name", Path(qemu_engine).name),
        engine_version=engine_version,
        fsck_path=fsck_path,
        fsck_version=fsck_version,
        output_dir=output_dir,
        image_name=image_name,
    )
    return plan, driver


def _manifest_inputs(plan: BuildPlan) -> dict:
    return {
        "board": {"path": BOARD_REL, "sha256": plan.board_sha256},
        "scripts": [dict(entry) for entry in plan.script_inputs],
    }


def _manifest_ipsw(info: IpswInfo) -> dict:
    return {
        "size": info.size,
        "sha256": info.sha256,
        "format": info.format,
        "aea_members": info.aea_members,
    }


def _manifest_vm(plan: BuildPlan) -> dict:
    tc = plan.toolchain
    return {
        "engine": plan.engine_name,
        "engine_version": plan.engine_version,
        "accel": QEMU_ACCEL,
        "toolchain": {
            "name": tc["name"],
            "tag": tc["tag"],
            "kernel_version": tc["kernel"]["version"],
            "kernel_sha256": tc["kernel"]["sha256"],
            "initramfs_sha256": tc["initramfs"]["sha256"],
            "toolchain_json_sha256": plan.toolchain_json_sha256,
        },
    }


def _manifest_guest_tools(plan: BuildPlan) -> dict:
    tc = plan.toolchain
    return {
        "kernel_version": tc["kernel"]["version"],
        "apfs_fuse_commit": tc["tools"]["apfs_fuse_commit"],
        "lzfse_commit": tc["tools"]["lzfse_commit"],
        "ldid_sha256": tc["tools"]["ldid_sha256"],
        "ldid_banner": tc["tools"]["ldid_banner"],
        "initramfs_sha256": tc["initramfs"]["sha256"],
        "vmlinuz_sha256": tc["kernel"]["sha256"],
        "docker_image_id": tc["docker"]["image_id"],
    }


def _cache_key(
    version: str,
    inputs: dict,
    ipsw: dict,
    ipsw_build: dict,
    layout: dict,
    vm: dict,
    guest_tools: dict,
) -> str:
    payload = {
        "schema_version": SCHEMA_VERSION,
        "kind": KIND,
        "version": version,
        "inputs": inputs,
        "ipsw": ipsw,
        "ipsw_build": ipsw_build,
        "layout": layout,
        "vm": vm,
        "guest_tools": guest_tools,
    }
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return _sha256_bytes(encoded)


def _make_manifest(plan: BuildPlan, guest_result: dict, image_sha256: str) -> dict:
    inputs = _manifest_inputs(plan)
    ipsw = _manifest_ipsw(plan.ipsw)
    ipsw_build = dict(guest_result["ipsw_build"])
    layout = plan.layout.to_manifest_dict()
    vm = _manifest_vm(plan)
    tools = {
        "build_rootfs": BUILD_TOOL_VERSION,
        "python": platform.python_version(),
        "platform": f"{platform.system().lower()}-{platform.machine()}",
        "fsck_hfsplus": plan.fsck_version,
        "guest": _manifest_guest_tools(plan),
    }
    assembly = {
        "components": [dict(entry) for entry in guest_result["components"]],
        "firstboot": dict(guest_result["firstboot"]),
        "limitations": dict(guest_result["limitations"]),
    }
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": KIND,
        "version": plan.version,
        "commit": plan.commit,
        "time_policy": TIMESTAMPS,
        "inputs": inputs,
        "ipsw": ipsw,
        "ipsw_build": ipsw_build,
        "layout": layout,
        "vm": vm,
        "tools": tools,
        "assembly": assembly,
        "image": {
            "filename": plan.image_name,
            "size": plan.layout.image_size_bytes,
            "sha256": image_sha256,
            "sparse": True,
        },
        "cache_key": _cache_key(
            plan.version, inputs, ipsw, ipsw_build, layout, vm, tools["guest"]
        ),
    }


def _check_exact_keys(
    value: object, keys: set[str], where: str, errors: list[str]
) -> bool:
    if not isinstance(value, dict):
        errors.append(f"{where} must be an object")
        return False
    actual = set(value)
    missing = sorted(keys - actual)
    extra = sorted(actual - keys)
    if missing:
        errors.append(f"{where} missing key(s): {', '.join(missing)}")
    if extra:
        errors.append(f"{where} unknown key(s): {', '.join(extra)}")
    return not missing and not extra


def _nonempty_str(value: object, where: str, errors: list[str]) -> bool:
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{where} must be a non-empty string")
        return False
    return True


def _sha256_str(value: object, where: str, errors: list[str]) -> bool:
    if not isinstance(value, str) or not SHA256_RE.fullmatch(value):
        errors.append(f"{where} must be a 64-char lowercase sha256")
        return False
    return True


def _nonneg_int(value: object, where: str, errors: list[str]) -> bool:
    if type(value) is not int or value < 0:
        errors.append(f"{where} must be a non-negative integer")
        return False
    return True


def _validate_components(
    components: object,
    *,
    aea_members: int | None,
    errors: list[str],
    where: str,
) -> None:
    if not isinstance(components, list) or len(components) != len(COMPONENT_ROLES):
        errors.append(f"{where} must be a list of {len(COMPONENT_ROLES)} components")
        return
    aea_count = 0
    for index, role in enumerate(COMPONENT_ROLES):
        entry = components[index]
        if not isinstance(entry, dict):
            errors.append(f"{where}[{index}] must be an object")
            continue
        source_format = entry.get("source_format")
        expected_keys = {
            "component",
            "member",
            "source_format",
            "raw_size",
            "raw_sha256",
            "stats",
        }
        if source_format == "aea":
            expected_keys = expected_keys | {"aea"}
        if not _check_exact_keys(entry, expected_keys, f"{where}[{index}]", errors):
            continue
        if entry.get("component") != role:
            errors.append(f"{where}[{index}].component must be {role!r}")
        member = entry.get("member")
        if not isinstance(member, str) or not MEMBER_RE.fullmatch(member):
            errors.append(f"{where}[{index}].member must be a safe basename")
        if source_format == "aea":
            aea_count += 1
            if isinstance(member, str) and not member.endswith(".aea"):
                errors.append(f"{where}[{index}].member must end with .aea")
            aea = entry.get("aea")
            aea_keys = {
                "compression",
                "checksum",
                "clusters",
                "compressed_segments",
                "stored_segments",
                "padding_bytes",
            }
            if _check_exact_keys(aea, aea_keys, f"{where}[{index}].aea", errors):
                assert isinstance(aea, dict)
                if aea.get("compression") not in ("-", "e"):
                    errors.append(f"{where}[{index}].aea.compression invalid")
                if aea.get("checksum") not in ("sha256", "none"):
                    errors.append(f"{where}[{index}].aea.checksum invalid")
                for key in (
                    "clusters",
                    "compressed_segments",
                    "stored_segments",
                    "padding_bytes",
                ):
                    _nonneg_int(aea.get(key), f"{where}[{index}].aea.{key}", errors)
        elif source_format == "raw-apfs":
            if isinstance(member, str) and not member.endswith(".dmg"):
                errors.append(f"{where}[{index}].member must end with .dmg")
        else:
            errors.append(f"{where}[{index}].source_format unsupported")
        if type(entry.get("raw_size")) is not int or entry["raw_size"] <= 0:
            errors.append(f"{where}[{index}].raw_size must be a positive integer")
        _sha256_str(entry.get("raw_sha256"), f"{where}[{index}].raw_sha256", errors)
        stats = entry.get("stats")
        if _check_exact_keys(stats, set(STATS_KEYS), f"{where}[{index}].stats", errors):
            assert isinstance(stats, dict)
            for key in STATS_KEYS - {"pac_rewritten"}:
                _nonneg_int(stats.get(key), f"{where}[{index}].stats.{key}", errors)
            pac = stats.get("pac_rewritten")
            if not isinstance(pac, dict):
                errors.append(f"{where}[{index}].stats.pac_rewritten must be an object")
            else:
                total_pac = 0
                for key, value in pac.items():
                    if not isinstance(key, str) or not re.fullmatch(r"[a-z0-9_]+", key):
                        errors.append(f"{where}[{index}].stats.pac_rewritten has invalid key")
                        continue
                    if type(value) is not int or value <= 0:
                        errors.append(
                            f"{where}[{index}].stats.pac_rewritten.{key} must be positive"
                        )
                        continue
                    total_pac += value
                modified = stats.get("macho_modified")
                resigned = stats.get("macho_resigned")
                macho_files = stats.get("macho_files")
                if (
                    type(modified) is int
                    and type(resigned) is int
                    and type(macho_files) is int
                ):
                    if modified > macho_files:
                        errors.append(
                            f"{where}[{index}].stats.macho_modified exceeds macho_files"
                        )
                    if resigned != modified:
                        errors.append(
                            f"{where}[{index}].stats.macho_resigned must equal macho_modified"
                        )
                    if (modified > 0) != (total_pac > 0):
                        errors.append(
                            f"{where}[{index}].stats PAC rewrite counts inconsistent with modified count"
                        )
                    kexts = stats.get("macho_kexts_preserved")
                    if type(kexts) is int and modified + kexts > macho_files:
                        errors.append(
                            f"{where}[{index}].stats modified+kexts exceeds macho_files"
                        )
    if aea_members is not None and aea_count != aea_members:
        errors.append(
            f"{where} AEA component count ({aea_count}) does not match ipsw.aea_members ({aea_members})"
        )


def _validate_firstboot(value: object, where: str, errors: list[str]) -> None:
    keys = {
        "entries",
        "directories",
        "symlinks",
        "device_nodes",
        "created",
        "checked",
    }
    if not _check_exact_keys(value, keys, where, errors):
        return
    assert isinstance(value, dict)
    for key in keys:
        _nonneg_int(value.get(key), f"{where}.{key}", errors)
    if all(type(value.get(key)) is int for key in keys):
        if value["entries"] == 0:
            errors.append(f"{where}.entries must be > 0")
        if value["entries"] != (
            value["directories"] + value["symlinks"] + value["device_nodes"]
        ):
            errors.append(f"{where} entries must equal directories+symlinks+device_nodes")
        if value["created"] + value["checked"] != value["entries"]:
            errors.append(f"{where} created+checked must equal entries")


def _validate_ipsw_build(value: object, where: str, errors: list[str]) -> bool:
    keys = {"product_version", "product_build", "product_type"}
    if not _check_exact_keys(value, keys, where, errors):
        return False
    assert isinstance(value, dict)
    ok = True
    for key in keys:
        ok = _nonempty_str(value.get(key), f"{where}.{key}", errors) and ok
    return ok


def validate_manifest(manifest: object, *, image_path: Path | None = None) -> list[str]:
    """Validate rootfs manifest schema (v2), relationships, cache key and image."""
    layout_mod = _load_layout_module()
    errors: list[str] = []
    top_keys = {
        "schema_version",
        "kind",
        "version",
        "commit",
        "time_policy",
        "inputs",
        "ipsw",
        "ipsw_build",
        "layout",
        "vm",
        "tools",
        "assembly",
        "image",
        "cache_key",
    }
    if not _check_exact_keys(manifest, top_keys, "manifest", errors):
        if not isinstance(manifest, dict):
            return errors
    if not isinstance(manifest, dict):
        return errors
    if manifest.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version must be {SCHEMA_VERSION}")
    if manifest.get("kind") != KIND:
        errors.append(f"kind must be {KIND!r}")
    version = manifest.get("version")
    if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
        errors.append("version must be a valid version string")
        version = None
    if not isinstance(manifest.get("commit"), str) or not COMMIT_RE.fullmatch(
        manifest["commit"]
    ):
        errors.append("commit must be a 40-char lowercase hex git commit")
    time_policy = manifest.get("time_policy")
    if not isinstance(time_policy, str) or "deterministic" not in time_policy:
        errors.append("time_policy must describe deterministic output")

    inputs = manifest.get("inputs")
    inputs_ok = _check_exact_keys(inputs, {"board", "scripts"}, "inputs", errors)
    if inputs_ok:
        assert isinstance(inputs, dict)
        board = inputs.get("board")
        if _check_exact_keys(board, {"path", "sha256"}, "inputs.board", errors):
            assert isinstance(board, dict)
            if board.get("path") != BOARD_REL:
                errors.append(f"inputs.board.path must be {BOARD_REL!r}")
            _sha256_str(board.get("sha256"), "inputs.board.sha256", errors)
        scripts = inputs.get("scripts")
        if not isinstance(scripts, list) or len(scripts) != len(EXPECTED_SCRIPT_PATHS):
            errors.append(
                f"inputs.scripts must contain {len(EXPECTED_SCRIPT_PATHS)} script entries"
            )
        else:
            paths: list[str] = []
            for index, entry in enumerate(scripts):
                if not _check_exact_keys(entry, {"path", "sha256"}, f"inputs.scripts[{index}]", errors):
                    continue
                assert isinstance(entry, dict)
                path = entry.get("path")
                if isinstance(path, str):
                    paths.append(path)
                _sha256_str(entry.get("sha256"), f"inputs.scripts[{index}].sha256", errors)
            if sorted(paths) != list(EXPECTED_SCRIPT_PATHS):
                errors.append("inputs.scripts paths do not match expected assembler scripts")
            if paths != sorted(paths):
                errors.append("inputs.scripts must be sorted by path")

    ipsw = manifest.get("ipsw")
    ipsw_ok = _check_exact_keys(
        ipsw, {"size", "sha256", "format", "aea_members"}, "ipsw", errors
    )
    if ipsw_ok:
        assert isinstance(ipsw, dict)
        if type(ipsw.get("size")) is not int or ipsw["size"] <= 0:
            errors.append("ipsw.size must be a positive integer")
        _sha256_str(ipsw.get("sha256"), "ipsw.sha256", errors)
        if ipsw.get("format") != "zip":
            errors.append("ipsw.format must be 'zip'")
        aea_members = ipsw.get("aea_members")
        if type(aea_members) is not int or aea_members < 0:
            errors.append("ipsw.aea_members must be a non-negative integer")
            aea_members = None
    else:
        aea_members = None

    ipsw_build = manifest.get("ipsw_build")
    ipsw_build_ok = _validate_ipsw_build(ipsw_build, "ipsw_build", errors)

    layout = manifest.get("layout")
    layout_errors = layout_mod.validate_layout_dict(layout)
    errors.extend(layout_errors)
    layout_ok = not layout_errors and isinstance(layout, dict)

    vm = manifest.get("vm")
    vm_ok = _check_exact_keys(
        vm, {"engine", "engine_version", "accel", "toolchain"}, "vm", errors
    )
    toolchain = None
    if vm_ok:
        assert isinstance(vm, dict)
        _nonempty_str(vm.get("engine"), "vm.engine", errors)
        _nonempty_str(vm.get("engine_version"), "vm.engine_version", errors)
        if vm.get("accel") != QEMU_ACCEL:
            errors.append(f"vm.accel must be {QEMU_ACCEL!r}")
        toolchain = vm.get("toolchain")
        tc_keys = {
            "name",
            "tag",
            "kernel_version",
            "kernel_sha256",
            "initramfs_sha256",
            "toolchain_json_sha256",
        }
        if _check_exact_keys(toolchain, tc_keys, "vm.toolchain", errors):
            assert isinstance(toolchain, dict)
            for key in ("name", "tag", "kernel_version"):
                _nonempty_str(toolchain.get(key), f"vm.toolchain.{key}", errors)
            for key in ("kernel_sha256", "initramfs_sha256", "toolchain_json_sha256"):
                _sha256_str(toolchain.get(key), f"vm.toolchain.{key}", errors)
        else:
            toolchain = None

    tools = manifest.get("tools")
    guest_tools = None
    tools_ok = _check_exact_keys(
        tools, {"build_rootfs", "python", "platform", "fsck_hfsplus", "guest"}, "tools", errors
    )
    if tools_ok:
        assert isinstance(tools, dict)
        if tools.get("build_rootfs") != BUILD_TOOL_VERSION:
            errors.append(f"tools.build_rootfs must be {BUILD_TOOL_VERSION}")
        for key in ("python", "platform", "fsck_hfsplus"):
            _nonempty_str(tools.get(key), f"tools.{key}", errors)
        guest_tools = tools.get("guest")
        gt_keys = {
            "kernel_version",
            "apfs_fuse_commit",
            "lzfse_commit",
            "ldid_sha256",
            "ldid_banner",
            "initramfs_sha256",
            "vmlinuz_sha256",
            "docker_image_id",
        }
        if _check_exact_keys(guest_tools, gt_keys, "tools.guest", errors):
            assert isinstance(guest_tools, dict)
            for key in ("kernel_version", "ldid_banner"):
                _nonempty_str(guest_tools.get(key), f"tools.guest.{key}", errors)
            for key in ("apfs_fuse_commit", "lzfse_commit"):
                if not isinstance(guest_tools.get(key), str) or not COMMIT_RE.fullmatch(
                    guest_tools[key]
                ):
                    errors.append(f"tools.guest.{key} must be a 40-char commit")
            for key in ("ldid_sha256", "initramfs_sha256", "vmlinuz_sha256"):
                _sha256_str(guest_tools.get(key), f"tools.guest.{key}", errors)
            docker_id = guest_tools.get("docker_image_id")
            if not isinstance(docker_id, str) or not DOCKER_IMAGE_ID_RE.fullmatch(docker_id):
                errors.append("tools.guest.docker_image_id must be sha256:<64 hex>")
            if isinstance(toolchain, dict):
                if guest_tools.get("kernel_version") != toolchain.get("kernel_version"):
                    errors.append("tools.guest.kernel_version must match vm.toolchain")
                if guest_tools.get("initramfs_sha256") != toolchain.get("initramfs_sha256"):
                    errors.append("tools.guest.initramfs_sha256 must match vm.toolchain")
                if guest_tools.get("vmlinuz_sha256") != toolchain.get("kernel_sha256"):
                    errors.append("tools.guest.vmlinuz_sha256 must match vm.toolchain")
        else:
            guest_tools = None

    assembly = manifest.get("assembly")
    assembly_ok = _check_exact_keys(
        assembly, {"components", "firstboot", "limitations"}, "assembly", errors
    )
    if assembly_ok:
        assert isinstance(assembly, dict)
        _validate_components(
            assembly.get("components"), aea_members=aea_members, errors=errors, where="assembly.components"
        )
        _validate_firstboot(assembly.get("firstboot"), "assembly.firstboot", errors)
        limits = assembly.get("limitations")
        if _check_exact_keys(
            limits,
            {"xattrs_preserved", "hardlinks_preserved", "kext_binaries_preserved"},
            "assembly.limitations",
            errors,
        ):
            assert isinstance(limits, dict)
            if limits.get("xattrs_preserved") is not False:
                errors.append("assembly.limitations.xattrs_preserved must be false")
            if limits.get("hardlinks_preserved") is not True:
                errors.append("assembly.limitations.hardlinks_preserved must be true")
            if limits.get("kext_binaries_preserved") is not True:
                errors.append(
                    "assembly.limitations.kext_binaries_preserved must be true"
                )

    image = manifest.get("image")
    image_ok = _check_exact_keys(
        image, {"filename", "size", "sha256", "sparse"}, "image", errors
    )
    if image_ok:
        assert isinstance(image, dict)
        filename = image.get("filename")
        if not isinstance(filename, str) or not IMAGE_NAME_RE.fullmatch(filename):
            errors.append("image.filename must be rootfs-base-<version>.img")
        elif version is not None and filename != f"rootfs-base-{version}.img":
            errors.append("image.filename does not match version")
        if type(image.get("size")) is not int or image["size"] <= 0:
            errors.append("image.size must be a positive integer")
        elif layout_ok and image["size"] != layout["image_size_bytes"]:
            errors.append("image.size must equal layout.image_size_bytes")
        _sha256_str(image.get("sha256"), "image.sha256", errors)
        if image.get("sparse") is not True:
            errors.append("image.sparse must be true")

    cache_key = manifest.get("cache_key")
    if not isinstance(cache_key, str) or not SHA256_RE.fullmatch(cache_key):
        errors.append("cache_key must be a 64-char lowercase sha256")
    elif (
        version is not None
        and inputs_ok
        and ipsw_ok
        and ipsw_build_ok
        and layout_ok
        and vm_ok
        and isinstance(vm, dict)
        and toolchain is not None
        and guest_tools is not None
    ):
        expected_key = _cache_key(
            version,
            inputs,
            ipsw,
            ipsw_build,
            layout,
            vm,
            guest_tools,
        )
        if cache_key != expected_key:
            errors.append("cache_key does not match manifest inputs")

    if image_path is not None:
        if not image_path.exists() or image_path.is_symlink() or not image_path.is_file():
            errors.append(f"image file does not exist: {image_path}")
        elif image_ok and isinstance(image.get("size"), int):
            actual_size = image_path.stat().st_size
            if actual_size != image["size"]:
                errors.append(
                    f"image size mismatch: got {actual_size}, expected {image['size']}"
                )
            actual_sha = _sha256_file(image_path)
            if isinstance(image.get("sha256"), str) and actual_sha != image["sha256"]:
                errors.append("image sha256 mismatch")
    return errors


def validate_vm_result(result: object, plan: BuildPlan) -> list[str]:
    """Validate guest vm-result.json against the job/plan contract."""
    errors: list[str] = []
    keys = {
        "schema_version",
        "status",
        "guest_clock_epoch",
        "ipsw_build",
        "components",
        "firstboot",
        "limitations",
    }
    if not _check_exact_keys(result, keys, "vm-result", errors):
        if not isinstance(result, dict):
            return errors
    if not isinstance(result, dict):
        return errors
    if result.get("schema_version") != 1:
        errors.append("vm-result schema_version must be 1")
    if result.get("status") != "ok":
        errors.append("vm-result status must be 'ok'")
    if type(result.get("guest_clock_epoch")) is not int or result["guest_clock_epoch"] <= 0:
        errors.append("vm-result guest_clock_epoch must be a positive integer")
    _validate_ipsw_build(result.get("ipsw_build"), "vm-result.ipsw_build", errors)
    _validate_components(
        result.get("components"),
        aea_members=plan.ipsw.aea_members,
        errors=errors,
        where="vm-result.components",
    )
    _validate_firstboot(result.get("firstboot"), "vm-result.firstboot", errors)
    limits = result.get("limitations")
    if _check_exact_keys(
        limits,
        {"xattrs_preserved", "hardlinks_preserved", "kext_binaries_preserved"},
        "vm-result.limitations",
        errors,
    ):
        assert isinstance(limits, dict)
        if limits.get("xattrs_preserved") is not False:
            errors.append("vm-result.limitations.xattrs_preserved must be false")
        if limits.get("hardlinks_preserved") is not True:
            errors.append("vm-result.limitations.hardlinks_preserved must be true")
        if limits.get("kext_binaries_preserved") is not True:
            errors.append("vm-result.limitations.kext_binaries_preserved must be true")
    # Cross-check firstboot plan counts against the repository module.
    plan_summary = _load_firstboot_module().plan_summary()
    firstboot = result.get("firstboot")
    if isinstance(firstboot, dict):
        for key, expected in (
            ("entries", plan_summary["entries"]),
            ("directories", plan_summary["directories"]),
            ("symlinks", plan_summary["symlinks"]),
            ("device_nodes", plan_summary["device_nodes"]),
        ):
            if firstboot.get(key) != expected:
                errors.append(f"vm-result.firstboot.{key} does not match firstboot plan")
    return errors


def _validate_image_with_fsck(plan: BuildPlan, image_path: Path) -> None:
    try:
        cp = subprocess.run(
            [plan.fsck_path, "-n", str(image_path)],
            capture_output=True,
            text=True,
            timeout=FSCK_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired as exc:
        raise RootfsBuildError(
            f"fsck.hfsplus validation timed out after {FSCK_TIMEOUT_SECONDS}s"
        ) from exc
    except OSError as exc:
        raise RootfsBuildError(f"cannot run fsck.hfsplus: {exc}") from exc
    if cp.returncode != 0:
        detail = _sanitize_text(
            cp.stderr or cp.stdout,
            ((str(plan.root), "<root>"), (str(image_path), "<image>")),
        )
        raise RootfsBuildError(
            f"fsck.hfsplus validation failed (rc={cp.returncode}): {detail}"
        )


def _plan_summary(plan: BuildPlan, driver: BuildDriver) -> dict:
    placeholder = dataclasses.replace(
        plan,
        work_dir=Path("<workdir>"),
        ipsw_path=Path("<ipsw-dir>") / "<ipsw>",
    )
    try:
        command = list(driver.command(placeholder))
    except RootfsBuildError:
        command = []
    tc = plan.toolchain
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": KIND,
        "version": plan.version,
        "commit": plan.commit,
        "device": plan.device,
        "board": {"path": BOARD_REL, "sha256": plan.board_sha256},
        "ipsw": _manifest_ipsw(plan.ipsw),
        "layout": plan.layout.to_manifest_dict(),
        "vm": {
            "engine": plan.engine_name,
            "engine_version": plan.engine_version,
            "accel": QEMU_ACCEL,
            "network": "none",
            "toolchain": {
                "name": tc["name"],
                "tag": tc["tag"],
                "kernel_version": tc["kernel"]["version"],
                "kernel_sha256": tc["kernel"]["sha256"],
                "initramfs_sha256": tc["initramfs"]["sha256"],
            },
            "command": command,
        },
        "tools": {
            "build_rootfs": BUILD_TOOL_VERSION,
            "python": platform.python_version(),
            "platform": f"{platform.system().lower()}-{platform.machine()}",
            "fsck_hfsplus": plan.fsck_version,
        },
        "output": str(plan.output_dir),
        "image_filename": plan.image_name,
    }


def _is_valid_pem_key(data: bytes) -> bool:
    if len(data) < 100 or len(data) > MAX_AE_KEY_BYTES:
        return False
    if b"BEGIN" not in data or b"PRIVATE KEY" not in data:
        return False
    return data.strip().endswith(b"-----")


def _resolve_aea_key(
    root: Path,
    plan: BuildPlan,
    aea_key_pem: str | None,
) -> bytes | None:
    if plan.ipsw.aea_members == 0:
        return None
    if aea_key_pem is not None:
        path = Path(aea_key_pem)
        if not path.is_absolute():
            path = root / path
        path = path.resolve()
        _require_local_or_outside(root, path, "AEA key PEM")
        if not path.is_file() or path.is_symlink():
            raise RootfsBuildError("AEA key PEM path must be a regular file")
        if path.stat().st_size > MAX_AE_KEY_BYTES:
            raise RootfsBuildError("AEA key PEM file is too large")
        data = path.read_bytes()
    else:
        url = plan.ipsw.aea_key_url
        if not url or not url.startswith("https://"):
            raise RootfsBuildError("IPSW AEA key URL missing or not https")
        try:
            with urllib.request.urlopen(url, timeout=30) as response:
                data = response.read(MAX_AE_KEY_BYTES + 1)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise RootfsBuildError(
                "failed to fetch AEA unwrapping key from WKMS URL "
                f"({type(exc).__name__})"
            ) from exc
    if not _is_valid_pem_key(data):
        raise RootfsBuildError("AEA unwrapping key is not a valid PEM private key")
    return data


def _sparse_create(path: Path, size: int) -> None:
    with path.open("wb") as handle:
        handle.truncate(size)
    if path.stat().st_size != size:
        raise RootfsBuildError("failed to create sparse image at declared size")


def _stage_workdir(root: Path, plan: BuildPlan, work_dir: Path, aea_key_pem: str | None) -> None:
    scratch_bytes = plan.toolchain["guest"]["scratch_bytes"]
    free = shutil.disk_usage(work_dir).free
    if free < scratch_bytes:
        raise RootfsBuildError(
            "insufficient free space for VM scratch image "
            f"({free} < {scratch_bytes})"
        )
    _sparse_create(work_dir / plan.image_name, plan.layout.image_size_bytes)
    _sparse_create(work_dir / "scratch.img", scratch_bytes)
    scripts_dir = work_dir / "scripts"
    scripts_dir.mkdir(mode=0o755)
    for entry in plan.script_inputs:
        src = root / entry["path"]
        dst = scripts_dir / Path(entry["path"]).name
        shutil.copyfile(src, dst)
        os.chmod(dst, 0o0644)
        if _sha256_file(dst) != entry["sha256"]:
            raise RootfsBuildError(f"assembler script changed while staging: {entry['path']}")
    key_bytes = _resolve_aea_key(root, plan, aea_key_pem)
    key_name = None
    if key_bytes is not None:
        key_path = work_dir / "aea-key.pem"
        fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, key_bytes)
            os.fsync(fd)
        finally:
            os.close(fd)
        key_name = "aea-key.pem"
    job = {
        "schema_version": 1,
        "ipsw_name": plan.ipsw_path.name,
        "ipsw_sha256": plan.ipsw.sha256,
        "ipsw_size": plan.ipsw.size,
        "volume_label": VOLUME_LABEL,
        "root_image_bytes": plan.layout.image_size_bytes,
        "root_device": "/dev/vda",
        "scratch_device": "/dev/vdb",
        "key_pem": key_name,
    }
    (work_dir / "vm-job.json").write_text(
        json.dumps(job, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _extract_guest_log(stdout: str, replacements: Sequence[tuple[str, str]]) -> str:
    lines: list[str] = []
    for raw in stdout.splitlines():
        line = raw.strip()
        if line.startswith("[guest]") or line.startswith("RAPHAEL_VM_") or line.startswith(
            "guest_assemble: FAIL:"
        ):
            lines.append(_sanitize_text(line, replacements, limit=500))
    return "\n".join(lines[-60:])


def build_rootfs(
    root: Path,
    *,
    ipsw: str,
    expected_sha256: str | None = None,
    expected_size: int | None = None,
    output: str | None = None,
    git_commit: str | None = None,
    version: str | None = None,
    qemu_engine: str = DEFAULT_QEMU_ENGINE,
    vm_toolchain: str | None = None,
    aea_key_pem: str | None = None,
    timeout: int = DEFAULT_BUILD_TIMEOUT_SECONDS,
    driver: BuildDriver | None = None,
    dry_run: bool = False,
) -> BuildResult:
    if type(timeout) is not int or timeout <= 0:
        raise RootfsBuildError("--timeout must be a positive integer")
    root = Path(root).resolve()
    plan, driver = plan_build(
        root,
        ipsw=ipsw,
        expected_sha256=expected_sha256,
        expected_size=expected_size,
        output=output,
        git_commit=git_commit,
        version=version,
        qemu_engine=qemu_engine,
        vm_toolchain=vm_toolchain,
        aea_key_pem=aea_key_pem,
        driver=driver,
    )
    summary = _plan_summary(plan, driver)
    summary["dry_run"] = dry_run
    summary["writes"] = "none" if dry_run else "image+manifest"
    if dry_run:
        return BuildResult(
            dry_run=True,
            output_dir=plan.output_dir,
            image_path=None,
            manifest_path=None,
            manifest=None,
            manifest_sha256=None,
            plan=summary,
        )

    output_dir = plan.output_dir
    _check_output_path(plan.root, output_dir)
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    work_dir = Path(
        tempfile.mkdtemp(prefix=f".{output_dir.name}.", dir=str(output_dir.parent))
    )
    replacements = (
        (str(plan.root), "<root>"),
        (str(plan.ipsw_path), "<ipsw>"),
        (str(work_dir), "<work>"),
        (str(plan.toolchain_dir), "<toolchain>"),
    )
    try:
        _stage_workdir(plan.root, plan, work_dir, aea_key_pem)
        run_plan = dataclasses.replace(plan, work_dir=work_dir)
        argv = driver.command(run_plan)
        result = driver.run(argv, timeout=timeout)
        stderr = _sanitize_text(result.stderr, replacements)
        stdout = _sanitize_text(result.stdout, replacements, limit=1200)
        guest_log = _extract_guest_log(result.stdout, replacements)
        if result.timed_out:
            raise RootfsBuildError(
                f"QEMU build timed out after {timeout}s: {stderr or stdout or guest_log}"
            )
        if result.returncode != 0:
            raise RootfsBuildError(
                f"QEMU build failed (rc={result.returncode}): "
                f"{guest_log or stderr or stdout or 'no output'}"
            )
        if "RAPHAEL_VM_OK" not in result.stdout:
            detail = guest_log or stderr or stdout or "missing success marker"
            raise RootfsBuildError(f"guest did not report success: {detail}")
        image_path = work_dir / plan.image_name
        if image_path.is_symlink() or not image_path.is_file():
            raise RootfsBuildError(
                f"guest build did not produce expected image file: {plan.image_name}"
            )
        actual_size = image_path.stat().st_size
        if actual_size != plan.layout.image_size_bytes:
            raise RootfsBuildError(
                "produced image size mismatch: "
                f"got {actual_size}, expected {plan.layout.image_size_bytes}"
            )
        result_path = work_dir / "vm-result.json"
        if result_path.is_symlink() or not result_path.is_file():
            raise RootfsBuildError("guest did not produce vm-result.json")
        try:
            guest_result = json.loads(result_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise RootfsBuildError(
                f"guest vm-result.json unreadable: {type(exc).__name__}"
            ) from exc
        guest_errors = validate_vm_result(guest_result, plan)
        if guest_errors:
            raise RootfsBuildError(
                "guest result failed validation: " + "; ".join(guest_errors)
            )
        image_sha = _sha256_file(image_path)
        _validate_image_with_fsck(plan, image_path)
        manifest = _make_manifest(plan, guest_result, image_sha)
        errors = validate_manifest(manifest, image_path=image_path)
        if errors:
            raise RootfsBuildError(
                "generated rootfs manifest failed validation: " + "; ".join(errors)
            )
        manifest_bytes = (
            json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        ).encode("utf-8")
        (work_dir / MANIFEST_NAME).write_bytes(manifest_bytes)
        for entry in list(work_dir.iterdir()):
            if entry.name in (plan.image_name, MANIFEST_NAME):
                continue
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()
        if output_dir.exists():
            shutil.rmtree(output_dir)
        work_dir.rename(output_dir)
        return BuildResult(
            dry_run=False,
            output_dir=output_dir,
            image_path=output_dir / plan.image_name,
            manifest_path=output_dir / MANIFEST_NAME,
            manifest=manifest,
            manifest_sha256=_sha256_bytes(manifest_bytes),
            plan=summary,
            guest_log=guest_log,
        )
    except Exception:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise


def main(argv: list[str] | None = None) -> int:
    default_root = str(REPO_ROOT)
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if raw_argv and not raw_argv[0].startswith("-") and raw_argv[0] not in (
        "build",
        "validate-manifest",
    ):
        print(
            f"rootfs: unknown command {raw_argv[0]!r} "
            "(expected build|validate-manifest)",
            file=sys.stderr,
        )
        return 2
    if raw_argv and raw_argv[0].startswith("-"):
        raw_argv = ["build", *raw_argv]
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)
    build_p = sub.add_parser("build", help="plan or build the sparse HFS+ rootfs base")
    build_p.add_argument("--root", default=default_root)
    build_p.add_argument("--ipsw", required=True, help="private IPSW path")
    build_p.add_argument("--expected-sha256", default=None)
    build_p.add_argument("--expected-size", type=lambda s: int(s, 0), default=None)
    build_p.add_argument(
        "--output",
        default=None,
        help="output directory (default: <root>/artifacts/rootfs/<version>)",
    )
    build_p.add_argument("--git-commit", default=None)
    build_p.add_argument("--version", default=None)
    build_p.add_argument("--qemu-engine", default=DEFAULT_QEMU_ENGINE)
    build_p.add_argument(
        "--vm-toolchain",
        default=None,
        help=f"prepared QEMU toolchain directory (default: {DEFAULT_VM_TOOLCHAIN})",
    )
    build_p.add_argument(
        "--aea-key-pem",
        default=None,
        help="optional local PEM for AEA WKMS key (else fetched from IPSW header URL)",
    )
    build_p.add_argument(
        "--timeout",
        type=lambda s: int(s, 0),
        default=DEFAULT_BUILD_TIMEOUT_SECONDS,
        help="QEMU build timeout in seconds",
    )
    build_p.add_argument("--dry-run", action="store_true")
    build_p.add_argument("--json", action="store_true")

    validate_p = sub.add_parser(
        "validate-manifest", help="validate rootfs manifest.json and optional image"
    )
    validate_p.add_argument("--manifest", required=True)
    validate_p.add_argument("--image", default=None)
    validate_p.add_argument("--json", action="store_true")

    if not raw_argv:
        parser.print_help(sys.stderr)
        return 2
    args = parser.parse_args(raw_argv)

    if args.command == "validate-manifest":
        manifest_path = Path(args.manifest)
        if not manifest_path.is_absolute():
            manifest_path = Path.cwd() / manifest_path
        image_path = Path(args.image) if args.image else None
        if image_path is not None and not image_path.is_absolute():
            image_path = Path.cwd() / image_path
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            print(f"rootfs manifest: FAIL: cannot read manifest: {exc}", file=sys.stderr)
            return 1
        errors = validate_manifest(manifest, image_path=image_path)
        if args.json:
            print(json.dumps({"ok": not errors, "errors": errors}, ensure_ascii=False, indent=2))
        elif errors:
            for err in errors:
                print(f"FAIL: {err}", file=sys.stderr)
        else:
            print("rootfs manifest: OK")
        return 0 if not errors else 1

    try:
        result = build_rootfs(
            Path(args.root),
            ipsw=args.ipsw,
            expected_sha256=args.expected_sha256,
            expected_size=args.expected_size,
            output=args.output,
            git_commit=args.git_commit,
            version=args.version,
            qemu_engine=args.qemu_engine,
            vm_toolchain=args.vm_toolchain,
            aea_key_pem=args.aea_key_pem,
            timeout=args.timeout,
            dry_run=args.dry_run,
        )
    except RootfsBuildError as exc:
        print(f"rootfs build: FAIL: {exc}", file=sys.stderr)
        return 1

    if args.json:
        payload = dict(result.plan)
        payload["dry_run"] = result.dry_run
        if result.manifest is not None:
            payload["manifest"] = result.manifest
            payload["manifest_sha256"] = result.manifest_sha256
        if result.guest_log:
            payload["guest_log"] = result.guest_log
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    if result.dry_run:
        plan = result.plan
        print(f"==> rootfs base {plan['version']} (dry-run)")
        print(f"device: {plan['device']} board sha256: {plan['board']['sha256']}")
        print(
            f"ipsw: size={plan['ipsw']['size']} sha256={plan['ipsw']['sha256']} "
            f"format={plan['ipsw']['format']} aea_members={plan['ipsw']['aea_members']}"
        )
        layout = plan["layout"]
        print(
            f"layout: {layout['root_partition']} {layout['root_fs']} "
            f"lba={layout['root_lba_start']}..{layout['root_lba_end']} "
            f"image_size={layout['image_size_bytes']} sparse=true"
        )
        vm = plan["vm"]
        print(
            f"vm: {vm['engine']} ({vm['engine_version']}) accel={vm['accel']} "
            f"toolchain={vm['toolchain']['name']}:{vm['toolchain']['tag']} "
            f"network=none"
        )
        print(f"image: {plan['image_filename']} -> {plan['output']}")
        if vm["command"]:
            print("command: " + " ".join(vm["command"]))
        print("dry-run: no artifacts written")
        return 0
    print(f"==> rootfs base {result.plan['version']} -> {result.output_dir}")
    for line in result.guest_log.splitlines():
        print(f"vm: {line}")
    print(
        f"image: {result.image_path.name} "
        f"({result.manifest['image']['size']} bytes, "
        f"sha256 {result.manifest['image']['sha256']})"
    )
    print(f"manifest: {MANIFEST_NAME} ({result.manifest_sha256})")
    print(
        f"ipsw: size={result.manifest['ipsw']['size']} "
        f"sha256={result.manifest['ipsw']['sha256']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
