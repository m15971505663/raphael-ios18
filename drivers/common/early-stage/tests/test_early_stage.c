/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for the shared early stage display/codec (T-M1-31, T-M1-32,
 * T-M1-33, T-M1-34).
 *
 * Catches: board fact drift/overflow, wrong BGRX pixel encoding or RGBA
 * counterexample regression, duplicate or wrong logical RGB colors,
 * unbounded framebuffer writes into guard words, invalid view/stage writes
 * that still touch memory, failure stripe overwriting the last stage color,
 * failure stripe clamping/overflow, wrong/missing stage1 failure-reason
 * colors or failure band, fault record layout/CRC/bit-polarity/grid errors
 * (magic, fields, CRC, black/white cells, margins), XNU start.s/arm_init
 * marker colors not matching the documented BGRX map, and board-window
 * capacity cap bugs.
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "raphael_early_stage.h"

static int failures;

static void check(int condition, const char *defect)
{
    if (!condition) {
        fprintf(stderr, "FAIL: %s\n", defect);
        failures++;
    }
}

static int all_words_equal(const uint32_t *buffer, size_t words,
                           uint32_t value)
{
    size_t index;

    for (index = 0u; index < words; index++) {
        if (buffer[index] != value) {
            return 0;
        }
    }
    return 1;
}

static int guards_intact(const uint32_t *buffer, size_t guard_words,
                         uint32_t frame_words, uint32_t guard_value)
{
    size_t index;

    for (index = 0u; index < guard_words; index++) {
        if (buffer[index] != guard_value ||
            buffer[guard_words + frame_words + index] != guard_value) {
            return 0;
        }
    }
    return 1;
}

static void test_board_facts(void)
{
    check((uint64_t)RAPHAEL_EARLY_FB_WIDTH * 4u ==
              (uint64_t)RAPHAEL_EARLY_FB_STRIDE_BYTES,
          "board fact stride must equal width * 4 bytes (BGRX8888)");
    check((uint64_t)RAPHAEL_EARLY_FB_STRIDE_BYTES *
                  RAPHAEL_EARLY_FB_HEIGHT ==
              (uint64_t)RAPHAEL_EARLY_FB_FRAME_BYTES,
          "board fact frame bytes must equal stride * height");
    check((uint64_t)RAPHAEL_EARLY_FB_FRAME_BYTES <=
              (uint64_t)RAPHAEL_EARLY_FB_RESERVED_SIZE,
          "active frame must fit in reserved splash region");
    check((RAPHAEL_EARLY_FB_BASE & 0xfffu) == 0u,
          "early framebuffer base must be 4 KiB aligned");
    check(RAPHAEL_EARLY_FB_BPP == 32u &&
              RAPHAEL_EARLY_FB_FORMAT == RAPHAEL_EARLY_FB_FORMAT_BGRX8888,
          "early framebuffer format must be 32bpp BGRX8888");
    check(RAPHAEL_EARLY_FB_FAILURE_BAND_ROWS > 0u &&
              RAPHAEL_EARLY_FB_FAILURE_BAND_ROWS <
                  RAPHAEL_EARLY_FB_HEIGHT,
          "failure band must be smaller than the visible frame");
}

