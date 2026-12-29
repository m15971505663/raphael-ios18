# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host tests for the T-M2-14 minimal userland boot path.

These tests catch:
  - boot metadata not stamped into /chosen or lost by ADT serialization;
  - XNU patch series missing the boot metadata sysctl hook (root RW mount ->
    /sbin/launchd evidence anchors, no new boot-arg);
  - firstboot not enforcing the /sbin/launchd entry or marker tmp directory
    permissions before userland starts;
  - earlyfix not reading kern.raphael_boot_version / kern.raphael_kernel_sha256
    or not writing boot_version/kernel_sha/time/bootinfo into the health marker;
  - missing launchd / rootfs / metadata / marker-write failures being
    swallowed, or repeated boots appending instead of rewriting the marker;
  - real runtime/overlay.toml no longer installing earlyfix and its LaunchDaemon;
  - mutations to the earlyfix script, firstboot checks, bootstrap metadata,
    XNU patch or overlay contract going undetected.
"""
from __future__ import annotations

import copy
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import plistlib
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BOOT_INTEGRATE = ROOT / "boot" / "integrate.py"
ADTLIB_PATH = ROOT / "boot" / "adt" / "adtlib.py"
FIRSTBOOT = ROOT / "image" / "firstboot.py"
EARLYFIX = ROOT / "runtime" / "src" / "earlyfix.sh"
LAUNCHD_PLIST = ROOT / "runtime" / "src" / "org.raphael.earlyfix.plist"
OVERLAY = ROOT / "runtime" / "overlay.toml"
PINS_XNU = ROOT / "pins" / "xnu.toml"
PATCH_DIR = ROOT / "kernel" / "patches" / "xnu-11215.81.4"
SERIES = PATCH_DIR / "series"
BOOT_INFO_PATCH = (
    PATCH_DIR
    / "core/0006-expose-boot-metadata-from-chosen-for-health-marker.patch"
)
RW_ROOT_PATCH = (
    PATCH_DIR
    / "core/0005-enable-read-write-hfs-root-with-flush-durability.patch"
)
CORE_MANIFEST = ROOT / "kernel" / "subsystems" / "core-kernel" / "manifest.toml"
MARKER_REL = "private/var/tmp/raphael-boot-healthy"
LOG_REL = "private/var/tmp/raphael-earlyfix.log"
BOOT_VERSION = "0.1.0"
KERNEL_SHA = "0123456789abcdef" * 4
VALID_VERSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,62}$")
VALID_SHA_RE = re.compile(r"^[0-9a-f]{64}$")
TIME_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def _load(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


integrate = _load("raphael_userland_boot_integrate", BOOT_INTEGRATE)
adtlib = _load("raphael_userland_boot_adtlib", ADTLIB_PATH)
firstboot = _load("raphael_userland_boot_firstboot", FIRSTBOOT)


def _prop(key: str, value: bytes, flag: int = 0) -> bytes:
    key_raw = key.encode("utf-8")
    assert len(key_raw) < 32
    raw_len = len(value) | (flag << 31)
    return (
        key_raw.ljust(32, b"\0")
        + struct.pack("<I", raw_len)
        + value
        + b"\0" * ((-len(value)) & 3)
    )


def _node(props: list[tuple[str, bytes, int]], children: list[bytes]) -> bytes:
    out = struct.pack("<II", len(props), len(children))
    for key, value, flag in props:
        out += _prop(key, value, flag)
    return out + b"".join(children)


def _s(value: str) -> bytes:
    return value.encode("utf-8") + b"\0"


def synthetic_adt(*, with_chosen: bool = True) -> bytes:
    product = _node(
        [
            ("name", _s("product"), 0),
            ("product-name", _s("iPhone10,3"), 0),
        ],
        [],
    )
    chosen = _node(
        [
            ("name", _s("chosen"), 0),
            ("crypto-hash-method", _s("sha2-384"), 0),
        ],
        [],
    )
    children = [product, chosen] if with_chosen else [product]
    return _node(
        [
            ("name", _s("device-tree"), 0),
            ("model", _s("iPhone10,3"), 0),
            ("target-type", _s("D22"), 0),
            ("target-sub-type", _s("D22AP"), 0),
            ("compatible", _s("D22AP") + _s("iPhone10,3") + _s("AppleARM"), 0),
        ],
        children,
    )


def chosen_metadata(adt_bytes: bytes) -> dict[str, bytes]:
    root = adtlib.parse_adt(adt_bytes)
    _product, chosen = adtlib.validate_required_structure(root)
    result: dict[str, bytes] = {}
    for key in ("raphael-boot-version", "raphael-kernel-sha256"):
        prop = chosen.get(key)
        if prop is None:
            raise AssertionError(f"missing /chosen/{key}")
        if not prop.value.endswith(b"\0"):
            raise AssertionError(f"/chosen/{key} is not NUL-terminated")
        result[key] = prop.value[:-1]
    return result


def check_xnu_boot_hooks(patch_text: str, rw_patch_text: str) -> None:
    changed = re.findall(r"^diff --git a/(\S+) b/(\S+)$", patch_text, re.M)
    if changed != [("bsd/kern/kern_mib.c", "bsd/kern/kern_mib.c")]:
        raise AssertionError(f"unexpected patch files: {changed}")
    for needle in (
        'SecureDTGetProperty(chosen, "raphael-boot-version"',
        'SecureDTGetProperty(chosen, "raphael-kernel-sha256"',
        "raphael_boot_version_string_valid",
        "raphael_kernel_sha256_string_valid",
        "SYSCTL_PROC(_kern, OID_AUTO, raphael_boot_version",
        "SYSCTL_PROC(_kern, OID_AUTO, raphael_kernel_sha256",
        "sysctl_io_string(req, raphael_boot_version",
        "sysctl_io_string(req, raphael_kernel_sha256",
        "return ENOENT;",
        "STARTUP(SYSCTL, STARTUP_RANK_MIDDLE, sysctl_load_devicetree_entries)",
    ):
        if needle not in patch_text:
            raise AssertionError(f"XNU boot metadata patch missing {needle!r}")
    if "PE_parse_boot_argn" in patch_text:
        raise AssertionError("boot metadata patch must not add a boot-arg")
    for needle in (
        "raphael_kernel_mount_root",
        'panic("raphael: failed to mount HFS+ root',
        "raphael_xnu_root_mount_rw",
        "bsd_init.c",
    ):
        if needle not in rw_patch_text:
            raise AssertionError(f"root RW mount patch missing {needle!r}")
    # Pinned bsdinit_task() -> load_init_program() -> /sbin/launchd anchors.
    pins = tomllib.loads(PINS_XNU.read_text(encoding="utf-8"))
    boot_info = pins["boot_info"]
    for key in (
        "chosen_loading_source",
        "startup_order_source",
        "sysctl_handler_source",
        "bsdinit_task_source",
        "init_program_source",
    ):
        if not isinstance(boot_info.get(key), str) or not boot_info[key].strip():
            raise AssertionError(f"pins/xnu.toml [boot_info].{key} missing")
    for expected in (
        "bsd/kern/kern_mib.c:696-736",
        "osfmk/kern/startup.c:691-708",
        "bsd/sys/sysctl.h:200-202,295",
        "bsd/kern/bsd_init.c:1074-1100",
        "bsd/kern/kern_exec.c:7170-7177,7210-7266",
    ):
        if expected not in json.dumps(boot_info):
            raise AssertionError(f"missing pinned boot_info anchor {expected}")
    series = [
        line.strip()
        for line in SERIES.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    expected_rel = BOOT_INFO_PATCH.relative_to(PATCH_DIR).as_posix()
    if expected_rel not in series:
        raise AssertionError(f"series missing {expected_rel}")
    license_path = BOOT_INFO_PATCH.with_name(BOOT_INFO_PATCH.name + ".license")
    if "SPDX-License-Identifier: APSL-2.0" not in license_path.read_text(encoding="utf-8"):
        raise AssertionError("boot metadata patch license missing APSL-2.0")


def check_overlay_contract(overlay: dict, plist_bytes: bytes) -> None:
    entries = overlay.get("entry")
    if not isinstance(entries, list):
        raise AssertionError("overlay missing [[entry]]")
    by_id = {entry.get("id"): entry for entry in entries if isinstance(entry, dict)}
    script = by_id.get("earlyfix-script")
    launchd = by_id.get("earlyfix-launchd")
    cache = by_id.get("launchd-cache-edits")
    if not script or script.get("kind") != "file-replace" or script.get("target") != (
        "/usr/local/libexec/raphael-earlyfix"
    ) or script.get("source") != "runtime/src/earlyfix.sh":
        raise AssertionError("overlay earlyfix-script contract broken")
    if not launchd or launchd.get("kind") != "file-replace" or launchd.get("target") != (
        "/System/Library/LaunchDaemons/org.raphael.earlyfix.plist"
    ) or launchd.get("source") != "runtime/src/org.raphael.earlyfix.plist":
        raise AssertionError("overlay earlyfix-launchd contract broken")
    if not cache or cache.get("kind") != "plist-edit" or cache.get("target") != (
        "/System/Library/xpc/launchd.plist"
    ):
        raise AssertionError("overlay launchd cache edit missing")
    job = None
    for item in cache.get("set", []):
        path = item.get("path")
        if path == [
            "LaunchDaemons",
            "/System/Library/LaunchDaemons/org.raphael.earlyfix.plist",
        ]:
            job = item.get("value")
            break
    if not isinstance(job, dict):
        raise AssertionError("overlay launchd cache does not register earlyfix job")
    parsed = plistlib.loads(plist_bytes)
    if parsed.get("Label") != "org.raphael.earlyfix":
        raise AssertionError("earlyfix plist Label mismatch")
    if parsed.get("ProgramArguments") != ["/bin/sh", "/usr/local/libexec/raphael-earlyfix"]:
        raise AssertionError("earlyfix plist ProgramArguments mismatch")
    if parsed.get("RunAtLoad") is not True or parsed.get("KeepAlive") is not False:
        raise AssertionError("earlyfix must be RunAtLoad one-shot (KeepAlive false)")
    if parsed.get("UserName") != "root":
        raise AssertionError("earlyfix must run as root")
    for key in ("Label", "ProgramArguments", "RunAtLoad", "KeepAlive", "UserName"):
        if job.get(key) != parsed.get(key):
            raise AssertionError(f"launchd cache job mismatch for {key}")
    if not str(script.get("source", "")).endswith("earlyfix.sh"):
        raise AssertionError("unexpected earlyfix source")


def parse_marker(text: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for raw in text.splitlines():
        if "=" not in raw:
            continue
        key, _, value = raw.partition("=")
        if key in fields:
            raise AssertionError(f"duplicate marker field {key}")
        fields[key] = value
    return fields


def check_healthy_marker(text: str, version: str, kernel_sha: str) -> dict[str, str]:
    fields = parse_marker(text)
    if fields.get("status") != "ok":
        raise AssertionError(f"marker status is {fields.get('status')!r}")
    if fields.get("bootinfo") != "ok":
        raise AssertionError(f"marker bootinfo is {fields.get('bootinfo')!r}")
    if fields.get("boot_version") != version or not VALID_VERSION_RE.fullmatch(version):
        raise AssertionError("marker boot_version mismatch")
    if fields.get("kernel_sha") != kernel_sha or not VALID_SHA_RE.fullmatch(kernel_sha):
        raise AssertionError("marker kernel_sha mismatch")
    if fields.get("rowalign") != "ok":
        raise AssertionError("marker rowalign is not ok")
    if not TIME_RE.fullmatch(fields.get("time", "")):
        raise AssertionError("marker time is not ISO-8601 UTC")
    if not re.fullmatch(r"\d+", fields.get("epoch", "")):
        raise AssertionError("marker epoch is not numeric")
    if not fields.get("kernel"):
        raise AssertionError("marker kernel release missing")
    if fields.get("failed") != "0":
        raise AssertionError("marker reports failures")
    return fields


def check_degraded_marker(text: str) -> dict[str, str]:
    fields = parse_marker(text)
    if fields.get("status") != "degraded":
        raise AssertionError(f"marker status is {fields.get('status')!r}")
    if fields.get("bootinfo") != "error":
        raise AssertionError(f"marker bootinfo is {fields.get('bootinfo')!r}")
    if fields.get("boot_version") != "unknown" or fields.get("kernel_sha") != "unknown":
        raise AssertionError("degraded marker must keep unknown metadata defaults")
    return fields


def _fake_firstboot_hooks():
    def chown(_path, _uid, _gid):
        return None

    def mknod(path, _mode, _device):
        Path(path).touch()

    return chown, mknod


def prepare_root_with_firstboot(root: Path, *, launchd_mode: int = 0o755) -> None:
    root.mkdir(parents=True)
    (root / "sbin").mkdir(mode=0o755)
    launchd = root / "sbin" / "launchd"
    launchd.write_bytes(b"#!/bin/sh\n")
    launchd.chmod(launchd_mode)
    chown, mknod = _fake_firstboot_hooks()
    summary = firstboot.apply_firstboot(
        root, mknod=mknod, chown=chown, chmod=os.chmod
    )
    if not summary.get("ok"):
        raise AssertionError("firstboot fixture did not report ok")


def prepare_minimal_rootfs(root: Path) -> None:
    root.mkdir(parents=True)
    (root / "sbin").mkdir(mode=0o755)
    launchd = root / "sbin" / "launchd"
    launchd.write_bytes(b"#!/bin/sh\n")
    launchd.chmod(0o755)


def install_overlay_fixture(root: Path, overlay: dict) -> None:
    for entry in overlay["entry"]:
        if entry.get("id") == "earlyfix-script":
            target = root / entry["target"].lstrip("/")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / entry["source"], target)
            target.chmod(0o755)
        elif entry.get("id") == "earlyfix-launchd":
            target = root / entry["target"].lstrip("/")
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / entry["source"], target)
            target.chmod(0o644)


def make_fake_bin(root: Path) -> tuple[Path, Path]:
    bindir = root / "fakebin"
    bindir.mkdir()
    sysctl_log = root / "sysctl.log"
    mv_log = root / "mv.log"
    real_mv = shutil.which("mv")
    assert real_mv is not None
    py = sys.executable
    scripts = {
        "sysctl": (
            f"#!{py}\n"
            "import os, sys\n"
            "args = sys.argv[1:]\n"
            "open(os.environ['FAKE_SYSCTL_LOG'], 'a').write(' '.join(args) + '\\n')\n"
            "if args[:1] == ['-n']:\n"
            "    if os.environ.get('FAKE_BOOTINFO_FAIL') == '1':\n"
            "        raise SystemExit(1)\n"
            "    if args[1:] == ['kern.raphael_boot_version']:\n"
            "        print(os.environ.get('FAKE_BOOT_VERSION', '0.1.0'))\n"
            "        raise SystemExit(0)\n"
            "    if args[1:] == ['kern.raphael_kernel_sha256']:\n"
            "        print(os.environ.get('FAKE_KERNEL_SHA', '0' * 64))\n"
            "        raise SystemExit(0)\n"
            "    raise SystemExit(1)\n"
            "if args[:1] == ['-w']:\n"
            "    rc = int(os.environ.get('FAKE_SYSCTL_RC', '0'))\n"
            "    print('kern.sweet_surf_rowalign: 0 -> 2')\n"
            "    raise SystemExit(rc)\n"
            "raise SystemExit(2)\n"
        ),
        "find": (
            f"#!{py}\n"
            "import os, sys\n"
            "if os.environ.get('FAKE_FIND_FAIL') == '1':\n"
            "    raise SystemExit(1)\n"
            "raise SystemExit(0)\n"
        ),
        "chown": f"#!{py}\nraise SystemExit(0)\n",
        "mv": (
            f"#!{py}\n"
            "import os, sys\n"
            "open(os.environ['FAKE_MV_LOG'], 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
            "if os.environ.get('FAKE_MV_FAIL') == '1':\n"
            "    raise SystemExit(1)\n"
            f"os.execv({real_mv!r}, ['mv'] + sys.argv[1:])\n"
        ),
    }
    for name, text in scripts.items():
        path = bindir / name
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)
    return bindir, sysctl_log


def run_earlyfix(
    root: Path, bindir: Path, sysctl_log: Path, **extra: str
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env.update(
        {
            "PATH": f"{bindir}:/usr/bin:/bin",
            "RAPHAEL_EARLYFIX_ROOT": str(root),
            "FAKE_SYSCTL_LOG": str(sysctl_log),
            "FAKE_MV_LOG": str(root / "mv.log"),
        }
    )
    env.update(extra)
    return subprocess.run(
        ["/bin/sh", str(root / "usr/local/libexec/raphael-earlyfix")],
        capture_output=True,
        text=True,
        env=env,
    )


def simulate_boot(root: Path, overlay: dict, *, version: str, kernel_sha: str):
    """Minimal host model of XNU root mount -> launchd/firstboot -> earlyfix."""
    try:
        chown, mknod = _fake_firstboot_hooks()
        firstboot.apply_firstboot(root, mknod=mknod, chown=chown, chmod=os.chmod)
        firstboot.verify_boot_prerequisites(root)
        install_overlay_fixture(root, overlay)
        bindir, sysctl_log = make_fake_bin(root)
        cp = run_earlyfix(
            root,
            bindir,
            sysctl_log,
            FAKE_BOOT_VERSION=version,
            FAKE_KERNEL_SHA=kernel_sha,
        )
        if cp.returncode != 0:
            raise AssertionError(f"earlyfix failed rc={cp.returncode}: {cp.stderr}")
        marker = (root / MARKER_REL).read_text(encoding="utf-8")
        check_healthy_marker(marker, version, kernel_sha)
        return cp, marker
    except AssertionError:
        raise
    except Exception as exc:  # noqa: BLE001 - boot failure must be visible
        raise AssertionError(f"boot path failed: {exc}") from exc


class UserlandBootPathTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="userland-boot-")
        self.addCleanup(self._tmp.cleanup)
        self.base = Path(self._tmp.name)
        self.overlay = tomllib.loads(OVERLAY.read_text(encoding="utf-8"))
        self.plist_bytes = LAUNCHD_PLIST.read_bytes()

    def test_boot_metadata_injection_and_xnu_hooks(self) -> None:
        raw_adt = synthetic_adt()
        injected = integrate.inject_boot_metadata(raw_adt, BOOT_VERSION, KERNEL_SHA)
        again = integrate.inject_boot_metadata(raw_adt, BOOT_VERSION, KERNEL_SHA)
        self.assertEqual(injected, again)
        self.assertNotEqual(injected, raw_adt)
        props = chosen_metadata(injected)
        self.assertEqual(props["raphael-boot-version"], BOOT_VERSION.encode())
        self.assertEqual(props["raphael-kernel-sha256"], KERNEL_SHA.encode())
        # Original input bytes remain untouched and injection is deterministic.
        raw_root = adtlib.parse_adt(raw_adt)
        _raw_product, raw_chosen = adtlib.validate_required_structure(raw_root)
        self.assertIsNone(raw_chosen.get("raphael-kernel-sha256"))

        check_xnu_boot_hooks(
            BOOT_INFO_PATCH.read_text(encoding="utf-8"),
            RW_ROOT_PATCH.read_text(encoding="utf-8"),
        )
        core = tomllib.loads(CORE_MANIFEST.read_text(encoding="utf-8"))
        self.assertIn("tests/test_userland_boot.py", core["host_tests"])
        self.assertIn("T-M2-14", core["next_action"])
        self.assertTrue(any("T-M2-14" in limit for limit in core["limits"]))

        # Invalid metadata inputs fail closed without producing ADT bytes.
        with self.assertRaises(Exception):
            integrate.inject_boot_metadata(raw_adt, "../bad", KERNEL_SHA)
        with self.assertRaises(Exception):
            integrate.inject_boot_metadata(raw_adt, BOOT_VERSION, "NOTHEX")
        with self.assertRaises(Exception):
            integrate.inject_boot_metadata(raw_adt, BOOT_VERSION, "a" * 63)
        with self.assertRaises(Exception):
            integrate.inject_boot_metadata(synthetic_adt(with_chosen=False), BOOT_VERSION, KERNEL_SHA)
        check_overlay_contract(self.overlay, self.plist_bytes)

    def test_startup_order_health_marker_and_idempotent_reboot(self) -> None:
        root = self.base / "root1"
        prepare_minimal_rootfs(root)
        cp, marker = simulate_boot(
            root, self.overlay, version=BOOT_VERSION, kernel_sha=KERNEL_SHA
        )
        self.assertEqual(cp.returncode, 0)
        fields = check_healthy_marker(marker, BOOT_VERSION, KERNEL_SHA)
        self.assertEqual(fields["repaired"], "0")
        self.assertEqual(fields["failed"], "0")
        log_path = root / LOG_REL
        self.assertLess(log_path.stat().st_size, 4096)
        log_text = log_path.read_text(encoding="utf-8")
        self.assertIn("bootinfo=ok", log_text)
        self.assertIn(f"boot_version={BOOT_VERSION}", log_text)
        self.assertIn(f"kernel_sha={KERNEL_SHA}", log_text)
        sysctl_log = (root / "sysctl.log").read_text(encoding="utf-8").splitlines()
        self.assertIn("-n kern.raphael_boot_version", sysctl_log)
        self.assertIn("-n kern.raphael_kernel_sha256", sysctl_log)
        self.assertIn("-w kern.sweet_surf_rowalign=2", sysctl_log)

        # Repeated boot is idempotent: marker is rewritten, not appended; log
        # stays bounded and only one status line is emitted per run.
        marker_first = (root / MARKER_REL).read_text(encoding="utf-8")
        cp2 = run_earlyfix(
            root,
            root / "fakebin",
            root / "sysctl.log",
            FAKE_BOOT_VERSION=BOOT_VERSION,
            FAKE_KERNEL_SHA=KERNEL_SHA,
        )
        self.assertEqual(cp2.returncode, 0)
        marker_second = (root / MARKER_REL).read_text(encoding="utf-8")
        check_healthy_marker(marker_second, BOOT_VERSION, KERNEL_SHA)
        self.assertEqual(len(marker_first.splitlines()), len(marker_second.splitlines()))
        self.assertEqual(marker_second.count("status=ok"), 1)
        log_lines = log_path.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(log_lines), 2)
        self.assertEqual(log_path.read_text(encoding="utf-8").count("status=ok"), 1)
        self.assertFalse((root / f"{MARKER_REL}.tmp").exists())

    def test_failure_order_and_rollback_not_swallowed(self) -> None:
        # Missing root / mount failure fails before firstboot writes anything.
        missing = self.base / "missing-root"
        with self.assertRaises(AssertionError):
            simulate_boot(missing, self.overlay, version=BOOT_VERSION, kernel_sha=KERNEL_SHA)
        not_dir = self.base / "not-a-dir"
        not_dir.write_text("x", encoding="utf-8")
        with self.assertRaises(AssertionError):
            simulate_boot(not_dir, self.overlay, version=BOOT_VERSION, kernel_sha=KERNEL_SHA)

        # Missing / non-executable / escaping /sbin/launchd fails before the
        # earlyfix job can write a marker.
        for mode in (None, 0o644):
            root = self.base / f"root-launchd-{mode}"
            root.mkdir(parents=True)
            (root / "sbin").mkdir(mode=0o755)
            launchd = root / "sbin" / "launchd"
            if mode is None:
                launchd.symlink_to("../../../etc/passwd")
            else:
                launchd.write_bytes(b"#!/bin/sh\n")
                launchd.chmod(mode)
            with self.assertRaises(AssertionError):
                simulate_boot(root, self.overlay, version=BOOT_VERSION, kernel_sha=KERNEL_SHA)
            self.assertFalse((root / MARKER_REL).exists())

        # Stale marker from a previous boot must not disguise a failed boot.
        root_stale = self.base / "root-stale"
        prepare_root_with_firstboot(root_stale)
        (root_stale / "private/var/tmp").mkdir(parents=True, exist_ok=True)
        (root_stale / "private/var/tmp").chmod(0o1777)
        stale = "status=ok\nbootinfo=ok\nboot_version=old\n"
        (root_stale / MARKER_REL).write_text(stale, encoding="utf-8")
        (root_stale / "sbin" / "launchd").unlink()
        with self.assertRaises(AssertionError):
            simulate_boot(root_stale, self.overlay, version=BOOT_VERSION, kernel_sha=KERNEL_SHA)
        self.assertEqual((root_stale / MARKER_REL).read_text(encoding="utf-8"), stale)

        # Healthy root: metadata sysctl failure is degraded + non-zero, and the
        # boot path propagates it instead of treating the marker as healthy.
        root_meta = self.base / "root-meta"
        prepare_root_with_firstboot(root_meta)
        install_overlay_fixture(root_meta, self.overlay)
        bindir, sysctl_log = make_fake_bin(root_meta)
        cp_meta = run_earlyfix(
            root_meta, bindir, sysctl_log, FAKE_BOOTINFO_FAIL="1"
        )
        self.assertEqual(cp_meta.returncode, 1)
        check_degraded_marker((root_meta / MARKER_REL).read_text(encoding="utf-8"))
        self.assertIn(
            "warning: boot metadata unavailable or invalid",
            (root_meta / LOG_REL).read_text(encoding="utf-8"),
        )
        with self.assertRaises(AssertionError):
            # simulate_boot uses fresh metadata values and requires healthy marker.
            check_healthy_marker(
                (root_meta / MARKER_REL).read_text(encoding="utf-8"),
                BOOT_VERSION,
                KERNEL_SHA,
            )

        # Marker atomic replace failure is visible (non-zero), preserves the
        # previous marker, and contains no partial tmp file.
        good_meta = (root_meta / MARKER_REL).read_text(encoding="utf-8")
        cp_mv = run_earlyfix(
            root_meta,
            bindir,
            sysctl_log,
            FAKE_BOOT_VERSION=BOOT_VERSION,
            FAKE_KERNEL_SHA=KERNEL_SHA,
            FAKE_MV_FAIL="1",
        )
        self.assertEqual(cp_mv.returncode, 1)
        self.assertEqual((root_meta / MARKER_REL).read_text(encoding="utf-8"), good_meta)
        self.assertIn(
            "failed to write health marker",
            (root_meta / LOG_REL).read_text(encoding="utf-8"),
        )
        self.assertFalse((root_meta / f"{MARKER_REL}.tmp").exists())

        # Wrong marker tmp mode also fails firstboot prerequisites cleanly.
        root_mode = self.base / "root-mode"
        prepare_root_with_firstboot(root_mode)
        (root_mode / "private/var/tmp").chmod(0o1775)
        with self.assertRaises(firstboot.FirstbootError):
            firstboot.verify_boot_prerequisites(root_mode)

    def test_mutations_are_caught(self) -> None:
        # 1. earlyfix writes a wrong boot_version field -> healthy check fails.
        root = self.base / "root-mut-script"
        prepare_root_with_firstboot(root)
        install_overlay_fixture(root, self.overlay)
        mutated_script = self.base / "earlyfix-bad-version.sh"
        text = EARLYFIX.read_text(encoding="utf-8")
        old = "printf 'boot_version=%s\\n' \"$BOOT_VERSION\""
        self.assertEqual(text.count(old), 1)
        mutated_script.write_text(
            text.replace(old, "printf 'boot_version=%s\\n' \"0.0.0\""),
            encoding="utf-8",
        )
        target = root / "usr/local/libexec/raphael-earlyfix"
        target.write_text(mutated_script.read_text(encoding="utf-8"), encoding="utf-8")
        target.chmod(0o755)
        bindir, sysctl_log = make_fake_bin(root)
        cp = run_earlyfix(
            root,
            bindir,
            sysctl_log,
            FAKE_BOOT_VERSION=BOOT_VERSION,
            FAKE_KERNEL_SHA=KERNEL_SHA,
        )
        self.assertEqual(cp.returncode, 0)
        with self.assertRaises(AssertionError):
            check_healthy_marker(
                (root / MARKER_REL).read_text(encoding="utf-8"),
                BOOT_VERSION,
                KERNEL_SHA,
            )

        # 2. earlyfix swallowing metadata failure -> degraded check fails.
        root2 = self.base / "root-mut-swallow"
        prepare_root_with_firstboot(root2)
        install_overlay_fixture(root2, self.overlay)
        swallow = text.replace(
            'if [ "$metadata_ok" -eq 1 ]; then', "if true; then", 1
        )
        self.assertNotEqual(swallow, text)
        (root2 / "usr/local/libexec/raphael-earlyfix").write_text(
            swallow, encoding="utf-8"
        )
        bindir2, sysctl_log2 = make_fake_bin(root2)
        cp2 = run_earlyfix(root2, bindir2, sysctl_log2, FAKE_BOOTINFO_FAIL="1")
        self.assertEqual(cp2.returncode, 0)
        with self.assertRaises(AssertionError):
            check_degraded_marker((root2 / MARKER_REL).read_text(encoding="utf-8"))

        # 3. firstboot mutation that accepts a non-executable launchd entry.
        mutated_firstboot = self.base / "firstboot_mut.py"
        firstboot_text = FIRSTBOOT.read_text(encoding="utf-8")
        old_check = "if (final_stat.st_mode & 0o111) == 0:"
        self.assertEqual(firstboot_text.count(old_check), 1)
        mutated_firstboot.write_text(
            firstboot_text.replace(old_check, "if False:"), encoding="utf-8"
        )
        mutated_fb = _load("raphael_userland_boot_firstboot_mut", mutated_firstboot)
        root_fb = self.base / "root-mut-firstboot"
        prepare_root_with_firstboot(root_fb, launchd_mode=0o644)
        with self.assertRaises(firstboot.FirstbootError):
            firstboot.verify_boot_prerequisites(root_fb)
        # Mutation no longer rejects; the test above would fail on it.
        mutated_fb.verify_boot_prerequisites(root_fb)

        # 4. metadata injection mutation dropping /chosen properties.
        injected = integrate.inject_boot_metadata(synthetic_adt(), BOOT_VERSION, KERNEL_SHA)
        mutated_adt = synthetic_adt()
        with self.assertRaises(AssertionError):
            chosen_metadata(mutated_adt)
        self.assertNotEqual(injected, mutated_adt)

        # 5. XNU patch mutation removing the kernel sha property read.
        patch_text = BOOT_INFO_PATCH.read_text(encoding="utf-8")
        rw_text = RW_ROOT_PATCH.read_text(encoding="utf-8")
        check_xnu_boot_hooks(patch_text, rw_text)
        mutated_patch = patch_text.replace(
            'SecureDTGetProperty(chosen, "raphael-kernel-sha256"',
            'SecureDTGetProperty(chosen, "raphael-unused"',
            1,
        )
        self.assertNotEqual(mutated_patch, patch_text)
        with self.assertRaises(AssertionError):
            check_xnu_boot_hooks(mutated_patch, rw_text)

        # 6. overlay contract mutation removing the earlyfix LaunchDaemon.
        bad_overlay = copy.deepcopy(self.overlay)
        bad_overlay["entry"] = [
            entry for entry in bad_overlay["entry"] if entry.get("id") != "earlyfix-launchd"
        ]
        with self.assertRaises(AssertionError):
            check_overlay_contract(bad_overlay, self.plist_bytes)
        # Plist mutation KeepAlive true (must stay one-shot).
        bad_plist = plistlib.loads(self.plist_bytes)
        bad_plist["KeepAlive"] = True
        with self.assertRaises(AssertionError):
            check_overlay_contract(
                self.overlay,
                plistlib.dumps(bad_plist, fmt=plistlib.FMT_XML),
            )


if __name__ == "__main__":
    unittest.main()
