/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Mirrors boards/raphael/board.toml [display].early_fb_* facts (T-M1-31);
 * test-synced by tests/test_early_stage.py and
 * drivers/common/early-stage/tests/test_early_stage.c.
 *
 * Sources (pinned raphael-dts commit 59220a048d04516e7fe1dfc094507930166a1e60):
 *   - reserved-memory cont_splash_region reg = 0x9c000000 / 0x02400000:
 *     arch/arm64/boot/dts/qcom/sm8150.dtsi:687-690
 *   - panel 1080x2340 timing:
 *     arch/arm64/boot/dts/qcom/xiaomi/overlay/common/display/
 *     dsi-panel-visionox-fhd-r66456-f11-cmd.dtsi:72-73
 *   - default framebuffer format MDP_RGBA_8888 (red byte 0, green 8-bit at
 *     byte 1, blue byte 2, alpha byte 3; bpp=4) and line_length = xres*bpp,
 *     bits_per_pixel = bpp*8:
 *     drivers/video/fbdev/msm/mdss_fb.c:1299,2661-2678,2710-2718
 *
 * The active frame is stride * height = 4320 * 2340 = 10,108,800 = 0x9a3f80
 * bytes (page-rounded smem length 0x9a4000) and fits inside the 36 MiB
 * reserved region; the writer is bounded to this frame.
 */
#ifndef RAPHAEL_EARLY_STAGE_FACTS_H
#define RAPHAEL_EARLY_STAGE_FACTS_H

#define RAPHAEL_EARLY_FB_BASE 0x9C000000u
#define RAPHAEL_EARLY_FB_RESERVED_SIZE 0x2400000u
#define RAPHAEL_EARLY_FB_WIDTH 1080u
#define RAPHAEL_EARLY_FB_HEIGHT 2340u
#define RAPHAEL_EARLY_FB_BPP 32u
#define RAPHAEL_EARLY_FB_STRIDE_BYTES 4320u
#define RAPHAEL_EARLY_FB_FRAME_BYTES 0x9A3F80u
#define RAPHAEL_EARLY_FB_FORMAT_RGBA8888 1u
#define RAPHAEL_EARLY_FB_FORMAT RAPHAEL_EARLY_FB_FORMAT_RGBA8888

/*
 * Failure indication is a project-defined stripe height (first rows of the
 * visible frame) independent of hardware timing; it preserves the last
 * successful stage color in the remaining rows.
 */
#define RAPHAEL_EARLY_FB_FAILURE_BAND_ROWS 128u

#endif /* RAPHAEL_EARLY_STAGE_FACTS_H */
