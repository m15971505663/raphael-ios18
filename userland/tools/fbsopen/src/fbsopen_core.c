/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include "fbsopen_core.h"

#include <stdbool.h>
#include <stddef.h>
#include <string.h>

static bool
fbsopen_bundle_char(char c)
{
	return (c >= 'A' && c <= 'Z') ||
	    (c >= 'a' && c <= 'z') ||
	    (c >= '0' && c <= '9') ||
	    c == '.' || c == '_' || c == '-';
}

static bool
fbsopen_bundle_valid(const char *bundle, size_t length)
{
	bool saw_dot = false;
	bool label_has_char = false;

	if (length < 1u || length > FBSOPEN_BUNDLE_MAX) {
		return false;
	}
	if (bundle[0] == '.' || bundle[length - 1u] == '.') {
		return false;
	}
	for (size_t i = 0; i < length; i++) {
		char c = bundle[i];
		if (!fbsopen_bundle_char(c)) {
			return false;
		}
		if (c == '.') {
			if (!label_has_char) {
				return false;
			}
			saw_dot = true;
			label_has_char = false;
		} else {
			label_has_char = true;
		}
	}
	return saw_dot && label_has_char;
}

enum fbsopen_status
fbsopen_parse_args(int argc, const char *const *argv, struct fbsopen_request *out)
{
	struct fbsopen_request parsed;
	size_t length;

	if (argv == NULL || out == NULL) {
		return FBSOPEN_ERR_USAGE;
	}
	if (argc != 2 || argv[1] == NULL) {
		return FBSOPEN_ERR_USAGE;
	}
	length = strlen(argv[1]);
	if (!fbsopen_bundle_valid(argv[1], length)) {
		return FBSOPEN_ERR_INVALID_BUNDLE;
	}
	memset(&parsed, 0, sizeof(parsed));
	memcpy(parsed.bundle_id, argv[1], length + 1u);
	*out = parsed;
	return FBSOPEN_OK;
}

const char *
fbsopen_status_message(enum fbsopen_status status)
{
	switch (status) {
	case FBSOPEN_OK:
		return "ok";
	case FBSOPEN_ERR_USAGE:
		return "usage: fbsopen BUNDLE";
	case FBSOPEN_ERR_INVALID_BUNDLE:
		return "invalid bundle identifier";
	default:
		return "unknown status";
	}
}
