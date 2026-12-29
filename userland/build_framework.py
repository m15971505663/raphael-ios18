#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Deterministic host build framework for arm64e/iOS userland Mach-O targets.

T-M2-10 scope: toolchain pin validation, explicit local toolchain/SDK
configuration, target manifest validation, deterministic compilation/linking
through an explicitly configured clang + ld64.lld toolchain, and mandatory
ldid -Cadhoc signing with optional plist entitlements.

The framework never searches PATH for tools, never executes repository
sources, never accepts prebuilt target binaries and never fabricates a build
when the iOS SDK/toolchain is missing. Outputs go to gitignored artifacts/ (or
an explicit directory outside tracked paths) and are published atomically
only after every target is compiled, linked, signed and verified.

Toolchain selection priority (highest first): CLI flag, environment variable,
local TOML config (default: inputs/userland/toolchain.toml, gitignored).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
MANIFEST_SCHEMA_VERSION = 1

TOOLING_PIN = "pins/tooling.toml"
GPU_PIN = "pins/gpu-userland.toml"
DEFAULT_CONFIG_REL = "inputs/userland/toolchain.toml"
DEFAULT_MANIFEST_REL = "userland/targets.toml"
DEFAULT_OUTPUT_REL = "artifacts/userland"

ENV_CONFIG = "RAPHAEL_USERLAND_TOOLCHAIN_CONFIG"
ENV_CLANG = "RAPHAEL_USERLAND_CLANG"
ENV_LD64_LLD = "RAPHAEL_USERLAND_LD64_LLD"
ENV_LDID = "RAPHAEL_USERLAND_LDID"
ENV_SDK_ROOT = "RAPHAEL_USERLAND_SDK_ROOT"
ENV_XCRUN = "RAPHAEL_USERLAND_XCRUN"

SIGNING_FLAGS = ["-Cadhoc"]
SOURCE_SUFFIXES = (".c", ".m", ".S", ".s")
TARGET_KINDS = {"executable": 2, "dylib": 6}  # Mach-O MH_EXECUTE/MH_DYLIB
MACHO_MAGIC_64_LE = b"\xcf\xfa\xed\xfe"
LC_CODE_SIGNATURE = 0x1D
CPU_TYPE_ARM64 = 0x0100000C
CPU_SUBTYPE_MASK = 0x00FFFFFF
CPU_SUBTYPE_ARM64E = 2
CPU_SUBTYPE_ARM64_ALL = 0
CSMAGIC_EMBEDDED_SIGNATURE = 0xFADE0CC0
CSMAGIC_CODEDIRECTORY = 0xFADE0C02
CSMAGIC_EMBEDDED_ENTITLEMENTS = 0xFADE7171
CSSLOT_CODEDIRECTORY = 0
CSSLOT_ENTITLEMENTS = 5
CS_ADHOC = 0x2
TOOLCHAIN_MODES = {"explicit", "xcode"}
DEFAULT_XCRUN = "/usr/bin/xcrun"
XCODE_SDK_NAME = "iphoneos"

COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
OS_VERSION_RE = re.compile(r"^\d+\.\d+(?:\.\d+)?$")
TARGET_TRIPLE_RE = re.compile(r"^(arm64|arm64e)-apple-ios(\d+\.\d+)$")
PIN_REF_RE = re.compile(r"^(pins/[A-Za-z0-9_.-]+\.toml)\s+\[([A-Za-z0-9_.-]+)\]$")
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
OUTPUT_PART_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
INSTALL_NAME_RE = re.compile(r"^(?:@rpath/|@executable_path/|@loader_path/|/)[A-Za-z0-9._+/-]+$")
SIGN_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,254}$")

# Deterministic subprocess environment. Tool paths are always resolved
# explicitly; PATH is fixed so a poisoned caller PATH cannot be consulted.
TOOL_ENV = {
    "LC_ALL": "C",
    "LANG": "C",
    "TZ": "UTC",
    "SOURCE_DATE_EPOCH": "0",
    "ZERO_AR_DATE": "1",
    "PATH": "/usr/bin:/bin",
}

USERLAND_TOOLCHAIN_KEYS = {
    "schema_version",
    "status",
    "target_triple",
    "target_arch",
    "min_os_version",
    "compiler",
    "linker",
    "signer",
    "compiler_pin",
    "linker_pin",
    "signer_pin",
    "signing_flags",
    "prebuilt_target_binaries_allowed",
    "sdk_private_input",
    "sdk_input_id",
    "requirements",
    "macos_runner",
    "macos_runner_mode",
    "macos_runner_linker",
    "macos_runner_ldid_asset",
    "blocker",
    "blocker_doc",
    "verified_with",
}
CONFIG_KEYS = {"schema_version", "mode", "clang", "ld64_lld", "ldid", "sdk_root", "xcrun"}
TARGET_KEYS = {
    "name",
    "kind",
    "sources",
    "include_dirs",
    "cflags",
    "ldflags",
    "entitlements",
    "output",
    "install_name",
    "sign_identifier",
}
CFLAGS_FORBIDDEN = {"-o", "-c", "-S", "-E", "-M", "-MM", "-MD", "-MMD", "-MF", "-MT", "-MQ", "-emit-llvm", "--output"}
LDFLAGS_FORBIDDEN = {"-o", "-dylib", "-execute", "-arch", "-platform_version", "-syslibroot", "-install_name", "-e"}


class UserlandBuildError(RuntimeError):
    """A deterministic build failure that must not publish partial output."""


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _resolve(root: Path, value: str | Path) -> Path:
    path = Path(value)
    if not path.is_absolute():
        path = root / path
    return path.resolve()


def _relative_to_root(root: Path, path: Path) -> str | None:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return None


def _validate_ref_list(value: object, where: str, errors: list[str]) -> None:
    if not isinstance(value, list) or not value or not all(isinstance(item, str) and item.strip() for item in value):
        errors.append(f"{where} must be a non-empty list of strings")


def _load_toml(path: Path, label: str, errors: list[str]) -> dict[str, Any] | None:
    if not path.is_file():
        errors.append(f"missing {label}: {path}")
        return None
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - report parse error
        errors.append(f"invalid TOML {label}: {exc}")
        return None
    if not isinstance(data, dict):
        errors.append(f"invalid TOML root in {label}")
        return None
    return data


def _load_pin_ref(
    root: Path, ref: object, where: str, errors: list[str]
) -> tuple[str | None, dict[str, Any] | None]:
    if not isinstance(ref, str):
        errors.append(f"{where} must be a pin reference string")
        return None, None
    match = PIN_REF_RE.fullmatch(ref)
    if not match:
        errors.append(f"{where} has invalid pin reference: {ref!r}")
        return None, None
    rel, table_name = match.groups()
    path = root / rel
    data = _load_toml(path, rel, errors)
    if data is None:
        return rel, None
    table = data.get(table_name)
    if not isinstance(table, dict):
        errors.append(f"{where} references missing table [{table_name}] in {rel}")
        return rel, None
    commit = table.get("commit")
    if not isinstance(commit, str) or not COMMIT_RE.fullmatch(commit):
        errors.append(f"{where}: {rel} [{table_name}] has invalid/missing commit")
    license_name = table.get("license")
    if not isinstance(license_name, str) or not license_name.strip():
        errors.append(f"{where}: {rel} [{table_name}] has missing license")
    return rel, table


def _validate_archive_fields(
    table: dict[str, Any], prefix: str, where: str, errors: list[str]
) -> None:
    url_key = f"{prefix}release_url" if prefix else "release_url"
    sha_key = f"{prefix}release_sha256" if prefix else "release_sha256"
    size_key = f"{prefix}release_size" if prefix else "release_size"
    url = table.get(url_key)
    if not isinstance(url, str) or not url.startswith("https://"):
        errors.append(f"{where}: {url_key} must be an https URL")
    sha = table.get(sha_key)
    if not isinstance(sha, str) or not SHA256_RE.fullmatch(sha):
        errors.append(f"{where}: {sha_key} must be a 64-char lowercase hex sha256")
    size = table.get(size_key)
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        errors.append(f"{where}: {size_key} must be a positive integer")


