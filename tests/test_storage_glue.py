"""Host tests for the T-M1-25 SM8150/raphael UFS + XNU HFS+ glue.

These tests catch:
  - drift between boards/raphael/board.toml [ufs], the mirrored
    SM8150_UFS_* constants/QMP PHY tables and pinned Linux citations;
  - missing validator rules for [ufs] scalars/tables/sources/cross-checks;
  - missing module/manifest/README wiring or accidental XNU HFS source copy;
  - missing/unchanged XNU patch series entries, licenses or setup hook;
  - setup hook failures: bad archive hash/size, path traversal, missing
    required members, non-deterministic staging, missing AppleKeyStore/
    CONFIG_PROTECT stripping or missing .git/info/exclude entries;
  - C host tests that silently pass when backend write lock, LBA overflow,
    OCS/residual checks, doorbell timeout, QMP table contents, DMA flush order,
    clock failure propagation, read-only mount argument, mount LBA or sector
    cache is broken.
"""
from __future__ import annotations

import copy
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BOARD = ROOT / "boards" / "raphael" / "board.toml"
MODULE_DIR = ROOT / "drivers" / "soc" / "sm8150" / "ufs"
BACKEND_HEADER = MODULE_DIR / "include" / "sm8150_ufs_backend.h"
BACKEND_SOURCE = MODULE_DIR / "src" / "sm8150_ufs_backend.c"
ROOT_SOURCE = MODULE_DIR / "src" / "sm8150_ufs_root.c"
XNU_GLUE_SOURCE = MODULE_DIR / "src" / "sm8150_ufs_xnu_glue.c"
ROOT_TEST = MODULE_DIR / "tests" / "test_ufs_xnu_glue.c"
BACKEND_TEST = MODULE_DIR / "tests" / "test_ufs_backend.c"
README = MODULE_DIR / "README.md"
MODULES = ROOT / "boards" / "raphael" / "modules.toml"
MANIFEST = ROOT / "kernel" / "subsystems" / "storage" / "manifest.toml"
PINS_LINUX = ROOT / "pins" / "linux-reference.toml"
PINS_XNU = ROOT / "pins" / "xnu.toml"
PATCH_DIR = ROOT / "kernel" / "patches" / "xnu-11215.81.4"
SERIES = PATCH_DIR / "series"
SETUP_HOOK = ROOT / "kernel" / "setup" / "10-stage-hfs-source.py"
CLOCK_DIR = ROOT / "drivers" / "soc" / "sm8150" / "clock-rpmh"

LOADER = importlib.machinery.SourceFileLoader(
    "raphael_check_storage_glue", str(ROOT / "tools" / "check")
)
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC is not None
check = importlib.util.module_from_spec(SPEC)
sys.modules[LOADER.name] = check
LOADER.exec_module(check)

MACRO_RE = re.compile(
    r"^#define[ \t]+([A-Z0-9_]+)[ \t]+(0x[0-9A-Fa-f]+|\d+)(?:u|ul|ull)?[ \t]*$",
    re.MULTILINE,
)
QMP_ARRAY_RE = re.compile(
    r"static const struct sm8150_ufs_qmp_entry "
    r"sm8150_ufs_(qmp_[a-z0-9_]+)\[\]\s*=\s*\{(.*?)\};",
    re.DOTALL,
)
QMP_ENTRY_RE = re.compile(r"\{\s*(0x[0-9A-Fa-f]+)u?\s*,\s*(0x[0-9A-Fa-f]+)u?\s*\}")


def _compiler() -> str | None:
    return shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")


def _macros(path: Path) -> dict[str, int]:
    return {name: int(value, 0) for name, value in MACRO_RE.findall(path.read_text(encoding="utf-8"))}


def _qmp_tables(path: Path) -> dict[str, list[tuple[int, int]]]:
    text = path.read_text(encoding="utf-8")
    tables: dict[str, list[tuple[int, int]]] = {}
    for name, body in QMP_ARRAY_RE.findall(text):
        tables[name] = [
            (int(offset, 16), int(value, 16))
            for offset, value in QMP_ENTRY_RE.findall(body)
        ]
    return tables


def _board_ufs() -> dict:
    return tomllib.loads(BOARD.read_text(encoding="utf-8"))["ufs"]


