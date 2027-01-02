#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Deterministic boot-chain integration and Android boot image packaging.

Host target (T-M1-09): prebuilt artifacts (kernel, generated ADT, stage0,
UEFI and DarwinLoader objects) plus repository configuration truth (board.toml,
profiles, subsystem manifests, menu policy, module enablement and VERSION) are
validated, packed into a deterministic boot-chain tar payload and an Android
boot v2 image through boot/pack, with boot-manifest.json next to the image.

Device target (T-M1-23/T-M1-27/T-M1-28/T-M1-29, ``--target device``): a
linked arm64 Image boot-chain binary (boot/device/build.py, direct
boot/device -> XNU chain with no UEFI runtime/FAT/menu and a fixed embedded
one-shot PROFILE request) plus a strictly parsed and VM-offset-flattened XNU
kernel Mach-O, ADT and post-kernel
stage1/boot_args storage are laid out in the sourced physical memory map and
packed as an Android boot v0 image (gzip arm64 Image followed by one
validated flattened FDT in the kernel section) with a device
boot-manifest.json.  Layout order is chain -> stage0 payload -> flattened
kernel -> ADT -> boot_args/handoff storage, so boot_args and deviceTreeP lie
at or after kernel_end inside the XNU arm64 bootstrap KVA mapping
(osfmk/arm64/start.s:560-619,795-797; arm_vm_init.c:1599).  Explicit
image-base/XNU window parameters and one FDT source are required until
T-M1-16 RAM-boot evidence lands; --xnu-entry-offset must match the Mach-O
entry (LC_UNIXTHREAD pc or LC_MAIN), --xnu-virt-base must satisfy virtBase +
(kernel_base - phys_base) == __TEXT vmaddr, --xnu-top-of-kernel-data must
cover the whole device image end.  The appended FDT is either an explicit
private/workspace flattened FDT (--fdt) or generated deterministically from
the explicit stock boot image + DTBO table (--stock-boot + --dtbo) by
applying the matching stock base FDT and RAPHAEL overlay #15; both are
validated against the sourced board.toml [boot] FDT identity and never
copied into the repo.

It never writes into tracked repository paths and never prints or embeds
private input contents.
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
import struct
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
BOOT_VERSION_PROPERTY = "raphael-boot-version"
KERNEL_SHA256_PROPERTY = "raphael-kernel-sha256"
RANDOM_SEED_PROPERTY = "random-seed"
# XNU IONVRAM.cpp:1425-1432 panics when /chosen/nvram-bank-size is 0 bytes.
# The D22AP template ships zeroed NVRAM sizes and a zeroed 8192-byte proxy
# buffer without nvram-raw; prime a valid V3 bank in proxy mode (nvram-raw =
# 0 -> _rawController = 0, sync never touches hardware; IONVRAMV3Handler.cpp
# v3_store_header is 24 bytes, isValidImage requires length >= 24 and the
# NVV3 signature/version; unserializeImage requires storeHeader->size ==
# bank_size and nvram-raw present in /chosen).  Reuse the template's 8192-byte
# proxy-data length so the ADT grows by only the new nvram-raw property.
NVRAM_BANK_SIZE = 0x2000
NVRAM_SYSTEM_SIZE = 0x800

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
    "boot_chain": "artifacts/boot-device/raphael_device_chain.bin",
    "boot_chain_meta": "artifacts/boot-device/raphael_device_chain.json",
}
DEVICE_COMPONENTS = ("boot_chain", "darwin_config")
DEVICE_RAMDISK = (
    b"raphael-ios18 device boot image; boot chain payload is embedded in the "
    b"kernel Image section\n"
)
DEVICE_TARGET = "device"
HOST_TARGET = "host"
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
DEVICE_LAYOUT = _load_module(
    "raphael_boot_integrate_device_layout", _HERE / "device" / "layout.py"
)
DEVICE_FDT = _load_module(
    "raphael_boot_integrate_device_fdt", _HERE / "device" / "fdt.py"
)
FDT_SOURCE_EXPLICIT = "explicit-file"
FDT_SOURCE_STOCK_DTBO = "stock-boot+dtbo-overlay"
FDT_IDENTITY_KEYS = ("model", "compatible", "board_id", "msm_id")
FDT_HEADER_KEYS = (
    "totalsize",
    "version",
    "last_comp_version",
    "off_mem_rsvmap",
    "off_dt_struct",
    "size_dt_struct",
    "off_dt_strings",
    "size_dt_strings",
)
FDT_SUMMARY_KEYS = ("nodes", "properties", "root_children")
FDT_BASE_KEYS = (
    "source",
    "offset",
    "size",
    "sha256",
    "magic",
    "identity",
    "header",
    "summary",
)
FDT_PROVENANCE_KEYS = ("rule", "stock_boot", "dtbo", "overlay")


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


def nvram_v3_chosen_properties(bank_size: int = NVRAM_BANK_SIZE) -> dict[str, bytes]:
    """Build deterministic V3 NVRAM /chosen properties for XNU IONVRAM.

    Layout follows pinned XNU iokit/Kernel/IONVRAMV3Handler.cpp:53-63
    (packed 24-byte v3_store_header), :32/:97-100 (:32 VARIABLE_STORE_SIGNATURE
    'NVV3' = 0x4E565633, version 1), :268-277 isValidImage and :279-308 init.
    system_size + common_size == bank_size; common_size must exceed the
    24-byte header so _commonSize = common_size - 24 stays positive.  The
    remaining bytes are 0xff so unserializeVariables stops at the first
    invalid startId.  nvram-raw = 0 selects IONVRAM proxy mode.
    """
    if (
        type(bank_size) is not int
        or bank_size <= 24 + NVRAM_SYSTEM_SIZE
        or bank_size > 0x100000
    ):
        raise BootBuildError(
            f"invalid NVRAM bank size {bank_size!r}: must be an integer in "
            f"({24 + NVRAM_SYSTEM_SIZE}, {0x100000}]"
        )
    header = struct.pack(
        "<IIIBBBBII",
        0x4E565633,
        bank_size,
        1,
        0,
        0,
        1,
        0,
        NVRAM_SYSTEM_SIZE,
        bank_size - NVRAM_SYSTEM_SIZE,
    )
    assert len(header) == 24
    proxy_data = header + b"\xff" * (bank_size - len(header))
    return {
        "nvram-bank-size": struct.pack("<I", bank_size),
        "nvram-bank-count": struct.pack("<I", 1),
        "nvram-current-bank": struct.pack("<I", 0),
        "nvram-raw": struct.pack("<I", 0),
        "nvram-proxy-data": proxy_data,
    }


def inject_boot_metadata(adt_bytes: bytes, version: str, kernel_sha256: str) -> bytes:
    """Stamp boot version/kernel sha256, random-seed and V3 NVRAM into /chosen.

    /chosen/random-seed satisfies XNU PE_get_random_seed (pexpert/gen/pe_gen.c:175-213),
    which panics when the property is missing, NULL, zero-length or all-zero, and
    bootseed_init_bootloader (osfmk/prng/prng_random.c:117-131), which requires
    SEED_SIZE=64 bytes or panics. XNU zeroes the RAM property in place after reading.

    Also deterministically injects a valid V3 NVRAM proxy-mode store
    (nvram_v3_chosen_properties), fixing the IONVRAM.cpp:1432 "NVRAM size is 0
    bytes" panic from the zeroed D22AP template bank metadata; the store does
    not depend on random numbers and injection is idempotent.

    The seed is a deterministic SHA-512 derivation from domain tag, version and
    kernel sha256 for reproducible RAM/debug boot. It is NOT a hardware TRNG
    entropy source; production-grade cryptographic entropy remains an open item.
    """
    if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
        raise BootBuildError(f"invalid boot metadata version: {version!r}")
    if not isinstance(kernel_sha256, str) or not SHA256_RE.fullmatch(kernel_sha256):
        raise BootBuildError("invalid boot metadata kernel sha256")
    try:
        nvram_stamped = ADTLIB.set_chosen_binary_properties(
            adt_bytes, nvram_v3_chosen_properties(), max_value_size=NVRAM_BANK_SIZE
        )
        stamped = ADTLIB.set_chosen_properties(
            nvram_stamped,
            {
                BOOT_VERSION_PROPERTY: version,
                KERNEL_SHA256_PROPERTY: kernel_sha256,
            },
        )
        seed = hashlib.sha512(
            b"raphael-xnu-random-seed-v1\x00"
            + version.encode("ascii")
            + bytes.fromhex(kernel_sha256)
        ).digest()
        assert len(seed) == 64 and seed != b"\0" * 64
        return ADTLIB.set_chosen_binary_properties(
            stamped, {RANDOM_SEED_PROPERTY: seed}
        )
    except ADTLIB.AdtError as exc:
        raise BootBuildError(f"boot metadata injection failed: {exc}") from exc


def _resolve_profile_bootargs_config(
    root: Path, profile: str
) -> tuple[list[str], bytes]:
    if not PROFILE_NAME_RE.fullmatch(profile):
        raise BootBuildError(f"unknown profile {profile!r}")
    profiles_dir = root / "boards" / "profiles"
    profile_path = profiles_dir / f"{profile}.toml"
    if not profile_path.is_file():
        raise BootBuildError(f"unknown profile {profile!r}: missing {profile_path}")
    manifests_dir = root / "kernel" / "subsystems"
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
    return canonical, darwin_header.encode("utf-8")


def _resolve_profile_config(
    root: Path, profile: str
) -> tuple[list[str], bytes, bytes]:
    canonical, darwin_header = _resolve_profile_bootargs_config(root, profile)
    profiles_dir = root / "boards" / "profiles"
    policy_path = root / "boot" / "menu" / "menu.toml"
    try:
        menu_header = MENU_CONFIG.generate(profiles_dir, policy_path)
    except MENU_CONFIG.ConfigError as exc:
        raise BootBuildError(
            "profile/menu configuration invalid: " + "; ".join(exc.errors)
        ) from exc
    return canonical, menu_header.encode("utf-8"), darwin_header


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


def _hex_u64(value: object, where: str, errors: list[str]) -> int | None:
    if not isinstance(value, str) or not re.fullmatch(r"0x[0-9a-fA-F]+", value):
        errors.append(f"{where} must be a 0x... hex string")
        return None
    number = int(value, 16)
    if number < 0 or number > 0xFFFFFFFFFFFFFFFF:
        errors.append(f"{where} must fit in 64 bits")
        return None
    return number


def _validate_params_block(manifest: dict, errors: list[str]) -> None:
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
            board.get("sha256", "")
        ):
            errors.append("board.sha256 must be a 64-char lowercase sha256")
    _validate_hash_size(manifest.get("kernel"), "kernel", errors)
    _validate_hash_size(manifest.get("adt"), "adt", errors)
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


def _validate_modules_block(manifest: dict, errors: list[str]) -> None:
    modules = manifest.get("enabled_modules")
    if not isinstance(modules, list):
        errors.append("enabled_modules must be a list")
        return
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
        json.dumps(modules, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode(
            "utf-8"
        )
    ):
        errors.append("enabled_modules_sha256 does not match enabled_modules")


def _validate_device_kernel_flattened(
    kernel: object, errors: list[str]
) -> dict | None:
    """Validate kernel.flattened metadata and return parsed invariants."""
    if not isinstance(kernel, dict):
        errors.append("kernel must be an object")
        return None
    flat = kernel.get("flattened")
    if not isinstance(flat, dict):
        errors.append("kernel.flattened must be an object")
        return None
    if type(flat.get("size")) is not int or flat["size"] <= 0:
        errors.append("kernel.flattened.size must be a positive integer")
    if not isinstance(flat.get("sha256"), str) or not SHA256_RE.fullmatch(
        flat.get("sha256", "")
    ):
        errors.append(
            "kernel.flattened.sha256 must be a 64-char lowercase sha256"
        )
    text_vmaddr = _hex_u64(
        flat.get("text_vmaddr"), "kernel.flattened.text_vmaddr", errors
    )
    entry_offset = _hex_u64(
        flat.get("entry_offset"), "kernel.flattened.entry_offset", errors
    )
    entry_va = _hex_u64(
        flat.get("entry_va"), "kernel.flattened.entry_va", errors
    )
    entry_source = flat.get("entry_source")
    if entry_source not in ("lc_unixthread", "lc_main"):
        errors.append(
            "kernel.flattened.entry_source must be lc_unixthread or lc_main"
        )
    segments = flat.get("segments")
    if not isinstance(segments, list) or not segments:
        errors.append("kernel.flattened.segments must be a non-empty list")
        return None
    parsed_segments = []
    names: set[str] = set()
    for index, segment in enumerate(segments):
        where = f"kernel.flattened.segments[{index}]"
        if not isinstance(segment, dict):
            errors.append(f"{where} must be an object")
            continue
        name = segment.get("name")
        if not isinstance(name, str) or not name:
            errors.append(f"{where}.name must be a non-empty string")
            continue
        if name in names:
            errors.append(f"{where}.name duplicates {name!r}")
        names.add(name)
        mapped = segment.get("mapped")
        if not isinstance(mapped, bool):
            errors.append(f"{where}.mapped must be a boolean")
            continue
        vmaddr = _hex_u64(segment.get("vmaddr"), f"{where}.vmaddr", errors)
        fileoff = _hex_u64(segment.get("fileoff"), f"{where}.fileoff", errors)
        vmsize = segment.get("vmsize")
        filesize = segment.get("filesize")
        initprot = segment.get("initprot")
        maxprot = segment.get("maxprot")
        segflags = segment.get("flags")
        zero_fill = segment.get("zero_fill_size")
        if type(vmsize) is not int or vmsize < 0:
            errors.append(f"{where}.vmsize must be a non-negative integer")
        if type(filesize) is not int or filesize < 0:
            errors.append(f"{where}.filesize must be a non-negative integer")
        if type(initprot) is not int or not 0 <= initprot <= 7:
            errors.append(f"{where}.initprot must be in 0..7")
        if type(maxprot) is not int or not 0 <= maxprot <= 7:
            errors.append(f"{where}.maxprot must be in 0..7")
        if type(segflags) is not int or segflags < 0:
            errors.append(f"{where}.flags must be a non-negative integer")
        if type(zero_fill) is not int or zero_fill < 0:
            errors.append(f"{where}.zero_fill_size must be a non-negative integer")
        if mapped:
            vm_offset = _hex_u64(
                segment.get("vm_offset"), f"{where}.vm_offset", errors
            )
            if (
                type(vmsize) is int
                and type(filesize) is int
                and vmsize > 0
                and filesize <= vmsize
                and type(zero_fill) is int
                and zero_fill == vmsize - filesize
            ):
                pass
            else:
                errors.append(
                    f"{where} mapped segment requires vmsize>0, "
                    "filesize<=vmsize and zero_fill_size=vmsize-filesize"
                )
            if (
                type(initprot) is int
                and type(maxprot) is int
                and (initprot & ~maxprot) != 0
            ):
                errors.append(f"{where}.initprot must be a subset of maxprot")
            if (
                vmaddr is not None
                and vmsize is not None
                and vmsize >= 0
                and vmaddr + vmsize > 0xFFFFFFFFFFFFFFFF
            ):
                errors.append(f"{where} vm range overflows 64 bits")
            if (
                fileoff is not None
                and filesize is not None
                and filesize >= 0
                and fileoff + filesize > 0xFFFFFFFFFFFFFFFF
            ):
                errors.append(f"{where} file range overflows 64 bits")
            if vm_offset is not None and vmaddr is not None and text_vmaddr is not None:
                if vm_offset != vmaddr - text_vmaddr:
                    errors.append(
                        f"{where}.vm_offset must equal vmaddr - text_vmaddr"
                    )
            parsed_segments.append(
                {
                    "name": name,
                    "mapped": True,
                    "vmaddr": vmaddr,
                    "vm_offset": vm_offset,
                    "vmsize": vmsize,
                    "fileoff": fileoff,
                    "filesize": filesize,
                    "initprot": initprot,
                    "zero_fill_size": zero_fill,
                }
            )
        else:
            if segment.get("vm_offset") is not None:
                errors.append(f"{where}.vm_offset must be null for unmapped segment")
            if type(vmsize) is int and vmsize != 0:
                errors.append(f"{where}.vmsize must be 0 for unmapped segment")
            if (
                type(filesize) is int
                and filesize > 0
                and name != "__CTF"
            ):
                errors.append(
                    f"{where} zero-vmsize file-only segment is only allowed for __CTF"
                )
            if type(zero_fill) is int and zero_fill != 0:
                errors.append(f"{where}.zero_fill_size must be 0 when unmapped")

    if errors or text_vmaddr is None or entry_offset is None or entry_va is None:
        return None
    if entry_va != text_vmaddr + entry_offset:
        errors.append("kernel.flattened.entry_va must equal text_vmaddr + entry_offset")
    if entry_offset & 3:
        errors.append("kernel.flattened.entry_offset must be 4-byte aligned")
    if not parsed_segments:
        errors.append("kernel.flattened must contain mapped segments")
        return None
    if not any(
        seg["name"] == "__TEXT" and seg["vm_offset"] == 0
        for seg in parsed_segments
    ):
        errors.append("kernel.flattened must contain __TEXT at vm_offset 0")
    ordered = sorted(parsed_segments, key=lambda item: item["vm_offset"])
    previous_end = 0
    for segment in ordered:
        if segment["vm_offset"] < previous_end:
            errors.append("kernel.flattened mapped segments overlap")
        previous_end = max(previous_end, segment["vm_offset"] + segment["vmsize"])
    flattened_size = flat.get("size")
    if type(flattened_size) is int and flattened_size != previous_end:
        errors.append(
            "kernel.flattened.size must equal the flattened mapped segment span"
        )
    entry_segment = None
    for segment in ordered:
        start = segment["vm_offset"]
        end = start + segment["vmsize"]
        if start <= entry_offset and entry_offset + 4 <= end:
            entry_segment = segment
            break
    if entry_segment is None:
        errors.append("kernel.flattened.entry_offset lies outside mapped segments")
    else:
        if not (entry_segment["initprot"] & 4):
            errors.append("kernel.flattened entry segment is not executable")
        if entry_offset + 4 > entry_segment["vm_offset"] + entry_segment["filesize"]:
            errors.append("kernel.flattened entry lies in zero-fill segment data")
    return {
        "size": flat.get("size"),
        "sha256": flat.get("sha256"),
        "text_vmaddr": text_vmaddr,
        "entry_offset": entry_offset,
        "entry_va": entry_va,
    }


