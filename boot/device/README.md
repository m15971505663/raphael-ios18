# boot/device

Real-device boot image layout, ABL entry contract and linked boot-chain
executable for raphael (`T-M1-23`, layout/Mach-O fix `T-M1-27`, appended FDT
handoff fix `T-M1-28`, `docs/ARCHITECTURE.md` 3.2/4.2, ADR-0003). It turns
the host-only placeholder layout of `boot/integrate.py` into a sourced,
deterministic Android boot v0 image whose kernel section holds a
gzip-compressed arm64 Linux `Image` (embedded flat boot chain, stage0 payload,
VM-offset-flattened XNU kernel, ADT and post-kernel `boot_args`/stage1
storage) followed by an explicitly supplied validated flattened FDT
(`T-M1-28`). No upstream boot-loader code, private Apple/kernel inputs or
device flash operations are used.

## Files

- `macho.py`: strict Mach-O 64-bit little-endian AArch64 kernel parser and
  deterministic VM-offset flattener (`T-M1-27`):
  - requires `MH_MAGIC_64`, `CPU_TYPE_ARM64` (ARM64/ARM64E), `MH_EXECUTE`,
    rejects `MH_DYLIB_IN_CACHE` and non-zero reserved header fields;
  - parses every `LC_SEGMENT_64` (`__TEXT`, `__DATA_CONST`, `__TEXT_EXEC`,
    `__KLD`, `__LASTDATA_CONST`, `__KLDDATA`, `__DATA`, `__BOOTDATA`,
    `__LINKINFO`, `__LINKEDIT`, plus unmapped zero-vmsize metadata such as
    `__CTF`/`__PRELINK_*`): validates cmdsize/section count, name uniqueness,
    page-aligned vmaddr/vmsize/fileoff, `filesize <= vmsize`, no 64-bit
    overflow, file bounds, no overlapping file ranges, no overlapping mapped
    VM ranges, and that `__TEXT` exists at fileoff 0 with non-zero
    vmsize/filesize;
  - accepts only non-loading metadata load commands (`LC_SYMTAB`,
    `LC_DYSYMTAB`, `LC_UUID`, `LC_BUILD_VERSION`, `LC_SOURCE_VERSION`,
    `LC_SEGMENT_SPLIT_INFO`, `LC_FUNCTION_STARTS`, `LC_DATA_IN_CODE`,
    `LC_CODE_SIGNATURE`, `LC_DYLD_INFO_ONLY`, `LC_DYLD_EXPORTS_TRIE`,
    `LC_DYLD_CHAINED_FIXUPS`); unknown/dylib/link commands are rejected;
  - parses exactly one entry command: `LC_UNIXTHREAD` flavor 6 / count 68
    (ARM_THREAD_STATE64 `pc`) or `LC_MAIN` (`entryoff` inside `__TEXT`); the
    entry must be 4-byte aligned, file-backed and inside a mapped executable
    segment;
  - produces the flattened image spanning `[__TEXT.vmaddr, max(vmaddr+vmsize))`
    with each mapped segment placed at `vmaddr - __TEXT.vmaddr`, zero-filling
    BSS tails and gaps (`__DATA`/`__LINKEDIT` zero-fill in the current CI
    artifact); file-only `__CTF` (`vmsize=0`, `filesize>0`) is validated but
    not mapped (XNU `arm_vm_init.c:2029-2058` does not read `__CTF`);
  - records mapped/unmapped segment descriptors for `boot-manifest.json` and
    exposes the raw artifact hash separately from the flattened image hash.
- `layout.py`: shared Python ABI/planner/codec mirror:
  - `parse_board_boot_facts` consumes `boards/raphael/board.toml [boot]` and
    `[memory].xnu_owned_size`;
  - `validate_image_base` enforces page alignment, DRAM base and the arm64
    `image_base - text_offset` 2 MiB alignment rule;
  - deterministic arm64 `Image` header (64 B), device image header (version 2,
    136 B, offset `0x40`), strict row-by-row validation and fixed gzip wrapper
    (mtime 0, no host metadata);
  - `plan_layout` computes the page-aligned chain/payload/flattened
    kernel/ADT/handoff slices, XNU window boundaries, bootstrap mapping KVA
    values and the non-overlapping memory map.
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
  (`raphael_device_image_header_t` version 2 / 136 B with kernel base/size/
  text vmaddr and post-kernel handoff offset/size; compile-time layout
  assertions; reordered `raphael_device_stage1_state_t` with `xnu_prepared`
  and `boot_args` at offset 0; `RAPHAEL_DEVICE_HANDOFF_REGION_SIZE = 8192`).
