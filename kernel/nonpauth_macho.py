#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Rewrite non-HINT arm64e PAC instructions in kernel.macho for non-PAuth CPUs.

Precompiled arm64e archive members linked into the XNU kernel (for example
InstrProfiling in libfirehose_kernel.a and closed-source libcc_kext.a) still
contain pointer-authentication instructions even when XNU sources and external
driver modules are built with -fno-ptrauth-*. On SM8150 (Cortex-A76, ARMv8.2,
no FEAT_PAuth) non-HINT PAC instructions (RETAA/RETAB, BRAA/BLRAA, PACIA/...) are
undefined and trap with EC=0. On non-PAuth hardware the pointer authentication
model is the identity (sign/auth round-trip is identity), so these instructions
are translated in place to fixed-width 4-byte equivalents (ret/blr/br/mov or
add Xd, SP, #0 for SP source operands) inside executable sections only. Layout,
offsets and relocations are unchanged, and a fail-closed scan rejects any
remaining non-HINT PAC instruction before the manifest hashes the kernel.
"""
from __future__ import annotations

import argparse
import json
import os
import struct
import sys
import tempfile
from pathlib import Path

MACHO_MAGIC_64_LE = b"\xcf\xfa\xed\xfe"
LC_SEGMENT_64 = 0x19
S_ATTR_PURE_INSTRUCTIONS = 0x80000000
S_ATTR_SOME_INSTRUCTIONS = 0x00000400
INSTRUCTION_FLAGS_MASK = S_ATTR_PURE_INSTRUCTIONS | S_ATTR_SOME_INSTRUCTIONS

RETAB_WORD = 0xD65F0FFF
RETAA_WORD = 0xD65F0BFF
RET_WORD = 0xD65F03C0


def translate_word(w: int) -> tuple[int, str] | None:
    """Return (replacement_word, category) or None if w needs no translation."""
    if w in (RETAB_WORD, RETAA_WORD):
        return RET_WORD, "ret_auth_to_ret"
    if (w & 0xFFFFFC00) in (0xD73F0800, 0xD73F0C00):
        return 0xD63F0000 | (w & 0x000003E0), "blra_to_blr"
    if (w & 0xFFFFFC1F) in (0xD63F081F, 0xD63F0C1F):
        return 0xD63F0000 | (w & 0x000003E0), "blraz_to_blr"
    if (w & 0xFFFFFC00) in (0xD71F0800, 0xD71F0C00):
        return 0xD61F0000 | (w & 0x000003E0), "bra_to_br"
    if (w & 0xFFFFFC1F) in (0xD61F081F, 0xD61F0C1F):
        return 0xD61F0000 | (w & 0x000003E0), "braz_to_br"
    if (w & 0xFFFFFC00) in (0xDAC10000, 0xDAC10400, 0xDAC11000, 0xDAC11400):
        rd = w & 0x1F
        rn = (w >> 5) & 0x1F
        if rn == 31:
            return 0x910003E0 | rd, "ptrauth_sp_to_add"
        return 0xAA0003E0 | (rn << 16) | rd, "ptrauth_to_mov"
    return None


def iter_instruction_ranges(macho: bytes) -> list[tuple[str, int, int]]:
    """Return [(section_name, file_offset, size)] for executable sections."""
    if len(macho) < 32 or macho[:4] != MACHO_MAGIC_64_LE:
        raise ValueError("not a 64-bit little-endian Mach-O (bad magic or truncated header)")
    ncmds = struct.unpack_from("<I", macho, 16)[0]
    ranges: list[tuple[str, int, int]] = []
    off = 32
    for _ in range(ncmds):
        if off + 8 > len(macho):
            raise ValueError(f"load command header out of bounds at offset {off}")
        cmd, cmdsize = struct.unpack_from("<II", macho, off)
        if cmdsize < 8 or off + cmdsize > len(macho):
            raise ValueError(f"invalid load command size {cmdsize} at offset {off}")
        if cmd == LC_SEGMENT_64:
            if cmdsize < 72:
                raise ValueError(f"LC_SEGMENT_64 too small ({cmdsize}) at offset {off}")
            nsects = struct.unpack_from("<I", macho, off + 64)[0]
            if off + 72 + nsects * 80 > off + cmdsize:
                raise ValueError(f"sections overrun LC_SEGMENT_64 cmdsize at offset {off}")
            for index in range(nsects):
                s_off = off + 72 + index * 80
                name = macho[s_off : s_off + 16].split(b"\0", 1)[0].decode("utf-8", errors="replace")
                size = struct.unpack_from("<Q", macho, s_off + 40)[0]
                offset = struct.unpack_from("<I", macho, s_off + 48)[0]
                flags = struct.unpack_from("<I", macho, s_off + 64)[0]
                if flags & INSTRUCTION_FLAGS_MASK and size > 0:
                    if size % 4 != 0:
                        raise ValueError(f"executable section {name} size {size} is not 4-byte aligned")
                    if offset + size > len(macho):
                        raise ValueError(
                            f"executable section {name} range [{offset}, {offset + size}) "
                            f"exceeds file size {len(macho)}"
                        )
                    ranges.append((name, offset, size))
        off += cmdsize
    return ranges


def find_auth_words(data: bytes) -> list[tuple[int, int]]:
    """Return [(file_offset, word)] of untranslated non-HINT PAC words in code."""
    residual: list[tuple[int, int]] = []
    for _name, offset, size in iter_instruction_ranges(data):
        for pos in range(offset, offset + size, 4):
            w = struct.unpack_from("<I", data, pos)[0]
            if translate_word(w) is not None:
                residual.append((pos, w))
    return residual


def patch_kernel_macho_bytes(data: bytes) -> tuple[bytes, dict]:
    """Translate all non-HINT PAC words in executable sections, fail-closed."""
    patched = bytearray(data)
    counts: dict[str, int] = {}
    for _name, offset, size in iter_instruction_ranges(data):
        for pos in range(offset, offset + size, 4):
            w = struct.unpack_from("<I", patched, pos)[0]
            result = translate_word(w)
            if result is not None:
                new_word, category = result
                struct.pack_into("<I", patched, pos, new_word)
                counts[category] = counts.get(category, 0) + 1
    result_bytes = bytes(patched)
    residual = find_auth_words(result_bytes)
    if residual:
        raise RuntimeError(f"residual PAC instructions after translation: {residual[:10]!r}")
    report = {"total_patched": sum(counts.values()), "counts": dict(sorted(counts.items()))}
    return result_bytes, report


def validate_kernel_yml_patch_step(text: str) -> list[str]:
    """Validate that kernel.yml applies nonpauth_macho.py before manifest build."""
    errors: list[str] = []
    lines = text.splitlines()
    apply_lines = [
        i for i, line in enumerate(lines)
        if "nonpauth_macho.py" in line and "apply" in line
    ]
    cp_lines = [
        i for i, line in enumerate(lines)
        if "out/kernel.macho" in line and ("cp " in line or "kernel.release.raphael" in line)
    ]
    manifest_lines = [
        i for i, line in enumerate(lines)
        if "kernel/manifest.py build" in line
    ]
    if not apply_lines:
        errors.append("kernel.yml does not invoke nonpauth_macho.py apply")
        return errors
    if not cp_lines:
        errors.append("kernel.yml does not copy/generate out/kernel.macho")
    if not manifest_lines:
        errors.append("kernel.yml does not run kernel/manifest.py build")

    for idx in apply_lines:
        line = lines[idx]
        if not _has_input_kernel_macho(line):
            errors.append(f"nonpauth_macho.py apply at line {idx + 1} lacks --input out/kernel.macho")

    if cp_lines and manifest_lines:
        first_apply = apply_lines[0]
        if max(cp_lines) > first_apply:
            errors.append("nonpauth_macho.py apply must run after out/kernel.macho is generated")
        if first_apply > manifest_lines[0]:
            errors.append("nonpauth_macho.py apply must run before python3 kernel/manifest.py build")
    return errors


def _has_input_kernel_macho(line: str) -> bool:
    tokens = line.replace("\n", " ").split()
    for i, token in enumerate(tokens):
        if token == "--input" and i + 1 < len(tokens) and tokens[i + 1] == "out/kernel.macho":
            return True
    return False


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = ""
    try:
        with tempfile.NamedTemporaryFile(dir=str(path.parent), prefix=".nonpauth-", delete=False) as tmp:
            tmp_name = tmp.name
            tmp.write(data)
        os.replace(tmp_name, path)
    finally:
        if tmp_name and os.path.exists(tmp_name):
            os.unlink(tmp_name)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)

    p_apply = sub.add_parser("apply", help="translate non-HINT PAC instructions in a kernel Mach-O")
    p_apply.add_argument("--input", required=True)
    p_apply.add_argument("--output", required=True)

    p_check = sub.add_parser("check", help="fail if non-HINT PAC instructions remain in code")
    p_check.add_argument("--input", required=True)

    args = parser.parse_args(argv)
    if args.command == "apply":
        try:
            data = Path(args.input).read_bytes()
            patched, report = patch_kernel_macho_bytes(data)
            _write_atomic(Path(args.output), patched)
        except Exception as exc:  # noqa: BLE001 - CLI boundary reports any failure to stderr
            print(f"nonpauth_macho apply: error: {exc}", file=sys.stderr)
            return 1
        print(json.dumps({"ok": True, **report}, sort_keys=True))
        return 0

    try:
        residual = find_auth_words(Path(args.input).read_bytes())
    except Exception as exc:  # noqa: BLE001 - CLI boundary reports any failure to stderr
        print(f"nonpauth_macho check: error: {exc}", file=sys.stderr)
        return 1
    if residual:
        formatted = ", ".join(f"0x{off:x}:0x{word:08x}" for off, word in residual[:20])
        print(
            f"nonpauth_macho check: {len(residual)} residual non-PAuth PAC instruction(s): {formatted}",
            file=sys.stderr,
        )
        return 1
    print(json.dumps({"ok": True, "residual": 0}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
