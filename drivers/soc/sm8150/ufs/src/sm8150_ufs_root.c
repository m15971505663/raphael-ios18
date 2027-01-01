/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable SM8150/raphael UFS + HFS+ root orchestration
 * (T-M1-25 read-only mount + T-M2-05 read-write mount/write/flush).
 *
 * Owns the single mount sequence and byte adapter over the portable UFS core;
 * all MMIO/DMA/XNU VFS details are injected via struct sm8150_ufs_root_ops.
 * The read-only mount path is unchanged from T-M1-25. The read-write path
 * explicitly unlocks only the whitelisted root write/flush callbacks and
 * rolls back on every failure (fail closed).
 */
#include "sm8150_ufs_root.h"

#include "sm8150_clock_rpmh.h"
#include "sm8150_ufs.h"
#include "sm8150_ufs_backend.h"

struct sm8150_ufs_root_state {
    struct sm8150_ufs_root_ops ops;
    struct sm8150_ufs_backend_state backend;
    struct sm8150_ufs_backend_hw hw;
    uint8_t initialized;
    uint8_t mounted;
    uint8_t cache_valid;
    uint8_t write_mode;
    uint8_t sector_cache[SM8150_UFS_SECTOR_SIZE] __attribute__((aligned(64)));
    uint64_t cache_lba;
};

static struct sm8150_ufs_root_state root_state;

static void root_reset_state(void)
{
    sm8150_ufs_deinit();
    sm8150_ufs_backend_deinit(&root_state.backend);
    root_state.initialized = 0u;
    root_state.mounted = 0u;
    root_state.cache_valid = 0u;
    root_state.write_mode = 0u;
    root_state.cache_lba = 0u;
}

void sm8150_ufs_root_deinit(void)
{
    root_reset_state();
}

static int root_map(uint64_t phys, uint64_t size, volatile uint32_t **out)
{
    volatile uint32_t *mapped = NULL;

    if (root_state.ops.map_mmio(root_state.ops.ctx, phys, size, &mapped) !=
            0 ||
        mapped == NULL) {
        return 1;
    }
    *out = mapped;
    return 0;
}

static int root_controller_init(
    void *ctx, const struct sm8150_ufs_controller_config *config)
{
    (void)ctx;
    if (config == NULL) {
        return 1;
    }
    if (sm8150_ufs_backend_init(&root_state.backend, &root_state.hw) !=
        SM8150_UFS_BACKEND_OK) {
        return 1;
    }
    if (root_state.write_mode != 0u &&
        sm8150_ufs_backend_set_writable(&root_state.backend, true) !=
            SM8150_UFS_BACKEND_OK) {
        sm8150_ufs_backend_deinit(&root_state.backend);
        return 1;
    }
    return 0;
}

static int root_read_sectors(void *ctx, uint64_t lba, uint32_t sector_count,
                             void *buffer, size_t buffer_size)
{
    (void)ctx;
    return sm8150_ufs_backend_read_sectors(&root_state.backend, lba,
                                           sector_count, buffer,
                                           buffer_size) ==
                   SM8150_UFS_BACKEND_OK
               ? 0
               : 1;
}

static int root_write_sectors(void *ctx, uint64_t lba, uint32_t sector_count,
                              const void *buffer, size_t buffer_size)
{
    (void)ctx;
    return sm8150_ufs_backend_write_sectors(&root_state.backend, lba,
                                            sector_count, buffer,
                                            buffer_size) ==
                   SM8150_UFS_BACKEND_OK
               ? 0
               : 1;
}

static int root_flush_device(void *ctx)
{
    (void)ctx;
    return sm8150_ufs_backend_flush(&root_state.backend) ==
                   SM8150_UFS_BACKEND_OK
               ? 0
               : 1;
}

static int root_mount_hfsplus_root(
    void *ctx, const struct sm8150_ufs_root_mount *mount)
{
    const struct sm8150_ufs_geometry *geometry = sm8150_ufs_board_geometry();
    int expect_read_only = root_state.write_mode == 0u ? 1 : 0;

    (void)ctx;
    if (mount == NULL || geometry == NULL ||
        (mount->read_only ? 1 : 0) != expect_read_only ||
        mount->partition_name == NULL || mount->fs_type == NULL ||
        mount->fs_type[0] != 'h' || mount->fs_type[1] != 'f' ||
        mount->fs_type[2] != 's' || mount->fs_type[3] != 'p' ||
        mount->fs_type[4] != 'l' || mount->fs_type[5] != 'u' ||
        mount->fs_type[6] != 's' || mount->fs_type[7] != '\0' ||
        mount->lba_start != geometry->root_lba_start ||
        mount->lba_end != geometry->root_lba_end ||
        mount->sector_size != geometry->sector_size) {
        return 1;
    }
    return root_state.ops.mount_hfs_root(
               root_state.ops.ctx, mount->lba_start, mount->lba_end,
               mount->sector_size, expect_read_only) == 0
               ? 0
               : 1;
}

