/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable PM8150 / PM8xxx RTC time and register transaction core for
 * raphael-ios18 (T-M2-24).
 *
 * Pure C11, freestanding: no MMIO, no SPMI, no allocation, no libc calls.
 * Every PMIC register access is delegated to caller-supplied read/write/rmw
 * callbacks so the exact transaction order, little-endian byte layout and
 * error propagation can be verified on the host and reused by future XNU
 * getGMTTimeOfDay / IORTC glue.
 *
 * Hardware/protocol sources (pinned mainline Linux commit
 * adc218676eef25575469234709c2d87185ca223a):
 *   - drivers/rtc/rtc-pm8xxx.c:23-27
 *       PM8xxx_RTC_ENABLE = BIT(7) = 0x80,
 *       PM8xxx_RTC_ALARM_ENABLE = BIT(7) = 0x80,
 *       NUM_8_BIT_RTC_REGS = 4.
 *   - drivers/rtc/rtc-pm8xxx.c:121-150 pm8xxx_rtc_read_raw:
 *       4-byte bulk read from the read register, one single-byte LSB read,
 *       and a second 4-byte bulk read only when lsb < buf[0] (LSB wrapped
 *       between the bulk sample and the LSB sample); decode as LE32.
 *   - drivers/rtc/rtc-pm8xxx.c:179-235 __pm8xxx_rtc_set_time:
 *       disable alarm if needed, disable RTC, write byte 0 = 0x00, write
 *       bytes 1..3 in one 3-byte transaction at write+1, write real byte 0,
 *       re-enable RTC, then restore alarm only if it had been enabled.
 *   - drivers/rtc/rtc-pm8xxx.c:260-275 read_time returns raw + offset with
 *       uint32 modulo-2^32 arithmetic.
 *   - drivers/rtc/rtc-pm8xxx.c:400-406,472-510 probe enables RTC bit 7 and
 *       caps the counter at U32_MAX (0xFFFFFFFF).
 *   - drivers/rtc/rtc-pm8xxx.c:429-437 pm8941_regs absolute addresses:
 *       ctrl = 0x6046, write = 0x6040, read = 0x6048, alarm_ctrl = 0x6146
 *       (alarm_en = BIT(7) = 0x80); compatible "qcom,pm8941-rtc" (:452).
 *   - arch/arm64/boot/dts/qcom/pm8150.dtsi:121-125 rtc@6000 with
 *       compatible = "qcom,pm8941-rtc", reg = <0x6000>, <0x6100>,
 *       reg-names = "rtc", "alarm".
 *   - drivers/rtc/lib.c:16,46-48,168-172 month lengths and Unix epoch
 *       1970-01-01 00:00:00 UTC.
 *   - boards/raphael/board.toml:395-421 [power] rtc_* facts:
 *       rtc_reg 0x6000 + rtc_ctrl_offset 0x46 = 0x6046 (ctrl),
 *       rtc_reg 0x6000 + rtc_write_offset 0x40 = 0x6040 (write),
 *       rtc_reg 0x6000 + rtc_read_offset 0x48 = 0x6048 (read),
 *       rtc_alarm_reg 0x6100 + rtc_alarm_ctrl_offset 0x46 = 0x6146.
 *
 * Calendar contract: year is the full Gregorian year (e.g. 2026), mon is
 * 1..12 (unlike Linux struct rtc_time which uses tm_year - 1900 and a
 * 0-based tm_mon), mday 1..31, hour 0..23, min 0..59, sec 0..59. wday is
 * 0 = Sunday .. 6 = Saturday and is produced by pmic_rtc_unix_to_tm; the
 * wday field passed to pmic_rtc_tm_to_unix is ignored. Supported range is
 * 1970-01-01 00:00:00 UTC (0) through the uint32 maximum 0xFFFFFFFF
 * (2106-02-07 06:28:15 UTC).
 */
#ifndef RAPHAEL_PMIC_RTC_H
#define RAPHAEL_PMIC_RTC_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* PM8xxx RTC bit masks and register width (rtc-pm8xxx.c:23-27). */
#define PMIC_RTC_ENABLE_MASK 0x80u
#define PMIC_RTC_ALARM_EN_MASK 0x80u
#define PMIC_RTC_TIME_BYTES 4u

/* PM8150 absolute register addresses (pm8941_regs :429-437 and board.toml). */
#define PMIC_RTC_PM8150_CTRL_ADDR 0x6046u
#define PMIC_RTC_PM8150_WRITE_ADDR 0x6040u
#define PMIC_RTC_PM8150_READ_ADDR 0x6048u
#define PMIC_RTC_PM8150_ALARM_CTRL_ADDR 0x6146u

/* Sentinel-free calendar bounds: 1970-01-01 .. 2106-02-07 (u32 seconds). */
#define PMIC_RTC_MIN_YEAR 1970u
#define PMIC_RTC_SECS_MAX 0xFFFFFFFFu

enum pmic_rtc_status {
    PMIC_RTC_OK = 0,
    PMIC_RTC_ERR_ARG = -1,  /* NULL pointer or invalid callback/argument */
    PMIC_RTC_ERR_DATE = -2  /* invalid Gregorian date or u32 range overflow */
};

/* Caller-supplied register addresses; default is PM8150 (pm8941_regs). */
struct pmic_rtc_cfg {
    uint32_t ctrl_addr;
    uint32_t write_addr;
    uint32_t read_addr;
    uint32_t alarm_ctrl_addr;
};

typedef struct pmic_rtc_cfg pmic_rtc_cfg_t;

