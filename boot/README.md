# boot/

Self-developed boot chain for raphael-ios18 (ADR-0003, `docs/ARCHITECTURE.md`
4.2). No upstream boot-chain code is imported; board/hardware facts stay in
`boards/raphael/board.toml` and profile truth stays in `boards/profiles/`.

## Data flow

```text
ABL (stock boot image is Android boot v0; boot/pack supports v0/v2.  The
     host T-M1-09 target packs v2 whose ABL acceptance is unverified until
     T-M1-16; the T-M1-23 device target packs v0 with a gzip arm64 Image in
     the kernel section, matching the stock observation)
  └─▶ boot/stage0 (payload parser; host/device entry wrappers in
        stage0/arch/aarch64/entry.S and shared jump.S)
        - ABL entry, payload bounds, one-shot boot request parsing
        - builds initial handoff block (raphael_boot_handoff_t)
        └─▶ boot/device (M1 direct chain, fixed embedded PROFILE request)
              └─▶ boot/darwin (fixed-profile API, no boot/menu selection)
                    - validates memory map/ADT/entry and the embedded
                      one-shot PROFILE request; unknown/NONE fails closed
                    - assembles registered bootargs for that profile,
                      fills XNU boot_args, transfers control to XNU
                    └─▶ XNU kernel + kernel.adt + bootargs
```

`boot/uefi/` (minimal runtime/memory map/block/FAT/console/keys) and
`boot/menu/` (one-shot request > default > fallback selection, with
`boot/menu/config.py` generated menu config) remain independent modules with
their own host tests, but **the M1 device chain does not compile or link them
and does not generate/read `menu_config.h` or `boot/menu/menu.toml`**. The
host target (`tools/build boot`, default `--target host`, T-M1-09) retains
the UEFI/menu/darwin packaged layout for host E2E compatibility.

On a real device (`--target device`, T-M1-23) `boot/device/` links the real
stage0 parser, `boot/darwin` fixed-profile XNU `boot_args` mapper and device
glue into one arm64 `Image`; see `boot/device/README.md` for the flat image
layout, ABL entry contract and required explicit memory-window parameters.

`boot/adt` (Python host tool) generates `kernel.adt` from `board.toml` plus
the local private D22AP template; `boot/pack` (Python host tool) packs and
validates Android boot v0/v2 images consuming `board.toml [boot]` defaults
(stock observed v0; boot/integrate.py packs v2 with ABL acceptance pending
T-M1-16). Neither runs on device.

## Contract and ownership boundaries

- `boot/common/include/raphael_boot_contract.h`: shared freestanding C11
  ABI contract used by every boot stage:
  - ABI/contract version (`RAPHAEL_BOOT_CONTRACT_VERSION`), error/result codes
    (`raphael_boot_result_t`), fixed structural bounds and compile-time layout
    assertions;
  - one-shot boot request (`raphael_boot_request_t`);
  - boot profile entry (`raphael_boot_profile_t`);
  - memory-map handoff regions (`raphael_boot_memory_region_t`,
    `raphael_boot_memory_map_t`);
  - bootargs/config passing (`raphael_boot_bootargs_t`,
    `raphael_boot_config_t`);
  - ADT location/size (`raphael_boot_adt_region_t`);
  - final handoff block (`raphael_boot_handoff_t`, version + exact
    `struct_size` + alignment check).
- `boot/stage0/` owns the ABL entry, exact payload bounds/field parsing,
  one-shot request forwarding, initial handoff construction
  (`raphael_stage0_context_t`: contract handoff + request + next entry) and
  the aarch64 freestanding jump to the next-stage entry; it never reads files
  or hardware itself (T-M1-06, see `boot/stage0/README.md`).
- `boot/uefi/` owns memory-map construction/query, device paths/handles,
  block-device abstraction, read-only FAT16/FAT32 loading and the callback
  console/keys/timer runtime (T-M1-07, see `boot/uefi/README.md`); hardware
  backends (UFS, timer, key poll, console) remain deferred to their sourced
  integration tasks and are not fabricated here.
- `boot/menu/` owns menu configuration validation and profile/candidate
  selection only (T-M1-05); it performs no hardware access, no bootargs
  assembly and no silent fallback. It is not compiled/linked into the M1
  device chain.
- `boot/darwin/` owns deterministic bootargs assembly, memory handoff, ADT
  transfer, the XNU arm64 `boot_args` mapping and the XNU entry jump
  (T-M1-08/T-M1-18). With the linked real-device chain (`boot/device`,
  T-M1-23), only the generated `darwin_config.h` is compiled into the arm64
  `Image` and consumed by `raphael_device_stage1_prepare` through
  `raphael_darwin_prepare_fixed`/`raphael_darwin_xnu_prepare_fixed`; the
  embedded one-shot `PROFILE` request is resolved directly with no menu
  configuration/fallback. The legacy menu-based request API remains for the
  host/E2E tests.
