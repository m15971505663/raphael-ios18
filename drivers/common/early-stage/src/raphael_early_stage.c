/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Early boot stage display implementation (T-M1-31).
 *
 * Bounded, freestanding, no libc/MMIO registers/cache maintenance.  See
 * include/raphael_early_stage.h for the stage/color contract and
 * include/raphael_early_stage_facts.h for the board fact sources.
 */
#include <stddef.h>

#include "raphael_early_stage.h"

__attribute__((used)) const char raphael_early_stage_marker[] =
    "raphael-ios18-early-stage-module";

/*
 * RGBA8888 little-endian words (bits 0..7 R, 8..15 G, 16..23 B, 24..31 A):
 * alpha is opaque 0xff for every stage.
 */
static const uint32_t raphael_stage_colors[RAPHAEL_EARLY_STAGE_COUNT] = {
    [RAPHAEL_EARLY_STAGE_BOOT_ENTRY] = 0xffffffffu,       /* white */
    [RAPHAEL_EARLY_STAGE_BOOT_HEADER_OK] = 0xff00ffffu,   /* yellow */
    [RAPHAEL_EARLY_STAGE_BOOT_PAYLOAD_OK] = 0xffffff00u,  /* cyan */
    [RAPHAEL_EARLY_STAGE_BOOT_STAGE1_READY] = 0xff00ff00u,/* green */
    [RAPHAEL_EARLY_STAGE_XNU_BOOT_ARGS] = 0xffff0000u,    /* blue */
    [RAPHAEL_EARLY_STAGE_XNU_CLOCK_RPMH] = 0xffff00ffu,   /* magenta */
    [RAPHAEL_EARLY_STAGE_XNU_PLATFORM] = 0xff0080ffu,     /* orange */
    [RAPHAEL_EARLY_STAGE_XNU_CPU] = 0xffff0080u,          /* purple */
    [RAPHAEL_EARLY_STAGE_XNU_READY] = 0xff808000u,        /* teal */
    [RAPHAEL_EARLY_STAGE_FAILURE] = 0xff0000ffu,          /* red */
};

static const char *const raphael_stage_names[RAPHAEL_EARLY_STAGE_COUNT] = {
    "boot-entry",
    "boot-header-ok",
    "boot-payload-ok",
    "boot-stage1-ready",
    "xnu-boot-args",
    "xnu-clock-rpmh",
    "xnu-platform",
    "xnu-cpu",
    "xnu-ready",
    "failure",
};

static enum raphael_early_fb_status
raphael_fb_validate(const struct raphael_early_fb_view *view)
{
    uint64_t width_bytes;
    uint64_t frame_bytes;

    if (view == NULL || view->base == NULL) {
        return RAPHAEL_EARLY_FB_ERR_INVALID_ARGUMENT;
    }
    if (((uintptr_t)view->base & 3u) != 0u) {
        return RAPHAEL_EARLY_FB_ERR_INVALID_ARGUMENT;
    }
    if (view->width == 0u || view->height == 0u) {
        return RAPHAEL_EARLY_FB_ERR_INVALID_GEOMETRY;
    }
    if (view->bits_per_pixel != RAPHAEL_EARLY_FB_BPP ||
        view->pixel_format != RAPHAEL_EARLY_FB_FORMAT) {
        return RAPHAEL_EARLY_FB_ERR_UNSUPPORTED_FORMAT;
    }
    if (view->stride_bytes == 0u ||
        (view->stride_bytes & 3u) != 0u) {
        return RAPHAEL_EARLY_FB_ERR_INVALID_GEOMETRY;
    }
    width_bytes = (uint64_t)view->width * (uint64_t)(view->bits_per_pixel / 8u);
    if ((uint64_t)view->stride_bytes < width_bytes) {
        return RAPHAEL_EARLY_FB_ERR_INVALID_GEOMETRY;
    }
    frame_bytes = (uint64_t)view->stride_bytes * (uint64_t)view->height;
    if (frame_bytes > view->capacity_bytes) {
        return RAPHAEL_EARLY_FB_ERR_BOUNDS;
    }
    return RAPHAEL_EARLY_FB_OK;
}

