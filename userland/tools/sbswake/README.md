# sbswake

<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->

`sbswake [u]` reports SpringBoard lock state via `SBSGetScreenLockStatus`;
with the exact argument `u` it also calls `SBSUndimScreen` to request the
display wake path.

- `src/sbswake_core.c` / `include/sbswake_core.h`: strict optional `u`
  parsing (no other value, no extra args) and usage message.
- `src/sbswake_main.c`: `dlopen`s SpringBoardServices and resolves the two
  symbols dynamically. Prints `sbswake: lock_ret=<r> locked=<0|1>` and
  `sbswake: undim requested` only after the call.

Exit codes: `0` success; `2` usage; `3` framework/symbol failure; `4` undim
symbol missing; `5` lock-status call returned non-zero.

Evidence/limits: workspace `2026-12-26-firstboot` shows `sbswake u`
triggering `SWEET FB: display on`; `sbswake` does not unlock the device
(`fbsopen` owns unlock). New rootfs/kernel validation pending T-M2-16.
