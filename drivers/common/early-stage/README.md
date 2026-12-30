# early-stage (T-M1-31, T-M1-32, T-M1-33, T-M1-34)

<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->

Shared early boot stage display table (logical RGB colors encoded for the
sourced BGRX8888 scanout order), failure-reason/patterns, machine-readable
fault page codec/painter, bounded ABL continuous-splash framebuffer writer,
XNU `start.s` earliest stage markers and earliest XNU `arm_init` entry
marker. It is consumed by `boot/device` (boot-chain checkpoints, exception
vectors/fault page, persistent stage1 colors), `drivers/board/raphael/bringup`
(XNU bring-up checkpoints), and by the `core/0001` XNU patch (start.s
entry/mapping/MMU-on stage colors and arm_init entry blue marker), so the
color map, patterns and framebuffer geometry exist in one place.

## Hardware facts and sources

All hardware facts live in `boards/raphael/board.toml`
`[display].early_fb_*` and are mirrored into
`include/raphael_early_stage_facts.h` (test-synced, like other driver facts
headers). Sources are pinned in `pins/linux-reference.toml` at raphael-dts
commit `59220a048d04516e7fe1dfc094507930166a1e60`:

| Fact | Value | Pinned source |
| --- | --- | --- |
| region base | `0x9c000000` | `raphael-dts:arch/arm64/boot/dts/qcom/sm8150.dtsi:687-690` |
| region size | `0x02400000` (36 MiB) | `raphael-dts:arch/arm64/boot/dts/qcom/sm8150.dtsi:687-690` |
| width x height | `1080 x 2340` | `raphael-dts:.../dsi-panel-visionox-fhd-r66456-f11-cmd.dtsi:72-73` |
| bpp / stride | `32` bpp / `4320` bytes (`width * 4`) | `raphael-dts:drivers/video/fbdev/msm/mdss_fb.c:2661-2678,2710-2718` |
| active frame | `0x9a3f80` bytes (`stride * height` = 10,108,800; page-rounded smem length `0x9a4000`) | derived; `<= 0x02400000` |
| pixel byte order | **BGRX8888**: memory bytes `[B,G,R,X]`, little-endian word `0xAARRGGBB` | `evidence:2026-12-30-m1-ram-smoke` (retry-6); pinned `raphael-dts:drivers/video/fbdev/msm/splash.h:18-19` (`SPLASH_IMAGE_FORMAT MDP_BGR_888`) + `mdss_mdp_splash_logo.c:435` |
| failure band | first `128` rows | project-defined UI stripe constant |

### Pixel byte order correction (T-M1-33)

T-M1-31/T-M1-32 assumed `MDP_RGBA_8888` byte order (`[R,G,B,A]`, word
`(A<<24)|(B<<16)|(G<<8)|R`). T-M1-16 retry-6 wrote the FAILURE red RGBA word
`0xff0000ff` (bytes `FF 00 00 FF`) and the panel showed **blue**
(RGB≈(0,15–49,210–255)) while the pre-boot camera red was normal; the
180-row band geometry proved the exception handler ran, so the ABL
continuous-splash scanout consumes memory bytes as **B,G,R,X**. The pinned
downstream splash path uses BGR too (`splash.h:18-19` `MDP_BGR_888` with
B,G,R payload bytes; `mdss_mdp_splash_logo.c:435` uses that format), while
`mdss_fb.c:1299` `MDP_RGBA_8888` is the later fbdev default, not the ABL
splash pipeline. Under the corrected BGRX8888 order:

- logical RGB `0xRRGGBB` is stored as the little-endian word
  `0xff000000 | (rr << 16) | (gg << 8) | bb`, i.e. bytes `[bb,gg,rr,0xff]`;
- red (logical `0xff0000`) is word `0xffff0000` (bytes `00 00 FF FF`), NOT
  the old `0xff0000ff` (which displays blue);
