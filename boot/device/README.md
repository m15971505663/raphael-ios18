# boot/device

Real-device boot image layout, ABL entry contract and linked boot-chain
executable for raphael (`T-M1-23`, `docs/ARCHITECTURE.md` 3.2/4.2, ADR-0003).
It turns the host-only placeholder layout of `boot/integrate.py` into a
sourced, deterministic Android boot v0 image whose kernel section holds a
gzip-compressed arm64 Linux `Image` with an embedded flat boot chain, stage0
payload, ADT slice and XNU kernel slice. No upstream boot-loader code, private
Apple/kernel inputs or device flash operations are used.

## Files

- `layout.py`: shared Python ABI/planner/codec mirror:
  - `parse_board_boot_facts` consumes `boards/raphael/board.toml [boot]` and
    `[memory].xnu_owned_size`;
  - `validate_image_base` enforces page alignment, DRAM base and the arm64
    `image_base - text_offset` 2 MiB alignment rule;
  - deterministic arm64 `Image` header (64 B), device image header (96 B,
    offset `0x40`), strict row-by-row validation and fixed gzip wrapper
    (mtime 0, no host metadata);
  - `plan_layout` computes page-aligned chain/payload/ADT/kernel slices,
    the XNU window boundaries and the non-overlapping memory map.
- `build.py` / `build.sh`: repeatable `aarch64-none-elf` linked boot-chain
  build. Compiles `boot/device`, `boot/stage0` (payload parser + shared
  `jump.S`), `boot/menu`, `boot/darwin` (XNU `boot_args` mapper + jump),
  `boot/uefi` minimal runtime/memory/device-path/handle code and the
  generated `menu_config.h`/`darwin_config.h`, links them at an explicit
  `--image-base`, prepends the arm64 `Image` header and emits
  `raphael_device_chain.{bin,elf,json}` (deterministic; outputs are never
  committed). `--config-root` allows a synthetic configuration fixture while
  compiling the repository sources.
- `include/raphael_device_image.h`: freestanding C11 POD ABI
  (`raphael_device_image_header_t` offsets/size compile-time assertions,
  `raphael_device_stage1_*` contract and error semantics).
- `src/device_main.c`: ABL entry glue (`raphael_device_entry` calls
  `raphael_device_main(dtb_phys, runtime_base)`), embedded device header
  lookup, stage0 payload preparation and stage0 jump to
  `raphael_device_stage1`.
- `src/device_plan.c`: pure freestanding stage1 planner
  (`raphael_device_validate_header`, `raphael_device_stage1_prepare/enter`):
  validates header/handoff/request, hands the stage0 memory map to
  `uefi_runtime_init`, runs `boot_menu_select`, maps window/ADT/kernel entry
  through `raphael_darwin_xnu_prepare` and jumps to XNU with
  `x0 = boot_args` only on success.
- `arch/aarch64/{entry.S,header.S,linker.ld}`: ABL entry (masks DAIF, sets
  static stack, clears `.bss` from `__bss_start..__bss_end`, computes runtime
  image base PC-relatively), zero header slot `.device_header` at image offset
  `0x40`, and linker script (`__image_load_base` supplied by build.py, 32 KiB
  structural stack, `__image_span_end` reserves `.bss`/stack in the image
  span).
- `tests/test_device.c` + `run_tests.sh`: standalone C11 host tests and
  mutation-checked entry (`device_host: all checks passed`).
- `../stage0/arch/aarch64/jump.S`: shared `raphael_stage0_arch_jump`
  (`entry=x0, handoff=x1, request=x2`), split from `boot/stage0/entry.S` so
  the linked device image reuses the exact next-stage ABI without the
  stage0 ABL-payload entry wrapper (T-M1-23).

## Sources and layout contract

Facts consumed from `boards/raphael/board.toml` (validated by `tools/check`):

| Fact | Value | Source |
| --- | --- | --- |
| `[boot].page_size` | `0x1000` | `evidence:2026-12-29-boot-layout` (stock boot v0 header) |
| `[boot].header_version` | `0` | `evidence:2026-12-29-boot-layout` (ABL-accepted stock v0) |
| `[boot].kernel_addr/ramdisk_addr/second_addr/tags_addr/dtb_addr` | `0x8000`/`0`/`0`/`0x100`/`0` | `evidence:2026-12-29-boot-layout` |
| `[boot].dram_base` | `0x80000000` | pinned mainline `sm8150.dtsi:616-619` |
| `[boot].arm64_text_offset` | `0x80000` | `evidence:2026-12-29-tm1-23-boot-layout` (stock boot/recovery arm64 header) |
| `[boot].arm64_image_flags` | `0xa` (LE, 4 KiB page, 48-bit placement) | `evidence:2026-12-29-tm1-23-boot-layout` (stock boot/recovery arm64 header) |
| `[boot].arm64_image_base_align` | `0x200000` | pinned mainline `Documentation/arch/arm64/booting.rst:135-140` |
| `[memory].xnu_owned_size` | provisional `0xbe000000` | `spec:docs/ARCHITECTURE.md#A.1` (device re-measure pending) |

