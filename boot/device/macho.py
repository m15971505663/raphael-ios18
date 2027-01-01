#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Strict Mach-O 64-bit little-endian AArch64 kernel parser and VM flatten (T-M1-27).

Parses the pinned XNU kernel artifact (Mach-O 64-bit, ARM64/ARM64E,
MH_EXECUTE) LC_SEGMENT_64 commands, validates segment ranges/alignment/
overlap and the LC_UNIXTHREAD/LC_MAIN entry point, and produces a
deterministic VM-offset flattened image with zero-filled BSS/gaps.

Why flatten instead of copying the raw Mach-O file: the XNU arm64 bootstrap
mapping starts at the physical Mach-O header and exposes segments at their
Mach-O VM offsets; file offsets differ from VM offsets (__BOOTDATA/__LINKINFO/
__CTF/__LINKEDIT in the current kernel CI artifact).  XNU's
arm_vm_init.c:2029-2058 reads segment addresses from the in-memory Mach-O
header and expects each segment's contents at vmaddr.  The flattened image
keeps the Mach-O header at offset 0 (__TEXT vmaddr base) and places every
mapped segment at (vmaddr - __TEXT.vmaddr), zero-filling BSS and gaps.

Unmapped file-only metadata (vmsize == 0, e.g. __CTF) is validated for file
bounds but not placed in the flattened image; __CTF is not referenced by the
XNU arm64 VM bootstrap (XNU arm_vm_init.c:2029-2058 segment list has no
__CTF).  Unknown or unsupported load commands are rejected rather than
silently ignored.

Zero-import LC_DYLD_CHAINED_FIXUPS rebase chains (pointer_format 7,
DYLD_CHAINED_PTR_ARM64E_KERNEL) are applied to the flattened image during
loading.  Pinned XNU arm_init.c:226-305 (arm_slide_rebase_and_sign_image)
only rebases __thread_starts for non-MH_FILESET kernels; iBoot normally
applies the ordinary data chained rebases before XNU runs.  Without this
step __DATA_CONST pointers (e.g. topology_info.cpus) keep their raw chain
encoding and cause early-boot writes to wild addresses.  Format bitfields
and offsets follow pinned XNU EXTERNAL_HEADERS/mach-o/fixup-chains.h.
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

MH_MAGIC_64 = 0xFEEDFACF
CPU_TYPE_ARM64 = 0x0100000C
CPU_SUBTYPE_ARM64_ALL = 0
CPU_SUBTYPE_ARM64E = 2
MH_EXECUTE = 2
MH_DYLIB_IN_CACHE = 0x80000000

LC_REQ_DYLD = 0x80000000
LC_SEGMENT_64 = 0x19
LC_UNIXTHREAD = 0x05
LC_MAIN = 0x28 | LC_REQ_DYLD
LC_SYMTAB = 0x02
LC_DYSYMTAB = 0x0B
LC_UUID = 0x1B
LC_BUILD_VERSION = 0x32
LC_SOURCE_VERSION = 0x2A
LC_SEGMENT_SPLIT_INFO = 0x1E
LC_FUNCTION_STARTS = 0x26
LC_DATA_IN_CODE = 0x29
LC_CODE_SIGNATURE = 0x1D
LC_DYLD_INFO_ONLY = 0x22 | LC_REQ_DYLD
LC_DYLD_EXPORTS_TRIE = 0x33 | LC_REQ_DYLD
LC_DYLD_CHAINED_FIXUPS = 0x34 | LC_REQ_DYLD

# Non-loading metadata commands accepted as validation-only, plus
# LC_DYLD_CHAINED_FIXUPS whose zero-import ARM64E_KERNEL (7) rebase chains are
# applied in-place to the flattened image by _apply_chained_rebases (bound/
# imported fixups remain unsupported).  Other linking/dylib commands stay absent.
ALLOWED_METADATA_COMMANDS: dict[int, int] = {
    LC_SYMTAB: 24,
    LC_DYSYMTAB: 80,
    LC_UUID: 24,
    LC_BUILD_VERSION: 24,
    LC_SOURCE_VERSION: 16,
    LC_SEGMENT_SPLIT_INFO: 16,
    LC_FUNCTION_STARTS: 16,
    LC_DATA_IN_CODE: 16,
    LC_CODE_SIGNATURE: 16,
    LC_DYLD_INFO_ONLY: 48,
    LC_DYLD_EXPORTS_TRIE: 16,
    LC_DYLD_CHAINED_FIXUPS: 16,
}

