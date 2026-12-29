# SM8150/raphael PM8150B charger + FG gen4 portable core (T-M2-08)

<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->

`drivers/soc/sm8150/charger-fg` is the pure C11 `platform` subsystem core for
the PM8150B SMB5 charger and FG gen4 fuel gauge on raphael (`T-M2-08`). It
owns register-level status reads, a minimal USB input-current selection policy,
a strictly whitelisted charger control write surface, and FG gen4 status /
MSOC / VBAT / IBATT reads with unit conversion. It contains no SPMI/MMIO
transport, IOKit, interrupts, locks, allocation, libc calls or timing state;
kernel glue later supplies SPMI byte read/write callbacks.

## Files

- `include/sm8150_charger_fg.h` — exported C11 API, error/state/charger-type
  enums and source/behavior documentation.
- `include/sm8150_charger_fg_facts.h` — board facts mirrored from
  `boards/raphael/board.toml [power]` (test-synced; never edit independently).
- `src/sm8150_charger_fg.c` — pure implementation and link-check marker.
- `tests/test_charger_fg.c` — host tests (`sm8150_charger_fg_host`).
- `module.json` — module contract (`subsystem = "platform"`, no depends,
  exports both headers, link-check symbol `sm8150_charger_read_status`,
  marker `raphael-ios18-sm8150-charger-fg-module`).

## Source selection and constants

Pinned reference pins (`pins/linux-reference.toml`, paths verified HTTP 200 at
the pinned commits):

- Mainline Linux v6.12 commit `adc218676eef25575469234709c2d87185ca223a` has
  no qcom SMB5 or FG gen4 power-supply driver (only unrelated PMIC drivers
  such as `qcom_smbb.c`/`qcom_pmi8998_charger.c` do not describe PM8150B), so
  the pinned raphael-dts vendor commit
  `59220a048d04516e7fe1dfc094507930166a1e60` is authoritative:
  - SMB5: `drivers/power/supply/qcom/smb5-reg.h`,
    `drivers/power/supply/qcom/smb5-lib.h`,
    `drivers/power/supply/qcom/smb5-lib.c`,
    `drivers/power/supply/qcom/qpnp-smb5.c`;
  - FG gen4: `drivers/power/supply/qcom/fg-reg.h`,
    `drivers/power/supply/qcom/fg-core.h`,
    `drivers/power/supply/qcom/fg-util.c`,
    `drivers/power/supply/qcom/qpnp-fg-gen4.c`;
  - DTS: `arch/arm64/boot/dts/qcom/pm8150b.dtsi` and
    `arch/arm64/boot/dts/qcom/xiaomi/overlay/raphael/raphael-sm8150.dtsi`.

SMB5 facts (all in `board.toml [power]` / facts header with per-field pinned
source lines):

