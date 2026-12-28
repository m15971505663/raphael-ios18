#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Generate boot menu configuration from boards/profiles and menu policy.

The C boot/menu selector consumes a fixed-size raphael_boot_menu_config_t.
This host tool derives the profile entry list from boards/profiles/*.toml
(profile truth owned by T-M1-01) and reads only the default profile plus
recovery/fallback order from boot/menu/menu.toml, so no board/profile data
is copied into boot C code. Output is deterministic C11 initializer header
text; nothing is written into the repository unless an output path is given.
"""
from __future__ import annotations

import argparse
import re
import sys
import tomllib
from pathlib import Path

PROFILE_SCHEMA_VERSION = 1
POLICY_SCHEMA_VERSION = 1
# Must stay in sync with boot/common/include/raphael_boot_contract.h.
MAX_PROFILES = 4
MAX_FALLBACKS = 3
PROFILE_NAME_MAX = 16

PROFILE_ALLOWED_KEYS = frozenset(("schema_version", "name", "purpose", "bootargs"))
POLICY_ALLOWED_KEYS = frozenset(("schema_version", "default_profile", "fallback_order"))
PROFILE_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")


class ConfigError(Exception):
    """Raised with all validation errors found in profiles/policy."""

    def __init__(self, errors: list[str]):
        super().__init__("\n".join(errors))
        self.errors = errors


def _is_nonempty_str(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _load_profiles(profiles_dir: Path) -> tuple[list[tuple[str, int]], list[str]]:
    errors: list[str] = []
    profiles: list[tuple[str, int]] = []
    if not profiles_dir.is_dir():
        return [], [f"profiles directory not found: {profiles_dir}"]
    paths = sorted(profiles_dir.glob("*.toml"))
    if not paths:
        return [], [f"no profile files found in {profiles_dir}"]
    if len(paths) > MAX_PROFILES:
        errors.append(
            f"profile count {len(paths)} exceeds contract bound {MAX_PROFILES}"
        )
    seen: set[str] = set()
    for path in paths:
        rel = f"{profiles_dir.name}/{path.name}"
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
            errors.append(
                f"{rel}: schema_version must be integer {PROFILE_SCHEMA_VERSION}"
            )
        name = data.get("name")
        if not _is_nonempty_str(name):
            errors.append(f"{rel}: name must be a non-empty string")
            continue
        assert isinstance(name, str)
        if name != path.stem:
            errors.append(f"{rel}: name {name!r} must match filename {path.stem!r}")
        if not PROFILE_NAME_RE.match(name):
            errors.append(f"{rel}: profile name {name!r} is not a valid C/config id")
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
        profiles.append((name, len(bootargs)))
    return profiles, errors


def _load_policy(
    policy_path: Path, profile_names: set[str]
) -> tuple[dict | None, list[str]]:
    errors: list[str] = []
    rel = policy_path.name
    if not policy_path.is_file():
        return None, [f"menu policy not found: {policy_path}"]
    try:
        data = tomllib.loads(policy_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - report parse failure explicitly
        return None, [f"{rel}: invalid TOML: {exc}"]
    if not isinstance(data, dict):
        return None, [f"{rel}: policy root must be a table"]
    unknown = sorted(set(data) - POLICY_ALLOWED_KEYS)
    if unknown:
        errors.append(f"{rel}: unknown field(s): {', '.join(unknown)}")
    schema_version = data.get("schema_version")
    if type(schema_version) is not int or schema_version != POLICY_SCHEMA_VERSION:
        errors.append(f"{rel}: schema_version must be integer {POLICY_SCHEMA_VERSION}")
    default_profile = data.get("default_profile")
    if not _is_nonempty_str(default_profile):
        errors.append(f"{rel}: default_profile must be a non-empty string")
    elif profile_names and default_profile not in profile_names:
        errors.append(f"{rel}: default_profile {default_profile!r} is not a profile")
    fallback_order = data.get("fallback_order")
    if not isinstance(fallback_order, list) or not all(
        _is_nonempty_str(item) for item in fallback_order
    ):
        errors.append(f"{rel}: fallback_order must be a list of non-empty strings")
        fallback_order = []
    if len(fallback_order) > MAX_FALLBACKS:
        errors.append(
            f"{rel}: fallback_order length {len(fallback_order)} exceeds "
            f"contract bound {MAX_FALLBACKS}"
        )
    seen_fallbacks: set[str] = set()
    for item in fallback_order:
        if not isinstance(item, str):
            continue
        if item in seen_fallbacks:
            errors.append(f"{rel}: duplicate fallback profile {item!r}")
        seen_fallbacks.add(item)
        if profile_names and item not in profile_names:
            errors.append(f"{rel}: fallback profile {item!r} is not a profile")
    if errors:
        return None, errors
    return {
        "default_profile": default_profile,
        "fallback_order": list(fallback_order),
    }, []


def render_header(
    profiles: list[tuple[str, int]], policy: dict
) -> str:
    fallback_order = policy["fallback_order"]
    lines = [
        "/* SPDX-License-Identifier: BSD-2-Clause-Patent */",
        "/* Generated by boot/menu/config.py; do not edit. */",
        "#ifndef RAPHAEL_BOOT_MENU_GENERATED_CONFIG_H",
        "#define RAPHAEL_BOOT_MENU_GENERATED_CONFIG_H",
        "",
        '#include "boot_menu.h"',
        "",
        "#define RAPHAEL_BOOT_MENU_GENERATED_CONFIG_INITIALIZER \\",
        "    { \\",
        "        .version = RAPHAEL_BOOT_CONTRACT_VERSION, \\",
        f"        .entry_count = {len(profiles)}u, \\",
        "        .entries = { \\",
    ]
    for name, bootargs_count in profiles:
        lines.append(
            f'            {{ .name = "{name}", .bootargs_count = {bootargs_count}u }}, \\'
        )
    lines.extend(
        [
            "        }, \\",
            f'        .default_profile = "{policy["default_profile"]}", \\',
            f"        .fallback_count = {len(fallback_order)}u, \\",
        ]
    )
    if fallback_order:
        rendered = ", ".join(f'"{name}"' for name in fallback_order)
        lines.append(f"        .fallback_order = {{ {rendered} }}, \\")
    lines.extend(
        [
            "    }",
            "",
            "#endif /* RAPHAEL_BOOT_MENU_GENERATED_CONFIG_H */",
        ]
    )
    return "\n".join(lines) + "\n"


def generate(profiles_dir: Path, policy_path: Path) -> str:
    profiles, errors = _load_profiles(profiles_dir)
    policy, policy_errors = _load_policy(
        policy_path, {name for name, _ in profiles}
    )
    errors.extend(policy_errors)
    if errors:
        raise ConfigError(errors)
    assert policy is not None
    return render_header(profiles, policy)


def main(argv: list[str] | None = None) -> int:
    default_root = Path(__file__).resolve().parent.parent.parent
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)
    gen = sub.add_parser("generate", help="generate menu config C header")
    gen.add_argument("--root", default=str(default_root))
    gen.add_argument("--profiles", default=None, help="default: <root>/boards/profiles")
    gen.add_argument(
        "--policy", default=None, help="default: <root>/boot/menu/menu.toml"
    )
    gen.add_argument("--output", default=None, help="output header path (default: stdout)")
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    profiles_dir = (
        Path(args.profiles).resolve() if args.profiles else root / "boards" / "profiles"
    )
    policy_path = (
        Path(args.policy).resolve() if args.policy else root / "boot" / "menu" / "menu.toml"
    )
    try:
        header = generate(profiles_dir, policy_path)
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
