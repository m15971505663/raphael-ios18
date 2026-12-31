# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host contract/lifecycle tests for `tools/device ram-boot --observe` (T-FW-03).

Never touches real USB devices, cameras, network configuration, fixed UDP 5140
ports or flash: uses fake fastboot/ffmpeg shell scripts, temp sysfs trees,
loopback UDP sockets on ephemeral ports and per-test device lock files.
"""
from __future__ import annotations

import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
DEVICE_PATH = ROOT / "tools" / "device"
EVIDENCE_PATH = ROOT / "tools" / "evidence"
BOOT_PACK_DIR = ROOT / "boot" / "pack"
if str(BOOT_PACK_DIR) not in sys.path:
    sys.path.insert(0, str(BOOT_PACK_DIR))
from bootimg import pack_boot_image  # noqa: E402


def _load_module(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


device = _load_module("raphael_device_observe_ut", DEVICE_PATH)
evidence_tool = _load_module("raphael_evidence_observe_ut", EVIDENCE_PATH)
early_observe = _load_module(
    "raphael_early_observe_ut", ROOT / "tools" / "lib" / "early_observe.py"
)
file_lock = _load_module(
    "raphael_file_lock_observe_ut", ROOT / "tools" / "lib" / "file_lock.py"
)

SECRET_SERIAL = "SECRETSERIAL123456"
FAKE_DEVICES_SERIAL = "FAKEDEVSERIAL999"
FIXTURE_CURRENT_SHA = "a" * 64
FIXTURE_ROLLBACK_SHA = "b" * 64

FAKE_FASTBOOT = r"""#!/bin/sh
if [ -n "$FASTBOOT_LOG" ]; then printf '%s\n' "$*" >> "$FASTBOOT_LOG"; fi
case "$1" in
  devices)
    printf 'FAKEDEVSERIAL999\tfastboot\n'
    exit 0
    ;;
  boot)
    printf 'serialno: SECRETSERIAL123456\n' >&2
    if [ -n "$FASTBOOT_TRIGGER_FILE" ]; then
      : > "$FASTBOOT_TRIGGER_FILE"
    fi
    if [ -n "$FASTBOOT_FAIL" ]; then
      printf "Sending 'boot.img' FAILED (remote failure)\n" >&2
      exit 1
    fi
    printf "Sending 'boot.img' (8 KB)                         OKAY [  0.001s]\n" >&2
    printf "Booting                                            OKAY [  0.002s]\n" >&2
    exit 0
    ;;
  *)
    exit 9
    ;;