- `boot/adt/` and `boot/pack/` own host-side ADT generation and Android boot
  v0/v2 packaging/validation (T-M0-09/T-M0-10/T-M1-20).
- `boot/recovery/` owns the T-M2-01 recovery diagnostic payload contract
  (ADR-0009: XNU/Darwin arm64 Mach-O payload bundle, init/network/SSH/key
  conventions, blockers) and shares frozen constants with
  `boot/common/include/raphael_recovery_payload.h`; the minimal payload build
  implementation belongs to `image/recovery/` (T-M2-02).
- `boot/integrate.py` owns T-M1-09 host-side boot-chain integration/packaging
  and T-M1-23 real-device boot v0 image integration (`--target device`) plus
  `boot-manifest.json` validation; it consumes prebuilt artifacts plus the
  repository profile/subsystem/module truth and never writes into tracked
  repository paths.
- `boot/device/` owns the real-device linked boot-chain executable, device
  image layout/ABI, arm64 Image/device header/gzip codecs, strict kernel
  Mach-O parser/VM-offset flattener (`macho.py`, T-M1-27) and stage1 planner
  (`boot/device/README.md`); it embeds the stage0 payload, flattened XNU
  kernel, ADT and post-kernel `boot_args` storage, validates page alignment
  of the handoff memory map, resolves the embedded one-shot PROFILE request
  through the fixed-profile `boot/darwin` API (no UEFI runtime/FAT/menu),
  validates the XNU bootstrap KVA mapping invariants and jumps to XNU
  `x0 = boot_args` only after full validation. T-M1-31/T-M1-32/T-M1-33 add the
  early stage updates on the sourced ABL continuous-splash framebuffer
  (`BOOT_ENTRY`/`BOOT_HEADER_OK`/`BOOT_PAYLOAD_OK`/`BOOT_STAGE1_READY` at
  stage1 entry/`BOOT_STAGE1_PREPARED` before XNU jump) in the empirically
  confirmed **BGRX8888** scanout order (logical RGB encoded as
  `0xff000000 | RGB`, e.g. red `0xffff0000`; retry-6 evidence + pinned
  `splash.h` `MDP_BGR_888`), persistent failure-reason colors for stage1
  sub-steps, a 2 KiB-aligned EL1 exception vector table (with conditional
  EL2 VBAR) whose 16 slots preserve the exact slot index and read the
  matching EL1/EL2 ESR/ELR/FAR/SPSR banks, and a machine-readable 12x20
  black/white fault page (magic/vector/stage/EL/ESR/ELR offset/FAR/SPSR/CRC)
  decoded by `tools/decode-stage-fault.py`; shared writer/codec in
  `drivers/common/early-stage`, facts in `boards/raphael/board.toml
  [display].early_fb_*`, no new boot-arg. T-M1-33 also adds
  `-mstrict-align` + freestanding `device_mem.c` (`memcpy`/`memset`/
  `memmove`) to fix the MMU-off Device-nGnRnE unaligned `LDUR/STUR`
  Alignment fault in `raphael_stage0_prepare` that caused the retry-5b
  black/reset and retry-6 exception after `BOOT_ENTRY`. T-M1-35 adds the
  bare-metal `RAPHAEL` XNU machine config (`nos_arm_asm` + `nos_arm_pmap`,
  no KDK/VMAPPLE/PAC HVC; the `darwin-xnu-build` KDK force-load filter
  excludes `RAPHAEL`), so the open-source `osfmk/arm64/start.s` is compiled
  as the ARM64 `__start` entry. The earliest XNU kernel entry marker
  `XNU_START_ENTRY` rose lives at `osfmk/arm64/start.s` `LEXT(_start)`
  before `b EXT(start_first_cpu)`: physical MMU/cache-off BGRX
  `0xffff0080` fill with only `x9/x10/w11` (no stack/loads, `x0` boot_args,
  other registers, SP/EL/DAIF preserved). The shared module also provides
  the `arm_init` entry marker (`XNU_BOOT_ARGS` blue via the start.s TTBR0
  V=P Write-Back mapping + cache clean; core/0001 patch). The T-M1-34
  `raphael_start.s`/`_raphael_start` linker entry override is removed. No
  intermediate map/MMU-on colors exist; see `boot/device/README.md` and
  the retry-9 timebase-frequency=0 known limitation recorded there.
