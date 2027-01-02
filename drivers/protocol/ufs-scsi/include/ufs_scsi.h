/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable UFS SCSI CDB construction, UPIU SCSI command request packing and
 * UTRD OCS / UPIU response / fixed-format sense evaluation for raphael-ios18
 * (T-M2-23).
 *
 * Pure C11, freestanding: no MMIO, no allocation, no libc calls. This core
 * never touches a UFS host controller or UTRD; callers copy the 32-byte
 * request UPIU into their own request descriptor and pass the controller's
 * OCS nibble plus the 52-byte response UPIU back in.
 *
 * Protocol sources (pinned Linux in pins/linux-reference.toml, mainline
 * commit adc218676eef25575469234709c2d87185ca223a):
 *   - include/scsi/scsi_proto.h:20,22,33,48,49,50,61,112,114,125,128,202-212
 *     SCSI opcodes and SAM status values.
 *   - drivers/scsi/scsi_scan.c:675-680,701-703 INQUIRY 6-byte CDB layout
 *     (opcode 0x12 at byte 0, allocation length at byte 4; default 36).
 *   - include/uapi/scsi/scsi_bsg_ufs.h:17,62-94,151-154,163-170
 *     12-byte UTP UPIU header, 16-byte CDB, exp_data_transfer_len BE32 at
 *     request UPIU offset 12..15, CDB at offset 16..31 (32-byte command
 *     UPIU).
 *   - include/ufs/ufs.h:23,31,35-42,85,94,475,513-518,526-529
 *     UFS_SENSE_SIZE = 18, standard LUN 0x00..0x7f (W-LUN rejected),
 *     UPIU_TRANSACTION_COMMAND = 0x01, UPIU_TRANSACTION_RESPONSE = 0x21,
 *     UPIU_COMMAND_SET_TYPE_SCSI = 0x0, 52-byte SCSI response UPIU layout
 *     (residual BE32 at 12..15, sense_data_len BE16 at 32..33, sense_data
 *     at 34..51).
 *   - include/ufs/ufshci.h:446-464 MASK_OCS = 0x0f and OCS_SUCCESS = 0x0.
 *
 * Same-device reference mechanics: hackios-raphael/kernel/bsd/dev/
 * hakios.ufshc.c:117-120,255-258,268,274,286-289,333-349,351-361. That
 * reference is a read-only whitelist controller; this module additionally
 * supports WRITE directions, validates capacity/xfer bounds supplied by the
 * caller and classifies response outcomes.
 */
#ifndef RAPHAEL_UFS_SCSI_H
#define RAPHAEL_UFS_SCSI_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Fixed protocol sizes. */
#define UFS_SCSI_CDB_SIZE 16u
#define UFS_SCSI_UPIU_HEADER_SIZE 12u
#define UFS_SCSI_UPIU_COMMAND_SIZE 32u
#define UFS_SCSI_UPIU_RESPONSE_MIN_SIZE 52u
#define UFS_SCSI_SENSE_SIZE 18u

/* Standard LUN range 0x00..0x7f (ufs.h:35-42). W-LUNs are rejected. */
#define UFS_SCSI_LUN_MAX 0x7Fu

/* UPIU header fields and byte offsets (scsi_bsg_ufs.h:62-94,151-170). */
#define UFS_SCSI_UPIU_TRANSACTION_COMMAND 0x01u
#define UFS_SCSI_UPIU_TRANSACTION_RESPONSE 0x21u
#define UFS_SCSI_UPIU_COMMAND_SET_TYPE_SCSI 0x00u
#define UFS_SCSI_UPIU_FLAG_READ 0x40u
#define UFS_SCSI_UPIU_FLAG_WRITE 0x20u
#define UFS_SCSI_UPIU_OFF_TASK_TAG 3u
#define UFS_SCSI_UPIU_OFF_CMD_SET_TYPE 4u
#define UFS_SCSI_UPIU_OFF_RESPONSE 6u
#define UFS_SCSI_UPIU_OFF_STATUS 7u
#define UFS_SCSI_UPIU_OFF_EXP_DATA_TRANSFER_LEN 12u
#define UFS_SCSI_UPIU_OFF_CDB 16u
#define UFS_SCSI_UPIU_OFF_RESIDUAL 12u
#define UFS_SCSI_UPIU_OFF_SENSE_LEN 32u
#define UFS_SCSI_UPIU_OFF_SENSE_DATA 34u

/* UTRD OCS status field (ufshci.h:448,463). */
#define UFS_SCSI_OCS_SUCCESS 0x0u
#define UFS_SCSI_OCS_MASK 0x0Fu

