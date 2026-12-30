/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for the shared early stage display (T-M1-31).
 *
 * Catches: board fact drift/overflow, duplicate or wrong stage colors,
 * unbounded framebuffer writes into guard words, invalid view/stage writes
 * that still touch memory, failure stripe overwriting the last stage color,
 * failure stripe clamping/overflow, and board-window capacity cap bugs.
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
          "board fact stride must equal width * 4 bytes (RGBA8888)");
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
              RAPHAEL_EARLY_FB_FORMAT == RAPHAEL_EARLY_FB_FORMAT_RGBA8888,
          "early framebuffer format must be 32bpp RGBA8888");
    check(RAPHAEL_EARLY_FB_FAILURE_BAND_ROWS > 0u &&
              RAPHAEL_EARLY_FB_FAILURE_BAND_ROWS <
                  RAPHAEL_EARLY_FB_HEIGHT,
          "failure band must be smaller than the visible frame");
}

static void test_stage_colors_and_names(void)
{
    static const uint32_t expected[RAPHAEL_EARLY_STAGE_COUNT] = {
        0xffffffffu, 0xff00ffffu, 0xffffff00u, 0xff00ff00u,
        0xffff0000u, 0xffff00ffu, 0xff0080ffu, 0xffff0080u,
        0xff808000u, 0xff0000ffu,
    };
    unsigned int i;
    unsigned int j;

    for (i = 0u; i < (unsigned int)RAPHAEL_EARLY_STAGE_COUNT; i++) {
        uint32_t color = raphael_early_stage_color((enum raphael_early_stage)i);
        const char *name =
            raphael_early_stage_name((enum raphael_early_stage)i);

        check(color == expected[i],
              "stage color table drifted from documented RGBA8888 map");
        check(color != 0u && (color >> 24) == 0xffu,
              "stage color must be opaque RGBA8888");
        check(name != NULL && name[0] != '\0' &&
                  strcmp(name, "unknown") != 0,
              "stage name missing");
        for (j = i + 1u; j < (unsigned int)RAPHAEL_EARLY_STAGE_COUNT; j++) {
            check(color != raphael_early_stage_color(
                                (enum raphael_early_stage)j),
                  "stage colors must be unique");
        }
    }
    check(raphael_early_stage_color(RAPHAEL_EARLY_STAGE_COUNT) == 0u,
          "out-of-range stage color must return 0");
    check(strcmp(raphael_early_stage_name(RAPHAEL_EARLY_STAGE_COUNT),
                 "unknown") == 0,
          "out-of-range stage name must be unknown");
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
    test_generic_view_and_writes();
    test_board_view_bounds();
    if (failures != 0) {
        fprintf(stderr, "early_stage_host: %d failure(s)\n", failures);
        return 1;
    }
    printf("early_stage_host: all checks passed\n");
    return 0;
}