static void test_stage_colors_and_names(void)
{
    static const uint32_t expected_rgb[RAPHAEL_EARLY_STAGE_COUNT] = {
        0xffffffu, 0xffff00u, 0x00ffffu, 0x00ff00u,
        0x80ff80u, 0xff0080u, 0x80ff00u, 0x0080ffu,
        0x0000ffu, 0xff00ffu, 0xff8000u, 0x8000ffu,
        0x008080u, 0xff0000u,
    };
    static const uint32_t expected_word[RAPHAEL_EARLY_STAGE_COUNT] = {
        0xffffffffu, 0xffffff00u, 0xff00ffffu, 0xff00ff00u,
        0xff80ff80u, 0xffff0080u, 0xff80ff00u, 0xff0080ffu,
        0xff0000ffu, 0xffff00ffu, 0xffff8000u, 0xff8000ffu,
        0xff008080u, 0xffff0000u,
    };
    static const char *const expected_names[RAPHAEL_EARLY_STAGE_COUNT] = {
        "boot-entry", "boot-header-ok", "boot-payload-ok",
        "boot-stage1-ready", "boot-stage1-prepared",
        "xnu-start-entry", "xnu-start-map", "xnu-start-mmu-on",
        "xnu-boot-args", "xnu-clock-rpmh", "xnu-platform",
        "xnu-cpu", "xnu-ready", "failure",
    };
    unsigned int i;
    unsigned int j;

    for (i = 0u; i < (unsigned int)RAPHAEL_EARLY_STAGE_COUNT; i++) {
        uint32_t rgb = raphael_early_stage_rgb((enum raphael_early_stage)i);
        uint32_t color = raphael_early_stage_color((enum raphael_early_stage)i);
        const char *name =
            raphael_early_stage_name((enum raphael_early_stage)i);

        check(rgb == expected_rgb[i],
              "stage logical RGB table drifted from documented map");
        check(color == expected_word[i],
              "stage BGRX8888 word drifted from documented map");
        check(color == (0xff000000u | rgb),
              "stage word must be BGRX8888 encoding of logical RGB");
        check(color != 0u && (color >> 24) == 0xffu,
              "stage color must be opaque BGRX8888");
        check(name != NULL && name[0] != '\0' &&
                  strcmp(name, "unknown") != 0,
              "stage name missing");
        check(name != NULL && strcmp(name, expected_names[i]) == 0,
              "stage name drifted from documented map");
        for (j = i + 1u; j < (unsigned int)RAPHAEL_EARLY_STAGE_COUNT; j++) {
            check(color != raphael_early_stage_color(
                                (enum raphael_early_stage)j),
                  "stage colors must be unique");
        }
    }
    /* BGRX counterexample: logical red must not be the old RGBA word. */
    check(raphael_early_stage_rgb(RAPHAEL_EARLY_STAGE_FAILURE) == 0xff0000u,
          "failure logical RGB must be red 0xff0000");
    check(raphael_early_stage_color(RAPHAEL_EARLY_STAGE_FAILURE) == 0xffff0000u,
          "failure BGRX word must be 0xffff0000 (bytes 00 00 ff ff)");
    check(raphael_early_stage_color(RAPHAEL_EARLY_STAGE_FAILURE) != 0xff0000ffu,
          "old RGBA red word 0xff0000ff displays blue under BGRX scanout");
    check(raphael_early_stage_color(RAPHAEL_EARLY_STAGE_BOOT_HEADER_OK) ==
              0xffffff00u,
          "yellow BGRX word must be 0xffffff00 (bytes 00 ff ff ff)");
    check(raphael_early_stage_color(RAPHAEL_EARLY_STAGE_BOOT_PAYLOAD_OK) ==
              0xff00ffffu,
          "cyan BGRX word must be 0xff00ffff (bytes ff ff 00 ff)");
    check(raphael_early_stage_color(RAPHAEL_EARLY_STAGE_XNU_START_ENTRY) ==
              0xffff0080u,
          "start.s entry marker BGRX word must be 0xffff0080 (rose #ff0080)");
    check(raphael_early_stage_color(RAPHAEL_EARLY_STAGE_XNU_START_MAP) ==
              0xff80ff00u,
          "start.s mapping marker BGRX word must be 0xff80ff00 (lime #80ff00)");
    check(raphael_early_stage_color(RAPHAEL_EARLY_STAGE_XNU_START_MMU_ON) ==
              0xff0080ffu,
          "start.s MMU-on marker BGRX word must be 0xff0080ff (azure #0080ff)");
    check(raphael_early_stage_color(RAPHAEL_EARLY_STAGE_XNU_BOOT_ARGS) ==
              0xff0000ffu,
          "blue BGRX word must be 0xff0000ff (bytes ff 00 00 ff)");
    check(raphael_early_stage_color(RAPHAEL_EARLY_STAGE_XNU_PLATFORM) ==
              0xffff8000u,
          "orange BGRX word must be 0xffff8000 (bytes 00 80 ff ff)");
    check(raphael_early_stage_color(RAPHAEL_EARLY_STAGE_XNU_CPU) ==
              0xff8000ffu,
          "purple BGRX word must be 0xff8000ff (bytes ff 00 80 ff)");
    check(raphael_early_stage_color(RAPHAEL_EARLY_STAGE_XNU_READY) ==
              0xff008080u,
          "teal BGRX word must be 0xff008080 (bytes 80 80 00 ff)");
    {
        uint8_t bytes[4];
        uint32_t red_word = raphael_early_fb_encode_color(
            RAPHAEL_EARLY_FB_FORMAT_BGRX8888, 0xff0000u);
        bytes[0] = (uint8_t)(red_word & 0xffu);
        bytes[1] = (uint8_t)((red_word >> 8) & 0xffu);
        bytes[2] = (uint8_t)((red_word >> 16) & 0xffu);
        bytes[3] = (uint8_t)((red_word >> 24) & 0xffu);
        check(bytes[0] == 0x00u && bytes[1] == 0x00u &&
                  bytes[2] == 0xffu && bytes[3] == 0xffu,
              "BGRX red byte order must be [B=00,G=00,R=ff,A=ff]");
    }
    check(raphael_early_fb_encode_color(99u, 0xff0000u) == 0u,
          "unsupported pixel format must not encode a color");
    check(raphael_early_stage_color(RAPHAEL_EARLY_STAGE_COUNT) == 0u,
          "out-of-range stage color must return 0");
    check(raphael_early_stage_rgb(RAPHAEL_EARLY_STAGE_COUNT) == 0u,
          "out-of-range stage RGB must return 0");
    check(strcmp(raphael_early_stage_name(RAPHAEL_EARLY_STAGE_COUNT),
                 "unknown") == 0,
          "out-of-range stage name must be unknown");
}

