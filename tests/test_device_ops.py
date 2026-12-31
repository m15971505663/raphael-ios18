"""Host tests for tools/device host-side extensions (T-M2-15).

Mock-only tests (no device/network/private inputs) covering:
  - overlay install/verify/rollback local transport + SSH streamed remote agent:
    missing transport, missing --confirm/no-write guard, dry-run no connection,
    package validation failures, rollback restoration, timeout kill + hint,
    no automatic retry, serial/MAC redaction, fastboot never invoked;
  - shot dry-run / binary SSH capture / 0600 output / empty+failed+timeout;
  - reboot confirmation guard, dry-run, unsupported modes explicit failure,
    fixed remote commands, transport-closed handling, timeout, no retry/fastboot;
  - smoke dry-run deterministic matrix, live read-only health marker probe,
    evidence.json safe projection, unhealthy/failed/timeout paths.
"""
from __future__ import annotations

import grp
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import pwd
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEVICE = ROOT / "tools" / "device"
RUNTIME_BUILD = ROOT / "runtime" / "build.py"

MOCK_FASTBOOT = r"""#!/bin/sh
if [ -n "$FASTBOOT_LOG" ]; then printf '%s\n' "$*" >> "$FASTBOOT_LOG"; fi
printf 'FORBIDDEN-FASTBOOT-INVOKED\n' >> "${FASTBOOT_LOG:-/dev/null}"
exit 7
"""

