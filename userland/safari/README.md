# Safari / WebContent fixes (T-M2-12)

Clean-room sources for the two Safari/WebContent root-cause fixes and the
Mach-O injection/signing tool. No code, script, or binary from the deprecated
repositories is copied; workspace evidence under `调试记录/2026-12-26-opt4/`
is used only as a lead and re-expressed here as explicit mechanisms, with
device validation still tracked by T-M2-16. Apple original binaries and Apple
original entitlement lists are **not included** in this repository.

## Components and targets

`userland/targets.toml` registers three targets built on the macOS
`macos-15-intel` runner with the plan B Xcode iPhoneOS SDK + pinned
`ldid v2.1.5-procursus8` (see `userland/TOOLCHAIN.md`):

| target | output | kind | signing | purpose |
| --- | --- | --- | --- | --- |
| `mobilesafari-wrapper` | `bin/MobileSafari.wrapper` | `MH_EXECUTE` | `ldid -Cadhoc -Icom.apple.mobilesafari -Sentitlements` | replace MobileSafari executable; swizzle container URL methods in-process, then call `MobileSafariUIMain` |
| `sweet-nojit` | `lib/libSweetNoJIT.dylib` | `MH_DYLIB` (`/usr/lib/libSweetNoJIT.dylib`) | `ldid -Cadhoc -S` (no entitlements) | constructor sets `JSC_useJIT=0` and `JavaScriptCoreUseJIT=0` before WebContent initializes JavaScriptCore |
| `sweetinject` | `bin/sweetinject` | `MH_EXECUTE` | `ldid -Cadhoc -Sentitlements` | inject/check `LC_LOAD_DYLIB` on a Mach-O copy, invoke pinned `ldid -Cadhoc -I<id> -S<ents>` and publish atomically |

`ldid` identifier pinning (`-I`) is expressed in the target manifest through
the optional `sign_identifier` field supported by `userland/build_framework.py`;
the build framework verifies that the CodeDirectory identifier matches it and
records it in `manifest.json`.

## Root causes and mechanisms (evidence in this repository)

- **MobileSafari container URL nil** (`调试记录/2026-12-26-opt4/结论.md:97-98`):
  system MobileSafari has LaunchServices `_containerized=0`; SafariCore's
  container URL lookup reaches `LSApplicationRecord.dataContainerURL` which is
  nil, and `-[NSURL initFileURLWithPath:isDirectory:]` raises
  `NSInvalidArgumentException`. Workspace evidence shows the fix replaces the
  `NSFileManager` instance methods `safari_mobileSafariContainerDirectoryURL`,
  `safari_mobileSafariGroupContainerDirectoryURL` and
  `containerURLForSecurityApplicationGroupIdentifier:` with implementations
  that scan container metadata (`MCMMetadataIdentifier` in
  `.com.apple.mobile_container_manager.metadata.plist`) for
  `com.apple.mobilesafari` / `group.com.apple.safari` and return a file URL,
  then invoke `MobileSafariUI`'s `MobileSafariUIMain`.
  `userland/safari/wrapper/` reimplements this cleanly: the portable core
  validates components/identifiers and deterministically selects the matching
  metadata container; the thin glue resolves Objective-C runtime and
  Foundation symbols with `dlopen`/`dlsym` (no Apple private headers), replaces
  the three `NSFileManager` methods with `method_setImplementation()` and calls
  `MobileSafariUIMain` from the loaded `MobileSafariUI` framework. It never
  calls `execve`/`posix_spawn`, so `pidversion` and the RunningBoard cached
  audit token are preserved (workspace evidence line 102 records that
  `execve` increments `pidversion` and causes WebProcess assertion
  `SecTaskLoadEntitlements error=3` / white pages).
