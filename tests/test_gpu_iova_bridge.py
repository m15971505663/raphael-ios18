"""Host tests for the self-written GPU IOVA allocator and ArmSmmu4KPaged bridge.

These tests catch:
  - host-ABI/XNU link hazards: compiling src/sm8150_gpu_iova.c alone with the
    kernel-style flags must reference only the ArmSmmu4KPaged* public API
    symbols under nm -u (no malloc/free/memcpy/memset/printf/abort/libc), and
    `ld -r` with the vendored ArmSmmu4KPaged.o must leave zero undefined
    symbols;
  - C contract regressions in
    drivers/soc/sm8150/gpu-core/tests/test_gpu_iova.c (allocator init
    rejection, first-fit alignment, exact free matching, adjacent merge,
    Capacity rollback, window bounds/overflow, bridge map/unmap rollback and
    TLB-release ordering);
  - source mutations that drop alignment rounding, break the window_end
    boundary, skip adjacent free merging, mutate state before Capacity,
    leak the IOVA or reserved table pages on map failure, free the IOVA on
    unmap failure, or drop the aligned+bytes overflow check; each mutation
    must compile with rc 0 and make the C test exit non-zero with the matching
    FAIL check.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODULE_DIR = ROOT / "drivers" / "soc" / "sm8150" / "gpu-core"
INCLUDE_DIR = MODULE_DIR / "include"
IOVA_SOURCE = MODULE_DIR / "src" / "sm8150_gpu_iova.c"
PAGED_SOURCE = MODULE_DIR / "src" / "arm_smmu4k" / "ArmSmmu4KPaged.c"
TEST_SRC = MODULE_DIR / "tests" / "test_gpu_iova.c"
HEADER = INCLUDE_DIR / "sm8150_gpu_iova.h"
FLAGS = [
    "-std=c11",
    "-O2",
    "-fno-builtin",
    "-fno-stack-protector",
    "-Wall",
    "-Wextra",
    "-Werror",
]
ALLOWED_UNDEFINED = {
    "ArmSmmu4KPagedNeed",
    "ArmSmmu4KPagedReserve",
    "ArmSmmu4KPagedCancel",
    "ArmSmmu4KPagedMap",
    "ArmSmmu4KPagedUnmap",
}
FORBIDDEN_TOKENS = (
    "malloc(",
    "calloc(",
    "realloc(",
    "free(",
    "memcpy(",
    "memset(",
    "printf(",
    "stdio.h",
    "stdlib.h",
    "string.h",
    "pthread",
    "IOKit/",
)

MUTATIONS = (
    (
        "alloc_align_round_up_removed",
        "        aligned = (start + mask) & ~mask;\n",
        "        aligned = start;\n",
        "alloc_aligns_up_within_region",
    ),
    (
        "alloc_window_end_boundary_off_by_one",
        "        if (end > region_end || end > alloc->window_end) {\n",
        "        if (end > region_end || end >= alloc->window_end) {\n",
        "alloc_exact_window_fill_allowed",
    ),
    (
        "free_merge_adjacent_removed",
        "    prev_adjacent = at > 0 && alloc->regions[at - 1u].start + "
        "alloc->regions[at - 1u].bytes == iova;\n"
        "    next_adjacent = at < count && end == alloc->regions[at].start;\n",
        "    prev_adjacent = false && at > 0 && alloc->regions[at - 1u].start + "
        "alloc->regions[at - 1u].bytes == iova;\n"
        "    next_adjacent = false && at < count && end == alloc->regions[at].start;\n",
        "free_merges_adjacent_regions",
    ),
    (
        "alloc_capacity_failure_mutates_state",
        "        if (new_count > alloc->capacity) {\n"
        "            return ArmSmmu4KCapacity;\n"
        "        }\n",
        "        if (new_count > alloc->capacity) {\n"
        "            alloc->regions[i].start = aligned;\n"
        "            alloc->regions[i].bytes = bytes;\n"
        "            return ArmSmmu4KCapacity;\n"
        "        }\n",
        "alloc_capacity_failure_preserves_state",
    ),
    (
        "bridge_map_failure_iova_leak",
        "    status = ArmSmmu4KPagedMap(bridge->space, reservation, iova, bytes, runs, "
        "attrs, plan);\n"
        "    if (status != ArmSmmu4KSuccess) {\n"
        "        (void)sm8150_gpu_iova_free_range(bridge->alloc, iova, bytes);\n"
        "        ArmSmmu4KPagedCancel(bridge->space, reservation);\n"
        "        return status;\n"
        "    }\n",
        "    status = ArmSmmu4KPagedMap(bridge->space, reservation, iova, bytes, runs, "
        "attrs, plan);\n"
        "    if (status != ArmSmmu4KSuccess) {\n"
        "        ArmSmmu4KPagedCancel(bridge->space, reservation);\n"
        "        return status;\n"
        "    }\n",
        "bridge_map_malformed_run_returns_iova",
    ),
    (
        "bridge_map_failure_cancel_removed",
        "    status = ArmSmmu4KPagedMap(bridge->space, reservation, iova, bytes, runs, "
        "attrs, plan);\n"
        "    if (status != ArmSmmu4KSuccess) {\n"
        "        (void)sm8150_gpu_iova_free_range(bridge->alloc, iova, bytes);\n"
        "        ArmSmmu4KPagedCancel(bridge->space, reservation);\n"
        "        return status;\n"
        "    }\n",
        "    status = ArmSmmu4KPagedMap(bridge->space, reservation, iova, bytes, runs, "
        "attrs, plan);\n"
        "    if (status != ArmSmmu4KSuccess) {\n"
        "        (void)sm8150_gpu_iova_free_range(bridge->alloc, iova, bytes);\n"
        "        return status;\n"
        "    }\n",
        "bridge_map_malformed_run_returns_reserved_pages",
    ),
    (
        "bridge_unmap_releases_iova_on_failure",
        "    status = ArmSmmu4KPagedUnmap(bridge->space, iova, bytes, expect, retired, "
        "capacity, plan);\n"
        "    if (status == ArmSmmu4KSuccess)\n"
        "        (void)sm8150_gpu_iova_free_range(bridge->alloc, iova, bytes);\n"
        "    return status;\n",
        "    status = ArmSmmu4KPagedUnmap(bridge->space, iova, bytes, expect, retired, "
        "capacity, plan);\n"
        "    (void)sm8150_gpu_iova_free_range(bridge->alloc, iova, bytes);\n"
        "    return status;\n",
        "bridge_unmap_mismatch_keeps_iova",
    ),
    (
        "alloc_overflow_check_removed",
        "        if (bytes > UINT64_MAX - aligned) {\n"
        "            return ArmSmmu4KBadRange;\n"
        "        }\n",
        "        if (false && bytes > UINT64_MAX - aligned) {\n"
        "            return ArmSmmu4KBadRange;\n"
        "        }\n",
        "alloc_rejects_aligned_end_overflow",
    ),
)

INCLUDE_RE = re.compile(r'^\s*#\s*include\s*([<"])([^>"]+)[>"]', re.MULTILINE)


class GpuIovaBridgeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.compilers: list[str] = []
        for name in ("gcc", "clang"):
            found = shutil.which(name)
            if found:
                cls.compilers.append(found)
        if not cls.compilers:
            fallback = shutil.which("cc")
            if fallback:
                cls.compilers.append(fallback)
        if not cls.compilers:
            raise AssertionError("no host C compiler found (tried gcc, clang, cc)")
        cls.cc = cls.compilers[0]

    def _compile_object(self, source: Path, obj: Path, cc: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [cc, *FLAGS, f"-I{INCLUDE_DIR}", "-c", str(source), "-o", str(obj)],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )

    def _compile_binary(self, source: Path, binary: Path, cc: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                cc,
                *FLAGS,
                f"-I{INCLUDE_DIR}",
                str(TEST_SRC),
                str(source),
                str(PAGED_SOURCE),
                "-o",
                str(binary),
            ],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )

    def _run(self, binary: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(binary)],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def test_c_contract_passes(self) -> None:
        for cc in self.compilers:
            with self.subTest(compiler=Path(cc).name):
                with tempfile.TemporaryDirectory(prefix="gpu-iova-baseline-") as tmp:
                    binary = Path(tmp) / "test_gpu_iova"
                    compile_cp = self._compile_binary(IOVA_SOURCE, binary, cc)
                    self.assertEqual(
                        compile_cp.returncode,
                        0,
                        f"baseline compile failed:\n{compile_cp.stderr}",
                    )
                    run_cp = self._run(binary)
                    self.assertEqual(
                        run_cp.returncode,
                        0,
                        f"baseline test failed:\nstdout={run_cp.stdout}\nstderr={run_cp.stderr}",
                    )
                    self.assertIn("sm8150_gpu_iova: ok (", run_cp.stdout)

    def test_undefined_symbol_gate(self) -> None:
        nm = shutil.which("llvm-nm") or shutil.which("nm")
        self.assertIsNotNone(nm, "no nm tool available")
        ld = shutil.which("ld") or shutil.which("ld.lld")
        self.assertIsNotNone(ld, "no linker (ld) available")
        with tempfile.TemporaryDirectory(prefix="gpu-iova-nm-") as tmp:
            work = Path(tmp)
            iova_obj = work / "sm8150_gpu_iova.o"
            paged_obj = work / "ArmSmmu4KPaged.o"
            combined_obj = work / "combined.o"
            compile_iova = self._compile_object(IOVA_SOURCE, iova_obj, self.cc)
            self.assertEqual(
                compile_iova.returncode, 0, f"iova compile failed:\n{compile_iova.stderr}"
            )
            compile_paged = self._compile_object(PAGED_SOURCE, paged_obj, self.cc)
            self.assertEqual(
                compile_paged.returncode, 0, f"paged compile failed:\n{compile_paged.stderr}"
            )
            symbols = subprocess.run(
                [str(nm), "-u", str(iova_obj)],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            self.assertEqual(symbols.returncode, 0, symbols.stderr)
            undefined = [
                line.split()[-1] for line in symbols.stdout.splitlines() if line.strip()
            ]
            self.assertLessEqual(
                set(undefined),
                ALLOWED_UNDEFINED,
                f"sm8150_gpu_iova.o has non-whitelisted undefined symbols: {undefined}",
            )
            for forbidden in (
                "malloc",
                "calloc",
                "free",
                "memcpy",
                "memset",
                "printf",
                "abort",
            ):
                self.assertNotIn(forbidden, undefined)
            link_cp = subprocess.run(
                [str(ld), "-r", str(iova_obj), str(paged_obj), "-o", str(combined_obj)],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            self.assertEqual(link_cp.returncode, 0, f"ld -r failed:\n{link_cp.stderr}")
            combined_symbols = subprocess.run(
                [str(nm), "-u", str(combined_obj)],
                cwd=str(ROOT),
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            self.assertEqual(combined_symbols.returncode, 0, combined_symbols.stderr)
            self.assertEqual(
                combined_symbols.stdout.strip(),
                "",
                f"combined object has undefined symbols:\n{combined_symbols.stdout}",
            )

    def test_source_is_portable(self) -> None:
        source_text = IOVA_SOURCE.read_text(encoding="utf-8")
        header_text = HEADER.read_text(encoding="utf-8")
        self.assertTrue(
            source_text.startswith("/* SPDX-License-Identifier: BSD-2-Clause-Patent */")
        )
        self.assertTrue(
            header_text.startswith("/* SPDX-License-Identifier: BSD-2-Clause-Patent */")
        )
        for forbidden in FORBIDDEN_TOKENS:
            self.assertNotIn(forbidden, source_text, f"source must not use {forbidden}")
        def includes_of(text: str) -> set[str]:
            found: set[str] = set()
            for delimiter, name in INCLUDE_RE.findall(text):
                close = ">" if delimiter == "<" else '"'
                found.add(delimiter + name + close)
            return found

        self.assertEqual(includes_of(source_text), {'"sm8150_gpu_iova.h"'})
        self.assertEqual(
            includes_of(header_text),
            {"<stdbool.h>", "<stddef.h>", "<stdint.h>", '"ArmSmmu4KPaged.h"'},
        )

    def test_source_mutations_fail_named_checks(self) -> None:
        original = IOVA_SOURCE.read_text(encoding="utf-8")
        self.assertGreaterEqual(len(MUTATIONS), 6)
        for name, old, new, expected_check in MUTATIONS:
            with self.subTest(mutation=name):
                self.assertEqual(
                    original.count(old), 1, f"{name}: mutation anchor is not unique"
                )
                with tempfile.TemporaryDirectory(prefix="gpu-iova-mutation-") as tmp:
                    work = Path(tmp)
                    mutated = work / "sm8150_gpu_iova.c"
                    mutated.write_text(original.replace(old, new, 1), encoding="utf-8")
                    binary = work / "test_gpu_iova_mutated"
                    compile_cp = self._compile_binary(mutated, binary, self.cc)
                    self.assertEqual(
                        compile_cp.returncode,
                        0,
                        f"{name}: mutated source failed to compile:\n{compile_cp.stderr}",
                    )
                    run_cp = self._run(binary)
                    output = run_cp.stdout + run_cp.stderr
                    self.assertNotEqual(
                        run_cp.returncode, 0, f"{name}: mutation survived:\n{output}"
                    )
                    self.assertIn(
                        f"FAIL {expected_check}",
                        output,
                        f"{name}: wrong check failed:\n{output}",
                    )


if __name__ == "__main__":
    unittest.main()
