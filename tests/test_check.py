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
controller_base = "0x1d84000"
controller_size = "0x2500"
phy_base = "0x1d87000"
phy_size = "0x1000"
lanes_per_direction = 2
reset_name = "GCC_UFS_PHY_BCR"
boot_partition = "boot"
boot_size_bytes = "0x8000000"
root_partition = "userdata"
root_fs = "hfsplus"
root_lba_start = 0
root_lba_end = 0
root_size_bytes = "0x1000"
sector_size = 4096
write_whitelist = ["userdata"]

[storage.sources]
medium = "spec:docs/ARCHITECTURE.md#fixture"
controller = "spec:docs/ARCHITECTURE.md#fixture"
controller_base = "spec:docs/ARCHITECTURE.md#fixture"
controller_size = "spec:docs/ARCHITECTURE.md#fixture"
phy_base = "spec:docs/ARCHITECTURE.md#fixture"
phy_size = "spec:docs/ARCHITECTURE.md#fixture"
lanes_per_direction = "spec:docs/ARCHITECTURE.md#fixture"
reset_name = "spec:docs/ARCHITECTURE.md#fixture"
boot_partition = "spec:docs/ARCHITECTURE.md#fixture"
boot_size_bytes = "spec:docs/ARCHITECTURE.md#fixture"
root_partition = "spec:docs/ARCHITECTURE.md#fixture"
root_fs = "spec:docs/ARCHITECTURE.md#fixture"
root_lba_start = "spec:docs/ARCHITECTURE.md#fixture"
root_lba_end = "spec:docs/ARCHITECTURE.md#fixture"
root_size_bytes = "spec:docs/ARCHITECTURE.md#fixture"
sector_size = "spec:docs/ARCHITECTURE.md#fixture"
write_whitelist = "spec:docs/ARCHITECTURE.md#fixture"

[display]
panel = "fixture-panel"
panel_model = "FIXTURE PANEL"
panel_type = "AMOLED"
mode = "dsi_cmd_mode"
resolution = [1080, 2340]
bpp = 24
dsi_lanes = 4
vddio_uv = 1800000
vcie_uv = 3000000
reset_gpio = 6
te_gpio = 8
dcs_brightness = "0x51"
dcs_sleep_out = "0x11"
dcs_display_on = "0x29"
dcs_display_off = "0x28"
dcs_sleep_in = "0x10"
brightness_min_level = 256
brightness_max_level = 4095
brightness_remap_max_level = 2047
reset_assert_ms = 1
reset_deassert_ms = 10
sleep_out_delay_ms = 110
sleep_in_delay_ms = 120
refresh_hz = 60
panel_clock_hz = 1100000000
h_front_porch = 64
h_back_porch = 64
h_pulse_width = 20
v_front_porch = 64
v_back_porch = 64
v_pulse_width = 20
te_enabled = true
early_fb_base = "0x9c000000"
early_fb_size = "0x02400000"
early_fb_width = 1080
early_fb_height = 2340
early_fb_bpp = 32
early_fb_stride = 4320
early_fb_pixel_format = "rgba8888"

[display.sources]
panel = "spec:docs/ARCHITECTURE.md#fixture"
panel_model = "spec:docs/ARCHITECTURE.md#fixture"
panel_type = "spec:docs/ARCHITECTURE.md#fixture"
mode = "spec:docs/ARCHITECTURE.md#fixture"
resolution = "spec:docs/ARCHITECTURE.md#fixture"
bpp = "spec:docs/ARCHITECTURE.md#fixture"
dsi_lanes = "spec:docs/ARCHITECTURE.md#fixture"
vddio_uv = "spec:docs/ARCHITECTURE.md#fixture"
vcie_uv = "spec:docs/ARCHITECTURE.md#fixture"
reset_gpio = "spec:docs/ARCHITECTURE.md#fixture"
te_gpio = "spec:docs/ARCHITECTURE.md#fixture"
dcs_brightness = "spec:docs/ARCHITECTURE.md#fixture"
dcs_sleep_out = "spec:docs/ARCHITECTURE.md#fixture"
dcs_display_on = "spec:docs/ARCHITECTURE.md#fixture"
dcs_display_off = "spec:docs/ARCHITECTURE.md#fixture"
dcs_sleep_in = "spec:docs/ARCHITECTURE.md#fixture"
brightness_min_level = "spec:docs/ARCHITECTURE.md#fixture"
brightness_max_level = "spec:docs/ARCHITECTURE.md#fixture"
brightness_remap_max_level = "spec:docs/ARCHITECTURE.md#fixture"
reset_assert_ms = "spec:docs/ARCHITECTURE.md#fixture"
reset_deassert_ms = "spec:docs/ARCHITECTURE.md#fixture"
sleep_out_delay_ms = "spec:docs/ARCHITECTURE.md#fixture"
sleep_in_delay_ms = "spec:docs/ARCHITECTURE.md#fixture"
refresh_hz = "spec:docs/ARCHITECTURE.md#fixture"
panel_clock_hz = "spec:docs/ARCHITECTURE.md#fixture"
h_front_porch = "spec:docs/ARCHITECTURE.md#fixture"
h_back_porch = "spec:docs/ARCHITECTURE.md#fixture"
h_pulse_width = "spec:docs/ARCHITECTURE.md#fixture"
v_front_porch = "spec:docs/ARCHITECTURE.md#fixture"
v_back_porch = "spec:docs/ARCHITECTURE.md#fixture"
v_pulse_width = "spec:docs/ARCHITECTURE.md#fixture"
te_enabled = "spec:docs/ARCHITECTURE.md#fixture"
early_fb_base = "spec:docs/ARCHITECTURE.md#fixture"
early_fb_size = "spec:docs/ARCHITECTURE.md#fixture"
early_fb_width = "spec:docs/ARCHITECTURE.md#fixture"
early_fb_height = "spec:docs/ARCHITECTURE.md#fixture"
early_fb_bpp = "spec:docs/ARCHITECTURE.md#fixture"
early_fb_stride = "spec:docs/ARCHITECTURE.md#fixture"
early_fb_pixel_format = "spec:docs/ARCHITECTURE.md#fixture"