MACH_HEADER_64_SIZE = 32
SEGMENT_COMMAND_64_SIZE = 72
SECTION_64_SIZE = 80
LOAD_COMMAND_SIZE = 8
PAGE_SIZE = 4096
ARM_THREAD_STATE64 = 6
ARM_THREAD_STATE64_WORD_COUNT = 68
ARM_THREAD_STATE64_PC_OFFSET = 32 * 8  # x[29], fp, lr, sp, then pc

VM_PROT_READ = 0x1
VM_PROT_WRITE = 0x2
VM_PROT_EXECUTE = 0x4

HEADER_FORMAT = "<IIIIIIII"
LOAD_COMMAND_FORMAT = "<II"
SEGMENT_COMMAND_FORMAT = "<II16sQQQQIIII"
SECTION_FORMAT = "<16s16sQQIIIIIIII"
CHAINED_FIXUPS_HEADER_FORMAT = "<7I"
CHAINED_SEGMENT_HEADER_FORMAT = "<IHHQIH"
DYLD_CHAINED_PTR_ARM64E_KERNEL = 7
DYLD_CHAINED_PTR_START_NONE = 0xFFFF
DYLD_CHAINED_PTR_START_MULTI = 0x8000


class MachOError(ValueError):
    """Raised when the kernel Mach-O artifact is invalid or unsupported."""


@dataclass(frozen=True)
class KernelSegment:
    name: str
    vmaddr: int
    vmsize: int
    fileoff: int
    filesize: int
    initprot: int
    maxprot: int
    flags: int
    mapped: bool
    vm_offset: int | None
    zero_fill_size: int

    def to_manifest(self) -> dict:
        return {
            "name": self.name,
            "mapped": self.mapped,
            "vmaddr": f"0x{self.vmaddr:x}",
            "vm_offset": (
                f"0x{self.vm_offset:x}" if self.vm_offset is not None else None
            ),
            "vmsize": self.vmsize,
            "fileoff": f"0x{self.fileoff:x}",
            "filesize": self.filesize,
            "initprot": self.initprot,
            "maxprot": self.maxprot,
            "flags": self.flags,
            "zero_fill_size": self.zero_fill_size,
        }


@dataclass(frozen=True)
class KernelImage:
    raw_size: int
    text_vmaddr: int
    flattened: bytes
    entry_va: int
    entry_offset: int
    entry_source: str
    segments: tuple[KernelSegment, ...]

    @property
    def flattened_size(self) -> int:
        return len(self.flattened)


def _need(data: bytes, offset: int, size: int, what: str) -> None:
    if offset < 0 or size < 0 or offset > len(data) or size > len(data) - offset:
        raise MachOError(f"{what} lies outside the file")


def _name(raw: bytes, what: str) -> str:
    if len(raw) != 16:
        raise MachOError(f"{what}: name field must be 16 bytes")
    end = raw.find(b"\0")
    if end < 0:
        # Mach-O fixed 16-byte names may fill all 16 bytes without NUL
        # (e.g. __LASTDATA_CONST).
        text = raw
    else:
        if any(raw[end:]):
            raise MachOError(f"{what}: name has non-zero bytes after NUL")
        text = raw[:end]
    if not text:
        raise MachOError(f"{what}: empty name")
    if any(byte < 0x20 or byte > 0x7E for byte in text):
        raise MachOError(f"{what}: name must be printable ASCII")
    return text.decode("ascii")