MOCK_SSH = r'''#!/usr/bin/python3
import base64
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

args = sys.argv[1:]
log = os.environ.get("SSH_LOG")
if log:
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(" ".join(args).replace("\n", "\\n") + "\n")

def sleep_float(name: str) -> None:
    value = os.environ.get(name)
    if value:
        time.sleep(float(value))

if "python3" in args and "-c" in args:
    sleep_float("SSH_OVERLAY_SLEEP")
    if os.environ.get("SSH_OVERLAY_CONNECT_FAIL") == "1":
        print("ssh: connect to host fixture port 22: Connection refused", file=sys.stderr)
        sys.exit(255)
    data = sys.stdin.buffer.read()
    if os.environ.get("SSH_PAYLOAD_LOG"):
        Path(os.environ["SSH_PAYLOAD_LOG"]).write_bytes(data)
    td = Path(tempfile.mkdtemp(prefix="mock-remote-"))
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
        for member in tar.getmembers():
            name = member.name
            if not (member.isfile() or member.isdir()) or name.startswith("/") or ".." in name.split("/"):
                sys.exit(90)
            dest = td / name
            if member.isdir():
                dest.mkdir(parents=True, exist_ok=True)
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                src = tar.extractfile(member)
                dest.write_bytes(src.read())
    request_path = td / "request.json"
    request = json.loads(request_path.read_text(encoding="utf-8"))
    request["root"] = os.environ["MOCK_SSH_ROOT"]
    request_path.write_text(json.dumps(request), encoding="utf-8")
    cp = subprocess.run(
        [sys.executable, str(td / "runtime" / "remote_agent.py"), str(request_path), str(td / "runtime")],
        capture_output=True,
        text=True,
    )
    noise = os.environ.get("SSH_STDOUT_NOISE")
    if noise:
        print(noise)
    sys.stdout.write(cp.stdout)
    sys.stderr.write(cp.stderr)
    sys.exit(cp.returncode)

if args and args[-1] == "/usr/local/bin/sweetshot":
    sleep_float("SSH_SHOT_SLEEP")
    rc = int(os.environ.get("SSH_SHOT_RC", "0"))
    if rc != 0:
        print("sweetshot failed", file=sys.stderr)
        sys.exit(rc)
    payload = os.environ.get("SSH_SHOT_B64")
    if payload is not None:
        sys.stdout.buffer.write(base64.b64decode(payload))
    sys.exit(0)

if args and args[-1] == "true":
    sleep_float("SSH_TRUE_SLEEP")
    sys.exit(0)

if len(args) >= 2 and args[-2] == "cat":
    sleep_float("SSH_HEALTH_SLEEP")
    rc = int(os.environ.get("SSH_HEALTH_RC", "0"))
    if rc != 0:
        print("cat failed", file=sys.stderr)
        sys.exit(rc)
    marker = os.environ.get("SSH_HEALTH_MARKER")
    if marker:
        sys.stdout.write(marker)
    sys.exit(0)

if args and args[-1] in ("/sbin/reboot", "/sbin/halt"):
    sleep_float("SSH_REBOOT_SLEEP")
    rc = int(os.environ.get("SSH_REBOOT_RC", "0"))
    sys.exit(rc)

sys.exit(255)
'''


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class DeviceOpsTest(unittest.TestCase):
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
        self.owner = f"{pwd.getpwuid(os.getuid()).pw_name}:{grp.getgrgid(os.getgid()).gr_name}"
        self.pkg = self._build_package()
        self.fixture = self._make_local_fixture()

    def tearDown(self) -> None:
        self._env_patcher.stop()
        self.tmp.cleanup()

    def _write_mock(self, name: str, body: str) -> Path:
        path = self.bin / name
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)
        return path

    def _build_package(self) -> Path:
        repo = self.root / "pkg-repo"
        (repo / "runtime" / "src").mkdir(parents=True)
        shutil.copy2(RUNTIME_BUILD, repo / "runtime" / "build.py")
        shutil.copy2(ROOT / "runtime" / "transaction.py", repo / "runtime" / "transaction.py")
        (repo / "runtime" / "src" / "earlyfix.sh").write_text(
            "#!/bin/sh\necho new-fixture\n", encoding="utf-8"
        )
        (repo / "runtime" / "overlay.toml").write_text(
            "schema_version = 1\n\n"
            "[[entry]]\n"
            'id = "earlyfix"\n'
            'kind = "file-replace"\n'
            'target = "/usr/local/libexec/raphael-earlyfix"\n'
            'source = "runtime/src/earlyfix.sh"\n'
            f'owner = "{self.owner}"\n'
            'mode = "0755"\n\n'
            "[[entry]]\n"
            'id = "tz"\n'
            'kind = "symlink"\n'
            'target = "/private/var/db/timezone/localtime"\n'
            'link_target = "/var/db/timezone/zoneinfo/Asia/Shanghai"\n'
            f'owner = "{self.owner}"\n',
            encoding="utf-8",
        )
        out = self.root / "pkg"
        cp = subprocess.run(
            [
                sys.executable,
                str(RUNTIME_BUILD),
                "build",
                "--root",
                str(repo),
                "--version",
                "0.1.0",
                "--output",
                str(out),
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(cp.returncode, 0, msg=f"stdout={cp.stdout}\nstderr={cp.stderr}")
        return out

    def _make_local_fixture(self) -> Path:
        fixture = self.root / "fixture-root"
        (fixture / "usr" / "local" / "libexec").mkdir(parents=True)
        (fixture / "usr" / "local" / "libexec" / "raphael-earlyfix").write_text(
            "old-fixture\n", encoding="utf-8"
        )
        tz_dir = fixture / "private" / "var" / "db" / "timezone"
        tz_dir.mkdir(parents=True)
        os.symlink("/var/db/timezone/zoneinfo/US/Pacific", tz_dir / "localtime")
        return fixture

    def _run(
        self,
        args: list[str],
        extra_env: dict[str, str] | None = None,
        timeout: float = 15,
    ) -> subprocess.CompletedProcess[str]:
        env = dict(self.env)
        if extra_env:
            env.update({str(k): str(v) for k, v in extra_env.items()})
        return subprocess.run(
            [sys.executable, str(DEVICE), *args],
            cwd=str(self.root),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    # -- overlay local -----------------------------------------------------

    def test_overlay_default_and_confirm_guards_no_writes(self) -> None:
        target = self.fixture / "usr" / "local" / "libexec" / "raphael-earlyfix"
        before = target.read_bytes()
        cp = self._run(["overlay", "install", "--package", str(self.pkg)])
        self.assertEqual(cp.returncode, 2)
        self.assertIn("--via", cp.stderr)
        self.assertIn("no device connection", cp.stderr)
        cp = self._run(
            ["overlay", "install", "--via", "local", "--local-root", str(self.fixture), "--package", str(self.pkg)]
        )
        self.assertEqual(cp.returncode, 2)
        self.assertIn("--confirm", cp.stderr)
        self.assertIn("no device connection or changes", cp.stderr)
        cp = self._run(
            [
                "overlay",
                "rollback",
                "--via",
                "local",
                "--local-root",
                str(self.fixture),
                "--version",
                "0.1.0",
            ]
        )
        self.assertEqual(cp.returncode, 2)
        self.assertIn("--confirm", cp.stderr)
        self.assertEqual(target.read_bytes(), before)
        self.assertFalse((self.fixture / "private/var/tmp/raphael-overlay-backup").exists())

    def test_overlay_local_dry_run_install_verify_tamper_rollback(self) -> None:
        target = self.fixture / "usr" / "local" / "libexec" / "raphael-earlyfix"
        link = self.fixture / "private/var/db/timezone/localtime"
        old_bytes = target.read_bytes()
        old_link = os.readlink(link)
        dry = self._run(
            [
                "overlay",
                "install",
                "--via",
                "local",
                "--local-root",
                str(self.fixture),
                "--package",
                str(self.pkg),
                "--dry-run",
                "--json",
            ]
        )
        self.assertEqual(dry.returncode, 0, msg=dry.stderr)
        dry_json = json.loads(dry.stdout)
        self.assertTrue(dry_json["dry_run"])
        self.assertFalse(dry_json["executed"])
        self.assertEqual(target.read_bytes(), old_bytes)
        self.assertEqual(os.readlink(link), old_link)

        install = self._run(
            [
                "overlay",
                "install",
                "--via",
                "local",
                "--local-root",
                str(self.fixture),
                "--package",
                str(self.pkg),
                "--confirm",
                "--json",
            ]
        )
        self.assertEqual(install.returncode, 0, msg=f"{install.stdout}\n{install.stderr}")
        data = json.loads(install.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["transport"], "local")
        self.assertTrue(data["executed"])
        self.assertEqual(target.read_bytes(), b"#!/bin/sh\necho new-fixture\n")
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o755)
        self.assertEqual(os.readlink(link), "/var/db/timezone/zoneinfo/Asia/Shanghai")
        self.assertTrue(
            (self.fixture / "private/var/tmp/raphael-overlay-backup/0.1.0/applied.json").is_file()
        )

        verify = self._run(
            [
                "overlay",
                "verify",
                "--via",
                "local",
                "--local-root",
                str(self.fixture),
                "--package",
                str(self.pkg),
                "--json",
            ]
        )
        self.assertEqual(verify.returncode, 0, msg=verify.stderr)
        verify_json = json.loads(verify.stdout)
        self.assertTrue(verify_json["ok"])
        self.assertGreater(verify_json["checked"], 0)
        self.assertEqual(verify_json["errors"], [])

        target.write_text("tampered\n", encoding="utf-8")
        tampered = self._run(
            [
                "overlay",
                "verify",
                "--via",
                "local",
                "--local-root",
                str(self.fixture),
                "--package",
                str(self.pkg),
                "--json",
            ]
        )
        self.assertEqual(tampered.returncode, 1)
        tampered_json = json.loads(tampered.stdout)
        self.assertFalse(tampered_json["ok"])
        self.assertTrue(any("sha256 mismatch" in e for e in tampered_json["errors"]))

        rollback = self._run(
            [
                "overlay",
                "rollback",
                "--via",
                "local",
                "--local-root",
                str(self.fixture),
                "--version",
                "0.1.0",
                "--confirm",
                "--json",
            ]
        )
        self.assertEqual(rollback.returncode, 0, msg=rollback.stderr)
        self.assertTrue(json.loads(rollback.stdout)["ok"])
        self.assertEqual(target.read_bytes(), old_bytes)
        self.assertEqual(os.readlink(link), old_link)
        self.assertTrue(
            (self.fixture / "private/var/tmp/raphael-overlay-backup/0.1.0/rolled_back.json").is_file()
        )
        missing_backup = self._run(
            [
                "overlay",
                "rollback",
                "--via",
                "local",
                "--local-root",
                str(self.fixture),
                "--version",
                "9.9.9",
                "--confirm",
                "--json",
            ]
        )
        self.assertNotEqual(missing_backup.returncode, 0)

    def test_overlay_invalid_package_and_version_rejected(self) -> None:
        bad_pkg = self.root / "bad-pkg"
        bad_pkg.mkdir()
        (bad_pkg / "manifest.json").write_text("{not json", encoding="utf-8")
        cp = self._run(
            [
                "overlay",
                "install",
                "--via",
                "local",
                "--local-root",
                str(self.fixture),
                "--package",
                str(bad_pkg),
                "--dry-run",
            ]
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("overlay package invalid", cp.stderr)
        cp = self._run(
            [
                "overlay",
                "install",
                "--via",
                "local",
                "--local-root",
                str(self.fixture),
                "--package",
                str(self.root / "missing-pkg"),
                "--dry-run",
            ]
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("overlay package not found", cp.stderr)
        cp = self._run(
            [
                "overlay",
                "install",
                "--via",
                "local",
                "--local-root",
                str(self.fixture),
                "--package",
                str(self.pkg),
                "--version",
                "9.9.9",
                "--dry-run",
            ]
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("does not match expected version", cp.stderr)
        cp = self._run(
            [
                "overlay",
                "rollback",
                "--via",
                "local",
                "--local-root",
                str(self.fixture),
                "--version",
                "../bad",
                "--confirm",
            ]
        )
        self.assertEqual(cp.returncode, 2)
        self.assertIn("invalid overlay version", cp.stderr)

    def test_confirm_guard_mutation_is_load_bearing(self) -> None:
        mutant_repo = self.root / "mutant-repo"
        (mutant_repo / "tools").mkdir(parents=True)
        shutil.copytree(
            ROOT / "runtime",
            mutant_repo / "runtime",
            ignore=shutil.ignore_patterns("__pycache__"),
        )
        source = DEVICE.read_text(encoding="utf-8")
        guard = "if action in OVERLAY_WRITE_ACTIONS and not args.confirm and not args.dry_run:"
        self.assertIn(guard, source)
        mutant = mutant_repo / "tools/device"
        mutant.write_text(
            source.replace(guard, "if False:"),
            encoding="utf-8",
        )
        mutant.chmod(0o755)
        target = self.fixture / "usr/local/libexec/raphael-earlyfix"
        before = target.read_bytes()
        cp = subprocess.run(
            [
                sys.executable,
                str(mutant),
                "overlay",
                "install",
                "--via",
                "local",
                "--local-root",
                str(self.fixture),
                "--package",
                str(self.pkg),
            ],
            cwd=str(self.root),
            env=dict(self.env),
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(
            cp.returncode,
            0,
            msg="removing the --confirm guard must let install write without confirmation",
        )
        self.assertNotEqual(target.read_text(encoding="utf-8"), before.decode("utf-8"))

    # -- overlay ssh -------------------------------------------------------

    def test_overlay_ssh_bootstrap_runs_remote_agent_from_streamed_tar(self) -> None:
        loader = importlib.machinery.SourceFileLoader(
            "raphael_device_bootstrap_test", str(DEVICE)
        )
        spec = importlib.util.spec_from_loader(loader.name, loader)
        assert spec is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[loader.name] = module
        loader.exec_module(module)
        payload = self.root / "bootstrap-payload.tar"
        pkg_tar = self.root / "package.tar"
        module._write_overlay_package_tar(self.pkg, pkg_tar)
        with tarfile.open(payload, "w", format=tarfile.USTAR_FORMAT) as tar:
            request = json.dumps(
                {"action": "install", "root": str(self.fixture), "version": "0.1.0"},
                sort_keys=True,
            ).encode("utf-8")
            module._tar_add_bytes(tar, "request.json", request)
            for name in ("remote_agent.py", "build.py", "transaction.py"):
                module._tar_add_bytes(
                    tar, f"runtime/{name}", (ROOT / "runtime" / name).read_bytes()
                )
            info = tarfile.TarInfo(name="package.tar")
            info.size = pkg_tar.stat().st_size
            info.mode = 0o644
            info.mtime = 0
            with pkg_tar.open("rb") as src:
                tar.addfile(info, src)
        target = self.fixture / "usr/local/libexec/raphael-earlyfix"
        with payload.open("rb") as stdin:
            cp = subprocess.run(
                [sys.executable, "-c", module.REMOTE_OVERLAY_BOOTSTRAP],
                stdin=stdin,
                cwd=str(self.root),
                env=dict(self.env),
                capture_output=True,
                text=True,
                timeout=15,
            )
        self.assertEqual(cp.returncode, 0, msg=f"stdout={cp.stdout}\nstderr={cp.stderr}")
        marker_lines = [
            line
            for line in cp.stdout.splitlines()
            if line.startswith("RAPHAEL_OVERLAY_RESULT=")
        ]
        self.assertEqual(len(marker_lines), 1)
        result = json.loads(marker_lines[0].split("=", 1)[1])
        self.assertTrue(result["ok"])
        self.assertEqual(target.read_text(encoding="utf-8"), "#!/bin/sh\necho new-fixture\n")

    def test_overlay_ssh_dry_run_and_guards_never_connect(self) -> None:
        ssh_log = self.root / "ssh.log"
        env = {"SSH_LOG": str(ssh_log), "MOCK_SSH_ROOT": str(self.fixture)}
        dry = self._run(
            [
                "overlay",
                "install",
                "--via",
                "ssh",
                "--usb-target",
                "fixture@host",
                "--package",
                str(self.pkg),
                "--dry-run",
                "--json",
            ],
            env,
        )
        self.assertEqual(dry.returncode, 0, msg=dry.stderr)
        payload = json.loads(dry.stdout)
        self.assertTrue(payload["dry_run"])
        self.assertFalse(payload["executed"])
        self.assertFalse(ssh_log.exists())
        no_confirm = self._run(
            [
                "overlay",
                "install",
                "--via",
                "ssh",
                "--usb-target",
                "fixture@host",
                "--package",
                str(self.pkg),
                "--json",
            ],
            env,
        )
        self.assertEqual(no_confirm.returncode, 2)
        self.assertIn("--confirm", no_confirm.stderr)
        self.assertFalse(ssh_log.exists())
        no_target = self._run(
            [
                "overlay",
                "verify",
                "--via",
                "ssh",
                "--package",
                str(self.pkg),
            ],
            env,
        )
        self.assertNotEqual(no_target.returncode, 0)
        self.assertIn("no SSH target configured", no_target.stderr)
        self.assertFalse(ssh_log.exists())
        rollback_no_confirm = self._run(
            [
                "overlay",
                "rollback",
                "--via",
                "ssh",
                "--usb-target",
                "fixture@host",
                "--version",
                "0.1.0",
            ],
            env,
        )
        self.assertEqual(rollback_no_confirm.returncode, 2)
        self.assertFalse(ssh_log.exists())

    def test_overlay_ssh_end_to_end_streamed_agent_and_no_retry(self) -> None:
        target = self.fixture / "usr/local/libexec/raphael-earlyfix"
        old_bytes = target.read_bytes()
        ssh_log = self.root / "ssh.log"
        fastboot_log = self.root / "fastboot.log"
        payload_log = self.root / "payload.tar"
        env = {
            "SSH_LOG": str(ssh_log),
            "MOCK_SSH_ROOT": str(self.fixture),
            "SSH_PAYLOAD_LOG": str(payload_log),
            "FASTBOOT_LOG": str(fastboot_log),
        }
        install = self._run(
            [
                "overlay",
                "install",
                "--via",
                "ssh",
                "--usb-target",
                "fixture@host",
                "--package",
                str(self.pkg),
                "--confirm",
                "--json",
            ],
            env,
        )
        self.assertEqual(install.returncode, 0, msg=f"{install.stdout}\n{install.stderr}")
        data = json.loads(install.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["transport"], "ssh")
        self.assertEqual(data["target"], "usb")
        self.assertTrue(data["executed"])
        self.assertEqual(target.read_bytes(), b"#!/bin/sh\necho new-fixture\n")
        self.assertTrue(payload_log.is_file())
        self.assertNotIn("fixture@host", install.stdout)
        self.assertNotIn("fixture@host", install.stderr)
        self.assertFalse(fastboot_log.exists())

        verify = self._run(
            [
                "overlay",
                "verify",
                "--via",
                "ssh",
                "--usb-target",
                "fixture@host",
                "--package",
                str(self.pkg),
                "--json",
            ],
            env,
        )
        self.assertEqual(verify.returncode, 0, msg=verify.stderr)
        self.assertTrue(json.loads(verify.stdout)["ok"])

        rollback = self._run(
            [
                "overlay",
                "rollback",
                "--via",
                "ssh",
                "--usb-target",
                "fixture@host",
                "--version",
                "0.1.0",
                "--confirm",
                "--json",
            ],
            env,
        )
        self.assertEqual(rollback.returncode, 0, msg=rollback.stderr)
        self.assertEqual(target.read_bytes(), old_bytes)

        # Connection failure (rc=255) must not automatically retry over Wi-Fi.
        ssh_log.unlink()
        failed = self._run(
            [
                "overlay",
                "install",
                "--via",
                "ssh",
                "--usb-target",
                "fixture@host",
                "--wifi-target",
                "fixture-wifi@host",
                "--package",
                str(self.pkg),
                "--confirm",
                "--json",
            ],
            {**env, "SSH_OVERLAY_CONNECT_FAIL": "1"},
        )
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("SSH connection failed rc=255", failed.stderr)
        lines = ssh_log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        self.assertIn("fixture@host", lines[0])
        self.assertNotIn("fixture-wifi@host", lines[0])
        self.assertEqual(target.read_bytes(), old_bytes)

    def test_overlay_ssh_timeout_redaction_and_no_mutation(self) -> None:
        target = self.fixture / "usr/local/libexec/raphael-earlyfix"
        before = target.read_bytes()
        fastboot_log = self.root / "fastboot.log"
        start = time.monotonic()
        cp = self._run(
            [
                "overlay",
                "install",
                "--via",
                "ssh",
                "--usb-target",
                "fixture@host",
                "--package",
                str(self.pkg),
                "--confirm",
                "--command-timeout",
                "0.3",
            ],
            {
                "MOCK_SSH_ROOT": str(self.fixture),
                "SSH_OVERLAY_SLEEP": "5",
                "FASTBOOT_LOG": str(fastboot_log),
            },
        )
        elapsed = time.monotonic() - start
        self.assertNotEqual(cp.returncode, 0)
        self.assertLess(elapsed, 3.0)
        self.assertIn("timed out", cp.stderr)
        self.assertIn("not retried automatically", cp.stderr)
        self.assertFalse(fastboot_log.exists())
        self.assertEqual(target.read_bytes(), before)

        # Remote stdout noise with serial/MAC must never be echoed.
        target.parent.mkdir(parents=True, exist_ok=True)
        secret_serial = "fixture-not-real-serial"
        secret_mac = "aa:bb:cc:dd:ee:ff"
        noisy = self._run(
            [
                "overlay",
                "verify",
                "--via",
                "ssh",
                "--usb-target",
                "fixture@host",
                "--package",
                str(self.pkg),
                "--json",
            ],
            {
                "MOCK_SSH_ROOT": str(self.fixture),
                "SSH_STDOUT_NOISE": f"serialno: {secret_serial} mac {secret_mac}",
            },
        )
        joined = noisy.stdout + noisy.stderr
        self.assertNotIn(secret_serial, joined)
        self.assertNotIn(secret_mac, joined)

    # -- shot --------------------------------------------------------------

    def test_shot_dry_run_capture_failures_and_timeout(self) -> None:
        ssh_log = self.root / "ssh.log"
        out = self.root / "shots/frame.bin"
        dry = self._run(
            ["shot", "--out", "shots/frame.bin", "--dry-run", "--json"],
            {"SSH_LOG": str(ssh_log), "SSH_OK_TARGET": "fixture@host"},
        )
        self.assertEqual(dry.returncode, 0, msg=dry.stderr)
        dry_json = json.loads(dry.stdout)
        self.assertTrue(dry_json["dry_run"])
        self.assertFalse(dry_json["executed"])
        self.assertFalse(out.exists())
        self.assertFalse(ssh_log.exists())

        no_target = self._run(["shot", "--out", str(out)])
        self.assertNotEqual(no_target.returncode, 0)
        self.assertFalse(out.exists())

        payload = b"\x89PNG\r\n\x1a\nfixture-frame-bytes"
        import base64

        capture = self._run(
            ["shot", "--out", "shots/frame.bin", "--usb-target", "fixture@host", "--json"],
            {
                "SSH_LOG": str(ssh_log),
                "SSH_SHOT_B64": base64.b64encode(payload).decode(),
            },
        )
        self.assertEqual(capture.returncode, 0, msg=capture.stderr)
        data = json.loads(capture.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["size"], len(payload))
        self.assertEqual(data["sha256"], _sha256(payload))
        self.assertEqual(data["out"], str(out.resolve()))
        self.assertEqual(out.read_bytes(), payload)
        self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o600)
        self.assertIn("/usr/local/bin/sweetshot", ssh_log.read_text(encoding="utf-8"))

        empty_out = self.root / "shots/empty.bin"
        empty = self._run(
            ["shot", "--out", str(empty_out), "--usb-target", "fixture@host"],
            {"SSH_SHOT_B64": ""},
        )
        self.assertNotEqual(empty.returncode, 0)
        self.assertIn("empty output", empty.stderr)
        self.assertFalse(empty_out.exists())

        failed_out = self.root / "shots/failed.bin"
        failed = self._run(
            ["shot", "--out", str(failed_out), "--usb-target", "fixture@host"],
            {"SSH_SHOT_RC": "1"},
        )
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("remote capture failed rc=1", failed.stderr)
        self.assertFalse(failed_out.exists())

        start = time.monotonic()
        timed = self._run(
            [
                "shot",
                "--out",
                str(failed_out),
                "--usb-target",
                "fixture@host",
                "--command-timeout",
                "0.3",
            ],
            {"SSH_SHOT_SLEEP": "5"},
        )
        self.assertLess(time.monotonic() - start, 3.0)
        self.assertNotEqual(timed.returncode, 0)
        self.assertIn("timed out", timed.stderr)
        self.assertIn("verify the USB CDC-ECM link", timed.stderr)
        self.assertFalse(failed_out.exists())

    # -- reboot ------------------------------------------------------------

    def test_reboot_dry_run_confirm_guards_and_modes(self) -> None:
        ssh_log = self.root / "ssh.log"
        fastboot_log = self.root / "fastboot.log"
        for mode in ("normal", "bootloader", "recovery", "poweroff"):
            cp = self._run(["reboot", mode, "--dry-run", "--json"])
            self.assertEqual(cp.returncode, 0, msg=mode)
            data = json.loads(cp.stdout)
            self.assertTrue(data["dry_run"])
            self.assertFalse(data["executed"])
            self.assertEqual(data["supported"], mode in ("normal", "poweroff"))
        self.assertFalse(ssh_log.exists())

        no_confirm = self._run(
            ["reboot", "normal", "--usb-target", "fixture@host"],
            {"SSH_LOG": str(ssh_log), "FASTBOOT_LOG": str(fastboot_log)},
        )
        self.assertEqual(no_confirm.returncode, 2)
        self.assertIn("--confirm", no_confirm.stderr)
        self.assertFalse(ssh_log.exists())
        for mode in ("bootloader", "recovery"):
            unsupported = self._run(
                ["reboot", mode, "--confirm", "--usb-target", "fixture@host"],
                {"SSH_LOG": str(ssh_log), "FASTBOOT_LOG": str(fastboot_log)},
            )
            self.assertEqual(unsupported.returncode, 2)
            self.assertIn("not implemented", unsupported.stderr)
            self.assertIn("no device state was changed", unsupported.stderr)
            self.assertFalse(ssh_log.exists())

        normal = self._run(
            [
                "reboot",
                "normal",
                "--confirm",
                "--usb-target",
                "fixture@host",
                "--wifi-target",
                "fixture-wifi@host",
                "--json",
            ],
            {"SSH_LOG": str(ssh_log), "FASTBOOT_LOG": str(fastboot_log)},
        )
        self.assertEqual(normal.returncode, 0, msg=normal.stderr)
        data = json.loads(normal.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["remote_command"], ["/sbin/reboot"])
        lines = ssh_log.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].endswith("/sbin/reboot"))
        self.assertIn("fixture@host", lines[0])
        self.assertNotIn("fixture-wifi@host", lines[0])
        self.assertFalse(fastboot_log.exists())

        ssh_log.unlink()
        poweroff = self._run(
            ["reboot", "poweroff", "--confirm", "--usb-target", "fixture@host", "--json"],
            {"SSH_LOG": str(ssh_log)},
        )
        self.assertEqual(poweroff.returncode, 0, msg=poweroff.stderr)
        self.assertEqual(json.loads(poweroff.stdout)["remote_command"], ["/sbin/halt"])

        closed = self._run(
            ["reboot", "normal", "--confirm", "--usb-target", "fixture@host", "--json"],
            {"SSH_REBOOT_RC": "255"},
        )
        self.assertEqual(closed.returncode, 0)
        self.assertIn("transport closed", json.loads(closed.stdout)["note"])

        failed = self._run(
            ["reboot", "normal", "--confirm", "--usb-target", "fixture@host"],
            {"SSH_REBOOT_RC": "1"},
        )
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("failed rc=1", failed.stderr)

        start = time.monotonic()
        timed = self._run(
            [
                "reboot",
                "normal",
                "--confirm",
                "--usb-target",
                "fixture@host",
                "--command-timeout",
                "0.3",
            ],
            {"SSH_REBOOT_SLEEP": "5"},
        )
        self.assertLess(time.monotonic() - start, 3.0)
        self.assertNotEqual(timed.returncode, 0)
        self.assertIn("timed out", timed.stderr)
        self.assertIn("not retried automatically", timed.stderr)

    # -- smoke -------------------------------------------------------------

    def test_smoke_dry_run_matrix_is_deterministic_and_offline(self) -> None:
        ssh_log = self.root / "ssh.log"
        env = {"SSH_LOG": str(ssh_log)}
        first = self._run(["smoke", "--profile", "daily", "--dry-run", "--json"], env)
        second = self._run(["smoke", "--profile", "daily", "--dry-run", "--json"], env)
        self.assertEqual(first.returncode, 0, msg=first.stderr)
        self.assertEqual(first.stdout, second.stdout)
        plan = json.loads(first.stdout)
        self.assertFalse(plan["executed"])
        self.assertEqual(plan["verdict"], "not_run")
        ids = [c["id"] for c in plan["checks"]]
        self.assertIn("ssh_probe", ids)
        self.assertIn("boot_health_marker", ids)
        self.assertFalse(ssh_log.exists())
        unknown = self._run(["smoke", "--profile", "no-such-profile", "--dry-run"])
        self.assertNotEqual(unknown.returncode, 0)
        self.assertIn("profile not found", unknown.stderr)
        bad = self._run(["smoke", "--profile", "../daily", "--dry-run"])
        self.assertNotEqual(bad.returncode, 0)
        # --dry-run wins even when --via-ssh is present
        dry_ssh = self._run(
            [
                "smoke",
                "--profile",
                "daily",
                "--via-ssh",
                "--usb-target",
                "fixture@host",
                "--dry-run",
                "--json",
            ],
            env,
        )
        self.assertEqual(dry_ssh.returncode, 0)
        self.assertFalse(ssh_log.exists())

    def test_smoke_live_probe_evidence_safe_and_failure_paths(self) -> None:
        out = self.root / "smoke-out"
        marker = "status=ok\nrowalign=ok\nfailed=0\nsecret_canary=do-not-copy\n"
        good = self._run(
            [
                "smoke",
                "--profile",
                "daily",
                "--via-ssh",
                "--usb-target",
                "fixture@host",
                "--out",
                str(out),
                "--json",
            ],
            {"SSH_HEALTH_MARKER": marker},
        )
        self.assertEqual(good.returncode, 0, msg=f"{good.stdout}\n{good.stderr}")
        result = json.loads(good.stdout)
        self.assertTrue(result["ok"])
        self.assertEqual(result["verdict"], "pass")
        self.assertFalse(result["device_writes"])
        evidence_path = out / "evidence.json"
        evidence_text = evidence_path.read_text(encoding="utf-8")
        self.assertNotIn("do-not-copy", evidence_text)
        self.assertNotIn("do-not-copy", good.stdout)
        evidence = json.loads(evidence_text)
        self.assertEqual(evidence["verdict"], "pass")
        self.assertEqual(evidence["health_marker"]["status"], "ok")
        first_bytes = evidence_path.read_bytes()
        again = self._run(
            [
                "smoke",
                "--profile",
                "daily",
                "--via-ssh",
                "--usb-target",
                "fixture@host",
                "--out",
                str(out),
                "--json",
            ],
            {"SSH_HEALTH_MARKER": marker},
        )
        self.assertEqual(again.returncode, 0)
        self.assertEqual(evidence_path.read_bytes(), first_bytes)

        degraded_out = self.root / "smoke-degraded"
        degraded = self._run(
            [
                "smoke",
                "--profile",
                "daily",
                "--via-ssh",
                "--usb-target",
                "fixture@host",
                "--out",
                str(degraded_out),
                "--json",
            ],
            {"SSH_HEALTH_MARKER": "status=degraded\nrowalign=ok\nfailed=1\n"},
        )
        self.assertEqual(degraded.returncode, 1)
        degraded_data = json.loads(degraded.stdout)
        self.assertEqual(degraded_data["verdict"], "fail")
        self.assertTrue((degraded_out / "evidence.json").is_file())

        failed = self._run(
            [
                "smoke",
                "--profile",
                "daily",
                "--via-ssh",
                "--usb-target",
                "fixture@host",
                "--out",
                str(self.root / "smoke-failed"),
                "--json",
            ],
            {"SSH_HEALTH_RC": "1"},
        )
        self.assertEqual(failed.returncode, 1)
        self.assertEqual(json.loads(failed.stdout)["verdict"], "fail")

        no_target = self._run(["smoke", "--profile", "daily", "--via-ssh"])
        self.assertNotEqual(no_target.returncode, 0)

        start = time.monotonic()
        timed = self._run(
            [
                "smoke",
                "--profile",
                "daily",
                "--via-ssh",
                "--usb-target",
                "fixture@host",
                "--command-timeout",
                "0.3",
            ],
            {"SSH_HEALTH_SLEEP": "5"},
        )
        self.assertLess(time.monotonic() - start, 3.0)
        self.assertNotEqual(timed.returncode, 0)
        self.assertIn("timed out", timed.stderr)


if __name__ == "__main__":
    unittest.main()
