/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Qualcomm WCN3990 EDL TLV firmware/config download core for the
 * raphael-ios18 bluetooth subsystem (T-M3-04).
 *
 * Pure C11, freestanding: no allocation, no recursion, no libc calls, no
 * global mutable state. The UART glue (GENI SE driver, later task) moves
 * bytes; this module owns the Qualcomm EDL TLV protocol only: parsing and
 * validating TLV patch/NVM images, applying the WCN3990 NVM tag overrides,
 * planning the 243-byte segment slicing, encoding the H4 vendor command
 * packets and validating the vendor event responses.
 *
 * raphael ships a WCN3990 (boards/raphael/board.toml [bluetooth]: chip
 * "WCN3990", compatible "qcom,wcn3990-bt"), which per pinned Linux
 * drivers/bluetooth/hci_qca.c:2047-2048,2694 maps to QCA_WCN3990, i.e.
 * soc_type < QCA_WCN3991. Every "soc_type >= QCA_WCN3991" branch of the
 * pinned reference therefore does NOT apply on this machine; the WCN3990
 * byte positions are the ones implemented here.
 *
 * Protocol facts (idea-level reference only, independently reimplemented;
 * line numbers from the pinned Linux v6.12 commit adc218676eef255754692347
 * 09c2d87185ca223a in pins/linux-reference.toml):
 *   - drivers/bluetooth/btqca.h:8-18: EDL opcodes 0xFC00 (patch download),
 *     0xFC0B (NVM access), TLV subcommand 0x1E, 243 bytes per segment;
 *   - btqca.h:22-29: EDL event codes 0x00 (cmd req/res), 0x04 (TLV
 *     download result);
 *   - btqca.h:32-34: NVM tag ids BD_ADDR=2, HCI=17, DEEP_SLEEP=27;
 *   - btqca.h:73-78: download modes NONE=0, VSE=1, CC=2, VSE_CC=3;
 *   - btqca.h:85-89: TLV types PATCH=1, NVM=2 (ELF type 3 is out of scope
 *     for this task);
 *   - btqca.h:100-145: packed wire layouts. All LE16/LE32 fields here are
 *     read/written through explicit shift-and-or helpers at explicit byte
 *     offsets; input pointers are NEVER cast to packed struct pointers.
 *
 * Deliberate contract decisions (documented in README.md):
 *   - the parser dispatches on the type field of the file's FIRST 4-byte
 *     TLV header (type_len & 0xFF): 1 = patch precheck, 2/4 = NVM
 *     precheck + tag walk (type 4 unwraps one extra 4-byte header), any
 *     other type is rejected;
 *   - a multi-tag wrapper (type 4) whose inner type is not 2 is a
 *     successful skip, matching btqca.c:375-376 ("if (type != 2) break"
 *     leaves qca_tlv_check_data returning 0);
 *   - btqca_segment_skips_vse() is true only for modes 1 and 3, exactly
 *     the btqca.c:461 condition (mode 2 is NOT in the skip branch);
 *   - a nonzero tlv_seg_resp.result fails the response check. The pinned
 *     reference only logs it (btqca.c:501-504) and still returns success;
 *     this core treats it as an error so a controller-side download
 *     failure cannot be swallowed (intentional tightening, see README).
 *   - the WCN3990 power pulses (btqca.h:36-37, 0xFC on / 0xC0 off) are
 *     NOT HCI vendor commands: pinned hci_qca.c:1383-1408 writes the
 *     single raw byte straight to the UART at the power-on baudrate with
 *     flow control disabled. They are left to the UART glue task; no
 *     packet framing for them exists in this module.
 */
#ifndef RAPHAEL_BTQCA_CORE_H
#define RAPHAEL_BTQCA_CORE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* EDL vendor opcodes and subcommand bytes (pinned btqca.h:8-18). */
#define BTQCA_EDL_PATCH_CMD_OPCODE 0xFC00u
#define BTQCA_EDL_NVM_ACCESS_OPCODE 0xFC0Bu
#define BTQCA_EDL_PATCH_TLV_REQ_CMD 0x1Eu

/* Maximum firmware bytes carried by one segment (pinned btqca.h:18). */
#define BTQCA_MAX_SIZE_PER_TLV_SEGMENT 243u

/* NVM tag ids (pinned btqca.h:32-34). */
#define BTQCA_TAG_ID_BD_ADDR 2u
#define BTQCA_TAG_ID_HCI 17u
#define BTQCA_TAG_ID_DEEP_SLEEP 27u

