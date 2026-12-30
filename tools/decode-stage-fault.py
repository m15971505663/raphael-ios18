#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Decode the T-M1-33 boot-chain fault page from a camera/synthetic image.

The boot chain exception handler paints a white 1080x2340 frame with a
12x20 grid of 80x100 cells (origin 60,170) encoding a 30-byte little-endian
fault record (magic "RFLT", version, vector slot, fault stage, exception
level, ESR, ELR offset from image base, FAR, SPSR, CRC-16/CCITT-FALSE).
Cell index k = row * 12 + column carries bit k of the record; bit 1 is
black, bit 0 is white.  The outer margin is white so the display rectangle
can be found from the bright pixel bounding box.

Usage:
  tools/decode-stage-fault.py IMAGE [--crop X0,Y0,X1,Y1]
      [--bbox X0,Y0,X1,Y1] [--rotate auto|0|90|180|270]
      [--threshold 0..255] [--min-contrast N] [--image-base 0x80080000]
      [--json]

PPM/PGM files are decoded with the standard library; JPEG/PNG require
Pillow (already present on the build host).  Crop coordinates refer to the
input image before rotation; bbox coordinates refer to the cropped/rotated
portrait image (bbox output is also reported in that frame) and skip
auto-detection (auto rotation is not allowed with --bbox).
"""
from __future__ import annotations

import argparse
import json
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

MAGIC = 0x544C4652  # bytes 'R','F','L','T'
VERSION = 1
RECORD_BYTES = 30
GRID_COLS = 12
GRID_ROWS = 20
SCREEN_WIDTH = 1080
SCREEN_HEIGHT = 2340
GRID_X = 60
GRID_Y = 170
CELL_WIDTH = 80
CELL_HEIGHT = 100
CELLS = GRID_COLS * GRID_ROWS

VECTOR_NAMES = [
    "current EL SP0, synchronous",
    "current EL SP0, IRQ",
    "current EL SP0, FIQ",
    "current EL SP0, SError",
    "current EL SPx, synchronous",
    "current EL SPx, IRQ",
    "current EL SPx, FIQ",
    "current EL SPx, SError",
    "lower EL AArch64, synchronous",
    "lower EL AArch64, IRQ",
    "lower EL AArch64, FIQ",
    "lower EL AArch64, SError",
    "lower EL AArch32, synchronous",
    "lower EL AArch32, IRQ",
    "lower EL AArch32, FIQ",
    "lower EL AArch32, SError",
]

# Mirrors enum raphael_device_fault_stage in
# boot/device/include/raphael_device_image.h.
STAGE_NAMES = {
    0: "unknown",
    1: "boot-entry",
    2: "header-validate",
    3: "header-ok",
    4: "payload-prepare",
    5: "payload-ok",
    6: "stage1-handoff",
    7: "stage1-prepare",
    8: "stage1-prepared",
}

ESR_EC_NAMES = {
    0x00: "unknown reason",
    0x01: "WFI/WFE trapped",
    0x07: "FP/SIMD access trapped",
    0x0E: "illegal execution state",
    0x15: "SVC from AArch64",
    0x18: "MSR/MRS/system instruction trapped",
    0x20: "instruction abort from lower EL",
    0x21: "instruction abort from same EL",
    0x22: "PC alignment fault",
    0x24: "data abort from lower EL",
    0x25: "data abort from same EL",
    0x26: "SP alignment fault",
    0x2C: "FP/SIMD exception",
    0x3C: "BRK instruction",
}


class FaultDecodeError(ValueError):
    """Raised when an image cannot be decoded as a valid fault page."""


@dataclass(frozen=True)
class FaultRecord:
    magic: int
    version: int
    vector_slot: int
    stage: int
    el: int
    esr: int
    elr_offset: int
    far: int
    spsr: int
    crc: int

    def to_dict(self, image_base: int | None = None) -> dict[str, object]:
        ec = (self.esr >> 26) & 0x3F
        iss = self.esr & 0x1FFFFFF
        result: dict[str, object] = {
            "magic": f"0x{self.magic:08x}",
            "version": self.version,
            "vector_slot": self.vector_slot,
            "vector_name": (
                VECTOR_NAMES[self.vector_slot]
                if 0 <= self.vector_slot < len(VECTOR_NAMES)
                else "invalid"
            ),
            "stage": self.stage,
            "stage_name": STAGE_NAMES.get(self.stage, "invalid"),
            "el": self.el,
            "esr": f"0x{self.esr:08x}",
            "esr_ec": f"0x{ec:02x}",
            "esr_ec_name": ESR_EC_NAMES.get(ec, "unknown"),
            "esr_iss": f"0x{iss:07x}",
            "elr_offset": f"0x{self.elr_offset:08x}",
            "far": f"0x{self.far:016x}",
            "spsr": f"0x{self.spsr:08x}",
            "crc": f"0x{self.crc:04x}",
        }
        if self.elr_offset != 0xFFFFFFFF and image_base is not None:
            result["elr_absolute"] = f"0x{image_base + self.elr_offset:x}"
        else:
            result["elr_absolute"] = None
        return result


def crc16_ccitt(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte << 8
        for _ in range(8):
            if crc & 0x8000:
                crc = ((crc << 1) ^ 0x1021) & 0xFFFF
            else:
                crc = (crc << 1) & 0xFFFF
    return crc


def encode_record(
    *,
    vector_slot: int,
    stage: int,
    el: int,
    esr: int,
    elr_offset: int,
    far: int,
    spsr: int,
) -> bytes:
    body = struct.pack(
        "<IBBBBIIQI",
        MAGIC,
        VERSION,
        vector_slot & 0xFF,
        stage & 0xFF,
        el & 0xFF,
        esr & 0xFFFFFFFF,
        elr_offset & 0xFFFFFFFF,
        far & 0xFFFFFFFFFFFFFFFF,
        spsr & 0xFFFFFFFF,
    )
    assert len(body) == 28
    return body + struct.pack("<H", crc16_ccitt(body))


def decode_record(data: bytes) -> FaultRecord:
    if len(data) != RECORD_BYTES:
        raise FaultDecodeError(
            f"fault record must be {RECORD_BYTES} bytes, got {len(data)}"
        )
    (
        magic,
        version,
        vector_slot,
        stage,
        el,
        esr,
        elr_offset,
        far,
        spsr,
        crc,
    ) = struct.unpack("<IBBBBIIQIH", data)
    if magic != MAGIC:
        raise FaultDecodeError(
            f"bad fault magic 0x{magic:08x} (expected 0x{MAGIC:08x} 'RFLT')"
        )
    if version != VERSION:
        raise FaultDecodeError(
            f"unsupported fault record version {version} (expected {VERSION})"
        )
    if vector_slot >= len(VECTOR_NAMES):
        raise FaultDecodeError(f"vector slot {vector_slot} out of range 0..15")
    if el not in (1, 2):
        raise FaultDecodeError(f"invalid exception level {el} (expected 1 or 2)")
    expected_crc = crc16_ccitt(data[:28])
    if crc != expected_crc:
        raise FaultDecodeError(
            f"CRC mismatch: record 0x{crc:04x} != computed 0x{expected_crc:04x}"
        )
    return FaultRecord(
        magic=magic,
        version=version,
        vector_slot=vector_slot,
        stage=stage,
        el=el,
        esr=esr,
        elr_offset=elr_offset,
        far=far,
        spsr=spsr,
        crc=crc,
    )


def _parse_netpbm(path: Path) -> tuple[int, int, list[list[int]]]:
    raw = path.read_bytes()
    if len(raw) < 2 or raw[0:1] != b"P":
        raise FaultDecodeError("unsupported image format (use PPM/PGM or Pillow)")
    magic = raw[:2]
    if magic not in (b"P5", b"P6"):
        raise FaultDecodeError("only binary PGM (P5) and PPM (P6) are built in")
    idx = 2
    tokens: list[int] = []
    while len(tokens) < 3:
        while idx < len(raw) and raw[idx] in b" \t\r\n":
            idx += 1
        if idx < len(raw) and raw[idx] == ord("#"):
            while idx < len(raw) and raw[idx] not in b"\r\n":
                idx += 1
            continue
        if idx >= len(raw):
            raise FaultDecodeError("truncated PPM/PGM header")
        start = idx
        while idx < len(raw) and raw[idx] not in b" \t\r\n":
            idx += 1
        try:
            tokens.append(int(raw[start:idx]))
        except ValueError as exc:
            raise FaultDecodeError("invalid PPM/PGM header number") from exc
    if idx >= len(raw) or raw[idx] not in b" \t\r\n":
        raise FaultDecodeError("invalid PPM/PGM header separator")
    idx += 1
    width, height, maxval = tokens
    if width <= 0 or height <= 0 or maxval != 255:
        raise FaultDecodeError("unsupported PPM/PGM dimensions/maxval (need maxval 255)")
    channels = 1 if magic == b"P5" else 3
    expected = width * height * channels
    payload = raw[idx:]
    if len(payload) < expected:
        raise FaultDecodeError(
            f"truncated PPM/PGM payload: {len(payload)} < {expected}"
        )
    payload = payload[:expected]
    rows: list[list[int]] = []
    if channels == 1:
        for y in range(height):
            rows.append(list(payload[y * width : (y + 1) * width]))
    else:
        for y in range(height):
            row: list[int] = []
            base = y * width * 3
            for x in range(width):
                r = payload[base + x * 3]
                g = payload[base + x * 3 + 1]
                b = payload[base + x * 3 + 2]
                row.append((299 * r + 587 * g + 114 * b + 500) // 1000)
            rows.append(row)
    return width, height, rows


def load_luma(path: Path) -> list[list[int]]:
    """Load an image as 8-bit grayscale rows."""
    if not path.is_file():
        raise FaultDecodeError(f"image not found: {path}")
    try:
        from PIL import Image  # type: ignore

        with Image.open(path) as image:
            gray = image.convert("L")
            width, height = gray.size
            data = gray.tobytes()
        if width <= 0 or height <= 0:
            raise FaultDecodeError("image has zero dimensions")
        return [list(data[y * width : (y + 1) * width]) for y in range(height)]
    except ImportError:
        _, _, rows = _parse_netpbm(path)
        return rows
    except FaultDecodeError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise FaultDecodeError(f"cannot decode image {path}: {exc}") from exc


def _crop_rows(
    rows: list[list[int]], crop: tuple[int, int, int, int]
) -> list[list[int]]:
    height = len(rows)
    width = len(rows[0]) if height else 0
    x0, y0, x1, y1 = crop
    if not (0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height):
        raise FaultDecodeError(
            f"crop {crop} outside image bounds {width}x{height}"
        )
    return [row[x0:x1] for row in rows[y0:y1]]


def _rotate_rows(rows: list[list[int]], degrees: int) -> list[list[int]]:
    if degrees == 0:
        return rows
    height = len(rows)
    width = len(rows[0]) if height else 0
    if degrees == 90:
        return [
            [rows[height - 1 - x][y] for x in range(height)]
            for y in range(width)
        ]
    if degrees == 180:
        return [list(reversed(row)) for row in reversed(rows)]
    if degrees == 270:
        return [
            [rows[x][width - 1 - y] for x in range(height)]
            for y in range(width)
        ]
    raise FaultDecodeError(f"unsupported rotation {degrees}")


def _otsu_threshold(rows: list[list[int]]) -> int:
    hist = [0] * 256
    total = 0
    for row in rows:
        for value in row:
            hist[value] += 1
            total += 1
    if total == 0:
        raise FaultDecodeError("empty image")
    sum_all = sum(i * hist[i] for i in range(256))
    sum_bg = 0.0
    weight_bg = 0
    best_var = -1.0
    best_threshold = 128
    for threshold in range(256):
        weight_bg += hist[threshold]
        if weight_bg == 0:
            continue
        weight_fg = total - weight_bg
        if weight_fg == 0:
            break
        sum_bg += threshold * hist[threshold]
        mean_bg = sum_bg / weight_bg
        mean_fg = (sum_all - sum_bg) / weight_fg
        var_between = weight_bg * weight_fg * (mean_bg - mean_fg) ** 2
        if var_between > best_var:
            best_var = var_between
            best_threshold = threshold + 1
    return best_threshold


def find_screen_bbox(
    rows: list[list[int]], threshold: int, min_row_hits: int = 2
) -> tuple[int, int, int, int]:
    height = len(rows)
    width = len(rows[0]) if height else 0
    bright_rows = [0] * height
    bright_cols = [0] * width
    for y, row in enumerate(rows):
        hits = 0
        for x, value in enumerate(row):
            if value >= threshold:
                bright_cols[x] += 1
                hits += 1
        bright_rows[y] = hits
    active_rows = [y for y, hits in enumerate(bright_rows) if hits >= min_row_hits]
    active_cols = [x for x, hits in enumerate(bright_cols) if hits >= min_row_hits]
    if not active_rows or not active_cols:
        raise FaultDecodeError("no bright screen frame found (check crop/threshold)")
    return (
        active_cols[0],
        active_rows[0],
        active_cols[-1] + 1,
        active_rows[-1] + 1,
    )


def _median(values: list[int]) -> int:
    ordered = sorted(values)
    return ordered[len(ordered) // 2]


def decode_pattern(
    rows: list[list[int]],
    *,
    bbox: tuple[int, int, int, int] | None = None,
    threshold: int | None = None,
    min_contrast: int = 40,
) -> tuple[FaultRecord, dict[str, object]]:
    if threshold is None:
        threshold = _otsu_threshold(rows)
    if bbox is None:
        bbox = find_screen_bbox(rows, threshold)
    bx0, by0, bx1, by1 = bbox
    height = len(rows)
    width = len(rows[0]) if height else 0
    if not (0 <= bx0 < bx1 <= width and 0 <= by0 < by1 <= height):
        raise FaultDecodeError(f"bbox {bbox} outside rotated image {width}x{height}")
    if bx1 - bx0 < GRID_COLS * 2 or by1 - by0 < GRID_ROWS * 2:
        raise FaultDecodeError(f"screen bbox {bbox} too small to sample {GRID_COLS}x{GRID_ROWS} cells")
    sx = (bx1 - bx0) / SCREEN_WIDTH
    sy = (by1 - by0) / SCREEN_HEIGHT
    medians: list[int] = []
    for row in range(GRID_ROWS):
        for col in range(GRID_COLS):
            lx0 = GRID_X + col * CELL_WIDTH
            ly0 = GRID_Y + row * CELL_HEIGHT
            # Sample central 50% of the cell to survive camera blur/edges.
            x0 = int(bx0 + (lx0 + CELL_WIDTH * 0.25) * sx)
            x1 = int(bx0 + (lx0 + CELL_WIDTH * 0.75) * sx)
            y0 = int(by0 + (ly0 + CELL_HEIGHT * 0.25) * sy)
            y1 = int(by0 + (ly0 + CELL_HEIGHT * 0.75) * sy)
            x0 = max(bx0, min(bx1 - 1, x0))
            x1 = max(x0 + 1, min(bx1, x1))
            y0 = max(by0, min(by1 - 1, y0))
            y1 = max(y0 + 1, min(by1, y1))
            samples: list[int] = []
            for y in range(y0, y1):
                samples.extend(rows[y][x0:x1])
            if not samples:
                raise FaultDecodeError("empty cell sample (bbox too small)")
            medians.append(_median(samples))
    low = min(medians)
    high = max(medians)
    contrast = high - low
    if contrast < min_contrast:
        raise FaultDecodeError(
            f"insufficient black/white contrast {contrast} (< {min_contrast})"
        )
    split = (low + high) // 2
    data = bytearray(RECORD_BYTES)
    for index, value in enumerate(medians):
        if value < split:  # bit 1 = black
            data[index // 8] |= 1 << (index % 8)
    record = decode_record(bytes(data))
    meta: dict[str, object] = {
        "bbox": [bx0, by0, bx1, by1],
        "threshold": threshold,
        "contrast": contrast,
        "split": split,
    }
    return record, meta


def decode_image(
    path: Path,
    *,
    crop: tuple[int, int, int, int] | None = None,
    bbox: tuple[int, int, int, int] | None = None,
    rotate: int | str = "auto",
    threshold: int | None = None,
    min_contrast: int = 40,
) -> tuple[FaultRecord, dict[str, object]]:
    rows = load_luma(path)
    if crop is not None:
        rows = _crop_rows(rows, crop)
    if rotate == "auto":
        if bbox is not None:
            raise FaultDecodeError("--bbox requires an explicit --rotate")
        candidates = [0, 90, 180, 270]
    else:
        if rotate not in (0, 90, 180, 270):
            raise FaultDecodeError(f"invalid rotation {rotate!r}")
        candidates = [int(rotate)]
    errors: list[str] = []
    for degrees in candidates:
        rotated = _rotate_rows(rows, int(degrees))
        try:
            record, meta = decode_pattern(
                rotated,
                bbox=bbox,
                threshold=threshold,
                min_contrast=min_contrast,
            )
        except FaultDecodeError as exc:
            errors.append(f"rotate {degrees}: {exc}")
            continue
        meta["rotation"] = int(degrees)
        return record, meta
    raise FaultDecodeError("fault page not decoded: " + "; ".join(errors))


def _parse_crop(text: str) -> tuple[int, int, int, int]:
    parts = text.split(",")
    if len(parts) != 4:
        raise argparse.ArgumentTypeError("expected X0,Y0,X1,Y1")
    try:
        values = tuple(int(part, 0) for part in parts)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("crop values must be integers") from exc
    return values  # type: ignore[return-value]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("image", type=Path, help="camera frame or synthetic image (PPM/PGM/PNG/JPEG)")
    parser.add_argument("--crop", type=_parse_crop, default=None, help="X0,Y0,X1,Y1 in input image pixels (before rotation)")
    parser.add_argument("--bbox", type=_parse_crop, default=None, help="screen X0,Y0,X1,Y1 in cropped/rotated portrait image (skip auto-detect)")
    parser.add_argument("--rotate", default="auto", help="clockwise rotation: auto|0|90|180|270 (default auto)")
    parser.add_argument("--threshold", type=int, default=None, help="bright/dark threshold 0..255 (default Otsu)")
    parser.add_argument("--min-contrast", type=int, default=40, help="minimum cell median contrast (default 40)")
    parser.add_argument("--image-base", type=lambda s: int(s, 0), default=None, help="optional load base to print absolute ELR")
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    args = parser.parse_args(argv)

    rotate: int | str
    if args.rotate == "auto":
        rotate = "auto"
    else:
        try:
            rotate = int(args.rotate, 0)
        except ValueError:
            print(f"decode-stage-fault: invalid --rotate {args.rotate!r}", file=sys.stderr)
            return 2
    if args.threshold is not None and not (0 <= args.threshold <= 255):
        print("decode-stage-fault: --threshold must be 0..255", file=sys.stderr)
        return 2
    try:
        record, meta = decode_image(
            args.image,
            crop=args.crop,
            bbox=args.bbox,
            rotate=rotate,
            threshold=args.threshold,
            min_contrast=args.min_contrast,
        )
    except FaultDecodeError as exc:
        print(f"decode-stage-fault: {exc}", file=sys.stderr)
        return 2
    decoded = record.to_dict(image_base=args.image_base)
    decoded["crc_ok"] = True
    decoded["rotation"] = meta["rotation"]
    decoded["bbox"] = meta["bbox"]
    decoded["contrast"] = meta["contrast"]
    if args.json:
        print(json.dumps(decoded, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(f"fault page decoded (rotation {meta['rotation']}, bbox {meta['bbox']}, contrast {meta['contrast']})")
        print(f"magic: 0x{record.magic:08x} (RFLT) version: {record.version} crc: 0x{record.crc:04x} (ok)")
        print(f"vector_slot: {record.vector_slot} ({decoded['vector_name']})")
        print(f"stage: {record.stage} ({decoded['stage_name']})")
        print(f"el: {record.el}")
        print(f"esr: 0x{record.esr:08x} (EC=0x{(record.esr >> 26) & 0x3f:02x} {decoded['esr_ec_name']}, ISS=0x{record.esr & 0x1ffffff:07x})")
        if record.elr_offset == 0xFFFFFFFF:
            print("elr_offset: 0xffffffff (outside image base)")
        elif args.image_base is not None:
            print(f"elr_offset: 0x{record.elr_offset:08x} (absolute 0x{args.image_base + record.elr_offset:x})")
        else:
            print(f"elr_offset: 0x{record.elr_offset:08x} (pass --image-base for absolute ELR)")
        print(f"far: 0x{record.far:016x}")
        print(f"spsr: 0x{record.spsr:08x}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