def _validate_hex_cell_list(
    value: object,
    where: str,
    errors: list[str],
    *,
    allow_empty: bool = False,
) -> None:
    if not isinstance(value, list):
        errors.append(f"{where} must be a list of 0x... hex cell strings")
        return
    if not value:
        if not allow_empty:
            errors.append(f"{where} must not be empty")
        return
    for item in value:
        if (
            not isinstance(item, str)
            or not re.fullmatch(r"0x[0-9a-f]+", item)
            or int(item, 16) > 0xFFFFFFFF
        ):
            errors.append(
                f"{where} entries must be lowercase 32-bit 0x... hex strings"
            )
            return
    if len(value) % 2 != 0:
        errors.append(f"{where} must contain cell pairs")


def _validate_fdt_identity_obj(
    entry: object,
    where: str,
    errors: list[str],
    *,
    require_msm: bool,
) -> None:
    if not isinstance(entry, dict):
        errors.append(f"{where} must be an object")
        return
    if set(entry) != set(FDT_IDENTITY_KEYS):
        errors.append(
            f"{where} must contain exactly " + ", ".join(FDT_IDENTITY_KEYS)
        )
        return
    model = entry.get("model")
    if not isinstance(model, str) or not model.strip():
        errors.append(f"{where}.model must be a non-empty string")
    compatible = entry.get("compatible")
    if (
        not isinstance(compatible, list)
        or not compatible
        or not all(isinstance(item, str) and item.strip() for item in compatible)
    ):
        errors.append(f"{where}.compatible must be a non-empty string list")
    _validate_hex_cell_list(entry.get("board_id"), f"{where}.board_id", errors)
    _validate_hex_cell_list(
        entry.get("msm_id"),
        f"{where}.msm_id",
        errors,
        allow_empty=not require_msm,
    )


def _validate_fdt_header_obj(entry: object, where: str, errors: list[str]) -> None:
    if not isinstance(entry, dict):
        errors.append(f"{where} must be an object")
        return
    if set(entry) != set(FDT_HEADER_KEYS):
        errors.append(
            f"{where} must contain exactly " + ", ".join(FDT_HEADER_KEYS)
        )
        return
    for key in FDT_HEADER_KEYS:
        value = entry.get(key)
        if type(value) is not int or value < 0:
            errors.append(f"{where}.{key} must be a non-negative integer")
    if entry.get("version") != BOOTIMG.FDT_VERSION:
        errors.append(f"{where}.version must be {BOOTIMG.FDT_VERSION}")
    if entry.get("last_comp_version") != BOOTIMG.FDT_LAST_COMP_VERSION:
        errors.append(
            f"{where}.last_comp_version must be "
            f"{BOOTIMG.FDT_LAST_COMP_VERSION}"
        )
    if isinstance(entry.get("totalsize"), int) and entry["totalsize"] < 40:
        errors.append(f"{where}.totalsize must be >= 40")
    for key in ("size_dt_struct", "size_dt_strings"):
        value = entry.get(key)
        if type(value) is int and value <= 0:
            errors.append(f"{where}.{key} must be > 0")


def _validate_fdt_summary_obj(entry: object, where: str, errors: list[str]) -> None:
    if not isinstance(entry, dict):
        errors.append(f"{where} must be an object")
        return
    if set(entry) != set(FDT_SUMMARY_KEYS):
        errors.append(
            f"{where} must contain exactly " + ", ".join(FDT_SUMMARY_KEYS)
        )
        return
    for key in FDT_SUMMARY_KEYS:
        value = entry.get(key)
        minimum = 0 if key == "root_children" else 1
        if type(value) is not int or value < minimum:
            errors.append(f"{where}.{key} must be >= {minimum}")


def _validate_fdt_provenance_obj(
    entry: object,
    identity: object,
    where: str,
    errors: list[str],
) -> None:
    if not isinstance(entry, dict):
        errors.append(f"{where} must be an object")
        return
    if set(entry) != set(FDT_PROVENANCE_KEYS):
        errors.append(
            f"{where} must contain exactly " + ", ".join(FDT_PROVENANCE_KEYS)
        )
        return
    if entry.get("rule") != DEVICE_FDT.OVERLAY_RULE:
        errors.append(f"{where}.rule must be {DEVICE_FDT.OVERLAY_RULE!r}")

    stock_boot = entry.get("stock_boot")
    base_identity = None
    if not isinstance(stock_boot, dict):
        errors.append(f"{where}.stock_boot must be an object")
    else:
        expected_keys = (
            "size",
            "sha256",
            "boot_header_version",
            "page_size",
            "base_fdt_index",
            "base_fdt_size",
            "base_fdt_sha256",
            "base_fdt_identity",
        )
        if set(stock_boot) != set(expected_keys):
            errors.append(
                f"{where}.stock_boot must contain exactly "
                + ", ".join(expected_keys)
            )
        else:
            for key in ("size", "base_fdt_size"):
                value = stock_boot.get(key)
                if type(value) is not int or value <= 0:
                    errors.append(
                        f"{where}.stock_boot.{key} must be a positive integer"
                    )
            for key in ("sha256", "base_fdt_sha256"):
                value = stock_boot.get(key)
                if not isinstance(value, str) or not SHA256_RE.fullmatch(value):
                    errors.append(
                        f"{where}.stock_boot.{key} must be a 64-char lowercase sha256"
                    )
            if stock_boot.get("boot_header_version") not in (
                BOOTIMG.BOOT_HEADER_V0_VERSION,
                BOOTIMG.BOOT_HEADER_V2_VERSION,
            ):
                errors.append(
                    f"{where}.stock_boot.boot_header_version must be 0 or 2"
                )
            page_size = stock_boot.get("page_size")
            if (
                type(page_size) is not int
                or page_size < BOOTIMG.MIN_PAGE_SIZE
                or page_size > BOOTIMG.MAX_PAGE_SIZE
                or (page_size & (page_size - 1)) != 0
            ):
                errors.append(
                    f"{where}.stock_boot.page_size must be a power of two "
                    "in 2048..65536"
                )
            base_index = stock_boot.get("base_fdt_index")
            if type(base_index) is not int or base_index < 0:
                errors.append(
                    f"{where}.stock_boot.base_fdt_index must be a non-negative integer"
                )
            base_identity = stock_boot.get("base_fdt_identity")
            _validate_fdt_identity_obj(
                base_identity,
                f"{where}.stock_boot.base_fdt_identity",
                errors,
                require_msm=True,
            )

    dtbo = entry.get("dtbo")
    dtbo_count = None
    if not isinstance(dtbo, dict):
        errors.append(f"{where}.dtbo must be an object")
    else:
        expected_keys = (
            "size",
            "sha256",
            "header_size",
            "entry_size",
            "entry_count",
            "total_size",
        )
        if set(dtbo) != set(expected_keys):
            errors.append(
                f"{where}.dtbo must contain exactly " + ", ".join(expected_keys)
            )
        else:
            if not isinstance(dtbo.get("sha256"), str) or not SHA256_RE.fullmatch(
                dtbo.get("sha256", "")
            ):
                errors.append(
                    f"{where}.dtbo.sha256 must be a 64-char lowercase sha256"
                )
            for key in ("size", "header_size", "entry_size", "entry_count", "total_size"):
                value = dtbo.get(key)
                if type(value) is not int or value <= 0:
                    errors.append(
                        f"{where}.dtbo.{key} must be a positive integer"
                    )
            if type(dtbo.get("header_size")) is int and dtbo["header_size"] < 32:
                errors.append(f"{where}.dtbo.header_size must be >= 32")
            if type(dtbo.get("entry_size")) is int and dtbo["entry_size"] < 32:
                errors.append(f"{where}.dtbo.entry_size must be >= 32")
            if type(dtbo.get("entry_count")) is int:
                dtbo_count = dtbo["entry_count"]
                if dtbo_count <= 0:
                    dtbo_count = None
            if (
                type(dtbo.get("size")) is int
                and type(dtbo.get("total_size")) is int
                and dtbo["total_size"] > dtbo["size"]
            ):
                errors.append(f"{where}.dtbo.total_size must be <= size")
            if all(
                type(dtbo.get(key)) is int
                for key in ("header_size", "entry_size", "entry_count", "total_size")
            ) and dtbo["total_size"] < (
                dtbo["header_size"] + dtbo["entry_count"] * dtbo["entry_size"]
            ):
                errors.append(
                    f"{where}.dtbo.total_size must cover the table header and entries"
                )
            if (
                type(stock_boot) is dict
                and type(stock_boot.get("size")) is int
                and type(stock_boot.get("base_fdt_size")) is int
                and stock_boot["base_fdt_size"] >= stock_boot["size"]
            ):
                errors.append(
                    f"{where}.stock_boot.base_fdt_size must be smaller than size"
                )

    overlay = entry.get("overlay")
    overlay_identity = None
    if not isinstance(overlay, dict):
        errors.append(f"{where}.overlay must be an object")
    else:
        expected_keys = (
            "index",
            "size",
            "sha256",
            "id",
            "rev",
            "identity",
        )
        if set(overlay) != set(expected_keys):
            errors.append(
                f"{where}.overlay must contain exactly "
                + ", ".join(expected_keys)
            )
        else:
            index = overlay.get("index")
            if type(index) is not int or index < 0:
                errors.append(
                    f"{where}.overlay.index must be a non-negative integer"
                )
            elif dtbo_count is not None and index >= dtbo_count:
                errors.append(
                    f"{where}.overlay.index must be < dtbo.entry_count"
                )
            size = overlay.get("size")
            if type(size) is not int or size <= 0:
                errors.append(
                    f"{where}.overlay.size must be a positive integer"
                )
            elif (
                isinstance(dtbo, dict)
                and type(dtbo.get("total_size")) is int
                and dtbo["total_size"] > 0
                and size >= dtbo["total_size"]
            ):
                errors.append(
                    f"{where}.overlay.size must be smaller than dtbo.total_size"
                )
            if not isinstance(overlay.get("sha256"), str) or not SHA256_RE.fullmatch(
                overlay.get("sha256", "")
            ):
                errors.append(
                    f"{where}.overlay.sha256 must be a 64-char lowercase sha256"
                )
            for key in ("id", "rev"):
                value = overlay.get(key)
                if not isinstance(value, str) or not re.fullmatch(
                    r"0x[0-9a-f]+", value
                ):
                    errors.append(
                        f"{where}.overlay.{key} must be a lowercase 0x... hex string"
                    )
            overlay_identity = overlay.get("identity")
            _validate_fdt_identity_obj(
                overlay_identity,
                f"{where}.overlay.identity",
                errors,
                require_msm=False,
            )

    if not isinstance(identity, dict):
        return
    if isinstance(base_identity, dict) and isinstance(identity.get("msm_id"), list):
        if base_identity.get("msm_id") != identity.get("msm_id"):
            errors.append(
                f"{where}.stock_boot.base_fdt_identity.msm_id must equal "
                "the generated FDT identity msm_id"
            )
    if isinstance(overlay_identity, dict):
        for key in ("model", "compatible", "board_id"):
            if overlay_identity.get(key) != identity.get(key):
                errors.append(
                    f"{where}.overlay.identity.{key} must equal the "
                    "generated FDT identity"
                )
        overlay_msm = overlay_identity.get("msm_id")
        if isinstance(overlay_msm, list) and overlay_msm:
            if overlay_msm != identity.get("msm_id"):
                errors.append(
                    f"{where}.overlay.identity.msm_id must be empty or "
                    "equal the generated FDT identity msm_id"
                )


