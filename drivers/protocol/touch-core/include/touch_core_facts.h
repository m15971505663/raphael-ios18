/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Mirrors boards/raphael/board.toml [touch] facts (T-M2-07).
 * tests/test_touch_core.py verifies every value stays in sync with the board
 * file; do not edit independently.
 *
 * Source facts (pins/linux-reference.toml):
 *   mainline adc218676eef25575469234709c2d87185ca223a
 *     arch/arm64/boot/dts/qcom/sm8150.dtsi
 *     drivers/i2c/busses/i2c-qcom-geni.c
 *   raphael-dts 59220a048d04516e7fe1dfc094507930166a1e60
 *     arch/arm64/boot/dts/qcom/xiaomi/overlay/raphael/raphael-sm8150.dtsi
 *     arch/arm64/boot/dts/qcom/xiaomi/overlay/raphael/raphael-pinctrl.dtsi
 *     drivers/input/touchscreen/xiaomi/goodix_driver_gt9886/goodix_ts_core.c
 *     drivers/input/touchscreen/xiaomi/goodix_driver_gt9886/goodix_ts_i2c.c
 */
#ifndef RAPHAEL_TOUCH_CORE_FACTS_H
#define RAPHAEL_TOUCH_CORE_FACTS_H

#include "touch_core.h"

#define TOUCH_CORE_FACT_IC                         "GT9886"
#define TOUCH_CORE_FACT_COMPATIBLE                 "goodix,gt9889"
#define TOUCH_CORE_FACT_I2C_BUS                    "qupv3_se19_i2c"
#define TOUCH_CORE_FACT_I2C_BASE                   "0xc88000"
#define TOUCH_CORE_FACT_I2C_SIZE                   "0x4000"
#define TOUCH_CORE_FACT_I2C_COMPATIBLE             "qcom,geni-i2c"
#define TOUCH_CORE_FACT_I2C_CLOCK                  "GCC_QUPV3_WRAP2_S2_CLK"
#define TOUCH_CORE_FACT_CFG_NAME                   "goodix_gt9886_cfg_f11.bin"
#define TOUCH_CORE_FACT_FW_NAME                    "goodix_gt9886_fw_f11.bin"
#define TOUCH_CORE_FACT_SENSOR0_LIMIT_NAME         "goodix_gt9886_limit_f11_second.tporder"
#define TOUCH_CORE_FACT_SENSOR1_LIMIT_NAME         "goodix_gt9886_limit_f11_first.tporder"
#define TOUCH_CORE_FACT_I2C_ADDR                   0x5du
#define TOUCH_CORE_FACT_I2C_CLOCK_HZ               100000u
#define TOUCH_CORE_FACT_I2C_IRQ_GIC_SPI            584u
#define TOUCH_CORE_FACT_I2C_MAX_TRANSFER           256u
#define TOUCH_CORE_FACT_REGISTER_ADDR_BYTES        2u
#define TOUCH_CORE_FACT_RESET_GPIO                 54u
#define TOUCH_CORE_FACT_IRQ_GPIO                   122u
#define TOUCH_CORE_FACT_VDD_GPIO                   98u
#define TOUCH_CORE_FACT_AVDD_GPIO                  100u
#define TOUCH_CORE_FACT_IRQ_FLAGS                  2u
#define TOUCH_CORE_FACT_VTOUCH_LOAD                600000u
#define TOUCH_CORE_FACT_PANEL_MAX_ID               10u
#define TOUCH_CORE_FACT_PANEL_MAX_X                1079u
#define TOUCH_CORE_FACT_PANEL_MAX_Y                2339u
#define TOUCH_CORE_FACT_PANEL_MAX_W                127u
#define TOUCH_CORE_FACT_PANEL_MAX_P                127u
#define TOUCH_CORE_FACT_PANEL_MAX_FOD              127u
#define TOUCH_CORE_FACT_POWER_ON_DELAY_US          300000u
#define TOUCH_CORE_FACT_POWER_OFF_DELAY_US         5000u
#define TOUCH_CORE_FACT_RESET_ASSERT_US            2000u
#define TOUCH_CORE_FACT_RESET_RELEASE_MS           100u
#define TOUCH_CORE_FACT_RESET_ASSERT_LEVEL         0u
#define TOUCH_CORE_FACT_RESET_RELEASE_LEVEL        1u
#define TOUCH_CORE_FACT_IRQ_GPIO_INIT_LEVEL        1u
#define TOUCH_CORE_FACT_PINCTRL_ACTIVE_DRIVE_STRENGTH        16u
#define TOUCH_CORE_FACT_PINCTRL_ACTIVE_BIAS_PULL_UP         1u
#define TOUCH_CORE_FACT_PINCTRL_SUSPEND_INT_DRIVE_STRENGTH   16u
#define TOUCH_CORE_FACT_PINCTRL_SUSPEND_INT_INPUT_ENABLE    1u
#define TOUCH_CORE_FACT_PINCTRL_SUSPEND_RESET_DRIVE_STRENGTH 16u
#define TOUCH_CORE_FACT_PINCTRL_SUSPEND_RESET_BIAS_DISABLE  1u
#define TOUCH_CORE_FACT_PINCTRL_SUSPEND_RESET_OUTPUT_HIGH   1u

#endif /* RAPHAEL_TOUCH_CORE_FACTS_H */
