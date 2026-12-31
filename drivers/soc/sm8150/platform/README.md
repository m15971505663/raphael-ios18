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

## Real-device SPMI PMIC arbiter backend (T-M1-24)

`include/sm8150_platform_backend.h` + `src/sm8150_platform_backend.c` implement
the concrete backend over caller-mapped volatile MMIO windows:

- Board facts mirrored from `boards/raphael/board.toml [power]` `spmi_arb_*`
  (pinned mainline `sm8150.dtsi:4195-4211`): core `0xc440000/0x1100`, chnls
  `0xc600000/0x2000000`, obsrvr `0xe600000/0x100000`, cnfg
  `0xc40a000/0x26000`, EE 0.
- Register/bitfield/command/APID-map facts cited in the header to pinned
  mainline `drivers/spmi/spmi-pmic-arb.c` (`:23-105,290-339,393-416,473-498,
  1163-1237,1265-1334,1432-1435,1613-1655,1797-1866`): v5 PMIC arbiter
  version/features decode, APID→PPID map scan (`core+0x900+4*n`) and owner
  table (`cnfg+0x700+4*n`) selection mirroring `pmic_arb_read_apid_map_v5`,
  write-owner EE enforcement, v5 RW channel offset `0x10000*apid` / OBS
  offset `0x10000*ee + 0x80*apid`, command word
  `(opc<<27)|((addr&0xff)<<4)|(len-1)`, WDATA0/1 and RDATA0/1 little-endian
  packing, 1000 x 1 us status poll with DONE/DENIED/FAILURE/DROPPED handling.
- Only long extended SPMI commands (`0x30..0x37` write / `0x38..0x3f` read)
  are implemented. Arbiter v1-v3 and v7 are rejected as unsupported: the
  SM8150 core window 0x1100 fits v5's APID map (`0x900+4*511=0x10fc`) but not
  v7's `0x2000+4*APID` map.
- `sm8150_platform_backend_init()` builds the `struct platform_backend`
  callbacks; `delay_us` waits the pinned upper bound of the `usleep_range`
  range (early boot single-threaded), and the optional trigger is bound by
  the bring-up glue via `sm8150_cpu_platform_trigger_bind` (PSCI
  `SYSTEM_OFF`/`SYSTEM_RESET`).
- `tests/test_platform_backend.c` (`sm8150_platform_backend_host`) uses
  synthetic v5 MMIO to check init validation, read/write command/offset/data
  bytes, owner denial, unknown PPID, DONE/error status bits, timeout (exact
  1000 x 1 us), delay failure propagation, APID duplicate selection and real
  `sm8150_platform.c` init/reboot through the backend (including trigger
  callback and max-bound delay). `tests/test_kernel_boot_glue.py` adds source
  mutations (owner check, command field, status bit, delay swallowing) that
  must fail the host test.

Pending device evidence (T-M1-16): actual SM8150 arbiter version/APID map,
PM8150 USID/register behavior, clock/power dependencies (DTS has no clocks on
the SPMI node; none invented), SPMI interrupts (not implemented; polling
only), PON/RTC on-device validation; no charging/fuel gauge (M2).

## RAM-only auto-fastboot watchdog guard core (T-M1-36)

`include/sm8150_ram_guard.h` + `src/sm8150_ram_guard.c` provide a pure C11,
no-libc, no-global-mutable-state core that configures PMIC PON for the
bootloader spare reason (`0x2`) and hard reset type from the canonical
`power_policy_plan_restart(POWER_POLICY_RESTART_BOOTLOADER, ...)` plan, then
arms the SoC hardware watchdog so the board returns to fastboot after the
requested timeout. It never executes `POWER_POLICY_STEP_TRIGGER_PON_RESET`
(no immediate reset), and all hardware access goes through injected callbacks
in `struct sm8150_ram_guard_io` (`spmi_read`/`spmi_write`/`write32`/
`delay_us`/`barrier`).

- `sm8150_ram_guard_arm(io, wdt_base, timeout_s)` — validate arguments before
  any IO (non-NULL callbacks, non-zero 4-byte-aligned `wdt_base`, `timeout_s`
  in `1..32`), program PON spare reason RMW (preserving bit 0) and PON reset
  type (rev 0 enable reg `0x85a`, other revisions `0x85b`; clear enable,
  delay 100..1000 us, update type nibble in `0x85a`, set enable), then write
  `WDT_EN=0`, `WDT_RST=1`, `WDT_BARK_TIME=ticks`, `WDT_BITE_TIME=ticks`,
  `WDT_EN=1`, barrier. Any failure disarms (`WDT_EN=0` + barrier) and
  returns the first error; nothing is retried.
- `sm8150_ram_guard_disarm(io, wdt_base)` — validate arguments, write
  `WDT_EN=0`, barrier.
- `sm8150_ram_guard_timeout_ticks(timeout_s)` — `timeout_s * 32764`;
  `sm8150_ram_guard_max_timeout_s()` — `0xFFFFF / 32764 = 32`.

Hardware facts use `PLATFORM_PON_*`/`PLATFORM_PM8150_USID` from
`sm8150_platform.h` and the pinned mainline commit
`adc218676eef25575469234709c2d87185ca223a`:
`arch/arm64/boot/dts/qcom/sm8150.dtsi:39-43` (`sleep_clk` = 32764 Hz) and
`:4378-4383` (`watchdog@17c10000`, no `cpu-offset`), and
`drivers/watchdog/qcom-wdt.c:23,25-31,75-92,186-190,213-218,266` (kpss
offsets, enable bit, start/stop sequence, `max_tick_count = 0xFFFFF`,
`max_timeout_s = 32`). WDT bark/bite equal `timeout_s * 32764` ticks
(pretimeout 0); bark interrupts/GIC are not used.

This core is deliberately NOT added to `module.json` `sources` in T-M1-36, so
neither the `daily`, `recovery` nor `debug` profile module object lists nor
the kernel image change. A follow-up wiring task links it into the `debug`
RAM boot chain and performs L3 CI plus a single-device L5 RAM validation.

Pending device evidence: SPMI PMIC arbiter v5 transport is still unvalidated
on device (T-M1-24 open item); PON spare `0x2`/hard reset programming and the
WDT bite path are unvalidated on raphael; whether the ABL reads PON spare
`0x2` and returns to fastboot after a WDT bite awaits a single RAM-only device
test. Host coverage: `tests/test_ram_guard.c` (mock callback event ordering
and fault injection) and `tests/test_ram_guard.py` (C compile checks,
forbidden-token scan, `nm -u` whitelist, `ld -r` zero-undefined closure and
source mutations).
