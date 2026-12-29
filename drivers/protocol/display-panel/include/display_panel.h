/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable display panel / DSI command and scanout validation core for the
 * raphael-ios18 display subsystem.
 *
 * Pure C11 logic: no MMIO, no locking, no IOKit, no allocation and no libc
 * calls. Board facts are supplied by display_panel_facts.h (mirrored from
 * boards/raphael/board.toml [display] and test-synced); kernel glue will
 * translate the validated command/sequence/scanout structures into DSI/MDP
 * register writes.
 *
 * Protocol constants are from the pinned mainline Linux commit
 * adc218676eef25575469234709c2d87185ca223a (pins/linux-reference.toml):
 *   - include/video/mipi_display.h:36-37,46-47 DSI DCS short/long write types;
 *   - include/video/mipi_display.h:95-96,104-105,128 DCS sleep/display/brightness;
 *   - drivers/gpu/drm/drm_mipi_dsi.c:548-576 channel and packet length rules;
 *   - drivers/gpu/drm/drm_mipi_dsi.c:885-913 DCS write type chosen by length;
 *   - drivers/gpu/drm/drm_mipi_dsi.c:1413-1434 big-endian 16-bit brightness;
 *   - drivers/gpu/drm/msm/msm_drv.h:525-530 32-pixel MDP pitch alignment;
 *   - drivers/gpu/drm/msm/disp/dpu1/dpu_formats.c:16-17,259-263 DPU max image;
 *   - drivers/gpu/drm/msm/disp/dpu1/dpu_formats.c:191-194,236-239 plane pitch;
 *   - drivers/gpu/drm/msm/disp/dpu1/dpu_hw_sspp.c:472-497 16-bit ystride field;
 *   - include/uapi/drm/drm_fourcc.h:189,193 and drivers/gpu/drm/drm_fourcc.c:197-199
 *     RGB888/XRGB8888 format and bytes-per-pixel definitions;
 *   - drivers/gpu/drm/msm/dsi/dsi_host.c:548-591 pixel/byte clock relation and
 *     drivers/gpu/drm/msm/dsi/dsi_host.c:1696-1719 one-to-four data lanes;
 *   - include/drm/drm_mipi_dsi.h:234-248 DSI pixel format bpp values.
 */
#ifndef RAPHAEL_DISPLAY_PANEL_H
#define RAPHAEL_DISPLAY_PANEL_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* MIPI DSI DCS write packet types (include/video/mipi_display.h:36-37,47). */
#define DISPLAY_PANEL_DSI_DCS_SHORT_WRITE       0x05u
#define DISPLAY_PANEL_DSI_DCS_SHORT_WRITE_PARAM 0x15u
#define DISPLAY_PANEL_DSI_DCS_LONG_WRITE        0x39u

/* MIPI DSI virtual channel field is 2 bits (drm_mipi_dsi.c:548-552). */
#define DISPLAY_PANEL_DSI_VC_MAX 3u
/* DSI long packet word count is 16-bit (drm_mipi_dsi.c:556-568). */
#define DISPLAY_PANEL_DSI_MAX_PAYLOAD 0xFFFFu

/* MIPI DCS command opcodes (include/video/mipi_display.h:95-96,104-105,128). */
#define DISPLAY_PANEL_DCS_ENTER_SLEEP_MODE       0x10u
#define DISPLAY_PANEL_DCS_EXIT_SLEEP_MODE        0x11u
#define DISPLAY_PANEL_DCS_SET_DISPLAY_OFF        0x28u
#define DISPLAY_PANEL_DCS_SET_DISPLAY_ON         0x29u
#define DISPLAY_PANEL_DCS_SET_DISPLAY_BRIGHTNESS 0x51u

/* MDP scanout rules (msm_drv.h:525-530, dpu_formats.c:16-17, dpu_hw_sspp.c:472-477). */
#define DISPLAY_PANEL_ROW_ALIGN_PIXELS 32u
#define DISPLAY_PANEL_MDP_MAX_WIDTH    0x3FFFu
#define DISPLAY_PANEL_MDP_MAX_HEIGHT   0x3FFFu
#define DISPLAY_PANEL_MDP_MAX_YSTRIDE  0xFFFFu

/*
 * Structural bounds (not hardware values): the minimal power sequence has at
 * most 3 commands and the longest pinned raphael panel command payload is the
 * 44-byte 0xBB command (panel dtsi:90), so 64 bytes covers known sequences.
 */
