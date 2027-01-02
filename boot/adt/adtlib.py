# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Apple Device Tree (ADT) binary format parser/serializer for M0.

ADT node format (little endian):
  u32 nprops, u32 nchildren;
  repeated nprops: char key[32] (NUL-terminated/padded), u32 length_with_flags,
                   value bytes padded to 4-byte alignment;
  followed by nchildren child nodes.

Length bit 31 is preserved as a per-property flag from the template.
This module never embeds Apple template contents; callers read templates from
gitignored private inputs.
"""
from __future__ import annotations

import copy
import hashlib
import json
import struct
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

KEY_SIZE = 32
MAX_NODES = 100_000
MAX_PROPS_PER_NODE = 100_000
MAX_DEPTH = 64
LENGTH_FLAG = 0x80000000
LENGTH_MASK = 0x7FFFFFFF


class AdtError(ValueError):
    """A user-facing ADT parse/generate/validate failure."""


@dataclass
class Property:
    key: str
    key_raw: bytes
    value: bytes
    flag: int = 0  # 0 or 1 for length bit 31


@dataclass
class Node:
    properties: list[Property] = field(default_factory=list)
    children: list["Node"] = field(default_factory=list)

    def get(self, key: str) -> Property | None:
        for prop in self.properties:
            if prop.key == key:
                return prop
        return None

    def require(self, key: str, path: str) -> Property:
        prop = self.get(key)
        if prop is None:
            raise AdtError(f"{path}: missing required property {key!r}")
        return prop

    @property
    def name(self) -> str:
        prop = self.get("name")
        if prop is None:
            return "?"
        return _decode_single_string(prop.value, "node name")

    def child(self, name: str) -> "Node | None":
        for child in self.children:
            if child.name == name:
                return child
        return None

    def require_child(self, name: str, path: str) -> "Node":
        child = self.child(name)
        if child is None:
            raise AdtError(f"{path}: missing required child node {name!r}")
        return child


@dataclass(frozen=True)
class TreeCounts:
    nodes: int
    properties: int
    max_depth: int


def _decode_single_string(value: bytes, field: str) -> str:
    if b"\0" not in value:
        raise AdtError(f"{field}: value is not NUL-terminated")
    raw = value.split(b"\0", 1)[0]
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise AdtError(f"{field}: invalid UTF-8: {exc}") from exc


def _decode_string_list(value: bytes, field: str) -> list[str]:
    if not value.endswith(b"\0"):
        raise AdtError(f"{field}: string list is not NUL-terminated")
    parts = value[:-1].split(b"\0")
    result: list[str] = []
    for part in parts:
        if not part:
            raise AdtError(f"{field}: empty string entry")
        try:
            result.append(part.decode("utf-8"))
        except UnicodeDecodeError as exc:
            raise AdtError(f"{field}: invalid UTF-8: {exc}") from exc
    return result


def _parse_node(
    data: bytes,
    offset: int,
    depth: int,
    counters: list[int],
) -> tuple[Node, int]:
    if depth > MAX_DEPTH:
        raise AdtError(f"ADT nesting too deep (> {MAX_DEPTH})")
    if offset + 8 > len(data):
        raise AdtError(f"truncated node header at offset {offset:#x}")
    nprops, nchildren = struct.unpack_from("<II", data, offset)
    offset += 8
    if nprops > MAX_PROPS_PER_NODE or nchildren > MAX_NODES:
        raise AdtError(f"unreasonable node counts props={nprops} children={nchildren}")
    counters[0] += 1
    if counters[0] > MAX_NODES:
        raise AdtError(f"too many ADT nodes (> {MAX_NODES})")
    node = Node()
    seen: set[str] = set()
    for index in range(nprops):
        if offset + KEY_SIZE + 4 > len(data):
            raise AdtError(f"truncated property at offset {offset:#x}")
        key_raw = data[offset : offset + KEY_SIZE]
        offset += KEY_SIZE
        if b"\0" not in key_raw:
            raise AdtError(f"property {index}: key is not NUL-terminated")
        key_bytes = key_raw.split(b"\0", 1)[0]
        if not key_bytes:
            raise AdtError(f"property {index}: empty key")
        try:
            key = key_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise AdtError(f"property {index}: invalid UTF-8 key: {exc}") from exc
        if key in seen:
            raise AdtError(f"duplicate property {key!r}")
        seen.add(key)
        raw_length = struct.unpack_from("<I", data, offset)[0]
        offset += 4
        flag = raw_length >> 31
        length = raw_length & LENGTH_MASK
        value_end = offset + length
        padded_end = offset + ((length + 3) & ~3)
        if value_end > len(data) or padded_end > len(data):
            raise AdtError(f"property {key!r}: value extends beyond input")
        value = data[offset:value_end]
        offset = padded_end
        node.properties.append(Property(key, key_raw, value, flag))
        counters[1] += 1
    for index in range(nchildren):
        child, offset = _parse_node(data, offset, depth + 1, counters)
        node.children.append(child)
    return node, offset


def parse_adt(data: bytes) -> Node:
    if not isinstance(data, (bytes, bytearray)):
        raise AdtError("ADT input must be bytes")
    raw = bytes(data)
    if len(raw) < 8:
        raise AdtError("ADT input too short")
    counters = [0, 0]
    root, end = _parse_node(raw, 0, 0, counters)
    if end != len(raw):
        raise AdtError(f"trailing bytes after ADT root: {len(raw) - end}")
    if root.get("name") is None:
        raise AdtError("root node missing 'name' property")
    return root


def _serialize_key(prop: Property) -> bytes:
    key_bytes = prop.key.encode("utf-8")
    if not key_bytes or len(key_bytes) >= KEY_SIZE:
        raise AdtError(f"property key does not fit 32-byte field: {prop.key!r}")
    return key_bytes + b"\0" * (KEY_SIZE - len(key_bytes))


def serialize_adt(root: Node) -> bytes:
    chunks: list[bytes] = []

    def emit(node: Node) -> None:
        chunks.append(struct.pack("<II", len(node.properties), len(node.children)))
        for prop in node.properties:
            length = len(prop.value)
            if length > LENGTH_MASK:
                raise AdtError(f"property {prop.key!r}: value too large")
            raw_length = length | (prop.flag << 31)
            chunks.append(_serialize_key(prop))
            chunks.append(struct.pack("<I", raw_length))
            chunks.append(prop.value)
            pad = (-length) & 3
            if pad:
                chunks.append(b"\0" * pad)
        for child in node.children:
            emit(child)

    emit(root)
    return b"".join(chunks)


def tree_counts(root: Node) -> TreeCounts:
    max_depth = 0

    def walk(node: Node, depth: int) -> tuple[int, int]:
        nonlocal max_depth
        max_depth = max(max_depth, depth)
        nodes = 1
        props = len(node.properties)
        for child in node.children:
            cn, cp = walk(child, depth + 1)
            nodes += cn
            props += cp
        return nodes, props

    nodes, props = walk(root, 0)
    return TreeCounts(nodes=nodes, properties=props, max_depth=max_depth)


def _identity_from_board(board_data: dict) -> dict[str, object]:
    adt = board_data.get("adt")
    if not isinstance(adt, dict):
        raise AdtError("board.toml: missing [adt] table")
    model = adt.get("model")
    target_type = adt.get("target_type")
    target_sub_type = adt.get("target_sub_type")
    compatible = adt.get("compatible")
    product_name = adt.get("product_name")
    crypto_hash_method = adt.get("crypto_hash_method")
    unique_chip_id = adt.get("unique_chip_id")
    for field_name, value in (
        ("model", model),
        ("target_type", target_type),
        ("target_sub_type", target_sub_type),
        ("product_name", product_name),
        ("crypto_hash_method", crypto_hash_method),
        ("unique_chip_id", unique_chip_id),
    ):
        if not isinstance(value, str) or not value.strip() or "\0" in value:
            raise AdtError(f"board.toml [adt].{field_name} must be a non-empty string")
    if (
        not isinstance(compatible, list)
        or not compatible
        or not all(isinstance(x, str) and x and "\0" not in x for x in compatible)
    ):
        raise AdtError("board.toml [adt].compatible must be a non-empty string list")
    return {
        "model": model,
        "target_type": target_type,
        "target_sub_type": target_sub_type,
        "compatible": compatible,
        "product_name": product_name,
        "crypto_hash_method": crypto_hash_method,
        "unique_chip_id": unique_chip_id,
    }


def _string_value(value: str) -> bytes:
    raw = value.encode("utf-8")
    if b"\0" in raw:
        raise AdtError("string value contains NUL")
    return raw + b"\0"


def _set_prop(node: Node, path: str, key: str, value: bytes) -> bool:
    prop = node.require(key, path)
    if prop.value == value:
        return False
    prop.value = value
    return True


def _set_or_add_prop(node: Node, key: str, value: bytes) -> bool:
    prop = node.get(key)
    if prop is None:
        key_bytes = key.encode("utf-8")
        if not key_bytes or len(key_bytes) >= KEY_SIZE:
            raise AdtError(f"property key does not fit 32-byte field: {key!r}")
        node.properties.append(
            Property(key=key, key_raw=key_bytes + b"\0" * (KEY_SIZE - len(key_bytes)),
                     value=value, flag=0)
        )
        return True
    if prop.value == value:
        return False
    prop.value = value
    return True


def _set_int_preserving_width(node: Node, path: str, key: str, value: int) -> bool:
    """Set an integer property, preserving the template's 4/8-byte width."""
    prop = node.get(key)
    if prop is None:
        return _set_or_add_prop(node, key, struct.pack("<Q", value))
    if len(prop.value) == 8:
        encoded = struct.pack("<Q", value)
    elif len(prop.value) == 4:
        if value > 0xFFFFFFFF:
            raise AdtError(f"{path}/{key}: value {value} does not fit 32 bits")
        encoded = struct.pack("<I", value)
    else:
        raise AdtError(f"{path}/{key}: unsupported integer property width {len(prop.value)}")
    if prop.value == encoded:
        return False
    prop.value = encoded
    return True


