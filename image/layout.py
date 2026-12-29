#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Rootfs partition geometry and sparse HFS+ layout validation (T-M2-04).

All storage numbers come from ``boards/raphael/board.toml`` (single source of
truth): the ``[storage]`` table defines the root partition, LBA range, sector
size and filesystem; ``[boot]`` optionally supplies the boot partition LBA
range used for non-overlap validation.

HFS+ structural constants follow Apple Technical Note TN1150 (HFS Plus Volume
Format): the volume header starts 1024 bytes into the volume, is 512 bytes
long, and the alternate volume header starts 1024 bytes before the end of the
volume.  The 512 KiB minimum reflects the hfsprogs ``mkfs.hfsplus`` constraint
("partition is too small (minimum is 512 KB)"), recorded in image/README.md.

No private inputs are read by this module; it only validates sourced layout
facts and derives the sparse image geometry used by image/build_rootfs.py.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

SCHEMA_VERSION = 1

# Apple TN1150, HFS Plus Volume Format (volume header layout).
HFS_PLUS_VOLUME_HEADER_OFFSET = 1024
HFS_PLUS_VOLUME_HEADER_SIZE = 512
HFS_PLUS_ALTERNATE_HEADER_DISTANCE = 1024

# hfsprogs mkfs.hfsplus minimum volume size (see image/README.md).
HFS_PLUS_MIN_VOLUME_BYTES = 512 * 1024
# HFS+ sectors/allocation blocks are expressed in 512-byte units minimum.
MIN_SECTOR_BYTES = 512
MAX_U64 = (1 << 64) - 1

PARTITION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
ROOT_FS = "hfsplus"

LAYOUT_KEYS = frozenset(
    (
        "schema_version",
        "sector_size",
        "root_partition",
        "root_fs",
        "root_lba_start",
        "root_lba_end",
        "partition_sectors",
        "partition_size_bytes",
        "image_size_bytes",
        "sparse",
        "hfsplus",
    )
)
HFS_KEYS = frozenset(
    (
        "volume_header_offset",
        "volume_header_size",
        "alternate_volume_header_offset",
    )
)


class LayoutError(ValueError):
    """A user-facing rootfs geometry/layout validation failure."""


@dataclass(frozen=True)
class RootfsLayout:
    sector_size: int
    root_partition: str
    root_fs: str
    root_lba_start: int
    root_lba_end: int
    partition_sectors: int
    partition_size_bytes: int
    image_size_bytes: int
    sparse: bool
    volume_header_offset: int
    volume_header_size: int
    alternate_volume_header_offset: int
    schema_version: int = SCHEMA_VERSION

    def to_manifest_dict(self) -> dict:
        return {
            "schema_version": self.schema_version,
            "sector_size": self.sector_size,
            "root_partition": self.root_partition,
            "root_fs": self.root_fs,
            "root_lba_start": self.root_lba_start,
            "root_lba_end": self.root_lba_end,
            "partition_sectors": self.partition_sectors,
            "partition_size_bytes": self.partition_size_bytes,
            "image_size_bytes": self.image_size_bytes,
            "sparse": self.sparse,
            "hfsplus": {
                "volume_header_offset": self.volume_header_offset,
                "volume_header_size": self.volume_header_size,
                "alternate_volume_header_offset": self.alternate_volume_header_offset,
            },
        }


@dataclass(frozen=True)
class BoardLayout:
    board_sha256: str
    device: str
    layout: RootfsLayout


def _parse_u64(value: object, field: str, *, allow_string: bool = True) -> int:
    if type(value) is int:
        number = value
    elif allow_string and isinstance(value, str):
        try:
            number = int(value, 0)
        except ValueError as exc:
            raise LayoutError(f"{field}: invalid integer {value!r}") from exc
    else:
        raise LayoutError(f"{field}: expected integer")
    if number < 0 or number > MAX_U64:
        raise LayoutError(f"{field}: out of range")
    return number


def _require_int(value: object, field: str) -> int:
    if type(value) is not int:
        raise LayoutError(f"{field}: expected integer")
    return value


def _require_partition_name(value: object, field: str) -> str:
    if not isinstance(value, str) or not PARTITION_RE.fullmatch(value):
        raise LayoutError(f"{field}: invalid partition name {value!r}")
    return value


