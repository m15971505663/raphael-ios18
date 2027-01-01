/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable SM8150/raphael UFS + HFS+ root orchestration (T-M1-25 read-only +
 * T-M2-05 read-write write/flush/durability).
 *
 * Same orchestration logic shared by the XNU glue and host tests: map UFS
 * windows through injected ops, enable the pinned DT UFS clocks, initialize
 * the portable UFS core with the UFSHCI/QMP PHY backend and bind the HFS+
 * root mount callback to XNU's VFS mount binding. The read-only mount path is
 * unchanged; the read-write mount path additionally unlocks the explicit root
 * whitelist write/flush callbacks and rolls the lock back on any failure.
 */
#ifndef RAPHAEL_SM8150_UFS_ROOT_H
#define RAPHAEL_SM8150_UFS_ROOT_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

struct sm8150_ufs_root_ops {
    void *ctx;
    int (*map_mmio)(void *ctx, uint64_t phys_addr, uint64_t size,
                    volatile uint32_t **out);
    int (*delay_us)(void *ctx, uint32_t microseconds);
    int (*reset_core)(void *ctx, bool assert_reset);
    int (*dma_alloc)(void *ctx, size_t size, void **va, uint64_t *pa);
    void (*dma_free)(void *ctx, void *va, size_t size);
    int (*dma_flush)(void *ctx, uint64_t pa, size_t size);
    int (*dma_invalidate)(void *ctx, uint64_t pa, size_t size);
    int (*ctrl_read)(void *ctx, uint32_t offset, uint32_t *value);
    int (*ctrl_write)(void *ctx, uint32_t offset, uint32_t value);
    int (*phy_read)(void *ctx, uint32_t offset, uint32_t *value);
    int (*phy_write)(void *ctx, uint32_t offset, uint32_t value);
    int (*mount_hfs_root)(void *ctx, uint64_t lba_start, uint64_t lba_end,
                          uint32_t sector_size, int read_only);
};

/*
 * Run the single read-only root mount path. Returns 0 on success; status
 * codes are stable for the XNU glue/panic report:
 *   1 map window failure, 2 clock preparation failure, 3 portable
 *   controller/UFSHCI/QMP init failure, 4 HFS+ root mount failure.
 * A repeated call after success returns 0 without remapping.
 */
int sm8150_ufs_root_mount(const struct sm8150_ufs_root_ops *ops);

/*
 * Read-write root mount (T-M2-05): same sequence as the read-only mount,
 * then sm8150_ufs_unlock_root_writes() (only woken for the board whitelist)
 * and sm8150_ufs_mount_root_read_write() (mount callback read_only=0). Any
 * failure rolls the write lock and initialized state back; status codes match
 * sm8150_ufs_root_mount() (1 map/ops, 2 clocks, 3 init/unlock, 4 mount).
 * A repeated call after success returns 0 without remapping.
 */
int sm8150_ufs_root_mount_read_write(const struct sm8150_ufs_root_ops *ops);

/*
 * Read byte_count bytes at partition-relative byte_offset from the mounted
 * userdata root (sector-cache sliced reads). Returns 0 on success
 * or a nonzero sm8150_ufs_status / negative-style status error.
 */
int sm8150_ufs_root_read_bytes(uint64_t byte_offset, void *buffer,
                               uint32_t byte_count);

/*
 * Write byte_count bytes at partition-relative byte_offset to the read-write
 * root. Offsets/counts must be 512-byte aligned (DEV_BSIZE) and in range;
 * partial 4096-byte device sectors use read-modify-write through the sector
 * cache, and every rejected request leaves caller data and the backend
 * untouched. Fails with WRITE_PROTECTED on a read-only mount, UNALIGNED for
 * misaligned ranges, OUT_OF_RANGE for NULL/zero/overflow/bounds, and
 * propagates sm8150_ufs_write_partition() status (e.g. TRANSPORT) without
 * retry. The sector cache is invalidated on any write failure.
 */
int sm8150_ufs_root_write_bytes(uint64_t byte_offset, const void *buffer,
                                uint32_t byte_count);

/*
 * Durability flush for the read-write root: propagates sm8150_ufs_flush()
 * (ERR_FLUSH on backend failure, WRITE_PROTECTED on read-only mount,
 * NOT_INITIALIZED before mount) without retry.
 */
int sm8150_ufs_root_flush(void);

/*
 * Reset the portable root orchestration state and write lock (host tests use
 * this to exercise independent mount modes/failure rollback; production boots
 * once through sm8150_ufs_root_mount_read_write()).
 */
void sm8150_ufs_root_deinit(void);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_SM8150_UFS_ROOT_H */
