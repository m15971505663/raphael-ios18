"""Host tests for the tools/device read-only M1 skeleton (T-M1-04).

These tests catch: piped `fastboot getvar all` output, preflight stopping after
the first failure, relative log output paths, wrong SSH fallback order or
re-running a connected remote command, missing timeouts/recovery hints,
spoofed unimplemented commands, and hardcoded private defaults.
"""
from __future__ import annotations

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
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEVICE = ROOT / "tools" / "device"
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
        self.env = {"PATH": str(self.bin)}
        self.key = self.root / "fixture-identity"
        self.key.write_text("fixture dummy identity file\n", encoding="utf-8")

    def tearDown(self) -> None:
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
        for command in ("ram-boot", "flash-boot", "erase", "overlay", "reboot", "shot"):
            cp = self._run([command])
            self.assertEqual(cp.returncode, 2, msg=command)
            self.assertIn("not implemented", cp.stderr)
            self.assertIn("no device state was changed", cp.stderr)

    def test_help_lists_read_only_commands_without_private_defaults(self) -> None:
        cp = self._run(["--help"])
        self.assertEqual(cp.returncode, 0)
        for command in ("state", "preflight", "logs", "ssh"):
            self.assertIn(command, cp.stdout)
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


if __name__ == "__main__":
    unittest.main()
