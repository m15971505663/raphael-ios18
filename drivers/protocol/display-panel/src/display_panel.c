/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable display panel / DSI command and scanout validation core.
 *
 * Sources and pending evidence are documented in include/display_panel.h and
 * README.md. This translation unit intentionally uses no MMIO, locks, IOKit,
 * allocation or libc calls.
 */
#include "display_panel.h"
#include "display_panel_facts.h"

__attribute__((used)) const char raphael_display_panel_marker[] =
    "raphael-ios18-display-panel-module";

static void clear_command(struct display_panel_command *command)
{
    size_t index;

    command->data_type = 0u;
    command->virtual_channel = 0u;
    command->wait_ms = 0u;
    command->data_len = 0u;
    for (index = 0u; index < DISPLAY_PANEL_MAX_COMMAND_DATA; index++) {
        command->data[index] = 0u;
    }
}

static void copy_command(struct display_panel_command *destination,
                         const struct display_panel_command *source)
{
    size_t index;

    destination->data_type = source->data_type;
    destination->virtual_channel = source->virtual_channel;
    destination->wait_ms = source->wait_ms;
    destination->data_len = source->data_len;
    for (index = 0u; index < DISPLAY_PANEL_MAX_COMMAND_DATA; index++) {
        destination->data[index] = source->data[index];
    }
}

static void clear_sequence(struct display_panel_sequence *sequence)
{
    size_t index;

    sequence->kind = DISPLAY_PANEL_SEQUENCE_POWER_ON;
    sequence->count = 0u;
    for (index = 0u; index < DISPLAY_PANEL_MAX_COMMANDS; index++) {
        clear_command(&sequence->commands[index]);
    }
}

static void copy_sequence(struct display_panel_sequence *destination,
                          const struct display_panel_sequence *source)
{
    size_t index;

    destination->kind = source->kind;
    destination->count = source->count;
    for (index = 0u; index < DISPLAY_PANEL_MAX_COMMANDS; index++) {
        copy_command(&destination->commands[index], &source->commands[index]);
    }
}

static enum display_panel_status
set_short_write(struct display_panel_command *command,
                uint8_t opcode,
                uint16_t wait_ms)
{
    clear_command(command);
    command->data_type = DISPLAY_PANEL_DSI_DCS_SHORT_WRITE;
    command->data_len = 1u;
    command->wait_ms = wait_ms;
    command->data[0] = opcode;
    return DISPLAY_PANEL_OK;
}

enum display_panel_status
display_panel_get_board_facts(struct display_panel_board_facts *out)
{
    if (out == NULL) {
        return DISPLAY_PANEL_ERR_INVALID_ARGUMENT;
    }
    out->width = DISPLAY_PANEL_FACT_WIDTH;
    out->height = DISPLAY_PANEL_FACT_HEIGHT;
    out->bpp = DISPLAY_PANEL_FACT_BPP;
    out->dsi_lanes = DISPLAY_PANEL_FACT_DSI_LANES;
    out->interface_mode = DISPLAY_PANEL_FACT_INTERFACE_MODE;
    out->vddio_uv = DISPLAY_PANEL_FACT_VDDIO_UV;
    out->vcie_uv = DISPLAY_PANEL_FACT_VCIE_UV;
    out->reset_gpio = DISPLAY_PANEL_FACT_RESET_GPIO;
    out->te_gpio = DISPLAY_PANEL_FACT_TE_GPIO;
    out->brightness_min_level = DISPLAY_PANEL_FACT_BRIGHTNESS_MIN_LEVEL;
    out->brightness_max_level = DISPLAY_PANEL_FACT_BRIGHTNESS_MAX_LEVEL;
    out->brightness_remap_max_level =
        DISPLAY_PANEL_FACT_BRIGHTNESS_REMAP_MAX_LEVEL;
    out->reset_assert_ms = DISPLAY_PANEL_FACT_RESET_ASSERT_MS;
    out->reset_deassert_ms = DISPLAY_PANEL_FACT_RESET_DEASSERT_MS;
    out->sleep_out_delay_ms = DISPLAY_PANEL_FACT_SLEEP_OUT_DELAY_MS;
    out->sleep_in_delay_ms = DISPLAY_PANEL_FACT_SLEEP_IN_DELAY_MS;
    out->refresh_hz = DISPLAY_PANEL_FACT_REFRESH_HZ;
    out->panel_clock_hz = DISPLAY_PANEL_FACT_PANEL_CLOCK_HZ;
    out->h_front_porch = DISPLAY_PANEL_FACT_H_FRONT_PORCH;
    out->h_back_porch = DISPLAY_PANEL_FACT_H_BACK_PORCH;
    out->h_pulse_width = DISPLAY_PANEL_FACT_H_PULSE_WIDTH;
    out->v_front_porch = DISPLAY_PANEL_FACT_V_FRONT_PORCH;
    out->v_back_porch = DISPLAY_PANEL_FACT_V_BACK_PORCH;
    out->v_pulse_width = DISPLAY_PANEL_FACT_V_PULSE_WIDTH;
    out->te_enabled = DISPLAY_PANEL_FACT_TE_ENABLED != 0u;
    return DISPLAY_PANEL_OK;
}