- `boards/profiles/*.toml` is profile truth; `boot/menu/config.py` generates
  the menu C initializer from those profiles plus `boot/menu/menu.toml`
  (selection policy only). Board hardware constants are never copied into
  `boot/`.

## Failure semantics

Every stage returns explicit `raphael_boot_result_t` failures for malformed
payloads/configs; there is no silent fallback to another profile/image and no
timing/retry heuristic in the boot contracts. One-shot requests are consumed
for a single boot attempt and are never persisted. stage0 leaves caller
storage untouched on failure and never invokes the next-stage jump; the asm
entry halts in a `wfe` loop instead. T-M1-32/T-M1-33 exception vectors route
all 16 slots with their exact slot index to a minimal handler that captures
EL1/EL2 ESR/ELR/FAR/SPSR and the current boot-chain stage, draws the
persistent machine-readable fault page (decoded by
`tools/decode-stage-fault.py`) and loops in `wfe` (normal success path
unchanged).

## Host tests (T-M1-05)

- Standalone C11 selector/contract test:
  `./boot/menu/run_tests.sh [output-dir]` (default gitignored
  `artifacts/boot-menu/`), equivalent to:
  `cc -std=c11 -Wall -Wextra -Werror -O2 -Iboot/common/include -Iboot/menu/include boot/menu/src/boot_menu.c boot/menu/tests/test_boot_menu.c -o /tmp/boot_menu_host && /tmp/boot_menu_host`.
- Python regression suite (also run by `./tools/check`):
  `python3 -m unittest tests/test_boot_menu.py -v` — covers C selector pass,
  freestanding header/implementation compile, mutation checks that fail on
  wrong priority/fallback order/silent fallback, and the host config
  generator (`boot/menu/config.py`) against `boards/profiles/`.

## Host tests and cross-compile (T-M1-06)

- C11 stage0 tests: `./boot/stage0/run_tests.sh [output-dir]` (default
  gitignored `artifacts/boot-stage0/`).
- Cross-compile: `./boot/stage0/build.sh [output-dir]` builds freestanding
  `aarch64-none-elf` objects, linked ELF and raw binary into gitignored
  `artifacts/boot-stage0/` (flags, payload format and next-stage ABI are
  documented in `boot/stage0/README.md`; outputs are never committed).
- Python regression suite (also run by `./tools/check`):
  `python3 -m unittest tests/test_boot_stage0.py -v` — stage0 payload
  bounds/overlap/request priority/handoff version/failure-no-jump tests,
  freestanding no-libc checks, mutation tests, reproducible cross-compile
  checks and stage0->menu one-shot request priority.

## Host tests and cross-compile (T-M1-07)

- C11 UEFI-environment tests: `./boot/uefi/run_tests.sh [output-dir]`
  (default gitignored `artifacts/boot-uefi/`), with synthetic in-memory
  FAT16/FAT32 fixtures.
- Cross-compile: `./boot/uefi/build.sh [output-dir]` builds freestanding
  `aarch64-none-elf` objects plus partial-linked `raphael_uefi.o` into
  gitignored `artifacts/boot-uefi/` and verifies there are no undefined
  symbols (flags and deferred hardware backends are documented in
  `boot/uefi/README.md`; outputs are never committed).
- Python regression suite (also run by `./tools/check`):
  `python3 -m unittest tests/test_boot_uefi.py -v` — memory-map
  merge/alignment/overflow/overlap/query, device path, handle, block error
  propagation, console/input/timer/runtime, FAT16/FAT32 bad-image/truncated/
  chain/capacity tests, freestanding include checks, mutation tests and
  reproducible cross-compile checks.

## Host tests and cross-compile (T-M1-08)

- C11 DarwinLoader handoff tests: `./boot/darwin/run_tests.sh [output-dir]`
  (default gitignored `artifacts/boot-darwin/`) linking `boot/menu` selection
  fixtures.
- Deterministic config generation: `python3 boot/darwin/config.py generate
  --root . --output artifacts/boot-darwin/darwin_config.h` reads
  `boards/profiles/*.toml` + subsystem manifests `[[boot_args]]`, rejects
  unregistered/diagnostic-in-daily/duplicate/invalid entries and emits a C
  initializer for `raphael_boot_config_t` (output gitignored, never committed).
- Cross-compile: `./boot/darwin/build.sh [output-dir]` builds freestanding
  `aarch64-none-elf` objects (`darwin.o`, `darwin_xnu.o`,
  `darwin_arch_glue.o`, `jump.o`) plus partial-linked `raphael_darwin.o` into
  gitignored `artifacts/boot-darwin/` and verifies there are no undefined
  symbols.
