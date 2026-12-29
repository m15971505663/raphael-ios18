/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable SM8150/raphael UFS + HFS+ read-only root orchestration (T-M1-25).
 *
 * Same-orchestration logic shared by the XNU glue and host tests: map UFS
 * windows through injected ops, enable the pinned DT UFS clocks, initialize
 * the portable UFS core with the UFSHCI/QMP PHY read backend and bind the
 * read-only HFS+ root mount callback to XNU's VFS mount binding.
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
 * Read byte_count bytes at partition-relative byte_offset from the mounted
 * read-only userdata root (sector-cache sliced reads). Returns 0 on success
 * or a nonzero sm8150_ufs_status / negative-style status error.
 */
int sm8150_ufs_root_read_bytes(uint64_t byte_offset, void *buffer,
                               uint32_t byte_count);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_SM8150_UFS_ROOT_H */
