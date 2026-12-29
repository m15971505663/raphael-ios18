# display-panel portable core module

<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->

`drivers/protocol/display-panel` is the pure C11 portable core for the
`display` subsystem (`T-M2-06`). It owns the DSI DCS command/sequence data
model, board panel timing/brightness validation and MDP scanout configuration
validation. It contains no MMIO, SMI/DSI register access, locking, IOKit,
allocation, libc calls or device timing state; the later display kernel glue
will translate validated structures into DSI/MDP register writes.

## Files

- `include/display_panel.h` — exported C11 API, protocol constants with pinned
  source citations and structure definitions.
- `include/display_panel_facts.h` — board facts mirrored from
  `boards/raphael/board.toml [display]` (test-synced; never edit independently).
- `src/display_panel.c` — pure implementation and link-check marker.
- `tests/test_display_panel.c` — table-driven host test (`display_panel_host`).
- `module.json` — module contract (`subsystem = "display"`, exports both
  headers, link-check symbol `display_panel_validate_sequence`, marker
  `raphael-ios18-display-panel-module`).

## Behavior summary

| Operation | Input | Result |
| --- | --- | --- |
| `display_panel_get_board_facts` | none | fills the board facts struct from the compile-time facts header |
| `display_panel_validate_board_facts` | facts | rejects zero/oversized resolution (> DPU 0x3FFF), bpp outside 16/18/24, lanes outside 1..4, invalid interface mode, zero supply, invalid brightness range, zero reset/sleep/refresh/pulse timings |
| `display_panel_validate_command` | one DSI DCS write | requires canonical type vs length (1 byte -> 0x05 short write; 2 bytes -> 0x15 short write param; >=3 bytes -> 0x39 long write, max 64 inline bytes), VC 0..3, DCS 0x10/0x11/0x28/0x29 exactly one-byte short writes, DCS 0x51 exactly three-byte long write |
| `display_panel_build_brightness_command` | facts, level | accepts level 0 or `brightness_min_level..brightness_max_level`; builds `39 03 51 hi lo` (big-endian, wait 0) |
| `display_panel_build_power_on_sequence` | facts, level | builds the minimal pinned order: brightness 0x51 -> sleep out 0x11 with `sleep_out_delay_ms` wait -> display on 0x29 |
| `display_panel_build_power_off_sequence` | facts | builds display off 0x28 wait 0 -> sleep in 0x10 with `sleep_in_delay_ms` wait |
| `display_panel_validate_sequence` | facts, sequence | validates each command, brightness range, sleep wait minimums and exact power-on/off/brightness ordering (rejects missing, duplicate or cross-sequence opcodes) |
| `display_panel_validate_scanout` | facts, config | requires matching 1080x2340 resolution, XRGB8888 (4 B/px) or RGB888 (3 B/px) with 24 bpp facts, stride >= `ALIGN(width, 32) * bytes_per_pixel` and <= 16-bit ystride max, TE refresh when board TE is enabled, matching refresh rate and matching porch/pulse timings |

All builders leave the output untouched on failure. The 8-command/64-byte
bounds are structural only (`DISPLAY_PANEL_MAX_COMMANDS`,
`DISPLAY_PANEL_MAX_COMMAND_DATA`) and cover the longest pinned panel command
payload seen in the raphael DTS (`0xBB` 44-byte payload, panel dtsi:90).

## Sources and constants

Pinned Linux reference (mainline `v6.12`, commit
`adc218676eef25575469234709c2d87185ca223a`; raphael-dts lineage-22.2 commit
`59220a048d04516e7fe1dfc094507930166a1e60`; all listed paths are registered in
`pins/linux-reference.toml` and were verified HTTP 200):

| Constant / rule | Value | Source |
| --- | --- | --- |
| DSI DCS write packet types | `0x05` short write, `0x15` short write param, `0x39` long write | `linux:mainline:include/video/mipi_display.h:36-37,47` |
| DCS sleep/display/brightness opcodes | `0x10`, `0x11`, `0x28`, `0x29`, `0x51` | `linux:mainline:include/video/mipi_display.h:95-96,104-105,128` |
| DSI virtual channel range | 0..3 | `linux:mainline:drivers/gpu/drm/drm_mipi_dsi.c:548-552` |
| DSI long-write word count / short-write payload | 16-bit length; short packet carries up to two bytes | `linux:mainline:drivers/gpu/drm/drm_mipi_dsi.c:556-574` |
| DCS packet type chosen by length | 1 byte -> 0x05, 2 bytes -> 0x15, >2 bytes -> 0x39 | `linux:mainline:drivers/gpu/drm/drm_mipi_dsi.c:885-913` |
| DCS 0x51 big-endian 2-byte brightness | `{level >> 8, level & 0xff}` | `linux:mainline:drivers/gpu/drm/drm_mipi_dsi.c:1413-1434` (`mipi_dsi_dcs_set_display_brightness_large`) and pinned raphael panel dtsi:103 `51 01 00` |
| MDP pitch alignment | 32 pixels (`bytespp * ALIGN(width, 32)`) | `linux:mainline:drivers/gpu/drm/msm/msm_drv.h:525-530` |
| DPU max image dimensions | `0x3FFF` x `0x3FFF` | `linux:mainline:drivers/gpu/drm/msm/disp/dpu1/dpu_formats.c:16-17,259-263` |
| Linear plane pitch / user pitch >= required | `width * bpp`, user pitch may be larger | `linux:mainline:drivers/gpu/drm/msm/disp/dpu1/dpu_formats.c:191-194,230-239` |
| MDP ystride register field | 16-bit per plane pitch | `linux:mainline:drivers/gpu/drm/msm/disp/dpu1/dpu_hw_sspp.c:472-497` |
| Supported scanout formats | `DRM_FORMAT_RGB888` (3 B/px) and `DRM_FORMAT_XRGB8888` (4 B/px), both 24-bit depth | `linux:mainline:include/uapi/drm/drm_fourcc.h:189,193`, `linux:mainline:drivers/gpu/drm/drm_fourcc.c:197-199`, `linux:mainline:drivers/gpu/drm/msm/disp/dpu1/dpu_hw_catalog.c:124-136` |
| DSI pixel-format bpp values | RGB888/RGB666 24, RGB666 packed 18, RGB565 16 | `linux:mainline:include/drm/drm_mipi_dsi.h:234-248` |
| DSI pixel clock -> byte clock relationship | `pclk * bpp / (8 * lanes)` (for future glue) | `linux:mainline:drivers/gpu/drm/msm/dsi/dsi_host.c:548-591` |
| DSI data lanes | 1..4 lanes (default 4) | `linux:mainline:drivers/gpu/drm/msm/dsi/dsi_host.c:1696-1719` |
| Mode refresh formula | `clock_khz * 1000 / (htotal * vtotal)` (for future glue) | `linux:mainline:drivers/gpu/drm/drm_modes.c:1288-1306` |