enum raphael_early_fb_status raphael_early_fb_view_init(
    struct raphael_early_fb_view *out, volatile uint32_t *base,
    uint64_t capacity_bytes, uint32_t width, uint32_t height,
    uint32_t stride_bytes, uint32_t bits_per_pixel, uint32_t pixel_format)
{
    struct raphael_early_fb_view local;
    enum raphael_early_fb_status status;

    if (out == NULL) {
        return RAPHAEL_EARLY_FB_ERR_INVALID_ARGUMENT;
    }
    local.base = base;
    local.capacity_bytes = capacity_bytes;
    local.width = width;
    local.height = height;
    local.stride_bytes = stride_bytes;
    local.bits_per_pixel = bits_per_pixel;
    local.pixel_format = pixel_format;
    status = raphael_fb_validate(&local);
    if (status != RAPHAEL_EARLY_FB_OK) {
        return status;
    }
    *out = local;
    return RAPHAEL_EARLY_FB_OK;
}

enum raphael_early_fb_status raphael_early_fb_open_board(
    struct raphael_early_fb_view *out, volatile uint32_t *base,
    uint64_t mapped_size)
{
    if (out == NULL || base == NULL) {
        return RAPHAEL_EARLY_FB_ERR_INVALID_ARGUMENT;
    }
    if (mapped_size < (uint64_t)RAPHAEL_EARLY_FB_FRAME_BYTES) {
        return RAPHAEL_EARLY_FB_ERR_BOUNDS;
    }
    return raphael_early_fb_view_init(out, base,
                                      (uint64_t)RAPHAEL_EARLY_FB_FRAME_BYTES,
                                      RAPHAEL_EARLY_FB_WIDTH,
                                      RAPHAEL_EARLY_FB_HEIGHT,
                                      RAPHAEL_EARLY_FB_STRIDE_BYTES,
                                      RAPHAEL_EARLY_FB_BPP,
                                      RAPHAEL_EARLY_FB_FORMAT);
}

uint32_t raphael_early_stage_color(enum raphael_early_stage stage)
{
    if ((unsigned int)stage >=
        (unsigned int)RAPHAEL_EARLY_STAGE_COUNT) {
        return 0u;
    }
    return raphael_stage_colors[(unsigned int)stage];
}

const char *raphael_early_stage_name(enum raphael_early_stage stage)
{
    if ((unsigned int)stage >=
        (unsigned int)RAPHAEL_EARLY_STAGE_COUNT) {
        return "unknown";
    }
    return raphael_stage_names[(unsigned int)stage];
}

enum raphael_early_fb_status raphael_early_stage_write(
    const struct raphael_early_fb_view *view, enum raphael_early_stage stage)
{
    enum raphael_early_fb_status status;
    uint64_t frame_bytes;
    uint64_t words;
    uint64_t index;
    uint32_t color;

    status = raphael_fb_validate(view);
    if (status != RAPHAEL_EARLY_FB_OK) {
        return status;
    }
    if ((unsigned int)stage >= (unsigned int)RAPHAEL_EARLY_STAGE_COUNT ||
        stage == RAPHAEL_EARLY_STAGE_FAILURE) {
        return RAPHAEL_EARLY_FB_ERR_INVALID_STAGE;
    }
    color = raphael_stage_colors[(unsigned int)stage];
    frame_bytes = (uint64_t)view->stride_bytes * (uint64_t)view->height;
    words = frame_bytes / 4u;
    for (index = 0u; index < words; index++) {
        view->base[index] = color;
    }
    return RAPHAEL_EARLY_FB_OK;
}

enum raphael_early_fb_status raphael_early_stage_fail(
    const struct raphael_early_fb_view *view)
{
    enum raphael_early_fb_status status;
    uint64_t band_rows;
    uint64_t words;
    uint64_t index;
    uint32_t color;

    status = raphael_fb_validate(view);
    if (status != RAPHAEL_EARLY_FB_OK) {
        return status;
    }
    band_rows = (uint64_t)view->height;
    if (band_rows > (uint64_t)RAPHAEL_EARLY_FB_FAILURE_BAND_ROWS) {
        band_rows = (uint64_t)RAPHAEL_EARLY_FB_FAILURE_BAND_ROWS;
    }
    words = band_rows * ((uint64_t)view->stride_bytes / 4u);
    color = raphael_stage_colors[RAPHAEL_EARLY_STAGE_FAILURE];
    for (index = 0u; index < words; index++) {
        view->base[index] = color;
    }
    return RAPHAEL_EARLY_FB_OK;
}
