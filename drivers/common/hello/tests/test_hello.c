/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host test for the hello external module: verifies the probe value and the
 * link-check marker string. It fails if either exported value drifts.
 */
#include <string.h>

extern const char raphael_hello_marker[];
extern int raphael_hello_probe(void);

int main(void)
{
	if (raphael_hello_probe() != 0x48454c4c) {
		return 1;
	}
	if (strcmp(raphael_hello_marker, "raphael-ios18-hello-module") != 0) {
		return 2;
	}
	return 0;
}
