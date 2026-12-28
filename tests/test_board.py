"""Host tests for boards/raphael/board.toml schema and source validation.

These tests catch missing core sections, missing or malformed source
references, wrong field types, inconsistent storage geometry, invalid
schema_version, and private-value leakage in board.toml.
"""
from __future__ import annotations

import copy
import importlib.machinery
import importlib.util
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOADER = importlib.machinery.SourceFileLoader("raphael_check", str(ROOT / "tools" / "check"))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
assert SPEC is not None
check = importlib.util.module_from_spec(SPEC)
LOADER.exec_module(check)


class BoardSchemaTest(unittest.TestCase):
    def setUp(self) -> None:
        self.board_path = ROOT / "boards" / "raphael" / "board.toml"
        self.data = tomllib.loads(self.board_path.read_text(encoding="utf-8"))

    def validate(self, data: dict) -> list[str]:
        return check.validate_board_data(data, ROOT)

    def test_repository_board_is_valid(self) -> None:
        self.assertEqual(check.validate_board(ROOT), [])

    def test_schema_version_must_be_integer_one(self) -> None:
        for bad in (2, "1", True, None):
            data = copy.deepcopy(self.data)
            if bad is None:
                data.pop("schema_version", None)
            else:
                data["schema_version"] = bad
            errors = self.validate(data)
            self.assertTrue(any("schema_version must be integer 1" in e for e in errors))

    def test_missing_section_fails(self) -> None:
        for section in ("project", "adt", "memory", "storage"):
            data = copy.deepcopy(self.data)
            data.pop(section, None)
            errors = self.validate(data)
            self.assertTrue(any(f"missing table [{section}]" in e for e in errors))

    def test_missing_source_fails(self) -> None:
        data = copy.deepcopy(self.data)
        del data["memory"]["sources"]["xnu_owned_size"]
        errors = self.validate(data)
        self.assertTrue(any("missing source for xnu_owned_size" in e for e in errors))

    def test_missing_sources_table_fails(self) -> None:
        data = copy.deepcopy(self.data)
        del data["storage"]["sources"]
        errors = self.validate(data)
        self.assertTrue(any("missing table [storage.sources]" in e for e in errors))

    def test_malformed_source_reference_fails(self) -> None:
        data = copy.deepcopy(self.data)
        data["project"]["sources"]["device"] = "github:raphael"
        errors = self.validate(data)
        self.assertTrue(any("invalid source reference format" in e for e in errors))

        data = copy.deepcopy(self.data)
        data["project"]["sources"]["device"] = (
            "linux:mainline:arch/arm64/boot/dts/qcom/sm8150.dtsi:620-616"
        )
        errors = self.validate(data)
        self.assertTrue(any("invalid Linux line range" in e for e in errors))

    def test_nonexistent_spec_source_fails(self) -> None:
        data = copy.deepcopy(self.data)
        data["memory"]["sources"]["xnu_owned_size"] = "spec:docs/NO-SUCH-DOC.md#A.1"
        errors = self.validate(data)
        self.assertTrue(any("spec source path does not exist" in e for e in errors))

    def test_linux_source_path_must_be_pinned(self) -> None:
        data = copy.deepcopy(self.data)
        data["project"]["sources"]["soc"] = (
            "linux:raphael-dts:arch/arm64/boot/dts/qcom/not-in-pins.dtsi:1"
        )
        errors = self.validate(data)
        self.assertTrue(any("Linux path not listed in pins/linux-reference.toml" in e for e in errors))

    def test_apple_source_key_must_be_declared(self) -> None:
        data = copy.deepcopy(self.data)
        data["adt"]["sources"]["model"] = "apple:unknown:/model"
        errors = self.validate(data)
        self.assertTrue(any("Apple template key not declared in pins/boot.toml" in e for e in errors))

    def test_unknown_source_field_fails(self) -> None:
        data = copy.deepcopy(self.data)
        data["memory"]["sources"]["typo_field"] = "spec:docs/ARCHITECTURE.md#A.1"
        errors = self.validate(data)
        self.assertTrue(any("does not name a field in [memory]" in e for e in errors))

    def test_wrong_types_fail(self) -> None:
        data = copy.deepcopy(self.data)
        data["memory"]["xnu_owned_size"] = 0xBE000000
        errors = self.validate(data)
        self.assertTrue(any("[memory].xnu_owned_size must be a non-empty string" in e for e in errors))

        data = copy.deepcopy(self.data)
        data["storage"]["root_lba_start"] = "507904"
        errors = self.validate(data)
        self.assertTrue(any("[storage].root_lba_start must be a non-negative integer" in e for e in errors))

        data = copy.deepcopy(self.data)
        data["adt"]["compatible"] = "D22AP"
        errors = self.validate(data)
        self.assertTrue(any("[adt].compatible must be a non-empty list" in e for e in errors))

        data = copy.deepcopy(self.data)
        data["storage"]["root_size_bytes"] = 0x752A7FB000
        errors = self.validate(data)
        self.assertTrue(any("[storage].root_size_bytes must be a hex string" in e for e in errors))

    def test_storage_geometry_mismatch_fails(self) -> None:
        data = copy.deepcopy(self.data)
        data["storage"]["root_lba_end"] = data["storage"]["root_lba_end"] - 1
        errors = self.validate(data)
        self.assertTrue(any("root_size_bytes" in e and "sector_size" in e for e in errors))

    def test_invalid_hex_value_fails(self) -> None:
        data = copy.deepcopy(self.data)
        data["memory"]["xnu_owned_size"] = "be000000"
        errors = self.validate(data)
        self.assertTrue(any("must be a hex string (0x...)" in e for e in errors))

    def test_private_value_leak_fails(self) -> None:
        data = copy.deepcopy(self.data)
        data["adt"]["product_name"] = "02:50:49:41:4e:01"
        errors = self.validate(data)
        self.assertTrue(any("MAC address must not appear" in e for e in errors))

        data = copy.deepcopy(self.data)
        data["adt"]["template_lock_entry"] = "inputs/apple/d22ap/base-d22ap.adt"
        errors = self.validate(data)
        self.assertTrue(any("private input path must not appear" in e for e in errors))

    def test_invalid_toml_file_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            board = root / "boards" / "raphael" / "board.toml"
            board.parent.mkdir(parents=True)
            board.write_text("not = [valid", encoding="utf-8")
            errors = check.validate_board(root)
            self.assertTrue(any("invalid TOML boards/raphael/board.toml" in e for e in errors))


if __name__ == "__main__":
    unittest.main()
