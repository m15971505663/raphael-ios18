/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * aarch64 freestanding entry and next-stage jump for boot/stage0 (T-M1-06).
 *
 * Entry ABI (from ABL integration, T-M1-09):
 *   x0 = payload base (8-byte aligned)
 *   x1 = payload size (bytes)
 * Sets up the minimal static stack, calls raphael_stage0_main, and halts in
 * wfe if it returns (validation failed; never jumps silently).
 *
 * Next-stage jump ABI:
 *   raphael_stage0_arch_jump(entry=x0, handoff=x1, request=x2)
 *   -> branch to entry with x0=handoff, x1=request (never returns).
 */
#include "stage0_arch_defs.h"

    .section .text.entry, "ax", %progbits
    .balign 4
    .globl raphael_stage0_entry
    .type raphael_stage0_entry, %function
raphael_stage0_entry:
    mov x19, x0
    mov x20, x1
    adrp x0, raphael_stage0_stack_top
    add x0, x0, :lo12:raphael_stage0_stack_top
    mov sp, x0
    mov x0, x19
    mov x1, x20
    bl raphael_stage0_main
.Lstage0_halt:
    wfe
    b .Lstage0_halt
    .size raphael_stage0_entry, . - raphael_stage0_entry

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

    .section .bss.stack, "aw", %nobits
    .balign RAPHAEL_STAGE0_STACK_ALIGN
    .globl raphael_stage0_stack_bottom
raphael_stage0_stack_bottom:
    .space RAPHAEL_STAGE0_STACK_SIZE
    .globl raphael_stage0_stack_top
raphael_stage0_stack_top:
