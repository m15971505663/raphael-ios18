# power-policy portable policy module

<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->

`drivers/protocol/power-policy` is the pure C11 policy module consumed by the
`platform` subsystem (`T-M1-03`, used by `T-M1-10`). It owns restart-mode
selection, the proven PON reboot-mode spare-reason mapping, semantic PON reset
types, and the ordered halt/fallback plan. It contains no MMIO, SPMI access,
locking, IOKit, allocation, timing or libc calls; the platform glue translates
plan steps into register writes and owns PS_HOLD.

## Files

- `include/power_policy.h` exported C11 interface and ABI constants.
- `src/power_policy.c` pure policy implementation.
- `tests/test_power_policy.c` table-driven host test (`./tools/build drivers`).
- `module.json` module contract (`module.json` v1, subsystem `platform`,
  export `include/power_policy.h`, host test `power_policy_host`).

## Policy behavior

| Operation | Input | Result |
| --- | --- | --- |
| `power_policy_parse_restart_mode` | exact `"normal"` / `"bootloader"` / `"recovery"` | matching enum + `POWER_POLICY_OK`; `NULL`/unknown/case/whitespace aliases rejected with `ERR_INVALID_ARGUMENT`/`ERR_UNKNOWN_MODE` and `*out_mode` untouched |
| `power_policy_pon_spare_reason` | valid restart mode | `normal -> 0x0` (no magic requested), `bootloader -> 0x2`, `recovery -> 0x1`; invalid enum rejected and `*out_reason` untouched |
| `power_policy_pon_reset_type_for_restart` | valid restart mode | semantic `POWER_POLICY_PON_RESET_HARD`; invalid enum rejected |
| `power_policy_plan_restart` | valid restart mode | ordered plan below; invalid mode leaves `*out_plan` untouched |
| `power_policy_plan_halt` | none | ordered primary shutdown + fallback hard-reset plan below |

Restart plans (`POWER_POLICY_PLAN_RESTART`):

- `normal`: `SET_PON_RESET_TYPE(hard)` -> `TRIGGER_PON_RESET(hard)` (2 steps; no
  spare-reason write because `normal` has no proven mode magic).
- `bootloader`: `SET_PON_REASON(0x2)` -> `SET_PON_RESET_TYPE(hard)` ->
  `TRIGGER_PON_RESET(hard)` (3 steps).
- `recovery`: `SET_PON_REASON(0x1)` -> `SET_PON_RESET_TYPE(hard)` ->
  `TRIGGER_PON_RESET(hard)` (3 steps).

Halt plan (`POWER_POLICY_PLAN_HALT`, 4 steps): primary
`SET_PON_RESET_TYPE(shutdown)` -> `TRIGGER_PON_RESET(shutdown)` (`fallback=false`)
followed by fallback `SET_PON_RESET_TYPE(hard)` -> `TRIGGER_PON_RESET(hard)`
(`fallback=true`). The primary shutdown phase must be executed before the
fallback hard-reset phase; the glue decides when to advance to the fallback
without policy-level timing constants.

## Constants and sources

Only facts fixed in `boards/raphael/board.toml` and the pinned Linux reference
in `pins/linux-reference.toml` (mainline `v6.12`, commit
`adc218676eef25575469234709c2d87185ca223a`) are used:

