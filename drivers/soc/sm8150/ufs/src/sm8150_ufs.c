/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal SM8150/raphael UFS block-device and read-only HFS+ root core
 * (T-M1-13).
 *
 * Hardware facts are transcribed from boards/raphael/board.toml [storage] and
 * the pinned mainline Linux commit in pins/linux-reference.toml; citations
 * live in include/sm8150_ufs.h and README.md. Portable C11 only: no MMIO, no
 * libc, no allocation, no locking and no filesystem parser. Kernel glue
 * supplies controller/PHY/clock bring-up, sector reads and the XNU HFS+ root
 * mount binding.
 */
#include "sm8150_ufs.h"
#include "sm8150_clock_rpmh.h"

__attribute__((used)) const char raphael_sm8150_ufs_marker[] =
    "raphael-ios18-sm8150-ufs-module";
__attribute__((used)) const char raphael_sm8150_ufs_rw_marker[] =
    "raphael-ios18-sm8150-ufs-rw-module";

struct ufs_state {
    bool initialized;
    bool write_unlocked;
    struct sm8150_ufs_backend backend;
};

static struct ufs_state ufs_state;

static const struct sm8150_ufs_geometry board_geometry = {
    .boot_size_bytes = SM8150_UFS_BOOT_SIZE_BYTES,
    .root_lba_start = SM8150_UFS_ROOT_LBA_START,
    .root_lba_end = SM8150_UFS_ROOT_LBA_END,
    .root_size_bytes = SM8150_UFS_ROOT_SIZE_BYTES,
    .sector_size = SM8150_UFS_SECTOR_SIZE,
    .root_partition = SM8150_UFS_ROOT_PARTITION,
    .root_fs = SM8150_UFS_ROOT_FS,
};

static const struct sm8150_ufs_controller_config board_controller_config = {
    .base = SM8150_UFS_CONTROLLER_BASE,
    .size = SM8150_UFS_CONTROLLER_SIZE,
    .phy_base = SM8150_UFS_PHY_BASE,
    .phy_size = SM8150_UFS_PHY_SIZE,
    .lanes_per_direction = SM8150_UFS_LANES_PER_DIRECTION,
    .reset_name = SM8150_UFS_RESET_NAME,
};

/*
 * DT clock order from sm8150.dtsi:2082-2101 (clock-names/clocks): core,
 * bus_aggr, iface, unipro, ref (RPMH CXO), tx_lane0, rx_lane0, rx_lane1, ice.
 * Branch register facts live in boards/raphael/board.toml [clock].
 */
static const enum sm8150_clock_id ufs_clock_sequence[] = {
    SM8150_CLOCK_GCC_UFS_PHY_AXI,
    SM8150_CLOCK_GCC_AGGRE_UFS_PHY_AXI,
    SM8150_CLOCK_GCC_UFS_PHY_AHB,
    SM8150_CLOCK_GCC_UFS_PHY_UNIPRO_CORE,
    SM8150_CLOCK_RPMH_CXO,
    SM8150_CLOCK_GCC_UFS_PHY_TX_SYMBOL_0,
    SM8150_CLOCK_GCC_UFS_PHY_RX_SYMBOL_0,
    SM8150_CLOCK_GCC_UFS_PHY_RX_SYMBOL_1,
    SM8150_CLOCK_GCC_UFS_PHY_ICE_CORE,
};

static bool string_nonempty(const char *text)
{
    return text != NULL && text[0] != '\0';
}

static bool strings_equal(const char *left, const char *right)
{
    size_t index;

    if (left == NULL || right == NULL) {
        return false;
    }
    for (index = 0u; left[index] != '\0' || right[index] != '\0'; index++) {
        if (left[index] != right[index]) {
            return false;
        }
    }
    return true;
}

static bool is_power_of_two_u32(uint32_t value)
{
    return value != 0u && (value & (value - 1u)) == 0u;
}