Board facts mirrored in `include/display_panel_facts.h` (all from
`boards/raphael/board.toml [display]`, which cites the pinned raphael-dts
`dsi-panel-visionox-fhd-r66456-f11-cmd.dtsi`, `xiaomi-sm8150-common.dtsi` and
`sm8150-sde-display.dtsi`; the initial brightness command `51 01 00` is at
`dsi-panel-visionox-fhd-r66456-f11-cmd.dtsi:103`):

| Fact | Value | Board source |
| --- | --- | --- |
| resolution / bpp / DSI lanes | 1080x2340 / 24 / 4 | panel dtsi:72-73,28,36-39 |
| supplies / reset GPIO / TE GPIO | 1800000 uV / 3000000 uV / 6 / 8 | `sm8150-sde-display.dtsi:54-73`, `xiaomi-sm8150-common.dtsi:355-356` |
| DCS opcodes | 0x51 brightness, 0x11 sleep out, 0x29 display on, 0x28 display off, 0x10 sleep in | panel dtsi:102-110 |
| brightness level range | `brightness_min_level=256`, `brightness_max_level=4095` | `xiaomi-sm8150-common.dtsi:351-352` |
| panel brightness remap max | `brightness_remap_max_level=2047` | panel dtsi:41 (`qcom,mdss-brightness-max-level`) |
| reset sequence | assert 1 ms / deassert 10 ms | panel dtsi:46 `<0 1>, <1 10>` |
| sleep command waits | sleep out 110 ms / sleep in 120 ms | panel dtsi:105 (`0x6E` wait), panel dtsi:110 (`0x78` wait) |
| timing and refresh | hfp 64, hbp 64, hsw 20, vfp 64, vbp 64, vsw 20, 60 Hz, panel clock 1.1 GHz | panel dtsi:74-86 |
| TE enabled | true (TE pin select/dcs command/check enable/using TE pin) | panel dtsi:49-54 |

## Pending evidence / deliberately not encoded

- **Installed panel identification**: the shared raphael overlay also includes
  Samsung EA8076 F1 variants (`xiaomi-sm8150-common` / overlay display includes);
  which panel is actually installed must be confirmed by DSI panel ID/readback
  on device. This module therefore only treats the Visionox R66456 F11 node as
  the sourced reference panel, not as a device-verified identity.
- **Full initialization payload**: the complete on-command byte list (including
  the 44-byte `0xBB` command, NVM load `0xE6`, address-mode `0x36`, column/page
  `0x2A`/`0x2B`, HDR/ACL/doze/FOD `0x53`/`0x55`/`0x88` sequences) is not
  encoded as board facts or sequences. Only the minimal DCS
  `0x51`/`0x11`/`0x29`/`0x28`/`0x10` data model and builders are implemented;
  glues must not invent payload bytes.
- **Brightness remap / curve**: the panel include carries
  `qcom,mdss-brightness-max-level = <2047>` while the panel node overlay sets
  `bl-min-level = 256` and `bl-max-level = 4095`; both are recorded
  (`brightness_max_level=4095`, `brightness_remap_max_level=2047`) and the
  effective UI brightness scaling/curve is deferred to device verification.
- **Timing semantics**: reset-sequence values and command wait bytes are
  transcribed from the pinned downstream raphael DTS; unit/behavior validation
  on the actual panel and DSI controller (plus DSI clock lane rates, PHY
  timing, TE polarity/ESD handling) remains for the display kernel glue/E2E.
- **Kernel glue**: no DSI host, MDP, regulator/GPIO, backlight or XNU IOKit
  adaptation is implemented here; no device boot or panel lighting is claimed.

## Verification

- `./tools/build drivers` compiles and runs `display_panel_host` with
  `-std=c11 -Wall -Wextra -Werror -O2`; each assertion names the rejected
  defect (wrong command type/length, brightness over max, wrong sequence order,
  short sleep wait, scanout resolution/format/stride/refresh/timing).
- `tests/test_display_panel.py` checks `board.toml` schema and facts header
  sync, public opcode/constant citations and pin registration, module/manifest
  wiring, module contract, host test baseline, and mutations in a temporary
  copy proving the C test and schema fail on broken command validation, length
  checks, brightness bounds, timing waits, resolution/stride/refresh rules,
  sequence order, facts drift, unpinned paths and missing sources.
