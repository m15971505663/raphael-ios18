# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host tests for the real runtime overlay set (T-M2-13).

These tests catch:
  - runtime/overlay.toml drifting from the declared public firmware groups or
    using a kind not covered by the declarative engine;
  - non-deterministic manifest/payload/tar output for the real overlay, or
    leaking private firmware source paths into manifest/tar/errors;
  - missing local firmware lock / missing staged group / tampered firmware
    bytes being accepted;
  - disabled-map service-policy drift (wrong fragment type, non-boolean live
    entries, visible=false misuse, tampered manifest);
  - real overlay install/verify/rollback not applying launchd cache/disabled
    policy, timezone symlink, earlyfix files, or firmware staging correctly;
  - earlyfix script breaking idempotence, container permission repair, bounded
    logging, health marker updates, failure visibility, or fixture-root
    containment;
  - mutation of the earlyfix permission repair going undetected.
"""
from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.util
import json
import os
import plistlib
import shutil
import stat
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "runtime" / "build.py"
TRANSACTION = ROOT / "runtime" / "transaction.py"
EARLYFIX = ROOT / "runtime" / "src" / "earlyfix.sh"
TOOLS_BUILD = ROOT / "tools" / "build"


def _load_module(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


build_mod = _load_module("raphael_real_overlay_build", BUILD)
transaction = _load_module("raphael_real_overlay_transaction", TRANSACTION)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _run(cmd: list[str], env: dict[str, str] | None = None) -> tuple[int, str, str]:
    cp = subprocess.run(cmd, capture_output=True, text=True, env=env)
    return cp.returncode, cp.stdout, cp.stderr


SYNTHETIC_FIRMWARE = {
    "wifi": ("wifi-synthetic.bin", b"SYNTHETIC-WIFI-FW-BYTES"),
    "bt": ("bt-synthetic.bin", b"SYNTHETIC-BT-FW-BYTES"),
    "adsp": ("adsp-synthetic.bin", b"SYNTHETIC-ADSP-FW-BYTES"),
    "gpu": ("gpu-synthetic.bin", b"SYNTHETIC-GPU-FW-BYTES"),
}


def make_repo_fixture(root: Path, *, lock_groups: tuple[str, ...] | None = None) -> None:
    """Copy the public runtime overlay into a temp repo with synthetic firmware."""
    shutil.copytree(
        ROOT / "runtime" / "src",
        root / "runtime" / "src",
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    shutil.copy2(ROOT / "runtime" / "overlay.toml", root / "runtime" / "overlay.toml")
    shutil.copy2(ROOT / "runtime" / "build.py", root / "runtime" / "build.py")
    shutil.copy2(ROOT / "runtime" / "transaction.py", root / "runtime" / "transaction.py")
    (root / "VERSION").write_text("0.1.0\n", encoding="utf-8")
    boards = root / "boards" / "raphael"
    boards.mkdir(parents=True)
    shutil.copy2(ROOT / "boards" / "raphael" / "firmware.toml", boards / "firmware.toml")
    lock_lines = ["schema_version = 1"]
    for group, (name, data) in SYNTHETIC_FIRMWARE.items():
        fw_dir = root / "inputs" / f"synthetic-{group}"
        fw_dir.mkdir(parents=True)
        (fw_dir / name).write_bytes(data)
        if lock_groups is not None and group not in lock_groups:
            continue
        lock_lines += [
            "[[file]]",
            f'group = "{group}"',
            f'path = "inputs/synthetic-{group}/{name}"',
            f"size = {len(data)}",
            f'sha256 = "{_sha256(data)}"',
        ]
    (boards / "firmware.lock.toml").write_text("\n".join(lock_lines) + "\n", encoding="utf-8")


def build_fixture(root: Path, out_name: str = "pkg") -> tuple[int, str, str, Path]:
    out = root / out_name
    rc, stdout, stderr = _run(
        [
            sys.executable,
            str(TOOLS_BUILD),
            "runtime",
            "--root",
            str(root),
            "--version",
            "0.1.0",
            "--output",
            str(out),
        ]
    )
    return rc, stdout, stderr, out


class MemNode:
    def __init__(self, kind: str, data: bytes, mode: int, owner: str, link_target: str | None = None):
        self.kind = kind
        self.data = data
        self.mode = mode
        self.owner = owner
        self.link_target = link_target


class MemoryTransport:
    def __init__(self) -> None:
        self.nodes: dict[str, MemNode] = {"/": MemNode("dir", b"", 0o755, "root:wheel")}
        self.calls: list[tuple[str, str]] = []

    @staticmethod
    def _parent(path: str) -> str:
        idx = path.rfind("/")
        return "/" if idx <= 0 else path[:idx]

    def ensure_dir(self, path: str) -> list[str]:
        created: list[str] = []
        current = ""
        for part in [p for p in path.split("/") if p]:
            current += "/" + part
            node = self.nodes.get(current)
            if node is None:
                self.nodes[current] = MemNode("dir", b"", 0o755, "root:wheel")
                created.append(current)
            elif node.kind != "dir":
                raise transaction.TransportError(f"path is not a directory: {current}")
        return created

    def set_dir(self, path: str, mode: int = 0o755, owner: str = "root:wheel") -> None:
        if path != "/":
            self.ensure_dir(self._parent(path))
        self.nodes[path] = MemNode("dir", b"", mode, owner)

    def set_file(self, path: str, data: bytes, mode: int = 0o644, owner: str = "root:wheel") -> None:
        self.ensure_dir(self._parent(path))
        self.nodes[path] = MemNode("file", data, mode, owner)

    def set_symlink(self, path: str, link_target: str, owner: str = "root:wheel") -> None:
        self.ensure_dir(self._parent(path))
        self.nodes[path] = MemNode("symlink", b"", 0o777, owner, link_target)

    def stat(self, path: str):
        node = self.nodes.get(path)
        if node is None:
            return None
        return transaction.Meta(
            kind=node.kind,
            mode=node.mode,
            owner=node.owner,
            size=len(node.data),
            link_target=node.link_target,
        )

    def read_bytes(self, path: str) -> bytes:
        node = self.nodes.get(path)
        if node is None or node.kind != "file":
            raise transaction.TransportError(f"not a regular file: {path}")
        return node.data

    def readlink(self, path: str) -> str:
        node = self.nodes.get(path)
        if node is None or node.kind != "symlink" or node.link_target is None:
            raise transaction.TransportError(f"not a symlink: {path}")
        return node.link_target

    def write_file(self, path: str, data: bytes, mode: int, owner: str | None = None) -> None:
        parent = self.nodes.get(self._parent(path))
        if parent is None or parent.kind != "dir":
            raise transaction.TransportError(f"parent directory missing: {path}")
        existing = self.nodes.get(path)
        if existing is not None and existing.kind != "file":
            raise transaction.TransportError(f"cannot write over non-file: {path}")
        owner_value = owner if owner is not None else (
            existing.owner if existing is not None else "root:wheel"
        )
        self.nodes[path] = MemNode("file", bytes(data), mode & 0o777, owner_value)
        self.calls.append(("write", path))

    def symlink(self, link_target: str, path: str, owner: str | None = None) -> None:
        if path in self.nodes:
            raise transaction.TransportError(f"path exists: {path}")
        parent = self.nodes.get(self._parent(path))
        if parent is None or parent.kind != "dir":
            raise transaction.TransportError(f"parent directory missing: {path}")
        self.nodes[path] = MemNode("symlink", b"", 0o777, owner or "root:wheel", link_target)

    def remove(self, path: str) -> None:
        node = self.nodes.get(path)
        if node is None:
            raise transaction.TransportError(f"remove target missing: {path}")
        if node.kind == "dir":
            raise transaction.TransportError(f"refusing to remove directory: {path}")
        del self.nodes[path]

    def rename(self, src: str, dst: str) -> None:
        if src not in self.nodes:
            raise transaction.TransportError(f"rename source missing: {src}")
        if dst in self.nodes:
            raise transaction.TransportError(f"rename destination exists: {dst}")
        self.nodes[dst] = self.nodes.pop(src)

    def rmdir_if_empty(self, path: str) -> bool:
        node = self.nodes.get(path)
        if node is None or node.kind != "dir":
            return False
        prefix = path.rstrip("/") + "/"
        if any(other.startswith(prefix) for other in self.nodes):
            return False
        del self.nodes[path]
        return True


LAUNCHD_BASE = {
    "VersionNumber": 1,
    "LaunchDaemons": {
        "/System/Library/LaunchDaemons/com.apple.wifid.plist": {
            "Label": "com.apple.wifid",
            "Disabled": False,
            "RunAtLoad": True,
            "_LimitLoadToDeviceTree": ["wlan", "marconi-wifi"],
        },
        "/System/Library/LaunchDaemons/com.apple.bluetoothd.plist": {
            "Label": "com.apple.bluetoothd",
            "EnvironmentVariables": {
                "BT_HCI_TRANSPORT": "H4BC:POSIX:com.apple.uart.bluetooth,115200",
                "OS_ACTIVITY_ENABLE_DYNAMIC": "YES",
            },
            "RunAtLoad": True,
        },
    },
}
WIFID_PLIST_BASE = {
    "Label": "com.apple.wifid",
    "Disabled": False,
    "RunAtLoad": True,
    "_LimitLoadToDeviceTree": ["wlan", "marconi-wifi"],
}
DISABLED_BASE = {
    "com.apple.bootpd": True,
    "com.apple.ftp-proxy-embedded": False,
}


def seed_transport() -> MemoryTransport:
    t = MemoryTransport()
    t.set_file(
        "/private/var/db/com.apple.xpc.launchd/disabled.plist",
        plistlib.dumps(DISABLED_BASE, fmt=plistlib.FMT_BINARY, sort_keys=True),
        mode=0o644,
    )
    t.set_file(
        "/System/Library/xpc/launchd.plist",
        plistlib.dumps(LAUNCHD_BASE, fmt=plistlib.FMT_XML, sort_keys=True),
        mode=0o644,
    )
    t.set_file(
        "/System/Library/LaunchDaemons/com.apple.wifid.plist",
        plistlib.dumps(WIFID_PLIST_BASE, fmt=plistlib.FMT_XML, sort_keys=True),
        mode=0o644,
    )
    t.set_dir("/private/var/db/timezone")
    t.set_symlink("/private/var/db/timezone/localtime", "/var/db/timezone/zoneinfo/US/Pacific")
    t.set_dir("/usr/local/libexec")
    t.set_dir("/System/Library/LaunchDaemons")
    t.calls.clear()
    return t


class RealOverlayBuildTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "repo"
        self.root.mkdir()
        make_repo_fixture(self.root)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_real_overlay_deterministic_and_all_kinds_present(self) -> None:
        rc1, out1, err1, pkg1 = build_fixture(self.root, "pkg1")
        rc2, out2, err2, pkg2 = build_fixture(self.root, "pkg2")
        self.assertEqual(rc1, 0, msg=f"{out1}\n{err1}")
        self.assertEqual(rc2, 0, msg=f"{out2}\n{err2}")
        self.assertEqual(_sha256((pkg1 / "manifest.json").read_bytes()), _sha256((pkg2 / "manifest.json").read_bytes()))
        self.assertEqual(_sha256((pkg1 / "runtime.tar").read_bytes()), _sha256((pkg2 / "runtime.tar").read_bytes()))

        manifest_bytes = (pkg1 / "manifest.json").read_bytes()
        manifest = json.loads(manifest_bytes)
        kinds = {e["kind"] for e in manifest["entries"]}
        self.assertEqual(
            kinds,
            {"file-replace", "symlink", "service-policy", "plist-edit", "firmware-stage"},
        )
        ids = {e["id"] for e in manifest["entries"]}
        self.assertEqual(
            ids,
            {
                "earlyfix-script",
                "earlyfix-launchd",
                "launchd-disabled-services",
                "launchd-cache-edits",
                "wifid-launchd-edit",
                "timezone-localtime",
                "firmware-groups",
            },
        )
        targets: list[str] = []
        for entry in manifest["entries"]:
            self.assertTrue(entry.get("description"))
            self.assertTrue(entry.get("source_refs"))
            if entry["kind"] == "firmware-stage":
                targets.extend(f["target"] for f in entry["files"])
            else:
                targets.append(entry["target"])
        self.assertEqual(len(targets), len(set(targets)), "overlay targets must be unique")
        # No private lock source paths or fixture private inputs in manifest.
        self.assertNotIn(b"inputs/synthetic", manifest_bytes)
        self.assertNotIn(b"firmware.lock.toml", manifest_bytes)
        # Real overlay only references groups declared in firmware.toml.
        firmware_rules = tomllib.loads((ROOT / "boards" / "raphael" / "firmware.toml").read_text(encoding="utf-8"))
        overlay = tomllib.loads((ROOT / "runtime" / "overlay.toml").read_text(encoding="utf-8"))
        declared = set(firmware_rules["groups"])
        for entry in overlay["entry"]:
            if entry["kind"] == "firmware-stage":
                self.assertTrue(set(entry["group"]) <= declared)
                self.assertEqual(set(entry["group"]), {"wifi", "bt", "adsp", "gpu"})

        # disabled-map service policy fragment has boolean values.
        sp_entry = next(e for e in manifest["entries"] if e["id"] == "launchd-disabled-services")
        self.assertEqual(sp_entry["layout"], "disabled-map")
        self.assertEqual(len(sp_entry["services"]), 10)
        fragment = plistlib.loads((pkg1 / sp_entry["generated"]["payload_path"]).read_bytes())
        self.assertEqual(
            fragment,
            {s["label"]: True for s in sp_entry["services"]},
        )
        self.assertTrue(all(type(v) is bool for v in fragment.values()))
        self.assertEqual(fragment.get("com.apple.bluetoothd"), None)

        # Payload bytes for file-replace sources and firmware.
        script_payload = (pkg1 / "payload/usr/local/libexec/raphael-earlyfix").read_bytes()
        self.assertEqual(script_payload, EARLYFIX.read_bytes())
        plist_payload = (pkg1 / "payload/System/Library/LaunchDaemons/org.raphael.earlyfix.plist").read_bytes()
        self.assertEqual(plist_payload, (ROOT / "runtime/src/org.raphael.earlyfix.plist").read_bytes())
        fw_entry = next(e for e in manifest["entries"] if e["id"] == "firmware-groups")
        self.assertEqual(set(fw_entry["groups"]), {"wifi", "bt", "adsp", "gpu"})
        self.assertEqual(len(fw_entry["files"]), 4)
        for fentry in fw_entry["files"]:
            data = (pkg1 / fentry["payload_path"]).read_bytes()
            self.assertEqual(_sha256(data), fentry["sha256"])
            self.assertEqual(fentry["owner"], "root:wheel")

    def test_real_overlay_negative_failures(self) -> None:
        # Missing local firmware lock: fail clearly, no partial output.
        lock = self.root / "boards" / "raphael" / "firmware.lock.toml"
        saved_lock = lock.read_text(encoding="utf-8")
        lock.unlink()
        rc, _, stderr, out = build_fixture(self.root, "no-lock")
        self.assertEqual(rc, 1)
        self.assertIn("missing local firmware lock", stderr)
        self.assertFalse(out.exists())
        lock.write_text(saved_lock, encoding="utf-8")

        # Missing requested group in lock.
        root2 = Path(self.tmp.name) / "missing-group"
        root2.mkdir()
        make_repo_fixture(root2, lock_groups=("wifi", "bt", "adsp"))
        rc, _, stderr, out = build_fixture(root2, "out")
        self.assertEqual(rc, 1)
        self.assertIn("no local firmware lock entries for group(s): gpu", stderr)
        self.assertFalse(out.exists())

        # Tampered staged firmware must fail without leaking source path/hash.
        fw_file = self.root / "inputs" / "synthetic-wifi" / SYNTHETIC_FIRMWARE["wifi"][0]
        original = fw_file.read_bytes()
        tampered = b"X" * len(original)
        fw_file.write_bytes(tampered)
        rc, _, stderr, out = build_fixture(self.root, "tampered")
        self.assertEqual(rc, 1)
        self.assertIn("sha256 mismatch", stderr)
        self.assertNotIn("inputs/synthetic", stderr)
        self.assertNotIn(_sha256(original), stderr)
        self.assertNotIn(_sha256(tampered), stderr)
        self.assertFalse(out.exists())
        fw_file.write_bytes(original)

        # Overlay requests a group the public rules do not declare.
        root3 = Path(self.tmp.name) / "missing-rule"
        root3.mkdir()
        make_repo_fixture(root3)
        rules_path = root3 / "boards" / "raphael" / "firmware.toml"
        rules_text = rules_path.read_text(encoding="utf-8")
        rules_path.write_text(
            rules_text.split("[groups.gpu]")[0], encoding="utf-8"
        )
        rc, _, stderr, out = build_fixture(root3, "out")
        self.assertEqual(rc, 1)
        self.assertIn("not declared", stderr)
        self.assertFalse(out.exists())


class DisabledMapPolicyTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "repo"
        self.root.mkdir()
        make_repo_fixture(self.root)
        rc, out, err, self.pkg = build_fixture(self.root, "pkg")
        self.assertEqual(rc, 0, msg=f"{out}\n{err}")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_install_verify_rollback_disabled_map_and_real_entries(self) -> None:
        transport = seed_transport()
        before_disabled = transport.nodes[
            "/private/var/db/com.apple.xpc.launchd/disabled.plist"
        ].data
        before_launchd = transport.nodes["/System/Library/xpc/launchd.plist"].data
        before_wifid = transport.nodes[
            "/System/Library/LaunchDaemons/com.apple.wifid.plist"
        ].data
        result = transaction.install_overlay(transport, self.pkg)
        self.assertTrue(result["ok"])
        # disabled-map service policy set exactly the declared labels true and
        # preserved unrelated existing entries.
        disabled = plistlib.loads(
            transport.nodes["/private/var/db/com.apple.xpc.launchd/disabled.plist"].data
        )
        self.assertIs(disabled["com.apple.bootpd"], True)
        self.assertIs(disabled["com.apple.ftp-proxy-embedded"], False)
        for label in (
            "com.apple.fairplayd.H2",
            "com.apple.managedappdistributiond",
            "com.apple.MTLAssetUpgraderD",
            "com.apple.WebBookmarks.webbookmarksd",
            "com.apple.MessagesBlastDoorService",
            "com.apple.accessibility.axassetsd",
            "com.apple.ax.KonaTTSSupport.KonaSynthesizer",
            "com.apple.ax.MauiTTSSupport.MauiAUSP",
            "com.apple.speech.MacinTalkFramework.MacinTalkAUSP",
            "com.apple.texttospeech.SiriAUSP",
        ):
            self.assertIs(disabled[label], True)
        self.assertNotIn("com.apple.bluetoothd", disabled)
        # launchd cache edits: wifid limit removed, bluetoothd H4BC env set,
        # earlyfix cache entry added with the same job dictionary as the file.
        launchd = plistlib.loads(transport.nodes["/System/Library/xpc/launchd.plist"].data)
        wifid_job = launchd["LaunchDaemons"]["/System/Library/LaunchDaemons/com.apple.wifid.plist"]
        self.assertNotIn("_LimitLoadToDeviceTree", wifid_job)
        self.assertEqual(wifid_job["Label"], "com.apple.wifid")
        bt_job = launchd["LaunchDaemons"]["/System/Library/LaunchDaemons/com.apple.bluetoothd.plist"]
        self.assertEqual(
            bt_job["EnvironmentVariables"]["BT_HCI_TRANSPORT"],
            "H4BC:POSIX:com.raphael.bt.uart,115200",
        )
        self.assertEqual(bt_job["EnvironmentVariables"]["OS_ACTIVITY_ENABLE_DYNAMIC"], "YES")
        early_job = launchd["LaunchDaemons"]["/System/Library/LaunchDaemons/org.raphael.earlyfix.plist"]
        self.assertEqual(
            early_job,
            {
                "Label": "org.raphael.earlyfix",
                "ProgramArguments": ["/bin/sh", "/usr/local/libexec/raphael-earlyfix"],
                "RunAtLoad": True,
                "KeepAlive": False,
                "StandardOutPath": "/dev/null",
                "StandardErrorPath": "/dev/null",
                "UserName": "root",
            },
        )
        # wifid standalone plist limit removed.
        wifid = plistlib.loads(
            transport.nodes["/System/Library/LaunchDaemons/com.apple.wifid.plist"].data
        )
        self.assertNotIn("_LimitLoadToDeviceTree", wifid)
        # timezone symlink.
        self.assertEqual(
            transport.nodes["/private/var/db/timezone/localtime"].link_target,
            "/var/db/timezone/zoneinfo/Asia/Shanghai",
        )
        # earlyfix script + daemon plist installed.
        script = transport.nodes["/usr/local/libexec/raphael-earlyfix"]
        self.assertEqual(script.data, EARLYFIX.read_bytes())
        self.assertEqual(script.mode, 0o755)
        self.assertEqual(script.owner, "root:wheel")
        daemon = transport.nodes["/System/Library/LaunchDaemons/org.raphael.earlyfix.plist"]
        self.assertEqual(daemon.data, (ROOT / "runtime/src/org.raphael.earlyfix.plist").read_bytes())
        self.assertEqual(daemon.mode, 0o644)
        # firmware staged per public rules.
        for group, (name, data) in SYNTHETIC_FIRMWARE.items():
            node = transport.nodes[f"/usr/local/share/firmware/{group}/{name}"]
            self.assertEqual(node.data, data)
            self.assertEqual(node.mode, 0o644)
            self.assertEqual(node.owner, "root:wheel")
        verify = transaction.verify_overlay(transport, self.pkg)
        self.assertTrue(verify["ok"], msg=verify["errors"])
        self.assertGreaterEqual(verify["checked"], 20)
        # Tampering disabled-map value is detected by verify.
        disabled["com.apple.fairplayd.H2"] = False
        transport.nodes["/private/var/db/com.apple.xpc.launchd/disabled.plist"].data = (
            plistlib.dumps(disabled, fmt=plistlib.FMT_BINARY, sort_keys=True)
        )
        bad = transaction.verify_overlay(transport, self.pkg)
        self.assertFalse(bad["ok"])
        self.assertTrue(any("disabled-map mismatch" in err for err in bad["errors"]))
        # Rollback restores original plists/symlink and removes created targets.
        rollback = transaction.rollback_overlay(transport, "0.1.0")
        self.assertTrue(rollback["ok"], msg=rollback["errors"])
        self.assertEqual(
            transport.nodes["/private/var/db/com.apple.xpc.launchd/disabled.plist"].data,
            before_disabled,
        )
        self.assertEqual(
            transport.nodes["/System/Library/xpc/launchd.plist"].data, before_launchd
        )
        self.assertEqual(
            transport.nodes["/System/Library/LaunchDaemons/com.apple.wifid.plist"].data,
            before_wifid,
        )
        self.assertEqual(
            transport.nodes["/private/var/db/timezone/localtime"].link_target,
            "/var/db/timezone/zoneinfo/US/Pacific",
        )
        for path in (
            "/usr/local/libexec/raphael-earlyfix",
            "/System/Library/LaunchDaemons/org.raphael.earlyfix.plist",
            "/usr/local/share/firmware/wifi/wifi-synthetic.bin",
        ):
            self.assertNotIn(path, transport.nodes)

    def test_disabled_map_and_plist_preflight_negative_cases(self) -> None:
        # Existing non-bool disabled-map entry must fail read-only preflight.
        t = seed_transport()
        t.set_file(
            "/private/var/db/com.apple.xpc.launchd/disabled.plist",
            plistlib.dumps(
                {"com.apple.fairplayd.H2": {"not": "bool"}},
                fmt=plistlib.FMT_BINARY,
                sort_keys=True,
            ),
            mode=0o644,
        )
        snapshot = {k: (n.kind, n.data, n.mode, n.owner, n.link_target) for k, n in t.nodes.items()}
        with self.assertRaises(transaction.TransactionError) as ctx:
            transaction.install_overlay(t, self.pkg)
        self.assertIn("must be a boolean", str(ctx.exception))
        after = {k: (n.kind, n.data, n.mode, n.owner, n.link_target) for k, n in t.nodes.items()}
        self.assertEqual(snapshot, after)

        # Missing delete path (wifid limit absent) must fail preflight.
        t2 = seed_transport()
        t2.set_file(
            "/System/Library/LaunchDaemons/com.apple.wifid.plist",
            plistlib.dumps({"Label": "com.apple.wifid"}, fmt=plistlib.FMT_XML),
            mode=0o644,
        )
        with self.assertRaises(transaction.TransactionError) as ctx:
            transaction.install_overlay(t2, self.pkg)
        self.assertIn("delete path not found", str(ctx.exception))

        # Bad layout / visible=false on disabled-map rejected by builder.
        bad_overlay = (
            'schema_version = 1\n'
            '[[entry]]\nid = "sp"\nkind = "service-policy"\n'
            'target = "/private/var/db/com.apple.xpc.launchd/disabled.plist"\n'
            'layout = "bogus"\n'
            '[[entry.services]]\nlabel = "com.apple.x"\nenabled = false\n'
        )
        bad_path = self.root / "runtime" / "bad-layout.toml"
        bad_path.write_text(bad_overlay, encoding="utf-8")
        out_bad = self.root / "out-bad-layout"
        rc, _, stderr = _run(
            [
                sys.executable,
                str(TOOLS_BUILD),
                "runtime",
                "--root",
                str(self.root),
                "--version",
                "0.1.0",
                "--overlay",
                str(bad_path),
                "--output",
                str(out_bad),
            ]
        )
        self.assertEqual(rc, 1)
        self.assertIn("layout must be one of", stderr)
        self.assertFalse(out_bad.exists())

        visible_overlay = bad_overlay.replace('layout = "bogus"', 'layout = "disabled-map"').replace(
            'enabled = false', 'enabled = false\nvisible = false'
        )
        bad_path.write_text(visible_overlay, encoding="utf-8")
        out_visible = self.root / "out-visible"
        rc, _, stderr = _run(
            [
                sys.executable,
                str(TOOLS_BUILD),
                "runtime",
                "--root",
                str(self.root),
                "--version",
                "0.1.0",
                "--overlay",
                str(bad_path),
                "--output",
                str(out_visible),
            ]
        )
        self.assertEqual(rc, 1)
        self.assertIn("does not support visible=false", stderr)
        self.assertFalse(out_visible.exists())


def _write_exec(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    os.chmod(path, 0o755)


def _make_earlyfix_fixture(
    root: Path,
) -> tuple[Path, Path, Path, Path, Path]:
    """Create synthetic container tree + fake sysctl/find/chown commands."""
    (root / "private/var/containers/Shared/SystemGroup/group/Library").mkdir(parents=True)
    (root / "private/var/containers/Data/System/cont/Library/Caches").mkdir(parents=True)
    (root / "private/var/tmp").mkdir(parents=True)
    bad_dir = root / "private/var/containers/Shared/SystemGroup/group/Library"
    bad_file = root / "private/var/containers/Data/System/cont/Library/Caches/file.plist"
    bad_file.write_bytes(b"x")
    os.chmod(bad_dir, 0o755)
    os.chmod(bad_file, 0o644)
    bindir = root / "bin"
    bindir.mkdir()
    state = root / "state.json"
    state.write_text(
        json.dumps({"entries": {str(bad_dir): [4294967294, 0], str(bad_file): [4294967294, 0]}}),
        encoding="utf-8",
    )
    sysctl_log = root / "sysctl.log"
    find_log = root / "find.log"
    chown_log = root / "chown.log"
    mv_log = root / "mv.log"
    real_mv = shutil.which("mv")
    assert real_mv is not None
    py = sys.executable
    _write_exec(
        bindir / "sysctl",
        f"#!{py}\n"
        "import os, sys\n"
        "args = sys.argv[1:]\n"
        "open(os.environ['FAKE_SYSCTL_LOG'], 'a').write(' '.join(args) + '\\n')\n"
        "if args[:1] == ['-n']:\n"
        "    if os.environ.get('FAKE_BOOTINFO_FAIL') == '1':\n"
        "        raise SystemExit(1)\n"
        "    if args[1:] == ['kern.raphael_boot_version']:\n"
        "        print(os.environ.get('FAKE_BOOT_VERSION', '0.1.0'))\n"
        "        raise SystemExit(0)\n"
        "    if args[1:] == ['kern.raphael_kernel_sha256']:\n"
        "        print(os.environ.get('FAKE_KERNEL_SHA', 'a' * 64))\n"
        "        raise SystemExit(0)\n"
        "    raise SystemExit(1)\n"
        "if args[:1] == ['-w']:\n"
        "    rc = int(os.environ.get('FAKE_SYSCTL_RC', '0'))\n"
        "    print('kern.sweet_surf_rowalign: 0 -> 2')\n"
        "    raise SystemExit(rc)\n"
        "raise SystemExit(2)\n",
    )
    _write_exec(
        bindir / "mv",
        f"#!{py}\n"
        "import os, sys\n"
        "open(os.environ['FAKE_MV_LOG'], 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
        "if os.environ.get('FAKE_MV_FAIL') == '1':\n"
        "    raise SystemExit(1)\n"
        "os.execv(os.environ.get('FAKE_REAL_MV', %r), ['mv'] + sys.argv[1:])\n" % real_mv,
    )
    _write_exec(
        bindir / "find",
        f"#!{py}\n"
        "import json, os, sys\n"
        "args = sys.argv[1:]\n"
        "open(os.environ['FAKE_FIND_LOG'], 'a').write(' '.join(args) + '\\n')\n"
        "state = json.load(open(os.environ['FAKE_FIND_STATE']))\n"
        "base = args[0]\n"
        "uid = args[args.index('-uid') + 1]\n"
        "gid = args[args.index('-gid') + 1]\n"
        "if '-xdev' not in args or '-print' not in args:\n"
        "    raise SystemExit(2)\n"
        "for path, owner in sorted(state['entries'].items()):\n"
        "    if path == base or path.startswith(base.rstrip('/') + '/'):\n"
        "        if str(owner[0]) == uid and str(owner[1]) == gid:\n"
        "            print(path)\n",
    )
    _write_exec(
        bindir / "chown",
        f"#!{py}\n"
        "import json, os, sys\n"
        "args = sys.argv[1:]\n"
        "open(os.environ['FAKE_CHOWN_LOG'], 'a').write(' '.join(args) + '\\n')\n"
        "if os.environ.get('FAKE_CHOWN_FAIL') == '1':\n"
        "    raise SystemExit(1)\n"
        "if args[0] != '501:501':\n"
        "    raise SystemExit(3)\n"
        "state_path = os.environ['FAKE_FIND_STATE']\n"
        "state = json.load(open(state_path))\n"
        "for path in args[1:]:\n"
        "    if path not in state['entries']:\n"
        "        raise SystemExit(4)\n"
        "    state['entries'][path] = [501, 501]\n"
        "json.dump(state, open(state_path, 'w'))\n",
    )
    return bindir, state, sysctl_log, find_log, chown_log


class EarlyfixScriptTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "rootfs"
        self.root.mkdir()
        self.bindir, self.state, self.sysctl_log, self.find_log, self.chown_log = (
            _make_earlyfix_fixture(self.root)
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _env(self, **extra: str) -> dict[str, str]:
        env = dict(os.environ)
        env.update(
            {
                "PATH": f"{self.bindir}:/usr/bin:/bin",
                "RAPHAEL_EARLYFIX_ROOT": str(self.root),
                "FAKE_FIND_STATE": str(self.state),
                "FAKE_FIND_LOG": str(self.find_log),
                "FAKE_CHOWN_LOG": str(self.chown_log),
                "FAKE_SYSCTL_LOG": str(self.sysctl_log),
                "FAKE_MV_LOG": str(self.root / "mv.log"),
            }
        )
        env.update(extra)
        return env

    def _run_script(self, script: Path = EARLYFIX, **extra: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["/bin/sh", str(script)],
            capture_output=True,
            text=True,
            env=self._env(**extra),
        )

    def test_earlyfix_repairs_idempotently_and_writes_health(self) -> None:
        cp = self._run_script()
        self.assertEqual(cp.returncode, 0, msg=f"{cp.stdout}\n{cp.stderr}")
        self.assertIn("-w kern.sweet_surf_rowalign=2", self.sysctl_log.read_text(encoding="utf-8"))
        find_calls = self.find_log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(find_calls), 2)
        self.assertTrue(any("/private/var/containers/Shared" in line for line in find_calls))
        self.assertTrue(any("/private/var/containers/Data" in line for line in find_calls))
        for line in find_calls:
            self.assertIn("-xdev -uid 4294967294 -gid 0 -print", line)
        chown_lines = self.chown_log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(chown_lines), 2)
        self.assertTrue(all(line.startswith("501:501 ") for line in chown_lines))
        state = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertTrue(all(owner == [501, 501] for owner in state["entries"].values()))
        bad_dir = self.root / "private/var/containers/Shared/SystemGroup/group/Library"
        bad_file = self.root / "private/var/containers/Data/System/cont/Library/Caches/file.plist"
        self.assertEqual(stat.S_IMODE(bad_dir.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(bad_file.stat().st_mode), 0o600)
        marker = (self.root / "private/var/tmp/raphael-boot-healthy").read_text(encoding="utf-8")
        fields = dict(line.split("=", 1) for line in marker.splitlines())
        self.assertEqual(fields["status"], "ok")
        self.assertEqual(fields["rowalign"], "ok")
        self.assertEqual(fields["bootinfo"], "ok")
        self.assertEqual(fields["boot_version"], "0.1.0")
        self.assertEqual(fields["kernel_sha"], "a" * 64)
        self.assertEqual(fields["repaired"], "2")
        self.assertEqual(fields["failed"], "0")
        self.assertRegex(fields["time"], r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")
        self.assertRegex(fields["epoch"], r"^\d+$")
        self.assertTrue(fields["kernel"])
        log_path = self.root / "private/var/tmp/raphael-earlyfix.log"
        self.assertLess(log_path.stat().st_size, 4096)
        log_text = log_path.read_text(encoding="utf-8")
        self.assertIn(
            "raphael-earlyfix: status=ok repaired=2 failed=0 rowalign=ok bootinfo=ok",
            log_text,
        )
        self.assertIn(f"boot_version=0.1.0", log_text)
        self.assertIn(f"kernel_sha={'a' * 64}", log_text)
        sysctl_calls = self.sysctl_log.read_text(encoding="utf-8").splitlines()
        self.assertIn("-w kern.sweet_surf_rowalign=2", sysctl_calls)
        self.assertIn("-n kern.raphael_boot_version", sysctl_calls)
        self.assertIn("-n kern.raphael_kernel_sha256", sysctl_calls)

        # Second run is idempotent: no new chown, repaired=0, bounded log.
        self.chown_log.write_text("", encoding="utf-8")
        self.find_log.write_text("", encoding="utf-8")
        cp2 = self._run_script()
        self.assertEqual(cp2.returncode, 0, msg=f"{cp2.stdout}\n{cp2.stderr}")
        self.assertEqual(self.chown_log.read_text(encoding="utf-8"), "")
        self.assertEqual(len(self.find_log.read_text(encoding="utf-8").splitlines()), 2)
        marker2 = (self.root / "private/var/tmp/raphael-boot-healthy").read_text(encoding="utf-8")
        fields2 = dict(line.split("=", 1) for line in marker2.splitlines())
        self.assertEqual(fields2["status"], "ok")
        self.assertEqual(fields2["repaired"], "0")
        self.assertLess(log_path.stat().st_size, 4096)
        self.assertEqual(
            len(log_path.read_text(encoding="utf-8").splitlines()), 2
        )  # sysctl output + status line

    def test_earlyfix_failure_paths_and_fixture_root_guard(self) -> None:
        # chown failure: return non-zero, marker degraded, log names failure,
        # mode is not changed because chown && chmod short-circuits.
        cp = self._run_script(FAKE_CHOWN_FAIL="1")
        self.assertEqual(cp.returncode, 1)
        marker = (self.root / "private/var/tmp/raphael-boot-healthy").read_text(encoding="utf-8")
        fields = dict(line.split("=", 1) for line in marker.splitlines())
        self.assertEqual(fields["status"], "degraded")
        self.assertEqual(fields["failed"], "2")
        self.assertEqual(fields["repaired"], "0")
        log_text = (self.root / "private/var/tmp/raphael-earlyfix.log").read_text(encoding="utf-8")
        self.assertIn("failed to repair", log_text)
        self.assertIn("raphael-earlyfix: status=degraded", log_text)
        bad_file = self.root / "private/var/containers/Data/System/cont/Library/Caches/file.plist"
        self.assertEqual(stat.S_IMODE(bad_file.stat().st_mode), 0o644)

        # sysctl failure is visible (status degraded, marker rowalign=error).
        cp2 = self._run_script(FAKE_SYSCTL_RC="1")
        self.assertEqual(cp2.returncode, 1)
        marker2 = (self.root / "private/var/tmp/raphael-boot-healthy").read_text(encoding="utf-8")
        fields2 = dict(line.split("=", 1) for line in marker2.splitlines())
        self.assertEqual(fields2["status"], "degraded")
        self.assertEqual(fields2["rowalign"], "error")
        self.assertEqual(fields2["bootinfo"], "ok")
        log2 = (self.root / "private/var/tmp/raphael-earlyfix.log").read_text(encoding="utf-8")
        self.assertIn("warning: sysctl kern.sweet_surf_rowalign=2 failed", log2)

        # Boot metadata sysctl failure/invalid values are visible and still
        # write the marker (degraded, bootinfo=error, unknown fields).
        for env, expected in (
            ({"FAKE_BOOTINFO_FAIL": "1"}, ("unknown", "unknown")),
            ({"FAKE_BOOT_VERSION": "../bad"}, ("unknown", "a" * 64)),
            ({"FAKE_KERNEL_SHA": "NOTHEX"}, ("0.1.0", "unknown")),
            ({"FAKE_BOOT_VERSION": "x" * 64}, ("unknown", "a" * 64)),
        ):
            cp_meta = self._run_script(**env)
            self.assertEqual(cp_meta.returncode, 1, msg=str(env))
            marker_meta = (self.root / "private/var/tmp/raphael-boot-healthy").read_text(
                encoding="utf-8"
            )
            fields_meta = dict(line.split("=", 1) for line in marker_meta.splitlines())
            self.assertEqual(fields_meta["status"], "degraded")
            self.assertEqual(fields_meta["rowalign"], "ok")
            self.assertEqual(fields_meta["bootinfo"], "error")
            self.assertEqual(
                (fields_meta["boot_version"], fields_meta["kernel_sha"]), expected
            )
            log_meta = (self.root / "private/var/tmp/raphael-earlyfix.log").read_text(
                encoding="utf-8"
            )
            self.assertIn(
                "warning: boot metadata unavailable or invalid", log_meta
            )

        # Marker atomic replace failure is visible, non-zero, and leaves the
        # previous marker untouched while removing no unrelated state.
        good_marker = (
            self.root / "private/var/tmp/raphael-boot-healthy"
        ).read_bytes()
        cp_mv = self._run_script(FAKE_MV_FAIL="1")
        self.assertEqual(cp_mv.returncode, 1)
        self.assertEqual(
            (self.root / "private/var/tmp/raphael-boot-healthy").read_bytes(),
            good_marker,
        )
        log_mv = (self.root / "private/var/tmp/raphael-earlyfix.log").read_text(
            encoding="utf-8"
        )
        self.assertIn("failed to write health marker", log_mv)

        # Relative fixture root rejected without touching anything.
        cp3 = subprocess.run(
            ["/bin/sh", str(EARLYFIX)],
            capture_output=True,
            text=True,
            env=self._env(RAPHAEL_EARLYFIX_ROOT="relative-root"),
        )
        self.assertEqual(cp3.returncode, 2)
        self.assertIn("fixture root must be absolute", cp3.stderr)

    def test_earlyfix_permission_repair_mutation_is_caught(self) -> None:
        mutated = Path(self.tmp.name) / "earlyfix-mutated.sh"
        text = EARLYFIX.read_text(encoding="utf-8")
        old = 'if chown 501:501 "$repair_path" && chmod u+rwX,go-rwx "$repair_path"; then'
        new = 'if true && chmod u+rwX,go-rwx "$repair_path"; then'
        self.assertEqual(text.count(old), 1)
        mutated.write_text(text.replace(old, new), encoding="utf-8")
        cp = self._run_script(script=mutated)
        self.assertEqual(cp.returncode, 0)
        # Original test expectation would fail: ownership was never repaired.
        state = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertFalse(all(owner == [501, 501] for owner in state["entries"].values()))
        self.assertFalse(self.chown_log.exists())


if __name__ == "__main__":
    unittest.main()
