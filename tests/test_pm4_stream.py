# SPDX-License-Identifier: MIT
"""Host tests for the freestanding Adreno PM4 stream core (T-M3-03).

These tests catch:
  - PM4 Type-4/Type-7 header bit-formula or odd-parity-bit drift (checked
    against an independent Python parity model using bin(x).count('1'),
    on 60+ fixed-seed random vectors plus exact boundaries);
  - structural parse drift in pm4_parse_plan (random streams cross-checked
    against an independent Python structural model, including truncated,
    parity-tampered and bad-type streams);
  - loss of freestanding purity (nm undefined symbols must be zero) or
    strict-flag compile warnings;
  - broken zero-change guarantees, ring wrap NOP fill and capacity
    semantics at runtime (plain + UBSan always; ASan when the host can
    map its shadow, probed with a minimal binary);
  - mutation negatives: 4 source-level mutants must still compile with
    the strict flags and must fail at runtime with a FAIL line
    (parity deletion, type7 count bound removal, write-before-validate,
    ring wrap without NOP fill).
"""
from __future__ import annotations

import random
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND = REPO_ROOT / "userland" / "gpu" / "backend"
SRC_PATH = BACKEND / "src" / "pm4_stream.c"
INCLUDE_DIR = BACKEND / "include"
CTEST_PATH = BACKEND / "tests" / "test_pm4_stream.c"

STRICT_FLAGS = [
    "-std=c11",
    "-O2",
    "-fno-builtin",
    "-Wall",
    "-Wextra",
    "-Werror",
    "-Wsign-conversion",
]
TEST_FLAGS = [
    "-std=c11",
    "-O2",
    "-Wall",
    "-Wextra",
    "-Werror",
    "-Wsign-conversion",
]
UBSAN_FLAGS = [
    "-std=c11",
    "-O1",
    "-g",
    "-fsanitize=undefined",
    "-fno-sanitize-recover=all",
    "-Wall",
    "-Wextra",
    "-Werror",
    "-Wsign-conversion",
]
ASAN_FLAGS = [
    "-std=c11",
    "-O1",
    "-g",
    "-fsanitize=address,undefined",
    "-fno-sanitize-recover=all",
    "-Wall",
    "-Wextra",
    "-Werror",
    "-Wsign-conversion",
]

# pm4_status_t values (must stay in sync with pm4_stream.h).
PM4_OK = 0
PM4_INVALID_ARGUMENT = 1
PM4_INVALID_HEADER = 2
PM4_TRUNCATED = 3
PM4_CAPACITY = 4

RNG_SEED = 20270102
STREAM_SEED = 0x5EED2027

# Fixed boundary and out-of-range vectors (field, count).
TYPE4_BOUNDARY_VALID = [
    (0x00000, 1),
    (0x00000, 127),
    (0x3FFFF, 1),
    (0x3FF80, 127),
    (0x00001, 127),
    (0x3FFF0, 16),
]
TYPE4_INVALID = [
    (0x40000, 1),  # reg over 18-bit field
    (0x00000, 0),  # count must be >= 1
    (0x00000, 128),  # count over 7-bit field
    (0x3FFF0, 128),  # reg range overflow
    (0x3FFF00, 0x101),  # count - 1 > 0x3ffff - reg
]
TYPE7_BOUNDARY_VALID = [
    (0x00, 0),  # empty-payload packet
    (0x7F, 0x3FFF),
    (0x01, 1),
    (0x3F, 0x3FFF),
    (0x7F, 0),
]
TYPE7_INVALID = [
    (128, 0),  # opcode over 7-bit field
    (0, 0x4000),  # count over 14-bit field
    (255, 5),
]

# Mutation negatives: (name, [(old, new), ...]).  Each `old` must appear
# exactly once in the pristine source so the mutation is precise.
MUTATIONS: list[tuple[str, list[tuple[str, str]]]] = [
    (
        "type4-count-parity-term-deleted",
        [(" | (pm4_odd_bit(count) << 7)", "")],
    ),
    (
        "type7-count-bound-removed-and-masked",
        [
            ("opcode > 127u || count > 0x3fffu", "opcode > 127u"),
            ("PM4_TYPE7_BASE | count |", "PM4_TYPE7_BASE | (count & 0x3fffu) |"),
        ],
    ),
    (
        "parse-plan-write-before-validate",
        [
            (
                "pm4_scan_pass(words, word_count, NULL, capacity, &packets)",
                "pm4_scan_pass(words, word_count, out, capacity, &packets)",
            )
        ],
    ),
    (
        "ring-wrap-gap-not-filled-with-nop",
        [("state->words[slot] = PM4_NOP_WORD;", "(void)state->words[slot];")],
    ),
]

