/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * SM8150/raphael real-device UFSHCI + QMP UFS PHY block backend
 * (T-M1-25 read-only + T-M2-05 whitelisted write/flush).
 *
 * Hardware facts are mirrored from boards/raphael/board.toml [ufs] (checked
 * by tests/test_storage_glue.py) and transcribed from the pinned mainline
 * Linux commit adc218676eef25575469234709c2d87185ca223a
 * (pins/linux-reference.toml):
 *   - SCSI READ(10) opcode 0x28: include/scsi/scsi_proto.h:49;
 *     WRITE(10) opcode 0x2a: scsi_proto.h:50; SYNCHRONIZE CACHE opcode 0x35:
 *     scsi_proto.h:61; WRITE(10)/flush CDB/flags layout: drivers/scsi/sd.c:
 *     1154-1164,1230-1243,1371 (FUA bit = CDB byte 1 bit 3, not set here:
 *     durability uses explicit SYNCHRONIZE CACHE flush) and ufshcd.c:
 *     2700-2781 (UTRD direction/UPIU flags + SCSI CDB copy); upiu_flags_write
 *     include/ufs/ufs.h:102-108; UTP data directions include/ufs/ufshci.h:
 *     439-444;
 *   - UFSHCI registers: include/ufs/ufshci.h:24-55; status/ready bits
 *     :209-220, HCE bits :231-234, UPIU/OCS/PRDT/UTRD/UCD layout
 *     :439-559; UPIU header/CDB layout include/uapi/scsi/scsi_bsg_ufs.h:40-94,
 *     145-170 and transaction/flags include/ufs/ufs.h:82-114.
 *   - HBA init, UIC command, link startup, descriptor setup and transfer
 *     polling: drivers/ufs/core/ufshcd.c:41-57 (timeouts), 718-760 (wait
 *     helper), 977-997 (run-stop/HCE), 2296-2335 (doorbell),
 *     2409-2421 (slot counts), 2458-2605 (UIC dispatch/wait),
 *     2608-2651 (PRDT), 2700-2782 (UTRD/UPIU), 3077-3116 (clear/1 s),
 *     3868-4006 (DMA layout/UTRD config), 4788-4907 (HCE),
 *     4968-5045 (link startup/make operational).
 *   - Qcom vendor reset/mode/timer sequence: drivers/ufs/host/ufs-qcom.c:
 *     281-331 (UniPro select + host reset), 344-399 (power-up sequence),
 *     865-916 (gear/host params), 975-1004 (PHY soft reset ops);
 *     drivers/ufs/host/ufs-qcom.h:28-45 (vendor registers), 82-91 (CFG0/CFG1
 *     bits), 149-168 (UFS_PHY_SOFT_RESET).
 *   - QMP UFS PHY: drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:35-70 (bits,
 *     timeout, v4 regs), 460-573 (sm8150 PHY tables), 1053-1060 (block
 *     offsets), 1277-1309 (sm8150 cfg), 1544-1581 (table order),
 *     1600-1624 (POWER_DOWN_CONTROL SW_PWRDN), 1639-1711 (init/power-on),
 *     1741-1754 (enable); bit masks drivers/phy/qualcomm/phy-qcom-qmp.h:55-63.
 *   - Reset controller write/readback and GCC_UFS_PHY_BCR offset:
 *     drivers/clk/qcom/reset.c:25-42; drivers/clk/qcom/gcc-sm8150.c:3690-3723.
 *
 * Deliberate limits (pending T-M1-16 device evidence; never invented here):
 *   - Regulators (vdda-phy/vdda-pll) and UFS_PHY_GDSC power-up are not
 *     sequenced by this module; hw->power_on is an optional injected hook.
 *   - PHY AUX/CLKREF clocks, GCC clock rates and SYS1CLK_1US programming
 *     remain pending evidence; portable prepare_clocks handles the pinned
 *     DT GCC/RPMH clock list only.
 *   - Full UFS device enumeration (descriptors, query attributes, power
 *     mode change, fDeviceInit, UIC LCC disable) is not implemented in this
 *     read-only boot path; DME_LINK_STARTUP and DEVICE_PRESENT are checked.
 *   - The HS-G4 PHY overlay tables are programmed as Linux does for the
 *     sm8150 max gear (HS-G4); runtime gear negotiation is pending.
 *   - Polled doorbell mode only (no UFSHCI interrupt controller binding).
 *   - DMA bounce/descriptor memory is supplied by the kernel glue through
 *     hw->dma_alloc/flush/invalidate (XNU IOMallocContiguous +
 *     flush_dcache64); no libc, allocation or locks are used here.
 *   - Write/flush: WRITE(10) and SYNCHRONIZE CACHE(10) use the same single
 *     UTRL/UCD slot 0 and pinned completion polling/timeout (no new timing or
 *     retry); writes require explicit sm8150_ufs_backend_set_writable(true)
 *     from the whitelist-gated portable core. No UNMAP/trim, journal, FUA or
 *     filesystem parser is implemented here.
 */
