/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable PM8xxx RTC register transaction and Gregorian calendar core
 * (T-M2-24).
 *
 * Freestanding C11: only pmic_rtc.h is included and no runtime library
 * function is referenced, so a -ffreestanding -fno-builtin object has zero
 * undefined symbols. No globals, no allocation, no recursion.
 *
 * Register sequences follow pinned mainline Linux drivers/rtc/rtc-pm8xxx.c
 * (adc218676eef25575469234709c2d87185ca223a):
 *   - pm8xxx_rtc_read_raw :121-150;
 *   - __pm8xxx_rtc_set_time :179-235;
 *   - read_time offset addition :260-275;
 *   - pm8941_regs :429-437 and range_max U32_MAX :510.
 * Calendar month lengths and epoch follow drivers/rtc/lib.c:16,46-48,168-172.
 */
#include "pmic_rtc.h"

static bool rtc_is_leap(uint32_t year)
{
    return (year % 4u == 0u) && ((year % 100u != 0u) || (year % 400u == 0u));
}

static uint32_t rtc_days_in_month(uint32_t year, uint32_t mon)
{
    static const uint8_t days[12] = {
        31u, 28u, 31u, 30u, 31u, 30u,
        31u, 31u, 30u, 31u, 30u, 31u
    };

    if (mon == 2u && rtc_is_leap(year)) {
        return 29u;
    }
    return (uint32_t)days[mon - 1u];
}

static uint64_t rtc_days_before_year(uint32_t year)
{
    uint64_t y = (uint64_t)year - 1u;

    return 365u * y + y / 4u - y / 100u + y / 400u;
}

static int rtc_validate_regio(const pmic_rtc_cfg_t *cfg,
                              const pmic_rtc_regio_t *regio)
{
    if (cfg == (const pmic_rtc_cfg_t *)0 ||
        regio == (const pmic_rtc_regio_t *)0) {
        return PMIC_RTC_ERR_ARG;
    }
    if (regio->read == (int (*)(void *, uint32_t, uint8_t *, uint32_t))0 ||
        regio->write ==
            (int (*)(void *, uint32_t, const uint8_t *, uint32_t))0 ||
        regio->rmw ==
            (int (*)(void *, uint32_t, uint8_t, uint8_t, uint8_t *))0) {
        return PMIC_RTC_ERR_ARG;
    }
    return PMIC_RTC_OK;
}

void pmic_rtc_cfg_pm8150_default(pmic_rtc_cfg_t *cfg)
{
    if (cfg == (pmic_rtc_cfg_t *)0) {
        return;
    }
    /* pm8941_regs :429-437 crossed with boards/raphael/board.toml:395-421. */
    cfg->ctrl_addr = PMIC_RTC_PM8150_CTRL_ADDR;
    cfg->write_addr = PMIC_RTC_PM8150_WRITE_ADDR;
    cfg->read_addr = PMIC_RTC_PM8150_READ_ADDR;
    cfg->alarm_ctrl_addr = PMIC_RTC_PM8150_ALARM_CTRL_ADDR;
}

int pmic_rtc_read_raw(const pmic_rtc_cfg_t *cfg,
                      const pmic_rtc_regio_t *regio,
                      uint32_t *raw_secs_out)
{
    uint8_t buf[PMIC_RTC_TIME_BYTES];
    uint8_t lsb = 0u;
    uint32_t i;
    int rc;

    if (raw_secs_out == (uint32_t *)0) {
        return PMIC_RTC_ERR_ARG;
    }
    rc = rtc_validate_regio(cfg, regio);
    if (rc != PMIC_RTC_OK) {
        return rc;
    }

    /* 1. Four-byte bulk read from the read register (:128). */
    rc = regio->read(regio->user, cfg->read_addr, buf, PMIC_RTC_TIME_BYTES);
    if (rc != 0) {
        return rc;
    }
    /* 2. Single-byte LSB sample (:136). */
    rc = regio->read(regio->user, cfg->read_addr, &lsb, 1u);
    if (rc != 0) {
        return rc;
    }
    /* 3. Carry wrap detected: bulk sample was ahead of the later LSB sample,
     *    so re-read all four bytes and use that second bulk value (:140-141). */
    if (lsb < buf[0]) {
        rc = regio->read(regio->user, cfg->read_addr, buf,
                         PMIC_RTC_TIME_BYTES);
        if (rc != 0) {
            return rc;
        }
    }

    /* Little-endian 32-bit seconds (get_unaligned_le32, :147). */
    {
        uint32_t value = (uint32_t)buf[0];
        for (i = 1u; i < PMIC_RTC_TIME_BYTES; i++) {
            value |= (uint32_t)buf[i] << (8u * i);
        }
        *raw_secs_out = value;
    }
    return PMIC_RTC_OK;
}