static void ufs_reset_state(void)
{
    ufs_state.initialized = false;
    ufs_state.write_unlocked = false;
    ufs_state.backend.ctx = NULL;
    ufs_state.backend.controller_init = NULL;
    ufs_state.backend.read_sectors = NULL;
    ufs_state.backend.write_sectors = NULL;
    ufs_state.backend.flush = NULL;
    ufs_state.backend.mount_hfsplus_root = NULL;
}

const struct sm8150_ufs_geometry *sm8150_ufs_board_geometry(void)
{
    return &board_geometry;
}

const struct sm8150_ufs_controller_config *sm8150_ufs_controller_config(void)
{
    return &board_controller_config;
}

enum sm8150_ufs_status sm8150_ufs_validate_geometry(
    const struct sm8150_ufs_geometry *geometry)
{
    uint64_t span;
    uint64_t sector_count;
    uint64_t max_size_count;

    if (geometry == NULL) {
        return SM8150_UFS_ERR_INVALID_ARGUMENT;
    }
    if (!strings_equal(geometry->root_partition, SM8150_UFS_ROOT_PARTITION)) {
        return SM8150_UFS_ERR_INVALID_PARTITION;
    }
    if (!strings_equal(geometry->root_fs, SM8150_UFS_ROOT_FS)) {
        return SM8150_UFS_ERR_ROOT_FS;
    }
    if (geometry->sector_size == 0u ||
        !is_power_of_two_u32(geometry->sector_size) ||
        geometry->sector_size != SM8150_UFS_SECTOR_SIZE) {
        return SM8150_UFS_ERR_INVALID_BLOCK_SIZE;
    }
    if (geometry->boot_size_bytes == 0u) {
        return SM8150_UFS_ERR_INVALID_GEOMETRY;
    }
    if (geometry->root_lba_end < geometry->root_lba_start) {
        return SM8150_UFS_ERR_INVALID_GEOMETRY;
    }
    span = geometry->root_lba_end - geometry->root_lba_start;
    max_size_count = UINT64_MAX / (uint64_t)geometry->sector_size;
    if (span > max_size_count - 1u) {
        return SM8150_UFS_ERR_INVALID_GEOMETRY;
    }
    sector_count = span + 1u;
    if (geometry->root_size_bytes == 0u ||
        geometry->root_size_bytes != sector_count * (uint64_t)geometry->sector_size) {
        return SM8150_UFS_ERR_INVALID_GEOMETRY;
    }
    return SM8150_UFS_OK;
}

enum sm8150_ufs_status sm8150_ufs_validate_controller_config(
    const struct sm8150_ufs_controller_config *config)
{
    if (config == NULL) {
        return SM8150_UFS_ERR_INVALID_ARGUMENT;
    }
    if (!string_nonempty(config->reset_name)) {
        return SM8150_UFS_ERR_INVALID_CONFIG;
    }
    if (config->base == 0u || config->size == 0u ||
        config->phy_base == 0u || config->phy_size == 0u ||
        config->lanes_per_direction == 0u) {
        return SM8150_UFS_ERR_INVALID_CONFIG;
    }
    if ((uint64_t)config->base + (uint64_t)config->size - 1u > UINT32_MAX) {
        return SM8150_UFS_ERR_INVALID_CONFIG;
    }
    if ((uint64_t)config->phy_base + (uint64_t)config->phy_size - 1u >
        UINT32_MAX) {
        return SM8150_UFS_ERR_INVALID_CONFIG;
    }
    return SM8150_UFS_OK;
}