#ifndef RAPHAEL_SM8150_UFS_BACKEND_H
#define RAPHAEL_SM8150_UFS_BACKEND_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "sm8150_ufs.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Board facts mirrored from boards/raphael/board.toml [ufs] (test-synced). */
#define SM8150_UFS_RESET_REGISTER 0x77000u
#define SM8150_UFS_RESET_MASK 0x1u
#define SM8150_UFS_REG_CAPABILITIES 0x00u
#define SM8150_UFS_REG_VERSION 0x08u
#define SM8150_UFS_REG_IS 0x20u
#define SM8150_UFS_REG_IE 0x24u
#define SM8150_UFS_REG_HCS 0x30u
#define SM8150_UFS_REG_HCE 0x34u
#define SM8150_UFS_REG_UTRLBA 0x50u
#define SM8150_UFS_REG_UTRLBA_H 0x54u
#define SM8150_UFS_REG_DOORBELL 0x58u
#define SM8150_UFS_REG_UTRLCLR 0x5cu
#define SM8150_UFS_REG_UTRLRSR 0x60u
#define SM8150_UFS_REG_UTMRLBA 0x70u
#define SM8150_UFS_REG_UTMRLBA_H 0x74u
#define SM8150_UFS_REG_UTMRLRSR 0x80u
#define SM8150_UFS_REG_UIC_COMMAND 0x90u
#define SM8150_UFS_REG_UIC_ARG1 0x94u
#define SM8150_UFS_REG_UIC_ARG2 0x98u
#define SM8150_UFS_REG_UIC_ARG3 0x9cu
#define SM8150_UFS_REG_VENDOR_CFG0 0xd8u
#define SM8150_UFS_REG_VENDOR_CFG1 0xdcu
#define SM8150_UFS_REG_VENDOR_HW_VERSION 0xe4u

#define SM8150_UFS_BIT_DEVICE_PRESENT 0x1u
#define SM8150_UFS_BIT_UTRL_READY 0x2u
#define SM8150_UFS_BIT_UTMRL_READY 0x4u
#define SM8150_UFS_BIT_UIC_COMMAND_READY 0x8u
#define SM8150_UFS_BIT_CONTROLLER_ENABLE 0x1u
#define SM8150_UFS_BIT_CONTROLLER_DISABLE 0x0u
#define SM8150_UFS_BIT_IS_UTP_TRANSFER_REQ_COMPL 0x1u
#define SM8150_UFS_BIT_IS_UIC_COMMAND_COMPL 0x400u
#define SM8150_UFS_BIT_QUNIPRO_SEL 0x1u
#define SM8150_UFS_BIT_QUNIPRO_G4_SEL 0x20u
#define SM8150_UFS_BIT_UFS_PHY_SOFT_RESET 0x2u
#define SM8150_UFS_UIC_OPCODE_DME_LINK_STARTUP 0x16u
#define SM8150_UFS_UIC_RESULT_MASK 0xffu
#define SM8150_UFS_MASK_TRANSFER_REQ_SLOTS 0x1fu
#define SM8150_UFS_MASK_TASK_MGMT_SLOTS 0x7u
/* include/ufs/ufshci.h:77 MASK_64_ADDRESSING_SUPPORT (bit 24). */
#define SM8150_UFS_CAP_64_ADDRESSING 0x01000000u
#define SM8150_UFS_MAX_TRANSFER_REQ_SLOTS 32u
#define SM8150_UFS_MAX_TASK_MGMT_SLOTS 8u
#define SM8150_UFS_OCS_SUCCESS 0x0u
#define SM8150_UFS_OCS_INVALID_COMMAND_STATUS 0xfu
#define SM8150_UFS_MASK_OCS 0xfu
#define SM8150_UFS_UPIU_TRANSACTION_COMMAND 0x1u
#define SM8150_UFS_UPIU_TRANSACTION_RESPONSE 0x21u
#define SM8150_UFS_UPIU_FLAGS_READ 0x40u
#define SM8150_UFS_UPIU_FLAGS_WRITE 0x20u
#define SM8150_UFS_UPIU_FLAGS_NONE 0x0u
#define SM8150_UFS_UTP_DEVICE_TO_HOST 2u
#define SM8150_UFS_UTP_HOST_TO_DEVICE 1u
#define SM8150_UFS_UTP_NO_DATA_TRANSFER 0u
#define SM8150_UFS_SCSI_READ_10_OPCODE 0x28u
#define SM8150_UFS_SCSI_WRITE_10_OPCODE 0x2au
#define SM8150_UFS_SCSI_SYNCHRONIZE_CACHE_OPCODE 0x35u
#define SM8150_UFS_PRDT_MAX_BYTES 0x40000u
#define SM8150_UFS_HW_MAJOR_SHIFT 28u
#define SM8150_UFS_HW_MAJOR_MASK 0xfu

