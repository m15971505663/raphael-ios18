# sweetreboot

<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->

`sweetreboot normal|bootloader|recovery|fastboot` requests the next reboot
mode through the kernel sysctl `kern.sweet_reboot_mode` and then calls
`reboot(0)`.

- `src/sweetreboot_core.c` / `include/sweetreboot_core.h`: exact single-arg
  parsing; `fastboot` maps to canonical `bootloader`; modes
  `normal`/`bootloader`/`recovery`; invalid/uppercase/extra inputs reject
  without modifying output.
- `src/sweetreboot_main.c`: requires uid 0, writes the canonical string to
  `kern.sweet_reboot_mode` with `sysctlbyname`, prints
  `sweetreboot: next reboot mode <mode>`, then calls `reboot(0)`. A failed
  sysctl write (including missing sysctl) returns non-zero and does not
  reboot.

Exit codes: `0` sysctl written and reboot issued; `2` usage/unknown mode;
`3` sysctl write failed; `4` not root; `5` `reboot` returned an error.

Evidence/limits: workspace `2026-12-26-wifi`/`2026-12-26-opt4` logs show
`sweetreboot fastboot` writing `kern.sweet_reboot_mode: normal -> bootloader`
and landing in fastboot. **Blocker on the new tree**: the raphael-ios18
kernel patches/platform module do not yet expose `kern.sweet_reboot_mode`
(reboot policy is internal to `platform`); on the new kernel this tool
currently fails explicitly at exit 3 until a root-only reboot-request sysctl
(or agreed interface) is added by a platform/kernel task. No fallback reboot
is attempted.
