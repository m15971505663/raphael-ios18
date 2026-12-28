#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Build a deterministic runtime overlay payload from runtime/overlay.toml.

This is the M0 minimal skeleton: it validates overlay schema v1, materializes
declarative `file-replace` and `symlink` entries into a payload directory,
writes a deterministic manifest.json, and packs manifest + payload into a
deterministic runtime.tar.  Device install/verify/rollback are later tasks.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import shutil
import sys
import tarfile
import tempfile
import tomllib
from pathlib import Path

SCHEMA_VERSION = 1
VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")
MODE_RE = re.compile(r"^[0-7]{3,4}$")
SUPPORTED_KINDS = {"file-replace", "symlink"}
KNOWN_KINDS = SUPPORTED_KINDS | {"service-policy", "plist-edit", "firmware-stage"}
TARGET_RE = re.compile(r"^/(?:[^/]+/)*[^/]+$")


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


def _validate_target(value: object, where: str) -> str:
    if not isinstance(value, str) or not value:
        raise RuntimeBuildError(f"{where}: target must be a non-empty absolute path")
    if value == "/" or not TARGET_RE.fullmatch(value):
        raise RuntimeBuildError(
            f"{where}: target must be a normalized absolute path without '..': {value!r}"
        )
    if any(part in (".", "..") for part in value.split("/")) or "\x00" in value:
        raise RuntimeBuildError(
            f"{where}: target must be a normalized absolute path without '..': {value!r}"
        )
    return value