[touch]
ic = "GT9886"
compatible = "goodix,gt9889"
i2c_bus = "qupv3_se19_i2c"
i2c_base = "0xc88000"
i2c_size = "0x4000"
i2c_compatible = "qcom,geni-i2c"
i2c_clock = "GCC_QUPV3_WRAP2_S2_CLK"
i2c_clock_hz = 100000
i2c_irq_gic_spi = 584
i2c_max_transfer = 256
register_addr_bytes = 2
i2c_addr = 0x5d
reset_gpio = 54
irq_gpio = 122
vdd_gpio = 98
avdd_gpio = 100
irq_flags = 2
vtouch_load = 600000
panel_max_id = 10
panel_max_x = 1079
panel_max_y = 2339
panel_max_w = 127
panel_max_p = 127
panel_max_fod = 127
cfg_name = "goodix_gt9886_cfg_f11.bin"
fw_name = "goodix_gt9886_fw_f11.bin"
sensor0_limit_name = "goodix_gt9886_limit_f11_second.tporder"
sensor1_limit_name = "goodix_gt9886_limit_f11_first.tporder"
power_on_delay_us = 300000
power_off_delay_us = 5000
reset_assert_us = 2000
reset_release_ms = 100
reset_assert_level = 0
reset_release_level = 1
irq_gpio_init_level = 1
pinctrl_active_drive_strength = 16
pinctrl_active_bias_pull_up = true
pinctrl_suspend_int_drive_strength = 16
pinctrl_suspend_int_input_enable = true
pinctrl_suspend_reset_drive_strength = 16
pinctrl_suspend_reset_bias_disable = true
pinctrl_suspend_reset_output_high = true

[touch.sources]
ic = "spec:docs/ARCHITECTURE.md#fixture"
compatible = "spec:docs/ARCHITECTURE.md#fixture"
i2c_bus = "spec:docs/ARCHITECTURE.md#fixture"
i2c_base = "spec:docs/ARCHITECTURE.md#fixture"
i2c_size = "spec:docs/ARCHITECTURE.md#fixture"
i2c_compatible = "spec:docs/ARCHITECTURE.md#fixture"
i2c_clock = "spec:docs/ARCHITECTURE.md#fixture"
i2c_clock_hz = "spec:docs/ARCHITECTURE.md#fixture"
i2c_irq_gic_spi = "spec:docs/ARCHITECTURE.md#fixture"
i2c_max_transfer = "spec:docs/ARCHITECTURE.md#fixture"
register_addr_bytes = "spec:docs/ARCHITECTURE.md#fixture"
i2c_addr = "spec:docs/ARCHITECTURE.md#fixture"
reset_gpio = "spec:docs/ARCHITECTURE.md#fixture"
irq_gpio = "spec:docs/ARCHITECTURE.md#fixture"
vdd_gpio = "spec:docs/ARCHITECTURE.md#fixture"
avdd_gpio = "spec:docs/ARCHITECTURE.md#fixture"
irq_flags = "spec:docs/ARCHITECTURE.md#fixture"
vtouch_load = "spec:docs/ARCHITECTURE.md#fixture"
panel_max_id = "spec:docs/ARCHITECTURE.md#fixture"
panel_max_x = "spec:docs/ARCHITECTURE.md#fixture"
panel_max_y = "spec:docs/ARCHITECTURE.md#fixture"
panel_max_w = "spec:docs/ARCHITECTURE.md#fixture"
panel_max_p = "spec:docs/ARCHITECTURE.md#fixture"
panel_max_fod = "spec:docs/ARCHITECTURE.md#fixture"
cfg_name = "spec:docs/ARCHITECTURE.md#fixture"
fw_name = "spec:docs/ARCHITECTURE.md#fixture"
sensor0_limit_name = "spec:docs/ARCHITECTURE.md#fixture"
sensor1_limit_name = "spec:docs/ARCHITECTURE.md#fixture"
power_on_delay_us = "spec:docs/ARCHITECTURE.md#fixture"
power_off_delay_us = "spec:docs/ARCHITECTURE.md#fixture"
reset_assert_us = "spec:docs/ARCHITECTURE.md#fixture"
reset_release_ms = "spec:docs/ARCHITECTURE.md#fixture"
reset_assert_level = "spec:docs/ARCHITECTURE.md#fixture"
reset_release_level = "spec:docs/ARCHITECTURE.md#fixture"
irq_gpio_init_level = "spec:docs/ARCHITECTURE.md#fixture"
pinctrl_active_drive_strength = "spec:docs/ARCHITECTURE.md#fixture"
pinctrl_active_bias_pull_up = "spec:docs/ARCHITECTURE.md#fixture"
pinctrl_suspend_int_drive_strength = "spec:docs/ARCHITECTURE.md#fixture"
pinctrl_suspend_int_input_enable = "spec:docs/ARCHITECTURE.md#fixture"
pinctrl_suspend_reset_drive_strength = "spec:docs/ARCHITECTURE.md#fixture"
pinctrl_suspend_reset_bias_disable = "spec:docs/ARCHITECTURE.md#fixture"
pinctrl_suspend_reset_output_high = "spec:docs/ARCHITECTURE.md#fixture"

