# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host tests for image/firstboot.py (synthetic root without privileges).

These tests catch:
  - unsupported/duplicate/unsafe firstboot paths, missing source rationale,
    invalid char-device numbers or symlink targets;
  - directory/symlink/device-node creation order and ownership/mode calls;
  - silent overwrite of an existing wrong-type entry or wrong symlink target;
  - non-idempotent re-application of directory/symlink entries.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIRSTBOOT = ROOT / "image" / "firstboot.py"


def _load(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


firstboot = _load("raphael_image_firstboot_tests", FIRSTBOOT)


class FirstbootTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "root"
        self.root.mkdir()
        self.chown_calls: list[tuple[str, int, int]] = []
        self.chmod_calls: list[tuple[str, int]] = []

    def _hooks(self):
        def chown(path, uid, gid):
            self.chown_calls.append((path, uid, gid))

        def chmod(path, mode):
            self.chmod_calls.append((path, mode))

        return chown, chmod

    def test_default_plan_entries_valid_and_deterministic(self) -> None:
        plan = firstboot.plan_summary()
        self.assertEqual(plan["schema_version"], 1)
        self.assertEqual(plan["entries"], len(firstboot.BASE_ENTRIES))
        self.assertEqual(
            plan["entries"],
            plan["directories"] + plan["symlinks"] + plan["device_nodes"],
        )
        self.assertGreaterEqual(plan["device_nodes"], 4)
        self.assertEqual(plan, firstboot.plan_summary())
        self.assertIn("dev/null", plan["paths"])
        self.assertIn("private/var/mobile", plan["paths"])
        self.assertEqual(firstboot.validate_entries(firstboot.BASE_ENTRIES), [])
        # Every entry has a traceable rationale.
        for entry in firstboot.BASE_ENTRIES:
            self.assertTrue(entry.source.startswith(("evidence:", "spec:", "pins/", "apple:", "linux:")))

    def test_apply_dirs_and_symlinks_idempotent(self) -> None:
        entries = tuple(e for e in firstboot.BASE_ENTRIES if e.kind != "char")
        chown, chmod = self._hooks()
        summary = firstboot.apply_firstboot(self.root, entries=entries, chown=chown, chmod=chmod)
        self.assertTrue(summary["ok"])
        self.assertEqual(summary["entries"], len(entries))
        self.assertEqual(summary["created"], len(entries))
        self.assertNotEqual(self.chown_calls, [])
        self.assertNotEqual(self.chmod_calls, [])
        self.assertTrue((self.root / "private/var/tmp").is_dir())
        self.assertEqual(os.readlink(self.root / "tmp"), "private/var/tmp")
        self.assertEqual(os.readlink(self.root / "var"), "private/var")
        self.assertEqual(os.readlink(self.root / "etc"), "private/etc")
        # uids/gids/modes recorded for key entries
        self.assertIn((str(self.root / "private/var/mobile"), 501, 501), self.chown_calls)
        self.assertIn((str(self.root / "private/var/tmp"), 0o1777), self.chmod_calls)
        self.assertIn((str(self.root / "private/var/root"), 0o750), self.chmod_calls)
        # Idempotent second apply: nothing created, all entries checked.
        summary2 = firstboot.apply_firstboot(self.root, entries=entries, chown=chown, chmod=chmod)
        self.assertEqual(summary2["created"], 0)
        self.assertEqual(summary2["checked"], len(entries))
        self.assertEqual(os.readlink(self.root / "tmp"), "private/var/tmp")

    def test_device_nodes_hooks_and_existing_mismatch_failures(self) -> None:
        char_entries = tuple(e for e in firstboot.BASE_ENTRIES if e.path.startswith("dev/"))
        calls: list[tuple[str, int, int]] = []
        chown, chmod = self._hooks()

        def fake_mknod(path, mode, device):
            calls.append((path, mode, device))

        firstboot.apply_firstboot(
            self.root,
            entries=char_entries,
            mknod=fake_mknod,
            chown=chown,
            chmod=chmod,
        )
        by_name = {Path(path).name: (mode, device) for path, mode, device in calls}
        self.assertEqual(by_name["console"], (stat.S_IFCHR | 0o622, os.makedev(0, 0)))
        self.assertEqual(by_name["tty"], (stat.S_IFCHR | 0o666, os.makedev(2, 0)))
        self.assertEqual(by_name["null"], (stat.S_IFCHR | 0o666, os.makedev(3, 2)))
        self.assertEqual(by_name["zero"], (stat.S_IFCHR | 0o666, os.makedev(3, 3)))
        # Existing regular file where a char device is expected must fail.
        bad = self.root / "bad-not-char"
        (bad / "dev").mkdir(parents=True)
        (bad / "dev/null").write_text("regular", encoding="utf-8")
        entry = firstboot.FirstbootEntry(
            "dev/null", "char", 0o666, 0, 0, "spec:test", major=3, minor=2
        )
        with self.assertRaises(firstboot.FirstbootError):
            firstboot.apply_firstboot(
                bad, entries=(entry,), mknod=fake_mknod, chown=chown, chmod=chmod
            )
        # Existing wrong symlink target is rejected, not overwritten.
        (self.root / "wronglink").symlink_to("somewhere")
        wrong = firstboot.FirstbootEntry(
            "wronglink", "symlink", 0o777, 0, 0, "spec:test", target="other"
        )
        with self.assertRaises(firstboot.FirstbootError):
            firstboot.apply_firstboot(
                self.root, entries=(wrong,), chown=chown, chmod=chmod
            )
        # Existing directory where symlink expected is rejected.
        (self.root / "dirlink").mkdir()
        dir_entry = firstboot.FirstbootEntry(
            "dirlink", "symlink", 0o777, 0, 0, "spec:test", target="other"
        )
        with self.assertRaises(firstboot.FirstbootError):
            firstboot.apply_firstboot(
                self.root, entries=(dir_entry,), chown=chown, chmod=chmod
            )

    def test_validation_rejects_bad_entries(self) -> None:
        good = firstboot.FirstbootEntry("dev", "dir", 0o755, 0, 0, "spec:test")
        cases = [
            firstboot.FirstbootEntry("../escape", "dir", 0o755, 0, 0, "spec:test"),
            firstboot.FirstbootEntry("/abs", "dir", 0o755, 0, 0, "spec:test"),
            firstboot.FirstbootEntry("x", "dir", 0o755, 0, 0, ""),
            firstboot.FirstbootEntry("x", "dir", 0o10000, 0, 0, "spec:test"),
            firstboot.FirstbootEntry("x", "dir", 0o755, -1, 0, "spec:test"),
            firstboot.FirstbootEntry("x", "dir", 0o755, 0, -1, "spec:test"),
            firstboot.FirstbootEntry("x", "link", 0o777, 0, 0, "spec:test"),
            firstboot.FirstbootEntry("x", "dir", 0o755, 0, 0, "spec:test", target="y"),
            firstboot.FirstbootEntry("x", "char", 0o600, 0, 0, "spec:test"),
            firstboot.FirstbootEntry("x", "char", 0o600, 0, 0, "spec:test", major=-1, minor=0),
            firstboot.FirstbootEntry("x", "dir", 0o755, 0, 0, "spec:test", major=1, minor=1),
        ]
        for index, bad in enumerate(cases):
            with self.subTest(index=index):
                errors = firstboot.validate_entries([bad])
                self.assertTrue(errors, f"entry index {index} should fail validation")
                with self.assertRaises(firstboot.FirstbootError):
                    firstboot.apply_firstboot(
                        self.root, entries=(bad,), chown=lambda *_: None, chmod=lambda *_: None
                    )
        # duplicate paths rejected
        self.assertTrue(
            firstboot.validate_entries([good, firstboot.FirstbootEntry("dev", "dir", 0o755, 0, 0, "spec:test")])
        )
        # missing root fails
        with self.assertRaises(firstboot.FirstbootError):
            firstboot.apply_firstboot(
                Path(self.tmp.name) / "missing",
                entries=(good,),
                chown=lambda *_: None,
                chmod=lambda *_: None,
            )

    def test_verify_boot_prerequisites_launchd_and_tmp_dir(self) -> None:
        (self.root / "sbin").mkdir(mode=0o755)
        launchd = self.root / "sbin" / "launchd"
        launchd.write_bytes(b"#!/bin/sh\n")
        launchd.chmod(0o755)
        (self.root / "private/var/tmp").mkdir(parents=True, mode=0o1777)
        (self.root / "private/var/tmp").chmod(0o1777)
        summary = firstboot.verify_boot_prerequisites(self.root)
        self.assertEqual(summary["boot_entry"], "sbin/launchd")
        self.assertEqual(summary["resolved"], "sbin/launchd")
        self.assertEqual(summary["tmp_mode"], "1777")
        self.assertIn("boot_info.init_program_source", summary["source"])
        self.assertEqual(summary, firstboot.verify_boot_prerequisites(self.root))

        # Symlink chain resolving inside the root is accepted (absolute and
        # relative targets are resolved relative to the mounted root).
        (self.root / "usr/libexec").mkdir(parents=True)
        real = self.root / "usr/libexec/launchd"
        real.write_bytes(b"#!/bin/sh\n")
        real.chmod(0o755)
        launchd.unlink()
        launchd.symlink_to("../usr/libexec/launchd")
        self.assertEqual(
            firstboot.verify_boot_prerequisites(self.root)["resolved"],
            "usr/libexec/launchd",
        )
        launchd.unlink()
        launchd.symlink_to("/usr/libexec/launchd")
        self.assertEqual(
            firstboot.verify_boot_prerequisites(self.root)["resolved"],
            "usr/libexec/launchd",
        )

        # Missing/non-regular/non-executable/escaping launchd entries fail.
        launchd.unlink()
        with self.assertRaises(firstboot.FirstbootError):
            firstboot.verify_boot_prerequisites(self.root)
        launchd.mkdir()
        with self.assertRaisesRegex(firstboot.FirstbootError, "not a regular file"):
            firstboot.verify_boot_prerequisites(self.root)
        launchd.rmdir()
        launchd.write_bytes(b"#!/bin/sh\n")
        launchd.chmod(0o644)
        with self.assertRaisesRegex(firstboot.FirstbootError, "not executable"):
            firstboot.verify_boot_prerequisites(self.root)
        launchd.unlink()
        launchd.symlink_to("../../../etc/passwd")
        with self.assertRaises(firstboot.FirstbootError):
            firstboot.verify_boot_prerequisites(self.root)
        launchd.unlink()
        launchd.symlink_to("/sbin/launchd")
        with self.assertRaisesRegex(firstboot.FirstbootError, "too many symlinks"):
            firstboot.verify_boot_prerequisites(self.root)
        launchd.unlink()
        launchd.write_bytes(b"#!/bin/sh\n")
        launchd.chmod(0o755)
        # Marker directory missing or wrong mode fails.
        (self.root / "private/var/tmp").chmod(0o1775)
        with self.assertRaisesRegex(firstboot.FirstbootError, "unexpected marker directory mode"):
            firstboot.verify_boot_prerequisites(self.root)
        (self.root / "private/var/tmp").rmdir()
        with self.assertRaisesRegex(firstboot.FirstbootError, "missing marker directory"):
            firstboot.verify_boot_prerequisites(self.root)
        with self.assertRaises(firstboot.FirstbootError):
            firstboot.verify_boot_prerequisites(self.root / "missing-root")

    def test_cli_plan_and_apply_error_paths(self) -> None:
        import subprocess

        cp = subprocess.run(
            [sys.executable, str(FIRSTBOOT), "plan"], capture_output=True, text=True
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertIn('"device_nodes"', cp.stdout)
        # Applying full BASE_ENTRIES unprivileged fails cleanly (mknod/chown).
        cp = subprocess.run(
            [sys.executable, str(FIRSTBOOT), "apply", "--root", str(self.root)],
            capture_output=True,
            text=True,
        )
        if os.geteuid() != 0:
            self.assertEqual(cp.returncode, 1)
            self.assertIn("firstboot: FAIL:", cp.stderr)


if __name__ == "__main__":
    unittest.main()
