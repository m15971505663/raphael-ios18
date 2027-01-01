/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * XNU glue for the SM8150/raphael UFS + HFS+ root
 * (T-M1-25 read-only + T-M2-05 read-write/write/flush).
 *
 * XNU symbols used (pinned xnu-11215.81.4 commit d4514f0b):
 *   - ml_io_map(phys, size): osfmk/arm64/machine_routines.c:1788-1794,
 *     osfmk/arm/machine_routines.h:597-606.
 *   - delay(usec): osfmk/kern/clock.c:1632-1636, osfmk/kern/clock.h:337.
 *   - IOMallocContiguous(size, alignment, &phys): iokit/IOKit/IOLib.h:243-252,
 *     iokit/Kernel/IOLib.cpp:851-902 (exported in config/IOKit.exports:46);
 *     IOLibInit() runs before bsd_init. physicalMask when phys != NULL:
 *     iokit/Kernel/IOLib.cpp:873-877.
 *   - IOFreeContiguous(address, size): iokit/IOKit/IOLib.h:254-260,
 *     iokit/Kernel/IOLib.cpp:903-935 (assert(size) at :915; size must match
 *     the IOMallocContiguous allocation size).
 *   - flush_dcache64(addr, len, phys): osfmk/arm/caches_internal.h:43,
 *     osfmk/arm64/caches_asm.s:440-447 (clean+invalidate D-cache to PoC).
 * This file is compiled in macOS kernel CI (-mkernel arm64e); host tests
 * exercise the portable orchestration in src/sm8150_ufs_root.c with mock ops
 * and statically check these bindings.
 */
#include "sm8150_ufs_xnu.h"

#include "sm8150_clock_rpmh.h"
#include "sm8150_ufs.h"
#include "sm8150_ufs_backend.h"
#include "sm8150_ufs_root.h"

extern uint64_t ml_io_map(uint64_t phys_addr, uint64_t size);
extern void delay(int usec);
extern void *IOMallocContiguous(uint64_t size, uint64_t alignment,
                                uint64_t *physical_address);
extern void IOFreeContiguous(void *address, uint64_t size);
extern void flush_dcache64(uint64_t addr, unsigned count, int phys);
extern int raphael_xnu_mount_hfs_root(uint64_t lba_start, uint64_t lba_end,
                                      uint32_t sector_size, int read_only);

struct sm8150_ufs_xnu_state {
    volatile uint32_t *controller;
    volatile uint32_t *phy;
    volatile uint32_t *gcc;
};

static struct sm8150_ufs_xnu_state xnu_state;

static int xnu_map_mmio(void *ctx, uint64_t phys, uint64_t size,
                        volatile uint32_t **out)
{
    uint64_t mapped;
    struct sm8150_ufs_xnu_state *state =
        (struct sm8150_ufs_xnu_state *)ctx;

    if (state == NULL || out == NULL || size == 0u) {
        return 1;
    }
    *out = NULL;
    mapped = ml_io_map(phys, size);
    if (mapped == 0u) {
        return 1;
    }
    *out = (volatile uint32_t *)(uintptr_t)mapped;
    if (phys == SM8150_UFS_CONTROLLER_BASE) {
        state->controller = *out;
    } else if (phys == SM8150_UFS_PHY_BASE) {
        state->phy = *out;
    } else if (phys == SM8150_CLOCK_GCC_BASE) {
        state->gcc = *out;
    }
    return 0;
}

static int xnu_delay_us(void *ctx, uint32_t microseconds)
{
    (void)ctx;
    if (microseconds > 0x7fffffffu) {
        return 1;
    }
    delay((int)microseconds);
    return 0;
}

static int xnu_reset_core(void *ctx, bool assert_reset)
{
    struct sm8150_ufs_xnu_state *state =
        (struct sm8150_ufs_xnu_state *)ctx;
    uint32_t offset = SM8150_UFS_RESET_REGISTER;
    uint32_t value;

    if (state == NULL || state->gcc == NULL || (offset & 3u) != 0u ||
        offset > SM8150_CLOCK_GCC_SIZE ||
        SM8150_CLOCK_GCC_SIZE - offset < 4u) {
        return 1;
    }
    value = state->gcc[offset / 4u];
    if (assert_reset) {
        value |= SM8150_UFS_RESET_MASK;
    } else {
        value &= ~SM8150_UFS_RESET_MASK;
    }
    state->gcc[offset / 4u] = value;
    (void)state->gcc[offset / 4u]; /* readback write completion: reset.c:38-39 */
    return 0;
}

