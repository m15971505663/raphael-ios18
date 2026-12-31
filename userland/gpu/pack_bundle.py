#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Deterministic Metal plugin .bundle assembler and verifier.

Builds a runtime-ready `<name>.bundle` directory containing only `Info.plist`
and the declared executable, plus an external manifest next to the bundle
(`<name>.bundle.manifest.json`).  Pure Python stdlib: no Apple tools, no
code signing, no external compiler, no timestamps and no absolute paths.

Contract facts come from docs/gpu-metal-ios18-spi-forensics.md and
tests/gpu_ios18_spi_contract.json (T-M3-PRE-02).  `MetalPluginName` and
`MetalPluginClassName` are IOKit service registry property keys, never
Info.plist keys, and are rejected in both build and verify.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import plistlib
import re
import shutil
import stat
import sys
import tempfile
from pathlib import Path

MANIFEST_SCHEMA = "raphael-ios18-gpu-bundle-manifest-v1"

BUNDLE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
OBJC_CLASS_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
EXECUTABLE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
BUNDLE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]*$")

FORBIDDEN_PLIST_KEYS = ("MetalPluginName", "MetalPluginClassName")
REQUIRED_PLIST_STR_KEYS = (
    "CFBundleName",
    "CFBundleIdentifier",
    "CFBundleExecutable",
    "CFBundlePackageType",
    "CFBundleVersion",
    "CFBundleShortVersionString",
)
INFO_PLIST_NAME = "Info.plist"


class BundleError(RuntimeError):
    """Raised for any contract violation; CLI maps it to FAIL and rc=1."""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _validate_bundle_name(name: str) -> None:
    if not name:
        raise BundleError("bundle-name must not be empty")
    if ".." in name or "/" in name or "\\" in name:
        raise BundleError(f"bundle-name contains forbidden path syntax: {name!r}")
    if not BUNDLE_NAME_RE.fullmatch(name):
        raise BundleError(
            "bundle-name must match ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$: "
            f"{name!r}"
        )


def _validate_class_name(class_name: str, what: str = "principal-class") -> None:
    if not OBJC_CLASS_RE.fullmatch(class_name):
        raise BundleError(
            f"{what} must match ^[A-Za-z_][A-Za-z0-9_]*$: {class_name!r}"
        )


def _validate_executable_name(name: str) -> None:
    if name == INFO_PLIST_NAME:
        raise BundleError("executable file name must not be Info.plist")
    if not EXECUTABLE_NAME_RE.fullmatch(name):
        raise BundleError(
            "executable file name must match ^[A-Za-z0-9][A-Za-z0-9._-]*$ "
            f"(rename the input file explicitly): {name!r}"
        )


def _validate_bundle_id(bundle_id: str) -> None:
    if not BUNDLE_ID_RE.fullmatch(bundle_id):
        raise BundleError(f"bundle-id is invalid: {bundle_id!r}")


def _validate_version(version: str) -> None:
    if not VERSION_RE.fullmatch(version):
        raise BundleError(f"version is invalid: {version!r}")


def _is_regular_file(path: Path) -> bool:
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode)


def _read_regular_file(path: Path, what: str) -> bytes:
    if path.is_symlink():
        raise BundleError(f"{what} must not be a symlink: {path.name}")
    if not _is_regular_file(path):
        raise BundleError(f"{what} is missing or not a regular file: {path.name}")
    try:
        return path.read_bytes()
    except OSError as exc:
        raise BundleError(f"cannot read {what}: {exc}") from exc


