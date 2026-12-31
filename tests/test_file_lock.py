# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Tests for tools/lib/file_lock.py cross-process flock semantics."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOADER = importlib.machinery.SourceFileLoader("raphael_file_lock", str(ROOT / "tools" / "lib" / "file_lock.py"))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC is not None
file_lock = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(file_lock)


class FileLockTest(unittest.TestCase):
    def test_busy_raises_with_holder_pid_and_sigkill_auto_releases(self):
        """Catches: stale lock surviving SIGKILL or busy error missing owner PID."""
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "res.lock"
            ready_path = Path(tmp) / "ready"
            child_code = (
                "import sys, time\n"
                "sys.path.insert(0, sys.argv[1])\n"
                "import file_lock\n"
                "with file_lock.exclusive_file_lock(sys.argv[2], metadata={'task': 'holder-task'}):\n"
                "    open(sys.argv[3], 'w').close()\n"
                "    time.sleep(60)\n"
            )
            lib_dir = str(ROOT / "tools" / "lib")
            child = subprocess.Popen(
                [sys.executable, "-c", child_code, lib_dir, str(lock_path), str(ready_path)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            try:
                deadline = time.monotonic() + 10
                while not ready_path.exists() and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.assertTrue(ready_path.exists(), "child failed to acquire lock")

                with self.assertRaises(file_lock.LockBusyError) as ctx:
                    with file_lock.exclusive_file_lock(
                        lock_path, wait_s=0.0, metadata={"task": "contender"}
                    ):
                        self.fail("must not enter critical section while held")
                self.assertEqual(ctx.exception.holder.get("pid"), child.pid)
                self.assertEqual(ctx.exception.holder.get("task"), "holder-task")

                # SIGKILL simulates crashed/killed agent: kernel must drop flock.
                child.kill()
                child.wait(timeout=5)
                self.assertTrue(lock_path.exists(), "lock inode must never be unlinked")

                t0 = time.monotonic()
                with file_lock.exclusive_file_lock(lock_path, wait_s=2.0):
                    self.assertLess(time.monotonic() - t0, 2.0)
                self.assertTrue(lock_path.exists(), "release must not unlink lock inode")
            finally:
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=5)

    def test_bounded_wait_timeout_still_blocked(self):
        """Catches: --wait-lock sleeping forever or ignoring wait bound."""
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "res.lock"
            t0 = time.monotonic()
            with self.assertRaises(file_lock.LockBusyError):
                # flock is per open file description: two separate fds in the
                # same process still contend, which we can test directly.
                with file_lock.exclusive_file_lock(lock_path, wait_s=0.0):
                    with file_lock.exclusive_file_lock(
                        lock_path, wait_s=0.35, poll_s=0.05
                    ):
                        self.fail("second fd must not acquire held lock")
            elapsed = time.monotonic() - t0
            self.assertGreaterEqual(elapsed, 0.3)
            self.assertLess(elapsed, 3.0)

    def test_invalid_wait_and_poll_rejected_before_creating_file(self):
        """Catches: negative/NaN timeouts or zero/negative poll loops."""
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = Path(tmp) / "never.lock"
            for bad_wait in (-1, float("nan"), float("inf"), True):
                with self.assertRaises(ValueError):
                    with file_lock.exclusive_file_lock(lock_path, wait_s=bad_wait):
                        pass
            for bad_poll in (0, -0.5, float("nan")):
                with self.assertRaises(ValueError):
                    with file_lock.exclusive_file_lock(lock_path, poll_s=bad_poll):
                        pass
            self.assertFalse(lock_path.exists())

    def test_six_concurrent_processes_have_disjoint_critical_sections(self):
        """Catches: lock acquisition not mutually excluding across processes."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lock_path = root / "shared.lock"
            lib_dir = str(ROOT / "tools" / "lib")
            child_code = (
                "import json, sys, time\n"
                "sys.path.insert(0, sys.argv[1])\n"
                "import file_lock\n"
                "t0 = time.monotonic()\n"
                "with file_lock.exclusive_file_lock(sys.argv[2], wait_s=20.0):\n"
                "    start = time.monotonic()\n"
                "    time.sleep(0.12)\n"
                "    end = time.monotonic()\n"
                "json.dump({'start': start, 'end': end}, open(sys.argv[3], 'w'))\n"
            )
            procs = []
            for i in range(6):
                out = root / f"interval-{i}.json"
                procs.append(
                    (out, subprocess.Popen(
                        [sys.executable, "-c", child_code, lib_dir, str(lock_path), str(out)],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                    ))
                )
            for _, p in procs:
                stdout, stderr = p.communicate(timeout=30)
                self.assertEqual(p.returncode, 0, stderr.decode("utf-8", "replace"))
            intervals = sorted(
                (json.loads(out.read_text())["start"], json.loads(out.read_text())["end"])
                for out, _ in procs
            )
            self.assertEqual(len(intervals), 6)
            for prev, cur in zip(intervals, intervals[1:]):
                self.assertLessEqual(prev[1], cur[0] + 1e-6, f"overlapping critical sections: {intervals}")


if __name__ == "__main__":
    unittest.main()
