"""Host tests for T-M2-12 Safari/WebContent clean-room fixes.

These tests catch:
  - missing/broken Safari wrapper/NoJIT/injection sources, SPDX headers,
    Apple SDK headers, prebuilt binaries, private paths or unsafe shell use;
  - wrong or missing target manifest entries/entitlements/sign identifiers;
  - wrapper container-resolution regressions (identifier matching, hidden /
    invalid directories, deterministic choice, bounds);
  - a NoJIT constructor that fails to set JSC_useJIT=0 and
    JavaScriptCoreUseJIT=0 (including overwriting pre-existing values);
  - Mach-O LC_LOAD_DYLIB injection failures: duplicate injection, missing or
    invalid dylib path, ldid failure/no-op/bad signature/wrong identifier/
    missing entitlements/bad adhoc flags, truncated or out-of-bounds Mach-O,
    insufficient or non-zero header slack, and non-atomic failure output;
  - build framework regressions around optional sign_identifier/ldid -I and
    manifest verification;
  - workflow regressions that drop the userland-safari artifact, host tests,
    verification or determinism checks.
"""
from __future__ import annotations

import ctypes
import hashlib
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
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FRAMEWORK_REL = "userland/build_framework.py"
WORKFLOW_REL = ".github/workflows/userland.yml"
SAFARI_DIR = ROOT / "userland" / "safari"

SAFARI_TARGETS = {
    "mobilesafari-wrapper": {
        "kind": "executable",
        "output": "bin/MobileSafari.wrapper",
        "entitlements": "userland/safari/entitlements/mobilesafari-wrapper.plist",
        "sign_identifier": "com.apple.mobilesafari",
        "sources": [
            "userland/safari/wrapper/src/safari_container_core.c",
            "userland/safari/wrapper/src/safari_wrapper_main.c",
        ],
        "include_dirs": ["userland/safari/wrapper/include"],
    },
    "sweet-nojit": {
        "kind": "dylib",
        "output": "lib/libSweetNoJIT.dylib",
        "entitlements": None,
        "sign_identifier": None,
        "install_name": "/usr/lib/libSweetNoJIT.dylib",
        "sources": ["userland/safari/nojit/src/sweet_nojit.c"],
        "include_dirs": [],
    },
    "sweetinject": {
        "kind": "executable",
        "output": "bin/sweetinject",
        "entitlements": "userland/safari/entitlements/sweetinject.plist",
        "sign_identifier": None,
        "sources": [
            "userland/safari/inject/src/macho_inject_core.c",
            "userland/safari/inject/src/sweetinject_main.c",
        ],
        "include_dirs": ["userland/safari/inject/include"],
    },
}

WRAPPER_ENTITLEMENTS_KEYS = {
    "com.apple.private.security.no-sandbox",
    "platform-application",
}

