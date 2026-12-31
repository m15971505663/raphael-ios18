#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Build and validate kernel CI manifest JSON produced by .github/workflows/kernel.yml.

The manifest is generic over the modules enabled for one boot profile (default
debug) in boards/raphael/modules.toml: each enabled module.json supplies sources
and link_check metadata.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.machinery
import importlib.util
import json
import re
import sys
import tomllib
from pathlib import Path

COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
SYMBOL_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
# T-M1-35: the kernel CI builds the bare-metal SM8150 machine config exposed
# by kernel/patches/xnu-11215.81.4/core/0001 (config/MASTER.arm64.raphael).
EXPECTED_MACHINE_CONFIG = "RAPHAEL"
BUILD_INFO_KEYS = (
    "runner",
    "host_macos",
    "xcode_version",
    "target_macos",
    "kernel_config",
    "arch",
    "machine_config",
)


class ManifestError(RuntimeError):
    """User-facing manifest build failure."""


def _load_module_contract():
    path = Path(__file__).resolve().parent / "module_contract.py"
    if not path.is_file():
        return None
    loader = importlib.machinery.SourceFileLoader("raphael_module_contract_manifest", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    if spec is None:
        return None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    loader.exec_module(module)
    return module


MODULE_CONTRACT = _load_module_contract()


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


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


def _positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _load_xnu_pin(root: Path) -> dict:
    pin_path = root / "pins" / "xnu.toml"
    if not pin_path.is_file():
        raise ManifestError("missing pins/xnu.toml")
    try:
        pin = tomllib.loads(pin_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ManifestError(f"invalid TOML pins/xnu.toml: {exc}") from exc
    xnu = pin.get("xnu")
    dxb = pin.get("darwin-xnu-build")
    if not isinstance(xnu, dict) or not isinstance(dxb, dict):
        raise ManifestError("pins/xnu.toml missing [xnu] or [darwin-xnu-build]")
    for key in ("version", "tag", "commit"):
        if not isinstance(xnu.get(key), str) or not xnu.get(key).strip():
            raise ManifestError(f"pins/xnu.toml: missing xnu.{key}")
    if not isinstance(dxb.get("commit"), str) or not COMMIT_RE.fullmatch(dxb["commit"]):
        raise ManifestError("pins/xnu.toml: invalid darwin-xnu-build.commit")
    if not COMMIT_RE.fullmatch(xnu["commit"]):
        raise ManifestError("pins/xnu.toml: invalid xnu.commit")
    return pin


def _patch_series(root: Path, version: str) -> tuple[list[str], str]:
    patches_dir = root / "kernel" / "patches" / version
    series_path = patches_dir / "series"
    if not series_path.is_file():
        raise ManifestError(f"missing patch series: {series_path.relative_to(root)}")
    series = [
        line.strip()
        for line in series_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    patch_hash = hashlib.sha256()
    patch_hash.update(series_path.read_bytes())
    for rel in series:
        if rel.startswith("/") or ".." in rel.split("/") or "\\" in rel:
            raise ManifestError(f"invalid patch path in series: {rel!r}")
        patch_path = patches_dir / rel
        license_path = patches_dir / (rel + ".license")
        if not patch_path.is_file():
            raise ManifestError(f"missing patch listed in series: {rel}")
        if not license_path.is_file():
            raise ManifestError(f"missing patch license: {rel}.license")
        patch_hash.update(patch_path.read_bytes())
        patch_hash.update(license_path.read_bytes())
    return series, patch_hash.hexdigest()


def _validate_modules_structure(data: dict, errors: list[str]) -> None:
    modules = data.get("modules")
    if not isinstance(modules, list) or not modules:
        errors.append("modules must be a non-empty list")
        return
    seen_names: set[str] = set()
    seen_paths: set[str] = set()
    for index, module in enumerate(modules):
        where = f"modules[{index}]"
        if not isinstance(module, dict):
            errors.append(f"{where}: must be an object")
            continue
        name = _str(module, "name", where, errors)
        path = _str(module, "path", where, errors)
        _str(module, "subsystem", where, errors)
        if path is not None:
            if path.startswith("/") or "\\" in path or any(
                part in ("", ".", "..") for part in path.split("/")
            ):
                errors.append(f"{where}: invalid module path {path!r}")
            elif path in seen_paths:
                errors.append(f"{where}: duplicate module path {path!r}")
            else:
                seen_paths.add(path)
        if name is not None:
            if name in seen_names:
                errors.append(f"{where}: duplicate module name {name!r}")
            else:
                seen_names.add(name)
        _sha(module, "module_json_sha256", where, errors)

        sources = module.get("sources")
        if not isinstance(sources, list) or not sources:
            errors.append(f"{where}.sources must be a non-empty list")
        else:
            seen_files: set[str] = set()
            for source_index, source in enumerate(sources):
                source_where = f"{where}.sources[{source_index}]"
                if not isinstance(source, dict):
                    errors.append(f"{source_where}: must be an object")
                    continue
                file_rel = _str(source, "file", source_where, errors)
                if file_rel is not None:
                    expected_prefix = f"drivers/{path}/" if isinstance(path, str) else None
                    if (
                        file_rel.startswith("/")
                        or "\\" in file_rel
                        or any(part in ("", ".", "..") for part in file_rel.split("/"))
                    ):
                        errors.append(f"{source_where}: invalid source path {file_rel!r}")
                    elif expected_prefix and not file_rel.startswith(expected_prefix):
                        errors.append(
                            f"{source_where}: source {file_rel!r} must stay inside "
                            f"the module directory ({expected_prefix})"
                        )
                    elif file_rel in seen_files:
                        errors.append(f"{source_where}: duplicate source {file_rel!r}")
                    else:
                        seen_files.add(file_rel)
                _sha(source, "sha256", source_where, errors)
                object_rel = _str(source, "object", source_where, errors)
                if object_rel is not None and (
                    "\\" in object_rel
                    or "//" in object_rel
                    or object_rel.endswith("/")
                    or any(part in (".", "..") for part in object_rel.split("/"))
                ):
                    errors.append(f"{source_where}: invalid object path {object_rel!r}")
                _sha(source, "object_sha256", source_where, errors)
                if not _positive_int(source.get("object_size")):
                    errors.append(f"{source_where}.object_size must be a positive integer")

        link_check = module.get("link_check")
        if not isinstance(link_check, dict):
            errors.append(f"{where}.link_check must be an object")
        else:
            symbol = _str(link_check, "symbol", f"{where}.link_check", errors)
            if symbol is not None and not SYMBOL_RE.fullmatch(symbol):
                errors.append(
                    f"{where}.link_check: symbol is not a valid identifier: {symbol!r}"
                )
            _str(link_check, "marker", f"{where}.link_check", errors)
            if link_check.get("marker_found") is not True:
                errors.append(f"{where}.link_check.marker_found must be true")


def _validate_against_root(
    data: dict, root: Path, errors: list[str], profile: str = "debug"
) -> None:
    if MODULE_CONTRACT is None:
        errors.append("missing kernel/module_contract.py")
        return
    contract_errors = MODULE_CONTRACT.validate_modules(root)
    if contract_errors:
        for err in contract_errors:
            errors.append(f"root: {err}")
        return
    try:
        pin = _load_xnu_pin(root)
    except ManifestError as exc:
        errors.append(f"root: {exc}")
        pin = None
    if pin is not None:
        build = data.get("build") if isinstance(data.get("build"), dict) else {}
        if build.get("machine_config") != EXPECTED_MACHINE_CONFIG:
            errors.append(
                "build.machine_config must be "
                f"{EXPECTED_MACHINE_CONFIG!r}, got {build.get('machine_config')!r}"
            )
        xnu = data.get("xnu") if isinstance(data.get("xnu"), dict) else {}
        if xnu.get("version") != pin["xnu"]["version"]:
            errors.append("xnu.version does not match pins/xnu.toml")
        if xnu.get("tag") != pin["xnu"]["tag"]:
            errors.append("xnu.tag does not match pins/xnu.toml")
        if xnu.get("commit") != pin["xnu"]["commit"]:
            errors.append("xnu.commit does not match pins/xnu.toml")
        dxb = data.get("darwin_xnu_build") if isinstance(data.get("darwin_xnu_build"), dict) else {}
        if dxb.get("commit") != pin["darwin-xnu-build"]["commit"]:
            errors.append("darwin_xnu_build.commit does not match pins/xnu.toml")
        try:
            series, patch_hash = _patch_series(root, pin["xnu"]["version"])
        except ManifestError as exc:
            errors.append(f"root: {exc}")
        else:
            patches = data.get("patch_series") if isinstance(data.get("patch_series"), dict) else {}
            if patches.get("patches") != series:
                errors.append("patch_series.patches does not match kernel/patches series")
            if patches.get("patch_tree_sha256") != patch_hash:
                errors.append("patch_series.patch_tree_sha256 does not match repository patches")

    try:
        expected = MODULE_CONTRACT.enabled_module_specs(root, profile=profile)
    except Exception as exc:  # noqa: BLE001
        errors.append(f"root: {exc}")
        return
    modules = data.get("modules")
    if not isinstance(modules, list):
        return
    manifest_paths = [
        module.get("path") for module in modules if isinstance(module, dict)
    ]
    expected_paths = [info.path for info in expected]
    if manifest_paths != expected_paths:
        errors.append(
            "modules list does not match enabled modules from boards/raphael/modules.toml: "
            f"manifest={manifest_paths!r} expected={expected_paths!r}"
        )
    by_path = {
        module.get("path"): module for module in modules if isinstance(module, dict)
    }
    for info in expected:
        entry = by_path.get(info.path)
        if not isinstance(entry, dict):
            continue
        where = f"modules[{info.path}]"
        if entry.get("name") != info.data.get("name"):
            errors.append(f"{where}: name does not match module.json")
        if entry.get("subsystem") != info.data.get("subsystem"):
            errors.append(f"{where}: subsystem does not match module.json")
        if entry.get("module_json_sha256") != _sha256_file(info.module_json):
            errors.append(f"{where}: module_json_sha256 does not match module.json")
        lc = entry.get("link_check") if isinstance(entry.get("link_check"), dict) else {}
        wanted_lc = info.data.get("link_check", {})
        if lc.get("symbol") != wanted_lc.get("symbol"):
            errors.append(f"{where}.link_check: symbol does not match module.json")
        if lc.get("marker") != wanted_lc.get("marker"):
            errors.append(f"{where}.link_check: marker does not match module.json")
        entry_sources = entry.get("sources")
        if not isinstance(entry_sources, list):
            continue
        expected_files = [
            f"drivers/{info.path}/{source_rel}" for source_rel in info.data.get("sources", [])
        ]
        manifest_files = [
            src.get("file") for src in entry_sources if isinstance(src, dict)
        ]
        if manifest_files != expected_files:
            errors.append(f"{where}.sources: file list does not match module.json")
            continue
        for src in entry_sources:
            if not isinstance(src, dict):
                continue
            file_rel = src.get("file")
            if not isinstance(file_rel, str):
                continue
            actual = root / file_rel
            if not actual.is_file():
                errors.append(f"{where}.sources: missing source file {file_rel}")
            elif src.get("sha256") != _sha256_file(actual):
                errors.append(f"{where}.sources[{file_rel}]: sha256 does not match source")


def validate_manifest(
    data: object, root: Path | None = None, profile: str = "debug"
) -> list[str]:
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
        _str(xnu, "tag", "xnu", errors)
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
        for key in BUILD_INFO_KEYS:
            _str(build, key, "build", errors)

    kernel = data.get("kernel")
    if not isinstance(kernel, dict):
        errors.append("missing table kernel")
    else:
        _str(kernel, "file", "kernel", errors)
        _sha(kernel, "sha256", "kernel", errors)
        if not _positive_int(kernel.get("size")):
            errors.append("kernel.size must be a positive integer")

    _validate_modules_structure(data, errors)

    tests = data.get("tests")
    if not isinstance(tests, dict):
        errors.append("missing table tests")
    else:
        for key in ("modules_built", "modules_linked"):
            if tests.get(key) is not True:
                errors.append(f"tests.{key} must be true")

    if root is not None:
        _validate_against_root(data, Path(root), errors, profile=profile)
    return errors


def _resolve(root: Path, value: Path) -> Path:
    return value if value.is_absolute() else root / value


def build_manifest(
    root: Path,
    kernel_path: Path,
    objects_dir: Path,
    git_commit: str,
    build_info: dict,
    output: Path | None = None,
    profile: str = "debug",
) -> dict:
    """Collect built module objects and kernel into a validated manifest."""
    if MODULE_CONTRACT is None:
        raise ManifestError("missing kernel/module_contract.py")
    root = root.resolve()
    if not isinstance(git_commit, str) or not COMMIT_RE.fullmatch(git_commit):
        raise ManifestError("git commit must be a 40-char lowercase hex hash")
    for key in BUILD_INFO_KEYS:
        if not isinstance(build_info.get(key), str) or not build_info.get(key, "").strip():
            raise ManifestError(f"build info missing non-empty {key!r}")
    if build_info["machine_config"] != EXPECTED_MACHINE_CONFIG:
        raise ManifestError(
            "build info machine_config must be "
            f"{EXPECTED_MACHINE_CONFIG!r}, got {build_info['machine_config']!r}"
        )

    pin = _load_xnu_pin(root)
    series, patch_hash = _patch_series(root, pin["xnu"]["version"])
    contract_errors = MODULE_CONTRACT.validate_modules(root)
    if contract_errors:
        raise ManifestError(
            "module validation failed:\n" + "\n".join(f"  {e}" for e in contract_errors)
        )
    try:
        modules = MODULE_CONTRACT.enabled_module_specs(root, profile=profile)
    except MODULE_CONTRACT.ModuleContractError as exc:
        raise ManifestError(str(exc)) from exc

    kernel_file = _resolve(root, kernel_path).resolve()
    if not kernel_file.is_file():
        raise ManifestError(f"missing kernel image: {kernel_file}")
    kernel_bytes = kernel_file.read_bytes()
    if not kernel_bytes:
        raise ManifestError(f"kernel image is empty: {kernel_file}")

    resolved_objects = _resolve(root, objects_dir).resolve()
    manifest_modules: list[dict] = []
    for info in modules:
        symbol = info.data["link_check"]["symbol"]
        marker = info.data["link_check"]["marker"]
        sources_entries: list[dict] = []
        symbol_found = False
        for source_rel in info.data["sources"]:
            source_path = info.directory / source_rel
            obj_path = resolved_objects / MODULE_CONTRACT.object_rel_path(
                info.path, source_rel
            )
            if not obj_path.is_file():
                raise ManifestError(
                    "missing module object for "
                    f"{info.path}: {MODULE_CONTRACT.object_manifest_path(root, obj_path)}"
                )
            obj_bytes = obj_path.read_bytes()
            if symbol.encode() in obj_bytes or ("_" + symbol).encode() in obj_bytes:
                symbol_found = True
            sources_entries.append(
                {
                    "file": f"drivers/{info.path}/{source_rel}",
                    "sha256": _sha256_file(source_path),
                    "object": MODULE_CONTRACT.object_manifest_path(root, obj_path),
                    "object_sha256": _sha256_bytes(obj_bytes),
                    "object_size": len(obj_bytes),
                }
            )
        if not symbol_found:
            raise ManifestError(
                f"module {info.path}: link_check symbol {symbol!r} not found in objects"
            )
        marker_found = marker.encode() in kernel_bytes
        if not marker_found:
            raise ManifestError(
                f"module {info.path}: link_check marker {marker!r} not found in kernel image"
            )
        manifest_modules.append(
            {
                "name": info.data["name"],
                "path": info.path,
                "subsystem": info.data["subsystem"],
                "module_json_sha256": _sha256_file(info.module_json),
                "sources": sources_entries,
                "link_check": {
                    "symbol": symbol,
                    "marker": marker,
                    "marker_found": True,
                },
            }
        )

    manifest = {
        "schema_version": 1,
        "git_commit": git_commit,
        "xnu": {
            "version": pin["xnu"]["version"],
            "tag": pin["xnu"]["tag"],
            "commit": pin["xnu"]["commit"],
        },
        "darwin_xnu_build": {"commit": pin["darwin-xnu-build"]["commit"]},
        "patch_series": {
            "patches": series,
            "patch_tree_sha256": patch_hash,
        },
        "build": {key: build_info[key] for key in BUILD_INFO_KEYS},
        "kernel": {
            "file": "kernel.macho",
            "size": len(kernel_bytes),
            "sha256": _sha256_bytes(kernel_bytes),
        },
        "modules": manifest_modules,
        "tests": {
            "modules_built": True,
            "modules_linked": True,
        },
    }
    errors = validate_manifest(manifest, root=root, profile=profile)
    if errors:
        raise ManifestError("generated manifest failed validation:\n" + "\n".join(f"  {e}" for e in errors))
    if output is not None:
        out_path = _resolve(root, output)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    return manifest


def load_and_validate(
    path: Path, root: Path | None = None, profile: str = "debug"
) -> list[str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return [f"invalid JSON {path}: {exc}"]
    return validate_manifest(data, root=root, profile=profile)


def main(argv: list[str] | None = None) -> int:
    default_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    val = sub.add_parser("validate", help="validate a kernel-manifest.json file")
    val.add_argument("manifest", type=Path)
    val.add_argument("--root", default=str(default_root))
    val.add_argument(
        "--profile",
        choices=("daily", "debug", "recovery"),
        default="debug",
        help="boot profile module list to validate against (default: debug)",
    )

    build = sub.add_parser("build", help="generate kernel-manifest.json from built objects")
    build.add_argument("--root", default=str(default_root))
    build.add_argument(
        "--profile",
        choices=("daily", "debug", "recovery"),
        default="debug",
        help="boot profile module list to record (default: debug)",
    )
    build.add_argument("--kernel", type=Path, required=True)
    build.add_argument("--objects-dir", type=Path, required=True)
    build.add_argument("--output", type=Path, required=True)
    build.add_argument("--git-commit", required=True)
    for key in BUILD_INFO_KEYS:
        build.add_argument(f"--{key.replace('_', '-')}", dest=key, required=True)

    args = parser.parse_args(argv)
    if args.command == "validate":
        errors = load_and_validate(
            args.manifest, root=Path(args.root), profile=args.profile
        )
        if errors:
            for err in errors:
                print(f"FAIL: {err}", file=sys.stderr)
            print(f"kernel-manifest: {len(errors)} error(s)", file=sys.stderr)
            return 1
        print(f"kernel-manifest: OK ({args.manifest})")
        return 0
    if args.command == "build":
        build_info = {key: getattr(args, key) for key in BUILD_INFO_KEYS}
        try:
            manifest = build_manifest(
                Path(args.root),
                args.kernel,
                args.objects_dir,
                args.git_commit,
                build_info,
                output=args.output,
                profile=args.profile,
            )
        except ManifestError as exc:
            print(f"kernel-manifest: FAIL: {exc}", file=sys.stderr)
            return 1
        print(
            f"kernel-manifest: wrote {args.output} "
            f"({len(manifest['modules'])} module(s), kernel sha256 {manifest['kernel']['sha256']})"
        )
        return 0
    parser.error(f"unknown command: {args.command}")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
