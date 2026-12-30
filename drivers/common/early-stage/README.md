# early-stage (T-M1-31, T-M1-32)

<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->

Shared early boot stage display table, failure-reason/exception patterns,
bounded ABL continuous-splash framebuffer writer and earliest XNU `arm_init`
entry marker. It is consumed by `boot/device` (boot-chain checkpoints,
exception vectors, persistent stage1 colors) and
`drivers/board/raphael/bringup` (XNU bring-up checkpoints), and by the
`core/0001` XNU patch (arm_init entry blue marker), so the color map,
patterns and framebuffer geometry exist in one place.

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
| format / bpp | `MDP_RGBA_8888` / 32 bpp (4 bytes/pixel) | `raphael-dts:drivers/video/fbdev/msm/mdss_fb.c:1299,2661-2678` |
| stride | `4320` bytes (`width * 4`) | `raphael-dts:drivers/video/fbdev/msm/mdss_fb.c:2710-2718`; mainline `dpu_formats.c:191-194` |
| active frame | `0x9a3f80` bytes (`stride * height` = 10,108,800; page-rounded smem length `0x9a4000`) | derived; `<= 0x02400000` |
| failure band | first `128` rows | project-defined UI stripe constant |

RGBA8888 byte order on little-endian AArch64 is byte 0 = red, byte 1 =
green, byte 2 = blue, byte 3 = alpha; a color word is
`(alpha << 24) | (blue << 16) | (green << 8) | red` (opaque alpha `0xff`).
The writer only touches `[base, base + stride * height)` and never the rest
of the 36 MiB reserved region.

## Stage colors (single source: `include/raphael_early_stage.h`)

| Stage | Meaning | Color | Word |
| --- | --- | --- | --- |
| `BOOT_ENTRY` | `raphael_device_main` entered | white | `0xffffffff` |
| `BOOT_HEADER_OK` | device header validated | yellow | `0xff00ffff` |
| `BOOT_PAYLOAD_OK` | stage0 payload parsed + next_entry checked | cyan | `0xffffff00` |
| `BOOT_STAGE1_READY` | `raphael_device_stage1` entered (green is persistent through handoff storage/prepare; storage lookup failure uses green + failure band) | green | `0xff00ff00` |
| `BOOT_STAGE1_PREPARED` | stage1 prepare passed, about to jump XNU | light green | `0xff80ff80` |
| `XNU_BOOT_ARGS` | XNU `arm_init` entry reached and/or bringup boot_args accepted (written twice, idempotent) | blue | `0xffff0000` |
| `XNU_CLOCK_RPMH` | clock-rpmh init completed | magenta | `0xffff00ff` |
| `XNU_PLATFORM` | platform init completed | orange | `0xff0080ff` |
| `XNU_CPU` | PSCI/cpu + CPUSS clocks completed | purple | `0xffff0080` |
| `XNU_READY` | bring-up ready | teal | `0xff808000` |
| `FAILURE` (top stripe only) | normal failure band | red | `0xff0000ff` |

A stage update fills the whole active frame with its solid color (clearing
any previous failure stripe). `raphael_early_stage_fail()` writes only the
first `RAPHAEL_EARLY_FB_FAILURE_BAND_ROWS` rows in red, preserving the last
successful stage color in the rest of the frame. Normal boot-chain
validation failures therefore show the last successful stage color plus the
red top band (`white+red` = entry/header, `yellow+red` = payload/next_entry,
`green+red` = stage1 handoff storage).

### Stage1 failure-reason colors (`T-M1-32`)

`raphael_early_stage_fail_reason()` fills the frame with the reason's base
color and then draws the red failure band over the top 128 rows, so the
camera can identify the failing stage1 sub-step from the lower-frame color
while still seeing the uniform failure band:

| Failure reason | Base color | Word | Meaning |
| --- | --- | --- | --- |
| `RAPHAEL_EARLY_FAILURE_STAGE1_HANDOFF` | green (same as stage1 ready) | `0xff00ff00` | `raphael_device_handoff_storage` failed |
| `RAPHAEL_EARLY_FAILURE_STAGE1_VALIDATE` | mauve `#a06080` | `0xff8060a0` | argument/alignment/header/handoff validation |
| `RAPHAEL_EARLY_FAILURE_STAGE1_RUNTIME` | olive `#608000` | `0xff008060` | minimal UEFI runtime memory-map init |
| `RAPHAEL_EARLY_FAILURE_STAGE1_MENU` | indigo `#400080` | `0xff800040` | `boot_menu_select` |
| `RAPHAEL_EARLY_FAILURE_STAGE1_DARWIN` | periwinkle `#80a0ff` | `0xffffa080` | `raphael_darwin_xnu_prepare` (boot_args/ADT/entry) |
| `RAPHAEL_EARLY_FAILURE_STAGE1_MAPPING` | peach `#ffc080` | `0xff80c0ff` | final header/ADT/handoff mapping cross-check |

The five non-handoff colors are distinct from every solid stage color and
from each other; the handoff reason intentionally reuses green (semantics:
reached stage1, then storage lookup failed). `FAILURE` red remains reserved
for the top band.

### Exception pattern (`T-M1-32`)

`raphael_early_stage_exception()` paints alternating failure-red and
white bands of `RAPHAEL_EARLY_FB_FAILURE_BAND_ROWS` (128) rows across the
whole active frame (first band red). It is intentionally different from the
normal red top band on a stage-colored frame, so a synchronous/IRQ/FIQ/SError
exception in the boot chain is visually unambiguous and persists while the
handler loops in `wfe`. `boot/device/arch/aarch64/entry.S` installs this
vector table in `VBAR_EL1` (and `VBAR_EL2` when entered at EL2).

## API and validation

- `raphael_early_fb_view_init()` validates base alignment, non-zero
  dimensions, 32bpp RGBA8888, word-aligned stride `>= width*4`, overflow-free
  `stride * height`, and `capacity_bytes >= stride * height`. On failure the
  output view is untouched and no memory is written.
- `raphael_early_fb_open_board()` fills board facts from the facts header and
  caps capacity at `RAPHAEL_EARLY_FB_FRAME_BYTES`; mappings shorter than the
  active frame are rejected.
- `raphael_early_stage_write()` rejects NULL/invalid views, out-of-range
  stages and the `FAILURE` stage; invalid calls return an error and write
  nothing.
- `raphael_early_stage_fail()` revalidates the view before writing the top
  stripe (clamped to `height` for synthetic small views).
- `raphael_early_stage_fail_reason()` rejects invalid views/out-of-range
  reasons and writes base color + top stripe only on success.
- `raphael_early_stage_exception()` validates the view before drawing the
  full-frame alternating red/white pattern; invalid views write nothing.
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

## Verification

- C host test: `drivers/common/early-stage/tests/test_early_stage.c` is run
  by `./tools/build drivers` (`early_stage_host`) and covers board fact
  consistency, unique/expected stage colors, unique failure-reason
  colors/names, full-frame fill, failure-reason base+band, exception
  alternating bands, XNU entry blue marker, guard-word bounds, invalid
  view/stage/reason no-write behavior, failure stripe preservation and
  clamping, and board window capacity cap.
- Python tests: `tests/test_early_stage.py` (part of `./tools/check`) covers
  board/pins/facts sync, boot chain/bring-up stage order, failure reasons,
  exception pattern wiring, source/machine-code constraints for entry.S
  (VBAR_EL1 + conditional VBAR_EL2, 16 routed slots, handler never returns,
  wfe halt, static stack reset), module wiring and source/C mutations
  (duplicate/wrong color, missing failure reason/base/band, wrong exception
  pattern/height, missing cache clean/wrong order, wrong XNU marker color,
  old transient stage1 colors, missing VBAR, returning handler, missing
  buffered switch rejections, new boot-arg/switch).

## Limits

This is a stage indicator, not a display driver: it does not initialize
DSI/MDP/panel/backlight and relies on the ABL continuous-splash display
pipeline still scanning out the `cont_splash_region` framebuffer. That
visibility after `fastboot boot` was first observed on device in T-M1-16
retry-5b (white → cyan → black; see
`调试记录/2026-12-30-m1-ram-smoke/retry-5b/`). The T-M1-32 additions are
host/CI verified only until retry-6; the XNU early marker assumes XNU
`start.s` runs at EL1 as its code does (if ABL entered EL2 the boot chain's
`VBAR_EL2` should catch the resulting EL2 fault, while EL1 XNU `start.s`
overwrites `VBAR_EL1` with its own low vector until `arm_init` marker).
