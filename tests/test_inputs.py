"""Host tests for tools/inputs lock verification."""
from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.util
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOADER = importlib.machinery.SourceFileLoader("raphael_inputs", str(ROOT / "tools" / "inputs"))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC is not None
inputs = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(inputs)


class InputsVerifyTest(unittest.TestCase):
    def _fixture(self, tmp: str) -> tuple[Path, Path, str]:
        root = Path(tmp)
        firmware = root / "inputs" / "fw.bin"
        firmware.parent.mkdir(parents=True)
        firmware.write_bytes(b"firmware-payload")
        digest = hashlib.sha256(b"firmware-payload").hexdigest()
        lock = root / "firmware.lock.toml"
        lock.write_text(
            'schema_version = 1\n\n'
            '[[file]]\n'
            'group = "test"\n'
            'path = "inputs/fw.bin"\n'
            f'size = {len(b"firmware-payload")}\n'
            f'sha256 = "{digest}"\n',
            encoding="utf-8",
        )
        return root, lock, digest

    def test_matching_lock_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, lock, _ = self._fixture(tmp)
            checked, errors = inputs.verify_lock(root, lock)
            self.assertEqual(checked, 1)
            self.assertEqual(errors, [])

    def test_missing_file_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, lock, _ = self._fixture(tmp)
            (root / "inputs" / "fw.bin").unlink()
            _, errors = inputs.verify_lock(root, lock)
            self.assertTrue(any("missing file" in e for e in errors))

    def test_hash_and_size_mismatch_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, lock, _ = self._fixture(tmp)
            (root / "inputs" / "fw.bin").write_bytes(b"tampered")
            _, errors = inputs.verify_lock(root, lock)
            joined = "\n".join(errors)
            self.assertIn("size mismatch", joined)
            self.assertIn("sha256 mismatch", joined)

    def test_empty_lock_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lock = root / "firmware.lock.toml"
            lock.write_text("schema_version = 1\n", encoding="utf-8")
            _, errors = inputs.verify_lock(root, lock)
            self.assertTrue(any("no [[file]]" in e for e in errors))


if __name__ == "__main__":
    unittest.main()
