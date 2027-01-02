/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Adreno 640 GMU HFI protocol core implementation (T-M3-05).
 *
 * Freestanding C11: no libc calls (no memcpy/memset), no allocation, no
 * global mutable state. All buffer accesses are explicit per-element
 * indexing; per-element assignment instead of block copies keeps the
 * object free of libc fold-ins even without -fno-builtin.
 *
 * Reference (idea-level only, independently reimplemented; pinned mainline
 * commit adc218676eef25575469234709c2d87185ca223a):
 *   - a6xx_hfi.h:55-57 header field macros; :16-29 queue header dwords;
 *     :60 payload size 16; :64-82 types/response layouts; :85-180 H2F ids;
 *   - a6xx_hfi.c:67-97 queue_write (CIRC_SPACE, dropped++ when full,
 *     non-legacy 0xfafafafa pad to 4-dword alignment), :28-64 queue_read
 *     (empty -> rx_request = 1; oversize BUG() replaced by fail-closed
 *     errors), :177-182 word0 = (seqnum << 20) | (type << 16) |
 *     (dwords << 8) | id with seqnum = ++counter % 0xfff (modulus 4095,
 *     never 4096, value 0xFFF never produced), :105-166 ACK matching
 *     (id 100 error frames skipped, stale-seqnum responses skipped,
 *     matched error != 0 fails the command), :223 FW version 0x100A0000;
 *   - include/linux/circ_buf.h: CIRC_CNT/CIRC_SPACE, power-of-two size,
 *     one slot reserved;
 *   - a6xx_gmu.c:1726-1744: A640 family is non-legacy (no gmu->legacy).
 */
#include "gpu_hfi.h"

/* Fixed H2F payload dword counts, table-driven (a6xx_hfi.h:85-180). */
struct gpu_hfi_h2f_layout {
    uint32_t id;
    uint32_t payload_dwords;
};

static const struct gpu_hfi_h2f_layout gpu_hfi_h2f_layouts[9] = {
    { GPU_HFI_H2F_MSG_INIT, GPU_HFI_H2F_PAYLOAD_INIT },
    { GPU_HFI_H2F_MSG_FW_VERSION, GPU_HFI_H2F_PAYLOAD_FW_VERSION },
    { GPU_HFI_H2F_MSG_BW_TABLE, GPU_HFI_H2F_PAYLOAD_BW_TABLE },
    { GPU_HFI_H2F_MSG_PERF_TABLE, GPU_HFI_H2F_PAYLOAD_PERF_TABLE },
    { GPU_HFI_H2F_MSG_TEST, GPU_HFI_H2F_PAYLOAD_TEST },
    { GPU_HFI_H2F_MSG_START, GPU_HFI_H2F_PAYLOAD_START },
    { GPU_HFI_H2F_MSG_CORE_FW_START, GPU_HFI_H2F_PAYLOAD_CORE_FW_START },
    { GPU_HFI_H2F_MSG_GX_BW_PERF_VOTE, GPU_HFI_H2F_PAYLOAD_GX_BW_PERF_VOTE },
    { GPU_HFI_H2F_MSG_PREPARE_SLUMBER, GPU_HFI_H2F_PAYLOAD_PREPARE_SLUMBER },
};

int gpu_hfi_encode_header(uint32_t id, uint32_t msg_type, uint32_t dwords,
                          uint32_t seqnum, uint32_t *out_word)
{
    if (out_word == NULL || id > 0xFFu || msg_type > 0xFu ||
        dwords < 1u || dwords > 0xFFu || seqnum > 0xFFFu) {
        return GPU_HFI_ERR_INVALID_ARG;
    }
    *out_word = (seqnum << 20) | (msg_type << 16) | (dwords << 8) | id;
    return GPU_HFI_OK;
}

