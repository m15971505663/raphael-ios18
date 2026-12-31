# boot/device

Real-device boot image layout, ABL entry contract and linked boot-chain
executable for raphael (`T-M1-23`, layout/Mach-O fix `T-M1-27`, appended FDT
handoff fix `T-M1-28`, RAPHAEL-specific FDT overlay generation `T-M1-29`,
BGRX stage colors + exception fault page + strict-alignment fix `T-M1-33`,
`docs/ARCHITECTURE.md` 3.2/4.2, ADR-0003). It turns the host-only placeholder
layout of `boot/integrate.py` into a sourced, deterministic Android boot v0
image whose kernel section holds a gzip-compressed arm64 Linux `Image`
(embedded flat boot chain, stage0 payload, VM-offset-flattened XNU kernel,
ADT and post-kernel `boot_args`/stage1 storage) followed by one validated
flattened RAPHAEL-identity FDT (`T-M1-28`/`T-M1-29`). No upstream boot-loader
code, private Apple/kernel inputs or device flash operations are used.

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
- `fdt.py`: RAPHAEL-specific FDT generation/validation (`T-M1-29`):
  - strict FDT v17/last_comp 16 tree parse/serialize with duplicate
    property/sibling rejection, deterministic strings/struct layout and
    phandle/symbol integrity validation; optional `inspect`/`generate` CLI;
  - Qualcomm DTBO table parser (`dt_table_header` magic `0xd7b7ab1e`,
    32-byte header/entry, version 0, entry bounds/overlap/duplicate FDT
    rejection, trailing partition bytes ignored after `total_size`);
  - stock Android boot v0/v2 appended base FDT extraction (strict boot image
    SHA-1 id, gzip CRC/ISIZE and FDT sequence validation via
    `boot/pack/bootimg.py`; rejects non-zero trailing bytes);
  - pure-Python overlay application following pinned Linux v6.12
    `scripts/dtc/libfdt/fdt_overlay.c` order: shift overlay phandles by base
    max phandle, update `__local_fixups__` references, resolve `__fixups__`
    through base `/__symbols__`, prevent base phandle overwrite, merge
    fragments (`target` phandle or `target-path`), update `/__symbols__`,
    then merge Qualcomm overlay root identity metadata (`model`,
    `compatible`, `qcom,board-id` override base root; base `qcom,msm-id`
    and other base properties/nodes preserved). No hidden state or external
    binary is invoked at build time.
  - `generate_from_stock()` selects the unique stock base FDT matching the
    expected `qcom,msm-id` and the unique DTBO overlay matching the expected
    model/compatible/board-id (and msm-id when present), applies it, checks
    that every base node path survives, phandles are unique and all symbols
    resolve, and returns deterministic bytes plus a path-free provenance
    object (stock boot/base/DTBO/overlay indices, sizes, SHA-256, identities,
    rule id `libfdt-overlay-apply-v1+root-metadata`).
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
  build for the M1 direct chain. Compiles `boot/device`, `boot/stage0`
  (payload parser + shared `jump.S`), `boot/darwin` (fixed-profile XNU
  `boot_args` mapper + jump) and the generated `darwin_config.h`, links them
  at an explicit `--image-base`, prepends the arm64 `Image` header and emits
  `raphael_device_chain.{bin,elf,json}` (deterministic; outputs are never
  committed). It does not compile/link `boot/menu` (`boot_menu_select`),
  `boot/uefi` (`uefi_runtime_init`) or generate `menu_config.h`; the
  `boot/menu/include` path is retained only for the legacy host/E2E
  declarations in `darwin.h`. `--config-root` allows a synthetic
  configuration fixture while compiling the repository sources.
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
  T-M1-32 writes persistent `BOOT_STAGE1_READY` green at stage1 entry,
  `BOOT_STAGE1_PREPARED` light green only in the prepared callback and
  persistent failure-reason colors on handoff/prepare failures. T-M1-33 adds
  `device_current_stage` (fine-grained fault stage set before each operation)
  and `raphael_device_runtime_base` (published by entry.S); the exception
  reporter encodes vector slot/EL/stage/ESR/ELR offset/FAR/SPSR into the
  machine-readable fault page via `raphael_early_stage_fault()`.
- `src/device_mem.c`: freestanding `memcpy`/`memset`/`memmove` byte-loop
  implementations needed because `-mstrict-align` makes clang emit calls for
  large struct copies; all accesses are naturally aligned (T-M1-33).