static void test_failure_reasons(void)
{
    static const uint32_t expected_rgb[RAPHAEL_EARLY_FAILURE_COUNT] = {
        0x00ff00u, 0xa06080u, 0x608000u,
        0x400080u, 0x80a0ffu, 0xffc080u,
    };
    static const uint32_t expected_word[RAPHAEL_EARLY_FAILURE_COUNT] = {
        0xff00ff00u, 0xffa06080u, 0xff608000u,
        0xff400080u, 0xff80a0ffu, 0xffffc080u,
    };
    static const char *const names[RAPHAEL_EARLY_FAILURE_COUNT] = {
        "stage1-handoff", "stage1-validate", "stage1-runtime",
        "stage1-menu", "stage1-darwin", "stage1-mapping",
    };
    unsigned int i;
    unsigned int j;

    for (i = 0u; i < (unsigned int)RAPHAEL_EARLY_FAILURE_COUNT; i++) {
        uint32_t rgb =
            raphael_early_failure_rgb((enum raphael_early_failure_reason)i);
        uint32_t color =
            raphael_early_failure_color((enum raphael_early_failure_reason)i);
        const char *name =
            raphael_early_failure_name((enum raphael_early_failure_reason)i);

        check(rgb == expected_rgb[i],
              "failure reason logical RGB drifted from documented map");
        check(color == expected_word[i],
              "failure reason BGRX word drifted from documented map");
        check(color == (0xff000000u | rgb),
              "failure BGRX word must encode logical RGB");
        check(color != 0u && (color >> 24) == 0xffu,
              "failure reason color must be opaque BGRX8888");
        check(color != raphael_early_stage_color(
                             RAPHAEL_EARLY_STAGE_FAILURE),
              "failure reason base must differ from the red failure band");
        check(name != NULL && strcmp(name, names[i]) == 0,
              "failure reason name drifted");
        for (j = i + 1u; j < (unsigned int)RAPHAEL_EARLY_FAILURE_COUNT; j++) {
            check(color != raphael_early_failure_color(
                                (enum raphael_early_failure_reason)j),
                  "failure reason colors must be unique");
        }
        if (i != (unsigned int)RAPHAEL_EARLY_FAILURE_STAGE1_HANDOFF) {
            for (j = 0u; j < (unsigned int)RAPHAEL_EARLY_STAGE_COUNT; j++) {
                if (j == (unsigned int)RAPHAEL_EARLY_STAGE_FAILURE) {
                    continue;
                }
                check(color != raphael_early_stage_color(
                                    (enum raphael_early_stage)j),
                      "failure reason color must differ from stage colors");
            }
        }
    }
    check(raphael_early_failure_color(RAPHAEL_EARLY_FAILURE_COUNT) == 0u,
          "out-of-range failure reason color must return 0");
    check(raphael_early_failure_rgb(RAPHAEL_EARLY_FAILURE_COUNT) == 0u,
          "out-of-range failure reason RGB must return 0");
    check(strcmp(raphael_early_failure_name(RAPHAEL_EARLY_FAILURE_COUNT),
                 "unknown") == 0,
          "out-of-range failure reason name must be unknown");
}