enum sm8150_ufs_status sm8150_ufs_init(
    const struct sm8150_ufs_backend *backend)
{
    enum sm8150_ufs_status status;

    ufs_reset_state();
    if (backend == NULL) {
        return SM8150_UFS_ERR_INVALID_ARGUMENT;
    }
    status = sm8150_ufs_validate_geometry(&board_geometry);
    if (status != SM8150_UFS_OK) {
        return status;
    }
    status = sm8150_ufs_validate_controller_config(&board_controller_config);
    if (status != SM8150_UFS_OK) {
        return status;
    }
    if (backend->controller_init == NULL ||
        backend->read_sectors == NULL ||
        backend->mount_hfsplus_root == NULL) {
        return SM8150_UFS_ERR_INVALID_ARGUMENT;
    }
    if (backend->controller_init(backend->ctx, &board_controller_config) != 0) {
        return SM8150_UFS_ERR_CONTROLLER;
    }
    ufs_state.backend = *backend;
    ufs_state.initialized = true;
    return SM8150_UFS_OK;
}

void sm8150_ufs_deinit(void)
{
    ufs_reset_state();
}

enum sm8150_ufs_status sm8150_ufs_prepare_clocks(void)
{
    size_t index;

    for (index = 0u;
         index < sizeof(ufs_clock_sequence) / sizeof(ufs_clock_sequence[0]);
         index++) {
        if (sm8150_clock_enable(ufs_clock_sequence[index]) !=
            SM8150_CLOCK_RPMH_OK) {
            return SM8150_UFS_ERR_CLOCK;
        }
    }
    return SM8150_UFS_OK;
}

enum sm8150_ufs_status sm8150_ufs_get_partition(
    enum sm8150_ufs_partition_id id, struct sm8150_ufs_partition *out)
{
    struct sm8150_ufs_partition partition;
    enum sm8150_ufs_status status;

    if (out == NULL) {
        return SM8150_UFS_ERR_INVALID_ARGUMENT;
    }
    status = sm8150_ufs_validate_geometry(&board_geometry);
    if (status != SM8150_UFS_OK) {
        return status;
    }
    switch (id) {
    case SM8150_UFS_PARTITION_BOOT:
        partition.id = id;
        partition.name = SM8150_UFS_BOOT_PARTITION;
        partition.lba_start = 0u;
        partition.lba_end = 0u;
        partition.sector_size = board_geometry.sector_size;
        partition.size_bytes = board_geometry.boot_size_bytes;
        partition.addressable = false;
        partition.read_only = true;
        break;
    case SM8150_UFS_PARTITION_ROOT:
        partition.id = id;
        partition.name = board_geometry.root_partition;
        partition.lba_start = board_geometry.root_lba_start;
        partition.lba_end = board_geometry.root_lba_end;
        partition.sector_size = board_geometry.sector_size;
        partition.size_bytes = board_geometry.root_size_bytes;
        partition.addressable = true;
        partition.read_only = !ufs_state.write_unlocked;
        break;
    default:
        return SM8150_UFS_ERR_INVALID_PARTITION;
    }
    *out = partition;
    return SM8150_UFS_OK;
}

static enum sm8150_ufs_status validate_partition(
    const struct sm8150_ufs_partition *partition)
{
    uint64_t span;
    uint64_t sector_count;
    uint64_t max_size_count;

    if (partition == NULL) {
        return SM8150_UFS_ERR_INVALID_ARGUMENT;
    }
    if ((unsigned int)partition->id >=
        (unsigned int)SM8150_UFS_PARTITION_COUNT) {
        return SM8150_UFS_ERR_INVALID_PARTITION;
    }
    if (!string_nonempty(partition->name)) {
        return SM8150_UFS_ERR_INVALID_PARTITION;
    }
    if (partition->sector_size == 0u ||
        !is_power_of_two_u32(partition->sector_size) ||
        partition->sector_size != SM8150_UFS_SECTOR_SIZE) {
        return SM8150_UFS_ERR_INVALID_BLOCK_SIZE;
    }
    if (!partition->addressable) {
        return SM8150_UFS_ERR_NOT_SUPPORTED;
    }
    if (partition->lba_end < partition->lba_start) {
        return SM8150_UFS_ERR_INVALID_GEOMETRY;
    }
    span = partition->lba_end - partition->lba_start;
    max_size_count = UINT64_MAX / (uint64_t)partition->sector_size;
    if (span > max_size_count - 1u) {
        return SM8150_UFS_ERR_INVALID_GEOMETRY;
    }
    sector_count = span + 1u;
    if (partition->size_bytes == 0u ||
        partition->size_bytes !=
            sector_count * (uint64_t)partition->sector_size) {
        return SM8150_UFS_ERR_INVALID_GEOMETRY;
    }
    return SM8150_UFS_OK;
}

