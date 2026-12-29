/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * libSweetNoJIT.dylib: disable JavaScriptCore JIT in WebContent.
 *
 * Evidence: workspace record 2026-12-26-opt4 (结论.md:102-103) observed
 * WebContent dying with EXC_BAD_INSTRUCTION on the PAC-less Snapdragon 855
 * when JavaScriptCore emitted `retab` (0xd65f0fff) from LinkBuffer::linkCode,
 * and recorded that setting JSC_useJIT=0 / JavaScriptCoreUseJIT=0 before
 * JavaScriptCore initializes lets WebContent render pages. Injecting this
 * dylib via LC_LOAD_DYLIB keeps the WebContent process in place, unlike an
 * execve wrapper that changes pidversion and invalidates RunningBoard's
 * cached audit token (T-M2-16 re-verification on the new rootfs is pending).
 *
 * dyld runs dylib initializers before the executable's main entry point, so
 * setting the environment in the constructor happens before WebKit/JSC
 * starts. Both spellings are written because evidence logged both values
 * (JSC=0 JSC2=0) as the working mechanism.
 */
#if !defined(_POSIX_C_SOURCE)
#define _POSIX_C_SOURCE 200809L
#endif

#include <stdlib.h>

__attribute__((constructor))
static void
raphael_sweet_nojit_init(void)
{
	(void)setenv("JSC_useJIT", "0", 1);
	(void)setenv("JavaScriptCoreUseJIT", "0", 1);
}
