"""Host tests for boot/pack (T-M0-09).

These tests catch boot v2 header field/offset/alignment mistakes, non-
deterministic output, missing SHA-1 id validation, section bounds/offset
mismatches (including recovery_dtbo_offset), board size-limit regressions, and
CLI pack/inspect/validate failures on corrupted images.
"""
from __future__ import annotations

import hashlib
import json
import struct
import subprocess
import sys
import tempfile
import unittest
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


def _pack(**overrides) -> bytes:
    kwargs = dict(
        kernel=KERNEL,
        ramdisk=RAMDISK,
        dtb=DTB,
        second=SECOND,
        recovery_dtbo=DTBO,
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
            {"second": b"sec", "second_offset": 0},
            {"os_version": "1.2"},
            {"os_version": "128.0.0"},
            {"os_patch_level": "1999-01"},
            {"os_patch_level": "2026-13"},
            {"max_size": 4096},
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
            "--base", "0x10000000",
            "--kernel-offset", "0x8000",
            "--ramdisk-offset", "0x1000000",
            "--tags-offset", "0x100",
            "--dtb-offset", "0x1f00000",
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

        cp = self.run_cli("inspect", str(self.out))
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        summary = json.loads(cp.stdout)
        self.assertEqual(summary["header_version"], 2)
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


if __name__ == "__main__":
    unittest.main()