enum sm8150_ufs_status sm8150_ufs_validate_read_descriptor(
    const struct sm8150_ufs_partition *partition,
    const struct sm8150_ufs_read_descriptor *descriptor)
{
    enum sm8150_ufs_status status;
    uint64_t max_sectors;
    uint64_t byte_count;

    status = validate_partition(partition);
    if (status != SM8150_UFS_OK) {
        return status;
    }
    if (descriptor == NULL) {
        return SM8150_UFS_ERR_INVALID_ARGUMENT;
    }
    if (descriptor->sector_count == 0u) {
        return SM8150_UFS_ERR_INVALID_ARGUMENT;
    }
    if (descriptor->buffer == NULL) {
        return SM8150_UFS_ERR_INVALID_ARGUMENT;
    }
    if (descriptor->lba < partition->lba_start || descriptor->lba > partition->lba_end) {
        return SM8150_UFS_ERR_OUT_OF_RANGE;
    }
    max_sectors = partition->lba_end - descriptor->lba + 1u;
    if ((uint64_t)descriptor->sector_count > max_sectors) {
        return SM8150_UFS_ERR_OUT_OF_RANGE;
    }
    byte_count = (uint64_t)descriptor->sector_count *
                 (uint64_t)partition->sector_size;
    if (descriptor->buffer_size < (size_t)byte_count) {
        return SM8150_UFS_ERR_BUFFER_TOO_SMALL;
    }
    return SM8150_UFS_OK;
}

static enum sm8150_ufs_status validate_write_partition(
    const struct sm8150_ufs_partition *partition)
{
    if (partition == NULL) {
        return SM8150_UFS_ERR_INVALID_ARGUMENT;
    }
    if (partition->id != SM8150_UFS_PARTITION_ROOT ||
        partition->read_only || !partition->addressable ||
        !strings_equal(partition->name,
                       SM8150_UFS_WRITE_WHITELIST_PARTITION) ||
        !strings_equal(board_geometry.root_partition,
                       SM8150_UFS_WRITE_WHITELIST_PARTITION) ||
        !strings_equal(board_geometry.root_fs, SM8150_UFS_ROOT_FS)) {
        return SM8150_UFS_ERR_WRITE_PROTECTED;
    }
    return validate_partition(partition);
}

enum sm8150_ufs_status sm8150_ufs_validate_write_descriptor(
    const struct sm8150_ufs_partition *partition,
    const struct sm8150_ufs_write_descriptor *descriptor)
{
    enum sm8150_ufs_status status;
    uint64_t max_sectors;
    uint64_t byte_count;

    status = validate_write_partition(partition);
    if (status != SM8150_UFS_OK) {
        return status;
    }
    if (descriptor == NULL) {
        return SM8150_UFS_ERR_INVALID_ARGUMENT;
    }
    if (descriptor->sector_count == 0u) {
        return SM8150_UFS_ERR_INVALID_ARGUMENT;
    }
    if (descriptor->buffer == NULL) {
        return SM8150_UFS_ERR_INVALID_ARGUMENT;
    }
    if (descriptor->lba < partition->lba_start ||
        descriptor->lba > partition->lba_end) {
        return SM8150_UFS_ERR_OUT_OF_RANGE;
    }
    max_sectors = partition->lba_end - descriptor->lba + 1u;
    if ((uint64_t)descriptor->sector_count > max_sectors) {
        return SM8150_UFS_ERR_OUT_OF_RANGE;
    }
    byte_count = (uint64_t)descriptor->sector_count *
                 (uint64_t)partition->sector_size;
    if (byte_count > (uint64_t)SIZE_MAX ||
        descriptor->buffer_size < (size_t)byte_count) {
        return SM8150_UFS_ERR_BUFFER_TOO_SMALL;
    }
    return SM8150_UFS_OK;
}

