/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * XNU storage glue entry points for the SM8150/raphael UFS module
 * (T-M1-25 read-only root + T-M2-05 read-write root/write/flush).
 *
 * raphael_kernel_mount_root() is called by the minimal bsd_init binding
 * patch before root mount and owns the single root path:
 *   map UFSHCI/PHY/GCC windows -> enable DT clocks (soc/sm8150/clock-rpmh)
 *   -> sm8150_ufs_init (UFSHCI + QMP PHY + DMA read/write backend + XNU HFS+
 *      mount callback) -> whitelist-gated root write unlock ->
 *      sm8150_ufs_mount_root_read_write().
 * On success the XNU binding has mounted the userdata HFS+ root read-write;
 * failures roll the write lock back and return nonzero (no fallback loop).
 *
 * raphael_ufs_kernel_read_bytes()/write_bytes()/flush() are called by the
 * XNU block-device binding for HFS+ sector I/O and durability ioctls; they
 * use the portable root path (no custom filesystem parser).
 */
#ifndef RAPHAEL_SM8150_UFS_XNU_H
#define RAPHAEL_SM8150_UFS_XNU_H

#include <stdint.h>
#include <stddef.h>

#ifdef __cplusplus
extern "C" {
#endif

int raphael_kernel_mount_root(void);
int raphael_ufs_kernel_read_bytes(uint64_t byte_offset, void *buffer,
                                  uint32_t byte_count);
int raphael_ufs_kernel_write_bytes(uint64_t byte_offset, const void *buffer,
                                   uint32_t byte_count);
int raphael_ufs_kernel_flush(void);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_SM8150_UFS_XNU_H */
