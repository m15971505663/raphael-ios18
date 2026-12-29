#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""ARM64e pointer-authentication instruction scanner/rewriter for iOS rootfs.

iOS 18 system binaries are arm64e (Mach-O cpusubtype ``0x80000002``).  A few
PAC instructions are encoded in the ARMv8.0 HINT space and execute as NOPs on
SM8150 (ARMv8.2-A, no FEAT_PAuth): ``PACIA1716``/``PACIBSP``/``AUTIBSP``/etc.
The remaining PAC/combined-branch instructions are undefined on non-PAuth
hardware and must be rewritten in place, keeping every Mach-O offset/layout
unchanged:

  RETAA/RETAB            -> RET
  ERETAA/ERETAB          -> ERET
  BRAA/BRAB/BRAAZ/BRABZ  -> BR Xn
  BLRAA/BLRAB/BLRAAZ/BLRABZ -> BLR Xn
  LDRAA/LDRAB            -> LDR (unsigned or pre-indexed) / LDUR
  PACIA/PACIB/...        -> NOP (all register and Z variants)
  XPACI/XPACD            -> NOP
  AUTIA/AUTIB/AUTDA/AUTDB -> NOP
  PACGA Xd, Xn, Xm       -> EOR Xd, Xn, Xm, ROR #13

