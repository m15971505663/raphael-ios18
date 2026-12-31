# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host tests for tools/lib/worktree.py and tools/worktree CLI."""
from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_lib():
    path = ROOT / "tools" / "lib" / "worktree.py"
    loader = importlib.machinery.SourceFileLoader("raphael_wt_lib_ut", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


wt_lib = _load_lib()


def _git(cwd: Path, *args: str) -> str:
    cp = subprocess.run(
        [
            "git", "-C", str(cwd),
            "-c", "user.name=wt-test", "-c", "user.email=wt@example.invalid",
            "-c", "commit.gpgsign=false",
            *args,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return cp.stdout.strip()


class WorktreeProvisionTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="wt-test-")
        self.addCleanup(self.tmp.cleanup)
        self.ws = Path(self.tmp.name)
        self.main = self.ws / "raphael"
        self.main.mkdir()
        _git(self.main, "init", "-q")

        shutil.copy2(ROOT / ".gitignore", self.main / ".gitignore")
        (self.main / "tools").mkdir()
        shutil.copy2(ROOT / "tools" / "inputs", self.main / "tools" / "inputs")
        (self.main / "boards" / "raphael").mkdir(parents=True)
        (self.main / "boards" / "raphael" / "board.toml").write_text(
            'schema_version = 1\n', encoding="utf-8"
        )
        _git(self.main, "add", ".gitignore", "tools/inputs", "boards/raphael/board.toml")
        _git(self.main, "commit", "-q", "-m", "fixture: baseline")

        # Private inputs & lock in main checkout (gitignored).
        fw = self.main / "inputs" / "wifi" / "firmware.bin"
        fw.parent.mkdir(parents=True)
        fw_bytes = b"private-firmware-fixture"
        fw.write_bytes(fw_bytes)
        fw_sha = hashlib.sha256(fw_bytes).hexdigest()

        # Workspace-level backup outside main repo (referenced via ../ path).
        bkp_dir = self.ws / "backup-store"
        bkp_dir.mkdir()
        bkp = bkp_dir / "MANIFEST.txt"
        bkp_bytes = b"backup-manifest-bytes"
        bkp.write_bytes(bkp_bytes)
        bkp_sha = hashlib.sha256(bkp_bytes).hexdigest()

        lock = self.main / "boards" / "raphael" / "firmware.lock.toml"
        lock.write_text(
            'schema_version = 1\n'
            '[[file]]\n'
            'group = "wifi"\n'
            'path = "inputs/wifi/firmware.bin"\n'
            f'size = {len(fw_bytes)}\n'
            f'sha256 = "{fw_sha}"\n\n'
            '[backup]\n'
            'manifest = "../backup-store/MANIFEST.txt"\n'
            f'manifest_sha256 = "{bkp_sha}"\n',
            encoding="utf-8",
        )
        self.lock_sha_before = hashlib.sha256(lock.read_bytes()).hexdigest()
        self.device_lock = self.main / "boards" / "raphael" / "device.lock.toml"
        self.device_lock.write_text('usb_mac = "local"\n', encoding="utf-8")

        # Fake bare caches in main research/xnu (no real XNU fetch needed).
        (self.main / "research" / "xnu" / "xnu.git" / "objects").mkdir(parents=True)
        (self.main / "research" / "xnu" / "darwin-xnu-build.git" / "objects").mkdir(
            parents=True
        )
        (self.main / "research" / "inputs" / "releases").mkdir(parents=True)
        (self.main / "research" / "inputs" / "releases" / "pkg.tar.xz").write_bytes(b"x")

        self.wt_base = self.ws / "worktrees"

    def test_add_bootstraps_clean_worktree_and_shares_inputs_readonly(self):
        """Catches: dirty symlinks, broken ../ backup path or lock copies."""
        info = wt_lib.add_worktree(
            self.main, "T-FW-99", worktrees_root=self.wt_base
        )
        wt = Path(info["worktree"])
        self.assertEqual(wt, self.wt_base / "T-FW-99")
        self.assertTrue(info["clean"])
        self.assertEqual(_git(wt, "status", "--porcelain"), "")

        # inputs is a real directory (ignored by /inputs/*), children symlinked.
        self.assertTrue((wt / "inputs").is_dir())
        self.assertFalse((wt / "inputs").is_symlink())
        # Child `wifi` inside the real inputs/ dir is a symlink to main's child.
        self.assertTrue((wt / "inputs" / "wifi").is_symlink())
        self.assertEqual((wt / "inputs" / "wifi" / "firmware.bin").read_bytes(), b"private-firmware-fixture")

        # Lock files are symlinks to main's originals and content is untouched.
        wt_lock = wt / "boards" / "raphael" / "firmware.lock.toml"
        self.assertTrue(wt_lock.is_symlink())
        self.assertEqual(hashlib.sha256(wt_lock.read_bytes()).hexdigest(), self.lock_sha_before)

        # research/xnu is a real dir: bare caches symlinked, mutable checkout local.
        self.assertTrue((wt / "research" / "xnu").is_dir())
        self.assertFalse((wt / "research" / "xnu").is_symlink())
        self.assertTrue((wt / "research" / "xnu" / "xnu.git").is_symlink())
        self.assertFalse((wt / "research" / "xnu" / "darwin-xnu-build").is_symlink())

        # Real tools/inputs CLI inside worktree verifies full sha256 including
        # the ../ backup manifest via shared_root resolution.
        cp = subprocess.run(
            [sys.executable, str(wt / "tools" / "inputs"), "--root", str(wt)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(cp.returncode, 0, cp.stderr + cp.stdout)
        self.assertIn("inputs: OK (2 entries checked)", cp.stdout)

        chk = wt_lib.check_worktree(wt, full=True)
        self.assertTrue(chk["ok"], chk)
        self.assertTrue(chk["clean"])
        self.assertTrue(chk["inputs_ok"])

        # Lock contents/hashes still unchanged after worktree verify.
        self.assertEqual(hashlib.sha256(wt_lock.read_bytes()).hexdigest(), self.lock_sha_before)

    def test_remove_refusals_and_clean_removal_explicit_base(self):
        base_branch = _git(self.main, "branch", "--show-current")
        info = wt_lib.add_worktree(
            self.main, "cleanremove", worktrees_root=self.wt_base
        )
        wt = Path(info["worktree"])

        # Dirty non-ignored untracked file blocks removal.
        junk = wt / "untracked-note.txt"
        junk.write_text("do not lose me\n", encoding="utf-8")
        with self.assertRaises(wt_lib.WorktreeError):
            wt_lib.remove_worktree(self.main, wt, base_ref=base_branch)
        self.assertTrue(junk.is_file())

        # Remove junk, commit unmerged file -> still blocked.
        junk.unlink()
        (wt / "unmerged.txt").write_text("x\n", encoding="utf-8")
        _git(wt, "add", "unmerged.txt")
        _git(wt, "commit", "-q", "-m", "unmerged commit")
        with self.assertRaises(wt_lib.WorktreeError):
            wt_lib.remove_worktree(self.main, wt, base_ref=base_branch)
        self.assertTrue(wt.is_dir())

        # Fast-forward main branch to include commit so worktree is merged.
        _git(self.main, "merge", "--ff-only", "feat/cleanremove")
        res = wt_lib.remove_worktree(
            self.main, wt, base_ref=base_branch, delete_branch=True
        )
        self.assertTrue(res["ok"])
        self.assertTrue(res["branch_deleted"])
        self.assertFalse(wt.exists())

        # Refusing main checkout removal.
        with self.assertRaises(wt_lib.WorktreeError):
            wt_lib.remove_worktree(self.main, self.main)

    def test_rejects_bad_names_and_worktrees_inside_main(self):
        for bad in ("../evil", "a/b", "", ".hidden", "x" * 100):
            with self.assertRaises(wt_lib.WorktreeError, msg=bad):
                wt_lib.add_worktree(
                    self.main, bad, worktrees_root=self.wt_base
                )
        with self.assertRaises(wt_lib.WorktreeError):
            wt_lib.add_worktree(
                self.main, "inside", worktrees_root=self.main / "nested-wt"
            )

    def test_cli_add_list_check_remove_json(self):
        cli = ROOT / "tools" / "worktree"
        env_args = [sys.executable, str(cli), "--root", str(self.main)]
        cp_add = subprocess.run(
            env_args + ["add", "cliwt", "--worktrees-root", str(self.wt_base), "--json"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(cp_add.returncode, 0, cp_add.stderr)
        add_data = json.loads(cp_add.stdout)
        self.assertTrue(add_data["ok"])
        wt_path = add_data["worktree"]

        cp_list = subprocess.run(
            env_args + ["list", "--json"], capture_output=True, text=True, check=False
        )
        self.assertEqual(cp_list.returncode, 0)
        paths = [w["worktree"] for w in json.loads(cp_list.stdout)["worktrees"]]
        self.assertIn(wt_path, paths)

        cp_check = subprocess.run(
            [sys.executable, str(cli), "check", wt_path, "--full", "--json"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(cp_check.returncode, 0, cp_check.stdout + cp_check.stderr)
        self.assertTrue(json.loads(cp_check.stdout)["ok"])

        base_branch = _git(self.main, "branch", "--show-current")
        cp_rm = subprocess.run(
            env_args + ["remove", "cliwt", "--base", base_branch, "--delete-branch", "--json"],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(cp_rm.returncode, 0, cp_rm.stderr)
        self.assertFalse(Path(wt_path).exists())


if __name__ == "__main__":
    unittest.main()