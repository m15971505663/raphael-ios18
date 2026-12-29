/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable sweetreboot contract: restart mode argument parsing and canonical
 * mode string mapping.
 *
 * Evidence: workspace 2026-12-26-opt4/wifi records: `sweetreboot fastboot`
 * writes `kern.sweet_reboot_mode` and prints "next reboot mode bootloader";
 * `docs/ARCHITECTURE.md` 5.5 defines normal/bootloader/recovery restart
 * modes (platform owns semantics). New kernel interface support is pending;
 * the glue fails explicitly if the sysctl is absent.
 */
#ifndef SWEETREBOOT_CORE_H
#define SWEETREBOOT_CORE_H

#include <stdbool.h>

#ifdef __cplusplus
extern "C" {
#endif

#define SWEETREBOOT_SYSCTL "kern.sweet_reboot_mode"

enum sweetreboot_mode {
	SWEETREBOOT_MODE_NORMAL = 0,
	SWEETREBOOT_MODE_BOOTLOADER = 1,
	SWEETREBOOT_MODE_RECOVERY = 2,
};

enum sweetreboot_status {
	SWEETREBOOT_OK = 0,
	SWEETREBOOT_ERR_USAGE = 1,
	SWEETREBOOT_ERR_UNKNOWN_MODE = 2,
};

/*
 * Parse exactly one mode argument:
 *   normal -> normal
 *   bootloader -> bootloader
 *   recovery -> recovery
 *   fastboot -> bootloader (documented alias in workspace usage)
 * Exact lowercase only; extra/missing arguments and unknown values fail and
 * leave *out_mode untouched.
 */
enum sweetreboot_status
sweetreboot_parse_args(int argc, const char *const *argv, enum sweetreboot_mode *out_mode);

/* Canonical lowercase sysctl value / display name ("normal", "bootloader",
 * "recovery"); NULL for invalid enum values. */
const char *
sweetreboot_mode_name(enum sweetreboot_mode mode);

const char *
sweetreboot_status_message(enum sweetreboot_status status);

#ifdef __cplusplus
}
#endif

#endif /* SWEETREBOOT_CORE_H */
