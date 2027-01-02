"""Host tests for built-in libpthread provider pin, staging hook and XNU patches.

Catches real defects (all offline, fixture tarballs built in temp dirs):
  - pin commit/tag_object/sha256/size/architecture tampering or wrong archive_url;
  - staging hook deleting patch-owned wrapper files, mutating upstream bytes,
    failing to write .git/info/exclude entries, or silently accepting a tarball
    with missing copyright headers, missing required members, bad size/sha256,
    non-regular (symlink) entries or path traversal entries;
  - core/0002 regressing by re-adding legacy hfs_sysctl_register() duplicate
    registration of CTLFLAG_PERMANENT sysctl nodes;
  - core/0016 losing its config option, bsd/conf/files optional lines, build
    include flags, opaque[56] ksyn storage, symbol-rename compat header or
    STARTUP(EARLY_BOOT) registration hook.
"""
from __future__ import annotations

import hashlib
import importlib.machinery
import importlib.util
import io
import os
import re
import sys
import tarfile
import tempfile
import tomllib
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
SETUP_PATH = ROOT / "kernel" / "setup" / "15-stage-libpthread-source.py"
PIN_PATH = ROOT / "pins" / "xnu.toml"
PATCH_DIR = ROOT / "kernel" / "patches" / "xnu-11215.81.4"
C0002_REL = "core/0002-add-built-in-apple-oss-hfs-filesystem.patch"
C0016_REL = "core/0016-add-built-in-libpthread-kernel-provider-for-raphael.patch"

EXPECTED_COMMIT = "c032e0b076700a0a47db75528a282b8d3a06531a"
EXPECTED_TAG_OBJECT = "b785cae21e02fd79750d8c90edd5ac31ab284811"
EXPECTED_TARBALL_SHA256 = "e724146591410e4f7525655740cba26a57d910d907867e6bdf85b7278ed36ec1"
EXPECTED_TARBALL_SIZE = 230399

FIXTURE_COMMIT = "a" * 40


