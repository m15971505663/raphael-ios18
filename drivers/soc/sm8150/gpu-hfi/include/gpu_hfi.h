/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Adreno 640 GMU HFI protocol core for the raphael-ios18 GPU subsystem
 * (T-M3-05).
 *
 * Pure C11, freestanding: no allocation, no libc calls, no global mutable
 * state, explicit per-element array accesses only. The GMU glue (MMIO queue
 * headers, clocks, power, a later task) moves bytes and watches time; this
 * module owns the message encoding, the ring-buffer discipline and the ACK
 * matching state machine only.
 *
 * Device context: raphael is SM8150 with an Adreno 640. Per the pinned
 * Linux mainline source (commit adc218676eef25575469234709c2d87185ca223a,
 * drivers/gpu/drm/msm/adreno/a6xx_gmu.c:1726-1744), only the A630 family
 * sets gmu->legacy = true; the A640 family leaves it false. This device
 * therefore uses the NON-legacy HFI queue discipline: after a write the
 * trailing remainder is padded to a 4-dword boundary with the fixed
 * "Cookify" word 0xfafafafa (a6xx_hfi.c:83-86), and after a read the index
 * is advanced with ALIGN(index, 4) % size (a6xx_hfi.c:28-64). The legacy
 * behaviour (no padding, no read alignment) is kept selectable as a
 * non_legacy = 0 comparison path for bring-up debugging.
 *
 * Sources (idea-level reference only, independently reimplemented):
 *   - drivers/gpu/drm/msm/adreno/a6xx_hfi.h:55-57 header field extraction
 *     macros (id bits [7:0], size bits [15:8] in DWORDS, seqnum bits
 *     [31:20]); :16-29 queue header dword layout; :50-53 queue ids;
 *     :60 response payload of 16 dwords; :64-82 message types and the
 *     19-dword response / 4-dword F2H error layouts; :85-180 the nine
 *     H2F message ids and their fixed payload dword counts;
 *   - drivers/gpu/drm/msm/adreno/a6xx_hfi.c:67-97 queue_write with
 *     CIRC_SPACE free-space accounting (a6xx_hfi.c:76 dropped++ on full),
 *     :28-64 queue_read, :177-182 the non-legacy header word0 construction
 *     (seqnum = atomic_inc_return % 0xfff - the modulus is 0xFFF = 4095,
 *     NOT 4096, so the value 0xFFF is never produced; a6xx_hfi.c:177-182),
 *     :105-166 a6xx_hfi_wait_for_ack matching rules (F2H error id 100 is
 *     recorded and skipped, mismatched ret_header seqnum is a stale late
 *     response and is skipped, matched error != 0 fails the command),
 *     :223 supported FW version 0x100A0000 ("version 1.10");
 *   - include/linux/circ_buf.h (pinned): CIRC_CNT(head,tail,size) =
 *     ((head)-(tail)) & ((size)-1) and CIRC_SPACE(head,tail,size) =
 *     CIRC_CNT(tail,(head)+1,size), i.e. space = (read - write - 1) &
 *     (size - 1); the size must be a power of two and one slot stays
 *     unused to distinguish full from empty.
 */
#ifndef RAPHAEL_GPU_HFI_H
#define RAPHAEL_GPU_HFI_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* Message types carried in header bits [19:16] (a6xx_hfi.h:64-66). */
#define GPU_HFI_MSG_CMD 0u
#define GPU_HFI_MSG_ACK 1u
#define GPU_HFI_MSG_ACK_V1 2u

/* F2H message ids seen in the response header id field (a6xx_hfi.h:77). */
#define GPU_HFI_F2H_MSG_ERROR 100u
#define GPU_HFI_F2H_MSG_ACK 126u

/* H2F command ids (a6xx_hfi.h:85-180). */
#define GPU_HFI_H2F_MSG_INIT 0u
#define GPU_HFI_H2F_MSG_FW_VERSION 1u
#define GPU_HFI_H2F_MSG_BW_TABLE 3u
#define GPU_HFI_H2F_MSG_PERF_TABLE 4u
#define GPU_HFI_H2F_MSG_TEST 5u
#define GPU_HFI_H2F_MSG_START 10u
#define GPU_HFI_H2F_MSG_CORE_FW_START 14u
#define GPU_HFI_H2F_MSG_GX_BW_PERF_VOTE 30u
#define GPU_HFI_H2F_MSG_PREPARE_SLUMBER 33u

