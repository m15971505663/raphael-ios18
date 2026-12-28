#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Deterministic boot-chain integration and Android boot v2 packaging (T-M1-09).

Inputs are prebuilt artifacts (kernel, generated ADT, stage0, UEFI and
DarwinLoader objects) plus repository configuration truth (board.toml,
profiles, subsystem manifests, menu policy, module enablement and VERSION).
The tool validates every precondition, builds a deterministic boot-chain tar
payload, packs an Android boot v2 image through boot/pack, and writes
boot-manifest.json next to the image.  It never writes into tracked repository
paths and never prints or embeds private input contents.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

SCHEMA_VERSION = 1
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
PROFILE_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
DEVICE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
IMAGE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*\.img$")
MANIFEST_NAME = "boot-manifest.json"

# Canonical payload layout inside the ramdisk tar.  The file names are
# logical roles: they never include caller paths so output stays deterministic.
PAYLOAD_COMPONENTS: dict[str, str] = {
    "stage0": "boot/stage0/raphael_stage0.bin",
    "stage0_payload": "boot/stage0/raphael_stage0_payload.bin",
    "uefi": "boot/uefi/raphael_uefi.o",
    "darwin": "boot/darwin/raphael_darwin.o",
    "menu_config": "boot/config/menu_config.h",
    "darwin_config": "boot/config/darwin_config.h",
}
DEFAULT_INPUTS: dict[str, str] = {
    "kernel": "artifacts/kernel/kernel.macho",
    "adt": "artifacts/adt/kernel.adt",
    "stage0": "artifacts/boot-stage0/raphael_stage0.bin",
    "uefi": "artifacts/boot-uefi/raphael_uefi.o",
    "darwin": "artifacts/boot-darwin/raphael_darwin.o",
}
TIME_POLICY = (
    "deterministic: no wall-clock timestamps; tar entries sorted with "
    "mtime=0, uid=gid=0; JSON keys sorted"
)
ALLOWED_LOCAL_PREFIXES = ("inputs", "artifacts")
ALLOWED_RESEARCH_PREFIXES = (("research", "inputs"), ("research", "xnu"))


class BootBuildError(RuntimeError):
    """A user-facing boot integration/packaging failure."""


@dataclass(frozen=True)
class BoardInfo:
    path: Path
    sha256: str
    data: dict
    device: str
    sector_size: int
    boot_size_bytes: int


@dataclass(frozen=True)
class BootBuildResult:
    output_dir: Path
    image_path: Path
    manifest_path: Path
    manifest: dict
    manifest_sha256: str


