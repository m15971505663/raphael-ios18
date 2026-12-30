/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Linker script for the linked real-device boot-chain executable (T-M1-23).
 * __image_load_base is supplied by boot/device/build.py via --defsym.  The
 * 64-byte arm64 Image header is prepended by the builder; this ELF starts at
 * image offset 0x40 with the patched device header section.
 */
ENTRY(raphael_device_entry)

SECTIONS
{
    __image_start = __image_load_base;
    . = __image_load_base + 0x40;
    .device_header : {
        KEEP(*(.device_header))
    }
    .text : {
        KEEP(*(.text.entry))
        *(.text.jump)
        *(.text .text.*)
    }
    /*
     * VBAR requires 2 KiB alignment (low 11 bits reserved).  Keep the vector
     * table/handler in a dedicated output section so its alignment does not
     * pad the entry point at offset 0xc8.
     */
    .vectors : ALIGN(2048) {
        KEEP(*(.vectors))
    }
    .rodata : {
        *(.rodata .rodata.*)
    }
    .data : {
        *(.data .data.*)
    }
    .bss (NOLOAD) : {
        __bss_start = .;
        *(.bss .bss.*)
        *(COMMON)
        . = ALIGN(8);
        __bss_end = .;
    }
    .stack (NOLOAD) : {
        . = ALIGN(16);
        __device_stack_bottom = .;
        /* 32 KiB structural stack (device state + staging locals; no recursion). */
        . += 0x8000;
        __device_stack_top = .;
    }
    __image_span_end = .;
    /DISCARD/ : {
        *(.comment)
        *(.note .note.*)
        *(.eh_frame .eh_frame_hdr)
    }
}