HARNESS_C = r"""/* Host cross-validation harness for the PM4 stream core (T-M3-03).
 * Reads commands from stdin:
 *   T4 <reg_hex> <count_hex>   -> OK <header_hex> | ERR <status> <header_hex>
 *   T7 <opcode_hex> <count_hex> (same)
 *   S <n_hex> <w0_hex> ...     -> ST <status>; P lines; END
 */
#include <inttypes.h>
#include <stdio.h>
#include <string.h>
#include "pm4_stream.h"

int main(void)
{
    char line[16384];
    while (fgets(line, sizeof line, stdin) != NULL) {
        if (line[0] == 'T' && (line[1] == '4' || line[1] == '7')) {
            unsigned long long a = 0;
            unsigned long long b = 0;
            uint32_t header = 0x5A5A5A5Au;
            pm4_status_t st;
            if (sscanf(line + 2, "%llx %llx", &a, &b) != 2) {
                printf("BAD\n");
                continue;
            }
            st = (line[1] == '4')
                ? pm4_type4_header((uint32_t)a, (uint32_t)b, &header)
                : pm4_type7_header((uint32_t)a, (uint32_t)b, &header);
            if (st == PM4_OK) {
                printf("OK %08" PRIx32 "\n", header);
            } else {
                printf("ERR %d %08" PRIx32 "\n", (int)st, header);
            }
        } else if (line[0] == 'S') {
            unsigned long long n = 0;
            uint32_t words[256];
            pm4_packet_info_t out[128];
            size_t count = 0;
            size_t i;
            pm4_status_t st;
            char *tok;
            int bad = 0;
            tok = strtok(line, " \t\n"); /* "S" */
            tok = strtok(NULL, " \t\n");
            if (tok == NULL || sscanf(tok, "%llx", &n) != 1 || n == 0 ||
                n > 256) {
                printf("BAD\n");
                continue;
            }
            for (i = 0; i < (size_t)n; ++i) {
                unsigned long long w = 0;
                tok = strtok(NULL, " \t\n");
                if (tok == NULL || sscanf(tok, "%llx", &w) != 1) {
                    bad = 1;
                    break;
                }
                words[i] = (uint32_t)w;
            }
            if (bad) {
                printf("BAD\n");
                continue;
            }
            st = pm4_parse_plan(words, (size_t)n, out, 128u, &count);
            printf("ST %d\n", (int)st);
            for (i = 0; i < count; ++i) {
                printf("P %llu %u %" PRIx32 " %" PRIx32 "\n",
                    (unsigned long long)out[i].header_index, out[i].type,
                    out[i].identifier, out[i].payload_words);
            }
            printf("END\n");
        }
    }
    return 0;
}
"""


def odd_bit(field: int) -> int:
    """Independent odd-parity model: 1 when popcount is even, else 0."""
    return 1 - (bin(field).count("1") & 1)


def enc4(reg: int, count: int) -> int | None:
    if reg > 0x3FFFF or count == 0 or count > 127 or count - 1 > 0x3FFFF - reg:
        return None
    return (
        0x40000000
        | count
        | (odd_bit(count) << 7)
        | (reg << 8)
        | (odd_bit(reg) << 27)
    )


def enc7(opcode: int, count: int) -> int | None:
    if opcode > 127 or count > 0x3FFF:
        return None
    return (
        0x70000000
        | count
        | (odd_bit(count) << 15)
        | (opcode << 16)
        | (odd_bit(opcode) << 23)
    )


