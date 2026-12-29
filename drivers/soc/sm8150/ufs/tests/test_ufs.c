/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for drivers/soc/sm8150/ufs.
 *
 * Each check names the defect it catches:
 *   - drift between boards/raphael/board.toml [storage], the public
 *     SM8150_UFS_* constants and the pinned DTS facts;
 *   - accepting invalid geometry: wrong block size (0/non-power-of-two/wrong
 *     supported size), bad partition name, non-HFS+ root_fs, empty boot size,
 *     reversed LBA range, size mismatch or LBA/size overflow;
 *   - accepting invalid controller configuration (zero window/PHY/lanes/name
 *     or 32-bit overflow);
 *   - partition lookup accepting unknown ids or boot partition being treated
 *     as addressable without a board.toml LBA range;
 *   - read descriptor bounds: zero sectors, NULL buffer, first/last LBA
 *     boundaries, LBA outside root range, crossing root_lba_end, capacity
 *     overflow, too-small buffer and invalid partition descriptor;
 *   - init not validating callbacks/geometry, invoking controller_init on
 *     failure, losing backend failure propagation or leaving state initialized
 *     after failure;
 *   - read/write paths: read/write errors not propagating as TRANSPORT/FLUSH
 *     without retry, any write bypassing the default read-only lock, writes
 *     reaching non-whitelisted partition names/ids (boot/other), and transport
 *     calls happening on rejected requests or modifying input buffers;
 *   - root mount not requesting read-only/read-write HFS+ on userdata with
 *     board LBA bounds, not rejecting missing callbacks, or swallowing/retrying
 *     mount failures;
 *   - flush before init/locked or swallowing backend flush failure;
 *   - UFS clock preparation not enabling the pinned DT clock list in order,
 *     including RPMH CXO, or not stopping at the first clock failure.
 */
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "sm8150_clock_rpmh.h"
#include "sm8150_ufs.h"

#define MAX_CLOCK_WRITES 32u
#define MAX_TEST_BUFFER (SM8150_UFS_SECTOR_SIZE * 2u)

struct ufs_mock {
    int controller_calls;
    int controller_result;
    const struct sm8150_ufs_controller_config *controller_config_seen;
    int read_calls;
    int read_result;
    uint64_t last_read_lba;
    uint32_t last_read_sector_count;
    void *last_read_buffer;
    size_t last_read_buffer_size;
    int write_calls;
    int write_result;
    uint64_t last_write_lba;
    uint32_t last_write_sector_count;
    const void *last_write_buffer;
    size_t last_write_buffer_size;
    int flush_calls;
    int flush_result;
    int mount_calls;
    int mount_result;
    struct sm8150_ufs_root_mount last_mount;
};

struct clock_write_record {
    uint32_t address;
    uint32_t value;
};

struct clock_mock {
    struct clock_write_record writes[MAX_CLOCK_WRITES];
    size_t write_count;
    uint32_t fail_write_address;
    bool fail_writes;
    int rpmh_sends;
    bool fail_rpmh;
};

static struct ufs_mock mock;
static struct sm8150_ufs_backend backend;
static struct clock_mock clock_mock;
static struct sm8150_clock_rpmh_backend clock_backend;
static uint8_t clock_cmd_db[256];
static int failures;

static int mock_controller_init(void *ctx,
                                const struct sm8150_ufs_controller_config *config);
static int mock_read_sectors(void *ctx, uint64_t lba, uint32_t sector_count,
                             void *buffer, size_t buffer_size);
static int mock_write_sectors(void *ctx, uint64_t lba, uint32_t sector_count,
                              const void *buffer, size_t buffer_size);
static int mock_flush_device(void *ctx);
static int mock_write_sectors(void *ctx, uint64_t lba, uint32_t sector_count,
                              const void *buffer, size_t buffer_size)
{
    struct ufs_mock *m = (struct ufs_mock *)ctx;

    m->write_calls++;
    m->last_write_lba = lba;
    m->last_write_sector_count = sector_count;
    m->last_write_buffer = buffer;
    m->last_write_buffer_size = buffer_size;
    return m->write_result;
}

static int mock_flush_device(void *ctx)
{
    struct ufs_mock *m = (struct ufs_mock *)ctx;

    m->flush_calls++;
    return m->flush_result;
}

static int mock_mount_hfsplus_root(void *ctx,
                                   const struct sm8150_ufs_root_mount *mount);

static void check(int condition, const char *defect)
{
    if (!condition) {
        fprintf(stderr, "FAIL: %s\n", defect);
        failures++;
    }
}

static void reset_ufs_mock(void)
{
    memset(&mock, 0, sizeof(mock));
}

static void setup_ufs_backend(void)
{
    reset_ufs_mock();
    memset(&backend, 0, sizeof(backend));
    backend.ctx = &mock;
    backend.controller_init = mock_controller_init;
    backend.read_sectors = mock_read_sectors;
    backend.write_sectors = mock_write_sectors;
    backend.flush = mock_flush_device;
    backend.mount_hfsplus_root = mock_mount_hfsplus_root;
}

static int mock_controller_init(void *ctx,
                                const struct sm8150_ufs_controller_config *config)
{
    struct ufs_mock *m = (struct ufs_mock *)ctx;

    m->controller_calls++;
    m->controller_config_seen = config;
    return m->controller_result;
}

static int mock_read_sectors(void *ctx, uint64_t lba, uint32_t sector_count,
                             void *buffer, size_t buffer_size)
{
    struct ufs_mock *m = (struct ufs_mock *)ctx;
    size_t index;

    m->read_calls++;
    m->last_read_lba = lba;
    m->last_read_sector_count = sector_count;
    m->last_read_buffer = buffer;
    m->last_read_buffer_size = buffer_size;
    if (m->read_result != 0) {
        return m->read_result;
    }
    for (index = 0u; index < buffer_size; index++) {
        ((uint8_t *)buffer)[index] = 0x5au;
    }
    return 0;
}

static int mock_mount_hfsplus_root(void *ctx,
                                   const struct sm8150_ufs_root_mount *mount)
{
    struct ufs_mock *m = (struct ufs_mock *)ctx;

    m->mount_calls++;
    m->last_mount = *mount;
    return m->mount_result;
}

static void put_le16(uint8_t *data, uint16_t value)
{
    data[0] = (uint8_t)(value & 0xffu);
    data[1] = (uint8_t)(value >> 8);
}

static void put_le32(uint8_t *data, uint32_t value)
{
    data[0] = (uint8_t)(value & 0xffu);
    data[1] = (uint8_t)((value >> 8) & 0xffu);
    data[2] = (uint8_t)((value >> 16) & 0xffu);
    data[3] = (uint8_t)(value >> 24);
}

