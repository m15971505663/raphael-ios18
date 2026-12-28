/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal M0 external module: self-contained (no headers, no external symbols)
 * so the macOS CI spike can compile it to an object and link it into a vanilla
 * XNU kernel through the external-object link hook.
 */
__attribute__((used)) const char raphael_hello_marker[] =
    "raphael-ios18-hello-module";

__attribute__((used)) int raphael_hello_probe(void)
{
	return 0x48454c4c;
}