- retry-5b's observed "cyan" screen was the old yellow `BOOT_HEADER_OK`
  word `0xff00ffff` (bytes `FF FF 00 FF` → B=255,G=255,R=0 = cyan), so
  retry-5b actually reached `BOOT_HEADER_OK`, not `BOOT_PAYLOAD_OK`;
- retry-6's observed blue/white bands were the old FAILURE red word
  `0xff0000ff` (blue under BGRX) + white, and the crash now maps to the
  T-M1-33 root cause (see `boot/device/README.md`: MMU-off unaligned
  `LDUR/STUR` in `raphael_stage0_prepare`, fixed with `-mstrict-align`).

Stage/failure colors are stored once as logical RGB in
`src/raphael_early_stage.c`; `raphael_early_fb_encode_color()` applies the
view's format (only `RAPHAEL_EARLY_FB_FORMAT_BGRX8888` is accepted; the old
RGBA format is rejected). The writer only touches
`[base, base + stride * height)` and never the rest of the 36 MiB reserved
region.

## Stage colors (single source: `include/raphael_early_stage.h`)

| Stage | Meaning | Logical RGB | BGRX8888 word |
| --- | --- | --- | --- |
| `BOOT_ENTRY` | `raphael_device_main` entered | white `#ffffff` | `0xffffffff` |
| `BOOT_HEADER_OK` | device header validated | yellow `#ffff00` | `0xffffff00` |
| `BOOT_PAYLOAD_OK` | stage0 payload parsed + next_entry checked | cyan `#00ffff` | `0xff00ffff` |
| `BOOT_STAGE1_READY` | `raphael_device_stage1` entered (persistent through handoff storage/prepare; storage lookup failure uses green + failure band) | green `#00ff00` | `0xff00ff00` |
| `BOOT_STAGE1_PREPARED` | stage1 prepare passed, about to jump XNU | light green `#80ff80` | `0xff80ff80` |
| `XNU_START_ENTRY` | `start_first_cpu` entry (T-M1-34; after DAIF mask, before `mov x20,x0`; MMU/caches off, physical write) | rose `#ff0080` | `0xffff0080` |
| `XNU_START_MAP` | V=P + KVA bootstrap page tables built and `dsb ish` complete (T-M1-34; MMU still off, physical write) | lime `#80ff00` | `0xff80ff00` |
| `XNU_START_MMU_ON` | `SCTLR_EL1_DEFAULT` M/C/I enabled + `isb` (T-M1-34; cold boot only, cached fill + PoC clean) | azure `#0080ff` | `0xff0080ff` |
| `XNU_BOOT_ARGS` | XNU `arm_init` entry reached and/or bringup boot_args accepted (written twice, idempotent) | blue `#0000ff` | `0xff0000ff` |
| `XNU_CLOCK_RPMH` | clock-rpmh init completed | magenta `#ff00ff` | `0xffff00ff` |
| `XNU_PLATFORM` | platform init completed | orange `#ff8000` | `0xffff8000` |
| `XNU_CPU` | PSCI/cpu + CPUSS clocks completed | purple `#8000ff` | `0xff8000ff` |
| `XNU_READY` | bring-up ready | teal `#008080` | `0xff008080` |
| `FAILURE` (top stripe only) | normal failure band | red `#ff0000` | `0xffff0000` |

A stage update fills the whole active frame with its solid color (clearing
any previous failure stripe). `raphael_early_stage_fail()` writes only the
first `RAPHAEL_EARLY_FB_FAILURE_BAND_ROWS` rows in red, preserving the last
successful stage color in the rest of the frame. Normal boot-chain
validation failures therefore show the last successful stage color plus the
red top band (`white+red` = entry/header, `yellow+red` = payload/next_entry,
`green+red` = stage1 handoff storage).

### Stage1 failure-reason colors (`T-M1-32`, BGRX words updated `T-M1-33`)

`raphael_early_stage_fail_reason()` fills the frame with the reason's base
color and then draws the red failure band over the top 128 rows, so the
camera can identify the failing stage1 sub-step from the lower-frame color
while still seeing the uniform failure band:

| Failure reason | Logical RGB | BGRX8888 word | Meaning |
| --- | --- | --- | --- |
| `RAPHAEL_EARLY_FAILURE_STAGE1_HANDOFF` | green `#00ff00` (same as stage1 ready) | `0xff00ff00` | `raphael_device_handoff_storage` failed |
| `RAPHAEL_EARLY_FAILURE_STAGE1_VALIDATE` | mauve `#a06080` | `0xffa06080` | argument/alignment/header/handoff validation |
| `RAPHAEL_EARLY_FAILURE_STAGE1_RUNTIME` | olive `#608000` | `0xff608000` | minimal UEFI runtime memory-map init |
| `RAPHAEL_EARLY_FAILURE_STAGE1_MENU` | indigo `#400080` | `0xff400080` | `boot_menu_select` |
| `RAPHAEL_EARLY_FAILURE_STAGE1_DARWIN` | periwinkle `#80a0ff` | `0xff80a0ff` | `raphael_darwin_xnu_prepare` (boot_args/ADT/entry) |
| `RAPHAEL_EARLY_FAILURE_STAGE1_MAPPING` | peach `#ffc080` | `0xffffc080` | final header/ADT/handoff mapping cross-check |

The five non-handoff colors are distinct from every solid stage color and
from each other; the handoff reason intentionally reuses green (semantics:
reached stage1, then storage lookup failed). `FAILURE` red remains reserved
for the top band. The three T-M1-34 XNU start.s colors (rose/lime/azure) are
also distinct from every boot-chain, failure-reason, band and bring-up color.

## XNU start.s earliest markers (T-M1-34)

Before T-M1-34, the first XNU indicator was the `arm_init()` entry marker
(T-M1-32): a fault or stall inside `osfmk/arm64/start.s` (which replaces
`VBAR_EL1` with its own spinning `LowExceptionVectorBase`) left only
`BOOT_STAGE1_PREPARED` on screen. `core/0001` now adds three pure-assembly
framebuffer fills on `osfmk/arm64/start.s` cold-boot paths, before and after
the MMU switch, plus the existing arm_init blue marker:

| Marker | Pinned start.s point | MMU / cache state | Safe-write argument |
| --- | --- | --- | --- |
| `XNU_START_ENTRY` rose `#ff0080` / `0xffff0080` | `start_first_cpu` after `msr DAIFSet,#(DAIFSC_ALL)` and before `mov x20,x0`/`MSR_VBAR_EL1_X0` (`start.s:460-478`) | MMU/caches off; boot/device never writes `SCTLR_EL1`/`TCR` (boot protocol `booting.rst:75-86,160-176`); boot chain runs Device-nGnRnE | 4-byte-aligned word stores to physical `0x9c000000..0x9c9a3f80` are Device-nGnRnE and directly visible (no cache clean); no stack use (SP not valid before MMU); only x9/x10/w11 scratch; x0 boot_args, DAIF and boot-chain VBAR are untouched; VBAR_EL1 has not yet been replaced so a fault here is caught by boot/device vectors |
| `XNU_START_MAP` lime `#80ff00` / `0xff80ff00` | after both `create_bootstrap_mapping` calls and `dsb ish`, before `b common_start` (`start.s:533-542,560-625`) | MMU/caches still off | proves both V=P and KVA L1/L2 bootstrap tables were written; same physical word-store loop, no stack/memory loads; x20-x25 and lr (`arm_init` KVA) preserved |
| `XNU_START_MMU_ON` azure `#0080ff` / `0xff0080ff` | immediately after `MSR_SCTLR_EL1_X0` + `isb sy` (`start.s:746-749`), guarded by `cbnz x21` cold-boot check | MMU/caches on: `SCTLR_EL1_DEFAULT` sets M/C/I (`proc_reg.h:609,638,644,667-671`); TTBR0 V=P blocks use `ARM_TTE_BOOT_BLOCK` / `CACHE_ATTRINDX_WRITEBACK` / `MAIR_WRITEBACK` (`proc_reg.h:1148,1155,1614-1621`) | cached stores are cleaned to PoC with `CTR_EL0.DminLine` (`line=4<<DminLine`), `dc civac` per active-frame line, `dsb sy`, `isb` (same sequence as `caches_asm.s:423-437` / arm_init marker); no stack or memory loads; guard skips secondary/warm CPUs (`x21 != 0`) so only cold boot paints; x0/x1 preserved for the optional SCTLR readback and x20-x25/lr preserved |
| `XNU_BOOT_ARGS` blue `#0000ff` / `0xff0000ff` | `arm_init()` entry before slide rebase/`PE_init_platform`/`arm_vm_init` (`arm_init.c:377-388`) | MMU/caches on, V=P WB | existing T-M1-32 C marker via early-stage module + cache clean |