| Constant / policy value | Value | Source |
| --- | --- | --- |
| `POWER_POLICY_PON_REASON_BOOTLOADER` | `0x2` | `boards/raphael/board.toml` `[power].pon_bootloader_mode = "0x2"` <- `linux:mainline:arch/arm64/boot/dts/qcom/pm8150.dtsi:52` (`mode-bootloader = <0x2>`); spare write modeled by pinned `drivers/power/reset/qcom-pon.c:15-18,30-40,88-94` (`qcom,pm8998-pon` -> `GEN2_REASON_SHIFT=1` into `PON_SOFT_RB_SPARE`) |
| `POWER_POLICY_PON_REASON_RECOVERY` | `0x1` | `boards/raphael/board.toml` `[power].pon_recovery_mode = "0x1"` <- `linux:mainline:arch/arm64/boot/dts/qcom/pm8150.dtsi:53` (`mode-recovery = <0x1>`); same pinned `qcom-pon.c` write path |
| `POWER_POLICY_PON_REASON_NONE` | `0x0` | Policy sentinel for "request no reboot-mode magic"; pinned `drivers/power/reset/reboot-mode.c:22-39,42-53` defaults normal/unknown mode to magic 0 and skips `reboot->write` when magic is 0, so no write is planned for normal restart |
| `POWER_POLICY_PON_RESET_WARM` / `SHUTDOWN` / `HARD` | enum only (no numeric register value) | Semantic types from `docs/ARCHITECTURE.md` sections 5.3/5.5; restarts map to `hard` and halt primary/fallback map to `shutdown`/`hard` per pinned `drivers/input/misc/pm8941-pwrkey.c:116-128`: `SYS_HALT`/`SYS_POWER_OFF` -> `PON_PS_HOLD_TYPE_SHUTDOWN` (`:117-120`), `SYS_RESTART`/default without `REBOOT_WARM` -> `PON_PS_HOLD_TYPE_HARD_RESET` (`:121-127`); numeric values at `:39-45` are reserved for T-M1-10 glue |
| `POWER_POLICY_MAX_PLAN_STEPS` | `4` | Structural bound for the 2-step primary + 2-step fallback halt plan (not hardware) |

## Pending integration / evidence (deliberately not encoded)

The source semantics above are now pinned in `pins/linux-reference.toml`
(mainline commit `adc218676eef25575469234709c2d87185ca223a`, paths
`drivers/input/misc/pm8941-pwrkey.c`, `drivers/power/reset/qcom-pon.c`,
`drivers/power/reset/reboot-mode.c`), but the following remain pending for
`T-M1-10` / device evidence and are not guessed in this policy module:

- Transcribing numeric PON reset-type register offsets/bitfields from pinned
  `pm8941-pwrkey.c:39-45` (`PON_PS_HOLD_RST_CTL`/`CTL2`, enable bit, type mask
  and `warm`/`shutdown`/`hard` values 1/4/7) into the platform driver and/or
  `board.toml`, and validating the PS_HOLD write sequence at `:95-141`
  (clear enable, sleep cycles, update type, re-enable) on device.
- Transcribing the PON spare-reason register offset/shift from pinned
  `qcom-pon.c:15-18,37-40` (`PON_SOFT_RB_SPARE = 0x8f`, `GEN2_REASON_SHIFT = 1`
  for `qcom,pm8998-pon` at `:88-94`) and validating whether spare bits are
  cleared/masked on normal restart on device.
- Warm-reset trigger path: pinned `pm8941-pwrkey.c:121-127` selects
  `PON_PS_HOLD_TYPE_WARM_RESET` only when `reboot_mode == REBOOT_WARM`; M1 has
  no warm requester mode/input, so `warm` is exposed as a semantic type only.
- IMEM magic mentioned by `docs/ARCHITECTURE.md` section 5.5 has no fixed
  source path/value in this repository yet; it is not implemented.
- Register-level shutdown vs reset behavior and timeout/fallback timing; the
  platform glue must not add unsourced delays or retry loops.

## Verification

- `./tools/build drivers` compiles and runs `power_policy_host` with
  `-std=c11 -Wall -Wextra -Werror -O2`; the test prints the specific defect
  caught for every check (mode rejection, mapping, step order, fallback
  priority), with reset-type expectations tied to pinned
  `pm8941-pwrkey.c:116-128`.
- `tests/test_power_policy.py` verifies the header constants against
  `boards/raphael/board.toml`, verifies the reset/PON driver paths and
  `pm8941-pwrkey.c:116-128` citations stay pinned, and mutates the module in a
  temporary copy to prove `power_policy_host` fails on swapped
  bootloader/recovery mappings or fallback-before-primary halt ordering.