[power]
spmi_controller = "qcom,spmi-pmic-arb"
spmi_arb_base = "0xc440000"
spmi_arb_core_size = "0x1100"
spmi_arb_chnls_base = "0xc600000"
spmi_arb_chnls_size = "0x2000000"
spmi_arb_obsrvr_base = "0xe600000"
spmi_arb_obsrvr_size = "0x100000"
spmi_arb_cnfg_base = "0xc40a000"
spmi_arb_cnfg_size = "0x26000"
spmi_arb_ee = 0
pmic = "pm8150"
pmic_spmi_usid = 0
pon_compatible = "qcom,pm8998-pon"
pon_reg = "0x800"
pon_bootloader_mode = "0x2"
pon_recovery_mode = "0x1"
pon_debounce_us = 15625
pon_block_size = "0x100"
pon_rev2_offset = "0x01"
pon_spare_offset = "0x8f"
pon_spare_top_bit = 7
pon_spare_reason_shift = 1
pon_reset_ctl_offset = "0x5a"
pon_reset_ctl2_offset = "0x5b"
pon_reset_enable_bit = 7
pon_reset_type_mask = "0x0f"
pon_reset_type_warm = 1
pon_reset_type_shutdown = 4
pon_reset_type_hard = 7
pon_enable_delay_min_us = 100
pon_enable_delay_max_us = 1000
rtc_compatible = "qcom,pm8941-rtc"
rtc_reg = "0x6000"
rtc_alarm_reg = "0x6100"
rtc_block_size = "0x100"
rtc_ctrl_offset = "0x46"
rtc_write_offset = "0x40"
rtc_read_offset = "0x48"
rtc_alarm_ctrl_offset = "0x46"
rtc_enable_bit = 7
rtc_alarm_enable_bit = 7
rtc_time_reg_bytes = 4
charger_pmic = "pm8150b"
charger_spmi_usid = 2
charger_compatible = "qcom,qpnp-smb5"
usb_icl_ua = 2800000
usb_in_voltage_adc = "ADC_USB_IN_V_16"
usb_in_current_adc = "ADC_USB_IN_I"
fuel_gauge_compatible = "qcom,fg-gen4"
smb5_chgr_base = "0x1000"
smb5_dcdc_base = "0x1100"
smb5_usbin_base = "0x1300"
smb5_int_rt_sts_offset = "0x10"
smb5_batt_charger_status_1_offset = "0x06"
smb5_batt_charger_status_mask = "0x07"
smb5_charging_enable_cmd_offset = "0x42"
smb5_icl_max_status_offset = "0x06"
smb5_aicl_icl_status_offset = "0x08"
smb5_power_path_status_offset = "0x0b"
smb5_apsd_status_offset = "0x07"
smb5_apsd_result_offset = "0x08"
smb5_apsd_result_mask = "0x7f"
smb5_apsd_qc3_bit = "0x40"
smb5_apsd_qc2_bit = "0x20"
smb5_apsd_float_bit = "0x10"
smb5_apsd_dcp_bit = "0x08"
smb5_apsd_cdp_bit = "0x04"
smb5_apsd_ocp_bit = "0x02"
smb5_apsd_sdp_bit = "0x01"
smb5_usbin_cmd_il_offset = "0x40"
smb5_usbin_current_limit_cfg_offset = "0x70"
fg_batt_soc_base = "0x4000"
fg_batt_info_base = "0x4100"
fg_rradc_base = "0x4200"
fg_mem_if_base = "0x4300"
fg_batt_soc_int_rt_sts_offset = "0x10"
fg_monotonic_soc_offset = "0x09"
fg_monotonic_soc_cp_offset = "0x0a"
fg_batt_temp_sts_offset = "0x06"
fg_sys_batt_offset = "0x07"
fg_fg_sts_offset = "0x09"
fg_int_rt_sts_offset = "0x10"
fg_rradc_int_rt_sts_offset = "0x10"
fg_vbatt_lsb_offset = "0xa0"
fg_ibatt_lsb_offset = "0xa2"
fg_vbatt_cp_lsb_offset = "0xa6"
fg_ibatt_cp_lsb_offset = "0xa8"
smb5_charging_enable_cmd_bit = 0
smb5_power_path_usbin_suspend_bit = 6
smb5_power_path_use_usbin_bit = 4
smb5_power_path_use_dcin_bit = 3
smb5_power_path_valid_input_bit = 0
smb5_apsd_qc_charger_bit = 1
smb5_apsd_dtc_done_bit = 0
smb5_usbin_plugin_rt_sts_bit = 4
smb5_usbin_suspend_bit = 0
smb5_icl_min_ua = 0
smb5_icl_max_ua = 5000000
smb5_icl_step_ua = 50000
smb5_sdp_100ma_ua = 100000
smb5_sdp_ua = 500000
smb5_cdp_ua = 1500000
smb5_hvdcp2_ua = 1500000
smb5_dcp_ua = 1600000
smb5_hvdcp_ua = 2800000
fg_soc_ready_bit = 1
fg_msoc_empty_bit = 5
fg_batt_temp_too_hot_bit = 7
fg_batt_temp_hot_bit = 6
fg_batt_temp_cold_bit = 5
fg_batt_temp_too_cold_bit = 4
fg_batt_temp_delta_bit = 1
fg_batt_temp_avail_bit = 0
fg_batt_rem_latch_bit = 4
fg_batt_missing_hw_bit = 2
fg_batt_missing_alg_bit = 1
fg_batt_missing_cmp_bit = 0
fg_wd_reset_bit = 7
fg_crg_trm_bit = 0
fg_gen4_bt_attn_bit = 5
fg_gen4_wdog_exp_bit = 4
fg_gen4_esr_delta_bit = 3
fg_gen4_esr_pulse_pre_bit = 2
fg_gen4_vbt_prd_delta_bit = 1
fg_gen4_vbt_low_bit = 0
fg_rradc_bt_miss_bit = 0
fg_shadow_read_max_tries = 5
fg_vbatt_uv_numr = 122070
fg_vbatt_uv_denr = 1000
fg_ibatt_ua_numr = 488281
fg_ibatt_ua_denr = 1000
fg_full_capacity_pct = 100
fg_full_soc_raw = 255
fg_batt_temp_sign_index = 9
fg_batt_temp_deci_numr = 100
fg_batt_temp_deci_denr = 40

