# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host tests for tools/device controlled queue runner (T-FW-08).

Catches: allowlist bypasses (unknown keys, non-state/non-ram-boot kinds,
non-canonical or path-traversal job ids), observe_s type/range bypasses,
expected_sha256 format/mismatch bypasses, image path escape via relative paths
or symlinks outside <root>/artifacts, argv injection (flash/erase/config/
device-lock leakage), replay of already-finished jobs, stale running/ replay
after interruption, multi-worker runner.lock races, STOP/--once/--max-jobs/
--idle-timeout boundary violations, wrong tools/device lock policy for
queue-run, and non-USB subprocess JSON/error/timeout handling. All device
subprocesses are either injected fakes or harmless temporary fixture scripts;
these tests never touch USB, fastboot, adb, or UDP 5140.
"""
from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
DEVICE_PATH = ROOT / "tools" / "device"
QUEUE_PATH = Path(
    os.environ.get(
        "RAPHAEL_TEST_DEVICE_QUEUE_PATH",
        str(ROOT / "tools" / "lib" / "device_queue.py"),
    )
).resolve()

_DEVICE_LOADER = importlib.machinery.SourceFileLoader(
    "raphael_device_queue_ut_device", str(DEVICE_PATH)
)
_DEVICE_SPEC = importlib.util.spec_from_loader(_DEVICE_LOADER.name, _DEVICE_LOADER)
assert _DEVICE_SPEC is not None
device = importlib.util.module_from_spec(_DEVICE_SPEC)
sys.modules[_DEVICE_LOADER.name] = device
_DEVICE_LOADER.exec_module(device)

_QUEUE_LOADER = importlib.machinery.SourceFileLoader(
    "raphael_device_queue_ut", str(QUEUE_PATH)
)
_QUEUE_SPEC = importlib.util.spec_from_loader(_QUEUE_LOADER.name, _QUEUE_LOADER)
assert _QUEUE_SPEC is not None
dq = importlib.util.module_from_spec(_QUEUE_SPEC)
sys.modules[_QUEUE_LOADER.name] = dq
_QUEUE_LOADER.exec_module(dq)

STATE_JSON = json.dumps(
    {"state": "fake", "probes": {"fake": "yes"}, "notes": [], "timed_out": False}
)


def _make_root(base: str) -> Path:
    root = Path(base) / "root"
    (root / "tools").mkdir(parents=True, exist_ok=True)
    (root / "tools" / "device").write_text(
        "# harmless fake device script for queue unit tests\n", encoding="utf-8"
    )
    (root / "artifacts").mkdir(parents=True, exist_ok=True)
    return root


def _write_job(directory: Path, filename: str, job) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    tmp = directory / f".{filename}.tmp"
    tmp.write_text(json.dumps(job), encoding="utf-8")
    os.replace(tmp, directory / filename)


def _ok_runner(stdout: str = STATE_JSON, rc: int = 0, stderr: str = ""):
    def run(argv, timeout_s, cwd):
        return subprocess.CompletedProcess(argv, rc, stdout, stderr)

    return mock.Mock(side_effect=run)


def _run_single_job(
    case: unittest.TestCase,
    job,
    *,
    filename: str | None = None,
    runner=None,
    root_setup=None,
    max_jobs: int = 8,
):
    tmp = tempfile.TemporaryDirectory()
    case.addCleanup(tmp.cleanup)
    root = _make_root(tmp.name)
    if root_setup is not None:
        root_setup(root)
    qdir = Path(tmp.name) / "queue"
    job_id = job.get("id") if isinstance(job, dict) else None
    fn = filename or f"{job_id}.json"
    _write_job(qdir / "inbox", fn, job)
    run = runner if runner is not None else _ok_runner()
    summary = dq.run_queue(
        repo_root=root,
        queue_dir=qdir,
        max_jobs=max_jobs,
        once=True,
        run_subprocess=run,
    )
    outbox_file = qdir / "outbox" / fn
    record = json.loads(outbox_file.read_text(encoding="utf-8")) if outbox_file.exists() else None
    return record, run, summary, qdir, root


class DeviceQueueSchemaTest(unittest.TestCase):
    def test_unknown_keys_rejected(self):
        """Catches: executing jobs carrying cmd/args/fastboot_args keys."""
        def add_img(root):
            (root / "artifacts" / "a.img").write_bytes(b"image")

        jobs = [
            ({"id": "u1", "kind": "state", "cmd": "flash boot"}, None, None),
            ({"id": "u2", "kind": "state", "args": ["-y"]}, None, None),
            ({"id": "u3", "kind": "state", "shell": "true"}, None, None),
            (
                {
                    "id": "u4",
                    "kind": "ram-boot",
                    "image": "artifacts/a.img",
                    "observe_s": 5,
                    "fastboot_args": ["flash"],
                },
                None,
                add_img,
            ),
            (
                {
                    "id": "u5",
                    "kind": "ram-boot",
                    "image": "artifacts/a.img",
                    "observe_s": 5,
                    "partition": "boot",
                },
                None,
                add_img,
            ),
        ]
        for job, filename, setup in jobs:
            with self.subTest(job=job):
                record, runner, _, _, _ = _run_single_job(
                    self, job, filename=filename, root_setup=setup
                )
                self.assertEqual(record["status"], "rejected")
                self.assertFalse(record["executed"])
                self.assertEqual(record["command_argv"], [])
                self.assertEqual(runner.call_count, 0)

    def test_disallowed_kinds_rejected(self):
        """Catches: accepting flash/erase/reboot/ssh/overlay or non-string kinds."""
        for kind in ("flash", "erase", "reboot", "ssh", "overlay", "format", "oem", "fetch", None, 7):
            with self.subTest(kind=kind):
                job = {"id": "bad-kind", "kind": kind}
                record, runner, _, _, _ = _run_single_job(self, job)
                self.assertEqual(record["status"], "rejected")
                self.assertFalse(record["executed"])
                self.assertEqual(runner.call_count, 0)

    def test_invalid_job_ids_rejected(self):
        """Catches: path traversal, uppercase, underscore, overlong, mismatch, empty ids."""
        cases = [
            ("Bad.json", "Bad"),
            ("a..b.json", "a..b"),
            ("bad_id.json", "bad_id"),
            ("a" * 65 + ".json", "a" * 65),
            ("mismatch.json", "other"),
            ("x-empty.json", ""),
            ("x-slash.json", "a/b"),
            ("x-dotdot.json", "../escape"),
        ]
        for filename, job_id in cases:
            with self.subTest(filename=filename, job_id=job_id):
                job = {"id": job_id, "kind": "state"}
                record, runner, _, qdir, _ = _run_single_job(
                    self, job, filename=filename
                )
                self.assertEqual(record["status"], "rejected")
                self.assertFalse(record["executed"])
                self.assertEqual(runner.call_count, 0)
                out_names = sorted(p.name for p in (qdir / "outbox").iterdir())
                self.assertEqual(out_names, [filename])

    def test_observe_s_validation_rejected(self):
        """Catches: bool/float/string/out-of-range observe_s accepted as int."""

        def add_img(root):
            (root / "artifacts" / "a.img").write_bytes(b"image")

        invalid_values = [0, 301, True, False, 1.5, "5", None]
        for index, value in enumerate(invalid_values):
            job_id = f"obs-{index}"
            job = {
                "id": job_id,
                "kind": "ram-boot",
                "image": "artifacts/a.img",
                "observe_s": value,
            }
            with self.subTest(observe_s=value):
                record, runner, _, _, _ = _run_single_job(
                    self, job, root_setup=add_img
                )
                self.assertEqual(record["status"], "rejected")
                self.assertFalse(record["executed"])
                self.assertEqual(runner.call_count, 0)
        missing = {
            "id": "obs-missing",
            "kind": "ram-boot",
            "image": "artifacts/a.img",
        }
        record, runner, _, _, _ = _run_single_job(self, missing, root_setup=add_img)
        self.assertEqual(record["status"], "rejected")
        self.assertEqual(runner.call_count, 0)

    def test_expected_sha256_format_and_mismatch_rejected(self):
        """Catches: skipping expected_sha256 format/mismatch verification."""

        def add_img(root):
            (root / "artifacts" / "a.img").write_bytes(b"fake boot payload 123")

        bad_values = ["A" * 64, "abc", "0" * 64, None, 123]
        for index, value in enumerate(bad_values):
            job = {
                "id": f"sha-{index}",
                "kind": "ram-boot",
                "image": "artifacts/a.img",
                "observe_s": 5,
                "expected_sha256": value,
            }
            with self.subTest(expected_sha256=value):
                record, runner, _, _, _ = _run_single_job(
                    self, job, root_setup=add_img
                )
                self.assertEqual(record["status"], "rejected")
                self.assertFalse(record["executed"])
                self.assertEqual(runner.call_count, 0)
        mismatch_job = {
            "id": "sha-mismatch",
            "kind": "ram-boot",
            "image": "artifacts/a.img",
            "observe_s": 5,
            "expected_sha256": "0" * 64,
        }
        record, runner, _, _, _ = _run_single_job(
            self, mismatch_job, root_setup=add_img
        )
        self.assertEqual(record["status"], "rejected")
        self.assertIn("mismatch", record["error"])
        self.assertEqual(runner.call_count, 0)

    def test_image_path_escape_rejected(self):
        """Catches: image outside <root>/artifacts via .., absolute path, or symlink."""
        cases = ("parent", "absolute", "symlink", "etc", "missing")
        for case in cases:
            with self.subTest(case=case):
                with tempfile.TemporaryDirectory() as td:
                    root = _make_root(td)
                    outside = Path(td) / "outside.img"
                    outside.write_bytes(b"outside image")
                    artifacts = root / "artifacts"
                    if case == "parent":
                        image = "../outside.img"
                    elif case == "absolute":
                        image = str(outside.resolve())
                    elif case == "symlink":
                        link = artifacts / "link.img"
                        os.symlink(str(outside), str(link))
                        image = "artifacts/link.img"
                    elif case == "etc":
                        image = "/etc/passwd"
                    else:
                        image = "artifacts/missing.img"
                    job = {
                        "id": "escape-1",
                        "kind": "ram-boot",
                        "image": image,
                        "observe_s": 5,
                    }
                    qdir = Path(td) / "queue"
                    _write_job(qdir / "inbox", "escape-1.json", job)
                    runner = _ok_runner()
                    summary = dq.run_queue(
                        repo_root=root,
                        queue_dir=qdir,
                        max_jobs=8,
                        once=True,
                        run_subprocess=runner,
                    )
                    self.assertEqual(summary["processed"], 1)
                    record = json.loads(
                        (qdir / "outbox" / "escape-1.json").read_text(encoding="utf-8")
                    )
                    self.assertEqual(record["status"], "rejected")
                    self.assertFalse(record["executed"])
                    self.assertEqual(runner.call_count, 0)

    def test_valid_state_and_ram_boot_argv(self):
        """Catches: wrong argv, leaked config/lock/flash tokens, wrong timeout."""
        record, runner, _, qdir, root = _run_single_job(
            self, {"id": "job-state-1", "kind": "state"}
        )
        self.assertEqual(runner.call_count, 1)
        argv = runner.call_args.args[0]
        timeout_s = runner.call_args.args[1]
        cwd = runner.call_args.args[2]
        device_script = str(root.resolve() / "tools" / "device")
        self.assertEqual(
            argv, [sys.executable, device_script, "state", "--json"]
        )
        self.assertEqual(argv[2], "state")
        self.assertEqual(timeout_s, 30.0)
        self.assertEqual(cwd, str(root.resolve()))
        for token in ("flash", "erase", "format", "oem", "reboot", "--config", "--device-lock"):
            self.assertNotIn(token, argv)
        self.assertEqual(record["status"], "ok")
        self.assertTrue(record["executed"])
        self.assertEqual(record["rc"], 0)
        self.assertEqual(record["result_json"]["state"], "fake")

        with tempfile.TemporaryDirectory() as td:
            root = _make_root(td)
            img = root / "artifacts" / "boot.img"
            img.write_bytes(b"fake boot image payload")
            sha = hashlib.sha256(img.read_bytes()).hexdigest()
            qdir = (Path(td) / "queue").resolve()
            job = {
                "id": "job-ram-1",
                "kind": "ram-boot",
                "image": "artifacts/boot.img",
                "expected_sha256": sha,
                "observe_s": 5,
                "expect": "udp",
                "camera": True,
                "strict": True,
            }
            _write_job(qdir / "inbox", "job-ram-1.json", job)
            runner = _ok_runner(json.dumps({"ok": True, "observation": {"verdict": "pass"}}))
            summary = dq.run_queue(
                repo_root=root,
                queue_dir=qdir,
                once=True,
                run_subprocess=runner,
            )
            self.assertEqual(summary["ok"], 1)
            argv = runner.call_args.args[0]
            timeout_s = runner.call_args.args[1]
            device_script = str(root.resolve() / "tools" / "device")
            expected_argv = [
                sys.executable,
                device_script,
                "ram-boot",
                "--image",
                str(img.resolve()),
                "--observe",
                "5",
                "--evidence-dir",
                str(qdir / "evidence"),
                "--topic",
                "job-job-ram-1",
                "--log-out",
                str(qdir / "logs" / "job-ram-1.log"),
                "--expect",
                "udp",
                "--json",
                "--camera",
                str(qdir / "logs" / "job-ram-1-camera"),
                "--strict",
            ]
            self.assertEqual(argv, expected_argv)
            self.assertEqual(argv[2], "ram-boot")
            self.assertEqual(timeout_s, 125.0)
            for token in ("flash", "erase", "format", "oem", "reboot", "--config", "--device-lock"):
                self.assertNotIn(token, argv)
            rec = json.loads(
                (qdir / "outbox" / "job-ram-1.json").read_text(encoding="utf-8")
            )
            self.assertEqual(rec["status"], "ok")
            self.assertEqual(rec["result_json"]["observation"]["verdict"], "pass")

            # Minimal ram-boot job: default expect boot-okay, no camera/strict.
            qdir2 = (Path(td) / "queue2").resolve()
            job2 = {
                "id": "job-ram-2",
                "kind": "ram-boot",
                "image": str(img.resolve()),
                "observe_s": 1,
            }
            _write_job(qdir2 / "inbox", "job-ram-2.json", job2)
            runner2 = _ok_runner(json.dumps({"ok": True}))
            dq.run_queue(
                repo_root=root,
                queue_dir=qdir2,
                once=True,
                run_subprocess=runner2,
            )
            argv2 = runner2.call_args.args[0]
            timeout2 = runner2.call_args.args[1]
            self.assertEqual(timeout2, 121.0)
            self.assertIn("--expect", argv2)
            self.assertEqual(argv2[argv2.index("--expect") + 1], "boot-okay")
            self.assertNotIn("--camera", argv2)
            self.assertNotIn("--strict", argv2)


class DeviceQueueReplayTest(unittest.TestCase):
    def test_existing_outbox_prevents_reexecution(self):
        """Catches: re-executing a job id that already has an outbox result."""
        with tempfile.TemporaryDirectory() as td:
            root = _make_root(td)
            qdir = Path(td) / "queue"
            original = '{"id": "dup", "status": "ok", "marker": "original"}\n'
            (qdir / "outbox").mkdir(parents=True)
            (qdir / "outbox" / "dup.json").write_text(original, encoding="utf-8")
            _write_job(qdir / "inbox", "dup.json", {"id": "dup", "kind": "state"})
            runner = _ok_runner()
            summary = dq.run_queue(
                repo_root=root,
                queue_dir=qdir,
                once=True,
                run_subprocess=runner,
            )
            self.assertEqual(runner.call_count, 0)
            self.assertEqual(
                (qdir / "outbox" / "dup.json").read_text(encoding="utf-8"), original
            )
            self.assertFalse((qdir / "inbox" / "dup.json").exists())
            self.assertEqual(list((qdir / "running").iterdir()), [])
            self.assertTrue((qdir / "done" / "dup.json").exists())
            self.assertEqual(summary["processed"], 0)
            self.assertEqual(summary["duplicates"], 1)

    def test_done_marker_prevents_reexecution(self):
        """Catches: re-executing a job id already recorded in done/."""
        with tempfile.TemporaryDirectory() as td:
            root = _make_root(td)
            qdir = Path(td) / "queue"
            (qdir / "done").mkdir(parents=True)
            (qdir / "done" / "already.json").write_text("{}", encoding="utf-8")
            _write_job(
                qdir / "inbox",
                "already.json",
                {"id": "already", "kind": "state"},
            )
            runner = _ok_runner()
            summary = dq.run_queue(
                repo_root=root,
                queue_dir=qdir,
                once=True,
                run_subprocess=runner,
            )
            self.assertEqual(runner.call_count, 0)
            self.assertFalse((qdir / "outbox" / "already.json").exists())
            self.assertEqual(summary["processed"], 0)

    def test_job_moves_to_done_and_outbox_is_0600(self):
        """Catches: leaving job in running/, wrong outbox permissions, missing fields."""
        with tempfile.TemporaryDirectory() as td:
            root = _make_root(td)
            qdir = Path(td) / "queue"
            _write_job(
                qdir / "inbox",
                "move-1.json",
                {"id": "move-1", "kind": "state"},
            )
            runner = _ok_runner()
            summary = dq.run_queue(
                repo_root=root,
                queue_dir=qdir,
                max_jobs=8,
                once=True,
                run_subprocess=runner,
            )
            self.assertEqual(summary["processed"], 1)
            self.assertEqual(summary["ok"], 1)
            self.assertFalse((qdir / "inbox" / "move-1.json").exists())
            self.assertFalse((qdir / "running" / "move-1.json").exists())
            self.assertTrue((qdir / "done" / "move-1.json").exists())
            outbox_file = qdir / "outbox" / "move-1.json"
            self.assertTrue(outbox_file.is_file())
            self.assertEqual(
                stat.S_IMODE(os.stat(outbox_file).st_mode), 0o600
            )
            self.assertEqual(
                sorted(p.name for p in (qdir / "outbox").iterdir()),
                ["move-1.json"],
            )
            record = json.loads(outbox_file.read_text(encoding="utf-8"))
            for key in (
                "id",
                "kind",
                "status",
                "executed",
                "rc",
                "started_utc",
                "finished_utc",
                "elapsed_s",
                "command_argv",
                "result_json",
            ):
                self.assertIn(key, record)

    def test_stale_running_marked_interrupted_not_executed(self):
        """Catches: replaying a crashed/interrupted running job after restart."""
        with tempfile.TemporaryDirectory() as td:
            root = _make_root(td)
            qdir = Path(td) / "queue"
            (qdir / "running").mkdir(parents=True)
            (qdir / "outbox").mkdir(parents=True)
            _write_job(
                qdir / "running",
                "stale-1.json",
                {"id": "stale-1", "kind": "state"},
            )
            original = '{"kept": true}\n'
            (qdir / "outbox" / "stale-2.json").write_text(original, encoding="utf-8")
            _write_job(
                qdir / "running",
                "stale-2.json",
                {"id": "stale-2", "kind": "state"},
            )
            runner = _ok_runner()
            summary = dq.run_queue(
                repo_root=root,
                queue_dir=qdir,
                once=True,
                run_subprocess=runner,
            )
            self.assertEqual(runner.call_count, 0)
            stale = json.loads(
                (qdir / "outbox" / "stale-1.json").read_text(encoding="utf-8")
            )
            self.assertEqual(stale["status"], "error")
            self.assertFalse(stale["executed"])
            self.assertIn("interrupted/stale", stale["error"])
            self.assertEqual(
                (qdir / "outbox" / "stale-2.json").read_text(encoding="utf-8"),
                original,
            )
            self.assertEqual(list((qdir / "running").iterdir()), [])
            self.assertTrue((qdir / "done" / "stale-1.json").exists())
            self.assertTrue((qdir / "done" / "stale-2.json").exists())
            self.assertEqual(summary["stale_recovered"], 2)
            self.assertEqual(summary["processed"], 0)


class DeviceQueueBoundsTest(unittest.TestCase):
    def test_runner_lock_busy_blocks_second_worker(self):
        """Catches: concurrent workers consuming jobs or auto-stealing runner.lock."""
        with tempfile.TemporaryDirectory() as td:
            root = _make_root(td)
            qdir = Path(td) / "queue"
            inbox = qdir / "inbox"
            _write_job(inbox, "locked-1.json", {"id": "locked-1", "kind": "state"})
            fl = dq._load_file_lock_module()
            runner = _ok_runner()
            with fl.exclusive_file_lock(qdir / "runner.lock"):
                with self.assertRaises(dq.QueueError) as ctx:
                    dq.run_queue(
                        repo_root=root,
                        queue_dir=qdir,
                        once=True,
                        run_subprocess=runner,
                    )
            self.assertNotEqual(ctx.exception.exit_code, 0)
            self.assertEqual(runner.call_count, 0)
            self.assertTrue((inbox / "locked-1.json").exists())
            self.assertFalse((qdir / "outbox" / "locked-1.json").exists())
            self.assertFalse((qdir / "done" / "locked-1.json").exists())

    def test_stop_file_exits_cleanly_without_claiming(self):
        """Catches: ignoring STOP file or consuming inbox jobs after STOP exists."""
        with tempfile.TemporaryDirectory() as td:
            root = _make_root(td)
            qdir = Path(td) / "queue"
            (qdir / "inbox").mkdir(parents=True)
            stop = qdir / "STOP"
            stop.write_text("stop\n", encoding="utf-8")
            _write_job(qdir / "inbox", "stop-1.json", {"id": "stop-1", "kind": "state"})
            runner = _ok_runner()
            summary = dq.run_queue(
                repo_root=root,
                queue_dir=qdir,
                once=True,
                run_subprocess=runner,
            )
            self.assertEqual(runner.call_count, 0)
            self.assertTrue(summary["stopped_by_file"])
            self.assertEqual(summary["reason"], "stop-file")
            self.assertEqual(summary["processed"], 0)
            self.assertTrue((qdir / "inbox" / "stop-1.json").exists())
            self.assertTrue(stop.exists())

    def test_once_empty_inbox_exits_without_sleep(self):
        """Catches: --once waiting for idle timeout or sleeping on empty inbox."""
        with tempfile.TemporaryDirectory() as td:
            root = _make_root(td)
            qdir = Path(td) / "queue"
            sleep = mock.Mock(side_effect=AssertionError("sleep must not be called"))
            summary = dq.run_queue(
                repo_root=root,
                queue_dir=qdir,
                once=True,
                run_subprocess=_ok_runner(),
                sleep_fn=sleep,
            )
            self.assertEqual(summary["reason"], "once")
            self.assertEqual(summary["processed"], 0)
            self.assertFalse(summary["stopped_by_file"])
            sleep.assert_not_called()

    def test_max_jobs_consumes_exact_budget(self):
        """Catches: max-jobs ignored or over-consuming queued jobs."""
        with tempfile.TemporaryDirectory() as td:
            root = _make_root(td)
            qdir = Path(td) / "queue"
            for i in range(5):
                _write_job(
                    qdir / "inbox",
                    f"pick-{i}.json",
                    {"id": f"pick-{i}", "kind": "state"},
                )
            runner = _ok_runner()
            summary = dq.run_queue(
                repo_root=root,
                queue_dir=qdir,
                max_jobs=2,
                once=True,
                run_subprocess=runner,
            )
            self.assertEqual(summary["processed"], 2)
            self.assertEqual(summary["ok"], 2)
            self.assertEqual(summary["reason"], "max-jobs")
            self.assertEqual(runner.call_count, 2)
            self.assertEqual(len(list((qdir / "done").iterdir())), 2)
            self.assertEqual(len(list((qdir / "outbox").iterdir())), 2)
            remaining = sorted(p.name for p in (qdir / "inbox").iterdir())
            self.assertEqual(remaining, ["pick-2.json", "pick-3.json", "pick-4.json"])
            self.assertEqual(list((qdir / "running").iterdir()), [])

    def test_idle_timeout_and_stop_during_poll(self):
        """Catches: idle-timeout never firing or STOP not noticed within poll."""
        with tempfile.TemporaryDirectory() as td:
            root = _make_root(td)
            qdir = Path(td) / "queue"
            clock = [0.0]
            sleeps = []

            def fake_sleep(seconds):
                sleeps.append(seconds)
                clock[0] += seconds

            summary = dq.run_queue(
                repo_root=root,
                queue_dir=qdir,
                idle_timeout=5.0,
                poll_interval=1.0,
                once=False,
                run_subprocess=_ok_runner(),
                sleep_fn=fake_sleep,
                monotonic_fn=lambda: clock[0],
            )
            self.assertEqual(summary["reason"], "idle-timeout")
            self.assertEqual(summary["processed"], 0)
            self.assertFalse(summary["stopped_by_file"])
            self.assertGreaterEqual(clock[0], 5.0)
            self.assertEqual(len(sleeps), 5)

        with tempfile.TemporaryDirectory() as td:
            root = _make_root(td)
            qdir = Path(td) / "queue"
            (qdir / "inbox").mkdir(parents=True)
            stop = qdir / "STOP"
            clock = [0.0]
            sleeps = []

            def stop_after_first_sleep(seconds):
                sleeps.append(seconds)
                clock[0] += seconds
                stop.write_text("stop\n", encoding="utf-8")
                _write_job(
                    qdir / "inbox", "late.json", {"id": "late", "kind": "state"}
                )

            runner = _ok_runner()
            summary = dq.run_queue(
                repo_root=root,
                queue_dir=qdir,
                idle_timeout=100.0,
                poll_interval=1.0,
                once=False,
                run_subprocess=runner,
                sleep_fn=stop_after_first_sleep,
                monotonic_fn=lambda: clock[0],
            )
            self.assertEqual(summary["reason"], "stop-file")
            self.assertTrue(summary["stopped_by_file"])
            self.assertEqual(summary["processed"], 0)
            self.assertEqual(len(sleeps), 1)
            self.assertEqual(runner.call_count, 0)
            self.assertTrue((qdir / "inbox" / "late.json").exists())

    def test_invalid_option_ranges_rejected_before_creating_dirs(self):
        """Catches: out-of-range/bool options accepted or side effects before validation."""
        with tempfile.TemporaryDirectory() as td:
            root = _make_root(td)
            cases = [
                {"max_jobs": 0},
                {"max_jobs": 65},
                {"max_jobs": True},
                {"max_jobs": "8"},
                {"idle_timeout": 4.0},
                {"idle_timeout": 7201.0},
                {"idle_timeout": True},
                {"idle_timeout": float("nan")},
                {"poll_interval": 0.05},
                {"poll_interval": 31.0},
                {"poll_interval": False},
            ]
            for index, overrides in enumerate(cases):
                with self.subTest(overrides=overrides):
                    qdir = Path(td) / f"invalid-{index}"
                    kwargs = {
                        "repo_root": root,
                        "queue_dir": qdir,
                        "once": True,
                        "run_subprocess": _ok_runner(),
                    }
                    kwargs.update(overrides)
                    with self.assertRaises(dq.QueueError) as ctx:
                        dq.run_queue(**kwargs)
                    self.assertEqual(ctx.exception.exit_code, dq.EXIT_USAGE)
                    self.assertFalse(qdir.exists())
            with self.assertRaises(dq.QueueError) as ctx:
                dq.run_queue(
                    repo_root=root,
                    queue_dir="",
                    once=True,
                    run_subprocess=_ok_runner(),
                )
            self.assertEqual(ctx.exception.exit_code, dq.EXIT_USAGE)


class DeviceQueueSubprocessTest(unittest.TestCase):
    def _make_fixture(self, td: str) -> Path:
        root = _make_root(td)
        script = root / "tools" / "device"
        script.write_text(
            "import json, os, sys, time\n"
            "from pathlib import Path\n"
            "root = Path(__file__).resolve().parent.parent\n"
            "mode = json.loads((root / 'mode.json').read_text(encoding='utf-8'))\n"
            "if mode.get('record_pid'):\n"
            "    (root / 'child.pid').write_text(str(os.getpid()), encoding='utf-8')\n"
            "if mode['mode'] == 'json':\n"
            "    print(json.dumps({'argv': sys.argv[1:], 'ok': True}))\n"
            "    sys.exit(0)\n"
            "if mode['mode'] == 'error':\n"
            "    print('fake failure', file=sys.stderr)\n"
            "    sys.exit(1)\n"
            "if mode['mode'] == 'sleep':\n"
            "    time.sleep(30)\n"
            "    print(json.dumps({'ok': True}))\n"
            "    sys.exit(0)\n",
            encoding="utf-8",
        )
        return root

    def test_real_subprocess_json_error_and_timeout(self):
        """Catches: broken real subprocess JSON parse, rc!=0, or TimeoutExpired handling."""
        with tempfile.TemporaryDirectory() as td:
            root = self._make_fixture(td)
            (root / "mode.json").write_text(
                json.dumps({"mode": "json"}), encoding="utf-8"
            )
            qdir = Path(td) / "queue-json"
            _write_job(qdir / "inbox", "real-json.json", {"id": "real-json", "kind": "state"})
            summary = dq.run_queue(repo_root=root, queue_dir=qdir, once=True)
            self.assertEqual(summary["ok"], 1)
            record = json.loads(
                (qdir / "outbox" / "real-json.json").read_text(encoding="utf-8")
            )
            self.assertEqual(record["status"], "ok")
            self.assertEqual(record["rc"], 0)
            self.assertTrue(record["executed"])
            self.assertEqual(record["result_json"]["ok"], True)
            self.assertEqual(record["result_json"]["argv"], ["state", "--json"])

        with tempfile.TemporaryDirectory() as td:
            root = self._make_fixture(td)
            (root / "mode.json").write_text(
                json.dumps({"mode": "error"}), encoding="utf-8"
            )
            qdir = Path(td) / "queue-error"
            _write_job(qdir / "inbox", "real-err.json", {"id": "real-err", "kind": "state"})
            summary = dq.run_queue(repo_root=root, queue_dir=qdir, once=True)
            self.assertEqual(summary["error"], 1)
            record = json.loads(
                (qdir / "outbox" / "real-err.json").read_text(encoding="utf-8")
            )
            self.assertEqual(record["status"], "error")
            self.assertEqual(record["rc"], 1)
            self.assertTrue(record["executed"])
            self.assertIn("rc=1", record["error"])
            self.assertIn("fake failure", record["stderr_tail"])

        with tempfile.TemporaryDirectory() as td:
            root = self._make_fixture(td)
            (root / "mode.json").write_text(
                json.dumps({"mode": "sleep", "record_pid": True}),
                encoding="utf-8",
            )
            qdir = Path(td) / "queue-timeout"
            _write_job(qdir / "inbox", "real-to.json", {"id": "real-to", "kind": "state"})
            with mock.patch.object(dq, "STATE_TIMEOUT_S", 0.2):
                summary = dq.run_queue(repo_root=root, queue_dir=qdir, once=True)
            self.assertEqual(summary["timeout"], 1)
            record = json.loads(
                (qdir / "outbox" / "real-to.json").read_text(encoding="utf-8")
            )
            self.assertEqual(record["status"], "timeout")
            self.assertTrue(record["timed_out"])
            self.assertTrue(record["executed"])
            self.assertIsNone(record["rc"])
            self.assertIn("timed out", record["error"])
            pid = int((root / "child.pid").read_text(encoding="utf-8"))
            deadline = time.monotonic() + 3.0
            gone = False
            while time.monotonic() < deadline:
                try:
                    os.kill(pid, 0)
                except ProcessLookupError:
                    gone = True
                    break
                time.sleep(0.05)
            self.assertTrue(gone, f"timed-out child pid {pid} still alive")


class DeviceQueueCliTest(unittest.TestCase):
    def _clean_env(self) -> dict[str, str]:
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)
        env.pop("PYTHONDONTWRITEBYTECODE", None)
        env["PATH"] = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
        return env

    def test_device_parser_queue_run_defaults_and_lock_policy(self):
        """Catches: missing queue-run parser/wrong defaults/queue-run taking device lock."""
        parser = device.build_parser(ROOT)
        args = parser.parse_args(["queue-run", "--queue-dir", "/tmp/q"])
        self.assertEqual(args.command, "queue-run")
        self.assertEqual(args.max_jobs, 8)
        self.assertEqual(args.idle_timeout, 900.0)
        self.assertEqual(args.poll_interval, 1.0)
        self.assertFalse(args.once)
        self.assertFalse(device._device_needs_lock(args))
        args2 = parser.parse_args(
            [
                "queue-run",
                "--queue-dir",
                "/tmp/q",
                "--max-jobs",
                "2",
                "--idle-timeout",
                "60",
                "--poll-interval",
                "0.5",
                "--once",
            ]
        )
        self.assertEqual(args2.max_jobs, 2)
        self.assertEqual(args2.idle_timeout, 60.0)
        self.assertEqual(args2.poll_interval, 0.5)
        self.assertTrue(args2.once)
        self.assertFalse(device._device_needs_lock(args2))
        self.assertFalse(device._device_needs_lock(parser.parse_args(["state"])))
        self.assertTrue(
            device._device_needs_lock(
                parser.parse_args(["ram-boot", "--image", "x.img"])
            )
        )
        self.assertTrue(
            device._device_needs_lock(
                parser.parse_args(["smoke", "--profile", "daily", "--via-ssh"])
            )
        )

    def test_cli_rejects_out_of_range_options(self):
        """Catches: tools/device CLI accepting invalid queue-run bounds."""
        with tempfile.TemporaryDirectory() as td:
            qdir = Path(td) / "queue"
            for flag, value in (
                ("--max-jobs", "0"),
                ("--max-jobs", "999"),
                ("--idle-timeout", "4"),
                ("--poll-interval", "0"),
            ):
                with self.subTest(flag=flag, value=value):
                    cp = subprocess.run(
                        [
                            sys.executable,
                            str(DEVICE_PATH),
                            "queue-run",
                            "--queue-dir",
                            str(qdir),
                            flag,
                            value,
                        ],
                        cwd=str(ROOT),
                        env=self._clean_env(),
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    self.assertNotEqual(cp.returncode, 0)
                    self.assertFalse(qdir.exists())

    def test_cli_queue_run_once_empty_queue(self):
        """Catches: tools/device queue-run not printing summary or wrong exit code."""
        with tempfile.TemporaryDirectory() as td:
            root = _make_root(td)
            qdir = Path(td) / "queue"
            cp = subprocess.run(
                [
                    sys.executable,
                    str(DEVICE_PATH),
                    "queue-run",
                    "--root",
                    str(root),
                    "--queue-dir",
                    str(qdir),
                    "--once",
                ],
                cwd=str(ROOT),
                env=self._clean_env(),
                capture_output=True,
                text=True,
                timeout=30,
            )
            self.assertEqual(cp.returncode, 0, msg=cp.stderr)
            summary = json.loads(cp.stdout.strip().splitlines()[-1])
            self.assertEqual(summary["reason"], "once")
            self.assertEqual(summary["processed"], 0)
            self.assertFalse(summary["stopped_by_file"])


MUTATIONS = (
    (
        "drop-sha256-check",
        "if actual != expected:",
        "if False and actual != expected:",
        "DeviceQueueSchemaTest",
        "test_expected_sha256_format_and_mismatch_rejected",
    ),
    (
        "allow-image-escape",
        "if not image_path.is_relative_to(artifacts_root):",
        "if False and not image_path.is_relative_to(artifacts_root):",
        "DeviceQueueSchemaTest",
        "test_image_path_escape_rejected",
    ),
    (
        "drop-unknown-key-check",
        "if not keys <= allowed:",
        "if False and not keys <= allowed:",
        "DeviceQueueSchemaTest",
        "test_unknown_keys_rejected",
    ),
    (
        "drop-replay-check",
        "if outbox_target.exists() or done_target.exists():",
        "if False and (outbox_target.exists() or done_target.exists()):",
        "DeviceQueueReplayTest",
        "test_existing_outbox_prevents_reexecution",
    ),
    (
        "drop-id-stem-equality",
        "if job_id != stem:",
        "if False and job_id != stem:",
        "DeviceQueueSchemaTest",
        "test_invalid_job_ids_rejected",
    ),
)


class DeviceQueueMutationTest(unittest.TestCase):
    def test_mutations_are_caught(self):
        """Catches: tests passing even when critical safety checks are removed."""
        source_path = ROOT / "tools" / "lib" / "device_queue.py"
        original = source_path.read_text(encoding="utf-8")
        for name, old, new, cls, method in MUTATIONS:
            with self.subTest(mutation=name):
                self.assertEqual(
                    original.count(old),
                    1,
                    msg=f"mutation anchor {old!r} count={original.count(old)}",
                )
                mutated = original.replace(old, new)
                with tempfile.TemporaryDirectory() as td:
                    lib_dir = Path(td) / "tools" / "lib"
                    lib_dir.mkdir(parents=True)
                    target = lib_dir / "device_queue.py"
                    target.write_text(mutated, encoding="utf-8")
                    shutil.copyfile(
                        ROOT / "tools" / "lib" / "file_lock.py",
                        lib_dir / "file_lock.py",
                    )
                    compile_cp = subprocess.run(
                        [
                            sys.executable,
                            "-c",
                            "import py_compile,sys; "
                            "py_compile.compile(sys.argv[1], doraise=True)",
                            str(target),
                        ],
                        capture_output=True,
                        text=True,
                        timeout=30,
                    )
                    self.assertEqual(
                        compile_cp.returncode,
                        0,
                        msg=f"mutation {name} failed to compile: {compile_cp.stderr}",
                    )
                    env = dict(os.environ)
                    env.pop("PYTHONPATH", None)
                    env["PYTHONPATH"] = os.pathsep.join(
                        [str(ROOT / "tests"), str(ROOT)]
                    )
                    env["RAPHAEL_TEST_DEVICE_QUEUE_PATH"] = str(target)
                    test_cp = subprocess.run(
                        [
                            sys.executable,
                            "-m",
                            "unittest",
                            "-v",
                            f"test_device_queue.{cls}.{method}",
                        ],
                        cwd=str(ROOT),
                        env=env,
                        capture_output=True,
                        text=True,
                        timeout=60,
                    )
                    self.assertNotEqual(
                        test_cp.returncode,
                        0,
                        msg=(
                            f"mutation {name} was not caught by "
                            f"{cls}.{method}:\n{test_cp.stdout}\n{test_cp.stderr}"
                        ),
                    )


if __name__ == "__main__":
    unittest.main()
