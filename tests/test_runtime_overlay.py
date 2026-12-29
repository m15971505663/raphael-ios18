"""Host tests for the runtime overlay builder (T-M2-03).

These tests catch:
  - missing/weak validation for any overlay kind (file-replace/symlink/
    service-policy/plist-edit/firmware-stage), unknown kinds/keys, duplicate
    targets, path traversal and backup-directory/temp-suffix collisions;
  - Mach-O signing without ldid -Cadhoc/entitlements, fake/non-Mach-O signing,
    or missing ldid tool handling;
  - non-deterministic manifest/payload/tar output or tar metadata drift;
  - firmware staging that trusts lock values/paths, stages undeclared groups,
    or leaks private lock source paths/hashes into manifest or error output;
  - generated service-policy fragments or plist edit schemas drifting;
  - broken boards/raphael/firmware.toml validation or tools/build runtime help.
"""
from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "runtime" / "build.py"
TOOLS_BUILD = ROOT / "tools" / "build"

LOADER = importlib.machinery.SourceFileLoader("raphael_runtime_build_tests", str(BUILD))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC is not None
build_mod = importlib.util.module_from_spec(SPEC)
sys.modules[LOADER.name] = build_mod
LOADER.exec_module(build_mod)

CHECK_LOADER = importlib.machinery.SourceFileLoader(
    "raphael_check_runtime_tests", str(ROOT / "tools" / "check")
)
CHECK_SPEC = importlib.util.spec_from_loader(CHECK_LOADER.name, CHECK_LOADER)
assert CHECK_SPEC is not None
check_mod = importlib.util.module_from_spec(CHECK_SPEC)
sys.modules[CHECK_LOADER.name] = check_mod
CHECK_LOADER.exec_module(check_mod)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _run(cmd: list[str], env: dict[str, str] | None = None) -> tuple[int, str, str]:
    cp = subprocess.run(cmd, capture_output=True, text=True, env=env)
    return cp.returncode, cp.stdout, cp.stderr


class OverlayFixture:
    """Synthetic repository fixture for runtime build tests."""

    def __init__(self, root: Path) -> None:
        self.root = root
        (root / "runtime" / "src").mkdir(parents=True)
        shutil.copy2(BUILD, root / "runtime" / "build.py")
        (root / "VERSION").write_text("0.1.0\n", encoding="utf-8")
        (root / "runtime" / "src" / "script.sh").write_text(
            "#!/bin/sh\necho overlay\n", encoding="utf-8"
        )
        (root / "runtime" / "src" / "payload.txt").write_text(
            "payload-version-1\n", encoding="utf-8"
        )
        (root / "runtime" / "src" / "macho.bin").write_bytes(
            b"\xcf\xfa\xed\xfe" + b"\x00" * 32
        )
        (root / "runtime" / "entitlements.plist").write_bytes(
            plistlib.dumps(
                {"com.apple.private.test": True}, fmt=plistlib.FMT_XML
            )
        )
        self.fake_ldid = root / "fake-ldid"
        self.fake_ldid.write_text(
            "#!/usr/bin/env python3\n"
            "import sys\n"
            "args = sys.argv[1:]\n"
            "if '-Cadhoc' not in args:\n"
            "    print('missing -Cadhoc', file=sys.stderr)\n"
            "    raise SystemExit(3)\n"
            "ents = None\n"
            "if '-S' in args:\n"
            "    idx = args.index('-S')\n"
            "    ents = args[idx + 1]\n"
            "    open(ents, 'rb').read()\n"
            "path = args[-1]\n"
            "data = open(path, 'rb').read()\n"
            "open(path, 'wb').write(data + b'|signed-Cadhoc|' + (b'ents' if ents else b'noents'))\n",
            encoding="utf-8",
        )
        os.chmod(self.fake_ldid, 0o755)

    def write_overlay(self, text: str, name: str = "overlay.toml") -> Path:
        path = self.root / "runtime" / name
        path.write_text(text, encoding="utf-8")
        return path

    def build(
        self,
        out_name: str,
        *,
        overlay: Path | None = None,
        extra_args: list[str] | None = None,
        env: dict[str, str] | None = None,
        version: str = "0.1.0",
    ) -> tuple[int, str, str, Path]:
        out = self.root / out_name
        cmd = [
            sys.executable,
            str(BUILD),
            "build",
            "--root",
            str(self.root),
            "--version",
            version,
            "--output",
            str(out),
        ]
        if overlay is not None:
            cmd += ["--overlay", str(overlay)]
        if extra_args:
            cmd += extra_args
        rc, stdout, stderr = _run(cmd, env=env)
        return rc, stdout, stderr, out

    def add_firmware_fixture(self) -> None:
        boards = self.root / "boards" / "raphael"
        boards.mkdir(parents=True, exist_ok=True)
        (boards / "firmware.toml").write_text(
            "schema_version = 1\n"
            "[groups.wifi]\n"
            'destination = "/usr/local/share/firmware/wifi"\n'
            'mode = "0644"\n'
            'owner = "root:wheel"\n'
            "[groups.bt]\n"
            'destination = "/usr/local/share/firmware/bt"\n'
            'mode = "0600"\n'
            'owner = "root:wheel"\n',
            encoding="utf-8",
        )
        wifidir = self.root / "inputs" / "synthetic-wifi"
        btdir = self.root / "inputs" / "synthetic-bt"
        wifidir.mkdir(parents=True)
        btdir.mkdir(parents=True)
        wifi_data = b"SYNTHETIC-WIFI-FIRMWARE"
        bt_data = b"SYNTHETIC-BT-FIRMWARE"
        (wifidir / "wlan.bin").write_bytes(wifi_data)
        (btdir / "bt.bin").write_bytes(bt_data)
        (boards / "firmware.lock.toml").write_text(
            "schema_version = 1\n"
            "[[file]]\n"
            'group = "wifi"\n'
            'path = "inputs/synthetic-wifi/wlan.bin"\n'
            f"size = {len(wifi_data)}\n"
            f'sha256 = "{_sha256(wifi_data)}"\n'
            "[[file]]\n"
            'group = "bt"\n'
            'path = "inputs/synthetic-bt/bt.bin"\n'
            f"size = {len(bt_data)}\n"
            f'sha256 = "{_sha256(bt_data)}"\n',
            encoding="utf-8",
        )


class RuntimeOverlayBuildTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.fx = OverlayFixture(self.root)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _expect_fail(
        self,
        overlay_text: str,
        *,
        needle: str | None = None,
        extra_args: list[str] | None = None,
        name: str = "bad.toml",
    ) -> str:
        overlay = self.fx.write_overlay(overlay_text, name)
        out_name = f"out-{name.replace('.', '-')}"
        rc, stdout, stderr, out = self.fx.build(
            out_name, overlay=overlay, extra_args=extra_args
        )
        self.assertEqual(rc, 1, msg=f"overlay={overlay_text}\nstdout={stdout}\nstderr={stderr}")
        self.assertIn("runtime build: FAIL:", stderr)
        if needle is not None:
            self.assertIn(needle, stderr)
        self.assertFalse(out.exists(), msg="failed build must not leave output directory")
        return stderr

    # -- file-replace / symlink ------------------------------------------------

    def test_file_replace_and_symlink_deterministic_with_source_refs(self) -> None:
        overlay = self.fx.write_overlay(
            'schema_version = 1\n'
            '[[entry]]\n'
            'id = "script"\n'
            'kind = "file-replace"\n'
            'target = "/usr/local/libexec/raphael-script"\n'
            'source = "runtime/src/script.sh"\n'
            'owner = "root:wheel"\n'
            'mode = "0755"\n'
            'description = "synthetic script"\n'
            'source_refs = ["spec:docs/ARCHITECTURE.md#6.2", "evidence:2026-12-29-runtime"]\n'
            '[[entry]]\n'
            'id = "tz"\n'
            'kind = "symlink"\n'
            'target = "/private/var/db/timezone/localtime"\n'
            'link_target = "/var/db/timezone/zoneinfo/Asia/Shanghai"\n'
            'owner = "root:wheel"\n'
        )
        rc1, out1, err1, o1 = self.fx.build("out1", overlay=overlay)
        rc2, out2, err2, o2 = self.fx.build("out2", overlay=overlay)
        self.assertEqual(rc1, 0, msg=err1)
        self.assertEqual(rc2, 0, msg=err2)
        self.assertEqual(_sha256((o1 / "manifest.json").read_bytes()), _sha256((o2 / "manifest.json").read_bytes()))
        self.assertEqual(_sha256((o1 / "runtime.tar").read_bytes()), _sha256((o2 / "runtime.tar").read_bytes()))
        manifest = json.loads((o1 / "manifest.json").read_text(encoding="utf-8"))
        by_id = {e["id"]: e for e in manifest["entries"]}
        self.assertEqual(
            by_id["script"]["source_refs"],
            ["spec:docs/ARCHITECTURE.md#6.2", "evidence:2026-12-29-runtime"],
        )
        self.assertEqual(by_id["script"]["mode"], "0755")
        self.assertEqual(by_id["script"]["owner"], "root:wheel")
        self.assertNotIn("_content", by_id["script"])
        self.assertEqual(by_id["tz"]["link_target"], "/var/db/timezone/zoneinfo/Asia/Shanghai")
        with tarfile.open(o1 / "runtime.tar", "r") as tar:
            members = tar.getmembers()
            self.assertEqual(
                [m.name for m in members],
                [
                    "payload/usr/local/libexec/raphael-script",
                    "manifest.json",
                ],
            )
            for member in members:
                self.assertEqual(member.mtime, 0)
                self.assertEqual(member.uid, 0)
                self.assertEqual(member.gid, 0)
                self.assertEqual(member.uname, "")
                self.assertEqual(member.gname, "")
                self.assertEqual(member.mode, 0o644)

    def test_macho_sign_with_fake_ldid_and_entitlements(self) -> None:
        overlay = self.fx.write_overlay(
            'schema_version = 1\n'
            '[[entry]]\n'
            'id = "signed"\n'
            'kind = "file-replace"\n'
            'target = "/usr/local/libexec/signed-bin"\n'
            'source = "runtime/src/macho.bin"\n'
            'owner = "root:wheel"\n'
            'mode = "0755"\n'
            '[entry.sign]\n'
            'flags = "-Cadhoc"\n'
            'entitlements = "runtime/entitlements.plist"\n'
        )
        rc1, _, err1, o1 = self.fx.build(
            "signed1", overlay=overlay, extra_args=["--ldid", str(self.fx.fake_ldid)]
        )
        rc2, _, err2, o2 = self.fx.build(
            "signed2", overlay=overlay, extra_args=["--ldid", str(self.fx.fake_ldid)]
        )
        self.assertEqual(rc1, 0, msg=err1)
        self.assertEqual(rc2, 0, msg=err2)
        self.assertEqual(_sha256((o1 / "runtime.tar").read_bytes()), _sha256((o2 / "runtime.tar").read_bytes()))
        payload = (o1 / "payload" / "usr" / "local" / "libexec" / "signed-bin").read_bytes()
        self.assertTrue(payload.endswith(b"|signed-Cadhoc|ents"))
        self.assertEqual(
            (self.root / "runtime" / "src" / "macho.bin").read_bytes(),
            b"\xcf\xfa\xed\xfe" + b"\x00" * 32,
            "source Mach-O must not be mutated in place",
        )
        manifest = json.loads((o1 / "manifest.json").read_text(encoding="utf-8"))
        sig = manifest["entries"][0]["signature"]
        self.assertEqual(sig["type"], "ldid-adhoc")
        self.assertEqual(sig["flags"], ["-Cadhoc"])
        self.assertEqual(sig["signed_sha256"], _sha256(payload))
        self.assertEqual(sig["source_sha256"], _sha256(b"\xcf\xfa\xed\xfe" + b"\x00" * 32))
        self.assertEqual(sig["entitlements"]["path"], "runtime/entitlements.plist")
        self.assertEqual(
            sig["entitlements"]["sha256"],
            _sha256((self.root / "runtime" / "entitlements.plist").read_bytes()),
        )

    def test_macho_sign_negative_cases(self) -> None:
        unsigned_macho = (
            'schema_version = 1\n'
            '[[entry]]\nid = "m"\nkind = "file-replace"\n'
            'target = "/usr/local/libexec/m"\nsource = "runtime/src/macho.bin"\n'
            'owner = "root:wheel"\nmode = "0755"\n'
        )
        self._expect_fail(unsigned_macho, needle="requires sign", name="macho-unsigned.toml")

        wrong_flags = (
            unsigned_macho
            + '[entry.sign]\nflags = ["-Cadhoc", "-M"]\n'
        )
        self._expect_fail(wrong_flags, needle="sign.flags", name="macho-flags.toml")

        script_signed = (
            'schema_version = 1\n'
            '[[entry]]\nid = "s"\nkind = "file-replace"\n'
            'target = "/usr/local/libexec/s"\nsource = "runtime/src/script.sh"\n'
            'owner = "root:wheel"\nmode = "0755"\n'
            '[entry.sign]\nflags = "-Cadhoc"\n'
        )
        self._expect_fail(script_signed, needle="only valid for Mach-O", name="script-signed.toml")

        missing_ldid_overlay = (
            unsigned_macho + '[entry.sign]\nflags = "-Cadhoc"\n'
        )
        overlay = self.fx.write_overlay(missing_ldid_overlay, "macho-missing-ldid.toml")
        env = dict(os.environ)
        env["PATH"] = "/nonexistent-path"
        rc, stdout, stderr, out = self.fx.build(
            "out-missing-ldid", overlay=overlay, env=env
        )
        self.assertEqual(rc, 1, msg=f"stdout={stdout}\nstderr={stderr}")
        self.assertIn("ldid was not found", stderr)
        self.assertFalse(out.exists())

        bad_ents = (
            unsigned_macho
            + '[entry.sign]\nflags = "-Cadhoc"\nentitlements = "runtime/entitlements.plist"\n'
        )
        overlay = self.fx.write_overlay(bad_ents, "macho-bad-ents.toml")
        (self.root / "runtime" / "entitlements.plist").write_text("not a plist", encoding="utf-8")
        rc, _, stderr, out = self.fx.build(
            "out-bad-ents", overlay=overlay, extra_args=["--ldid", str(self.fx.fake_ldid)]
        )
        self.assertEqual(rc, 1)
        self.assertIn("not a valid plist", stderr)
        self.assertFalse(out.exists())

        # Failing ldid tool must fail the build rather than silently keep unsigned bytes.
        failing_ldid = self.root / "failing-ldid"
        failing_ldid.write_text("#!/bin/sh\necho boom >&2\nexit 7\n", encoding="utf-8")
        os.chmod(failing_ldid, 0o755)
        overlay = self.fx.write_overlay(
            unsigned_macho + '[entry.sign]\nflags = "-Cadhoc"\n', "macho-fail-ldid.toml"
        )
        rc, _, stderr, out = self.fx.build(
            "out-fail-ldid", overlay=overlay, extra_args=["--ldid", str(failing_ldid)]
        )
        self.assertEqual(rc, 1)
        self.assertIn("ldid -Cadhoc failed", stderr)
        self.assertFalse(out.exists())

    # -- service-policy --------------------------------------------------------

    def test_service_policy_generates_deterministic_fragment(self) -> None:
        overlay = self.fx.write_overlay(
            'schema_version = 1\n'
            '[[entry]]\n'
            'id = "launchd-policy"\n'
            'kind = "service-policy"\n'
            'target = "/System/Library/xpc/launchd.plist"\n'
            'owner = "root:wheel"\n'
            'mode = "0644"\n'
            '[[entry.services]]\n'
            'label = "com.apple.zeta"\n'
            'enabled = true\n'
            '[[entry.services]]\n'
            'label = "com.apple.alpha"\n'
            'enabled = false\n'
            'visible = false\n'
        )
        rc1, _, err1, o1 = self.fx.build("sp1", overlay=overlay)
        rc2, _, err2, o2 = self.fx.build("sp2", overlay=overlay)
        self.assertEqual(rc1, 0, msg=err1)
        self.assertEqual(rc2, 0, msg=err2)
        self.assertEqual(_sha256((o1 / "runtime.tar").read_bytes()), _sha256((o2 / "runtime.tar").read_bytes()))
        manifest = json.loads((o1 / "manifest.json").read_text(encoding="utf-8"))
        entry = manifest["entries"][0]
        self.assertEqual(
            entry["services"],
            [
                {"label": "com.apple.alpha", "enabled": False, "visible": False},
                {"label": "com.apple.zeta", "enabled": True, "visible": True},
            ],
        )
        self.assertEqual(entry["policy_format"], "service-policy-v1")
        generated = entry["generated"]
        self.assertEqual(generated["payload_path"], "payload/generated/launchd-policy.plist")
        gen_bytes = (o1 / "payload" / "generated" / "launchd-policy.plist").read_bytes()
        self.assertEqual(_sha256(gen_bytes), generated["sha256"])
        parsed = plistlib.loads(gen_bytes)
        self.assertEqual(
            parsed,
            {
                "com.apple.alpha": {"Disabled": True, "Hidden": True},
                "com.apple.zeta": {"Disabled": False, "Hidden": False},
            },
        )
        with tarfile.open(o1 / "runtime.tar", "r") as tar:
            self.assertIn("payload/generated/launchd-policy.plist", tar.getnames())

    def test_service_policy_negative_cases(self) -> None:
        base = (
            'schema_version = 1\n'
            '[[entry]]\nid = "sp"\nkind = "service-policy"\n'
            'target = "/System/Library/xpc/launchd.plist"\n'
        )
        self._expect_fail(base + "services = []\n", needle="services", name="sp-empty.toml")
        self._expect_fail(
            base
            + '[[entry.services]]\nlabel = "com.apple.a"\nenabled = "yes"\n',
            needle="enabled must be a boolean",
            name="sp-bad-bool.toml",
        )
        self._expect_fail(
            base
            + '[[entry.services]]\nlabel = "com.apple.a"\nenabled = true\n'
            + '[[entry.services]]\nlabel = "com.apple.a"\nenabled = false\n',
            needle="duplicate service label",
            name="sp-dup.toml",
        )
        self._expect_fail(
            base
            + '[[entry.services]]\nlabel = "com.apple.a"\nenabled = true\n'
            + 'extra = 1\n',
            needle="unknown key",
            name="sp-extra.toml",
        )
        self._expect_fail(
            'schema_version = 1\n[[entry]]\nid = "sp"\nkind = "service-policy"\n'
            'target = "/tmp/not-plist"\n[[entry.services]]\nlabel = "com.apple.a"\n'
            'enabled = true\n',
            needle="must end with .plist",
            name="sp-target.toml",
        )

    # -- plist-edit ------------------------------------------------------------

    def test_plist_edit_typed_sorted_ops_deterministic(self) -> None:
        overlay = self.fx.write_overlay(
            'schema_version = 1\n'
            '[[entry]]\n'
            'id = "disabled"\n'
            'kind = "plist-edit"\n'
            'target = "/private/var/db/com.apple.xpc.launchd/disabled.plist"\n'
            'owner = "root:wheel"\n'
            'mode = "0600"\n'
            '[[entry.set]]\n'
            'path = ["com.apple.zzz", "enabled"]\n'
            'value = true\n'
            '[[entry.set]]\n'
            'path = ["com.apple.aaa"]\n'
            'value = 7\n'
            '[[entry.set]]\n'
            'path = ["com.apple.bbb"]\n'
            'value = ["x", 1.5, false]\n'
            '[[entry.set]]\n'
            'path = ["com.apple.ccc"]\n'
            'value = { nested = "value" }\n'
            '[[entry.delete]]\n'
            'path = ["com.apple.old"]\n'
        )
        rc1, _, err1, o1 = self.fx.build("pe1", overlay=overlay)
        rc2, _, err2, o2 = self.fx.build("pe2", overlay=overlay)
        self.assertEqual(rc1, 0, msg=err1)
        self.assertEqual(rc2, 0, msg=err2)
        self.assertEqual(_sha256((o1 / "runtime.tar").read_bytes()), _sha256((o2 / "runtime.tar").read_bytes()))
        manifest = json.loads((o1 / "manifest.json").read_text(encoding="utf-8"))
        entry = manifest["entries"][0]
        self.assertEqual(entry["plist_format"], "binary")
        self.assertEqual(
            entry["set"],
            [
                {"path": ["com.apple.aaa"], "value": 7},
                {"path": ["com.apple.bbb"], "value": ["x", 1.5, False]},
                {"path": ["com.apple.ccc"], "value": {"nested": "value"}},
                {"path": ["com.apple.zzz", "enabled"], "value": True},
            ],
        )
        self.assertEqual(entry["delete"], [{"path": ["com.apple.old"]}])
        with tarfile.open(o1 / "runtime.tar", "r") as tar:
            self.assertEqual(tar.getnames(), ["manifest.json"])

    def test_plist_edit_negative_cases(self) -> None:
        base = (
            'schema_version = 1\n'
            '[[entry]]\nid = "pe"\nkind = "plist-edit"\n'
            'target = "/private/var/db/test.plist"\n'
        )
        self._expect_fail(base, needle="at least one", name="pe-empty.toml")
        self._expect_fail(
            base
            + '[[entry.set]]\npath = ["a"]\nvalue = true\n'
            + '[[entry.delete]]\npath = ["a"]\n',
            needle="overlapping",
            name="pe-overlap.toml",
        )
        self._expect_fail(
            base
            + '[[entry.set]]\npath = ["a"]\nvalue = true\n'
            + '[[entry.set]]\npath = ["a", "b"]\nvalue = 1\n',
            needle="overlapping",
            name="pe-prefix.toml",
        )
        self._expect_fail(
            base + '[[entry.set]]\npath = []\nvalue = true\n',
            needle="path must be a non-empty list",
            name="pe-path.toml",
        )
        self._expect_fail(
            base + '[[entry.set]]\npath = ["when"]\nvalue = 1979-05-27T07:32:00Z\n',
            needle="unsupported plist value type",
            name="pe-datetime.toml",
        )
        self._expect_fail(
            base + '[[entry.set]]\npath = ["f"]\nvalue = inf\n',
            needle="float must be finite",
            name="pe-inf.toml",
        )
        self._expect_fail(
            base
            + '[[entry.set]]\npath = ["a"]\nvalue = true\n'
            + '[[entry.delete]]\npath = ["b"]\nextra = 1\n',
            needle="unknown key",
            name="pe-extra.toml",
        )

    # -- firmware-stage --------------------------------------------------------

    def test_firmware_stage_build_private_values_not_leaked(self) -> None:
        self.fx.add_firmware_fixture()
        overlay = self.fx.write_overlay(
            'schema_version = 1\n'
            '[[entry]]\n'
            'id = "firmware"\n'
            'kind = "firmware-stage"\n'
            'group = ["wifi"]\n'
        )
        rc1, stdout1, stderr1, o1 = self.fx.build("fw1", overlay=overlay)
        rc2, stdout2, stderr2, o2 = self.fx.build("fw2", overlay=overlay)
        self.assertEqual(rc1, 0, msg=f"{stdout1}\n{stderr1}")
        self.assertEqual(rc2, 0, msg=f"{stdout2}\n{stderr2}")
        self.assertEqual(_sha256((o1 / "runtime.tar").read_bytes()), _sha256((o2 / "runtime.tar").read_bytes()))
        manifest_bytes = (o1 / "manifest.json").read_bytes()
        manifest = json.loads(manifest_bytes.decode("utf-8"))
        self.assertNotIn(b"inputs/synthetic-wifi/wlan.bin", manifest_bytes)
        self.assertNotIn(b"firmware.lock.toml", manifest_bytes)
        entry = manifest["entries"][0]
        self.assertEqual(entry["groups"], ["wifi"])
        self.assertEqual(len(entry["files"]), 1)
        fentry = entry["files"][0]
        self.assertEqual(fentry["target"], "/usr/local/share/firmware/wifi/wlan.bin")
        self.assertEqual(fentry["group"], "wifi")
        self.assertEqual(fentry["sha256"], _sha256(b"SYNTHETIC-WIFI-FIRMWARE"))
        self.assertEqual(fentry["mode"], "0644")
        self.assertEqual(fentry["owner"], "root:wheel")
        self.assertEqual(fentry["payload_path"], "payload/usr/local/share/firmware/wifi/wlan.bin")
        self.assertEqual(
            (o1 / "payload" / "usr" / "local" / "share" / "firmware" / "wifi" / "wlan.bin").read_bytes(),
            b"SYNTHETIC-WIFI-FIRMWARE",
        )
        self.assertEqual(manifest["firmware_rules_sha256"], _sha256((self.root / "boards/raphael/firmware.toml").read_bytes()))
        with tarfile.open(o1 / "runtime.tar", "r") as tar:
            manifest_in_tar = tar.extractfile("manifest.json").read()
            self.assertNotIn(b"inputs/synthetic-wifi", manifest_in_tar)

    def test_firmware_stage_negative_cases(self) -> None:
        self.fx.add_firmware_fixture()
        base = (
            'schema_version = 1\n'
            '[[entry]]\nid = "fw"\nkind = "firmware-stage"\n'
        )
        self._expect_fail(base + 'group = ["bogus"]\n', needle="not declared", name="fw-group.toml")
        self._expect_fail(base + 'group = ["adsp"]\n', needle="not declared", name="fw-adsp.toml")
        self._expect_fail(
            'schema_version = 1\n'
            '[[entry]]\nid = "fw"\nkind = "firmware-stage"\n'
            'group = ["wifi"]\ntarget = "/tmp/x"\n',
            needle="unknown key",
            name="fw-target.toml",
        )

        # Remove lock: must fail clearly and not print private paths.
        lock = self.root / "boards" / "raphael" / "firmware.lock.toml"
        lock_saved = lock.read_bytes()
        lock.unlink()
        stderr = self._expect_fail(
            base + 'group = ["wifi"]\n', needle="missing local firmware lock", name="fw-nolock.toml"
        )
        self.assertNotIn("inputs/synthetic", stderr)
        lock.write_bytes(lock_saved)

        # Group declared in rules but absent in lock.
        lock.write_text(
            "schema_version = 1\n"
            "[[file]]\n"
            'group = "bt"\n'
            'path = "inputs/synthetic-bt/bt.bin"\n'
            f"size = {len(b'SYNTHETIC-BT-FIRMWARE')}\n"
            f'sha256 = "{_sha256(b"SYNTHETIC-BT-FIRMWARE")}"\n',
            encoding="utf-8",
        )
        self._expect_fail(
            base + 'group = ["wifi"]\n', needle="no local firmware lock entries", name="fw-emptygroup.toml"
        )

        # Undeclared group inside lock must be rejected even when not requested.
        lock.write_text(
            lock_saved.decode("utf-8")
            + "[[file]]\n"
            'group = "mystery"\n'
            'path = "inputs/synthetic-wifi/wlan.bin"\n'
            f"size = {len(b'SYNTHETIC-WIFI-FIRMWARE')}\n"
            f'sha256 = "{_sha256(b"SYNTHETIC-WIFI-FIRMWARE")}"\n',
            encoding="utf-8",
        )
        self._expect_fail(
            base + 'group = ["wifi"]\n', needle="undeclared group", name="fw-lockgroup.toml"
        )

        # Tampered firmware content: error must not leak source path or digest.
        lock.write_text(lock_saved.decode("utf-8"), encoding="utf-8")
        tampered = b"X" * len(b"SYNTHETIC-WIFI-FIRMWARE")
        (self.root / "inputs" / "synthetic-wifi" / "wlan.bin").write_bytes(tampered)
        stderr = self._expect_fail(
            base + 'group = ["wifi"]\n', needle="sha256 mismatch", name="fw-tamper.toml"
        )
        self.assertNotIn("inputs/synthetic-wifi", stderr)
        self.assertNotIn(_sha256(b"SYNTHETIC-WIFI-FIRMWARE"), stderr)
        self.assertNotIn(_sha256(tampered), stderr)

        # Size mismatch.
        (self.root / "inputs" / "synthetic-wifi" / "wlan.bin").write_bytes(b"short")
        self._expect_fail(
            base + 'group = ["wifi"]\n', needle="size mismatch", name="fw-size.toml"
        )
        (self.root / "inputs" / "synthetic-wifi" / "wlan.bin").write_bytes(b"SYNTHETIC-WIFI-FIRMWARE")

        # Lock path traversal.
        lock.write_text(
            "schema_version = 1\n"
            "[[file]]\n"
            'group = "wifi"\n'
            'path = "../outside.bin"\n'
            "size = 1\n"
            f'sha256 = "{"0" * 64}"\n',
            encoding="utf-8",
        )
        self._expect_fail(
            base + 'group = ["wifi"]\n', needle="escapes repository", name="fw-lockpath.toml"
        )

        # Duplicate staged target from two lock entries with same basename.
        subdir = self.root / "inputs" / "synthetic-wifi" / "dup"
        subdir.mkdir()
        (subdir / "wlan.bin").write_bytes(b"SYNTHETIC-WIFI-FIRMWARE")
        lock.write_text(
            lock_saved.decode("utf-8")
            + "[[file]]\n"
            'group = "wifi"\n'
            'path = "inputs/synthetic-wifi/dup/wlan.bin"\n'
            f"size = {len(b'SYNTHETIC-WIFI-FIRMWARE')}\n"
            f'sha256 = "{_sha256(b"SYNTHETIC-WIFI-FIRMWARE")}"\n',
            encoding="utf-8",
        )
        self._expect_fail(
            base + 'group = ["wifi"]\n', needle="duplicate target", name="fw-duptarget.toml"
        )

        # Rules with traversal destination / malformed schema.
        rules = self.root / "boards" / "raphael" / "firmware.toml"
        rules_saved = rules.read_bytes()
        rules.write_text(
            "schema_version = 1\n[groups.wifi]\n"
            'destination = "/usr/../etc"\nmode = "0644"\nowner = "root:wheel"\n',
            encoding="utf-8",
        )
        self._expect_fail(
            base + 'group = ["wifi"]\n', needle="normalized absolute path", name="fw-rules-traversal.toml"
        )
        rules.write_bytes(rules_saved)

    def test_cross_kind_target_collision_with_firmware_and_file_replace(self) -> None:
        self.fx.add_firmware_fixture()
        overlay_text = (
            'schema_version = 1\n'
            '[[entry]]\n'
            'id = "fw"\n'
            'kind = "firmware-stage"\n'
            'group = ["wifi"]\n'
            '[[entry]]\n'
            'id = "conflict"\n'
            'kind = "file-replace"\n'
            'target = "/usr/local/share/firmware/wifi/wlan.bin"\n'
            'source = "runtime/src/payload.txt"\n'
            'owner = "root:wheel"\n'
            'mode = "0644"\n'
        )
        self._expect_fail(overlay_text, needle="duplicate target", name="fw-collision.toml")

    # -- schema / path safety --------------------------------------------------

    def test_schema_and_path_safety_rejections(self) -> None:
        cases: list[tuple[str, str, str]] = [
            (
                "traversal-target",
                'schema_version = 1\n[[entry]]\nid = "x"\nkind = "symlink"\n'
                'target = "/a/../b"\nlink_target = "/c"\nowner = "root:wheel"\n',
                "normalized absolute path",
            ),
            (
                "backup-target",
                'schema_version = 1\n[[entry]]\nid = "x"\nkind = "symlink"\n'
                'target = "/private/var/tmp/raphael-overlay-backup/0.1.0/x"\n'
                'link_target = "/c"\nowner = "root:wheel"\n',
                "backup directory",
            ),
            (
                "temp-suffix-target",
                'schema_version = 1\n[[entry]]\nid = "x"\nkind = "symlink"\n'
                'target = "/tmp/x.raphael-overlay-tmp"\nlink_target = "/c"\nowner = "root:wheel"\n',
                "reserved temporary suffix",
            ),
            (
                "duplicate-target",
                'schema_version = 1\n[[entry]]\nid = "a"\nkind = "symlink"\n'
                'target = "/same"\nlink_target = "/c"\nowner = "root:wheel"\n'
                '[[entry]]\nid = "b"\nkind = "symlink"\n'
                'target = "/same"\nlink_target = "/d"\nowner = "root:wheel"\n',
                "duplicate target",
            ),
            (
                "unknown-kind",
                'schema_version = 1\n[[entry]]\nid = "x"\nkind = "bogus"\n'
                'target = "/a"\nowner = "root:wheel"\n',
                "unknown kind",
            ),
            (
                "unknown-top-key",
                'schema_version = 1\nextra = 1\n',
                "unknown key",
            ),
            (
                "unknown-entry-key",
                'schema_version = 1\n[[entry]]\nid = "x"\nkind = "symlink"\n'
                'target = "/a"\nlink_target = "/c"\nowner = "root:wheel"\nbogus = 1\n',
                "unknown key",
            ),
            (
                "bad-owner",
                'schema_version = 1\n[[entry]]\nid = "x"\nkind = "symlink"\n'
                'target = "/a"\nlink_target = "/c"\nowner = "root"\n',
                "user:group",
            ),
            (
                "bad-mode-special",
                'schema_version = 1\n[[entry]]\nid = "x"\nkind = "file-replace"\n'
                'target = "/a"\nsource = "runtime/src/script.sh"\nowner = "root:wheel"\n'
                'mode = "4755"\n',
                "mode must be regular permission bits",
            ),
            (
                "bad-id",
                'schema_version = 1\n[[entry]]\nid = "../x"\nkind = "symlink"\n'
                'target = "/a"\nlink_target = "/c"\nowner = "root:wheel"\n',
                "safe non-empty identifier",
            ),
            (
                "source-traversal",
                'schema_version = 1\n[[entry]]\nid = "x"\nkind = "file-replace"\n'
                'target = "/a"\nsource = "../outside"\nowner = "root:wheel"\nmode = "0644"\n',
                "must stay inside repository",
            ),
            (
                "source-private-inputs",
                'schema_version = 1\n[[entry]]\nid = "x"\nkind = "file-replace"\n'
                'target = "/a"\nsource = "inputs/synthetic-wifi/wlan.bin"\nowner = "root:wheel"\n'
                'mode = "0644"\n',
                "public repository files only",
            ),
            (
                "source-private-lock",
                'schema_version = 1\n[[entry]]\nid = "x"\nkind = "file-replace"\n'
                'target = "/a"\nsource = "boards/raphael/firmware.lock.toml"\nowner = "root:wheel"\n'
                'mode = "0644"\n',
                "public repository files only",
            ),
            (
                "symlink-dotdot",
                'schema_version = 1\n[[entry]]\nid = "x"\nkind = "symlink"\n'
                'target = "/a"\nlink_target = "../outside"\nowner = "root:wheel"\n',
                "must not contain '.' or '..'",
            ),
            (
                "duplicate-id",
                'schema_version = 1\n[[entry]]\nid = "x"\nkind = "symlink"\n'
                'target = "/a"\nlink_target = "/c"\nowner = "root:wheel"\n'
                '[[entry]]\nid = "x"\nkind = "symlink"\n'
                'target = "/b"\nlink_target = "/c"\nowner = "root:wheel"\n',
                "duplicate id",
            ),
        ]
        for name, text, needle in cases:
            self._expect_fail(text, needle=needle, name=f"{name}.toml")

    # -- tools/build runtime ---------------------------------------------------

    def test_tools_build_runtime_help_and_override(self) -> None:
        rc, stdout, stderr = _run([sys.executable, str(TOOLS_BUILD), "runtime", "--help"])
        self.assertEqual(rc, 0, msg=stderr)
        flat = " ".join(stdout.split())
        for marker in (
            "file-replace",
            "symlink",
            "service-policy",
            "plist-edit",
            "firmware-stage",
            "--overlay",
            "never connects to a device",
        ):
            self.assertIn(marker, flat)

        overlay = self.fx.write_overlay(
            'schema_version = 1\n'
            '[[entry]]\nid = "p"\nkind = "file-replace"\n'
            'target = "/usr/local/libexec/p"\nsource = "runtime/src/payload.txt"\n'
            'owner = "root:wheel"\nmode = "0644"\n',
            "override.toml",
        )
        out = self.root / "tools-out"
        rc, stdout, stderr = _run(
            [
                sys.executable,
                str(TOOLS_BUILD),
                "runtime",
                "--root",
                str(self.root),
                "--version",
                "0.1.0",
                "--overlay",
                str(overlay),
                "--output",
                str(out),
            ]
        )
        self.assertEqual(rc, 0, msg=f"{stdout}\n{stderr}")
        rc, _, err, direct = self.fx.build("direct-out", overlay=overlay)
        self.assertEqual(rc, 0, msg=err)
        self.assertEqual(
            _sha256((out / "runtime.tar").read_bytes()),
            _sha256((direct / "runtime.tar").read_bytes()),
        )
        self.assertEqual(
            _sha256((out / "manifest.json").read_bytes()),
            _sha256((direct / "manifest.json").read_bytes()),
        )

    def test_tools_build_runtime_repository_overlay_requires_private_lock(self) -> None:
        # T-M2-13: the real overlay stages firmware groups and must fail clearly
        # when the gitignored local firmware lock is absent (host tests build
        # the real overlay with a synthetic fixture lock elsewhere).
        repo = self.root / "repo-copy"
        shutil.copytree(
            ROOT / "runtime",
            repo / "runtime",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        (repo / "boards" / "raphael").mkdir(parents=True)
        shutil.copy2(
            ROOT / "boards" / "raphael" / "firmware.toml",
            repo / "boards" / "raphael" / "firmware.toml",
        )
        (repo / "VERSION").write_text("0.1.0\n", encoding="utf-8")
        out = self.root / "repo-out"
        rc, stdout, stderr = _run(
            [
                sys.executable,
                str(TOOLS_BUILD),
                "runtime",
                "--root",
                str(repo),
                "--version",
                "0.1.0",
                "--output",
                str(out),
            ]
        )
        self.assertEqual(rc, 1, msg=f"{stdout}\n{stderr}")
        self.assertIn("missing local firmware lock", stderr)
        self.assertFalse(out.exists())

    # -- firmware.toml check ---------------------------------------------------

    def test_firmware_rules_validation(self) -> None:
        self.assertEqual(check_mod.validate_firmware_rules(ROOT), [])
        good = (
            "schema_version = 1\n[groups.wifi]\n"
            'destination = "/usr/local/share/firmware/wifi"\n'
            'mode = "0644"\nowner = "root:wheel"\n'
        )
        cases = {
            "missing": None,
            "bad-schema": "schema_version = 2\n[groups.wifi]\n"
            'destination = "/x"\nmode = "0644"\nowner = "root:wheel"\n',
            "no-groups": "schema_version = 1\n",
            "bad-group-name": "schema_version = 1\n[groups.Wifi]\n"
            'destination = "/x"\nmode = "0644"\nowner = "root:wheel"\n',
            "relative-dest": "schema_version = 1\n[groups.wifi]\n"
            'destination = "relative/path"\nmode = "0644"\nowner = "root:wheel"\n',
            "traversal-dest": "schema_version = 1\n[groups.wifi]\n"
            'destination = "/usr/../etc"\nmode = "0644"\nowner = "root:wheel"\n',
            "backup-dest": "schema_version = 1\n[groups.wifi]\n"
            'destination = "/private/var/tmp/raphael-overlay-backup/x"\n'
            'mode = "0644"\nowner = "root:wheel"\n',
            "bad-mode": "schema_version = 1\n[groups.wifi]\n"
            'destination = "/x"\nmode = "0999"\nowner = "root:wheel"\n',
            "bad-owner": "schema_version = 1\n[groups.wifi]\n"
            'destination = "/x"\nmode = "0644"\nowner = "root"\n',
            "extra-key": "schema_version = 1\n[groups.wifi]\n"
            'destination = "/x"\nmode = "0644"\nowner = "root:wheel"\nextra = 1\n',
            "unknown-top": good + "extra = 1\n",
        }
        for name, text in cases.items():
            root = self.root / f"rules-{name}"
            rules = root / "boards" / "raphael" / "firmware.toml"
            rules.parent.mkdir(parents=True)
            if text is not None:
                rules.write_text(text, encoding="utf-8")
            errors = check_mod.validate_firmware_rules(root)
            self.assertTrue(errors, msg=f"case {name} must fail validation")
        # Valid fixture passes.
        root = self.root / "rules-good"
        rules = root / "boards" / "raphael" / "firmware.toml"
        rules.parent.mkdir(parents=True)
        rules.write_text(good, encoding="utf-8")
        self.assertEqual(check_mod.validate_firmware_rules(root), [])

    # -- mutation tests --------------------------------------------------------

    def _build_with_mutated_source(
        self, old: str, new: str, overlay_text: str, out_name: str
    ) -> tuple[int, str, str]:
        mutable = self.root / f"mutated-{out_name}"
        shutil.copytree(self.root / "runtime", mutable / "runtime")
        for name in ("boards", "inputs"):
            source = self.root / name
            if source.exists():
                shutil.copytree(source, mutable / name)
        (mutable / "VERSION").write_text("0.1.0\n", encoding="utf-8")
        path = mutable / "runtime" / "build.py"
        text = path.read_text(encoding="utf-8")
        self.assertIn(old, text)
        self.assertEqual(text.count(old), 1, msg=f"mutation anchor must be unique: {old!r}")
        path.write_text(text.replace(old, new, 1), encoding="utf-8")
        overlay = mutable / "runtime" / "mutated.toml"
        overlay.write_text(overlay_text, encoding="utf-8")
        rc, stdout, stderr = _run(
            [
                sys.executable,
                str(path),
                "build",
                "--root",
                str(mutable),
                "--version",
                "0.1.0",
                "--overlay",
                str(overlay),
                "--output",
                str(mutable / "out"),
            ]
        )
        return rc, stdout, stderr

    def test_build_guard_mutations_are_caught(self) -> None:
        backup_overlay = (
            'schema_version = 1\n[[entry]]\nid = "x"\nkind = "symlink"\n'
            'target = "/private/var/tmp/raphael-overlay-backup/0.1.0/x"\n'
            'link_target = "/c"\nowner = "root:wheel"\n'
        )
        # Baseline: original guard rejects the backup-root target.
        stderr = self._expect_fail(
            backup_overlay, needle="backup directory", name="mutation-backup.toml"
        )
        self.assertIn("backup directory", stderr)
        rc, _, err = self._build_with_mutated_source(
            '    if value == BACKUP_ROOT or value.startswith(BACKUP_ROOT + "/"):\n'
            '        raise RuntimeBuildError(\n'
            '            f"{where}: target must not be inside the overlay backup directory"\n'
            '        )\n',
            "    if False:\n        pass\n",
            backup_overlay,
            "backup",
        )
        self.assertEqual(rc, 0, msg=f"mutated backup guard should accept invalid target: {err}")

        # Firmware sha256 verification guard: mutated build accepts tampered bytes.
        self.fx.add_firmware_fixture()
        fw_overlay = (
            'schema_version = 1\n[[entry]]\nid = "fw"\nkind = "firmware-stage"\n'
            'group = ["wifi"]\n'
        )
        tampered = b"X" * len(b"SYNTHETIC-WIFI-FIRMWARE")
        (self.root / "inputs" / "synthetic-wifi" / "wlan.bin").write_bytes(tampered)
        self._expect_fail(fw_overlay, needle="sha256 mismatch", name="mutation-fw.toml")
        rc, _, err = self._build_with_mutated_source(
            '        if _sha256_bytes(data) != lock_entry["sha256"]:\n'
            '            raise RuntimeBuildError(\n'
            '                f"{where}: locked firmware sha256 mismatch for group {group!r} "\n'
            '                f"(entry {index})"\n'
            '            )\n',
            "        if False:\n            pass\n",
            fw_overlay,
            "fwsha",
        )
        self.assertEqual(rc, 0, msg=f"mutated hash guard should accept tampered firmware: {err}")


if __name__ == "__main__":
    unittest.main()