#define DISPLAY_PANEL_MAX_COMMANDS    8u
#define DISPLAY_PANEL_MAX_COMMAND_DATA 64u

#if defined(__cplusplus)
static_assert(DISPLAY_PANEL_DCS_EXIT_SLEEP_MODE != DISPLAY_PANEL_DCS_SET_DISPLAY_ON,
              "DCS opcodes must stay distinct");
#else
_Static_assert(DISPLAY_PANEL_DCS_EXIT_SLEEP_MODE != DISPLAY_PANEL_DCS_SET_DISPLAY_ON,
               "DCS opcodes must stay distinct");
_Static_assert(DISPLAY_PANEL_DSI_DCS_SHORT_WRITE != DISPLAY_PANEL_DSI_DCS_LONG_WRITE,
               "DSI DCS packet types must stay distinct");
_Static_assert(DISPLAY_PANEL_MAX_COMMAND_DATA <= DISPLAY_PANEL_DSI_MAX_PAYLOAD,
               "inline command payload bound must fit DSI payload field");
#endif

enum display_panel_status {
    DISPLAY_PANEL_OK = 0,
    DISPLAY_PANEL_ERR_INVALID_ARGUMENT = 1,
    DISPLAY_PANEL_ERR_UNSUPPORTED_COMMAND = 2,
    DISPLAY_PANEL_ERR_COMMAND_LENGTH = 3,
    DISPLAY_PANEL_ERR_VIRTUAL_CHANNEL = 4,
    DISPLAY_PANEL_ERR_BRIGHTNESS_RANGE = 5,
    DISPLAY_PANEL_ERR_SEQUENCE = 6,
    DISPLAY_PANEL_ERR_TIMING = 7,
    DISPLAY_PANEL_ERR_RESOLUTION = 8,
    DISPLAY_PANEL_ERR_FORMAT = 9,
    DISPLAY_PANEL_ERR_STRIDE = 10,
    DISPLAY_PANEL_ERR_REFRESH_MODE = 11,
    DISPLAY_PANEL_ERR_REFRESH = 12,
    DISPLAY_PANEL_ERR_LANES = 13,
    DISPLAY_PANEL_ERR_POWER = 14,
};

enum display_panel_interface_mode {
    DISPLAY_PANEL_INTERFACE_CMD = 0,
    DISPLAY_PANEL_INTERFACE_VIDEO = 1,
};

enum display_panel_pixel_format {
    DISPLAY_PANEL_FMT_XRGB8888 = 0,
    DISPLAY_PANEL_FMT_RGB888 = 1,
};

enum display_panel_refresh_mode {
    DISPLAY_PANEL_REFRESH_TE = 0,
    DISPLAY_PANEL_REFRESH_CONTINUOUS = 1,
};

enum display_panel_sequence_kind {
    DISPLAY_PANEL_SEQUENCE_POWER_ON = 0,
    DISPLAY_PANEL_SEQUENCE_POWER_OFF = 1,
    DISPLAY_PANEL_SEQUENCE_BRIGHTNESS = 2,
};

/*
 * Board facts mirrored from boards/raphael/board.toml [display] via
 * display_panel_facts.h. Keeping the facts in a struct lets host tests pass
 * mutated values and verifies that the logic never duplicates board numbers.
 */
struct display_panel_board_facts {
    uint32_t width;
    uint32_t height;
    uint32_t bpp;
    uint32_t dsi_lanes;
    enum display_panel_interface_mode interface_mode;
    uint32_t vddio_uv;
    uint32_t vcie_uv;
    uint32_t reset_gpio;
    uint32_t te_gpio;
    uint16_t brightness_min_level;
    uint16_t brightness_max_level;
    uint16_t brightness_remap_max_level;
    uint32_t reset_assert_ms;
    uint32_t reset_deassert_ms;
    uint32_t sleep_out_delay_ms;
    uint32_t sleep_in_delay_ms;
    uint32_t refresh_hz;
    uint32_t panel_clock_hz;
    uint32_t h_front_porch;
    uint32_t h_back_porch;
    uint32_t h_pulse_width;
    uint32_t v_front_porch;
    uint32_t v_back_porch;
    uint32_t v_pulse_width;
    bool te_enabled;
};

