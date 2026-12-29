/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * sweetreboot: request the next reboot mode by writing the kernel sysctl
 * kern.sweet_reboot_mode, then invoke reboot(RB_AUTOBOOT).
 *
 * The sysctl is required; if the running kernel does not expose it this tool
 * fails explicitly without rebooting (no silent fallback). The new
 * raphael-ios18 kernel series does not yet provide kern.sweet_reboot_mode;
 * wiring the platform reboot policy to a root-only sysctl is tracked as a
 * pending kernel task (see userland/tools/README.md).
 */
#include "sweetreboot_core.h"

#include <errno.h>
#include <stddef.h>
#include <stdio.h>
#include <string.h>

extern int sysctlbyname(const char *, void *, size_t *, void *, size_t);
extern int reboot(int);
extern unsigned int geteuid(void);

int
main(int argc, char **argv)
{
	enum sweetreboot_mode mode;
	enum sweetreboot_status status =
	    sweetreboot_parse_args(argc, (const char *const *)argv, &mode);
	const char *mode_name;
	int rc;

	if (status != SWEETREBOOT_OK) {
		fprintf(stderr, "sweetreboot: %s\n", sweetreboot_status_message(status));
		return 2;
	}
	mode_name = sweetreboot_mode_name(mode);
	if (mode_name == NULL) {
		fprintf(stderr, "sweetreboot: invalid mode\n");
		return 2;
	}
	if (geteuid() != 0u) {
		fprintf(stderr, "sweetreboot: root privileges required\n");
		return 4;
	}
	rc = sysctlbyname(SWEETREBOOT_SYSCTL, NULL, NULL, (void *)mode_name,
	    strlen(mode_name) + 1u);
	if (rc != 0) {
		fprintf(stderr, "sweetreboot: sysctl %s=%s failed: %s\n",
		    SWEETREBOOT_SYSCTL, mode_name, strerror(errno));
		return 3;
	}
	printf("sweetreboot: next reboot mode %s\n", mode_name);
	fflush(stdout);
	if (reboot(0) != 0) {
		fprintf(stderr, "sweetreboot: reboot failed: %s\n", strerror(errno));
		return 5;
	}
	return 0;
}
