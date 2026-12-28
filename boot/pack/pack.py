#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""CLI for the Android boot image v0/v2 packer/validator."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from bootimg import (
    BootPackError,
    SUPPORTED_HEADER_VERSIONS,
    pack_boot_image,
    parse_boot_image,
    read_board_boot,
    validate_boot_image,
)

ROOT = Path(__file__).resolve().parents[2]


def _read_file(path: str) -> bytes:
    data = Path(path).read_bytes()
    return data


def _address_kwargs(
    role: str,
    offset_value: int | None,
    board_value: int | None,
    *,
    offset_flag: str,
) -> dict[str, int]:
    if offset_value is not None:
        return {"offset": offset_value}
    if board_value is not None:
        return {"addr": board_value}
    raise BootPackError(
        f"missing {role} address: pass {offset_flag} or declare "
        f"[boot].{role}_addr in board.toml"
    )


def cmd_pack(args: argparse.Namespace) -> int:
    try:
        facts = read_board_boot(Path(args.board))
        header_version = (
            args.header_version
            if args.header_version is not None
            else (facts.header_version if facts.header_version is not None else 2)
        )
        if header_version not in SUPPORTED_HEADER_VERSIONS:
            raise BootPackError(
                f"unsupported header_version {header_version!r} (supported: 0, 2)"
            )
        page_size = args.page_size if args.page_size is not None else facts.page_size
        if page_size is None:
            print(
                "pack: --page-size is required when board.toml has no "
                "[boot].page_size or [storage].sector_size",
                file=sys.stderr,
            )
            return 2
        if args.base is not None and all(
            value is None
            for value in (
                args.kernel_offset,
                args.ramdisk_offset,
                args.tags_offset,
                args.dtb_offset,
                args.second_offset,
            )
        ):
            raise BootPackError("--base requires at least one --*-offset argument")
        max_size = None if args.no_board_limit else facts.boot_size_bytes
        base = args.base if args.base is not None else 0
        kernel_addr = _address_kwargs(
            "kernel",
            args.kernel_offset,
            facts.kernel_addr,
            offset_flag="--kernel-offset",
        )
        ramdisk_addr = _address_kwargs(
            "ramdisk",
            args.ramdisk_offset,
            facts.ramdisk_addr,
            offset_flag="--ramdisk-offset",
        )
        tags_addr = _address_kwargs(
            "tags",
            args.tags_offset,
            facts.tags_addr,
            offset_flag="--tags-offset",
        )
        second = _read_file(args.second) if args.second else b""
        if args.second:
            second_addr = _address_kwargs(
                "second",
                args.second_offset,
                facts.second_addr,
                offset_flag="--second-offset",
            )
        else:
            second_addr = (
                {"offset": args.second_offset}
                if args.second_offset is not None
                else {}
            )

        if header_version == 0:
            if args.dtb is not None:
                raise BootPackError(
                    "v0 header cannot carry dtb (omit --dtb or use --header-version 2)"
                )
            if args.recovery_dtbo is not None:
                raise BootPackError("v0 header cannot carry recovery_dtbo")
            if args.dtb_offset is not None:
                raise BootPackError("v0 header has no dtb offset/address")
            dtb = b""
            recovery_dtbo = b""
            dtb_addr: dict[str, int] = {}
        else:
            if args.dtb is None:
                raise BootPackError("--dtb is required for header version 2")
            dtb = _read_file(args.dtb)
            recovery_dtbo = (
                _read_file(args.recovery_dtbo) if args.recovery_dtbo else b""
            )
            dtb_addr = _address_kwargs(
                "dtb",
                args.dtb_offset,
                facts.dtb_addr,
                offset_flag="--dtb-offset",
            )
        image = pack_boot_image(
            kernel=_read_file(args.kernel),
            ramdisk=_read_file(args.ramdisk),
            dtb=dtb,
            second=second,
            recovery_dtbo=recovery_dtbo,
            header_version=header_version,
            base=base,
            kernel_addr=kernel_addr.get("addr"),
            kernel_offset=kernel_addr.get("offset"),
            ramdisk_addr=ramdisk_addr.get("addr"),
            ramdisk_offset=ramdisk_addr.get("offset"),
            tags_addr=tags_addr.get("addr"),
            tags_offset=tags_addr.get("offset"),
            second_addr=second_addr.get("addr"),
            second_offset=second_addr.get("offset"),
            dtb_addr=dtb_addr.get("addr"),
            dtb_offset=dtb_addr.get("offset"),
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
    print(
        f"pack: wrote {output} ({len(image)} bytes, header v{parsed.header_version}, "
        f"page {parsed.page_size}, sha1 {parsed.id.hex()})"
    )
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
    try:
        facts = read_board_boot(Path(args.board))
        data = Path(args.image).read_bytes()
        image = validate_boot_image(data, max_size=facts.boot_size_bytes)
    except (OSError, BootPackError) as exc:
        print(f"validate: FAIL: {exc}", file=sys.stderr)
        return 1
    print(
        f"validate: OK ({len(data)} bytes, header v{image.header_version}, "
        f"page {image.page_size}, sha1 {image.id.hex()})"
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
        help=(
            "board.toml used for default header version/page size/load "
            "addresses/boot partition limit"
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_pack = sub.add_parser("pack", help="pack an Android boot v0 or v2 image")
    p_pack.add_argument("--kernel", required=True)
    p_pack.add_argument("--ramdisk", required=True)
    p_pack.add_argument(
        "--dtb",
        default=None,
        help="dtb section (required for header v2; forbidden for header v0)",
    )
    p_pack.add_argument("--second", default=None)
    p_pack.add_argument("--recovery-dtbo", default=None)
    p_pack.add_argument("--output", "-o", required=True)
    p_pack.add_argument(
        "--header-version",
        type=int,
        default=None,
        choices=SUPPORTED_HEADER_VERSIONS,
        help="boot header version (default: board [boot].header_version, else 2)",
    )
    p_pack.add_argument("--base", type=lambda s: int(s, 0), default=None)
    p_pack.add_argument("--kernel-offset", type=lambda s: int(s, 0), default=None)
    p_pack.add_argument("--ramdisk-offset", type=lambda s: int(s, 0), default=None)
    p_pack.add_argument("--second-offset", type=lambda s: int(s, 0), default=None)
    p_pack.add_argument("--tags-offset", type=lambda s: int(s, 0), default=None)
    p_pack.add_argument("--dtb-offset", type=lambda s: int(s, 0), default=None)
    p_pack.add_argument(
        "--page-size",
        type=lambda s: int(s, 0),
        default=None,
        help="page size (default: board [boot].page_size or storage.sector_size)",
    )
    p_pack.add_argument("--name", required=True)
    p_pack.add_argument("--cmdline", required=True)
    p_pack.add_argument("--extra-cmdline", default="")
    p_pack.add_argument("--os-version", default=None, help="A.B.C (optional)")
    p_pack.add_argument("--os-patch-level", default=None, help="YYYY-MM (optional)")
    p_pack.add_argument("--no-board-limit", action="store_true", help="skip board boot size limit")

    p_inspect = sub.add_parser("inspect", help="print parsed boot v0/v2 summary as JSON")
    p_inspect.add_argument("image")

    p_validate = sub.add_parser("validate", help="validate boot v0/v2 image structure/id")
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