def load_pins(root: Path) -> tuple[dict[str, Any] | None, list[str]]:
    """Validate userland toolchain pins and referenced source pins."""
    errors: list[str] = []
    tooling_path = root / TOOLING_PIN
    tooling = _load_toml(tooling_path, TOOLING_PIN, errors)
    if tooling is None:
        return None, errors
    if tooling.get("schema_version") != 1:
        errors.append(f"{TOOLING_PIN}: schema_version must be 1")
    table = tooling.get("userland_toolchain")
    if not isinstance(table, dict):
        errors.append(f"{TOOLING_PIN}: missing table [userland_toolchain]")
        return None, errors
    unknown = set(table) - USERLAND_TOOLCHAIN_KEYS
    if unknown:
        errors.append(f"{TOOLING_PIN} [userland_toolchain]: unknown key(s): {', '.join(sorted(unknown))}")
    if table.get("schema_version") != 1:
        errors.append(f"{TOOLING_PIN} [userland_toolchain]: schema_version must be 1")
    status = table.get("status")
    if status not in {"blocked", "ready"}:
        errors.append(f"{TOOLING_PIN} [userland_toolchain]: status must be 'blocked' or 'ready'")
    triple = table.get("target_triple")
    match = TARGET_TRIPLE_RE.fullmatch(triple) if isinstance(triple, str) else None
    if not match:
        errors.append(f"{TOOLING_PIN} [userland_toolchain]: invalid target_triple")
    arch = table.get("target_arch")
    if arch not in {"arm64", "arm64e"}:
        errors.append(f"{TOOLING_PIN} [userland_toolchain]: target_arch must be arm64 or arm64e")
    elif match and arch != match.group(1):
        errors.append(f"{TOOLING_PIN} [userland_toolchain]: target_arch does not match target_triple")
    min_os = table.get("min_os_version")
    if not isinstance(min_os, str) or not OS_VERSION_RE.fullmatch(min_os):
        errors.append(f"{TOOLING_PIN} [userland_toolchain]: invalid min_os_version")
    for key, expected in (("compiler", "clang"), ("linker", "ld64.lld"), ("signer", "ldid")):
        if table.get(key) != expected:
            errors.append(f"{TOOLING_PIN} [userland_toolchain]: {key} must be {expected!r}")
    flags = table.get("signing_flags")
    if flags != SIGNING_FLAGS:
        errors.append(f"{TOOLING_PIN} [userland_toolchain]: signing_flags must be exactly {SIGNING_FLAGS!r}")
    if table.get("prebuilt_target_binaries_allowed") is not False:
        errors.append(f"{TOOLING_PIN} [userland_toolchain]: prebuilt_target_binaries_allowed must be false")
    if table.get("sdk_private_input") is not True:
        errors.append(f"{TOOLING_PIN} [userland_toolchain]: sdk_private_input must be true")
    sdk_id = table.get("sdk_input_id")
    if not isinstance(sdk_id, str) or not ID_RE.fullmatch(sdk_id):
        errors.append(f"{TOOLING_PIN} [userland_toolchain]: invalid sdk_input_id")
    _validate_ref_list(table.get("requirements"), f"{TOOLING_PIN} [userland_toolchain]: requirements", errors)
    if status == "blocked":
        blocker = table.get("blocker")
        if not isinstance(blocker, str) or not blocker.strip():
            errors.append(f"{TOOLING_PIN} [userland_toolchain]: blocker is required when status is blocked")
    if status == "ready":
        for key in ("macos_runner", "macos_runner_mode", "macos_runner_linker", "macos_runner_ldid_asset"):
            if not isinstance(table.get(key), str) or not table[key].strip():
                errors.append(f"{TOOLING_PIN} [userland_toolchain]: {key} is required when status is ready")
        if table.get("macos_runner_mode") != "xcode-iphoneos-sdk":
            errors.append(f"{TOOLING_PIN} [userland_toolchain]: macos_runner_mode must be 'xcode-iphoneos-sdk'")
        if table.get("macos_runner_linker") != "xcode-ld":
            errors.append(f"{TOOLING_PIN} [userland_toolchain]: macos_runner_linker must be 'xcode-ld'")
        if table.get("macos_runner_ldid_asset") != "macosx_x86_64":
            errors.append(f"{TOOLING_PIN} [userland_toolchain]: macos_runner_ldid_asset must be 'macosx_x86_64'")
    blocker_doc = table.get("blocker_doc")
    if not isinstance(blocker_doc, str) or not blocker_doc.strip() or ".." in Path(blocker_doc).parts:
        errors.append(f"{TOOLING_PIN} [userland_toolchain]: invalid blocker_doc")
    verified = table.get("verified_with")
    if not isinstance(verified, str) or not verified.strip():
        errors.append(f"{TOOLING_PIN} [userland_toolchain]: verified_with is required")

    compiler_rel, compiler_pin = _load_pin_ref(root, table.get("compiler_pin"), f"{TOOLING_PIN} [userland_toolchain].compiler_pin", errors)
    linker_rel, linker_pin = _load_pin_ref(root, table.get("linker_pin"), f"{TOOLING_PIN} [userland_toolchain].linker_pin", errors)
    _signer_rel, signer_pin = _load_pin_ref(root, table.get("signer_pin"), f"{TOOLING_PIN} [userland_toolchain].signer_pin", errors)

    for label, pin in (("compiler_pin", compiler_pin), ("linker_pin", linker_pin)):
        if pin is None:
            continue
        for key in ("name", "url", "version", "tag", "license"):
            if not isinstance(pin.get(key), str) or not pin[key].strip():
                errors.append(f"{TOOLING_PIN} [userland_toolchain].{label}: referenced pin missing {key}")
        _validate_archive_fields(pin, "", f"{TOOLING_PIN} [userland_toolchain].{label}", errors)
        _validate_archive_fields(pin, "clang_", f"{TOOLING_PIN} [userland_toolchain].{label}", errors)
        _validate_archive_fields(pin, "lld_", f"{TOOLING_PIN} [userland_toolchain].{label}", errors)
    domain_pin = compiler_pin or linker_pin
    if domain_pin is not None:
        if not isinstance(domain_pin.get("license"), str) or "LLVM" not in domain_pin["license"]:
            errors.append(f"{TOOLING_PIN} [userland_toolchain]: LLVM pin license must record the LLVM exception license")
    if signer_pin is not None:
        for key in ("name", "url", "version", "tag", "license", "release_url"):
            if not isinstance(signer_pin.get(key), str) or not signer_pin[key].strip():
                errors.append(f"{TOOLING_PIN} [userland_toolchain].signer_pin: referenced pin missing {key}")
        release_url = signer_pin.get("release_url")
        if isinstance(release_url, str) and not release_url.startswith("https://"):
            errors.append(f"{TOOLING_PIN} [userland_toolchain].signer_pin: release_url must be an https URL")
        sha = signer_pin.get("sha256")
        if not isinstance(sha, str) or not SHA256_RE.fullmatch(sha):
            errors.append(f"{TOOLING_PIN} [userland_toolchain].signer_pin: sha256 must be a 64-char lowercase hex sha256")
        size = signer_pin.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            errors.append(f"{TOOLING_PIN} [userland_toolchain].signer_pin: size must be a positive integer")
        macos_asset = signer_pin.get("macosx_x86_64")
        if not isinstance(macos_asset, dict):
            errors.append(f"{TOOLING_PIN} [userland_toolchain].signer_pin: missing [ldid.macosx_x86_64] macOS x86_64 asset pin")
        else:
            for key in ("name", "platform", "release_url", "asset", "license"):
                if not isinstance(macos_asset.get(key), str) or not macos_asset[key].strip():
                    errors.append(f"{TOOLING_PIN} [userland_toolchain].signer_pin: [ldid.macosx_x86_64] missing {key}")
            macos_url = macos_asset.get("release_url")
            if isinstance(macos_url, str) and not macos_url.startswith("https://"):
                errors.append(f"{TOOLING_PIN} [userland_toolchain].signer_pin: [ldid.macosx_x86_64] release_url must be an https URL")
            macos_sha = macos_asset.get("sha256")
            if not isinstance(macos_sha, str) or not SHA256_RE.fullmatch(macos_sha):
                errors.append(f"{TOOLING_PIN} [userland_toolchain].signer_pin: [ldid.macosx_x86_64] sha256 must be a 64-char lowercase hex sha256")
            macos_size = macos_asset.get("size")
            if not isinstance(macos_size, int) or isinstance(macos_size, bool) or macos_size <= 0:
                errors.append(f"{TOOLING_PIN} [userland_toolchain].signer_pin: [ldid.macosx_x86_64] size must be a positive integer")

    if errors:
        return None, errors
    gpu_path = root / GPU_PIN
    tooling_bytes = tooling_path.read_bytes()
    gpu_bytes = gpu_path.read_bytes() if gpu_path.is_file() else b""
    return {
        "target_triple": triple,
        "target_arch": arch,
        "min_os_version": min_os,
        "signing_flags": list(flags),
        "status": status,
        "tooling_sha256": _sha256_bytes(tooling_bytes),
        "gpu_userland_sha256": _sha256_bytes(gpu_bytes) if gpu_bytes else None,
    }, []


def _config_path_ok(root: Path, path: Path, label: str, errors: list[str]) -> bool:
    rel = _relative_to_root(root, path)
    if rel is not None and rel.split("/")[0] != "inputs":
        errors.append(f"{label} must live under gitignored inputs/ (or outside the repository): {rel}")
        return False
    return True


