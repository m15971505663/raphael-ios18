# fbsopen

<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->

`fbsopen BUNDLE` requests a foreground app launch through FrontBoardServices
with the device-unlock options enabled.

- `src/fbsopen_core.c` / `include/fbsopen_core.h`: portable argument parsing
  and validation (single reverse-DNS-like bundle id, 1..255 chars
  `[A-Za-z0-9._-]`, non-empty dot-separated labels); error/status strings.
- `src/fbsopen_main.c`: `dlopen`s CoreFoundation, FrontBoardServices and
  libobjc, resolves `FBSOpenApplicationOptions`, `FBSOpenApplicationService`,
  the two `FBSOpenApplicationOptionKey*` constants and Objective-C entry
  points at runtime, builds the options dictionary with both unlock keys set
  to `kCFBooleanTrue`, and invokes
  `openApplication:withOptions:completion:` with a nil completion.

Exit codes: `0` request dispatched; `2` usage/invalid bundle; `3`
dlopen/dlsym failure; `4` FBS object creation failure.

Evidence/limits: workspace `2026-12-26-firstboot`/`2026-12-26-opt4` records
show this SPI opening Settings and unlocking. Launch completion is
asynchronous and not observed; exit 0 only means dispatch. Entitlements and
runtime behavior on the new rootfs/kernel need T-M2-16 validation.