| Fact | Value/rule | Pinned source |
| --- | --- | --- |
| PM8150B SPMI USID (charger + FG) | `2` | `pm8150b.dtsi:22-24`; board `charger_spmi_usid` |
| SMB5 peripheral bases | CHGR `0x1000`, DCDC `0x1100`, USBIN `0x1300` | `smb5-reg.h:18-21` |
| Interrupt status offset | `0x10` | `smb5-reg.h:31` |
| Charge state register/mask | `CHGR+0x06`, mask `0x07` (INHIBIT..DISABLE 0..7) | `smb5-reg.h:36-47`; `smb5-lib.c:2718-2734,2903-2931` |
| Charging enable command | `CHGR+0x42`, bit 0 | `smb5-reg.h:67-68`; `smb5-lib.c:2153-2169` |
| ICL max/status registers | `ICL_MAX_STATUS=DCDC+0x06`, `AICL_ICL_STATUS=DCDC+0x08` | `smb5-reg.h:134-136`; `qpnp-smb5.c:150-163` |
| Power path status | `DCDC+0x0b`: suspend bit 6, use USBIN bit 4, use DCIN bit 3, valid input bit 0; online = use USBIN && valid | `smb5-reg.h:142-147`; `smb5-lib.c:5114-5124` |
| APSD status/result | status `USBIN+0x07` (done bit 0, QC charger bit 1), result `USBIN+0x08` (mask `0x7f`, SDP bit 0, OCP 1, CDP 2, DCP 3, FLOAT 4, QC2 5, QC3 6) | `smb5-reg.h:208-227`; `smb5-lib.c:581-632` |
| USBIN plugin / suspend | INT_RT_STS bit 4; `USBIN+0x40` bit 0 | `smb5-reg.h:239,245-246`; `smb5-lib.c:5022-5036,787-805` |
| USB ICL config | `USBIN+0x70`, PM8150B `0..5000000 uA`, step `50000 uA` (raw = (uA - min)/step) | `smb5-reg.h:322`; `qpnp-smb5.c:143-149`; `smb5-lib.c:420-441,750-785` |
| Board input cap | `qcom,usb-icl-ua = 2800000` | `raphael-sm8150.dtsi:40-42`; `qpnp-smb5.c:688-691` |
| Minimal input policy constants | 100 mA unknown/float-safe, SDP 500 mA, CDP 1500 mA, HVDCP2 1500 mA, DCP 1600 mA, HVDCP3 2800 mA | `smb5-lib.h:225,242-256` (CONFIG_MACH_XIAOMI_SM8150 branches); `smb5-lib.c:8621-8642` |

FG gen4 facts:

| Fact | Value/rule | Pinned source |
| --- | --- | --- |
| Child peripheral bases | batt_soc `0x4000`, batt_info `0x4100`, rradc `0x4200`, mem_if `0x4300` | `pm8150b.dtsi:389-442` |
| SOC interrupt status | `batt_soc+0x10`: ready bit 1, empty bit 5 | `fg-reg.h:58-60` |
| Monotonic SOC shadow | `batt_soc+0x09` value + `+0x0a` copy; 5 attempts; raw 0→0 %, 255→100 %, else round((raw-1)*98/253)+1 | `fg-reg.h:54-55`; `fg-util.c:28,882-945`; `fg-core.h:93-94` |
| Battery temp status | `batt_info+0x06`: too-hot 7, hot 6, cold 5, too-cold 4, delta 1, available 0 | `fg-reg.h:77-83` |
| System battery status | `batt_info+0x07`: rem-latch 4, missing HW 2, ALG 1, CMP 0 | `fg-reg.h:85-89` |
| FG status / GEN4 INT_RT_STS | `batt_info+0x09`: wd_reset 7, crg_trm 0; `batt_info+0x10` GEN4 bits bt_attn 5, wdog_exp 4, esr_delta 3, esr_pulse_pre 2, vbt_prd_delta 1, vbt_low 0 | `fg-reg.h:91-110` |
| Battery missing | `rradc+0x10` bit 0 | `fg-reg.h:21-22`; `qpnp-fg-gen4.c:3714,6119` |
| VBATT / IBATT direct registers | VBATT LSB at `batt_info+0xa0`, IBATT LSB `+0xa2`, CP copies `+0xa6`/`+0xa8`; two little-endian bytes; 5-attempt shadow compare | `fg-reg.h:245-264`; `fg-util.c:997-1039,1041-1081` |
| VBATT unit conversion | `raw * 122070 / 1000` uV | `fg-util.c:1041-1042,1079` |
| IBATT unit conversion | `sign_extend(raw, 15) * 488281 / 1000` uA | `fg-util.c:997-998,1035-1037` |
| Battery temperature conversion | SRAM raw word 328 offset 0, 10-bit signed, `sign_extend(raw, 9) * 100 / 40` deci-degC | `qpnp-fg-gen4.c:152-153,792-817` |

## Behavior summary

- `sm8150_charger_read_status()` performs the eight single-byte SMB5 reads
  in fixed order (`USBIN_INT_RT_STS`, `POWER_PATH_STATUS`,
  `BATTERY_CHARGER_STATUS_1`, `USBIN_CURRENT_LIMIT_CFG`, `ICL_MAX_STATUS`,
  `AICL_ICL_STATUS`, `APSD_STATUS`, `APSD_RESULT_STATUS`). It never writes
  and leaves `*status` untouched on failure.
