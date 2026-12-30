/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Shared early boot stage display for the ABL continuous-splash framebuffer
 * (T-M1-31).  Single source of truth for the stage enum, stage colors and
 * bounded RGBA8888 framebuffer writer used by both the self-developed device
 * boot chain (boot/device) and the XNU bring-up glue
 * (drivers/board/raphael/bringup).
 *
 * Design constraints:
 *   - no libc, allocation, MMIO register programming, DSI/MDP init, timing or
 *     retries; callers provide a mapped or physical framebuffer view;
 *   - every write is bounded by the view capacity and the board-derived
 *     active frame (stride * height); invalid views/stages write nothing;
 *   - colors are solid RGBA8888_LE words (bits 0..7 red, 8..15 green,
 *     16..23 blue, 24..31 alpha on little-endian AArch64) so a full-frame
 *     fill is independent of row/column scanning order;
 *   - failure indication writes only the first RAPHAEL_EARLY_FB_FAILURE_BAND_ROWS
 *     rows in the failure color, preserving the last successful stage color;
 *   - no cache-maintenance instructions: the boot chain runs with the MMU
 *     off (Device-nGnRnE data accesses) and XNU maps the framebuffer through
 *     ml_io_map() with VM_WIMG_IO (osfmk/arm/io_map.c:88-135,
 *     osfmk/arm64/machine_routines.c:1788-1794), so volatile word stores are
 *     uncached Device writes directly visible to display DMA.
 */
#ifndef RAPHAEL_EARLY_STAGE_H
#define RAPHAEL_EARLY_STAGE_H

#include <stdint.h>

#include "raphael_early_stage_facts.h"

#ifdef __cplusplus
extern "C" {
#endif

/*
 * Ordered stage map (single source for boot chain and XNU bringup):
 *   BOOT_ENTRY        white   0xffffffff  raphael_device_main entered
 *   BOOT_HEADER_OK    yellow  0xff00ffff  device header validated
 *   BOOT_PAYLOAD_OK   cyan    0xffffff00  stage0 payload parsed
 *   BOOT_STAGE1_READY green   0xff00ff00  stage1 prepare passed, about to jump XNU
 *   XNU_BOOT_ARGS     blue    0xffff0000  boot_args accepted in raphael bringup
 *   XNU_CLOCK_RPMH    magenta 0xffff00ff  clock-rpmh init completed
 *   XNU_PLATFORM      orange  0xff0080ff  platform init completed
 *   XNU_CPU           purple  0xffff0080  PSCI/cpu + CPUSS clocks completed
 *   XNU_READY         teal    0xff808000  bring-up ready
 *   FAILURE           red     0xff0000ff  failure stripe only (not writable
 *                                          as a full-frame stage)
 */
enum raphael_early_stage {
    RAPHAEL_EARLY_STAGE_BOOT_ENTRY = 0,
    RAPHAEL_EARLY_STAGE_BOOT_HEADER_OK = 1,
    RAPHAEL_EARLY_STAGE_BOOT_PAYLOAD_OK = 2,
    RAPHAEL_EARLY_STAGE_BOOT_STAGE1_READY = 3,
    RAPHAEL_EARLY_STAGE_XNU_BOOT_ARGS = 4,
    RAPHAEL_EARLY_STAGE_XNU_CLOCK_RPMH = 5,
    RAPHAEL_EARLY_STAGE_XNU_PLATFORM = 6,
    RAPHAEL_EARLY_STAGE_XNU_CPU = 7,
    RAPHAEL_EARLY_STAGE_XNU_READY = 8,
    RAPHAEL_EARLY_STAGE_FAILURE = 9,
    RAPHAEL_EARLY_STAGE_COUNT = 10
};

enum raphael_early_fb_status {
    RAPHAEL_EARLY_FB_OK = 0,
    RAPHAEL_EARLY_FB_ERR_INVALID_ARGUMENT,
    RAPHAEL_EARLY_FB_ERR_INVALID_GEOMETRY,
    RAPHAEL_EARLY_FB_ERR_UNSUPPORTED_FORMAT,
    RAPHAEL_EARLY_FB_ERR_BOUNDS,
    RAPHAEL_EARLY_FB_ERR_INVALID_STAGE,
};

/*
 * Framebuffer view supplied by the caller.  base/capacity_bytes describe the
 * mapped (XNU) or physical (boot chain, MMU off) buffer; width/height/stride/
 * bpp/pixel_format come from board-derived facts via
 * raphael_early_fb_open_board() on device or explicit synthetic values in
 * host tests.
 */
struct raphael_early_fb_view {
    volatile uint32_t *base;
    uint64_t capacity_bytes;
    uint32_t width;
    uint32_t height;
    uint32_t stride_bytes;
    uint32_t bits_per_pixel;
    uint32_t pixel_format;
};

/*
 * Construct/validate a generic view.  Rejects NULL/unaligned base, zero
 * dimensions, unsupported format/bpp, non-word-aligned/short stride,
 * arithmetic overflow and capacity smaller than stride*height.  On failure
 * *out is left untouched.
 */
enum raphael_early_fb_status raphael_early_fb_view_init(
    struct raphael_early_fb_view *out, volatile uint32_t *base,
    uint64_t capacity_bytes, uint32_t width, uint32_t height,
    uint32_t stride_bytes, uint32_t bits_per_pixel, uint32_t pixel_format);

/*
 * Validate a board framebuffer window mapped with at least
 * RAPHAEL_EARLY_FB_FRAME_BYTES bytes.  The resulting view capacity is capped
 * at RAPHAEL_EARLY_FB_FRAME_BYTES so writes never exceed the active frame
 * (and therefore never exceed the reserved splash region).  On failure *out
 * is left untouched.
 */
enum raphael_early_fb_status raphael_early_fb_open_board(
    struct raphael_early_fb_view *out, volatile uint32_t *base,
    uint64_t mapped_size);

/* Return the RGBA8888_LE word for a stage (0 for an out-of-range stage). */
uint32_t raphael_early_stage_color(enum raphael_early_stage stage);

/* Human-readable stage name (stable, used by tests/documentation). */
const char *raphael_early_stage_name(enum raphael_early_stage stage);

/*
 * Fill the complete active frame (stride * height bytes) with the stage
 * color.  FAILURE/out-of-range/invalid view cases return an error without
 * writing any byte.
 */
enum raphael_early_fb_status raphael_early_stage_write(
    const struct raphael_early_fb_view *view, enum raphael_early_stage stage);

/*
 * Draw the failure stripe (first RAPHAEL_EARLY_FB_FAILURE_BAND_ROWS visible
 * rows, clamped to height) in the failure color while preserving the rest of
 * the frame (last successful stage color).  Invalid view returns an error
 * without writing any byte.
 */
enum raphael_early_fb_status raphael_early_stage_fail(
    const struct raphael_early_fb_view *view);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_EARLY_STAGE_H */