- `src/device_main.c`: ABL entry glue (`raphael_device_entry` calls
  `raphael_device_main(dtb_phys, runtime_base)`), embedded device header
  lookup, stage0 payload preparation and stage0 jump to
  `raphael_device_stage1`; stage1 obtains the post-kernel storage pointer via
  `raphael_device_handoff_storage` (no `.bss` `device_stage1_storage`).
- `src/device_plan.c`: pure freestanding stage1 planner
  (`raphael_device_validate_header`, `raphael_device_handoff_storage`,
  `raphael_device_stage1_prepare/enter`): validates header/handoff/request,
  hands the stage0 memory map to `uefi_runtime_init`, runs `boot_menu_select`,
  maps window/ADT/kernel entry through `raphael_darwin_xnu_prepare`, checks
  the post-kernel layout/mapping/memory-map invariants and jumps to XNU with
  `x0 = boot_args` only on success.
- `arch/aarch64/{entry.S,header.S,linker.ld}`: ABL entry (masks DAIF, sets
  static stack, clears `.bss` from `__bss_start..__bss_end`, computes runtime
  image base PC-relatively), zero header slot `.device_header` (136 B) at
  image offset `0x40`, and linker script (`__image_load_base` supplied by
  build.py, 32 KiB structural stack, `__image_span_end` reserves
  `.bss`/stack in the image span).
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

XNU arm64 mapping facts from pinned `xnu-11215.81.4`
(`pins/xnu.toml [xnu].commit = d4514f0b…`, `[boot_args]`
`bootstrap_mapping_source`/`bootstrap_dereference_source`):

- `osfmk/arm64/start.s:560-583`: reads the kernel Mach-O header physical
  address (`adrp _mh_execute_header`), computes `x18 = header_pa - physBase`
  and adjusts `virtBase += x18` (`x22`) / `physBase += x18` (`x23`);
  therefore `xnu_virt_base + (kernel_base - phys_base)` must equal the
  flattened kernel `__TEXT` vmaddr.
- `osfmk/arm64/start.s:585-619`: bootstrap KVA mapping maps physical memory
  from the kernel header (`x23`/`kernel_base`) upward for `memSize - x18`
  bytes; `start.s:795-797` converts `boot_args` PA to KVA with
  `pa - physBase + virtBase`.
- `osfmk/arm/arm_init.c:375,389,580` copies/dereferences `boot_args` and calls
  `PE_init_platform` before `arm_vm_init`; `pexpert/arm/pe_init.c:419-424,
  438-444` reads `deviceTreeP`/`deviceTreeLength` and initializes SecureDT.
- `osfmk/arm64/arm_vm_init.c:2029-2058` reads kernel segment VAs from the
  in-memory Mach-O header (`getsegdatafromheader`), so every mapped segment
  must be at its VM offset (flattened), not its file offset; `:1599` maps
  `[end_kern, topOfKernelData)` as boot data (device tree, bootArgs) and
  `:1976` sets `first_avail_phys = topOfKernelData`.
- `osfmk/mach/arm/vm_param.h:60`: `PAGE_SHIFT_CONST = 12` (4 KiB XNU page).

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
whose payload is the flat image (`T-M1-27` order), immediately followed by the
explicitly supplied flattened FDT (`T-M1-28`; stock boot v0 convention):

```text
kernel section (page-padded by boot/pack after the whole section)
offset 0x00        deterministic gzip stream (canonical, mtime=0) of flat image
after gzip stream  complete FDT blob (d00dfeed, totalsize == --fdt file size;
                   no padding between gzip stream and FDT; exactly one FDT in
                   device target output)
```

Flat image (`gzip` payload):

```text
offset 0x00  64 B   arm64 Image header (code0 -> entry_offset, text_offset 0x80000,
                    image_size = flat size, flags 0xa, magic ARMd)
offset 0x40  136 B  raphael_device_image_header_t v2 (patched by boot/integrate.py)
            ...     linked boot chain (entry/text/rodata/data) up to static_file_size
                    [.bss + 32 KiB .stack live in the reserved span, NOLOAD]
align_page          stage0 payload (72 B header + 24 B * region_count)
align_page          flattened XNU kernel (VM-offset image, __TEXT at offset 0,
                    BSS/gaps zero-filled; region size page-aligned)
align_page          ADT slice (validated ADT with /chosen boot metadata stamped by boot/integrate.py)
align_page          post-kernel stage1/boot_args storage (8192 B zeroed reservation;
                    C runtime writes raphael_device_stage1_state_t with boot_args at offset 0)
```