- `src/device_plan.c`: pure freestanding stage1 direct-chain planner
  (`raphael_device_validate_header`, `raphael_device_handoff_storage`,
  `raphael_device_stage1_prepare/enter`): validates header/handoff/request,
  checks page alignment of the stage0 memory map, resolves the embedded
  one-shot PROFILE request through `raphael_darwin_xnu_prepare_fixed` with no
  UEFI runtime or boot/menu selection, checks the post-kernel
  layout/mapping/memory-map invariants and jumps to XNU with `x0 = boot_args`
  only on success. T-M1-32 adds
  `raphael_device_stage1_prepare_observed()` /
  `raphael_device_stage1_enter_observed_steps()` which report the failing
  stage1 step (`VALIDATE`/`DARWIN`/`MAPPING`; direct-chain contraction
  removed the former `RUNTIME`/`MENU` steps) through an optional out pointer
  (old entry points remain wrappers).
- `arch/aarch64/{entry.S,header.S,linker.ld}`: ABL entry (masks DAIF,
  selects SP_ELx, sets static stack, clears `.bss` from
  `__bss_start..__bss_end`, publishes runtime image base into
  `raphael_device_runtime_base`, installs the 2 KiB-aligned exception vector
  table in `VBAR_EL1` and—conditionally on `CurrentEL == EL2`—`VBAR_EL2` via
  `MSR_VBAR`/`ISB`, computes runtime image base PC-relatively), exception
  handler (16 slot stubs each encode the exact slot index in x0 and branch to
  the shared handler, which reads ESR/ELR/FAR/SPSR from the EL2 bank when
  `CurrentEL >> 2 == 2` or the EL1 bank otherwise, resets SP to the static
  stack top, calls `raphael_device_exception_report(slot, esr, elr, far,
  spsr, el)` and halts forever in `wfe`), zero header slot `.device_header`
  (136 B) at image offset `0x40`, and linker script (`__image_load_base`
  supplied by build.py, separate 2 KiB-aligned `.vectors` output section,
  32 KiB structural stack, `__image_span_end` reserves `.bss`/stack in the
  image span).
- `build.py` compiles C with `-mstrict-align` (T-M1-33 root-cause fix; see
  below) and links the chain without libc.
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
- `osfmk/arm64/start.s:421-440` `create_l2_block_entries` encodes only the
  32 MiB block-aligned physical base (`ARM_16K_TT_L2_SIZE`, pinned
  `osfmk/arm64/proc_reg.h:1340`) and translates the virtual address by its
  offset inside its own 32 MiB block. The bootstrap KVA mapping is therefore
  only exact when `kernel_base` and `kernel_text_vmaddr` share the same
  offset modulo 32 MiB; `plan_layout` pads the gap between the stage0
  payload and flattened kernel until this congruence holds (and rejects
  unaligned `kernel_text_vmaddr`). `boot/integrate.py` validates the same
  invariant in device manifests.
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
align_page (+pad)   flattened XNU kernel (VM-offset image, __TEXT at offset 0,
                    BSS/gaps zero-filled; region size page-aligned). The offset
                    is chosen >= page-aligned payload end so `(image_base +
                    kernel_offset) % 0x2000000 == kernel_text_vmaddr % 0x2000000`
                    (16 KiB-granule bootstrap L2 block mapping requirement;
                    the gap is zero-filled and labelled MEMORY_BOOTLOADER)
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
ABL (arm64 Image boot, x0=FDT, MMU off, DAIF masked, non-secure EL2 or EL1)
  └─▶ raphael_device_entry (entry.S)
        - mask DAIF, select SP_ELx, static stack, clear .bss
        - T-M1-32/T-M1-33: publish runtime base, install slot-indexed 2 KiB
          exception vectors (VBAR_EL1; VBAR_EL2 too at EL2)
        - runtime_base = PC-relative __image_start
        └─▶ raphael_device_main(dtb_phys, runtime_base)
              - T-M1-31: draw BOOT_ENTRY color on sourced splash fb
              - T-M1-33: device_current_stage tracks each operation
              - validate device header at runtime_base + 0x40
                (magic/version/size, payload bounds/alignment, flattened
                 kernel/ADT/handoff ordering, XNU bootstrap KVA consistency,
                 XNU window, image_load_base == runtime_base)
                - after header validation: BOOT_HEADER_OK color
              - raphael_stage0_prepare(runtime_base + payload_offset, size)
                (exact payload bounds/regions/ADT/next_entry/request)
              - next_entry must equal &raphael_device_stage1
                - after prepare + next_entry match: BOOT_PAYLOAD_OK color
              └─▶ raphael_stage0_arch_jump (stage0 jump.S)
                    x0 = handoff, x1 = request
                    └─▶ raphael_device_stage1
                          - raphael_device_handoff_storage(header) ->
                            runtime_base + xnu_handoff_offset (post-kernel
                            storage; boot_args at offset 0)
                          - page-align check of handoff memory map
                            (direct chain has no UEFI runtime)
                          - raphael_darwin_xnu_prepare_fixed:
                              embedded one-shot PROFILE request -> exact
                              boot_config profile (NONE/unknown fails
                              closed, no boot/menu selection/fallback),
                              memory map + ADT + kernel_entry validation,
                              canonical bootargs, XNU arm64 boot_args subset
                          - layout/memory-map mapping cross-check
                            (ADT/boot_args >= kernel_end, KERNEL/ADT/RESERVED
                             regions cover them)
                          - BOOT_STAGE1_READY green written immediately at
                            stage1 entry (persistent through handoff storage
                            and prepare)
                          - prepare failures report the failing step via
                            raphael_device_stage1_prepare_observed() and draw
                            reason base color + red failure band
                          - BOOT_STAGE1_PREPARED light green in the prepared
                            callback, immediately before the XNU jump
                          - raphael_darwin_arch_jump_xnu (x0 = boot_args)
                                └─▶ XNU kernel_entry
