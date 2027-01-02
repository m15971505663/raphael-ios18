/* SPDX-License-Identifier: MIT */
/*
 * pm4_stream.c - freestanding Adreno PM4 command stream encoding core.
 * See pm4_stream.h and userland/gpu/backend/README.md for the format
 * source, guarantees and scope limits.  No libc calls anywhere.
 */
#include "pm4_stream.h"

#define PM4_TYPE4_BASE 0x40000000u
#define PM4_TYPE7_BASE 0x70000000u

uint32_t pm4_odd_bit(uint32_t field)
{
	uint32_t parity = 1u;
	while (field != 0u) {
		parity ^= 1u;
		field &= field - 1u;
	}
	return parity;
}

void pm4_store_le32(uint8_t *dst, uint32_t word)
{
	dst[0] = (uint8_t)(word & 0xffu);
	dst[1] = (uint8_t)((word >> 8) & 0xffu);
	dst[2] = (uint8_t)((word >> 16) & 0xffu);
	dst[3] = (uint8_t)((word >> 24) & 0xffu);
}

pm4_status_t pm4_type4_header(uint32_t reg, uint32_t count, uint32_t *out_header)
{
	uint32_t header;
	if (out_header == NULL || reg > 0x3ffffu || count == 0u ||
	    count > 127u || count - 1u > 0x3ffffu - reg) {
		return PM4_INVALID_ARGUMENT;
	}
	header = PM4_TYPE4_BASE | count | (pm4_odd_bit(count) << 7) |
	    (reg << 8) | (pm4_odd_bit(reg) << 27);
	*out_header = header;
	return PM4_OK;
}

pm4_status_t pm4_type7_header(uint32_t opcode, uint32_t count, uint32_t *out_header)
{
	uint32_t header;
	if (out_header == NULL || opcode > 127u || count > 0x3fffu) {
		return PM4_INVALID_ARGUMENT;
	}
	header = PM4_TYPE7_BASE | count | (pm4_odd_bit(count) << 15) |
	    (opcode << 16) | (pm4_odd_bit(opcode) << 23);
	*out_header = header;
	return PM4_OK;
}

/* Decode one header word by re-encoding the extracted fields and
 * requiring bit-identical rebuild; rejects bad parity bits, garbage in
 * unused positions and out-of-range fields in one step. */
static pm4_status_t pm4_decode_word(uint32_t word, pm4_packet_info_t *info)
{
	uint32_t rebuilt = 0u;
	pm4_status_t status;
	info->header_index = 0u;
	info->type = word >> 28;
	if (info->type == 4u) {
		info->identifier = (word >> 8) & 0x3ffffu;
		info->payload_words = word & 127u;
		status = pm4_type4_header(info->identifier, info->payload_words, &rebuilt);
	} else if (info->type == 7u) {
		info->identifier = (word >> 16) & 127u;
		info->payload_words = word & 0x3fffu;
		status = pm4_type7_header(info->identifier, info->payload_words, &rebuilt);
	} else {
		return PM4_INVALID_HEADER;
	}
	if (status != PM4_OK || rebuilt != word) {
		return PM4_INVALID_HEADER;
	}
	return PM4_OK;
}

static int pm4_ranges_overlap(const void *a, size_t a_bytes,
	const void *b, size_t b_bytes)
{
	const uintptr_t a_lo = (uintptr_t)a;
	const uintptr_t a_hi = a_lo + a_bytes;
	const uintptr_t b_lo = (uintptr_t)b;
	const uintptr_t b_hi = b_lo + b_bytes;
	return a_lo < b_hi && b_lo < a_hi;
}

/* One scan over the stream.  With out == NULL this is a validate-only
 * pass; with out != NULL packet records are written (capacity must be
 * sufficient).  Extent checks use subtraction to avoid overflow. */
static pm4_status_t pm4_scan_pass(const uint32_t *words, size_t word_count,
	pm4_packet_info_t *out, size_t capacity, size_t *out_packets)
{
	size_t at = 0u;
	size_t packets = 0u;
	pm4_packet_info_t info;
	while (at < word_count) {
		pm4_status_t status = pm4_decode_word(words[at], &info);
		if (status != PM4_OK) {
			return status;
		}
		if (info.payload_words > word_count - at - 1u) {
			return PM4_TRUNCATED;
		}
		if (out != NULL) {
			if (packets >= capacity) {
				return PM4_CAPACITY;
			}
			out[packets] = info;
			out[packets].header_index = at;
		}
		++packets;
		at += 1u + info.payload_words;
	}
	*out_packets = packets;
	return PM4_OK;
}

