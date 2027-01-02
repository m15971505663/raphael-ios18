/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * XNU arm64 boot_args ABI layout and DarwinLoader mapping contract (T-M1-18).
 *
 * Source verification against pinned XNU xnu-11215.81.4 commit
 * d4514f0bc1d3f944c22d92e68b646ac3fb40d452 (pins/xnu.toml [xnu].commit):
 *
 *   Arm64 kernel entry register convention (config_pmap_ppl path used by the
 *   arm64 target configurations in config/MASTER.arm64):
 *     - osfmk/arm64/start.s:229-232: _start is a branch trampoline to
 *       start_first_cpu; no argument register is consumed before it.
 *     - osfmk/arm64/start.s:460-472: start_first_cpu comment "x0 - Boot args"
 *       and "mov x20, x0" (boot_args pointer arrives in x0).
 *     - osfmk/arm64/start.s:481-486: pre-MMU loads of virtBase/physBase/
 *       memSize/bootFlags from [x20, BA_*], so x0 is the physical address of
 *       the boot_args structure at entry.
 *     - osfmk/arm64/start.s:795-797: x0 is converted to the KVA of boot_args
 *       before returning to arm_init (osfmk/arm/arm_init.c:353-357,368-369).
 *     - osfmk/arm64/genassym.c:349-353: BA_VIRT_BASE/BA_PHYS_BASE/
 *       BA_MEM_SIZE/BA_TOP_OF_KERNEL_DATA/BA_BOOT_FLAGS are offsetof() of
 *       struct boot_args fields.
 *     - osfmk/conf/files.arm64:51,63 and pexpert/conf/files.arm64:1,5:
 *       arm_init.c/start.s/pe_init.c/pe_bootargs.c are the compiled arm64
 *       implementation for config_pmap_ppl. (CONFIG_SPTM uses
 *       osfmk/arm64/sptm/start_sptm.s:54-90 with an x0 sentinel and x1 boot
 *       args; that configuration is not the mapped target here.)
 *
 *   Arm64 boot_args structure layout:
 *     - pexpert/pexpert/arm64/boot.h:25: BOOT_LINE_LENGTH = 1024.
 *     - pexpert/pexpert/arm64/boot.h:31-38: struct Boot_Video (six
 *       unsigned long fields = 48 bytes on arm64).
 *     - pexpert/pexpert/arm64/boot.h:46: kBootFlagsDarkBoot = 1ULL << 0.
 *     - pexpert/pexpert/arm64/boot.h:52-55: kBootArgsRevision=1,
 *       kBootArgsRevision2=2 (adds bootFlags), kBootArgsVersion1=1,
 *       kBootArgsVersion2=2.
 *     - pexpert/pexpert/arm64/boot.h:57-71: struct boot_args fields/types.
 *     - osfmk/arm64/genassym.c:349-353 confirms the generated assembly
 *       offsets for virtBase/physBase/memSize/topOfKernelData/bootFlags.
 *
 *   Mapped field semantics:
 *     - osfmk/arm64/arm_vm_init.c:1863-1864: gVirtBase = args->virtBase and
 *       gPhysBase = args->physBase.
 *     - osfmk/arm64/arm_vm_init.c:1879: physical extent is
 *       gPhysBase + args->memSize (rounded to PAGE_SIZE).
 *     - osfmk/arm64/arm_vm_init.c:1881: mem_actual uses args->memSizeActual
 *       when non-zero, otherwise mem_size (memSize fallback).
 *     - osfmk/arm64/arm_vm_init.c:1899,1976: args->topOfKernelData is a
 *       physical address used with phystokv() and as the first free
 *       physical address.
 *     - osfmk/arm64/arm_vm_init.c:1513-1538,1599-1601:
 *       arm_vm_physmap_slide() treats orig_va as a KVA (pa = orig_va -
 *       gVirtBase + gPhysBase), maps [end_kern, topOfKernelData KVA) as
 *       boot/device-tree data, and slides PE_state.deviceTreeHead by
 *       (new_va - end_kern) when the DT is not locked down.
 *     - pexpert/arm/pe_init.c:412-424: PE_state.deviceTreeHead =
 *       boot_args->deviceTreeP and PE_state.deviceTreeSize =
 *       boot_args->deviceTreeLength; pexpert/arm/pe_bootargs.c:7-12 returns
 *       boot_args->CommandLine for PE_parse_boot_argn().
 *     - bsd/kern/bsd_init.c:1222-1226: bootFlags is consulted only when
 *       Revision >= kBootArgsRevision2.
 *
 * Inputs to the mapping:
 *   - raphael_darwin_request_t (shared handoff/config/ADT/memory map/entry)
 *     with boot/menu selection for host/E2E, or
 *     raphael_darwin_fixed_request_t with the embedded one-shot PROFILE
 *     request for the M1 direct boot/device -> XNU chain;
 *     raphael_darwin_prepare()/raphael_darwin_prepare_fixed() validate the
 *     shared contract and emit the canonical NUL-terminated bootargs string.
 *   - raphael_xnu_boot_params_t supplies the XNU kernel-managed physical and
 *     virtual windows plus bootFlags. These are not derivable from the
 *     current shared boot contract / board.toml (xnu_owned_size is a
 *     provisional baseline and no boot-args window facts are sourced yet);
 *     the platform/bootloader provider commits them once device memory map
 *     evidence lands in T-M1-16. The mapping validates them against the
 *     handoff ADT/kernel entry and never invents values.
 *   - Fields that cannot be derived from the current shared contract are
 *     deterministically zeroed and tracked as pending evidence in
 *     boot/darwin/README.md: machineType (Video is populated from the
 *     sourced display facts below).
 *
 * Error semantics (all failures leave *out_prepared, *prepared_storage and
 * the caller bootargs buffer untouched; jump is never invoked on failure):
 *   RAPHAEL_BOOT_ERR_INVALID_ARGUMENT: NULL request/params/output/jump or
 *     NULL required request pointer/ADT base.
 *   RAPHAEL_BOOT_ERR_BAD_ALIGNMENT: out_prepared/prepared_storage not 8-byte
 *     aligned (or shared prepare alignment errors).
 *   RAPHAEL_BOOT_ERR_BAD_VERSION/EMPTY_CONFIG/DUPLICATE_ENTRY/
 *     UNKNOWN_PROFILE/OVERLAP: propagated unchanged from the shared
 *     raphael_darwin_prepare() contract.
 *   RAPHAEL_BOOT_ERR_INVALID_CONFIG: zero virtBase/physBase/memSize, extent
 *     overflow (physBase+memSize or virtBase+memSize), topOfKernelData
 *     outside [physBase, physBase+memSize], non-zero memSizeActual smaller
 *     than memSize, kernel_entry outside [physBase, topOfKernelData), ADT
 *     range outside [physBase, topOfKernelData] or ADT size > UINT32_MAX,
 *     deviceTreeP KVA overflow, canonical bootargs exceeding
 *     RAPHAEL_XNU_BOOT_ARGS_MAX_COMMAND_LINE (1023 characters) or caller
 *     bootargs capacity (including trailing NUL), plus shared prepare
 *     INVALID_CONFIG failures.
 *
 * This header mirrors only the ABI layout and field semantics of pinned XNU;
 * no XNU source file is copied into the repository.
 */
