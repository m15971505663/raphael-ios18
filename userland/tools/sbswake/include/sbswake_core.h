/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable sbswake contract: optional "u" argument to request screen undim.
 */
#ifndef SBSWAKE_CORE_H
#define SBSWAKE_CORE_H

#include <stdbool.h>

#ifdef __cplusplus
extern "C" {
#endif

/* SpringBoardServices SPI symbol names (observed in workspace evidence). */
#define SBSWAKE_FRAMEWORK_PATH \
	"/System/Library/PrivateFrameworks/SpringBoardServices.framework/SpringBoardServices"
#define SBSWAKE_SYMBOL_GET_LOCK "SBSGetScreenLockStatus"
#define SBSWAKE_SYMBOL_UNDIM "SBSUndimScreen"

struct sbswake_command {
	bool undim;
};

enum sbswake_status {
	SBSWAKE_OK = 0,
	SBSWAKE_ERR_USAGE = 1,
};

/*
 * Parse `sbswake [u]`: no argument queries lock status; a single exact "u"
 * argument additionally requests SBSUndimScreen. Anything else is rejected.
 * On failure *out is left untouched.
 */
enum sbswake_status
sbswake_parse_args(int argc, const char *const *argv, struct sbswake_command *out);

const char *
sbswake_status_message(enum sbswake_status status);

#ifdef __cplusplus
}
#endif

#endif /* SBSWAKE_CORE_H */