/* Payload dword counts per H2F id, excluding the header dword. */
#define GPU_HFI_H2F_PAYLOAD_INIT 4u
#define GPU_HFI_H2F_PAYLOAD_FW_VERSION 1u
#define GPU_HFI_H2F_PAYLOAD_BW_TABLE 159u
#define GPU_HFI_H2F_PAYLOAD_PERF_TABLE 58u
#define GPU_HFI_H2F_PAYLOAD_TEST 0u
#define GPU_HFI_H2F_PAYLOAD_START 0u
#define GPU_HFI_H2F_PAYLOAD_CORE_FW_START 1u
#define GPU_HFI_H2F_PAYLOAD_GX_BW_PERF_VOTE 3u
#define GPU_HFI_H2F_PAYLOAD_PREPARE_SLUMBER 2u

/* Host-declared FW version accepted by this driver (a6xx_hfi.c:223). */
#define GPU_HFI_SUPPORTED_FW_VERSION 0x100A0000u

/* Response layout in dwords (a6xx_hfi.h:70-77): header, ret_header, error,
 * payload[16] - 19 dwords total. F2H error: header, code, payload[2]. */
#define GPU_HFI_RESPONSE_PAYLOAD_SIZE 16u
#define GPU_HFI_RESPONSE_RET_HEADER_DWORD 1u
#define GPU_HFI_RESPONSE_ERROR_DWORD 2u
#define GPU_HFI_RESPONSE_PAYLOAD_DWORD 3u
#define GPU_HFI_RESPONSE_TOTAL_DWORDS 19u

/* Queue header dword indices (a6xx_hfi.h:16-29). */
#define GPU_HFI_QUEUE_HEADER_STATUS 0u
#define GPU_HFI_QUEUE_HEADER_IOVA 1u
#define GPU_HFI_QUEUE_HEADER_TYPE 2u
#define GPU_HFI_QUEUE_HEADER_SIZE 3u
#define GPU_HFI_QUEUE_HEADER_MSG_SIZE 4u
#define GPU_HFI_QUEUE_HEADER_DROPPED 5u
#define GPU_HFI_QUEUE_HEADER_RX_WATERMARK 6u
#define GPU_HFI_QUEUE_HEADER_TX_WATERMARK 7u
#define GPU_HFI_QUEUE_HEADER_RX_REQUEST 8u
#define GPU_HFI_QUEUE_HEADER_TX_REQUEST 9u
#define GPU_HFI_QUEUE_HEADER_READ_INDEX 10u
#define GPU_HFI_QUEUE_HEADER_WRITE_INDEX 11u

/* Queue ids (a6xx_hfi.h:50-53). */
#define GPU_HFI_COMMAND_QUEUE 0
#define GPU_HFI_RESPONSE_QUEUE 1

/* Non-legacy alignment padding word ("Cookify", a6xx_hfi.c:83-86). */
#define GPU_HFI_PAD_WORD 0xfafafafau

/* Seqnum field: 12 bits, generated as ++counter % 0xFFF (4095, not 4096). */
#define GPU_HFI_SEQNUM_MODULUS 0xFFFu
#define GPU_HFI_SEQNUM_MAX 0xFFEu

/* Result codes. Zero is success, 1 is a keep-waiting status, negative
 * values are errors. */
#define GPU_HFI_OK 0
#define GPU_HFI_ACK_OK GPU_HFI_OK
#define GPU_HFI_ACK_NEED_MORE 1
#define GPU_HFI_ERR_INVALID_ARG (-1)
#define GPU_HFI_ERR_NOSPC (-2)
#define GPU_HFI_ERR_UNSUPPORTED_ID (-3)
#define GPU_HFI_ERR_CAPACITY (-4)
#define GPU_HFI_ERR_MALFORMED (-5)
#define GPU_HFI_ERR_TIMEOUT (-6)
#define GPU_HFI_ERR_COMMAND_ERROR (-7)

