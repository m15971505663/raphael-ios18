#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""IPSW -> sparse HFS+ rootfs base image orchestration (T-M2-04).

Flow (docs/ARCHITECTURE.md 6.1, ADR-0006):

  1. plan: load boards/raphael/board.toml geometry via image/layout.py,
     validate the private IPSW path (must be under gitignored inputs/ or
     outside tracked repository paths), verify size/sha256/ZIP container
     fingerprint, probe the one-shot container driver and optional host
     fsck.hfsplus validator;
  2. build: create a private temporary workspace under the gitignored output
     directory, invoke the one-shot Linux container driver (no host sudo/loop),
     validate the produced sparse HFS+ image (size + fsck.hfsplus -n), write a
     deterministic manifest.json and atomically publish the output directory;
     any failure removes the temporary workspace and leaves no partial output.

``--dry-run`` runs stage 1 only and never writes artifacts.  The shipped
container assembly helper (image/container/assemble_rootfs.sh) performs input
verification and ZIP unpacking, then explicitly fails when Apple root
filesystem extraction/adaptation (DMG/APFS, arm64e PAC handling) and HFS+
population are required: those stages are not implemented in T-M2-04 and the
tool refuses to publish an incomplete image.  Tests inject synthetic drivers
to cover orchestration, manifest and determinism without private inputs.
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
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, Sequence

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent

_LayoutMod = None