static void test_failure_reason_patterns(void)
{
    enum {
        GUARD = 16u,
        WIDTH = 4u,
        HEIGHT = 512u,
        STRIDE = 16u,
        FRAME_WORDS = (HEIGHT * STRIDE) / 4u,
        ROW_WORDS = STRIDE / 4u,
    };
    uint32_t buffer[GUARD + FRAME_WORDS + GUARD];
    struct raphael_early_fb_view view;
    uint32_t *base = &buffer[GUARD];
    unsigned int reason;
    uint32_t row;
    uint32_t index;
    uint32_t red = raphael_early_stage_color(RAPHAEL_EARLY_STAGE_FAILURE);

    for (index = 0u; index < GUARD + FRAME_WORDS + GUARD; index++) {
        buffer[index] = 0xdeadbeefu;
    }
    check(raphael_early_fb_view_init(&view, base, FRAME_WORDS * 4u,
                                     WIDTH, HEIGHT, STRIDE, 32u,
                                     RAPHAEL_EARLY_FB_FORMAT) ==
              RAPHAEL_EARLY_FB_OK,
          "failure fixture view must initialize");

    for (reason = 0u; reason < (unsigned int)RAPHAEL_EARLY_FAILURE_COUNT;
         reason++) {
        const uint32_t base_color =
            raphael_early_failure_color(
                (enum raphael_early_failure_reason)reason);
        check(raphael_early_stage_fail_reason(
                  &view, (enum raphael_early_failure_reason)reason) ==
                  RAPHAEL_EARLY_FB_OK,
              "valid failure reason draw must succeed");
        for (row = 0u; row < HEIGHT; row++) {
            uint32_t expected = row < RAPHAEL_EARLY_FB_FAILURE_BAND_ROWS
                                    ? red
                                    : base_color;
            for (index = 0u; index < ROW_WORDS; index++) {
                if (base[row * ROW_WORDS + index] != expected) {
                    check(0, "failure reason must paint base color plus top band");
                    row = HEIGHT;
                    break;
                }
            }
        }
        check(guards_intact(buffer, GUARD, FRAME_WORDS, 0xdeadbeefu),
              "failure reason draw must not touch guard words");
    }

    /* Invalid reason must fail and write nothing. */
    for (index = 0u; index < GUARD + FRAME_WORDS + GUARD; index++) {
        buffer[index] = 0xa5a5a5a5u;
    }
    check(raphael_early_stage_fail_reason(
              &view, RAPHAEL_EARLY_FAILURE_COUNT) ==
              RAPHAEL_EARLY_FB_ERR_INVALID_REASON,
          "out-of-range failure reason must be rejected");
    check(raphael_early_stage_fail_reason(
              NULL, RAPHAEL_EARLY_FAILURE_STAGE1_VALIDATE) ==
              RAPHAEL_EARLY_FB_ERR_INVALID_ARGUMENT,
          "NULL failure reason view must be rejected");
    check(all_words_equal(buffer, GUARD + FRAME_WORDS + GUARD, 0xa5a5a5a5u),
          "invalid failure reason draw must write nothing");
    for (index = 0u; index < GUARD + FRAME_WORDS + GUARD; index++) {
        buffer[index] = 0xdeadbeefu;
    }

    /* XNU arm_init entry marker fills the frame blue (XNU_BOOT_ARGS). */
    check(raphael_early_stage_write_xnu_entry(&view) == RAPHAEL_EARLY_FB_OK,
          "XNU entry marker must succeed");
    check(all_words_equal(base, FRAME_WORDS,
                          raphael_early_stage_color(
                              RAPHAEL_EARLY_STAGE_XNU_BOOT_ARGS)),
          "XNU entry marker must fill the frame with XNU_BOOT_ARGS blue");
    check(guards_intact(buffer, GUARD, FRAME_WORDS, 0xdeadbeefu),
          "XNU entry marker must not touch guard words");
    check(raphael_early_stage_write_xnu_entry(NULL) ==
              RAPHAEL_EARLY_FB_ERR_INVALID_ARGUMENT,
          "NULL XNU entry view must be rejected");
}

static uint32_t read_le32(const uint8_t *bytes)
{
    return (uint32_t)bytes[0] | ((uint32_t)bytes[1] << 8) |
           ((uint32_t)bytes[2] << 16) | ((uint32_t)bytes[3] << 24);
}

static uint64_t read_le64(const uint8_t *bytes)
{
    return (uint64_t)read_le32(bytes) |
           ((uint64_t)read_le32(bytes + 4) << 32);
}

