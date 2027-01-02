"""Host tests for the T-M3-04 WCN3990 EDL TLV download core.

These tests catch:
  - protocol constants drifting from the pinned Linux btqca.h/btqca.c
    values (opcodes, tag ids, 243-byte segment cap, 4/24/12-byte header
    sizes, download modes), or the freestanding C core growing libc
    dependencies that would break kernel linking;
  - type_len extraction with type and length fields swapped, wrong LE
    byte order in the 24-byte patch header or the 12-byte NVM tag
    headers, and size_t underflow on NVM lengths shorter than one tag
    header;
  - WCN3990 NVM overrides written at the WCN3991 byte positions (the
    baud rate into tag data[1] instead of data[2]), missing 0x80/0x01
    masks, or tag length validation gaps;
  - segment plans whose slices do not reproduce the file byte-for-byte,
    exceed 243 bytes, or miss the last-segment forced
    QCA_SKIP_EVT_NONE ack rule;
  - segment packets that deviate from the exact 01 00 FC <len> 1E
    <seg> wire layout, that are not byte-identical to the T-M3-02
    hci_h4_encode_cmd(0xFC00, ...) output, or that write past the
    output capacity;
  - response checks accepting wrong cresp/rtype/plen/framing or a
    nonzero tlv_seg_resp.result (the defect the pinned reference has:
    it only logs a failing result);
  - outputs (buffers, meta structs) mutated by failing calls;
  - buffer overruns / undefined behaviour (strict UBSan run always; ASan
    run whenever the host can map the ASan shadow - the current dev host
    cannot, verified with a minimal probe, so that run is skipped with
    an explicit reason there and still executes in CI where CI=true
    forbids the skip);
  - any of the five seeded C source mutations (WCN3990 baud rate at the
    WCN3991 position, segment cap 243->255, nonzero-result rejection
    weakened, type_len type/length extraction swapped, last-segment
    forced ack removed) silently passing.
"""
from __future__ import annotations

import os
import re
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODULE_DIR = ROOT / "drivers" / "protocol" / "btqca-core"
HEADER = MODULE_DIR / "include" / "btqca_core.h"
SOURCE = MODULE_DIR / "src" / "btqca_core.c"
HOST_TEST = MODULE_DIR / "tests" / "test_btqca_core.c"
README = MODULE_DIR / "README.md"

# T-M3-02 hci-core, READ-ONLY cross-verification dependency: never
# modified by this module, only compiled into the xcross/fuzz binaries.
HCI_MODULE_DIR = ROOT / "drivers" / "protocol" / "hci-core"
HCI_SOURCE = HCI_MODULE_DIR / "src" / "hci_core.c"

INCLUDES = [MODULE_DIR / "include", HCI_MODULE_DIR / "include"]

# -fno-builtin keeps clang from folding the source's inline loops into
# memset/memcpy calls, which would add libc symbols to the object.
FLAGS = [
    "-std=c11",
    "-O2",
    "-fno-builtin",
    "-Wall",
    "-Wextra",
    "-Werror",
    "-Wsign-conversion",
]

ON_CI = os.environ.get("CI", "").strip().lower() == "true"


def _compiler() -> str | None:
    return shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")


def _compile(compiler: str, out: Path, *sources: Path) -> subprocess.CompletedProcess:
    cmd = [compiler, *FLAGS]
    for inc in INCLUDES:
        cmd.append(f"-I{inc}")
    cmd += [*[str(p) for p in sources], "-o", str(out)]
    return subprocess.run(cmd, capture_output=True, text=True)


def _compile_and_run(compiler: str, out: Path, *sources: Path,
                     argv: list[str] | None = None,
                     stdin: bytes | None = None) -> subprocess.CompletedProcess:
    built = _compile(compiler, out, *sources)
    if built.returncode != 0:
        return built
    return subprocess.run([str(out), *(argv or [])], input=stdin,
                          capture_output=True)


