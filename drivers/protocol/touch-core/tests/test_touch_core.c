/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for drivers/protocol/touch-core.
 *
 * Each check names the defect it catches:
 *   - accepting invalid board bus/pin/timing facts, out-of-range panel limits,
 *     duplicate GPIO assignments or unsupported I2C clock/pin strength;
 *   - accepting wrong config length (not 784), broken header/bag checksums,
 *     bag overflow, unconsumed trailing bytes or bad bag count;
 *   - accepting cfg-bin length/checksum/package mismatches, non-normandy
 *     packages, invalid package headers or inner config checksum errors;
 *   - accepting version layout bounds/checksum errors or unmasked sensor id;
 *   - accepting non-touch event flags, wrong frame length, bad checksum,
 *     too many contacts, reserved/pen id bits, duplicate ids, id >= panel max
 *     or coordinates/width/overlap/area beyond board limits;
 *   - applying coordinate transform with swapped/inverted axis errors;
 *   - mapping keys with wrong bit mask, too many keys or missed release.
 */
#include <stdio.h>
#include <string.h>

#include "touch_core.h"
#include "touch_core_fixtures.h"

static int failures;

static void check(int condition, const char *defect)
{
    if (!condition) {
        fprintf(stderr, "FAIL: %s\n", defect);
        failures++;
    }
}

static uint8_t sum_bytes(const uint8_t *data, size_t len)
{
    uint8_t sum = 0u;
    size_t i;

    for (i = 0u; i < len; i++) {
        sum = (uint8_t)(sum + data[i]);
    }
    return sum;
}

static void refresh_cfg_bin_checksum(uint8_t *bin, size_t len)
{
    bin[4] = sum_bytes(&bin[5], len - 5u);
}

static void test_board_facts(void)
{
    struct touch_core_board_facts facts;
    struct touch_core_board_facts bad;

    check(touch_core_get_board_facts(NULL) == TOUCH_CORE_ERR_INVALID_ARGUMENT,
          "NULL board facts output must be rejected");
    check(touch_core_get_board_facts(&facts) == TOUCH_CORE_OK,
          "board facts must be available");
    check(touch_core_validate_board_facts(&facts) == TOUCH_CORE_OK,
          "default raphael board facts must validate");
    check(facts.i2c_addr == 0x5du && facts.i2c_clock_hz == 100000u,
          "I2C address/clock facts must match pinned DTS/GENI driver");
    check(facts.i2c_irq_gic_spi == 584u && facts.i2c_max_transfer == 256u &&
              facts.register_addr_bytes == 2u,
          "I2C IRQ/transfer/address-width facts must match pinned sources");
    check(facts.reset_gpio == 54u && facts.irq_gpio == 122u &&
              facts.vdd_gpio == 98u && facts.avdd_gpio == 100u,
          "touch GPIO numbers must match raphael DTS");
    check(facts.irq_flags == 2u && facts.vtouch_load == 600000u,
          "IRQ flags and vtouch load must match raphael DTS");
    check(facts.panel_max_id == 10u && facts.panel_max_x == 1079u &&
              facts.panel_max_y == 2339u && facts.panel_max_w == 127u &&
              facts.panel_max_p == 127u && facts.panel_max_fod == 127u,
          "panel touch limits must match raphael DTS");
    check(facts.power_on_delay_us == 300000u &&
              facts.power_off_delay_us == 5000u &&
              facts.reset_assert_us == 2000u &&
              facts.reset_release_ms == 100u,
          "power/reset timing facts must match pinned DTS/vendor driver");
    check(facts.reset_assert_level == 0u && facts.reset_release_level == 1u &&
              facts.irq_gpio_init_level == 1u,
          "reset/IRQ initial levels must match pinned vendor driver");
    check(facts.pinctrl_active_drive_strength == 16u &&
              facts.pinctrl_suspend_int_drive_strength == 16u &&
              facts.pinctrl_suspend_reset_drive_strength == 16u,
          "pinctrl drive strengths must match raphael pinctrl DTS");

    check(touch_core_validate_board_facts(NULL) ==
              TOUCH_CORE_ERR_INVALID_ARGUMENT,
          "NULL board facts must be rejected");

    bad = facts;
    bad.i2c_addr = 0x80u;
    check(touch_core_validate_board_facts(&bad) ==
              TOUCH_CORE_ERR_INVALID_ARGUMENT,
          "8-bit I2C address must be rejected");
    bad = facts;
    bad.i2c_clock_hz = 12345u;
    check(touch_core_validate_board_facts(&bad) ==
              TOUCH_CORE_ERR_INVALID_ARGUMENT,
          "unsupported I2C clock must be rejected");
    bad = facts;
    bad.i2c_max_transfer = 0u;
    check(touch_core_validate_board_facts(&bad) ==
              TOUCH_CORE_ERR_INVALID_ARGUMENT,
          "zero I2C transfer size must be rejected");
    bad = facts;
    bad.register_addr_bytes = 1u;
    check(touch_core_validate_board_facts(&bad) ==
              TOUCH_CORE_ERR_INVALID_ARGUMENT,
          "non-2-byte GT9886 register address must be rejected");
    bad = facts;
    bad.irq_flags = 0u;
    check(touch_core_validate_board_facts(&bad) ==
              TOUCH_CORE_ERR_INVALID_ARGUMENT,
          "zero IRQ flags must be rejected");
    bad = facts;
    bad.reset_gpio = bad.irq_gpio;
    check(touch_core_validate_board_facts(&bad) ==
              TOUCH_CORE_ERR_INVALID_ARGUMENT,
          "duplicate reset/IRQ GPIO assignment must be rejected");
    bad = facts;
    bad.panel_max_id = 11u;
    check(touch_core_validate_board_facts(&bad) ==
              TOUCH_CORE_ERR_CONTACT_BOUNDS,
          "panel_max_id above 10 must be rejected");
    bad = facts;
    bad.panel_max_x = 0u;
    check(touch_core_validate_board_facts(&bad) ==
              TOUCH_CORE_ERR_CONTACT_BOUNDS,
          "zero panel x bound must be rejected");
    bad = facts;
    bad.panel_max_w = 0x100u;
    check(touch_core_validate_board_facts(&bad) ==
              TOUCH_CORE_ERR_CONTACT_BOUNDS,
          "one-byte width limit overflow must be rejected");
    bad = facts;
    bad.power_on_delay_us = 0u;
    check(touch_core_validate_board_facts(&bad) ==
              TOUCH_CORE_ERR_INVALID_ARGUMENT,
          "zero power-on delay must be rejected");
    bad = facts;
    bad.power_on_delay_us = 1000001u;
    check(touch_core_validate_board_facts(&bad) ==
              TOUCH_CORE_ERR_INVALID_ARGUMENT,
          "power-on delay above 1 s must be rejected");
    bad = facts;
    bad.reset_assert_us = 0u;
    check(touch_core_validate_board_facts(&bad) ==
              TOUCH_CORE_ERR_INVALID_ARGUMENT,
          "zero reset assert time must be rejected");
    bad = facts;
    bad.reset_release_level = 0u;
    check(touch_core_validate_board_facts(&bad) ==
              TOUCH_CORE_ERR_INVALID_ARGUMENT,
          "reset assert/release level must differ");
    bad = facts;
    bad.pinctrl_active_drive_strength = 0u;
    check(touch_core_validate_board_facts(&bad) ==
              TOUCH_CORE_ERR_INVALID_ARGUMENT,
          "zero pinctrl drive strength must be rejected");
}