def _cpu_facts_from_board(board_data: dict) -> tuple[int, int, int, list[int]]:
    cpu = board_data.get("cpu")
    if not isinstance(cpu, dict):
        raise AdtError("template has /cpus but board.toml is missing [cpu] facts")
    core_count = cpu.get("core_count")
    timebase = cpu.get("timebase_frequency_hz")
    cpu0_max = cpu.get("cpu0_max_frequency_hz")
    if type(core_count) is not int or core_count <= 0 or core_count > 256:
        raise AdtError("[cpu].core_count must be a positive integer <= 256")
    if type(timebase) is not int or timebase <= 0 or timebase > 0xFFFFFFFF:
        raise AdtError("[cpu].timebase_frequency_hz must be a positive 32-bit integer")
    if type(cpu0_max) is not int or cpu0_max <= 0 or cpu0_max > 0xFFFFFFFF:
        raise AdtError("[cpu].cpu0_max_frequency_hz must be a positive 32-bit integer")
    cores = cpu.get("core")
    if not isinstance(cores, list) or len(cores) != core_count:
        raise AdtError("[cpu].core must list exactly core_count entries")
    mpidrs: list[int] = []
    for index, core in enumerate(cores):
        if not isinstance(core, dict) or core.get("index") != index:
            raise AdtError(f"[cpu].core[{index}].index mismatch")
        raw = core.get("mpidr")
        if not isinstance(raw, str) or not raw.lower().startswith("0x"):
            raise AdtError(f"[cpu].core[{index}].mpidr must be a 0x-prefixed hex string")
        try:
            mpidr = int(raw, 16)
        except ValueError as exc:
            raise AdtError(f"[cpu].core[{index}].mpidr is not hex") from exc
        if mpidr < 0 or mpidr > 0xFFFFFFFF:
            raise AdtError(f"[cpu].core[{index}].mpidr out of range")
        mpidrs.append(mpidr)
    if len(set(mpidrs)) != len(mpidrs):
        raise AdtError("[cpu].core mpidr values must be unique")
    return core_count, timebase, cpu0_max, mpidrs