/* SCSI opcodes (scsi_proto.h:20,22,33,48,49,50,61,112,114,125,128). */
#define UFS_SCSI_OP_TEST_UNIT_READY 0x00u
#define UFS_SCSI_OP_REQUEST_SENSE 0x03u
#define UFS_SCSI_OP_INQUIRY 0x12u
#define UFS_SCSI_OP_READ_CAPACITY_10 0x25u
#define UFS_SCSI_OP_READ_10 0x28u
#define UFS_SCSI_OP_WRITE_10 0x2Au
#define UFS_SCSI_OP_SYNCHRONIZE_CACHE_10 0x35u
#define UFS_SCSI_OP_READ_16 0x88u
#define UFS_SCSI_OP_WRITE_16 0x8Au
#define UFS_SCSI_OP_SERVICE_ACTION_IN_16 0x9Eu
#define UFS_SCSI_SAI_READ_CAPACITY_16 0x10u

/* SAM SCSI status values (scsi_proto.h:202-212). */
#define UFS_SCSI_STATUS_GOOD 0x00u
#define UFS_SCSI_STATUS_CHECK_CONDITION 0x02u
#define UFS_SCSI_STATUS_BUSY 0x08u
#define UFS_SCSI_STATUS_RESERVATION_CONFLICT 0x18u
#define UFS_SCSI_STATUS_TASK_SET_FULL 0x28u

/* SCSI sense keys used by callers (SPC fixed sense format). */
#define UFS_SCSI_SENSE_KEY_NO_SENSE 0x0u
#define UFS_SCSI_SENSE_KEY_NOT_READY 0x2u
#define UFS_SCSI_SENSE_KEY_MEDIUM_ERROR 0x3u
#define UFS_SCSI_SENSE_KEY_ILLEGAL_REQUEST 0x5u
#define UFS_SCSI_SENSE_KEY_UNIT_ATTENTION 0x6u

/* Parameter bounds from the task contract. */
#define UFS_SCSI_MIN_ALLOC_LEN 1u
#define UFS_SCSI_MAX_ALLOC_LEN 255u
#define UFS_SCSI_RC10_XFER_BYTES 8u
#define UFS_SCSI_RC16_MIN_ALLOC_LEN 32u
#define UFS_SCSI_RC16_MAX_ALLOC_LEN 4096u
#define UFS_SCSI_MAX_XFER_BYTES 0xFFFFFFFFu

enum ufs_scsi_direction {
    UFS_SCSI_DIR_NONE = 0,
    UFS_SCSI_DIR_READ = 1,
    UFS_SCSI_DIR_WRITE = 2
};

/* Return codes. Hard failures never modify any output buffer/struct. */
enum ufs_scsi_status {
    UFS_SCSI_OK = 0,
    UFS_SCSI_ERR_ARG = -1,         /* NULL required pointer */
    UFS_SCSI_ERR_LUN = -2,         /* lun > UFS_SCSI_LUN_MAX */
    UFS_SCSI_ERR_PARAM = -3,       /* invalid field value (alloc_len, ...) */
    UFS_SCSI_ERR_RANGE = -4,       /* LBA/block/xfer/capacity bound error */
    UFS_SCSI_ERR_DIR = -5,         /* invalid direction or dir/xfer mismatch */
    UFS_SCSI_ERR_LEN = -6,         /* buffer too short / output cap < 32 */
    UFS_SCSI_ERR_TRANSACTION = -7, /* (rsp[0] & 0x3f) != 0x21 */
    UFS_SCSI_ERR_COMMAND_SET = -8, /* (rsp[4] & 0x0f) != 0 */
    UFS_SCSI_ERR_SENSE_LEN = -9,   /* sense_data_len > 18 */
    UFS_SCSI_ERR_TAG = -10         /* expected task tag mismatch */
};

enum ufs_scsi_sense_status {
    UFS_SCSI_SENSE_OK = 0,
    UFS_SCSI_SENSE_ERR_ARG = -1,
    UFS_SCSI_SENSE_ERR_UNSUPPORTED_FORMAT = -2, /* not fixed 0x70/0x71 */
    UFS_SCSI_SENSE_ERR_TRUNCATED = -3           /* data_len < 8 or total > len */
};

enum ufs_scsi_outcome {
    UFS_SCSI_OUTCOME_SUCCESS = 0,
    UFS_SCSI_OUTCOME_OCS_ERROR = 1,
    UFS_SCSI_OUTCOME_UPIU_ERROR = 2,
    UFS_SCSI_OUTCOME_SCSI_CHECK_CONDITION = 3,
    UFS_SCSI_OUTCOME_SCSI_STATUS_OTHER = 4
};

