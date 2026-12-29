# touch-core portable core module

<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->

`drivers/protocol/touch-core` is the pure C11 portable core for the `touch`
subsystem (`T-M2-07`). It owns GT9886 (`goodix,gt9889`) cfg-bin/version/config
validation, touch event frame parsing, touch point/state validation,
coordinate scaling and key mapping. It contains no I2C, MMIO, locking, IOKit,
allocation, libc calls or device timing state; the later touch kernel glue
performs I2C transfers, GPIO reset/power sequencing and event delivery.

## Protocol source selection

The pinned mainline `drivers/input/touchscreen/goodix.c`
(mainline `adc218676eef25575469234709c2d87185ca223a`) does **not** match
`goodix,gt9889` (OF table at `goodix.c:1529-1545`) and caps config blobs at
240 bytes (`goodix.c:38-41`), so it cannot describe the raphael 784-byte
config bin. The pinned raphael-dts vendor driver
`drivers/input/touchscreen/xiaomi/goodix_driver_gt9886/`
(raphael-dts `59220a048d04516e7fe1dfc094507930166a1e60`) owns
`goodix,gt9889` (`goodix_ts_i2c.c:32,2176-2181`), the 784-byte "normandy"
config payload (`goodix_cfg_bin.c:46-139`, `goodix_cfg_bin.h:30-76`), the
sum-to-zero header/bag checksums (`goodix_ts_i2c.c:1016-1101`) and the
2-byte header event frame (`goodix_ts_i2c.c:1747-1811,1831-1905`). This core
follows that pinned GT9886 driver; mainline `goodix.c` is cited for the
generic 8-byte contact, max-10-contact and key-bit conventions
(`goodix.c:34-36,43-44,402-415,440-456`).

## Files

- `include/touch_core.h` — exported C11 API, protocol constants with pinned
  source citations and structure definitions.
- `include/touch_core_facts.h` — board facts mirrored from
  `boards/raphael/board.toml [touch]` (test-synced; never edit independently).
- `src/touch_core.c` — pure implementation and link-check marker.
- `tests/test_touch_core.c` — table-driven host test (`touch_core_host`).
- `tests/touch_core_fixtures.h` — synthetic generated fixtures only (pattern
  data with computed checksums; **not** real GT9886 config/firmware/captures).
- `module.json` — module contract (`subsystem = "touch"`, exports both
  headers, link-check symbol `touch_core_parse_frame`, marker
  `raphael-ios18-touch-core-module`).

## Behavior summary

| Operation | Input | Result |
| --- | --- | --- |
| `touch_core_get_board_facts` | none | fills board facts from compile-time facts header |
| `touch_core_validate_board_facts` | facts | 7-bit I2C address, GENI 100/400/1000 kHz clock, 2-byte register address, non-zero IRQ flags, distinct reset/IRQ/vdd/avdd GPIOs, panel limits (id <= 10, width/pressure/FOD <= 255), power delays 1..1,000,000 us, reset levels 0/1 distinct and non-zero drive strengths |
| `touch_core_validate_config` | 784-byte config | exact 784-byte length; 4-byte header sum mod 256 == 0; bag count at byte 2; bags start at byte 4 and each `len = cfg[start+1] + 3`; every bag bounded, sum mod 256 == 0; bags must cover all 784 bytes |
| `touch_core_parse_cfg_bin` | config-bin container | 16-byte header (`le32 bin_len == len`, checksum sum from index 5 equals header byte 4, version 4 bytes, pkg count 1..4), increasing le16 package offsets, 121-byte package header (`pkg_len`, 15-byte `ic_type == "normandy"`, cfg type normal/high-sense, sensor id <= 5), 784-byte config validation per package, decodes version/pid/vid/sensor/cfg/command/coord/esd register metadata, requires a normal package |
| `touch_core_parse_version` | version block + layout | exact block length <= 255, pid/vid fields in range and <= 8 bytes, whole-block 8-bit sum == 0, masked sensor id <= 5 |
| `touch_core_parse_frame` | event frame + facts | TOUCH event bit required; 2-byte header; count = low nibble <= min(panel_max_id, 10); exact length `4 + 8*count`; whole-frame 8-bit sum == 0; 8-byte contacts (id low nibble with reserved/pen bits rejected, unique id < panel_max_id, LE16 x/y, u8 width/overlap/area <= panel limits); key byte at `2 + 8*count`; checksum at `3 + 8*count` |
| `touch_core_transform_contact` | facts + swap/invert + contact | rechecks raw bounds; applies swap then x2x/y2y inversion (`panel_max - value`) matching `goodix_swap_coords`; output untouched on failure |
| `touch_core_map_keys` | frame + keymap | up to 3 mapped keys; no HAVE_KEY releases all keys; HAVE_KEY maps `key_value` bits to keymap codes and rejects bits beyond keymap count |