static void test_fault_page(void)
{
    enum {
        GUARD = 16u,
        WIDTH = 108u,
        HEIGHT = 234u,
        STRIDE = 432u,
        FRAME_WORDS = (HEIGHT * STRIDE) / 4u,
        ROW_WORDS = STRIDE / 4u,
        SCREEN_GRID_X = 6u,
        SCREEN_GRID_Y = 17u,
        SCREEN_CELL_W = 8u,
        SCREEN_CELL_H = 10u,
    };
    static uint32_t buffer[GUARD + FRAME_WORDS + GUARD];
    uint32_t small_buffer[16];
    struct raphael_early_fb_view view;
    struct raphael_early_fb_view bad_view;
    struct raphael_early_fb_view small_view;
    struct raphael_early_fault_record record = {
        .vector_slot = 5u,
        .stage = 2u,
        .el = 1u,
        .esr = 0x96000021u,
        .spsr = 0x60000005u,
        .elr_offset = 0x1420u,
        .far = 0x000000008008d3bcu,
    };
    struct raphael_early_fault_record record2 = record;
    uint8_t bytes[RAPHAEL_EARLY_FAULT_RECORD_BYTES];
    uint8_t bytes2[RAPHAEL_EARLY_FAULT_RECORD_BYTES];
    static const uint8_t crc_vector[9] = "123456789";
    uint32_t *base = &buffer[GUARD];
    uint32_t white = raphael_early_stage_color(RAPHAEL_EARLY_STAGE_BOOT_ENTRY);
    uint32_t black = raphael_early_fb_encode_color(RAPHAEL_EARLY_FB_FORMAT, 0u);
    uint32_t index;
    uint32_t row;
    uint32_t col;

    check(raphael_early_fault_crc16(crc_vector, 9u) == 0x29b1u,
          "CRC-16/CCITT-FALSE check value for '123456789' must be 0x29b1");
    check(raphael_early_fault_crc16(NULL, 4u) == 0u,
          "NULL CRC input must return 0");

    check(raphael_early_fault_encode(&record, bytes) == RAPHAEL_EARLY_FB_OK,
          "valid fault record must encode");
    check(bytes[0] == 0x52u && bytes[1] == 0x46u && bytes[2] == 0x4cu &&
              bytes[3] == 0x54u,
          "encoded magic bytes must be 'RFLT'");
    check(read_le32(bytes) == RAPHAEL_EARLY_FAULT_MAGIC,
          "encoded magic word mismatch");
    check(bytes[4] == RAPHAEL_EARLY_FAULT_VERSION &&
              bytes[5] == 5u && bytes[6] == 2u && bytes[7] == 1u,
          "encoded version/vector/stage/el bytes mismatch");
    check(read_le32(bytes + 8) == record.esr &&
              read_le32(bytes + 12) == record.elr_offset &&
              read_le64(bytes + 16) == record.far &&
              read_le32(bytes + 24) == record.spsr,
          "encoded ESR/ELR offset/FAR/SPSR fields mismatch");
    check(((uint32_t)bytes[28] | ((uint32_t)bytes[29] << 8)) ==
              raphael_early_fault_crc16(bytes, 28u),
          "encoded CRC must cover bytes 0..27");
    check(raphael_early_fault_encode(NULL, bytes) ==
              RAPHAEL_EARLY_FB_ERR_INVALID_ARGUMENT &&
              raphael_early_fault_encode(&record, NULL) ==
                  RAPHAEL_EARLY_FB_ERR_INVALID_ARGUMENT,
          "NULL encode arguments must be rejected");

    record2.esr ^= 1u;
    check(raphael_early_fault_encode(&record2, bytes2) == RAPHAEL_EARLY_FB_OK,
          "mutated fault record must encode");
    check(memcmp(bytes, bytes2, RAPHAEL_EARLY_FAULT_RECORD_BYTES) != 0,
          "ESR mutation must change encoded record/CRC");

    for (index = 0u; index < GUARD + FRAME_WORDS + GUARD; index++) {
        buffer[index] = 0xdeadbeefu;
    }
    check(raphael_early_fb_view_init(&view, base, FRAME_WORDS * 4u,
                                     WIDTH, HEIGHT, STRIDE, 32u,
                                     RAPHAEL_EARLY_FB_FORMAT) ==
              RAPHAEL_EARLY_FB_OK,
          "fault page test view must initialize");
    check(raphael_early_stage_fault(&view, &record) == RAPHAEL_EARLY_FB_OK,
          "fault page draw must succeed");
    check(guards_intact(buffer, GUARD, FRAME_WORDS, 0xdeadbeefu),
          "fault page must not touch guard words");
    for (index = 0u; index < FRAME_WORDS; index++) {
        if (base[index] != white && base[index] != black) {
            check(0, "fault page must contain only white background and black cells");
            break;
        }
    }
    for (row = 0u; row < RAPHAEL_EARLY_FAULT_GRID_ROWS; row++) {
        for (col = 0u; col < RAPHAEL_EARLY_FAULT_GRID_COLS; col++) {
            uint32_t cell = row * RAPHAEL_EARLY_FAULT_GRID_COLS + col;
            uint32_t bit = ((uint32_t)bytes[cell / 8u] >> (cell % 8u)) & 1u;
            uint32_t expected = bit != 0u ? black : white;
            uint32_t x = SCREEN_GRID_X + col * SCREEN_CELL_W +
                         SCREEN_CELL_W / 2u;
            uint32_t y = SCREEN_GRID_Y + row * SCREEN_CELL_H +
                         SCREEN_CELL_H / 2u;
            check(base[y * ROW_WORDS + x] == expected,
                  "fault page cell must encode record bit (1=black, 0=white)");
        }
    }
    check(base[0] == white && base[ROW_WORDS - 1u] == white &&
              base[(HEIGHT - 1u) * ROW_WORDS] == white &&
              base[HEIGHT * ROW_WORDS - 1u] == white,
          "fault page outer margin must be white");
    check(base[SCREEN_GRID_Y * ROW_WORDS + (SCREEN_GRID_X - 1u)] == white &&
              base[(SCREEN_GRID_Y - 1u) * ROW_WORDS + SCREEN_GRID_X] == white,
          "fault page grid margins must be white");

    /* Invalid arguments/views must fail without writing any byte. */
    for (index = 0u; index < GUARD + FRAME_WORDS + GUARD; index++) {
        buffer[index] = 0xa5a5a5a5u;
    }
    check(raphael_early_stage_fault(NULL, &record) ==
              RAPHAEL_EARLY_FB_ERR_INVALID_ARGUMENT &&
              raphael_early_stage_fault(&view, NULL) ==
                  RAPHAEL_EARLY_FB_ERR_INVALID_ARGUMENT,
          "NULL fault page arguments must be rejected");
    bad_view = view;
    bad_view.pixel_format = 1u;
    check(raphael_early_stage_fault(&bad_view, &record) ==
              RAPHAEL_EARLY_FB_ERR_UNSUPPORTED_FORMAT,
          "RGBA/unsupported format fault page view must be rejected");
    check(all_words_equal(buffer, GUARD + FRAME_WORDS + GUARD, 0xa5a5a5a5u),
          "invalid fault page draw must write nothing");
    for (index = 0u; index < 16u; index++) {
        small_buffer[index] = 0xa5a5a5a5u;
    }
    check(raphael_early_fb_view_init(&small_view,
                                     (volatile uint32_t *)(void *)small_buffer,
                                     64u, 4u, 4u, 16u, 32u,
                                     RAPHAEL_EARLY_FB_FORMAT) ==
              RAPHAEL_EARLY_FB_OK,
          "tiny fault page fixture view must initialize");
    check(raphael_early_stage_fault(&small_view, &record) ==
              RAPHAEL_EARLY_FB_ERR_INVALID_GEOMETRY,
          "view too small for fault grid must be rejected");
    check(all_words_equal(small_buffer, 16u, 0xa5a5a5a5u),
          "too-small fault page view must write nothing");
}