pm4_status_t pm4_parse_plan(const uint32_t *words, size_t word_count,
	pm4_packet_info_t *out, size_t capacity, size_t *out_count)
{
	size_t packets = 0u;
	pm4_status_t status;
	if (out_count == NULL) {
		return PM4_INVALID_ARGUMENT;
	}
	*out_count = 0u;
	if ((word_count != 0u && words == NULL) ||
	    (capacity != 0u && out == NULL)) {
		return PM4_INVALID_ARGUMENT;
	}
	if (words != NULL && out != NULL &&
	    pm4_ranges_overlap(words, word_count * sizeof(*words),
	    out, capacity * sizeof(*out))) {
		return PM4_INVALID_ARGUMENT;
	}
	/* Pass 1: validate the whole input before touching the output. */
	status = pm4_scan_pass(words, word_count, NULL, capacity, &packets);
	if (status != PM4_OK) {
		return status;
	}
	if (packets > capacity) {
		return PM4_CAPACITY;
	}
	/* Pass 2: rewrite the scan and fill the output; every packet was
	 * already validated in pass 1, so no new failure can appear. */
	status = pm4_scan_pass(words, word_count, out, capacity, &packets);
	if (status != PM4_OK) {
		return status;
	}
	*out_count = packets;
	return PM4_OK;
}

pm4_status_t pm4_ring_init(pm4_ring_t *state, uint32_t *ring,
	size_t ring_words, size_t initial_rptr)
{
	if (state == NULL || ring == NULL) {
		return PM4_INVALID_ARGUMENT;
	}
	if (ring_words == 0u || (ring_words & (ring_words - 1u)) != 0u) {
		return PM4_INVALID_ARGUMENT;
	}
	if (initial_rptr >= ring_words) {
		return PM4_INVALID_ARGUMENT;
	}
	state->words = ring;
	state->ring_words = ring_words;
	state->wptr = 0u;
	state->rptr = initial_rptr;
	return PM4_OK;
}

pm4_status_t pm4_ring_append_packet(pm4_ring_t *state,
	const uint32_t *pkt_words, size_t pkt_word_count,
	size_t *written_words)
{
	pm4_packet_info_t info;
	size_t parsed = 0u;
	size_t free_slots;
	size_t needed;
	size_t nop_count = 0u;
	size_t slot;
	size_t i;
	pm4_status_t status;
	if (written_words != NULL) {
		*written_words = 0u;
	}
	if (state == NULL || pkt_words == NULL || pkt_word_count == 0u ||
	    pkt_word_count > state->ring_words) {
		return PM4_INVALID_ARGUMENT;
	}
	/* The appended words must be exactly one complete PM4 packet. */
	status = pm4_parse_plan(pkt_words, pkt_word_count, &info, 1u, &parsed);
	if (status != PM4_OK) {
		return status;
	}
	if (parsed != 1u || (size_t)info.payload_words + 1u != pkt_word_count) {
		return PM4_INVALID_ARGUMENT;
	}
	/* One-slot-reserved model: usable free slots. */
	free_slots = (state->rptr + state->ring_words - state->wptr - 1u) %
	    state->ring_words;
	if (state->wptr + pkt_word_count <= state->ring_words) {
		needed = pkt_word_count;
	} else {
		nop_count = state->ring_words - state->wptr;
		needed = nop_count + pkt_word_count;
	}
	if (needed > free_slots) {
		return PM4_CAPACITY;
	}
	if (nop_count != 0u) {
		/* Wrap gap: fill with NOP words so the reader never decodes
		 * stale data; every gap slot gets a deterministic value. */
		slot = state->wptr;
		while (slot < state->ring_words) {
			state->words[slot] = PM4_NOP_WORD;
			++slot;
		}
		slot = 0u;
	} else {
		slot = state->wptr;
	}
	i = 0u;
	while (i < pkt_word_count) {
		state->words[slot] = pkt_words[i];
		++slot;
		++i;
	}
	state->wptr = slot % state->ring_words;
	if (written_words != NULL) {
		*written_words = needed;
	}
	return PM4_OK;
}