[power.sources]
spmi_controller = "spec:docs/ARCHITECTURE.md#fixture"
spmi_arb_base = "spec:docs/ARCHITECTURE.md#fixture"
spmi_arb_core_size = "spec:docs/ARCHITECTURE.md#fixture"
spmi_arb_chnls_base = "spec:docs/ARCHITECTURE.md#fixture"
spmi_arb_chnls_size = "spec:docs/ARCHITECTURE.md#fixture"
spmi_arb_obsrvr_base = "spec:docs/ARCHITECTURE.md#fixture"
spmi_arb_obsrvr_size = "spec:docs/ARCHITECTURE.md#fixture"
spmi_arb_cnfg_base = "spec:docs/ARCHITECTURE.md#fixture"
spmi_arb_cnfg_size = "spec:docs/ARCHITECTURE.md#fixture"
spmi_arb_ee = "spec:docs/ARCHITECTURE.md#fixture"
pmic = "spec:docs/ARCHITECTURE.md#fixture"
pmic_spmi_usid = "spec:docs/ARCHITECTURE.md#fixture"
pon_compatible = "spec:docs/ARCHITECTURE.md#fixture"
pon_reg = "spec:docs/ARCHITECTURE.md#fixture"
pon_bootloader_mode = "spec:docs/ARCHITECTURE.md#fixture"
pon_recovery_mode = "spec:docs/ARCHITECTURE.md#fixture"
pon_debounce_us = "spec:docs/ARCHITECTURE.md#fixture"
pon_block_size = "spec:docs/ARCHITECTURE.md#fixture"
pon_rev2_offset = "spec:docs/ARCHITECTURE.md#fixture"
pon_spare_offset = "spec:docs/ARCHITECTURE.md#fixture"
pon_spare_top_bit = "spec:docs/ARCHITECTURE.md#fixture"
pon_spare_reason_shift = "spec:docs/ARCHITECTURE.md#fixture"
pon_reset_ctl_offset = "spec:docs/ARCHITECTURE.md#fixture"
pon_reset_ctl2_offset = "spec:docs/ARCHITECTURE.md#fixture"
pon_reset_enable_bit = "spec:docs/ARCHITECTURE.md#fixture"
pon_reset_type_mask = "spec:docs/ARCHITECTURE.md#fixture"
pon_reset_type_warm = "spec:docs/ARCHITECTURE.md#fixture"
pon_reset_type_shutdown = "spec:docs/ARCHITECTURE.md#fixture"
pon_reset_type_hard = "spec:docs/ARCHITECTURE.md#fixture"
pon_enable_delay_min_us = "spec:docs/ARCHITECTURE.md#fixture"
pon_enable_delay_max_us = "spec:docs/ARCHITECTURE.md#fixture"
rtc_compatible = "spec:docs/ARCHITECTURE.md#fixture"
rtc_reg = "spec:docs/ARCHITECTURE.md#fixture"
rtc_alarm_reg = "spec:docs/ARCHITECTURE.md#fixture"
rtc_block_size = "spec:docs/ARCHITECTURE.md#fixture"
rtc_ctrl_offset = "spec:docs/ARCHITECTURE.md#fixture"
rtc_write_offset = "spec:docs/ARCHITECTURE.md#fixture"
rtc_read_offset = "spec:docs/ARCHITECTURE.md#fixture"
rtc_alarm_ctrl_offset = "spec:docs/ARCHITECTURE.md#fixture"
rtc_enable_bit = "spec:docs/ARCHITECTURE.md#fixture"
rtc_alarm_enable_bit = "spec:docs/ARCHITECTURE.md#fixture"
rtc_time_reg_bytes = "spec:docs/ARCHITECTURE.md#fixture"
charger_pmic = "spec:docs/ARCHITECTURE.md#fixture"
charger_spmi_usid = "spec:docs/ARCHITECTURE.md#fixture"
charger_compatible = "spec:docs/ARCHITECTURE.md#fixture"
usb_icl_ua = "spec:docs/ARCHITECTURE.md#fixture"
usb_in_voltage_adc = "spec:docs/ARCHITECTURE.md#fixture"
usb_in_current_adc = "spec:docs/ARCHITECTURE.md#fixture"
fuel_gauge_compatible = "spec:docs/ARCHITECTURE.md#fixture"
smb5_chgr_base = "spec:docs/ARCHITECTURE.md#fixture"
smb5_dcdc_base = "spec:docs/ARCHITECTURE.md#fixture"
smb5_usbin_base = "spec:docs/ARCHITECTURE.md#fixture"
smb5_int_rt_sts_offset = "spec:docs/ARCHITECTURE.md#fixture"
smb5_batt_charger_status_1_offset = "spec:docs/ARCHITECTURE.md#fixture"
smb5_batt_charger_status_mask = "spec:docs/ARCHITECTURE.md#fixture"
smb5_charging_enable_cmd_offset = "spec:docs/ARCHITECTURE.md#fixture"
smb5_icl_max_status_offset = "spec:docs/ARCHITECTURE.md#fixture"
smb5_aicl_icl_status_offset = "spec:docs/ARCHITECTURE.md#fixture"
smb5_power_path_status_offset = "spec:docs/ARCHITECTURE.md#fixture"
smb5_apsd_status_offset = "spec:docs/ARCHITECTURE.md#fixture"
smb5_apsd_result_offset = "spec:docs/ARCHITECTURE.md#fixture"
smb5_apsd_result_mask = "spec:docs/ARCHITECTURE.md#fixture"
smb5_apsd_qc3_bit = "spec:docs/ARCHITECTURE.md#fixture"
smb5_apsd_qc2_bit = "spec:docs/ARCHITECTURE.md#fixture"
smb5_apsd_float_bit = "spec:docs/ARCHITECTURE.md#fixture"
smb5_apsd_dcp_bit = "spec:docs/ARCHITECTURE.md#fixture"
smb5_apsd_cdp_bit = "spec:docs/ARCHITECTURE.md#fixture"
smb5_apsd_ocp_bit = "spec:docs/ARCHITECTURE.md#fixture"
smb5_apsd_sdp_bit = "spec:docs/ARCHITECTURE.md#fixture"
smb5_usbin_cmd_il_offset = "spec:docs/ARCHITECTURE.md#fixture"
smb5_usbin_current_limit_cfg_offset = "spec:docs/ARCHITECTURE.md#fixture"
fg_batt_soc_base = "spec:docs/ARCHITECTURE.md#fixture"
fg_batt_info_base = "spec:docs/ARCHITECTURE.md#fixture"
fg_rradc_base = "spec:docs/ARCHITECTURE.md#fixture"
fg_mem_if_base = "spec:docs/ARCHITECTURE.md#fixture"
fg_batt_soc_int_rt_sts_offset = "spec:docs/ARCHITECTURE.md#fixture"
fg_monotonic_soc_offset = "spec:docs/ARCHITECTURE.md#fixture"
fg_monotonic_soc_cp_offset = "spec:docs/ARCHITECTURE.md#fixture"
fg_batt_temp_sts_offset = "spec:docs/ARCHITECTURE.md#fixture"
fg_sys_batt_offset = "spec:docs/ARCHITECTURE.md#fixture"
fg_fg_sts_offset = "spec:docs/ARCHITECTURE.md#fixture"
fg_int_rt_sts_offset = "spec:docs/ARCHITECTURE.md#fixture"
fg_rradc_int_rt_sts_offset = "spec:docs/ARCHITECTURE.md#fixture"
fg_vbatt_lsb_offset = "spec:docs/ARCHITECTURE.md#fixture"
fg_ibatt_lsb_offset = "spec:docs/ARCHITECTURE.md#fixture"
fg_vbatt_cp_lsb_offset = "spec:docs/ARCHITECTURE.md#fixture"
fg_ibatt_cp_lsb_offset = "spec:docs/ARCHITECTURE.md#fixture"
smb5_charging_enable_cmd_bit = "spec:docs/ARCHITECTURE.md#fixture"
smb5_power_path_usbin_suspend_bit = "spec:docs/ARCHITECTURE.md#fixture"
smb5_power_path_use_usbin_bit = "spec:docs/ARCHITECTURE.md#fixture"
smb5_power_path_use_dcin_bit = "spec:docs/ARCHITECTURE.md#fixture"
smb5_power_path_valid_input_bit = "spec:docs/ARCHITECTURE.md#fixture"
smb5_apsd_qc_charger_bit = "spec:docs/ARCHITECTURE.md#fixture"
smb5_apsd_dtc_done_bit = "spec:docs/ARCHITECTURE.md#fixture"
smb5_usbin_plugin_rt_sts_bit = "spec:docs/ARCHITECTURE.md#fixture"
smb5_usbin_suspend_bit = "spec:docs/ARCHITECTURE.md#fixture"
smb5_icl_min_ua = "spec:docs/ARCHITECTURE.md#fixture"
smb5_icl_max_ua = "spec:docs/ARCHITECTURE.md#fixture"
smb5_icl_step_ua = "spec:docs/ARCHITECTURE.md#fixture"
smb5_sdp_100ma_ua = "spec:docs/ARCHITECTURE.md#fixture"
smb5_sdp_ua = "spec:docs/ARCHITECTURE.md#fixture"
smb5_cdp_ua = "spec:docs/ARCHITECTURE.md#fixture"
smb5_hvdcp2_ua = "spec:docs/ARCHITECTURE.md#fixture"
smb5_dcp_ua = "spec:docs/ARCHITECTURE.md#fixture"
smb5_hvdcp_ua = "spec:docs/ARCHITECTURE.md#fixture"
fg_soc_ready_bit = "spec:docs/ARCHITECTURE.md#fixture"
fg_msoc_empty_bit = "spec:docs/ARCHITECTURE.md#fixture"
fg_batt_temp_too_hot_bit = "spec:docs/ARCHITECTURE.md#fixture"
fg_batt_temp_hot_bit = "spec:docs/ARCHITECTURE.md#fixture"
fg_batt_temp_cold_bit = "spec:docs/ARCHITECTURE.md#fixture"
fg_batt_temp_too_cold_bit = "spec:docs/ARCHITECTURE.md#fixture"
fg_batt_temp_delta_bit = "spec:docs/ARCHITECTURE.md#fixture"
fg_batt_temp_avail_bit = "spec:docs/ARCHITECTURE.md#fixture"
fg_batt_rem_latch_bit = "spec:docs/ARCHITECTURE.md#fixture"
fg_batt_missing_hw_bit = "spec:docs/ARCHITECTURE.md#fixture"
fg_batt_missing_alg_bit = "spec:docs/ARCHITECTURE.md#fixture"
fg_batt_missing_cmp_bit = "spec:docs/ARCHITECTURE.md#fixture"
fg_wd_reset_bit = "spec:docs/ARCHITECTURE.md#fixture"
fg_crg_trm_bit = "spec:docs/ARCHITECTURE.md#fixture"
fg_gen4_bt_attn_bit = "spec:docs/ARCHITECTURE.md#fixture"
fg_gen4_wdog_exp_bit = "spec:docs/ARCHITECTURE.md#fixture"
fg_gen4_esr_delta_bit = "spec:docs/ARCHITECTURE.md#fixture"
fg_gen4_esr_pulse_pre_bit = "spec:docs/ARCHITECTURE.md#fixture"
fg_gen4_vbt_prd_delta_bit = "spec:docs/ARCHITECTURE.md#fixture"
fg_gen4_vbt_low_bit = "spec:docs/ARCHITECTURE.md#fixture"
fg_rradc_bt_miss_bit = "spec:docs/ARCHITECTURE.md#fixture"
fg_shadow_read_max_tries = "spec:docs/ARCHITECTURE.md#fixture"
fg_vbatt_uv_numr = "spec:docs/ARCHITECTURE.md#fixture"
fg_vbatt_uv_denr = "spec:docs/ARCHITECTURE.md#fixture"
fg_ibatt_ua_numr = "spec:docs/ARCHITECTURE.md#fixture"
fg_ibatt_ua_denr = "spec:docs/ARCHITECTURE.md#fixture"
fg_full_capacity_pct = "spec:docs/ARCHITECTURE.md#fixture"
fg_full_soc_raw = "spec:docs/ARCHITECTURE.md#fixture"
fg_batt_temp_sign_index = "spec:docs/ARCHITECTURE.md#fixture"
fg_batt_temp_deci_numr = "spec:docs/ARCHITECTURE.md#fixture"
fg_batt_temp_deci_denr = "spec:docs/ARCHITECTURE.md#fixture"