All parse/build operations leave `*out` untouched on failure. The frame
parser expects the caller to pass the exact `4 + 8*count` meaningful bytes
(the glue reads the 12-byte header window and trims zero-contact frames to
4 bytes). Pen input is disabled on raphael (`goodix,pen-enable` is commented
out at `raphael-sm8150.dtsi:324`), so id bit 7 and reserved id bits are
rejected as invalid point state.

## Sources and constants

Pinned reference pins (`pins/linux-reference.toml`; paths verified HTTP 200
at the pinned commits):

- mainline `adc218676eef25575469234709c2d87185ca223a`:
  `drivers/input/touchscreen/goodix.c`,
  `drivers/i2c/busses/i2c-qcom-geni.c`,
  `arch/arm64/boot/dts/qcom/sm8150.dtsi`;
- raphael-dts `59220a048d04516e7fe1dfc094507930166a1e60`:
  `drivers/input/touchscreen/xiaomi/goodix_driver_gt9886/{goodix_ts_core.h,goodix_ts_core.c,goodix_ts_i2c.c,goodix_cfg_bin.h,goodix_cfg_bin.c}`,
  `arch/arm64/boot/dts/qcom/xiaomi/overlay/raphael/{raphael-sm8150.dtsi,raphael-pinctrl.dtsi}`.

| Constant / rule | Value | Source |
| --- | --- | --- |
| GT9889 DT compatible | `goodix,gt9889` | `raphael-sm8150.dtsi:295`; `goodix_ts_i2c.c:32` |
| GT9886 config payload length | 784 B | `goodix_cfg_bin.c:99-139` package offset/length math; pinned public `firmware/goodix_gt9886_cfg_f11.bin.ihex` decodes to 1830 B with two 905 B packages (121 B header + 784 B payload); no bytes stored |
| Config max size | 1024 B | `goodix_ts_i2c.c:71`, `goodix_ts_core.h:64` |
| Config header / bags | 4-byte header, sum == 0, bag count byte 2, start 4; bag length `cfg[start+1]+3`, sum == 0 | `goodix_ts_i2c.c:1016-1101` |
| Cfg-bin header/checksum | 16-byte header, sum bytes 5..end == checksum byte 4 | `goodix_cfg_bin.h:7-16,69-74`; `goodix_cfg_bin.c:46-86` |
| Cfg package header | 56 B const + 65 B reg = 121 B; offsets 16-bit; normal cfg type 1, high sense 3 | `goodix_cfg_bin.h:30-76`; `goodix_cfg_bin.c:98-139` |
| Version block | len < 256, sum mod 256 == 0, masked sensor id <= 5, pid/vid <= 8 B | `goodix_ts_i2c.c:311-314,730-795`; `goodix_ts_core.h:66-67,620-627` |
| Event flags | `0x80` touch, `0x40` request, `0x20` gesture, `0x10` hotknot | `goodix_ts_core.h:76-79`; `goodix_ts_i2c.c:1924-1946` |
| Touch state | low nibble count, bit 4 have_key | `goodix_ts_i2c.c:1768-1770,1801-1805` |
| Contact size / max contacts / keys | 8 B / 10 / 3 | `goodix_ts_i2c.c:69`; `goodix_ts_core.h:60-62`; mainline `goodix.c:34-36` |
| Frame checksum | sum of `4 + 8*count` bytes mod 256 == 0 (normandy) | `goodix_ts_i2c.c:1786-1799` |
| Contact layout | id low nibble, x/y LE16, width, overlap, area | `goodix_ts_i2c.c:1839-1847,1875-1883`; mainline `goodix.c:402-415` |
| Coordinate transform | swap then x2x/y2y (`panel_max - value`) | `goodix_ts_i2c.c:1581-1597`; `goodix_ts_core.c:1433-1434` |
| Key mapping | have_key bit 4, key byte at `2 + 8*count`, bit i -> keymap[i] | `goodix_ts_i2c.c:1803-1805`; `goodix_ts_core.c:1449-1453`; mainline `goodix.c:440-456` |

Board facts mirrored in `include/touch_core_facts.h` (all from
`boards/raphael/board.toml [touch]`):

