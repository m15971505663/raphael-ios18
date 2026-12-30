# early-stage (T-M1-31)

<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->

Shared early boot stage display table and bounded ABL continuous-splash
framebuffer writer. It is consumed by `boot/device` (boot chain checkpoints)
and `drivers/board/raphael/bringup` (XNU bring-up checkpoints) so the stage
color map and framebuffer geometry exist in one place.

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

| Stage | Color | Word |
| --- | --- | --- |
| `BOOT_ENTRY` | white | `0xffffffff` |
| `BOOT_HEADER_OK` | yellow | `0xff00ffff` |
| `BOOT_PAYLOAD_OK` | cyan | `0xffffff00` |
| `BOOT_STAGE1_READY` | green | `0xff00ff00` |
| `XNU_BOOT_ARGS` | blue | `0xffff0000` |
| `XNU_CLOCK_RPMH` | magenta | `0xffff00ff` |
| `XNU_PLATFORM` | orange | `0xff0080ff` |
| `XNU_CPU` | purple | `0xffff0080` |
| `XNU_READY` | teal | `0xff808000` |
| `FAILURE` (top stripe only) | red | `0xff0000ff` |

A stage update fills the whole active frame with its solid color (clearing
any previous failure stripe). `raphael_early_stage_fail()` writes only the
first `RAPHAEL_EARLY_FB_FAILURE_BAND_ROWS` rows in red, preserving the last
successful stage color in the rest of the frame.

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
- No libc/allocation/MMIO registers/timers are used. No cache-maintenance
  instruction is issued: the boot chain writes with the MMU off (Device
  memory ordering) and XNU maps the framebuffer with `ml_io_map()` which
  selects `VM_WIMG_IO` (`osfmk/arm/io_map.c:88-135`,
  `osfmk/arm64/machine_routines.c:1788-1794`); single-threaded volatile word
  stores are directly visible to display DMA.

## Verification

- C host test: `drivers/common/early-stage/tests/test_early_stage.c` is run
  by `./tools/build drivers` (`early_stage_host`) and covers board fact
  consistency, unique/expected colors, full-frame fill, guard-word
  bounds, invalid view/stage no-write behavior, failure stripe preservation
  and clamping, and board window capacity cap.
- Python tests: `tests/test_early_stage.py` (part of `./tools/check`) covers
  board/pins/facts sync, boot chain/bring-up stage order, module wiring and
  source mutations (duplicate color, wrong color, bounds check removal,
  full-frame failure, missing/extra stage writes, new boot-arg/switch).

## Limits

This is a stage indicator, not a display driver: it does not initialize
DSI/MDP/panel/backlight and relies on the ABL continuous-splash display
pipeline still scanning out the `cont_splash_region` framebuffer. That
visibility after `fastboot boot` is a workspace historical clue pending
T-M1-16 retry-5 device confirmation (see
`调试记录/2026-12-30-tm1-31-stage-display/README.md`); if ABL turns the panel
off or uses a different format/rotation, the color map or a full-region
fallback will need re-evaluation from the next single RAM attempt.
