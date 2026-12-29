"""Host tests for runtime transaction engine install/verify/rollback (T-M2-03).

These tests catch:
  - install not writing/backing up per protocol, wrong metadata, missing
    applied.json or writing it before all targets verify;
  - any apply/backup failure that does not auto-rollback in reverse order
    (including leftover temp files, created directories, or corrupted state);
  - verify failing to detect sha256/mode/owner/symlink/firmware/plist/service
    policy/typed value drift;
  - rollback not restoring exact original bytes/metadata or not removing newly
    created targets/dirs/logs;
  - package tampering and malicious tar member acceptance;
  - shell/command injection or default device connection in CLI/transaction;
  - mutation of rollback/verify guards going undetected.
"""
from __future__ import annotations

import grp
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import plistlib
import pwd
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "runtime" / "build.py"
TRANSACTION = ROOT / "runtime" / "transaction.py"


def _load_module(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


build_mod = _load_module("raphael_tx_test_build", BUILD)
transaction = _load_module("raphael_tx_test_transaction", TRANSACTION)
TransactionError = transaction.TransactionError
TransportError = transaction.TransportError
Meta = transaction.Meta


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# In-memory transport with fault injection
# ---------------------------------------------------------------------------


@dataclass
class MemNode:
    kind: str
    data: bytes
    mode: int
    owner: str
    link_target: str | None = None


class MemoryTransport:
    def __init__(self) -> None:
        self.nodes: dict[str, MemNode] = {
            "/": MemNode("dir", b"", 0o755, "root:wheel")
        }
        self.fail_hook: Callable[[str, str], None] | None = None
        self.corrupt_write_for: str | None = None
        self.mutation_calls: list[tuple[str, str]] = []

    def _fail(self, action: str, path: str) -> None:
        if self.fail_hook is not None:
            self.fail_hook(action, path)

    def _record(self, action: str, path: str) -> None:
        self.mutation_calls.append((action, path))

    @staticmethod
    def _parent(path: str) -> str:
        idx = path.rfind("/")
        return "/" if idx <= 0 else path[:idx]

    def ensure_dir(self, path: str) -> list[str]:
        self._fail("mkdir", path)
        created: list[str] = []
        current = ""
        for part in [p for p in path.split("/") if p]:
            current += "/" + part
            node = self.nodes.get(current)
            if node is None:
                self._record("mkdir", current)
                self.nodes[current] = MemNode("dir", b"", 0o755, "root:wheel")
                created.append(current)
            elif node.kind != "dir":
                raise TransportError(f"path is not a directory: {current}")
        return created

    def set_dir(self, path: str, mode: int = 0o755, owner: str = "root:wheel") -> None:
        if path != "/":
            self.ensure_dir(self._parent(path))
        self.nodes[path] = MemNode("dir", b"", mode, owner)

    def set_file(
        self, path: str, data: bytes, mode: int = 0o644, owner: str = "root:wheel"
    ) -> None:
        self.ensure_dir(self._parent(path))
        self.nodes[path] = MemNode("file", data, mode, owner)

    def set_symlink(self, path: str, link_target: str, owner: str = "root:wheel") -> None:
        self.ensure_dir(self._parent(path))
        self.nodes[path] = MemNode("symlink", b"", 0o777, owner, link_target)

    def stat(self, path: str) -> Meta | None:
        node = self.nodes.get(path)
        if node is None:
            return None
        return Meta(
            kind=node.kind,
            mode=node.mode,
            owner=node.owner,
            size=len(node.data),
            link_target=node.link_target,
        )

    def read_bytes(self, path: str) -> bytes:
        node = self.nodes.get(path)
        if node is None:
            raise TransportError(f"file missing: {path}")
        if node.kind != "file":
            raise TransportError(f"not a regular file: {path}")
        return node.data

    def readlink(self, path: str) -> str:
        node = self.nodes.get(path)
        if node is None or node.kind != "symlink":
            raise TransportError(f"not a symlink: {path}")
        assert node.link_target is not None
        return node.link_target

    def write_file(
        self, path: str, data: bytes, mode: int, owner: str | None = None
    ) -> None:
        self._fail("write", path)
        self._record("write", path)
        parent = self.nodes.get(self._parent(path))
        if parent is None or parent.kind != "dir":
            raise TransportError(f"parent directory missing: {path}")
        if self.corrupt_write_for == path:
            data = data + b"CORRUPTED"
            self.corrupt_write_for = None
        existing = self.nodes.get(path)
        if existing is not None and existing.kind != "file":
            raise TransportError(f"cannot write over non-file: {path}")
        owner_value = owner if owner is not None else (
            existing.owner if existing is not None else "root:wheel"
        )
        self.nodes[path] = MemNode("file", bytes(data), mode & 0o777, owner_value)

    def symlink(self, link_target: str, path: str, owner: str | None = None) -> None:
        self._fail("symlink", path)
        self._record("symlink", path)
        parent = self.nodes.get(self._parent(path))
        if parent is None or parent.kind != "dir":
            raise TransportError(f"parent directory missing: {path}")
        if path in self.nodes:
            raise TransportError(f"path exists: {path}")
        self.nodes[path] = MemNode(
            "symlink", b"", 0o777, owner or "root:wheel", link_target
        )

    def remove(self, path: str) -> None:
        self._fail("remove", path)
        node = self.nodes.get(path)
        if node is None:
            raise TransportError(f"remove target missing: {path}")
        if node.kind == "dir":
            raise TransportError(f"refusing to remove directory: {path}")
        self._record("remove", path)
        del self.nodes[path]

    def rename(self, src: str, dst: str) -> None:
        self._fail("rename", dst)
        if src not in self.nodes:
            raise TransportError(f"rename source missing: {src}")
        if dst in self.nodes:
            raise TransportError(f"rename destination exists: {dst}")
        parent = self.nodes.get(self._parent(dst))
        if parent is None or parent.kind != "dir":
            raise TransportError(f"rename parent missing: {dst}")
        self._record("rename", f"{src}->{dst}")
        self.nodes[dst] = self.nodes.pop(src)

    def rmdir_if_empty(self, path: str) -> bool:
        self._fail("rmdir", path)
        node = self.nodes.get(path)
        if node is None or node.kind != "dir":
            return False
        prefix = path.rstrip("/") + "/"
        if any(other.startswith(prefix) for other in self.nodes):
            return False
        self._record("rmdir", path)
        del self.nodes[path]
        return True


# ---------------------------------------------------------------------------
# Fixture helpers
# ---------------------------------------------------------------------------

NEW_SCRIPT = b"#!/bin/sh\necho overlay-new\n"
OLD_SCRIPT = b"#!/bin/sh\necho overlay-old\n"
FW_BYTES = b"SYNTHETIC-FIRMWARE-BYTES"
OLD_LINK = "/etc/localtime"
NEW_LINK = "/var/db/timezone/zoneinfo/Asia/Shanghai"

LAUNCHD_INITIAL = {
    "com.apple.alpha": {"KeepAlive": True, "Disabled": False, "Hidden": False},
    "com.apple.beta": {"LimitLoadToSessionType": "System"},
    "com.apple.other": {"Value": 1},
}
DISABLED_INITIAL = {
    "com.apple.old": True,
    "com.apple.keep": True,
    "com.apple.delta": {"flag": "off", "other": 1},
}


def build_package(tmp: Path, *, fixture_root: Path | None = None) -> Path:
    root = fixture_root if fixture_root is not None else tmp / "src"
    if fixture_root is None:
        (root / "runtime" / "src").mkdir(parents=True)
        (root / "VERSION").write_text("0.1.0\n", encoding="utf-8")
        (root / "runtime" / "src" / "flag.sh").write_bytes(NEW_SCRIPT)
        (root / "boards" / "raphael").mkdir(parents=True)
        (root / "boards" / "raphael" / "firmware.toml").write_text(
            "schema_version = 1\n"
            "[groups.wifi]\n"
            'destination = "/usr/local/share/firmware/wifi"\n'
            'mode = "0644"\n'
            'owner = "root:wheel"\n',
            encoding="utf-8",
        )
        fw_dir = root / "inputs" / "synthetic"
        fw_dir.mkdir(parents=True)
        (fw_dir / "fw.bin").write_bytes(FW_BYTES)
        (root / "boards" / "raphael" / "firmware.lock.toml").write_text(
            "schema_version = 1\n"
            "[[file]]\n"
            'group = "wifi"\n'
            'path = "inputs/synthetic/fw.bin"\n'
            f"size = {len(FW_BYTES)}\n"
            f'sha256 = "{_sha256(FW_BYTES)}"\n',
            encoding="utf-8",
        )
        (root / "runtime" / "overlay.toml").write_text(
            'schema_version = 1\n'
            '[[entry]]\n'
            'id = "flag"\n'
            'kind = "file-replace"\n'
            'target = "/usr/local/libexec/raphael-flag"\n'
            'source = "runtime/src/flag.sh"\n'
            'owner = "root:wheel"\n'
            'mode = "0755"\n'
            '[[entry]]\n'
            'id = "firmware"\n'
            'kind = "firmware-stage"\n'
            'group = ["wifi"]\n'
            '[[entry]]\n'
            'id = "tz"\n'
            'kind = "symlink"\n'
            'target = "/private/var/db/timezone/localtime"\n'
            f'link_target = "{NEW_LINK}"\n'
            'owner = "root:wheel"\n'
            '[[entry]]\n'
            'id = "launchd"\n'
            'kind = "service-policy"\n'
            'target = "/System/Library/xpc/launchd.plist"\n'
            'owner = "root:wheel"\n'
            'mode = "0644"\n'
            '[[entry.services]]\n'
            'label = "com.apple.alpha"\n'
            'enabled = false\n'
            'visible = false\n'
            '[[entry.services]]\n'
            'label = "com.apple.beta"\n'
            'enabled = true\n'
            '[[entry]]\n'
            'id = "disabled"\n'
            'kind = "plist-edit"\n'
            'target = "/private/var/db/com.apple.xpc.launchd/disabled.plist"\n'
            'owner = "root:wheel"\n'
            'mode = "0600"\n'
            '[[entry.set]]\n'
            'path = ["com.apple.gamma"]\n'
            'value = true\n'
            '[[entry.set]]\n'
            'path = ["com.apple.delta", "flag"]\n'
            'value = "on"\n'
            '[[entry.delete]]\n'
            'path = ["com.apple.old"]\n',
            encoding="utf-8",
        )
    out = tmp / "package"
    build_mod.build(root, "0.1.0", out)
    return out


def initial_memory() -> MemoryTransport:
    t = MemoryTransport()
    t.set_dir("/System/Library/xpc")
    t.set_file(
        "/System/Library/xpc/launchd.plist",
        plistlib.dumps(LAUNCHD_INITIAL, fmt=plistlib.FMT_XML),
        mode=0o644,
    )
    t.set_dir("/private/var/db/com.apple.xpc.launchd")
    t.set_file(
        "/private/var/db/com.apple.xpc.launchd/disabled.plist",
        plistlib.dumps(DISABLED_INITIAL, fmt=plistlib.FMT_BINARY),
        mode=0o600,
    )
    t.set_dir("/private/var/db/timezone")
    t.set_symlink("/private/var/db/timezone/localtime", OLD_LINK)
    t.set_dir("/usr/local/libexec")
    t.set_file("/usr/local/libexec/raphael-flag", OLD_SCRIPT, mode=0o755)
    t.mutation_calls.clear()
    return t


TARGETS = (
    "/System/Library/xpc/launchd.plist",
    "/private/var/db/com.apple.xpc.launchd/disabled.plist",
    "/private/var/db/timezone/localtime",
    "/usr/local/libexec/raphael-flag",
    "/usr/local/share/firmware/wifi/fw.bin",
)

BACKUP_DIR = "/private/var/tmp/raphael-overlay-backup/0.1.0"


def snapshot_targets(
    transport: MemoryTransport, targets: tuple[str, ...] = TARGETS
) -> dict[str, tuple[str, bytes, int, str, str | None] | None]:
    result: dict[str, Any] = {}
    for path in targets:
        node = transport.nodes.get(path)
        if node is None:
            result[path] = None
        else:
            result[path] = (node.kind, node.data, node.mode, node.owner, node.link_target)
    return result


class RuntimeTransactionTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.package = build_package(self.root)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _install_fresh(self) -> tuple[MemoryTransport, dict[str, Any]]:
        transport = initial_memory()
        result = transaction.install_overlay(transport, self.package)
        return transport, result

    # -- happy path ------------------------------------------------------------

    def test_install_all_kinds_verify_and_backup_contents(self) -> None:
        transport = initial_memory()
        before = snapshot_targets(transport)
        result = transaction.install_overlay(transport, self.package)
        self.assertTrue(result["ok"])
        self.assertEqual(result["version"], "0.1.0")
        self.assertEqual(result["backup_dir"], BACKUP_DIR)
        self.assertEqual(
            result["overlay_manifest_sha256"],
            _sha256((self.package / "manifest.json").read_bytes()),
        )
        # file-replace
        script = transport.nodes["/usr/local/libexec/raphael-flag"]
        self.assertEqual(script.kind, "file")
        self.assertEqual(script.data, NEW_SCRIPT)
        self.assertEqual(script.mode, 0o755)
        self.assertEqual(script.owner, "root:wheel")
        # firmware-stage
        fw = transport.nodes["/usr/local/share/firmware/wifi/fw.bin"]
        self.assertEqual(fw.data, FW_BYTES)
        self.assertEqual(fw.mode, 0o644)
        self.assertEqual(fw.owner, "root:wheel")
        # symlink
        tz = transport.nodes["/private/var/db/timezone/localtime"]
        self.assertEqual(tz.kind, "symlink")
        self.assertEqual(tz.link_target, NEW_LINK)
        self.assertEqual(tz.owner, "root:wheel")
        # service-policy merges only Disabled/Hidden, preserving other keys
        launchd = plistlib.loads(
            transport.nodes["/System/Library/xpc/launchd.plist"].data
        )
        self.assertEqual(
            launchd["com.apple.alpha"],
            {"KeepAlive": True, "Disabled": True, "Hidden": True},
        )
        self.assertEqual(
            launchd["com.apple.beta"],
            {"LimitLoadToSessionType": "System", "Disabled": False, "Hidden": False},
        )
        self.assertEqual(launchd["com.apple.other"], {"Value": 1})
        self.assertEqual(transport.nodes["/System/Library/xpc/launchd.plist"].mode, 0o644)
        # plist-edit typed set/delete
        disabled = plistlib.loads(
            transport.nodes["/private/var/db/com.apple.xpc.launchd/disabled.plist"].data
        )
        self.assertEqual(
            disabled,
            {
                "com.apple.keep": True,
                "com.apple.gamma": True,
                "com.apple.delta": {"flag": "on", "other": 1},
            },
        )
        self.assertNotIn("com.apple.old", disabled)
        self.assertEqual(
            transport.nodes["/private/var/db/com.apple.xpc.launchd/disabled.plist"].mode,
            0o600,
        )
        # backup dir contents and applied.json written last
        backup_json = json.loads(transport.read_bytes(BACKUP_DIR + "/backup.json"))
        self.assertEqual(backup_json["version"], "0.1.0")
        self.assertEqual(len(backup_json["entries"]), 5)
        existed = {r["target"]: r["existed"] for r in backup_json["entries"]}
        self.assertFalse(existed["/usr/local/share/firmware/wifi/fw.bin"])
        self.assertTrue(existed["/usr/local/libexec/raphael-flag"])
        blob_rec = next(
            r for r in backup_json["entries"] if r["target"] == "/usr/local/libexec/raphael-flag"
        )
        blob = transport.read_bytes(BACKUP_DIR + "/" + blob_rec["backup_path"])
        self.assertEqual(blob, before["/usr/local/libexec/raphael-flag"][1])
        applied = json.loads(transport.read_bytes(BACKUP_DIR + "/applied.json"))
        self.assertEqual(applied["version"], "0.1.0")
        self.assertEqual(len(applied["entries"]), 5)
        targets = [e["target"] for e in applied["entries"]]
        self.assertEqual(targets, sorted(TARGETS))
        self.assertTrue((BACKUP_DIR + "/install.log") in transport.nodes)
        # verify ok
        verify = transaction.verify_overlay(transport, self.package)
        self.assertEqual(set(verify), {"checked", "errors", "ok"})
        self.assertTrue(verify["ok"], msg=verify["errors"])
        self.assertGreater(verify["checked"], 10)
        self.assertEqual(verify["errors"], [])

    def test_install_from_tar_matches_directory_install(self) -> None:
        transport_dir, result_dir = self._install_fresh()
        tar_transport = initial_memory()
        result_tar = transaction.install_overlay(tar_transport, self.package / "runtime.tar")
        self.assertTrue(result_tar["ok"])
        self.assertEqual(snapshot_targets(tar_transport), snapshot_targets(transport_dir))
        self.assertTrue(transaction.verify_overlay(tar_transport, self.package / "runtime.tar")["ok"])

    def test_empty_overlay_install_verify_rollback(self) -> None:
        empty_root = self.root / "empty-src"
        (empty_root / "runtime").mkdir(parents=True)
        (empty_root / "VERSION").write_text("0.2.0\n", encoding="utf-8")
        (empty_root / "runtime" / "overlay.toml").write_text(
            "schema_version = 1\n", encoding="utf-8"
        )
        empty_pkg = self.root / "empty-pkg"
        build_mod.build(empty_root, "0.2.0", empty_pkg)
        transport = MemoryTransport()
        result = transaction.install_overlay(transport, empty_pkg)
        self.assertTrue(result["ok"])
        self.assertEqual(result["applied"], [])
        verify = transaction.verify_overlay(transport, empty_pkg)
        self.assertEqual(verify, {"checked": 0, "errors": [], "ok": True})
        backup_dir = "/private/var/tmp/raphael-overlay-backup/0.2.0"
        self.assertIn(backup_dir + "/applied.json", transport.nodes)
        rollback = transaction.rollback_overlay(transport, "0.2.0")
        self.assertTrue(rollback["ok"], msg=rollback["errors"])
        self.assertNotIn(backup_dir + "/applied.json", transport.nodes)
        self.assertIn(backup_dir + "/rolled_back.json", transport.nodes)

    # -- verify tamper detection ----------------------------------------------

    def test_verify_detects_each_tamper(self) -> None:
        def tamper_script_sha(t: MemoryTransport) -> None:
            t.nodes["/usr/local/libexec/raphael-flag"].data += b"x"

        def tamper_script_mode(t: MemoryTransport) -> None:
            t.nodes["/usr/local/libexec/raphael-flag"].mode = 0o644

        def tamper_script_owner(t: MemoryTransport) -> None:
            t.nodes["/usr/local/libexec/raphael-flag"].owner = "root:admin"

        def tamper_symlink_target(t: MemoryTransport) -> None:
            t.nodes["/private/var/db/timezone/localtime"].link_target = "/etc/passwd"

        def tamper_symlink_owner(t: MemoryTransport) -> None:
            t.nodes["/private/var/db/timezone/localtime"].owner = "root:admin"

        def tamper_fw_sha(t: MemoryTransport) -> None:
            t.nodes["/usr/local/share/firmware/wifi/fw.bin"].data += b"!"

        def tamper_fw_mode(t: MemoryTransport) -> None:
            t.nodes["/usr/local/share/firmware/wifi/fw.bin"].mode = 0o600

        def tamper_fw_owner(t: MemoryTransport) -> None:
            t.nodes["/usr/local/share/firmware/wifi/fw.bin"].owner = "root:admin"

        def tamper_policy_disabled(t: MemoryTransport) -> None:
            path = "/System/Library/xpc/launchd.plist"
            doc = plistlib.loads(t.nodes[path].data)
            doc["com.apple.alpha"]["Disabled"] = False
            t.nodes[path].data = plistlib.dumps(doc, fmt=plistlib.FMT_BINARY)

        def tamper_policy_hidden(t: MemoryTransport) -> None:
            path = "/System/Library/xpc/launchd.plist"
            doc = plistlib.loads(t.nodes[path].data)
            doc["com.apple.beta"]["Hidden"] = True
            t.nodes[path].data = plistlib.dumps(doc, fmt=plistlib.FMT_BINARY)

        def tamper_policy_missing_label(t: MemoryTransport) -> None:
            path = "/System/Library/xpc/launchd.plist"
            doc = plistlib.loads(t.nodes[path].data)
            doc["com.apple.beta"] = True
            t.nodes[path].data = plistlib.dumps(doc, fmt=plistlib.FMT_BINARY)

        def tamper_policy_mode(t: MemoryTransport) -> None:
            t.nodes["/System/Library/xpc/launchd.plist"].mode = 0o600

        def tamper_plist_set_type(t: MemoryTransport) -> None:
            path = "/private/var/db/com.apple.xpc.launchd/disabled.plist"
            doc = plistlib.loads(t.nodes[path].data)
            doc["com.apple.gamma"] = 1  # int, not bool
            t.nodes[path].data = plistlib.dumps(doc, fmt=plistlib.FMT_BINARY)

        def tamper_plist_delete(t: MemoryTransport) -> None:
            path = "/private/var/db/com.apple.xpc.launchd/disabled.plist"
            doc = plistlib.loads(t.nodes[path].data)
            doc["com.apple.old"] = True
            t.nodes[path].data = plistlib.dumps(doc, fmt=plistlib.FMT_BINARY)

        def tamper_plist_nested(t: MemoryTransport) -> None:
            path = "/private/var/db/com.apple.xpc.launchd/disabled.plist"
            doc = plistlib.loads(t.nodes[path].data)
            doc["com.apple.delta"]["flag"] = "off"
            t.nodes[path].data = plistlib.dumps(doc, fmt=plistlib.FMT_BINARY)

        def tamper_plist_mode(t: MemoryTransport) -> None:
            t.nodes["/private/var/db/com.apple.xpc.launchd/disabled.plist"].mode = 0o644

        cases = [
            ("script-sha", tamper_script_sha, "sha256 mismatch"),
            ("script-mode", tamper_script_mode, "mode mismatch"),
            ("script-owner", tamper_script_owner, "owner mismatch"),
            ("symlink-target", tamper_symlink_target, "link_target mismatch"),
            ("symlink-owner", tamper_symlink_owner, "owner mismatch"),
            ("fw-sha", tamper_fw_sha, "sha256 mismatch"),
            ("fw-mode", tamper_fw_mode, "mode mismatch"),
            ("fw-owner", tamper_fw_owner, "owner mismatch"),
            ("policy-disabled", tamper_policy_disabled, "Disabled mismatch"),
            ("policy-hidden", tamper_policy_hidden, "Hidden mismatch"),
            ("policy-label", tamper_policy_missing_label, "not a dictionary"),
            ("policy-mode", tamper_policy_mode, "mode mismatch"),
            ("plist-type", tamper_plist_set_type, "set key com.apple.gamma mismatch"),
            ("plist-delete", tamper_plist_delete, "delete key com.apple.old still present"),
            ("plist-nested", tamper_plist_nested, "set key com.apple.delta.flag mismatch"),
            ("plist-mode", tamper_plist_mode, "mode mismatch"),
        ]
        for name, tamper, needle in cases:
            with self.subTest(name=name):
                transport, _ = self._install_fresh()
                tamper(transport)
                result = transaction.verify_overlay(transport, self.package)
                self.assertFalse(result["ok"], msg=name)
                self.assertTrue(
                    any(needle in err for err in result["errors"]),
                    msg=f"{name}: expected {needle!r} in {result['errors']}",
                )

        # Missing target and invalid plist are reported without crashing.
        transport, _ = self._install_fresh()
        del transport.nodes["/usr/local/libexec/raphael-flag"]
        result = transaction.verify_overlay(transport, self.package)
        self.assertFalse(result["ok"])
        self.assertTrue(any("target missing" in e for e in result["errors"]))
        transport, _ = self._install_fresh()
        transport.nodes["/System/Library/xpc/launchd.plist"].data = b"not a plist"
        result = transaction.verify_overlay(transport, self.package)
        self.assertFalse(result["ok"])
        self.assertTrue(any("invalid plist" in e for e in result["errors"]))

    # -- rollback --------------------------------------------------------------

    def test_rollback_restores_originals_and_keeps_logs(self) -> None:
        transport = initial_memory()
        initial = snapshot_targets(transport)
        initial_nodes = {k: v for k, v in transport.nodes.items()}
        transaction.install_overlay(transport, self.package)
        self.assertNotEqual(snapshot_targets(transport), initial)
        result = transaction.rollback_overlay(transport, "0.1.0")
        self.assertTrue(result["ok"], msg=result["errors"])
        self.assertEqual(result["errors"], [])
        self.assertIn("/usr/local/libexec/raphael-flag", result["restored"])
        self.assertIn("/usr/local/share/firmware/wifi/fw.bin", result["removed"])
        self.assertIn("/usr/local/share/firmware/wifi", result["removed_dirs"])
        self.assertEqual(snapshot_targets(transport), initial)
        # Original nodes restored byte-for-byte; only /usr/local existed before.
        for path in (
            "/System/Library/xpc/launchd.plist",
            "/private/var/db/com.apple.xpc.launchd/disabled.plist",
            "/private/var/db/timezone/localtime",
            "/usr/local/libexec/raphael-flag",
        ):
            self.assertEqual(transport.nodes[path], initial_nodes[path])
        self.assertNotIn("/usr/local/share", transport.nodes)
        self.assertNotIn(BACKUP_DIR + "/applied.json", transport.nodes)
        self.assertIn(BACKUP_DIR + "/backup.json", transport.nodes)
        self.assertIn(BACKUP_DIR + "/rolled_back.json", transport.nodes)
        self.assertIn(BACKUP_DIR + "/rollback.log", transport.nodes)
        self.assertIn(BACKUP_DIR + "/install.log", transport.nodes)
        self.assertTrue(
            any(p.startswith(BACKUP_DIR + "/files/") for p in transport.nodes)
        )
        rolled = json.loads(transport.read_bytes(BACKUP_DIR + "/rolled_back.json"))
        self.assertEqual(rolled["version"], "0.1.0")
        self.assertEqual(rolled["restored"], result["restored"])
        self.assertFalse(transaction.verify_overlay(transport, self.package)["ok"])
        # Missing version / bad version fails cleanly.
        missing = transaction.rollback_overlay(transport, "9.9.9")
        self.assertFalse(missing["ok"])
        self.assertTrue(any("no backup manifest" in e for e in missing["errors"]))
        bad = transaction.rollback_overlay(transport, "../bad")
        self.assertFalse(bad["ok"])
        self.assertTrue(any("invalid version" in e for e in bad["errors"]))

    # -- preflight -------------------------------------------------------------

    def test_preflight_failures_are_read_only(self) -> None:
        def missing_service_label(t: MemoryTransport) -> None:
            path = "/System/Library/xpc/launchd.plist"
            doc = plistlib.loads(t.nodes[path].data)
            del doc["com.apple.alpha"]
            t.nodes[path].data = plistlib.dumps(doc, fmt=plistlib.FMT_XML)

        def missing_delete_key(t: MemoryTransport) -> None:
            path = "/private/var/db/com.apple.xpc.launchd/disabled.plist"
            doc = plistlib.loads(t.nodes[path].data)
            del doc["com.apple.old"]
            t.nodes[path].data = plistlib.dumps(doc, fmt=plistlib.FMT_BINARY)

        def missing_plist_target(t: MemoryTransport) -> None:
            del t.nodes["/System/Library/xpc/launchd.plist"]

        def invalid_plist(t: MemoryTransport) -> None:
            t.nodes["/System/Library/xpc/launchd.plist"].data = b"garbage"

        def target_is_dir(t: MemoryTransport) -> None:
            del t.nodes["/usr/local/libexec/raphael-flag"]
            t.nodes["/usr/local/libexec/raphael-flag"] = MemNode(
                "dir", b"", 0o755, "root:wheel"
            )

        def parent_is_file(t: MemoryTransport) -> None:
            t.nodes["/usr/local"] = MemNode("file", b"x", 0o644, "root:wheel")

        def backup_exists(t: MemoryTransport) -> None:
            t.set_dir(BACKUP_DIR)

        cases = [
            ("missing-service-label", missing_service_label, "not present as dictionary"),
            ("missing-delete-key", missing_delete_key, "delete path not found"),
            ("missing-plist-target", missing_plist_target, "must already exist"),
            ("invalid-plist", invalid_plist, "not a valid plist"),
            ("target-is-dir", target_is_dir, "unsupported type"),
            ("parent-is-file", parent_is_file, "parent path is not a directory"),
            ("backup-exists", backup_exists, "backup directory already exists"),
        ]
        for name, mutate, needle in cases:
            with self.subTest(name=name):
                transport = initial_memory()
                if name == "backup-exists":
                    # Start from a fresh tree but keep the pre-existing backup dir.
                    pass
                if mutate is not None:
                    mutate(transport)
                transport.mutation_calls.clear()
                snapshot = snapshot_targets(transport)
                with self.assertRaises(TransactionError) as ctx:
                    transaction.install_overlay(transport, self.package)
                self.assertIn(needle, str(ctx.exception))
                self.assertEqual(
                    transport.mutation_calls,
                    [],
                    msg=f"{name}: preflight failure must not mutate anything",
                )
                self.assertEqual(snapshot_targets(transport), snapshot)

    def test_reinstall_same_version_rejected_preflight(self) -> None:
        transport, _ = self._install_fresh()
        snapshot = snapshot_targets(transport)
        applied = transport.read_bytes(BACKUP_DIR + "/applied.json")
        mutations_before = list(transport.mutation_calls)
        with self.assertRaises(TransactionError) as ctx:
            transaction.install_overlay(transport, self.package)
        self.assertIn("backup directory already exists", str(ctx.exception))
        self.assertEqual(snapshot_targets(transport), snapshot)
        self.assertEqual(transport.read_bytes(BACKUP_DIR + "/applied.json"), applied)
        self.assertEqual(transport.mutation_calls, mutations_before)

    # -- failure + auto rollback ----------------------------------------------

    def _assert_failed_install_restores(
        self, fail_hook=None, corrupt_write=None, needle: str | None = None
    ) -> TransactionError:
        transport = initial_memory()
        initial = snapshot_targets(transport)
        if fail_hook is not None:
            transport.fail_hook = fail_hook
        if corrupt_write is not None:
            transport.corrupt_write_for = corrupt_write
        with self.assertRaises(TransactionError) as ctx:
            transaction.install_overlay(transport, self.package)
        exc = ctx.exception
        if needle is not None:
            self.assertIn(needle, str(exc))
        self.assertTrue(exc.rolled_back, msg=str(exc))
        self.assertIn("rolled back", str(exc))
        # Targets and created dirs restored; temp leftovers removed.
        self.assertEqual(snapshot_targets(transport), initial)
        for target in TARGETS:
            self.assertNotIn(target + ".raphael-overlay-tmp", transport.nodes)
        self.assertNotIn("/usr/local/share", transport.nodes)
        self.assertNotIn(BACKUP_DIR + "/applied.json", transport.nodes)
        self.assertNotIn(BACKUP_DIR + "/applied.json.raphael-overlay-tmp", transport.nodes)
        self.assertIn(BACKUP_DIR + "/install.log", transport.nodes)
        self.assertIn(BACKUP_DIR + "/rollback.log", transport.nodes)
        log = transport.read_bytes(BACKUP_DIR + "/rollback.log").decode("utf-8")
        self.assertIn("rollback complete", log)
        return exc

    def test_backup_failure_leaves_targets_untouched(self) -> None:
        transport = initial_memory()
        initial = snapshot_targets(transport)
        transport.fail_hook = (
            lambda action, path: (_ for _ in ()).throw(RuntimeError("disk full"))
            if action == "write" and "/files/" in path
            else None
        )
        with self.assertRaises(TransactionError) as ctx:
            transaction.install_overlay(transport, self.package)
        self.assertIn("backup failed", str(ctx.exception))
        self.assertIn("disk full", str(ctx.exception))
        self.assertEqual(snapshot_targets(transport), initial)
        self.assertNotIn(BACKUP_DIR + "/applied.json", transport.nodes)
        self.assertNotIn(BACKUP_DIR + "/backup.json", transport.nodes)

        # Fail while writing backup.json after blobs were written.
        transport = initial_memory()
        initial = snapshot_targets(transport)
        transport.fail_hook = (
            lambda action, path: (_ for _ in ()).throw(RuntimeError("no space"))
            if action == "write" and "backup.json" in path
            else None
        )
        with self.assertRaises(TransactionError) as ctx:
            transaction.install_overlay(transport, self.package)
        self.assertIn("backup failed", str(ctx.exception))
        self.assertEqual(snapshot_targets(transport), initial)
        self.assertNotIn(BACKUP_DIR + "/applied.json", transport.nodes)

    def test_apply_failure_stage_auto_rollback(self) -> None:
        def fail_once(action_name: str, matcher, message: str):
            state = {"failed": False}

            def hook(action: str, path: str) -> None:
                if not state["failed"] and action == action_name and matcher(path):
                    state["failed"] = True
                    raise RuntimeError(message)

            return hook

        checks = [
            (
                fail_once(
                    "write",
                    lambda p: p == "/usr/local/libexec/raphael-flag.raphael-overlay-tmp",
                    "temp write failed",
                ),
                "temp write failed",
            ),
            (
                fail_once(
                    "remove", lambda p: p == "/System/Library/xpc/launchd.plist", "rm failed"
                ),
                "rm failed",
            ),
            (
                fail_once(
                    "rename",
                    lambda p: p == "/private/var/db/com.apple.xpc.launchd/disabled.plist",
                    "rename failed",
                ),
                "rename failed",
            ),
            (
                fail_once(
                    "symlink",
                    lambda p: p == "/private/var/db/timezone/localtime.raphael-overlay-tmp",
                    "symlink failed",
                ),
                "symlink failed",
            ),
            (
                fail_once("mkdir", lambda p: p.endswith("/firmware/wifi"), "mkdir failed"),
                "mkdir failed",
            ),
            (
                fail_once(
                    "write",
                    lambda p: p.endswith("/applied.json.raphael-overlay-tmp"),
                    "applied write failed",
                ),
                "applied write failed",
            ),
        ]
        for hook, needle in checks:
            with self.subTest(needle=needle):
                self._assert_failed_install_restores(hook, needle=needle)
        self._assert_failed_install_restores(
            corrupt_write="/usr/local/libexec/raphael-flag.raphael-overlay-tmp",
            needle="temp readback mismatch",
        )
        self._assert_failed_install_restores(
            corrupt_write="/System/Library/xpc/launchd.plist.raphael-overlay-tmp",
            needle="temp readback mismatch",
        )

    # -- package/tar tampering -------------------------------------------------

    def test_package_tampering_and_expected_version(self) -> None:
        def fresh_copy(name: str) -> Path:
            dest = self.root / name
            shutil.copytree(self.package, dest)
            return dest

        def assert_rejected(pkg: Path, needle: str) -> None:
            transport = initial_memory()
            snapshot = snapshot_targets(transport)
            with self.assertRaises(TransactionError) as ctx:
                transaction.install_overlay(transport, pkg)
            self.assertIn(needle, str(ctx.exception))
            self.assertEqual(transport.mutation_calls, [])
            self.assertEqual(snapshot_targets(transport), snapshot)
            self.assertNotIn(BACKUP_DIR, transport.nodes)

        # Expected version mismatch before preflight.
        transport = initial_memory()
        with self.assertRaises(TransactionError) as ctx:
            transaction.install_overlay(transport, self.package, expected_version="9.9.9")
        self.assertIn("does not match expected", str(ctx.exception))
        self.assertEqual(transport.mutation_calls, [])

        pkg = fresh_copy("tamper-payload")
        payload_file = pkg / "payload" / "usr/local/libexec/raphael-flag"
        payload_file.write_bytes(payload_file.read_bytes() + b"X")
        assert_rejected(pkg, "payload size mismatch")

        pkg = fresh_copy("tamper-missing")
        (pkg / "payload" / "usr/local/libexec/raphael-flag").unlink()
        assert_rejected(pkg, "missing payload file")

        pkg = fresh_copy("tamper-manifest-hash")
        manifest_path = pkg / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for entry in manifest["entries"]:
            if entry["kind"] == "file-replace":
                entry["sha256"] = "0" * 64
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        assert_rejected(pkg, "payload sha256 mismatch")

        pkg = fresh_copy("tamper-backup-target")
        manifest_path = pkg / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for entry in manifest["entries"]:
            if entry["kind"] == "file-replace":
                entry["target"] = "/private/var/tmp/raphael-overlay-backup/0.1.0/x"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        assert_rejected(pkg, "backup directory")

        pkg = fresh_copy("tamper-dup-target")
        manifest_path = pkg / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        dup = json.loads(json.dumps(manifest["entries"][0]))
        dup["id"] = "dup"
        manifest["entries"].append(dup)
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        assert_rejected(pkg, "duplicate target")

        pkg = fresh_copy("tamper-unknown-kind")
        manifest_path = pkg / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["entries"][0]["kind"] = "bogus"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        assert_rejected(pkg, "unknown kind")

        pkg = fresh_copy("tamper-policy-fragment")
        manifest_path = pkg / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        sp_entry = next(e for e in manifest["entries"] if e["kind"] == "service-policy")
        gen_path = pkg / sp_entry["generated"]["payload_path"]
        fake_fragment = plistlib.dumps(
            {"com.apple.alpha": {"Disabled": False, "Hidden": False}},
            fmt=plistlib.FMT_BINARY,
            sort_keys=True,
        )
        gen_path.write_bytes(fake_fragment)
        sp_entry["generated"]["sha256"] = _sha256(fake_fragment)
        sp_entry["generated"]["size"] = len(fake_fragment)
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        assert_rejected(pkg, "does not match services")

        pkg = fresh_copy("tamper-unsafe-payload-path")
        manifest_path = pkg / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        for entry in manifest["entries"]:
            if entry["kind"] == "file-replace":
                entry["payload_path"] = "payload/../../escape"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        assert_rejected(pkg, "payload_path")

        # Malicious tar members: traversal / symlink / hardlink / missing payload.
        def write_tar(dest: Path, members: list[tuple[tarfile.TarInfo, bytes | None]]) -> None:
            import io

            with tarfile.open(dest, "w") as tar:
                for info, data in members:
                    if data is not None:
                        info.size = len(data)
                        tar.addfile(info, io.BytesIO(data))
                    else:
                        tar.addfile(info)

        manifest_bytes = (self.package / "manifest.json").read_bytes()
        evil = self.root / "evil.tar"
        info = tarfile.TarInfo("../evil")
        info.size = 1
        write_tar(evil, [(info, b"x"), (tarfile.TarInfo("manifest.json"), manifest_bytes)])
        assert_rejected(evil, "unsafe tar member")

        symlink_tar = self.root / "symlink.tar"
        link = tarfile.TarInfo("payload/link")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        write_tar(
            symlink_tar,
            [(link, None), (tarfile.TarInfo("manifest.json"), manifest_bytes)],
        )
        assert_rejected(symlink_tar, "regular file")

        missing_tar = self.root / "missing.tar"
        write_tar(
            missing_tar,
            [(tarfile.TarInfo("manifest.json"), manifest_bytes)],
        )
        assert_rejected(missing_tar, "missing payload member")

    # -- CLI + LocalTransport + injection safety -------------------------------

    def test_local_transport_cli_and_command_safety(self) -> None:
        owner = (
            f"{pwd.getpwuid(os.geteuid()).pw_name}:"
            f"{grp.getgrgid(os.getegid()).gr_name}"
        )
        fixture_root = self.root / "cli-src"
        (fixture_root / "runtime" / "src").mkdir(parents=True)
        (fixture_root / "VERSION").write_text("0.1.0\n", encoding="utf-8")
        injected_target = "/usr/local/libexec/raphael;touch pwned2"
        (fixture_root / "runtime" / "src" / "flag.sh").write_bytes(NEW_SCRIPT)
        (fixture_root / "runtime" / "overlay.toml").write_text(
            'schema_version = 1\n'
            '[[entry]]\n'
            'id = "flag"\n'
            'kind = "file-replace"\n'
            f'target = "{injected_target}"\n'
            'source = "runtime/src/flag.sh"\n'
            f'owner = "{owner}"\n'
            'mode = "0755"\n'
            '[[entry]]\n'
            'id = "tz"\n'
            'kind = "symlink"\n'
            'target = "/private/var/db/timezone/localtime"\n'
            f'link_target = "{NEW_LINK}"\n'
            f'owner = "{owner}"\n'
            '[[entry]]\n'
            'id = "launchd"\n'
            'kind = "service-policy"\n'
            'target = "/System/Library/xpc/launchd.plist"\n'
            f'owner = "{owner}"\n'
            'mode = "0644"\n'
            '[[entry.services]]\n'
            'label = "com.apple.alpha"\n'
            'enabled = false\n'
            'visible = false\n'
            '[[entry]]\n'
            'id = "disabled"\n'
            'kind = "plist-edit"\n'
            'target = "/private/var/db/com.apple.xpc.launchd/disabled.plist"\n'
            f'owner = "{owner}"\n'
            'mode = "0600"\n'
            '[[entry.set]]\n'
            'path = ["com.apple.gamma"]\n'
            'value = true\n'
            '[[entry.delete]]\n'
            'path = ["com.apple.old"]\n',
            encoding="utf-8",
        )
        pkg = self.root / "cli-pkg"
        cp = subprocess.run(
            [
                sys.executable,
                str(BUILD),
                "build",
                "--root",
                str(fixture_root),
                "--version",
                "0.1.0",
                "--output",
                str(pkg),
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)

        root = self.root / "device-root"
        (root / "System" / "Library" / "xpc").mkdir(parents=True)
        (root / "System" / "Library" / "xpc" / "launchd.plist").write_bytes(
            plistlib.dumps(LAUNCHD_INITIAL, fmt=plistlib.FMT_XML)
        )
        (root / "private" / "var" / "db" / "com.apple.xpc.launchd").mkdir(parents=True)
        (root / "private" / "var" / "db" / "com.apple.xpc.launchd" / "disabled.plist").write_bytes(
            plistlib.dumps(DISABLED_INITIAL, fmt=plistlib.FMT_BINARY)
        )
        (root / "private" / "var" / "db" / "timezone").mkdir(parents=True)
        os.symlink(OLD_LINK, root / "private" / "var" / "db" / "timezone" / "localtime")
        original_launchd = (root / "System" / "Library" / "xpc" / "launchd.plist").read_bytes()
        original_disabled = (
            root / "private" / "var" / "db" / "com.apple.xpc.launchd" / "disabled.plist"
        ).read_bytes()

        def run_cli(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
            return subprocess.run(
                [sys.executable, str(BUILD), *args],
                capture_output=True,
                text=True,
                cwd=str(cwd) if cwd else None,
            )

        # No transport: must fail without connecting or writing anything.
        cp = run_cli("install", "--package", str(pkg), cwd=root)
        self.assertEqual(cp.returncode, 2)
        self.assertIn("no device transport configured", cp.stderr)
        self.assertFalse((root / "private" / "var" / "tmp" / "raphael-overlay-backup").exists())
        self.assertFalse((root / "pwned2").exists())

        # Install via local transport; shell metacharacters stay literal data.
        cp = run_cli(
            "install",
            "--package",
            str(pkg),
            "--transport",
            "local",
            "--root",
            str(root),
            "--json",
            cwd=root,
        )
        self.assertEqual(cp.returncode, 0, msg=f"{cp.stdout}\n{cp.stderr}")
        result = json.loads(cp.stdout)
        self.assertTrue(result["ok"])
        literal = root / "usr" / "local" / "libexec" / "raphael;touch pwned2"
        self.assertTrue(literal.is_file())
        self.assertEqual(literal.read_bytes(), NEW_SCRIPT)
        self.assertFalse((root / "pwned2").exists())
        self.assertFalse((Path.cwd() / "pwned2").exists())
        self.assertEqual(
            os.readlink(root / "private" / "var" / "db" / "timezone" / "localtime"),
            NEW_LINK,
        )
        launchd = plistlib.loads(
            (root / "System" / "Library" / "xpc" / "launchd.plist").read_bytes()
        )
        self.assertTrue(launchd["com.apple.alpha"]["Disabled"])
        self.assertTrue(launchd["com.apple.alpha"]["Hidden"])
        disabled = plistlib.loads(
            (
                root / "private" / "var" / "db" / "com.apple.xpc.launchd" / "disabled.plist"
            ).read_bytes()
        )
        self.assertEqual(disabled["com.apple.gamma"], True)
        self.assertNotIn("com.apple.old", disabled)

        cp = run_cli(
            "verify",
            "--package",
            str(pkg),
            "--transport",
            "local",
            "--root",
            str(root),
        )
        self.assertEqual(cp.returncode, 0, msg=f"{cp.stdout}\n{cp.stderr}")
        verify = json.loads(cp.stdout)
        self.assertEqual(set(verify), {"checked", "errors", "ok"})
        self.assertTrue(verify["ok"])

        # Tamper then verify fails with non-zero exit and JSON errors.
        literal.write_bytes(b"tampered")
        cp = run_cli(
            "verify",
            "--package",
            str(pkg),
            "--transport",
            "local",
            "--root",
            str(root),
        )
        self.assertEqual(cp.returncode, 1)
        verify = json.loads(cp.stdout)
        self.assertFalse(verify["ok"])
        self.assertTrue(any("sha256 mismatch" in e for e in verify["errors"]))

        # Rollback restores existing files and removes newly created target.
        cp = run_cli(
            "rollback",
            "--version",
            "0.1.0",
            "--transport",
            "local",
            "--root",
            str(root),
        )
        self.assertEqual(cp.returncode, 0, msg=f"{cp.stdout}\n{cp.stderr}")
        rolled = json.loads(cp.stdout)
        self.assertTrue(rolled["ok"], msg=rolled["errors"])
        self.assertFalse(literal.exists())
        self.assertEqual(
            (root / "System" / "Library" / "xpc" / "launchd.plist").read_bytes(),
            original_launchd,
        )
        self.assertEqual(
            (
                root / "private" / "var" / "db" / "com.apple.xpc.launchd" / "disabled.plist"
            ).read_bytes(),
            original_disabled,
        )
        self.assertEqual(
            os.readlink(root / "private" / "var" / "db" / "timezone" / "localtime"),
            OLD_LINK,
        )
        backup_dir = root / "private" / "var" / "tmp" / "raphael-overlay-backup" / "0.1.0"
        self.assertTrue((backup_dir / "rollback.log").is_file())
        self.assertTrue((backup_dir / "rolled_back.json").is_file())
        self.assertFalse((backup_dir / "applied.json").exists())

        # transaction source must not use shell/subprocess execution.
        source = TRANSACTION.read_text(encoding="utf-8")
        self.assertNotIn("subprocess", source)
        self.assertNotIn("os.system", source)
        self.assertNotIn("shell=True", source)

    # -- mutation tests --------------------------------------------------------

    def test_transaction_guard_mutations_are_caught(self) -> None:
        def load_mutated(old: str, new: str, name: str):
            mut_dir = self.root / f"mutated-{name}"
            (mut_dir / "runtime").mkdir(parents=True)
            shutil.copy2(BUILD, mut_dir / "runtime" / "build.py")
            text = TRANSACTION.read_text(encoding="utf-8")
            self.assertIn(old, text)
            self.assertEqual(text.count(old), 1, msg=f"anchor must be unique for {name}")
            (mut_dir / "runtime" / "transaction.py").write_text(
                text.replace(old, new, 1), encoding="utf-8"
            )
            return _load_module(f"raphael_tx_mutated_{name}", mut_dir / "runtime" / "transaction.py")

        # Break auto rollback call: failed install must leave target changed.
        mutated = load_mutated(
            "        errors, restored, removed, removed_dirs = _restore_entries(\n"
            "            transport,\n"
            "            backup_dir,\n"
            "            backup_manifest,\n"
            "            rollback_log,\n"
            "            created_dirs,\n"
            "            remove_applied=True,\n"
            "        )\n",
            "        errors, restored, removed, removed_dirs = [], [], [], []\n",
            "rollback",
        )
        transport = initial_memory()
        transport.fail_hook = (
            lambda action, path: (_ for _ in ()).throw(RuntimeError("boom"))
            if action == "write" and path.endswith("/applied.json.raphael-overlay-tmp")
            else None
        )
        with self.assertRaises(mutated.TransactionError):
            mutated.install_overlay(transport, self.package)
        # Mutation skipped rollback: target was modified instead of restored.
        self.assertEqual(
            transport.nodes["/usr/local/libexec/raphael-flag"].data, NEW_SCRIPT
        )

        # Break verify sha256 check: tampered file would wrongly verify ok.
        mutated_verify = load_mutated(
            '                check(actual == op.sha256, f"{op.kind} {target}: sha256 mismatch")\n',
            '                check(True, f"{op.kind} {target}: sha256 mismatch")\n',
            "verify",
        )
        transport = initial_memory()
        transaction.install_overlay(transport, self.package)
        transport.nodes["/usr/local/libexec/raphael-flag"].data += b"tamper"
        self.assertFalse(transaction.verify_overlay(transport, self.package)["ok"])
        self.assertTrue(mutated_verify.verify_overlay(transport, self.package)["ok"])


if __name__ == "__main__":
    unittest.main()
