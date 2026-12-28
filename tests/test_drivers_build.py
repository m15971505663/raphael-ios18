"""Host tests for `tools/build drivers` and module host-test execution.

These tests catch module contract validation gaps in the build path, missing
sources, path traversal, compiler warnings not treated as errors, failing host
tests returning zero/success, and C++ test build failures.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILD = ROOT / "tools" / "build"


def _run(cmd: list[str], cwd: Path | None = None) -> tuple[int, str, str]:
    cp = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    return cp.returncode, cp.stdout, cp.stderr


class DriversBuildTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.output = self.root / "out-drivers"
        self._write("kernel/subsystems/core-kernel/manifest.toml", "schema_version = 1\n")
        self._write(
            "boards/raphael/modules.toml",
            "schema_version = 1\n\n[profiles]\n"
            'daily = ["protocol/sample"]\ndebug = ["protocol/sample"]\nrecovery = ["protocol/sample"]\n',
        )

    def _write(self, rel: str, text: str) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def _module(
        self,
        path: str,
        *,
        name: str = "sample",
        sources: list[str] | None = None,
        include_dirs: list[str] | None = None,
        depends: list[str] | None = None,
        exports: list[str] | None = None,
        tests: list[dict] | None = None,
        files: dict[str, str] | None = None,
        subsystem: str = "core-kernel",
    ) -> Path:
        data = {
            "schema_version": 1,
            "name": name,
            "subsystem": subsystem,
            "description": f"fixture module {name}",
            "sources": sources if sources is not None else ["src/module.c"],
            "include_dirs": include_dirs if include_dirs is not None else [],
            "depends": depends if depends is not None else [],
            "exports": exports if exports is not None else [],
            "tests": tests if tests is not None else [],
            "link_check": {
                "symbol": f"raphael_{name}_probe",
                "marker": f"raphael-{name}-marker",
            },
        }
        module_dir = self.root / "drivers" / path
        module_dir.mkdir(parents=True, exist_ok=True)
        if files is not None:
            for rel, text in files.items():
                target = module_dir / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8")
        else:
            self._write(
                f"drivers/{path}/src/module.c",
                f'const char marker[] = "raphael-{name}-marker";\n'
                f"int raphael_{name}_probe(void) {{ return 0; }}\n",
            )
        (module_dir / "module.json").write_text(
            json.dumps(data, indent=2) + "\n", encoding="utf-8"
        )
        return module_dir

    def _sample_files(self, test_body: str) -> dict[str, str]:
        return {
            "include/sample.h": "int sample_add(int a, int b);\n",
            "src/sample.c": (
                '#include "sample.h"\n'
                'const char raphael_sample_marker[] = "raphael-sample-marker";\n'
                "int sample_add(int a, int b) { return a + b; }\n"
                "int raphael_sample_probe(void) { return 0; }\n"
            ),
            "tests/test_sample.c": test_body,
        }

    def _run_drivers(self, *extra: str) -> tuple[int, str, str]:
        return _run(
            [
                sys.executable,
                str(BUILD),
                "drivers",
                "--root",
                str(self.root),
                "--output",
                str(self.output),
                *extra,
            ]
        )

    def test_repository_drivers_build_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rc, out, err = _run(
                [
                    sys.executable,
                    str(BUILD),
                    "drivers",
                    "--root",
                    str(ROOT),
                    "--output",
                    str(Path(tmp) / "drivers"),
                ]
            )
        self.assertEqual(rc, 0, msg=f"stdout={out}\nstderr={err}")
        self.assertIn("PASS common/hello:hello_host", out)
        self.assertIn("drivers: OK", out)

    def test_passing_c_host_test_builds_and_runs(self) -> None:
        self._module(
            "protocol/sample",
            sources=["src/sample.c"],
            include_dirs=["include"],
            exports=["include/sample.h"],
            tests=[
                {
                    "name": "sample_host",
                    "sources": ["tests/test_sample.c", "src/sample.c"],
                }
            ],
            files=self._sample_files(
                '#include "sample.h"\n'
                "int main(void) { return sample_add(2, 3) == 5 ? 0 : 1; }\n"
            ),
        )
        rc, out, err = self._run_drivers()
        self.assertEqual(rc, 0, msg=f"stdout={out}\nstderr={err}")
        self.assertIn("PASS protocol/sample:sample_host", out)
        self.assertIn("1/1 test(s) passed", out)
        exe = self.output / "protocol__sample" / "sample_host" / "sample_host"
        self.assertTrue(exe.is_file(), msg=f"missing test binary {exe}")

    def test_failing_host_test_returns_nonzero(self) -> None:
        self._module(
            "protocol/sample",
            sources=["src/sample.c"],
            include_dirs=["include"],
            exports=["include/sample.h"],
            tests=[
                {
                    "name": "failing",
                    "sources": ["tests/test_sample.c", "src/sample.c"],
                }
            ],
            files=self._sample_files("int main(void) { return 7; }\n"),
        )
        rc, out, err = self._run_drivers()
        self.assertEqual(rc, 1)
        self.assertIn("FAIL protocol/sample:failing", err)
        self.assertIn("exited 7", err)
        self.assertIn("0/1 test(s) passed", err)

    def test_compiler_warning_fails_build(self) -> None:
        self._module(
            "protocol/sample",
            sources=["src/sample.c"],
            include_dirs=["include"],
            exports=["include/sample.h"],
            tests=[
                {
                    "name": "warning",
                    "sources": ["tests/test_sample.c", "src/sample.c"],
                }
            ],
            files=self._sample_files(
                "int main(void) { int unused_value = 1; return 0; }\n"
            ),
        )
        rc, out, err = self._run_drivers()
        self.assertEqual(rc, 1)
        self.assertIn("compile failed", err)
        self.assertIn("-Werror", err)

    def test_bad_module_json_missing_source_and_traversal_fail(self) -> None:
        self._module("protocol/sample", tests=[])
        module_json = self.root / "drivers" / "protocol" / "sample" / "module.json"
        data = json.loads(module_json.read_text(encoding="utf-8"))
        data["sources"] = ["missing.c"]
        module_json.write_text(json.dumps(data), encoding="utf-8")
        rc, out, err = self._run_drivers()
        self.assertEqual(rc, 1)
        self.assertIn("missing file 'missing.c'", err)
        self.assertFalse(self.output.exists())

        data["sources"] = ["../outside.c"]
        module_json.write_text(json.dumps(data), encoding="utf-8")
        rc, out, err = self._run_drivers()
        self.assertEqual(rc, 1)
        self.assertIn("path traversal not allowed", err)

        module_json.write_text("{", encoding="utf-8")
        rc, out, err = self._run_drivers()
        self.assertEqual(rc, 1)
        self.assertIn("invalid JSON", err)

    def test_host_test_links_dependency_module_sources(self) -> None:
        self._module(
            "protocol/dep",
            name="dep",
            include_dirs=["include"],
            exports=["include/dep.h"],
            files={
                "src/module.c": (
                    '#include "dep.h"\n'
                    'const char marker[] = "raphael-dep-marker";\n'
                    "int raphael_dep_probe(void) { return 0; }\n"
                    "int dep_value(void) { return 42; }\n"
                ),
                "include/dep.h": "int dep_value(void);\n",
            },
        )
        self._module(
            "soc/consumer",
            name="consumer",
            sources=["src/consumer.c"],
            include_dirs=["include"],
            exports=["include/consumer.h"],
            depends=["protocol/dep"],
            tests=[
                {
                    "name": "consumer_host",
                    "sources": ["tests/test_consumer.c", "src/consumer.c"],
                }
            ],
            files={
                "src/consumer.c": (
                    '#include "consumer.h"\n'
                    '#include "dep.h"\n'
                    'const char raphael_consumer_marker[] = "raphael-consumer-marker";\n'
                    "int raphael_consumer_probe(void) { return 0; }\n"
                    "int consumer_check(void) { return dep_value() == 42; }\n"
                ),
                "include/consumer.h": "int consumer_check(void);\n",
                "tests/test_consumer.c": (
                    '#include "consumer.h"\n'
                    "int main(void) { return consumer_check() ? 0 : 1; }\n"
                ),
            },
        )
        rc, out, err = self._run_drivers()
        self.assertEqual(rc, 0, msg=f"stdout={out}\nstderr={err}")
        self.assertIn("PASS soc/consumer:consumer_host", out)

    def test_cpp_host_test_resolves_dependency_exported_header(self) -> None:
        compiler = shutil.which("clang++") or shutil.which("g++")
        if compiler is None:
            self.skipTest("no C++ host compiler available")
        self._module(
            "common/dep",
            name="dep",
            include_dirs=["include"],
            exports=["include/dep.h"],
            files={
                "src/module.c": (
                    'const char raphael_dep_marker[] = "raphael-dep-marker";\n'
                    "int raphael_dep_probe(void) { return 0; }\n"
                ),
                "include/dep.h": "int dep_value(void);\n",
            },
        )
        self._module(
            "protocol/consumer",
            name="consumer",
            depends=["common/dep"],
            tests=[
                {
                    "name": "consumer_cpp",
                    "sources": ["tests/test_consumer.cpp", "src/module.c"],
                }
            ],
            files={
                "src/module.c": (
                    'const char raphael_consumer_marker[] = "raphael-consumer-marker";\n'
                    "int raphael_consumer_probe(void) { return 0; }\n"
                ),
                "tests/test_consumer.cpp": (
                    '#include "dep.h"\n'
                    "int dep_value(void) { return 42; }\n"
                    "int main() { return dep_value() == 42 ? 0 : 1; }\n"
                ),
            },
        )
        rc, out, err = self._run_drivers()
        self.assertEqual(rc, 0, msg=f"stdout={out}\nstderr={err}")
        self.assertIn("PASS protocol/consumer:consumer_cpp", out)


if __name__ == "__main__":
    unittest.main()
