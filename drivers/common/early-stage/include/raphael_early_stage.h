/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Shared early boot stage display for the ABL continuous-splash framebuffer
 * (T-M1-31, T-M1-32, BGRX color order + machine-readable fault page T-M1-33,
 * XNU start.s earliest markers T-M1-34).
 * Single source of truth for the stage enum, logical RGB stage/failure
 * colors, the BGRX8888 pixel encoder, failure-reason colors, the fault-page
 * record codec/painter and bounded framebuffer writer used by the
 * self-developed device boot chain (boot/device), the XNU start.s assembly
 * markers (test-synced BGRX words) and the XNU bring-up glue
 * (drivers/board/raphael/bringup) plus the earliest XNU arm_init entry
 * marker.
 *
 * Design constraints:
 *   - no libc, allocation, MMIO register programming, DSI/MDP init, timing or
 *     retries; callers provide a mapped or physical framebuffer view;
 *   - every write is bounded by the view capacity and the board-derived
 *     active frame (stride * height); invalid views/stages/records write
 *     nothing;
 *   - logical stage/failure colors are stored as RGB 0xRRGGBB (independent
 *     of pixel byte order); the writer encodes each logical RGB into the
 *     view's actual scanout format.  The sourced ABL splash format is
 *     BGRX8888: on little-endian AArch64 the framebuffer word is
 *     0xAARRGGBB (bytes [BB,GG,RR,AA]) so scanout displays (R,G,B);
 *   - a stage update fills the whole active frame with its solid color, so
 *     it is independent of row/column scanning order;
 *   - normal failure indication writes only the first
 *     RAPHAEL_EARLY_FB_FAILURE_BAND_ROWS rows in the failure color,
 *     preserving the last successful stage color; the stage1 failure-code
 *     variant first fills the frame with the sourced failure-reason color
 *     (so the failing stage1 sub-step is visible) and then draws the same
 *     failure band;
 *   - exceptions paint the T-M1-33 machine-readable fault page (white
 *     background + 12x20 black/white cell grid encoding magic/version/
 *     vector/stage/EL/ESR/ELR offset/FAR/SPSR/CRC) and halt in wfe; it is
 *     distinct from normal failure bands and solid stage colors;
 *   - no cache-maintenance instructions on the boot-chain/VM_WIMG_IO paths:
 *     the boot chain runs with the MMU off (Device-nGnRnE data accesses) and
 *     XNU bring-up maps the framebuffer through ml_io_map() with VM_WIMG_IO
 *     (osfmk/arm/io_map.c:88-135,
 *     osfmk/arm64/machine_routines.c:1788-1794), so volatile word stores are
 *     uncached Device writes directly visible to display DMA;
 *   - the T-M1-34 XNU start.s markers at start_first_cpu entry and after the
 *     bootstrap V=P/KVA page tables run with the MMU/caches off: physical
 *     V=P word stores are Device-nGnRnE and directly visible (no stack, no
 *     cache clean). The post-SCTLR marker and the T-M1-32 arm_init entry
 *     marker run after XNU start.s enables caches/MMU and write the
 *     framebuffer through the TTBR0 V=P identity mapping, which is normal
 *     Write-Back cacheable (start.s:585-619, proc_reg.h:1614-1621
 *     ARM_TTE_BOOT_BLOCK / MAIR_WRITEBACK). Those paths therefore
 *     clean+invalidate each written cache line to PoC via CTR_EL0.DminLine
 *     and `dc civac`/`dsb sy` before returning.
 */
#ifndef RAPHAEL_EARLY_STAGE_H
#define RAPHAEL_EARLY_STAGE_H

#include <stdint.h>

#include "raphael_early_stage_facts.h"

