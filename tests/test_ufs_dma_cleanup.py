#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host checks for UFS CAP_64AS DMA guard and dma_free cleanup (T-M2-20).

Catches:
  - missing IOFreeContiguous wiring in XNU glue (dma_free callback, alloc
    failure release, explicit <4 GiB last-byte recheck);
  - missing dma_free callback validation/forwarding in root/backend contracts;
  - CAP_64AS guard removal (high DMA block accepted under CAP_64AS=0);
  - off-by-one on the exact 0xFFFFFFFF last-byte safe endpoint (`>=` vs `>`);
  - leaking the DMA allocation on alignment/UINT64_MAX overflow failure.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODULE_DIR = ROOT / "drivers" / "soc" / "sm8150" / "ufs"
CLOCK_INCLUDE = ROOT / "drivers" / "soc" / "sm8150" / "clock-rpmh" / "include"
BACKEND_HEADER = MODULE_DIR / "include" / "sm8150_ufs_backend.h"
BACKEND_SOURCE = MODULE_DIR / "src" / "sm8150_ufs_backend.c"
ROOT_HEADER = MODULE_DIR / "include" / "sm8150_ufs_root.h"
ROOT_SOURCE = MODULE_DIR / "src" / "sm8150_ufs_root.c"
XNU_GLUE_SOURCE = MODULE_DIR / "src" / "sm8150_ufs_xnu_glue.c"

# Matches tools/build C_TEST_FLAGS (no relaxed warning flags).
C_TEST_FLAGS = ("-std=c11", "-Wall", "-Wextra", "-Werror", "-O2")

CAP64AS_BLOCK = (
    "    /* CAP_64AS=0: entire block must end below 4 GiB; overflow rejected above. */\n"
    "    if ((state->capabilities & SM8150_UFS_CAP_64_ADDRESSING) == 0u &&\n"
    "        dma_pa + (uint64_t)state->dma_size - 1u > UINT32_MAX) {\n"
    "        state->hw.dma_free(state->hw.ctx, dma_va, state->dma_size);\n"
    "        return SM8150_UFS_BACKEND_ERR_DMA;\n"
    "    }\n"
)
ALIGN_OVERFLOW_BLOCK = (
    "    if (((uintptr_t)dma_va & (SM8150_UFS_UTRL_ALIGN - 1u)) != 0u ||\n"
    "        (dma_pa & (SM8150_UFS_UTRL_ALIGN - 1u)) != 0u ||\n"
    "        dma_pa > UINT64_MAX - (uint64_t)state->dma_size) {\n"
    "        state->hw.dma_free(state->hw.ctx, dma_va, state->dma_size);\n"
    "        return SM8150_UFS_BACKEND_ERR_DMA;\n"
    "    }\n"
)

# name -> (old anchor, replacement, expected host C test FAIL message substring)
MUTATION_CASES = {
    "cap64as_guard_removed": (
        CAP64AS_BLOCK,
        "",
        "FAIL: CAP_64AS=0 high address >=4GiB must fail ERR_DMA",
    ),
    "uint32_max_off_by_one": (
        "dma_pa + (uint64_t)state->dma_size - 1u > UINT32_MAX",
        "dma_pa + (uint64_t)state->dma_size - 1u >= UINT32_MAX",
        "FAIL: CAP_64AS=0 block ending exactly at 0xFFFFFFFF must succeed without free",
    ),
    "overflow_free_removed": (
        ALIGN_OVERFLOW_BLOCK,
        ALIGN_OVERFLOW_BLOCK.replace(
            "        state->hw.dma_free(state->hw.ctx, dma_va, state->dma_size);\n",
            "",
        ),
        "FAIL: CAP_64AS=0 UINT64_MAX overflow neighborhood must fail ERR_DMA and free once",
    ),
}


def _compiler() -> str | None:
    env_cc = os.environ.get("CC")
    if env_cc and env_cc.strip():
        return env_cc.strip().split()[0]
    return shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")


def _backend_compile_cmd(module_root: Path, output: Path) -> list[str]:
    manifest = json.loads(
        (module_root / "module.json").read_text(encoding="utf-8")
    )
    target = next(
        t for t in manifest["tests"] if t["name"] == "sm8150_ufs_backend_host"
    )
    compiler = _compiler()
    assert compiler is not None, "no host C compiler available"
    cmd = [compiler, *C_TEST_FLAGS]
    for rel in manifest["include_dirs"]:
        cmd.append(f"-I{module_root / rel}")
    for dep in manifest.get("depends", []):
        cmd.append(f"-I{ROOT / 'drivers' / dep / 'include'}")
    cmd.extend(str(module_root / rel) for rel in target["sources"])
    cmd.extend(["-o", str(output)])
    return cmd


def run_backend_mutation(name: str):
    """Apply one exact unique-anchor mutation, compile and run C host test.

    Returns (compile_cmd, compile_completed, run_completed_or_none,
    tmpdir_cleaned). Both processes are finished before the temporary
    directory is removed, so results are safe to inspect or archive.
    """
    if name not in MUTATION_CASES:
        raise KeyError(name)
    old, new, _needle = MUTATION_CASES[name]
    with tempfile.TemporaryDirectory(prefix="ufs-dma-mutation-") as tmp:
        work = Path(tmp)
        module_copy = work / "ufs"
        shutil.copytree(MODULE_DIR, module_copy)
        source_path = module_copy / "src" / "sm8150_ufs_backend.c"
        text = source_path.read_text(encoding="utf-8")
        assert text.count(old) == 1, f"mutation anchor not unique for {name}"
        source_path.write_text(text.replace(old, new, 1), encoding="utf-8")
        binary = work / "sm8150_ufs_backend_host"
        cmd = _backend_compile_cmd(module_copy, binary)
        compiled = subprocess.run(cmd, capture_output=True, text=True)
        if compiled.returncode != 0:
            return cmd, compiled, None, not work.exists()
        run = subprocess.run(
            [str(binary)], capture_output=True, text=True, timeout=30
        )
    return cmd, compiled, run, not work.exists()


