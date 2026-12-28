#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Deterministic stage0 payload generator and validator (T-M1-17).

Builds the exact little-endian payload parsed by boot/stage0/src/stage0.c:

  raphael_stage0_payload_header_t (72 bytes)
  raphael_boot_memory_region_t regions[region_count] (24 bytes each)

The payload header carries the one-shot boot request, next-stage entry and
ADT base/size; regions describe the loader memory map.  Every rule mirrors
boot/stage0/include/stage0.h plus the profile-name policy shared by
boot/menu/config.py and boot/darwin/config.py.  Output is deterministic
(no wall-clock time or host-specific data) and malformed/out-of-bounds
inputs are rejected with PayloadError before any bytes are emitted.

The host-integration layout used by boot/integrate.py is a structural
placeholder (same synthetic fixture addresses as
boot/stage0/tests/test_stage0.c); it is not a device memory map.  Real
ABL/RAM addresses remain pending T-M1-16 evidence.
"""
from __future__ import annotations

import argparse
import hashlib
import re
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

# Must stay in sync with boot/stage0/include/stage0.h and
# boot/common/include/raphael_boot_contract.h (verified by host tests).
PAYLOAD_MAGIC = 0x31305352  # "RS01" little-endian
FORMAT_VERSION = 1
CONTRACT_VERSION = 1
HEADER_SIZE = 72
REGION_SIZE = 24
PROFILE_NAME_MAX = 16
MAX_REGIONS = 32
MAX_U64 = (1 << 64) - 1
HANDOFF_ALIGN = 8
ENTRY_ALIGN = 4
ADT_ALIGN = 4  # boot/darwin requires 4-byte aligned ADT base

REQUEST_NONE = 0
REQUEST_PROFILE = 1

KIND_USABLE = 0
KIND_RESERVED = 1
KIND_BOOTLOADER = 2
KIND_KERNEL = 3
KIND_ADT = 4
KIND_NAMES = {
    "usable": KIND_USABLE,
    "reserved": KIND_RESERVED,
    "bootloader": KIND_BOOTLOADER,
    "kernel": KIND_KERNEL,
    "adt": KIND_ADT,
}
EXECUTABLE_REGION_KINDS = (KIND_USABLE, KIND_RESERVED, KIND_BOOTLOADER)

PROFILE_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
REQUEST_KIND_NAMES = {"none": REQUEST_NONE, "profile": REQUEST_PROFILE}

HEADER_FORMAT = "<IHHIIQQQII16sII"
REGION_FORMAT = "<QQII"
assert struct.calcsize(HEADER_FORMAT) == HEADER_SIZE
assert struct.calcsize(REGION_FORMAT) == REGION_SIZE

# Host-integration placeholder layout addresses (not hardware facts).  They
# match the synthetic fixture map in boot/stage0/tests/test_stage0.c so the
# generator and C parser exercise identical shapes until the real ABL/RAM
# memory map is sourced in T-M1-16.
INTEGRATION_LAYOUT_NOTE = (
    "host contract placeholder layout (synthetic fixture addresses); "
    "not a device memory map (pending T-M1-16)"
)
INTEGRATION_NEXT_ENTRY = 0x90000000
INTEGRATION_ADT_BASE = 0x91000000
INTEGRATION_ADT_MIN_SIZE = 0x40000
INTEGRATION_ADT_ALIGN = 0x1000
INTEGRATION_ADT_MAX_SIZE = 0x1000000
INTEGRATION_BOOTLOADER = (0x80000000, 0x200000)
INTEGRATION_USABLE = (0x90000000, 0x100000)
INTEGRATION_KERNEL = (0x92000000, 0x200000)


class PayloadError(ValueError):
    """Raised when payload input is malformed or out of bounds."""


@dataclass(frozen=True)
class MemoryRegion:
    base: int
    size: int
    kind: int
    attributes: int = 0


@dataclass(frozen=True)
class Stage0Layout:
    regions: tuple[MemoryRegion, ...]
    next_entry: int
    adt_base: int
    adt_size: int


@dataclass(frozen=True)
class ParsedPayload:
    format_version: int
    header_size: int
    total_size: int
    flags: int
    next_entry: int
    adt_base: int
    adt_size: int
    request_kind: int
    request_profile: str
    regions: tuple[MemoryRegion, ...]
    reserved: int


def _require_int(value: object, label: str) -> int:
    if type(value) is not int:
        raise PayloadError(f"{label} must be an integer")
    return value


def _require_u64(value: object, label: str, *, nonzero: bool = False) -> int:
    number = _require_int(value, label)
    if number < 0 or number > MAX_U64:
        raise PayloadError(f"{label} must fit in an unsigned 64-bit integer")
    if nonzero and number == 0:
        raise PayloadError(f"{label} must be non-zero")
    return number


def _require_u32(value: object, label: str) -> int:
    number = _require_int(value, label)
    if number < 0 or number > 0xFFFFFFFF:
        raise PayloadError(f"{label} must fit in an unsigned 32-bit integer")
    return number


def _normalize_kind(value: object, label: str) -> int:
    if isinstance(value, str):
        key = value.strip().lower()
        if key not in KIND_NAMES:
            raise PayloadError(
                f"{label} must be one of {', '.join(sorted(KIND_NAMES))}"
            )
        return KIND_NAMES[key]
    number = _require_int(value, label)
    if number < KIND_USABLE or number > KIND_ADT:
        raise PayloadError(f"{label} must be in range {KIND_USABLE}..{KIND_ADT}")
    return number


def normalize_region(value: object, index: int) -> MemoryRegion:
    """Normalize a MemoryRegion/dict/3-or-4 tuple into a validated region."""
    label = f"regions[{index}]"
    if isinstance(value, MemoryRegion):
        base, size, kind, attributes = (
            value.base,
            value.size,
            value.kind,
            value.attributes,
        )
    elif isinstance(value, dict):
        unknown = sorted(set(value) - {"base", "size", "kind", "attributes"})
        if unknown:
            raise PayloadError(f"{label} has unknown field(s): {', '.join(unknown)}")
        if not all(key in value for key in ("base", "size", "kind")):
            raise PayloadError(f"{label} requires base, size and kind")
        base = value["base"]
        size = value["size"]
        kind = value["kind"]
        attributes = value.get("attributes", 0)
    elif isinstance(value, (tuple, list)):
        if len(value) not in (3, 4):
            raise PayloadError(
                f"{label} must be (base, size, kind[, attributes])"
            )
        base, size, kind = value[0], value[1], value[2]
        attributes = value[3] if len(value) == 4 else 0
    else:
        raise PayloadError(f"{label} must be MemoryRegion, dict or tuple")

    normalized_base = _require_u64(base, f"{label}.base")
    normalized_size = _require_u64(size, f"{label}.size", nonzero=True)
    normalized_kind = _normalize_kind(kind, f"{label}.kind")
    normalized_attributes = _require_u32(attributes, f"{label}.attributes")
    if normalized_attributes != 0:
        raise PayloadError(f"{label}.attributes must be 0")
    if normalized_base + normalized_size > MAX_U64:
        raise PayloadError(f"{label} base+size overflows 64 bits")
    return MemoryRegion(
        normalized_base, normalized_size, normalized_kind, normalized_attributes
    )


def _normalize_request(
    request_kind: object, profile: object
) -> tuple[int, bytes]:
    if isinstance(request_kind, str):
        key = request_kind.strip().lower()
        if key not in REQUEST_KIND_NAMES:
            raise PayloadError(
                f"request kind must be one of {', '.join(REQUEST_KIND_NAMES)}"
            )
        normalized_kind = REQUEST_KIND_NAMES[key]
    else:
        normalized_kind = _require_int(request_kind, "request kind")
        if normalized_kind not in (REQUEST_NONE, REQUEST_PROFILE):
            raise PayloadError(
                f"request kind must be {REQUEST_NONE} (none) or "
                f"{REQUEST_PROFILE} (profile)"
            )

    if normalized_kind == REQUEST_NONE:
        if profile not in (None, ""):
            raise PayloadError("NONE request must not carry a profile name")
        return normalized_kind, b"\0" * PROFILE_NAME_MAX

    if not isinstance(profile, str) or not profile:
        raise PayloadError("PROFILE request requires a non-empty profile name")
    if len(profile) >= PROFILE_NAME_MAX:
        raise PayloadError(
            f"profile name {profile!r} must be shorter than {PROFILE_NAME_MAX} bytes"
        )
    if not PROFILE_NAME_RE.fullmatch(profile):
        raise PayloadError(
            f"profile name {profile!r} must match {PROFILE_NAME_RE.pattern}"
        )
    raw = profile.encode("ascii")
    return normalized_kind, raw.ljust(PROFILE_NAME_MAX, b"\0")


def _validate_layout(
    regions: list[MemoryRegion] | tuple[MemoryRegion, ...],
    next_entry: int,
    adt_base: int,
    adt_size: int,
) -> None:
    if not (1 <= len(regions) <= MAX_REGIONS):
        raise PayloadError(
            f"region count must be in 1..{MAX_REGIONS} (got {len(regions)})"
        )
    for index, region in enumerate(regions):
        label = f"regions[{index}]"
        if region.size == 0:
            raise PayloadError(f"{label}.size must be > 0")
        if region.kind < KIND_USABLE or region.kind > KIND_ADT:
            raise PayloadError(f"{label}.kind is invalid")
        if region.attributes != 0:
            raise PayloadError(f"{label}.attributes must be 0")
        end = region.base + region.size
        if end > MAX_U64:
            raise PayloadError(f"{label} base+size overflows 64 bits")
        for previous in range(index):
            other = regions[previous]
            other_end = other.base + other.size
            if region.base < other_end and other.base < end:
                raise PayloadError(
                    f"{label} overlaps regions[{previous}] "
                    f"([0x{region.base:x}, 0x{end:x}) vs "
                    f"[0x{other.base:x}, 0x{other_end:x}))"
                )

    if next_entry == 0 or (next_entry & (ENTRY_ALIGN - 1)) != 0:
        raise PayloadError("next_entry must be non-zero and 4-byte aligned")
    entry_ok = False
    for region in regions:
        if region.kind not in EXECUTABLE_REGION_KINDS or region.size < ENTRY_ALIGN:
            continue
        if (
            next_entry >= region.base
            and next_entry - region.base <= region.size - ENTRY_ALIGN
        ):
            entry_ok = True
    if not entry_ok:
        raise PayloadError(
            "next_entry must fall inside a USABLE/RESERVED/BOOTLOADER region "
            "with at least 4 bytes remaining"
        )

    if adt_base == 0 or adt_size == 0:
        raise PayloadError("ADT base and size must be non-zero")
    if adt_base + adt_size > MAX_U64:
        raise PayloadError("ADT base+size overflows 64 bits")
    if (adt_base & (ADT_ALIGN - 1)) != 0:
        raise PayloadError("ADT base must be 4-byte aligned (boot/darwin contract)")
    adt_end = adt_base + adt_size
    adt_ok = False
    for region in regions:
        if region.kind != KIND_ADT:
            continue
        region_end = region.base + region.size
        if region.base <= adt_base and adt_end <= region_end:
            adt_ok = True
    if not adt_ok:
        raise PayloadError(
            "ADT [base, base+size) must be contained in one ADT-kind region"
        )


def build_payload(
    *,
    regions: object,
    next_entry: int,
    adt_base: int,
    adt_size: int,
    request_kind: object = REQUEST_NONE,
    profile: str | None = None,
) -> bytes:
    """Build a deterministic stage0 payload or raise PayloadError."""
    if not isinstance(regions, (list, tuple)):
        raise PayloadError("regions must be a list or tuple")
    normalized_regions = tuple(
        normalize_region(item, index) for index, item in enumerate(regions)
    )
    normalized_next_entry = _require_u64(next_entry, "next_entry", nonzero=True)
    normalized_adt_base = _require_u64(adt_base, "adt_base", nonzero=True)
    normalized_adt_size = _require_u64(adt_size, "adt_size", nonzero=True)
    _validate_layout(
        normalized_regions,
        normalized_next_entry,
        normalized_adt_base,
        normalized_adt_size,
    )
    normalized_kind, profile_field = _normalize_request(request_kind, profile)
    total_size = HEADER_SIZE + len(normalized_regions) * REGION_SIZE

    header = struct.pack(
        HEADER_FORMAT,
        PAYLOAD_MAGIC,
        FORMAT_VERSION,
        HEADER_SIZE,
        total_size,
        0,
        normalized_next_entry,
        normalized_adt_base,
        normalized_adt_size,
        CONTRACT_VERSION,
        normalized_kind,
        profile_field,
        len(normalized_regions),
        0,
    )
    body = b"".join(
        struct.pack(REGION_FORMAT, r.base, r.size, r.kind, r.attributes)
        for r in normalized_regions
    )
    return header + body


def parse_payload(data: bytes | bytearray | memoryview) -> ParsedPayload:
    """Parse and validate an exact stage0 payload per boot/stage0 contract."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise PayloadError("payload must be bytes-like")
    raw = bytes(data)
    if len(raw) < HEADER_SIZE:
        raise PayloadError(
            f"payload too short: {len(raw)} bytes (need at least {HEADER_SIZE})"
        )
    if len(raw) > 0xFFFFFFFF:
        raise PayloadError("payload exceeds 32-bit total_size field")
    (
        magic,
        format_version,
        header_size,
        total_size,
        flags,
        next_entry,
        adt_base,
        adt_size,
        request_version,
        request_kind,
        profile_field,
        region_count,
        reserved,
    ) = struct.unpack_from(HEADER_FORMAT, raw, 0)

    if magic != PAYLOAD_MAGIC:
        raise PayloadError(
            f"bad magic 0x{magic:08x} (expected 0x{PAYLOAD_MAGIC:08x})"
        )
    if format_version != FORMAT_VERSION:
        raise PayloadError(
            f"bad format_version {format_version} (expected {FORMAT_VERSION})"
        )
    if header_size != HEADER_SIZE:
        raise PayloadError(
            f"bad header_size {header_size} (expected {HEADER_SIZE})"
        )
    if total_size != len(raw):
        raise PayloadError(
            f"total_size {total_size} does not match payload size {len(raw)}"
        )
    if flags != 0:
        raise PayloadError("flags must be 0")
    if reserved != 0:
        raise PayloadError("reserved must be 0")
    if request_version != CONTRACT_VERSION:
        raise PayloadError(
            f"bad request contract version {request_version} "
            f"(expected {CONTRACT_VERSION})"
        )
    if request_kind not in (REQUEST_NONE, REQUEST_PROFILE):
        raise PayloadError(f"invalid request kind {request_kind}")
    if region_count < 1 or region_count > MAX_REGIONS:
        raise PayloadError(
            f"region_count {region_count} outside 1..{MAX_REGIONS}"
        )
    expected_size = HEADER_SIZE + region_count * REGION_SIZE
    if expected_size != total_size:
        raise PayloadError(
            f"total_size {total_size} does not match 72 + 24*{region_count} "
            f"= {expected_size}"
        )

    profile_bytes = bytes(profile_field)
    if request_kind == REQUEST_NONE:
        if any(profile_bytes):
            raise PayloadError("NONE request must have an all-zero profile field")
        request_profile = ""
    else:
        nul = profile_bytes.find(b"\0")
        if nul <= 0:
            raise PayloadError(
                "PROFILE request must carry a non-empty NUL-terminated profile"
            )
        if any(profile_bytes[nul:]):
            raise PayloadError(
                "PROFILE request must zero-pad all bytes after the NUL"
            )
        try:
            request_profile = profile_bytes[:nul].decode("ascii")
        except UnicodeDecodeError as exc:
            raise PayloadError("PROFILE request name must be ASCII") from exc
        if not PROFILE_NAME_RE.fullmatch(request_profile):
            raise PayloadError(
                f"PROFILE request name {request_profile!r} must match "
                f"{PROFILE_NAME_RE.pattern}"
            )

    regions: list[MemoryRegion] = []
    offset = HEADER_SIZE
    for index in range(region_count):
        base, size, kind, attributes = struct.unpack_from(
            REGION_FORMAT, raw, offset
        )
        offset += REGION_SIZE
        regions.append(MemoryRegion(base, size, kind, attributes))
    normalized_regions = tuple(
        normalize_region(region, index) for index, region in enumerate(regions)
    )
    _validate_layout(normalized_regions, next_entry, adt_base, adt_size)
    return ParsedPayload(
        format_version=format_version,
        header_size=header_size,
        total_size=total_size,
        flags=flags,
        next_entry=next_entry,
        adt_base=adt_base,
        adt_size=adt_size,
        request_kind=request_kind,
        request_profile=request_profile,
        regions=normalized_regions,
        reserved=reserved,
    )


