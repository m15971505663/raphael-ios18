/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Early boot stage display implementation (T-M1-31, T-M1-32).
 *
 * Bounded, freestanding, no libc/MMIO registers. Cache maintenance is used
 * only by the early XNU arm_init entry marker (identity V=P Write-Back
 * mapping); see include/raphael_early_stage.h for the full contract and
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
    [RAPHAEL_EARLY_STAGE_BOOT_ENTRY] = 0xffffffffu,        /* white */
    [RAPHAEL_EARLY_STAGE_BOOT_HEADER_OK] = 0xff00ffffu,    /* yellow */
    [RAPHAEL_EARLY_STAGE_BOOT_PAYLOAD_OK] = 0xffffff00u,   /* cyan */
    [RAPHAEL_EARLY_STAGE_BOOT_STAGE1_READY] = 0xff00ff00u, /* green */
    [RAPHAEL_EARLY_STAGE_BOOT_STAGE1_PREPARED] = 0xff80ff80u, /* light green */
    [RAPHAEL_EARLY_STAGE_XNU_BOOT_ARGS] = 0xffff0000u,     /* blue */
    [RAPHAEL_EARLY_STAGE_XNU_CLOCK_RPMH] = 0xffff00ffu,    /* magenta */
    [RAPHAEL_EARLY_STAGE_XNU_PLATFORM] = 0xff0080ffu,      /* orange */
    [RAPHAEL_EARLY_STAGE_XNU_CPU] = 0xffff0080u,           /* purple */
    [RAPHAEL_EARLY_STAGE_XNU_READY] = 0xff808000u,         /* teal */
    [RAPHAEL_EARLY_STAGE_FAILURE] = 0xff0000ffu,           /* red */
};

static const char *const raphael_stage_names[RAPHAEL_EARLY_STAGE_COUNT] = {
    "boot-entry",
    "boot-header-ok",
    "boot-payload-ok",
    "boot-stage1-ready",
    "boot-stage1-prepared",
    "xnu-boot-args",
    "xnu-clock-rpmh",
    "xnu-platform",
    "xnu-cpu",
    "xnu-ready",
    "failure",
};

/*
 * Failure-reason base colors (T-M1-32). HANDOFF intentionally reuses the
 * stage1-ready green so "reached stage1 then storage lookup failed" remains
 * green + failure band; the other five sub-steps use colors separated from
 * all stage colors and from each other.
 */
static const uint32_t raphael_failure_colors[RAPHAEL_EARLY_FAILURE_COUNT] = {
    [RAPHAEL_EARLY_FAILURE_STAGE1_HANDOFF] = 0xff00ff00u,  /* green */
    [RAPHAEL_EARLY_FAILURE_STAGE1_VALIDATE] = 0xff8060a0u, /* mauve */
    [RAPHAEL_EARLY_FAILURE_STAGE1_RUNTIME] = 0xff008060u,  /* olive */
    [RAPHAEL_EARLY_FAILURE_STAGE1_MENU] = 0xff800040u,     /* indigo */
    [RAPHAEL_EARLY_FAILURE_STAGE1_DARWIN] = 0xffffa080u,   /* periwinkle */
    [RAPHAEL_EARLY_FAILURE_STAGE1_MAPPING] = 0xff80c0ffu,  /* peach */
};

