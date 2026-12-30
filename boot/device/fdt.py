#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""RAPHAEL-specific flattened device tree (FDT) generation and validation.

This module implements the T-M1-29 device-target FDT path without external
prebuilt tools:

  - strict FDT (version 17 / last_comp_version 16) tree parse/serialize
    following the Devicetree Specification v0.4 (pinned in
    pins/boot.toml [references.devicetree]);
  - Qualcomm DTBO table parsing (dt_table_header magic 0xd7b7ab1e, 32-byte
    header/entry, AOSP libufdt layout; version 0);
  - stock Android boot v0/v2 appended base FDT extraction (reusing the
    strict boot/gzip/FDT validation in boot/pack/bootimg.py);
  - overlay application following the pinned Linux v6.12 libfdt
    scripts/dtc/libfdt/fdt_overlay.c order (phandle delta, local fixup
    references, __fixups__ symbol resolution, prevent_phandle_overwrite,
    fragment merge, __symbols__ update); and
  - Qualcomm dtbo root identity metadata merge: the overlay root
    model/compatible/qcom,board-id properties replace the base root
    properties while the base qcom,msm-id (and other base root properties)
    are preserved.  Stock dtbo #15 (model RAPHAEL, board-id 0x28/0x0) and the
    read-only workspace verified-image FDT format clue have exactly matching
    root model/compatible/qcom,board-id and base qcom,msm-id 0x153/0x20000.

FDT version 17 has no checksum field; integrity is enforced by the enclosing
boot image SHA-1 id, the gzip CRC32/ISIZE trailer and manifest SHA-256
hashes (the generated manifest records the exact input hashes and indices).

All private FDT bytes and caller paths stay out of generated manifests; only
public structural summaries, identity fields, indices and SHA-256 digests
are recorded.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import re
import struct
import sys
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path

_HERE = Path(__file__).resolve().parent
_REPO = _HERE.parent.parent


