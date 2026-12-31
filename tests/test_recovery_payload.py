"""Host tests for T-M2-02 recovery payload builder (image/recovery/).

These tests catch:
  - contract header/board [usb] drift (network config not derived/cross-checked
    from single-source constants, wrong manifest contract fields);
  - boot-arg registration drift/missing profile gating or daily leakage;
  - authorized_keys validation holes (missing/empty/private marker/non-ed25519/
    options/bad base64/tracked paths/symlinks) or public key content leaking
    into manifest/logs/stdout;
  - dropbear pin/archive/patch validation holes (missing cache, bad hash/size,
    version mismatch, unsafe archive member, patch hash/apply failure);
  - non-deterministic payload/tar/manifest, wrong tar metadata/order/modes,
    wrong payload file tree/mode/owner or plist/network.conf/ORIGIN content;
  - missing/broken toolchain, failed compile/link/sign, unsigned or wrong-arch
    Mach-O being published, partial output left on failures;
  - manifest verification holes (field/hash/type/mode/network/plist/keys/
    signature/toolchain mutations must fail) and tampered published outputs;
  - C init core regressions (marker token matching, network.conf parser,
    dropbear argv/no-shell, bounded logs, marker gating, failure/no-retry order,
    idempotent second run) via real host compile and source mutations;
  - missing docs/CI coverage markers.
"""
from __future__ import annotations

import base64
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import plistlib
import re
import shutil
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD_REL = "image/recovery/build.py"
INIT_TEST_REL = "image/recovery/tests/test_init_core.c"
TOOLS_BUILD = ROOT / "tools" / "build"
FETCH_INPUTS = ROOT / "tools" / "fetch-inputs"

LOADER = importlib.machinery.SourceFileLoader(
    "raphael_recovery_build_test", str(ROOT / BUILD_REL)
)
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC is not None
recovery = importlib.util.module_from_spec(SPEC)
sys.modules[LOADER.name] = recovery
LOADER.exec_module(recovery)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def synthetic_key(seed_byte: int = 0x5A, comment: str = "fixture") -> str:
    blob = (
        struct.pack(">I", len(b"ssh-ed25519"))
        + b"ssh-ed25519"
        + struct.pack(">I", 32)
        + bytes([seed_byte]) * 32
    )
    line = "ssh-ed25519 " + base64.b64encode(blob).decode("ascii")
    if comment:
        line += " " + comment
    return line


FAKE_CLANG_TEMPLATE = r"""#!/usr/bin/python3
import hashlib
import json
import os
import sys

args = sys.argv[1:]
with open(__LOG__, "a", encoding="utf-8") as log:
    log.write(json.dumps(["clang", *args]) + "\n")
fail_mode = __FAIL_MODE__
if not any(a.startswith("--target=") for a in args):
    print("fake clang: missing --target", file=sys.stderr)
    raise SystemExit(2)
if "-isysroot" not in args:
    print("fake clang: missing -isysroot", file=sys.stderr)
    raise SystemExit(3)
sdk = args[args.index("-isysroot") + 1]
if not os.path.isdir(sdk):
    print("fake clang: sysroot missing", file=sys.stderr)
    raise SystemExit(3)
if "-c" not in args or "-o" not in args:
    print("fake clang: missing -c/-o", file=sys.stderr)
    raise SystemExit(4)
src = args[args.index("-c") + 1]
out = args[args.index("-o") + 1]
if fail_mode != "none" and fail_mode in src:
    print("fake clang: intentional failure for " + fail_mode, file=sys.stderr)
    raise SystemExit(9)
if not os.path.isfile(src):
    print("fake clang: source missing", file=sys.stderr)
    raise SystemExit(5)
data = open(src, "rb").read()
obj = b"FAKE-OBJ\n" + hashlib.sha256(data).hexdigest().encode() + b"\n" + src.encode() + b"\n"
open(out, "wb").write(obj)
"""

FAKE_LINKER_TEMPLATE = r"""#!/usr/bin/python3
import hashlib
import json
import struct
import sys

args = sys.argv[1:]
with open(__LOG__, "a", encoding="utf-8") as log:
    log.write(json.dumps(["ld", *args]) + "\n")
fail_mode = __FAIL_MODE__
if fail_mode == "link-fail":
    print("fake ld: intentional failure", file=sys.stderr)
    raise SystemExit(8)
if "-o" not in args or "-arch" not in args or "-platform_version" not in args or "-syslibroot" not in args:
    print("fake ld: missing platform flags", file=sys.stderr)
    raise SystemExit(2)
out = args[args.index("-o") + 1]
arch = args[args.index("-arch") + 1]
objects = [a for a in args if a.endswith(".o")]
if not objects:
    print("fake ld: no objects", file=sys.stderr)
    raise SystemExit(3)
hashes = []
for obj in objects:
    hashes.append(hashlib.sha256(open(obj, "rb").read()).hexdigest().encode())
payload = b"FAKE-MACHO\n" + arch.encode() + b"\n" + b"\n".join(hashes)
uuid = hashlib.sha256(payload).digest()[:16]
cmds = struct.pack("<II", 0x1B, 24) + uuid
subtype = 0 if fail_mode == "bad-arch" else (2 if arch == "arm64e" else 0)
header = struct.pack("<IIIIIIII", 0xFEEDFACF, 0x0100000C, subtype, 2, 1, len(cmds), 0, 0)
open(out, "wb").write(header + cmds + payload)
"""

FAKE_LDID_TEMPLATE = r"""#!/usr/bin/python3
import json
import struct
import sys

args = sys.argv[1:]
with open(__LOG__, "a", encoding="utf-8") as log:
    log.write(json.dumps(["ldid", *args]) + "\n")
mode = __MODE__
if not args:
    if mode == "wrong-version":
        print("Link Identity Editor v9.9.9")
    else:
        print("Link Identity Editor v2.1.5-procursus8-fake")
    raise SystemExit(0)
if mode == "fail":
    print("fake ldid: intentional failure", file=sys.stderr)
    raise SystemExit(7)
if "-Cadhoc" not in args:
    print("fake ldid: missing -Cadhoc", file=sys.stderr)
    raise SystemExit(3)
entitlements = None
rest = []
for arg in args:
    if arg == "-Cadhoc":
        continue
    if arg.startswith("-S") and len(arg) > 2:
        entitlements = arg[2:]
        continue
    rest.append(arg)
if len(rest) != 1:
    print("fake ldid: expected exactly one input", file=sys.stderr)
    raise SystemExit(4)
path = rest[0]
data = open(path, "rb").read()
if mode == "noop":
    raise SystemExit(0)
magic, cpu, sub, filetype, ncmds, sizeofcmds, flags, reserved = struct.unpack_from("<IIIIIIII", data, 0)
if magic != 0xFEEDFACF:
    print("fake ldid: bad magic", file=sys.stderr)
    raise SystemExit(5)
old_cmds = data[32 : 32 + sizeofcmds]
trailing = data[32 + sizeofcmds :]
cd_flags = 0 if mode == "bad-flags" else 2
ent_payload = open(entitlements, "rb").read() if entitlements else None
code_directory = struct.pack(
    ">9I4BI", 0xFADE0C02, 44, 0x20400, cd_flags, 0, 0, 0, 0, 0, 32, 2, 0, 0, 0
)
slots = [(0, code_directory)]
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
superblob = struct.pack(">III", 0xFADE0CC0, header_len + len(blobs), len(slots)) + slot_table + blobs
dataoff = 32 + sizeofcmds + 16 + len(trailing)
new_cmd = struct.pack("<IIII", 0x1D, 16, dataoff, len(superblob))
new_sizeofcmds = sizeofcmds + 16
new_header = struct.pack("<IIIIIIII", magic, cpu, sub, filetype, ncmds + 1, new_sizeofcmds, flags, reserved)
open(path, "wb").write(new_header + old_cmds + new_cmd + trailing + superblob)
"""