/* TLV segment types dispatched on the first 4-byte header (btqca.h:85-89;
 * type 4 is the multi-tag wrapper handled by btqca.c:361-370). */
#define BTQCA_TLV_TYPE_PATCH 1u
#define BTQCA_TLV_TYPE_NVM 2u
#define BTQCA_TLV_TYPE_MULTI 4u

/* Fixed wire header sizes in bytes (pinned btqca.h:100-145 layouts).
 * A TLV header is the 4-byte little-endian type_len word; the patch
 * header's fixed part is 24 bytes; each NVM tag carries a 12-byte header
 * (tag_id LE16 @0, tag_len LE16 @2, reserved 4+4 @4..11) followed by
 * tag_len data bytes; the next tag starts at +12 + tag_len (btqca.c:432). */
#define BTQCA_TLV_TYPE_HDR_SIZE 4u
#define BTQCA_TLV_TYPE_PATCH_HDR_SIZE 24u
#define BTQCA_TLV_TYPE_NVM_HDR_SIZE 12u

/* H4 packet indicator and Qualcomm vendor event bytes for the WCN3990
 * synchronous segment response (pinned btqca.c:449-455, 469-481). */
#define BTQCA_H4_EVT 0x04u
#define BTQCA_HCI_EV_VENDOR 0xFFu
#define BTQCA_EDL_CMD_REQ_RES_EVT 0x00u
#define BTQCA_EDL_TVL_DNLD_RES_EVT 0x04u

/* Download-mode enum values (pinned btqca.h:73-78). Mode 2 (CC) is NOT in
 * the reference's skip-VSE branch; see btqca_segment_skips_vse. */
#define BTQCA_SKIP_EVT_NONE 0u
#define BTQCA_SKIP_EVT_VSE 1u
#define BTQCA_SKIP_EVT_CC 2u
#define BTQCA_SKIP_EVT_VSE_CC 3u

/* NVM baud-rate field bounds: enum qca_baudrate values 0..18 plus the
 * 0xFE "auto" sentinel (pinned btqca.h enum qca_baudrate). */
#define BTQCA_BAUDRATE_MAX 18u
#define BTQCA_BAUDRATE_AUTO 0xFEu

/* Status codes shared by every entry point. BTQCA_DONE is only returned
 * by btqca_segment_plan_next and means "cursor reached file_size". */
enum btqca_status {
    BTQCA_OK = 0,
    BTQCA_DONE = 1,
    BTQCA_ERR_INVALID_ARG,
    BTQCA_ERR_TRUNCATED,
    BTQCA_ERR_UNSUPPORTED_TYPE,
    BTQCA_ERR_BAD_TAG,
    BTQCA_ERR_BAD_BAUD,
    BTQCA_ERR_BAD_SEG_SIZE,
    BTQCA_ERR_BUFFER_TOO_SMALL,
    BTQCA_ERR_SKIPPED_VSE,
    BTQCA_ERR_NOT_H4_EVENT,
    BTQCA_ERR_NOT_VENDOR_EVENT,
    BTQCA_ERR_BAD_EVENT_LEN,
    BTQCA_ERR_BAD_CRESP,
    BTQCA_ERR_BAD_RTYPE,
    BTQCA_ERR_BAD_RESULT
};

/* Metadata of a parsed TLV_TYPE_PATCH (type 1) image, read from the fixed
 * 24-byte patch header at file offset 4 (pinned btqca.c:310-322 layout;
 * download_mode is the raw byte 10 value, NOT range-checked here - the
 * segment planner validates it against the known modes). */
struct btqca_patch_meta {
    uint32_t total_size;     /* LE32 @4  of the file   */
    uint32_t data_length;    /* LE32 @8  of the file   */
    uint8_t format_version;  /* u8    @12 of the file   */
    uint8_t signature;       /* u8    @13 of the file   */
    uint8_t download_mode;   /* u8    @14 of the file   */
    uint8_t reserved1;       /* u8    @15 of the file   */
    uint16_t product_id;     /* LE16  @16 of the file   */
    uint16_t rom_build;      /* LE16  @18 of the file   */
    uint16_t patch_version;  /* LE16  @20 of the file   */
    uint16_t reserved2;      /* LE16  @22 of the file   */
    uint32_t entry;          /* LE32  @24 of the file   */
};

/* Metadata of a parsed NVM (type 2, or type 4 wrapper with inner type 2)
 * image. inner_data_off is the file offset of the first 12-byte tag
 * header (4 for a single header, 8 after a type-4 wrapper header);
 * length is the inner length field (type_len >> 8); tag_count counts the
 * tags validated by the walk (0 when the walk did not run). A type-4
 * wrapper whose inner type is not 2 parses as a successful skip with
 * tag_count == 0 and inner_type carrying the skipped type value
 * (btqca.c:375-376 semantics). */
