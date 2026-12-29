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

SIGNING_FLAGS = ["-Cadhoc"]
SOURCE_SUFFIXES = (".c", ".m", ".S", ".s")
TARGET_KINDS = {"executable": 2, "dylib": 6}  # Mach-O MH_EXECUTE/MH_DYLIB
MACHO_MAGIC_64_LE = b"\xcf\xfa\xed\xfe"
LC_CODE_SIGNATURE = 0x1D
CPU_TYPE_ARM64 = 0x0100000C

COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
OS_VERSION_RE = re.compile(r"^\d+\.\d+(?:\.\d+)?$")
TARGET_TRIPLE_RE = re.compile(r"^(arm64|arm64e)-apple-ios(\d+\.\d+)$")
PIN_REF_RE = re.compile(r"^(pins/[A-Za-z0-9_.-]+\.toml)\s+\[([A-Za-z0-9_.-]+)\]$")
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
OUTPUT_PART_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
INSTALL_NAME_RE = re.compile(r"^(?:@rpath/|@executable_path/|@loader_path/|/)[A-Za-z0-9._+/-]+$")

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
    "blocker",
    "blocker_doc",
    "verified_with",
}
CONFIG_KEYS = {"schema_version", "clang", "ld64_lld", "ldid", "sdk_root"}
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


def _validate_sdk(root: Path, raw: str | None, errors: list[str]) -> dict[str, Any] | None:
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
    }


def resolve_toolchain(
    root: Path,
    *,
    config_path: str | None = None,
    cli: dict[str, str | None] | None = None,
    env: dict[str, str] | None = None,
) -> tuple[dict[str, Any] | None, list[str]]:
    """Resolve explicit toolchain/SDK configuration without PATH discovery."""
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
        for key in ("clang", "ld64_lld", "ldid", "sdk_root"):
            if key in data:
                value = data[key]
                if not isinstance(value, str) or not value.strip():
                    errors.append(f"toolchain config: {key} must be a non-empty string")
                else:
                    config[key] = value
    elif explicit_config:
        errors.append(f"toolchain config not found: {cfg_file}")
    else:
        # The default config is optional only if every value is supplied explicitly.
        pass

    def pick(field: str, cli_key: str, env_key: str) -> str | None:
        if cli_map.get(cli_key):
            return cli_map[cli_key]
        if env_map.get(env_key):
            return env_map[env_key]
        return config.get(field)

    raw_tools = {
        "clang": pick("clang", "clang", ENV_CLANG),
        "ld64_lld": pick("ld64_lld", "ld64_lld", ENV_LD64_LLD),
        "ldid": pick("ldid", "ldid", ENV_LDID),
    }
    raw_sdk = pick("sdk_root", "sdk_root", ENV_SDK_ROOT)

    if not cfg_file.is_file() and not explicit_config and not all(raw_tools.values()) and not raw_sdk:
        errors.append(
            f"toolchain config not found: {DEFAULT_CONFIG_REL} "
            "(provide --toolchain-config or explicit --clang/--ld64-lld/--ldid/--sdk-root); "
            "an iPhoneOS SDK is a required local private input"
        )

    tools: dict[str, Any] = {}
    for field, raw in raw_tools.items():
        resolved = _validate_tool(root, field, raw, errors)
        if resolved is not None:
            tools[field] = resolved
    sdk = _validate_sdk(root, raw_sdk, errors)

    if errors or sdk is None or any(field not in tools for field in ("clang", "ld64_lld", "ldid")):
        return None, errors
    return {"tools": tools, "sdk": sdk}, []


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
                    "output": output,
                    "install_name": install_name if kind == "dylib" else None,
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
) -> dict[str, Any]:
    errors: list[str] = []
    pins, pin_errors = load_pins(root)
    errors.extend(pin_errors)
    toolchain, tc_errors = resolve_toolchain(root, config_path=config_path, cli=cli, env=env)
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
            _run_tool(link_cmd, tool="ld64.lld", cwd=root)
            if not out_path.is_file():
                raise UserlandBuildError(f"ld64.lld did not produce output for {name}")
            unsigned_bytes = out_path.read_bytes()
            unsigned_info = parse_macho(unsigned_bytes, f"{target['output']} (unsigned)")
            expected_type = TARGET_KINDS.get(target["kind"])
            if expected_type is None or unsigned_info["filetype"] != expected_type:
                raise UserlandBuildError(
                    f"{name}: unexpected Mach-O filetype {unsigned_info['filetype']} for {target['kind']}"
                )

            ldid_cmd = [
                str(toolchain["tools"]["ldid"]["path"]),
                *pins["signing_flags"],
            ]
            if target["entitlements_abs"] is not None:
                ldid_cmd.append(f"-S{target['entitlements_abs']}")
            else:
                ldid_cmd.append("-S")
            ldid_cmd.append(str(out_path))
            _run_tool(ldid_cmd, tool="ldid", cwd=root)
            signed_bytes = out_path.read_bytes()
            signed_info = parse_macho(signed_bytes, f"{target['output']} (signed)")
            if signed_info["filetype"] != expected_type:
                raise UserlandBuildError(
                    f"{name}: ldid changed Mach-O filetype to {signed_info['filetype']}"
                )
            signature = code_signature_info(signed_bytes, f"{target['output']} (signed)")
            if signature is None:
                raise UserlandBuildError(
                    f"{name}: ldid returned success but no valid LC_CODE_SIGNATURE is present"
                )
            manifest_targets.append(
                {
                    "name": name,
                    "kind": target["kind"],
                    "output": target["output"],
                    "size": len(signed_bytes),
                    "sha256": _sha256_bytes(signed_bytes),
                    "install_name": target["install_name"],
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
                "compiler": "clang",
                "compiler_sha256": toolchain["tools"]["clang"]["sha256"],
                "linker": "ld64.lld",
                "linker_sha256": toolchain["tools"]["ld64_lld"]["sha256"],
                "signer": "ldid",
                "signer_sha256": toolchain["tools"]["ldid"]["sha256"],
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


def check_userland(
    root: Path,
    *,
    config_path: str | None = None,
    cli: dict[str, str | None] | None = None,
    env: dict[str, str] | None = None,
) -> list[str]:
    errors: list[str] = []
    _pins, pin_errors = load_pins(root)
    errors.extend(pin_errors)
    _toolchain, tc_errors = resolve_toolchain(root, config_path=config_path, cli=cli, env=env)
    errors.extend(tc_errors)
    return errors


def _cli_overrides(args: argparse.Namespace) -> dict[str, str | None]:
    return {
        "clang": args.clang,
        "ld64_lld": args.ld64_lld,
        "ldid": args.ldid,
        "sdk_root": args.sdk_root,
    }


def _add_common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--root", default=str(Path(__file__).resolve().parent.parent))
    parser.add_argument(
        "--toolchain-config",
        default=None,
        help=f"local toolchain TOML config (default: <root>/{DEFAULT_CONFIG_REL}; must be gitignored)",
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
    check_parser = sub.add_parser("check", help="validate pins and explicit toolchain/SDK configuration")
    _add_common_args(check_parser)

    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    cli = _cli_overrides(args)
    if args.command == "check":
        errors = check_userland(root, config_path=args.toolchain_config, cli=cli)
        if errors:
            for err in errors:
                print(f"FAIL: {err}", file=sys.stderr)
            print(f"userland check: FAIL ({len(errors)} error(s))", file=sys.stderr)
            return 1
        print(f"OK:   pins ({TOOLING_PIN} [userland_toolchain])")
        print("OK:   explicit arm64e/iOS toolchain and SDK configuration")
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
