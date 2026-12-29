/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * XNU storage glue entry points for the SM8150/raphael UFS module
 * (T-M1-25).
 *
 * raphael_kernel_mount_root() is called by the minimal bsd_init binding
 * patch before root mount and owns the single read-only root path:
 *   map UFSHCI/PHY/GCC windows -> enable DT clocks (soc/sm8150/clock-rpmh)
 *   -> sm8150_ufs_init (UFSHCI + QMP PHY + DMA read backend + XNU HFS+
 *      mount callback) -> sm8150_ufs_mount_root_read_only().
 * On success the XNU binding has mounted the userdata HFS+ root read-only.
 *
 * raphael_ufs_kernel_read_bytes() is called by the XNU block-device binding
 * for HFS+ sector reads; it uses the portable read-only root sector path
 * (no custom filesystem parser, no write path).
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

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_SM8150_UFS_XNU_H */