def _require_power_of_two(value: int, field: str) -> None:
    if value < MIN_SECTOR_BYTES or value & (value - 1) != 0:
        raise LayoutError(
            f"{field}: must be a power of two >= {MIN_SECTOR_BYTES} (got {value})"
        )


def compute_layout(
    storage: object,
    boot: object = None,
    *,
    image_size_bytes: int | None = None,
) -> RootfsLayout:
    """Derive and validate the sparse rootfs image layout from board facts."""
    if not isinstance(storage, dict):
        raise LayoutError("[storage] must be a table")
    for required in (
        "sector_size",
        "root_partition",
        "root_fs",
        "root_lba_start",
        "root_lba_end",
        "root_size_bytes",
    ):
        if required not in storage:
            raise LayoutError(f"[storage].{required} is missing")

    sector_size = _require_int(storage["sector_size"], "[storage].sector_size")
    _require_power_of_two(sector_size, "[storage].sector_size")
    root_partition = _require_partition_name(
        storage["root_partition"], "[storage].root_partition"
    )
    root_fs = storage["root_fs"]
    if root_fs != ROOT_FS:
        raise LayoutError(
            f"[storage].root_fs: unsupported filesystem {root_fs!r} (expected {ROOT_FS!r})"
        )
    root_lba_start = _require_int(
        storage["root_lba_start"], "[storage].root_lba_start"
    )
    root_lba_end = _require_int(storage["root_lba_end"], "[storage].root_lba_end")
    if root_lba_start < 0 or root_lba_end < 0:
        raise LayoutError("[storage]: root LBA range must be non-negative")
    if root_lba_end < root_lba_start:
        raise LayoutError(
            f"[storage]: root_lba_end ({root_lba_end}) < root_lba_start ({root_lba_start})"
        )
    partition_sectors = root_lba_end - root_lba_start + 1
    if partition_sectors <= 0:
        raise LayoutError("[storage]: root partition has zero sectors")
    if partition_sectors > MAX_U64 // sector_size:
        raise LayoutError("[storage]: root partition size overflows 64-bit range")
    partition_size_bytes = partition_sectors * sector_size
    root_size_bytes = _parse_u64(
        storage["root_size_bytes"], "[storage].root_size_bytes"
    )
    if root_size_bytes != partition_size_bytes:
        raise LayoutError(
            "[storage]: root_size_bytes does not match root LBA geometry "
            f"({root_size_bytes} != {partition_size_bytes})"
        )

    boot_partition = storage.get("boot_partition")
    if boot_partition is not None:
        boot_name = _require_partition_name(
            boot_partition, "[storage].boot_partition"
        )
        if boot_name == root_partition:
            raise LayoutError("[storage]: boot_partition and root_partition must differ")
    boot_size_bytes = None
    if "boot_size_bytes" in storage:
        boot_size_bytes = _parse_u64(
            storage["boot_size_bytes"], "[storage].boot_size_bytes"
        )
        if boot_size_bytes <= 0:
            raise LayoutError("[storage].boot_size_bytes must be > 0")

    if boot is not None:
        if not isinstance(boot, dict):
            raise LayoutError("[boot] must be a table")
        has_boot_start = "partition_lba_start" in boot
        has_boot_end = "partition_lba_end" in boot
        if has_boot_start != has_boot_end:
            raise LayoutError(
                "[boot]: partition_lba_start and partition_lba_end must both be set"
            )
        if has_boot_start:
            boot_lba_start = _require_int(
                boot["partition_lba_start"], "[boot].partition_lba_start"
            )
            boot_lba_end = _require_int(
                boot["partition_lba_end"], "[boot].partition_lba_end"
            )
            if boot_lba_start < 0 or boot_lba_end < boot_lba_start:
                raise LayoutError("[boot]: invalid partition LBA range")
            boot_bytes = (boot_lba_end - boot_lba_start + 1) * sector_size
            if boot_size_bytes is not None and boot_size_bytes != boot_bytes:
                raise LayoutError(
                    "[storage].boot_size_bytes does not match boot LBA geometry "
                    f"({boot_size_bytes} != {boot_bytes})"
                )
            overlaps = not (
                boot_lba_end < root_lba_start or root_lba_end < boot_lba_start
            )
            if overlaps:
                raise LayoutError(
                    "[storage]: boot and root partition LBA ranges overlap"
                )

    if image_size_bytes is None:
        image_size = partition_size_bytes
    else:
        if type(image_size_bytes) is not int or image_size_bytes <= 0:
            raise LayoutError("image_size_bytes must be a positive integer")
        if image_size_bytes != partition_size_bytes:
            raise LayoutError(
                "image_size_bytes must equal the root partition size "
                f"({image_size_bytes} != {partition_size_bytes})"
            )
        image_size = image_size_bytes
    if image_size < HFS_PLUS_MIN_VOLUME_BYTES:
        raise LayoutError(
            f"image size {image_size} is below HFS+ minimum {HFS_PLUS_MIN_VOLUME_BYTES}"
        )
    if image_size % sector_size != 0:
        raise LayoutError("image size must be aligned to sector_size")
    alternate_offset = image_size - HFS_PLUS_ALTERNATE_HEADER_DISTANCE
    if alternate_offset <= HFS_PLUS_VOLUME_HEADER_OFFSET + HFS_PLUS_VOLUME_HEADER_SIZE:
        raise LayoutError("image size too small for HFS+ volume headers")

    return RootfsLayout(
        sector_size=sector_size,
        root_partition=root_partition,
        root_fs=root_fs,
        root_lba_start=root_lba_start,
        root_lba_end=root_lba_end,
        partition_sectors=partition_sectors,
        partition_size_bytes=partition_size_bytes,
        image_size_bytes=image_size,
        sparse=True,
        volume_header_offset=HFS_PLUS_VOLUME_HEADER_OFFSET,
        volume_header_size=HFS_PLUS_VOLUME_HEADER_SIZE,
        alternate_volume_header_offset=alternate_offset,
    )