def _max_phandle(node: Node) -> int:
    best = 0
    prop = node.get("AAPL,phandle")
    if prop is not None and len(prop.value) == 4:
        best = struct.unpack("<I", prop.value)[0]
    for child in node.children:
        best = max(best, _max_phandle(child))
    return best


def _apply_cpu_facts(root: Node, board_data: dict) -> dict[str, object] | None:
    """Patch RAPHAEL CPU topology/timebase facts into an existing /cpus node.

    The D22AP template is a six-core iPhone X device tree with placeholder
    CPU frequencies (all zero).  XNU pe_identify_machine reads cpu0's
    timebase-frequency/clock-frequency from /cpus and rtclock_early_init
    panics on a zero timebase; XNU ml_parse_cpu_topology reads reg (MPIDR),
    state and cluster-type.  For a template without /cpus (synthetic M0
    fixtures) this is a no-op.  With /cpus present, board.toml [cpu] facts
    are authoritative: all CPU nodes get the sourced timebase, reg is set
    to the board MPIDR, and missing nodes up to core_count are cloned from
    the last template CPU node with fresh phandles.
    """
    cpus = root.child("cpus")
    if cpus is None:
        return None
    core_count, timebase, cpu0_max, mpidrs = _cpu_facts_from_board(board_data)
    existing = list(cpus.children)
    if not existing:
        raise AdtError("/cpus has no CPU nodes")
    for index, node in enumerate(existing):
        if node.name != f"cpu{index}":
            raise AdtError(f"/cpus child {index} is {node.name!r}, expected cpu{index}")
    if len(existing) > core_count:
        raise AdtError(
            f"/cpus has {len(existing)} CPU nodes, board core_count is {core_count}"
        )
    added: list[str] = []
    if len(existing) < core_count:
        template = existing[-1]
        template_cluster = template.get("cluster-type")
        if template_cluster is None or template_cluster.value not in (b"E\0", b"P\0"):
            raise AdtError(f"/cpus/{template.name} cluster-type must be E or P")
        template_char = template_cluster.value[:1]
        first_same_cluster = min(
            index
            for index, node in enumerate(existing)
            if node.get("cluster-type") is not None
            and node.get("cluster-type").value[:1] == template_char
        )
        next_phandle = _max_phandle(root) + 1
        drop_prefixes = ("function-",)
        drop_keys = {
            "cpu-impl-reg",
            "coresight-reg",
            "acc-impl-reg",
            "cpm-impl-reg",
            "reg-private",
            "interrupts",
            "interrupt-parent",
        }
        for index in range(len(existing), core_count):
            clone = copy.deepcopy(template)
            clone.properties = [
                prop
                for prop in clone.properties
                if prop.key not in drop_keys
                and not any(prop.key.startswith(prefix) for prefix in drop_prefixes)
            ]
            if next_phandle > 0xFFFFFFFF:
                raise AdtError("AAPL,phandle overflow while adding CPU nodes")
            _set_or_add_prop(clone, "name", _string_value(f"cpu{index}"))
            _set_or_add_prop(clone, "state", _string_value("waiting"))
            _set_or_add_prop(clone, "cpu-id", struct.pack("<I", index))
            _set_or_add_prop(clone, "cluster-core-id", struct.pack("<I", index - first_same_cluster))
            _set_or_add_prop(clone, "l2-cache-id", struct.pack("<I", index - first_same_cluster + 1))
            _set_or_add_prop(clone, "AAPL,phandle", struct.pack("<I", next_phandle))
            next_phandle += 1
            cpus.children.append(clone)
            added.append(f"cpu{index}")
    updated: list[str] = []
    for index, node in enumerate(cpus.children):
        path = f"/cpus/{node.name}"
        if _set_int_preserving_width(node, path, "timebase-frequency", timebase):
            updated.append(f"{path}/timebase-frequency")
        if _set_int_preserving_width(node, path, "reg", mpidrs[index]):
            updated.append(f"{path}/reg")
        if _set_or_add_prop(node, "cpu-id", struct.pack("<I", index)):
            updated.append(f"{path}/cpu-id")
        if _set_or_add_prop(node, "state", _string_value("running" if index == 0 else "waiting")):
            updated.append(f"{path}/state")
        if _set_int_preserving_width(node, path, "die-cluster-id", 0):
            updated.append(f"{path}/die-cluster-id")
        if index == 0 and _set_int_preserving_width(node, path, "clock-frequency", cpu0_max):
            updated.append(f"{path}/clock-frequency")
    return {
        "core_count": core_count,
        "timebase_frequency_hz": timebase,
        "cpu0_max_frequency_hz": cpu0_max,
        "running_cpu": "cpu0",
        "added_cpu_nodes": added,
        "updated_properties": updated,
    }


