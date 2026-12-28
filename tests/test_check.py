"""Host tests for tools/check static rules."""
from __future__ import annotations

import importlib.machinery
import importlib.util
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOADER = importlib.machinery.SourceFileLoader("raphael_check", str(ROOT / "tools" / "check"))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC is not None
check = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(check)


class PathRulesTest(unittest.TestCase):
    def test_allows_placeholders(self) -> None:
        self.assertEqual(check.check_path("inputs/.gitkeep"), [])
        self.assertEqual(check.check_path("artifacts/.gitkeep"), [])
        self.assertEqual(check.check_path("tools/check"), [])

    def test_rejects_private_inputs_and_artifacts(self) -> None:
        self.assertTrue(check.check_path("inputs/iphone.ipsw"))
        self.assertTrue(check.check_path("artifacts/boot.img"))
        self.assertTrue(check.check_path("boards/raphael/device.lock.toml"))
        self.assertTrue(check.check_path("boards/raphael/firmware.lock.toml"))

    def test_rejects_forbidden_names_and_suffixes(self) -> None:
        self.assertTrue(check.check_path("tools/stage-raphael.sh"))
        self.assertTrue(check.check_path("drivers/soc/sm8150/foo.bin"))
        self.assertTrue(check.check_path("id_ed25519"))


class ContentRulesTest(unittest.TestCase):
    def test_rejects_private_key(self) -> None:
        text = "-----BEGIN " + "OPENSSH PRIVATE KEY-----\nabc\n"
        self.assertTrue(check.check_text("tools/key.txt", text))

    def test_rejects_hardcoded_sudo_password(self) -> None:
        self.assertTrue(check.check_text("tools/run.sh", "pass=${SUDO_" + "PASS:-hunter2}"))
        self.assertFalse(check.check_text("tools/run.sh", "pass=${SUDO_" + "PASS}"))

    def test_legacy_repo_reference_in_code(self) -> None:
        use = "from '../UniXNU-raphael-" + "iOS18-K20Pro/tools/x'"
        legacy_next = "use ../UniXNU-raphael-" + "next/board"
        self.assertTrue(check.check_text("tools/run.py", use))
        self.assertTrue(check.check_text("drivers/board/raphael/module.c", legacy_next))
        # Documentation/AGENTS legitimately mention the deprecated repos.
        self.assertFalse(check.check_text("AGENTS.md", use))
        self.assertFalse(check.check_text("docs/ARCHITECTURE.md", legacy_next))

    def test_daily_bootargs_reject_diagnostics(self) -> None:
        self.assertEqual(check.check_daily_bootargs(["cpus=8", "wifi=1", "geoblock=0"]), [])
        self.assertTrue(check.check_daily_bootargs(["wifi_loud=1"]))
        self.assertTrue(check.check_daily_bootargs(["wifi_no_keyinstall=1"]))
        self.assertTrue(check.check_daily_bootargs(["wifi_ptk4way=1"]))
        self.assertTrue(check.check_daily_bootargs(["sweetctl=1"]))
        self.assertTrue(check.check_daily_bootargs(["geoblock=1"]))
        self.assertTrue(check.check_daily_bootargs(["foo_debug=1"]))


class RepoFixtureTest(unittest.TestCase):
    BOARD_FIXTURE = """\
schema_version = 1

[project]
name = "fixture"
device = "device"
soc = "soc"

[project.sources]
device = "spec:docs/ARCHITECTURE.md#fixture"
soc = "spec:docs/ARCHITECTURE.md#fixture"

[adt]
template_lock_entry = "apple.d22ap"
model = "iPhone10,3"
target_type = "D22"
target_sub_type = "D22AP"
compatible = ["D22AP"]
product_name = "iPhone X"
crypto_hash_method = "sha2-384"
unique_chip_id = "required"

[adt.sources]
template_lock_entry = "spec:docs/ARCHITECTURE.md#fixture"
model = "spec:docs/ARCHITECTURE.md#fixture"
target_type = "spec:docs/ARCHITECTURE.md#fixture"
target_sub_type = "spec:docs/ARCHITECTURE.md#fixture"
compatible = "spec:docs/ARCHITECTURE.md#fixture"
product_name = "spec:docs/ARCHITECTURE.md#fixture"
crypto_hash_method = "spec:docs/ARCHITECTURE.md#fixture"
unique_chip_id = "spec:docs/ARCHITECTURE.md#fixture"

[memory]
physical_ram = "bootloader-reported"
xnu_owned_size = "0xbe000000"

[memory.sources]
physical_ram = "spec:docs/ARCHITECTURE.md#fixture"
xnu_owned_size = "spec:docs/ARCHITECTURE.md#fixture"

[storage]
medium = "ufs"
controller = "qcom,sm8150-ufshc"
boot_partition = "boot"
boot_size_bytes = "0x8000000"
root_partition = "userdata"
root_fs = "hfsplus"
root_lba_start = 0
root_lba_end = 0
root_size_bytes = "0x1000"
sector_size = 4096

[storage.sources]
medium = "spec:docs/ARCHITECTURE.md#fixture"
controller = "spec:docs/ARCHITECTURE.md#fixture"
boot_partition = "spec:docs/ARCHITECTURE.md#fixture"
boot_size_bytes = "spec:docs/ARCHITECTURE.md#fixture"
root_partition = "spec:docs/ARCHITECTURE.md#fixture"
root_fs = "spec:docs/ARCHITECTURE.md#fixture"
root_lba_start = "spec:docs/ARCHITECTURE.md#fixture"
root_lba_end = "spec:docs/ARCHITECTURE.md#fixture"
root_size_bytes = "spec:docs/ARCHITECTURE.md#fixture"
sector_size = "spec:docs/ARCHITECTURE.md#fixture"
"""

    def _make_repo(self, root: Path) -> None:
        for rel in check.REQUIRED_FILES:
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            if rel == "boards/raphael/board.toml":
                path.write_text(self.BOARD_FIXTURE, encoding="utf-8")
            else:
                path.write_text("placeholder\n", encoding="utf-8")
        (root / "tools").mkdir(exist_ok=True)
        (root / "inputs").mkdir(exist_ok=True)
        (root / "inputs" / ".gitkeep").write_text("", encoding="utf-8")

    def test_clean_fixture_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_repo(root)
            (root / "boards" / "profiles").mkdir(parents=True)
            (root / "boards" / "profiles" / "daily.toml").write_text(
                'bootargs = ["cpus=8", "wifi=1"]\n', encoding="utf-8"
            )
            self.assertEqual(check.run_checks(root), [])

    def test_bad_fixture_reports_all(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_repo(root)
            (root / "tools" / "stage-old.sh").write_text("#!/bin/sh\n", encoding="utf-8")
            (root / "boards" / "profiles").mkdir(parents=True)
            (root / "boards" / "profiles" / "daily.toml").write_text(
                'bootargs = ["cpus=8", "wifi_loud=1"]\n', encoding="utf-8"
            )
            errors = check.run_checks(root)
            joined = "\n".join(errors)
            self.assertIn("stage-old.sh", joined)
            self.assertIn("wifi_loud=1", joined)

    def test_invalid_toml_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_repo(root)
            (root / "board.toml").write_text("not = [valid", encoding="utf-8")
            errors = check.run_checks(root)
            self.assertTrue(any("invalid TOML board.toml" in e for e in errors))


if __name__ == "__main__":
    unittest.main()