struct ufs_scsi_sense {
    uint8_t response_code; /* data[0] & 0x7f: 0x70 or 0x71 */
    uint8_t sense_key;     /* data[2] & 0x0f */
    uint32_t information;  /* BE32 data[3..6] (32-bit information field) */
    bool has_asc;          /* data[7] (add_len) >= 5, i.e. total >= 13 */
    uint8_t asc;           /* data[12] when has_asc, else 0 */
    uint8_t ascq;          /* data[13] when has_asc, else 0 */
};

struct ufs_scsi_response {
    uint8_t task_tag;       /* rsp[3] */
    uint8_t ocs;            /* ocs_raw & 0x0f */
    uint8_t response;       /* rsp[6] */
    uint8_t status;         /* rsp[7] */
    uint32_t residual_bytes;/* BE32 rsp[12..15] */
    uint16_t sense_len;     /* BE16 rsp[32..33] */
    enum ufs_scsi_outcome outcome;
    bool short_transfer;    /* residual_bytes > 0 */
    bool is_clean_success;  /* outcome == SUCCESS && !short_transfer */
    bool sense_valid;       /* CHECK CONDITION + fixed sense parsed OK */
    struct ufs_scsi_sense sense;
};

/*
 * CDB constructors. Every function writes all 16 bytes of out_cdb (first
 * zeroing them, then filling the command bytes) and returns the command
 * length through *out_cdb_size so the 16-byte buffer can be placed directly
 * at UPIU offset 16..31. On any error no output is modified.
 * All lengths/alloc_len parameters are byte counts.
 */

/* TEST_UNIT_READY (6 bytes): opcode 0x00, all other bytes zero. */
int ufs_scsi_build_tur(uint8_t out_cdb[UFS_SCSI_CDB_SIZE],
                       uint8_t *out_cdb_size);

/* REQUEST_SENSE (6 bytes): opcode 0x03, cdb[4] = alloc_len (1..255). */
int ufs_scsi_build_request_sense(uint8_t out_cdb[UFS_SCSI_CDB_SIZE],
                                 uint8_t *out_cdb_size, uint32_t alloc_len);

/*
 * INQUIRY (6 bytes): opcode 0x12, cdb[1] = evpd ? 1 : 0, cdb[2] = page_code,
 * cdb[4] = alloc_len (1..255). A non-zero page_code is only valid with
 * evpd != false; evpd == false requires page_code == 0.
 */
int ufs_scsi_build_inquiry(uint8_t out_cdb[UFS_SCSI_CDB_SIZE],
                           uint8_t *out_cdb_size, bool evpd,
                           uint8_t page_code, uint32_t alloc_len);

/*
 * READ_CAPACITY(10) (10 bytes): opcode 0x25, BE32 lba at cdb[2..5],
 * cdb[8] = pmi (only 0 or 1 accepted). The expected UPIU transfer length is
 * fixed 8 bytes, direction READ.
 */
int ufs_scsi_build_read_capacity10(uint8_t out_cdb[UFS_SCSI_CDB_SIZE],
                                   uint8_t *out_cdb_size, uint32_t lba,
                                   uint32_t pmi);

/*
 * READ_CAPACITY(16) = SERVICE_ACTION_IN(16) with service action 0x10
 * (16 bytes): opcode 0x9e, cdb[1] = 0x10, BE64 lba at cdb[2..9], BE32
 * alloc_len at cdb[10..13] in 32..4096. Expected transfer is alloc_len
 * bytes (standard parameter data is 32 bytes), direction READ.
 */
int ufs_scsi_build_read_capacity16(uint8_t out_cdb[UFS_SCSI_CDB_SIZE],
                                   uint8_t *out_cdb_size, uint64_t lba,
                                   uint32_t alloc_len);

/* SYNCHRONIZE_CACHE(10) (10 bytes): opcode 0x35, all other bytes zero. */
int ufs_scsi_build_synchronize_cache10(uint8_t out_cdb[UFS_SCSI_CDB_SIZE],
                                       uint8_t *out_cdb_size);

/*
 * READ(10)/WRITE(10) and READ(16)/WRITE(16) (10 or 16 bytes).
 *   - is_write selects 0x2a/0x8a, otherwise 0x28/0x88; out_dir is
 *     READ for reads and WRITE for writes.
 *   - sector_size must be non-zero and a power of two.
 *   - blocks must be >= 1; the 10-byte form requires blocks <= 0xffff and
 *     lba + blocks - 1 <= 0xffffffff (the 16-byte form stores a BE64 LBA and
 *     a BE32 block count).
 *   - If capacity_lbas != 0, requires lba < capacity_lbas and
 *     blocks <= capacity_lbas - lba (no overflowing lba + blocks sum).
 *   - xfer = (uint64_t)blocks * sector_size must be <= 0xffffffff and is
 *     returned through *out_xfer_bytes for the command UPIU.
 * On error out_cdb, out_cdb_size, out_dir and out_xfer_bytes are untouched.
 */
