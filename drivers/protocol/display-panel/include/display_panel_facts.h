/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Mirrors boards/raphael/board.toml [display] facts (T-M2-06).
 * tests/test_display_panel.py verifies every value stays in sync with the
 * board file; do not edit independently.
 *
 * Source facts (pins/linux-reference.toml):
 *   raphael-dts 59220a048d04516e7fe1dfc094507930166a1e60
 *     arch/arm64/boot/dts/qcom/xiaomi/overlay/common/display/
 *       dsi-panel-visionox-fhd-r66456-f11-cmd.dtsi
 *     arch/arm64/boot/dts/qcom/xiaomi/overlay/common/xiaomi-sm8150-common.dtsi
 *     arch/arm64/boot/dts/qcom/xiaomi/overlay/common/sm8150-sde-display.dtsi
 */
#ifndef RAPHAEL_DISPLAY_PANEL_FACTS_H
#define RAPHAEL_DISPLAY_PANEL_FACTS_H

#include "display_panel.h"

#define DISPLAY_PANEL_FACT_WIDTH                      1080u
#define DISPLAY_PANEL_FACT_HEIGHT                     2340u
#define DISPLAY_PANEL_FACT_BPP                        24u
#define DISPLAY_PANEL_FACT_DSI_LANES                  4u
#define DISPLAY_PANEL_FACT_INTERFACE_MODE             DISPLAY_PANEL_INTERFACE_CMD
#define DISPLAY_PANEL_FACT_VDDIO_UV                   1800000u
#define DISPLAY_PANEL_FACT_VCIE_UV                    3000000u
#define DISPLAY_PANEL_FACT_RESET_GPIO                 6u
#define DISPLAY_PANEL_FACT_TE_GPIO                    8u
#define DISPLAY_PANEL_FACT_BRIGHTNESS_MIN_LEVEL       256u
#define DISPLAY_PANEL_FACT_BRIGHTNESS_MAX_LEVEL       4095u
#define DISPLAY_PANEL_FACT_BRIGHTNESS_REMAP_MAX_LEVEL 2047u
#define DISPLAY_PANEL_FACT_RESET_ASSERT_MS            1u
#define DISPLAY_PANEL_FACT_RESET_DEASSERT_MS          10u
#define DISPLAY_PANEL_FACT_SLEEP_OUT_DELAY_MS         110u
#define DISPLAY_PANEL_FACT_SLEEP_IN_DELAY_MS          120u
#define DISPLAY_PANEL_FACT_REFRESH_HZ                 60u
#define DISPLAY_PANEL_FACT_PANEL_CLOCK_HZ             1100000000u
#define DISPLAY_PANEL_FACT_H_FRONT_PORCH              64u
#define DISPLAY_PANEL_FACT_H_BACK_PORCH               64u
#define DISPLAY_PANEL_FACT_H_PULSE_WIDTH              20u
#define DISPLAY_PANEL_FACT_V_FRONT_PORCH              64u
#define DISPLAY_PANEL_FACT_V_BACK_PORCH               64u
#define DISPLAY_PANEL_FACT_V_PULSE_WIDTH              20u
#define DISPLAY_PANEL_FACT_TE_ENABLED                 1u

#endif /* RAPHAEL_DISPLAY_PANEL_FACTS_H */
