#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Minimal rootfs base first-boot initialization applied during HFS+ assembly.

The immutable base rootfs is extracted from the Apple IPSW and already carries
the iOS directory tree.  This module only enforces the small set of directory
permissions, standard device nodes and compatibility symlinks needed on the
first mount of the HFS+ image, without duplicating runtime/launchd policy
(T-M2-14 owns first-boot userland jobs).

Ownership/modes observed in the Apple iOS 18.7.8 (22H352) root APFS image
(evidence: 2026-12-29-tm2-18-rootfs):
  - /private/var/tmp    1777 root:wheel
  - /private/var/root    750 root:wheel
  - /private/var/mobile  711 mobile(501):mobile(501)
  - /private/var/log     755 root:wheel
  - /private/var/run     775 root:operator(1)
  - /tmp -> private/var/tmp, /var -> private/var, /etc -> private/etc

Device node numbers are XNU devfs definitions, pinned XNU source
``xnu-11215.81.4`` at commit d4514f0bc1d3f944c22d92e68b646ac3fb40d452:
  bsd/miscfs/devfs/devfs_vfsops.c:115-130:
    console char 0,0 mode 0622; tty char 2,0 mode 0666;
    null char 3,2 mode 0666; zero char 3,3 mode 0666.
  GID_WHEEL=0 / UID_ROOT=0 from bsd/miscfs/devfs/devfs.h:140-146.
(random/urandom get a dynamically allocated major in
 bsd/dev/random/randomdev.c:53-55, so they are left to devfs.)