def _validate_cpu_facts(root: Node, board_data: dict) -> None:
    cpus = root.child("cpus")
    if cpus is None:
        return
    core_count, timebase, _cpu0_max, mpidrs = _cpu_facts_from_board(board_data)
    if len(cpus.children) != core_count:
        raise AdtError(
            f"/cpus has {len(cpus.children)} CPU nodes, expected {core_count}"
        )
    running = 0
    for index, node in enumerate(cpus.children):
        path = f"/cpus/{node.name}"
        if node.name != f"cpu{index}":
            raise AdtError(f"{path}: unexpected CPU node name at index {index}")
        timebase_prop = node.require("timebase-frequency", path)
        if len(timebase_prop.value) not in (4, 8):
            raise AdtError(f"{path}/timebase-frequency: unsupported width")
        actual = int.from_bytes(timebase_prop.value, "little")
        if actual != timebase:
            raise AdtError(
                f"{path}/timebase-frequency: {actual} != board timebase {timebase}"
            )
        reg_prop = node.require("reg", path)
        if len(reg_prop.value) not in (4, 8):
            raise AdtError(f"{path}/reg: unsupported width")
        reg = int.from_bytes(reg_prop.value, "little")
        if reg != mpidrs[index]:
            raise AdtError(f"{path}/reg: {reg:#x} != board mpidr {mpidrs[index]:#x}")
        state = node.require("state", path).value
        if state == b"running\0":
            running += 1
    if running != 1:
        raise AdtError(f"/cpus: expected exactly one running CPU, found {running}")