- Python regression suite (also run by `./tools/check`):
  `python3 -m unittest tests/test_boot_darwin.py -v` — bootargs
  order/quoting/escaping/capacity/duplicate/illegal-char/token-count defects,
  profile/one-shot selection via `boot/menu`, memory-map overlap/reserved
  validation, ADT pointer/size/alignment/containment, XNU entry validation,
  failure untouched outputs/no-jump, generator determinism/rejection, mutation
  tests and reproducible cross-compile checks; full contract is in
  `boot/darwin/README.md`.

## XNU `boot_args` mapping and entry ABI (T-M1-18)

- Pinned XNU source verification (`pins/xnu.toml` `[xnu].commit`
  `d4514f0bc1d3f944c22d92e68b646ac3fb40d452`, `[boot_args]` citations; no XNU
  source copied): arm64 entry receives `boot_args *` in `x0`
  (`osfmk/arm64/start.s:229-232,460-472,481-486,795-797`); arm64
  `struct boot_args` layout is `pexpert/pexpert/arm64/boot.h:25,31-38,46,52-55,57-71`
  (`sizeof=1152`, `align=8`, `BOOT_LINE_LENGTH=1024`), with generated offsets
  in `osfmk/arm64/genassym.c:349-353`; field semantics from
  `osfmk/arm64/arm_vm_init.c:1513-1538,1599-1601,1863-1864,1879,1881,1899,1976`,
  `pexpert/arm/pe_init.c:412-424`, `pexpert/arm/pe_bootargs.c:7-12` and
  `bsd/kern/bsd_init.c:1222-1226`.
- `boot/darwin/include/xnu_boot_args.h` + `src/darwin_xnu.c` implement the
  freestanding C11 mapping/preparation (`raphael_darwin_xnu_prepare/enter`,
  `raphael_xnu_boot_args_t`, `raphael_xnu_boot_params_t`,
  `raphael_darwin_xnu_prepared_t`): deterministic Revision/Version=2,
  virtBase/physBase/memSize/topOfKernelData/memSizeActual/bootFlags pass-through
  from validated caller window params, ADT physical range mapped to KVA
  `deviceTreeP` + `deviceTreeLength`, canonical bootargs copied inline into
  `CommandLine[1024]` (max 1023 chars) with zero padding, unmapped Video/
  machineType zeroed; validates window/extents/entry/ADT/length/capacity and
  leaves outputs/buffer untouched and never jumps on failure. Device memory
  window facts and Video/display evidence remain pending T-M1-16.
- `boot/darwin/arch/aarch64/jump.S` now uses the XNU entry ABI
  (`x0 = boot_args` before branching to entry) through
  `raphael_darwin_arch_jump_xnu`; `raphael_darwin_boot` device glue uses
  `raphael_darwin_xnu_enter`. The T-M1-08 shared handoff staging C ABI
  (`raphael_darwin_prepare/enter`) is retained for host E2E compatibility.
- Tests: `./boot/darwin/run_tests.sh` (C layout/offsets/endianness/fields/
  CommandLine/capacity/bad-input/no-jump/failure-untouched and layout asserts),
  aarch64-none-elf cross-compile with no undefined symbols, and
  `tests/test_boot_darwin.py` (source pin/citation, jump.S ABI machine-code
  negative fixture, T-M1-18 mutation checks, reproducible cross-compile).
  `boot/integrate.py`/`tools/build boot` remain deterministic and unchanged in
  private-input policy; full contract is in `boot/darwin/README.md`.

## Boot integration and Android boot v2 packaging (T-M1-09)

`tools/build boot` (implemented by `boot/integrate.py`) combines prebuilt
boot-chain artifacts, a kernel artifact, the validated generated ADT and
profile/subsystem bootargs into a deterministic Android boot v2 image plus
`boot-manifest.json`:

```sh
./tools/build boot --profile daily \
  --kernel artifacts/kernel/kernel.macho \
  --adt artifacts/adt/kernel.adt \
  --stage0 artifacts/boot-stage0/raphael_stage0.bin \
  --uefi artifacts/boot-uefi/raphael_uefi.o \
  --darwin artifacts/boot-darwin/raphael_darwin.o \
  --output artifacts/boot/daily
```

- Defaults read all inputs from `<root>/artifacts/...` and write to
  `<root>/artifacts/boot/<profile>/`; `--root`, input paths, `--output` and
  `--git-commit` are available for reproducible fixture/smoke builds.
