# PMIC RTC time core (`drivers/protocol/pmic-rtc`, T-M2-24)

Pure freestanding C11 core for the PM8150 / PM8xxx RTC time counter and
Gregorian calendar conversion. The core performs no MMIO and no SPMI access:
every register read, write or read-modify-write is emitted through injected
callbacks so the exact transaction order, little-endian byte layout and error
propagation can be verified on the host. It is intended for reuse by future
XNU `getGMTTimeOfDay` / `IORTC` glue and RTC wake logic.

## Hardware facts and sources

Pinned mainline Linux commit `adc218676eef25575469234709c2d87185ca223a`
(the same commit pinned in `pins/linux-reference.toml`):

- `drivers/rtc/rtc-pm8xxx.c:23-27`: `PM8xxx_RTC_ENABLE = BIT(7) = 0x80`,
  `PM8xxx_RTC_ALARM_ENABLE = BIT(7) = 0x80`, `NUM_8_BIT_RTC_REGS = 4`.
- `drivers/rtc/rtc-pm8xxx.c:121-150` `pm8xxx_rtc_read_raw`:
  4-byte bulk read from `read`, then one single-byte LSB read; only if
  `lsb < buf[0]` (LSB wrapped between the two samples) re-read 4 bytes and
  use the second bulk value; decode as little-endian LE32.
- `drivers/rtc/rtc-pm8xxx.c:179-235` `__pm8xxx_rtc_set_time`:
  disable alarm, disable RTC, write byte 0 = `0x00`, write bytes 1..3 in a
  single 3-byte transaction at `write + 1`, write real byte 0, re-enable RTC,
  then restore alarm enable only if it was enabled before.
- `drivers/rtc/rtc-pm8xxx.c:260-275` `read_time` returns `raw + offset`
  using unsigned `u32` modulo `2^32` addition; `:165` computes
  `offset = target - raw` with the same wrapping arithmetic.
- `drivers/rtc/rtc-pm8xxx.c:400-406,472-510` probe enables RTC bit 7 and caps
  the counter at `range_max = U32_MAX` (`0xFFFFFFFF`).
- `drivers/rtc/rtc-pm8xxx.c:429-437` `pm8941_regs` absolute table:
  `ctrl = 0x6046`, `write = 0x6040`, `read = 0x6048`,
  `alarm_rw = 0x6140`, `alarm_ctrl = 0x6146`, `alarm_en = BIT(7) = 0x80`;
  compatible string `qcom,pm8941-rtc` at `:452`.
- `arch/arm64/boot/dts/qcom/pm8150.dtsi:121-125` `rtc@6000`:
  `compatible = "qcom,pm8941-rtc"`, `reg = <0x6000>, <0x6100>`,
  `reg-names = "rtc", "alarm"`.
- `drivers/rtc/lib.c:16,46-48,168-172`: month lengths and epoch
  `1970-01-01 00:00:00 UTC`.

Board truth (`boards/raphael/board.toml:395-421`, `[power]`):

| field | value | address derivation |
| --- | --- | --- |
| `rtc_compatible` | `qcom,pm8941-rtc` | - |
| `rtc_reg` | `0x6000` | RTC base |
| `rtc_write_offset` | `0x40` | `0x6000 + 0x40 = 0x6040` write |
| `rtc_ctrl_offset` | `0x46` | `0x6000 + 0x46 = 0x6046` ctrl |
| `rtc_read_offset` | `0x48` | `0x6048` read |
| `rtc_alarm_reg` | `0x6100` | alarm base |
| `rtc_alarm_ctrl_offset` | `0x46` | `0x6100 + 0x46 = 0x6146` alarm_ctrl |
| `rtc_enable_bit` / `rtc_alarm_enable_bit` | `7` | mask `0x80` |
| `rtc_time_reg_bytes` | `4` | LE32 counter bytes |

`pmic_rtc_cfg_pm8150_default()` fills those four absolute addresses
(`0x6046`, `0x6040`, `0x6048`, `0x6146`). The 4-register config struct lets a
caller pass another PMIC's table, but this task targets PM8150 / `pm8941_regs`
only and does not mix in `pmk8350_regs` or other PMIC offsets.

## Callback contract

`pmic_rtc_regio_t` carries `user` and three callbacks, all mandatory (NULL
returns `PMIC_RTC_ERR_ARG` without invoking anything):

- `read(user, addr, buf, len)`: copy `len` bytes from `addr` into `buf`.
- `write(user, addr, buf, len)`: write `len` bytes to consecutive registers.
- `rmw(user, addr, mask, bits, old_val_out)`: atomically replace register
  bits `(cur & ~mask) | (bits & mask)`; `old_val_out`, if non-NULL, receives
  the byte before modification. On failure the register must not change.

