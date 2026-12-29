/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for drivers/protocol/display-panel.
 *
 * Each check names the defect it catches:
 *   - board facts drift from the pinned Visionox R66456 F11 timing/brightness
 *     values, or accepting zero/out-of-range resolution, lanes, power,
 *     brightness or timing (zero reset/sleep/refresh/pulse delays);
 *   - accepting invalid DSI packet types, wrong data lengths, out-of-range
 *     virtual channels, non-canonical DCS 0x51 or sleep/display on-off lengths;
 *   - accepting brightness levels above facts.brightness_max_level or between
 *     1 and brightness_min_level, or wrong byte order in DCS 0x51;
 *   - wrong power-on/off order (display on before sleep out, sleep in before
 *     display off, brightness outside range), missing/duplicate commands,
 *     forbidden cross-sequence opcodes or short sleep wait delays;
 *   - accepting wrong scanout resolution, unsupported format, stride below
 *     32-pixel aligned pitch or above 16-bit ystride, non-TE refresh when TE is
 *     enabled, wrong refresh rate or mismatched porch/pulse timings.
 */
#include <stdio.h>
#include <string.h>

#include "display_panel.h"

static int failures;

static void check(int condition, const char *defect)
{
    if (!condition) {
        fprintf(stderr, "FAIL: %s\n", defect);
        failures++;
    }
}

static struct display_panel_command
make_command(uint8_t data_type, uint8_t vc, uint16_t wait_ms,
             const uint8_t *data, uint16_t data_len)
{
    struct display_panel_command command;

    memset(&command, 0, sizeof(command));
    command.data_type = data_type;
    command.virtual_channel = vc;
    command.wait_ms = wait_ms;
    command.data_len = data_len;
    if (data != NULL && data_len <= sizeof(command.data)) {
        memcpy(command.data, data, data_len);
    }
    return command;
}