- Image mapping: `kernel` section = kernel artifact; `dtb` section = generated
  ADT (validated against `boards/raphael/board.toml`; before embedding,
  `boot/integrate.py` stamps NUL-terminated string properties
  `/chosen/raphael-boot-version` = project `VERSION` and
  `/chosen/raphael-kernel-sha256` = SHA-256 of the kernel artifact through
  `boot/adt/adtlib.set_chosen_properties`, so the manifest/image hash covers
  the stamped ADT and XNU core/0006 can expose them read-only as
  `kern.raphael_boot_version`/`kern.raphael_kernel_sha256` for the T-M2-14
  health marker; no boot-arg is added); `ramdisk` section =
  deterministic USTAR tar payload containing `boot/stage0/raphael_stage0.bin`,
  generated `boot/stage0/raphael_stage0_payload.bin` (T-M1-17 stage0 payload
  with a `PROFILE` one-shot request for the selected profile),
  `boot/uefi/raphael_uefi.o`, `boot/darwin/raphael_darwin.o`, generated
  `boot/config/menu_config.h` and `boot/config/darwin_config.h` (sorted,
  `mtime=0`, `uid=gid=0`, mode 0644); `cmdline` = canonical bootargs for the
  selected profile; `extra_cmdline` is empty.
- `boot/menu/config.py` and `boot/darwin/config.py` are run against the
  repository profile/subsystem truth; unknown profiles, unregistered boot-args,
  diagnostic args in `daily`, duplicate args, malformed manifests and module
  configuration errors fail before any output is created.
- Page size comes from `board.toml [storage].sector_size`; the packed image is
  rejected if it exceeds `[storage].boot_size_bytes`.  The host target leaves
  boot v2 load addresses 0 (unassigned) until ABL/RAM layout evidence lands in
  a later device task; `boot/pack` still emits no AVB footer and no device
  bootability is claimed here.
- Output is atomic and deterministic: `<output>/boot-<device>-<profile>-<version>.img`
  and `<output>/boot-manifest.json` (commit, profile, board sha256, kernel and
  ADT size/sha256, component sizes/sha256/payload paths, canonical bootargs
  array, enabled modules + per-module/aggregate sha256, image size/sha256/id
  and section hashes, build environment, no wall-clock timestamp).
- Inputs/outputs inside the repository are only accepted under gitignored
  `inputs/`, `artifacts/` (or other `git check-ignore` matches); private ADT or
  binary artifacts placed in tracked paths are rejected.  Manifest validation
  re-parses the packed image and payload tar to cross-check all hashes.

Host tests (`tests/test_boot_integrate.py`, 8 tests, part of `./tools/check`)
use synthetic kernel/ADT/component fixtures (no private inputs) and cover
double-build byte determinism, manifest/image/payload hash validation, profile
bootargs consolidation and quoting, unknown/diagnostic boot-arg rejection,
missing input/bad ADT/oversize/unknown profile/config mismatch failures,
tracked-path private-input rejection, and production-config synthetic build.

## Boot-chain host end-to-end integration (T-M1-17)

- `boot/stage0/payload.py` deterministically generates/validates the stage0
  payload (72-byte header + 24-byte region entries, little-endian) from the
  shared contract: magic `0x31305352`, format/header/total_size/flags,
  one-shot `NONE`/`PROFILE` request, region table bounds/overlap/attributes,
  `next_entry` containment in USABLE/RESERVED/BOOTLOADER with 4 bytes
  remaining, ADT base/size alignment and containment in an ADT region, maximum
  32 regions, endpoint boundaries; malformed/out-of-bounds input fails with
  `PayloadError` and no output written. CLI: `generate`/`validate`.
- `boot/e2e/` (C11 host harness + `run_tests.sh`) links the real
  `boot/stage0`, `boot/menu` and `boot/darwin` C sources and runs
  stage0 parse/context → menu selection → darwin bootargs/map/ADT/entry
  handoff → mock XNU entry callback. It covers profile priority/fallback,
  unknown-profile explicit failure, max 32 regions, boundary acceptance,
  malformed payload/menu/darwin negatives, and asserts that every failure
  path performs no downstream jump and leaves outputs/buffers untouched.
  `tests/test_boot_e2e.py` additionally feeds payloads generated by
  `payload.py` into the real C chain, checks malformed byte mutations against
  the stage0 error codes, runs the repository-generated menu/darwin configs
  through the chain, and verifies source mutations (request forwarding,
  failure jump, priority/selection checks, overlap/ADT/magic checks) are
  caught.
