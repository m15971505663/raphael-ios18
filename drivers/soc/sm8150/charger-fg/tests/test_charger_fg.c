/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for drivers/soc/sm8150/charger-fg.
 *
 * Each check names the defect it catches:
 *   - wrong SMB5/FG register addresses, bases, offsets, bit positions or
 *     conversion/step constants in the board facts;
 *   - reading the wrong SMB5 status registers, ignoring status masks/bits,
 *     mis-decoding charge state, APSD charger type or ICL microamp values;
 *   - failing to propagate SMB5/FG read/write errors or modifying outputs on
 *     failure;
 *   - wrong minimal input-limit policy, accepting out-of-range/unaligned ICL
 *     requests or exceeding the board usb_icl_ua cap;
 *   - allowing writes to unauthorized SMB5 registers/masks, wrong RMW bit
 *     preservation or failing to skip unchanged writes;
 *   - mis-decoding FG status bits (including GEN4 vs GEN3 bit positions),
 *     accepting battery-missing/temp-unavailable status or wrong MSOC/VBATT/
 *     IBATT/temperature conversions, shadow retry counts or signed values.
 */
#include <stdio.h>
#include <string.h>

#include "sm8150_charger_fg.h"
#include "sm8150_charger_fg_facts.h"

#define MOCK_MAX_OPS 256

struct mock_op {
    bool write;
    uint8_t usid;
    uint16_t addr;
    size_t len;
    uint8_t data[4];
};

struct mock {
    uint8_t regs[0x10000];
    struct mock_op log[MOCK_MAX_OPS];
    size_t log_count;
    size_t read_seq;
    size_t write_seq;
    size_t fail_read_seq;
    size_t fail_write_seq;
    unsigned int script_mismatch_reads;
};

static struct mock mock;
static int failures;

static void check(int condition, const char *defect)
{
    if (!condition) {
        fprintf(stderr, "FAIL: %s\n", defect);
        failures++;
    }
}

static void mock_reset(void)
{
    memset(&mock, 0, sizeof(mock));
    memset(mock.regs, 0xA5, sizeof(mock.regs));
}

static void mock_clear_log(void)
{
    mock.log_count = 0u;
    mock.read_seq = 0u;
    mock.write_seq = 0u;
}

static int mock_read(void *ctx, uint8_t usid, uint16_t addr, uint8_t *buf,
                     size_t len)
{
    struct mock *m = (struct mock *)ctx;
    struct mock_op *op;
    size_t i;

    m->read_seq++;
    if (m->log_count >= MOCK_MAX_OPS) {
        return -1;
    }
    op = &m->log[m->log_count++];
    op->write = false;
    op->usid = usid;
    op->addr = addr;
    op->len = len;
    for (i = 0u; i < len && i < sizeof(op->data); i++) {
        op->data[i] = 0u;
    }
    if (m->fail_read_seq != 0u && m->read_seq == m->fail_read_seq) {
        return -1;
    }
    if (m->script_mismatch_reads > 0u && len == 2u && addr == 0x4009u) {
        buf[0] = 100u;
        buf[1] = 101u;
        m->script_mismatch_reads--;
        return 0;
    }
    for (i = 0u; i < len; i++) {
        buf[i] = m->regs[(uint16_t)(addr + i)];
    }
    return 0;
}

static int mock_write(void *ctx, uint8_t usid, uint16_t addr,
                      const uint8_t *buf, size_t len)
{
    struct mock *m = (struct mock *)ctx;
    struct mock_op *op;
    size_t i;

    m->write_seq++;
    if (m->log_count >= MOCK_MAX_OPS) {
        return -1;
    }
    op = &m->log[m->log_count++];
    op->write = true;
    op->usid = usid;
    op->addr = addr;
    op->len = len;
    for (i = 0u; i < len && i < sizeof(op->data); i++) {
        op->data[i] = buf[i];
    }
    if (m->fail_write_seq != 0u && m->write_seq == m->fail_write_seq) {
        return -1;
    }
    for (i = 0u; i < len; i++) {
        m->regs[(uint16_t)(addr + i)] = buf[i];
    }
    return 0;
}

static struct sm8150_charger_fg_backend mock_backend(void)
{
    struct sm8150_charger_fg_backend backend;

    backend.ctx = &mock;
    backend.read = mock_read;
    backend.write = mock_write;
    return backend;
}

static size_t log_reads(void)
{
    size_t i;
    size_t count = 0u;

    for (i = 0u; i < mock.log_count; i++) {
        if (!mock.log[i].write) {
            count++;
        }
    }
    return count;
}

static size_t log_writes(void)
{
    size_t i;
    size_t count = 0u;

    for (i = 0u; i < mock.log_count; i++) {
        if (mock.log[i].write) {
            count++;
        }
    }
    return count;
}

static const struct mock_op *log_nth_read(size_t index)
{
    size_t i;
    size_t seen = 0u;

    for (i = 0u; i < mock.log_count; i++) {
        if (!mock.log[i].write) {
            if (seen == index) {
                return &mock.log[i];
            }
            seen++;
        }
    }
    return NULL;
}

static const struct mock_op *log_nth_write(size_t index)
{
    size_t i;
    size_t seen = 0u;

    for (i = 0u; i < mock.log_count; i++) {
        if (mock.log[i].write) {
            if (seen == index) {
                return &mock.log[i];
            }
            seen++;
        }
    }
    return NULL;
}

static void expect_read(size_t index, uint16_t addr, size_t len)
{
    const struct mock_op *op = log_nth_read(index);

    check(op != NULL && op->usid == 2u && op->addr == addr &&
              op->len == len,
          "unexpected SPMI read address/USID/length in status sequence");
}