def _validate_tool(
    root: Path, field: str, raw: str | None, errors: list[str]
) -> dict[str, Any] | None:
    if not raw:
        errors.append(f"missing {field} toolchain path (CLI --{field.replace('_', '-')}, environment, or toolchain config)")
        return None
    path = _resolve(root, raw)
    rel = _relative_to_root(root, path)
    if rel is not None and rel.split("/")[0] != "inputs":
        errors.append(f"{field} must be under gitignored inputs/ (or installed outside the repository): {rel}")
        return None
    if not path.is_file():
        errors.append(f"{field} executable not found: {path}")
        return None
    if not os.access(path, os.X_OK):
        errors.append(f"{field} is not executable: {path}")
        return None
    return {"path": path, "sha256": _sha256_file(path)}


def _validate_sdk(
    root: Path, raw: str | None, errors: list[str], *, source: str = "explicit"
) -> dict[str, Any] | None:
    if not raw:
        errors.append("missing sdk_root (CLI --sdk-root, environment, or toolchain config); an iPhoneOS SDK is a required local private input")
        return None
    sdk_root = _resolve(root, raw)
    if not _config_path_ok(root, sdk_root, "sdk_root", errors):
        return None
    if not sdk_root.is_dir():
        errors.append(f"sdk_root is not a directory: {sdk_root}")
        return None
    settings_path = sdk_root / "SDKSettings.json"
    if not settings_path.is_file():
        errors.append(f"sdk_root missing SDKSettings.json: {sdk_root}")
        return None
    try:
        settings = json.loads(settings_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - report malformed SDK metadata
        errors.append(f"sdk_root SDKSettings.json is not valid JSON: {exc}")
        return None
    if not isinstance(settings, dict):
        errors.append("sdk_root SDKSettings.json root must be an object")
        return None
    canonical = settings.get("CanonicalName")
    version = settings.get("Version")
    if not isinstance(canonical, str) or "iphoneos" not in canonical.lower() or "simulator" in canonical.lower():
        errors.append(f"sdk_root is not an iPhoneOS device SDK (CanonicalName={canonical!r})")
    if not isinstance(version, str) or not OS_VERSION_RE.fullmatch(version):
        errors.append(f"sdk_root SDKSettings.json has invalid Version: {version!r}")
    include_dir = (sdk_root / "usr" / "include").resolve()
    libsystem = (sdk_root / "usr" / "lib" / "libSystem.tbd").resolve()
    try:
        include_dir.relative_to(sdk_root)
    except ValueError:
        errors.append("sdk_root usr/include escapes the SDK root")
        return None
    try:
        libsystem.relative_to(sdk_root)
    except ValueError:
        errors.append("sdk_root usr/lib/libSystem.tbd escapes the SDK root")
        return None
    if not include_dir.is_dir():
        errors.append("sdk_root missing usr/include")
    if not libsystem.is_file():
        errors.append("sdk_root missing usr/lib/libSystem.tbd")
    if errors:
        return None
    return {
        "path": sdk_root,
        "canonical_name": canonical,
        "version": version,
        "source": source,
    }


def _run_capture(
    argv: list[str],
    *,
    tool: str,
    cwd: Path,
    env_extra: dict[str, str] | None = None,
) -> str:
    env = dict(TOOL_ENV)
    if env_extra:
        env.update(env_extra)
    try:
        cp = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True)
    except OSError as exc:
        raise UserlandBuildError(f"failed to execute {tool}: {exc}") from exc
    if cp.returncode != 0:
        detail = (cp.stderr or cp.stdout).strip()
        if len(detail) > 400:
            detail = detail[:400] + "..."
        raise UserlandBuildError(f"{tool} failed (rc={cp.returncode}): {detail}")
    return cp.stdout.strip()


def resolve_toolchain(
    root: Path,
    *,
    config_path: str | None = None,
    cli: dict[str, str | None] | None = None,
    env: dict[str, str] | None = None,
    platform_system: str | None = None,
) -> tuple[dict[str, Any] | None, list[str]]:
    """Resolve explicit or macOS xcrun/Xcode toolchain configuration.

    Explicit mode requires clang, ld64_lld, ldid and sdk_root from CLI/env/
    gitignored config. Xcode mode (--xcode-sdk or mode="xcode") is only valid
    on macOS and discovers the iPhoneOS SDK, clang and linker via an explicit
    or default /usr/bin/xcrun; ldid is still supplied explicitly (pinned
    macOS binary). Neither mode searches PATH.
    """
    errors: list[str] = []
    env_map = os.environ if env is None else env
    cli_map = cli or {}

    configured_path = config_path or env_map.get(ENV_CONFIG)
    explicit_config = configured_path is not None
    if configured_path:
        cfg_file = _resolve(root, configured_path)
    else:
        cfg_file = root / DEFAULT_CONFIG_REL

    config: dict[str, str] = {}
    if cfg_file.is_file():
        if not _config_path_ok(root, cfg_file, "toolchain config", errors):
            return None, errors
        data = _load_toml(cfg_file, "toolchain config", errors)
        if data is None:
            return None, errors
        if data.get("schema_version") != 1:
            errors.append("toolchain config: schema_version must be 1")
        unknown = set(data) - CONFIG_KEYS
        if unknown:
            errors.append(f"toolchain config: unknown key(s): {', '.join(sorted(unknown))}")
        if "mode" in data:
            mode_value = data["mode"]
            if not isinstance(mode_value, str) or mode_value not in TOOLCHAIN_MODES:
                errors.append("toolchain config: mode must be 'explicit' or 'xcode'")
            else:
                config["mode"] = mode_value
        for key in ("clang", "ld64_lld", "ldid", "sdk_root", "xcrun"):
            if key in data:
                value = data[key]
                if not isinstance(value, str) or not value.strip():
                    errors.append(f"toolchain config: {key} must be a non-empty string")
                else:
                    config[key] = value
    elif explicit_config:
        errors.append(f"toolchain config not found: {cfg_file}")

    def pick(field: str, cli_key: str, env_key: str) -> str | None:
        if cli_map.get(cli_key):
            return cli_map[cli_key]
        if env_map.get(env_key):
            return env_map[env_key]
        return config.get(field)

    mode = "xcode" if cli_map.get("xcode_sdk") else config.get("mode", "explicit")
    raw_xcrun = (
        cli_map.get("xcrun")
        or env_map.get(ENV_XCRUN)
        or config.get("xcrun")
    )

    if mode == "xcode":
        explicit_other = {
            "clang": (cli_map.get("clang"), env_map.get(ENV_CLANG), config.get("clang")),
            "ld64_lld": (cli_map.get("ld64_lld"), env_map.get(ENV_LD64_LLD), config.get("ld64_lld")),
            "sdk_root": (cli_map.get("sdk_root"), env_map.get(ENV_SDK_ROOT), config.get("sdk_root")),
        }
        for field, values in explicit_other.items():
            if any(values):
                errors.append(
                    f"xcode SDK mode resolves clang/linker/sdk via xcrun; "
                    f"do not also set {field} via CLI, environment or toolchain config"
                )
        host_platform = sys.platform if platform_system is None else platform_system
        if host_platform != "darwin":
            errors.append(
                f"xcode SDK mode requires a macOS (darwin) host; current platform is {host_platform!r}"
            )
        if errors:
            return None, errors

        xcrun_info = _validate_tool(root, "xcrun", raw_xcrun or DEFAULT_XCRUN, errors)
        if xcrun_info is None:
            return None, errors
        env_extra: dict[str, str] = {}
        developer_dir = env_map.get("DEVELOPER_DIR")
        if developer_dir:
            env_extra["DEVELOPER_DIR"] = developer_dir
        xcrun_path = str(xcrun_info["path"])

        def xcrun_query(args: list[str], label: str) -> str | None:
            try:
                return _run_capture(
                    [xcrun_path, *args],
                    tool=f"xcrun {label}",
                    cwd=root,
                    env_extra=env_extra or None,
                )
            except UserlandBuildError as exc:
                errors.append(str(exc))
                return None

        sdk_raw = xcrun_query(["--sdk", XCODE_SDK_NAME, "--show-sdk-path"], "--show-sdk-path")
        clang_raw = xcrun_query(["--sdk", XCODE_SDK_NAME, "--find", "clang"], "--find clang")
        ld_raw = xcrun_query(["--sdk", XCODE_SDK_NAME, "--find", "ld"], "--find ld")

        sdk: dict[str, Any] | None = None
        tools: dict[str, Any] = {}
        if sdk_raw is not None:
            if not Path(sdk_raw).is_absolute():
                errors.append("xcrun --show-sdk-path returned a non-absolute SDK path")
            else:
                sdk = _validate_sdk(root, sdk_raw, errors, source="xcrun")
        for field, raw_path, label in (
            ("clang", clang_raw, "clang"),
            ("ld64_lld", ld_raw, "ld"),
        ):
            if raw_path is None:
                continue
            if not Path(raw_path).is_absolute():
                errors.append(f"xcrun --find {label} returned a non-absolute path")
                continue
            resolved_tool = _validate_tool(root, field, raw_path, errors)
            if resolved_tool is not None:
                resolved_tool["name"] = "xcode-ld" if field == "ld64_lld" else field
                tools[field] = resolved_tool
        raw_ldid = pick("ldid", "ldid", ENV_LDID)
        ldid_resolved = _validate_tool(root, "ldid", raw_ldid, errors)
        if ldid_resolved is not None:
            ldid_resolved["name"] = "ldid"
            tools["ldid"] = ldid_resolved
        if errors or sdk is None or any(field not in tools for field in ("clang", "ld64_lld", "ldid")):
            return None, errors
        return {
            "tools": tools,
            "sdk": sdk,
            "mode": "xcode",
            "linker": "xcode-ld",
            "xcrun": xcrun_info,
        }, []

    if raw_xcrun:
        errors.append("xcrun is only valid in xcode SDK mode (--xcode-sdk or mode = \"xcode\")")

    raw_tools = {
        "clang": pick("clang", "clang", ENV_CLANG),
        "ld64_lld": pick("ld64_lld", "ld64_lld", ENV_LD64_LLD),
        "ldid": pick("ldid", "ldid", ENV_LDID),
    }
    raw_sdk = pick("sdk_root", "sdk_root", ENV_SDK_ROOT)

    if not cfg_file.is_file() and not explicit_config and not all(raw_tools.values()) and not raw_sdk:
        errors.append(
            f"toolchain config not found: {DEFAULT_CONFIG_REL} "
            "(provide --toolchain-config or explicit --clang/--ld64-lld/--ldid/--sdk-root, "
            "or use --xcode-sdk on macOS); an iPhoneOS SDK is a required local private input"
        )

    tools = {}
    for field, raw in raw_tools.items():
        resolved = _validate_tool(root, field, raw, errors)
        if resolved is not None:
            resolved["name"] = field
            tools[field] = resolved
    sdk = _validate_sdk(root, raw_sdk, errors, source="explicit")

    if errors or sdk is None or any(field not in tools for field in ("clang", "ld64_lld", "ldid")):
        return None, errors
    return {
        "tools": tools,
        "sdk": sdk,
        "mode": "explicit",
        "linker": "ld64.lld",
        "xcrun": None,
    }, []


