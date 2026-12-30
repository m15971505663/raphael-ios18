/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Early boot stage display implementation (T-M1-31, T-M1-32, T-M1-33,
 * T-M1-34).
 *
 * Bounded, freestanding, no libc/MMIO registers.  Stage/failure colors are
 * stored as logical RGB (0xRRGGBB) and encoded to the sourced BGRX8888
 * framebuffer word on write; the exception fault page encodes a 30-byte
 * machine-readable record into a 12x20 black/white grid.  Cache maintenance
 * is used only by the early XNU markers (identity V=P Write-Back mapping:
 * start.s post-SCTLR marker and arm_init entry marker); see
 * include/raphael_early_stage.h for the full contract and
 * include/raphael_early_stage_facts.h for the board fact sources.
 */
#include <stddef.h>

#include "raphael_early_stage.h"

__attribute__((used)) const char raphael_early_stage_marker[] =
    "raphael-ios18-early-stage-module";

/*
 * Logical RGB colors (0x00RRGGBB), independent of framebuffer byte order.
 * BGRX8888 encoding (0xff000000 | RGB) is applied by raphael_fb_word().
 */
static const uint32_t raphael_stage_rgb[RAPHAEL_EARLY_STAGE_COUNT] = {
    [RAPHAEL_EARLY_STAGE_BOOT_ENTRY] = 0xffffffu,        /* white */
    [RAPHAEL_EARLY_STAGE_BOOT_HEADER_OK] = 0xffff00u,    /* yellow */
    [RAPHAEL_EARLY_STAGE_BOOT_PAYLOAD_OK] = 0x00ffffu,   /* cyan */
    [RAPHAEL_EARLY_STAGE_BOOT_STAGE1_READY] = 0x00ff00u, /* green */
    [RAPHAEL_EARLY_STAGE_BOOT_STAGE1_PREPARED] = 0x80ff80u, /* light green */
    [RAPHAEL_EARLY_STAGE_XNU_START_ENTRY] = 0xff0080u,   /* rose */
    [RAPHAEL_EARLY_STAGE_XNU_START_MAP] = 0x80ff00u,     /* lime */
    [RAPHAEL_EARLY_STAGE_XNU_START_MMU_ON] = 0x0080ffu,  /* azure */
    [RAPHAEL_EARLY_STAGE_XNU_BOOT_ARGS] = 0x0000ffu,     /* blue */
    [RAPHAEL_EARLY_STAGE_XNU_CLOCK_RPMH] = 0xff00ffu,    /* magenta */
    [RAPHAEL_EARLY_STAGE_XNU_PLATFORM] = 0xff8000u,      /* orange */
    [RAPHAEL_EARLY_STAGE_XNU_CPU] = 0x8000ffu,           /* purple */
    [RAPHAEL_EARLY_STAGE_XNU_READY] = 0x008080u,         /* teal */
    [RAPHAEL_EARLY_STAGE_FAILURE] = 0xff0000u,           /* red */
};

static const char *const raphael_stage_names[RAPHAEL_EARLY_STAGE_COUNT] = {
    "boot-entry",
    "boot-header-ok",
    "boot-payload-ok",
    "boot-stage1-ready",
    "boot-stage1-prepared",
    "xnu-start-entry",
    "xnu-start-map",
    "xnu-start-mmu-on",
    "xnu-boot-args",
    "xnu-clock-rpmh",
    "xnu-platform",
    "xnu-cpu",
    "xnu-ready",
    "failure",
};

/*
 * Failure-reason logical RGB colors (T-M1-32). HANDOFF intentionally reuses
 * the stage1-ready green so "reached stage1 then storage lookup failed"
 * remains green + failure band; the other five sub-steps use colors
 * separated from all stage colors and from each other.
 */
