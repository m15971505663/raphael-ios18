#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Process-isolated per-module host test runner for raphael-ios18.

Runs each tests/test_*.py module in its own Python subprocess with an isolated
TMPDIR, optionally in parallel across processes (via worker threads that each
supervise one child process). Never skips tests to gain speed: a pre-pass counts
the leaf tests loaded per module via ``unittest.TestLoader.loadTestsFromName``
(the same loading protocol each worker executes), and the run fails if any
module executes a different number of tests than collected.

Exit/status contract:
- 0 only when every module subprocess exits 0, reports wasSuccessful(), and
  runs exactly the pre-pass expected number of tests;
- non-zero on any failure, error, timeout, crash, or count mismatch;
- summary lines are emitted in deterministic (sorted module name) order.
"""
from __future__ import annotations

import concurrent.futures
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

# Bound worker fan-out by default: a host with many cores but 15 GiB RAM still
# runs boot/rootfs/pin fixtures inside workers; explicit --jobs overrides.
DEFAULT_JOBS_CAP = 8
# Per-module timeout guards against deadlocks or runaway sleeps. Slowest known
# single module takes tens of seconds, so 300s gives >5x margin while still
# bounding a wedged child.
DEFAULT_MODULE_TIMEOUT_S = 300.0
MAX_FAILURE_OUTPUT_LINES = 400

# Executed as: python3 -c _WORKER_CODE <module> <result_json_path>
_WORKER_CODE = r"""
import json
import sys
import unittest

module_name = sys.argv[1]
result_path = sys.argv[2]
loader = unittest.TestLoader()
suite = loader.loadTestsFromName(module_name)
runner = unittest.TextTestRunner(verbosity=2, stream=sys.stderr)
result = runner.run(suite)
with open(result_path, "w", encoding="utf-8") as fh:
    json.dump(
        {
            "testsRun": result.testsRun,
            "wasSuccessful": result.wasSuccessful(),
            "failures": len(result.failures),
            "errors": len(result.errors),
            "skipped": len(result.skipped),
        },
        fh,
        sort_keys=True,
    )
sys.exit(0 if result.wasSuccessful() else 1)
"""

# Per-module pre-pass count: python3 -c _COUNT_CODE <module>...
_COUNT_CODE = r"""
import json
import sys
import unittest

loader = unittest.TestLoader()
out = {}
for mod in sys.argv[1:]:
    stack = [loader.loadTestsFromName(mod)]
    n = 0
    while stack:
        item = stack.pop()
        if isinstance(item, unittest.TestSuite):
            stack.extend(list(item))
        else:
            n += 1
    out[mod] = n