#define SM8150_UFS_QMP_SERDES_OFFSET 0x0u
#define SM8150_UFS_QMP_PCS_OFFSET 0xc00u
#define SM8150_UFS_QMP_TX_OFFSET 0x400u
#define SM8150_UFS_QMP_RX_OFFSET 0x600u
#define SM8150_UFS_QMP_TX2_OFFSET 0x800u
#define SM8150_UFS_QMP_RX2_OFFSET 0xa00u
#define SM8150_UFS_QMP_PCS_START_OFFSET 0x0u
#define SM8150_UFS_QMP_PCS_POWER_DOWN_CONTROL_OFFSET 0x4u
#define SM8150_UFS_QMP_PCS_SW_RESET_OFFSET 0x8u
#define SM8150_UFS_QMP_PCS_READY_STATUS_OFFSET 0x180u
#define SM8150_UFS_QMP_SW_RESET_MASK 0x1u
#define SM8150_UFS_QMP_SW_PWRDN_MASK 0x1u
#define SM8150_UFS_QMP_SERDES_START_MASK 0x1u
#define SM8150_UFS_QMP_PCS_READY_MASK 0x1u

/* Timing bounds mirrored from board.toml [ufs] (pinned Linux line sources). */
#define SM8150_UFS_HCE_ENABLE_DELAY_US 1000u
#define SM8150_UFS_HCE_DISABLE_POLL_INTERVAL_US 10u
#define SM8150_UFS_HCE_DISABLE_TIMEOUT_MS 1u
#define SM8150_UFS_HCE_ENABLE_POLL_INTERVAL_US 1000u
#define SM8150_UFS_HCE_ENABLE_POLL_COUNT 50u
#define SM8150_UFS_HCE_ENABLE_RETRIES 3u
#define SM8150_UFS_UIC_TIMEOUT_MS 500u
#define SM8150_UFS_UIC_POLL_INTERVAL_US 500u
#define SM8150_UFS_CMD_COMPLETE_POLL_INTERVAL_US 1000u
#define SM8150_UFS_CMD_COMPLETE_TIMEOUT_MS 1000u
#define SM8150_UFS_QMP_RESET_ASSERT_DELAY_US 200u
#define SM8150_UFS_QMP_RESET_DEASSERT_DELAY_US 1000u
#define SM8150_UFS_QMP_POLL_INTERVAL_US 200u
#define SM8150_UFS_QMP_READY_TIMEOUT_US 10000u

/* Derived poll bounds (integer division, no unsourced retry counts). */
#define SM8150_UFS_HCE_DISABLE_POLL_COUNT \
    ((SM8150_UFS_HCE_DISABLE_TIMEOUT_MS * 1000u) / \
     SM8150_UFS_HCE_DISABLE_POLL_INTERVAL_US)
#define SM8150_UFS_UIC_POLL_COUNT \
    ((SM8150_UFS_UIC_TIMEOUT_MS * 1000u) / SM8150_UFS_UIC_POLL_INTERVAL_US)
#define SM8150_UFS_CMD_COMPLETE_POLL_COUNT \
    ((SM8150_UFS_CMD_COMPLETE_TIMEOUT_MS * 1000u) / \
     SM8150_UFS_CMD_COMPLETE_POLL_INTERVAL_US)