/* ACK wait state machine states. */
#define GPU_HFI_ACK_STATE_ACTIVE 0u
#define GPU_HFI_ACK_STATE_DONE_OK 1u
#define GPU_HFI_ACK_STATE_DONE_ERROR 2u
#define GPU_HFI_ACK_STATE_DONE_TIMEOUT 3u

/*
 * Header word0 = (seqnum << 20) | (msg_type << 16) | (dwords << 8) | id.
 * The encoder accepts any 4-bit msg_type (0..15) so diagnostic tooling can
 * encode raw words; gpu_hfi_decode_header is strict and only accepts the
 * three known types. dwords is the packet size in DWORDS including the
 * header itself (minimum 1).
 */
int gpu_hfi_encode_header(uint32_t id, uint32_t msg_type, uint32_t dwords,
                          uint32_t seqnum, uint32_t *out_word);
int gpu_hfi_decode_header(uint32_t word, uint32_t *id, uint32_t *msg_type,
                          uint32_t *dwords, uint32_t *seqnum);

/*
 * Build a complete H2F command packet (header + payload) into out.
 * - id must be one of the nine supported H2F ids, payload_dwords must equal
 *   that id's fixed payload dword count, payload may be NULL only when the
 *   count is 0;
 * - for PERF_TABLE, payload[0] (num_gpu_levels) must be <= 16 and
 *   payload[1] (num_gmu_levels) must be <= 4;
 * - out and payload must not overlap (in-place construction is rejected);
 * - seqnum is only range-checked (0..0xFFF); use gpu_hfi_next_seqnum to
 *   produce protocol-faithful values;
 * - on failure nothing is written to out and *out_dwords (when non-NULL)
 *   is set to 0; on success *out_dwords = payload_dwords + 1.
 */
int gpu_hfi_build_h2f_cmd(uint32_t id, uint32_t payload_dwords,
                          const uint32_t *payload, uint32_t seqnum,
                          uint32_t *out, size_t out_cap, size_t *out_dwords);

/*
 * Protocol-faithful seqnum generator (a6xx_hfi.c:177-182): initialise
 * *counter_inout to 0; each call increments the counter first, then returns
 * counter % 0xFFF. The first value is 1, the 4094th is 4094 (0xFFE), the
 * 4095th is 0 and the 4096th is 1 again; 0xFFF is never produced.
 */
int gpu_hfi_next_seqnum(uint32_t *counter_inout, uint32_t *seq_out);

/*
 * HFI ring buffer model. size_dwords must be a power of two >= 16 (the
 * reference command/response queue size is 1024 dwords, a6xx_hfi.c:813).
 * The struct mirrors the software-visible fields of the reference queue
 * header (a6xx_hfi.h:16-29); the full 12-dword hardware header stays in the
 * GMU glue. history bookkeeping (reference diagnostics only) is omitted.
 */
struct gpu_hfi_ring {
    uint32_t *data;
    uint32_t size_dwords;
    uint32_t read_index;
    uint32_t write_index;
    uint32_t dropped;
    uint32_t rx_request;
    int non_legacy; /* 1 on this device (Adreno 640); 0 = legacy path */
};

int gpu_hfi_ring_init(struct gpu_hfi_ring *ring, uint32_t *data,
                      uint32_t size_dwords, int non_legacy);

/*
 * Write one packet (words, dwords dwords) at the write index. Free space is
 * CIRC_SPACE(write_index, read_index, size) = (read - write - 1) & (size-1).
 * If the space is short the packet is dropped: dropped is incremented and
 * the error returned with the ring contents and both indices unchanged
 * (a6xx_hfi.c:76). After the data words, the non-legacy path pads the ring
 * to the next 4-dword boundary with GPU_HFI_PAD_WORD before updating the
 * write index (a6xx_hfi.c:83-86). The caller guarantees the pad does not
 * overtake unread data exactly as the firmware-side queue discipline does.
 */
int gpu_hfi_ring_write(struct gpu_hfi_ring *ring, const uint32_t *words,
                       uint32_t dwords);