The pinned arm64 boot protocol (`Documentation/arch/arm64/booting.rst:75-86,
135-140,160-176`) defines the 64-byte Image header (`code0` branch, `code1`,
`text_offset`, `image_size`, `flags`, `magic = 0x644d5241`, reserved zero) and
the entry state: `x0 = bootloader DTB physical address`, `x1 = x2 = x3 = 0`,
MMU off, DAIF masked, non-secure EL2/EL1. `boot/device` does not consume the
ABL FDT: the Apple ADT and stage0 payload are embedded in the image and
located from the runtime image base, so left-over ABL argument registers are
ignored. `boot/device/arch/aarch64/entry.S` enters through the arm64 Image
header at image offset 0 and fails closed in a `wfe` loop.

The Android boot v0 `kernel` section contains a deterministic gzip stream
whose payload is the flat image:

```text
offset 0x00  64 B   arm64 Image header (code0 -> entry_offset, text_offset 0x80000,
                    image_size = flat size, flags 0xa, magic ARMd)
offset 0x40  96 B   raphael_device_image_header_t (patched by boot/integrate.py)
            ...     linked boot chain (entry/text/rodata/data) up to static_file_size
                    [.bss + 32 KiB .stack live in the reserved span, NOLOAD]
align_page          stage0 payload (72 B header + 24 B * region_count)
align_page          ADT slice (validated ADT with /chosen boot metadata stamped by boot/integrate.py)
align_page          XNU kernel slice (raw kernel artifact bytes)
```

`raphael_device_image_header_t` (little-endian, 8-byte aligned, 96 B):

| Offset | Size | Field |
| --- | --- | --- |
| 0 | 4 | `magic` = `0x56454452` ("RDEV") |
| 4 | 2 | `version` = 1 |
| 6 | 2 | `header_size` = 96 |
| 8 | 8 | `image_load_base` |
| 16 | 8 | `image_size` (flat uncompressed image bytes) |
| 24 | 8 | `payload_offset` |
| 32 | 8 | `payload_size` |
| 40 | 8 | `kernel_entry` (`kernel_base + xnu_entry_offset`) |
| 48 | 8 | `xnu_virt_base` |
| 56 | 8 | `xnu_phys_base` (= board `dram_base`) |
| 64 | 8 | `xnu_mem_size` |
| 72 | 8 | `xnu_mem_size_actual` (0 or >= `mem_size`) |
| 80 | 8 | `xnu_top_of_kernel_data` |
| 88 | 8 | `xnu_boot_flags` |

The embedded stage0 payload carries the real layout memory map, derived
deterministically from the planner:

- `USABLE [phys_base, image_base)` only if `image_base > phys_base`;
- `BOOTLOADER [image_base, adt_base)` (linked chain + payload);
- `ADT [adt_base, kernel_base)` (page-aligned region containing ADT);
- `KERNEL [kernel_base, kernel_end)` (page-aligned region containing kernel);
- `USABLE [kernel_end, phys_end)` when `phys_end > kernel_end`.

`next_entry = image_base + stage1_offset`; request is one-shot `PROFILE` for
the selected profile; `adt_base`/`adt_size` identify the ADT slice. All
regions are page-aligned and non-overlapping.

The Android boot v0 `cmdline` is the selected profile's canonical bootargs and
`extra_cmdline` is empty. The ramdisk section is a fixed marker
(`raphael-ios18 device boot image; boot chain payload is embedded in the
kernel Image section\n`) because all boot-chain data is in the flat kernel
Image. `boot/integrate.py` writes no AVB footer and does no signing; stock
boot is observed without AVB footer and with a separate `vbmeta` hash
descriptor (`T-M1-19`), while AVB/vbmeta enforcement on custom images remains
unverified.

## Runtime flow

```text
ABL (arm64 Image boot, x0=FDT, MMU off, DAIF masked)
  └─▶ raphael_device_entry (entry.S)
        - mask DAIF, static stack, clear .bss
        - runtime_base = PC-relative __image_start
        └─▶ raphael_device_main(dtb_phys, runtime_base)
              - validate device header at runtime_base + 0x40
                (magic/version/size, payload bounds/alignment, XNU window,
                 image_load_base == runtime_base)
              - raphael_stage0_prepare(runtime_base + payload_offset, size)
                (exact payload bounds/regions/ADT/next_entry/request)
              - next_entry must equal &raphael_device_stage1
              └─▶ raphael_stage0_arch_jump (stage0 jump.S)
                    x0 = handoff, x1 = request
                    └─▶ raphael_device_stage1
                          - uefi_runtime_init(handoff memory map)
                          - boot_menu_select(menu_config, request)
                          - raphael_darwin_xnu_prepare:
                              memory map + ADT + kernel_entry validation,
                              canonical bootargs, XNU arm64 boot_args subset
                          - raphael_darwin_arch_jump_xnu (x0 = boot_args)
                                └─▶ XNU kernel_entry
```

