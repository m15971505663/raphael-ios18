"""Host tests for the SM8150 GPU single-ring core module (T-M3-PRE-03).

These tests catch:
  - module/manifest/modules.toml wiring drift (module missing from debug or
    leaking into daily/recovery, wrong ABI/link_check declarations, missing
    subsystem manifest host_tests or forbidden cross-module includes);
  - C contract regressions in drivers/soc/sm8150/gpu-core/tests/test_gpu_core.c;
  - source mutations that remove queue predecessor reached gating, event wait
    gating, Desktop priority, least-served program fairness, queue served_seq
    round-robin, hang threshold/single notification, closed-program recovery
    skip or the stood second-recovery rule; every mutation must compile with
    rc 0 and make the C test exit non-zero with the matching FAIL check.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODULE_DIR = ROOT / "drivers" / "soc" / "sm8150" / "gpu-core"
MODULE_JSON = MODULE_DIR / "module.json"
HEADER = MODULE_DIR / "include" / "sm8150_gpu_core.h"
ABI_HEADER = MODULE_DIR / "include" / "sm8150_gpu_abi.h"
SOURCE = MODULE_DIR / "src" / "sm8150_gpu_core.c"
TEST_SRC = MODULE_DIR / "tests" / "test_gpu_core.c"
README = MODULE_DIR / "README.md"
MANIFEST = ROOT / "kernel" / "subsystems" / "gpu" / "manifest.toml"
MODULES = ROOT / "boards" / "raphael" / "modules.toml"
FLAGS = ["-std=c11", "-Wall", "-Wextra", "-Werror", "-O2"]

MUTATIONS = (
    (
        "queue_predecessor_reached_removed",
        "    if (queue->reached < job->value - 1u) {\n",
        "    if (false && queue->reached < job->value - 1u) {\n",
        "queue_reached_blocks_later_same_queue_job",
    ),
    (
        "event_wait_removed",
        "        if (event->value < job->waits[index].value) {\n",
        "        if (false && event->value < job->waits[index].value) {\n",
        "wait_blocks_until_event_reached",
    ),
    (
        "desktop_priority_removed",
        "    if (program_a->render_server != program_b->render_server) {\n",
        "    if (false && program_a->render_server != program_b->render_server) {\n",
        "desktop_job_boundary_priority",
    ),
    (
        "fairness_least_served_removed",
        "        if (program_a->served_units != program_b->served_units) {\n",
        "        if (false && program_a->served_units != program_b->served_units) {\n",
        "fairness_least_served_program",
    ),
    (
        "queue_round_robin_removed",
        "    if (queue_a->served_seq != queue_b->served_seq) {\n",
        "    if (false && queue_a->served_seq != queue_b->served_seq) {\n",
        "queue_round_robin_at_boundary",
    ),
    (
        "hang_threshold_removed",
        "    if (!core->failure_notified && core->no_progress_ticks >= core->config_hang_ticks) {\n",
        "    if (false && !core->failure_notified && "
        "core->no_progress_ticks >= core->config_hang_ticks) {\n",
        "tick_reports_hang_once_at_threshold",
    ),
    (
        "hang_single_notification_removed",
        "    if (!core->failure_notified && core->no_progress_ticks >= core->config_hang_ticks) {\n",
        "    if (core->no_progress_ticks >= core->config_hang_ticks) {\n",
        "tick_reports_hang_once_at_threshold",
    ),
    (
        "closed_program_skip_removed",
        "        bool skip = blame || job->stood || core->programs[job->program_slot].closed;\n",
        "        bool skip = blame || job->stood;\n",
        "recover_skips_closed_program_job",
    ),
    (
        "stood_rule_removed",
        "        bool skip = blame || job->stood || core->programs[job->program_slot].closed;\n",
        "        bool skip = blame || core->programs[job->program_slot].closed;\n",
        "recover_stood_skipped_second_time",
    ),
)


def _load_contract():
    loader = importlib.machinery.SourceFileLoader(
        "raphael_gpu_core_module_contract_test", str(ROOT / "kernel" / "module_contract.py")
    )
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = module
    loader.exec_module(module)
    return module


class GpuCoreModuleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        for name in ("cc", "gcc", "clang"):
            found = shutil.which(name)
            if found:
                cls.cc = found
                break
        else:
            raise AssertionError("no host C compiler found (tried cc, gcc, clang)")

    def _compile(self, source: Path, binary: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                self.cc,
                *FLAGS,
                f"-I{MODULE_DIR / 'include'}",
                str(TEST_SRC),
                str(source),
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
        with tempfile.TemporaryDirectory(prefix="gpu-core-baseline-") as tmp:
            binary = Path(tmp) / "test_gpu_core"
            compile_cp = self._compile(SOURCE, binary)
            self.assertEqual(
                compile_cp.returncode, 0, f"baseline compile failed:\n{compile_cp.stderr}"
            )
            run_cp = self._run(binary)
            self.assertEqual(
                run_cp.returncode,
                0,
                f"baseline test failed:\nstdout={run_cp.stdout}\nstderr={run_cp.stderr}",
            )
            self.assertIn("sm8150_gpu_core: ok (", run_cp.stdout)

    def test_source_mutations_fail_named_checks(self) -> None:
        original = SOURCE.read_text(encoding="utf-8")
        for name, old, new, expected_check in MUTATIONS:
            with self.subTest(mutation=name):
                self.assertEqual(
                    original.count(old), 1, f"{name}: mutation anchor is not unique"
                )
                with tempfile.TemporaryDirectory(prefix="gpu-core-mutation-") as tmp:
                    work = Path(tmp)
                    mutated = work / "sm8150_gpu_core.c"
                    mutated.write_text(original.replace(old, new, 1), encoding="utf-8")
                    binary = work / "test_gpu_core_mutated"
                    compile_cp = self._compile(mutated, binary)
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

    def test_module_contract_and_subsystem_wiring(self) -> None:
        contract = _load_contract()
        self.assertEqual(contract.validate_modules(ROOT), [])
        profiles = tomllib.loads(MODULES.read_text(encoding="utf-8"))["profiles"]
        self.assertIn("soc/sm8150/gpu-core", profiles["debug"])
        self.assertNotIn("soc/sm8150/gpu-core", profiles["daily"])
        self.assertNotIn("soc/sm8150/gpu-core", profiles["recovery"])
        enabled = [info.path for info in contract.enabled_module_specs(ROOT)]
        self.assertIn("soc/sm8150/gpu-core", enabled)
        self.assertNotIn(
            "soc/sm8150/gpu-core",
            [info.path for info in contract.enabled_module_specs(ROOT, profile="daily")],
        )

        data = json.loads(MODULE_JSON.read_text(encoding="utf-8"))
        self.assertEqual(data["schema_version"], 1)
        self.assertEqual(data["name"], "sm8150_gpu_core")
        self.assertEqual(data["subsystem"], "gpu")
        self.assertEqual(data["depends"], [])
        self.assertEqual(data["sources"], ["src/sm8150_gpu_core.c", "src/arm_smmu4k/ArmSmmu4KPaged.c", "src/sm8150_gpu_iova.c", "src/sm8150_smmu_backend.c"])
        self.assertEqual(
            data["exports"],
            ["include/sm8150_gpu_abi.h", "include/sm8150_gpu_core.h"],
        )
        self.assertEqual(data["link_check"]["symbol"], "sm8150_gpu_core_init")
        self.assertEqual(
            data["link_check"]["marker"], "raphael-sm8150-gpu-core-module"
        )
        self.assertEqual(
            data["tests"],
            [
                {
                    "name": "gpu_core_host",
                    "sources": ["tests/test_gpu_core.c", "src/sm8150_gpu_core.c"],
                }
            ],
        )
        source_text = SOURCE.read_text(encoding="utf-8")
        self.assertIn("sm8150_gpu_core_init", source_text)
        self.assertIn("raphael-sm8150-gpu-core-module", source_text)

        manifest = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema_version"], 1)
        self.assertEqual(manifest["name"], "gpu")
        self.assertEqual(manifest["status"], "porting")
        self.assertIn("platform", manifest["depends"])
        self.assertEqual(manifest["modules"], ["soc/sm8150/gpu-core"])
        self.assertIn(
            "drivers/soc/sm8150/gpu-core/tests/test_gpu_core.c",
            manifest["host_tests"],
        )
        self.assertIn("tests/test_gpu_core_module.py", manifest["host_tests"])
        for rel in manifest["host_tests"]:
            self.assertTrue((ROOT / rel).is_file(), f"missing host_test {rel}")
        self.assertEqual(manifest["device_smoke"], [])
        self.assertEqual(manifest["boot_args"], [])
        self.assertEqual(manifest["evidence"], [])
        self.assertTrue(manifest["next_action"].strip())
        limits_text = "\n".join(manifest["limits"])
        for needle in ("MMIO", "debug", "preemption"):
            self.assertIn(needle, limits_text)

    def test_sources_are_portable_and_documented(self) -> None:
        self.assertTrue(README.is_file(), "missing module README.md")
        readme = README.read_text(encoding="utf-8")
        for needle in (
            "T-M3-PRE-03",
            "ADR-0004",
            "sm8150_gpu_core_init",
            "ABI",
            "mutation",
            "raphael-sm8150-gpu-core-module",
        ):
            self.assertIn(needle, readme)

        texts = {
            "header": HEADER.read_text(encoding="utf-8"),
            "abi_header": ABI_HEADER.read_text(encoding="utf-8"),
            "source": SOURCE.read_text(encoding="utf-8"),
            "test": TEST_SRC.read_text(encoding="utf-8"),
            "readme": readme,
        }
        for name, text in texts.items():
            self.assertIn(
                "SPDX-License-Identifier: BSD-2-Clause-Patent", text, name
            )

        allowed_includes = {
            "header": {"<stdbool.h>", "<stddef.h>", "<stdint.h>", '"sm8150_gpu_abi.h"'},
            "abi_header": {"<stdint.h>"},
            "source": {'"sm8150_gpu_core.h"'},
            "test": {"<stdio.h>", '"sm8150_gpu_core.h"'},
        }
        for name, allowed in allowed_includes.items():
            for line in texts[name].splitlines():
                stripped = line.strip()
                if stripped.startswith("#include"):
                    include_name = stripped.split(None, 1)[1]
                    self.assertIn(
                        include_name, allowed, f"{name}: unexpected include {include_name!r}"
                    )

        source_text = texts["source"]
        for forbidden in (
            "malloc(",
            "free(",
            "memcpy(",
            "memset(",
            "printf(",
            "pthread",
            "IOKit/",
            "#include <IOKit",
            "stdio.h",
            "stdlib.h",
            "string.h",
            "tests/gpu_pre",
        ):
            self.assertNotIn(forbidden, source_text, f"portable core must not use {forbidden}")


if __name__ == "__main__":
    unittest.main()
