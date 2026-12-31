#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Compile enabled external driver modules into macOS kernel objects for CI.

Compiles the module set of a single boot profile (daily/debug/recovery; default
debug) from boards/raphael/modules.toml and each module's module.json via
kernel/module_contract.py; no hard-coded module paths.
"""
from __future__ import annotations

import argparse
import importlib.machinery
import importlib.util
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

KERNEL_CFLAGS = (
    "-c",
    "-arch",
    "arm64e",
    "-mkernel",
    "-mcpu=cortex-a76",
    "-D__ARM_ARCH_8_2__=1",
    # Match XNU MACHINE_FLAGS_ARM64_RAPHAEL: keep arm64e Mach-O ABI
    # (cpusubtype) for the kernel link, but emit zero PAC instructions for
    # bare-metal SM8150 (ARMv8.2 Cortex-A76/A55 has no ARMv8.3 PAuth).
    "-fno-ptrauth-calls",
    "-fno-ptrauth-returns",
    "-fno-ptrauth-intrinsics",
    "-mmacosx-version-min=15.2",
    "-DAPPLE",
    "-DKERNEL",
    "-O2",
    "-fno-builtin",
    "-fno-stack-protector",
    "-fno-asynchronous-unwind-tables",
)
DEFAULT_CC = "xcrun --sdk macosx clang"


def _sdk_root(cc_command: list[str]) -> Path | None:
    """Return the macOS SDK root on Darwin runners (None elsewhere)."""
    if sys.platform != "darwin":
        return None
    sdkroot = os.environ.get("SDKROOT")
    if not sdkroot:
        xcrun = shutil.which("xcrun")
        if xcrun is not None:
            cp = subprocess.run(
                [xcrun, "--sdk", "macosx", "--show-sdk-path"],
                capture_output=True,
                text=True,
            )
            if cp.returncode == 0 and cp.stdout.strip():
                sdkroot = cp.stdout.strip()
    if not sdkroot:
        return None
    path = Path(sdkroot)
    return path if path.is_dir() else None


def _kernel_header_flags(cc_command: list[str]) -> list[str]:
    """Add SDK Kernel.framework headers for external modules using XNU KPI."""
    sdkroot = _sdk_root(cc_command)
    if sdkroot is None:
        return []
    flags: list[str] = []
    framework = sdkroot / "System" / "Library" / "Frameworks" / "Kernel.framework"
    for rel in (
        Path("Versions/A/Headers"),
        Path("Versions/A/PrivateHeaders"),
        Path("Headers"),
    ):
        candidate = framework / rel
        if candidate.is_dir():
            flags.append(f"-I{candidate}")
    return flags


class CiBuildError(RuntimeError):
    """User-facing module object build failure."""


def _load_module_contract():
    path = Path(__file__).resolve().parent / "module_contract.py"
    if not path.is_file():
        return None
    loader = importlib.machinery.SourceFileLoader("raphael_module_contract_ci", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    if spec is None:
        return None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    loader.exec_module(module)
    return module


MODULE_CONTRACT = _load_module_contract()


def _cxx_command(base: list[str]) -> list[str]:
    if not base:
        return base
    command = list(base)
    name = Path(command[-1]).name
    replacements = {"clang": "clang++", "gcc": "g++", "cc": "c++"}
    if name in replacements:
        command[-1] = str(Path(command[-1]).parent / replacements[name])
    return command


def build_objects(
    root: Path,
    output_dir: Path,
    object_list: Path | None = None,
    cc_command: str | list[str] | None = None,
    profile: str = "debug",
) -> list[Path]:
    """Compile every module source enabled in one profile; return object paths."""
    if MODULE_CONTRACT is None:
        raise CiBuildError("missing kernel/module_contract.py")
    root = root.resolve()
    validation_errors = MODULE_CONTRACT.validate_modules(root)
    if validation_errors:
        raise CiBuildError(
            "module validation failed:\n" + "\n".join(f"  {e}" for e in validation_errors)
        )
    try:
        modules = MODULE_CONTRACT.enabled_module_specs(root, profile=profile)
    except MODULE_CONTRACT.ModuleContractError as exc:
        raise CiBuildError(str(exc)) from exc
    all_modules = {info.path: info for info in modules}
    if cc_command is None:
        base_cc = shlex.split(DEFAULT_CC)
    elif isinstance(cc_command, str):
        base_cc = shlex.split(cc_command)
    else:
        base_cc = list(cc_command)
    if not base_cc:
        raise CiBuildError("empty compiler command")
    if shutil.which(base_cc[0]) is None:
        raise CiBuildError(f"compiler not found: {base_cc[0]}")

    resolved_output = output_dir if output_dir.is_absolute() else root / output_dir
    resolved_output = resolved_output.resolve()
    if resolved_output.exists():
        if not resolved_output.is_dir():
            raise CiBuildError(f"objects output is not a directory: {resolved_output}")
        shutil.rmtree(resolved_output)
    resolved_output.mkdir(parents=True)
    kernel_header_flags = _kernel_header_flags(base_cc)

    objects: list[Path] = []
    for info in modules:
        include_dirs = MODULE_CONTRACT.module_include_dirs(info, all_modules)
        include_flags = [f"-I{d}" for d in include_dirs]
        module_objects: list[Path] = []
        for source_rel in info.data["sources"]:
            source_path = info.directory / source_rel
            is_cxx = Path(source_rel).suffix in MODULE_CONTRACT.CXX_SUFFIXES
            compiler = _cxx_command(base_cc) if is_cxx else list(base_cc)
            obj_path = resolved_output / MODULE_CONTRACT.object_rel_path(
                info.path, source_rel
            )
            obj_path.parent.mkdir(parents=True, exist_ok=True)
            cmd = [
                *compiler,
                *KERNEL_CFLAGS,
                *kernel_header_flags,
                *include_flags,
                "-o",
                str(obj_path),
                str(source_path),
            ]
            cp = subprocess.run(cmd, cwd=root, capture_output=True, text=True)
            if cp.returncode != 0:
                detail = (cp.stderr or cp.stdout).strip()
                raise CiBuildError(
                    f"compile failed for module {info.path} source {source_rel}: {detail}"
                )
            if not obj_path.is_file() or obj_path.stat().st_size == 0:
                raise CiBuildError(
                    f"compiler produced no object for module {info.path} source {source_rel}"
                )
            module_objects.append(obj_path)
            objects.append(obj_path)
        symbol = info.data["link_check"]["symbol"]
        symbol_bytes = symbol.encode()
        prefixed = ("_" + symbol).encode()
        symbol_found = False
        for path in module_objects:
            raw = path.read_bytes()
            if symbol_bytes in raw or prefixed in raw:
                symbol_found = True
                break
        if not symbol_found:
            raise CiBuildError(
                f"module {info.path}: link_check symbol {symbol!r} not found in objects"
            )

    if object_list is not None:
        list_path = object_list if object_list.is_absolute() else root / object_list
        list_path.parent.mkdir(parents=True, exist_ok=True)
        list_path.write_text(
            "".join(f"{path}\n" for path in objects), encoding="utf-8"
        )
    return objects


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    build_p = sub.add_parser(
        "build-objects",
        help="compile module objects for a single profile (default: debug)",
    )
    build_p.add_argument("--root", default=str(Path(__file__).resolve().parent.parent))
    build_p.add_argument("--output-dir", default="kernel-ci/objects")
    build_p.add_argument("--object-list", default=None)
    build_p.add_argument("--cc", default=DEFAULT_CC)
    build_p.add_argument(
        "--profile",
        choices=("daily", "debug", "recovery"),
        default="debug",
        help="boot profile module list to compile (default: debug)",
    )
    args = parser.parse_args(argv)
    if args.command != "build-objects":
        parser.error(f"unknown command: {args.command}")
    root = Path(args.root).resolve()
    output_dir = Path(args.output_dir)
    object_list = Path(args.object_list) if args.object_list else None
    try:
        objects = build_objects(
            root,
            output_dir,
            object_list=object_list,
            cc_command=args.cc,
            profile=args.profile,
        )
    except CiBuildError as exc:
        print(f"ci modules: FAIL: {exc}", file=sys.stderr)
        return 1
    for obj in objects:
        print(obj)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