static size_t build_cmd_db(uint8_t *buf, size_t cap, const char *id,
                           uint32_t addr, const uint8_t *aux, size_t aux_len)
{
    size_t id_len = strlen(id);
    size_t total;

    if (id_len > SM8150_RPMH_CMD_DB_ID_LEN) {
        return 0u;
    }
    total = SM8150_RPMH_CMD_DB_HEADER_SIZE +
            SM8150_RPMH_CMD_DB_ENTRY_HDR_SIZE + aux_len;
    if (total > cap) {
        return 0u;
    }
    memset(buf, 0, total);
    put_le32(buf + 0u, 1u);
    buf[4] = SM8150_RPMH_CMD_DB_MAGIC_0;
    buf[5] = SM8150_RPMH_CMD_DB_MAGIC_1;
    buf[6] = SM8150_RPMH_CMD_DB_MAGIC_2;
    buf[7] = SM8150_RPMH_CMD_DB_MAGIC_3;
    put_le16(buf + 8u + 0u, 3u);
    put_le16(buf + 8u + 2u, 0u);
    put_le16(buf + 8u + 4u, 24u);
    put_le16(buf + 8u + 6u, 1u);
    memcpy(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE, id, id_len);
    put_le32(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE + 16u, addr);
    put_le16(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE + 20u,
             (uint16_t)aux_len);
    put_le16(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE + 22u, 0u);
    if (aux_len != 0u) {
        memcpy(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE +
                   SM8150_RPMH_CMD_DB_ENTRY_HDR_SIZE,
               aux, aux_len);
    }
    return total;
}

static int clock_mmio_read(void *ctx, uint32_t address, uint32_t *value)
{
    (void)ctx;
    (void)address;
    *value = 0u;
    return 0;
}

static int clock_mmio_write(void *ctx, uint32_t address, uint32_t value)
{
    struct clock_mock *m = (struct clock_mock *)ctx;

    if (m->fail_writes &&
        (m->fail_write_address == UINT32_MAX ||
         m->fail_write_address == address)) {
        return 1;
    }
    if (m->write_count < MAX_CLOCK_WRITES) {
        m->writes[m->write_count].address = address;
        m->writes[m->write_count].value = value;
        m->write_count++;
    }
    return 0;
}

static int clock_delay(void *ctx, uint32_t microseconds)
{
    (void)ctx;
    (void)microseconds;
    return 0;
}

static int clock_rpmh_send(void *ctx, enum sm8150_rpmh_state state,
                           const struct sm8150_rpmh_cmd *cmds, size_t count,
                           bool wait_for_completion)
{
    struct clock_mock *m = (struct clock_mock *)ctx;

    (void)state;
    (void)cmds;
    (void)count;
    (void)wait_for_completion;
    m->rpmh_sends++;
    return m->fail_rpmh ? 1 : 0;
}

static int setup_clock_backend(void)
{
    static const uint8_t cxo_aux[4] = { 0x40u, 0x42u, 0x0fu, 0x00u };
    size_t size;

    memset(&clock_mock, 0, sizeof(clock_mock));
    memset(&clock_backend, 0, sizeof(clock_backend));
    size = build_cmd_db(clock_cmd_db, sizeof(clock_cmd_db), "xo.lvl",
                        0x00031234u, cxo_aux, sizeof(cxo_aux));
    if (size == 0u) {
        return 0;
    }
    clock_backend.ctx = &clock_mock;
    clock_backend.mmio_read32 = clock_mmio_read;
    clock_backend.mmio_write32 = clock_mmio_write;
    clock_backend.delay_us = clock_delay;
    clock_backend.rpmh_send = clock_rpmh_send;
    clock_backend.cmd_db = clock_cmd_db;
    clock_backend.cmd_db_size = size;
    return sm8150_clock_rpmh_init(&clock_backend) == SM8150_CLOCK_RPMH_OK;
}

static void test_board_facts(void)
{
    const struct sm8150_ufs_geometry *geometry = sm8150_ufs_board_geometry();
    const struct sm8150_ufs_controller_config *config =
        sm8150_ufs_controller_config();

    check(geometry != NULL, "board geometry accessor must not return NULL");
    check(config != NULL, "controller config accessor must not return NULL");
    if (geometry != NULL) {
        check(geometry->boot_size_bytes == 0x8000000ull,
              "boot size must match board.toml [storage].boot_size_bytes");
        check(geometry->root_lba_start == 507904ull,
              "root LBA start must match board.toml");
        check(geometry->root_lba_end == 123365370ull,
              "root LBA end must match board.toml");
        check(geometry->root_size_bytes == 0x752A7FB000ull,
              "root size must match board.toml");
        check(geometry->sector_size == 4096u,
              "sector size must be 4096 from board.toml");
        check(geometry->root_partition != NULL &&
                  strcmp(geometry->root_partition, "userdata") == 0,
              "root partition must be userdata");
        check(geometry->root_fs != NULL &&
                  strcmp(geometry->root_fs, "hfsplus") == 0,
              "root fs constraint must be hfsplus (XNU HFS+ reuse)");
        check(sm8150_ufs_validate_geometry(geometry) == SM8150_UFS_OK,
              "board geometry must validate");
    }
    if (config != NULL) {
        check(config->base == SM8150_UFS_CONTROLLER_BASE &&
                  config->base == 0x1d84000u,
              "UFS controller base must match sm8150.dtsi ufshc reg");
        check(config->size == SM8150_UFS_CONTROLLER_SIZE &&
                  config->size == 0x2500u,
              "UFS controller size must match sm8150.dtsi ufshc reg");
        check(config->phy_base == SM8150_UFS_PHY_BASE &&
                  config->phy_base == 0x1d87000u,
              "UFS PHY base must match sm8150.dtsi phy reg");
        check(config->phy_size == SM8150_UFS_PHY_SIZE &&
                  config->phy_size == 0x1000u,
              "UFS PHY size must match sm8150.dtsi phy reg");
        check(config->lanes_per_direction == 2u &&
                  config->lanes_per_direction ==
                      SM8150_UFS_LANES_PER_DIRECTION,
              "UFS lanes-per-direction must be 2 from sm8150.dtsi");
        check(config->reset_name != NULL &&
                  strcmp(config->reset_name, "GCC_UFS_PHY_BCR") == 0,
              "UFS reset name must match sm8150.dtsi reset-names");
        check(sm8150_ufs_validate_controller_config(config) == SM8150_UFS_OK,
              "board controller config must validate");
    }
    check(SM8150_UFS_READ_ONLY == 1u,
          "read-only lock constant must stay enabled");
    check(SM8150_UFS_LOGICAL_BLOCK_SIZE == 512u,
          "byte I/O alignment must match XNU DEV_BSIZE=512");
    check(strcmp(SM8150_UFS_WRITE_WHITELIST_PARTITION, "userdata") == 0,
          "write whitelist must name only userdata");
}