```

Any failure returns an explicit `raphael_boot_result_t`, leaves output storage
untouched and never jumps; normal validation failures draw the red failure
stripe over the last stage color, stage1 failures draw a distinct
failure-reason base color + stripe, and exceptions paint the T-M1-33
machine-readable fault page (white background + 12x20 black/white cell grid
encoding vector/stage/EL/ESR/ELR offset/FAR/SPSR/CRC) before halting forever
in `wfe`; the assembly entry also halts in `wfe` if `raphael_device_main`
returns. No timing, retry or diagnostic boot-arg paths exist. The M1 direct
chain needs no UEFI runtime, block/FAT/display/key/timer backend and no
boot/menu selector: its one-shot PROFILE request is embedded in the stage0
payload at build time, `boot/device` resolves it through the fixed-profile
`boot/darwin` API, and the payload/ADT/kernel are embedded in the image.
`boot/uefi` and `boot/menu` remain independent modules with host tests but
are not linked into this device image.


## Early stage display (T-M1-31)

`boot/device` writes distinguishable stage colors to the ABL continuous-splash
framebuffer through the shared `drivers/common/early-stage` writer, without
initializing DSI/MDP/panel/backlight or adding any boot-arg/diagnostic switch.
Board facts are sourced in `boards/raphael/board.toml`
`[display].early_fb_*` and mirrored in
`drivers/common/early-stage/include/raphael_early_stage_facts.h`:

- reserved memory `cont_splash_region` base `0x9c000000`, size `0x02400000`
  (`linux:raphael-dts:arch/arm64/boot/dts/qcom/sm8150.dtsi:687-690`);
- panel width x height `1080 x 2340`
  (`linux:raphael-dts:.../dsi-panel-visionox-fhd-r66456-f11-cmd.dtsi:72-73`);
- downstream msm fbdev 32 bpp geometry (`line_length = xres * bpp = 4320`,
  `bits_per_pixel = 32`,
  `linux:raphael-dts:drivers/video/fbdev/msm/mdss_fb.c:2661-2678,2710-2718`;
  pitch formula also mainline `dpu_formats.c:191-194`). Note the downstream
  default `MDP_RGBA_8888` (`mdss_fb.c:1299`) is the later fbdev format, not
  the ABL splash scanout: T-M1-16 retry-6 proved the ABL splash consumes
  **BGRX8888** bytes `[B,G,R,X]`, corroborated by pinned
  `drivers/video/fbdev/msm/splash.h:18-19` (`SPLASH_IMAGE_FORMAT
  MDP_BGR_888`) and `mdss_mdp_splash_logo.c:435` (see T-M1-33 section);
- active frame `stride * height = 10,108,800 = 0x9a3f80` bytes (page-rounded
  smem length `0x9a4000`), well inside the reserved region; the writer is
  bounded to `[0x9c000000, 0x9c000000 + 0x9a3f80)` and never touches the tail.

Stage map (single source `drivers/common/early-stage/include/raphael_early_stage.h`;
colors are logical RGB encoded to BGRX8888 words — see the T-M1-33 section):

| Boot chain event | Stage / logical color / BGRX word |
| --- | --- |
| `raphael_device_main` entered (entry.S already set stack/cleared bss) | `BOOT_ENTRY` white `#ffffff` / `0xffffffff` |
| `raphael_device_validate_header` passed | `BOOT_HEADER_OK` yellow `#ffff00` / `0xffffff00` |
| `raphael_stage0_prepare` passed and `next_entry` matched | `BOOT_PAYLOAD_OK` cyan `#00ffff` / `0xff00ffff` |
| `raphael_device_stage1` entered (T-M1-32; persistent through handoff/prepare; storage failure = green + red band) | `BOOT_STAGE1_READY` green `#00ff00` / `0xff00ff00` |
| stage1 prepare passed, immediately before XNU jump (`device_stage1_prepared` callback, T-M1-32) | `BOOT_STAGE1_PREPARED` light green `#80ff80` / `0xff80ff80` |

