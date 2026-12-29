/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * ABL -> device boot-chain entry (T-M1-23).
 *
 * ABL loads the gzip-compressed arm64 Image at the configured load base and
 * enters the 64-byte arm64 Image header (code0 branch -> raphael_device_entry)
 * following the Linux arm64 boot protocol (pinned
 * Documentation/arch/arm64/booting.rst:75-86,135-140,160-176):
 *   x0 = physical address of the bootloader FDT
 *   x1 = x2 = x3 = 0
 *   MMU off, DAIF masked, non-secure EL2/EL1
 *
 * The entry masks DAIF defensively, sets the static stack, clears the
 * NOLOAD .bss span (C static storage must start zeroed), computes the actual
 * image base PC-relatively (__image_start) and calls
 * raphael_device_main(dtb_phys, runtime_base).  On any failure the image
 * halts in wfe and never jumps to an unvalidated stage.
 */
    .section .text.entry, "ax", %progbits
    .balign 4
    .globl raphael_device_entry
    .type raphael_device_entry, %function
raphael_device_entry:
    msr daifset, #0xf
    mov x19, x0
    adrp x20, __image_start
    add x20, x20, :lo12:__image_start
    adrp x0, __device_stack_top
    add x0, x0, :lo12:__device_stack_top
    mov sp, x0
    adrp x0, __bss_start
    add x0, x0, :lo12:__bss_start
    adrp x1, __bss_end
    add x1, x1, :lo12:__bss_end
.Ldevice_zero_bss:
    cmp x0, x1
    b.hs .Ldevice_bss_done
    str xzr, [x0], #8
    b .Ldevice_zero_bss
.Ldevice_bss_done:
    mov x0, x19
    mov x1, x20
    bl raphael_device_main
.Ldevice_halt:
    wfe
    b .Ldevice_halt
    .size raphael_device_entry, . - raphael_device_entry
