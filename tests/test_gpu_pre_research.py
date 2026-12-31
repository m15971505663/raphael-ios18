"""Host tests for the T-M3-PRE-01 single-ring GPU schedule contract model.

Compiles tests/gpu_pre/src/single_ring_gpu_core.cpp with the C++ contract test
using the host C++17 compiler and checks that:
  - config version/size handshake, capacity limits, handle generations and
    cleanup references are enforced without corrupting state;
  - queue order, event waits/signals, queue predecessor reached dependency
    gate, job-boundary render-server priority, least-served-program fairness,
    queue round-robin (served_seq over arrival) and determinism work;
  - tick() uses the injectable progress probe and reports ring_failed once at
    the threshold per stall, while recover() replays unblamed open jobs and
    skips culprits (including closed-program jobs) with fault/signal records;
  - six source mutations (desktop priority, event wait, queue predecessor
    reached, queue round-robin, hang threshold, closed-program recovery skip)
    compile cleanly and make the C++ test fail with the specific named check,
    proving the tests catch those defects.
"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODEL_DIR = ROOT / "tests" / "gpu_pre"
HEADER = MODEL_DIR / "include" / "single_ring_gpu_core.h"
SOURCE = MODEL_DIR / "src" / "single_ring_gpu_core.cpp"
TEST_SRC = MODEL_DIR / "tests" / "test_single_ring_core.cpp"
README = MODEL_DIR / "README.md"
FLAGS = ["-std=c++17", "-Wall", "-Wextra", "-Werror", "-O2"]

MUTATIONS = {
    "desktop_priority_removed": (
        "        if (a.program->render_server != b.program->render_server)\n"
        "            return a.program->render_server;\n",
        "        if (false && a.program->render_server != b.program->render_server)\n"
        "            return a.program->render_server;\n",
        "desktop_job_boundary_priority",
    ),
    "event_wait_removed": (
        "            if (wait.event->value < wait.value) return false;\n",
        "            if (false && wait.event->value < wait.value) return false;\n",
        "wait_blocks_until_event_reached",
    ),
    "queue_predecessor_reached_removed": (
        "        if (job.queue->reached < job.value - 1) return false;\n",
        "        if (false && job.queue->reached < job.value - 1) return false;\n",
        "queue_reached_blocks_later_same_queue_job",
    ),
    "queue_round_robin_removed": (
        "        if (a.queue->served_seq != b.queue->served_seq)\n"
        "            return a.queue->served_seq < b.queue->served_seq;\n",
        "        if (false && a.queue->served_seq != b.queue->served_seq)\n"
        "            return a.queue->served_seq < b.queue->served_seq;\n",
        "queue_round_robin_at_boundary",
    ),
    "hang_threshold_removed": (
        "    if (!impl_->failure_notified && impl_->no_progress_ticks >= impl_->config.hang_ticks) {\n",
        "    if (false && !impl_->failure_notified && impl_->no_progress_ticks >= impl_->config.hang_ticks) {\n",
        "tick_reports_hang_once_at_threshold",
    ),
    "closed_program_skip_removed": (
        "        const bool skip = blame || job->stood || job->program->closed;\n",
        "        const bool skip = blame || job->stood;\n",
        "recover_skips_closed_program_job",
    ),
}


def find_cxx() -> str:
    for name in ("c++", "clang++", "g++"):
        found = shutil.which(name)
        if found:
            return found
    raise AssertionError("no host C++ compiler found (tried c++, clang++, g++)")


def compile_binary(cxx: str, source: Path, output: Path, include_dir: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [cxx, *FLAGS, f"-I{include_dir}", str(source), str(TEST_SRC), "-o", str(output)],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )


class GpuPreResearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="gpu-pre-research-")
        cls.tmp_path = Path(cls.tmp.name)
        cls.cxx = find_cxx()
        cls.normal_bin = cls.tmp_path / "normal_core_test"
        cp = compile_binary(cls.cxx, SOURCE, cls.normal_bin, MODEL_DIR / "include")
        if cp.returncode != 0:
            raise AssertionError(f"normal compile failed:\n{cp.stderr}\n{cp.stdout}")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def test_contract_model_passes(self) -> None:
        cp = subprocess.run(
            [str(self.normal_bin)],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(cp.returncode, 0, f"stdout={cp.stdout}\nstderr={cp.stderr}")
        self.assertIn("gpu_pre_core: ok (", cp.stdout)

    def test_mutations_fail_named_checks(self) -> None:
        original = SOURCE.read_text(encoding="utf-8")
        for name, (old, new, expected_check) in MUTATIONS.items():
            with self.subTest(mutation=name):
                self.assertEqual(original.count(old), 1, f"{name}: mutation anchor is not unique")
                mutated = self.tmp_path / f"{name}.cpp"
                mutated.write_text(original.replace(old, new), encoding="utf-8")
                binary = self.tmp_path / f"{name}_test"
                cp = compile_binary(self.cxx, mutated, binary, MODEL_DIR / "include")
                self.assertEqual(cp.returncode, 0, f"{name}: mutated model failed to compile:\n{cp.stderr}")
                run = subprocess.run(
                    [str(binary)],
                    cwd=str(ROOT),
                    capture_output=True,
                    text=True,
                    timeout=60,
                    check=False,
                )
                output = run.stdout + run.stderr
                self.assertNotEqual(run.returncode, 0, f"{name}: mutation survived:\n{output}")
                self.assertIn(f"FAIL {expected_check}", output, f"{name}: wrong check failed:\n{output}")

    def test_model_is_self_contained_and_documented(self) -> None:
        header = HEADER.read_text(encoding="utf-8")
        source = SOURCE.read_text(encoding="utf-8")
        test_source = TEST_SRC.read_text(encoding="utf-8")
        self.assertTrue(README.is_file(), "missing tests/gpu_pre/README.md")
        readme = README.read_text(encoding="utf-8")
        for path_name, text in (("header", header), ("source", source), ("test", test_source)):
            self.assertIn("SPDX-License-Identifier: BSD-2-Clause-Patent", text, path_name)
        allowed_headers = {
            "<cstddef>", "<cstdint>", "<functional>", "<memory>", "<limits>",
            "<utility>", "<vector>", "<cstdio>", '"single_ring_gpu_core.h"',
        }
        for text in (header, source, test_source):
            for line in text.splitlines():
                stripped = line.strip()
                if stripped.startswith("#include"):
                    header_name = stripped.split(None, 1)[1]
                    self.assertIn(header_name, allowed_headers, f"unexpected include {header_name!r}")
        for forbidden in ("std::chrono", "popen(", "system(", "socket(", "getenv("):
            self.assertNotIn(forbidden, source, f"model must not use {forbidden}")
        self.assertIn("T-M3-PRE-01", readme)
        self.assertIn("mutation", readme.lower())
        self.assertIn("desktop_job_boundary_priority", readme)
        self.assertIn("tick_reports_hang_once_at_threshold", readme)


if __name__ == "__main__":
    unittest.main()