def build_bundle(
    *,
    bundle_name: str,
    executable: str,
    output_dir: str,
    principal_class: str | None = None,
    bundle_id: str | None = None,
    version: str | None = None,
) -> tuple[Path, Path]:
    _validate_bundle_name(bundle_name)
    exec_src = Path(executable)
    if not _is_regular_file(exec_src):
        raise BundleError(f"executable input is missing or not a regular file: {executable}")
    exec_name = exec_src.name
    _validate_executable_name(exec_name)
    if principal_class is not None:
        _validate_class_name(principal_class)
    effective_bundle_id = bundle_id if bundle_id is not None else f"org.raphael.gpu.{bundle_name.lower()}"
    _validate_bundle_id(effective_bundle_id)
    effective_version = version if version is not None else "1.0"
    _validate_version(effective_version)

    exec_bytes = _read_regular_file(exec_src, "executable input")
    if not exec_bytes:
        raise BundleError("executable input is empty")

    out_dir = Path(output_dir)
    bundle_dir = out_dir / f"{bundle_name}.bundle"
    manifest_path = out_dir / f"{bundle_name}.bundle.manifest.json"
    if bundle_dir.exists() or bundle_dir.is_symlink():
        raise BundleError(f"target bundle already exists: {bundle_dir.name}")
    if manifest_path.exists() or manifest_path.is_symlink():
        raise BundleError(f"target manifest already exists: {manifest_path.name}")

    info: dict[str, object] = {
        "CFBundleName": bundle_name,
        "CFBundleIdentifier": effective_bundle_id,
        "CFBundleExecutable": exec_name,
        "CFBundlePackageType": "BNDL",
        "CFBundleVersion": effective_version,
        "CFBundleShortVersionString": effective_version,
    }
    if principal_class is not None:
        info["NSPrincipalClass"] = principal_class
    for forbidden in FORBIDDEN_PLIST_KEYS:
        if forbidden in info:
            raise BundleError(f"internal error: forbidden Info.plist key {forbidden}")

    plist_bytes = plistlib.dumps(info, fmt=plistlib.FMT_XML, sort_keys=True)
    info_sha = _sha256(plist_bytes)
    files = sorted(
        [
            {"path": INFO_PLIST_NAME, "size": len(plist_bytes), "sha256": info_sha},
            {"path": exec_name, "size": len(exec_bytes), "sha256": _sha256(exec_bytes)},
        ],
        key=lambda item: item["path"],
    )
    manifest = {
        "schema": MANIFEST_SCHEMA,
        "bundle_name": bundle_name,
        "info_plist_sha256": info_sha,
        "files": files,
    }
    manifest_bytes = (json.dumps(manifest, indent=2, sort_keys=True) + "\n").encode("utf-8")

    out_dir.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".pack-bundle-", dir=str(out_dir)))
    created_bundle = False
    created_manifest = False
    try:
        staged_bundle = staging / f"{bundle_name}.bundle"
        staged_bundle.mkdir()
        info_path = staged_bundle / INFO_PLIST_NAME
        info_path.write_bytes(plist_bytes)
        os.chmod(info_path, 0o644)
        staged_exec = staged_bundle / exec_name
        staged_exec.write_bytes(exec_bytes)
        os.chmod(staged_exec, 0o755)

        staged_manifest = staging / manifest_path.name
        staged_manifest.write_bytes(manifest_bytes)

        os.replace(staged_bundle, bundle_dir)
        created_bundle = True
        os.replace(staged_manifest, manifest_path)
        created_manifest = True
    except Exception:
        if created_bundle and bundle_dir.exists():
            shutil.rmtree(bundle_dir, ignore_errors=True)
        if created_manifest and manifest_path.exists():
            manifest_path.unlink(missing_ok=True)
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    return bundle_dir, manifest_path


def _require_plist_string(info: dict[str, object], key: str) -> str:
    value = info.get(key)
    if not isinstance(value, str) or not value:
        raise BundleError(f"Info.plist key {key} must be a non-empty string")
    return value