enum sm8150_ufs_status sm8150_ufs_read_partition(
    enum sm8150_ufs_partition_id id, uint64_t lba, uint32_t sector_count,
    void *buffer, size_t buffer_size)
{
    struct sm8150_ufs_partition partition;
    struct sm8150_ufs_read_descriptor descriptor;
    enum sm8150_ufs_status status;

    if (!ufs_state.initialized) {
        return SM8150_UFS_ERR_NOT_INITIALIZED;
    }
    status = sm8150_ufs_get_partition(id, &partition);
    if (status != SM8150_UFS_OK) {
        return status;
    }
    descriptor.lba = lba;
    descriptor.sector_count = sector_count;
    descriptor.buffer = buffer;
    descriptor.buffer_size = buffer_size;
    status = sm8150_ufs_validate_read_descriptor(&partition, &descriptor);
    if (status != SM8150_UFS_OK) {
        return status;
    }
    if (ufs_state.backend.read_sectors(
            ufs_state.backend.ctx, lba, sector_count, buffer, buffer_size) != 0) {
        return SM8150_UFS_ERR_TRANSPORT;
    }
    return SM8150_UFS_OK;
}

enum sm8150_ufs_status sm8150_ufs_read_root_sectors(
    uint64_t lba, uint32_t sector_count, void *buffer, size_t buffer_size)
{
    return sm8150_ufs_read_partition(
        SM8150_UFS_PARTITION_ROOT, lba, sector_count, buffer, buffer_size);
}

enum sm8150_ufs_status sm8150_ufs_unlock_root_writes(void)
{
    enum sm8150_ufs_status status;

    if (!ufs_state.initialized) {
        return SM8150_UFS_ERR_NOT_INITIALIZED;
    }
    status = sm8150_ufs_validate_geometry(&board_geometry);
    if (status != SM8150_UFS_OK) {
        return status;
    }
    if (!strings_equal(board_geometry.root_partition,
                       SM8150_UFS_WRITE_WHITELIST_PARTITION) ||
        !strings_equal(board_geometry.root_fs, SM8150_UFS_ROOT_FS)) {
        return SM8150_UFS_ERR_WRITE_PROTECTED;
    }
    if (ufs_state.backend.write_sectors == NULL ||
        ufs_state.backend.flush == NULL) {
        return SM8150_UFS_ERR_NOT_SUPPORTED;
    }
    ufs_state.write_unlocked = true;
    return SM8150_UFS_OK;
}

enum sm8150_ufs_status sm8150_ufs_lock_writes(void)
{
    ufs_state.write_unlocked = false;
    return SM8150_UFS_OK;
}

enum sm8150_ufs_status sm8150_ufs_write_partition(
    enum sm8150_ufs_partition_id id, uint64_t lba, uint32_t sector_count,
    const void *buffer, size_t buffer_size)
{
    struct sm8150_ufs_partition partition;
    struct sm8150_ufs_write_descriptor descriptor;
    enum sm8150_ufs_status status;

    if (!ufs_state.initialized || !ufs_state.write_unlocked) {
        return SM8150_UFS_ERR_WRITE_PROTECTED;
    }
    status = sm8150_ufs_get_partition(id, &partition);
    if (status != SM8150_UFS_OK) {
        return status;
    }
    descriptor.lba = lba;
    descriptor.sector_count = sector_count;
    descriptor.buffer = buffer;
    descriptor.buffer_size = buffer_size;
    status = sm8150_ufs_validate_write_descriptor(&partition, &descriptor);
    if (status != SM8150_UFS_OK) {
        return status;
    }
    if (ufs_state.backend.write_sectors == NULL) {
        return SM8150_UFS_ERR_NOT_SUPPORTED;
    }
    if (ufs_state.backend.write_sectors(
            ufs_state.backend.ctx, lba, sector_count, buffer,
            buffer_size) != 0) {
        return SM8150_UFS_ERR_TRANSPORT;
    }
    return SM8150_UFS_OK;
}