Any boot-chain validation failure in `raphael_device_main` calls
`raphael_device_stage_fail()`, which draws a red failure stripe over the first
128 rows of the active frame while preserving the last successful stage color
in the rest of the screen. Stage1 failures draw a persistent failure-reason
base color + the same red band (`RAPHAEL_EARLY_FAILURE_STAGE1_HANDOFF`
green/`VALIDATE` mauve/`RUNTIME` olive/`MENU` indigo/`DARWIN`
periwinkle/`MAPPING` peach; logical RGB + BGRX words in
`drivers/common/early-stage/README.md`). A successful next stage write fills
the whole frame and clears the stripe. The writer runs with the MMU off, so
it uses the sourced physical base directly; no cache-maintenance instruction
is issued on this path (Device-memory ordering; XNU side uses `ml_io_map`
`VM_WIMG_IO`).

## Color order correction and root cause of the retry-6 early exception (T-M1-33)

**Pixel order**: T-M1-16 retry-6 proved the ABL continuous-splash scanout is
BGRX/BGR, not RGBA8888: the code wrote FAILURE red RGBA word `0xff0000ff`
(bytes `FF 00 00 FF`) and the panel displayed blue while pre-boot camera red
was normal. `boards/raphael/board.toml [display].early_fb_pixel_format` is
now `bgrx8888` (source `evidence:2026-12-30-m1-ram-smoke`), corroborated by
the pinned raphael-dts splash path (`drivers/video/fbdev/msm/splash.h:18-19`
`SPLASH_IMAGE_FORMAT MDP_BGR_888`, `mdss_mdp_splash_logo.c:435`; added to
`pins/linux-reference.toml`). Logical RGB `0xRRGGBB` is written as
`0xff000000 | RGB` (little-endian bytes `[B,G,R,0xff]`), e.g. red =
`0xffff0000`, yellow = `0xffffff00`, cyan = `0xff00ffff`, blue =
`0xff0000ff`. Retry-5b's observed "cyan" was therefore the `BOOT_HEADER_OK`
yellow word (reached header OK, not payload OK); retry-6's blue/white bands
were the old red FAILURE word + white under BGRX. RGBA views are rejected by
the early-stage writer.

**Root cause**: the boot chain runs with the MMU off, so data accesses are
Device-nGnRnE and every unaligned multi-byte load/store raises an Alignment
fault. `build.py` did not pass `-mstrict-align`, so clang emitted unaligned
`LDUR/STUR` instructions for struct copies. The first such instruction on the
boot path is `raphael_stage0_prepare()+0x40` (`ldur x9,[sp,#0xc]`, verified
in the retry-6 ELF at `0x80081420`, plus `stur` at `+4/0x34/0x44` and 26
more in other functions). Therefore:
- retry-5b (T-M1-31) passed `BOOT_HEADER_OK` and then faulted there with no
  custom VBAR -> black/reset;
- retry-6 (T-M1-32) installed our VBAR, caught the same Alignment fault, and
  painted the exception pattern (the `BOOT_HEADER_OK` paint lasted only
  milliseconds and fell between camera frames).

**Fix**: `build.py` compiles all boot-chain C with `-mstrict-align` and links
the new freestanding `src/device_mem.c` (`memcpy`/`memset`/`memmove` byte
loops) because strict alignment lowers large copies to those calls. The
linked chain now contains zero unaligned unscaled loads/stores (regression
test scans the ELF executable sections and a mutation removing
`-mstrict-align` must recreate them).

## Exception vectors and machine-readable fault page (T-M1-32, T-M1-33)

- After the static stack and `.bss` are initialized (and before any C call),
  `entry.S` publishes the runtime image base to
  `raphael_device_runtime_base`, reads `CurrentEL` and installs
  `raphael_device_exception_vectors` in `VBAR_EL1`; when `CurrentEL == EL2`
  it also installs the same table in `VBAR_EL2` (the pinned arm64 boot
  protocol permits non-secure EL2 or EL1:
  `Documentation/arch/arm64/booting.rst:169-172`, and XNU `start.s` only
  configures EL1 exceptions/MMU). `boot/device` does not change the incoming
  exception level.
- The table has 16 128-byte slots (current EL SP0/SPx, lower EL AArch64/32;
  sync/IRQ/FIQ/SError). Every slot encodes its exact index in `x0`
  (`mov x0, #slot`) and branches to one shared handler. The handler masks
  DAIF, reads `ESR/ELR/FAR/SPSR` from the **EL2** bank when `CurrentEL>>2==2`
  and from the **EL1** bank otherwise, selects SP_ELx, resets SP to the
  already-initialized static stack top `__device_stack_top` (never relies on
  the interrupted/ABL stack), calls
  `raphael_device_exception_report(slot, esr, elr, far, spsr, el)` and halts
  forever in a `wfe` loop. The C report records the current
  `device_current_stage` (fine-grained boot-chain operation), computes
  `elr - raphael_device_runtime_base` (`0xffffffff` if outside), encodes a
  30-byte record, and paints the front-panel fault page; it never returns.
