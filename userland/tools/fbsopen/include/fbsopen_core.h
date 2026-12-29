/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable fbsopen contract: argument parsing and error/status strings.
 * The iOS glue (fbsopen_main.c) resolves FrontBoardServices dynamically.
 */
#ifndef FBSOPEN_CORE_H
#define FBSOPEN_CORE_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define FBSOPEN_BUNDLE_MAX 255u

/* FrontBoardServices SPI symbol names (observed in workspace evidence). */
#define FBSOPEN_CLASS_OPTIONS "FBSOpenApplicationOptions"
#define FBSOPEN_CLASS_SERVICE "FBSOpenApplicationService"
#define FBSOPEN_SEL_OPTIONS_WITH_DICTIONARY "optionsWithDictionary:"
#define FBSOPEN_SEL_SERVICE_DEFAULT_ENDPOINT "serviceWithDefaultShellEndpoint"
#define FBSOPEN_SEL_OPEN_APPLICATION "openApplication:withOptions:completion:"
#define FBSOPEN_KEY_UNLOCK_DEVICE "FBSOpenApplicationOptionKeyUnlockDevice"
#define FBSOPEN_KEY_PROMPT_UNLOCK_DEVICE "FBSOpenApplicationOptionKeyPromptUnlockDevice"

enum fbsopen_status {
	FBSOPEN_OK = 0,
	FBSOPEN_ERR_USAGE = 1,
	FBSOPEN_ERR_INVALID_BUNDLE = 2,
};

struct fbsopen_request {
	char bundle_id[FBSOPEN_BUNDLE_MAX + 1u];
};

/*
 * Parse `fbsopen BUNDLE`. Exactly one argument is required.
 * BUNDLE must be a reverse-DNS-style identifier: 1..255 chars from
 * [A-Za-z0-9._-], at least one '.', non-empty dot-separated labels,
 * no leading/trailing dot and no "..".
 * On failure *out is left untouched.
 */
enum fbsopen_status
fbsopen_parse_args(int argc, const char *const *argv, struct fbsopen_request *out);

const char *
fbsopen_status_message(enum fbsopen_status status);

#ifdef __cplusplus
}
#endif

#endif /* FBSOPEN_CORE_H */