static void test_facts_constants(void)
{
    check(SM8150_CHARGER_FG_FACT_CHARGER_SPMI_USID == 2u,
          "PM8150B SPMI USID must be 2");
    check(SM8150_CHARGER_FG_FACT_SMB5_CHGR_BASE == 0x1000u &&
              SM8150_CHARGER_FG_FACT_SMB5_DCDC_BASE == 0x1100u &&
              SM8150_CHARGER_FG_FACT_SMB5_USBIN_BASE == 0x1300u,
          "SMB5 peripheral bases must match smb5-reg.h:18-21");
    check(SM8150_CHARGER_FG_FACT_SMB5_BATT_CHARGER_STATUS_MASK == 0x07u &&
              SM8150_CHARGER_FG_FACT_SMB5_APSD_RESULT_MASK == 0x7Fu,
          "SMB5 charger status/APSD masks must match smb5-reg.h:37,220");
    check(SM8150_CHARGER_FG_FACT_SMB5_USBIN_PLUGIN_RT_STS_BIT == 4u &&
              SM8150_CHARGER_FG_FACT_SMB5_POWER_PATH_USE_USBIN_BIT == 4u &&
              SM8150_CHARGER_FG_FACT_SMB5_POWER_PATH_VALID_INPUT_BIT == 0u,
          "SMB5 USBIN/power-path bit positions must match smb5-reg.h");
    check(SM8150_CHARGER_FG_FACT_SMB5_ICL_MIN_UA == 0u &&
              SM8150_CHARGER_FG_FACT_SMB5_ICL_MAX_UA == 5000000u &&
              SM8150_CHARGER_FG_FACT_SMB5_ICL_STEP_UA == 50000u &&
              SM8150_CHARGER_FG_FACT_USB_ICL_UA == 2800000u,
          "PM8150B ICL range/step and board usb-icl-ua cap must match pins");
    check(SM8150_CHARGER_FG_FACT_SMB5_SDP_100MA_UA == 100000u &&
              SM8150_CHARGER_FG_FACT_SMB5_SDP_UA == 500000u &&
              SM8150_CHARGER_FG_FACT_SMB5_CDP_UA == 1500000u &&
              SM8150_CHARGER_FG_FACT_SMB5_HVDCP2_UA == 1500000u &&
              SM8150_CHARGER_FG_FACT_SMB5_DCP_UA == 1600000u &&
              SM8150_CHARGER_FG_FACT_SMB5_HVDCP_UA == 2800000u,
          "SMB5 input policy constants must match pinned smb5-lib.h");
    check(SM8150_CHARGER_FG_FACT_FG_BATT_SOC_BASE == 0x4000u &&
              SM8150_CHARGER_FG_FACT_FG_BATT_INFO_BASE == 0x4100u &&
              SM8150_CHARGER_FG_FACT_FG_RRADC_BASE == 0x4200u &&
              SM8150_CHARGER_FG_FACT_FG_MEM_IF_BASE == 0x4300u,
          "FG gen4 child bases must match pm8150b.dtsi:389-442");
    check(SM8150_CHARGER_FG_FACT_FG_MONOTONIC_SOC_OFFSET == 0x09u &&
              SM8150_CHARGER_FG_FACT_FG_MONOTONIC_SOC_CP_OFFSET == 0x0Au &&
              SM8150_CHARGER_FG_FACT_FG_VBATT_LSB_OFFSET == 0xA0u &&
              SM8150_CHARGER_FG_FACT_FG_IBATT_LSB_OFFSET == 0xA2u &&
              SM8150_CHARGER_FG_FACT_FG_VBATT_CP_LSB_OFFSET == 0xA6u &&
              SM8150_CHARGER_FG_FACT_FG_IBATT_CP_LSB_OFFSET == 0xA8u,
          "FG gen4 SOC/voltage/current register offsets must match fg-reg.h");
    check(SM8150_CHARGER_FG_FACT_FG_GEN4_WDOG_EXP_BIT == 4u &&
              SM8150_CHARGER_FG_FACT_FG_GEN4_BT_ATTN_BIT == 5u &&
              SM8150_CHARGER_FG_FACT_FG_GEN4_VBT_LOW_BIT == 0u &&
              SM8150_CHARGER_FG_FACT_FG_RRADC_BT_MISS_BIT == 0u,
          "FG gen4 status bit positions must match fg-reg.h:104-110");
    check(SM8150_CHARGER_FG_FACT_FG_SHADOW_READ_MAX_TRIES == 5u &&
              SM8150_CHARGER_FG_FACT_FG_VBATT_UV_NUMR == 122070u &&
              SM8150_CHARGER_FG_FACT_FG_VBATT_UV_DENR == 1000u &&
              SM8150_CHARGER_FG_FACT_FG_IBATT_UA_NUMR == 488281u &&
              SM8150_CHARGER_FG_FACT_FG_IBATT_UA_DENR == 1000u &&
              SM8150_CHARGER_FG_FACT_FG_FULL_CAPACITY_PCT == 100u &&
              SM8150_CHARGER_FG_FACT_FG_FULL_SOC_RAW == 255u &&
              SM8150_CHARGER_FG_FACT_FG_BATT_TEMP_SIGN_INDEX == 9u &&
              SM8150_CHARGER_FG_FACT_FG_BATT_TEMP_DECI_NUMR == 100u &&
              SM8150_CHARGER_FG_FACT_FG_BATT_TEMP_DECI_DENR == 40u,
          "FG gen4 conversion/retry constants must match pinned sources");
}

