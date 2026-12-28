#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Android boot image v0/v2 packer/parser (T-M0-09, T-M1-20).

Header layouts and SHA-1 id formulas follow the public AOSP boot image
definitions:

  - v0: 1632-byte header (boot_img_hdr_v0 fields through extra_cmdline).
    Layout: header page | kernel pages | ramdisk pages | second pages.
    id = SHA1(kernel || u32 kernel_size || ramdisk || u32 ramdisk_size ||
              second || u32 second_size).
  - v2: 1660-byte header (adds recovery_dtbo and dtb fields).
    Layout: header page | kernel pages | ramdisk pages | second pages |
            recovery_dtbo pages | dtb pages.
    id = SHA1(kernel || u32 kernel_size || ramdisk || u32 ramdisk_size ||
              second || u32 second_size || recovery_dtbo ||
              u32 recovery_dtbo_size || dtb || u32 dtb_size).

All sections are page-size aligned and zero padded.  Neither version appends
an AVB footer; callers must not treat output as a signed or boot-verified
image.  The raphael stock boot image observed read-only in T-M1-19 is a v0
header; ABL acceptance of v2 remains a T-M1-16 RAM-boot item.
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
BOOT_HEADER_V0_SIZE = 1632  # AOSP boot_img_hdr_v0 (through extra_cmdline)
BOOT_HEADER_V2_SIZE = 1660  # AOSP BOOT_IMAGE_HEADER_V2_SIZE
BOOT_HEADER_V0_VERSION = 0
BOOT_HEADER_V2_VERSION = 2
SUPPORTED_HEADER_VERSIONS = (BOOT_HEADER_V0_VERSION, BOOT_HEADER_V2_VERSION)
MIN_PAGE_SIZE = 2048
MAX_PAGE_SIZE = 65536

# magic, kernel_size/addr, ramdisk_size/addr, second_size/addr, tags_addr,
# page_size, header_version, os_version, name, cmdline, id[8], extra_cmdline.
HEADER_V0_STRUCT = struct.Struct("<8s10I16s512s32s1024s")
assert HEADER_V0_STRUCT.size == BOOT_HEADER_V0_SIZE

# v0 fields + recovery_dtbo_size, recovery_dtbo_offset, header_size,
# dtb_size, dtb_addr.
HEADER_V2_STRUCT = struct.Struct("<8s10I16s512s32s1024sIQIIQ")
assert HEADER_V2_STRUCT.size == BOOT_HEADER_V2_SIZE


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


def _validate_header_version(header_version: int) -> None:
    if (
        type(header_version) is not int
        or header_version not in SUPPORTED_HEADER_VERSIONS
    ):
        raise BootPackError(
            f"unsupported header_version {header_version!r} (supported: 0, 2)"
        )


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