static void test_config_validation(void)
{
    uint8_t bags = 0u;
    uint8_t cfg[TOUCH_CORE_GT9886_CFG_LEN];
    enum touch_core_status status;

    check(touch_core_validate_config(NULL, TOUCH_CORE_GT9886_CFG_LEN, &bags) ==
              TOUCH_CORE_ERR_INVALID_ARGUMENT,
          "NULL config must be rejected");
    check(touch_core_validate_config(TOUCH_CORE_TEST_CFG,
                                     TOUCH_CORE_GT9886_CFG_LEN, NULL) ==
              TOUCH_CORE_ERR_INVALID_ARGUMENT,
          "NULL bag count output must be rejected");
    check(touch_core_validate_config(TOUCH_CORE_TEST_CFG,
                                     sizeof(TOUCH_CORE_TEST_CFG), &bags) ==
              TOUCH_CORE_OK,
          "synthetic 784-byte config fixture must validate");
    check(bags == 4u, "synthetic config fixture must report 4 bags");

    check(touch_core_validate_config(TOUCH_CORE_TEST_CFG,
                                     TOUCH_CORE_GT9886_CFG_LEN - 1u,
                                     &bags) == TOUCH_CORE_ERR_CONFIG_LENGTH,
          "783-byte config must be rejected");
    check(touch_core_validate_config(TOUCH_CORE_TEST_CFG,
                                     TOUCH_CORE_GT9886_CFG_LEN + 1u,
                                     &bags) == TOUCH_CORE_ERR_CONFIG_LENGTH,
          "785-byte config must be rejected");

    memcpy(cfg, TOUCH_CORE_TEST_CFG, sizeof(cfg));
    cfg[1] ^= 0x01u;
    check(touch_core_validate_config(cfg, sizeof(cfg), &bags) ==
              TOUCH_CORE_ERR_CONFIG_CHECKSUM,
          "corrupt config header checksum must be rejected");

    memcpy(cfg, TOUCH_CORE_TEST_CFG, sizeof(cfg));
    cfg[10] ^= 0x5Au;
    check(touch_core_validate_config(cfg, sizeof(cfg), &bags) ==
              TOUCH_CORE_ERR_CONFIG_CHECKSUM,
          "corrupt config bag checksum must be rejected");

    memcpy(cfg, TOUCH_CORE_TEST_CFG, sizeof(cfg));
    cfg[605] = 0xFFu;
    check(touch_core_validate_config(cfg, sizeof(cfg), &bags) ==
              TOUCH_CORE_ERR_CONFIG_BAG,
          "bag length overflowing the 784-byte config must be rejected");

    memcpy(cfg, TOUCH_CORE_TEST_CFG, sizeof(cfg));
    cfg[2] = 3u;
    cfg[3] = (uint8_t)(-(cfg[0] + cfg[1] + cfg[2]));
    check(touch_core_validate_config(cfg, sizeof(cfg), &bags) ==
              TOUCH_CORE_ERR_CONFIG_BAG,
          "unconsumed trailing config bytes after bags must be rejected");

    memcpy(cfg, TOUCH_CORE_TEST_CFG, sizeof(cfg));
    cfg[2] = 0u;
    cfg[3] = (uint8_t)(-(cfg[0] + cfg[1] + cfg[2]));
    check(touch_core_validate_config(cfg, sizeof(cfg), &bags) ==
              TOUCH_CORE_ERR_CONFIG_BAG,
          "zero-bag config not covering 784 bytes must be rejected");
    (void)status;
}

