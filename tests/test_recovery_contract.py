"""Host contract tests for T-M2-01 recovery diagnostic payload ABI/ADR.

These tests catch:
  - missing ADR/contract/header files or missing required decision sections
    (candidate comparison, target ABI/format, loading/init, network/DNS,
    SSH/logs, key input convention, Dropbear pin/license/build, failure/
    fallback, blockers and T-M2-02 implementation boundary);
  - source citations with missing repository paths or stale line ranges,
    or a pinned XNU commit that disagrees with pins/xnu.toml;
  - contract header constants drifting from the ADR/contract/board [usb]
    facts (network endpoint, prefix, UDP 5140, SSH port, paths, version)
    or the header failing freestanding C11 compilation;
  - Dropbear pin drift/removal (missing commit/sha256/size/tag/license,
    archive URL not bound to the tag, wrong version);
  - private key material, key-like authorizations or legacy repository
    references leaking into the new contract artifacts;
  - docs/STATUS.md, docs/ARCHITECTURE.md and boot/README.md not updated for
    the T-M2-01 contract/T-M1-15 continuation.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ADR = "docs/adr/0009-recovery-payload-abi.md"
CONTRACT = "boot/recovery/README.md"
HEADER = "boot/common/include/raphael_recovery_payload.h"
BOARD = "boards/raphael/board.toml"
PINS = "pins/tooling.toml"
STATUS = "docs/STATUS.md"
ARCH = "docs/ARCHITECTURE.md"
BOOT_README = "boot/README.md"

LOADER = importlib.machinery.SourceFileLoader(
    "raphael_check_recovery_contract", str(ROOT / "tools" / "check")
)
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC is not None
check = importlib.util.module_from_spec(SPEC)
sys.modules[LOADER.name] = check
LOADER.exec_module(check)

# Build sensitive literals at runtime so tools/check's own scanner does not
# flag this test source.
PRIVATE_KEY_MARKER = "-----BEGIN " + "OPENSSH PRIVATE KEY-----"
LEGACY_REF = "UniXNU-raphael-" + "iOS18-K20Pro"
POSIX_MAC_RE = re.compile(r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:])")
KEY_LINE_RE = re.compile(r"ssh-ed25519\s+AAAA[A-Za-z0-9+/=]{16,}")
HEADER_MACRO_RE = re.compile(
    r'^#define\s+([A-Z0-9_]+)\s+(?:"([^"]*)"|([0-9]+)u?)\s*$',
    re.MULTILINE,
)
CITATION_RE = re.compile(
    r"(?P<path>(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+):(?P<start>[1-9][0-9]*)"
    r"(?:-(?P<end>[1-9][0-9]*))?"
)
XNU_PREFIXES = ("bsd/", "config/", "osfmk/", "pexpert/", "iokit/")
REPO_PREFIXES = (
    "docs/",
    "boot/",
    "pins/",
    "boards/",
    "kernel/",
    "drivers/",
    "tools/",
    "tests/",
    "image/",
    "runtime/",
    "userland/",
)

REQUIRED_REPO_PATHS = (
    ADR,
    CONTRACT,
    HEADER,
    "pins/tooling.toml",
    "boards/raphael/board.toml",
    "docs/ARCHITECTURE.md",
    "docs/HOST-SETUP.md",
    "boot/README.md",
    "boot/device/README.md",
    "boot/common/include/raphael_boot_contract.h",
    "boards/profiles/recovery.toml",
    "kernel/subsystems/usb/manifest.toml",
    "kernel/subsystems/storage/manifest.toml",
    "kernel/patches/xnu-11215.81.4/core/0003-bind-read-only-ufs-root-to-hfs-mount.patch",
    "kernel/patches/xnu-11215.81.4/core/0004-start-usb-glue-before-root-mount.patch",
    "drivers/soc/sm8150/usb/include/sm8150_usb_glue.h",
    "drivers/soc/sm8150/usb/include/sm8150_usb_xfer.h",
    "drivers/soc/sm8150/usb/src/sm8150_usb_xnu_glue.c",
)

REQUIRED_ADR_MARKERS = (
    "# ADR-0009",
    "候选路径比较",
    "XNU/Darwin",
    "Linux initramfs",
    "目标 ABI",
    "二进制格式",
    "装载/交接",
    "init/启动入口",
    "192.168.7.2/24",
    "192.168.7.1",
    "DNS",
    "5140",
    "ue0",
    "Dropbear 2024.86",
    "MIT-style",
    "inputs/recovery/authorized_keys",
    "ssh-ed25519",
    "ldid -Cadhoc",
    "raphael_recovery=1",
    "失败与回退语义",
    "阻塞",
    "T-M2-02",
    "ifnet",
)

REQUIRED_CONTRACT_MARKERS = (
    "载荷包布局",
    "manifest.json",
    "schema_version",
    "contract_version",
    "target_abi",
    "darwin-macho-arm64",
    "ue0",
    "192.168.7.2",
    "192.168.7.1",
    "192.168.7.2/24",
    "默认路由",
    "DNS",
    "5140",
    "SSH",
    "Dropbear 2024.86",
    "2024.86",
    'PROGRAMS="dropbear"',
    "ssh-ed25519",
    "inputs/recovery/authorized_keys",
    "ldid -Cadhoc",
    "失败与回退",
    "阻塞项",
    "T-M2-02 实施边界",
    "ifnet",
)


def _read(root: Path, rel: str, overrides: dict[str, str] | None) -> str:
    if overrides and rel in overrides:
        return overrides[rel]
    return (root / rel).read_text(encoding="utf-8")


def _header_values(text: str) -> dict[str, str | int]:
    values: dict[str, str | int] = {}
    for name, string_value, int_value in HEADER_MACRO_RE.findall(text):
        values[name] = string_value if string_value or int_value == "" else int(int_value, 0)
    return values


def _check_text_sensitive(rel: str, text: str) -> list[str]:
    errors: list[str] = []
    if PRIVATE_KEY_MARKER in text:
        errors.append(f"{rel}: private key material must not appear")
    if "-----BEGIN " in text and "PRIVATE KEY-----" in text:
        errors.append(f"{rel}: private key material must not appear")
    if LEGACY_REF in text or "UniXNU-raphael-" + "next" in text:
        errors.append(f"{rel}: legacy repository reference must not appear")
    if POSIX_MAC_RE.search(text):
        errors.append(f"{rel}: MAC-like private value must not appear")
    if KEY_LINE_RE.search(text):
        errors.append(f"{rel}: concrete authorized_keys content must not appear")
    return errors


def _validate_dropbear_pin(root: Path, pins_text: str | None, adr_text: str, contract_text: str) -> list[str]:
    errors: list[str] = []
    try:
        pins = tomllib.loads(pins_text if pins_text is not None else (root / PINS).read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        return [f"pins/tooling.toml: invalid TOML: {exc}"]
    dropbear = pins.get("dropbear")
    if not isinstance(dropbear, dict):
        return ["pins/tooling.toml: missing [dropbear] recovery sshd pin"]
    string_keys = (
        "name",
        "version",
        "url",
        "tag",
        "commit",
        "archive_url",
        "archive_sha256",
        "license",
        "adr",
        "verified_with",
    )
    for key in string_keys:
        value = dropbear.get(key)
        if not isinstance(value, str) or not value.strip():
            errors.append(f"pins/tooling.toml [dropbear].{key}: missing or empty")
    commit = dropbear.get("commit")
    sha = dropbear.get("archive_sha256")
    if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}", commit):
        errors.append("pins/tooling.toml [dropbear].commit: must be 40-char lowercase hex")
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
        errors.append("pins/tooling.toml [dropbear].archive_sha256: must be 64-char lowercase hex")
    size = dropbear.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or size <= 0:
        errors.append("pins/tooling.toml [dropbear].size: must be a positive integer")
    if dropbear.get("version") != "2024.86":
        errors.append("pins/tooling.toml [dropbear].version: must be 2024.86")
    if dropbear.get("tag") != "DROPBEAR_2024.86":
        errors.append("pins/tooling.toml [dropbear].tag: must be DROPBEAR_2024.86")
    archive_url = dropbear.get("archive_url")
    if isinstance(archive_url, str) and isinstance(dropbear.get("tag"), str):
        if dropbear["tag"] not in archive_url:
            errors.append("pins/tooling.toml [dropbear].archive_url: must be bound to the tag")
    if isinstance(dropbear.get("url"), str) and not dropbear["url"].startswith("https://"):
        errors.append("pins/tooling.toml [dropbear].url: must be https")
    if isinstance(dropbear.get("archive_url"), str) and not dropbear["archive_url"].startswith("https://"):
        errors.append("pins/tooling.toml [dropbear].archive_url: must be https")
    license_text = dropbear.get("license")
    if isinstance(license_text, str):
        if "MIT" not in license_text or "public domain" not in license_text:
            errors.append("pins/tooling.toml [dropbear].license: must record MIT-style + public domain components")
    adr_rel = dropbear.get("adr")
    if isinstance(adr_rel, str) and not (root / adr_rel).is_file():
        errors.append(f"pins/tooling.toml [dropbear].adr: referenced file missing: {adr_rel}")
    combined = adr_text + "\n" + contract_text
    for key in ("version", "tag", "commit", "archive_sha256"):
        value = dropbear.get(key)
        if isinstance(value, str) and value not in combined:
            errors.append(f"ADR/contract must cite Dropbear pin [dropbear].{key} = {value}")
    if isinstance(dropbear.get("size"), int):
        if str(dropbear["size"]) not in combined and "2,838,980" not in combined:
            errors.append("ADR/contract must record Dropbear archive size")
    return errors


def validate_recovery_contract(root: Path, overrides: dict[str, str] | None = None) -> list[str]:
    errors: list[str] = []
    for rel in REQUIRED_REPO_PATHS:
        if overrides and rel in overrides:
            continue
        if not (root / rel).is_file():
            errors.append(f"missing required recovery contract file: {rel}")
    if errors:
        return errors

    adr_text = _read(root, ADR, overrides)
    contract_text = _read(root, CONTRACT, overrides)
    header_text = _read(root, HEADER, overrides)
    board_text = _read(root, BOARD, overrides)
    pins_text = _read(root, PINS, overrides)

    for label, text, markers in (
        (ADR, adr_text, REQUIRED_ADR_MARKERS),
        (CONTRACT, contract_text, REQUIRED_CONTRACT_MARKERS),
    ):
        for marker in markers:
            if marker not in text:
                errors.append(f"{label}: missing required contract content {marker!r}")

    adr_lines = adr_text.splitlines()
    if not adr_lines or "# ADR-0009" not in adr_lines[0]:
        errors.append(f"{ADR}: first line must be the ADR-0009 title")

    # Pinned XNU commit consistency.
    try:
        pins_xnu = tomllib.loads((root / "pins" / "xnu.toml").read_text(encoding="utf-8"))
        xnu_commit = pins_xnu["xnu"]["commit"]
    except Exception as exc:  # noqa: BLE001
        errors.append(f"pins/xnu.toml: cannot read pinned xnu commit: {exc}")
        xnu_commit = None
    if xnu_commit and xnu_commit not in adr_text and xnu_commit not in contract_text:
        errors.append("ADR/contract must cite the pinned XNU commit from pins/xnu.toml")

    # Cite format and repo path/line-range validation (XNU paths are verified
    # by the pinned XNU workflow, not fetched by host tests).
    for label, text in ((ADR, adr_text), (CONTRACT, contract_text)):
        for match in CITATION_RE.finditer(text):
            path = match.group("path")
            start = int(match.group("start"))
            end = int(match.group("end") or match.group("start"))
            if end < start:
                errors.append(f"{label}: invalid line range citation {match.group(0)!r}")
                continue
            if path.startswith(XNU_PREFIXES):
                continue
            if any(path.startswith(prefix) for prefix in REPO_PREFIXES):
                candidate = root / path
                if overrides and path in overrides:
                    line_count = len(overrides[path].splitlines())
                elif candidate.is_file():
                    line_count = len(candidate.read_text(encoding="utf-8").splitlines())
                else:
                    errors.append(f"{label}: cited repository path does not exist: {path}")
                    continue
                if end > line_count:
                    errors.append(
                        f"{label}: citation {match.group(0)!r} exceeds file length {line_count}"
                    )
    # Explicit path citations without line numbers that must exist.
    for rel in (
        "docs/adr/0009-recovery-payload-abi.md",
        "boot/common/include/raphael_recovery_payload.h",
        "boot/common/include/raphael_boot_contract.h",
        "boot/device/README.md",
        "docs/ARCHITECTURE.md",
        "docs/HOST-SETUP.md",
        "kernel/subsystems/usb/manifest.toml",
        "kernel/subsystems/storage/manifest.toml",
    ):
        if rel not in adr_text + "\n" + contract_text:
            errors.append(f"ADR/contract missing source reference {rel}")

    # Header constant sync with contract and board [usb].
    macros = _header_values(header_text)
    expected = {
        "RAPHAEL_RECOVERY_PAYLOAD_CONTRACT_VERSION": 1,
        "RAPHAEL_RECOVERY_TARGET_ABI_DARWIN_MACHO_ARM64": 1,
        "RAPHAEL_RECOVERY_PAYLOAD_FORMAT_USTAR": 1,
        "RAPHAEL_RECOVERY_NET_IFNAME": "ue0",
        "RAPHAEL_RECOVERY_NET_DEVICE_IPV4": "192.168.7.2",
        "RAPHAEL_RECOVERY_NET_HOST_IPV4": "192.168.7.1",
        "RAPHAEL_RECOVERY_NET_PREFIX_LEN": 24,
        "RAPHAEL_RECOVERY_NET_GATEWAY_IPV4": "192.168.7.1",
        "RAPHAEL_RECOVERY_NET_DNS_IPV4": "192.168.7.1",
        "RAPHAEL_RECOVERY_LOG_UDP_PORT": 5140,
        "RAPHAEL_RECOVERY_SSH_PORT": 22,
        "RAPHAEL_RECOVERY_PROFILE_BOOTARG": "raphael_recovery=1",
        "RAPHAEL_RECOVERY_PROFILE_MARKER": "raphael_recovery",
    }
    for name, want in expected.items():
        got = macros.get(name)
        if got != want:
            errors.append(f"{HEADER}: {name} must be {want!r}, got {got!r}")
    for name in (
        "RAPHAEL_RECOVERY_INIT_PATH",
        "RAPHAEL_RECOVERY_SSHD_PATH",
        "RAPHAEL_RECOVERY_CONFIG_DIR",
        "RAPHAEL_RECOVERY_NETWORK_CONFIG_PATH",
        "RAPHAEL_RECOVERY_AUTHORIZED_KEYS_PATH",
        "RAPHAEL_RECOVERY_LAUNCHD_PLIST_PATH",
        "RAPHAEL_RECOVERY_RUNTIME_DIR",
        "RAPHAEL_RECOVERY_LOG_DIR",
    ):
        value = macros.get(name)
        if not isinstance(value, str) or not value.startswith("/"):
            errors.append(f"{HEADER}: {name} must be an absolute path string")
    if not re.search(
        r"(?:_Static_assert|RAPHAEL_RECOVERY_STATIC_ASSERT)\s*\(\s*"
        r"RAPHAEL_RECOVERY_PAYLOAD_CONTRACT_VERSION\s*==\s*1u",
        header_text,
    ):
        errors.append(f"{HEADER}: missing contract version static assertion")
    for token in (
        'RAPHAEL_RECOVERY_NET_IFNAME "ue0"',
        'RAPHAEL_RECOVERY_NET_DEVICE_IPV4 "192.168.7.2"',
        'RAPHAEL_RECOVERY_NET_HOST_IPV4 "192.168.7.1"',
        'RAPHAEL_RECOVERY_PROFILE_BOOTARG "raphael_recovery=1"',
    ):
        if token not in header_text:
            errors.append(f"{HEADER}: missing frozen constant {token}")

    try:
        board = tomllib.loads(board_text)
        usb = board["usb"]
    except Exception as exc:  # noqa: BLE001
        errors.append(f"{BOARD}: cannot parse [usb] facts: {exc}")
        usb = {}
    if usb:
        for field, macro in (
            ("host_address", "RAPHAEL_RECOVERY_NET_HOST_IPV4"),
            ("device_address", "RAPHAEL_RECOVERY_NET_DEVICE_IPV4"),
        ):
            if usb.get(field) != macros.get(macro):
                errors.append(
                    f"{BOARD} [usb].{field} ({usb.get(field)!r}) != {HEADER} {macro} ({macros.get(macro)!r})"
                )
        if usb.get("log_udp_port") != macros.get("RAPHAEL_RECOVERY_LOG_UDP_PORT"):
            errors.append(f"{BOARD} [usb].log_udp_port != {HEADER} RAPHAEL_RECOVERY_LOG_UDP_PORT")
    if "/24" not in contract_text or "255.255.255.0" not in contract_text:
        errors.append(f"{CONTRACT}: missing /24 prefix subnet contract")
    if "raphael_recovery=1" not in contract_text or "登录" not in contract_text:
        errors.append(f"{CONTRACT}: missing recovery profile marker/login contract")

    errors.extend(_validate_dropbear_pin(root, pins_text, adr_text, contract_text))
    for rel, text in ((ADR, adr_text), (CONTRACT, contract_text), (HEADER, header_text)):
        errors.extend(_check_text_sensitive(rel, text))

    # Required source/build/verification decisions.
    if "未登记" not in contract_text and "待登记" not in adr_text:
        errors.append("ADR/contract must state the recovery profile marker is pending registration")
    if "T-M2-10" not in adr_text or "T-M2-10" not in contract_text:
        errors.append("ADR/contract must record the T-M2-10 toolchain prerequisite")
    if "ifnet" not in contract_text or "ue0" not in contract_text:
        errors.append("contract must record the missing USB ECM ifnet bridge")
    if "L0" not in contract_text or "L5" not in contract_text:
        errors.append("contract must define verification layers L0-L6")
    return errors


class RecoveryContractValidationTest(unittest.TestCase):
    def test_repository_recovery_contract_is_valid(self) -> None:
        errors = validate_recovery_contract(ROOT)
        self.assertEqual(errors, [], msg="\n".join(errors))

    def test_missing_adr_or_contract_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docs" / "adr").mkdir(parents=True)
            (root / "boot" / "recovery").mkdir(parents=True)
            (root / "boot" / "common" / "include").mkdir(parents=True)
            errors = validate_recovery_contract(root)
            self.assertTrue(any("missing required recovery contract file" in e for e in errors), errors)

    def test_mutated_adr_or_contract_fails(self) -> None:
        adr = (ROOT / ADR).read_text(encoding="utf-8")
        contract = (ROOT / CONTRACT).read_text(encoding="utf-8")
        header = (ROOT / HEADER).read_text(encoding="utf-8")
        pins = (ROOT / PINS).read_text(encoding="utf-8")

        mutations = [
            ("missing candidate comparison", {ADR: adr.replace("候选路径比较", "")}, "候选路径比较"),
            ("missing Linux initramfs candidate", {ADR: adr.replace("Linux initramfs", "")}, "Linux initramfs"),
            ("missing ue0 network", {CONTRACT: contract.replace("ue0", "eth0")}, "ue0"),
            ("missing subnet /24", {CONTRACT: contract.replace("192.168.7.2/24", "192.168.7.2")}, "/24"),
            ("missing DNS", {CONTRACT: contract.replace("DNS", "resolver")}, "DNS"),
            ("missing Dropbear version", {ADR: adr.replace("Dropbear 2024.86", "Dropbear")}, "Dropbear 2024.86"),
            ("missing key input convention", {ADR: adr.replace("inputs/recovery/authorized_keys", "somewhere")}, "inputs/recovery/authorized_keys"),
            ("missing blocker", {ADR: adr.replace("阻塞", "备注")}, "阻塞"),
            ("missing T-M2-02 boundary", {CONTRACT: contract.replace("T-M2-02 实施边界", "后续")}, "T-M2-02 实施边界"),
            ("missing ifnet gap", {CONTRACT: contract.replace("ifnet", "netdev")}, "ifnet"),
            ("private key leak", {CONTRACT: contract + "\n" + PRIVATE_KEY_MARKER + "\n"}, "private key material"),
            (
                "legacy repo leak",
                {CONTRACT: contract + "\n" + LEGACY_REF + "\n"},
                "legacy repository reference",
            ),
            (
                "concrete authorized key leak",
                {CONTRACT: contract + "\nssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA\n"},
                "concrete authorized_keys content",
            ),
        ]
        for label, overrides, needle in mutations:
            with self.subTest(label=label):
                errors = validate_recovery_contract(ROOT, overrides=overrides)
                self.assertTrue(
                    any(needle in e for e in errors),
                    msg=f"{label}: expected {needle!r} in errors, got {errors}",
                )

    def test_mutated_header_constants_fail(self) -> None:
        header = (ROOT / HEADER).read_text(encoding="utf-8")
        pins = (ROOT / PINS).read_text(encoding="utf-8")
        for label, old, new in (
            ("contract version", "RAPHAEL_RECOVERY_PAYLOAD_CONTRACT_VERSION 1u", "RAPHAEL_RECOVERY_PAYLOAD_CONTRACT_VERSION 2u"),
            ("device ipv4", 'RAPHAEL_RECOVERY_NET_DEVICE_IPV4 "192.168.7.2"', 'RAPHAEL_RECOVERY_NET_DEVICE_IPV4 "10.0.0.2"'),
            ("prefix len", "RAPHAEL_RECOVERY_NET_PREFIX_LEN 24u", "RAPHAEL_RECOVERY_NET_PREFIX_LEN 16u"),
            ("ssh port", "RAPHAEL_RECOVERY_SSH_PORT 22u", "RAPHAEL_RECOVERY_SSH_PORT 2222u"),
            ("profile marker", 'RAPHAEL_RECOVERY_PROFILE_BOOTARG "raphael_recovery=1"', 'RAPHAEL_RECOVERY_PROFILE_BOOTARG "raphael_recovery=0"'),
        ):
            with self.subTest(label=label):
                self.assertIn(old, header)
                errors = validate_recovery_contract(ROOT, overrides={HEADER: header.replace(old, new, 1)})
                self.assertTrue(errors, msg=f"{label}: mutation should fail validation")
        del pins

    def test_mutated_stale_citation_fails(self) -> None:
        contract = (ROOT / CONTRACT).read_text(encoding="utf-8")
        mutated = contract.replace("boards/raphael/board.toml:359-399", "boards/raphael/board.toml:9999-10000")
        self.assertNotEqual(contract, mutated)
        errors = validate_recovery_contract(ROOT, overrides={CONTRACT: mutated})
        self.assertTrue(any("exceeds file length" in e or "does not exist" in e for e in errors), errors)

    def test_mutated_dropbear_pin_fails(self) -> None:
        pins = (ROOT / PINS).read_text(encoding="utf-8")
        for label, old, new in (
            ("missing commit", 'commit = "155639d40113a8ffc61aff3078e49f6e20090481"', 'commit = ""'),
            ("wrong sha", 'archive_sha256 = "d16285f0233a2400a84affa0235e34a71c660908079c639fdef889c2e90c9f5f"', 'archive_sha256 = "deadbeef"'),
            ("empty tag", 'tag = "DROPBEAR_2024.86"', 'tag = ""'),
            ("archive url unbound", 'archive_url = "https://codeload.github.com/mkj/dropbear/tar.gz/refs/tags/DROPBEAR_2024.86"', 'archive_url = "https://example.com/archive.tar.gz"'),
            ("missing license", 'license = "MIT-style (Dropbear) + public domain (LibTomCrypt/LibTomMath) + BSD-2-Clause/OpenSSH/PuTTY-derived components"', 'license = ""'),
        ):
            with self.subTest(label=label):
                self.assertIn(old, pins)
                errors = validate_recovery_contract(ROOT, overrides={PINS: pins.replace(old, new, 1)})
                self.assertTrue(errors, msg=f"{label}: pin mutation should fail validation")

    def test_header_compiles_freestanding(self) -> None:
        compiler = shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")
        if compiler is None:
            self.skipTest("no host C compiler available")
        source = (
            "#include <stddef.h>\n"
            '#include "raphael_recovery_payload.h"\n'
            "_Static_assert(RAPHAEL_RECOVERY_NET_PREFIX_LEN == 24u, \"prefix\");\n"
            "int raphael_recovery_contract_probe(void) {\n"
            "    return (int)(sizeof(RAPHAEL_RECOVERY_NET_IFNAME) - 1u) +\n"
            "           RAPHAEL_RECOVERY_LOG_UDP_PORT + RAPHAEL_RECOVERY_SSH_PORT;\n"
            "}\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / "probe.c"
            obj = Path(tmp) / "probe.o"
            src.write_text(source, encoding="utf-8")
            cp = subprocess.run(
                [
                    compiler,
                    "-std=c11",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-ffreestanding",
                    "-fno-builtin",
                    "-fno-stack-protector",
                    "-I",
                    str(ROOT / "boot" / "common" / "include"),
                    "-c",
                    str(src),
                    "-o",
                    str(obj),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(cp.returncode, 0, msg=f"header compile failed:\n{cp.stderr}")
            self.assertNotIn(PRIVATE_KEY_MARKER, src.read_text(encoding="utf-8"))

    def test_docs_status_and_architecture_updated(self) -> None:
        status = (ROOT / "docs/archive/status-2026-12.md").read_text(encoding="utf-8")
        for token in (
            "T-M2-01",
            "0009-recovery-payload-abi",
            "boot/recovery/README.md",
            "raphael_recovery_payload.h",
            "T-M1-15",
            "T-M2-02",
            "ifnet",
            "T-M2-10",
        ):
            self.assertIn(token, status, f"docs/STATUS.md missing {token!r}")
        arch = (ROOT / ARCH).read_text(encoding="utf-8")
        for token in (
            "boot/recovery/",
            "image/recovery/",
            "0009-recovery-payload-abi.md",
            "0009-…",
        ):
            self.assertIn(token, arch, f"docs/ARCHITECTURE.md missing {token!r}")
        boot_readme = (ROOT / BOOT_README).read_text(encoding="utf-8")
        self.assertIn("boot/recovery/", boot_readme)
        self.assertIn("image/recovery/", boot_readme)
        self.assertIn("0009", (ROOT / "pins" / "tooling.toml").read_text(encoding="utf-8"))

    def test_new_files_pass_repository_static_checks(self) -> None:
        for rel in (ADR, CONTRACT, HEADER, "pins/tooling.toml"):
            self.assertEqual(check.check_path(rel), [], rel)
            text = (ROOT / rel).read_text(encoding="utf-8")
            self.assertEqual(check.check_text(rel, text), [], rel)


if __name__ == "__main__":
    unittest.main()
