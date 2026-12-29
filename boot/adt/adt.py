#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""CLI for the minimal Apple Device Tree generator/validator (M0)."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from adtlib import (
    AdtError,
    generate_adt,
    load_board,
    load_usb_macs_from_device_lock,
    manifest_bytes,
    parse_adt,
    resolve_template_from_lock,
    sha256_file,
    validate_adt,
)

ROOT = Path(__file__).resolve().parents[2]


def cmd_generate(args: argparse.Namespace) -> int:
    board_path = Path(args.board)
    output_path = Path(args.output)
    manifest_path = (
        Path(args.manifest)
        if args.manifest
        else output_path.with_name(output_path.name + ".manifest.json")
    )
    try:
        board_data = load_board(board_path)
        if args.template:
            template_path = Path(args.template)
            if not template_path.is_file():
                raise AdtError(f"ADT template not found: {template_path}")
        else:
            template_path, _digest = resolve_template_from_lock(ROOT)
        template_bytes = template_path.read_bytes()
        root = parse_adt(template_bytes)
        usb_mac = None
        usb_peer_mac = None
        if args.usb_mac_from_lock:
            lock_path = (
                Path(args.device_lock)
                if args.device_lock
                else ROOT / "boards" / "raphael" / "device.lock.toml"
            )
            usb_mac, usb_peer_mac = load_usb_macs_from_device_lock(lock_path)
        output_bytes, manifest = generate_adt(
            root, board_data, usb_mac=usb_mac, usb_peer_mac=usb_peer_mac
        )
        output_bytes2, _manifest2 = generate_adt(
            parse_adt(template_bytes),
            board_data,
            usb_mac=usb_mac,
            usb_peer_mac=usb_peer_mac,
        )
        if output_bytes != output_bytes2:
            raise AdtError("generation is not byte-deterministic")
    except (OSError, AdtError) as exc:
        print(f"adt generate: FAIL: {exc}", file=sys.stderr)
        return 1

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_bytes(output_bytes)
    manifest.update(
        {
            "board_sha256": sha256_file(board_path),
            "template_sha256": sha256_file(template_path),
            "output_sha256": sha256_file(output_path),
            "generated_file": output_path.name,
        }
    )
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_bytes(manifest_bytes(manifest))
    print(
        f"adt generate: wrote {output_path} ({len(output_bytes)} bytes, "
        f"sha256 {manifest['output_sha256']})"
    )
    print(f"adt manifest: {manifest_path}")
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    try:
        data = Path(args.adt).read_bytes()
        board_data = load_board(Path(args.board)) if args.board else None
        result = validate_adt(data, board_data)
    except (OSError, AdtError) as exc:
        print(f"adt validate: FAIL: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    else:
        print(
            f"adt validate: OK ({result['size']} bytes, sha256 {result['sha256']}, "
            f"nodes {result['nodes']}, props {result['properties']})"
        )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_gen = sub.add_parser("generate", help="generate an ADT from template + board.toml")
    p_gen.add_argument(
        "--template",
        default=None,
        help="private ADT template path (default: resolve from firmware.lock.toml)",
    )
    p_gen.add_argument(
        "--board",
        default=str(ROOT / "boards" / "raphael" / "board.toml"),
    )
    p_gen.add_argument(
        "--output",
        default=str(ROOT / "artifacts" / "adt" / "kernel.adt"),
    )
    p_gen.add_argument("--manifest", default=None)
    p_gen.add_argument(
        "--usb-mac-from-lock",
        action="store_true",
        help="inject runtime USB local/peer MAC properties into /chosen from the gitignored device lock (values are never printed)",
    )
    p_gen.add_argument(
        "--device-lock",
        default=None,
        help="private device lock TOML (default: boards/raphael/device.lock.toml, only used with --usb-mac-from-lock)",
    )

    p_val = sub.add_parser("validate", help="validate ADT binary structure/identity")
    p_val.add_argument("adt")
    p_val.add_argument(
        "--board",
        default=str(ROOT / "boards" / "raphael" / "board.toml"),
        help="board.toml to check identity against (empty string to skip)",
    )
    p_val.add_argument("--json", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "generate":
        return cmd_generate(args)
    if args.command == "validate":
        return cmd_validate(args)
    raise SystemExit(f"unknown command: {args.command}")


if __name__ == "__main__":
    raise SystemExit(main())
