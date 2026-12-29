/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal SM8150/raphael UFS block-device and read-only HFS+ root contract
 * (T-M1-13).
 *
 * Scope: partition/LBA geometry validation from boards/raphael/board.toml
 * [storage], block reads bounded to the userdata root partition, an explicit
 * whitelist-gated root write path (locked by default), flush propagation and
 * root-mount contracts that reuse XNU's existing HFS+ implementation through
 * kernel glue. This module contains no filesystem parser, no MMIO, no
 * allocation, no locking and no retry/delay loop; portable C11 only.
 *
 * Hardware facts are mirrored from boards/raphael/board.toml [storage] and
 * transcribed from the pinned mainline Linux commit
 * adc218676eef25575469234709c2d87185ca223a (pins/linux-reference.toml):
 *   - UFS host controller compatible: sm8150.dtsi:2066-2068
 *     ("qcom,sm8150-ufshc", "qcom,ufshc", "jedec,ufs-2.0").
 *   - Standard controller register window: sm8150.dtsi:2069-2071
 *     (reg std = 0x01d84000 + 0x2500, ice = 0x01d90000 + 0x8000; the ICE
 *     window is not used by the read-only path).
 *   - Two lanes per direction: sm8150.dtsi:2075.
 *   - GCC UFS PHY reset: sm8150.dtsi:2077-2078 (GCC_UFS_PHY_BCR).
 *   - Clock bindings enabled in DT order by sm8150_ufs_prepare_clocks():
 *     sm8150.dtsi:2082-2101 (core_clk, bus_aggr_clk, iface_clk,
 *     core_clk_unipro, ref_clk, tx_lane0_sync_clk, rx_lane0_sync_clk,
 *     rx_lane1_sync_clk, ice_core_clk). Their GCC branch register facts live
 *     in boards/raphael/board.toml [clock] / soc/sm8150/clock-rpmh.
 *   - QMP UFS PHY window: sm8150.dtsi:2116-2118 (0x01d87000 + 0x1000).
 *   - The pinned raphael DTS enables the controller and lists its supplies at
 *     xiaomi-sm8150-common.dtsi:440-453; supply/reset sequencing is kernel glue
 *     work and is not encoded here.
 *
 * Design boundaries:
 *   - The portable core starts write-locked (SM8150_UFS_READ_ONLY = 1). Only
 *     an explicit sm8150_ufs_unlock_root_writes() call opens writes, and only
 *     for the ROOT partition whose name matches the board.toml
 *     [storage].write_whitelist entry ("userdata") and root_fs == "hfsplus".
 *     Boot, unknown, non-addressable or non-whitelisted partitions always
 *     return SM8150_UFS_ERR_WRITE_PROTECTED and never reach a backend.
 *   - T-M2-05 adds WRITE(10) and SYNCHRONIZE CACHE(10) / durability flush
 *     through explicit backend callbacks; writes/flush still validate bounds,
 *     buffer capacity and alignment before touching the backend. Trim/UNMAP is
 *     never exposed or issued.
 *   - Logical byte I/O alignment is 512 bytes (XNU DEV_BSIZE, pinned
 *     bsd/arm/param.h:67-68); the device sector remains 4096 bytes.
 *   - The boot partition has only its board.toml size constraint
 *     (boot_size_bytes); its LBA range is not present in board.toml and is
 *     therefore not addressable here (read/write return NOT_SUPPORTED or
 *     WRITE_PROTECTED as specified below).
 *   - Actual controller/PHY/clock-reset MMIO programming is supplied by
 *     kernel glue through controller_init(); the portable core validates the
 *     board controller configuration and propagates failures without retries.
 *   - root_fs must be "hfsplus"; the kernel glue callback mount_hfsplus_root()
 *     binds the read-only mount spec to XNU's existing HFS+ VFS mount. This
 *     task does not modify XNU configuration or patches; the final XNU glue
 *     hook is pending integration. No custom filesystem parser is implemented.
 *   - No journal creation/replay, no filesystem repair, no external GPT
 *     partition writes, no rootfs image build and no on-device validation
 *     (T-M2-16) are in scope.
 */