def _clear_placeholder_flags(root: Node) -> int:
    """Clear Apple ADT property placeholder flags (length bit 31)."""
    count = 0

    def walk(node: Node) -> None:
        nonlocal count
        for prop in node.properties:
            if prop.flag:
                prop.flag = 0
                count += 1
        for child in node.children:
            walk(child)

    walk(root)
    return count


def set_chosen_properties(data: bytes, properties: dict[str, str]) -> bytes:
    """Deterministically set NUL-terminated string properties under /chosen.

    Used by boot/integrate.py to stamp boot version/kernel sha256 metadata
    into the embedded ADT without touching the input artifact or any other
    /chosen properties. Missing/empty malformed input fails closed.

    Apple marks syscfg placeholder properties in the D22AP template with bit 31
    of the length word; iBoot resolves those placeholders before handing the
    tree to XNU. The exported bootloader injects the template ADT directly, so
    clear the placeholder flag while preserving values and lengths: XNU's
    SecureDT (pexpert/gen/device_tree.c) reads the 32-bit length word verbatim,
    and a set bit 31 makes every region check evaluate far past DTEnd and panic.
    """
    if not isinstance(data, (bytes, bytearray)):
        raise AdtError("ADT input must be bytes")
    if not isinstance(properties, dict) or not properties:
        raise AdtError("/chosen properties must be a non-empty mapping")
    root = parse_adt(bytes(data))
    _product, chosen = validate_required_structure(root)
    for key in sorted(properties):
        value = properties[key]
        if (
            not isinstance(key, str)
            or not key
            or "\0" in key
            or len(key.encode("utf-8")) >= KEY_SIZE
        ):
            raise AdtError(f"invalid /chosen property key: {key!r}")
        if not isinstance(value, str) or not value or "\0" in value:
            raise AdtError(f"invalid /chosen property value for {key!r}")
        _set_or_add_prop(chosen, key, _string_value(value))
    _clear_placeholder_flags(root)
    output = serialize_adt(root)
    parse_adt(output)
    return output