static const uint32_t raphael_failure_rgb[RAPHAEL_EARLY_FAILURE_COUNT] = {
    [RAPHAEL_EARLY_FAILURE_STAGE1_HANDOFF] = 0x00ff00u,  /* green */
    [RAPHAEL_EARLY_FAILURE_STAGE1_VALIDATE] = 0xa06080u, /* mauve */
    [RAPHAEL_EARLY_FAILURE_STAGE1_RUNTIME] = 0x608000u,  /* olive */
    [RAPHAEL_EARLY_FAILURE_STAGE1_MENU] = 0x400080u,     /* indigo */
    [RAPHAEL_EARLY_FAILURE_STAGE1_DARWIN] = 0x80a0ffu,   /* periwinkle */
    [RAPHAEL_EARLY_FAILURE_STAGE1_MAPPING] = 0xffc080u,  /* peach */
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

static uint32_t raphael_fb_word(uint32_t pixel_format, uint32_t rgb)
{
    return raphael_early_fb_encode_color(pixel_format, rgb);
}

static void raphael_fb_fill_rgb(const struct raphael_early_fb_view *view,
                                uint32_t rgb)
{
    uint32_t color = raphael_fb_word(view->pixel_format, rgb);
    uint64_t frame_bytes;
    uint64_t words;
    uint64_t index;

    frame_bytes = (uint64_t)view->stride_bytes * (uint64_t)view->height;
    words = frame_bytes / 4u;
    for (index = 0u; index < words; index++) {
        view->base[index] = color;
    }
}

static void raphael_fb_fill_band_rgb(const struct raphael_early_fb_view *view,
                                     uint32_t rgb)
{
    uint32_t color = raphael_fb_word(view->pixel_format, rgb);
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

static void raphael_fb_fill_rect(const struct raphael_early_fb_view *view,
                                 uint32_t rgb, uint32_t x, uint32_t y,
                                 uint32_t width, uint32_t height)
{
    uint32_t color = raphael_fb_word(view->pixel_format, rgb);
    uint64_t words_per_row = (uint64_t)view->stride_bytes / 4u;
    uint64_t row;
    uint64_t col;

    for (row = 0u; row < (uint64_t)height; row++) {
        uint64_t base_index = ((uint64_t)y + row) * words_per_row;
        for (col = 0u; col < (uint64_t)width; col++) {
            view->base[base_index + (uint64_t)x + col] = color;
        }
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

uint32_t raphael_early_fb_encode_color(uint32_t pixel_format, uint32_t rgb)
{
    uint32_t red;
    uint32_t green;
    uint32_t blue;

    if (pixel_format != RAPHAEL_EARLY_FB_FORMAT_BGRX8888) {
        return 0u;
    }
    red = (rgb >> 16) & 0xffu;
    green = (rgb >> 8) & 0xffu;
    blue = rgb & 0xffu;
    /* BGRX8888 memory bytes on little-endian: [blue, green, red, 0xff]. */
    return 0xff000000u | (red << 16) | (green << 8) | blue;
}

uint32_t raphael_early_stage_rgb(enum raphael_early_stage stage)
{
    if ((unsigned int)stage >=
        (unsigned int)RAPHAEL_EARLY_STAGE_COUNT) {
        return 0u;
    }
    return raphael_stage_rgb[(unsigned int)stage];
}

uint32_t raphael_early_failure_rgb(
    enum raphael_early_failure_reason reason)
{
    if ((unsigned int)reason >=
        (unsigned int)RAPHAEL_EARLY_FAILURE_COUNT) {
        return 0u;
    }
    return raphael_failure_rgb[(unsigned int)reason];
}

uint32_t raphael_early_stage_color(enum raphael_early_stage stage)
{
    if ((unsigned int)stage >=
        (unsigned int)RAPHAEL_EARLY_STAGE_COUNT) {
        return 0u;
    }
    return raphael_fb_word(RAPHAEL_EARLY_FB_FORMAT,
                           raphael_stage_rgb[(unsigned int)stage]);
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
    return raphael_fb_word(RAPHAEL_EARLY_FB_FORMAT,
                           raphael_failure_rgb[(unsigned int)reason]);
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
    raphael_fb_fill_rgb(view, raphael_stage_rgb[(unsigned int)stage]);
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
    raphael_fb_fill_band_rgb(
        view, raphael_stage_rgb[RAPHAEL_EARLY_STAGE_FAILURE]);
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
    raphael_fb_fill_rgb(view, raphael_failure_rgb[(unsigned int)reason]);
    raphael_fb_fill_band_rgb(
        view, raphael_stage_rgb[RAPHAEL_EARLY_STAGE_FAILURE]);
    return RAPHAEL_EARLY_FB_OK;
}

uint16_t raphael_early_fault_crc16(const uint8_t *data, uint64_t bytes)
{
    uint16_t crc = 0xffffu;
    uint64_t index;
    unsigned int bit;

    if (data == NULL) {
        return 0u;
    }
    for (index = 0u; index < bytes; index++) {
        crc ^= (uint16_t)((uint16_t)data[index] << 8);
        for (bit = 0u; bit < 8u; bit++) {
            if ((crc & 0x8000u) != 0u) {
                crc = (uint16_t)((uint16_t)(crc << 1) ^ 0x1021u);
            } else {
                crc = (uint16_t)(crc << 1);
            }
        }
    }
    return crc;
}

static void raphael_store_le16(uint8_t *out, uint32_t offset, uint32_t value)
{
    out[offset] = (uint8_t)(value & 0xffu);
    out[offset + 1u] = (uint8_t)((value >> 8) & 0xffu);
}

static void raphael_store_le32(uint8_t *out, uint32_t offset, uint32_t value)
{
    out[offset] = (uint8_t)(value & 0xffu);
    out[offset + 1u] = (uint8_t)((value >> 8) & 0xffu);
    out[offset + 2u] = (uint8_t)((value >> 16) & 0xffu);
    out[offset + 3u] = (uint8_t)((value >> 24) & 0xffu);
}

static void raphael_store_le64(uint8_t *out, uint32_t offset, uint64_t value)
{
    unsigned int index;

    for (index = 0u; index < 8u; index++) {
        out[offset + index] = (uint8_t)((value >> (8u * index)) & 0xffu);
    }
}

enum raphael_early_fb_status raphael_early_fault_encode(
    const struct raphael_early_fault_record *record,
    uint8_t out[RAPHAEL_EARLY_FAULT_RECORD_BYTES])
{
    uint16_t crc;

    if (record == NULL || out == NULL) {
        return RAPHAEL_EARLY_FB_ERR_INVALID_ARGUMENT;
    }
    raphael_store_le32(out, 0u, RAPHAEL_EARLY_FAULT_MAGIC);
    out[4] = (uint8_t)RAPHAEL_EARLY_FAULT_VERSION;
    out[5] = (uint8_t)(record->vector_slot & 0xffu);
    out[6] = (uint8_t)(record->stage & 0xffu);
    out[7] = (uint8_t)(record->el & 0xffu);
    raphael_store_le32(out, 8u, record->esr);
    raphael_store_le32(out, 12u, record->elr_offset);
    raphael_store_le64(out, 16u, record->far);
    raphael_store_le32(out, 24u, record->spsr);
    crc = raphael_early_fault_crc16(out, 28u);
    raphael_store_le16(out, 28u, (uint32_t)crc);
    return RAPHAEL_EARLY_FB_OK;
}

enum raphael_early_fb_status raphael_early_stage_fault(
    const struct raphael_early_fb_view *view,
    const struct raphael_early_fault_record *record)
{
    enum raphael_early_fb_status status;
    uint8_t bytes[RAPHAEL_EARLY_FAULT_RECORD_BYTES];
    uint32_t grid_x;
    uint32_t grid_y;
    uint32_t cell_width;
    uint32_t cell_height;
    uint32_t col;
    uint32_t row;

    status = raphael_fb_validate(view);
    if (status != RAPHAEL_EARLY_FB_OK) {
        return status;
    }
    if (record == NULL) {
        return RAPHAEL_EARLY_FB_ERR_INVALID_ARGUMENT;
    }
    /*
     * Scale the board fault grid (1080x2340: origin 60,170, cell 80x100)
     * proportionally to the validated view geometry; reject views too small
     * to hold the grid before touching the framebuffer.
     */
    grid_x = (uint32_t)(((uint64_t)view->width * RAPHAEL_EARLY_FAULT_GRID_X) /
                        RAPHAEL_EARLY_FAULT_SCREEN_WIDTH);
    grid_y = (uint32_t)(((uint64_t)view->height * RAPHAEL_EARLY_FAULT_GRID_Y) /
                        RAPHAEL_EARLY_FAULT_SCREEN_HEIGHT);
    if (grid_x == 0u || grid_y == 0u ||
        (uint64_t)grid_x * 2u >= (uint64_t)view->width ||
        (uint64_t)grid_y * 2u >= (uint64_t)view->height) {
        return RAPHAEL_EARLY_FB_ERR_INVALID_GEOMETRY;
    }
    cell_width = (view->width - 2u * grid_x) /
                 RAPHAEL_EARLY_FAULT_GRID_COLS;
    cell_height = (view->height - 2u * grid_y) /
                  RAPHAEL_EARLY_FAULT_GRID_ROWS;
    if (cell_width == 0u || cell_height == 0u) {
        return RAPHAEL_EARLY_FB_ERR_INVALID_GEOMETRY;
    }
    status = raphael_early_fault_encode(record, bytes);
    if (status != RAPHAEL_EARLY_FB_OK) {
        return status;
    }
    raphael_fb_fill_rgb(view, raphael_stage_rgb[RAPHAEL_EARLY_STAGE_BOOT_ENTRY]);
    for (row = 0u; row < RAPHAEL_EARLY_FAULT_GRID_ROWS; row++) {
        for (col = 0u; col < RAPHAEL_EARLY_FAULT_GRID_COLS; col++) {
            uint32_t index = row * RAPHAEL_EARLY_FAULT_GRID_COLS + col;
            uint32_t bit =
                ((uint32_t)bytes[index / 8u] >> (index % 8u)) & 1u;
            if (bit != 0u) {
                raphael_fb_fill_rect(view, 0x000000u,
                                     grid_x + col * cell_width,
                                     grid_y + row * cell_height,
                                     cell_width, cell_height);
            }
        }
    }
    return RAPHAEL_EARLY_FB_OK;
}

/*
 * Clean+invalidate the written framebuffer lines to PoC. Only the XNU
 * markers after MMU/caches are enabled need this: start.s maps the V=P range
 * with ARM_TTE_BOOT_BLOCK containing ARM_TTE_BLOCK_ATTRINDX(
 * CACHE_ATTRINDX_WRITEBACK) / MAIR_WRITEBACK (Write-Back cacheable), so
 * cached stores are not visible to non-coherent display DMA until cleaned.
 * The start.s post-SCTLR marker implements the same sequence inline in
 * assembly (no stack while early); CTR_EL0.DminLine (bits 19:16, log2 words)
 * gives the cache line size without hard-coding a CPU line size.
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