def _validate_repo_entry(
    root: Path,
    value: object,
    *,
    suffixes: tuple[str, ...] | None = None,
    expect_dir: bool = False,
) -> tuple[str, Path] | None:
    if not isinstance(value, str) or not value.strip():
        return None
    if "\x00" in value or "\\" in value:
        return None
    rel_path = Path(value)
    if rel_path.is_absolute() or any(part in (".", "..") for part in rel_path.parts):
        return None
    if rel_path.parts[0] == "inputs" or rel_path.name in ("device.lock.toml", "firmware.lock.toml"):
        return None
    resolved = (root / rel_path).resolve()
    rel = _relative_to_root(root, resolved)
    if rel is None:
        return None
    if expect_dir:
        if not resolved.is_dir():
            return None
    else:
        if suffixes is not None and resolved.suffix not in suffixes:
            return None
        if not resolved.is_file():
            return None
    return rel, resolved


def _validate_relative_output(value: object, where: str) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    if "\x00" in value or "\\" in value:
        return None
    parts = value.split("/")
    if any(part in ("", ".", "..") or not OUTPUT_PART_RE.fullmatch(part) for part in parts):
        return None
    return value


def _validate_plist_value(value: Any, where: str) -> bool:
    if type(value) is bool:
        return True
    if type(value) is int:
        return -(1 << 63) <= value <= (1 << 63) - 1
    if type(value) is float:
        return math.isfinite(value)
    if type(value) is str:
        return "\x00" not in value
    if type(value) is list:
        return all(_validate_plist_value(item, where) for item in value)
    if type(value) is dict:
        return all(type(key) is str and key and "\x00" not in key and _validate_plist_value(item, where) for key, item in value.items())
    return False


def _validate_flags(value: object, where: str, forbidden: set[str], errors: list[str]) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        errors.append(f"{where} must be a list of strings")
        return []
    result: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item or any(ord(ch) < 0x20 for ch in item):
            errors.append(f"{where}[{index}] must be a non-empty string without control characters")
            continue
        if item in forbidden:
            errors.append(f"{where}[{index}] must not override framework-controlled flag {item!r}")
            continue
        result.append(item)
    return result


def load_manifest(root: Path, manifest_path: Path) -> tuple[list[dict[str, Any]] | None, list[str]]:
    errors: list[str] = []
    if not manifest_path.is_file():
        errors.append(f"target manifest not found: {manifest_path}")
        return None, errors
    try:
        data = tomllib.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - report parse error
        errors.append(f"invalid TOML target manifest: {exc}")
        return None, errors
    if not isinstance(data, dict):
        errors.append("invalid target manifest root")
        return None, errors
    if data.get("schema_version") != 1:
        errors.append("target manifest: schema_version must be 1")
    unknown_top = set(data) - {"schema_version", "target"}
    if unknown_top:
        errors.append(f"target manifest: unknown top-level key(s): {', '.join(sorted(unknown_top))}")
    raw_targets = data.get("target", [])
    if not isinstance(raw_targets, list) or not raw_targets:
        errors.append("target manifest: [[target]] must be a non-empty array of tables")
        return None, errors

    targets: list[dict[str, Any]] = []
    seen_names: set[str] = set()
    seen_outputs: set[str] = set()
    for index, raw in enumerate(raw_targets):
        where = f"target[{index}]"
        if not isinstance(raw, dict):
            errors.append(f"{where}: must be a table")
            continue
        unknown = set(raw) - TARGET_KEYS
        if unknown:
            errors.append(f"{where}: unknown key(s): {', '.join(sorted(unknown))}")
        name = raw.get("name")
        if not isinstance(name, str) or not ID_RE.fullmatch(name):
            errors.append(f"{where}: name must be a safe identifier")
            name = f"target[{index}]"
        else:
            if name in seen_names:
                errors.append(f"{where}: duplicate target name {name!r}")
            seen_names.add(name)
        where = f"target[{name}]"
        kind = raw.get("kind")
        if kind not in TARGET_KINDS:
            errors.append(f"{where}: kind must be 'executable' or 'dylib'")
        raw_sources = raw.get("sources")
        sources: list[tuple[str, Path]] = []
        if not isinstance(raw_sources, list) or not raw_sources:
            errors.append(f"{where}: sources must be a non-empty list")
        else:
            seen_sources: set[str] = set()
            for src_index, src in enumerate(raw_sources):
                validated = _validate_repo_entry(root, src, suffixes=SOURCE_SUFFIXES)
                if validated is None:
                    errors.append(
                        f"{where}.sources[{src_index}] must be a tracked source file "
                        f"({', '.join(SOURCE_SUFFIXES)}) inside the repository; prebuilt binaries and private inputs are rejected"
                    )
                    continue
                rel_src, abs_src = validated
                if rel_src in seen_sources:
                    errors.append(f"{where}: duplicate source {rel_src}")
                    continue
                seen_sources.add(rel_src)
                sources.append((rel_src, abs_src))
        raw_includes = raw.get("include_dirs", [])
        include_dirs: list[str] = []
        if not isinstance(raw_includes, list):
            errors.append(f"{where}: include_dirs must be a list")
        else:
            for inc_index, inc in enumerate(raw_includes):
                validated = _validate_repo_entry(root, inc, expect_dir=True)
                if validated is None:
                    errors.append(f"{where}.include_dirs[{inc_index}] must be a public repository directory")
                    continue
                rel_inc, _abs_inc = validated
                if rel_inc in include_dirs:
                    errors.append(f"{where}: duplicate include dir {rel_inc}")
                    continue
                include_dirs.append(rel_inc)
        cflags = _validate_flags(raw.get("cflags"), f"{where}.cflags", CFLAGS_FORBIDDEN, errors)
        ldflags = _validate_flags(raw.get("ldflags"), f"{where}.ldflags", LDFLAGS_FORBIDDEN, errors)
        entitlements_rel: str | None = None
        entitlements_sha: str | None = None
        entitlements_abs: Path | None = None
        entitlements_obj: dict[str, Any] | None = None
        if "entitlements" in raw:
            validated = _validate_repo_entry(root, raw.get("entitlements"))
            if validated is None:
                errors.append(f"{where}.entitlements must be a public repository plist file")
            else:
                entitlements_rel, entitlements_abs = validated
                try:
                    plist_bytes = entitlements_abs.read_bytes()
                    plist_obj = plistlib.loads(plist_bytes)
                except Exception as exc:  # noqa: BLE001 - report malformed entitlements
                    errors.append(f"{where}.entitlements is not a valid plist: {exc}")
                else:
                    if not isinstance(plist_obj, dict) or not plist_obj:
                        errors.append(f"{where}.entitlements plist root must be a non-empty dictionary")
                    elif not _validate_plist_value(plist_obj, f"{where}.entitlements"):
                        errors.append(f"{where}.entitlements contains unsupported plist value types")
                    else:
                        entitlements_sha = _sha256_bytes(plist_bytes)
                        entitlements_obj = plist_obj
        output = _validate_relative_output(raw.get("output"), f"{where}.output")
        if output is None:
            errors.append(f"{where}.output must be a safe relative path")
        else:
            if output in seen_outputs:
                errors.append(f"{where}: duplicate output path {output}")
            seen_outputs.add(output)
            if kind == "dylib" and not output.endswith(".dylib"):
                errors.append(f"{where}.output for dylib must end with .dylib")
            if kind == "executable" and output.endswith(".dylib"):
                errors.append(f"{where}.output for executable must not end with .dylib")
        install_name = raw.get("install_name")
        if kind == "dylib":
            if not isinstance(install_name, str) or not INSTALL_NAME_RE.fullmatch(install_name) or ".." in install_name.split("/"):
                errors.append(f"{where}.install_name is required for dylib and must be a valid install name")
        elif "install_name" in raw:
            errors.append(f"{where}.install_name is only valid for dylib targets")
        sign_identifier: str | None = None
        if "sign_identifier" in raw:
            value = raw.get("sign_identifier")
            if not isinstance(value, str) or not SIGN_IDENTIFIER_RE.fullmatch(value):
                errors.append(f"{where}.sign_identifier must be a safe signing identifier")
            else:
                sign_identifier = value
        if output is not None and isinstance(name, str):
            targets.append(
                {
                    "name": name,
                    "kind": kind,
                    "sources": sources,
                    "include_dirs": include_dirs,
                    "cflags": cflags,
                    "ldflags": ldflags,
                    "entitlements_rel": entitlements_rel,
                    "entitlements_sha256": entitlements_sha,
                    "entitlements_abs": entitlements_abs,
                    "entitlements_obj": entitlements_obj,
                    "output": output,
                    "install_name": install_name if kind == "dylib" else None,
                    "sign_identifier": sign_identifier,
                }
            )
    if errors:
        return None, errors
    targets.sort(key=lambda item: item["name"])
    return targets, []