- `boot/integrate.py`/`tools/build boot` include the generated payload as
  ramdisk component `boot/stage0/raphael_stage0_payload.bin`
  (`components.stage0_payload` with size/sha256/payload_path); manifest
  validation re-parses the payload and requires its `PROFILE` request and
  `adt_size` to match the manifest profile/ADT. Double builds stay
  byte-identical and existing manifest schema/validation remain compatible.
  The integration payload uses a documented host-integration placeholder
  layout (synthetic fixture addresses, not a device memory map); real
  ABL/RAM addresses and XNU `boot_args`/hardware glue remain pending T-M1-16
  and later kernel-integration tasks.

```sh
./boot/e2e/run_tests.sh
python3 boot/stage0/payload.py generate \
  --layout-preset integration --adt-size 0x20000 \
  --request profile --profile daily --output artifacts/boot-stage0/payload.bin
python3 -m unittest tests/test_boot_e2e.py -v
```

## Real-device boot layout and ABL entry (T-M1-23)

`boot/device/` turns the host placeholder layout into a deterministic
real-device Android boot v0 image with a gzip-compressed arm64 Linux `Image`
in the kernel section (text_offset `0x80000`, flags `0xa`, magic `ARMd`,
matching the stock boot/recovery arm64 headers recorded in
`evidence:2026-12-29-tm1-23-boot-layout` and the pinned arm64 boot protocol
`Documentation/arch/arm64/booting.rst:75-86,135-140,160-176`). `T-M1-27`
changes the flat image to embed the linked `boot/device` chain, generated
stage0 payload, strictly parsed VM-offset-flattened XNU kernel, ADT slice and
post-kernel stage1/boot_args storage at page-aligned offsets, plus a 136-byte
version-2 `raphael_device_image_header_t` at offset `0x40`. `T-M1-28` appends
an explicitly supplied validated flattened FDT (`d00dfeed`) immediately after
the canonical gzip stream in the device kernel section (stock boot v0
convention; no padding between gzip and FDT, page padding after the whole
section) and records its logical source id/hash/size/offset plus the full
kernel section hash in `boot-manifest.json`. `boot/integrate.py`/
`tools/build boot --target device` requires explicit `--fdt`, `--image-base`,
`--xnu-virt-base`, `--xnu-top-of-kernel-data` and `--xnu-entry-offset`
(validated against `boards/raphael/board.toml [boot]/[memory]`, the explicit
FDT file, linked chain metadata and the Mach-O `__TEXT` vmaddr/entry/`start.s`
bootstrap KVA relation; no invented defaults, missing FDT fails) and writes
`boot-<device>-<profile>-device-<version>.img` + `boot-manifest.json` with
`target: "device"` and full layout/payload/ADT/flattened-kernel/handoff/
XNU-mapping/memory-map/appended-FDT cross-checks (raw kernel artifact hash
preserved separately from flattened hash). The entry contract (arm64 Image
header `code0` branch, `x0 = ABL FDT` ignored by the chain, DAIF masked, MMU
off, non-secure EL2/EL1) and runtime flow are documented in
`boot/device/README.md`.

```sh
./boot/device/run_tests.sh
./boot/device/build.sh artifacts/boot-device --image-base 0x80080000
./tools/build boot --target device --profile daily \
  --kernel artifacts/kernel/kernel.macho \
  --adt artifacts/adt/kernel.adt \
  --boot-chain artifacts/boot-device/raphael_device_chain.bin \
  --boot-chain-meta artifacts/boot-device/raphael_device_chain.json \
  --stock-boot <stock boot.img (read-only private input)> \
  --dtbo <stock dtbo.img (read-only private input)> \
  --image-base 0x80080000 \
  --xnu-virt-base 0xfffffe0007000000 \
  --xnu-top-of-kernel-data <page-aligned-top> \
  --xnu-entry-offset <4-byte-aligned-entry-offset>
# alternative explicit pre-built RAPHAEL FDT: --fdt <path>
python3 -m unittest tests/test_boot_device.py -v
```

`T-M1-29` adds the RAPHAEL-specific FDT path: `boot/device/fdt.py`
pure-Python FDT v17 tree parse/serialize, Qualcomm DTBO table parsing,
stock boot v0/v2 appended base FDT extraction and libfdt v6.12 overlay
application (phandle delta/local fixups/`__fixups__`/prevent overwrite/
fragment merge/symbol update plus Qualcomm overlay root metadata merge),
validated against `board.toml [boot]` FDT identity (`RAPHAEL`, board-id
`0x28 0x0`, msm-id `0x153 0x20000`). Device target accepts either
`--stock-boot` + `--dtbo` (generates in memory, manifest source
`stock-boot+dtbo-overlay` with provenance/provenance_sha256) or explicit
`--fdt` (source `explicit-file`); both reject non-RAPHAEL old generic FDTs
and tracked paths. Rebuilt single-variable image:
`5,738,496 B` sha256 `5d35857e…`, FDT `717,892 B` sha256 `12e9f21d…` at
offset `5,008,781`, manifest `1dd5d571…`; flat/gzip/ADT/chain identical to
retry-2, double build identical, `boot/pack validate` OK, manifest errors=[].
Evidence `调试记录/2026-12-30-tm1-29-fdt/`; device retry remains T-M1-16.

