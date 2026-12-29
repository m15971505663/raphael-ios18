/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * aarch64 next-stage jump for boot/stage0 (T-M1-06).
 *
 * C ABI: raphael_stage0_arch_jump(entry=x0, handoff=x1, request=x2)
 * Branches to entry with the shared next-stage ABI:
 *   x0 = const raphael_boot_handoff_t *handoff
 *   x1 = const raphael_boot_request_t *request
 * Never returns on success. Split from entry.S (T-M1-23) so the linked
 * device boot-chain image can reuse the exact same branch ABI without
 * linking the host/ABL-payload stage0 entry wrapper.
 */
    .section .text.jump, "ax", %progbits
    .balign 4
    .globl raphael_stage0_arch_jump
    .type raphael_stage0_arch_jump, %function
raphael_stage0_arch_jump:
    mov x3, x0
    mov x0, x1
    mov x1, x2
    br x3
    .size raphael_stage0_arch_jump, . - raphael_stage0_arch_jump
