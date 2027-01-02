/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Qualcomm WCN3990 EDL TLV download core implementation (T-M3-04).
 * Protocol facts, byte offsets and the deliberate contract decisions are
 * documented in include/btqca_core.h and README.md; this translation unit
 * uses no MMIO, locks, allocation, recursion or libc calls. All LE16/LE32
 * access is explicit shift-and-or at explicit byte offsets; input pointers
 * are never cast to packed struct pointers.
 */
#include "btqca_core.h"

/* Little-endian scalar readers; only called after bounds are checked. */
static uint16_t rd_le16(const uint8_t *p)
{
    return (uint16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8));
}

static uint32_t rd_le32(const uint8_t *p)
{
    return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
           ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

/* Split a TLV header word: low byte is the type, the upper 24 bits are
 * the length (pinned btqca.c:353-355 "length = type_len >> 8;
 * type = type_len & 0xff"). Single definition so the extraction order is
 * testable in one place. */
static void split_type_len(uint32_t type_len, uint32_t *type,
                           uint32_t *length)
{
    *type = type_len & 0xffu;
    *length = type_len >> 8;
}

/* Validate one tag header against the reference's per-tag rules
 * (pinned btqca.c:390-431). Returns BTQCA_OK or a tag error. */
static int tag_check(uint16_t tag_id, uint16_t tag_len)
{
    switch (tag_id) {
    case BTQCA_TAG_ID_BD_ADDR:
        if (tag_len != 6u) {
            return BTQCA_ERR_BAD_TAG;
        }
        break;
    case BTQCA_TAG_ID_HCI:
        if (tag_len < 3u) {
            return BTQCA_ERR_BAD_TAG;
        }
        break;
    case BTQCA_TAG_ID_DEEP_SLEEP:
        if (tag_len < 1u) {
            return BTQCA_ERR_BAD_TAG;
        }
        break;
    default:
        /* Unknown tag ids are skipped unchanged (reference switch default). */
        break;
    }
    return BTQCA_OK;
}

/*
 * Walk the NVM tag list starting at tags[0 .. length). The loop bound is
 * guarded by length >= 12 up front: the reference's int-semantics
 * "idx < length - sizeof(struct tlv_type_nvm)" (btqca.c:383) would wrap
 * for length < 12 under size_t arithmetic, so the guard preserves the
 * reference behaviour (zero iterations) without the underflow. When
 * apply != 0 the overrides are written in place; every validation happens
 * before any byte is written so callers can guarantee a failing image is
 * left untouched.
 */
static int nvm_walk_tags(const uint8_t *tags, uint32_t length, bool apply,
                         uint8_t nvm_baud_rate, int soc_is_wcn3991_plus,
                         const uint8_t *bd_addr_override, size_t *tag_count)
{
    size_t idx;
    int rc;

    *tag_count = 0u;
    if (length < BTQCA_TLV_TYPE_NVM_HDR_SIZE) {
        return BTQCA_OK;
    }

    idx = 0u;
    while (idx < (size_t)length - BTQCA_TLV_TYPE_NVM_HDR_SIZE) {
        uint16_t tag_id = rd_le16(tags + idx);
        uint16_t tag_len = rd_le16(tags + idx + 2u);

        /* length >= idx + 12 + tag_len (btqca.c:389). No overflow: idx
         * < length and length < 2^24, so idx + 12 + tag_len fits easily
         * in size_t. */
        if ((size_t)length <
            idx + BTQCA_TLV_TYPE_NVM_HDR_SIZE + (size_t)tag_len) {
            return BTQCA_ERR_TRUNCATED;
        }

        rc = tag_check(tag_id, tag_len);
        if (rc != BTQCA_OK) {
            return rc;
        }

        if (apply) {
            uint8_t *data = (uint8_t *)tags + idx + BTQCA_TLV_TYPE_NVM_HDR_SIZE;
            switch (tag_id) {
            case BTQCA_TAG_ID_BD_ADDR:
                if (bd_addr_override != NULL) {
                    for (unsigned i = 0u; i < 6u; i++) {
                        data[i] = bd_addr_override[i];
                    }
                }
                break;
            case BTQCA_TAG_ID_HCI:
                /* In-band sleep enable (pinned btqca.c:410). */
                data[0] = (uint8_t)(data[0] | 0x80u);
                /* UART baud rate: WCN3990 (< WCN3991) writes tag-data
                 * offset 2; ONLY a WCN3991+ writes offset 1
                 * (pinned btqca.c:414-416). raphael is a WCN3990. */
                if (soc_is_wcn3991_plus != 0) {
                    data[1] = nvm_baud_rate;
                } else {
                    data[2] = nvm_baud_rate;
                }
                break;
            case BTQCA_TAG_ID_DEEP_SLEEP:
                /* Sleep-enable mask bit (pinned btqca.c:427). */
                data[0] = (uint8_t)(data[0] | 0x01u);
                break;
            default:
                break;
            }
        }

        idx += BTQCA_TLV_TYPE_NVM_HDR_SIZE + (size_t)tag_len;
        (*tag_count)++;
    }
    return BTQCA_OK;
}

/* Validate an NVM image (single type-2 header or type-4 wrapper) and fill
 * the nvm metadata. hdr_off is the file offset of the inner header
 * (0 or 4). Returns BTQCA_OK / error. */
static int nvm_parse(const uint8_t *fw_data, size_t fw_size, size_t hdr_off,
                     uint8_t outer_type, uint32_t inner_type, uint32_t length,
                     bool apply, uint8_t nvm_baud_rate, int soc_is_wcn3991_plus,
                     const uint8_t *bd_addr_override,
                     struct btqca_tlv_meta *meta)
{
    size_t tag_count = 0u;
    int rc;

    /* Tag data starts after the inner 4-byte header; the boundary check
     * mirrors btqca.c:378 "fw_size < length + (tlv->data - fw_data)".
     * hdr_off <= 4 and length < 2^24, so the sum cannot overflow. */
    if (fw_size < hdr_off + BTQCA_TLV_TYPE_HDR_SIZE + (size_t)length) {
        return BTQCA_ERR_TRUNCATED;
    }

    rc = nvm_walk_tags(fw_data + hdr_off + BTQCA_TLV_TYPE_HDR_SIZE,
                       length, apply, nvm_baud_rate, soc_is_wcn3991_plus,
                       bd_addr_override, &tag_count);
    if (rc != BTQCA_OK) {
        return rc;
    }

    meta->kind = BTQCA_TLV_TYPE_NVM;
    meta->nvm.outer_type = outer_type;
    meta->nvm.inner_type = (uint8_t)inner_type;
    meta->nvm.inner_data_off = hdr_off + BTQCA_TLV_TYPE_HDR_SIZE;
    meta->nvm.length = (size_t)length;
    meta->nvm.tag_count = tag_count;
    return BTQCA_OK;
}

int btqca_tlv_parse(const uint8_t *fw_data, size_t fw_size,
                    struct btqca_tlv_meta *meta)
{
    uint32_t type_len;
    uint32_t type;
    uint32_t length;

    if (fw_data == NULL || meta == NULL) {
        return BTQCA_ERR_INVALID_ARG;
    }
    if (fw_size < BTQCA_TLV_TYPE_HDR_SIZE) {
        return BTQCA_ERR_TRUNCATED;
    }

    type_len = rd_le32(fw_data);
    split_type_len(type_len, &type, &length);

    if (type == BTQCA_TLV_TYPE_PATCH) {
        const uint8_t *p;

        /* Patch precheck: at least the 4-byte TLV header plus the
         * 24-byte fixed patch header (pinned btqca.c:306). */
        if (fw_size <
            BTQCA_TLV_TYPE_HDR_SIZE + BTQCA_TLV_TYPE_PATCH_HDR_SIZE) {
            return BTQCA_ERR_TRUNCATED;
        }

        p = fw_data + BTQCA_TLV_TYPE_HDR_SIZE;
        meta->patch.total_size = rd_le32(p);
        meta->patch.data_length = rd_le32(p + 4u);
        meta->patch.format_version = p[8u];
        meta->patch.signature = p[9u];
        /* download_mode is byte 10 of the file (pinned btqca.c:319-320);
         * no invented total_size/data_length equality rejections - the
         * reference does not enforce one and a stricter check could kill
         * valid firmware. */
        meta->patch.download_mode = p[10u];
        meta->patch.reserved1 = p[11u];
        meta->patch.product_id = rd_le16(p + 12u);
        meta->patch.rom_build = rd_le16(p + 14u);
        meta->patch.patch_version = rd_le16(p + 16u);
        meta->patch.reserved2 = rd_le16(p + 18u);
        meta->patch.entry = rd_le32(p + 20u);
        meta->kind = BTQCA_TLV_TYPE_PATCH;
        meta->nvm.outer_type = 0u;
        meta->nvm.inner_type = 0u;
        meta->nvm.inner_data_off = 0u;
        meta->nvm.length = 0u;
        meta->nvm.tag_count = 0u;
        return BTQCA_OK;
    }

    if (type == BTQCA_TLV_TYPE_NVM || type == BTQCA_TLV_TYPE_MULTI) {
        size_t hdr_off = 0u;
        uint8_t outer_type = (uint8_t)type;
        int rc;

        if (type == BTQCA_TLV_TYPE_MULTI) {
            /* Wrapper needs the outer plus one inner header
             * (pinned btqca.c:362). */
            if (fw_size < 2u * BTQCA_TLV_TYPE_HDR_SIZE) {
                return BTQCA_ERR_TRUNCATED;
            }
            hdr_off = BTQCA_TLV_TYPE_HDR_SIZE;
            type_len = rd_le32(fw_data + hdr_off);
            split_type_len(type_len, &type, &length);
        }

        if (type != BTQCA_TLV_TYPE_NVM) {
            /* A wrapper whose inner type is not 2 is a successful skip,
             * not an error (pinned btqca.c:375-376 "if (type != 2)
             * break" leaves qca_tlv_check_data returning 0). */
            meta->kind = BTQCA_TLV_TYPE_NVM;
            meta->nvm.outer_type = outer_type;
            meta->nvm.inner_type = (uint8_t)type;
            meta->nvm.inner_data_off = hdr_off + BTQCA_TLV_TYPE_HDR_SIZE;
            meta->nvm.length = (size_t)length;
            meta->nvm.tag_count = 0u;
            return BTQCA_OK;
        }

        rc = nvm_parse(fw_data, fw_size, hdr_off, outer_type, type, length,
                       false, 0u, 0, NULL, meta);
        return rc;
    }

    return BTQCA_ERR_UNSUPPORTED_TYPE;
}

int btqca_nvm_override(uint8_t *fw_data, size_t fw_size,
                       uint8_t nvm_baud_rate, int soc_is_wcn3991_plus,
                       const uint8_t *bd_addr_override,
                       struct btqca_tlv_meta *meta)
{
    uint32_t type_len;
    uint32_t type;
    uint32_t length;
    size_t hdr_off;
    int rc;

    if (fw_data == NULL || meta == NULL) {
        return BTQCA_ERR_INVALID_ARG;
    }
    /* enum qca_baudrate values 0..18 plus the 0xFE auto sentinel
     * (pinned btqca.h enum qca_baudrate). */
    if (nvm_baud_rate > BTQCA_BAUDRATE_MAX &&
        nvm_baud_rate != BTQCA_BAUDRATE_AUTO) {
        return BTQCA_ERR_BAD_BAUD;
    }
    if (fw_size < BTQCA_TLV_TYPE_HDR_SIZE) {
        return BTQCA_ERR_TRUNCATED;
    }

    type_len = rd_le32(fw_data);
    split_type_len(type_len, &type, &length);

    if (type != BTQCA_TLV_TYPE_NVM && type != BTQCA_TLV_TYPE_MULTI) {
        return BTQCA_ERR_UNSUPPORTED_TYPE;
    }

    hdr_off = 0u;
    if (type == BTQCA_TLV_TYPE_MULTI) {
        if (fw_size < 2u * BTQCA_TLV_TYPE_HDR_SIZE) {
            return BTQCA_ERR_TRUNCATED;
        }
        hdr_off = BTQCA_TLV_TYPE_HDR_SIZE;
        type_len = rd_le32(fw_data + hdr_off);
        split_type_len(type_len, &type, &length);
    }
    if (type != BTQCA_TLV_TYPE_NVM) {
        /* Same skip semantics as the read-only parse (btqca.c:375-376):
         * nothing to override, and no byte is written. */
        meta->kind = BTQCA_TLV_TYPE_NVM;
        meta->nvm.outer_type = BTQCA_TLV_TYPE_MULTI;
        meta->nvm.inner_type = (uint8_t)type;
        meta->nvm.inner_data_off = hdr_off + BTQCA_TLV_TYPE_HDR_SIZE;
        meta->nvm.length = (size_t)length;
        meta->nvm.tag_count = 0u;
        return BTQCA_OK;
    }

    /* Validation pass first: nvm_parse with apply=false touches nothing,
     * so a failing image is left byte-for-byte unchanged. */
    rc = nvm_parse(fw_data, fw_size, hdr_off, BTQCA_TLV_TYPE_NVM, type,
                   length, false, 0u, 0, NULL, meta);
    if (rc != BTQCA_OK) {
        return rc;
    }

    return nvm_parse(fw_data, fw_size, hdr_off, BTQCA_TLV_TYPE_NVM, type,
                     length, true, nvm_baud_rate, soc_is_wcn3991_plus,
                     bd_addr_override, meta);
}

bool btqca_segment_skips_vse(unsigned mode)
{
    /* Exactly the pinned btqca.c:461 condition: mode 1 (VSE) and mode 3
     * (VSE_CC) skip the synchronous event. Mode 2 (CC) is NOT in that
     * branch on the reference and stays false here. */
    return mode == BTQCA_SKIP_EVT_VSE || mode == BTQCA_SKIP_EVT_VSE_CC;
}

int btqca_segment_plan_next(const uint8_t *file, size_t file_size,
                            unsigned download_mode, size_t *cursor,
                            const uint8_t **seg, size_t *seg_size,
                            unsigned *effective_mode)
{
    size_t cap;
    size_t remain;
    size_t n;

    if (file == NULL || cursor == NULL || seg == NULL || seg_size == NULL ||
        effective_mode == NULL) {
        return BTQCA_ERR_INVALID_ARG;
    }
    /* Unknown download modes are rejected upfront; the reference passes
     * the raw header byte through, this core narrows the contract to the
     * four known enum values (documented in README). */
    if (download_mode > BTQCA_SKIP_EVT_VSE_CC) {
        return BTQCA_ERR_INVALID_ARG;
    }
    if (*cursor > file_size) {
        return BTQCA_ERR_INVALID_ARG;
    }
    if (*cursor == file_size) {
        /* Nothing left to send; a zero-size file completes immediately. */
        return BTQCA_DONE;
    }

    cap = BTQCA_MAX_SIZE_PER_TLV_SEGMENT;
    remain = file_size - *cursor;
    n = (remain < cap) ? remain : cap;

    /* The last segment always expects an ack regardless of the download
     * mode (pinned btqca.c:597-599 "if (!remain || segsize < MAX)
     * mode = SKIP_EVT_NONE"): this chunk is the last one when it
     * consumes the file (remain == n) or is shorter than the cap. */
    if (remain == n || n < cap) {
        *effective_mode = BTQCA_SKIP_EVT_NONE;
    } else {
        *effective_mode = download_mode;
    }

    *seg = file + *cursor;
    *seg_size = n;
    *cursor += n;
    return BTQCA_OK;
}

int btqca_segment_encode_cmd(const uint8_t *seg, size_t seg_size,
                             uint8_t *out, size_t out_cap, size_t *out_len)
{
    if (out == NULL || out_len == NULL || seg == NULL) {
        return BTQCA_ERR_INVALID_ARG;
    }
    if (seg_size < 1u || seg_size > BTQCA_MAX_SIZE_PER_TLV_SEGMENT) {
        *out_len = 0u;
        return BTQCA_ERR_BAD_SEG_SIZE;
    }
    if (out_cap < seg_size + 6u) {
        *out_len = 0u;
        return BTQCA_ERR_BUFFER_TOO_SMALL;
    }

    /* Validate-then-write: any error above leaves the output buffer
     * untouched and reports *out_len = 0. Full H4 packet for opcode
     * 0xFC00 carrying the 0x1E subcommand and one raw segment
     * (pinned btqca.c:457-458, 462). */
    out[0] = 0x01u;
    out[1] = 0x00u;
    out[2] = 0xFCu;
    out[3] = (uint8_t)(seg_size + 2u);
    out[4] = BTQCA_EDL_PATCH_TLV_REQ_CMD;
    out[5] = (uint8_t)seg_size;
    for (size_t i = 0u; i < seg_size; i++) {
        out[6u + i] = seg[i];
    }
    *out_len = seg_size + 6u;
    return BTQCA_OK;
}

int btqca_segment_check_response(const uint8_t *ev, size_t ev_len,
                                 unsigned effective_mode)
{
    if (ev == NULL) {
        return BTQCA_ERR_INVALID_ARG;
    }
    /* A skip-VSE segment gets no synchronous event: refuse to "validate"
     * anything for it (README documents this contract). */
    if (btqca_segment_skips_vse(effective_mode)) {
        return BTQCA_ERR_SKIPPED_VSE;
    }

    if (ev_len < 3u) {
        return BTQCA_ERR_BAD_EVENT_LEN;
    }
    if (ev[0] != BTQCA_H4_EVT) {
        return BTQCA_ERR_NOT_H4_EVENT;
    }
    if (ev[1] != BTQCA_HCI_EV_VENDOR) {
        return BTQCA_ERR_NOT_VENDOR_EVENT;
    }
    /* Strict framing: declared parameter length must match the actual
     * byte count AND be exactly the reference's rlen = 3
     * (pinned btqca.c:455, 473-477 skb->len != rlen). */
    if (ev_len != 3u + (size_t)ev[2]) {
        return BTQCA_ERR_BAD_EVENT_LEN;
    }
    if (ev[2] != 3u) {
        return BTQCA_ERR_BAD_EVENT_LEN;
    }

    if (ev[3] != BTQCA_EDL_CMD_REQ_RES_EVT) {
        return BTQCA_ERR_BAD_CRESP;
    }
    if (ev[4] != BTQCA_EDL_TVL_DNLD_RES_EVT) {
        return BTQCA_ERR_BAD_RTYPE;
    }
    /* Intentional tightening over the pinned reference: btqca.c:501-504
     * only LOGS a nonzero tlv_seg_resp.result and returns success; here
     * it is a hard failure so a controller-side download error cannot be
     * swallowed (README documents the difference). */
    if (ev[5] != 0x00u) {
        return BTQCA_ERR_BAD_RESULT;
    }
    return BTQCA_OK;
}