enum display_panel_status
display_panel_validate_board_facts(const struct display_panel_board_facts *facts)
{
    if (facts == NULL) {
        return DISPLAY_PANEL_ERR_INVALID_ARGUMENT;
    }
    if (facts->width == 0u || facts->height == 0u ||
        facts->width > DISPLAY_PANEL_MDP_MAX_WIDTH ||
        facts->height > DISPLAY_PANEL_MDP_MAX_HEIGHT) {
        return DISPLAY_PANEL_ERR_RESOLUTION;
    }
    if (facts->bpp != 16u && facts->bpp != 18u && facts->bpp != 24u) {
        return DISPLAY_PANEL_ERR_FORMAT;
    }
    if (facts->dsi_lanes == 0u || facts->dsi_lanes > 4u) {
        return DISPLAY_PANEL_ERR_LANES;
    }
    if (facts->interface_mode != DISPLAY_PANEL_INTERFACE_CMD &&
        facts->interface_mode != DISPLAY_PANEL_INTERFACE_VIDEO) {
        return DISPLAY_PANEL_ERR_INVALID_ARGUMENT;
    }
    if (facts->vddio_uv == 0u || facts->vcie_uv == 0u) {
        return DISPLAY_PANEL_ERR_POWER;
    }
    if (facts->brightness_max_level == 0u ||
        facts->brightness_min_level > facts->brightness_max_level) {
        return DISPLAY_PANEL_ERR_BRIGHTNESS_RANGE;
    }
    if (facts->reset_assert_ms == 0u || facts->reset_deassert_ms == 0u ||
        facts->sleep_out_delay_ms == 0u || facts->sleep_in_delay_ms == 0u ||
        facts->sleep_out_delay_ms > 0xFFFFu ||
        facts->sleep_in_delay_ms > 0xFFFFu ||
        facts->refresh_hz == 0u || facts->panel_clock_hz == 0u ||
        facts->h_pulse_width == 0u || facts->v_pulse_width == 0u) {
        return DISPLAY_PANEL_ERR_TIMING;
    }
    return DISPLAY_PANEL_OK;
}

static bool brightness_level_valid(const struct display_panel_board_facts *facts,
                                   uint16_t level)
{
    if (level == 0u) {
        return true;
    }
    return level >= facts->brightness_min_level &&
           level <= facts->brightness_max_level;
}

enum display_panel_status
display_panel_validate_command(const struct display_panel_command *command)
{
    if (command == NULL) {
        return DISPLAY_PANEL_ERR_INVALID_ARGUMENT;
    }
    if (command->virtual_channel > DISPLAY_PANEL_DSI_VC_MAX) {
        return DISPLAY_PANEL_ERR_VIRTUAL_CHANNEL;
    }
    if (command->data_len == 0u ||
        command->data_len > DISPLAY_PANEL_MAX_COMMAND_DATA) {
        return DISPLAY_PANEL_ERR_COMMAND_LENGTH;
    }
    switch (command->data_type) {
    case DISPLAY_PANEL_DSI_DCS_SHORT_WRITE:
        if (command->data_len != 1u) {
            return DISPLAY_PANEL_ERR_COMMAND_LENGTH;
        }
        break;
    case DISPLAY_PANEL_DSI_DCS_SHORT_WRITE_PARAM:
        if (command->data_len != 2u) {
            return DISPLAY_PANEL_ERR_COMMAND_LENGTH;
        }
        break;
    case DISPLAY_PANEL_DSI_DCS_LONG_WRITE:
        if (command->data_len < 3u) {
            return DISPLAY_PANEL_ERR_COMMAND_LENGTH;
        }
        break;
    default:
        return DISPLAY_PANEL_ERR_UNSUPPORTED_COMMAND;
    }
    switch (command->data[0]) {
    case DISPLAY_PANEL_DCS_ENTER_SLEEP_MODE:
    case DISPLAY_PANEL_DCS_EXIT_SLEEP_MODE:
    case DISPLAY_PANEL_DCS_SET_DISPLAY_OFF:
    case DISPLAY_PANEL_DCS_SET_DISPLAY_ON:
        if (command->data_type != DISPLAY_PANEL_DSI_DCS_SHORT_WRITE ||
            command->data_len != 1u) {
            return DISPLAY_PANEL_ERR_COMMAND_LENGTH;
        }
        break;
    case DISPLAY_PANEL_DCS_SET_DISPLAY_BRIGHTNESS:
        if (command->data_type != DISPLAY_PANEL_DSI_DCS_LONG_WRITE ||
            command->data_len != 3u) {
            return DISPLAY_PANEL_ERR_COMMAND_LENGTH;
        }
        break;
    default:
        break;
    }
    return DISPLAY_PANEL_OK;
}