def _load_expected_fdt_identity_from_manifest(
    manifest: dict, root: Path | None, errors: list[str]
):
    board = manifest.get("board")
    board_rel = board.get("path") if isinstance(board, dict) else None
    base_root = root if root is not None else _REPO
    if board_rel != "boards/raphael/board.toml":
        errors.append("board.path must be boards/raphael/board.toml")
        return None
    board_path = base_root / board_rel
    if not board_path.is_file():
        errors.append(f"missing board configuration for FDT identity: {board_path}")
        return None
    try:
        board_data = tomllib.loads(board_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        errors.append(f"cannot parse board configuration for FDT identity: {exc}")
        return None
    try:
        return DEVICE_FDT.parse_board_fdt_identity(board_data)
    except DEVICE_FDT.FdtError as exc:
        errors.append(f"board.toml [boot] FDT identity invalid: {exc}")
        return None


def _validate_device_boot_manifest(
    manifest: dict, image_bytes: bytes | None, root: Path | None = None
) -> list[str]:
    errors: list[str] = []
    _validate_params_block(manifest, errors)
    flattened_info = _validate_device_kernel_flattened(
        manifest.get("kernel"), errors
    )
    components = manifest.get("components")
    if not isinstance(components, dict):
        errors.append("components must be an object")
    else:
        if set(components) != set(DEVICE_COMPONENTS):
            errors.append(
                "device components must contain exactly: "
                + ", ".join(DEVICE_COMPONENTS)
            )
        for role in DEVICE_COMPONENTS:
            entry = components.get(role)
            _validate_hash_size(entry, f"components.{role}", errors)
            if isinstance(entry, dict) and set(entry) - {"size", "sha256"}:
                errors.append(f"components.{role} has unknown field(s)")
    bootargs = manifest.get("bootargs")
    if not isinstance(bootargs, list) or not all(
        isinstance(item, str) and item for item in bootargs
    ):
        errors.append("bootargs must be a list of non-empty strings")
        bootargs = []
    _validate_modules_block(manifest, errors)

    device_image = manifest.get("device_image")
    layout = None
    if not isinstance(device_image, dict):
        errors.append("device_image must be an object")
    else:
        if type(device_image.get("size")) is not int or device_image["size"] <= 0:
            errors.append("device_image.size must be a positive integer")
        if not isinstance(device_image.get("sha256"), str) or not SHA256_RE.fullmatch(
            device_image.get("sha256", "")
        ):
            errors.append("device_image.sha256 must be a 64-char lowercase sha256")
        if (
            type(device_image.get("compressed_size")) is not int
            or device_image["compressed_size"] <= 0
        ):
            errors.append("device_image.compressed_size must be a positive integer")
        if not isinstance(
            device_image.get("compressed_sha256"), str
        ) or not SHA256_RE.fullmatch(device_image.get("compressed_sha256", "")):
            errors.append(
                "device_image.compressed_sha256 must be a 64-char lowercase sha256"
            )
        kernel_section = device_image.get("kernel_section")
        kernel_section_size = None
        kernel_section_sha = None
        if not isinstance(kernel_section, dict):
            errors.append("device_image.kernel_section must be an object")
        else:
            if set(kernel_section) != {"size", "sha256"}:
                errors.append(
                    "device_image.kernel_section must contain exactly size, sha256"
                )
            ks_size = kernel_section.get("size")
            if type(ks_size) is not int or ks_size <= 0:
                errors.append(
                    "device_image.kernel_section.size must be a positive integer"
                )
            else:
                kernel_section_size = ks_size
            ks_sha = kernel_section.get("sha256")
            if not isinstance(ks_sha, str) or not SHA256_RE.fullmatch(ks_sha):
                errors.append(
                    "device_image.kernel_section.sha256 must be a 64-char "
                    "lowercase sha256"
                )
            else:
                kernel_section_sha = ks_sha
        fdt = device_image.get("fdt")
        fdt_offset = None
        fdt_size = None
        fdt_sha = None
        if not isinstance(fdt, dict):
            errors.append("device_image.fdt must be an object")
        else:
            source = fdt.get("source")
            if source not in (FDT_SOURCE_EXPLICIT, FDT_SOURCE_STOCK_DTBO):
                errors.append(
                    "device_image.fdt.source must be 'explicit-file' or "
                    "'stock-boot+dtbo-overlay'"
                )
            expected_keys = set(FDT_BASE_KEYS)
            if source == FDT_SOURCE_STOCK_DTBO:
                expected_keys.update({"provenance", "provenance_sha256"})
            if set(fdt) != expected_keys:
                errors.append(
                    "device_image.fdt must contain exactly "
                    + ", ".join(sorted(expected_keys))
                )
            if fdt.get("magic") != f"0x{BOOTIMG.FDT_MAGIC:08x}":
                errors.append(
                    "device_image.fdt.magic must be "
                    f"0x{BOOTIMG.FDT_MAGIC:08x}"
                )
            raw_offset = fdt.get("offset")
            if type(raw_offset) is not int or raw_offset <= 0:
                errors.append(
                    "device_image.fdt.offset must be a positive integer"
                )
            else:
                fdt_offset = raw_offset
                if raw_offset != device_image.get("compressed_size"):
                    errors.append(
                        "device_image.fdt.offset must equal "
                        "device_image.compressed_size"
                    )
            raw_size = fdt.get("size")
            if type(raw_size) is not int or raw_size <= 0:
                errors.append(
                    "device_image.fdt.size must be a positive integer"
                )
            else:
                fdt_size = raw_size
            raw_sha = fdt.get("sha256")
            if not isinstance(raw_sha, str) or not SHA256_RE.fullmatch(raw_sha):
                errors.append(
                    "device_image.fdt.sha256 must be a 64-char lowercase sha256"
                )
            else:
                fdt_sha = raw_sha
            _validate_fdt_identity_obj(
                fdt.get("identity"),
                "device_image.fdt.identity",
                errors,
                require_msm=True,
            )
            _validate_fdt_header_obj(
                fdt.get("header"), "device_image.fdt.header", errors
            )
            _validate_fdt_summary_obj(
                fdt.get("summary"), "device_image.fdt.summary", errors
            )
            if source == FDT_SOURCE_STOCK_DTBO:
                _validate_fdt_provenance_obj(
                    fdt.get("provenance"),
                    fdt.get("identity"),
                    "device_image.fdt.provenance",
                    errors,
                )
                prov_sha = fdt.get("provenance_sha256")
                if not isinstance(prov_sha, str) or not SHA256_RE.fullmatch(prov_sha):
                    errors.append(
                        "device_image.fdt.provenance_sha256 must be a "
                        "64-char lowercase sha256"
                    )
                else:
                    try:
                        canonical_prov = json.dumps(
                            fdt.get("provenance"),
                            ensure_ascii=False,
                            sort_keys=True,
                            separators=(",", ":"),
                        ).encode("utf-8")
                    except (TypeError, ValueError):
                        canonical_prov = b""
                    if _sha256(canonical_prov) != prov_sha:
                        errors.append(
                            "device_image.fdt.provenance_sha256 does not match "
                            "device_image.fdt.provenance"
                        )
            compressed_size = device_image.get("compressed_size")
            if (
                fdt_offset is not None
                and fdt_size is not None
                and type(kernel_section_size) is int
                and fdt_offset + fdt_size != kernel_section_size
            ):
                errors.append(
                    "device_image.fdt.offset + size must equal "
                    "device_image.kernel_section.size"
                )
            if (
                type(compressed_size) is int
                and type(kernel_section_size) is int
                and compressed_size >= kernel_section_size
            ):
                errors.append(
                    "device_image.compressed_size must be smaller than "
                    "kernel_section.size (appended FDT)"
                )
        arm64 = device_image.get("arm64_header")
        text_offset = None
        if not isinstance(arm64, dict):
            errors.append("device_image.arm64_header must be an object")
        else:
            text_offset = _hex_u64(
                arm64.get("text_offset"), "device_image.arm64_header.text_offset", errors
            )
            _hex_u64(arm64.get("flags"), "device_image.arm64_header.flags", errors)
            base_align = _hex_u64(
                arm64.get("base_align"),
                "device_image.arm64_header.base_align",
                errors,
            )
            if base_align is not None and (
                base_align == 0 or (base_align & (base_align - 1))
            ):
                errors.append(
                    "device_image.arm64_header.base_align must be a power of two"
                )
            if arm64.get("magic") != f"0x{DEVICE_LAYOUT.ARM64_IMAGE_MAGIC:08x}":
                errors.append(
                    "device_image.arm64_header.magic must be "
                    f"0x{DEVICE_LAYOUT.ARM64_IMAGE_MAGIC:08x}"
                )
            if arm64.get("image_size") != device_image.get("size"):
                errors.append(
                    "device_image.arm64_header.image_size must equal device_image.size"
                )
        layout = device_image.get("layout")
        if not isinstance(layout, dict):
            errors.append("device_image.layout must be an object")
            layout = None
        else:
            image_load_base = _hex_u64(
                layout.get("image_load_base"),
                "device_image.layout.image_load_base",
                errors,
            )
            layout_image_size = layout.get("image_size")
            if layout_image_size != device_image.get("size"):
                errors.append(
                    "device_image.layout.image_size must equal device_image.size"
                )
            entry_offset = None
            stage1_offset = None
            payload_offset = None
            payload_size = None
            payload_adt_base = None
            adt_offset = None
            adt_base = None
            adt_region_size = None
            adt_region_end = None
            kernel_offset = None
            kernel_base = None
            kernel_region_size = None
            kernel_region_end = None
            kernel_size_value = None
            kernel_entry = None
            handoff_offset = None
            handoff_base = None
            handoff_region_size = None
            handoff_region_end = None
            page_size = manifest.get("image", {}).get("page_size")
            layout_entry_offset = _hex_u64(
                layout.get("entry_offset"),
                "device_image.layout.entry_offset",
                errors,
            )
            layout_stage1_offset = _hex_u64(
                layout.get("stage1_offset"),
                "device_image.layout.stage1_offset",
                errors,
            )
            stage1_entry = _hex_u64(
                layout.get("stage1_entry"),
                "device_image.layout.stage1_entry",
                errors,
            )
            if layout.get("device_header_offset") != hex(
                DEVICE_LAYOUT.DEVICE_HEADER_OFFSET
            ):
                errors.append(
                    "device_image.layout.device_header_offset must be "
                    f"{hex(DEVICE_LAYOUT.DEVICE_HEADER_OFFSET)}"
                )
            static_file_size = layout.get("static_file_size")
            if type(static_file_size) is not int or static_file_size <= 0:
                errors.append(
                    "device_image.layout.static_file_size must be a positive integer"
                )
                static_file_size = None
            static_span_end = _hex_u64(
                layout.get("static_span_end_offset"),
                "device_image.layout.static_span_end_offset",
                errors,
            )
            image_size_placeholder = _hex_u64(
                layout.get("image_size_placeholder"),
                "device_image.layout.image_size_placeholder",
                errors,
            )
            if (
                static_file_size is not None
                and static_file_size < DEVICE_LAYOUT.DEVICE_HEADER_OFFSET
                + DEVICE_LAYOUT.DEVICE_HEADER_SIZE
            ):
                errors.append(
                    "device_image.layout.static_file_size must hold the arm64 "
                    "and device headers"
                )
            if (
                static_file_size is not None
                and static_span_end is not None
                and static_span_end < static_file_size
            ):
                errors.append(
                    "device_image.layout.static_span_end_offset must be >= "
                    "static_file_size"
                )
            if type(page_size) is int and page_size > 0:
                if (
                    static_span_end is not None
                    and image_size_placeholder is not None
                    and image_size_placeholder
                    != DEVICE_LAYOUT.align_up(static_span_end, page_size)
                ):
                    errors.append(
                        "device_image.layout.image_size_placeholder must equal "
                        "page-aligned static_span_end_offset"
                    )
                if (
                    image_load_base is not None
                    and (image_load_base & (page_size - 1)) != 0
                ):
                    errors.append(
                        "device_image.layout.image_load_base must be page aligned"
                    )
            if (
                layout_entry_offset is not None
                and layout_entry_offset
                < DEVICE_LAYOUT.DEVICE_HEADER_OFFSET + DEVICE_LAYOUT.DEVICE_HEADER_SIZE
            ):
                errors.append(
                    "device_image.layout.entry_offset must be after the image headers"
                )
            if (
                layout_stage1_offset is not None
                and static_file_size is not None
                and layout_stage1_offset >= static_file_size
            ):
                errors.append(
                    "device_image.layout.stage1_offset must lie inside static_file_size"
                )
            if (
                image_load_base is not None
                and layout_stage1_offset is not None
                and stage1_entry is not None
                and stage1_entry != image_load_base + layout_stage1_offset
            ):
                errors.append(
                    "device_image.layout.stage1_entry must equal image_load_base + "
                    "stage1_offset"
                )
            config = layout.get("config")
            if not isinstance(config, dict):
                errors.append("device_image.layout.config must be an object")
            elif set(config) != {"darwin_config_sha256"}:
                errors.append(
                    "device_image.layout.config must contain exactly "
                    "darwin_config_sha256 (direct chain has no menu_config)"
                )
            else:
                value = config.get("darwin_config_sha256")
                if not isinstance(value, str) or not SHA256_RE.fullmatch(value):
                    errors.append(
                        "device_image.layout.config.darwin_config_sha256 must be a "
                        "64-char lowercase sha256"
                    )
                elif isinstance(components, dict) and isinstance(
                    components.get("darwin_config"), dict
                ):
                    if components["darwin_config"].get("sha256") != value:
                        errors.append(
                            "components.darwin_config.sha256 must equal "
                            "device_image.layout.config.darwin_config_sha256"
                        )
            if isinstance(components, dict) and isinstance(
                components.get("boot_chain"), dict
            ):
                if components["boot_chain"].get("size") != static_file_size:
                    errors.append(
                        "components.boot_chain.size must equal "
                        "device_image.layout.static_file_size"
                    )

            payload = layout.get("payload")
            payload_next_entry = None
            if not isinstance(payload, dict):
                errors.append("device_image.layout.payload must be an object")
            else:
                payload_offset = _hex_u64(
                    payload.get("offset"),
                    "device_image.layout.payload.offset",
                    errors,
                )
                payload_size = payload.get("size")
                if type(payload_size) is not int or payload_size <= 0:
                    errors.append(
                        "device_image.layout.payload.size must be a positive integer"
                    )
                    payload_size = None
                if not isinstance(payload.get("sha256"), str) or not SHA256_RE.fullmatch(
                    payload.get("sha256", "")
                ):
                    errors.append(
                        "device_image.layout.payload.sha256 must be a 64-char lowercase sha256"
                    )
                payload_next_entry = _hex_u64(
                    payload.get("next_entry"),
                    "device_image.layout.payload.next_entry",
                    errors,
                )
                payload_adt_base = _hex_u64(
                    payload.get("adt_base"),
                    "device_image.layout.payload.adt_base",
                    errors,
                )
                if payload.get("adt_size") != manifest.get("adt", {}).get("size"):
                    errors.append(
                        "device_image.layout.payload.adt_size must equal adt.size"
                    )
                if stage1_entry is not None and payload_next_entry is not None:
                    if payload_next_entry != stage1_entry:
                        errors.append(
                            "device_image.layout.payload.next_entry must equal "
                            "stage1_entry"
                        )
            if (
                payload_offset is not None
                and image_size_placeholder is not None
                and payload_offset != image_size_placeholder
            ):
                errors.append(
                    "device_image.layout.payload.offset must equal "
                    "image_size_placeholder"
                )
            if (
                payload_offset is not None
                and static_span_end is not None
                and payload_offset < static_span_end
            ):
                errors.append(
                    "device_image.layout.payload.offset precedes the static span end"
                )

            adt_layout = layout.get("adt")
            if not isinstance(adt_layout, dict):
                errors.append("device_image.layout.adt must be an object")
            else:
                adt_base = _hex_u64(
                    adt_layout.get("base"), "device_image.layout.adt.base", errors
                )
                adt_offset = _hex_u64(
                    adt_layout.get("offset"), "device_image.layout.adt.offset", errors
                )
                if type(adt_layout.get("size")) is not int or adt_layout["size"] <= 0:
                    errors.append(
                        "device_image.layout.adt.size must be a positive integer"
                    )
                elif adt_layout.get("size") != manifest.get("adt", {}).get("size"):
                    errors.append("device_image.layout.adt.size must equal adt.size")
                if (
                    type(adt_layout.get("region_size")) is int
                    and adt_layout["region_size"] > 0
                ):
                    adt_region_size = adt_layout["region_size"]
                else:
                    errors.append(
                        "device_image.layout.adt.region_size must be a positive integer"
                    )
                adt_region_end = _hex_u64(
                    adt_layout.get("region_end"),
                    "device_image.layout.adt.region_end",
                    errors,
                )
                if adt_layout.get("sha256") != manifest.get("adt", {}).get("sha256"):
                    errors.append(
                        "device_image.layout.adt.sha256 must equal adt.sha256"
                    )
                if adt_base is not None and payload_adt_base is not None and (
                    adt_base != payload_adt_base
                ):
                    errors.append(
                        "device_image.layout.adt.base must equal payload.adt_base"
                    )
                if (
                    adt_base is not None
                    and image_load_base is not None
                    and adt_offset is not None
                    and adt_offset != adt_base - image_load_base
                ):
                    errors.append(
                        "device_image.layout.adt.offset must equal adt.base - "
                        "image_load_base"
                    )
                if (
                    adt_base is not None
                    and adt_region_size is not None
                    and adt_region_end is not None
                    and adt_region_end != adt_base + adt_region_size
                ):
                    errors.append(
                        "device_image.layout.adt.region_end must equal base + region_size"
                    )
                if type(page_size) is int and page_size > 0:
                    if adt_offset is not None and (adt_offset & (page_size - 1)) != 0:
                        errors.append(
                            "device_image.layout.adt.offset must be page aligned"
                        )
            if (
                type(page_size) is int
                and page_size > 0
                and adt_base is not None
                and (adt_base & (page_size - 1)) != 0
            ):
                errors.append("device_image.layout.adt.base must be page aligned")

            kernel_layout = layout.get("kernel")
            if not isinstance(kernel_layout, dict):
                errors.append("device_image.layout.kernel must be an object")
            else:
                kernel_base = _hex_u64(
                    kernel_layout.get("base"),
                    "device_image.layout.kernel.base",
                    errors,
                )
                kernel_offset = _hex_u64(
                    kernel_layout.get("offset"),
                    "device_image.layout.kernel.offset",
                    errors,
                )
                kernel_size_value = kernel_layout.get("size")
                if type(kernel_size_value) is not int or kernel_size_value <= 0:
                    errors.append(
                        "device_image.layout.kernel.size must be a positive integer"
                    )
                    kernel_size_value = None
                elif (
                    flattened_info is not None
                    and kernel_size_value != flattened_info["size"]
                ):
                    errors.append(
                        "device_image.layout.kernel.size must equal "
                        "kernel.flattened.size"
                    )
                if (
                    type(kernel_layout.get("region_size")) is int
                    and kernel_layout["region_size"] > 0
                ):
                    kernel_region_size = kernel_layout["region_size"]
                else:
                    errors.append(
                        "device_image.layout.kernel.region_size must be a positive integer"
                    )
                kernel_region_end = _hex_u64(
                    kernel_layout.get("region_end"),
                    "device_image.layout.kernel.region_end",
                    errors,
                )
                kernel_entry = _hex_u64(
                    kernel_layout.get("entry"),
                    "device_image.layout.kernel.entry",
                    errors,
                )
                entry_offset = _hex_u64(
                    kernel_layout.get("entry_offset"),
                    "device_image.layout.kernel.entry_offset",
                    errors,
                )
                kernel_text_vmaddr = _hex_u64(
                    kernel_layout.get("text_vmaddr"),
                    "device_image.layout.kernel.text_vmaddr",
                    errors,
                )
                if (
                    flattened_info is not None
                    and kernel_layout.get("sha256") != flattened_info["sha256"]
                ):
                    errors.append(
                        "device_image.layout.kernel.sha256 must equal "
                        "kernel.flattened.sha256"
                    )
                if kernel_layout.get("raw_sha256") != manifest.get("kernel", {}).get(
                    "sha256"
                ):
                    errors.append(
                        "device_image.layout.kernel.raw_sha256 must equal kernel.sha256"
                    )
                if kernel_layout.get("raw_size") != manifest.get("kernel", {}).get(
                    "size"
                ):
                    errors.append(
                        "device_image.layout.kernel.raw_size must equal kernel.size"
                    )
                if (
                    flattened_info is not None
                    and kernel_text_vmaddr is not None
                    and kernel_text_vmaddr != flattened_info["text_vmaddr"]
                ):
                    errors.append(
                        "device_image.layout.kernel.text_vmaddr must equal "
                        "kernel.flattened.text_vmaddr"
                    )
                if (
                    flattened_info is not None
                    and entry_offset is not None
                    and entry_offset != flattened_info["entry_offset"]
                ):
                    errors.append(
                        "device_image.layout.kernel.entry_offset must equal "
                        "kernel.flattened.entry_offset"
                    )
                if (
                    kernel_base is not None
                    and image_load_base is not None
                    and kernel_offset is not None
                    and kernel_offset != kernel_base - image_load_base
                ):
                    errors.append(
                        "device_image.layout.kernel.offset must equal kernel.base - "
                        "image_load_base"
                    )
                if (
                    kernel_base is not None
                    and kernel_region_size is not None
                    and kernel_region_end is not None
                    and kernel_region_end != kernel_base + kernel_region_size
                ):
                    errors.append(
                        "device_image.layout.kernel.region_end must equal base + region_size"
                    )
                if (
                    type(page_size) is int
                    and page_size > 0
                    and kernel_region_size is not None
                    and kernel_size_value is not None
                    and kernel_region_size
                    != DEVICE_LAYOUT.align_up(kernel_size_value, page_size)
                ):
                    errors.append(
                        "device_image.layout.kernel.region_size must equal "
                        "page-aligned kernel size"
                    )
                if (
                    kernel_base is not None
                    and kernel_entry is not None
                    and entry_offset is not None
                    and kernel_entry != kernel_base + entry_offset
                ):
                    errors.append(
                        "device_image.layout.kernel.entry must equal base + entry_offset"
                    )
                if (
                    kernel_base is not None
                    and kernel_entry is not None
                    and kernel_size_value is not None
                    and not (
                        kernel_base
                        <= kernel_entry
                        < kernel_base + kernel_size_value
                    )
                ):
                    errors.append(
                        "device_image.layout.kernel.entry must lie inside the flattened kernel"
                    )
                if kernel_entry is not None and (kernel_entry & 3):
                    errors.append(
                        "device_image.layout.kernel.entry must be 4-byte aligned"
                    )
                if (
                    kernel_size_value is not None
                    and entry_offset is not None
                    and entry_offset >= kernel_size_value
                ):
                    errors.append(
                        "device_image.layout.kernel.entry_offset must lie inside "
                        "the flattened kernel"
                    )
                if (
                    type(page_size) is int
                    and page_size > 0
                    and kernel_offset is not None
                    and (kernel_offset & (page_size - 1)) != 0
                ):
                    errors.append(
                        "device_image.layout.kernel.offset must be page aligned"
                    )
                if (
                    type(page_size) is int
                    and page_size > 0
                    and payload_offset is not None
                    and payload_size is not None
                    and kernel_offset is not None
                    and kernel_offset
                    < DEVICE_LAYOUT.align_up(payload_offset + payload_size, page_size)
                ):
                    errors.append(
                        "device_image.layout.kernel.offset must not overlap payload"
                    )
                if (
                    image_load_base is not None
                    and kernel_offset is not None
                    and kernel_text_vmaddr is not None
                    and (
                        (image_load_base + kernel_offset)
                        & (DEVICE_LAYOUT.XNU_BOOTSTRAP_L2_BLOCK_SIZE - 1)
                    )
                    != (
                        kernel_text_vmaddr
                        & (DEVICE_LAYOUT.XNU_BOOTSTRAP_L2_BLOCK_SIZE - 1)
                    )
                ):
                    errors.append(
                        "device_image.layout.kernel base must share the kernel "
                        "text 32 MiB bootstrap block offset"
                    )
                if (
                    type(page_size) is int
                    and page_size > 0
                    and kernel_offset is not None
                    and kernel_region_size is not None
                    and adt_offset is not None
                    and adt_offset
                    != DEVICE_LAYOUT.align_up(
                        kernel_offset + kernel_region_size, page_size
                    )
                ):
                    errors.append(
                        "device_image.layout.adt.offset must follow page-aligned kernel region"
                    )
                if (
                    adt_base is not None
                    and kernel_region_end is not None
                    and adt_base != kernel_region_end
                ):
                    errors.append(
                        "device_image.layout.adt.base must equal kernel region end"
                    )
                if (
                    kernel_region_size is not None
                    and kernel_offset is not None
                    and type(layout_image_size) is int
                    and kernel_offset + kernel_region_size > layout_image_size
                ):
                    errors.append(
                        "device_image.layout.kernel region exceeds image size"
                    )
                if (
                    kernel_size_value is not None
                    and kernel_region_size is not None
                    and kernel_size_value > kernel_region_size
                ):
                    errors.append(
                        "device_image.layout.kernel.size exceeds region_size"
                    )

            handoff_layout = layout.get("handoff")
            if not isinstance(handoff_layout, dict):
                errors.append("device_image.layout.handoff must be an object")
            else:
                handoff_offset = _hex_u64(
                    handoff_layout.get("offset"),
                    "device_image.layout.handoff.offset",
                    errors,
                )
                handoff_base = _hex_u64(
                    handoff_layout.get("base"),
                    "device_image.layout.handoff.base",
                    errors,
                )
                if (
                    type(handoff_layout.get("size")) is int
                    and handoff_layout["size"] > 0
                ):
                    handoff_region_size = handoff_layout["size"]
                else:
                    errors.append(
                        "device_image.layout.handoff.size must be a positive integer"
                    )
                handoff_region_end = _hex_u64(
                    handoff_layout.get("region_end"),
                    "device_image.layout.handoff.region_end",
                    errors,
                )
                if (
                    handoff_region_size is not None
                    and handoff_region_size
                    < DEVICE_LAYOUT.DEVICE_HANDOFF_REGION_SIZE
                ):
                    errors.append(
                        "device_image.layout.handoff.size must be >= "
                        "DEVICE_HANDOFF_REGION_SIZE"
                    )
                if (
                    handoff_base is not None
                    and image_load_base is not None
                    and handoff_offset is not None
                    and handoff_base != image_load_base + handoff_offset
                ):
                    errors.append(
                        "device_image.layout.handoff.base must equal "
                        "image_load_base + offset"
                    )
                if (
                    handoff_base is not None
                    and handoff_region_size is not None
                    and handoff_region_end is not None
                    and handoff_region_end != handoff_base + handoff_region_size
                ):
                    errors.append(
                        "device_image.layout.handoff.region_end must equal base + size"
                    )
                if type(page_size) is int and page_size > 0:
                    if handoff_offset is not None and (
                        handoff_offset & (page_size - 1)
                    ) != 0:
                        errors.append(
                            "device_image.layout.handoff.offset must be page aligned"
                        )
                    if handoff_region_size is not None and (
                        handoff_region_size & (page_size - 1)
                    ) != 0:
                        errors.append(
                            "device_image.layout.handoff.size must be page aligned"
                        )
                    if (
                        adt_offset is not None
                        and adt_region_size is not None
                        and handoff_offset is not None
                        and handoff_offset
                        != DEVICE_LAYOUT.align_up(
                            adt_offset + adt_region_size, page_size
                        )
                    ):
                        errors.append(
                            "device_image.layout.handoff.offset must follow "
                            "page-aligned ADT region"
                        )
                    if (
                        handoff_offset is not None
                        and handoff_region_size is not None
                        and layout_image_size is not None
                        and layout_image_size
                        != handoff_offset + handoff_region_size
                    ):
                        errors.append(
                            "device_image.layout.image_size must equal "
                            "handoff.offset + handoff.size"
                        )
            if (
                adt_base is not None
                and handoff_base is not None
                and handoff_base < adt_base
            ):
                errors.append(
                    "device_image.layout.handoff must follow the ADT region"
                )

            xnu = layout.get("xnu")
            xnu_values: dict[str, int | None] = {}
            if not isinstance(xnu, dict):
                errors.append("device_image.layout.xnu must be an object")
            else:
                for key in (
                    "virt_base",
                    "phys_base",
                    "mem_size",
                    "mem_size_actual",
                    "top_of_kernel_data",
                    "boot_flags",
                    "kernel_text_vmaddr",
                    "bootstrap_kva_start",
                    "bootstrap_phys_start",
                    "bootstrap_phys_end",
                    "end_kern_phys",
                    "end_kern_kva",
                    "device_tree_phys",
                    "device_tree_kva",
                    "boot_args_phys",
                    "boot_args_kva",
                    "boot_args_region_end",
                ):
                    xnu_values[key] = _hex_u64(
                        xnu.get(key), f"device_image.layout.xnu.{key}", errors
                    )
                if xnu.get("device_tree_length") != manifest.get("adt", {}).get(
                    "size"
                ):
                    errors.append(
                        "device_image.layout.xnu.device_tree_length must equal adt.size"
                    )
                for key in ("virt_base", "phys_base", "mem_size"):
                    if xnu_values[key] is not None and xnu_values[key] == 0:
                        errors.append(
                            f"device_image.layout.xnu.{key} must be > 0"
                        )
                if (
                    xnu_values["mem_size_actual"] is not None
                    and xnu_values["mem_size_actual"] != 0
                    and xnu_values["mem_size"] is not None
                    and xnu_values["mem_size_actual"] < xnu_values["mem_size"]
                ):
                    errors.append(
                        "device_image.layout.xnu.mem_size_actual must be 0 or >= mem_size"
                    )
                if (
                    xnu_values["phys_base"] is not None
                    and xnu_values["mem_size"] is not None
                    and xnu_values["phys_base"] + xnu_values["mem_size"]
                    > 0xFFFFFFFFFFFFFFFF
                ):
                    errors.append(
                        "device_image.layout.xnu phys_base + mem_size overflows 64 bits"
                    )
                if (
                    xnu_values["virt_base"] is not None
                    and xnu_values["mem_size"] is not None
                    and xnu_values["virt_base"] + xnu_values["mem_size"]
                    > 0xFFFFFFFFFFFFFFFF
                ):
                    errors.append(
                        "device_image.layout.xnu virt_base + mem_size overflows 64 bits"
                    )
                if (
                    xnu_values["top_of_kernel_data"] is not None
                    and (
                        xnu_values["top_of_kernel_data"]
                        & (DEVICE_LAYOUT.XNU_ARM64_PAGE_SIZE - 1)
                    ) != 0
                ):
                    errors.append(
                        "device_image.layout.xnu.top_of_kernel_data must be "
                        "16 KiB page aligned (0x4000)"
                    )
                if (
                    xnu_values["phys_base"] is not None
                    and xnu_values["mem_size"] is not None
                    and xnu_values["top_of_kernel_data"] is not None
                    and not (
                        xnu_values["phys_base"]
                        <= xnu_values["top_of_kernel_data"]
                        <= xnu_values["phys_base"] + xnu_values["mem_size"]
                    )
                ):
                    errors.append(
                        "device_image.layout.xnu.top_of_kernel_data out of physical window"
                    )
                if (
                    kernel_region_end is not None
                    and xnu_values["top_of_kernel_data"] is not None
                    and xnu_values["top_of_kernel_data"] < kernel_region_end
                ):
                    errors.append(
                        "device_image.layout.xnu.top_of_kernel_data must be >= kernel region end"
                    )
                if (
                    image_load_base is not None
                    and type(layout_image_size) is int
                    and xnu_values["top_of_kernel_data"] is not None
                    and image_load_base + layout_image_size
                    > xnu_values["top_of_kernel_data"]
                ):
                    errors.append(
                        "device_image.layout image exceeds xnu.top_of_kernel_data"
                    )
                if (
                    adt_region_end is not None
                    and xnu_values["top_of_kernel_data"] is not None
                    and adt_region_end > xnu_values["top_of_kernel_data"]
                ):
                    errors.append(
                        "device_image.layout ADT region exceeds xnu.top_of_kernel_data"
                    )
                if (
                    handoff_region_end is not None
                    and xnu_values["top_of_kernel_data"] is not None
                    and handoff_region_end > xnu_values["top_of_kernel_data"]
                ):
                    errors.append(
                        "device_image.layout handoff region exceeds xnu.top_of_kernel_data"
                    )
                if (
                    kernel_entry is not None
                    and xnu_values["top_of_kernel_data"] is not None
                    and kernel_entry >= xnu_values["top_of_kernel_data"]
                ):
                    errors.append(
                        "device_image.layout.xnu.top_of_kernel_data must be above kernel entry"
                    )
                if (
                    adt_base is not None
                    and xnu_values["phys_base"] is not None
                    and adt_base < xnu_values["phys_base"]
                ):
                    errors.append("device_image.layout.adt.base is below xnu.phys_base")
                if (
                    flattened_info is not None
                    and xnu_values["kernel_text_vmaddr"] is not None
                    and xnu_values["kernel_text_vmaddr"]
                    != flattened_info["text_vmaddr"]
                ):
                    errors.append(
                        "device_image.layout.xnu.kernel_text_vmaddr must equal "
                        "kernel.flattened.text_vmaddr"
                    )
                if (
                    xnu_values["virt_base"] is not None
                    and xnu_values["phys_base"] is not None
                    and kernel_base is not None
                    and xnu_values["kernel_text_vmaddr"] is not None
                ):
                    if kernel_base < xnu_values["phys_base"]:
                        errors.append(
                            "device_image.layout.kernel.base is below xnu.phys_base"
                        )
                    else:
                        expected_text = xnu_values["virt_base"] + (
                            kernel_base - xnu_values["phys_base"]
                        )
                        if expected_text != xnu_values["kernel_text_vmaddr"]:
                            errors.append(
                                "device_image.layout.xnu virtBase + (kernel_base - "
                                "phys_base) must equal kernel_text_vmaddr "
                                "(start.s bootstrap KVA base)"
                            )
                derived_checks = (
                    ("bootstrap_kva_start", xnu_values["kernel_text_vmaddr"]),
                    ("bootstrap_phys_start", kernel_base),
                    ("bootstrap_phys_end",
                     (xnu_values["phys_base"] + xnu_values["mem_size"])
                     if xnu_values["phys_base"] is not None
                     and xnu_values["mem_size"] is not None
                     else None),
                    ("end_kern_phys", kernel_region_end),
                    ("device_tree_phys", adt_base),
                    ("boot_args_phys", handoff_base),
                    ("boot_args_region_end", handoff_region_end),
                )
                for derived_key, expected in derived_checks:
                    derived_value = xnu_values[derived_key]
                    if (
                        derived_value is not None
                        and expected is not None
                        and derived_value != expected
                    ):
                        errors.append(
                            f"device_image.layout.xnu.{derived_key} does not match "
                            "the device layout"
                        )
                if (
                    xnu_values["kernel_text_vmaddr"] is not None
                    and xnu_values["end_kern_kva"] is not None
                    and kernel_region_size is not None
                    and xnu_values["end_kern_kva"]
                    != xnu_values["kernel_text_vmaddr"] + kernel_region_size
                ):
                    errors.append(
                        "device_image.layout.xnu.end_kern_kva must equal "
                        "kernel_text_vmaddr + kernel region size"
                    )
                if (
                    xnu_values["virt_base"] is not None
                    and xnu_values["phys_base"] is not None
                    and adt_base is not None
                    and xnu_values["device_tree_kva"] is not None
                    and xnu_values["device_tree_kva"]
                    != xnu_values["virt_base"] + (adt_base - xnu_values["phys_base"])
                ):
                    errors.append(
                        "device_image.layout.xnu.device_tree_kva must equal "
                        "virt_base + (adt_base - phys_base)"
                    )
                if (
                    xnu_values["virt_base"] is not None
                    and xnu_values["phys_base"] is not None
                    and handoff_base is not None
                    and xnu_values["boot_args_kva"] is not None
                    and xnu_values["boot_args_kva"]
                    != xnu_values["virt_base"]
                    + (handoff_base - xnu_values["phys_base"])
                ):
                    errors.append(
                        "device_image.layout.xnu.boot_args_kva must equal "
                        "virt_base + (boot_args_phys - phys_base)"
                    )
                if (
                    kernel_region_end is not None
                    and adt_base is not None
                    and adt_base < kernel_region_end
                ):
                    errors.append(
                        "device_image.layout ADT must be placed after kernel_end"
                    )
                if (
                    kernel_region_end is not None
                    and handoff_base is not None
                    and handoff_base < kernel_region_end
                ):
                    errors.append(
                        "device_image.layout boot_args storage must be placed "
                        "after kernel_end"
                    )
                if (
                    xnu_values["device_tree_kva"] is not None
                    and xnu_values["end_kern_kva"] is not None
                    and xnu_values["device_tree_kva"] < xnu_values["end_kern_kva"]
                ):
                    errors.append(
                        "device_image.layout deviceTreeP KVA is below end_kern KVA"
                    )
                if (
                    xnu_values["boot_args_kva"] is not None
                    and xnu_values["end_kern_kva"] is not None
                    and xnu_values["boot_args_kva"] < xnu_values["end_kern_kva"]
                ):
                    errors.append(
                        "device_image.layout boot_args KVA is below end_kern KVA"
                    )
                if (
                    xnu_values["boot_args_kva"] is not None
                    and xnu_values["virt_base"] is not None
                    and xnu_values["mem_size"] is not None
                    and handoff_region_size is not None
                    and xnu_values["boot_args_kva"] + handoff_region_size
                    > xnu_values["virt_base"] + xnu_values["mem_size"]
                ):
                    errors.append(
                        "device_image.layout boot_args KVA exceeds the XNU memory window"
                    )

            memory_map = layout.get("memory_map")
            if not isinstance(memory_map, list) or not memory_map:
                errors.append("device_image.layout.memory_map must be a non-empty list")
            else:
                regions: list[tuple[int, int, int]] = []
                for index, region in enumerate(memory_map):
                    where = f"device_image.layout.memory_map[{index}]"
                    if not isinstance(region, dict):
                        errors.append(f"{where} must be an object")
                        continue
                    base = _hex_u64(region.get("base"), f"{where}.base", errors)
                    size = _hex_u64(region.get("size"), f"{where}.size", errors)
                    kind = region.get("kind")
                    if type(kind) is not int or not 0 <= kind <= 4:
                        errors.append(f"{where}.kind must be in 0..4")
                        continue
                    if base is None or size is None or size == 0:
                        if size == 0:
                            errors.append(f"{where}.size must be > 0")
                        continue
                    regions.append((base, size, kind))
                if len(regions) != len(memory_map):
                    pass
                else:
                    previous_end = 0
                    page_size = manifest.get("image", {}).get("page_size")
                    for index, (base, size, kind) in enumerate(regions):
                        if index > 0 and base < previous_end:
                            errors.append(
                                f"device_image.layout.memory_map[{index}] overlaps"
                            )
                        previous_end = base + size
                        if (
                            type(page_size) is int
                            and page_size > 0
                            and ((base & (page_size - 1)) or (size & (page_size - 1)))
                        ):
                            errors.append(
                                f"device_image.layout.memory_map[{index}] must be page aligned"
                            )
                    if adt_base is not None and adt_region_end is not None:
                        if not any(
                            kind == 4 and base <= adt_base and adt_region_end <= base + size
                            for base, size, kind in regions
                        ):
                            errors.append(
                                "device_image.layout.memory_map missing ADT region for ADT"
                            )
                    if (
                        kernel_base is not None
                        and kernel_region_end is not None
                        and kernel_entry is not None
                    ):
                        if not any(
                            kind == 3
                            and base <= kernel_base
                            and kernel_region_end <= base + size
                            and base <= kernel_entry < base + size
                            for base, size, kind in regions
                        ):
                            errors.append(
                                "device_image.layout.memory_map missing KERNEL region"
                            )
                    if (
                        handoff_base is not None
                        and handoff_region_end is not None
                        and not any(
                            kind == 1
                            and base <= handoff_base
                            and handoff_region_end <= base + size
                            for base, size, kind in regions
                        )
                    ):
                        errors.append(
                            "device_image.layout.memory_map missing RESERVED "
                            "boot_args handoff region"
                        )
                    if (
                        image_load_base is not None
                        and stage1_entry is not None
                        and not any(
                            kind in (1, 2)
                            and base <= image_load_base
                            and base <= stage1_entry < base + size
                            for base, size, kind in regions
                        )
                    ):
                        errors.append(
                            "device_image.layout.memory_map missing BOOTLOADER region for stage1"
                        )
                    if (
                        image_load_base is not None
                        and payload_offset is not None
                        and payload_size is not None
                        and not any(
                            kind in (1, 2)
                            and base <= image_load_base + payload_offset
                            and image_load_base + payload_offset + payload_size
                            <= base + size
                            for base, size, kind in regions
                        )
                    ):
                        errors.append(
                            "device_image.layout.memory_map missing region for payload"
                        )
                    if (
                        image_load_base is not None
                        and type(layout.get("image_size")) is int
                        and xnu_values.get("phys_base") is not None
                        and xnu_values.get("mem_size") is not None
                    ):
                        if image_load_base < xnu_values["phys_base"]:
                            errors.append(
                                "device_image.layout.image_load_base is below xnu.phys_base"
                            )
                        if (
                            image_load_base + layout["image_size"]
                            > xnu_values["phys_base"] + xnu_values["mem_size"]
                        ):
                            errors.append(
                                "device_image.layout image exceeds XNU physical window"
                            )
                    if (
                        image_load_base is not None
                        and text_offset is not None
                        and isinstance(arm64, dict)
                    ):
                        base_align = _hex_u64(
                            arm64.get("base_align"),
                            "device_image.arm64_header.base_align",
                            [],
                        )
                        if base_align and (
                            (image_load_base - text_offset) < 0
                            or (image_load_base - text_offset) % base_align
                        ):
                            errors.append(
                                "device_image.layout.image_load_base - text_offset "
                                "must be aligned to base_align"
                            )
                    all_layout_values = (
                        image_load_base,
                        layout_image_size,
                        adt_base,
                        adt_region_size,
                        kernel_base,
                        kernel_region_size,
                        handoff_base,
                        handoff_region_size,
                        handoff_region_end,
                        xnu_values["phys_base"],
                        xnu_values["mem_size"],
                    )
                    if all(
                        isinstance(value, int) for value in all_layout_values
                    ):
                        expected_regions: list[tuple[int, int, int]] = []
                        phys_base = xnu_values["phys_base"]
                        phys_end = phys_base + xnu_values["mem_size"]
                        image_base = image_load_base
                        image_end = image_base + layout_image_size
                        assert adt_base is not None
                        assert adt_region_size is not None
                        assert kernel_base is not None
                        assert kernel_region_size is not None
                        assert handoff_region_size is not None
                        assert handoff_region_end is not None
                        assert image_base is not None
                        assert layout_image_size is not None
                        if image_base > phys_base:
                            expected_regions.append(
                                (phys_base, image_base - phys_base, 0)
                            )
                        expected_regions.append(
                            (image_base, kernel_base - image_base, 2)
                        )
                        expected_regions.append(
                            (kernel_base, kernel_region_size, 3)
                        )
                        expected_regions.append(
                            (adt_base, adt_region_size, 4)
                        )
                        expected_regions.append(
                            (handoff_base, handoff_region_size, 1)
                        )
                        if phys_end > handoff_region_end:
                            expected_regions.append(
                                (
                                    handoff_region_end,
                                    phys_end - handoff_region_end,
                                    0,
                                )
                            )
                        if regions != expected_regions:
                            errors.append(
                                "device_image.layout.memory_map does not match "
                                "the deterministic layout regions"
                            )
                        if image_end != handoff_region_end:
                            errors.append(
                                "device_image.layout image end does not equal "
                                "handoff region end"
                            )

    image = manifest.get("image")
    if not isinstance(image, dict):
        errors.append("image must be an object")
    else:
        file_name = image.get("file")
        if not isinstance(file_name, str) or not IMAGE_NAME_RE.fullmatch(file_name):
            errors.append("image.file must be a safe .img filename")
        if not isinstance(image.get("sha256"), str) or not SHA256_RE.fullmatch(
            image.get("sha256", "")
        ):
            errors.append("image.sha256 must be a 64-char lowercase sha256")
        if type(image.get("size")) is not int or image["size"] <= 0:
            errors.append("image.size must be a positive integer")
        if image.get("boot_header_version") != 0:
            errors.append("image.boot_header_version must be 0 for device target")
        page_size = image.get("page_size")
        if type(page_size) is not int or page_size <= 0 or (page_size & (page_size - 1)):
            errors.append("image.page_size must be a positive power of two")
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
        addresses = image.get("addresses")
        parsed_addresses: dict[str, int | None] = {}
        if not isinstance(addresses, dict):
            errors.append("image.addresses must be an object")
        else:
            if set(addresses) != {"kernel", "ramdisk", "second", "tags"}:
                errors.append(
                    "image.addresses must contain exactly kernel, ramdisk, second, tags"
                )
            for key in ("kernel", "ramdisk", "second", "tags"):
                parsed_addresses[key] = _hex_u64(
                    addresses.get(key), f"image.addresses.{key}", errors
                )
        sections = image.get("sections")
        if not isinstance(sections, dict):
            errors.append("image.sections must be an object")
        else:
            if set(sections) != {"kernel", "ramdisk"}:
                errors.append("image.sections must contain exactly kernel, ramdisk")
            for name in ("kernel", "ramdisk"):
                section = sections.get(name)
                _validate_hash_size(section, f"image.sections.{name}", errors)
                if isinstance(section, dict) and type(section.get("offset")) is not int:
                    errors.append(f"image.sections.{name}.offset must be an integer")
            if (
                isinstance(sections.get("kernel"), dict)
                and isinstance(device_image, dict)
                and sections["kernel"].get("size") != kernel_section_size
            ):
                errors.append(
                    "image.sections.kernel.size must equal "
                    "device_image.kernel_section.size"
                )
            if (
                isinstance(sections.get("kernel"), dict)
                and isinstance(device_image, dict)
                and sections["kernel"].get("sha256") != kernel_section_sha
            ):
                errors.append(
                    "image.sections.kernel.sha256 must equal "
                    "device_image.kernel_section.sha256"
                )

    if errors or image_bytes is None:
        return errors
    if not isinstance(image, dict) or not isinstance(device_image, dict) or not isinstance(layout, dict):
        return errors
    try:
        parsed = BOOTIMG.validate_boot_image(image_bytes)
    except BOOTIMG.BootPackError as exc:
        errors.append(f"boot image validation failed: {exc}")
        return errors
    if parsed.header_version != 0:
        errors.append("device image must use Android boot header v0")
    if len(image_bytes) != image.get("size"):
        errors.append("image.size does not match boot image bytes")
    if _sha256(image_bytes) != image.get("sha256"):
        errors.append("image.sha256 does not match boot image bytes")
    if parsed.id.hex() != image.get("boot_id_sha1"):
        errors.append("image.boot_id_sha1 does not match boot image id")
    if parsed.page_size != image.get("page_size"):
        errors.append("image page size mismatch")
    expected_addresses = {
        "kernel": parsed.kernel_addr,
        "ramdisk": parsed.ramdisk_addr,
        "second": parsed.second_addr,
        "tags": parsed.tags_addr,
    }
    for key, value in expected_addresses.items():
        described = (image.get("addresses") or {}).get(key)
        if described != hex(value):
            errors.append(f"image.addresses.{key} does not match boot header")
    if parsed.cmdline != image.get("cmdline") or parsed.extra_cmdline != "":
        errors.append("image cmdline does not match manifest")
    parsed_summary = parsed.summary()
    for section_name in ("kernel", "ramdisk"):
        described_offset = (image.get("sections") or {}).get(section_name, {}).get(
            "offset"
        )
        if described_offset != parsed_summary["sections"][section_name]["offset"]:
            errors.append(
                f"image.sections.{section_name}.offset does not match boot header"
            )
    if parsed.second or parsed.recovery_dtbo or parsed.dtb:
        errors.append("device v0 boot image must not carry second/dtbo/dtb sections")
    if len(parsed.ramdisk) != (image.get("sections", {}).get("ramdisk", {}).get("size")):
        errors.append("ramdisk section does not match manifest size")
    if _sha256(parsed.ramdisk) != (
        image.get("sections", {}).get("ramdisk", {}).get("sha256")
    ):
        errors.append("ramdisk section does not match manifest hash")
    if parsed.ramdisk != DEVICE_RAMDISK:
        errors.append("device ramdisk marker does not match expected deterministic bytes")
    if _sha256(parsed.kernel) != kernel_section_sha:
        errors.append(
            "device_image.kernel_section.sha256 does not match kernel section"
        )
    if len(parsed.kernel) != kernel_section_size:
        errors.append(
            "device_image.kernel_section.size does not match kernel section"
        )
    try:
        gzip_stream, appended_fdt = BOOTIMG.split_gzip_stream(parsed.kernel)
    except BOOTIMG.BootPackError as exc:
        errors.append(f"device kernel section gzip stream is invalid: {exc}")
        return errors
    if not appended_fdt:
        errors.append("device kernel section has no appended FDT")
        return errors
    if len(gzip_stream) != device_image.get("compressed_size"):
        errors.append(
            "device_image.compressed_size does not match gzip stream length"
        )
    if _sha256(gzip_stream) != device_image.get("compressed_sha256"):
        errors.append(
            "device_image.compressed_sha256 does not match gzip stream"
        )
    if fdt_offset is not None and len(gzip_stream) != fdt_offset:
        errors.append("appended FDT offset does not equal gzip stream end")
    if fdt_size is not None and len(appended_fdt) != fdt_size:
        errors.append("appended FDT size does not match device_image.fdt.size")
    if fdt_sha is not None and _sha256(appended_fdt) != fdt_sha:
        errors.append(
            "appended FDT sha256 does not match device_image.fdt.sha256"
        )
    try:
        actual_fdt_desc = DEVICE_FDT.describe_fdt_data(appended_fdt)
    except DEVICE_FDT.FdtError as exc:
        errors.append(f"appended FDT is invalid: {exc}")
        return errors
    if actual_fdt_desc["identity"] != fdt.get("identity"):
        errors.append(
            "appended FDT identity does not match device_image.fdt.identity"
        )
    if actual_fdt_desc["header"] != fdt.get("header"):
        errors.append(
            "appended FDT header does not match device_image.fdt.header"
        )
    if actual_fdt_desc["summary"] != fdt.get("summary"):
        errors.append(
            "appended FDT summary does not match device_image.fdt.summary"
        )
    expected_identity = _load_expected_fdt_identity_from_manifest(
        manifest, root, errors
    )
    if expected_identity is not None:
        expected_identity_manifest = expected_identity.as_manifest(
            require_msm=True
        )
        if actual_fdt_desc["identity"] != expected_identity_manifest:
            errors.append(
                "appended FDT identity does not match board.toml [boot] "
                "FDT identity"
            )
        if fdt.get("identity") != expected_identity_manifest:
            errors.append(
                "device_image.fdt.identity does not match board.toml [boot] "
                "FDT identity"
            )
    try:
        flat = DEVICE_LAYOUT.deterministic_gunzip(gzip_stream)
    except DEVICE_LAYOUT.DeviceLayoutError as exc:
        errors.append(f"device kernel section is not a valid deterministic gzip: {exc}")
        return errors
    if len(flat) != device_image.get("size"):
        errors.append("device_image.size does not match uncompressed flat image")
    if _sha256(flat) != device_image.get("sha256"):
        errors.append("device_image.sha256 does not match uncompressed flat image")
    if DEVICE_LAYOUT.deterministic_gzip(flat) != gzip_stream:
        errors.append(
            "device kernel section is not a canonical deterministic gzip stream"
        )
    try:
        arm64_parsed = DEVICE_LAYOUT.parse_arm64_header(flat)
        target_offset = DEVICE_LAYOUT.branch_target_offset(arm64_parsed.code0)
        header_parsed = DEVICE_LAYOUT.parse_device_header(
            flat[DEVICE_LAYOUT.DEVICE_HEADER_OFFSET:
                 DEVICE_LAYOUT.DEVICE_HEADER_OFFSET + DEVICE_LAYOUT.DEVICE_HEADER_SIZE]
        )
    except (DEVICE_LAYOUT.DeviceLayoutError, IndexError) as exc:
        errors.append(f"device flat image header parse failed: {exc}")
        return errors
    arm64 = device_image.get("arm64_header", {})
    if arm64_parsed.text_offset != int(arm64.get("text_offset", "0x0"), 16):
        errors.append("arm64 header text_offset mismatch")
    if arm64_parsed.flags != int(arm64.get("flags", "0x0"), 16):
        errors.append("arm64 header flags mismatch")
    if arm64_parsed.image_size != device_image.get("size"):
        errors.append("arm64 header image_size mismatch")
    if target_offset != int(layout.get("entry_offset", "0x0"), 16):
        errors.append("arm64 header code0 branch does not target entry_offset")

    def lhex(key: str, where: str) -> int | None:
        return _hex_u64(layout.get(key), where, [])

    payload = layout["payload"]
    adt_layout = layout["adt"]
    kernel_layout = layout["kernel"]
    handoff_layout = layout["handoff"]
    xnu_layout = layout["xnu"]
    if header_parsed.image_load_base != lhex(
        "image_load_base", "layout.image_load_base"
    ):
        errors.append("device header image_load_base mismatch")
    if header_parsed.image_size != device_image.get("size"):
        errors.append("device header image_size mismatch")
    if f"0x{header_parsed.payload_offset:x}" != payload.get("offset"):
        errors.append("device header payload_offset mismatch")
    if header_parsed.payload_size != payload.get("size"):
        errors.append("device header payload_size mismatch")
    if f"0x{header_parsed.kernel_entry:x}" != kernel_layout.get("entry"):
        errors.append("device header kernel_entry mismatch")
    for key, field in (
        ("virt_base", "xnu_virt_base"),
        ("phys_base", "xnu_phys_base"),
        ("mem_size", "xnu_mem_size"),
        ("mem_size_actual", "xnu_mem_size_actual"),
        ("top_of_kernel_data", "xnu_top_of_kernel_data"),
        ("boot_flags", "xnu_boot_flags"),
    ):
        if f"0x{getattr(header_parsed, field):x}" != xnu_layout.get(key):
            errors.append(f"device header {field} mismatch")
    if f"0x{header_parsed.kernel_base:x}" != kernel_layout.get("base"):
        errors.append("device header kernel_base mismatch")
    if header_parsed.kernel_region_size != kernel_layout.get("region_size"):
        errors.append("device header kernel_region_size mismatch")
    if (
        f"0x{header_parsed.kernel_text_vmaddr:x}"
        != kernel_layout.get("text_vmaddr")
    ):
        errors.append("device header kernel_text_vmaddr mismatch")
    if f"0x{header_parsed.xnu_handoff_offset:x}" != handoff_layout.get("offset"):
        errors.append("device header xnu_handoff_offset mismatch")
    if header_parsed.xnu_handoff_size != handoff_layout.get("size"):
        errors.append("device header xnu_handoff_size mismatch")
    try:
        payload_offset = int(payload["offset"], 16)
        payload_size = payload["size"]
        payload_bytes = flat[payload_offset:payload_offset + payload_size]
    except (KeyError, TypeError, ValueError):
        payload_bytes = b""
    if len(payload_bytes) != payload.get("size") or _sha256(payload_bytes) != payload.get("sha256"):
        errors.append("embedded stage0 payload slice/hash mismatch")
    else:
        try:
            parsed_payload = STAGE0_PAYLOAD.parse_payload(payload_bytes)
        except STAGE0_PAYLOAD.PayloadError as exc:
            errors.append(f"embedded stage0 payload is invalid: {exc}")
        else:
            if parsed_payload.request_kind != STAGE0_PAYLOAD.REQUEST_PROFILE:
                errors.append("embedded stage0 payload must carry a PROFILE request")
            elif parsed_payload.request_profile != manifest.get("profile"):
                errors.append("embedded stage0 payload profile mismatch")
            if parsed_payload.adt_size != manifest.get("adt", {}).get("size"):
                errors.append("embedded stage0 payload adt_size mismatch")
            if f"0x{parsed_payload.next_entry:x}" != layout.get("stage1_entry"):
                errors.append("embedded stage0 payload next_entry mismatch")
            if f"0x{parsed_payload.adt_base:x}" != adt_layout.get("base"):
                errors.append("embedded stage0 payload adt_base mismatch")
            expected_regions = [
                (
                    int(region.get("base", "0x0"), 16),
                    int(region.get("size", "0x0"), 16),
                    region.get("kind"),
                )
                for region in layout.get("memory_map", [])
                if isinstance(region, dict)
            ]
            actual_regions = [
                (region.base, region.size, region.kind)
                for region in parsed_payload.regions
            ]
            if actual_regions != expected_regions:
                errors.append("embedded stage0 payload regions do not match memory_map")

    # Verify embedded ADT/kernel slices and reconstruct original chain hash.
    try:
        adt_offset_value = int(adt_layout["offset"], 16)
        adt_size = adt_layout["size"]
        adt_slice = flat[adt_offset_value:adt_offset_value + adt_size]
        if len(adt_slice) != adt_size or _sha256(adt_slice) != manifest.get("adt", {}).get("sha256"):
            errors.append("embedded ADT slice/hash mismatch")
        kernel_offset_value = int(kernel_layout["offset"], 16)
        kernel_flat_size = int(
            manifest.get("kernel", {}).get("flattened", {}).get("size", -1)
        )
        kernel_flat_sha = manifest.get("kernel", {}).get("flattened", {}).get("sha256")
        kernel_slice = flat[
            kernel_offset_value:kernel_offset_value + kernel_flat_size
        ]
        if (
            kernel_flat_size <= 0
            or len(kernel_slice) != kernel_flat_size
            or _sha256(kernel_slice) != kernel_flat_sha
            or _sha256(kernel_slice) != kernel_layout.get("sha256")
        ):
            errors.append("embedded flattened kernel slice/hash mismatch")
    except (KeyError, TypeError, ValueError, IndexError):
        errors.append("device layout slice bounds are invalid")

    try:
        static_file_size = layout["static_file_size"]
        placeholder = int(layout["image_size_placeholder"], 16)
        if type(static_file_size) is int and 0 < static_file_size <= len(flat):
            reconstructed = bytearray(flat[:static_file_size])
            if len(reconstructed) >= 0x40 + DEVICE_LAYOUT.DEVICE_HEADER_SIZE:
                struct.pack_into("<Q", reconstructed, 16, placeholder)
                reconstructed[
                    DEVICE_LAYOUT.DEVICE_HEADER_OFFSET:
                    DEVICE_LAYOUT.DEVICE_HEADER_OFFSET + DEVICE_LAYOUT.DEVICE_HEADER_SIZE
                ] = b"\0" * DEVICE_LAYOUT.DEVICE_HEADER_SIZE
                if _sha256(reconstructed) != (components or {}).get("boot_chain", {}).get("sha256"):
                    errors.append("components.boot_chain.sha256 does not match reconstructed chain")
            else:
                errors.append("device image is too small to hold the chain header")
    except (KeyError, TypeError, ValueError, struct.error):
        errors.append("device chain reconstruction fields are invalid")
    return errors


def validate_boot_manifest(
    manifest: object, image_bytes: bytes | None = None, root: Path | None = None
) -> list[str]:
    """Validate boot-manifest.json fields and (when given) cross-check the image."""
    errors: list[str] = []
    if not isinstance(manifest, dict):
        return ["boot manifest must be a JSON object"]
    target = manifest.get("target")
    if target == DEVICE_TARGET:
        return _validate_device_boot_manifest(manifest, image_bytes, root=root)
    if target not in (None, HOST_TARGET):
        return [f"unknown boot manifest target: {target!r}"]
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


def _device_int_arg(value: object, flag: str, *, required: bool) -> int | None:
    if value is None:
        if required:
            raise BootBuildError(f"device target requires {flag}")
        return None
    if type(value) is int:
        number = value
    elif isinstance(value, str):
        try:
            number = int(value, 0)
        except ValueError as exc:
            raise BootBuildError(f"invalid integer for {flag}: {value!r}") from exc
    else:
        raise BootBuildError(f"{flag} must be an integer")
    if number < 0 or number > 0xFFFFFFFFFFFFFFFF:
        raise BootBuildError(f"{flag} must fit in an unsigned 64-bit integer")
    return number


def _read_json_input(root: Path, value: str | None, role: str) -> dict:
    path, raw = _read_input(root, value, role)
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise BootBuildError(f"invalid JSON input {role} {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise BootBuildError(f"input {role} must be a JSON object")
    return data


def _build_device_boot(
    root: Path,
    profile: str,
    *,
    kernel: str | None = None,
    adt: str | None = None,
    boot_chain: str | None = None,
    boot_chain_meta: str | None = None,
    fdt: str | None = None,
    stock_boot: str | None = None,
    dtbo: str | None = None,
    image_base: object = None,
    xnu_virt_base: object = None,
    xnu_top_of_kernel_data: object = None,
    xnu_entry_offset: object = None,
    xnu_mem_size: object = None,
    xnu_mem_size_actual: object = None,
    xnu_boot_flags: object = None,
    output: Path | str | None = None,
    git_commit: str | None = None,
) -> BootBuildResult:
    version = _load_version(root)
    commit = _resolve_commit(root, git_commit)
    board = _load_board(root)

    out_value = (
        output if output is not None else root / "artifacts" / "boot-device" / profile
    )
    out_dir = Path(out_value)
    if not out_dir.is_absolute():
        out_dir = root / out_dir
    out_dir = out_dir.resolve()
    _check_output_path(root, out_dir)

    try:
        facts = DEVICE_LAYOUT.parse_board_boot_facts(board.data)
    except DEVICE_LAYOUT.DeviceLayoutError as exc:
        raise BootBuildError(f"device board facts invalid: {exc}") from exc
    try:
        expected_fdt_identity = DEVICE_FDT.parse_board_fdt_identity(board.data)
    except DEVICE_FDT.FdtError as exc:
        raise BootBuildError(f"board FDT identity invalid: {exc}") from exc

    image_base_int = _device_int_arg(image_base, "--image-base", required=True)
    xnu_virt_base_int = _device_int_arg(
        xnu_virt_base, "--xnu-virt-base", required=True
    )
    xnu_top_int = _device_int_arg(
        xnu_top_of_kernel_data, "--xnu-top-of-kernel-data", required=True
    )
    xnu_entry_offset_int = _device_int_arg(
        xnu_entry_offset, "--xnu-entry-offset", required=True
    )
    assert image_base_int is not None
    assert xnu_virt_base_int is not None
    assert xnu_top_int is not None
    assert xnu_entry_offset_int is not None
    mem_size_arg = _device_int_arg(xnu_mem_size, "--xnu-mem-size", required=False)
    mem_size_int = facts.xnu_owned_size if mem_size_arg is None else mem_size_arg
    if mem_size_int <= 0:
        raise BootBuildError("--xnu-mem-size must be > 0")
    mem_size_actual_arg = _device_int_arg(
        xnu_mem_size_actual, "--xnu-mem-size-actual", required=False
    )
    mem_size_actual_int = 0 if mem_size_actual_arg is None else mem_size_actual_arg
    boot_flags_arg = _device_int_arg(xnu_boot_flags, "--xnu-boot-flags", required=False)
    boot_flags_int = 0 if boot_flags_arg is None else boot_flags_arg

    if fdt is not None and (stock_boot is not None or dtbo is not None):
        raise BootBuildError(
            "use either --fdt or --stock-boot with --dtbo, not both"
        )
    if (stock_boot is None) != (dtbo is None):
        raise BootBuildError("--stock-boot and --dtbo must be provided together")
    if fdt is None and stock_boot is None:
        raise BootBuildError(
            "device target requires --fdt or --stock-boot with --dtbo"
        )
    _, kernel_bytes = _read_input(root, kernel, "kernel")
    _, adt_bytes = _read_input(root, adt, "adt")
    _, chain_bytes = _read_input(root, boot_chain, "boot_chain")
    if fdt is not None:
        _, fdt_bytes = _read_input(root, fdt, "fdt")
        try:
            fdt_desc = DEVICE_FDT.describe_fdt_data(
                fdt_bytes, expected=expected_fdt_identity
            )
        except DEVICE_FDT.FdtError as exc:
            raise BootBuildError(f"FDT validation failed: {exc}") from exc
        fdt_source = FDT_SOURCE_EXPLICIT
        fdt_identity = fdt_desc["identity"]
        fdt_header = fdt_desc["header"]
        fdt_summary = fdt_desc["summary"]
        fdt_provenance = None
    else:
        assert stock_boot is not None and dtbo is not None
        _, stock_bytes = _read_input(root, stock_boot, "stock_boot")
        _, dtbo_bytes = _read_input(root, dtbo, "dtbo")
        try:
            generated_fdt = DEVICE_FDT.generate_from_stock(
                stock_bytes, dtbo_bytes, expected_fdt_identity
            )
        except DEVICE_FDT.FdtError as exc:
            raise BootBuildError(f"RAPHAEL FDT generation failed: {exc}") from exc
        fdt_bytes = generated_fdt.data
        fdt_source = FDT_SOURCE_STOCK_DTBO
        fdt_identity = generated_fdt.identity.as_manifest(require_msm=True)
        fdt_header = generated_fdt.header
        fdt_summary = generated_fdt.summary
        fdt_provenance = generated_fdt.provenance
    meta = _read_json_input(root, boot_chain_meta, "boot_chain_meta")
    try:
        kernel_image = DEVICE_LAYOUT.parse_kernel_image(kernel_bytes)
    except DEVICE_LAYOUT.DeviceLayoutError as exc:
        raise BootBuildError(f"kernel Mach-O invalid: {exc}") from exc
    if kernel_image.entry_offset != xnu_entry_offset_int:
        raise BootBuildError(
            "--xnu-entry-offset does not match kernel Mach-O entry offset "
            f"0x{kernel_image.entry_offset:x}"
        )
    kernel_flat = kernel_image.flattened
    _validate_adt_input(adt_bytes, board)
    adt_bytes = inject_boot_metadata(adt_bytes, version, _sha256(kernel_bytes))
    bootargs, darwin_header = _resolve_profile_bootargs_config(root, profile)
    enabled_modules, enabled_modules_sha256 = _load_enabled_modules(root, profile)

    if meta.get("schema_version") != 1 or meta.get("target") != "device":
        raise BootBuildError("boot chain metadata schema/target mismatch")
    if meta.get("tool") != "boot/device/build.py":
        raise BootBuildError("boot chain metadata tool mismatch")
    meta_board = meta.get("board")
    if not isinstance(meta_board, dict) or meta_board.get("path") != (
        "boards/raphael/board.toml"
    ) or meta_board.get("sha256") != board.sha256:
        raise BootBuildError("boot chain metadata board hash mismatch")
    try:
        meta_image_base = DEVICE_LAYOUT.parse_hex_int(
            meta.get("image_load_base"), "metadata.image_load_base"
        )
    except DEVICE_LAYOUT.DeviceLayoutError as exc:
        raise BootBuildError(str(exc)) from exc
    if meta_image_base != image_base_int:
        raise BootBuildError(
            "boot chain metadata image_load_base does not match --image-base"
        )
    meta_chain = meta.get("chain")
    if not isinstance(meta_chain, dict) or meta_chain.get("size") != len(
        chain_bytes
    ) or meta_chain.get("sha256") != _sha256(chain_bytes):
        raise BootBuildError("boot chain file does not match metadata hash/size")
    meta_symbols = meta.get("symbols")
    if not isinstance(meta_symbols, dict):
        raise BootBuildError("boot chain metadata missing symbols")
    try:
        entry_offset = DEVICE_LAYOUT.parse_hex_int(
            meta_symbols.get("entry_offset"), "symbols.entry_offset"
        )
        stage1_offset = DEVICE_LAYOUT.parse_hex_int(
            meta_symbols.get("stage1_offset"), "symbols.stage1_offset"
        )
        header_offset = DEVICE_LAYOUT.parse_hex_int(
            meta_symbols.get("device_header_offset"),
            "symbols.device_header_offset",
        )
        span_end_offset = DEVICE_LAYOUT.parse_hex_int(
            meta_symbols.get("static_span_end_offset"),
            "symbols.static_span_end_offset",
        )
    except DEVICE_LAYOUT.DeviceLayoutError as exc:
        raise BootBuildError(str(exc)) from exc
    if header_offset != DEVICE_LAYOUT.DEVICE_HEADER_OFFSET:
        raise BootBuildError("boot chain metadata device_header_offset mismatch")
    if meta_symbols.get("static_file_size") != len(chain_bytes):
        raise BootBuildError("boot chain metadata static_file_size mismatch")
    if span_end_offset < len(chain_bytes):
        raise BootBuildError("boot chain static_span_end_offset precedes chain file")
    meta_arm64 = meta.get("arm64_header")
    if not isinstance(meta_arm64, dict):
        raise BootBuildError("boot chain metadata missing arm64_header")
    try:
        meta_text_offset = DEVICE_LAYOUT.parse_hex_int(
            meta_arm64.get("text_offset"), "arm64_header.text_offset"
        )
        meta_flags = DEVICE_LAYOUT.parse_hex_int(
            meta_arm64.get("flags"), "arm64_header.flags"
        )
        meta_base_align = DEVICE_LAYOUT.parse_hex_int(
            meta_arm64.get("base_align"), "arm64_header.base_align"
        )
        meta_placeholder = DEVICE_LAYOUT.parse_hex_int(
            meta_arm64.get("image_size_placeholder"),
            "arm64_header.image_size_placeholder",
        )
    except DEVICE_LAYOUT.DeviceLayoutError as exc:
        raise BootBuildError(str(exc)) from exc
    if (
        meta_text_offset != facts.arm64_text_offset
        or meta_flags != facts.arm64_image_flags
        or meta_base_align != facts.arm64_image_base_align
    ):
        raise BootBuildError("boot chain metadata arm64 facts mismatch board.toml")
    expected_placeholder = DEVICE_LAYOUT.align_up(span_end_offset, facts.page_size)
    if meta_placeholder != expected_placeholder:
        raise BootBuildError(
            "boot chain metadata image_size_placeholder mismatch "
            "(expected page-aligned span end)"
        )
    try:
        chain_arm64 = DEVICE_LAYOUT.parse_arm64_header(chain_bytes)
        chain_entry_offset = DEVICE_LAYOUT.branch_target_offset(chain_arm64.code0)
    except DEVICE_LAYOUT.DeviceLayoutError as exc:
        raise BootBuildError(f"boot chain arm64 header invalid: {exc}") from exc
    if (
        chain_arm64.text_offset != facts.arm64_text_offset
        or chain_arm64.flags != facts.arm64_image_flags
        or chain_arm64.image_size != meta_placeholder
        or chain_entry_offset != entry_offset
    ):
        raise BootBuildError("boot chain arm64 header does not match metadata/board")
    if len(chain_bytes) < DEVICE_LAYOUT.DEVICE_HEADER_OFFSET + DEVICE_LAYOUT.DEVICE_HEADER_SIZE:
        raise BootBuildError("boot chain image is truncated")
    header_slot = chain_bytes[
        DEVICE_LAYOUT.DEVICE_HEADER_OFFSET:
        DEVICE_LAYOUT.DEVICE_HEADER_OFFSET + DEVICE_LAYOUT.DEVICE_HEADER_SIZE
    ]
    if any(header_slot):
        raise BootBuildError("boot chain device header slot must be zero placeholder")
    meta_config = meta.get("config")
    if not isinstance(meta_config, dict) or set(meta_config) != {
        "darwin_config_sha256"
    }:
        raise BootBuildError("boot chain metadata missing config")
    if meta_config.get("darwin_config_sha256") != _sha256(darwin_header):
        raise BootBuildError("boot chain metadata config hashes do not match repo config")

    # The stage0 payload size depends on the memory-region count, which in
    # turn depends on the final layout; converge deterministically.
    payload_guess = STAGE0_PAYLOAD.HEADER_SIZE + STAGE0_PAYLOAD.REGION_SIZE * 5
    plan = None
    payload_bytes = None
    seen_guesses: set[int] = set()
    for _ in range(6):
        try:
            plan = DEVICE_LAYOUT.plan_layout(
                facts,
                chain_size=len(chain_bytes),
                chain_span_end=span_end_offset,
                payload_size=payload_guess,
                adt_size=len(adt_bytes),
                kernel_size=len(kernel_flat),
                kernel_text_vmaddr=kernel_image.text_vmaddr,
                handoff_size=DEVICE_LAYOUT.DEVICE_HANDOFF_REGION_SIZE,
                image_base=image_base_int,
                entry_offset=entry_offset,
                stage1_offset=stage1_offset,
                xnu_virt_base=xnu_virt_base_int,
                xnu_top_of_kernel_data=xnu_top_int,
                xnu_mem_size=mem_size_int,
                xnu_mem_size_actual=mem_size_actual_int,
                xnu_boot_flags=boot_flags_int,
                xnu_entry_offset=xnu_entry_offset_int,
            )
            payload_bytes = STAGE0_PAYLOAD.build_payload(
                regions=[
                    STAGE0_PAYLOAD.MemoryRegion(r.base, r.size, r.kind, 0)
                    for r in plan.regions
                ],
                next_entry=plan.stage1_entry,
                adt_base=plan.adt_base,
                adt_size=len(adt_bytes),
                request_kind="profile",
                profile=profile,
            )
        except (
            DEVICE_LAYOUT.DeviceLayoutError,
            STAGE0_PAYLOAD.PayloadError,
        ) as exc:
            raise BootBuildError(f"device layout failed: {exc}") from exc
        if len(payload_bytes) == payload_guess:
            break
        if payload_guess in seen_guesses:
            raise BootBuildError("device layout payload size did not converge")
        seen_guesses.add(payload_guess)
        payload_guess = len(payload_bytes)
    else:
        raise BootBuildError("device layout payload size did not converge")
    assert plan is not None and payload_bytes is not None
    if plan.payload_offset != meta_placeholder:
        raise BootBuildError(
            "device layout payload offset does not match boot chain "
            "image_size_placeholder"
        )
    try:
        parsed_payload = STAGE0_PAYLOAD.parse_payload(payload_bytes)
    except STAGE0_PAYLOAD.PayloadError as exc:
        raise BootBuildError(f"device stage0 payload self-check failed: {exc}") from exc
    if (
        parsed_payload.request_kind != STAGE0_PAYLOAD.REQUEST_PROFILE
        or parsed_payload.request_profile != profile
        or parsed_payload.adt_size != len(adt_bytes)
        or parsed_payload.next_entry != plan.stage1_entry
        or parsed_payload.adt_base != plan.adt_base
        or tuple(
            (r.base, r.size, r.kind) for r in parsed_payload.regions
        )
        != tuple((r.base, r.size, r.kind) for r in plan.regions)
    ):
        raise BootBuildError("device stage0 payload failed layout self-check")

    if (
        len(chain_bytes) > plan.payload_offset
        or plan.payload_offset + len(payload_bytes) > plan.kernel_offset
        or len(kernel_flat) > plan.kernel_region_size
        or len(adt_bytes) > plan.adt_region_size
        or plan.handoff_offset + plan.handoff_size > plan.image_size
    ):
        raise BootBuildError("device flat image slices overlap")
    flat = bytearray(plan.image_size)
    flat[0:len(chain_bytes)] = chain_bytes
    flat[plan.payload_offset:plan.payload_offset + len(payload_bytes)] = payload_bytes
    flat[plan.kernel_offset:plan.kernel_offset + len(kernel_flat)] = kernel_flat
    flat[plan.adt_offset:plan.adt_offset + len(adt_bytes)] = adt_bytes
    try:
        flat[0:DEVICE_LAYOUT.ARM64_HEADER_SIZE] = DEVICE_LAYOUT.build_arm64_header(
            entry_offset=plan.entry_offset,
            text_offset=facts.arm64_text_offset,
            flags=facts.arm64_image_flags,
            image_size=plan.image_size,
        )
        device_header = DEVICE_LAYOUT.DeviceHeader(
            image_load_base=plan.image_load_base,
            image_size=plan.image_size,
            payload_offset=plan.payload_offset,
            payload_size=len(payload_bytes),
            kernel_entry=plan.kernel_entry,
            xnu_virt_base=plan.xnu_virt_base,
            xnu_phys_base=plan.xnu_phys_base,
            xnu_mem_size=plan.xnu_mem_size,
            xnu_mem_size_actual=plan.xnu_mem_size_actual,
            xnu_top_of_kernel_data=plan.xnu_top_of_kernel_data,
            xnu_boot_flags=plan.xnu_boot_flags,
            kernel_base=plan.kernel_base,
            kernel_region_size=plan.kernel_region_size,
            kernel_text_vmaddr=plan.kernel_text_vmaddr,
            xnu_handoff_offset=plan.handoff_offset,
            xnu_handoff_size=plan.handoff_size,
        )
        flat[
            DEVICE_LAYOUT.DEVICE_HEADER_OFFSET:
            DEVICE_LAYOUT.DEVICE_HEADER_OFFSET + DEVICE_LAYOUT.DEVICE_HEADER_SIZE
        ] = DEVICE_LAYOUT.pack_device_header(device_header)
        compressed_kernel = DEVICE_LAYOUT.deterministic_gzip(bytes(flat))
    except DEVICE_LAYOUT.DeviceLayoutError as exc:
        raise BootBuildError(f"device flat image build failed: {exc}") from exc
    # T-M1-28 single variable: append the explicit validated FDT immediately
    # after the canonical gzip stream (stock boot v0 convention; page padding
    # stays in the boot image section packing).
    kernel_section = compressed_kernel + fdt_bytes

    cmdline = " ".join(bootargs)
    image_name = f"boot-{board.device}-{profile}-device-{version}.img"
    try:
        image_bytes = BOOTIMG.pack_boot_image(
            kernel=kernel_section,
            ramdisk=DEVICE_RAMDISK,
            header_version=0,
            base=0,
            kernel_offset=facts.kernel_addr,
            ramdisk_offset=facts.ramdisk_addr,
            tags_offset=facts.tags_addr,
            page_size=facts.page_size,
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
    if parsed_image.header_version != 0:
        raise BootBuildError("device boot image header is not v0")
    image_summary = parsed_image.summary()
    sections = image_summary["sections"]

    layout_manifest = {
        "image_load_base": hex(plan.image_load_base),
        "image_size": plan.image_size,
        "entry_offset": hex(plan.entry_offset),
        "stage1_offset": hex(plan.stage1_offset),
        "stage1_entry": hex(plan.stage1_entry),
        "device_header_offset": hex(DEVICE_LAYOUT.DEVICE_HEADER_OFFSET),
        "static_file_size": len(chain_bytes),
        "static_span_end_offset": hex(span_end_offset),
        "image_size_placeholder": hex(meta_placeholder),
        "config": {
            "darwin_config_sha256": _sha256(darwin_header),
        },
        "payload": {
            "offset": hex(plan.payload_offset),
            "size": len(payload_bytes),
            "sha256": _sha256(payload_bytes),
            "next_entry": hex(plan.stage1_entry),
            "adt_base": hex(plan.adt_base),
            "adt_size": len(adt_bytes),
        },
        "kernel": {
            "base": hex(plan.kernel_base),
            "offset": hex(plan.kernel_offset),
            "size": len(kernel_flat),
            "region_size": plan.kernel_region_size,
            "region_end": hex(plan.kernel_base + plan.kernel_region_size),
            "entry": hex(plan.kernel_entry),
            "entry_offset": hex(kernel_image.entry_offset),
            "text_vmaddr": hex(kernel_image.text_vmaddr),
            "raw_size": len(kernel_bytes),
            "raw_sha256": _sha256(kernel_bytes),
            "sha256": _sha256(kernel_flat),
        },
        "adt": {
            "base": hex(plan.adt_base),
            "offset": hex(plan.adt_offset),
            "size": len(adt_bytes),
            "region_size": plan.adt_region_size,
            "region_end": hex(plan.adt_base + plan.adt_region_size),
            "sha256": _sha256(adt_bytes),
        },
        "handoff": {
            "offset": hex(plan.handoff_offset),
            "base": hex(plan.handoff_base),
            "size": plan.handoff_size,
            "region_end": hex(plan.handoff_end),
        },
        "xnu": {
            "virt_base": hex(plan.xnu_virt_base),
            "phys_base": hex(plan.xnu_phys_base),
            "mem_size": hex(plan.xnu_mem_size),
            "mem_size_actual": hex(plan.xnu_mem_size_actual),
            "top_of_kernel_data": hex(plan.xnu_top_of_kernel_data),
            "boot_flags": hex(plan.xnu_boot_flags),
            "kernel_text_vmaddr": hex(plan.kernel_text_vmaddr),
            "bootstrap_kva_start": hex(plan.bootstrap_kva_start),
            "bootstrap_phys_start": hex(plan.bootstrap_phys_start),
            "bootstrap_phys_end": hex(plan.bootstrap_phys_end),
            "end_kern_phys": hex(plan.end_kern_phys),
            "end_kern_kva": hex(plan.end_kern_kva),
            "device_tree_phys": hex(plan.device_tree_phys),
            "device_tree_kva": hex(plan.device_tree_kva),
            "device_tree_length": len(adt_bytes),
            "boot_args_phys": hex(plan.boot_args_phys),
            "boot_args_kva": hex(plan.boot_args_kva),
            "boot_args_region_end": hex(plan.handoff_end),
        },
        "memory_map": [
            {"base": hex(region.base), "size": hex(region.size), "kind": region.kind}
            for region in plan.regions
        ],
    }
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "target": DEVICE_TARGET,
        "version": version,
        "commit": commit,
        "profile": profile,
        "board": {
            "path": "boards/raphael/board.toml",
            "sha256": board.sha256,
        },
        "kernel": {
            "size": len(kernel_bytes),
            "sha256": _sha256(kernel_bytes),
            "flattened": {
                "size": len(kernel_flat),
                "sha256": _sha256(kernel_flat),
                "entry_offset": hex(kernel_image.entry_offset),
                "entry_va": hex(kernel_image.entry_va),
                "text_vmaddr": hex(kernel_image.text_vmaddr),
                "entry_source": kernel_image.entry_source,
                "segments": [
                    segment.to_manifest() for segment in kernel_image.segments
                ],
            },
        },
        "adt": {
            "size": len(adt_bytes),
            "sha256": _sha256(adt_bytes),
        },
        "components": {
            "boot_chain": {
                "size": len(chain_bytes),
                "sha256": _sha256(chain_bytes),
            },
            "darwin_config": {
                "size": len(darwin_header),
                "sha256": _sha256(darwin_header),
            },
        },
        "bootargs": bootargs,
        "enabled_modules": enabled_modules,
        "enabled_modules_sha256": enabled_modules_sha256,
        "device_image": {
            "size": len(flat),
            "sha256": _sha256(bytes(flat)),
            "compressed_size": len(compressed_kernel),
            "compressed_sha256": _sha256(compressed_kernel),
            "kernel_section": {
                "size": len(kernel_section),
                "sha256": _sha256(kernel_section),
            },
            "fdt": {
                "source": fdt_source,
                "offset": len(compressed_kernel),
                "size": len(fdt_bytes),
                "sha256": _sha256(fdt_bytes),
                "magic": f"0x{BOOTIMG.FDT_MAGIC:08x}",
                "identity": fdt_identity,
                "header": fdt_header,
                "summary": fdt_summary,
                **(
                    {
                        "provenance": fdt_provenance,
                        "provenance_sha256": _sha256(
                            json.dumps(
                                fdt_provenance,
                                ensure_ascii=False,
                                sort_keys=True,
                                separators=(",", ":"),
                            ).encode("utf-8")
                        ),
                    }
                    if fdt_provenance is not None
                    else {}
                ),
            },
            "arm64_header": {
                "text_offset": hex(facts.arm64_text_offset),
                "flags": hex(facts.arm64_image_flags),
                "base_align": hex(facts.arm64_image_base_align),
                "image_size": plan.image_size,
                "magic": f"0x{DEVICE_LAYOUT.ARM64_IMAGE_MAGIC:08x}",
            },
            "layout": layout_manifest,
        },
        "image": {
            "file": image_name,
            "size": len(image_bytes),
            "sha256": _sha256(image_bytes),
            "boot_header_version": parsed_image.header_version,
            "page_size": parsed_image.page_size,
            "boot_id_sha1": parsed_image.id.hex(),
            "cmdline": cmdline,
            "extra_cmdline": "",
            "addresses": image_summary["addresses"],
            "sections": {
                "kernel": {
                    "offset": sections["kernel"]["offset"],
                    "size": len(kernel_section),
                    "sha256": _sha256(kernel_section),
                },
                "ramdisk": {
                    "offset": sections["ramdisk"]["offset"],
                    "size": len(DEVICE_RAMDISK),
                    "sha256": _sha256(DEVICE_RAMDISK),
                },
            },
        },
        "build_environment": {
            "tool": "tools/build boot --target device",
            "project_version": version,
            "python": platform.python_version(),
            "platform": f"{platform.system().lower()}-{platform.machine()}",
        },
        "time_policy": TIME_POLICY + "; deterministic gzip header (mtime=0, fixed OS byte)",
    }
    manifest_bytes = (
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")
    errors = validate_boot_manifest(manifest, image_bytes, root=root)
    if errors:
        raise BootBuildError(
            "generated device boot manifest failed validation: " + "; ".join(errors)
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


def build_boot(
    root: Path,
    profile: str,
    *,
    target: str = HOST_TARGET,
    kernel: str | None = None,
    adt: str | None = None,
    stage0: str | None = None,
    uefi: str | None = None,
    darwin: str | None = None,
    boot_chain: str | None = None,
    boot_chain_meta: str | None = None,
    fdt: str | None = None,
    stock_boot: str | None = None,
    dtbo: str | None = None,
    image_base: object = None,
    xnu_virt_base: object = None,
    xnu_top_of_kernel_data: object = None,
    xnu_entry_offset: object = None,
    xnu_mem_size: object = None,
    xnu_mem_size_actual: object = None,
    xnu_boot_flags: object = None,
    output: Path | str | None = None,
    git_commit: str | None = None,
) -> BootBuildResult:
    root = Path(root).resolve()
    if not root.is_dir():
        raise BootBuildError(f"repository root is not a directory: {root}")
    if target == DEVICE_TARGET:
        if any(item is not None for item in (stage0, uefi, darwin)):
            raise BootBuildError(
                "--stage0/--uefi/--darwin are not used by --target device "
                "(use --boot-chain)"
            )
        return _build_device_boot(
            root,
            profile,
            kernel=kernel,
            adt=adt,
            boot_chain=boot_chain,
            boot_chain_meta=boot_chain_meta,
            fdt=fdt,
            stock_boot=stock_boot,
            dtbo=dtbo,
            image_base=image_base,
            xnu_virt_base=xnu_virt_base,
            xnu_top_of_kernel_data=xnu_top_of_kernel_data,
            xnu_entry_offset=xnu_entry_offset,
            xnu_mem_size=xnu_mem_size,
            xnu_mem_size_actual=xnu_mem_size_actual,
            xnu_boot_flags=xnu_boot_flags,
            output=output,
            git_commit=git_commit,
        )
    if target != HOST_TARGET:
        raise BootBuildError(f"unknown boot target {target!r}")
    if any(
        item is not None
        for item in (
            boot_chain,
            boot_chain_meta,
            fdt,
            stock_boot,
            dtbo,
            image_base,
            xnu_virt_base,
            xnu_top_of_kernel_data,
            xnu_entry_offset,
            xnu_mem_size,
            xnu_mem_size_actual,
            xnu_boot_flags,
        )
    ):
        raise BootBuildError("device-only options require --target device")
    return _build_host_boot(
        root,
        profile,
        kernel=kernel,
        adt=adt,
        stage0=stage0,
        uefi=uefi,
        darwin=darwin,
        output=output,
        git_commit=git_commit,
    )


def _build_host_boot(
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
    adt_bytes = inject_boot_metadata(adt_bytes, version, _sha256(kernel_bytes))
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
    parser.add_argument("--target", choices=(HOST_TARGET, DEVICE_TARGET), default=HOST_TARGET)
    parser.add_argument("--profile", required=True)
    parser.add_argument("--kernel", default=None)
    parser.add_argument("--adt", default=None)
    parser.add_argument("--stage0", default=None)
    parser.add_argument("--uefi", default=None)
    parser.add_argument("--darwin", default=None)
    parser.add_argument("--boot-chain", default=None)
    parser.add_argument("--boot-chain-meta", default=None)
    parser.add_argument(
        "--fdt",
        default=None,
        help=(
            "device target explicit flattened FDT (d00dfeed, totalsize == "
            "file size, RAPHAEL board identity) appended after the gzip "
            "kernel stream (private inputs stay in gitignored inputs/ or "
            "artifacts/); mutually exclusive with --stock-boot/--dtbo"
        ),
    )
    parser.add_argument(
        "--stock-boot",
        default=None,
        help=(
            "device target explicit stock Android boot image; with --dtbo, "
            "selects the matching base FDT and applies the RAPHAEL DTBO "
            "overlay (read-only private input)"
        ),
    )
    parser.add_argument(
        "--dtbo",
        default=None,
        help=(
            "device target explicit stock DTBO image; with --stock-boot, "
            "applies the overlay matching board.toml [boot] FDT identity"
        ),
    )
    parser.add_argument(
        "--image-base",
        type=lambda s: int(s, 0),
        default=None,
        help="device target explicit arm64 Image load base",
    )
    parser.add_argument(
        "--xnu-virt-base",
        type=lambda s: int(s, 0),
        default=None,
        help=(
            "device target explicit XNU virtBase; must satisfy "
            "virtBase + (kernel_base - phys_base) == kernel __TEXT vmaddr"
        ),
    )
    parser.add_argument(
        "--xnu-top-of-kernel-data",
        type=lambda s: int(s, 0),
        default=None,
        help=(
            "device target explicit XNU topOfKernelData physical boundary; "
            "must be >= page-aligned end of the device image (including ADT "
            "and post-kernel boot_args storage)"
        ),
    )
    parser.add_argument(
        "--xnu-entry-offset",
        type=lambda s: int(s, 0),
        default=None,
        help=(
            "device target explicit XNU entry offset; must equal the kernel "
            "Mach-O entry (LC_UNIXTHREAD pc or LC_MAIN) offset"
        ),
    )
    parser.add_argument("--xnu-mem-size", type=lambda s: int(s, 0), default=None)
    parser.add_argument(
        "--xnu-mem-size-actual", type=lambda s: int(s, 0), default=None
    )
    parser.add_argument("--xnu-boot-flags", type=lambda s: int(s, 0), default=None)
    parser.add_argument("--output", default=None)
    parser.add_argument("--git-commit", default=None)
    args = parser.parse_args(argv)
    try:
        result = build_boot(
            Path(args.root),
            args.profile,
            target=args.target,
            kernel=args.kernel,
            adt=args.adt,
            stage0=args.stage0,
            uefi=args.uefi,
            darwin=args.darwin,
            boot_chain=args.boot_chain,
            boot_chain_meta=args.boot_chain_meta,
            fdt=args.fdt,
            stock_boot=args.stock_boot,
            dtbo=args.dtbo,
            image_base=args.image_base,
            xnu_virt_base=args.xnu_virt_base,
            xnu_top_of_kernel_data=args.xnu_top_of_kernel_data,
            xnu_entry_offset=args.xnu_entry_offset,
            xnu_mem_size=args.xnu_mem_size,
            xnu_mem_size_actual=args.xnu_mem_size_actual,
            xnu_boot_flags=args.xnu_boot_flags,
            output=args.output,
            git_commit=args.git_commit,
        )
    except BootBuildError as exc:
        print(f"boot build: FAIL: {exc}", file=sys.stderr)
        return 1
    print(f"==> boot {args.profile} -> {result.output_dir}")
    if result.manifest.get("target"):
        print(f"target: {result.manifest['target']}")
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