- Fault page layout (also in `drivers/common/early-stage/README.md`): white
  1080x2340 frame, outer white margin, 12x20 grid at `(60,170)` with
  80x100 cells; cell `k = row*12+col` holds bit `k` of the 30-byte
  little-endian record (bit 1 = black, 0 = white). Record: magic `0x544C4652`
  (`RFLT`), version 1, vector slot (0..15), fault stage (0 unknown, 1
  boot-entry, 2 header-validate, 3 header-ok, 4 payload-prepare, 5
  payload-ok, 6 stage1-handoff, 7 stage1-prepare, 8 stage1-prepared), EL
  (1/2), ESR u32, ELR offset u32, FAR u64, SPSR u32, CRC-16/CCITT-FALSE u16
  over bytes 0..27. It replaces the T-M1-32 alternating red/white bands and
  is distinct from stage colors and normal failure bands.
- Decode a camera frame with
  `tools/decode-stage-fault.py IMAGE [--crop X0,Y0,X1,Y1]
  [--bbox X0,Y0,X1,Y1] [--rotate auto|0|90|180|270] [--threshold N]
  [--image-base 0x80080000] [--json]`. Auto-rotation tries 0/90/180/270;
  crop is in input-image coordinates before rotation; bbox is relative to
  the cropped/rotated portrait image; PPM/PGM work without dependencies and
  JPEG/PNG use Pillow. The decoder verifies magic/version/vector/EL/CRC and
  prints vector name, stage name, ESR EC/ISS decode, ELR (relative and
  optionally absolute), FAR and SPSR; bad images exit non-zero with a clear
  error.
- Coverage/limits: exceptions after vector installation during boot-chain C
  code/stage1/jump are caught with exact register context (at EL1 via our
  table; at EL2 `start.s` does not overwrite `VBAR_EL2`, so an EL2 fault
  during XNU start is also caught). Before vector installation only the tiny
  entry prologue (DAIF masked, stack/BSS setup) relies on ABL's vector.
  T-M1-35 switches the kernel CI build to the bare-metal `RAPHAEL` machine
  config (`config/MASTER.arm64.raphael`, `nos_arm_asm` + `nos_arm_pmap`, no
  VMAPPLE/PAC/KDK force-load), so open-source `osfmk/arm64/start.s` is
  compiled as the ARM64 `__start` entry. The T-M1-35 marker at
  `LEXT(_start)` before `b EXT(start_first_cpu)` paints `XNU_START_ENTRY`
  rose physically with MMU/caches off; the boot-chain vectors still cover
  any fault before `start.s` installs `LowExceptionVectorBase` as
  `VBAR_EL1` (including an EL2 fault). Once `start_first_cpu` installs its
  low-vector `b .` spin loop, a fault leaves rose on screen until watchdog;
  the `arm_init` entry marker paints `XNU_BOOT_ARGS` blue once compiled XNU
  code is reached. No intermediate map/MMU-on colors are implemented;
  rose-to-blue is the finest source-controlled coverage. The T-M1-34
  `raphael_start.s`/`_raphael_start` linker entry override is removed. No
  new boot-arg/switch exists.
- ADT CPU facts fix (`2ba34b7`): the D22AP-derived private ADT had six CPU
  nodes with zero `timebase-frequency`/`clock-frequency`. `boot/adt` now
  applies sourced `[cpu]` facts (timebase 19200000 from pinned mainline
  `sm8150.dtsi:4385-4391`, cpu0 max 1785600000 from `:408-409`), extends to
  eight CPU nodes with board MPIDs, sets only cpu0 running, and validates
  zero/wrong timebase or MPIDR. This removes the expected `rtclock_early_init`
  panic before bringup.
- retry-9 result and bootstrap layout fix (`1d515c6`): with the T-M1-35
  bare-metal kernel the device reached rose `XNU_START_ENTRY` at boot+6.83 s
  but never reached the `arm_init` blue marker. Open-source
  `osfmk/arm64/start.s` `create_l2_block_entries` maps 16 KiB-granule 32 MiB
  L2 blocks using only the block-aligned physical base, so `kernel_base` and
  `kernel_text_vmaddr` must share the same 32 MiB block offset. The old
  `kernel_base=0x80090000` and `kernel_text_vmaddr=0xfffffe0007004000`
  differed (0x90000 vs 0x1004000), so after MMU-on the `ret` to `arm_init`
  landed at the wrong physical address. `plan_layout` now adds page-aligned
  zero padding before the flattened kernel until the congruence holds
  (`kernel_base=0x81004000`, padding `0xF84000`,
  `xnu_virt_base=0xfffffe0006000000`, `top=0x81d5c000`) and
  `boot/integrate.py` validates it. retry-10 is ready pending user recovery
  of the rose-halted device to fastboot.