int pmic_rtc_read_time_secs(const pmic_rtc_cfg_t *cfg,
                            const pmic_rtc_regio_t *regio,
                            uint32_t offset_u32,
                            uint32_t *unix_secs_out)
{
    uint32_t raw = 0u;
    int rc;

    if (unix_secs_out == (uint32_t *)0) {
        return PMIC_RTC_ERR_ARG;
    }
    rc = rtc_validate_regio(cfg, regio);
    if (rc != PMIC_RTC_OK) {
        return rc;
    }
    rc = pmic_rtc_read_raw(cfg, regio, &raw);
    if (rc != PMIC_RTC_OK) {
        return rc;
    }
    /* uint32 addition is defined modulo 2^32 (rtc-pm8xxx.c:270). */
    *unix_secs_out = raw + offset_u32;
    return PMIC_RTC_OK;
}

int pmic_rtc_read_time_tm(const pmic_rtc_cfg_t *cfg,
                          const pmic_rtc_regio_t *regio,
                          uint32_t offset_u32,
                          pmic_rtc_tm_t *out_tm)
{
    uint32_t secs = 0u;
    int rc;

    if (out_tm == (pmic_rtc_tm_t *)0) {
        return PMIC_RTC_ERR_ARG;
    }
    rc = rtc_validate_regio(cfg, regio);
    if (rc != PMIC_RTC_OK) {
        return rc;
    }
    rc = pmic_rtc_read_time_secs(cfg, regio, offset_u32, &secs);
    if (rc != PMIC_RTC_OK) {
        return rc;
    }
    return pmic_rtc_unix_to_tm(secs, out_tm);
}

int pmic_rtc_set_time_secs(const pmic_rtc_cfg_t *cfg,
                           const pmic_rtc_regio_t *regio,
                           uint32_t unix_secs)
{
    uint8_t sec_le[PMIC_RTC_TIME_BYTES];
    uint8_t old_alarm = 0u;
    const uint8_t zero = 0x00u;
    bool alarm_was_enabled;
    int rc;

    rc = rtc_validate_regio(cfg, regio);
    if (rc != PMIC_RTC_OK) {
        return rc;
    }

    sec_le[0] = (uint8_t)(unix_secs & 0xFFu);
    sec_le[1] = (uint8_t)((unix_secs >> 8) & 0xFFu);
    sec_le[2] = (uint8_t)((unix_secs >> 16) & 0xFFu);
    sec_le[3] = (uint8_t)((unix_secs >> 24) & 0xFFu);

    /* Step 1: clear alarm enable and remember whether it was set (:188-193). */
    rc = regio->rmw(regio->user, cfg->alarm_ctrl_addr,
                    (uint8_t)PMIC_RTC_ALARM_EN_MASK, 0x00u, &old_alarm);
    if (rc != 0) {
        return rc;
    }
    alarm_was_enabled =
        (old_alarm & (uint8_t)PMIC_RTC_ALARM_EN_MASK) != 0u;

    /* Step 2: disable the RTC counter (:195-197). */
    rc = regio->rmw(regio->user, cfg->ctrl_addr, (uint8_t)PMIC_RTC_ENABLE_MASK,
                    0x00u, (uint8_t *)0);
    if (rc != 0) {
        return rc;
    }

    /* Step 3: write LSB address with zero before touching upper bytes (:207-208). */
    rc = regio->write(regio->user, cfg->write_addr, &zero, 1u);
    if (rc != 0) {
        return rc;
    }

    /* Step 4: write bytes 1..3 in one 3-byte transaction at write+1 (:213). */
    rc = regio->write(regio->user, cfg->write_addr + 1u, &sec_le[1], 3u);
    if (rc != 0) {
        return rc;
    }

    /* Step 5: write the real LSB value last (:219). */
    rc = regio->write(regio->user, cfg->write_addr, &sec_le[0], 1u);
    if (rc != 0) {
        return rc;
    }

    /* Step 6a: always re-enable the RTC counter (:223-225). */
    rc = regio->rmw(regio->user, cfg->ctrl_addr, (uint8_t)PMIC_RTC_ENABLE_MASK,
                    (uint8_t)PMIC_RTC_ENABLE_MASK, (uint8_t *)0);
    if (rc != 0) {
        return rc;
    }

    /* Step 6b: restore alarm enable only when it was enabled before (:227-234). */
    if (alarm_was_enabled) {
        rc = regio->rmw(regio->user, cfg->alarm_ctrl_addr,
                        (uint8_t)PMIC_RTC_ALARM_EN_MASK,
                        (uint8_t)PMIC_RTC_ALARM_EN_MASK, (uint8_t *)0);
        if (rc != 0) {
            return rc;
        }
    }
    return PMIC_RTC_OK;
}

