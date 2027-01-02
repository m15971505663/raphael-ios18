"""Host tests for the T-M3-05 Adreno 640 GMU HFI protocol core.

These tests catch:
  - header word0 bitfields drifting from the pinned layout (seqnum bits
    [31:20], msg_type bits [19:16], dword-size bits [15:8], id bits [7:0])
    or the seqnum modulus drifting from % 0xFFF (4095) to % 0x1000;
  - H2F payload dword counts or the PERF_TABLE level bounds (<= 16 / <= 4)
    drifting from a6xx_hfi.h:85-180, or builders writing output before all
    validation passes (sentinel probes);
  - the freestanding C core growing libc dependencies (memcpy/memset/...)
    that would break kernel linking, asserted by source scan and by a
    `nm -u` zero-undefined-symbol check on a -ffreestanding object;
  - CIRC_SPACE off-by-one that would overwrite unread ring data, missing
    0xfafafafa alignment padding or read-index ALIGN(,4) on the non-legacy
    (A640) path, legacy behaviour bleeding into the non-legacy path, and
    full-ring drops that mutate ring contents or indices;
  - fail-closed read guarantees regressing (oversized/torn/forged headers
    must not advance read_index, write out, or crash);
  - ACK matching that treats stale-seqnum late responses as success, drops
    F2H error codes (id 100), or mis-clamps the payload copy against
    min(out_cap, min(avail, 16)), plus budget-exhaustion and idempotent
    terminal-state edge cases;
  - any of the five seeded C source mutations (header dword shift, missing
    CIRC_SPACE -1, pad word replaced by zero, seqnum comparison dropped,
    modulus widened to 0x1000) silently passing: each must still compile
    (rc == 0) and then fail the C suite at runtime with a FAIL diagnostic;
  - the C fuzz mode and an independently written Python ring model
    disagreeing over 50 seeded random ring sequences (structure mirrored
    with lists and explicit indices, not by calling the C code).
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
MODULE_DIR = ROOT / "drivers" / "soc" / "sm8150" / "gpu-hfi"
HEADER = MODULE_DIR / "include" / "gpu_hfi.h"
SOURCE = MODULE_DIR / "src" / "gpu_hfi.c"
HOST_TEST = MODULE_DIR / "tests" / "test_gpu_hfi.c"
README = MODULE_DIR / "README.md"

FLAGS = [
    "-std=c11",
    "-O2",
    "-fno-builtin",
    "-Wall",
    "-Wextra",
    "-Werror",
    "-Wsign-conversion",
]

FUZZ_GROUPS = 50
FUZZ_OPS_PER_GROUP = 40
GPU_HFI_PAD_WORD = 0xFAFAFAFA
SEQNUM_MODULUS = 0xFFF


def _compiler() -> str | None:
    return shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")


def _compile(compiler: str, out: Path, *sources: Path,
             extra: list[str]) -> subprocess.CompletedProcess:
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


def _asan_probe_maps_shadow(compiler: str, work: Path) -> bool:
    """Minimal probe: can this host map the ASan shadow at all?"""
    probe_src = work / "asan_probe.c"
    probe_src.write_text("int main(void) { return 0; }\n", encoding="utf-8")
    probe_bin = work / "asan_probe"
    built = subprocess.run(
        [compiler, "-std=c11", "-O2", "-fsanitize=address",
         str(probe_src), "-o", str(probe_bin)],
        capture_output=True, text=True,
    )
    if built.returncode != 0:
        return False
    run = subprocess.run([str(probe_bin)], capture_output=True)
    return run.returncode == 0


def _in_ci() -> bool:
    return bool(os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS")
                or os.environ.get("TF_BUILD"))


class _XorShift32:
    """Deterministic PRNG identical to the C fuzz-mode generator."""

    def __init__(self, seed: int) -> None:
        self.state = seed & 0xFFFFFFFF or 0x9E3779B9

    def next(self) -> int:
        s = self.state
        s ^= (s << 13) & 0xFFFFFFFF
        s ^= s >> 17
        s ^= (s << 5) & 0xFFFFFFFF
        self.state = s
        return s


class _RingModel:
    """Independent Python model of the HFI ring discipline (circ_buf.h
    CIRC_SPACE/CIRC_CNT, non-legacy 0xfafafafa 4-dword padding and
    ALIGN(index, 4) read advance, fail-closed reads)."""

    def __init__(self, size: int, non_legacy: bool) -> None:
        self.size = size
        self.non_legacy = non_legacy
        self.data = [0] * size
        self.r = 0
        self.w = 0
        self.dropped = 0
        self.rx_request = 0

    def write(self, words: list[int]) -> bool:
        space = (self.r - self.w - 1) & (self.size - 1)
        if space < len(words):
            self.dropped += 1
            return False
        index = self.w
        for word in words:
            self.data[index] = word
            index = (index + 1) % self.size
        if self.non_legacy:
            while index % 4 != 0:
                self.data[index] = GPU_HFI_PAD_WORD
                index = (index + 1) % self.size
        self.w = index
        return True

    def read(self, out_cap: int) -> tuple[bool, int, list[int]]:
        if self.r == self.w:
            self.rx_request = 1
            return True, 0, []
        hdr = self.data[self.r]
        n = (hdr >> 8) & 0xFF
        if n == 0:
            return False, 0, []
        if n > out_cap:
            return False, 0, []
        cnt = (self.w - self.r) & (self.size - 1)
        if n > cnt:
            return False, 0, []
        index = self.r
        out = []
        for _ in range(n):
            out.append(self.data[index])
            index = (index + 1) % self.size
        if self.non_legacy:
            index = ((index + 3) & ~3) % self.size
        self.r = index
        return True, n, out


def _model_summary(blob: bytes) -> tuple[int, ...]:
    """Mirror of the C run_fuzz() op interpreter over [seed][op arg]*."""
    words = list(struct.unpack(f"<{len(blob) // 4}I", blob))
    pos = 0

    def read_word() -> int | None:
        nonlocal pos
        if pos >= len(words):
            return None
        value = words[pos]
        pos += 1
        return value

    seed = read_word()
    assert seed is not None
    rng = _XorShift32(seed)
    ring: _RingModel | None = None
    write_ok = write_fail = read_ok = read_fail = 0
    read_total = checksum = 0

    while True:
        op = read_word()
        arg = read_word()
        if op is None or arg is None:
            break
        if op in (0, 1):
            ring = _RingModel(16 << (arg % 7), op == 0)
        elif op == 2:
            dwords = (arg % 63) + 1
            packet = [rng.next() for _ in range(dwords)]
            if ring is not None and ring.write(packet):
                write_ok += 1
            else:
                write_fail += 1
        elif op == 3:
            out_cap = (arg % 200) + 1
            if ring is None:
                read_fail += 1
            else:
                ok, n, out = ring.read(out_cap)
                if ok:
                    read_ok += 1
                    read_total += n
                    for word in out:
                        checksum = (checksum + word) & 0xFFFFFFFF
                else:
                    read_fail += 1
    if ring is None:
        return (write_ok, write_fail, read_ok, read_fail, read_total,
                checksum, 0, 0, 0, 0)
    return (write_ok, write_fail, read_ok, read_fail, read_total, checksum,
            ring.dropped, ring.rx_request, ring.w, ring.r)


def _strip_c_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.DOTALL)
    return re.sub(r"//[^\n]*", " ", text)


class GpuHfiSourceContractTest(unittest.TestCase):
    def test_header_constants_match_protocol_values(self) -> None:
        text = HEADER.read_text(encoding="utf-8")
        macros = dict(re.findall(
            r"^#define[ \t]+([A-Z0-9_]+)[ \t]+(0x[0-9a-fA-F]+u?|\d+u?)[ \t]*$",
            text, re.MULTILINE,
        ))

        def value(name: str) -> int:
            self.assertIn(name, macros, msg=f"missing macro {name}")
            return int(macros[name].rstrip("uU"), 0)

        self.assertEqual(value("GPU_HFI_MSG_CMD"), 0)
        self.assertEqual(value("GPU_HFI_MSG_ACK"), 1)
        self.assertEqual(value("GPU_HFI_MSG_ACK_V1"), 2)
        self.assertEqual(value("GPU_HFI_F2H_MSG_ERROR"), 100)
        self.assertEqual(value("GPU_HFI_F2H_MSG_ACK"), 126)
        self.assertEqual(value("GPU_HFI_H2F_MSG_INIT"), 0)
        self.assertEqual(value("GPU_HFI_H2F_MSG_FW_VERSION"), 1)
        self.assertEqual(value("GPU_HFI_H2F_MSG_BW_TABLE"), 3)
        self.assertEqual(value("GPU_HFI_H2F_MSG_PERF_TABLE"), 4)
        self.assertEqual(value("GPU_HFI_H2F_MSG_TEST"), 5)
        self.assertEqual(value("GPU_HFI_H2F_MSG_START"), 10)
        self.assertEqual(value("GPU_HFI_H2F_MSG_CORE_FW_START"), 14)
        self.assertEqual(value("GPU_HFI_H2F_MSG_GX_BW_PERF_VOTE"), 30)
        self.assertEqual(value("GPU_HFI_H2F_MSG_PREPARE_SLUMBER"), 33)
        self.assertEqual(value("GPU_HFI_H2F_PAYLOAD_INIT"), 4)
        self.assertEqual(value("GPU_HFI_H2F_PAYLOAD_FW_VERSION"), 1)
        self.assertEqual(value("GPU_HFI_H2F_PAYLOAD_BW_TABLE"), 159)
        self.assertEqual(value("GPU_HFI_H2F_PAYLOAD_PERF_TABLE"), 58)
        self.assertEqual(value("GPU_HFI_H2F_PAYLOAD_TEST"), 0)
        self.assertEqual(value("GPU_HFI_H2F_PAYLOAD_START"), 0)
        self.assertEqual(value("GPU_HFI_H2F_PAYLOAD_CORE_FW_START"), 1)
        self.assertEqual(value("GPU_HFI_H2F_PAYLOAD_GX_BW_PERF_VOTE"), 3)
        self.assertEqual(value("GPU_HFI_H2F_PAYLOAD_PREPARE_SLUMBER"), 2)
        self.assertEqual(value("GPU_HFI_RESPONSE_PAYLOAD_SIZE"), 16)
        self.assertEqual(value("GPU_HFI_RESPONSE_TOTAL_DWORDS"), 19)
        self.assertEqual(value("GPU_HFI_PAD_WORD"), 0xFAFAFAFA)
        self.assertEqual(value("GPU_HFI_SEQNUM_MODULUS"), 0xFFF)
        self.assertEqual(value("GPU_HFI_SEQNUM_MAX"), 0xFFE)
        self.assertEqual(value("GPU_HFI_SUPPORTED_FW_VERSION"), 0x100A0000)
        self.assertEqual(value("GPU_HFI_QUEUE_HEADER_READ_INDEX"), 10)
        self.assertEqual(value("GPU_HFI_QUEUE_HEADER_WRITE_INDEX"), 11)
        self.assertEqual(value("GPU_HFI_COMMAND_QUEUE"), 0)
        self.assertEqual(value("GPU_HFI_RESPONSE_QUEUE"), 1)

    def test_c_core_is_freestanding_without_libc(self) -> None:
        header_text = HEADER.read_text(encoding="utf-8")
        source_text = SOURCE.read_text(encoding="utf-8")
        self.assertEqual(
            sorted(re.findall(r"^\s*#\s*include\s+<([^>]+)>", header_text,
                              re.MULTILINE)),
            ["stdbool.h", "stddef.h", "stdint.h"],
        )
        code_text = _strip_c_comments(source_text)
        self.assertEqual(
            re.findall(r"^\s*#\s*include\s+[<\"][^\n]*", source_text,
                       re.MULTILINE),
            ['#include "gpu_hfi.h"'],
            msg="source may include only its own (quoted) header",
        )
        self.assertIn('#include "gpu_hfi.h"', source_text)
        for forbidden in ("malloc", "calloc", "realloc", "free(", "memcpy",
                          "memset", "memmove", "stdio", "stdlib", "string.h"):
            self.assertNotIn(forbidden, code_text,
                             msg=f"portable core must not use {forbidden}")

    def test_readme_documents_protocol_and_differences(self) -> None:
        text = README.read_text(encoding="utf-8")
        self.assertIn("0xfafafafa", text)
        self.assertIn("4095", text)
        self.assertIn("non-legacy", text)
        self.assertIn("BUG()", text)
        self.assertIn("0x100A0000", text)
        self.assertIn("DONE_TIMEOUT", text)
        self.assertIn("history", text)
        self.assertIn("1024 dwords", text)
        self.assertIn("min(out_cap, min(avail, 16))", text)


class GpuHfiBuildTest(unittest.TestCase):
    def setUp(self) -> None:
        self.compiler = _compiler()
        if self.compiler is None:
            self.skipTest("no host C compiler available")

    def test_host_test_baseline_compiles_warning_free_and_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            result = _compile_and_run(
                self.compiler, Path(tmp) / "gpu_hfi_host", SOURCE, HOST_TEST,
                extra=[],
            )
            self.assertEqual(
                result.returncode, 0,
                msg=f"baseline build/run failed:\n"
                    f"{result.stderr.decode(errors='replace')}",
            )
            self.assertIn(b"PASS", result.stdout)

    def test_freestanding_object_has_zero_undefined_symbols(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            obj = Path(tmp) / "gpu_hfi.o"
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
                self.compiler, Path(tmp) / "gpu_hfi_ubsan", SOURCE, HOST_TEST,
                extra=["-g", "-fsanitize=undefined",
                       "-fno-sanitize-recover=all"],
            )
            self.assertEqual(
                result.returncode, 0,
                msg=f"UBSan build/run failed:\n"
                    f"{result.stderr.decode(errors='replace')}",
            )
            self.assertIn(b"PASS", result.stdout)

    def test_address_sanitizer_run_is_clean_or_environment_skip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            if not _asan_probe_maps_shadow(self.compiler, work):
                if _in_ci():
                    self.fail(
                        "CI runners must execute the ASan build; the probe "
                        "could not map the ASan shadow"
                    )
                self.skipTest(
                    "host cannot map the ASan shadow (verified with a "
                    "minimal probe); the ASan build runs on CI runners"
                )
            result = _compile_and_run(
                self.compiler, work / "gpu_hfi_asan", SOURCE, HOST_TEST,
                extra=["-g", "-fsanitize=address,undefined",
                       "-fno-sanitize-recover=all"],
            )
            self.assertEqual(
                result.returncode, 0,
                msg=f"ASan/UBSan run failed:\n"
                    f"{result.stderr.decode(errors='replace')}",
            )
            self.assertNotIn(b"ERROR: AddressSanitizer", result.stderr)
            self.assertNotIn(b"runtime error", result.stderr)

    def test_fuzz_matches_independent_python_model(self) -> None:
        """50 seeded groups of random ring sequences; the C fuzz summary
        must equal the independently computed Python model summary."""
        with tempfile.TemporaryDirectory() as tmp:
            for group in range(FUZZ_GROUPS):
                seed = 0x5EED0000 + group
                ops = _XorShift32(seed ^ 0xA5A5A5A5)
                blob = struct.pack("<I", seed)
                for _ in range(FUZZ_OPS_PER_GROUP):
                    op = ops.next() % 4
                    arg = ops.next()
                    blob += struct.pack("<II", op, arg)
                result = _compile_and_run(
                    self.compiler, Path(tmp) / "gpu_hfi_fuzz", SOURCE,
                    HOST_TEST, extra=[],
                    argv=["fuzz"], stdin=blob,
                )
                self.assertEqual(
                    result.returncode, 0,
                    msg=f"fuzz run failed (group {group}):\n"
                        f"{result.stderr.decode(errors='replace')}",
                )
                got = tuple(
                    int(field) for field in
                    result.stdout.decode().strip().splitlines()[-1].split()
                )
                self.assertEqual(len(got), 10, msg=result.stdout)
                self.assertEqual(
                    got, _model_summary(blob),
                    msg=f"C fuzz summary diverges from the independent "
                        f"Python model in group {group}",
                )


class GpuHfiMutationTest(unittest.TestCase):
    """Each mutation compiles (rc == 0) and must fail the host test at
    runtime with a FAIL: diagnostic, proving the test suite catches the
    seeded defect."""

    MUTATIONS = (
        ("header dword shift drifts off bits [15:8]",
         "    *out_word = (seqnum << 20) | (msg_type << 16) | "
         "(dwords << 8) | id;\n",
         "    *out_word = (seqnum << 20) | (msg_type << 16) | "
         "(dwords << 7) | id;\n"),
        ("CIRC_SPACE loses the reserved slot (full-ring guard)",
         "    return (read_index - write_index - 1u) & (size - 1u);\n",
         "    return (read_index - write_index) & (size - 1u);\n"),
        ("non-legacy pad word is replaced by zero",
         "            ring->data[index] = GPU_HFI_PAD_WORD;\n",
         "            ring->data[index] = 0u;\n"),
        ("stale-seqnum comparison is dropped (late responses match)",
         "    if (ret_seqnum != w->expected_seqnum) {\n",
         "    if (ret_seqnum != (w->expected_seqnum + 4096u)) {\n"),
        ("seqnum modulus widened from 0xFFF to 0x1000",
         "    *seq_out = *counter_inout % GPU_HFI_SEQNUM_MODULUS;\n",
         "    *seq_out = *counter_inout % 0x1000u;\n"),
    )

    def setUp(self) -> None:
        self.compiler = _compiler()
        if self.compiler is None:
            self.skipTest("no host C compiler available")

    def test_mutation_anchors_are_unique(self) -> None:
        source_text = SOURCE.read_text(encoding="utf-8")
        seen = set()
        for defect, old, _new in self.MUTATIONS:
            self.assertNotIn(old, seen, msg=f"duplicate anchor for {defect}")
            seen.add(old)
            self.assertEqual(
                source_text.count(old), 1,
                msg=f"mutation anchor for {defect} must match exactly once",
            )

    def _run_mutation(self, old: str, new: str, defect: str) -> None:
        source_text = SOURCE.read_text(encoding="utf-8")
        self.assertEqual(
            source_text.count(old), 1,
            msg=f"mutation anchor for {defect} must match exactly once",
        )
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            mutated = source_text.replace(old, new, 1)
            mutated_src = work / "gpu_hfi_mutated.c"
            mutated_src.write_text(mutated, encoding="utf-8")
            built = _compile(
                self.compiler, work / "mutated", mutated_src, HOST_TEST,
                extra=[],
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

    def test_each_seeded_mutation_is_caught(self) -> None:
        for defect, old, new in self.MUTATIONS:
            with self.subTest(defect=defect):
                self._run_mutation(old, new, defect)


if __name__ == "__main__":
    unittest.main()
