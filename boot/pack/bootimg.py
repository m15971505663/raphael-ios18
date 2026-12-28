#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Android boot image v2 packer/parser (minimal M0 implementation).

Header layout and SHA-1 id formula follow the public AOSP boot image v2
definition (boot_img_hdr_v0 + v1 fields + v2 dtb fields; header size 1660
bytes).  The image layout is:

  header page | kernel pages | ramdisk pages | second pages |
  recovery_dtbo pages | dtb pages

All sections are page-size aligned and zero padded.  The M0 implementation
does not append an AVB footer; callers must not treat its output as a signed
or boot-verified image yet (M1 boot integration will extend this).
"""
from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass
from pathlib import Path

BOOT_MAGIC = b"ANDROID!"
BOOT_MAGIC_SIZE = 8
BOOT_NAME_SIZE = 16
BOOT_ARGS_SIZE = 512
BOOT_EXTRA_ARGS_SIZE = 1024
BOOT_HEADER_V2_SIZE = 1660  # AOSP BOOT_IMAGE_HEADER_V2_SIZE
BOOT_HEADER_V2_VERSION = 2
MIN_PAGE_SIZE = 2048
MAX_PAGE_SIZE = 65536

# magic, kernel_size/addr, ramdisk_size/addr, second_size/addr, tags_addr,
# page_size, header_version, os_version, name, cmdline, id[8], extra_cmdline,
# recovery_dtbo_size, recovery_dtbo_offset, header_size, dtb_size, dtb_addr.
HEADER_STRUCT = struct.Struct("<8s10I16s512s32s1024sIQIIQ")
assert HEADER_STRUCT.size == BOOT_HEADER_V2_SIZE


class BootPackError(ValueError):
    """A user-facing boot image pack/validation failure."""


def align_up(value: int, page_size: int) -> int:
    return (value + page_size - 1) & ~(page_size - 1)


def pages_for(size: int, page_size: int) -> int:
    if size <= 0:
        return 0
    return (size + page_size - 1) // page_size


def encode_os_version(version: str | None, patch_level: str | None) -> int:
    """Encode A.B.C + YYYY-MM per boot_img_hdr_v0 os_version bit layout."""
    if not version and not patch_level:
        return 0
    a = b = c = 0
    if version:
        parts = version.split(".")
        if len(parts) != 3 or not all(p.isdigit() for p in parts):
            raise BootPackError(f"os-version must be A.B.C, got {version!r}")
        a, b, c = (int(p) for p in parts)
        if not (0 <= a <= 127 and 0 <= b <= 127 and 0 <= c <= 127):
            raise BootPackError("os-version components must fit 7 bits (0..127)")
    year = 2000
    month = 1
    if patch_level:
        parts = patch_level.split("-")
        if len(parts) != 2 or not all(p.isdigit() for p in parts):
            raise BootPackError(f"os-patch-level must be YYYY-MM, got {patch_level!r}")
        year, month = int(parts[0]), int(parts[1])
        if not (2000 <= year <= 2127 and 1 <= month <= 12):
            raise BootPackError("os-patch-level out of range (year 2000..2127, month 1..12)")
    return (
        ((a & 0x7F) << 25)
        | ((b & 0x7F) << 18)
        | ((c & 0x7F) << 11)
        | (((year - 2000) & 0x7F) << 4)
        | (month & 0xF)
    )


def _encode_asciiz(value: str, size: int, field: str) -> bytes:
    if not isinstance(value, str):
        raise BootPackError(f"{field} must be a string")
    if "\0" in value:
        raise BootPackError(f"{field} must not contain NUL")
    raw = value.encode("utf-8")
    if len(raw) > size - 1:
        raise BootPackError(f"{field} too long: {len(raw)} bytes (max {size - 1})")
    return raw + b"\0" * (size - len(raw))


def _decode_asciiz(raw: bytes, field: str) -> str:
    if b"\0" not in raw:
        raise BootPackError(f"{field} is not NUL-terminated")
    text = raw.split(b"\0", 1)[0]
    try:
        return text.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise BootPackError(f"{field} is not valid UTF-8: {exc}") from exc


def _validate_page_size(page_size: int) -> None:
    if (
        not isinstance(page_size, int)
        or isinstance(page_size, bool)
        or page_size < MIN_PAGE_SIZE
        or page_size > MAX_PAGE_SIZE
        or page_size & (page_size - 1)
    ):
        raise BootPackError(
            f"page_size must be a power of two in {MIN_PAGE_SIZE}..{MAX_PAGE_SIZE}"
        )
    if page_size < BOOT_HEADER_V2_SIZE:
        raise BootPackError("page_size must fit the boot v2 header")


def _u32(value: int, field: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not (0 <= value <= 0xFFFFFFFF):
        raise BootPackError(f"{field} must be a 32-bit unsigned integer")
    return value


def _u64(value: int, field: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not (0 <= value <= 0xFFFFFFFFFFFFFFFF):
        raise BootPackError(f"{field} must be a 64-bit unsigned integer")
    return value


def _image_id(
    kernel: bytes,
    ramdisk: bytes,
    second: bytes,
    recovery_dtbo: bytes,
    dtb: bytes,
) -> bytes:
    sha = hashlib.sha1()
    for data in (kernel, ramdisk, second, recovery_dtbo, dtb):
        sha.update(data)
        sha.update(struct.pack("<I", len(data)))
    return sha.digest()


@dataclass(frozen=True)
class BootImage:
    header_version: int
    os_version: int
    name: str
    cmdline: str
    extra_cmdline: str
    page_size: int
    kernel_addr: int
    ramdisk_addr: int
    second_addr: int
    tags_addr: int
    recovery_dtbo_offset: int
    dtb_addr: int
    id: bytes
    kernel: bytes
    ramdisk: bytes
    second: bytes
    recovery_dtbo: bytes
    dtb: bytes

    @property
    def header_size(self) -> int:
        return BOOT_HEADER_V2_SIZE

    def summary(self) -> dict[str, object]:
        page = self.page_size
        return {
            "header_version": self.header_version,
            "header_size": self.header_size,
            "page_size": page,
            "os_version": self.os_version,
            "name": self.name,
            "cmdline": self.cmdline,
            "extra_cmdline": self.extra_cmdline,
            "addresses": {
                "kernel": hex(self.kernel_addr),
                "ramdisk": hex(self.ramdisk_addr),
                "second": hex(self.second_addr),
                "tags": hex(self.tags_addr),
                "dtb": hex(self.dtb_addr),
            },
            "sections": {
                "kernel": {"size": len(self.kernel), "offset": page},
                "ramdisk": {
                    "size": len(self.ramdisk),
                    "offset": page * (1 + pages_for(len(self.kernel), page)),
                },
                "second": {
                    "size": len(self.second),
                    "offset": page
                    * (
                        1
                        + pages_for(len(self.kernel), page)
                        + pages_for(len(self.ramdisk), page)
                    ),
                },
                "recovery_dtbo": {
                    "size": len(self.recovery_dtbo),
                    "offset": self.recovery_dtbo_offset,
                },
                "dtb": {
                    "size": len(self.dtb),
                    "offset": page
                    * (
                        1
                        + pages_for(len(self.kernel), page)
                        + pages_for(len(self.ramdisk), page)
                        + pages_for(len(self.second), page)
                        + pages_for(len(self.recovery_dtbo), page)
                    ),
                },
            },
            "id_sha1": self.id.hex(),
            "image_size": page
            * (
                1
                + pages_for(len(self.kernel), page)
                + pages_for(len(self.ramdisk), page)
                + pages_for(len(self.second), page)
                + pages_for(len(self.recovery_dtbo), page)
                + pages_for(len(self.dtb), page)
            ),
        }


def pack_boot_image(
    *,
    kernel: bytes,
    ramdisk: bytes,
    dtb: bytes,
    second: bytes = b"",
    recovery_dtbo: bytes = b"",
    base: int,
    kernel_offset: int,
    ramdisk_offset: int,
    tags_offset: int,
    dtb_offset: int,
    second_offset: int = 0,
    page_size: int,
    name: str,
    cmdline: str,
    extra_cmdline: str = "",
    os_version: str | None = None,
    os_patch_level: str | None = None,
    max_size: int | None = None,
) -> bytes:
    """Build a deterministic Android boot image v2."""
    _validate_page_size(page_size)
    if not kernel:
        raise BootPackError("kernel must not be empty")
    if not ramdisk:
        raise BootPackError("ramdisk must not be empty (required for boot v2)")
    if not dtb:
        raise BootPackError("dtb must not be empty (required for boot v2)")
    if second and second_offset == 0:
        raise BootPackError("second_offset is required when second stage is present")
    for field, value in (
        ("base", base),
        ("kernel_offset", kernel_offset),
        ("ramdisk_offset", ramdisk_offset),
        ("tags_offset", tags_offset),
        ("dtb_offset", dtb_offset),
        ("second_offset", second_offset),
    ):
        _u64(value, field)

    kernel_addr = _u32(base + kernel_offset, "kernel_addr")
    ramdisk_addr = _u32(base + ramdisk_offset, "ramdisk_addr")
    second_addr = _u32(base + second_offset, "second_addr") if second else 0
    tags_addr = _u32(base + tags_offset, "tags_addr")
    dtb_addr = _u64(base + dtb_offset, "dtb_addr")

    recovery_dtbo_offset = (
        page_size
        * (
            1
            + pages_for(len(kernel), page_size)
            + pages_for(len(ramdisk), page_size)
            + pages_for(len(second), page_size)
        )
        if recovery_dtbo
        else 0
    )

    name_raw = _encode_asciiz(name, BOOT_NAME_SIZE, "name")
    cmdline_raw = _encode_asciiz(cmdline, BOOT_ARGS_SIZE, "cmdline")
    extra_raw = _encode_asciiz(extra_cmdline, BOOT_EXTRA_ARGS_SIZE, "extra_cmdline")
    encoded_os = encode_os_version(os_version, os_patch_level)
    image_id = _image_id(kernel, ramdisk, second, recovery_dtbo, dtb)

    header = HEADER_STRUCT.pack(
        BOOT_MAGIC,
        len(kernel),
        kernel_addr,
        len(ramdisk),
        ramdisk_addr,
        len(second),
        second_addr,
        tags_addr,
        page_size,
        BOOT_HEADER_V2_VERSION,
        encoded_os,
        name_raw,
        cmdline_raw,
        image_id,
        extra_raw,
        len(recovery_dtbo),
        recovery_dtbo_offset,
        BOOT_HEADER_V2_SIZE,
        len(dtb),
        dtb_addr,
    )
    if len(header) > page_size:
        raise BootPackError("header does not fit one page")

    out = bytearray()
    out += header
    out += b"\0" * (page_size - len(header))

    def add_section(data: bytes) -> None:
        if not data:
            return
        out.extend(data)
        out.extend(b"\0" * (align_up(len(data), page_size) - len(data)))

    add_section(kernel)
    add_section(ramdisk)
    add_section(second)
    add_section(recovery_dtbo)
    add_section(dtb)

    if max_size is not None and len(out) > max_size:
        raise BootPackError(f"boot image exceeds max size: {len(out)} > {max_size}")
    return bytes(out)


def parse_boot_image(data: bytes) -> BootImage:
    """Parse and validate an Android boot v2 image."""
    if len(data) < BOOT_HEADER_V2_SIZE:
        raise BootPackError(f"image too small for boot v2 header: {len(data)} bytes")
    if data[:BOOT_MAGIC_SIZE] != BOOT_MAGIC:
        raise BootPackError("bad boot magic (expected 'ANDROID!')")
    (
        _magic,
        kernel_size,
        kernel_addr,
        ramdisk_size,
        ramdisk_addr,
        second_size,
        second_addr,
        tags_addr,
        page_size,
        header_version,
        os_version,
        name_raw,
        cmdline_raw,
        image_id,
        extra_raw,
        recovery_dtbo_size,
        recovery_dtbo_offset,
        header_size,
        dtb_size,
        dtb_addr,
    ) = HEADER_STRUCT.unpack_from(data, 0)

    if header_version != BOOT_HEADER_V2_VERSION:
        raise BootPackError(f"header_version must be 2, got {header_version}")
    try:
        _validate_page_size(page_size)
    except BootPackError as exc:
        raise BootPackError(str(exc)) from exc
    if header_size != BOOT_HEADER_V2_SIZE:
        raise BootPackError(f"header_size must be {BOOT_HEADER_V2_SIZE}, got {header_size}")
    if kernel_size == 0:
        raise BootPackError("kernel_size must be non-zero")
    if ramdisk_size == 0:
        raise BootPackError("ramdisk_size must be non-zero")
    if dtb_size == 0:
        raise BootPackError("dtb_size must be non-zero")
    if second_size and second_addr == 0:
        raise BootPackError("second_addr must be non-zero when second_size != 0")

    name = _decode_asciiz(name_raw, "name")
    cmdline = _decode_asciiz(cmdline_raw, "cmdline")
    extra_cmdline = _decode_asciiz(extra_raw, "extra_cmdline")

    expected_offset = page_size
    kernel_off = expected_offset
    kernel_end = kernel_off + kernel_size
    expected_offset = align_up(kernel_end, page_size)
    ramdisk_off = expected_offset
    ramdisk_end = ramdisk_off + ramdisk_size
    expected_offset = align_up(ramdisk_end, page_size)
    second_off = expected_offset
    second_end = second_off + second_size
    expected_offset = align_up(second_end, page_size)
    dtbo_off = expected_offset
    dtbo_end = dtbo_off + recovery_dtbo_size
    expected_offset = align_up(dtbo_end, page_size)
    dtb_off = expected_offset
    dtb_end = dtb_off + dtb_size
    expected_offset = align_up(dtb_end, page_size)

    if len(data) != expected_offset:
        raise BootPackError(
            f"image size mismatch: got {len(data)}, expected {expected_offset}"
        )

    if recovery_dtbo_size == 0:
        if recovery_dtbo_offset != 0:
            raise BootPackError("recovery_dtbo_offset must be 0 when recovery_dtbo_size == 0")
    else:
        expected_dtbo_off = page_size * (
            1
            + pages_for(kernel_size, page_size)
            + pages_for(ramdisk_size, page_size)
            + pages_for(second_size, page_size)
        )
        if recovery_dtbo_offset != expected_dtbo_off:
            raise BootPackError(
                f"recovery_dtbo_offset mismatch: got {recovery_dtbo_offset}, "
                f"expected {expected_dtbo_off}"
            )

    kernel = data[kernel_off:kernel_end]
    ramdisk = data[ramdisk_off:ramdisk_end]
    second = data[second_off:second_end]
    recovery_dtbo = data[dtbo_off:dtbo_end]
    dtb = data[dtb_off:dtb_end]
    expected_id = _image_id(kernel, ramdisk, second, recovery_dtbo, dtb)
    if image_id[:20] != expected_id or image_id[20:] != b"\0" * 12:
        raise BootPackError(
            f"id SHA-1 mismatch: header {image_id[:20].hex()} != computed {expected_id.hex()}"
        )

    return BootImage(
        header_version=header_version,
        os_version=os_version,
        name=name,
        cmdline=cmdline,
        extra_cmdline=extra_cmdline,
        page_size=page_size,
        kernel_addr=kernel_addr,
        ramdisk_addr=ramdisk_addr,
        second_addr=second_addr,
        tags_addr=tags_addr,
        recovery_dtbo_offset=recovery_dtbo_offset,
        dtb_addr=dtb_addr,
        id=expected_id,
        kernel=kernel,
        ramdisk=ramdisk,
        second=second,
        recovery_dtbo=recovery_dtbo,
        dtb=dtb,
    )


def validate_boot_image(data: bytes, *, max_size: int | None = None) -> BootImage:
    image = parse_boot_image(data)
    if max_size is not None and len(data) > max_size:
        raise BootPackError(f"boot image exceeds max size: {len(data)} > {max_size}")
    return image


def read_board_limits(board_path: Path) -> tuple[int | None, int | None]:
    """Read page_size/sector_size and boot partition size limits if present."""
    if not board_path.is_file():
        return None, None
    import tomllib

    data = tomllib.loads(board_path.read_text(encoding="utf-8"))
    storage = data.get("storage")
    if not isinstance(storage, dict):
        return None, None
    sector = storage.get("sector_size")
    page_size = sector if isinstance(sector, int) and not isinstance(sector, bool) else None
    boot_size: int | None = None
    raw = storage.get("boot_size_bytes")
    if isinstance(raw, str):
        try:
            boot_size = int(raw, 0)
        except ValueError:
            boot_size = None
    elif isinstance(raw, int) and not isinstance(raw, bool):
        boot_size = raw
    return page_size, boot_size
