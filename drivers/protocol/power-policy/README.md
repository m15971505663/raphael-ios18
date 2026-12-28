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
| `POWER_POLICY_PON_REASON_BOOTLOADER` | `0x2` | `boards/raphael/board.toml` `[power].pon_bootloader_mode = "0x2"` <- `linux:mainline:arch/arm64/boot/dts/qcom/pm8150.dtsi:52` (`mode-bootloader = <0x2>`) |
| `POWER_POLICY_PON_REASON_RECOVERY` | `0x1` | `boards/raphael/board.toml` `[power].pon_recovery_mode = "0x1"` <- `linux:mainline:arch/arm64/boot/dts/qcom/pm8150.dtsi:53` (`mode-recovery = <0x1>`) |
| `POWER_POLICY_PON_REASON_NONE` | `0x0` | Policy sentinel for "request no reboot-mode magic"; not a board/register value, no write is planned for normal restart |
| `POWER_POLICY_PON_RESET_WARM` / `SHUTDOWN` / `HARD` | enum only (no numeric register value) | Semantic types from `docs/ARCHITECTURE.md` sections 5.3/5.5; restart modes use `hard`, halt primary/fallback use `shutdown`/`hard`; register encoding is pending evidence |
| `POWER_POLICY_MAX_PLAN_STEPS` | `4` | Structural bound for the 2-step primary + 2-step fallback halt plan (not hardware) |

## Pending evidence (deliberately not encoded)

The following details are missing from `boards/raphael/board.toml` and the
pinned path list in `pins/linux-reference.toml`; they must not be guessed here
and are tracked in `docs/STATUS.md` ("待取证项") for `T-M1-10`:

- Numeric PON reset-type register offsets/bitfields for `warm`/`shutdown`/`hard`.
- PON spare-reason register offset/bitfield/shift and whether the spare bits
  must be cleared/masked (including normal-restart clearing semantics).
- PS_HOLD reset-control register offsets, enable bit/register revision rules,
  and required write sequencing/timing.
- Warm-reset trigger path (`warm` is represented semantically only; M1 has no
  requester) and any IMEM magic value mentioned by
  `docs/ARCHITECTURE.md` section 5.5.
- Register-level shutdown vs reset behavior and timeout/fallback timing; the
  platform glue must not add unsourced delays or retry loops.

## Verification

- `./tools/build drivers` compiles and runs `power_policy_host` with
  `-std=c11 -Wall -Wextra -Werror -O2`; the test prints the specific defect
  caught for every check (mode rejection, mapping, step order, fallback
  priority).
- `tests/test_power_policy.py` verifies the header constants against
  `boards/raphael/board.toml` and mutates the module in a temporary copy to
  prove `power_policy_host` fails on swapped bootloader/recovery mappings or
  fallback-before-primary halt ordering.
