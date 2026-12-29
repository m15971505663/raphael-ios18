# Safari host tests (T-M2-12)

`run_tests.sh` runs `tests/test_userland_safari.py`. The suite compiles the
portable wrapper core, NoJIT dylib and `sweetinject` with the host C compiler
(no iOS SDK, network, private inputs or device needed) and covers:

- source/SPDX/entitlements/manifest/workflow contracts and mutations;
- wrapper container resolution with synthetic container trees and metadata
  reader callback;
- NoJIT constructor environment behavior (preset and unset env) and source
  mutations;
- Mach-O injection success/determinism/`check`, duplicate/missing/invalid
  dylib, bad `ldid` failures, wrong identifier/adhoc flags/entitlements,
  truncation/out-of-bounds/short or non-zero slack, atomic output preservation
  and mutation visibility;
- build framework `sign_identifier` (`ldid -I`) handling with fake toolchain
  plus manifest tamper rejection.