`boot/stage0/arch/aarch64/jump.S` is split from `entry.S` so the linked
device chain reuses `raphael_stage0_arch_jump` without the stage0 payload
entry wrapper (`boot/stage0/build.sh` and `./boot/stage0/run_tests.sh` remain
green and byte-deterministic). Host-only tests (`tests/test_boot_device.py`)
cover layout/header/codec units, deterministic linked chain builds with no
undefined symbols, slot-indexed vector table/entry machine-code checks,
strict-alignment linked-ELF scanner (T-M1-33 unaligned `LDUR/STUR`
regression/mutation), C stage1 planner host tests and source mutations,
device-target synthetic fixture end-to-end double builds, manifest tampering
and non-canonical gzip rejection; `tests/test_early_stage.py` and
`tests/test_stage_fault_decode.py` cover BGRX colors, fault record
encoding/decoding and camera-image decode errors; real ABL load base/entry
state and AVB behavior remain T-M1-16 device-evidence items (no
fastboot/flash executed).

## Boot-layout fix: Mach-O flatten and post-kernel boot_args/ADT (T-M1-27)

T-M1-16 source-level blockers (`调试记录/2026-12-30-m1-ram-smoke`)
are addressed in `boot/device/` and `boot/integrate.py`:

- `boot/device/macho.py` strictly parses the kernel Mach-O 64-bit LE
  AArch64 `LC_SEGMENT_64` layout and `LC_UNIXTHREAD`/`LC_MAIN` entry, rejects
  malformed/overlapping/out-of-bounds/unsupported inputs, and deterministically
  flattens mapped segments to VM offsets with BSS/gap zero-fill (`__DATA`
  zero-fill and `__BOOTDATA`/`__LINKINFO`/`__LINKEDIT` fileoff deltas are
  relocated; file-only `vmsize=0` `__CTF` is validated but not mapped). Raw
  `kernel.macho` bytes are never copied into the kernel slice; the manifest
  records both raw artifact and flattened hashes.
- Flat image order is now chain -> stage0 payload -> flattened kernel -> ADT
  -> post-kernel stage1/boot_args storage (`DEVICE_HANDOFF_REGION_SIZE =
  8192`, `raphael_device_stage1_state_t` reordered so `boot_args` is at offset
  0 of that storage). `device_stage1_storage` no longer lives in `.bss`
  before the kernel; `raphael_device_handoff_storage` resolves
  `image_load_base + xnu_handoff_offset`, and `device_plan.c` enforces the
  XNU `start.s:560-619,795-797` relation (`xnu_virt_base + (kernel_base -
  phys_base) == __TEXT vmaddr`), ADT >= `kernel_end`, handoff >= `kernel_end`,
  handoff/ADT <= `top_of_kernel_data`, and KERNEL/ADT/RESERVED memory-map
  coverage.
- Device header is version 2 / 136 B with `kernel_base/kernel_region_size/
  kernel_text_vmaddr/xnu_handoff_offset/xnu_handoff_size`;
  `boot-manifest.json` adds `kernel.flattened.{size,sha256,entry_offset,
  entry_va,text_vmaddr,entry_source,segments}`, `layout.kernel` raw/flattened
  hashes and text vmaddr, `layout.handoff`, and `layout.xnu` derived mapping
  fields (`bootstrap_kva_start`, `end_kern_phys/kva`, `device_tree_phys/kva/
  length`, `boot_args_phys/kva/region_end`) all re-validated by
  `validate_boot_manifest`. Explicit window parameters remain required and
  are cross-checked against the Mach-O and layout (no invented defaults).

## ABL boot handoff appended FDT (T-M1-28)

- `boot/pack/bootimg.py` strictly validates gzip kernel sections followed by
  complete FDTs (`d00dfeed`, version 17/last_comp 16, header/block bounds,
  reservation terminator, structure tokens/END, NUL-terminated strings) and
  rejects no-FDT, bad magic, truncated/trailing/out-of-bounds/duplicate FDT
  and gzip-swallowed FDT; `boot/pack validate`/`inspect` expose the same
  checks. Distinct multi-FDT sequences (stock boot v0 has four) remain valid;
  raw non-gzip kernels (host target) are unchanged.