def validate_layout_dict(data: object) -> list[str]:
    """Validate a manifest/layout JSON object and its internal relationships."""
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["layout must be an object"]
    keys = set(data)
    missing = sorted(LAYOUT_KEYS - keys)
    extra = sorted(keys - LAYOUT_KEYS)
    if missing:
        errors.append(f"layout missing key(s): {', '.join(missing)}")
    if extra:
        errors.append(f"layout unknown key(s): {', '.join(extra)}")
    if errors:
        return errors

    if data.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"layout.schema_version must be {SCHEMA_VERSION}")
    sector_size = data.get("sector_size")
    if type(sector_size) is not int or sector_size < MIN_SECTOR_BYTES or (
        sector_size & (sector_size - 1)
    ):
        errors.append("layout.sector_size must be a power of two >= 512")
        sector_size = None
    root_partition = data.get("root_partition")
    if not isinstance(root_partition, str) or not PARTITION_RE.fullmatch(root_partition):
        errors.append("layout.root_partition must be a valid partition name")
    if data.get("root_fs") != ROOT_FS:
        errors.append(f"layout.root_fs must be {ROOT_FS!r}")
    lba_start = data.get("root_lba_start")
    lba_end = data.get("root_lba_end")
    sectors = data.get("partition_sectors")
    partition_size = data.get("partition_size_bytes")
    image_size = data.get("image_size_bytes")
    if type(lba_start) is not int or lba_start < 0:
        errors.append("layout.root_lba_start must be a non-negative integer")
        lba_start = None
    if type(lba_end) is not int or lba_end < 0:
        errors.append("layout.root_lba_end must be a non-negative integer")
        lba_end = None
    if lba_start is not None and lba_end is not None and lba_end < lba_start:
        errors.append("layout.root_lba_end must be >= layout.root_lba_start")
        lba_end = None
    if type(sectors) is not int or sectors <= 0:
        errors.append("layout.partition_sectors must be a positive integer")
        sectors = None
    if type(partition_size) is not int or partition_size <= 0:
        errors.append("layout.partition_size_bytes must be a positive integer")
        partition_size = None
    if type(image_size) is not int or image_size <= 0:
        errors.append("layout.image_size_bytes must be a positive integer")
        image_size = None
    if data.get("sparse") is not True:
        errors.append("layout.sparse must be true")

    if lba_start is not None and lba_end is not None and sectors is not None:
        if sectors != lba_end - lba_start + 1:
            errors.append("layout.partition_sectors does not match LBA range")
    if sector_size is not None and sectors is not None and partition_size is not None:
        if partition_size != sectors * sector_size:
            errors.append("layout.partition_size_bytes does not match sectors*sector_size")
    if partition_size is not None and image_size is not None:
        if image_size != partition_size:
            errors.append("layout.image_size_bytes must equal partition_size_bytes")
    if image_size is not None:
        if image_size < HFS_PLUS_MIN_VOLUME_BYTES:
            errors.append(
                f"layout.image_size_bytes below HFS+ minimum {HFS_PLUS_MIN_VOLUME_BYTES}"
            )
        if sector_size is not None and image_size % sector_size != 0:
            errors.append("layout.image_size_bytes must be sector aligned")

    hfs = data.get("hfsplus")
    if not isinstance(hfs, dict):
        errors.append("layout.hfsplus must be an object")
    else:
        hkeys = set(hfs)
        hmissing = sorted(HFS_KEYS - hkeys)
        hextra = sorted(hkeys - HFS_KEYS)
        if hmissing:
            errors.append(f"layout.hfsplus missing key(s): {', '.join(hmissing)}")
        if hextra:
            errors.append(f"layout.hfsplus unknown key(s): {', '.join(hextra)}")
        if not hmissing and not hextra:
            if hfs.get("volume_header_offset") != HFS_PLUS_VOLUME_HEADER_OFFSET:
                errors.append("layout.hfsplus.volume_header_offset must be 1024")
            if hfs.get("volume_header_size") != HFS_PLUS_VOLUME_HEADER_SIZE:
                errors.append("layout.hfsplus.volume_header_size must be 512")
            if image_size is not None and hfs.get(
                "alternate_volume_header_offset"
            ) != image_size - HFS_PLUS_ALTERNATE_HEADER_DISTANCE:
                errors.append(
                    "layout.hfsplus.alternate_volume_header_offset does not match image size"
                )
    return errors