static void test_cfg_bin(void)
{
    struct touch_core_cfg_bin parsed;
    struct touch_core_cfg_bin bad_out;
    uint8_t bin[sizeof(TOUCH_CORE_TEST_CFG_BIN)];
    enum touch_core_status status;

    check(touch_core_parse_cfg_bin(NULL, sizeof(bin), &parsed) ==
              TOUCH_CORE_ERR_INVALID_ARGUMENT,
          "NULL cfg-bin must be rejected");
    check(touch_core_parse_cfg_bin(TOUCH_CORE_TEST_CFG_BIN,
                                   sizeof(TOUCH_CORE_TEST_CFG_BIN), NULL) ==
              TOUCH_CORE_ERR_INVALID_ARGUMENT,
          "NULL cfg-bin output must be rejected");
    status = touch_core_parse_cfg_bin(TOUCH_CORE_TEST_CFG_BIN,
                                      sizeof(TOUCH_CORE_TEST_CFG_BIN),
                                      &parsed);
    check(status == TOUCH_CORE_OK, "synthetic cfg-bin fixture must parse");
    check(parsed.pkg_count == 2u, "synthetic cfg-bin must contain 2 packages");
    check(parsed.version[0] == 0x12u && parsed.version[3] == 0x78u,
          "cfg-bin version bytes must be copied");
    check(parsed.pkgs[0].cfg_type == TOUCH_CORE_CFG_TYPE_NORMAL &&
              parsed.pkgs[0].sensor_id == 1u &&
              parsed.pkgs[0].cfg_len == TOUCH_CORE_GT9886_CFG_LEN,
          "package 0 must expose normal 784-byte config metadata");
    check(parsed.pkgs[0].ic_type[0] == 'n' && parsed.pkgs[0].ic_type[7] == 'y' &&
              parsed.pkgs[0].ic_type[8] == '\0',
          "package ic_type must be normandy NUL-terminated");
    check(parsed.pkgs[0].version_base == 0x1100u &&
              parsed.pkgs[0].version_len == 12u &&
              parsed.pkgs[0].pid_addr == 0x1100u &&
              parsed.pkgs[0].pid_len == 4u &&
              parsed.pkgs[0].vid_addr == 0x1104u &&
              parsed.pkgs[0].vid_len == 4u &&
              parsed.pkgs[0].sensor_id_addr == 0x1108u &&
              parsed.pkgs[0].sensor_id_mask == 0x0Fu,
          "package register metadata must be decoded from reg_info");
    check(parsed.pkgs[0].cfg_addr == 0x1200u &&
              parsed.pkgs[0].command_addr == 0x1400u &&
              parsed.pkgs[0].coord_addr == 0x1500u &&
              parsed.pkgs[0].esd_addr == 0x1300u,
          "package cfg/command/coord/esd addresses must be decoded");
    check(parsed.pkgs[1].offset == 925u && parsed.pkgs[1].cfg_len == 784u,
          "second package offset/payload must be decoded");
    check(parsed.pkgs[0].cfg == &TOUCH_CORE_TEST_CFG_BIN[20u + 121u],
          "package cfg pointer must point into the caller buffer");

    memset(&bad_out, 0xA5, sizeof(bad_out));
    check(touch_core_parse_cfg_bin(TOUCH_CORE_TEST_CFG_BIN, 100u, &bad_out) ==
              TOUCH_CORE_ERR_CFG_BIN_LENGTH,
          "truncated cfg-bin length must be rejected");
    check(bad_out.pkg_count == 0u || bad_out.pkg_count == 0xA5u,
          "failed cfg-bin parse must leave output untouched");

    memcpy(bin, TOUCH_CORE_TEST_CFG_BIN, sizeof(bin));
    bin[4] ^= 0x01u;
    check(touch_core_parse_cfg_bin(bin, sizeof(bin), &parsed) ==
              TOUCH_CORE_ERR_CFG_BIN_CHECKSUM,
          "corrupt cfg-bin checksum must be rejected");

    memcpy(bin, TOUCH_CORE_TEST_CFG_BIN, sizeof(bin));
    bin[16] = 19u;
    refresh_cfg_bin_checksum(bin, sizeof(bin));
    check(touch_core_parse_cfg_bin(bin, sizeof(bin), &parsed) ==
              TOUCH_CORE_ERR_CFG_BIN_PACKAGE,
          "package offset overlapping the package table must be rejected");

    memcpy(bin, TOUCH_CORE_TEST_CFG_BIN, sizeof(bin));
    bin[20u + 5u] = 'x';
    refresh_cfg_bin_checksum(bin, sizeof(bin));
    check(touch_core_parse_cfg_bin(bin, sizeof(bin), &parsed) ==
              TOUCH_CORE_ERR_CFG_BIN_PACKAGE,
          "non-normandy package ic_type must be rejected");

    memcpy(bin, TOUCH_CORE_TEST_CFG_BIN, sizeof(bin));
    bin[20u + 121u + 8u] ^= 0x33u;
    refresh_cfg_bin_checksum(bin, sizeof(bin));
    check(touch_core_parse_cfg_bin(bin, sizeof(bin), &parsed) ==
              TOUCH_CORE_ERR_CONFIG_CHECKSUM,
          "inner 784-byte config checksum error must propagate");

    memcpy(bin, TOUCH_CORE_TEST_CFG_BIN, sizeof(bin));
    bin[20u + 1u] = 0x00u;
    refresh_cfg_bin_checksum(bin, sizeof(bin));
    check(touch_core_parse_cfg_bin(bin, sizeof(bin), &parsed) ==
              TOUCH_CORE_ERR_CFG_BIN_PACKAGE,
          "package length field mismatch must be rejected");

    memcpy(bin, TOUCH_CORE_TEST_CFG_BIN, sizeof(bin));
    bin[20u + 56u + 4u * 2u] = 0x00u;
    bin[20u + 56u + 4u * 2u + 1u] = 0x00u;
    refresh_cfg_bin_checksum(bin, sizeof(bin));
    check(touch_core_parse_cfg_bin(bin, sizeof(bin), &parsed) ==
              TOUCH_CORE_ERR_CFG_BIN_PACKAGE,
          "zero pid register address must be rejected");

    memcpy(bin, TOUCH_CORE_TEST_CFG_BIN, sizeof(bin));
    bin[20u + 19u] = TOUCH_CORE_CFG_TYPE_HIGH_SENSE;
    bin[925u + 19u] = TOUCH_CORE_CFG_TYPE_HIGH_SENSE;
    refresh_cfg_bin_checksum(bin, sizeof(bin));
    check(touch_core_parse_cfg_bin(bin, sizeof(bin), &parsed) ==
              TOUCH_CORE_ERR_CFG_BIN_PACKAGE,
          "cfg-bin without a normal config package must be rejected");
}

