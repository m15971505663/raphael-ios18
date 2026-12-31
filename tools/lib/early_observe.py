#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Controlled pre-userspace RAM-boot observation helpers for tools/device.

Observes host-side signals around `fastboot boot` (RAM-only, never writes device
flash): UDP kernel-log datagram arrivals, USB VID:PID transitions read from
sysfs, host network interface names read from sysfs, and (only on explicit
request) bounded ffmpeg frame capture.  Never runs nmcli/ip or changes host
network configuration.  Never acquires the device file lock itself: callers
(tools/device main) already hold it for the whole ram-boot invocation.

Privacy: raw UDP payloads and fastboot output are not persisted here; the UDP
log file records only `<t_s> bytes=<len>` arrival metadata, and timeline /
evidence.json carry aggregate counts, USB VID:PID pairs and interface names only.
"""
from __future__ import annotations

import datetime
import json
import math
import os
import re
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

TOPIC_RE = re.compile(r"^[a-z0-9][a-z0-9-]*$")
DATE_DIR_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})-([a-z0-9][a-z0-9-]*)$")
TASK_RE = re.compile(r"^T-[A-Z0-9]+(?:-[A-Z0-9]+)*$")
USB_ID_RE = re.compile(r"^[0-9a-f]{4}$")

VERDICTS = ("pass", "fail", "blocked", "warn")
EXPECT_MODES = ("udp", "usb-ecm", "boot-okay", "none")

# USB VID:PID identifiers (two-field vendor:product, not MAC addresses):
# 18d1:d00d = Google fastboot mode; 0525:a4a1 = Linux CDC ECM gadget class pair;
# 1209:0001 = raphael iOS USB ECM gadget pair (usb_ecm expect matches these two).
FASTBOOT_USB_ID = "18d1:d00d"
ECM_USB_IDS = frozenset(("0525:a4a1", "1209:0001"))

# Host-side observation conventions (not device hardware timing parameters):
# - Sample USB/net sysfs every 0.5 s: fast enough to catch fastboot disconnect and
#   gadget re-enumeration on a multi-second boot without busy-looping host sysfs.
# - Bounded socket timeout (0.2 s) wakes the reader thread regularly to notice
#   stop_event so close never blocks indefinitely on recvfrom.
# - Failed boots get a short 1 s tail window instead of stalling for the full
#   post-OKAY observation duration; verdict is already known fail.
# - Camera budget mirrors the bounded 28 s / 30 fps retry-1..9 host recordings,
#   capped at 30 s and min(observe, 30) per invocation, with bounded SIGTERM grace.
DEFAULT_SAMPLE_INTERVAL_S = 0.5
UDP_RECV_TIMEOUT_S = 0.2
FAILED_BOOT_TAIL_S = 1.0
CAMERA_MAX_DURATION_S = 30.0
CAMERA_FPS = 30
CAMERA_TERM_GRACE_S = 3.0
THREAD_JOIN_TIMEOUT_S = 5.0
UDP_SAMPLE_KEEP = 32
UDP_FLUSH_EVERY = 16

DEFAULT_EVIDENCE_PARENT_NAME = "调试记录"


class ObserveConfigError(ValueError):
    """Invalid observation CLI/configuration value (caller maps to EXIT_USAGE)."""


def validate_topic(topic: str) -> str:
    if not isinstance(topic, str) or not TOPIC_RE.fullmatch(topic):
        raise ObserveConfigError(
            f"--topic is invalid: expected lowercase letters/digits/hyphens "
            f"starting with a letter or digit: {topic!r}"
        )
    return topic


def validate_udp_port(port: int) -> int:
    if type(port) is not int or not (1 <= port <= 65535):
        raise ObserveConfigError(f"--udp-port must be an integer in 1..65535, got {port!r}")
    return port


def validate_task_id(task_id: str | None) -> str | None:
    if task_id is None:
        return None
    if not isinstance(task_id, str) or not TASK_RE.fullmatch(task_id):
        raise ObserveConfigError(f"--task-id is invalid (expected T-[A-Z0-9-...]): {task_id!r}")
    return task_id


def _validate_duration(value: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ObserveConfigError(f"--observe must be a positive number, got {value!r}")
    duration = float(value)
    if not math.isfinite(duration) or duration <= 0:
        raise ObserveConfigError(f"--observe must be a positive finite number, got {value!r}")
    return duration


def compute_verdict(
    expect: str, boot_ok: bool, udp_packets: int, usb_ecm_seen: bool
) -> str:
    """Pure pass/fail criterion for a completed observation window."""
    if not boot_ok:
        return "fail"
    if expect in ("none", "boot-okay"):
        return "pass"
    if expect == "udp":
        return "pass" if udp_packets > 0 else "fail"
    if expect == "usb-ecm":
        return "pass" if usb_ecm_seen else "fail"
    raise ObserveConfigError(f"unsupported expect mode: {expect!r}")


def read_usb_ids(sysfs_usb_root: Path) -> frozenset[str]:
    """Read `vid:pid` (lowercase) from sysfs USB entries, ignoring unreadable ones."""
    found: set[str] = set()
    try:
        entries = list(sysfs_usb_root.iterdir())
    except OSError:
        return frozenset()
    for entry in entries:
        try:
            vid = (entry / "idVendor").read_text(encoding="utf-8").strip().lower()
            pid = (entry / "idProduct").read_text(encoding="utf-8").strip().lower()
        except OSError:
            continue
        if USB_ID_RE.fullmatch(vid) and USB_ID_RE.fullmatch(pid):
            found.add(f"{vid}:{pid}")
    return frozenset(found)


def read_net_ifaces(sysfs_net_root: Path) -> frozenset[str]:
    """Read host network interface names only (no addresses/MACs, no subprocesses)."""
    try:
        return frozenset(os.listdir(sysfs_net_root))
    except OSError:
        return frozenset()


def resolve_evidence_location(
    evidence_root: Path, topic: str, *, today_utc: str | None = None
) -> tuple[Path, str, str]:
    """Return `(evidence_dir, date, topic)` with dir name == `<date>-<topic>`.

    If `evidence_root.name` is already `<YYYY-MM-DD>-<topic>`, that directory is
    used directly and its date/topic are authoritative.  Otherwise a child named
    `<UTC-date>-<topic>` is created under `evidence_root`.
    """
    match = DATE_DIR_RE.fullmatch(evidence_root.name)
    if match:
        date_part, topic_part = match.group(1), match.group(2)
        try:
            datetime.date.fromisoformat(date_part)
        except ValueError as exc:
            raise ObserveConfigError(
                f"--evidence-dir basename has invalid calendar date: {date_part}"
            ) from exc
        validate_topic(topic_part)
        return evidence_root, date_part, topic_part
    validate_topic(topic)
    date_part = today_utc or datetime.datetime.now(datetime.timezone.utc).date().isoformat()
    return evidence_root / f"{date_part}-{topic}", date_part, topic


def _write_private_text(path: Path, text: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        os.fchmod(handle.fileno(), 0o600)
        handle.write(text)


class ObservationOptions:
    """Validated immutable configuration for one EarlyObserver run."""

    def __init__(
        self,
        *,
        duration_s: float,
        expect: str = "udp",
        udp_bind: str = "0.0.0.0",
        udp_port: int = 5140,
        evidence_root: Path,
        topic: str = "m1-ram-observe",
        task_id: str | None = None,
        camera_dir: Path | None = None,
        image_name: str = "<boot-image>",
        sysfs_usb_root: Path = Path("/sys/bus/usb/devices"),
        sysfs_net_root: Path = Path("/sys/class/net"),
        sample_interval_s: float = DEFAULT_SAMPLE_INTERVAL_S,
    ) -> None:
        self.duration_s = _validate_duration(duration_s)
        if expect not in EXPECT_MODES:
            raise ObserveConfigError(
                f"--expect must be one of {', '.join(EXPECT_MODES)}, got {expect!r}"
            )
        if not isinstance(udp_bind, str) or not udp_bind.strip():
            raise ObserveConfigError("--udp-bind must be a non-empty host/address string")
        self.expect = expect
        self.udp_bind = udp_bind
        self.udp_port = validate_udp_port(udp_port)
        self.evidence_root = Path(evidence_root)
        self.topic = validate_topic(topic)
        self.task_id = validate_task_id(task_id)
        self.camera_dir = Path(camera_dir) if camera_dir is not None else None
        self.image_name = str(image_name)
        self.sysfs_usb_root = Path(sysfs_usb_root)
        self.sysfs_net_root = Path(sysfs_net_root)
        interval = float(sample_interval_s)
        if not math.isfinite(interval) or interval <= 0:
            raise ObserveConfigError("sample_interval_s must be positive and finite")
        self.sample_interval_s = interval


class EarlyObserver:
    """Lifecycle-managed observation session.

    `start()` binds UDP and snapshots baselines before `fastboot boot` runs;
    `complete(boot_result)` observes for `duration_s` after `fastboot boot`
    returns, computes verdict, writes evidence and releases all resources.
    `close_resources()` is idempotent and safe in a `finally` handler.
    `summary` is populated by `complete()`.
    """

    def __init__(self, options: ObservationOptions) -> None:
        self.options = options
        self.evidence_dir: Path | None = None
        self.date = ""
        self.topic = options.topic
        self.t0 = 0.0
        self.summary: dict[str, object] | None = None
        self._started = False
        self._closed = False
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._sock: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._udp_log = None
        self._camera_proc: subprocess.Popen | None = None
        self._camera_stderr = None
        self._packet_count = 0
        self._first_packets: list[dict[str, object]] = []
        self._timeline: list[dict[str, object]] = []
        self._baseline_usb: frozenset[str] = frozenset()
        self._baseline_net: frozenset[str] = frozenset()
        self._prev_usb: frozenset[str] = frozenset()
        self._prev_net: frozenset[str] = frozenset()
        self._usb_new_first_seen: dict[str, float] = {}
        self._usb_fastboot_lost_s: float | None = None
        self._usb_ecm_seen = False
        self._net_added: set[str] = set()
        self._camera_available = False
        self._camera_frames = 0
        self.warnings: list[str] = []

    def _elapsed(self) -> float:
        return round(time.monotonic() - self.t0, 3)

    def _record(self, event: str, **fields: object) -> None:
        item = {"t_s": self._elapsed(), "event": event, **fields}
        with self._lock:
            self._timeline.append(item)

    def start(self) -> None:
        """Bind UDP socket, open logs, snapshot USB/net baselines, start camera."""
        if self._started:
            raise RuntimeError("EarlyObserver.start called twice")
        ev_dir, date_part, topic_part = resolve_evidence_location(
            self.options.evidence_root, self.options.topic
        )
        ev_dir.mkdir(parents=True, exist_ok=True)
        logs_dir = ev_dir / "logs"
        logs_dir.mkdir(parents=True, exist_ok=True)
        self.evidence_dir = ev_dir
        self.date = date_part
        self.topic = topic_part

        fd = os.open(logs_dir / "udp-5140.log", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        self._udp_log = os.fdopen(fd, "w", encoding="utf-8")
        os.fchmod(self._udp_log.fileno(), 0o600)
        self._udp_log.write(
            "# metadata-only UDP log: raw payloads intentionally omitted (privacy)\n"
            "# format: t_rel_s bytes=<payload_length>\n"
        )
        self._udp_log.flush()

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((self.options.udp_bind, self.options.udp_port))
            sock.settimeout(UDP_RECV_TIMEOUT_S)
        except OSError:
            sock.close()
            raise

        self._baseline_usb = read_usb_ids(self.options.sysfs_usb_root)
        self._prev_usb = self._baseline_usb
        self._baseline_net = read_net_ifaces(self.options.sysfs_net_root)
        self._prev_net = self._baseline_net
        self._usb_ecm_seen = bool(self._baseline_usb & ECM_USB_IDS)

        self.t0 = time.monotonic()
        self._sock = sock
        self._started = True
        self._record(
            "observe_start",
            expect=self.options.expect,
            observe_s=self.options.duration_s,
            udp_port=self.options.udp_port,
            usb_baseline=sorted(self._baseline_usb),
            net_ifaces_baseline=sorted(self._baseline_net),
        )
        self._thread = threading.Thread(
            target=self._udp_reader, name="early-observe-udp", daemon=True
        )
        self._thread.start()
        self._start_camera()

    def _udp_reader(self) -> None:
        while not self._stop.is_set():
            sock = self._sock
            if sock is None:
                break
            try:
                data, _addr = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break
            rel = self._elapsed()
            size = len(data)
            with self._lock:
                self._packet_count += 1
                if self._packet_count == 1:
                    self._timeline.append(
                        {"t_s": rel, "event": "udp_first_packet", "bytes": size}
                    )
                if len(self._first_packets) < UDP_SAMPLE_KEEP:
                    self._first_packets.append({"t_s": rel, "bytes": size})
                if self._udp_log is not None:
                    self._udp_log.write(f"{rel:.3f} bytes={size}\n")
                    if self._packet_count % UDP_FLUSH_EVERY == 0:
                        self._udp_log.flush()
        if self._udp_log is not None:
            try:
                self._udp_log.flush()
            except OSError:
                pass

    def _start_camera(self) -> None:
        if self.options.camera_dir is None:
            return
        ffmpeg_bin = shutil.which("ffmpeg")
        if not ffmpeg_bin:
            self._camera_available = False
            self.warnings.append(
                "ffmpeg not found in PATH; camera recording skipped (no frames faked)"
            )
            self._record("camera_skipped", reason="ffmpeg-not-found")
            return
        cam_dir = self.options.camera_dir
        cam_dir.mkdir(parents=True, exist_ok=True)
        rec_duration = min(self.options.duration_s, CAMERA_MAX_DURATION_S)
        stderr_path = cam_dir / "ffmpeg.log"
        self._camera_stderr = open(stderr_path, "w", encoding="utf-8")
        pattern = str(cam_dir / "seq-%04d.jpg")
        argv = [
            ffmpeg_bin,
            "-hide_banner",
            "-loglevel",
            "error",
            "-y",
            "-f",
            "v4l2",
            "-input_format",
            "mjpeg",
            "-video_size",
            "1280x720",
            "-framerate",
            str(CAMERA_FPS),
            "-i",
            "/dev/video0",
            "-t",
            f"{rec_duration:g}",
            "-vf",
            f"fps={CAMERA_FPS}",
            "-q:v",
            "3",
            pattern,
        ]
        try:
            self._camera_proc = subprocess.Popen(
                argv,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=self._camera_stderr,
                start_new_session=True,
            )
        except OSError as exc:
            self._camera_stderr.close()
            self._camera_stderr = None
            self._camera_available = False
            self.warnings.append(f"ffmpeg failed to start: {exc}")
            self._record("camera_skipped", reason="ffmpeg-start-failed")
            return
        self._camera_available = True
        self._record("camera_start", duration_s=rec_duration, fps=CAMERA_FPS)

    def _sample_once(self) -> None:
        cur_usb = read_usb_ids(self.options.sysfs_usb_root)
        cur_net = read_net_ifaces(self.options.sysfs_net_root)
        if cur_usb != self._prev_usb:
            added = sorted(cur_usb - self._prev_usb)
            removed = sorted(self._prev_usb - cur_usb)
            self._record(
                "usb_state",
                added=added,
                removed=removed,
                fastboot_present=FASTBOOT_USB_ID in cur_usb,
            )
            if (
                FASTBOOT_USB_ID in self._prev_usb
                and FASTBOOT_USB_ID not in cur_usb
                and self._usb_fastboot_lost_s is None
            ):
                self._usb_fastboot_lost_s = self._elapsed()
            self._prev_usb = cur_usb
        if cur_net != self._prev_net:
            self._record(
                "net_ifaces",
                added=sorted(cur_net - self._prev_net),
                removed=sorted(self._prev_net - cur_net),
            )
            self._prev_net = cur_net
        for usb_id in sorted(cur_usb - self._baseline_usb):
            self._usb_new_first_seen.setdefault(usb_id, self._elapsed())
        self._net_added.update(cur_net - self._baseline_net)
        if cur_usb & ECM_USB_IDS:
            self._usb_ecm_seen = True

    def _sample_window(self, boot_ok: bool) -> float:
        window_s = (
            self.options.duration_s
            if boot_ok
            else min(FAILED_BOOT_TAIL_S, self.options.duration_s)
        )
        begin = time.monotonic()
        last_udp_report_sec = int(self._elapsed())
        last_udp_report_count = -1
        while True:
            elapsed_after_boot = time.monotonic() - begin
            if elapsed_after_boot >= window_s:
                break
            remaining = window_s - elapsed_after_boot
            self._stop.wait(min(self.options.sample_interval_s, remaining))
            self._sample_once()
            sec_bucket = int(self._elapsed())
            count = self._udp_count()
            if sec_bucket > last_udp_report_sec and count != last_udp_report_count:
                self._record("udp_count", packets=count)
                last_udp_report_sec = sec_bucket
                last_udp_report_count = count
        self._sample_once()
        self._record("udp_count", packets=self._udp_count())
        return round(time.monotonic() - begin, 3)

    def _udp_count(self) -> int:
        with self._lock:
            return self._packet_count

    def complete(self, boot_result: dict[str, object]) -> dict[str, object]:
        """Run post-boot observation window, compute verdict, write evidence."""
        if not self._started:
            raise RuntimeError("EarlyObserver.complete called before start")
        try:
            boot_ok = bool(boot_result.get("ok"))
            observed_s = self._sample_window(boot_ok)
            # Quiesce socket/thread/camera first so counters and timeline are
            # frozen and self-consistent before serializing evidence files.
            self.close_resources()
            packets = self._udp_count()
            verdict = compute_verdict(
                self.options.expect, boot_ok, packets, self._usb_ecm_seen
            )
            summary: dict[str, object] = {
                "evidence_dir": str(self.evidence_dir),
                "expect": self.options.expect,
                "duration_s": self.options.duration_s,
                "observed_after_boot_s": observed_s,
                "boot_ok": boot_ok,
                "boot_stage_reached": "boot-ok" if boot_ok else "fastboot-failed",
                "verdict": verdict,
                "udp_packets": packets,
                "udp_port": self.options.udp_port,
                "udp_first_packets": list(self._first_packets),
                "usb_baseline": sorted(self._baseline_usb),
                "usb_final": sorted(self._prev_usb),
                "usb_fastboot_lost_s": self._usb_fastboot_lost_s,
                "usb_new_ids": sorted(self._usb_new_first_seen),
                "usb_new_first_seen_s": dict(sorted(self._usb_new_first_seen.items())),
                "usb_ecm_seen": self._usb_ecm_seen,
                "net_ifaces_baseline": sorted(self._baseline_net),
                "net_ifaces_added": sorted(self._net_added),
                "camera_requested": self.options.camera_dir is not None,
                "camera_available": self._camera_available,
                "camera_frames": self._camera_frames,
                "warnings": list(self.warnings),
            }
            self.summary = summary
            self._record("observation_end", udp_packets=packets, verdict=verdict, boot_ok=boot_ok)
            self._write_evidence_files(boot_result, summary)
            return summary
        finally:
            self.close_resources()

    def close_resources(self) -> None:
        """Idempotently stop camera, stop/join UDP thread, close socket and logs."""
        if self._closed:
            return
        self._closed = True
        self._stop.set()

        proc = self._camera_proc
        if proc is not None:
            if proc.poll() is None:
                try:
                    proc.terminate()
                    proc.wait(timeout=CAMERA_TERM_GRACE_S)
                except subprocess.TimeoutExpired:
                    try:
                        proc.kill()
                    except OSError:
                        pass
                    try:
                        proc.wait(timeout=CAMERA_TERM_GRACE_S)
                    except subprocess.TimeoutExpired:
                        pass
                except OSError:
                    pass
            cam_dir = self.options.camera_dir
            if cam_dir is not None and cam_dir.is_dir():
                self._camera_frames = len(list(cam_dir.glob("seq-*.jpg")))
            if self._camera_available:
                self._record("camera_end", frames=self._camera_frames)
            self._camera_proc = None
        if self._camera_stderr is not None:
            try:
                self._camera_stderr.close()
            except OSError:
                pass
            self._camera_stderr = None

        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(timeout=THREAD_JOIN_TIMEOUT_S)
        if self._udp_log is not None:
            try:
                self._udp_log.close()
            except OSError:
                pass
            self._udp_log = None

    def _write_evidence_files(
        self, boot_result: dict[str, object], summary: dict[str, object]
    ) -> None:
        assert self.evidence_dir is not None
        timeline_lines = [
            json.dumps(item, ensure_ascii=False, sort_keys=True)
            for item in self._timeline
        ]
        _write_private_text(
            self.evidence_dir / "timeline.jsonl", "\n".join(timeline_lines) + "\n"
        )

        evidence: dict[str, object] = {
            "schema_version": 1,
            "kind": "raphael-ram-boot-observation",
            "date": self.date,
            "topic": self.topic,
            "verdict": summary["verdict"],
            # RAM-only boot: device flash is never written.
            "readonly": True,
            "device_writes": False,
            "device_flash_writes": False,
            "flash_written": False,
            "observation": summary,
            "warnings": list(self.warnings),
        }
        if self.options.task_id is not None:
            evidence["task"] = self.options.task_id
        _write_private_text(
            self.evidence_dir / "evidence.json",
            json.dumps(evidence, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        )

        sha = boot_result.get("image_sha256") or "unknown"
        command_text = (
            "RAM-only boot + host observation (no flash write; raw UDP payloads not stored)\n"
            f"./tools/device ram-boot --image <{self.options.image_name}> "
            f"--observe {self.options.duration_s:g} --expect {self.options.expect} "
            f"--udp-bind <bind-host> --udp-port {self.options.udp_port}\n"
            f"image_sha256={sha}\n"
        )
        _write_private_text(self.evidence_dir / "commands.txt", command_text)