[keys]
power_source = "pm8150_pon_kpdpwr"
power_code = "KEY_POWER"
volume_up_source = "pm8150_gpio6"
volume_up_active_low = true
volume_up_debounce_ms = 15
volume_up_code = "KEY_VOLUMEUP"
volume_down_source = "pm8150_pon_resin"
volume_down_code = "KEY_VOLUMEDOWN"

[keys.sources]
power_source = "spec:docs/ARCHITECTURE.md#fixture"
power_code = "spec:docs/ARCHITECTURE.md#fixture"
volume_up_source = "spec:docs/ARCHITECTURE.md#fixture"
volume_up_active_low = "spec:docs/ARCHITECTURE.md#fixture"
volume_up_debounce_ms = "spec:docs/ARCHITECTURE.md#fixture"
volume_up_code = "spec:docs/ARCHITECTURE.md#fixture"
volume_down_source = "spec:docs/ARCHITECTURE.md#fixture"
volume_down_code = "spec:docs/ARCHITECTURE.md#fixture"

[usb]
controller = "qcom,sm8150-dwc3"
dwc3_compatible = "snps,dwc3"
dwc3_base = "0xa600000"
dwc3_size = "0xcd00"
wrapper_base = "0xa6f8800"
wrapper_size = "0x400"
mode = "device"
max_speed = "high-speed"
phys = ["usb2_phy0", "usb_nop_phy"]
gadget = "cdc-ecm"
reset_name = "GCC_USB30_PRIM_BCR"
clocks = ["gcc_cfg_noc_usb3_prim_axi_clk"]
assigned_mock_utmi_hz = 19200000
assigned_master_hz = 200000000
dis_u2_susphy_quirk = true
dis_enblslpm_quirk = true
hs_phy = "usb2_phy0"
hs_phy_compatible = "qcom,sm8150-usb-hs-phy"
hs_phy_base = "0x88e2000"
hs_phy_size = "0x400"
hs_phy_clock = "RPMH_CXO_CLK"
hs_phy_reset_name = "GCC_QUSB2PHY_PRIM_BCR"
hs_phy_param_override = ["0x83:0x70"]
host_address = "192.168.7.1"
device_address = "192.168.7.2"
log_udp_port = 5140

