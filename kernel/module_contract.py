#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""External driver module contract (module.json v1) discovery and validation.

This module is intentionally dependency-free (Python standard library only) so
that tools/check, tools/build, kernel/manifest.py and kernel/ci_modules.py share
one parser and one set of validation rules.
"""
from __future__ import annotations

import json
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

MODULE_SCHEMA_VERSION = 1
MODULE_REQUIRED_FIELDS = (
    "schema_version",
    "name",
    "subsystem",
    "description",
    "sources",
    "include_dirs",
    "depends",
    "exports",
    "tests",
    "link_check",
)
MODULE_ALLOWED_FIELDS = frozenset(MODULE_REQUIRED_FIELDS)
TEST_ALLOWED_FIELDS = frozenset(("name", "sources"))
LINK_CHECK_ALLOWED_FIELDS = frozenset(("symbol", "marker"))

MODULE_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
SUBSYSTEM_NAME_RE = re.compile(r"^[a-z][a-z0-9-]*$")
SYMBOL_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
INCLUDE_RE = re.compile(r'^\s*#\s*include\s*([<"])([^>"]+)[>"]', re.MULTILINE)

SOURCE_SUFFIXES = (".c", ".cc", ".cpp", ".cxx")
HEADER_SUFFIXES = (".h", ".hpp")
CXX_SUFFIXES = (".cc", ".cpp", ".cxx")

DRIVERS_REL = "drivers"
MODULES_CONFIG_REL = "boards/raphael/modules.toml"
SUBSYSTEMS_DIR = "kernel/subsystems"
PROFILE_NAMES = ("daily", "debug", "recovery")


@dataclass(frozen=True)
class ModuleInfo:
    """A discovered driver module directory and its parsed module.json."""

    path: str
    directory: Path
    module_json: Path
    data: dict


class ModuleContractError(RuntimeError):
    """User-facing error while loading modules for build/CI helpers."""


def discover_module_dirs(root: Path) -> list[tuple[str, Path]]:
    """Return sorted (path relative to drivers/, directory) pairs."""
    drivers = root / DRIVERS_REL
    if not drivers.is_dir():
        return []
    dirs = sorted({p.parent for p in drivers.rglob("module.json") if p.is_file()})
    return [(d.relative_to(drivers).as_posix(), d) for d in dirs]


def load_all_modules(root: Path) -> tuple[dict[str, ModuleInfo], list[str]]:
    """Discover and parse every drivers/**/module.json without validating."""
    errors: list[str] = []
    modules: dict[str, ModuleInfo] = {}
    for path, directory in discover_module_dirs(root):
        module_json = directory / "module.json"
        rel = module_json.relative_to(root).as_posix()
        try:
            data = json.loads(module_json.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001 - report any parse failure
            errors.append(f"invalid JSON {rel}: {exc}")
            continue
        if not isinstance(data, dict):
            errors.append(f"{rel}: module.json root must be an object")
            continue
        modules[path] = ModuleInfo(
            path=path, directory=directory, module_json=module_json, data=data
        )
    return modules, errors


def load_modules_config(root: Path) -> dict[str, list[str]]:
    """Load boards/raphael/modules.toml [profiles] lists."""
    path = root / MODULES_CONFIG_REL
    if not path.is_file():
        raise ModuleContractError(f"missing module enablement config: {MODULES_CONFIG_REL}")
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise ModuleContractError(f"invalid TOML {MODULES_CONFIG_REL}: {exc}") from exc
    profiles = data.get("profiles")
    if not isinstance(profiles, dict):
        raise ModuleContractError(f"{MODULES_CONFIG_REL}: missing table [profiles]")
    result: dict[str, list[str]] = {}
    for profile in PROFILE_NAMES:
        value = profiles.get(profile)
        if not isinstance(value, list) or not all(
            isinstance(item, str) and item.strip() for item in value
        ):
            raise ModuleContractError(
                f"{MODULES_CONFIG_REL}: [profiles].{profile} must be a list of module paths"
            )
        result[profile] = list(value)
    return result


def enabled_module_paths(root: Path, profile: str | None = None) -> list[str]:
    """Return enabled module paths (one profile or the sorted union)."""
    profiles = load_modules_config(root)
    if profile is not None:
        if profile not in profiles:
            raise ModuleContractError(f"unknown profile {profile!r}")
        return list(profiles[profile])
    paths: set[str] = set()
    for values in profiles.values():
        paths.update(values)
    return sorted(paths)


def enabled_module_specs(root: Path, profile: str | None = None) -> list[ModuleInfo]:
    """Return enabled modules in deterministic dependency-first order."""
    root = root.resolve()
    modules, parse_errors = load_all_modules(root)
    if parse_errors:
        raise ModuleContractError("; ".join(parse_errors))
    selected = enabled_module_paths(root, profile)
    missing = [p for p in selected if p not in modules]
    if missing:
        raise ModuleContractError(f"enabled module(s) not found: {', '.join(missing)}")
    infos = {p: modules[p] for p in selected}
    for path, info in infos.items():
        depends = info.data.get("depends")
        if not isinstance(depends, list) or not all(isinstance(d, str) for d in depends):
            raise ModuleContractError(f"drivers/{path}/module.json: depends must be a list")
        for dep in depends:
            if dep not in infos:
                raise ModuleContractError(
                    f"module {path!r} depends on {dep!r} which is not enabled"
                )

    ordered: list[ModuleInfo] = []
    state: dict[str, int] = {}

    def visit(path: str, stack: list[str]) -> None:
        status = state.get(path, 0)
        if status == 2:
            return
        if status == 1:
            cycle = stack[stack.index(path) :] + [path]
            raise ModuleContractError(f"module dependency cycle: {' -> '.join(cycle)}")
        state[path] = 1
        stack.append(path)
        for dep in sorted(infos[path].data.get("depends", [])):
            visit(dep, stack)
        stack.pop()
        state[path] = 2
        ordered.append(infos[path])

    for path in sorted(infos):
        visit(path, [])
    return ordered


def module_include_dirs(info: ModuleInfo, all_modules: dict[str, ModuleInfo]) -> list[Path]:
    """Resolve include directories for a module (own dirs + direct deps)."""
    dirs: list[Path] = []
    seen: set[Path] = set()

    def add_dir(path: Path) -> None:
        resolved = path.resolve()
        if resolved not in seen:
            seen.add(resolved)
            dirs.append(resolved)

    def add_module_dirs(module: ModuleInfo) -> None:
        for rel in module.data.get("include_dirs", []):
            add_dir(module.directory / rel)
        for rel in module.data.get("exports", []):
            add_dir((module.directory / rel).parent)

    add_module_dirs(info)
    for dep in info.data.get("depends", []):
        dep_info = all_modules.get(dep)
        if dep_info is not None:
            add_module_dirs(dep_info)
    return dirs


def object_rel_path(module_path: str, source_rel: str) -> str:
    """Deterministic object path relative to an objects directory."""
    prefix = module_path.replace("/", "__")
    obj_rel = PurePosixPath(source_rel).with_suffix(".o").as_posix()
    return f"{prefix}/{obj_rel}"


def object_manifest_path(root: Path, object_path: Path) -> str:
    """Path recorded in kernel-manifest.json (repo-relative when possible)."""
    resolved_root = root.resolve()
    resolved = object_path.resolve()
    try:
        return resolved.relative_to(resolved_root).as_posix()
    except ValueError:
        return str(resolved)


def _validate_rel_path(
    value: object, where: str, errors: list[str]
) -> PurePosixPath | None:
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{where}: path must be a non-empty relative path")
        return None
    if value.startswith("/") or "\\" in value or "\x00" in value:
        errors.append(f"{where}: absolute path not allowed: {value!r}")
        return None
    if any(part in ("", ".", "..") for part in value.split("/")):
        errors.append(f"{where}: path traversal not allowed: {value!r}")
        return None
    rel = PurePosixPath(value)
    if rel.is_absolute() or ".." in rel.parts:
        errors.append(f"{where}: path traversal not allowed: {value!r}")
        return None
    return rel


def _module_member(
    module_dir: Path,
    rel: PurePosixPath,
    value: str,
    where: str,
    errors: list[str],
    expect: str,
) -> Path | None:
    module_root = module_dir.resolve()
    candidate = (module_root / Path(*rel.parts)).resolve()
    try:
        candidate.relative_to(module_root)
    except ValueError:
        errors.append(f"{where}: path escapes module directory: {value!r}")
        return None
    if expect == "file" and not candidate.is_file():
        errors.append(f"{where}: missing file {value!r}")
        return None
    if expect == "dir" and not candidate.is_dir():
        errors.append(f"{where}: missing directory {value!r}")
        return None
    return candidate


def _check_string_list(value: object, where: str, errors: list[str]) -> list[str]:
    if not isinstance(value, list):
        errors.append(f"{where}: must be a list of non-empty strings")
        return []
    items: list[str] = []
    seen: set[str] = set()
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            errors.append(f"{where}[{index}]: must be a non-empty string")
            continue
        if item in seen:
            errors.append(f"{where}: duplicate entry {item!r}")
            continue
        seen.add(item)
        items.append(item)
    return items


def _validate_path_list(
    module_dir: Path,
    value: object,
    where: str,
    errors: list[str],
    *,
    expect: str,
    suffixes: tuple[str, ...] | None = None,
    non_empty: bool = True,
) -> list[tuple[str, Path]]:
    items = _check_string_list(value, where, errors)
    if non_empty and isinstance(value, list) and not value:
        errors.append(f"{where}: must not be empty")
    result: list[tuple[str, Path]] = []
    for index, item in enumerate(items):
        rel = _validate_rel_path(item, f"{where}[{index}]", errors)
        if rel is None:
            continue
        if suffixes is not None and Path(item).suffix not in suffixes:
            errors.append(
                f"{where}[{index}]: unsupported suffix for {item!r} "
                f"(expected {', '.join(suffixes)})"
            )
            continue
        path = _module_member(module_dir, rel, item, f"{where}[{index}]", errors, expect)
        if path is not None:
            result.append((item, path))
    return result


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="ignore")
    except OSError:
        return ""


def validate_modules(root: Path) -> list[str]:
    """Validate every drivers/**/module.json contract and cross-module rules."""
    errors: list[str] = []
    modules, parse_errors = load_all_modules(root)
    errors.extend(parse_errors)

    name_owners: dict[str, str] = {}
    graphs: dict[str, list[str]] = {}
    exports: dict[str, set[Path]] = {}
    exports_by_name: dict[str, list[str]] = {}
    checked_source_files: dict[str, list[Path]] = {}
    link_checks: dict[str, tuple[str, str]] = {}
    link_check_texts: dict[str, str] = {}

    for path in sorted(modules):
        info = modules[path]
        data = info.data
        rel = info.module_json.relative_to(root).as_posix()
        module_dir = info.directory

        unknown = sorted(set(data) - MODULE_ALLOWED_FIELDS)
        if unknown:
            errors.append(f"{rel}: unknown field(s): {', '.join(unknown)}")
        for key in MODULE_REQUIRED_FIELDS:
            if key not in data:
                errors.append(f"{rel}: missing field {key!r}")

        if "schema_version" in data:
            version = data.get("schema_version")
            if type(version) is not int or version != MODULE_SCHEMA_VERSION:
                errors.append(f"{rel}: schema_version must be integer {MODULE_SCHEMA_VERSION}")

        name = data.get("name")
        if not isinstance(name, str) or not name.strip():
            errors.append(f"{rel}: name must be a non-empty string")
        elif not MODULE_NAME_RE.fullmatch(name):
            errors.append(f"{rel}: invalid module name {name!r}")
        else:
            if name in name_owners:
                errors.append(
                    f"{rel}: duplicate module name {name!r} "
                    f"(already declared by drivers/{name_owners[name]}/module.json)"
                )
            else:
                name_owners[name] = path

        subsystem = data.get("subsystem")
        if not isinstance(subsystem, str) or not subsystem.strip():
            errors.append(f"{rel}: subsystem must be a non-empty string")
        elif not SUBSYSTEM_NAME_RE.fullmatch(subsystem):
            errors.append(f"{rel}: invalid subsystem name {subsystem!r}")
        else:
            manifest = root / SUBSYSTEMS_DIR / subsystem / "manifest.toml"
            if not manifest.is_file():
                errors.append(
                    f"{rel}: subsystem manifest not found: "
                    f"{SUBSYSTEMS_DIR}/{subsystem}/manifest.toml"
                )

        if not isinstance(data.get("description"), str) or not data.get("description", "").strip():
            errors.append(f"{rel}: description must be a non-empty string")

        sources = (
            _validate_path_list(
                module_dir,
                data.get("sources"),
                f"{rel}: sources",
                errors,
                expect="file",
                suffixes=SOURCE_SUFFIXES,
                non_empty=True,
            )
            if "sources" in data
            else []
        )
        checked_source_files[path] = [p for _, p in sources]
        link_check_texts[path] = "\n".join(_read_text(p) for _, p in sources)

        if "include_dirs" in data:
            for index, item in enumerate(
                _check_string_list(data.get("include_dirs"), f"{rel}: include_dirs", errors)
            ):
                rel_dir = _validate_rel_path(item, f"{rel}: include_dirs[{index}]", errors)
                if rel_dir is None:
                    continue
                _module_member(
                    module_dir, rel_dir, item, f"{rel}: include_dirs[{index}]", errors, "dir"
                )

        exported_paths: set[Path] = set()
        if "exports" in data:
            for item, export_path in _validate_path_list(
                module_dir,
                data.get("exports"),
                f"{rel}: exports",
                errors,
                expect="file",
                suffixes=HEADER_SUFFIXES,
                non_empty=False,
            ):
                exported_paths.add(export_path.resolve())
                exports_by_name.setdefault(Path(item).name, []).append(path)
        exports[path] = exported_paths

        depends_raw = data.get("depends")
        deps: list[str] = []
        if "depends" in data:
            if not isinstance(depends_raw, list):
                errors.append(f"{rel}: depends must be a list of module paths")
            else:
                seen_deps: set[str] = set()
                for index, dep in enumerate(depends_raw):
                    where = f"{rel}: depends[{index}]"
                    if not isinstance(dep, str) or not dep.strip():
                        errors.append(f"{where}: must be a non-empty module path")
                        continue
                    if dep in seen_deps:
                        errors.append(f"{rel}: depends: duplicate entry {dep!r}")
                        continue
                    seen_deps.add(dep)
                    rel_dep = _validate_rel_path(dep, where, errors)
                    if rel_dep is None:
                        continue
                    if dep not in modules:
                        errors.append(f"{where}: unknown dependency module {dep!r}")
                        continue
                    deps.append(dep)
        graphs[path] = deps

        if "tests" in data:
            tests = data.get("tests")
            if not isinstance(tests, list):
                errors.append(f"{rel}: tests must be a list of test targets")
            else:
                seen_tests: set[str] = set()
                for index, target in enumerate(tests):
                    where = f"{rel}: tests[{index}]"
                    if not isinstance(target, dict):
                        errors.append(f"{where}: must be an object")
                        continue
                    target_unknown = sorted(set(target) - TEST_ALLOWED_FIELDS)
                    if target_unknown:
                        errors.append(
                            f"{where}: unknown field(s): {', '.join(target_unknown)}"
                        )
                    test_name = target.get("name")
                    if not isinstance(test_name, str) or not test_name.strip():
                        errors.append(f"{where}: name must be a non-empty string")
                    elif not MODULE_NAME_RE.fullmatch(test_name):
                        errors.append(f"{where}: invalid test name {test_name!r}")
                    elif test_name in seen_tests:
                        errors.append(f"{rel}: duplicate test name {test_name!r}")
                    else:
                        seen_tests.add(test_name)
                    if "sources" not in target:
                        errors.append(f"{where}: missing field 'sources'")
                    else:
                        test_sources = _validate_path_list(
                            module_dir,
                            target.get("sources"),
                            f"{where}.sources",
                            errors,
                            expect="file",
                            suffixes=SOURCE_SUFFIXES,
                            non_empty=True,
                        )
                        checked_source_files[path].extend(p for _, p in test_sources)

        if "link_check" in data:
            link_check = data.get("link_check")
            if not isinstance(link_check, dict):
                errors.append(f"{rel}: link_check must be an object")
            else:
                lc_unknown = sorted(set(link_check) - LINK_CHECK_ALLOWED_FIELDS)
                if lc_unknown:
                    errors.append(
                        f"{rel}: link_check: unknown field(s): {', '.join(lc_unknown)}"
                    )
                symbol = link_check.get("symbol")
                marker = link_check.get("marker")
                if not isinstance(symbol, str) or not symbol.strip():
                    errors.append(f"{rel}: link_check.symbol must be a non-empty string")
                elif not SYMBOL_RE.fullmatch(symbol):
                    errors.append(f"{rel}: link_check.symbol is not a valid identifier: {symbol!r}")
                if not isinstance(marker, str) or not marker.strip():
                    errors.append(f"{rel}: link_check.marker must be a non-empty string")
                if isinstance(symbol, str) and isinstance(marker, str) and symbol and marker:
                    link_checks[path] = (symbol, marker)

    # link_check symbol/marker must actually be present in module sources.
    for path, (symbol, marker) in sorted(link_checks.items()):
        rel = modules[path].module_json.relative_to(root).as_posix()
        joined = link_check_texts.get(path, "")
        if not re.search(rf"\b{re.escape(symbol)}\b", joined):
            errors.append(
                f"{rel}: link_check.symbol {symbol!r} not found in module sources"
            )
        if marker not in joined:
            errors.append(f"{rel}: link_check.marker {marker!r} not found in module sources")

    # Dependency graph must be acyclic across all discovered modules.
    state: dict[str, int] = {}
    stack: list[str] = []
    seen_cycles: set[tuple[str, ...]] = set()

    def visit(node: str) -> None:
        state[node] = 1
        stack.append(node)
        for dep in graphs.get(node, []):
            if dep not in modules:
                continue
            dep_state = state.get(dep, 0)
            if dep_state == 0:
                visit(dep)
            elif dep_state == 1:
                start = stack.index(dep)
                cycle = stack[start:] + [dep]
                key = tuple(sorted(set(stack[start:])))
                if key not in seen_cycles:
                    seen_cycles.add(key)
                    errors.append(f"module dependency cycle detected: {' -> '.join(cycle)}")
        stack.pop()
        state[node] = 2

    for node in sorted(graphs):
        if state.get(node, 0) == 0:
            visit(node)

    # Cross-module includes require the owning module in depends and an export.
    for path in sorted(modules):
        info = modules[path]
        rel = info.module_json.relative_to(root).as_posix()
        direct_deps = set(graphs.get(path, []))
        own_root = info.directory.resolve()
        reported: set[tuple[str, str, str]] = set()
        for source_path in checked_source_files.get(path, []):
            text = _read_text(source_path)
            for match in INCLUDE_RE.finditer(text):
                delimiter, inc = match.groups()
                owner: str | None = None
                candidate: Path | None = None
                if delimiter == '"':
                    resolved = (source_path.parent / inc).resolve()
                    if resolved.is_file():
                        candidate = resolved
                        try:
                            resolved.relative_to(own_root)
                            in_own = True
                        except ValueError:
                            in_own = False
                        if not in_own:
                            for other_path, other in modules.items():
                                if other_path == path:
                                    continue
                                try:
                                    resolved.relative_to(other.directory.resolve())
                                except ValueError:
                                    continue
                                owner = other_path
                                break
                if candidate is not None and delimiter == '"':
                    if owner is None:
                        continue
                    if owner not in direct_deps:
                        key = (str(source_path), owner, inc)
                        if key not in reported:
                            reported.add(key)
                            errors.append(
                                f"{rel}: {source_path.name} includes {inc!r} from module "
                                f"{owner!r} without declaring it in depends"
                            )
                        continue
                    if candidate not in exports.get(owner, set()):
                        key = (str(source_path), owner, inc)
                        if key not in reported:
                            reported.add(key)
                            errors.append(
                                f"{rel}: {source_path.name} includes {inc!r} which is not "
                                f"an exported header of module {owner!r}"
                            )
                        continue
                    continue
                # Unresolved or angle-bracket include: match exported basenames.
                base = PurePosixPath(inc).name
                for other_path in exports_by_name.get(base, []):
                    if other_path == path:
                        continue
                    if other_path not in direct_deps:
                        key = (str(source_path), other_path, inc)
                        if key not in reported:
                            reported.add(key)
                            errors.append(
                                f"{rel}: {source_path.name} includes {inc!r} from module "
                                f"{other_path!r} without declaring it in depends"
                            )
                    break

    # Enabled profiles must include dependencies of every enabled module.
    try:
        profiles = load_modules_config(root)
    except ModuleContractError:
        profiles = {}
    for profile, refs in profiles.items():
        enabled = set(refs)
        for ref in refs:
            if ref not in modules:
                continue
            for dep in graphs.get(ref, []):
                if dep not in enabled:
                    errors.append(
                        f"{MODULES_CONFIG_REL}: [profiles].{profile} enables {ref!r} "
                        f"but its dependency {dep!r} is not enabled"
                    )

    return errors
