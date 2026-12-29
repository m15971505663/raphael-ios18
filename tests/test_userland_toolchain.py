"""Host tests for the T-M2-10 userland toolchain pins and build framework.

These tests catch:
  - missing/malformed userland_toolchain pins, broken pin references, bad
    LLVM archive hashes/sizes or private path leakage in pins;
  - missing toolchain config, missing tools/iPhoneOS SDK markers, tracked
    toolchain/SDK/config paths, wrong SDK kind and poisoned-PATH invocation;
  - invalid target manifests (schema, duplicates, path traversal, prebuilt
    binaries, private inputs, bad flags/install names/entitlements);
  - non-deterministic or malformed compile/link/sign output, missing ldid
    -Cadhoc/attached entitlements, ldid failure/no-op/corrupt/bad-range
    signatures, and failed builds leaving partial output or clobbering an
    existing complete output;
  - framework mutations that skip the code-signature guard being accepted;
  - broken tools/build userland CLI integration and missing blocker docs.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FRAMEWORK_REL = "userland/build_framework.py"
TOOLS_BUILD = ROOT / "tools" / "build"


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    return _sha256(path.read_bytes())


def _run(
    cmd: list[str], *, cwd: Path | None = None, env: dict[str, str] | None = None
) -> tuple[int, str, str]:
    cp = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
    return cp.returncode, cp.stdout, cp.stderr


FAKE_CLANG = """#!/usr/bin/python3
import hashlib
import json
import os
import sys

args = sys.argv[1:]
with open(__LOG__, "a", encoding="utf-8") as log:
    log.write(json.dumps(["clang", *args]) + "\\n")
target = next((a for a in args if a.startswith("--target=")), None)
if not target:
    print("fake clang: missing --target", file=sys.stderr)
    raise SystemExit(2)
if "-isysroot" not in args:
    print("fake clang: missing -isysroot", file=sys.stderr)
    raise SystemExit(3)
sysroot = args[args.index("-isysroot") + 1]
if not os.path.isdir(sysroot):
    print("fake clang: sysroot missing", file=sys.stderr)
    raise SystemExit(3)
if "-c" not in args or "-o" not in args:
    print("fake clang: missing -c/-o", file=sys.stderr)
    raise SystemExit(4)
src = args[args.index("-c") + 1]
out = args[args.index("-o") + 1]
if not os.path.isfile(src):
    print("fake clang: source missing", file=sys.stderr)
    raise SystemExit(5)
data = open(src, "rb").read()
object_bytes = b"FAKE-OBJ\\n" + hashlib.sha256(data).hexdigest().encode() + b"\\n" + data
open(out, "wb").write(object_bytes)
"""

FAKE_LD64_LLD = """#!/usr/bin/python3
import hashlib
import json
import struct
import sys

args = sys.argv[1:]
with open(__LOG__, "a", encoding="utf-8") as log:
    log.write(json.dumps(["ld64.lld", *args]) + "\\n")
if "-o" not in args:
    raise SystemExit(2)
out = args[args.index("-o") + 1]
if "-arch" not in args or "-platform_version" not in args or "-syslibroot" not in args:
    print("fake ld64.lld: missing platform flags", file=sys.stderr)
    raise SystemExit(3)
dylib = "-dylib" in args
install_name = ""
if dylib:
    install_name = args[args.index("-install_name") + 1]
files = [open(a, "rb").read() for a in args if a.endswith(".o")]
if not files:
    print("fake ld64.lld: no objects", file=sys.stderr)
    raise SystemExit(4)
payload = (
    b"FAKE-MACHO\\n"
    + ("dylib" if dylib else "exec").encode()
    + b"\\n"
    + install_name.encode()
    + b"\\n"
    + b"\\n".join(files)
)
uuid = hashlib.sha256(payload).digest()[:16]
cmds = struct.pack("<II", 0x1B, 24) + uuid
header = struct.pack(
    "<IIIIIIII", 0xFEEDFACF, 0x0100000C, 2, 6 if dylib else 2, 1, len(cmds), 0, 0
)
open(out, "wb").write(header + cmds + payload)
"""

FAKE_LDID_TEMPLATE = r"""#!/usr/bin/python3
import json
import struct
import sys

MODE = __MODE__
args = sys.argv[1:]
with open(__LOG__, "a", encoding="utf-8") as log:
    log.write(json.dumps(["ldid", *args]) + "\n")
if MODE == "fail":
    print("fake ldid: intentional failure", file=sys.stderr)
    raise SystemExit(7)
if "-Cadhoc" not in args:
    print("fake ldid: missing -Cadhoc", file=sys.stderr)
    raise SystemExit(3)
entitlements = None
identifier = None
rest = []
for arg in args:
    if arg == "-Cadhoc":
        continue
    if arg == "-S":
        continue
    if arg.startswith("-S") and len(arg) > 2:
        entitlements = arg[2:]
        continue
    if arg.startswith("-I") and len(arg) > 2:
        identifier = arg[2:]
        continue
    rest.append(arg)
if len(rest) != 1:
    print("fake ldid: expected exactly one input", file=sys.stderr)
    raise SystemExit(4)
path = rest[0]
data = open(path, "rb").read()
if MODE == "truncate":
    open(path, "wb").write(data[:12])
    raise SystemExit(0)
if MODE == "noop":
    raise SystemExit(0)
magic, cpu, sub, filetype, ncmds, sizeofcmds, flags, reserved = struct.unpack_from(
    "<IIIIIIII", data, 0
)
if magic != 0xFEEDFACF:
    print("fake ldid: bad magic", file=sys.stderr)
    raise SystemExit(5)
old_cmds = data[32 : 32 + sizeofcmds]
trailing = data[32 + sizeofcmds :]
if MODE == "bad-range":
    new_cmd = struct.pack("<IIII", 0x1D, 16, len(data) + 16, 999999)
    new_sizeofcmds = sizeofcmds + 16
    new_header = struct.pack(
        "<IIIIIIII", magic, cpu, sub, filetype, ncmds + 1, new_sizeofcmds, flags, reserved
    )
    open(path, "wb").write(new_header + old_cmds + new_cmd + trailing)
    raise SystemExit(0)
cd_flags = 0 if MODE == "bad-flags" else 2
ident_bytes = identifier.encode() + b"\x00" if identifier else b""
cd_ident_offset = 44 if identifier else 0
code_directory = struct.pack(
    ">9I4BI", 0xFADE0C02, 44 + len(ident_bytes), 0x20400, cd_flags, 0,
    cd_ident_offset, 0, 0, 0, 32, 2, 0, 0, 0
) + ident_bytes
slots = [(0, code_directory)]
ent_payload = None
if MODE == "extra-entitlements":
    ent_payload = (
        b'<?xml version="1.0" encoding="UTF-8"?>\n'
        b'<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
        b'"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
        b'<plist version="1.0"><dict><key>com.apple.extra</key><true/></dict></plist>\n'
    )
elif entitlements and MODE != "no-entitlements":
    if MODE == "wrong-entitlements":
        ent_payload = (
            b'<?xml version="1.0" encoding="UTF-8"?>\n'
            b'<plist version="1.0"><dict><key>com.apple.wrong</key><true/></dict></plist>\n'
        )
    else:
        ent_payload = open(entitlements, "rb").read()
if ent_payload is not None:
    ent_blob = struct.pack(">II", 0xFADE7171, 8 + len(ent_payload)) + ent_payload
    slots.append((5, ent_blob))
header_len = 12 + 8 * len(slots)
offset = header_len
slot_table = b""
blobs = b""
for slot_type, blob in slots:
    slot_table += struct.pack(">II", slot_type, offset)
    blobs += blob
    offset += len(blob)
