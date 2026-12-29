# userland base tools (T-M2-11)

Clean-room sources for the five base arm64e/iOS command-line tools named in
`docs/ARCHITECTURE.md` 6.2. Each tool is split into a portable C11 core
(argument parsing, validation, protocol/event encoding, error mapping) and a
thin iOS glue that only resolves the documented public/private interface at
runtime with `dlopen`/`dlsym` (or `sysctlbyname`) and never includes Apple
private headers. No code, script, or binary from the deprecated repositories
is used; old workspace records/tools are treated only as leads to be
re-verified on device.

## Targets

`userland/targets.toml` builds five `MH_EXECUTE` arm64e Mach-O files with
`ldid -Cadhoc` + entitlements (see `userland/README.md` and
`.github/workflows/userland.yml`):

| tool | output | portable core | glue interface |
| --- | --- | --- | --- |
| `fbsopen` | `bin/fbsopen` | `fbsopen_core.c` | dynamic FrontBoardServices `FBSOpenApplicationOptions`/`Service` |
| `sbswake` | `bin/sbswake` | `sbswake_core.c` | dynamic SpringBoardServices `SBSGetScreenLockStatus`/`SBSUndimScreen` |
| `sweettouch` | `bin/sweettouch` | `sweettouch_core.c` | dynamic IOKit HID event system `IOHIDEventSystemClient*`/`IOHIDEventCreateDigitizer*` |
| `sweetreboot` | `bin/sweetreboot` | `sweetreboot_core.c` | `sysctlbyname("kern.sweet_reboot_mode")` + `reboot(0)` |
| `sweetdhcp` | `bin/sweetdhcp` | `sweetdhcp_core.c` | Mach MIG `ipconfig_set_service` (subsystem 20000, routine 20011) via `bootstrap_look_up`/`mach_msg` |

Shared helper: `common/src/raphael_tool_util.c` (`raphael_tool_parse_uint`,
strict unsigned decimal parsing used by `sweettouch`).

## Behavior contracts, evidence and pending items

### `fbsopen BUNDLE`
- **Contract**: exact single reverse-DNS-style bundle identifier (1..255
  chars `[A-Za-z0-9._-]`, non-empty dot-separated labels, no leading/trailing
  dot or `..`). The glue builds a CoreFoundation dictionary with
  `FBSOpenApplicationOptionKeyUnlockDevice` and
  `FBSOpenApplicationOptionKeyPromptUnlockDevice` set to `kCFBooleanTrue`,
  creates `FBSOpenApplicationOptions` via `optionsWithDictionary:`, obtains
  `FBSOpenApplicationService` via `serviceWithDefaultShellEndpoint`, and sends
  `openApplication:withOptions:completion:` with a nil completion.
- **Exit codes**: `0` request handed to FrontBoardServices; `2` usage/invalid
  bundle; `3` dlopen/dlsym failure; `4` FBS object creation failure.
- **Evidence**: `调试记录/2026-12-26-firstboot/结论.md:22-24,39,48`
  (locked launch denial; FBS direct call unlock/open; Settings opens) and
  `调试记录/2026-12-26-opt4/结论.md` (`fbsopen com.apple.Preferences` shows
  Settings), plus bundled entitlements key `com.apple.frontboard.launchapplications`
  observed on the working workspace binary (only as a clue).
- **Pending**: completion is asynchronous and not observed (exit 0 is
  dispatch, not proof the app rendered); launch behavior on the new
  rootfs/kernel and whether the minimal entitlements suffice are T-M2-16
  items.

### `sbswake [u]`
- **Contract**: no argument queries `SBSGetScreenLockStatus` and prints
  `sbswake: lock_ret=<r> locked=<0|1>`; a single exact `u` additionally calls
  `SBSUndimScreen`. Rejects any other/extra argument.
- **Exit codes**: `0` success; `2` usage; `3` framework/symbol failure;
  `4` undim symbol missing; `5` `SBSGetScreenLockStatus` non-zero.