int gpu_hfi_decode_header(uint32_t word, uint32_t *id, uint32_t *msg_type,
                          uint32_t *dwords, uint32_t *seqnum)
{
    uint32_t id_v;
    uint32_t type_v;
    uint32_t dwords_v;
    uint32_t seqnum_v;

    if (id == NULL || msg_type == NULL || dwords == NULL || seqnum == NULL) {
        return GPU_HFI_ERR_INVALID_ARG;
    }
    id_v = word & 0xFFu;
    type_v = (word >> 16) & 0xFu;
    dwords_v = (word >> 8) & 0xFFu;
    seqnum_v = (word >> 20) & 0xFFFu;
    /* Strict decoder: only the three known message types (a6xx_hfi.h:64-66). */
    if (type_v != GPU_HFI_MSG_CMD && type_v != GPU_HFI_MSG_ACK &&
        type_v != GPU_HFI_MSG_ACK_V1) {
        return GPU_HFI_ERR_INVALID_ARG;
    }
    /* The header dword counts itself, so a zero size field is invalid. */
    if (dwords_v == 0u) {
        return GPU_HFI_ERR_INVALID_ARG;
    }
    *id = id_v;
    *msg_type = type_v;
    *dwords = dwords_v;
    *seqnum = seqnum_v;
    return GPU_HFI_OK;
}

static const struct gpu_hfi_h2f_layout *gpu_hfi_find_layout(uint32_t id)
{
    uint32_t i;

    for (i = 0u; i < 9u; i++) {
        if (gpu_hfi_h2f_layouts[i].id == id) {
            return &gpu_hfi_h2f_layouts[i];
        }
    }
    return NULL;
}

int gpu_hfi_build_h2f_cmd(uint32_t id, uint32_t payload_dwords,
                          const uint32_t *payload, uint32_t seqnum,
                          uint32_t *out, size_t out_cap, size_t *out_dwords)
{
    const struct gpu_hfi_h2f_layout *layout = gpu_hfi_find_layout(id);
    size_t total;
    uint32_t i;

    if (out_dwords != NULL) {
        *out_dwords = 0u;
    }
    if (layout == NULL) {
        return GPU_HFI_ERR_UNSUPPORTED_ID;
    }
    if (out == NULL || payload_dwords != layout->payload_dwords ||
        seqnum > 0xFFFu) {
        return GPU_HFI_ERR_INVALID_ARG;
    }
    total = (size_t)payload_dwords + 1u;
    if (out_cap < total) {
        return GPU_HFI_ERR_INVALID_ARG;
    }
    if (payload == NULL && payload_dwords > 0u) {
        return GPU_HFI_ERR_INVALID_ARG;
    }
    if (payload != NULL && payload_dwords > 0u) {
        /* Reject overlapping out/payload regions; no in-place build. */
        uintptr_t p0 = (uintptr_t)payload;
        uintptr_t p1 = p0 + (size_t)payload_dwords * sizeof(uint32_t);
        uintptr_t o0 = (uintptr_t)out;
        uintptr_t o1 = o0 + total * sizeof(uint32_t);

        if (p0 < o1 && o0 < p1) {
            return GPU_HFI_ERR_INVALID_ARG;
        }
    }
    if (id == GPU_HFI_H2F_MSG_PERF_TABLE) {
        if (payload[0] > 16u || payload[1] > 4u) {
            return GPU_HFI_ERR_INVALID_ARG;
        }
    }
    /* All checks passed - only now write anything (a6xx_hfi.c:177-182). */
    out[0] = (seqnum << 20) | (GPU_HFI_MSG_CMD << 16) |
             ((payload_dwords + 1u) << 8) | id;
    for (i = 0u; i < payload_dwords; i++) {
        out[i + 1u] = payload[i];
    }
    if (out_dwords != NULL) {
        *out_dwords = total;
    }
    return GPU_HFI_OK;
}