`raphael_device_image_header_t` v2 (little-endian, 8-byte aligned, 136 B):

| Offset | Size | Field |
| --- | --- | --- |
| 0 | 4 | `magic` = `0x56454452` ("RDEV") |
| 4 | 2 | `version` = 2 |
| 6 | 2 | `header_size` = 136 |
| 8 | 8 | `image_load_base` |
| 16 | 8 | `image_size` (flat uncompressed image bytes) |
| 24 | 8 | `payload_offset` |
| 32 | 8 | `payload_size` |
| 40 | 8 | `kernel_entry` (`kernel_base + parsed Mach-O entry_offset`) |
| 48 | 8 | `xnu_virt_base` |
| 56 | 8 | `xnu_phys_base` (= board `dram_base`) |
| 64 | 8 | `xnu_mem_size` |
| 72 | 8 | `xnu_mem_size_actual` (0 or >= `mem_size`) |
| 80 | 8 | `xnu_top_of_kernel_data` (>= page-aligned image end) |
| 88 | 8 | `xnu_boot_flags` |
| 96 | 8 | `kernel_base` (physical base of flattened kernel / `__TEXT` vmaddr mapping) |
| 104 | 8 | `kernel_region_size` (page-aligned flattened kernel size = `end_kern - kernel_base`) |
| 112 | 8 | `kernel_text_vmaddr` (parsed Mach-O `__TEXT` vmaddr; must equal `xnu_virt_base + (kernel_base - xnu_phys_base)`) |
| 120 | 8 | `xnu_handoff_offset` (offset from image base to post-kernel storage) |
| 128 | 8 | `xnu_handoff_size` (>= `sizeof(raphael_device_stage1_state_t)`, page aligned) |

Derived XNU mapping values are recorded in `boot-manifest.json`
(`device_image.layout.xnu`): `kernel_text_vmaddr`, `bootstrap_kva_start`
(= `kernel_text_vmaddr`), `bootstrap_phys_start` (= `kernel_base`),
`bootstrap_phys_end` (= `phys_base + mem_size`), `end_kern_phys`/
`end_kern_kva` (`kernel_end` / `kernel_text_vmaddr + kernel_region_size`),
`device_tree_phys`/`device_tree_kva`/`device_tree_length` (ADT base and
`deviceTreeP = virt_base + (adt_base - phys_base)`), `boot_args_phys`
(= handoff base) and `boot_args_kva = virt_base + (boot_args_phys -
phys_base)`. Because ADT is placed at `kernel_end` and handoff storage after
it, `deviceTreeP` KVA equals `end_kern_kva` and `boot_args` KVA is at or after
`end_kern_kva`; both start >= `kernel_base` and end <= `top_of_kernel_data`
(= page-aligned image end), matching `start.s:560-619,795-797` and
`arm_vm_init.c:1599`.

The embedded stage0 payload carries the real layout memory map, derived
deterministically from the planner:

- `USABLE [phys_base, image_base)` only if `image_base > phys_base`;
- `BOOTLOADER [image_base, kernel_base)` (linked chain + payload);
- `KERNEL [kernel_base, kernel_end)` (flattened kernel region);
- `ADT [kernel_end, kernel_end + align_page(adt_size))` (contains ADT);
- `RESERVED [handoff_base, handoff_end)` (post-kernel stage1/boot_args storage);
- `USABLE [handoff_end, phys_end)` when `phys_end > handoff_end`.

`next_entry = image_base + stage1_offset`; request is one-shot `PROFILE` for
the selected profile; `adt_base`/`adt_size` identify the ADT slice. All
regions are page-aligned and non-overlapping; `kernel_entry` lies inside the
KERNEL region.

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
                (magic/version/size, payload bounds/alignment, flattened
                 kernel/ADT/handoff ordering, XNU bootstrap KVA consistency,
                 XNU window, image_load_base == runtime_base)
              - raphael_stage0_prepare(runtime_base + payload_offset, size)
                (exact payload bounds/regions/ADT/next_entry/request)
              - next_entry must equal &raphael_device_stage1
              └─▶ raphael_stage0_arch_jump (stage0 jump.S)
                    x0 = handoff, x1 = request
                    └─▶ raphael_device_stage1
                          - raphael_device_handoff_storage(header) ->
                            runtime_base + xnu_handoff_offset (post-kernel
                            storage; boot_args at offset 0)
                          - uefi_runtime_init(handoff memory map)
                          - boot_menu_select(menu_config, request)
                          - raphael_darwin_xnu_prepare:
                              memory map + ADT + kernel_entry validation,
                              canonical bootargs, XNU arm64 boot_args subset
                          - layout/memory-map mapping cross-check
                            (ADT/boot_args >= kernel_end, KERNEL/ADT/RESERVED
                             regions cover them)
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
  --fdt <explicit flattened FDT path (gitignored/private or outside repo)> \
  --image-base 0x80080000 \
  --xnu-virt-base <kernel __TEXT vmaddr - (kernel_base - dram_base)> \
  --xnu-top-of-kernel-data <page-aligned image end including ADT + handoff> \
  --xnu-entry-offset <Mach-O entry offset> \
  --output artifacts/boot-device/daily
