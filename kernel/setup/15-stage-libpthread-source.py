#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Stage pinned Apple OSS libpthread kernel sources into an XNU tree.

Invoked by tools/xnu-tree sync/verify as:

    15-stage-libpthread-source.py <repo-root> <xnu-tree>

The pin lives in pins/xnu.toml [libpthread] (libpthread-535, commit
c032e0b0..., tarball size 230399, sha256 e7241465...). The tarball is cached
under <repo-root>/research/inputs/releases/<basename> or supplied via
RAPHAEL_LIBPTHREAD_TARBALL; every use verifies size and sha256.

Only upstream kernel sources (kern/*.c, kern/*.h), public/private headers
(include/**/*.h, private/**/*.h) are extracted to bsd/raphael_libpthread/,
preserving upstream copyright/license notices verbatim (APSL-2.0 / OSReference /
Apache-2.0 headers or upstream copyright line; Copyright marker verified per file,
fail closed if missing). A build-local TargetConditionals.h for
XNU_TARGET_OS_OSX (same macro set as 10-stage-hfs-source.py) is placed at the
stage root. All staged paths are listed in <tree>/.git/info/exclude so the XNU
tree stays clean; wrapper/compat files are owned by the XNU patch series and
are never removed or modified by this hook.
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import sys
import tarfile
import tempfile
import tomllib
import urllib.parse
import urllib.request
from pathlib import Path

COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ALLOWED_TOPS = ("kern", "include", "private")
ALLOWED_SUFFIXES = (".c", ".h")
REQUIRED_MEMBERS = (
    "kern/kern_init.c",
    "kern/kern_support.c",
    "kern/kern_synch.c",
    "kern/kern_internal.h",
    "kern/synch_internal.h",
    "kern/kern_trace.h",
    "include/pthread/qos.h",
    "private/pthread/qos_private.h",
)
TARGET_CONDITIONALS_HEADER = (
    "/* SPDX-License-Identifier: BSD-2-Clause-Patent */\n"
    "/* raphael-ios18: build-local TargetConditionals.h for the XNU_TARGET_OS_OSX\n"
    " * kernel build (SDK /usr/include is excluded by -nostdlibinc). */\n"
    "#ifndef __TARGETCONDITIONALS__\n"
    "#define __TARGETCONDITIONALS__\n"
    "#define TARGET_OS_MAC 1\n"
    "#define TARGET_OS_OSX 1\n"
    "#define TARGET_OS_IPHONE 0\n"
    "#define TARGET_OS_IOS 0\n"
    "#define TARGET_OS_SIMULATOR 0\n"
    "#define TARGET_OS_VISION 0\n"
    "#define TARGET_CPU_ARM64 1\n"
    "#define TARGET_OS_EMBEDDED 0\n"
    "#define TARGET_OS_WATCH 0\n"
    "#define TARGET_OS_TV 0\n"
    "#define TARGET_OS_BRIDGE 0\n"
    "#define TARGET_OS_DRIVERKIT 0\n"
    "#define TARGET_OS_MACCATALYST 0\n"
    "#define TARGET_OS_WIN32 0\n"
    "#define TARGET_OS_UNIX 0\n"
    "#endif /* __TARGETCONDITIONALS__ */\n"
).encode("utf-8")

# Mechanical staged-copy build adaptations for compiling pinned libpthread-535
# kern/ inside XNU xnu-11215.81.4 (original archive is never modified; only the
# staged working copy under bsd/raphael_libpthread is adjusted).
# Every entry is (relative_path, old_text, new_text, expected_count) and fails
# closed with SetupError if upstream text does not match exactly.
STAGING_REPLACEMENTS = (
    (
        "kern/kern_trace.h",
        "vm_kernel_unslide_or_perm_external(ptr,",
        "vm_kernel_unslide_or_perm_external((vm_offset_t)ptr,",
        1,
    ),
    (
        "kern/kern_synch.c",
        "pthread_kern->psynch_wait_update_owner(kwq,",
        "pthread_kern->psynch_wait_update_owner((uintptr_t)kwq,",
        4,
    ),
    (
        "kern/kern_synch.c",
        "pthread_kern->psynch_wait_complete(kwq,",
        "pthread_kern->psynch_wait_complete((uintptr_t)kwq,",
        1,
    ),
    (
        "kern/kern_synch.c",
        "pthread_kern->psynch_wait_wakeup(kwq,",
        "pthread_kern->psynch_wait_wakeup((uintptr_t)kwq,",
        2,
    ),
    (
        "kern/kern_support.c",
        'panic(__func__ ": thread_set_wq_state failed: %d", error);',
        'panic("thread_set_wq_state failed: %d", error);',
        4,
    ),
    (
        "kern/kern_support.c",
        "*kevent_list_out = NULL;",
        "*kevent_list_out = 0;",
        1,
    ),
    (
        "kern/kern_support.c",
        "user_addr_t kevent_list = NULL;",
        "user_addr_t kevent_list = 0;",
        2,
    ),
    (
        "kern/kern_support.c",
        "workq_kevent(p, &th_addrs, NULL,",
        "workq_kevent(p, &th_addrs, 0,",
        1,
    ),
)