static void test_geometry_validation(void)
{
    struct sm8150_ufs_geometry geometry;

    check(sm8150_ufs_validate_geometry(NULL) == SM8150_UFS_ERR_INVALID_ARGUMENT,
          "NULL geometry must be rejected");
    geometry = *sm8150_ufs_board_geometry();

    geometry.root_partition = "boot";
    check(sm8150_ufs_validate_geometry(&geometry) ==
              SM8150_UFS_ERR_INVALID_PARTITION,
          "geometry with wrong root partition must be rejected");
    geometry = *sm8150_ufs_board_geometry();
    geometry.root_partition = "";
    check(sm8150_ufs_validate_geometry(&geometry) ==
              SM8150_UFS_ERR_INVALID_PARTITION,
          "geometry with empty root partition must be rejected");
    geometry = *sm8150_ufs_board_geometry();
    geometry.root_partition = NULL;
    check(sm8150_ufs_validate_geometry(&geometry) ==
              SM8150_UFS_ERR_INVALID_PARTITION,
          "geometry with NULL root partition must be rejected");

    geometry = *sm8150_ufs_board_geometry();
    geometry.root_fs = "ext4";
    check(sm8150_ufs_validate_geometry(&geometry) == SM8150_UFS_ERR_ROOT_FS,
          "non-HFS+ root_fs ext4 must be rejected by root_fs constraint");
    geometry = *sm8150_ufs_board_geometry();
    geometry.root_fs = "apfs";
    check(sm8150_ufs_validate_geometry(&geometry) == SM8150_UFS_ERR_ROOT_FS,
          "non-HFS+ root_fs apfs must be rejected by root_fs constraint");
    geometry = *sm8150_ufs_board_geometry();
    geometry.root_fs = "";
    check(sm8150_ufs_validate_geometry(&geometry) == SM8150_UFS_ERR_ROOT_FS,
          "empty root_fs must be rejected");
    geometry = *sm8150_ufs_board_geometry();
    geometry.root_fs = NULL;
    check(sm8150_ufs_validate_geometry(&geometry) == SM8150_UFS_ERR_ROOT_FS,
          "NULL root_fs must be rejected");

    {
        static const uint32_t bad_sector_sizes[] = { 0u, 3000u, 512u, 8192u, 4095u };
        size_t index;
        for (index = 0u;
             index < sizeof(bad_sector_sizes) / sizeof(bad_sector_sizes[0]);
             index++) {
            geometry = *sm8150_ufs_board_geometry();
            geometry.sector_size = bad_sector_sizes[index];
            check(sm8150_ufs_validate_geometry(&geometry) ==
                      SM8150_UFS_ERR_INVALID_BLOCK_SIZE,
                  "invalid/unsupported block size must be rejected");
        }
    }

    geometry = *sm8150_ufs_board_geometry();
    geometry.boot_size_bytes = 0u;
    check(sm8150_ufs_validate_geometry(&geometry) ==
              SM8150_UFS_ERR_INVALID_GEOMETRY,
          "zero boot size must be rejected");

    geometry = *sm8150_ufs_board_geometry();
    geometry.root_lba_end = geometry.root_lba_start - 1u;
    check(sm8150_ufs_validate_geometry(&geometry) ==
              SM8150_UFS_ERR_INVALID_GEOMETRY,
          "reversed root LBA range must be rejected");

    geometry = *sm8150_ufs_board_geometry();
    geometry.root_size_bytes -= SM8150_UFS_SECTOR_SIZE;
    check(sm8150_ufs_validate_geometry(&geometry) ==
              SM8150_UFS_ERR_INVALID_GEOMETRY,
          "root size not matching LBA span must be rejected");

    geometry = *sm8150_ufs_board_geometry();
    geometry.root_size_bytes = 0u;
    check(sm8150_ufs_validate_geometry(&geometry) ==
              SM8150_UFS_ERR_INVALID_GEOMETRY,
          "zero root size must be rejected");

    geometry = *sm8150_ufs_board_geometry();
    geometry.root_lba_start = 0u;
    geometry.root_lba_end = UINT64_MAX / SM8150_UFS_SECTOR_SIZE;
    geometry.root_size_bytes = 0x1000u;
    check(sm8150_ufs_validate_geometry(&geometry) ==
              SM8150_UFS_ERR_INVALID_GEOMETRY,
          "LBA span multiplication overflow must be rejected");

    geometry = *sm8150_ufs_board_geometry();
    geometry.root_lba_start = 0u;
    geometry.root_lba_end = 0u;
    geometry.root_size_bytes = SM8150_UFS_SECTOR_SIZE;
    geometry.boot_size_bytes = SM8150_UFS_SECTOR_SIZE;
    check(sm8150_ufs_validate_geometry(&geometry) == SM8150_UFS_OK,
          "valid custom geometry with supported sector size must pass");
}

static void test_controller_config_validation(void)
{
    struct sm8150_ufs_controller_config config;
    const struct sm8150_ufs_controller_config *board =
        sm8150_ufs_controller_config();

    check(sm8150_ufs_validate_controller_config(NULL) ==
              SM8150_UFS_ERR_INVALID_ARGUMENT,
          "NULL controller config must be rejected");
    if (board == NULL) {
        return;
    }
    config = *board;
    config.base = 0u;
    check(sm8150_ufs_validate_controller_config(&config) ==
              SM8150_UFS_ERR_INVALID_CONFIG,
          "zero controller base must be rejected");
    config = *board;
    config.size = 0u;
    check(sm8150_ufs_validate_controller_config(&config) ==
              SM8150_UFS_ERR_INVALID_CONFIG,
          "zero controller size must be rejected");
    config = *board;
    config.phy_base = 0u;
    check(sm8150_ufs_validate_controller_config(&config) ==
              SM8150_UFS_ERR_INVALID_CONFIG,
          "zero PHY base must be rejected");
    config = *board;
    config.phy_size = 0u;
    check(sm8150_ufs_validate_controller_config(&config) ==
              SM8150_UFS_ERR_INVALID_CONFIG,
          "zero PHY size must be rejected");
    config = *board;
    config.lanes_per_direction = 0u;
    check(sm8150_ufs_validate_controller_config(&config) ==
              SM8150_UFS_ERR_INVALID_CONFIG,
          "zero lanes-per-direction must be rejected");
    config = *board;
    config.reset_name = "";
    check(sm8150_ufs_validate_controller_config(&config) ==
              SM8150_UFS_ERR_INVALID_CONFIG,
          "empty reset name must be rejected");
    config = *board;
    config.reset_name = NULL;
    check(sm8150_ufs_validate_controller_config(&config) ==
              SM8150_UFS_ERR_INVALID_CONFIG,
          "NULL reset name must be rejected");
    config = *board;
    config.base = 0xfffff000u;
    config.size = 0x2000u;
    check(sm8150_ufs_validate_controller_config(&config) ==
              SM8150_UFS_ERR_INVALID_CONFIG,
          "controller window wrapping past 32-bit must be rejected");
    config = *board;
    config.phy_base = 0xfffff800u;
    config.phy_size = 0x1000u;
    check(sm8150_ufs_validate_controller_config(&config) ==
              SM8150_UFS_ERR_INVALID_CONFIG,
          "PHY window wrapping past 32-bit must be rejected");
    config = *board;
    config.base = 0xfffff000u;
    config.size = 0x1000u;
    check(sm8150_ufs_validate_controller_config(&config) == SM8150_UFS_OK,
          "controller window ending exactly at UINT32_MAX must be accepted");
}