def integration_layout(adt_size: int) -> Stage0Layout:
    """Return the deterministic host-integration placeholder layout."""
    normalized_adt_size = _require_u64(adt_size, "adt_size", nonzero=True)
    adt_region_size = (
        (normalized_adt_size + INTEGRATION_ADT_ALIGN - 1)
        // INTEGRATION_ADT_ALIGN
        * INTEGRATION_ADT_ALIGN
    )
    if adt_region_size < INTEGRATION_ADT_MIN_SIZE:
        adt_region_size = INTEGRATION_ADT_MIN_SIZE
    if adt_region_size > INTEGRATION_ADT_MAX_SIZE:
        raise PayloadError(
            f"ADT size {normalized_adt_size} exceeds host-layout region capacity "
            f"{INTEGRATION_ADT_MAX_SIZE}"
        )
    regions = (
        MemoryRegion(
            INTEGRATION_BOOTLOADER[0],
            INTEGRATION_BOOTLOADER[1],
            KIND_BOOTLOADER,
            0,
        ),
        MemoryRegion(
            INTEGRATION_USABLE[0], INTEGRATION_USABLE[1], KIND_USABLE, 0
        ),
        MemoryRegion(
            INTEGRATION_ADT_BASE, adt_region_size, KIND_ADT, 0
        ),
        MemoryRegion(
            INTEGRATION_KERNEL[0], INTEGRATION_KERNEL[1], KIND_KERNEL, 0
        ),
    )
    return Stage0Layout(
        regions=regions,
        next_entry=INTEGRATION_NEXT_ENTRY,
        adt_base=INTEGRATION_ADT_BASE,
        adt_size=normalized_adt_size,
    )


