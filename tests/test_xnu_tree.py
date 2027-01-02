"""Host tests for tools/xnu-tree (T-M0-05).

These tests cover a local-Git fixture (no network, no full XNU source):
- sync checks out the pinned XNU and darwin-xnu-build commits;
- export/verify roundtrip and cross-checkout determinism;
- export rejects malformed commit subjects;
- patch application failure aborts and rolls back without partial commits;
- verify fails on tampered exports, stale files, and unexported changes;
- missing/invalid pins fail clearly with non-zero exit status.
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

ROOT = Path(__file__).resolve().parent.parent
TOOL = ROOT / "tools" / "xnu-tree"
LOADER = importlib.machinery.SourceFileLoader("raphael_xnu_tree", str(TOOL))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC is not None
xnu_tree = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(xnu_tree)

VERSION = "xnu-11215.81.4"


def _git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env.update({"LC_ALL": "C", "GIT_TERMINAL_PROMPT": "0"})
    cp = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        env=env,
    )
    if check and cp.returncode != 0:
        raise AssertionError(
            f"git {' '.join(args)} failed: {cp.stderr.strip() or cp.stdout.strip()}"
        )
    return cp


def _init_repo(path: Path, files: dict[str, str], message: str) -> str:
    path.mkdir(parents=True)
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.name", "Fixture")
    _git(path, "config", "user.email", "fixture@example.com")
    for rel, content in files.items():
        target = path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", message)
    return _git(path, "rev-parse", "HEAD").stdout.strip()


def _snapshot(directory: Path) -> dict[str, bytes]:
    return {
        p.relative_to(directory).as_posix(): p.read_bytes()
        for p in sorted(directory.rglob("*"))
        if p.is_file()
    }


def _corrupt_first_context(patch_text: str) -> str:
    lines = patch_text.splitlines(keepends=True)
    in_hunk = False
    for index, line in enumerate(lines):
        if line.startswith("@@"):
            in_hunk = True
            continue
        if in_hunk and line.startswith(" "):
            lines[index] = " context-mismatch-please-fail\n"
            return "".join(lines)
    raise AssertionError("no context line found in patch")


class Fixture:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.version = VERSION
        self.xnu_up = root / "upstream" / "xnu"
        self.dxb_up = root / "upstream" / "darwin-xnu-build"
        self.base = _init_repo(
            self.xnu_up,
            {
                "osfmk/example.c": "int example(void)\n{\n    return 1;\n}\n",
                "bsd/other.c": "int other(void)\n{\n    return 0;\n}\n",
            },
            "vendor: pinned fixture baseline",
        )
        _git(self.xnu_up, "tag", "-a", VERSION, "-m", "fixture pin")
        self.dxb = _init_repo(
            self.dxb_up,
            {"build.sh": "#!/bin/sh\necho fixture\n"},
            "build: pinned darwin-xnu-build fixture",
        )
        self.pins_path = root / "pins" / "xnu.toml"
        self.pins_path.parent.mkdir(parents=True)
        self._write_pins()
        self.patches_dir = root / "kernel" / "patches" / self.version
        self.patches_dir.mkdir(parents=True)
        self.series_header = (
            "# SPDX-License-Identifier: APSL-2.0\n"
            f"# XNU patch series for {self.version} (pin {self.base}).\n"
        )
        (self.patches_dir / "series").write_text(
            self.series_header, encoding="utf-8"
        )
        self.work = root / "xnu-work"

    def _write_pins(self, *, xnu_commit: str | None = None) -> None:
        commit_line = (
            f'commit = "{xnu_commit}"\n'
            if xnu_commit is not None
            else f'commit = "{self.base}"\n'
        )
        self.pins_path.write_text(
            "schema_version = 1\n\n"
            "[xnu]\n"
            'name = "fixture/xnu"\n'
            f'url = "{self.xnu_up.as_posix()}"\n'
            f'version = "{VERSION}"\n'
            f'tag = "{VERSION}"\n'
            + commit_line
            + 'license = "APSL-2.0"\n\n'
            "[darwin-xnu-build]\n"
            'name = "fixture/darwin-xnu-build"\n'
            f'url = "{self.dxb_up.as_posix()}"\n'
            'ref = "main"\n'
            f'commit = "{self.dxb}"\n'
            'license = "MIT"\n',
            encoding="utf-8",
        )

    def configure_dev(self, tree: Path) -> None:
        _git(tree, "config", "user.name", "Dev")
        _git(tree, "config", "user.email", "dev@example.com")

    def commit(self, tree: Path, rel: str, content: str, subject: str) -> str:
        target = tree / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
        _git(tree, "add", "-A")
        _git(tree, "commit", "-q", "-m", subject)
        return _git(tree, "rev-parse", "HEAD").stdout.strip()


class XnuTreeTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="xnu-tree-test-")
        self.addCleanup(self._tmp.cleanup)
        self.fx = Fixture(Path(self._tmp.name))

    def _sync_and_configure(self) -> None:
        xnu_tree.sync_tree(self.fx.root, self.fx.work)
        self.fx.configure_dev(self.fx.work)

    def test_sync_checks_out_pinned_xnu_and_darwin_xnu_build(self) -> None:
        result = xnu_tree.sync_tree(self.fx.root, self.fx.work)
        self.assertEqual(result.xnu_commit, self.fx.base)
        self.assertEqual(result.dxb_commit, self.fx.dxb)
        self.assertEqual(result.patches, [])
        self.assertEqual(
            _git(self.fx.work, "rev-parse", "HEAD").stdout.strip(), self.fx.base
        )
        self.assertEqual(
            _git(self.fx.work, "rev-parse", "refs/xnu-tree/baseline").stdout.strip(),
            self.fx.base,
        )
        self.assertEqual(
            _git(self.fx.work, "rev-parse", "refs/xnu-tree/applied").stdout.strip(),
            self.fx.base,
        )
        self.assertEqual(_git(self.fx.work, "status", "--porcelain").stdout, "")

        dxb_checkout = self.fx.root / "research" / "xnu" / "darwin-xnu-build"
        self.assertTrue(dxb_checkout.is_dir())
        self.assertEqual(
            _git(dxb_checkout, "rev-parse", "HEAD").stdout.strip(), self.fx.dxb
        )
        self.assertEqual(_git(dxb_checkout, "status", "--porcelain").stdout, "")

        state = json.loads(
            (self.fx.work / ".git" / "xnu-tree" / "state.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(state["baseline"], self.fx.base)
        self.assertEqual(state["xnu"]["version"], VERSION)
        self.assertEqual(state["xnu"]["commit"], self.fx.base)
        self.assertEqual(state["darwin_xnu_build"]["commit"], self.fx.dxb)

    def test_sync_refuses_dirty_tree_and_unexported_commits(self) -> None:
        self._sync_and_configure()
        (self.fx.work / "osfmk" / "example.c").write_text("dirty\n", encoding="utf-8")
        with self.assertRaises(xnu_tree.XnuTreeError) as ctx:
            xnu_tree.sync_tree(self.fx.root, self.fx.work)
        self.assertIn("uncommitted changes", str(ctx.exception))
        _git(self.fx.work, "checkout", "--", ".")
        self.fx.commit(self.fx.work, "bsd/new.c", "int new_one(void);\n", "core: local work")
        with self.assertRaises(xnu_tree.XnuTreeError) as ctx:
            xnu_tree.sync_tree(self.fx.root, self.fx.work)
        self.assertIn("not exported", str(ctx.exception))

    def test_export_verify_roundtrip_and_deterministic_series(self) -> None:
        self._sync_and_configure()
        self.fx.commit(
            self.fx.work,
            "osfmk/example.c",
            "int example(void)\n{\n    return 2;\n}\n",
            "core: add example helper",
        )
        self.fx.commit(
            self.fx.work,
            "bsd/hook.c",
            "void hook(void)\n{\n}\n",
            "link: hook hello module",
        )
        self.fx.commit(
            self.fx.work,
            "osfmk/example.c",
            "int example(void)\n{\n    return 3;\n}\n",
            "core: adjust example helper",
        )
        expected = [
            "core/0001-add-example-helper.patch",
            "link/0001-hook-hello-module.patch",
            "core/0002-adjust-example-helper.patch",
        ]
        result = xnu_tree.export_tree(self.fx.root, self.fx.work)
        self.assertEqual(result.patches, expected)
        expected_series = self.fx.series_header + "".join(
            f"{rel}\n" for rel in expected
        )
        self.assertEqual(
            (self.fx.patches_dir / "series").read_text(encoding="utf-8"),
            expected_series,
        )
        for rel in expected:
            patch_path = self.fx.patches_dir / rel
            self.assertTrue(patch_path.is_file())
            self.assertTrue(patch_path.read_bytes().startswith(b"From 000000"))
            license_path = self.fx.patches_dir / (rel + ".license")
            self.assertEqual(
                license_path.read_text(encoding="utf-8"),
                "SPDX-License-Identifier: APSL-2.0\n",
            )
        first_patch = (
            self.fx.patches_dir / "core/0001-add-example-helper.patch"
        ).read_bytes()
        self.assertIn(b"Subject: [PATCH] core: add example helper", first_patch)

        verify = xnu_tree.verify_tree(self.fx.root, self.fx.work)
        self.assertEqual(verify.patches, expected)
        tree_hash = _git(self.fx.work, "rev-parse", "HEAD^{tree}").stdout.strip()
        self.assertEqual(verify.tree_hash, tree_hash)

        snapshot = _snapshot(self.fx.patches_dir)
        fresh = self.fx.root / "xnu-fresh"
        synced = xnu_tree.sync_tree(self.fx.root, fresh)
        self.assertEqual(synced.patches, expected)
        self.assertEqual(
            _git(fresh, "rev-parse", "HEAD^{tree}").stdout.strip(), tree_hash
        )
        xnu_tree.export_tree(self.fx.root, fresh)
        self.assertEqual(_snapshot(self.fx.patches_dir), snapshot)

    def test_export_is_byte_deterministic_on_repeat(self) -> None:
        self._sync_and_configure()
        self.fx.commit(
            self.fx.work,
            "osfmk/example.c",
            "int example(void)\n{\n    return 2;\n}\n",
            "core: first change",
        )
        xnu_tree.export_tree(self.fx.root, self.fx.work)
        first = _snapshot(self.fx.patches_dir)
        xnu_tree.export_tree(self.fx.root, self.fx.work)
        second = _snapshot(self.fx.patches_dir)
        self.assertEqual(first, second)
        self.assertIn("series", first)
        self.assertIn("core/0001-first-change.patch", first)

    def test_export_rejects_commit_without_area_subject(self) -> None:
        self._sync_and_configure()
        self.fx.commit(
            self.fx.work, "bsd/bad.c", "int bad(void);\n", "missing area prefix"
        )
        with self.assertRaises(xnu_tree.XnuTreeError) as ctx:
            xnu_tree.export_tree(self.fx.root, self.fx.work)
        self.assertIn("area: summary", str(ctx.exception))
        self.assertEqual(
            (self.fx.patches_dir / "series").read_text(encoding="utf-8"),
            self.fx.series_header,
        )

    def test_sync_aborts_on_patch_failure_without_partial_state(self) -> None:
        self._sync_and_configure()
        self.fx.commit(
            self.fx.work,
            "osfmk/example.c",
            "int example(void)\n{\n    return 2;\n}\n",
            "core: first change",
        )
        self.fx.commit(
            self.fx.work,
            "bsd/other.c",
            "int other(void)\n{\n    return 1;\n}\n",
            "link: hook hello module",
        )
        xnu_tree.export_tree(self.fx.root, self.fx.work)
        bad_patch = self.fx.patches_dir / "link/0001-hook-hello-module.patch"
        text = bad_patch.read_text(encoding="utf-8")
        bad_patch.write_text(_corrupt_first_context(text), encoding="utf-8")

        bad_tree = self.fx.root / "xnu-bad"
        with self.assertRaises(xnu_tree.XnuTreeError) as ctx:
            xnu_tree.sync_tree(self.fx.root, bad_tree)
        message = str(ctx.exception)
        self.assertIn("link/0001-hook-hello-module.patch", message)
        self.assertIn("failed to apply", message)
        self.assertEqual(
            _git(bad_tree, "rev-parse", "HEAD").stdout.strip(), self.fx.base
        )
        self.assertEqual(
            _git(bad_tree, "rev-parse", "refs/xnu-tree/applied").stdout.strip(),
            self.fx.base,
        )
        self.assertEqual(_git(bad_tree, "status", "--porcelain").stdout, "")
        self.assertEqual(
            _git(bad_tree, "rev-list", "--count", f"{self.fx.base}..HEAD").stdout.strip(),
            "0",
        )
        self.assertFalse((bad_tree / ".git" / "rebase-apply").exists())

    def test_sync_rejects_missing_patch_license(self) -> None:
        self._sync_and_configure()
        self.fx.commit(
            self.fx.work,
            "osfmk/example.c",
            "int example(void)\n{\n    return 2;\n}\n",
            "core: first change",
        )
        xnu_tree.export_tree(self.fx.root, self.fx.work)
        (self.fx.patches_dir / "core/0001-first-change.patch.license").unlink()
        with self.assertRaises(xnu_tree.XnuTreeError) as ctx:
            xnu_tree.sync_tree(self.fx.root, self.fx.root / "xnu-no-license")
        self.assertIn("missing license file", str(ctx.exception))

    def test_verify_detects_tampered_export_and_stale_files(self) -> None:
        self._sync_and_configure()
        self.fx.commit(
            self.fx.work,
            "osfmk/example.c",
            "int example(void)\n{\n    return 2;\n}\n",
            "core: first change",
        )
        xnu_tree.export_tree(self.fx.root, self.fx.work)
        xnu_tree.verify_tree(self.fx.root, self.fx.work)

        patch = self.fx.patches_dir / "core/0001-first-change.patch"
        original = patch.read_bytes()
        patch.write_bytes(original + b"\n# tampered\n")
        with self.assertRaises(xnu_tree.XnuTreeError) as ctx:
            xnu_tree.verify_tree(self.fx.root, self.fx.work)
        self.assertIn("export mismatch", str(ctx.exception))
        self.assertIn("core/0001-first-change.patch", str(ctx.exception))

        patch.write_bytes(original)
        stale = self.fx.patches_dir / "core/0003-stale.patch"
        stale.write_text("stale\n", encoding="utf-8")
        (self.fx.patches_dir / "core/0003-stale.patch.license").write_text(
            "SPDX-License-Identifier: APSL-2.0\n", encoding="utf-8"
        )
        with self.assertRaises(xnu_tree.XnuTreeError) as ctx:
            xnu_tree.verify_tree(self.fx.root, self.fx.work)
        self.assertIn("stale exported file", str(ctx.exception))
        stale.unlink()
        (self.fx.patches_dir / "core/0003-stale.patch.license").unlink()
        xnu_tree.verify_tree(self.fx.root, self.fx.work)

    def test_verify_detects_unexported_commit_and_dirty_tree(self) -> None:
        self._sync_and_configure()
        self.fx.commit(
            self.fx.work,
            "osfmk/example.c",
            "int example(void)\n{\n    return 2;\n}\n",
            "core: first change",
        )
        xnu_tree.export_tree(self.fx.root, self.fx.work)
        xnu_tree.verify_tree(self.fx.root, self.fx.work)

        self.fx.commit(
            self.fx.work,
            "bsd/hook.c",
            "void hook(void)\n{\n}\n",
            "link: hook hello module",
        )
        with self.assertRaises(xnu_tree.XnuTreeError) as ctx:
            xnu_tree.verify_tree(self.fx.root, self.fx.work)
        message = str(ctx.exception)
        self.assertIn("missing exported file", message)
        self.assertIn("tree hash mismatch", message)

        xnu_tree.export_tree(self.fx.root, self.fx.work)
        xnu_tree.verify_tree(self.fx.root, self.fx.work)
        (self.fx.work / "bsd" / "other.c").write_text("dirty\n", encoding="utf-8")
        with self.assertRaises(xnu_tree.XnuTreeError) as ctx:
            xnu_tree.verify_tree(self.fx.root, self.fx.work)
        self.assertIn("uncommitted changes", str(ctx.exception))

    def test_missing_and_invalid_pins_fail(self) -> None:
        self.fx.pins_path.unlink()
        with self.assertRaises(xnu_tree.XnuTreeError) as ctx:
            xnu_tree.load_pin(self.fx.root)
        self.assertIn("missing pin file", str(ctx.exception))
        cp = subprocess.run(
            [
                sys.executable,
                str(TOOL),
                "--root",
                str(self.fx.root),
                "sync",
                str(self.fx.work),
            ],
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(cp.returncode, 0)
        self.assertIn("missing pin file", cp.stderr)

        self.fx._write_pins()
        text = self.fx.pins_path.read_text(encoding="utf-8")
        text = text.replace(f'commit = "{self.fx.base}"\n', "", 1)
        self.fx.pins_path.write_text(text, encoding="utf-8")
        with self.assertRaises(xnu_tree.XnuTreeError) as ctx:
            xnu_tree.load_pin(self.fx.root)
        self.assertIn("pin [xnu].commit", str(ctx.exception))
        self.assertIn("missing or empty", str(ctx.exception))

        self.fx._write_pins(xnu_commit="deadbeef")
        with self.assertRaises(xnu_tree.XnuTreeError) as ctx:
            xnu_tree.load_pin(self.fx.root)
        self.assertIn("40-char lowercase hex commit", str(ctx.exception))

    def test_cli_help_and_sync_export_verify(self) -> None:
        help_cp = subprocess.run(
            [sys.executable, str(TOOL), "--help"],
            capture_output=True,
            text=True,
        )
        self.assertEqual(help_cp.returncode, 0)
        for command in ("sync", "export", "verify"):
            self.assertIn(command, help_cp.stdout)

        base_args = [sys.executable, str(TOOL), "--root", str(self.fx.root)]
        sync_cp = subprocess.run(
            [*base_args, "sync", str(self.fx.work)], capture_output=True, text=True
        )
        self.assertEqual(sync_cp.returncode, 0, sync_cp.stderr)
        self.assertIn("sync:", sync_cp.stdout)

        self.fx.configure_dev(self.fx.work)
        self.fx.commit(
            self.fx.work,
            "osfmk/example.c",
            "int example(void)\n{\n    return 2;\n}\n",
            "core: first change",
        )
        export_cp = subprocess.run(
            [
                sys.executable,
                str(TOOL),
                "export",
                str(self.fx.work),
                "--root",
                str(self.fx.root),
            ],
            capture_output=True,
            text=True,
        )
        self.assertEqual(export_cp.returncode, 0, export_cp.stderr)
        self.assertIn("export:", export_cp.stdout)
        verify_cp = subprocess.run(
            [*base_args, "verify", str(self.fx.work)], capture_output=True, text=True
        )
        self.assertEqual(verify_cp.returncode, 0, verify_cp.stderr)
        self.assertIn("verify: OK:", verify_cp.stdout)

    def _write_hook(self, text: str, *, executable: bool = True) -> Path:
        setup_dir = self.fx.root / "kernel" / "setup"
        setup_dir.mkdir(parents=True, exist_ok=True)
        hook = setup_dir / "10-fixture-hook.py"
        hook.write_text(text, encoding="utf-8")
        hook.chmod(0o755 if executable else 0o644)
        return hook

    def test_sync_runs_setup_hook_before_patches_and_verify_is_deterministic(self) -> None:
        stage_script = (
            "#!/usr/bin/env python3\n"
            "import sys\n"
            "from pathlib import Path\n"
            "root, tree = Path(sys.argv[1]), Path(sys.argv[2])\n"
            "(tree / 'bsd').mkdir(exist_ok=True)\n"
            "(tree / 'bsd' / 'staged.h').write_text('#define STAGED 1\\n', encoding='utf-8')\n"
            "exclude = tree / '.git' / 'info' / 'exclude'\n"
            "with exclude.open('a', encoding='utf-8') as fh:\n"
            "    fh.write('/bsd/staged.h\\n')\n"
        )
        self._write_hook(stage_script)
        # A patch that consumes the staged file proves hooks run before git am.
        result = xnu_tree.sync_tree(self.fx.root, self.fx.work)
        self.assertEqual(result.patches, [])
        self.assertTrue((self.fx.work / "bsd" / "staged.h").is_file())
        self.assertEqual(_git(self.fx.work, "status", "--porcelain").stdout, "")
        self.fx.configure_dev(self.fx.work)
        self.fx.commit(
            self.fx.work,
            "bsd/use_staged.c",
            "#include \"staged.h\"\nint staged = STAGED;\n",
            "core: use staged header",
        )
        xnu_tree.export_tree(self.fx.root, self.fx.work)
        verify = xnu_tree.verify_tree(self.fx.root, self.fx.work)
        self.assertEqual(verify.patches, ["core/0001-use-staged-header.patch"])
        self.assertTrue((self.fx.work / "bsd" / "staged.h").is_file())

    def test_setup_hook_failure_aborts_sync_without_patches(self) -> None:
        self.fx.commit(
            self.fx.work,
            "osfmk/example.c",
            "int example(void)\n{\n    return 2;\n}\n",
            "core: fixture patch",
        ) if self.fx.work.exists() else None
        # Build a real series patch first, then add a failing hook.
        xnu_tree.sync_tree(self.fx.root, self.fx.work)
        self.fx.configure_dev(self.fx.work)
        self.fx.commit(
            self.fx.work,
            "osfmk/example.c",
            "int example(void)\n{\n    return 2;\n}\n",
            "core: fixture patch",
        )
        xnu_tree.export_tree(self.fx.root, self.fx.work)
        self._write_hook(
            "#!/usr/bin/env python3\n"
            "import sys\n"
            "print('staging exploded', file=sys.stderr)\n"
            "raise SystemExit(7)\n"
        )
        fresh = self.fx.root / "xnu-hook-fail"
        with self.assertRaises(xnu_tree.XnuTreeError) as ctx:
            xnu_tree.sync_tree(self.fx.root, fresh)
        message = str(ctx.exception)
        self.assertIn("setup hook failed", message)
        self.assertIn("10-fixture-hook.py", message)
        self.assertIn("staging exploded", message)
        self.assertEqual(
            _git(fresh, "rev-parse", "HEAD").stdout.strip(), self.fx.base
        )

    def test_setup_hook_must_be_executable(self) -> None:
        self._write_hook("#!/usr/bin/env python3\n", executable=False)
        with self.assertRaises(xnu_tree.XnuTreeError) as ctx:
            xnu_tree.sync_tree(self.fx.root, self.fx.work)
        message = str(ctx.exception)
        self.assertIn("setup hook is not executable", message)
        self.assertIn("10-fixture-hook.py", message)

    def test_repository_patch_skeleton_matches_pin(self) -> None:
        pin = xnu_tree.load_pin(ROOT)
        patches = ROOT / "kernel" / "patches" / pin.xnu_version
        expected = [
            "link/0001-add-external-module-object-link-hook.patch",
            "core/0001-adapt-darwinloader-boot-args-and-call-external-bringup.patch",
            "core/0002-add-built-in-apple-oss-hfs-filesystem.patch",
            "core/0003-bind-read-only-ufs-root-to-hfs-mount.patch",
            "core/0004-start-usb-glue-before-root-mount.patch",
            "core/0005-enable-read-write-hfs-root-with-flush-durability.patch",
            "core/0006-expose-boot-metadata-from-chosen-for-health-marker.patch",
            "core/0007-add-overnight-arm-init-checkpoint-bars-for-m1-window.patch",
            "core/0008-defer-kprintf.patch",
            "core/0009-gate-pre-oslog-vprintf-on-guard-experiment-branch.patch",
            "core/0010-expand-arm-vm-init-early-l3-window-by-one-twig.patch",
            "core/0011-add-software-crypto-functions-runtime-and-registration.patch",
            "core/0012-make-read-random-and-write-random-safe-before-prng-install.patch",
            "core/0013-builtin-trust-runtime-interfaces.patch",
            "core/0014-add-bsd-init-stage-trace-probes-for-guard.patch",
            "core/0015-builtin-platform-expert-personality.patch",
            "core/0016-add-pe-lockdown-and-expert-start-probes-for-guard.patch",
            "core/0017-route-sm8150-vtimer-ppi19-through-gicv3-group1-irq.patch",
            "core/0018-draw-guard-timer-irq-count-bars-for-exp46.patch",
            "core/0019-register-raphael-boot-cpu-and-set-max-cpus.patch",
            "core/0020-add-exp47-boot-cpu-and-timer-dual-count-guard-probes.patch",
            "core/0021-add-built-in-libpthread-kernel-provider-for-raphael.patch",
        ]
        self.assertEqual(
            (patches / "series").read_text(encoding="utf-8"),
            xnu_tree.series_text(pin, expected),
        )
        self.assertTrue((patches / "core" / ".gitkeep").is_file())
        self.assertTrue((patches / "link" / ".gitkeep").is_file())
        for rel in expected:
            self.assertTrue((patches / rel).is_file())
            license_text = (patches / (rel + ".license")).read_text(encoding="utf-8")
            self.assertIn("SPDX-License-Identifier: APSL-2.0", license_text)
        self.assertTrue((ROOT / "kernel" / "patches" / "README.md").is_file())

    def test_concurrent_syncs_sharing_cache_serialize_fetch_and_checkout(self) -> None:
        """Catches: races on shared bare caches or shared dxb mutable checkout."""
        import threading

        for round_idx in range(2):
            cache_dir = self.fx.root / "research" / "shared-xnu-cache"
            barrier = threading.Barrier(2)
            results = {}
            errors = {}
            lock = threading.Lock()

            def worker(idx: int) -> None:
                tree = self.fx.root / f"concurrent-xnu-{round_idx}-{idx}"
                try:
                    barrier.wait(timeout=10)
                    res = xnu_tree.sync_tree(
                        self.fx.root, tree, cache_dir=cache_dir
                    )
                    with lock:
                        results[idx] = (tree, res)
                except Exception as exc:  # noqa: BLE001
                    with lock:
                        errors[idx] = f"{type(exc).__name__}: {exc}"

            threads = [
                threading.Thread(target=worker, args=(i,)) for i in range(2)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=60)
            self.assertEqual(errors, {})
            self.assertEqual(len(results), 2)
            dxb_paths = []
            for idx, (tree, res) in results.items():
                self.assertEqual(res.xnu_commit, self.fx.base)
                self.assertEqual(res.dxb_commit, self.fx.dxb)
                self.assertEqual(
                    _git(tree, "rev-parse", "refs/xnu-tree/baseline").stdout.strip(),
                    self.fx.base,
                )
                self.assertEqual(
                    _git(tree, "status", "--porcelain").stdout, ""
                )
                dxb_paths.append(res.dxb_checkout)
            # Both syncs share the cache's dxb checkout directory and both
            # leave it clean at the pinned commit despite starting together.
            self.assertEqual(dxb_paths[0], dxb_paths[1])
            self.assertEqual(
                _git(dxb_paths[0], "rev-parse", "HEAD").stdout.strip(), self.fx.dxb
            )
            self.assertEqual(
                _git(dxb_paths[0], "status", "--porcelain").stdout, ""
            )


if __name__ == "__main__":
    unittest.main()
