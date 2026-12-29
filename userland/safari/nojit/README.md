# libSweetNoJIT.dylib

<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->

`src/sweet_nojit.c` is a minimal constructor-only dylib built as target
`sweet-nojit` with install name `/usr/lib/libSweetNoJIT.dylib`. Its
`__attribute__((constructor))` sets `JSC_useJIT=0` and
`JavaScriptCoreUseJIT=0` with overwrite enabled so both names are forced
before WebContent initializes JavaScriptCore.

Evidence: `调试记录/2026-12-26-opt4/结论.md:103` records the PAC-less
Snapdragon 855 `retab` (`0xd65f0fff`) `EXC_BAD_INSTRUCTION` and the working
constructor log (`JSC=0 JSC2=0`). The dylib is loaded into the WebContent
process via `LC_LOAD_DYLIB` injection by `sweetinject`, keeping `pidversion`
unchanged (no `execve`). No log file or other side effect is written.

Host tests `dlopen` the compiled shared object and verify both environment
variables become `0`, including when pre-existing values are `1`; source
mutations (no overwrite or omitted variable) fail. Device JavaScriptCore
behavior and the absence of JIT crashes on the new rootfs are T-M2-16 items;
no Apple JSC source pin is recorded for the two variable names yet.