The inline immediate words in the start.s patch are an assembly mirror of
this table and `raphael_early_stage_facts.h`; `tests/test_early_stage.py`
parses the exported `core/0001` patch and verifies every instruction, frame
address/word immediate, register/stack/cache-clean invariant, insertion
order, x0/guard preservation and BGRX byte order, with mutations that must
fail (missing/misordered markers, wrong color, non-scratch register clobber,
stack use, wrong store width, missing `dc civac`/`dsb sy`/`ctr_el0`, missing
warm-CPU guard, new boot-arg/switch). It also assembles the extracted inline
instructions with `clang --target=aarch64-none-elf` and inspects the
disassembly.

Coverage after T-M1-34 (retry-8 reading order): `BOOT_STAGE1_PREPARED`
(light green) -> `XNU_START_ENTRY` (rose) -> `XNU_START_MAP` (lime) ->
`XNU_START_MMU_ON` (azure) -> `XNU_BOOT_ARGS` (blue, arm_init) -> bring-up
colors. A slow camera may miss the fast intermediate fills, so the **stable
final color** identifies the last completed marker. Remaining blind spots: the
tiny window between XNU jump and the first marker instruction (before
`DAIFSet`, boot-chain VBAR still active; an EL2 fault is caught by
`VBAR_EL2`), the `LowExceptionVectorBase` spin after start.s replaces
`VBAR_EL1` (fault leaves the last marker color; no fault page while in XNU),
and any failure after a marker before the next one (screen holds the last
marker color). No boot-arg, diagnostic switch, delay or retry is added.

### Machine-readable fault page (`T-M1-33`)

The T-M1-32 full-screen red/white 128-row alternating bands are replaced by
a white frame with a black/white **12 x 20 cell grid** encoding a 30-byte
little-endian fault record (240 bits = 30 bytes). Grid geometry on the
1080x2340 board frame: origin `(60,170)`, cell `80x100`, outer margin all
white (the painter scales these proportions to the validated view geometry).
Cell index `k = row * 12 + col` (row-major) carries bit `k` of the record
(`byte = k / 8`, bit `k % 8`); **bit 1 = black cell, bit 0 = white**.

Record layout (all multi-byte fields little-endian):

| Bytes | Field |
| --- | --- |
| 0..3 | magic `0x544C4652` (`"RFLT"` bytes `52 46 4C 54`) |
| 4 | version = `1` |
| 5 | vector slot (`0..15`, exact AArch64 VBAR slot index: current EL SP0/SPx, lower EL AArch64/AArch32 x sync/IRQ/FIQ/SError) |
| 6 | device fault stage (`enum raphael_device_fault_stage`: 0 unknown, 1 boot-entry, 2 header-validate, 3 header-ok, 4 payload-prepare, 5 payload-ok, 6 stage1-handoff, 7 stage1-prepare, 8 stage1-prepared) |
| 7 | exception level (`CurrentEL >> 2`: 1 or 2) |
| 8..11 | `ESR_EL1`/`ESR_EL2` |
| 12..15 | `ELR_EL1`/`ELR_EL2` offset from runtime image base (`0xffffffff` if outside) |
| 16..23 | `FAR_EL1`/`FAR_EL2` |
| 24..27 | `SPSR_EL1`/`SPSR_EL2` |
| 28..29 | CRC-16/CCITT-FALSE (poly `0x1021`, init `0xffff`) over bytes 0..27 |