def _dropbear_fixture_archive() -> bytes:
    import gzip

    files = {
        "dropbear-DROPBEAR_2024.86/Makefile.in": (
            "_COMMONOBJS=common.o\n"
            "_CLISVROBJS=netio.o\n"
            "_SVROBJS=svr-main.o svr-runopts.o\n"
        ),
        "dropbear-DROPBEAR_2024.86/LICENSE": "Dropbear fixture license\n",
        "dropbear-DROPBEAR_2024.86/src/sysoptions.h": (
            '#define DROPBEAR_VERSION "2024.86"\n'
        ),
        "dropbear-DROPBEAR_2024.86/src/default_options.h": (
            '#define DROPBEAR_DEFPORT "22"\n'
            "#define DROPBEAR_FOO 1\n"
            "#ifndef ALREADY\n"
            "#define DROPBEAR_BAR 0\n"
            "#endif\n"
        ),
        "dropbear-DROPBEAR_2024.86/src/common.c": "int common_stub(void) { return 1; }\n",
        "dropbear-DROPBEAR_2024.86/src/netio.c": "int netio_stub(void) { return 1; }\n",
        "dropbear-DROPBEAR_2024.86/src/svr-main.c": "int main(void) { return 0; }\n",
        "dropbear-DROPBEAR_2024.86/src/svr-runopts.c": (
            "int svr_runopts_stub(void) { return 1; }\n"
        ),
        "dropbear-DROPBEAR_2024.86/libtomcrypt/Makefile.in": (
            "OBJECTS=src/cipher.o \\\n src/hash.o\n"
        ),
        "dropbear-DROPBEAR_2024.86/libtomcrypt/src/cipher.c": "int cipher_stub(void) { return 2; }\n",
        "dropbear-DROPBEAR_2024.86/libtomcrypt/src/hash.c": "int hash_stub(void) { return 2; }\n",
        "dropbear-DROPBEAR_2024.86/libtommath/Makefile.in": (
            "OBJECTS=mp.o \\\n mp2.o\n"
        ),
        "dropbear-DROPBEAR_2024.86/libtommath/mp.c": "int mp_stub(void) { return 3; }\n",
        "dropbear-DROPBEAR_2024.86/libtommath/mp2.c": "int mp2_stub(void) { return 3; }\n",
    }
    raw = bytearray()

    def add(name: str, data: bytes, mode: int) -> None:
        info = tarfile.TarInfo(name=name)
        info.size = len(data)
        info.mode = mode
        info.uid = 0
        info.gid = 0
        info.uname = ""
        info.gname = ""
        info.mtime = 0
        raw.extend(info.tobuf(format=tarfile.USTAR_FORMAT))
        raw.extend(data)
        pad = (-len(data)) % 512
        raw.extend(b"\x00" * pad)

    for name in sorted(files):
        add(name, files[name].encode("utf-8"), 0o644)
    raw.extend(b"\x00" * 1024)
    out = bytearray()
    with gzip.GzipFile(filename="", mode="wb", fileobj=_BytesWriter(out), mtime=0) as gz:
        gz.write(bytes(raw))
    return bytes(out)


class _BytesWriter:
    def __init__(self, target: bytearray) -> None:
        self.target = target

    def write(self, data: bytes) -> int:
        self.target.extend(data)
        return len(data)

    def flush(self) -> None:
        pass


class RecoveryFixture:
    def __init__(self, tmp: Path, *, with_patch: bool = False) -> None:
        self.root = tmp
        for rel in (
            "boards/raphael/board.toml",
            "boot/common/include/raphael_recovery_payload.h",
            "VERSION",
            "pins/gpu-userland.toml",
            "image/recovery/include/raphael_recovery_init.h",
            "image/recovery/src/init_core.c",
            "image/recovery/src/init_darwin.c",
            "image/recovery/entitlements/init.plist",
            "image/recovery/entitlements/dropbear.plist",
        ):
            src = ROOT / rel
            dst = self.root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(src.read_bytes())
        archive_bytes = _dropbear_fixture_archive()
        self.archive_rel = "research/inputs/releases/DROPBEAR_2024.86"
        archive_path = self.root / self.archive_rel
        archive_path.parent.mkdir(parents=True, exist_ok=True)
        archive_path.write_bytes(archive_bytes)
        tooling = (ROOT / "pins/tooling.toml").read_text(encoding="utf-8")
        old_sha = 'archive_sha256 = "d16285f0233a2400a84affa0235e34a71c660908079c639fdef889c2e90c9f5f"'
        old_size = "size = 2838980"
        assert old_sha in tooling and old_size in tooling
        tooling = tooling.replace(old_sha, f'archive_sha256 = "{_sha256(archive_bytes)}"', 1)
        tooling = tooling.replace(old_size, f"size = {len(archive_bytes)}", 1)
        (self.root / "pins/tooling.toml").write_text(tooling, encoding="utf-8")

        self.keys_path = self.root / "inputs/recovery/authorized_keys"
        self.keys_path.parent.mkdir(parents=True, exist_ok=True)
        self.keys_path.write_text(synthetic_key() + "\n", encoding="utf-8")

        self.calls_log = self.root / "inputs/recovery/calls.jsonl"
        self.tool_dir = self.root / "inputs/recovery/toolchain"
        self.tool_dir.mkdir(parents=True)
        self.clang = self.tool_dir / "clang"
        self.ld = self.tool_dir / "ld64.lld"
        self.ldid = self.tool_dir / "ldid"
        self.set_clang_fail("none")
        self.set_linker("none")
        self.set_ldid("ok")
        self.sdk = self.root / "inputs/recovery/sdk"
        (self.sdk / "usr/include").mkdir(parents=True)
        (self.sdk / "usr/lib").mkdir(parents=True)
        (self.sdk / "usr/include/stdio.h").write_text("int printf(const char *, ...);\n", encoding="utf-8")
        (self.sdk / "usr/lib/libSystem.tbd").write_text("--- !tapi-tbd\n...\n", encoding="utf-8")
        (self.sdk / "SDKSettings.json").write_text(
            json.dumps({"Version": "18.0", "CanonicalName": "iphoneos18.0"}) + "\n",
            encoding="utf-8",
        )
        self.config = self.root / "inputs/userland/toolchain.toml"
        self.config.parent.mkdir(parents=True, exist_ok=True)
        self.config.write_text(
            "schema_version = 1\n"
            'mode = "explicit"\n'
            'clang = "inputs/recovery/toolchain/clang"\n'
            'ld64_lld = "inputs/recovery/toolchain/ld64.lld"\n'
            'ldid = "inputs/recovery/toolchain/ldid"\n'
            'sdk_root = "inputs/recovery/sdk"\n',
            encoding="utf-8",
        )
        if with_patch:
            patch_text = (
                "--- a/src/svr-runopts.c\n"
                "+++ b/src/svr-runopts.c\n"
                "@@ -1 +1 @@\n"
                "-int svr_runopts_stub(void) { return 1; }\n"
                "+int svr_runopts_stub(void) { return 2; }\n"
            )
            patch_path = self.root / "image/recovery/patches/0001-fixture.patch"
            patch_path.parent.mkdir(parents=True, exist_ok=True)
            patch_path.write_text(patch_text, encoding="utf-8")
            patch_sha = _sha256(patch_text.encode())
            (self.root / "image/recovery/patches/ORIGIN.toml").write_text(
                "schema_version = 1\n"
                "[[patch]]\n"
                'path = "image/recovery/patches/0001-fixture.patch"\n'
                f'sha256 = "{patch_sha}"\n'
                'origin = "fixture patch for host tests"\n'
                'license = "MIT-style (fixture)"\n',
                encoding="utf-8",
            )

    def _write_exec(self, path: Path, source: str) -> None:
        path.write_text(source, encoding="utf-8")
        os.chmod(path, 0o755)

    def set_clang_fail(self, mode: str) -> None:
        self._write_exec(
            self.clang,
            FAKE_CLANG_TEMPLATE.replace("__LOG__", repr(str(self.calls_log))).replace(
                "__FAIL_MODE__", repr(mode)
            ),
        )

    def set_linker(self, mode: str) -> None:
        self._write_exec(
            self.ld,
            FAKE_LINKER_TEMPLATE.replace("__LOG__", repr(str(self.calls_log))).replace(
                "__FAIL_MODE__", repr(mode)
            ),
        )

    def set_ldid(self, mode: str) -> None:
        self._write_exec(
            self.ldid,
            FAKE_LDID_TEMPLATE.replace("__LOG__", repr(str(self.calls_log))).replace(
                "__MODE__", repr(mode)
            ),
        )

    def build(
        self,
        *,
        output: str = "artifacts/recovery/out1",
        authorized_keys: str | None = None,
        version: str | None = None,
        cli: dict[str, str | None] | None = None,
        config_path: str | None = None,
    ):
        out = self.root / output
        return recovery.build_recovery(
            self.root,
            output=out,
            version=version,
            authorized_keys=authorized_keys,
            config_path=config_path if config_path is not None else str(self.config),
            cli=cli or {},
        )