def parse_macho(data: bytes, where: str) -> dict[str, Any]:
    if len(data) < 32 or data[:4] != MACHO_MAGIC_64_LE:
        raise UserlandBuildError(f"{where}: not a thin 64-bit little-endian Mach-O")
    magic, cputype, cpusubtype, filetype, ncmds, sizeofcmds, flags, reserved = struct.unpack_from("<IIIIIIII", data, 0)
    if magic != 0xFEEDFACF:
        raise UserlandBuildError(f"{where}: invalid Mach-O magic")
    if cputype != CPU_TYPE_ARM64:
        raise UserlandBuildError(f"{where}: unexpected Mach-O cputype 0x{cputype:x}")
    cmds_end = 32 + sizeofcmds
    if cmds_end > len(data):
        raise UserlandBuildError(f"{where}: Mach-O load commands exceed file size")
    commands: list[tuple[int, int, int]] = []
    offset = 32
    for _ in range(ncmds):
        if offset + 8 > cmds_end:
            raise UserlandBuildError(f"{where}: truncated Mach-O load command")
        cmd, cmdsize = struct.unpack_from("<II", data, offset)
        if cmdsize < 8 or cmdsize % 4 != 0 or offset + cmdsize > cmds_end:
            raise UserlandBuildError(f"{where}: invalid Mach-O load command size")
        commands.append((cmd, offset, cmdsize))
        offset += cmdsize
    if offset != cmds_end:
        raise UserlandBuildError(f"{where}: Mach-O sizeofcmds does not match load commands")
    return {
        "cputype": cputype,
        "cpusubtype": cpusubtype,
        "filetype": filetype,
        "ncmds": ncmds,
        "sizeofcmds": sizeofcmds,
        "commands": commands,
    }


def validate_macho_target(info: dict[str, Any], where: str, target_arch: str) -> None:
    """Validate CPU subtype matches the pinned arm64/arm64e target."""
    expected = CPU_SUBTYPE_ARM64E if target_arch == "arm64e" else CPU_SUBTYPE_ARM64_ALL
    actual = info["cpusubtype"] & CPU_SUBTYPE_MASK
    if actual != expected:
        raise UserlandBuildError(
            f"{where}: unexpected Mach-O cpusubtype 0x{info['cpusubtype']:x} "
            f"for target_arch {target_arch}"
        )


def code_signature_info(data: bytes, where: str) -> dict[str, int] | None:
    info = parse_macho(data, where)
    found: list[dict[str, int]] = []
    for cmd, offset, cmdsize in info["commands"]:
        if cmd != LC_CODE_SIGNATURE:
            continue
        if cmdsize < 16:
            raise UserlandBuildError(f"{where}: LC_CODE_SIGNATURE command is too small")
        dataoff, datasize = struct.unpack_from("<II", data, offset + 8)
        if datasize == 0 or dataoff > len(data) or datasize > len(data) - dataoff:
            raise UserlandBuildError(f"{where}: LC_CODE_SIGNATURE range is outside the file")
        found.append({"dataoff": dataoff, "datasize": datasize})
    if len(found) > 1:
        raise UserlandBuildError(f"{where}: duplicate LC_CODE_SIGNATURE commands")
    return found[0] if found else None


