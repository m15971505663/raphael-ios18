"""Host tests for the T-M3-02 HCI/H4 framing codec core.

These tests catch:
  - H4 indicator/IBS/event constants drifting from the pinned protocol
    values, or the freestanding C core growing libc dependencies
    (malloc/memcpy/... includes or calls) that would break kernel linking;
  - encoders that write past the declared capacity, skip argument
    validation, or use the wrong byte order / flag packing;
  - event/ACL parsers that accept a body whose trailing byte count does
    not exactly match the declared length;
  - a streaming decoder whose delivery depends on feed() slice boundaries,
    misclassifies IBS bytes in idle or mid-packet position, fails to
    resynchronise after invalid indicator bytes, or avalanches an
    oversized packet into the following packet;
  - buffer overruns / undefined behaviour (strict UBSan run always; ASan
    run whenever the host can map the ASan shadow - the current dev host
    cannot, verified with a minimal probe, so that run is skipped with an
    explicit reason there and still executes in CI);
  - any of the four seeded C source mutations (opcode byte order swapped,
    oversized skip replaced by an immediate reset, strict event length
    equality weakened to >=, IBS idle counter dropped) silently passing.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODULE_DIR = ROOT / "drivers" / "protocol" / "hci-core"
HEADER = MODULE_DIR / "include" / "hci_core.h"
SOURCE = MODULE_DIR / "src" / "hci_core.c"
HOST_TEST = MODULE_DIR / "tests" / "test_hci_core.c"
README = MODULE_DIR / "README.md"

# -fno-builtin keeps clang from folding the source's inline clearing loops
# into memset/memcpy calls, which would add libc symbols to the object.
FLAGS = [
    "-std=c11",
    "-O2",
    "-fno-builtin",
    "-Wall",
    "-Wextra",
    "-Werror",
    "-Wsign-conversion",
]


def _compiler() -> str | None:
    return shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")


def _compile(compiler: str, out: Path, *sources: Path, extra: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        [compiler, *FLAGS, f"-I{MODULE_DIR / 'include'}", *extra,
         *[str(p) for p in sources], "-o", str(out)],
        capture_output=True,
        text=True,
    )


def _compile_and_run(compiler: str, out: Path, *sources: Path,
                     extra: list[str], argv: list[str] | None = None,
                     stdin: bytes | None = None) -> subprocess.CompletedProcess:
    built = _compile(compiler, out, *sources, extra=extra)
    if built.returncode != 0:
        return built
    return subprocess.run(
        [str(out), *(argv or [])],
        input=stdin,
        capture_output=True,
    )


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


class HciCoreSourceContractTest(unittest.TestCase):
    def test_header_constants_match_protocol_values(self) -> None:
        text = HEADER.read_text(encoding="utf-8")
        macros = dict(re.findall(
            r"^#define[ \t]+([A-Z0-9_]+)[ \t]+(0x[0-9a-fA-F]+u?|\d+u?)[ \t]*$",
            text, re.MULTILINE,
        ))

        def value(name: str) -> int:
            self.assertIn(name, macros, msg=f"missing macro {name}")
            return int(macros[name].rstrip("uU"), 0)

        self.assertEqual(value("HCI_H4_CMD"), 0x01)
        self.assertEqual(value("HCI_H4_ACL"), 0x02)
        self.assertEqual(value("HCI_H4_SCO"), 0x03)
        self.assertEqual(value("HCI_H4_EVT"), 0x04)
        self.assertEqual(value("HCI_H4_IBS_WAKE_ACK"), 0xFC)
        self.assertEqual(value("HCI_H4_IBS_WAKE_IND"), 0xFD)
        self.assertEqual(value("HCI_H4_IBS_SLEEP_IND"), 0xFE)
        self.assertEqual(value("HCI_H4_EVT_COMMAND_COMPLETE"), 0x0E)
        self.assertEqual(value("HCI_H4_EVT_COMMAND_STATUS"), 0x0F)
        self.assertEqual(value("HCI_H4_EVT_VENDOR"), 0xFF)
        self.assertEqual(value("HCI_H4_MAX_PACKET_BODY"), 4104)
        self.assertEqual(value("HCI_H4_IBS_ENABLED"), 1)
        self.assertEqual(value("HCI_H4_IBS_DISABLED"), 0)

    def test_c_core_is_freestanding_without_libc(self) -> None:
        header_text = HEADER.read_text(encoding="utf-8")
        source_text = SOURCE.read_text(encoding="utf-8")
        self.assertEqual(
            sorted(re.findall(r"^\s*#\s*include\s+<([^>]+)>", header_text,
                              re.MULTILINE)),
            ["stdbool.h", "stddef.h", "stdint.h"],
        )
        self.assertEqual(
            re.findall(r"^\s*#\s*include\s+<", source_text, re.MULTILINE),
            [],
            msg="source must not include any system header",
        )
        for forbidden in ("malloc", "calloc", "realloc", "free(", "memcpy",
                          "memset", "memmove", "stdio", "stdlib", "string.h"):
            self.assertNotIn(forbidden, source_text,
                             msg=f"portable core must not use {forbidden}")

    def test_readme_documents_capacity_and_ibs_policy(self) -> None:
        text = README.read_text(encoding="utf-8")
        self.assertIn("4104", text)
        self.assertIn("skipped whole", text)
        self.assertIn("HCI_H4_IBS_ENABLED", text)
        self.assertIn("plain H4", text)
        self.assertIn("not BCSP", text)
        self.assertIn("resynchronisation", text)


class HciCoreBuildTest(unittest.TestCase):
    def setUp(self) -> None:
        self.compiler = _compiler()
        if self.compiler is None:
            self.skipTest("no host C compiler available")

    def test_host_test_baseline_compiles_warning_free_and_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = _compile_and_run(
                self.compiler, Path(tmp) / "hci_core_host", SOURCE, HOST_TEST,
                extra=[],
            )
            self.assertEqual(
                result.returncode, 0,
                msg=f"baseline build/run failed:\n{result.stderr.decode(errors='replace')}",
            )
            self.assertIn(b"PASS", result.stdout)

    def test_freestanding_object_has_zero_undefined_symbols(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            obj = Path(tmp) / "hci_core.o"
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
            result = _compile_and_run(
                self.compiler, Path(tmp) / "hci_core_ubsan", SOURCE, HOST_TEST,
                extra=["-g", "-fsanitize=undefined", "-fno-sanitize-recover=all"],
            )
            self.assertEqual(
                result.returncode, 0,
                msg=f"UBSan build/run failed:\n{result.stderr.decode(errors='replace')}",
            )
            self.assertIn(b"PASS", result.stdout)

    def test_address_sanitizer_run_is_clean_or_environment_skip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = _compile_and_run(
                self.compiler, Path(tmp) / "hci_core_asan", SOURCE, HOST_TEST,
                extra=["-g", "-fsanitize=address,undefined",
                       "-fno-sanitize-recover=all"],
            )
            if result.returncode != 0 and b"AddressSanitizer failed to allocate" in result.stderr:
                # The host kernel refuses ASan's shadow mapping even for a
                # minimal `int main(void){return 0;}` binary; this is an
                # environment limitation, not a defect of the code under
                # test. Record the skip explicitly; CI executes this run.
                self.skipTest(
                    "host cannot map the ASan shadow (verified with a minimal "
                    "probe); the ASan build runs on CI runners"
                )
            self.assertEqual(
                result.returncode, 0,
                msg=f"ASan/UBSan run failed:\n{result.stderr.decode(errors='replace')}",
            )
            self.assertNotIn(b"ERROR: AddressSanitizer", result.stderr)
            self.assertNotIn(b"runtime error", result.stderr)

    def test_fuzz_2000_random_streams_no_crash(self) -> None:
        rng = _XorShift32(0xC0FFEE)
        decoys = (0x01, 0x02, 0x03, 0x04, 0x05, 0xFC, 0xFD, 0xFE, 0x00, 0xFF)
        blob = bytearray()
        for _ in range(2000):
            length = rng.below(600)
            blob += length.to_bytes(4, "little")
            for _ in range(length):
                if rng.below(3) == 0:
                    blob.append(decoys[rng.below(len(decoys))])
                else:
                    blob.append(rng.next() & 0xFF)
        with tempfile.TemporaryDirectory() as tmp:
            result = _compile_and_run(
                self.compiler, Path(tmp) / "hci_core_fuzz", SOURCE, HOST_TEST,
                extra=["-g", "-fsanitize=undefined", "-fno-sanitize-recover=all"],
                argv=["fuzz"],
                stdin=bytes(blob),
            )
            self.assertEqual(
                result.returncode, 0,
                msg=f"fuzz run failed:\n{result.stderr.decode(errors='replace')}",
            )


class HciCoreMutationTest(unittest.TestCase):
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
            (work / "src").mkdir()
            mutated = source_text.replace(old, new, 1)
            (work / "src" / "hci_core.c").write_text(mutated, encoding="utf-8")
            built = _compile(
                self.compiler, work / "mutated",
                work / "src" / "hci_core.c", HOST_TEST,
                extra=[],
            )
            self.assertEqual(
                built.returncode, 0,
                msg=f"mutated source must still compile for {defect}:\n{built.stderr}",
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

    def test_mutation_swaps_command_opcode_byte_order(self) -> None:
        self._mutate_source(
            "    out[1] = (uint8_t)(opcode & 0xffu);\n"
            "    out[2] = (uint8_t)((opcode >> 8) & 0xffu);\n",
            "    out[1] = (uint8_t)((opcode >> 8) & 0xffu);\n"
            "    out[2] = (uint8_t)(opcode & 0xffu);\n",
            "encode_cmd writes the opcode big-endian",
        )

    def test_mutation_resets_oversized_packet_immediately(self) -> None:
        self._mutate_source(
            "            if (dec->need > sizeof(dec->buf)) {\n"
            "                dec->in_skip = true;\n"
            "                dec->oversized_dropped++;\n"
            "            }\n",
            "            if (dec->need > sizeof(dec->buf)) {\n"
            "                dec->type = 0u;\n"
            "                dec->oversized_dropped++;\n"
            "            }\n",
            "oversized packet skips nothing and desynchronises the stream",
        )

    def test_mutation_weakens_event_length_equality(self) -> None:
        self._mutate_source(
            "    if (len != (size_t)buf[1] + 2u) {\n",
            "    if (len < (size_t)buf[1] + 2u) {\n",
            "event body one byte longer than declared is accepted",
        )

    def test_mutation_drops_ibs_idle_counter(self) -> None:
        self._mutate_source(
            "                dec->ibs_count++;\n",
            "                (void)dec;\n",
            "idle-state IBS messages are not counted",
        )


if __name__ == "__main__":
    unittest.main()