def _load_bootimg():
    path = _HERE.parent / "pack" / "bootimg.py"
    if not path.is_file():
        raise RuntimeError(f"missing boot/pack/bootimg.py: {path}")
    loader = importlib.machinery.SourceFileLoader(
        "raphael_device_fdt_bootimg", str(path)
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    if spec is None:
        raise RuntimeError(f"cannot load boot/pack/bootimg.py: {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    loader.exec_module(module)
    return module


BOOTIMG = _load_bootimg()

FDT_MAGIC = BOOTIMG.FDT_MAGIC
FDT_VERSION = BOOTIMG.FDT_VERSION
FDT_LAST_COMP_VERSION = BOOTIMG.FDT_LAST_COMP_VERSION
FDT_HEADER_SIZE = BOOTIMG.FDT_HEADER_SIZE
FDT_TOKEN_BEGIN_NODE = BOOTIMG.FDT_TOKEN_BEGIN_NODE
FDT_TOKEN_END_NODE = BOOTIMG.FDT_TOKEN_END_NODE
FDT_TOKEN_PROP = BOOTIMG.FDT_TOKEN_PROP
FDT_TOKEN_NOP = BOOTIMG.FDT_TOKEN_NOP
FDT_TOKEN_END = BOOTIMG.FDT_TOKEN_END
FDT_MAX_DEPTH = BOOTIMG.FDT_MAX_DEPTH
GZIP_MAGIC = BOOTIMG.GZIP_MAGIC

# Qualcomm/AOSP dt_table_header (version 0):
# magic, total_size, header_size, dt_entry_size, dt_entry_count,
# dt_entries_offset, page_size, version.
DT_TABLE_MAGIC = 0xD7B7AB1E
DT_TABLE_HEADER_STRUCT = struct.Struct(">8I")
DT_TABLE_HEADER_SIZE = DT_TABLE_HEADER_STRUCT.size
DT_TABLE_ENTRY_STRUCT = struct.Struct(">4I")
DT_TABLE_ENTRY_SIZE = 32  # AOSP dt_table_entry: 4 u32 + custom[4]
DT_TABLE_VERSION = 0

# Logical rule identifier recorded in boot-manifest.json provenance.
OVERLAY_RULE = "libfdt-overlay-apply-v1+root-metadata"

HEX_TOKEN_RE = re.compile(r"^0x[0-9a-f]+$")
MAX_PHANDLE = 0xFFFFFFFE  # 0xffffffff is the unresolved placeholder


class FdtError(ValueError):
    """A user-facing FDT / DTBO / stock-boot generation failure."""


class FdtNode:
    __slots__ = ("name", "props", "children")

    def __init__(
        self,
        name: str,
        props: dict[str, bytes] | None = None,
        children: list["FdtNode"] | None = None,
    ) -> None:
        self.name = name
        self.props = props if props is not None else {}
        self.children = children if children is not None else []

    def child(self, name: str) -> "FdtNode | None":
        for item in self.children:
            if item.name == name:
                return item
        return None

    def copy(self) -> "FdtNode":
        return FdtNode(
            self.name,
            dict(self.props),
            [child.copy() for child in self.children],
        )


class FdtTree:
    __slots__ = ("root", "boot_cpuid_phys", "rsvmap")

    def __init__(
        self,
        root: FdtNode,
        boot_cpuid_phys: int,
        rsvmap: tuple[tuple[int, int], ...],
    ) -> None:
        self.root = root
        self.boot_cpuid_phys = boot_cpuid_phys
        self.rsvmap = rsvmap


@dataclass(frozen=True)
class FdtIdentity:
    model: str
    compatible: tuple[str, ...]
    board_id: tuple[int, ...]
    msm_id: tuple[int, ...] | None = None

    def as_manifest(self, *, require_msm: bool = True) -> dict:
        if require_msm and not self.msm_id:
            raise FdtError("FDT identity has no qcom,msm-id")
        return {
            "model": self.model,
            "compatible": list(self.compatible),
            "board_id": [f"0x{value:x}" for value in self.board_id],
            "msm_id": (
                [f"0x{value:x}" for value in self.msm_id]
                if self.msm_id
                else []
            ),
        }


@dataclass(frozen=True)
class BaseFdt:
    index: int
    data: bytes
    identity: FdtIdentity

    @property
    def sha256(self) -> str:
        return _sha256(self.data)

    @property
    def size(self) -> int:
        return len(self.data)


@dataclass(frozen=True)
class StockBootFdts:
    data: bytes
    sha256: str
    header_version: int
    page_size: int
    gzip_stream: bytes
    bases: tuple[BaseFdt, ...]

    @property
    def size(self) -> int:
        return len(self.data)


@dataclass(frozen=True)
class DtboEntry:
    index: int
    offset: int
    size: int
    table_id: int
    rev: int
    data: bytes
    identity: FdtIdentity

    @property
    def sha256(self) -> str:
        return _sha256(self.data)


@dataclass(frozen=True)
class DtboTable:
    data: bytes
    sha256: str
    header_size: int
    entry_size: int
    entry_count: int
    entries_offset: int
    page_size: int
    version: int
    total_size: int
    entries: tuple[DtboEntry, ...]

    @property
    def size(self) -> int:
        return len(self.data)


@dataclass(frozen=True)
class AppliedFdt:
    data: bytes
    identity: FdtIdentity
    header: dict
    summary: dict


@dataclass(frozen=True)
class GeneratedFdt:
    data: bytes
    identity: FdtIdentity
    header: dict
    summary: dict
    provenance: dict

    @property
    def size(self) -> int:
        return len(self.data)

    @property
    def sha256(self) -> str:
        return _sha256(self.data)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _require_bytes(data: object, label: str) -> bytes:
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise FdtError(f"{label} must be bytes-like")
    return bytes(data)


def parse_board_fdt_identity(board_data: object) -> FdtIdentity:
    """Read the sourced RAPHAEL FDT identity from board.toml [boot]."""
    if not isinstance(board_data, dict):
        raise FdtError("board data must be an object")
    boot = board_data.get("boot")
    if not isinstance(boot, dict):
        raise FdtError("board.toml missing [boot] table")
    model = boot.get("fdt_model")
    if not isinstance(model, str) or not model.strip():
        raise FdtError("board.toml [boot].fdt_model must be a non-empty string")
    compatible = boot.get("fdt_compatible")
    if (
        not isinstance(compatible, list)
        or not compatible
        or not all(isinstance(item, str) and item.strip() for item in compatible)
    ):
        raise FdtError(
            "board.toml [boot].fdt_compatible must be a non-empty string list"
        )

    def parse_pair(field: str) -> tuple[int, int]:
        raw = boot.get(field)
        if not isinstance(raw, list) or len(raw) != 2:
            raise FdtError(
                f"board.toml [boot].{field} must be a two-cell hex list"
            )
        values: list[int] = []
        for item in raw:
            if not isinstance(item, str) or not HEX_TOKEN_RE.fullmatch(item):
                raise FdtError(
                    f"board.toml [boot].{field} entries must be 0x... hex strings"
                )
            value = int(item, 16)
            if value > 0xFFFFFFFF:
                raise FdtError(
                    f"board.toml [boot].{field} cells must fit in 32 bits"
                )
            values.append(value)
        return values[0], values[1]

    board_id = parse_pair("fdt_board_id")
    msm_id = parse_pair("fdt_msm_id")
    return FdtIdentity(
        model=model,
        compatible=tuple(compatible),
        board_id=board_id,
        msm_id=msm_id,
    )


def _prop_string(value: bytes, where: str, *, allow_empty: bool = False) -> str:
    if not value or value[-1] != 0:
        raise FdtError(f"{where} is not NUL-terminated")
    raw = value[:-1]
    if not raw and not allow_empty:
        raise FdtError(f"{where} is empty")
    if b"\0" in raw:
        raise FdtError(f"{where} contains an embedded NUL")
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError as exc:
        raise FdtError(f"{where} is not ASCII: {exc}") from exc
    if any(ord(ch) < 0x20 or ord(ch) > 0x7E for ch in text):
        raise FdtError(f"{where} contains non-printable characters")
    return text


def _prop_string_list(value: bytes, where: str) -> tuple[str, ...]:
    if not value or value[-1] != 0:
        raise FdtError(f"{where} is not NUL-terminated")
    parts = value[:-1].split(b"\0")
    if not parts or any(not part for part in parts):
        raise FdtError(f"{where} contains an empty string")
    result: list[str] = []
    for part in parts:
        try:
            text = part.decode("ascii")
        except UnicodeDecodeError as exc:
            raise FdtError(f"{where} is not ASCII: {exc}") from exc
        if any(ord(ch) < 0x20 or ord(ch) > 0x7E for ch in text):
            raise FdtError(f"{where} contains non-printable characters")
        result.append(text)
    return tuple(result)


def _prop_u32s(value: bytes, where: str) -> tuple[int, ...]:
    if not value or len(value) % 4 != 0:
        raise FdtError(f"{where} must be a non-empty list of 32-bit cells")
    return tuple(
        struct.unpack_from(">I", value, offset)[0]
        for offset in range(0, len(value), 4)
    )


def read_identity(root: FdtNode, *, require_msm: bool = True) -> FdtIdentity:
    model_raw = root.props.get("model")
    if model_raw is None:
        raise FdtError("FDT root is missing model")
    model = _prop_string(model_raw, "FDT root model")
    compatible_raw = root.props.get("compatible")
    if compatible_raw is None:
        raise FdtError("FDT root is missing compatible")
    compatible = _prop_string_list(compatible_raw, "FDT root compatible")
    board_raw = root.props.get("qcom,board-id")
    if board_raw is None:
        raise FdtError("FDT root is missing qcom,board-id")
    board_id = _prop_u32s(board_raw, "FDT root qcom,board-id")
    if len(board_id) % 2 != 0 or len(board_id) < 2:
        raise FdtError("FDT root qcom,board-id must contain cell pairs")
    msm_raw = root.props.get("qcom,msm-id")
    msm_id: tuple[int, ...] | None = None
    if msm_raw is None:
        if require_msm:
            raise FdtError("FDT root is missing qcom,msm-id")
    else:
        msm_id = _prop_u32s(msm_raw, "FDT root qcom,msm-id")
        if len(msm_id) % 2 != 0 or len(msm_id) < 2:
            raise FdtError("FDT root qcom,msm-id must contain cell pairs")
    return FdtIdentity(
        model=model,
        compatible=compatible,
        board_id=board_id,
        msm_id=msm_id,
    )


def validate_identity(
    actual: FdtIdentity, expected: FdtIdentity, *, where: str = "FDT"
) -> None:
    if actual.model != expected.model:
        raise FdtError(
            f"{where} model mismatch: got {actual.model!r}, "
            f"expected {expected.model!r}"
        )
    if actual.compatible != expected.compatible:
        raise FdtError(f"{where} compatible mismatch")
    if actual.board_id != expected.board_id:
        raise FdtError(
            f"{where} qcom,board-id mismatch: got "
            f"{[hex(v) for v in actual.board_id]}, expected "
            f"{[hex(v) for v in expected.board_id]}"
        )
    if actual.msm_id != expected.msm_id:
        raise FdtError(
            f"{where} qcom,msm-id mismatch: got "
            f"{None if actual.msm_id is None else [hex(v) for v in actual.msm_id]}, "
            f"expected "
            f"{None if expected.msm_id is None else [hex(v) for v in expected.msm_id]}"
        )


def parse_tree(data: bytes | bytearray | memoryview) -> tuple[FdtTree, object]:
    """Parse an FDT into an ordered tree after strict header/block validation."""
    raw = _require_bytes(data, "FDT data")
    try:
        info = BOOTIMG.parse_fdt(raw)
    except BOOTIMG.BootPackError as exc:
        raise FdtError(str(exc)) from exc
    boot_cpuid_phys = struct.unpack_from(">I", raw, 28)[0]

    rsvmap: list[tuple[int, int]] = []
    pos = info.off_mem_rsvmap
    while True:
        if pos + 16 > len(raw):
            raise FdtError("FDT reservation map truncated")
        addr, size = struct.unpack_from(">QQ", raw, pos)
        pos += 16
        if addr == 0 and size == 0:
            break
        rsvmap.append((addr, size))

    struct_block = raw[
        info.off_dt_struct:info.off_dt_struct + info.size_dt_struct
    ]
    strings = raw[info.off_dt_strings:info.off_dt_strings + info.size_dt_strings]
    stack: list[FdtNode] = []
    root: FdtNode | None = None
    pos = 0
    while pos < len(struct_block):
        if pos + 4 > len(struct_block):
            raise FdtError("FDT structure token truncated")
        token = struct.unpack_from(">I", struct_block, pos)[0]
        pos += 4
        if token == FDT_TOKEN_BEGIN_NODE:
            if len(stack) >= FDT_MAX_DEPTH:
                raise FdtError("FDT node nesting exceeds maximum depth")
            nul = struct_block.find(b"\0", pos)
            if nul < 0:
                raise FdtError("FDT node name is not NUL-terminated")
            name_raw = struct_block[pos:nul]
            try:
                name = name_raw.decode("ascii")
            except UnicodeDecodeError as exc:
                raise FdtError(f"FDT node name is not ASCII: {exc}") from exc
            if any(ord(ch) < 0x20 or ord(ch) > 0x7E for ch in name):
                raise FdtError("FDT node name contains non-printable characters")
            pos = (nul + 1 + 3) & ~3
            if pos > len(struct_block):
                raise FdtError("FDT node name exceeds structure block")
            node = FdtNode(name)
            if not stack:
                if root is not None:
                    raise FdtError("FDT contains duplicate root node")
                if name != "":
                    raise FdtError("FDT root node name must be empty")
                root = node
            else:
                if stack[-1].child(name) is not None:
                    raise FdtError(f"duplicate sibling FDT node: {name!r}")
                stack[-1].children.append(node)
            stack.append(node)
        elif token == FDT_TOKEN_END_NODE:
            if not stack:
                raise FdtError("FDT end-node token without begin-node")
            stack.pop()
        elif token == FDT_TOKEN_PROP:
            if not stack:
                raise FdtError("FDT property outside a node")
            if pos + 8 > len(struct_block):
                raise FdtError("FDT property header truncated")
            length, nameoff = struct.unpack_from(">II", struct_block, pos)
            pos += 8
            if nameoff >= len(strings):
                raise FdtError("FDT property name offset exceeds strings block")
            name_end = strings.find(b"\0", nameoff)
            if name_end < 0:
                raise FdtError("FDT property name is not NUL-terminated")
            try:
                prop_name = strings[nameoff:name_end].decode("ascii")
            except UnicodeDecodeError as exc:
                raise FdtError(f"FDT property name is not ASCII: {exc}") from exc
            if not prop_name:
                raise FdtError("FDT property name is empty")
            if prop_name in stack[-1].props:
                raise FdtError(f"duplicate FDT property: {prop_name!r}")
            if pos + length > len(struct_block):
                raise FdtError("FDT property value exceeds structure block")
            stack[-1].props[prop_name] = bytes(
                struct_block[pos:pos + length]
            )
            pos = (pos + length + 3) & ~3
        elif token == FDT_TOKEN_NOP:
            continue
        elif token == FDT_TOKEN_END:
            if stack:
                raise FdtError("FDT end token while node is still open")
            break
        else:
            raise FdtError(f"unknown FDT structure token 0x{token:x}")
    if root is None or stack:
        raise FdtError("FDT structure block has no complete tree")
    return (
        FdtTree(root, boot_cpuid_phys, tuple(rsvmap)),
        info,
    )


def _tree_counts(root: FdtNode) -> dict:
    nodes = 0
    properties = 0
    stack = [root]
    while stack:
        node = stack.pop()
        nodes += 1
        properties += len(node.props)
        stack.extend(node.children)
    return {
        "nodes": nodes,
        "properties": properties,
        "root_children": len(root.children),
    }


def _header_summary(info: object) -> dict:
    return {
        "totalsize": info.totalsize,
        "version": info.version,
        "last_comp_version": info.last_comp_version,
        "off_mem_rsvmap": info.off_mem_rsvmap,
        "off_dt_struct": info.off_dt_struct,
        "size_dt_struct": info.size_dt_struct,
        "off_dt_strings": info.off_dt_strings,
        "size_dt_strings": info.size_dt_strings,
    }


def describe_fdt_data(
    data: bytes | bytearray | memoryview,
    *,
    expected: FdtIdentity | None = None,
) -> dict:
    """Return public identity/header/summary metadata for one complete FDT."""
    tree, info = parse_tree(data)
    identity = read_identity(tree.root, require_msm=True)
    if expected is not None:
        validate_identity(identity, expected)
    return {
        "identity": identity.as_manifest(require_msm=True),
        "header": _header_summary(info),
        "summary": _tree_counts(tree.root),
    }


def serialize_tree(tree: FdtTree) -> bytes:
    """Serialize a tree deterministically as FDT v17 / last_comp 16."""
    if not isinstance(tree, FdtTree):
        raise FdtError("tree must be an FdtTree")
    strings = bytearray()
    offsets: dict[str, int] = {}

    def nameoff(name: str) -> int:
        if name not in offsets:
            offsets[name] = len(strings)
            strings.extend(name.encode("ascii") + b"\0")
        return offsets[name]

    struct_block = bytearray()

    def emit(node: FdtNode) -> None:
        struct_block.extend(struct.pack(">I", FDT_TOKEN_BEGIN_NODE))
        name_raw = node.name.encode("ascii") + b"\0"
        struct_block.extend(name_raw)
        struct_block.extend(b"\0" * ((-len(name_raw)) & 3))
        for prop_name, value in node.props.items():
            struct_block.extend(
                struct.pack(
                    ">III",
                    FDT_TOKEN_PROP,
                    len(value),
                    nameoff(prop_name),
                )
            )
            struct_block.extend(value)
            struct_block.extend(b"\0" * ((-len(value)) & 3))
        for child in node.children:
            emit(child)
        struct_block.extend(struct.pack(">I", FDT_TOKEN_END_NODE))

    emit(tree.root)
    struct_block.extend(struct.pack(">I", FDT_TOKEN_END))

    rsvmap = bytearray()
    for addr, size in tree.rsvmap:
        rsvmap.extend(struct.pack(">QQ", addr, size))
    rsvmap.extend(b"\0" * 16)

    off_rsvmap = FDT_HEADER_SIZE
    off_struct = off_rsvmap + len(rsvmap)
    off_struct = (off_struct + 3) & ~3
    struct_pad = off_struct - (off_rsvmap + len(rsvmap))
    off_strings = (off_struct + len(struct_block) + 3) & ~3
    strings_pad = off_strings - (off_struct + len(struct_block))
    totalsize = off_strings + len(strings)
    header = struct.pack(
        ">10I",
        FDT_MAGIC,
        totalsize,
        off_struct,
        off_strings,
        off_rsvmap,
        FDT_VERSION,
        FDT_LAST_COMP_VERSION,
        tree.boot_cpuid_phys,
        len(strings),
        len(struct_block),
    )
    out = (
        header
        + bytes(rsvmap)
        + b"\0" * struct_pad
        + bytes(struct_block)
        + b"\0" * strings_pad
        + bytes(strings)
    )
    try:
        BOOTIMG.parse_fdt(out)
    except BOOTIMG.BootPackError as exc:
        raise FdtError(f"serialized FDT is invalid: {exc}") from exc
    return out


def _get_phandle(node: FdtNode) -> int:
    values = []
    for key in ("phandle", "linux,phandle"):
        if key in node.props:
            raw = node.props[key]
            if len(raw) != 4:
                raise FdtError(f"{key} property must be one 32-bit cell")
            value = struct.unpack(">I", raw)[0]
            if value == 0xFFFFFFFF or value == 0:
                raise FdtError(f"invalid {key} value 0x{value:x}")
            values.append(value)
    if len(values) == 2 and values[0] != values[1]:
        raise FdtError("phandle and linux,phandle disagree")
    return values[0] if values else 0


def _set_phandle_prop(node: FdtNode, value: int) -> None:
    for key in ("phandle", "linux,phandle"):
        if key in node.props:
            if len(node.props[key]) != 4:
                raise FdtError(f"{key} property must be one 32-bit cell")
            node.props[key] = struct.pack(">I", value)


def _find_path(root: FdtNode, path: str) -> FdtNode:
    if not isinstance(path, str) or not path.startswith("/"):
        raise FdtError("FDT path must be absolute")
    if path == "/":
        return root
    parts = path[1:].split("/")
    if any(not part for part in parts):
        raise FdtError(f"invalid FDT path: {path!r}")
    current = root
    for part in parts:
        nxt = current.child(part)
        if nxt is None:
            raise FdtError(f"FDT path not found: {path}")
        current = nxt
    return current


def _path_of(root: FdtNode, target: FdtNode) -> str | None:
    if root is target:
        return "/"

    def walk(node: FdtNode, prefix: str) -> str | None:
        for child in node.children:
            path = prefix + "/" + child.name
            if child is target:
                return path
            found = walk(child, path)
            if found is not None:
                return found
        return None

    return walk(root, "")


def _node_paths(root: FdtNode) -> set[str]:
    paths: set[str] = set()
    stack: list[tuple[str, FdtNode]] = [("/", root)]
    while stack:
        path, node = stack.pop()
        paths.add(path)
        for child in node.children:
            child_path = "/" + child.name if path == "/" else path + "/" + child.name
            stack.append((child_path, child))
    return paths


def _max_phandle(root: FdtNode) -> int:
    maximum = 0
    stack = [root]
    while stack:
        node = stack.pop()
        value = _get_phandle(node)
        if value > maximum:
            maximum = value
        stack.extend(node.children)
    return maximum


def _adjust_node_phandles(node: FdtNode, delta: int) -> None:
    for key in ("phandle", "linux,phandle"):
        if key in node.props:
            raw = node.props[key]
            if len(raw) != 4:
                raise FdtError(f"{key} property must be one 32-bit cell")
            old = struct.unpack(">I", raw)[0]
            new = old + delta
            if new > MAX_PHANDLE:
                raise FdtError("overlay phandle overflow after delta shift")
            node.props[key] = struct.pack(">I", new)
    for child in node.children:
        _adjust_node_phandles(child, delta)


def _update_local_refs(
    tree_node: FdtNode, fixup_node: FdtNode, delta: int
) -> None:
    for name, fixup_val in fixup_node.props.items():
        if len(fixup_val) % 4 != 0:
            raise FdtError("__local_fixups__ value is not a u32 offset list")
        if name not in tree_node.props:
            raise FdtError("__local_fixups__ references a missing property")
        value = bytearray(tree_node.props[name])
        for index in range(0, len(fixup_val), 4):
            offset = struct.unpack_from(">I", fixup_val, index)[0]
            if offset + 4 > len(value):
                raise FdtError("__local_fixups__ offset exceeds property value")
            old = struct.unpack_from(">I", value, offset)[0]
            new = old + delta
            if new > MAX_PHANDLE:
                raise FdtError("local phandle reference overflow")
            struct.pack_into(">I", value, offset, new)
        tree_node.props[name] = bytes(value)
    for fixup_child in fixup_node.children:
        tree_child = tree_node.child(fixup_child.name)
        if tree_child is None:
            raise FdtError("__local_fixups__ node path does not exist in overlay")
        _update_local_refs(tree_child, fixup_child, delta)


def _replace_conflicting_refs(
    tree_node: FdtNode,
    fixup_node: FdtNode,
    old_value: int,
    new_value: int,
) -> None:
    for name, fixup_val in fixup_node.props.items():
        if len(fixup_val) % 4 != 0:
            raise FdtError("__local_fixups__ value is not a u32 offset list")
        if name not in tree_node.props:
            raise FdtError("__local_fixups__ references a missing property")
        value = bytearray(tree_node.props[name])
        for index in range(0, len(fixup_val), 4):
            offset = struct.unpack_from(">I", fixup_val, index)[0]
            if offset + 4 > len(value):
                raise FdtError("__local_fixups__ offset exceeds property value")
            current = struct.unpack_from(">I", value, offset)[0]
            if current == old_value:
                struct.pack_into(">I", value, offset, new_value)
        tree_node.props[name] = bytes(value)
    for fixup_child in fixup_node.children:
        tree_child = tree_node.child(fixup_child.name)
        if tree_child is None:
            raise FdtError("__local_fixups__ node path does not exist in overlay")
        _replace_conflicting_refs(tree_child, fixup_child, old_value, new_value)


def _fixup_phandles(base_root: FdtNode, overlay_root: FdtNode) -> None:
    fixups = overlay_root.child("__fixups__")
    if fixups is None:
        return
    symbols = base_root.child("__symbols__")
    if symbols is None and fixups.props:
        raise FdtError("base FDT has no /__symbols__ for overlay __fixups__")
    for label, value in fixups.props.items():
        assert symbols is not None
        symbol_path_raw = symbols.props.get(label)
        if symbol_path_raw is None:
            raise FdtError(f"base FDT is missing overlay fixup symbol {label!r}")
        symbol_path = _prop_string(
            symbol_path_raw, f"base symbol {label!r} path"
        )
        target = _find_path(base_root, symbol_path)
        phandle = _get_phandle(target)
        if phandle == 0:
            raise FdtError(
                f"base symbol {label!r} node has no phandle"
            )
        if not value or value[-1] != 0:
            raise FdtError(f"overlay __fixups__[{label!r}] is not NUL-terminated")
        raw_entries = value[:-1].split(b"\0")
        if not raw_entries or any(not entry for entry in raw_entries):
            raise FdtError(f"overlay __fixups__[{label!r}] has empty entries")
        for raw_entry in raw_entries:
            try:
                entry = raw_entry.decode("ascii")
            except UnicodeDecodeError as exc:
                raise FdtError(
                    f"overlay __fixups__[{label!r}] is not ASCII"
                ) from exc
            first = entry.find(":")
            second = entry.find(":", first + 1) if first >= 0 else -1
            if first <= 0 or second <= first + 1 or second == len(entry) - 1:
                raise FdtError(
                    f"malformed overlay fixup entry for label {label!r}"
                )
            path = entry[:first]
            prop_name = entry[first + 1:second]
            offset_text = entry[second + 1:]
            if not offset_text.isdigit():
                raise FdtError("overlay fixup offset must be decimal")
            offset = int(offset_text)
            overlay_node = _find_path(overlay_root, path)
            raw_prop = overlay_node.props.get(prop_name)
            if raw_prop is None:
                raise FdtError("overlay fixup property does not exist")
            patched = bytearray(raw_prop)
            if offset + 4 > len(patched):
                raise FdtError("overlay fixup offset exceeds property value")
            struct.pack_into(">I", patched, offset, phandle)
            overlay_node.props[prop_name] = bytes(patched)


def _resolve_overlay_target(base_root: FdtNode, fragment: FdtNode) -> FdtNode:
    if "target" in fragment.props:
        raw = fragment.props["target"]
        if len(raw) != 4:
            raise FdtError("overlay fragment target must be one 32-bit cell")
        phandle = struct.unpack(">I", raw)[0]
        if phandle == 0xFFFFFFFF:
            raise FdtError("overlay fragment target phandle is unresolved")
        if phandle != 0:
            found: list[FdtNode] = []
            stack = [base_root]
            while stack:
                node = stack.pop()
                if _get_phandle(node) == phandle:
                    found.append(node)
                stack.extend(node.children)
            if not found:
                raise FdtError(
                    f"overlay fragment target phandle 0x{phandle:x} not in base"
                )
            if len(found) > 1:
                raise FdtError(
                    f"base FDT has duplicate phandle 0x{phandle:x}"
                )
            return found[0]
    if "target-path" in fragment.props:
        path = _prop_string(
            fragment.props["target-path"], "overlay fragment target-path"
        )
        return _find_path(base_root, path)
    raise FdtError("overlay fragment has no target or target-path")


def _prevent_phandle_overwrite(
    base_root: FdtNode, overlay_root: FdtNode
) -> None:
    local_fixups = overlay_root.child("__local_fixups__")

    def replace_old(old_value: int, new_value: int) -> None:
        if local_fixups is not None:
            _replace_conflicting_refs(
                overlay_root, local_fixups, old_value, new_value
            )

    def walk(base_node: FdtNode, overlay_node: FdtNode) -> None:
        base_phandle = _get_phandle(base_node)
        overlay_phandle = _get_phandle(overlay_node)
        if base_phandle and overlay_phandle:
            _set_phandle_prop(overlay_node, base_phandle)
            replace_old(overlay_phandle, base_phandle)
        for overlay_child in overlay_node.children:
            base_child = base_node.child(overlay_child.name)
            if base_child is not None:
                walk(base_child, overlay_child)

    for fragment in overlay_root.children:
        overlay_node = fragment.child("__overlay__")
        if overlay_node is None:
            continue
        target = _resolve_overlay_target(base_root, fragment)
        walk(target, overlay_node)


def _merge_node(base_node: FdtNode, overlay_node: FdtNode) -> None:
    for name, value in overlay_node.props.items():
        base_node.props[name] = value
    for overlay_child in overlay_node.children:
        base_child = base_node.child(overlay_child.name)
        if base_child is None:
            base_node.children.append(overlay_child.copy())
        else:
            _merge_node(base_child, overlay_child)


def _merge_overlay(base_root: FdtNode, overlay_root: FdtNode) -> None:
    for fragment in overlay_root.children:
        overlay_node = fragment.child("__overlay__")
        if overlay_node is None:
            continue
        target = _resolve_overlay_target(base_root, fragment)
        _merge_node(target, overlay_node)


def _update_symbols(base_root: FdtNode, overlay_root: FdtNode) -> None:
    overlay_symbols = overlay_root.child("__symbols__")
    if overlay_symbols is None:
        return
    base_symbols = base_root.child("__symbols__")
    if base_symbols is None:
        base_symbols = FdtNode("__symbols__")
        base_root.children.append(base_symbols)
    for label, raw_path in overlay_symbols.props.items():
        path = _prop_string(
            raw_path, f"overlay symbol {label!r} path"
        )
        if not path.startswith("/"):
            raise FdtError("overlay symbol path must be absolute")
        slash = path.find("/", 1)
        if slash < 0:
            continue
        fragment_name = path[1:slash]
        rest = path[slash:]
        if len(rest) > 13 and rest.startswith("/__overlay__/"):
            relative = rest[13:]
        elif rest == "/__overlay__":
            relative = ""
        else:
            continue
        fragment = overlay_root.child(fragment_name)
        if fragment is None or fragment.child("__overlay__") is None:
            raise FdtError(
                f"overlay symbol {label!r} references a missing fragment"
            )
        target = _resolve_overlay_target(base_root, fragment)
        if "target-path" in fragment.props:
            target_path = _prop_string(
                fragment.props["target-path"], "overlay target-path"
            )
        else:
            found_path = _path_of(base_root, target)
            if found_path is None:
                raise FdtError("overlay target path is not in base FDT")
            target_path = found_path
        if target_path == "/":
            new_path = "/" + relative if relative else "/"
        else:
            new_path = target_path + ("/" + relative if relative else "")
        base_symbols.props[label] = (new_path + "\0").encode("ascii")


def validate_tree_integrity(tree: FdtTree) -> None:
    """Check clean merged-tree invariants (phandles, symbols, no plumbing)."""
    root = tree.root
    phandles: dict[int, str] = {}
    stack: list[tuple[str, FdtNode]] = [("/", root)]
    while stack:
        path, node = stack.pop()
        if path == "/":
            for child in node.children:
                if (
                    child.name in ("__fixups__", "__local_fixups__")
                    or child.name.startswith("fragment@")
                ):
                    raise FdtError(
                        f"merged FDT contains overlay plumbing node {child.name!r}"
                    )
        phandle = _get_phandle(node)
        if phandle:
            if phandle in phandles:
                raise FdtError(f"duplicate FDT phandle 0x{phandle:x} in result")
            phandles[phandle] = path
        for child in node.children:
            child_path = "/" + child.name if path == "/" else path + "/" + child.name
            stack.append((child_path, child))
    symbols = root.child("__symbols__")
    if symbols is not None:
        for label, raw_path in symbols.props.items():
            path = _prop_string(raw_path, f"symbol {label!r} path")
            try:
                _find_path(root, path)
            except FdtError as exc:
                raise FdtError(
                    f"symbol {label!r} points to missing node {path!r}"
                ) from exc


def apply_overlay_data(
    base_data: bytes | bytearray | memoryview,
    overlay_data: bytes | bytearray | memoryview,
    *,
    expected: FdtIdentity | None = None,
) -> AppliedFdt:
    """Apply one Qualcomm DTBO overlay to a base FDT and return the result."""
    base_raw = _require_bytes(base_data, "base FDT")
    overlay_raw = _require_bytes(overlay_data, "overlay FDT")
    base_tree, _ = parse_tree(base_raw)
    overlay_tree, _ = parse_tree(overlay_raw)
    overlay_identity = read_identity(overlay_tree.root, require_msm=False)
    base_identity = read_identity(base_tree.root, require_msm=True)
    base_paths = _node_paths(base_tree.root)

    delta = _max_phandle(base_tree.root)
    _adjust_node_phandles(overlay_tree.root, delta)
    local_fixups = overlay_tree.root.child("__local_fixups__")
    if local_fixups is not None:
        _update_local_refs(overlay_tree.root, local_fixups, delta)
    _fixup_phandles(base_tree.root, overlay_tree.root)
    _prevent_phandle_overwrite(base_tree.root, overlay_tree.root)
    _merge_overlay(base_tree.root, overlay_tree.root)
    _update_symbols(base_tree.root, overlay_tree.root)

    # Qualcomm dtbo authoring convention evidenced by the stock #15 overlay
    # root metadata matching the verified-image FDT root format clue: the
    # overlay root model/compatible/qcom,board-id replace the base root
    # properties; base qcom,msm-id and other root props are preserved.
    for name, value in overlay_tree.root.props.items():
        base_tree.root.props[name] = value

    merged_paths = _node_paths(base_tree.root)
    missing = sorted(base_paths - merged_paths)
    if missing:
        raise FdtError(
            "merged FDT is missing base nodes (first missing: "
            f"{missing[0]})"
        )
    validate_tree_integrity(base_tree)
    result = serialize_tree(base_tree)
    result_tree, result_info = parse_tree(result)
    identity = read_identity(result_tree.root, require_msm=True)
    if expected is not None:
        validate_identity(identity, expected, where="generated RAPHAEL FDT")
    else:
        validate_identity(
            identity,
            FdtIdentity(
                model=overlay_identity.model,
                compatible=overlay_identity.compatible,
                board_id=overlay_identity.board_id,
                msm_id=base_identity.msm_id,
            ),
            where="generated FDT",
        )
    return AppliedFdt(
        data=result,
        identity=identity,
        header=_header_summary(result_info),
        summary=_tree_counts(result_tree.root),
    )


def parse_dtbo_table(data: bytes | bytearray | memoryview) -> DtboTable:
    """Parse/validate a Qualcomm DTBO image table and every FDT overlay."""
    raw = _require_bytes(data, "DTBO image")
    if len(raw) < DT_TABLE_HEADER_SIZE:
        raise FdtError("DTBO image is truncated (no table header)")
    (
        magic,
        total_size,
        header_size,
        entry_size,
        entry_count,
        entries_offset,
        page_size,
        version,
    ) = DT_TABLE_HEADER_STRUCT.unpack_from(raw, 0)
    if magic != DT_TABLE_MAGIC:
        raise FdtError(
            f"bad DTBO magic 0x{magic:08x} (expected 0x{DT_TABLE_MAGIC:08x})"
        )
    if total_size > len(raw) or total_size < DT_TABLE_HEADER_SIZE:
        raise FdtError("DTBO total_size is out of bounds")
    if header_size < DT_TABLE_HEADER_SIZE or header_size > total_size:
        raise FdtError("DTBO header_size is out of bounds")
    if entry_size < DT_TABLE_ENTRY_SIZE:
        raise FdtError(
            f"DTBO entry_size {entry_size} is smaller than {DT_TABLE_ENTRY_SIZE}"
        )
    if entry_count == 0:
        raise FdtError("DTBO table has no entries")
    if entries_offset < header_size:
        raise FdtError("DTBO entries_offset precedes header_size")
    table_end = entries_offset + entry_count * entry_size
    if table_end > total_size:
        raise FdtError("DTBO entry table exceeds total_size")
    if version != DT_TABLE_VERSION:
        raise FdtError(
            f"unsupported DTBO table version {version} (expected {DT_TABLE_VERSION})"
        )
    if (
        page_size < BOOTIMG.MIN_PAGE_SIZE
        or page_size > BOOTIMG.MAX_PAGE_SIZE
        or (page_size & (page_size - 1)) != 0
    ):
        raise FdtError("DTBO page_size must be a power of two in 2048..65536")

    raw_entries: list[tuple[int, int, int, int, int]] = []
    for index in range(entry_count):
        offset = entries_offset + index * entry_size
        dt_size, dt_offset, table_id, rev = DT_TABLE_ENTRY_STRUCT.unpack_from(
            raw, offset
        )
        if dt_size < FDT_HEADER_SIZE:
            raise FdtError(f"DTBO entry {index} size is smaller than an FDT header")
        if dt_offset < table_end:
            raise FdtError(f"DTBO entry {index} overlaps the table header")
        if dt_offset + dt_size > total_size:
            raise FdtError(f"DTBO entry {index} exceeds total_size")
        raw_entries.append((index, dt_size, dt_offset, table_id, rev))

    ordered = sorted(raw_entries, key=lambda item: item[2])
    previous_end = table_end
    for index, size, offset, _table_id, _rev in ordered:
        if offset < previous_end:
            raise FdtError(f"DTBO entry {index} overlaps another entry")
        previous_end = offset + size

    entries: list[DtboEntry] = []
    seen_hashes: dict[str, int] = {}
    for index, size, offset, table_id, rev in raw_entries:
        chunk = raw[offset:offset + size]
        tree, _ = parse_tree(chunk)
        identity = read_identity(tree.root, require_msm=False)
        digest = _sha256(chunk)
        if digest in seen_hashes:
            raise FdtError(
                f"DTBO entries {seen_hashes[digest]} and {index} are duplicates"
            )
        seen_hashes[digest] = index
        entries.append(
            DtboEntry(
                index=index,
                offset=offset,
                size=size,
                table_id=table_id,
                rev=rev,
                data=chunk,
                identity=identity,
            )
        )
    return DtboTable(
        data=raw,
        sha256=_sha256(raw),
        header_size=header_size,
        entry_size=entry_size,
        entry_count=entry_count,
        entries_offset=entries_offset,
        page_size=page_size,
        version=version,
        total_size=total_size,
        entries=tuple(entries),
    )


def parse_stock_boot_fdts(
    data: bytes | bytearray | memoryview,
) -> StockBootFdts:
    """Extract the appended base FDTs from a stock Android boot v0/v2 image."""
    raw = _require_bytes(data, "stock boot image")
    if len(raw) < BOOTIMG.BOOT_HEADER_V0_SIZE or raw[:8] != BOOTIMG.BOOT_MAGIC:
        raise FdtError("stock boot image has bad magic or truncated header")
    page_size, header_version = struct.unpack_from("<II", raw, 36)
    try:
        BOOTIMG._validate_page_size(page_size)
        BOOTIMG._validate_header_version(header_version)
    except BOOTIMG.BootPackError as exc:
        raise FdtError(str(exc)) from exc
    if header_version == BOOTIMG.BOOT_HEADER_V0_VERSION:
        fields = BOOTIMG.HEADER_V0_STRUCT.unpack_from(raw, 0)
        kernel_size = fields[1]
        ramdisk_size = fields[3]
        second_size = fields[5]
        dtbo_size = 0
        dtb_size = 0
    else:
        if len(raw) < BOOTIMG.BOOT_HEADER_V2_SIZE:
            raise FdtError("stock boot image v2 header is truncated")
        fields = BOOTIMG.HEADER_V2_STRUCT.unpack_from(raw, 0)
        kernel_size = fields[1]
        ramdisk_size = fields[3]
        second_size = fields[5]
        dtbo_size = fields[15]
        header_size_field = fields[17]
        dtb_size = fields[18]
        if header_size_field != BOOTIMG.BOOT_HEADER_V2_SIZE:
            raise FdtError("stock boot v2 header_size mismatch")
    used = page_size * (
        1
        + BOOTIMG.pages_for(kernel_size, page_size)
        + BOOTIMG.pages_for(ramdisk_size, page_size)
        + BOOTIMG.pages_for(second_size, page_size)
        + BOOTIMG.pages_for(dtbo_size, page_size)
        + BOOTIMG.pages_for(dtb_size, page_size)
    )
    if used > len(raw):
        raise FdtError("stock boot image is truncated")
    if any(raw[used:]):
        raise FdtError("stock boot image has non-zero trailing bytes")
    try:
        parsed = BOOTIMG.parse_boot_image(raw[:used])
    except BOOTIMG.BootPackError as exc:
        raise FdtError(f"stock boot image validation failed: {exc}") from exc
    if parsed.kernel[:2] != GZIP_MAGIC:
        raise FdtError("stock boot kernel section is not gzip-compressed")
    try:
        gzip_stream, trailing = BOOTIMG.split_gzip_stream(parsed.kernel)
        infos = BOOTIMG.parse_appended_fdts(trailing)
    except BOOTIMG.BootPackError as exc:
        raise FdtError(f"stock boot appended FDT validation failed: {exc}") from exc
    bases: list[BaseFdt] = []
    offset = 0
    for index, info in enumerate(infos):
        chunk = trailing[offset:offset + info.totalsize]
        tree, _ = parse_tree(chunk)
        identity = read_identity(tree.root, require_msm=True)
        bases.append(BaseFdt(index=index, data=chunk, identity=identity))
        offset += info.totalsize
    return StockBootFdts(
        data=raw,
        sha256=_sha256(raw),
        header_version=header_version,
        page_size=page_size,
        gzip_stream=gzip_stream,
        bases=tuple(bases),
    )


def _identity_matches_pair(
    actual: tuple[int, ...] | None, expected: tuple[int, ...]
) -> bool:
    if actual is None:
        return False
    if actual == expected:
        return True
    # Qualcomm properties can carry multiple cell pairs; match one pair.
    if len(expected) == 2 and len(actual) % 2 == 0:
        for index in range(0, len(actual), 2):
            if actual[index:index + 2] == expected:
                return True
    return False


def generate_from_stock(
    stock_boot_data: bytes | bytearray | memoryview,
    dtbo_data: bytes | bytearray | memoryview,
    expected: FdtIdentity,
) -> GeneratedFdt:
    """Select the matching stock base + RAPHAEL overlay and apply it."""
    if not isinstance(expected, FdtIdentity):
        raise FdtError("expected identity must be an FdtIdentity")
    stock = parse_stock_boot_fdts(stock_boot_data)
    dtbo = parse_dtbo_table(dtbo_data)

    base_candidates = [
        base
        for base in stock.bases
        if _identity_matches_pair(base.identity.msm_id, expected.msm_id or ())
    ]
    if not base_candidates:
        raise FdtError(
            "stock boot has no base FDT matching expected qcom,msm-id"
        )
    if len(base_candidates) > 1:
        raise FdtError(
            "stock boot has multiple base FDTs matching expected qcom,msm-id"
        )
    base = base_candidates[0]

    overlay_candidates = []
    for entry in dtbo.entries:
        identity = entry.identity
        if identity.model != expected.model:
            continue
        if identity.compatible != expected.compatible:
            continue
        if identity.board_id != expected.board_id:
            continue
        if identity.msm_id is not None and not _identity_matches_pair(
            identity.msm_id, expected.msm_id or ()
        ):
            continue
        overlay_candidates.append(entry)
    if not overlay_candidates:
        raise FdtError(
            f"DTBO has no {expected.model} overlay for expected "
            "compatible/qcom,board-id/qcom,msm-id"
        )
    if len(overlay_candidates) > 1:
        raise FdtError(
            f"DTBO has multiple {expected.model} overlays for expected identity"
        )
    overlay = overlay_candidates[0]

    applied = apply_overlay_data(base.data, overlay.data, expected=expected)
    provenance = {
        "rule": OVERLAY_RULE,
        "stock_boot": {
            "size": stock.size,
            "sha256": stock.sha256,
            "boot_header_version": stock.header_version,
            "page_size": stock.page_size,
            "base_fdt_index": base.index,
            "base_fdt_size": base.size,
            "base_fdt_sha256": base.sha256,
            "base_fdt_identity": base.identity.as_manifest(require_msm=True),
        },
        "dtbo": {
            "size": dtbo.size,
            "sha256": dtbo.sha256,
            "header_size": dtbo.header_size,
            "entry_size": dtbo.entry_size,
            "entry_count": dtbo.entry_count,
            "total_size": dtbo.total_size,
        },
        "overlay": {
            "index": overlay.index,
            "size": overlay.size,
            "sha256": overlay.sha256,
            "id": f"0x{overlay.table_id:x}",
            "rev": f"0x{overlay.rev:x}",
            "identity": overlay.identity.as_manifest(require_msm=False),
        },
    }
    return GeneratedFdt(
        data=applied.data,
        identity=applied.identity,
        header=applied.header,
        summary=applied.summary,
        provenance=provenance,
    )


def _is_ignored_repo_path(root: Path, rel: Path) -> bool:
    parts = rel.parts
    if not parts:
        return False
    if parts[0] in ("inputs", "artifacts"):
        return True
    if len(parts) >= 2 and (parts[0], parts[1]) in (
        ("research", "inputs"),
        ("research", "xnu"),
    ):
        return True
    if not (root / ".git").exists():
        return False
    import subprocess

    cp = subprocess.run(
        ["git", "-C", str(root), "check-ignore", "-q", "--", rel.as_posix()],
        capture_output=True,
    )
    return cp.returncode == 0


def _check_local_or_outside(root: Path, path: Path, label: str) -> None:
    resolved = path.resolve()
    try:
        rel = resolved.relative_to(root.resolve())
    except ValueError:
        return
    if not _is_ignored_repo_path(root.resolve(), rel):
        raise FdtError(
            f"{label} must not be inside a tracked repository path: "
            f"{rel.as_posix()} (use gitignored inputs/ or artifacts/)"
        )


def _read_private_input(root: Path, value: str, label: str) -> bytes:
    path = Path(value)
    if not path.is_absolute():
        path = Path.cwd() / path
    path = path.resolve()
    _check_local_or_outside(root, path, label)
    if not path.is_file():
        raise FdtError(f"missing {label}")
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise FdtError(f"cannot read {label}: {exc}") from exc
    if not data:
        raise FdtError(f"empty {label}")
    return data


def _load_board_identity(root: Path) -> tuple[FdtIdentity, str]:
    board_path = root / "boards" / "raphael" / "board.toml"
    if not board_path.is_file():
        raise FdtError(f"missing board.toml: {board_path}")
    raw = board_path.read_bytes()
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise FdtError(f"invalid board.toml: {exc}") from exc
    return parse_board_fdt_identity(data), _sha256(raw)


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{path.name}.", dir=str(path.parent)
    )
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _cmd_generate(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    expected, board_sha = _load_board_identity(root)
    output = Path(args.output)
    if not output.is_absolute():
        output = Path.cwd() / output
    output = output.resolve()
    manifest_path = Path(args.manifest)
    if not manifest_path.is_absolute():
        manifest_path = Path.cwd() / manifest_path
    manifest_path = manifest_path.resolve()
    _check_local_or_outside(root, output, "output")
    _check_local_or_outside(root, manifest_path, "manifest")
    if output == manifest_path:
        raise FdtError("output and manifest must be different paths")
    stock = _read_private_input(root, args.stock_boot, "stock boot input")
    dtbo = _read_private_input(root, args.dtbo, "DTBO input")
    generated = generate_from_stock(stock, dtbo, expected)
    manifest = {
        "schema_version": 1,
        "kind": "raphael-fdt",
        "tool": "boot/device/fdt.py",
        "board": {
            "path": "boards/raphael/board.toml",
            "sha256": board_sha,
        },
        "rule": OVERLAY_RULE,
        "identity": generated.identity.as_manifest(require_msm=True),
        "header": generated.header,
        "summary": generated.summary,
        "size": generated.size,
        "sha256": generated.sha256,
        "magic": f"0x{FDT_MAGIC:08x}",
        "provenance": generated.provenance,
        "provenance_sha256": _sha256(
            json.dumps(
                generated.provenance,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ),
    }
    manifest_bytes = (
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True)
        + "\n"
    ).encode("utf-8")
    _atomic_write(output, generated.data)
    _atomic_write(manifest_path, manifest_bytes)
    print(f"fdt: {output.name} ({generated.size} bytes, sha256 {generated.sha256})")
    print(
        "identity: "
        f"model={generated.identity.model} "
        f"board-id={[hex(v) for v in generated.identity.board_id]} "
        f"msm-id={[hex(v) for v in (generated.identity.msm_id or ())]}"
    )
    print(f"manifest: {manifest_path.name} ({_sha256(manifest_bytes)})")
    return 0


def _cmd_inspect(args: argparse.Namespace) -> int:
    root = Path(args.root).resolve()
    expected, _ = _load_board_identity(root)
    data = _read_private_input(root, args.fdt, "FDT input")
    summary = describe_fdt_data(data, expected=expected)
    payload = {
        "identity": summary["identity"],
        "header": summary["header"],
        "summary": summary["summary"],
        "size": len(data),
        "sha256": _sha256(data),
        "magic": f"0x{FDT_MAGIC:08x}",
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    generate = sub.add_parser(
        "generate",
        help="apply the matching stock base FDT + DTBO overlay into a RAPHAEL FDT",
    )
    generate.add_argument("--root", default=str(_REPO))
    generate.add_argument("--stock-boot", required=True)
    generate.add_argument("--dtbo", required=True)
    generate.add_argument("--output", required=True)
    generate.add_argument("--manifest", required=True)
    generate.set_defaults(func=_cmd_generate)
    inspect = sub.add_parser(
        "inspect", help="validate one FDT against board.toml [boot] FDT identity"
    )
    inspect.add_argument("--root", default=str(_REPO))
    inspect.add_argument("--fdt", required=True)
    inspect.set_defaults(func=_cmd_inspect)
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except FdtError as exc:
        print(f"fdt: FAIL: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