PRIVATE_PATTERNS = (
    ("private input path", re.compile(r"(?:^|/)inputs/")),
    ("private lock file", re.compile(r"(?:device|firmware)\.lock\.toml")),
    ("home path", re.compile(r"(?:/home/|/Users/|~[/\\]\.ssh)")),
    ("real MAC", re.compile(r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:])")),
    ("private key block", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
)

FORBIDDEN_SDK_INCLUDE = re.compile(
    r'#\s*include\s*[<"](?:CoreFoundation|Foundation|FrontBoardServices|SpringBoardServices|IOKit|IOSurface|objc|mach)/'
)

FAKE_LDID_TEMPLATE = r'''#!/usr/bin/env python3
import json
import os
import struct
import sys

LOG = __LOG__
args = sys.argv[1:]
with open(LOG, "a", encoding="utf-8") as log:
    log.write(json.dumps(args) + "\n")
mode = os.environ.get("SWEETINJECT_LDID_MODE", "ok")
if "-Cadhoc" not in args:
    print("fake ldid: missing -Cadhoc", file=sys.stderr)
    sys.exit(3)
identifier = None
entitlements = None
rest = []
for arg in args:
    if arg == "-Cadhoc":
        continue
    if arg.startswith("-I") and len(arg) > 2 and identifier is None:
        identifier = arg[2:]
        continue
    if arg.startswith("-S") and len(arg) > 2 and entitlements is None:
        entitlements = arg[2:]
        continue
    if arg == "-S" and entitlements is None:
        entitlements = ""
        continue
    rest.append(arg)
if len(rest) != 1:
    print("fake ldid: invalid arguments", file=sys.stderr)
    sys.exit(4)
path = rest[0]
if mode == "fail":
    sys.exit(7)
if mode == "noop":
    sys.exit(0)
if mode == "badsig":
    with open(path, "ab") as handle:
        handle.write(b"\0" * 32)
    sys.exit(0)
if identifier is None or not entitlements:
    print("fake ldid: missing identifier/entitlements", file=sys.stderr)
    sys.exit(5)
ent_bytes = open(entitlements, "rb").read()
data = bytearray(open(path, "rb").read())
magic, cpu, sub, filetype, ncmds, sizeofcmds, flags, reserved = struct.unpack_from(
    "<IIIIIIII", data, 0
)
if magic != 0xFEEDFACF:
    print("fake ldid: bad Mach-O magic", file=sys.stderr)
    sys.exit(8)
off = 32
sig_off = None
for _ in range(ncmds):
    cmd, size = struct.unpack_from("<II", data, off)
    if cmd == 0x1D:
        sig_off = off
    off += size
if sig_off is None:
    cmds_end = 32 + sizeofcmds
    if cmds_end + 16 > len(data) or any(data[cmds_end:cmds_end + 16]):
        print("fake ldid: no header slack for LC_CODE_SIGNATURE", file=sys.stderr)
        sys.exit(9)
    sig_off = cmds_end
    ncmds += 1
    sizeofcmds += 16
    struct.pack_into(
        "<IIIIIIII", data, 0, magic, cpu, sub, filetype, ncmds, sizeofcmds, flags, reserved
    )
    struct.pack_into("<II", data, sig_off, 0x1D, 16)
cd_flags = 0 if mode == "badflags" else 2
out_identifier = "com.apple.wrong" if mode == "wrongident" else identifier
id_bytes = out_identifier.encode("ascii") + b"\0"
cd_blob = struct.pack(
    ">9I4BI", 0xFADE0C02, 44 + len(id_bytes), 0x20400, cd_flags, 0, 44, 0, 0, 0, 32, 2, 0, 0, 0
) + id_bytes
slots = [(0, cd_blob)]
if mode != "noent":
    ent_blob = struct.pack(">II", 0xFADE7171, 8 + len(ent_bytes)) + ent_bytes
    slots.append((5, ent_blob))
header_len = 12 + 8 * len(slots)
table = b""
blobs = b""
cursor = header_len
for slot_type, blob in slots:
    table += struct.pack(">II", slot_type, cursor)
    blobs += blob
    cursor += len(blob)
superblob = struct.pack(">III", 0xFADE0CC0, header_len + len(blobs), len(slots)) + table + blobs
dataoff = (len(data) + 15) & ~15
if dataoff > len(data):
    data.extend(b"\0" * (dataoff - len(data)))
data.extend(superblob)
struct.pack_into("<II", data, sig_off + 8, dataoff, len(superblob))
open(path, "wb").write(data)
'''


def _load_framework(root: Path = ROOT):
    spec = importlib.util.spec_from_file_location(
        f"raphael_userland_safari_fw_{abs(hash(str(root)))}", root / FRAMEWORK_REL
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _find_cc() -> str:
    candidates = [os.environ.get("CC"), "cc", "clang", "gcc"]
    for candidate in candidates:
        if candidate and shutil.which(candidate):
            return candidate
    raise AssertionError("no host C compiler found")


def _run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, **kwargs)


def _align8(value: int) -> int:
    return (value + 7) & ~7


def _dylib_cmd(path: str) -> bytes:
    raw = path.encode("ascii") + b"\0"
    size = 24 + _align8(len(raw))
    command = struct.pack("<IIIIII", 0x0C, size, 24, 0, 0, 0) + raw
    return command + b"\0" * (size - len(command))


def _segment_cmd(section_offset: int, section_size: int) -> bytes:
    cmd = bytearray(152)
    struct.pack_into("<II", cmd, 0, 0x19, 152)
    cmd[8:14] = b"__TEXT"
    struct.pack_into("<QQQQ", cmd, 24, 0, section_offset + section_size, 0, section_offset + section_size)
    struct.pack_into("<IIII", cmd, 56, 7, 5, 1, 0)
    sec = 72
    cmd[sec:sec + 6] = b"__text"
    cmd[sec + 16:sec + 22] = b"__TEXT"
    struct.pack_into("<QQ", cmd, sec + 32, 0x100000000, section_size)
    struct.pack_into("<IIIIIII", cmd, sec + 48, section_offset, 4, 0, 0, 0x80000400, 0, 0)
    struct.pack_into("<I", cmd, sec + 76, 0)
    return bytes(cmd)


def make_macho(
    *,
    slack_size: int = 1024,
    extra_dylibs: tuple[str, ...] = (),
    slack_fill: bytes = b"\0",
    section_size: int = 16,
    extra_commands: bytes = b"",
    magic: int = 0xFEEDFACF,
    cputype: int = 0x0100000C,
    filetype: int = 2,
    bad_sig_cmd: bool = False,
) -> bytes:
    other = b"".join(_dylib_cmd(path) for path in extra_dylibs)
    if bad_sig_cmd:
        other += struct.pack("<IIII", 0x1D, 16, 0xFFFF, 32)
    other += extra_commands
    cmds_len = 152 + len(other)
    section_offset = 32 + cmds_len + slack_size
    commands = _segment_cmd(section_offset, section_size) + other
    ncmds = 1 + (sum(1 for _ in extra_dylibs)) + (1 if bad_sig_cmd else 0)
    # Extra raw commands are counted only when callers pass a valid load command.
    if extra_commands:
        pos = 0
        while pos + 8 <= len(extra_commands):
            cmdsize = struct.unpack_from("<I", extra_commands, pos + 4)[0]
            if cmdsize < 8:
                break
            ncmds += 1
            pos += cmdsize
    header = struct.pack(
        "<IIIIIIII", magic, cputype, 2, filetype, ncmds, len(commands), 0, 0
    )
    assert len(commands) == cmds_len
    return (
        header
        + commands
        + slack_fill * slack_size
        + b"\x5a" * section_size
    )


def parse_macho_commands(data: bytes) -> list[tuple[int, int, int]]:
    magic, cputype, cpusub, filetype, ncmds, sizeofcmds, flags, reserved = struct.unpack_from(
        "<IIIIIIII", data, 0
    )
    assert magic == 0xFEEDFACF
    cmds = []
    off = 32
    for _ in range(ncmds):
        cmd, size = struct.unpack_from("<II", data, off)
        cmds.append((cmd, off, size))
        off += size
    assert off == 32 + sizeofcmds
    return cmds


def extract_load_dylibs(data: bytes) -> list[str]:
    result = []
    for cmd, off, size in parse_macho_commands(data):
        if cmd != 0x0C:
            continue
        name_off = struct.unpack_from("<I", data, off + 8)[0]
        name = data[off + name_off:off + size].split(b"\0", 1)[0].decode("ascii")
        result.append(name)
    return result


class SafariHostTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.cc = _find_cc()
        cls.tmp = tempfile.TemporaryDirectory()
        cls.host_dir = Path(cls.tmp.name)
        cls.wrapper_core_so = cls.host_dir / "libsafari_core.so"
        cls.nojit_so = cls.host_dir / "libsweet_nojit.so"
        cls.sweetinject = cls.host_dir / "sweetinject"
        cls._compile(
            [
                "-shared",
                "-fPIC",
                f"-I{ROOT / 'userland/safari/wrapper/include'}",
                str(ROOT / "userland/safari/wrapper/src/safari_container_core.c"),
                "-o",
                str(cls.wrapper_core_so),
            ]
        )
        cls._compile(
            [
                "-shared",
                "-fPIC",
                str(ROOT / "userland/safari/nojit/src/sweet_nojit.c"),
                "-o",
                str(cls.nojit_so),
            ]
        )
        cls._compile(
            [
                f"-I{ROOT / 'userland/safari/inject/include'}",
                str(ROOT / "userland/safari/inject/src/macho_inject_core.c"),
                str(ROOT / "userland/safari/inject/src/sweetinject_main.c"),
                "-o",
                str(cls.sweetinject),
            ]
        )
        # Syntax/warning check of the wrapper device glue on the host compiler.
        cls._compile(
            [
                "-c",
                f"-I{ROOT / 'userland/safari/wrapper/include'}",
                str(ROOT / "userland/safari/wrapper/src/safari_wrapper_main.c"),
                "-o",
                str(cls.host_dir / "safari_wrapper_main.o"),
            ]
        )

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    @classmethod
    def _compile(cls, args: list[str]) -> subprocess.CompletedProcess:
        cmd = [cls.cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-O2", *args]
        cp = _run(cmd)
        if cp.returncode != 0:
            raise AssertionError(f"compile failed: {' '.join(cmd)}\n{cp.stdout}\n{cp.stderr}")
        return cp

    def _write_fake_ldid(self, directory: Path) -> tuple[Path, Path]:
        log = directory / "ldid-calls.jsonl"
        path = directory / "fake-ldid"
        path.write_text(FAKE_LDID_TEMPLATE.replace("__LOG__", repr(str(log))), encoding="utf-8")
        path.chmod(0o755)
        return path, log

    def _write_entitlements(self, directory: Path, name: str = "ents.plist") -> Path:
        path = directory / name
        path.write_bytes(
            plistlib.dumps({"com.apple.private.raphael.test": True})
        )
        return path

    def _run_inject(
        self,
        directory: Path,
        input_path: Path,
        output_path: Path,
        dylib: str = "/usr/lib/libSweetNoJIT.dylib",
        *,
        identifier: str = "com.apple.WebKit.WebContent",
        ldid: Path | None = None,
        entitlements: Path | None = None,
        mode: str = "ok",
    ) -> tuple[subprocess.CompletedProcess, Path, Path]:
        fake_ldid, log = self._write_fake_ldid(directory) if ldid is None else (ldid, directory / "ldid-calls.jsonl")
        if entitlements is None:
            entitlements = self._write_entitlements(directory)
        env = dict(os.environ)
        env["SWEETINJECT_LDID_MODE"] = mode
        cp = _run(
            [
                str(self.sweetinject),
                "inject",
                "--input",
                str(input_path),
                "--output",
                str(output_path),
                "--dylib",
                dylib,
                "--ldid",
                str(fake_ldid),
                "--identifier",
                identifier,
                "--entitlements",
                str(entitlements),
            ],
            env=env,
        )
        return cp, fake_ldid, log

    # -- static source / manifest / workflow contracts ----------------------

    def test_safari_sources_manifest_entitlements_and_docs(self) -> None:
        required = (
            SAFARI_DIR / "README.md",
            SAFARI_DIR / "wrapper/README.md",
            SAFARI_DIR / "nojit/README.md",
            SAFARI_DIR / "inject/README.md",
            SAFARI_DIR / "wrapper/include/safari_container_core.h",
            SAFARI_DIR / "wrapper/src/safari_container_core.c",
            SAFARI_DIR / "wrapper/src/safari_wrapper_main.c",
            SAFARI_DIR / "nojit/src/sweet_nojit.c",
            SAFARI_DIR / "inject/include/macho_inject_core.h",
            SAFARI_DIR / "inject/src/macho_inject_core.c",
            SAFARI_DIR / "inject/src/sweetinject_main.c",
            SAFARI_DIR / "entitlements/mobilesafari-wrapper.plist",
            SAFARI_DIR / "entitlements/sweetinject.plist",
            SAFARI_DIR / "tests/README.md",
            SAFARI_DIR / "tests/run_tests.sh",
        )
        for path in required:
            self.assertTrue(path.is_file(), msg=f"missing {path.relative_to(ROOT)}")
        allowed_suffixes = {".c", ".h", ".md", ".plist", ".sh"}
        for path in sorted(SAFARI_DIR.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(ROOT).as_posix()
            self.assertIn(path.suffix, allowed_suffixes, msg=f"unexpected file {rel}")
            text = path.read_text(encoding="utf-8")
            for label, pattern in PRIVATE_PATTERNS:
                self.assertIsNone(pattern.search(text), msg=f"{rel}: {label}")
            if path.suffix in {".c", ".h"}:
                self.assertTrue(
                    text.startswith("/* SPDX-License-Identifier: BSD-2-Clause-Patent */"),
                    msg=f"{rel}: missing SPDX header",
                )
                self.assertIsNone(FORBIDDEN_SDK_INCLUDE.search(text), msg=rel)
                code_only = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
                code_only = re.sub(r"//[^\n]*", "", code_only)
                self.assertIsNone(re.search(r"\b(?:system|popen)\s*\(", code_only), msg=rel)
            if path.suffix == ".sh":
                self.assertIn("SPDX-License-Identifier: BSD-2-Clause-Patent", text)
            if path.suffix == ".plist":
                self.assertIn("SPDX-License-Identifier: BSD-2-Clause-Patent", text)

        wrapper_main = (
            (SAFARI_DIR / "wrapper/src/safari_wrapper_main.c").read_text(encoding="utf-8")
            + "\n"
            + (SAFARI_DIR / "wrapper/include/safari_container_core.h").read_text(encoding="utf-8")
        )
        for marker in (
            "objc_getClass",
            "class_getInstanceMethod",
            "method_setImplementation",
            "objc_msgSend",
            "NSFileManager",
            "safari_mobileSafariContainerDirectoryURL",
            "safari_mobileSafariGroupContainerDirectoryURL",
            "containerURLForSecurityApplicationGroupIdentifier:",
            "MobileSafariUIMain",
            "MobileSafariUI",
            "com.apple.mobilesafari",
            "group.com.apple.safari",
        ):
            self.assertIn(marker, wrapper_main)
        wrapper_code = re.sub(r"/\*.*?\*/", "", wrapper_main, flags=re.S)
        self.assertNotIn("execve", wrapper_code)
        self.assertNotIn("posix_spawn", wrapper_code)

        nojit = (SAFARI_DIR / "nojit/src/sweet_nojit.c").read_text(encoding="utf-8")
        self.assertIn("__attribute__((constructor))", nojit)
        self.assertIn('setenv("JSC_useJIT", "0", 1)', nojit)
        self.assertIn('setenv("JavaScriptCoreUseJIT", "0", 1)', nojit)

        inject_main = (SAFARI_DIR / "inject/src/sweetinject_main.c").read_text(encoding="utf-8")
        self.assertIn('"-Cadhoc"', inject_main)
        self.assertIn('"-I%s"', inject_main)
        self.assertIn('"-S%s"', inject_main)
        self.assertIn("rename(", inject_main)
        self.assertNotIn("system(", inject_main)
        inject_core = (SAFARI_DIR / "inject/src/macho_inject_core.c").read_text(encoding="utf-8")
        self.assertIn("LC_LOAD_DYLIB", inject_core)
        self.assertIn("CS_ADHOC", inject_core)

        framework = _load_framework(ROOT)
        targets, errors = framework.load_manifest(ROOT, ROOT / "userland/targets.toml")
        self.assertEqual(errors, [])
        assert targets is not None
        by_name = {target["name"]: target for target in targets}
        for name, spec in SAFARI_TARGETS.items():
            self.assertIn(name, by_name)
            target = by_name[name]
            self.assertEqual(target["kind"], spec["kind"])
            self.assertEqual(target["output"], spec["output"])
            self.assertEqual(
                target["entitlements_rel"], spec["entitlements"]
            )
            self.assertEqual(target["sign_identifier"], spec["sign_identifier"])
            self.assertEqual(target["install_name"], spec.get("install_name"))
            self.assertEqual([rel for rel, _abs in target["sources"]], spec["sources"])
            self.assertEqual(target["include_dirs"], spec["include_dirs"])
        for name in ("fbsopen", "sbswake", "sweettouch", "sweetreboot", "sweetdhcp"):
            self.assertIn(name, by_name)

        for rel, expected_keys in (
            ("userland/safari/entitlements/mobilesafari-wrapper.plist", WRAPPER_ENTITLEMENTS_KEYS),
            ("userland/safari/entitlements/sweetinject.plist", WRAPPER_ENTITLEMENTS_KEYS),
        ):
            obj = plistlib.loads((ROOT / rel).read_bytes())
            self.assertEqual(set(obj), expected_keys)
            self.assertTrue(all(value is True for value in obj.values()))

        readme = (ROOT / "userland/README.md").read_text(encoding="utf-8")
        for marker in ("T-M2-12", "userland/safari", "sweetinject", "libSweetNoJIT.dylib", "MobileSafari.wrapper"):
            self.assertIn(marker, readme)
        toolchain = (ROOT / "userland/TOOLCHAIN.md").read_text(encoding="utf-8")
        for marker in ("sign_identifier", "sweetinject", "T-M2-12"):
            self.assertIn(marker, toolchain)
        safari_readme = (SAFARI_DIR / "README.md").read_text(encoding="utf-8")
        for marker in (
            "2026-12-26-opt4",
            "pidversion",
            "audit token",
            "JSC_useJIT",
            "JavaScriptCoreUseJIT",
            "sign_identifier",
            "T-M2-16",
            "not included",
            "entitlements",
        ):
            self.assertIn(marker, safari_readme)
        status = (ROOT / "docs/archive/status-2026-12.md").read_text(encoding="utf-8")
        self.assertIn("T-M2-12", status)
        subsystems = (ROOT / "docs/SUBSYSTEMS.md").read_text(encoding="utf-8")
        self.assertIn("T-M2-12", subsystems)

    def test_workflow_safari_steps_and_mutations(self) -> None:
        text = (ROOT / WORKFLOW_REL).read_text(encoding="utf-8")
        required = (
            ("tests/test_userland_safari.py -v", "safari host tests step"),
            ("name: userland-safari", "userland-safari artifact"),
            ("artifacts/userland-tools-ci/run1/bin/MobileSafari.wrapper", "wrapper artifact path"),
            ("artifacts/userland-tools-ci/run1/lib/libSweetNoJIT.dylib", "nojit artifact path"),
            ("artifacts/userland-tools-ci/run1/bin/sweetinject", "sweetinject artifact path"),
            ("--verify artifacts/userland-tools-ci/run1", "run1 verify"),
            ("diff -r artifacts/userland-tools-ci/run1 artifacts/userland-tools-ci/run2", "determinism diff"),
        )

        def errors_for(candidate: str) -> list[str]:
            found = []
            for marker, label in required:
                if marker not in candidate:
                    found.append(label)
            if re.search(r"/Users/|/home/|secrets\.|--sdk-root|\bsudo\b", candidate):
                found.append("forbidden workflow content")
            return found

        self.assertEqual(errors_for(text), [])
        for old, new, label in (
            ("tests/test_userland_safari.py -v", "tests/test_pins.py -v", "safari host tests step"),
            ("name: userland-safari", "name: other-safari", "userland-safari artifact"),
            (
                "artifacts/userland-tools-ci/run1/bin/MobileSafari.wrapper",
                "artifacts/other/MobileSafari.wrapper",
                "wrapper artifact path",
            ),
            (
                "artifacts/userland-tools-ci/run1/lib/libSweetNoJIT.dylib",
                "artifacts/other/libSweetNoJIT.dylib",
                "nojit artifact path",
            ),
            (
                "artifacts/userland-tools-ci/run1/bin/sweetinject",
                "artifacts/other/sweetinject",
                "sweetinject artifact path",
            ),
        ):
            with self.subTest(label=label):
                self.assertIn(old, text)
                mutated = text.replace(old, new)
                self.assertNotEqual(mutated, text)
                self.assertTrue(any(label in err for err in errors_for(mutated)), msg=errors_for(mutated))

    # -- wrapper container resolution ---------------------------------------

    def test_wrapper_container_core_resolution(self) -> None:
        lib = ctypes.CDLL(str(self.wrapper_core_so))
        reader_t = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p)
        lib.safari_container_component_valid.argtypes = [ctypes.c_char_p]
        lib.safari_container_component_valid.restype = ctypes.c_bool
        lib.safari_container_identifier_valid.argtypes = [ctypes.c_char_p]
        lib.safari_container_identifier_valid.restype = ctypes.c_bool
        lib.safari_container_metadata_path.argtypes = [
            ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t
        ]
        lib.safari_container_metadata_path.restype = ctypes.c_int
        lib.safari_container_resolve.argtypes = [
            ctypes.c_char_p, ctypes.c_char_p, reader_t, ctypes.c_void_p,
            ctypes.c_void_p, ctypes.c_size_t,
        ]
        lib.safari_container_resolve.restype = ctypes.c_int
        lib.safari_container_status_message.argtypes = [ctypes.c_int]
        lib.safari_container_status_message.restype = ctypes.c_char_p

        self.assertTrue(lib.safari_container_component_valid(b"0123-ABCD"))
        self.assertFalse(lib.safari_container_component_valid(b".."))
        self.assertFalse(lib.safari_container_component_valid(b".hidden"))
        self.assertFalse(lib.safari_container_component_valid(b""))
        self.assertFalse(lib.safari_container_component_valid(b"a/b"))
        self.assertFalse(lib.safari_container_component_valid(None))
        self.assertTrue(lib.safari_container_identifier_valid(b"com.apple.mobilesafari"))
        self.assertTrue(lib.safari_container_identifier_valid(b"group.com.apple.safari"))
        self.assertFalse(lib.safari_container_identifier_valid(b"../escape"))
        self.assertFalse(lib.safari_container_identifier_valid(b"bad/id"))
        self.assertFalse(lib.safari_container_identifier_valid(b""))

        metadata = ctypes.create_string_buffer(512)
        self.assertEqual(
            lib.safari_container_metadata_path(
                b"/containers/Data", b"uuid-1", ctypes.cast(metadata, ctypes.c_void_p), 512
            ),
            0,
        )
        self.assertEqual(
            metadata.value.decode(),
            "/containers/Data/uuid-1/.com.apple.mobile_container_manager.metadata.plist",
        )
        self.assertEqual(
            lib.safari_container_metadata_path(
                b"/containers/Data", b"..", ctypes.cast(metadata, ctypes.c_void_p), 512
            ),
            2,
        )
        self.assertEqual(
            lib.safari_container_metadata_path(
                b"/containers/Data", b"uuid-1", ctypes.cast(metadata, ctypes.c_void_p), 8
            ),
            4,
        )

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data_root = root / "Data"
            group_root = root / "Group"
            (data_root / "bbbb-uuid").mkdir(parents=True)
            (data_root / "aaaa-uuid").mkdir()
            (data_root / ".hidden").mkdir()
            (data_root / "bad name").mkdir()
            (group_root / "group-uuid").mkdir(parents=True)
            app_meta = ".com.apple.mobile_container_manager.metadata.plist"
            (data_root / "bbbb-uuid" / app_meta).write_text("com.apple.mobilesafari\n")
            (data_root / "aaaa-uuid" / app_meta).write_text("com.apple.mobilesafari\n")
            (data_root / ".hidden" / app_meta).write_text("com.apple.mobilesafari\n")
            (data_root / "bad name" / app_meta).write_text("com.apple.mobilesafari\n")
            (group_root / "group-uuid" / app_meta).write_text("group.com.apple.safari\n")
            (data_root / "no-meta").mkdir()

            calls = []

            @reader_t
            def reader(path_b, out_ptr, cap, ctx):
                path = path_b.decode()
                calls.append(path)
                try:
                    value = Path(path).read_text().strip().encode()
                except OSError:
                    return -1
                if not out_ptr or len(value) + 1 > cap:
                    return -1
                ctypes.memmove(out_ptr, value + b"\0", len(value) + 1)
                return 0

            out = ctypes.create_string_buffer(512)
            rc = lib.safari_container_resolve(
                str(data_root).encode(), b"com.apple.mobilesafari", reader, None,
                ctypes.cast(out, ctypes.c_void_p), 512,
            )
            self.assertEqual(rc, 0)
            self.assertEqual(out.value.decode(), str(data_root / "aaaa-uuid"))
            rc = lib.safari_container_resolve(
                str(group_root).encode(), b"group.com.apple.safari", reader, None,
                ctypes.cast(out, ctypes.c_void_p), 512,
            )
            self.assertEqual(rc, 0)
            self.assertEqual(out.value.decode(), str(group_root / "group-uuid"))
            rc = lib.safari_container_resolve(
                str(data_root).encode(), b"com.apple.not.there", reader, None,
                ctypes.cast(out, ctypes.c_void_p), 512,
            )
            self.assertEqual(rc, 1)
            rc = lib.safari_container_resolve(
                str(root / "missing").encode(), b"com.apple.mobilesafari", reader, None,
                ctypes.cast(out, ctypes.c_void_p), 512,
            )
            self.assertEqual(rc, 1)
            rc = lib.safari_container_resolve(
                str(data_root).encode(), b"../bad", reader, None,
                ctypes.cast(out, ctypes.c_void_p), 512,
            )
            self.assertEqual(rc, 2)
            rc = lib.safari_container_resolve(
                str(data_root).encode(), b"com.apple.mobilesafari", reader, None,
                ctypes.cast(out, ctypes.c_void_p), 8,
            )
            self.assertEqual(rc, 4)
            self.assertFalse(any("bad name" in call or ".hidden" in call for call in calls))
            self.assertEqual(lib.safari_container_status_message(0), b"ok")

    # -- NoJIT dylib constructor --------------------------------------------

    def _run_nojit_probe(self, library: Path, preset: bool) -> subprocess.CompletedProcess:
        script = r"""
import ctypes, os, sys
if sys.argv[2] == "preset":
    os.environ["JSC_useJIT"] = "1"
    os.environ["JavaScriptCoreUseJIT"] = "1"
ctypes.CDLL(sys.argv[1])
libc = ctypes.CDLL(None)
libc.getenv.argtypes = [ctypes.c_char_p]
libc.getenv.restype = ctypes.c_char_p
a = libc.getenv(b"JSC_useJIT")
b = libc.getenv(b"JavaScriptCoreUseJIT")
if a != b"0" or b != b"0":
    print(f"bad env: {a!r} {b!r}", file=sys.stderr)
    sys.exit(1)
"""
        return _run(
            [sys.executable, "-c", script, str(library), "preset" if preset else "unset"]
        )

    def test_nojit_constructor_sets_env_and_mutation_fails(self) -> None:
        for preset in (False, True):
            cp = self._run_nojit_probe(self.nojit_so, preset)
            self.assertEqual(cp.returncode, 0, msg=f"{cp.stdout}\n{cp.stderr}")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src = tmp_path / "sweet_nojit_mut.c"
            original = (SAFARI_DIR / "nojit/src/sweet_nojit.c").read_text(encoding="utf-8")
            mutated = original.replace('setenv("JSC_useJIT", "0", 1);', 'setenv("JSC_useJIT", "0", 0);')
            self.assertNotEqual(mutated, original)
            src.write_text(mutated, encoding="utf-8")
            so = tmp_path / "libmut.so"
            cp = self._compile(["-shared", "-fPIC", str(src), "-o", str(so)])
            self.assertEqual(cp.returncode, 0)
            probe = self._run_nojit_probe(so, True)
            self.assertNotEqual(probe.returncode, 0, msg="mutation bypassing overwrite not detected")

            mutated2 = original.replace('(void)setenv("JavaScriptCoreUseJIT", "0", 1);', "(void)0;")
            self.assertNotEqual(mutated2, original)
            src.write_text(mutated2, encoding="utf-8")
            cp = self._compile(["-shared", "-fPIC", str(src), "-o", str(so)])
            self.assertEqual(cp.returncode, 0)
            probe = self._run_nojit_probe(so, False)
            self.assertNotEqual(probe.returncode, 0, msg="mutation omitting JavaScriptCoreUseJIT not detected")

    # -- Mach-O injection tool ----------------------------------------------

    def test_inject_success_determinism_and_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fixture = tmp_path / "input.macho"
            original = make_macho()
            fixture.write_bytes(original)
            out1 = tmp_path / "out1.macho"
            out2 = tmp_path / "out2.macho"
            cp, fake_ldid, log = self._run_inject(tmp_path, fixture, out1)
            self.assertEqual(cp.returncode, 0, msg=f"{cp.stdout}\n{cp.stderr}")
            self.assertTrue(out1.is_file())
            self.assertEqual(fixture.read_bytes(), original, msg="input must not be modified")
            signed = out1.read_bytes()
            self.assertEqual(extract_load_dylibs(signed), ["/usr/lib/libSweetNoJIT.dylib"])
            cmds = parse_macho_commands(signed)
            self.assertEqual(len(cmds), 3)
            self.assertEqual(sorted(cmd for cmd, _off, _size in cmds), [0x0C, 0x19, 0x1D])
            calls = [json.loads(line) for line in log.read_text().splitlines() if line]
            self.assertEqual(len(calls), 1)
            self.assertIn("-Cadhoc", calls[0])
            self.assertIn("-Icom.apple.WebKit.WebContent", calls[0])
            self.assertTrue(any(arg.startswith("-S") and arg.endswith("ents.plist") for arg in calls[0]))
            self.assertEqual(calls[0][-1].split("/")[-1].startswith(".sweetinject-"), True)

            cp2 = _run(
                [
                    str(self.sweetinject),
                    "check",
                    "--input",
                    str(out1),
                    "--dylib",
                    "/usr/lib/libSweetNoJIT.dylib",
                    "--identifier",
                    "com.apple.WebKit.WebContent",
                ]
            )
            self.assertEqual(cp2.returncode, 0, msg=f"{cp2.stdout}\n{cp2.stderr}")
            self.assertIn("check OK", cp2.stdout)
            wrong = _run(
                [
                    str(self.sweetinject),
                    "check",
                    "--input",
                    str(out1),
                    "--dylib",
                    "/usr/lib/libSweetNoJIT.dylib",
                    "--identifier",
                    "com.apple.wrong",
                ]
            )
            self.assertNotEqual(wrong.returncode, 0)
            missing = _run(
                [
                    str(self.sweetinject),
                    "check",
                    "--input",
                    str(out1),
                    "--dylib",
                    "/usr/lib/other.dylib",
                ]
            )
            self.assertNotEqual(missing.returncode, 0)

            cp3, _fake, _log = self._run_inject(tmp_path, fixture, out2)
            self.assertEqual(cp3.returncode, 0, msg=f"{cp3.stdout}\n{cp3.stderr}")
            self.assertEqual(out1.read_bytes(), out2.read_bytes(), msg="injection must be deterministic")

    def test_inject_rejections_and_atomic_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fixture = tmp_path / "input.macho"
            original = make_macho()
            fixture.write_bytes(original)
            good_out = tmp_path / "good.macho"
            cp, _fake, _log = self._run_inject(tmp_path, fixture, good_out)
            self.assertEqual(cp.returncode, 0, msg=cp.stderr)
            good_bytes = good_out.read_bytes()

            def assert_failed_without_change(cp: subprocess.CompletedProcess, output: Path, sentinel: bytes | None, label: str) -> None:
                self.assertNotEqual(cp.returncode, 0, msg=f"{label}: unexpectedly succeeded\n{cp.stdout}\n{cp.stderr}")
                if sentinel is None:
                    self.assertFalse(output.exists(), msg=f"{label}: output must not exist")
                else:
                    self.assertEqual(output.read_bytes(), sentinel, msg=f"{label}: existing output changed")
                leftovers = list(tmp_path.glob(".sweetinject-*"))
                self.assertEqual(leftovers, [], msg=f"{label}: staging files left behind {leftovers}")

            # Duplicate injection: feeding the already-injected file must fail.
            dup_out = tmp_path / "dup.macho"
            sentinel = b"KEEP-ME"
            dup_out.write_bytes(sentinel)
            cp, _fake, _log = self._run_inject(tmp_path, good_out, dup_out)
            assert_failed_without_change(cp, dup_out, sentinel, "duplicate dylib")

            # Missing/invalid CLI arguments and input validation.
            base_args = [
                str(self.sweetinject), "inject",
                "--input", str(fixture),
                "--output", str(tmp_path / "bad-args.macho"),
                "--dylib", "/usr/lib/libSweetNoJIT.dylib",
                "--identifier", "com.apple.WebKit.WebContent",
            ]
            for args, label in (
                (base_args[:2], "missing subcommand args"),
                (base_args, "missing ldid/entitlements"),
                (base_args + ["--ldid", str(tmp_path / "nope"), "--entitlements", str(self._write_entitlements(tmp_path))], "missing ldid binary"),
                (base_args + ["--ldid", str(self._write_fake_ldid(tmp_path)[0])], "missing entitlements flag"),
            ):
                cp = _run(args)
                self.assertNotEqual(cp.returncode, 0, msg=label)

            rel_dylib = _run(
                [
                    str(self.sweetinject), "inject",
                    "--input", str(fixture), "--output", str(tmp_path / "rel.macho"),
                    "--dylib", "relative/lib.dylib",
                    "--ldid", str(self._write_fake_ldid(tmp_path)[0]),
                    "--identifier", "com.apple.WebKit.WebContent",
                    "--entitlements", str(self._write_entitlements(tmp_path)),
                ]
            )
            self.assertNotEqual(rel_dylib.returncode, 0)
            self.assertFalse((tmp_path / "rel.macho").exists())

            bad_id = _run(
                [
                    str(self.sweetinject), "inject",
                    "--input", str(fixture), "--output", str(tmp_path / "badid.macho"),
                    "--dylib", "/usr/lib/libSweetNoJIT.dylib",
                    "--ldid", str(self._write_fake_ldid(tmp_path)[0]),
                    "--identifier", "bad/id",
                    "--entitlements", str(self._write_entitlements(tmp_path)),
                ]
            )
            self.assertNotEqual(bad_id.returncode, 0)

            same = _run(
                [
                    str(self.sweetinject), "inject",
                    "--input", str(fixture), "--output", str(fixture),
                    "--dylib", "/usr/lib/libSweetNoJIT.dylib",
                    "--ldid", str(self._write_fake_ldid(tmp_path)[0]),
                    "--identifier", "com.apple.WebKit.WebContent",
                    "--entitlements", str(self._write_entitlements(tmp_path)),
                ]
            )
            self.assertNotEqual(same.returncode, 0)
            self.assertEqual(fixture.read_bytes(), original)

            empty_ent = tmp_path / "empty.plist"
            empty_ent.write_bytes(b"")
            bad_ent = tmp_path / "bad.plist"
            bad_ent.write_text("not a plist")
            for ent, label in ((empty_ent, "empty entitlements"), (bad_ent, "non-plist entitlements")):
                cp = _run(
                    [
                        str(self.sweetinject), "inject",
                        "--input", str(fixture), "--output", str(tmp_path / "ent.macho"),
                        "--dylib", "/usr/lib/libSweetNoJIT.dylib",
                        "--ldid", str(self._write_fake_ldid(tmp_path)[0]),
                        "--identifier", "com.apple.WebKit.WebContent",
                        "--entitlements", str(ent),
                    ]
                )
                self.assertNotEqual(cp.returncode, 0, msg=label)

            # ldid failures and bad signatures must leave pre-existing output intact.
            for mode in ("fail", "noop", "badsig", "wrongident", "badflags", "noent"):
                with self.subTest(mode=mode):
                    out = tmp_path / f"mode-{mode}.macho"
                    out.write_bytes(sentinel)
                    cp, _fake, _log = self._run_inject(tmp_path, fixture, out, mode=mode)
                    if mode == "fail":
                        self.assertNotEqual(cp.returncode, 0)
                        self.assertEqual(out.read_bytes(), sentinel)
                        self.assertEqual(list(tmp_path.glob(".sweetinject-*")), [])
                    else:
                        assert_failed_without_change(cp, out, sentinel, f"ldid mode {mode}")

            # Malformed Mach-O variants.
            bad_inputs = {
                "short": b"\xcf\xfa\xed\xfe" + b"\0" * 27,
                "bad-magic": make_macho(magic=0xFEEDFACE),
                "bad-cputype": make_macho(cputype=0x01000007),
                "bad-filetype": make_macho(filetype=8),
                "no-slack": make_macho(slack_size=0),
                "nonzero-slack": make_macho(slack_fill=b"\x01"),
                "bad-sig-cmd": make_macho(bad_sig_cmd=True),
                "truncated": make_macho()[:100],
            }
            # Corrupt first segment cmdsize beyond sizeofcmds.
            bad_cmdsize = bytearray(make_macho())
            struct.pack_into("<I", bad_cmdsize, 32 + 4, 0x00FFFFFF)
            bad_inputs["bad-cmdsize"] = bytes(bad_cmdsize)
            # Section file offset before load commands end (overlaps header).
            overlap = bytearray(make_macho())
            struct.pack_into("<I", overlap, 32 + 72 + 48, 32)
            bad_inputs["section-overlap"] = bytes(overlap)
            # LC_LOAD_DYLIB with name offset beyond command size.
            bad_nameoff = bytearray(make_macho(extra_dylibs=("/usr/lib/x.dylib",)))
            dylib_off = 32 + 152
            struct.pack_into("<I", bad_nameoff, dylib_off + 8, 200)
            bad_inputs["dylib-name-offset"] = bytes(bad_nameoff)
            for label, data in bad_inputs.items():
                with self.subTest(label=label):
                    in_path = tmp_path / f"bad-{label}.macho"
                    in_path.write_bytes(data)
                    out = tmp_path / f"bad-{label}.out"
                    out.write_bytes(sentinel)
                    cp, _fake, _log = self._run_inject(tmp_path, in_path, out)
                    self.assertNotEqual(cp.returncode, 0, msg=label)
                    self.assertEqual(out.read_bytes(), sentinel, msg=label)

            # Check subcommand rejects unsigned / malformed / mismatched inputs.
            unsigned = tmp_path / "unsigned.macho"
            unsigned.write_bytes(original)
            cp = _run(
                [str(self.sweetinject), "check", "--input", str(unsigned), "--dylib", "/usr/lib/libSweetNoJIT.dylib"]
            )
            self.assertNotEqual(cp.returncode, 0)

    def test_injection_core_mutations_are_detected(self) -> None:
        original = (SAFARI_DIR / "inject/src/macho_inject_core.c").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fixture = tmp_path / "input.macho"
            fixture.write_bytes(make_macho())
            good_out = tmp_path / "good.macho"
            cp, _fake, _log = self._run_inject(tmp_path, fixture, good_out)
            self.assertEqual(cp.returncode, 0, msg=cp.stderr)

            mutations = (
                (
                    "duplicate-check",
                    (
                        ("if (scan.dylib_matches > 0) {", "if (0 && scan.dylib_matches > 0) {"),
                        ("if (scan.dylib_matches > 1) {", "if (0 && scan.dylib_matches > 1) {"),
                    ),
                    lambda tool, fake, ents: self._run_tool_inject(tmp_path, tool, fake, ents, good_out, tmp_path / "m1.out"),
                ),
                (
                    "adhoc-flag-check",
                    (("if ((flags & CS_ADHOC) == 0u) {", "if (0 && (flags & CS_ADHOC) == 0u) {"),),
                    lambda tool, fake, ents: self._run_tool_inject(tmp_path, tool, fake, ents, fixture, tmp_path / "m2.out", mode="badflags"),
                ),
                (
                    "entitlements-check",
                    (("if (require_entitlements && !ent_found) {", "if (0 && require_entitlements && !ent_found) {"),),
                    lambda tool, fake, ents: self._run_tool_inject(tmp_path, tool, fake, ents, fixture, tmp_path / "m3.out", mode="noent"),
                ),
                (
                    "identifier-check",
                    ((
                        "if (expected_len != ident_end - ident_start ||\n"
                        "\t\t    memcmp(blob + ident_start, expected_identifier,\n"
                        "\t\t    expected_len) != 0) {",
                        "if (0 && (expected_len != ident_end - ident_start ||\n"
                        "\t\t    memcmp(blob + ident_start, expected_identifier,\n"
                        "\t\t    expected_len) != 0)) {",
                    ),),
                    lambda tool, fake, ents: self._run_tool_inject(tmp_path, tool, fake, ents, fixture, tmp_path / "m4.out", mode="wrongident"),
                ),
            )
            fake_ldid, _log = self._write_fake_ldid(tmp_path)
            ents = self._write_entitlements(tmp_path)
            for label, replacements, runner in mutations:
                with self.subTest(label=label):
                    mutated = original
                    for old, new in replacements:
                        self.assertIn(old, mutated, msg=f"{label}: anchor missing: {old}")
                        mutated = mutated.replace(old, new, 1)
                    self.assertNotEqual(mutated, original)
                    root = tmp_path / f"mut-{label}"
                    root.mkdir()
                    src = root / "macho_inject_core.c"
                    src.write_text(mutated, encoding="utf-8")
                    tool = root / "sweetinject"
                    cp = self._compile(
                        [
                            f"-I{ROOT / 'userland/safari/inject/include'}",
                            str(src),
                            str(ROOT / "userland/safari/inject/src/sweetinject_main.c"),
                            "-o",
                            str(tool),
                        ]
                    )
                    self.assertEqual(cp.returncode, 0)
                    result = runner(tool, fake_ldid, ents)
                    self.assertEqual(result.returncode, 0, msg=f"{label}: mutated tool unexpectedly rejected\n{result.stderr}")

    def _run_tool_inject(
        self,
        directory: Path,
        tool: Path,
        fake_ldid: Path,
        entitlements: Path,
        input_path: Path,
        output_path: Path,
        *,
        mode: str = "ok",
    ) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["SWEETINJECT_LDID_MODE"] = mode
        return _run(
            [
                str(tool), "inject",
                "--input", str(input_path),
                "--output", str(output_path),
                "--dylib", "/usr/lib/libSweetNoJIT.dylib",
                "--ldid", str(fake_ldid),
                "--identifier", "com.apple.WebKit.WebContent",
                "--entitlements", str(entitlements),
            ],
            env=env,
        )

    # -- build framework sign_identifier support ----------------------------

    def test_fake_toolchain_builds_safari_targets_and_verifies_identifier(self) -> None:
        tc_spec = importlib.util.spec_from_file_location(
            "raphael_safari_fake_toolchain", ROOT / "tests" / "test_userland_toolchain.py"
        )
        tc_module = importlib.util.module_from_spec(tc_spec)
        assert tc_spec.loader is not None
        tc_spec.loader.exec_module(tc_module)
        fixture = tc_module.FakeFixture()
        self.addCleanup(fixture.cleanup)
        shutil.copytree(
            ROOT / "userland" / "tools",
            fixture.root / "userland" / "tools",
            dirs_exist_ok=True,
        )
        shutil.copytree(
            ROOT / "userland" / "safari",
            fixture.root / "userland" / "safari",
            dirs_exist_ok=True,
        )
        shutil.copy2(ROOT / "userland" / "targets.toml", fixture.manifest)
        out1 = fixture.root / "artifacts" / "safari-run1"
        out2 = fixture.root / "artifacts" / "safari-run2"
        fixture.clear_calls()
        for out in (out1, out2):
            rc, stdout, stderr = fixture.run_framework(
                "build",
                "--root", str(fixture.root),
                "--manifest", str(fixture.manifest),
                "--output", str(out),
            )
            self.assertEqual(rc, 0, msg=f"build failed: {stdout}\n{stderr}")
        framework = _load_framework(fixture.root)
        for out in (out1, out2):
            result = framework.verify_userland_output(fixture.root, out)
            self.assertTrue(result["ok"])
            names = {item["name"] for item in result["targets"]}
            self.assertTrue(set(SAFARI_TARGETS).issubset(names), msg=names)
        manifest = json.loads((out1 / "manifest.json").read_text(encoding="utf-8"))
        by_name = {item["name"]: item for item in manifest["targets"]}
        wrapper = by_name["mobilesafari-wrapper"]
        self.assertEqual(wrapper["sign_identifier"], "com.apple.mobilesafari")
        self.assertEqual(wrapper["signature"]["code_signature"]["identifier"], "com.apple.mobilesafari")
        self.assertTrue(wrapper["signature"]["code_signature"]["adhoc"])
        nojit = by_name["sweet-nojit"]
        self.assertEqual(nojit["kind"], "dylib")
        self.assertEqual(nojit["install_name"], "/usr/lib/libSweetNoJIT.dylib")
        self.assertIsNone(nojit["sign_identifier"])
        injector = by_name["sweetinject"]
        self.assertEqual(injector["output"], "bin/sweetinject")
        for rel in (
            "bin/MobileSafari.wrapper",
            "lib/libSweetNoJIT.dylib",
            "bin/sweetinject",
            "manifest.json",
        ):
            self.assertEqual((out1 / rel).read_bytes(), (out2 / rel).read_bytes(), msg=rel)
        calls = fixture.calls()
        wrapper_ldid = [
            call for call in calls
            if call[0] == "ldid" and call[-1].endswith("bin/MobileSafari.wrapper")
        ]
        self.assertTrue(wrapper_ldid)
        self.assertIn("-Icom.apple.mobilesafari", wrapper_ldid[0])

        # Tampering with the manifest sign_identifier must fail verification.
        manifest_path = out1 / "manifest.json"
        original_manifest = manifest_path.read_text(encoding="utf-8")
        tampered = json.loads(original_manifest)
        for item in tampered["targets"]:
            if item["name"] == "mobilesafari-wrapper":
                item["sign_identifier"] = "com.apple.other"
        manifest_path.write_text(json.dumps(tampered, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        with self.assertRaises(framework.UserlandBuildError):
            framework.verify_userland_output(fixture.root, out1)
        manifest_path.write_text(original_manifest, encoding="utf-8")
        self.assertTrue(framework.verify_userland_output(fixture.root, out1)["ok"])

        # Invalid sign_identifier in a target manifest must be rejected.
        bad_manifest = fixture.root / "userland" / "bad-sign-id.toml"
        bad_manifest.write_text(
            "schema_version = 1\n"
            "[[target]]\n"
            "name = \"bad-id\"\n"
            "kind = \"executable\"\n"
            "sources = [\"userland/safari/nojit/src/sweet_nojit.c\"]\n"
            "sign_identifier = \"bad/id\"\n"
            "output = \"bin/bad-id\"\n",
            encoding="utf-8",
        )
        targets, errors = framework.load_manifest(fixture.root, bad_manifest)
        self.assertIsNone(targets)
        self.assertTrue(any("sign_identifier" in err for err in errors), msg=errors)


if __name__ == "__main__":
    unittest.main()