Any failure returns an explicit `raphael_boot_result_t`, leaves output storage
untouched and never jumps; the assembly entry halts in `wfe`. No timing,
retry or diagnostic boot-arg paths exist. The minimal UEFI runtime backend
required for this chain is only the memory-map handoff
(`uefi_runtime_init`); no block/FAT/display/key/timer hardware backend is
needed because menu/DarwinLoader configuration is generated at build time and
the payload/ADT/kernel are embedded.

## Build and integration

```sh
./boot/device/run_tests.sh
./boot/device/build.sh artifacts/boot-device --image-base 0x80080000
# deterministic linked chain:
#   artifacts/boot-device/raphael_device_chain.{bin,elf,json}

./tools/build boot --target device --profile daily \
  --kernel artifacts/kernel/kernel.macho \
  --adt artifacts/adt/kernel.adt \
  --boot-chain artifacts/boot-device/raphael_device_chain.bin \
  --boot-chain-meta artifacts/boot-device/raphael_device_chain.json \
  --image-base 0x80080000 \
  --xnu-virt-base 0xfffffe0007000000 \
  --xnu-top-of-kernel-data <page-aligned-top> \
  --xnu-entry-offset <4-byte-aligned-entry-offset> \
  --output artifacts/boot-device/daily
# optional: --xnu-mem-size (default board [memory].xnu_owned_size)
#           --xnu-mem-size-actual --xnu-boot-flags
```

Required explicit parameters (`--image-base`, `--xnu-virt-base`,
`--xnu-top-of-kernel-data`, `--xnu-entry-offset`) are validated against the
sourced board facts and the linked chain metadata; they have no invented
defaults because device RAM window/entry values are not yet measured
(T-M1-16). The output is
`boot-<device>-<profile>-device-<version>.img` + `boot-manifest.json`
(`target: "device"`) written atomically to a gitignored/outside path. The
manifest records board/kernel/ADT/component hashes, flat image and canonical
gzip hashes, arm64 header facts, full layout/memory map, XNU window values,
boot v0 image fields and module hashes; `validate_boot_manifest` re-parses the
image, decompresses the kernel, re-encodes the canonical gzip, parses both
headers and the embedded stage0 payload, checks ADT/kernel slices and
reconstructs the original boot-chain hash.

## Tests

```sh
./boot/device/run_tests.sh
python3 -m unittest tests.test_boot_device -v
./tools/check
```

`tests/test_boot_device.py` (part of `./tools/check`) covers board fact
parsing/alignment rejection, arm64/device header and gzip codec roundtrips,
layout planner success/failure matrix, deterministic linked chain builds with
AArch64 ELF/no undefined symbols/symbol offsets, C host stage1 planner pass
and failure matrix, four device_plan.c source mutations (runtime-base mismatch
accepted, bad handoff version accepted, failed prepare still jumps, image past
`top_of_kernel_data` accepted), device-target synthetic fixture end-to-end
double-build determinism, manifest/image/payload/region/layout tamper
rejection, non-canonical gzip rejection, metadata tamper rejection and
repository-config + synthetic-input device build.

## Not implemented / pending device evidence (T-M1-16)

- Actual ABL-chosen load address, entry register/state and whether ABL
  accepts this v0 image with a custom gzip arm64 `Image` payload are not
  verified on device; no `fastboot boot`/flash/erase was executed here.
- `xnu_virt_base`, `xnu_phys_base` (board `dram_base`), `xnu_top_of_kernel_data`
  and `xnu_entry_offset` remain explicit build inputs; `mem_size` defaults to
  the provisional `[memory].xnu_owned_size` baseline and needs device
  re-measurement. `xnu_mem_size_actual`/`xnu_boot_flags` are optional caller
  values (0 by default).
- AVB footer/vbmeta generation/signing is out of scope; unlocked-BL AVB
  enforcement for custom boot images is unverified; stock boot v0 test image
  has no AVB footer.
- No hardware UEFI block/FAT/display/key/timer/console backends are needed for
  this minimal direct-entry chain and none were fabricated; XNU kernel
  execution/glue is T-M1-24+.
- No display/touch/menu UI; menu selection uses generated profile config only.