static void test_partition_lookup(void)
{
    struct sm8150_ufs_partition partition;
    struct sm8150_ufs_partition sentinel;

    memset(&partition, 0, sizeof(partition));
    check(sm8150_ufs_get_partition(SM8150_UFS_PARTITION_BOOT, &partition) ==
              SM8150_UFS_OK,
          "boot partition lookup must succeed");
    check(partition.id == SM8150_UFS_PARTITION_BOOT &&
              partition.name != NULL &&
              strcmp(partition.name, "boot") == 0 &&
              partition.size_bytes == SM8150_UFS_BOOT_SIZE_BYTES &&
              partition.sector_size == SM8150_UFS_SECTOR_SIZE &&
              !partition.addressable && partition.read_only,
          "boot partition descriptor must carry size-only read-only facts");

    memset(&partition, 0, sizeof(partition));
    check(sm8150_ufs_get_partition(SM8150_UFS_PARTITION_ROOT, &partition) ==
              SM8150_UFS_OK,
          "root partition lookup must succeed");
    check(partition.id == SM8150_UFS_PARTITION_ROOT &&
              partition.name != NULL &&
              strcmp(partition.name, "userdata") == 0 &&
              partition.lba_start == SM8150_UFS_ROOT_LBA_START &&
              partition.lba_end == SM8150_UFS_ROOT_LBA_END &&
              partition.size_bytes == SM8150_UFS_ROOT_SIZE_BYTES &&
              partition.sector_size == SM8150_UFS_SECTOR_SIZE &&
              partition.addressable && partition.read_only,
          "root partition descriptor must carry userdata LBA facts");

    memset(&sentinel, 0xa5, sizeof(sentinel));
    partition = sentinel;
    check(sm8150_ufs_get_partition(SM8150_UFS_PARTITION_COUNT, &partition) ==
              SM8150_UFS_ERR_INVALID_PARTITION,
          "partition id == COUNT must be rejected");
    check(memcmp(&partition, &sentinel, sizeof(partition)) == 0,
          "rejected partition lookup must not modify output");
    check(sm8150_ufs_get_partition((enum sm8150_ufs_partition_id)99u,
                                   &partition) ==
              SM8150_UFS_ERR_INVALID_PARTITION,
          "unknown partition id must be rejected");
    check(sm8150_ufs_get_partition(SM8150_UFS_PARTITION_ROOT, NULL) ==
              SM8150_UFS_ERR_INVALID_ARGUMENT,
          "NULL partition output must be rejected");
}

static void test_read_descriptors(void)
{
    struct sm8150_ufs_partition root;
    struct sm8150_ufs_partition boot;
    struct sm8150_ufs_partition bad;
    struct sm8150_ufs_read_descriptor descriptor;
    uint8_t buffer[MAX_TEST_BUFFER];

    check(sm8150_ufs_get_partition(SM8150_UFS_PARTITION_ROOT, &root) ==
              SM8150_UFS_OK,
          "root partition lookup for descriptor tests must succeed");
    check(sm8150_ufs_get_partition(SM8150_UFS_PARTITION_BOOT, &boot) ==
              SM8150_UFS_OK,
          "boot partition lookup for descriptor tests must succeed");

    memset(buffer, 0, sizeof(buffer));
    descriptor.lba = SM8150_UFS_ROOT_LBA_START;
    descriptor.sector_count = 1u;
    descriptor.buffer = buffer;
    descriptor.buffer_size = SM8150_UFS_SECTOR_SIZE;
    check(sm8150_ufs_validate_read_descriptor(&root, &descriptor) ==
              SM8150_UFS_OK,
          "read descriptor at first root LBA must validate");
    descriptor.lba = SM8150_UFS_ROOT_LBA_END - 1u;
    descriptor.sector_count = 2u;
    descriptor.buffer_size = sizeof(buffer);
    check(sm8150_ufs_validate_read_descriptor(&root, &descriptor) ==
              SM8150_UFS_OK,
          "read descriptor ending at root_lba_end must validate");
    descriptor.lba = SM8150_UFS_ROOT_LBA_END;
    descriptor.sector_count = 1u;
    descriptor.buffer_size = SM8150_UFS_SECTOR_SIZE;
    check(sm8150_ufs_validate_read_descriptor(&root, &descriptor) ==
              SM8150_UFS_OK,
          "single-sector read at root_lba_end must validate");

    descriptor = (struct sm8150_ufs_read_descriptor){
        SM8150_UFS_ROOT_LBA_START - 1u, 1u, buffer, SM8150_UFS_SECTOR_SIZE,
    };
    check(sm8150_ufs_validate_read_descriptor(&root, &descriptor) ==
              SM8150_UFS_ERR_OUT_OF_RANGE,
          "LBA below root_lba_start must be rejected");
    descriptor.lba = SM8150_UFS_ROOT_LBA_END + 1u;
    check(sm8150_ufs_validate_read_descriptor(&root, &descriptor) ==
              SM8150_UFS_ERR_OUT_OF_RANGE,
          "LBA above root_lba_end must be rejected");
    descriptor.lba = UINT64_MAX;
    check(sm8150_ufs_validate_read_descriptor(&root, &descriptor) ==
              SM8150_UFS_ERR_OUT_OF_RANGE,
          "UINT64_MAX LBA must be rejected");
    descriptor.lba = SM8150_UFS_ROOT_LBA_END;
    descriptor.sector_count = 2u;
    descriptor.buffer_size = sizeof(buffer);
    check(sm8150_ufs_validate_read_descriptor(&root, &descriptor) ==
              SM8150_UFS_ERR_OUT_OF_RANGE,
          "read crossing root_lba_end must be rejected");
    descriptor.lba = SM8150_UFS_ROOT_LBA_START;
    descriptor.sector_count = UINT32_MAX;
    check(sm8150_ufs_validate_read_descriptor(&root, &descriptor) ==
              SM8150_UFS_ERR_OUT_OF_RANGE,
          "sector count exceeding root partition must be rejected");

    descriptor = (struct sm8150_ufs_read_descriptor){
        SM8150_UFS_ROOT_LBA_START, 0u, buffer, SM8150_UFS_SECTOR_SIZE,
    };
    check(sm8150_ufs_validate_read_descriptor(&root, &descriptor) ==
              SM8150_UFS_ERR_INVALID_ARGUMENT,
          "zero sector count must be rejected");
    descriptor.sector_count = 1u;
    descriptor.buffer = NULL;
    check(sm8150_ufs_validate_read_descriptor(&root, &descriptor) ==
              SM8150_UFS_ERR_INVALID_ARGUMENT,
          "NULL read buffer must be rejected");
    descriptor.buffer = buffer;
    descriptor.buffer_size = SM8150_UFS_SECTOR_SIZE - 1u;
    check(sm8150_ufs_validate_read_descriptor(&root, &descriptor) ==
              SM8150_UFS_ERR_BUFFER_TOO_SMALL,
          "buffer smaller than sector size must be rejected");
    descriptor.buffer_size = 0u;
    check(sm8150_ufs_validate_read_descriptor(&root, &descriptor) ==
              SM8150_UFS_ERR_BUFFER_TOO_SMALL,
          "zero buffer size must be rejected");
    descriptor.buffer_size = sizeof(buffer);
    check(sm8150_ufs_validate_read_descriptor(&root, &descriptor) ==
              SM8150_UFS_OK,
          "larger buffer must be accepted");

    check(sm8150_ufs_validate_read_descriptor(NULL, &descriptor) ==
              SM8150_UFS_ERR_INVALID_ARGUMENT,
          "NULL partition descriptor must be rejected");
    check(sm8150_ufs_validate_read_descriptor(&root, NULL) ==
              SM8150_UFS_ERR_INVALID_ARGUMENT,
          "NULL read descriptor must be rejected");
    check(sm8150_ufs_validate_read_descriptor(&boot, &descriptor) ==
              SM8150_UFS_ERR_NOT_SUPPORTED,
          "boot partition without LBA range must not be addressable");

    bad = root;
    bad.id = (enum sm8150_ufs_partition_id)7u;
    check(sm8150_ufs_validate_read_descriptor(&bad, &descriptor) ==
              SM8150_UFS_ERR_INVALID_PARTITION,
          "partition descriptor with invalid id must be rejected");
    bad = root;
    bad.name = NULL;
    check(sm8150_ufs_validate_read_descriptor(&bad, &descriptor) ==
              SM8150_UFS_ERR_INVALID_PARTITION,
          "partition descriptor with NULL name must be rejected");
    bad = root;
    bad.sector_size = 512u;
    check(sm8150_ufs_validate_read_descriptor(&bad, &descriptor) ==
              SM8150_UFS_ERR_INVALID_BLOCK_SIZE,
          "partition descriptor with wrong block size must be rejected");
    bad = root;
    bad.lba_end = bad.lba_start - 1u;
    check(sm8150_ufs_validate_read_descriptor(&bad, &descriptor) ==
              SM8150_UFS_ERR_INVALID_GEOMETRY,
          "partition descriptor with reversed LBA range must be rejected");
    bad = root;
    bad.size_bytes -= SM8150_UFS_SECTOR_SIZE;
    check(sm8150_ufs_validate_read_descriptor(&bad, &descriptor) ==
              SM8150_UFS_ERR_INVALID_GEOMETRY,
          "partition descriptor with mismatched size must be rejected");
    bad = root;
    bad.addressable = false;
    check(sm8150_ufs_validate_read_descriptor(&bad, &descriptor) ==
              SM8150_UFS_ERR_NOT_SUPPORTED,
          "non-addressable partition descriptor must be rejected");
}

