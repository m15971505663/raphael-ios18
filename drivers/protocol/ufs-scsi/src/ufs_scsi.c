/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable UFS SCSI CDB construction, UPIU SCSI command request packing and
 * response/sense evaluation (T-M2-23).
 *
 * Freestanding C11: only ufs_scsi.h is included, memory clearing/copying is
 * done with hand-written byte loops so a -ffreestanding -fno-builtin -O2
 * object carries zero undefined symbols. No globals, no allocation, no
 * recursion.
 *
 * Byte layouts follow pinned Linux mainline commit
 * adc218676eef25575469234709c2d87185ca223a:
 *   - include/scsi/scsi_proto.h:20-128,202-212;
 *   - drivers/scsi/scsi_scan.c:675-680,701-703 (INQUIRY);
 *   - include/uapi/scsi/scsi_bsg_ufs.h:17,62-94,151-170 (UPIU header/cmd);
 *   - include/ufs/ufs.h:23,31,35-42,85,94,475,513-529 (response UPIU);
 *   - include/ufs/ufshci.h:446-464 (OCS field).
 */
#include "ufs_scsi.h"

static void scsi_zero_bytes(uint8_t *p, size_t n)
{
    size_t i;

    for (i = 0u; i < n; i++) {
        p[i] = 0u;
    }
}

static void scsi_copy_bytes(uint8_t *dst, const uint8_t *src, size_t n)
{
    size_t i;

    for (i = 0u; i < n; i++) {
        dst[i] = src[i];
    }
}

static void scsi_put_be16(uint8_t *p, uint16_t v)
{
    p[0] = (uint8_t)(v >> 8);
    p[1] = (uint8_t)(v & 0xFFu);
}

static void scsi_put_be32(uint8_t *p, uint32_t v)
{
    p[0] = (uint8_t)(v >> 24);
    p[1] = (uint8_t)((v >> 16) & 0xFFu);
    p[2] = (uint8_t)((v >> 8) & 0xFFu);
    p[3] = (uint8_t)(v & 0xFFu);
}

static void scsi_put_be64(uint8_t *p, uint64_t v)
{
    p[0] = (uint8_t)(v >> 56);
    p[1] = (uint8_t)((v >> 48) & 0xFFu);
    p[2] = (uint8_t)((v >> 40) & 0xFFu);
    p[3] = (uint8_t)((v >> 32) & 0xFFu);
    p[4] = (uint8_t)((v >> 24) & 0xFFu);
    p[5] = (uint8_t)((v >> 16) & 0xFFu);
    p[6] = (uint8_t)((v >> 8) & 0xFFu);
    p[7] = (uint8_t)(v & 0xFFu);
}

static uint32_t scsi_get_be32(const uint8_t *p)
{
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) |
           ((uint32_t)p[2] << 8) | (uint32_t)p[3];
}

static uint16_t scsi_get_be16(const uint8_t *p)
{
    return (uint16_t)(((uint16_t)p[0] << 8) | (uint16_t)p[1]);
}

static int scsi_check_cdb_out(uint8_t *out_cdb, uint8_t *out_cdb_size)
{
    if (out_cdb == (uint8_t *)0 || out_cdb_size == (uint8_t *)0) {
        return UFS_SCSI_ERR_ARG;
    }
    return UFS_SCSI_OK;
}

int ufs_scsi_build_tur(uint8_t out_cdb[UFS_SCSI_CDB_SIZE],
                       uint8_t *out_cdb_size)
{
    int rc = scsi_check_cdb_out(out_cdb, out_cdb_size);

    if (rc != UFS_SCSI_OK) {
        return rc;
    }
    scsi_zero_bytes(out_cdb, UFS_SCSI_CDB_SIZE);
    out_cdb[0] = UFS_SCSI_OP_TEST_UNIT_READY;
    *out_cdb_size = 6u;
    return UFS_SCSI_OK;
}