def _compile_and_run_sanitized(compiler: str, out: Path, extra: list[str],
                               argv: list[str] | None = None,
                               stdin: bytes | None = None
                               ) -> subprocess.CompletedProcess:
    built = subprocess.run(
        [compiler, *FLAGS, *extra,
         *[f"-I{inc}" for inc in INCLUDES],
         str(SOURCE), str(HCI_SOURCE), str(HOST_TEST), "-o", str(out)],
        capture_output=True, text=True,
    )
    if built.returncode != 0:
        return built
    return subprocess.run([str(out), *(argv or [])], input=stdin,
                          capture_output=True)


class _XorShift32:
    """Deterministic PRNG independent of the stdlib random implementation."""

    def __init__(self, seed: int) -> None:
        self.state = seed & 0xFFFFFFFF or 0x9E3779B9

    def next(self) -> int:
        s = self.state
        s ^= (s << 13) & 0xFFFFFFFF
        s ^= s >> 17
        s ^= (s << 5) & 0xFFFFFFFF
        self.state = s
        return s

    def below(self, bound: int) -> int:
        return self.next() % bound

    def choice(self, values: list[int]) -> int:
        return values[self.below(len(values))]


class BtqcaCoreSourceContractTest(unittest.TestCase):
    def test_header_constants_match_pinned_protocol_values(self) -> None:
        # Values asserted as literals from the pinned Linux sources
        # (btqca.h:8-89), never computed from the C header.
        text = HEADER.read_text(encoding="utf-8")
        macros = dict(re.findall(
            r"^#define[ \t]+([A-Z0-9_]+)[ \t]+(0x[0-9a-fA-F]+u?|\d+u?)[ \t]*$",
            text, re.MULTILINE,
        ))

        def value(name: str) -> int:
            self.assertIn(name, macros, msg=f"missing macro {name}")
            return int(macros[name].rstrip("uU"), 0)

        self.assertEqual(value("BTQCA_EDL_PATCH_CMD_OPCODE"), 0xFC00)
        self.assertEqual(value("BTQCA_EDL_NVM_ACCESS_OPCODE"), 0xFC0B)
        self.assertEqual(value("BTQCA_EDL_PATCH_TLV_REQ_CMD"), 0x1E)
        self.assertEqual(value("BTQCA_MAX_SIZE_PER_TLV_SEGMENT"), 243)
        self.assertEqual(value("BTQCA_TAG_ID_BD_ADDR"), 2)
        self.assertEqual(value("BTQCA_TAG_ID_HCI"), 17)
        self.assertEqual(value("BTQCA_TAG_ID_DEEP_SLEEP"), 27)
        self.assertEqual(value("BTQCA_TLV_TYPE_PATCH"), 1)
        self.assertEqual(value("BTQCA_TLV_TYPE_NVM"), 2)
        self.assertEqual(value("BTQCA_TLV_TYPE_MULTI"), 4)
        self.assertEqual(value("BTQCA_TLV_TYPE_HDR_SIZE"), 4)
        self.assertEqual(value("BTQCA_TLV_TYPE_PATCH_HDR_SIZE"), 24)
        self.assertEqual(value("BTQCA_TLV_TYPE_NVM_HDR_SIZE"), 12)
        self.assertEqual(value("BTQCA_H4_EVT"), 0x04)
        self.assertEqual(value("BTQCA_HCI_EV_VENDOR"), 0xFF)
        self.assertEqual(value("BTQCA_EDL_CMD_REQ_RES_EVT"), 0x00)
        self.assertEqual(value("BTQCA_EDL_TVL_DNLD_RES_EVT"), 0x04)
        self.assertEqual(value("BTQCA_SKIP_EVT_NONE"), 0)
        self.assertEqual(value("BTQCA_SKIP_EVT_VSE"), 1)
        self.assertEqual(value("BTQCA_SKIP_EVT_CC"), 2)
        self.assertEqual(value("BTQCA_SKIP_EVT_VSE_CC"), 3)
        self.assertEqual(value("BTQCA_BAUDRATE_MAX"), 18)
        self.assertEqual(value("BTQCA_BAUDRATE_AUTO"), 0xFE)

    def test_c_core_is_freestanding_without_libc(self) -> None:
        header_text = HEADER.read_text(encoding="utf-8")
        source_text = SOURCE.read_text(encoding="utf-8")
        self.assertEqual(
            sorted(re.findall(r"^\s*#\s*include\s+<([^>]+)>", header_text,
                              re.MULTILINE)),
            ["stdbool.h", "stddef.h", "stdint.h"],
        )
        self.assertEqual(
            re.findall(r'^\s*#\s*include\s+[<"].*$', source_text, re.MULTILINE),
            ['#include "btqca_core.h"'],
            msg="source must include only its own header",
        )
        for forbidden in ("malloc", "calloc", "realloc", "free(", "memcpy",
                          "memset", "memmove", "stdio", "stdlib",
                          "string.h"):
            self.assertNotIn(forbidden, source_text,
                             msg=f"portable core must not use {forbidden}")

    def test_readme_documents_key_contract_decisions(self) -> None:
        text = README.read_text(encoding="utf-8")
        for needle in (
            "243",
            "data[2]",
            "WCN3990",
            "QCA_SKIP_EVT_NONE",
            "BTQCA_ERR_BAD_RESULT",
            "successful skip",
            "not HCI vendor commands",
            "UART glue",
            "btqca.c:461",
            "btqca.c:597-599",
        ):
            self.assertIn(needle, text, msg=f"README must document {needle}")


