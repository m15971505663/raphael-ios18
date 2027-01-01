/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for the SM8150/raphael UFS/HFS+ root orchestration
 * (sm8150_ufs_root.c, T-M1-25 read-only + T-M2-05 read-write/write/flush)
 * with a synthetic UFSHCI/QMP/clock/mount backend.
 *
 * These checks catch:
 *   - missing map of UFSHCI/PHY/GCC windows or failure propagation;
 *   - skipping clock preparation or swallowing clock errors;
 *   - not binding controller/read/write/flush/mount callbacks or swallowing
 *     backend init or HFS+ mount errors;
 *   - wrong mount descriptor (root geometry/read-only vs read-write) or
 *     repeated mount remapping;
 *   - root byte reads/writes using the wrong absolute LBA, breaking sector
 *     cache/slice/RMW handling, accepting out-of-range/misaligned writes or
 *     ignoring transport/flush errors;
 *   - mount failure not rolling back the root write unlock/state;
 *   - reset callback failure, DMA failure, PHY/controller error propagation.
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "sm8150_clock_rpmh.h"
#include "sm8150_ufs.h"
#include "sm8150_ufs_backend.h"
#include "sm8150_ufs_root.h"

static uint32_t mock_controller[SM8150_UFS_CONTROLLER_SIZE / 4u];
static uint32_t mock_phy[SM8150_UFS_PHY_SIZE / 4u];
static uint8_t mock_dma[SM8150_UFS_DMA_SIZE] __attribute__((aligned(4096)));
static uint8_t mock_cmd_db[256];

struct mock {
    int map_fail;
    int map_calls;
    int delay_calls;
    int reset_calls;
    int reset_fail;
    uint64_t dma_pa;
    int dma_alloc_calls;
    int dma_alloc_fail;
    int dma_free_calls;
    size_t dma_free_size;
    void *dma_free_last_va;
    int flush_calls;
    int invalidate_calls;
    int ctrl_write_fail;
    int phy_write_fail;
    int hcs_missing;
    int mount_calls;
    int mount_result;
    uint64_t mount_lba_start;
    uint64_t mount_lba_end;
    uint32_t mount_sector_size;
    int mount_read_only;
    int transfers;
    uint32_t last_lba;
    int clock_fail;
    int rpmh_sends;
    int inject_ocs;
    int writes;
    uint64_t write_lba;
    uint32_t write_count;
    uint32_t write_len;
    uint8_t write_data[SM8150_UFS_SECTOR_SIZE * 2u];
    int flushes;
    uint8_t last_opcode;
    uint8_t last_upiu_flags;
    uint32_t last_utrd_dw0;
    uint16_t last_prdt_length;
};

static struct mock mock;
static int failures;