int ufs_scsi_build_request_sense(uint8_t out_cdb[UFS_SCSI_CDB_SIZE],
                                 uint8_t *out_cdb_size, uint32_t alloc_len)
{
    int rc = scsi_check_cdb_out(out_cdb, out_cdb_size);

    if (rc != UFS_SCSI_OK) {
        return rc;
    }
    if (alloc_len < UFS_SCSI_MIN_ALLOC_LEN ||
        alloc_len > UFS_SCSI_MAX_ALLOC_LEN) {
        return UFS_SCSI_ERR_PARAM;
    }
    scsi_zero_bytes(out_cdb, UFS_SCSI_CDB_SIZE);
    out_cdb[0] = UFS_SCSI_OP_REQUEST_SENSE;
    out_cdb[3] = 0u;
    out_cdb[4] = (uint8_t)alloc_len;
    *out_cdb_size = 6u;
    return UFS_SCSI_OK;
}

int ufs_scsi_build_inquiry(uint8_t out_cdb[UFS_SCSI_CDB_SIZE],
                           uint8_t *out_cdb_size, bool evpd,
                           uint8_t page_code, uint32_t alloc_len)
{
    int rc = scsi_check_cdb_out(out_cdb, out_cdb_size);

    if (rc != UFS_SCSI_OK) {
        return rc;
    }
    if (alloc_len < UFS_SCSI_MIN_ALLOC_LEN ||
        alloc_len > UFS_SCSI_MAX_ALLOC_LEN) {
        return UFS_SCSI_ERR_PARAM;
    }
    if (!evpd && page_code != 0u) {
        return UFS_SCSI_ERR_PARAM;
    }
    scsi_zero_bytes(out_cdb, UFS_SCSI_CDB_SIZE);
    out_cdb[0] = UFS_SCSI_OP_INQUIRY;
    out_cdb[1] = evpd ? 1u : 0u;
    out_cdb[2] = page_code;
    out_cdb[3] = 0u;
    out_cdb[4] = (uint8_t)alloc_len;
    *out_cdb_size = 6u;
    return UFS_SCSI_OK;
}

int ufs_scsi_build_read_capacity10(uint8_t out_cdb[UFS_SCSI_CDB_SIZE],
                                   uint8_t *out_cdb_size, uint32_t lba,
                                   uint32_t pmi)
{
    int rc = scsi_check_cdb_out(out_cdb, out_cdb_size);

    if (rc != UFS_SCSI_OK) {
        return rc;
    }
    if (pmi > 1u) {
        return UFS_SCSI_ERR_PARAM;
    }
    scsi_zero_bytes(out_cdb, UFS_SCSI_CDB_SIZE);
    out_cdb[0] = UFS_SCSI_OP_READ_CAPACITY_10;
    scsi_put_be32(out_cdb + 2, lba);
    out_cdb[8] = (uint8_t)pmi;
    *out_cdb_size = 10u;
    return UFS_SCSI_OK;
}

int ufs_scsi_build_read_capacity16(uint8_t out_cdb[UFS_SCSI_CDB_SIZE],
                                   uint8_t *out_cdb_size, uint64_t lba,
                                   uint32_t alloc_len)
{
    int rc = scsi_check_cdb_out(out_cdb, out_cdb_size);

    if (rc != UFS_SCSI_OK) {
        return rc;
    }
    if (alloc_len < UFS_SCSI_RC16_MIN_ALLOC_LEN ||
        alloc_len > UFS_SCSI_RC16_MAX_ALLOC_LEN) {
        return UFS_SCSI_ERR_PARAM;
    }
    scsi_zero_bytes(out_cdb, UFS_SCSI_CDB_SIZE);
    out_cdb[0] = UFS_SCSI_OP_SERVICE_ACTION_IN_16;
    out_cdb[1] = UFS_SCSI_SAI_READ_CAPACITY_16;
    scsi_put_be64(out_cdb + 2, lba);
    scsi_put_be32(out_cdb + 10, alloc_len);
    *out_cdb_size = 16u;
    return UFS_SCSI_OK;
}