class UfsDmaCleanupSourceContractTest(unittest.TestCase):
    def test_backend_and_root_dma_free_wiring(self) -> None:
        backend_h = BACKEND_HEADER.read_text(encoding="utf-8")
        backend_c = BACKEND_SOURCE.read_text(encoding="utf-8")
        root_h = ROOT_HEADER.read_text(encoding="utf-8")
        root_c = ROOT_SOURCE.read_text(encoding="utf-8")
        self.assertIn("#define SM8150_UFS_CAP_64_ADDRESSING 0x01000000u", backend_h)
        self.assertIn("include/ufs/ufshci.h:77", backend_h)
        self.assertIn(
            "void (*dma_free)(void *ctx, void *va, size_t size);", backend_h
        )
        self.assertIn(
            "void (*dma_free)(void *ctx, void *va, size_t size);", root_h
        )
        self.assertIn("hw->dma_free == NULL ||", backend_c)
        self.assertIn("ops->dma_free == NULL ||", root_c)
        self.assertIn("root_state.hw.dma_free = ops->dma_free;", root_c)
        self.assertIn("SM8150_UFS_CAP_64_ADDRESSING", backend_c)
        self.assertIn(
            "dma_pa + (uint64_t)state->dma_size - 1u > UINT32_MAX", backend_c
        )
        self.assertIn("sm8150_ufs_backend_deinit", backend_c)
        deinit_body = backend_c.split("void sm8150_ufs_backend_deinit(", 1)[1]
        deinit_body = deinit_body.split("\n}", 1)[0]
        self.assertNotIn("dma_free", deinit_body)

    def test_glue_iofree_contiguous_contract(self) -> None:
        glue = XNU_GLUE_SOURCE.read_text(encoding="utf-8")
        self.assertIn(
            "extern void IOFreeContiguous(void *address, uint64_t size);", glue
        )
        self.assertIn("IOFreeContiguous(address, (uint64_t)size);", glue)
        self.assertIn("IOFreeContiguous(va, (uint64_t)size);", glue)
        self.assertIn("static void xnu_dma_free(", glue)
        self.assertIn("if (va == NULL || size == 0u) {", glue)
        self.assertIn("ops.dma_free = xnu_dma_free;", glue)
        self.assertIn("if (address != NULL) {\n", glue)
        self.assertIn("physical > 0xffffffffu", glue)
        self.assertIn("(uint64_t)size - 1u > 0xffffffffu - physical", glue)
        for citation in (
            "iokit/Kernel/IOLib.cpp:873-877",
            "iokit/IOKit/IOLib.h:254-260",
            "iokit/Kernel/IOLib.cpp:903-935",
        ):
            self.assertIn(citation, glue)


class UfsDmaCleanupCMutationTest(unittest.TestCase):
    def test_baseline_backend_c_host_test_compiles_and_passes(self) -> None:
        if _compiler() is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory(prefix="ufs-dma-baseline-") as tmp:
            binary = Path(tmp) / "sm8150_ufs_backend_host"
            cmd = _backend_compile_cmd(MODULE_DIR, binary)
            compiled = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(
                compiled.returncode,
                0,
                msg=f"baseline C compile failed:\n{compiled.stderr}",
            )
            self.assertEqual(compiled.stderr.strip(), "", "expected zero warnings")
            run = subprocess.run([str(binary)], capture_output=True, text=True)
            self.assertEqual(run.returncode, 0, msg=f"{run.stdout}\n{run.stderr}")
            self.assertIn("all checks passed", run.stdout)

    def _assert_mutation_caught(self, name: str) -> None:
        if _compiler() is None:
            self.skipTest("no host C compiler available")
        _cmd, compiled, run, cleaned = run_backend_mutation(name)
        self.assertEqual(
            compiled.returncode,
            0,
            msg=f"{name}: mutated C source must compile cleanly (rc=0):\n"
                f"{compiled.stderr}",
        )
        self.assertEqual(compiled.stderr.strip(), "", f"{name}: unexpected warning")
        assert run is not None
        self.assertTrue(cleaned, f"{name}: temp directory not cleaned up")
        self.assertNotEqual(
            run.returncode, 0, msg=f"{name}: mutated C test unexpectedly passed"
        )
        combined = run.stderr + "\n" + run.stdout
        self.assertIn("FAIL:", combined, msg=f"{name}: missing FAIL marker")
        self.assertIn(MUTATION_CASES[name][2], combined)

    def test_mutation_cap64as_guard_removed_fails(self) -> None:
        self._assert_mutation_caught("cap64as_guard_removed")

    def test_mutation_uint32_max_off_by_one_fails(self) -> None:
        self._assert_mutation_caught("uint32_max_off_by_one")

    def test_mutation_overflow_free_removed_fails(self) -> None:
        self._assert_mutation_caught("overflow_free_removed")


if __name__ == "__main__":
    unittest.main()
