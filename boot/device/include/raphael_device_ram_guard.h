/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Boot-chain RAM watchdog guard glue (T-M1-37).
 *
 * Arms the PMIC PON bootloader spare/reason and the SoC watchdog just
 * before jumping to XNU so a failed debug RAM boot returns to fastboot.
 */
#ifndef RAPHAEL_DEVICE_RAM_GUARD_H
#define RAPHAEL_DEVICE_RAM_GUARD_H

#ifdef __cplusplus
extern "C" {
#endif

/*
 * Initialize the SPMI PMIC arbiter over the boot-time physical MMIO windows
 * and arm the PON spare + hardware watchdog using the compile-time timeout
 * RAPHAEL_RAM_GUARD_TIMEOUT_S.  Returns 0 on success, nonzero on failure.
 */
int raphael_device_ram_guard_arm_pre_jump(void);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_DEVICE_RAM_GUARD_H */