int ufs_scsi_build_synchronize_cache10(uint8_t out_cdb[UFS_SCSI_CDB_SIZE],
                                       uint8_t *out_cdb_size)
{
    int rc = scsi_check_cdb_out(out_cdb, out_cdb_size);

    if (rc != UFS_SCSI_OK) {
        return rc;
    }
    scsi_zero_bytes(out_cdb, UFS_SCSI_CDB_SIZE);
    out_cdb[0] = UFS_SCSI_OP_SYNCHRONIZE_CACHE_10;
    *out_cdb_size = 10u;
    return UFS_SCSI_OK;
}

int ufs_scsi_build_rw(uint8_t out_cdb[UFS_SCSI_CDB_SIZE],
                      uint8_t *out_cdb_size, bool is_write, bool use_16,
                      uint64_t lba, uint32_t blocks, uint32_t sector_size,
                      uint64_t capacity_lbas, enum ufs_scsi_direction *out_dir,
                      uint32_t *out_xfer_bytes)
{
    uint64_t xfer;
    uint64_t last_lba;
    int rc = scsi_check_cdb_out(out_cdb, out_cdb_size);

    if (rc != UFS_SCSI_OK) {
        return rc;
    }
    if (out_dir == (enum ufs_scsi_direction *)0 ||
        out_xfer_bytes == (uint32_t *)0) {
        return UFS_SCSI_ERR_ARG;
    }
    if (sector_size == 0u ||
        (sector_size & (sector_size - 1u)) != 0u) {
        return UFS_SCSI_ERR_PARAM;
    }
    if (blocks == 0u) {
        return UFS_SCSI_ERR_PARAM;
    }
    if (!use_16) {
        if (blocks > 0xFFFFu || lba > 0xFFFFFFFFULL) {
            return UFS_SCSI_ERR_RANGE;
        }
        last_lba = lba + (uint64_t)blocks - 1ULL;
        if (last_lba > 0xFFFFFFFFULL) {
            return UFS_SCSI_ERR_RANGE;
        }
    }
    if (capacity_lbas > 0u) {
        if (lba >= capacity_lbas) {
            return UFS_SCSI_ERR_RANGE;
        }
        if ((uint64_t)blocks > capacity_lbas - lba) {
            return UFS_SCSI_ERR_RANGE;
        }
    }
    xfer = (uint64_t)blocks * (uint64_t)sector_size;
    if (xfer > (uint64_t)UFS_SCSI_MAX_XFER_BYTES) {
        return UFS_SCSI_ERR_RANGE;
    }

    scsi_zero_bytes(out_cdb, UFS_SCSI_CDB_SIZE);
    if (use_16) {
        out_cdb[0] = is_write ? UFS_SCSI_OP_WRITE_16 : UFS_SCSI_OP_READ_16;
        scsi_put_be64(out_cdb + 2, lba);
        scsi_put_be32(out_cdb + 10, blocks);
        *out_cdb_size = 16u;
    } else {
        out_cdb[0] = is_write ? UFS_SCSI_OP_WRITE_10 : UFS_SCSI_OP_READ_10;
        scsi_put_be32(out_cdb + 2, (uint32_t)lba);
        scsi_put_be16(out_cdb + 7, (uint16_t)blocks);
        *out_cdb_size = 10u;
    }
    *out_dir = is_write ? UFS_SCSI_DIR_WRITE : UFS_SCSI_DIR_READ;
    *out_xfer_bytes = (uint32_t)xfer;
    return UFS_SCSI_OK;
}