Observation: after `fastboot boot`, a solid screen color, a color + red top
stripe, a failure-reason color + red top stripe, or the black/white 12x20
fault page identifies the last completed checkpoint/failure class or the
exact exception context. Expected progression after light-green
`BOOT_STAGE1_PREPARED` is rose `XNU_START_ENTRY` (open-source `start.s`
entry marker reached; persists through `start_first_cpu` low-vector spin)
then blue `XNU_BOOT_ARGS` (`arm_init` reached; the ADT CPU timebase fix
removes the old `rtclock_early_init` panic) and bringup colors
magenta/orange/purple/teal. Staying light green means the XNU entry marker
was not reached; rose with no blue localizes the stall between `_start`
and `arm_init` inside open-source `start.s` startup (or its
`LowExceptionVectorBase` spin; retry-9 identified and fixed the 32 MiB L2
block-offset mismatch); the 12x20 fault page before rose means an exception
before `start.s` overwrites `VBAR_EL1`. Read the screen with a
high-frame-rate capture and decode any fault page. Seeing no color means
either ABL did not hand off to `raphael_device_entry` or the
continuous-splash display pipeline is not scanning out this region.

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
  --stock-boot <stock boot.img (read-only private input)> \
  --dtbo <stock dtbo.img (read-only private input)> \
  --image-base 0x80080000 \
  --xnu-virt-base <kernel __TEXT vmaddr - (kernel_base - dram_base)> \
  --xnu-top-of-kernel-data <page-aligned image end including ADT + handoff> \
  --xnu-entry-offset <Mach-O entry offset> \
  --output artifacts/boot-device/daily
# alternative explicit pre-built FDT: --fdt <RAPHAEL-identity flattened FDT>
# optional: --xnu-mem-size (default board [memory].xnu_owned_size)
#           --xnu-mem-size-actual --xnu-boot-flags
```

Required explicit parameters (one FDT source: either `--fdt` or the pair
`--stock-boot` + `--dtbo`; plus `--image-base`, `--xnu-virt-base`,
`--xnu-top-of-kernel-data`, `--xnu-entry-offset`) are validated against the
sourced board facts (including `board.toml [boot]` FDT identity:
`fdt_model = "RAPHAEL"`, `fdt_compatible`, `fdt_board_id = 0x28 0x0`,
`fdt_msm_id = 0x153 0x20000`), the linked chain metadata and the parsed kernel
Mach-O; they have no invented defaults because device RAM window/entry values
and the FDT source are not built into the repository (T-M1-16). `--fdt` must
be a complete RAPHAEL-identity flattened device tree (`d00dfeed`, version
17/last_comp 16, header/block bounds, reservation terminator, structure
tokens/END, NUL-terminated strings; `totalsize ==` file size); `--stock-boot`
+ `--dtbo` generate the FDT in memory from the matching stock base FDT and
DTBO overlay (see the `T-M1-29` section below). All FDT source paths must live
outside tracked repository paths (gitignored `inputs/`/`artifacts/` or outside
the repo); missing/invalid/tracked paths fail before any output is written and
FDT bytes/input paths are never embedded in the manifest. `--xnu-entry-offset`
must equal the Mach-O parsed entry offset;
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
(`device_image.fdt.{source,offset,size,sha256,magic,identity,header,summary}`
plus, for `source = "stock-boot+dtbo-overlay"`, a path-free `provenance`
object with `rule`/`stock_boot`/`dtbo`/`overlay` indices/hashes/identities
and `provenance_sha256` digest; `source` is a logical id, never a private
path), arm64 header facts, full layout/memory map (kernel/ADT/handoff/xnu
mapping), boot v0 image fields and module hashes; `validate_boot_manifest`
re-parses the image, splits the gzip stream and appended FDT at the manifest
offset, validates the single FDT bounds/hash and re-parses its tree identity,
header and node/property/root-children summary against both the manifest and
`board.toml [boot]` FDT identity (rejecting legacy generic base FDTs and old
manifests without the T-M1-29 schema), re-encodes the canonical gzip over the
gzip stream only, parses both headers and the embedded stage0 payload,
cross-checks flattened kernel/ADT slices, KVA mapping invariants and
reconstructs the original boot-chain hash.

Single-variable plan (`T-M1-28`/`T-M1-29`): the device daily image keeps the
T-M1-27 retry layout and all non-FDT boot inputs/layout unchanged
(`ramdisk_addr=0`, 92-byte ramdisk marker, `kernel_addr=0x8000`,
`tags_addr=0x100`, daily bootargs empty, identical flat image/gzip/ADT/chain).
`T-M1-28` appended the stock generic base FDT #0; `T-M1-29` changes only the
FDT content to the RAPHAEL-specific base #0 + DTBO #15 merged FDT. Because
the FDT is larger, the boot header's `kernel_size`/`id` and the page-aligned
ramdisk section offset/imagesize change as unavoidable consequences; all
other header fields and boot bytes are unchanged. If T-M1-16's next single
RAM attempt still shows no ABL handoff, evaluate `ramdisk_addr=0x800000`/a
legal ramdisk section as the next single variable, then the ABL-chosen arm64
Image load base; this task performs no device access or `fastboot boot`.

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
ELF/no undefined symbols/symbol offsets, T-M1-32/T-M1-33 exception vector
symbol/2 KiB alignment/16 slot `mov x0,#slot` index decode to one shared
handler and entry runtime-base publish + VBAR_EL1+conditional VBAR_EL2
machine-code order, T-M1-33 strict-alignment linked-ELF scanner (zero
unaligned unscaled LDUR/STUR; mutation removing `-mstrict-align` must
recreate them), C host stage1 planner pass/failure matrix,
failure-step reporting API/old wrapper semantics, source mutations
(runtime-base mismatch accepted, bad handoff version accepted, failed prepare
still jumps, failure step always VALIDATE/wrong step/dropped, kernel entry
outside kernel accepted, `kernel_text_vmaddr` relation removed, handoff
overlap accepted, state-size guard removed, storage pointer offset ignored,
ADT below kernel_end accepted, RESERVED region check removed), device-target
synthetic fixture end-to-end
double-build determinism, appended FDT unit/sequence validation (bad magic,
truncated/trailing/duplicate/out-of-bounds blocks/tokens, gzip stream boundary
not swallowing FDT), manifest/image/payload/region/flattened-kernel/xnu/FDT
mapping tamper rejection, old no-FDT image rejection, FDT-before-gzip /
junk-between / duplicate-FDT rejection, non-canonical gzip rejection,
metadata tamper rejection, bad Mach-O/wrong explicit parameters/missing or
malformed or tracked FDT paths and repository-config + synthetic-input device
build. T-M1-29 adds FDT overlay/local-fixup/fixup/prevent-overwrite/symbol/
root-metadata semantics, DTBO/stock-boot header/bounds/overlap/duplicate/
gzip-CRC/boot-id mutations, wrong base/board-id/model/compatible, missing/
duplicate overlays, `--stock-boot` + `--dtbo` integration and manifest
provenance/identity/header/summary tampering, old generic FDT/manifest
rejection, CLI generate/inspect and tracked-path policy tests.
`tests/test_early_stage.py` covers BGRX logical-RGB/word maps, board/pins/
facts sync, stage/fault source mutations, entry.S slot-index/EL1-EL2 bank
and handler halt checks; `tests/test_stage_fault_decode.py` covers header/
decoder layout sync, C/Python record encoding, CRC/field validation and
camera-like PPM/PGM/JPEG decode/crop/rotation/bad-image errors.
`tests/test_boot_pack.py` additionally verifies `boot/pack` accepts
gzip+FDT and distinct multi-FDT stock sequences while rejecting no-FDT,
bad/truncated/out-of-bounds/duplicate FDT and gzip-swallowed FDT at the
`validate`/`inspect` CLI level.

