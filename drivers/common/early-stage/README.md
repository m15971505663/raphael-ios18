# early-stage (T-M1-31, T-M1-32, T-M1-33)

<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->

Shared early boot stage display table (logical RGB colors encoded for the
sourced BGRX8888 scanout order), failure-reason/patterns, machine-readable
fault page codec/painter, bounded ABL continuous-splash framebuffer writer
and XNU kernel-entry/`arm_init`-entry markers. It is consumed by `boot/device`
(boot-chain checkpoints, exception vectors/fault page, persistent stage1
colors), `drivers/board/raphael/bringup` (XNU bring-up checkpoints), and the
`core/0001` XNU patch (open-source `osfmk/arm64/start.s` entry marker and
`arm_init` entry blue marker), so the color map, patterns and framebuffer
geometry exist in one place.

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
| `XNU_START_ENTRY` | XNU open-source `start.s` `_start` reached before `start_first_cpu` (RAPHAEL bare-metal, no KDK; MMU/caches off, boot_args `x0` preserved; T-M1-35) | rose `#ff0080` | `0xffff0080` |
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
for the top band.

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
- `XNU_START_ENTRY` rose is written at the start of the open-source
  `osfmk/arm64/start.s` `_start` (`LEXT(_start)` before
  `b EXT(start_first_cpu)`) added by `core/0001` (`XNU_START_ENTRY`
  `#ff0080` -> BGRX word `0xffff0080`, test-synced in `tests/test_early_stage.py`).
  T-M1-35 adds the bare-metal SM8150 `RAPHAEL` machine config
  (`config/MASTER.arm64.raphael`, `nos_arm_asm` + `nos_arm_pmap`, no
  VMAPPLE/PAC/KDK): open-source `start.s`/asm/pmap are compiled and linked
  with the baseline `-Wl,-e,__start` entry, while the `darwin-xnu-build`
  `link_kdk.patch` filter excludes `RAPHAEL`. The marker runs with the
  MMU/caches off (boot chain never writes SCTLR/TCR), uses pure physical
  V=P 4-byte-aligned Device-nGnRnE word stores to
  `[0x9c000000, 0x9c9a3f80)`, clobbers only `x9/x10/w11`, does no memory
  loads, and preserves `x0` (boot_args), all other registers, SP, EL and
  DAIF. No cache maintenance is needed on this MMU-off path. The T-M1-34
  `raphael_start.s`/`_raphael_start` linker entry override is removed.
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
- Internal stages of Apple's prebuilt KDK `start.o` (bootstrap page-table
  setup, MMU/cache enable) cannot be instrumented from the open-source tree;
  they remain a documented coverage blind spot between `XNU_START_ENTRY`
  rose (entry stub) and `XNU_BOOT_ARGS` blue (`arm_init`).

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
  the `_XNU_START_ENTRY` entry stub (exact instruction/register/range/color
  validation and mutations for missing/wrong color, wrong range, missing or
  wrong `__start` handoff, register clobber, stack/load/cache/switch code),
  build wiring (`files.arm64` standard file and ARM64 linker entry symbol),
  C source mutations (duplicate/wrong color, old RGBA encoding, missing
  failure components, missing/wrong fault magic/CRC/polarity/background,
  missing cache clean/wrong order, wrong XNU marker color, old transient
  stage1 colors, missing VBAR, returning handler, missing slot/EL bank/
  context fields, new boot-arg/switch).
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
`retry-6/`). T-M1-33 corrections and the fault page are host/CI verified
until T-M1-16 retry-9. The `XNU_START_ENTRY` marker executes in the
open-source `start.s` `_start` before XNU configures EL1; if ABL entered EL2
the boot chain's `VBAR_EL2` catches an EL2 fault. Open-source
`start_first_cpu` installs `LowExceptionVectorBase` (a `b .` spin) as
`VBAR_EL1` before any MMU/stack setup and later installs the real exception
vectors, so a fault before `arm_init` leaves the last screen color (rose)
until watchdog; `arm_init`'s blue marker proves open-source startup reached
compiled `arm_init`. No intermediate map/MMU-on colors are implemented
(rose-to-blue is the finest source-controlled coverage).