uint32_t pmic_rtc_compute_offset(uint32_t raw_secs, uint32_t target_secs)
{
    /* Unsigned subtraction is defined modulo 2^32 (rtc-pm8xxx.c:165). */
    return target_secs - raw_secs;
}

int pmic_rtc_tm_to_unix(const pmic_rtc_tm_t *tm, uint32_t *out_secs)
{
    static const uint16_t month_cum[12] = {
        0u, 31u, 59u, 90u, 120u, 151u,
        181u, 212u, 243u, 273u, 304u, 334u
    };
    uint64_t days;
    uint64_t secs;

    if (tm == (const pmic_rtc_tm_t *)0 || out_secs == (uint32_t *)0) {
        return PMIC_RTC_ERR_ARG;
    }
    if ((uint32_t)tm->year < PMIC_RTC_MIN_YEAR ||
        tm->mon < 1u || tm->mon > 12u ||
        tm->mday < 1u ||
        tm->mday > rtc_days_in_month((uint32_t)tm->year, (uint32_t)tm->mon) ||
        tm->hour > 23u || tm->min > 59u || tm->sec > 59u) {
        return PMIC_RTC_ERR_DATE;
    }

    days = rtc_days_before_year((uint32_t)tm->year) -
           rtc_days_before_year(PMIC_RTC_MIN_YEAR);
    days += (uint64_t)month_cum[tm->mon - 1u];
    if (tm->mon > 2u && rtc_is_leap((uint32_t)tm->year)) {
        days += 1u;
    }
    days += (uint64_t)(tm->mday - 1u);

    secs = days * 86400u + (uint64_t)tm->hour * 3600u +
           (uint64_t)tm->min * 60u + (uint64_t)tm->sec;
    if (secs > (uint64_t)PMIC_RTC_SECS_MAX) {
        return PMIC_RTC_ERR_DATE;
    }
    *out_secs = (uint32_t)secs;
    return PMIC_RTC_OK;
}

int pmic_rtc_unix_to_tm(uint32_t secs, pmic_rtc_tm_t *out_tm)
{
    uint32_t days;
    uint32_t rem;
    uint32_t year = PMIC_RTC_MIN_YEAR;
    uint32_t mon = 1u;
    uint32_t days_left;

    if (out_tm == (pmic_rtc_tm_t *)0) {
        return PMIC_RTC_ERR_ARG;
    }

    days = secs / 86400u;
    rem = secs % 86400u;

    days_left = days;
    for (;;) {
        uint32_t year_days = rtc_is_leap(year) ? 366u : 365u;

        if (days_left < year_days) {
            break;
        }
        days_left -= year_days;
        year++;
    }
    for (;;) {
        uint32_t mon_days = rtc_days_in_month(year, mon);

        if (days_left < mon_days) {
            break;
        }
        days_left -= mon_days;
        mon++;
    }

    out_tm->year = (uint16_t)year;
    out_tm->mon = (uint8_t)mon;
    out_tm->mday = (uint8_t)(days_left + 1u);
    out_tm->hour = (uint8_t)(rem / 3600u);
    out_tm->min = (uint8_t)((rem % 3600u) / 60u);
    out_tm->sec = (uint8_t)(rem % 60u);
    /* 1970-01-01 was Thursday: wday = 4 where 0 = Sunday. */
    out_tm->wday = (uint8_t)((days + 4u) % 7u);
    return PMIC_RTC_OK;
}