class BtqcaCoreBuildTest(unittest.TestCase):
    def setUp(self) -> None:
        self.compiler = _compiler()
        if self.compiler is None:
            self.skipTest("no host C compiler available")

    def test_host_test_baseline_compiles_warning_free_and_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = _compile_and_run(
                self.compiler, Path(tmp) / "btqca_core_host",
                SOURCE, HCI_SOURCE, HOST_TEST,
            )
            self.assertEqual(
                result.returncode, 0,
                msg=f"baseline build/run failed:\n"
                    f"{result.stderr.decode(errors='replace')}",
            )
            self.assertIn(b"PASS btqca_core_host", result.stdout)

    def test_freestanding_object_has_zero_undefined_symbols(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            obj = Path(tmp) / "btqca_core.o"
            built = subprocess.run(
                [self.compiler, *FLAGS, "-ffreestanding",
                 f"-I{MODULE_DIR / 'include'}", "-c", str(SOURCE),
                 "-o", str(obj)],
                capture_output=True, text=True,
            )
            self.assertEqual(built.returncode, 0,
                             msg=f"object build failed:\n{built.stderr}")
            nm = shutil.which("llvm-nm") or shutil.which("nm")
            self.assertIsNotNone(nm, msg="nm required for symbol check")
            symbols = subprocess.run([nm, "-u", str(obj)],
                                     capture_output=True, text=True)
            self.assertEqual(symbols.returncode, 0, msg=symbols.stderr)
            undefined = [line for line in symbols.stdout.splitlines()
                         if line.strip()]
            self.assertEqual(
                undefined, [],
                msg="freestanding core object must have no undefined symbols",
            )

    def test_undefined_behavior_sanitizer_run_is_clean(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = _compile_and_run_sanitized(
                self.compiler, Path(tmp) / "btqca_core_ubsan",
                ["-g", "-fsanitize=undefined", "-fno-sanitize-recover=all"],
            )
            self.assertEqual(
                result.returncode, 0,
                msg=f"UBSan build/run failed:\n"
                    f"{result.stderr.decode(errors='replace')}",
            )
            self.assertIn(b"PASS btqca_core_host", result.stdout)

    def test_address_sanitizer_run_is_clean_or_environment_skip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = _compile_and_run_sanitized(
                self.compiler, Path(tmp) / "btqca_core_asan",
                ["-g", "-fsanitize=address,undefined",
                 "-fno-sanitize-recover=all"],
            )
            if result.returncode != 0 and (
                b"AddressSanitizer failed to allocate" in result.stderr
            ):
                if ON_CI:
                    self.fail(
                        "CI runners must execute the ASan build (CI=true "
                        "forbids skipping); the shadow mapping failure is "
                        "not acceptable there"
                    )
                # Prove the environment limitation with a minimal probe:
                # if even `int main(void){return 0;}` cannot map the ASan
                # shadow, this is a host kernel limitation, not a defect
                # of the code under test. CI executes the real run.
                probe_c = Path(tmp) / "probe.c"
                probe_c.write_text("int main(void){return 0;}\n",
                                   encoding="utf-8")
                probe_bin = Path(tmp) / "probe"
                subprocess.run(
                    [self.compiler, "-g", "-fsanitize=address",
                     str(probe_c), "-o", str(probe_bin)],
                    capture_output=True, text=True,
                )
                probe = subprocess.run([str(probe_bin)], capture_output=True)
                self.assertNotEqual(
                    probe.returncode, 0,
                    msg="minimal probe ran, so the ASan failure above is a "
                        "real defect, not an environment limitation",
                )
                self.assertIn(b"AddressSanitizer failed to allocate",
                              probe.stderr)
                self.skipTest(
                    "host cannot map the ASan shadow (verified with a "
                    "minimal probe); the ASan build runs on CI runners"
                )
            self.assertEqual(
                result.returncode, 0,
                msg=f"ASan/UBSan run failed:\n"
                    f"{result.stderr.decode(errors='replace')}",
            )
            self.assertNotIn(b"ERROR: AddressSanitizer", result.stderr)
            self.assertNotIn(b"runtime error", result.stderr)

    def test_xcross_segment_packets_match_hci_core_encode_cmd(self) -> None:
        """Byte-equality cross verification: btqca_segment_encode_cmd
        output must equal hci_h4_encode_cmd(opcode=0xFC00,
        params=[0x1E, seg_size] + data) from the read-only T-M3-02
        hci-core for seg_size 1/241/242/243."""
        with tempfile.TemporaryDirectory() as tmp:
            result = _compile_and_run(
                self.compiler, Path(tmp) / "btqca_core_xcross",
                SOURCE, HCI_SOURCE, HOST_TEST, argv=["xcross"],
            )
            self.assertEqual(
                result.returncode, 0,
                msg=f"xcross build/run failed:\n"
                    f"{result.stderr.decode(errors='replace')}",
            )
            self.assertIn(b"PASS btqca_core_xcross", result.stdout)

    def test_fuzz_2000_random_streams_no_crash(self) -> None:
        rng = _XorShift32(0xB7C0DE)
        blob = bytearray()
        for _ in range(2000):
            target = rng.below(1200)
            body = bytearray()
            while len(body) < target:
                r = rng.below(8)
                if r == 0:
                    # Plausible TLV header words (type 1/2/4 with various
                    # lengths) mixed into the noise.
                    body += struct.pack(
                        "<I",
                        rng.choice([1, 2, 4, 0x1801, 0x3F02, 0x0104,
                                    (rng.next() & 0xFFFFFF) << 8]),
                    )
                elif r == 1:
                    body += struct.pack(
                        "<H",
                        rng.choice([2, 17, 27, 99, 12, 0, 0xFFFF]),
                    )
                else:
                    body.append(rng.next() & 0xFF)
            body = body[:target]
            blob += len(body).to_bytes(4, "little")
            blob += body
        with tempfile.TemporaryDirectory() as tmp:
            result = _compile_and_run_sanitized(
                self.compiler, Path(tmp) / "btqca_core_fuzz",
                ["-g", "-fsanitize=undefined", "-fno-sanitize-recover=all"],
                argv=["fuzz"],
                stdin=bytes(blob),
            )
            self.assertEqual(
                result.returncode, 0,
                msg=f"fuzz run failed:\n{result.stderr.decode(errors='replace')}",
            )
            self.assertIn(b"PASS btqca_core_fuzz", result.stdout)


class BtqcaCoreMutationTest(unittest.TestCase):
    """Each mutation compiles (rc == 0) and must fail the host test at
    runtime with a FAIL: diagnostic, proving the test suite catches the
    seeded defect."""

    def setUp(self) -> None:
        self.compiler = _compiler()
        if self.compiler is None:
            self.skipTest("no host C compiler available")

    def _mutate_source(self, old: str, new: str, defect: str) -> None:
        source_text = SOURCE.read_text(encoding="utf-8")
        self.assertEqual(
            source_text.count(old), 1,
            msg=f"mutation anchor for {defect} must match exactly once",
        )
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            mutated = source_text.replace(old, new, 1)
            (work / "btqca_core.c").write_text(mutated, encoding="utf-8")
            built = _compile(
                self.compiler, work / "mutated",
                work / "btqca_core.c", HCI_SOURCE, HOST_TEST,
            )
            self.assertEqual(
                built.returncode, 0,
                msg=f"mutated source must still compile for {defect}:\n"
                    f"{built.stderr}",
            )
            result = subprocess.run([str(work / "mutated")],
                                    capture_output=True)
            self.assertNotEqual(
                result.returncode, 0,
                msg=f"host test must fail when {defect}\n"
                    f"stdout={result.stdout.decode(errors='replace')}",
            )
            combined = result.stdout + result.stderr
            self.assertIn(
                b"FAIL:", combined,
                msg=f"mutation for {defect} must fail at a runtime assertion",
            )

    def test_mutation_writes_baud_rate_at_wcn3991_position(self) -> None:
        # WCN3990 must write tag data[2]; the swap makes the 3991 branch
        # write data[2] and the WCN3990 branch write data[1].
        self._mutate_source(
            "                    data[1] = nvm_baud_rate;\n"
            "                } else {\n"
            "                    data[2] = nvm_baud_rate;\n",
            "                    data[2] = nvm_baud_rate;\n"
            "                } else {\n"
            "                    data[1] = nvm_baud_rate;\n",
            "WCN3990 baud rate is written at the WCN3991 tag offset",
        )

    def test_mutation_raises_segment_cap_to_255(self) -> None:
        self._mutate_source(
            "    cap = BTQCA_MAX_SIZE_PER_TLV_SEGMENT;",
            "    cap = 255;",
            "segment slices exceed the pinned 243-byte cap",
        )

    def test_mutation_weakens_nonzero_result_rejection(self) -> None:
        # The intentional tightening over btqca.c:501-504 is removed for
        # small nonzero results: result=1 would be accepted again.
        self._mutate_source(
            "    if (ev[5] != 0x00u) {",
            "    if (ev[5] > 0x80u) {",
            "nonzero tlv_seg_resp.result below 0x81 is accepted",
        )

    def test_mutation_swaps_type_len_field_extraction(self) -> None:
        # btqca.c:353-356: type = type_len & 0xff, length = type_len >> 8.
        self._mutate_source(
            "    *type = type_len & 0xffu;",
            "    *type = (type_len >> 8) & 0xffu;",
            "TLV header type and length fields are extracted swapped",
        )

    def test_mutation_drops_last_segment_forced_ack(self) -> None:
        # btqca.c:597-599: the last segment always expects an ack.
        self._mutate_source(
            "    if (remain == n || n < cap) {",
            "    if (n > remain) {",
            "the last segment keeps the download mode instead of "
            "forcing an ack",
        )


if __name__ == "__main__":
    unittest.main()