static void test_charger_read_status(void)
{
    struct sm8150_charger_fg_backend backend = mock_backend();
    struct sm8150_charger_status status;
    struct sm8150_charger_status sentinel;
    enum sm8150_charger_fg_status rc;
    size_t i;

    mock_reset();
    mock.regs[0x1310u] = 0x10u; /* USBIN plugin bit 4. */
    mock.regs[0x110Bu] = 0x59u; /* suspend, use_usbin, use_dcin, valid. */
    mock.regs[0x1006u] = 0x03u; /* FULLON charge, high bits ignored. */
    mock.regs[0x1370u] = 0x38u; /* 56 * 50 mA = 2.8 A. */
    mock.regs[0x1106u] = 0x64u; /* 100 * 50 mA = 5 A. */
    mock.regs[0x1108u] = 0x20u; /* 32 * 50 mA = 1.6 A. */
    mock.regs[0x1307u] = 0x03u; /* done + QC charger. */
    mock.regs[0x1308u] = 0x48u; /* DCP | QC3. */
    rc = sm8150_charger_read_status(&backend, &status);
    check(rc == SM8150_CHARGER_FG_OK, "valid SMB5 status read must pass");
    check(status.usb_plugin, "USBIN_INT_RT_STS bit 4 must set usb_plugin");
    check(status.power_path_usb_suspend,
          "POWER_PATH_STATUS bit 6 must set usb suspend");
    check(status.power_path_use_usbin && status.power_path_use_dcin &&
              status.power_path_valid_input && status.usb_online,
          "POWER_PATH_STATUS bits must decode USBIN/DCIN/valid/online");
    check(status.charge_state == SM8150_CHARGER_STATE_FULLON,
          "BATTERY_CHARGER_STATUS_1 low 3 bits must decode charge state");
    check(status.icl_cfg_ua == 2800000u && status.icl_max_status_ua == 5000000u &&
              status.icl_settled_ua == 1600000u,
          "SMB5 ICL registers must convert raw*50000 uA");
    check(status.apsd_done && status.apsd_status == 0x03u &&
              status.apsd_result == 0x48u &&
              status.charger_type == SM8150_CHARGER_TYPE_HVDCP3,
          "APSD done + DCP|QC3 + QC bit must decode HVDCP3");
    check(log_reads() == 8u && log_writes() == 0u,
          "SMB5 status read must issue exactly 8 reads and no writes");
    expect_read(0u, 0x1310u, 1u);
    expect_read(1u, 0x110Bu, 1u);
    expect_read(2u, 0x1006u, 1u);
    expect_read(3u, 0x1370u, 1u);
    expect_read(4u, 0x1106u, 1u);
    expect_read(5u, 0x1108u, 1u);
    expect_read(6u, 0x1307u, 1u);
    expect_read(7u, 0x1308u, 1u);

    /* Mask and flag negatives. */
    mock_reset();
    mock.regs[0x1310u] = 0x00u;
    mock.regs[0x110Bu] = 0x11u; /* use_usbin + valid, no suspend/DCIN. */
    mock.regs[0x1006u] = 0x0Fu; /* 0x0f & 0x07 = DISABLE, not implicit cast. */
    mock.regs[0x1370u] = 0x00u;
    mock.regs[0x1106u] = 0x00u;
    mock.regs[0x1108u] = 0x00u;
    mock.regs[0x1307u] = 0x00u; /* APSD not done. */
    mock.regs[0x1308u] = 0x48u;
    rc = sm8150_charger_read_status(&backend, &status);
    check(rc == SM8150_CHARGER_FG_OK, "second valid status read must pass");
    check(!status.usb_plugin, "zero USBIN_INT_RT_STS must clear usb_plugin");
    check(!status.power_path_usb_suspend && !status.power_path_use_dcin,
          "cleared power-path bits must decode false");
    check(status.usb_online, "use_usbin+valid must report online");
    check(status.charge_state == SM8150_CHARGER_STATE_DISABLE,
          "status bits above the 3-bit mask must be ignored");
    check(status.icl_cfg_ua == 0u && status.icl_max_status_ua == 0u &&
              status.icl_settled_ua == 0u,
          "zero ICL raw must decode to 0 uA");
    check(!status.apsd_done &&
              status.charger_type == SM8150_CHARGER_TYPE_UNKNOWN,
          "APSD not done must decode UNKNOWN despite result bits");

    /* All charge states decode directly. */
    for (i = 0u; i < 8u; i++) {
        mock_reset();
        mock.regs[0x1006u] = (uint8_t)i;
        rc = sm8150_charger_read_status(&backend, &status);
        check(rc == SM8150_CHARGER_FG_OK && (size_t)status.charge_state == i,
              "BATTERY_CHARGER_STATUS_1 must decode all 8 states");
    }

    /* APSD table mapping. */
    {
        struct {
            uint8_t status;
            uint8_t result;
            enum sm8150_charger_type expected;
        } cases[] = {
            {0x01u, 0x01u, SM8150_CHARGER_TYPE_SDP},
            {0x01u, 0x04u, SM8150_CHARGER_TYPE_CDP},
            {0x01u, 0x08u, SM8150_CHARGER_TYPE_DCP},
            {0x01u, 0x02u, SM8150_CHARGER_TYPE_OCP},
            {0x01u, 0x10u, SM8150_CHARGER_TYPE_FLOAT},
            {0x01u, 0x28u, SM8150_CHARGER_TYPE_HVDCP2},
            {0x01u, 0x48u, SM8150_CHARGER_TYPE_HVDCP3},
            {0x03u, 0x08u, SM8150_CHARGER_TYPE_HVDCP2},
            {0x03u, 0x48u, SM8150_CHARGER_TYPE_HVDCP3},
            {0x01u, 0x7Fu, SM8150_CHARGER_TYPE_UNKNOWN},
            {0x00u, 0x48u, SM8150_CHARGER_TYPE_UNKNOWN},
        };
        for (i = 0u; i < sizeof(cases) / sizeof(cases[0]); i++) {
            mock_reset();
            mock.regs[0x1307u] = cases[i].status;
            mock.regs[0x1308u] = cases[i].result;
            rc = sm8150_charger_read_status(&backend, &status);
            check(rc == SM8150_CHARGER_FG_OK &&
                      status.charger_type == cases[i].expected,
                  "APSD status/result bits must map to the pinned charger type");
        }
    }

    /* Error propagation leaves status untouched. */
    for (i = 1u; i <= 8u; i++) {
        mock_reset();
        mock.fail_read_seq = i;
        memset(&status, 0x5A, sizeof(status));
        sentinel = status;
        rc = sm8150_charger_read_status(&backend, &status);
        check(rc == SM8150_CHARGER_FG_ERR_TRANSPORT,
              "SMB5 read failure must propagate as TRANSPORT");
        check(memcmp(&status, &sentinel, sizeof(status)) == 0,
              "SMB5 read failure must leave status untouched");
        check(log_writes() == 0u, "SMB5 read failure must not write");
    }

    check(sm8150_charger_read_status(NULL, &status) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT,
          "NULL backend must be rejected by SMB5 status read");
    check(sm8150_charger_read_status(&backend, NULL) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT,
          "NULL status output must be rejected by SMB5 status read");
    backend.read = NULL;
    check(sm8150_charger_read_status(&backend, &status) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT,
          "NULL read callback must be rejected by SMB5 status read");
}

