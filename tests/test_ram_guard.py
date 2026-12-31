"""Host tests for the T-M1-36 RAM auto-fastboot watchdog guard core.

These tests catch:
  - C contract regressions in
    drivers/soc/sm8150/platform/tests/test_ram_guard.c (argument rejection
    before IO, timeout/tick arithmetic, PON spare RMW masking, PON revision
    enable-register selection, reset-type sequence and delay range, ordered
    watchdog arm/disarm, failure rollback/disarm and determinism);
  - portability violations (libc/IO headers or allocation/formatting calls)
    in src/sm8150_ram_guard.c;
  - host-ABI link hazards: compiling sm8150_ram_guard.c alone must reference
    only the whitelisted power_policy_plan_restart symbol under nm -u, and
    `ld -r` with power_policy.o must leave zero undefined symbols;
  - source mutations that break spare masking, rev0 enable-register choice,
    delay parameters, watchdog reset ordering, timeout upper bound, PON
    failure disarm/return handling or the disarm value; each mutation must
    compile with rc 0 and make the C test exit non-zero with the matching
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
MODULE_DIR = ROOT / "drivers" / "soc" / "sm8150" / "platform"
INCLUDE_DIR = MODULE_DIR / "include"
SOURCE = MODULE_DIR / "src" / "sm8150_ram_guard.c"
HEADER = INCLUDE_DIR / "sm8150_ram_guard.h"
TEST_SRC = MODULE_DIR / "tests" / "test_ram_guard.c"
POWER_POLICY_INCLUDE = ROOT / "drivers" / "protocol" / "power-policy" / "include"
POWER_POLICY_SOURCE = (
    ROOT / "drivers" / "protocol" / "power-policy" / "src" / "power_policy.c"
)
FLAGS = [
    "-std=c11",
    "-O2",
    "-fno-builtin",
    "-fno-stack-protector",
    "-Wall",
    "-Wextra",
    "-Werror",
]
# Exact undefined-symbol whitelist for the standalone guard object. Only the
# power_policy_* functions actually called by sm8150_ram_guard.c are allowed.
ALLOWED_UNDEFINED = {
    "power_policy_plan_restart",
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
        "spare_reason_shift_zero",
        "    shifted = reason << PLATFORM_PON_SPARE_REASON_SHIFT;\n",
        "    shifted = reason;\n",
        "arm_rev0_spare_rmw_preserves_bit0",
    ),
    (
        "pon_rev0_enable_uses_ctl2",
        "    enable_offset = pon_rev2 == 0u\n"
        "                        ? (uint16_t)PLATFORM_PON_RESET_CTL_OFFSET\n"
        "                        : (uint16_t)PLATFORM_PON_RESET_CTL2_OFFSET;\n",
        "    enable_offset = pon_rev2 == 1u\n"
        "                        ? (uint16_t)PLATFORM_PON_RESET_CTL2_OFFSET\n"
        "                        : (uint16_t)PLATFORM_PON_RESET_CTL2_OFFSET;\n",
        "arm_rev0_enable_register_cleared",
    ),
    (
        "delay_range_swapped",
        "    if (io->delay_us(io->ctx, PLATFORM_PON_ENABLE_DELAY_MIN_US,\n"
        "                     PLATFORM_PON_ENABLE_DELAY_MAX_US) != 0) {\n",
        "    if (io->delay_us(io->ctx, PLATFORM_PON_ENABLE_DELAY_MAX_US,\n"
        "                     PLATFORM_PON_ENABLE_DELAY_MIN_US) != 0) {\n",
        "arm_rev0_delay_range_exact",
    ),
    (
        "wdt_rst_step_removed",
        "    status = ram_guard_wdt_write32(io, wdt_base,\n"
        "                                   SM8150_RAM_GUARD_WDT_RST_OFFSET,\n"
        "                                   SM8150_RAM_GUARD_WDT_RST_VALUE);\n"
        "    if (status != SM8150_RAM_GUARD_OK) {\n"
        "        ram_guard_rollback_wdt(io, wdt_base);\n"
        "        return status;\n"
        "    }\n",
        "",
        "arm_rev0_wdt_rst_step",
    ),
    (
        "timeout_upper_bound_off_by_one",
        "        timeout_s > SM8150_RAM_GUARD_MAX_TIMEOUT_S) {\n",
        "        timeout_s > SM8150_RAM_GUARD_MAX_TIMEOUT_S + 1u) {\n",
        "reject_timeout_above_max",
    ),
    (
        "pon_reason_failure_no_disarm",
        "        case POWER_POLICY_STEP_SET_PON_REASON:\n"
        "            status = ram_guard_set_pon_spare_reason(io, step->pon_reason);\n"
        "            if (status != SM8150_RAM_GUARD_OK) {\n"
        "                ram_guard_rollback_wdt(io, wdt_base);\n"
        "                return status;\n"
        "            }\n",
        "        case POWER_POLICY_STEP_SET_PON_REASON:\n"
        "            status = ram_guard_set_pon_spare_reason(io, step->pon_reason);\n"
        "            if (status != SM8150_RAM_GUARD_OK) {\n"
        "                return status;\n"
        "            }\n",
        "fault_spare_write_disarms",
    ),
    (
        "pon_reason_failure_continues",
        "        case POWER_POLICY_STEP_SET_PON_REASON:\n"
        "            status = ram_guard_set_pon_spare_reason(io, step->pon_reason);\n"
        "            if (status != SM8150_RAM_GUARD_OK) {\n"
        "                ram_guard_rollback_wdt(io, wdt_base);\n"
        "                return status;\n"
        "            }\n",
        "        case POWER_POLICY_STEP_SET_PON_REASON:\n"
        "            status = ram_guard_set_pon_spare_reason(io, step->pon_reason);\n"
        "            if (status != SM8150_RAM_GUARD_OK) {\n"
        "                ram_guard_rollback_wdt(io, wdt_base);\n"
        "                break;\n"
        "            }\n",
        "fault_spare_write_returns_error",
    ),
    (
        "disarm_writes_enable_one",
        "    uint32_t value = SM8150_RAM_GUARD_WDT_DISABLE;\n",
        "    uint32_t value = SM8150_RAM_GUARD_WDT_ENABLE;\n",
        "disarm_writes_disable_zero",
    ),
)

INCLUDE_RE = re.compile(r'^\s*#\s*include\s*([<"])([^>"]+)[>"]', re.MULTILINE)


class RamGuardTest(unittest.TestCase):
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

    def _compile_binary(self, source: Path, binary: Path, cc: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                cc,
                *FLAGS,
                f"-I{INCLUDE_DIR}",
                f"-I{POWER_POLICY_INCLUDE}",
                str(TEST_SRC),
                str(source),
                str(POWER_POLICY_SOURCE),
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
            [
                cc,
                *FLAGS,
                f"-I{INCLUDE_DIR}",
                f"-I{POWER_POLICY_INCLUDE}",
                "-c",
                str(source),
                "-o",
                str(obj),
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
                with tempfile.TemporaryDirectory(prefix="ram-guard-baseline-") as tmp:
                    binary = Path(tmp) / "test_ram_guard"
                    compile_cp = self._compile_binary(SOURCE, binary, cc)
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
                    self.assertIn("sm8150_ram_guard: ok (", run_cp.stdout)

    def test_source_is_portable(self) -> None:
        source_text = SOURCE.read_text(encoding="utf-8")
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

        self.assertEqual(
            includes_of(source_text),
            {
                "<stdbool.h>",
                '"sm8150_ram_guard.h"',
                '"power_policy.h"',
                '"sm8150_platform.h"',
            },
        )
        self.assertEqual(includes_of(header_text), {"<stddef.h>", "<stdint.h>"})

    def test_undefined_symbol_gate(self) -> None:
        nm = shutil.which("llvm-nm") or shutil.which("nm")
        self.assertIsNotNone(nm, "no nm tool available")
        ld = shutil.which("ld") or shutil.which("ld.lld")
        self.assertIsNotNone(ld, "no linker (ld) available")
        with tempfile.TemporaryDirectory(prefix="ram-guard-nm-") as tmp:
            work = Path(tmp)
            guard_obj = work / "sm8150_ram_guard.o"
            policy_obj = work / "power_policy.o"
            combined_obj = work / "combined.o"
            compile_guard = self._compile_object(SOURCE, guard_obj, self.cc)
            self.assertEqual(
                compile_guard.returncode,
                0,
                f"guard compile failed:\n{compile_guard.stderr}",
            )
            compile_policy = self._compile_object(
                POWER_POLICY_SOURCE, policy_obj, self.cc
            )
            self.assertEqual(
                compile_policy.returncode,
                0,
                f"policy compile failed:\n{compile_policy.stderr}",
            )
            symbols = subprocess.run(
                [str(nm), "-u", str(guard_obj)],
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
                f"sm8150_ram_guard.o has non-whitelisted undefined symbols: {undefined}",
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
                [str(ld), "-r", str(guard_obj), str(policy_obj), "-o", str(combined_obj)],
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

    def test_source_mutations_fail_named_checks(self) -> None:
        original = SOURCE.read_text(encoding="utf-8")
        self.assertGreaterEqual(len(MUTATIONS), 6)
        for name, old, new, expected_check in MUTATIONS:
            with self.subTest(mutation=name):
                self.assertEqual(
                    original.count(old), 1, f"{name}: mutation anchor is not unique"
                )
                with tempfile.TemporaryDirectory(prefix="ram-guard-mutation-") as tmp:
                    work = Path(tmp)
                    mutated = work / "sm8150_ram_guard.c"
                    mutated.write_text(original.replace(old, new, 1), encoding="utf-8")
                    binary = work / "test_ram_guard_mutated"
                    compile_cp = self._compile_binary(mutated, binary, self.cc)
                    self.assertEqual(
                        compile_cp.returncode,
                        0,
                        f"{name}: mutated source failed to compile:\n{compile_cp.stderr}",
                    )
                    run_cp = self._run(binary)
                    output = run_cp.stdout + run_cp.stderr
                    self.assertNotEqual(
                        run_cp.returncode,
                        0,
                        f"{name}: mutation survived:\n{output}",
                    )
                    self.assertIn(
                        f"FAIL {expected_check}",
                        output,
                        f"{name}: wrong check failed:\n{output}",
                    )


if __name__ == "__main__":
    unittest.main()
