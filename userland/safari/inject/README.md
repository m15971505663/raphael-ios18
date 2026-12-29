# sweetinject: Mach-O `LC_LOAD_DYLIB` injection and signing

<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->

`sweetinject` is built as an arm64e/iOS executable target (`bin/sweetinject`,
`ldid -Cadhoc` + minimal platform entitlements) and is also host-compiled by
`tests/test_userland_safari.py` with a synthetic Mach-O fixture and fake
`ldid`.

## Portable core (`include/macho_inject_core.h`, `src/macho_inject_core.c`)

- Accepts thin 64-bit little-endian ARM64 Mach-O (`MH_EXECUTE`/`MH_DYLIB`),
  validates header, all load commands, section file ranges, `LC_SYMTAB`
  ranges and any existing `LC_CODE_SIGNATURE` range.
- Injects one deterministic `LC_LOAD_DYLIB` command (timestamp/versions 0)
  only into zero header slack before the first file-backed section/symbol
  data. Rejects duplicates, bad dylib install names, insufficient slack,
  non-zero slack, truncated files and out-of-bounds commands.
- Verifies the injected dylib entry (exactly one) and, for signed output,
  SuperBlob/CodeDirectory magic, `CS_ADHOC (0x2)`, identifier match and
  embedded entitlements slot presence.

## CLI (`src/sweetinject_main.c`)

```sh
sweetinject inject \
  --input WebContent.orig --output WebContent.patched \
  --dylib /usr/lib/libSweetNoJIT.dylib \
  --ldid <pinned/ldid> \
  --identifier com.apple.WebKit.WebContent \
  --entitlements <local/original-ents.plist>
sweetinject check --input WebContent.patched \
  --dylib /usr/lib/libSweetNoJIT.dylib \
  --identifier com.apple.WebKit.WebContent
```

`inject` mutates only an in-memory copy, writes a staging file in the output
directory, invokes `ldid -Cadhoc -I<id> -S<ents>` with `fork`/`execv` (no
shell), re-reads the signed file to verify the dylib entry, adhoc signature,
identifier and entitlements slot, and only then atomically `rename()`s onto
`--output`. Any failure leaves an existing output untouched and removes the
staging file. Exit codes: `0` success; `2` usage/argument/input validation;
`3` Mach-O injection/check failure; `4` `ldid` execution/signing failure;
`5` signed output verification failure; `6` output staging/rename failure.

The original WebContent binary and Apple original entitlements are not in the
repository; tests only use synthetic Mach-O fixtures and local temporary
copies. Real device replacement and AMFI validation remain T-M2-16.