def load_board_layout(root: Path) -> BoardLayout:
    """Load board.toml from ``root`` and derive the validated rootfs layout."""
    board_path = Path(root) / "boards" / "raphael" / "board.toml"
    if not board_path.is_file():
        raise LayoutError(f"missing board configuration: {board_path}")
    raw = board_path.read_bytes()
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise LayoutError(f"invalid board TOML {board_path}: {exc}") from exc
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise LayoutError("board.toml: schema_version must be integer 1")
    project = data.get("project")
    if not isinstance(project, dict):
        raise LayoutError("board.toml: missing [project] table")
    device = project.get("device")
    if not isinstance(device, str) or not device.strip():
        raise LayoutError("board.toml: [project].device must be a non-empty string")
    if "storage" not in data:
        raise LayoutError("board.toml: missing [storage] table")
    boot = data.get("boot")
    layout = compute_layout(data["storage"], boot)
    return BoardLayout(
        board_sha256=hashlib.sha256(raw).hexdigest(),
        device=device,
        layout=layout,
    )


def main(argv: list[str] | None = None) -> int:
    default_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(
        description="Validate and display rootfs partition/sparse HFS+ layout "
        "derived from boards/raphael/board.toml [storage]."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("validate", "show"):
        subp = sub.add_parser(name)
        subp.add_argument("--root", default=str(default_root))
        if name == "show":
            subp.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        board = load_board_layout(Path(args.root).resolve())
    except LayoutError as exc:
        print(f"layout: FAIL: {exc}", file=sys.stderr)
        return 1
    layout = board.layout
    if args.command == "validate":
        print(
            "layout: OK "
            f"(partition={layout.root_partition} fs={layout.root_fs} "
            f"lba={layout.root_lba_start}..{layout.root_lba_end} "
            f"size_bytes={layout.image_size_bytes} sparse=true)"
        )
        return 0
    if args.json:
        print(
            json.dumps(
                {
                    "device": board.device,
                    "board_sha256": board.board_sha256,
                    "layout": layout.to_manifest_dict(),
                },
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            )
        )
    else:
        print(f"device: {board.device}")
        print(f"board sha256: {board.board_sha256}")
        print(f"partition: {layout.root_partition} ({layout.root_fs})")
        print(
            f"lba: {layout.root_lba_start}..{layout.root_lba_end} "
            f"({layout.partition_sectors} sectors x {layout.sector_size} B)"
        )
        print(f"image size: {layout.image_size_bytes} bytes (sparse)")
        print(
            "hfsplus: header_offset="
            f"{layout.volume_header_offset} header_size={layout.volume_header_size} "
            f"alternate_offset={layout.alternate_volume_header_offset}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
