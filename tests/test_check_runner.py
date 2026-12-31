# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Tests for tools/lib/test_runner.py parallel process-isolated test runner.

Each test names the concrete runner defect it catches (e.g. a failing or
wedged module reported green, import errors silently dropped, env/TMPDIR
leaks across modules, or orphaned child processes keeping pipes open).
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent


def _load_runner():
    path = ROOT / "tools" / "lib" / "test_runner.py"
    loader = importlib.machinery.SourceFileLoader("raphael_test_runner_ut", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


runner_mod = _load_runner()


class TestRunnerGateTest(unittest.TestCase):
    def _make_project(self, files: dict[str, str]) -> Path:
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (tmp / "tests").mkdir()
        for name, body in files.items():
            (tmp / "tests" / name).write_text(body, encoding="utf-8")
        return tmp

    def _run(self, root: Path, jobs: int, timeout: float = 60.0) -> tuple[int, str]:
        lines: list[str] = []
        rc = runner_mod.run_parallel_tests(
            root,
            jobs=jobs,
            module_timeout_s=timeout,
            log=lambda msg: lines.append(str(msg)),
        )
        return rc, "\n".join(lines)

    def test_all_pass_counts_match_serial_and_parallel(self):
        """Catches: parallel run dropping modules or miscounting skipped tests."""
        root = self._make_project(
            {
                "test_alpha.py": (
                    "import unittest\n"
                    "class A(unittest.TestCase):\n"
                    "    def test_1(self): self.assertTrue(True)\n"
                    "    def test_2(self): self.assertEqual(1+1, 2)\n"
                    "    @unittest.skip('demo skip')\n"
                    "    def test_3(self): pass\n"
                ),
                "test_beta.py": (
                    "import unittest\n"
                    "class B(unittest.TestCase):\n"
                    "    def test_x(self): self.assertIsNone(None)\n"
                ),
            }
        )
        rc_par, out_par = self._run(root, jobs=2)
        self.assertEqual(rc_par, 0, out_par)
        self.assertIn("3 tests", out_par)
        self.assertIn("skipped=1", out_par)
        rc_seq, out_seq = self._run(root, jobs=1)
        self.assertEqual(rc_seq, 0, out_seq)
        self.assertIn("3 tests", out_seq)

    def test_failing_module_returns_nonzero_and_names_failure(self):
        """Catches: gate exiting 0 when a module subprocess fails an assertion."""
        root = self._make_project(
            {
                "test_good.py": (
                    "import unittest\n"
                    "class G(unittest.TestCase):\n"
                    "    def test_ok(self): pass\n"
                ),
                "test_bad.py": (
                    "import unittest\n"
                    "class Bad(unittest.TestCase):\n"
                    "    def test_fail(self): self.assertEqual('canary-good', 'broken')\n"
                ),
            }
        )
        rc, out = self._run(root, jobs=2)
        self.assertNotEqual(rc, 0)
        self.assertIn("FAIL test_bad", out)
        self.assertIn("PASS test_good", out)
        self.assertIn("canary-good", out)

    def test_import_error_module_is_not_silently_dropped(self):
        """Catches: broken test module import being skipped as 0 tests OK."""
        root = self._make_project(
            {
                "test_ok.py": (
                    "import unittest\n"
                    "class O(unittest.TestCase):\n"
                    "    def test_ok(self): pass\n"
                ),
                "test_broken_import.py": (
                    "import module_that_does_not_exist_canary_123\n"
                ),
            }
        )
        rc, out = self._run(root, jobs=2)
        self.assertNotEqual(rc, 0)
        self.assertIn("FAIL test_broken_import", out)
        self.assertIn("module_that_does_not_exist_canary_123", out)

    def test_env_and_tmpdir_isolated_even_with_jobs_one(self):
        """Catches: shared worker process env or shared TMPDIR leaking test A -> B."""
        root = self._make_project(
            {
                "test_a_mutator.py": (
                    "import os, tempfile, unittest\n"
                    "from pathlib import Path\n"
                    "class A(unittest.TestCase):\n"
                    "    def test_set(self):\n"
                    "        os.environ['RAPHAEL_RUNNER_LEAK_CANARY'] = 'leaked'\n"
                    "        Path(tempfile.gettempdir(), 'runner_canary_file').write_text('x')\n"
                ),
                "test_z_observer.py": (
                    "import os, tempfile, unittest\n"
                    "from pathlib import Path\n"
                    "class Z(unittest.TestCase):\n"
                    "    def test_clean(self):\n"
                    "        self.assertNotIn('RAPHAEL_RUNNER_LEAK_CANARY', os.environ)\n"
                    "        self.assertFalse(Path(tempfile.gettempdir(), 'runner_canary_file').exists())\n"
                ),
            }
        )
        for jobs in (1, 2):
            rc, out = self._run(root, jobs=jobs)
            self.assertEqual(rc, 0, f"jobs={jobs}:\n{out}")

    def test_timeout_kills_child_process_group_and_fails(self):
        """Catches: wedged child or its grandchild holding pipes open forever."""
        root = self._make_project(
            {
                "test_hang.py": (
                    "import subprocess, sys, time, unittest\n"
                    "class Hang(unittest.TestCase):\n"
                    "    def test_hang(self):\n"
                    "        subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'])\n"
                    "        time.sleep(30)\n"
                ),
            }
        )
        t0 = time.monotonic()
        rc, out = self._run(root, jobs=1, timeout=1.5)
        elapsed = time.monotonic() - t0
        self.assertNotEqual(rc, 0)
        self.assertIn("timed out", out)
        self.assertLess(elapsed, 15.0, f"timeout cleanup took too long: {elapsed:.1f}s")

    def test_crashing_subprocess_without_result_json_fails(self):
        """Catches: os._exit(0) inside a test bypassing result reporting."""
        root = self._make_project(
            {
                "test_crash.py": (
                    "import os, unittest\n"
                    "class C(unittest.TestCase):\n"
                    "    def test_exit_zero_early(self): os._exit(0)\n"
                ),
            }
        )
        rc, out = self._run(root, jobs=1)
        self.assertNotEqual(rc, 0)
        self.assertIn("FAIL test_crash", out)

    def test_empty_or_missing_tests_dir_fails_closed(self):
        """Catches: vacuous success when zero test files are discovered."""
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        rc_missing, _ = self._run(tmp, jobs=1)
        self.assertNotEqual(rc_missing, 0)
        (tmp / "tests").mkdir()
        rc_empty, _ = self._run(tmp, jobs=1)
        self.assertNotEqual(rc_empty, 0)

    def test_resolve_jobs_rejects_invalid_values(self):
        """Catches: jobs=0 deadlock or bad env string silently ignored."""
        self.assertEqual(runner_mod.resolve_jobs(4), 4)
        for bad in (0, -3, True):
            with self.assertRaises(ValueError):
                runner_mod.resolve_jobs(bad)  # type: ignore[arg-type]
        with mock.patch.dict("os.environ", {"RAPHAEL_CHECK_JOBS": "3"}):
            self.assertEqual(runner_mod.resolve_jobs(None), 3)
        with mock.patch.dict("os.environ", {"RAPHAEL_CHECK_JOBS": "abc"}):
            with self.assertRaises(ValueError):
                runner_mod.resolve_jobs(None)
        # Invalid CLI value takes precedence over valid env and must raise.
        with mock.patch.dict("os.environ", {"RAPHAEL_CHECK_JOBS": "3"}):
            with self.assertRaises(ValueError):
                runner_mod.resolve_jobs(0)


if __name__ == "__main__":
    unittest.main()