- `sm8150_charger_policy_input_limit()` is only an input-limit selector from
  the decoded APSD type, capped by board `usb_icl_ua`; it is not a charging
  algorithm.
- `sm8150_charger_write_masked()` is the authorization gate: only
  `USBIN_CMD_IL` bit 0 (suspend) and `CHARGING_ENABLE_CMD` bit 0 (enable) can
  be written, using regmap_update_bits-style RMW that preserves other bits
  and skips unchanged writes. All other registers, masks or value bits fail
  without backend access.
- `sm8150_charger_set_input_limit()` validates hardware range/50000 uA step
  and board cap before writing raw ICL to `USBIN_CURRENT_LIMIT_CFG` directly
  (no silent clamp/truncation).
- `sm8150_fg_read_status()` reads the six FG status registers; GEN4 bit
  positions are used (not GEN3), and `sm8150_fg_validate_status()` rejects
  battery-missing or temperature-unavailable snapshots.
- `sm8150_fg_read_msoc()`, `sm8150_fg_read_voltage()` and
  `sm8150_fg_read_current()` implement the pinned shadow compare loops and
  conversions; failures propagate `ERR_TRANSPORT` immediately or
  `ERR_SHADOW_MISMATCH` after exactly `fg_shadow_read_max_tries` attempts.
- `sm8150_fg_decode_batt_temp()` converts a caller-provided FG SRAM raw word
  (the future IMA/SRAM glue owns that read).

## Pending evidence / deliberately not encoded

- No charger/charging curve, JEITA/thermal thresholds or throttling, step
  charging, charge termination, fuel-gauge battery profile, capacity
  learning/calibration, QNOVO, or QNOVO/ESR/ADC calibration values are
  encoded; those are M4 policy/evidence work and must not be invented.
- VADC USBIN voltage/current channels (`ADC_USB_IN_V_16`, `ADC_USB_IN_I` in
  `[power]`) need the PM8150B VADC/scaling driver source and are not converted
  here.
- FG IMA/SRAM reads (including the battery-temperature raw word at SRAM word
  328), ESR/SOH, profile load, and FG ADC_RR battery-ID/temp ADC are not
  implemented; `fg_mem_if_base` is recorded for the future glue.
- PM8150B v1.x/v2.0 revision-specific FG SRAM maps/byte-order workarounds and
  the revision-dependent SRAM table selection (`qpnp-fg-gen4.c:6650-6660`)
  are not auto-detected; the direct VBATT/IBATT layout follows the pinned
  v2.0+ register comments (`fg-reg.h:245-264`) and must be verified against
  the installed PM8150B revision.
- Vendor Xiaomi `FULL_SOC_REPORT_THR`/`report_full` smoothing branches
  (`fg-util.c:925-940`) depend on driver runtime state/thresholds outside
  this portable core and are not encoded.
- No SPMI transport/arbiter glue, PMIC IRQ handling, Type-C/PD/AICL override
  sequencing, or device validation is implemented. The real PM8150B SMB5/FG
  registers, APSD results, ICL/charge status and FG conversions await
  on-device evidence (T-M2-16/future glue).

## Verification

- `./tools/build drivers` compiles and runs `sm8150_charger_fg_host` with
  `-std=c11 -Wall -Wextra -Werror -O2`; checks cover facts constants, all
  status bits/masks, APSD table mapping, ICL range/step/cap rejection, write
  whitelist/RMW/no-op, transport error propagation with untouched outputs,
  FG GEN4 status bits, shadow retry counts, signed conversions and temp
  decode.
- `tests/test_charger_fg.py` checks board/facts sync, pinned paths/citations,
  pure C11/no-libc constraints, module/manifest wiring, board schema negative
  cases and source/facts mutations (wrong register/bitfield/boundary/
  unauthorized write/error propagation/invalid unit) must fail.