#ifndef RAPHAEL_SM8150_UFS_H
#define RAPHAEL_SM8150_UFS_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Board facts mirrored from boards/raphael/board.toml [storage] (test-synced). */
#define SM8150_UFS_CONTROLLER_BASE 0x1d84000u
#define SM8150_UFS_CONTROLLER_SIZE 0x2500u
#define SM8150_UFS_PHY_BASE 0x1d87000u
#define SM8150_UFS_PHY_SIZE 0x1000u
#define SM8150_UFS_LANES_PER_DIRECTION 2u
#define SM8150_UFS_RESET_NAME "GCC_UFS_PHY_BCR"

#define SM8150_UFS_BOOT_PARTITION "boot"
#define SM8150_UFS_BOOT_SIZE_BYTES 0x8000000ull
#define SM8150_UFS_ROOT_PARTITION "userdata"
#define SM8150_UFS_ROOT_FS "hfsplus"
#define SM8150_UFS_ROOT_LBA_START 507904ull
#define SM8150_UFS_ROOT_LBA_END 123365370ull
#define SM8150_UFS_ROOT_SIZE_BYTES 0x752A7FB000ull
#define SM8150_UFS_SECTOR_SIZE 4096u
/* XNU DEV_BSIZE (pinned xnu bsd/arm/param.h:67-68): byte I/O alignment. */
#define SM8150_UFS_LOGICAL_BLOCK_SIZE 512u
/* Board.toml [storage].write_whitelist (test-synced). */
#define SM8150_UFS_WRITE_WHITELIST_PARTITION "userdata"

/* Default read-only lock: writes require the explicit root unlock below. */
#define SM8150_UFS_READ_ONLY 1u

enum sm8150_ufs_status {
    SM8150_UFS_OK = 0,
    SM8150_UFS_ERR_INVALID_ARGUMENT,
    SM8150_UFS_ERR_NOT_INITIALIZED,
    SM8150_UFS_ERR_INVALID_CONFIG,
    SM8150_UFS_ERR_INVALID_GEOMETRY,
    SM8150_UFS_ERR_INVALID_BLOCK_SIZE,
    SM8150_UFS_ERR_INVALID_PARTITION,
    SM8150_UFS_ERR_OUT_OF_RANGE,
    SM8150_UFS_ERR_BUFFER_TOO_SMALL,
    SM8150_UFS_ERR_WRITE_PROTECTED,
    SM8150_UFS_ERR_NOT_SUPPORTED,
    SM8150_UFS_ERR_ROOT_FS,
    SM8150_UFS_ERR_CONTROLLER,
    SM8150_UFS_ERR_TRANSPORT,
    SM8150_UFS_ERR_CLOCK,
    SM8150_UFS_ERR_MOUNT,
    SM8150_UFS_ERR_UNALIGNED,
    SM8150_UFS_ERR_FLUSH,
};

enum sm8150_ufs_partition_id {
    SM8150_UFS_PARTITION_BOOT = 0,
    SM8150_UFS_PARTITION_ROOT = 1,
    SM8150_UFS_PARTITION_COUNT = 2,
};

/* Board geometry descriptor; tests construct copies to exercise rejection. */
struct sm8150_ufs_geometry {
    uint64_t boot_size_bytes;
    uint64_t root_lba_start;
    uint64_t root_lba_end;
    uint64_t root_size_bytes;
    uint32_t sector_size;
    const char *root_partition;
    const char *root_fs;
};

/* DTS controller/PHY configuration passed to the kernel-glue initializer. */
struct sm8150_ufs_controller_config {
    uint32_t base;
    uint32_t size;
    uint32_t phy_base;
    uint32_t phy_size;
    uint32_t lanes_per_direction;
    const char *reset_name;
};

struct sm8150_ufs_partition {
    enum sm8150_ufs_partition_id id;
    const char *name;
    uint64_t lba_start;
    uint64_t lba_end;
    uint32_t sector_size;
    uint64_t size_bytes;
    bool addressable;
    bool read_only;
};

