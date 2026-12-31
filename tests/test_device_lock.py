# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Tests for tools/device cross-worktree device lock policy and enforcement."""
from __future__ import annotations

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
LOADER = importlib.machinery.SourceFileLoader("raphael_device_lock_ut", str(ROOT / "tools" / "device"))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC is not None
device = importlib.util.module_from_spec(SPEC)
sys.modules[LOADER.name] = device
LOADER.exec_module(device)


class DeviceLockPolicyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.parser = device.build_parser(Path(self.tmp.name))

    def _needs(self, argv: list[str]) -> bool:
        return device._device_needs_lock(self.parser.parse_args(argv))

    def test_lock_policy_matrix(self):
        """Catches: touch/SSH/UDP commands bypassing lock or dry-runs locking."""
        touch_cases = [
            ["preflight"],
            ["ram-boot", "--image", "x.img"],
            ["logs", "--out", "log.bin"],
            ["ssh", "--", "uname"],
            ["shot", "--out", "s.raw"],
            ["reboot", "normal", "--confirm"],
            ["smoke", "--profile", "daily", "--via-ssh"],
            ["overlay", "install", "--via", "ssh", "--confirm"],
            ["overlay", "verify", "--via", "ssh"],
        ]
        no_touch_cases = [
            ["state"],
            ["shot", "--out", "s.raw", "--dry-run"],
            ["reboot", "normal", "--dry-run"],
            ["smoke", "--profile", "daily"],
            ["smoke", "--profile", "daily", "--dry-run"],
            ["overlay", "verify", "--via", "local", "--local-root", "/tmp/x"],
            ["overlay", "install", "--via", "local", "--local-root", "/tmp/x", "--dry-run"],
        ]
        for argv in touch_cases:
            with self.subTest(argv=argv):
                self.assertTrue(self._needs(argv))
        for argv in no_touch_cases:
            with self.subTest(argv=argv):
                self.assertFalse(self._needs(argv))

    def test_default_lock_path_is_global_tmp_not_repo(self):
        """Catches: accidental repo-local lock allowing cross-worktree collisions."""
        args = self.parser.parse_args(["ram-boot", "--image", "x.img"])
        with mock.patch.dict(os.environ, {}, clear=True):
            p = device._resolve_device_lock_path(args)
        self.assertEqual(p, Path("/tmp/raphael-device.lock"))


class DeviceLockEnforcementTest(unittest.TestCase):
    def test_busy_lock_blocks_ram_boot_before_touching_device(self):
        """Catches: ram-boot executing fastboot while another holder owns device."""
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "device.lock"
            ready = Path(tmp) / "ready"
            lib_dir = str(ROOT / "tools" / "lib")
            holder_code = (
                "import sys, time\n"
                "sys.path.insert(0, sys.argv[1])\n"
                "import file_lock\n"
                "with file_lock.exclusive_file_lock(sys.argv[2], metadata={'task': 'other-agent'}):\n"
                "    open(sys.argv[3], 'w').close()\n"
                "    time.sleep(60)\n"
            )
            holder = subprocess.Popen(
                [sys.executable, "-c", holder_code, lib_dir, str(lock_path), str(ready)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            try:
                with mock.patch.object(device, "cmd_ram_boot", return_value=0) as m_ram:
                    with device._load_file_lock_module().exclusive_file_lock(
                        Path(tmp) / "sync-seed.lock"
                    ):
                        # Wait for external holder to be inside critical section.
                        import time
                        deadline = time.monotonic() + 10
                        while not ready.exists() and time.monotonic() < deadline:
                            time.sleep(0.02)
                        self.assertTrue(ready.exists())

                    stderr = io.StringIO()
                    stdout = io.StringIO()
                    with contextlib.redirect_stderr(stderr), contextlib.redirect_stdout(stdout):
                        rc = device.main([
                            "ram-boot", "--image", "x.img", "--device-lock", str(lock_path)
                        ])
                    self.assertEqual(rc, device.EXIT_FAIL)
                    self.assertIn("lock busy", stderr.getvalue())
                    m_ram.assert_not_called()

                    # JSON mode emits machine-readable lock_busy result.
                    stdout_json = io.StringIO()
                    with contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(stdout_json):
                        rc_json = device.main([
                            "ram-boot", "--image", "x.img",
                            "--device-lock", str(lock_path), "--json",
                        ])
                    self.assertEqual(rc_json, device.EXIT_FAIL)
                    payload = json.loads(stdout_json.getvalue())
                    self.assertFalse(payload["ok"])
                    self.assertTrue(payload["lock_busy"])
                    self.assertEqual(payload["holder"]["task"], "other-agent")
                    m_ram.assert_not_called()

                # After holder exits (SIGKILL here), next caller acquires lock.
                holder.kill()
                holder.wait(timeout=5)
                with mock.patch.object(device, "cmd_ram_boot", return_value=0) as m_ram2:
                    rc_after = device.main([
                        "ram-boot", "--image", "x.img",
                        "--device-lock", str(lock_path), "--wait-lock", "2",
                    ])
                    self.assertEqual(rc_after, 0)
                    m_ram2.assert_called_once()
            finally:
                if holder.poll() is None:
                    holder.kill()
                    holder.wait(timeout=5)

    def test_invalid_wait_lock_rejected_usage_without_device_call(self):
        """Catches: NaN/negative wait-lock causing unbounded busy loop."""
        with tempfile.TemporaryDirectory() as tmp:
            for bad in ("nan", "-1", "inf"):
                with mock.patch.object(device, "cmd_ram_boot", return_value=0) as m_ram:
                    rc = device.main([
                        "ram-boot", "--image", "x.img",
                        "--device-lock", str(Path(tmp) / "d.lock"),
                        "--wait-lock", bad,
                    ])
                self.assertEqual(rc, device.EXIT_USAGE, bad)
                m_ram.assert_not_called()


if __name__ == "__main__":
    unittest.main()
