"""Host tests for boot/pack (T-M0-09 v2, T-M1-20 v0/v2 + board facts).

These tests catch boot header field/offset/alignment mistakes, wrong v0/v2
SHA-1 id formulas, missing auto-detection between header versions, accepting
v2-only sections in a v0 header, bad page sizes/addresses/overflow/range,
section bounds/offset mismatches (including recovery_dtbo_offset), missing
board [boot] defaults/partition-size enforcement, non-deterministic output,
and CLI pack/inspect/validate failures on corrupted images.
"""
from __future__ import annotations

import hashlib
import json
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACK_DIR = ROOT / "boot" / "pack"
PACK_CLI = PACK_DIR / "pack.py"
sys.path.insert(0, str(PACK_DIR))
import bootimg  # noqa: E402

KERNEL = b"K" * 5000
RAMDISK = b"R" * 100
DTB = b"D" * 4096
SECOND = b"S" * 4097
DTBO = b"T" * 10


def _synthetic_fdt() -> bytes:
    """Minimal valid FDT v17 fixture (same format as T-M1-28 tests)."""
    strings = b"model\0"
    tokens = (
        struct.pack(">I", 1) + b"\0\0\0\0"
        + struct.pack(">III", 3, 8, 0) + b"raphael\0"
        + struct.pack(">I", 2)
        + struct.pack(">I", 9)
    )
    off_rsvmap = 40
    rsvmap = b"\0" * 16
    off_struct = 56
    off_strings = off_struct + len(tokens)
    totalsize = off_strings + len(strings)
    header = struct.pack(
        ">10I",
        0xD00DFEED,
        totalsize,
        off_struct,
        off_strings,
        off_rsvmap,
        17,
        16,
        0,
        len(strings),
        len(tokens),
    )
    return header + rsvmap + tokens + strings


def _gzip_stream(flat: bytes) -> bytes:
    compressor = zlib.compressobj(level=9, method=zlib.DEFLATED, wbits=-15)
    deflated = compressor.compress(flat) + compressor.flush()
    return (
        b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x02\xff"
        + deflated
        + struct.pack("<II", zlib.crc32(flat) & 0xFFFFFFFF, len(flat) & 0xFFFFFFFF)
    )


def _expected_v0_id(kernel: bytes, ramdisk: bytes, second: bytes) -> bytes:
    sha = hashlib.sha1()
    for section in (kernel, ramdisk, second):
        sha.update(section)
        sha.update(struct.pack("<I", len(section)))
    return sha.digest()


def _pack(**overrides) -> bytes:
    kwargs = dict(
        kernel=KERNEL,
        ramdisk=RAMDISK,
        dtb=DTB,
        second=SECOND,
        recovery_dtbo=DTBO,
        header_version=2,
        base=0x10000000,
        kernel_offset=0x00008000,
        ramdisk_offset=0x01000000,
        second_offset=0x00F00000,
        tags_offset=0x00000100,
        dtb_offset=0x01F00000,
        page_size=4096,
        name="raphael",
        cmdline="console=ttyS0",
        extra_cmdline="debug",
        os_version="15.3.0",
        os_patch_level="2026-12",
    )
    kwargs.update(overrides)
    return bootimg.pack_boot_image(**kwargs)


def _pack_v0(**overrides) -> bytes:
    kwargs = dict(
        kernel=KERNEL,
        ramdisk=RAMDISK,
        second=b"",
        header_version=0,
        base=0x0,
        kernel_offset=0x8000,
        ramdisk_offset=0x0,
        tags_offset=0x100,
        second_offset=None,
        page_size=4096,
        name="raphael",
        cmdline="console=ttyS0",
        extra_cmdline="debug",
        os_version="15.3.0",
        os_patch_level="2026-12",
    )
    kwargs.update(overrides)
    return bootimg.pack_boot_image(**kwargs)