static void test_init_read_and_write_protection(void)
{
    uint8_t buffer[SM8150_UFS_SECTOR_SIZE];
    uint8_t small[16];
    struct sm8150_ufs_backend bad;
    enum sm8150_ufs_status status;

    sm8150_ufs_deinit();
    memset(buffer, 0, sizeof(buffer));
    check(sm8150_ufs_read_root_sectors(SM8150_UFS_ROOT_LBA_START, 1u,
                                       buffer, sizeof(buffer)) ==
              SM8150_UFS_ERR_NOT_INITIALIZED,
          "read before init must fail");
    check(sm8150_ufs_mount_root_read_only() == SM8150_UFS_ERR_NOT_INITIALIZED,
          "mount before init must fail");
    check(sm8150_ufs_write_partition(SM8150_UFS_PARTITION_ROOT,
                                     SM8150_UFS_ROOT_LBA_START, 1u, buffer,
                                     sizeof(buffer)) ==
              SM8150_UFS_ERR_WRITE_PROTECTED,
          "write before init must still be rejected read-only");

    check(sm8150_ufs_init(NULL) == SM8150_UFS_ERR_INVALID_ARGUMENT,
          "NULL backend must be rejected");

    setup_ufs_backend();
    bad = backend;
    bad.controller_init = NULL;
    check(sm8150_ufs_init(&bad) == SM8150_UFS_ERR_INVALID_ARGUMENT &&
              mock.controller_calls == 0,
          "missing controller_init must be rejected before backend call");
    setup_ufs_backend();
    bad = backend;
    bad.read_sectors = NULL;
    check(sm8150_ufs_init(&bad) == SM8150_UFS_ERR_INVALID_ARGUMENT &&
              mock.controller_calls == 0,
          "missing read_sectors must be rejected before backend call");
    setup_ufs_backend();
    bad = backend;
    bad.mount_hfsplus_root = NULL;
    check(sm8150_ufs_init(&bad) == SM8150_UFS_ERR_INVALID_ARGUMENT &&
              mock.controller_calls == 0,
          "missing mount_hfsplus_root must be rejected before backend call");

    setup_ufs_backend();
    mock.controller_result = 1;
    check(sm8150_ufs_init(&backend) == SM8150_UFS_ERR_CONTROLLER,
          "controller_init failure must propagate as CONTROLLER");
    check(mock.controller_calls == 1,
          "controller_init failure must not be retried");
    check(sm8150_ufs_read_root_sectors(SM8150_UFS_ROOT_LBA_START, 1u,
                                       buffer, sizeof(buffer)) ==
              SM8150_UFS_ERR_NOT_INITIALIZED,
          "failed init must leave module uninitialized");
    check(mock.read_calls == 0 && mock.mount_calls == 0,
          "failed init must not call read/mount backend");

    setup_ufs_backend();
    status = sm8150_ufs_init(&backend);
    check(status == SM8150_UFS_OK, "valid backend init must succeed");
    check(mock.controller_calls == 1,
          "init must call controller_init exactly once");
    check(mock.controller_config_seen == sm8150_ufs_controller_config(),
          "init must pass the validated board controller config");
    check(mock.read_calls == 0 && mock.mount_calls == 0,
          "init must not read or mount");

    memset(buffer, 0, sizeof(buffer));
    check(sm8150_ufs_read_root_sectors(SM8150_UFS_ROOT_LBA_START, 1u,
                                       buffer, sizeof(buffer)) ==
              SM8150_UFS_OK,
          "valid root read must succeed");
    check(mock.read_calls == 1 &&
              mock.last_read_lba == SM8150_UFS_ROOT_LBA_START &&
              mock.last_read_sector_count == 1u &&
              mock.last_read_buffer == buffer &&
              mock.last_read_buffer_size == sizeof(buffer),
          "root read must pass exact LBA/count/buffer to backend");
    check(buffer[0] == 0x5au && buffer[SM8150_UFS_SECTOR_SIZE - 1u] == 0x5au,
          "root read must preserve backend data");

    memset(small, 0x11, sizeof(small));
    check(sm8150_ufs_read_root_sectors(SM8150_UFS_ROOT_LBA_START, 1u,
                                       small, sizeof(small)) ==
              SM8150_UFS_ERR_BUFFER_TOO_SMALL &&
              mock.read_calls == 1,
          "too-small buffer must be rejected before backend call");
    check(small[0] == 0x11,
          "rejected read must not modify caller buffer");
    check(sm8150_ufs_read_root_sectors(SM8150_UFS_ROOT_LBA_END + 1u, 1u,
                                       buffer, sizeof(buffer)) ==
              SM8150_UFS_ERR_OUT_OF_RANGE &&
              mock.read_calls == 1,
          "out-of-range read must be rejected before backend call");
    check(sm8150_ufs_read_root_sectors(SM8150_UFS_ROOT_LBA_END, 2u,
                                       buffer, sizeof(buffer)) ==
              SM8150_UFS_ERR_OUT_OF_RANGE &&
              mock.read_calls == 1,
          "cross-boundary read must be rejected before backend call");
    check(sm8150_ufs_read_partition(SM8150_UFS_PARTITION_BOOT, 0u, 1u,
                                    buffer, sizeof(buffer)) ==
              SM8150_UFS_ERR_NOT_SUPPORTED &&
              mock.read_calls == 1,
          "boot partition read must be rejected without LBA mapping");
    check(sm8150_ufs_read_partition((enum sm8150_ufs_partition_id)5u,
                                    SM8150_UFS_ROOT_LBA_START, 1u, buffer,
                                    sizeof(buffer)) ==
              SM8150_UFS_ERR_INVALID_PARTITION &&
              mock.read_calls == 1,
          "unknown partition read must be rejected before backend call");

    mock.read_result = 1;
    check(sm8150_ufs_read_root_sectors(SM8150_UFS_ROOT_LBA_START, 1u,
                                       buffer, sizeof(buffer)) ==
              SM8150_UFS_ERR_TRANSPORT,
          "read backend failure must propagate as TRANSPORT");
    check(mock.read_calls == 2,
          "read backend failure must not be retried");
    mock.read_result = 0;

    check(sm8150_ufs_write_partition(SM8150_UFS_PARTITION_ROOT,
                                     SM8150_UFS_ROOT_LBA_START, 1u, buffer,
                                     sizeof(buffer)) ==
              SM8150_UFS_ERR_WRITE_PROTECTED,
          "root write must always be rejected read-only");
    check(sm8150_ufs_write_partition(SM8150_UFS_PARTITION_BOOT, 0u, 1u,
                                     buffer, sizeof(buffer)) ==
              SM8150_UFS_ERR_WRITE_PROTECTED,
          "boot write must always be rejected read-only");
    check(sm8150_ufs_write_partition((enum sm8150_ufs_partition_id)9u,
                                     UINT64_MAX, UINT32_MAX, NULL, 0u) ==
              SM8150_UFS_ERR_WRITE_PROTECTED,
          "write protection must reject regardless of partition/args");
    check(mock.read_calls == 2 && mock.mount_calls == 0,
          "write rejection must not touch backend state");

    sm8150_ufs_deinit();
    check(sm8150_ufs_read_root_sectors(SM8150_UFS_ROOT_LBA_START, 1u,
                                       buffer, sizeof(buffer)) ==
              SM8150_UFS_ERR_NOT_INITIALIZED,
          "read after deinit must fail");
    check(sm8150_ufs_mount_root_read_only() == SM8150_UFS_ERR_NOT_INITIALIZED,
          "mount after deinit must fail");
}

