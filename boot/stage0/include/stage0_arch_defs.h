/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Assembler/C constants shared by boot/stage0 arch code (T-M1-06).
 * Plain decimal macros only so arch/aarch64/entry.S can include this header.
 */
#ifndef RAPHAEL_STAGE0_ARCH_DEFS_H
#define RAPHAEL_STAGE0_ARCH_DEFS_H

/*
 * Minimal stack for stage0 pure logic: one 4 KiB page (the ARM64 minimum page
 * size) with 16-byte alignment required by AAPCS64. stage0 does no
 * allocation, recursion or large stack locals (the parser context is 104
 * bytes), so 4 KiB is a structural minimum, not a timing/heuristic value.
 */
#define RAPHAEL_STAGE0_STACK_SIZE 4096
#define RAPHAEL_STAGE0_STACK_ALIGN 16

#endif /* RAPHAEL_STAGE0_ARCH_DEFS_H */
