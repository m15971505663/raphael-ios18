#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Device-side transactional engine for runtime overlays (T-M2-03).

The engine never talks to a device by default.  Callers inject a transport
object implementing the small interface below; `LocalTransport` maps device
paths under an offline filesystem root/rootfs fixture.  Transaction protocol
(docs/ARCHITECTURE.md 6.2):

  1. read-only preflight (package integrity + live state)
  2. backup existing targets to /private/var/tmp/raphael-overlay-backup/<ver>/
  3. write temp file/symlink -> rm target -> rename -> read back sha256
  4. write applied.json only after every target verifies
  5. any failure restores the backup in reverse order and logs to rollback.log

verify compares live sha256/mode/owner/symlink/plist/firmware state with the
package manifest and returns {"checked": N, "errors": [...], "ok": bool}.
rollback restores/deletes targets from backup.json and keeps rollback logs.
"""
from __future__ import annotations

import grp
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import plistlib
import pwd
import stat as stat_module
import sys
import tarfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

# Shared validators/transforms live in runtime/build.py (sibling file).
def _load_build_module():
    path = Path(__file__).resolve().parent / "build.py"
    if not path.is_file():
        raise RuntimeError(f"missing runtime build module: {path}")
    loader = importlib.machinery.SourceFileLoader(
        "raphael_runtime_build_shared", str(path)
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    if spec is None:
        raise RuntimeError(f"cannot load runtime build module: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


BUILD = _load_build_module()
SCHEMA_VERSION = 1
BACKUP_ROOT = BUILD.BACKUP_ROOT
TEMP_SUFFIX = BUILD.TEMP_SUFFIX
VERSION_RE = BUILD.VERSION_RE
ID_RE = BUILD.ID_RE
GROUP_RE = BUILD.GROUP_RE
SHA256_RE = BUILD.SHA256_RE
OWNER_RE = BUILD.OWNER_RE
TARGET_RE = BUILD.TARGET_RE
MODE_RE = BUILD.MODE_RE

ALLOWED_MANIFEST_TOP_KEYS = frozenset(
    (
        "schema_version",
        "version",
        "overlay_sha256",
        "firmware_rules_sha256",
        "entries",
    )
)
ALLOWED_ENTRY_KEYS = {
    "file-replace": frozenset(
        (
            "id",
            "kind",
            "target",
            "owner",
            "mode",
            "source",
            "sha256",
            "size",
            "payload_path",
            "signature",
            "description",
            "source_refs",
        )
    ),
    "symlink": frozenset(
        ("id", "kind", "target", "owner", "link_target", "description", "source_refs")
    ),
    "service-policy": frozenset(
        (
            "id",
            "kind",
            "target",
            "owner",
            "mode",
            "services",
            "layout",
            "policy_format",
            "generated",
            "description",
            "source_refs",
        )
    ),
    "plist-edit": frozenset(
        (
            "id",
            "kind",
            "target",
            "owner",
            "mode",
            "set",
            "delete",
            "plist_format",
            "description",
            "source_refs",
        )
    ),
    "firmware-stage": frozenset(
        ("id", "kind", "groups", "rules_sha256", "files", "description", "source_refs")
    ),
}
FW_FILE_KEYS = frozenset(("target", "group", "sha256", "size", "mode", "owner", "payload_path"))


class TransactionError(RuntimeError):
    """User-facing transaction failure."""

    def __init__(self, message: str, *, rolled_back: bool = False) -> None:
        super().__init__(message)
        self.rolled_back = rolled_back


class TransportError(RuntimeError):
    """Transport-level read/write failure."""


@dataclass
class Meta:
    kind: str  # file | symlink | dir | other
    mode: int
    owner: str
    size: int
    link_target: str | None = None


@dataclass
class Package:
    manifest: dict[str, Any]
    manifest_bytes: bytes
    manifest_sha256: str
    files: dict[str, bytes]
    source: str


@dataclass
class Op:
    target: str
    kind: str
    entry: dict[str, Any]
    owner: str | None
    mode_int: int | None
    mode_str: str | None
    data: bytes | None = None
    sha256: str | None = None
    link_target: str | None = None


@dataclass
class PlannedOp:
    op: Op
    meta: Meta | None
    mode_int: int | None
    owner: str | None
    result_bytes: bytes | None
    result_sha256: str | None


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _validate_abs_path(value: object, where: str) -> str:
    if not isinstance(value, str) or not value:
        raise TransactionError(f"{where}: path must be a non-empty absolute path")
    if value == "/" or not TARGET_RE.fullmatch(value):
        raise TransactionError(f"{where}: invalid absolute path {value!r}")
    for part in value.split("/")[1:]:
        if part in (".", "..") or not part:
            raise TransactionError(f"{where}: invalid absolute path {value!r}")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in value) or "\\" in value:
        raise TransactionError(f"{where}: path contains control characters")
    return value


def _validate_manifest_target(value: object, where: str) -> str:
    try:
        return BUILD._validate_target(value, where)
    except BUILD.RuntimeBuildError as exc:
        raise TransactionError(str(exc)) from exc


def _validate_manifest_mode(value: object, where: str) -> str:
    try:
        return BUILD._validate_mode(value, where)
    except BUILD.RuntimeBuildError as exc:
        raise TransactionError(str(exc)) from exc


def _validate_manifest_owner(value: object, where: str) -> str:
    try:
        return BUILD._validate_owner(value, where)
    except BUILD.RuntimeBuildError as exc:
        raise TransactionError(str(exc)) from exc


def _validate_link_target(value: object, where: str) -> str:
    if not isinstance(value, str) or not value or "\x00" in value:
        raise TransactionError(f"{where}: link_target must be a non-empty string")
    if value.startswith("/"):
        return _validate_manifest_target(value, f"{where} link_target")
    if any(
        part in ("", ".", "..") for part in value.split("/")
    ) or any(ord(ch) < 0x20 for ch in value) or "\\" in value:
        raise TransactionError(
            f"{where}: link_target must not contain '.' or '..': {value!r}"
        )
    return value


# ---------------------------------------------------------------------------
# Transports
# ---------------------------------------------------------------------------


class LocalTransport:
    """Filesystem transport rooted at an offline root/rootfs fixture directory."""

    def __init__(self, root: Path) -> None:
        if not root.is_dir():
            raise TransportError(f"local transport root is not a directory: {root}")
        self.root = root.resolve()

    def _local(self, path: str) -> Path:
        _validate_abs_path(path, "local transport")
        candidate = self.root / path.lstrip("/")
        return candidate

    def _check_parent(self, path: str) -> Path:
        local = self._local(path)
        parent = local.parent
        try:
            resolved_parent = parent.resolve()
            resolved_parent.relative_to(self.root)
        except ValueError as exc:
            raise TransportError(f"path escapes local transport root: {path}") from exc
        if not parent.is_dir():
            raise TransportError(f"parent directory missing: {path}")
        return local

    @staticmethod
    def _owner_string(uid: int, gid: int) -> str:
        try:
            user = pwd.getpwuid(uid).pw_name
        except KeyError:
            user = str(uid)
        try:
            group = grp.getgrgid(gid).gr_name
        except KeyError:
            group = str(gid)
        return f"{user}:{group}"

    @staticmethod
    def _resolve_owner(owner: str) -> tuple[int, int]:
        user, sep, group = owner.partition(":")
        if not sep or not user or not group:
            raise TransportError(f"invalid owner string: {owner!r}")
        try:
            uid = pwd.getpwnam(user).pw_uid
        except KeyError as exc:
            raise TransportError(f"unknown user in owner {owner!r}") from exc
        try:
            gid = grp.getgrnam(group).gr_gid
        except KeyError as exc:
            raise TransportError(f"unknown group in owner {owner!r}") from exc
        return uid, gid

    def _apply_owner(self, local: Path, owner: str | None, follow: bool) -> None:
        if owner is None:
            return
        uid, gid = self._resolve_owner(owner)
        current = os.stat(local) if follow else os.lstat(local)
        if current.st_uid == uid and current.st_gid == gid:
            return
        if os.geteuid() != 0:
            raise TransportError(
                f"cannot change owner to {owner!r} on local transport without root"
            )
        if follow:
            os.chown(local, uid, gid)
        else:
            os.lchown(local, uid, gid)

    def stat(self, path: str) -> Meta | None:
        local = self._local(path)
        try:
            st = os.lstat(local)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise TransportError(f"stat failed for {path}: {exc}") from exc
        if stat_module.S_ISREG(st.st_mode):
            kind = "file"
        elif stat_module.S_ISLNK(st.st_mode):
            kind = "symlink"
        elif stat_module.S_ISDIR(st.st_mode):
            kind = "dir"
        else:
            kind = "other"
        link_target = os.readlink(local) if kind == "symlink" else None
        return Meta(
            kind=kind,
            mode=stat_module.S_IMODE(st.st_mode),
            owner=self._owner_string(st.st_uid, st.st_gid),
            size=st.st_size,
            link_target=link_target,
        )

    def read_bytes(self, path: str) -> bytes:
        meta = self.stat(path)
        if meta is None:
            raise TransportError(f"file missing: {path}")
        if meta.kind != "file":
            raise TransportError(f"not a regular file: {path}")
        local = self._local(path)
        return local.read_bytes()

    def readlink(self, path: str) -> str:
        meta = self.stat(path)
        if meta is None:
            raise TransportError(f"symlink missing: {path}")
        if meta.kind != "symlink":
            raise TransportError(f"not a symlink: {path}")
        target = os.readlink(self._local(path))
        return target

    def ensure_dir(self, path: str) -> list[str]:
        _validate_abs_path(path, "local transport")
        parts = [part for part in path.split("/") if part]
        created: list[str] = []
        current_device = ""
        current_local = self.root
        for part in parts:
            current_device += "/" + part
            current_local = current_local / part
            try:
                st = os.lstat(current_local)
            except FileNotFoundError:
                try:
                    os.mkdir(current_local, 0o755)
                except OSError as exc:
                    raise TransportError(f"mkdir failed for {current_device}: {exc}") from exc
                created.append(current_device)
                continue
            except OSError as exc:
                raise TransportError(f"stat failed for {current_device}: {exc}") from exc
            if not stat_module.S_ISDIR(st.st_mode):
                raise TransportError(f"path is not a directory: {current_device}")
            try:
                current_local.resolve().relative_to(self.root)
            except ValueError as exc:
                raise TransportError(f"directory escapes local root: {current_device}") from exc
        return created

    def write_file(
        self, path: str, data: bytes, mode: int, owner: str | None = None
    ) -> None:
        local = self._check_parent(path)
        try:
            st = os.lstat(local)
            if stat_module.S_ISDIR(st.st_mode):
                raise TransportError(f"cannot write over directory: {path}")
        except FileNotFoundError:
            pass
        try:
            fd = os.open(local, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(local, mode)
        except OSError as exc:
            raise TransportError(f"write failed for {path}: {exc}") from exc
        self._apply_owner(local, owner, follow=True)

    def symlink(self, link_target: str, path: str, owner: str | None = None) -> None:
        local = self._check_parent(path)
        if os.path.lexists(local):
            raise TransportError(f"symlink target path already exists: {path}")
        try:
            os.symlink(link_target, local)
        except OSError as exc:
            raise TransportError(f"symlink failed for {path}: {exc}") from exc
        try:
            self._apply_owner(local, owner, follow=False)
        except Exception:
            try:
                os.unlink(local)
            except OSError:
                pass
            raise

    def remove(self, path: str) -> None:
        local = self._local(path)
        try:
            st = os.lstat(local)
        except FileNotFoundError as exc:
            raise TransportError(f"remove target missing: {path}") from exc
        if stat_module.S_ISDIR(st.st_mode):
            raise TransportError(f"refusing to remove directory: {path}")
        try:
            os.unlink(local)
        except OSError as exc:
            raise TransportError(f"remove failed for {path}: {exc}") from exc

    def rename(self, src: str, dst: str) -> None:
        src_local = self._check_parent(src)
        dst_local = self._check_parent(dst)
        if not os.path.lexists(src_local):
            raise TransportError(f"rename source missing: {src}")
        if os.path.lexists(dst_local):
            raise TransportError(f"rename destination already exists: {dst}")
        try:
            os.rename(src_local, dst_local)
        except OSError as exc:
            raise TransportError(f"rename failed {src} -> {dst}: {exc}") from exc

    def rmdir_if_empty(self, path: str) -> bool:
        local = self._local(path)
        try:
            os.rmdir(local)
        except OSError:
            return False
        return True


# ---------------------------------------------------------------------------
# Package loading and validation
# ---------------------------------------------------------------------------


def _safe_payload_rel(value: object, where: str) -> str:
    if not isinstance(value, str) or not value.startswith("payload/"):
        raise TransactionError(f"{where}: invalid payload_path {value!r}")
    rel = value[len("payload/") :]
    if not rel or rel.startswith("/") or "\\" in rel or "\x00" in rel:
        raise TransactionError(f"{where}: invalid payload_path {value!r}")
    parts = rel.split("/")
    if any(part in ("", ".", "..") for part in parts):
        raise TransactionError(f"{where}: invalid payload_path {value!r}")
    return value


def _hex_digest(value: object, where: str) -> str:
    if not isinstance(value, str) or not SHA256_RE.fullmatch(value):
        raise TransactionError(f"{where}: expected 64-char lowercase sha256")
    return value


def _collect_manifest_refs(manifest: object) -> dict[str, tuple[str, int]]:
    if not isinstance(manifest, dict):
        raise TransactionError("package manifest must be a JSON object")
    extra = set(manifest) - ALLOWED_MANIFEST_TOP_KEYS
    if extra:
        raise TransactionError(
            f"package manifest has unknown key(s): {', '.join(sorted(extra))}"
        )
    if type(manifest.get("schema_version")) is not int or manifest.get("schema_version") != SCHEMA_VERSION:
        raise TransactionError(f"package manifest schema_version must be {SCHEMA_VERSION}")
    version = manifest.get("version")
    if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
        raise TransactionError(f"package manifest invalid version: {version!r}")
    _hex_digest(manifest.get("overlay_sha256"), "package manifest overlay_sha256")
    if manifest.get("firmware_rules_sha256") is not None:
        _hex_digest(manifest.get("firmware_rules_sha256"), "package manifest firmware_rules_sha256")
    entries = manifest.get("entries")
    if not isinstance(entries, list):
        raise TransactionError("package manifest entries must be a list")

    refs: dict[str, tuple[str, int]] = {}
    seen_ids: set[str] = set()
    seen_targets: set[str] = set()

    def add_ref(path: str, digest: object, size: object, where: str) -> None:
        _safe_payload_rel(path, where)
        digest_s = _hex_digest(digest, f"{where}.sha256")
        if type(size) is not int or size < 0:
            raise TransactionError(f"{where}: size must be a non-negative integer")
        if path in refs:
            raise TransactionError(f"{where}: duplicate payload_path {path}")
        refs[path] = (digest_s, size)

    def add_target(target: str, where: str) -> None:
        _validate_manifest_target(target, where)
        if target in seen_targets:
            raise TransactionError(f"{where}: duplicate target {target}")
        seen_targets.add(target)

    for index, entry in enumerate(entries):
        where = f"manifest entry[{index}]"
        if not isinstance(entry, dict):
            raise TransactionError(f"{where}: must be an object")
        entry_id = entry.get("id")
        if not isinstance(entry_id, str) or not ID_RE.fullmatch(entry_id):
            raise TransactionError(f"{where}: invalid id {entry_id!r}")
        where = f"manifest entry[{entry_id}]"
        if entry_id in seen_ids:
            raise TransactionError(f"{where}: duplicate id")
        seen_ids.add(entry_id)
        kind = entry.get("kind")
        if not isinstance(kind, str) or kind not in ALLOWED_ENTRY_KEYS:
            raise TransactionError(f"{where}: unknown kind {kind!r}")
        extra = set(entry) - ALLOWED_ENTRY_KEYS[kind]
        if extra:
            raise TransactionError(
                f"{where}: unknown key(s) for kind {kind!r}: "
                f"{', '.join(sorted(extra))}"
            )
        if "description" in entry and (
            not isinstance(entry["description"], str) or not entry["description"].strip()
        ):
            raise TransactionError(f"{where}: invalid description")
        if "source_refs" in entry:
            refs_raw = entry["source_refs"]
            if (
                not isinstance(refs_raw, list)
                or not refs_raw
                or not all(isinstance(x, str) and x.strip() for x in refs_raw)
            ):
                raise TransactionError(f"{where}: invalid source_refs")

        if kind == "firmware-stage":
            groups = entry.get("groups")
            if (
                not isinstance(groups, list)
                or not groups
                or not all(isinstance(g, str) and GROUP_RE.fullmatch(g) for g in groups)
                or len(set(groups)) != len(groups)
            ):
                raise TransactionError(f"{where}: invalid groups")
            _hex_digest(entry.get("rules_sha256"), f"{where}.rules_sha256")
            files = entry.get("files")
            if not isinstance(files, list) or not files:
                raise TransactionError(f"{where}: files must be a non-empty list")
            prev_target = None
            for findex, fentry in enumerate(files):
                fwhere = f"{where}.files[{findex}]"
                if not isinstance(fentry, dict) or set(fentry) != FW_FILE_KEYS:
                    raise TransactionError(f"{fwhere}: invalid firmware file record")
                target = fentry.get("target")
                if not isinstance(target, str):
                    raise TransactionError(f"{fwhere}: target must be a string")
                add_target(target, fwhere)
                if prev_target is not None and target <= prev_target:
                    raise TransactionError(f"{fwhere}: files must be sorted by target")
                prev_target = target
                group = fentry.get("group")
                if not isinstance(group, str) or group not in groups:
                    raise TransactionError(f"{fwhere}: group must be one of the entry groups")
                mode = _validate_manifest_mode(fentry.get("mode"), f"{fwhere}.mode")
                owner = _validate_manifest_owner(fentry.get("owner"), f"{fwhere}.owner")
                if not Path(target).name:
                    raise TransactionError(f"{fwhere}: invalid target filename")
                expected_payload = "payload/" + target.lstrip("/")
                if fentry.get("payload_path") != expected_payload:
                    raise TransactionError(f"{fwhere}: payload_path must match target")
                add_ref(expected_payload, fentry.get("sha256"), fentry.get("size"), fwhere)
            continue

        target = entry.get("target")
        if not isinstance(target, str):
            raise TransactionError(f"{where}: target must be a string")
        add_target(target, where)

        if kind == "file-replace":
            for required in ("owner", "mode", "source", "sha256", "size", "payload_path"):
                if required not in entry:
                    raise TransactionError(f"{where}: missing required field {required}")
            _validate_manifest_owner(entry["owner"], f"{where}.owner")
            _validate_manifest_mode(entry["mode"], f"{where}.mode")
            if not isinstance(entry["source"], str) or not entry["source"]:
                raise TransactionError(f"{where}: invalid source")
            expected_payload = "payload/" + target.lstrip("/")
            if entry["payload_path"] != expected_payload:
                raise TransactionError(f"{where}: payload_path must match target")
            add_ref(expected_payload, entry.get("sha256"), entry.get("size"), where)
            if "signature" in entry:
                sig = entry["signature"]
                if not isinstance(sig, dict) or set(sig) != {
                    "type",
                    "flags",
                    "entitlements",
                    "source_sha256",
                    "signed_sha256",
                }:
                    raise TransactionError(f"{where}: invalid signature metadata")
                if sig.get("type") != "ldid-adhoc" or sig.get("flags") != ["-Cadhoc"]:
                    raise TransactionError(f"{where}: unsupported signature metadata")
                _hex_digest(sig.get("source_sha256"), f"{where}.signature.source_sha256")
                if sig.get("signed_sha256") != entry.get("sha256"):
                    raise TransactionError(f"{where}: signature signed_sha256 mismatch")
                ents = sig.get("entitlements")
                if ents is not None:
                    if not isinstance(ents, dict) or set(ents) != {"path", "sha256", "size"}:
                        raise TransactionError(f"{where}: invalid signature entitlements")
                    if not isinstance(ents.get("path"), str) or not ents["path"]:
                        raise TransactionError(f"{where}: invalid entitlements path")
                    _hex_digest(ents.get("sha256"), f"{where}.signature.entitlements.sha256")
                    if type(ents.get("size")) is not int or ents["size"] < 0:
                        raise TransactionError(f"{where}: invalid entitlements size")
        elif kind == "symlink":
            if "owner" not in entry or "link_target" not in entry:
                raise TransactionError(f"{where}: missing owner/link_target")
            _validate_manifest_owner(entry["owner"], f"{where}.owner")
            _validate_link_target(entry["link_target"], where)
        elif kind == "service-policy":
            if "services" not in entry or "generated" not in entry:
                raise TransactionError(f"{where}: missing services/generated")
            if entry.get("policy_format") != "service-policy-v1":
                raise TransactionError(f"{where}: unsupported policy_format")
            layout = entry.get("layout")
            if layout not in BUILD.SERVICE_POLICY_LAYOUTS:
                raise TransactionError(f"{where}: unsupported service-policy layout")
            if "owner" in entry:
                _validate_manifest_owner(entry["owner"], f"{where}.owner")
            if "mode" in entry:
                _validate_manifest_mode(entry["mode"], f"{where}.mode")
            try:
                normalized = BUILD.normalize_services(entry.get("services"), where)
            except BUILD.RuntimeBuildError as exc:
                raise TransactionError(str(exc)) from exc
            if not BUILD.plist_typed_equal(normalized, entry.get("services")):
                raise TransactionError(f"{where}: services must be validated and label-sorted")
            if layout == "disabled-map" and any(not bool(s["visible"]) for s in normalized):
                raise TransactionError(
                    f"{where}: layout disabled-map does not support visible=false"
                )
            gen = entry.get("generated")
            if not isinstance(gen, dict) or set(gen) != {
                "payload_path",
                "sha256",
                "size",
                "format",
            }:
                raise TransactionError(f"{where}: invalid generated metadata")
            if gen.get("format") != "binary-plist":
                raise TransactionError(f"{where}: unsupported generated format")
            expected_payload = f"payload/generated/{entry_id}.plist"
            if gen.get("payload_path") != expected_payload:
                raise TransactionError(f"{where}: generated payload_path mismatch")
            add_ref(expected_payload, gen.get("sha256"), gen.get("size"), f"{where}.generated")
        elif kind == "plist-edit":
            if entry.get("plist_format") != "binary":
                raise TransactionError(f"{where}: unsupported plist_format")
            if "owner" in entry:
                _validate_manifest_owner(entry["owner"], f"{where}.owner")
            if "mode" in entry:
                _validate_manifest_mode(entry["mode"], f"{where}.mode")
            try:
                set_ops, delete_ops = BUILD.normalize_plist_ops(
                    entry.get("set"), entry.get("delete"), where
                )
            except BUILD.RuntimeBuildError as exc:
                raise TransactionError(str(exc)) from exc
            if not BUILD.plist_typed_equal(set_ops, entry.get("set")) or not BUILD.plist_typed_equal(
                delete_ops, entry.get("delete")
            ):
                raise TransactionError(f"{where}: plist operations must be validated and sorted")
    return refs


def _build_ops(manifest: dict[str, Any], files: dict[str, bytes]) -> list[Op]:
    ops: list[Op] = []
    for entry in manifest["entries"]:
        kind = entry["kind"]
        if kind == "firmware-stage":
            for fentry in entry["files"]:
                ops.append(
                    Op(
                        target=fentry["target"],
                        kind="firmware-stage",
                        entry=entry,
                        owner=fentry["owner"],
                        mode_int=int(fentry["mode"], 8),
                        mode_str=fentry["mode"],
                        data=files[fentry["payload_path"]],
                        sha256=fentry["sha256"],
                    )
                )
        elif kind == "file-replace":
            ops.append(
                Op(
                    target=entry["target"],
                    kind=kind,
                    entry=entry,
                    owner=entry["owner"],
                    mode_int=int(entry["mode"], 8),
                    mode_str=entry["mode"],
                    data=files[entry["payload_path"]],
                    sha256=entry["sha256"],
                )
            )
        elif kind == "symlink":
            ops.append(
                Op(
                    target=entry["target"],
                    kind=kind,
                    entry=entry,
                    owner=entry["owner"],
                    mode_int=None,
                    mode_str=None,
                    link_target=entry["link_target"],
                )
            )
        elif kind == "plist-edit":
            ops.append(
                Op(
                    target=entry["target"],
                    kind=kind,
                    entry=entry,
                    owner=entry.get("owner"),
                    mode_int=int(entry["mode"], 8) if "mode" in entry else None,
                    mode_str=entry.get("mode"),
                )
            )
    # service-policy handled in helper to keep function readable
    ops.extend(_build_service_policy_ops(manifest, files))
    ops.sort(key=lambda op: op.target)
    return ops


def _build_service_policy_ops(manifest: dict[str, Any], files: dict[str, bytes]) -> list[Op]:
    ops: list[Op] = []
    for entry in manifest["entries"]:
        if entry["kind"] != "service-policy":
            continue
        gen = entry["generated"]
        data = files[gen["payload_path"]]
        try:
            parsed = plistlib.loads(data)
        except Exception as exc:  # noqa: BLE001
            raise TransactionError(
                f"service-policy {entry['id']}: generated plist is invalid: {exc}"
            ) from exc
        expected = BUILD.service_policy_fragment(entry["services"], entry["layout"])
        if not BUILD.plist_typed_equal(parsed, expected):
            raise TransactionError(
                f"service-policy {entry['id']}: generated plist does not match services"
            )
        ops.append(
            Op(
                target=entry["target"],
                kind="service-policy",
                entry=entry,
                owner=entry.get("owner"),
                mode_int=int(entry["mode"], 8) if "mode" in entry else None,
                mode_str=entry.get("mode"),
            )
        )
    return ops


def _read_payload_from_dir(package_dir: Path, refs: dict[str, tuple[str, int]]) -> dict[str, bytes]:
    root = package_dir.resolve()
    files: dict[str, bytes] = {}
    for rel, (digest, size) in refs.items():
        candidate = package_dir / rel
        if candidate.is_symlink():
            raise TransactionError(f"payload path must not be a symlink: {rel}")
        try:
            resolved = candidate.resolve()
            resolved.relative_to(root)
        except ValueError as exc:
            raise TransactionError(f"payload path escapes package: {rel}") from exc
        if not resolved.is_file():
            raise TransactionError(f"missing payload file: {rel}")
        data = resolved.read_bytes()
        if len(data) != size:
            raise TransactionError(f"payload size mismatch: {rel}")
        if _sha256_bytes(data) != digest:
            raise TransactionError(f"payload sha256 mismatch: {rel}")
        files[rel] = data
    return files


def _read_payload_from_tar(package_tar: Path, refs: dict[str, tuple[str, int]]) -> tuple[bytes, dict[str, bytes]]:
    manifest_bytes: bytes | None = None
    try:
        with tarfile.open(package_tar, "r:*") as tar:
            seen: set[str] = set()
            payload_names: set[str] = set()
            for member in tar.getmembers():
                name = member.name
                if member.issym() or member.islnk() or not member.isfile():
                    raise TransactionError(f"tar member must be a regular file: {name!r}")
                if name.startswith("/") or "\\" in name or "\x00" in name:
                    raise TransactionError(f"unsafe tar member path: {name!r}")
                parts = name.split("/")
                if any(part in ("", ".", "..") for part in parts):
                    raise TransactionError(f"unsafe tar member path: {name!r}")
                if name in seen:
                    raise TransactionError(f"duplicate tar member: {name!r}")
                seen.add(name)
                if name == "manifest.json":
                    extracted = tar.extractfile(member)
                    assert extracted is not None
                    manifest_bytes = extracted.read()
                elif name.startswith("payload/"):
                    payload_names.add(name)
                else:
                    raise TransactionError(f"unexpected tar member: {name!r}")
            missing = [rel for rel in refs if rel not in payload_names]
            if missing:
                raise TransactionError(f"tar missing payload member: {missing[0]}")
            if manifest_bytes is None:
                raise TransactionError("tar missing manifest.json")
            files: dict[str, bytes] = {}
            for rel, (digest, size) in refs.items():
                member = tar.getmember(rel)
                extracted = tar.extractfile(member)
                assert extracted is not None
                data = extracted.read()
                if len(data) != size:
                    raise TransactionError(f"payload size mismatch: {rel}")
                if _sha256_bytes(data) != digest:
                    raise TransactionError(f"payload sha256 mismatch: {rel}")
                files[rel] = data
    except TransactionError:
        raise
    except (tarfile.TarError, OSError) as exc:
        raise TransactionError(f"cannot read runtime tar: {exc}") from exc
    return manifest_bytes, files


def load_package(package_path: Path) -> Package:
    if not package_path.exists():
        raise TransactionError(f"package path does not exist: {package_path}")
    if package_path.is_dir():
        manifest_path = package_path / "manifest.json"
        if manifest_path.is_symlink() or not manifest_path.is_file():
            raise TransactionError(f"missing package manifest: {manifest_path}")
        manifest_bytes = manifest_path.read_bytes()
        try:
            manifest = json.loads(manifest_bytes.decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise TransactionError(f"invalid package manifest JSON: {exc}") from exc
        refs = _collect_manifest_refs(manifest)
        files = _read_payload_from_dir(package_path, refs)
        source = str(package_path)
    elif package_path.is_file():
        # Read manifest first, then validate members and payload.
        try:
            with tarfile.open(package_path, "r:*") as tar:
                manifest_member = None
                for member in tar.getmembers():
                    if member.name == "manifest.json":
                        manifest_member = member
                        break
                if manifest_member is None or not manifest_member.isfile():
                    raise TransactionError("tar missing manifest.json")
                extracted = tar.extractfile(manifest_member)
                assert extracted is not None
                manifest_bytes = extracted.read()
        except TransactionError:
            raise
        except (tarfile.TarError, OSError) as exc:
            raise TransactionError(f"cannot read runtime tar: {exc}") from exc
        try:
            manifest = json.loads(manifest_bytes.decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            raise TransactionError(f"invalid package manifest JSON: {exc}") from exc
        refs = _collect_manifest_refs(manifest)
        tar_manifest_bytes, files = _read_payload_from_tar(package_path, refs)
        if tar_manifest_bytes != manifest_bytes:
            raise TransactionError("tar manifest.json changed between reads")
        source = str(package_path)
    else:
        raise TransactionError(f"unsupported package path: {package_path}")
    manifest_sha = _sha256_bytes(manifest_bytes)
    return Package(
        manifest=manifest,
        manifest_bytes=manifest_bytes,
        manifest_sha256=manifest_sha,
        files=files,
        source=source,
    )


# ---------------------------------------------------------------------------
# Planning / preflight
# ---------------------------------------------------------------------------


def _parent_path(path: str) -> str:
    idx = path.rfind("/")
    if idx <= 0:
        return "/"
    return path[:idx]


def _check_plist_transform(
    op: Op, base_bytes: bytes
) -> bytes:
    entry = op.entry
    try:
        if op.kind == "service-policy":
            return BUILD.apply_service_policy_ops(
                base_bytes,
                entry["services"],
                f"{op.kind} {op.target}",
                entry["layout"],
            )
        if op.kind == "plist-edit":
            return BUILD.apply_plist_edit_ops(
                base_bytes, entry["set"], entry["delete"], f"{op.kind} {op.target}"
            )
    except BUILD.RuntimeBuildError as exc:
        raise TransactionError(str(exc)) from exc
    raise TransactionError(f"unsupported plist transform kind: {op.kind}")


def _collect_planned_created_dirs(
    transport: Any, ops: list[Op]
) -> list[str]:
    planned: list[str] = []
    planned_set: set[str] = set()
    for op in ops:
        parent = _parent_path(op.target)
        if parent == "/":
            meta = transport.stat("/")
            if meta is not None and meta.kind != "dir":
                raise TransactionError("root path is not a directory")
            continue
        current = ""
        for part in parent.strip("/").split("/"):
            current += "/" + part
            if current in planned_set:
                continue
            meta = transport.stat(current)
            if meta is None:
                planned.append(current)
                planned_set.add(current)
            elif meta.kind != "dir":
                raise TransactionError(f"parent path is not a directory: {current}")
    return planned


def _preflight(
    transport: Any, ops: list[Op], version: str
) -> tuple[list[PlannedOp], list[str]]:
    backup_dir = f"{BACKUP_ROOT}/{version}"
    if transport.stat(backup_dir) is not None:
        raise TransactionError(
            f"backup directory already exists for version {version}: {backup_dir}"
        )
    planned: list[PlannedOp] = []
    for op in ops:
        meta = transport.stat(op.target)
        if meta is not None and meta.kind not in ("file", "symlink"):
            raise TransactionError(
                f"{op.kind} {op.target}: target exists with unsupported type {meta.kind}"
            )
        if op.kind in ("file-replace", "firmware-stage"):
            assert op.data is not None and op.mode_int is not None and op.owner is not None
            planned.append(
                PlannedOp(
                    op=op,
                    meta=meta,
                    mode_int=op.mode_int,
                    owner=op.owner,
                    result_bytes=op.data,
                    result_sha256=_sha256_bytes(op.data),
                )
            )
        elif op.kind == "symlink":
            assert op.owner is not None and op.link_target is not None
            planned.append(
                PlannedOp(
                    op=op,
                    meta=meta,
                    mode_int=None,
                    owner=op.owner,
                    result_bytes=None,
                    result_sha256=None,
                )
            )
        elif op.kind in ("service-policy", "plist-edit"):
            if meta is None:
                raise TransactionError(
                    f"{op.kind} {op.target}: target plist must already exist"
                )
            if meta.kind != "file":
                raise TransactionError(
                    f"{op.kind} {op.target}: existing target is not a regular file"
                )
            base_bytes = transport.read_bytes(op.target)
            result_bytes = _check_plist_transform(op, base_bytes)
            mode_int = op.mode_int if op.mode_int is not None else (meta.mode & 0o777)
            owner = op.owner if op.owner is not None else meta.owner
            planned.append(
                PlannedOp(
                    op=op,
                    meta=meta,
                    mode_int=mode_int,
                    owner=owner,
                    result_bytes=result_bytes,
                    result_sha256=_sha256_bytes(result_bytes),
                )
            )
        else:
            raise TransactionError(f"unsupported operation kind: {op.kind}")
    created_dirs = _collect_planned_created_dirs(transport, ops)
    return planned, created_dirs


# ---------------------------------------------------------------------------
# Logging / atomic write helpers
# ---------------------------------------------------------------------------


def _append_log(transport: Any, log_path: str, line: str) -> None:
    record = f"{_utc_now()} {line}\n".encode("utf-8")
    try:
        meta = transport.stat(log_path)
        data = transport.read_bytes(log_path) if meta is not None else b""
        transport.write_file(log_path, data + record, 0o600, None)
    except Exception:
        # Logging is best-effort and must never mask the primary failure.
        pass


def _atomic_write(
    transport: Any, path: str, data: bytes, mode: int = 0o600
) -> None:
    tmp = path + TEMP_SUFFIX
    if transport.stat(tmp) is not None:
        transport.remove(tmp)
    transport.write_file(tmp, data, mode, None)
    if transport.read_bytes(tmp) != data:
        raise TransactionError(f"readback mismatch while writing {path}")
    if transport.stat(path) is not None:
        transport.remove(path)
    transport.rename(tmp, path)


# ---------------------------------------------------------------------------
# Backup / restore
# ---------------------------------------------------------------------------


def _write_backup(
    transport: Any,
    package: Package,
    planned: list[PlannedOp],
    planned_dirs: list[str],
    backup_dir: str,
    log_path: str,
) -> dict[str, Any]:
    transport.ensure_dir(backup_dir + "/files")
    _append_log(transport, log_path, f"install start version={package.manifest['version']}")
    entries: list[dict[str, Any]] = []
    for index, item in enumerate(planned):
        target = item.op.target
        meta = item.meta
        record: dict[str, Any] = {
            "index": index,
            "target": target,
            "existed": meta is not None,
        }
        if meta is not None:
            record["kind"] = meta.kind
            record["mode"] = f"{meta.mode & 0o777:04o}"
            record["owner"] = meta.owner
            if meta.kind == "file":
                data = transport.read_bytes(target)
                blob_rel = f"files/{index:04d}.bin"
                blob_path = f"{backup_dir}/{blob_rel}"
                transport.write_file(blob_path, data, 0o600, None)
                if transport.read_bytes(blob_path) != data:
                    raise TransactionError(f"backup readback mismatch for {target}")
                record["sha256"] = _sha256_bytes(data)
                record["size"] = len(data)
                record["backup_path"] = blob_rel
            elif meta.kind == "symlink":
                link_target = meta.link_target
                if link_target is None:
                    link_target = transport.readlink(target)
                record["link_target"] = link_target
            else:
                raise TransactionError(
                    f"cannot back up unsupported target type {meta.kind}: {target}"
                )
        entries.append(record)
    backup_manifest = {
        "schema_version": SCHEMA_VERSION,
        "version": package.manifest["version"],
        "overlay_manifest_sha256": package.manifest_sha256,
        "created_dirs": planned_dirs,
        "entries": entries,
    }
    data = (
        json.dumps(backup_manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")
    _atomic_write(transport, backup_dir + "/backup.json", data, 0o600)
    _append_log(transport, log_path, f"backup complete entries={len(entries)}")
    return backup_manifest


def _place_regular(
    transport: Any, target: str, data: bytes, mode_int: int, owner: str
) -> None:
    tmp = target + TEMP_SUFFIX
    if transport.stat(tmp) is not None:
        transport.remove(tmp)
    transport.write_file(tmp, data, mode_int, owner)
    if transport.read_bytes(tmp) != data:
        raise TransactionError(f"temp readback mismatch for {target}")
    if transport.stat(target) is not None:
        transport.remove(target)
    transport.rename(tmp, target)
    meta = transport.stat(target)
    if meta is None or meta.kind != "file":
        raise TransactionError(f"restored target missing or not file: {target}")
    if _sha256_bytes(transport.read_bytes(target)) != _sha256_bytes(data):
        raise TransactionError(f"restored target sha256 mismatch: {target}")
    if (meta.mode & 0o777) != mode_int or meta.owner != owner:
        raise TransactionError(f"restored target metadata mismatch: {target}")


def _place_symlink(
    transport: Any, target: str, link_target: str, owner: str
) -> None:
    tmp = target + TEMP_SUFFIX
    if transport.stat(tmp) is not None:
        transport.remove(tmp)
    transport.symlink(link_target, tmp, owner)
    if transport.readlink(tmp) != link_target:
        raise TransactionError(f"symlink temp mismatch for {target}")
    if transport.stat(target) is not None:
        transport.remove(target)
    transport.rename(tmp, target)
    meta = transport.stat(target)
    if meta is None or meta.kind != "symlink":
        raise TransactionError(f"symlink target missing: {target}")
    if transport.readlink(target) != link_target:
        raise TransactionError(f"symlink target mismatch: {target}")
    if meta.owner != owner:
        raise TransactionError(f"symlink owner mismatch: {target}")


def _restore_entries(
    transport: Any,
    backup_dir: str,
    backup_manifest: dict[str, Any],
    log_path: str,
    extra_created_dirs: list[str],
    remove_applied: bool,
) -> tuple[list[str], list[str], list[str], list[str]]:
    errors: list[str] = []
    restored: list[str] = []
    removed: list[str] = []
    removed_dirs: list[str] = []
    for record in reversed(backup_manifest["entries"]):
        target = record["target"]
        try:
            if record["existed"]:
                if record["kind"] == "file":
                    blob_rel = record["backup_path"]
                    blob = transport.read_bytes(f"{backup_dir}/{blob_rel}")
                    if len(blob) != record["size"] or _sha256_bytes(blob) != record["sha256"]:
                        raise TransactionError("backup blob integrity mismatch")
                    _place_regular(
                        transport,
                        target,
                        blob,
                        int(record["mode"], 8),
                        record["owner"],
                    )
                    restored.append(target)
                elif record["kind"] == "symlink":
                    _place_symlink(
                        transport, target, record["link_target"], record["owner"]
                    )
                    restored.append(target)
                else:
                    raise TransactionError(
                        f"unsupported backup record kind {record['kind']!r}"
                    )
            else:
                meta = transport.stat(target)
                if meta is not None:
                    if meta.kind == "dir":
                        raise TransactionError("refusing to remove directory target")
                    transport.remove(target)
                    removed.append(target)
            tmp = target + TEMP_SUFFIX
            if transport.stat(tmp) is not None:
                transport.remove(tmp)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{target}: {exc}")
            _append_log(transport, log_path, f"rollback error target={target} error={exc}")
    dirs: list[str] = []
    for item in list(backup_manifest.get("created_dirs", [])) + list(extra_created_dirs):
        if item not in dirs:
            dirs.append(item)
    for directory in sorted(dirs, key=lambda p: (p.count("/"), p), reverse=True):
        try:
            if transport.rmdir_if_empty(directory):
                removed_dirs.append(directory)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{directory}: {exc}")
    if remove_applied:
        for leftover in (
            f"{backup_dir}/applied.json",
            f"{backup_dir}/applied.json{TEMP_SUFFIX}",
        ):
            try:
                if transport.stat(leftover) is not None:
                    transport.remove(leftover)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{leftover}: {exc}")
    _append_log(
        transport,
        log_path,
        f"rollback complete restored={len(restored)} removed={len(removed)} "
        f"removed_dirs={len(removed_dirs)} errors={len(errors)}",
    )
    return errors, restored, removed, removed_dirs


# ---------------------------------------------------------------------------
# Install / verify / rollback
# ---------------------------------------------------------------------------


def install_overlay(
    transport: Any,
    package_path: Path,
    *,
    expected_version: str | None = None,
) -> dict[str, Any]:
    package = load_package(Path(package_path))
    version = package.manifest["version"]
    if expected_version is not None and expected_version != version:
        raise TransactionError(
            f"package version {version!r} does not match expected {expected_version!r}"
        )
    ops = _build_ops(package.manifest, package.files)
    planned, planned_dirs = _preflight(transport, ops, version)
    backup_dir = f"{BACKUP_ROOT}/{version}"
    log_path = f"{backup_dir}/install.log"

    try:
        backup_manifest = _write_backup(
            transport, package, planned, planned_dirs, backup_dir, log_path
        )
    except TransactionError as exc:
        if transport.stat(backup_dir) is not None:
            _append_log(transport, log_path, f"install failed during backup: {exc}")
        raise TransactionError(f"install backup failed: {exc}") from exc
    except Exception as exc:  # noqa: BLE001
        if transport.stat(backup_dir) is not None:
            _append_log(transport, log_path, f"install failed during backup: {exc}")
        raise TransactionError(f"install backup failed: {exc}") from exc

    created_dirs: list[str] = []
    applied_records: list[dict[str, Any]] = []
    try:
        for item in planned:
            op = item.op
            target = op.target
            parent = _parent_path(target)
            if parent != "/":
                created = transport.ensure_dir(parent)
                for directory in created:
                    if directory not in created_dirs:
                        created_dirs.append(directory)
            if op.kind == "symlink":
                assert op.link_target is not None and item.owner is not None
                _place_symlink(transport, target, op.link_target, item.owner)
                meta = transport.stat(target)
                assert meta is not None
                applied_records.append(
                    {
                        "target": target,
                        "kind": op.kind,
                        "link_target": op.link_target,
                        "mode": None,
                        "owner": item.owner,
                    }
                )
            else:
                assert item.result_bytes is not None and item.result_sha256 is not None
                assert item.mode_int is not None and item.owner is not None
                _place_regular(
                    transport, target, item.result_bytes, item.mode_int, item.owner
                )
                applied_records.append(
                    {
                        "target": target,
                        "kind": op.kind,
                        "sha256": item.result_sha256,
                        "size": len(item.result_bytes),
                        "mode": f"{item.mode_int:04o}",
                        "owner": item.owner,
                    }
                )
            _append_log(transport, log_path, f"applied {op.kind} {target}")
        applied_doc = {
            "schema_version": SCHEMA_VERSION,
            "version": version,
            "overlay_manifest_sha256": package.manifest_sha256,
            "applied_at": _utc_now(),
            "created_dirs": created_dirs if created_dirs else planned_dirs,
            "entries": applied_records,
        }
        applied_bytes = (
            json.dumps(applied_doc, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        ).encode("utf-8")
        _atomic_write(transport, f"{backup_dir}/applied.json", applied_bytes, 0o600)
        _append_log(transport, log_path, f"install complete applied={len(applied_records)}")
    except Exception as exc:  # noqa: BLE001
        _append_log(transport, log_path, f"install failed during apply: {exc}")
        rollback_log = f"{backup_dir}/rollback.log"
        errors, restored, removed, removed_dirs = _restore_entries(
            transport,
            backup_dir,
            backup_manifest,
            rollback_log,
            created_dirs,
            remove_applied=True,
        )
        message = f"install failed: {exc}"
        if errors:
            message += "; rollback errors: " + "; ".join(errors)
        else:
            message += (
                f"; rolled back (restored={len(restored)} removed={len(removed)} "
                f"removed_dirs={len(removed_dirs)})"
            )
        raise TransactionError(message, rolled_back=not errors) from exc

    return {
        "ok": True,
        "version": version,
        "backup_dir": backup_dir,
        "overlay_manifest_sha256": package.manifest_sha256,
        "applied": applied_records,
        "created_dirs": created_dirs if created_dirs else planned_dirs,
    }


def _plist_path_value(root: Any, path: list[str]) -> tuple[bool, Any]:
    container = root
    for key in path:
        if not isinstance(container, dict) or key not in container:
            return False, None
        container = container[key]
    return True, container


def verify_overlay(transport: Any, package_path: Path) -> dict[str, Any]:
    checked = 0
    errors: list[str] = []
    try:
        package = load_package(Path(package_path))
        ops = _build_ops(package.manifest, package.files)
    except TransactionError as exc:
        return {"checked": 0, "errors": [str(exc)], "ok": False}

    def check(condition: bool, message: str) -> None:
        nonlocal checked
        checked += 1
        if not condition:
            errors.append(message)

    for op in ops:
        target = op.target
        try:
            meta = transport.stat(target)
        except Exception as exc:  # noqa: BLE001
            check(False, f"{op.kind} {target}: stat failed: {exc}")
            continue
        check(meta is not None, f"{op.kind} {target}: target missing")
        if meta is None:
            continue
        if op.kind in ("file-replace", "firmware-stage"):
            assert op.mode_int is not None and op.owner is not None and op.sha256 is not None
            check(meta.kind == "file", f"{op.kind} {target}: not a regular file")
            if meta.kind == "file":
                try:
                    actual = _sha256_bytes(transport.read_bytes(target))
                except Exception as exc:  # noqa: BLE001
                    check(False, f"{op.kind} {target}: read failed: {exc}")
                else:
                    check(actual == op.sha256, f"{op.kind} {target}: sha256 mismatch")
                check(
                    (meta.mode & 0o777) == op.mode_int,
                    f"{op.kind} {target}: mode mismatch",
                )
                check(meta.owner == op.owner, f"{op.kind} {target}: owner mismatch")
        elif op.kind == "symlink":
            check(meta.kind == "symlink", f"symlink {target}: not a symlink")
            if meta.kind == "symlink":
                try:
                    actual_link = transport.readlink(target)
                except Exception as exc:  # noqa: BLE001
                    check(False, f"symlink {target}: readlink failed: {exc}")
                else:
                    check(
                        actual_link == op.link_target,
                        f"symlink {target}: link_target mismatch",
                    )
                check(
                    meta.owner == op.owner,
                    f"symlink {target}: owner mismatch",
                )
        elif op.kind in ("service-policy", "plist-edit"):
            check(meta.kind == "file", f"{op.kind} {target}: not a regular file")
            if meta.kind != "file":
                continue
            if op.mode_int is not None and op.mode_str is not None:
                check(
                    (meta.mode & 0o777) == op.mode_int,
                    f"{op.kind} {target}: mode mismatch",
                )
            if op.owner is not None:
                check(meta.owner == op.owner, f"{op.kind} {target}: owner mismatch")
            try:
                root = plistlib.loads(transport.read_bytes(target))
            except Exception as exc:  # noqa: BLE001
                check(False, f"{op.kind} {target}: invalid plist: {exc}")
                continue
            if not isinstance(root, dict):
                check(False, f"{op.kind} {target}: plist root is not a dictionary")
                continue
            if op.kind == "service-policy":
                layout = op.entry["layout"]
                if layout == "disabled-map":
                    for svc in op.entry["services"]:
                        label = svc["label"]
                        disabled = root.get(label)
                        check(
                            type(disabled) is bool and disabled == (not svc["enabled"]),
                            f"service-policy {target}: service {label} disabled-map mismatch",
                        )
                else:
                    for svc in op.entry["services"]:
                        label = svc["label"]
                        item = root.get(label)
                        check(
                            isinstance(item, dict),
                            f"service-policy {target}: service {label} missing or not a dictionary",
                        )
                        if not isinstance(item, dict):
                            continue
                        disabled = item.get("Disabled")
                        hidden = item.get("Hidden")
                        check(
                            type(disabled) is bool and disabled == (not svc["enabled"]),
                            f"service-policy {target}: service {label} Disabled mismatch",
                        )
                        check(
                            type(hidden) is bool and hidden == (not svc["visible"]),
                            f"service-policy {target}: service {label} Hidden mismatch",
                        )
            else:
                for sop in op.entry["set"]:
                    found, value = _plist_path_value(root, sop["path"])
                    check(
                        found and BUILD.plist_typed_equal(value, sop["value"]),
                        f"plist-edit {target}: set key {'.'.join(sop['path'])} mismatch",
                    )
                for dop in op.entry["delete"]:
                    found, _ = _plist_path_value(root, dop["path"])
                    check(
                        not found,
                        f"plist-edit {target}: delete key {'.'.join(dop['path'])} still present",
                    )
    return {"checked": checked, "errors": errors, "ok": not errors}


def _load_backup_manifest(transport: Any, version: str) -> tuple[str, dict[str, Any]]:
    backup_dir = f"{BACKUP_ROOT}/{version}"
    path = backup_dir + "/backup.json"
    if transport.stat(path) is None:
        raise TransactionError(f"no backup manifest for version {version}")
    try:
        data = json.loads(transport.read_bytes(path).decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise TransactionError(f"invalid backup manifest: {exc}") from exc
    if not isinstance(data, dict) or set(data) != {
        "schema_version",
        "version",
        "overlay_manifest_sha256",
        "created_dirs",
        "entries",
    }:
        raise TransactionError("invalid backup manifest structure")
    if data.get("schema_version") != SCHEMA_VERSION or data.get("version") != version:
        raise TransactionError("backup manifest version mismatch")
    _hex_digest(data.get("overlay_manifest_sha256"), "backup manifest overlay_manifest_sha256")
    dirs = data.get("created_dirs")
    if not isinstance(dirs, list):
        raise TransactionError("backup manifest created_dirs must be a list")
    for item in dirs:
        if not isinstance(item, str):
            raise TransactionError("backup manifest created_dirs entries must be strings")
        _validate_abs_path(item, "backup manifest created_dirs")
    entries = data.get("entries")
    if not isinstance(entries, list):
        raise TransactionError("backup manifest entries must be a list")
    for index, rec in enumerate(entries):
        where = f"backup manifest entries[{index}]"
        if not isinstance(rec, dict):
            raise TransactionError(f"{where}: must be an object")
        target = rec.get("target")
        if not isinstance(target, str):
            raise TransactionError(f"{where}: target must be a string")
        _validate_abs_path(target, where)
        if type(rec.get("existed")) is not bool:
            raise TransactionError(f"{where}: existed must be a boolean")
        if rec["existed"]:
            if rec.get("kind") not in ("file", "symlink"):
                raise TransactionError(f"{where}: invalid kind")
            if not isinstance(rec.get("owner"), str) or not rec["owner"]:
                raise TransactionError(f"{where}: invalid owner")
            if not isinstance(rec.get("mode"), str) or not MODE_RE.fullmatch(rec["mode"]):
                raise TransactionError(f"{where}: invalid mode")
            if rec["kind"] == "file":
                _hex_digest(rec.get("sha256"), f"{where}.sha256")
                if type(rec.get("size")) is not int or rec["size"] < 0:
                    raise TransactionError(f"{where}: invalid size")
                blob = rec.get("backup_path")
                if (
                    not isinstance(blob, str)
                    or not blob.startswith("files/")
                    or ".." in Path(blob).parts
                    or "/" in blob[len("files/") :]
                ):
                    raise TransactionError(f"{where}: invalid backup_path")
            else:
                if not isinstance(rec.get("link_target"), str) or not rec["link_target"]:
                    raise TransactionError(f"{where}: invalid link_target")
    return backup_dir, data


def rollback_overlay(transport: Any, version: str) -> dict[str, Any]:
    result: dict[str, Any] = {
        "ok": False,
        "version": version,
        "restored": [],
        "removed": [],
        "removed_dirs": [],
        "errors": [],
    }
    if not isinstance(version, str) or not VERSION_RE.fullmatch(version):
        result["errors"] = [f"invalid version: {version!r}"]
        return result
    try:
        backup_dir, backup_manifest = _load_backup_manifest(transport, version)
    except TransactionError as exc:
        result["errors"] = [str(exc)]
        return result
    rollback_log = f"{backup_dir}/rollback.log"
    _append_log(transport, rollback_log, f"manual rollback start version={version}")
    errors, restored, removed, removed_dirs = _restore_entries(
        transport,
        backup_dir,
        backup_manifest,
        rollback_log,
        [],
        remove_applied=True,
    )
    if not errors:
        rolled = {
            "schema_version": SCHEMA_VERSION,
            "version": version,
            "rolled_back_at": _utc_now(),
            "overlay_manifest_sha256": backup_manifest["overlay_manifest_sha256"],
            "restored": restored,
            "removed": removed,
            "removed_dirs": removed_dirs,
        }
        try:
            _atomic_write(
                transport,
                f"{backup_dir}/rolled_back.json",
                (json.dumps(rolled, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
                    "utf-8"
                ),
                0o600,
            )
            _append_log(transport, rollback_log, f"manual rollback complete version={version}")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"failed to record rolled_back.json: {exc}")
    result.update(
        {
            "ok": not errors,
            "restored": restored,
            "removed": removed,
            "removed_dirs": removed_dirs,
            "errors": errors,
        }
    )
    return result