def _apply_chained_rebases(
    flattened: bytearray,
    payload: bytes,
    text_vmaddr: int,
    segments: list[KernelSegment],
) -> None:
    """Apply zero-import ARM64E_KERNEL (7) chained rebases to flattened."""
    _need(payload, 0, 28, "dyld_chained_fixups_header")
    (
        fixups_version,
        starts_offset,
        _imports_offset,
        _symbols_offset,
        imports_count,
        _imports_format,
        _symbols_format,
    ) = struct.unpack_from(CHAINED_FIXUPS_HEADER_FORMAT, payload, 0)
    if fixups_version != 0:
        raise MachOError(f"unsupported chained fixups_version {fixups_version}")
    if imports_count != 0:
        raise MachOError(
            f"chained fixups imports_count {imports_count} != 0 (bind unsupported)"
        )

    _need(payload, starts_offset, 4, "dyld_chained_starts_in_image")
    seg_count = struct.unpack_from("<I", payload, starts_offset)[0]
    if seg_count > len(segments):
        raise MachOError(
            f"chained fixups seg_count {seg_count} exceeds segment count {len(segments)}"
        )
    _need(
        payload,
        starts_offset,
        4 + 4 * seg_count,
        "dyld_chained_starts_in_image seg_info_offset",
    )
    mapped_ranges = tuple(
        (seg.vmaddr, seg.vmaddr + seg.vmsize)
        for seg in segments
        if seg.mapped and seg.vmsize
    )

    for seg_index in range(seg_count):
        seg_info_offset = struct.unpack_from(
            "<I", payload, starts_offset + 4 + 4 * seg_index
        )[0]
        if seg_info_offset == 0:
            continue
        segment = segments[seg_index]
        if not segment.mapped or not segment.vmsize:
            raise MachOError(
                f"chained fixups for unmapped segment index {seg_index} ({segment.name})"
            )
        # seg_info_offset is relative to dyld_chained_starts_in_image start.
        p = starts_offset + seg_info_offset
        _need(payload, p, 22, "dyld_chained_starts_in_segment")
        (
            size,
            page_size,
            pointer_format,
            segment_offset,
            _max_valid_pointer,
            page_count,
        ) = struct.unpack_from(CHAINED_SEGMENT_HEADER_FORMAT, payload, p)
        min_size = 22 + 2 * page_count
        if size < min_size:
            raise MachOError(
                f"chained segment {segment.name} size {size} < {min_size}"
            )
        _need(payload, p, size, "dyld_chained_starts_in_segment")
        if page_size == 0 or (page_size & 3):
            raise MachOError(
                f"chained segment {segment.name} invalid page_size {page_size}"
            )
        if pointer_format != DYLD_CHAINED_PTR_ARM64E_KERNEL:
            raise MachOError(
                f"chained segment {segment.name} unsupported pointer_format "
                f"{pointer_format} (expected {DYLD_CHAINED_PTR_ARM64E_KERNEL})"
            )
        seg_vm = text_vmaddr + segment_offset
        if seg_vm != segment.vmaddr:
            raise MachOError(
                f"chained segment {segment.name} segment_offset 0x{segment_offset:x} "
                f"does not match vmaddr 0x{segment.vmaddr:x}"
            )
        seg_end = seg_vm + segment.vmsize
        page_starts = struct.unpack_from(
            f"<{page_count}H", payload, p + 22
        )
        max_steps = page_size // 4
        for page_index, page_start in enumerate(page_starts):
            if page_start == DYLD_CHAINED_PTR_START_NONE:
                continue
            if page_start & DYLD_CHAINED_PTR_START_MULTI:
                raise MachOError(
                    f"chained segment {segment.name} page {page_index} uses "
                    f"unsupported multi-start 0x{page_start:x}"
                )
            page_base = seg_vm + page_index * page_size
            entry_vm = page_base + page_start
            steps = 0
            while True:
                steps += 1
                if steps > max_steps:
                    raise MachOError(
                        f"chained segment {segment.name} page {page_index} exceeds "
                        f"step limit {max_steps}"
                    )
                off = entry_vm - text_vmaddr
                if (
                    entry_vm < seg_vm
                    or entry_vm < page_base
                    or entry_vm + 8 > page_base + page_size
                    or entry_vm + 8 > seg_end
                    or (entry_vm & 3)
                    or off < 0
                    or off + 8 > len(flattened)
                ):
                    raise MachOError(
                        f"chained rebase slot 0x{entry_vm:x} in {segment.name} "
                        f"page {page_index} is out of page/segment bounds, "
                        "flattened bounds, or 4-byte alignment"
                    )
                val = struct.unpack_from("<Q", flattened, off)[0]
                bind = (val >> 62) & 1
                auth = (val >> 63) & 1
                next_step = (val >> 51) & 0x7FF
                if bind:
                    raise MachOError(
                        f"chained rebase slot 0x{entry_vm:x} has bind=1 (unsupported)"
                    )
                # fixup-chains.h:108-116 (rebase target:43) and :127-136
                # (auth_rebase target:32).  For auth=1, -fno-ptrauth-* kernels
                # consume the pointer without autia, so store the raw target.
                target = (val & 0xFFFFFFFF) if auth else (val & ((1 << 43) - 1))
                target_va = text_vmaddr + target
                if not any(lo <= target_va < hi for lo, hi in mapped_ranges):
                    raise MachOError(
                        f"chained rebase target 0x{target_va:x} at 0x{entry_vm:x} "
                        "lies outside all mapped segments"
                    )
                struct.pack_into("<Q", flattened, off, target_va)
                if next_step == 0:
                    break
                entry_vm += next_step * 4