static void test_charger_policy(void)
{
    struct sm8150_charger_status status;
    uint32_t icl = 0xDEADBEEFu;
    enum sm8150_charger_fg_status rc;
    struct {
        enum sm8150_charger_type type;
        uint32_t expected;
    } cases[] = {
        {SM8150_CHARGER_TYPE_UNKNOWN, 100000u},
        {SM8150_CHARGER_TYPE_SDP, 500000u},
        {SM8150_CHARGER_TYPE_CDP, 1500000u},
        {SM8150_CHARGER_TYPE_DCP, 1600000u},
        {SM8150_CHARGER_TYPE_OCP, 1600000u},
        {SM8150_CHARGER_TYPE_FLOAT, 100000u},
        {SM8150_CHARGER_TYPE_HVDCP2, 1500000u},
        {SM8150_CHARGER_TYPE_HVDCP3, 2800000u},
    };
    size_t i;

    memset(&status, 0, sizeof(status));
    for (i = 0u; i < sizeof(cases) / sizeof(cases[0]); i++) {
        status.charger_type = cases[i].type;
        icl = 0u;
        rc = sm8150_charger_policy_input_limit(&status, &icl);
        check(rc == SM8150_CHARGER_FG_OK && icl == cases[i].expected,
              "charger type must map to pinned minimal input limit");
    }
    status.charger_type = (enum sm8150_charger_type)99;
    icl = 0x12345678u;
    check(sm8150_charger_policy_input_limit(&status, &icl) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT &&
              icl == 0x12345678u,
          "unknown charger type must be rejected without changing output");
    check(sm8150_charger_policy_input_limit(NULL, &icl) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT,
          "NULL status must be rejected by input policy");
    check(sm8150_charger_policy_input_limit(&status, NULL) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT,
          "NULL ICL output must be rejected by input policy");
}

