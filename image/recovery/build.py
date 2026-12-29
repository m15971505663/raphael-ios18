#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Deterministic minimal recovery diagnostic payload builder (T-M2-02).

Implements docs/adr/0009-recovery-payload-abi.md and boot/recovery/README.md:

  inputs: boards/raphael/board.toml [usb], boot/common/include/
          raphael_recovery_payload.h, pins/tooling.toml ([ldid], [dropbear],
          [userland_toolchain]), pinned Dropbear 2024.86 source archive in a
          gitignored cache, local patch metadata (image/recovery/patches),
          local authorized_keys input (default gitignored
          inputs/recovery/authorized_keys or --authorized-keys), and the
          pinned explicit-local or macOS Xcode SDK userland toolchain.

  outputs (atomic, gitignored artifacts/recovery/<version>/):
          payload/ (init, dropbear, network.conf, authorized_keys, plist,
                    ORIGIN.toml),
          raphael-recovery-<version>.tar (deterministic USTAR),
          manifest.json (schema_version=1, contract_version=1).

Every failure (missing/bad pin or archive, bad/missing authorized_keys,
missing toolchain, failed compile/link/sign/patch, invalid contract/board
facts, unsafe paths) aborts before publishing and leaves no partial output.
No private key material or authorized_keys content is printed or recorded in
manifest/logs; manifest records only counts and SHA-256 digests.

Toolchain resolution and Mach-O/signature parsing reuse
userland/build_framework.py (T-M2-10/T-M2-19 plan B).  The builder never
searches PATH for compilers/linkers/ldid and never fabricates binaries.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
REPO_ROOT = HERE.parent.parent
THIS_REPO_ROOT = HERE.parent.parent  # repository containing build.py/framework

BOARD_REL = "boards/raphael/board.toml"
HEADER_REL = "boot/common/include/raphael_recovery_payload.h"
TOOLING_PIN = "pins/tooling.toml"
GPU_PIN = "pins/gpu-userland.toml"
DEFAULT_CACHE_REL = "research/inputs"
DEFAULT_OUTPUT_REL = "artifacts/recovery"
DEFAULT_AUTHORIZED_KEYS_REL = "inputs/recovery/authorized_keys"
DEFAULT_TOOLCHAIN_CONFIG_REL = "inputs/userland/toolchain.toml"
PATCH_DIR_REL = "image/recovery/patches"
PATCH_ORIGIN_REL = "image/recovery/patches/ORIGIN.toml"
ENTITLEMENTS_REL = {
    "init": "image/recovery/entitlements/init.plist",
    "dropbear": "image/recovery/entitlements/dropbear.plist",
}
INIT_SOURCES = (
    "image/recovery/src/init_core.c",
    "image/recovery/src/init_darwin.c",
)
INIT_INCLUDE_DIRS = (
    "boot/common/include",
    "image/recovery/include",
)
ORIGIN_PAYLOAD_PATH = "usr/local/libexec/raphael-recovery/ORIGIN.toml"
LAUNCHD_LABEL = "org.raphael.recovery"
TARGET_PLATFORM = "ios-18.7.8"
FORMAT_USTAR = "ustar"
TARGET_ABI_ARM64 = "darwin-macho-arm64"

SCHEMA_VERSION = 1
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
OS_VERSION_RE = re.compile(r"^\d+\.\d+(?:\.\d+)?$")
MODE_RE = re.compile(r"^0[0-7]{3}$")
AUTHORIZED_KEY_LINE_RE = re.compile(r"^ssh-ed25519\s+[A-Za-z0-9+/=]{32,}$")
PRIVATE_MARKER_TOKEN = "PRIVATE KEY-----"
PRIVATE_BEGIN_TOKEN = "-----BEGIN "
OPENSSH_PRIVATE_TOKEN = "BEGIN OPENSSH " + "PRIVATE KEY"
KEY_MATERIAL_SCAN_RE = re.compile(r"ssh-ed25519\s+AAAA[A-Za-z0-9+/=]{16,}")
POSIX_MAC_RE = re.compile(
    r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:])"
)
PRIVATE_PATH_PATTERNS = (
    re.compile(r"inputs/"),
    re.compile(r"/home/"),
    re.compile(r"/Users/"),
    re.compile(r"~/"),
)
MAX_AUTHORIZED_KEYS_BYTES = 64 * 1024
MAX_LOCAL_OPTIONS_BYTES = 256 * 1024

EXPECTED_ENTITLEMENTS = {
    "com.apple.private.security.no-sandbox": True,
    "platform-application": True,
}

# Deterministic Dropbear build options (contract boot/recovery/README.md 5.2/6;
# no source-tree edits beyond the declared local patches).
DROPBEAR_OPTIONS: dict[str, str] = {
    "DROPBEAR_SVR_PASSWORD_AUTH": "0",
    "DROPBEAR_SVR_PAM_AUTH": "0",
    "DROPBEAR_SVR_PUBKEY_AUTH": "1",
    "DROPBEAR_SVR_PUBKEY_OPTIONS": "1",
    "DROPBEAR_SVR_MULTIUSER": "1",
    "DROPBEAR_SVR_LOCALTCPFWD": "0",
    "DROPBEAR_SVR_REMOTETCPFWD": "0",
    "DROPBEAR_SVR_LOCALSTREAMFWD": "0",
    "DROPBEAR_SVR_AGENTFWD": "0",
    "DROPBEAR_X11FWD": "0",
    "DROPBEAR_CLI_PASSWORD_AUTH": "0",
    "DROPBEAR_CLI_PUBKEY_AUTH": "0",
    "DROPBEAR_CLI_LOCALTCPFWD": "0",
    "DROPBEAR_CLI_REMOTETCPFWD": "0",
    "DROPBEAR_CLI_AGENTFWD": "0",
    "DROPBEAR_CLI_PROXYCMD": "0",
    "DROPBEAR_CLI_NETCAT": "0",
    "DROPBEAR_USE_PASSWORD_ENV": "0",
    "DROPBEAR_SFTPSERVER": "0",
    "DO_MOTD": "0",
    "DO_HOST_LOOKUP": "0",
    "DROPBEAR_DELAY_HOSTKEY": "1",
    "DROPBEAR_SK_KEYS": "0",
    "DROPBEAR_DSS": "0",
    "DROPBEAR_RSA": "1",
    "DROPBEAR_ECDSA": "1",
    "DROPBEAR_ED25519": "1",
    "DROPBEAR_DH_GROUP1": "0",
    "DROPBEAR_AES128": "1",
    "DROPBEAR_AES256": "1",
    "DROPBEAR_3DES": "0",
    "DROPBEAR_CHACHA20POLY1305": "1",
    "DROPBEAR_ENABLE_CTR_MODE": "1",
    "DROPBEAR_ENABLE_CBC_MODE": "0",
    "DROPBEAR_ENABLE_GCM_MODE": "0",
    "DROPBEAR_SHA1_HMAC": "1",
    "DROPBEAR_SHA2_256_HMAC": "1",
    "DROPBEAR_SHA2_512_HMAC": "0",
    "NON_INETD_MODE": "1",
    "INETD_MODE": "0",
    "DROPBEAR_REEXEC": "0",
    "DROPBEAR_DEFPORT": '"22"',
    "DROPBEAR_DEFADDRESS": '""',
}

DARWIN_CONFIG_DEFINES = (
    ("_GNU_SOURCE", "1"),
    ("BUNDLED_LIBTOM", "1"),
    ("DISABLE_PAM", "1"),
    ("DISABLE_ZLIB", "1"),
    ("DISABLE_SYSLOG", "1"),
    ("DISABLE_UTMP", "1"),
    ("DISABLE_UTMPX", "1"),
    ("DISABLE_WTMP", "1"),
    ("DISABLE_WTMPX", "1"),
    ("DISABLE_LASTLOG", "1"),
    ("DISABLE_PUTUTLINE", "1"),
    ("DISABLE_PUTUTXLINE", "1"),
    ("DROPBEAR_PLUGIN", "0"),
    ("DROPBEAR_FUZZ", "0"),
    ("HAVE_INTTYPES_H", "1"),
    ("HAVE_NETDB_H", "1"),
    ("HAVE_NETINET_IN_H", "1"),
    ("HAVE_NETINET_TCP_H", "1"),
    ("HAVE_SYS_UIO_H", "1"),
    ("HAVE_STRLCPY", "1"),
    ("HAVE_STRLCAT", "1"),
    ("HAVE_PATHS_H", "1"),
    ("HAVE_UTIL_H", "1"),
    ("HAVE_OPENPTY", "1"),
    ("HAVE_MACH_MACH_TIME_H", "1"),
    ("HAVE_MACH_ABSOLUTE_TIME", "1"),
    ("HAVE_CLOCK_GETTIME", "1"),
    ("HAVE_STRUCT_SOCKADDR_STORAGE", "1"),
    ("HAVE_STRUCT_SOCKADDR_STORAGE_SS_FAMILY", "1"),
    ("HAVE_STRUCT_IN6_ADDR", "1"),
    ("HAVE_STRUCT_SOCKADDR_IN6", "1"),
    ("HAVE_STRUCT_ADDRINFO", "1"),
    ("HAVE_GETADDRINFO", "1"),
    ("HAVE_FREEADDRINFO", "1"),
    ("HAVE_GETNAMEINFO", "1"),
    ("HAVE_GAI_STRERROR", "1"),
    ("HAVE_CONST_GAI_STRERROR_PROTO", "1"),
    ("HAVE_FORK", "1"),
    ("HAVE_WRITEV", "1"),
)