[usb.sources]
controller = "spec:docs/ARCHITECTURE.md#fixture"
dwc3_compatible = "spec:docs/ARCHITECTURE.md#fixture"
dwc3_base = "spec:docs/ARCHITECTURE.md#fixture"
dwc3_size = "spec:docs/ARCHITECTURE.md#fixture"
wrapper_base = "spec:docs/ARCHITECTURE.md#fixture"
wrapper_size = "spec:docs/ARCHITECTURE.md#fixture"
mode = "spec:docs/ARCHITECTURE.md#fixture"
max_speed = "spec:docs/ARCHITECTURE.md#fixture"
phys = "spec:docs/ARCHITECTURE.md#fixture"
gadget = "spec:docs/ARCHITECTURE.md#fixture"
reset_name = "spec:docs/ARCHITECTURE.md#fixture"
clocks = "spec:docs/ARCHITECTURE.md#fixture"
assigned_mock_utmi_hz = "spec:docs/ARCHITECTURE.md#fixture"
assigned_master_hz = "spec:docs/ARCHITECTURE.md#fixture"
dis_u2_susphy_quirk = "spec:docs/ARCHITECTURE.md#fixture"
dis_enblslpm_quirk = "spec:docs/ARCHITECTURE.md#fixture"
hs_phy = "spec:docs/ARCHITECTURE.md#fixture"
hs_phy_compatible = "spec:docs/ARCHITECTURE.md#fixture"
hs_phy_base = "spec:docs/ARCHITECTURE.md#fixture"
hs_phy_size = "spec:docs/ARCHITECTURE.md#fixture"
hs_phy_clock = "spec:docs/ARCHITECTURE.md#fixture"
hs_phy_reset_name = "spec:docs/ARCHITECTURE.md#fixture"
hs_phy_param_override = "spec:docs/ARCHITECTURE.md#fixture"
host_address = "spec:docs/ARCHITECTURE.md#fixture"
device_address = "spec:docs/ARCHITECTURE.md#fixture"
log_udp_port = "spec:docs/ARCHITECTURE.md#fixture"