int ufs_scsi_build_command_upiu(uint8_t *out, size_t out_cap, uint8_t lun,
                                uint8_t task_tag,
                                enum ufs_scsi_direction dir,
                                uint32_t xfer_len_bytes,
                                const uint8_t cdb[UFS_SCSI_CDB_SIZE])
{
    uint8_t flags;

    if (out == (uint8_t *)0 || cdb == (const uint8_t *)0) {
        return UFS_SCSI_ERR_ARG;
    }
    if (out_cap < UFS_SCSI_UPIU_COMMAND_SIZE) {
        return UFS_SCSI_ERR_LEN;
    }
    if (lun > UFS_SCSI_LUN_MAX) {
        return UFS_SCSI_ERR_LUN;
    }
    switch (dir) {
    case UFS_SCSI_DIR_NONE:
        if (xfer_len_bytes != 0u) {
            return UFS_SCSI_ERR_DIR;
        }
        flags = 0u;
        break;
    case UFS_SCSI_DIR_READ:
        if (xfer_len_bytes == 0u) {
            return UFS_SCSI_ERR_DIR;
        }
        flags = UFS_SCSI_UPIU_FLAG_READ;
        break;
    case UFS_SCSI_DIR_WRITE:
        if (xfer_len_bytes == 0u) {
            return UFS_SCSI_ERR_DIR;
        }
        flags = UFS_SCSI_UPIU_FLAG_WRITE;
        break;
    default:
        return UFS_SCSI_ERR_PARAM;
    }

    scsi_zero_bytes(out, UFS_SCSI_UPIU_COMMAND_SIZE);
    out[0] = UFS_SCSI_UPIU_TRANSACTION_COMMAND;
    out[1] = flags;
    out[2] = lun;
    out[3] = task_tag;
    out[4] = UFS_SCSI_UPIU_COMMAND_SET_TYPE_SCSI;
    scsi_put_be32(out + UFS_SCSI_UPIU_OFF_EXP_DATA_TRANSFER_LEN,
                  xfer_len_bytes);
    scsi_copy_bytes(out + UFS_SCSI_UPIU_OFF_CDB, cdb, UFS_SCSI_CDB_SIZE);
    return UFS_SCSI_OK;
}

int ufs_scsi_parse_sense_fixed(const uint8_t *data, size_t data_len,
                               struct ufs_scsi_sense *out_sense)
{
    uint8_t rc;
    uint8_t add_len;
    size_t total;
    uint8_t sense_key;
    uint32_t information;
    bool has_asc = false;
    uint8_t asc = 0u;
    uint8_t ascq = 0u;

    if (data == (const uint8_t *)0 || out_sense == (struct ufs_scsi_sense *)0) {
        return UFS_SCSI_SENSE_ERR_ARG;
    }
    if (data_len < 8u) {
        return UFS_SCSI_SENSE_ERR_TRUNCATED;
    }
    rc = (uint8_t)(data[0] & 0x7Fu);
    if (rc != 0x70u && rc != 0x71u) {
        return UFS_SCSI_SENSE_ERR_UNSUPPORTED_FORMAT;
    }
    add_len = data[7];
    total = 8u + (size_t)add_len;
    if (total > data_len) {
        return UFS_SCSI_SENSE_ERR_TRUNCATED;
    }
    sense_key = (uint8_t)(data[2] & 0x0Fu);
    information = scsi_get_be32(data + 3);
    if (add_len >= 5u) {
        has_asc = true;
        asc = data[12];
        if (data_len >= 14u) {
            ascq = data[13];
        }
    }
    out_sense->response_code = rc;
    out_sense->sense_key = sense_key;
    out_sense->information = information;
    out_sense->has_asc = has_asc;
    out_sense->asc = asc;
    out_sense->ascq = ascq;
    return UFS_SCSI_SENSE_OK;
}

int ufs_scsi_evaluate_response(const uint8_t *rsp, size_t rsp_len,
                               uint8_t ocs_raw, bool check_task_tag,
                               uint8_t expected_task_tag,
                               struct ufs_scsi_response *out_res)
{
    struct ufs_scsi_sense sense;
    enum ufs_scsi_outcome outcome;
    bool sense_valid = false;
    bool short_transfer;
    bool clean_success;
    uint8_t ocs;
    uint8_t response;
    uint8_t status;
    uint32_t residual;
    uint16_t sense_len;
    int sense_rc;

