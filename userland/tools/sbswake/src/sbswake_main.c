/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * sbswake: report SpringBoard lock state and optionally request screen undim.
 *
 * Evidence: workspace records 2026-12-26-firstboot (SBSGetScreenLockStatus /
 * SBSUndimScreen turn the panel back on; unlock itself requires fbsopen).
 * Symbols are resolved dynamically; no SpringBoardServices headers are used.
 */
#include "sbswake_core.h"

#include <dlfcn.h>
#include <stdbool.h>
#include <stdio.h>

typedef unsigned char sbswake_boolean;

static int
sbswake_run(const struct sbswake_command *command)
{
	void *handle = dlopen(SBSWAKE_FRAMEWORK_PATH, RTLD_NOW);
	int (*get_lock)(sbswake_boolean *) = NULL;
	void (*undim)(void) = NULL;
	sbswake_boolean locked = 0;
	int lock_ret;
	int rc = 0;

	if (handle == NULL) {
		fprintf(stderr, "sbswake: dlopen SpringBoardServices failed: %s\n", dlerror());
		return 3;
	}
	*(void **)(&get_lock) = dlsym(handle, SBSWAKE_SYMBOL_GET_LOCK);
	if (get_lock == NULL) {
		fprintf(stderr, "sbswake: %s symbol missing\n", SBSWAKE_SYMBOL_GET_LOCK);
		dlclose(handle);
		return 3;
	}
	lock_ret = get_lock(&locked);
	printf("sbswake: lock_ret=%d locked=%u\n", lock_ret, locked ? 1u : 0u);
	if (lock_ret != 0) {
		rc = 5;
	}
	if (command->undim) {
		*(void **)(&undim) = dlsym(handle, SBSWAKE_SYMBOL_UNDIM);
		if (undim == NULL) {
			fprintf(stderr, "sbswake: %s symbol missing\n", SBSWAKE_SYMBOL_UNDIM);
			dlclose(handle);
			return 4;
		}
		undim();
		printf("sbswake: undim requested\n");
	}
	dlclose(handle);
	return rc;
}

int
main(int argc, char **argv)
{
	struct sbswake_command command;
	enum sbswake_status status = sbswake_parse_args(argc, (const char *const *)argv, &command);

	if (status != SBSWAKE_OK) {
		fprintf(stderr, "sbswake: %s\n", sbswake_status_message(status));
		return 2;
	}
	return sbswake_run(&command);
}