class BootPackTest(unittest.TestCase):
    def test_pack_parse_roundtrip_header_and_offsets(self) -> None:
        data = _pack()
        image = bootimg.parse_boot_image(data)
        self.assertEqual(image.header_version, 2)
        self.assertEqual(image.header_size, 1660)
        self.assertEqual(image.page_size, 4096)
        self.assertEqual(image.name, "raphael")
        self.assertEqual(image.cmdline, "console=ttyS0")
        self.assertEqual(image.extra_cmdline, "debug")
        self.assertEqual(image.kernel, KERNEL)
        self.assertEqual(image.ramdisk, RAMDISK)
        self.assertEqual(image.second, SECOND)
        self.assertEqual(image.recovery_dtbo, DTBO)
        self.assertEqual(image.dtb, DTB)
        self.assertEqual(image.kernel_addr, 0x10008000)
        self.assertEqual(image.ramdisk_addr, 0x11000000)
        self.assertEqual(image.second_addr, 0x10F00000)
        self.assertEqual(image.tags_addr, 0x10000100)
        self.assertEqual(image.dtb_addr, 0x11F00000)
        # kernel 2 pages; ramdisk 1; second 2; dtbo 1; dtb 1
        self.assertEqual(image.recovery_dtbo_offset, 4096 * (1 + 2 + 1 + 2))
        summary = image.summary()
        self.assertEqual(summary["sections"]["kernel"]["offset"], 4096)
        self.assertEqual(summary["sections"]["ramdisk"]["offset"], 4096 * 3)
        self.assertEqual(summary["sections"]["second"]["offset"], 4096 * 4)
        self.assertEqual(summary["sections"]["dtb"]["offset"], 4096 * 7)
        self.assertEqual(summary["image_size"], 4096 * 8)
        self.assertEqual(len(data), 4096 * 8)
        # Header version 2 + header size fields at documented offsets.
        self.assertEqual(struct.unpack_from("<I", data, 40)[0], 2)
        self.assertEqual(struct.unpack_from("<I", data, 1644)[0], 1660)
        # Header padding is zeroed.
        self.assertEqual(data[1660:4096], b"\0" * (4096 - 1660))

    def test_pack_is_byte_deterministic(self) -> None:
        first = _pack()
        second = _pack()
        self.assertEqual(first, second)
        self.assertEqual(hashlib.sha1(first).hexdigest(), hashlib.sha1(second).hexdigest())

    def test_id_is_sha1_over_sections_and_size_field_is_checked(self) -> None:
        data = bytearray(_pack())
        image = bootimg.parse_boot_image(bytes(data))
        expected = hashlib.sha1()
        for section in (KERNEL, RAMDISK, SECOND, DTBO, DTB):
            expected.update(section)
            expected.update(struct.pack("<I", len(section)))
        self.assertEqual(image.id, expected.digest())
        # Flip kernel byte -> id mismatch
        data[4096] ^= 0xFF
        with self.assertRaises(bootimg.BootPackError) as ctx:
            bootimg.parse_boot_image(bytes(data))
        self.assertIn("id SHA-1 mismatch", str(ctx.exception))

    def test_optional_second_and_dtbo_sections(self) -> None:
        data = _pack(second=b"", recovery_dtbo=b"", second_offset=0)
        image = bootimg.parse_boot_image(data)
        self.assertEqual(image.second, b"")
        self.assertEqual(image.recovery_dtbo, b"")
        self.assertEqual(image.recovery_dtbo_offset, 0)
        self.assertEqual(image.second_addr, 0)
        self.assertEqual(len(image.dtb), 4096)
        self.assertEqual(image.summary()["sections"]["dtb"]["offset"], 4096 * 4)

    def test_pack_encoding_limits_and_invalid_inputs_fail(self) -> None:
        cases = [
            {"kernel": b""},
            {"ramdisk": b""},
            {"dtb": b""},
            {"page_size": 1024},
            {"page_size": 3000},
            {"page_size": 131072},
            {"name": "x" * 16},
            {"cmdline": "c" * 512},
            {"extra_cmdline": "e" * 1024},
            {"name": "a\x00b"},
            {"second": b"sec", "second_offset": 0, "base": 0},
            {"os_version": "1.2"},
            {"os_version": "128.0.0"},
            {"os_patch_level": "1999-01"},
            {"os_patch_level": "2026-13"},
            {"max_size": 4096},
            {"header_version": 1},
            {"header_version": 3},
            {"header_version": True},
            {"kernel_addr": 0x100000000},
            {"kernel_addr": -1},
            {"tags_addr": 0x100000000},
            {"kernel_addr": 0xFFFFFF00},
            {"base": 0xFFFFFFFF, "kernel_offset": 2},
            {"kernel_addr": 0x1000, "base": 0, "kernel_offset": 0x2000},
            {"second": b"sec", "second_addr": 0, "base": 0, "second_offset": 0},
            {"second": b"sec", "second_offset": None, "second_addr": None},
        ]
        for overrides in cases:
            with self.subTest(overrides=overrides):
                with self.assertRaises(bootimg.BootPackError):
                    _pack(**overrides)

    def test_parse_rejects_corrupt_or_inconsistent_images(self) -> None:
        good = _pack()
        mutations = {
            "truncated": good[:-1],
            "trailing": good + b"X",
            "bad-magic": b"NOTANDR!" + good[8:],
            "bad-version": good[:40] + struct.pack("<I", 1) + good[44:],
            "bad-version-3": good[:40] + struct.pack("<I", 3) + good[44:],
            "bad-header-size": good[:1644] + struct.pack("<I", 1648) + good[1648:],
            "bad-page-size": good[:36] + struct.pack("<I", 3000) + good[40:],
            "zero-kernel": good[:8] + struct.pack("<I", 0) + good[12:],
            "zero-dtb": good[:1648] + struct.pack("<I", 0) + good[1652:],
            "bad-dtbo-offset": good[:1636]
            + struct.pack("<Q", 4096)
            + good[1644:],
            "dtbo-offset-zero-with-nonempty": good[:1636]
            + struct.pack("<Q", 0)
            + good[1644:],
            "v0-with-dtb-pages": good[:40] + struct.pack("<I", 0) + good[44:],
        }
        for name, data in mutations.items():
            with self.subTest(name=name):
                with self.assertRaises(bootimg.BootPackError):
                    bootimg.parse_boot_image(data)

    def test_os_version_encoding(self) -> None:
        self.assertEqual(bootimg.encode_os_version(None, None), 0)
        self.assertEqual(bootimg.encode_os_version("15.3.0", "2026-12"), 0x1E0C01AC)
        with self.assertRaises(bootimg.BootPackError):
            bootimg.encode_os_version("15.3.0", "2026-12-01")

    def test_v0_pack_parse_roundtrip(self) -> None:
        data = _pack_v0(second=SECOND, second_offset=0x00F00000)
        image = bootimg.parse_boot_image(data)
        self.assertEqual(image.header_version, 0)
        self.assertEqual(image.header_size, 1632)
        self.assertEqual(image.page_size, 4096)
        self.assertEqual(image.name, "raphael")
        self.assertEqual(image.cmdline, "console=ttyS0")
        self.assertEqual(image.extra_cmdline, "debug")
        self.assertEqual(image.kernel, KERNEL)
        self.assertEqual(image.ramdisk, RAMDISK)
        self.assertEqual(image.second, SECOND)
        self.assertEqual(image.recovery_dtbo, b"")
        self.assertEqual(image.dtb, b"")
        self.assertEqual(image.recovery_dtbo_offset, 0)
        self.assertEqual(image.dtb_addr, 0)
        self.assertEqual(image.kernel_addr, 0x8000)
        self.assertEqual(image.ramdisk_addr, 0x0)
        self.assertEqual(image.second_addr, 0x00F00000)
        self.assertEqual(image.tags_addr, 0x100)
        summary = image.summary()
        self.assertEqual(summary["header_version"], 0)
        self.assertEqual(summary["header_size"], 1632)
        self.assertEqual(
            set(summary["sections"]), {"kernel", "ramdisk", "second"}
        )
        self.assertNotIn("dtb", summary["addresses"])
        # Header v0 has no v1/v2 fields; 1632..page is zero padding.
        self.assertEqual(struct.unpack_from("<I", data, 40)[0], 0)
        self.assertEqual(data[1632:4096], b"\0" * (4096 - 1632))
        self.assertEqual(summary["sections"]["kernel"]["offset"], 4096)
        self.assertEqual(summary["sections"]["ramdisk"]["offset"], 4096 * 3)
        self.assertEqual(summary["sections"]["second"]["offset"], 4096 * 4)
        self.assertEqual(summary["image_size"], 4096 * 6)
        self.assertEqual(len(data), 4096 * 6)

    def test_v0_id_formula_and_determinism(self) -> None:
        first = _pack_v0()
        second = _pack_v0()
        self.assertEqual(first, second)
        image = bootimg.parse_boot_image(first)
        expected = _expected_v0_id(KERNEL, RAMDISK, b"")
        self.assertEqual(image.id, expected)
        self.assertEqual(image.summary()["id_sha1"], expected.hex())
        # The v0 formula must not include v2-only sections/sizes.
        wrong_v2_style = hashlib.sha1()
        for section in (KERNEL, RAMDISK, b"", b"", b""):
            wrong_v2_style.update(section)
            wrong_v2_style.update(struct.pack("<I", len(section)))
        self.assertNotEqual(image.id, wrong_v2_style.digest())
        # Flip kernel data -> v0 id mismatch.
        bad = bytearray(first)
        bad[4096] ^= 0xFF
        with self.assertRaises(bootimg.BootPackError) as ctx:
            bootimg.parse_boot_image(bytes(bad))
        self.assertIn("id SHA-1 mismatch", str(ctx.exception))

    def test_v0_rejects_v2_only_sections_and_bad_addresses(self) -> None:
        cases = [
            {"dtb": DTB},
            {"recovery_dtbo": DTBO},
            {"dtb_addr": 0x1000},
            {"dtb_offset": 0x1000},
            {"header_version": 1},
            {"header_version": 3},
            {"page_size": 1024},
            {"page_size": 3000},
            {"page_size": 131072},
            {"kernel": b""},
            {"ramdisk": b""},
            {"kernel_addr": 0x100000000},
            {"kernel_addr": -1},
            {"tags_addr": 0x100000000},
            {"kernel_addr": 0xFFFFFF00},
            {"ramdisk_addr": 0xFFFFFF00},
            {"base": 0xFFFFFFFF, "kernel_offset": 2},
            {"kernel_addr": 0x1000, "base": 0, "kernel_offset": 0x2000},
            {"second": b"sec", "second_addr": 0, "base": 0, "second_offset": 0},
            {"second": b"sec", "second_addr": 0x100000000},
            {"max_size": 4096},
        ]
        for overrides in cases:
            with self.subTest(overrides=overrides):
                with self.assertRaises(bootimg.BootPackError):
                    _pack_v0(**overrides)

    def test_v0_parse_rejects_corrupt_images(self) -> None:
        good = _pack_v0(second=SECOND, second_offset=0x00F00000)
        mutations = {
            "truncated": good[:-1],
            "trailing": good + b"X",
            "too-small-header": good[:1000],
            "bad-magic": b"NOTANDR!" + good[8:],
            "bad-version-1": good[:40] + struct.pack("<I", 1) + good[44:],
            "bad-version-2": good[:40] + struct.pack("<I", 2) + good[44:],
            "bad-page-size": good[:36] + struct.pack("<I", 3000) + good[40:],
            "zero-kernel": good[:8] + struct.pack("<I", 0) + good[12:],
            "zero-ramdisk": good[:16] + struct.pack("<I", 0) + good[20:],
            "second-zero-addr": good[:24]
            + struct.pack("<I", 1)
            + good[28:32]
            + struct.pack("<I", 0)
            + good[36:],
            "id-tail-nonzero": good[:596] + b"\x01" + good[597:],
            "kernel-byte-flip": good[:4096] + bytes([good[4096] ^ 1]) + good[4097:],
        }
        for name, data in mutations.items():
            with self.subTest(name=name):
                with self.assertRaises(bootimg.BootPackError):
                    bootimg.parse_boot_image(data)

    def test_v0_gzip_kernel_appended_fdt_validation(self) -> None:
        flat = b"flat-image-fixture" * 16
        gzip_stream = _gzip_stream(flat)
        fdt = _synthetic_fdt()
        good = _pack_v0(kernel=gzip_stream + fdt)
        parsed = bootimg.validate_boot_image(good)
        self.assertEqual(parsed.kernel, gzip_stream + fdt)

        # Multiple distinct appended FDTs (stock boot v0 convention of
        # variant DTBs) are accepted; identical duplicates are rejected.
        # Build a second distinct valid FDT by changing model value length.
        strings2 = b"model\0"
        tokens2 = (
            struct.pack(">I", 1) + b"\0\0\0\0"
            + struct.pack(">III", 3, 9, 0) + b"raphael2\0" + b"\0\0\0"
            + struct.pack(">I", 2)
            + struct.pack(">I", 9)
        )
        off_struct2 = 56
        off_strings2 = off_struct2 + len(tokens2)
        totalsize2 = off_strings2 + len(strings2)
        fdt2 = (
            struct.pack(
                ">10I",
                0xD00DFEED,
                totalsize2,
                off_struct2,
                off_strings2,
                40,
                17,
                16,
                0,
                len(strings2),
                len(tokens2),
            )
            + b"\0" * 16
            + tokens2
            + strings2
        )
        parsed_multi = bootimg.validate_boot_image(
            _pack_v0(kernel=gzip_stream + fdt + fdt2)
        )
        self.assertEqual(parsed_multi.kernel, gzip_stream + fdt + fdt2)

        bad_fdt_magic = b"BAD!" + fdt[4:]
        bad_total = bytearray(fdt)
        struct.pack_into(">I", bad_total, 4, len(fdt) + 1)
        cases = {
            "no appended fdt": gzip_stream,
            "fdt swallowed by gzip payload": _gzip_stream(flat + fdt),
            "truncated gzip": gzip_stream[:-1] + fdt,
            "bad fdt magic": gzip_stream + bad_fdt_magic,
            "truncated fdt": gzip_stream + fdt[:-1],
            "fdt totalsize beyond trailing": gzip_stream + bytes(bad_total),
            "junk between gzip and fdt": gzip_stream + b"JUNK" + fdt,
            "trailing junk after fdt": gzip_stream + fdt + b"JUNK",
            "duplicate appended fdt": gzip_stream + fdt + fdt,
        }
        for label, kernel in cases.items():
            with self.subTest(label=label):
                data = _pack_v0(kernel=kernel)
                with self.assertRaises(bootimg.BootPackError):
                    bootimg.validate_boot_image(data)

    def test_auto_detects_v0_and_v2_and_rejects_wrong_version(self) -> None:
        v0 = _pack_v0()
        v2 = _pack()
        parsed0 = bootimg.validate_boot_image(v0)
        parsed2 = bootimg.validate_boot_image(v2)
        self.assertEqual(parsed0.header_version, 0)
        self.assertEqual(parsed0.header_size, 1632)
        self.assertEqual(parsed2.header_version, 2)
        self.assertEqual(parsed2.header_size, 1660)
        self.assertEqual(bootimg.parse_boot_image(v0).summary()["header_version"], 0)
        self.assertEqual(bootimg.parse_boot_image(v2).summary()["header_version"], 2)
        with self.assertRaises(bootimg.BootPackError):
            bootimg.validate_boot_image(v0, max_size=4096)
        with self.assertRaises(bootimg.BootPackError):
            bootimg.validate_boot_image(v2, max_size=4096)


class BootPackCliTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "kernel").write_bytes(KERNEL)
        (self.root / "ramdisk").write_bytes(RAMDISK)
        (self.root / "dtb").write_bytes(DTB)
        self.out = self.root / "boot.img"

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def run_cli(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [sys.executable, str(PACK_CLI), *args],
            capture_output=True,
            text=True,
        )

    def pack_args(self, *extra: str) -> list[str]:
        return [
            "pack",
            "--kernel", str(self.root / "kernel"),
            "--ramdisk", str(self.root / "ramdisk"),
            "--dtb", str(self.root / "dtb"),
            "--output", str(self.out),
            "--header-version", "2",
            "--base", "0x10000000",
            "--kernel-offset", "0x8000",
            "--ramdisk-offset", "0x1000000",
            "--tags-offset", "0x100",
            "--dtb-offset", "0x1f00000",
            "--name", "raphael",
            "--cmdline", "console=ttyS0",
            *extra,
        ]

    def v0_args(self, *extra: str, out: Path | None = None) -> list[str]:
        return [
            "pack",
            "--kernel", str(self.root / "kernel"),
            "--ramdisk", str(self.root / "ramdisk"),
            "--output", str(out if out is not None else self.out),
            "--name", "raphael",
            "--cmdline", "console=ttyS0",
            *extra,
        ]

    def test_cli_pack_inspect_validate(self) -> None:
        cp = self.run_cli(*self.pack_args())
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertIn("pack: wrote", cp.stdout)
        # Default page size comes from boards/raphael/board.toml storage.sector_size=4096
        image = bootimg.parse_boot_image(self.out.read_bytes())
        self.assertEqual(image.page_size, 4096)

        cp = self.run_cli("validate", str(self.out))
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertIn("validate: OK", cp.stdout)
        self.assertIn("header v2", cp.stdout)

        cp = self.run_cli("inspect", str(self.out))
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        summary = json.loads(cp.stdout)
        self.assertEqual(summary["header_version"], 2)
        self.assertEqual(summary["header_size"], 1660)
        self.assertEqual(summary["sections"]["kernel"]["size"], len(KERNEL))
        self.assertEqual(summary["sections"]["dtb"]["size"], len(DTB))

        # Corrupt the image: both inspect and validate must fail non-zero.
        data = bytearray(self.out.read_bytes())
        data[4096] ^= 1
        bad = self.root / "bad.img"
        bad.write_bytes(data)
        for sub in ("inspect", "validate"):
            cp = self.run_cli(sub, str(bad))
            self.assertEqual(cp.returncode, 1)
            self.assertIn("FAIL:", cp.stderr)

    def test_cli_v0_gzip_kernel_requires_valid_appended_fdt(self) -> None:
        flat = b"flat-image-fixture" * 16
        gzip_stream = _gzip_stream(flat)
        fdt = _synthetic_fdt()
        good_img = self.root / "gzip-fdt.img"
        old_img = self.root / "gzip-no-fdt.img"
        good_img.write_bytes(_pack_v0(kernel=gzip_stream + fdt))
        old_img.write_bytes(_pack_v0(kernel=gzip_stream))
        cp = self.run_cli("validate", str(good_img))
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertIn("validate: OK", cp.stdout)
        cp = self.run_cli("validate", str(old_img))
        self.assertEqual(cp.returncode, 1)
        self.assertIn("no appended FDT", cp.stderr)
        cp = self.run_cli("inspect", str(old_img))
        self.assertEqual(cp.returncode, 1)
        self.assertIn("no appended FDT", cp.stderr)

    def test_cli_v0_defaults_from_repo_board_facts(self) -> None:
        out1 = self.root / "v0-a.img"
        out2 = self.root / "v0-b.img"
        for out in (out1, out2):
            cp = self.run_cli(*self.v0_args(out=out))
            self.assertEqual(cp.returncode, 0, msg=cp.stderr)
            self.assertIn("header v0", cp.stdout)
        self.assertEqual(out1.read_bytes(), out2.read_bytes())
        image = bootimg.parse_boot_image(out1.read_bytes())
        self.assertEqual(image.header_version, 0)
        self.assertEqual(image.header_size, 1632)
        self.assertEqual(image.page_size, 4096)
        self.assertEqual(image.kernel_addr, 0x8000)
        self.assertEqual(image.ramdisk_addr, 0x0)
        self.assertEqual(image.tags_addr, 0x100)
        self.assertEqual(image.second_addr, 0)
        self.assertEqual(image.dtb, b"")
        self.assertEqual(image.id, _expected_v0_id(KERNEL, RAMDISK, b""))

        cp = self.run_cli("inspect", str(out1))
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        summary = json.loads(cp.stdout)
        self.assertEqual(summary["header_version"], 0)
        self.assertEqual(summary["header_size"], 1632)
        self.assertEqual(summary["addresses"]["kernel"], "0x8000")
        self.assertNotIn("dtb", summary["sections"])
        cp = self.run_cli("validate", str(out1))
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertIn("header v0", cp.stdout)

        # v0 must reject dtb/v2-only flags and unsupported versions.
        cp = self.run_cli(
            *self.v0_args("--dtb", str(self.root / "dtb"))
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("v0 header cannot carry dtb", cp.stderr)
        cp = self.run_cli(
            *self.v0_args("--recovery-dtbo", str(self.root / "dtb"))
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("v0 header cannot carry recovery_dtbo", cp.stderr)
        cp = self.run_cli(
            *self.v0_args("--dtb-offset", "0x1000")
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("v0 header has no dtb offset/address", cp.stderr)
        cp = self.run_cli(*self.v0_args("--header-version", "1"))
        self.assertNotEqual(cp.returncode, 0)
        cp = self.run_cli(
            *self.v0_args("--second", str(self.root / "ramdisk"))
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("second_addr", cp.stderr)

    def test_cli_board_v2_facts_and_lba_limit(self) -> None:
        board = self.root / "board-v2.toml"
        board_text = (
            "schema_version = 1\n"
            "[storage]\n"
            "sector_size = 4096\n"
            'boot_size_bytes = "0xC000"\n'
            "[boot]\n"
            "page_size = 2048\n"
            "header_version = 2\n"
            'kernel_addr = "0x8000"\n'
            'ramdisk_addr = "0x1000000"\n'
            'second_addr = "0x0"\n'
            'tags_addr = "0x100"\n'
            'dtb_addr = "0x2000000"\n'
            "partition_lba_start = 100\n"
            "partition_lba_end = 111\n"
        )
        board.write_text(board_text, encoding="utf-8")
        args = [
            "pack",
            "--kernel", str(self.root / "kernel"),
            "--ramdisk", str(self.root / "ramdisk"),
            "--dtb", str(self.root / "dtb"),
            "--output", str(self.out),
            "--name", "raphael",
            "--cmdline", "console=ttyS0",
        ]
        cp = self.run_cli("--board", str(board), *args)
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        image = bootimg.parse_boot_image(self.out.read_bytes())
        self.assertEqual(image.header_version, 2)
        self.assertEqual(image.header_size, 1660)
        self.assertEqual(image.page_size, 2048)
        self.assertEqual(image.kernel_addr, 0x8000)
        self.assertEqual(image.ramdisk_addr, 0x1000000)
        self.assertEqual(image.tags_addr, 0x100)
        self.assertEqual(image.dtb_addr, 0x2000000)
        self.assertEqual(
            image.id,
            hashlib.sha1(
                b"".join(
                    section + struct.pack("<I", len(section))
                    for section in (KERNEL, RAMDISK, b"", b"", DTB)
                )
            ).digest(),
        )
        cp = self.run_cli("validate", "--board", str(board), str(self.out))
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)

        # Board LBA range vs boot_size_bytes mismatch is rejected by the CLI.
        board.write_text(
            board_text.replace('boot_size_bytes = "0xC000"', 'boot_size_bytes = "0xD000"'),
            encoding="utf-8",
        )
        cp = self.run_cli("--board", str(board), *args)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("partition LBA range size", cp.stderr)
        cp = self.run_cli("validate", "--board", str(board), str(self.out))
        self.assertEqual(cp.returncode, 1)
        self.assertIn("partition LBA range size", cp.stderr)

        # LBA-derived size is used when storage.boot_size_bytes is absent.
        board.write_text(
            "\n".join(
                line
                for line in board_text.splitlines()
                if not line.startswith("boot_size_bytes")
            )
            + "\n",
            encoding="utf-8",
        )
        out2 = self.root / "from-lba.img"
        args[args.index(str(self.out))] = str(out2)
        cp = self.run_cli("--board", str(board), *args)
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertEqual(out2.read_bytes(), self.out.read_bytes())

    def test_cli_board_limit_and_page_size(self) -> None:
        board = self.root / "board.toml"
        board.write_text(
            "schema_version = 1\n"
            "[storage]\n"
            "sector_size = 4096\n"
            'boot_size_bytes = "0x100"\n',
            encoding="utf-8",
        )
        cp = self.run_cli("--board", str(board), *self.pack_args())
        self.assertEqual(cp.returncode, 1)
        self.assertIn("exceeds max size", cp.stderr)

        cp = self.run_cli(
            "--board", str(board), *self.pack_args("--no-board-limit")
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)

        board.write_text(
            "schema_version = 1\n"
            "[storage]\n"
            "sector_size = 4096\n"
            'boot_size_bytes = "0x8000000"\n',
            encoding="utf-8",
        )
        cp = self.run_cli(
            "--board", str(board), *self.pack_args("--page-size", "2048")
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertEqual(bootimg.parse_boot_image(self.out.read_bytes()).page_size, 2048)

    def test_cli_pack_reports_missing_input(self) -> None:
        args = self.pack_args()
        args[args.index(str(self.root / "dtb"))] = str(self.root / "missing")
        cp = self.run_cli(*args)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("pack: FAIL:", cp.stderr)

    def test_cli_v2_requires_dtb_and_rejects_bad_board_facts(self) -> None:
        args = self.v0_args("--header-version", "2")
        cp = self.run_cli(*args)
        self.assertEqual(cp.returncode, 1)
        self.assertIn("--dtb is required", cp.stderr)

        board = self.root / "bad-board.toml"
        board.write_text(
            "schema_version = 1\n"
            "[storage]\n"
            "sector_size = 4096\n"
            'boot_size_bytes = "0x8000000"\n'
            "[boot]\n"
            'header_version = "two"\n',
            encoding="utf-8",
        )
        cp = self.run_cli("--board", str(board), *self.v0_args())
        self.assertEqual(cp.returncode, 1)
        self.assertIn("header_version", cp.stderr)

        board.write_text(
            "schema_version = 1\n"
            "[storage]\n"
            "sector_size = 4096\n"
            'boot_size_bytes = "0x8000000"\n'
            "[boot]\n"
            "header_version = 1\n",
            encoding="utf-8",
        )
        cp = self.run_cli("--board", str(board), *self.v0_args())
        self.assertEqual(cp.returncode, 1)
        self.assertIn("unsupported header_version", cp.stderr)


class BoardBootFactsTest(unittest.TestCase):
    def test_repo_board_facts_match_tm1_19_stock_observation(self) -> None:
        facts = bootimg.read_board_boot(ROOT / "boards/raphael/board.toml")
        self.assertEqual(facts.page_size, 4096)
        self.assertEqual(facts.header_version, 0)
        self.assertEqual(facts.kernel_addr, 0x8000)
        self.assertEqual(facts.ramdisk_addr, 0x0)
        self.assertEqual(facts.second_addr, 0x0)
        self.assertEqual(facts.tags_addr, 0x100)
        self.assertEqual(facts.dtb_addr, 0x0)
        self.assertEqual(facts.partition_lba_start, 81920)
        self.assertEqual(facts.partition_lba_end, 114687)
        self.assertEqual(facts.boot_size_bytes, 0x8000000)

    def test_missing_board_returns_empty_facts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            facts = bootimg.read_board_boot(Path(tmp) / "missing.toml")
        self.assertIsNone(facts.page_size)
        self.assertIsNone(facts.header_version)
        self.assertIsNone(facts.boot_size_bytes)


if __name__ == "__main__":
    unittest.main()