print(json.dumps(out, sort_keys=True))
"""


def resolve_jobs(value: int | None = None) -> int:
    """Resolve worker count from CLI, RAPHAEL_CHECK_JOBS or host defaults."""
    if value is not None:
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise ValueError(f"--jobs must be an integer >= 1, got {value!r}")
        return value
    raw_env = os.environ.get("RAPHAEL_CHECK_JOBS", "").strip()
    if raw_env:
        try:
            parsed = int(raw_env, 10)
        except ValueError as exc:
            raise ValueError(
                f"RAPHAEL_CHECK_JOBS must be an integer >= 1, got {raw_env!r}"
            ) from exc
        if parsed < 1:
            raise ValueError(f"RAPHAEL_CHECK_JOBS must be >= 1, got {parsed}")
        return parsed
    return max(1, min(DEFAULT_JOBS_CAP, os.cpu_count() or 1))


def discover_module_stems(tests_dir: Path, pattern: str = "test_*.py") -> list[str]:
    return sorted(p.stem for p in tests_dir.glob(pattern) if p.is_file())


def _worker_env(root: Path, tests_dir: Path, tmp_dir: Path | None) -> dict[str, str]:
    env = dict(os.environ)
    py_parts = [str(tests_dir), str(root)]
    existing = env.get("PYTHONPATH", "").strip()
    if existing:
        py_parts.append(existing)
    env["PYTHONPATH"] = os.pathsep.join(py_parts)
    if tmp_dir is not None:
        env["TMPDIR"] = str(tmp_dir)
        env["TEMP"] = str(tmp_dir)
        env["TMP"] = str(tmp_dir)
    return env


def collect_expected_counts(root: Path, tests_dir: Path, modules: list[str]) -> dict[str, int]:
    """Per-module leaf test counts in one clean subprocess via loadTestsFromName."""
    cp = subprocess.run(
        [sys.executable, "-c", _COUNT_CODE, *modules],
        cwd=str(root),
        env=_worker_env(root, tests_dir, None),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if cp.returncode != 0:
        raise RuntimeError(
            f"test count pre-pass failed (exit {cp.returncode}): {cp.stderr.strip()}"
        )
    data = json.loads(cp.stdout.strip())
    if not isinstance(data, dict) or set(data.keys()) != set(modules):
        raise RuntimeError("test count pre-pass returned incomplete module map")
    return {str(k): int(v) for k, v in data.items()}


def _tail_lines(text: str, limit: int = MAX_FAILURE_OUTPUT_LINES) -> str:
    lines = text.splitlines()
    if len(lines) <= limit:
        return text.rstrip()
    dropped = len(lines) - limit
    return f"... ({dropped} earlier lines omitted) ...\n" + "\n".join(lines[-limit:])


def run_one_module(
    module: str,
    root: Path,
    tests_dir: Path,
    base_tmp: Path,
    timeout_s: float = DEFAULT_MODULE_TIMEOUT_S,
) -> dict:
    work = base_tmp / module
    tmp_dir = work / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    result_json = work / "result.json"
    env = _worker_env(root, tests_dir, tmp_dir)
    cmd = [sys.executable, "-c", _WORKER_CODE, module, str(result_json)]
    start = time.monotonic()
    proc = subprocess.Popen(
        cmd,
        cwd=str(root),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    timed_out = False
    try:
        stdout, stderr = proc.communicate(timeout=timeout_s)
        rc = proc.returncode
    except subprocess.TimeoutExpired:
        timed_out = True
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            proc.kill()
        stdout, stderr = proc.communicate()
        rc = proc.returncode if proc.returncode is not None else -9

    duration = time.monotonic() - start
    parsed = None
    if result_json.is_file():
        try:
            loaded = json.loads(result_json.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and "testsRun" in loaded:
                parsed = loaded
        except (OSError, ValueError):
            parsed = None

    tests_run = int(parsed["testsRun"]) if parsed is not None else -1
    was_successful = bool(parsed and parsed.get("wasSuccessful")) and rc == 0
    ok = (not timed_out) and was_successful and tests_run >= 0
    skipped = int(parsed["skipped"]) if parsed is not None else 0
    return {
        "module": module,
        "returncode": rc,
        "testsRun": tests_run,
        "ok": ok,
        "result_json_valid": parsed is not None,
        "timed_out": timed_out,
        "skipped": skipped,
        "stdout": stdout or "",
        "stderr": stderr or "",
        "duration_s": round(duration, 3),
    }


def run_parallel_tests(
    root: Path | str,
    jobs: int | None = None,
    module_timeout_s: float = DEFAULT_MODULE_TIMEOUT_S,
    tests_subdir: str = "tests",
    pattern: str = "test_*.py",
    log=print,
) -> int:
    """Run all test modules in isolated processes; return 0 only if all pass."""
    root_path = Path(root).resolve()
    tests_dir = root_path / tests_subdir
    if not tests_dir.is_dir():
        log(f"check tests: FAIL: tests directory not found: {tests_dir}")
        return 2
    try:
        worker_count = resolve_jobs(jobs)
    except ValueError as exc:
        log(f"check tests: FAIL: {exc}")
        return 2

    modules = discover_module_stems(tests_dir, pattern)
    if not modules:
        log(f"check tests: FAIL: no test modules matching {pattern} in {tests_dir}")
        return 2

    try:
        expected_counts = collect_expected_counts(root_path, tests_dir, modules)
    except Exception as exc:  # noqa: BLE001 - pre-pass failure must fail closed
        log(f"check tests: FAIL: test count pre-pass error: {exc}")
        return 1

    total_start = time.monotonic()
    # Schedule heavier modules first to minimize tail idle time; results are
    # still reported in sorted module order below.
    scheduled = sorted(modules, key=lambda m: (-expected_counts.get(m, 0), m))
    results: dict[str, dict] = {}
    base_tmp = Path(tempfile.mkdtemp(prefix="raphael-check-tests-"))
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=worker_count) as pool:
            future_map = {
                pool.submit(
                    run_one_module,
                    mod,
                    root_path,
                    tests_dir,
                    base_tmp,
                    module_timeout_s,
                ): mod
                for mod in scheduled
            }
            for fut in concurrent.futures.as_completed(future_map):
                mod = future_map[fut]
                try:
                    results[mod] = fut.result()
                except Exception as exc:  # noqa: BLE001 - worker crash is a failure
                    results[mod] = {
                        "module": mod,
                        "returncode": -1,
                        "testsRun": -1,
                        "ok": False,
                        "result_json_valid": False,
                        "timed_out": False,
                        "skipped": 0,
                        "stdout": "",
                        "stderr": f"runner worker exception: {exc}",
                        "duration_s": 0.0,
                    }
    finally:
        shutil.rmtree(base_tmp, ignore_errors=True)

    all_ok = True
    total_expected = sum(expected_counts.get(m, 0) for m in modules)
    total_ran = 0
    failures: list[str] = []

    for mod in sorted(modules):
        res = results[mod]
        exp = expected_counts.get(mod, 0)
        ran = res["testsRun"]
        if ran >= 0:
            total_ran += ran
        ok = res["ok"] and res["result_json_valid"] and ran == exp
        stderr = res["stderr"]
        if ran != exp:
            stderr = (stderr or "") + (
                f"\nTEST COUNT MISMATCH in {mod}: pre-pass collected {exp} "
                f"test(s), subprocess ran {ran}. Refusing silent test drop."
            )
        if not ok:
            all_ok = False
            failures.append(mod)
            log(
                f"FAIL {mod}: ran={ran} expected={exp} "
                f"rc={res['returncode']} ({res['duration_s']:.2f}s)"
            )
            if res["timed_out"]:
                log(f"  timed out after {module_timeout_s}s (killed process group)")
            log(_tail_lines((res["stdout"] + "\n" + stderr).strip()))
        else:
            extra = f", skipped={res['skipped']}" if res["skipped"] else ""
            log(f"PASS {mod}: {ran} tests{extra} ({res['duration_s']:.2f}s)")

    if total_ran != total_expected:
        all_ok = False
        log(
            f"check tests: FAIL total count mismatch: ran {total_ran} vs expected "
            f"{total_expected}"
        )

    elapsed = time.monotonic() - total_start
    if all_ok:
        log(
            f"check tests: OK ({total_ran} tests across {len(modules)} modules, "
            f"jobs={worker_count}, {elapsed:.3f}s)"
        )
        return 0
    log(
        f"check tests: FAIL ({len(failures)} failed module(s): {', '.join(failures)}; "
        f"jobs={worker_count}, {elapsed:.3f}s)"
    )
    return 1