static void test_charger_writes(void)
{
    struct sm8150_charger_fg_backend backend = mock_backend();
    const struct mock_op *op;
    enum sm8150_charger_fg_status rc;

    mock_reset();
    rc = sm8150_charger_set_input_limit(&backend, 2800000u);
    check(rc == SM8150_CHARGER_FG_OK && log_writes() == 1u &&
              log_reads() == 0u,
          "2.8 A input limit must issue one direct ICL config write");
    op = log_nth_write(0u);
    check(op != NULL && op->usid == 2u && op->addr == 0x1370u &&
              op->len == 1u && op->data[0] == 0x38u,
          "ICL config write must target 0x1370 with raw 56");
    check(mock.regs[0x1370u] == 0x38u, "ICL config register must update");

    mock_clear_log();
    rc = sm8150_charger_set_input_limit(&backend, 0u);
    op = log_nth_write(0u);
    check(rc == SM8150_CHARGER_FG_OK && log_writes() == 1u &&
              op != NULL && op->addr == 0x1370u && op->data[0] == 0u,
          "0 uA input limit must write raw 0 at 0x1370");

    mock_clear_log();
    rc = sm8150_charger_set_input_limit(&backend, 100000u);
    op = log_nth_write(0u);
    check(rc == SM8150_CHARGER_FG_OK && log_writes() == 1u &&
              op != NULL && op->addr == 0x1370u && op->data[0] == 2u,
          "100 mA input limit must write raw 2 at 0x1370");

    mock_clear_log();
    check(sm8150_charger_set_input_limit(&backend, 2800001u) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT &&
              log_writes() == 0u,
          "unaligned ICL request must be rejected without writing");
    check(sm8150_charger_set_input_limit(&backend, 5000001u) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT &&
              log_writes() == 0u,
          "ICL above hardware max must be rejected without writing");
    check(sm8150_charger_set_input_limit(&backend, 3000000u) ==
              SM8150_CHARGER_FG_ERR_LIMIT &&
              log_writes() == 0u,
          "ICL above board usb_icl_ua cap must return LIMIT without writing");
    check(sm8150_charger_set_input_limit(&backend, 0xFFFFFFFFu) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT &&
              log_writes() == 0u,
          "huge ICL request must be rejected without writing");
    check(sm8150_charger_set_input_limit(NULL, 1000000u) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT,
          "NULL backend must be rejected by input limit setter");
    backend.write = NULL;
    check(sm8150_charger_set_input_limit(&backend, 1000000u) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT,
          "NULL write callback must be rejected by input limit setter");
    backend = mock_backend();
    mock_clear_log();
    mock.fail_write_seq = 1u;
    check(sm8150_charger_set_input_limit(&backend, 1000000u) ==
              SM8150_CHARGER_FG_ERR_TRANSPORT,
          "ICL write failure must propagate as TRANSPORT");

    /* Suspended input RMW preserves other bits and skips unchanged writes. */
    mock_reset();
    backend = mock_backend();
    mock.regs[0x1340u] = 0x02u;
    rc = sm8150_charger_set_input_suspend(&backend, true);
    check(rc == SM8150_CHARGER_FG_OK && log_reads() == 1u &&
              log_writes() == 1u,
          "suspend must perform one RMW read and one write");
    expect_read(0u, 0x1340u, 1u);
    op = log_nth_write(0u);
    check(op != NULL && op->addr == 0x1340u && op->len == 1u &&
              op->data[0] == 0x03u && mock.regs[0x1340u] == 0x03u,
          "suspend RMW must set bit 0 and preserve other bits");
    mock_clear_log();
    rc = sm8150_charger_set_input_suspend(&backend, false);
    op = log_nth_write(0u);
    check(rc == SM8150_CHARGER_FG_OK && log_writes() == 1u &&
              op != NULL && op->addr == 0x1340u && op->data[0] == 0x02u,
          "resume RMW must clear bit 0 and preserve other bits");
    mock_clear_log();
    rc = sm8150_charger_set_input_suspend(&backend, false);
    check(rc == SM8150_CHARGER_FG_OK && log_reads() == 1u &&
              log_writes() == 0u,
          "unchanged suspend bit must skip the write");

    /* Charging enable RMW. */
    mock_reset();
    backend = mock_backend();
    mock.regs[0x1042u] = 0x00u;
    rc = sm8150_charger_set_charging_enable(&backend, true);
    op = log_nth_write(0u);
    check(rc == SM8150_CHARGER_FG_OK && log_reads() == 1u &&
              log_writes() == 1u && op != NULL && op->addr == 0x1042u &&
              op->data[0] == 0x01u,
          "charging enable must set CHARGING_ENABLE_CMD bit 0");
    mock_clear_log();
    rc = sm8150_charger_set_charging_enable(&backend, false);
    op = log_nth_write(0u);
    check(rc == SM8150_CHARGER_FG_OK && log_writes() == 1u &&
              op != NULL && op->addr == 0x1042u && op->data[0] == 0x00u,
          "charging disable must clear CHARGING_ENABLE_CMD bit 0");
    mock_clear_log();
    rc = sm8150_charger_set_charging_enable(&backend, false);
    check(rc == SM8150_CHARGER_FG_OK && log_reads() == 1u &&
              log_writes() == 0u,
          "unchanged charging enable bit must skip the write");
    mock_clear_log();
    mock.fail_read_seq = 1u;
    check(sm8150_charger_set_charging_enable(&backend, true) ==
              SM8150_CHARGER_FG_ERR_TRANSPORT,
          "RMW read failure must propagate as TRANSPORT");
    mock.fail_read_seq = 0u;
    mock_clear_log();
    mock.fail_write_seq = 1u;
    check(sm8150_charger_set_charging_enable(&backend, true) ==
              SM8150_CHARGER_FG_ERR_TRANSPORT,
          "RMW write failure must propagate as TRANSPORT");
    mock.fail_write_seq = 0u;
    mock_clear_log();

    /* Unauthorized registers/masks are rejected without backend access. */
    mock_reset();
    backend = mock_backend();
    mock.regs[0x1042u] = 0x00u;
    rc = sm8150_charger_write_masked(&backend, 0x1006u, 0xFFu, 0x00u);
    check(rc == SM8150_CHARGER_FG_ERR_NOT_ALLOWED && log_reads() == 0u &&
              log_writes() == 0u,
          "status register write must be rejected without backend access");
    rc = sm8150_charger_write_masked(&backend, 0x1370u, 0xFFu, 0x00u);
    check(rc == SM8150_CHARGER_FG_ERR_NOT_ALLOWED && log_reads() == 0u &&
              log_writes() == 0u,
          "ICL config must only be written via validated input limit setter");
    rc = sm8150_charger_write_masked(&backend, 0x1340u, 0x03u, 0x01u);
    check(rc == SM8150_CHARGER_FG_ERR_NOT_ALLOWED && log_reads() == 0u &&
              log_writes() == 0u,
          "mismatched suspend mask must be rejected without backend access");
    rc = sm8150_charger_write_masked(&backend, 0x1042u, 0x01u, 0x02u);
    check(rc == SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT &&
              log_reads() == 0u && log_writes() == 0u,
          "value bits outside mask must be rejected without backend access");
    rc = sm8150_charger_write_masked(&backend, 0x1042u, 0x00u, 0x00u);
    check(rc == SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT &&
              log_reads() == 0u && log_writes() == 0u,
          "zero mask must be rejected without backend access");
    rc = sm8150_charger_write_masked(&backend, 0x1042u, 0x01u, 0x01u);
    check(rc == SM8150_CHARGER_FG_OK && log_reads() == 1u &&
              log_writes() == 1u,
          "whitelisted charging enable masked write must pass");
    check(sm8150_charger_write_masked(NULL, 0x1042u, 0x01u, 0x01u) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT,
          "NULL backend must be rejected by masked write");
    backend.read = NULL;
    check(sm8150_charger_write_masked(&backend, 0x1042u, 0x01u, 0x01u) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT,
          "NULL read callback must be rejected by masked write");
    backend = mock_backend();
    backend.write = NULL;
    check(sm8150_charger_write_masked(&backend, 0x1042u, 0x01u, 0x01u) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT,
          "NULL write callback must be rejected by masked write");
    check(sm8150_charger_set_input_suspend(NULL, true) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT,
          "NULL backend must be rejected by suspend setter");
    check(sm8150_charger_set_charging_enable(NULL, true) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT,
          "NULL backend must be rejected by charging enable setter");
}