def _load_layout_module():
    global _LayoutMod
    if _LayoutMod is not None:
        return _LayoutMod
    path = HERE / "layout.py"
    loader = importlib.machinery.SourceFileLoader("raphael_image_layout", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    if spec is None:
        raise RuntimeError(f"cannot load layout module: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    _LayoutMod = module
    return module


SCHEMA_VERSION = 1
BUILD_TOOL_VERSION = 1
KIND = "raphael-rootfs-base"
MANIFEST_NAME = "manifest.json"
ASSEMBLY_REL = "image/container/assemble_rootfs.sh"
BOARD_REL = "boards/raphael/board.toml"
DEFAULT_CONTAINER_ENGINE = "docker"
# ubuntu:24.04 verified in docs/HOST-SETUP.md; a prepared image may be supplied
# via --container-image when container-side tools are installed.
DEFAULT_CONTAINER_IMAGE = "ubuntu:24.04"
VOLUME_LABEL = "raphael"
DEFAULT_BUILD_TIMEOUT_SECONDS = 4 * 60 * 60  # large private IPSW build budget
VERSION_PROBE_TIMEOUT_SECONDS = 10
FSCK_TIMEOUT_SECONDS = 60 * 60  # sparse 468 GiB rootfs check budget
MAX_STDERR_CHARS = 800

COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
IMAGE_NAME_RE = re.compile(r"^rootfs-base-[A-Za-z0-9][A-Za-z0-9._+-]*\.img$")
ALLOWED_LOCAL_PREFIXES = ("inputs", "artifacts")

TIME_POLICY = (
    "deterministic: no wall-clock timestamps; JSON keys sorted; manifest "
    "excludes private absolute input paths"
)


class RootfsBuildError(RuntimeError):
    """A user-facing rootfs build/orchestration failure."""


@dataclass(frozen=True)
class IpswInfo:
    size: int
    sha256: str
    format: str = "zip"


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
    assembly_script: Path
    assembly_sha256: str
    container_image: str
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


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(8 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _sanitize_text(
    text: str, replacements: Sequence[tuple[str, str]] = (), *, limit: int = MAX_STDERR_CHARS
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


def inspect_ipsw(
    path: Path,
    *,
    expected_sha256: str | None = None,
    expected_size: int | None = None,
) -> IpswInfo:
    """Validate an IPSW file's path-independent fingerprint and ZIP container."""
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
    if not path.is_file():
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
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError) as exc:
        raise RootfsBuildError(f"invalid IPSW ZIP container: {exc}") from exc
    if not names:
        raise RootfsBuildError("invalid IPSW ZIP container: archive has no entries")
    return IpswInfo(size=size, sha256=digest, format="zip")


def _resolve_engine(engine: str) -> str:
    if not isinstance(engine, str) or not engine.strip():
        raise RootfsBuildError("container engine must be a non-empty command")
    if "/" in engine:
        candidate = Path(engine)
        if not candidate.is_file() or not os.access(candidate, os.X_OK):
            raise RootfsBuildError(f"container engine is not executable: {engine}")
        return str(candidate.resolve())
    found = shutil.which(engine)
    if not found:
        raise RootfsBuildError(f"container engine not found in PATH: {engine}")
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
        detail = _sanitize_text(
            cp.stderr or cp.stdout, replacements, limit=200
        )
        raise RootfsBuildError(
            f"{label} version probe failed (rc={cp.returncode}): {detail}"
        )
    combined = (cp.stdout or cp.stderr).strip().splitlines()
    if not combined or not combined[0].strip():
        raise RootfsBuildError(f"{label} version probe returned no version string")
    return combined[0].strip()[:200]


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
        raise RootfsBuildError(f"cannot start container engine: {exc}") from exc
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


def build_container_command(
    *,
    engine_path: str,
    container_image: str,
    ipsw_path: Path,
    assembly_script: Path,
    work_dir: Path,
    layout,
    ipsw: IpswInfo,
    image_name: str,
    uid: int,
    gid: int,
) -> tuple[str, ...]:
    """Construct a deterministic one-shot container invocation (no shell)."""
    for label, path in (
        ("IPSW input", ipsw_path),
        ("assembly script", assembly_script),
        ("work directory", work_dir),
    ):
        if ":" in str(path):
            raise RootfsBuildError(
                f"{label} path contains ':' and cannot be bind-mounted safely"
            )
    if not isinstance(container_image, str) or not container_image.strip():
        raise RootfsBuildError("container image must be a non-empty string")
    if not IMAGE_NAME_RE.fullmatch(image_name):
        raise RootfsBuildError(f"invalid rootfs image filename: {image_name!r}")
    return (
        engine_path,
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
        "--tmpfs",
        "/tmp:rw,noexec,nosuid,nodev",
        "--user",
        f"{uid}:{gid}",
        "-v",
        f"{ipsw_path}:/input/ipsw:ro",
        "-v",
        f"{assembly_script}:/opt/raphael/assemble_rootfs.sh:ro",
        "-v",
        f"{work_dir}:/workspace:rw",
        "--workdir",
        "/workspace",
        "--entrypoint",
        "/bin/bash",
        container_image,
        "/opt/raphael/assemble_rootfs.sh",
        "--ipsw",
        "/input/ipsw",
        "--ipsw-sha256",
        ipsw.sha256,
        "--ipsw-size",
        str(ipsw.size),
        "--output",
        f"/workspace/{image_name}",
        "--image-size",
        str(layout.image_size_bytes),
        "--sector-size",
        str(layout.sector_size),
        "--volume-label",
        VOLUME_LABEL,
    )


class ContainerDriver:
    """One-shot Docker/Podman-compatible container driver (ADR-0006)."""

    def __init__(self, engine: str, container_image: str) -> None:
        self.requested_engine = engine
        self.executable = _resolve_engine(engine)
        self.name = Path(engine).name
        self.container_image = container_image
        self.uid = os.getuid()
        self.gid = os.getgid()

    def version(self) -> str:
        return _probe_version(
            self.executable,
            f"container engine {self.name!r}",
            replacements=((self.executable, "<engine>"),),
        )

    def command(self, plan: BuildPlan) -> tuple[str, ...]:
        if plan.work_dir is None:
            raise RootfsBuildError("internal error: build plan has no work directory")
        return build_container_command(
            engine_path=self.executable,
            container_image=plan.container_image,
            ipsw_path=plan.ipsw_path,
            assembly_script=plan.assembly_script,
            work_dir=plan.work_dir,
            layout=plan.layout,
            ipsw=plan.ipsw,
            image_name=plan.image_name,
            uid=self.uid,
            gid=self.gid,
        )

    def run(self, argv: Sequence[str], *, timeout: int) -> DriverResult:
        return _run_process(argv, timeout=timeout)


class BuildDriver(Protocol):
    name: str
    container_image: str

    def version(self) -> str: ...

    def command(self, plan: BuildPlan) -> tuple[str, ...]: ...

    def run(self, argv: Sequence[str], *, timeout: int) -> DriverResult: ...


def _check_output_path(root: Path, output: Path) -> None:
    if output.exists() and not output.is_dir():
        raise RootfsBuildError(f"output path is not a directory: {output}")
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
    container_engine: str = DEFAULT_CONTAINER_ENGINE,
    container_image: str = DEFAULT_CONTAINER_IMAGE,
    driver: BuildDriver | None = None,
) -> tuple[BuildPlan, BuildDriver]:
    root = Path(root).resolve()
    version_str = _load_version(root, version)
    commit = _resolve_commit(root, git_commit)
    board = _load_board(root)
    assembly_script = root / ASSEMBLY_REL
    if not assembly_script.is_file():
        raise RootfsBuildError(f"missing container assembly helper: {assembly_script}")
    assembly_sha256 = _sha256_file(assembly_script)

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

    if output is None:
        output_dir = root / "artifacts" / "rootfs" / version_str
    else:
        output_dir = Path(output)
        if not output_dir.is_absolute():
            output_dir = root / output_dir
    output_dir = output_dir.resolve()
    _check_output_path(root, output_dir)

    if driver is None:
        driver = ContainerDriver(container_engine, container_image)
    engine_version = driver.version()
    fsck_path, fsck_version = probe_host_fsck()
    pred_img = f"rootfs-base-{version_str}.img"
    plan = BuildPlan(
        root=root,
        version=version_str,
        commit=commit,
        board_sha256=board.board_sha256,
        device=board.device,
        layout=board.layout,
        ipsw_path=ipsw_path,
        ipsw=info,
        assembly_script=assembly_script,
        assembly_sha256=assembly_sha256,
        container_image=getattr(driver, "container_image", container_image),
        engine_name=getattr(driver, "name", Path(container_engine).name),
        engine_version=engine_version,
        fsck_path=fsck_path,
        fsck_version=fsck_version,
        output_dir=output_dir,
        image_name=pred_img,
    )
    return plan, driver


def _manifest_inputs(plan: BuildPlan) -> dict:
    return {
        "board": {"path": BOARD_REL, "sha256": plan.board_sha256},
        "assembly_script": {"path": ASSEMBLY_REL, "sha256": plan.assembly_sha256},
    }


def _manifest_ipsw(info: IpswInfo) -> dict:
    return {"size": info.size, "sha256": info.sha256, "format": info.format}


def _cache_key(
    version: str,
    inputs: dict,
    ipsw: dict,
    layout: dict,
    container_image: str,
) -> str:
    payload = {
        "schema_version": SCHEMA_VERSION,
        "kind": KIND,
        "version": version,
        "inputs": inputs,
        "ipsw": ipsw,
        "layout": layout,
        "container_image": container_image,
    }
    encoded = json.dumps(
        payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")
    return _sha256_bytes(encoded)


def _make_manifest(plan: BuildPlan, image_sha256: str) -> dict:
    inputs = _manifest_inputs(plan)
    ipsw = _manifest_ipsw(plan.ipsw)
    layout = plan.layout.to_manifest_dict()
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": KIND,
        "version": plan.version,
        "commit": plan.commit,
        "time_policy": TIME_POLICY,
        "inputs": inputs,
        "ipsw": ipsw,
        "layout": layout,
        "container": {
            "engine": plan.engine_name,
            "engine_version": plan.engine_version,
            "image": plan.container_image,
            "network": "none",
        },
        "tools": {
            "build_rootfs": BUILD_TOOL_VERSION,
            "python": platform.python_version(),
            "platform": f"{platform.system().lower()}-{platform.machine()}",
            "fsck_hfsplus": plan.fsck_version,
        },
        "image": {
            "filename": plan.image_name,
            "size": plan.layout.image_size_bytes,
            "sha256": image_sha256,
            "sparse": True,
        },
        "cache_key": _cache_key(
            plan.version, inputs, ipsw, layout, plan.container_image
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


def validate_manifest(
    manifest: object, *, image_path: Path | None = None
) -> list[str]:
    """Validate rootfs manifest schema, relationships, cache key and image."""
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
        "layout",
        "container",
        "tools",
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
    inputs_ok = _check_exact_keys(
        inputs, {"board", "assembly_script"}, "inputs", errors
    )
    if inputs_ok:
        for key, expected_path in (
            ("board", BOARD_REL),
            ("assembly_script", ASSEMBLY_REL),
        ):
            entry = inputs[key]
            if not _check_exact_keys(entry, {"path", "sha256"}, f"inputs.{key}", errors):
                continue
            if entry.get("path") != expected_path:
                errors.append(f"inputs.{key}.path must be {expected_path!r}")
            if not isinstance(entry.get("sha256"), str) or not SHA256_RE.fullmatch(
                entry["sha256"]
            ):
                errors.append(f"inputs.{key}.sha256 must be a 64-char lowercase sha256")

    ipsw = manifest.get("ipsw")
    ipsw_ok = _check_exact_keys(ipsw, {"size", "sha256", "format"}, "ipsw", errors)
    if ipsw_ok:
        if type(ipsw.get("size")) is not int or ipsw["size"] <= 0:
            errors.append("ipsw.size must be a positive integer")
        if not isinstance(ipsw.get("sha256"), str) or not SHA256_RE.fullmatch(
            ipsw["sha256"]
        ):
            errors.append("ipsw.sha256 must be a 64-char lowercase sha256")
        if ipsw.get("format") != "zip":
            errors.append("ipsw.format must be 'zip'")

    layout = manifest.get("layout")
    layout_errors = layout_mod.validate_layout_dict(layout)
    errors.extend(layout_errors)
    layout_ok = not layout_errors and isinstance(layout, dict)

    container = manifest.get("container")
    container_ok = _check_exact_keys(
        container,
        {"engine", "engine_version", "image", "network"},
        "container",
        errors,
    )
    if container_ok:
        for key in ("engine", "engine_version", "image"):
            _nonempty_str(container.get(key), f"container.{key}", errors)
        if container.get("network") != "none":
            errors.append("container.network must be 'none'")

    tools = manifest.get("tools")
    tools_ok = _check_exact_keys(
        tools,
        {"build_rootfs", "python", "platform", "fsck_hfsplus"},
        "tools",
        errors,
    )
    if tools_ok:
        if tools.get("build_rootfs") != BUILD_TOOL_VERSION:
            errors.append(f"tools.build_rootfs must be {BUILD_TOOL_VERSION}")
        for key in ("python", "platform", "fsck_hfsplus"):
            _nonempty_str(tools.get(key), f"tools.{key}", errors)

    image = manifest.get("image")
    image_ok = _check_exact_keys(
        image,
        {"filename", "size", "sha256", "sparse"},
        "image",
        errors,
    )
    if image_ok:
        filename = image.get("filename")
        if not isinstance(filename, str) or not IMAGE_NAME_RE.fullmatch(filename):
            errors.append("image.filename must be rootfs-base-<version>.img")
        elif version is not None and filename != f"rootfs-base-{version}.img":
            errors.append("image.filename does not match version")
        if type(image.get("size")) is not int or image["size"] <= 0:
            errors.append("image.size must be a positive integer")
        elif layout_ok and image["size"] != layout["image_size_bytes"]:
            errors.append("image.size must equal layout.image_size_bytes")
        if not isinstance(image.get("sha256"), str) or not SHA256_RE.fullmatch(
            image["sha256"]
        ):
            errors.append("image.sha256 must be a 64-char lowercase sha256")
        if image.get("sparse") is not True:
            errors.append("image.sparse must be true")

    cache_key = manifest.get("cache_key")
    if not isinstance(cache_key, str) or not SHA256_RE.fullmatch(cache_key):
        errors.append("cache_key must be a 64-char lowercase sha256")
    elif (
        version is not None
        and inputs_ok
        and ipsw_ok
        and layout_ok
        and container_ok
        and isinstance(container.get("image"), str)
    ):
        expected_key = _cache_key(
            version,
            inputs,
            ipsw,
            layout,
            container["image"],
        )
        if cache_key != expected_key:
            errors.append("cache_key does not match manifest inputs")

    if image_path is not None:
        if not image_path.exists() or not image_path.is_file():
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
    placeholder = dataclasses.replace(plan, work_dir=Path("<workdir>"))
    try:
        command = list(driver.command(placeholder))
    except RootfsBuildError:
        command = []
    return {
        "schema_version": SCHEMA_VERSION,
        "kind": KIND,
        "version": plan.version,
        "commit": plan.commit,
        "device": plan.device,
        "board": {"path": BOARD_REL, "sha256": plan.board_sha256},
        "ipsw": _manifest_ipsw(plan.ipsw),
        "layout": plan.layout.to_manifest_dict(),
        "container": {
            "engine": plan.engine_name,
            "engine_version": plan.engine_version,
            "image": plan.container_image,
            "network": "none",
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


def build_rootfs(
    root: Path,
    *,
    ipsw: str,
    expected_sha256: str | None = None,
    expected_size: int | None = None,
    output: str | None = None,
    git_commit: str | None = None,
    version: str | None = None,
    container_engine: str = DEFAULT_CONTAINER_ENGINE,
    container_image: str = DEFAULT_CONTAINER_IMAGE,
    timeout: int = DEFAULT_BUILD_TIMEOUT_SECONDS,
    driver: BuildDriver | None = None,
    dry_run: bool = False,
) -> BuildResult:
    if type(timeout) is not int or timeout <= 0:
        raise RootfsBuildError("--timeout must be a positive integer")
    plan, driver = plan_build(
        root,
        ipsw=ipsw,
        expected_sha256=expected_sha256,
        expected_size=expected_size,
        output=output,
        git_commit=git_commit,
        version=version,
        container_engine=container_engine,
        container_image=container_image,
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
    )
    try:
        run_plan = dataclasses.replace(plan, work_dir=work_dir)
        argv = driver.command(run_plan)
        result = driver.run(argv, timeout=timeout)
        stderr = _sanitize_text(result.stderr, replacements)
        stdout = _sanitize_text(result.stdout, replacements)
        if result.timed_out:
            raise RootfsBuildError(
                f"container build timed out after {timeout}s: {stderr or stdout}"
            )
        if result.returncode != 0:
            raise RootfsBuildError(
                f"container build failed (rc={result.returncode}): "
                f"{stderr or stdout or 'no output'}"
            )
        image_path = work_dir / plan.image_name
        if image_path.is_symlink() or not image_path.is_file():
            raise RootfsBuildError(
                f"container did not produce expected image file: {plan.image_name}"
            )
        actual_size = image_path.stat().st_size
        if actual_size != plan.layout.image_size_bytes:
            raise RootfsBuildError(
                "produced image size mismatch: "
                f"got {actual_size}, expected {plan.layout.image_size_bytes}"
            )
        image_sha = _sha256_file(image_path)
        _validate_image_with_fsck(plan, image_path)
        manifest = _make_manifest(plan, image_sha)
        errors = validate_manifest(manifest, image_path=image_path)
        if errors:
            raise RootfsBuildError(
                "generated rootfs manifest failed validation: " + "; ".join(errors)
            )
        manifest_bytes = (
            json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        ).encode("utf-8")
        (work_dir / MANIFEST_NAME).write_bytes(manifest_bytes)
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
    build_p.add_argument("--container-engine", default=DEFAULT_CONTAINER_ENGINE)
    build_p.add_argument("--container-image", default=DEFAULT_CONTAINER_IMAGE)
    build_p.add_argument(
        "--timeout",
        type=lambda s: int(s, 0),
        default=DEFAULT_BUILD_TIMEOUT_SECONDS,
        help="container build timeout in seconds",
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
            container_engine=args.container_engine,
            container_image=args.container_image,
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
        print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    if result.dry_run:
        plan = result.plan
        print(f"==> rootfs base {plan['version']} (dry-run)")
        print(f"device: {plan['device']} board sha256: {plan['board']['sha256']}")
        print(
            f"ipsw: size={plan['ipsw']['size']} sha256={plan['ipsw']['sha256']} "
            f"format={plan['ipsw']['format']}"
        )
        layout = plan["layout"]
        print(
            f"layout: {layout['root_partition']} {layout['root_fs']} "
            f"lba={layout['root_lba_start']}..{layout['root_lba_end']} "
            f"image_size={layout['image_size_bytes']} sparse=true"
        )
        cont = plan["container"]
        print(
            f"container: {cont['engine']} ({cont['engine_version']}) "
            f"image={cont['image']} network=none"
        )
        print(f"image: {plan['image_filename']} -> {plan['output']}")
        if cont["command"]:
            print("command: " + " ".join(cont["command"]))
        print("dry-run: no artifacts written")
        return 0
    print(f"==> rootfs base {result.plan['version']} -> {result.output_dir}")
    print(
        f"image: {result.image_path.name} "
        f"({result.manifest['image']['size']} bytes, "
        f"sha256 {result.manifest['image']['sha256']})"
    )
    print(f"manifest: {MANIFEST_NAME} ({result.manifest_sha256})")
    print(f"ipsw: size={result.manifest['ipsw']['size']} sha256={result.manifest['ipsw']['sha256']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
