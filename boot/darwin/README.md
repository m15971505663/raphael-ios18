# boot/darwin

Minimal self-developed DarwinLoader/DarwinBoot handoff for the boot chain
(T-M1-08; XNU `boot_args` mapping/entry ABI T-M1-18; `docs/ARCHITECTURE.md`
4.2, ADR-0003). It consumes the profile selection produced by `boot/menu`,
assembles deterministic canonical bootargs from registered profile/subsystem
configuration, validates the memory map/reserved regions, transfers the ADT
location/size, builds the shared `raphael_boot_handoff_t` block, maps the
handoff/ADT/bootargs into Apple's arm64 `boot_args` minimal subset and wraps
the jump to the XNU entry using the XNU register ABI.

No upstream DarwinBoot/UniXNU code is imported. All C sources are freestanding
C11 with no libc calls, heap allocation, MMIO, hardware retries or timing
heuristics. XNU kernel sources/patches are not modified here, and no XNU
source file is copied into this repository.

## Files

- `include/darwin.h`: freestanding C11 request/prepared structures, bootargs
  encoding contract, error semantics and compile-time layout assertions for
  the shared T-M1-08 staging handoff plus the fixed-profile direct request
  (`raphael_darwin_fixed_request_t`).
- `include/xnu_boot_args.h`: T-M1-18 arm64 XNU `boot_args` ABI-layout mirror,
  kernel-window parameter struct, XNU prepared state/jump callback contract,
  source citations and compile-time layout assertions.
- `include/darwin_arch.h`: `raphael_darwin_arch_jump_xnu` (XNU arm64 entry
  ABI) and `raphael_darwin_boot` device glue declarations.
- `src/darwin.c`: pure logic (`raphael_darwin_assemble_bootargs`,
  `raphael_darwin_prepare`, `raphael_darwin_enter`) for the shared staging
  handoff contract and the direct-chain fixed-profile
  `raphael_darwin_prepare_fixed` (one-shot PROFILE request -> exact profile,
  no boot/menu selection/fallback).
- `src/darwin_xnu.c`: pure logic (`raphael_darwin_xnu_prepare`,
  `raphael_darwin_xnu_enter`, `raphael_darwin_xnu_prepare_fixed`) validating
  the XNU kernel-managed window / ADT / kernel entry / CommandLine bounds
  and deterministically filling the `raphael_xnu_boot_args_t` subset.
- `src/darwin_arch_glue.c`: `raphael_darwin_boot` device glue connecting
  `raphael_darwin_xnu_enter` to the aarch64 asm jump.
- `arch/aarch64/jump.S`: `raphael_darwin_arch_jump_xnu` C-to-XNU entry ABI
  adapter (`x0 = boot_args`) and branch to the validated XNU entry; never
  returns.
- `config.py`: host generator from `boards/profiles/<name>.toml` + subsystem
  manifests `[[boot_args]]` to a deterministic `raphael_boot_config_t`
  initializer header (no board/profile data copied into C code).
- `tests/test_darwin.c`: standalone C11 host tests (`darwin_host`).
- `run_tests.sh`: host test entry (outputs to gitignored
  `artifacts/boot-darwin/`).
- `build.sh`: repeatable `aarch64-none-elf` freestanding cross-compile
  (objects + partial-linked `raphael_darwin.o`, verifies no undefined symbols;
  outputs to gitignored `artifacts/boot-darwin/`).

## Data flow and selection

**M1 device direct chain** (`raphael_darwin_prepare_fixed`/
`raphael_darwin_xnu_prepare_fixed`): the embedded stage0 one-shot `PROFILE`
request names the single profile for this image; `boot/darwin` resolves it
directly against `raphael_boot_config_t.profiles[]` by exact name. There is no
`menu_config`, default or fallback: request kind `NONE` fails with
`EMPTY_CONFIG`, unknown profiles fail with `UNKNOWN_PROFILE`, bad
version/kind/profile fail explicitly, and outputs/bootargs buffer stay
untouched on failure. `boot/device` compiles/links this path without
`boot/menu` or `boot/uefi`.