    if (rsp == (const uint8_t *)0 ||
        out_res == (struct ufs_scsi_response *)0) {
        return UFS_SCSI_ERR_ARG;
    }
    if (rsp_len < UFS_SCSI_UPIU_RESPONSE_MIN_SIZE) {
        return UFS_SCSI_ERR_LEN;
    }
    if ((uint8_t)(rsp[0] & 0x3Fu) != UFS_SCSI_UPIU_TRANSACTION_RESPONSE) {
        return UFS_SCSI_ERR_TRANSACTION;
    }
    if ((uint8_t)(rsp[UFS_SCSI_UPIU_OFF_CMD_SET_TYPE] & 0x0Fu) !=
        UFS_SCSI_UPIU_COMMAND_SET_TYPE_SCSI) {
        return UFS_SCSI_ERR_COMMAND_SET;
    }
    sense_len = scsi_get_be16(rsp + UFS_SCSI_UPIU_OFF_SENSE_LEN);
    if ((size_t)sense_len > UFS_SCSI_SENSE_SIZE) {
        return UFS_SCSI_ERR_SENSE_LEN;
    }
    if (check_task_tag && rsp[UFS_SCSI_UPIU_OFF_TASK_TAG] != expected_task_tag) {
        return UFS_SCSI_ERR_TAG;
    }

    ocs = (uint8_t)(ocs_raw & UFS_SCSI_OCS_MASK);
    response = rsp[UFS_SCSI_UPIU_OFF_RESPONSE];
    status = rsp[UFS_SCSI_UPIU_OFF_STATUS];
    residual = scsi_get_be32(rsp + UFS_SCSI_UPIU_OFF_RESIDUAL);

    sense.response_code = 0u;
    sense.sense_key = 0u;
    sense.information = 0u;
    sense.has_asc = false;
    sense.asc = 0u;
    sense.ascq = 0u;

    if (ocs != UFS_SCSI_OCS_SUCCESS) {
        outcome = UFS_SCSI_OUTCOME_OCS_ERROR;
    } else if (response != 0u) {
        outcome = UFS_SCSI_OUTCOME_UPIU_ERROR;
    } else if (status == UFS_SCSI_STATUS_GOOD) {
        outcome = UFS_SCSI_OUTCOME_SUCCESS;
    } else if (status == UFS_SCSI_STATUS_CHECK_CONDITION) {
        outcome = UFS_SCSI_OUTCOME_SCSI_CHECK_CONDITION;
    } else {
        outcome = UFS_SCSI_OUTCOME_SCSI_STATUS_OTHER;
    }

    if (outcome == UFS_SCSI_OUTCOME_SCSI_CHECK_CONDITION) {
        sense_rc = ufs_scsi_parse_sense_fixed(
            rsp + UFS_SCSI_UPIU_OFF_SENSE_DATA, (size_t)sense_len, &sense);
        if (sense_rc == UFS_SCSI_SENSE_OK) {
            sense_valid = true;
        }
    }

    short_transfer = residual != 0u;
    clean_success =
        (outcome == UFS_SCSI_OUTCOME_SUCCESS) && !short_transfer;

    out_res->task_tag = rsp[UFS_SCSI_UPIU_OFF_TASK_TAG];
    out_res->ocs = ocs;
    out_res->response = response;
    out_res->status = status;
    out_res->residual_bytes = residual;
    out_res->sense_len = sense_len;
    out_res->outcome = outcome;
    out_res->short_transfer = short_transfer;
    out_res->is_clean_success = clean_success;
    out_res->sense_valid = sense_valid;
    out_res->sense = sense;
    return UFS_SCSI_OK;
}