static void test_version(void)
{
    struct touch_core_version version;
    struct touch_core_version_layout layout;
    struct touch_core_version bad_out;
    uint8_t block[12];

    layout.block_len = 12u;
    layout.pid_offset = 0u;
    layout.pid_len = 4u;
    layout.vid_offset = 4u;
    layout.vid_len = 4u;
    layout.sensor_id_offset = 8u;
    layout.sensor_id_mask = 0x0Fu;

    check(touch_core_parse_version(NULL, 12u, &layout, &version) ==
              TOUCH_CORE_ERR_INVALID_ARGUMENT,
          "NULL version block must be rejected");
    check(touch_core_parse_version(TOUCH_CORE_TEST_VERSION_BLOCK, 12u,
                                   NULL, &version) ==
              TOUCH_CORE_ERR_INVALID_ARGUMENT,
          "NULL version layout must be rejected");
    check(touch_core_parse_version(TOUCH_CORE_TEST_VERSION_BLOCK, 12u,
                                   &layout, NULL) ==
              TOUCH_CORE_ERR_INVALID_ARGUMENT,
          "NULL version output must be rejected");
    check(touch_core_parse_version(TOUCH_CORE_TEST_VERSION_BLOCK, 12u,
                                   &layout, &version) == TOUCH_CORE_OK,
          "synthetic version block must parse");
    check(version.pid[0] == 'T' && version.pid[3] == 'T' &&
              version.pid_len == 4u,
          "version pid must be copied");
    check(version.vid[0] == 1u && version.vid[3] == 4u && version.vid_len == 4u,
          "version vid must be copied");
    check(version.sensor_id == 0x03u,
          "sensor id must be masked by layout mask");

    layout.sensor_id_mask = 0x00u;
    check(touch_core_parse_version(TOUCH_CORE_TEST_VERSION_BLOCK, 12u,
                                   &layout, &version) ==
              TOUCH_CORE_ERR_VERSION_LAYOUT,
          "unmasked sensor id 0xF3 above max sensor id must be rejected");
    layout.sensor_id_mask = 0x0Fu;

    check(touch_core_parse_version(TOUCH_CORE_TEST_VERSION_BLOCK, 11u,
                                   &layout, &version) ==
              TOUCH_CORE_ERR_VERSION_LAYOUT,
          "version length mismatch must be rejected");
    layout.pid_len = 9u;
    check(touch_core_parse_version(TOUCH_CORE_TEST_VERSION_BLOCK, 12u,
                                   &layout, &version) ==
              TOUCH_CORE_ERR_VERSION_LAYOUT,
          "pid length above 8 must be rejected");
    layout.pid_len = 4u;
    layout.sensor_id_offset = 12u;
    check(touch_core_parse_version(TOUCH_CORE_TEST_VERSION_BLOCK, 12u,
                                   &layout, &version) ==
              TOUCH_CORE_ERR_VERSION_LAYOUT,
          "sensor id offset outside the block must be rejected");
    layout.sensor_id_offset = 8u;

    memcpy(block, TOUCH_CORE_TEST_VERSION_BLOCK, sizeof(block));
    block[10] ^= 0x01u;
    memset(&bad_out, 0x5A, sizeof(bad_out));
    check(touch_core_parse_version(block, sizeof(block), &layout, &bad_out) ==
              TOUCH_CORE_ERR_VERSION_CHECKSUM,
          "bad version block checksum must be rejected");
    check(bad_out.sensor_id == 0x5Au,
          "failed version parse must leave output untouched");
}