# optional: --xnu-mem-size (default board [memory].xnu_owned_size)
#           --xnu-mem-size-actual --xnu-boot-flags
```

Required explicit parameters (`--fdt`, `--image-base`, `--xnu-virt-base`,
`--xnu-top-of-kernel-data`, `--xnu-entry-offset`) are validated against the
sourced board facts, the linked chain metadata and the parsed kernel Mach-O;
they have no invented defaults because device RAM window/entry values and the
FDT source are not built into the repository (T-M1-16). `--fdt` is mandatory
for `--target device`: it must be a complete flattened device tree
(`d00dfeed`, version 17/last_comp 16, header/block bounds, reservation
terminator, structure tokens/END, NUL-terminated strings; `totalsize ==` file
size) and must live outside tracked repository paths (gitignored `inputs/`/
`artifacts/` or outside the repo); missing/invalid/tracked paths fail before
any output is written and FDT bytes/paths are never embedded in the manifest.
`--xnu-entry-offset` must equal the Mach-O parsed entry offset;
`--xnu-virt-base` must satisfy the `start.s` bootstrap KVA relation
(`virtBase + (kernel_base - phys_base) == __TEXT vmaddr`);
`--xnu-top-of-kernel-data` must be >= the page-aligned end of the flat image
(including ADT and post-kernel handoff storage). The output is
`boot-<device>-<profile>-device-<version>.img` + `boot-manifest.json`
(`target: "device"`) written atomically to a gitignored/outside path. The
manifest records board/kernel raw artifact/ADT/component hashes, kernel
flatten metadata (`flattened.{size,sha256,entry_offset,entry_va,text_vmaddr,
entry_source,segments}`), flat image and canonical gzip hashes
(`device_image.{size,sha256,compressed_size,compressed_sha256}`),
`device_image.kernel_section.{size,sha256}`, appended FDT metadata
(`device_image.fdt.{source,offset,size,sha256,magic}`, where `source` is the
logical `explicit-file` id—never a private path), arm64 header facts, full
layout/memory map (kernel/ADT/handoff/xnu mapping), boot v0 image fields and
module hashes; `validate_boot_manifest` re-parses the image, splits the gzip
stream and appended FDT at the manifest offset, validates the single FDT
bounds/hash, re-encodes the canonical gzip over the gzip stream only, parses
both headers and the embedded stage0 payload, cross-checks flattened
kernel/ADT slices, KVA mapping invariants and reconstructs the original
boot-chain hash.

Single-variable plan (`T-M1-28`): the device daily image keeps the T-M1-27
retry layout and all other boot header fields unchanged (`ramdisk_addr=0`,
92-byte ramdisk marker, `kernel_addr=0x8000`, `tags_addr=0x100`, daily
bootargs empty) and only appends the validated FDT after the gzip stream.
If T-M1-16's next single RAM attempt still shows no ABL handoff, evaluate
`ramdisk_addr=0x800000`/a legal ramdisk section as the next single variable,
then the ABL-chosen arm64 Image load base; this task performs no device
access or `fastboot boot`.

## Tests

```sh
./boot/device/run_tests.sh
python3 -m unittest tests.test_boot_device -v
./tools/check
```

`tests/test_boot_device.py` (part of `./tools/check`) covers board fact
parsing/alignment rejection, arm64/device header v2 and gzip codec roundtrips,
layout planner success/failure matrix (including wrong `virtBase`/`__TEXT`
vmaddr and top below image end), strict Mach-O fixture flattening (VM-offset
relocation, BSS zero-fill, `__CTF` non-mapping, LC_UNIXTHREAD/LC_MAIN entry
and malformed input matrix), XNU `start.s` mapping formula assertions and
pinned source citations, deterministic linked chain builds with AArch64
ELF/no undefined symbols/symbol offsets, C host stage1 planner pass/failure
matrix, source mutations (runtime-base mismatch accepted, bad handoff version
accepted, failed prepare still jumps, kernel entry outside kernel accepted,
`kernel_text_vmaddr` relation removed, handoff overlap accepted, state-size
guard removed, storage pointer offset ignored, ADT below kernel_end accepted,
RESERVED region check removed), device-target synthetic fixture end-to-end
double-build determinism, appended FDT unit/sequence validation (bad magic,
truncated/trailing/duplicate/out-of-bounds blocks/tokens, gzip stream boundary
not swallowing FDT), manifest/image/payload/region/flattened-kernel/xnu/FDT
mapping tamper rejection, old no-FDT image rejection, FDT-before-gzip /
junk-between / duplicate-FDT rejection, non-canonical gzip rejection,
metadata tamper rejection, bad Mach-O/wrong explicit parameters/missing or
malformed or tracked FDT paths and repository-config + synthetic-input device
build.  `tests/test_boot_pack.py` additionally verifies `boot/pack` accepts
gzip+FDT and distinct multi-FDT stock sequences while rejecting no-FDT,
bad/truncated/out-of-bounds/duplicate FDT and gzip-swallowed FDT at the
`validate`/`inspect` CLI level.

## Appended FDT evidence and source policy (T-M1-28)

Read-only format evidence (no bytes copied into the repository):

- stock device backup `boot.img` (Android boot v0, full 128 MiB partition
  image; MANIFEST verified): `kernel_size=20,185,814`, gzip stream ends at
  `18,189,850` (not page aligned), followed immediately by four complete FDTs
  (`500,282 + 500,286 + 497,700 + 497,696 = 1,995,964` bytes, `d00dfeed`,
  v17/last_comp 16); `kernel_size == gzip_end + appended_total`; section page
  padding applies only after the whole kernel section;
- stock device backup `dtbo.img`: 20 valid FDT overlay entries
  (`d00dfeed`, all header/structure/strings blocks valid) confirm the same
  FDT format on the device;
- workspace old verified fastboot-boot format clue: gzip stream `2,850,694`
  bytes followed immediately by one complete FDT of `664,150` bytes (same
  layout rule; `ramdisk_addr=0x800000` is a separate variable not changed
  here);
- T-M1-27 retry image: pure gzip kernel section, `unused_data=0` → now
  rejected by `boot/pack validate`/manifest validation as missing appended
  FDT.

FDT input policy: device target requires an explicit `--fdt <path>` argument;
there is no hardcoded private path or default.  The FDT used for the local
smoke build is extracted at runtime from the stock device backup into a
gitignored artifact path and validated by hash (`sha256
53b0a70ff3b8dcaa8160ed17b21f50b393d01189a9acaaf7ca6a9c7e03f682dd`, 500,282 B);
its bytes and private source path are never committed, printed or written into
repository files.  Tests use only synthetic FDT fixtures.

## Not implemented / pending device evidence (T-M1-16)

- Actual ABL-chosen load address, entry register/state and whether ABL
  accepts this v0 image with appended FDT (single-variable `T-M1-28` retry)
  are not verified on device; no `fastboot boot`/flash/erase was executed
  here.
- `xnu_virt_base`, `xnu_phys_base` (board `dram_base`), `xnu_top_of_kernel_data`
  and `xnu_entry_offset` remain explicit build inputs; `mem_size` defaults to
  the provisional `[memory].xnu_owned_size` baseline and needs device
  re-measurement. `xnu_mem_size_actual`/`xnu_boot_flags` are optional caller
  values (0 by default). For the current real CI kernel artifact
  (`run-52623255807`, raw sha256 `7125251e…`) the flattened kernel is
  14,090,240 B (sha256 `f57f6ea4…`) with `__TEXT` vmaddr
  `0xfffffe0007004000`; derived parameters and build hashes are recorded in
  `调试记录/2026-12-30-tm1-27-boot-layout/`.
- AVB footer/vbmeta generation/signing is out of scope; unlocked-BL AVB
  enforcement for custom boot images is unverified; stock boot v0 test image
  has no AVB footer.
- No hardware UEFI block/FAT/display/key/timer/console backends are needed for
  this minimal direct-entry chain and none were fabricated; XNU kernel
  execution/glue is T-M1-24+ (early log exit before root mount remains a
  separate evaluation item from T-M1-16).
- No display/touch/menu UI; menu selection uses generated profile config only.