/* Absolute-LBA block read request; LBA is a device LBA inside the partition. */
struct sm8150_ufs_read_descriptor {
    uint64_t lba;
    uint32_t sector_count;
    void *buffer;
    size_t buffer_size;
};

/* Absolute-LBA block write request (root whitelist only). */
struct sm8150_ufs_write_descriptor {
    uint64_t lba;
    uint32_t sector_count;
    const void *buffer;
    size_t buffer_size;
};

/*
 * Root mount request passed to kernel glue. The glue callback must mount the
 * supplied HFS+ partition through XNU's existing HFS+ VFS implementation with
 * the requested read_only mode enforced; this module never parses the
 * filesystem itself.
 */
struct sm8150_ufs_root_mount {
    const char *partition_name;
    const char *fs_type;
    uint64_t lba_start;
    uint64_t lba_end;
    uint32_t sector_size;
    uint64_t size_bytes;
    bool read_only;
};

/*
 * Kernel glue hooks. All callbacks return 0 on success and nonzero on failure;
 * failures propagate without retries.
 *   - controller_init performs the actual UFS controller/PHY/reset/clock
 *     bring-up using the validated DTS configuration; the portable core does
 *     not issue MMIO itself.
 *   - read_sectors reads sector_count full 4096-byte sectors at absolute
 *     device LBA into buffer; the module has already validated the request
 *     bounds and buffer capacity.
 *   - write_sectors writes sector_count full 4096-byte sectors at absolute
 *     device LBA from buffer; optional for read-only init, required by
 *     sm8150_ufs_unlock_root_writes(), only reached for the whitelisted root.
 *   - flush issues the device durability flush (SYNCHRONIZE CACHE) and
 *     propagates failures; optional for read-only init, required by unlock.
 *   - mount_hfsplus_root binds the mount request to XNU's existing HFS+
 *     mount implementation.
 */
struct sm8150_ufs_backend {
    void *ctx;
    int (*controller_init)(void *ctx,
                           const struct sm8150_ufs_controller_config *config);
    int (*read_sectors)(void *ctx, uint64_t lba, uint32_t sector_count,
                        void *buffer, size_t buffer_size);
    int (*write_sectors)(void *ctx, uint64_t lba, uint32_t sector_count,
                         const void *buffer, size_t buffer_size);
    int (*flush)(void *ctx);
    int (*mount_hfsplus_root)(void *ctx,
                              const struct sm8150_ufs_root_mount *mount);
};

/* Static board facts (valid before init; tests verify board.toml sync). */
const struct sm8150_ufs_geometry *sm8150_ufs_board_geometry(void);
const struct sm8150_ufs_controller_config *sm8150_ufs_controller_config(void);

/* Geometry/controller validators; no writes on failure. */
enum sm8150_ufs_status sm8150_ufs_validate_geometry(
    const struct sm8150_ufs_geometry *geometry);
enum sm8150_ufs_status sm8150_ufs_validate_controller_config(
    const struct sm8150_ufs_controller_config *config);

/*
 * Bind kernel-glue callbacks and run the minimal controller initializer.
 * Requires non-NULL controller_init/read_sectors/mount_hfsplus_root; validates
 * board geometry/configuration first and invokes controller_init exactly once.
 * On any failure the module stays uninitialized (subsequent operations return
 * NOT_INITIALIZED).
 */
enum sm8150_ufs_status sm8150_ufs_init(
    const struct sm8150_ufs_backend *backend);
void sm8150_ufs_deinit(void);

/*
 * Enable the UFS clock list from the pinned DT (sm8150.dtsi:2082-2101) through
 * soc/sm8150/clock-rpmh in DT order, including RPMH CXO (ref_clk), stopping at
 * the first failure. Clock rates/PHY AUX/CLKREF clocks are not programmed here
 * (pending evidence; kernel glue owns rate/PHY setup).
 */
enum sm8150_ufs_status sm8150_ufs_prepare_clocks(void);

