"""Host tests for tools/inputs lock verification."""
from __future__ import annotations

import hashlib
import importlib.machinery
import json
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



    def test_hash_files_false_skips_hash_but_keeps_size_and_presence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root, lock, _ = self._fixture(tmp)
            digest_good = hashlib.sha256(b"firmware-payload").hexdigest()
            # Size matches but hash is deliberately wrong.
            text = lock.read_text(encoding="utf-8").replace(digest_good, "0" * 64)
            lock.write_text(text, encoding="utf-8")
            checked, errors_full = inputs.verify_lock(root, lock, hash_files=True)
            self.assertEqual(checked, 1)
            self.assertTrue(any("sha256 mismatch" in e for e in errors_full))
            _, errors_quick = inputs.verify_lock(root, lock, hash_files=False)
            self.assertEqual(errors_quick, [])
            # Missing file still fails in quick mode.
            (root / "inputs" / "fw.bin").unlink()
            _, errors_missing = inputs.verify_lock(root, lock, hash_files=False)
            self.assertTrue(any("missing file" in e for e in errors_missing))

    def test_worktree_shared_root_resolves_relative_paths_without_escape(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            main = ws / "main-repo"
            wt = ws / "worktrees" / "wt1"
            (wt / "artifacts").mkdir(parents=True)
            (main).mkdir(parents=True)
            # Backup files live in workspace parent of main checkout.
            backup = ws / "backup-store" / "MANIFEST.txt"
            backup.parent.mkdir(parents=True)
            payload = b"manifest-data"
            backup.write_bytes(payload)
            digest = hashlib.sha256(payload).hexdigest()
            lock = main / "lock.toml"
            lock.write_text(
                '[[file]]\npath = "../backup-store/MANIFEST.txt"\n'
                f'sha256 = "{digest}"\n',
                encoding="utf-8",
            )
            (wt / "artifacts" / "raphael-worktree.json").write_text(
                json.dumps({"schema_version": 1, "shared_root": str(main)}) + "\n",
                encoding="utf-8",
            )
            # Worktree itself has no ../backup-store, fallback via shared_root works.
            checked, errors = inputs.verify_lock(wt, lock)
            self.assertEqual(checked, 1)
            self.assertEqual(errors, [])

            # Nonexistent path in both locations still reports missing cleanly.
            bad_rel = "../no-such-dir/MISSING.bin"
            self.assertEqual(
                inputs.verify_file(wt, bad_rel, None, hashlib.sha256(b"outside").hexdigest()),
                [f"missing file: {bad_rel}"],
            )
            # Local file in worktree takes precedence over main's copy.
            local_backup = wt.parent / "backup-store" / "MANIFEST.txt"
            self.assertFalse(local_backup.exists())
            # Override inside worktree root's own tree (inputs path):
            local_inputs = wt / "inputs" / "fw.bin"
            local_inputs.parent.mkdir(parents=True)
            local_inputs.write_bytes(b"local-override")
            rel_in = "inputs/fw.bin"
            self.assertEqual(inputs.resolve_lock_path(wt, rel_in), local_inputs)

    def test_symlinked_lock_file_is_readable_and_never_modified(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "wt"
            main = Path(tmp) / "main"
            root.mkdir()
            main.mkdir()
            _, main_lock, _ = self._fixture(str(main))
            # Real bootstrap layout: lock symlinked, inputs child symlinked.
            (root / "inputs").mkdir()
            (root / "inputs" / "fw.bin").symlink_to(main / "inputs" / "fw.bin")
            lock_link = root / "lock.toml"
            lock_link.symlink_to(main_lock)
            before = main_lock.read_bytes()
            checked, errors = inputs.verify_lock(root, lock_link)
            self.assertEqual((checked, errors), (1, []))
            self.assertEqual(main_lock.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
