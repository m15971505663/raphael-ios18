#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Deterministic runtime overlay builder and device transaction entry point.

Build flow (T-M2-03, docs/ARCHITECTURE.md 6.2):

  runtime/overlay.toml -> validated entries -> deterministic payload/ +
  manifest.json + runtime.tar (fixed tar metadata).

Supported kinds:
  file-replace     rm + write after backup; Mach-O requires ldid -Cadhoc
  symlink          link_target -> target
  service-policy   declarative LaunchDaemon policy, merged into an existing
                   plist at install time; deterministic policy fragment is
                   generated into payload/generated/<id>.plist
  plist-edit       typed set/delete key operations on an existing plist;
                   deterministic operation list is recorded in manifest.json
  firmware-stage   private firmware staged from boards/raphael/firmware.toml
                   + local gitignored firmware.lock.toml; manifest records only
                   group, destination, size, mode, owner and sha256

Device flow (install/verify/rollback) lives in runtime/transaction.py and is
loaded lazily so the build path stays self-contained.  No device is contacted
by default; transactions require an explicit injected transport.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import math
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from pathlib import Path
from typing import Any

SCHEMA_VERSION = 1
VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
GROUP_RE = re.compile(r"^[a-z][a-z0-9_]*$")
LABEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
MODE_RE = re.compile(r"^[0-7]{3,4}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
OWNER_RE = re.compile(
    r"^[A-Za-z_][A-Za-z0-9_.-]*:[A-Za-z_][A-Za-z0-9_.-]*$"
)
TARGET_RE = re.compile(r"^/(?:[^/]+/)*[^/]+$")

BACKUP_ROOT = "/private/var/tmp/raphael-overlay-backup"
TEMP_SUFFIX = ".raphael-overlay-tmp"
FIRMWARE_RULES_REL = "boards/raphael/firmware.toml"
FIRMWARE_LOCK_REL = "boards/raphael/firmware.lock.toml"

SUPPORTED_KINDS = (
    "file-replace",
    "symlink",
    "service-policy",
    "plist-edit",
    "firmware-stage",
)
COMMON_OPTIONAL_KEYS = frozenset(("description", "source_refs"))
SERVICE_POLICY_LAYOUTS = ("service-dict", "disabled-map")
KIND_KEYS = {
    "file-replace": frozenset(("id", "kind", "target", "source", "owner", "mode", "sign"))
    | COMMON_OPTIONAL_KEYS,
    "symlink": frozenset(("id", "kind", "target", "link_target", "owner"))
    | COMMON_OPTIONAL_KEYS,
    "service-policy": frozenset(("id", "kind", "target", "services", "layout", "owner", "mode"))
    | COMMON_OPTIONAL_KEYS,
    "plist-edit": frozenset(("id", "kind", "target", "set", "delete", "owner", "mode"))
    | COMMON_OPTIONAL_KEYS,
    "firmware-stage": frozenset(("id", "kind", "group")) | COMMON_OPTIONAL_KEYS,
}

_MACHO_MAGICS = (
    b"\xfe\xed\xfa\xce",
    b"\xce\xfa\xed\xfe",
    b"\xfe\xed\xfa\xcf",
    b"\xcf\xfa\xed\xfe",
    b"\xca\xfe\xba\xbe",
    b"\xbe\xba\xfe\xca",
    b"\xca\xfe\xba\xbf",
    b"\xbf\xba\xfe\xca",
)


class RuntimeBuildError(RuntimeError):
    """A user-facing runtime overlay build failure."""


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _validate_text(value: object, field: str, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RuntimeBuildError(f"{where}: {field} must be a non-empty string")
    if "\x00" in value:
        raise RuntimeBuildError(f"{where}: {field} contains NUL")
    return value


def _validate_target(value: object, where: str) -> str:
    if not isinstance(value, str) or not value:
        raise RuntimeBuildError(f"{where}: target must be a non-empty absolute path")
    if value == "/" or not TARGET_RE.fullmatch(value):
        raise RuntimeBuildError(
            f"{where}: target must be a normalized absolute path without '..': {value!r}"
        )
    for part in value.split("/")[1:]:
        if part in (".", "..") or not part:
            raise RuntimeBuildError(
                f"{where}: target must be a normalized absolute path without '..': {value!r}"
            )
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value) or "\\" in value:
        raise RuntimeBuildError(f"{where}: target contains control characters: {value!r}")
    if value == BACKUP_ROOT or value.startswith(BACKUP_ROOT + "/"):
        raise RuntimeBuildError(
            f"{where}: target must not be inside the overlay backup directory"
        )
    if value.endswith(TEMP_SUFFIX):
        raise RuntimeBuildError(
            f"{where}: target must not use the reserved temporary suffix"
        )
    return value


def _validate_owner(value: object, where: str) -> str:
    if not isinstance(value, str) or not OWNER_RE.fullmatch(value):
        raise RuntimeBuildError(
            f"{where}: owner must be 'user:group' (got {value!r})"
        )
    return value


def _validate_mode(value: object, where: str) -> str:
    if not isinstance(value, str) or not MODE_RE.fullmatch(value):
        raise RuntimeBuildError(f"{where}: mode must be a 3-4 digit octal string")
    mode_int = int(value, 8)
    if mode_int <= 0 or mode_int > 0o777:
        raise RuntimeBuildError(
            f"{where}: mode must be regular permission bits 0001..0777 (got {value!r})"
        )
    return value


def _validate_source_refs(value: object, where: str) -> list[str]:
    if not isinstance(value, list) or not value:
        raise RuntimeBuildError(f"{where}: source_refs must be a non-empty list of strings")
    refs: list[str] = []
    for index, item in enumerate(value):
        ref = _validate_text(item, f"source_refs[{index}]", where)
        refs.append(ref)
    return refs


def _validate_relative_repo_file(
    root: Path, value: object, where: str, field: str
) -> tuple[Path, str]:
    if not isinstance(value, str) or not value.strip():
        raise RuntimeBuildError(f"{where}: {field} must be a non-empty relative path")
    if "\x00" in value or "\\" in value:
        raise RuntimeBuildError(f"{where}: {field} contains invalid characters: {value!r}")
    src = Path(value)
    if src.is_absolute() or ".." in src.parts:
        raise RuntimeBuildError(f"{where}: {field} must stay inside repository: {value!r}")
    rel_posix = src.as_posix()
    if rel_posix.split("/")[0] == "inputs" or src.name in (
        "device.lock.toml",
        "firmware.lock.toml",
    ):
        raise RuntimeBuildError(
            f"{where}: {field} must reference public repository files only: {value!r}"
        )
    resolved_root = root.resolve()
    resolved = (resolved_root / src).resolve()
    try:
        resolved.relative_to(resolved_root)
    except ValueError as exc:
        raise RuntimeBuildError(
            f"{where}: {field} escapes repository: {value!r}"
        ) from exc
    if not resolved.is_file():
        raise RuntimeBuildError(f"{where}: {field} file missing: {value}")
    return resolved, resolved.relative_to(resolved_root).as_posix()


def _validate_source(root: Path, value: object, where: str) -> tuple[Path, str]:
    return _validate_relative_repo_file(root, value, where, "source")


def _is_macho(data: bytes) -> bool:
    return data[:4] in _MACHO_MAGICS


def validate_plist_value(value: Any, where: str) -> None:
    """Validate TOML-derived value types allowed in typed plist edits."""
    if type(value) is bool:
        return
    if type(value) is int:
        if not -(1 << 63) <= value <= (1 << 63) - 1:
            raise RuntimeBuildError(f"{where}: integer out of plist 64-bit range")
        return
    if type(value) is float:
        if not math.isfinite(value):
            raise RuntimeBuildError(f"{where}: float must be finite")
        return
    if type(value) is str:
        if "\x00" in value:
            raise RuntimeBuildError(f"{where}: string must not contain NUL")
        return
    if type(value) is list:
        for index, item in enumerate(value):
            validate_plist_value(item, f"{where}[{index}]")
        return
    if type(value) is dict:
        for key, item in value.items():
            if type(key) is not str or not key or "\x00" in key:
                raise RuntimeBuildError(f"{where}: plist dictionary keys must be non-empty strings")
            validate_plist_value(item, f"{where}.{key}")
        return
    raise RuntimeBuildError(
        f"{where}: unsupported plist value type {type(value).__name__}"
    )


def _validate_plist_path(value: object, where: str) -> list[str]:
    if not isinstance(value, list) or not value:
        raise RuntimeBuildError(f"{where}: path must be a non-empty list of strings")
    path: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item:
            raise RuntimeBuildError(
                f"{where}: path[{index}] must be a non-empty string"
            )
        if "\x00" in item or any(ord(ch) < 0x20 for ch in item):
            raise RuntimeBuildError(f"{where}: path[{index}] contains control characters")
        path.append(item)
    return path


def _path_is_prefix(left: tuple[str, ...], right: tuple[str, ...]) -> bool:
    return len(left) <= len(right) and right[: len(left)] == left


def normalize_plist_ops(
    set_raw: object, delete_raw: object, where: str
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Validate and canonicalize typed plist set/delete operations."""
    if set_raw is None:
        set_raw = []
    if delete_raw is None:
        delete_raw = []
    if not isinstance(set_raw, list):
        raise RuntimeBuildError(f"{where}: set must be an array of tables")
    if not isinstance(delete_raw, list):
        raise RuntimeBuildError(f"{where}: delete must be an array of tables")
    set_ops: list[dict[str, Any]] = []
    delete_ops: list[dict[str, Any]] = []
    seen: list[tuple[str, ...]] = []
    for index, raw in enumerate(set_raw):
        op_where = f"{where}: set[{index}]"
        if not isinstance(raw, dict):
            raise RuntimeBuildError(f"{op_where}: must be a table")
        extra = set(raw) - {"path", "value"}
        if extra:
            raise RuntimeBuildError(
                f"{op_where}: unknown key(s): {', '.join(sorted(extra))}"
            )
        if "path" not in raw or "value" not in raw:
            raise RuntimeBuildError(f"{op_where}: path and value are required")
        path = _validate_plist_path(raw.get("path"), op_where)
        value = raw.get("value")
        validate_plist_value(value, f"{op_where}.value")
        key = tuple(path)
        for other in seen:
            if _path_is_prefix(key, other) or _path_is_prefix(other, key):
                raise RuntimeBuildError(
                    f"{op_where}: duplicate or overlapping plist path {list(key)!r}"
                )
        seen.append(key)
        set_ops.append({"path": path, "value": value})
    for index, raw in enumerate(delete_raw):
        op_where = f"{where}: delete[{index}]"
        if not isinstance(raw, dict):
            raise RuntimeBuildError(f"{op_where}: must be a table")
        extra = set(raw) - {"path"}
        if extra:
            raise RuntimeBuildError(
                f"{op_where}: unknown key(s): {', '.join(sorted(extra))}"
            )
        if "path" not in raw:
            raise RuntimeBuildError(f"{op_where}: path is required")
        path = _validate_plist_path(raw.get("path"), op_where)
        key = tuple(path)
        for other in seen:
            if _path_is_prefix(key, other) or _path_is_prefix(other, key):
                raise RuntimeBuildError(
                    f"{op_where}: duplicate or overlapping plist path {list(key)!r}"
                )
        seen.append(key)
        delete_ops.append({"path": path})
    if not set_ops and not delete_ops:
        raise RuntimeBuildError(f"{where}: plist-edit requires at least one set or delete operation")
    set_ops.sort(key=lambda op: tuple(op["path"]))
    delete_ops.sort(key=lambda op: tuple(op["path"]))
    return set_ops, delete_ops


def normalize_services(services_raw: object, where: str) -> list[dict[str, object]]:
    """Validate service-policy declarations and return label-sorted entries."""
    if not isinstance(services_raw, list) or not services_raw:
        raise RuntimeBuildError(
            f"{where}: services must be a non-empty array of tables"
        )
    services: list[dict[str, object]] = []
    seen: set[str] = set()
    for index, raw in enumerate(services_raw):
        svc_where = f"{where}: services[{index}]"
        if not isinstance(raw, dict):
            raise RuntimeBuildError(f"{svc_where}: must be a table")
        extra = set(raw) - {"label", "enabled", "visible"}
        if extra:
            raise RuntimeBuildError(
                f"{svc_where}: unknown key(s): {', '.join(sorted(extra))}"
            )
        label = raw.get("label")
        if not isinstance(label, str) or not LABEL_RE.fullmatch(label):
            raise RuntimeBuildError(
                f"{svc_where}: label must be a non-empty launchd service label"
            )
        if label in seen:
            raise RuntimeBuildError(f"{svc_where}: duplicate service label {label!r}")
        seen.add(label)
        enabled = raw.get("enabled")
        if type(enabled) is not bool:
            raise RuntimeBuildError(f"{svc_where}: enabled must be a boolean")
        visible = raw.get("visible", True)
        if type(visible) is not bool:
            raise RuntimeBuildError(f"{svc_where}: visible must be a boolean")
        services.append({"label": label, "enabled": enabled, "visible": visible})
    services.sort(key=lambda item: str(item["label"]))
    return services


def normalize_service_layout(raw: object, where: str) -> str:
    """Validate the service-policy plist layout (default: label -> dict)."""
    if raw is None:
        return "service-dict"
    if not isinstance(raw, str) or raw not in SERVICE_POLICY_LAYOUTS:
        raise RuntimeBuildError(
            f"{where}: layout must be one of {', '.join(SERVICE_POLICY_LAYOUTS)}"
        )
    return raw


def service_policy_fragment(
    services: list[dict[str, object]], layout: str = "service-dict"
) -> dict[str, object]:
    if layout == "disabled-map":
        return {
            str(svc["label"]): not bool(svc["enabled"])
            for svc in services
        }
    if layout != "service-dict":
        raise RuntimeBuildError(f"unknown service-policy layout: {layout!r}")
    return {
        str(svc["label"]): {
            "Disabled": not bool(svc["enabled"]),
            "Hidden": not bool(svc["visible"]),
        }
        for svc in services
    }


def canonical_plist_bytes(value: Any) -> bytes:
    return plistlib.dumps(value, fmt=plistlib.FMT_BINARY, sort_keys=True)


def _load_base_plist(data: bytes, where: str) -> dict[str, Any]:
    try:
        parsed = plistlib.loads(data)
    except Exception as exc:  # noqa: BLE001 - report malformed plist
        raise RuntimeBuildError(f"{where}: existing target is not a valid plist: {exc}") from exc
    if not isinstance(parsed, dict):
        raise RuntimeBuildError(f"{where}: existing target plist root must be a dictionary")
    return parsed


def apply_plist_edit_ops(
    base_bytes: bytes,
    set_ops: list[dict[str, Any]],
    delete_ops: list[dict[str, Any]],
    where: str,
) -> bytes:
    """Apply typed set/delete operations deterministically to an existing plist."""
    root = copy.deepcopy(_load_base_plist(base_bytes, where))
    for op in delete_ops:
        path = op["path"]
        container: Any = root
        for key in path[:-1]:
            if not isinstance(container, dict) or key not in container:
                raise RuntimeBuildError(
                    f"{where}: delete path not found: {'.'.join(path)}"
                )
            container = container[key]
        if not isinstance(container, dict) or path[-1] not in container:
            raise RuntimeBuildError(
                f"{where}: delete path not found: {'.'.join(path)}"
            )
        del container[path[-1]]
    for op in set_ops:
        path = op["path"]
        container = root
        for key in path[:-1]:
            if not isinstance(container, dict) or key not in container:
                raise RuntimeBuildError(
                    f"{where}: set parent path not found: {'.'.join(path)}"
                )
            container = container[key]
            if not isinstance(container, dict):
                raise RuntimeBuildError(
                    f"{where}: set parent is not a dictionary: {'.'.join(path)}"
                )
        container[path[-1]] = copy.deepcopy(op["value"])
    return canonical_plist_bytes(root)


def apply_service_policy_ops(
    base_bytes: bytes,
    services: list[dict[str, object]],
    where: str,
    layout: str = "service-dict",
) -> bytes:
    """Merge declarative service policy into an existing plist.

    service-dict: label -> dictionary; merge Disabled/Hidden, preserving other
                  keys (used for cached launchd job dictionaries).
    disabled-map: flat label -> boolean map such as
                  /private/var/db/com.apple.xpc.launchd/disabled.plist; set each
                  label to True when the service is disabled.
    """
    root = copy.deepcopy(_load_base_plist(base_bytes, where))
    if layout == "disabled-map":
        for svc in services:
            label = str(svc["label"])
            existing = root.get(label)
            if existing is not None and type(existing) is not bool:
                raise RuntimeBuildError(
                    f"{where}: disabled-map entry for {label!r} must be a boolean"
                )
            root[label] = not bool(svc["enabled"])
        return canonical_plist_bytes(root)
    if layout != "service-dict":
        raise RuntimeBuildError(f"{where}: unknown service-policy layout: {layout!r}")
    for svc in services:
        label = str(svc["label"])
        existing = root.get(label)
        if not isinstance(existing, dict):
            raise RuntimeBuildError(
                f"{where}: service label not present as dictionary in target plist: {label!r}"
            )
        updated = copy.deepcopy(existing)
        updated["Disabled"] = not bool(svc["enabled"])
        updated["Hidden"] = not bool(svc["visible"])
        root[label] = updated
    return canonical_plist_bytes(root)


def plist_typed_equal(left: Any, right: Any) -> bool:
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        if set(left) != set(right):
            return False
        return all(plist_typed_equal(left[k], right[k]) for k in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(
            plist_typed_equal(a, b) for a, b in zip(left, right)
        )
    return left == right


# ---------------------------------------------------------------------------
# Firmware rules / lock
# ---------------------------------------------------------------------------


def parse_firmware_rules(path: Path) -> tuple[dict[str, dict[str, str]], bytes]:
    if not path.is_file():
        raise RuntimeBuildError(
            f"missing firmware rules file: {FIRMWARE_RULES_REL}"
        )
    raw = path.read_bytes()
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise RuntimeBuildError(f"invalid TOML in {FIRMWARE_RULES_REL}: {exc}") from exc
    if type(data.get("schema_version")) is not int or data.get("schema_version") != 1:
        raise RuntimeBuildError(
            f"{FIRMWARE_RULES_REL}: schema_version must be integer 1"
        )
    extra_top = set(data) - {"schema_version", "groups"}
    if extra_top:
        raise RuntimeBuildError(
            f"{FIRMWARE_RULES_REL}: unknown top-level key(s): "
            f"{', '.join(sorted(extra_top))}"
        )
    groups_raw = data.get("groups")
    if not isinstance(groups_raw, dict) or not groups_raw:
        raise RuntimeBuildError(f"{FIRMWARE_RULES_REL}: [groups] must be a non-empty table")
    groups: dict[str, dict[str, str]] = {}
    for name, raw_group in groups_raw.items():
        where = f"{FIRMWARE_RULES_REL}: groups.{name}"
        if not isinstance(name, str) or not GROUP_RE.fullmatch(name):
            raise RuntimeBuildError(f"{FIRMWARE_RULES_REL}: invalid group name {name!r}")
        if not isinstance(raw_group, dict):
            raise RuntimeBuildError(f"{where}: must be a table")
        extra = set(raw_group) - {"destination", "mode", "owner", "source_refs"}
        if extra:
            raise RuntimeBuildError(
                f"{where}: unknown key(s): {', '.join(sorted(extra))}"
            )
        destination = _validate_target(raw_group.get("destination"), f"{where}.destination")
        if destination == "/":
            raise RuntimeBuildError(f"{where}.destination must not be '/'")
        mode = _validate_mode(raw_group.get("mode"), f"{where}.mode")
        owner = _validate_owner(raw_group.get("owner"), f"{where}.owner")
        group: dict[str, object] = {
            "destination": destination,
            "mode": mode,
            "owner": owner,
        }
        if "source_refs" in raw_group:
            group["source_refs"] = _validate_source_refs(
                raw_group.get("source_refs"), where
            )
        groups[name] = group  # type: ignore[assignment]
    return groups, raw  # type: ignore[return-value]


def check_firmware_rules(root: Path) -> list[str]:
    """Return validation errors for boards/raphael/firmware.toml (tools/check)."""
    path = root / FIRMWARE_RULES_REL
    if not path.is_file():
        return [f"missing required file: {FIRMWARE_RULES_REL}"]
    try:
        parse_firmware_rules(path)
    except RuntimeBuildError as exc:
        return [str(exc)]
    return []


def _load_firmware_lock(
    root: Path, lock_override: Path | None
) -> list[dict[str, object]]:
    if lock_override is None:
        lock_path = root / FIRMWARE_LOCK_REL
    else:
        lock_path = lock_override if lock_override.is_absolute() else root / lock_override
    if not lock_path.is_file():
        raise RuntimeBuildError("missing local firmware lock file")
    try:
        data = tomllib.loads(lock_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise RuntimeBuildError(f"invalid TOML in local firmware lock: {exc}") from exc
    if "schema_version" in data and (
        type(data.get("schema_version")) is not int
        or data.get("schema_version") != 1
    ):
        raise RuntimeBuildError("local firmware lock schema_version must be integer 1")
    files_raw = data.get("file")
    if not isinstance(files_raw, list) or not files_raw:
        raise RuntimeBuildError("local firmware lock has no [[file]] entries")
    entries: list[dict[str, object]] = []
    for index, raw in enumerate(files_raw):
        where = f"local firmware lock entry[{index}]"
        if not isinstance(raw, dict):
            raise RuntimeBuildError(f"{where}: must be a table")
        group = raw.get("group")
        if not isinstance(group, str) or not GROUP_RE.fullmatch(group):
            raise RuntimeBuildError(f"{where}: invalid group name")
        rel = raw.get("path")
        if not isinstance(rel, str) or not rel or "\x00" in rel or "\\" in rel:
            raise RuntimeBuildError(f"{where}: invalid locked file path")
        rel_path = Path(rel)
        if rel_path.is_absolute() or ".." in rel_path.parts:
            raise RuntimeBuildError(f"{where}: locked file path escapes repository")
        digest = raw.get("sha256")
        if not isinstance(digest, str) or not SHA256_RE.fullmatch(digest.lower()):
            raise RuntimeBuildError(f"{where}: invalid sha256")
        size = raw.get("size")
        if type(size) is not int or size < 0:
            raise RuntimeBuildError(f"{where}: size must be a non-negative integer")
        entries.append(
            {
                "group": group,
                "path": rel_path.as_posix(),
                "sha256": digest.lower(),
                "size": size,
            }
        )
    return entries


def _stage_firmware(
    root: Path,
    groups: list[str],
    rules: dict[str, dict[str, object]],
    lock_entries: list[dict[str, object]],
    payload_files: dict[str, bytes],
    seen_targets: set[str],
    where: str,
) -> dict[str, Any]:
    ordered_groups = sorted(groups)
    for group in ordered_groups:
        if group not in rules:
            raise RuntimeBuildError(
                f"{where}: firmware group {group!r} is not declared in {FIRMWARE_RULES_REL}"
            )
    for index, lock_entry in enumerate(lock_entries):
        if lock_entry["group"] not in rules:
            raise RuntimeBuildError(
                f"{where}: local firmware lock entry {index} uses undeclared group"
            )
    staged_files: list[dict[str, Any]] = []
    per_group_counts = {group: 0 for group in ordered_groups}
    root_resolved = root.resolve()
    for index, lock_entry in enumerate(lock_entries):
        group = str(lock_entry["group"])
        if group not in per_group_counts:
            continue
        per_group_counts[group] += 1
        rule = rules[group]
        rel = str(lock_entry["path"])
        basename = Path(rel).name
        if not basename or basename in (".", "..") or "/" in basename:
            raise RuntimeBuildError(
                f"{where}: local firmware lock entry {index} has invalid filename"
            )
        target = f"{rule['destination']}/{basename}"
        _validate_target(target, where)
        if target in seen_targets:
            raise RuntimeBuildError(
                f"{where}: duplicate target {target} from firmware group {group!r}"
            )
        seen_targets.add(target)
        source_path = root_resolved / rel
        try:
            resolved = source_path.resolve()
            resolved.relative_to(root_resolved)
        except ValueError as exc:
            raise RuntimeBuildError(
                f"{where}: locked firmware file escapes repository"
            ) from exc
        if not resolved.is_file():
            raise RuntimeBuildError(
                f"{where}: locked firmware file missing for group {group!r} "
                f"(entry {index})"
            )
        data = resolved.read_bytes()
        if len(data) != lock_entry["size"]:
            raise RuntimeBuildError(
                f"{where}: locked firmware size mismatch for group {group!r} "
                f"(entry {index})"
            )
        if _sha256_bytes(data) != lock_entry["sha256"]:
            raise RuntimeBuildError(
                f"{where}: locked firmware sha256 mismatch for group {group!r} "
                f"(entry {index})"
            )
        payload_rel = target.lstrip("/")
        if payload_rel in payload_files:
            raise RuntimeBuildError(f"{where}: duplicate payload path {target}")
        payload_files[payload_rel] = data
        staged_files.append(
            {
                "target": target,
                "group": group,
                "sha256": _sha256_bytes(data),
                "size": len(data),
                "mode": rule["mode"],
                "owner": rule["owner"],
                "payload_path": f"payload/{payload_rel}",
            }
        )
    missing_groups = [group for group in ordered_groups if per_group_counts[group] == 0]
    if missing_groups:
        raise RuntimeBuildError(
            f"{where}: no local firmware lock entries for group(s): "
            f"{', '.join(missing_groups)}"
        )
    staged_files.sort(key=lambda item: str(item["target"]))
    return {
        "groups": ordered_groups,
        "files": staged_files,
    }


# ---------------------------------------------------------------------------
# Overlay parsing
# ---------------------------------------------------------------------------


def _signing_bytes(
    root: Path,
    content: bytes,
    sign_raw: object,
    ldid_path: str | None,
    where: str,
) -> tuple[bytes, dict[str, Any]]:
    if not isinstance(sign_raw, dict):
        raise RuntimeBuildError(f"{where}: sign must be a table")
    extra = set(sign_raw) - {"flags", "entitlements"}
    if extra:
        raise RuntimeBuildError(
            f"{where}: sign has unknown key(s): {', '.join(sorted(extra))}"
        )
    if "flags" not in sign_raw:
        raise RuntimeBuildError(f"{where}: sign.flags = \"-Cadhoc\" is required")
    flags_raw = sign_raw.get("flags")
    if isinstance(flags_raw, str):
        flags = [flags_raw]
    elif isinstance(flags_raw, list) and all(isinstance(item, str) for item in flags_raw):
        flags = list(flags_raw)
    else:
        raise RuntimeBuildError(f"{where}: sign.flags must be '-Cadhoc' or a list of strings")
    if flags != ["-Cadhoc"]:
        raise RuntimeBuildError(
            f"{where}: sign.flags must be exactly ['-Cadhoc'] (got {flags!r})"
        )
    entitlements_meta: dict[str, Any] | None = None
    entitlements_path: Path | None = None
    if "entitlements" in sign_raw:
        ents_resolved, ents_rel = _validate_relative_repo_file(
            root, sign_raw.get("entitlements"), where, "sign.entitlements"
        )
        ents_bytes = ents_resolved.read_bytes()
        try:
            ents_obj = plistlib.loads(ents_bytes)
        except Exception as exc:  # noqa: BLE001
            raise RuntimeBuildError(
                f"{where}: sign.entitlements is not a valid plist: {exc}"
            ) from exc
        if not isinstance(ents_obj, dict):
            raise RuntimeBuildError(
                f"{where}: sign.entitlements plist root must be a dictionary"
            )
        entitlements_meta = {
            "path": ents_rel,
            "sha256": _sha256_bytes(ents_bytes),
            "size": len(ents_bytes),
        }
        entitlements_path = ents_resolved

    if ldid_path is not None:
        ldid_exe = Path(ldid_path)
        if not ldid_exe.is_file() or not os.access(ldid_exe, os.X_OK):
            raise RuntimeBuildError(f"{where}: ldid executable not found: {ldid_path}")
        cmd_exe = str(ldid_exe)
    else:
        found = shutil.which("ldid")
        if not found:
            raise RuntimeBuildError(
                f"{where}: sign requires ldid (-Cadhoc) but ldid was not found in PATH"
            )
        cmd_exe = found

    with tempfile.TemporaryDirectory(prefix="raphael-ldid-") as tmp:
        tmp_file = Path(tmp) / "binary"
        tmp_file.write_bytes(content)
        cmd = [cmd_exe, "-Cadhoc"]
        if entitlements_path is not None:
            cmd += ["-S", str(entitlements_path)]
        cmd.append(str(tmp_file))
        try:
            cp = subprocess.run(cmd, capture_output=True, text=True)
        except OSError as exc:
            raise RuntimeBuildError(f"{where}: failed to run ldid: {exc}") from exc
        if cp.returncode != 0:
            detail = (cp.stderr or cp.stdout).strip()
            raise RuntimeBuildError(
                f"{where}: ldid -Cadhoc failed (rc={cp.returncode}): {detail}"
            )
        signed = tmp_file.read_bytes()
    signature = {
        "type": "ldid-adhoc",
        "flags": ["-Cadhoc"],
        "entitlements": entitlements_meta,
        "source_sha256": _sha256_bytes(content),
        "signed_sha256": _sha256_bytes(signed),
    }
    return signed, signature


def _parse_overlay(
    root: Path,
    overlay_path: Path,
    *,
    firmware_lock: Path | None = None,
    ldid_path: str | None = None,
) -> tuple[list[dict[str, Any]], bytes, dict[str, bytes], str | None]:
    if not overlay_path.is_file():
        raise RuntimeBuildError(f"missing overlay manifest: {overlay_path}")
    raw = overlay_path.read_bytes()
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - report any parse failure
        raise RuntimeBuildError(f"invalid TOML in overlay manifest: {exc}") from exc

    if type(data.get("schema_version")) is not int or data.get("schema_version") != SCHEMA_VERSION:
        raise RuntimeBuildError(
            f"overlay schema_version must be integer {SCHEMA_VERSION}"
        )
    extra_top = set(data) - {"schema_version", "entry"}
    if extra_top:
        raise RuntimeBuildError(
            f"overlay manifest has unknown key(s): {', '.join(sorted(extra_top))}"
        )
    entries_raw = data.get("entry", [])
    if not isinstance(entries_raw, list):
        raise RuntimeBuildError("overlay entry must be an array of tables ([[entry]])")

    rules_path = root / FIRMWARE_RULES_REL
    firmware_rules: dict[str, dict[str, object]] | None = None
    firmware_rules_sha: str | None = None
    if rules_path.is_file():
        firmware_rules, rules_raw = parse_firmware_rules(rules_path)
        firmware_rules_sha = _sha256_bytes(rules_raw)
    firmware_lock_entries: list[dict[str, object]] | None = None

    entries: list[dict[str, Any]] = []
    payload_files: dict[str, bytes] = {}
    seen_ids: set[str] = set()
    seen_targets: set[str] = set()

    def add_payload(rel: str, content: bytes, where: str) -> None:
        if rel in payload_files:
            raise RuntimeBuildError(f"{where}: duplicate payload path payload/{rel}")
        payload_files[rel] = content

    for index, raw_entry in enumerate(entries_raw):
        where = f"overlay entry[{index}]"
        if not isinstance(raw_entry, dict):
            raise RuntimeBuildError(f"{where}: must be a table")
        entry_id = raw_entry.get("id")
        if not isinstance(entry_id, str) or not ID_RE.fullmatch(entry_id):
            raise RuntimeBuildError(
                f"{where}: id must be a safe non-empty identifier (got {entry_id!r})"
            )
        where = f"overlay entry[{entry_id}]"
        if entry_id in seen_ids:
            raise RuntimeBuildError(f"{where}: duplicate id")
        seen_ids.add(entry_id)
        kind = raw_entry.get("kind")
        if not isinstance(kind, str) or kind not in SUPPORTED_KINDS:
            raise RuntimeBuildError(f"{where}: unknown kind {kind!r}")
        allowed_keys = KIND_KEYS[kind]
        unknown = set(raw_entry) - allowed_keys
        if unknown:
            raise RuntimeBuildError(
                f"{where}: unknown key(s) for kind {kind!r}: "
                f"{', '.join(sorted(unknown))}"
            )

        entry: dict[str, Any] = {"id": entry_id, "kind": kind}
        if "description" in raw_entry:
            entry["description"] = _validate_text(
                raw_entry.get("description"), "description", where
            )
        if "source_refs" in raw_entry:
            entry["source_refs"] = _validate_source_refs(
                raw_entry.get("source_refs"), where
            )

        if kind == "firmware-stage":
            groups_raw = raw_entry.get("group")
            if (
                not isinstance(groups_raw, list)
                or not groups_raw
                or not all(isinstance(g, str) and GROUP_RE.fullmatch(g) for g in groups_raw)
            ):
                raise RuntimeBuildError(
                    f"{where}: group must be a non-empty list of group names"
                )
            if len(set(groups_raw)) != len(groups_raw):
                raise RuntimeBuildError(f"{where}: duplicate group name")
            if firmware_rules is None:
                raise RuntimeBuildError(
                    f"{where}: missing {FIRMWARE_RULES_REL}"
                )
            if firmware_lock_entries is None:
                firmware_lock_entries = _load_firmware_lock(root, firmware_lock)
            staged = _stage_firmware(
                root,
                list(groups_raw),
                firmware_rules,
                firmware_lock_entries,
                payload_files,
                seen_targets,
                where,
            )
            entry["groups"] = staged["groups"]
            entry["rules_sha256"] = firmware_rules_sha
            entry["files"] = staged["files"]
            entries.append(entry)
            continue

        target = _validate_target(raw_entry.get("target"), where)
        if target in seen_targets:
            raise RuntimeBuildError(f"{where}: duplicate target {target}")
        seen_targets.add(target)
        entry["target"] = target

        if kind == "file-replace":
            for required in ("source", "owner", "mode"):
                if required not in raw_entry:
                    raise RuntimeBuildError(f"{where}: {required} is required")
            owner = _validate_owner(raw_entry.get("owner"), where)
            mode = _validate_mode(raw_entry.get("mode"), where)
            src, src_rel = _validate_source(root, raw_entry.get("source"), where)
            content = src.read_bytes()
            if _is_macho(content):
                if "sign" not in raw_entry:
                    raise RuntimeBuildError(
                        f"{where}: Mach-O binary requires sign = {{ flags = \"-Cadhoc\" }}"
                    )
                content, signature = _signing_bytes(
                    root, content, raw_entry.get("sign"), ldid_path, where
                )
                entry["signature"] = signature
            elif "sign" in raw_entry:
                raise RuntimeBuildError(
                    f"{where}: sign is only valid for Mach-O binaries"
                )
            payload_rel = target.lstrip("/")
            add_payload(payload_rel, content, where)
            entry.update(
                {
                    "owner": owner,
                    "mode": mode,
                    "source": src_rel,
                    "sha256": _sha256_bytes(content),
                    "size": len(content),
                    "payload_path": f"payload/{payload_rel}",
                }
            )
        elif kind == "symlink":
            if "link_target" not in raw_entry or "owner" not in raw_entry:
                raise RuntimeBuildError(f"{where}: link_target and owner are required")
            owner = _validate_owner(raw_entry.get("owner"), where)
            link_target_raw = _validate_text(
                raw_entry.get("link_target"), "link_target", where
            )
            if "\x00" in link_target_raw:
                raise RuntimeBuildError(f"{where}: link_target contains NUL")
            if link_target_raw.startswith("/"):
                link_target = _validate_target(link_target_raw, f"{where} link_target")
            else:
                parts = link_target_raw.split("/")
                if (
                    not link_target_raw
                    or any(part in ("", ".", "..") for part in parts)
                    or any(ord(ch) < 0x20 for ch in link_target_raw)
                    or "\\" in link_target_raw
                ):
                    raise RuntimeBuildError(
                        f"{where}: link_target must not contain '.' or '..': {link_target_raw!r}"
                    )
                link_target = link_target_raw
            entry["owner"] = owner
            entry["link_target"] = link_target
        elif kind == "service-policy":
            if "services" not in raw_entry:
                raise RuntimeBuildError(f"{where}: services is required")
            if not target.endswith(".plist"):
                raise RuntimeBuildError(f"{where}: service-policy target must end with .plist")
            services = normalize_services(raw_entry.get("services"), where)
            layout = normalize_service_layout(raw_entry.get("layout"), where)
            if layout == "disabled-map" and any(not bool(s["visible"]) for s in services):
                raise RuntimeBuildError(
                    f"{where}: layout disabled-map does not support visible=false"
                )
            owner = None
            mode = None
            if "owner" in raw_entry:
                owner = _validate_owner(raw_entry.get("owner"), where)
                entry["owner"] = owner
            if "mode" in raw_entry:
                mode = _validate_mode(raw_entry.get("mode"), where)
                entry["mode"] = mode
            fragment = service_policy_fragment(services, layout)
            generated_bytes = canonical_plist_bytes(fragment)
            payload_rel = f"generated/{entry_id}.plist"
            add_payload(payload_rel, generated_bytes, where)
            entry["services"] = services
            entry["layout"] = layout
            entry["policy_format"] = "service-policy-v1"
            entry["generated"] = {
                "payload_path": f"payload/{payload_rel}",
                "sha256": _sha256_bytes(generated_bytes),
                "size": len(generated_bytes),
                "format": "binary-plist",
            }
        elif kind == "plist-edit":
            if not target.endswith(".plist"):
                raise RuntimeBuildError(f"{where}: plist-edit target must end with .plist")
            set_ops, delete_ops = normalize_plist_ops(
                raw_entry.get("set"), raw_entry.get("delete"), where
            )
            if "owner" in raw_entry:
                entry["owner"] = _validate_owner(raw_entry.get("owner"), where)
            if "mode" in raw_entry:
                entry["mode"] = _validate_mode(raw_entry.get("mode"), where)
            entry["set"] = set_ops
            entry["delete"] = delete_ops
            entry["plist_format"] = "binary"
        entries.append(entry)

    entries.sort(key=lambda item: (str(item.get("target", "")), str(item["id"])))
    return entries, raw, payload_files, firmware_rules_sha


# ---------------------------------------------------------------------------
# Deterministic output
# ---------------------------------------------------------------------------


def _manifest(
    version: str,
    overlay_sha: str,
    firmware_rules_sha: str | None,
    entries: list[dict[str, Any]],
) -> bytes:
    manifest_entries = []
    for entry in entries:
        item = {k: v for k, v in entry.items() if not k.startswith("_")}
        manifest_entries.append(item)
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "version": version,
        "overlay_sha256": overlay_sha,
        "firmware_rules_sha256": firmware_rules_sha,
        "entries": manifest_entries,
    }
    return (json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )


def _write_payload(out_dir: Path, payload_files: dict[str, bytes]) -> None:
    payload = out_dir / "payload"
    payload.mkdir(parents=True, exist_ok=True)
    for rel in sorted(payload_files):
        dest = payload / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(payload_files[rel])
        # Payload file permissions are normalized; the real target mode is in
        # manifest.json and is applied by the install transaction.
        os.chmod(dest, 0o644)


def _tar_bytes(manifest_bytes: bytes, payload_files: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        def add_bytes(name: str, data: bytes) -> None:
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            info.mode = 0o644
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            info.mtime = 0
            tar.addfile(info, io.BytesIO(data))

        for rel in sorted(payload_files):
            add_bytes(f"payload/{rel}", payload_files[rel])
        add_bytes("manifest.json", manifest_bytes)
    return buf.getvalue()


def build(
    root: Path,
    version: str,
    output: Path,
    overlay: Path | None = None,
    *,
    firmware_lock: Path | None = None,
    ldid_path: str | None = None,
) -> dict:
    """Build runtime overlay output; returns the manifest dictionary."""
    root = root.resolve()
    if not VERSION_RE.fullmatch(version):
        raise RuntimeBuildError(f"invalid version string: {version!r}")
    overlay_path = overlay if overlay is not None else root / "runtime" / "overlay.toml"
    entries, overlay_raw, payload_files, firmware_rules_sha = _parse_overlay(
        root,
        overlay_path,
        firmware_lock=firmware_lock,
        ldid_path=ldid_path,
    )
    overlay_sha = _sha256_bytes(overlay_raw)
    manifest_bytes = _manifest(version, overlay_sha, firmware_rules_sha, entries)
    tar_bytes = _tar_bytes(manifest_bytes, payload_files)

    output = output.resolve()
    if output.exists():
        if not output.is_dir():
            raise RuntimeBuildError(f"output path is not a directory: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix=f".{output.name}.", dir=str(output.parent)))
    try:
        (tmp_dir / "payload").mkdir()
        _write_payload(tmp_dir, payload_files)
        (tmp_dir / "manifest.json").write_bytes(manifest_bytes)
        (tmp_dir / "runtime.tar").write_bytes(tar_bytes)
        if output.exists():
            shutil.rmtree(output)
        tmp_dir.rename(output)
    except Exception:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        raise

    manifest = json.loads(manifest_bytes.decode("utf-8"))
    manifest["manifest_sha256"] = _sha256_bytes(manifest_bytes)
    manifest["runtime_tar_sha256"] = _sha256_bytes(tar_bytes)
    return manifest


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _default_root() -> Path:
    return Path(__file__).resolve().parent.parent


def _load_transaction_module():
    path = Path(__file__).resolve().parent / "transaction.py"
    if not path.is_file():
        raise RuntimeBuildError(f"missing runtime transaction module: {path}")
    loader = importlib.machinery.SourceFileLoader(
        "raphael_runtime_transaction", str(path)
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    if spec is None:
        raise RuntimeBuildError(f"cannot load transaction module: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    loader.exec_module(module)
    return module


def _parse_common_transport_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--transport",
        default=None,
        choices=("local",),
        help="explicit transport (local requires --root; no default device connection)",
    )
    parser.add_argument(
        "--root",
        default=None,
        help="filesystem root for --transport local (fixture/offline rootfs image)",
    )
    parser.add_argument("--json", action="store_true", help="print JSON output")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    build_p = sub.add_parser("build", help="build deterministic runtime overlay output")
    build_p.add_argument("--root", default=str(_default_root()))
    build_p.add_argument("--version", default=None, help="default: contents of <root>/VERSION")
    build_p.add_argument(
        "--overlay",
        default=None,
        help="overlay manifest path (default: <root>/runtime/overlay.toml)",
    )
    build_p.add_argument(
        "--output",
        default=None,
        help="output directory (default: <root>/artifacts/runtime/<version>)",
    )
    build_p.add_argument(
        "--firmware-lock",
        default=None,
        help="override local firmware lock path (default: <root>/boards/raphael/firmware.lock.toml)",
    )
    build_p.add_argument(
        "--ldid",
        default=None,
        help="ldid executable for Mach-O -Cadhoc signing (default: ldid in PATH)",
    )

    install_p = sub.add_parser(
        "install",
        help="transactional device-side overlay install (requires explicit transport)",
    )
    install_p.add_argument("--package", required=True, help="built output directory or runtime.tar")
    install_p.add_argument("--version", default=None, help="expected manifest version")
    _parse_common_transport_args(install_p)

    verify_p = sub.add_parser(
        "verify",
        help="verify live overlay state against a package (JSON checked/errors/ok)",
    )
    verify_p.add_argument("--package", required=True, help="built output directory or runtime.tar")
    _parse_common_transport_args(verify_p)

    rollback_p = sub.add_parser(
        "rollback",
        help="restore targets from the version backup manifest",
    )
    rollback_p.add_argument("--version", required=True)
    _parse_common_transport_args(rollback_p)

    args = parser.parse_args(argv)

    if args.command == "build":
        root = Path(args.root).resolve()
        version = args.version
        if version is None:
            version_file = root / "VERSION"
            if not version_file.is_file():
                print(f"runtime build: missing VERSION file: {version_file}", file=sys.stderr)
                return 2
            version = version_file.read_text(encoding="utf-8").strip()
        overlay = Path(args.overlay).resolve() if args.overlay else None
        output = (
            Path(args.output)
            if args.output
            else root / "artifacts" / "runtime" / version
        )
        if not output.is_absolute():
            output = root / output
        firmware_lock = Path(args.firmware_lock) if args.firmware_lock else None
        if firmware_lock is not None and not firmware_lock.is_absolute():
            firmware_lock = root / firmware_lock
        try:
            manifest = build(
                root,
                version,
                output,
                overlay=overlay,
                firmware_lock=firmware_lock,
                ldid_path=args.ldid,
            )
        except RuntimeBuildError as exc:
            print(f"runtime build: FAIL: {exc}", file=sys.stderr)
            return 1
        print(f"==> runtime {version} -> {output}")
        print(f"manifest sha256: {manifest['manifest_sha256']}")
        print(f"runtime.tar sha256: {manifest['runtime_tar_sha256']}")
        print(f"entries: {len(manifest['entries'])}")
        return 0

    if args.transport != "local" or not args.root:
        print(
            f"runtime {args.command}: FAIL: no device transport configured; "
            "pass --transport local --root <dir> (this tool never connects to a device by default)",
            file=sys.stderr,
        )
        return 2
    try:
        transaction = _load_transaction_module()
    except RuntimeBuildError as exc:
        print(f"runtime {args.command}: FAIL: {exc}", file=sys.stderr)
        return 2
    try:
        transport = transaction.LocalTransport(Path(args.root))
    except transaction.TransportError as exc:
        print(f"runtime {args.command}: FAIL: {exc}", file=sys.stderr)
        return 1

    if args.command == "install":
        try:
            result = transaction.install_overlay(
                transport, Path(args.package), expected_version=args.version
            )
        except transaction.TransactionError as exc:
            print(f"runtime install: FAIL: {exc}", file=sys.stderr)
            return 1
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
        else:
            print(f"==> runtime install {result['version']} -> {result['backup_dir']}")
            print(f"applied entries: {len(result['applied'])}")
        return 0

    if args.command == "verify":
        result = transaction.verify_overlay(transport, Path(args.package))
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
        return 0 if result["ok"] else 1

    if args.command == "rollback":
        result = transaction.rollback_overlay(transport, args.version)
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
        return 0 if result["ok"] else 1

    parser.error(f"unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