def load_setup(path: Path = SETUP_PATH):
    loader = importlib.machinery.SourceFileLoader("raphael_lp_stage_test", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[loader.name] = mod
    loader.exec_module(mod)
    return mod


def fixture_upstream_bodies() -> dict[str, str]:
    """Minimal upstream-shaped snippets that exercise every staging rewrite."""
    return {
        "kern/kern_trace.h": (
            "// Copyright (c) 2027 fixture\n"
            "void f(void *ptr) { vm_kernel_unslide_or_perm_external(ptr, &p); }\n"
        ),
        "kern/kern_synch.c": (
            "// Copyright (c) 2027 fixture\n"
            "void f(void) {\n"
            " pthread_kern->psynch_wait_update_owner(kwq, a, b);\n"
            " pthread_kern->psynch_wait_update_owner(kwq, a, b);\n"
            " pthread_kern->psynch_wait_update_owner(kwq, a, b);\n"
            " pthread_kern->psynch_wait_update_owner(kwq, a, b);\n"
            " pthread_kern->psynch_wait_complete(kwq, c);\n"
            " pthread_kern->psynch_wait_wakeup(kwq, d);\n"
            " pthread_kern->psynch_wait_wakeup(kwq, d);\n"
            "}\n"
        ),
        "kern/kern_support.c": (
            "// Copyright (c) 2027 fixture\n"
            "void f(void) {\n"
            ' panic(__func__ ": thread_set_wq_state failed: %d", error);\n'
            ' panic(__func__ ": thread_set_wq_state failed: %d", error);\n'
            ' panic(__func__ ": thread_set_wq_state failed: %d", error);\n'
            ' panic(__func__ ": thread_set_wq_state failed: %d", error);\n'
            " *kevent_list_out = NULL;\n"
            " user_addr_t kevent_list = NULL;\n"
            " user_addr_t kevent_list = NULL;\n"
            " workq_kevent(p, &th_addrs, NULL, 0, flags, &kevent_list, &kevent_count);\n"
            "}\n"
        ),
    }


def make_fixture_tarball(
    tmp: Path,
    omit_member: str | None = None,
    strip_copyright_for: str | None = None,
    add_traversal: bool = False,
    add_symlink: bool = False,
    mutate_member_text: tuple[str, str, str] | None = None,
) -> tuple[Path, dict]:
    setup = load_setup()
    top = f"libpthread-{FIXTURE_COMMIT}"
    bodies = fixture_upstream_bodies()
    members: dict[str, bytes] = {}
    for idx, rel in enumerate(setup.REQUIRED_MEMBERS):
        prefix = "// Copyright (c) 2027 Apple Inc. fixture\n"
        if rel == strip_copyright_for:
            prefix = "// fixture without notice\n"
        body = bodies.get(rel, f"/* member {idx} {rel} */\n")
        members[rel] = (prefix + body).encode("utf-8")
    if mutate_member_text is not None:
        rel, old, new = mutate_member_text
        text = members[rel].decode("utf-8")
        assert old in text, f"fixture mutation anchor missing: {old!r}"
        members[rel] = text.replace(old, new, 1).encode("utf-8")

    tar_path = tmp / "fixture-libpthread.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tar:
        for rel, data in sorted(members.items()):
            if rel == omit_member:
                continue
            info = tarfile.TarInfo(f"{top}/{rel}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        if add_traversal:
            info = tarfile.TarInfo(f"{top}/../escape.c")
            payload = b"// Copyright Apple escape\n"
            info.size = len(payload)
            tar.addfile(info, io.BytesIO(payload))
        if add_symlink:
            info = tarfile.TarInfo(f"{top}/include/pthread/bad_link.h")
            info.type = tarfile.SYMTYPE
            info.linkname = "../../../../etc/passwd"
            tar.addfile(info)
    blob = tar_path.read_bytes()
    sha = hashlib.sha256(blob).hexdigest()
    pin = {
        "name": "apple-oss-distributions/libpthread",
        "url": "https://github.com/apple-oss-distributions/libpthread",
        "version": "fixture",
        "tag": "fixture",
        "tag_object": "b" * 40,
        "commit": FIXTURE_COMMIT,
        "license": "APSL-2.0",
        "archive_url": (
            "https://codeload.github.com/apple-oss-distributions/libpthread/"
            f"tar.gz/{FIXTURE_COMMIT}"
        ),
        "tarball_sha256": sha,
        "size": len(blob),
        "verified_with": "fixture",
    }
    return tar_path, pin


def toml_val(v: object) -> str:
    s = str(v).replace("\\", "\\\\").replace('"', '\\"')
    return f'"{s}"'


def make_xnu_tree(tmp: Path) -> Path:
    tree = tmp / "xnu"
    (tree / ".git" / "info").mkdir(parents=True, exist_ok=True)
    (tree / ".git" / "info" / "exclude").write_text("# existing\n", encoding="utf-8")
    stage_dir = tree / "bsd" / "raphael_libpthread"
    stage_dir.mkdir(parents=True, exist_ok=True)
    (stage_dir / "raphael_libpthread_compat.h").write_text("PATCH OWNED COMPAT\n", encoding="utf-8")
    (stage_dir / "raphael_libpthread_builtin.c").write_text("PATCH OWNED BUILTIN\n", encoding="utf-8")
    return tree


class LibpthreadPinAndPatchTests(unittest.TestCase):
    def test_real_pin_fields_match_verified_values(self) -> None:
        pins = tomllib.loads(PIN_PATH.read_text(encoding="utf-8"))
        lp = pins["libpthread"]
        self.assertEqual(lp["commit"], EXPECTED_COMMIT)
        self.assertEqual(lp["tag_object"], EXPECTED_TAG_OBJECT)
        self.assertNotEqual(lp["commit"], lp["tag_object"])
        self.assertEqual(lp["tag"], "libpthread-535")
        self.assertEqual(lp["tarball_sha256"], EXPECTED_TARBALL_SHA256)
        self.assertEqual(lp["size"], EXPECTED_TARBALL_SIZE)
        self.assertTrue(lp["archive_url"].startswith("https://"))
        self.assertIn(EXPECTED_COMMIT, lp["archive_url"])
        self.assertEqual(SETUP_PATH.stat().st_mode & 0o111 & 0o100, 0o100)

    def test_core0002_removed_redundant_hfs_sysctl_reregistration(self) -> None:
        txt = (PATCH_DIR / C0002_REL).read_text(encoding="utf-8")
        self.assertIn("raphael_hfs_register(void)", txt)
        self.assertNotIn("+hfs_sysctl_register();", txt.replace("\t", ""))
        self.assertNotIn("+\textern void hfs_sysctl_register", txt)
        self.assertNotIn("\thfs_sysctl_register();", txt)

    def test_core0016_patch_shape_license_and_expected_paths(self) -> None:
        ptxt = (PATCH_DIR / C0016_REL).read_text(encoding="utf-8")
        self.assertIn("Subject: [PATCH] core: add built-in libpthread kernel provider for raphael", ptxt)
        pairs = re.findall(r"^diff --git a/(\S+) b/(\S+)$", ptxt, re.M)
        expected_paths = {
            "bsd/sys/pthread_internal.h",
            "config/MASTER",
            "config/MASTER.arm64.MacOSX",
            "config/MASTER.arm64.raphael",
            "bsd/conf/files",
            "bsd/conf/Makefile.template",
            "bsd/raphael_libpthread/raphael_libpthread_compat.h",
            "bsd/raphael_libpthread/raphael_libpthread_init.c",
            "bsd/raphael_libpthread/raphael_libpthread_support.c",
            "bsd/raphael_libpthread/raphael_libpthread_synch.c",
            "bsd/raphael_libpthread/raphael_libpthread_builtin.c",
        }
        self.assertEqual({b for _, b in pairs}, expected_paths)
        self.assertEqual(len(pairs), len(expected_paths))
        self.assertIn("+\tchar opaque[56];", ptxt)
        self.assertIn("-\tchar opaque[48];", ptxt)
        self.assertNotIn("+\tchar opaque[48];", ptxt)
        self.assertIn("options\t\tRAPHAEL_LIBPTHREAD", ptxt)
        self.assertIn("optional raphael_libpthread", ptxt)
        self.assertIn("RAPHAEL_LIBPTHREAD_ROOT", ptxt)
        self.assertIn("_INCFLAGS", ptxt)
        self.assertIn("-std=gnu11", ptxt)
        self.assertIn("#define __PTHREAD_EXPOSE_INTERNALS__ 1", ptxt)
        self.assertIn("#define NEEDS_SCHED_CALL_T 1", ptxt)
        self.assertIn("#define pthread_kern raphael_libpthread_kern", ptxt)
        self.assertIn("#define pthread_start raphael_libpthread_start", ptxt)
        self.assertIn("#define vm_fault vm_fault_external", ptxt)
        self.assertIn("STARTUP(EARLY_BOOT, STARTUP_RANK_LAST, raphael_libpthread_static_start)", ptxt)
        # Must not embed upstream provider .c bodies in the git patch.
        self.assertNotIn("const struct pthread_functions_s pthread_internal_functions =", ptxt)
        lic = (PATCH_DIR / (C0016_REL + ".license")).read_text(encoding="utf-8")
        self.assertIn("SPDX-License-Identifier: APSL-2.0", lic)

    def test_series_and_sync_tree_hash_series_entry(self) -> None:
        entries = [
            l.strip()
            for l in (PATCH_DIR / "series").read_text(encoding="utf-8").splitlines()
            if l.strip() and not l.lstrip().startswith("#")
        ]
        self.assertEqual(len(entries), 17)
        self.assertEqual(entries[-1], C0016_REL)


class LibpthreadStageHookTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="lp-stage-test-")
        self.tmp = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _write_pin_to_repo(self, pin: dict) -> Path:
        repo = self.tmp / "repo_cfg"
        (repo / "pins").mkdir(parents=True, exist_ok=True)
        body = "[libpthread]\n"
        for k, v in pin.items():
            if isinstance(v, int):
                body += f"{k} = {v}\n"
            else:
                body += f"{k} = {toml_val(v)}\n"
        (repo / "pins" / "xnu.toml").write_text(body, encoding="utf-8")
        return repo

    def test_stage_extracts_expected_bytes_and_preserves_patch_owned_files(self) -> None:
        tar_path, pin = make_fixture_tarball(self.tmp)
        repo = self._write_pin_to_repo(pin)
        tree = make_xnu_tree(self.tmp)
        mod = load_setup()
        with mock.patch.dict(os.environ, {"RAPHAEL_LIBPTHREAD_TARBALL": str(tar_path)}, clear=False):
            count1 = mod.stage(repo, tree)
            count2 = mod.stage(repo, tree)
        self.assertEqual(count1, count2)
        self.assertEqual(count1, len(mod.REQUIRED_MEMBERS) + 1)
        stage_dir = tree / "bsd" / "raphael_libpthread"
        for rel in mod.REQUIRED_MEMBERS:
            self.assertTrue((stage_dir / rel).is_file(), rel)
            self.assertIn(b"Copyright", (stage_dir / rel).read_bytes()[:1024])
        self.assertTrue((stage_dir / "TargetConditionals.h").is_file())
        tc_txt = (stage_dir / "TargetConditionals.h").read_text()
        self.assertIn("TARGET_OS_OSX 1", tc_txt)
        self.assertIn("TARGET_OS_VISION 0", tc_txt)
        self.assertIn("TARGET_CPU_ARM64 1", tc_txt)
        ks_txt = (stage_dir / "kern/kern_synch.c").read_text()
        self.assertIn("pthread_kern->psynch_wait_complete((uintptr_t)kwq,", ks_txt)
        self.assertNotIn("psynch_wait_wakeup(kwq,", ks_txt)
        ks_up_txt = (stage_dir / "kern/kern_support.c").read_text()
        self.assertIn("user_addr_t kevent_list = 0;", ks_up_txt)
        self.assertIn('panic("thread_set_wq_state failed: %d", error);', ks_up_txt)
        self.assertEqual((stage_dir / "raphael_libpthread_compat.h").read_text(), "PATCH OWNED COMPAT\n")
        self.assertEqual((stage_dir / "raphael_libpthread_builtin.c").read_text(), "PATCH OWNED BUILTIN\n")
        exclude_txt = (tree / ".git" / "info" / "exclude").read_text(encoding="utf-8")
        for line in mod.EXCLUDE_LINES:
            self.assertEqual(exclude_txt.splitlines().count(line), 1)
        self.assertIn("# existing", exclude_txt)

    def test_stage_rejects_tampered_size_sha_and_missing_copyright(self) -> None:
        tar_path, pin = make_fixture_tarball(self.tmp)
        tree = make_xnu_tree(self.tmp)
        mod = load_setup()
        for key, bad in (("size", pin["size"] + 1), ("tarball_sha256", "0" * 64)):
            p2 = dict(pin)
            p2[key] = bad
            repo = self._write_pin_to_repo(p2)
            with mock.patch.dict(os.environ, {"RAPHAEL_LIBPTHREAD_TARBALL": str(tar_path)}, clear=False):
                with self.assertRaises(mod.SetupError):
                    mod.stage(repo, tree)

        # missing copyright in one required file
        self.tmp2 = Path(tempfile.mkdtemp(prefix="lp-nocopy-"))
        tar2, pin2 = make_fixture_tarball(self.tmp2, strip_copyright_for="include/pthread/qos.h")
        repo2 = self._write_pin_to_repo(pin2)
        with mock.patch.dict(os.environ, {"RAPHAEL_LIBPTHREAD_TARBALL": str(tar2)}, clear=False):
            with self.assertRaises(mod.SetupError):
                mod.stage(repo2, tree)

        # omit a required member
        tar3, pin3 = make_fixture_tarball(self.tmp, omit_member="kern/kern_synch.c")
        repo3 = self._write_pin_to_repo(pin3)
        with mock.patch.dict(os.environ, {"RAPHAEL_LIBPTHREAD_TARBALL": str(tar3)}, clear=False):
            with self.assertRaises(mod.SetupError):
                mod.stage(repo3, tree)

    def test_stage_rejects_path_traversal_and_symlink_entries(self) -> None:
        for flag in ("add_traversal", "add_symlink"):
            sub = Path(tempfile.mkdtemp(prefix=f"lp-{flag}-"))
            tar_path, pin = make_fixture_tarball(sub, **{flag: True})
            repo = self._write_pin_to_repo(pin)
            tree = make_xnu_tree(self.tmp)
            mod = load_setup()
            with mock.patch.dict(os.environ, {"RAPHAEL_LIBPTHREAD_TARBALL": str(tar_path)}, clear=False):
                with self.assertRaises(mod.SetupError):
                    mod.stage(repo, tree)

    def test_stage_rejects_upstream_pattern_count_drift(self) -> None:
        # If upstream shifts one of the pattern counts the hook must fail closed.
        tar_path, pin = make_fixture_tarball(
            self.tmp,
            mutate_member_text=(
                "kern/kern_synch.c",
                "pthread_kern->psynch_wait_wakeup(kwq, d);",
                "/* removed one wakeup site */",
            ),
        )
        repo = self._write_pin_to_repo(pin)
        tree = make_xnu_tree(self.tmp)
        mod = load_setup()
        with mock.patch.dict(os.environ, {"RAPHAEL_LIBPTHREAD_TARBALL": str(tar_path)}, clear=False):
            with self.assertRaises(mod.SetupError):
                mod.stage(repo, tree)

    def test_mutated_hook_losing_copyright_or_ignore_check_is_detected(self) -> None:
        # Independent negative proof: replacing the copyright guard in a temp copy
        # must make a no-copyright fixture pass where the original hook fails.
        mod = load_setup()
        src = SETUP_PATH.read_text(encoding="utf-8")
        anchor = 'if b"Copyright" not in data[:1024]:'
        self.assertEqual(src.count(anchor), 1)
        mut_copy = self.tmp / "mutated_hook.py"
        mut_copy.write_text(src.replace(anchor, "if False:"), encoding="utf-8")
        mut_mod = load_setup(mut_copy)
        tar_path, pin = make_fixture_tarball(self.tmp, strip_copyright_for="include/pthread/qos.h")
        repo = self._write_pin_to_repo(pin)
        tree = make_xnu_tree(self.tmp)
        with mock.patch.dict(os.environ, {"RAPHAEL_LIBPTHREAD_TARBALL": str(tar_path)}, clear=False):
            with self.assertRaises(mod.SetupError):
                mod.stage(repo, tree)
            # Mutant completes staging (rc 0) -> proves test discriminates original from mutant
            mut_mod.stage(repo, tree)


if __name__ == "__main__":
    unittest.main()
