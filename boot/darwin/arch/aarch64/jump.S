/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * aarch64 XNU entry jump wrapper for boot/darwin (T-M1-08).
 *
 * C ABI entry:
 *   raphael_darwin_arch_jump_xnu(entry=x0, handoff=x1, bootargs=x2, size=x3)
 * Branches to entry (x0) with:
 *   x0 = handoff, x1 = bootargs, x2 = bootargs_size
 * Never returns; the entry point is validated by raphael_darwin_prepare.
 */
    .section .text.jump, "ax", %progbits
    .balign 4
    .globl raphael_darwin_arch_jump_xnu
    .type raphael_darwin_arch_jump_xnu, %function
raphael_darwin_arch_jump_xnu:
    mov x4, x0
    mov x0, x1
    mov x1, x2
    mov x2, x3
    br x4
    .size raphael_darwin_arch_jump_xnu, . - raphael_darwin_arch_jump_xnu
