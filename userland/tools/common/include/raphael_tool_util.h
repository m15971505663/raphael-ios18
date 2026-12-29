/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Shared portable helpers for raphael-ios18 userland command-line tools.
 * Pure C11: no libc calls, no OS headers, host-testable.
 */
#ifndef RAPHAEL_TOOL_UTIL_H
#define RAPHAEL_TOOL_UTIL_H

#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/*
 * Parse a strictly unsigned decimal integer from text into *out.
 *
 * Accepted: one or more ASCII digits '0'..'9' with value <= max_value.
 * Rejected: NULL/empty text, signs, whitespace, trailing characters,
 *           values above max_value.
 * *out is left untouched on failure.
 * Returns true on success.
 */
bool raphael_tool_parse_uint(const char *text, uint32_t max_value, uint32_t *out);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_TOOL_UTIL_H */