#define SM8150_UFS_QMP_READY_POLL_COUNT \
    (SM8150_UFS_QMP_READY_TIMEOUT_US / SM8150_UFS_QMP_POLL_INTERVAL_US)

/*
 * Contiguous DMA layout (UFSHCI requires 1 KiB aligned UTRL/UTMRL and
 * 128 B aligned UCD; ufshcd.c:3883-3931, 3972-4002):
 *   [0x0000,0x0400) UTRL (up to 32 x 32 B descriptors)
 *   [0x0400,0x0800) UTMRL (up to 8 x 64 B descriptors)
 *   [0x1000,0x2000) UCD slot 0: 512 B command UPIU, 512 B response UPIU,
 *                   one 16 B PRDT entry (1024+16 B)
 *   [0x2000,0x42000) 256 KiB bounce buffer (PRDT_DATA_BYTE_COUNT_MAX)
 */
#define SM8150_UFS_DMA_UTRL_OFFSET 0x0000u
#define SM8150_UFS_DMA_UTMRL_OFFSET 0x0400u
#define SM8150_UFS_DMA_UCD_OFFSET 0x1000u
#define SM8150_UFS_DMA_BOUNCE_OFFSET 0x2000u
#define SM8150_UFS_BOUNCE_SIZE 0x40000u
#define SM8150_UFS_DMA_SIZE 0x42000u
#define SM8150_UFS_UTRL_ALIGN 0x400u
#define SM8150_UFS_UTMRL_ALIGN 0x400u
#define SM8150_UFS_UCD_ALIGN 128u
#define SM8150_UFS_UCD_CMD_OFFSET 0u
#define SM8150_UFS_UCD_RESPONSE_OFFSET 512u
#define SM8150_UFS_UCD_PRDT_OFFSET 1024u
#define SM8150_UFS_UPIU_SIZE 512u
#define SM8150_UFS_PRDT_ENTRY_SIZE 16u
#define SM8150_UFS_READ_CHUNK_MAX_SECTORS \
    (SM8150_UFS_BOUNCE_SIZE / SM8150_UFS_SECTOR_SIZE)

struct sm8150_ufs_qmp_entry {
    uint32_t offset;
    uint32_t value;
};