struct raw_contact {
    uint8_t id;
    uint16_t x;
    uint16_t y;
    uint8_t w;
    uint8_t overlap;
    uint8_t area;
};

static size_t build_frame(uint8_t *buf, uint8_t event_flags, uint8_t count,
                          int have_key, const struct raw_contact *contacts,
                          uint8_t key)
{
    size_t len = 4u + (size_t)count * 8u;
    size_t i;

    memset(buf, 0, len);
    buf[0] = event_flags;
    buf[1] = (uint8_t)(count | (have_key ? 0x10u : 0u));
    for (i = 0u; i < count; i++) {
        size_t base = 2u + i * 8u;
        buf[base] = contacts[i].id;
        buf[base + 1u] = (uint8_t)(contacts[i].x & 0xFFu);
        buf[base + 2u] = (uint8_t)(contacts[i].x >> 8);
        buf[base + 3u] = (uint8_t)(contacts[i].y & 0xFFu);
        buf[base + 4u] = (uint8_t)(contacts[i].y >> 8);
        buf[base + 5u] = contacts[i].w;
        buf[base + 6u] = contacts[i].overlap;
        buf[base + 7u] = contacts[i].area;
    }
    buf[2u + (size_t)count * 8u] = key;
    buf[3u + (size_t)count * 8u] = (uint8_t)(-sum_bytes(buf, len - 1u));
    return len;
}