static void test_mount_root_read_only(void)
{
    sm8150_ufs_deinit();
    setup_ufs_backend();
    check(sm8150_ufs_init(&backend) == SM8150_UFS_OK,
          "mount test init must succeed");

    mock.mount_result = 0;
    check(sm8150_ufs_mount_root_read_only() == SM8150_UFS_OK,
          "root HFS+ read-only mount callback success must propagate");
    check(mock.mount_calls == 1,
          "root mount must call HFS+ mount callback exactly once");
    check(mock.last_mount.partition_name != NULL &&
              strcmp(mock.last_mount.partition_name, "userdata") == 0,
          "root mount request must target userdata");
    check(mock.last_mount.fs_type != NULL &&
              strcmp(mock.last_mount.fs_type, "hfsplus") == 0,
          "root mount request must use hfsplus (XNU HFS+)");
    check(mock.last_mount.lba_start == SM8150_UFS_ROOT_LBA_START &&
              mock.last_mount.lba_end == SM8150_UFS_ROOT_LBA_END &&
              mock.last_mount.sector_size == SM8150_UFS_SECTOR_SIZE &&
              mock.last_mount.size_bytes == SM8150_UFS_ROOT_SIZE_BYTES,
          "root mount request must carry board.toml root geometry");
    check(mock.last_mount.read_only,
          "root mount request must enforce read_only");
    check(mock.read_calls == 0,
          "mounting root must not copy data through custom parsing");

    mock.mount_result = 1;
    check(sm8150_ufs_mount_root_read_only() == SM8150_UFS_ERR_MOUNT,
          "HFS+ mount callback failure must propagate as MOUNT");
    check(mock.mount_calls == 2,
          "mount failure must not be retried");
    sm8150_ufs_deinit();
}

static void test_prepare_clocks(void)
{
    size_t index;
    const uint32_t expected_addresses[8] = {
        SM8150_CLOCK_GCC_BASE + 0x77010u,
        SM8150_CLOCK_GCC_BASE + 0x770c0u,
        SM8150_CLOCK_GCC_BASE + 0x77014u,
        SM8150_CLOCK_GCC_BASE + 0x77058u,
        SM8150_CLOCK_GCC_BASE + 0x77018u,
        SM8150_CLOCK_GCC_BASE + 0x7701cu,
        SM8150_CLOCK_GCC_BASE + 0x770acu,
        SM8150_CLOCK_GCC_BASE + 0x7705cu,
    };

    sm8150_clock_rpmh_deinit();
    check(sm8150_ufs_prepare_clocks() == SM8150_UFS_ERR_CLOCK,
          "prepare_clocks without clock backend must fail as CLOCK");

    check(setup_clock_backend(), "clock mock backend init must succeed");
    memset(&clock_mock, 0, sizeof(clock_mock));
    check(sm8150_ufs_prepare_clocks() == SM8150_UFS_OK,
          "prepare_clocks must succeed with initialized clock backend");
    check(clock_mock.write_count == 8u,
          "prepare_clocks must enable the 8 GCC UFS branch clocks");
    check(clock_mock.rpmh_sends == 3,
          "prepare_clocks must vote RPMH CXO for sleep/wake/active states");
    for (index = 0u; index < 8u; index++) {
        check(clock_mock.writes[index].address == expected_addresses[index] &&
                  clock_mock.writes[index].value == 1u,
              "UFS clock enable order/mask must match DT clock-names order");
    }

    check(setup_clock_backend(), "clock mock re-init must succeed");
    clock_mock.fail_writes = true;
    clock_mock.fail_write_address = SM8150_CLOCK_GCC_BASE + 0x77058u;
    check(sm8150_ufs_prepare_clocks() == SM8150_UFS_ERR_CLOCK,
          "clock failure must propagate as CLOCK");
    check(clock_mock.write_count == 3u,
          "clock failure must stop before enabling later UFS clocks");
    check(clock_mock.rpmh_sends == 0,
          "clock failure before ref_clk must not vote CXO");
    sm8150_clock_rpmh_deinit();
}