static const char *const raphael_failure_names[RAPHAEL_EARLY_FAILURE_COUNT] = {
    "stage1-handoff",
    "stage1-validate",
    "stage1-runtime",
    "stage1-menu",
    "stage1-darwin",
    "stage1-mapping",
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

static void raphael_fb_fill(const struct raphael_early_fb_view *view,
                            uint32_t color)
{
    uint64_t frame_bytes;
    uint64_t words;
    uint64_t index;

    frame_bytes = (uint64_t)view->stride_bytes * (uint64_t)view->height;
    words = frame_bytes / 4u;
    for (index = 0u; index < words; index++) {
        view->base[index] = color;
    }
}

static void raphael_fb_fill_band(const struct raphael_early_fb_view *view,
                                 uint32_t color)
{
    uint64_t band_rows;
    uint64_t words;
    uint64_t index;

    band_rows = (uint64_t)view->height;
    if (band_rows > (uint64_t)RAPHAEL_EARLY_FB_FAILURE_BAND_ROWS) {
        band_rows = (uint64_t)RAPHAEL_EARLY_FB_FAILURE_BAND_ROWS;
    }
    words = band_rows * ((uint64_t)view->stride_bytes / 4u);
    for (index = 0u; index < words; index++) {
        view->base[index] = color;
    }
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

uint32_t raphael_early_failure_color(
    enum raphael_early_failure_reason reason)
{
    if ((unsigned int)reason >=
        (unsigned int)RAPHAEL_EARLY_FAILURE_COUNT) {
        return 0u;
    }
    return raphael_failure_colors[(unsigned int)reason];
}

const char *raphael_early_failure_name(
    enum raphael_early_failure_reason reason)
{
    if ((unsigned int)reason >=
        (unsigned int)RAPHAEL_EARLY_FAILURE_COUNT) {
        return "unknown";
    }
    return raphael_failure_names[(unsigned int)reason];
}

enum raphael_early_fb_status raphael_early_stage_write(
    const struct raphael_early_fb_view *view, enum raphael_early_stage stage)
{
    enum raphael_early_fb_status status;

    status = raphael_fb_validate(view);
    if (status != RAPHAEL_EARLY_FB_OK) {
        return status;
    }
    if ((unsigned int)stage >= (unsigned int)RAPHAEL_EARLY_STAGE_COUNT ||
        stage == RAPHAEL_EARLY_STAGE_FAILURE) {
        return RAPHAEL_EARLY_FB_ERR_INVALID_STAGE;
    }
    raphael_fb_fill(view, raphael_stage_colors[(unsigned int)stage]);
    return RAPHAEL_EARLY_FB_OK;
}

enum raphael_early_fb_status raphael_early_stage_fail(
    const struct raphael_early_fb_view *view)
{
    enum raphael_early_fb_status status;

    status = raphael_fb_validate(view);
    if (status != RAPHAEL_EARLY_FB_OK) {
        return status;
    }
    raphael_fb_fill_band(view,
                         raphael_stage_colors[RAPHAEL_EARLY_STAGE_FAILURE]);
    return RAPHAEL_EARLY_FB_OK;
}

enum raphael_early_fb_status raphael_early_stage_fail_reason(
    const struct raphael_early_fb_view *view,
    enum raphael_early_failure_reason reason)
{
    enum raphael_early_fb_status status;

    status = raphael_fb_validate(view);
    if (status != RAPHAEL_EARLY_FB_OK) {
        return status;
    }
    if ((unsigned int)reason >=
        (unsigned int)RAPHAEL_EARLY_FAILURE_COUNT) {
        return RAPHAEL_EARLY_FB_ERR_INVALID_REASON;
    }
    raphael_fb_fill(view, raphael_failure_colors[(unsigned int)reason]);
    raphael_fb_fill_band(view,
                         raphael_stage_colors[RAPHAEL_EARLY_STAGE_FAILURE]);
    return RAPHAEL_EARLY_FB_OK;
}

enum raphael_early_fb_status raphael_early_stage_exception(
    const struct raphael_early_fb_view *view)
{
    enum raphael_early_fb_status status;
    uint64_t row;
    uint64_t rows_per_band;
    uint64_t words_per_row;
    uint64_t index;
    uint32_t failure_color;
    uint32_t white_color;

    status = raphael_fb_validate(view);
    if (status != RAPHAEL_EARLY_FB_OK) {
        return status;
    }
    rows_per_band = (uint64_t)RAPHAEL_EARLY_FB_FAILURE_BAND_ROWS;
    words_per_row = (uint64_t)view->stride_bytes / 4u;
    failure_color = raphael_stage_colors[RAPHAEL_EARLY_STAGE_FAILURE];
    white_color = raphael_stage_colors[RAPHAEL_EARLY_STAGE_BOOT_ENTRY];
    for (row = 0u; row < (uint64_t)view->height; row++) {
        uint32_t color =
            (((row / rows_per_band) & 1u) == 0u)
                ? failure_color
                : white_color;
        uint64_t base_index = row * words_per_row;
        for (index = 0u; index < words_per_row; index++) {
            view->base[base_index + index] = color;
        }
    }
    return RAPHAEL_EARLY_FB_OK;
}

/*
 * Clean+invalidate the written framebuffer lines to PoC. Only the XNU
 * arm_init entry path needs this: start.s maps the V=P range with
 * ARM_TTE_BOOT_BLOCK containing ARM_TTE_BLOCK_ATTRINDX(
 * CACHE_ATTRINDX_WRITEBACK) / MAIR_WRITEBACK (Write-Back cacheable), so
 * cached stores are not visible to non-coherent display DMA until cleaned.
 * CTR_EL0.DminLine (bits 19:16, log2 words) gives the cache line size
 * without hard-coding a CPU line size.
 */
static void raphael_fb_clean_dcache(const struct raphael_early_fb_view *view)
{
#if defined(__aarch64__)
    uint64_t ctr;
    uint64_t line_bytes;
    uint64_t start;
    uint64_t bytes;
    uint64_t end;
    uint64_t address;

    start = (uint64_t)(uintptr_t)view->base;
    bytes = (uint64_t)view->stride_bytes * (uint64_t)view->height;
    if (bytes == 0u || start > 0xffffffffffffffffull - bytes) {
        return;
    }
    __asm__ volatile("mrs %0, ctr_el0" : "=r"(ctr));
    line_bytes = 4ull << ((ctr >> 16) & 0xfull);
    end = start + bytes;
    for (address = start & ~(line_bytes - 1ull); address < end;
         address += line_bytes) {
        __asm__ volatile("dc civac, %0" : : "r"(address) : "memory");
    }
    __asm__ volatile("dsb sy" ::: "memory");
    __asm__ volatile("isb" ::: "memory");
#else
    (void)view;
#endif
}

enum raphael_early_fb_status raphael_early_stage_write_xnu_entry(
    const struct raphael_early_fb_view *view)
{
    enum raphael_early_fb_status status;

    status = raphael_early_stage_write(view,
                                       RAPHAEL_EARLY_STAGE_XNU_BOOT_ARGS);
    if (status != RAPHAEL_EARLY_FB_OK) {
        return status;
    }
    raphael_fb_clean_dcache(view);
    return RAPHAEL_EARLY_FB_OK;
}

void raphael_early_stage_mark_xnu_entry(void)
{
    struct raphael_early_fb_view view;

    if (raphael_early_fb_open_board(
            &view,
            (volatile uint32_t *)(uintptr_t)RAPHAEL_EARLY_FB_BASE,
            (uint64_t)RAPHAEL_EARLY_FB_FRAME_BYTES) != RAPHAEL_EARLY_FB_OK) {
        return;
    }
    (void)raphael_early_stage_write_xnu_entry(&view);
}