static void test_fg_status(void)
{
    struct sm8150_charger_fg_backend backend = mock_backend();
    struct sm8150_fg_status status;
    struct sm8150_fg_status saved;
    enum sm8150_charger_fg_status rc;
    size_t i;

    mock_reset();
    mock.regs[0x4010u] = 0x22u; /* soc_ready bit1 + msoc_empty bit5. */
    mock.regs[0x4106u] = 0xF3u; /* all six temp status bits. */
    mock.regs[0x4107u] = 0x17u; /* rem_latch + 3 missing bits. */
    mock.regs[0x4109u] = 0x81u; /* wd_reset + crg_trm. */
    mock.regs[0x4110u] = 0x3Fu; /* all six GEN4 irq bits. */
    mock.regs[0x4210u] = 0x01u; /* battery missing. */
    rc = sm8150_fg_read_status(&backend, &status);
    check(rc == SM8150_CHARGER_FG_OK && log_reads() == 6u &&
              log_writes() == 0u,
          "FG status must read exactly six registers and no writes");
    expect_read(0u, 0x4010u, 1u);
    expect_read(1u, 0x4106u, 1u);
    expect_read(2u, 0x4107u, 1u);
    expect_read(3u, 0x4109u, 1u);
    expect_read(4u, 0x4110u, 1u);
    expect_read(5u, 0x4210u, 1u);
    check(status.soc_ready && status.msoc_empty,
          "BATT_SOC_INT_RT_STS bits 1/5 must decode ready/empty");
    check(status.temp_too_hot && status.temp_hot && status.temp_cold &&
              status.temp_too_cold && status.temp_delta &&
              status.temp_available,
          "BATT_INFO_BATT_TEMP_STS bits must decode all JEITA/availability flags");
    check(status.batt_rem_latch && status.batt_missing_hw &&
              status.batt_missing_alg && status.batt_missing_cmp,
          "BATT_INFO_SYS_BATT bits must decode latch/missing flags");
    check(status.fg_wd_reset && status.fg_crg_trm,
          "BATT_INFO_FG_STS bits must decode watchdog/termination flags");
    check(status.bt_attn && status.wdog_expired && status.esr_delta &&
              status.esr_pulse_pre && status.vbt_prd_delta && status.vbt_low,
          "BATT_INFO_INT_RT_STS GEN4 bits 0..5 must decode all IRQ flags");
    check(status.battery_missing,
          "ADC_RR_INT_RT_STS bit 0 must decode battery_missing");
    check(sm8150_fg_validate_status(&status) ==
              SM8150_CHARGER_FG_ERR_BATTERY_MISSING,
          "battery missing status must fail validation");

    /* GEN4 watchdog-expired is bit 4, not GEN3 bit 5. */
    mock_reset();
    mock.regs[0x4110u] = 0x10u;
    rc = sm8150_fg_read_status(&backend, &status);
    check(rc == SM8150_CHARGER_FG_OK && status.wdog_expired &&
              !status.bt_attn && !status.esr_delta,
          "GEN4 WDOG_EXP must decode from bit 4");

    /* Validation branches. */
    memset(&status, 0, sizeof(status));
    status.temp_available = true;
    check(sm8150_fg_validate_status(&status) == SM8150_CHARGER_FG_OK,
          "non-missing status with temp available must validate");
    status.battery_missing = true;
    check(sm8150_fg_validate_status(&status) ==
              SM8150_CHARGER_FG_ERR_BATTERY_MISSING,
          "ADC_RR battery_missing flag must fail validation");
    memset(&status, 0, sizeof(status));
    status.temp_available = true;
    status.batt_missing_hw = true;
    check(sm8150_fg_validate_status(&status) ==
              SM8150_CHARGER_FG_ERR_BATTERY_MISSING,
          "SYS_BATT missing_hw flag must fail validation");
    memset(&status, 0, sizeof(status));
    status.temp_available = true;
    status.batt_missing_alg = true;
    check(sm8150_fg_validate_status(&status) ==
              SM8150_CHARGER_FG_ERR_BATTERY_MISSING,
          "SYS_BATT missing_alg flag must fail validation");
    memset(&status, 0, sizeof(status));
    status.temp_available = true;
    status.batt_missing_cmp = true;
    check(sm8150_fg_validate_status(&status) ==
              SM8150_CHARGER_FG_ERR_BATTERY_MISSING,
          "SYS_BATT missing_cmp flag must fail validation");
    memset(&status, 0, sizeof(status));
    status.temp_available = false;
    check(sm8150_fg_validate_status(&status) ==
              SM8150_CHARGER_FG_ERR_TEMP_UNAVAILABLE,
          "missing temp_available must fail validation");
    memset(&status, 0, sizeof(status));
    status.temp_available = true;
    status.temp_hot = true;
    status.temp_too_hot = true;
    status.temp_cold = true;
    status.temp_too_cold = true;
    check(sm8150_fg_validate_status(&status) == SM8150_CHARGER_FG_OK,
          "JEITA hot/cold flags alone are status, not validation errors");
    check(sm8150_fg_validate_status(NULL) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT,
          "NULL FG status must be rejected by validation");

    for (i = 1u; i <= 6u; i++) {
        mock_reset();
        mock.fail_read_seq = i;
        memset(&status, 0x5A, sizeof(status));
        saved = status;
        rc = sm8150_fg_read_status(&backend, &status);
        check(rc == SM8150_CHARGER_FG_ERR_TRANSPORT,
              "FG status read failure must propagate as TRANSPORT");
        check(memcmp(&status, &saved, sizeof(status)) == 0,
              "FG status read failure must leave output untouched");
    }
    check(sm8150_fg_read_status(NULL, &status) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT,
          "NULL backend must be rejected by FG status read");
    check(sm8150_fg_read_status(&backend, NULL) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT,
          "NULL FG status output must be rejected");
    backend.read = NULL;
    check(sm8150_fg_read_status(&backend, &status) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT,
          "NULL read callback must be rejected by FG status read");
}