## RAPHAEL-specific FDT generation and overlay rules (T-M1-29)

`T-M1-29` resolves the FDT compatibility variable from the T-M1-16 retry-2
ABL `Load Error` by generating a RAPHAEL-identity FDT from the read-only stock
inputs instead of appending the generic base FDT #0:

- Read-only stock evidence (MANIFEST verified, bytes never copied into the
  repository): stock `boot.img` (128 MiB partition, sha256 `f68f1842…`) kernel
  section has a gzip stream followed by 4 base FDTs; base #0 is 500,282 B,
  sha256 `53b0a70f…`, model `Qualcomm Technologies, Inc. SM8150 v2 SoC`,
  `qcom,msm-id = <0x153 0x20000>`, generic `qcom,board-id = <0x0 0x0>`.
  Stock `dtbo.img` (32 MiB partition, sha256 `812c3adf…`) has a 32-byte
  `dt_table_header` (`total_size=5,087,449`, 20 entries × 32 B, version 0);
  entry #15 is 270,064 B, sha256 `f55f7805…`, root model `RAPHAEL`,
  `compatible = "qcom,sm8150-cdp", "qcom,sm8150", "qcom,cdp"`,
  `qcom,board-id = <0x28 0x0>` (no root `qcom,msm-id`; the base contributes
  it). Entries #0..#14/#16..#19 are other boards/SoCs.