class UfsBackendBoardSyncTest(unittest.TestCase):
    def setUp(self) -> None:
        self.board = tomllib.loads(BOARD.read_text(encoding="utf-8"))
        self.ufs = self.board["ufs"]
        self.macros = _macros(BACKEND_HEADER)

    def test_board_schema_and_ufs_schema_valid(self) -> None:
        self.assertEqual(check.validate_board(ROOT), [])
        self.assertIn("ufs", self.board)
        self.assertIsInstance(self.ufs.get("sources"), dict)
        # Every scalar/table fact in [ufs] has a source in [ufs.sources].
        for key in self.ufs:
            if key == "sources":
                continue
            self.assertIn(key, self.ufs["sources"], f"missing [ufs.sources].{key}")

    def test_header_constants_match_board_toml(self) -> None:
        special = {
            "hw_version_major_shift": "SM8150_UFS_HW_MAJOR_SHIFT",
            "hw_version_major_mask": "SM8150_UFS_HW_MAJOR_MASK",
        }
        for key, value in self.ufs.items():
            if key == "sources" or key == "controller" or key == "phy":
                continue
            if key.startswith("qmp_") and isinstance(value, list):
                continue
            macro = special.get(key, f"SM8150_UFS_{key.upper()}")
            self.assertIn(macro, self.macros, f"missing header macro for [ufs].{key}: {macro}")
            if isinstance(value, int):
                expected = value
            else:
                expected = int(str(value), 16)
            self.assertEqual(
                self.macros[macro],
                expected,
                f"{macro} drifted from board.toml [ufs].{key}",
            )
        # Table counts match table lengths and C arrays.
        tables = _qmp_tables(BACKEND_HEADER)
        for board_key, header_key in (
            ("qmp_serdes", "qmp_serdes"),
            ("qmp_tx", "qmp_tx"),
            ("qmp_hs_g4_tx", "qmp_hs_g4_tx"),
            ("qmp_rx", "qmp_rx"),
            ("qmp_hs_g4_rx", "qmp_hs_g4_rx"),
            ("qmp_pcs", "qmp_pcs"),
            ("qmp_hs_g4_pcs", "qmp_hs_g4_pcs"),
        ):
            self.assertIn(header_key, tables, f"missing C table {header_key}")
            expected = [
                (int(entry["offset"], 16), int(entry["value"], 16))
                for entry in self.ufs[board_key]
            ]
            self.assertEqual(
                tables[header_key],
                expected,
                f"{header_key} C table drifted from board.toml [ufs].{board_key}",
            )
            count_macro = f"SM8150_UFS_{board_key.upper()}_COUNT"
            self.assertEqual(self.macros.get(count_macro), len(expected), count_macro)

    def test_pins_and_readme_citations_complete(self) -> None:
        pins = tomllib.loads(PINS_LINUX.read_text(encoding="utf-8"))
        mainline_paths = set(pins["mainline"]["paths"])
        readme = README.read_text(encoding="utf-8")
        header = BACKEND_HEADER.read_text(encoding="utf-8")
        glue = XNU_GLUE_SOURCE.read_text(encoding="utf-8")
        for key, ref in self.ufs["sources"].items():
            self.assertTrue(ref.startswith("linux:mainline:"), f"{key}: {ref}")
            match = check.LINUX_SOURCE_RE.fullmatch(ref)
            self.assertIsNotNone(match, f"{key}: bad source ref {ref}")
            assert match is not None
            _pin, rel, start, end = match.groups()
            self.assertIn(rel, mainline_paths, f"{key}: path not pinned: {rel}")
            citation = f"{rel}:{start}" + (f"-{end}" if end else "")
            self.assertIn(citation, readme, f"missing README source citation {citation}")
        for expected in (
            "include/scsi/scsi_proto.h:49",
            "include/scsi/scsi_proto.h:50",
            "include/scsi/scsi_proto.h:61",
            "drivers/scsi/sd.c:1154-1164",
            "drivers/scsi/sd.c:1230-1243",
            "drivers/scsi/sd.c:1371",
            "include/ufs/ufs.h:102-108",
            "include/ufs/ufshci.h",
            "drivers/ufs/core/ufshcd.c",
            "drivers/ufs/host/ufs-qcom.c",
            "drivers/phy/qualcomm/phy-qcom-qmp-ufs.c",
            "drivers/clk/qcom/reset.c",
            "sm8150.dtsi:2066-2068",
            "xiaomi-sm8150-common.dtsi:440-453",
        ):
            self.assertTrue(
                expected in header or expected in readme or expected in glue,
                f"missing citation {expected}",
            )
        self.assertIn("osfmk/arm64/machine_routines.c:1788-1794", glue)
        self.assertIn("osfmk/kern/clock.c:1632-1636", glue)
        for symbol in ("ml_io_map", "delay", "IOMallocContiguous", "flush_dcache64",
                       "raphael_xnu_mount_hfs_root", "raphael_kernel_mount_root",
                       "raphael_ufs_kernel_read_bytes",
                       "raphael_ufs_kernel_write_bytes",
                       "raphael_ufs_kernel_flush",
                       "sm8150_ufs_root_mount_read_write"):
            self.assertIn(symbol, glue)
        self.assertIn('#include "sm8150_ufs_backend.h"', glue)
        self.assertIn('#include "sm8150_ufs_root.h"', glue)
        self.assertIn("sd.c", readme)
        self.assertIn("hfs_vfsutils.c:3483-3545", readme)

    def test_ufs_validator_negative_cases(self) -> None:
        base = copy.deepcopy(self.board)

        def assert_error(mutator, needle: str) -> None:
            data = copy.deepcopy(base)
            mutator(data)
            errors = check.validate_board_data(data, ROOT)
            self.assertTrue(
                any(needle in error for error in errors),
                f"expected {needle!r} in {errors}",
            )

        assert_error(lambda d: d["ufs"]["sources"].pop("qmp_serdes"),
                     "missing source for qmp_serdes")
        assert_error(lambda d: d["ufs"].pop("qmp_tx"),
                     "[ufs].qmp_tx must be a non-empty list")
        assert_error(lambda d: d["ufs"].__setitem__("reg_hce", "0xzz"),
                     "[ufs].reg_hce must be a hex string")
        assert_error(lambda d: d["ufs"].__setitem__("hce_enable_delay_us", 0),
                     "[ufs].hce_enable_delay_us must be > 0")
        assert_error(lambda d: d["ufs"].__setitem__("max_transfer_req_slots", 40),
                     "max_transfer_req_slots exceeds")
        assert_error(lambda d: d["ufs"]["qmp_serdes"].append({"offset": "0x94", "value": "0x1"}),
                     "duplicate")
        assert_error(lambda d: d["ufs"]["qmp_pcs"][0].__setitem__("offset", "bad"),
                     "offset must be a hex string")
        assert_error(lambda d: d["ufs"]["qmp_pcs"][0].__setitem__("extra", "0x1"),
                     "unknown key")
        assert_error(lambda d: d["ufs"]["sources"].__setitem__(
            "phy", "linux:mainline:arch/arm64/boot/dts/qcom/not-pinned.dtsi:1"),
                     "Linux path not listed in pins")
        assert_error(lambda d: d["ufs"]["sources"].__setitem__("typo", "spec:docs/ARCHITECTURE.md#ufs"),
                     "does not name a field in [ufs]")
        assert_error(lambda d: d["ufs"].__setitem__("uic_timeout_ms", "500"),
                     "[ufs].uic_timeout_ms must be a non-negative integer")
        assert_error(lambda d: d["ufs"].__setitem__("qmp_pcs_offset", "0x100000000"),
                     "exceeds 32-bit range")

    def test_module_manifest_and_patch_wiring(self) -> None:
        module = json.loads((MODULE_DIR / "module.json").read_text(encoding="utf-8"))
        self.assertEqual(module["exports"], ["include/sm8150_ufs.h"])
        self.assertEqual(module["depends"], ["soc/sm8150/clock-rpmh"])
        for source in (
            "src/sm8150_ufs.c",
            "src/sm8150_ufs_backend.c",
            "src/sm8150_ufs_root.c",
            "src/sm8150_ufs_xnu_glue.c",
        ):
            self.assertIn(source, module["sources"])
        test_names = {entry["name"] for entry in module["tests"]}
        self.assertTrue(
            {"sm8150_ufs_host", "sm8150_ufs_backend_host", "sm8150_ufs_xnu_glue_host"}
            <= test_names
        )
        manifest = tomllib.loads(MANIFEST.read_text(encoding="utf-8"))
        self.assertIn("soc/sm8150/ufs", manifest["modules"])
        for test_rel in (
            "drivers/soc/sm8150/ufs/tests/test_ufs.c",
            "drivers/soc/sm8150/ufs/tests/test_ufs_backend.c",
            "drivers/soc/sm8150/ufs/tests/test_ufs_xnu_glue.c",
            "tests/test_ufs_driver.py",
            "tests/test_storage_glue.py",
        ):
            self.assertIn(test_rel, manifest["host_tests"])
        self.assertTrue(any("read-only" in limit.lower() for limit in manifest["limits"]))
        self.assertTrue(any("HFS+" in limit for limit in manifest["limits"]))
        self.assertTrue(any("write" in limit.lower() for limit in manifest["limits"]))
        self.assertIn("T-M2-05", manifest["next_action"])
        self.assertIn("T-M2-16", manifest["next_action"])
        modules = tomllib.loads(MODULES.read_text(encoding="utf-8"))["profiles"]
        for profile in ("daily", "debug", "recovery"):
            self.assertIn("soc/sm8150/ufs", modules[profile])
        self.assertEqual(check.validate_config_truth(ROOT), [])
        self.assertEqual(check.validate_board(ROOT), [])

        pins = tomllib.loads(PINS_XNU.read_text(encoding="utf-8"))
        hfs = pins["hfs"]
        self.assertEqual(hfs["version"], "hfs-677.81.4")
        self.assertEqual(hfs["tag"], "hfs-677.81.4")
        self.assertEqual(hfs["tag_object"], "44af7a40683bbb7de5f0b7863d396f954b847aa2")
        self.assertEqual(hfs["commit"], "0379993f52127474b11c487ab3f3d4785212b60a")
        self.assertEqual(
            hfs["tarball_sha256"],
            "570ed75dbf9cc4d3ab29906a3277a5650d77d82d836357056e6503460fb18926",
        )
        self.assertEqual(hfs["size"], 1800264)
        self.assertEqual(hfs["license"], "APSL-2.0")
        self.assertTrue(hfs["archive_url"].startswith("https://"))
        self.assertIn(hfs["commit"], hfs["archive_url"])
        self.assertTrue(SETUP_HOOK.is_file())
        self.assertTrue(os.access(SETUP_HOOK, os.X_OK))

        series = [
            line.strip()
            for line in SERIES.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertEqual(
            series,
            [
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
            ],
        )
        hfs_patch = PATCH_DIR / "core/0002-add-built-in-apple-oss-hfs-filesystem.patch"
        root_patch = PATCH_DIR / "core/0003-bind-read-only-ufs-root-to-hfs-mount.patch"
        rw_patch = PATCH_DIR / "core/0005-enable-read-write-hfs-root-with-flush-durability.patch"
        for patch in (hfs_patch, root_patch, rw_patch):
            self.assertTrue(patch.is_file())
            self.assertIn(
                "SPDX-License-Identifier: APSL-2.0",
                patch.with_name(patch.name + ".license").read_text(encoding="utf-8"),
            )
            self.assertNotIn("stage-", patch.read_text(encoding="utf-8").lower())
        hfs_text = hfs_patch.read_text(encoding="utf-8")
        self.assertIn("options\t\tRAPHAEL_HFS", hfs_text)
        self.assertIn("bsd/raphael_hfs/raphael_hfs_compat.h", hfs_text)
        self.assertIn("bsd/raphael_hfs/raphael_hfs_builtin.c", hfs_text)
        self.assertIn("raphael_hfs_register", hfs_text)
        self.assertIn("OSKextGetCurrentLoadTag", hfs_text)
        root_text = root_patch.read_text(encoding="utf-8")
        for marker in (
            "bsd/dev/raphael_ufs_root.c",
            "raphael_xnu_mount_hfs_root",
            "raphael_ufs_kernel_read_bytes",
            "raphael_kernel_mount_root",
            "FSIOC_KERNEL_ROOTAUTH",
            "IOSecureBSDRoot",
            "error = EROFS;",
            "DKIOCISWRITABLE",
            "B_READ",
            "bsd_init.c",
        ):
            self.assertIn(marker, root_text)
        self.assertNotIn("B_WRITE", root_text)
        rw_text = rw_patch.read_text(encoding="utf-8")
        for marker in (
            "raphael_ufs_kernel_write_bytes",
            "raphael_ufs_kernel_flush",
            "raphael_ufs_open",
            "FWRITE",
            "DKIOCISWRITABLE",
            "DKIOCSYNCHRONIZE",
            "DKIOCUNMAP",
            "raphael_xnu_root_mount_rw",
            "MNT_RDONLY",
            "vfs_subr.c",
            "raphael_ufs_kernel_flush() == 0 ? 0 : EIO",
            "raphael_root_writable = 0;",
        ):
            self.assertIn(marker, rw_text)
        self.assertNotIn("stage-", rw_text.lower())
        self.assertNotIn("B_WRITE", rw_text)
        self.assertIn("hfs_vfsutils.c:3483-3545", (PINS_XNU.read_text(encoding="utf-8")))
        # Apple HFS sources are staged by kernel/setup, never committed.
        for forbidden in ("hfs_vfsops.c", "hfs_vnops.c", "hfs_catalog.c", "hfs_iokit.h"):
            matches = [
                path
                for path in ROOT.rglob(forbidden)
                if ".git" not in path.parts
                and "worktree" not in path.parts
                and "artifacts" not in path.parts
                and "research" not in path.parts
            ]
            self.assertEqual(matches, [], f"HFS source must not be copied into repo: {matches}")


class HfsSetupHookTest(unittest.TestCase):
    COMMIT = "b" * 40
    REQUIRED = {
        "APPLE_LICENSE": b"APPLE PUBLIC SOURCE LICENSE\n",
        "core/hfs.h": b"#ifndef HFS_TEST_H\n#endif\n",
        "core/hfs_vfsops.c": b"int hfs_vfsops_stub(void) { return 0; }\n",
        "core/hfs_vnops.c": b"int hfs_vnops_stub(void) { return 0; }\n",
        "core/hfs_vfsutils.c": b"int hfs_vfsutils_stub(void) { return 0; }\n",
        "core/hfs_catalog.c": b"int hfs_catalog_stub(void) { return 0; }\n",
        "core/MacOSStubs.c": b"int hfs_macos_stubs(void) { return 0; }\n",
        "core/BTree.c": b"int hfs_btree_stub(void) { return 0; }\n",
        "hfs_encodings/hfs_encodings.c": b"int hfs_encodings_stub(void) { return 0; }\n",
        "hfs_encodings/hfs_encodinghint.c": b"int hfs_encodinghint_stub(void) { return 0; }\n",
        "hfs_encodings/hfs_encodings.h": b"#ifndef HFS_ENC_TEST_H\n#endif\n",
        "core/kext-config.h": (
            b"#ifndef _hfs_config_\n#define _hfs_config_\n"
            b"#include <TargetConditionals.h>\n"
            b"#define HFS_COMPRESSION 1\n#define FIFO 1\n"
            b"#if (TARGET_OS_IPHONE && !TARGET_OS_SIMULATOR)\n"
            b"#define QUOTA 0\n#define CONFIG_PROTECT 1\n#define CONFIG_SECLUDED_RENAME 1\n"
            b"#else\n#define QUOTA 1\n#define NAMEDSTREAMS 1\n"
            b"#define CONFIG_HFS_DIRLINK 1\n#define CONFIG_SEARCHFS 1\n#endif\n#endif\n"
        ),
        "core/hfs_iokit.h": (
            b"#ifndef hfs_iokit_h\n#define hfs_iokit_h\n"
            b"#include <sys/cdefs.h>\n"
            b"#include <AppleKeyStore/AppleKeyStoreFSServices.h>\n"
            b"__BEGIN_DECLS\n"
            b"int hfs_is_ejectable(const char *cdev_name);\n"
            b"void hfs_iterate_media_with_content(const char *content_uuid_cstring,\n"
            b"\tint (*func)(const char *bsd_name, const char *uuid_str, void *arg),\n"
            b"\tvoid *arg);\n"
            b"kern_return_t hfs_get_platform_serial_number(char *serial_number_str,\n"
            b"\t\t\t\t\t\t\t uint32_t len);\n"
            b"int hfs_unwrap_key(aks_cred_t access, const aks_wrapped_key_t wrapped_key_in,\n"
            b"\t\t\t\t   aks_raw_key_t key_out);\n"
            b"int hfs_rewrap_key(aks_cred_t access, cp_key_class_t dp_class,\n"
            b"\t\t\t\t   const aks_wrapped_key_t wrapped_key_in,\n"
            b"\t\t\t\t   aks_wrapped_key_t wrapped_key_out);\n"
            b"int hfs_new_key(aks_cred_t access, cp_key_class_t dp_class,\n"
            b"\t\t\t\taks_raw_key_t key_out, aks_wrapped_key_t wrapped_key_out);\n"
            b"int hfs_backup_key(aks_cred_t access, const aks_wrapped_key_t wrapped_key_in,\n"
            b"\t\t\t\t   aks_wrapped_key_t wrapped_key_out);\n"
            b"__END_DECLS\n#endif /* hfs_iokit_h */\n"
        ),
    }

    def _make_tar(self, path: Path, members: dict[str, bytes], extra: str | None = None) -> None:
        top = f"hfs-{self.COMMIT}"
        with tarfile.open(path, "w:gz") as archive:
            for rel, data in members.items():
                info = tarfile.TarInfo(f"{top}/{rel}")
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
            if extra is not None:
                payload = b"escaped\n"
                info = tarfile.TarInfo(f"{top}/{extra}")
                info.size = len(payload)
                archive.addfile(info, io.BytesIO(payload))

    def _fixture(self, tmp: Path, tar_path: Path, sha: str | None = None):
        root = tmp / "repo"
        tree = tmp / "xnu"
        (root / "pins").mkdir(parents=True)
        (tree / ".git" / "info").mkdir(parents=True)
        (tree / ".git" / "info" / "exclude").write_text("# existing\n", encoding="utf-8")
        size = tar_path.stat().st_size
        digest = sha or hashlib.sha256(tar_path.read_bytes()).hexdigest()
        (root / "pins" / "xnu.toml").write_text(
            "schema_version = 1\n[hfs]\n"
            f'commit = "{self.COMMIT}"\n'
            'archive_url = "https://example.invalid/hfs/'
            f'{self.COMMIT}.tar.gz"\n'
            f'tarball_sha256 = "{digest}"\n'
            f"size = {size}\n",
            encoding="utf-8",
        )
        return root, tree

    def _run(self, root: Path, tree: Path, env_tar: Path) -> subprocess.CompletedProcess:
        env = os.environ.copy()
        env["RAPHAEL_HFS_TARBALL"] = str(env_tar)
        return subprocess.run(
            [str(SETUP_HOOK), str(root), str(tree)],
            capture_output=True,
            text=True,
            env=env,
        )

    def test_stages_transforms_and_verifies_deterministically(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            tar_path = tmp / "hfs.tar.gz"
            self._make_tar(tar_path, self.REQUIRED)
            root, tree = self._fixture(tmp, tar_path)
            result = self._run(root, tree, tar_path)
            self.assertEqual(result.returncode, 0, result.stderr)
            stage = tree / "bsd" / "raphael_hfs"
            self.assertTrue((stage / "core" / "hfs_vfsops.c").is_file())
            self.assertTrue((stage / "hfs_encodings" / "hfs_encodings.c").is_file())
            self.assertEqual(
                (stage / "APPLE_LICENSE").read_bytes(), self.REQUIRED["APPLE_LICENSE"]
            )
            kext_config = (stage / "core" / "kext-config.h").read_text(encoding="utf-8")
            self.assertIn("#include <TargetConditionals.h>", kext_config)
            target_cond = (stage / "core" / "TargetConditionals.h").read_text(
                encoding="utf-8"
            )
            self.assertIn("#define TARGET_OS_OSX 1", target_cond)
            self.assertIn("#define TARGET_OS_IPHONE 0", target_cond)
            self.assertIn("#ifndef __TARGETCONDITIONALS__", target_cond)
            iokit = (stage / "core" / "hfs_iokit.h").read_text(encoding="utf-8")
            self.assertNotIn("<AppleKeyStore/", iokit)
            self.assertNotIn("aks_cred_t", iokit)
            for removed in (
                "hfs_unwrap_key",
                "hfs_rewrap_key",
                "hfs_new_key",
                "hfs_backup_key",
            ):
                self.assertNotIn(f"int {removed}(", iokit)
            for kept in (
                "hfs_is_ejectable",
                "hfs_iterate_media_with_content",
                "hfs_get_platform_serial_number",
            ):
                self.assertIn(kept, iokit)
            exclude = (tree / ".git" / "info" / "exclude").read_text(encoding="utf-8")
            for line in (
                "/bsd/raphael_hfs/core/",
                "/bsd/raphael_hfs/hfs_encodings/",
                "/bsd/raphael_hfs/APPLE_LICENSE",
            ):
                self.assertIn(line, exclude)
            snapshot = {
                p.relative_to(stage).as_posix(): p.read_bytes()
                for p in stage.rglob("*") if p.is_file()
            }
            result2 = self._run(root, tree, tar_path)
            self.assertEqual(result2.returncode, 0, result2.stderr)
            snapshot2 = {
                p.relative_to(stage).as_posix(): p.read_bytes()
                for p in stage.rglob("*") if p.is_file()
            }
            self.assertEqual(snapshot, snapshot2)

    def test_bad_hash_traversal_and_missing_members_fail_closed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_name:
            tmp = Path(tmp_name)
            tar_path = tmp / "hfs.tar.gz"
            self._make_tar(tar_path, self.REQUIRED)
            root, tree = self._fixture(tmp, tar_path, sha="0" * 64)
            result = self._run(root, tree, tar_path)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("sha256 mismatch", result.stderr)
            self.assertFalse((tree / "bsd" / "raphael_hfs" / "core").exists())

            # Path traversal member is rejected even with a valid archive hash.
            traversal = tmp / "traversal.tar.gz"
            self._make_tar(traversal, self.REQUIRED, extra="../escaped.h")
            root_t, tree_t = self._fixture(tmp / "t", traversal)
            result = self._run(root_t, tree_t, traversal)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("unsafe tarball member path", result.stderr)
            self.assertFalse((tmp / "t" / "xnu" / "escaped.h").exists())

            missing = tmp / "missing.tar.gz"
            self._make_tar(missing, {"APPLE_LICENSE": b"license\n"})
            root_m, tree_m = self._fixture(tmp / "m", missing)
            result = self._run(root_m, tree_m, missing)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("missing required HFS source member", result.stderr)

            # A source layout that no longer has the key wrappers fails closed.
            bad_iokit = dict(self.REQUIRED)
            bad_iokit["core/hfs_iokit.h"] = b"#include <sys/cdefs.h>\n"
            bad_tar = tmp / "bad_iokit.tar.gz"
            self._make_tar(bad_tar, bad_iokit)
            root_b, tree_b = self._fixture(tmp / "b", bad_tar)
            result = self._run(root_b, tree_b, bad_tar)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("AppleKeyStore include", result.stderr)



class StorageGlueHostMutationTest(unittest.TestCase):
    def _run_target(self, module_dir: Path, target: str) -> subprocess.CompletedProcess:
        compiler = _compiler()
        assert compiler is not None
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / target
            if target == "backend":
                cmd = [
                    compiler, "-std=c11", "-Wall", "-Wextra", "-Werror", "-O2",
                    f"-I{module_dir / 'include'}",
                    str(module_dir / "tests" / "test_ufs_backend.c"),
                    str(module_dir / "src" / "sm8150_ufs_backend.c"),
                    "-o", str(output),
                ]
            else:
                cmd = [
                    compiler, "-std=c11", "-Wall", "-Wextra", "-Werror", "-O2",
                    f"-I{module_dir / 'include'}",
                    f"-I{CLOCK_DIR / 'include'}",
                    str(module_dir / "tests" / "test_ufs_xnu_glue.c"),
                    str(module_dir / "src" / "sm8150_ufs_root.c"),
                    str(module_dir / "src" / "sm8150_ufs_backend.c"),
                    str(module_dir / "src" / "sm8150_ufs.c"),
                    str(CLOCK_DIR / "src" / "sm8150_clock_rpmh.c"),
                    "-o", str(output),
                ]
            built = subprocess.run(cmd, capture_output=True, text=True)
            if built.returncode != 0:
                return built
            return subprocess.run([str(output)], capture_output=True, text=True)

    def _assert_baseline(self, target: str) -> None:
        if _compiler() is None:
            self.skipTest("no host C compiler available")
        result = self._run_target(MODULE_DIR, target)
        self.assertEqual(
            result.returncode, 0,
            msg=f"baseline {target} host test failed:\n{result.stderr}",
        )
        self.assertIn("all checks passed", result.stdout)

    def _assert_mutation_fails(
        self, target: str, rel: str, old: str, new: str, defect: str
    ) -> None:
        if _compiler() is None:
            self.skipTest("no host C compiler available")
        with tempfile.TemporaryDirectory() as tmp:
            module = Path(tmp) / "ufs"
            shutil.copytree(MODULE_DIR, module)
            path = module / rel
            text = path.read_text(encoding="utf-8")
            self.assertIn(old, text, msg=f"mutation anchor missing in {rel}: {defect}")
            self.assertEqual(text.count(old), 1, msg=f"mutation anchor not unique: {defect}")
            path.write_text(text.replace(old, new, 1), encoding="utf-8")
            result = self._run_target(module, target)
            self.assertNotEqual(result.returncode, 0, msg=f"must fail when {defect}")
            self.assertIn("FAIL:", result.stderr, msg=f"must fail with host check when {defect}")

    def test_baseline_backend_and_root_host_tests_pass(self) -> None:
        self._assert_baseline("backend")
        self._assert_baseline("root")

    def test_backend_mutations_fail(self) -> None:
        self._assert_mutation_fails(
            "backend", "src/sm8150_ufs_backend.c",
            "    if (state->writable == 0u) {\n"
            "        return SM8150_UFS_BACKEND_ERR_WRITE_PROTECTED;\n"
            "    }\n"
            "    if (sector_count == 0u || buffer == NULL) {",
            "    if (0) {\n"
            "        return SM8150_UFS_BACKEND_ERR_WRITE_PROTECTED;\n"
            "    }\n"
            "    if (sector_count == 0u || buffer == NULL) {",
            "the backend write lock returns success",
        )
        self._assert_mutation_fails(
            "backend", "src/sm8150_ufs_backend.c",
            "    if (lba > UINT32_MAX ||\n"
            "        (uint64_t)sector_count - 1u > UINT32_MAX - lba) {\n"
            "        return SM8150_UFS_BACKEND_ERR_OUT_OF_RANGE;\n"
            "    }\n"
            "    if ((uint64_t)sector_count > SIZE_MAX / SM8150_UFS_SECTOR_SIZE ||\n"
            "        buffer_size < (size_t)sector_count * SM8150_UFS_SECTOR_SIZE) {\n"
            "        return SM8150_UFS_BACKEND_ERR_BUFFER_TOO_SMALL;\n"
            "    }\n"
            "    bounce = (uint8_t *)state->dma_va + SM8150_UFS_DMA_BOUNCE_OFFSET;",
            "    if (lba > UINT32_MAX) {\n"
            "        return SM8150_UFS_BACKEND_ERR_OUT_OF_RANGE;\n"
            "    }\n"
            "    if ((uint64_t)sector_count > SIZE_MAX / SM8150_UFS_SECTOR_SIZE ||\n"
            "        buffer_size < (size_t)sector_count * SM8150_UFS_SECTOR_SIZE) {\n"
            "        return SM8150_UFS_BACKEND_ERR_BUFFER_TOO_SMALL;\n"
            "    }\n"
            "    bounce = (uint8_t *)state->dma_va + SM8150_UFS_DMA_BOUNCE_OFFSET;",
            "read LBA+count 32-bit overflow validation is removed",
        )
        self._assert_mutation_fails(
            "backend", "src/sm8150_ufs_backend.c",
            "    if (lba > UINT32_MAX ||\n"
            "        (uint64_t)sector_count - 1u > UINT32_MAX - lba) {\n"
            "        return SM8150_UFS_BACKEND_ERR_OUT_OF_RANGE;\n"
            "    }\n"
            "    if ((uint64_t)sector_count > SIZE_MAX / SM8150_UFS_SECTOR_SIZE ||\n"
            "        buffer_size < (size_t)sector_count * SM8150_UFS_SECTOR_SIZE) {\n"
            "        return SM8150_UFS_BACKEND_ERR_BUFFER_TOO_SMALL;\n"
            "    }\n"
            "    while (done < sector_count) {",
            "    if (lba > UINT32_MAX) {\n"
            "        return SM8150_UFS_BACKEND_ERR_OUT_OF_RANGE;\n"
            "    }\n"
            "    if ((uint64_t)sector_count > SIZE_MAX / SM8150_UFS_SECTOR_SIZE ||\n"
            "        buffer_size < (size_t)sector_count * SM8150_UFS_SECTOR_SIZE) {\n"
            "        return SM8150_UFS_BACKEND_ERR_BUFFER_TOO_SMALL;\n"
            "    }\n"
            "    while (done < sector_count) {",
            "write LBA+count 32-bit overflow validation is removed",
        )
        self._assert_mutation_fails(
            "backend", "src/sm8150_ufs_backend.c",
            "    if (ocs != SM8150_UFS_OCS_SUCCESS ||\n"
            "        rsp_upiu[0] != SM8150_UFS_UPIU_TRANSACTION_RESPONSE ||\n"
            "        rsp_upiu[6] != 0u || rsp_upiu[7] != 0u) {",
            "    if (0 ||\n"
            "        rsp_upiu[0] != SM8150_UFS_UPIU_TRANSACTION_RESPONSE ||\n"
            "        rsp_upiu[6] != 0u || rsp_upiu[7] != 0u) {",
            "non-zero OCS is accepted as success",
        )
        self._assert_mutation_fails(
            "backend", "src/sm8150_ufs_backend.c",
            "        if (residual != 0u) {\n"
            "            return SM8150_UFS_BACKEND_ERR_TRANSPORT;\n"
            "        }",
            "        if (residual != 0u) {\n"
            "            (void)residual;\n"
            "        }",
            "non-zero residual transfer count is ignored",
        )
        self._assert_mutation_fails(
            "backend", "src/sm8150_ufs_backend.c",
            "    return SM8150_UFS_BACKEND_ERR_TIMEOUT;\n}\n\n"
            "static enum sm8150_ufs_backend_status ufs_read_chunk(",
            "    return SM8150_UFS_BACKEND_OK;\n}\n\n"
            "static enum sm8150_ufs_backend_status ufs_read_chunk(",
            "doorbell timeout is swallowed",
        )
        self._assert_mutation_fails(
            "backend", "include/sm8150_ufs_backend.h",
            "{ 0x094u, 0xd9u }, { 0x158u, 0x11u },",
            "{ 0x094u, 0xdbu }, { 0x158u, 0x11u },",
            "QMP serdes table value drifts from pinned Linux",
        )
        self._assert_mutation_fails(
            "backend", "src/sm8150_ufs_backend.c",
            "    /* PRDT entry: 64-bit address, reserved, 0-based byte count. */\n"
            "    ufs_put_le64(prdt + 0u, bounce_pa);\n"
            "    ufs_put_le32(prdt + 8u, 0u);\n"
            "    ufs_put_le32(prdt + 12u, bytes - 1u);\n\n"
            "    UFS_COMPILER_BARRIER();\n"
            "    if (state->hw.dma_flush(state->hw.ctx, state->dma_pa,\n"
            "                            SM8150_UFS_DMA_UTRL_OFFSET +\n"
            "                                SM8150_UFS_DMA_UCD_OFFSET + 0x1000u) != 0) {\n"
            "        return SM8150_UFS_BACKEND_ERR_DMA;\n"
            "    }\n"
            "    if (state->hw.dma_flush(state->hw.ctx, bounce_pa, bytes) != 0) {\n"
            "        return SM8150_UFS_BACKEND_ERR_DMA;\n"
            "    }",
            "    /* PRDT entry: 64-bit address, reserved, 0-based byte count. */\n"
            "    ufs_put_le64(prdt + 0u, bounce_pa);\n"
            "    ufs_put_le32(prdt + 8u, 0u);\n"
            "    ufs_put_le32(prdt + 12u, bytes - 1u);\n\n"
            "    UFS_COMPILER_BARRIER();\n"
            "    if (state->hw.dma_flush(state->hw.ctx, state->dma_pa,\n"
            "                            SM8150_UFS_DMA_UTRL_OFFSET +\n"
            "                                SM8150_UFS_DMA_UCD_OFFSET + 0x1000u) != 0) {\n"
            "        return SM8150_UFS_BACKEND_ERR_DMA;\n"
            "    }\n"
            "    if (0 != 0) {\n"
            "        return SM8150_UFS_BACKEND_ERR_DMA;\n"
            "    }",
            "read bounce buffer is not flushed before the doorbell",
        )
        self._assert_mutation_fails(
            "backend", "src/sm8150_ufs_backend.c",
            "    ufs_put_le16(utrd + 30u,\n"
            "                 (uint16_t)(SM8150_UFS_UCD_PRDT_OFFSET / 4u));\n"
            "    ufs_put_le64(prdt + 0u, bounce_pa);\n"
            "    ufs_put_le32(prdt + 8u, 0u);\n"
            "    ufs_put_le32(prdt + 12u, bytes - 1u);\n\n"
            "    UFS_COMPILER_BARRIER();\n"
            "    if (state->hw.dma_flush(state->hw.ctx, state->dma_pa,\n"
            "                            SM8150_UFS_DMA_UTRL_OFFSET +\n"
            "                                SM8150_UFS_DMA_UCD_OFFSET + 0x1000u) != 0) {\n"
            "        return SM8150_UFS_BACKEND_ERR_DMA;\n"
            "    }\n"
            "    if (state->hw.dma_flush(state->hw.ctx, bounce_pa, bytes) != 0) {\n"
            "        return SM8150_UFS_BACKEND_ERR_DMA;\n"
            "    }",
            "    ufs_put_le16(utrd + 30u,\n"
            "                 (uint16_t)(SM8150_UFS_UCD_PRDT_OFFSET / 4u));\n"
            "    ufs_put_le64(prdt + 0u, bounce_pa);\n"
            "    ufs_put_le32(prdt + 8u, 0u);\n"
            "    ufs_put_le32(prdt + 12u, bytes - 1u);\n\n"
            "    UFS_COMPILER_BARRIER();\n"
            "    if (state->hw.dma_flush(state->hw.ctx, state->dma_pa,\n"
            "                            SM8150_UFS_DMA_UTRL_OFFSET +\n"
            "                                SM8150_UFS_DMA_UCD_OFFSET + 0x1000u) != 0) {\n"
            "        return SM8150_UFS_BACKEND_ERR_DMA;\n"
            "    }\n"
            "    if (0 != 0) {\n"
            "        return SM8150_UFS_BACKEND_ERR_DMA;\n"
            "    }",
            "write bounce buffer is not flushed before the doorbell",
        )
        self._assert_mutation_fails(
            "backend", "src/sm8150_ufs_backend.c",
            "    cmd_upiu[16] = SM8150_UFS_SCSI_WRITE_10_OPCODE;\n"
            "    cmd_upiu[17] = 0u;",
            "    cmd_upiu[16] = SM8150_UFS_SCSI_READ_10_OPCODE;\n"
            "    cmd_upiu[17] = 0u;",
            "WRITE(10) uses the wrong SCSI opcode",
        )
        self._assert_mutation_fails(
            "backend", "src/sm8150_ufs_backend.c",
            "    cmd_upiu[1] = SM8150_UFS_UPIU_FLAGS_WRITE;",
            "    cmd_upiu[1] = SM8150_UFS_UPIU_FLAGS_NONE;",
            "WRITE(10) UPIU flags are not WRITE",
        )
        self._assert_mutation_fails(
            "backend", "src/sm8150_ufs_backend.c",
            "    ufs_put_le32(utrd + 0u,\n"
            "                 (1u << 28) | (SM8150_UFS_UTP_HOST_TO_DEVICE << 25));",
            "    ufs_put_le32(utrd + 0u,\n"
            "                 (1u << 28) | (SM8150_UFS_UTP_DEVICE_TO_HOST << 25));",
            "WRITE(10) UTRD data direction is not HOST_TO_DEVICE",
        )
        self._assert_mutation_fails(
            "backend", "src/sm8150_ufs_backend.c",
            "    ufs_copy_bytes(bounce, buffer, bytes);",
            "    ufs_copy_bytes(bounce, buffer, 0u);",
            "WRITE(10) payload is not copied into the bounce buffer",
        )
        self._assert_mutation_fails(
            "backend", "src/sm8150_ufs_backend.c",
            "    cmd_upiu[16] = SM8150_UFS_SCSI_SYNCHRONIZE_CACHE_OPCODE;",
            "    cmd_upiu[16] = 0x36u;",
            "flush uses the wrong SCSI opcode",
        )
        self._assert_mutation_fails(
            "backend", "src/sm8150_ufs_backend.c",
            "    ufs_put_le32(utrd + 0u,\n"
            "                 (1u << 28) | (SM8150_UFS_UTP_NO_DATA_TRANSFER << 25));",
            "    ufs_put_le32(utrd + 0u,\n"
            "                 (1u << 28) | (SM8150_UFS_UTP_HOST_TO_DEVICE << 25));",
            "flush UTRD data direction is not NO_DATA_TRANSFER",
        )
        self._assert_mutation_fails(
            "backend", "src/sm8150_ufs_backend.c",
            "    ufs_put_le16(utrd + 28u, 0u);\n"
            "    ufs_put_le16(utrd + 30u, 0u);",
            "    ufs_put_le16(utrd + 28u, 1u);\n"
            "    ufs_put_le16(utrd + 30u, 0u);",
            "flush advertises a PRDT entry despite no data",
        )
        self._assert_mutation_fails(
            "backend", "src/sm8150_ufs_backend.c",
            "    status = ufs_flush_chunk(state);\n"
            "    if (status != SM8150_UFS_BACKEND_OK) {\n"
            "        return status;\n"
            "    }",
            "    status = ufs_flush_chunk(state);\n"
            "    if (status != SM8150_UFS_BACKEND_OK) {\n"
            "        return SM8150_UFS_BACKEND_OK;\n"
            "    }",
            "flush failure is swallowed",
        )

    def test_root_glue_mutations_fail(self) -> None:
        self._assert_mutation_fails(
            "root", "src/sm8150_ufs_root.c",
            "    if (sm8150_ufs_prepare_clocks() != SM8150_UFS_OK) {\n"
            "        return 2;\n"
            "    }",
            "    if (sm8150_ufs_prepare_clocks() != SM8150_UFS_OK) {\n"
            "        return 0;\n"
            "    }",
            "clock preparation failure is swallowed",
        )
        self._assert_mutation_fails(
            "root", "src/sm8150_ufs_root.c",
            "    return root_state.ops.mount_hfs_root(\n"
            "               root_state.ops.ctx, mount->lba_start, mount->lba_end,\n"
            "               mount->sector_size, expect_read_only) == 0",
            "    return root_state.ops.mount_hfs_root(\n"
            "               root_state.ops.ctx, mount->lba_start, mount->lba_end,\n"
            "               mount->sector_size, 0) == 0",
            "the read-only HFS+ mount callback is not read-only",
        )
        self._assert_mutation_fails(
            "root", "src/sm8150_ufs_root.c",
            "    return root_state.ops.mount_hfs_root(\n"
            "               root_state.ops.ctx, mount->lba_start, mount->lba_end,\n"
            "               mount->sector_size, expect_read_only) == 0",
            "    return root_state.ops.mount_hfs_root(\n"
            "               root_state.ops.ctx, mount->lba_start, mount->lba_end,\n"
            "               mount->sector_size, 1) == 0",
            "the read-write HFS+ mount callback is forced read-only",
        )
        self._assert_mutation_fails(
            "root", "src/sm8150_ufs_root.c",
            "int sm8150_ufs_root_mount_read_write(const struct sm8150_ufs_root_ops *ops)\n"
            "{\n"
            "    return root_mount_internal(ops, true);\n"
            "}",
            "int sm8150_ufs_root_mount_read_write(const struct sm8150_ufs_root_ops *ops)\n"
            "{\n"
            "    return root_mount_internal(ops, false);\n"
            "}",
            "read-write mount entry point mounts read-only",
        )
        self._assert_mutation_fails(
            "root", "src/sm8150_ufs_root.c",
            "        uint32_t chunk = SM8150_UFS_SECTOR_SIZE - skip;\n"
            "        uint64_t absolute_lba = geometry->root_lba_start + sector;\n"
            "        enum sm8150_ufs_status status;\n\n"
            "        if (chunk > byte_count - done) {",
            "        uint32_t chunk = SM8150_UFS_SECTOR_SIZE - skip;\n"
            "        uint64_t absolute_lba = geometry->root_lba_start + sector + 1u;\n"
            "        enum sm8150_ufs_status status;\n\n"
            "        if (chunk > byte_count - done) {",
            "root byte reads address the wrong absolute LBA",
        )
        self._assert_mutation_fails(
            "root", "src/sm8150_ufs_root.c",
            "        if (root_state.cache_valid == 0u ||\n"
            "            root_state.cache_lba != absolute_lba) {\n"
            "            status = sm8150_ufs_read_root_sectors(\n"
            "                absolute_lba, 1u, root_state.sector_cache,\n"
            "                sizeof(root_state.sector_cache));\n"
            "            if (status != SM8150_UFS_OK) {\n"
            "                return (int)status;\n"
            "            }\n"
            "            root_state.cache_lba = absolute_lba;\n"
            "            root_state.cache_valid = 1u;\n"
            "        }",
            "        if (1) {\n"
            "            status = sm8150_ufs_read_root_sectors(\n"
            "                absolute_lba, 1u, root_state.sector_cache,\n"
            "                sizeof(root_state.sector_cache));\n"
            "            if (status != SM8150_UFS_OK) {\n"
            "                return (int)status;\n"
            "            }\n"
            "            root_state.cache_lba = absolute_lba;\n"
            "            root_state.cache_valid = 1u;\n"
            "        }",
            "the root read sector cache is bypassed on every slice",
        )
        self._assert_mutation_fails(
            "root", "src/sm8150_ufs_root.c",
            "        uint32_t chunk = SM8150_UFS_SECTOR_SIZE - skip;\n"
            "        uint64_t absolute_lba = geometry->root_lba_start + sector;\n"
            "        enum sm8150_ufs_status status;\n"
            "        uint32_t index;",
            "        uint32_t chunk = SM8150_UFS_SECTOR_SIZE - skip;\n"
            "        uint64_t absolute_lba = geometry->root_lba_start + sector + 1u;\n"
            "        enum sm8150_ufs_status status;\n"
            "        uint32_t index;",
            "root byte writes address the wrong absolute LBA",
        )
        self._assert_mutation_fails(
            "root", "src/sm8150_ufs_root.c",
            "        if (skip != 0u || chunk != SM8150_UFS_SECTOR_SIZE) {\n"
            "            if (root_state.cache_valid == 0u ||\n"
            "                root_state.cache_lba != absolute_lba) {\n"
            "                status = sm8150_ufs_read_root_sectors(\n"
            "                    absolute_lba, 1u, root_state.sector_cache,\n"
            "                    sizeof(root_state.sector_cache));\n"
            "                if (status != SM8150_UFS_OK) {\n"
            "                    root_state.cache_valid = 0u;\n"
            "                    return (int)status;\n"
            "                }\n"
            "                root_state.cache_lba = absolute_lba;\n"
            "                root_state.cache_valid = 1u;\n"
            "            }\n"
            "        } else {",
            "        if (0) {\n"
            "            if (root_state.cache_valid == 0u ||\n"
            "                root_state.cache_lba != absolute_lba) {\n"
            "                status = sm8150_ufs_read_root_sectors(\n"
            "                    absolute_lba, 1u, root_state.sector_cache,\n"
            "                    sizeof(root_state.sector_cache));\n"
            "                if (status != SM8150_UFS_OK) {\n"
            "                    root_state.cache_valid = 0u;\n"
            "                    return (int)status;\n"
            "                }\n"
            "                root_state.cache_lba = absolute_lba;\n"
            "                root_state.cache_valid = 1u;\n"
            "            }\n"
            "        } else {",
            "root partial-sector writes skip read-modify-write",
        )
        self._assert_mutation_fails(
            "root", "src/sm8150_ufs_root.c",
            "    if ((byte_offset % SM8150_UFS_LOGICAL_BLOCK_SIZE) != 0u ||\n"
            "        (byte_count % SM8150_UFS_LOGICAL_BLOCK_SIZE) != 0u) {\n"
            "        return (int)SM8150_UFS_ERR_UNALIGNED;\n"
            "    }",
            "    if (0) {\n"
            "        return (int)SM8150_UFS_ERR_UNALIGNED;\n"
            "    }",
            "root byte writes accept misaligned ranges",
        )
        self._assert_mutation_fails(
            "root", "src/sm8150_ufs_root.c",
            "        status = sm8150_ufs_write_root_sectors(\n"
            "            absolute_lba, 1u, root_state.sector_cache,\n"
            "            sizeof(root_state.sector_cache));\n"
            "        if (status != SM8150_UFS_OK) {\n"
            "            root_state.cache_valid = 0u;\n"
            "            return (int)status;\n"
            "        }",
            "        status = sm8150_ufs_write_root_sectors(\n"
            "            absolute_lba, 1u, root_state.sector_cache,\n"
            "            sizeof(root_state.sector_cache));\n"
            "        if (status != SM8150_UFS_OK) {\n"
            "            return (int)status;\n"
            "        }",
            "failed root write leaves a stale sector cache",
        )
        self._assert_mutation_fails(
            "root", "src/sm8150_ufs_root.c",
            "    if (status != SM8150_UFS_OK) {\n"
            "        root_reset_state();\n"
            "        return 4;\n"
            "    }\n"
            "    root_state.initialized = 1u;",
            "    if (status != SM8150_UFS_OK) {\n"
            "        root_reset_state();\n"
            "        return 0;\n"
            "    }\n"
            "    root_state.initialized = 1u;",
            "mount failure rollback returns success",
        )
        self._assert_mutation_fails(
            "root", "src/sm8150_ufs_root.c",
            "    return (int)sm8150_ufs_flush();",
            "    return 0;",
            "root flush failure is swallowed",
        )
        self._assert_mutation_fails(
            "root", "src/sm8150_ufs_root.c",
            "    if (root_state.write_mode == 0u) {\n"
            "        return (int)SM8150_UFS_ERR_WRITE_PROTECTED;\n"
            "    }\n"
            "    return (int)sm8150_ufs_flush();",
            "    if (root_state.write_mode == 0u) {\n"
            "        return 0;\n"
            "    }\n"
            "    return (int)sm8150_ufs_flush();",
            "root flush is allowed on a read-only mount",
        )

if __name__ == "__main__":
    unittest.main()
