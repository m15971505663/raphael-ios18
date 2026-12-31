#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Controlled allowlisted queue runner for tools/device (T-FW-08).

The runner polls an atomic JSON job directory and executes ONLY:
  - kind "state": read-only `tools/device state --json`
  - kind "ram-boot": validated RAM-only `tools/device ram-boot ... --json`

Every device operation is a separate `[sys.executable, <root>/tools/device, ...]`
subprocess (shell=False, list argv), so each child takes the normal global
device lock itself and the runner never holds the global device lock while
idle. The runner never executes flash/erase/format/oem/fetch/reboot/overlay/ssh
or arbitrary commands, never retries failed jobs, and never re-executes a job
whose outbox/done result already exists. Crash leftovers in running/ are marked
as interrupted errors instead of being replayed (a boot job's completion state
is unknown, so replay is unsafe).

Worker exit code contract:
  - 0 when the worker ran normally and stopped by once/max-jobs/idle-timeout/
    STOP file (individual job failures are recorded in outbox/ only);
  - non-zero only for invalid arguments, another live worker holding
    runner.lock, or queue initialization/IO failure.
"""
from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.util
import json
import math
import os
import re
import subprocess
import sys
import time
from pathlib import Path

EXIT_FAIL = 1
EXIT_USAGE = 2

# Queue runner CLI bounds: queue/process budgets from T-FW-08 (not hardware timing).
MAX_JOBS_MIN = 1
MAX_JOBS_MAX = 64
IDLE_TIMEOUT_MIN_S = 5.0
IDLE_TIMEOUT_MAX_S = 7200.0
POLL_INTERVAL_MIN_S = 0.1
POLL_INTERVAL_MAX_S = 30.0

# Local process timeout budgets (not hardware timing constants):
# - state probes are bounded read-only detection over USB/SSH probes;
# - ram-boot budget is the requested observation window plus 120 s margin for
#   fastboot invocation/preflight/evidence teardown (T-FW-08 derived bound).
STATE_TIMEOUT_S = 30.0
RAM_BOOT_TIMEOUT_MARGIN_S = 120.0

# Observation window bounds accepted in ram-boot job requests (operation budget,
# not a hardware constant).
OBSERVE_MIN_S = 1
OBSERVE_MAX_S = 300

MAX_OUTPUT_TAIL_CHARS = 2000

JOB_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ALLOWED_EXPECT = ("udp", "usb-ecm", "boot-okay", "none")
ALLOWED_KINDS = ("state", "ram-boot")
ALLOWED_KEYS = {
    "state": frozenset({"id", "kind"}),
    "ram-boot": frozenset(
        {
            "id",
            "kind",
            "image",
            "expected_sha256",
            "observe_s",
            "expect",
            "camera",
            "strict",
        }
    ),
}
REQUIRED_KEYS = {
    "state": frozenset({"id", "kind"}),
    "ram-boot": frozenset({"id", "kind", "image", "observe_s"}),
}
QUEUE_SUBDIRS = ("inbox", "running", "done", "outbox", "logs", "evidence")

# Clean PATH for device subprocesses (system binaries only). PYTHONPATH/
# PYTHONDONTWRITEBYTECODE are removed from the child environment so WorkBuddy's
# sitecustomize safe-delete injection cannot affect child file operations.
CLEAN_SUBPROCESS_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"


class QueueError(Exception):
    """Queue runner configuration/lock/IO failure with a CLI exit code."""

    def __init__(self, message: str, exit_code: int = EXIT_FAIL) -> None:
        super().__init__(message)
        self.exit_code = exit_code


class _RejectedJob(Exception):
    """A claimed job failed allowlist/schema/path validation (not executed)."""


def _load_file_lock_module():
    lib_path = Path(__file__).resolve().parent / "file_lock.py"
    if not lib_path.is_file():
        raise QueueError(f"missing file lock helper: {lib_path}", EXIT_FAIL)
    loader = importlib.machinery.SourceFileLoader(
        "raphael_device_queue_file_lock", str(lib_path)
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    if spec is None:
        raise QueueError(f"cannot load file lock helper: {lib_path}", EXIT_FAIL)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    loader.exec_module(module)
    return module


def _utc_now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _text_tail(value, limit: int = MAX_OUTPUT_TAIL_CHARS) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        text = value.decode("utf-8", "replace")
    elif isinstance(value, str):
        text = value
    else:
        text = str(value)
    return text[-limit:]


def _clean_subprocess_env() -> dict[str, str]:
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONDONTWRITEBYTECODE", None)
    env["PATH"] = CLEAN_SUBPROCESS_PATH
    return env


def _default_run_subprocess(argv: list[str], timeout_s: float, cwd: str):
    # shell=False list argv only; the runner never concatenates shell commands.
    return subprocess.run(
        argv,
        capture_output=True,
        text=True,
        timeout=timeout_s,
        cwd=cwd,
        env=_clean_subprocess_env(),
        shell=False,
    )


def _validate_runner_options(
    max_jobs: int, idle_timeout: float, poll_interval: float
) -> None:
    if type(max_jobs) is not int or not (MAX_JOBS_MIN <= max_jobs <= MAX_JOBS_MAX):
        raise QueueError(
            f"--max-jobs must be an integer in {MAX_JOBS_MIN}..{MAX_JOBS_MAX}, got {max_jobs!r}",
            EXIT_USAGE,
        )
    for name, value, lo, hi in (
        ("--idle-timeout", idle_timeout, IDLE_TIMEOUT_MIN_S, IDLE_TIMEOUT_MAX_S),
        ("--poll-interval", poll_interval, POLL_INTERVAL_MIN_S, POLL_INTERVAL_MAX_S),
    ):
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or not (lo <= float(value) <= hi)
        ):
            raise QueueError(
                f"{name} must be a finite number in {lo:g}..{hi:g}, got {value!r}",
                EXIT_USAGE,
            )


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _validate_job(
    data, stem: str, repo_root: Path, queue_dir: Path
) -> tuple[str, str, list[str], float]:
    """Validate a parsed job against the strict allowlist.

    Returns (job_id, kind, argv, timeout_s) or raises _RejectedJob without
    touching any subprocess.
    """
    if not JOB_ID_RE.match(stem):
        raise _RejectedJob(f"invalid job filename id: {stem!r}")
    if not isinstance(data, dict):
        raise _RejectedJob("job payload must be a JSON object")

    job_id = data.get("id")
    if not isinstance(job_id, str) or not JOB_ID_RE.match(job_id):
        raise _RejectedJob(f"invalid job id field: {job_id!r}")
    if job_id != stem:
        raise _RejectedJob(
            f"job filename stem {stem!r} does not match payload id {job_id!r}"
        )

    kind = data.get("kind")
    if not isinstance(kind, str) or kind not in ALLOWED_KINDS:
        raise _RejectedJob(f"unsupported job kind: {kind!r}")

    allowed = ALLOWED_KEYS[kind]
    required = REQUIRED_KEYS[kind]
    keys = set(data.keys())
    if not keys <= allowed:
        raise _RejectedJob(f"unknown job keys: {sorted(keys - allowed)}")
    if not required <= keys:
        raise _RejectedJob(f"missing required job keys: {sorted(required - keys)}")

    device_script = str(repo_root / "tools" / "device")

    if kind == "state":
        argv = [sys.executable, device_script, "state", "--json"]
        return job_id, kind, argv, STATE_TIMEOUT_S

    # kind == "ram-boot"
    image = data.get("image")
    if not isinstance(image, str) or not image or "\x00" in image:
        raise _RejectedJob(f"invalid image path: {image!r}")
    observe_s = data.get("observe_s")
    if (
        type(observe_s) is not int
        or not (OBSERVE_MIN_S <= observe_s <= OBSERVE_MAX_S)
    ):
        raise _RejectedJob(
            f"observe_s must be an integer in {OBSERVE_MIN_S}..{OBSERVE_MAX_S}, got {observe_s!r}"
        )

    expected = None
    if "expected_sha256" in data:
        expected = data.get("expected_sha256")
        if not isinstance(expected, str) or not SHA256_RE.match(expected):
            raise _RejectedJob(
                f"expected_sha256 must be 64 lowercase hex chars, got {expected!r}"
            )

    expect = data.get("expect", "boot-okay")
    if not isinstance(expect, str) or expect not in ALLOWED_EXPECT:
        raise _RejectedJob(f"invalid expect criterion: {expect!r}")

    camera = data.get("camera", False)
    if type(camera) is not bool:
        raise _RejectedJob(f"camera must be a boolean, got {camera!r}")

    strict = data.get("strict", False)
    if type(strict) is not bool:
        raise _RejectedJob(f"strict must be a boolean, got {strict!r}")

    try:
        raw_image = Path(image)
        if raw_image.is_absolute():
            image_path = raw_image.resolve()
        else:
            image_path = (repo_root / raw_image).resolve()
    except (OSError, ValueError) as exc:
        raise _RejectedJob(f"invalid image path {image!r}: {exc}") from exc

    artifacts_root = (repo_root / "artifacts").resolve()
    if not image_path.is_relative_to(artifacts_root):
        raise _RejectedJob(f"image path escapes artifacts/: {image!r}")
    if not image_path.is_file():
        raise _RejectedJob(f"image file not found: {image_path}")

    if expected is not None:
        try:
            actual = _sha256_file(image_path)
        except OSError as exc:
            raise _RejectedJob(f"cannot hash image {image_path}: {exc}") from exc
        if actual != expected:
            raise _RejectedJob(
                f"image sha256 mismatch: expected {expected}, got {actual}"
            )

    argv = [
        sys.executable,
        device_script,
        "ram-boot",
        "--image",
        str(image_path),
        "--observe",
        str(observe_s),
        "--evidence-dir",
        str(queue_dir / "evidence"),
        "--topic",
        f"job-{job_id}",
        "--log-out",
        str(queue_dir / "logs" / f"{job_id}.log"),
        "--expect",
        expect,
        "--json",
    ]
    if camera:
        argv.extend(["--camera", str(queue_dir / "logs" / f"{job_id}-camera")])
    if strict:
        argv.append("--strict")
    timeout_s = float(observe_s) + RAM_BOOT_TIMEOUT_MARGIN_S
    return job_id, kind, argv, timeout_s


def _write_outbox(outbox_dir: Path, filename: str, record: dict) -> bool:
    """Atomically write outbox/<filename> at mode 0600 without overwriting."""
    target = outbox_dir / filename
    if target.exists():
        return False
    tmp = outbox_dir / f".{filename}.{os.getpid()}.tmp"
    payload = (
        json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, payload)
    finally:
        os.close(fd)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, target)
    return True


def _reject_record(
    job_id: str,
    kind,
    error: str,
    started_utc: str,
    finished_utc: str,
) -> dict:
    return {
        "id": job_id,
        "kind": kind if isinstance(kind, str) else None,
        "status": "rejected",
        "executed": False,
        "rc": None,
        "timed_out": False,
        "started_utc": started_utc,
        "finished_utc": finished_utc,
        "elapsed_s": 0.0,
        "command_argv": [],
        "result_json": None,
        "error": error,
    }


def _execute_job(
    running_file: Path,
    repo_root: Path,
    queue_dir: Path,
    run_subprocess,
) -> dict:
    stem = running_file.name[:-5] if running_file.name.endswith(".json") else running_file.stem
    started_utc = _utc_now()
    started_mono = time.monotonic()

    try:
        raw = running_file.read_text(encoding="utf-8")
    except OSError as exc:
        return _reject_record(
            stem, None, f"cannot read job file: {exc}", started_utc, _utc_now()
        )
    try:
        data = json.loads(raw)
    except ValueError as exc:
        return _reject_record(
            stem, None, f"invalid JSON: {exc}", started_utc, _utc_now()
        )
    raw_kind = data.get("kind") if isinstance(data, dict) else None

    try:
        job_id, kind, argv, timeout_s = _validate_job(
            data, stem, repo_root, queue_dir
        )
    except _RejectedJob as exc:
        return _reject_record(
            stem, raw_kind, str(exc), started_utc, _utc_now()
        )

    try:
        proc = run_subprocess(argv, timeout_s, str(repo_root))
    except subprocess.TimeoutExpired as exc:
        finished_utc = _utc_now()
        return {
            "id": job_id,
            "kind": kind,
            "status": "timeout",
            "executed": True,
            "rc": None,
            "timed_out": True,
            "started_utc": started_utc,
            "finished_utc": finished_utc,
            "elapsed_s": round(time.monotonic() - started_mono, 3),
            "command_argv": argv,
            "result_json": None,
            "stdout_tail": _text_tail(getattr(exc, "stdout", None)),
            "stderr_tail": _text_tail(getattr(exc, "stderr", None)),
            "error": f"subprocess timed out after {timeout_s:g}s",
        }
    except OSError as exc:
        finished_utc = _utc_now()
        return {
            "id": job_id,
            "kind": kind,
            "status": "error",
            "executed": False,
            "rc": None,
            "timed_out": False,
            "started_utc": started_utc,
            "finished_utc": finished_utc,
            "elapsed_s": round(time.monotonic() - started_mono, 3),
            "command_argv": argv,
            "result_json": None,
            "stdout_tail": "",
            "stderr_tail": "",
            "error": f"failed to start subprocess: {exc}",
        }

    rc = proc.returncode
    stdout_text = proc.stdout
    stderr_text = proc.stderr
    if isinstance(stdout_text, bytes):
        stdout_text = stdout_text.decode("utf-8", "replace")
    if isinstance(stderr_text, bytes):
        stderr_text = stderr_text.decode("utf-8", "replace")
    result_json = None
    if isinstance(stdout_text, str):
        try:
            result_json = json.loads(stdout_text)
        except ValueError:
            result_json = None
    status = "ok" if rc == 0 else "error"
    record = {
        "id": job_id,
        "kind": kind,
        "status": status,
        "executed": True,
        "rc": rc,
        "timed_out": False,
        "started_utc": started_utc,
        "finished_utc": _utc_now(),
        "elapsed_s": round(time.monotonic() - started_mono, 3),
        "command_argv": argv,
        "result_json": result_json,
        "stdout_tail": _text_tail(stdout_text),
        "stderr_tail": _text_tail(stderr_text),
    }
    if rc != 0:
        record["error"] = f"subprocess exited rc={rc}"
    return record


def _recover_stale_running(
    running_dir: Path, outbox_dir: Path, done_dir: Path
) -> int:
    """Mark leftover running/*.json as interrupted errors; NEVER re-execute."""
    stale = 0
    entries = sorted(
        p
        for p in running_dir.iterdir()
        if p.is_file() and p.name.endswith(".json") and not p.name.startswith(".")
    )
    for entry in entries:
        name = entry.name
        stem = name[:-5]
        outbox_target = outbox_dir / name
        if not outbox_target.exists():
            kind = None
            try:
                payload = json.loads(entry.read_text(encoding="utf-8"))
                if isinstance(payload, dict) and isinstance(payload.get("kind"), str):
                    kind = payload["kind"]
            except (OSError, ValueError):
                kind = None
            now = _utc_now()
            record = {
                "id": stem,
                "kind": kind,
                "status": "error",
                "executed": False,
                "rc": None,
                "timed_out": False,
                "started_utc": now,
                "finished_utc": now,
                "elapsed_s": 0.0,
                "command_argv": [],
                "result_json": None,
                "error": "interrupted/stale running job from previous worker",
            }
            _write_outbox(outbox_dir, name, record)
        os.replace(entry, done_dir / name)
        stale += 1
    return stale


def run_queue(
    *,
    repo_root: Path | str,
    queue_dir: Path | str,
    max_jobs: int = 8,
    idle_timeout: float = 900.0,
    poll_interval: float = 1.0,
    once: bool = False,
    run_subprocess=None,
    sleep_fn=None,
    monotonic_fn=None,
) -> dict:
    """Run the controlled queue worker and return a summary dict.

    Raises QueueError for invalid options (exit 2), busy runner.lock or
    initialization/IO failure (exit 1).
    """
    _validate_runner_options(max_jobs, idle_timeout, poll_interval)

    if queue_dir is None or str(queue_dir).strip() == "":
        raise QueueError("--queue-dir is required", EXIT_USAGE)
    try:
        repo_path = Path(repo_root).resolve()
    except (OSError, ValueError) as exc:
        raise QueueError(f"invalid --root: {exc}", EXIT_USAGE) from exc
    device_script = repo_path / "tools" / "device"
    if not device_script.is_file():
        raise QueueError(f"missing device tool script: {device_script}", EXIT_FAIL)

    qdir = Path(queue_dir).resolve()
    try:
        for sub in QUEUE_SUBDIRS:
            (qdir / sub).mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise QueueError(f"cannot initialize queue dir {qdir}: {exc}", EXIT_FAIL) from exc

    run_fn = run_subprocess if run_subprocess is not None else _default_run_subprocess
    sleep = sleep_fn if sleep_fn is not None else time.sleep
    mono = monotonic_fn if monotonic_fn is not None else time.monotonic

    fl = _load_file_lock_module()
    lock_path = qdir / "runner.lock"
    metadata = {
        "kind": "raphael-device-queue",
        "pid": os.getpid(),
        "worktree": str(repo_path),
    }
    try:
        with fl.exclusive_file_lock(
            lock_path,
            wait_s=0.0,
            metadata=metadata,
            label=f"queue runner lock ({lock_path})",
        ):
            return _run_locked(
                qdir=qdir,
                repo_path=repo_path,
                max_jobs=max_jobs,
                idle_timeout=float(idle_timeout),
                poll_interval=float(poll_interval),
                once=once,
                run_fn=run_fn,
                sleep=sleep,
                mono=mono,
            )
    except fl.LockBusyError as exc:
        raise QueueError(f"queue runner lock busy: {exc}", EXIT_FAIL) from exc


def _run_locked(
    *,
    qdir: Path,
    repo_path: Path,
    max_jobs: int,
    idle_timeout: float,
    poll_interval: float,
    once: bool,
    run_fn,
    sleep,
    mono,
) -> dict:
    inbox = qdir / "inbox"
    running = qdir / "running"
    done = qdir / "done"
    outbox = qdir / "outbox"
    stop_file = qdir / "STOP"
    try:
        stale_recovered = _recover_stale_running(running, outbox, done)
    except OSError as exc:
        raise QueueError(f"cannot recover stale running jobs: {exc}", EXIT_FAIL) from exc

    counts = {"ok": 0, "error": 0, "rejected": 0, "timeout": 0}
    processed = 0
    duplicates = 0
    stopped_by_file = False
    reason = None
    idle_deadline = mono() + idle_timeout

    while True:
        if stop_file.exists():
            stopped_by_file = True
            reason = "stop-file"
            break
        if processed >= max_jobs:
            reason = "max-jobs"
            break
        try:
            candidates = sorted(
                p
                for p in inbox.iterdir()
                if p.is_file()
                and p.name.endswith(".json")
                and not p.name.startswith(".")
            )
        except OSError as exc:
            raise QueueError(f"cannot list inbox {inbox}: {exc}", EXIT_FAIL) from exc

        did_work = False
        for cand in candidates:
            if stop_file.exists():
                stopped_by_file = True
                reason = "stop-file"
                break
            if processed >= max_jobs:
                break
            name = cand.name
            outbox_target = outbox / name
            done_target = done / name
            # Replay protection: never execute or overwrite an existing result.
            if outbox_target.exists() or done_target.exists():
                try:
                    os.replace(cand, done_target)
                except FileNotFoundError:
                    continue
                duplicates += 1
                did_work = True
                continue
            running_target = running / name
            try:
                # Atomic claim: move out of inbox BEFORE reading/parsing.
                os.replace(cand, running_target)
            except FileNotFoundError:
                continue
            except OSError as exc:
                raise QueueError(f"cannot claim job {name}: {exc}", EXIT_FAIL) from exc
            did_work = True
            processed += 1
            record = _execute_job(running_target, repo_path, qdir, run_fn)
            try:
                _write_outbox(outbox, name, record)
                os.replace(running_target, done_target)
            except OSError as exc:
                raise QueueError(f"cannot finalize job {name}: {exc}", EXIT_FAIL) from exc
            status = record.get("status")
            if status in counts:
                counts[status] += 1

        if reason == "stop-file":
            break
        if processed >= max_jobs:
            reason = "max-jobs"
            break
        if did_work:
            idle_deadline = mono() + idle_timeout
            continue
        if stop_file.exists():
            stopped_by_file = True
            reason = "stop-file"
            break
        if once:
            reason = "once"
            break
        now = mono()
        if now >= idle_deadline:
            reason = "idle-timeout"
            break
        sleep_for = min(poll_interval, max(0.0, idle_deadline - now))
        if sleep_for > 0:
            sleep(sleep_for)

    return {
        "processed": processed,
        "ok": counts["ok"],
        "error": counts["error"],
        "rejected": counts["rejected"],
        "timeout": counts["timeout"],
        "stopped_by_file": stopped_by_file,
        "reason": reason,
        "duplicates": duplicates,
        "stale_recovered": stale_recovered,
    }