def model_parse(words: list[int]) -> tuple[int, list[tuple[int, int, int, int]] | None]:
    """Independent structural parse model mirroring the documented rules.

    Returns (status, packets) with packets as (header_index, type,
    identifier, payload_words); packets is None on failure.
    """
    at = 0
    packets: list[tuple[int, int, int, int]] = []
    while at < len(words):
        word = words[at]
        ptype = word >> 28
        if ptype == 4:
            ident = (word >> 8) & 0x3FFFF
            pay = word & 127
            rebuilt = enc4(ident, pay)
        elif ptype == 7:
            ident = (word >> 16) & 127
            pay = word & 0x3FFF
            rebuilt = enc7(ident, pay)
        else:
            return PM4_INVALID_HEADER, None
        if rebuilt is None or rebuilt != word:
            return PM4_INVALID_HEADER, None
        if pay > len(words) - at - 1:
            return PM4_TRUNCATED, None
        packets.append((at, ptype, ident, pay))
        at += 1 + pay
    return PM4_OK, packets


def random_valid_packet(rng: random.Random) -> list[int]:
    payload = [rng.getrandbits(32) for _ in range(rng.randint(0, 6))]
    if rng.random() < 0.5:
        reg = rng.randrange(0, 0x40000)
        count = rng.randint(1, 127)
        while reg + count - 1 > 0x3FFFF:
            reg = rng.randrange(0, 0x40000)
            count = rng.randint(1, 127)
        header = enc4(reg, count)
        assert header is not None
    else:
        header = enc7(rng.randrange(0, 128), rng.randrange(0, 0x4000))
        assert header is not None
    return [header] + payload


def build_random_streams(rng: random.Random, count: int) -> list[list[int]]:
    """Fixed-seed streams of whole packets plus deterministic corruption."""
    streams: list[list[int]] = []
    for _ in range(count):
        words: list[int] = []
        for _pkt in range(rng.randint(1, 6)):
            words += random_valid_packet(rng)
        roll = rng.random()
        if roll < 0.25 and words:
            # Corrupt the count parity bit of the first header.
            bit = 7 if (words[0] >> 28) == 4 else 15
            words[0] ^= 1 << bit
        elif roll < 0.5 and words:
            # Corrupt the register/opcode parity bit of the first header.
            bit = 27 if (words[0] >> 28) == 4 else 23
            words[0] ^= 1 << bit
        elif roll < 0.65:
            # Insert a bad packet-type word.
            words.insert(rng.randrange(0, len(words) + 1), 0x20000001)
        elif roll < 0.8 and len(words) >= 2:
            # Truncate exactly one word (payload of the last packet).
            words = words[:-1]
        streams.append(words)
    return streams


def _host_cc() -> str:
    for name in ("clang", "clang-18", "cc", "gcc"):
        path = shutil.which(name)
        if path:
            return path
    raise AssertionError("no host C compiler found (clang/cc/gcc)")