"""
from __future__ import annotations

import argparse
import collections
import errno
import os
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

SCHEMA_VERSION = 1
UID_ROOT = 0
GID_WHEEL = 0
UID_MOBILE = 501
GID_MOBILE = 501
# The pinned RELEASE XNU init_programs[] entry is /sbin/launchd
# (bsd/kern/kern_exec.c:7170-7177,7210-7266 in pinned xnu-11215.81.4;
#  registered in pins/xnu.toml [boot_info].init_program_source).
BOOT_ENTRY_PATH = "sbin/launchd"
BOOT_ENTRY_SOURCE = "pins/xnu.toml:boot_info.init_program_source"
TMP_DIR_PATH = "private/var/tmp"
TMP_DIR_MODE = 0o1777
MAX_SYMLINKS = 40


@dataclass(frozen=True)
class FirstbootEntry:
    path: str
    kind: str  # "dir" | "symlink" | "char"
    mode: int
    uid: int
    gid: int
    source: str
    target: str | None = None
    major: int | None = None
    minor: int | None = None


BASE_ENTRIES: tuple[FirstbootEntry, ...] = (
    FirstbootEntry("dev", "dir", 0o755, UID_ROOT, GID_WHEEL, "evidence:2026-12-29-tm2-18-rootfs"),
    FirstbootEntry(
        "private/var/tmp", "dir", 0o1777, UID_ROOT, GID_WHEEL,
        "evidence:2026-12-29-tm2-18-rootfs",
    ),
    FirstbootEntry(
        "private/var/root", "dir", 0o750, UID_ROOT, GID_WHEEL,
        "evidence:2026-12-29-tm2-18-rootfs",
    ),
    FirstbootEntry(
        "private/var/mobile", "dir", 0o711, UID_MOBILE, GID_MOBILE,
        "evidence:2026-12-29-tm2-18-rootfs",
    ),
    FirstbootEntry(
        "private/var/log", "dir", 0o755, UID_ROOT, GID_WHEEL,
        "evidence:2026-12-29-tm2-18-rootfs",
    ),
    FirstbootEntry(
        "private/var/run", "dir", 0o775, UID_ROOT, 1,
        "evidence:2026-12-29-tm2-18-rootfs",
    ),
    FirstbootEntry(
        "private/preboot/Cryptexes/OS", "dir", 0o755, UID_ROOT, GID_WHEEL,
        "spec:docs/ARCHITECTURE.md#6.1",
    ),
    FirstbootEntry(
        "private/preboot/Cryptexes/App", "dir", 0o755, UID_ROOT, GID_WHEEL,
        "spec:docs/ARCHITECTURE.md#6.1",
    ),
    FirstbootEntry(
        "tmp", "symlink", 0o777, UID_ROOT, GID_WHEEL,
        "evidence:2026-12-29-tm2-18-rootfs", target="private/var/tmp",
    ),
    FirstbootEntry(
        "var", "symlink", 0o777, UID_ROOT, GID_WHEEL,
        "evidence:2026-12-29-tm2-18-rootfs", target="private/var",
    ),
    FirstbootEntry(
        "etc", "symlink", 0o777, UID_ROOT, GID_WHEEL,
        "evidence:2026-12-29-tm2-18-rootfs", target="private/etc",
    ),
    FirstbootEntry(
        "dev/console", "char", 0o622, UID_ROOT, GID_WHEEL,
        "pins/xnu.toml:bsd/miscfs/devfs/devfs_vfsops.c:115-116",
        major=0, minor=0,
    ),
    FirstbootEntry(
        "dev/tty", "char", 0o666, UID_ROOT, GID_WHEEL,
        "pins/xnu.toml:bsd/miscfs/devfs/devfs_vfsops.c:117-118",
        major=2, minor=0,
    ),
    FirstbootEntry(
        "dev/null", "char", 0o666, UID_ROOT, GID_WHEEL,
        "pins/xnu.toml:bsd/miscfs/devfs/devfs_vfsops.c:126-127",
        major=3, minor=2,
    ),
    FirstbootEntry(
        "dev/zero", "char", 0o666, UID_ROOT, GID_WHEEL,
        "pins/xnu.toml:bsd/miscfs/devfs/devfs_vfsops.c:128-129",
        major=3, minor=3,
    ),
)


class FirstbootError(ValueError):
    """Invalid firstboot entry table or apply failure."""


def _safe_relative(path: str) -> bool:
    if not isinstance(path, str) or not path or path.startswith("/"):
        return False
    parts = Path(path).parts
    return all(part not in ("", ".", "..") for part in parts)


def validate_entries(entries: tuple[FirstbootEntry, ...] | list[FirstbootEntry]) -> list[str]:
    errors: list[str] = []
    seen: set[str] = set()
    if not entries:
        return ["firstboot entry list is empty"]
    for index, entry in enumerate(entries):
        where = f"entry[{index}]"
        if not isinstance(entry, FirstbootEntry):
            errors.append(f"{where}: must be FirstbootEntry")
            continue
        if not _safe_relative(entry.path):
            errors.append(f"{where}: unsafe path {entry.path!r}")
        if entry.path in seen:
            errors.append(f"{where}: duplicate path {entry.path!r}")
        seen.add(entry.path)
        if entry.kind not in ("dir", "symlink", "char"):
            errors.append(f"{where}: unsupported kind {entry.kind!r}")
        if type(entry.mode) is not int or not 0 <= entry.mode <= 0o7777:
            errors.append(f"{where}: invalid mode")
        if type(entry.uid) is not int or entry.uid < 0:
            errors.append(f"{where}: invalid uid")
        if type(entry.gid) is not int or entry.gid < 0:
            errors.append(f"{where}: invalid gid")
        if not isinstance(entry.source, str) or not entry.source.startswith(
            ("evidence:", "spec:", "apple:", "linux:", "pins/")
        ):
            errors.append(f"{where}: missing sourced rationale")
        if entry.kind == "symlink":
            if not isinstance(entry.target, str) or not entry.target:
                errors.append(f"{where}: symlink target missing")
        elif entry.target is not None:
            errors.append(f"{where}: target only valid for symlink")
        if entry.kind == "char":
            if type(entry.major) is not int or entry.major < 0:
                errors.append(f"{where}: invalid char major")
            if type(entry.minor) is not int or entry.minor < 0:
                errors.append(f"{where}: invalid char minor")
        elif entry.major is not None or entry.minor is not None:
            errors.append(f"{where}: major/minor only valid for char device")
    return errors


def _resolve_in_root(root: Path, rel: str) -> tuple[Path, str]:
    """Resolve a root-relative path (following symlinks) confined to root."""
    if not _safe_relative(rel):
        raise FirstbootError(f"unsafe root-relative path: {rel!r}")
    pending = collections.deque(Path(rel).parts)
    resolved: list[str] = []
    links = 0
    while pending:
        part = pending.popleft()
        if part in ("", "."):
            continue
        if part == "..":
            if not resolved:
                raise FirstbootError(f"path escapes rootfs: {rel}")
            resolved.pop()
            continue
        candidate = root.joinpath(*resolved, part)
        try:
            existing = os.lstat(candidate)
        except FileNotFoundError as exc:
            raise FirstbootError(f"missing boot entry: {rel}") from exc
        if stat.S_ISLNK(existing.st_mode):
            links += 1
            if links > MAX_SYMLINKS:
                raise FirstbootError(f"too many symlinks resolving {rel}")
            try:
                target = os.readlink(candidate)
            except OSError as exc:
                raise FirstbootError(f"cannot read symlink for {rel}") from exc
            target_parts = list(Path(target).parts)
            if target.startswith("/"):
                resolved = []
                target_parts = [p for p in target_parts if p not in ("", "/")]
            pending.extendleft(reversed(target_parts))
            continue
        resolved.append(part)
    if not resolved:
        raise FirstbootError(f"invalid boot entry: {rel}")
    final = root.joinpath(*resolved)
    try:
        final_stat = os.stat(final)
    except FileNotFoundError as exc:
        raise FirstbootError(f"missing boot entry: {rel}") from exc
    if not stat.S_ISREG(final_stat.st_mode):
        raise FirstbootError(f"boot entry is not a regular file: {rel}")
    if (final_stat.st_mode & 0o111) == 0:
        raise FirstbootError(f"boot entry is not executable: {rel}")
    return final, "/".join(resolved)


def verify_boot_prerequisites(root: Path) -> dict:
    """Validate the minimal launchd entry and marker directory after firstboot.

    Pinned XNU bsdinit_task() calls load_init_program(), which tries
    /sbin/launchd first and panics on exec failure (bsd/kern/bsd_init.c:
    1074-1100, bsd/kern/kern_exec.c:7170-7177,7210-7266). The earlyfix job
    writes /private/var/tmp/raphael-boot-healthy, so the 1777 tmp directory
    must also be present.
    """
    root = Path(root)
    if not root.is_dir():
        raise FirstbootError(f"rootfs mount is not a directory: {root.name or '<root>'}")
    resolved_path, resolved_rel = _resolve_in_root(root, BOOT_ENTRY_PATH)
    tmp_dir = root / TMP_DIR_PATH
    try:
        tmp_stat = os.stat(tmp_dir)
    except FileNotFoundError as exc:
        raise FirstbootError(f"missing marker directory: {TMP_DIR_PATH}") from exc
    if not stat.S_ISDIR(tmp_stat.st_mode):
        raise FirstbootError(f"marker directory is not a directory: {TMP_DIR_PATH}")
    if stat.S_IMODE(tmp_stat.st_mode) != TMP_DIR_MODE:
        raise FirstbootError(f"unexpected marker directory mode: {TMP_DIR_PATH}")
    return {
        "boot_entry": BOOT_ENTRY_PATH,
        "resolved": resolved_rel,
        "resolved_path": str(resolved_path),
        "tmp_dir": TMP_DIR_PATH,
        "tmp_mode": f"{TMP_DIR_MODE:04o}",
        "source": BOOT_ENTRY_SOURCE,
    }


def plan_summary() -> dict:
    errors = validate_entries(BASE_ENTRIES)
    if errors:
        raise FirstbootError("; ".join(errors))
    counts = {"dir": 0, "symlink": 0, "char": 0}
    for entry in BASE_ENTRIES:
        counts[entry.kind] += 1
    return {
        "schema_version": SCHEMA_VERSION,
        "entries": len(BASE_ENTRIES),
        "directories": counts["dir"],
        "symlinks": counts["symlink"],
        "device_nodes": counts["char"],
        "paths": sorted(entry.path for entry in BASE_ENTRIES),
    }


def _default_mknod(path: str, mode: int, device: int) -> None:
    os.mknod(path, mode, device)


def _default_chown(path: str, uid: int, gid: int) -> None:
    os.lchown(path, uid, gid)


def _default_chmod(path: str, mode: int) -> None:
    os.chmod(path, mode)


def apply_firstboot(
    root: Path,
    *,
    entries: tuple[FirstbootEntry, ...] = BASE_ENTRIES,
    mknod=_default_mknod,
    chown=_default_chown,
    chmod=_default_chmod,
) -> dict:
    """Apply firstboot entries under a mounted rootfs directory idempotently."""
    errors = validate_entries(entries)
    if errors:
        raise FirstbootError("; ".join(errors))
    root = Path(root)
    if not root.is_dir():
        raise FirstbootError(f"rootfs mount is not a directory: {root.name or '<root>'}")
    created = 0
    checked = 0
    device_nodes = 0
    dirs = 0
    symlinks = 0
    for entry in entries:
        target = root / entry.path
        try:
            existing = os.lstat(target)
            exists = True
        except FileNotFoundError:
            existing = None
            exists = False
        if entry.kind == "dir":
            if exists and not stat.S_ISDIR(existing.st_mode):
                raise FirstbootError(f"expected directory: {entry.path}")
            if not exists:
                target.mkdir(parents=True, exist_ok=True)
                created += 1
            else:
                checked += 1
            chown(str(target), entry.uid, entry.gid)
            chmod(str(target), entry.mode)
            dirs += 1
        elif entry.kind == "symlink":
            if exists:
                if not stat.S_ISLNK(existing.st_mode):
                    raise FirstbootError(f"expected symlink: {entry.path}")
                if os.readlink(target) != entry.target:
                    raise FirstbootError(
                        f"unexpected symlink target for {entry.path}"
                    )
                checked += 1
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                os.symlink(entry.target, target)
                chown(str(target), entry.uid, entry.gid)
                created += 1
            symlinks += 1
        else:
            if exists:
                if not stat.S_ISCHR(existing.st_mode):
                    raise FirstbootError(f"expected char device: {entry.path}")
                if os.major(existing.st_rdev) != entry.major or os.minor(
                    existing.st_rdev
                ) != entry.minor:
                    raise FirstbootError(f"char device number mismatch: {entry.path}")
                checked += 1
            else:
                target.parent.mkdir(parents=True, exist_ok=True)
                mknod(str(target), stat.S_IFCHR | entry.mode, os.makedev(entry.major, entry.minor))
                chown(str(target), entry.uid, entry.gid)
                chmod(str(target), entry.mode)
                created += 1
            device_nodes += 1
    return {
        "schema_version": SCHEMA_VERSION,
        "entries": len(entries),
        "created": created,
        "checked": checked,
        "directories": dirs,
        "symlinks": symlinks,
        "device_nodes": device_nodes,
        "ok": True,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Inspect or apply the minimal rootfs firstboot entry set."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("plan")
    apply_p = sub.add_parser("apply")
    apply_p.add_argument("--root", required=True)
    args = parser.parse_args(argv)
    try:
        if args.command == "plan":
            import json

            print(json.dumps(plan_summary(), sort_keys=True, indent=2))
            return 0
        summary = apply_firstboot(Path(args.root))
        print(
            f"firstboot: ok entries={summary['entries']} created={summary['created']} "
            f"checked={summary['checked']}"
        )
        return 0
    except FirstbootError as exc:
        print(f"firstboot: FAIL: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        if exc.errno in (errno.EPERM, errno.EACCES, errno.EOPNOTSUPP):
            print("firstboot: FAIL: operation not permitted", file=sys.stderr)
        else:
            print(f"firstboot: FAIL: {exc.strerror or type(exc).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