struct btqca_nvm_meta {
    uint8_t outer_type;      /* 2 or 4                               */
    uint8_t inner_type;      /* 2, or the non-2 skipped inner type   */
    size_t inner_data_off;   /* file offset of first tag header      */
    size_t length;           /* inner length field (type_len >> 8)   */
    size_t tag_count;        /* tags validated (0 on skipped wrapper) */
};

/* Parse result for one firmware image. kind is BTQCA_TLV_TYPE_PATCH for a
 * patch image (patch fields valid) or BTQCA_TLV_TYPE_NVM for an NVM
 * image including a skipped type-4 wrapper (nvm fields valid). The struct
 * is only written on success; on any error every byte is left untouched. */
struct btqca_tlv_meta {
    uint8_t kind;
    struct btqca_patch_meta patch;
    struct btqca_nvm_meta nvm;
};

/*
 * Parse and validate a TLV firmware image without modifying it.
 *
 * Dispatch (README contract): the type field of the file's first 4-byte
 * TLV header (type_len & 0xFF, length = type_len >> 8, btqca.c:353-356)
 * selects the layout:
 *   - type 1 (patch): requires fw_size >= 4 + 24 (btqca.c:306); fills
 *     meta->patch from the 24-byte header at offset 4;
 *   - type 2 (NVM): requires fw_size >= 4 + length (btqca.c:378 with
 *     header offset 0); walks the 12-byte-header tags (only when
 *     length >= 12, preserving the reference's int-semantics loop bound
 *     btqca.c:383 without size_t underflow) and validates every tag:
 *     BD_ADDR tag_len == 6 (btqca.c:395), HCI tag_len >= 3
 *     (btqca.c:403), deep-sleep tag_len >= 1 (btqca.c:421), tag data
 *     within the length field (btqca.c:389); unknown tag ids are skipped
 *     unchanged;
 *   - type 4 (multi-tag wrapper): requires fw_size >= 8
 *     (btqca.c:362), re-reads the header at offset 4 and continues as
 *     for type 2 above (or skips successfully when the inner type is
 *     not 2, btqca.c:375-376);
 *   - any other type: BTQCA_ERR_UNSUPPORTED_TYPE.
 *
 * On success returns BTQCA_OK and fills *meta; on any error *meta is not
 * modified. fw_data may alias a constant image; nothing is written to it.
 */
int btqca_tlv_parse(const uint8_t *fw_data, size_t fw_size,
                    struct btqca_tlv_meta *meta);

/*
 * Validate AND apply the WCN3990 NVM tag overrides in place on a writable
 * copy of an NVM image. Runs the exact same validation pass as
 * btqca_tlv_parse first; only after the full image validates are any
 * bytes written, so a failing image is left byte-for-byte unchanged.
 *
 * Tag overrides (pinned btqca.c:390-431, on this machine
 * soc_is_wcn3991_plus == 0):
 *   - tag 2 (BD_ADDR): tag_len must be 6; when bd_addr_override is
 *     non-NULL its 6 bytes replace the tag data (optional enhancement
 *     over the reference, which only reads the address);
 *   - tag 17 (HCI): tag_len must be >= 3; data[0] |= 0x80 (btqca.c:410)
 *     and the baud-rate byte is written at tag-data offset 2 for a
 *     WCN3990 (btqca.c:414-416: the soc_type >= QCA_WCN3991 branch writes
 *     offset 1 and does NOT apply here); nvm_baud_rate must be <= 18 or
 *     the 0xFE auto sentinel, else BTQCA_ERR_BAD_BAUD;
 *   - tag 27 (deep sleep): tag_len must be >= 1; data[0] |= 0x01
 *     (btqca.c:427);
 *   - unknown tag ids are left unchanged.
 *
 * On success returns BTQCA_OK and fills *meta (same fields as the parse
 * path); on any error neither *fw_data nor *meta is modified.
 */
int btqca_nvm_override(uint8_t *fw_data, size_t fw_size,
                       uint8_t nvm_baud_rate, int soc_is_wcn3991_plus,
                       const uint8_t *bd_addr_override,
                       struct btqca_tlv_meta *meta);

/*
 * True exactly when a segment sent with this download mode expects NO
 * synchronous vendor-specific event: only QCA_SKIP_EVT_VSE (1) and
 * QCA_SKIP_EVT_VSE_CC (3) qualify, matching the pinned btqca.c:461 branch
 * condition. QCA_SKIP_EVT_CC (2) is deliberately false here: the
 * reference's :461 test does not include it either, so a mode-2 segment
 * still waits for the vendor event on a WCN3990.
 */
bool btqca_segment_skips_vse(unsigned mode);

/*
 * Produce the next segment of a whole-file byte-stream slice plan.
 *
 * The firmware image is downloaded as its RAW bytes from offset 0
 * (TLV/patch headers included, nothing stripped - pinned btqca.c:593-596
 * "segment = data; remain = size"), sliced into chunks of
 * min(243, remaining). *cursor is the consumed byte offset; each call
 * yields *seg (pointer INTO file, no copy), *seg_size (1..243) and
 * *effective_mode, then advances *cursor. The last segment - i.e. when
 * this chunk consumes the file or is shorter than 243 - always expects an
 * ack: effective_mode is forced to QCA_SKIP_EVT_NONE regardless of
 * download_mode (btqca.c:597-599), every other full 243-byte chunk keeps
 * download_mode. download_mode must be one of 0..3 (else
 * BTQCA_ERR_INVALID_ARG; the reference passes the raw header byte through
 * unvalidated, this core rejects unknown modes upfront - see README).
 *
 * Returns BTQCA_OK with a segment produced, BTQCA_DONE when *cursor ==
 * file_size (so a zero-size file completes immediately), and
 * BTQCA_ERR_INVALID_ARG for NULL arguments or *cursor > file_size.
 * No allocation, no copy: *seg aliases the caller's buffer.
 */
int btqca_segment_plan_next(const uint8_t *file, size_t file_size,
                            unsigned download_mode, size_t *cursor,
                            const uint8_t **seg, size_t *seg_size,
                            unsigned *effective_mode);

/*
 * Encode the complete H4 command packet that carries one EDL TLV segment
 * to the controller (pinned btqca.c:457-458 + 462/475, opcode 0xFC00):
 *
 *   out[0] = 0x01            H4 command indicator
 *   out[1] = 0x00            opcode 0xFC00 low byte
 *   out[2] = 0xFC            opcode high byte
 *   out[3] = seg_size + 2    HCI parameter total length
 *   out[4] = 0x1E            EDL_PATCH_TLV_REQ_CMD subcommand
 *   out[5] = seg_size        segment byte count
 *   out[6..]                 seg_size raw segment bytes
 *   total length = seg_size + 6, so out[3] == out_len - 4
 *
 * seg_size must be 1..243 (BTQCA_ERR_BAD_SEG_SIZE otherwise) and
 * out_cap >= seg_size + 6 (BTQCA_ERR_BUFFER_TOO_SMALL otherwise). Every
 * argument is validated before the first store: on any error the output
 * buffer is left completely untouched and *out_len is set to 0.
 */
int btqca_segment_encode_cmd(const uint8_t *seg, size_t seg_size,
                             uint8_t *out, size_t out_cap, size_t *out_len);

/*
 * Validate the WCN3990 synchronous response for one segment (pinned
 * btqca.c:469-506, soc_type < QCA_WCN3991 path). ev is the full H4 event
 * packet INCLUDING the 0x04 indicator byte:
 *
 *   ev[0] = 0x04 (H4 event), ev[1] = 0xFF (vendor), ev[2] = plen
 *   ev_len must equal 3 + ev[2] AND ev[2] must be exactly 3
 *   (edl_event_hdr 2B + tlv_seg_resp 1B, btqca.c:473-477),
 *   ev[3] = cresp == 0x00 (btqca.c:483-487),
 *   ev[4] = rtype == 0x04, ev[5] = tlv_seg_resp.result == 0x00.
 *
 * A nonzero result is a hard failure (BTQCA_ERR_BAD_RESULT): the pinned
 * reference only logs it at btqca.c:501-504 and returns success; this
 * core intentionally tightens that so a controller-reported download
 * error cannot be swallowed (README documents the difference).
 *
 * For a segment whose effective mode skips the VSE (1 or 3, per
 * btqca_segment_skips_vse) the controller sends no synchronous event:
 * calling this function on such a segment returns BTQCA_ERR_SKIPPED_VSE
 * so a caller cannot accidentally "validate" a stale packet; callers
 * gate on btqca_segment_skips_vse() first. Each malformed field returns
 * its own distinct non-zero status. All NULL/length arguments are
 * validated before any dereference.
 */
int btqca_segment_check_response(const uint8_t *ev, size_t ev_len,
                                 unsigned effective_mode);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_BTQCA_CORE_H */
