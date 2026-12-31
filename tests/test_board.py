"""Host tests for boards/raphael/board.toml schema and source validation.

These tests catch missing core/peripheral sections, missing or malformed
source references, wrong field types, invalid peripheral field formats,
inconsistent storage geometry, invalid schema_version, and private-value
leakage in board.toml.
"""
from __future__ import annotations

import copy
import importlib.machinery
import importlib.util
import shutil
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


    def test_missing_peripheral_section_fails(self) -> None:
        for section in ("display", "touch", "power", "keys", "usb", "wifi", "bluetooth"):
            data = copy.deepcopy(self.data)
            data.pop(section, None)
            errors = self.validate(data)
            self.assertTrue(any(f"missing table [{section}]" in e for e in errors))

    def test_peripheral_missing_source_fails(self) -> None:
        cases = (
            ("display", "resolution"),
            ("touch", "cfg_name"),
            ("touch", "i2c_clock_hz"),
            ("touch", "panel_max_id"),
            ("touch", "reset_assert_us"),
            ("touch", "pinctrl_active_drive_strength"),
            ("power", "pon_reg"),
            ("power", "pon_reset_type_hard"),
            ("power", "rtc_ctrl_offset"),
            ("keys", "volume_up_active_low"),
            ("usb", "gadget"),
            ("wifi", "supplies"),
            ("bluetooth", "core_supply_uv"),
        )
        for section, field in cases:
            data = copy.deepcopy(self.data)
            del data[section]["sources"][field]
            errors = self.validate(data)
            self.assertTrue(
                any(f"[{section}.sources] missing source for {field}" in e for e in errors),
                (section, field, errors),
            )

    def test_peripheral_sources_table_missing_fails(self) -> None:
        for section in ("display", "touch", "power", "keys", "usb", "wifi", "bluetooth"):
            data = copy.deepcopy(self.data)
            del data[section]["sources"]
            errors = self.validate(data)
            self.assertTrue(any(f"missing table [{section}.sources]" in e for e in errors))

    def test_peripheral_malformed_source_fails(self) -> None:
        data = copy.deepcopy(self.data)
        data["display"]["sources"]["panel"] = (
            "linux:raphael-dts:arch/arm64/boot/dts/qcom/not-in-pins.dtsi:1"
        )
        errors = self.validate(data)
        self.assertTrue(any("Linux path not listed in pins/linux-reference.toml" in e for e in errors))

        data = copy.deepcopy(self.data)
        data["wifi"]["sources"]["supplies"] = "not-a-source"
        errors = self.validate(data)
        self.assertTrue(any("invalid source reference format" in e for e in errors))

    def test_peripheral_wrong_types_fail(self) -> None:
        data = copy.deepcopy(self.data)
        data["display"]["resolution"] = [1080]
        errors = self.validate(data)
        self.assertTrue(any("[display].resolution must be a list of two positive integers" in e for e in errors))

        data = copy.deepcopy(self.data)
        data["display"]["bpp"] = "24"
        errors = self.validate(data)
        self.assertTrue(any("[display].bpp must be a non-negative integer" in e for e in errors))

        data = copy.deepcopy(self.data)
        data["touch"]["i2c_addr"] = "0x5d"
        errors = self.validate(data)
        self.assertTrue(any("[touch].i2c_addr must be a non-negative integer" in e for e in errors))

        data = copy.deepcopy(self.data)
        data["keys"]["volume_up_active_low"] = 1
        errors = self.validate(data)
        self.assertTrue(any("[keys].volume_up_active_low must be a boolean" in e for e in errors))

        data = copy.deepcopy(self.data)
        data["wifi"]["supplies"] = "vdd-1.8-xo"
        errors = self.validate(data)
        self.assertTrue(any("[wifi].supplies must be a non-empty list" in e for e in errors))

        data = copy.deepcopy(self.data)
        data["usb"]["phys"] = []
        errors = self.validate(data)
        self.assertTrue(any("[usb].phys must be a non-empty list" in e for e in errors))

        data = copy.deepcopy(self.data)
        data["power"]["pon_reset_type_hard"] = "7"
        errors = self.validate(data)
        self.assertTrue(
            any("[power].pon_reset_type_hard must be a non-negative integer" in e for e in errors)
        )

        data = copy.deepcopy(self.data)
        data["power"]["pon_reset_ctl_offset"] = 0x5A
        errors = self.validate(data)
        self.assertTrue(
            any("[power].pon_reset_ctl_offset must be a hex string" in e for e in errors)
        )

    def test_peripheral_bad_hex_and_addr_fail(self) -> None:
        data = copy.deepcopy(self.data)
        data["display"]["dcs_brightness"] = "51"
        errors = self.validate(data)
        self.assertTrue(any("[display].dcs_brightness must be a hex string (0x...)" in e for e in errors))

        data = copy.deepcopy(self.data)
        data["power"]["pon_reg"] = 0x800
        errors = self.validate(data)
        self.assertTrue(any("[power].pon_reg must be a hex string (0x...)" in e for e in errors))

        data = copy.deepcopy(self.data)
        data["touch"]["i2c_addr"] = 0x80
        errors = self.validate(data)
        self.assertTrue(any("[touch].i2c_addr out of 7-bit range" in e for e in errors))

    def test_power_delay_order_and_bit_range_fail(self) -> None:
        data = copy.deepcopy(self.data)
        data["power"]["pon_enable_delay_min_us"] = 1001
        data["power"]["pon_enable_delay_max_us"] = 1000
        errors = self.validate(data)
        self.assertTrue(
            any(
                "[power].pon_enable_delay_min_us must not exceed "
                "pon_enable_delay_max_us" in e
                for e in errors
            )
        )

        data = copy.deepcopy(self.data)
        data["power"]["pon_reset_enable_bit"] = 8
        errors = self.validate(data)
        self.assertTrue(any("[power].pon_reset_enable_bit out of 0..7 range" in e for e in errors))

    def test_display_timing_brightness_and_opcode_fails(self) -> None:
        cases = (
            ("brightness_min_level", 4096, "brightness_min_level must not exceed"),
            ("brightness_max_level", 0, "brightness_max_level must be > 0"),
            ("brightness_max_level", 0x10000, "out of u16 DCS range"),
            ("reset_deassert_ms", 0, "reset_deassert_ms must be > 0"),
            ("sleep_out_delay_ms", 0, "sleep_out_delay_ms must be > 0"),
            ("refresh_hz", 0, "refresh_hz must be > 0"),
            ("panel_clock_hz", 0, "panel_clock_hz must be > 0"),
            ("dsi_lanes", 5, "dsi_lanes must be in 1..4"),
            ("bpp", 32, "bpp must be 16, 18 or 24"),
        )
        for field, value, expected in cases:
            data = copy.deepcopy(self.data)
            data["display"][field] = value
            errors = self.validate(data)
            self.assertTrue(any(expected in e for e in errors), (field, value, errors))

        data = copy.deepcopy(self.data)
        data["display"]["resolution"] = [1080, 0x4000]
        errors = self.validate(data)
        self.assertTrue(any("resolution exceeds DPU max 0x3FFF" in e for e in errors), errors)

        data = copy.deepcopy(self.data)
        data["display"]["dcs_brightness"] = "0x151"
        errors = self.validate(data)
        self.assertTrue(any("must fit in one DCS command byte" in e for e in errors), errors)

        data = copy.deepcopy(self.data)
        data["display"]["te_enabled"] = 1
        errors = self.validate(data)
        self.assertTrue(any("[display].te_enabled must be a boolean" in e for e in errors), errors)

        data = copy.deepcopy(self.data)
        del data["display"]["sources"]["refresh_hz"]
        errors = self.validate(data)
        self.assertTrue(any("[display.sources] missing source for refresh_hz" in e for e in errors), errors)

    def test_touch_missing_fields_and_types_fail(self) -> None:
        cases = (
            ("i2c_size", "[touch].i2c_size must be a hex string"),
            ("i2c_compatible", "[touch].i2c_compatible must be a non-empty string"),
            ("i2c_clock", "[touch].i2c_clock must be a non-empty string"),
            ("i2c_clock_hz", "[touch].i2c_clock_hz must be a non-negative integer"),
            ("i2c_irq_gic_spi", "[touch].i2c_irq_gic_spi must be a non-negative integer"),
            ("i2c_max_transfer", "[touch].i2c_max_transfer must be a non-negative integer"),
            ("register_addr_bytes", "[touch].register_addr_bytes must be a non-negative integer"),
            ("irq_flags", "[touch].irq_flags must be a non-negative integer"),
            ("vtouch_load", "[touch].vtouch_load must be a non-negative integer"),
            ("panel_max_id", "[touch].panel_max_id must be a non-negative integer"),
            ("panel_max_w", "[touch].panel_max_w must be a non-negative integer"),
            ("panel_max_p", "[touch].panel_max_p must be a non-negative integer"),
            ("panel_max_fod", "[touch].panel_max_fod must be a non-negative integer"),
            ("reset_assert_us", "[touch].reset_assert_us must be a non-negative integer"),
            ("reset_release_ms", "[touch].reset_release_ms must be a non-negative integer"),
            ("reset_assert_level", "[touch].reset_assert_level must be a non-negative integer"),
            ("reset_release_level", "[touch].reset_release_level must be a non-negative integer"),
            ("irq_gpio_init_level", "[touch].irq_gpio_init_level must be a non-negative integer"),
            ("pinctrl_active_drive_strength", "[touch].pinctrl_active_drive_strength must be a non-negative integer"),
            ("pinctrl_suspend_int_drive_strength", "[touch].pinctrl_suspend_int_drive_strength must be a non-negative integer"),
            ("pinctrl_suspend_reset_drive_strength", "[touch].pinctrl_suspend_reset_drive_strength must be a non-negative integer"),
            ("sensor0_limit_name", "[touch].sensor0_limit_name must be a non-empty string"),
            ("sensor1_limit_name", "[touch].sensor1_limit_name must be a non-empty string"),
        )
        for field, message in cases:
            with self.subTest(field=field):
                data = copy.deepcopy(self.data)
                del data["touch"][field]
                errors = self.validate(data)
                self.assertTrue(any(message in e for e in errors), (field, errors))
        for field in (
            "pinctrl_active_bias_pull_up",
            "pinctrl_suspend_int_input_enable",
            "pinctrl_suspend_reset_bias_disable",
            "pinctrl_suspend_reset_output_high",
        ):
            with self.subTest(field=field):
                data = copy.deepcopy(self.data)
                data["touch"][field] = "true"
                errors = self.validate(data)
                self.assertTrue(
                    any(f"[touch].{field} must be a boolean" in e for e in errors),
                    (field, errors),
                )

    def test_touch_bounds_and_source_rules_fail(self) -> None:
        cases = (
            ("i2c_clock_hz", 12345, "GENI I2C clock map"),
            ("register_addr_bytes", 1, "register_addr_bytes must be 2"),
            ("panel_max_id", 11, "panel_max_id must not exceed 10"),
            ("panel_max_id", 0, "panel_max_id must be > 0"),
            ("panel_max_w", 256, "panel_max_w must fit in one byte"),
            ("panel_max_p", 0, "panel_max_p must be > 0"),
            ("reset_assert_us", 0, "reset_assert_us must be > 0"),
            ("reset_release_ms", 0, "reset_release_ms must be > 0"),
            ("reset_assert_level", 2, "reset_assert_level must be 0 or 1"),
            ("pinctrl_active_drive_strength", 0, "pinctrl_active_drive_strength must be > 0"),
        )
        for field, value, expected in cases:
            with self.subTest(field=field, value=value):
                data = copy.deepcopy(self.data)
                data["touch"][field] = value
                errors = self.validate(data)
                self.assertTrue(any(expected in e for e in errors), (field, errors))

        data = copy.deepcopy(self.data)
        data["touch"]["reset_release_level"] = 0
        errors = self.validate(data)
        self.assertTrue(
            any("reset_assert_level must differ from reset_release_level" in e for e in errors),
            errors,
        )
        data = copy.deepcopy(self.data)
        data["touch"]["avdd_gpio"] = data["touch"]["vdd_gpio"]
        errors = self.validate(data)
        self.assertTrue(
            any("GPIO numbers must be distinct" in e for e in errors), errors
        )
        data = copy.deepcopy(self.data)
        data["touch"]["i2c_size"] = "0x0"
        errors = self.validate(data)
        self.assertTrue(any("i2c_size must be > 0" in e for e in errors), errors)
        data = copy.deepcopy(self.data)
        data["touch"]["sources"]["i2c_clock_hz"] = (
            "linux:mainline:drivers/i2c/busses/not-pinned.c:1"
        )
        errors = self.validate(data)
        self.assertTrue(
            any("Linux path not listed in pins/linux-reference.toml" in e for e in errors),
            errors,
        )
        data = copy.deepcopy(self.data)
        del data["touch"]["sources"]["pinctrl_active_bias_pull_up"]
        errors = self.validate(data)
        self.assertTrue(
            any(
                "[touch.sources] missing source for pinctrl_active_bias_pull_up" in e
                for e in errors
            ),
            errors,
        )

    def test_power_charger_fg_missing_fields_fail(self) -> None:
        for field in check.POWER_CHARGER_FG_HEX_FIELDS:
            data = copy.deepcopy(self.data)
            del data["power"][field]
            errors = self.validate(data)
            self.assertTrue(
                any(
                    f"[power].{field} must be a hex string (0x...)" in e
                    for e in errors
                ),
                (field, errors),
            )
        for field in check.POWER_CHARGER_FG_INT_FIELDS:
            data = copy.deepcopy(self.data)
            del data["power"][field]
            errors = self.validate(data)
            self.assertTrue(
                any(
                    f"[power].{field} must be a non-negative integer" in e
                    for e in errors
                ),
                (field, errors),
            )

    def test_power_charger_fg_missing_sources_fail(self) -> None:
        for field in (
            check.POWER_CHARGER_FG_HEX_FIELDS + check.POWER_CHARGER_FG_INT_FIELDS
        ):
            data = copy.deepcopy(self.data)
            del data["power"]["sources"][field]
            errors = self.validate(data)
            self.assertTrue(
                any(
                    f"[power.sources] missing source for {field}" in e
                    for e in errors
                ),
                (field, errors),
            )

    def test_power_charger_fg_bounds_and_relations_fail(self) -> None:
        cases = (
            ("smb5_chgr_base", "0x1001", "must be 0x100-aligned"),
            ("smb5_usbin_base", "0x10000", "out of SPMI 16-bit range"),
            ("smb5_int_rt_sts_offset", "0x100", "smaller than block size 0x100"),
            ("fg_batt_info_base", "0x4101", "must be 0x100-aligned"),
            ("fg_gen4_wdog_exp_bit", 8, "out of 0..7 range"),
            ("smb5_batt_charger_status_mask", "0x0f", "low-bit field mask"),
            ("smb5_apsd_result_mask", "0x3f", "outside smb5_apsd_result_mask"),
            ("smb5_apsd_sdp_bit", "0x03", "single-bit mask"),
            ("smb5_apsd_ocp_bit", "0x01", "duplicates another APSD result bit"),
            ("smb5_icl_step_ua", 0, "smb5_icl_step_ua must be > 0"),
            ("smb5_icl_min_ua", 6000000, "must not exceed smb5_icl_max_ua"),
            ("smb5_icl_max_ua", 5000001, "must align to smb5_icl_min_ua"),
            ("usb_icl_ua", 5000001, "must not exceed smb5_icl_max_ua"),
            ("usb_icl_ua", 2800001, "must align to smb5_icl_step_ua"),
            ("smb5_dcp_ua", 1600001, "must be a representable ICL"),
            ("fg_shadow_read_max_tries", 0, "must be > 0"),
            ("fg_vbatt_uv_denr", 0, "must be > 0"),
            ("fg_ibatt_ua_numr", 0, "must be > 0"),
            ("fg_batt_temp_sign_index", 16, "out of 0..15 range"),
            ("fg_full_capacity_pct", 2, "must be in 3..100"),
            ("fg_full_soc_raw", 256, "must be in 3..255"),
            ("fg_monotonic_soc_cp_offset", "0x0b", "must be fg_monotonic_soc_offset + 1"),
        )
        for field, value, expected in cases:
            with self.subTest(field=field, value=value):
                data = copy.deepcopy(self.data)
                data["power"][field] = value
                errors = self.validate(data)
                self.assertTrue(any(expected in e for e in errors), (field, errors))

        data = copy.deepcopy(self.data)
        data["power"]["smb5_chgr_base"] = 0x1000
        errors = self.validate(data)
        self.assertTrue(
            any("[power].smb5_chgr_base must be a hex string" in e for e in errors),
            errors,
        )
        data = copy.deepcopy(self.data)
        data["power"]["smb5_icl_step_ua"] = "50000"
        errors = self.validate(data)
        self.assertTrue(
            any("[power].smb5_icl_step_ua must be a non-negative integer" in e for e in errors),
            errors,
        )
        data = copy.deepcopy(self.data)
        data["power"]["smb5_icl_min_ua"] = 6000000
        data["power"]["smb5_icl_max_ua"] = 5000000
        errors = self.validate(data)
        self.assertTrue(any("must not exceed smb5_icl_max_ua" in e for e in errors), errors)

    def test_power_charger_fg_bad_sources_fail(self) -> None:
        data = copy.deepcopy(self.data)
        data["power"]["sources"]["fg_ibatt_ua_numr"] = (
            "linux:raphael-dts:drivers/power/supply/qcom/not-pinned.h:1"
        )
        errors = self.validate(data)
        self.assertTrue(
            any("Linux path not listed in pins/linux-reference.toml" in e for e in errors),
            errors,
        )
        data = copy.deepcopy(self.data)
        data["power"]["sources"]["smb5_icl_step_ua"] = "not-a-source"
        errors = self.validate(data)
        self.assertTrue(
            any("invalid source reference format" in e for e in errors), errors
        )

    def test_unpinned_charger_fg_source_fails_on_temp_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "boards" / "raphael").mkdir(parents=True)
            shutil.copy2(self.board_path, root / "boards" / "raphael" / "board.toml")
            shutil.copytree(ROOT / "pins", root / "pins")
            pins_path = root / "pins" / "linux-reference.toml"
            pins_text = pins_path.read_text(encoding="utf-8")
            needle = '  "drivers/power/supply/qcom/fg-util.c",\n'
            self.assertIn(needle, pins_text)
            pins_path.write_text(pins_text.replace(needle, "", 1), encoding="utf-8")
            errors = check.validate_board(root)
            self.assertTrue(
                any(
                    "[power.sources].fg_ibatt_ua_numr" in err
                    and "Linux path not listed in pins/linux-reference.toml" in err
                    for err in errors
                ),
                errors,
            )

    def test_boot_missing_field_fails(self) -> None:
        cases = (
            ("page_size", "[boot].page_size must be a non-negative integer"),
            ("kernel_addr", "[boot].kernel_addr must be a hex string"),
            ("vbmeta_partition", "[boot].vbmeta_partition must be a non-empty string"),
            ("avb_footer_present", "[boot].avb_footer_present must be a boolean"),
            ("partition_lba_end", "[boot].partition_lba_end must be a non-negative integer"),
        )
        for field, message in cases:
            data = copy.deepcopy(self.data)
            del data["boot"][field]
            errors = self.validate(data)
            self.assertTrue(any(message in e for e in errors), (field, errors))

    def test_boot_missing_source_fails(self) -> None:
        cases = ("page_size", "kernel_addr", "avb_footer_present", "vbmeta_hash_algorithm")
        for field in cases:
            data = copy.deepcopy(self.data)
            del data["boot"]["sources"][field]
            errors = self.validate(data)
            self.assertTrue(
                any(f"[boot].sources missing source for {field}" in e for e in errors),
                (field, errors),
            )

    def test_boot_missing_sources_table_fails(self) -> None:
        data = copy.deepcopy(self.data)
        del data["boot"]["sources"]
        errors = self.validate(data)
        self.assertTrue(any("missing table [boot]" in e or "[boot].sources must be a table" in e for e in errors))

    def test_boot_wrong_types_fail(self) -> None:
        data = copy.deepcopy(self.data)
        data["boot"]["header_version"] = "0"
        errors = self.validate(data)
        self.assertTrue(any("[boot].header_version must be a non-negative integer" in e for e in errors))

        data = copy.deepcopy(self.data)
        data["boot"]["ramdisk_addr"] = 0x0
        errors = self.validate(data)
        self.assertTrue(any("[boot].ramdisk_addr must be a hex string" in e for e in errors))

        data = copy.deepcopy(self.data)
        data["boot"]["vbmeta_partition_size"] = "0x0"
        errors = self.validate(data)
        self.assertTrue(any("[boot].vbmeta_partition_size must be > 0" in e for e in errors))

        data = copy.deepcopy(self.data)
        data["boot"]["page_size"] = 4095
        errors = self.validate(data)
        self.assertTrue(any("[boot].page_size must be a power of two" in e for e in errors))

        data = copy.deepcopy(self.data)
        data["boot"]["vbmeta_boot_hash_descriptor"] = 1
        errors = self.validate(data)
        self.assertTrue(any("[boot].vbmeta_boot_hash_descriptor must be a boolean" in e for e in errors))

    def test_boot_bad_sources_and_algorithm_fail(self) -> None:
        data = copy.deepcopy(self.data)
        data["boot"]["sources"]["kernel_addr"] = "not-a-source"
        errors = self.validate(data)
        self.assertTrue(any("invalid source reference format" in e for e in errors))

        data = copy.deepcopy(self.data)
        data["boot"]["sources"]["typo_field"] = "evidence:2026-12-29-boot-layout"
        errors = self.validate(data)
        self.assertTrue(any("does not name a field in [boot]" in e for e in errors))

        data = copy.deepcopy(self.data)
        data["boot"]["vbmeta_hash_algorithm"] = "md5"
        errors = self.validate(data)
        self.assertTrue(any("vbmeta_hash_algorithm must be one of" in e for e in errors))

    def test_boot_device_layout_facts_require_types_sources_and_alignment(self) -> None:
        fields = (
            "dram_base",
            "arm64_text_offset",
            "arm64_image_flags",
            "arm64_image_base_align",
        )
        for field in fields:
            data = copy.deepcopy(self.data)
            del data["boot"][field]
            errors = self.validate(data)
            self.assertTrue(
                any(f"[boot].{field} must be a hex string" in e for e in errors),
                (field, errors),
            )
            data = copy.deepcopy(self.data)
            del data["boot"]["sources"][field]
            errors = self.validate(data)
            self.assertTrue(
                any(f"[boot].sources missing source for {field}" in e for e in errors),
                (field, errors),
            )
            data = copy.deepcopy(self.data)
            data["boot"]["sources"][field] = "not-a-source"
            errors = self.validate(data)
            self.assertTrue(
                any("invalid source reference format" in e for e in errors),
                (field, errors),
            )

        data = copy.deepcopy(self.data)
        data["boot"]["arm64_image_base_align"] = "0x300000"
        errors = self.validate(data)
        self.assertTrue(
            any("arm64_image_base_align must be a power of two" in e for e in errors)
        )

        data = copy.deepcopy(self.data)
        data["boot"]["arm64_text_offset"] = data["boot"]["arm64_image_base_align"]
        errors = self.validate(data)
        self.assertTrue(
            any("arm64_text_offset must be smaller than arm64_image_base_align" in e for e in errors)
        )

        data = copy.deepcopy(self.data)
        data["boot"]["dram_base"] = "0x80000001"
        errors = self.validate(data)
        self.assertTrue(
            any("dram_base must be page-aligned" in e for e in errors)
        )

    def test_boot_fdt_identity_requires_fields_sources_and_types(self) -> None:
        cases = (
            ("fdt_model", "[boot].fdt_model must be a non-empty string"),
            (
                "fdt_compatible",
                "[boot].fdt_compatible must be a non-empty list of non-empty strings",
            ),
            (
                "fdt_board_id",
                "[boot].fdt_board_id must be a two-cell list of 32-bit 0x... hex strings",
            ),
            (
                "fdt_msm_id",
                "[boot].fdt_msm_id must be a two-cell list of 32-bit 0x... hex strings",
            ),
        )
        for field, message in cases:
            data = copy.deepcopy(self.data)
            del data["boot"][field]
            errors = self.validate(data)
            self.assertTrue(
                any(message in err for err in errors), (field, errors)
            )
            data = copy.deepcopy(self.data)
            del data["boot"]["sources"][field]
            errors = self.validate(data)
            self.assertTrue(
                any(
                    f"[boot].sources missing source for {field}" in err
                    for err in errors
                ),
                (field, errors),
            )
            data = copy.deepcopy(self.data)
            data["boot"]["sources"][field] = "not-a-source"
            errors = self.validate(data)
            self.assertTrue(
                any("invalid source reference format" in err for err in errors),
                (field, errors),
            )

        mutations = (
            ("model empty", "fdt_model", ""),
            ("compatible string", "fdt_compatible", "qcom,sm8150"),
            ("compatible empty list", "fdt_compatible", []),
            ("compatible empty item", "fdt_compatible", [""]),
            ("board id one cell", "fdt_board_id", ["0x28"]),
            ("board id three cells", "fdt_board_id", ["0x28", "0x0", "0x1"]),
            ("board id not hex", "fdt_board_id", ["0x28", "40"]),
            (
                "board id exceeds 32 bits",
                "fdt_board_id",
                ["0x100000000", "0x0"],
            ),
            ("msm id one cell", "fdt_msm_id", ["0x153"]),
            ("msm id not list", "fdt_msm_id", "0x153"),
        )
        for label, field, value in mutations:
            with self.subTest(mutation=label):
                data = copy.deepcopy(self.data)
                data["boot"][field] = value
                errors = self.validate(data)
                self.assertNotEqual(errors, [], msg=label)

    def test_boot_lba_range_must_match_storage_boot_size(self) -> None:
        data = copy.deepcopy(self.data)
        data["boot"]["partition_lba_end"] = data["boot"]["partition_lba_end"] - 1
        errors = self.validate(data)
        self.assertTrue(
            any("partition LBA range size" in e and "boot_size_bytes" in e for e in errors)
        )

        data = copy.deepcopy(self.data)
        data["boot"]["partition_lba_start"] = data["boot"]["partition_lba_end"] + 1
        errors = self.validate(data)
        self.assertTrue(any("partition_lba_end must be >= partition_lba_start" in e for e in errors))

    def test_invalid_toml_file_fails(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            board = root / "boards" / "raphael" / "board.toml"
            board.parent.mkdir(parents=True)
            board.write_text("not = [valid", encoding="utf-8")
            errors = check.validate_board(root)
            self.assertTrue(any("invalid TOML boards/raphael/board.toml" in e for e in errors))

    def test_source_pin_cache_memoizes_only_within_scope_and_never_leaks(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            pins = root / "pins" / "linux-reference.toml"
            pins.parent.mkdir(parents=True)
            pins.write_text('[mainline]\npaths = ["a.dtsi"]\n', encoding="utf-8")
            ref = "linux:mainline:a.dtsi:1"

            # Outside a scope, edits are seen immediately (no global lru_cache).
            self.assertEqual(check.check_board_source_ref(root, ref, "w"), [])
            pins.write_text('[mainline]\npaths = ["b.dtsi"]\n', encoding="utf-8")
            self.assertTrue(check.check_board_source_ref(root, ref, "w"))

            pins.write_text('[mainline]\npaths = ["a.dtsi"]\n', encoding="utf-8")
            with check._source_pin_cache_scope():
                self.assertEqual(check.check_board_source_ref(root, ref, "w"), [])
                pins.write_text('[mainline]\npaths = ["b.dtsi"]\n', encoding="utf-8")
                # Inside one validation pass, the pin table is loaded once.
                self.assertEqual(check.check_board_source_ref(root, ref, "w"), [])

            # A subsequent validation pass must read fresh pins, not scope 1 data.
            with check._source_pin_cache_scope():
                self.assertTrue(check.check_board_source_ref(root, ref, "w"))


if __name__ == "__main__":
    unittest.main()