int gpu_hfi_next_seqnum(uint32_t *counter_inout, uint32_t *seq_out)
{
    if (counter_inout == NULL || seq_out == NULL) {
        return GPU_HFI_ERR_INVALID_ARG;
    }
    *counter_inout = *counter_inout + 1u;
    *seq_out = *counter_inout % GPU_HFI_SEQNUM_MODULUS;
    return GPU_HFI_OK;
}

/* CIRC_SPACE(write, read, size) with size a power of two (circ_buf.h). */
static uint32_t gpu_hfi_circ_space(uint32_t write_index, uint32_t read_index,
                                   uint32_t size)
{
    return (read_index - write_index - 1u) & (size - 1u);
}

/* CIRC_CNT(write, read, size): currently readable dwords (circ_buf.h). */
static uint32_t gpu_hfi_circ_cnt(uint32_t write_index, uint32_t read_index,
                                 uint32_t size)
{
    return (write_index - read_index) & (size - 1u);
}

int gpu_hfi_ring_init(struct gpu_hfi_ring *ring, uint32_t *data,
                      uint32_t size_dwords, int non_legacy)
{
    if (ring == NULL || data == NULL) {
        return GPU_HFI_ERR_INVALID_ARG;
    }
    if (size_dwords < 16u || (size_dwords & (size_dwords - 1u)) != 0u) {
        return GPU_HFI_ERR_INVALID_ARG;
    }
    ring->data = data;
    ring->size_dwords = size_dwords;
    ring->read_index = 0u;
    ring->write_index = 0u;
    ring->dropped = 0u;
    ring->rx_request = 0u;
    ring->non_legacy = non_legacy;
    return GPU_HFI_OK;
}

int gpu_hfi_ring_write(struct gpu_hfi_ring *ring, const uint32_t *words,
                       uint32_t dwords)
{
    uint32_t size;
    uint32_t space;
    uint32_t index;
    uint32_t i;

    if (ring == NULL || ring->data == NULL || words == NULL || dwords == 0u) {
        return GPU_HFI_ERR_INVALID_ARG;
    }
    size = ring->size_dwords;
    space = gpu_hfi_circ_space(ring->write_index, ring->read_index, size);
    if (space < dwords) {
        /* Drop the packet; ring contents and both indices stay untouched
         * (a6xx_hfi.c:76). */
        ring->dropped = ring->dropped + 1u;
        return GPU_HFI_ERR_NOSPC;
    }
    index = ring->write_index;
    for (i = 0u; i < dwords; i++) {
        ring->data[index] = words[i];
        index = (index + 1u) % size;
    }
    if (ring->non_legacy) {
        /* Pad to the next 4-dword boundary with the fixed "Cookify" word
         * (a6xx_hfi.c:83-86). The firmware-side queue discipline reserves
         * room for this padding; the caller mirrors that guarantee. */
        while ((index % 4u) != 0u) {
            ring->data[index] = GPU_HFI_PAD_WORD;
            index = (index + 1u) % size;
        }
    }
    ring->write_index = index;
    return GPU_HFI_OK;
}

int gpu_hfi_ring_read(struct gpu_hfi_ring *ring, uint32_t *out,
                      uint32_t out_cap, uint32_t *out_dwords)
{
    uint32_t size;
    uint32_t hdr;
    uint32_t n;
    uint32_t cnt;
    uint32_t index;
    uint32_t i;

    if (ring == NULL || ring->data == NULL || out_dwords == NULL) {
        return GPU_HFI_ERR_INVALID_ARG;
    }
    *out_dwords = 0u;
    size = ring->size_dwords;
    if (ring->read_index == ring->write_index) {
        /* Empty: ask the GMU for more data, report zero dwords (a6xx_hfi.c
         * :43-45). */
        ring->rx_request = 1u;
        return GPU_HFI_OK;
    }
    if (out == NULL) {
        return GPU_HFI_ERR_INVALID_ARG;
    }
    hdr = ring->data[ring->read_index];
    n = (hdr >> 8) & 0xFFu;
    /* Fail-closed instead of the reference BUG() (a6xx_hfi.c:52). */
    if (n == 0u) {
        return GPU_HFI_ERR_MALFORMED;
    }
    if (n > out_cap) {
        return GPU_HFI_ERR_CAPACITY;
    }
    cnt = gpu_hfi_circ_cnt(ring->write_index, ring->read_index, size);
    if (n > cnt) {
        /* Tear protection: a header claiming more dwords than the ring
         * currently holds would read stale data past the write index. */
        return GPU_HFI_ERR_MALFORMED;
    }
    index = ring->read_index;
    for (i = 0u; i < n; i++) {
        out[i] = ring->data[index];
        index = (index + 1u) % size;
    }
    if (ring->non_legacy) {
        index = ((index + 3u) & ~3u) % size;
    }
    ring->read_index = index;
    *out_dwords = n;
    return GPU_HFI_OK;
}