def verify_bundle(
    *,
    bundle: str,
    manifest: str | None = None,
    no_manifest: bool = False,
) -> tuple[str, int]:
    bundle_path = Path(bundle)
    if not bundle_path.name.endswith(".bundle"):
        raise BundleError(f"bundle directory name must end with .bundle: {bundle_path.name!r}")
    if bundle_path.is_symlink():
        raise BundleError("bundle directory must not be a symlink")
    if not bundle_path.is_dir():
        raise BundleError(f"bundle directory does not exist: {bundle_path.name}")

    bundle_name = bundle_path.name[: -len(".bundle")]
    _validate_bundle_name(bundle_name)

    info_path = bundle_path / INFO_PLIST_NAME
    if info_path.is_symlink():
        raise BundleError("Info.plist must not be a symlink")
    info_bytes = _read_regular_file(info_path, "Info.plist")
    try:
        info = plistlib.loads(info_bytes)
    except Exception as exc:
        raise BundleError(f"Info.plist is not valid plist XML: {exc}") from exc
    if not isinstance(info, dict):
        raise BundleError("Info.plist root must be a dict")

    for forbidden in FORBIDDEN_PLIST_KEYS:
        if forbidden in info:
            raise BundleError(
                f"Info.plist must not contain {forbidden}; it is an IOKit service "
                "registry property key, not an Info.plist key"
            )

    for key in REQUIRED_PLIST_STR_KEYS:
        _require_plist_string(info, key)

    if info["CFBundlePackageType"] != "BNDL":
        raise BundleError(
            f"CFBundlePackageType must be BNDL, got {info['CFBundlePackageType']!r}"
        )
    if info["CFBundleName"] != bundle_name:
        raise BundleError(
            f"CFBundleName {info['CFBundleName']!r} does not match bundle name {bundle_name!r}"
        )
    bundle_id = _require_plist_string(info, "CFBundleIdentifier")
    _validate_bundle_id(bundle_id)
    _validate_version(_require_plist_string(info, "CFBundleVersion"))
    _validate_version(_require_plist_string(info, "CFBundleShortVersionString"))

    exec_name = _require_plist_string(info, "CFBundleExecutable")
    _validate_executable_name(exec_name)

    if "NSPrincipalClass" in info:
        principal = info["NSPrincipalClass"]
        if not isinstance(principal, str):
            raise BundleError("NSPrincipalClass must be a string")
        _validate_class_name(principal, "NSPrincipalClass")

    expected_names = {INFO_PLIST_NAME, exec_name}
    actual_names: set[str] = set()
    for entry in sorted(bundle_path.iterdir(), key=lambda p: p.name):
        if entry.name in actual_names:
            raise BundleError(f"duplicate directory entry: {entry.name}")
        actual_names.add(entry.name)
        if entry.is_symlink():
            raise BundleError(f"bundle must not contain symlinks: {entry.name}")
        if entry.is_dir():
            raise BundleError(f"bundle must not contain subdirectories: {entry.name}")
        if not _is_regular_file(entry):
            raise BundleError(f"bundle contains a non-regular file: {entry.name}")
    if actual_names != expected_names:
        missing = sorted(expected_names - actual_names)
        extra = sorted(actual_names - expected_names)
        raise BundleError(
            f"bundle contents mismatch (missing={missing}, extra={extra})"
        )

    exec_path = bundle_path / exec_name
    exec_bytes = _read_regular_file(exec_path, "CFBundleExecutable")
    if not exec_bytes:
        raise BundleError("CFBundleExecutable file is empty")

    if not no_manifest:
        manifest_path = Path(manifest) if manifest is not None else bundle_path.parent / f"{bundle_path.name}.manifest.json"
        if manifest_path.is_symlink() or not _is_regular_file(manifest_path):
            raise BundleError(f"manifest is missing or not a regular file: {manifest_path.name}")
        try:
            manifest_data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise BundleError(f"manifest is not valid JSON: {exc}") from exc
        if not isinstance(manifest_data, dict):
            raise BundleError("manifest root must be an object")
        if manifest_data.get("schema") != MANIFEST_SCHEMA:
            raise BundleError(
                f"manifest schema must be {MANIFEST_SCHEMA!r}, got {manifest_data.get('schema')!r}"
            )
        if manifest_data.get("bundle_name") != bundle_name:
            raise BundleError(
                f"manifest bundle_name {manifest_data.get('bundle_name')!r} does not match {bundle_name!r}"
            )
        if manifest_data.get("info_plist_sha256") != _sha256(info_bytes):
            raise BundleError("manifest info_plist_sha256 does not match Info.plist")
        files = manifest_data.get("files")
        if not isinstance(files, list):
            raise BundleError("manifest files must be a list")
        actual = {
            INFO_PLIST_NAME: info_bytes,
            exec_name: exec_bytes,
        }
        seen: set[str] = set()
        for index, entry in enumerate(files):
            if not isinstance(entry, dict):
                raise BundleError(f"manifest files[{index}] must be an object")
            rel = entry.get("path")
            size = entry.get("size")
            digest = entry.get("sha256")
            if not isinstance(rel, str) or not rel:
                raise BundleError(f"manifest files[{index}].path must be a non-empty string")
            if rel not in actual:
                raise BundleError(f"manifest declares unexpected path: {rel!r}")
            if rel in seen:
                raise BundleError(f"manifest declares duplicate path: {rel!r}")
            seen.add(rel)
            if type(size) is not int or size < 0:
                raise BundleError(f"manifest files[{index}].size must be a non-negative int")
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise BundleError(f"manifest files[{index}].sha256 must be 64 lowercase hex chars")
            data = actual[rel]
            if size != len(data):
                raise BundleError(
                    f"manifest size mismatch for {rel}: expected {size}, got {len(data)}"
                )
            if digest != _sha256(data):
                raise BundleError(f"manifest sha256 mismatch for {rel}")
        missing = sorted(set(actual) - seen)
        if missing:
            raise BundleError(f"manifest is missing declared files: {missing}")

    return bundle_name, len(exec_bytes)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Deterministic Metal .bundle pack/verify tool (stdlib only)"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    build = sub.add_parser("build", help="build a deterministic .bundle + external manifest")
    build.add_argument("--bundle-name", required=True, help="bundle name (and future MetalPluginName value)")
    build.add_argument("--executable", required=True, help="input executable path to copy")
    build.add_argument("--output-dir", required=True, help="directory receiving <name>.bundle and manifest")
    build.add_argument("--principal-class", default=None, help="optional NSPrincipalClass ObjC class name")
    build.add_argument("--bundle-id", default=None, help="optional CFBundleIdentifier override")
    build.add_argument("--version", default=None, help="optional CFBundleVersion/ShortVersionString (default 1.0)")

    verify = sub.add_parser("verify", help="verify bundle structure and manifest hashes")
    verify.add_argument("--bundle", required=True, help="path to <name>.bundle directory")
    manifest_group = verify.add_mutually_exclusive_group()
    manifest_group.add_argument("--manifest", default=None, help="explicit manifest path to verify")
    manifest_group.add_argument(
        "--no-manifest",
        action="store_true",
        help="skip manifest verification and check bundle structure only",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        if args.command == "build":
            bundle_dir, manifest_path = build_bundle(
                bundle_name=args.bundle_name,
                executable=args.executable,
                output_dir=args.output_dir,
                principal_class=args.principal_class,
                bundle_id=args.bundle_id,
                version=args.version,
            )
            print(f"OK: built {bundle_dir.name} and {manifest_path.name}")
            return 0
        if args.command == "verify":
            bundle_name, exec_size = verify_bundle(
                bundle=args.bundle,
                manifest=args.manifest,
                no_manifest=args.no_manifest,
            )
            mode = "structure-only" if args.no_manifest else "structure+manifest"
            print(f"OK: verified {bundle_name}.bundle ({exec_size} byte executable, {mode})")
            return 0
    except BundleError as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    raise AssertionError(f"unhandled command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