def _load_module(name: str, path: Path):
    if not path.is_file():
        raise RuntimeError(f"missing boot integration dependency: {path}")
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    if spec is None:
        raise RuntimeError(f"cannot load module: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    loader.exec_module(module)
    return module


_HERE = Path(__file__).resolve().parent
_REPO = _HERE.parent
BOOTIMG = _load_module("raphael_boot_integrate_bootimg", _HERE / "pack" / "bootimg.py")
ADTLIB = _load_module("raphael_boot_integrate_adtlib", _HERE / "adt" / "adtlib.py")
MENU_CONFIG = _load_module("raphael_boot_integrate_menu_config", _HERE / "menu" / "config.py")
DARWIN_CONFIG = _load_module(
    "raphael_boot_integrate_darwin_config", _HERE / "darwin" / "config.py"
)
MODULE_CONTRACT = _load_module(
    "raphael_boot_integrate_module_contract", _REPO / "kernel" / "module_contract.py"
)
STAGE0_PAYLOAD = _load_module(
    "raphael_boot_integrate_stage0_payload", _HERE / "stage0" / "payload.py"
)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _resolve_input(root: Path, value: str | None, role: str) -> Path:
    if value is None:
        path = root / DEFAULT_INPUTS[role]
    else:
        path = Path(value)
        if not path.is_absolute():
            path = root / path
    return path.resolve()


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
    if len(parts) >= 2 and (parts[0], parts[1]) in ALLOWED_RESEARCH_PREFIXES:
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
        raise BootBuildError(
            f"{label} must not be inside a tracked repository path: {rel.as_posix()} "
            "(private inputs/artifacts must live under gitignored inputs/ or artifacts/)"
        )


def _read_input(root: Path, value: str | None, role: str) -> tuple[Path, bytes]:
    path = _resolve_input(root, value, role)
    if not path.is_file():
        raise BootBuildError(f"missing input {role}: {path}")
    _require_local_or_outside(root, path, f"input {role}")
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise BootBuildError(f"cannot read input {role} {path}: {exc}") from exc
    if not data:
        raise BootBuildError(f"empty input {role}: {path}")
    return path, data


def _load_version(root: Path) -> str:
    path = root / "VERSION"
    if not path.is_file():
        raise BootBuildError(f"missing VERSION file: {path}")
    version = path.read_text(encoding="utf-8").strip()
    if not VERSION_RE.fullmatch(version):
        raise BootBuildError(f"invalid VERSION string: {version!r}")
    return version


def _resolve_commit(root: Path, override: str | None) -> str:
    if override is not None:
        if not COMMIT_RE.fullmatch(override):
            raise BootBuildError("--git-commit must be a 40-char lowercase hex commit")
        return override
    try:
        cp = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise BootBuildError(
            f"cannot determine git commit for {root}: {exc} (pass --git-commit)"
        ) from exc
    if cp.returncode != 0:
        raise BootBuildError(
            f"cannot determine git commit for {root} (pass --git-commit)"
        )
    commit = cp.stdout.strip()
    if not COMMIT_RE.fullmatch(commit):
        raise BootBuildError(f"git rev-parse returned invalid commit: {commit!r}")
    return commit


def _load_board(root: Path) -> BoardInfo:
    path = root / "boards" / "raphael" / "board.toml"
    if not path.is_file():
        raise BootBuildError(f"missing board configuration: {path}")
    raw = path.read_bytes()
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise BootBuildError(f"invalid board TOML {path}: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise BootBuildError("board.toml: schema_version must be integer 1")
    project = data.get("project")
    if not isinstance(project, dict):
        raise BootBuildError("board.toml: missing [project] table")
    device = project.get("device")
    if not isinstance(device, str) or not DEVICE_RE.fullmatch(device):
        raise BootBuildError("board.toml: [project].device must be a valid identifier")
    storage = data.get("storage")
    if not isinstance(storage, dict):
        raise BootBuildError("board.toml: missing [storage] table")
    sector_size = storage.get("sector_size")
    if type(sector_size) is not int or sector_size <= 0:
        raise BootBuildError("board.toml: [storage].sector_size must be a positive integer")
    raw_boot_size = storage.get("boot_size_bytes")
    if type(raw_boot_size) is int:
        boot_size = raw_boot_size
    elif isinstance(raw_boot_size, str):
        try:
            boot_size = int(raw_boot_size, 0)
        except ValueError as exc:
            raise BootBuildError(
                f"board.toml: invalid [storage].boot_size_bytes: {raw_boot_size!r}"
            ) from exc
    else:
        raise BootBuildError("board.toml: [storage].boot_size_bytes is missing/invalid")
    if boot_size <= 0:
        raise BootBuildError("board.toml: [storage].boot_size_bytes must be > 0")
    if not isinstance(data.get("adt"), dict):
        raise BootBuildError("board.toml: missing [adt] table")
    return BoardInfo(
        path=path,
        sha256=_sha256(raw),
        data=data,
        device=device,
        sector_size=sector_size,
        boot_size_bytes=boot_size,
    )


def _validate_adt_input(adt_bytes: bytes, board: BoardInfo) -> dict:
    try:
        return ADTLIB.validate_adt(adt_bytes, board.data)
    except ADTLIB.AdtError as exc:
        raise BootBuildError(f"ADT validation failed: {exc}") from exc


def _resolve_profile_config(
    root: Path, profile: str
) -> tuple[list[str], bytes, bytes]:
    if not PROFILE_NAME_RE.fullmatch(profile):
        raise BootBuildError(f"unknown profile {profile!r}")
    profiles_dir = root / "boards" / "profiles"
    profile_path = profiles_dir / f"{profile}.toml"
    if not profile_path.is_file():
        raise BootBuildError(f"unknown profile {profile!r}: missing {profile_path}")
    manifests_dir = root / "kernel" / "subsystems"
    policy_path = root / "boot" / "menu" / "menu.toml"
    try:
        menu_header = MENU_CONFIG.generate(profiles_dir, policy_path)
    except MENU_CONFIG.ConfigError as exc:
        raise BootBuildError(
            "profile/menu configuration invalid: " + "; ".join(exc.errors)
        ) from exc
    try:
        darwin_header = DARWIN_CONFIG.generate(profiles_dir, manifests_dir)
        raw_tokens = DARWIN_CONFIG.profile_bootargs(profiles_dir, manifests_dir, profile)
    except DARWIN_CONFIG.ConfigError as exc:
        raise BootBuildError(
            "profile/bootargs configuration invalid: " + "; ".join(exc.errors)
        ) from exc
    canonical: list[str] = []
    for token in raw_tokens:
        canonical.append(_canonical_bootarg_token(token))
    return canonical, menu_header.encode("utf-8"), darwin_header.encode("utf-8")


def _canonical_bootarg_token(token: str) -> str:
    if not token:
        raise BootBuildError("empty boot-arg token")
    name, sep, value = token.partition("=")
    if not name:
        raise BootBuildError(f"invalid boot-arg token: {token!r}")
    if not sep:
        return name
    if all(0x20 <= ord(ch) <= 0x7E and ch not in ' "\\' for ch in value):
        return f"{name}={value}"
    escaped = value.replace("\\", "\\\\").replace('"', '\\"')
    return f'{name}="{escaped}"'


def _load_enabled_modules(root: Path, profile: str) -> tuple[list[dict], str]:
    errors = MODULE_CONTRACT.validate_modules(root)
    if errors:
        raise BootBuildError(
            "module configuration validation failed: " + "; ".join(errors)
        )
    try:
        profiles = MODULE_CONTRACT.load_modules_config(root)
    except MODULE_CONTRACT.ModuleContractError as exc:
        raise BootBuildError(str(exc)) from exc
    if profile not in profiles:
        raise BootBuildError(
            f"profile {profile!r} is not configured in boards/raphael/modules.toml"
        )
    try:
        specs = MODULE_CONTRACT.enabled_module_specs(root, profile)
    except MODULE_CONTRACT.ModuleContractError as exc:
        raise BootBuildError(
            f"module configuration validation failed: {exc}"
        ) from exc
    entries: list[dict] = []
    for info in specs:
        sources: list[dict] = []
        for source_rel in info.data.get("sources", []):
            src_path = info.directory / source_rel
            if not src_path.is_file():
                raise BootBuildError(
                    f"enabled module {info.path}: missing source {source_rel}"
                )
            raw = src_path.read_bytes()
            sources.append(
                {
                    "file": f"drivers/{info.path}/{source_rel}",
                    "size": len(raw),
                    "sha256": _sha256(raw),
                }
            )
        module_json_raw = info.module_json.read_bytes()
        entry = {
            "name": info.data["name"],
            "path": info.path,
            "subsystem": info.data["subsystem"],
            "module_json_sha256": _sha256(module_json_raw),
            "sources": sources,
        }
        digest_input = {
            key: entry[key]
            for key in ("name", "path", "subsystem", "module_json_sha256", "sources")
        }
        entry["sha256"] = _sha256(
            json.dumps(
                digest_input, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")
        )
        entries.append(entry)
    aggregate = _sha256(
        json.dumps(
            entries, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        ).encode("utf-8")
    )
    return entries, aggregate


def _tar_payload(files: list[tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name, data in sorted(files, key=lambda item: item[0]):
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            info.mode = 0o644
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            info.mtime = 0
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def _check_output_path(root: Path, output: Path) -> None:
    if output.exists() and not output.is_dir():
        raise BootBuildError(f"output path is not a directory: {output}")
    _require_local_or_outside(root, output, "output")


def _validate_hash_size(entry: object, where: str, errors: list[str]) -> None:
    if not isinstance(entry, dict):
        errors.append(f"{where} must be an object")
        return
    sha = entry.get("sha256")
    if not isinstance(sha, str) or not SHA256_RE.fullmatch(sha):
        errors.append(f"{where}.sha256 must be a 64-char lowercase sha256")
    size = entry.get("size")
    if type(size) is not int or size <= 0:
        errors.append(f"{where}.size must be a positive integer")


def validate_boot_manifest(
    manifest: object, image_bytes: bytes | None = None
) -> list[str]:
    """Validate boot-manifest.json fields and (when given) cross-check the image."""
    errors: list[str] = []
    if not isinstance(manifest, dict):
        return ["boot manifest must be a JSON object"]
    if manifest.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version must be integer {SCHEMA_VERSION}")
    version = manifest.get("version")
    if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
        errors.append("version must be a valid non-empty version string")
    commit = manifest.get("commit")
    if not isinstance(commit, str) or not COMMIT_RE.fullmatch(commit):
        errors.append("commit must be a 40-char lowercase hex git commit")
    profile = manifest.get("profile")
    if not isinstance(profile, str) or not PROFILE_NAME_RE.fullmatch(profile):
        errors.append("profile must be a valid profile name")
    board = manifest.get("board")
    if not isinstance(board, dict):
        errors.append("board must be an object")
    else:
        if board.get("path") != "boards/raphael/board.toml":
            errors.append("board.path must be boards/raphael/board.toml")
        if not isinstance(board.get("sha256"), str) or not SHA256_RE.fullmatch(
            board["sha256"]
        ):
            errors.append("board.sha256 must be a 64-char lowercase sha256")
    _validate_hash_size(manifest.get("kernel"), "kernel", errors)
    _validate_hash_size(manifest.get("adt"), "adt", errors)

    components = manifest.get("components")
    if not isinstance(components, dict):
        errors.append("components must be an object")
    else:
        if set(components) != set(PAYLOAD_COMPONENTS):
            errors.append(
                "components must contain exactly: " + ", ".join(PAYLOAD_COMPONENTS)
            )
        for role, expected_path in PAYLOAD_COMPONENTS.items():
            comp = components.get(role)
            _validate_hash_size(comp, f"components.{role}", errors)
            if isinstance(comp, dict) and comp.get("payload_path") != expected_path:
                errors.append(
                    f"components.{role}.payload_path must be {expected_path!r}"
                )

    bootargs = manifest.get("bootargs")
    if not isinstance(bootargs, list) or not all(
        isinstance(item, str) and item for item in bootargs
    ):
        errors.append("bootargs must be a list of non-empty strings")
        bootargs = []

    modules = manifest.get("enabled_modules")
    if not isinstance(modules, list):
        errors.append("enabled_modules must be a list")
    else:
        for index, module in enumerate(modules):
            where = f"enabled_modules[{index}]"
            if not isinstance(module, dict):
                errors.append(f"{where} must be an object")
                continue
            for key in ("name", "path", "subsystem", "module_json_sha256", "sha256"):
                value = module.get(key)
                if not isinstance(value, str) or not value:
                    errors.append(f"{where}.{key} must be a non-empty string")
            for key in ("module_json_sha256", "sha256"):
                value = module.get(key)
                if isinstance(value, str) and not SHA256_RE.fullmatch(value):
                    errors.append(f"{where}.{key} must be a 64-char lowercase sha256")
            sources = module.get("sources")
            if not isinstance(sources, list):
                errors.append(f"{where}.sources must be a list")
            else:
                for source_index, source in enumerate(sources):
                    src_where = f"{where}.sources[{source_index}]"
                    if not isinstance(source, dict):
                        errors.append(f"{src_where} must be an object")
                        continue
                    if not isinstance(source.get("file"), str) or not source["file"]:
                        errors.append(f"{src_where}.file must be a non-empty string")
                    if not isinstance(source.get("sha256"), str) or not SHA256_RE.fullmatch(
                        source["sha256"]
                    ):
                        errors.append(
                            f"{src_where}.sha256 must be a 64-char lowercase sha256"
                        )
                    if type(source.get("size")) is not int or source["size"] <= 0:
                        errors.append(f"{src_where}.size must be a positive integer")
        if manifest.get("enabled_modules_sha256") != _sha256(
            json.dumps(
                modules, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ).encode("utf-8")
        ):
            errors.append("enabled_modules_sha256 does not match enabled_modules")

    image = manifest.get("image")
    if not isinstance(image, dict):
        errors.append("image must be an object")
    else:
        file_name = image.get("file")
        if not isinstance(file_name, str) or not IMAGE_NAME_RE.fullmatch(file_name):
            errors.append("image.file must be a safe .img filename")
        if not isinstance(image.get("sha256"), str) or not SHA256_RE.fullmatch(
            image["sha256"]
        ):
            errors.append("image.sha256 must be a 64-char lowercase sha256")
        if type(image.get("size")) is not int or image["size"] <= 0:
            errors.append("image.size must be a positive integer")
        if image.get("boot_v2_header_version") != 2:
            errors.append("image.boot_v2_header_version must be 2")
        if type(image.get("page_size")) is not int or image["page_size"] <= 0:
            errors.append("image.page_size must be a positive integer")
        boot_id = image.get("boot_id_sha1")
        if not isinstance(boot_id, str) or not re.fullmatch(r"[0-9a-f]{40}", boot_id):
            errors.append("image.boot_id_sha1 must be a 40-char lowercase sha1")
        cmdline = image.get("cmdline")
        if not isinstance(cmdline, str):
            errors.append("image.cmdline must be a string")
        elif cmdline != " ".join(bootargs):
            errors.append("image.cmdline must equal the space-joined bootargs list")
        if image.get("extra_cmdline") != "":
            errors.append("image.extra_cmdline must be empty")
        sections = image.get("sections")
        if not isinstance(sections, dict):
            errors.append("image.sections must be an object")
        else:
            for name in ("kernel", "ramdisk", "dtb"):
                section = sections.get(name)
                _validate_hash_size(section, f"image.sections.{name}", errors)
                if isinstance(section, dict) and type(section.get("offset")) is not int:
                    errors.append(f"image.sections.{name}.offset must be an integer")

    build_env = manifest.get("build_environment")
    if not isinstance(build_env, dict):
        errors.append("build_environment must be an object")
    else:
        for key in ("tool", "project_version", "python", "platform"):
            if not isinstance(build_env.get(key), str) or not build_env[key].strip():
                errors.append(f"build_environment.{key} must be a non-empty string")
    if not isinstance(manifest.get("time_policy"), str) or not manifest[
        "time_policy"
    ].strip():
        errors.append("time_policy must be a non-empty string")

    if errors or image_bytes is None:
        return errors
    if not isinstance(image, dict) or not isinstance(components, dict):
        return errors
    try:
        parsed = BOOTIMG.validate_boot_image(image_bytes)
    except BOOTIMG.BootPackError as exc:
        errors.append(f"boot image validation failed: {exc}")
        return errors
    if len(image_bytes) != image.get("size"):
        errors.append("image.size does not match boot image bytes")
    if _sha256(image_bytes) != image.get("sha256"):
        errors.append("image.sha256 does not match boot image bytes")
    if parsed.id.hex() != image.get("boot_id_sha1"):
        errors.append("image.boot_id_sha1 does not match boot image id")
    if parsed.header_version != 2 or parsed.page_size != image.get("page_size"):
        errors.append("image header version/page size mismatch")
    if parsed.cmdline != image.get("cmdline") or parsed.extra_cmdline != "":
        errors.append("image cmdline does not match manifest")
    if len(parsed.kernel) != manifest["kernel"].get("size") or _sha256(
        parsed.kernel
    ) != manifest["kernel"].get("sha256"):
        errors.append("kernel section does not match manifest kernel hash/size")
    if len(parsed.dtb) != manifest["adt"].get("size") or _sha256(
        parsed.dtb
    ) != manifest["adt"].get("sha256"):
        errors.append("dtb section does not match manifest ADT hash/size")
    sections = image.get("sections", {})
    ramdisk_section = sections.get("ramdisk", {}) if isinstance(sections, dict) else {}
    if isinstance(ramdisk_section, dict):
        if len(parsed.ramdisk) != ramdisk_section.get("size") or _sha256(
            parsed.ramdisk
        ) != ramdisk_section.get("sha256"):
            errors.append("ramdisk section does not match manifest hash/size")
    try:
        with tarfile.open(fileobj=io.BytesIO(parsed.ramdisk), mode="r:") as tar:
            members = {member.name: member for member in tar.getmembers()}
            expected_names = set(PAYLOAD_COMPONENTS.values())
            if set(members) != expected_names:
                errors.append("ramdisk payload members do not match expected layout")
            for role, expected_path in PAYLOAD_COMPONENTS.items():
                member = members.get(expected_path)
                comp = components.get(role, {})
                if member is None or not member.isfile():
                    errors.append(f"ramdisk payload missing component {role}")
                    continue
                extracted = tar.extractfile(member)
                if extracted is None:
                    errors.append(f"ramdisk payload cannot read component {role}")
                    continue
                data = extracted.read()
                if len(data) != comp.get("size") or _sha256(data) != comp.get("sha256"):
                    errors.append(f"ramdisk payload component {role} hash/size mismatch")
                    continue
                if role == "stage0_payload":
                    try:
                        parsed_payload = STAGE0_PAYLOAD.parse_payload(data)
                    except STAGE0_PAYLOAD.PayloadError as exc:
                        errors.append(f"stage0 payload is invalid: {exc}")
                    else:
                        if (
                            parsed_payload.request_kind
                            != STAGE0_PAYLOAD.REQUEST_PROFILE
                        ):
                            errors.append(
                                "stage0 payload must carry a PROFILE one-shot request"
                            )
                        elif (
                            isinstance(profile, str)
                            and parsed_payload.request_profile != profile
                        ):
                            errors.append(
                                "stage0 payload requested profile does not match "
                                "manifest profile"
                            )
                        if parsed_payload.adt_size != manifest["adt"].get("size"):
                            errors.append(
                                "stage0 payload adt_size does not match manifest adt.size"
                            )
    except (tarfile.TarError, OSError) as exc:
        errors.append(f"ramdisk payload is not a valid deterministic tar: {exc}")
    return errors


def build_boot(
    root: Path,
    profile: str,
    *,
    kernel: str | None = None,
    adt: str | None = None,
    stage0: str | None = None,
    uefi: str | None = None,
    darwin: str | None = None,
    output: Path | str | None = None,
    git_commit: str | None = None,
) -> BootBuildResult:
    root = Path(root).resolve()
    if not root.is_dir():
        raise BootBuildError(f"repository root is not a directory: {root}")
    version = _load_version(root)
    commit = _resolve_commit(root, git_commit)
    board = _load_board(root)

    out_value = output if output is not None else root / "artifacts" / "boot" / profile
    out_dir = Path(out_value)
    if not out_dir.is_absolute():
        out_dir = root / out_dir
    out_dir = out_dir.resolve()
    _check_output_path(root, out_dir)

    _, kernel_bytes = _read_input(root, kernel, "kernel")
    _, adt_bytes = _read_input(root, adt, "adt")
    _, stage0_bytes = _read_input(root, stage0, "stage0")
    _, uefi_bytes = _read_input(root, uefi, "uefi")
    _, darwin_bytes = _read_input(root, darwin, "darwin")

    _validate_adt_input(adt_bytes, board)
    bootargs, menu_header, darwin_header = _resolve_profile_config(root, profile)
    enabled_modules, enabled_modules_sha256 = _load_enabled_modules(root, profile)
    try:
        stage0_payload_bytes = STAGE0_PAYLOAD.build_integration_payload(
            profile, len(adt_bytes)
        )
        parsed_stage0_payload = STAGE0_PAYLOAD.parse_payload(stage0_payload_bytes)
    except STAGE0_PAYLOAD.PayloadError as exc:
        raise BootBuildError(f"stage0 payload generation failed: {exc}") from exc
    if (
        parsed_stage0_payload.request_kind != STAGE0_PAYLOAD.REQUEST_PROFILE
        or parsed_stage0_payload.request_profile != profile
        or parsed_stage0_payload.adt_size != len(adt_bytes)
    ):
        raise BootBuildError("generated stage0 payload failed self-check")

    payload_by_role = {
        "stage0": stage0_bytes,
        "stage0_payload": stage0_payload_bytes,
        "uefi": uefi_bytes,
        "darwin": darwin_bytes,
        "menu_config": menu_header,
        "darwin_config": darwin_header,
    }
    payload = _tar_payload(
        [(PAYLOAD_COMPONENTS[role], data) for role, data in payload_by_role.items()]
    )
    cmdline = " ".join(bootargs)
    image_name = f"boot-{board.device}-{profile}-{version}.img"
    try:
        image_bytes = BOOTIMG.pack_boot_image(
            kernel=kernel_bytes,
            ramdisk=payload,
            dtb=adt_bytes,
            header_version=2,
            base=0,
            kernel_offset=0,
            ramdisk_offset=0,
            tags_offset=0,
            dtb_offset=0,
            page_size=board.sector_size,
            name=board.device,
            cmdline=cmdline,
            extra_cmdline="",
            max_size=board.boot_size_bytes,
        )
        parsed_image = BOOTIMG.validate_boot_image(
            image_bytes, max_size=board.boot_size_bytes
        )
    except BOOTIMG.BootPackError as exc:
        raise BootBuildError(f"boot image packing failed: {exc}") from exc

    image_summary = parsed_image.summary()
    sections = image_summary["sections"]
    components_manifest: dict[str, dict] = {}
    for role, payload_path in PAYLOAD_COMPONENTS.items():
        data = payload_by_role[role]
        components_manifest[role] = {
            "payload_path": payload_path,
            "size": len(data),
            "sha256": _sha256(data),
        }

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "version": version,
        "commit": commit,
        "profile": profile,
        "board": {
            "path": "boards/raphael/board.toml",
            "sha256": board.sha256,
        },
        "kernel": {"size": len(kernel_bytes), "sha256": _sha256(kernel_bytes)},
        "adt": {
            "size": len(adt_bytes),
            "sha256": _sha256(adt_bytes),
        },
        "components": components_manifest,
        "bootargs": bootargs,
        "enabled_modules": enabled_modules,
        "enabled_modules_sha256": enabled_modules_sha256,
        "image": {
            "file": image_name,
            "size": len(image_bytes),
            "sha256": _sha256(image_bytes),
            "boot_v2_header_version": parsed_image.header_version,
            "page_size": parsed_image.page_size,
            "boot_id_sha1": parsed_image.id.hex(),
            "cmdline": cmdline,
            "extra_cmdline": "",
            "addresses": image_summary["addresses"],
            "sections": {
                "kernel": {
                    "offset": sections["kernel"]["offset"],
                    "size": sections["kernel"]["size"],
                    "sha256": _sha256(kernel_bytes),
                },
                "ramdisk": {
                    "offset": sections["ramdisk"]["offset"],
                    "size": len(payload),
                    "sha256": _sha256(payload),
                },
                "dtb": {
                    "offset": sections["dtb"]["offset"],
                    "size": len(adt_bytes),
                    "sha256": _sha256(adt_bytes),
                },
            },
        },
        "build_environment": {
            "tool": "tools/build boot",
            "project_version": version,
            "python": platform.python_version(),
            "platform": f"{platform.system().lower()}-{platform.machine()}",
        },
        "time_policy": TIME_POLICY,
    }
    manifest_bytes = (
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")
    errors = validate_boot_manifest(manifest, image_bytes)
    if errors:
        raise BootBuildError(
            "generated boot manifest failed validation: " + "; ".join(errors)
        )

    out_dir.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix=f".{out_dir.name}.", dir=str(out_dir.parent)))
    try:
        (tmp_dir / image_name).write_bytes(image_bytes)
        (tmp_dir / MANIFEST_NAME).write_bytes(manifest_bytes)
        if out_dir.exists():
            shutil.rmtree(out_dir)
        tmp_dir.rename(out_dir)
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise
    return BootBuildResult(
        output_dir=out_dir,
        image_path=out_dir / image_name,
        manifest_path=out_dir / MANIFEST_NAME,
        manifest=manifest,
        manifest_sha256=_sha256(manifest_bytes),
    )


def _default_root() -> Path:
    return Path(__file__).resolve().parent.parent


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--root", default=str(_default_root()))
    parser.add_argument("--profile", required=True)
    parser.add_argument("--kernel", default=None)
    parser.add_argument("--adt", default=None)
    parser.add_argument("--stage0", default=None)
    parser.add_argument("--uefi", default=None)
    parser.add_argument("--darwin", default=None)
    parser.add_argument("--output", default=None)
    parser.add_argument("--git-commit", default=None)
    args = parser.parse_args(argv)
    try:
        result = build_boot(
            Path(args.root),
            args.profile,
            kernel=args.kernel,
            adt=args.adt,
            stage0=args.stage0,
            uefi=args.uefi,
            darwin=args.darwin,
            output=args.output,
            git_commit=args.git_commit,
        )
    except BootBuildError as exc:
        print(f"boot build: FAIL: {exc}", file=sys.stderr)
        return 1
    print(f"==> boot {args.profile} -> {result.output_dir}")
    print(
        f"image: {result.image_path.name} "
        f"({result.manifest['image']['size']} bytes, "
        f"sha256 {result.manifest['image']['sha256']})"
    )
    print(
        f"manifest: {result.manifest_path.name} ({result.manifest_sha256})"
    )
    print(f"bootargs: {len(result.manifest['bootargs'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