#ifndef RAPHAEL_XNU_BOOT_ARGS_H
#define RAPHAEL_XNU_BOOT_ARGS_H

#include <stdint.h>

#include "darwin.h"
#include "raphael_boot_contract.h"

#ifdef __cplusplus
extern "C" {
#endif

/* pexpert/pexpert/arm64/boot.h:25,52-55. */
#define RAPHAEL_XNU_BOOT_LINE_LENGTH 1024u
#define RAPHAEL_XNU_BOOT_ARGS_REVISION 1u
#define RAPHAEL_XNU_BOOT_ARGS_REVISION2 2u
#define RAPHAEL_XNU_BOOT_ARGS_VERSION1 1u
#define RAPHAEL_XNU_BOOT_ARGS_VERSION2 2u
/* Bootflags are honored from revision 2 onward (bsd_init.c:1222-1226). */
#define RAPHAEL_XNU_BOOT_ARGS_USE_REVISION RAPHAEL_XNU_BOOT_ARGS_REVISION2
#define RAPHAEL_XNU_BOOT_ARGS_USE_VERSION RAPHAEL_XNU_BOOT_ARGS_VERSION2
/* pexpert/pexpert/arm64/boot.h:46. */
#define RAPHAEL_XNU_BOOT_FLAG_DARK_BOOT (1ULL << 0)
#define RAPHAEL_XNU_BOOT_ARGS_MAX_COMMAND_LINE \
    (RAPHAEL_XNU_BOOT_LINE_LENGTH - 1u)

/* Arm64 ABI layout facts from pexpert/pexpert/arm64/boot.h:31-38,57-71. */
#define RAPHAEL_XNU_BOOT_ARGS_ALIGN 8u
#define RAPHAEL_XNU_BOOT_VIDEO_SIZE 48u
#define RAPHAEL_XNU_BOOT_ARGS_SIZE 1152u

/*
 * Sourced framebuffer facts from boards/raphael/board.toml [display]
 * (early_fb_*) consistent with drivers/common/early-stage/include/
 * raphael_early_stage_facts.h RAPHAEL_EARLY_FB_*.
 *   - v_baseAddr: 0x9C000000 physical framebuffer base | bit0=1, the XNU
 *     video_console.c physical-address flag convention (initialize_screen
 *     maps it with ml_io_map_unmappable pre- and post-KMEM).
 *   - v_depth = 32: low 8 bits carry depth=32 while scale bits 16..23 are 0
 *     (v_scale = 1) and rotate is 0; v_display = 1.
 */
#define RAPHAEL_XNU_VIDEO_BASE_ADDR 0x9C000001UL
#define RAPHAEL_XNU_VIDEO_DISPLAY 1UL
#define RAPHAEL_XNU_VIDEO_ROW_BYTES 4320UL
#define RAPHAEL_XNU_VIDEO_WIDTH 1080UL
#define RAPHAEL_XNU_VIDEO_HEIGHT 2340UL
#define RAPHAEL_XNU_VIDEO_DEPTH 32UL

/*
 * XNU arm64 kernel page size: osfmk/arm64/proc_reg.h:1242 ARM_PGSHIFT = 14,
 * :1246-1247 ARM_PGBYTES = 1 << 14 = 0x4000.  topOfKernelData is
 * avail_start for arm_vm_init.c:1984 early page-table allocation, so it
 * must be a 16 KiB kernel page multiple (distinct from the 4 KiB Android
 * bootimg page size).
 */
#define RAPHAEL_XNU_PAGE_SIZE 0x4000UL

typedef struct raphael_xnu_boot_video {
    uint64_t v_baseAddr;
    uint64_t v_display;
    uint64_t v_rowBytes;
    uint64_t v_width;
    uint64_t v_height;
    uint64_t v_depth;
} raphael_xnu_boot_video_t;

/*
 * Freestanding ABI mirror of arm64 struct boot_args. XNU declares
 * deviceTreeP as void *; arm64 pointers are 64-bit little-endian, so the
 * field is carried as uint64_t here without changing size or alignment.
 */
typedef struct raphael_xnu_boot_args {
    uint16_t Revision;
    uint16_t Version;
    uint64_t virtBase;
    uint64_t physBase;
    uint64_t memSize;
    uint64_t topOfKernelData;
    raphael_xnu_boot_video_t Video;
    uint32_t machineType;
    uint64_t deviceTreeP;
    uint32_t deviceTreeLength;
    char CommandLine[RAPHAEL_XNU_BOOT_LINE_LENGTH];
    uint64_t bootFlags;
    uint64_t memSizeActual;
} raphael_xnu_boot_args_t;

/*
 * Kernel-managed window and bootFlags supplied by the platform/bootloader
 * provider (device memory facts are pending T-M1-16; host fixtures supply
 * synthetic values). All fields are validated against the handoff request.
 */
typedef struct raphael_xnu_boot_params {
    uint64_t virt_base;
    uint64_t phys_base;
    uint64_t mem_size;
    uint64_t mem_size_actual;
    uint64_t top_of_kernel_data;
    uint64_t boot_flags;
} raphael_xnu_boot_params_t;

/*
 * Prepared XNU entry state. boot_args is at offset 0 so a pointer to this
 * structure has the same numeric address as the boot_args pointer expected
 * in x0 at the XNU arm64 entry (osfmk/arm64/start.s:460-472).
 */
typedef struct raphael_darwin_xnu_prepared {
    raphael_xnu_boot_args_t boot_args;
    uint64_t kernel_entry;
    uint32_t bootargs_length;
    uint32_t reserved;
} raphael_darwin_xnu_prepared_t;

RAPHAEL_BOOT_STATIC_ASSERT(sizeof(raphael_xnu_boot_video_t) ==
                               RAPHAEL_XNU_BOOT_VIDEO_SIZE &&
                               RAPHAEL_BOOT_ALIGNOF(raphael_xnu_boot_video_t) == 8u,
                           "raphael_xnu_boot_video_t ABI layout changed");
RAPHAEL_BOOT_STATIC_ASSERT(sizeof(raphael_xnu_boot_args_t) ==
                               RAPHAEL_XNU_BOOT_ARGS_SIZE &&
                               RAPHAEL_BOOT_ALIGNOF(raphael_xnu_boot_args_t) ==
                                   RAPHAEL_XNU_BOOT_ARGS_ALIGN,
                           "raphael_xnu_boot_args_t ABI layout changed");
RAPHAEL_BOOT_STATIC_ASSERT(
    offsetof(raphael_xnu_boot_args_t, Revision) == 0u &&
        offsetof(raphael_xnu_boot_args_t, Version) == 2u &&
        offsetof(raphael_xnu_boot_args_t, virtBase) == 8u &&
        offsetof(raphael_xnu_boot_args_t, physBase) == 16u &&
        offsetof(raphael_xnu_boot_args_t, memSize) == 24u &&
        offsetof(raphael_xnu_boot_args_t, topOfKernelData) == 32u &&
        offsetof(raphael_xnu_boot_args_t, Video) == 40u &&
        offsetof(raphael_xnu_boot_args_t, machineType) == 88u &&
        offsetof(raphael_xnu_boot_args_t, deviceTreeP) == 96u &&
        offsetof(raphael_xnu_boot_args_t, deviceTreeLength) == 104u &&
        offsetof(raphael_xnu_boot_args_t, CommandLine) == 108u &&
        offsetof(raphael_xnu_boot_args_t, bootFlags) == 1136u &&
        offsetof(raphael_xnu_boot_args_t, memSizeActual) == 1144u,
    "raphael_xnu_boot_args_t field offsets changed");
RAPHAEL_BOOT_STATIC_ASSERT(
    offsetof(raphael_xnu_boot_video_t, v_baseAddr) == 0u &&
        offsetof(raphael_xnu_boot_video_t, v_display) == 8u &&
        offsetof(raphael_xnu_boot_video_t, v_rowBytes) == 16u &&
        offsetof(raphael_xnu_boot_video_t, v_width) == 24u &&
        offsetof(raphael_xnu_boot_video_t, v_height) == 32u &&
        offsetof(raphael_xnu_boot_video_t, v_depth) == 40u,
    "raphael_xnu_boot_video_t field offsets changed");
RAPHAEL_BOOT_STATIC_ASSERT(sizeof(raphael_xnu_boot_params_t) == 48u &&
                               RAPHAEL_BOOT_ALIGNOF(raphael_xnu_boot_params_t) == 8u,
                           "raphael_xnu_boot_params_t ABI layout changed");
RAPHAEL_BOOT_STATIC_ASSERT(
    offsetof(raphael_xnu_boot_params_t, virt_base) == 0u &&
        offsetof(raphael_xnu_boot_params_t, phys_base) == 8u &&
        offsetof(raphael_xnu_boot_params_t, mem_size) == 16u &&
        offsetof(raphael_xnu_boot_params_t, mem_size_actual) == 24u &&
        offsetof(raphael_xnu_boot_params_t, top_of_kernel_data) == 32u &&
        offsetof(raphael_xnu_boot_params_t, boot_flags) == 40u,
    "raphael_xnu_boot_params_t field offsets changed");
RAPHAEL_BOOT_STATIC_ASSERT(sizeof(raphael_darwin_xnu_prepared_t) == 1168u &&
                               RAPHAEL_BOOT_ALIGNOF(raphael_darwin_xnu_prepared_t) ==
                                   RAPHAEL_XNU_BOOT_ARGS_ALIGN,
                           "raphael_darwin_xnu_prepared_t ABI layout changed");
RAPHAEL_BOOT_STATIC_ASSERT(
    offsetof(raphael_darwin_xnu_prepared_t, boot_args) == 0u &&
        offsetof(raphael_darwin_xnu_prepared_t, kernel_entry) == 1152u &&
        offsetof(raphael_darwin_xnu_prepared_t, bootargs_length) == 1160u &&
        offsetof(raphael_darwin_xnu_prepared_t, reserved) == 1164u,
    "raphael_darwin_xnu_prepared_t field offsets changed");

/*
 * Jump callback. On device raphael_darwin_arch_jump_xnu implements the XNU
 * arm64 entry ABI: branch to entry with x0 = boot_args pointer. Host tests
 * record the call. Failure paths never call jump.
 */
typedef void (*raphael_darwin_xnu_jump_fn)(
    uint64_t entry, const raphael_xnu_boot_args_t *boot_args);

/*
 * Validate shared request + XNU boot params, assemble canonical bootargs and
 * populate *out_prepared. Does not jump. On any failure *out_prepared and
 * request->bootargs_buffer are untouched.
 */
raphael_boot_result_t
raphael_darwin_xnu_prepare(const raphael_darwin_request_t *request,
                           const raphael_xnu_boot_params_t *boot_params,
                           raphael_darwin_xnu_prepared_t *out_prepared);

/*
 * Fixed-profile XNU boot_args mapping used by the M1 boot/device -> XNU
 * chain. Same validation/output semantics as raphael_darwin_xnu_prepare(),
 * but resolves the profile directly from request->request without boot/menu.
 */
raphael_boot_result_t
raphael_darwin_xnu_prepare_fixed(
    const raphael_darwin_fixed_request_t *request,
    const raphael_xnu_boot_params_t *boot_params,
    raphael_darwin_xnu_prepared_t *out_prepared);

/*
 * Prepare and invoke jump(entry, &prepared_storage->boot_args) exactly once
 * on success. On any failure jump is not invoked and *prepared_storage and
 * request->bootargs_buffer are untouched.
 */
raphael_boot_result_t
raphael_darwin_xnu_enter(const raphael_darwin_request_t *request,
                         const raphael_xnu_boot_params_t *boot_params,
                         raphael_darwin_xnu_prepared_t *prepared_storage,
                         raphael_darwin_xnu_jump_fn jump);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_XNU_BOOT_ARGS_H */
