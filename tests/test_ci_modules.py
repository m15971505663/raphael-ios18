"""Host tests for kernel/ci_modules.py module object compilation.

These tests catch hard-coded module lists, missing kernel compile flags,
dependency include paths not passed to compilation, compile failures returning
success, silent symbol omissions and contract validation bypasses. They use a
mock compiler script so no macOS/XNU toolchain or network is needed.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
CI_MODULES = ROOT / "kernel" / "ci_modules.py"

LOADER = importlib.machinery.SourceFileLoader("raphael_ci_modules_test", str(CI_MODULES))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC is not None
ci_modules = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(ci_modules)

MOCK_COMPILER = """#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
if "-arch" not in args or "arm64e" not in args or "-mkernel" not in args:
    sys.stderr.write("mock compiler: missing kernel flags\\n")
    sys.exit(2)
if "-o" not in args:
    sys.stderr.write("mock compiler: missing -o\\n")
    sys.exit(3)
out = Path(args[args.index("-o") + 1])
src = Path(args[-1])
log = os.environ.get("MOCK_CC_LOG")
if log:
    with open(log, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(args) + "\\n")
data = src.read_bytes()
if b"MOCK_FAIL" in data:
    sys.stderr.write("mock compile failure\\n")
    sys.exit(1)
out.parent.mkdir(parents=True, exist_ok=True)
if os.environ.get("MOCK_DROP_SYMBOL") == "1":
    out.write_bytes(b"MOCKOBJ no symbol")
else:
    out.write_bytes(b"MOCKOBJ " + data)
"""


class CiModulesTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self._write("kernel/subsystems/core-kernel/manifest.toml", "schema_version = 1\n")
        self._write(
            "boards/raphael/modules.toml",
            "schema_version = 1\n\n[profiles]\n"
            'daily = ["protocol/extra", "common/hello"]\n'
            'debug = ["protocol/extra", "common/hello"]\n'
            'recovery = ["protocol/extra", "common/hello"]\n',
        )
        self._write_module(
            "common/hello",
            name="hello",
            sources=["hello.c"],
            include_dirs=["include"],
            exports=["include/hello.h"],
            depends=[],
        )
        self._write(
            "drivers/common/hello/hello.c",
            'const char hello_marker[] = "raphael-hello-module";\n'
            "int raphael_hello_probe(void) { return 0; }\n",
        )
        self._write("drivers/common/hello/include/hello.h", "int raphael_hello_probe(void);\n")
        self._write_module(
            "protocol/extra",
            name="extra",
            sources=["src/extra.c"],
            depends=["common/hello"],
        )
        self._write(
            "drivers/protocol/extra/src/extra.c",
            '#include "hello.h"\n'
            'const char extra_marker[] = "raphael-extra-module";\n'
            "int raphael_extra_probe(void) { return 0; }\n",
        )
        self.mock_cc = self.root / "mock_cc.py"
        self.mock_cc.write_text(MOCK_COMPILER, encoding="utf-8")
        self.mock_cc.chmod(0o755)

    def _write(self, rel: str, text: str) -> Path:
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def _write_module(
        self,
        path: str,
        *,
        name: str,
        sources: list[str],
        depends: list[str],
        include_dirs: list[str] | None = None,
        exports: list[str] | None = None,
    ) -> None:
        data = {
            "schema_version": 1,
            "name": name,
            "subsystem": "core-kernel",
            "description": f"fixture {name}",
            "sources": sources,
            "include_dirs": include_dirs or [],
            "depends": depends,
            "exports": exports or [],
            "tests": [],
            "link_check": {
                "symbol": f"raphael_{name}_probe",
                "marker": f"raphael-{name}-module",
            },
        }
        self._write(f"drivers/{path}/module.json", json.dumps(data, indent=2) + "\n")

    def test_build_objects_generic_and_dependency_include_flags(self) -> None:
        log = self.root / "mock_cc.log"
        with mock.patch.dict(os.environ, {"MOCK_CC_LOG": str(log)}):
            objects = ci_modules.build_objects(
                self.root,
                Path("kernel-ci/objects"),
                object_list=Path("kernel-ci/external_objects.txt"),
                cc_command=[str(self.mock_cc)],
            )
        self.assertEqual(
            [p.relative_to(self.root).as_posix() for p in objects],
            [
                "kernel-ci/objects/common__hello/hello.o",
                "kernel-ci/objects/protocol__extra/src/extra.o",
            ],
        )
        for obj in objects:
            self.assertTrue(obj.is_file())
            self.assertGreater(obj.stat().st_size, 0)
        object_list = (self.root / "kernel-ci" / "external_objects.txt").read_text(
            encoding="utf-8"
        )
        self.assertEqual(
            object_list.splitlines(), [str(p.resolve()) for p in objects]
        )
        commands = [
            json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()
        ]
        self.assertEqual(len(commands), 2)
        extra_cmd = commands[1]
        self.assertIn("-arch", extra_cmd)
        self.assertIn("arm64e", extra_cmd)
        self.assertIn("-mkernel", extra_cmd)
        for flag in (
            "-mcpu=cortex-a76",
            "-D__ARM_ARCH_8_2__=1",
            "-fno-ptrauth-calls",
            "-fno-ptrauth-returns",
            "-fno-ptrauth-intrinsics",
        ):
            self.assertIn(flag, extra_cmd)
        self.assertNotIn("-fptrauth-calls", extra_cmd)
        self.assertTrue(
            any(
                arg.startswith("-I") and arg.endswith("drivers/common/hello/include")
                for arg in extra_cmd
            ),
            extra_cmd,
        )

    def test_compile_failure_and_cli_nonzero(self) -> None:
        self._write(
            "drivers/protocol/extra/src/extra.c",
            '/* MOCK_FAIL */\nconst char m[] = "raphael-extra-module";\n'
            "int raphael_extra_probe(void) { return 0; }\n",
        )
        with self.assertRaises(ci_modules.CiBuildError) as ctx:
            ci_modules.build_objects(
                self.root,
                Path("kernel-ci/objects"),
                cc_command=[str(self.mock_cc)],
            )
        self.assertIn("compile failed for module protocol/extra", str(ctx.exception))
        cp = subprocess.run(
            [
                sys.executable,
                str(CI_MODULES),
                "build-objects",
                "--root",
                str(self.root),
                "--output-dir",
                "kernel-ci/objects",
                "--cc",
                str(self.mock_cc),
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(cp.returncode, 1)
        self.assertIn("ci modules: FAIL: compile failed for module protocol/extra", cp.stderr)

    def test_validation_and_symbol_checks_fail(self) -> None:
        module_json = self.root / "drivers" / "protocol" / "extra" / "module.json"
        data = json.loads(module_json.read_text(encoding="utf-8"))
        data["sources"] = ["src/missing.c"]
        module_json.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaises(ci_modules.CiBuildError) as ctx:
            ci_modules.build_objects(
                self.root,
                Path("kernel-ci/objects"),
                cc_command=[str(self.mock_cc)],
            )
        self.assertIn("module validation failed", str(ctx.exception))
        self.assertIn("missing file 'src/missing.c'", str(ctx.exception))

        data["sources"] = ["src/extra.c"]
        module_json.write_text(json.dumps(data), encoding="utf-8")
        with mock.patch.dict(os.environ, {"MOCK_DROP_SYMBOL": "1"}):
            with self.assertRaises(ci_modules.CiBuildError) as ctx:
                ci_modules.build_objects(
                    self.root,
                    Path("kernel-ci/objects"),
                    cc_command=[str(self.mock_cc)],
                )
        self.assertIn("link_check symbol 'raphael_hello_probe' not found", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