int gpu_hfi_ack_init(struct gpu_hfi_ack_wait *w, uint32_t expected_id,
                     uint32_t expected_seqnum, uint32_t poll_budget)
{
    if (w == NULL) {
        return GPU_HFI_ERR_INVALID_ARG;
    }
    w->expected_id = expected_id;
    w->expected_seqnum = expected_seqnum;
    w->poll_budget_remaining = poll_budget;
    w->last_gmu_error_code = 0u;
    w->last_command_error = 0u;
    w->matched_count = 0u;
    /* Budget 0 means "time out immediately" (poll interval 100 us / total
     * 5000 us in the reference, a6xx_hfi.c:113-114; the glue maps them). */
    if (poll_budget == 0u) {
        w->state = GPU_HFI_ACK_STATE_DONE_TIMEOUT;
    } else {
        w->state = GPU_HFI_ACK_STATE_ACTIVE;
    }
    return GPU_HFI_OK;
}

static int gpu_hfi_ack_terminal_result(const struct gpu_hfi_ack_wait *w)
{
    switch (w->state) {
    case GPU_HFI_ACK_STATE_DONE_OK:
        return GPU_HFI_ACK_OK;
    case GPU_HFI_ACK_STATE_DONE_ERROR:
        return GPU_HFI_ERR_COMMAND_ERROR;
    case GPU_HFI_ACK_STATE_DONE_TIMEOUT:
        return GPU_HFI_ERR_TIMEOUT;
    default:
        return GPU_HFI_ACK_NEED_MORE;
    }
}

/* Budget exhaustion takes precedence over the frame report of this cycle. */
static int gpu_hfi_ack_close_cycle(struct gpu_hfi_ack_wait *w, int frame_result)
{
    if (w->poll_budget_remaining == 0u) {
        w->state = GPU_HFI_ACK_STATE_DONE_TIMEOUT;
        return GPU_HFI_ERR_TIMEOUT;
    }
    return frame_result;
}

int gpu_hfi_ack_tick_empty(struct gpu_hfi_ack_wait *w)
{
    if (w == NULL) {
        return GPU_HFI_ERR_INVALID_ARG;
    }
    if (w->state != GPU_HFI_ACK_STATE_ACTIVE) {
        return gpu_hfi_ack_terminal_result(w);
    }
    if (w->poll_budget_remaining == 0u) {
        w->state = GPU_HFI_ACK_STATE_DONE_TIMEOUT;
        return GPU_HFI_ERR_TIMEOUT;
    }
    w->poll_budget_remaining--;
    if (w->poll_budget_remaining == 0u) {
        w->state = GPU_HFI_ACK_STATE_DONE_TIMEOUT;
        return GPU_HFI_ERR_TIMEOUT;
    }
    return GPU_HFI_ACK_NEED_MORE;
}