`entry.S` selects the EL2 register bank when `CurrentEL >> 2 == 2` and the
EL1 bank otherwise, passes `(vector_slot, esr, elr, far, spsr, el)` to
`raphael_device_exception_report()`, which fills `device_current_stage` and
the ELR offset (`ELR - raphael_device_runtime_base`) into the record and
paints the page via `raphael_early_stage_fault()`. It never returns and
halts in `wfe`, so the fault page persists until watchdog reset. The page is
visually distinct from solid stage colors and from a normal failure band
(red top stripe + base color).

Decode a camera frame or synthetic image with
`tools/decode-stage-fault.py IMAGE [--crop X0,Y0,X1,Y1]
[--bbox X0,Y0,X1,Y1] [--rotate auto|0|90|180|270] [--threshold N]
[--image-base 0x80080000] [--json]`. The tool finds the bright white screen
bbox (or uses `--crop`/`--bbox`), samples the central 50% of every cell
after rotating to portrait, checks contrast, decodes the record and verifies
magic/version/vector/EL/CRC; auto-rotation tries 0/90/180/270 and reports
which rotation validated. PPM/PGM are decoded with the standard library;
JPEG/PNG use Pillow (available on the host). Errors (bad magic/CRC, low
contrast, no screen frame, truncated image) exit non-zero with a clear
message.

## API and validation

- `raphael_early_fb_view_init()` validates base alignment, non-zero
  dimensions, 32bpp BGRX8888, word-aligned stride `>= width*4`, overflow-free
  `stride * height`, and `capacity_bytes >= stride * height`. On failure the
  output view is untouched and no memory is written. RGBA/other formats are
  rejected.
- `raphael_early_fb_open_board()` fills board facts from the facts header and
  caps capacity at `RAPHAEL_EARLY_FB_FRAME_BYTES`; mappings shorter than the
  active frame are rejected.
- `raphael_early_fb_encode_color()` encodes logical RGB to the BGRX8888
  word; unsupported formats return 0. `raphael_early_stage_rgb()`/
  `raphael_early_failure_rgb()` return logical RGB; `*_color()` return the
  encoded board word.
- `raphael_early_stage_write()` rejects NULL/invalid views, out-of-range
  stages and the `FAILURE` stage; invalid calls return an error and write
  nothing.
- `raphael_early_stage_fail()` revalidates the view before writing the top
  stripe (clamped to `height` for synthetic small views).
- `raphael_early_stage_fail_reason()` rejects invalid views/out-of-range
  reasons and writes base color + top stripe only on success.
- `raphael_early_fault_crc16()`/`raphael_early_fault_encode()` produce the
  30-byte record with CRC; `raphael_early_stage_fault()` validates the view
  and grid geometry before filling white and painting black cells; invalid
  views/records/too-small geometry write nothing.
- `raphael_early_stage_write_xnu_entry()` writes the `XNU_BOOT_ARGS` blue
  stage through the supplied view and, on AArch64, cleans+invalidates the
  active frame's cache lines to PoC using `CTR_EL0.DminLine` and
  `dc civac`/`dsb sy`/`isb`. It is used only by the earliest XNU `arm_init`
  entry marker:
  - pinned XNU `start.s:651-672,740-749` sets TTBR0 to the V=P bootstrap
    table, enables the MMU/caches (`SCTLR_EL1_DEFAULT`) and returns to
    `arm_init()`; `start.s:585-619` builds the V=P mapping over
    `[kernel header, physBase+memSize)` with `ARM_TTE_BOOT_BLOCK`
    (`proc_reg.h:1614-1621`) using `CACHE_ATTRINDX_WRITEBACK` (`MAIR_WRITEBACK`,
    `proc_reg.h:667-671`), i.e. normal Write-Back cacheable;
  - with the configured window (`kernel_base` ~`0x8008e000`, `physBase`
    `0x80000000`, `memSize` `0xbe000000`), `0x9c000000` lies inside that
    mapping, but cached stores are not visible to display DMA until cleaned,
    hence the explicit cache clean in this one path;
  - `raphael_early_stage_mark_xnu_entry()` opens the board framebuffer at
    the low identity address `RAPHAEL_EARLY_FB_BASE` and calls it; failures
    are best-effort and ignored by the XNU call site.