super_magic = 0xDEADBEEF if MODE == "bad-superblob" else 0xFADE0CC0
superblob = (
    struct.pack(">III", super_magic, header_len + len(blobs), len(slots))
    + slot_table
    + blobs
)
dataoff = 32 + sizeofcmds + 16 + len(trailing)
new_cmd = struct.pack("<IIII", 0x1D, 16, dataoff, len(superblob))
new_sizeofcmds = sizeofcmds + 16
new_header = struct.pack(
    "<IIIIIIII", magic, cpu, sub, filetype, ncmds + 1, new_sizeofcmds, flags, reserved
)
open(path, "wb").write(new_header + old_cmds + new_cmd + trailing + superblob)
"""

FAKE_XCRUN_TEMPLATE = r"""#!/usr/bin/python3
import json
import sys

MODE = __MODE__
args = sys.argv[1:]
with open(__LOG__, "a", encoding="utf-8") as log:
    log.write(json.dumps(["xcrun", *args]) + "\n")
if MODE == "fail-sdk" and "--show-sdk-path" in args:
    print("xcrun: error: SDK iphoneos not found", file=sys.stderr)
    raise SystemExit(3)
if MODE == "fail-clang" and "clang" in args:
    print("xcrun: error: clang not found", file=sys.stderr)
    raise SystemExit(4)
if MODE == "fail-ld" and "ld" in args:
    print("xcrun: error: ld not found", file=sys.stderr)
    raise SystemExit(5)
if args == ["--sdk", "iphoneos", "--show-sdk-path"]:
    if MODE == "relative-sdk":
        print(__REL_SDK__)
    else:
        print(__SDK__)
elif args == ["--sdk", "iphoneos", "--find", "clang"]:
    print(__CLANG__)
elif args == ["--sdk", "iphoneos", "--find", "ld"]:
    print(__LD__)
else:
    print("fake xcrun: unexpected args: " + " ".join(args), file=sys.stderr)
    raise SystemExit(2)