#define SM8150_UFS_QMP_SERDES_COUNT 24u
static const struct sm8150_ufs_qmp_entry sm8150_ufs_qmp_serdes[] = {
    { 0x094u, 0xd9u }, { 0x158u, 0x11u }, { 0x15cu, 0x00u },
    { 0x0a4u, 0x01u }, { 0x10cu, 0x02u }, { 0x058u, 0x0fu },
    { 0x124u, 0x00u }, { 0x1bcu, 0x11u }, { 0x0bcu, 0x82u },
    { 0x074u, 0x06u }, { 0x07cu, 0x16u }, { 0x084u, 0x36u },
    { 0x0acu, 0xffu }, { 0x0b0u, 0x0cu }, { 0x1acu, 0xacu },
    { 0x1b0u, 0x1eu }, { 0x0c4u, 0x98u }, { 0x078u, 0x06u },
    { 0x080u, 0x16u }, { 0x088u, 0x36u }, { 0x0b4u, 0x32u },
    { 0x0b8u, 0x0fu }, { 0x1b4u, 0xddu }, { 0x1b8u, 0x23u },
};
#define SM8150_UFS_QMP_TX_COUNT 6u
static const struct sm8150_ufs_qmp_entry sm8150_ufs_qmp_tx[] = {
    { 0x0d8u, 0x06u }, { 0x0dcu, 0x03u }, { 0x0e0u, 0x01u },
    { 0x0e4u, 0x00u }, { 0x084u, 0x05u }, { 0x0b8u, 0x0cu },
};
#define SM8150_UFS_QMP_HS_G4_TX_COUNT 1u
static const struct sm8150_ufs_qmp_entry sm8150_ufs_qmp_hs_g4_tx[] = {
    { 0x084u, 0x75u },
};
#define SM8150_UFS_QMP_RX_COUNT 34u
static const struct sm8150_ufs_qmp_entry sm8150_ufs_qmp_rx[] = {
    { 0x120u, 0x24u }, { 0x11cu, 0x0fu }, { 0x124u, 0x1eu },
    { 0x128u, 0x18u }, { 0x030u, 0x0au }, { 0x034u, 0x4bu },
    { 0x044u, 0xf1u }, { 0x03cu, 0x80u }, { 0x048u, 0x80u },
    { 0x008u, 0x0cu }, { 0x014u, 0x04u }, { 0x080u, 0x1bu },
    { 0x0ecu, 0x06u }, { 0x0f0u, 0x04u }, { 0x0f4u, 0x1du },
    { 0x114u, 0x00u }, { 0x100u, 0x10u }, { 0x0f8u, 0xc0u },
    { 0x0fcu, 0x00u }, { 0x170u, 0x36u }, { 0x174u, 0x36u },
    { 0x178u, 0xf6u }, { 0x17cu, 0x3bu }, { 0x180u, 0x3du },
    { 0x184u, 0xe0u }, { 0x188u, 0xc8u }, { 0x18cu, 0xc8u },
    { 0x190u, 0x3bu }, { 0x194u, 0xb1u }, { 0x198u, 0xe0u },
    { 0x19cu, 0xc8u }, { 0x1a0u, 0xc8u }, { 0x1a4u, 0x3bu },
    { 0x1a8u, 0xb1u },
};
#define SM8150_UFS_QMP_HS_G4_RX_COUNT 16u
static const struct sm8150_ufs_qmp_entry sm8150_ufs_qmp_hs_g4_rx[] = {
    { 0x034u, 0x5au }, { 0x048u, 0x81u }, { 0x008u, 0x0eu },
    { 0x080u, 0x6fu }, { 0x100u, 0x20u }, { 0x0f8u, 0x80u },
    { 0x0fcu, 0x01u }, { 0x170u, 0x3fu }, { 0x174u, 0xffu },
    { 0x178u, 0xffu }, { 0x17cu, 0x7fu }, { 0x180u, 0x6cu },
    { 0x184u, 0x6du }, { 0x188u, 0x6du }, { 0x18cu, 0xedu },
    { 0x194u, 0x3cu },
};
#define SM8150_UFS_QMP_PCS_COUNT 7u
static const struct sm8150_ufs_qmp_entry sm8150_ufs_qmp_pcs[] = {
    { 0x158u, 0x6du }, { 0x030u, 0x0au }, { 0x038u, 0x02u },
    { 0x1d8u, 0x43u }, { 0x124u, 0x1fu }, { 0x150u, 0xffu },
    { 0x1e0u, 0x02u },
};
#define SM8150_UFS_QMP_HS_G4_PCS_COUNT 2u
static const struct sm8150_ufs_qmp_entry sm8150_ufs_qmp_hs_g4_pcs[] = {
    { 0x030u, 0x10u }, { 0x060u, 0x0au },
};

enum sm8150_ufs_backend_status {
    SM8150_UFS_BACKEND_OK = 0,
    SM8150_UFS_BACKEND_ERR_INVALID_ARGUMENT,
    SM8150_UFS_BACKEND_ERR_NOT_INITIALIZED,
    SM8150_UFS_BACKEND_ERR_CONFIG,
    SM8150_UFS_BACKEND_ERR_DMA,
    SM8150_UFS_BACKEND_ERR_DELAY,
    SM8150_UFS_BACKEND_ERR_RESET,
    SM8150_UFS_BACKEND_ERR_PHY,
    SM8150_UFS_BACKEND_ERR_CONTROLLER,
    SM8150_UFS_BACKEND_ERR_TIMEOUT,
    SM8150_UFS_BACKEND_ERR_UIC,
    SM8150_UFS_BACKEND_ERR_TRANSPORT,
    SM8150_UFS_BACKEND_ERR_OUT_OF_RANGE,
    SM8150_UFS_BACKEND_ERR_BUFFER_TOO_SMALL,
    SM8150_UFS_BACKEND_ERR_WRITE_PROTECTED,
};

struct sm8150_ufs_backend_hw {
    void *ctx;
    uint32_t controller_size;
    uint32_t phy_size;
    int (*delay_us)(void *ctx, uint32_t microseconds);
    int (*reset_core)(void *ctx, bool assert_reset);
    int (*power_on)(void *ctx, bool on);
    int (*dma_alloc)(void *ctx, size_t size, void **va, uint64_t *pa);
    void (*dma_free)(void *ctx, void *va, size_t size);
    int (*dma_flush)(void *ctx, uint64_t pa, size_t size);
    int (*dma_invalidate)(void *ctx, uint64_t pa, size_t size);
    int (*ctrl_read)(void *ctx, uint32_t offset, uint32_t *value);
    int (*ctrl_write)(void *ctx, uint32_t offset, uint32_t value);
    int (*phy_read)(void *ctx, uint32_t offset, uint32_t *value);
    int (*phy_write)(void *ctx, uint32_t offset, uint32_t value);
};