- The boot-chain and `ml_io_map` (`VM_WIMG_IO`) paths do not issue cache
  maintenance: the boot chain writes with the MMU off (Device-nGnRnE) and
  bring-up maps the framebuffer with `ml_io_map()` (`osfmk/arm/io_map.c:88-135`,
  `osfmk/arm64/machine_routines.c:1788-1794`).
- No libc/allocation/MMIO registers/timers/boot-args/switches are used.
  Kernel CI compiles this module with `kernel/ci_modules.py` flags
  (`-arch arm64e -mkernel -O2 ...`) unchanged; `-mstrict-align` is needed
  only by the MMU-off freestanding `boot/device` build (T-M1-33), not by the
  MMU-on XNU module.

## Verification

- C host test: `drivers/common/early-stage/tests/test_early_stage.c` is run
  by `./tools/build drivers` (`early_stage_host`) and covers board fact
  consistency/BGRX format, logical RGB and BGRX word maps (including the old
  RGBA red `0xff0000ff` counterexample), unique colors/names, full-frame
  fill, failure-reason base+band, fault record layout/CRC-16 check value,
  fault page cell/margins/background/bounds/guards, invalid/too-small
  no-write behavior, failure stripe preservation and clamping, and board
  window capacity cap.
- Python tests: `tests/test_early_stage.py` (part of `./tools/check`)
  covers BGRX board/pins/facts sync, boot chain/bring-up stage order,
  failure reasons/source mutations, entry.S slot-index vector table and
  EL1/EL2 register selection/mutations, fault stage tracking, module wiring,
  XNU start.s marker patch validation/mutations/assembler disasm, and C
  source mutations (duplicate/wrong color, old RGBA encoding, missing
  failure components, missing/wrong fault magic/CRC/polarity/background,
  missing cache clean/wrong order, wrong XNU start/arm_init marker color,
  old transient stage1 colors, missing VBAR, returning handler, missing
  slot/EL bank/context fields, new boot-arg/switch).
- `tests/test_stage_fault_decode.py` covers header/decoder constant and
  stage-name sync, C/Python record encoding roundtrip, CRC-16 check value,
  invalid record rejection, PPM/PGM/JPEG decode with scale/border/crop/
  rotation, CLI JSON/error exit codes, and corrupted/blank/truncated/missing
  image errors.

## Limits

This is a stage/fault indicator, not a display driver: it does not initialize
DSI/MDP/panel/backlight and relies on the ABL continuous-splash display
pipeline still scanning out the `cont_splash_region` framebuffer in BGRX
order. Visibility after `fastboot boot` was observed on device in T-M1-16
retry-5b/retry-6 (`调试记录/2026-12-30-m1-ram-smoke/retry-5b/`,
`retry-6/`); retry-7 confirmed the BGRX light-green `BOOT_STAGE1_PREPARED`
stage (`retry-7/`) after the T-M1-33 strict-align fix. T-M1-34 start.s
markers and the T-M1-33 BGRX kernel rebuild are host/CI verified until
T-M1-16 retry-8; the XNU early markers assume XNU `start.s` runs at EL1 as
its code does (if ABL entered EL2 the boot chain's `VBAR_EL2` catches an
EL2 fault, while EL1 XNU `start.s` overwrites `VBAR_EL1` with its own low
vector after the entry marker; the entry marker runs before that rewrite).