static void test_generic_view_and_writes(void)
{
    enum {
        GUARD = 16u,
        WIDTH = 4u,
        HEIGHT = 256u,
        STRIDE = 16u,
        FRAME_WORDS = (HEIGHT * STRIDE) / 4u,
    };
    uint32_t buffer[GUARD + FRAME_WORDS + GUARD];
    struct raphael_early_fb_view view;
    struct raphael_early_fb_view sentinel;
    uint32_t *base = &buffer[GUARD];
    unsigned int stage;
    uint32_t index;

    for (index = 0u; index < GUARD + FRAME_WORDS + GUARD; index++) {
        buffer[index] = 0xdeadbeefu;
    }
    check(raphael_early_fb_view_init(&view, base, FRAME_WORDS * 4u,
                                     WIDTH, HEIGHT, STRIDE, 32u,
                                     RAPHAEL_EARLY_FB_FORMAT) ==
              RAPHAEL_EARLY_FB_OK,
          "valid synthetic view must initialize");

    for (stage = 0u; stage < (unsigned int)RAPHAEL_EARLY_STAGE_COUNT;
         stage++) {
        enum raphael_early_stage s = (enum raphael_early_stage)stage;
        uint32_t color = raphael_early_stage_color(s);

        if (s == RAPHAEL_EARLY_STAGE_FAILURE) {
            continue;
        }
        check(raphael_early_stage_write(&view, s) ==
                  RAPHAEL_EARLY_FB_OK,
              "valid stage write must succeed");
        check(all_words_equal(base, FRAME_WORDS, color),
              "stage write must fill entire active frame with stage color");
        check(guards_intact(buffer, GUARD, FRAME_WORDS, 0xdeadbeefu),
              "stage write must not touch words outside the frame");
    }

    /* Failure stripe preserves the last successful stage color. */
    check(raphael_early_stage_write(&view,
                                    RAPHAEL_EARLY_STAGE_XNU_PLATFORM) ==
              RAPHAEL_EARLY_FB_OK,
          "platform stage write must succeed");
    check(raphael_early_stage_fail(&view) == RAPHAEL_EARLY_FB_OK,
          "failure stripe write must succeed");
    {
        size_t band_words =
            ((size_t)RAPHAEL_EARLY_FB_FAILURE_BAND_ROWS * STRIDE) / 4u;
        size_t index2;
        for (index2 = 0u; index2 < FRAME_WORDS; index2++) {
            uint32_t expected =
                index2 < band_words
                    ? raphael_early_stage_color(
                          RAPHAEL_EARLY_STAGE_FAILURE)
                    : raphael_early_stage_color(
                          RAPHAEL_EARLY_STAGE_XNU_PLATFORM);
            if (base[index2] != expected) {
                check(0, "failure stripe must overwrite only the top band");
                break;
            }
        }
        check(guards_intact(buffer, GUARD, FRAME_WORDS, 0xdeadbeefu),
              "failure stripe must not touch words outside the frame");
    }
    /* Writing a subsequent stage clears the failure stripe. */
    check(raphael_early_stage_write(&view,
                                    RAPHAEL_EARLY_STAGE_XNU_READY) ==
              RAPHAEL_EARLY_FB_OK,
          "ready stage write after failure must succeed");
    check(all_words_equal(base, FRAME_WORDS,
                          raphael_early_stage_color(
                              RAPHAEL_EARLY_STAGE_XNU_READY)),
          "full-frame stage write must clear the failure stripe");
    check(guards_intact(buffer, GUARD, FRAME_WORDS, 0xdeadbeefu),
          "post-failure stage write must not exceed frame bounds");

    /* Invalid view/stage arguments must fail and write nothing. */
    for (index = 0u; index < GUARD + FRAME_WORDS + GUARD; index++) {
        buffer[index] = 0xa5a5a5a5u;
    }
    sentinel = view;
    check(raphael_early_fb_view_init(NULL, base, FRAME_WORDS * 4u,
                                     WIDTH, HEIGHT, STRIDE, 32u,
                                     RAPHAEL_EARLY_FB_FORMAT) ==
              RAPHAEL_EARLY_FB_ERR_INVALID_ARGUMENT,
          "NULL view init output must be rejected");
    check(raphael_early_fb_view_init(&sentinel, NULL, FRAME_WORDS * 4u,
                                     WIDTH, HEIGHT, STRIDE, 32u,
                                     RAPHAEL_EARLY_FB_FORMAT) ==
              RAPHAEL_EARLY_FB_ERR_INVALID_ARGUMENT,
          "NULL framebuffer base must be rejected");
    check(sentinel.base == view.base,
          "failed view init must leave output untouched");
    check(raphael_early_fb_view_init(
                    &sentinel,
                    (volatile uint32_t *)(uintptr_t)((uint8_t *)buffer + 1u),
                    FRAME_WORDS * 4u, WIDTH, HEIGHT, STRIDE, 32u,
                    RAPHAEL_EARLY_FB_FORMAT) ==
              RAPHAEL_EARLY_FB_ERR_INVALID_ARGUMENT,
          "misaligned framebuffer base must be rejected");
    check(raphael_early_fb_view_init(&sentinel, base, FRAME_WORDS * 4u,
                                     0u, HEIGHT, STRIDE, 32u,
                                     RAPHAEL_EARLY_FB_FORMAT) ==
              RAPHAEL_EARLY_FB_ERR_INVALID_GEOMETRY,
          "zero width must be rejected");
    check(raphael_early_fb_view_init(&sentinel, base, FRAME_WORDS * 4u,
                                     WIDTH, 0u, STRIDE, 32u,
                                     RAPHAEL_EARLY_FB_FORMAT) ==
              RAPHAEL_EARLY_FB_ERR_INVALID_GEOMETRY,
          "zero height must be rejected");
    check(raphael_early_fb_view_init(&sentinel, base, FRAME_WORDS * 4u,
                                     WIDTH, HEIGHT, STRIDE, 16u,
                                     RAPHAEL_EARLY_FB_FORMAT) ==
              RAPHAEL_EARLY_FB_ERR_UNSUPPORTED_FORMAT,
          "non-32bpp format must be rejected");
    check(raphael_early_fb_view_init(&sentinel, base, FRAME_WORDS * 4u,
                                     WIDTH, HEIGHT, STRIDE, 32u, 99u) ==
              RAPHAEL_EARLY_FB_ERR_UNSUPPORTED_FORMAT,
          "unknown pixel format must be rejected");
    check(raphael_early_fb_view_init(&sentinel, base, FRAME_WORDS * 4u,
                                     WIDTH, HEIGHT, 0u, 32u,
                                     RAPHAEL_EARLY_FB_FORMAT) ==
              RAPHAEL_EARLY_FB_ERR_INVALID_GEOMETRY,
          "zero stride must be rejected");
    check(raphael_early_fb_view_init(&sentinel, base, FRAME_WORDS * 4u,
                                     WIDTH, HEIGHT, 18u, 32u,
                                     RAPHAEL_EARLY_FB_FORMAT) ==
              RAPHAEL_EARLY_FB_ERR_INVALID_GEOMETRY,
          "non-word-aligned stride must be rejected");
    check(raphael_early_fb_view_init(&sentinel, base, FRAME_WORDS * 4u,
                                     WIDTH, HEIGHT, 8u, 32u,
                                     RAPHAEL_EARLY_FB_FORMAT) ==
              RAPHAEL_EARLY_FB_ERR_INVALID_GEOMETRY,
          "stride shorter than width*4 must be rejected");
    check(raphael_early_fb_view_init(&sentinel, base, FRAME_WORDS * 4u - 1u,
                                     WIDTH, HEIGHT, STRIDE, 32u,
                                     RAPHAEL_EARLY_FB_FORMAT) ==
              RAPHAEL_EARLY_FB_ERR_BOUNDS,
          "capacity smaller than frame must be rejected");
    check(raphael_early_fb_view_init(&sentinel, base, 4096u,
                                     1u, 0xffffffffu, 0xfffffffcU, 32u,
                                     RAPHAEL_EARLY_FB_FORMAT) ==
              RAPHAEL_EARLY_FB_ERR_BOUNDS,
          "huge stride*height beyond capacity must be rejected");

    check(raphael_early_stage_write(NULL,
                                    RAPHAEL_EARLY_STAGE_BOOT_ENTRY) ==
              RAPHAEL_EARLY_FB_ERR_INVALID_ARGUMENT,
          "NULL view write must be rejected");
    check(raphael_early_stage_fail(NULL) ==
              RAPHAEL_EARLY_FB_ERR_INVALID_ARGUMENT,
          "NULL view failure stripe must be rejected");
    check(raphael_early_stage_write(&view,
                                    RAPHAEL_EARLY_STAGE_FAILURE) ==
              RAPHAEL_EARLY_FB_ERR_INVALID_STAGE,
          "failure stage cannot be written as a full-frame stage");
    check(raphael_early_stage_write(&view,
                                    RAPHAEL_EARLY_STAGE_COUNT) ==
              RAPHAEL_EARLY_FB_ERR_INVALID_STAGE,
          "out-of-range stage write must be rejected");
    check(raphael_early_stage_write(&view,
                                    (enum raphael_early_stage)99) ==
              RAPHAEL_EARLY_FB_ERR_INVALID_STAGE,
          "large invalid stage write must be rejected");
    check(guards_intact(buffer, GUARD, FRAME_WORDS, 0xa5a5a5a5u) &&
              all_words_equal(buffer, GUARD + FRAME_WORDS + GUARD,
                              0xa5a5a5a5u),
          "invalid stage/invalid args must write nothing");
    (void)index;
}