enum sm8150_ufs_status sm8150_ufs_write_root_sectors(
    uint64_t lba, uint32_t sector_count, const void *buffer,
    size_t buffer_size)
{
    return sm8150_ufs_write_partition(
        SM8150_UFS_PARTITION_ROOT, lba, sector_count, buffer, buffer_size);
}

enum sm8150_ufs_status sm8150_ufs_flush(void)
{
    if (!ufs_state.initialized) {
        return SM8150_UFS_ERR_NOT_INITIALIZED;
    }
    if (!ufs_state.write_unlocked) {
        return SM8150_UFS_ERR_WRITE_PROTECTED;
    }
    if (ufs_state.backend.flush == NULL) {
        return SM8150_UFS_ERR_NOT_SUPPORTED;
    }
    if (ufs_state.backend.flush(ufs_state.backend.ctx) != 0) {
        return SM8150_UFS_ERR_FLUSH;
    }
    return SM8150_UFS_OK;
}

enum sm8150_ufs_status sm8150_ufs_mount_root_read_only(void)
{
    struct sm8150_ufs_root_mount mount;
    enum sm8150_ufs_status status;

    if (!ufs_state.initialized) {
        return SM8150_UFS_ERR_NOT_INITIALIZED;
    }
    status = sm8150_ufs_validate_geometry(&board_geometry);
    if (status != SM8150_UFS_OK) {
        return status;
    }
    if (ufs_state.backend.mount_hfsplus_root == NULL) {
        return SM8150_UFS_ERR_NOT_SUPPORTED;
    }
    mount.partition_name = board_geometry.root_partition;
    mount.fs_type = board_geometry.root_fs;
    mount.lba_start = board_geometry.root_lba_start;
    mount.lba_end = board_geometry.root_lba_end;
    mount.sector_size = board_geometry.sector_size;
    mount.size_bytes = board_geometry.root_size_bytes;
    mount.read_only = true;
    if (ufs_state.backend.mount_hfsplus_root(ufs_state.backend.ctx, &mount) !=
        0) {
        return SM8150_UFS_ERR_MOUNT;
    }
    return SM8150_UFS_OK;
}

enum sm8150_ufs_status sm8150_ufs_mount_root_read_write(void)
{
    struct sm8150_ufs_root_mount mount;
    enum sm8150_ufs_status status;

    if (!ufs_state.initialized) {
        return SM8150_UFS_ERR_NOT_INITIALIZED;
    }
    status = sm8150_ufs_validate_geometry(&board_geometry);
    if (status != SM8150_UFS_OK) {
        return status;
    }
    if (!ufs_state.write_unlocked) {
        return SM8150_UFS_ERR_WRITE_PROTECTED;
    }
    if (ufs_state.backend.mount_hfsplus_root == NULL) {
        return SM8150_UFS_ERR_NOT_SUPPORTED;
    }
    mount.partition_name = board_geometry.root_partition;
    mount.fs_type = board_geometry.root_fs;
    mount.lba_start = board_geometry.root_lba_start;
    mount.lba_end = board_geometry.root_lba_end;
    mount.sector_size = board_geometry.sector_size;
    mount.size_bytes = board_geometry.root_size_bytes;
    mount.read_only = false;
    if (ufs_state.backend.mount_hfsplus_root(ufs_state.backend.ctx, &mount) !=
        0) {
        return SM8150_UFS_ERR_MOUNT;
    }
    return SM8150_UFS_OK;
}
