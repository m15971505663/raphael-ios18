"""Host tests for the tools/device tool (T-M1-04, T-M1-21).

These tests catch: piped `fastboot getvar all` output, preflight stopping after
the first failure, relative log output paths, wrong SSH fallback order or
re-running a connected remote command, missing timeouts/recovery hints,
spoofed unimplemented commands, hardcoded private defaults, and for ram-boot:
accepting missing/invalid/oversized images, bypassing fastboot-mode checks,
missing OKAY carried on stderr, leaking serial/MAC values, modifying the
rollback index, calling any fastboot flash/erase/format/oem/fetch/reboot
command, leaking child processes on timeout, or writing non-absolute logs.
"""
from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.util
import json
import os
import re
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEVICE = ROOT / "tools" / "device"
BOARD = ROOT / "boards" / "raphael" / "board.toml"
BOOT_PACK_DIR = ROOT / "boot" / "pack"
if str(BOOT_PACK_DIR) not in sys.path:
    sys.path.insert(0, str(BOOT_PACK_DIR))
from bootimg import pack_boot_image  # noqa: E402

FIXTURE_CURRENT_SHA = "a" * 64
FIXTURE_ROLLBACK_SHA = "b" * 64

MOCK_FASTBOOT = r"""#!/bin/sh
if [ -n "$FASTBOOT_LOG" ]; then printf '%s\n' "$*" >> "$FASTBOOT_LOG"; fi
cmd="$1"
case "$cmd" in
  devices)
    if [ -n "$FASTBOOT_DEVICES_SLEEP" ]; then /bin/sleep "$FASTBOOT_DEVICES_SLEEP"; fi
    if [ -n "$FASTBOOT_DEVICES_OUT" ]; then printf '%s\n' "$FASTBOOT_DEVICES_OUT"; fi
    exit "${FASTBOOT_DEVICES_RC:-0}"
    ;;
  boot)
    if [ -n "$FASTBOOT_BOOT_SLEEP" ]; then
      /bin/sleep "$FASTBOOT_BOOT_SLEEP" &
      child=$!
      if [ -n "$FASTBOOT_BOOT_CHILD_PID_FILE" ]; then
        printf '%s\n' "$child" > "$FASTBOOT_BOOT_CHILD_PID_FILE"
      fi
      wait "$child"
    fi
    if [ -n "$FASTBOOT_BOOT_STDOUT" ]; then printf '%s\n' "$FASTBOOT_BOOT_STDOUT"; fi
    if [ -n "$FASTBOOT_BOOT_STDERR" ]; then printf '%s\n' "$FASTBOOT_BOOT_STDERR" >&2; fi
    exit "${FASTBOOT_BOOT_RC:-0}"
    ;;
  getvar)
    if [ -n "$FASTBOOT_GETVAR_SLEEP" ]; then /bin/sleep "$FASTBOOT_GETVAR_SLEEP"; fi
    if [ "${FASTBOOT_CHECKS_REGULAR_STDOUT:-0}" = "1" ]; then
      if [ ! -f "/proc/$$/fd/1" ]; then
        if [ -n "$FASTBOOT_PIPE_MARKER" ]; then printf 'piped\n' >> "$FASTBOOT_PIPE_MARKER"; fi
        exit 9
      fi
    fi
    if [ -n "$FASTBOOT_GETVAR_FIXTURE" ]; then /bin/cat "$FASTBOOT_GETVAR_FIXTURE"; fi
    exit "${FASTBOOT_GETVAR_RC:-0}"
    ;;
  flash|erase|format|oem|fetch|reboot)
    if [ -n "$FASTBOOT_FORBIDDEN_MARKER" ]; then printf '%s\n' "$*" >> "$FASTBOOT_FORBIDDEN_MARKER"; fi
    exit 7
    ;;
  *)
    exit 8
    ;;
esac
"""

MOCK_SSH = r"""#!/bin/sh
if [ -n "$SSH_LOG" ]; then printf '%s\n' "$*" >> "$SSH_LOG"; fi
for arg in "$@"; do
  if [ -n "$SSH_TIMEOUT_TARGET" ] && [ "$arg" = "$SSH_TIMEOUT_TARGET" ]; then
    /bin/sleep 5
    exit 255
  fi
  if [ -n "$SSH_FAIL_TARGET" ] && [ "$arg" = "$SSH_FAIL_TARGET" ]; then
    echo "ssh: connect to host fixture port 22: Connection refused" >&2
    exit 255
  fi
  if [ -n "$SSH_REMOTE_FAIL_TARGET" ] && [ "$arg" = "$SSH_REMOTE_FAIL_TARGET" ]; then
    echo "remote-command-failed"
    exit "${SSH_REMOTE_FAIL_RC:-7}"
  fi
  if [ -n "$SSH_OK_TARGET" ] && [ "$arg" = "$SSH_OK_TARGET" ]; then
    echo "fixture-remote-ok"
    exit 0
  fi
done
exit 255
"""


class DeviceToolTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self._write_mock("fastboot", MOCK_FASTBOOT)
        self._write_mock("ssh", MOCK_SSH)
        self.env = {
            "PATH": str(self.bin),
            "RAPHAEL_DEVICE_LOCK_PATH": str(self.root / "test-device.lock"),
        }
        self._env_patcher = unittest.mock.patch.dict(
            os.environ,
            {"RAPHAEL_DEVICE_LOCK_PATH": str(self.root / "test-device.lock")},
        )
        self._env_patcher.start()
        self.key = self.root / "fixture-identity"
        self.key.write_text("fixture dummy identity file\n", encoding="utf-8")

    def tearDown(self) -> None:
        self._env_patcher.stop()
        self.tmp.cleanup()

    def _write_mock(self, name: str, body: str) -> Path:
        path = self.bin / name
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)
        return path

    def _run(
        self,
        args: list[str],
        extra_env: dict[str, str] | None = None,
        cwd: Path | None = None,
        timeout: float = 10,
    ) -> subprocess.CompletedProcess[str]:
        env = dict(self.env)
        if extra_env:
            env.update({key: str(value) for key, value in extra_env.items()})
        return subprocess.run(
            [sys.executable, str(DEVICE), *args],
            cwd=str(cwd or self.root),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def _getvar_fixture(self, text: str) -> Path:
        path = self.root / "getvar-fixture.txt"
        path.write_text(text, encoding="utf-8")
        return path

    def _rollback_index(self) -> Path:
        path = self.root / "rollback-index.json"
        path.write_text(
            json.dumps(
                {
                    "current": {
                        "image": "boot-current.img",
                        "sha256": FIXTURE_CURRENT_SHA,
                    },
                    "rollback": [
                        {
                            "image": "boot-rollback.img",
                            "sha256": FIXTURE_ROLLBACK_SHA,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        return path

    def _backup_reference(self) -> Path:
        path = self.root / "backup-reference.txt"
        path.write_text("fixture backup reference\n", encoding="utf-8")
        return path

    def _boot_image(self, version: int, name: str = "fixture-boot.img") -> Path:
        if version == 0:
            data = pack_boot_image(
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
        else:
            data = pack_boot_image(
                kernel=b"\x01" * 64,
                ramdisk=b"\x02" * 32,
                dtb=b"\x03" * 48,
                header_version=2,
                kernel_addr=0x8000,
                ramdisk_addr=0x1000000,
                tags_addr=0x100,
                dtb_addr=0x2000000,
                page_size=4096,
                name="raphael-fixture",
                cmdline="fixture=1",
            )
        path = self.root / name
        path.write_bytes(data)
        return path

    def _small_board(self, boot_size: str = "0x1000") -> Path:
        path = self.root / "small-board.toml"
        path.write_text(
            "[storage]\n"
            f'boot_size_bytes = "{boot_size}"\n'
            "sector_size = 4096\n",
            encoding="utf-8",
        )
        return path

    def _wait_process_dead(self, pid: int, timeout: float = 1.5) -> bool:
        deadline = time.monotonic() + timeout
        while True:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            except PermissionError:
                pass
            stat_path = Path(f"/proc/{pid}/stat")
            if stat_path.exists():
                fields = stat_path.read_text(encoding="utf-8").split()
                if len(fields) > 2 and fields[2] == "Z":
                    return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.02)

    def _ram_boot_env(self, **extra: str) -> dict[str, str]:
        env = {
            "FASTBOOT_DEVICES_OUT": "fixture-device\tfastboot",
            "FASTBOOT_BOOT_STDERR": (
                "Sending 'boot.img' (8 KB)                         OKAY [  0.001s]\n"
                "Booting                                            OKAY [  0.002s]\n"
                "Finished. Total time: 0.003s"
            ),
        }
        env.update(extra)
        return env

    def test_state_fastboot_branch(self) -> None:
        ssh_log = self.root / "ssh.log"
        cp = self._run(
            ["state", "--usb-target", "fixture-usb@host"],
            {
                "FASTBOOT_DEVICES_OUT": "fixture-device fastboot",
                "SSH_LOG": str(ssh_log),
                "SSH_OK_TARGET": "fixture-usb@host",
            },
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertIn("state: fastboot", cp.stdout)
        self.assertNotIn("fixture-device", cp.stdout)
        self.assertFalse(ssh_log.exists())

    def test_state_usb_ssh_branch(self) -> None:
        ssh_log = self.root / "ssh.log"
        cp = self._run(
            [
                "state",
                "--usb-target",
                "fixture-usb@host",
                "--wifi-target",
                "fixture-wifi@host",
            ],
            {
                "SSH_LOG": str(ssh_log),
                "SSH_OK_TARGET": "fixture-usb@host",
            },
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertIn("state: usb-ssh", cp.stdout)
        lines = ssh_log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("fixture-usb@host", lines[0])
        self.assertNotIn("fixture-wifi@host", lines[0])

    def test_state_wifi_ssh_fallback_branch(self) -> None:
        ssh_log = self.root / "ssh.log"
        cp = self._run(
            [
                "state",
                "--usb-target",
                "fixture-usb@host",
                "--wifi-target",
                "fixture-wifi@host",
            ],
            {
                "SSH_LOG": str(ssh_log),
                "SSH_FAIL_TARGET": "fixture-usb@host",
                "SSH_OK_TARGET": "fixture-wifi@host",
            },
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertIn("state: wifi-ssh", cp.stdout)
        lines = ssh_log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn("fixture-usb@host", lines[0])
        self.assertIn("fixture-wifi@host", lines[1])

    def test_state_offline_without_targets(self) -> None:
        cp = self._run(["state"])
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertIn("state: offline", cp.stdout)
        self.assertIn("no SSH target configured", cp.stdout)

    def test_state_offline_when_probes_fail(self) -> None:
        cp = self._run(
            [
                "state",
                "--usb-target",
                "fixture-usb@host",
                "--wifi-target",
                "fixture-wifi@host",
            ]
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertIn("state: offline", cp.stdout)

    def test_state_fastboot_timeout_fails_with_hint(self) -> None:
        start = time.monotonic()
        cp = self._run(
            ["state", "--command-timeout", "0.2"],
            {"FASTBOOT_DEVICES_SLEEP": "5"},
        )
        elapsed = time.monotonic() - start
        self.assertNotEqual(cp.returncode, 0)
        self.assertLess(elapsed, 3.0)
        self.assertIn("timed out", cp.stderr)
        self.assertIn("Power + Volume Down", cp.stderr)

    def test_preflight_success_and_getvar_redirected_to_file(self) -> None:
        getvar = self._getvar_fixture(
            "(bootloader) unlocked: yes\n"
            "(bootloader) battery-voltage: 4100mV\n"
            "(bootloader) battery-soc: 80%\n"
            "(bootloader) serialno: fixture-not-real-serial\n"
            "(bootloader) Finished. Total time: 0.010s\n"
        )
        pipe_marker = self.root / "pipe-marker.txt"
        fastboot_log = self.root / "fastboot.log"
        rollback = self._rollback_index()
        backup = self._backup_reference()
        cp = self._run(
            [
                "preflight",
                "--getvar-out",
                "relative-getvar.txt",
                "--rollback-index",
                str(rollback),
                "--backup-reference",
                str(backup),
            ],
            {
                "FASTBOOT_DEVICES_OUT": "fixture-device fastboot",
                "FASTBOOT_GETVAR_FIXTURE": str(getvar),
                "FASTBOOT_CHECKS_REGULAR_STDOUT": "1",
                "FASTBOOT_PIPE_MARKER": str(pipe_marker),
                "FASTBOOT_LOG": str(fastboot_log),
            },
        )
        self.assertEqual(cp.returncode, 0, msg=f"stdout={cp.stdout}\nstderr={cp.stderr}")
        self.assertIn("preflight: OK", cp.stdout)
        self.assertIn("OK:   fastboot: device detected", cp.stdout)
        self.assertIn("OK:   unlock: yes", cp.stdout)
        self.assertIn("OK:   battery:", cp.stdout)
        self.assertIn("OK:   rollback:", cp.stdout)
        self.assertIn("OK:   backup:", cp.stdout)
        self.assertNotIn("fixture-not-real-serial", cp.stdout + cp.stderr)
        self.assertFalse(pipe_marker.exists(), "fastboot getvar all must not be piped")
        getvar_out = self.root / "relative-getvar.txt"
        self.assertTrue(getvar_out.is_file())
        self.assertEqual(stat.S_IMODE(getvar_out.stat().st_mode), 0o600)
        self.assertEqual(
            fastboot_log.read_text(encoding="utf-8").splitlines(),
            ["devices", "getvar all"],
        )

    def test_preflight_aggregates_all_failures(self) -> None:
        getvar = self._getvar_fixture(
            "(bootloader) unlocked: no\n"
            "(bootloader) battery-voltage: 0mV\n"
        )
        cp = self._run(
            [
                "preflight",
                "--rollback-index",
                str(self.root / "missing-rollback.json"),
                "--backup-reference",
                str(self.root / "missing-backup.txt"),
            ],
            {
                "FASTBOOT_DEVICES_OUT": "fixture-device fastboot",
                "FASTBOOT_GETVAR_FIXTURE": str(getvar),
            },
        )
        self.assertNotEqual(cp.returncode, 0)
        joined = cp.stdout + "\n" + cp.stderr
        self.assertIn("FAIL: unlock:", joined)
        self.assertIn("FAIL: battery:", joined)
        self.assertIn("FAIL: rollback:", joined)
        self.assertIn("FAIL: backup:", joined)
        self.assertIn("preflight: FAIL (4 failure(s))", cp.stdout)

    def test_preflight_no_fastboot_device_fails_without_waiting(self) -> None:
        rollback = self._rollback_index()
        backup = self._backup_reference()
        start = time.monotonic()
        cp = self._run(
            [
                "preflight",
                "--rollback-index",
                str(rollback),
                "--backup-reference",
                str(backup),
            ]
        )
        elapsed = time.monotonic() - start
        self.assertNotEqual(cp.returncode, 0)
        self.assertLess(elapsed, 3.0)
        joined = cp.stdout + "\n" + cp.stderr
        self.assertIn("FAIL: fastboot: no device in fastboot mode", joined)
        self.assertIn("OK:   rollback:", cp.stdout)
        self.assertIn("OK:   backup:", cp.stdout)

    def test_preflight_no_fastboot_aggregates_host_record_failures(self) -> None:
        empty_bin = self.root / "empty-bin"
        empty_bin.mkdir()
        cp = self._run(
            [
                "preflight",
                "--rollback-index",
                str(self.root / "missing-rollback.json"),
                "--backup-reference",
                str(self.root / "missing-backup.txt"),
            ],
            {"PATH": str(empty_bin)},
        )
        self.assertNotEqual(cp.returncode, 0)
        joined = cp.stdout + "\n" + cp.stderr
        self.assertIn("FAIL: fastboot: not found in PATH", joined)
        self.assertIn("FAIL: rollback:", joined)
        self.assertIn("FAIL: backup:", joined)

    def test_preflight_getvar_timeout_fails_with_hint(self) -> None:
        rollback = self._rollback_index()
        backup = self._backup_reference()
        start = time.monotonic()
        cp = self._run(
            [
                "preflight",
                "--command-timeout",
                "0.2",
                "--rollback-index",
                str(rollback),
                "--backup-reference",
                str(backup),
            ],
            {
                "FASTBOOT_DEVICES_OUT": "fixture-device fastboot",
                "FASTBOOT_GETVAR_SLEEP": "5",
            },
        )
        elapsed = time.monotonic() - start
        self.assertNotEqual(cp.returncode, 0)
        self.assertLess(elapsed, 3.0)
        self.assertIn("timed out", cp.stderr)
        self.assertIn("Power + Volume Down", cp.stderr)

    def test_logs_relative_out_is_absolute_and_receives_udp(self) -> None:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        expected = (self.root / "logs" / "kernel.log").resolve()
        proc = subprocess.Popen(
            [
                sys.executable,
                str(DEVICE),
                "logs",
                "--bind",
                "127.0.0.1",
                "--port",
                str(port),
                "--duration",
                "2",
                "--out",
                "logs/kernel.log",
            ],
            cwd=str(self.root),
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            lines: list[str] = []
            for _ in range(2):
                line = proc.stdout.readline()
                if not line:
                    break
                lines.append(line)
            saw_listening = any(line.startswith("listening:") for line in lines)
            if not saw_listening:
                proc.kill()
                _out, err_probe = proc.communicate()
                self.fail(f"logs did not start listening: lines={lines} stderr={err_probe}")
            sender = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sender.sendto(b"fixture-kernel-log-line\n", ("127.0.0.1", port))
            sender.close()
            out, err = proc.communicate(timeout=5)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
        combined = "".join(lines) + out
        self.assertEqual(proc.returncode, 0, msg=f"stdout={combined}\nstderr={err}")
        self.assertTrue(expected.is_file())
        self.assertIn(f"log: {expected}", combined)
        self.assertIn("log: /", combined)
        self.assertIn(b"fixture-kernel-log-line", expected.read_bytes())

    def test_logs_no_packets_timeout_fails_with_hint(self) -> None:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
        probe.close()
        out_path = self.root / "logs" / "empty.log"
        cp = self._run(
            [
                "logs",
                "--bind",
                "127.0.0.1",
                "--port",
                str(port),
                "--duration",
                "0.2",
                "--out",
                str(out_path),
            ]
        )
        self.assertNotEqual(cp.returncode, 0)
        self.assertIn("no UDP packets received", cp.stderr)
        self.assertIn("USB CDC-ECM", cp.stderr)
        self.assertTrue(out_path.is_file())
        self.assertEqual(out_path.read_bytes(), b"")

    def test_ssh_usb_first_then_wifi_fallback(self) -> None:
        ssh_log = self.root / "ssh.log"
        cp = self._run(
            [
                "ssh",
                "--usb-target",
                "fixture-usb@host",
                "--wifi-target",
                "fixture-wifi@host",
                "--identity",
                str(self.key),
                "--",
                "echo",
                "hello",
            ],
            {
                "SSH_LOG": str(ssh_log),
                "SSH_FAIL_TARGET": "fixture-usb@host",
                "SSH_OK_TARGET": "fixture-wifi@host",
            },
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertIn("fixture-remote-ok", cp.stdout)
        self.assertIn("connected via wifi-ssh", cp.stderr)
        lines = ssh_log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 2)
        self.assertIn("fixture-usb@host", lines[0])
        self.assertNotIn("fixture-wifi@host", lines[0])
        self.assertIn("fixture-wifi@host", lines[1])
        self.assertIn("echo hello", lines[0])
        self.assertIn(str(self.key.resolve()), lines[0])

    def test_ssh_usb_success_does_not_try_wifi(self) -> None:
        ssh_log = self.root / "ssh.log"
        cp = self._run(
            [
                "ssh",
                "--usb-target",
                "fixture-usb@host",
                "--wifi-target",
                "fixture-wifi@host",
                "--",
                "true",
            ],
            {
                "SSH_LOG": str(ssh_log),
                "SSH_OK_TARGET": "fixture-usb@host",
            },
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertIn("connected via usb-ssh", cp.stderr)
        lines = ssh_log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("fixture-usb@host", lines[0])
        self.assertNotIn("fixture-wifi@host", lines[0])

    def test_ssh_connected_remote_failure_does_not_rerun_on_wifi(self) -> None:
        ssh_log = self.root / "ssh.log"
        cp = self._run(
            [
                "ssh",
                "--usb-target",
                "fixture-usb@host",
                "--wifi-target",
                "fixture-wifi@host",
                "--",
                "false",
            ],
            {
                "SSH_LOG": str(ssh_log),
                "SSH_REMOTE_FAIL_TARGET": "fixture-usb@host",
                "SSH_OK_TARGET": "fixture-wifi@host",
            },
        )
        self.assertEqual(cp.returncode, 7)
        self.assertIn("remote-command-failed", cp.stdout)
        lines = ssh_log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("fixture-usb@host", lines[0])

    def test_ssh_targets_from_env_and_config(self) -> None:
        ssh_log = self.root / "ssh.log"
        cp = self._run(
            ["ssh", "--", "echo", "env"],
            {
                "SSH_LOG": str(ssh_log),
                "SSH_OK_TARGET": "env-usb@host",
                "RAPHAEL_DEVICE_USB_TARGET": "env-usb@host",
            },
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertIn("connected via usb-ssh", cp.stderr)

        cfg = self.root / "device-config.toml"
        cfg.write_text(
            'wifi_ssh_target = "config-wifi@host"\n'
            f'ssh_identity = "{self.key.resolve()}"\n',
            encoding="utf-8",
        )
        cp = self._run(
            ["ssh", "--config", str(cfg), "--", "echo", "config"],
            {
                "SSH_LOG": str(ssh_log),
                "SSH_OK_TARGET": "config-wifi@host",
            },
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        self.assertIn("connected via wifi-ssh", cp.stderr)

    def test_ssh_no_target_fails(self) -> None:
        cp = self._run(["ssh", "--", "true"])
        self.assertNotEqual(cp.returncode, 0)
        self.assertIn("no SSH target configured", cp.stderr)

    def test_ssh_timeout_fails_with_hint_and_kills_child(self) -> None:
        start = time.monotonic()
        cp = self._run(
            [
                "ssh",
                "--usb-target",
                "fixture-usb@host",
                "--command-timeout",
                "0.2",
                "--",
                "true",
            ],
            {"SSH_TIMEOUT_TARGET": "fixture-usb@host"},
        )
        elapsed = time.monotonic() - start
        self.assertNotEqual(cp.returncode, 0)
        self.assertLess(elapsed, 3.0)
        self.assertIn("timed out", cp.stderr)
        self.assertIn("verify the USB CDC-ECM link", cp.stderr)

    def test_unimplemented_commands_fail_explicitly(self) -> None:
        for command in ("flash-boot", "erase"):
            cp = self._run([command])
            self.assertEqual(cp.returncode, 2, msg=command)
            self.assertIn("not implemented", cp.stderr)
            self.assertIn("no device state was changed", cp.stderr)

    def test_help_lists_read_only_commands_without_private_defaults(self) -> None:
        cp = self._run(["--help"])
        self.assertEqual(cp.returncode, 0)
        for command in (
            "state",
            "preflight",
            "ram-boot",
            "logs",
            "ssh",
            "overlay",
            "shot",
            "reboot",
            "smoke",
        ):
            self.assertIn(command, cp.stdout)
        self.assertIn("RAM-only", cp.stdout)
        source = DEVICE.read_text(encoding="utf-8")
        for forbidden in (
            "/home/",
            "/Users/",
            "~/.ssh",
            "id_rsa",
            "id_ed25519",
            "192.168.7.",
            "-----BEGIN",
        ):
            self.assertNotIn(forbidden, source)
            self.assertNotIn(forbidden, cp.stdout)
        self.assertIsNone(
            re.search(r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:])", source)
        )


    def test_ram_boot_v2_success_okay_on_stderr_json_log_redacted(self) -> None:
        image = self._boot_image(2)
        rollback = self._rollback_index()
        rollback_before = rollback.read_bytes()
        fastboot_log = self.root / "fastboot.log"
        forbidden_marker = self.root / "forbidden.log"
        secret = "fixture-not-real-serial"
        mac = "aa:bb:cc:dd:ee:ff"
        cp = self._run(
            [
                "ram-boot",
                "--image",
                "fixture-boot.img",
                "--board",
                str(BOARD),
                "--rollback-index",
                str(rollback),
                "--log-out",
                "logs/ram-boot.log",
                "--json",
            ],
            self._ram_boot_env(
                FASTBOOT_BOOT_STDERR=(
                    f"serialno: {secret}\n"
                    "Sending 'boot.img' (8 KB)   OKAY [  0.001s]\n"
                    f"link mac {mac}\n"
                    "Booting                     OKAY [  0.002s]\n"
                    "Finished. Total time: 0.003s"
                ),
                FASTBOOT_LOG=str(fastboot_log),
                FASTBOOT_FORBIDDEN_MARKER=str(forbidden_marker),
            ),
        )
        self.assertEqual(cp.returncode, 0, msg=f"stdout={cp.stdout}\nstderr={cp.stderr}")
        data = json.loads(cp.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["mode"], "ram-only")
        self.assertEqual(data["header_version"], 2)
        self.assertEqual(data["page_size"], 4096)
        self.assertEqual(data["image_size"], image.stat().st_size)
        self.assertEqual(
            data["image_sha256"], hashlib.sha256(image.read_bytes()).hexdigest()
        )
        self.assertEqual(data["board_boot_size_bytes"], 0x8000000)
        self.assertTrue(data["okay_seen"])
        self.assertEqual(data["fastboot_rc"], 0)
        self.assertFalse(data["timed_out"])
        self.assertEqual(data["rollback_current_sha256"], FIXTURE_CURRENT_SHA)
        self.assertEqual(data["rollback_count"], 1)
        self.assertEqual(
            data["rollback_index_sha256"], hashlib.sha256(rollback_before).hexdigest()
        )
        expected_log = (self.root / "logs" / "ram-boot.log").resolve()
        self.assertEqual(data["log"], str(expected_log))
        joined_output = "\n".join(data["fastboot_output"])
        self.assertIn("OKAY", joined_output)
        self.assertIn("<redacted>", joined_output)
        self.assertIn("<redacted-mac>", joined_output)
        log_text = expected_log.read_text(encoding="utf-8")
        self.assertNotIn(secret, cp.stdout + cp.stderr + log_text)
        self.assertNotIn(mac, cp.stdout + cp.stderr + log_text)
        self.assertTrue(expected_log.is_file())
        self.assertEqual(stat.S_IMODE(expected_log.stat().st_mode), 0o600)
        self.assertIn("mode=ram-only", log_text)
        self.assertIn(f"rollback_current_sha256={FIXTURE_CURRENT_SHA}", log_text)
        self.assertIn("rollback_count=1", log_text)
        self.assertIn("status=success", log_text)
        self.assertIn("okay_seen=true", log_text)
        self.assertEqual(rollback.read_bytes(), rollback_before)
        self.assertEqual(
            fastboot_log.read_text(encoding="utf-8").splitlines(),
            ["devices", f"boot {image.resolve()}"],
        )
        self.assertFalse(forbidden_marker.exists())

    def test_ram_boot_v0_success_human_output_and_absolute_log(self) -> None:
        image = self._boot_image(0)
        rollback = self._rollback_index()
        fastboot_log = self.root / "fastboot.log"
        cp = self._run(
            [
                "ram-boot",
                "--image",
                str(image),
                "--board",
                str(BOARD),
                "--rollback-index",
                str(rollback),
                "--log-out",
                "nested/ram.log",
            ],
            self._ram_boot_env(
                FASTBOOT_LOG=str(fastboot_log),
                FASTBOOT_BOOT_STDOUT="Booting OKAY [  0.001s]",
                FASTBOOT_BOOT_STDERR="",
            ),
        )
        self.assertEqual(cp.returncode, 0, msg=cp.stderr)
        expected_log = (self.root / "nested" / "ram.log").resolve()
        self.assertIn("ram-boot: OK", cp.stdout)
        self.assertIn("RAM-only", cp.stdout)
        self.assertIn(f"log: {expected_log}", cp.stdout)
        self.assertIn("Booting OKAY", cp.stdout)
        self.assertTrue(expected_log.is_file())
        log_text = expected_log.read_text(encoding="utf-8")
        self.assertIn("header_version=0", log_text)
        self.assertIn("status=success", log_text)
        self.assertEqual(
            fastboot_log.read_text(encoding="utf-8").splitlines(),
            ["devices", f"boot {image.resolve()}"],
        )

    def test_ram_boot_missing_image_fails_before_fastboot(self) -> None:
        fastboot_log = self.root / "fastboot.log"
        log_out = self.root / "ram.log"
        cp = self._run(
            [
                "ram-boot",
                "--image",
                "does-not-exist.img",
                "--board",
                str(BOARD),
                "--rollback-index",
                str(self._rollback_index()),
                "--log-out",
                str(log_out),
            ],
            {
                "FASTBOOT_LOG": str(fastboot_log),
                "FASTBOOT_DEVICES_OUT": "fixture-device\tfastboot",
            },
        )
        self.assertNotEqual(cp.returncode, 0)
        self.assertIn("image not found", cp.stderr)
        self.assertIn(f"log: {log_out}", cp.stderr)
        self.assertFalse(fastboot_log.exists())
        self.assertTrue(log_out.is_file())
        self.assertIn("status=failure", log_out.read_text(encoding="utf-8"))

    def test_ram_boot_invalid_image_rejected_with_json(self) -> None:
        bad = self.root / "bad.img"
        bad.write_bytes(b"not a boot image")
        rollback = self._rollback_index()
        fastboot_log = self.root / "fastboot.log"
        log_out = self.root / "ram-invalid.log"
        cp = self._run(
            [
                "ram-boot",
                "--image",
                str(bad),
                "--board",
                str(BOARD),
                "--rollback-index",
                str(rollback),
                "--log-out",
                str(log_out),
                "--json",
            ],
            {
                "FASTBOOT_LOG": str(fastboot_log),
                "FASTBOOT_DEVICES_OUT": "fixture-device\tfastboot",
            },
        )
        self.assertNotEqual(cp.returncode, 0)
        data = json.loads(cp.stdout)
        self.assertFalse(data["ok"])
        self.assertIn("invalid boot image", data["error"])
        self.assertEqual(data["log"], str(log_out.resolve()))
        self.assertIn("status=failure", log_out.read_text(encoding="utf-8"))
        self.assertFalse(fastboot_log.exists())

    def test_ram_boot_oversized_image_rejected_by_board_boot_size(self) -> None:
        image = self._boot_image(0)
        board = self._small_board("0x1000")
        fastboot_log = self.root / "fastboot.log"
        cp = self._run(
            [
                "ram-boot",
                "--image",
                str(image),
                "--board",
                str(board),
                "--rollback-index",
                str(self._rollback_index()),
                "--log-out",
                str(self.root / "ram-size.log"),
            ],
            {
                "FASTBOOT_LOG": str(fastboot_log),
                "FASTBOOT_DEVICES_OUT": "fixture-device\tfastboot",
            },
        )
        self.assertNotEqual(cp.returncode, 0)
        self.assertIn("invalid boot image", cp.stderr)
        self.assertIn("exceeds max size", cp.stderr)
        self.assertFalse(fastboot_log.exists())

    def test_ram_boot_unreadable_image_rejected(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("root can read mode-000 fixture")
        image = self._boot_image(0)
        image.chmod(0)
        fastboot_log = self.root / "fastboot.log"
        try:
            cp = self._run(
                [
                    "ram-boot",
                    "--image",
                    str(image),
                    "--board",
                    str(BOARD),
                    "--rollback-index",
                    str(self._rollback_index()),
                    "--log-out",
                    str(self.root / "ram-unreadable.log"),
                ],
                {
                    "FASTBOOT_LOG": str(fastboot_log),
                    "FASTBOOT_DEVICES_OUT": "fixture-device\tfastboot",
                },
            )
        finally:
            image.chmod(0o644)
        self.assertNotEqual(cp.returncode, 0)
        self.assertIn("cannot read image", cp.stderr)
        self.assertFalse(fastboot_log.exists())

    def test_ram_boot_requires_fastboot_device(self) -> None:
        image = self._boot_image(2)
        rollback = self._rollback_index()
        cases = (
            ("", "no device in fastboot mode"),
            ("fixture-device\tadb", "device is not in fastboot mode"),
        )
        for index, (devices_out, expected) in enumerate(cases):
            with self.subTest(expected=expected):
                fastboot_log = self.root / f"fastboot-device-{index}.log"
                cp = self._run(
                    [
                        "ram-boot",
                        "--image",
                        str(image),
                        "--board",
                        str(BOARD),
                        "--rollback-index",
                        str(rollback),
                        "--log-out",
                        str(self.root / f"ram-device-{index}.log"),
                    ],
                    {
                        "FASTBOOT_DEVICES_OUT": devices_out,
                        "FASTBOOT_LOG": str(fastboot_log),
                    },
                )
                self.assertNotEqual(cp.returncode, 0)
                self.assertIn(expected, cp.stderr)
                self.assertNotIn("fixture-device", cp.stdout + cp.stderr)
                self.assertEqual(
                    fastboot_log.read_text(encoding="utf-8").splitlines(),
                    ["devices"],
                )

    def test_ram_boot_fastboot_missing_fails(self) -> None:
        image = self._boot_image(2)
        empty_bin = self.root / "empty-bin"
        empty_bin.mkdir()
        cp = self._run(
            [
                "ram-boot",
                "--image",
                str(image),
                "--board",
                str(BOARD),
                "--rollback-index",
                str(self._rollback_index()),
                "--log-out",
                str(self.root / "ram-nofastboot.log"),
            ],
            {"PATH": str(empty_bin)},
        )
        self.assertNotEqual(cp.returncode, 0)
        self.assertIn("fastboot not found in PATH", cp.stderr)

    def test_ram_boot_timeout_kills_process_group_and_gives_recovery_hint(self) -> None:
        image = self._boot_image(2)
        rollback = self._rollback_index()
        pidfile = self.root / "boot-child.pid"
        log_out = self.root / "timeout.log"
        start = time.monotonic()
        cp = self._run(
            [
                "ram-boot",
                "--image",
                str(image),
                "--board",
                str(BOARD),
                "--rollback-index",
                str(rollback),
                "--log-out",
                str(log_out),
                "--command-timeout",
                "0.2",
            ],
            {
                "FASTBOOT_DEVICES_OUT": "fixture-device\tfastboot",
                "FASTBOOT_BOOT_SLEEP": "5",
                "FASTBOOT_BOOT_CHILD_PID_FILE": str(pidfile),
            },
        )
        elapsed = time.monotonic() - start
        self.assertNotEqual(cp.returncode, 0)
        self.assertLess(elapsed, 3.0)
        self.assertIn("timed out", cp.stderr)
        self.assertIn("Power + Volume Down", cp.stderr)
        self.assertIn("10-15", cp.stderr)
        self.assertIn("did not write flash", cp.stderr)
        pid = int(pidfile.read_text(encoding="utf-8").strip())
        self.assertTrue(
            self._wait_process_dead(pid), f"child {pid} survived timeout kill"
        )
        log_text = log_out.read_text(encoding="utf-8")
        self.assertIn("timed_out=true", log_text)
        self.assertIn("status=failure", log_text)

    def test_ram_boot_rejects_fastboot_failure_and_missing_okay(self) -> None:
        image = self._boot_image(2)
        rollback = self._rollback_index()
        cases = (
            (
                "FAILED (remote: 'fixture failure')",
                "1",
                "fastboot boot failed rc=1",
            ),
            (
                "Sending 'boot.img' (8 KB)\nFinished. Total time: 0.100s",
                "0",
                "without OKAY",
            ),
        )
        for index, (output, rc, expected) in enumerate(cases):
            with self.subTest(expected=expected):
                cp = self._run(
                    [
                        "ram-boot",
                        "--image",
                        str(image),
                        "--board",
                        str(BOARD),
                        "--rollback-index",
                        str(rollback),
                        "--log-out",
                        str(self.root / f"ram-failure-{index}.log"),
                    ],
                    self._ram_boot_env(
                        FASTBOOT_BOOT_STDOUT="",
                        FASTBOOT_BOOT_STDERR=output,
                        FASTBOOT_BOOT_RC=rc,
                    ),
                )
                self.assertNotEqual(cp.returncode, 0)
                self.assertIn(expected, cp.stderr)
                self.assertNotIn("ram-boot: OK", cp.stdout)

    def test_ram_boot_rejects_write_and_illegal_arguments(self) -> None:
        image = self._boot_image(2)
        rollback = self._rollback_index()
        fastboot_log = self.root / "fastboot.log"
        for extra in ("--flash", "--erase", "--format", "--reboot", "--oem", "--fetch"):
            with self.subTest(extra=extra):
                cp = self._run(
                    [
                        "ram-boot",
                        "--image",
                        str(image),
                        "--board",
                        str(BOARD),
                        "--rollback-index",
                        str(rollback),
                        extra,
                    ],
                    {"FASTBOOT_LOG": str(fastboot_log)},
                )
                self.assertEqual(cp.returncode, 2, msg=extra)
                self.assertFalse(fastboot_log.exists(), msg=extra)
        cp = self._run(
            [
                "ram-boot",
                "--image",
                str(image),
                "--board",
                str(BOARD),
                "--rollback-index",
                str(rollback),
                "boot",
                "flash",
            ],
            {"FASTBOOT_LOG": str(fastboot_log)},
        )
        self.assertEqual(cp.returncode, 2)
        self.assertFalse(fastboot_log.exists())

    def test_ram_boot_only_guard_rejects_forbidden_fastboot_argv(self) -> None:
        loader = importlib.machinery.SourceFileLoader(
            "raphael_device_tool_guard_test", str(DEVICE)
        )
        spec = importlib.util.spec_from_loader(loader.name, loader)
        module = importlib.util.module_from_spec(spec)
        sys.modules[loader.name] = module
        loader.exec_module(module)
        module._assert_ram_boot_only(["/usr/bin/fastboot", "boot", "/abs/boot.img"])
        for argv in (
            ["/usr/bin/fastboot", "flash", "boot", "/abs/boot.img"],
            ["/usr/bin/fastboot", "erase", "boot"],
            ["/usr/bin/fastboot", "format", "userdata"],
            ["/usr/bin/fastboot", "oem", "lock"],
            ["/usr/bin/fastboot", "fetch", "boot"],
            ["/usr/bin/fastboot", "reboot"],
            ["/usr/bin/fastboot", "boot", "relative.img"],
            ["/usr/bin/fastboot", "boot", "/abs/boot.img", "extra"],
            ["/usr/bin/fastboot", "boot", "--image"],
            ["/bin/sh", "boot", "/abs/boot.img"],
        ):
            with self.assertRaises(module.DeviceError, msg=str(argv)):
                module._assert_ram_boot_only(argv)

    def test_ram_boot_rollback_index_missing_or_invalid_not_overwritten(self) -> None:
        image = self._boot_image(2)
        fastboot_log = self.root / "fastboot.log"
        missing = self.root / "missing-index.json"
        cp = self._run(
            [
                "ram-boot",
                "--image",
                str(image),
                "--board",
                str(BOARD),
                "--rollback-index",
                str(missing),
                "--log-out",
                str(self.root / "ram-missing-index.log"),
            ],
            {
                "FASTBOOT_LOG": str(fastboot_log),
                "FASTBOOT_DEVICES_OUT": "fixture-device\tfastboot",
            },
        )
        self.assertNotEqual(cp.returncode, 0)
        self.assertIn("rollback: missing rollback index file", cp.stderr)
        self.assertFalse(missing.exists())
        self.assertFalse(fastboot_log.exists())

        bad = self.root / "bad-index.json"
        bad.write_text("{not valid json", encoding="utf-8")
        bad_before = bad.read_bytes()
        cp = self._run(
            [
                "ram-boot",
                "--image",
                str(image),
                "--board",
                str(BOARD),
                "--rollback-index",
                str(bad),
                "--log-out",
                str(self.root / "ram-bad-index.log"),
            ],
            {
                "FASTBOOT_LOG": str(fastboot_log),
                "FASTBOOT_DEVICES_OUT": "fixture-device\tfastboot",
            },
        )
        self.assertNotEqual(cp.returncode, 0)
        self.assertIn("rollback: invalid JSON", cp.stderr)
        self.assertEqual(bad.read_bytes(), bad_before)
        self.assertFalse(fastboot_log.exists())

    def test_ram_boot_help_is_ram_only(self) -> None:
        cp = self._run(["ram-boot", "--help"])
        self.assertEqual(cp.returncode, 0)
        self.assertIn("--image", cp.stdout)
        self.assertIn("RAM-only", cp.stdout)
        self.assertIn("fastboot boot", cp.stdout)
        self.assertIn("never writes flash", cp.stdout)


if __name__ == "__main__":
    unittest.main()