static int root_mount_internal(const struct sm8150_ufs_root_ops *ops,
                               bool read_write)
{
    struct sm8150_ufs_backend backend;
    volatile uint32_t *controller = NULL;
    volatile uint32_t *phy = NULL;
    volatile uint32_t *gcc = NULL;
    enum sm8150_ufs_status status;

    if (root_state.mounted != 0u) {
        return root_state.write_mode == (read_write ? 1u : 0u) ? 0 : 1;
    }
    root_reset_state();
    if (ops == NULL || ops->map_mmio == NULL || ops->delay_us == NULL ||
        ops->reset_core == NULL || ops->dma_alloc == NULL ||
        ops->dma_free == NULL ||
        ops->dma_flush == NULL || ops->dma_invalidate == NULL ||
        ops->ctrl_read == NULL || ops->ctrl_write == NULL ||
        ops->phy_read == NULL || ops->phy_write == NULL ||
        ops->mount_hfs_root == NULL) {
        return 1;
    }
    root_state.ops = *ops;
    if (root_map(SM8150_UFS_CONTROLLER_BASE, SM8150_UFS_CONTROLLER_SIZE,
                 &controller) != 0 ||
        root_map(SM8150_UFS_PHY_BASE, SM8150_UFS_PHY_SIZE, &phy) != 0 ||
        root_map(SM8150_CLOCK_GCC_BASE, SM8150_CLOCK_GCC_SIZE, &gcc) != 0) {
        return 1;
    }
    (void)controller;
    (void)phy;
    (void)gcc;

    if (sm8150_ufs_prepare_clocks() != SM8150_UFS_OK) {
        return 2;
    }
    root_state.hw.ctx = ops->ctx;
    root_state.hw.controller_size = SM8150_UFS_CONTROLLER_SIZE;
    root_state.hw.phy_size = SM8150_UFS_PHY_SIZE;
    root_state.hw.delay_us = ops->delay_us;
    root_state.hw.reset_core = ops->reset_core;
    root_state.hw.power_on = NULL;
    root_state.hw.dma_alloc = ops->dma_alloc;
    root_state.hw.dma_free = ops->dma_free;
    root_state.hw.dma_flush = ops->dma_flush;
    root_state.hw.dma_invalidate = ops->dma_invalidate;
    root_state.hw.ctrl_read = ops->ctrl_read;
    root_state.hw.ctrl_write = ops->ctrl_write;
    root_state.hw.phy_read = ops->phy_read;
    root_state.hw.phy_write = ops->phy_write;

    backend.ctx = NULL;
    backend.controller_init = root_controller_init;
    backend.read_sectors = root_read_sectors;
    backend.write_sectors = root_write_sectors;
    backend.flush = root_flush_device;
    backend.mount_hfsplus_root = root_mount_hfsplus_root;
    root_state.write_mode = read_write ? 1u : 0u;
    status = sm8150_ufs_init(&backend);
    if (status != SM8150_UFS_OK) {
        root_reset_state();
        return 3;
    }
    if (read_write) {
        status = sm8150_ufs_unlock_root_writes();
        if (status != SM8150_UFS_OK) {
            root_reset_state();
            return 3;
        }
    }
    status = read_write ? sm8150_ufs_mount_root_read_write()
                        : sm8150_ufs_mount_root_read_only();
    if (status != SM8150_UFS_OK) {
        root_reset_state();
        return 4;
    }
    root_state.initialized = 1u;
    root_state.mounted = 1u;
    return 0;
}

int sm8150_ufs_root_mount(const struct sm8150_ufs_root_ops *ops)
{
    return root_mount_internal(ops, false);
}

int sm8150_ufs_root_mount_read_write(const struct sm8150_ufs_root_ops *ops)
{
    return root_mount_internal(ops, true);
}