/*
 * PMIC register access callbacks. All return 0 on success and a non-zero
 * hardware/bus error code on failure; the core returns that code unchanged
 * and never retries implicitly.
 *   - read: copy len bytes starting at addr into buf.
 *   - write: write len bytes from buf starting at addr (len 1..3 in set_time).
 *   - rmw: atomically replace register bits:
 *         cur = (cur & ~mask) | (bits & mask);
 *     if old_val_out != NULL it receives the pre-modification byte.
 *     On failure the register must remain unmodified.
 */
struct pmic_rtc_regio {
    int (*read)(void *user, uint32_t addr, uint8_t *buf, uint32_t len);
    int (*write)(void *user, uint32_t addr, const uint8_t *buf, uint32_t len);
    int (*rmw)(void *user, uint32_t addr, uint8_t mask, uint8_t bits,
               uint8_t *old_val_out);
    void *user;
};

typedef struct pmic_rtc_regio pmic_rtc_regio_t;

/* Calendar date/time with full Gregorian year and 1-based month. */
struct pmic_rtc_tm {
    uint16_t year; /* full Gregorian year, 1970..2106 (output range) */
    uint8_t mon;   /* 1..12 */
    uint8_t mday;  /* 1..31 */
    uint8_t hour;  /* 0..23 */
    uint8_t min;   /* 0..59 */
    uint8_t sec;   /* 0..59 */
    uint8_t wday;  /* 0 = Sunday .. 6 = Saturday; output only */
};

typedef struct pmic_rtc_tm pmic_rtc_tm_t;

/* Fill cfg with the PM8150 absolute register addresses (NULL is ignored). */
void pmic_rtc_cfg_pm8150_default(pmic_rtc_cfg_t *cfg);

/*
 * Read raw RTC seconds with the rtc-pm8xxx.c:121-150 carry-safe sequence:
 *   1. read 4 bytes at cfg->read_addr (little-endian value);
 *   2. read 1 byte (LSB) at cfg->read_addr;
 *   3. only if lsb < buf[0], read 4 bytes at cfg->read_addr again and use
 *      the second bulk value.
 * Callback errors are returned unchanged immediately; *raw_secs_out is
 * untouched on error. *raw_secs_out is untouched when returning ERR_ARG.
 */
int pmic_rtc_read_raw(const pmic_rtc_cfg_t *cfg,
                      const pmic_rtc_regio_t *regio,
                      uint32_t *raw_secs_out);

/*
 * Read raw seconds then return unix_secs = raw + offset_u32 modulo 2^32
 * (rtc-pm8xxx.c:260-275 uses the same u32 wrapping addition). On error the
 * output is untouched.
 */
int pmic_rtc_read_time_secs(const pmic_rtc_cfg_t *cfg,
                            const pmic_rtc_regio_t *regio,
                            uint32_t offset_u32,
                            uint32_t *unix_secs_out);

/*
 * Read raw seconds, apply offset_u32 modulo 2^32 and convert the resulting
 * u32 seconds to Gregorian UTC fields (pmic_rtc_unix_to_tm). On error the
 * output is untouched.
 */
int pmic_rtc_read_time_tm(const pmic_rtc_cfg_t *cfg,
                          const pmic_rtc_regio_t *regio,
                          uint32_t offset_u32,
                          pmic_rtc_tm_t *out_tm);

/*
 * Write unix_secs to the RTC with the strict rtc-pm8xxx.c:179-235 sequence
 * (one callback call per step, stopping immediately on the first non-zero
 * return without calling later steps or retrying):
 *   1. rmw(alarm_ctrl_addr, ALARM_EN, 0x00, &old) -> remember old & 0x80;
 *   2. rmw(ctrl_addr, ENABLE, 0x00, NULL);
 *   3. write(write_addr, {0x00}, 1);
 *   4. write(write_addr + 1, sec_le[1..3], 3);
 *   5. write(write_addr, {sec_le[0]}, 1);
 *   6. rmw(ctrl_addr, ENABLE, ENABLE, NULL) unconditionally;
 *   7. if old & ALARM_EN was set, rmw(alarm_ctrl_addr, ALARM_EN, ALARM_EN,
 *      NULL); otherwise this step is omitted.
 * Returns PMIC_RTC_OK or the first callback error code unchanged.
 */
int pmic_rtc_set_time_secs(const pmic_rtc_cfg_t *cfg,
                           const pmic_rtc_regio_t *regio,
                           uint32_t unix_secs);

/* Unsigned modulo-2^32 offset: target_secs - raw_secs. */
uint32_t pmic_rtc_compute_offset(uint32_t raw_secs, uint32_t target_secs);

/*
 * Validate a Gregorian UTC date/time and convert it to Unix seconds since
 * 1970-01-01 00:00:00 UTC (u32, max 0xFFFFFFFF = 2106-02-07 06:28:15 UTC).
 * Invalid fields (including 2100-02-29, non-leap Feb 29, year < 1970 or
 * seconds overflowing uint32) return PMIC_RTC_ERR_DATE and leave *out_secs
 * untouched. tm->wday is ignored. NULL arguments return PMIC_RTC_ERR_ARG.
 */
int pmic_rtc_tm_to_unix(const pmic_rtc_tm_t *tm, uint32_t *out_secs);

/*
 * Convert any uint32 Unix seconds (0..0xFFFFFFFF) to Gregorian UTC fields
 * including wday = (days_since_epoch + 4) % 7 (1970-01-01 was a Thursday,
 * wday = 4; 0 = Sunday). Always succeeds for a non-NULL out_tm and returns
 * PMIC_RTC_OK; NULL out_tm returns PMIC_RTC_ERR_ARG.
 */
int pmic_rtc_unix_to_tm(uint32_t secs, pmic_rtc_tm_t *out_tm);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_PMIC_RTC_H */