int gpu_hfi_ack_feed(struct gpu_hfi_ack_wait *w, const uint32_t *packet_words,
                     uint32_t packet_dwords, uint32_t *out_payload,
                     uint32_t out_cap, uint32_t *out_copied,
                     uint32_t *result_error)
{
    uint32_t hdr;
    uint32_t hdr_id;
    uint32_t ret_header;
    uint32_t ret_seqnum;
    uint32_t error;
    uint32_t avail;
    uint32_t copy;
    uint32_t i;

    if (w == NULL) {
        return GPU_HFI_ERR_INVALID_ARG;
    }
    if (result_error != NULL) {
        *result_error = 0u;
    }
    if (out_copied != NULL) {
        *out_copied = 0u;
    }
    if (w->state != GPU_HFI_ACK_STATE_ACTIVE) {
        if (w->state == GPU_HFI_ACK_STATE_DONE_ERROR && result_error != NULL) {
            *result_error = w->last_command_error;
        }
        return gpu_hfi_ack_terminal_result(w);
    }
    if (packet_words == NULL || packet_dwords == 0u) {
        return GPU_HFI_ERR_INVALID_ARG;
    }
    if (w->poll_budget_remaining == 0u) {
        w->state = GPU_HFI_ACK_STATE_DONE_TIMEOUT;
        return GPU_HFI_ERR_TIMEOUT;
    }
    w->poll_budget_remaining--;

    if (packet_dwords < 3u) {
        /* Not even header/ret_header/error fits: malformed (a6xx_hfi.c
         * :105-166 contract; the caller may abort or keep polling). */
        return gpu_hfi_ack_close_cycle(w, GPU_HFI_ERR_MALFORMED);
    }
    hdr = packet_words[0];
    hdr_id = hdr & 0xFFu;
    if (hdr_id == GPU_HFI_F2H_MSG_ERROR) {
        /* F2H error notification: record the code, keep waiting
         * (a6xx_hfi.c:139-146). The >= 2-dword requirement for reading the
         * code (dword 1) is implied by the >= 3-dword check above. */
        w->last_gmu_error_code = packet_words[1];
        return gpu_hfi_ack_close_cycle(w, GPU_HFI_ACK_NEED_MORE);
    }
    ret_header = packet_words[GPU_HFI_RESPONSE_RET_HEADER_DWORD];
    ret_seqnum = (ret_header >> 20) & 0xFFFu;
    if (ret_seqnum != w->expected_seqnum) {
        /* Stale late response of an earlier command: skip it, neither
         * success nor failure (a6xx_hfi.c:147-153). */
        return gpu_hfi_ack_close_cycle(w, GPU_HFI_ACK_NEED_MORE);
    }
    error = packet_words[GPU_HFI_RESPONSE_ERROR_DWORD];
    if (error != 0u) {
        w->last_command_error = error;
        w->state = GPU_HFI_ACK_STATE_DONE_ERROR;
        if (result_error != NULL) {
            *result_error = error;
        }
        return GPU_HFI_ERR_COMMAND_ERROR;
    }
    /* Matched OK: copy min(out_cap, min(avail, 16)) payload dwords,
     * clamped to the dwords actually present in the packet
     * (a6xx_hfi.c:156-160 + the documented hardening). */
    avail = (packet_dwords > 3u) ? (packet_dwords - 3u) : 0u;
    if (avail > GPU_HFI_RESPONSE_PAYLOAD_SIZE) {
        avail = GPU_HFI_RESPONSE_PAYLOAD_SIZE;
    }
    copy = out_cap;
    if (copy > avail) {
        copy = avail;
    }
    if (out_payload != NULL && copy > 0u) {
        for (i = 0u; i < copy; i++) {
            out_payload[i] = packet_words[GPU_HFI_RESPONSE_PAYLOAD_DWORD + i];
        }
    }
    if (out_copied != NULL) {
        *out_copied = copy;
    }
    w->matched_count = w->matched_count + 1u;
    w->state = GPU_HFI_ACK_STATE_DONE_OK;
    return GPU_HFI_ACK_OK;
}
