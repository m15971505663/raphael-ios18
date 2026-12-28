"""Host tests for the hello external module declaration and source.

These tests catch missing/invalid module.json fields, missing declared sources
or exports, missing link-check marker/symbol, and source that cannot compile
into a standalone relocatable object on the host.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MODULE_DIR = ROOT / "drivers" / "common" / "hello"


class HelloModuleTest(unittest.TestCase):
    def setUp(self) -> None:
        self.module = json.loads((MODULE_DIR / "module.json").read_text(encoding="utf-8"))

    def test_module_json_schema(self) -> None:
        self.assertEqual(self.module["schema_version"], 1)
        self.assertEqual(self.module["name"], "hello")
        self.assertEqual(self.module["subsystem"], "core-kernel")
        self.assertIsInstance(self.module["description"], str)
        self.assertTrue(self.module["description"].strip())
        self.assertIsInstance(self.module["sources"], list)
        self.assertTrue(self.module["sources"])
        self.assertIsInstance(self.module["include_dirs"], list)
        self.assertIsInstance(self.module["depends"], list)
        self.assertIsInstance(self.module["exports"], list)
        self.assertIsInstance(self.module["tests"], list)

    def test_sources_exist_inside_module_and_stay_local(self) -> None:
        for rel in self.module["sources"]:
            self.assertIsInstance(rel, str)
            path = Path(rel)
            self.assertFalse(path.is_absolute())
            self.assertNotIn("..", path.parts)
            self.assertTrue((MODULE_DIR / path).is_file(), msg=f"missing source {rel}")

    def test_link_check_marker_and_symbol_present_in_source(self) -> None:
        check = self.module["link_check"]
        self.assertIsInstance(check, dict)
        marker = check["marker"]
        symbol = check["symbol"]
        self.assertTrue(marker and symbol)
        text = (MODULE_DIR / self.module["sources"][0]).read_text(encoding="utf-8")
        self.assertIn(marker, text)
        self.assertIn(symbol, text)
        self.assertNotIn("#include", text)

    def test_source_compiles_to_standalone_object(self) -> None:
        clang = shutil.which("clang")
        if clang is None:
            self.skipTest("clang not available")
        with tempfile.TemporaryDirectory() as tmp:
            obj = Path(tmp) / "hello.o"
            cp = subprocess.run(
                [
                    clang,
                    "-c",
                    "-O2",
                    "-fno-stack-protector",
                    "-o",
                    str(obj),
                    str(MODULE_DIR / self.module["sources"][0]),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(cp.returncode, 0, msg=cp.stderr)
            self.assertGreater(obj.stat().st_size, 0)
            nm = shutil.which("nm")
            if nm is not None:
                out = subprocess.run(
                    [nm, str(obj)], capture_output=True, text=True, check=True
                ).stdout
                self.assertIn(self.module["link_check"]["symbol"], out)
            self.assertIn(
                self.module["link_check"]["marker"].encode(),
                obj.read_bytes(),
            )


if __name__ == "__main__":
    unittest.main()
