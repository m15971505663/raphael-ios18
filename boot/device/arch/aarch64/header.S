/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Placeholder for the 136-byte raphael_device_image_header_t (version 2,
 * T-M1-27) at image offset 0x40.  boot/integrate.py patches the final layout
 * fields into this fixed slot; the linker places .device_header first after
 * the 64-byte arm64 Image header.
 */
    .section .device_header, "a", %progbits
    .balign 8
    .globl raphael_device_image_header_blob
    .type raphael_device_image_header_blob, %object
raphael_device_image_header_blob:
    .space 136, 0
    .size raphael_device_image_header_blob, . - raphael_device_image_header_blob
