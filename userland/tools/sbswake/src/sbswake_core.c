/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include "sbswake_core.h"

#include <stddef.h>
#include <string.h>

enum sbswake_status
sbswake_parse_args(int argc, const char *const *argv, struct sbswake_command *out)
{
	struct sbswake_command parsed = { false };

	if (argv == NULL || out == NULL) {
		return SBSWAKE_ERR_USAGE;
	}
	if (argc == 1) {
		*out = parsed;
		return SBSWAKE_OK;
	}
	if (argc == 2 && argv[1] != NULL && strcmp(argv[1], "u") == 0) {
		parsed.undim = true;
		*out = parsed;
		return SBSWAKE_OK;
	}
	return SBSWAKE_ERR_USAGE;
}

const char *
sbswake_status_message(enum sbswake_status status)
{
	switch (status) {
	case SBSWAKE_OK:
		return "ok";
	case SBSWAKE_ERR_USAGE:
		return "usage: sbswake [u]";
	default:
		return "unknown status";
	}
}
