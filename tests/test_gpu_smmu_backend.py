"""Host tests for the SM8150 SMMU backend core (T-M3-01, debug-only).

These tests catch:
  - kernel-link hazards: compiling src/sm8150_smmu_backend.c alone with the
    kernel-style flags must reference only the two bridge entry points
    (sm8150_gpu_iova_unmap, ArmSmmu4KPagedRelease) under nm -u, and
    `ld -r` with sm8150_gpu_iova.o + ArmSmmu4KPaged.o must leave zero
    undefined symbols (no malloc/free/memcpy/memset/printf/libc);
  - C contract regressions in
    drivers/soc/sm8150/gpu-core/tests/test_smmu_backend.c (SMMUv2 offset
    constants, cb_base overflow, active-bank ASID scan with inactive-bank
    TTBR isolation, TLBI invalidate->sync->status ordering, hard max_polls
    timeout, TTBR0 low/high word programming, bridge UNMAP < INV_WRITE <
    SYNC_WRITE < STATUS_READ < RELEASE ordering, timeout skips Release,
    bank-disabled refusal, unmap-failure propagation);
  - source mutations that swap the invalidate/sync writes, double the poll
    budget, release retired pages despite a sync timeout, or probe the TTBR
    words of inactive context banks; every mutation must compile with rc 0
    and make the C test exit non-zero with the matching FAIL check;
  - sanitizer regressions: a UBSan build must run clean; an ASan+UBSan build
    must run clean on hosts where the ASan runtime can map its shadow
    (hosts whose kernel refuses the shadow reservation skip with an
    environment note instead of hiding a defect).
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
BACKEND_SOURCE = MODULE_DIR / "src" / "sm8150_smmu_backend.c"
BACKEND_HEADER = MODULE_DIR / "include" / "sm8150_smmu_backend.h"
IOVA_SOURCE = MODULE_DIR / "src" / "sm8150_gpu_iova.c"
PAGED_SOURCE = MODULE_DIR / "src" / "arm_smmu4k" / "ArmSmmu4KPaged.c"
TEST_SRC = MODULE_DIR / "tests" / "test_smmu_backend.c"
README = MODULE_DIR / "README.md"
MODULE_JSON = MODULE_DIR / "module.json"
MANIFEST = ROOT / "kernel" / "subsystems" / "gpu" / "manifest.toml"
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
    "ArmSmmu4KPagedRelease",
    "sm8150_gpu_iova_unmap",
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
ASAN_SHADOW_FAILURE = "ReserveShadowMemoryRange failed"

MUTATIONS = (
    (
        "tlbi_sync_write_order_swapped",
        "    io->write32(io->ctx, invalidate_offset, SM8150_SMMU_TLBI_VALUE);\n"
        "    io->write32(io->ctx, sync_offset, SM8150_SMMU_TLBI_VALUE);\n",
        "    io->write32(io->ctx, sync_offset, SM8150_SMMU_TLBI_VALUE);\n"
        "    io->write32(io->ctx, invalidate_offset, SM8150_SMMU_TLBI_VALUE);\n",
        "tlbi_sync_writes_invalidate_before_sync",
    ),
    (
        "tlbi_sync_budget_doubled",
        "    for (poll = 0u; poll < max_polls; ++poll) {\n",
        "    for (poll = 0u; poll < max_polls * 2u; ++poll) {\n",
        "tlbi_sync_timeout_at_budget",
    ),
    (
        "bridge_release_on_timeout",
        "    if (sync != SM8150_SMMU_OK) {\n"
        "        /* Skip Release: the retired pages wait for a completed TLBSYNC. */\n"
        "        return sync;\n"
        "    }\n",
        "    if (false && sync != SM8150_SMMU_OK) {\n"
        "        /* Skip Release: the retired pages wait for a completed TLBSYNC. */\n"
        "        return sync;\n"
        "    }\n",
        "bridge_release_skipped_on_timeout",
    ),
    (
        "asid_scan_inactive_bank_probe",
        "        if ((sctlr & 1u) == 0u || ((cbar >> 16) & 3u) == 0u) {\n"
        "            continue;\n"
        "        }\n",
        "        if (false && ((sctlr & 1u) == 0u || ((cbar >> 16) & 3u) == 0u)) {\n"
        "            continue;\n"
        "        }\n",
        "asid_scan_skips_inactive_bank_ttbr",
    ),
)

INCLUDE_RE = re.compile(r'^\s*#\s*include\s*([<"])([^>"]+)[>"]', re.MULTILINE)


class GpuSmmuBackendTest(unittest.TestCase):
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

    def _compile_binary(self, source: Path, binary: Path, cc: str,
                        extra_flags: list[str] | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                cc,
                *FLAGS,
                *(extra_flags or []),
                f"-I{INCLUDE_DIR}",
                str(TEST_SRC),
                str(source),
                str(IOVA_SOURCE),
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

    def _compile_object(self, source: Path, obj: Path, cc: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [cc, *FLAGS, f"-I{INCLUDE_DIR}", "-c", str(source), "-o", str(obj)],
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
                with tempfile.TemporaryDirectory(prefix="smmu-backend-baseline-") as tmp:
                    binary = Path(tmp) / "test_smmu_backend"
                    compile_cp = self._compile_binary(BACKEND_SOURCE, binary, cc)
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
                    self.assertIn("sm8150_smmu_backend: ok (", run_cp.stdout)

    def test_undefined_symbol_gate(self) -> None:
        nm = shutil.which("llvm-nm") or shutil.which("nm")
        self.assertIsNotNone(nm, "no nm tool available")
        ld = shutil.which("ld") or shutil.which("ld.lld")
        self.assertIsNotNone(ld, "no linker (ld) available")
        with tempfile.TemporaryDirectory(prefix="smmu-backend-nm-") as tmp:
            work = Path(tmp)
            backend_obj = work / "sm8150_smmu_backend.o"
            iova_obj = work / "sm8150_gpu_iova.o"
            paged_obj = work / "ArmSmmu4KPaged.o"
            combined_obj = work / "combined.o"
            for source, obj in (
                (BACKEND_SOURCE, backend_obj),
                (IOVA_SOURCE, iova_obj),
                (PAGED_SOURCE, paged_obj),
            ):
                compile_cp = self._compile_object(source, obj, self.cc)
                self.assertEqual(
                    compile_cp.returncode, 0, f"{source.name} compile failed:\n{compile_cp.stderr}"
                )
            symbols = subprocess.run(
                [str(nm), "-u", str(backend_obj)],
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
                f"sm8150_smmu_backend.o has non-whitelisted undefined symbols: {undefined}",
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
                [str(ld), "-r", str(backend_obj), str(iova_obj), str(paged_obj),
                 "-o", str(combined_obj)],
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

    def test_sanitizers(self) -> None:
        with tempfile.TemporaryDirectory(prefix="smmu-backend-san-") as tmp:
            work = Path(tmp)
            ub_binary = work / "test_smmu_backend_ubsan"
            ub_cp = self._compile_binary(
                BACKEND_SOURCE, ub_binary, self.cc, ["-fsanitize=undefined"]
            )
            self.assertEqual(ub_cp.returncode, 0, f"UBSan compile failed:\n{ub_cp.stderr}")
            ub_run = self._run(ub_binary)
            output = ub_run.stdout + ub_run.stderr
            self.assertEqual(
                ub_run.returncode, 0, f"UBSan reported an error:\n{output}"
            )
            self.assertNotIn("runtime error", output)
            self.assertIn("sm8150_smmu_backend: ok (", ub_run.stdout)

            asan_binary = work / "test_smmu_backend_asan"
            asan_cp = self._compile_binary(
                BACKEND_SOURCE,
                asan_binary,
                self.cc,
                ["-fsanitize=address,undefined", "-fno-omit-frame-pointer"],
            )
            self.assertEqual(
                asan_cp.returncode, 0, f"ASan compile failed:\n{asan_cp.stderr}"
            )
            asan_run = self._run(asan_binary)
            output = asan_run.stdout + asan_run.stderr
            if (
                asan_run.returncode != 0
                and ASAN_SHADOW_FAILURE in output
            ):
                # The host kernel refuses the ASan shadow reservation (the
                # same failure hits a hello-world ASan binary here); the gate
                # still runs on capable hosts (CI) and any real defect must
                # not hide behind this skip.
                self.skipTest(
                    "ASan runtime cannot map shadow memory on this host "
                    "(errno 12 on shadow reservation); UBSan build ran clean"
                )
            self.assertEqual(
                asan_run.returncode,
                0,
                f"ASan/UBSan reported an error:\n{output}",
            )
            self.assertIn("sm8150_smmu_backend: ok (", asan_run.stdout)

    def test_source_is_portable_and_wired(self) -> None:
        source_text = BACKEND_SOURCE.read_text(encoding="utf-8")
        header_text = BACKEND_HEADER.read_text(encoding="utf-8")
        readme = README.read_text(encoding="utf-8")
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

        self.assertEqual(includes_of(source_text), {'"sm8150_smmu_backend.h"'})
        self.assertEqual(
            includes_of(header_text),
            {"<stdbool.h>", "<stddef.h>", "<stdint.h>", '"sm8150_gpu_iova.h"'},
        )
        for needle in ("0x618", "0x7f0", "0x7f4", "IHI", "0062"):
            self.assertIn(needle, header_text)

        # Wiring: module.json sources and the subsystem manifest host_tests
        # list this task's additions.
        import json

        import tomllib

        data = json.loads(MODULE_JSON.read_text(encoding="utf-8"))
        self.assertIn("src/sm8150_smmu_backend.c", data["sources"])
        manifest = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))
        self.assertIn("tests/test_gpu_smmu_backend.py", manifest["host_tests"])
        self.assertIn("T-M3-01", readme)

    def test_source_mutations_fail_named_checks(self) -> None:
        original = BACKEND_SOURCE.read_text(encoding="utf-8")
        self.assertGreaterEqual(len(MUTATIONS), 4)
        for name, old, new, expected_check in MUTATIONS:
            with self.subTest(mutation=name):
                self.assertEqual(
                    original.count(old), 1, f"{name}: mutation anchor is not unique"
                )
                with tempfile.TemporaryDirectory(prefix="smmu-backend-mutation-") as tmp:
                    work = Path(tmp)
                    mutated = work / "sm8150_smmu_backend.c"
                    mutated.write_text(original.replace(old, new, 1), encoding="utf-8")
                    binary = work / "test_smmu_backend_mutated"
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