class Pm4StreamCoreTests(unittest.TestCase):
    """Build-once host test suite for the PM4 stream core."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.cc = _host_cc()
        cls.tmp = tempfile.mkdtemp(prefix="pm4-stream-tests-")
        cls.addClassCleanup(shutil.rmtree, cls.tmp, ignore_errors=True)
        cls.src_obj = cls._compile(SRC_PATH, "pm4_stream.o", STRICT_FLAGS)
        cls.test_bin = cls._link(CTEST_PATH, cls.src_obj, "test_plain", TEST_FLAGS)
        cls.ubsan_bin = cls._link(
            CTEST_PATH, None, "test_ubsan", UBSAN_FLAGS, extra_src=[SRC_PATH]
        )
        cls.asan_bin = cls._link(
            CTEST_PATH, None, "test_asan", ASAN_FLAGS, extra_src=[SRC_PATH]
        )
        cls.asan_runtime_ok = cls._probe_asan()
        cls.harness_bin = cls._build_harness()

    @classmethod
    def _run_compiler(cls, cmd: list[str]) -> None:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            raise AssertionError(
                f"compile failed ({' '.join(cmd)}):\n{proc.stdout}\n{proc.stderr}"
            )

    @classmethod
    def _compile(cls, src: Path, objname: str, flags: list[str]) -> Path:
        obj = Path(cls.tmp) / objname
        cls._run_compiler(
            [cls.cc, *flags, "-I", str(INCLUDE_DIR), "-c", str(src), "-o", str(obj)]
        )
        return obj

    @classmethod
    def _link(
        cls,
        ctest: Path,
        obj: Path | None,
        outname: str,
        flags: list[str],
        *,
        extra_src: list[Path] | None = None,
    ) -> Path:
        out = Path(cls.tmp) / outname
        cmd = [cls.cc, *flags, "-I", str(INCLUDE_DIR), str(ctest)]
        if obj is not None:
            cmd.append(str(obj))
        for src in extra_src or []:
            cmd.append(str(src))
        cmd += ["-o", str(out)]
        cls._run_compiler(cmd)
        return out

    @classmethod
    def _probe_asan(cls) -> bool:
        """Check whether the host can map the ASan shadow at all."""
        probe_src = Path(cls.tmp) / "asan_probe.c"
        probe_src.write_text("int main(void) { return 0; }\n", encoding="utf-8")
        probe_bin = Path(cls.tmp) / "asan_probe"
        try:
            cls._run_compiler(
                [cls.cc, "-fsanitize=address", str(probe_src), "-o", str(probe_bin)]
            )
        except AssertionError:
            return False
        proc = subprocess.run(
            [str(probe_bin)], capture_output=True, text=True, check=False
        )
        return proc.returncode == 0

    @classmethod
    def _build_harness(cls) -> Path:
        harness_src = Path(cls.tmp) / "pm4_harness.c"
        harness_src.write_text(HARNESS_C, encoding="utf-8")
        out = Path(cls.tmp) / "pm4_harness"
        cls._run_compiler(
            [
                cls.cc,
                *TEST_FLAGS,
                "-I",
                str(INCLUDE_DIR),
                str(harness_src),
                str(cls.src_obj),
                "-o",
                str(out),
            ]
        )
        return out

    def _run(self, binary: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(binary)], capture_output=True, text=True, check=False
        )

    def _run_harness(self, lines: list[str]) -> list[str]:
        proc = subprocess.run(
            [str(self.harness_bin)],
            input="\n".join(lines) + "\n",
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"harness crashed:\n{proc.stderr}")
        self.assertNotIn("BAD", proc.stdout, "harness failed to parse input")
        return proc.stdout.splitlines()

    # -- build and freestanding proofs ------------------------------------

    def test_strict_build_ok(self) -> None:
        self.assertTrue(self.src_obj.exists())
        self.assertTrue(self.test_bin.exists())

    def test_nm_zero_undefined_symbols(self) -> None:
        nm = shutil.which("nm")
        self.assertIsNotNone(nm, "nm not available for freestanding proof")
        proc = subprocess.run(
            [nm, str(self.src_obj)], capture_output=True, text=True, check=False
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        undefined = [
            line for line in proc.stdout.splitlines() if re.search(r"\sU\s", line)
        ]
        self.assertEqual(undefined, [], f"external undefined symbols: {undefined}")

    def test_c_test_plain(self) -> None:
        proc = self._run(self.test_bin)
        self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
        self.assertIn("PM4-TEST-OK", proc.stdout)

    def test_c_test_ubsan(self) -> None:
        proc = self._run(self.ubsan_bin)
        self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
        self.assertIn("PM4-TEST-OK", proc.stdout)

    def test_c_test_asan(self) -> None:
        if not self.asan_runtime_ok:
            self.skipTest(
                "host cannot map ASan shadow (hard RLIMIT_DATA); covered on CI ubuntu runner"
            )
        proc = self._run(self.asan_bin)
        self.assertEqual(proc.returncode, 0, f"{proc.stdout}\n{proc.stderr}")
        self.assertIn("PM4-TEST-OK", proc.stdout)

    # -- random cross-validation ------------------------------------------

    def test_random_header_vectors_cross_check(self) -> None:
        rng = random.Random(RNG_SEED)
        cases: list[tuple[str, int, int]] = []
        for _ in range(30):
            reg = rng.randrange(0, 0x40000)
            count = rng.randint(1, 127)
            if reg + count - 1 > 0x3FFFF:
                reg, count = rng.choice(TYPE4_BOUNDARY_VALID)
            cases.append(("4", reg, count))
        for _ in range(30):
            cases.append(("7", rng.randrange(0, 128), rng.randrange(0, 0x4000)))
        for reg, count in TYPE4_BOUNDARY_VALID + TYPE4_INVALID:
            cases.append(("4", reg, count))
        for opcode, count in TYPE7_BOUNDARY_VALID + TYPE7_INVALID:
            cases.append(("7", opcode, count))
        self.assertGreaterEqual(len(cases), 60)

        lines = [f"T{kind} {a:x} {b:x}" for kind, a, b in cases]
        out_lines = self._run_harness(lines)
        self.assertEqual(len(out_lines), len(cases), "harness output count mismatch")
        for (kind, a, b), out in zip(cases, out_lines):
            expected_header = enc4(a, b) if kind == "4" else enc7(a, b)
            if expected_header is None:
                self.assertEqual(
                    out,
                    f"ERR {PM4_INVALID_ARGUMENT} 5a5a5a5a",
                    f"invalid vector T{kind} {a:#x} {b:#x} not rejected",
                )
            else:
                self.assertEqual(
                    out,
                    f"OK {expected_header:08x}",
                    f"T{kind} {a:#x} {b:#x} header mismatch",
                )

    def test_random_streams_cross_check(self) -> None:
        rng = random.Random(STREAM_SEED)
        streams = build_random_streams(rng, 30)
        lines = [
            "S {:x} ".format(len(words)) + " ".join(f"{w:x}" for w in words)
            for words in streams
        ]
        out_lines = self._run_harness(lines)
        # Split harness output per stream: ST, P*, END.
        blocks: list[list[str]] = []
        current: list[str] = []
        for line in out_lines:
            current.append(line)
            if line == "END":
                blocks.append(current)
                current = []
        self.assertEqual(current, [], "trailing harness output without END")
        self.assertEqual(len(blocks), len(streams), "stream block count mismatch")
        for words, block in zip(streams, blocks):
            status, packets = model_parse(words)
            self.assertEqual(
                block[0], f"ST {status}", f"status mismatch for {words}"
            )
            if status == PM4_OK:
                self.assertIsNotNone(packets)
                expected = [
                    f"P {idx} {ptype} {ident:x} {pay}"
                    for idx, ptype, ident, pay in packets or []
                ]
                self.assertEqual(block[1:-1], expected, f"packets mismatch for {words}")
            else:
                self.assertEqual(
                    block[1:-1], [], f"packets emitted on failure for {words}"
                )
            self.assertEqual(block[-1], "END")

    # -- mutation negatives -------------------------------------------------

    def test_mutation_negatives_compile_and_fail(self) -> None:
        pristine = SRC_PATH.read_text(encoding="utf-8")
        for name, replacements in MUTATIONS:
            with self.subTest(mutation=name):
                mutated = pristine
                for old, new in replacements:
                    self.assertEqual(
                        mutated.count(old), 1, f"anchor not unique for {name}: {old!r}"
                    )
                    mutated = mutated.replace(old, new)
                mutant_src = Path(self.tmp) / f"pm4_stream_{name}.c"
                mutant_src.write_text(mutated, encoding="utf-8")
                # rc == 0 required: the mutant must still compile cleanly.
                mutant_obj = self._compile(
                    mutant_src, f"pm4_stream_{name}.o", STRICT_FLAGS
                )
                plain_bin = self._link(
                    CTEST_PATH, mutant_obj, f"test_{name}_plain", TEST_FLAGS
                )
                ubsan_bin = self._link(
                    CTEST_PATH,
                    None,
                    f"test_{name}_ubsan",
                    UBSAN_FLAGS,
                    extra_src=[mutant_src],
                )
                procs = [self._run(plain_bin), self._run(ubsan_bin)]
                if self.asan_runtime_ok:
                    asan_bin = self._link(
                        CTEST_PATH,
                        None,
                        f"test_{name}_asan",
                        ASAN_FLAGS,
                        extra_src=[mutant_src],
                    )
                    procs.append(self._run(asan_bin))
                for proc in procs:
                    self.assertNotEqual(
                        proc.returncode, 0, f"{name} passed: {proc.stdout}"
                    )
                    self.assertIn("FAIL", proc.stdout, f"{name} exit silent")


if __name__ == "__main__":
    unittest.main()
