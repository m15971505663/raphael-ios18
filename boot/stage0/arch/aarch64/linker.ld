/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Linker script for boot/stage0 aarch64 freestanding image (T-M1-06).
 * Linked at LMA 0 as a relocatable-layout image: entry and internal calls use
 * PC-relative forms (adrp/bl), so the packer (T-M1-09) chooses the final load
 * address and entry offset without absolute relocations.
 */
ENTRY(raphael_stage0_entry)

SECTIONS
{
    . = 0x0;
    .text : {
        KEEP(*(.text.entry))
        *(.text.jump)
        *(.text .text.*)
    }
    .rodata : {
        *(.rodata .rodata.*)
    }
    .data : {
        *(.data .data.*)
    }
    .bss (NOLOAD) : {
        *(.bss.stack)
        *(.bss .bss.*)
        *(COMMON)
    }
    /DISCARD/ : {
        *(.comment)
        *(.note .note.*)
        *(.eh_frame .eh_frame_hdr)
    }
}
