"""Host tests for kernel/nonpauth_macho.py and its kernel.yml wiring.

Defects these tests are designed to catch:
- rewriting non-executable data sections (e.g. a data constant equal to RETAB)
  or miscounting them in total_patched;
- dropping or mis-masking any non-HINT PAC opcode family (ret_auth, blra/blraz,
  bra/braz, pacia/pacib/autia/autib);
- corrupting the Rn/Rd register fields (bits 9:5 / 4:0) when producing
  blr/br/mov, or treating an SP (Rn=31) source operand as XZR (mov xD, x31
  instead of add xD, sp, #0);
- leaving residual non-HINT PAC instructions undetected (check CLI must fail
  closed, patch must be idempotent and fail-closed);
- accepting malformed/truncated/non-Mach-O inputs or out-of-bounds section
  ranges without raising ValueError, or partially writing corrupt --output;
- kernel.yml missing the nonpauth_macho.py apply step, running it before
  out/kernel.macho is produced, after manifest.py build (so manifest hashes a
  stale binary or records the wrong hash), or passing a wrong --input path.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT_PATH = ROOT / "kernel" / "nonpauth_macho.py"
KERNEL_YML = ROOT / ".github" / "workflows" / "kernel.yml"


def _load(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


nonpauth = _load("raphael_nonpauth_macho_tests", SCRIPT_PATH)


def build_test_macho(
    text_words: list[int],
    data_words: list[int],
    *,
    text_flags: int = 0x80000400,
    data_flags: int = 0,
) -> tuple[bytes, int, int]:
    """Build a minimal 64-bit LE Mach-O with __text and __data_const_test.

    Returns (macho_bytes, text_section_header_offset, text_file_offset).
    """
    text_payload = b"".join(struct.pack("<I", w) for w in text_words)
    data_payload = b"".join(struct.pack("<I", w) for w in data_words)
    nsects = 2
    cmdsize = 72 + nsects * 80
    header_size = 32 + cmdsize
    text_offset = (header_size + 3) & ~3
    data_offset = text_offset + len(text_payload)
    total_size = data_offset + len(data_payload)

    ident = struct.pack(
        "<7I",
        0x0100000C,  # CPU_TYPE_ARM64
        0x80000002,  # CPU_SUBTYPE_ARM64E
        2,  # MH_EXECUTE
        1,  # ncmds
        cmdsize,
        0,  # flags
        0,  # reserved
    )
    header = b"\xcf\xfa\xed\xfe" + ident

    seg_cmd = struct.pack(
        "<II16sQQQQIIII",
        0x19,  # LC_SEGMENT_64
        cmdsize,
        b"__TEXT",
        0,
        total_size,
        0,
        total_size,
        5,
        5,
        nsects,
        0,
    )
    text_sect = struct.pack(
        "<16s16sQQ8I",
        b"__text",
        b"__TEXT",
        0,
        len(text_payload),
        text_offset,
        4,
        0,
        0,
        text_flags,
        0,
        0,
        0,
    )
    data_sect = struct.pack(
        "<16s16sQQ8I",
        b"__data_const_test",
        b"__DATA_CONST",
        len(text_payload),
        len(data_payload),
        data_offset,
        4,
        0,
        0,
        data_flags,
        0,
        0,
        0,
    )
    blob = bytearray(header + seg_cmd + text_sect + data_sect)
    blob.extend(b"\0" * (text_offset - len(blob)))
    blob.extend(text_payload)
    blob.extend(data_payload)
    assert len(blob) == total_size
    text_sect_header_offset = 32 + 72
    return bytes(blob), text_sect_header_offset, text_offset


class TranslateWordTests(unittest.TestCase):
    def test_exact_opcode_vectors(self) -> None:
        vectors = [
            (0xD65F0FFF, 0xD65F03C0, "ret_auth_to_ret"),  # retab -> ret
            (0xD65F0BFF, 0xD65F03C0, "ret_auth_to_ret"),  # retaa -> ret
            (0xD73F0911, 0xD63F0100, "blra_to_blr"),  # blraa x8, x17 -> blr x8
            (0xD73F08A6, 0xD63F00A0, "blra_to_blr"),  # blraa x5, x6 -> blr x5
            (0xD73F0800 | (31 << 5) | 31, 0xD63F03E0, "blra_to_blr"),  # Rn=31 boundary
            (0xD73F0C00 | (9 << 5) | 2, 0xD63F0120, "blra_to_blr"),  # blrab -> blr x9
            (0xD63F081F | (7 << 5), 0xD63F00E0, "blraz_to_blr"),  # blraaz x7 -> blr x7
            (0xD63F0C1F | (12 << 5), 0xD63F0180, "blraz_to_blr"),  # blrabz x12 -> blr x12
            (0xD71F0800 | (3 << 5), 0xD61F0060, "bra_to_br"),  # braa -> br x3
            (0xD71F0C00 | (20 << 5) | 1, 0xD61F0280, "bra_to_br"),  # brab -> br x20
            (0xD61F081F | (4 << 5), 0xD61F0080, "braz_to_br"),  # braaz x4 -> br x4
            (0xD61F0C1F | (30 << 5), 0xD61F03C0, "braz_to_br"),  # brabz x30 -> br x30
            (0xDAC10230, 0xAA1103F0, "ptrauth_to_mov"),  # pacia x16, x17 -> mov x16, x17
            (0xDAC10020, 0xAA0103E0, "ptrauth_to_mov"),  # pacia x0, x1 -> mov x0, x1
            (0xDAC10400 | (2 << 5) | 3, 0xAA0203E3, "ptrauth_to_mov"),  # pacib x3, x2
            (0xDAC11000 | (4 << 5) | 5, 0xAA0403E5, "ptrauth_to_mov"),  # autia x5, x4
            (0xDAC11400 | (6 << 5) | 7, 0xAA0603E7, "ptrauth_to_mov"),  # autib x7, x6
            (0xDAC10000 | (31 << 5), 0x910003E0, "ptrauth_sp_to_add"),  # pacia x0, sp
            (0xDAC10400 | (31 << 5) | 5, 0x910003E5, "ptrauth_sp_to_add"),  # pacib x5, sp
            (0xDAC11000 | (31 << 5) | 30, 0x910003FE, "ptrauth_sp_to_add"),  # autia x30, sp
        ]
        for src, expected_word, category in vectors:
            with self.subTest(word=hex(src)):
                result = nonpauth.translate_word(src)
                self.assertIsNotNone(result)
                assert result is not None
                self.assertEqual(result[0], expected_word)
                self.assertEqual(result[1], category)
                self.assertIsNone(nonpauth.translate_word(result[0]), "translation must be idempotent")

    def test_non_targets_and_hint_space_untouched(self) -> None:
        for w in (
            0xD65F03C0,  # ret
            0xD65F0000,  # ret x0
            0xD63F0000,  # blr x0
            0xD63F03E0,  # blr x30 (translation output must not re-match)
            0xD61F0000,  # br x0
            0xD503201F,  # nop
            0xD503237F,  # pacibsp (HINT space is already NOP on SM8150)
            0xD503233F,  # paciasp
            0xD50323FF,  # autibsp
            0xAA0003E0,  # mov x0, x0
            0x910003E0,  # add x0, sp, #0
            0xDAC10800,  # paciaz-family encoding not in the scope table
            0xDAC12000,  # pacda (not in table)
            0xD69F0FFF,  # eretab (not in scope table)
            0x00000000,
            0xFFFFFFFF,
        ):
            with self.subTest(word=hex(w)):
                self.assertIsNone(nonpauth.translate_word(w))


class MachOPatchTests(unittest.TestCase):
    def test_only_executable_sections_modified(self) -> None:
        text_words = [0xD65F0FFF, 0xD503201F, 0xD73F08A6]
        data_words = [0xD65F0FFF, 0xDAC10230, 0xDEADBEEF]
        macho, _sect_off, text_off = build_test_macho(text_words, data_words)

        ranges = nonpauth.iter_instruction_ranges(macho)
        self.assertEqual(len(ranges), 1)
        self.assertEqual(ranges[0][0], "__text")
        self.assertEqual(ranges[0][1], text_off)
        self.assertEqual(ranges[0][2], len(text_words) * 4)

        patched, report = nonpauth.patch_kernel_macho_bytes(macho)
        self.assertEqual(len(patched), len(macho))
        expected_text = [0xD65F03C0, 0xD503201F, 0xD63F00A0]
        got_text = [
            struct.unpack_from("<I", patched, text_off + 4 * i)[0]
            for i in range(len(text_words))
        ]
        self.assertEqual(got_text, expected_text)

        # Data section (flags=0) keeps raw PAC words byte-for-byte and is not counted.
        data_offset = text_off + len(text_words) * 4
        got_data = patched[data_offset : data_offset + len(data_words) * 4]
        want_data = macho[data_offset : data_offset + len(data_words) * 4]
        self.assertEqual(got_data, want_data)
        self.assertEqual(report["total_patched"], 2)
        self.assertEqual(report["counts"], {"blra_to_blr": 1, "ret_auth_to_ret": 1})
        self.assertEqual(nonpauth.find_auth_words(patched), [])
        self.assertNotEqual(nonpauth.find_auth_words(macho), [])

        # Patching an already-patched image is a no-op.
        again, report2 = nonpauth.patch_kernel_macho_bytes(patched)
        self.assertEqual(again, patched)
        self.assertEqual(report2, {"total_patched": 0, "counts": {}})

    def test_some_instructions_attribute_also_patched(self) -> None:
        macho, _, text_off = build_test_macho([0xD65F0BFF], [0xD65F0BFF], text_flags=0x00000400)
        patched, report = nonpauth.patch_kernel_macho_bytes(macho)
        self.assertEqual(struct.unpack_from("<I", patched, text_off)[0], 0xD65F03C0)
        self.assertEqual(report["total_patched"], 1)

    def test_multiple_executable_sections_and_sizes(self) -> None:
        macho, sect_off, _ = build_test_macho([0xD65F0FFF], [0xD65F0BFF])
        # Mark the second section as pure-instruction executable too.
        blob = bytearray(macho)
        second_sect = sect_off + 80
        struct.pack_into("<I", blob, second_sect + 64, 0x80000000)
        ranges = nonpauth.iter_instruction_ranges(bytes(blob))
        self.assertEqual(len(ranges), 2)
        self.assertEqual({r[0] for r in ranges}, {"__text", "__data_const_tes"})
        patched, report = nonpauth.patch_kernel_macho_bytes(bytes(blob))
        self.assertEqual(report["total_patched"], 2)
        self.assertEqual(report["counts"], {"ret_auth_to_ret": 2})
        self.assertEqual(nonpauth.find_auth_words(patched), [])

    def test_invalid_macho_and_bounds_rejected(self) -> None:
        with self.assertRaises(ValueError):
            nonpauth.patch_kernel_macho_bytes(b"not a macho file at all")
        with self.assertRaises(ValueError):
            nonpauth.find_auth_words(b"\xcf\xfa\xed\xfe")

        macho, sect_off, _ = build_test_macho([0xD65F0FFF], [1, 2])

        # Out-of-bounds section offset+size.
        out_of_bounds = bytearray(macho)
        struct.pack_into("<Q", out_of_bounds, sect_off + 40, 0x1000)
        with self.assertRaises(ValueError):
            nonpauth.patch_kernel_macho_bytes(bytes(out_of_bounds))

        # Unaligned executable section size.
        unaligned = bytearray(macho)
        struct.pack_into("<Q", unaligned, sect_off + 40, 6)
        with self.assertRaises(ValueError):
            nonpauth.patch_kernel_macho_bytes(bytes(unaligned))

        # cmdsize < 8 in load command.
        bad_cmdsize = bytearray(macho)
        struct.pack_into("<I", bad_cmdsize, 32 + 4, 4)
        with self.assertRaises(ValueError):
            nonpauth.iter_instruction_ranges(bytes(bad_cmdsize))

        # Truncated file in the middle of load commands.
        with self.assertRaises(ValueError):
            nonpauth.iter_instruction_ranges(macho[:60])

    def test_find_auth_words_reports_offsets_and_words(self) -> None:
        words = [0xD503201F, 0xD65F0FFF, 0xDAC10020]
        macho, _, text_off = build_test_macho(words, [])
        self.assertEqual(
            nonpauth.find_auth_words(macho),
            [(text_off + 4, 0xD65F0FFF), (text_off + 8, 0xDAC10020)],
        )


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def _run_cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT_PATH), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_apply_and_check_roundtrip_and_exit_codes(self) -> None:
        text_words = [
            0xD65F0FFF,
            0xD73F08A6,
            0xD61F0C1F | (3 << 5),
            0xDAC10230,
            0xDAC103E0,
        ]
        data_words = [0xD65F0FFF]
        macho, _, _ = build_test_macho(text_words, data_words)
        src = self.tmp / "kernel.macho"
        dst = self.tmp / "kernel.nonpauth.macho"
        src.write_bytes(macho)

        pre = nonpauth.find_auth_words(macho)
        self.assertEqual(len(pre), len(text_words))

        check_before = self._run_cli("check", "--input", str(src))
        self.assertNotEqual(check_before.returncode, 0)
        self.assertNotEqual(check_before.stderr.strip(), "")

        applied = self._run_cli("apply", "--input", str(src), "--output", str(dst))
        self.assertEqual(applied.returncode, 0, applied.stderr)
        payload = json.loads(applied.stdout.strip())
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["total_patched"], len(text_words))
        self.assertEqual(
            payload["counts"],
            {
                "blra_to_blr": 1,
                "braz_to_br": 1,
                "ptrauth_sp_to_add": 1,
                "ptrauth_to_mov": 1,
                "ret_auth_to_ret": 1,
            },
        )
        self.assertEqual(nonpauth.find_auth_words(dst.read_bytes()), [])

        check_after = self._run_cli("check", "--input", str(dst))
        self.assertEqual(check_after.returncode, 0, check_after.stderr)

    def test_apply_failure_does_not_write_output(self) -> None:
        bad = self.tmp / "bad.macho"
        out = self.tmp / "out.macho"
        bad.write_bytes(b"\x00\x01\x02\x03" * 32)
        proc = self._run_cli("apply", "--input", str(bad), "--output", str(out))
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse(out.exists())
        self.assertIn("error", proc.stderr.lower())

        out.write_bytes(b"sentinel-content")
        proc2 = self._run_cli("apply", "--input", str(bad), "--output", str(out))
        self.assertNotEqual(proc2.returncode, 0)
        self.assertEqual(out.read_bytes(), b"sentinel-content")

        check_bad = self._run_cli("check", "--input", str(bad))
        self.assertNotEqual(check_bad.returncode, 0)


class KernelWorkflowValidationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.text = KERNEL_YML.read_text(encoding="utf-8")

    def test_real_kernel_yml_passes(self) -> None:
        self.assertEqual(nonpauth.validate_kernel_yml_patch_step(self.text), [])

    def test_missing_apply_line_detected(self) -> None:
        mutated = "\n".join(
            line for line in self.text.splitlines()
            if "nonpauth_macho.py apply" not in line
            and "mv out/kernel.macho.nonpauth out/kernel.macho" not in line
        )
        self.assertNotEqual(nonpauth.validate_kernel_yml_patch_step(mutated), [])

    def test_apply_moved_after_manifest_build_detected(self) -> None:
        apply_block = [
            line for line in self.text.splitlines()
            if "nonpauth_macho.py apply" in line
            or "mv out/kernel.macho.nonpauth out/kernel.macho" in line
        ]
        self.assertEqual(len(apply_block), 2)
        remaining = [
            line for line in self.text.splitlines() if line not in apply_block
        ]
        insert_at = next(
            i for i, line in enumerate(remaining) if "cat out/kernel-manifest.json" in line
        )
        mutated = "\n".join(remaining[:insert_at] + apply_block + remaining[insert_at:])
        self.assertNotEqual(nonpauth.validate_kernel_yml_patch_step(mutated), [])

    def test_wrong_input_argument_detected(self) -> None:
        mutated = self.text.replace(
            "--input out/kernel.macho",
            "--input out/kernel.original.macho",
        )
        self.assertNotEqual(mutated, self.text)
        self.assertNotEqual(nonpauth.validate_kernel_yml_patch_step(mutated), [])

    def test_apply_before_cp_detected(self) -> None:
        apply_line = next(
            line for line in self.text.splitlines() if "nonpauth_macho.py apply" in line
        )
        lines = [line for line in self.text.splitlines() if line != apply_line]
        cp_index = next(
            i for i, line in enumerate(lines) if "cp kernel-ci/dxb" in line and "out/kernel.macho" in line
        )
        lines.insert(cp_index, apply_line)
        self.assertNotEqual(nonpauth.validate_kernel_yml_patch_step("\n".join(lines)), [])


if __name__ == "__main__":
    unittest.main()