static void test_board_facts(void)
{
    struct display_panel_board_facts facts;
    struct display_panel_board_facts bad;

    check(display_panel_get_board_facts(NULL) ==
              DISPLAY_PANEL_ERR_INVALID_ARGUMENT,
          "NULL board facts output must be rejected");
    check(display_panel_get_board_facts(&facts) == DISPLAY_PANEL_OK,
          "default board facts must be available");
    check(display_panel_validate_board_facts(&facts) == DISPLAY_PANEL_OK,
          "default Visionox board facts must validate");
    check(facts.width == 1080u && facts.height == 2340u,
          "board resolution must be 1080x2340");
    check(facts.bpp == 24u && facts.dsi_lanes == 4u,
          "board panel must be 24 bpp over 4 DSI lanes");
    check(facts.interface_mode == DISPLAY_PANEL_INTERFACE_CMD,
          "board panel must be DSI command mode");
    check(facts.vddio_uv == 1800000u && facts.vcie_uv == 3000000u,
          "board AMOLED supply voltages must match panel overlay");
    check(facts.reset_gpio == 6u && facts.te_gpio == 8u,
          "board reset/TE GPIO numbers must match raphael overlay");
    check(facts.brightness_min_level == 256u &&
              facts.brightness_max_level == 4095u &&
              facts.brightness_remap_max_level == 2047u,
          "board brightness level facts must match pinned DTS");
    check(facts.reset_assert_ms == 1u && facts.reset_deassert_ms == 10u,
          "board reset sequence must be 1 ms assert / 10 ms deassert");
    check(facts.sleep_out_delay_ms == 110u &&
              facts.sleep_in_delay_ms == 120u,
          "board sleep wait delays must be 110 ms out / 120 ms in");
    check(facts.refresh_hz == 60u && facts.panel_clock_hz == 1100000000u,
          "board refresh/clock facts must be 60 Hz / 1.1 GHz");
    check(facts.h_front_porch == 64u && facts.h_back_porch == 64u &&
              facts.h_pulse_width == 20u && facts.v_front_porch == 64u &&
              facts.v_back_porch == 64u && facts.v_pulse_width == 20u,
          "board porch/pulse timings must match pinned panel timing");
    check(facts.te_enabled, "board TE pin/check facts must enable TE refresh");

    check(display_panel_validate_board_facts(NULL) ==
              DISPLAY_PANEL_ERR_INVALID_ARGUMENT,
          "NULL board facts must be rejected");

    bad = facts;
    bad.width = 0u;
    check(display_panel_validate_board_facts(&bad) ==
              DISPLAY_PANEL_ERR_RESOLUTION,
          "zero width must be rejected");
    bad = facts;
    bad.width = DISPLAY_PANEL_MDP_MAX_WIDTH + 1u;
    check(display_panel_validate_board_facts(&bad) ==
              DISPLAY_PANEL_ERR_RESOLUTION,
          "width above DPU max must be rejected");
    bad = facts;
    bad.height = DISPLAY_PANEL_MDP_MAX_HEIGHT + 1u;
    check(display_panel_validate_board_facts(&bad) ==
              DISPLAY_PANEL_ERR_RESOLUTION,
          "height above DPU max must be rejected");

    bad = facts;
    bad.bpp = 32u;
    check(display_panel_validate_board_facts(&bad) == DISPLAY_PANEL_ERR_FORMAT,
          "unsupported bpp must be rejected");
    bad = facts;
    bad.bpp = 16u;
    check(display_panel_validate_board_facts(&bad) == DISPLAY_PANEL_OK,
          "16 bpp is a valid DSI pixel format at board level");

    bad = facts;
    bad.dsi_lanes = 0u;
    check(display_panel_validate_board_facts(&bad) == DISPLAY_PANEL_ERR_LANES,
          "zero DSI lanes must be rejected");
    bad = facts;
    bad.dsi_lanes = 5u;
    check(display_panel_validate_board_facts(&bad) == DISPLAY_PANEL_ERR_LANES,
          "more than four DSI lanes must be rejected");

    bad = facts;
    bad.interface_mode = (enum display_panel_interface_mode)99;
    check(display_panel_validate_board_facts(&bad) ==
              DISPLAY_PANEL_ERR_INVALID_ARGUMENT,
          "unknown DSI interface mode must be rejected");

    bad = facts;
    bad.vddio_uv = 0u;
    check(display_panel_validate_board_facts(&bad) == DISPLAY_PANEL_ERR_POWER,
          "zero vddio supply must be rejected");
    bad = facts;
    bad.vcie_uv = 0u;
    check(display_panel_validate_board_facts(&bad) == DISPLAY_PANEL_ERR_POWER,
          "zero vcie supply must be rejected");

    bad = facts;
    bad.brightness_max_level = 0u;
    check(display_panel_validate_board_facts(&bad) ==
              DISPLAY_PANEL_ERR_BRIGHTNESS_RANGE,
          "zero brightness max must be rejected");
    bad = facts;
    bad.brightness_min_level = (uint16_t)(bad.brightness_max_level + 1u);
    check(display_panel_validate_board_facts(&bad) ==
              DISPLAY_PANEL_ERR_BRIGHTNESS_RANGE,
          "brightness min above max must be rejected");

    bad = facts;
    bad.reset_assert_ms = 0u;
    check(display_panel_validate_board_facts(&bad) == DISPLAY_PANEL_ERR_TIMING,
          "zero reset assert delay must be rejected");
    bad = facts;
    bad.reset_deassert_ms = 0u;
    check(display_panel_validate_board_facts(&bad) == DISPLAY_PANEL_ERR_TIMING,
          "zero reset deassert delay must be rejected");
    bad = facts;
    bad.sleep_out_delay_ms = 0u;
    check(display_panel_validate_board_facts(&bad) == DISPLAY_PANEL_ERR_TIMING,
          "zero sleep-out delay must be rejected");
    bad = facts;
    bad.sleep_in_delay_ms = 0x10000u;
    check(display_panel_validate_board_facts(&bad) == DISPLAY_PANEL_ERR_TIMING,
          "sleep-in delay beyond u16 wait field must be rejected");
    bad = facts;
    bad.refresh_hz = 0u;
    check(display_panel_validate_board_facts(&bad) == DISPLAY_PANEL_ERR_TIMING,
          "zero refresh rate must be rejected");
    bad = facts;
    bad.panel_clock_hz = 0u;
    check(display_panel_validate_board_facts(&bad) == DISPLAY_PANEL_ERR_TIMING,
          "zero panel clock rate must be rejected");
    bad = facts;
    bad.h_pulse_width = 0u;
    check(display_panel_validate_board_facts(&bad) == DISPLAY_PANEL_ERR_TIMING,
          "zero hsync pulse width must be rejected");
    bad = facts;
    bad.v_pulse_width = 0u;
    check(display_panel_validate_board_facts(&bad) == DISPLAY_PANEL_ERR_TIMING,
          "zero vsync pulse width must be rejected");
}

static void test_command_validation(void)
{
    static const uint8_t sleep_out[] = {DISPLAY_PANEL_DCS_EXIT_SLEEP_MODE};
    static const uint8_t display_on[] = {DISPLAY_PANEL_DCS_SET_DISPLAY_ON};
    static const uint8_t brightness[] = {DISPLAY_PANEL_DCS_SET_DISPLAY_BRIGHTNESS,
                                         0x01u, 0x00u};
    static const uint8_t short_param[] = {0x53u, 0x20u};
    struct display_panel_command command;

    command = make_command(DISPLAY_PANEL_DSI_DCS_SHORT_WRITE, 0u, 110u,
                           sleep_out, 1u);
    check(display_panel_validate_command(&command) == DISPLAY_PANEL_OK,
          "canonical DCS 0x11 short write must validate");
    command = make_command(DISPLAY_PANEL_DSI_DCS_SHORT_WRITE, 0u, 0u,
                           display_on, 1u);
    check(display_panel_validate_command(&command) == DISPLAY_PANEL_OK,
          "canonical DCS 0x29 short write must validate");
    command = make_command(DISPLAY_PANEL_DSI_DCS_LONG_WRITE, 0u, 0u,
                           brightness, 3u);
    check(display_panel_validate_command(&command) == DISPLAY_PANEL_OK,
          "canonical DCS 0x51 long write (3 bytes) must validate");
    command = make_command(DISPLAY_PANEL_DSI_DCS_SHORT_WRITE_PARAM, 3u, 0u,
                           short_param, 2u);
    check(display_panel_validate_command(&command) == DISPLAY_PANEL_OK,
          "canonical 2-byte DCS short write with parameter must validate");

    check(display_panel_validate_command(NULL) ==
              DISPLAY_PANEL_ERR_INVALID_ARGUMENT,
          "NULL command must be rejected");

    command = make_command(DISPLAY_PANEL_DSI_DCS_SHORT_WRITE, 4u, 0u,
                           display_on, 1u);
    check(display_panel_validate_command(&command) ==
              DISPLAY_PANEL_ERR_VIRTUAL_CHANNEL,
          "virtual channel 4 must be rejected");

    command = make_command(0x29u, 0u, 0u, display_on, 1u);
    check(display_panel_validate_command(&command) ==
              DISPLAY_PANEL_ERR_UNSUPPORTED_COMMAND,
          "generic long write type 0x29 must be rejected as non-DCS packet type");

    command = make_command(DISPLAY_PANEL_DSI_DCS_SHORT_WRITE, 0u, 0u,
                           display_on, 0u);
    check(display_panel_validate_command(&command) ==
              DISPLAY_PANEL_ERR_COMMAND_LENGTH,
          "zero-length command payload must be rejected");
    command = make_command(DISPLAY_PANEL_DSI_DCS_SHORT_WRITE, 0u, 0u,
                           short_param, 2u);
    check(display_panel_validate_command(&command) ==
              DISPLAY_PANEL_ERR_COMMAND_LENGTH,
          "short write with two data bytes must be rejected");
    command = make_command(DISPLAY_PANEL_DSI_DCS_LONG_WRITE, 0u, 0u,
                           short_param, 2u);
    check(display_panel_validate_command(&command) ==
              DISPLAY_PANEL_ERR_COMMAND_LENGTH,
          "long write with fewer than three data bytes must be rejected");
    command = make_command(DISPLAY_PANEL_DSI_DCS_LONG_WRITE, 0u, 0u,
                           brightness, 3u);
    command.data_len = (uint16_t)(DISPLAY_PANEL_MAX_COMMAND_DATA + 1u);
    check(display_panel_validate_command(&command) ==
              DISPLAY_PANEL_ERR_COMMAND_LENGTH,
          "long write beyond inline data bound must be rejected");

    command = make_command(DISPLAY_PANEL_DSI_DCS_SHORT_WRITE_PARAM, 0u, 0u,
                           display_on, 1u);
    check(display_panel_validate_command(&command) ==
              DISPLAY_PANEL_ERR_COMMAND_LENGTH,
          "short write param must require exactly two bytes");
    command = make_command(DISPLAY_PANEL_DSI_DCS_LONG_WRITE, 0u, 0u,
                           sleep_out, 1u);
    command.data_len = 3u;
    command.data[1] = 0u;
    command.data[2] = 0u;
    check(display_panel_validate_command(&command) ==
              DISPLAY_PANEL_ERR_COMMAND_LENGTH,
          "DCS 0x11 must be a one-byte short write");

    command = make_command(DISPLAY_PANEL_DSI_DCS_SHORT_WRITE_PARAM, 0u, 0u,
                           brightness, 2u);
    check(display_panel_validate_command(&command) ==
              DISPLAY_PANEL_ERR_COMMAND_LENGTH,
          "DCS 0x51 with only one brightness parameter must be rejected");
    command = make_command(DISPLAY_PANEL_DSI_DCS_LONG_WRITE, 0u, 0u,
                           brightness, 3u);
    command.data[2] = 0u;
    command.data_len = 2u;
    check(display_panel_validate_command(&command) ==
              DISPLAY_PANEL_ERR_COMMAND_LENGTH,
          "DCS 0x51 as short parameter packet must be rejected");
}