[wifi]
chip = "WCN3990"
transport = "snoc"
compatible = "qcom,wcn3990-wifi"
base = "0x18800000"
memory_region = "wlan_mem"
memory_base = "0x8bc00000"
memory_size = "0x180000"
clocks = ["cxo_ref_clk_pin", "qdss"]
supplies = ["vdd-0.8-cx-mx", "vdd-1.8-xo"]
firmware_group = "wifi"

[wifi.sources]
chip = "spec:docs/ARCHITECTURE.md#fixture"
transport = "spec:docs/ARCHITECTURE.md#fixture"
compatible = "spec:docs/ARCHITECTURE.md#fixture"
base = "spec:docs/ARCHITECTURE.md#fixture"
memory_region = "spec:docs/ARCHITECTURE.md#fixture"
memory_base = "spec:docs/ARCHITECTURE.md#fixture"
memory_size = "spec:docs/ARCHITECTURE.md#fixture"
clocks = "spec:docs/ARCHITECTURE.md#fixture"
supplies = "spec:docs/ARCHITECTURE.md#fixture"
firmware_group = "spec:docs/ARCHITECTURE.md#fixture"

[bluetooth]
chip = "WCN3990"
bus = "qupv3_se12_2uart"
transport = "h4bc"
compatible = "qca,wcn3990"
driver_compatible = "qcom,wcn3990-bt"
uart_base = "0xa90000"
uart_clock = "GCC_QUPV3_WRAP1_S4_CLK"
core_supply = "pm8150_l7"
core_supply_uv = 1800000
pa_supply = "pm8150l_l2"
pa_supply_uv = 1304000
ldo_supply = "pm8150l_l11"
ldo_supply_uv = 3312000
firmware_group = "bt"

[bluetooth.sources]
chip = "spec:docs/ARCHITECTURE.md#fixture"
bus = "spec:docs/ARCHITECTURE.md#fixture"
transport = "spec:docs/ARCHITECTURE.md#fixture"
compatible = "spec:docs/ARCHITECTURE.md#fixture"
driver_compatible = "spec:docs/ARCHITECTURE.md#fixture"
uart_base = "spec:docs/ARCHITECTURE.md#fixture"
uart_clock = "spec:docs/ARCHITECTURE.md#fixture"
core_supply = "spec:docs/ARCHITECTURE.md#fixture"
core_supply_uv = "spec:docs/ARCHITECTURE.md#fixture"
pa_supply = "spec:docs/ARCHITECTURE.md#fixture"
pa_supply_uv = "spec:docs/ARCHITECTURE.md#fixture"
ldo_supply = "spec:docs/ARCHITECTURE.md#fixture"
ldo_supply_uv = "spec:docs/ARCHITECTURE.md#fixture"
firmware_group = "spec:docs/ARCHITECTURE.md#fixture"
"""

    FIRMWARE_FIXTURE = """\