**Host/E2E legacy API** (`raphael_darwin_assemble_bootargs`,
`raphael_darwin_prepare`, `raphael_darwin_enter`): `boot/menu`
(`boot_menu_select`) resolves the one-shot request / default / fallback order
and produces `raphael_boot_menu_selection_t`. `boot/darwin` only consumes
that selection result and the originating `menu_config` (for the selected
profile name): it never re-selects, never silently falls back, and contains
no diagnostic switches or timing loops. The selected profile name
(`menu_config->entries[selection->primary_index].name`) must exist in the
`raphael_boot_config_t` profile list; otherwise the handoff fails with
`UNKNOWN_PROFILE`.

`config.py` is the host-side bridge from configuration truth to C:

```sh
python3 boot/darwin/config.py generate --root . \
  --output artifacts/boot-darwin/darwin_config.h
```

It reads `boards/profiles/*.toml` plus `kernel/subsystems/*/manifest.toml`
`[[boot_args]]` registrations, rejects unknown boot-args, duplicate references,
daily references to `debug-only`/`diagnostic-temp` entries, invalid boot-arg
names/values, malformed profiles/manifests and contract-bound overflow, and
emits sorted profile entries plus one model-owned raw bootargs blob. Output is
deterministic; generated headers are never committed.

## Bootargs contract

### Configuration input (`raphael_boot_config_t`)

- `version == RAPHAEL_BOOT_CONTRACT_VERSION`; `1..RAPHAEL_BOOT_MAX_PROFILES`
  unique canonical NUL-padded profile names.
- `profiles[i].bootargs_count` selects consecutive raw entries from the single
  `config.bootargs` byte range: profile 0 owns the first count entries, profile
  1 the next, etc. The total entry count must equal the sum of all profile
  counts and consume the byte range exactly.
- The byte range is a sequence of non-empty NUL-terminated entries; each entry
  is `name` (flag) or `name=value` (non-empty value). Empty bootargs must be
  encoded as `data == NULL, size == 0`; any other NULL/size combination fails.
- `name` is 1..N ASCII characters from `[A-Za-z0-9_.-]` (no whitespace, `=`,
  quote, backslash, control or non-ASCII bytes).
- `value` is printable ASCII `0x20..0x7e`; control bytes and non-ASCII bytes
  are rejected. `=` is allowed inside a value (split on the first `=`).
- Duplicate boot-arg names within one profile are rejected with
  `RAPHAEL_BOOT_ERR_DUPLICATE_ENTRY` (no first/last-wins rule). The same name
  may appear in different profiles.

### Canonical output (`raphael_boot_bootargs_t`)

- Selected profile tokens are emitted in configuration order (no sorting).
- Tokens are separated by exactly one ASCII space `0x20`; no leading/trailing
  space; output is NUL-terminated; `size` excludes the trailing NUL.