def _addr32(value: int, field: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not (0 <= value <= 0xFFFFFFFF):
        raise BootPackError(f"{field} must be a 32-bit unsigned address")
    return value


def _addr64(value: int, field: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not (0 <= value <= 0xFFFFFFFFFFFFFFFF):
        raise BootPackError(f"{field} must be a 64-bit unsigned address")
    return value


def _check_load_range(addr: int, size: int, bits: int, field: str) -> None:
    if size and addr + size > (1 << bits):
        raise BootPackError(
            f"{field} ({hex(addr)}) + size ({size}) exceeds {bits}-bit address space"
        )


def _resolve_address(
    field: str,
    *,
    addr: int | None,
    offset: int | None,
    base: int,
) -> int:
    computed: int | None = None
    if offset is not None:
        _u64(offset, f"{field}_offset")
        _u64(base, "base")
        computed = base + offset
        if computed > 0xFFFFFFFFFFFFFFFF:
            raise BootPackError(f"base + {field}_offset overflows 64-bit address")
    if addr is not None and computed is not None and addr != computed:
        raise BootPackError(
            f"{field} ({hex(addr)}) conflicts with base + {field}_offset ({hex(computed)})"
        )
    if addr is not None:
        return addr
    if computed is not None:
        return computed
    raise BootPackError(f"{field} requires an address or offset")


def _image_id_v0(kernel: bytes, ramdisk: bytes, second: bytes) -> bytes:
    """v0 id formula: kernel/ramdisk/second each followed by LE u32 size."""
    sha = hashlib.sha1()
    for data in (kernel, ramdisk, second):
        sha.update(data)
        sha.update(struct.pack("<I", len(data)))
    return sha.digest()


def _image_id_v2(
    kernel: bytes,
    ramdisk: bytes,
    second: bytes,
    recovery_dtbo: bytes,
    dtb: bytes,
) -> bytes:
    """v2 id formula: v0 fields plus recovery_dtbo and dtb with LE u32 sizes."""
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
        if self.header_version == BOOT_HEADER_V0_VERSION:
            return BOOT_HEADER_V0_SIZE
        return BOOT_HEADER_V2_SIZE

    def summary(self) -> dict[str, object]:
        page = self.page_size
        kernel_pages = pages_for(len(self.kernel), page)
        ramdisk_pages = pages_for(len(self.ramdisk), page)
        second_pages = pages_for(len(self.second), page)
        ramdisk_offset = page * (1 + kernel_pages)
        second_offset = page * (1 + kernel_pages + ramdisk_pages)
        sections: dict[str, dict[str, int]] = {
            "kernel": {"size": len(self.kernel), "offset": page},
            "ramdisk": {"size": len(self.ramdisk), "offset": ramdisk_offset},
            "second": {"size": len(self.second), "offset": second_offset},
        }
        total_pages = 1 + kernel_pages + ramdisk_pages + second_pages
        addresses = {
            "kernel": hex(self.kernel_addr),
            "ramdisk": hex(self.ramdisk_addr),
            "second": hex(self.second_addr),
            "tags": hex(self.tags_addr),
        }
        if self.header_version == BOOT_HEADER_V2_VERSION:
            dtbo_pages = pages_for(len(self.recovery_dtbo), page)
            dtb_offset = page * (
                1 + kernel_pages + ramdisk_pages + second_pages + dtbo_pages
            )
            sections["recovery_dtbo"] = {
                "size": len(self.recovery_dtbo),
                "offset": self.recovery_dtbo_offset,
            }
            sections["dtb"] = {"size": len(self.dtb), "offset": dtb_offset}
            addresses["dtb"] = hex(self.dtb_addr)
            total_pages += dtbo_pages + pages_for(len(self.dtb), page)
        return {
            "header_version": self.header_version,
            "header_size": self.header_size,
            "page_size": page,
            "os_version": self.os_version,
            "name": self.name,
            "cmdline": self.cmdline,
            "extra_cmdline": self.extra_cmdline,
            "addresses": addresses,
            "sections": sections,
            "id_sha1": self.id.hex(),
            "image_size": page * total_pages,
        }


def pack_boot_image(
    *,
    kernel: bytes,
    ramdisk: bytes,
    dtb: bytes = b"",
    second: bytes = b"",
    recovery_dtbo: bytes = b"",
    header_version: int = BOOT_HEADER_V2_VERSION,
    base: int = 0,
    kernel_offset: int | None = None,
    ramdisk_offset: int | None = None,
    tags_offset: int | None = None,
    dtb_offset: int | None = None,
    second_offset: int | None = None,
    kernel_addr: int | None = None,
    ramdisk_addr: int | None = None,
    second_addr: int | None = None,
    tags_addr: int | None = None,
    dtb_addr: int | None = None,
    page_size: int,
    name: str,
    cmdline: str,
    extra_cmdline: str = "",
    os_version: str | None = None,
    os_patch_level: str | None = None,
    max_size: int | None = None,
) -> bytes:
    """Build a deterministic Android boot image (header v0 or v2)."""
    _validate_header_version(header_version)
    _validate_page_size(page_size)
    if not kernel:
        raise BootPackError("kernel must not be empty")
    if not ramdisk:
        raise BootPackError("ramdisk must not be empty")

    if header_version == BOOT_HEADER_V0_VERSION:
        if dtb:
            raise BootPackError("v0 header cannot carry dtb")
        if recovery_dtbo:
            raise BootPackError("v0 header cannot carry recovery_dtbo")
        if dtb_addr not in (None, 0):
            raise BootPackError("v0 header has no dtb_addr field")
        if dtb_offset not in (None, 0):
            raise BootPackError("v0 header has no dtb_offset field")
    else:
        if not dtb:
            raise BootPackError("dtb must not be empty (required for boot v2)")

    kernel_addr_value = _addr32(
        _resolve_address(
            "kernel_addr",
            addr=kernel_addr,
            offset=kernel_offset,
            base=base,
        ),
        "kernel_addr",
    )
    ramdisk_addr_value = _addr32(
        _resolve_address(
            "ramdisk_addr",
            addr=ramdisk_addr,
            offset=ramdisk_offset,
            base=base,
        ),
        "ramdisk_addr",
    )
    tags_addr_value = _addr32(
        _resolve_address(
            "tags_addr",
            addr=tags_addr,
            offset=tags_offset,
            base=base,
        ),
        "tags_addr",
    )
    _check_load_range(kernel_addr_value, len(kernel), 32, "kernel_addr")
    _check_load_range(ramdisk_addr_value, len(ramdisk), 32, "ramdisk_addr")

    if second:
        second_addr_value = _addr32(
            _resolve_address(
                "second_addr",
                addr=second_addr,
                offset=second_offset,
                base=base,
            ),
            "second_addr",
        )
        if second_addr_value == 0:
            raise BootPackError("second_addr must be non-zero when second is present")
        _check_load_range(second_addr_value, len(second), 32, "second_addr")
    else:
        if second_addr is not None:
            _addr32(second_addr, "second_addr")
        if second_offset is not None:
            _u64(second_offset, "second_offset")
        second_addr_value = 0

    if header_version == BOOT_HEADER_V0_VERSION:
        dtb_addr_value = 0
        recovery_dtbo_offset = 0
    else:
        dtb_addr_value = _addr64(
            _resolve_address(
                "dtb_addr",
                addr=dtb_addr,
                offset=dtb_offset,
                base=base,
            ),
            "dtb_addr",
        )
        _check_load_range(dtb_addr_value, len(dtb), 64, "dtb_addr")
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

    if header_version == BOOT_HEADER_V0_VERSION:
        image_id = _image_id_v0(kernel, ramdisk, second)
        header = HEADER_V0_STRUCT.pack(
            BOOT_MAGIC,
            len(kernel),
            kernel_addr_value,
            len(ramdisk),
            ramdisk_addr_value,
            len(second),
            second_addr_value,
            tags_addr_value,
            page_size,
            BOOT_HEADER_V0_VERSION,
            encoded_os,
            name_raw,
            cmdline_raw,
            image_id,
            extra_raw,
        )
    else:
        image_id = _image_id_v2(kernel, ramdisk, second, recovery_dtbo, dtb)
        header = HEADER_V2_STRUCT.pack(
            BOOT_MAGIC,
            len(kernel),
            kernel_addr_value,
            len(ramdisk),
            ramdisk_addr_value,
            len(second),
            second_addr_value,
            tags_addr_value,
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
            dtb_addr_value,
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
    if header_version == BOOT_HEADER_V2_VERSION:
        add_section(recovery_dtbo)
        add_section(dtb)

    if max_size is not None and len(out) > max_size:
        raise BootPackError(f"boot image exceeds max size: {len(out)} > {max_size}")
    return bytes(out)


def parse_boot_image(data: bytes) -> BootImage:
    """Parse and validate an Android boot v0 or v2 image (auto-detected)."""
    if len(data) < BOOT_MAGIC_SIZE:
        raise BootPackError(f"image too small for boot magic: {len(data)} bytes")
    if data[:BOOT_MAGIC_SIZE] != BOOT_MAGIC:
        raise BootPackError("bad boot magic (expected 'ANDROID!')")
    if len(data) < 44:
        raise BootPackError(f"image too small for boot header version: {len(data)} bytes")
    page_size, header_version = struct.unpack_from("<II", data, 36)
    _validate_header_version(header_version)

    if header_version == BOOT_HEADER_V0_VERSION:
        if len(data) < BOOT_HEADER_V0_SIZE:
            raise BootPackError(
                f"image too small for boot v0 header: {len(data)} bytes"
            )
        (
            _magic,
            kernel_size,
            kernel_addr,
            ramdisk_size,
            ramdisk_addr,
            second_size,
            second_addr,
            tags_addr,
            _page_size,
            _header_version,
            os_version,
            name_raw,
            cmdline_raw,
            image_id,
            extra_raw,
        ) = HEADER_V0_STRUCT.unpack_from(data, 0)
        recovery_dtbo_size = 0
        recovery_dtbo_offset = 0
        dtb_size = 0
        dtb_addr = 0
    else:
        if len(data) < BOOT_HEADER_V2_SIZE:
            raise BootPackError(
                f"image too small for boot v2 header: {len(data)} bytes"
            )
        (
            _magic,
            kernel_size,
            kernel_addr,
            ramdisk_size,
            ramdisk_addr,
            second_size,
            second_addr,
            tags_addr,
            _page_size,
            _header_version,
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
        ) = HEADER_V2_STRUCT.unpack_from(data, 0)
        if header_size != BOOT_HEADER_V2_SIZE:
            raise BootPackError(
                f"header_size must be {BOOT_HEADER_V2_SIZE}, got {header_size}"
            )

    _validate_page_size(page_size)
    if kernel_size == 0:
        raise BootPackError("kernel_size must be non-zero")
    if ramdisk_size == 0:
        raise BootPackError("ramdisk_size must be non-zero")
    if header_version == BOOT_HEADER_V2_VERSION and dtb_size == 0:
        raise BootPackError("dtb_size must be non-zero")
    if second_size and second_addr == 0:
        raise BootPackError("second_addr must be non-zero when second_size != 0")
    _check_load_range(kernel_addr, kernel_size, 32, "kernel_addr")
    _check_load_range(ramdisk_addr, ramdisk_size, 32, "ramdisk_addr")
    if second_size:
        _check_load_range(second_addr, second_size, 32, "second_addr")
    if header_version == BOOT_HEADER_V2_VERSION:
        _check_load_range(dtb_addr, dtb_size, 64, "dtb_addr")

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

    if header_version == BOOT_HEADER_V2_VERSION:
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

    if header_version == BOOT_HEADER_V2_VERSION:
        if recovery_dtbo_size == 0:
            if recovery_dtbo_offset != 0:
                raise BootPackError(
                    "recovery_dtbo_offset must be 0 when recovery_dtbo_size == 0"
                )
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
    if header_version == BOOT_HEADER_V0_VERSION:
        recovery_dtbo = b""
        dtb = b""
        expected_id = _image_id_v0(kernel, ramdisk, second)
    else:
        recovery_dtbo = data[dtbo_off:dtbo_end]
        dtb = data[dtb_off:dtb_end]
        expected_id = _image_id_v2(kernel, ramdisk, second, recovery_dtbo, dtb)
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


@dataclass(frozen=True)
class BoardBootFacts:
    page_size: int | None = None
    header_version: int | None = None
    kernel_addr: int | None = None
    ramdisk_addr: int | None = None
    second_addr: int | None = None
    tags_addr: int | None = None
    dtb_addr: int | None = None
    boot_size_bytes: int | None = None
    partition_lba_start: int | None = None
    partition_lba_end: int | None = None


def _board_int(value: object, field: str) -> int:
    if isinstance(value, bool):
        raise BootPackError(f"board.toml {field} must be an integer, got {value!r}")
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value, 0)
        except ValueError as exc:
            raise BootPackError(
                f"board.toml {field} must be an integer or hex string, got {value!r}"
            ) from exc
    raise BootPackError(f"board.toml {field} must be an integer, got {value!r}")


def read_board_boot(board_path: Path) -> BoardBootFacts:
    """Read `[boot]` facts plus storage limits from boards/raphael/board.toml.

    The returned defaults are consumed by the CLI: header_version/page_size/
    load addresses/boot partition size.  Partition LBA geometry (when present)
    is cross-checked against storage.boot_size_bytes and the board's sector
    size so inconsistent board truth fails before packing or validating.
    """
    if not board_path.is_file():
        return BoardBootFacts()
    import tomllib

    try:
        data = tomllib.loads(board_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise BootPackError(f"cannot parse board.toml {board_path}: {exc}") from exc
    storage = data.get("storage") if isinstance(data.get("storage"), dict) else {}
    boot = data.get("boot") if isinstance(data.get("boot"), dict) else {}

    sector_size: int | None = None
    if "sector_size" in storage:
        sector_size = _board_int(storage["sector_size"], "[storage].sector_size")
        if sector_size <= 0:
            raise BootPackError("board.toml [storage].sector_size must be > 0")

    page_size: int | None = None
    if "page_size" in boot:
        page_size = _board_int(boot["page_size"], "[boot].page_size")
    elif sector_size is not None:
        page_size = sector_size

    header_version: int | None = None
    if "header_version" in boot:
        header_version = _board_int(boot["header_version"], "[boot].header_version")
        _validate_header_version(header_version)

    board_boot_size: int | None = None
    if "boot_size_bytes" in storage:
        board_boot_size = _board_int(
            storage["boot_size_bytes"], "[storage].boot_size_bytes"
        )
        if board_boot_size <= 0:
            raise BootPackError("board.toml [storage].boot_size_bytes must be > 0")

    lba_start: int | None = None
    lba_end: int | None = None
    if "partition_lba_start" in boot:
        lba_start = _board_int(
            boot["partition_lba_start"], "[boot].partition_lba_start"
        )
    if "partition_lba_end" in boot:
        lba_end = _board_int(boot["partition_lba_end"], "[boot].partition_lba_end")

    boot_size = board_boot_size
    if lba_start is not None and lba_end is not None:
        if lba_start < 0 or lba_end < lba_start:
            raise BootPackError(
                "board.toml [boot] partition_lba_start/end range is invalid"
            )
        if sector_size is not None:
            lba_size = (lba_end - lba_start + 1) * sector_size
            if board_boot_size is not None and lba_size != board_boot_size:
                raise BootPackError(
                    "board.toml [boot] partition LBA range size "
                    f"({hex(lba_size)}) != [storage].boot_size_bytes "
                    f"({hex(board_boot_size)})"
                )
            boot_size = lba_size

    def _addr(name: str) -> int | None:
        if name not in boot:
            return None
        value = _board_int(boot[name], f"[boot].{name}")
        if value < 0:
            raise BootPackError(f"board.toml [boot].{name} must be non-negative")
        return value

    return BoardBootFacts(
        page_size=page_size,
        header_version=header_version,
        kernel_addr=_addr("kernel_addr"),
        ramdisk_addr=_addr("ramdisk_addr"),
        second_addr=_addr("second_addr"),
        tags_addr=_addr("tags_addr"),
        dtb_addr=_addr("dtb_addr"),
        boot_size_bytes=boot_size,
        partition_lba_start=lba_start,
        partition_lba_end=lba_end,
    )
