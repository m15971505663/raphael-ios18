#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Generate DarwinLoader bootargs configuration from profile/subsystem truth.

The C boot/darwin handoff consumes a fixed-size raphael_boot_config_t. This
host tool derives the profile entries from boards/profiles/<name>.toml and
resolves every referenced boot-arg name against the [[boot_args]] registry in
kernel/subsystems/<name>/manifest.toml (using the registered default value).
Only registered boot-args referenced by a profile are emitted; unknown names,
duplicate entries and policy violations fail explicitly.

Output is deterministic C11 header text:

  * raphael_boot_profile_t entries sorted by profile name;
  * one NUL-separated raw bootargs byte range in the same profile order,
    with each profile owning consecutive tokens (tokens are `name` when the
    registered default is empty, otherwise `name=default`; canonical quoting is
    applied by the C assembler at handoff time).

Nothing is written into the repository unless --output is given.
"""
from __future__ import annotations

import argparse
import re
import sys
import tomllib
from pathlib import Path

PROFILE_SCHEMA_VERSION = 1
# Must stay in sync with boot/common/include/raphael_boot_contract.h.
MAX_PROFILES = 4
PROFILE_NAME_MAX = 16
PROFILE_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
PROFILE_ALLOWED_KEYS = frozenset(("schema_version", "name", "purpose", "bootargs"))
BOOTARG_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
BOOTARG_KINDS = ("daily", "debug-only", "diagnostic-temp")


class ConfigError(Exception):
    """Raised with all validation errors found in profiles/manifests."""

    def __init__(self, errors: list[str]):
        super().__init__("\n".join(errors))
        self.errors = errors


def _is_nonempty_str(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _printable_ascii(value: str) -> bool:
    return all(0x20 <= ord(ch) <= 0x7E for ch in value)


def _load_registry(
    manifests_dir: Path,
) -> tuple[dict[str, dict[str, str]], list[str]]:
    errors: list[str] = []
    registry: dict[str, dict[str, str]] = {}
    if not manifests_dir.is_dir():
        return {}, [f"subsystem manifests directory not found: {manifests_dir}"]
    paths = sorted(manifests_dir.glob("*/manifest.toml"))
    if not paths:
        return {}, [f"no subsystem manifests found in {manifests_dir}"]
    for path in paths:
        rel = f"{path.parent.name}/manifest.toml"
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001 - aggregate all config failures
            errors.append(f"{rel}: invalid TOML: {exc}")
            continue
        if not isinstance(data, dict):
            errors.append(f"{rel}: manifest root must be a table")
            continue
        boot_args = data.get("boot_args", [])
        if not isinstance(boot_args, list):
            errors.append(f"{rel}: boot_args must be a list of tables")
            continue
        for index, entry in enumerate(boot_args):
            where = f"{rel}: boot_args[{index}]"
            if not isinstance(entry, dict):
                errors.append(f"{where}: must be a table")
                continue
            name = entry.get("name")
            if not isinstance(name, str) or not BOOTARG_NAME_RE.fullmatch(name):
                errors.append(
                    f"{where}: name must match {BOOTARG_NAME_RE.pattern} "
                    "(DarwinLoader bootargs contract)"
                )
                continue
            kind = entry.get("kind")
            if kind not in BOOTARG_KINDS:
                errors.append(f"{where}: kind must be one of {', '.join(BOOTARG_KINDS)}")
            default = entry.get("default")
            if not isinstance(default, str):
                errors.append(f"{where}: default must be a string")
                default = ""
            elif not _printable_ascii(default):
                errors.append(f"{where}: default must be printable ASCII")
            if name in registry:
                errors.append(f"{where}: duplicate boot-arg {name!r}")
                continue
            registry[name] = {
                "kind": str(kind) if isinstance(kind, str) else "",
                "default": default,
            }
    return registry, errors


def _load_profiles(profiles_dir: Path) -> tuple[list[tuple[str, list[str]]], list[str]]:
    errors: list[str] = []
    profiles: list[tuple[str, list[str]]] = []
    if not profiles_dir.is_dir():
        return [], [f"profiles directory not found: {profiles_dir}"]
    paths = sorted(profiles_dir.glob("*.toml"))
    if not paths:
        return [], [f"no profile files found in {profiles_dir}"]
    if len(paths) > MAX_PROFILES:
        errors.append(f"profile count {len(paths)} exceeds contract bound {MAX_PROFILES}")
    seen: set[str] = set()
    for path in paths:
        rel = f"{path.name}"
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:  # noqa: BLE001 - aggregate all config failures
            errors.append(f"{rel}: invalid TOML: {exc}")
            continue
        if not isinstance(data, dict):
            errors.append(f"{rel}: profile root must be a table")
            continue
        unknown = sorted(set(data) - PROFILE_ALLOWED_KEYS)
        if unknown:
            errors.append(f"{rel}: unknown field(s): {', '.join(unknown)}")
        schema_version = data.get("schema_version")
        if type(schema_version) is not int or schema_version != PROFILE_SCHEMA_VERSION:
            errors.append(f"{rel}: schema_version must be integer {PROFILE_SCHEMA_VERSION}")
        name = data.get("name")
        if not _is_nonempty_str(name):
            errors.append(f"{rel}: name must be a non-empty string")
            continue
        assert isinstance(name, str)
        if name != path.stem:
            errors.append(f"{rel}: name {name!r} must match filename {path.stem!r}")
        if not PROFILE_NAME_RE.match(name):
            errors.append(f"{rel}: profile name {name!r} is not a valid config id")
        if len(name) >= PROFILE_NAME_MAX:
            errors.append(
                f"{rel}: profile name {name!r} exceeds {PROFILE_NAME_MAX - 1} characters"
            )
        if name in seen:
            errors.append(f"{rel}: duplicate profile name {name!r}")
        seen.add(name)
        if not _is_nonempty_str(data.get("purpose")):
            errors.append(f"{rel}: purpose must be a non-empty string")
        bootargs = data.get("bootargs")
        if not isinstance(bootargs, list) or not all(
            _is_nonempty_str(item) for item in bootargs
        ):
            errors.append(f"{rel}: bootargs must be a list of non-empty strings")
            bootargs = []
        else:
            seen_args: set[str] = set()
            for arg in bootargs:
                if arg in seen_args:
                    errors.append(f"{rel}: duplicate boot-arg reference {arg!r}")
                seen_args.add(arg)
        profiles.append((name, list(bootargs)))
    return profiles, errors


def render_header(
    profiles: list[tuple[str, list[str]]],
    tokens_by_profile: dict[str, list[str]],
) -> str:
    lines = [
        "/* SPDX-License-Identifier: BSD-2-Clause-Patent */",
        "/* Generated by boot/darwin/config.py; do not edit. */",
        "#ifndef RAPHAEL_BOOT_DARWIN_GENERATED_CONFIG_H",
        "#define RAPHAEL_BOOT_DARWIN_GENERATED_CONFIG_H",
        "",
        '#include "raphael_boot_contract.h"',
        "",
        "static const raphael_boot_profile_t raphael_darwin_generated_profiles[] = {",
    ]
    for name, _ in profiles:
        count = len(tokens_by_profile[name])
        lines.append(
            f'    {{ .name = "{name}", .bootargs_count = {count}u }},'
        )
    lines.append("};")

    all_tokens: list[str] = []
    for name, _ in profiles:
        all_tokens.extend(tokens_by_profile[name])
    blob_size = sum(len(token.encode("ascii")) + 1 for token in all_tokens)
    if all_tokens:
        lines.append("")
        lines.append(
            "static const char raphael_darwin_generated_bootargs[] ="
        )
        for token in all_tokens:
            literal = (
                token.replace("\\", "\\\\")
                .replace('"', '\\"')
                .replace("?", "\\?")
            )
            lines.append(f'    "{literal}\\000"')
        lines[-1] = lines[-1] + ";"
    lines.extend(
        [
            "",
            "#define RAPHAEL_BOOT_DARWIN_GENERATED_CONFIG_INITIALIZER \\",
            "    { \\",
            "        .version = RAPHAEL_BOOT_CONTRACT_VERSION, \\",
            f"        .profile_count = {len(profiles)}u, \\",
            "        .profiles = raphael_darwin_generated_profiles, \\",
        ]
    )
    if all_tokens:
        lines.extend(
            [
                "        .bootargs = { \\",
                "            .data = raphael_darwin_generated_bootargs, \\",
                f"            .size = {blob_size}u, \\",
                "            .reserved = 0u, \\",
                "        }, \\",
            ]
        )
    else:
        lines.extend(
            [
                "        .bootargs = { \\",
                "            .data = NULL, \\",
                "            .size = 0u, \\",
                "            .reserved = 0u, \\",
                "        }, \\",
            ]
        )
    lines.extend(
        [
            "    }",
            "",
            "#endif /* RAPHAEL_BOOT_DARWIN_GENERATED_CONFIG_H */",
        ]
    )
    return "\n".join(lines) + "\n"


def _resolve_profiles(
    profiles_dir: Path, manifests_dir: Path
) -> tuple[list[tuple[str, list[str]]], dict[str, list[str]]]:
    profiles, errors = _load_profiles(profiles_dir)
    registry, registry_errors = _load_registry(manifests_dir)
    errors.extend(registry_errors)
    tokens_by_profile: dict[str, list[str]] = {}
    for name, bootargs in profiles:
        tokens: list[str] = []
        for arg in bootargs:
            entry = registry.get(arg)
            if entry is None:
                errors.append(
                    f"{name}.toml: boot-arg {arg!r} is not registered in any subsystem manifest"
                )
                continue
            if name == "daily" and entry["kind"] != "daily":
                errors.append(
                    f"{name}.toml: daily profile cannot reference "
                    f"{entry['kind']} boot-arg {arg!r}"
                )
                continue
            token = arg if entry["default"] == "" else f"{arg}={entry['default']}"
            tokens.append(token)
        tokens_by_profile[name] = tokens
    if errors:
        raise ConfigError(errors)
    return profiles, tokens_by_profile


def generate(profiles_dir: Path, manifests_dir: Path) -> str:
    profiles, tokens_by_profile = _resolve_profiles(profiles_dir, manifests_dir)
    return render_header(profiles, tokens_by_profile)


def profile_bootargs(
    profiles_dir: Path, manifests_dir: Path, profile: str
) -> list[str]:
    """Return resolved raw bootarg tokens for one profile (profile selection errors explicit)."""
    _profiles, tokens_by_profile = _resolve_profiles(profiles_dir, manifests_dir)
    if profile not in tokens_by_profile:
        raise ConfigError([f"unknown profile {profile!r}"])
    return list(tokens_by_profile[profile])


def main(argv: list[str] | None = None) -> int:
    default_root = Path(__file__).resolve().parent.parent.parent
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)
    gen = sub.add_parser("generate", help="generate Darwin bootargs config header")
    gen.add_argument("--root", default=str(default_root))
    gen.add_argument("--profiles", default=None, help="default: <root>/boards/profiles")
    gen.add_argument(
        "--manifests", default=None, help="default: <root>/kernel/subsystems"
    )
    gen.add_argument("--output", default=None, help="output header path (default: stdout)")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    profiles_dir = (
        Path(args.profiles).resolve() if args.profiles else root / "boards" / "profiles"
    )
    manifests_dir = (
        Path(args.manifests).resolve()
        if args.manifests
        else root / "kernel" / "subsystems"
    )
    try:
        header = generate(profiles_dir, manifests_dir)
    except ConfigError as exc:
        for error in exc.errors:
            print(f"FAIL: {error}", file=sys.stderr)
        return 1
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(header, encoding="utf-8")
        print(f"config: wrote {output}")
    else:
        sys.stdout.write(header)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