- `boot/integrate.py --target device` requires explicit `--fdt <path>`
  (private/workspace input; never a tracked repository path or committed
  bytes), appends exactly one validated FDT immediately after the canonical
  gzip stream, records `device_image.fdt.{source,offset,size,sha256,magic}`,
  `device_image.kernel_section.{size,sha256}` and keeps
  `compressed_{size,sha256}` as the gzip-only stream; `image.sections.kernel`
  covers gzip + FDT. `validate_boot_manifest` re-splits gzip/FDT, checks FDT
  bounds/hash and canonical gzip over the gzip stream only.
- Single variable for T-M1-16 retry: only the appended FDT is added relative
  to the T-M1-27 retry image (flat image/gzip/ADT/chain/layout/memory map
  identical; `ramdisk_addr=0`, 92-byte ramdisk marker, `kernel_addr=0x8000`,
  `tags_addr=0x100`, empty daily cmdline unchanged). If still no ABL handoff,
  the next candidate is `ramdisk_addr=0x800000`/legal ramdisk section, then
  the ABL-chosen load base; no device/flash action occurs in this task.
- Local smoke (real kernel artifact `run-52623255807` + stock-backup appended
  FDT #0 extracted to gitignored artifacts, sha256
  `53b0a70f…`/500,282 B; private bytes/path not committed): deterministic
  double build image `5,517,312 B` sha256 `68b34ab6…`, manifest
  `c931fc32…`, `boot/pack validate` OK, manifest errors=[]; evidence
  `调试记录/2026-12-30-tm1-28-abl-handoff/`.

## RAPHAEL-specific FDT generation (T-M1-29)

- `boot/device/fdt.py` adds pure-Python FDT v17 parse/serialize, Qualcomm
  DTBO table parsing (AOSP `libufdt` `dt_table_header`, 32-byte header/entry,
  version 0), stock boot v0/v2 appended base FDT extraction and overlay
  application following pinned Linux v6.12 `scripts/dtc/libfdt/fdt_overlay.c`
  (phandle delta, `__local_fixups__`, `__fixups__` via base `/__symbols__`,
  `prevent_phandle_overwrite`, fragment merge, symbol update) plus Qualcomm
  overlay root metadata merge (`model`/`compatible`/`qcom,board-id` override
  base root, base `qcom,msm-id` preserved; evidenced by the read-only
  verified-image FDT root format clue). No external binary is invoked at
  build time; host dtc 1.7.0 `fdtoverlay` is recorded in
  `pins/tooling.toml [dtc_crosscheck]` only for local cross-check.
- `board.toml [boot]` now records the sourced FDT identity (`fdt_model =
  "RAPHAEL"`, `fdt_compatible`, `fdt_board_id = 0x28 0x0`, `fdt_msm_id =
  0x153 0x20000`) and is validated by `tools/check`; `--fdt` and the new
  `--stock-boot` + `--dtbo` pair are mutually exclusive explicit inputs,
  must match that identity and stay out of tracked paths.
  `device_image.fdt` records `identity`/`header`/`summary`, and for
  `stock-boot+dtbo-overlay` a path-free `provenance` object plus
  `provenance_sha256`; `validate_boot_manifest` re-parses the embedded FDT
  identity/header/summary, enforces the board identity and validates
  provenance cross-fields/digest, rejecting old generic-base FDTs and old
  T-M1-28 manifests/images.
- Local smoke (real kernel artifact `run-52623255807`, read-only stock
  boot/dtbo): generated FDT `717,892 B` sha256
  `12e9f21d870bc83b5ba228001657ec818752e1f3b2eb05620d8885b7e52959af`
  (identity RAPHAEL / board-id `0x28 0x0` / msm-id `0x153 0x20000`, 4,042
  nodes / 21,516 properties / 1,826 unique phandles / 1,882 resolved
  symbols), appended at offset `5,008,781` after the identical gzip stream;
  image `5,738,496 B` sha256
  `5d35857e7e3da922d27dce11353bb4e8e0441e6d322b27850add4bbd0725c3e2`,
  manifest sha256
  `1dd5d5711ab973d79ef58d9ccf37903c0c4670e78098ea1091e9adfe61277767`,
  double build byte-identical, `boot/pack validate` OK, manifest errors=[];
  evidence `调试记录/2026-12-30-tm1-29-fdt/`. No device/fastboot/flash
  action; T-M1-16 retry remains pending main-controller decision.
