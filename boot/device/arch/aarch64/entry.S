/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * ABL -> device boot-chain entry (T-M1-23) and persistent exception vectors
 * (T-M1-32, T-M1-33).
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
 * clears the NOLOAD .bss span (C static storage must start zeroed), publishes
 * the runtime image base for fault decoding, installs the EL1 exception
 * vectors (and VBAR_EL2 as well when entered at EL2, since
 * booting.rst:171-172 permits non-secure EL2 or EL1 and XNU start.s only
 * configures EL1 registers), computes the actual image base PC-relatively
 * (__image_start) and calls raphael_device_main(dtb_phys, runtime_base).  On
 * any failure the image halts in wfe and never jumps to an unvalidated stage.
 *
 * Exception handling (T-M1-33): the 16-entry AArch64 vector table preserves
 * the exact slot index (0..15: current EL SP0/SPx, lower EL AArch64/AArch32
 * x sync/IRQ/FIQ/SError) in x0.  The common handler masks DAIF, selects the
 * banked ESR/ELR/FAR/SPSR registers matching CurrentEL (EL2 bank when
 * CurrentEL>>2 == 2, otherwise EL1 bank), resets SP to the already-
 * initialized static stack top (never relies on the interrupted/ABL stack),
 * and calls raphael_device_exception_report(slot, esr, elr, far, spsr, el)
 * which paints the persistent machine-readable fault page.  It never returns
 * and halts forever in wfe so the fault page remains visible until the
 * watchdog resets the SoC.  The normal return path is unchanged.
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
    /* Publish runtime image base before vectors can be taken. */
    adrp x1, raphael_device_runtime_base
    add x1, x1, :lo12:raphael_device_runtime_base
    str x20, [x1]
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
     * 128 bytes.  Every slot loads its exact index (0..15) into x0 and
     * branches to the shared handler, preserving the exception group/type.
     */
    .section .vectors, "ax", %progbits
    .balign 2048
    .globl raphael_device_exception_vectors
    .type raphael_device_exception_vectors, %object
raphael_device_exception_vectors:
    .macro raphael_vector_slot index
    .balign 128
    mov x0, #\index
    b .Ldevice_exc_common
    .endm
    raphael_vector_slot 0
    raphael_vector_slot 1
    raphael_vector_slot 2
    raphael_vector_slot 3
    raphael_vector_slot 4
    raphael_vector_slot 5
    raphael_vector_slot 6
    raphael_vector_slot 7
    raphael_vector_slot 8
    raphael_vector_slot 9
    raphael_vector_slot 10
    raphael_vector_slot 11
    raphael_vector_slot 12
    raphael_vector_slot 13
    raphael_vector_slot 14
    raphael_vector_slot 15
    .balign 2048
    .size raphael_device_exception_vectors, . - raphael_device_exception_vectors

.Ldevice_exc_common:
    msr daifset, #0xf
    mov x9, x0
    mrs x10, CurrentEL
    lsr x10, x10, #2
    cmp x10, #2
    b.eq .Ldevice_exc_el2
    mrs x1, esr_el1
    mrs x2, elr_el1
    mrs x3, far_el1
    mrs x4, spsr_el1
    b .Ldevice_exc_regs
.Ldevice_exc_el2:
    mrs x1, esr_el2
    mrs x2, elr_el2
    mrs x3, far_el2
    mrs x4, spsr_el2
.Ldevice_exc_regs:
    msr spsel, #1
    adrp x5, __device_stack_top
    add x5, x5, :lo12:__device_stack_top
    mov sp, x5
    mov x0, x9
    mov x5, x10
    bl raphael_device_exception_report
.Ldevice_exc_halt:
    wfe
    b .Ldevice_exc_halt