- **Evidence**: `调试记录/2026-12-26-firstboot/结论.md:29,38` (`sbswake u`
  calls `SBSUndimScreen` -> `SWEET FB: display on`; lock status stays locked
  because unlock belongs to `fbsopen`).
- **Pending**: lock status return semantics and SBS symbol availability on
  the new rootfs are T-M2-16 items.

### `sweettouch tap X Y` / `sweettouch swipe X1 Y1 X2 Y2 DURATION_MS`
- **Contract**: logical coordinate space 375x812 (inclusive `x<=375`,
  `y<=812`), normalized to `[0,1]` for HID. `tap` emits DOWN + UP at the same
  point (17 ms dwell = one 60 Hz frame from `board.toml [display].refresh_hz`).
  `swipe` duration 1..60000 ms; steps = max(2, duration_ms/17); plan starts
  with DOWN at the origin, has linear MOVE interpolation, ends with UP at the
  destination, and event delays sum exactly to the requested duration.
- **Exit codes**: `0` all events dispatched; `2` usage/argument/range;
  `3` dlopen/dlsym failure; `4` HID client/event allocation failure.
- **Glue**: dynamic IOKit HID symbols (`IOHIDEventSystemClientCreate`,
  `IOHIDEventSystemClientDispatchEvent`, `IOHIDEventCreateDigitizerEvent`,
  `IOHIDEventCreateDigitizerFingerEvent`, `IOHIDEventAppendEvent`,
  `IOHIDEventSetIntegerValue`) and `CFRelease`; digitizer transducer/mask/
  field constants follow workspace HID interface observations
  (`hackios-raphael/userland/src/inject.c` lines 586-850 is read-only
  interface evidence, not copied code).
- **Evidence**: `调试记录/2026-12-26-display-seam/结论.md:13`
  (`sweettouch swipe 187 680 187 260 300` 375x812 coordinates);
  `调试记录/2026-12-26-opt4/结论.md:36` (synthetic swipe/tap worked);
  `调试记录/2026-12-26-firstboot/结论.md:56` (earlier kernel lacked an HID
  event-system responder, so `IOHIDEventSystemClientDispatchEvent` was a
  no-op). This is a known runtime dependency.
- **Pending**: the new kernel currently implements only the hardware GT9886
  `touch-core` path; synthetic HID dispatch requires a working userland HID
  event system responder on iOS 18.7.8 and is **unverified** (T-M2-16). The
  tool reports failure only when symbol/client/event creation fails, not when
  the event system silently ignores events.

### `sweetreboot normal|bootloader|recovery|fastboot`
- **Contract**: exact one argument; `fastboot` is a documented alias that
  maps to canonical `bootloader`; `normal`/`bootloader`/`recovery` map to the
  same strings. Glue requires uid 0, writes `kern.sweet_reboot_mode` with the
  canonical string, prints `sweetreboot: next reboot mode <mode>` and calls
  `reboot(0)`.
- **Exit codes**: `0` sysctl written and reboot issued; `2` usage/unknown
  mode; `3` sysctl write failed (including missing sysctl; no reboot);
  `4` not root; `5` `reboot` returned an error.
- **Evidence**: `调试记录/2026-12-26-wifi/结论.md:11-13`,
  `刷机/20261226-opt4/logs/reboot-fastboot.log` (workspace log:
  `kern.sweet_reboot_mode: normal -> bootloader` / `sweetreboot: next reboot
  mode bootloader`), `调试记录/2026-12-26-wholephone/结论.md` (`sweetreboot
  normal`). `docs/ARCHITECTURE.md` 5.5 assigns reboot semantics to the
  `platform` subsystem.
- **Pending/blocker**: the current `raphael-ios18` kernel series has no
  `kern.sweet_reboot_mode` sysctl (see `kernel/patches` and
  `drivers/protocol/power-policy`; platform owns the policy internally). The
  tool therefore fails explicitly at step 3 on the new kernel until a
  root-only userland reboot-request sysctl is added by a kernel/platform
  task; no fallback/reboot-without-mode is performed.

### `sweetdhcp [interface]`
- **Contract**: optional interface (default `en0`), 1..15 chars
  `[A-Za-z0-9._-]`, not starting with `-`/`.`. The portable core encodes the
  64-byte binary plist `{"ConfigMethod":"DHCP"}` and the 72-byte
  `ipconfig_set_service` Mach MIG request (subsystem 20000, routine 20011,
  complex message with OOL descriptor, NDR little-endian record, 16-byte
  interface name, `method_length`), and parses the 168-byte reply
  (`result`, `service[128]`, `status`). Glue looks up
  `com.apple.network.IPConfiguration`, sends the request via `mach_msg`, and
  maps status 0..7 / unknown.
- **Exit codes**: `0` setservice returned status 0; `2` usage/invalid
  interface; `3` plist/request encode failure; `4` service lookup failure;
  `5` mach_msg failure or malformed reply; `6` MIG `result` non-zero; `7`
  setservice status non-zero.
- **Evidence**: `调试记录/2026-12-26-opt4/结论.md:60` and
  `刷机/20261226-opt4/rootfs/sweet-wifinet.sh:33` (repeated `sweetdhcp en0`
  trigger; IPConfiguration setservice MIB 20011) and the working workspace
  `sweetdhcp` source as an MIB/wire-layout clue.
- **Portable DHCPv4 codec**: `sweetdhcp_core.c` also contains the RFC 2131
  DISCOVER/REQUEST builders and OFFER/ACK parser (magic cookie, broadcast
  flag, options 53/50/54/55/1/3/6/51, bounds/truncation checks) as the
  portable network-path codec for the future raw `ue0`/recovery path; the
  iOS glue does not reimplement DHCP frame exchange because configd's
  IPConfiguration plugin owns it (evidence above). It is host-tested and
  linked into the tool.
- **Pending**: IPConfiguration availability/setservice behavior and status
  codes on the new rootfs are T-M2-16; DHCP packet exchange by configd and
  lease/DNS effects are unverified on the new system.

## Entitlements

Each executable is signed `ldid -Cadhoc` with a minimal plist under
`userland/tools/entitlements/`:
- `fbsopen.plist`: `com.apple.frontboard.launchapplications`,
  `com.apple.private.security.no-sandbox`, `platform-application`.
- `sbswake.plist`, `sweettouch.plist`, `sweetreboot.plist`,
  `sweetdhcp.plist`: `com.apple.private.security.no-sandbox`,
  `platform-application`.
- **Pending**: the working workspace binaries were platform tools with
  broader LaunchServices/MobileInstall entitlements (clue only); the
  minimized set above still needs T-M2-16 AMFI/entitlement validation, and
  further minimization (e.g. removing `no-sandbox` where unnecessary) is a
  follow-up after device evidence.

## Build and host tests

```sh
# Portable cores on Linux (no SDK/device/network; also run by ./tools/check):
./userland/tools/tests/run_tests.sh /tmp/raphael-tools-host

# Full arm64e/iOS Mach-O build on macOS (CI uses the same commands):
./tools/build userland --xcode-sdk \
  --ldid inputs/userland/toolchain/ldid_macosx_x86_64 \
  --manifest userland/targets.toml \
  --output artifacts/userland-tools-ci/run1
./tools/build userland --verify artifacts/userland-tools-ci/run1
```

`./tools/check` runs `userland/tools/tests/test_tools.c` (180 checks) plus
`tests/test_userland_tools.py` (manifest/entitlements/static checks, fake
toolchain build/verify, workflow policy and mutation failures).

## Not in this task

Not installed into the rootfs overlay (T-M2-13 is already complete; overlay
entries and device deployment belong to T-M2-16/follow-up), not run on a
device, and no change to `runtime/overlay.toml`, `kernel/`, or
`docs/TASKS.md`.
