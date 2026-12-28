/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal SM8150/raphael UFS block-device and read-only HFS+ root contract
 * (T-M1-13).
 *
 * Scope: partition/LBA geometry validation from boards/raphael/board.toml
 * [storage], read-only block reads bounded to the userdata root partition,
 * unconditional write rejection and a root-mount contract that reuses XNU's
 * existing HFS+ implementation through kernel glue. This module contains no
 * filesystem parser, no MMIO, no allocation, no locking and no retry/delay
 * loop; portable C11 only.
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
 *   - The root partition is read-only. Write entry points always return
 *     SM8150_UFS_ERR_WRITE_PROTECTED and no write callback exists in the
 *     backend contract; a caller cannot opt out or override the lock.
 *   - The boot partition has only its board.toml size constraint
 *     (boot_size_bytes); its LBA range is not present in board.toml and is
 *     therefore not addressable here (read returns NOT_SUPPORTED).
 *   - Actual controller/PHY/clock-reset MMIO programming is supplied by
 *     kernel glue through controller_init(); the portable core validates the
 *     board controller configuration and propagates failures without retries.
 *   - root_fs must be "hfsplus"; the kernel glue callback mount_hfsplus_root()
 *     binds the read-only mount spec to XNU's existing HFS+ VFS mount. This
 *     task does not modify XNU configuration or patches; the final XNU glue
 *     hook is pending integration. No custom filesystem parser is implemented.
 *   - No flush/durability/journal, no rootfs image build and no on-device
 *     validation (T-M1-16) are in scope.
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

/* Strong read-only lock: there is no runtime switch to disable it. */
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

/*
 * Read-only root mount request passed to kernel glue. The glue callback must
 * mount the supplied HFS+ partition through XNU's existing HFS+ VFS
 * implementation with read_only enforced; this module never parses the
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
 *   - mount_hfsplus_root binds the read-only mount request to XNU's existing
 *     HFS+ mount implementation.
 */
struct sm8150_ufs_backend {
    void *ctx;
    int (*controller_init)(void *ctx,
                           const struct sm8150_ufs_controller_config *config);
    int (*read_sectors)(void *ctx, uint64_t lba, uint32_t sector_count,
                        void *buffer, size_t buffer_size);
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
 * Write path is locked read-only: always returns SM8150_UFS_ERR_WRITE_PROTECTED.
 * The lock is unconditional and no backend write callback exists, so a write
 * cannot reach storage or change module state.
 */
enum sm8150_ufs_status sm8150_ufs_write_partition(
    enum sm8150_ufs_partition_id id, uint64_t lba, uint32_t sector_count,
    const void *buffer, size_t buffer_size);

/*
 * Mount the userdata root read-only via kernel glue's mount_hfsplus_root()
 * callback. Re-validates root_fs == "hfsplus" and passes the complete read-only
 * mount descriptor; callback failure propagates as ERR_MOUNT without retry.
 */
enum sm8150_ufs_status sm8150_ufs_mount_root_read_only(void);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_SM8150_UFS_H */