/*
 * Read one packet from the response queue. Empty queue: rx_request is set
 * to 1, *out_dwords = 0, nothing written to out, GPU_HFI_OK returned
 * (a6xx_hfi.c:43-45). Otherwise the header size field (dwords) is checked
 * fail-closed (the reference BUG()s on oversize, a6xx_hfi.c:52; here we
 * return an error, do not advance read_index, do not touch out):
 * n == 0 or n > readable CIRC_CNT is malformed, n > out_cap is a capacity
 * error. On success n dwords are copied with wraparound, the non-legacy
 * path advances read_index = ALIGN(index, 4) % size and *out_dwords = n.
 */
int gpu_hfi_ring_read(struct gpu_hfi_ring *ring, uint32_t *out,
                      uint32_t out_cap, uint32_t *out_dwords);

/*
 * ACK wait state machine. One instance per outstanding H2F command.
 * expected_id is bookkeeping for diagnostics only: the reference matcher
 * (a6xx_hfi.c:105-166) keys on the ret_header seqnum, not the id.
 * last_command_error carries the response error dword when the state
 * machine reaches DONE_ERROR (an addition to the reference for idempotent
 * terminal replay). poll_budget_remaining is the number of poll cycles the
 * caller allows (the reference maps this to 100 us steps / 5000 us total,
 * a6xx_hfi.c:113-114); budget 0 at init means "time out immediately".
 */
struct gpu_hfi_ack_wait {
    uint32_t expected_id;
    uint32_t expected_seqnum;
    uint32_t poll_budget_remaining;
    uint32_t last_gmu_error_code;
    uint32_t last_command_error;
    uint32_t matched_count;
    uint32_t state;
};

int gpu_hfi_ack_init(struct gpu_hfi_ack_wait *w, uint32_t expected_id,
                     uint32_t expected_seqnum, uint32_t poll_budget);

/*
 * Consume one poll cycle in which the response queue was EMPTY. Terminal
 * states are idempotent. ACTIVE with budget 0 (cannot happen after a
 * faithful init, kept for direct field pokes) moves to DONE_TIMEOUT. Each
 * call decrements the budget; when it reaches 0 without a match the state
 * becomes DONE_TIMEOUT and GPU_HFI_ERR_TIMEOUT is returned, otherwise
 * GPU_HFI_ACK_NEED_MORE.
 */
int gpu_hfi_ack_tick_empty(struct gpu_hfi_ack_wait *w);

/*
 * Consume one poll cycle in which a packet frame was read from the response
 * queue (packet_words, packet_dwords). Budget semantics: every call
 * consumes exactly one budget slot; if the frame does not complete the
 * match and the budget is exhausted by this call, the state becomes
 * DONE_TIMEOUT and GPU_HFI_ERR_TIMEOUT is returned (the timeout take
 * precedence over NEED_MORE/MALFORMED reports for that frame).
 *
 * Frame handling (a6xx_hfi.c:105-166):
 * - packet_dwords < 3: malformed, GPU_HFI_ERR_MALFORMED, still ACTIVE;
 * - header id == 100 (F2H_MSG_ERROR): requires >= 2 dwords (else
 *   malformed); code (dword 1) recorded in last_gmu_error_code, keep
 *   waiting (GPU_HFI_ACK_NEED_MORE);
 * - ret_header (dword 1) seqnum bits [31:20] != expected_seqnum: stale late
 *   response, keep waiting, never treated as success or failure;
 * - matched and error (dword 2) != 0: DONE_ERROR, GPU_HFI_ERR_COMMAND_ERROR
 *   with the error value in *result_error and last_command_error;
 * - matched and error == 0: copy min(out_cap, min(avail, 16)) payload
 *   dwords (avail = packet_dwords - 3 clamped to 16) to out_payload,
 *   *out_copied = copy, matched_count++, DONE_OK, GPU_HFI_ACK_OK. Slots of
 *   out_payload beyond copy are never written.
 *
 * Terminal states are idempotent: DONE_OK replays GPU_HFI_ACK_OK without
 * touching out_payload again, DONE_ERROR replays the command error with
 * *result_error = last_command_error, DONE_TIMEOUT replays the timeout.
 */
int gpu_hfi_ack_feed(struct gpu_hfi_ack_wait *w, const uint32_t *packet_words,
                     uint32_t packet_dwords, uint32_t *out_payload,
                     uint32_t out_cap, uint32_t *out_copied,
                     uint32_t *result_error);

#endif /* RAPHAEL_GPU_HFI_H */