static void test_fg_msoc(void)
{
    struct sm8150_charger_fg_backend backend = mock_backend();
    uint8_t percent = 0x5Au;
    uint8_t raw = 0x5Au;
    uint8_t saved_percent;
    uint8_t saved_raw;
    enum sm8150_charger_fg_status rc;
    size_t i;
    struct {
        uint8_t raw;
        uint8_t percent;
    } cases[] = {
        {0u, 0u}, {1u, 1u}, {2u, 1u}, {127u, 50u},
        {128u, 50u}, {254u, 99u}, {255u, 100u},
    };

    for (i = 0u; i < sizeof(cases) / sizeof(cases[0]); i++) {
        mock_reset();
        backend = mock_backend();
        mock.regs[0x4009u] = cases[i].raw;
        mock.regs[0x400Au] = cases[i].raw;
        rc = sm8150_fg_read_msoc(&backend, &percent, &raw);
        check(rc == SM8150_CHARGER_FG_OK && percent == cases[i].percent &&
                  raw == cases[i].raw,
              "FG MSOC raw 0..255 must scale to pinned 0..100 percent");
        check(log_reads() == 1u && log_writes() == 0u,
              "FG MSOC read must be a single 2-byte read and no write");
        expect_read(0u, 0x4009u, 2u);
    }

    /* Shadow mismatch retries exactly max_tries times then fails. */
    mock_reset();
    backend = mock_backend();
    mock.regs[0x4009u] = 128u;
    mock.regs[0x400Au] = 128u;
    mock.script_mismatch_reads = 5u;
    percent = 0x33u;
    raw = 0x44u;
    saved_percent = percent;
    saved_raw = raw;
    rc = sm8150_fg_read_msoc(&backend, &percent, &raw);
    check(rc == SM8150_CHARGER_FG_ERR_SHADOW_MISMATCH &&
              percent == saved_percent && raw == saved_raw,
          "FG MSOC persistent shadow mismatch must fail untouched");
    check(log_reads() == 5u && log_writes() == 0u,
          "FG MSOC shadow mismatch must read exactly five times");
    for (i = 0u; i < 5u; i++) {
        expect_read(i, 0x4009u, 2u);
    }

    /* Matching on the fifth attempt succeeds. */
    mock_reset();
    backend = mock_backend();
    mock.regs[0x4009u] = 128u;
    mock.regs[0x400Au] = 128u;
    mock.script_mismatch_reads = 4u;
    rc = sm8150_fg_read_msoc(&backend, &percent, &raw);
    check(rc == SM8150_CHARGER_FG_OK && percent == 50u && raw == 128u &&
              log_reads() == 5u,
          "FG MSOC shadow match on fifth attempt must succeed");

    mock_reset();
    backend = mock_backend();
    mock.fail_read_seq = 1u;
    percent = 0x33u;
    raw = 0x44u;
    rc = sm8150_fg_read_msoc(&backend, &percent, &raw);
    check(rc == SM8150_CHARGER_FG_ERR_TRANSPORT && percent == 0x33u &&
              raw == 0x44u,
          "FG MSOC transport error must propagate untouched");

    check(sm8150_fg_read_msoc(NULL, &percent, &raw) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT,
          "NULL backend must be rejected by FG MSOC read");
    check(sm8150_fg_read_msoc(&backend, NULL, &raw) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT,
          "NULL percent output must be rejected by FG MSOC read");
    check(sm8150_fg_read_msoc(&backend, &percent, NULL) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT,
          "NULL raw output must be rejected by FG MSOC read");
    backend.read = NULL;
    check(sm8150_fg_read_msoc(&backend, &percent, &raw) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT,
          "NULL read callback must be rejected by FG MSOC read");
}

static void set_shadow_pair(uint16_t addr, uint16_t value)
{
    mock.regs[addr] = (uint8_t)(value & 0xFFu);
    mock.regs[(uint16_t)(addr + 1u)] = (uint8_t)(value >> 8);
}