static void check(int condition, const char *defect)
{
    if (!condition) {
        fprintf(stderr, "FAIL: %s\n", defect);
        failures++;
    }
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

static size_t build_cmd_db(uint8_t *buf, size_t cap)
{
    static const uint8_t cxo_aux[4] = { 0x40u, 0x42u, 0x0fu, 0x00u };
    size_t total = SM8150_RPMH_CMD_DB_HEADER_SIZE +
                   SM8150_RPMH_CMD_DB_ENTRY_HDR_SIZE + sizeof(cxo_aux);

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
    memcpy(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE, "xo.lvl", 6u);
    put_le32(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE + 16u, 0x00031234u);
    put_le16(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE + 20u, 4u);
    memcpy(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE +
               SM8150_RPMH_CMD_DB_ENTRY_HDR_SIZE,
           cxo_aux, sizeof(cxo_aux));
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
    (void)ctx;
    (void)address;
    (void)value;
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
    (void)ctx;
    (void)state;
    (void)cmds;
    (void)count;
    (void)wait_for_completion;
    mock.rpmh_sends++;
    return mock.clock_fail ? 1 : 0;
}

static int init_clock(void)
{
    struct sm8150_clock_rpmh_backend backend;
    size_t size = build_cmd_db(mock_cmd_db, sizeof(mock_cmd_db));

    memset(&backend, 0, sizeof(backend));
    if (size == 0u) {
        return 0;
    }
    backend.ctx = &mock;
    backend.mmio_read32 = clock_mmio_read;
    backend.mmio_write32 = clock_mmio_write;
    backend.delay_us = clock_delay;
    backend.rpmh_send = clock_rpmh_send;
    backend.cmd_db = mock_cmd_db;
    backend.cmd_db_size = size;
    return sm8150_clock_rpmh_init(&backend) == SM8150_CLOCK_RPMH_OK;
}

static int ops_map_mmio(void *ctx, uint64_t phys_addr, uint64_t size,
                        volatile uint32_t **out)
{
    (void)ctx;
    (void)size;
    mock.map_calls++;
    if (mock.map_fail) {
        return 1;
    }
    if (phys_addr == SM8150_UFS_CONTROLLER_BASE) {
        *out = mock_controller;
    } else if (phys_addr == SM8150_UFS_PHY_BASE) {
        *out = mock_phy;
    } else if (phys_addr == SM8150_CLOCK_GCC_BASE) {
        static uint32_t gcc_dummy[4];
        *out = gcc_dummy;
    } else {
        return 1;
    }
    return 0;
}

static int ops_delay(void *ctx, uint32_t microseconds)
{
    (void)ctx;
    (void)microseconds;
    mock.delay_calls++;
    return 0;
}

static int ops_reset(void *ctx, bool assert_reset)
{
    (void)ctx;
    (void)assert_reset;
    mock.reset_calls++;
    return mock.reset_fail ? 1 : 0;
}

static int ops_dma_alloc(void *ctx, size_t size, void **va, uint64_t *pa)
{
    (void)ctx;
    mock.dma_alloc_calls++;
    if (mock.dma_alloc_fail || size > sizeof(mock_dma)) {
        return 1;
    }
    *va = mock_dma;
    *pa = mock.dma_pa;
    return 0;
}

static void ops_dma_free(void *ctx, void *va, size_t size)
{
    (void)ctx;
    mock.dma_free_calls++;
    mock.dma_free_size = size;
    mock.dma_free_last_va = va;
}

static int ops_dma_flush(void *ctx, uint64_t pa, size_t size)
{
    (void)ctx;
    (void)pa;
    (void)size;
    mock.flush_calls++;
    return 0;
}

static int ops_dma_invalidate(void *ctx, uint64_t pa, size_t size)
{
    (void)ctx;
    (void)pa;
    (void)size;
    mock.invalidate_calls++;
    return 0;
}

static int ops_ctrl_read(void *ctx, uint32_t offset, uint32_t *value)
{
    (void)ctx;
    if ((offset & 3u) != 0u || offset + 4u > SM8150_UFS_CONTROLLER_SIZE) {
        return 1;
    }
    if (offset == SM8150_UFS_REG_HCS) {
        uint32_t bits = SM8150_UFS_BIT_DEVICE_PRESENT |
                        SM8150_UFS_BIT_UTRL_READY |
                        SM8150_UFS_BIT_UTMRL_READY |
                        SM8150_UFS_BIT_UIC_COMMAND_READY;
        *value = mock.hcs_missing ? (bits & ~SM8150_UFS_BIT_UIC_COMMAND_READY) :
                                    bits;
        return 0;
    }
    *value = mock_controller[offset / 4u];
    return 0;
}

static int ops_ctrl_write(void *ctx, uint32_t offset, uint32_t value)
{
    (void)ctx;
    if (mock.ctrl_write_fail || (offset & 3u) != 0u ||
        offset + 4u > SM8150_UFS_CONTROLLER_SIZE) {
        return 1;
    }
    if (offset == SM8150_UFS_REG_HCE) {
        mock_controller[offset / 4u] =
            (value & SM8150_UFS_BIT_CONTROLLER_ENABLE) != 0u ? 1u : 0u;
        return 0;
    }
    if (offset == SM8150_UFS_REG_IS) {
        mock_controller[offset / 4u] &= ~value;
        return 0;
    }
    if (offset == SM8150_UFS_REG_UIC_COMMAND) {
        mock_controller[SM8150_UFS_REG_IS / 4u] =
            SM8150_UFS_BIT_IS_UIC_COMMAND_COMPL;
        mock_controller[SM8150_UFS_REG_UIC_ARG2 / 4u] = 0u;
        return 0;
    }
    if (offset == SM8150_UFS_REG_DOORBELL) {
        uint8_t *utrd = mock_dma + SM8150_UFS_DMA_UTRL_OFFSET;
        uint8_t *ucd = mock_dma + SM8150_UFS_DMA_UCD_OFFSET;
        uint8_t *rsp = ucd + SM8150_UFS_UCD_RESPONSE_OFFSET;
        uint8_t *bounce = mock_dma + SM8150_UFS_DMA_BOUNCE_OFFSET;
        uint32_t lba = ((uint32_t)ucd[18] << 24) |
                       ((uint32_t)ucd[19] << 16) |
                       ((uint32_t)ucd[20] << 8) | (uint32_t)ucd[21];
        uint32_t count = ((uint32_t)ucd[23] << 8) | (uint32_t)ucd[24];
        uint32_t bytes = ((uint32_t)ucd[12] << 24) |
                         ((uint32_t)ucd[13] << 16) |
                         ((uint32_t)ucd[14] << 8) | (uint32_t)ucd[15];

        if (value != 0u) {
            mock.transfers++;
            mock.last_lba = lba;
            mock.last_opcode = ucd[16];
            mock.last_upiu_flags = ucd[1];
            mock.last_utrd_dw0 = (uint32_t)utrd[0] |
                                 ((uint32_t)utrd[1] << 8) |
                                 ((uint32_t)utrd[2] << 16) |
                                 ((uint32_t)utrd[3] << 24);
            mock.last_prdt_length = (uint16_t)((uint16_t)utrd[28] |
                                               ((uint16_t)utrd[29] << 8));
            memset(rsp, 0, SM8150_UFS_UPIU_SIZE);
            rsp[0] = SM8150_UFS_UPIU_TRANSACTION_RESPONSE;
            if (ucd[16] == SM8150_UFS_SCSI_READ_10_OPCODE) {
                for (uint32_t s = 0u; s < count; s++) {
                    for (uint32_t i = 0u; i < SM8150_UFS_SECTOR_SIZE; i++) {
                        bounce[s * SM8150_UFS_SECTOR_SIZE + i] =
                            (uint8_t)(((lba + s) >> 8) ^ (i & 0xffu));
                    }
                }
            } else if (ucd[16] == SM8150_UFS_SCSI_WRITE_10_OPCODE) {
                uint32_t copy = bytes;
                if (copy > sizeof(mock.write_data)) {
                    copy = (uint32_t)sizeof(mock.write_data);
                }
                mock.writes++;
                mock.write_lba = lba;
                mock.write_count = count;
                mock.write_len = bytes;
                memcpy(mock.write_data, bounce, copy);
            } else if (ucd[16] ==
                       SM8150_UFS_SCSI_SYNCHRONIZE_CACHE_OPCODE) {
                mock.flushes++;
            }
            utrd[8] = (uint8_t)(mock.inject_ocs & SM8150_UFS_MASK_OCS);
            mock_controller[offset / 4u] = 0u;
        }
        return 0;
    }
    mock_controller[offset / 4u] = value;
    return 0;
}

static int ops_phy_read(void *ctx, uint32_t offset, uint32_t *value)
{
    (void)ctx;
    if ((offset & 3u) != 0u || offset + 4u > SM8150_UFS_PHY_SIZE) {
        return 1;
    }
    if (offset == SM8150_UFS_QMP_PCS_OFFSET +
                      SM8150_UFS_QMP_PCS_READY_STATUS_OFFSET) {
        *value = 1u;
        return 0;
    }
    *value = mock_phy[offset / 4u];
    return 0;
}

static int ops_phy_write(void *ctx, uint32_t offset, uint32_t value)
{
    (void)ctx;
    if (mock.phy_write_fail || (offset & 3u) != 0u ||
        offset + 4u > SM8150_UFS_PHY_SIZE) {
        return 1;
    }
    mock_phy[offset / 4u] = value;
    return 0;
}

static int ops_mount(void *ctx, uint64_t lba_start, uint64_t lba_end,
                     uint32_t sector_size, int read_only)
{
    (void)ctx;
    mock.mount_calls++;
    mock.mount_lba_start = lba_start;
    mock.mount_lba_end = lba_end;
    mock.mount_sector_size = sector_size;
    mock.mount_read_only = read_only;
    return mock.mount_result;
}

static void setup_mock(void)
{
    memset(&mock, 0, sizeof(mock));
    memset(mock_controller, 0, sizeof(mock_controller));
    memset(mock_phy, 0, sizeof(mock_phy));
    memset(mock_dma, 0, sizeof(mock_dma));
    mock.dma_pa = 0x20000000ull;
    mock_controller[SM8150_UFS_REG_CAPABILITIES / 4u] = (7u << 16) | 0x1fu;
    mock_controller[SM8150_UFS_REG_VERSION / 4u] = 0x00000300u;
    mock_controller[SM8150_UFS_REG_VENDOR_HW_VERSION / 4u] = 0x30000000u;
    mock_controller[SM8150_UFS_REG_VENDOR_CFG1 / 4u] =
        SM8150_UFS_BIT_UFS_PHY_SOFT_RESET;
}

static void fill_ops(struct sm8150_ufs_root_ops *ops)
{
    memset(ops, 0, sizeof(*ops));
    ops->ctx = &mock;
    ops->map_mmio = ops_map_mmio;
    ops->delay_us = ops_delay;
    ops->reset_core = ops_reset;
    ops->dma_alloc = ops_dma_alloc;
    ops->dma_free = ops_dma_free;
    ops->dma_flush = ops_dma_flush;
    ops->dma_invalidate = ops_dma_invalidate;
    ops->ctrl_read = ops_ctrl_read;
    ops->ctrl_write = ops_ctrl_write;
    ops->phy_read = ops_phy_read;
    ops->phy_write = ops_phy_write;
    ops->mount_hfs_root = ops_mount;
}

static int setup_glue(void)
{
    return init_clock();
}

static void test_mount_failure_paths(void)
{
    struct sm8150_ufs_root_ops ops;

    fill_ops(&ops);
    setup_mock();
    check(setup_glue(), "clock mock init must succeed");
    sm8150_clock_rpmh_deinit();
    check(sm8150_ufs_root_mount(&ops) == 2,
          "mount before clock init must fail with clock status 2");
    check(mock.map_calls == 3,
          "windows must be mapped before clock preparation");
    check(sm8150_ufs_root_read_bytes(0u, mock_dma, 4u) ==
              (int)SM8150_UFS_ERR_NOT_INITIALIZED,
          "failed clock mount must leave byte reads uninitialized");

    /* Failure cases below expect a fresh mount attempt; the failed clock
     * attempt never set the mounted flag. */
    fill_ops(&ops);
    setup_mock();
    check(setup_glue(), "clock mock init must succeed");
    mock.map_fail = 1;
    check(sm8150_ufs_root_mount(&ops) == 1,
          "mmio map failure must return map status 1");

    fill_ops(&ops);
    setup_mock();
    check(setup_glue(), "clock mock init must succeed");
    mock.reset_fail = 1;
    check(sm8150_ufs_root_mount(&ops) == 3,
          "reset failure must propagate through controller init status 3");

    fill_ops(&ops);
    setup_mock();
    check(setup_glue(), "clock mock init must succeed");
    mock.ctrl_write_fail = 1;
    check(sm8150_ufs_root_mount(&ops) == 3,
          "controller MMIO failure must return status 3");

    fill_ops(&ops);
    setup_mock();
    check(setup_glue(), "clock mock init must succeed");
    mock.phy_write_fail = 1;
    check(sm8150_ufs_root_mount(&ops) == 3,
          "PHY failure must return status 3");

    fill_ops(&ops);
    setup_mock();
    check(setup_glue(), "clock mock init must succeed");
    mock.dma_alloc_fail = 1;
    check(sm8150_ufs_root_mount(&ops) == 3 &&
              mock.dma_free_calls == 0,
          "DMA allocation failure must return status 3 without dma_free");

    fill_ops(&ops);
    setup_mock();
    check(setup_glue(), "clock mock init must succeed");
    mock.hcs_missing = 1;
    check(sm8150_ufs_root_mount(&ops) == 3 &&
              mock.dma_free_calls == 1 &&
              mock.dma_free_size == SM8150_UFS_DMA_SIZE &&
              mock.dma_free_last_va == (void *)mock_dma,
          "missing UIC ready status must return status 3 and free DMA via forwarded ops.dma_free once");

    fill_ops(&ops);
    setup_mock();
    check(setup_glue(), "clock mock init must succeed");
    mock.dma_pa = 0x100000000ull;
    check(sm8150_ufs_root_mount(&ops) == 3 &&
              mock.dma_free_calls == 1 &&
              mock.dma_free_size == SM8150_UFS_DMA_SIZE &&
              mock.dma_free_last_va == (void *)mock_dma,
          "CAP_64AS=0 high DMA base must fail through root and free once via ops.dma_free");
    check(sm8150_ufs_root_mount_read_write(&ops) == 3 &&
              mock.dma_free_calls == 2 &&
              mock.dma_free_size == SM8150_UFS_DMA_SIZE,
          "rw root mount must also forward CAP_64AS=0 failure release via ops.dma_free");
    ops.dma_free(ops.ctx, mock_dma, SM8150_UFS_DMA_SIZE);
    check(mock.dma_free_calls == 3 &&
              mock.dma_free_last_va == (void *)mock_dma,
          "root ops.dma_free callback must be callable with matching size");

    fill_ops(&ops);
    setup_mock();
    check(setup_glue(), "clock mock init must succeed");
    ops.dma_free = NULL;
    check(sm8150_ufs_root_mount(&ops) == 1 &&
              mock.dma_alloc_calls == 0 && mock.dma_free_calls == 0,
          "NULL root ops.dma_free must be rejected before DMA allocation");
    check(sm8150_ufs_root_mount_read_write(&ops) == 1 &&
              mock.dma_alloc_calls == 0 && mock.dma_free_calls == 0,
          "NULL root ops.dma_free must also be rejected on read-write mount");

    fill_ops(&ops);
    setup_mock();
    check(setup_glue(), "clock mock init must succeed");
    mock.mount_result = 1;
    check(sm8150_ufs_root_mount(&ops) == 4,
          "HFS+ mount failure must return status 4");
    check(sm8150_ufs_root_read_bytes(0u, mock_dma, 4u) ==
              (int)SM8150_UFS_ERR_NOT_INITIALIZED,
          "failed mount must leave byte reads uninitialized");

    fill_ops(&ops);
    setup_mock();
    check(setup_glue(), "clock mock init must succeed");
    ops.dma_flush = NULL;
    check(sm8150_ufs_root_mount(&ops) == 1,
          "missing ops callback must be rejected");
}

static void test_mount_and_byte_reads(void)
{
    struct sm8150_ufs_root_ops ops;
    uint8_t buffer[SM8150_UFS_SECTOR_SIZE];
    uint8_t slice[512];

    fill_ops(&ops);
    setup_mock();
    check(setup_glue(), "clock mock backend init must succeed");
    check(sm8150_ufs_root_mount(&ops) == 0,
          "valid root mount orchestration must succeed");
    check(mock.mount_calls == 1 &&
              mock.mount_lba_start == SM8150_UFS_ROOT_LBA_START &&
              mock.mount_lba_end == SM8150_UFS_ROOT_LBA_END &&
              mock.mount_sector_size == SM8150_UFS_SECTOR_SIZE &&
              mock.mount_read_only == 1,
          "mount callback must receive board root geometry read-only");
    check(mock.map_calls == 3 && mock.reset_calls == 2,
          "glue must map UFSHCI/PHY/GCC and assert+deassert reset once");
    check(mock.flush_calls >= 1 && mock.invalidate_calls == 0,
          "controller init must flush/invalidate DMA memory");
    check(sm8150_ufs_root_mount(&ops) == 0 && mock.map_calls == 3 &&
              mock.mount_calls == 1,
          "repeated mount call must return success without remapping");

    memset(buffer, 0, sizeof(buffer));
    check(sm8150_ufs_root_read_bytes(0u, buffer, sizeof(buffer)) == 0,
          "root sector 0 byte read must succeed");
    check(mock.transfers == 1 &&
              mock.last_lba == SM8150_UFS_ROOT_LBA_START,
          "root byte read must address root_lba_start through portable core");
    check(buffer[0] ==
              (uint8_t)((SM8150_UFS_ROOT_LBA_START >> 8) & 0xffu),
          "root byte read must return backend sector data");

    check(sm8150_ufs_root_read_bytes(1024u, slice, sizeof(slice)) == 0 &&
              mock.transfers == 1 &&
              slice[0] ==
                  (uint8_t)(((SM8150_UFS_ROOT_LBA_START >> 8) ^
                             (1024u & 0xffu)) &
                            0xffu),
          "sub-sector slice must use the cached sector and correct offset");
    check(sm8150_ufs_root_read_bytes(SM8150_UFS_ROOT_SIZE_BYTES - 16u,
                                     slice, 16u) == 0 &&
              mock.last_lba == SM8150_UFS_ROOT_LBA_END,
          "last root bytes must read root_lba_end");
    check(sm8150_ufs_root_read_bytes(SM8150_UFS_ROOT_SIZE_BYTES, slice,
                                     4u) ==
              (int)SM8150_UFS_ERR_OUT_OF_RANGE,
          "byte read beyond root size must be rejected");
    check(sm8150_ufs_root_read_bytes(UINT64_MAX, slice, 4u) ==
              (int)SM8150_UFS_ERR_OUT_OF_RANGE,
          "byte read at UINT64_MAX must be rejected");
    check(sm8150_ufs_root_read_bytes(UINT64_MAX - 3u, slice, 8u) ==
              (int)SM8150_UFS_ERR_OUT_OF_RANGE,
          "byte read with overflow at root end must be rejected");
    check(sm8150_ufs_root_read_bytes(0u, NULL, 4u) ==
              (int)SM8150_UFS_ERR_OUT_OF_RANGE,
          "NULL/zero read buffer must be rejected");
    mock.inject_ocs = 5;
    check(sm8150_ufs_root_read_bytes(0u, buffer, 4u) ==
              (int)SM8150_UFS_ERR_TRANSPORT,
          "backend transport failure must propagate from byte read");
    sm8150_ufs_root_deinit();
}

static void test_read_write_mount_write_and_flush(void)
{
    struct sm8150_ufs_root_ops ops;
    uint8_t sector[SM8150_UFS_SECTOR_SIZE];
    uint8_t two[SM8150_UFS_SECTOR_SIZE * 2u];
    uint8_t small[SM8150_UFS_SECTOR_SIZE];
    uint8_t snapshot[SM8150_UFS_SECTOR_SIZE];
    uint8_t expected;

    sm8150_ufs_root_deinit();
    fill_ops(&ops);
    setup_mock();
    check(setup_glue(), "clock mock init for rw mount must succeed");
    check(sm8150_ufs_root_mount_read_write(&ops) == 0,
          "read-write root mount orchestration must succeed");
    check(mock.mount_calls == 1 && mock.mount_read_only == 0 &&
              mock.mount_lba_start == SM8150_UFS_ROOT_LBA_START &&
              mock.mount_lba_end == SM8150_UFS_ROOT_LBA_END &&
              mock.mount_sector_size == SM8150_UFS_SECTOR_SIZE,
          "rw mount callback must receive board root geometry with read_only=0");
    check(sm8150_ufs_root_mount_read_write(&ops) == 0 &&
              mock.mount_calls == 1 && mock.map_calls == 3,
          "repeated rw mount must return success without remapping");

    memset(sector, 0x11, sizeof(sector));
    check(sm8150_ufs_root_write_bytes(0u, sector, sizeof(sector)) == 0,
          "full-sector aligned root write must succeed");
    check(mock.writes == 1 && mock.write_lba == SM8150_UFS_ROOT_LBA_START &&
              mock.write_count == 1u &&
              mock.write_len == SM8150_UFS_SECTOR_SIZE &&
              memcmp(mock.write_data, sector, sizeof(sector)) == 0,
          "full-sector write must address root_lba_start and pass caller data");
    check(mock.last_opcode == SM8150_UFS_SCSI_WRITE_10_OPCODE &&
              mock.last_upiu_flags == SM8150_UFS_UPIU_FLAGS_WRITE &&
              ((mock.last_utrd_dw0 >> 25) & 3u) ==
                  SM8150_UFS_UTP_HOST_TO_DEVICE,
          "rw write must issue WRITE(10) with HOST_TO_DEVICE/upiu write flags");
    {
        int transfers = mock.transfers;
        check(sm8150_ufs_root_read_bytes(0u, small, 512u) == 0 &&
                  small[0] == 0x11u && small[511] == 0x11u &&
                  mock.transfers == transfers,
              "write must keep sector cache coherent for cache-hit reads");
    }

    /* Partial-sector write through committed cache must RMW without a read. */
    memset(small, 0x22, 512u);
    check(sm8150_ufs_root_write_bytes(512u, small, 512u) == 0,
          "512-byte aligned partial write must succeed");
    check(mock.writes == 2 && mock.write_lba == SM8150_UFS_ROOT_LBA_START &&
              mock.write_count == 1u,
          "partial write must write the containing 4096-byte sector");
    check(mock.write_data[0] == 0x11u && mock.write_data[511] == 0x11u &&
              mock.write_data[512] == 0x22u &&
              mock.write_data[1023] == 0x22u &&
              mock.write_data[1024] == 0x11u,
          "partial write must preserve bytes outside the overwritten slice");

    /* Un-cached partial write to sector 1 must read-modify-write. */
    memset(small, 0x44, 512u);
    {
        int before_transfers = mock.transfers;
        check(sm8150_ufs_root_write_bytes(SM8150_UFS_SECTOR_SIZE, small,
                                          512u) == 0,
              "un-cached partial write must read-modify-write");
        check(mock.transfers == before_transfers + 2 &&
                  mock.writes == 3 &&
                  mock.write_lba == SM8150_UFS_ROOT_LBA_START + 1u,
              "partial write must read old sector then write updated sector");
        expected = (uint8_t)(((SM8150_UFS_ROOT_LBA_START + 1u) >> 8) & 0xffu);
        check(mock.write_data[0] == 0x44u &&
                  mock.write_data[511] == 0x44u &&
                  mock.write_data[512] == expected &&
                  mock.write_data[4095] ==
                      (uint8_t)(expected ^ 0xffu),
              "partial write must preserve old tail bytes from the read sector");
    }

    /* Two aligned sectors in one call. */
    memset(two, 0x66, sizeof(two));
    {
        int transfers = mock.transfers;
        int writes = mock.writes;
        check(sm8150_ufs_root_write_bytes(2u * SM8150_UFS_SECTOR_SIZE, two,
                                          sizeof(two)) == 0,
              "two full-sector aligned write must succeed");
        check(mock.writes == writes + 2 &&
                  mock.transfers == transfers + 2 &&
                  mock.write_lba == SM8150_UFS_ROOT_LBA_START + 3u,
              "two-sector write must write each device sector");
    }

    /* Rejected writes: alignment/range/NULL/zero, no backend call/data change. */
    memcpy(snapshot, sector, sizeof(snapshot));
    {
        int writes = mock.writes;
        int transfers = mock.transfers;
        check(sm8150_ufs_root_write_bytes(1u, sector, 512u) ==
                  (int)SM8150_UFS_ERR_UNALIGNED,
              "write offset not 512-byte aligned must be rejected");
        check(sm8150_ufs_root_write_bytes(0u, sector, 256u) ==
                  (int)SM8150_UFS_ERR_UNALIGNED,
              "write length not 512-byte aligned must be rejected");
        check(sm8150_ufs_root_write_bytes(SM8150_UFS_ROOT_SIZE_BYTES,
                                          sector, 512u) ==
                  (int)SM8150_UFS_ERR_OUT_OF_RANGE,
              "write at root end must be rejected");
        check(sm8150_ufs_root_write_bytes(UINT64_MAX, sector, 512u) ==
                  (int)SM8150_UFS_ERR_OUT_OF_RANGE,
              "write at UINT64_MAX must be rejected");
        check(sm8150_ufs_root_write_bytes(0u, NULL, 512u) ==
                  (int)SM8150_UFS_ERR_OUT_OF_RANGE,
              "NULL write buffer must be rejected");
        check(sm8150_ufs_root_write_bytes(0u, sector, 0u) ==
                  (int)SM8150_UFS_ERR_OUT_OF_RANGE,
              "zero-length write must be rejected");
        check(mock.writes == writes && mock.transfers == transfers &&
                  memcmp(sector, snapshot, sizeof(snapshot)) == 0,
              "rejected writes must not touch backend or caller buffer");
    }

    /* Flush and failure propagation. */
    check(sm8150_ufs_root_flush() == 0 && mock.flushes == 1 &&
              mock.last_opcode ==
                  SM8150_UFS_SCSI_SYNCHRONIZE_CACHE_OPCODE &&
              mock.last_upiu_flags == SM8150_UFS_UPIU_FLAGS_NONE &&
              ((mock.last_utrd_dw0 >> 25) & 3u) ==
                  SM8150_UFS_UTP_NO_DATA_TRANSFER &&
              mock.last_prdt_length == 0u,
          "flush must issue SYNCHRONIZE CACHE(10) with no data transfer");
    /* A failed partial write must invalidate the cached sector. */
    memset(small, 0, sizeof(small));
    check(sm8150_ufs_root_read_bytes(0u, small, 512u) == 0,
          "pre-failure read must load the sector cache");
    expected = (uint8_t)((SM8150_UFS_ROOT_LBA_START >> 8) & 0xffu);
    check(small[0] == expected,
          "pre-failure read must return device sector data");
    memset(small, 0x99, 512u);
    mock.inject_ocs = 5;
    check(sm8150_ufs_root_write_bytes(0u, small, 512u) ==
              (int)SM8150_UFS_ERR_TRANSPORT,
          "partial write transport failure must propagate");
    mock.inject_ocs = 0;
    memset(small, 0, sizeof(small));
    check(sm8150_ufs_root_read_bytes(0u, small, 512u) == 0 &&
              small[0] == expected,
          "failed partial write must invalidate the stale sector cache");
    mock.inject_ocs = 5;
    {
        int writes = mock.writes;
        int flushes = mock.flushes;
        check(sm8150_ufs_root_write_bytes(0u, sector, sizeof(sector)) ==
                  (int)SM8150_UFS_ERR_TRANSPORT,
              "write transport failure must propagate");
        check(mock.writes == writes + 1 &&
                  sm8150_ufs_root_write_bytes(0u, sector, sizeof(sector)) ==
                      (int)SM8150_UFS_ERR_TRANSPORT &&
                  mock.writes == writes + 2,
              "write transport failure must not retry");
        check(sm8150_ufs_root_flush() == (int)SM8150_UFS_ERR_FLUSH &&
                  mock.flushes == flushes + 1,
              "flush failure must propagate as ERR_FLUSH without retry");
    }
    mock.inject_ocs = 0;

    /* Read-write mount failure must roll back state/unlock (fail closed). */
    sm8150_ufs_root_deinit();
    fill_ops(&ops);
    setup_mock();
    check(setup_glue(), "clock mock init for rw rollback must succeed");
    mock.mount_result = 1;
    check(sm8150_ufs_root_mount_read_write(&ops) == 4 &&
              mock.mount_calls == 1,
          "rw mount failure must return status 4 without retry");
    check(sm8150_ufs_root_write_bytes(0u, sector, sizeof(sector)) ==
              (int)SM8150_UFS_ERR_NOT_INITIALIZED,
          "failed rw mount must leave write path uninitialized");
    check(sm8150_ufs_root_flush() == (int)SM8150_UFS_ERR_NOT_INITIALIZED,
          "failed rw mount must leave flush uninitialized");

    /* Read-only mount keeps reads and rejects writes/flush (old contract). */
    sm8150_ufs_root_deinit();
    fill_ops(&ops);
    setup_mock();
    check(setup_glue(), "clock mock init for ro guard must succeed");
    check(sm8150_ufs_root_mount(&ops) == 0 && mock.mount_read_only == 1,
          "read-only mount must still pass read_only=1");
    memset(small, 0, sizeof(small));
    check(sm8150_ufs_root_read_bytes(0u, small, 512u) == 0,
          "read-only mount must still serve byte reads");
    check(sm8150_ufs_root_write_bytes(0u, sector, sizeof(sector)) ==
              (int)SM8150_UFS_ERR_WRITE_PROTECTED &&
              mock.writes == 0,
          "read-only mount must reject writes with WRITE_PROTECTED");
    check(sm8150_ufs_root_flush() ==
              (int)SM8150_UFS_ERR_WRITE_PROTECTED &&
              mock.flushes == 0,
          "read-only mount must reject flush with WRITE_PROTECTED");
    sm8150_ufs_root_deinit();
    check(sm8150_ufs_root_flush() ==
              (int)SM8150_UFS_ERR_NOT_INITIALIZED,
          "deinit root must leave flush uninitialized");
}

int main(void)
{
    test_mount_failure_paths();
    test_mount_and_byte_reads();
    test_read_write_mount_write_and_flush();

    if (failures != 0) {
        fprintf(stderr, "%d check(s) failed\n", failures);
        return 1;
    }
    printf("sm8150_ufs_xnu_glue_host: all checks passed\n");
    return 0;
}