enum display_panel_status
display_panel_build_brightness_command(const struct display_panel_board_facts *facts,
                                       uint16_t level,
                                       struct display_panel_command *out)
{
    struct display_panel_command command;
    enum display_panel_status status;

    if (facts == NULL || out == NULL) {
        return DISPLAY_PANEL_ERR_INVALID_ARGUMENT;
    }
    status = display_panel_validate_board_facts(facts);
    if (status != DISPLAY_PANEL_OK) {
        return status;
    }
    if (!brightness_level_valid(facts, level)) {
        return DISPLAY_PANEL_ERR_BRIGHTNESS_RANGE;
    }
    clear_command(&command);
    command.data_type = DISPLAY_PANEL_DSI_DCS_LONG_WRITE;
    command.data_len = 3u;
    command.data[0] = DISPLAY_PANEL_DCS_SET_DISPLAY_BRIGHTNESS;
    /* Big-endian 16-bit payload: panel dtsi:103 51 01 00, mainline
     * mipi_dsi_dcs_set_display_brightness_large (drm_mipi_dsi.c:1421-1433). */
    command.data[1] = (uint8_t)((level >> 8) & 0xFFu);
    command.data[2] = (uint8_t)(level & 0xFFu);
    status = display_panel_validate_command(&command);
    if (status != DISPLAY_PANEL_OK) {
        return status;
    }
    copy_command(out, &command);
    return DISPLAY_PANEL_OK;
}

enum display_panel_status
display_panel_build_power_on_sequence(const struct display_panel_board_facts *facts,
                                      uint16_t brightness_level,
                                      struct display_panel_sequence *out)
{
    struct display_panel_sequence sequence;
    enum display_panel_status status;

    if (facts == NULL || out == NULL) {
        return DISPLAY_PANEL_ERR_INVALID_ARGUMENT;
    }
    status = display_panel_validate_board_facts(facts);
    if (status != DISPLAY_PANEL_OK) {
        return status;
    }
    clear_sequence(&sequence);
    sequence.kind = DISPLAY_PANEL_SEQUENCE_POWER_ON;
    status = display_panel_build_brightness_command(
        facts, brightness_level, &sequence.commands[0]);
    if (status != DISPLAY_PANEL_OK) {
        return status;
    }
    status = set_short_write(&sequence.commands[1],
                             DISPLAY_PANEL_DCS_EXIT_SLEEP_MODE,
                             (uint16_t)facts->sleep_out_delay_ms);
    if (status != DISPLAY_PANEL_OK) {
        return status;
    }
    status = set_short_write(&sequence.commands[2],
                             DISPLAY_PANEL_DCS_SET_DISPLAY_ON, 0u);
    if (status != DISPLAY_PANEL_OK) {
        return status;
    }
    sequence.count = 3u;
    status = display_panel_validate_sequence(facts, &sequence);
    if (status != DISPLAY_PANEL_OK) {
        return status;
    }
    copy_sequence(out, &sequence);
    return DISPLAY_PANEL_OK;
}

enum display_panel_status
display_panel_build_power_off_sequence(const struct display_panel_board_facts *facts,
                                       struct display_panel_sequence *out)
{
    struct display_panel_sequence sequence;
    enum display_panel_status status;