static void test_fg_voltage_current(void)
{
    struct sm8150_charger_fg_backend backend = mock_backend();
    uint32_t uv = 0xDEADBEEFu;
    int32_t ua = 0x12345678;
    enum sm8150_charger_fg_status rc;
    size_t i;

    mock_reset();
    set_shadow_pair(0x41A0u, 1000u);
    set_shadow_pair(0x41A6u, 1000u);
    rc = sm8150_fg_read_voltage(&backend, &uv);
    check(rc == SM8150_CHARGER_FG_OK && uv == 122070u,
          "FG VBATT raw 1000 must convert to 122070 uV");
    check(log_reads() == 2u && log_writes() == 0u,
          "FG VBATT read must issue two 2-byte reads and no writes");
    expect_read(0u, 0x41A0u, 2u);
    expect_read(1u, 0x41A6u, 2u);

    mock_clear_log();
    set_shadow_pair(0x41A0u, 0xFFFFu);
    set_shadow_pair(0x41A6u, 0xFFFFu);
    rc = sm8150_fg_read_voltage(&backend, &uv);
    check(rc == SM8150_CHARGER_FG_OK && uv == 7999857u,
          "FG VBATT full-scale conversion must use 122070/1000");

    mock_reset();
    backend = mock_backend();
    set_shadow_pair(0x41A0u, 1000u);
    set_shadow_pair(0x41A6u, 1001u);
    uv = 0x11111111u;
    rc = sm8150_fg_read_voltage(&backend, &uv);
    check(rc == SM8150_CHARGER_FG_ERR_SHADOW_MISMATCH &&
              uv == 0x11111111u && log_reads() == 10u &&
              log_writes() == 0u,
          "FG VBATT shadow mismatch must retry five read pairs and fail");
    for (i = 0u; i < 5u; i++) {
        expect_read(i * 2u, 0x41A0u, 2u);
        expect_read(i * 2u + 1u, 0x41A6u, 2u);
    }
    mock_reset();
    backend = mock_backend();
    set_shadow_pair(0x41A0u, 1000u);
    set_shadow_pair(0x41A6u, 1000u);
    mock.fail_read_seq = 2u;
    uv = 0x11111111u;
    rc = sm8150_fg_read_voltage(&backend, &uv);
    check(rc == SM8150_CHARGER_FG_ERR_TRANSPORT && uv == 0x11111111u,
          "FG VBATT transport error must propagate untouched");
    check(sm8150_fg_read_voltage(NULL, &uv) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT,
          "NULL backend must be rejected by FG voltage read");
    check(sm8150_fg_read_voltage(&backend, NULL) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT,
          "NULL voltage output must be rejected");
    backend.read = NULL;
    check(sm8150_fg_read_voltage(&backend, &uv) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT,
          "NULL read callback must be rejected by FG voltage read");

    mock_reset();
    backend = mock_backend();
    set_shadow_pair(0x41A2u, 256u);
    set_shadow_pair(0x41A8u, 256u);
    rc = sm8150_fg_read_current(&backend, &ua);
    check(rc == SM8150_CHARGER_FG_OK && ua == 124999,
          "FG IBATT raw 256 must convert to 124999 uA");
    check(log_reads() == 2u && log_writes() == 0u,
          "FG IBATT read must issue two 2-byte reads and no writes");
    expect_read(0u, 0x41A2u, 2u);
    expect_read(1u, 0x41A8u, 2u);

    mock_clear_log();
    set_shadow_pair(0x41A2u, 0xFFFEu);
    set_shadow_pair(0x41A8u, 0xFFFEu);
    rc = sm8150_fg_read_current(&backend, &ua);
    check(rc == SM8150_CHARGER_FG_OK && ua == -976,
          "FG IBATT negative raw -2 must sign-extend and convert to -976 uA");
    mock_clear_log();
    set_shadow_pair(0x41A2u, 0x8000u);
    set_shadow_pair(0x41A8u, 0x8000u);
    rc = sm8150_fg_read_current(&backend, &ua);
    check(rc == SM8150_CHARGER_FG_OK && ua == -15999991,
          "FG IBATT minimum raw must sign-extend to -15999991 uA");
    mock_clear_log();
    set_shadow_pair(0x41A2u, 0x7FFFu);
    set_shadow_pair(0x41A8u, 0x7FFFu);
    rc = sm8150_fg_read_current(&backend, &ua);
    check(rc == SM8150_CHARGER_FG_OK && ua == 15999503,
          "FG IBATT maximum raw must convert to 15999503 uA");

    mock_reset();
    backend = mock_backend();
    set_shadow_pair(0x41A2u, 256u);
    set_shadow_pair(0x41A8u, 257u);
    ua = 0x12345678;
    rc = sm8150_fg_read_current(&backend, &ua);
    check(rc == SM8150_CHARGER_FG_ERR_SHADOW_MISMATCH &&
              ua == 0x12345678 && log_reads() == 10u &&
              log_writes() == 0u,
          "FG IBATT shadow mismatch must retry five read pairs and fail");
    for (i = 0u; i < 5u; i++) {
        expect_read(i * 2u, 0x41A2u, 2u);
        expect_read(i * 2u + 1u, 0x41A8u, 2u);
    }
    mock_reset();
    backend = mock_backend();
    set_shadow_pair(0x41A2u, 256u);
    set_shadow_pair(0x41A8u, 256u);
    mock.fail_read_seq = 2u;
    ua = 0x12345678;
    rc = sm8150_fg_read_current(&backend, &ua);
    check(rc == SM8150_CHARGER_FG_ERR_TRANSPORT && ua == 0x12345678,
          "FG IBATT transport error must propagate untouched");
    check(sm8150_fg_read_current(NULL, &ua) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT,
          "NULL backend must be rejected by FG current read");
    check(sm8150_fg_read_current(&backend, NULL) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT,
          "NULL current output must be rejected");
    backend.read = NULL;
    check(sm8150_fg_read_current(&backend, &ua) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT,
          "NULL read callback must be rejected by FG current read");
}

static void test_fg_temperature(void)
{
    int32_t temp = 0;
    struct {
        uint16_t raw;
        int32_t expected;
    } cases[] = {
        {0x0000u, 0},    {0x0028u, 100},  {0x03FCu, -10},
        {0xFFFFu, -2},   {0x0200u, -1280}, {0x01FFu, 1277},
        {0x8000u, 0},    {0x0014u, 50},   {0x03FFu, -2},
    };
    size_t i;

    for (i = 0u; i < sizeof(cases) / sizeof(cases[0]); i++) {
        temp = 0x12345678;
        check(sm8150_fg_decode_batt_temp(cases[i].raw, &temp) ==
                      SM8150_CHARGER_FG_OK &&
                  temp == cases[i].expected,
              "FG battery temp raw must sign-extend 10 bits and use *100/40");
    }
    check(sm8150_fg_decode_batt_temp(0u, NULL) ==
              SM8150_CHARGER_FG_ERR_INVALID_ARGUMENT,
          "NULL temperature output must be rejected");
}

int main(void)
{
    test_facts_constants();
    test_charger_read_status();
    test_charger_policy();
    test_charger_writes();
    test_fg_status();
    test_fg_msoc();
    test_fg_voltage_current();
    test_fg_temperature();

    if (failures != 0) {
        fprintf(stderr, "sm8150_charger_fg_host: %d failure(s)\n", failures);
        return 1;
    }
    printf("sm8150_charger_fg_host: all checks passed\n");
    return 0;
}
