# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host tests for image/pacstrip.py and image/macho_sign.py.

These tests catch:
  - wrong ARM64e PAC instruction decoding/masks, wrong target register
    extraction, incorrect LDRAA->LDR/LDUR mapping, or failure to leave HINT
    space PAC instructions / data-in-code / non-code sections untouched;
  - silent acceptance of unsupported LDRAA offsets instead of explicit errors;
  - non-idempotent rewrites, malformed Mach-O acceptance, fat binary slice
    corruption, or in-place mode changes;
  - ldid signing argument/entitlement preservation bugs, missing signature
    verification, or leaking paths/secrets in diagnostics.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import shutil
import stat
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACSTRIP = ROOT / "image" / "pacstrip.py"
MACHO_SIGN = ROOT / "image" / "macho_sign.py"


def _load(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


pacstrip = _load("raphael_image_pacstrip_tests", PACSTRIP)
macho_sign = _load("raphael_image_macho_sign_tests", MACHO_SIGN)

CPU_ARM64 = 0x0100000C
CPU_X86_64 = 0x01000007


def _make_section(name: bytes, segname: bytes, offset: int, size: int, flags: int) -> bytes:
    out = bytearray(80)
    out[0:16] = name.ljust(16, b"\0")
    out[16:32] = segname.ljust(16, b"\0")
    struct.pack_into("<QQ", out, 32, 0x100000000, size)
    struct.pack_into("<I", out, 48, offset)
    struct.pack_into("<I", out, 56, 0)  # reloff
    struct.pack_into("<I", out, 60, 0)  # nreloc
    struct.pack_into("<I", out, 64, flags)
    return bytes(out)


def _segment_cmd(segname: bytes, fileoff: int, filesize: int, sections: list[bytes]) -> bytes:
    cmdsize = 72 + 80 * len(sections)
    out = bytearray(cmdsize)
    struct.pack_into("<II", out, 0, 0x19, cmdsize)
    out[8:24] = segname.ljust(16, b"\0")
    struct.pack_into("<QQQQ", out, 24, 0x100000000, 0x1000000, fileoff, filesize)
    struct.pack_into("<II", out, 56, 7, 7)
    struct.pack_into("<II", out, 64, len(sections), 0)
    for index, sec in enumerate(sections):
        out[72 + index * 80: 72 + (index + 1) * 80] = sec
    return bytes(out)


def _make_macho(
    code_words: list[int],
    *,
    extra_sections: list[tuple[bytes, bytes, bytes, int]] | None = None,
    data_in_code: list[tuple[int, int, int]] | None = None,
    cputype: int = CPU_ARM64,
    cpusubtype: int = 0x80000002,
    with_signature: bool = True,
) -> bytes:
    code_offset = 0x1000
    code = b"".join(struct.pack("<I", w) for w in code_words)
    blob = bytearray(code_offset)
    cmds: list[bytes] = []
    sections: list[bytes] = [
        _make_section(b"__text", b"__TEXT", code_offset, len(code), 0x80000400)
    ]
    # Optional non-code data section inside __TEXT.
    section_data = bytearray()
    data_offset = code_offset + len(code)
    if extra_sections:
        for sectname, segname, raw, flags in extra_sections:
            off = data_offset + len(section_data)
            sections.append(_make_section(sectname, segname, off, len(raw), flags))
            section_data += raw
    signature_offset = data_offset + len(section_data)
    signature_blob = b"\xfa\xde\x0c\xc0" + b"\0" * 12
    if with_signature:
        section_data += signature_blob
    text_cmd = _segment_cmd(b"__TEXT", 0, code_offset + len(code) + len(section_data), sections)
    cmds.append(text_cmd)
    if data_in_code:
        dic_off = signature_offset + (len(signature_blob) if with_signature else 0)
        dic = b"".join(struct.pack("<IHH", o, l, k) for o, l, k in data_in_code)
        cmd = struct.pack("<IIII", 0x29, 16, dic_off, len(dic))
        cmds.append(cmd)
        section_data += dic
        # rebuild __TEXT filesize to include data_in_code
        text_cmd = _segment_cmd(
            b"__TEXT", 0, code_offset + len(code) + len(section_data), sections
        )
        cmds[0] = text_cmd
    if with_signature:
        cmd = struct.pack("<IIII", 0x1D, 16, signature_offset, len(signature_blob))
        cmds.append(cmd)
    sizeofcmds = sum(len(c) for c in cmds)
    header = struct.pack(
        "<IIIIIIII",
        0xFEEDFACF,
        cputype,
        cpusubtype,
        2,
        len(cmds),
        sizeofcmds,
        0x200085,
        0,
    )
    payload = header + b"".join(cmds)
    assert len(payload) <= code_offset
    blob[:len(payload)] = payload
    blob[code_offset: code_offset + len(code)] = code
    end = data_offset
    blob[end: end + len(section_data)] = section_data
    return bytes(blob)


def _make_fat(slices: list[tuple[int, int, bytes]]) -> bytes:
    nfat = len(slices)
    header = struct.pack(">II", 0xCAFEBABE, nfat)
    entry_size = 20
    cursor = 8 + nfat * entry_size
    table = bytearray()
    body = bytearray()
    for cputype, cpusubtype, data in slices:
        offset = (cursor + len(body) + 0xFFF) & ~0xFFF
        pad = offset - (cursor + len(body))
        body += b"\0" * pad
        table += struct.pack(">IIIII", cputype, cpusubtype, offset, len(data), 12)
        body += data
    out = bytearray(header + table + body)
    # Fix up by rebuilding because body offset includes header+table.
    return bytes(out)


# Instruction encodings derived from Arm ARM via llvm-mc (see tests).
CODE_WORDS = [
    0xD503237F,  # pacibsp (HINT space, untouched)
    0xD65F0FFF,  # retab -> ret
    0xD65F0BFF,  # retaa -> ret
    0xD69F0BFF,  # eretaa -> eret
    0xD71F0928,  # braa x9, x8 -> br x9
    0xD71F0D4B,  # brab x10, x11 -> br x10
    0xD61F093F,  # braaz x9 -> br x9
    0xD73F0928,  # blraa x9, x8 -> blr x9
    0xD63F095F,  # blraaz x10 -> blr x10
    0xD73F0D4B,  # blrab x10, x11 -> blr x10
    0xF8202509,  # ldraa x9,[x8,#16] -> ldr x9,[x8,#16]
    0xF83FF509,  # ldraa x9,[x8,#4088] -> ldr x9,[x8,#4088]
    0xF87E0509,  # ldraa x9,[x8,#-256] -> ldur x9,[x8,#-256]
    0xF8201D09,  # ldraa x9,[x8,#8]! -> ldr x9,[x8,#8]!
    0xF87FED09,  # ldraa x9,[x8,#-16]! -> ldr x9,[x8,#-16]!
    0xDAC10109,  # pacia x9,x8 -> nop
    0xDAC123E9,  # paciza x9 -> nop
    0xDAC143E9,  # xpaci x9 -> nop
    0x9ACA3109,  # pacga x9,x8,x10 -> eor x9,x8,x10,ror #13
    0x91000000,  # add x0, x0, #0 (unchanged)
]

EXPECTED_WORDS = {
    0xD65F0FFF: 0xD65F03C0,
    0xD65F0BFF: 0xD65F03C0,
    0xD69F0BFF: 0xD69F03E0,
    0xD71F0928: 0xD61F0120,
    0xD71F0D4B: 0xD61F0140,
    0xD61F093F: 0xD61F0120,
    0xD73F0928: 0xD63F0120,
    0xD63F095F: 0xD63F0140,
    0xD73F0D4B: 0xD63F0140,
    0xF8202509: 0xF9400909,
    0xF83FF509: 0xF947FD09,
    0xF87E0509: 0xF8500109,
    0xF8201D09: 0xF8408D09,
    0xF87FED09: 0xF85F0D09,
    0xDAC10109: 0xD503201F,
    0xDAC123E9: 0xD503201F,
    0xDAC143E9: 0xD503201F,
    0x9ACA3109: 0xCACA3509,
    0xD503237F: 0xD503237F,
    0x91000000: 0x91000000,
}

FAKE_LDID = """#!{python}
import os, sys, json, hashlib
from pathlib import Path
args = sys.argv[1:]
cfg_path = Path(__file__).with_name("ldid-config.json")
cfg = json.loads(cfg_path.read_text(encoding="utf-8")) if cfg_path.is_file() else {{}}
mode = cfg.get("mode", "ok")
if args[:1] == ["-e"]:
    if mode == "extract_fail":
        print("simulated extract failure " + args[1], file=sys.stderr)
        sys.exit(4)
    sys.stdout.write(cfg.get("entitlements", ""))
    sys.exit(0)
if args[:1] == ["-Cadhoc"]:
    marker = cfg.get("log")
    if marker:
        ent_path = None
        for item in args:
            if item.startswith("-S") and len(item) > 2:
                ent_path = item[2:]
        record = {{"args": args, "ent_hash": None, "ent_size": None}}
        if ent_path:
            data = Path(ent_path).read_bytes()
            record["ent_hash"] = hashlib.sha256(data).hexdigest()
            record["ent_size"] = len(data)
        Path(marker).write_text(json.dumps(record), encoding="utf-8")
    if mode == "sign_fail":
        print("simulated sign failure " + args[-1], file=sys.stderr)
        sys.exit(5)
    if mode == "corrupt_signature":
        target = Path(args[-1])
        data = bytearray(target.read_bytes())
        target.write_bytes(bytes(data[:-4]))
    sys.exit(0)
print("unexpected fake ldid args", file=sys.stderr)
sys.exit(9)
"""


class PacStripTest(unittest.TestCase):
    def setUp(self) -> None:
        self.macho = _make_macho(CODE_WORDS)
        self.code_offset = 0x1000

    def _read_code(self, data: bytes, offset: int = 0x1000, count: int = len(CODE_WORDS)):
        return list(struct.unpack_from(f"<{count}I", data, offset))

    def test_rewrite_all_families_exact_encodings_and_hint_preserved(self) -> None:
        out, stats = pacstrip.rewrite_macho_bytes(self.macho)
        self.assertEqual(len(out), len(self.macho))
        words = self._read_code(out)
        for original, expected in zip(CODE_WORDS, words):
            self.assertEqual(expected, EXPECTED_WORDS[original], hex(original))
            if original not in EXPECTED_WORDS:
                self.fail("missing expected mapping")
        # Only header load commands/size unchanged outside code section.
        self.assertEqual(out[: self.code_offset], self.macho[: self.code_offset])
        self.assertEqual(out[self.code_offset + len(CODE_WORDS) * 4:],
                         self.macho[self.code_offset + len(CODE_WORDS) * 4:])
        self.assertEqual(stats.code_sections, 1)
        self.assertEqual(stats.arm64_slices, 1)
        self.assertEqual(stats.hint_space_untouched, 1)
        self.assertEqual(stats.total_rewritten, 18)
        self.assertEqual(stats.unsupported, {})
        self.assertEqual(stats.rewritten["retab"], 1)
        self.assertEqual(stats.rewritten["retaa"], 1)
        self.assertEqual(stats.rewritten["ldraa"], 5)
        self.assertEqual(stats.rewritten["pacga"], 1)
        # Idempotence: second pass rewrites nothing and produces identical bytes.
        out2, stats2 = pacstrip.rewrite_macho_bytes(out)
        self.assertEqual(out2, out)
        self.assertEqual(stats2.total_rewritten, 0)
        self.assertEqual(stats2.hint_space_untouched, 1)

    def test_data_in_code_and_non_code_sections_are_not_touched(self) -> None:
        # Put a retab word in __const (non-instruction flags) and another in
        # __text listed via LC_DATA_IN_CODE; neither may be rewritten.
        code = [0xD65F0FFF, 0xD65F0FFF]
        extra = [(b"__const", b"__TEXT", struct.pack("<I", 0xD65F0FFF), 0)]
        macho = _make_macho(code, extra_sections=extra, data_in_code=[(0x1000, 4, 1)])
        out, stats = pacstrip.rewrite_macho_bytes(macho)
        self.assertEqual(stats.total_rewritten, 1)
        self.assertEqual(struct.unpack_from("<I", out, 0x1000)[0], 0xD65F0FFF)
        self.assertEqual(struct.unpack_from("<I", out, 0x1004)[0], 0xD65F03C0)
        self.assertEqual(struct.unpack_from("<I", out, 0x1008)[0], 0xD65F0FFF)

    def test_macho_contains_filetype_thin_and_fat(self) -> None:
        self.assertTrue(pacstrip.macho_contains_filetype(self.macho, 2))
        self.assertFalse(pacstrip.macho_contains_filetype(self.macho, 11))
        kext = _make_macho(CODE_WORDS, cpusubtype=0xC0000002)
        # Patch filetype field in header (offset 12) to MH_KEXT_BUNDLE (11).
        raw = bytearray(kext)
        struct.pack_into("<I", raw, 12, 11)
        kext_bytes = bytes(raw)
        self.assertTrue(pacstrip.macho_contains_filetype(kext_bytes, 11))
        self.assertFalse(pacstrip.macho_contains_filetype(kext_bytes, 2))
        arm = _make_macho(CODE_WORDS)
        x86 = _make_macho(CODE_WORDS, cputype=CPU_X86_64, cpusubtype=3)
        fat = _make_fat([(CPU_X86_64, 3, x86), (CPU_ARM64, 0x80000002, arm)])
        self.assertTrue(pacstrip.macho_contains_filetype(fat, 2))
        self.assertFalse(pacstrip.macho_contains_filetype(fat, 11))
        self.assertFalse(pacstrip.macho_contains_filetype(b"not macho", 2))

    def test_unsupported_ldraa_offset_fails_strict_and_counts_in_scan(self) -> None:
        macho = _make_macho([0xF8600509])  # ldraa x9,[x8,#-4096] (offset, no writeback)
        with self.assertRaises(pacstrip.PacStripError) as ctx:
            pacstrip.rewrite_macho_bytes(macho)
        self.assertIn("no direct non-PAuth replacement", str(ctx.exception))
        stats = pacstrip.scan_macho_bytes(macho)
        self.assertEqual(stats.total_rewritten, 0)
        self.assertIn("ldraa_offset_-4096", stats.unsupported)
        # Writeback with +4088 is also unsupported.
        macho_wb = _make_macho([0xF83FFD09])
        with self.assertRaises(pacstrip.PacStripError):
            pacstrip.rewrite_macho_bytes(macho_wb)

    def test_malformed_macho_and_fat_slices(self) -> None:
        with self.assertRaises(pacstrip.PacStripError):
            pacstrip.rewrite_macho_bytes(b"\xcf\xfa\xed\xfe" + b"\0" * 4)
        good = self.macho
        truncated = good[:0x80]
        with self.assertRaises(pacstrip.PacStripError):
            pacstrip.rewrite_macho_bytes(truncated)
        bad_cmd = bytearray(good)
        # ncmds=1 but cmdsize=0 -> invalid
        struct.pack_into("<I", bad_cmd, 20, 0)
        with self.assertRaises(pacstrip.PacStripError):
            pacstrip.rewrite_macho_bytes(bytes(bad_cmd))
        # fat with arm64 + non-arm64 slice
        arm = _make_macho(CODE_WORDS)
        x86 = _make_macho(CODE_WORDS, cputype=CPU_X86_64, cpusubtype=3)
        fat = _make_fat([(CPU_ARM64, 0x80000002, arm), (CPU_X86_64, 3, x86)])
        out, stats = pacstrip.rewrite_macho_bytes(fat)
        self.assertEqual(stats.arm64_slices, 1)
        self.assertEqual(stats.total_rewritten, 18)
        self.assertIn(arm[:0x1000][:32], out)
        # x86 slice bytes must remain identical.
        x86_offset = struct.unpack_from(">I", fat, 8 + 20 + 8)[0]
        self.assertEqual(out[x86_offset: x86_offset + len(x86)], x86)
        # Non-Mach-O input passes through unchanged.
        same, stats_plain = pacstrip.rewrite_macho_bytes(b"not a macho")
        self.assertEqual(same, b"not a macho")
        self.assertFalse(stats_plain.macho)
        # Scan mode must not attempt writes and reports stats.
        scan_stats = pacstrip.scan_macho_bytes(good)
        self.assertEqual(scan_stats.total_rewritten, 18)

    def test_strip_file_in_place_preserves_mode_and_output_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bin"
            path.write_bytes(self.macho)
            path.chmod(0o755)
            stats, changed = pacstrip.strip_file(path)
            self.assertTrue(changed)
            self.assertEqual(stats.total_rewritten, 18)
            self.assertEqual(path.stat().st_mode & 0o7777, 0o755)
            self.assertEqual(self._read_code(path.read_bytes())[1], 0xD65F03C0)
            # second run is idempotent and does not change bytes/mtime
            before = path.read_bytes()
            stats2, changed2 = pacstrip.strip_file(path)
            self.assertFalse(changed2)
            self.assertEqual(stats2.total_rewritten, 0)
            self.assertEqual(path.read_bytes(), before)
            # output-to-separate-file leaves input untouched
            src = Path(tmp) / "src"
            src.write_bytes(self.macho)
            dst = Path(tmp) / "dst"
            pacstrip.strip_file(src, dst)
            self.assertEqual(src.read_bytes(), self.macho)
            self.assertEqual(self._read_code(dst.read_bytes())[1], 0xD65F03C0)
            # CLI scan of unsupported file returns 1; strip returns 1
            bad = Path(tmp) / "bad"
            bad.write_bytes(_make_macho([0xF8600509]))
            cp = subprocess.run(
                [sys.executable, str(PACSTRIP), "scan", "--json", str(bad)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(cp.returncode, 1)
            payload = json.loads(cp.stdout.splitlines()[0])
            self.assertIn("ldraa_offset_-4096", payload["unsupported"])
            cp = subprocess.run(
                [sys.executable, str(PACSTRIP), "strip", "--input", str(bad)],
                capture_output=True,
                text=True,
            )
            self.assertEqual(cp.returncode, 1)
            self.assertIn("pacstrip: FAIL:", cp.stderr)


class MachoSignTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.macho = _make_macho([0xD65F0FFF])
        self.bin = self.dir / "binary"
        self.bin.write_bytes(self.macho)
        self.bin.chmod(0o755)
        self.ldid = self.dir / "ldid"
        self.ldid.write_text(FAKE_LDID.format(python=sys.executable), encoding="utf-8")
        self.ldid.chmod(0o755)
        self.log = self.dir / "ldid-log.json"
        self.config = self.dir / "ldid-config.json"

    def _configure(self, **values):
        cfg = {"log": str(self.log)}
        cfg.update(values)
        self.config.write_text(json.dumps(cfg), encoding="utf-8")

    def _run_sign(self, **extra):
        self._configure(**extra)
        code = (
            "import importlib.util,sys,json;"
            "spec=importlib.util.spec_from_file_location('ms', sys.argv[1]);"
            "m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m);"
            "print(json.dumps(m.resign_adhoc(sys.argv[2], sys.argv[3])))"
        )
        return subprocess.run(
            [sys.executable, "-c", code, str(MACHO_SIGN), str(self.bin), str(self.ldid)],
            capture_output=True,
            text=True,
        )

    def test_sign_preserves_entitlements_and_verifies_signature(self) -> None:
        ents = "<plist><dict><key>platform-application</key><true/></dict></plist>"
        cp = self._run_sign(entitlements=ents)
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        info = json.loads(cp.stdout)
        self.assertTrue(info["entitlements_present"])
        record = json.loads(self.log.read_text(encoding="utf-8"))
        self.assertEqual(record["args"][0], "-Cadhoc")
        self.assertTrue(any(arg.startswith("-S") and len(arg) > 2 for arg in record["args"]))
        self.assertEqual(record["ent_size"], len(ents))
        self.assertIsNotNone(record["ent_hash"])

    def test_sign_without_entitlements_passes_bare_S(self) -> None:
        cp = self._run_sign()
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        record = json.loads(self.log.read_text(encoding="utf-8"))
        self.assertEqual(record["args"][0], "-Cadhoc")
        self.assertIn("-S", record["args"])
        self.assertFalse(any(arg.startswith("-S") and len(arg) > 2 for arg in record["args"]))

    def test_sign_failures_and_missing_signature_are_errors_without_leaks(self) -> None:
        cp = self._run_sign(mode="extract_fail")
        self.assertNotEqual(cp.returncode, 0)
        self.assertNotIn(str(self.bin), cp.stderr)
        cp = self._run_sign(mode="sign_fail")
        self.assertNotEqual(cp.returncode, 0)
        cp = self._run_sign(mode="corrupt_signature")
        self.assertNotEqual(cp.returncode, 0)
        # no signature command in input => verify fails after signing
        unsigned = _make_macho([0xD65F0FFF], with_signature=False)
        self.bin.write_bytes(unsigned)
        cp = self._run_sign()
        self.assertNotEqual(cp.returncode, 0)
        self.assertIn("LC_CODE_SIGNATURE", cp.stderr)
        # missing ldid executable / non-Mach-O target
        self.bin.write_bytes(self.macho)
        with self.assertRaises(macho_sign.MachoSignError):
            macho_sign.resign_adhoc(self.bin, self.dir / "missing-ldid")
        self.bin.write_bytes(b"not macho")
        with self.assertRaises(macho_sign.MachoSignError):
            macho_sign.resign_adhoc(self.bin, self.ldid)

    def test_has_code_signature_parser(self) -> None:
        self.assertTrue(macho_sign.has_code_signature(self.macho))
        self.assertFalse(macho_sign.has_code_signature(_make_macho([1], with_signature=False)))
        self.assertFalse(macho_sign.has_code_signature(b"garbage"))
        # CLI direct
        self._configure(entitlements="<plist/>")
        cp = subprocess.run(
            [sys.executable, str(MACHO_SIGN), "sign", "--file", str(self.bin), "--ldid", str(self.ldid)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertIn("resigned:", cp.stdout)


if __name__ == "__main__":
    unittest.main()