- **WebContent JIT `retab` SIGILL** (`调试记录/2026-12-26-opt4/结论.md:102-103`):
  on the PAC-less Snapdragon 855, JavaScriptCore emitted `retab` (`0xd65f0fff`)
  and WebContent died with `EXC_BAD_INSTRUCTION`; the workspace evidence
  records a constructor in `libSweetNoJIT.dylib` setting both
  `JSC_useJIT=0` and `JavaScriptCoreUseJIT=0` before JavaScriptCore starts
  (and rendering working after `LC_LOAD_DYLIB` injection without `execve`).
  `userland/safari/nojit/src/sweet_nojit.c` implements exactly that constructor
  (`__attribute__((constructor))`, `setenv(..., "0", 1)` twice). Direct
  JavaScriptCore source inspection and runtime effect on the new rootfs remain
  T-M2-16 items; the clean-room mechanism is intentionally minimal and has no
  file/log side effects.
- **Injection + signing instead of wrapper `execve`**: `sweetinject` adds one
  deterministic `LC_LOAD_DYLIB` only into zero Mach-O header slack, rejects
  duplicates/truncation/out-of-bounds/short or non-zero slack, runs
  `ldid -Cadhoc -I<identifier> -S<entitlements>` via `execv` (no shell), then
  re-parses the signed output to require the injected dylib and a valid
  `CS_ADHOC` CodeDirectory with matching identifier and embedded entitlements
  slot before atomically `rename()`-ing into place. Any failure leaves a
  pre-existing output untouched and removes the staging file. `check` mode
  validates the dylib entry and adhoc signature.

## Entitlements policy

The repository only carries minimal build-baseline plists
(`entitlements/mobilesafari-wrapper.plist` and
`entitlements/sweetinject.plist`: `platform-application` and
`com.apple.private.security.no-sandbox`). Apple's original MobileSafari /
WebContent entitlement plists (observed as 171 / 29 keys in the old workspace
archive) are **not included** and are not copied from it. For real deployment,
re-sign the wrapper and the patched WebContent copy with locally obtained
original entitlements (for example via `ldid -e` from the local backup and
`sweetinject --entitlements ... --identifier com.apple.WebKit.WebContent`);
T-M2-16 verifies the resulting AMFI/entitlement behavior. No real device is
touched by this task; overlay integration is left to the follow-up
T-M2-16/T-M2-13 boundary.

## Build, CI and tests

```sh
# macOS runner / CI (plan B, pinned ldid):
./tools/build userland --xcode-sdk \
  --ldid inputs/userland/toolchain/ldid_macosx_x86_64 \
  --manifest userland/targets.toml \
  --output artifacts/userland-tools-ci/run1
./tools/build userland --verify artifacts/userland-tools-ci/run1

# Host tests (no SDK/network/device; also run by ./tools/check):
./userland/safari/tests/run_tests.sh
python3 -m unittest tests/test_userland_safari.py -v
```

`.github/workflows/userland.yml` builds `userland/targets.toml` twice,
verifies both outputs, diffs them for byte determinism, prints SHA-256, and
uploads the three Safari artifacts + manifest under the `userland-safari`
artifact. Host tests cover wrapper container-resolution behavior, NoJIT
constructor env behavior and mutations, Mach-O injection/check success,
duplicate/bad-signature/truncation/bounds/slack failures, atomic output
preservation, source/entitlements/workflow contracts, and fake-toolchain
`sign_identifier` builds with manifest tamper rejection.

## Pending / limits

- No device installation; system file replacement and runtime overlay entries
  are not changed here (T-M2-16 with explicit confirmation).
- Original MobileSafari/WebContent entitlements are local/private and must be
  supplied at deployment; the CI baseline plists are not claimed sufficient.
- Real device re-verification of wrapper swizzling, NoJIT behavior, AMFI and
  `sweetinject` output on the new rootfs/kernel is T-M2-16.
- Direct JavaScriptCore source pin for the two environment variable names is
  not recorded; the mechanism is currently based on the workspace evidence
  and host constructor behavior tests.
