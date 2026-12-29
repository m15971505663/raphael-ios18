/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include "raphael_tool_util.h"

#include <stddef.h>

bool
raphael_tool_parse_uint(const char *text, uint32_t max_value, uint32_t *out)
{
	uint64_t value = 0;

	if (text == NULL || text[0] == '\0' || out == NULL) {
		return false;
	}
	for (const char *p = text; *p != '\0'; p++) {
		if (*p < '0' || *p > '9') {
			return false;
		}
		value = value * 10u + (uint64_t)(*p - '0');
		if (value > (uint64_t)max_value) {
			return false;
		}
	}
	*out = (uint32_t)value;
	return true;
}