Encodings were derived from the Arm Architecture Reference Manual for
A-profile (C3.1.10 pointer authentication instructions) and verified against
``llvm-mc -triple=aarch64 -mattr=+pauth`` (see tests/test_image_pacstrip.py).
Only sections carrying ``S_ATTR_PURE_INSTRUCTIONS`` or
``S_ATTR_SOME_INSTRUCTIONS`` are rewritten, excluding ``LC_DATA_IN_CODE``
ranges and non-ARM64 slices of fat binaries.  The original code signature is
invalidated by any rewrite; re-signing is handled separately
(``image/macho_sign.py``).
"""
from __future__ import annotations

import argparse
import array
import json
import os
import struct
import sys
from dataclasses import dataclass, field
from pathlib import Path

MH_MAGIC_64 = 0xFEEDFACF  # little-endian bytes cf fa ed fe -> <I value
MH_CIGAM_64 = 0xCFFAEDFE
FAT_MAGIC = 0xCAFEBABE
FAT_MAGIC_64 = 0xCAFEBABF
CPU_TYPE_ARM64 = 0x0100000C
CPU_TYPE_MASK_ABI64 = 0x01000000
LC_SEGMENT_64 = 0x19
LC_DATA_IN_CODE = 0x29

S_ATTR_PURE_INSTRUCTIONS = 0x80000000
S_ATTR_SOME_INSTRUCTIONS = 0x00000400
INSTRUCTION_ATTR_MASK = S_ATTR_PURE_INSTRUCTIONS | S_ATTR_SOME_INSTRUCTIONS

NOP = 0xD503201F
RET = 0xD65F03C0
ERET = 0xD69F03E0
BR_BASE = 0xD61F0000
BLR_BASE = 0xD63F0000
LDR_UNSIGNED_BASE = 0xF9400000
LDUR_BASE = 0xF8400000
LDR_PRE_INDEX_BASE = 0xF8400C00
EOR_ROR13_BASE = 0xCAC03400

RETAA_WORD = 0xD65F0BFF
RETAB_WORD = 0xD65F0FFF
ERETAA_WORD = 0xD69F0BFF
ERETAB_WORD = 0xD69F0FFF

BASIC_PAC_OPCODES = {
    0x00: "pacia",
    0x01: "pacib",
    0x02: "pacda",
    0x03: "pacdb",
    0x04: "autia",
    0x05: "autib",
    0x06: "autda",
    0x07: "autdb",
    0x08: "paciza",
    0x09: "pacizb",
    0x0A: "pacdza",
    0x0B: "pacdzb",
    0x0C: "autiza",
    0x0D: "autizb",
    0x0E: "autdza",
    0x0F: "autdzb",
    0x10: "xpaci",
    0x11: "xpacd",
}

# ARMv8.0 HINT-space PAC encodings: NOPs without FEAT_PAuth, left untouched.
HINT_SPACE_PAC = frozenset(
    {
        0xD503211F,  # pacia1716
        0xD503215F,  # pacib1716
        0xD503219F,  # autia1716
        0xD50321DF,  # autib1716
        0xD503231F,  # paciaz
        0xD503235F,  # pacibz
        0xD503239F,  # autiaz
        0xD50323DF,  # autibz
        0xD503233F,  # paciasp
        0xD503237F,  # pacibsp
        0xD50323BF,  # autiasp
        0xD50323FF,  # autibsp
    }
)


class PacStripError(ValueError):
    """A user-facing Mach-O/PAC rewrite failure."""


@dataclass
class PacStats:
    macho: bool = False
    arm64_slices: int = 0
    code_sections: int = 0
    code_bytes: int = 0
    instructions_scanned: int = 0
    rewritten: dict[str, int] = field(default_factory=dict)
    hint_space_untouched: int = 0
    unsupported: dict[str, int] = field(default_factory=dict)

    @property
    def total_rewritten(self) -> int:
        return sum(self.rewritten.values())

    def merge(self, other: "PacStats") -> None:
        self.macho = self.macho or other.macho
        self.arm64_slices += other.arm64_slices
        self.code_sections += other.code_sections
        self.code_bytes += other.code_bytes
        self.instructions_scanned += other.instructions_scanned
        self.hint_space_untouched += other.hint_space_untouched
        for key, value in other.rewritten.items():
            self.rewritten[key] = self.rewritten.get(key, 0) + value
        for key, value in other.unsupported.items():
            self.unsupported[key] = self.unsupported.get(key, 0) + value

    def to_dict(self) -> dict:
        return {
            "macho": self.macho,
            "arm64_slices": self.arm64_slices,
            "code_sections": self.code_sections,
            "code_bytes": self.code_bytes,
            "instructions_scanned": self.instructions_scanned,
            "rewritten": dict(sorted(self.rewritten.items())),
            "total_rewritten": self.total_rewritten,
            "hint_space_untouched": self.hint_space_untouched,
            "unsupported": dict(sorted(self.unsupported.items())),
        }


def _sign_extend(value: int, bits: int) -> int:
    sign = 1 << (bits - 1)
    return (value ^ sign) - sign


def _rewrite_ldraa(w: int, label: str, offset: int, stats: PacStats, *, strict: bool) -> tuple[int | None, str | None]:
    m_bit = (w >> 23) & 1
    mnemonic = "ldrab" if m_bit else "ldraa"
    imm9_high = (w >> 22) & 1
    imm_low = (w >> 12) & 0x1FF
    imm = _sign_extend((imm9_high << 9) | imm_low, 10) * 8
    writeback = (w >> 11) & 1
    rn = (w >> 5) & 0x1F
    rt = w & 0x1F
    if writeback:
        if -256 <= imm <= 248:
            new_word = LDR_PRE_INDEX_BASE | ((imm & 0x1FF) << 12) | (rn << 5) | rt
            return new_word, mnemonic
    else:
        if 0 <= imm <= 32760:
            new_word = LDR_UNSIGNED_BASE | (((imm >> 3) & 0xFFF) << 10) | (rn << 5) | rt
            return new_word, mnemonic
        if -256 <= imm <= -8:
            new_word = LDUR_BASE | ((imm & 0x1FF) << 12) | (rn << 5) | rt
            return new_word, mnemonic
    stats.unsupported[f"{mnemonic}_offset_{imm}"] = (
        stats.unsupported.get(f"{mnemonic}_offset_{imm}", 0) + 1
    )
    if strict:
        raise PacStripError(
            f"{label}: {mnemonic} offset {imm} (writeback={bool(writeback)}) at file offset "
            f"{offset:#x} has no direct non-PAuth replacement"
        )
    return None, mnemonic


def _rewrite_word(w: int, label: str, offset: int, stats: PacStats, *, strict: bool) -> int | None:
    if w == RETAA_WORD:
        stats.rewritten["retaa"] = stats.rewritten.get("retaa", 0) + 1
        return RET
    if w == RETAB_WORD:
        stats.rewritten["retab"] = stats.rewritten.get("retab", 0) + 1
        return RET
    if w == ERETAA_WORD:
        stats.rewritten["eretaa"] = stats.rewritten.get("eretaa", 0) + 1
        return ERET
    if w == ERETAB_WORD:
        stats.rewritten["eretab"] = stats.rewritten.get("eretab", 0) + 1
        return ERET
    # Combined branch-with-auth forms.
    masked = w & 0xFFFFF800
    if masked == 0xD71F0800:  # BRAA/BRAB Xn, Xm
        rn = (w >> 5) & 0x1F
        key = "brab" if (w >> 10) & 1 else "braa"
        stats.rewritten[key] = stats.rewritten.get(key, 0) + 1
        return BR_BASE | (rn << 5)
    if masked == 0xD61F0800 and (w & 0x1F) == 0x1F:  # BRAAZ/BRABZ Xn
        rn = (w >> 5) & 0x1F
        key = "brabz" if (w >> 10) & 1 else "braaz"
        stats.rewritten[key] = stats.rewritten.get(key, 0) + 1
        return BR_BASE | (rn << 5)
    if masked == 0xD73F0800:  # BLRAA/BLRAB Xn, Xm
        rn = (w >> 5) & 0x1F
        key = "blrab" if (w >> 10) & 1 else "blraa"
        stats.rewritten[key] = stats.rewritten.get(key, 0) + 1
        return BLR_BASE | (rn << 5)
    if masked == 0xD63F0800 and (w & 0x1F) == 0x1F:  # BLRAAZ/BLRABZ Xn
        rn = (w >> 5) & 0x1F
        key = "blrabz" if (w >> 10) & 1 else "blraaz"
        stats.rewritten[key] = stats.rewritten.get(key, 0) + 1
        return BLR_BASE | (rn << 5)
    # LDRAA/LDRAB (imm10<<3 offset, optional pre-index writeback).
    if (w & 0xFF200400) == 0xF8200400:
        new_word, mnemonic = _rewrite_ldraa(w, label, offset, stats, strict=strict)
        if new_word is not None:
            stats.rewritten[mnemonic] = stats.rewritten.get(mnemonic, 0) + 1
            return new_word
        return None
    # Basic PAC/AUT/XPAC group (high halfword 0xDAC1, opcode bits 15:10).
    if (w >> 16) == 0xDAC1:
        opcode = (w >> 10) & 0x3F
        name = BASIC_PAC_OPCODES.get(opcode)
        if name is not None:
            if opcode >= 0x08 and ((w >> 5) & 0x1F) != 0x1F:
                return None
            stats.rewritten[name] = stats.rewritten.get(name, 0) + 1
            return NOP
    # PACGA Xd, Xn, Xm -> EOR Xd, Xn, Xm, ROR #13.
    if (w & 0xFFE0FC00) == 0x9AC03000:
        stats.rewritten["pacga"] = stats.rewritten.get("pacga", 0) + 1
        regs = w & 0x001F03FF
        return EOR_ROR13_BASE | regs
    if w in HINT_SPACE_PAC:
        stats.hint_space_untouched += 1
    return None


def macho_contains_filetype(data: bytes, filetype: int) -> bool:
    """Return True when any thin/fat Mach-O slice has the given filetype."""
    if len(data) < 4:
        return False
    try:
        slices = _iter_slices(data)
    except PacStripError:
        return False
    for offset, _size, _cputype, _cpusubtype in slices:
        if offset + 16 > len(data):
            continue
        magic_le = struct.unpack_from("<I", data, offset)[0]
        if magic_le == MH_MAGIC_64:
            value = struct.unpack_from("<I", data, offset + 12)[0]
        elif magic_le == MH_CIGAM_64:
            value = struct.unpack_from(">I", data, offset + 12)[0]
        else:
            continue
        if value == filetype:
            return True
    return False


def _iter_slices(data: bytes) -> list[tuple[int, int, int, int]]:
    """Return list of (offset, size, cputype, cpusubtype) for thin/fat Mach-O."""
    if len(data) < 4:
        return []
    (magic_le,) = struct.unpack_from("<I", data, 0)
    if magic_le == MH_MAGIC_64:
        if len(data) < 32:
            raise PacStripError("truncated Mach-O header")
        cputype, cpusubtype = struct.unpack_from("<II", data, 4)
        return [(0, len(data), cputype, cpusubtype)]
    if magic_le == MH_CIGAM_64:
        if len(data) < 32:
            raise PacStripError("truncated big-endian Mach-O header")
        cputype, cpusubtype = struct.unpack_from(">II", data, 4)
        return [(0, len(data), cputype, cpusubtype)]
    (fat_be,) = struct.unpack_from(">I", data, 0)
    if fat_be in (FAT_MAGIC, FAT_MAGIC_64):
        if len(data) < 8:
            raise PacStripError("truncated fat Mach-O header")
        nfat = struct.unpack_from(">I", data, 4)[0]
        if nfat == 0 or nfat > 64:
            raise PacStripError("invalid fat Mach-O slice count")
        entry_size = 32 if fat_be == FAT_MAGIC_64 else 20
        table_end = 8 + nfat * entry_size
        if table_end > len(data):
            raise PacStripError("truncated fat Mach-O arch table")
        slices = []
        for index in range(nfat):
            base = 8 + index * entry_size
            if fat_be == FAT_MAGIC_64:
                cputype, cpusubtype, offset, size, _align, _res = struct.unpack_from(
                    ">IIQQII", data, base
                )
            else:
                cputype, cpusubtype, offset, size, _align = struct.unpack_from(
                    ">IIIII", data, base
                )
            if offset + size > len(data) or size == 0:
                raise PacStripError("fat Mach-O slice out of range")
            slices.append((offset, size, cputype, cpusubtype))
        return slices
    return []


@dataclass
class _SliceLayout:
    offset: int
    size: int
    data_in_code: list[tuple[int, int]]
    sections: list[tuple[int, int]]  # absolute slice-relative file offsets


def _parse_slice_layout(data: bytes, slice_offset: int, slice_size: int, label: str) -> _SliceLayout:
    if slice_size < 32:
        raise PacStripError(f"{label}: truncated Mach-O slice")
    base = slice_offset
    (magic_le,) = struct.unpack_from("<I", data, base)
    if magic_le == MH_CIGAM_64:
        endian = ">"
    elif magic_le == MH_MAGIC_64:
        endian = "<"
    else:
        raise PacStripError(f"{label}: unsupported Mach-O slice magic")
    ncmds, sizeofcmds = struct.unpack_from(endian + "II", data, base + 16)
    if 32 + sizeofcmds > slice_size:
        raise PacStripError(f"{label}: Mach-O load commands exceed slice size")
    sections: list[tuple[int, int]] = []
    data_in_code: list[tuple[int, int]] = []
    text_fileoff = None
    text_filesize = None
    cursor = base + 32
    end = cursor + sizeofcmds
    for _ in range(ncmds):
        if cursor + 8 > end:
            raise PacStripError(f"{label}: truncated Mach-O load command")
        cmd, cmdsize = struct.unpack_from(endian + "II", data, cursor)
        if cmdsize < 8 or cursor + cmdsize > end:
            raise PacStripError(f"{label}: invalid Mach-O load command size")
        if cmd == LC_SEGMENT_64:
            if cmdsize < 72:
                raise PacStripError(f"{label}: truncated LC_SEGMENT_64")
            segname = data[cursor + 8: cursor + 24].split(b"\0", 1)[0].decode(
                "ascii", errors="replace"
            )
            fileoff, filesize = struct.unpack_from(endian + "QQ", data, cursor + 40)
            nsects = struct.unpack_from(endian + "I", data, cursor + 64)[0]
            if 72 + nsects * 80 > cmdsize:
                raise PacStripError(f"{label}: segment section table exceeds command")
            if segname == "__TEXT":
                text_fileoff = fileoff
                text_filesize = filesize
            sec_cursor = cursor + 72
            for _sec in range(nsects):
                sec_size = struct.unpack_from(endian + "Q", data, sec_cursor + 40)[0]
                sec_offset = struct.unpack_from(endian + "I", data, sec_cursor + 48)[0]
                flags = struct.unpack_from(endian + "I", data, sec_cursor + 64)[0]
                if flags & INSTRUCTION_ATTR_MASK and sec_size > 0:
                    if sec_offset + sec_size > slice_size:
                        raise PacStripError(f"{label}: instruction section exceeds slice")
                    sections.append((sec_offset, sec_size))
                sec_cursor += 80
        elif cmd == LC_DATA_IN_CODE:
            if cmdsize < 16:
                raise PacStripError(f"{label}: truncated LC_DATA_IN_CODE")
            dataoff, datasize = struct.unpack_from(endian + "II", data, cursor + 8)
            if datasize and dataoff + datasize > slice_size:
                raise PacStripError(f"{label}: LC_DATA_IN_CODE exceeds slice")
            for index in range(datasize // 8):
                entry_offset, entry_len, _kind = struct.unpack_from(
                    endian + "IHH",
                    data,
                    slice_offset + dataoff + index * 8,
                )
                # Treat offsets as file offsets either relative to the slice or
                # relative to the __TEXT segment; skip both interpretations.
                bases = {0}
                if text_fileoff is not None:
                    bases.add(text_fileoff)
                for base_off in bases:
                    start = base_off + entry_offset
                    data_in_code.append((start, start + max(entry_len, 1)))
        cursor += cmdsize
    return _SliceLayout(
        offset=slice_offset,
        size=slice_size,
        data_in_code=data_in_code,
        sections=sections,
    )


def _in_any_range(pos: int, ranges: list[tuple[int, int]]) -> bool:
    for start, end in ranges:
        if start <= pos < end:
            return True
    return False


def rewrite_macho_bytes(
    data: bytes, *, label: str = "<bytes>", strict: bool = True, in_place: bool = True
) -> tuple[bytes, PacStats]:
    """Scan/rewrite PAC instructions in a thin or fat Mach-O byte buffer."""
    stats = PacStats()
    slices = _iter_slices(data)
    if not slices:
        return data, stats
    stats.macho = True
    output = bytearray(data) if in_place else None
    for slice_offset, slice_size, cputype, _cpusubtype in slices:
        if cputype != CPU_TYPE_ARM64:
            continue
        stats.arm64_slices += 1
        layout = _parse_slice_layout(data, slice_offset, slice_size, label)
        for sec_offset, sec_size in layout.sections:
            abs_offset = slice_offset + sec_offset
            raw = bytes(data[abs_offset: abs_offset + sec_size])
            words = array.array("I")
            words.frombytes(raw)
            if sys.byteorder != "little":
                words.byteswap()
            rewritten_any = False
            stats.code_sections += 1
            stats.code_bytes += sec_size
            for index, word in enumerate(words):
                stats.instructions_scanned += 1
                word_offset = sec_offset + index * 4
                if layout.data_in_code and _in_any_range(
                    word_offset, layout.data_in_code
                ):
                    continue
                high_byte = word >> 24
                if high_byte not in (0xD5, 0xD6, 0xD7, 0xDA, 0xF8, 0x9A):
                    continue
                new_word = _rewrite_word(
                    word,
                    label,
                    slice_offset + word_offset,
                    stats,
                    strict=strict,
                )
                if new_word is not None and new_word != word:
                    if output is not None:
                        words[index] = new_word
                    rewritten_any = True
            if rewritten_any and output is not None:
                if sys.byteorder != "little":
                    words.byteswap()
                output[abs_offset: abs_offset + sec_size] = words.tobytes()
                if sys.byteorder != "little":
                    words.byteswap()
    result = bytes(output) if output is not None else data
    return result, stats


def scan_macho_bytes(data: bytes, *, label: str = "<bytes>") -> PacStats:
    _, stats = rewrite_macho_bytes(data, label=label, strict=False, in_place=False)
    return stats


def scan_file(path: Path) -> PacStats:
    return scan_macho_bytes(Path(path).read_bytes(), label=str(path))


def strip_file(input_path: Path, output_path: Path | None = None) -> tuple[PacStats, bool]:
    """Rewrite a Mach-O file in place (or to output_path). Returns (stats, changed)."""
    input_path = Path(input_path)
    original = input_path.read_bytes()
    rewritten, stats = rewrite_macho_bytes(original, label=str(input_path), strict=True)
    changed = rewritten != original
    if not changed:
        if output_path is not None and Path(output_path) != input_path:
            Path(output_path).write_bytes(original)
        return stats, False
    target = Path(output_path) if output_path is not None else input_path
    if target.resolve() == input_path.resolve():
        mode = input_path.stat().st_mode & 0o7777
        tmp = input_path.with_name(input_path.name + ".pacstrip.tmp")
        try:
            tmp.write_bytes(rewritten)
            os.chmod(tmp, mode)
            os.replace(tmp, input_path)
        finally:
            try:
                tmp.unlink()
            except FileNotFoundError:
                pass
    else:
        target.write_bytes(rewritten)
    return stats, True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Scan or rewrite non-NOP-space ARM64e PAC instructions in Mach-O files."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    scan_p = sub.add_parser("scan")
    scan_p.add_argument("files", nargs="+")
    scan_p.add_argument("--json", action="store_true")
    strip_p = sub.add_parser("strip")
    strip_p.add_argument("--input", required=True)
    strip_p.add_argument("--output", default=None)
    strip_p.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.command == "scan":
            totals = PacStats()
            for item in args.files:
                stats = scan_file(Path(item))
                if args.json:
                    print(json.dumps({"file": item, **stats.to_dict()}, sort_keys=True))
                else:
                    print(
                        f"{item}: macho={stats.macho} rewritten={stats.total_rewritten} "
                        f"hint_space={stats.hint_space_untouched} "
                        f"unsupported={sum(stats.unsupported.values())}"
                    )
                totals.merge(stats)
            if args.json:
                print(json.dumps({"total": totals.to_dict()}, sort_keys=True))
            return 0 if sum(totals.unsupported.values()) == 0 else 1
        stats, changed = strip_file(Path(args.input), Path(args.output) if args.output else None)
        if args.json:
            print(json.dumps({"changed": changed, **stats.to_dict()}, sort_keys=True))
        else:
            print(
                f"{args.input}: changed={str(changed).lower()} "
                f"rewritten={stats.total_rewritten}"
            )
        return 0
    except (PacStripError, OSError) as exc:
        print(f"pacstrip: FAIL: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