static void test_board_view_bounds(void)
{
    uint8_t *raw;
    volatile uint32_t *base;
    struct raphael_early_fb_view view;
    struct raphael_early_fb_view sentinel;
    uint32_t first;
    uint32_t last;

    raw = (uint8_t *)calloc((size_t)RAPHAEL_EARLY_FB_FRAME_BYTES, 1u);
    if (raw == NULL) {
        check(0, "board framebuffer fixture allocation failed");
        return;
    }
    base = (volatile uint32_t *)(void *)raw;
    sentinel.base = NULL;
    check(raphael_early_fb_open_board(NULL, base,
                                      RAPHAEL_EARLY_FB_FRAME_BYTES) ==
              RAPHAEL_EARLY_FB_ERR_INVALID_ARGUMENT,
          "open_board NULL output must be rejected");
    check(raphael_early_fb_open_board(&sentinel, NULL,
                                      RAPHAEL_EARLY_FB_FRAME_BYTES) ==
              RAPHAEL_EARLY_FB_ERR_INVALID_ARGUMENT,
          "open_board NULL base must be rejected");
    check(raphael_early_fb_open_board(&sentinel, base,
                                      RAPHAEL_EARLY_FB_FRAME_BYTES - 1u) ==
              RAPHAEL_EARLY_FB_ERR_BOUNDS,
          "open_board short mapping must be rejected");
    check(sentinel.base == NULL,
          "failed open_board must leave output untouched");
    check(raphael_early_fb_open_board(&view, base,
                                      RAPHAEL_EARLY_FB_FRAME_BYTES) ==
              RAPHAEL_EARLY_FB_OK,
          "board frame mapping must open");
    check(view.capacity_bytes == RAPHAEL_EARLY_FB_FRAME_BYTES &&
              view.width == RAPHAEL_EARLY_FB_WIDTH &&
              view.height == RAPHAEL_EARLY_FB_HEIGHT &&
              view.stride_bytes == RAPHAEL_EARLY_FB_STRIDE_BYTES &&
              view.bits_per_pixel == RAPHAEL_EARLY_FB_BPP &&
              view.pixel_format == RAPHAEL_EARLY_FB_FORMAT,
          "open_board view must carry board facts");
    check(raphael_early_stage_write(&view,
                                    RAPHAEL_EARLY_STAGE_XNU_READY) ==
              RAPHAEL_EARLY_FB_OK,
          "board view stage write must succeed");
    first = ((const uint32_t *)raw)[0];
    last = ((const uint32_t *)raw)[RAPHAEL_EARLY_FB_FRAME_BYTES / 4u - 1u];
    check(first == raphael_early_stage_color(
                         RAPHAEL_EARLY_STAGE_XNU_READY) &&
              last == first,
          "board frame must be filled first-to-last with stage color");
    /* Larger mapping is capped to the active frame; reserved tail untouched. */
    memset(raw, 0, (size_t)RAPHAEL_EARLY_FB_FRAME_BYTES);
    check(raphael_early_fb_open_board(&view, base,
                                      RAPHAEL_EARLY_FB_RESERVED_SIZE) ==
              RAPHAEL_EARLY_FB_OK,
          "open_board oversized mapping must still open");
    check(view.capacity_bytes == RAPHAEL_EARLY_FB_FRAME_BYTES,
          "open_board capacity must be capped at active frame bytes");
    free(raw);
}

int main(void)
{
    test_board_facts();
    test_stage_colors_and_names();
    test_failure_reasons();
    test_failure_reason_patterns();
    test_fault_page();
    test_generic_view_and_writes();
    test_board_view_bounds();
    if (failures != 0) {
        fprintf(stderr, "early_stage_host: %d failure(s)\n", failures);
        return 1;
    }
    printf("early_stage_host: all checks passed\n");
    return 0;
}
