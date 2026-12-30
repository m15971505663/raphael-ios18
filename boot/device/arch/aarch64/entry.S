/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * ABL -> device boot-chain entry (T-M1-23) and persistent exception vectors
 * (T-M1-32).
 *
 * ABL loads the gzip-compressed arm64 Image at the configured load base and
 * enters the 64-byte arm64 Image header (code0 branch -> raphael_device_entry)
 * following the Linux arm64 boot protocol (pinned
 * Documentation/arch/arm64/booting.rst:75-86,135-140,160-176):
 *   x0 = physical address of the bootloader FDT
 *   x1 = x2 = x3 = 0
 *   MMU off, DAIF masked, non-secure EL2/EL1
 *
 * The entry masks DAIF defensively, selects SP_ELx, sets the static stack,
 * clears the NOLOAD .bss span (C static storage must start zeroed), installs
 * the EL1 exception vectors (and VBAR_EL2 as well when entered at EL2, since
 * booting.rst:171-172 permits non-secure EL2 or EL1 and XNU start.s only
 * configures EL1 registers), computes the actual image base PC-relatively
 * (__image_start) and calls raphael_device_main(dtb_phys, runtime_base).  On
 * any failure the image halts in wfe and never jumps to an unvalidated stage.
 *
 * Exception handling: all 16 vector slots (current EL SP0/SPx, lower EL
 * AArch64/AArch32; sync/IRQ/FIQ/SError) branch to the minimal handler, which
 * masks DAIF, resets SP to the already-initialized static stack top (never
 * relies on the interrupted/ABL stack), calls the C framebuffer painter
 * raphael_device_exception_report() and halts forever in a wfe loop so the
 * exception pattern remains visible until the watchdog resets the SoC.  The
 * normal return path from raphael_device_main is unchanged.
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
    msr spsel, #1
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
    /* Install persistent exception vectors after the stack/BSS are ready. */
    mrs x0, CurrentEL
    lsr x0, x0, #2
    adrp x1, raphael_device_exception_vectors
    add x1, x1, :lo12:raphael_device_exception_vectors
    msr vbar_el1, x1
    cmp x0, #2
    b.ne .Ldevice_vectors_installed
    msr vbar_el2, x1
.Ldevice_vectors_installed:
    isb
    mov x0, x19
    mov x1, x20
    bl raphael_device_main
.Ldevice_halt:
    wfe
    b .Ldevice_halt
    .size raphael_device_entry, . - raphael_device_entry

    /*
     * 16-entry AArch64 exception vector table, 2 KiB aligned, each slot
     * 128 bytes: sync/IRQ/FIQ/SError for current EL SP0, current EL SPx,
     * lower EL AArch64, lower EL AArch32 (all routed to the minimal handler).
     */
    .section .vectors, "ax", %progbits
    .balign 2048
    .globl raphael_device_exception_vectors
    .type raphael_device_exception_vectors, %object
raphael_device_exception_vectors:
    .balign 128
    b .Ldevice_exc_sync
    .balign 128
    b .Ldevice_exc_irq
    .balign 128
    b .Ldevice_exc_fiq
    .balign 128
    b .Ldevice_exc_serror
    .balign 128
    b .Ldevice_exc_sync
    .balign 128
    b .Ldevice_exc_irq
    .balign 128
    b .Ldevice_exc_fiq
    .balign 128
    b .Ldevice_exc_serror
    .balign 128
    b .Ldevice_exc_sync
    .balign 128
    b .Ldevice_exc_irq
    .balign 128
    b .Ldevice_exc_fiq
    .balign 128
    b .Ldevice_exc_serror
    .balign 128
    b .Ldevice_exc_sync
    .balign 128
    b .Ldevice_exc_irq
    .balign 128
    b .Ldevice_exc_fiq
    .balign 128
    b .Ldevice_exc_serror
    .balign 2048
    .size raphael_device_exception_vectors, . - raphael_device_exception_vectors

.Ldevice_exc_sync:
    mov x0, #0
    b .Ldevice_exc_common
.Ldevice_exc_irq:
    mov x0, #1
    b .Ldevice_exc_common
.Ldevice_exc_fiq:
    mov x0, #2
    b .Ldevice_exc_common
.Ldevice_exc_serror:
    mov x0, #3
    b .Ldevice_exc_common
.Ldevice_exc_common:
    msr daifset, #0xf
    msr spsel, #1
    adrp x1, __device_stack_top
    add x1, x1, :lo12:__device_stack_top
    mov sp, x1
    bl raphael_device_exception_report
.Ldevice_exc_halt:
    wfe
    b .Ldevice_exc_halt