    if (facts == NULL || out == NULL) {
        return DISPLAY_PANEL_ERR_INVALID_ARGUMENT;
    }
    status = display_panel_validate_board_facts(facts);
    if (status != DISPLAY_PANEL_OK) {
        return status;
    }
    clear_sequence(&sequence);
    sequence.kind = DISPLAY_PANEL_SEQUENCE_POWER_OFF;
    status = set_short_write(&sequence.commands[0],
                             DISPLAY_PANEL_DCS_SET_DISPLAY_OFF, 0u);
    if (status != DISPLAY_PANEL_OK) {
        return status;
    }
    status = set_short_write(&sequence.commands[1],
                             DISPLAY_PANEL_DCS_ENTER_SLEEP_MODE,
                             (uint16_t)facts->sleep_in_delay_ms);
    if (status != DISPLAY_PANEL_OK) {
        return status;
    }
    sequence.count = 2u;
    status = display_panel_validate_sequence(facts, &sequence);
    if (status != DISPLAY_PANEL_OK) {
        return status;
    }
    copy_sequence(out, &sequence);
    return DISPLAY_PANEL_OK;
}

enum display_panel_status
display_panel_validate_sequence(const struct display_panel_board_facts *facts,
                                const struct display_panel_sequence *sequence)
{
    int index_brightness = -1;
    int index_sleep_out = -1;
    int index_display_on = -1;
    int index_display_off = -1;
    int index_sleep_in = -1;
    size_t index;
    enum display_panel_status status;

    if (facts == NULL || sequence == NULL) {
        return DISPLAY_PANEL_ERR_INVALID_ARGUMENT;
    }
    status = display_panel_validate_board_facts(facts);
    if (status != DISPLAY_PANEL_OK) {
        return status;
    }
    if (sequence->kind != DISPLAY_PANEL_SEQUENCE_POWER_ON &&
        sequence->kind != DISPLAY_PANEL_SEQUENCE_POWER_OFF &&
        sequence->kind != DISPLAY_PANEL_SEQUENCE_BRIGHTNESS) {
        return DISPLAY_PANEL_ERR_SEQUENCE;
    }
    if (sequence->count == 0u || sequence->count > DISPLAY_PANEL_MAX_COMMANDS) {
        return DISPLAY_PANEL_ERR_SEQUENCE;
    }
    for (index = 0u; index < sequence->count; index++) {
        const struct display_panel_command *command = &sequence->commands[index];

        status = display_panel_validate_command(command);
        if (status != DISPLAY_PANEL_OK) {
            return status;
        }
        if (command->data[0] == DISPLAY_PANEL_DCS_SET_DISPLAY_BRIGHTNESS) {
            uint16_t level = (uint16_t)(((uint16_t)command->data[1] << 8) |
                                        (uint16_t)command->data[2]);
            if (index_brightness >= 0) {
                return DISPLAY_PANEL_ERR_SEQUENCE;
            }
            if (!brightness_level_valid(facts, level)) {
                return DISPLAY_PANEL_ERR_BRIGHTNESS_RANGE;
            }
            index_brightness = (int)index;
            continue;
        }
        if (command->data[0] == DISPLAY_PANEL_DCS_EXIT_SLEEP_MODE) {
            if (index_sleep_out >= 0) {
                return DISPLAY_PANEL_ERR_SEQUENCE;
            }
            if (command->wait_ms < facts->sleep_out_delay_ms) {
                return DISPLAY_PANEL_ERR_TIMING;
            }
            index_sleep_out = (int)index;
            continue;
        }
        if (command->data[0] == DISPLAY_PANEL_DCS_SET_DISPLAY_ON) {
            if (index_display_on >= 0) {
                return DISPLAY_PANEL_ERR_SEQUENCE;
            }
            index_display_on = (int)index;
            continue;
        }
        if (command->data[0] == DISPLAY_PANEL_DCS_SET_DISPLAY_OFF) {
            if (index_display_off >= 0) {
                return DISPLAY_PANEL_ERR_SEQUENCE;
            }
            index_display_off = (int)index;
            continue;
        }
        if (command->data[0] == DISPLAY_PANEL_DCS_ENTER_SLEEP_MODE) {
            if (index_sleep_in >= 0) {
                return DISPLAY_PANEL_ERR_SEQUENCE;
            }
            if (command->wait_ms < facts->sleep_in_delay_ms) {
                return DISPLAY_PANEL_ERR_TIMING;
            }
            index_sleep_in = (int)index;
        }
    }
    switch (sequence->kind) {
    case DISPLAY_PANEL_SEQUENCE_POWER_ON:
        if (index_brightness < 0 || index_sleep_out < 0 ||
            index_display_on < 0 || index_display_off >= 0 || index_sleep_in >= 0) {
            return DISPLAY_PANEL_ERR_SEQUENCE;
        }
        if (!(index_brightness < index_sleep_out &&
              index_sleep_out < index_display_on)) {
            return DISPLAY_PANEL_ERR_SEQUENCE;
        }
        return DISPLAY_PANEL_OK;
    case DISPLAY_PANEL_SEQUENCE_POWER_OFF:
        if (index_display_off < 0 || index_sleep_in < 0 ||
            index_brightness >= 0 || index_sleep_out >= 0 ||
            index_display_on >= 0) {
            return DISPLAY_PANEL_ERR_SEQUENCE;
        }
        if (!(index_display_off < index_sleep_in)) {
            return DISPLAY_PANEL_ERR_SEQUENCE;
        }
        return DISPLAY_PANEL_OK;
    case DISPLAY_PANEL_SEQUENCE_BRIGHTNESS:
        if (sequence->count != 1u || index_brightness != 0) {
            return DISPLAY_PANEL_ERR_SEQUENCE;
        }
        return DISPLAY_PANEL_OK;
    default:
        return DISPLAY_PANEL_ERR_SEQUENCE;
    }
}