static void test_frames(void)
{
    struct touch_core_board_facts facts;
    struct touch_core_frame frame;
    struct touch_core_frame bad_out;
    struct raw_contact contacts[11];
    uint8_t buf[128];
    size_t len;
    size_t i;

    check(touch_core_get_board_facts(&facts) == TOUCH_CORE_OK,
          "board facts must load for frame tests");

    check(touch_core_parse_frame(NULL, 4u, &facts, &frame) ==
              TOUCH_CORE_ERR_INVALID_ARGUMENT,
          "NULL frame must be rejected");
    check(touch_core_parse_frame(TOUCH_CORE_TEST_FRAME_TWO_FINGERS,
                                 sizeof(TOUCH_CORE_TEST_FRAME_TWO_FINGERS),
                                 NULL, &frame) ==
              TOUCH_CORE_ERR_INVALID_ARGUMENT,
          "NULL frame facts must be rejected");
    check(touch_core_parse_frame(TOUCH_CORE_TEST_FRAME_TWO_FINGERS,
                                 sizeof(TOUCH_CORE_TEST_FRAME_TWO_FINGERS),
                                 &facts, NULL) ==
              TOUCH_CORE_ERR_INVALID_ARGUMENT,
          "NULL frame output must be rejected");

    check(touch_core_parse_frame(TOUCH_CORE_TEST_FRAME_TWO_FINGERS,
                                 sizeof(TOUCH_CORE_TEST_FRAME_TWO_FINGERS),
                                 &facts, &frame) == TOUCH_CORE_OK,
          "synthetic two-finger frame must parse");
    check(frame.touch_count == 2u && !frame.have_key &&
              frame.event_flags == TOUCH_CORE_EVENT_TOUCH,
          "two-finger frame header must match fixture");
    check(frame.contacts[0].id == 3u && frame.contacts[0].x == 100u &&
              frame.contacts[0].y == 200u && frame.contacts[0].w == 10u &&
              frame.contacts[0].overlap == 2u && frame.contacts[0].area == 8u,
          "first contact must be decoded from 8-byte layout");
    check(frame.contacts[1].id == 5u && frame.contacts[1].x == 1079u &&
              frame.contacts[1].y == 2339u && frame.contacts[1].w == 127u &&
              frame.contacts[1].overlap == 127u &&
              frame.contacts[1].area == 127u,
          "boundary contact equal to panel limits must be accepted");

    check(touch_core_parse_frame(TOUCH_CORE_TEST_FRAME_KEY,
                                 sizeof(TOUCH_CORE_TEST_FRAME_KEY),
                                 &facts, &frame) == TOUCH_CORE_OK,
          "synthetic key frame must parse");
    check(frame.touch_count == 1u && frame.have_key &&
              frame.key_value == 0x05u && frame.contacts[0].id == 0u &&
              frame.contacts[0].x == 540u && frame.contacts[0].y == 1010u,
          "key frame state/contact/key must be decoded");

    check(touch_core_parse_frame(TOUCH_CORE_TEST_FRAME_RELEASE,
                                 sizeof(TOUCH_CORE_TEST_FRAME_RELEASE),
                                 &facts, &frame) == TOUCH_CORE_OK,
          "zero-contact release frame must parse");
    check(frame.touch_count == 0u && !frame.have_key,
          "release frame must report zero contacts and no key");

    len = build_frame(buf, TOUCH_CORE_EVENT_REQUEST, 0u, 0, NULL, 0u);
    memset(&bad_out, 0x33, sizeof(bad_out));
    check(touch_core_parse_frame(buf, len, &facts, &bad_out) ==
              TOUCH_CORE_ERR_EVENT_TYPE,
          "request-only event frame must be rejected as non-touch");
    check(bad_out.touch_count == 0x33u,
          "failed frame parse must leave output untouched");

    check(touch_core_parse_frame(TOUCH_CORE_TEST_FRAME_TWO_FINGERS,
                                 sizeof(TOUCH_CORE_TEST_FRAME_TWO_FINGERS) - 1u,
                                 &facts, &frame) ==
              TOUCH_CORE_ERR_FRAME_LENGTH,
          "truncated frame must be rejected");
    {
        uint8_t oversized[sizeof(TOUCH_CORE_TEST_FRAME_TWO_FINGERS) + 1u];
        memcpy(oversized, TOUCH_CORE_TEST_FRAME_TWO_FINGERS,
               sizeof(TOUCH_CORE_TEST_FRAME_TWO_FINGERS));
        oversized[sizeof(TOUCH_CORE_TEST_FRAME_TWO_FINGERS)] = 0u;
        check(touch_core_parse_frame(oversized, sizeof(oversized), &facts,
                                     &frame) ==
                  TOUCH_CORE_ERR_FRAME_LENGTH,
              "oversized frame with trailing bytes must be rejected");
    }
    check(touch_core_parse_frame(TOUCH_CORE_TEST_FRAME_TWO_FINGERS, 3u,
                                 &facts, &frame) ==
              TOUCH_CORE_ERR_FRAME_LENGTH,
          "frame shorter than header/trailer must be rejected");

    memcpy(buf, TOUCH_CORE_TEST_FRAME_TWO_FINGERS,
           sizeof(TOUCH_CORE_TEST_FRAME_TWO_FINGERS));
    buf[5] ^= 0x01u;
    check(touch_core_parse_frame(buf, sizeof(TOUCH_CORE_TEST_FRAME_TWO_FINGERS),
                                 &facts, &frame) ==
              TOUCH_CORE_ERR_CHECKSUM,
          "corrupt frame checksum must be rejected");

    memset(contacts, 0, sizeof(contacts));
    len = build_frame(buf, TOUCH_CORE_EVENT_TOUCH, 11u, 0, contacts, 0u);
    check(touch_core_parse_frame(buf, len, &facts, &frame) ==
              TOUCH_CORE_ERR_TOUCH_COUNT,
          "contact count above max contacts must be rejected");
    {
        struct touch_core_board_facts narrow = facts;
        narrow.panel_max_id = 9u;
        memset(contacts, 0, sizeof(contacts));
        for (i = 0u; i < 10u; i++) {
            contacts[i].id = (uint8_t)i;
        }
        len = build_frame(buf, TOUCH_CORE_EVENT_TOUCH, 10u, 0, contacts, 0u);
        check(touch_core_parse_frame(buf, len, &narrow, &frame) ==
                  TOUCH_CORE_ERR_TOUCH_COUNT,
              "contact count above panel_max_id must be rejected");
    }

    contacts[0].id = 10u;
    len = build_frame(buf, TOUCH_CORE_EVENT_TOUCH, 1u, 0, contacts, 0u);
    check(touch_core_parse_frame(buf, len, &facts, &frame) ==
              TOUCH_CORE_ERR_CONTACT_STATE,
          "contact id equal to panel_max_id must be rejected");
    contacts[0].id = 0x80u;
    len = build_frame(buf, TOUCH_CORE_EVENT_TOUCH, 1u, 0, contacts, 0u);
    check(touch_core_parse_frame(buf, len, &facts, &frame) ==
              TOUCH_CORE_ERR_CONTACT_STATE,
          "pen bit in contact id must be rejected when pen is disabled");
    contacts[0].id = 0x13u;
    len = build_frame(buf, TOUCH_CORE_EVENT_TOUCH, 1u, 0, contacts, 0u);
    check(touch_core_parse_frame(buf, len, &facts, &frame) ==
              TOUCH_CORE_ERR_CONTACT_STATE,
          "reserved contact id bits must be rejected");
    contacts[0].id = 1u;
    contacts[1].id = 1u;
    len = build_frame(buf, TOUCH_CORE_EVENT_TOUCH, 2u, 0, contacts, 0u);
    check(touch_core_parse_frame(buf, len, &facts, &frame) ==
              TOUCH_CORE_ERR_CONTACT_STATE,
          "duplicate contact ids must be rejected");

    memset(contacts, 0, sizeof(contacts));
    contacts[0].id = 1u;
    contacts[0].x = 1080u;
    len = build_frame(buf, TOUCH_CORE_EVENT_TOUCH, 1u, 0, contacts, 0u);
    check(touch_core_parse_frame(buf, len, &facts, &frame) ==
              TOUCH_CORE_ERR_CONTACT_BOUNDS,
          "x above panel_max_x must be rejected");
    contacts[0].x = 1079u;
    contacts[0].y = 2340u;
    len = build_frame(buf, TOUCH_CORE_EVENT_TOUCH, 1u, 0, contacts, 0u);
    check(touch_core_parse_frame(buf, len, &facts, &frame) ==
              TOUCH_CORE_ERR_CONTACT_BOUNDS,
          "y above panel_max_y must be rejected");
    contacts[0].y = 2339u;
    contacts[0].w = 128u;
    len = build_frame(buf, TOUCH_CORE_EVENT_TOUCH, 1u, 0, contacts, 0u);
    check(touch_core_parse_frame(buf, len, &facts, &frame) ==
              TOUCH_CORE_ERR_CONTACT_BOUNDS,
          "width above panel_max_w must be rejected");
    contacts[0].w = 127u;
    contacts[0].overlap = 128u;
    len = build_frame(buf, TOUCH_CORE_EVENT_TOUCH, 1u, 0, contacts, 0u);
    check(touch_core_parse_frame(buf, len, &facts, &frame) ==
              TOUCH_CORE_ERR_CONTACT_BOUNDS,
          "overlap above panel_max_fod must be rejected");
    contacts[0].overlap = 127u;
    contacts[0].area = 128u;
    len = build_frame(buf, TOUCH_CORE_EVENT_TOUCH, 1u, 0, contacts, 0u);
    check(touch_core_parse_frame(buf, len, &facts, &frame) ==
              TOUCH_CORE_ERR_CONTACT_BOUNDS,
          "area above panel_max_p must be rejected");

    for (i = 0u; i < TOUCH_CORE_MAX_CONTACTS; i++) {
        contacts[i].id = (uint8_t)i;
        contacts[i].x = (uint16_t)(i * 100u);
        contacts[i].y = (uint16_t)(i * 200u);
        contacts[i].w = 10u;
        contacts[i].overlap = 5u;
        contacts[i].area = 7u;
    }
    len = build_frame(buf, TOUCH_CORE_EVENT_TOUCH,
                      TOUCH_CORE_MAX_CONTACTS, 0, contacts, 0u);
    check(touch_core_parse_frame(buf, len, &facts, &frame) == TOUCH_CORE_OK,
          "maximum 10-contact frame must parse");
    check(frame.touch_count == 10u && frame.contacts[9].id == 9u,
          "10-contact frame must expose all contacts");
}

