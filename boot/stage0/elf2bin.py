#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Deterministic ELF64 AArch64 loadable-section -> raw binary extractor.

Fallback for boot/stage0/build.sh so the build does not depend on an objcopy
binary: Ubuntu runners may lack llvm-objcopy, and the x86_64 GNU objcopy cannot
recognize AArch64 ELF input. This tool reads the ELF section table directly
(standard library only), copies SHF_ALLOC non-NOBITS sections at their sh_addr
into a zero-filled image (first section address = base), and refuses malformed,
wrong-architecture, truncated, empty or overlapping input instead of silently
producing a bad binary. Output matches `llvm-objcopy -O binary` for the stage0
linked image.
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

ELF_HEADER_SIZE = 64
SECTION_HEADER_SIZE = 64
ELF_MAGIC = b"\x7fELF"
ELFCLASS64 = 2
ELFDATA2LSB = 1
EV_CURRENT = 1
ET_EXEC = 2
EM_AARCH64 = 183
SHT_NOBITS = 8
SHF_ALLOC = 0x2


class Elf2BinError(Exception):
    """Invalid or unsupported ELF input."""


def loadable_image(elf: bytes) -> bytes:
    if len(elf) < ELF_HEADER_SIZE:
        raise Elf2BinError("truncated ELF header")
    if elf[:4] != ELF_MAGIC:
        raise Elf2BinError("missing ELF magic")
    if elf[4] != ELFCLASS64 or elf[5] != ELFDATA2LSB or elf[6] != EV_CURRENT:
        raise Elf2BinError("expected ELF64 little-endian version 1")
    (
        e_type,
        e_machine,
        e_version,
        _e_entry,
        _e_phoff,
        e_shoff,
        _e_flags,
        e_ehsize,
        _e_phentsize,
        _e_phnum,
        e_shentsize,
        e_shnum,
        _e_shstrndx,
    ) = struct.unpack_from("<HHIQQQIHHHHHH", elf, 16)
    if e_type != ET_EXEC:
        raise Elf2BinError(f"expected ET_EXEC, got e_type={e_type}")
    if e_machine != EM_AARCH64:
        raise Elf2BinError(f"expected EM_AARCH64, got e_machine={e_machine}")
    if e_version != EV_CURRENT:
        raise Elf2BinError(f"unsupported ELF version {e_version}")
    if e_ehsize != ELF_HEADER_SIZE:
        raise Elf2BinError(f"unexpected ELF header size {e_ehsize}")
    if e_shentsize != SECTION_HEADER_SIZE or e_shnum == 0:
        raise Elf2BinError("missing or unsupported section header table")
    if e_shoff == 0 or e_shoff + e_shnum * e_shentsize > len(elf):
        raise Elf2BinError("section header table outside file")

    sections: list[tuple[int, int, int, int]] = []
    for index in range(e_shnum):
        offset = e_shoff + index * e_shentsize
        (
            _sh_name,
            sh_type,
            sh_flags,
            sh_addr,
            sh_offset,
            sh_size,
            _sh_link,
            _sh_info,
            _sh_addralign,
            _sh_entsize,
        ) = struct.unpack_from("<IIQQQQIIQQ", elf, offset)
        if (sh_flags & SHF_ALLOC) == 0 or sh_type == SHT_NOBITS or sh_size == 0:
            continue
        if sh_offset > len(elf) or sh_size > len(elf) - sh_offset:
            raise Elf2BinError(f"section {index} outside file")
        if sh_addr + sh_size > (1 << 64):
            raise Elf2BinError(f"section {index} address overflow")
        sections.append((sh_addr, sh_offset, sh_size, index))
    if not sections:
        raise Elf2BinError("no loadable sections with contents")

    sections.sort(key=lambda item: (item[0], item[3]))
    base = sections[0][0]
    end = base
    for address, _offset, size, index in sections:
        if address < end:
            raise Elf2BinError(f"loadable section {index} overlaps previous section")
        end = address + size
    image = bytearray(end - base)
    for address, offset, size, _index in sections:
        start = address - base
        image[start:start + size] = elf[offset:offset + size]
    if not image:
        raise Elf2BinError("empty loadable image")
    return bytes(image)


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(
            "usage: elf2bin.py <input.elf> <output.bin>",
            file=sys.stderr,
        )
        return 2
    input_path = Path(argv[1])
    output_path = Path(argv[2])
    try:
        image = loadable_image(input_path.read_bytes())
    except (OSError, Elf2BinError) as exc:
        print(f"boot/stage0/elf2bin: {exc}", file=sys.stderr)
        return 1
    try:
        output_path.write_bytes(image)
    except OSError as exc:
        print(f"boot/stage0/elf2bin: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