enum display_panel_status
display_panel_validate_scanout(const struct display_panel_board_facts *facts,
                               const struct display_panel_scanout_config *config)
{
    uint32_t bytes_per_pixel;
    uint32_t aligned_width;
    uint64_t required_stride;
    enum display_panel_status status;

    if (facts == NULL || config == NULL) {
        return DISPLAY_PANEL_ERR_INVALID_ARGUMENT;
    }
    status = display_panel_validate_board_facts(facts);
    if (status != DISPLAY_PANEL_OK) {
        return status;
    }
    if (config->width == 0u || config->height == 0u ||
        config->width > DISPLAY_PANEL_MDP_MAX_WIDTH ||
        config->height > DISPLAY_PANEL_MDP_MAX_HEIGHT ||
        config->width != facts->width || config->height != facts->height) {
        return DISPLAY_PANEL_ERR_RESOLUTION;
    }
    switch (config->format) {
    case DISPLAY_PANEL_FMT_XRGB8888:
        bytes_per_pixel = 4u;
        break;
    case DISPLAY_PANEL_FMT_RGB888:
        bytes_per_pixel = 3u;
        break;
    default:
        return DISPLAY_PANEL_ERR_FORMAT;
    }
    if (facts->bpp != 24u) {
        return DISPLAY_PANEL_ERR_FORMAT;
    }
    aligned_width = ((config->width + DISPLAY_PANEL_ROW_ALIGN_PIXELS - 1u) /
                     DISPLAY_PANEL_ROW_ALIGN_PIXELS) *
                    DISPLAY_PANEL_ROW_ALIGN_PIXELS;
    required_stride = (uint64_t)aligned_width * bytes_per_pixel;
    if ((uint64_t)config->stride_bytes < required_stride ||
        config->stride_bytes > DISPLAY_PANEL_MDP_MAX_YSTRIDE) {
        return DISPLAY_PANEL_ERR_STRIDE;
    }
    if (config->refresh_mode != DISPLAY_PANEL_REFRESH_TE &&
        config->refresh_mode != DISPLAY_PANEL_REFRESH_CONTINUOUS) {
        return DISPLAY_PANEL_ERR_REFRESH_MODE;
    }
    if (facts->te_enabled && config->refresh_mode != DISPLAY_PANEL_REFRESH_TE) {
        return DISPLAY_PANEL_ERR_REFRESH_MODE;
    }
    if (config->refresh_hz == 0u || config->refresh_hz != facts->refresh_hz) {
        return DISPLAY_PANEL_ERR_REFRESH;
    }
    if (config->h_front_porch != facts->h_front_porch ||
        config->h_back_porch != facts->h_back_porch ||
        config->h_pulse_width != facts->h_pulse_width ||
        config->v_front_porch != facts->v_front_porch ||
        config->v_back_porch != facts->v_back_porch ||
        config->v_pulse_width != facts->v_pulse_width) {
        return DISPLAY_PANEL_ERR_TIMING;
    }
    return DISPLAY_PANEL_OK;
}