static void test_write_whitelist_and_descriptors(void)
{
    struct sm8150_ufs_partition root;
    struct sm8150_ufs_partition boot;
    struct sm8150_ufs_partition bad;
    struct sm8150_ufs_write_descriptor descriptor;
    struct sm8150_ufs_backend limited;
    static uint8_t buffer[MAX_TEST_BUFFER];

    sm8150_ufs_deinit();
    check(sm8150_ufs_unlock_root_writes() == SM8150_UFS_ERR_NOT_INITIALIZED,
          "write unlock before init must fail as NOT_INITIALIZED");
    check(sm8150_ufs_flush() == SM8150_UFS_ERR_NOT_INITIALIZED,
          "flush before init must fail as NOT_INITIALIZED");
    check(sm8150_ufs_mount_root_read_write() ==
              SM8150_UFS_ERR_NOT_INITIALIZED,
          "read-write mount before init must fail");

    setup_ufs_backend();
    check(sm8150_ufs_init(&backend) == SM8150_UFS_OK,
          "init for write tests must succeed");
    check(sm8150_ufs_unlock_root_writes() == SM8150_UFS_OK,
          "unlock with write/flush callbacks must succeed");
    check(sm8150_ufs_get_partition(SM8150_UFS_PARTITION_ROOT, &root) ==
              SM8150_UFS_OK,
          "root partition lookup after unlock must succeed");
    check(sm8150_ufs_get_partition(SM8150_UFS_PARTITION_BOOT, &boot) ==
              SM8150_UFS_OK,
          "boot partition lookup for write tests must succeed");
    check(!root.read_only,
          "unlocked root partition descriptor must report writable");
    check(boot.read_only,
          "boot partition descriptor must remain read-only");

    memset(buffer, 0x33, sizeof(buffer));
    descriptor = (struct sm8150_ufs_write_descriptor){
        SM8150_UFS_ROOT_LBA_START, 1u, buffer, SM8150_UFS_SECTOR_SIZE,
    };
    check(sm8150_ufs_validate_write_descriptor(&root, &descriptor) ==
              SM8150_UFS_OK,
          "valid root write descriptor must validate");
    descriptor.lba = SM8150_UFS_ROOT_LBA_END - 1u;
    descriptor.sector_count = 2u;
    descriptor.buffer_size = sizeof(buffer);
    check(sm8150_ufs_validate_write_descriptor(&root, &descriptor) ==
              SM8150_UFS_OK,
          "root write ending at root_lba_end must validate");
    descriptor.lba = SM8150_UFS_ROOT_LBA_START - 1u;
    descriptor.sector_count = 1u;
    descriptor.buffer_size = SM8150_UFS_SECTOR_SIZE;
    check(sm8150_ufs_validate_write_descriptor(&root, &descriptor) ==
              SM8150_UFS_ERR_OUT_OF_RANGE,
          "write below root_lba_start must be rejected");
    descriptor.lba = SM8150_UFS_ROOT_LBA_END + 1u;
    check(sm8150_ufs_validate_write_descriptor(&root, &descriptor) ==
              SM8150_UFS_ERR_OUT_OF_RANGE,
          "write above root_lba_end must be rejected");
    descriptor.lba = SM8150_UFS_ROOT_LBA_END;
    descriptor.sector_count = 2u;
    descriptor.buffer_size = sizeof(buffer);
    check(sm8150_ufs_validate_write_descriptor(&root, &descriptor) ==
              SM8150_UFS_ERR_OUT_OF_RANGE,
          "write crossing root_lba_end must be rejected");
    descriptor.lba = SM8150_UFS_ROOT_LBA_START;
    descriptor.sector_count = 0u;
    check(sm8150_ufs_validate_write_descriptor(&root, &descriptor) ==
              SM8150_UFS_ERR_INVALID_ARGUMENT,
          "zero-sector write must be rejected");
    descriptor.sector_count = 1u;
    descriptor.buffer = NULL;
    check(sm8150_ufs_validate_write_descriptor(&root, &descriptor) ==
              SM8150_UFS_ERR_INVALID_ARGUMENT,
          "NULL write buffer must be rejected");
    descriptor.buffer = buffer;
    descriptor.buffer_size = SM8150_UFS_SECTOR_SIZE - 1u;
    check(sm8150_ufs_validate_write_descriptor(&root, &descriptor) ==
              SM8150_UFS_ERR_BUFFER_TOO_SMALL,
          "too-small write buffer must be rejected");
    check(sm8150_ufs_validate_write_descriptor(NULL, &descriptor) ==
              SM8150_UFS_ERR_INVALID_ARGUMENT,
          "NULL write partition must be rejected");
    check(sm8150_ufs_validate_write_descriptor(&root, NULL) ==
              SM8150_UFS_ERR_INVALID_ARGUMENT,
          "NULL write descriptor must be rejected");
    check(sm8150_ufs_validate_write_descriptor(&boot, &descriptor) ==
              SM8150_UFS_ERR_WRITE_PROTECTED,
          "boot partition write descriptor must be rejected");

    bad = root;
    bad.name = "system";
    check(sm8150_ufs_validate_write_descriptor(&bad, &descriptor) ==
              SM8150_UFS_ERR_WRITE_PROTECTED,
          "non-whitelisted partition name must be rejected");
    bad = root;
    bad.id = SM8150_UFS_PARTITION_BOOT;
    check(sm8150_ufs_validate_write_descriptor(&bad, &descriptor) ==
              SM8150_UFS_ERR_WRITE_PROTECTED,
          "non-root partition id must be rejected even if name is userdata");
    bad = root;
    bad.read_only = true;
    check(sm8150_ufs_validate_write_descriptor(&bad, &descriptor) ==
              SM8150_UFS_ERR_WRITE_PROTECTED,
          "read-only partition descriptor must be rejected");
    bad = root;
    bad.addressable = false;
    check(sm8150_ufs_validate_write_descriptor(&bad, &descriptor) ==
              SM8150_UFS_ERR_WRITE_PROTECTED,
          "non-addressable partition must not be writable");
    bad = root;
    bad.sector_size = 512u;
    check(sm8150_ufs_validate_write_descriptor(&bad, &descriptor) ==
              SM8150_UFS_ERR_INVALID_BLOCK_SIZE,
          "wrong write block size must be rejected");
    bad = root;
    bad.size_bytes -= SM8150_UFS_SECTOR_SIZE;
    check(sm8150_ufs_validate_write_descriptor(&bad, &descriptor) ==
              SM8150_UFS_ERR_INVALID_GEOMETRY,
          "inconsistent write partition geometry must be rejected");

    setup_ufs_backend();
    limited = backend;
    limited.write_sectors = NULL;
    check(sm8150_ufs_init(&limited) == SM8150_UFS_OK,
          "read-only init without write callback must stay supported");
    check(sm8150_ufs_unlock_root_writes() == SM8150_UFS_ERR_NOT_SUPPORTED,
          "unlock without write callback must fail NOT_SUPPORTED");
    check(sm8150_ufs_flush() == SM8150_UFS_ERR_WRITE_PROTECTED,
          "flush after failed unlock must stay locked");
    setup_ufs_backend();
    limited = backend;
    limited.flush = NULL;
    check(sm8150_ufs_init(&limited) == SM8150_UFS_OK,
          "read-only init without flush callback must stay supported");
    check(sm8150_ufs_unlock_root_writes() == SM8150_UFS_ERR_NOT_SUPPORTED,
          "unlock without flush callback must fail NOT_SUPPORTED");
    sm8150_ufs_deinit();
}