def _apply_staging_replacements(selected: dict[str, bytes]) -> dict[str, bytes]:
    out = dict(selected)
    for rel, old, new, expected in STAGING_REPLACEMENTS:
        if rel not in out:
            raise SetupError(f"staging rewrite target missing from archive: {rel}")
        text = out[rel].decode("utf-8")
        count = text.count(old)
        if count != expected:
            raise SetupError(
                f"staging rewrite count mismatch in {rel}: {old!r} "
                f"expected {expected}, found {count}"
            )
        text = text.replace(old, new)
        if new and old not in new:
            if text.count(old) != 0:
                raise SetupError(f"staging rewrite left unreplaced occurrences in {rel}: {old!r}")
        out[rel] = text.encode("utf-8")
    return out



EXCLUDE_LINES = (
    "/bsd/raphael_libpthread/kern/",
    "/bsd/raphael_libpthread/include/",
    "/bsd/raphael_libpthread/private/",
    "/bsd/raphael_libpthread/TargetConditionals.h",
)


class SetupError(RuntimeError):
    """User-facing staging failure."""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verify_archive(path: Path, size: int, sha256: str) -> None:
    if not path.is_file():
        raise SetupError(f"archive missing: {path}")
    actual_size = path.stat().st_size
    if actual_size != size:
        raise SetupError(
            f"archive size mismatch for {path.name}: {actual_size} != {size}"
        )
    actual_sha = _sha256_file(path)
    if actual_sha != sha256:
        raise SetupError(
            f"archive sha256 mismatch for {path.name}: {actual_sha} != {sha256}"
        )


