#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Stage pinned Apple OSS HFS source into an XNU tree (T-M1-25).

Invoked by tools/xnu-tree sync/verify as:

    10-stage-hfs-source.py <repo-root> <xnu-tree>

The pin lives in pins/xnu.toml [hfs] (hfs-677.81.4, commit 0379993f...,
tarball sha256 570ed75d...).  The tarball is cached under
<repo-root>/research/inputs/releases/<commit> (same cache as tools/fetch-inputs)
or supplied with RAPHAEL_HFS_TARBALL; every use verifies size and sha256.

Only the HFS kernel sources (core/*.c, core/*.h, hfs_encodings/*.c and *.h)
and APPLE_LICENSE are extracted to bsd/raphael_hfs/.  The staged paths are
listed in <tree>/.git/info/exclude so the XNU tree stays clean; patches in
kernel/patches/xnu-11215.81.4/ own the compat header, builtin registration and
safe build-file wiring.

Adaptations to the pinned HFS kext sources for this kernel build:
  - core/hfs_iokit.h includes <AppleKeyStore/AppleKeyStoreFSServices.h> and
    declares four content-protection key wrappers. CONFIG_PROTECT is disabled
    (no AppleKeyStore), so the staged copy omits that include and the four
    declarations deterministically (fail closed if the layout changes).
  - <TargetConditionals.h> is not on the XNU -nostdlibinc kernel include path,
    while both core/kext-config.h and XNU headers included by HFS (after the
    compat header undefs XNU_KERNEL_PRIVATE) include it. Stage a deterministic
    build-local core/TargetConditionals.h for the XNU_TARGET_OS_OSX target
    (same macro set a macOS kext build sees).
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
HFS_SOURCE_DIRS = ("core", "hfs_encodings")
HFS_SOURCE_SUFFIXES = (".c", ".h")
REQUIRED_MEMBERS = (
    "APPLE_LICENSE",
    "core/hfs.h",
    "core/hfs_vfsops.c",
    "core/hfs_vnops.c",
    "core/hfs_vfsutils.c",
    "core/hfs_catalog.c",
    "core/hfs_iokit.h",
    "core/kext-config.h",
    "core/MacOSStubs.c",
    "core/BTree.c",
    "hfs_encodings/hfs_encodings.c",
    "hfs_encodings/hfs_encodinghint.c",
    "hfs_encodings/hfs_encodings.h",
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

EXCLUDE_LINES = (
    "/bsd/raphael_hfs/core/",
    "/bsd/raphael_hfs/hfs_encodings/",
    "/bsd/raphael_hfs/APPLE_LICENSE",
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
    override = os.environ.get("RAPHAEL_HFS_TARBALL")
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
    # Unique per-process temp name so concurrent worktrees sharing the same
    # research/inputs cache never interleave writes into one .part file.
    fd, tmp_name = tempfile.mkstemp(
        prefix=cache.name + ".part.", dir=str(cache.parent)
    )
    os.close(fd)
    tmp = Path(tmp_name)
    request = urllib.request.Request(
        archive_url,
        headers={"User-Agent": "raphael-ios18-hfs-setup/1"},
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
    if rel == "APPLE_LICENSE":
        return rel
    if len(parts) == 2 and parts[0] in HFS_SOURCE_DIRS:
        if Path(parts[1]).suffix in HFS_SOURCE_SUFFIXES:
            return rel
    return None


def _transform_iokit(text: str) -> str:
    include_line = "#include <AppleKeyStore/AppleKeyStoreFSServices.h>\n"
    if text.count(include_line) != 1:
        raise SetupError(
            "hfs_iokit.h no longer has the expected AppleKeyStore include"
        )
    text = text.replace(
        include_line,
        "/* raphael-ios18: CONFIG_PROTECT is disabled; AppleKeyStore types are not used. */\n",
        1,
    )
    start = text.find("int hfs_unwrap_key(")
    backup = text.find("int hfs_backup_key(", start) if start >= 0 else -1
    if start < 0 or backup < 0:
        raise SetupError(
            "hfs_iokit.h no longer has the expected key wrapper declarations"
        )
    end_semi = text.find(");", backup)
    if end_semi < 0:
        raise SetupError("hfs_iokit.h key wrapper block is unterminated")
    end = end_semi + 2
    if text[end : end + 1] == "\n":
        end += 1
    removed = text[start:end]
    for name in (
        "hfs_unwrap_key",
        "hfs_rewrap_key",
        "hfs_new_key",
        "hfs_backup_key",
    ):
        if f"int {name}(" not in removed:
            raise SetupError(f"hfs_iokit.h key wrapper {name} missing from block")
    replacement = (
        "/* raphael-ios18: key wrapper declarations omitted (CONFIG_PROTECT disabled). */\n"
    )
    return text[:start] + replacement + text[end:]


def _write_exclude(tree: Path) -> None:
    exclude = tree / ".git" / "info" / "exclude"
    if not exclude.parent.is_dir():
        raise SetupError(f"not a Git checkout (missing {exclude.parent})")
    existing = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
    lines = existing.splitlines()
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
    pin = pins.get("hfs")
    if not isinstance(pin, dict):
        raise SetupError("pins/xnu.toml missing [hfs]")
    commit = pin.get("commit")
    sha256 = pin.get("tarball_sha256")
    size = pin.get("size")
    archive_url = pin.get("archive_url")
    if not isinstance(commit, str) or not COMMIT_RE.fullmatch(commit):
        raise SetupError("pins/xnu.toml [hfs].commit must be a 40-char commit")
    if not isinstance(sha256, str) or not SHA256_RE.fullmatch(sha256):
        raise SetupError("pins/xnu.toml [hfs].tarball_sha256 must be sha256")
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        raise SetupError("pins/xnu.toml [hfs].size must be a positive integer")
    if not isinstance(archive_url, str) or not archive_url.startswith("https://"):
        raise SetupError("pins/xnu.toml [hfs].archive_url must be https")
    if commit not in archive_url:
        raise SetupError("pins/xnu.toml [hfs].archive_url must name commit")

    archive = _obtain_archive(root, pin)
    top = f"hfs-{commit}"
    selected: dict[str, bytes] = {}
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar.getmembers():
            if not member.name:
                continue
            if not (member.name == top or member.name.startswith(top + "/")):
                # Ignore PAX metadata entries if any (none expected in codeload).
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
            if rel == "core/hfs_iokit.h":
                data = _transform_iokit(data.decode("utf-8")).encode("utf-8")
            selected[rel] = data
    missing = [rel for rel in REQUIRED_MEMBERS if rel not in selected]
    if missing:
        raise SetupError("missing required HFS source member(s): " + ", ".join(missing))
    if "core/TargetConditionals.h" in selected:
        raise SetupError("pinned HFS archive unexpectedly contains TargetConditionals.h")
    selected["core/TargetConditionals.h"] = TARGET_CONDITIONALS_HEADER

    stage_dir = tree / "bsd" / "raphael_hfs"
    for subdir in HFS_SOURCE_DIRS:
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
            "usage: 10-stage-hfs-source.py <repo-root> <xnu-tree>",
            file=sys.stderr,
        )
        return 2
    try:
        count = stage(Path(argv[1]), Path(argv[2]))
    except SetupError as exc:
        print(f"setup/hfs: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:  # noqa: BLE001 - fail closed on staging errors
        print(f"setup/hfs: unexpected error: {exc}", file=sys.stderr)
        return 1
    print(f"setup/hfs: staged {count} pinned hfs-677.81.4 files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
