#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Build the linked real-device boot-chain executable (T-M1-23).

Compiles the direct M1 boot/device -> XNU stages (stage0 payload parser +
jump ABI, boot/darwin fixed-profile XNU boot_args mapper, archive jump, and
boot/device runtime glue) with the generated fixed-profile darwin config
header into one aarch64-none-elf flat image linked at an explicit arm64
Image load base. UEFI runtime, FAT and boot/menu are not compiled or linked
into the device chain.

Outputs (deterministic):
  raphael_device_chain.bin   arm64 Image header + linked code/rodata/data
  raphael_device_chain.elf   linked ELF (for symbol/debug inspection)
  raphael_device_chain.json  symbol offsets, config/board/chain hashes

The dynamic layout fields (image_size, payload/ADT/kernel offsets, XNU window
parameters) are patched by boot/integrate.py when the final boot image is
assembled; this artifact is never booted directly.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEVICE_DIR = Path(__file__).resolve().parent


def _load_module(name: str, path: Path):
    if not path.is_file():
        raise RuntimeError(f"missing dependency: {path}")
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    if spec is None:
        raise RuntimeError(f"cannot load module: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    loader.exec_module(module)
    return module


LAYOUT = _load_module("raphael_device_layout_build", DEVICE_DIR / "layout.py")
ELF2BIN = _load_module(
    "raphael_device_elf2bin", ROOT / "boot" / "stage0" / "elf2bin.py"
)
DARWIN_CONFIG = _load_module(
    "raphael_device_darwin_config", ROOT / "boot" / "darwin" / "config.py"
)


class DeviceBuildError(RuntimeError):
    """User-facing device boot-chain build failure."""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _compiler() -> str:
    env = os.environ.get("CC")
    if env and env.strip():
        return env
    for candidate in ("clang", "clang-18", "gcc"):
        found = shutil.which(candidate)
        if found:
            return found
    raise DeviceBuildError("no clang found (tried clang, clang-18; set CC)")


def _linker() -> str:
    env = os.environ.get("LD")
    if env and env.strip():
        return env
    for candidate in ("ld.lld", "ld.lld-18", "lld"):
        found = shutil.which(candidate)
        if found:
            return found
    raise DeviceBuildError("no lld linker found (set LD)")


def _elf_symbols(elf: bytes) -> dict[str, int]:
    """Read ELF64 .symtab values (st_value) for named symbols."""
    if len(elf) < 64 or elf[:4] != b"\x7fELF" or elf[4] != 2 or elf[5] != 1:
        raise DeviceBuildError("linked output is not ELF64 little-endian")
    (
        _e_type,
        e_machine,
        _e_version,
        _e_entry,
        _e_phoff,
        e_shoff,
        _e_flags,
        _e_ehsize,
        _e_phentsize,
        _e_phnum,
        e_shentsize,
        e_shnum,
        _e_shstrndx,
    ) = struct.unpack_from("<HHIQQQIHHHHHH", elf, 16)
    if e_machine != 183:
        raise DeviceBuildError("linked output is not AArch64")
    if e_shoff == 0 or e_shentsize != 64 or e_shnum == 0:
        raise DeviceBuildError("linked ELF has no section table")
    if e_shoff + e_shnum * 64 > len(elf):
        raise DeviceBuildError("linked ELF section table outside file")
    sections: list[tuple[int, int, int, int, int]] = []
    for index in range(e_shnum):
        off = e_shoff + index * 64
        (
            _sh_name,
            sh_type,
            _sh_flags,
            _sh_addr,
            sh_offset,
            sh_size,
            sh_link,
            _sh_info,
            _sh_addralign,
            sh_entsize,
        ) = struct.unpack_from("<IIQQQQIIQQ", elf, off)
        sections.append((sh_type, sh_offset, sh_size, sh_link, sh_entsize))
    symbols: dict[str, int] = {}
    for sh_type, sh_offset, sh_size, sh_link, sh_entsize in sections:
        if sh_type != 2:  # SHT_SYMTAB
            continue
        if sh_link >= len(sections):
            raise DeviceBuildError("ELF symtab has invalid strtab link")
        str_off, str_size = sections[sh_link][1], sections[sh_link][2]
        if sh_offset + sh_size > len(elf) or str_off + str_size > len(elf):
            raise DeviceBuildError("ELF symtab outside file")
        strtab = elf[str_off:str_off + str_size]
        entry_size = sh_entsize or 24
        for entry_off in range(sh_offset, sh_offset + sh_size, entry_size):
            if entry_off + 24 > len(elf):
                break
            st_name, _st_info, _st_other, _st_shndx, st_value, _st_size = (
                struct.unpack_from("<IBBHQQ", elf, entry_off)
            )
            if st_name == 0 or st_name >= len(strtab):
                continue
            end = strtab.find(b"\0", st_name)
            if end < 0:
                continue
            name = strtab[st_name:end].decode("ascii", "replace")
            symbols[name] = st_value
    return symbols


def _sources(root: Path) -> list[tuple[Path, bool]]:
    return [
        (root / "drivers" / "common" / "early-stage" / "src" / "raphael_early_stage.c", True),
        (root / "boot" / "device" / "src" / "device_plan.c", True),
        (root / "boot" / "device" / "src" / "device_mem.c", True),
        (root / "boot" / "device" / "src" / "device_main.c", True),
        (root / "boot" / "device" / "arch" / "aarch64" / "entry.S", False),
        (root / "boot" / "device" / "arch" / "aarch64" / "header.S", False),
        (root / "boot" / "stage0" / "src" / "stage0.c", True),
        (root / "boot" / "stage0" / "arch" / "aarch64" / "jump.S", False),
        (root / "boot" / "darwin" / "src" / "darwin.c", True),
        (root / "boot" / "darwin" / "src" / "darwin_xnu.c", True),
        (root / "boot" / "darwin" / "arch" / "aarch64" / "jump.S", False),
    ]


def _validate_ram_guard_timeout(ram_guard_timeout_s: object) -> int:
    """Validate the optional RAM watchdog guard timeout (1..32 seconds).

    Upper bound 32 is 0xFFFFF / 32764 from SM8150_RAM_GUARD_MAX_TIMEOUT_S
    (sm8150_ram_guard.h, pinned qcom-wdt.c:186-190,266).
    """
    if (isinstance(ram_guard_timeout_s, bool) or
            not isinstance(ram_guard_timeout_s, int)):
        raise DeviceBuildError(
            "ram_guard_timeout_s must be an integer in 1..32"
        )
    if ram_guard_timeout_s < 1 or ram_guard_timeout_s > 32:
        raise DeviceBuildError(
            f"ram_guard_timeout_s {ram_guard_timeout_s} outside 1..32"
        )
    return ram_guard_timeout_s


def _ram_guard_sources(root: Path) -> list[tuple[Path, bool]]:
    return [
        (root / "drivers" / "soc" / "sm8150" / "platform" / "src" /
         "sm8150_ram_guard.c", True),
        (root / "drivers" / "protocol" / "power-policy" / "src" /
         "power_policy.c", True),
        (root / "drivers" / "soc" / "sm8150" / "platform" / "src" /
         "sm8150_platform_backend.c", True),
        (root / "boot" / "device" / "src" / "device_ram_guard.c", True),
    ]


def _ram_guard_board_int(power: dict, key: str) -> int:
    if key not in power:
        raise DeviceBuildError(f"missing board [power].{key}")
    value = power[key]
    if isinstance(value, bool) or not isinstance(value, int):
        if not isinstance(value, str):
            raise DeviceBuildError(f"invalid board [power].{key}")
        try:
            return int(value, 0)
        except ValueError as exc:
            raise DeviceBuildError(
                f"invalid board [power].{key}: {value!r}"
            ) from exc
    return value


def _ram_guard_board_header(board_data: dict) -> str:
    """Generate ram_guard_board.h from boards/raphael/board.toml [power]."""
    power = board_data.get("power")
    if not isinstance(power, dict):
        raise DeviceBuildError("missing board.toml [power] section")
    fields = (
        ("SPMI_ARB_CORE_BASE", "spmi_arb_base"),
        ("SPMI_ARB_CORE_SIZE", "spmi_arb_core_size"),
        ("SPMI_ARB_CHNLS_BASE", "spmi_arb_chnls_base"),
        ("SPMI_ARB_CHNLS_SIZE", "spmi_arb_chnls_size"),
        ("SPMI_ARB_OBSRVR_BASE", "spmi_arb_obsrvr_base"),
        ("SPMI_ARB_OBSRVR_SIZE", "spmi_arb_obsrvr_size"),
        ("SPMI_ARB_CNFG_BASE", "spmi_arb_cnfg_base"),
        ("SPMI_ARB_CNFG_SIZE", "spmi_arb_cnfg_size"),
        ("SPMI_ARB_EE", "spmi_arb_ee"),
    )
    lines = [
        "/* SPDX-License-Identifier: BSD-2-Clause-Patent */",
        "/*",
        " * Generated from boards/raphael/board.toml [power] by",
        " * boot/device/build.py for the RAM watchdog guard boot chain.",
        " */",
        "#ifndef RAPHAEL_RAM_GUARD_BOARD_H",
        "#define RAPHAEL_RAM_GUARD_BOARD_H",
        "",
    ]
    for macro, key in fields:
        value = _ram_guard_board_int(power, key)
        if value < 0 or value > 0xffffffff:
            raise DeviceBuildError(
                f"board [power].{key} out of 32-bit range: {value}"
            )
        lines.append(
            f"#define RAPHAEL_RAM_GUARD_{macro} 0x{value:08x}u"
        )
    lines += ["", "#endif /* RAPHAEL_RAM_GUARD_BOARD_H */", ""]
    return "\n".join(lines)


def build_chain(
    root: Path,
    *,
    config_root: Path | None = None,
    output: Path,
    image_base: int,
    ram_guard_timeout_s: int | None = None,
) -> dict:
    root = Path(root).resolve()
    config_root = Path(config_root).resolve() if config_root else root
    output = Path(output)
    if not output.is_absolute():
        output = root / output
    output = output.resolve()

    board_path = config_root / "boards" / "raphael" / "board.toml"
    if not board_path.is_file():
        raise DeviceBuildError(f"missing board configuration: {board_path}")
    board_raw = board_path.read_bytes()
    try:
        board_data = tomllib.loads(board_raw.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise DeviceBuildError(f"invalid board TOML {board_path}: {exc}") from exc
    facts = LAYOUT.parse_board_boot_facts(board_data)
    image_base = LAYOUT.validate_image_base(facts, image_base)
    if ram_guard_timeout_s is not None:
        ram_guard_timeout_s = _validate_ram_guard_timeout(
            ram_guard_timeout_s
        )

    profiles_dir = config_root / "boards" / "profiles"
    manifests_dir = config_root / "kernel" / "subsystems"
    try:
        darwin_header = DARWIN_CONFIG.generate(profiles_dir, manifests_dir)
    except DARWIN_CONFIG.ConfigError as exc:
        raise DeviceBuildError(f"config generation failed: {exc}") from exc

    cc = _compiler()
    ld = _linker()
    with tempfile.TemporaryDirectory(prefix="raphael-device-build-") as tmp:
        work = Path(tmp)
        gen_dir = work / "gen"
        gen_dir.mkdir()
        (gen_dir / "darwin_config.h").write_text(darwin_header, encoding="utf-8")
        if ram_guard_timeout_s is not None:
            (gen_dir / "ram_guard_board.h").write_text(
                _ram_guard_board_header(board_data), encoding="utf-8"
            )
        include_dirs = [
            gen_dir,
            root / "boot" / "common" / "include",
            root / "drivers" / "common" / "early-stage" / "include",
            root / "boot" / "device" / "include",
            root / "boot" / "stage0" / "include",
            # boot/darwin retains the legacy boot/menu-based host/E2E staging
            # API in its header; no boot/menu source is compiled or linked.
            root / "boot" / "menu" / "include",
            root / "boot" / "darwin" / "include",
        ]
        if ram_guard_timeout_s is not None:
            include_dirs += [
                root / "drivers" / "soc" / "sm8150" / "platform" / "include",
                root / "drivers" / "protocol" / "power-policy" / "include",
            ]
        c_flags = [
            "--target=aarch64-none-elf",
            "-std=c11",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-O2",
            "-ffreestanding",
            "-fno-builtin",
            "-fno-stack-protector",
            "-fno-asynchronous-unwind-tables",
            "-mgeneral-regs-only",
            # The boot chain runs with the MMU off (Device-nGnRnE memory):
            # every unaligned multi-byte load/store raises an Alignment
            # fault.  T-M1-16 retry-5b/retry-6 crashed in the struct copy of
            # raphael_stage0_prepare (ldur/stur at 4-byte offsets) before
            # this flag was added; see device_mem.c for the resulting
            # freestanding memcpy/memset/memmove.
            "-mstrict-align",
        ]
        if ram_guard_timeout_s is not None:
            c_flags.append(
                f"-DRAPHAEL_RAM_GUARD_TIMEOUT_S={ram_guard_timeout_s}"
            )
        asm_flags = [
            "--target=aarch64-none-elf",
            "-fno-asynchronous-unwind-tables",
        ]
        sources = _sources(root)
        if ram_guard_timeout_s is not None:
            sources += _ram_guard_sources(root)
        objects: list[Path] = []
        for index, (source, is_c) in enumerate(sources):
            if not source.is_file():
                raise DeviceBuildError(f"missing source: {source}")
            obj = work / f"{index:02d}_{source.name}.o"
            cmd = [cc, *(c_flags if is_c else asm_flags)]
            if is_c:
                cmd += [f"-I{d}" for d in include_dirs]
            cmd += ["-c", str(source), "-o", str(obj)]
            cp = subprocess.run(cmd, capture_output=True, text=True)
            if cp.returncode != 0:
                raise DeviceBuildError(
                    f"compile failed for {source.relative_to(root)}: "
                    f"{(cp.stderr or cp.stdout).strip()}"
                )
            objects.append(obj)

        elf_path = work / "raphael_device_chain.elf"
        link_cmd = [
            ld,
            "-m",
            "aarch64elf",
            "--no-undefined",
            "--fatal-warnings",
            f"--defsym=__image_load_base=0x{image_base:x}",
            "-T",
            str(root / "boot" / "device" / "arch" / "aarch64" / "linker.ld"),
            "-e",
            "raphael_device_entry",
            *[str(obj) for obj in objects],
            "-o",
            str(elf_path),
        ]
        cp = subprocess.run(link_cmd, capture_output=True, text=True)
        if cp.returncode != 0:
            raise DeviceBuildError(
                f"link failed: {(cp.stderr or cp.stdout).strip()}"
            )
        elf = elf_path.read_bytes()
        symbols = _elf_symbols(elf)
        required = (
            "raphael_device_entry",
            "raphael_device_stage1",
            "raphael_device_exception_vectors",
            "raphael_device_exception_report",
            "raphael_device_image_header_blob",
            "__image_span_end",
        )
        for name in required:
            if name not in symbols:
                raise DeviceBuildError(f"linked image missing symbol {name}")
        entry_offset = symbols["raphael_device_entry"] - image_base
        stage1_offset = symbols["raphael_device_stage1"] - image_base
        header_offset = symbols["raphael_device_image_header_blob"] - image_base
        span_end_offset = symbols["__image_span_end"] - image_base
        if header_offset != LAYOUT.DEVICE_HEADER_OFFSET:
            raise DeviceBuildError(
                f"device header offset 0x{header_offset:x} != expected "
                f"0x{LAYOUT.DEVICE_HEADER_OFFSET:x}"
            )
        if entry_offset < LAYOUT.DEVICE_HEADER_OFFSET + LAYOUT.DEVICE_HEADER_SIZE or entry_offset & 3:
            raise DeviceBuildError(f"invalid entry offset 0x{entry_offset:x}")
        if stage1_offset < LAYOUT.DEVICE_HEADER_OFFSET + LAYOUT.DEVICE_HEADER_SIZE or stage1_offset & 3:
            raise DeviceBuildError(f"invalid stage1 offset 0x{stage1_offset:x}")
        if span_end_offset <= LAYOUT.DEVICE_HEADER_OFFSET + LAYOUT.DEVICE_HEADER_SIZE:
            raise DeviceBuildError("invalid __image_span_end offset")

        try:
            code_blob = ELF2BIN.loadable_image(elf)
        except ELF2BIN.Elf2BinError as exc:
            raise DeviceBuildError(f"linked ELF extraction failed: {exc}") from exc
        if len(code_blob) < LAYOUT.DEVICE_HEADER_SIZE:
            raise DeviceBuildError("linked code image smaller than device header")
        span_placeholder = LAYOUT.align_up(span_end_offset, facts.page_size)
        arm64_header = LAYOUT.build_arm64_header(
            entry_offset=entry_offset,
            text_offset=facts.arm64_text_offset,
            flags=facts.arm64_image_flags,
            image_size=span_placeholder,
        )
        chain = arm64_header + code_blob
        if entry_offset >= len(chain):
            raise DeviceBuildError("entry offset outside chain image")
        if span_end_offset < len(chain):
            raise DeviceBuildError(
                "linked span end is smaller than the flat chain image"
            )

    metadata = {
        "schema_version": 1,
        "tool": "boot/device/build.py",
        "target": "device",
        "board": {
            "path": "boards/raphael/board.toml",
            "sha256": _sha256(board_raw),
        },
        "image_load_base": f"0x{image_base:x}",
        "arm64_header": {
            "text_offset": f"0x{facts.arm64_text_offset:x}",
            "flags": f"0x{facts.arm64_image_flags:x}",
            "base_align": f"0x{facts.arm64_image_base_align:x}",
            "image_size_placeholder": f"0x{span_placeholder:x}",
        },
        "config": {
            "darwin_config_sha256": _sha256(darwin_header.encode("utf-8")),
        },
        "symbols": {
            "entry_offset": f"0x{entry_offset:x}",
            "stage1_offset": f"0x{stage1_offset:x}",
            "device_header_offset": f"0x{header_offset:x}",
            "static_file_size": len(chain),
            "static_span_end_offset": f"0x{span_end_offset:x}",
        },
        "chain": {
            "size": len(chain),
            "sha256": _sha256(chain),
        },
        "time_policy": (
            "deterministic: fixed 64-byte arm64 Image header, stable compile "
            "inputs, sorted JSON keys, no wall-clock timestamps or host paths"
        ),
    }
    metadata_bytes = (
        json.dumps(metadata, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")

    output.parent.mkdir(parents=True, exist_ok=True)
    tmp_out = Path(tempfile.mkdtemp(prefix=f".{output.name}.", dir=str(output.parent)))
    try:
        (tmp_out / "raphael_device_chain.bin").write_bytes(chain)
        (tmp_out / "raphael_device_chain.elf").write_bytes(elf)
        (tmp_out / "raphael_device_chain.json").write_bytes(metadata_bytes)
        output.mkdir(parents=True, exist_ok=True)
        for name in (
            "raphael_device_chain.bin",
            "raphael_device_chain.elf",
            "raphael_device_chain.json",
        ):
            os.replace(tmp_out / name, output / name)
    finally:
        shutil.rmtree(tmp_out, ignore_errors=True)
    return metadata


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--root", default=str(ROOT))
    parser.add_argument("--config-root", default=None)
    parser.add_argument(
        "--output",
        default=None,
        help="output directory (default: <root>/artifacts/boot-device)",
    )
    parser.add_argument(
        "--image-base",
        required=True,
        type=lambda s: int(s, 0),
        help="explicit arm64 Image load base (e.g. 0x80080000)",
    )
    parser.add_argument(
        "--ram-guard-timeout-s",
        type=int,
        default=None,
        help="arm debug RAM watchdog guard with this timeout in seconds (1..32)",
    )
    args = parser.parse_args(argv)
    root = Path(args.root).resolve()
    output = Path(args.output) if args.output else root / "artifacts" / "boot-device"
    try:
        metadata = build_chain(
            root,
            config_root=Path(args.config_root) if args.config_root else root,
            output=output,
            image_base=args.image_base,
            ram_guard_timeout_s=args.ram_guard_timeout_s,
        )
    except (DeviceBuildError, LAYOUT.DeviceLayoutError, OSError) as exc:
        print(f"boot/device/build: FAIL: {exc}", file=sys.stderr)
        return 1
    out_dir = output if output.is_absolute() else root / output
    print(
        f"device chain: {out_dir / 'raphael_device_chain.bin'} "
        f"({metadata['chain']['size']} bytes, sha256 {metadata['chain']['sha256']})"
    )
    print(
        f"entry offset {metadata['symbols']['entry_offset']}, "
        f"stage1 offset {metadata['symbols']['stage1_offset']}, "
        f"span end {metadata['symbols']['static_span_end_offset']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
