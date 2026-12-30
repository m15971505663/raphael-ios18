"""Host tests for the T-M1-33 fault-page codec/decoder.

These tests catch:
  - fault record layout/CRC drift between the C header/encoder and the Python
    decoder (magic/version/fields/CRC-16/CCITT-FALSE, grid geometry, stage IDs);
  - C/Python record encoding mismatch;
  - fault page decoding failures on scaled/rotated/cropped camera-like images;
  - missing rejection of corrupted CRC/magic, truncated images, blank images,
    missing files, invalid image formats and CLI argument errors.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "tools" / "decode-stage-fault.py"
EARLY_HEADER = (
    ROOT / "drivers" / "common" / "early-stage" / "include" / "raphael_early_stage.h"
)
EARLY_SOURCE = (
    ROOT / "drivers" / "common" / "early-stage" / "src" / "raphael_early_stage.c"
)
EARLY_DIR = ROOT / "drivers" / "common" / "early-stage"
DEVICE_HEADER = ROOT / "boot" / "device" / "include" / "raphael_device_image.h"

DEFINE_RE = re.compile(
    r"^#define\s+([A-Z0-9_]+)\s+(0x[0-9A-Fa-f]+|\d+)u?\s*$", re.MULTILINE
)


def _load_tool():
    loader = importlib.machinery.SourceFileLoader(
        "raphael_stage_fault_decode", str(TOOL)
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


dsf = _load_tool()

try:
    import PIL  # type: ignore  # noqa: F401

    HAVE_PIL = True
except Exception:  # noqa: BLE001
    HAVE_PIL = False

RECORD = dict(
    vector_slot=5,
    stage=2,
    el=1,
    esr=0x96000021,
    elr_offset=0x1420,
    far=0x8008D3BC,
    spsr=0x60000005,
)


def _render_screen(record_bytes: bytes, *, screen_w: int, screen_h: int) -> list[list[int]]:
    """Render an upright fault pane grayscale (0..255) at screen_w x screen_h."""
    img = [[255] * screen_w for _ in range(screen_h)]
    grid_x = 60 * screen_w // 1080
    grid_y = 170 * screen_h // 2340
    cell_w = (screen_w - 2 * grid_x) // 12
    cell_h = (screen_h - 2 * grid_y) // 20
    for index in range(240):
        bit = (record_bytes[index // 8] >> (index % 8)) & 1
        if not bit:
            continue
        row, col = divmod(index, 12)
        x0 = grid_x + col * cell_w
        y0 = grid_y + row * cell_h
        for y in range(y0, y0 + cell_h):
            img[y][x0 : x0 + cell_w] = [0] * cell_w
    return img


def _embed(
    screen: list[list[int]], border: int = 10, background: int = 12
) -> list[list[int]]:
    sh = len(screen)
    sw = len(screen[0])
    canvas = [[background] * (sw + 2 * border) for _ in range(sh + 2 * border)]
    for y in range(sh):
        canvas[border + y][border : border + sw] = screen[y]
    return canvas


def _write_ppm(path: Path, rows: list[list[int]]) -> None:
    height = len(rows)
    width = len(rows[0])
    header = f"P6\n{width} {height}\n255\n".encode("ascii")
    body = bytearray(width * height * 3)
    pos = 0
    for row in rows:
        for value in row:
            body[pos] = value
            body[pos + 1] = value
            body[pos + 2] = value
            pos += 3
    path.write_bytes(header + bytes(body))


def _write_pgm(path: Path, rows: list[list[int]]) -> None:
    height = len(rows)
    width = len(rows[0])
    header = f"P5\n{width} {height}\n255\n".encode("ascii")
    path.write_bytes(header + bytes(value for row in rows for value in row))


class FaultLayoutSyncTest(unittest.TestCase):
    def test_header_constants_match_decoder(self) -> None:
        defines = {
            name: int(value, 0)
            for name, value in DEFINE_RE.findall(
                EARLY_HEADER.read_text(encoding="utf-8")
            )
        }
        expected = {
            "RAPHAEL_EARLY_FAULT_MAGIC": dsf.MAGIC,
            "RAPHAEL_EARLY_FAULT_VERSION": dsf.VERSION,
            "RAPHAEL_EARLY_FAULT_RECORD_BYTES": dsf.RECORD_BYTES,
            "RAPHAEL_EARLY_FAULT_GRID_COLS": dsf.GRID_COLS,
            "RAPHAEL_EARLY_FAULT_GRID_ROWS": dsf.GRID_ROWS,
            "RAPHAEL_EARLY_FAULT_SCREEN_WIDTH": dsf.SCREEN_WIDTH,
            "RAPHAEL_EARLY_FAULT_SCREEN_HEIGHT": dsf.SCREEN_HEIGHT,
            "RAPHAEL_EARLY_FAULT_GRID_X": dsf.GRID_X,
            "RAPHAEL_EARLY_FAULT_GRID_Y": dsf.GRID_Y,
            "RAPHAEL_EARLY_FAULT_CELL_WIDTH": dsf.CELL_WIDTH,
            "RAPHAEL_EARLY_FAULT_CELL_HEIGHT": dsf.CELL_HEIGHT,
        }
        for name, value in expected.items():
            self.assertEqual(defines.get(name), value, name)
        self.assertEqual(dsf.RECORD_BYTES, 30)
        self.assertEqual(dsf.GRID_COLS * dsf.GRID_ROWS, dsf.RECORD_BYTES * 8)
        self.assertEqual(
            dsf.GRID_X + dsf.GRID_COLS * dsf.CELL_WIDTH,
            dsf.SCREEN_WIDTH - dsf.GRID_X,
        )
        self.assertEqual(
            dsf.GRID_Y + dsf.GRID_ROWS * dsf.CELL_HEIGHT,
            dsf.SCREEN_HEIGHT - dsf.GRID_Y,
        )
        self.assertEqual((dsf.MAGIC).to_bytes(4, "little"), b"RFLT")

    def test_stage_names_match_device_header(self) -> None:
        header = DEVICE_HEADER.read_text(encoding="utf-8")
        block = header.split("enum raphael_device_fault_stage {", 1)[1].split("};", 1)[0]
        entries = {
            int(value): name
            for name, value in re.findall(
                r"(RAPHAEL_DEVICE_FAULT_STAGE_[A-Z0-9_]+)\s*=\s*(\d+)", block
            )
        }
        expected = {
            value: name.removeprefix("RAPHAEL_DEVICE_FAULT_STAGE_")
            .lower()
            .replace("_", "-")
            for value, name in entries.items()
            if name != "RAPHAEL_DEVICE_FAULT_STAGE_COUNT"
        }
        self.assertEqual(dsf.STAGE_NAMES, expected)
        self.assertEqual(len(entries), len(dsf.STAGE_NAMES) + 1)

    def test_crc_and_record_codec(self) -> None:
        self.assertEqual(dsf.crc16_ccitt(b"123456789"), 0x29B1)
        raw = dsf.encode_record(**RECORD)
        self.assertEqual(len(raw), 30)
        self.assertEqual(raw[0:4], b"RFLT")
        self.assertEqual(raw[4], 1)
        self.assertEqual(raw[5], RECORD["vector_slot"])
        self.assertEqual(raw[6], RECORD["stage"])
        self.assertEqual(raw[7], RECORD["el"])
        decoded = dsf.decode_record(raw)
        self.assertEqual(decoded.vector_slot, RECORD["vector_slot"])
        self.assertEqual(decoded.stage, RECORD["stage"])
        self.assertEqual(decoded.el, RECORD["el"])
        self.assertEqual(decoded.esr, RECORD["esr"])
        self.assertEqual(decoded.elr_offset, RECORD["elr_offset"])
        self.assertEqual(decoded.far, RECORD["far"])
        self.assertEqual(decoded.spsr, RECORD["spsr"])

    def test_invalid_records_rejected(self) -> None:
        raw = bytearray(dsf.encode_record(**RECORD))
        cases = []
        bad_magic = bytearray(raw)
        bad_magic[0] ^= 0xFF
        cases.append((bytes(bad_magic), "bad fault magic"))
        bad_version = bytearray(raw)
        bad_version[4] = 2
        cases.append((bytes(bad_version), "unsupported fault record version"))
        bad_vector = bytearray(raw)
        bad_vector[5] = 16
        bad_vector[28:30] = dsf.crc16_ccitt(bytes(bad_vector[:28])).to_bytes(
            2, "little"
        )
        cases.append((bytes(bad_vector), "vector slot 16 out of range"))
        bad_el = bytearray(raw)
        bad_el[7] = 3
        bad_el[28:30] = dsf.crc16_ccitt(bytes(bad_el[:28])).to_bytes(2, "little")
        cases.append((bytes(bad_el), "invalid exception level"))
        bad_crc = bytearray(raw)
        bad_crc[-1] ^= 1
        cases.append((bytes(bad_crc), "CRC mismatch"))
        cases.append((bytes(raw[:-1]), "must be 30 bytes"))
        for data, needle in cases:
            with self.subTest(needle=needle):
                with self.assertRaises(dsf.FaultDecodeError) as ctx:
                    dsf.decode_record(data)
                self.assertIn(needle, str(ctx.exception))

    def test_c_encoder_matches_python_codec(self) -> None:
        compiler = (
            shutil.which("clang")
            or shutil.which("gcc")
            or shutil.which("cc")
        )
        if compiler is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            harness = work / "enc.c"
            harness.write_text(
                '#include <stdio.h>\n'
                '#include <stdint.h>\n'
                '#include "raphael_early_stage.h"\n'
                "int main(void) {\n"
                "    struct raphael_early_fault_record r = {\n"
                "        .vector_slot = 5u, .stage = 2u, .el = 1u,\n"
                "        .esr = 0x96000021u, .spsr = 0x60000005u,\n"
                "        .elr_offset = 0x1420u, .far = 0x8008d3bcull\n"
                "    };\n"
                "    uint8_t b[RAPHAEL_EARLY_FAULT_RECORD_BYTES];\n"
                "    if (raphael_early_fault_encode(&r, b) != RAPHAEL_EARLY_FB_OK)\n"
                "        return 1;\n"
                "    for (unsigned i = 0; i < sizeof b; i++) printf(\"%02x\", b[i]);\n"
                "    printf(\"\\n\");\n"
                "    return 0;\n"
                "}\n",
                encoding="utf-8",
            )
            exe = work / "enc"
            cp = subprocess.run(
                [
                    compiler,
                    "-std=c11",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-O2",
                    "-fno-builtin",
                    f"-I{EARLY_DIR / 'include'}",
                    str(harness),
                    str(EARLY_SOURCE),
                    "-o",
                    str(exe),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(cp.returncode, 0, msg=cp.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, msg=run.stderr)
            self.assertEqual(
                run.stdout.strip(), dsf.encode_record(**RECORD).hex()
            )


class FaultImageDecodeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name)

    def test_ppm_roundtrip_with_scale_and_border(self) -> None:
        data = dsf.encode_record(**RECORD)
        screen = _render_screen(data, screen_w=216, screen_h=468)
        canvas = _embed(screen, border=10)
        path = self.work / "fault.ppm"
        _write_ppm(path, canvas)
        record, meta = dsf.decode_image(path)
        self.assertEqual(record.vector_slot, RECORD["vector_slot"])
        self.assertEqual(record.stage, RECORD["stage"])
        self.assertEqual(record.el, RECORD["el"])
        self.assertEqual(record.esr, RECORD["esr"])
        self.assertEqual(record.elr_offset, RECORD["elr_offset"])
        self.assertEqual(record.far, RECORD["far"])
        self.assertEqual(record.spsr, RECORD["spsr"])
        self.assertEqual(meta["rotation"], 0)
        self.assertEqual(meta["bbox"], [10, 10, 10 + 216, 10 + 468])

    def test_pgm_with_crop_and_manual_bbox(self) -> None:
        data = dsf.encode_record(**RECORD)
        screen = _render_screen(data, screen_w=216, screen_h=468)
        canvas = _embed(screen, border=10)
        # Add a larger dark surround and a bright distractor outside the crop.
        offset = 60
        outer_w = len(canvas[0]) + 2 * offset
        outer_h = len(canvas) + 2 * offset
        outer = [[5] * outer_w for _ in range(outer_h)]
        for y, row in enumerate(canvas):
            outer[offset + y][offset : offset + len(row)] = row
        for y in range(10, 40):
            for x in range(10, 40):
                outer[y][x] = 250
        path = self.work / "cropped.pgm"
        _write_pgm(path, outer)
        crop = (
            offset,
            offset,
            offset + len(canvas[0]),
            offset + len(canvas),
        )
        record, meta = dsf.decode_image(path, crop=crop, rotate=0)
        self.assertEqual(record.esr, RECORD["esr"])
        # bbox is reported relative to the cropped/rotated image.
        self.assertEqual(meta["bbox"], [10, 10, 10 + 216, 10 + 468])
        record2, meta2 = dsf.decode_image(
            path,
            crop=crop,
            rotate=0,
            bbox=(10, 10, 10 + 216, 10 + 468),
        )
        self.assertEqual(record2.far, RECORD["far"])
        self.assertEqual(meta2["bbox"], [10, 10, 10 + 216, 10 + 468])

    def test_auto_rotation_all_orientations(self) -> None:
        data = dsf.encode_record(
            vector_slot=1, stage=6, el=2, esr=0x96000021,
            elr_offset=0xFFFFFFFF, far=0x0, spsr=0x3C5,
        )
        upright = _embed(_render_screen(data, screen_w=216, screen_h=468), border=10)
        for needed in (0, 90, 180, 270):
            with self.subTest(needed=needed):
                rotated = dsf._rotate_rows(upright, (360 - needed) % 360)
                path = self.work / f"rot{needed}.ppm"
                _write_ppm(path, rotated)
                record, meta = dsf.decode_image(path)
                self.assertEqual(meta["rotation"], needed)
                self.assertEqual(record.vector_slot, 1)
                self.assertEqual(record.stage, 6)
                self.assertEqual(record.el, 2)
                self.assertEqual(record.elr_offset, 0xFFFFFFFF)
                self.assertEqual(record.spsr, 0x3C5)

    @unittest.skipUnless(HAVE_PIL, "Pillow not installed")
    def test_jpeg_roundtrip_via_pillow(self) -> None:
        from PIL import Image  # type: ignore

        data = dsf.encode_record(**RECORD)
        upright = _embed(_render_screen(data, screen_w=324, screen_h=702), border=16)
        # Rotate 90 degrees clockwise for a landscape camera-like frame.
        rotated = dsf._rotate_rows(upright, 90)
        rgb = Image.new("RGB", (len(rotated[0]), len(rotated)))
        rgb.putdata(
            [(v, v, v) for row in rotated for v in row]
        )
        path = self.work / "fault.jpg"
        rgb.save(path, quality=85)
        record, meta = dsf.decode_image(path)
        self.assertEqual(record.esr, RECORD["esr"])
        self.assertEqual(record.vector_slot, RECORD["vector_slot"])
        self.assertIn(meta["rotation"], (0, 90, 180, 270))

    def test_bad_images_and_corruption_rejected(self) -> None:
        raw = bytearray(dsf.encode_record(**RECORD))
        raw[12] ^= 0x01  # corrupt ELR offset; CRC no longer matches
        screen = _render_screen(bytes(raw), screen_w=216, screen_h=468)
        bad = self.work / "bad_crc.ppm"
        _write_ppm(bad, _embed(screen))
        with self.assertRaises(dsf.FaultDecodeError) as ctx:
            dsf.decode_image(bad, rotate=0)
        self.assertIn("CRC mismatch", str(ctx.exception))

        blank = self.work / "blank.ppm"
        _write_ppm(blank, [[128] * 120 for _ in range(200)])
        with self.assertRaises(dsf.FaultDecodeError) as ctx:
            dsf.decode_image(blank, rotate=0)
        self.assertIn("contrast", str(ctx.exception))

        tiny = self.work / "tiny.ppm"
        _write_ppm(tiny, [[255] * 8 for _ in range(8)])
        with self.assertRaises(dsf.FaultDecodeError):
            dsf.decode_image(tiny, rotate=0)

        good = _embed(_render_screen(dsf.encode_record(**RECORD), screen_w=108, screen_h=234))
        truncated = self.work / "truncated.ppm"
        _write_ppm(truncated, good)
        content = truncated.read_bytes()
        truncated.write_bytes(content[: len(content) // 2])
        with self.assertRaises(dsf.FaultDecodeError) as ctx:
            dsf.decode_image(truncated, rotate=0)
        self.assertIn("truncated", str(ctx.exception))

        with self.assertRaises(dsf.FaultDecodeError) as ctx:
            dsf.decode_image(self.work / "missing.jpg")
        self.assertIn("not found", str(ctx.exception))

        with self.assertRaises(dsf.FaultDecodeError) as ctx:
            dsf.decode_image(bad, crop=(0, 0, 1, 1), rotate=0)
        self.assertIn("fault page not decoded", str(ctx.exception))

        with self.assertRaises(dsf.FaultDecodeError):
            dsf.decode_image(bad, bbox=(0, 0, 10, 10), rotate="auto")

    def test_cli_json_and_error_exit_codes(self) -> None:
        data = dsf.encode_record(**RECORD)
        good = self.work / "good.ppm"
        _write_ppm(
            good,
            _embed(_render_screen(data, screen_w=216, screen_h=468)),
        )
        cp = subprocess.run(
            [
                sys.executable,
                str(TOOL),
                str(good),
                "--rotate",
                "0",
                "--image-base",
                "0x80080000",
                "--json",
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        info = json.loads(cp.stdout)
        self.assertEqual(info["magic"], "0x544c4652")
        self.assertEqual(info["vector_slot"], RECORD["vector_slot"])
        self.assertEqual(info["stage_name"], "header-validate")
        self.assertEqual(info["esr"], f"0x{RECORD['esr']:08x}")
        self.assertEqual(info["elr_absolute"], "0x80081420")
        self.assertEqual(info["crc_ok"], True)

        cp2 = subprocess.run(
            [sys.executable, str(TOOL), str(good), "--rotate", "0"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(cp2.returncode, 0, msg=cp2.stderr)
        self.assertIn("vector_slot: 5", cp2.stdout)
        self.assertIn("stage: 2 (header-validate)", cp2.stdout)

        blank = self.work / "blank_cli.ppm"
        _write_ppm(blank, [[100] * 100 for _ in range(100)])
        bad = subprocess.run(
            [sys.executable, str(TOOL), str(blank)],
            capture_output=True,
            text=True,
        )
        self.assertEqual(bad.returncode, 2)
        self.assertIn("decode-stage-fault:", bad.stderr)

        badarg = subprocess.run(
            [sys.executable, str(TOOL), str(good), "--threshold", "999"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(badarg.returncode, 2)
        self.assertIn("--threshold", badarg.stderr)


if __name__ == "__main__":
    unittest.main()
