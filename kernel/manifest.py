#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Validate kernel CI manifest JSON produced by .github/workflows/kernel.yml."""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def _str(data: dict, key: str, where: str, errors: list[str]) -> str | None:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{where}: missing or empty {key}")
        return None
    return value


def _sha(data: dict, key: str, where: str, errors: list[str]) -> str | None:
    value = _str(data, key, where, errors)
    if value is not None and not SHA256_RE.fullmatch(value):
        errors.append(f"{where}: {key} must be a 64-char lowercase sha256")
    return value


def _commit(data: dict, key: str, where: str, errors: list[str]) -> str | None:
    value = _str(data, key, where, errors)
    if value is not None and not COMMIT_RE.fullmatch(value):
        errors.append(f"{where}: {key} must be a 40-char lowercase git commit")
    return value


def validate_manifest(data: object) -> list[str]:
    """Return validation errors for a kernel CI manifest object."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["manifest must be a JSON object"]
    if data.get("schema_version") != 1:
        errors.append("schema_version must be integer 1")
    _commit(data, "git_commit", "manifest", errors)

    xnu = data.get("xnu")
    if not isinstance(xnu, dict):
        errors.append("missing table xnu")
    else:
        _str(xnu, "version", "xnu", errors)
        _commit(xnu, "commit", "xnu", errors)

    dxb = data.get("darwin_xnu_build")
    if not isinstance(dxb, dict):
        errors.append("missing table darwin_xnu_build")
    else:
        _commit(dxb, "commit", "darwin_xnu_build", errors)

    patches = data.get("patch_series")
    if not isinstance(patches, dict):
        errors.append("missing table patch_series")
    else:
        entries = patches.get("patches")
        if not isinstance(entries, list) or not all(
            isinstance(e, str) and e.endswith(".patch") for e in entries
        ):
            errors.append("patch_series.patches must be a list of .patch paths")
        _sha(patches, "patch_tree_sha256", "patch_series", errors)

    build = data.get("build")
    if not isinstance(build, dict):
        errors.append("missing table build")
    else:
        for key in (
            "runner",
            "host_macos",
            "xcode_version",
            "target_macos",
            "kernel_config",
            "arch",
            "machine_config",
        ):
            _str(build, key, "build", errors)

    kernel = data.get("kernel")
    if not isinstance(kernel, dict):
        errors.append("missing table kernel")
    else:
        _str(kernel, "file", "kernel", errors)
        _sha(kernel, "sha256", "kernel", errors)
        size = kernel.get("size")
        if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
            errors.append("kernel.size must be a positive integer")

    modules = data.get("modules")
    if not isinstance(modules, list) or not modules:
        errors.append("modules must be a non-empty list")
    else:
        for index, module in enumerate(modules):
            where = f"modules[{index}]"
            if not isinstance(module, dict):
                errors.append(f"{where}: must be an object")
                continue
            for key in ("name", "subsystem", "source", "marker"):
                _str(module, key, where, errors)
            for key in ("module_json_sha256", "source_sha256", "object_sha256"):
                _sha(module, key, where, errors)
            size = module.get("object_size")
            if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
                errors.append(f"{where}.object_size must be a positive integer")

    tests = data.get("tests")
    if not isinstance(tests, dict):
        errors.append("missing table tests")
    else:
        if tests.get("hello_module_linked") is not True:
            errors.append("tests.hello_module_linked must be true")
    return errors


def load_and_validate(path: Path) -> list[str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return [f"invalid JSON {path}: {exc}"]
    return validate_manifest(data)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    val = sub.add_parser("validate", help="validate a kernel-manifest.json file")
    val.add_argument("manifest", type=Path)
    args = parser.parse_args(argv)
    if args.command != "validate":
        parser.error(f"unknown command: {args.command}")
    errors = load_and_validate(args.manifest)
    if errors:
        for err in errors:
            print(f"FAIL: {err}", file=sys.stderr)
        print(f"kernel-manifest: {len(errors)} error(s)", file=sys.stderr)
        return 1
    print(f"kernel-manifest: OK ({args.manifest})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