int sm8150_ufs_root_read_bytes(uint64_t byte_offset, void *buffer,
                               uint32_t byte_count)
{
    const struct sm8150_ufs_geometry *geometry = sm8150_ufs_board_geometry();
    uint8_t *out = (uint8_t *)buffer;
    uint32_t done = 0u;

    if (root_state.initialized == 0u || geometry == NULL) {
        return (int)SM8150_UFS_ERR_NOT_INITIALIZED;
    }
    if (byte_count == 0u || buffer == NULL ||
        byte_offset > geometry->root_size_bytes ||
        (uint64_t)byte_count > geometry->root_size_bytes - byte_offset) {
        return (int)SM8150_UFS_ERR_OUT_OF_RANGE;
    }
    while (done < byte_count) {
        uint64_t pos = byte_offset + done;
        uint64_t sector = pos / SM8150_UFS_SECTOR_SIZE;
        uint32_t skip = (uint32_t)(pos % SM8150_UFS_SECTOR_SIZE);
        uint32_t chunk = SM8150_UFS_SECTOR_SIZE - skip;
        uint64_t absolute_lba = geometry->root_lba_start + sector;
        enum sm8150_ufs_status status;

        if (chunk > byte_count - done) {
            chunk = byte_count - done;
        }
        if (root_state.cache_valid == 0u ||
            root_state.cache_lba != absolute_lba) {
            status = sm8150_ufs_read_root_sectors(
                absolute_lba, 1u, root_state.sector_cache,
                sizeof(root_state.sector_cache));
            if (status != SM8150_UFS_OK) {
                return (int)status;
            }
            root_state.cache_lba = absolute_lba;
            root_state.cache_valid = 1u;
        }
        for (uint32_t index = 0u; index < chunk; index++) {
            out[done + index] = root_state.sector_cache[skip + index];
        }
        done += chunk;
    }
    return 0;
}

int sm8150_ufs_root_write_bytes(uint64_t byte_offset, const void *buffer,
                                uint32_t byte_count)
{
    const struct sm8150_ufs_geometry *geometry = sm8150_ufs_board_geometry();
    const uint8_t *in = (const uint8_t *)buffer;
    uint32_t done = 0u;

    if (root_state.initialized == 0u || geometry == NULL) {
        return (int)SM8150_UFS_ERR_NOT_INITIALIZED;
    }
    if (root_state.write_mode == 0u) {
        return (int)SM8150_UFS_ERR_WRITE_PROTECTED;
    }
    if (byte_count == 0u || buffer == NULL ||
        byte_offset > geometry->root_size_bytes ||
        (uint64_t)byte_count > geometry->root_size_bytes - byte_offset) {
        return (int)SM8150_UFS_ERR_OUT_OF_RANGE;
    }
    if ((byte_offset % SM8150_UFS_LOGICAL_BLOCK_SIZE) != 0u ||
        (byte_count % SM8150_UFS_LOGICAL_BLOCK_SIZE) != 0u) {
        return (int)SM8150_UFS_ERR_UNALIGNED;
    }
    while (done < byte_count) {
        uint64_t pos = byte_offset + done;
        uint64_t sector = pos / SM8150_UFS_SECTOR_SIZE;
        uint32_t skip = (uint32_t)(pos % SM8150_UFS_SECTOR_SIZE);
        uint32_t chunk = SM8150_UFS_SECTOR_SIZE - skip;
        uint64_t absolute_lba = geometry->root_lba_start + sector;
        enum sm8150_ufs_status status;
        uint32_t index;

        if (chunk > byte_count - done) {
            chunk = byte_count - done;
        }
        if (skip != 0u || chunk != SM8150_UFS_SECTOR_SIZE) {
            if (root_state.cache_valid == 0u ||
                root_state.cache_lba != absolute_lba) {
                status = sm8150_ufs_read_root_sectors(
                    absolute_lba, 1u, root_state.sector_cache,
                    sizeof(root_state.sector_cache));
                if (status != SM8150_UFS_OK) {
                    root_state.cache_valid = 0u;
                    return (int)status;
                }
                root_state.cache_lba = absolute_lba;
                root_state.cache_valid = 1u;
            }
        } else {
            root_state.cache_valid = 0u;
        }
        for (index = 0u; index < chunk; index++) {
            root_state.sector_cache[skip + index] = in[done + index];
        }
        status = sm8150_ufs_write_root_sectors(
            absolute_lba, 1u, root_state.sector_cache,
            sizeof(root_state.sector_cache));
        if (status != SM8150_UFS_OK) {
            root_state.cache_valid = 0u;
            return (int)status;
        }
        root_state.cache_lba = absolute_lba;
        root_state.cache_valid = 1u;
        done += chunk;
    }
    return 0;
}

int sm8150_ufs_root_flush(void)
{
    if (root_state.initialized == 0u) {
        return (int)SM8150_UFS_ERR_NOT_INITIALIZED;
    }
    if (root_state.write_mode == 0u) {
        return (int)SM8150_UFS_ERR_WRITE_PROTECTED;
    }
    return (int)sm8150_ufs_flush();
}