static void test_brightness_command(void)
{
    struct display_panel_board_facts facts;
    struct display_panel_command command;
    struct display_panel_command sentinel;

    display_panel_get_board_facts(&facts);
    memset(&sentinel, 0xA5, sizeof(sentinel));
    check(display_panel_build_brightness_command(NULL, 256u, &command) ==
              DISPLAY_PANEL_ERR_INVALID_ARGUMENT,
          "NULL facts for brightness command must be rejected");
    check(display_panel_build_brightness_command(&facts, 256u, NULL) ==
              DISPLAY_PANEL_ERR_INVALID_ARGUMENT,
          "NULL brightness output must be rejected");

    command = sentinel;
    check(display_panel_build_brightness_command(&facts, 256u, &command) ==
              DISPLAY_PANEL_OK,
          "brightness 256 must build");
    check(command.data_type == DISPLAY_PANEL_DSI_DCS_LONG_WRITE &&
              command.data_len == 3u && command.wait_ms == 0u &&
              command.data[0] == DISPLAY_PANEL_DCS_SET_DISPLAY_BRIGHTNESS &&
              command.data[1] == 0x01u && command.data[2] == 0x00u,
          "brightness 256 must encode big-endian DCS 0x51 01 00 long write");

    check(display_panel_build_brightness_command(&facts, 0u, &command) ==
              DISPLAY_PANEL_OK &&
              command.data[1] == 0x00u && command.data[2] == 0x00u,
          "brightness level 0 must be accepted as zero brightness");
    check(display_panel_build_brightness_command(&facts, 4095u, &command) ==
              DISPLAY_PANEL_OK &&
              command.data[1] == 0x0Fu && command.data[2] == 0xFFu,
          "brightness max 4095 must encode big-endian 0F FF");

    command = sentinel;
    check(display_panel_build_brightness_command(&facts, 255u, &command) ==
              DISPLAY_PANEL_ERR_BRIGHTNESS_RANGE,
          "brightness below bl-min-level must be rejected");
    check(memcmp(&command, &sentinel, sizeof(command)) == 0,
          "failed brightness build must leave output untouched");
    check(display_panel_build_brightness_command(&facts, 4096u, &command) ==
              DISPLAY_PANEL_ERR_BRIGHTNESS_RANGE,
          "brightness above bl-max-level must be rejected");

    facts.brightness_max_level = 2047u;
    check(display_panel_build_brightness_command(&facts, 4095u, &command) ==
              DISPLAY_PANEL_ERR_BRIGHTNESS_RANGE,
          "brightness bound must come from facts, not a hard-coded constant");
}