static void test_root_write_and_flush(void)
{
    uint8_t buffer[SM8150_UFS_SECTOR_SIZE * 2u];
    uint8_t snapshot[SM8150_UFS_SECTOR_SIZE * 2u];
    struct sm8150_ufs_backend bad;

    sm8150_ufs_deinit();
    setup_ufs_backend();
    check(sm8150_ufs_init(&backend) == SM8150_UFS_OK,
          "init for write path test must succeed");
    check(sm8150_ufs_write_root_sectors(SM8150_UFS_ROOT_LBA_START, 1u,
                                        buffer, sizeof(buffer)) ==
              SM8150_UFS_ERR_WRITE_PROTECTED,
          "write must stay locked before explicit unlock");
    check(sm8150_ufs_flush() == SM8150_UFS_ERR_WRITE_PROTECTED,
          "flush must stay locked before explicit unlock");
    check(mock.write_calls == 0 && mock.flush_calls == 0,
          "locked write/flush must not call backend");
    check(sm8150_ufs_mount_root_read_write() ==
              SM8150_UFS_ERR_WRITE_PROTECTED,
          "read-write mount must be rejected while locked");

    check(sm8150_ufs_unlock_root_writes() == SM8150_UFS_OK,
          "write unlock for root path test must succeed");
    memset(buffer, 0x5a, sizeof(buffer));
    memcpy(snapshot, buffer, sizeof(buffer));
    check(sm8150_ufs_write_root_sectors(SM8150_UFS_ROOT_LBA_START, 2u,
                                        buffer, sizeof(buffer)) ==
              SM8150_UFS_OK,
          "valid root write must succeed after unlock");
    check(mock.write_calls == 1 &&
              mock.last_write_lba == SM8150_UFS_ROOT_LBA_START &&
              mock.last_write_sector_count == 2u &&
              mock.last_write_buffer == buffer &&
              mock.last_write_buffer_size == sizeof(buffer),
          "root write must pass exact LBA/count/buffer to backend");
    check(memcmp(buffer, snapshot, sizeof(buffer)) == 0,
          "successful write must not modify caller buffer");

    check(sm8150_ufs_write_partition(SM8150_UFS_PARTITION_BOOT, 0u, 1u,
                                     buffer, sizeof(buffer)) ==
              SM8150_UFS_ERR_WRITE_PROTECTED &&
              mock.write_calls == 1,
          "boot write must be rejected before backend even when unlocked");
    check(sm8150_ufs_write_partition((enum sm8150_ufs_partition_id)8u,
                                     SM8150_UFS_ROOT_LBA_START, 1u, buffer,
                                     sizeof(buffer)) ==
              SM8150_UFS_ERR_INVALID_PARTITION &&
              mock.write_calls == 1,
          "unknown partition write must be rejected before backend");
    check(sm8150_ufs_write_root_sectors(SM8150_UFS_ROOT_LBA_START - 1u, 1u,
                                        buffer, sizeof(buffer)) ==
              SM8150_UFS_ERR_OUT_OF_RANGE &&
              mock.write_calls == 1,
          "out-of-range write must be rejected before backend");
    check(sm8150_ufs_write_root_sectors(SM8150_UFS_ROOT_LBA_END, 2u,
                                        buffer, sizeof(buffer)) ==
              SM8150_UFS_ERR_OUT_OF_RANGE &&
              mock.write_calls == 1,
          "cross-boundary write must be rejected before backend");
    check(sm8150_ufs_write_root_sectors(SM8150_UFS_ROOT_LBA_START, 1u,
                                        buffer, SM8150_UFS_SECTOR_SIZE - 1u) ==
              SM8150_UFS_ERR_BUFFER_TOO_SMALL &&
              mock.write_calls == 1,
          "too-small write buffer must be rejected before backend");
    check(sm8150_ufs_write_root_sectors(UINT64_MAX, UINT32_MAX, NULL, 0u) ==
              SM8150_UFS_ERR_INVALID_ARGUMENT &&
              mock.write_calls == 1,
          "invalid write arguments must be rejected before backend");
    check(memcmp(buffer, snapshot, sizeof(buffer)) == 0,
          "rejected writes must not modify caller buffer");

    mock.write_result = 1;
    check(sm8150_ufs_write_root_sectors(SM8150_UFS_ROOT_LBA_START, 1u,
                                        buffer, sizeof(buffer)) ==
              SM8150_UFS_ERR_TRANSPORT,
          "write backend failure must propagate as TRANSPORT");
    check(mock.write_calls == 2,
          "write backend failure must not be retried");
    mock.write_result = 0;

    check(sm8150_ufs_flush() == SM8150_UFS_OK && mock.flush_calls == 1,
          "flush after unlock must call backend once");
    mock.flush_result = 1;
    check(sm8150_ufs_flush() == SM8150_UFS_ERR_FLUSH,
          "flush backend failure must propagate as FLUSH");
    check(mock.flush_calls == 2,
          "flush failure must not be retried");
    mock.flush_result = 0;

    check(sm8150_ufs_lock_writes() == SM8150_UFS_OK,
          "explicit lock_writes must succeed");
    check(sm8150_ufs_write_root_sectors(SM8150_UFS_ROOT_LBA_START, 1u,
                                        buffer, sizeof(buffer)) ==
              SM8150_UFS_ERR_WRITE_PROTECTED &&
              mock.write_calls == 2,
          "write after explicit lock must be rejected");
    check(sm8150_ufs_flush() == SM8150_UFS_ERR_WRITE_PROTECTED &&
              mock.flush_calls == 2,
          "flush after explicit lock must be rejected");

    check(sm8150_ufs_unlock_root_writes() == SM8150_UFS_OK,
          "re-unlock for mount test must succeed");
    mock.mount_result = 0;
    check(sm8150_ufs_mount_root_read_write() == SM8150_UFS_OK,
          "read-write HFS+ mount request must succeed");
    check(mock.mount_calls == 1 && !mock.last_mount.read_only &&
              mock.last_mount.partition_name != NULL &&
              strcmp(mock.last_mount.partition_name, "userdata") == 0 &&
              mock.last_mount.fs_type != NULL &&
              strcmp(mock.last_mount.fs_type, "hfsplus") == 0 &&
              mock.last_mount.lba_start == SM8150_UFS_ROOT_LBA_START &&
              mock.last_mount.lba_end == SM8150_UFS_ROOT_LBA_END &&
              mock.last_mount.sector_size == SM8150_UFS_SECTOR_SIZE,
          "read-write mount must carry board root geometry and read_only=false");
    mock.mount_result = 1;
    check(sm8150_ufs_mount_root_read_write() == SM8150_UFS_ERR_MOUNT,
          "read-write mount callback failure must propagate as MOUNT");
    check(mock.mount_calls == 2,
          "read-write mount failure must not be retried");

    sm8150_ufs_deinit();
    check(sm8150_ufs_unlock_root_writes() == SM8150_UFS_ERR_NOT_INITIALIZED,
          "deinit must restore lock/uninitialized state");
    check(sm8150_ufs_write_root_sectors(SM8150_UFS_ROOT_LBA_START, 1u,
                                        buffer, sizeof(buffer)) ==
              SM8150_UFS_ERR_WRITE_PROTECTED,
          "write after deinit must return WRITE_PROTECTED");
    (void)bad;
}

int main(void)
{
    test_board_facts();
    test_geometry_validation();
    test_controller_config_validation();
    test_partition_lookup();
    test_read_descriptors();
    test_init_read_and_write_protection();
    test_mount_root_read_only();
    test_prepare_clocks();
    test_write_whitelist_and_descriptors();
    test_root_write_and_flush();

    if (failures != 0) {
        fprintf(stderr, "%d check(s) failed\n", failures);
        return 1;
    }
    printf("sm8150_ufs_host: all checks passed\n");
    return 0;
}
