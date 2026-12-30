/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Mirrors boards/raphael/board.toml [display].early_fb_* facts (T-M1-31,
 * corrected scanout byte order T-M1-33).  Test-synced by
 * tests/test_early_stage.py and
 * drivers/common/early-stage/tests/test_early_stage.c.
 *
 * Sources (pinned raphael-dts commit 59220a048d04516e7fe1dfc094507930166a1e60):
 *   - reserved-memory cont_splash_region reg = 0x9c000000 / 0x02400000:
 *     arch/arm64/boot/dts/qcom/sm8150.dtsi:687-690
 *   - panel 1080x2340 timing:
 *     arch/arm64/boot/dts/qcom/xiaomi/overlay/common/display/
 *     dsi-panel-visionox-fhd-r66456-f11-cmd.dtsi:72-73
 *   - downstream msm fbdev 32 bpp geometry (line_length = xres*bpp,
 *     bits_per_pixel = bpp*8):
 *     drivers/video/fbdev/msm/mdss_fb.c:1299,2661-2678,2710-2718
 *   - actual ABL continuous-splash pixel byte order: BGRX8888, i.e. memory
 *     byte 0 = blue, byte 1 = green, byte 2 = red, byte 3 = X/alpha unused.
 *     T-M1-16 retry-6 wrote FAILURE red RGBA word 0xff0000ff (bytes
 *     FF 00 00 FF) and the panel showed blue while pre-boot camera red was
 *     normal (evidence:2026-12-30-m1-ram-smoke retry-6).  The pinned
 *     splash path uses BGR as well: drivers/video/fbdev/msm/splash.h:18-19
 *     (SPLASH_IMAGE_FORMAT MDP_BGR_888) and
 *     mdss_mdp_splash_logo.c:435 (req->src.format = SPLASH_IMAGE_FORMAT).
 *     On little-endian AArch64 the 32-bit word for logical RGB(0xRRGGBB)
 *     is 0xAARRGGBB (bytes [BB,GG,RR,AA]) so the scanout renders that RGB.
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
#define RAPHAEL_EARLY_FB_FORMAT_BGRX8888 2u
#define RAPHAEL_EARLY_FB_FORMAT RAPHAEL_EARLY_FB_FORMAT_BGRX8888

/*
 * Failure indication is a project-defined stripe height (first rows of the
 * visible frame) independent of hardware timing; it preserves the last
 * successful stage color in the remaining rows.
 */
#define RAPHAEL_EARLY_FB_FAILURE_BAND_ROWS 128u

#endif /* RAPHAEL_EARLY_STAGE_FACTS_H */