def set_chosen_binary_properties(
    data: bytes,
    properties: dict[str, bytes],
    *,
    max_value_size: int = 4096,
) -> bytes:
    """Deterministically set raw binary properties under /chosen.

    Unlike set_chosen_properties (NUL-terminated strings), values here are
    raw byte strings that may contain embedded NUL bytes (e.g. the 64-byte
    random-seed consumed by XNU PE_get_random_seed). Placeholder length bit 31
    is cleared on every property because XNU SecureDT reads the 32-bit length
    word verbatim.

    max_value_size defaults to 4096; callers may raise it explicitly for
    larger values such as the NVRAM proxy-data store (a single value remains
    bounded by the ADT size limits).
    """
    if not isinstance(data, (bytes, bytearray)):
        raise AdtError("ADT input must be bytes")
    if type(max_value_size) is not int or max_value_size < 1:
        raise AdtError("max_value_size must be a positive integer")
    if not isinstance(properties, dict) or not properties:
        raise AdtError("/chosen binary properties must be a non-empty mapping")
    root = parse_adt(bytes(data))
    _product, chosen = validate_required_structure(root)
    for key in properties:
        if (
            not isinstance(key, str)
            or not key
            or "\0" in key
            or len(key.encode("utf-8")) >= KEY_SIZE
        ):
            raise AdtError(f"invalid /chosen binary property key: {key!r}")
    for key in sorted(properties):
        value = properties[key]
        if (
            not isinstance(value, (bytes, bytearray))
            or len(value) < 1
            or len(value) > max_value_size
        ):
            raise AdtError(f"invalid /chosen binary property value for {key!r}")
        _set_or_add_prop(chosen, key, bytes(value))
    _clear_placeholder_flags(root)
    output = serialize_adt(root)
    reparsed = parse_adt(output)
    _r_product, reparsed_chosen = validate_required_structure(reparsed)
    for key, value in properties.items():
        prop = reparsed_chosen.get(key)
        if prop is None or prop.value != bytes(value):
            raise AdtError(f"/chosen binary property {key!r} round-trip mismatch")
    return output


def _validate_runtime_mac(value: bytes, label: str) -> bytes:
    if not isinstance(value, (bytes, bytearray)) or len(value) != 6:
        raise AdtError(f"{label} must be exactly 6 bytes")
    raw = bytes(value)
    if raw == b"\0" * 6 or (raw[0] & 1) != 0:
        raise AdtError(f"{label} must be a non-zero unicast MAC")
    return raw


def _parse_mac_text(text: object, label: str) -> bytes:
    if not isinstance(text, str):
        raise AdtError(f"{label} must be a MAC text string")
    cleaned = text.strip().replace(":", "").replace("-", "")
    if len(cleaned) != 12:
        raise AdtError(f"{label} must contain 6 hex bytes")
    try:
        raw = bytes.fromhex(cleaned)
    except ValueError as exc:
        raise AdtError(f"{label} must contain 6 hex bytes") from exc
    return _validate_runtime_mac(raw, label)