#ifdef __cplusplus
extern "C" {
#endif

/*
 * Ordered stage map (single source for boot chain and XNU bringup); RGB is
 * the logical color and the BGRX8888 word is 0xff000000 | RGB:
 *   BOOT_ENTRY           white       0xFFFFFF  raphael_device_main entered
 *   BOOT_HEADER_OK       yellow      0xFFFF00  device header validated
 *   BOOT_PAYLOAD_OK      cyan        0x00FFFF  stage0 payload parsed
 *   BOOT_STAGE1_READY    green       0x00FF00  raphael_device_stage1 entered
 *                                              (locate storage/prepare)
 *   BOOT_STAGE1_PREPARED light green 0x80FF80  stage1 prepare passed, about
 *                                              to jump to XNU
 *   XNU_START_ENTRY      rose        0xFF0080  start.s start_first_cpu entry
 *                                              marker (MMU/caches off,
 *                                              boot_args x0 preserved)
 *   XNU_START_MAP        lime        0x80FF00  V=P + KVA bootstrap mapping
 *                                              built and dsb ish complete
 *                                              (MMU still off)
 *   XNU_START_MMU_ON     azure       0x0080FF  SCTLR_EL1 M/C/I enabled and
 *                                              isb complete (cold boot
 *                                              only; cached write cleaned)
 *   XNU_BOOT_ARGS        blue        0x0000FF  XNU arm_init entry reached /
 *                                              boot_args accepted in raphael
 *                                              bringup (written twice;
 *                                              idempotent)
 *   XNU_CLOCK_RPMH       magenta     0xFF00FF  clock-rpmh init completed
 *   XNU_PLATFORM         orange      0xFF8000  platform init completed
 *   XNU_CPU              purple      0x8000FF  PSCI/cpu + CPUSS clocks done
 *   XNU_READY            teal        0x008080  bring-up ready
 *   FAILURE              red         0xFF0000  failure stripe only (not
 *                                              writable as a full-frame
 *                                              stage)
 */
enum raphael_early_stage {
    RAPHAEL_EARLY_STAGE_BOOT_ENTRY = 0,
    RAPHAEL_EARLY_STAGE_BOOT_HEADER_OK = 1,
    RAPHAEL_EARLY_STAGE_BOOT_PAYLOAD_OK = 2,
    RAPHAEL_EARLY_STAGE_BOOT_STAGE1_READY = 3,
    RAPHAEL_EARLY_STAGE_BOOT_STAGE1_PREPARED = 4,
    RAPHAEL_EARLY_STAGE_XNU_START_ENTRY = 5,
    RAPHAEL_EARLY_STAGE_XNU_START_MAP = 6,
    RAPHAEL_EARLY_STAGE_XNU_START_MMU_ON = 7,
    RAPHAEL_EARLY_STAGE_XNU_BOOT_ARGS = 8,
    RAPHAEL_EARLY_STAGE_XNU_CLOCK_RPMH = 9,
    RAPHAEL_EARLY_STAGE_XNU_PLATFORM = 10,
    RAPHAEL_EARLY_STAGE_XNU_CPU = 11,
    RAPHAEL_EARLY_STAGE_XNU_READY = 12,
    RAPHAEL_EARLY_STAGE_FAILURE = 13,
    RAPHAEL_EARLY_STAGE_COUNT = 14
};

/*
 * Persistent stage1 failure codes (T-M1-32). Each reason has a distinct
 * base logical RGB color (HANDOFF intentionally reuses stage1-ready green)
 * and is drawn as that base color with the top failure band.
 */
enum raphael_early_failure_reason {
    RAPHAEL_EARLY_FAILURE_STAGE1_HANDOFF = 0,
    RAPHAEL_EARLY_FAILURE_STAGE1_VALIDATE = 1,
    RAPHAEL_EARLY_FAILURE_STAGE1_RUNTIME = 2,
    RAPHAEL_EARLY_FAILURE_STAGE1_MENU = 3,
    RAPHAEL_EARLY_FAILURE_STAGE1_DARWIN = 4,
    RAPHAEL_EARLY_FAILURE_STAGE1_MAPPING = 5,
    RAPHAEL_EARLY_FAILURE_COUNT = 6
};

enum raphael_early_fb_status {
    RAPHAEL_EARLY_FB_OK = 0,
    RAPHAEL_EARLY_FB_ERR_INVALID_ARGUMENT,
    RAPHAEL_EARLY_FB_ERR_INVALID_GEOMETRY,
    RAPHAEL_EARLY_FB_ERR_UNSUPPORTED_FORMAT,
    RAPHAEL_EARLY_FB_ERR_BOUNDS,
    RAPHAEL_EARLY_FB_ERR_INVALID_STAGE,
    RAPHAEL_EARLY_FB_ERR_INVALID_REASON,
};

/*
 * T-M1-33 machine-readable fault page (30-byte record, 12 columns x 20 rows
 * of 80x100 logical cells inside the 1080x2340 board frame; grid origin
 * (60,170); outer margin is white; cell bit 0 = white, bit 1 = black).
 * Cell index k = row * 12 + col holds bit k of the 30-byte record in
 * little-endian bit order (byte k / 8, bit k % 8).
 *
 * Record byte layout (all multi-byte fields little-endian):
 *   0..3   magic 0x544C4652 ("RFLT" bytes 52 46 4C 54)
 *   4      version = 1
 *   5      vector slot (0..15: index in the AArch64 VBAR table)
 *   6      device fault stage (enum raphael_device_fault_stage)
 *   7      exception level (1 or 2; CurrentEL >> 2)
 *   8..11  ESR (ESR_EL1/ESR_EL2)
 *   12..15 ELR offset from image base (uint32; 0xffffffff if outside)
 *   16..23 FAR (FAR_EL1/FAR_EL2)
 *   24..27 SPSR (SPSR_EL1/SPSR_EL2)
 *   28..29 CRC-16/CCITT-FALSE (poly 0x1021, init 0xffff) over bytes 0..27
 */
#define RAPHAEL_EARLY_FAULT_MAGIC 0x544C4652u
#define RAPHAEL_EARLY_FAULT_VERSION 1u
#define RAPHAEL_EARLY_FAULT_RECORD_BYTES 30u
#define RAPHAEL_EARLY_FAULT_GRID_COLS 12u
#define RAPHAEL_EARLY_FAULT_GRID_ROWS 20u
#define RAPHAEL_EARLY_FAULT_SCREEN_WIDTH 1080u
#define RAPHAEL_EARLY_FAULT_SCREEN_HEIGHT 2340u
#define RAPHAEL_EARLY_FAULT_GRID_X 60u
#define RAPHAEL_EARLY_FAULT_GRID_Y 170u
#define RAPHAEL_EARLY_FAULT_CELL_WIDTH 80u
#define RAPHAEL_EARLY_FAULT_CELL_HEIGHT 100u

struct raphael_early_fault_record {
    uint32_t vector_slot;
    uint32_t stage;
    uint32_t el;
    uint32_t esr;
    uint32_t spsr;
    uint32_t elr_offset;
    uint64_t far;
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

/*
 * Encode logical RGB (0x00RRGGBB) into the framebuffer word for the given
 * pixel format.  Only RAPHAEL_EARLY_FB_FORMAT_BGRX8888 is supported:
 * 0xff000000 | RGB -> little-endian bytes [B,G,R,0xff]; returns 0 for an
 * unsupported format.
 */
uint32_t raphael_early_fb_encode_color(uint32_t pixel_format, uint32_t rgb);

/* Logical RGB (0xRRGGBB) for stage/failure reason (0 for out-of-range). */
uint32_t raphael_early_stage_rgb(enum raphael_early_stage stage);
uint32_t raphael_early_failure_rgb(enum raphael_early_failure_reason reason);

/* Return the BGRX8888 framebuffer word for a stage (0 for out-of-range). */
uint32_t raphael_early_stage_color(enum raphael_early_stage stage);

/* Human-readable stage name (stable, used by tests/documentation). */
const char *raphael_early_stage_name(enum raphael_early_stage stage);

/* Failure-reason encoded word/name helpers (0/"unknown" out-of-range). */
uint32_t raphael_early_failure_color(
    enum raphael_early_failure_reason reason);
const char *raphael_early_failure_name(
    enum raphael_early_failure_reason reason);

/*
 * Fill the complete active frame (stride * height bytes) with the encoded
 * stage color.  FAILURE/out-of-range/invalid view cases return an error
 * without writing any byte.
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

/*
 * Draw a stage1 failure reason: fill the active frame with the reason's
 * base color, then draw the failure stripe over the first band rows.
 * Out-of-range reasons/invalid views return an error without writing.
 */
enum raphael_early_fb_status raphael_early_stage_fail_reason(
    const struct raphael_early_fb_view *view,
    enum raphael_early_failure_reason reason);

/*
 * CRC-16/CCITT-FALSE over a byte buffer (poly 0x1021, init 0xffff, no
 * reflection, xorout 0).  NULL data with nonzero bytes returns 0.
 */
uint16_t raphael_early_fault_crc16(const uint8_t *data, uint64_t bytes);

/*
 * Encode a fault record into the 30-byte little-endian record described
 * above (including CRC).  Returns INVALID_ARGUMENT without writing when
 * record/out is NULL.
 */
enum raphael_early_fb_status raphael_early_fault_encode(
    const struct raphael_early_fault_record *record,
    uint8_t out[RAPHAEL_EARLY_FAULT_RECORD_BYTES]);

/*
 * Draw the T-M1-33 persistent fault page: fill the frame white, then paint
 * black cells for every 1 bit of the 30-byte encoded record on the 12x20
 * grid scaled from the board geometry.  Invalid view/record returns an error
 * without writing any byte.
 */
enum raphael_early_fb_status raphael_early_stage_fault(
    const struct raphael_early_fb_view *view,
    const struct raphael_early_fault_record *record);

/*
 * T-M1-32 earliest XNU arm_init entry marker: write the XNU_BOOT_ARGS blue
 * stage through the supplied view, then clean+invalidate the written cache
 * lines to PoC on AArch64 (needed because arm_init entry still uses the
 * start.s TTBR0 V=P Write-Back bootstrap mapping).  Invalid views write and
 * clean nothing.
 */
enum raphael_early_fb_status raphael_early_stage_write_xnu_entry(
    const struct raphael_early_fb_view *view);

/*
 * Device entry called by the XNU arm_init patch: open the board framebuffer
 * at its physical/identity address RAPHAEL_EARLY_FB_BASE and invoke
 * raphael_early_stage_write_xnu_entry().  Best-effort: failure is ignored and
 * never affects kernel startup.
 */
void raphael_early_stage_mark_xnu_entry(void);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_EARLY_STAGE_H */