class RecoveryBuildError(RuntimeError):
    """A user-facing recovery payload build/validation failure."""


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_module(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    if spec is None:
        raise RecoveryBuildError(f"cannot load module: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


_FRAMEWORK = None


def _framework():
    global _FRAMEWORK
    if _FRAMEWORK is None:
        path = THIS_REPO_ROOT / "userland" / "build_framework.py"
        if not path.is_file():
            raise RecoveryBuildError(
                "missing userland/build_framework.py (T-M2-10/T-M2-19 toolchain framework)"
            )
        _FRAMEWORK = _load_module("raphael_userland_framework_recovery", path)
    return _FRAMEWORK


def _relative_to_root(root: Path, path: Path) -> str | None:
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return None


def _resolve_root_path(root: Path, value: str) -> Path:
    path = Path(value)
    if not path.is_absolute():
        path = root / path
    return path


# ---------------------------------------------------------------------------
# Contract header / board / network facts
# ---------------------------------------------------------------------------
HEADER_MACRO_RE = re.compile(
    r"^#define\s+([A-Z0-9_]+)\s+(?:\"([^\"]*)\"|([0-9]+)u?)\s*$",
    re.MULTILINE,
)
HEADER_REQUIRED = (
    "RAPHAEL_RECOVERY_PAYLOAD_CONTRACT_VERSION",
    "RAPHAEL_RECOVERY_TARGET_ABI_DARWIN_MACHO_ARM64",
    "RAPHAEL_RECOVERY_PAYLOAD_FORMAT_USTAR",
    "RAPHAEL_RECOVERY_NET_IFNAME",
    "RAPHAEL_RECOVERY_NET_DEVICE_IPV4",
    "RAPHAEL_RECOVERY_NET_HOST_IPV4",
    "RAPHAEL_RECOVERY_NET_PREFIX_LEN",
    "RAPHAEL_RECOVERY_NET_GATEWAY_IPV4",
    "RAPHAEL_RECOVERY_NET_DNS_IPV4",
    "RAPHAEL_RECOVERY_LOG_UDP_PORT",
    "RAPHAEL_RECOVERY_SSH_PORT",
    "RAPHAEL_RECOVERY_PROFILE_BOOTARG",
    "RAPHAEL_RECOVERY_PROFILE_MARKER",
    "RAPHAEL_RECOVERY_INIT_PATH",
    "RAPHAEL_RECOVERY_SSHD_PATH",
    "RAPHAEL_RECOVERY_CONFIG_DIR",
    "RAPHAEL_RECOVERY_NETWORK_CONFIG_PATH",
    "RAPHAEL_RECOVERY_AUTHORIZED_KEYS_PATH",
    "RAPHAEL_RECOVERY_LAUNCHD_PLIST_PATH",
    "RAPHAEL_RECOVERY_RUNTIME_DIR",
    "RAPHAEL_RECOVERY_LOG_DIR",
)


def load_contract_header(root: Path) -> dict[str, Any]:
    """Parse and validate the frozen contract header (boot/common/include)."""
    path = root / HEADER_REL
    if not path.is_file():
        raise RecoveryBuildError(f"missing recovery contract header: {HEADER_REL}")
    text = path.read_text(encoding="utf-8")
    values: dict[str, Any] = {}
    for name, string_value, int_value in HEADER_MACRO_RE.findall(text):
        values[name] = string_value if string_value or int_value == "" else int(int_value, 0)
    missing = [name for name in HEADER_REQUIRED if name not in values]
    if missing:
        raise RecoveryBuildError(
            f"{HEADER_REL}: missing contract constant(s): {', '.join(missing)}"
        )
    errors: list[str] = []
    if values["RAPHAEL_RECOVERY_PAYLOAD_CONTRACT_VERSION"] != 1:
        errors.append(f"{HEADER_REL}: contract version must be 1")
    if values["RAPHAEL_RECOVERY_TARGET_ABI_DARWIN_MACHO_ARM64"] != 1:
        errors.append(f"{HEADER_REL}: target ABI identifier must be 1")
    if values["RAPHAEL_RECOVERY_PAYLOAD_FORMAT_USTAR"] != 1:
        errors.append(f"{HEADER_REL}: payload format identifier must be 1")
    if values["RAPHAEL_RECOVERY_NET_PREFIX_LEN"] != 24:
        errors.append(f"{HEADER_REL}: prefix length must stay 24")
    if values["RAPHAEL_RECOVERY_LOG_UDP_PORT"] != 5140:
        errors.append(f"{HEADER_REL}: kernel log UDP port must stay 5140")
    if values["RAPHAEL_RECOVERY_SSH_PORT"] != 22:
        errors.append(f"{HEADER_REL}: SSH port must stay 22")
    if values["RAPHAEL_RECOVERY_NET_IFNAME"] != "ue0":
        errors.append(f"{HEADER_REL}: network interface must stay ue0")
    for name in (
        "RAPHAEL_RECOVERY_NET_DEVICE_IPV4",
        "RAPHAEL_RECOVERY_NET_HOST_IPV4",
        "RAPHAEL_RECOVERY_NET_GATEWAY_IPV4",
        "RAPHAEL_RECOVERY_NET_DNS_IPV4",
    ):
        value = values[name]
        if not isinstance(value, str) or not re.fullmatch(
            r"(?:\d{1,3}\.){3}\d{1,3}", value
        ):
            errors.append(f"{HEADER_REL}: invalid IPv4 literal in {name}")
    if values.get("RAPHAEL_RECOVERY_PROFILE_BOOTARG") != "raphael_recovery=1":
        errors.append(f"{HEADER_REL}: recovery profile marker must be raphael_recovery=1")
    if values.get("RAPHAEL_RECOVERY_PROFILE_MARKER") != "raphael_recovery":
        errors.append(f"{HEADER_REL}: recovery profile marker name mismatch")
    for name in (
        "RAPHAEL_RECOVERY_INIT_PATH",
        "RAPHAEL_RECOVERY_SSHD_PATH",
        "RAPHAEL_RECOVERY_CONFIG_DIR",
        "RAPHAEL_RECOVERY_NETWORK_CONFIG_PATH",
        "RAPHAEL_RECOVERY_AUTHORIZED_KEYS_PATH",
        "RAPHAEL_RECOVERY_LAUNCHD_PLIST_PATH",
        "RAPHAEL_RECOVERY_RUNTIME_DIR",
        "RAPHAEL_RECOVERY_LOG_DIR",
    ):
        value = values[name]
        if (
            not isinstance(value, str)
            or not value.startswith("/")
            or value == "/"
            or "//" in value
            or any(part in ("", ".", "..") for part in value.split("/")[1:])
        ):
            errors.append(f"{HEADER_REL}: {name} must be a normalized absolute path")
    if errors:
        raise RecoveryBuildError("\n".join(errors))
    values["_raw_sha256"] = _sha256_file(path)
    return values


def load_board_usb(root: Path) -> tuple[dict[str, Any], str]:
    path = root / BOARD_REL
    if not path.is_file():
        raise RecoveryBuildError(f"missing board facts: {BOARD_REL}")
    raw = path.read_bytes()
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise RecoveryBuildError(f"invalid TOML {BOARD_REL}: {exc}") from exc
    usb = data.get("usb")
    if not isinstance(usb, dict):
        raise RecoveryBuildError(f"{BOARD_REL}: missing [usb] facts")
    errors: list[str] = []
    for key in ("host_address", "device_address"):
        if not isinstance(usb.get(key), str) or not re.fullmatch(
            r"(?:\d{1,3}\.){3}\d{1,3}", str(usb.get(key))
        ):
            errors.append(f"{BOARD_REL}: [usb].{key} must be an IPv4 string")
    if type(usb.get("log_udp_port")) is not int or usb["log_udp_port"] <= 0:
        errors.append(f"{BOARD_REL}: [usb].log_udp_port must be a positive integer")
    if errors:
        raise RecoveryBuildError("\n".join(errors))
    return usb, _sha256_bytes(raw)


def resolve_network(root: Path, header: dict[str, Any]) -> tuple[dict[str, Any], str]:
    usb, board_sha = load_board_usb(root)
    errors: list[str] = []
    if usb["host_address"] != header["RAPHAEL_RECOVERY_NET_HOST_IPV4"]:
        errors.append(
            f"{BOARD_REL} [usb].host_address differs from contract header "
            "RAPHAEL_RECOVERY_NET_HOST_IPV4"
        )
    if usb["device_address"] != header["RAPHAEL_RECOVERY_NET_DEVICE_IPV4"]:
        errors.append(
            f"{BOARD_REL} [usb].device_address differs from contract header "
            "RAPHAEL_RECOVERY_NET_DEVICE_IPV4"
        )
    if usb["log_udp_port"] != header["RAPHAEL_RECOVERY_LOG_UDP_PORT"]:
        errors.append(
            f"{BOARD_REL} [usb].log_udp_port differs from contract header "
            "RAPHAEL_RECOVERY_LOG_UDP_PORT"
        )
    if header["RAPHAEL_RECOVERY_NET_GATEWAY_IPV4"] != usb["host_address"]:
        errors.append("contract gateway must equal board [usb].host_address")
    if header["RAPHAEL_RECOVERY_NET_DNS_IPV4"] != usb["host_address"]:
        errors.append("contract DNS must equal board [usb].host_address")
    if errors:
        raise RecoveryBuildError("\n".join(errors))
    network = {
        "interface": header["RAPHAEL_RECOVERY_NET_IFNAME"],
        "device_ipv4": header["RAPHAEL_RECOVERY_NET_DEVICE_IPV4"],
        "prefix_len": header["RAPHAEL_RECOVERY_NET_PREFIX_LEN"],
        "gateway_ipv4": header["RAPHAEL_RECOVERY_NET_GATEWAY_IPV4"],
        "dns_ipv4": header["RAPHAEL_RECOVERY_NET_DNS_IPV4"],
    }
    return network, board_sha


def generate_network_conf(network: dict[str, Any], header: dict[str, Any]) -> bytes:
    lines = (
        f"interface={network['interface']}",
        f"ipv4={network['device_ipv4']}",
        f"prefix={network['prefix_len']}",
        f"gateway={network['gateway_ipv4']}",
        f"dns={network['dns_ipv4']}",
        f"log_udp_port={header['RAPHAEL_RECOVERY_LOG_UDP_PORT']}",
        f"ssh_port={header['RAPHAEL_RECOVERY_SSH_PORT']}",
    )
    return ("\n".join(lines) + "\n").encode("ascii")


# ---------------------------------------------------------------------------
# Pins / patches / authorized_keys validation
# ---------------------------------------------------------------------------
def validate_dropbear_pin(root: Path) -> dict[str, Any]:
    pins_path = root / TOOLING_PIN
    if not pins_path.is_file():
        raise RecoveryBuildError(f"missing tooling pin: {TOOLING_PIN}")
    try:
        pins = tomllib.loads(pins_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise RecoveryBuildError(f"invalid TOML {TOOLING_PIN}: {exc}") from exc
    table = pins.get("dropbear")
    if not isinstance(table, dict):
        raise RecoveryBuildError(f"{TOOLING_PIN}: missing [dropbear] pin")
    errors: list[str] = []
    for key in ("name", "version", "url", "tag", "commit", "archive_url", "archive_sha256", "license"):
        if not isinstance(table.get(key), str) or not table[key].strip():
            errors.append(f"{TOOLING_PIN} [dropbear].{key}: missing or empty")
    if table.get("version") != "2024.86":
        errors.append(f"{TOOLING_PIN} [dropbear].version must be 2024.86")
    if table.get("tag") != "DROPBEAR_2024.86":
        errors.append(f"{TOOLING_PIN} [dropbear].tag must be DROPBEAR_2024.86")
    commit = table.get("commit")
    if not isinstance(commit, str) or not COMMIT_RE.fullmatch(commit):
        errors.append(f"{TOOLING_PIN} [dropbear].commit must be 40-char lowercase hex")
    sha = table.get("archive_sha256")
    if not isinstance(sha, str) or not SHA256_RE.fullmatch(sha):
        errors.append(f"{TOOLING_PIN} [dropbear].archive_sha256 must be 64-char hex")
    size = table.get("size")
    if type(size) is not int or size <= 0:
        errors.append(f"{TOOLING_PIN} [dropbear].size must be a positive integer")
    for key in ("url", "archive_url"):
        value = table.get(key)
        if isinstance(value, str) and not value.startswith("https://"):
            errors.append(f"{TOOLING_PIN} [dropbear].{key} must be an https URL")
    archive_url = table.get("archive_url")
    if isinstance(archive_url, str) and "DROPBEAR_2024.86" not in archive_url:
        errors.append(f"{TOOLING_PIN} [dropbear].archive_url must be bound to the tag")
    license_text = table.get("license")
    if isinstance(license_text, str) and (
        "MIT" not in license_text or "public domain" not in license_text
    ):
        errors.append(
            f"{TOOLING_PIN} [dropbear].license must record MIT-style + public domain components"
        )
    if errors:
        raise RecoveryBuildError("\n".join(errors))
    return {
        "name": table["name"],
        "version": table["version"],
        "tag": table["tag"],
        "commit": commit,
        "archive_url": archive_url,
        "archive_sha256": sha,
        "size": size,
        "license": license_text,
    }


def _archive_cache_rel(url: str) -> str:
    # Must match tools/fetch-inputs::_archive_cache_rel/_archive_filename.
    from urllib.parse import unquote, urlparse

    name = Path(unquote(urlparse(url).path)).name
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        raise RecoveryBuildError("dropbear archive_url has no safe archive basename")
    return f"releases/{name}"


def load_dropbear_archive(root: Path, cache_dir: Path, pin: dict[str, Any]) -> Path:
    cache_rel = _archive_cache_rel(pin["archive_url"])
    path = cache_dir / cache_rel
    if not path.is_file() or path.is_symlink():
        raise RecoveryBuildError(
            f"pinned Dropbear archive missing in cache ({cache_rel}); "
            "run tools/fetch-inputs --fetch"
        )
    if path.stat().st_size != pin["size"]:
        raise RecoveryBuildError(
            "pinned Dropbear archive size mismatch (cache entry rejected)"
        )
    if _sha256_file(path) != pin["archive_sha256"]:
        raise RecoveryBuildError(
            "pinned Dropbear archive sha256 mismatch (cache entry rejected)"
        )
    return path


def load_patch_metadata(root: Path) -> list[dict[str, Any]]:
    patch_dir = root / PATCH_DIR_REL
    origin_path = root / PATCH_ORIGIN_REL
    patch_files = sorted(patch_dir.glob("*.patch")) if patch_dir.is_dir() else []
    if not patch_files:
        if origin_path.is_file():
            try:
                data = tomllib.loads(origin_path.read_text(encoding="utf-8"))
            except Exception as exc:  # noqa: BLE001
                raise RecoveryBuildError(f"invalid TOML {PATCH_ORIGIN_REL}: {exc}") from exc
            patches = data.get("patch", [])
            if not isinstance(patches, list) or patches:
                raise RecoveryBuildError(
                    f"{PATCH_ORIGIN_REL}: patch metadata lists patches but no patch files exist"
                )
        return []
    if not origin_path.is_file():
        raise RecoveryBuildError(f"missing patch metadata: {PATCH_ORIGIN_REL}")
    try:
        data = tomllib.loads(origin_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise RecoveryBuildError(f"invalid TOML {PATCH_ORIGIN_REL}: {exc}") from exc
    if data.get("schema_version") != 1:
        raise RecoveryBuildError(f"{PATCH_ORIGIN_REL}: schema_version must be 1")
    raw_patches = data.get("patch")
    if not isinstance(raw_patches, list) or not raw_patches:
        raise RecoveryBuildError(f"{PATCH_ORIGIN_REL}: patch list must be non-empty")
    result: list[dict[str, Any]] = []
    seen_paths: set[str] = set()
    for index, entry in enumerate(raw_patches):
        where = f"{PATCH_ORIGIN_REL} patch[{index}]"
        if not isinstance(entry, dict):
            raise RecoveryBuildError(f"{where}: must be a table")
        rel = entry.get("path")
        if (
            not isinstance(rel, str)
            or not rel.startswith(PATCH_DIR_REL + "/")
            or Path(rel).name != Path(rel).name.strip()
            or any(part in ("", ".", "..") for part in rel.split("/"))
        ):
            raise RecoveryBuildError(f"{where}: path must be under {PATCH_DIR_REL}/")
        if rel in seen_paths:
            raise RecoveryBuildError(f"{where}: duplicate patch path")
        seen_paths.add(rel)
        abs_path = root / rel
        if not abs_path.is_file() or abs_path.is_symlink():
            raise RecoveryBuildError(f"{where}: missing patch file {rel}")
        actual_sha = _sha256_file(abs_path)
        declared_sha = entry.get("sha256")
        if not isinstance(declared_sha, str) or not SHA256_RE.fullmatch(declared_sha):
            raise RecoveryBuildError(f"{where}: sha256 must be 64-char lowercase hex")
        if actual_sha != declared_sha:
            raise RecoveryBuildError(f"{where}: sha256 does not match patch file {rel}")
        origin = entry.get("origin")
        license_text = entry.get("license")
        if not isinstance(origin, str) or not origin.strip():
            raise RecoveryBuildError(f"{where}: origin must be a non-empty string")
        if not isinstance(license_text, str) or not license_text.strip():
            raise RecoveryBuildError(f"{where}: license must be a non-empty string")
        result.append(
            {
                "path": rel,
                "sha256": actual_sha,
                "origin": origin,
                "license": license_text,
                "abs_path": abs_path,
            }
        )
    actual_files = {
        f"{PATCH_DIR_REL}/{p.name}" for p in patch_files
    }
    if seen_paths != actual_files:
        raise RecoveryBuildError(
            f"{PATCH_ORIGIN_REL}: patch list does not match patch files present"
        )
    return result


def _walk_no_symlink(base: Path, parts: tuple[str, ...] | list[str]) -> str | None:
    current = base
    for index, part in enumerate(parts):
        current = current / part
        try:
            st = current.lstat()
        except OSError:
            return "authorized_keys input does not exist"
        if stat.S_ISLNK(st.st_mode):
            return "authorized_keys path symlink is not allowed"
        if index < len(parts) - 1 and not stat.S_ISDIR(st.st_mode):
            return "authorized_keys parent path is not a directory"
    return None


def _check_symlink_components(root: Path, raw: str) -> tuple[Path | None, str | None]:
    if "\x00" in raw or "\\" in raw:
        return None, "authorized_keys path contains invalid characters"
    candidate = Path(raw)
    if any(part == ".." for part in candidate.parts):
        return None, "authorized_keys path must not contain '..'"
    resolved_root = root.resolve()
    if not candidate.is_absolute():
        err = _walk_no_symlink(resolved_root, candidate.parts)
        if err:
            return None, err
        return resolved_root / candidate, None
    # Absolute paths outside the repository may legitimately traverse platform
    # symlinks such as /var -> /private/var or /tmp -> /private/tmp on macOS.
    # Reject a symlink at the final input path and any symlink component while
    # walking inside the repository root (including a symlinked parent dir).
    try:
        final_st = candidate.lstat()
    except OSError:
        return None, "authorized_keys input does not exist"
    if stat.S_ISLNK(final_st.st_mode):
        return None, "authorized_keys path symlink is not allowed"
    lexical_root_forms = (resolved_root, Path(os.path.abspath(root)))
    for form in lexical_root_forms:
        try:
            lexical = Path(os.path.normpath(str(candidate)))
            rel = lexical.relative_to(form)
        except ValueError:
            continue
        err = _walk_no_symlink(resolved_root, rel.parts)
        if err:
            return None, err
        return candidate, None
    try:
        resolved_candidate = candidate.resolve()
        rel_resolved = resolved_candidate.relative_to(resolved_root)
    except (OSError, ValueError):
        return candidate, None
    err = _walk_no_symlink(resolved_root, rel_resolved.parts)
    if err:
        return None, err
    return candidate, None


def _check_authorized_keys_location(root: Path, path: Path) -> None:
    rel = _relative_to_root(root, path)
    if rel is None:
        return
    parts = rel.split("/")
    if not parts or parts[0] != "inputs":
        raise RecoveryBuildError(
            "authorized_keys input must live under gitignored inputs/ "
            "(or outside the repository)"
        )
    if (root / ".git").exists():
        cp = subprocess.run(
            ["git", "-C", str(root), "check-ignore", "-q", "--", rel],
            capture_output=True,
        )
        if cp.returncode != 0:
            raise RecoveryBuildError(
                "authorized_keys input path is not gitignored inside the repository"
            )


def parse_authorized_keys_bytes(data: bytes) -> tuple[bytes, int]:
    """Validate/normalize authorized_keys content; never echo key material."""
    if not data:
        raise RecoveryBuildError("authorized_keys input is empty")
    if len(data) > MAX_AUTHORIZED_KEYS_BYTES:
        raise RecoveryBuildError("authorized_keys input exceeds size bound")
    text_full = data.decode("utf-8", errors="strict")
    if PRIVATE_BEGIN_TOKEN in text_full and PRIVATE_MARKER_TOKEN in text_full:
        raise RecoveryBuildError("authorized_keys input contains private key marker")
    if OPENSSH_PRIVATE_TOKEN in text_full:
        raise RecoveryBuildError("authorized_keys input contains private key marker")
    if "\x00" in text_full:
        raise RecoveryBuildError("authorized_keys input contains NUL")
    text = text_full.replace("\r\n", "\n")
    if "\r" in text:
        raise RecoveryBuildError("authorized_keys input contains bare CR")
    for ch in text:
        code = ord(ch)
        if code < 0x20 and ch != "\n":
            raise RecoveryBuildError("authorized_keys input contains control characters")
        if code == 0x7F:
            raise RecoveryBuildError("authorized_keys input contains control characters")
    lines: list[str] = []
    for line_number, raw_line in enumerate(text.split("\n"), start=1):
        line = raw_line.rstrip(" \t")
        if not line:
            continue
        if line[0].isspace():
            raise RecoveryBuildError(
                f"authorized_keys line {line_number}: leading whitespace/options are not allowed"
            )
        if line.startswith("#"):
            continue
        parts = line.split()
        if len(parts) < 2:
            raise RecoveryBuildError(
                f"authorized_keys line {line_number}: missing key data"
            )
        key_type = parts[0]
        if key_type != "ssh-ed25519":
            raise RecoveryBuildError(
                f"authorized_keys line {line_number}: only ssh-ed25519 keys are allowed"
            )
        b64 = parts[1]
        try:
            blob = base64.b64decode(b64, validate=True)
        except Exception as exc:  # noqa: BLE001
            raise RecoveryBuildError(
                f"authorized_keys line {line_number}: invalid base64 key"
            ) from exc
        if len(blob) < 4:
            raise RecoveryBuildError(
                f"authorized_keys line {line_number}: malformed key blob"
            )
        declared = int.from_bytes(blob[:4], "big")
        if declared < 1 or declared > 64 or 4 + declared > len(blob):
            raise RecoveryBuildError(
                f"authorized_keys line {line_number}: malformed key blob length"
            )
        if blob[4 : 4 + declared] != b"ssh-ed25519":
            raise RecoveryBuildError(
                f"authorized_keys line {line_number}: malformed ssh-ed25519 blob"
            )
        key_offset = 4 + declared
        if len(blob) < key_offset + 4:
            raise RecoveryBuildError(
                f"authorized_keys line {line_number}: malformed ssh-ed25519 blob"
            )
        key_length = int.from_bytes(blob[key_offset : key_offset + 4], "big")
        if key_length != 32 or len(blob) != key_offset + 4 + 32:
            raise RecoveryBuildError(
                f"authorized_keys line {line_number}: malformed ssh-ed25519 blob"
            )
        if base64.b64encode(blob).decode("ascii") != b64:
            raise RecoveryBuildError(
                f"authorized_keys line {line_number}: non-canonical base64 key"
            )
        comment = " ".join(parts[2:]) if len(parts) > 2 else ""
        if comment:
            lines.append(f"ssh-ed25519 {b64} {comment}")
        else:
            lines.append(f"ssh-ed25519 {b64}")
    if not lines:
        raise RecoveryBuildError("authorized_keys input contains no ssh-ed25519 public keys")
    normalized = ("\n".join(lines) + "\n").encode("utf-8")
    if len(normalized) > MAX_AUTHORIZED_KEYS_BYTES:
        raise RecoveryBuildError("normalized authorized_keys exceeds size bound")
    return normalized, len(lines)


def load_authorized_keys(root: Path, raw_path: str | None) -> dict[str, Any]:
    raw = raw_path if raw_path is not None else DEFAULT_AUTHORIZED_KEYS_REL
    path, err = _check_symlink_components(root, raw)
    if err:
        raise RecoveryBuildError(err)
    assert path is not None
    if not path.is_file() or path.is_symlink():
        raise RecoveryBuildError(
            "authorized_keys input is missing or not a regular file "
            "(provide --authorized-keys <gitignored path>)"
        )
    _check_authorized_keys_location(root, path)
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise RecoveryBuildError(f"cannot read authorized_keys input: {exc.strerror}") from exc
    normalized, count = parse_authorized_keys_bytes(data)
    return {
        "content": normalized,
        "count": count,
        "sha256": _sha256_bytes(normalized),
        "key_types": ["ssh-ed25519"],
    }


def load_entitlements(root: Path) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for name, rel in ENTITLEMENTS_REL.items():
        path = root / rel
        if not path.is_file() or path.is_symlink():
            raise RecoveryBuildError(f"missing recovery entitlements file: {rel}")
        raw = path.read_bytes()
        try:
            obj = plistlib.loads(raw)
        except Exception as exc:  # noqa: BLE001
            raise RecoveryBuildError(f"{rel}: invalid plist: {exc}") from exc
        if not isinstance(obj, dict) or obj != EXPECTED_ENTITLEMENTS:
            raise RecoveryBuildError(
                f"{rel}: entitlements must be the minimal no-sandbox + "
                "platform-application dictionary"
            )
        result[name] = {
            "path": rel,
            "abs_path": path,
            "sha256": _sha256_bytes(raw),
            "obj": obj,
        }
    return result


# ---------------------------------------------------------------------------
# Deterministic plist / ORIGIN metadata / tar helpers
# ---------------------------------------------------------------------------
def generate_launchd_plist(header: dict[str, Any]) -> bytes:
    log_dir = header["RAPHAEL_RECOVERY_LOG_DIR"]
    plist = {
        "Label": LAUNCHD_LABEL,
        "ProgramArguments": [header["RAPHAEL_RECOVERY_INIT_PATH"]],
        "RunAtLoad": True,
        "KeepAlive": False,
        "UserName": "root",
        "StandardOutPath": f"{log_dir}/launchd.log",
        "StandardErrorPath": f"{log_dir}/launchd.log",
    }
    return plistlib.dumps(plist, fmt=plistlib.FMT_XML, sort_keys=True)


def validate_launchd_plist(
    raw: bytes, header: dict[str, Any], where: str = "launchd plist"
) -> list[str]:
    errors: list[str] = []
    try:
        obj = plistlib.loads(raw)
    except Exception as exc:  # noqa: BLE001
        return [f"{where}: invalid plist: {exc}"]
    if not isinstance(obj, dict):
        return [f"{where}: root must be a dictionary"]
    expected_keys = {
        "Label",
        "ProgramArguments",
        "RunAtLoad",
        "KeepAlive",
        "UserName",
        "StandardOutPath",
        "StandardErrorPath",
    }
    missing = sorted(expected_keys - set(obj))
    extra = sorted(set(obj) - expected_keys)
    if missing:
        errors.append(f"{where}: missing key(s): {', '.join(missing)}")
    if extra:
        errors.append(f"{where}: unexpected key(s): {', '.join(extra)}")
    if obj.get("Label") != LAUNCHD_LABEL:
        errors.append(f"{where}: Label must be {LAUNCHD_LABEL!r}")
    args = obj.get("ProgramArguments")
    if args != [header["RAPHAEL_RECOVERY_INIT_PATH"]]:
        errors.append(
            f"{where}: ProgramArguments must be the fixed init path without shell"
        )
    if obj.get("RunAtLoad") is not True:
        errors.append(f"{where}: RunAtLoad must be boolean true")
    if obj.get("KeepAlive") is not False:
        errors.append(f"{where}: KeepAlive must be boolean false")
    if obj.get("UserName") != "root":
        errors.append(f"{where}: UserName must be root")
    log_dir = header["RAPHAEL_RECOVERY_LOG_DIR"]
    for key in ("StandardOutPath", "StandardErrorPath"):
        if obj.get(key) != f"{log_dir}/launchd.log":
            errors.append(f"{where}: {key} must be {log_dir}/launchd.log")
    if "/bin/sh" in raw.decode("utf-8", errors="replace"):
        errors.append(f"{where}: shell execution is forbidden")
    return errors


def _toml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def generate_origin_toml(
    pin: dict[str, Any],
    patches: list[dict[str, Any]],
    header: dict[str, Any],
) -> bytes:
    lines = [
        "# SPDX-License-Identifier: BSD-2-Clause-Patent",
        "# Generated recovery payload provenance metadata (T-M2-02).",
        "schema_version = 1",
        'component = "raphael-recovery"',
        'sshd = "dropbear"',
        f"source_name = {_toml_string(pin['name'])}",
        f"version = {_toml_string(pin['version'])}",
        f"tag = {_toml_string(pin['tag'])}",
        f"commit = {_toml_string(pin['commit'])}",
        f"archive_url = {_toml_string(pin['archive_url'])}",
        f"archive_sha256 = {_toml_string(pin['archive_sha256'])}",
        f"archive_size = {pin['size']}",
        f"license = {_toml_string(pin['license'])}",
        f'patch_state = "{"patched" if patches else "unpatched"}"',
        f"runtime_dir = {_toml_string(header['RAPHAEL_RECOVERY_RUNTIME_DIR'])}",
        f"init_path = {_toml_string(header['RAPHAEL_RECOVERY_INIT_PATH'])}",
        f"sshd_path = {_toml_string(header['RAPHAEL_RECOVERY_SSHD_PATH'])}",
    ]
    if patches:
        lines.append("")
        for entry in patches:
            lines.extend(
                [
                    "[[patch]]",
                    f"path = {_toml_string(entry['path'])}",
                    f"sha256 = {_toml_string(entry['sha256'])}",
                    f"origin = {_toml_string(entry['origin'])}",
                    f"license = {_toml_string(entry['license'])}",
                    "",
                ]
            )
    return ("\n".join(lines) + "\n").encode("utf-8")


def _tar_bytes(files: dict[str, bytes], modes: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for rel in sorted(files):
            data = files[rel]
            info = tarfile.TarInfo(name=rel)
            info.size = len(data)
            info.mode = int(modes[rel], 8)
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            info.mtime = 0
            info.type = tarfile.REGTYPE
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Dropbear source handling / compilation
# ---------------------------------------------------------------------------
def _safe_extract_tarball(archive: Path, dest: Path) -> Path:
    try:
        with tarfile.open(archive, "r:gz") as tar:
            members = tar.getmembers()
            seen: set[str] = set()
            for member in members:
                name = member.name
                if not name or name.startswith("/") or "\\" in name:
                    raise RecoveryBuildError("Dropbear archive contains unsafe path")
                parts = name.split("/")
                if any(part in ("", ".", "..") for part in parts if part):
                    raise RecoveryBuildError("Dropbear archive contains path traversal")
                if any(part == ".." for part in parts):
                    raise RecoveryBuildError("Dropbear archive contains path traversal")
                if not (member.isdir() or member.isfile()):
                    raise RecoveryBuildError(
                        "Dropbear archive contains unsupported link/special entry"
                    )
                if name in seen:
                    raise RecoveryBuildError("Dropbear archive contains duplicate path")
                seen.add(name)
            for member in members:
                target = dest / member.name
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                extracted = tar.extractfile(member)
                if extracted is None:
                    raise RecoveryBuildError("Dropbear archive member is unreadable")
                target.write_bytes(extracted.read())
                os.chmod(target, member.mode & 0o777)
    except RecoveryBuildError:
        raise
    except (tarfile.TarError, OSError) as exc:
        raise RecoveryBuildError(f"cannot extract pinned Dropbear archive: {exc}") from exc
    top = [p for p in dest.iterdir()]
    if len(top) != 1 or not top[0].is_dir():
        raise RecoveryBuildError(
            "Dropbear archive must contain exactly one top-level directory"
        )
    return top[0]


def _apply_patches(source_root: Path, patches: list[dict[str, Any]]) -> None:
    if not patches:
        return
    patch_tool = shutil.which("patch")
    if patch_tool is None:
        raise RecoveryBuildError("missing patch tool for local Dropbear patches")
    env = {
        "LC_ALL": "C",
        "LANG": "C",
        "TZ": "UTC",
        "PATH": "/usr/bin:/bin",
    }
    for entry in patches:
        try:
            cp = subprocess.run(
                [
                    patch_tool,
                    "-p1",
                    "--forward",
                    "--batch",
                    "--fuzz=0",
                    "--no-backup-if-mismatch",
                    "-d",
                    str(source_root),
                    "-i",
                    str(entry["abs_path"]),
                ],
                capture_output=True,
                text=True,
                env=env,
            )
        except OSError as exc:
            raise RecoveryBuildError(f"failed to execute patch: {exc}") from exc
        if cp.returncode != 0:
            detail = (cp.stderr or cp.stdout).strip()[:300]
            raise RecoveryBuildError(
                f"failed to apply local Dropbear patch {entry['path']} (rc={cp.returncode}): {detail}"
            )


def _generate_dropbear_configs(
    source_root: Path, header: dict[str, Any]
) -> tuple[bytes, bytes, bytes]:
    runtime_dir = header["RAPHAEL_RECOVERY_RUNTIME_DIR"]
    options = dict(DROPBEAR_OPTIONS)
    options.update(
        {
            "DROPBEAR_PIDFILE": f'"{runtime_dir}/dropbear.pid"',
            "RSA_PRIV_FILENAME": f'"{runtime_dir}/dropbear_rsa_host_key"',
            "ECDSA_PRIV_FILENAME": f'"{runtime_dir}/dropbear_ecdsa_host_key"',
            "ED25519_PRIV_FILENAME": f'"{runtime_dir}/dropbear_ed25519_host_key"',
        }
    )
    local_lines = [
        "/* SPDX-License-Identifier: BSD-2-Clause-Patent */",
        "/* Generated recovery Dropbear build options (T-M2-02); do not edit. */",
        "#ifndef RAPHAEL_DROPBEAR_LOCALOPTIONS_H",
        "#define RAPHAEL_DROPBEAR_LOCALOPTIONS_H",
    ]
    for name in sorted(options):
        local_lines.append(f"#define {name} {options[name]}")
    local_lines.append("#endif")
    localoptions = ("\n".join(local_lines) + "\n").encode("utf-8")

    config_lines = [
        "/* SPDX-License-Identifier: BSD-2-Clause-Patent */",
        "/* Generated deterministic Darwin/iOS Dropbear config.h (T-M2-02). */",
        "#ifndef RAPHAEL_DROPBEAR_CONFIG_H",
        "#define RAPHAEL_DROPBEAR_CONFIG_H",
    ]
    for name, value in DARWIN_CONFIG_DEFINES:
        config_lines.append(f"#define {name} {value}")
    config_lines.append("#endif")
    config = ("\n".join(config_lines) + "\n").encode("utf-8")

    default_options = source_root / "src" / "default_options.h"
    if not default_options.is_file():
        raise RecoveryBuildError("Dropbear source missing src/default_options.h")
    guard_lines = [
        "/* Generated from src/default_options.h by image/recovery/build.py */",
        "/* (same #ifndef wrapping as upstream src/ifndef_wrapper.sh). */",
    ]
    define_re = re.compile(r"^( *#define +([^ ]+) .*)$")
    for raw_line in default_options.read_text(encoding="utf-8").splitlines():
        match = define_re.match(raw_line)
        if match:
            guard_lines.extend(
                [f"#ifndef {match.group(2)}", match.group(1), "#endif"]
            )
        else:
            guard_lines.append(raw_line)
    guard = ("\n".join(guard_lines) + "\n").encode("utf-8")
    return config, localoptions, guard


def _parse_makefile_objects(
    text: str, variable: str, prefix: str, where: str
) -> list[str]:
    joined = re.sub(r"\\\r?\n", " ", text)
    match = re.search(rf"^\s*{re.escape(variable)}\s*=\s*(.*)$", joined, re.MULTILINE)
    if not match:
        raise RecoveryBuildError(f"Dropbear {where} missing {variable} object list")
    objects = []
    for token in match.group(1).split():
        if token.endswith(".o"):
            objects.append(f"{prefix}{token[:-2]}.c")
    if not objects:
        raise RecoveryBuildError(f"Dropbear {where} {variable} object list is empty")
    return sorted(set(objects))


def collect_dropbear_sources(
    source_root: Path,
) -> tuple[list[tuple[str, str, tuple[str, ...]]], int]:
    """Return (name, source, extra_flags) entries and object count.

    Mirrors the pinned Makefile.in object lists; libtomcrypt's generated
    aes_enc object is compiled from aes.c with -DENCRYPT_ONLY per its
    explicit Makefile rule.
    """
    main_makefile = source_root / "Makefile.in"
    ltc_makefile = source_root / "libtomcrypt" / "Makefile.in"
    ltm_makefile = source_root / "libtommath" / "Makefile.in"
    for path in (main_makefile, ltc_makefile, ltm_makefile):
        if not path.is_file():
            raise RecoveryBuildError(
                f"Dropbear source missing {path.relative_to(source_root).as_posix()}"
            )
    main_text = main_makefile.read_text(encoding="utf-8")
    main_objs: set[str] = set()
    for variable in ("_COMMONOBJS", "_CLISVROBJS", "_SVROBJS"):
        main_objs.update(_parse_makefile_objects(main_text, variable, "src/", "Makefile.in"))
    ltc_objs = _parse_makefile_objects(
        ltc_makefile.read_text(encoding="utf-8"), "OBJECTS", "libtomcrypt/", "libtomcrypt/Makefile.in"
    )
    ltm_objs = _parse_makefile_objects(
        ltm_makefile.read_text(encoding="utf-8"), "OBJECTS", "libtommath/", "libtommath/Makefile.in"
    )
    entries: list[tuple[str, str, tuple[str, ...]]] = []
    for rel in sorted(main_objs):
        if not (source_root / rel).is_file():
            raise RecoveryBuildError(f"Dropbear source file missing: {rel}")
        entries.append((rel, rel, ()))
    for rel in ltc_objs:
        source_rel = rel
        extra: tuple[str, ...] = ()
        if rel == "libtomcrypt/src/ciphers/aes/aes_enc.c":
            source_rel = "libtomcrypt/src/ciphers/aes/aes.c"
            extra = ("-DENCRYPT_ONLY",)
        if not (source_root / source_rel).is_file():
            raise RecoveryBuildError(f"Dropbear source file missing: {source_rel}")
        entries.append((rel, source_rel, extra))
    for rel in ltm_objs:
        if not (source_root / rel).is_file():
            raise RecoveryBuildError(f"Dropbear source file missing: {rel}")
        entries.append((rel, rel, ()))
    return entries, len(entries)


def _tool_env() -> dict[str, str]:
    fw = _framework()
    env = dict(fw.TOOL_ENV)
    env["SOURCE_DATE_EPOCH"] = "0"
    return env


def _run_tool_capture(
    argv: list[str],
    *,
    tool: str,
    cwd: Path,
    env_extra: dict[str, str] | None = None,
    timeout: int = 300,
) -> str:
    env = _tool_env()
    if env_extra:
        env.update(env_extra)
    try:
        cp = subprocess.run(
            argv, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RecoveryBuildError(f"failed to execute {tool}: {exc}") from exc
    if cp.returncode != 0:
        detail = (cp.stderr or cp.stdout).strip()
        if len(detail) > 6000:
            detail = detail[:6000] + "..."
        raise RecoveryBuildError(f"{tool} failed (rc={cp.returncode}): {detail}")
    return (cp.stdout or "") + (cp.stderr or "")


def _ldid_version(ldid_path: Path, pin_version: str, cwd: Path) -> str:
    output = _run_tool_capture([str(ldid_path)], tool="ldid", cwd=cwd, timeout=30)
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    version_line = next((line for line in lines if pin_version in line), None)
    if version_line is None:
        raise RecoveryBuildError(
            "ldid version output does not match the pinned version (pin rejected)"
        )
    if "/" in version_line or "\\" in version_line or len(version_line) > 120:
        version_line = next(
            (line for line in lines if pin_version in line and "/" not in line), None
        )
        if version_line is None or len(version_line) > 120:
            raise RecoveryBuildError("ldid version output is not a safe version string")
    return version_line


def _compile_dropbear(
    *,
    root: Path,
    source_root: Path,
    work_dir: Path,
    header: dict[str, Any],
    pins: dict[str, Any],
    dropbear_pin: dict[str, Any],
    toolchain: dict[str, Any],
    patches: list[dict[str, Any]],
) -> tuple[bytes, dict[str, Any]]:
    version_file = source_root / "src" / "sysoptions.h"
    if not version_file.is_file():
        raise RecoveryBuildError("Dropbear source missing src/sysoptions.h")
    if f'DROPBEAR_VERSION "{dropbear_pin["version"]}"' not in version_file.read_text(
        encoding="utf-8"
    ):
        raise RecoveryBuildError("Dropbear source version does not match the pin")
    config_bytes, localoptions_bytes, guard_bytes = _generate_dropbear_configs(
        source_root, header
    )
    gen_dir = work_dir / "gen"
    gen_dir.mkdir(parents=True, exist_ok=True)
    (gen_dir / "config.h").write_bytes(config_bytes)
    (gen_dir / "localoptions.h").write_bytes(localoptions_bytes)
    (gen_dir / "default_options_guard.h").write_bytes(guard_bytes)
    sources, source_count = collect_dropbear_sources(source_root)
    clang = toolchain["tools"]["clang"]["path"]
    linker = toolchain["tools"]["ld64_lld"]["path"]
    sdk = toolchain["sdk"]["path"]
    obj_dir = work_dir / "obj-dropbear"
    obj_dir.mkdir(parents=True, exist_ok=True)
    base_flags = [
        f"--target={pins['target_triple']}",
        "-isysroot",
        str(sdk),
        f"-miphoneos-version-min={pins['min_os_version']}",
        "-Os",
        "-fPIC",
        "-fno-ident",
        f"-ffile-prefix-map={source_root}=.",
        "-fdebug-compilation-dir=.",
        "-DLOCALOPTIONS_H_EXISTS",
        "-DDROPBEAR_SERVER",
    ]
    include_flags = [
        f"-I{gen_dir}",
        f"-I{source_root / 'src'}",
        f"-I{source_root / 'libtomcrypt' / 'src' / 'headers'}",
        f"-I{source_root / 'libtomcrypt'}",
        f"-I{source_root / 'libtommath'}",
    ]
    objects: list[Path] = []
    for index, (rel, source_rel, extra_flags) in enumerate(sources):
        obj_path = obj_dir / f"{index:04d}_{rel.replace('/', '__')}.o"
        cmd = [str(clang), *base_flags, *include_flags]
        if rel.startswith("libtomcrypt/"):
            cmd.append("-DLTC_SOURCE")
        cmd.extend(extra_flags)
        cmd.extend(["-c", source_rel, "-o", str(obj_path)])
        _run_tool_capture(cmd, tool="clang", cwd=source_root)
        if not obj_path.is_file():
            raise RecoveryBuildError(f"clang did not produce object for Dropbear source {source_rel}")
        objects.append(obj_path)
    out_path = work_dir / "dropbear"
    link_cmd = [
        str(linker),
        "-arch",
        pins["target_arch"],
        "-platform_version",
        "ios",
        pins["min_os_version"],
        toolchain["sdk"]["version"],
        "-syslibroot",
        str(sdk),
        "-o",
        str(out_path),
        "-e",
        "_main",
        *[str(obj) for obj in objects],
        "-lSystem",
    ]
    _run_tool_capture(link_cmd, tool=toolchain["linker"], cwd=work_dir)
    if not out_path.is_file():
        raise RecoveryBuildError("linker did not produce Dropbear executable")
    entitlements = load_entitlements(root)["dropbear"]
    ldid_path = toolchain["tools"]["ldid"]["path"]
    ldid_cmd = [
        str(ldid_path),
        *pins["signing_flags"],
        f"-S{entitlements['abs_path']}",
        str(out_path),
    ]
    _run_tool_capture(ldid_cmd, tool="ldid", cwd=root)
    signed = out_path.read_bytes()
    _validate_executable(
        signed,
        "dropbear",
        pins["target_arch"],
        entitlements["obj"],
    )
    stable_flags = [
        f"--target={pins['target_triple']}",
        f"-miphoneos-version-min={pins['min_os_version']}",
        "-Os",
        "-fPIC",
        "-fno-ident",
        "-ffile-prefix-map=<extracted-source>=.",
        "-fdebug-compilation-dir=.",
        "-DLOCALOPTIONS_H_EXISTS",
        "-DDROPBEAR_SERVER",
    ]
    meta = {
        "source_patched": bool(patches),
        "patch_state": "patched" if patches else "unpatched",
        "patches": [
            {
                "path": p["path"],
                "sha256": p["sha256"],
                "origin": p["origin"],
                "license": p["license"],
            }
            for p in patches
        ],
        "config_sha256": _sha256_bytes(config_bytes),
        "localoptions_sha256": _sha256_bytes(localoptions_bytes),
        "default_options_guard_sha256": _sha256_bytes(guard_bytes),
        "compile_flags": stable_flags,
        "options": [
            f"{name}={value}"
            for name, value in sorted(
                {
                    **DROPBEAR_OPTIONS,
                    "DROPBEAR_PIDFILE": f'"{header["RAPHAEL_RECOVERY_RUNTIME_DIR"]}/dropbear.pid"',
                    "RSA_PRIV_FILENAME": f'"{header["RAPHAEL_RECOVERY_RUNTIME_DIR"]}/dropbear_rsa_host_key"',
                    "ECDSA_PRIV_FILENAME": f'"{header["RAPHAEL_RECOVERY_RUNTIME_DIR"]}/dropbear_ecdsa_host_key"',
                    "ED25519_PRIV_FILENAME": f'"{header["RAPHAEL_RECOVERY_RUNTIME_DIR"]}/dropbear_ed25519_host_key"',
                }.items()
            )
        ],
        "object_count": source_count,
    }
    return signed, meta


def _compile_init(
    *,
    root: Path,
    work_dir: Path,
    pins: dict[str, Any],
    toolchain: dict[str, Any],
) -> bytes:
    clang = toolchain["tools"]["clang"]["path"]
    linker = toolchain["tools"]["ld64_lld"]["path"]
    sdk = toolchain["sdk"]["path"]
    obj_dir = work_dir / "obj-init"
    obj_dir.mkdir(parents=True, exist_ok=True)
    base_flags = [
        f"--target={pins['target_triple']}",
        "-isysroot",
        str(sdk),
        f"-miphoneos-version-min={pins['min_os_version']}",
        "-std=c11",
        "-O2",
        "-fPIC",
        "-fno-ident",
        f"-ffile-prefix-map={root}=.",
        "-fdebug-compilation-dir=.",
        "-Wall",
        "-Wextra",
    ]
    include_flags = [f"-I{root / rel}" for rel in INIT_INCLUDE_DIRS]
    objects: list[Path] = []
    for rel in INIT_SOURCES:
        src_path = root / rel
        if not src_path.is_file():
            raise RecoveryBuildError(f"missing recovery init source: {rel}")
        obj_path = obj_dir / (Path(rel).stem + ".o")
        cmd = [str(clang), *base_flags, *include_flags, "-c", rel, "-o", str(obj_path)]
        _run_tool_capture(cmd, tool="clang", cwd=root)
        if not obj_path.is_file():
            raise RecoveryBuildError(f"clang did not produce object for {rel}")
        objects.append(obj_path)
    out_path = work_dir / "init"
    link_cmd = [
        str(linker),
        "-arch",
        pins["target_arch"],
        "-platform_version",
        "ios",
        pins["min_os_version"],
        toolchain["sdk"]["version"],
        "-syslibroot",
        str(sdk),
        "-o",
        str(out_path),
        "-e",
        "_main",
        *[str(obj) for obj in objects],
        "-lSystem",
    ]
    _run_tool_capture(link_cmd, tool=toolchain["linker"], cwd=root)
    if not out_path.is_file():
        raise RecoveryBuildError("linker did not produce recovery init executable")
    entitlements = load_entitlements(root)["init"]
    ldid_path = toolchain["tools"]["ldid"]["path"]
    ldid_cmd = [
        str(ldid_path),
        *pins["signing_flags"],
        f"-S{entitlements['abs_path']}",
        str(out_path),
    ]
    _run_tool_capture(ldid_cmd, tool="ldid", cwd=root)
    signed = out_path.read_bytes()
    _validate_executable(
        signed,
        "init",
        pins["target_arch"],
        entitlements["obj"],
    )
    return signed


def _validate_executable(
    data: bytes,
    name: str,
    target_arch: str,
    entitlements_obj: dict[str, Any],
) -> dict[str, Any]:
    fw = _framework()
    try:
        info = fw.parse_macho(data, f"{name} (signed)")
        fw.validate_macho_target(info, f"{name} (signed)", target_arch)
        if info["filetype"] != fw.TARGET_KINDS["executable"]:
            raise RecoveryBuildError(f"{name}: Mach-O filetype must be MH_EXECUTE")
        signature = fw.parse_code_signature(
            data, f"{name} (signed)", entitlements_obj=entitlements_obj
        )
    except RecoveryBuildError:
        raise
    except Exception as exc:  # framework UserlandBuildError -> recovery failure
        raise RecoveryBuildError(str(exc)) from exc
    if signature is None:
        raise RecoveryBuildError(f"{name}: ldid returned success but no valid signature is present")
    return {"macho": info, "signature": signature}


# ---------------------------------------------------------------------------
# Manifest / build / verify
# ---------------------------------------------------------------------------
def _validate_output_path(root: Path, output: Path) -> None:
    if output.exists():
        if output.is_symlink() or not output.is_dir():
            raise RecoveryBuildError(f"output path is not a directory: {output}")
    rel = _relative_to_root(root, output)
    if rel is not None:
        parts = rel.split("/")
        if parts[0] != "artifacts" or rel == "artifacts":
            raise RecoveryBuildError(
                f"output must be under gitignored artifacts/ (or outside the repository): {rel}"
            )
    if output == root or output == root / "artifacts":
        raise RecoveryBuildError(
            "output must be a dedicated subdirectory, not the repository root or artifacts root"
        )


def _resolve_version(root: Path, version: str | None) -> str:
    if version is None:
        path = root / "VERSION"
        if not path.is_file():
            raise RecoveryBuildError("missing VERSION file")
        version = path.read_text(encoding="utf-8").strip()
    if not VERSION_RE.fullmatch(version):
        raise RecoveryBuildError(f"invalid version string: {version!r}")
    return version


def _required_payload_files(header: dict[str, Any]) -> set[str]:
    return {
        header["RAPHAEL_RECOVERY_INIT_PATH"].lstrip("/"),
        header["RAPHAEL_RECOVERY_SSHD_PATH"].lstrip("/"),
        header["RAPHAEL_RECOVERY_NETWORK_CONFIG_PATH"].lstrip("/"),
        header["RAPHAEL_RECOVERY_AUTHORIZED_KEYS_PATH"].lstrip("/"),
        header["RAPHAEL_RECOVERY_LAUNCHD_PLIST_PATH"].lstrip("/"),
        ORIGIN_PAYLOAD_PATH,
    }


def _manifest(
    *,
    version: str,
    header: dict[str, Any],
    board_sha: str,
    network: dict[str, Any],
    pin: dict[str, Any],
    files: list[dict[str, Any]],
    authorized_count: int,
    authorized_sha: str,
    sshd_build: dict[str, Any],
    signing: dict[str, Any],
    toolchain_manifest: dict[str, Any],
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "contract_version": header["RAPHAEL_RECOVERY_PAYLOAD_CONTRACT_VERSION"],
        "format": FORMAT_USTAR,
        "target_abi": TARGET_ABI_ARM64,
        "target_platform": TARGET_PLATFORM,
        "version": version,
        "board": {"path": BOARD_REL, "sha256": board_sha},
        "network": network,
        "channels": {
            "ssh_port": header["RAPHAEL_RECOVERY_SSH_PORT"],
            "kernel_log_udp_port": header["RAPHAEL_RECOVERY_LOG_UDP_PORT"],
        },
        "files": sorted(files, key=lambda item: item["path"]),
        "authorized_keys": {
            "present": True,
            "count": authorized_count,
            "sha256": authorized_sha,
            "key_types": ["ssh-ed25519"],
        },
        "sshd": {
            "name": pin["name"],
            "version": pin["version"],
            "tag": pin["tag"],
            "commit": pin["commit"],
            "archive_sha256": pin["archive_sha256"],
            "license": pin["license"],
            "build": sshd_build,
        },
        "signing": signing,
        "toolchain": toolchain_manifest,
        "blockers": [
            "device execution of recovery payload init/dropbear requires T-M2-16 AMFI/entitlements/runtime evidence",
            "root home path /private/var/root/.ssh/authorized_keys requires on-device /etc/passwd verification (T-M2-16)",
            "runtime/overlay.toml entries for the recovery payload are not yet declared (follow-up to T-M2-13)",
        ],
    }


def _toolchain_manifest(
    pins: dict[str, Any], toolchain: dict[str, Any], ldid_version: str
) -> dict[str, Any]:
    return {
        "mode": toolchain["mode"],
        "target_triple": pins["target_triple"],
        "target_arch": pins["target_arch"],
        "min_os_version": pins["min_os_version"],
        "compiler": "clang",
        "compiler_sha256": toolchain["tools"]["clang"]["sha256"],
        "linker": toolchain["linker"],
        "linker_sha256": toolchain["tools"]["ld64_lld"]["sha256"],
        "signer": "ldid",
        "signer_sha256": toolchain["tools"]["ldid"]["sha256"],
        "ldid_version": ldid_version,
        "xcrun_sha256": (
            toolchain["xcrun"]["sha256"] if toolchain.get("xcrun") is not None else None
        ),
        "sdk": {
            "canonical_name": toolchain["sdk"]["canonical_name"],
            "version": toolchain["sdk"]["version"],
        },
        "signing_flags": list(pins["signing_flags"]),
        "prebuilt_target_binaries_allowed": False,
        "tooling_pin_sha256": pins["tooling_sha256"],
        "gpu_userland_pin_sha256": pins["gpu_userland_sha256"],
    }


def _signing_manifest(
    *,
    init_info: dict[str, Any],
    dropbear_info: dict[str, Any],
    ldid_version: str,
    entitlements: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for name, info in (("init", init_info), ("dropbear", dropbear_info)):
        sig = info["signature"]
        ent = entitlements[name]
        result[name] = {
            "tool": "ldid",
            "version": ldid_version,
            "flags": ["-Cadhoc"],
            "entitlements": {"path": ent["path"], "sha256": ent["sha256"]},
            "code_directory_flags": sig["code_directory_flags"],
            "adhoc": True,
            "embedded_entitlements_sha256": sig["embedded_entitlements_sha256"],
        }
    return result


def _resolve_toolchain(
    root: Path,
    *,
    config_path: str | None,
    cli: dict[str, str | None] | None,
    platform_system: str | None = None,
):
    fw = _framework()
    pins, pin_errors = fw.load_pins(root)
    if pin_errors or pins is None:
        raise RecoveryBuildError("\n".join(pin_errors or ["pin validation failed"]))
    toolchain, tc_errors = fw.resolve_toolchain(
        root,
        config_path=config_path,
        cli=cli,
        env=None,
        platform_system=platform_system,
    )
    if tc_errors or toolchain is None:
        raise RecoveryBuildError(
            "\n".join(tc_errors or ["toolchain resolution failed"])
        )
    return pins, toolchain


def build_recovery(
    root: Path,
    *,
    output: Path | None = None,
    version: str | None = None,
    authorized_keys: str | None = None,
    cache_dir: Path | None = None,
    config_path: str | None = None,
    cli: dict[str, str | None] | None = None,
    platform_system: str | None = None,
) -> dict[str, Any]:
    """Build the recovery payload; returns manifest dict; atomic publish."""
    root = root.resolve()
    header = load_contract_header(root)
    network, board_sha = resolve_network(root, header)
    version_text = _resolve_version(root, version)
    pin = validate_dropbear_pin(root)
    cache = (cache_dir or (root / DEFAULT_CACHE_REL)).resolve()
    archive = load_dropbear_archive(root, cache, pin)
    patches = load_patch_metadata(root)
    keys = load_authorized_keys(root, authorized_keys)
    entitlements = load_entitlements(root)
    pins, toolchain = _resolve_toolchain(
        root, config_path=config_path, cli=cli, platform_system=platform_system
    )
    if pins["target_arch"] not in ("arm64", "arm64e"):
        raise RecoveryBuildError("unsupported toolchain target_arch")
    ldid_version = _ldid_version(
        toolchain["tools"]["ldid"]["path"],
        tomllib.loads((root / TOOLING_PIN).read_text(encoding="utf-8"))["ldid"]["version"],
        root,
    )
    output_path = (
        Path(output)
        if output is not None
        else root / DEFAULT_OUTPUT_REL / version_text
    )
    if not output_path.is_absolute():
        output_path = root / output_path
    output_path = output_path.resolve()
    _validate_output_path(root, output_path)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".raphael-recovery-", dir=str(output_path.parent)))
    published = False
    try:
        work = stage / ".work"
        work.mkdir()
        src_extract = work / "dropbear-extract"
        src_extract.mkdir()
        source_root = _safe_extract_tarball(archive, src_extract)
        _apply_patches(source_root, patches)
        dropbear_bytes, sshd_build = _compile_dropbear(
            root=root,
            source_root=source_root,
            work_dir=work,
            header=header,
            pins=pins,
            dropbear_pin=pin,
            toolchain=toolchain,
            patches=patches,
        )
        init_bytes = _compile_init(
            root=root, work_dir=work, pins=pins, toolchain=toolchain
        )
        network_conf = generate_network_conf(network, header)
        plist_bytes = generate_launchd_plist(header)
        origin_bytes = generate_origin_toml(pin, patches, header)

        payload_files: dict[str, bytes] = {
            header["RAPHAEL_RECOVERY_INIT_PATH"].lstrip("/"): init_bytes,
            header["RAPHAEL_RECOVERY_SSHD_PATH"].lstrip("/"): dropbear_bytes,
            header["RAPHAEL_RECOVERY_NETWORK_CONFIG_PATH"].lstrip("/"): network_conf,
            header["RAPHAEL_RECOVERY_AUTHORIZED_KEYS_PATH"].lstrip("/"): keys["content"],
            header["RAPHAEL_RECOVERY_LAUNCHD_PLIST_PATH"].lstrip("/"): plist_bytes,
            ORIGIN_PAYLOAD_PATH: origin_bytes,
        }
        payload_modes: dict[str, str] = {
            header["RAPHAEL_RECOVERY_INIT_PATH"].lstrip("/"): "0755",
            header["RAPHAEL_RECOVERY_SSHD_PATH"].lstrip("/"): "0755",
            header["RAPHAEL_RECOVERY_NETWORK_CONFIG_PATH"].lstrip("/"): "0644",
            header["RAPHAEL_RECOVERY_AUTHORIZED_KEYS_PATH"].lstrip("/"): "0600",
            header["RAPHAEL_RECOVERY_LAUNCHD_PLIST_PATH"].lstrip("/"): "0644",
            ORIGIN_PAYLOAD_PATH: "0644",
        }
        if set(payload_files) != _required_payload_files(header):
            raise RecoveryBuildError("internal payload file tree does not match contract paths")
        files_meta: list[dict[str, Any]] = []
        for rel in sorted(payload_files):
            data = payload_files[rel]
            files_meta.append(
                {
                    "path": rel,
                    "size": len(data),
                    "sha256": _sha256_bytes(data),
                    "mode": payload_modes[rel],
                    "owner": "root:wheel",
                }
            )
        payload_dir = stage / "payload"
        for rel in sorted(payload_files):
            dest = payload_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(payload_files[rel])
            os.chmod(dest, int(payload_modes[rel], 8))
        manifest = _manifest(
            version=version_text,
            header=header,
            board_sha=board_sha,
            network=network,
            pin=pin,
            files=files_meta,
            authorized_count=keys["count"],
            authorized_sha=keys["sha256"],
            sshd_build=sshd_build,
            signing=_signing_manifest(
                init_info=_validate_executable(
                    init_bytes,
                    "init",
                    pins["target_arch"],
                    entitlements["init"]["obj"],
                ),
                dropbear_info=_validate_executable(
                    dropbear_bytes,
                    "dropbear",
                    pins["target_arch"],
                    entitlements["dropbear"]["obj"],
                ),
                ldid_version=ldid_version,
                entitlements=entitlements,
            ),
            toolchain_manifest=_toolchain_manifest(pins, toolchain, ldid_version),
        )
        manifest_bytes = (
            json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        ).encode("utf-8")
        (stage / "manifest.json").write_bytes(manifest_bytes)
        (stage / f"raphael-recovery-{version_text}.tar").write_bytes(
            _tar_bytes(payload_files, payload_modes)
        )
        shutil.rmtree(work)
        # Validate the staged output against manifest/tar/payload semantics.
        verify_errors = validate_recovery_output(root, stage)
        if verify_errors:
            raise RecoveryBuildError(
                "built recovery payload failed self-verification:\n"
                + "\n".join(verify_errors)
            )
        if output_path.exists():
            shutil.rmtree(output_path)
        os.replace(stage, output_path)
        published = True
        return manifest
    finally:
        if not published and stage.exists():
            shutil.rmtree(stage, ignore_errors=True)


# ---------------------------------------------------------------------------
# Verification
# ---------------------------------------------------------------------------
def _check_exact_keys(
    value: object, required: set[str], where: str, errors: list[str]
) -> bool:
    if not isinstance(value, dict):
        errors.append(f"{where} must be an object")
        return False
    missing = sorted(required - set(value))
    extra = sorted(set(value) - required)
    if missing:
        errors.append(f"{where} missing key(s): {', '.join(missing)}")
    if extra:
        errors.append(f"{where} unknown key(s): {', '.join(extra)}")
    return not missing and not extra


def _scan_manifest_leaks(manifest: object, errors: list[str]) -> None:
    text = json.dumps(manifest, ensure_ascii=False, sort_keys=True)
    if PRIVATE_BEGIN_TOKEN in text and PRIVATE_MARKER_TOKEN in text:
        errors.append("manifest contains private key marker")
    if OPENSSH_PRIVATE_TOKEN in text:
        errors.append("manifest contains private key marker")
    if KEY_MATERIAL_SCAN_RE.search(text):
        errors.append("manifest contains authorized_keys material (must be digest only)")
    if POSIX_MAC_RE.search(text):
        errors.append("manifest contains MAC-like private value")
    for pattern in PRIVATE_PATH_PATTERNS:
        if pattern.search(text):
            errors.append("manifest contains private input/home path pattern")


def validate_manifest_schema(
    manifest: object, root: Path, header: dict[str, Any]
) -> list[str]:
    errors: list[str] = []
    if not isinstance(manifest, dict):
        return ["manifest root must be an object"]
    required_top = {
        "schema_version",
        "contract_version",
        "format",
        "target_abi",
        "target_platform",
        "version",
        "board",
        "network",
        "channels",
        "files",
        "authorized_keys",
        "sshd",
        "signing",
        "toolchain",
        "blockers",
    }
    if not _check_exact_keys(manifest, required_top, "manifest", errors):
        # continue checking present fields where possible
        pass
    if manifest.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version must be {SCHEMA_VERSION}")
    if manifest.get("contract_version") != header["RAPHAEL_RECOVERY_PAYLOAD_CONTRACT_VERSION"]:
        errors.append("contract_version does not match the contract header")
    if manifest.get("format") != FORMAT_USTAR:
        errors.append(f"format must be {FORMAT_USTAR!r}")
    if manifest.get("target_abi") != TARGET_ABI_ARM64:
        errors.append(f"target_abi must be {TARGET_ABI_ARM64!r}")
    if manifest.get("target_platform") != TARGET_PLATFORM:
        errors.append(f"target_platform must be {TARGET_PLATFORM!r}")
    version = manifest.get("version")
    if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
        errors.append("version must be a valid version string")
    board = manifest.get("board")
    if isinstance(board, dict):
        if set(board) != {"path", "sha256"}:
            errors.append("board must have exactly path and sha256")
        elif board.get("path") != BOARD_REL:
            errors.append(f"board.path must be {BOARD_REL!r}")
        if not isinstance(board.get("sha256"), str) or not SHA256_RE.fullmatch(str(board.get("sha256"))):
            errors.append("board.sha256 must be 64-char lowercase hex")
        else:
            board_path = root / BOARD_REL
            if not board_path.is_file():
                errors.append("board file missing for manifest verification")
            elif _sha256_file(board_path) != board["sha256"]:
                errors.append("board.sha256 does not match boards/raphael/board.toml")
    else:
        errors.append("board must be an object")
    expected_network = {
        "interface": header["RAPHAEL_RECOVERY_NET_IFNAME"],
        "device_ipv4": header["RAPHAEL_RECOVERY_NET_DEVICE_IPV4"],
        "prefix_len": header["RAPHAEL_RECOVERY_NET_PREFIX_LEN"],
        "gateway_ipv4": header["RAPHAEL_RECOVERY_NET_GATEWAY_IPV4"],
        "dns_ipv4": header["RAPHAEL_RECOVERY_NET_DNS_IPV4"],
    }
    network = manifest.get("network")
    if not isinstance(network, dict):
        errors.append("network must be an object")
    else:
        if set(network) != set(expected_network):
            errors.append("network fields do not match contract object keys")
        if network != expected_network:
            errors.append("network does not match contract header/board facts")
    channels = manifest.get("channels")
    expected_channels = {
        "ssh_port": header["RAPHAEL_RECOVERY_SSH_PORT"],
        "kernel_log_udp_port": header["RAPHAEL_RECOVERY_LOG_UDP_PORT"],
    }
    if not isinstance(channels, dict) or set(channels) != set(expected_channels):
        errors.append("channels must be an object with ssh_port/kernel_log_udp_port")
    elif channels != expected_channels:
        errors.append("channels do not match contract header")

    files = manifest.get("files")
    required_paths = _required_payload_files(header)
    if not isinstance(files, list) or not files:
        errors.append("files must be a non-empty list")
    else:
        seen: set[str] = set()
        paths: list[str] = []
        for index, item in enumerate(files):
            where = f"files[{index}]"
            if not isinstance(item, dict):
                errors.append(f"{where}: must be an object")
                continue
            if set(item) != {"path", "size", "sha256", "mode", "owner"}:
                errors.append(f"{where}: must have exactly path/size/sha256/mode/owner")
                continue
            rel = item.get("path")
            if (
                not isinstance(rel, str)
                or not rel
                or rel.startswith("/")
                or "\\" in rel
                or "\x00" in rel
                or any(part in ("", ".", "..") for part in rel.split("/"))
            ):
                errors.append(f"{where}.path is not a safe relative path")
                continue
            if rel in seen:
                errors.append(f"{where}.path duplicate {rel}")
            seen.add(rel)
            paths.append(rel)
            if type(item.get("size")) is not int or item["size"] < 0:
                errors.append(f"{where}.size must be a non-negative integer")
            if not isinstance(item.get("sha256"), str) or not SHA256_RE.fullmatch(
                str(item.get("sha256"))
            ):
                errors.append(f"{where}.sha256 must be 64-char lowercase hex")
            if not isinstance(item.get("mode"), str) or not MODE_RE.fullmatch(
                str(item.get("mode"))
            ):
                errors.append(f"{where}.mode must be a 4-digit octal string (0xxx)")
            elif rel in required_paths:
                expected_mode = {
                    header["RAPHAEL_RECOVERY_INIT_PATH"].lstrip("/"): "0755",
                    header["RAPHAEL_RECOVERY_SSHD_PATH"].lstrip("/"): "0755",
                    header["RAPHAEL_RECOVERY_NETWORK_CONFIG_PATH"].lstrip("/"): "0644",
                    header["RAPHAEL_RECOVERY_AUTHORIZED_KEYS_PATH"].lstrip("/"): "0600",
                    header["RAPHAEL_RECOVERY_LAUNCHD_PLIST_PATH"].lstrip("/"): "0644",
                    ORIGIN_PAYLOAD_PATH: "0644",
                }[rel]
                if item["mode"] != expected_mode:
                    errors.append(f"{where}.mode must be {expected_mode} for {rel}")
            if item.get("owner") != "root:wheel":
                errors.append(f"{where}.owner must be root:wheel")
        if paths != sorted(paths):
            errors.append("files must be sorted by path")
        if set(seen) != required_paths:
            errors.append(
                "files list does not exactly match the recovery contract payload file tree"
            )

    auth = manifest.get("authorized_keys")
    if not isinstance(auth, dict):
        errors.append("authorized_keys must be an object")
    else:
        if set(auth) != {"present", "count", "sha256", "key_types"}:
            errors.append("authorized_keys must contain only present/count/sha256/key_types")
        if auth.get("present") is not True:
            errors.append("authorized_keys.present must be true")
        if type(auth.get("count")) is not int or auth["count"] < 1:
            errors.append("authorized_keys.count must be a positive integer")
        if not isinstance(auth.get("sha256"), str) or not SHA256_RE.fullmatch(
            str(auth.get("sha256"))
        ):
            errors.append("authorized_keys.sha256 must be 64-char lowercase hex")
        if auth.get("key_types") != ["ssh-ed25519"]:
            errors.append("authorized_keys.key_types must be ['ssh-ed25519']")

    root_pin = validate_dropbear_pin(root)
    sshd = manifest.get("sshd")
    if not isinstance(sshd, dict):
        errors.append("sshd must be an object")
    else:
        required_sshd = {"name", "version", "tag", "commit", "archive_sha256", "license", "build"}
        if set(sshd) != required_sshd:
            errors.append("sshd fields do not match the manifest contract")
        for key in ("name", "version", "tag", "commit", "archive_sha256", "license"):
            if sshd.get(key) != root_pin[key]:
                errors.append(f"sshd.{key} does not match pinned pins/tooling.toml [dropbear]")
        build = sshd.get("build")
        if not isinstance(build, dict):
            errors.append("sshd.build must be an object")
        else:
            required_build = {
                "source_patched",
                "patch_state",
                "patches",
                "config_sha256",
                "localoptions_sha256",
                "default_options_guard_sha256",
                "compile_flags",
                "options",
                "object_count",
            }
            if set(build) != required_build:
                errors.append("sshd.build fields do not match the manifest contract")
            for key in (
                "config_sha256",
                "localoptions_sha256",
                "default_options_guard_sha256",
            ):
                if not isinstance(build.get(key), str) or not SHA256_RE.fullmatch(
                    str(build.get(key))
                ):
                    errors.append(f"sshd.build.{key} must be 64-char lowercase hex")
            if type(build.get("source_patched")) is not bool:
                errors.append("sshd.build.source_patched must be boolean")
            if build.get("patch_state") not in ("patched", "unpatched"):
                errors.append("sshd.build.patch_state must be patched or unpatched")
            if (build.get("patch_state") == "patched") != (build.get("source_patched") is True):
                errors.append("sshd.build patch_state/source_patched mismatch")
            patches_list = build.get("patches")
            if not isinstance(patches_list, list):
                errors.append("sshd.build.patches must be a list")
            else:
                for pindex, entry in enumerate(patches_list):
                    if not isinstance(entry, dict) or set(entry) != {
                        "path",
                        "sha256",
                        "origin",
                        "license",
                    }:
                        errors.append(f"sshd.build.patches[{pindex}] has invalid fields")
                        continue
                    if not isinstance(entry.get("sha256"), str) or not SHA256_RE.fullmatch(
                        str(entry.get("sha256"))
                    ):
                        errors.append(f"sshd.build.patches[{pindex}].sha256 invalid")
                    for key in ("path", "origin", "license"):
                        if not isinstance(entry.get(key), str) or not entry[key].strip():
                            errors.append(f"sshd.build.patches[{pindex}].{key} must be non-empty")
            flags = build.get("compile_flags")
            if not isinstance(flags, list) or not flags or not all(
                isinstance(item, str) and item and not item.startswith("/")
                and "/tmp" not in item for item in flags
            ):
                errors.append("sshd.build.compile_flags must be safe deterministic flags")
            options = build.get("options")
            if not isinstance(options, list) or not options or not all(
                isinstance(item, str) and "=" in item and not item.startswith("/")
                for item in options
            ):
                errors.append("sshd.build.options must be a list of NAME=VALUE strings")
            else:
                option_map = dict(
                    item.split("=", 1) for item in options if isinstance(item, str) and "=" in item
                )
                for required_opt in (
                    "DROPBEAR_SVR_PASSWORD_AUTH=0",
                    "DROPBEAR_SVR_PAM_AUTH=0",
                    "DROPBEAR_SVR_PUBKEY_AUTH=1",
                    "DROPBEAR_SVR_LOCALTCPFWD=0",
                    "DROPBEAR_SVR_REMOTETCPFWD=0",
                    "DROPBEAR_SVR_AGENTFWD=0",
                    "DROPBEAR_X11FWD=0",
                    "DROPBEAR_SFTPSERVER=0",
                    "DROPBEAR_DELAY_HOSTKEY=1",
                ):
                    if required_opt not in options:
                        errors.append(f"sshd.build.options missing {required_opt}")
                _ = option_map
            if type(build.get("object_count")) is not int or build["object_count"] < 1:
                errors.append("sshd.build.object_count must be a positive integer")

    signing = manifest.get("signing")
    if not isinstance(signing, dict):
        errors.append("signing must be an object")
    else:
        if set(signing) != {"init", "dropbear"}:
            errors.append("signing must contain exactly init and dropbear entries")
        for name in ("init", "dropbear"):
            entry = signing.get(name)
            if not isinstance(entry, dict):
                errors.append(f"signing.{name} must be an object")
                continue
            if set(entry) != {
                "tool",
                "version",
                "flags",
                "entitlements",
                "code_directory_flags",
                "adhoc",
                "embedded_entitlements_sha256",
            }:
                errors.append(f"signing.{name} has invalid fields")
                continue
            if entry.get("tool") != "ldid":
                errors.append(f"signing.{name}.tool must be ldid")
            if not isinstance(entry.get("version"), str) or not entry["version"].strip():
                errors.append(f"signing.{name}.version must be non-empty")
            if entry.get("flags") != ["-Cadhoc"]:
                errors.append(f"signing.{name}.flags must be exactly ['-Cadhoc']")
            ent = entry.get("entitlements")
            if not isinstance(ent, dict) or set(ent) != {"path", "sha256"}:
                errors.append(f"signing.{name}.entitlements must be path/sha256")
            else:
                if ent.get("path") != ENTITLEMENTS_REL[name]:
                    errors.append(f"signing.{name}.entitlements.path mismatch")
                if not isinstance(ent.get("sha256"), str) or not SHA256_RE.fullmatch(
                    str(ent.get("sha256"))
                ):
                    errors.append(f"signing.{name}.entitlements.sha256 invalid")
                else:
                    ent_path = root / ENTITLEMENTS_REL[name]
                    if not ent_path.is_file():
                        errors.append(f"missing entitlements source {ENTITLEMENTS_REL[name]}")
                    elif _sha256_file(ent_path) != ent["sha256"]:
                        errors.append(f"signing.{name}.entitlements.sha256 mismatch")
            if type(entry.get("code_directory_flags")) is not int or not (
                entry["code_directory_flags"] & 0x2
            ):
                errors.append(f"signing.{name}.code_directory_flags must include CS_ADHOC 0x2")
            if entry.get("adhoc") is not True:
                errors.append(f"signing.{name}.adhoc must be true")
            if not isinstance(entry.get("embedded_entitlements_sha256"), str) or not SHA256_RE.fullmatch(
                str(entry.get("embedded_entitlements_sha256"))
            ):
                errors.append(f"signing.{name}.embedded_entitlements_sha256 invalid")

    toolchain = manifest.get("toolchain")
    if not isinstance(toolchain, dict):
        errors.append("toolchain must be an object")
    else:
        required_tc = {
            "mode",
            "target_triple",
            "target_arch",
            "min_os_version",
            "compiler",
            "compiler_sha256",
            "linker",
            "linker_sha256",
            "signer",
            "signer_sha256",
            "ldid_version",
            "xcrun_sha256",
            "sdk",
            "signing_flags",
            "prebuilt_target_binaries_allowed",
            "tooling_pin_sha256",
            "gpu_userland_pin_sha256",
        }
        if set(toolchain) != required_tc:
            errors.append("toolchain fields do not match the manifest contract")
        fw = _framework()
        pins_data, pin_errors = fw.load_pins(root)
        if pin_errors or pins_data is None:
            errors.extend(pin_errors or ["pin validation failed"])
        else:
            if toolchain.get("mode") not in ("explicit", "xcode"):
                errors.append("toolchain.mode must be explicit or xcode")
            expected_linker = (
                "ld64.lld" if toolchain.get("mode") == "explicit" else "xcode-ld"
            )
            if toolchain.get("linker") != expected_linker:
                errors.append("toolchain.linker does not match mode")
            if toolchain.get("target_triple") != pins_data["target_triple"]:
                errors.append("toolchain.target_triple does not match pins")
            if toolchain.get("target_arch") != pins_data["target_arch"]:
                errors.append("toolchain.target_arch does not match pins")
            if toolchain.get("min_os_version") != pins_data["min_os_version"]:
                errors.append("toolchain.min_os_version does not match pins")
            if toolchain.get("signing_flags") != ["-Cadhoc"]:
                errors.append("toolchain.signing_flags must be ['-Cadhoc']")
            if toolchain.get("tooling_pin_sha256") != pins_data["tooling_sha256"]:
                errors.append("toolchain.tooling_pin_sha256 mismatch")
            if toolchain.get("gpu_userland_pin_sha256") != pins_data["gpu_userland_sha256"]:
                errors.append("toolchain.gpu_userland_pin_sha256 mismatch")
        if toolchain.get("compiler") != "clang" or toolchain.get("signer") != "ldid":
            errors.append("toolchain compiler/signer mismatch")
        for key in ("compiler_sha256", "linker_sha256", "signer_sha256"):
            if not isinstance(toolchain.get(key), str) or not SHA256_RE.fullmatch(
                str(toolchain.get(key))
            ):
                errors.append(f"toolchain.{key} invalid")
        if toolchain.get("mode") == "xcode":
            if not isinstance(toolchain.get("xcrun_sha256"), str) or not SHA256_RE.fullmatch(
                str(toolchain.get("xcrun_sha256"))
            ):
                errors.append("toolchain.xcrun_sha256 required in xcode mode")
        elif toolchain.get("xcrun_sha256") is not None:
            errors.append("toolchain.xcrun_sha256 must be null in explicit mode")
        if not isinstance(toolchain.get("ldid_version"), str) or not toolchain["ldid_version"].strip():
            errors.append("toolchain.ldid_version must be non-empty")
        sdk_cfg = toolchain.get("sdk")
        if not isinstance(sdk_cfg, dict) or set(sdk_cfg) != {"canonical_name", "version"}:
            errors.append("toolchain.sdk must be canonical_name/version")
        else:
            canonical = sdk_cfg.get("canonical_name")
            sdk_version = sdk_cfg.get("version")
            if (
                not isinstance(canonical, str)
                or "iphoneos" not in canonical.lower()
                or "simulator" in canonical.lower()
            ):
                errors.append("toolchain.sdk canonical_name must be iPhoneOS device SDK")
            if not isinstance(sdk_version, str) or not OS_VERSION_RE.fullmatch(sdk_version):
                errors.append("toolchain.sdk.version invalid")
        if toolchain.get("prebuilt_target_binaries_allowed") is not False:
            errors.append("toolchain.prebuilt_target_binaries_allowed must be false")
    blockers = manifest.get("blockers")
    if not isinstance(blockers, list) or not blockers or not all(
        isinstance(item, str) and item.strip() for item in blockers
    ):
        errors.append("blockers must be a non-empty list of strings")
    _scan_manifest_leaks(manifest, errors)
    return errors


def validate_recovery_output(root: Path, output: Path) -> list[str]:
    """Independently validate output dir (manifest, tar, payload, signatures)."""
    root = root.resolve()
    output = output.resolve()
    errors: list[str] = []
    header = load_contract_header(root)
    manifest_path = output / "manifest.json"
    payload_dir = output / "payload"
    if not output.is_dir() or output.is_symlink():
        return [f"output directory missing or not a directory: {output}"]
    if not manifest_path.is_file() or manifest_path.is_symlink():
        return ["missing manifest.json"]
    if not payload_dir.is_dir() or payload_dir.is_symlink():
        errors.append("missing payload/ directory")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return [f"invalid manifest.json: {exc}"]
    errors.extend(validate_manifest_schema(manifest, root, header))
    if not isinstance(manifest, dict):
        return errors
    version = manifest.get("version")
    if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
        return errors
    tar_path = output / f"raphael-recovery-{version}.tar"
    if not tar_path.is_file() or tar_path.is_symlink():
        errors.append(f"missing {tar_path.name}")
    if errors:
        return errors
    files = manifest.get("files")
    if not isinstance(files, list):
        return errors
    file_map: dict[str, dict[str, Any]] = {}
    for item in files:
        if not isinstance(item, dict) or not isinstance(item.get("path"), str):
            continue
        file_map[item["path"]] = item
    # Payload tree checks.
    required_paths = _required_payload_files(header)
    seen_disk: set[str] = set()
    for path in sorted(payload_dir.rglob("*")):
        if path.is_dir():
            continue
        rel = path.relative_to(payload_dir).as_posix()
        if path.is_symlink() or not path.is_file():
            errors.append(f"payload entry is not a regular file: {rel}")
            continue
        seen_disk.add(rel)
        if rel not in file_map:
            errors.append(f"payload contains extra file not in manifest: {rel}")
            continue
        try:
            disk_mode = f"{stat.S_IMODE(path.stat().st_mode):04o}"
        except OSError as exc:
            errors.append(f"cannot stat payload file {rel}: {exc}")
            continue
        if disk_mode != file_map[rel]["mode"]:
            errors.append(f"payload mode mismatch for {rel}: {disk_mode} != {file_map[rel]['mode']}")
        data = path.read_bytes()
        if len(data) != file_map[rel].get("size"):
            errors.append(f"payload size mismatch for {rel}")
        if _sha256_bytes(data) != file_map[rel].get("sha256"):
            errors.append(f"payload sha256 mismatch for {rel}")
        if rel == header["RAPHAEL_RECOVERY_AUTHORIZED_KEYS_PATH"].lstrip("/"):
            try:
                _normalized, count = parse_authorized_keys_bytes(data)
            except RecoveryBuildError as exc:
                errors.append(f"payload authorized_keys invalid: {exc}")
            else:
                if count != manifest["authorized_keys"].get("count"):
                    errors.append("payload authorized_keys count mismatch")
                if _sha256_bytes(data) != manifest["authorized_keys"].get("sha256"):
                    errors.append("payload authorized_keys sha256 mismatch")
    if seen_disk != set(file_map):
        missing = sorted(set(file_map) - seen_disk)
        if missing:
            errors.append(f"payload missing file(s): {', '.join(missing)}")
    # Network config / plist / ORIGIN content semantics from payload.
    net_bytes = (payload_dir / header["RAPHAEL_RECOVERY_NETWORK_CONFIG_PATH"].lstrip("/"))
    if net_bytes.is_file() and isinstance(manifest.get("network"), dict):
        expected_conf = generate_network_conf(manifest["network"], header)
        if net_bytes.read_bytes() != expected_conf:
            errors.append("network.conf does not match manifest.network/contract")
    plist_payload = payload_dir / header["RAPHAEL_RECOVERY_LAUNCHD_PLIST_PATH"].lstrip("/")
    if plist_payload.is_file():
        errors.extend(validate_launchd_plist(plist_payload.read_bytes(), header))
    origin_payload = payload_dir / ORIGIN_PAYLOAD_PATH
    if origin_payload.is_file():
        try:
            origin = tomllib.loads(origin_payload.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001
            errors.append(f"payload ORIGIN.toml invalid: {exc}")
        else:
            sshd = manifest.get("sshd", {})
            for key in ("version", "tag", "commit", "archive_sha256"):
                if origin.get(key) != sshd.get(key):
                    errors.append(f"payload ORIGIN.toml {key} does not match manifest sshd")
            if origin.get("patch_state") != sshd.get("build", {}).get("patch_state"):
                errors.append("payload ORIGIN.toml patch_state mismatch")
    # Tar checks (deterministic USTAR, exact files, metadata, hashes).
    try:
        tar_data = tar_path.read_bytes()
        with tarfile.open(fileobj=io.BytesIO(tar_data), mode="r:") as tar:
            members = tar.getmembers()
            names = [member.name for member in members]
            if names != sorted(names):
                errors.append("tar entries are not sorted by path")
            if len(set(names)) != len(names):
                errors.append("tar has duplicate entries")
            if names != sorted(file_map):
                errors.append("tar entries do not exactly match manifest files")
            for member in members:
                rel = member.name
                if not member.isfile():
                    errors.append(f"tar entry is not a regular file: {rel}")
                    continue
                if member.uid != 0 or member.gid != 0:
                    errors.append(f"tar entry uid/gid must be 0: {rel}")
                if member.uname != "" or member.gname != "":
                    errors.append(f"tar entry uname/gname must be empty: {rel}")
                if member.mtime != 0:
                    errors.append(f"tar entry mtime must be 0: {rel}")
                if rel not in file_map:
                    continue
                if f"{member.mode:04o}" != file_map[rel]["mode"]:
                    errors.append(f"tar mode mismatch for {rel}")
                extracted = tar.extractfile(member)
                if extracted is None:
                    errors.append(f"tar entry unreadable: {rel}")
                    continue
                data = extracted.read()
                if len(data) != file_map[rel]["size"] or _sha256_bytes(data) != file_map[rel]["sha256"]:
                    errors.append(f"tar content size/sha256 mismatch for {rel}")
            if not tar_data.endswith(b"\x00" * 1024):
                errors.append("tar is missing the USTAR end-of-archive marker")
    except (tarfile.TarError, OSError) as exc:
        errors.append(f"invalid recovery tar: {exc}")
    # Mach-O / signature verification for both executables.
    signing = manifest.get("signing", {})
    for name, key in (("init", "RAPHAEL_RECOVERY_INIT_PATH"), ("dropbear", "RAPHAEL_RECOVERY_SSHD_PATH")):
        rel = header[key].lstrip("/")
        exe = payload_dir / rel
        if not exe.is_file():
            errors.append(f"missing executable payload file {rel}")
            continue
        data = exe.read_bytes()
        ent_rel = ENTITLEMENTS_REL[name]
        ent_path = root / ent_rel
        if not ent_path.is_file():
            errors.append(f"missing entitlements source {ent_rel}")
            continue
        try:
            ent_obj = plistlib.loads(ent_path.read_bytes())
        except Exception as exc:  # noqa: BLE001
            errors.append(f"invalid entitlements source {ent_rel}: {exc}")
            continue
        try:
            fw = _framework()
            info = fw.parse_macho(data, f"{rel} (verify)")
            fw.validate_macho_target(info, f"{rel} (verify)", load_pins_arch(root))
            if info["filetype"] != fw.TARGET_KINDS["executable"]:
                errors.append(f"{rel}: Mach-O filetype must be MH_EXECUTE")
            sig = fw.parse_code_signature(data, f"{rel} (verify)", entitlements_obj=ent_obj)
            if sig is None:
                errors.append(f"{rel}: missing LC_CODE_SIGNATURE")
                continue
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{rel}: Mach-O/signature check failed: {exc}")
            continue
        entry = signing.get(name, {}) if isinstance(signing, dict) else {}
        if entry.get("code_directory_flags") != sig["code_directory_flags"]:
            errors.append(f"signing.{name}.code_directory_flags mismatch")
        if entry.get("embedded_entitlements_sha256") != sig["embedded_entitlements_sha256"]:
            errors.append(f"signing.{name}.embedded_entitlements_sha256 mismatch")
        if entry.get("entitlements", {}).get("sha256") != _sha256_file(ent_path):
            errors.append(f"signing.{name}.entitlements.sha256 mismatch")
    return errors


def load_pins_arch(root: Path) -> str:
    fw = _framework()
    pins, errors = fw.load_pins(root)
    if errors or pins is None:
        raise RecoveryBuildError("\n".join(errors or ["pin validation failed"]))
    return pins["target_arch"]


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def _print_summary(root: Path, output: Path, manifest: dict[str, Any]) -> None:
    tar_path = output / f"raphael-recovery-{manifest['version']}.tar"
    manifest_path = output / "manifest.json"
    print(f"==> recovery {manifest['version']} -> {output}")
    print(
        f"tar: {tar_path.name} ({tar_path.stat().st_size} bytes, "
        f"sha256 {_sha256_file(tar_path)})"
    )
    print(f"manifest: {manifest_path.name} ({_sha256_file(manifest_path)})")
    print(
        f"files: {len(manifest['files'])} "
        f"authorized_keys: {manifest['authorized_keys']['count']} ssh-ed25519"
    )


def main(argv: list[str] | None = None) -> int:
    default_root = Path(__file__).resolve().parent.parent.parent
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--root", default=str(default_root))
    sub = parser.add_subparsers(dest="command", required=True)

    build = sub.add_parser("build", help="build deterministic recovery payload bundle")
    build.add_argument("--root", default=str(default_root))
    build.add_argument("--version", default=None)
    build.add_argument("--output", default=None, help="default: artifacts/recovery/<version>")
    build.add_argument(
        "--authorized-keys",
        default=None,
        help="gitignored/private input path (default inputs/recovery/authorized_keys)",
    )
    build.add_argument("--cache-dir", default=None, help="default research/inputs")
    build.add_argument("--toolchain-config", default=None)
    build.add_argument("--xcode-sdk", action="store_true")
    build.add_argument("--xcrun", default=None)
    build.add_argument("--clang", default=None)
    build.add_argument("--ld64-lld", default=None)
    build.add_argument("--ldid", default=None)
    build.add_argument("--sdk-root", default=None)

    verify = sub.add_parser("verify", help="verify a published recovery output directory")
    verify.add_argument("--root", default=str(default_root))
    verify.add_argument("--output", required=True)

    check = sub.add_parser("check", help="validate pins/contract/board/dropbear pin only")
    check.add_argument("--root", default=str(default_root))
    check.add_argument("--authorized-keys", default=None)
    check.add_argument("--cache-dir", default=None)

    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    try:
        if args.command == "build":
            cli = {
                "xcode_sdk": args.xcode_sdk,
                "xcrun": args.xcrun,
                "clang": args.clang,
                "ld64_lld": args.ld64_lld,
                "ldid": args.ldid,
                "sdk_root": args.sdk_root,
            }
            output = Path(args.output) if args.output is not None else None
            if output is not None and not output.is_absolute():
                output = root / output
            manifest = build_recovery(
                root,
                output=output,
                version=args.version,
                authorized_keys=args.authorized_keys,
                cache_dir=Path(args.cache_dir) if args.cache_dir else None,
                config_path=args.toolchain_config,
                cli=cli,
            )
            output_dir = (
                output if output is not None else root / DEFAULT_OUTPUT_REL / manifest["version"]
            ).resolve()
            _print_summary(root, output_dir, manifest)
            return 0
        if args.command == "verify":
            output = Path(args.output)
            if not output.is_absolute():
                output = root / output
            errors = validate_recovery_output(root, output)
            if errors:
                for err in errors:
                    print(f"FAIL: {err}", file=sys.stderr)
                print(f"recovery verify: FAIL ({len(errors)} error(s))", file=sys.stderr)
                return 1
            manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
            print(f"recovery verify: OK ({len(manifest['files'])} files)")
            return 0
        if args.command == "check":
            header = load_contract_header(root)
            resolve_network(root, header)
            pin = validate_dropbear_pin(root)
            load_patch_metadata(root)
            cache = (
                Path(args.cache_dir)
                if args.cache_dir
                else root / DEFAULT_CACHE_REL
            )
            archive = load_dropbear_archive(root, cache, pin)
            pins, _tc = _resolve_toolchain(root, config_path=None, cli=None)
            keys = load_authorized_keys(root, args.authorized_keys)
            print(
                f"recovery check: OK (dropbear {pin['version']} archive {archive.name}, "
                f"authorized_keys {keys['count']}, target {pins['target_triple']})"
            )
            return 0
    except RecoveryBuildError as exc:
        print(f"recovery {args.command}: FAIL: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"recovery {args.command}: FAIL: {exc}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
