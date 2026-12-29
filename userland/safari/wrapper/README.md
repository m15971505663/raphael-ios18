# MobileSafari container URL wrapper

<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->

- `include/safari_container_core.h`, `src/safari_container_core.c`: portable
  C11 core (host-tested on Linux). Validates container components/identifiers,
  builds metadata paths, and deterministically selects the lexicographically
  first container whose metadata reader reports the requested identifier.
- `src/safari_wrapper_main.c`: iOS glue. Loads `libobjc.A.dylib`, Foundation
  and `MobileSafariUI` with `dlopen`, resolves Objective-C runtime and
  Foundation selectors with `dlsym`, replaces `NSFileManager` instance methods
  `safari_mobileSafariContainerDirectoryURL`,
  `safari_mobileSafariGroupContainerDirectoryURL` and
  `containerURLForSecurityApplicationGroupIdentifier:`, then calls
  `MobileSafariUIMain(argc, argv, envp)` in-process.

Root cause/evidence: `调试记录/2026-12-26-opt4/结论.md:97-98` (container URL
nil with LaunchServices `_containerized=0`; method set and
`MobileSafariUIMain` entry). The wrapper never calls `execve`/`posix_spawn`
because workspace evidence line 102 shows `execve` changes `pidversion` and
invalidates RunningBoard's cached audit token. No Apple headers are included;
the device glue is compiled as the `mobilesafari-wrapper` target with
`ldid -Cadhoc -Icom.apple.mobilesafari -S...`.

Limits/pending: actual `NSFileManager` method presence on iOS 18.7.8,
container metadata contents, and full production entitlements (not committed)
are T-M2-16 items. The CI baseline entitlement plist contains only generic
platform keys and is not claimed sufficient for a real app launch.