def _obtain_archive(root: Path, pin: dict) -> Path:
    archive_url = pin["archive_url"]
    commit = pin["commit"]
    size = pin["size"]
    sha256 = pin["tarball_sha256"]
    override = os.environ.get("RAPHAEL_LIBPTHREAD_TARBALL")
    if override:
        path = Path(override)
        _verify_archive(path, size, sha256)
        return path

    basename = Path(urllib.parse.urlparse(archive_url).path).name or commit
    cache = root / "research" / "inputs" / "releases" / basename
    if cache.exists():
        _verify_archive(cache, size, sha256)
        return cache

    cache.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=cache.name + ".part.", dir=str(cache.parent)
    )
    os.close(fd)
    tmp = Path(tmp_name)
    request = urllib.request.Request(
        archive_url,
        headers={"User-Agent": "raphael-ios18-libpthread-setup/1"},
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response, tmp.open(
            "wb"
        ) as output:
            shutil.copyfileobj(response, output)
    except Exception as exc:  # noqa: BLE001 - report download failure
        tmp.unlink(missing_ok=True)
        raise SetupError(f"cannot download {archive_url}: {exc}") from exc
    try:
        _verify_archive(tmp, size, sha256)
    except SetupError:
        tmp.unlink(missing_ok=True)
        raise
    os.replace(tmp, cache)
    return cache


def _member_rel(name: str, top: str) -> str | None:
    if not name.startswith(top + "/"):
        raise SetupError(f"unexpected tarball top-level entry: {name!r}")
    rel = name[len(top) + 1 :]
    if not rel:
        return None
    parts = Path(rel).parts
    if rel.startswith("/") or ".." in parts or "." in parts:
        raise SetupError(f"unsafe tarball member path: {name!r}")
    if not rel.startswith(tuple(t + "/" for t in ALLOWED_TOPS)):
        return None
    if not rel.endswith(ALLOWED_SUFFIXES):
        return None
    return rel


def _write_exclude(tree: Path) -> None:
    exclude = tree / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    lines = exclude.read_text(encoding="utf-8").splitlines() if exclude.is_file() else []
    changed = False
    for entry in EXCLUDE_LINES:
        if entry not in lines:
            lines.append(entry)
            changed = True
    if changed or not exclude.is_file():
        exclude.write_text("\n".join(lines) + "\n", encoding="utf-8")


def stage(root: Path, tree: Path) -> int:
    root = root.resolve()
    tree = tree.resolve()
    pin_path = root / "pins" / "xnu.toml"
    try:
        pins = tomllib.loads(pin_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - report any parse failure
        raise SetupError(f"cannot read {pin_path}: {exc}") from exc
    pin = pins.get("libpthread")
    if not isinstance(pin, dict):
        raise SetupError("pins/xnu.toml missing [libpthread]")
    commit = pin.get("commit")
    sha256 = pin.get("tarball_sha256")
    size = pin.get("size")
    archive_url = pin.get("archive_url")
    if not isinstance(commit, str) or not COMMIT_RE.fullmatch(commit):
        raise SetupError("pins/xnu.toml [libpthread].commit must be a 40-char commit")
    if not isinstance(sha256, str) or not SHA256_RE.fullmatch(sha256):
        raise SetupError("pins/xnu.toml [libpthread].tarball_sha256 must be sha256")
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        raise SetupError("pins/xnu.toml [libpthread].size must be a positive integer")
    if not isinstance(archive_url, str) or not archive_url.startswith("https://"):
        raise SetupError("pins/xnu.toml [libpthread].archive_url must be https")
    if commit not in archive_url:
        raise SetupError("pins/xnu.toml [libpthread].archive_url must name commit")

    archive = _obtain_archive(root, pin)
    top = f"libpthread-{commit}"
    selected: dict[str, bytes] = {}
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar.getmembers():
            if not member.name:
                continue
            if not (member.name == top or member.name.startswith(top + "/")):
                if member.name.startswith("./") or member.name == "pax_global_header":
                    continue
                raise SetupError(
                    f"unexpected tarball entry outside {top}/: {member.name!r}"
                )
            if member.isdir():
                continue
            rel = _member_rel(member.name, top)
            if rel is None:
                continue
            if not member.isfile():
                raise SetupError(f"tarball entry is not a regular file: {member.name!r}")
            extracted = tar.extractfile(member)
            if extracted is None:
                raise SetupError(f"cannot read tarball entry: {member.name!r}")
            data = extracted.read()
            if b"Copyright" not in data[:1024]:
                raise SetupError(
                    f"copyright notice missing from upstream member: {rel}"
                )
            selected[rel] = data
    missing = [rel for rel in REQUIRED_MEMBERS if rel not in selected]
    if missing:
        raise SetupError(
            "missing required libpthread member(s): " + ", ".join(missing)
        )
    if "TargetConditionals.h" in selected:
        raise SetupError("pinned libpthread archive unexpectedly contains root TargetConditionals.h")
    selected = _apply_staging_replacements(selected)
    selected["TargetConditionals.h"] = TARGET_CONDITIONALS_HEADER

    stage_dir = tree / "bsd" / "raphael_libpthread"
    for subdir in ALLOWED_TOPS:
        target = stage_dir / subdir
        if target.is_symlink() or (target.exists() and not target.is_dir()):
            raise SetupError(f"unexpected non-directory at {target}")
        if target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True)
    for rel, data in sorted(selected.items()):
        destination = stage_dir / rel
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists() and destination.is_symlink():
            raise SetupError(f"refusing to write through symlink {destination}")
        destination.write_bytes(data)
        os.chmod(destination, 0o644)
    _write_exclude(tree)
    return len(selected)


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(
            "usage: 15-stage-libpthread-source.py <repo-root> <xnu-tree>",
            file=sys.stderr,
        )
        return 2
    try:
        count = stage(Path(argv[1]), Path(argv[2]))
    except SetupError as exc:
        print(f"15-stage-libpthread-source: {exc}", file=sys.stderr)
        return 1
    print(f"15-stage-libpthread-source: staged {count} files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
