/* SPDX-License-Identifier: MIT */
/*
 * pm4_stream.h - freestanding Adreno PM4 command stream encoding core.
 *
 * Implements the A-series (Adreno 6xx/7xx) PM4 Type-4 (register sequence)
 * and Type-7 (opcode) packet header format: 18-bit register index with
 * 1..127 payload words, 7-bit opcode with 0..16383 payload words, each
 * field guarded by an odd-parity bit.  Header formulas and the structural
 * decode/validate scheme follow the mechanism documented in the task card
 * T-M3-03, independently re-implemented for this repository (no code
 * copied from the reference project).
 *
 * Scope limits (do not over-claim): this is a pure host-side encoding /
 * structural parsing / ring assembly library.  It does NOT authorize
 * register writes, addresses, opcodes, indirect buffers or hardware
 * submission, and does not implement A6XX-specific opcode or draw-state
 * semantics.
 *
 * Target command stream: little-endian sequence of 32-bit words.  The
 * API operates on logical uint32_t word arrays; use pm4_store_le32 for
 * byte-level output (explicit shift stores, no unaligned casts).
 *
 * Freestanding C11: no libc calls, no dynamic allocation, no mutable
 * global state.  All state lives in caller-owned structs.
 */
#ifndef PM4_STREAM_H
#define PM4_STREAM_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

typedef enum {
	PM4_OK = 0,
	PM4_INVALID_ARGUMENT = 1,
	PM4_INVALID_HEADER = 2,
	PM4_TRUNCATED = 3,
	PM4_CAPACITY = 4
} pm4_status_t;

/* A decoded packet header.  header_index is the index of the header word
 * inside the input word array (filled only by pm4_parse_plan). */
typedef struct {
	size_t header_index;
	uint32_t type; /* 4 (register sequence) or 7 (opcode). */
	uint32_t identifier; /* register index (type 4) or opcode (type 7). */
	uint32_t payload_words;
} pm4_packet_info_t;

/* Word value used to fill ring wrap gaps: PM4 type-0 NOP with zero
 * payload (header word 0x00000000, no payload words). */
#define PM4_NOP_WORD 0x00000000u

/* Odd-parity bit of a field: 1 when the field's popcount is even, 0 when
 * odd, so that field+bit always carries an odd number of ones.  Exported
 * for documentation/testing; encoders use it internally. */
uint32_t pm4_odd_bit(uint32_t field);

/* Store one 32-bit word into a byte buffer in little-endian order using
 * explicit shifts.  dst must provide at least 4 writable bytes. */
void pm4_store_le32(uint8_t *dst, uint32_t word);

/* Type-4 header: 0x40000000 | count | (odd_bit(count) << 7)
 *                      | (reg << 8) | (odd_bit(reg) << 27).
 * Constraints: reg <= 0x3ffff, 1 <= count <= 127, and
 * count - 1 <= 0x3ffff - reg (register range must not overflow).
 * On failure *out_header is not modified; out_header == NULL is rejected. */
pm4_status_t pm4_type4_header(uint32_t reg, uint32_t count,
	uint32_t *out_header);

/* Type-7 header: 0x70000000 | count | (odd_bit(count) << 15)
 *                      | (opcode << 16) | (odd_bit(opcode) << 23).
 * Constraints: opcode <= 127, 0 <= count <= 0x3fff (count == 0 is the
 * allowed empty-payload packet).
 * On failure *out_header is not modified; out_header == NULL is rejected. */
pm4_status_t pm4_type7_header(uint32_t opcode, uint32_t count,
	uint32_t *out_header);

/* Structural parsing of a PM4 word stream into a packet plan.
 *
 * Only packet types 4 and 7 are recognized; each header is validated by
 * re-encoding the extracted fields and requiring the rebuilt word to be
 * bit-identical (this rejects bad parity bits, garbage in unused bit
 * positions and out-of-range fields).  Payload extents are checked with
 * subtraction-based bounds so a truncated stream is reported instead of
 * wrapping.
 *
 * Two-pass discipline: pass 1 validates the ENTIRE input (headers,
 * extents) and counts packets; only if everything passes does pass 2
 * write to out.  On any failure *out_count is set to 0 and not a single
 * byte of out is written.  words is never modified.
 *
 * Capacity: at most `capacity` packet records are supported; if the
 * stream holds more packets PM4_CAPACITY is returned.
 *
 * Empty input (word_count == 0) with out_count != NULL succeeds with
 * *out_count == 0.  words and out must not refer to overlapping memory
 * (checked when both are non-NULL); overlapping ranges are rejected with
 * PM4_INVALID_ARGUMENT. */
pm4_status_t pm4_parse_plan(const uint32_t *words, size_t word_count,
	pm4_packet_info_t *out, size_t capacity, size_t *out_count);

/* Ring assembler state.  The caller owns the `words` array for the whole
 * lifetime of the ring; the library never allocates. */
typedef struct {
	uint32_t *words;
	size_t ring_words; /* always a power of two. */
	size_t wptr; /* next slot to write, < ring_words. */
	size_t rptr; /* next slot to read, < ring_words. */
} pm4_ring_t;

/* Initialize a ring.  ring_words must be a power of two (non-zero) and
 * initial_rptr < ring_words; otherwise PM4_INVALID_ARGUMENT. */
pm4_status_t pm4_ring_init(pm4_ring_t *state, uint32_t *ring,
	size_t ring_words, size_t initial_rptr);

/* Append one complete, already-encoded PM4 packet (header + payload) to
 * the ring.
 *
 * Free-slot model (documented in userland/gpu/backend/README.md): the
 * classic one-slot-reserved circular buffer, usable free slots =
 * (rptr - wptr - 1) mod ring_words.  A full ring (wptr+1 == rptr mod
 * ring_words) reports PM4_CAPACITY with the whole ring array, wptr and
 * rptr left bit-for-bit untouched.
 *
 * Packet placement: when wptr + pkt_word_count <= ring_words the packet
 * is written contiguously at wptr; otherwise the wrap gap [wptr,
 * ring_words) is first filled with PM4_NOP_WORD and the packet is written
 * from index 0.  The gap fill happens only after the capacity check, so a
 * rejected append never writes anything.
 *
 * Validation: the packet words are structurally validated with
 * pm4_parse_plan and must form exactly one complete packet covering the
 * whole input; anything else is rejected without touching the ring.
 * pkt_word_count == 0 or pkt_word_count > ring_words is rejected with
 * PM4_INVALID_ARGUMENT.
 *
 * On success *written_words is the total number of words written into the
 * ring: packet words plus any wrap-gap NOP words.  On failure
 * *written_words is set to 0 (when non-NULL) and the ring is unchanged. */
pm4_status_t pm4_ring_append_packet(pm4_ring_t *state,
	const uint32_t *pkt_words, size_t pkt_word_count,
	size_t *written_words);

#ifdef __cplusplus
}
#endif
#endif /* PM4_STREAM_H */