static void test_transform_and_keys(void)
{
    struct touch_core_board_facts facts;
    struct touch_core_transform transform;
    struct touch_core_contact input;
    struct touch_core_contact output;
    struct touch_core_contact sentinel;
    struct touch_core_frame frame;
    struct touch_core_keymap keymap;
    struct touch_core_keymap bad_map;
    struct touch_core_key_state keys;

    check(touch_core_get_board_facts(&facts) == TOUCH_CORE_OK,
          "board facts must load for transform tests");
    input.id = 2u;
    input.x = 100u;
    input.y = 200u;
    input.w = 10u;
    input.overlap = 3u;
    input.area = 4u;

    transform.swap_axis = false;
    transform.invert_x = false;
    transform.invert_y = false;
    check(touch_core_transform_contact(&facts, &transform, &input, &output) ==
              TOUCH_CORE_OK,
          "identity transform must succeed");
    check(output.id == 2u && output.x == 100u && output.y == 200u &&
              output.w == 10u && output.overlap == 3u && output.area == 4u,
          "identity transform must preserve contact fields");

    transform.invert_x = true;
    check(touch_core_transform_contact(&facts, &transform, &input, &output) ==
              TOUCH_CORE_OK,
          "x2x invert must succeed");
    check(output.x == 1079u - 100u && output.y == 200u,
          "x2x must map x to panel_max_x - x");
    transform.invert_x = false;
    transform.invert_y = true;
    check(touch_core_transform_contact(&facts, &transform, &input, &output) ==
              TOUCH_CORE_OK,
          "y2y invert must succeed");
    check(output.x == 100u && output.y == 2339u - 200u,
          "y2y must map y to panel_max_y - y");
    transform.swap_axis = true;
    transform.invert_x = false;
    transform.invert_y = false;
    check(touch_core_transform_contact(&facts, &transform, &input, &output) ==
              TOUCH_CORE_OK,
          "axis swap must succeed");
    check(output.x == 200u && output.y == 100u,
          "swap-axis must exchange x and y");

    input.x = 1080u;
    memset(&sentinel, 0x66, sizeof(sentinel));
    sentinel.id = 9u;
    check(touch_core_transform_contact(&facts, &transform, &input, &sentinel) ==
              TOUCH_CORE_ERR_CONTACT_BOUNDS,
          "transform must reject raw x above panel_max_x");
    check(sentinel.id == 9u,
          "failed transform must leave output untouched");
    check(touch_core_transform_contact(NULL, &transform, &input, &output) ==
              TOUCH_CORE_ERR_INVALID_ARGUMENT,
          "NULL facts must be rejected in transform");

    check(touch_core_parse_frame(TOUCH_CORE_TEST_FRAME_KEY,
                                 sizeof(TOUCH_CORE_TEST_FRAME_KEY),
                                 &facts, &frame) == TOUCH_CORE_OK,
          "key frame must parse for keymap test");
    keymap.count = 3u;
    keymap.codes[0] = 0x0100u;
    keymap.codes[1] = 0x0200u;
    keymap.codes[2] = 0x0300u;
    check(touch_core_map_keys(&frame, &keymap, &keys) == TOUCH_CORE_OK,
          "key map for fixture key frame must succeed");
    check(keys.pressed_mask == 0x05u && keys.pressed_count == 2u &&
              keys.codes[0] == 0x0100u && keys.codes[1] == 0x0300u,
          "key bits 0 and 2 must map to keymap entries 0 and 2");

    check(touch_core_parse_frame(TOUCH_CORE_TEST_FRAME_RELEASE,
                                 sizeof(TOUCH_CORE_TEST_FRAME_RELEASE),
                                 &facts, &frame) == TOUCH_CORE_OK,
          "release frame must parse for keymap release test");
    check(touch_core_map_keys(&frame, &keymap, &keys) == TOUCH_CORE_OK,
          "release frame keymap must succeed");
    check(keys.pressed_mask == 0u && keys.pressed_count == 0u,
          "frame without HAVE_KEY must release all mapped keys");

    check(touch_core_parse_frame(TOUCH_CORE_TEST_FRAME_KEY,
                                 sizeof(TOUCH_CORE_TEST_FRAME_KEY),
                                 &facts, &frame) == TOUCH_CORE_OK,
          "key frame must parse for invalid map tests");
    bad_map = keymap;
    bad_map.count = TOUCH_CORE_MAX_KEYS + 1u;
    check(touch_core_map_keys(&frame, &bad_map, &keys) ==
              TOUCH_CORE_ERR_KEY_MAP,
          "keymap with more than 3 keys must be rejected");
    bad_map = keymap;
    bad_map.count = 2u;
    check(touch_core_map_keys(&frame, &bad_map, &keys) ==
              TOUCH_CORE_ERR_KEY_MAP,
          "key value bit outside keymap count must be rejected");
    check(touch_core_map_keys(NULL, &keymap, &keys) ==
              TOUCH_CORE_ERR_INVALID_ARGUMENT,
          "NULL frame keymap input must be rejected");
}

int main(void)
{
    test_board_facts();
    test_config_validation();
    test_cfg_bin();
    test_version();
    test_frames();
    test_transform_and_keys();
    if (failures != 0) {
        fprintf(stderr, "touch_core_host: %d failure(s)\n", failures);
        return 1;
    }
    printf("touch_core_host: PASS\n");
    return 0;
}