def parse_code_signature(
    data: bytes,
    where: str,
    *,
    entitlements_obj: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Validate LC_CODE_SIGNATURE, adhoc CodeDirectory and embedded entitlements.

    Returns None when no LC_CODE_SIGNATURE is present so the build loop keeps
    its single explicit no-signature guard. Raises on malformed signatures,
    missing CS_ADHOC flags or entitlements mismatch.
    """
    sig = code_signature_info(data, where)
    if sig is None:
        return None
    dataoff = sig["dataoff"]
    datasize = sig["datasize"]
    blob = data[dataoff : dataoff + datasize]
    if len(blob) < 12:
        raise UserlandBuildError(f"{where}: code signature superblob is truncated")
    magic, length, count = struct.unpack_from(">III", blob, 0)
    if magic != CSMAGIC_EMBEDDED_SIGNATURE:
        raise UserlandBuildError(f"{where}: invalid code signature superblob magic 0x{magic:08x}")
    if length < 12 or length > len(blob):
        raise UserlandBuildError(f"{where}: code signature superblob length is outside LC_CODE_SIGNATURE")
    if count == 0 or count > (length - 12) // 8:
        raise UserlandBuildError(f"{where}: invalid code signature superblob slot count {count}")
    slots: dict[int, tuple[int, int, int]] = {}
    for index in range(count):
        slot_type, offset = struct.unpack_from(">II", blob, 12 + 8 * index)
        if offset < 12 + 8 * count or offset + 8 > length:
            raise UserlandBuildError(f"{where}: code signature slot {slot_type} offset is outside the superblob")
        blob_magic, blob_length = struct.unpack_from(">II", blob, offset)
        if blob_length < 8 or offset + blob_length > length:
            raise UserlandBuildError(f"{where}: code signature slot {slot_type} blob is truncated")
        if slot_type in slots:
            raise UserlandBuildError(f"{where}: duplicate code signature slot {slot_type}")
        slots[slot_type] = (offset, blob_magic, blob_length)
    cd_slot = slots.get(CSSLOT_CODEDIRECTORY)
    if cd_slot is None:
        raise UserlandBuildError(f"{where}: code signature missing CodeDirectory slot")
    cd_offset, cd_magic, cd_length = cd_slot
    if cd_magic != CSMAGIC_CODEDIRECTORY:
        raise UserlandBuildError(f"{where}: invalid CodeDirectory magic 0x{cd_magic:08x}")
    if cd_length < 44:
        raise UserlandBuildError(f"{where}: CodeDirectory blob is too small")
    flags = struct.unpack_from(">I", blob, cd_offset + 12)[0]
    if not flags & CS_ADHOC:
        raise UserlandBuildError(
            f"{where}: CodeDirectory flags 0x{flags:x} do not include adhoc (CS_ADHOC 0x2)"
        )
    ident_offset = struct.unpack_from(">I", blob, cd_offset + 20)[0]
    identifier: str | None = None
    if ident_offset != 0:
        if ident_offset >= cd_length:
            raise UserlandBuildError(f"{where}: CodeDirectory identifier offset is outside the blob")
        ident_start = cd_offset + ident_offset
        ident_end = blob.find(b"\x00", ident_start, cd_offset + cd_length)
        if ident_end < 0:
            raise UserlandBuildError(f"{where}: CodeDirectory identifier is not NUL-terminated")
        try:
            identifier = blob[ident_start:ident_end].decode("utf-8")
        except UnicodeDecodeError as exc:
            raise UserlandBuildError(f"{where}: CodeDirectory identifier is not valid UTF-8") from exc
        if not identifier:
            raise UserlandBuildError(f"{where}: CodeDirectory identifier is empty")
    ent_payload: bytes | None = None
    ent_slot = slots.get(CSSLOT_ENTITLEMENTS)
    if entitlements_obj is not None:
        if ent_slot is None:
            raise UserlandBuildError(f"{where}: entitlements requested but no embedded entitlements slot")
        ent_offset, ent_magic, ent_length = ent_slot
        if ent_magic != CSMAGIC_EMBEDDED_ENTITLEMENTS:
            raise UserlandBuildError(f"{where}: invalid embedded entitlements magic 0x{ent_magic:08x}")
        ent_payload = blob[ent_offset + 8 : ent_offset + ent_length]
        try:
            embedded_obj = plistlib.loads(ent_payload)
        except Exception as exc:  # noqa: BLE001 - report malformed embedded entitlements
            raise UserlandBuildError(f"{where}: embedded entitlements is not a valid plist: {exc}") from exc
        if not isinstance(embedded_obj, dict) or embedded_obj != entitlements_obj:
            raise UserlandBuildError(f"{where}: embedded entitlements do not match the source plist")
    elif ent_slot is not None:
        raise UserlandBuildError(f"{where}: unexpected embedded entitlements for target without entitlements")
    return {
        "dataoff": dataoff,
        "datasize": datasize,
        "superblob_length": length,
        "code_directory_flags": flags,
        "adhoc": True,
        "identifier": identifier,
        "embedded_entitlements_sha256": _sha256_bytes(ent_payload) if ent_payload is not None else None,
    }


def _run_tool(argv: list[str], *, tool: str, cwd: Path) -> None:
    try:
        cp = subprocess.run(
            argv,
            cwd=cwd,
            env=TOOL_ENV,
            capture_output=True,
            text=True,
        )
    except OSError as exc:
        raise UserlandBuildError(f"failed to execute {tool}: {exc}") from exc
    if cp.returncode != 0:
        detail = (cp.stderr or cp.stdout).strip()
        if len(detail) > 400:
            detail = detail[:400] + "..."
        raise UserlandBuildError(f"{tool} failed (rc={cp.returncode}): {detail}")


def _read_version(root: Path, version: str | None, errors: list[str]) -> str | None:
    if version is None:
        version_path = root / "VERSION"
        if not version_path.is_file():
            errors.append(f"missing VERSION file: {version_path}")
            return None
        version = version_path.read_text(encoding="utf-8").strip()
    if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
        errors.append(f"invalid version: {version!r}")
        return None
    return version


def _validate_output_path(root: Path, output: Path, errors: list[str]) -> bool:
    if output.exists() and (output.is_symlink() or not output.is_dir()):
        errors.append(f"output path is not a directory: {output}")
        return False
    rel = _relative_to_root(root, output)
    if rel is not None:
        parts = rel.split("/")
        if parts[0] != "artifacts" or rel == "artifacts":
            errors.append(f"output must be under gitignored artifacts/ (or outside the repository): {rel}")
            return False
    if output == root or output == root / "artifacts":
        errors.append("output must be a dedicated subdirectory, not the repository root or artifacts root")
        return False
    return True


def build_userland(
    root: Path,
    *,
    manifest_path: Path,
    output: Path,
    version: str | None = None,
    config_path: str | None = None,
    cli: dict[str, str | None] | None = None,
    env: dict[str, str] | None = None,
    platform_system: str | None = None,
) -> dict[str, Any]:
    errors: list[str] = []
    pins, pin_errors = load_pins(root)
    errors.extend(pin_errors)
    toolchain, tc_errors = resolve_toolchain(
        root, config_path=config_path, cli=cli, env=env, platform_system=platform_system
    )
    errors.extend(tc_errors)
    version_text = _read_version(root, version, errors)
    output_ok = _validate_output_path(root, output, errors)
    targets, manifest_errors = load_manifest(root, manifest_path)
    errors.extend(manifest_errors)
    if errors or pins is None or toolchain is None or targets is None or version_text is None or not output_ok:
        raise UserlandBuildError("\n".join(errors) if errors else "build validation failed")

    output.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".raphael-userland-", dir=str(output.parent)))
    published = False
    try:
        manifest_targets: list[dict[str, Any]] = []
        for target in targets:
            name = target["name"]
            out_path = stage / target["output"]
            out_path.parent.mkdir(parents=True, exist_ok=True)
            obj_dir = stage / ".obj" / name
            obj_dir.mkdir(parents=True, exist_ok=True)
            objects: list[Path] = []
            for index, (_rel_src, abs_src) in enumerate(target["sources"]):
                obj_path = obj_dir / f"{index:03d}.o"
                cmd = [
                    str(toolchain["tools"]["clang"]["path"]),
                    f"--target={pins['target_triple']}",
                    "-isysroot",
                    str(toolchain["sdk"]["path"]),
                    f"-miphoneos-version-min={pins['min_os_version']}",
                ]
                if abs_src.suffix == ".c":
                    cmd += ["-std=c11"]
                cmd += [
                    "-O2",
                    "-fPIC",
                    "-fno-ident",
                    f"-ffile-prefix-map={root.resolve()}=.",
                    f"-fdebug-compilation-dir=.",
                ]
                cmd += target["cflags"]
                cmd += [f"-I{inc}" for inc in target["include_dirs"]]
                cmd += ["-c", abs_src.relative_to(root.resolve()).as_posix(), "-o", str(obj_path)]
                _run_tool(cmd, tool="clang", cwd=root)
                if not obj_path.is_file():
                    raise UserlandBuildError(f"clang did not produce object for {name}")
                objects.append(obj_path)

            link_cmd = [
                str(toolchain["tools"]["ld64_lld"]["path"]),
                "-arch",
                pins["target_arch"],
                "-platform_version",
                "ios",
                pins["min_os_version"],
                toolchain["sdk"]["version"],
                "-syslibroot",
                str(toolchain["sdk"]["path"]),
                "-o",
                str(out_path),
            ]
            if target["kind"] == "dylib":
                link_cmd += ["-dylib", "-install_name", target["install_name"]]
            else:
                link_cmd += ["-e", "_main"]
            link_cmd += [*target["ldflags"], *[str(obj) for obj in objects], "-lSystem"]
            linker_name = toolchain["linker"]
            _run_tool(link_cmd, tool=linker_name, cwd=root)
            if not out_path.is_file():
                raise UserlandBuildError(f"{linker_name} did not produce output for {name}")
            unsigned_bytes = out_path.read_bytes()
            unsigned_info = parse_macho(unsigned_bytes, f"{target['output']} (unsigned)")
            validate_macho_target(unsigned_info, f"{target['output']} (unsigned)", pins["target_arch"])
            expected_type = TARGET_KINDS.get(target["kind"])
            if expected_type is None or unsigned_info["filetype"] != expected_type:
                raise UserlandBuildError(
                    f"{name}: unexpected Mach-O filetype {unsigned_info['filetype']} for {target['kind']}"
                )

            ldid_cmd = [
                str(toolchain["tools"]["ldid"]["path"]),
                *pins["signing_flags"],
            ]
            if target["sign_identifier"] is not None:
                ldid_cmd.append(f"-I{target['sign_identifier']}")
            if target["entitlements_abs"] is not None:
                ldid_cmd.append(f"-S{target['entitlements_abs']}")
            else:
                ldid_cmd.append("-S")
            ldid_cmd.append(str(out_path))
            _run_tool(ldid_cmd, tool="ldid", cwd=root)
            signed_bytes = out_path.read_bytes()
            signed_info = parse_macho(signed_bytes, f"{target['output']} (signed)")
            validate_macho_target(signed_info, f"{target['output']} (signed)", pins["target_arch"])
            if signed_info["filetype"] != expected_type:
                raise UserlandBuildError(
                    f"{name}: ldid changed Mach-O filetype to {signed_info['filetype']}"
                )
            signature = parse_code_signature(
                signed_bytes,
                f"{target['output']} (signed)",
                entitlements_obj=target["entitlements_obj"],
            )
            if signature is None:
                raise UserlandBuildError(
                    f"{name}: ldid returned success but no valid LC_CODE_SIGNATURE is present"
                )
            if (
                target["sign_identifier"] is not None
                and signature["identifier"] != target["sign_identifier"]
            ):
                raise UserlandBuildError(
                    f"{name}: ldid signature identifier does not match sign_identifier"
                )
            manifest_targets.append(
                {
                    "name": name,
                    "kind": target["kind"],
                    "output": target["output"],
                    "size": len(signed_bytes),
                    "sha256": _sha256_bytes(signed_bytes),
                    "install_name": target["install_name"],
                    "sign_identifier": target["sign_identifier"],
                    "macho": {
                        "cputype": signed_info["cputype"],
                        "cpusubtype": signed_info["cpusubtype"],
                        "filetype": signed_info["filetype"],
                    },
                    "sources": [
                        {"path": rel_src, "sha256": _sha256_file(abs_src)}
                        for rel_src, abs_src in target["sources"]
                    ],
                    "entitlements": (
                        {
                            "path": target["entitlements_rel"],
                            "sha256": target["entitlements_sha256"],
                        }
                        if target["entitlements_rel"] is not None
                        else None
                    ),
                    "signature": {
                        "type": "ldid-adhoc",
                        "flags": list(pins["signing_flags"]),
                        "unsigned_sha256": _sha256_bytes(unsigned_bytes),
                        "signed_sha256": _sha256_bytes(signed_bytes),
                        "code_signature": signature,
                    },
                }
            )

        manifest = {
            "schema_version": MANIFEST_SCHEMA_VERSION,
            "project_version": version_text,
            "target": {
                "triple": pins["target_triple"],
                "arch": pins["target_arch"],
                "min_os_version": pins["min_os_version"],
                "sdk": {
                    "canonical_name": toolchain["sdk"]["canonical_name"],
                    "version": toolchain["sdk"]["version"],
                },
            },
            "pins": {
                "tooling_sha256": pins["tooling_sha256"],
                "gpu_userland_sha256": pins["gpu_userland_sha256"],
            },
            "toolchain": {
                "mode": toolchain["mode"],
                "compiler": "clang",
                "compiler_sha256": toolchain["tools"]["clang"]["sha256"],
                "linker": toolchain["linker"],
                "linker_sha256": toolchain["tools"]["ld64_lld"]["sha256"],
                "signer": "ldid",
                "signer_sha256": toolchain["tools"]["ldid"]["sha256"],
                "xcrun_sha256": (
                    toolchain["xcrun"]["sha256"]
                    if toolchain.get("xcrun") is not None
                    else None
                ),
                "signing_flags": list(pins["signing_flags"]),
                "prebuilt_target_binaries_allowed": False,
            },
            "targets": sorted(manifest_targets, key=lambda item: item["name"]),
        }
        manifest_bytes = (
            json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        ).encode("utf-8")
        (stage / "manifest.json").write_bytes(manifest_bytes)
        shutil.rmtree(stage / ".obj")
        if output.exists():
            shutil.rmtree(output)
        os.replace(stage, output)
        published = True
        return manifest
    finally:
        if not published and stage.exists():
            shutil.rmtree(stage, ignore_errors=True)


def verify_userland_output(root: Path, output: Path) -> dict[str, Any]:
    """Independently verify a published userland output directory and manifest."""
    manifest_path = output / "manifest.json"
    if not manifest_path.is_file():
        raise UserlandBuildError(f"manifest not found: {manifest_path}")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - report malformed manifest
        raise UserlandBuildError(f"invalid manifest.json: {exc}") from exc
    if not isinstance(manifest, dict):
        raise UserlandBuildError("manifest.json root must be an object")
    if manifest.get("schema_version") != MANIFEST_SCHEMA_VERSION:
        raise UserlandBuildError("manifest.json schema_version must be 1")
    version = manifest.get("project_version")
    if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
        raise UserlandBuildError("manifest.json has invalid project_version")
    target_cfg = manifest.get("target")
    if not isinstance(target_cfg, dict):
        raise UserlandBuildError("manifest.json missing target object")
    triple = target_cfg.get("triple")
    arch = target_cfg.get("arch")
    min_os = target_cfg.get("min_os_version")
    sdk_cfg = target_cfg.get("sdk")
    if not isinstance(triple, str) or not TARGET_TRIPLE_RE.fullmatch(triple):
        raise UserlandBuildError("manifest.json has invalid target.triple")
    if arch not in {"arm64", "arm64e"} or not triple.startswith(f"{arch}-"):
        raise UserlandBuildError("manifest.json target.arch does not match target.triple")
    if not isinstance(min_os, str) or not OS_VERSION_RE.fullmatch(min_os):
        raise UserlandBuildError("manifest.json has invalid target.min_os_version")
    if not isinstance(sdk_cfg, dict):
        raise UserlandBuildError("manifest.json missing target.sdk")
    canonical = sdk_cfg.get("canonical_name")
    sdk_version = sdk_cfg.get("version")
    if (
        not isinstance(canonical, str)
        or "iphoneos" not in canonical.lower()
        or "simulator" in canonical.lower()
        or not isinstance(sdk_version, str)
        or not OS_VERSION_RE.fullmatch(sdk_version)
    ):
        raise UserlandBuildError("manifest.json target.sdk is not an iPhoneOS SDK identity")
    pins, pin_errors = load_pins(root)
    if pin_errors or pins is None:
        raise UserlandBuildError("\n".join(pin_errors) if pin_errors else "pin validation failed")
    pins_cfg = manifest.get("pins")
    if not isinstance(pins_cfg, dict):
        raise UserlandBuildError("manifest.json missing pins object")
    if pins_cfg.get("tooling_sha256") != pins["tooling_sha256"]:
        raise UserlandBuildError("manifest.json tooling pin hash does not match pins/tooling.toml")
    if pins_cfg.get("gpu_userland_sha256") != pins["gpu_userland_sha256"]:
        raise UserlandBuildError("manifest.json gpu-userland pin hash does not match pins/gpu-userland.toml")
    toolchain_cfg = manifest.get("toolchain")
    if not isinstance(toolchain_cfg, dict):
        raise UserlandBuildError("manifest.json missing toolchain object")
    if toolchain_cfg.get("mode") not in TOOLCHAIN_MODES:
        raise UserlandBuildError("manifest.json toolchain.mode is invalid")
    expected_linker = "ld64.lld" if toolchain_cfg["mode"] == "explicit" else "xcode-ld"
    if toolchain_cfg.get("linker") != expected_linker:
        raise UserlandBuildError("manifest.json toolchain.linker does not match mode")
    if toolchain_cfg.get("compiler") != "clang" or toolchain_cfg.get("signer") != "ldid":
        raise UserlandBuildError("manifest.json toolchain compiler/signer mismatch")
    for key in ("compiler_sha256", "linker_sha256", "signer_sha256"):
        value = toolchain_cfg.get(key)
        if not isinstance(value, str) or not SHA256_RE.fullmatch(value):
            raise UserlandBuildError(f"manifest.json toolchain.{key} is invalid")
    if toolchain_cfg["mode"] == "xcode":
        xcrun_sha = toolchain_cfg.get("xcrun_sha256")
        if not isinstance(xcrun_sha, str) or not SHA256_RE.fullmatch(xcrun_sha):
            raise UserlandBuildError("manifest.json toolchain.xcrun_sha256 is required in xcode mode")
    if toolchain_cfg.get("signing_flags") != SIGNING_FLAGS:
        raise UserlandBuildError("manifest.json signing_flags must be exactly ['-Cadhoc']")
    if toolchain_cfg.get("prebuilt_target_binaries_allowed") is not False:
        raise UserlandBuildError("manifest.json prebuilt_target_binaries_allowed must be false")
    raw_targets = manifest.get("targets")
    if not isinstance(raw_targets, list) or not raw_targets:
        raise UserlandBuildError("manifest.json targets must be a non-empty list")
    seen_names: set[str] = set()
    seen_outputs: set[str] = set()
    verified: list[dict[str, Any]] = []
    for index, item in enumerate(raw_targets):
        where = f"manifest target[{index}]"
        if not isinstance(item, dict):
            raise UserlandBuildError(f"{where}: must be an object")
        name = item.get("name")
        if not isinstance(name, str) or not ID_RE.fullmatch(name) or name in seen_names:
            raise UserlandBuildError(f"{where}: invalid or duplicate name")
        seen_names.add(name)
        where = f"manifest target[{name}]"
        kind = item.get("kind")
        if kind not in TARGET_KINDS:
            raise UserlandBuildError(f"{where}: invalid kind")
        rel_output = _validate_relative_output(item.get("output"), f"{where}.output")
        if rel_output is None or rel_output in seen_outputs:
            raise UserlandBuildError(f"{where}: invalid or duplicate output path")
        seen_outputs.add(rel_output)
        art_path = (output / rel_output).resolve()
        try:
            art_path.relative_to(output.resolve())
        except ValueError as exc:
            raise UserlandBuildError(f"{where}: output escapes output directory") from exc
        if not art_path.is_file():
            raise UserlandBuildError(f"{where}: artifact file missing: {rel_output}")
        data = art_path.read_bytes()
        size = item.get("size")
        digest = item.get("sha256")
        if type(size) is not int or size != len(data):
            raise UserlandBuildError(f"{where}: size mismatch")
        if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest) or digest != _sha256_bytes(data):
            raise UserlandBuildError(f"{where}: sha256 mismatch")
        info = parse_macho(data, f"{rel_output} (verify)")
        if info["filetype"] != TARGET_KINDS[kind]:
            raise UserlandBuildError(f"{where}: Mach-O filetype mismatch")
        validate_macho_target(info, f"{rel_output} (verify)", arch)
        macho_cfg = item.get("macho")
        if not isinstance(macho_cfg, dict) or (
            macho_cfg.get("cputype") != info["cputype"]
            or macho_cfg.get("cpusubtype") != info["cpusubtype"]
            or macho_cfg.get("filetype") != info["filetype"]
        ):
            raise UserlandBuildError(f"{where}: manifest macho identity mismatch")
        ent_rel = None
        ent_obj = None
        ent_cfg = item.get("entitlements")
        if ent_cfg is not None:
            if not isinstance(ent_cfg, dict):
                raise UserlandBuildError(f"{where}: invalid entitlements metadata")
            validated_ent = _validate_repo_entry(root, ent_cfg.get("path"))
            if validated_ent is None:
                raise UserlandBuildError(f"{where}: entitlements source path is invalid")
            ent_rel, ent_abs = validated_ent
            ent_bytes = ent_abs.read_bytes()
            if ent_cfg.get("sha256") != _sha256_bytes(ent_bytes):
                raise UserlandBuildError(f"{where}: entitlements source sha256 mismatch")
            try:
                ent_obj = plistlib.loads(ent_bytes)
            except Exception as exc:  # noqa: BLE001
                raise UserlandBuildError(f"{where}: entitlements source is not a valid plist: {exc}") from exc
            if not isinstance(ent_obj, dict) or not ent_obj:
                raise UserlandBuildError(f"{where}: entitlements source must be a non-empty dictionary")
        signature = parse_code_signature(data, f"{rel_output} (verify)", entitlements_obj=ent_obj)
        if signature is None:
            raise UserlandBuildError(f"{where}: missing LC_CODE_SIGNATURE")
        if "sign_identifier" not in item:
            raise UserlandBuildError(f"{where}: missing sign_identifier metadata")
        sign_identifier = item.get("sign_identifier")
        if sign_identifier is not None:
            if not isinstance(sign_identifier, str) or not SIGN_IDENTIFIER_RE.fullmatch(sign_identifier):
                raise UserlandBuildError(f"{where}: invalid manifest sign_identifier")
            if signature["identifier"] != sign_identifier:
                raise UserlandBuildError(
                    f"{where}: code signature identifier does not match manifest sign_identifier"
                )
        sig_cfg = item.get("signature")
        if not isinstance(sig_cfg, dict):
            raise UserlandBuildError(f"{where}: missing signature metadata")
        if sig_cfg.get("type") != "ldid-adhoc" or sig_cfg.get("flags") != SIGNING_FLAGS:
            raise UserlandBuildError(f"{where}: signature metadata does not record ldid -Cadhoc")
        if sig_cfg.get("signed_sha256") != digest:
            raise UserlandBuildError(f"{where}: signed_sha256 mismatch")
        unsigned = sig_cfg.get("unsigned_sha256")
        if not isinstance(unsigned, str) or not SHA256_RE.fullmatch(unsigned) or unsigned == digest:
            raise UserlandBuildError(f"{where}: unsigned_sha256 invalid or identical to signed artifact")
        if sig_cfg.get("code_signature") != signature:
            raise UserlandBuildError(f"{where}: code signature metadata does not match artifact")
        if ent_rel is not None and ent_cfg.get("path") != ent_rel:
            raise UserlandBuildError(f"{where}: entitlements path normalization mismatch")
        sources_cfg = item.get("sources")
        if not isinstance(sources_cfg, list) or not sources_cfg:
            raise UserlandBuildError(f"{where}: sources must be a non-empty list")
        for src_index, src in enumerate(sources_cfg):
            if not isinstance(src, dict):
                raise UserlandBuildError(f"{where}: sources[{src_index}] must be an object")
            validated_src = _validate_repo_entry(root, src.get("path"), suffixes=SOURCE_SUFFIXES)
            if validated_src is None:
                raise UserlandBuildError(f"{where}: source path is invalid")
            _rel_src, src_abs = validated_src
            if src.get("sha256") != _sha256_file(src_abs):
                raise UserlandBuildError(f"{where}: source sha256 mismatch for {_rel_src}")
        verified.append({"name": name, "output": rel_output, "sha256": digest, "size": size})
    return {"ok": True, "targets": verified, "manifest_sha256": _sha256_file(manifest_path)}


def check_userland(
    root: Path,
    *,
    config_path: str | None = None,
    cli: dict[str, str | None] | None = None,
    env: dict[str, str] | None = None,
    platform_system: str | None = None,
) -> list[str]:
    errors: list[str] = []
    _pins, pin_errors = load_pins(root)
    errors.extend(pin_errors)
    _toolchain, tc_errors = resolve_toolchain(
        root, config_path=config_path, cli=cli, env=env, platform_system=platform_system
    )
    errors.extend(tc_errors)
    return errors


def _cli_overrides(args: argparse.Namespace) -> dict[str, str | None]:
    return {
        "clang": args.clang,
        "ld64_lld": args.ld64_lld,
        "ldid": args.ldid,
        "sdk_root": args.sdk_root,
        "xcrun": args.xcrun,
        "xcode_sdk": "1" if args.xcode_sdk else None,
    }


def _add_common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--root", default=str(Path(__file__).resolve().parent.parent))
    parser.add_argument(
        "--toolchain-config",
        default=None,
        help=f"local toolchain TOML config (default: <root>/{DEFAULT_CONFIG_REL}; must be gitignored)",
    )
    parser.add_argument(
        "--xcode-sdk",
        action="store_true",
        help="macOS only: resolve the iPhoneOS SDK, clang and linker via xcrun (plan B)",
    )
    parser.add_argument(
        "--xcrun",
        default=None,
        help=f"xcrun executable for --xcode-sdk (env {ENV_XCRUN}; default {DEFAULT_XCRUN} on macOS)",
    )
    parser.add_argument("--clang", default=None, help=f"clang executable (env {ENV_CLANG})")
    parser.add_argument("--ld64-lld", default=None, help=f"ld64.lld executable (env {ENV_LD64_LLD})")
    parser.add_argument("--ldid", default=None, help=f"ldid executable (env {ENV_LDID})")
    parser.add_argument("--sdk-root", default=None, help=f"iPhoneOS SDK root (env {ENV_SDK_ROOT})")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)
    build_parser = sub.add_parser("build", help="compile, link and sign userland targets")
    _add_common_args(build_parser)
    build_parser.add_argument(
        "--manifest",
        default=None,
        help=f"target manifest TOML (default: <root>/{DEFAULT_MANIFEST_REL})",
    )
    build_parser.add_argument(
        "--output",
        default=None,
        help=f"output directory (default: <root>/{DEFAULT_OUTPUT_REL}/<version>)",
    )
    build_parser.add_argument("--version", default=None, help="project version (default: <root>/VERSION)")
    check_parser = sub.add_parser(
        "check", help="validate pins and explicit or macOS xcode SDK toolchain configuration"
    )
    _add_common_args(check_parser)
    verify_parser = sub.add_parser(
        "verify", help="independently verify a published userland output directory and manifest"
    )
    verify_parser.add_argument("--root", default=str(Path(__file__).resolve().parent.parent))
    verify_parser.add_argument("--output", required=True, help="published userland output directory")

    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    if args.command == "verify":
        output = _resolve(root, args.output)
        try:
            result = verify_userland_output(root, output)
        except UserlandBuildError as exc:
            for line in str(exc).splitlines():
                if line.strip():
                    print(f"FAIL: {line}", file=sys.stderr)
            print("userland verify: FAIL", file=sys.stderr)
            return 1
        for item in result["targets"]:
            print(
                f"OK:   {item['output']} ({item['size']} bytes, sha256 {item['sha256']})"
            )
        print(f"manifest sha256: {result['manifest_sha256']}")
        print(f"userland verify: OK ({len(result['targets'])} target(s))")
        return 0

    cli = _cli_overrides(args)
    if args.command == "check":
        errors = check_userland(root, config_path=args.toolchain_config, cli=cli)
        if errors:
            for err in errors:
                print(f"FAIL: {err}", file=sys.stderr)
            print(f"userland check: FAIL ({len(errors)} error(s))", file=sys.stderr)
            return 1
        print(f"OK:   pins ({TOOLING_PIN} [userland_toolchain])")
        print("OK:   arm64e/iOS toolchain and SDK configuration")
        print("userland check: OK")
        return 0

    manifest = _resolve(root, args.manifest) if args.manifest else root / DEFAULT_MANIFEST_REL
    if args.output:
        output = _resolve(root, args.output)
    else:
        version_preview = args.version
        if version_preview is None and (root / "VERSION").is_file():
            version_preview = (root / "VERSION").read_text(encoding="utf-8").strip()
        output = root / DEFAULT_OUTPUT_REL / (version_preview or "unknown")
    try:
        manifest_obj = build_userland(
            root,
            manifest_path=manifest,
            output=output,
            version=args.version,
            config_path=args.toolchain_config,
            cli=cli,
        )
    except UserlandBuildError as exc:
        for line in str(exc).splitlines():
            if line.strip():
                print(f"FAIL: {line}", file=sys.stderr)
        print("userland build: FAIL", file=sys.stderr)
        return 1
    target_count = len(manifest_obj["targets"])
    print(f"==> userland {manifest_obj['project_version']} -> {output}")
    for item in manifest_obj["targets"]:
        print(f"    {item['kind']:<10} {item['output']} ({item['size']} bytes, sha256 {item['sha256']})")
    print(f"manifest: {output / 'manifest.json'}")
    print(f"userland build: OK ({target_count} target(s))")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