- Overlay rule (pinned sources: Devicetree Specification v0.4 in
  `pins/boot.toml [references.devicetree]`; AOSP `libufdt`
  `android-11.0.0_r1` revision `bc3fce02…` and Android DTB/DTBO partition
  format in `[references.android-dtbo]`; Linux v6.12 commit `adc21867…`
  `scripts/dtc/libfdt/fdt_overlay.c` in
  `pins/boot.toml [references.libfdt-overlay]` /
  `pins/linux-reference.toml [mainline]`): parse base/overlay trees, compute
  base max phandle delta, shift overlay `phandle`/`linux,phandle` properties,
  add delta to `__local_fixups__` referenced cells, resolve `__fixups__`
  entries through base `/__symbols__` phandles, apply
  `prevent_phandle_overwrite` (preserve base phandles and rewrite overlay
  local references that conflicted), merge fragments (`target` phandle or
  `target-path`, `__overlay__` props/subnodes) into base,
  update base `/__symbols__` from overlay symbols, then override base root
  properties with the overlay root metadata (`model`, `compatible`,
  `qcom,board-id`; base `qcom,msm-id` and other base root props remain).
  The root-metadata step follows the read-only workspace verified-image FDT
  format clue (664,150 B, sha256 `4b1bc030…`, different base tree): its root
  model/compatible/board-id/msm-id exactly equal the overlay #15 metadata
  merged over base #0; its bytes are never used as a build input.
- Result validation: strict FDT v17/last_comp 16, unique 32-bit phandles
  (1,826 unique, max `0x72d`), all 1,882 `/__symbols__` entries resolve, all
  3,346 base node paths preserved, no overlay plumbing nodes left, identity
  equals `board.toml [boot]` (`RAPHAEL`, compatible list, board-id
  `0x28 0x0`, msm-id `0x153 0x20000`). FDT v17 has no checksum field;
  integrity is enforced by the boot image SHA-1 id, gzip CRC32/ISIZE and
  manifest SHA-256 hashes plus the provenance digest.
- Tool cross-check (documented in `pins/tooling.toml [dtc_crosscheck]`):
  host Ubuntu `device-tree-compiler 1.7.0-2build1` `fdtoverlay` (sha256
  `d588c52c…`) applies the overlay with the same 4,042 node paths/21,516
  properties; its 14 non-root property differences (`phandle`/`pinctrl-*`)
  are the known absence of upstream `prevent_phandle_overwrite` in dtc 1.7.0
  (present in the pinned Linux v6.12 source used by `boot/device/fdt.py`),
  and its root keeps the generic base metadata (no Qualcomm root metadata
  merge). `boot/device/fdt.py` never invokes `fdtoverlay` at build time.
- Generated FDT CLI: `python3 boot/device/fdt.py generate --root . --stock-boot
  <path> --dtbo <path> --output <artifact.dtb> --manifest <artifact.json>`
  (outputs must be gitignored/outside; manifest has identity/header/summary/
  provenance/provenance_sha256 and never paths or FDT bytes) and
  `python3 boot/device/fdt.py inspect --root . --fdt <artifact.dtb>`.
- Device build: `--stock-boot <path> --dtbo <path>` is mutually exclusive
  with `--fdt` (both require a RAPHAEL-identity FDT matching `board.toml`);
  old generic base FDTs, wrong board-id/base/msm-id, missing/duplicate
  overlays, bad DTBO headers/bounds/overlap/duplicate entries and bad
  stock-boot gzip/boot-id checks fail before output written. Manifest source
  is `stock-boot+dtbo-overlay` with `provenance` + `provenance_sha256`;
  `validate_boot_manifest` re-derives identity/header/summary from the
  embedded FDT, enforces `board.toml [boot]` identity and validates the
  provenance digest/cross-fields, rejecting old T-M1-28 manifests/images.
- Local smoke (private inputs read-only, outputs only gitignored
  `artifacts/m1-ram-fdt-raphael/`): generated FDT 717,892 B, sha256
  `12e9f21d…`, offset 5,008,781 (same gzip stream 5,008,781 B `a507faae…`
  as retry-2), kernel section 5,726,673 B sha256 `3293268d…`, image
  5,738,496 B sha256 `5d35857e…`, manifest sha256 `1dd5d571…`; flat
  image/gzip/ADT (`07bc1a39…`)/chain (`d57d0568…`)/layout/memory map/cmdline
  identical to retry-2, double build byte-identical, `boot/pack validate` OK,
  `validate_boot_manifest` errors=[]; evidence
  `调试记录/2026-12-30-tm1-29-fdt/`. No device/fastboot/flash action.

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
  accepts this v0 image with the RAPHAEL-specific appended FDT
  (single-variable `T-M1-29` retry) are not verified on device; no
  `fastboot boot`/flash/erase was executed here. T-M1-28's generic base FDT
  retry-2 returned ABL `Load Error`; the RAPHAEL FDT image is prepared for
  the next T-M1-16 single RAM attempt.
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
- No display/touch/menu UI; the device image embeds one fixed PROFILE request
  per build (no menu/default/fallback selection in the critical path).
- Direct-chain unit/source checks assert the linked chain ELF has no
  `boot_menu_select`/`uefi_runtime_init`/`uefi_memory_map_build` symbols and
  that device build/integrate metadata no longer records `menu_config`.