Every callback returns `0` on success or a non-zero hardware/bus error code.
The core returns that exact code unchanged on the first failure and never
retries implicitly (no hidden retry or fallback).

## API and exact transaction order

- `pmic_rtc_read_raw()`: `[R 4B @ read_addr]` -> `[R 1B @ read_addr]` and
  only when `lsb < buf[0]` -> `[R 4B @ read_addr]`. Always uses the last bulk
  value; equality `lsb == buf[0]` stays at two reads.
- `pmic_rtc_read_time_secs()`: `raw + offset_u32` in `uint32_t` arithmetic,
  wrapping modulo `2^32`.
- `pmic_rtc_read_time_tm()`: applies the wrapping offset then converts to
  Gregorian UTC fields.
- `pmic_rtc_compute_offset(raw_secs, target_secs)`: returns
  `target_secs - raw_secs` modulo `2^32` so `raw + offset == target`.
- `pmic_rtc_set_time_secs()` emits one callback per step in this exact order:
  1. `rmw(alarm_ctrl_addr, PMIC_RTC_ALARM_EN_MASK, 0x00, &old)` (captures old);
  2. `rmw(ctrl_addr, PMIC_RTC_ENABLE_MASK, 0x00, NULL)`;
  3. `write(write_addr, {0x00}, 1)`;
  4. `write(write_addr + 1, {sec_le[1], sec_le[2], sec_le[3]}, 3)`;
  5. `write(write_addr, {sec_le[0]}, 1)`;
  6. `rmw(ctrl_addr, PMIC_RTC_ENABLE_MASK, PMIC_RTC_ENABLE_MASK, NULL)`
     unconditionally (RTC is enabled even if it was disabled before);
  7. only if `old & PMIC_RTC_ALARM_EN_MASK` was non-zero:
     `rmw(alarm_ctrl_addr, PMIC_RTC_ALARM_EN_MASK, PMIC_RTC_ALARM_EN_MASK,
     NULL)`.

  Thus the alarm-enabled path is 7 callback calls and the alarm-disabled
  path is 6 calls. Any non-zero return aborts immediately without invoking
  any later step; mid-write failure is reported to the caller and not
  blindly retried or rolled back by this core. Steps 3..5 preserve the
  hardware rule of zero LSB first, upper three bytes next, real LSB last.

## Gregorian calendar contract

`pmic_rtc_tm_t` uses `year` as the full Gregorian year (for example `2026`),
`mon` as `1..12`, `mday` as `1..31`, `hour` `0..23`, `min` `0..59`,
`sec` `0..59`, and `wday` as `0 = Sunday .. 6 = Saturday`. This deliberately
differs from Linux `struct rtc_time`, where `tm_year` is offset by `1900`
(`tm_year = year - 1900`) and `tm_mon` is `0-based` (`0..11`). `wday` is an
output field: `pmic_rtc_tm_to_unix()` ignores its input value.

- Epoch: `1970-01-01 00:00:00` UTC is second `0`; `1970-01-01` is Thursday
  so `wday = 4`, computed as `(days_since_epoch + 4) % 7`.
- Supported range: `1970-01-01 00:00:00` through the `uint32_t` maximum
  `0xFFFFFFFF` = `2106-02-07 06:28:15` UTC (Sunday, `wday = 0`). Dates before
  `1970` (e.g. `1969`), invalid dates and dates whose seconds overflow
  `uint32_t` return `PMIC_RTC_ERR_DATE` without modifying the output.
- Leap years follow the Gregorian rule: divisible by 4, except centuries not
  divisible by 400 (so `2000` is leap, `2100` is not and `2100-02-29` is
  rejected, `2100-02-28` to `2100-03-01` is one day).
- `pmic_rtc_unix_to_tm()` accepts every `uint32_t` second from `0` to
  `0xffffffff` and always succeeds with valid fields; round trips
  `tm_to_unix(unix_to_tm(s)) == s` hold for the whole range.

## Verification

`tests/test_pmic_rtc.py` builds the core with
`-std=c11 -O2 -ffreestanding -fno-builtin -Wall -Wextra -Werror` and checks
`nm -u` has zero undefined symbols, no libc headers, UBSan clean and ASan
clean where the host allows ASan shadow mapping. It drives the C `--harness`
with an independent Python register-file model and `datetime`/`calendar`
oracle:

- exact read/write/rmw callback log tokens and final register bytes for
  enabled/disabled alarm paths and per-step injected errors;
- `board.toml [power]` address arithmetic equals the default config;
- more than 10000 randomized and boundary calendar comparisons plus negative
  dates (`2100-02-29`, `1969`, overflow);
- 9 real C source mutants that must still compile and must fail the C
  self-test (`PMIC-RTC-TEST-OK` on success) with a `FAIL` diagnostic.

Run `python3 -m unittest tests.test_pmic_rtc -v`.