def _validate_source(root: Path, value: object, where: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise RuntimeBuildError(f"{where}: source must be a non-empty relative path")
    src = Path(value)
    if src.is_absolute() or ".." in src.parts or "\x00" in value:
        raise RuntimeBuildError(f"{where}: source must stay inside repository: {value!r}")
    resolved_root = root.resolve()
    resolved = (resolved_root / src).resolve()
    try:
        resolved.relative_to(resolved_root)
    except ValueError as exc:
        raise RuntimeBuildError(f"{where}: source escapes repository: {value!r}") from exc
    if not resolved.is_file():
        raise RuntimeBuildError(f"{where}: source file missing: {value}")
    return resolved


def _validate_text(value: object, field: str, where: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RuntimeBuildError(f"{where}: {field} must be a non-empty string")
    if "\x00" in value:
        raise RuntimeBuildError(f"{where}: {field} contains NUL")
    return value


def _parse_overlay(root: Path, overlay_path: Path) -> tuple[list[dict], bytes]:
    if not overlay_path.is_file():
        raise RuntimeBuildError(f"missing overlay manifest: {overlay_path}")
    raw = overlay_path.read_bytes()
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - report any parse failure
        raise RuntimeBuildError(f"invalid TOML in overlay manifest: {exc}") from exc

    if data.get("schema_version") != SCHEMA_VERSION:
        raise RuntimeBuildError(
            f"overlay schema_version must be integer {SCHEMA_VERSION}"
        )
    entries_raw = data.get("entry", [])
    if not isinstance(entries_raw, list):
        raise RuntimeBuildError("overlay entry must be an array of tables ([[entry]])")

    entries: list[dict] = []
    seen_ids: set[str] = set()
    seen_targets: set[str] = set()
    for index, raw_entry in enumerate(entries_raw):
        where = f"overlay entry[{index}]"
        if not isinstance(raw_entry, dict):
            raise RuntimeBuildError(f"{where}: must be a table")
        entry_id = _validate_text(raw_entry.get("id"), "id", where)
        where = f"overlay entry[{entry_id}]"
        if entry_id in seen_ids:
            raise RuntimeBuildError(f"{where}: duplicate id")
        seen_ids.add(entry_id)
        kind = raw_entry.get("kind")
        if not isinstance(kind, str) or kind not in KNOWN_KINDS:
            raise RuntimeBuildError(f"{where}: unknown kind {kind!r}")
        if kind not in SUPPORTED_KINDS:
            raise RuntimeBuildError(
                f"{where}: kind {kind!r} is not implemented in the M0 runtime skeleton"
            )
        target = _validate_target(raw_entry.get("target"), where)
        if target in seen_targets:
            raise RuntimeBuildError(f"{where}: duplicate target {target}")
        seen_targets.add(target)

        entry: dict[str, object] = {"id": entry_id, "kind": kind, "target": target}
        owner = _validate_text(raw_entry.get("owner"), "owner", where)
        entry["owner"] = owner
        description = raw_entry.get("description")
        if description is not None:
            entry["description"] = _validate_text(description, "description", where)

        if kind == "file-replace":
            mode = raw_entry.get("mode")
            if not isinstance(mode, str) or not MODE_RE.fullmatch(mode):
                raise RuntimeBuildError(f"{where}: mode must be a 3-4 digit octal string")
            src = _validate_source(root, raw_entry.get("source"), where)
            content = src.read_bytes()
            mode_int = int(mode, 8)
            if mode_int < 0 or mode_int > 0o7777:
                raise RuntimeBuildError(f"{where}: mode out of range: {mode!r}")
            entry.update(
                {
                    "source": src.relative_to(root.resolve()).as_posix(),
                    "mode": mode,
                    "sha256": _sha256_bytes(content),
                    "size": len(content),
                    "payload_path": f"payload/{target.lstrip('/')}",
                }
            )
            entry["_content"] = content
        elif kind == "symlink":
            link_target = _validate_text(raw_entry.get("link_target"), "link_target", where)
            if link_target.startswith("/"):
                link_target = _validate_target(link_target, f"{where} link_target")
            elif any(part in (".", "..") for part in link_target.split("/")):
                raise RuntimeBuildError(
                    f"{where}: link_target must not contain '.' or '..': {link_target!r}"
                )
            entry["link_target"] = link_target
        entries.append(entry)

    return entries, raw


def _write_payload(out_dir: Path, entries: list[dict]) -> None:
    payload = out_dir / "payload"
    payload.mkdir(parents=True, exist_ok=True)
    for entry in sorted(entries, key=lambda e: str(e["target"])):
        if entry["kind"] != "file-replace":
            continue
        rel = str(entry["payload_path"])[len("payload/") :]
        dest = payload / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(entry["_content"])
        # Payload file permissions are normalized; the real target mode is in
        # manifest.json and is applied by the later install transaction.
        os.chmod(dest, 0o644)


def _manifest(version: str, overlay_sha: str, entries: list[dict]) -> bytes:
    manifest_entries = []
    for entry in entries:
        item = {k: v for k, v in entry.items() if not k.startswith("_")}
        manifest_entries.append(item)
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "version": version,
        "overlay_sha256": overlay_sha,
        "entries": manifest_entries,
    }
    return (json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )


def _tar_bytes(out_dir: Path, manifest_bytes: bytes, entries: list[dict]) -> bytes:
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

        for entry in sorted(entries, key=lambda e: str(e["target"])):
            if entry["kind"] != "file-replace":
                continue
            rel = str(entry["payload_path"])[len("payload/") :]
            add_bytes(f"payload/{rel}", entry["_content"])
        add_bytes("manifest.json", manifest_bytes)
    return buf.getvalue()


def build(root: Path, version: str, output: Path, overlay: Path | None = None) -> dict:
    """Build runtime overlay output; returns the manifest dictionary."""
    root = root.resolve()
    if not VERSION_RE.fullmatch(version):
        raise RuntimeBuildError(f"invalid version string: {version!r}")
    overlay_path = overlay if overlay is not None else root / "runtime" / "overlay.toml"
    entries, overlay_raw = _parse_overlay(root, overlay_path)
    overlay_sha = _sha256_bytes(overlay_raw)
    manifest_bytes = _manifest(version, overlay_sha, entries)
    tar_bytes = _tar_bytes(output, manifest_bytes, entries)

    output = output.resolve()
    if output.exists():
        if not output.is_dir():
            raise RuntimeBuildError(f"output path is not a directory: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp_dir = Path(tempfile.mkdtemp(prefix=f".{output.name}.", dir=str(output.parent)))
    try:
        (tmp_dir / "payload").mkdir()
        _write_payload(tmp_dir, entries)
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


def _default_root() -> Path:
    return Path(__file__).resolve().parent.parent


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)
    build_p = sub.add_parser("build", help="build runtime overlay output")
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
    args = parser.parse_args(argv)
    if args.command != "build":
        parser.error(f"unknown command: {args.command}")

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
    try:
        manifest = build(root, version, output, overlay=overlay)
    except RuntimeBuildError as exc:
        print(f"runtime build: FAIL: {exc}", file=sys.stderr)
        return 1
    print(f"==> runtime {version} -> {output}")
    print(f"manifest sha256: {manifest['manifest_sha256']}")
    print(f"runtime.tar sha256: {manifest['runtime_tar_sha256']}")
    print(f"entries: {len(manifest['entries'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