def _tree_snapshot(path: Path) -> dict[str, tuple[bytes, int]]:
    result = {}
    for item in sorted(path.rglob("*")):
        if item.is_dir():
            continue
        rel = item.relative_to(path).as_posix()
        result[rel] = (item.read_bytes(), stat.S_IMODE(item.stat().st_mode))
    return result


def _run_python(args: list[str], *, cwd: Path | None = None) -> tuple[int, str, str]:
    cp = subprocess.run(
        [sys.executable, *args],
        cwd=cwd or ROOT,
        capture_output=True,
        text=True,
    )
    return cp.returncode, cp.stdout, cp.stderr


class RecoveryStaticContractTest(unittest.TestCase):
    def test_repository_contract_and_board_are_consistent(self) -> None:
        header = recovery.load_contract_header(ROOT)
        self.assertEqual(header["RAPHAEL_RECOVERY_PAYLOAD_CONTRACT_VERSION"], 1)
        self.assertEqual(header["RAPHAEL_RECOVERY_NET_IFNAME"], "ue0")
        self.assertEqual(header["RAPHAEL_RECOVERY_NET_DEVICE_IPV4"], "192.168.7.2")
        self.assertEqual(header["RAPHAEL_RECOVERY_NET_GATEWAY_IPV4"], "192.168.7.1")
        self.assertEqual(header["RAPHAEL_RECOVERY_NET_DNS_IPV4"], "192.168.7.1")
        network, board_sha = recovery.resolve_network(ROOT, header)
        self.assertEqual(
            network,
            {
                "interface": "ue0",
                "device_ipv4": "192.168.7.2",
                "prefix_len": 24,
                "gateway_ipv4": "192.168.7.1",
                "dns_ipv4": "192.168.7.1",
            },
        )
        conf = recovery.generate_network_conf(network, header).decode()
        self.assertEqual(
            conf,
            "interface=ue0\n"
            "ipv4=192.168.7.2\n"
            "prefix=24\n"
            "gateway=192.168.7.1\n"
            "dns=192.168.7.1\n"
            "log_udp_port=5140\n"
            "ssh_port=22\n",
        )
        self.assertRegex(board_sha, r"^[0-9a-f]{64}$")
        pin = recovery.validate_dropbear_pin(ROOT)
        self.assertEqual(pin["version"], "2024.86")
        self.assertEqual(pin["tag"], "DROPBEAR_2024.86")
        self.assertIn("MIT", pin["license"])
        patches = recovery.load_patch_metadata(ROOT)
        self.assertEqual(len(patches), 1)
        self.assertEqual(patches[0]["path"], "image/recovery/patches/0001-accept-noop-recovery-flags.patch")
        self.assertIn("Origin:", (ROOT / "image/recovery/patches/README.md").read_text(encoding="utf-8"))
        self.assertTrue((ROOT / "image/recovery/patches/ORIGIN.toml").is_file())
        self.assertRegex(patches[0]["sha256"], r"^[0-9a-f]{64}$")
        ents = recovery.load_entitlements(ROOT)
        self.assertEqual(set(ents), {"init", "dropbear"})

    def test_bootarg_registration_profile_and_tokens(self) -> None:
        manifests = tomllib.loads(
            (ROOT / "kernel/subsystems/core-kernel/manifest.toml").read_text(encoding="utf-8")
        )
        entries = [a for a in manifests["boot_args"] if a.get("name") == "raphael_recovery"]
        self.assertEqual(len(entries), 1)
        entry = entries[0]
        self.assertEqual(entry["kind"], "debug-only")
        self.assertEqual(entry["default"], "1")
        self.assertEqual(entry["owner"], "core-kernel")
        self.assertTrue(entry["source"])
        recovery_profile = tomllib.loads(
            (ROOT / "boards/profiles/recovery.toml").read_text(encoding="utf-8")
        )
        daily_profile = tomllib.loads(
            (ROOT / "boards/profiles/daily.toml").read_text(encoding="utf-8")
        )
        debug_profile = tomllib.loads(
            (ROOT / "boards/profiles/debug.toml").read_text(encoding="utf-8")
        )
        self.assertEqual(recovery_profile["bootargs"], ["raphael_recovery"])
        self.assertNotIn("raphael_recovery", daily_profile["bootargs"])
        self.assertNotIn("raphael_recovery", debug_profile["bootargs"])
        loader = importlib.machinery.SourceFileLoader(
            "raphael_darwin_config_recovery", str(ROOT / "boot/darwin/config.py")
        )
        spec = importlib.util.spec_from_loader(loader.name, loader)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[loader.name] = mod
        loader.exec_module(mod)
        tokens = mod.profile_bootargs(
            ROOT / "boards/profiles", ROOT / "kernel/subsystems", "recovery"
        )
        self.assertEqual(tokens, ["raphael_recovery=1"])
        daily_tokens = mod.profile_bootargs(
            ROOT / "boards/profiles", ROOT / "kernel/subsystems", "daily"
        )
        self.assertEqual(daily_tokens, [])

    def test_fetch_inputs_includes_dropbear_archive_pin(self) -> None:
        loader = importlib.machinery.SourceFileLoader(
            "raphael_fetch_inputs_recovery_test", str(FETCH_INPUTS)
        )
        spec = importlib.util.spec_from_loader(loader.name, loader)
        mod = importlib.util.module_from_spec(spec)
        sys.modules[loader.name] = mod
        loader.exec_module(mod)
        items, errors = mod.collect_items(ROOT, ROOT / "pins")
        self.assertEqual(errors, [])
        dropbear = [item for item in items if item.id == "pins/tooling.toml:dropbear"]
        self.assertEqual(len(dropbear), 1)
        pin = recovery.validate_dropbear_pin(ROOT)
        self.assertEqual(dropbear[0].kind, "archive")
        self.assertEqual(dropbear[0].sha256, pin["archive_sha256"])
        self.assertEqual(dropbear[0].size, pin["size"])
        self.assertEqual(dropbear[0].cache_rel, recovery._archive_cache_rel(pin["archive_url"]))

    def test_source_files_have_spdx_and_no_private_material(self) -> None:
        required = [
            "image/recovery/build.py",
            "image/recovery/README.md",
            "image/recovery/include/raphael_recovery_init.h",
            "image/recovery/src/init_core.c",
            "image/recovery/src/init_darwin.c",
            "image/recovery/tests/test_init_core.c",
            "image/recovery/patches/ORIGIN.toml",
            "image/recovery/patches/README.md",
            "image/recovery/patches/0001-accept-noop-recovery-flags.patch",
            "image/recovery/entitlements/init.plist",
            "image/recovery/entitlements/dropbear.plist",
            ".github/workflows/recovery.yml",
        ]
        for rel in required:
            path = ROOT / rel
            self.assertTrue(path.is_file(), msg=f"missing {rel}")
            text = path.read_text(encoding="utf-8")
            if rel.endswith((".c", ".h", ".py", ".toml", ".md", ".plist")):
                self.assertIn("SPDX-License-Identifier", text, msg=rel)
            self.assertNotRegex(text, r"ssh-ed25519\s+AAAA[A-Za-z0-9+/=]{16,}")
            self.assertNotIn("UniXNU-raphael-" + "iOS18-K20Pro", text)
            self.assertNotIn("UniXNU-raphael-" + "next", text)
        self.assertIn("origin =", (ROOT / "image/recovery/patches/ORIGIN.toml").read_text(encoding="utf-8"))
        docs = (ROOT / "docs/archive/status-2026-12.md").read_text(encoding="utf-8")
        for token in ("T-M2-02", "raphael_recovery", "image/recovery",
                      "boot/recovery/README.md"):
            self.assertIn(token, docs)
        image_readme = (ROOT / "image/README.md").read_text(encoding="utf-8")
        self.assertIn("image/recovery", image_readme)


class RecoveryBuildTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fx = RecoveryFixture(Path(self.tmp.name) / "root")

    def test_build_deterministic_manifest_files_tar_and_plist(self) -> None:
        m1 = self.fx.build(output="artifacts/recovery/run1")
        m2 = self.fx.build(output="artifacts/recovery/run2")
        self.assertEqual(m1, m2)
        out1 = self.fx.root / "artifacts/recovery/run1"
        out2 = self.fx.root / "artifacts/recovery/run2"
        self.assertEqual(_tree_snapshot(out1), _tree_snapshot(out2))
        self.assertEqual((out1 / "manifest.json").read_bytes(), (out2 / "manifest.json").read_bytes())
        tar1 = out1 / f"raphael-recovery-{m1['version']}.tar"
        tar2 = out2 / f"raphael-recovery-{m1['version']}.tar"
        self.assertEqual(tar1.read_bytes(), tar2.read_bytes())

        self.assertEqual(m1["schema_version"], 1)
        self.assertEqual(m1["contract_version"], 1)
        self.assertEqual(m1["format"], "ustar")
        self.assertEqual(m1["target_abi"], "darwin-macho-arm64")
        self.assertEqual(m1["target_platform"], "ios-18.7.8")
        self.assertEqual(
            m1["network"],
            {
                "interface": "ue0",
                "device_ipv4": "192.168.7.2",
                "prefix_len": 24,
                "gateway_ipv4": "192.168.7.1",
                "dns_ipv4": "192.168.7.1",
            },
        )
        self.assertEqual(m1["channels"], {"ssh_port": 22, "kernel_log_udp_port": 5140})
        self.assertEqual(m1["board"]["path"], "boards/raphael/board.toml")
        self.assertRegex(m1["board"]["sha256"], r"^[0-9a-f]{64}$")
        expected_paths = sorted(
            [
                "usr/local/libexec/raphael-recovery/init",
                "usr/local/libexec/raphael-recovery/dropbear",
                "etc/raphael/recovery/network.conf",
                "private/var/root/.ssh/authorized_keys",
                "System/Library/LaunchDaemons/org.raphael.recovery.plist",
                "usr/local/libexec/raphael-recovery/ORIGIN.toml",
            ]
        )
        self.assertEqual([f["path"] for f in m1["files"]], expected_paths)
        expected_modes = {
            "usr/local/libexec/raphael-recovery/init": "0755",
            "usr/local/libexec/raphael-recovery/dropbear": "0755",
            "etc/raphael/recovery/network.conf": "0644",
            "private/var/root/.ssh/authorized_keys": "0600",
            "System/Library/LaunchDaemons/org.raphael.recovery.plist": "0644",
            "usr/local/libexec/raphael-recovery/ORIGIN.toml": "0644",
        }
        for item in m1["files"]:
            self.assertEqual(item["owner"], "root:wheel")
            self.assertEqual(item["mode"], expected_modes[item["path"]])
            data = (out1 / "payload" / item["path"]).read_bytes()
            self.assertEqual(item["size"], len(data))
            self.assertEqual(item["sha256"], _sha256(data))
        # Tar contains exactly payload files with deterministic metadata.
        with tarfile.open(tar1, "r:") as tar:
            members = tar.getmembers()
            self.assertEqual([m.name for m in members], expected_paths)
            for member in members:
                self.assertEqual(member.uid, 0)
                self.assertEqual(member.gid, 0)
                self.assertEqual(member.uname, "")
                self.assertEqual(member.gname, "")
                self.assertEqual(member.mtime, 0)
                self.assertEqual(f"{member.mode:04o}", expected_modes[member.name])
        # Manifest key handling and checks.
        self.assertEqual(
            m1["authorized_keys"],
            {
                "present": True,
                "count": 1,
                "sha256": _sha256(
                    (out1 / "payload/private/var/root/.ssh/authorized_keys").read_bytes()
                ),
                "key_types": ["ssh-ed25519"],
            },
        )
        self.assertEqual(m1["sshd"]["name"], "mkj/dropbear")
        self.assertEqual(m1["sshd"]["version"], "2024.86")
        self.assertEqual(m1["sshd"]["tag"], "DROPBEAR_2024.86")
        self.assertRegex(m1["sshd"]["commit"], r"^[0-9a-f]{40}$")
        self.assertRegex(m1["sshd"]["archive_sha256"], r"^[0-9a-f]{64}$")
        self.assertTrue(m1["sshd"]["license"])
        self.assertFalse(m1["sshd"]["build"]["source_patched"])
        self.assertEqual(m1["sshd"]["build"]["patch_state"], "unpatched")
        self.assertGreater(m1["sshd"]["build"]["object_count"], 0)
        for name in ("init", "dropbear"):
            sig = m1["signing"][name]
            self.assertEqual(sig["tool"], "ldid")
            self.assertIn("v2.1.5-procursus8", sig["version"])
            self.assertEqual(sig["flags"], ["-Cadhoc"])
            self.assertTrue(sig["adhoc"])
            self.assertEqual(sig["code_directory_flags"] & 2, 2)
            self.assertRegex(sig["entitlements"]["sha256"], r"^[0-9a-f]{64}$")
        self.assertEqual(m1["toolchain"]["mode"], "explicit")
        self.assertEqual(m1["toolchain"]["signer"], "ldid")
        self.assertFalse(m1["toolchain"]["prebuilt_target_binaries_allowed"])
        self.assertTrue(m1["blockers"])
        # Payload non-binary files.
        self.assertEqual(
            (out1 / "payload/etc/raphael/recovery/network.conf").read_text(encoding="utf-8"),
            "interface=ue0\nipv4=192.168.7.2\nprefix=24\ngateway=192.168.7.1\n"
            "dns=192.168.7.1\nlog_udp_port=5140\nssh_port=22\n",
        )
        plist_obj = plistlib.loads(
            (out1 / "payload/System/Library/LaunchDaemons/org.raphael.recovery.plist").read_bytes()
        )
        self.assertEqual(plist_obj["Label"], "org.raphael.recovery")
        self.assertEqual(
            plist_obj["ProgramArguments"], ["/usr/local/libexec/raphael-recovery/init"]
        )
        self.assertIs(plist_obj["RunAtLoad"], True)
        self.assertIs(plist_obj["KeepAlive"], False)
        self.assertEqual(plist_obj["UserName"], "root")
        origin = tomllib.loads(
            (out1 / "payload/usr/local/libexec/raphael-recovery/ORIGIN.toml").read_text(encoding="utf-8")
        )
        self.assertEqual(origin["version"], "2024.86")
        self.assertEqual(origin["patch_state"], "unpatched")
        self.assertEqual(origin["license"], m1["sshd"]["license"])
        # Verify CLI and library both pass.
        self.assertEqual(recovery.validate_recovery_output(self.fx.root, out1), [])
        rc, out, err = _run_python(
            [str(ROOT / BUILD_REL), "verify", "--root", str(self.fx.root), "--output", str(out1)]
        )
        self.assertEqual(rc, 0, msg=f"{out}\n{err}")
        self.assertIn("OK", out)

    def test_authorized_keys_validation_and_no_leak(self) -> None:
        key = synthetic_key(0x44, "test")
        self.fx.keys_path.write_text("# comment\n\n" + key + "\n", encoding="utf-8")
        output = self.fx.root / "artifacts/recovery/keys-ok"
        manifest = recovery.build_recovery(
            self.fx.root,
            output=output,
            authorized_keys=str(self.fx.keys_path),
            config_path=str(self.fx.config),
            cli={},
        )
        payload_keys = (output / "payload/private/var/root/.ssh/authorized_keys").read_text(encoding="utf-8")
        self.assertEqual(payload_keys, key + "\n")
        manifest_text = (output / "manifest.json").read_text(encoding="utf-8")
        b64 = key.split()[1]
        self.assertNotIn(b64, manifest_text)
        self.assertNotIn(key, manifest_text)
        self.assertEqual(manifest["authorized_keys"]["count"], 1)
        self.assertEqual(
            manifest["authorized_keys"]["sha256"], _sha256(payload_keys.encode())
        )
        # CLI build stdout/stderr must not print key content.
        cli_out = self.fx.root / "artifacts/recovery/cli-out"
        rc, out, err = _run_python(
            [
                str(ROOT / BUILD_REL),
                "build",
                "--root",
                str(self.fx.root),
                "--authorized-keys",
                str(self.fx.keys_path),
                "--toolchain-config",
                str(self.fx.config),
                "--output",
                str(cli_out),
            ]
        )
        self.assertEqual(rc, 0, msg=f"{out}\n{err}")
        combined = out + err
        self.assertNotIn(b64, combined)
        self.assertNotIn("PRIVATE KEY", combined)
        self.assertIn("recovery", out)

    def test_bad_authorized_keys_fail_without_leak_or_partial_output(self) -> None:
        existing = self.fx.root / "artifacts/recovery/existing"
        existing.mkdir(parents=True)
        (existing / "sentinel").write_text("keep\n", encoding="utf-8")
        private_marker = "-----BEGIN " + "OPENSSH PRIVATE KEY-----\nAAAA\n"
        cases = [
            ("missing", None),
            ("empty", b""),
            ("comments-only", b"# just a comment\n\n"),
            ("private-marker", private_marker.encode()),
            ("rsa-key", b"ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAAAgQC7fixture\n"),
            ("ecdsa-key", b"ecdsa-sha2-nistp256 AAAAE2VjZHNhLXNoYTItbmlzdHAyNTYAAAAA\n"),
            ("options-line", ("command=\"/bin/true\" " + synthetic_key()).encode()),
            ("bad-base64", b"ssh-ed25519 not-base64!!!\n"),
            ("bad-blob-type", ("ssh-ed25519 " + base64.b64encode(b"\x00\x00\x00\x06ssh-rsa" + struct.pack(">I", 32) + b"\x01" * 32).decode() + "\n").encode()),
            ("bad-blob-length", ("ssh-ed25519 " + base64.b64encode(struct.pack(">I", 11) + b"ssh-ed25519" + struct.pack(">I", 32) + b"\x01" * 31).decode() + "\n").encode()),
            ("whitespace-options", (" " + synthetic_key()).encode()),
        ]
        for label, content in cases:
            with self.subTest(label=label):
                key_path = self.fx.root / f"inputs/recovery/bad-{label}"
                if content is not None:
                    key_path.parent.mkdir(parents=True, exist_ok=True)
                    key_path.write_bytes(content)
                rc, out, err = _run_python(
                    [
                        str(ROOT / BUILD_REL),
                        "build",
                        "--root",
                        str(self.fx.root),
                        "--authorized-keys",
                        str(key_path),
                        "--toolchain-config",
                        str(self.fx.config),
                        "--output",
                        str(self.fx.root / f"artifacts/recovery/bad-{label}"),
                    ]
                )
                self.assertNotEqual(rc, 0, msg=f"{label} should fail: {out}{err}")
                self.assertNotIn("AAAAB3NzaC1yc2E", out + err)
                self.assertNotIn("OPENSSH PRIVATE KEY", out + err)
                self.assertFalse((self.fx.root / f"artifacts/recovery/bad-{label}").exists())
                self.assertEqual((existing / "sentinel").read_text(encoding="utf-8"), "keep\n")
                if label not in ("missing",):
                    self.assertTrue(key_path.exists())
        # Tracked path inside fixture (not under inputs) rejected.
        tracked = self.fx.root / "board.toml"
        tracked.write_text((self.fx.root / "boards/raphael/board.toml").read_text(), encoding="utf-8")
        with self.assertRaises(recovery.RecoveryBuildError):
            self.fx.build(authorized_keys=str(tracked), output="artifacts/recovery/tracked")
        # Real repository tracked path rejected.
        with self.assertRaises(recovery.RecoveryBuildError):
            recovery.load_authorized_keys(ROOT, "tests/test_recovery_payload.py")
        # Symlink input rejected.
        link = self.fx.root / "inputs/recovery/link-keys"
        link.symlink_to(self.fx.keys_path)
        with self.assertRaises(recovery.RecoveryBuildError):
            self.fx.build(authorized_keys=str(link), output="artifacts/recovery/link")
        # Path traversal rejected.
        with self.assertRaises(recovery.RecoveryBuildError):
            recovery.load_authorized_keys(self.fx.root, "inputs/../inputs/recovery/authorized_keys")
        # Valid key with comment is normalized/kept and CRLF normalized.
        crlf = self.fx.root / "inputs/recovery/crlf-keys"
        crlf.write_bytes((key_of := synthetic_key(0x33)) .encode() + b"\r\n")
        loaded = recovery.load_authorized_keys(self.fx.root, str(crlf))
        self.assertEqual(loaded["content"].decode(), key_of + "\n")
        self.assertEqual(loaded["count"], 1)

    def test_missing_cache_pins_archive_patch_and_toolchain_failures(self) -> None:
        out = self.fx.root / "artifacts/recovery/fail"
        # Missing cache archive.
        archive = self.fx.root / self.fx.archive_rel
        saved = archive.read_bytes()
        archive.unlink()
        with self.assertRaises(recovery.RecoveryBuildError):
            self.fx.build(output="artifacts/recovery/no-cache")
        self.assertFalse((self.fx.root / "artifacts/recovery/no-cache").exists())
        archive.write_bytes(saved)
        # Tampered archive (same size, wrong bytes/hash).
        tampered = bytearray(saved)
        tampered[10] ^= 0xFF
        archive.write_bytes(bytes(tampered))
        with self.assertRaises(recovery.RecoveryBuildError):
            self.fx.build(output="artifacts/recovery/bad-archive")
        archive.write_bytes(saved)
        # Bad pin fields.
        tooling_path = self.fx.root / "pins/tooling.toml"
        tooling_orig = tooling_path.read_text(encoding="utf-8")
        pin_mutations = [
            ('commit = "155639d40113a8ffc61aff3078e49f6e20090481"', 'commit = ""'),
            ('version = "2024.86"', 'version = "2024.85"'),
            ('tag = "DROPBEAR_2024.86"', 'tag = "OTHER"'),
            ('license = "MIT-style (Dropbear) + public domain (LibTomCrypt/LibTomMath) + BSD-2-Clause/OpenSSH/PuTTY-derived components"', 'license = ""'),
            ('archive_url = "https://codeload.github.com/mkj/dropbear/tar.gz/refs/tags/DROPBEAR_2024.86"', 'archive_url = "http://insecure.example/archive"'),
        ]
        for old, new in pin_mutations:
            with self.subTest(pin_mutation=old[:30]):
                self.assertIn(old, tooling_orig)
                tooling_path.write_text(tooling_orig.replace(old, new, 1), encoding="utf-8")
                with self.assertRaises(recovery.RecoveryBuildError):
                    self.fx.build(output="artifacts/recovery/bad-pin")
                self.assertFalse((self.fx.root / "artifacts/recovery/bad-pin").exists())
        tooling_path.write_text(tooling_orig, encoding="utf-8")
        # Missing/bad toolchain config.
        config_path = self.fx.config
        config_orig = config_path.read_text(encoding="utf-8")
        config_path.unlink()
        with self.assertRaises(recovery.RecoveryBuildError):
            self.fx.build(output="artifacts/recovery/no-toolchain", config_path=str(config_path))
        config_path.write_text(config_orig, encoding="utf-8")
        self.fx.clang.unlink()
        with self.assertRaises(recovery.RecoveryBuildError):
            self.fx.build(output="artifacts/recovery/no-clang")
        self.fx.set_clang_fail("none")
        # Wrong ldid version pin.
        self.fx.set_ldid("wrong-version")
        with self.assertRaises(recovery.RecoveryBuildError):
            self.fx.build(output="artifacts/recovery/bad-ldid-version")
        self.fx.set_ldid("fail")
        with self.assertRaises(recovery.RecoveryBuildError):
            self.fx.build(output="artifacts/recovery/bad-ldid")
        self.fx.set_ldid("bad-flags")
        with self.assertRaises(recovery.RecoveryBuildError):
            self.fx.build(output="artifacts/recovery/bad-flags")
        self.fx.set_ldid("noop")
        with self.assertRaises(recovery.RecoveryBuildError):
            self.fx.build(output="artifacts/recovery/unsigned")
        self.fx.set_ldid("ok")
        # Failed compile/link leaves existing complete output untouched and no temp dirs.
        good = self.fx.build(output="artifacts/recovery/good")
        good_dir = self.fx.root / "artifacts/recovery/good"
        before = _tree_snapshot(good_dir)
        self.fx.set_clang_fail("init_darwin")
        with self.assertRaises(recovery.RecoveryBuildError):
            self.fx.build(output="artifacts/recovery/good")
        self.fx.set_clang_fail("none")
        self.assertEqual(_tree_snapshot(good_dir), before)
        leftovers = [
            p.name
            for p in (self.fx.root / "artifacts/recovery").iterdir()
            if p.name.startswith(".raphael-recovery-")
        ]
        self.assertEqual(leftovers, [])
        self.fx.set_linker("link-fail")
        with self.assertRaises(recovery.RecoveryBuildError):
            self.fx.build(output="artifacts/recovery/bad-link")
        self.fx.set_linker("none")
        self.fx.set_linker("bad-arch")
        with self.assertRaises(recovery.RecoveryBuildError):
            self.fx.build(output="artifacts/recovery/bad-arch")
        self.fx.set_linker("none")
        # Bad contract/board facts.
        header_path = self.fx.root / "boot/common/include/raphael_recovery_payload.h"
        header_orig = header_path.read_text(encoding="utf-8")
        for old, new in (
            ('RAPHAEL_RECOVERY_NET_DEVICE_IPV4 "192.168.7.2"', 'RAPHAEL_RECOVERY_NET_DEVICE_IPV4 "10.0.0.9"'),
            ('RAPHAEL_RECOVERY_NET_GATEWAY_IPV4 "192.168.7.1"', 'RAPHAEL_RECOVERY_NET_GATEWAY_IPV4 "8.8.8.8"'),
            ('RAPHAEL_RECOVERY_NET_PREFIX_LEN 24u', 'RAPHAEL_RECOVERY_NET_PREFIX_LEN 16u'),
            ('RAPHAEL_RECOVERY_LOG_UDP_PORT 5140u', 'RAPHAEL_RECOVERY_LOG_UDP_PORT 5141u'),
            ('RAPHAEL_RECOVERY_SSH_PORT 22u', 'RAPHAEL_RECOVERY_SSH_PORT 2222u'),
        ):
            with self.subTest(header_mutation=old[:36]):
                self.assertIn(old, header_orig)
                header_path.write_text(header_orig.replace(old, new, 1), encoding="utf-8")
                with self.assertRaises(recovery.RecoveryBuildError):
                    recovery.load_contract_header(self.fx.root) if "PREFIX" in old or "PORT" in old else self.fx.build(output="artifacts/recovery/bad-header")
                header_path.write_text(header_orig, encoding="utf-8")
        board_path = self.fx.root / "boards/raphael/board.toml"
        board_orig = board_path.read_text(encoding="utf-8")
        board_mut = board_orig.replace('device_address = "192.168.7.2"', 'device_address = "192.168.7.9"', 1)
        self.assertNotEqual(board_mut, board_orig)
        board_path.write_text(board_mut, encoding="utf-8")
        with self.assertRaises(recovery.RecoveryBuildError):
            self.fx.build(output="artifacts/recovery/bad-board")
        board_path.write_text(board_orig, encoding="utf-8")
        # Unsafe Dropbear archive member.
        bad_tar = self.fx.root / self.fx.archive_rel
        import gzip

        raw = bytearray()
        info = tarfile.TarInfo(name="../evil")
        info.size = 1
        raw.extend(info.tobuf(format=tarfile.USTAR_FORMAT))
        raw.extend(b"x" + b"\x00" * 511)
        raw.extend(b"\x00" * 1024)
        buf = bytearray()
        with gzip.GzipFile(filename="", mode="wb", fileobj=_BytesWriter(buf), mtime=0) as gz:
            gz.write(bytes(raw))
        bad_tar.write_bytes(bytes(buf))
        tooling_tmp = tooling_path.read_text(encoding="utf-8")
        tooling_path.write_text(
            re.sub(
                r'archive_sha256 = "[0-9a-f]{64}"',
                f'archive_sha256 = "{_sha256(bytes(buf))}"',
                tooling_tmp.replace("size = " + str(len(saved)), "size = " + str(len(buf)), 1),
            ),
            encoding="utf-8",
        )
        with self.assertRaises(recovery.RecoveryBuildError):
            self.fx.build(output="artifacts/recovery/unsafe-tar")
        tooling_path.write_text(tooling_orig, encoding="utf-8")
        bad_tar.write_bytes(saved)

    def test_patch_metadata_apply_and_tamper(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        fx = RecoveryFixture(Path(tmp.name) / "root", with_patch=True)
        manifest = fx.build(output="artifacts/recovery/patched")
        self.assertTrue(manifest["sshd"]["build"]["source_patched"])
        self.assertEqual(manifest["sshd"]["build"]["patch_state"], "patched")
        self.assertEqual(
            manifest["sshd"]["build"]["patches"][0]["path"],
            "image/recovery/patches/0001-fixture.patch",
        )
        self.assertEqual(len(manifest["sshd"]["build"]["patches"][0]["sha256"]), 64)
        origin = tomllib.loads(
            (fx.root / "artifacts/recovery/patched/payload/usr/local/libexec/raphael-recovery/ORIGIN.toml").read_text(encoding="utf-8")
        )
        self.assertEqual(origin["patch_state"], "patched")
        self.assertEqual(len(origin["patch"]), 1)
        # Tamper declared hash fails.
        origin_path = fx.root / "image/recovery/patches/ORIGIN.toml"
        origin_orig = origin_path.read_text(encoding="utf-8")
        origin_path.write_text(origin_orig.replace(manifest["sshd"]["build"]["patches"][0]["sha256"], "0" * 64), encoding="utf-8")
        with self.assertRaises(recovery.RecoveryBuildError):
            fx.build(output="artifacts/recovery/patched-bad-hash")
        # Unparseable/apply-failing patch with matching hash fails.
        patch_path = fx.root / "image/recovery/patches/0001-fixture.patch"
        bad_patch = patch_path.read_text(encoding="utf-8").replace("return 2;", "return 3;", 1)
        bad_patch = bad_patch.replace("-int svr_runopts_stub(void) { return 1; }", "-int svr_runopts_stub(void) { return 9; }")
        patch_path.write_text(bad_patch, encoding="utf-8")
        origin_path.write_text(
            re.sub(r'sha256 = "[0-9a-f]{64}"', f'sha256 = "{_sha256(bad_patch.encode())}"', origin_orig),
            encoding="utf-8",
        )
        with self.assertRaises(recovery.RecoveryBuildError):
            fx.build(output="artifacts/recovery/patched-bad-apply")
        self.assertFalse((fx.root / "artifacts/recovery/patched-bad-apply").exists())
        # Missing ORIGIN.toml with patch present fails.
        origin_path.unlink()
        with self.assertRaises(recovery.RecoveryBuildError):
            fx.build(output="artifacts/recovery/patched-no-origin")
        # Unexpected patch file not listed fails.
        origin_path.write_text(origin_orig, encoding="utf-8")
        (fx.root / "image/recovery/patches/0002-extra.patch").write_text("--- a/x\n+++ b/x\n", encoding="utf-8")
        with self.assertRaises(recovery.RecoveryBuildError):
            fx.build(output="artifacts/recovery/patched-extra")

    def test_xcode_sdk_mode_uses_xcrun_without_path_search(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        fx = RecoveryFixture(Path(tmp.name) / "root", with_patch=False)
        xcrun = fx.root / "inputs/recovery/toolchain/xcrun"
        xcrun.write_text(
            "#!/usr/bin/python3\n"
            "import sys\n"
            "args = sys.argv[1:]\n"
            f"sdk = {str(fx.sdk)!r}\n"
            f"clang = {str(fx.clang)!r}\n"
            f"ld = {str(fx.ld)!r}\n"
            "if args == ['--sdk', 'iphoneos', '--show-sdk-path']:\n    print(sdk)\n"
            "elif args == ['--sdk', 'iphoneos', '--find', 'clang']:\n    print(clang)\n"
            "elif args == ['--sdk', 'iphoneos', '--find', 'ld']:\n    print(ld)\n"
            "else:\n    raise SystemExit(2)\n",
            encoding="utf-8",
        )
        os.chmod(xcrun, 0o755)
        # Remove explicit config so xcode mode is resolved via xcrun.
        fx.config.unlink()
        manifest = recovery.build_recovery(
            fx.root,
            output=fx.root / "artifacts/recovery/xcode",
            authorized_keys=str(fx.keys_path),
            config_path=None,
            cli={"xcode_sdk": True, "xcrun": str(xcrun), "ldid": str(fx.ldid)},
            platform_system="darwin",
        )
        self.assertEqual(manifest["toolchain"]["mode"], "xcode")
        self.assertEqual(manifest["toolchain"]["linker"], "xcode-ld")
        self.assertRegex(manifest["toolchain"]["xcrun_sha256"], r"^[0-9a-f]{64}$")
        self.assertNotIn(str(fx.root), (fx.root / "artifacts/recovery/xcode/manifest.json").read_text(encoding="utf-8"))

    def test_manifest_and_output_validation_mutations_fail(self) -> None:
        manifest = self.fx.build(output="artifacts/recovery/mut")
        out = self.fx.root / "artifacts/recovery/mut"
        header = recovery.load_contract_header(self.fx.root)
        self.assertEqual(recovery.validate_recovery_output(self.fx.root, out), [])
        base = json.loads((out / "manifest.json").read_text(encoding="utf-8"))

        def mutate(path, value):
            import copy

            data = copy.deepcopy(base)
            cursor = data
            for key in path[:-1]:
                cursor = cursor[key]
            cursor[path[-1]] = value
            return data

        mutations = [
            (("schema_version",), 2),
            (("contract_version",), 2),
            (("format",), "pax"),
            (("target_abi",), "darwin-macho-arm64e"),
            (("target_platform",), "ios-17"),
            (("version",), "../bad"),
            (("board", "sha256"), "0" * 64),
            (("board", "path"), "other.toml"),
            (("network", "device_ipv4"), "10.0.0.2"),
            (("network", "gateway_ipv4"), "8.8.8.8"),
            (("network", "dns_ipv4"), "1.1.1.1"),
            (("network", "prefix_len"), 16),
            (("network", "interface"), "en0"),
            (("channels", "ssh_port"), 2222),
            (("channels", "kernel_log_udp_port"), 5141),
            (("files",), []),
            (("authorized_keys", "present"), False),
            (("authorized_keys", "count"), 0),
            (("authorized_keys", "key_types"), ["ssh-rsa"]),
            (("authorized_keys", "sha256"), "0" * 64),
            (("authorized_keys", "raw"), synthetic_key()),
            (("sshd", "version"), "2024.85"),
            (("sshd", "tag"), "OTHER"),
            (("sshd", "commit"), "0" * 40),
            (("sshd", "archive_sha256"), "0" * 64),
            (("sshd", "license"), ""),
            (("sshd", "build", "source_patched"), True),
            (("sshd", "build", "patch_state"), "patched"),
            (("sshd", "build", "config_sha256"), "not-hex"),
            (("sshd", "build", "compile_flags"), ["/abs/path"]),
            (("sshd", "build", "options"), ["DROPBEAR_SVR_PASSWORD_AUTH=1"]),
            (("sshd", "build", "object_count"), 0),
            (("signing", "init", "flags"), ["-S"]),
            (("signing", "init", "adhoc"), False),
            (("signing", "init", "entitlements", "path"), "other.plist"),
            (("signing", "init", "entitlements", "sha256"), "0" * 64),
            (("signing", "init", "code_directory_flags"), 0),
            (("toolchain", "mode"), "bogus"),
            (("toolchain", "prebuilt_target_binaries_allowed"), True),
            (("toolchain", "sdk", "canonical_name"), "iphonesimulator18.0"),
            (("toolchain", "sdk", "version"), "bad"),
            (("toolchain", "tooling_pin_sha256"), "0" * 64),
            (("toolchain", "target_arch"), "arm64"),
            (("blockers",), []),
            (("files", 0, "mode"), "0777"),
            (("files", 0, "owner"), "mobile:mobile"),
            (("files", 0, "sha256"), "0" * 64),
            (("files", 0, "size"), 1),
            (("files", 0, "path"), "../evil"),
        ]
        manifest_path = out / "manifest.json"
        original_manifest_bytes = manifest_path.read_bytes()
        for path, value in mutations:
            with self.subTest(mutation=path):
                mutated = mutate(path, value)
                manifest_path.write_text(
                    json.dumps(mutated, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                    encoding="utf-8",
                )
                errors = recovery.validate_recovery_output(self.fx.root, out)
                self.assertTrue(errors, msg=f"mutation {path}={value!r} was accepted")
        manifest_path.write_bytes(original_manifest_bytes)
        # Missing required field and unknown extra top-level field.
        for key in ("schema_version", "format", "signing", "toolchain", "blockers", "files", "sshd"):
            data = json.loads(json.dumps(base))
            data.pop(key)
            self.assertTrue(recovery.validate_manifest_schema(data, self.fx.root, header), key)
        data = json.loads(json.dumps(base))
        data["extra"] = 1
        self.assertTrue(recovery.validate_manifest_schema(data, self.fx.root, header))
        # Leakage scans: private marker / public key / MAC / home path in blockers.
        leak_cases = [
            "-----BEGIN " + "OPENSSH PRIVATE KEY-----",
            synthetic_key(),
            "aa:bb:cc:dd:ee:ff",
            "/home/user/secret",
            "inputs/recovery/authorized_keys",
        ]
        for leak in leak_cases:
            with self.subTest(leak=leak[:18]):
                data = mutate(("blockers",), [leak])
                errors = recovery.validate_manifest_schema(data, self.fx.root, header)
                self.assertTrue(
                    any("manifest contains" in e for e in errors),
                    msg=f"{leak!r} not caught: {errors}",
                )
        # Duplicate/unsorted/traversal files entries.
        dup = json.loads(json.dumps(base))
        dup["files"][1]["path"] = dup["files"][0]["path"]
        self.assertTrue(recovery.validate_manifest_schema(dup, self.fx.root, header))
        rev = json.loads(json.dumps(base))
        rev["files"] = list(reversed(rev["files"]))
        self.assertTrue(recovery.validate_manifest_schema(rev, self.fx.root, header))
        # Published output tampering fails verification.
        tamper_cases = []
        p = out / "payload/etc/raphael/recovery/network.conf"
        tamper_cases.append((p, p.read_bytes().replace(b"gateway=192.168.7.1", b"gateway=192.168.7.9")))
        p = out / "payload/System/Library/LaunchDaemons/org.raphael.recovery.plist"
        tamper_cases.append(
            (p, p.read_bytes().replace(b"<true/>", b"<false/>", 1).replace(b"<false/>", b"<true/>", 1))
        )
        p = out / "manifest.json"
        tamper_cases.append((p, p.read_bytes().replace(b"192.168.7.2", b"192.168.7.9", 1)))
        p = out / "payload/usr/local/libexec/raphael-recovery/ORIGIN.toml"
        tamper_cases.append((p, p.read_bytes().replace(b'version = "2024.86"', b'version = "2024.85"')))
        p = out / "payload/usr/local/libexec/raphael-recovery/init"
        tamper_cases.append((p, p.read_bytes() + b"X"))
        p = out / f"raphael-recovery-{base['version']}.tar"
        tamper_cases.append((p, p.read_bytes() + b"junk"))
        for path, mutated_bytes in tamper_cases:
            with self.subTest(tamper=str(path.relative_to(out))[:50]):
                original = path.read_bytes()
                path.write_bytes(mutated_bytes)
                errors = recovery.validate_recovery_output(self.fx.root, out)
                self.assertTrue(errors, msg=f"tamper {path} not detected")
                path.write_bytes(original)
        # Delete payload file leaves verification failure.
        target = out / "payload/etc/raphael/recovery/network.conf"
        original = target.read_bytes()
        target.unlink()
        self.assertTrue(recovery.validate_recovery_output(self.fx.root, out))
        target.write_bytes(original)

    def test_launchd_plist_validation_mutations(self) -> None:
        header = recovery.load_contract_header(self.fx.root)
        good = recovery.generate_launchd_plist(header)
        self.assertEqual(recovery.validate_launchd_plist(good, header), [])
        base = plistlib.loads(good)
        mutations = []
        for key, value in (
            ("RunAtLoad", False),
            ("KeepAlive", True),
            ("Label", "other"),
            ("UserName", "mobile"),
            ("ProgramArguments", ["/bin/sh", "-c", "/usr/local/libexec/raphael-recovery/init"]),
            ("StandardOutPath", "/tmp/x"),
            ("StandardErrorPath", "/tmp/x"),
        ):
            obj = dict(base)
            obj[key] = value
            mutations.append(plistlib.dumps(obj, sort_keys=True))
        obj = dict(base)
        obj["Extra"] = "x"
        mutations.append(plistlib.dumps(obj, sort_keys=True))
        for idx, raw in enumerate(mutations):
            with self.subTest(mutation=idx):
                self.assertTrue(recovery.validate_launchd_plist(raw, header))


class RecoveryInitCoreTest(unittest.TestCase):
    def _compiler(self) -> str:
        for name in ("clang", "gcc", "cc"):
            found = shutil.which(name)
            if found:
                return found
        self.skipTest("no host C compiler available")

    def _compile_and_run(self, source: Path | None = None) -> tuple[int, str, str]:
        compiler = self._compiler()
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "init_core_host"
            src = source or (ROOT / "image/recovery/src/init_core.c")
            cp = subprocess.run(
                [
                    compiler,
                    "-std=c11",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-O2",
                    "-I",
                    str(ROOT / "boot/common/include"),
                    "-I",
                    str(ROOT / "image/recovery/include"),
                    str(src),
                    str(ROOT / INIT_TEST_REL),
                    "-o",
                    str(exe),
                ],
                capture_output=True,
                text=True,
            )
            if cp.returncode != 0:
                return cp.returncode, cp.stdout, cp.stderr
            run = subprocess.run([str(exe)], capture_output=True, text=True)
            return run.returncode, run.stdout, run.stderr

    def test_init_core_host_tests_and_source_mutations(self) -> None:
        rc, out, err = self._compile_and_run()
        self.assertEqual(rc, 0, msg=f"{out}\n{err}")
        self.assertIn("init_core_host: PASS", out)
        original = (ROOT / "image/recovery/src/init_core.c").read_text(encoding="utf-8")
        mutations = [
            (
                "marker accepts longer token",
                "if (end - start == marker_len &&",
                "if (end - start >= marker_len &&",
            ),
            (
                "argv drops -s",
                'out->argv[4] = "-s";',
                'out->argv[4] = "-g";',
            ),
            (
                "prefix check disabled",
                "prefix != RAPHAEL_RECOVERY_NET_PREFIX_LEN",
                "prefix == 0u",
            ),
            (
                "dns failure ignored",
                "if (ops->configure_dns(ctx, net.dns) != 0)",
                "if (0 && ops->configure_dns(ctx, net.dns) != 0)",
            ),
            (
                "marker substring matches",
                "if (end - start == marker_len &&\n            memcmp(bootargs + start, marker, marker_len) == 0)",
                "if (end - start >= marker_len &&\n            memcmp(bootargs + start, marker, marker_len) == 0)",
            ),
        ]
        for label, old, new in mutations:
            with self.subTest(label=label):
                self.assertIn(old, original)
                mutated = original.replace(old, new, 1)
                with tempfile.TemporaryDirectory() as tmp:
                    src = Path(tmp) / "init_core.c"
                    src.write_text(mutated, encoding="utf-8")
                    rc, out, err = self._compile_and_run(src)
                    self.assertNotEqual(rc, 0, msg=f"mutation accepted: {label}\n{out}\n{err}")
                    # Ensure the failure is a test assertion, not a compile error.
                    self.assertTrue(
                        "FAIL" in err or "error" not in err.lower(),
                        msg=f"mutation {label} failed to compile instead of failing tests: {err}",
                    )


if __name__ == "__main__":
    unittest.main()
