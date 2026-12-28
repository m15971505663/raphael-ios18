#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""CLI for the minimal Android boot image v2 packer/validator."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from bootimg import (
    BootPackError,
    pack_boot_image,
    parse_boot_image,
    read_board_limits,
    validate_boot_image,
)

ROOT = Path(__file__).resolve().parents[2]


def _read_file(path: str) -> bytes:
    data = Path(path).read_bytes()
    return data


def cmd_pack(args: argparse.Namespace) -> int:
    board_page, boot_limit = read_board_limits(Path(args.board))
    page_size = args.page_size if args.page_size is not None else board_page
    if page_size is None:
        print("pack: --page-size is required when board.toml has no storage.sector_size", file=sys.stderr)
        return 2
    try:
        max_size = None if args.no_board_limit else boot_limit
        image = pack_boot_image(
            kernel=_read_file(args.kernel),
            ramdisk=_read_file(args.ramdisk),
            dtb=_read_file(args.dtb),
            second=_read_file(args.second) if args.second else b"",
            recovery_dtbo=_read_file(args.recovery_dtbo) if args.recovery_dtbo else b"",
            base=args.base,
            kernel_offset=args.kernel_offset,
            ramdisk_offset=args.ramdisk_offset,
            tags_offset=args.tags_offset,
            dtb_offset=args.dtb_offset,
            second_offset=args.second_offset,
            page_size=page_size,
            name=args.name,
            cmdline=args.cmdline,
            extra_cmdline=args.extra_cmdline,
            os_version=args.os_version,
            os_patch_level=args.os_patch_level,
            max_size=max_size,
        )
    except (OSError, BootPackError) as exc:
        print(f"pack: FAIL: {exc}", file=sys.stderr)
        return 1
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(image)
    parsed = parse_boot_image(image)
    print(f"pack: wrote {output} ({len(image)} bytes, {len(parsed.dtb)} B dtb, sha1 {parsed.id.hex()})")
    return 0


def cmd_inspect(args: argparse.Namespace) -> int:
    try:
        image = validate_boot_image(Path(args.image).read_bytes())
    except (OSError, BootPackError) as exc:
        print(f"inspect: FAIL: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(image.summary(), ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    board_page, boot_limit = read_board_limits(Path(args.board))
    del board_page
    try:
        data = Path(args.image).read_bytes()
        image = validate_boot_image(data, max_size=boot_limit)
    except (OSError, BootPackError) as exc:
        print(f"validate: FAIL: {exc}", file=sys.stderr)
        return 1
    print(
        f"validate: OK ({len(data)} bytes, page {image.page_size}, "
        f"sha1 {image.id.hex()})"
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--board",
        default=str(ROOT / "boards" / "raphael" / "board.toml"),
        help="board.toml used for default page size/boot partition limit",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_pack = sub.add_parser("pack", help="pack an Android boot v2 image")
    p_pack.add_argument("--kernel", required=True)
    p_pack.add_argument("--ramdisk", required=True)
    p_pack.add_argument("--dtb", required=True)
    p_pack.add_argument("--second", default=None)
    p_pack.add_argument("--recovery-dtbo", default=None)
    p_pack.add_argument("--output", "-o", required=True)
    p_pack.add_argument("--base", type=lambda s: int(s, 0), required=True)
    p_pack.add_argument("--kernel-offset", type=lambda s: int(s, 0), required=True)
    p_pack.add_argument("--ramdisk-offset", type=lambda s: int(s, 0), required=True)
    p_pack.add_argument("--second-offset", type=lambda s: int(s, 0), default=0)
    p_pack.add_argument("--tags-offset", type=lambda s: int(s, 0), required=True)
    p_pack.add_argument("--dtb-offset", type=lambda s: int(s, 0), required=True)
    p_pack.add_argument(
        "--page-size",
        type=lambda s: int(s, 0),
        default=None,
        help="page size (default: board.toml storage.sector_size)",
    )
    p_pack.add_argument("--name", required=True)
    p_pack.add_argument("--cmdline", required=True)
    p_pack.add_argument("--extra-cmdline", default="")
    p_pack.add_argument("--os-version", default=None, help="A.B.C (optional)")
    p_pack.add_argument("--os-patch-level", default=None, help="YYYY-MM (optional)")
    p_pack.add_argument("--no-board-limit", action="store_true", help="skip board boot size limit")

    p_inspect = sub.add_parser("inspect", help="print parsed boot v2 summary as JSON")
    p_inspect.add_argument("image")

    p_validate = sub.add_parser("validate", help="validate boot v2 image structure/id")
    p_validate.add_argument("image")

    # --board is a global option; also accept it after the subcommand.
    def _accept_board_after(subparser: argparse.ArgumentParser) -> None:
        subparser.add_argument("--board", default=argparse.SUPPRESS)

    for sp in (p_pack, p_inspect, p_validate):
        _accept_board_after(sp)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "pack":
        return cmd_pack(args)
    if args.command == "inspect":
        return cmd_inspect(args)
    if args.command == "validate":
        return cmd_validate(args)
    raise SystemExit(f"unknown command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