esac
"""


def _free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _scan_evidence(parent: Path):
    result = evidence_tool.scan_evidence_dir(parent)
    # Current tools/evidence returns (items, errors); tolerate a dict-shaped
    # return if merged from a parallel branch so both contract shapes work.
    if isinstance(result, tuple):
        return result[0], result[1]
    return result["items"], result["errors"]


def _alive_observer_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == "early-observe-udp" and t.is_alive()]


class RamBootObserveTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.fastboot = self.bin / "fastboot"
        self.fastboot.write_text(FAKE_FASTBOOT, encoding="utf-8")
        self.fastboot.chmod(0o755)
        self.lock_path = self.root / "device.lock"
        self._env_patcher = mock.patch.dict(
            os.environ,
            {
                "RAPHAEL_DEVICE_LOCK_PATH": str(self.lock_path),
                "PATH": str(self.bin),
            },
        )
        self._env_patcher.start()
        self.addCleanup(self._env_patcher.stop)

        self.image = self.root / "fixture-boot.img"
        self.image.write_bytes(
            pack_boot_image(
                kernel=b"\x01" * 64,
                ramdisk=b"\x02" * 32,
                header_version=0,
                kernel_addr=0x8000,
                ramdisk_addr=0x0,
                tags_addr=0x100,
                page_size=4096,
                name="raphael-fixture",
                cmdline="fixture=1",
            )
        )
        self.board = self.root / "board.toml"
        self.board.write_text(
            '[storage]\nboot_size_bytes = "0x8000000"\nsector_size = 4096\n',
            encoding="utf-8",
        )
        self.rollback = self.root / "rollback.json"
        self.rollback.write_text(
            json.dumps(
                {
                    "current": {"image": "boot-cur.img", "sha256": FIXTURE_CURRENT_SHA},
                    "rollback": [
                        {"image": "boot-rb.img", "sha256": FIXTURE_ROLLBACK_SHA}
                    ],
                }
            ),
            encoding="utf-8",
        )

    def _base_argv(
        self,
        *,
        port: int,
        observe: str = "1.0",
        evidence_root: Path | None = None,
        extra: list[str] | None = None,
    ) -> list[str]:
        ev_parent = evidence_root or (self.root / "evidence")
        argv = [
            "ram-boot",
            "--image",
            str(self.image),
            "--board",
            str(self.board),
            "--rollback-index",
            str(self.rollback),
            "--log-out",
            str(self.root / "logs" / f"ram-boot-{port}.log"),
            "--device-lock",
            str(self.lock_path),
            "--json",
        ]
        if observe is not None:
            argv += [
                "--observe",
                observe,
                "--udp-bind",
                "127.0.0.1",
                "--udp-port",
                str(port),
                "--evidence-dir",
                str(ev_parent),
            ]
        if extra:
            argv += extra
        return argv

    def _run_main(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = device.main(argv)
        return int(rc), out.getvalue(), err.getvalue()

    def _assert_evidence_contract(
        self,
        parent: Path,
        dir_name: str,
        expected_verdict: str,
        expected_task: str | None = None,
    ) -> dict:
        ev_path = parent / dir_name / "evidence.json"
        self.assertTrue(ev_path.is_file(), f"missing {ev_path}")
        data = json.loads(ev_path.read_text(encoding="utf-8"))
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["verdict"], expected_verdict)
        self.assertIn(data["verdict"], ("pass", "fail", "blocked", "warn"))
        self.assertEqual(data["readonly"], True)
        date_part, topic_part = dir_name[:10], dir_name[11:]
        self.assertEqual(data["date"], date_part)
        self.assertEqual(data["topic"], topic_part)
        self.assertEqual(ev_path.parent.name, f"{data['date']}-{data['topic']}")
        if expected_task is not None:
            self.assertEqual(data.get("task"), expected_task)

        items, errors = _scan_evidence(parent)
        self.assertEqual(errors, [], msg=f"tools/evidence errors: {errors}")
        self.assertEqual(len(items), 1, msg=f"unexpected items: {items}")
        self.assertEqual(items[0]["dir"], dir_name)
        self.assertEqual(items[0]["status"], expected_verdict)
        self.assertEqual(items[0]["date"], data["date"])
        self.assertEqual(items[0]["topic"], data["topic"])
        self.assertEqual(items[0]["task"], expected_task)
        return data

    def _start_udp_sender(
        self, marker: Path, port: int, packets: list[bytes], delay_s: float = 0.05
    ) -> threading.Thread:
        def _send() -> None:
            deadline = time.monotonic() + 5.0
            while not marker.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                for payload in packets:
                    sock.sendto(payload, ("127.0.0.1", port))
                    time.sleep(delay_s)

        thread = threading.Thread(target=_send, daemon=True)
        thread.start()
        return thread

    def test_udp_pass_cli_redaction_files_and_evidence_contract(self) -> None:
        """Catches: --observe breaking OKAY, missing pass verdict, wrong dir
        date/topic vs evidence.json, contract drift vs tools/evidence, or leaking
        serial values from fake fastboot output into evidence/logs/commands.txt.
        """
        port = _free_udp_port()
        ev_parent = self.root / "ev-parent"
        marker = self.root / "boot-trigger"
        sender = self._start_udp_sender(
            marker, port, [b"early kernel log one", b"early kernel log two", b"three"]
        )
        log_out = self.root / "ram-boot.log"
        cp = subprocess.run(
            [
                sys.executable,
                str(DEVICE_PATH),
                *self._base_argv(
                    port=port,
                    observe="1.2",
                    evidence_root=ev_parent,
                    extra=[
                        "--topic",
                        "m1-retry-check",
                        "--expect",
                        "udp",
                        "--task-id",
                        "T-FW-03",
                        "--log-out",
                        str(log_out),
                    ],
                ),
            ],
            cwd=str(self.root),
            env={
                **os.environ,
                "PATH": str(self.bin),
                "FASTBOOT_TRIGGER_FILE": str(marker),
            },
            capture_output=True,
            text=True,
            timeout=30,
        )
        sender.join(timeout=5)
        self.assertEqual(cp.returncode, 0, msg=f"stdout={cp.stdout}\nstderr={cp.stderr}")
        result = json.loads(cp.stdout)
        self.assertTrue(result["ok"])
        self.assertIn("observation", result)
        self.assertEqual(result["observation"]["verdict"], "pass")
        self.assertGreaterEqual(result["observation"]["udp_packets"], 3)
        self.assertEqual(result["observation"]["boot_stage_reached"], "boot-ok")

        dirs = [p for p in ev_parent.iterdir() if p.is_dir()]
        self.assertEqual(len(dirs), 1)
        ev_dir = dirs[0]
        self.assertTrue(ev_dir.name.endswith("-m1-retry-check"), ev_dir.name)
        data = self._assert_evidence_contract(
            ev_parent, ev_dir.name, "pass", expected_task="T-FW-03"
        )
        self.assertEqual(data["observation"]["verdict"], "pass")
        self.assertGreaterEqual(data["observation"]["udp_packets"], 3)

        timeline = [
            json.loads(line)
            for line in (ev_dir / "timeline.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        self.assertTrue(timeline)
        self.assertTrue(all("t_s" in item and "event" in item for item in timeline))
        self.assertEqual(timeline[0]["event"], "observe_start")
        self.assertEqual(timeline[-1]["event"], "observation_end")
        for t in timeline:
            self.assertIsInstance(t["t_s"], float)
            self.assertGreaterEqual(t["t_s"], 0.0)

        udp_log = (ev_dir / "logs" / "udp-5140.log").read_text(encoding="utf-8")
        self.assertIn("bytes=", udp_log)
        commands = (ev_dir / "commands.txt").read_text(encoding="utf-8")
        self.assertIn("ram-boot", commands)

        all_artifacts = (
            json.dumps(data)
            + json.dumps(timeline)
            + udp_log
            + commands
            + cp.stdout
            + cp.stderr
            + log_out.read_text(encoding="utf-8")
        )
        self.assertNotIn(SECRET_SERIAL, all_artifacts)
        self.assertNotIn(FAKE_DEVICES_SERIAL, all_artifacts)

    def test_explicit_dated_evidence_dir_uses_matching_date_topic(self) -> None:
        """Catches: basename `<date>-<topic>` overridden by --topic/UTC today so
        evidence.json date/topic diverge from directory name and fail tools/evidence.
        """
        port = _free_udp_port()
        parent = self.root / "dated-parent"
        dated = parent / "2026-12-30-explicit-topic"
        rc, out, err = self._run_main(
            self._base_argv(
                port=port,
                observe="0.4",
                evidence_root=dated,
                extra=["--topic", "different-topic", "--expect", "boot-okay"],
            )
        )
        self.assertEqual(rc, 0, msg=err)
        self.assertIn("observation", json.loads(out))
        data = self._assert_evidence_contract(
            parent, "2026-12-30-explicit-topic", "pass"
        )
        self.assertEqual(data["date"], "2026-12-30")
        self.assertEqual(data["topic"], "explicit-topic")
        self.assertFalse((parent / f"{data['date']}-different-topic").exists())

    def test_zero_udp_non_strict_passes_tool_fails_verdict_strict_fails_rc(self) -> None:
        """Catches: treating negative observation conclusion as tool crash, or
        reporting pass on zero UDP packets, or --strict ignored, or losing evidence
        when verdict is fail.
        """
        port = _free_udp_port()
        ev_parent = self.root / "zero-udp"
        rc, out, err = self._run_main(
            self._base_argv(
                port=port, observe="0.6", evidence_root=ev_parent, extra=["--topic", "udp-miss"]
            )
        )
        self.assertEqual(rc, device.EXIT_OK, msg=f"{out}\n{err}")
        result = json.loads(out)
        self.assertTrue(result["ok"])
        self.assertEqual(result["observation"]["verdict"], "fail")
        self.assertEqual(result["observation"]["udp_packets"], 0)
        dirs = list(ev_parent.iterdir())
        self.assertEqual(len(dirs), 1)
        self._assert_evidence_contract(ev_parent, dirs[0].name, "fail")

        strict_ev_parent = self.root / "zero-udp-strict"
        rc2, out2, err2 = self._run_main(
            self._base_argv(
                port=_free_udp_port(),
                observe="0.5",
                evidence_root=strict_ev_parent,
                extra=["--topic", "udp-strict", "--strict"],
            )
        )
        self.assertEqual(rc2, device.EXIT_FAIL, msg=f"{out2}\n{err2}")
        self.assertTrue(json.loads(out2)["ok"])
        dirs2 = list(strict_ev_parent.iterdir())
        self.assertEqual(len(dirs2), 1)
        self._assert_evidence_contract(
            parent=dirs2[0].parent, dir_name=dirs2[0].name, expected_verdict="fail"
        )

    def test_expect_none_and_usb_ecm_pure_verdict_rules(self) -> None:
        """Catches: expect=none ignored, expect=usb-ecm matching non-ECM devices,
        or fastboot failure overridden to pass by expect=none."""
        self.assertEqual(early_observe.compute_verdict("none", True, 0, False), "pass")
        self.assertEqual(early_observe.compute_verdict("boot-okay", True, 0, False), "pass")
        self.assertEqual(early_observe.compute_verdict("none", False, 5, True), "fail")
        self.assertEqual(early_observe.compute_verdict("usb-ecm", True, 0, False), "fail")
        self.assertEqual(early_observe.compute_verdict("usb-ecm", True, 0, True), "pass")

        port = _free_udp_port()
        ev_parent = self.root / "expect-none"
        rc, out, err = self._run_main(
            self._base_argv(
                port=port,
                observe="0.3",
                evidence_root=ev_parent,
                extra=["--expect", "none", "--topic", "none-ok"],
            )
        )
        self.assertEqual(rc, 0, msg=err)
        self.assertEqual(json.loads(out)["observation"]["verdict"], "pass")
        self._assert_evidence_contract(
            ev_parent, next(ev_parent.iterdir()).name, "pass"
        )

    def test_fastboot_failure_writes_fail_evidence_and_preserves_nonzero_rc(self) -> None:
        """Catches: fastboot boot failure still emitting verdict=pass, losing
        observation evidence on failure, or stalling for the full --observe window."""
        port = _free_udp_port()
        ev_parent = self.root / "boot-fail"
        start = time.monotonic()
        with mock.patch.dict(os.environ, {"FASTBOOT_FAIL": "1"}):
            rc, out, err = self._run_main(
                self._base_argv(
                    port=port,
                    observe="5",
                    evidence_root=ev_parent,
                    extra=["--expect", "none"],
                )
            )
        elapsed = time.monotonic() - start
        self.assertEqual(rc, device.EXIT_FAIL, msg=f"{out}\n{err}")
        self.assertLess(elapsed, 4.0, "failed boot should use bounded tail window")
        result = json.loads(out)
        self.assertFalse(result["ok"])
        self.assertEqual(result["observation"]["verdict"], "fail")
        self.assertEqual(result["observation"]["boot_stage_reached"], "fastboot-failed")
        self._assert_evidence_contract(
            ev_parent, next(ev_parent.iterdir()).name, "fail"
        )

    def test_no_camera_flag_never_queries_or_spawns_ffmpeg(self) -> None:
        """Catches: implicit camera/ffmpeg launch when --camera was not passed."""
        real_which = shutil.which
        real_popen = subprocess.Popen
        popen_argv: list[list[str]] = []
        which_queries: list[str] = []

        def spy_which(cmd, *args, **kwargs):
            which_queries.append(str(cmd))
            return real_which(cmd, *args, **kwargs)

        def spy_popen(argv, *args, **kwargs):
            popen_argv.append([str(a) for a in argv] if isinstance(argv, (list, tuple)) else [str(argv)])
            return real_popen(argv, *args, **kwargs)

        port = _free_udp_port()
        with mock.patch("shutil.which", side_effect=spy_which), mock.patch(
            "subprocess.Popen", side_effect=spy_popen
        ):
            rc, out, err = self._run_main(
                self._base_argv(port=port, observe="0.3", extra=["--expect", "boot-okay"])
            )
        self.assertEqual(rc, 0, msg=err)
        self.assertIn("fastboot", which_queries)
        self.assertNotIn("ffmpeg", which_queries)
        for argv in popen_argv:
            self.assertNotIn("ffmpeg", [Path(a).name for a in argv])
        self.assertFalse(json.loads(out)["observation"]["camera_requested"])

    def test_camera_requested_without_ffmpeg_records_warning_no_fake_frames(self) -> None:
        """Catches: --camera with missing ffmpeg spawning fake frames or raising
        unhandled exception instead of recording camera_available=False + warning."""
        cam_dir = self.root / "camera-missing"
        ev_parent = self.root / "camera-missing-ev"

        def fake_which(cmd, *args, **kwargs):
            if cmd == "ffmpeg":
                return None
            return str(self.fastboot) if cmd == "fastboot" else None

        with mock.patch("shutil.which", side_effect=fake_which):
            rc, out, err = self._run_main(
                self._base_argv(
                    port=_free_udp_port(),
                    observe="0.3",
                    evidence_root=ev_parent,
                    extra=["--expect", "boot-okay", "--camera", str(cam_dir)],
                )
            )
        self.assertEqual(rc, 0, msg=err)
        data = self._assert_evidence_contract(
            ev_parent, next(ev_parent.iterdir()).name, "pass"
        )
        self.assertTrue(data["observation"]["camera_requested"])
        self.assertFalse(data["observation"]["camera_available"])
        self.assertEqual(data["observation"]["camera_frames"], 0)
        self.assertTrue(any("ffmpeg" in w for w in data["warnings"]))
        self.assertEqual(list(cam_dir.glob("seq-*.jpg")) if cam_dir.exists() else [], [])

    def test_camera_requested_with_fake_ffmpeg_always_reaps_child(self) -> None:
        """Catches: ffmpeg child left running after observation finishes or on
        cleanup (simulated with a sleeping fake ffmpeg script, no real camera)."""
        fake_ffmpeg = self.root / "fake-ffmpeg-bin"
        fake_ffmpeg.write_text(
            '#!/bin/sh\nprintf "%s\\n" "$$" > "$FAKE_FFMPEG_PID_FILE"\nexec sleep 60\n',
            encoding="utf-8",
        )
        fake_ffmpeg.chmod(0o755)
        pid_file = self.root / "ffmpeg.pid"
        cam_dir = self.root / "camera-opt-in"
        real_which = shutil.which

        def fake_which(cmd, *args, **kwargs):
            if cmd == "ffmpeg":
                return str(fake_ffmpeg)
            return real_which(cmd, *args, **kwargs)

        with mock.patch.dict(os.environ, {"FAKE_FFMPEG_PID_FILE": str(pid_file)}), mock.patch(
            "shutil.which", side_effect=fake_which
        ):
            rc, out, err = self._run_main(
                self._base_argv(
                    port=_free_udp_port(),
                    observe="0.4",
                    evidence_root=self.root / "camera-ok-ev",
                    extra=["--expect", "boot-okay", "--camera", str(cam_dir)],
                )
            )
        self.assertEqual(rc, 0, msg=err)
        self.assertTrue(pid_file.is_file())
        pid = int(pid_file.read_text(encoding="utf-8").strip())
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        result = json.loads(out)
        self.assertTrue(result["observation"]["camera_available"])

    def test_usage_errors_exit_2_without_running_fastboot(self) -> None:
        """Catches: invalid topic/udp-port/observe or --evidence-dir/--camera
        without --observe proceeding to execute fastboot."""
        bad_cases = [
            ["--observe", "0"],
            ["--observe", "-1"],
            ["--observe", "nan"],
            ["--topic", "BAD!!", "--observe", "0.5"],
            ["--topic", "under_score", "--observe", "0.5"],
            ["--udp-port", "0", "--observe", "0.5"],
            ["--udp-port", "65536", "--observe", "0.5"],
            ["--task-id", "bad task id", "--observe", "0.5"],
            ["--evidence-dir", str(self.root / "ev-no-observe")],
            ["--camera", str(self.root / "cam-no-observe")],
        ]
        for extra in bad_cases:
            with self.subTest(extra=extra):
                base = [
                    "ram-boot",
                    "--image",
                    str(self.image),
                    "--board",
                    str(self.board),
                    "--rollback-index",
                    str(self.rollback),
                    "--log-out",
                    str(self.root / "usage-ram.log"),
                    "--device-lock",
                    str(self.lock_path),
                ]
                # Remove default valid --udp-port/--topic collisions from extra by
                # placing extra last (argparse keeps the last occurrence).
                with mock.patch.object(device, "run_captured") as m_rc, mock.patch.object(
                    device, "run_command_to_file"
                ) as m_file:
                    rc, out, err = self._run_main(base + extra)
                self.assertEqual(rc, device.EXIT_USAGE, msg=f"{extra}: {out} {err}")
                self.assertFalse(m_rc.called, f"fastboot boot ran for {extra}")
                self.assertFalse(m_file.called, f"fastboot devices ran for {extra}")
        self.assertFalse((self.root / "ev-no-observe").exists())

    def test_same_port_reuse_and_exception_cleanup_no_thread_or_socket_leak(self) -> None:
        """Catches: UDP socket or reader thread left open after normal close or
        evidence-write exception so a second --observe on the same port fails or
        misses packets."""
        self.assertEqual(_alive_observer_threads(), [])
        port = _free_udp_port()
        marker = self.root / "marker-leak-1"
        ev1 = self.root / "ev-run1"
        sender1 = self._start_udp_sender(marker, port, [b"first-run-packet"])
        with mock.patch.dict(os.environ, {"FASTBOOT_TRIGGER_FILE": str(marker)}):
            rc1, out1, err1 = self._run_main(
                self._base_argv(port=port, observe="0.8", evidence_root=ev1, extra=["--expect", "udp"])
            )
        sender1.join(timeout=3)
        self.assertEqual(rc1, 0, msg=f"{out1}\n{err1}")
        self.assertEqual(json.loads(out1)["observation"]["verdict"], "pass")
        self.assertEqual(_alive_observer_threads(), [])

        # Inject an OSError only for evidence.json writes to force complete()
        # down its failure path while other files/threads must still be cleaned.
        real_os_open = os.open

        def failing_open(path, flags, *args, **kwargs):
            if Path(path).name == "evidence.json":
                raise OSError("injected evidence write failure")
            return real_os_open(path, flags, *args, **kwargs)

        with mock.patch("os.open", side_effect=failing_open):
            rc_fail, _out_fail, err_fail = self._run_main(
                self._base_argv(
                    port=port, observe="0.4", evidence_root=self.root / "ev-fail-run"
                )
            )
        self.assertNotEqual(rc_fail, device.EXIT_OK)
        self.assertIn("observation evidence", err_fail)
        self.assertEqual(_alive_observer_threads(), [])

        # Second normal run on the exact same port must bind and receive packets.
        marker3 = self.root / "marker-leak-3"
        ev3 = self.root / "ev-run3"
        sender3 = self._start_udp_sender(marker3, port, [b"third-run-packet"])
        with mock.patch.dict(os.environ, {"FASTBOOT_TRIGGER_FILE": str(marker3)}):
            rc3, out3, err3 = self._run_main(
                self._base_argv(port=port, observe="0.8", evidence_root=ev3, extra=["--expect", "udp"])
            )
        sender3.join(timeout=3)
        self.assertEqual(rc3, 0, msg=f"{out3}\n{err3}")
        self.assertEqual(json.loads(out3)["observation"]["verdict"], "pass")
        self.assertEqual(_alive_observer_threads(), [])

    def test_outer_device_lock_held_while_observe_runs_and_no_self_deadlock(self) -> None:
        """Catches: --observe re-acquiring the global device lock (flock self-
        deadlock on a second fd) or releasing the outer lock during observation."""
        port = _free_udp_port()
        ev_parent = self.root / "lock-ev"
        marker = self.root / "lock-marker"
        sender = self._start_udp_sender(marker, port, [b"lock-check-udp"])
        outcome: dict[str, object] = {}

        def _runner() -> None:
            outcome["rc"] = self._run_main(
                self._base_argv(port=port, observe="1.2", evidence_root=ev_parent, extra=["--expect", "udp"])
            )

        with mock.patch.dict(os.environ, {"FASTBOOT_TRIGGER_FILE": str(marker)}):
            thread = threading.Thread(target=_runner, daemon=True)
            thread.start()
            deadline = time.monotonic() + 8.0
            while not marker.exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertTrue(marker.exists(), "fake fastboot boot never ran")
            # Observation window (1.2 s) is still in progress: outer lock must be held.
            lock_was_busy = False
            try:
                with file_lock.exclusive_file_lock(
                    self.lock_path, wait_s=0.0, label="probe"
                ):
                    lock_was_busy = False
            except file_lock.LockBusyError:
                lock_was_busy = True
            self.assertTrue(lock_was_busy, "outer device lock not held during --observe")
            thread.join(timeout=10.0)

        sender.join(timeout=3)
        self.assertFalse(thread.is_alive(), "device.main self-deadlocked under outer lock")
        self.assertIn("rc", outcome)
        rc, out, err = outcome["rc"]  # type: ignore[misc]
        self.assertEqual(rc, 0, msg=f"{out}\n{err}")
        self.assertEqual(json.loads(out)["observation"]["verdict"], "pass")

    def test_usb_ecm_sysfs_timeline_fastboot_lost_and_new_interface(self) -> None:
        """Catches: USB VID:PID baseline diff not detecting fastboot loss / new
        ECM gadget, missing net interface tracking, or usb-ecm verdict mismatch."""
        usb_root = self.root / "sysfs-usb"
        net_root = self.root / "sysfs-net"
        fastboot_dev = usb_root / "1-1"
        fastboot_dev.mkdir(parents=True)
        (fastboot_dev / "idVendor").write_text("18d1\n", encoding="utf-8")
        (fastboot_dev / "idProduct").write_text("d00d\n", encoding="utf-8")
        # Incomplete sysfs entry (no idProduct) must be ignored without error.
        incomplete = usb_root / "1-broken"
        incomplete.mkdir()
        (incomplete / "idVendor").write_text("abcd\n", encoding="utf-8")
        (net_root / "lo").mkdir(parents=True)

        self.assertEqual(early_observe.read_usb_ids(usb_root), frozenset({"18d1:d00d"}))
        self.assertEqual(early_observe.read_net_ifaces(net_root), frozenset({"lo"}))

        port = _free_udp_port()
        ev_parent = self.root / "ecm-ev"
        opts = early_observe.ObservationOptions(
            duration_s=0.8,
            expect="usb-ecm",
            udp_bind="127.0.0.1",
            udp_port=port,
            evidence_root=ev_parent,
            topic="ecm-observe",
            sysfs_usb_root=usb_root,
            sysfs_net_root=net_root,
            sample_interval_s=0.05,
        )
        obs = early_observe.EarlyObserver(opts)
        obs.start()
        try:
            time.sleep(0.15)
            shutil.rmtree(fastboot_dev)
            time.sleep(0.15)
            ecm_dev = usb_root / "2-1"
            ecm_dev.mkdir()
            (ecm_dev / "idVendor").write_text("1209\n", encoding="utf-8")
            (ecm_dev / "idProduct").write_text("0001\n", encoding="utf-8")
            (net_root / "enxtest0").mkdir()
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.sendto(b"ecm log line", ("127.0.0.1", port))
            summary = obs.complete({"ok": True, "image_sha256": "0" * 64})
        finally:
            obs.close_resources()

        self.assertEqual(summary["verdict"], "pass")
        self.assertTrue(summary["usb_ecm_seen"])
        self.assertIsNotNone(summary["usb_fastboot_lost_s"])
        self.assertIn("1209:0001", summary["usb_new_ids"])
        self.assertIn("1209:0001", summary["usb_new_first_seen_s"])
        self.assertIn("enxtest0", summary["net_ifaces_added"])
        self.assertGreaterEqual(summary["udp_packets"], 1)

        events = [
            json.loads(line)["event"]
            for line in (obs.evidence_dir / "timeline.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        self.assertIn("usb_state", events)
        self.assertIn("net_ifaces", events)
        self.assertIn("udp_first_packet", events)
        self._assert_evidence_contract(ev_parent, f"{obs.date}-ecm-observe", "pass")

    def test_without_observe_result_fields_unchanged(self) -> None:
        """Catches: non-observe ram-boot result gaining new fields or failing to
        return original exit code / output shape."""
        log_out = self.root / "plain.log"
        argv = [
            "ram-boot",
            "--image",
            str(self.image),
            "--board",
            str(self.board),
            "--rollback-index",
            str(self.rollback),
            "--log-out",
            str(log_out),
            "--device-lock",
            str(self.lock_path),
            "--json",
        ]
        rc, out, err = self._run_main(argv)
        self.assertEqual(rc, 0, msg=err)
        result = json.loads(out)
        expected_keys = {
            "ok", "mode", "image", "image_sha256", "image_size", "header_version",
            "page_size", "board", "board_boot_size_bytes", "rollback_index",
            "rollback_current_sha256", "rollback_count", "rollback_index_sha256",
            "fastboot_rc", "timed_out", "okay_seen", "log", "error", "fastboot_output",
        }
        self.assertEqual(set(result.keys()), expected_keys)
        self.assertNotIn("observation", result)

    def test_parser_defaults_and_help_flags(self) -> None:
        """Catches: --observe options missing from parser or wrong defaults."""
        parser = device.build_parser(ROOT)
        args = parser.parse_args(["ram-boot", "--image", "x.img"])
        self.assertIsNone(args.observe)
        self.assertIsNone(args.evidence_dir)
        self.assertEqual(args.topic, "m1-ram-observe")
        self.assertEqual(args.udp_port, 5140)
        self.assertIsNone(args.camera)
        self.assertEqual(args.expect, "udp")
        self.assertFalse(args.strict)
        self.assertIsNone(args.task_id)
        cp = subprocess.run(
            [sys.executable, str(DEVICE_PATH), "ram-boot", "--help"],
            capture_output=True,
            text=True,
            check=True,
        )
        for flag in (
            "--observe", "--evidence-dir", "--topic", "--udp-bind", "--udp-port",
            "--camera", "--expect", "--strict", "--task-id",
        ):
            self.assertIn(flag, cp.stdout)

    def test_default_evidence_dir_is_workspace_sibling_not_repo(self) -> None:
        """Catches: default evidence dir polluting repo with untracked 调试记录/."""
        root = Path("/tmp/fixture-main-repo")
        args = device.build_parser(root).parse_args(
            ["ram-boot", "--image", "x.img", "--observe", "1"]
        )
        settings = device.Settings(root=root, command_timeout=10.0)
        opts = device._parse_ram_observe_options(args, settings)
        self.assertIsNotNone(opts)
        self.assertEqual(opts.evidence_root, root.parent / "调试记录")
        self.assertNotEqual(opts.evidence_root, root / "调试记录")


if __name__ == "__main__":
    unittest.main()