def build_payload_from_layout(
    layout: Stage0Layout,
    *,
    request_kind: object = REQUEST_NONE,
    profile: str | None = None,
) -> bytes:
    if not isinstance(layout, Stage0Layout):
        raise PayloadError("layout must be a Stage0Layout")
    return build_payload(
        regions=layout.regions,
        next_entry=layout.next_entry,
        adt_base=layout.adt_base,
        adt_size=layout.adt_size,
        request_kind=request_kind,
        profile=profile,
    )


def build_integration_payload(profile: str, adt_size: int) -> bytes:
    """Generate the deterministic per-profile payload for boot/integrate.py."""
    layout = integration_layout(adt_size)
    return build_payload_from_layout(
        layout, request_kind="profile", profile=profile
    )


def _parse_int(text: str, label: str) -> int:
    try:
        return int(text, 0)
    except ValueError as exc:
        raise PayloadError(f"{label}: invalid integer {text!r}") from exc


def _parse_region_spec(spec: str) -> MemoryRegion:
    parts = spec.split(":")
    if len(parts) not in (3, 4):
        raise PayloadError(
            "--region must be BASE:SIZE:KIND[:ATTRIBUTES] (integers/hex or kind name)"
        )
    base = _parse_int(parts[0], "--region base")
    size = _parse_int(parts[1], "--region size")
    kind_text = parts[2].strip().lower()
    if kind_text in KIND_NAMES:
        kind: object = kind_text
    else:
        kind = _parse_int(parts[2], "--region kind")
    attributes = (
        _parse_int(parts[3], "--region attributes") if len(parts) == 4 else 0
    )
    return normalize_region(
        {"base": base, "size": size, "kind": kind, "attributes": attributes},
        0,
    )