"""

class FakeFixture:
    def __init__(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        shutil.copytree(ROOT / "pins", self.root / "pins")
        (self.root / "VERSION").write_text("0.1.0\n", encoding="utf-8")
        (self.root / "userland").mkdir()
        shutil.copy2(ROOT / FRAMEWORK_REL, self.root / FRAMEWORK_REL)
        self.userland_dir = self.root / "userland"
        (self.root / "userland" / "tools").mkdir()
        (self.root / "userland" / "dylib").mkdir()
        (self.root / "userland" / "include").mkdir()
        (self.root / "userland" / "entitlements").mkdir()
        (self.root / "userland" / "tools" / "hello.c").write_text(
            "int main(void) { return 0; }\n", encoding="utf-8"
        )
        (self.root / "userland" / "tools" / "extra.c").write_text(
            "int extra(void) { return 1; }\n", encoding="utf-8"
        )
        (self.root / "userland" / "dylib" / "libhello.c").write_text(
            "int hello(void) { return 0; }\n", encoding="utf-8"
        )
        (self.root / "userland" / "include" / "hello.h").write_text(
            "int hello(void);\n", encoding="utf-8"
        )
        self.entitlements = self.root / "userland" / "entitlements" / "hello.plist"
        self.entitlements.write_text(
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
            '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
            '<plist version="1.0"><dict><key>com.apple.private.hello</key><true/></dict></plist>\n',
            encoding="utf-8",
        )
        self.calls_log = self.root / "fake-calls.jsonl"
        self.tool_dir = self.root / "inputs" / "userland" / "toolchain"
        self.tool_dir.mkdir(parents=True)
        self.clang = self.tool_dir / "clang"
        self.ld64_lld = self.tool_dir / "ld64.lld"
        self.ldid = self.tool_dir / "ldid"
        self._write_tool(self.clang, FAKE_CLANG)
        self._write_tool(self.ld64_lld, FAKE_LD64_LLD)
        self.set_ldid("ok")
        self.sdk = self.root / "inputs" / "userland" / "sdk"
        (self.sdk / "usr" / "include").mkdir(parents=True)
        (self.sdk / "usr" / "lib").mkdir(parents=True)
        (self.sdk / "usr" / "include" / "stdio.h").write_text("int puts(const char *);\n", encoding="utf-8")
        (self.sdk / "usr" / "lib" / "libSystem.tbd").write_text(
            "--- !tapi-tbd\n...\n", encoding="utf-8"
        )
        (self.sdk / "SDKSettings.json").write_text(
            json.dumps({"Version": "18.0", "CanonicalName": "iphoneos18.0"}) + "\n",
            encoding="utf-8",
        )
        self.xcrun = self.tool_dir / "xcrun"
        self.write_xcrun("ok")
        self.config = self.root / "inputs" / "userland" / "toolchain.toml"
        self.write_config()
        self.manifest = self.root / "userland" / "targets.toml"
        self.write_manifest(
            'schema_version = 1\n'
            '[[target]]\n'
            'name = "hello-tool"\n'
            'kind = "executable"\n'
            'sources = ["userland/tools/hello.c", "userland/tools/extra.c"]\n'
            'include_dirs = ["userland/include"]\n'
            'cflags = ["-DHELLO_FIXTURE=1"]\n'
            'entitlements = "userland/entitlements/hello.plist"\n'
            'output = "bin/hello-tool"\n'
            '[[target]]\n'
            'name = "hello-dylib"\n'
            'kind = "dylib"\n'
            'sources = ["userland/dylib/libhello.c"]\n'
            'output = "lib/libhello.dylib"\n'
            'install_name = "@rpath/libhello.dylib"\n'
        )

    def _write_tool(self, path: Path, source: str) -> None:
        path.write_text(source.replace("__LOG__", repr(str(self.calls_log))), encoding="utf-8")
        os.chmod(path, 0o755)

    def set_ldid(self, mode: str) -> None:
        source = FAKE_LDID_TEMPLATE.replace("__LOG__", repr(str(self.calls_log))).replace("__MODE__", repr(mode))
        self.ldid.write_text(source, encoding="utf-8")
        os.chmod(self.ldid, 0o755)

    def write_xcrun(self, mode: str = "ok", sdk_path: Path | None = None) -> None:
        source = (
            FAKE_XCRUN_TEMPLATE.replace("__LOG__", repr(str(self.calls_log)))
            .replace("__MODE__", repr(mode))
            .replace("__SDK__", repr(str(sdk_path or self.sdk)))
            .replace("__REL_SDK__", repr("inputs/userland/sdk"))
            .replace("__CLANG__", repr(str(self.clang)))
            .replace("__LD__", repr(str(self.ld64_lld)))
        )
        self.xcrun.write_text(source, encoding="utf-8")
        os.chmod(self.xcrun, 0o755)

    def write_xcode_config(
        self,
        *,
        xcrun: str = "inputs/userland/toolchain/xcrun",
        ldid: str = "inputs/userland/toolchain/ldid",
    ) -> None:
        lines = [
            "schema_version = 1",
            'mode = "xcode"',
            f'xcrun = "{xcrun}"',
        ]
        if ldid:
            lines.append(f'ldid = "{ldid}"')
        self.config.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def write_config(self, text: str | None = None) -> None:
        if text is None:
            text = (
                "schema_version = 1\n"
                'clang = "inputs/userland/toolchain/clang"\n'
                'ld64_lld = "inputs/userland/toolchain/ld64.lld"\n'
                'ldid = "inputs/userland/toolchain/ldid"\n'
                'sdk_root = "inputs/userland/sdk"\n'
            )
        self.config.write_text(text, encoding="utf-8")

    def write_manifest(self, text: str) -> None:
        self.manifest.write_text(text, encoding="utf-8")

    def clear_calls(self) -> None:
        self.calls_log.unlink(missing_ok=True)

    def calls(self) -> list[list[str]]:
        if not self.calls_log.is_file():
            return []
        return [json.loads(line) for line in self.calls_log.read_text(encoding="utf-8").splitlines() if line]

    def run_framework(self, *args: str, env: dict[str, str] | None = None) -> tuple[int, str, str]:
        cmd = [sys.executable, str(self.root / FRAMEWORK_REL), *args]
        return _run(cmd, env=env)

    def run_check(self, *args: str, env: dict[str, str] | None = None) -> tuple[int, str, str]:
        return self.run_framework("check", "--root", str(self.root), *args, env=env)

    def run_build(
        self,
        output: str,
        *extra: str,
        env: dict[str, str] | None = None,
    ) -> tuple[int, str, str, Path]:
        out = Path(output)
        if not out.is_absolute():
            out = self.root / out
        rc, stdout, stderr = self.run_framework(
            "build",
            "--root",
            str(self.root),
            "--manifest",
            str(self.manifest),
            "--output",
            str(out),
            *extra,
            env=env,
        )
        return rc, stdout, stderr, out

    def run_framework_inprocess(
        self, *args: str, platform: str = "darwin", env: dict[str, str] | None = None
    ) -> tuple[int, str, str]:
        import contextlib
        import importlib.util
        import io

        spec = importlib.util.spec_from_file_location(
            "raphael_userland_framework_test", self.root / FRAMEWORK_REL
        )
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        out = io.StringIO()
        err = io.StringIO()
        old_platform = sys.platform
        old_env = os.environ.copy()
        sys.platform = platform
        if env is not None:
            os.environ.clear()
            os.environ.update(env)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                rc = module.main([*args, "--root", str(self.root)])
        finally:
            sys.platform = old_platform
            os.environ.clear()
            os.environ.update(old_env)
        return rc, out.getvalue(), err.getvalue()

    def run_build_inprocess_darwin(self, output: str) -> tuple[int, str, str, Path]:
        rc, stdout, stderr = self.run_framework_inprocess(
            "build",
            "--manifest",
            str(self.manifest),
            "--output",
            output,
            platform="darwin",
        )
        out = Path(output)
        if not out.is_absolute():
            out = self.root / out
        return rc, stdout, stderr, out

    def cleanup(self) -> None:
        self.tmp.cleanup()


class UserlandToolchainTest(unittest.TestCase):
    def setUp(self) -> None:
        self.fx = FakeFixture()
        self.addCleanup(self.fx.cleanup)

    def _assert_fail_no_output(
        self, rc: int, stdout: str, stderr: str, out: Path, needle: str
    ) -> None:
        self.assertNotEqual(rc, 0, msg=f"stdout={stdout}\nstderr={stderr}")
        self.assertIn(needle, stderr + stdout)
        self.assertFalse(out.exists(), msg=f"failed build must not leave partial output: {out}")

    # -- check / config / toolchain -------------------------------------------

    def test_repository_pins_and_blocker_docs_are_consistent(self) -> None:
        import tomllib

        tooling = tomllib.loads((ROOT / "pins" / "tooling.toml").read_text(encoding="utf-8"))
        userland = tooling["userland_toolchain"]
        self.assertEqual(userland["schema_version"], 1)
        self.assertEqual(userland["status"], "ready")
        self.assertEqual(userland["target_arch"], "arm64e")
        self.assertEqual(userland["target_triple"], "arm64e-apple-ios18.0")
        self.assertEqual(userland["signing_flags"], ["-Cadhoc"])
        self.assertFalse(userland["prebuilt_target_binaries_allowed"])
        self.assertTrue(userland["sdk_private_input"])
        self.assertIn("iphoneos-sdk", userland["sdk_input_id"])
        self.assertEqual(userland["macos_runner"], "macos-15-intel")
        self.assertEqual(userland["macos_runner_mode"], "xcode-iphoneos-sdk")
        self.assertEqual(userland["macos_runner_linker"], "xcode-ld")
        self.assertEqual(userland["macos_runner_ldid_asset"], "macosx_x86_64")
        macos_ldid = tooling["ldid"]["macosx_x86_64"]
        self.assertEqual(
            macos_ldid["sha256"],
            "d15baf446b7908b202210f3d852e8ba794c6fba4d7f83fe55f9db89b2a2ff9f6",
        )
        self.assertEqual(macos_ldid["size"], 3234544)
        self.assertEqual(macos_ldid["platform"], "macosx-x86_64")
        self.assertEqual(macos_ldid["license"], "AGPL-3.0")
        llvm = tomllib.loads((ROOT / "pins" / "gpu-userland.toml").read_text(encoding="utf-8"))["llvm"]
        self.assertEqual(
            llvm["release_sha256"],
            "a8b141cbfa13f50d84ce545899bd311aaa60d59dfbf7f3a0cf84f25badc1544d",
        )
        self.assertEqual(
            llvm["clang_release_sha256"],
            "03c3be44ff8e602213222fb99645c239965623d2bf2a6e4d210249520112377e",
        )
        self.assertEqual(
            llvm["lld_release_sha256"],
            "8d125e7513735c57adbdd1bbce59ff2d5844c2bf64a00ff94fe1c04b941ca2b2",
        )
        for rel in (
            "userland/README.md",
            "userland/TOOLCHAIN.md",
            "docs/STATUS.md",
            "docs/HOST-SETUP.md",
            "userland/build_framework.py",
        ):
            self.assertTrue((ROOT / rel).is_file(), msg=f"missing {rel}")
        blocker = (ROOT / "userland" / "TOOLCHAIN.md").read_text(encoding="utf-8")
        for marker in (
            "方案 B",
            "iPhoneOS SDK",
            "inputs/userland/toolchain.toml",
            "ldid -Cadhoc",
            "T-M2-02",
            "T-M2-11",
            "T-M2-12",
            "T-M2-19",
            "libSystem.tbd",
            "方案 A",
            "macos-15-intel",
            "ldid_macosx_x86_64",
            "xcrun --sdk iphoneos --show-sdk-path",
        ):
            self.assertIn(marker, blocker)
        status = (ROOT / "docs" / "STATUS.md").read_text(encoding="utf-8")
        self.assertIn("T-M2-10", status)
        self.assertIn("T-M2-19", status)
        host = (ROOT / "docs" / "HOST-SETUP.md").read_text(encoding="utf-8")
        self.assertIn("userland", host)
        self.assertIn("iPhoneOS SDK", host)
        self.assertIn("--xcode-sdk", host)

    def test_check_passes_with_fake_toolchain_without_running_tools(self) -> None:
        poison = self.fx.root / "poison"
        poison.mkdir()
        marker = self.fx.root / "poison-called"
        for name in ("clang", "ld64.lld", "ldid"):
            tool = poison / name
            tool.write_text(f"#!/bin/sh\ntouch {marker}\nexit 99\n", encoding="utf-8")
            os.chmod(tool, 0o755)
        env = {**os.environ, "PATH": f"{poison}:{os.environ.get('PATH', '')}"}
        rc, stdout, stderr = _run(
            [sys.executable, str(TOOLS_BUILD), "userland", "--root", str(self.fx.root), "--check"],
            env=env,
        )
        self.assertEqual(rc, 0, msg=f"stdout={stdout}\nstderr={stderr}")
        self.assertIn("userland check: OK", stdout)
        self.assertFalse(marker.exists(), "check must not execute toolchain tools")
        self.assertEqual(self.fx.calls(), [])

    def test_missing_config_and_partial_config_aggregate_failures(self) -> None:
        self.fx.config.unlink()
        rc, stdout, stderr = _run(
            [sys.executable, str(TOOLS_BUILD), "userland", "--root", str(self.fx.root), "--check"]
        )
        self.assertEqual(rc, 1, msg=f"stdout={stdout}\nstderr={stderr}")
        self.assertIn("toolchain config not found", stderr)
        self.assertIn("missing sdk_root", stderr)
        self.assertIn("missing clang", stderr)
        self.assertIn("missing ld64_lld", stderr)
        self.assertIn("missing ldid", stderr)

        self.fx.write_config('schema_version = 1\nclang = "inputs/userland/toolchain/clang"\n')
        rc, stdout, stderr = self.fx.run_check()
        self.assertEqual(rc, 1)
        for needle in ("missing ld64_lld", "missing ldid", "missing sdk_root"):
            self.assertIn(needle, stderr)

        self.fx.write_config("schema_version = 2\nunknown = 1\n")
        rc, stdout, stderr = self.fx.run_check()
        self.assertEqual(rc, 1)
        self.assertIn("schema_version must be 1", stderr)
        self.assertIn("unknown key", stderr)

    def test_config_tool_and_sdk_paths_must_be_gitignored_or_external(self) -> None:
        local_cfg = self.fx.root / "userland" / "local-toolchain.toml"
        local_cfg.write_text(self.fx.config.read_text(encoding="utf-8"), encoding="utf-8")
        rc, _stdout, stderr = self.fx.run_check("--toolchain-config", "userland/local-toolchain.toml")
        self.assertEqual(rc, 1)
        self.assertIn("toolchain config must live under gitignored inputs/", stderr)

        tracked_tool = self.fx.root / "userland" / "fake-clang"
        tracked_tool.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        os.chmod(tracked_tool, 0o755)
        rc, _stdout, stderr = self.fx.run_check("--clang", "userland/fake-clang")
        self.assertEqual(rc, 1)
        self.assertIn("clang must be under gitignored inputs/", stderr)

        tracked_sdk = self.fx.root / "userland" / "fake-sdk"
        shutil.copytree(self.fx.sdk, tracked_sdk)
        rc, _stdout, stderr = self.fx.run_check("--sdk-root", "userland/fake-sdk")
        self.assertEqual(rc, 1)
        self.assertIn("sdk_root must live under gitignored inputs/", stderr)

    def test_bad_sdk_variants_fail(self) -> None:
        bad_cases = (
            ("missing-json", None, None, "missing SDKSettings.json"),
            (
                "bad-json",
                "{not-json",
                None,
                "not valid JSON",
            ),
            (
                "macosx",
                json.dumps({"Version": "18.0", "CanonicalName": "macosx18.0"}),
                None,
                "not an iPhoneOS device SDK",
            ),
            (
                "simulator",
                json.dumps({"Version": "18.0", "CanonicalName": "iphonesimulator18.0"}),
                None,
                "not an iPhoneOS device SDK",
            ),
            (
                "bad-version",
                json.dumps({"Version": "x", "CanonicalName": "iphoneos18.0"}),
                None,
                "invalid Version",
            ),
            (
                "missing-libsystem",
                json.dumps({"Version": "18.0", "CanonicalName": "iphoneos18.0"}),
                "libsystem",
                "missing usr/lib/libSystem.tbd",
            ),
            (
                "missing-include",
                json.dumps({"Version": "18.0", "CanonicalName": "iphoneos18.0"}),
                "include",
                "missing usr/include",
            ),
        )
        for name, settings_text, omit, needle in bad_cases:
            with self.subTest(name=name):
                sdk = self.fx.root / "inputs" / "userland" / f"bad-sdk-{name}"
                shutil.copytree(self.fx.sdk, sdk)
                if settings_text is None:
                    (sdk / "SDKSettings.json").unlink()
                else:
                    (sdk / "SDKSettings.json").write_text(settings_text, encoding="utf-8")
                if omit == "libsystem":
                    (sdk / "usr" / "lib" / "libSystem.tbd").unlink()
                if omit == "include":
                    shutil.rmtree(sdk / "usr" / "include")
                rc, _stdout, stderr = self.fx.run_check("--sdk-root", f"inputs/userland/bad-sdk-{name}")
                self.assertEqual(rc, 1, msg=f"stdout={_stdout}\nstderr={stderr}")
                self.assertIn(needle, stderr)

    def test_cli_env_config_precedence(self) -> None:
        rc, _out, stderr = self.fx.run_check("--clang", "inputs/userland/nonexistent-clang")
        self.assertEqual(rc, 1)
        self.assertIn("clang executable not found", stderr)

        env = {**os.environ, "RAPHAEL_USERLAND_LDID": "inputs/userland/nonexistent-ldid"}
        rc, _out, stderr = self.fx.run_check(env=env)
        self.assertEqual(rc, 1)
        self.assertIn("ldid executable not found", stderr)

        # CLI is higher priority than the env/config: point to a valid tool copy.
        rc, _out, stderr = self.fx.run_check("--ldid", "inputs/userland/toolchain/ldid", env=env)
        self.assertEqual(rc, 0, msg=stderr)

    def test_bad_pins_fail_framework(self) -> None:
        pin_path = self.fx.root / "pins" / "tooling.toml"
        original = pin_path.read_text(encoding="utf-8")
        mutations = (
            (
                'signing_flags = ["-Cadhoc"]',
                'signing_flags = ["-S"]',
                "signing_flags must be exactly ['-Cadhoc']",
            ),
            (
                'compiler_pin = "pins/gpu-userland.toml [llvm]"',
                'compiler_pin = "pins/gpu-userland.toml [missing]"',
                "references missing table [missing]",
            ),
        )
        for old, new, needle in mutations:
            with self.subTest(old=old):
                pin_path.write_text(original.replace(old, new, 1), encoding="utf-8")
                rc, _stdout, stderr = self.fx.run_check()
                self.assertEqual(rc, 1)
                self.assertIn(needle, stderr)
                rc, _stdout, stderr, out = self.fx.run_build("artifacts/bad-pin")
                self.assertEqual(rc, 1)
                self.assertIn(needle, stderr)
                self.assertFalse(out.exists())
        pin_path.write_text(original, encoding="utf-8")

        # Missing toolchain pin table entirely.
        pin_path.write_text(original.replace("[userland_toolchain]", "[renamed]"), encoding="utf-8")
        rc, _stdout, stderr = self.fx.run_check()
        self.assertEqual(rc, 1)
        self.assertIn("missing table [userland_toolchain]", stderr)
        pin_path.write_text(original, encoding="utf-8")

        # Bad LLVM release hash in the referenced pin.
        gpu_pin = self.fx.root / "pins" / "gpu-userland.toml"
        gpu_original = gpu_pin.read_text(encoding="utf-8")
        gpu_pin.write_text(gpu_original.replace('release_sha256 = "', 'release_sha256 = "bad', 1), encoding="utf-8")
        rc, _stdout, stderr = self.fx.run_check()
        self.assertEqual(rc, 1)
        self.assertIn("release_sha256 must be a 64-char lowercase hex sha256", stderr)
        gpu_pin.write_text(gpu_original, encoding="utf-8")

    # -- build / determinism / signing ----------------------------------------

    def test_build_executable_and_dylib_deterministic_with_fake_toolchain(self) -> None:
        poison = self.fx.root / "poison"
        poison.mkdir()
        marker = self.fx.root / "poison-called"
        for name in ("clang", "ld64.lld", "ldid"):
            tool = poison / name
            tool.write_text(f"#!/bin/sh\ntouch {marker}\nexit 99\n", encoding="utf-8")
            os.chmod(tool, 0o755)
        env = {**os.environ, "PATH": f"{poison}:{os.environ.get('PATH', '')}"}
        self.fx.clear_calls()
        rc1, stdout1, stderr1, out1 = self.fx.run_build("artifacts/out1", env=env)
        self.assertEqual(rc1, 0, msg=f"stdout={stdout1}\nstderr={stderr1}")
        first_calls = self.fx.calls()
        self.fx.clear_calls()
        rc2, stdout2, stderr2, out2 = self.fx.run_build("artifacts/out2", env=env)
        self.assertEqual(rc2, 0, msg=f"stdout={stdout2}\nstderr={stderr2}")
        second_calls = self.fx.calls()
        self.assertFalse(marker.exists(), "poisoned PATH tool must never be invoked")

        for rel in ("manifest.json", "bin/hello-tool", "lib/libhello.dylib"):
            self.assertEqual(_sha256_file(out1 / rel), _sha256_file(out2 / rel), msg=rel)
        self.assertEqual(sorted(p.relative_to(out1).as_posix() for p in out1.rglob("*") if p.is_file()),
                         ["bin/hello-tool", "lib/libhello.dylib", "manifest.json"])
        self.assertFalse((out1 / ".obj").exists())

        manifest = json.loads((out1 / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema_version"], 1)
        self.assertEqual(manifest["project_version"], "0.1.0")
        self.assertEqual(manifest["target"]["triple"], "arm64e-apple-ios18.0")
        self.assertEqual(manifest["target"]["arch"], "arm64e")
        self.assertEqual(manifest["target"]["sdk"], {"canonical_name": "iphoneos18.0", "version": "18.0"})
        self.assertEqual(manifest["toolchain"]["mode"], "explicit")
        self.assertEqual(manifest["toolchain"]["linker"], "ld64.lld")
        self.assertIsNone(manifest["toolchain"]["xcrun_sha256"])
        self.assertEqual(manifest["pins"]["tooling_sha256"], _sha256_file(self.fx.root / "pins" / "tooling.toml"))
        self.assertEqual(manifest["pins"]["gpu_userland_sha256"], _sha256_file(self.fx.root / "pins" / "gpu-userland.toml"))
        self.assertEqual(manifest["toolchain"]["compiler_sha256"], _sha256_file(self.fx.clang))
        self.assertEqual(manifest["toolchain"]["linker_sha256"], _sha256_file(self.fx.ld64_lld))
        self.assertEqual(manifest["toolchain"]["signer_sha256"], _sha256_file(self.fx.ldid))
        self.assertEqual([t["name"] for t in manifest["targets"]], ["hello-dylib", "hello-tool"])
        by_name = {t["name"]: t for t in manifest["targets"]}
        exe = by_name["hello-tool"]
        self.assertEqual(exe["kind"], "executable")
        self.assertEqual(exe["output"], "bin/hello-tool")
        self.assertEqual(exe["size"], (out1 / "bin/hello-tool").stat().st_size)
        self.assertEqual(exe["sha256"], _sha256_file(out1 / "bin/hello-tool"))
        self.assertIsNone(exe["install_name"])
        self.assertEqual([s["path"] for s in exe["sources"]], ["userland/tools/hello.c", "userland/tools/extra.c"])
        self.assertEqual(exe["entitlements"]["path"], "userland/entitlements/hello.plist")
        self.assertEqual(exe["entitlements"]["sha256"], _sha256_file(self.fx.entitlements))
        self.assertEqual(exe["signature"]["flags"], ["-Cadhoc"])
        self.assertEqual(exe["signature"]["type"], "ldid-adhoc")
        self.assertNotEqual(exe["signature"]["unsigned_sha256"], exe["signature"]["signed_sha256"])
        exe_sig = exe["signature"]["code_signature"]
        self.assertEqual(exe_sig["dataoff"] + exe_sig["datasize"], exe["size"])
        self.assertEqual(exe_sig["code_directory_flags"], 2)
        self.assertTrue(exe_sig["adhoc"])
        self.assertEqual(exe_sig["embedded_entitlements_sha256"], _sha256_file(self.fx.entitlements))
        self.assertEqual(exe["macho"]["cputype"], 0x0100000C)
        self.assertEqual(exe["macho"]["cpusubtype"], 2)
        self.assertEqual(exe["macho"]["filetype"], 2)
        dylib = by_name["hello-dylib"]
        self.assertEqual(dylib["kind"], "dylib")
        self.assertEqual(dylib["install_name"], "@rpath/libhello.dylib")
        self.assertIsNone(dylib["entitlements"])
        self.assertNotEqual(dylib["signature"]["unsigned_sha256"], dylib["signature"]["signed_sha256"])
        self.assertEqual(dylib["signature"]["code_signature"]["code_directory_flags"], 2)
        self.assertIsNone(dylib["signature"]["code_signature"]["embedded_entitlements_sha256"])
        self.assertEqual(dylib["macho"]["filetype"], 6)

        # Tool invocation shape: explicit paths, C sources relative to repo,
        # -Cadhoc, attached -Sentitlements for entitlements target, bare -S otherwise.
        self.assertEqual(
            [c[0] for c in first_calls],
            ["clang", "ld64.lld", "ldid", "clang", "clang", "ld64.lld", "ldid"],
        )
        def _normalize(calls: list[list[str]]) -> list[list[str]]:
            return [
                [re.sub(r"\.raphael-userland-[A-Za-z0-9_]+", ".raphael-userland-X", arg) for arg in call]
                for call in calls
            ]

        self.assertEqual(
            _normalize(first_calls),
            _normalize(second_calls),
            msg="tool invocation must be deterministic apart from the staging directory name",
        )
        clang_calls = [c for c in first_calls if c[0] == "clang"]
        self.assertTrue(all("--target=arm64e-apple-ios18.0" in c for c in clang_calls))
        self.assertTrue(all("-isysroot" in c for c in clang_calls))
        self.assertTrue(all("-miphoneos-version-min=18.0" in c for c in clang_calls))
        exe_clang_calls = [c for c in clang_calls if "userland/tools/hello.c" in c]
        self.assertEqual(len(exe_clang_calls), 1)
        self.assertIn("-Iuserland/include", exe_clang_calls[0])
        self.assertIn("-DHELLO_FIXTURE=1", exe_clang_calls[0])
        self.assertTrue(any("userland/dylib/libhello.c" in c for c in clang_calls))
        ld_calls = [c for c in first_calls if c[0] == "ld64.lld"]
        self.assertTrue(any("-dylib" in c and "-install_name" in c and "@rpath/libhello.dylib" in c for c in ld_calls))
        self.assertTrue(any("-e" in c and "_main" in c for c in ld_calls))
        ldid_calls = [c for c in first_calls if c[0] == "ldid"]
        exe_ldid = [c for c in ldid_calls if "bin/hello-tool" in c[-1]][0]
        self.assertIn("-Cadhoc", exe_ldid)
        self.assertTrue(any(a.startswith("-S") and a.endswith("hello.plist") for a in exe_ldid))
        self.assertNotIn("-S", exe_ldid, "entitlements path must be attached to -S, not separate")
        dylib_ldid = [c for c in ldid_calls if "lib/libhello.dylib" in c[-1]][0]
        self.assertIn("-Cadhoc", dylib_ldid)
        self.assertEqual(dylib_ldid[dylib_ldid.index("-Cadhoc") + 1], "-S")

    def test_ldid_failure_bad_signature_and_other_tool_failures(self) -> None:
        rc, stdout, stderr, out = self.fx.run_build("artifacts/keep")
        self.assertEqual(rc, 0, msg=f"stdout={stdout}\nstderr={stderr}")
        keep_hashes = {
            rel: _sha256_file(out / rel) for rel in ("manifest.json", "bin/hello-tool", "lib/libhello.dylib")
        }

        for mode, needle in (
            ("fail", "ldid failed"),
            ("noop", "no valid LC_CODE_SIGNATURE"),
            ("truncate", "Mach-O"),
            ("bad-range", "LC_CODE_SIGNATURE range is outside the file"),
            ("bad-flags", "CS_ADHOC"),
            ("no-entitlements", "no embedded entitlements slot"),
            ("wrong-entitlements", "do not match"),
            ("extra-entitlements", "unexpected embedded entitlements"),
            ("bad-superblob", "superblob magic"),
        ):
            with self.subTest(mode=mode):
                self.fx.set_ldid(mode)
                rc, stdout, stderr, failed = self.fx.run_build(f"artifacts/fail-{mode}")
                self._assert_fail_no_output(rc, stdout, stderr, failed, needle)
        self.fx.set_ldid("ok")

        # Rebuild failure against existing output must keep the previous complete output.
        self.fx.set_ldid("fail")
        rc, stdout, stderr, _ = self.fx.run_build("artifacts/keep")
        self.assertEqual(rc, 1)
        self.assertIn("ldid failed", stderr)
        for rel, digest in keep_hashes.items():
            self.assertEqual(_sha256_file(self.fx.root / "artifacts" / "keep" / rel), digest, msg=rel)
        self.fx.set_ldid("ok")

        # clang failure leaves no output.
        self.fx.clang.write_text("#!/bin/sh\necho fake-clang-boom >&2\nexit 9\n", encoding="utf-8")
        os.chmod(self.fx.clang, 0o755)
        rc, stdout, stderr, failed = self.fx.run_build("artifacts/fail-clang")
        self._assert_fail_no_output(rc, stdout, stderr, failed, "clang failed")
        self.fx._write_tool(self.fx.clang, FAKE_CLANG)

        # ld64.lld failure leaves no output.
        self.fx.ld64_lld.write_text("#!/bin/sh\necho fake-ld-boom >&2\nexit 8\n", encoding="utf-8")
        os.chmod(self.fx.ld64_lld, 0o755)
        rc, stdout, stderr, failed = self.fx.run_build("artifacts/fail-ld")
        self._assert_fail_no_output(rc, stdout, stderr, failed, "ld64.lld failed")
        self.fx._write_tool(self.fx.ld64_lld, FAKE_LD64_LLD)

    def test_mutation_skipping_signature_guard_is_accepted(self) -> None:
        framework = self.fx.root / FRAMEWORK_REL
        original = framework.read_text(encoding="utf-8")
        anchor = "            if signature is None:\n"
        self.assertEqual(original.count(anchor), 1)
        framework.write_text(original.replace(anchor, "            if False:\n", 1), encoding="utf-8")
        self.fx.set_ldid("noop")
        rc, stdout, stderr, out = self.fx.run_build("artifacts/mutant")
        self.assertEqual(rc, 0, msg=f"mutant unexpectedly failed: stdout={stdout}\nstderr={stderr}")
        manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["targets"][0]["signature"]["unsigned_sha256"], manifest["targets"][0]["signature"]["signed_sha256"])
        framework.write_text(original, encoding="utf-8")
        self.fx.set_ldid("ok")
        rc, stdout, stderr, out = self.fx.run_build("artifacts/original")
        self.assertEqual(rc, 0, msg=f"stdout={stdout}\nstderr={stderr}")

    # -- manifest and input validation ---------------------------------------

    def test_missing_sources_and_bad_inputs_fail_before_tools(self) -> None:
        base = (
            "schema_version = 1\n"
            "[[target]]\n"
            'name = "bad"\n'
            'kind = "executable"\n'
        )
        cases = (
            ("missing-source", base + 'sources = ["userland/tools/missing.c"]\noutput = "bin/a"\n', "tracked source file"),
            ("prebuilt-obj", base + 'sources = ["userland/tools/hello.o"]\noutput = "bin/a"\n', "prebuilt binaries"),
            ("prebuilt-dylib", base + 'sources = ["userland/tools/hello.dylib"]\noutput = "bin/a"\n', "prebuilt binaries"),
            ("private-source", base + 'sources = ["inputs/private.c"]\noutput = "bin/a"\n', "prebuilt binaries"),
            ("traversal-source", base + 'sources = ["../outside.c"]\noutput = "bin/a"\n', "prebuilt binaries"),
            ("absolute-source", base + 'sources = ["/etc/hosts"]\noutput = "bin/a"\n', "prebuilt binaries"),
        )
        for name, text, needle in cases:
            with self.subTest(case=name):
                manifest = self.fx.root / "userland" / f"bad-{name}.toml"
                manifest.write_text(text, encoding="utf-8")
                self.fx.clear_calls()
                rc, stdout, stderr = self.fx.run_framework(
                    "build",
                    "--root",
                    str(self.fx.root),
                    "--manifest",
                    str(manifest),
                    "--output",
                    str(self.fx.root / "artifacts" / f"fail-{name}"),
                )
                self._assert_fail_no_output(
                    rc, stdout, stderr, self.fx.root / "artifacts" / f"fail-{name}", needle
                )
                self.assertEqual(self.fx.calls(), [])

        # Entitlements failures (empty dict, malformed XML, non-dict root).
        for name, content, needle in (
            ("empty", "<plist version=\"1.0\"><dict/></plist>", "non-empty dictionary"),
            ("malformed", "<plist><dict>", "not a valid plist"),
            ("list-root", "<plist version=\"1.0\"><array/></plist>", "non-empty dictionary"),
        ):
            with self.subTest(entitlements=name):
                ents = self.fx.root / "userland" / "entitlements" / f"{name}.plist"
                ents.write_text(content, encoding="utf-8")
                manifest = self.fx.root / "userland" / f"bad-ent-{name}.toml"
                manifest.write_text(
                    base
                    + 'sources = ["userland/tools/hello.c"]\n'
                    + f'entitlements = "userland/entitlements/{name}.plist"\n'
                    + 'output = "bin/a"\n',
                    encoding="utf-8",
                )
                rc, stdout, stderr = self.fx.run_framework(
                    "build",
                    "--root",
                    str(self.fx.root),
                    "--manifest",
                    str(manifest),
                    "--output",
                    str(self.fx.root / "artifacts" / f"fail-ent-{name}"),
                )
                self._assert_fail_no_output(
                    rc, stdout, stderr, self.fx.root / "artifacts" / f"fail-ent-{name}", needle
                )

    def test_invalid_manifest_schemas_and_flags_rejected(self) -> None:
        header = 'schema_version = 1\n'
        target = (
            '[[target]]\nname = "bad"\nkind = "executable"\n'
            'sources = ["userland/tools/hello.c"]\noutput = "bin/a"\n'
        )
        cases = (
            ("schema-version", "schema_version = 2\n" + target, "schema_version must be 1"),
            ("empty-targets", "schema_version = 1\n", "non-empty array of tables"),
            ("unknown-top", header + "extra = 1\n" + target, "unknown top-level key"),
            ("unknown-target", header + target + 'bogus = "x"\n', "unknown key"),
            ("duplicate-name", header + target + target.replace('output = "bin/a"', 'output = "bin/b"'), "duplicate target name"),
            ("duplicate-output", header + target + target.replace('name = "bad"', 'name = "bad2"'), "duplicate output path"),
            ("output-traversal", header + target.replace('output = "bin/a"', 'output = "../escape"'), "safe relative path"),
            ("output-absolute", header + target.replace('output = "bin/a"', 'output = "/bin/a"'), "safe relative path"),
            ("dylib-no-install-name", header + target.replace('kind = "executable"', 'kind = "dylib"').replace('output = "bin/a"', 'output = "lib/liba.dylib"'), "install_name is required"),
            ("dylib-wrong-suffix", header + target.replace('kind = "executable"', 'kind = "dylib"') + 'install_name = "@rpath/a.dylib"\n', "must end with .dylib"),
            ("exe-install-name", header + target + 'install_name = "@rpath/a.dylib"\n', "only valid for dylib"),
            ("bad-install-name", header + target.replace('kind = "executable"', 'kind = "dylib"').replace('output = "bin/a"', 'output = "lib/a.dylib"') + 'install_name = "@rpath/../a.dylib"\n', "valid install name"),
            ("cflag-override", header + target + 'cflags = ["-o"]\n', "must not override framework-controlled flag"),
            ("ldflag-override", header + target + 'ldflags = ["-arch"]\n', "must not override framework-controlled flag"),
            ("empty-sources", header + target.replace('sources = ["userland/tools/hello.c"]\n', 'sources = []\n'), "sources must be a non-empty list"),
        )
        for name, text, needle in cases:
            with self.subTest(case=name):
                manifest = self.fx.root / "userland" / f"schema-{name}.toml"
                manifest.write_text(text, encoding="utf-8")
                out = self.fx.root / "artifacts" / f"schema-{name}"
                rc, stdout, stderr = self.fx.run_framework(
                    "build", "--root", str(self.fx.root), "--manifest", str(manifest), "--output", str(out)
                )
                self._assert_fail_no_output(rc, stdout, stderr, out, needle)

        # Output inside tracked repository paths is rejected.
        rc, stdout, stderr, out = self.fx.run_build("userland/out")
        self._assert_fail_no_output(rc, stdout, stderr, self.fx.root / "userland" / "out", "output must be under gitignored artifacts/")

    # -- tools/build userland CLI --------------------------------------------

    def test_tools_build_userland_cli_and_defaults(self) -> None:
        rc, stdout, stderr = _run([sys.executable, str(TOOLS_BUILD), "userland", "--help"])
        self.assertEqual(rc, 0, msg=stderr)
        flat = " ".join(stdout.split())
        for marker in ("--check", "--manifest", "--toolchain-config", "--sdk-root", "artifacts/userland"):
            self.assertIn(marker, flat)

        direct_out = self.fx.root / "artifacts" / "direct"
        rc, stdout, stderr = self.fx.run_framework(
            "build",
            "--root",
            str(self.fx.root),
            "--manifest",
            str(self.fx.manifest),
            "--output",
            str(direct_out),
        )
        self.assertEqual(rc, 0, msg=f"stdout={stdout}\nstderr={stderr}")
        rc, stdout, stderr = _run(
            [
                sys.executable,
                str(TOOLS_BUILD),
                "userland",
                "--root",
                str(self.fx.root),
                "--output",
                "artifacts/via-tool",
            ]
        )
        self.assertEqual(rc, 0, msg=f"stdout={stdout}\nstderr={stderr}")
        self.assertIn("==> userland 0.1.0", stdout)
        self.assertIn("userland build: OK (2 target(s))", stdout)
        via_tool = self.fx.root / "artifacts" / "via-tool"
        for rel in ("manifest.json", "bin/hello-tool", "lib/libhello.dylib"):
            self.assertEqual(_sha256_file(direct_out / rel), _sha256_file(via_tool / rel), msg=rel)

        # Default output path is artifacts/userland/<version>.
        self.fx.manifest.unlink()
        rc, stdout, stderr = _run(
            [sys.executable, str(TOOLS_BUILD), "userland", "--root", str(self.fx.root)]
        )
        self.assertEqual(rc, 1)
        self.assertIn("target manifest not found", stderr)
        self.assertFalse((self.fx.root / "artifacts" / "userland" / "0.1.0").exists())

        self.fx.write_manifest(
            'schema_version = 1\n'
            '[[target]]\n'
            'name = "hello-tool"\n'
            'kind = "executable"\n'
            'sources = ["userland/tools/hello.c"]\n'
            'output = "bin/hello-tool"\n'
        )
        rc, stdout, stderr = _run(
            [sys.executable, str(TOOLS_BUILD), "userland", "--root", str(self.fx.root), "--version", "0.2.0"]
        )
        self.assertEqual(rc, 0, msg=f"stdout={stdout}\nstderr={stderr}")
        default_out = self.fx.root / "artifacts" / "userland" / "0.2.0"
        self.assertTrue((default_out / "manifest.json").is_file())
        manifest = json.loads((default_out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["project_version"], "0.2.0")

    # -- plan B macOS CI xcode SDK mode --------------------------------------

    def test_xcode_mode_requires_macos_and_rejects_conflicting_explicit_args(self) -> None:
        self.fx.write_xcrun("ok")
        self.fx.write_xcode_config()
        self.fx.clear_calls()
        rc, stdout, stderr = self.fx.run_framework_inprocess("check", platform="linux")
        self.assertEqual(rc, 1, msg=f"stdout={stdout}\nstderr={stderr}")
        self.assertIn("requires a macOS (darwin) host", stderr)
        self.assertEqual(self.fx.calls(), [], "non-macOS xcode mode must not invoke xcrun")

        self.fx.write_config()  # explicit clang/ld64_lld/sdk_root
        rc, stdout, stderr = self.fx.run_check(
            "--xcode-sdk", "--ldid", "inputs/userland/toolchain/ldid"
        )
        self.assertEqual(rc, 1)
        self.assertIn("do not also set clang", stderr)
        self.assertIn("do not also set ld64_lld", stderr)
        self.assertIn("do not also set sdk_root", stderr)

        self.fx.write_xcode_config()
        rc, stdout, stderr = self.fx.run_check("--clang", "inputs/userland/toolchain/clang")
        self.assertEqual(rc, 1)
        self.assertIn("do not also set clang", stderr)

        self.fx.write_config()
        rc, stdout, stderr = self.fx.run_check("--xcrun", "inputs/userland/toolchain/xcrun")
        # In explicit mode xcrun is rejected (no xcode mode selected).
        self.assertEqual(rc, 1)
        self.assertIn("xcrun is only valid in xcode SDK mode", stderr)

        # CLI --xcode-sdk works without any toolchain config file.
        self.fx.config.unlink()
        rc, stdout, stderr = self.fx.run_framework_inprocess(
            "check",
            "--xcode-sdk",
            "--xcrun",
            "inputs/userland/toolchain/xcrun",
            "--ldid",
            "inputs/userland/toolchain/ldid",
            platform="darwin",
        )
        self.assertEqual(rc, 0, msg=f"stdout={stdout}\nstderr={stderr}")
        self.assertIn("userland check: OK", stdout)

    def test_xcode_mode_resolves_via_xcrun_and_builds_deterministically(self) -> None:
        self.fx.write_xcrun("ok")
        self.fx.write_xcode_config()
        self.fx.clear_calls()
        rc, stdout, stderr = self.fx.run_framework_inprocess("check", platform="darwin")
        self.assertEqual(rc, 0, msg=f"stdout={stdout}\nstderr={stderr}")
        calls = self.fx.calls()
        self.assertEqual(calls[0], ["xcrun", "--sdk", "iphoneos", "--show-sdk-path"])
        self.assertEqual(calls[1], ["xcrun", "--sdk", "iphoneos", "--find", "clang"])
        self.assertEqual(calls[2], ["xcrun", "--sdk", "iphoneos", "--find", "ld"])
        self.assertEqual(len(calls), 3, "check must not compile/link/sign")

        self.fx.clear_calls()
        rc1, stdout1, stderr1 = self.fx.run_framework_inprocess(
            "build",
            "--manifest",
            str(self.fx.manifest),
            "--output",
            "artifacts/xcode-out1",
            platform="darwin",
        )
        self.assertEqual(rc1, 0, msg=f"stdout={stdout1}\nstderr={stderr1}")
        first_calls = self.fx.calls()
        self.fx.clear_calls()
        rc2, stdout2, stderr2 = self.fx.run_framework_inprocess(
            "build",
            "--manifest",
            str(self.fx.manifest),
            "--output",
            "artifacts/xcode-out2",
            platform="darwin",
        )
        self.assertEqual(rc2, 0, msg=f"stdout={stdout2}\nstderr={stderr2}")
        for rel in ("manifest.json", "bin/hello-tool", "lib/libhello.dylib"):
            self.assertEqual(
                _sha256_file(self.fx.root / "artifacts" / "xcode-out1" / rel),
                _sha256_file(self.fx.root / "artifacts" / "xcode-out2" / rel),
                msg=rel,
            )
        xcrun_calls = [c for c in first_calls if c[0] == "xcrun"]
        self.assertEqual(
            xcrun_calls,
            [
                ["xcrun", "--sdk", "iphoneos", "--show-sdk-path"],
                ["xcrun", "--sdk", "iphoneos", "--find", "clang"],
                ["xcrun", "--sdk", "iphoneos", "--find", "ld"],
            ],
        )
        clang_calls = [c for c in first_calls if c[0] == "clang"]
        self.assertTrue(clang_calls)
        for call in clang_calls:
            self.assertIn("--target=arm64e-apple-ios18.0", call)
            self.assertIn("-miphoneos-version-min=18.0", call)
            self.assertIn(str(self.fx.sdk.resolve()), call)
        ld_calls = [c for c in first_calls if c[0] == "ld64.lld"]
        self.assertTrue(ld_calls)
        for call in ld_calls:
            self.assertIn("-arch", call)
            self.assertEqual(call[call.index("-arch") + 1], "arm64e")
            self.assertIn("-platform_version", call)
            self.assertEqual(call[call.index("-platform_version") + 1 : call.index("-platform_version") + 4], ["ios", "18.0", "18.0"])
            self.assertIn("-syslibroot", call)
            self.assertIn("-lSystem", call)
        ldid_calls = [c for c in first_calls if c[0] == "ldid"]
        self.assertEqual(len(ldid_calls), 2)
        self.assertTrue(all("-Cadhoc" in c for c in ldid_calls))

        out1 = self.fx.root / "artifacts" / "xcode-out1"
        manifest = json.loads((out1 / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["toolchain"]["mode"], "xcode")
        self.assertEqual(manifest["toolchain"]["linker"], "xcode-ld")
        self.assertEqual(manifest["toolchain"]["xcrun_sha256"], _sha256_file(self.fx.xcrun))
        self.assertEqual(manifest["toolchain"]["compiler_sha256"], _sha256_file(self.fx.clang))
        self.assertEqual(manifest["toolchain"]["linker_sha256"], _sha256_file(self.fx.ld64_lld))
        self.assertEqual(manifest["toolchain"]["signer_sha256"], _sha256_file(self.fx.ldid))
        exe = {t["name"]: t for t in manifest["targets"]}["hello-tool"]
        self.assertEqual(exe["signature"]["code_signature"]["code_directory_flags"], 2)
        self.assertTrue(exe["signature"]["code_signature"]["adhoc"])

        rc, stdout, stderr = self.fx.run_framework_inprocess(
            "verify", "--output", "artifacts/xcode-out1", platform="darwin"
        )
        self.assertEqual(rc, 0, msg=f"stdout={stdout}\nstderr={stderr}")
        self.assertIn("userland verify: OK (2 target(s))", stdout)

    def test_xcode_mode_missing_or_broken_sdk_and_tools_fail_without_output(self) -> None:
        self.fx.write_xcode_config()
        cases = (
            ("fail-sdk", "xcrun --show-sdk-path failed"),
            ("fail-clang", "xcrun --find clang failed"),
            ("fail-ld", "xcrun --find ld failed"),
            ("relative-sdk", "non-absolute SDK path"),
        )
        for mode, needle in cases:
            with self.subTest(mode=mode):
                self.fx.write_xcrun(mode)
                self.fx.clear_calls()
                rc, stdout, stderr, out = self.fx.run_build_inprocess_darwin(
                    "artifacts/fail-"+mode
                )
                self._assert_fail_no_output(rc, stdout, stderr, out, needle)
                calls = self.fx.calls()
                self.assertTrue(calls)
                self.assertTrue(all(c[0] == "xcrun" for c in calls))

        # xcrun returning a simulator SDK must be rejected by SDK validation.
        bad_sdk = self.fx.root / "inputs" / "userland" / "simulator.sdk"
        shutil.copytree(self.fx.sdk, bad_sdk)
        (bad_sdk / "SDKSettings.json").write_text(
            json.dumps({"Version": "18.0", "CanonicalName": "iphonesimulator18.0"}),
            encoding="utf-8",
        )
        self.fx.write_xcrun("ok", sdk_path=bad_sdk)
        rc, stdout, stderr, out = self.fx.run_build_inprocess_darwin("artifacts/fail-sim")
        self._assert_fail_no_output(rc, stdout, stderr, out, "not an iPhoneOS device SDK")

        # Missing xcrun executable and missing ldid fail clearly before output.
        self.fx.write_xcode_config(xcrun="inputs/userland/toolchain/missing-xcrun")
        rc, stdout, stderr, out = self.fx.run_build_inprocess_darwin("artifacts/fail-xcrun")
        self._assert_fail_no_output(rc, stdout, stderr, out, "xcrun executable not found")
        self.fx.write_xcode_config(ldid="")
        rc, stdout, stderr, out = self.fx.run_build_inprocess_darwin("artifacts/fail-ldid")
        self._assert_fail_no_output(rc, stdout, stderr, out, "missing ldid")

    def test_cpusubtype_mismatch_rejected(self) -> None:
        bad_ld = self.fx.ld64_lld.read_text(encoding="utf-8").replace(
            '0x0100000C, 2, 6 if dylib else 2', '0x0100000C, 0, 6 if dylib else 2'
        )
        self.assertIn("0x0100000C, 0,", bad_ld)
        self.fx.ld64_lld.write_text(bad_ld, encoding="utf-8")
        os.chmod(self.fx.ld64_lld, 0o755)
        rc, stdout, stderr, out = self.fx.run_build("artifacts/fail-subtype")
        self._assert_fail_no_output(rc, stdout, stderr, out, "cpusubtype")

    def test_verify_output_and_tampering_mutations(self) -> None:
        rc, stdout, stderr, out = self.fx.run_build("artifacts/verify-base")
        self.assertEqual(rc, 0, msg=f"stdout={stdout}\nstderr={stderr}")
        rc, stdout, stderr = self.fx.run_framework_inprocess(
            "verify", "--output", "artifacts/verify-base", platform="linux"
        )
        self.assertEqual(rc, 0, msg=f"stdout={stdout}\nstderr={stderr}")
        self.assertIn("userland verify: OK (2 target(s))", stdout)

        artifact = out / "bin" / "hello-tool"
        original_artifact = artifact.read_bytes()
        manifest_path = out / "manifest.json"
        original_manifest = manifest_path.read_text(encoding="utf-8")

        artifact.write_bytes(original_artifact[:-1] + bytes([original_artifact[-1] ^ 0xFF]))
        rc, stdout, stderr = self.fx.run_framework_inprocess(
            "verify", "--output", "artifacts/verify-base"
        )
        self.assertEqual(rc, 1)
        self.assertIn("sha256 mismatch", stderr)
        artifact.write_bytes(original_artifact)

        manifest = json.loads(original_manifest)
        manifest["targets"][0]["signature"]["code_signature"]["code_directory_flags"] = 0
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        rc, stdout, stderr = self.fx.run_framework_inprocess(
            "verify", "--output", "artifacts/verify-base"
        )
        self.assertEqual(rc, 1)
        self.assertIn("code signature metadata does not match", stderr)

        manifest = json.loads(original_manifest)
        manifest["target"]["arch"] = "arm64"
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        rc, stdout, stderr = self.fx.run_framework_inprocess(
            "verify", "--output", "artifacts/verify-base"
        )
        self.assertEqual(rc, 1)
        self.assertIn("target.arch does not match", stderr)

        manifest = json.loads(original_manifest)
        manifest["toolchain"]["signing_flags"] = ["-S"]
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        rc, stdout, stderr = self.fx.run_framework_inprocess(
            "verify", "--output", "artifacts/verify-base"
        )
        self.assertEqual(rc, 1)
        self.assertIn("signing_flags must be exactly", stderr)

        manifest_path.write_text(original_manifest, encoding="utf-8")
        artifact.unlink()
        rc, stdout, stderr = self.fx.run_framework_inprocess(
            "verify", "--output", "artifacts/verify-base"
        )
        self.assertEqual(rc, 1)
        self.assertIn("artifact file missing", stderr)
        artifact.write_bytes(original_artifact)

    def test_framework_does_not_search_path_or_hardcode_private_paths(self) -> None:
        source = (ROOT / FRAMEWORK_REL).read_text(encoding="utf-8")
        for forbidden in ("shutil.which", "shell=True", "/home/", "/Users/", "/tmp/"):
            self.assertNotIn(forbidden, source)
        self.assertIn("TOOL_ENV", source)
        self.assertIn('"PATH": "/usr/bin:/bin"', source)


if __name__ == "__main__":
    unittest.main()
