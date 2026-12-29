/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include "sweetreboot_core.h"

#include <stddef.h>
#include <string.h>

enum sweetreboot_status
sweetreboot_parse_args(int argc, const char *const *argv, enum sweetreboot_mode *out_mode)
{
	const char *value;
	enum sweetreboot_mode parsed;

	if (argv == NULL || out_mode == NULL) {
		return SWEETREBOOT_ERR_USAGE;
	}
	if (argc != 2 || argv[1] == NULL) {
		return SWEETREBOOT_ERR_USAGE;
	}
	value = argv[1];
	if (strcmp(value, "normal") == 0) {
		parsed = SWEETREBOOT_MODE_NORMAL;
	} else if (strcmp(value, "bootloader") == 0 || strcmp(value, "fastboot") == 0) {
		parsed = SWEETREBOOT_MODE_BOOTLOADER;
	} else if (strcmp(value, "recovery") == 0) {
		parsed = SWEETREBOOT_MODE_RECOVERY;
	} else {
		return SWEETREBOOT_ERR_UNKNOWN_MODE;
	}
	*out_mode = parsed;
	return SWEETREBOOT_OK;
}

const char *
sweetreboot_mode_name(enum sweetreboot_mode mode)
{
	switch (mode) {
	case SWEETREBOOT_MODE_NORMAL:
		return "normal";
	case SWEETREBOOT_MODE_BOOTLOADER:
		return "bootloader";
	case SWEETREBOOT_MODE_RECOVERY:
		return "recovery";
	default:
		return NULL;
	}
}

const char *
sweetreboot_status_message(enum sweetreboot_status status)
{
	switch (status) {
	case SWEETREBOOT_OK:
		return "ok";
	case SWEETREBOOT_ERR_USAGE:
		return "usage: sweetreboot normal|bootloader|recovery|fastboot";
	case SWEETREBOOT_ERR_UNKNOWN_MODE:
		return "unknown reboot mode";
	default:
		return "unknown status";
	}
}