def load_usb_macs_from_device_lock(lock_path: Path) -> tuple[bytes, bytes]:
    """Read runtime USB local/peer MACs from a gitignored device lock.

    The lock is read at runtime by the host tool; values are returned to the
    caller and never printed or copied into the repository. Accepted keys are
    [private_note].usb_mac (falling back to wifi_mac) and
    [private_note].usb_peer_mac.
    """
    lock_path = Path(lock_path)
    if not lock_path.is_file():
        raise AdtError(f"private device lock not found: {lock_path}")
    try:
        lock = tomllib.loads(lock_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise AdtError(f"invalid device lock TOML {lock_path}: {exc}") from exc
    note = lock.get("private_note")
    if not isinstance(note, dict):
        raise AdtError("device lock missing [private_note] table")
    if "usb_mac" in note:
        local = _parse_mac_text(note.get("usb_mac"), "private_note.usb_mac")
    elif "wifi_mac" in note:
        local = _parse_mac_text(note.get("wifi_mac"), "private_note.wifi_mac")
    else:
        raise AdtError("device lock missing [private_note].usb_mac/wifi_mac")
    if "usb_peer_mac" not in note:
        raise AdtError("device lock missing [private_note].usb_peer_mac")
    peer = _parse_mac_text(note.get("usb_peer_mac"), "private_note.usb_peer_mac")
    if local == peer:
        raise AdtError("device lock USB local and peer MACs must differ")
    return local, peer


def validate_required_structure(root: Node) -> tuple[Node, Node]:
    if root.name != "device-tree":
        raise AdtError(f"root node name is {root.name!r}, expected 'device-tree'")
    root.require("model", "/")
    root.require("target-type", "/")
    root.require("target-sub-type", "/")
    root.require("compatible", "/")
    product = root.require_child("product", "/")
    product.require("product-name", "/product")
    chosen = root.require_child("chosen", "/")
    chosen.require("crypto-hash-method", "/chosen")
    return product, chosen


def generate_adt(
    root: Node,
    board_data: dict,
    *,
    usb_mac: bytes | None = None,
    usb_peer_mac: bytes | None = None,
) -> tuple[bytes, dict[str, object]]:
    """Apply board identity fields to a parsed template and serialize it."""
    identity = _identity_from_board(board_data)
    product, chosen = validate_required_structure(root)
    updated: list[str] = []
    if usb_mac is not None:
        usb_mac = _validate_runtime_mac(usb_mac, "usb_mac")
    if usb_peer_mac is not None:
        usb_peer_mac = _validate_runtime_mac(usb_peer_mac, "usb_peer_mac")

    if _set_prop(root, "/", "model", _string_value(str(identity["model"]))):
        updated.append("/model")
    if _set_prop(root, "/", "target-type", _string_value(str(identity["target_type"]))):
        updated.append("/target-type")
    if _set_prop(root, "/", "target-sub-type", _string_value(str(identity["target_sub_type"]))):
        updated.append("/target-sub-type")
    compatible = b"\0".join(s.encode("utf-8") for s in identity["compatible"]) + b"\0"
    if _set_prop(root, "/", "compatible", compatible):
        updated.append("/compatible")
    if _set_prop(
        product,
        "/product",
        "product-name",
        _string_value(str(identity["product_name"])),
    ):
        updated.append("/product/product-name")
    if _set_prop(
        chosen,
        "/chosen",
        "crypto-hash-method",
        _string_value(str(identity["crypto_hash_method"])),
    ):
        updated.append("/chosen/crypto-hash-method")
    if usb_mac is not None and _set_or_add_prop(
        chosen, "raphael-usb-mac", usb_mac
    ):
        updated.append("/chosen/raphael-usb-mac")
    if usb_peer_mac is not None and _set_or_add_prop(
        chosen, "raphael-usb-peer-mac", usb_peer_mac
    ):
        updated.append("/chosen/raphael-usb-peer-mac")
    cpu_facts = _apply_cpu_facts(root, board_data)
    if cpu_facts is not None:
        updated.append("/cpus/*/timebase-frequency")
        updated.append("/cpus/*/reg")
        updated.append("/cpus/*/state")
        updated.extend(f"/cpus/{name}" for name in cpu_facts["added_cpu_nodes"])

    output = serialize_adt(root)
    # Self-check serialized bytes parse back identically.
    reparsed = parse_adt(output)
    counts = tree_counts(reparsed)
    manifest = {
        "schema_version": 1,
        "output_size": len(output),
        "nodes": counts.nodes,
        "properties": counts.properties,
        "max_depth": counts.max_depth,
        "identity": identity,
        "updated_properties": updated,
        "required_fields_present": True,
        "usb_mac_injected": usb_mac is not None,
        "usb_peer_mac_injected": usb_peer_mac is not None,
    }
    if cpu_facts is not None:
        manifest["cpu_facts"] = cpu_facts
    return output, manifest


def validate_adt(data: bytes, board_data: dict | None = None) -> dict[str, object]:
    root = parse_adt(data)
    _product, chosen = validate_required_structure(root)
    counts = tree_counts(root)
    result: dict[str, object] = {
        "size": len(data),
        "nodes": counts.nodes,
        "properties": counts.properties,
        "max_depth": counts.max_depth,
        "sha256": hashlib.sha256(data).hexdigest(),
    }
    if board_data is None:
        return result
    identity = _identity_from_board(board_data)
    expected = {
        "/model": ("model", _string_value(str(identity["model"]))),
        "/target-type": ("target-type", _string_value(str(identity["target_type"]))),
        "/target-sub-type": (
            "target-sub-type",
            _string_value(str(identity["target_sub_type"])),
        ),
        "/compatible": (
            "compatible",
            b"\0".join(s.encode("utf-8") for s in identity["compatible"]) + b"\0",
        ),
    }
    for path, (key, want) in expected.items():
        prop = root.require(key, "/")
        if prop.value != want:
            raise AdtError(
                f"{path}: value mismatch (template/generated ADT disagrees with board.toml)"
            )
    product = root.require_child("product", "/")
    if product.require("product-name", "/product").value != _string_value(
        str(identity["product_name"])
    ):
        raise AdtError("/product/product-name: value mismatch with board.toml")
    if chosen.require("crypto-hash-method", "/chosen").value != _string_value(
        str(identity["crypto_hash_method"])
    ):
        raise AdtError("/chosen/crypto-hash-method: value mismatch with board.toml")
    _validate_cpu_facts(root, board_data)
    result["identity_matches_board"] = True
    if root.child("cpus") is not None:
        result["cpu_facts_valid"] = True
    return result


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def load_board(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise AdtError(f"invalid board TOML {path}: {exc}") from exc


def resolve_template_from_lock(root: Path) -> tuple[Path, str]:
    """Resolve board.toml [adt].template_lock_entry against firmware.lock.toml."""
    board_path = root / "boards" / "raphael" / "board.toml"
    board_data = load_board(board_path)
    adt = board_data.get("adt")
    if not isinstance(adt, dict):
        raise AdtError("board.toml: missing [adt] table")
    entry = adt.get("template_lock_entry")
    if not isinstance(entry, str) or not entry.strip():
        raise AdtError("board.toml: [adt].template_lock_entry is missing")
    lock_path = root / "boards" / "raphael" / "firmware.lock.toml"
    if not lock_path.is_file():
        raise AdtError(
            f"private input lock not found: {lock_path} (or pass --template explicitly)"
        )
    try:
        lock = tomllib.loads(lock_path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise AdtError(f"invalid firmware lock TOML {lock_path}: {exc}") from exc
    node: object = lock
    for part in entry.split("."):
        if not isinstance(node, dict) or part not in node:
            raise AdtError(f"firmware.lock.toml: missing lock entry {entry!r}")
        node = node[part]
    if not isinstance(node, dict):
        raise AdtError(f"firmware.lock.toml: invalid lock entry {entry!r}")
    rel = node.get("adt")
    digest = node.get("adt_sha256")
    if not isinstance(rel, str) or not rel:
        raise AdtError(f"firmware.lock.toml: {entry}.adt path missing")
    if not isinstance(digest, str) or len(digest) != 64:
        raise AdtError(f"firmware.lock.toml: {entry}.adt_sha256 missing/invalid")
    path = Path(rel)
    if not path.is_absolute():
        path = root / path
    if not path.is_file():
        raise AdtError(f"private ADT template missing: {path}")
    actual = sha256_file(path)
    if actual != digest.lower():
        raise AdtError("private ADT template sha256 mismatch against firmware.lock.toml")
    return path, actual


def manifest_bytes(manifest: dict) -> bytes:
    return (json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