struct sm8150_ufs_backend_state {
    uint8_t initialized;
    uint8_t writable;
    uint8_t reserved[2];
    struct sm8150_ufs_backend_hw hw;
    void *dma_va;
    uint64_t dma_pa;
    uint32_t dma_size;
    uint32_t capabilities;
    uint32_t version;
    uint32_t nutrs;
    uint32_t nutmrs;
    uint32_t last_ocs;
    uint32_t last_status;
    uint32_t last_response;
    uint32_t command_count;
};

/*
 * Allocate DMA memory through hw->dma_alloc, run the sourced reset/QMP
 * PHY/UFSHCI HCE/DME link startup/make-operational sequence once, and leave
 * the controller ready for polled sector transfers. hw->dma_free is required:
 * any init failure after a successful dma_alloc releases the exact allocation
 * (va, size) via hw->dma_free before returning, and CAP_64AS=0 additionally
 * requires the whole block's last byte to be <= UINT32_MAX (ufshcd.c:10310-10316).
 * On failure the state is left uninitialized and the first failing step's
 * status is returned. Normal deinit keeps its existing lifecycle and only
 * clears state (no DMA release). Writes remain locked until
 * sm8150_ufs_backend_set_writable(true).
 */
enum sm8150_ufs_backend_status sm8150_ufs_backend_init(
    struct sm8150_ufs_backend_state *state,
    const struct sm8150_ufs_backend_hw *hw);
void sm8150_ufs_backend_deinit(struct sm8150_ufs_backend_state *state);

/*
 * Read sector_count 4096-byte sectors starting at 32-bit device LBA into
 * buffer using polled SCSI READ(10) commands (up to 64 sectors / 256 KiB per
 * command, split into sequential commands). All bounds, alignment, buffer and
 * overflow checks happen before the controller is addressed; failures stop
 * immediately without retry. Returns WRITE_PROTECTED for the write sibling.
 */
enum sm8150_ufs_backend_status sm8150_ufs_backend_read_sectors(
    struct sm8150_ufs_backend_state *state, uint64_t lba,
    uint32_t sector_count, void *buffer, size_t buffer_size);
/*
 * Explicit transfer-write unlock/lock. Setting writable=true requires an
 * initialized state; false always re-locks and is safe on any state. The
 * portable root core is the only caller that unlocks (after whitelist and
 * geometry validation). Deinit re-locks.
 */
enum sm8150_ufs_backend_status sm8150_ufs_backend_set_writable(
    struct sm8150_ufs_backend_state *state, bool writable);

/*
 * Write sector_count 4096-byte sectors starting at 32-bit device LBA from
 * buffer using polled SCSI WRITE(10) commands (up to 64 sectors / 256 KiB per
 * command, sequential). Locked or uninitialized states return WRITE_PROTECTED
 * / NOT_INITIALIZED before any MMIO; LBA/count/buffer validation mirrors
 * reads (32-bit LBA overflow rejected). Backend/DMA/OCS/status/residual/
 * timeout failures propagate without retry.
 */
enum sm8150_ufs_backend_status sm8150_ufs_backend_write_sectors(
    struct sm8150_ufs_backend_state *state, uint64_t lba,
    uint32_t sector_count, const void *buffer, size_t buffer_size);

/*
 * Durability flush: issue polled SCSI SYNCHRONIZE CACHE(10) with no data
 * transfer (UTP_NO_DATA_TRANSFER / UPIU_FLAGS_NONE, PRDT length 0), flush/
 * invalidate descriptors around the doorbell and propagate every
 * DMA/controller/OCS/status/residual/timeout failure. Requires initialized
 * and writable state (otherwise WRITE_PROTECTED/NOT_INITIALIZED).
 */
enum sm8150_ufs_backend_status sm8150_ufs_backend_flush(
    struct sm8150_ufs_backend_state *state);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_SM8150_UFS_BACKEND_H */