/* Partition descriptor lookup; rejects unknown ids without touching *out. */
enum sm8150_ufs_status sm8150_ufs_get_partition(
    enum sm8150_ufs_partition_id id, struct sm8150_ufs_partition *out);

/* Validate an absolute-LBA read descriptor against a partition. */
enum sm8150_ufs_status sm8150_ufs_validate_read_descriptor(
    const struct sm8150_ufs_partition *partition,
    const struct sm8150_ufs_read_descriptor *descriptor);

/*
 * Read blocks from the userdata root partition (or a named partition; only
 * ROOT is addressable). All bounds/buffer/sector checks happen before the
 * backend is called; transport errors propagate as ERR_TRANSPORT.
 */
enum sm8150_ufs_status sm8150_ufs_read_partition(
    enum sm8150_ufs_partition_id id, uint64_t lba, uint32_t sector_count,
    void *buffer, size_t buffer_size);
enum sm8150_ufs_status sm8150_ufs_read_root_sectors(
    uint64_t lba, uint32_t sector_count, void *buffer, size_t buffer_size);

/*
 * Validate a write descriptor against a partition: enforces the sourced root
 * whitelist (id/name/read_only/addressable/root_fs) before the same sector,
 * LBA, count and buffer-capacity checks as reads. Rejected requests never call
 * a backend and never modify the caller buffer.
 */
enum sm8150_ufs_status sm8150_ufs_validate_write_descriptor(
    const struct sm8150_ufs_partition *partition,
    const struct sm8150_ufs_write_descriptor *descriptor);

/*
 * Explicit write unlock for the whitelisted userdata root only. Requires an
 * initialized module and non-NULL write_sectors/flush backend callbacks;
 * re-validates board geometry/root_fs/whitelist. Writes remain locked until
 * this succeeds, and deinit/lock_writes restore the lock. Returns
 * NOT_INITIALIZED before init, NOT_SUPPORTED without write/flush callbacks,
 * and WRITE_PROTECTED when the board geometry/whitelist is invalid.
 */
enum sm8150_ufs_status sm8150_ufs_unlock_root_writes(void);
enum sm8150_ufs_status sm8150_ufs_lock_writes(void);

/*
 * Write path. Locked (default, before init, or after lock/failed init) always
 * returns SM8150_UFS_ERR_WRITE_PROTECTED. After unlock, only the whitelisted
 * userdata root is writable; boot/non-whitelisted/unknown partitions,
 * out-of-range/cross-boundary requests, illegal arguments and too-small
 * buffers are rejected before the backend is called and caller data is never
 * modified. Backend failures propagate as ERR_TRANSPORT without retry.
 */
enum sm8150_ufs_status sm8150_ufs_write_partition(
    enum sm8150_ufs_partition_id id, uint64_t lba, uint32_t sector_count,
    const void *buffer, size_t buffer_size);
enum sm8150_ufs_status sm8150_ufs_write_root_sectors(
    uint64_t lba, uint32_t sector_count, const void *buffer,
    size_t buffer_size);

/*
 * Durability flush: requires an initialized module and (for writes) the
 * explicit root unlock; calls the backend flush callback and propagates its
 * failure as ERR_FLUSH without retry. Locked/read-only calls fail with
 * WRITE_PROTECTED; missing callback fails with NOT_SUPPORTED.
 */
enum sm8150_ufs_status sm8150_ufs_flush(void);

/*
 * Mount the userdata root read-only via kernel glue's mount_hfsplus_root()
 * callback. Re-validates root_fs == "hfsplus" and passes the complete read-only
 * mount descriptor; callback failure propagates as ERR_MOUNT without retry.
 */
enum sm8150_ufs_status sm8150_ufs_mount_root_read_only(void);

/*
 * Mount the userdata root read-write via kernel glue's mount_hfsplus_root()
 * callback. Requires the explicit write unlock; passes read_only = false and
 * propagates callback failure as ERR_MOUNT without retry.
 */
enum sm8150_ufs_status sm8150_ufs_mount_root_read_write(void);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_SM8150_UFS_H */