def _cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    gen = sub.add_parser("generate", help="generate a deterministic stage0 payload")
    gen.add_argument("--output", required=True)
    gen.add_argument(
        "--request", choices=sorted(REQUEST_KIND_NAMES), default="none"
    )
    gen.add_argument("--profile", default=None)
    gen.add_argument("--next-entry", default=None)
    gen.add_argument("--adt-base", default=None)
    gen.add_argument("--adt-size", default=None)
    gen.add_argument(
        "--region",
        action="append",
        default=None,
        help="BASE:SIZE:KIND[:ATTRIBUTES] (repeatable)",
    )
    gen.add_argument(
        "--layout-preset",
        choices=("integration",),
        default=None,
        help="ignore --region/--next-entry/--adt-base and use the host-integration layout",
    )

    val = sub.add_parser("validate", help="validate an existing stage0 payload")
    val.add_argument("input")

    args = parser.parse_args(argv)
    try:
        if args.command == "generate":
            if args.adt_size is None:
                raise PayloadError("--adt-size is required")
            if args.layout_preset == "integration":
                adt_size = _parse_int(args.adt_size, "--adt-size")
                layout = integration_layout(adt_size)
                regions = layout.regions
                next_entry = layout.next_entry
                adt_base = layout.adt_base
                adt_size = layout.adt_size
            else:
                if not args.region:
                    raise PayloadError("--region is required (repeatable)")
                for flag, value in (
                    ("--next-entry", args.next_entry),
                    ("--adt-base", args.adt_base),
                ):
                    if value is None:
                        raise PayloadError(f"{flag} is required")
                regions = [_parse_region_spec(spec) for spec in args.region]
                next_entry = _parse_int(args.next_entry, "--next-entry")
                adt_base = _parse_int(args.adt_base, "--adt-base")
                adt_size = _parse_int(args.adt_size, "--adt-size")
            data = build_payload(
                regions=regions,
                next_entry=next_entry,
                adt_base=adt_base,
                adt_size=adt_size,
                request_kind=args.request,
                profile=args.profile,
            )
            output = Path(args.output)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(data)
            print(
                f"payload: wrote {output} ({len(data)} bytes, "
                f"sha256 {hashlib.sha256(data).hexdigest()})"
            )
            return 0
        raw = Path(args.input).read_bytes()
        parsed = parse_payload(raw)
        print(
            f"payload: OK ({len(raw)} bytes, sha256 {hashlib.sha256(raw).hexdigest()}, "
            f"request={parsed.request_kind}:{parsed.request_profile or '-'}, "
            f"regions={len(parsed.regions)})"
        )
        return 0
    except (PayloadError, OSError) as exc:
        print(f"payload: FAIL: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(_cli())
