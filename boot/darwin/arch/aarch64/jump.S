/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * aarch64 XNU entry jump wrapper for boot/darwin (T-M1-18).
 *
 * XNU arm64 entry ABI verified at pinned xnu-11215.81.4 commit
 * d4514f0bc1d3f944c22d92e68b646ac3fb40d452:
 *   osfmk/arm64/start.s:229-232  _start branches to start_first_cpu
 *   osfmk/arm64/start.s:460-472  start_first_cpu: "x0 - Boot args";
 *                                "mov x20, x0"
 *   osfmk/arm64/start.s:481-486  pre-MMU loads from [x20, BA_*]
 *
 * C ABI entry:
 *   raphael_darwin_arch_jump_xnu(entry=x0, boot_args=x1)
 * Branches to entry with:
 *   x0 = boot_args (physical pointer to struct boot_args)
 * Never returns; the entry point and boot_args are validated by
 * raphael_darwin_xnu_prepare.
 */
    .section .text.jump, "ax", %progbits
    .balign 4
    .globl raphael_darwin_arch_jump_xnu
    .type raphael_darwin_arch_jump_xnu, %function
raphael_darwin_arch_jump_xnu:
    mov x2, x0
    mov x0, x1
    br x2
    .size raphael_darwin_arch_jump_xnu, . - raphael_darwin_arch_jump_xnu