def parse_kernel_image(data: bytes | bytearray | memoryview) -> KernelImage:
    """Validate and flatten a 64-bit little-endian AArch64 kernel Mach-O."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise MachOError("kernel Mach-O input must be bytes-like")
    raw = bytes(data)
    if len(raw) < MACH_HEADER_64_SIZE:
        raise MachOError("truncated Mach-O header")
    (
        magic,
        cputype,
        cpusubtype,
        filetype,
        ncmds,
        sizeofcmds,
        flags,
        reserved,
    ) = struct.unpack_from(HEADER_FORMAT, raw, 0)
    if magic != MH_MAGIC_64:
        raise MachOError(
            f"bad Mach-O magic 0x{magic:08x} (expected 0x{MH_MAGIC_64:08x})"
        )
    if cputype != CPU_TYPE_ARM64:
        raise MachOError(f"unsupported Mach-O cputype 0x{cputype:08x}")
    subtype = cpusubtype & 0x00FFFFFF
    if subtype not in (CPU_SUBTYPE_ARM64_ALL, CPU_SUBTYPE_ARM64E):
        raise MachOError(f"unsupported AArch64 CPU subtype {subtype}")
    if filetype != MH_EXECUTE:
        raise MachOError(
            f"unsupported Mach-O filetype {filetype} (expected MH_EXECUTE)"
        )
    if flags & MH_DYLIB_IN_CACHE:
        raise MachOError("MH_DYLIB_IN_CACHE kernelcache images are unsupported")
    if reserved != 0:
        raise MachOError("Mach-O header reserved field must be zero")
    if ncmds == 0:
        raise MachOError("Mach-O has no load commands")
    if sizeofcmds < ncmds * LOAD_COMMAND_SIZE:
        raise MachOError("sizeofcmds is too small for ncmds")
    _need(raw, MACH_HEADER_64_SIZE, sizeofcmds, "load commands")
    commands_end = MACH_HEADER_64_SIZE + sizeofcmds
    if ncmds > sizeofcmds // LOAD_COMMAND_SIZE:
        raise MachOError("impossible load command count")

    offset = MACH_HEADER_64_SIZE
    segments: list[KernelSegment] = []
    segment_names: set[str] = set()
    file_ranges: list[tuple[int, int, str]] = []
    entry_commands: list[tuple[str, int, int]] = []  # (source, entry_va|entryoff, text)
    text_vmaddr: int | None = None
    text_fileoff: int | None = None
    text_filesize: int | None = None
    text_vmsize: int | None = None
    chained_fixups: tuple[int, int] | None = None  # (dataoff, datasize)

    for index in range(ncmds):
        if offset + LOAD_COMMAND_SIZE > commands_end:
            raise MachOError(f"load command {index} exceeds sizeofcmds")
        cmd, cmdsize = struct.unpack_from(LOAD_COMMAND_FORMAT, raw, offset)
        if cmdsize < LOAD_COMMAND_SIZE or (cmdsize & 7) != 0:
            raise MachOError(
                f"load command {index} has invalid cmdsize {cmdsize}"
            )
        if cmdsize > commands_end - offset:
            raise MachOError(f"load command {index} exceeds sizeofcmds")
        if cmd == LC_SEGMENT_64:
            if cmdsize < SEGMENT_COMMAND_64_SIZE:
                raise MachOError(f"segment command {index} is truncated")
            (
                _cmd,
                _cmdsize,
                segname_raw,
                vmaddr,
                vmsize,
                fileoff,
                filesize,
                maxprot,
                initprot,
                nsects,
                segflags,
            ) = struct.unpack_from(SEGMENT_COMMAND_FORMAT, raw, offset)
            name = _name(segname_raw, f"segment {index}")
            if name in segment_names:
                raise MachOError(f"duplicate segment name {name!r}")
            segment_names.add(name)
            expected_cmdsize = (
                SEGMENT_COMMAND_64_SIZE + nsects * SECTION_64_SIZE
            )
            if cmdsize != expected_cmdsize:
                raise MachOError(
                    f"segment {name}: cmdsize {cmdsize} != expected "
                    f"{expected_cmdsize} for {nsects} sections"
                )
            if vmaddr + vmsize > 0xFFFFFFFFFFFFFFFF:
                raise MachOError(f"segment {name}: vm range overflows 64 bits")
            if fileoff + filesize > len(raw):
                raise MachOError(f"segment {name}: file range exceeds file size")
            mapped = vmsize != 0
            if mapped:
                if filesize > vmsize:
                    raise MachOError(
                        f"segment {name}: filesize {filesize} exceeds vmsize {vmsize}"
                    )
                if vmaddr & (PAGE_SIZE - 1):
                    raise MachOError(f"segment {name}: vmaddr is not page aligned")
                if vmsize & (PAGE_SIZE - 1):
                    raise MachOError(f"segment {name}: vmsize is not page aligned")
                if filesize and (fileoff & (PAGE_SIZE - 1)):
                    raise MachOError(
                        f"segment {name}: fileoff is not page aligned"
                    )
                if fileoff > len(raw):
                    raise MachOError(f"segment {name}: fileoff exceeds file size")
            else:
                if filesize and name != "__CTF":
                    raise MachOError(
                        f"segment {name}: zero vmsize with file contents is unsupported"
                    )
                if fileoff > len(raw):
                    raise MachOError(f"segment {name}: fileoff exceeds file size")
            if filesize:
                file_ranges.append((fileoff, fileoff + filesize, name))
            if name == "__TEXT":
                text_vmaddr = vmaddr
                text_vmsize = vmsize
                text_fileoff = fileoff
                text_filesize = filesize
            segments.append(
                KernelSegment(
                    name=name,
                    vmaddr=vmaddr,
                    vmsize=vmsize,
                    fileoff=fileoff,
                    filesize=filesize,
                    initprot=initprot,
                    maxprot=maxprot,
                    flags=segflags,
                    mapped=mapped,
                    vm_offset=None,
                    zero_fill_size=(vmsize - filesize) if mapped else 0,
                )
            )
        elif cmd == LC_UNIXTHREAD:
            if cmdsize < 16:
                raise MachOError("LC_UNIXTHREAD command is truncated")
            flavor, count = struct.unpack_from("<II", raw, offset + 8)
            if flavor != ARM_THREAD_STATE64 or count != ARM_THREAD_STATE64_WORD_COUNT:
                raise MachOError(
                    f"unsupported LC_UNIXTHREAD flavor/count {flavor}/{count}"
                )
            if cmdsize != 16 + count * 4:
                raise MachOError(
                    f"LC_UNIXTHREAD cmdsize {cmdsize} does not match count {count}"
                )
            pc = struct.unpack_from(
                "<Q", raw, offset + 16 + ARM_THREAD_STATE64_PC_OFFSET
            )[0]
            entry_commands.append(("lc_unixthread", pc, offset))
        elif cmd == LC_MAIN:
            if cmdsize != 24:
                raise MachOError(f"LC_MAIN cmdsize {cmdsize} != 24")
            entryoff, _stacksize = struct.unpack_from("<QQ", raw, offset + 8)
            entry_commands.append(("lc_main", entryoff, offset))
        elif cmd == LC_DYLD_CHAINED_FIXUPS:
            minimum = ALLOWED_METADATA_COMMANDS[cmd]
            if cmdsize < minimum:
                raise MachOError(
                    f"load command 0x{cmd:x} cmdsize {cmdsize} < {minimum}"
                )
            if chained_fixups is not None:
                raise MachOError("duplicate LC_DYLD_CHAINED_FIXUPS command")
            fx_dataoff, fx_datasize = struct.unpack_from("<II", raw, offset + 8)
            _need(raw, fx_dataoff, fx_datasize, "LC_DYLD_CHAINED_FIXUPS payload")
            chained_fixups = (fx_dataoff, fx_datasize)
        elif cmd in ALLOWED_METADATA_COMMANDS:
            minimum = ALLOWED_METADATA_COMMANDS[cmd]
            if cmdsize < minimum:
                raise MachOError(
                    f"load command 0x{cmd:x} cmdsize {cmdsize} < {minimum}"
                )
        else:
            raise MachOError(f"unsupported load command 0x{cmd:x}")
        offset += cmdsize

    if offset != commands_end:
        raise MachOError("load command sizes do not sum to sizeofcmds")

    file_ranges.sort()
    for previous, current in zip(file_ranges, file_ranges[1:]):
        if current[0] < previous[1]:
            raise MachOError(
                f"segment file ranges overlap: {previous[2]} and {current[2]}"
            )

    if text_vmaddr is None or text_vmsize is None or text_fileoff is None or text_filesize is None:
        raise MachOError("missing __TEXT segment")
    if text_vmsize == 0 or text_filesize == 0:
        raise MachOError("__TEXT segment must have non-zero vmsize/filesize")
    if text_fileoff != 0:
        raise MachOError("__TEXT fileoff must be 0 (kernel Mach-O header at base)")
    if text_filesize < MACH_HEADER_64_SIZE:
        raise MachOError("__TEXT segment is smaller than the Mach-O header")

    mapped_segments: list[KernelSegment] = []
    for segment in segments:
        if not segment.mapped:
            continue
        if segment.vmaddr < text_vmaddr:
            raise MachOError(
                f"mapped segment {segment.name} lies below __TEXT vmaddr"
            )
        vm_offset = segment.vmaddr - text_vmaddr
        mapped_segments.append(
            KernelSegment(
                name=segment.name,
                vmaddr=segment.vmaddr,
                vmsize=segment.vmsize,
                fileoff=segment.fileoff,
                filesize=segment.filesize,
                initprot=segment.initprot,
                maxprot=segment.maxprot,
                flags=segment.flags,
                mapped=True,
                vm_offset=vm_offset,
                zero_fill_size=segment.vmsize - segment.filesize,
            )
        )
    mapped_segments.sort(key=lambda item: (item.vm_offset, item.name))

    previous_end = 0
    for segment in mapped_segments:
        assert segment.vm_offset is not None
        if segment.vm_offset < previous_end:
            raise MachOError(f"mapped segment overlap at {segment.name}")
        previous_end = segment.vm_offset + segment.vmsize
    if previous_end <= 0:
        raise MachOError("no mapped kernel segments")
    flattened_size = previous_end

    normalized_segments: list[KernelSegment] = []
    mapped_by_name = {segment.name: segment for segment in mapped_segments}
    for segment in segments:
        if segment.mapped:
            normalized_segments.append(mapped_by_name[segment.name])
        else:
            normalized_segments.append(segment)

    flattened = bytearray(flattened_size)
    for segment in mapped_segments:
        assert segment.vm_offset is not None
        if segment.filesize:
            flattened[
                segment.vm_offset:segment.vm_offset + segment.filesize
            ] = raw[segment.fileoff:segment.fileoff + segment.filesize]

    if chained_fixups is not None:
        fx_dataoff, fx_datasize = chained_fixups
        _apply_chained_rebases(
            flattened,
            raw[fx_dataoff:fx_dataoff + fx_datasize],
            text_vmaddr,
            segments,
        )

    if len(entry_commands) != 1:
        raise MachOError(
            f"kernel Mach-O must have exactly one entry command, found {len(entry_commands)}"
        )
    entry_source, entry_value, _entry_cmd_offset = entry_commands[0]
    if entry_source == "lc_main":
        if text_fileoff != 0:
            raise MachOError("LC_MAIN entry requires __TEXT fileoff 0")
        if entry_value >= text_filesize or entry_value >= text_vmsize:
            raise MachOError("LC_MAIN entryoff lies outside __TEXT")
        entry_va = text_vmaddr + entry_value
    else:
        entry_va = entry_value
    if entry_va < text_vmaddr:
        raise MachOError("entry point lies below __TEXT vmaddr")
    entry_offset = entry_va - text_vmaddr
    if entry_offset & 3:
        raise MachOError("entry point is not 4-byte aligned")
    if entry_offset + 4 > flattened_size:
        raise MachOError("entry point lies outside the flattened image")
    entry_segment = None
    for segment in mapped_segments:
        assert segment.vm_offset is not None
        start = segment.vm_offset
        end = start + segment.vmsize
        data_end = start + segment.filesize
        if start <= entry_offset and entry_offset + 4 <= end:
            if not (segment.initprot & VM_PROT_EXECUTE):
                raise MachOError(
                    f"entry point lies in non-executable segment {segment.name}"
                )
            if entry_offset + 4 > data_end:
                raise MachOError(
                    f"entry point lies in zero-fill region of segment {segment.name}"
                )
            entry_segment = segment
            break
    if entry_segment is None:
        raise MachOError("entry point does not lie in any mapped segment")

    return KernelImage(
        raw_size=len(raw),
        text_vmaddr=text_vmaddr,
        flattened=bytes(flattened),
        entry_va=entry_va,
        entry_offset=entry_offset,
        entry_source=entry_source,
        segments=tuple(normalized_segments),
    )