struct display_panel_command {
    uint8_t data_type;
    uint8_t virtual_channel;
    uint16_t wait_ms;
    uint16_t data_len;
    uint8_t data[DISPLAY_PANEL_MAX_COMMAND_DATA];
};

struct display_panel_sequence {
    enum display_panel_sequence_kind kind;
    size_t count;
    struct display_panel_command commands[DISPLAY_PANEL_MAX_COMMANDS];
};

struct display_panel_scanout_config {
    uint32_t width;
    uint32_t height;
    enum display_panel_pixel_format format;
    uint32_t stride_bytes;
    enum display_panel_refresh_mode refresh_mode;
    uint32_t refresh_hz;
    uint32_t h_front_porch;
    uint32_t h_back_porch;
    uint32_t h_pulse_width;
    uint32_t v_front_porch;
    uint32_t v_back_porch;
    uint32_t v_pulse_width;
};

/* Fill *out with the compile-time board facts and return DISPLAY_PANEL_OK. */
enum display_panel_status
display_panel_get_board_facts(struct display_panel_board_facts *out);

/* Validate board facts (resolution, format, brightness, delays, TE mode). */
enum display_panel_status
display_panel_validate_board_facts(const struct display_panel_board_facts *facts);

/*
 * Validate one DSI DCS write command: canonical packet type vs data length
 * (drm_mipi_dsi.c:885-913), virtual channel 0..3, known DCS command lengths
 * (1-byte sleep/display on/off, 3-byte 0x51 brightness) and non-zero length.
 */
enum display_panel_status
display_panel_validate_command(const struct display_panel_command *command);

/*
 * Build the DCS 0x51 brightness command: long write (0x39), 3 bytes
 * {0x51, level >> 8, level & 0xff} (big-endian per mainline
 * mipi_dsi_dcs_set_display_brightness_large and panel dtsi:103), wait 0.
 * level 0 or brightness_min_level..brightness_max_level is accepted.
 * On error *out is left untouched.
 */
enum display_panel_status
display_panel_build_brightness_command(const struct display_panel_board_facts *facts,
                                       uint16_t level,
                                       struct display_panel_command *out);

/*
 * Build the minimal power-on sequence in pinned panel dtsi order
 * (panel dtsi:103,105,107): brightness 0x51, sleep out 0x11 with
 * sleep_out_delay_ms wait, display on 0x29. On error *out is untouched.
 */
enum display_panel_status
display_panel_build_power_on_sequence(const struct display_panel_board_facts *facts,
                                      uint16_t brightness_level,
                                      struct display_panel_sequence *out);

/*
 * Build the minimal power-off sequence (panel dtsi:109-110): display off
 * 0x28 wait 0, sleep in 0x10 with sleep_in_delay_ms wait.
 * On error *out is untouched.
 */
enum display_panel_status
display_panel_build_power_off_sequence(const struct display_panel_board_facts *facts,
                                       struct display_panel_sequence *out);

/*
 * Validate a sequence against board facts:
 *   POWER_ON:   exactly one 0x51, 0x11, 0x29 in that order, no 0x28/0x10,
 *               brightness level within range, 0x11 wait >= sleep_out_delay_ms;
 *   POWER_OFF:  exactly one 0x28 then 0x10, no 0x51/0x11/0x29,
 *               0x10 wait >= sleep_in_delay_ms;
 *   BRIGHTNESS: exactly one 0x51 command with an in-range level.
 */
enum display_panel_status
display_panel_validate_sequence(const struct display_panel_board_facts *facts,
                                const struct display_panel_sequence *sequence);

/*
 * Validate an MDP scanout configuration against board facts:
 *   - width/height match facts and are <= DPU max 0x3FFF;
 *   - format is XRGB8888 (4 bytes/pixel) or RGB888 (3 bytes/pixel) with 24 bpp;
 *   - stride >= bytes_per_pixel * ALIGN(width, 32) and <= 16-bit ystride max
 *     (msm_drv.h:525-530, dpu_formats.c:191-194,236-239, dpu_hw_sspp.c:472-497);
 *   - refresh_mode is TE when board TE is enabled and refresh_hz matches facts;
 *   - h/v porch and pulse timings match the board facts.
 */
enum display_panel_status
display_panel_validate_scanout(const struct display_panel_board_facts *facts,
                               const struct display_panel_scanout_config *config);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_DISPLAY_PANEL_H */