| Fact | Value | Board source |
| --- | --- | --- |
| I2C bus/address/base/size | `qupv3_se19_i2c` / `0x5d` / `0xc88000` / `0x4000` | `raphael-sm8150.dtsi:292-296`; mainline `sm8150.dtsi:1627-1637` |
| I2C controller/clock | `qcom,geni-i2c`, `GCC_QUPV3_WRAP2_S2_CLK`, GIC SPI 584, default 100 kHz | `sm8150.dtsi:1628-1637`; `i2c-qcom-geni.c:149-153,796-801` |
| I2C transfer/address width | 256 B chunk, 2-byte register address | `goodix_ts_i2c.c:34-35` |
| GPIOs | reset 54, IRQ 122, vdd 98, avdd 100 | `raphael-sm8150.dtsi:306-309` |
| IRQ flags / vtouch load | falling edge flags 2 / 600000 | `raphael-sm8150.dtsi:302,310` |
| Panel limits | id 10, x 1079, y 2339, w/p/fod 127 | `raphael-sm8150.dtsi:311-316` |
| Power/reset timing | on 300000 us, off 5000 us, reset assert 2000 us, release 100 ms | `raphael-sm8150.dtsi:318-319`; `goodix_ts_i2c.c:1483-1486` |
| Reset/IRQ levels | reset assert 0 / release 1, IRQ init 1 | `goodix_ts_i2c.c:1483-1486`; `goodix_ts_core.c:1164-1165` |
| Pinctrl | active/suspend drive strength 16, active bias pull-up, suspend int input, suspend reset bias-disable/output-high | `raphael-pinctrl.dtsi:206-249` |
| Sensor child limits | sensor0 `goodix_gt9886_limit_f11_second.tporder`, sensor1 `goodix_gt9886_limit_f11_first.tporder` | `raphael-sm8150.dtsi:326-335` |

## Synthetic fixtures

`tests/touch_core_fixtures.h` is generated data, not device data:

- `TOUCH_CORE_TEST_CFG` — 784 bytes: 4-byte header `{0x01,0x02,0x04,0xf9}`
  (sum 0), 4 bags of 200/200/200/180 bytes filled with a linear byte pattern,
  each bag ending in its sum-to-zero byte.
- `TOUCH_CORE_TEST_CFG_BIN` — 1830 bytes: header `bin_len=1830`, version
  `12 34 56 78`, 2 packages at offsets 20/925, each 905 B (121 B synthetic
  header with `normandy`, normal cfg, sensor 1, synthetic register map
  0x1000..0x1500 + the synthetic 784 B config), header checksum computed.
- `TOUCH_CORE_TEST_VERSION_BLOCK` — 12 bytes: pid `TEST`, vid `{1,2,3,4}`,
  sensor `0xfa` (masked to `0x0a`), checksum byte.
- `TOUCH_CORE_TEST_FRAME_TWO_FINGERS` (20 B, ids 3/5 including boundary
  1079/2339/127), `TOUCH_CORE_TEST_FRAME_KEY` (12 B, have_key, key 0x05),
  `TOUCH_CORE_TEST_FRAME_RELEASE` (4 B, zero contacts), all with checksum.

## Pending evidence / deliberately not encoded

- **Shared config-bin parsing**: only the pinned GT9886 `normandy` package
  path is implemented. No real GT9886 config/firmware content is stored or
  parsed from repository fixtures; private `goodix_gt9886_cfg_f11.bin` /
  `goodix_gt9886_fw_f11.bin` are fetched by the kernel glue from firmware
  paths at runtime and never committed.
- **Kernel glue**: no I2C (GENI) MMIO/DMA, GPIO pinctrl/regulator sequencing,
  IRQ setup/handler, firmware/cfg download commands, ESD/doze handling or
  XNU input bridge is implemented here. The glue must issue the driver's
  register reads/writes (initial 12-byte frame read + continuation reads for
  count > 1) and feed exact buffers to this core.
- **Pen input**: pen-enable is disabled in raphael DTS and not modeled;
  id bit 7/reserved id bits are rejected.
- **Sensor identity/orientation**: sensor0 carries `goodix,x2x`/`y2y` while
  sensor1 does not; which sensor id is active on the installed display and
  whether orientation flags are actually applied by the vendor driver remain
  pending device verification. The core exposes explicit transform inputs.
- **Timing semantics**: reset/power delays are copied from pinned DTS/vendor
  driver and await on-device validation; no retry/heuristic or diagnostic
  boot-arg is added.

## Verification

- `./tools/build drivers` compiles and runs `touch_core_host` with
  `-std=c11 -Wall -Wextra -Werror -O2`; each check names the rejected defect.
- `tests/test_touch_core.py` checks board/facts header sync, schema/source
  negative cases, pin registration/citations, pure C11/no-libc constraints,
  module/manifest wiring, aarch64-none-elf freestanding object symbol/marker
  (no undefined symbols) and 14 source mutations (bad length/checksum/config
  bag/frame length/count/state/bounds/transform/key mapping) must fail.