schema_version = 1

[groups.wifi]
destination = "/usr/local/share/firmware/wifi"
mode = "0644"
owner = "root:wheel"
"""

    def _make_repo(self, root: Path) -> None:
        for rel in check.REQUIRED_FILES:
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            if rel == "boards/raphael/board.toml":
                path.write_text(self.BOARD_FIXTURE, encoding="utf-8")
            elif rel == "boards/raphael/firmware.toml":
                path.write_text(self.FIRMWARE_FIXTURE, encoding="utf-8")
            else:
                path.write_text("placeholder\n", encoding="utf-8")
        (root / "tools").mkdir(exist_ok=True)
        (root / "inputs").mkdir(exist_ok=True)
        (root / "inputs" / ".gitkeep").write_text("", encoding="utf-8")
        profiles = root / "boards" / "profiles"
        profiles.mkdir(parents=True)
        for name in check.PROFILE_NAMES:
            (profiles / f"{name}.toml").write_text(
                f'schema_version = 1\nname = "{name}"\npurpose = "fixture {name} profile"\n'
                "bootargs = []\n",
                encoding="utf-8",
            )
        (root / "boards" / "raphael" / "modules.toml").write_text(
            "schema_version = 1\n\n[profiles]\ndaily = []\ndebug = []\nrecovery = []\n",
            encoding="utf-8",
        )
        for name in check.REQUIRED_SUBSYSTEMS:
            manifest = root / "kernel" / "subsystems" / name / "manifest.toml"
            manifest.parent.mkdir(parents=True, exist_ok=True)
            manifest.write_text(
                "schema_version = 1\n"
                f'name = "{name}"\n'
                'status = "todo"\n'
                f'description = "fixture {name} subsystem"\n'
                "depends = []\n"
                "modules = []\n"
                "host_tests = []\n"
                "device_smoke = []\n"
                "boot_args = []\n"
                "evidence = []\n"
                f'next_action = "fixture {name} action"\n'
                "limits = []\n",
                encoding="utf-8",
            )

    def test_clean_fixture_passes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_repo(root)
            self.assertEqual(check.run_checks(root), [])

    def test_bad_fixture_reports_all(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_repo(root)
            (root / "tools" / "stage-old.sh").write_text("#!/bin/sh\n", encoding="utf-8")
            (root / "boards" / "profiles" / "daily.toml").write_text(
                'schema_version = 1\nname = "daily"\npurpose = "bad fixture"\n'
                'bootargs = ["cpus=8", "wifi_loud=1"]\n',
                encoding="utf-8",
            )
            errors = check.run_checks(root)
            joined = "\n".join(errors)
            self.assertIn("stage-old.sh", joined)
            self.assertIn("wifi_loud=1", joined)

    def test_bad_touch_fixture_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_repo(root)
            board = root / "boards" / "raphael" / "board.toml"
            text = board.read_text(encoding="utf-8")
            self.assertIn("reset_assert_us = 2000\n", text)
            board.write_text(
                text.replace("reset_assert_us = 2000\n", "", 1),
                encoding="utf-8",
            )
            errors = check.run_checks(root)
            self.assertTrue(
                any("[touch].reset_assert_us must be a non-negative integer" in e for e in errors),
                errors,
            )

            board.write_text(self.BOARD_FIXTURE, encoding="utf-8")
            text = board.read_text(encoding="utf-8")
            source_line = 'reset_assert_us = "spec:docs/ARCHITECTURE.md#fixture"\n'
            self.assertIn(source_line, text)
            board.write_text(text.replace(source_line, "", 1), encoding="utf-8")
            errors = check.run_checks(root)
            self.assertTrue(
                any("[touch.sources] missing source for reset_assert_us" in e for e in errors),
                errors,
            )

    def test_bad_power_charger_fg_fixture_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_repo(root)
            board = root / "boards" / "raphael" / "board.toml"
            text = board.read_text(encoding="utf-8")
            self.assertIn("fg_ibatt_ua_numr = 488281\n", text)
            board.write_text(
                text.replace("fg_ibatt_ua_numr = 488281\n", "", 1),
                encoding="utf-8",
            )
            errors = check.run_checks(root)
            self.assertTrue(
                any("[power].fg_ibatt_ua_numr must be a non-negative integer" in e for e in errors),
                errors,
            )

            board.write_text(self.BOARD_FIXTURE, encoding="utf-8")
            text = board.read_text(encoding="utf-8")
            source_line = 'fg_ibatt_ua_numr = "spec:docs/ARCHITECTURE.md#fixture"\n'
            self.assertIn(source_line, text)
            board.write_text(text.replace(source_line, "", 1), encoding="utf-8")
            errors = check.run_checks(root)
            self.assertTrue(
                any("[power.sources] missing source for fg_ibatt_ua_numr" in e for e in errors),
                errors,
            )

    def test_invalid_toml_is_reported(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._make_repo(root)
            (root / "board.toml").write_text("not = [valid", encoding="utf-8")
            errors = check.run_checks(root)
            self.assertTrue(any("invalid TOML board.toml" in e for e in errors))


if __name__ == "__main__":
    unittest.main()
