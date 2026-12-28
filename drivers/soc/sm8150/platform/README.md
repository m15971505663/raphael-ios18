# SM8150/raphael platform minimal driver (T-M1-10)

<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->

`drivers/soc/sm8150/platform` is the minimal `platform` subsystem driver for
SM8150/raphael (`pm8150` PMIC, SPMI register access, PON/restart and RTC). It
translates `drivers/protocol/power-policy` plans into the exact pinned Linux
register sequences and exposes the `platform_*` semantic interface:

- `platform_init(backend)` — bind backend, probe PON revision, enable RTC.
- `platform_spmi_read(usid, addr, buf, len)` /
  `platform_spmi_write(usid, addr, buf, len)` — whitelisted 16-bit extended
  SPMI register access (1..8 bytes).
- `platform_reboot(mode)` — `normal` / `bootloader` / `recovery` via
  `power_policy_parse_restart_mode` + `power_policy_plan_restart`.
- `platform_halt()` / `platform_poweroff()` — primary shutdown + fallback
  hard-reset plan via `power_policy_plan_halt`.
- `platform_rtc_get(seconds)` / `platform_rtc_set(seconds)` — 32-bit RTC
  seconds read/write.

The module is portable C11 (no MMIO, no libc, no locks, no allocation). The
kernel glue supplies SPMI/delay callbacks and an optional reset/poweroff
trigger callback through `struct platform_backend`.

## Files

- `include/sm8150_platform.h` — public semantic interface, constants and
  backend contract.
- `src/sm8150_platform.c` — whitelist/SPMI encoding, PON/restart plan
  execution, RTC sequence implementation.
- `tests/test_platform.c` — mock-backend host tests (`sm8150_platform_host`).
- `module.json` — module contract (`subsystem = "platform"`, dependency
  `protocol/power-policy`, export `include/sm8150_platform.h`, link_check
  symbol `platform_reboot`, marker `raphael-ios18-sm8150-platform-module`).

## Hardware facts and sources

All board-specific numbers mirror `boards/raphael/board.toml [power]` (checked
for drift by `tests/test_platform_driver.py`) and are transcribed from the
pinned mainline Linux commit `adc218676eef25575469234709c2d87185ca223a`
(`pins/linux-reference.toml`):

| Fact | Value | Pinned source |
| --- | --- | --- |
| PM8150 SPMI USID | `0` | `board.toml [power].pmic_spmi_usid` <- `arch/arm64/boot/dts/qcom/pm8150.dtsi:43-45` (`SPMI_USID`) |
| PON base / block | `0x800` / `0x100` | `board.toml [power].pon_reg`/`pon_block_size` <- `pm8150.dtsi:49-53` and raphael-dts `arch/arm64/boot/dts/qcom/pm8150.dtsi:41-43` (`reg = <0x800 0x100>`) |
| `PON_REV2` offset | `0x01` | `drivers/input/misc/pm8941-pwrkey.c:21`, read at `:307-311` |
| Enable register choice | rev 0 -> `PON_PS_HOLD_RST_CTL` (`0x5a`), else `PON_PS_HOLD_RST_CTL2` (`0x5b`) | `pm8941-pwrkey.c:39-40,95-99` |
| `PON_PS_HOLD_ENABLE` bit | `BIT(7)` (`0x80`) | `pm8941-pwrkey.c:41` |
| Reset type mask / values | mask `0x0f`; warm `1`, shutdown `4`, hard `7` | `pm8941-pwrkey.c:42-45` |
| PON enable spacing | `usleep_range(100, 1000)` us | `pm8941-pwrkey.c:110-114` |
| PS_HOLD sequence | clear enable -> delay -> update type in `RST_CTL` -> set enable | `pm8941-pwrkey.c:95-145` |
| Spare register / shift | `PON_SOFT_RB_SPARE = 0x8f`; `GEN2_REASON_SHIFT = 1` for `qcom,pm8998-pon`; update `GENMASK(7, shift)` with `magic << shift` | `drivers/power/reset/qcom-pon.c:15-18,37-40,88-95` |
| Boot/recovery spare values | bootloader `0x2`, recovery `0x1` | `board.toml [power].pon_bootloader_mode`/`pon_recovery_mode` <- `pm8150.dtsi:52-53`; policy in `protocol/power-policy` |
| RTC bases / blocks | `0x6000` (time) and `0x6100` (alarm), `0x100` each | `board.toml [power].rtc_reg`/`rtc_alarm_reg` <- `pm8150.dtsi:121-126`; raphael-dts `pm8150.dtsi:83-89` |
| PM8941 RTC register map | ctrl `0x6046`, write `0x6040`, read `0x6048`, alarm_rw `0x6140`, alarm_ctrl `0x6146`, alarm_ctrl2 `0x6148`, alarm enable `BIT(7)` | `drivers/rtc/rtc-pm8xxx.c:429-437` (offsets stored relative to the board bases in `board.toml`) |
| RTC enable / byte count | `PM8xxx_RTC_ENABLE = BIT(7)`, `NUM_8_BIT_RTC_REGS = 4` | `rtc-pm8xxx.c:23,27` |
| RTC read | 4-byte little-endian read at `read`; re-read LSB and repeat bulk read on carry (`reg < value[0]`) | `rtc-pm8xxx.c:121-150` |
| RTC write | disable alarm if enabled, disable RTC if enabled, write `0x00` LSB, bulk-write bytes 1..3, write byte 0, enable RTC, restore alarm enable | `rtc-pm8xxx.c:188-237` |
| SPMI commands/limits | `SPMI_MAX_SLAVE_ID = 16`; `SPMI_CMD_EXT_WRITEL = 0x30`, `SPMI_CMD_EXT_READL = 0x38`; 16-bit address, max 8 bytes | `include/linux/spmi.h:12,27-28`; `drivers/spmi/spmi.c:185-194,262-271` |
| regmap SPMI extended split | addresses > `0xff` use ext long chunks up to 8 bytes | `drivers/base/regmap/regmap-spmi.c:133-143,173-179`; `drivers/mfd/qcom-spmi-pmic.c:246-251` |