int ufs_scsi_build_rw(uint8_t out_cdb[UFS_SCSI_CDB_SIZE],
                      uint8_t *out_cdb_size, bool is_write, bool use_16,
                      uint64_t lba, uint32_t blocks, uint32_t sector_size,
                      uint64_t capacity_lbas, enum ufs_scsi_direction *out_dir,
                      uint32_t *out_xfer_bytes);

/*
 * Build a 32-byte SCSI command request UPIU:
 *   [0] = 0x01, [1] = READ 0x40 / WRITE 0x20 / NONE 0x00,
 *   [2] = lun (<= 0x7f), [3] = task_tag, [4] = 0 (SCSI command set, iid 0),
 *   [12..15] = BE32 xfer_len_bytes, [16..31] = cdb, all other bytes zero.
 * dir == NONE requires xfer_len_bytes == 0; READ/WRITE require non-zero
 * xfer_len_bytes. Fails without modifying out (any of out_cap bytes) on
 * bad arguments, insufficient out_cap (< 32), lun > 0x7f, invalid direction
 * or direction/length mismatch.
 */
int ufs_scsi_build_command_upiu(uint8_t *out, size_t out_cap, uint8_t lun,
                                uint8_t task_tag,
                                enum ufs_scsi_direction dir,
                                uint32_t xfer_len_bytes,
                                const uint8_t cdb[UFS_SCSI_CDB_SIZE]);

/*
 * Evaluate a UTRD completion (ocs_raw) and a SCSI response UPIU.
 *
 * Hard validation (returns a non-zero error and leaves *out_res untouched):
 *   - NULL rsp/out_res -> ERR_ARG; rsp_len < 52 -> ERR_LEN;
 *   - (rsp[0] & 0x3f) != 0x21 -> ERR_TRANSACTION;
 *   - (rsp[4] & 0x0f) != 0 -> ERR_COMMAND_SET;
 *   - BE16(rsp[32..33]) > 18 -> ERR_SENSE_LEN;
 *   - check_task_tag && rsp[3] != expected_task_tag -> ERR_TAG.
 *
 * When the buffer and header format are valid the function returns OK and
 * fills *out_res, including for failed outcomes (so callers keep the sense):
 * outcome priority OCS > UPIU response > SCSI status:
 *   ocs != 0                  -> OUTCOME_OCS_ERROR
 *   ocs == 0, response != 0   -> OUTCOME_UPIU_ERROR
 *   ... status == 0x00        -> OUTCOME_SUCCESS
 *   ... status == 0x02        -> OUTCOME_SCSI_CHECK_CONDITION
 *   ... other status          -> OUTCOME_SCSI_STATUS_OTHER
 * residual_bytes > 0 sets short_transfer (does not change outcome);
 * is_clean_success = (outcome == SUCCESS && !short_transfer).
 * For CHECK CONDITION the sense bytes rsp[34..34+sense_len-1] are parsed as
 * fixed sense; a parse failure only clears sense_valid and zeroes sense.
 */
int ufs_scsi_evaluate_response(const uint8_t *rsp, size_t rsp_len,
                               uint8_t ocs_raw, bool check_task_tag,
                               uint8_t expected_task_tag,
                               struct ufs_scsi_response *out_res);

/*
 * Parse fixed-format SCSI sense data:
 *   - NULL data/out -> SENSE_ERR_ARG;
 *   - data_len < 8 -> SENSE_ERR_TRUNCATED;
 *   - (data[0] & 0x7f) must be 0x70 or 0x71 else
 *     SENSE_ERR_UNSUPPORTED_FORMAT (descriptor format 0x72/0x73 is not
 *     guessed);
 *   - add_len = data[7], total = 8 + add_len; total > data_len ->
 *     SENSE_ERR_TRUNCATED;
 *   - sense_key = data[2] & 0x0f, information = BE32(data[3..6]);
 *   - add_len >= 5 -> has_asc = true, asc = data[12] (guaranteed by
 *     total >= 13 <= data_len), ascq = data[13] when data_len >= 14 and 0
 *     otherwise (total == 13 does not contain byte 13); add_len < 5 gives
 *     has_asc = false and asc = ascq = 0.
 * On error *out is untouched.
 */
int ufs_scsi_parse_sense_fixed(const uint8_t *data, size_t data_len,
                               struct ufs_scsi_sense *out_sense);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_UFS_SCSI_H */