static int xnu_dma_alloc(void *ctx, size_t size, void **va, uint64_t *pa)
{
    uint64_t physical = 0u;
    void *address;
    uint8_t *bytes;
    size_t index;

    (void)ctx;
    if (va == NULL || pa == NULL || size == 0u) {
        return 1;
    }
    *va = NULL;
    *pa = 0u;
    address = IOMallocContiguous((uint64_t)size, SM8150_UFS_UTRL_ALIGN,
                                 &physical);
    if (address == NULL || physical == 0u ||
        ((uintptr_t)address & (SM8150_UFS_UTRL_ALIGN - 1u)) != 0u ||
        (physical & (SM8150_UFS_UTRL_ALIGN - 1u)) != 0u) {
        if (address != NULL) {
            IOFreeContiguous(address, (uint64_t)size);
        }
        return 1;
    }
    /* IOMallocContiguous(&physical) uses physicalMask = 0xFFFFFFFF ^ alignMask
     * (pinned XNU iokit/Kernel/IOLib.cpp:873-877); keep an explicit <4 GiB
     * last-byte bound check so the UFS contract does not silently depend on
     * it. size == 0 was rejected above so size - 1 cannot underflow. */
    if (physical > 0xffffffffu || size == 0u ||
        (uint64_t)size - 1u > 0xffffffffu - physical) {
        IOFreeContiguous(address, (uint64_t)size);
        return 1;
    }
    bytes = (uint8_t *)address;
    for (index = 0u; index < size; index++) {
        bytes[index] = 0u;
    }
    *va = address;
    *pa = physical;
    return 0;
}

static void xnu_dma_free(void *ctx, void *va, size_t size)
{
    (void)ctx;
    if (va == NULL || size == 0u) {
        return;
    }
    IOFreeContiguous(va, (uint64_t)size);
}

static int xnu_dma_sync(void *ctx, uint64_t pa, size_t size)
{
    (void)ctx;
    if (pa == 0u || size == 0u || size > 0xffffffffu) {
        return 1;
    }
    flush_dcache64(pa, (unsigned)size, 1);
    return 0;
}

static int xnu_ctrl_read(void *ctx, uint32_t offset, uint32_t *value)
{
    struct sm8150_ufs_xnu_state *state =
        (struct sm8150_ufs_xnu_state *)ctx;

    if (state == NULL || state->controller == NULL || value == NULL ||
        (offset & 3u) != 0u || offset > SM8150_UFS_CONTROLLER_SIZE ||
        SM8150_UFS_CONTROLLER_SIZE - offset < 4u) {
        return 1;
    }
    *value = state->controller[offset / 4u];
    return 0;
}

static int xnu_ctrl_write(void *ctx, uint32_t offset, uint32_t value)
{
    struct sm8150_ufs_xnu_state *state =
        (struct sm8150_ufs_xnu_state *)ctx;

    if (state == NULL || state->controller == NULL || (offset & 3u) != 0u ||
        offset > SM8150_UFS_CONTROLLER_SIZE ||
        SM8150_UFS_CONTROLLER_SIZE - offset < 4u) {
        return 1;
    }
    state->controller[offset / 4u] = value;
    return 0;
}

static int xnu_phy_read(void *ctx, uint32_t offset, uint32_t *value)
{
    struct sm8150_ufs_xnu_state *state =
        (struct sm8150_ufs_xnu_state *)ctx;

    if (state == NULL || state->phy == NULL || value == NULL ||
        (offset & 3u) != 0u || offset > SM8150_UFS_PHY_SIZE ||
        SM8150_UFS_PHY_SIZE - offset < 4u) {
        return 1;
    }
    *value = state->phy[offset / 4u];
    return 0;
}

static int xnu_phy_write(void *ctx, uint32_t offset, uint32_t value)
{
    struct sm8150_ufs_xnu_state *state =
        (struct sm8150_ufs_xnu_state *)ctx;

    if (state == NULL || state->phy == NULL || (offset & 3u) != 0u ||
        offset > SM8150_UFS_PHY_SIZE ||
        SM8150_UFS_PHY_SIZE - offset < 4u) {
        return 1;
    }
    state->phy[offset / 4u] = value;
    return 0;
}

static int xnu_mount_hfs_root(void *ctx, uint64_t lba_start,
                              uint64_t lba_end, uint32_t sector_size,
                              int read_only)
{
    (void)ctx;
    return raphael_xnu_mount_hfs_root(lba_start, lba_end, sector_size,
                                      read_only);
}

int raphael_kernel_mount_root(void)
{
    struct sm8150_ufs_root_ops ops;

    xnu_state.controller = NULL;
    xnu_state.phy = NULL;
    xnu_state.gcc = NULL;
    ops.ctx = &xnu_state;
    ops.map_mmio = xnu_map_mmio;
    ops.delay_us = xnu_delay_us;
    ops.reset_core = xnu_reset_core;
    ops.dma_alloc = xnu_dma_alloc;
    ops.dma_free = xnu_dma_free;
    ops.dma_flush = xnu_dma_sync;
    ops.dma_invalidate = xnu_dma_sync;
    ops.ctrl_read = xnu_ctrl_read;
    ops.ctrl_write = xnu_ctrl_write;
    ops.phy_read = xnu_phy_read;
    ops.phy_write = xnu_phy_write;
    ops.mount_hfs_root = xnu_mount_hfs_root;
    return sm8150_ufs_root_mount_read_write(&ops);
}

int raphael_ufs_kernel_read_bytes(uint64_t byte_offset, void *buffer,
                                  uint32_t byte_count)
{
    return sm8150_ufs_root_read_bytes(byte_offset, buffer, byte_count);
}

int raphael_ufs_kernel_write_bytes(uint64_t byte_offset, const void *buffer,
                                   uint32_t byte_count)
{
    return sm8150_ufs_root_write_bytes(byte_offset, buffer, byte_count);
}

int raphael_ufs_kernel_flush(void)
{
    return sm8150_ufs_root_flush();
}