static void test_sequences(void)
{
    struct display_panel_board_facts facts;
    struct display_panel_sequence on_sequence;
    struct display_panel_sequence off_sequence;
    struct display_panel_sequence sequence;
    struct display_panel_sequence sentinel;
    struct display_panel_sequence mutated;
    struct display_panel_command brightness_command;

    display_panel_get_board_facts(&facts);
    memset(&sentinel, 0x5A, sizeof(sentinel));

    check(display_panel_build_power_on_sequence(NULL, 256u, &on_sequence) ==
              DISPLAY_PANEL_ERR_INVALID_ARGUMENT,
          "NULL facts for power-on sequence must be rejected");
    check(display_panel_build_power_on_sequence(&facts, 256u, NULL) ==
              DISPLAY_PANEL_ERR_INVALID_ARGUMENT,
          "NULL power-on output must be rejected");
    on_sequence = sentinel;
    check(display_panel_build_power_on_sequence(&facts, 4096u, &on_sequence) ==
              DISPLAY_PANEL_ERR_BRIGHTNESS_RANGE,
          "power-on sequence must reject out-of-range brightness");
    check(memcmp(&on_sequence, &sentinel, sizeof(on_sequence)) == 0,
          "failed power-on build must leave output untouched");

    check(display_panel_build_power_on_sequence(&facts, 256u, &on_sequence) ==
              DISPLAY_PANEL_OK,
          "power-on sequence must build");
    check(on_sequence.kind == DISPLAY_PANEL_SEQUENCE_POWER_ON &&
              on_sequence.count == 3u,
          "power-on sequence must have kind POWER_ON and three commands");
    check(on_sequence.commands[0].data_type == DISPLAY_PANEL_DSI_DCS_LONG_WRITE &&
              on_sequence.commands[0].data[0] ==
                  DISPLAY_PANEL_DCS_SET_DISPLAY_BRIGHTNESS &&
              on_sequence.commands[0].data[1] == 0x01u &&
              on_sequence.commands[0].data[2] == 0x00u,
          "power-on command 0 must be DCS 0x51 brightness 01 00");
    check(on_sequence.commands[1].data_type ==
              DISPLAY_PANEL_DSI_DCS_SHORT_WRITE &&
              on_sequence.commands[1].data[0] ==
                  DISPLAY_PANEL_DCS_EXIT_SLEEP_MODE &&
              on_sequence.commands[1].wait_ms == facts.sleep_out_delay_ms,
          "power-on command 1 must be DCS 0x11 with sleep-out delay wait");
    check(on_sequence.commands[2].data_type ==
              DISPLAY_PANEL_DSI_DCS_SHORT_WRITE &&
              on_sequence.commands[2].data[0] ==
                  DISPLAY_PANEL_DCS_SET_DISPLAY_ON &&
              on_sequence.commands[2].wait_ms == 0u,
          "power-on command 2 must be DCS 0x29 with no wait");
    check(display_panel_validate_sequence(&facts, &on_sequence) ==
              DISPLAY_PANEL_OK,
          "built power-on sequence must validate");

    check(display_panel_build_power_off_sequence(&facts, &off_sequence) ==
              DISPLAY_PANEL_OK,
          "power-off sequence must build");
    check(off_sequence.kind == DISPLAY_PANEL_SEQUENCE_POWER_OFF &&
              off_sequence.count == 2u &&
              off_sequence.commands[0].data[0] ==
                  DISPLAY_PANEL_DCS_SET_DISPLAY_OFF &&
              off_sequence.commands[0].wait_ms == 0u &&
              off_sequence.commands[1].data[0] ==
                  DISPLAY_PANEL_DCS_ENTER_SLEEP_MODE &&
              off_sequence.commands[1].wait_ms == facts.sleep_in_delay_ms,
          "power-off sequence must be 0x28 wait 0 then 0x10 with sleep-in wait");
    check(display_panel_validate_sequence(&facts, &off_sequence) ==
              DISPLAY_PANEL_OK,
          "built power-off sequence must validate");

    check(display_panel_build_brightness_command(&facts, 2048u,
                                                  &brightness_command) ==
              DISPLAY_PANEL_OK,
          "brightness command for sequence test must build");
    memset(&sequence, 0, sizeof(sequence));
    sequence.kind = DISPLAY_PANEL_SEQUENCE_BRIGHTNESS;
    sequence.count = 1u;
    sequence.commands[0] = brightness_command;
    check(display_panel_validate_sequence(&facts, &sequence) == DISPLAY_PANEL_OK,
          "single brightness sequence must validate");

    check(display_panel_validate_sequence(NULL, &on_sequence) ==
              DISPLAY_PANEL_ERR_INVALID_ARGUMENT,
          "NULL facts for sequence validation must be rejected");
    check(display_panel_validate_sequence(&facts, NULL) ==
              DISPLAY_PANEL_ERR_INVALID_ARGUMENT,
          "NULL sequence must be rejected");

    mutated = on_sequence;
    mutated.kind = (enum display_panel_sequence_kind)99;
    check(display_panel_validate_sequence(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_SEQUENCE,
          "unknown sequence kind must be rejected");
    mutated = on_sequence;
    mutated.kind = DISPLAY_PANEL_SEQUENCE_POWER_ON;
    mutated.count = 0u;
    check(display_panel_validate_sequence(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_SEQUENCE,
          "empty sequence must be rejected");
    mutated = on_sequence;
    mutated.count = DISPLAY_PANEL_MAX_COMMANDS + 1u;
    check(display_panel_validate_sequence(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_SEQUENCE,
          "sequence count above bound must be rejected");

    mutated = on_sequence;
    mutated.commands[0] = mutated.commands[1];
    mutated.commands[1] = on_sequence.commands[0];
    check(display_panel_validate_sequence(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_SEQUENCE,
          "power-on must reject sleep out before brightness");
    mutated = on_sequence;
    mutated.commands[1] = on_sequence.commands[2];
    mutated.commands[2] = on_sequence.commands[1];
    check(display_panel_validate_sequence(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_SEQUENCE,
          "power-on must reject display on before sleep out");

    mutated = on_sequence;
    mutated.commands[1].wait_ms = (uint16_t)(facts.sleep_out_delay_ms - 1u);
    check(display_panel_validate_sequence(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_TIMING,
          "power-on must reject sleep-out wait shorter than panel delay");
    mutated = on_sequence;
    mutated.commands[1].wait_ms = 0u;
    check(display_panel_validate_sequence(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_TIMING,
          "power-on must reject zero sleep-out wait");

    mutated = on_sequence;
    mutated.commands[2].data[0] = DISPLAY_PANEL_DCS_SET_DISPLAY_OFF;
    check(display_panel_validate_sequence(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_SEQUENCE,
          "power-on must reject display off in place of display on");
    mutated = on_sequence;
    mutated.commands[2].data[0] = DISPLAY_PANEL_DCS_ENTER_SLEEP_MODE;
    mutated.commands[2].wait_ms = (uint16_t)facts.sleep_in_delay_ms;
    check(display_panel_validate_sequence(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_SEQUENCE,
          "power-on must reject sleep in command");
    mutated = on_sequence;
    mutated.commands[0].data[1] = 0x10u;
    mutated.commands[0].data[2] = 0x00u;
    check(display_panel_validate_sequence(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_BRIGHTNESS_RANGE,
          "power-on must reject brightness above facts max");
    mutated = on_sequence;
    mutated.commands[2].data_len = 2u;
    check(display_panel_validate_sequence(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_COMMAND_LENGTH,
          "sequence must reject invalid display-on command length");
    mutated = on_sequence;
    mutated.commands[0] = mutated.commands[1];
    check(display_panel_validate_sequence(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_SEQUENCE,
          "sequence must reject duplicate sleep-out command");

    mutated = off_sequence;
    mutated.commands[0] = off_sequence.commands[1];
    mutated.commands[1] = off_sequence.commands[0];
    check(display_panel_validate_sequence(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_SEQUENCE,
          "power-off must reject sleep in before display off");
    mutated = off_sequence;
    mutated.commands[1].wait_ms = (uint16_t)(facts.sleep_in_delay_ms - 1u);
    check(display_panel_validate_sequence(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_TIMING,
          "power-off must reject sleep-in wait shorter than panel delay");
    mutated = off_sequence;
    mutated.commands[0].data[0] = DISPLAY_PANEL_DCS_SET_DISPLAY_ON;
    check(display_panel_validate_sequence(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_SEQUENCE,
          "power-off must reject display on and missing display off");

    mutated = sequence;
    {
        static const uint8_t display_on[] = {
            DISPLAY_PANEL_DCS_SET_DISPLAY_ON,
        };

        mutated.commands[0] = make_command(
            DISPLAY_PANEL_DSI_DCS_SHORT_WRITE, 0u, 0u, display_on, 1u);
    }
    check(display_panel_validate_sequence(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_SEQUENCE,
          "brightness sequence must reject a non-brightness command");
    mutated = sequence;
    mutated.count = 2u;
    mutated.commands[1] = sequence.commands[0];
    check(display_panel_validate_sequence(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_SEQUENCE,
          "brightness sequence must reject duplicate brightness commands");
}

static void test_scanout(void)
{
    struct display_panel_board_facts facts;
    struct display_panel_scanout_config config;
    struct display_panel_scanout_config base;
    struct display_panel_scanout_config mutated;

    display_panel_get_board_facts(&facts);
    memset(&config, 0, sizeof(config));
    config.width = 1080u;
    config.height = 2340u;
    config.format = DISPLAY_PANEL_FMT_XRGB8888;
    config.stride_bytes = 4352u; /* ALIGN(1080, 32) * 4 */
    config.refresh_mode = DISPLAY_PANEL_REFRESH_TE;
    config.refresh_hz = 60u;
    config.h_front_porch = 64u;
    config.h_back_porch = 64u;
    config.h_pulse_width = 20u;
    config.v_front_porch = 64u;
    config.v_back_porch = 64u;
    config.v_pulse_width = 20u;
    base = config;

    check(display_panel_validate_scanout(NULL, &config) ==
              DISPLAY_PANEL_ERR_INVALID_ARGUMENT,
          "NULL facts for scanout must be rejected");
    check(display_panel_validate_scanout(&facts, NULL) ==
              DISPLAY_PANEL_ERR_INVALID_ARGUMENT,
          "NULL scanout config must be rejected");
    check(display_panel_validate_scanout(&facts, &config) == DISPLAY_PANEL_OK,
          "aligned XRGB8888 scanout must validate");

    mutated = base;
    mutated.format = DISPLAY_PANEL_FMT_RGB888;
    mutated.stride_bytes = 3264u; /* ALIGN(1080, 32) * 3 */
    check(display_panel_validate_scanout(&facts, &mutated) == DISPLAY_PANEL_OK,
          "aligned RGB888 scanout must validate");
    mutated.stride_bytes = 4608u;
    check(display_panel_validate_scanout(&facts, &mutated) == DISPLAY_PANEL_OK,
          "larger linear stride within ystride must validate");

    mutated = base;
    mutated.width = 1079u;
    check(display_panel_validate_scanout(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_RESOLUTION,
          "scanout width mismatch must be rejected");
    mutated = base;
    mutated.height = 2339u;
    check(display_panel_validate_scanout(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_RESOLUTION,
          "scanout height mismatch must be rejected");
    mutated = base;
    mutated.width = 0u;
    check(display_panel_validate_scanout(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_RESOLUTION,
          "zero scanout width must be rejected");

    mutated = base;
    mutated.format = (enum display_panel_pixel_format)99;
    check(display_panel_validate_scanout(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_FORMAT,
          "unknown scanout format must be rejected");
    mutated = base;
    mutated.format = DISPLAY_PANEL_FMT_RGB888;
    mutated.stride_bytes = 3264u;
    {
        struct display_panel_board_facts bpp18 = facts;

        bpp18.bpp = 18u;
        check(display_panel_validate_scanout(&bpp18, &mutated) ==
                  DISPLAY_PANEL_ERR_FORMAT,
              "scanout formats require 24 bpp panel facts");
    }

    mutated = base;
    mutated.stride_bytes = 4351u;
    check(display_panel_validate_scanout(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_STRIDE,
          "stride one byte below 32-pixel aligned pitch must be rejected");
    mutated = base;
    mutated.stride_bytes = 4320u; /* 1080 * 4, not 32-pixel aligned */
    check(display_panel_validate_scanout(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_STRIDE,
          "stride below 32-pixel row alignment must be rejected");
    mutated = base;
    mutated.format = DISPLAY_PANEL_FMT_RGB888;
    mutated.stride_bytes = 3240u; /* 1080 * 3, not 32-pixel aligned */
    check(display_panel_validate_scanout(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_STRIDE,
          "RGB888 stride below 32-pixel row alignment must be rejected");
    mutated = base;
    mutated.stride_bytes = 0u;
    check(display_panel_validate_scanout(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_STRIDE,
          "zero stride must be rejected");
    mutated = base;
    mutated.stride_bytes = DISPLAY_PANEL_MDP_MAX_YSTRIDE + 1u;
    check(display_panel_validate_scanout(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_STRIDE,
          "stride above 16-bit MDP ystride field must be rejected");

    mutated = base;
    mutated.refresh_mode = DISPLAY_PANEL_REFRESH_CONTINUOUS;
    check(display_panel_validate_scanout(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_REFRESH_MODE,
          "continuous refresh must be rejected when board TE is enabled");
    mutated = base;
    mutated.refresh_mode = (enum display_panel_refresh_mode)99;
    check(display_panel_validate_scanout(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_REFRESH_MODE,
          "unknown refresh mode must be rejected");
    {
        struct display_panel_board_facts no_te = facts;

        no_te.te_enabled = false;
        mutated = base;
        mutated.refresh_mode = DISPLAY_PANEL_REFRESH_CONTINUOUS;
        check(display_panel_validate_scanout(&no_te, &mutated) ==
                  DISPLAY_PANEL_OK,
              "continuous refresh must be allowed when board TE is disabled");
    }

    mutated = base;
    mutated.refresh_hz = 59u;
    check(display_panel_validate_scanout(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_REFRESH,
          "wrong refresh rate must be rejected");
    mutated = base;
    mutated.refresh_hz = 0u;
    check(display_panel_validate_scanout(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_REFRESH,
          "zero refresh rate must be rejected");

    mutated = base;
    mutated.h_front_porch = 63u;
    check(display_panel_validate_scanout(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_TIMING,
          "hfront porch mismatch must be rejected");
    mutated = base;
    mutated.h_back_porch = 63u;
    check(display_panel_validate_scanout(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_TIMING,
          "hback porch mismatch must be rejected");
    mutated = base;
    mutated.h_pulse_width = 19u;
    check(display_panel_validate_scanout(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_TIMING,
          "hsync pulse width mismatch must be rejected");
    mutated = base;
    mutated.v_front_porch = 63u;
    check(display_panel_validate_scanout(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_TIMING,
          "vfront porch mismatch must be rejected");
    mutated = base;
    mutated.v_back_porch = 63u;
    check(display_panel_validate_scanout(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_TIMING,
          "vback porch mismatch must be rejected");
    mutated = base;
    mutated.v_pulse_width = 19u;
    check(display_panel_validate_scanout(&facts, &mutated) ==
              DISPLAY_PANEL_ERR_TIMING,
          "vsync pulse width mismatch must be rejected");
}

int main(void)
{
    test_board_facts();
    test_command_validation();
    test_brightness_command();
    test_sequences();
    test_scanout();
    if (failures != 0) {
        fprintf(stderr, "display_panel_host: %d failure(s)\n", failures);
        return 1;
    }
    printf("display_panel_host: PASS\n");
    return 0;
}