## Whitelist and PON write boundary

`platform_spmi_read/write` accept only explicit windows from the module table:

- PM8150 PON block `0x800..0x8ff`: readable, **not publicly writable**.
- PM8150 RTC window `0x6000..0x61ff`: readable and writable.

All other USIDs/addresses or accesses crossing a window boundary return
`PLATFORM_ERR_NOT_ALLOWED` without calling the backend. PON writes are only
reachable inside `src/sm8150_platform.c` when executing `power-policy` plan
steps (`platform_reboot`/`platform_halt`/`platform_poweroff`), so other modules
cannot write PON/PS_HOLD through this module.

## Plan execution and fallback

`platform_reboot` parses the exact mode names with
`power_policy_parse_restart_mode` and executes the `power-policy` plan step by
step:

- `SET_PON_REASON` performs the masked read-modify-write of
  `PON_SOFT_RB_SPARE` with `reason << 1` (preserving bit 0); `normal` has no
  reason step.
- `SET_PON_RESET_TYPE` performs the revision-aware PS_HOLD enable clear, waits
  the pinned 100..1000 us range, updates `PON_PS_HOLD_RST_CTL` low nibble and
  re-enables PS_HOLD.
- `TRIGGER_PON_RESET` calls the optional backend `trigger(ctx, poweroff)`
  callback (`poweroff=true` for shutdown reset type, `false` for hard/warm).
  A successful trigger stops the plan; a failed non-fallback trigger advances
  to a later fallback step when the plan has one (halt plan primary shutdown
  failure -> fallback hard reset). Any backend write/read/delay failure aborts
  immediately and propagates `PLATFORM_ERR_TRANSPORT` without retry.

No trigger path is encoded in this module because the pinned sources do not
define the SoC reset/poweroff trigger (e.g., PSCI/system-controller path).
Bindings are supplied by later boot/CPU integration; without a callback,
plan execution programs PON and returns `PLATFORM_ERR_UNSUPPORTED` at the
trigger step.

## Pending evidence / deliberate limits

- Device validation of the PON reset-type/PS_HOLD sequence and the 100..1000 us
  spacing is pending T-M1-16 (the values are transcribed from pinned Linux, not
  yet measured on raphael).
- Normal-restart spare clearing semantics and IMEM magic are not encoded:
  pinned `reboot-mode.c` skips writing magic 0 and the repository has no pinned
  IMEM magic source. Warm reset has no M1 requester; the semantic warm mapping
  is present for completeness only.
- `platform_rtc_set` implements the direct register write sequence
  (`rtc-pm8xxx.c:188-237`). Linux `pm8xxx_rtc_set_time` uses an NVMEM offset
  when `allow-set-time` is absent; raphael's mainline DTS has no
  `allow-set-time`/offset cell, so direct set vs offset policy must be verified
  on device (T-M1-16). RTC alarm read/set and alarm IRQ handling are not
  implemented in this task.
- The SPMI PMIC arbiter hardware transport and its clocks/RPMh are not
  implemented here (T-M1-11 and later); this module expects a bound transport
  backend. PM8150B charger/fuel-gauge and charging policy are out of scope
  (M2).
- No diagnostic boot-args, retries, timeouts or unsourced delays are added.

## Verification

- `./tools/build drivers` compiles and runs `sm8150_platform_host` alongside
  `power-policy`; the mock backend asserts exact SPMI opcodes/addresses/lengths,
  PON revision selection, RMW masks, plan/fallback ordering, unauthorized PON
  write rejection, RTC read carry/endianness, RTC write sequence ordering and
  failure propagation at every step.
- `tests/test_platform_driver.py` checks header constants against
  `board.toml [power]`, checks pinned Linux paths/line citations, and mutates a
  temporary copy to prove the C host test fails when the PON public-write
  whitelist is opened, the reset-type encoding is changed, the PON enable
  register selection is wrong or the RTC write order is swapped.
