#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Cross-process advisory file locks (fcntl.flock) with holder metadata.

Designed for coordinating multiple git worktrees / agent sessions on one host:
- All worktrees default to the same lock file outside the repository (e.g.
  /tmp/raphael-device.lock), so locks work across worktrees.
- Locks are advisory on the inode opened via os.open; the lock file is NEVER
  unlinked on release (unlinking would let a new process lock a fresh inode
  while an old holder still locks the unlinked inode, splitting exclusion).
- If a holder crashes or is killed with SIGKILL, the kernel releases flock
  automatically when the last file descriptor is closed. Metadata JSON in the
  file is diagnostic only and never used to decide lock ownership.
- Default lock ordering: callers must not nest acquisitions of the same lock
  file (reentrant acquisition from the same process would deadlock on the
  separate fd). Use bounded wait_s to fail cleanly instead of hanging forever.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import math
import os
import time
from pathlib import Path

# Poll interval while waiting for a contended lock. Host coordination value
# (not hardware timing): short enough for interactive CLI use, avoids busy spin.
DEFAULT_POLL_S = 0.2
MAX_LOCK_FILE_BYTES = 65536


class LockBusyError(RuntimeError):
    """Raised when a file lock cannot be acquired within wait_s."""

    def __init__(self, message: str, holder: dict | None = None) -> None:
        super().__init__(message)
        self.holder = holder or {}


def _clean_metadata(value) -> dict:
    if not isinstance(value, dict):
        return {}
    out: dict = {}
    for key, val in value.items():
        if not isinstance(key, str) or len(key) > 64:
            continue
        if isinstance(val, (int, float, bool)) or val is None:
            out[key] = val
        elif isinstance(val, str):
            out[key] = val[:200]
    return out


def _read_holder(fd: int) -> dict:
    try:
        raw = os.pread(fd, MAX_LOCK_FILE_BYTES, 0)
        data = json.loads(raw.decode("utf-8", "replace"))
        return _clean_metadata(data) if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _format_holder(holder: dict) -> str:
    if not holder:
        return "holder unknown"
    parts = []
    for key in ("pid", "command", "worktree", "task", "started_epoch"):
        if key in holder and holder[key] not in (None, ""):
            parts.append(f"{key}={holder[key]}")
    return ", ".join(parts) if parts else "holder metadata present"


@contextlib.contextmanager
def exclusive_file_lock(
    lock_path: Path | str,
    *,
    wait_s: float = 0.0,
    poll_s: float = DEFAULT_POLL_S,
    metadata: dict | None = None,
    label: str = "resource",
):
    """Acquire an exclusive flock at lock_path with a bounded wait.

    Yields the acquired lock file path (Path). Raises LockBusyError on timeout
    or immediate contention (when wait_s == 0). Raises ValueError on invalid
    wait_s/poll_s arguments before touching any file.
    """
    if not isinstance(wait_s, (int, float)) or isinstance(wait_s, bool) or not math.isfinite(wait_s) or wait_s < 0:
        raise ValueError(f"wait_s must be a finite number >= 0, got {wait_s!r}")
    if not isinstance(poll_s, (int, float)) or isinstance(poll_s, bool) or not math.isfinite(poll_s) or poll_s <= 0:
        raise ValueError(f"poll_s must be a finite number > 0, got {poll_s!r}")

    path = Path(lock_path).absolute()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    acquired = False
    deadline = time.monotonic() + float(wait_s)
    try:
        try:
            os.fchmod(fd, 0o600)
        except OSError:
            pass
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                acquired = True
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    holder = _read_holder(fd)
                    raise LockBusyError(
                        f"{label} is locked by another process ({_format_holder(holder)})",
                        holder=holder,
                    ) from None
                time.sleep(min(float(poll_s), max(0.0, deadline - time.monotonic())))

        record = {
            "pid": os.getpid(),
            "started_epoch": round(time.time(), 3),
        }
        record.update(_clean_metadata(metadata))
        payload = json.dumps(record, sort_keys=True).encode("utf-8")
        if len(payload) < MAX_LOCK_FILE_BYTES // 2:
            try:
                os.ftruncate(fd, 0)
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, payload)
            except OSError:
                # Diagnostic metadata failure never affects lock safety.
                pass
        yield path
    finally:
        if acquired:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
        os.close(fd)