- Flag tokens emit `name`.
- Value tokens emit `name=value` when every value byte is printable ASCII
  except space `0x20`, double quote `0x22` and backslash `0x5c`. Otherwise they
  emit `name="escaped"`: `"` becomes `\"` and `\` becomes `\\`; all other
  value bytes are emitted verbatim (controls/non-ASCII already rejected).
- An empty selected profile emits an empty string (`size == 0`,
  `buffer[0] == '\0'`); capacity must still be at least 1.
- Capacity includes the trailing NUL. If the canonical string does not fit,
  assembly fails with `RAPHAEL_BOOT_ERR_INVALID_CONFIG` before writing any
  byte (no partial bootargs, no retry/truncation).

## Memory map, ADT and XNU entry

- Memory map: `version == 1`, `1..RAPHAEL_BOOT_MAX_MEMORY_REGIONS` non-NULL
  regions, `size > 0`, `kind <= RAPHAEL_BOOT_MEMORY_ADT`, `attributes == 0`,
  no `base + size` overflow and no pairwise overlap (adjacent half-open ranges
  allowed). `RESERVED` regions are validated and handed off unchanged together
  with every other input region (DarwinLoader does not allocate/modify memory).
- ADT: non-NULL base, `size > 0`, 4-byte aligned base (`boot/adt/adtlib.py`
  aligns ADT node headers/properties to 4 bytes), no overflow, and
  `[base, base + size)` completely contained in one
  `RAPHAEL_BOOT_MEMORY_ADT` region. Base/size are passed unchanged into
  `handoff.adt`.
- XNU entry: non-zero, 4-byte aligned (AArch64 instruction alignment) and
  inside a `RAPHAEL_BOOT_MEMORY_KERNEL` region with at least 4 bytes remaining.
- On success the handoff carries `version = 1`, exact
  `struct_size = sizeof(raphael_boot_handoff_t)`, the validated memory map,
  ADT base/size, `config` pointer, zero-padded `selected_profile`, and zeroed
  `reserved[]`. Prepared output carries the canonical bootargs (pointing into
  the caller buffer), token count, validated entry and zeroed reserved field.

## XNU arm64 `boot_args` mapping and entry ABI (T-M1-18)

Source verification is against pinned XNU `xnu-11215.81.4` commit
`d4514f0bc1d3f944c22d92e68b646ac3fb40d452` (`pins/xnu.toml` `[xnu].commit` and
`[boot_args]` table; no XNU source copied):

- Entry register convention (target `config_pmap_ppl`):
  `osfmk/arm64/start.s:229-232` (`_start` branches to `start_first_cpu`),
  `osfmk/arm64/start.s:460-472` (comment `x0 - Boot args`, `mov x20, x0`),
  `osfmk/arm64/start.s:481-486` (pre-MMU loads from `x20`), and
  `osfmk/arm64/start.s:795-797` (KVA of boot_args moved to `x0` before
  `arm_init`). Compiled arm64 files are listed in
  `osfmk/conf/files.arm64:51,63` and `pexpert/conf/files.arm64:1,5`.
  `CONFIG_SPTM` has a different `osfmk/arm64/sptm/start_sptm.s:54-90` trampoline
  (x0 sentinel, x1 boot args) and is not the mapped target.
- Layout: `pexpert/pexpert/arm64/boot.h:25` (`BOOT_LINE_LENGTH = 1024`),
  `:31-38` (`struct Boot_Video`), `:46` (`kBootFlagsDarkBoot = 1ULL << 0`),
  `:52-55` (`kBootArgsRevision2=2`, `kBootArgsVersion2=2`) and `:57-71`
  (`struct boot_args`). `osfmk/arm64/genassym.c:349-353` confirms generated
  assembly offsets for `virtBase`/`physBase`/`memSize`/`topOfKernelData`/
  `bootFlags`. The mirror fixes `sizeof=1152`, `align=8` and every field
  offset with compile-time assertions.
- Field semantics: `osfmk/arm64/arm_vm_init.c:1863-1864` (virtBase/physBase),
  `:1879` (`physBase + memSize` extent), `:1881` (`memSizeActual` fallback to
  `memSize` when zero), `:1899,1976` (`topOfKernelData` physical boundary),
  `:1513-1538,1599-1601` (device tree sits in the KVA window ending at
  `topOfKernelData` and is slid by `PE_slide_devicetree`),
  `pexpert/arm/pe_init.c:412-424` (`deviceTreeP`/`deviceTreeLength` consumed
  directly), `pexpert/arm/pe_bootargs.c:7-12` (`CommandLine` returned to
  `PE_parse_boot_argn`) and `bsd/kern/bsd_init.c:1222-1226` (`bootFlags`
  honored from revision 2).

Mapping rules (`raphael_darwin_xnu_prepare`):

- Validates `raphael_xnu_boot_params_t`: non-zero `virt_base`/`phys_base`/
  `mem_size`, no `phys_base + mem_size` or `virt_base + mem_size` overflow,
  `top_of_kernel_data` inside `[phys_base, phys_base + mem_size]`, and
  non-zero `mem_size_actual >= mem_size` (zero is XNU's fallback sentinel).
- Validates the shared request through `raphael_darwin_prepare` (or
  `raphael_darwin_prepare_fixed` for the direct chain) using a bounded local
  canonical buffer so over-long bootargs / small caller capacity cannot touch
  caller outputs; requires `CommandLine` length <= 1023
  characters (1024-byte array including NUL), `deviceTreeLength` <= UINT32_MAX,
  ADT physical range inside `[phys_base, top_of_kernel_data]`, and
  `kernel_entry` inside `[phys_base, top_of_kernel_data)` (plus the shared
  KERNEL-region/alignment checks).
- Fills `raphael_xnu_boot_args_t` deterministically: `Revision = 2`,
  `Version = 2`; copies caller `virtBase`/`physBase`/`memSize`/
  `topOfKernelData`/`memSizeActual`/`bootFlags`; maps `deviceTreeP =
  adt_phys - phys_base + virt_base` (XNU arm64 uses a KVA pointer, see
  `arm_vm_physmap_slide`/`PE_slide_devicetree`) and `deviceTreeLength =
  adt.size`; copies canonical bootargs inline into `CommandLine` with zero
  padding; zeroes all remaining unmapped bytes/padding.
- `Video.*` is populated deterministically from `RAPHAEL_XNU_VIDEO_*` in
  `xnu_boot_args.h`, which mirror the sourced `boards/raphael/board.toml`
  `[display]` `early_fb_*` parameters and `raphael_early_stage_facts.h`
  `RAPHAEL_EARLY_FB_*` facts: `v_baseAddr = 0x9C000000 | 1 = 0x9C000001`
  (bit0=1 is XNU `video_console.c`'s physical-address flag convention, so
  `initialize_screen` maps the real framebuffer via `ml_io_map_unmappable`
  in both pre- and post-KMEM phases), `v_display = 1`, `v_rowBytes = 4320`,
  `v_width = 1080`, `v_height = 2340`, and `v_depth = 32` (low 8 bits depth=32,
  scale bits 16..23 = 0 -> `v_scale = 1`, rotate = 0). Populating non-zero
  `v_height`/`v_rowBytes` also sizes the `arm_vm_init` L3 framebuffer window
  and fixes the `PE_init_iokit` `show_progress` infinite loop when
  `display_size = PE_state.video.v_height` was 0 (`exp34` root cause); L5
  device evidence on guard branch `exp35-real-video` (`exp35`) crossed that
  loop and ran through `InitIOKit`. `machineType` remains zero (not used on
  arm64). `raphael_xnu_boot_params_t` window values are caller/platform-supplied;
  device memory facts (virt/phys window, `topOfKernelData`, `memSizeActual`)
  remain pending T-M1-16 and are not guessed here.
- All failures leave `*out_prepared`/`*prepared_storage` and the caller
  bootargs buffer untouched and never invoke the jump callback.

XNU entry ABI and staging compatibility:

- `raphael_darwin_arch_jump_xnu` (`arch/aarch64/jump.S`) now implements the
  XNU arm64 entry ABI: C `(entry=x0, boot_args=x1)` branches to `entry` with
  `x0 = boot_args` (machine code `mov x2,x0; mov x0,x1; br x2`). On device
  `raphael_darwin_boot(request, boot_params, prepared_storage)` prepares via
  `raphael_darwin_xnu_enter` and jumps through this wrapper; XNU reads
  `boot_args` in `x0`.
- The T-M1-08 shared handoff staging ABI (`raphael_darwin_prepare/enter` and
  the x0=handoff/x1=bootargs/x2=size jump callback) is retained in
  `include/darwin.h`/`src/darwin.c` for host E2E compatibility (T-M1-17) and
  as the shared handoff contract; device entry uses the T-M1-18 XNU
  `boot_args` path above.

## Error semantics

All failures return a negative `raphael_boot_result_t` and leave
`*out_prepared`, `*prepared_storage`, `*out_bootargs`, `*out_count` and the
caller bootargs buffer untouched (see `include/darwin.h` and
`include/xnu_boot_args.h` for the complete mapping):

- `INVALID_ARGUMENT`: NULL required pointer/fields, NULL ADT base, invalid
  request kind or malformed/empty fixed-profile request profile.
- `BAD_VERSION`: menu config/selection/boot config/memory map/request version
  != 1.
- `EMPTY_CONFIG`: empty boot config profile list, empty menu entries, or a
  fixed-profile `NONE` request (no profile embedded).
- `DUPLICATE_ENTRY`: duplicate profile names or duplicate boot-arg names in a
  profile.
- `UNKNOWN_PROFILE`: selected menu profile absent from boot config.
- `BAD_ALIGNMENT`: misaligned prepared storage, ADT base or kernel entry.
- `OVERLAP`: overlapping memory-map regions.
- `INVALID_CONFIG`: malformed config/bootarg entries, count/blob mismatch,
  memory-map bounds/kind/attributes, ADT bounds/containment, entry outside a
  `KERNEL` region, canonical bootargs not fitting caller capacity, or XNU
  window/ADT/length/entry bounds failures listed above.

## Build and tests

```sh
./boot/darwin/run_tests.sh            # C11 host tests -> artifacts/boot-darwin/darwin_host
./boot/darwin/build.sh [output-dir]   # default artifacts/boot-darwin (gitignored)
python3 -m unittest tests/test_boot_darwin.py -v
```

`run_tests.sh` compiles with `-std=c11 -Wall -Wextra -Werror -O2
-fno-builtin` and links `boot/menu/src/boot_menu.c` plus `darwin.c` and
`darwin_xnu.c` for selection/mapping fixtures. `build.sh` compiles `darwin.c`,
`darwin_xnu.c`, `darwin_arch_glue.c` and `jump.S` with
`clang --target=aarch64-none-elf -std=c11 -Wall -Wextra -Werror -O2
-ffreestanding -fno-builtin -fno-stack-protector
-fno-asynchronous-unwind-tables -mgeneral-regs-only`, partial-links with
`ld.lld -m aarch64elf -r --fatal-warnings` into `raphael_darwin.o`, verifies
no undefined symbols with `nm --undefined-only`, and prints SHA256 hashes.
Outputs are gitignored and never committed; two builds are byte-identical.

C host tests cover normal/empty/ordered/quoted bootargs, exact capacity and
length expansion, duplicate/illegal characters, malformed token/blob count,
unknown profile, menu-selection integration, memory-map versions/overlap/
reserved pass-through, ADT pointer/size/alignment/region containment, XNU
entry validation, failure untouched outputs, no-jump-on-failure, jump payload
and contract layout; T-M1-18 adds `raphael_xnu_boot_args_t` layout/offset/
alignment/endianness assertions, field mapping, inline CommandLine copy,
zero-padding, exact 1023-character/1024-byte capacity boundaries, window/ADT/
entry/bad-input failures with untouched outputs, enter no-jump/failure
isolation, and deterministic repeated mapping. `tests/test_boot_darwin.py`
additionally runs mutation checks (including T-M1-18 mutation checks for ADT
top containment, entry window, memSizeActual, deviceTreeP translation,
Revision, zeroing, CommandLine limit, failure jump/output mutation), source
pin/citation checks, jump.S machine-code ABI checks with old-staging negative
fixture, generator tests and reproducible cross-compile checks.

## Not in this task

- UEFI memory discovery/block/FAT (already in `boot/uefi`) and boot v2
  packaging/loading (`boot/pack`, `tools/build boot` T-M1-09).
- XNU kernel changes/patches, real-device `boot_args`/memory window facts
  (pending T-M1-16), `Video`/display video info, or SPTM trampoline support.
- Real-device RAM boot and runtime evidence (T-M1-09/T-M1-16).
