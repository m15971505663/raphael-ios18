/* SPDX-License-Identifier: MIT */
/*
 * Host tests for the freestanding PM4 stream core (T-M3-03).
 *
 * Exits non-zero with a "FAIL: ..." line on stdout for the first defect
 * class detected; prints "PM4-TEST-OK" and exits 0 when all checks pass.
 * These tests catch: wrong header bit formulas or parity bits, missing
 * argument validation, parse_plan writing output on failure (zero-change
 * guarantee broken), missing overlap rejection, ring wrap gaps not filled
 * with NOP, ring capacity overwriting unconsumed data, and missing
 * power-of-two ring validation.
 */
#include <inttypes.h>
#include <stdio.h>
#include <string.h>

#include "pm4_stream.h"

#define SENTINEL32 0xAAAAAAAAu
#define RING_SENTINEL 0xDEADBEEFu

/* Output buffer with byte-level sentinel so the parse_plan zero-change
 * guarantee can be verified byte for byte. */
typedef union {
	pm4_packet_info_t infos[8];
	unsigned char bytes[sizeof(pm4_packet_info_t) * 8];
} pm4_out_buf_t;

#define OUT_BUF_SENTINEL 0xAAu

static int g_failures = 0;

#define CHECK(cond, msg)                                                    \
	do {                                                                \
		if (!(cond)) {                                              \
			printf("FAIL: %s (line %d)\n", (msg), __LINE__);    \
			++g_failures;                                       \
			return 1;                                           \
		}                                                           \
	} while (0)

static void out_buf_fill(pm4_out_buf_t *buf)
{
	size_t i;
	for (i = 0; i < sizeof(buf->bytes); ++i) {
		buf->bytes[i] = OUT_BUF_SENTINEL;
	}
}

static int out_buf_untouched(const pm4_out_buf_t *buf)
{
	size_t i;
	for (i = 0; i < sizeof(buf->bytes); ++i) {
		if (buf->bytes[i] != OUT_BUF_SENTINEL) {
			return 0;
		}
	}
	return 1;
}

static int test_type4_known_vectors(void)
{
	uint32_t header = 0u;
	static const struct {
		uint32_t reg, count, expected;
	} vectors[] = {
		{ 0x00000u, 1u, 0x48000001u },
		{ 0x00000u, 127u, 0x4800007fu },
		{ 0x3ffffu, 1u, 0x4bffff01u },
		{ 0x3ff80u, 127u, 0x43ff807fu },
		{ 0x00100u, 2u, 0x40010002u },
		{ 0x00200u, 2u, 0x40020002u },
		{ 0x00300u, 3u, 0x48030083u },
		{ 0x00123u, 4u, 0x48012304u },
		{ 0x3fff0u, 16u, 0x4bfff010u },
		{ 0x00001u, 127u, 0x4000017fu },
	};
	size_t i;
	for (i = 0; i < sizeof(vectors) / sizeof(vectors[0]); ++i) {
		CHECK(pm4_type4_header(vectors[i].reg, vectors[i].count,
			  &header) == PM4_OK,
		    "type4 known vector rejected");
		CHECK(header == vectors[i].expected,
		    "type4 known vector header mismatch");
	}
	return 0;
}

static int test_type4_rejects(void)
{
	uint32_t header = 0x12345678u;
	CHECK(pm4_type4_header(0x40000u, 1u, &header) == PM4_INVALID_ARGUMENT,
	    "type4 reg=0x40000 not rejected");
	CHECK(header == 0x12345678u, "type4 out_header changed on failure");
	CHECK(pm4_type4_header(0u, 0u, &header) == PM4_INVALID_ARGUMENT,
	    "type4 count=0 not rejected");
	CHECK(header == 0x12345678u, "type4 out_header changed on failure 2");
	CHECK(pm4_type4_header(0u, 128u, &header) == PM4_INVALID_ARGUMENT,
	    "type4 count=128 not rejected");
	CHECK(pm4_type4_header(0x3fff00u, 0x101u, &header) ==
		PM4_INVALID_ARGUMENT,
	    "type4 reg range overflow not rejected");
	CHECK(pm4_type4_header(0u, 1u, NULL) == PM4_INVALID_ARGUMENT,
	    "type4 NULL out_header not rejected");
	return 0;
}

static int test_type7_known_vectors(void)
{
	uint32_t header = 0u;
	static const struct {
		uint32_t opcode, count, expected;
	} vectors[] = {
		{ 0x00u, 0u, 0x70808000u },
		{ 0x7fu, 16383u, 0x707fbfffu },
		{ 0x2au, 5u, 0x702a8005u },
		{ 0x05u, 1u, 0x70850001u },
		{ 0x01u, 1u, 0x70010001u },
		{ 0x3fu, 16383u, 0x70bfbfffu },
	};
	size_t i;
	for (i = 0; i < sizeof(vectors) / sizeof(vectors[0]); ++i) {
		CHECK(pm4_type7_header(vectors[i].opcode, vectors[i].count,
			  &header) == PM4_OK,
		    "type7 known vector rejected");
		CHECK(header == vectors[i].expected,
		    "type7 known vector header mismatch");
	}
	return 0;
}

static int test_type7_rejects(void)
{
	uint32_t header = 0x12345678u;
	CHECK(pm4_type7_header(128u, 0u, &header) == PM4_INVALID_ARGUMENT,
	    "type7 opcode=128 not rejected");
	CHECK(header == 0x12345678u, "type7 out_header changed on failure");
	CHECK(pm4_type7_header(0u, 16384u, &header) == PM4_INVALID_ARGUMENT,
	    "type7 count=0x4000 not rejected");
	CHECK(header == 0x12345678u, "type7 out_header changed on failure 2");
	CHECK(pm4_type7_header(0u, 0u, NULL) == PM4_INVALID_ARGUMENT,
	    "type7 NULL out_header not rejected");
	return 0;
}

static int test_parse_valid_stream(void)
{
	/* Three packets: type4 reg=0x100 count=2, type7 opcode=0x2a count=5,
	 * type7 opcode=0x3f count=0 (empty payload). */
	uint32_t h1, h2, h3;
	uint32_t words[10];
	pm4_out_buf_t out;
	size_t count = 99u;
	(void)pm4_type4_header(0x100u, 2u, &h1);
	(void)pm4_type7_header(0x2au, 5u, &h2);
	(void)pm4_type7_header(0x3fu, 0u, &h3);
	words[0] = h1;
	words[1] = 111u;
	words[2] = 222u;
	words[3] = h2;
	words[4] = 1u;
	words[5] = 2u;
	words[6] = 3u;
	words[7] = 4u;
	words[8] = 5u;
	words[9] = h3;
	out_buf_fill(&out);
	CHECK(pm4_parse_plan(words, 10u, out.infos, 3u, &count) == PM4_OK,
	    "valid stream parse failed");
	CHECK(count == 3u, "valid stream packet count wrong");
	CHECK(out.infos[0].header_index == 0u && out.infos[0].type == 4u &&
		out.infos[0].identifier == 0x100u &&
		out.infos[0].payload_words == 2u,
	    "packet 0 info wrong");
	CHECK(out.infos[1].header_index == 3u && out.infos[1].type == 7u &&
		out.infos[1].identifier == 0x2au &&
		out.infos[1].payload_words == 5u,
	    "packet 1 info wrong");
	CHECK(out.infos[2].header_index == 9u && out.infos[2].type == 7u &&
		out.infos[2].identifier == 0x3fu &&
		out.infos[2].payload_words == 0u,
	    "packet 2 info wrong");
	return 0;
}

static int test_parse_edge_cases(void)
{
	uint32_t words[8];
	pm4_out_buf_t out;
	size_t count = 99u;
	uint32_t header;

	/* Empty input succeeds with *out_count == 0. */
	CHECK(pm4_parse_plan(NULL, 0u, NULL, 0u, &count) == PM4_OK,
	    "empty input parse failed");
	CHECK(count == 0u, "empty input out_count not 0");
	CHECK(pm4_parse_plan(NULL, 0u, NULL, 0u, NULL) ==
		PM4_INVALID_ARGUMENT,
	    "NULL out_count not rejected");

	/* Other header types rejected (type 0 NOP word, type 2). */
	words[0] = 0x00000000u;
	out_buf_fill(&out);
	CHECK(pm4_parse_plan(words, 1u, out.infos, 8u, &count) ==
		PM4_INVALID_HEADER,
	    "type 0 header not rejected");
	CHECK(out_buf_untouched(&out), "output written on invalid header");
	CHECK(count == 0u, "out_count not zeroed on invalid header");

	words[0] = 0x20000001u;
	CHECK(pm4_parse_plan(words, 1u, out.infos, 8u, &count) ==
		PM4_INVALID_HEADER,
	    "type 2 header not rejected");

	/* Type 4 with count=0 cannot be rebuilt. */
	words[0] = 0x40000000u;
	CHECK(pm4_parse_plan(words, 1u, out.infos, 8u, &count) ==
		PM4_INVALID_HEADER,
	    "type 4 count=0 header not rejected");

	/* Garbage in unused bit positions: bit 26 (type 4), bit 14 (type 7). */
	(void)pm4_type4_header(0x100u, 2u, &header);
	words[0] = header | 0x04000000u;
	CHECK(pm4_parse_plan(words, 1u, out.infos, 8u, &count) ==
		PM4_INVALID_HEADER,
	    "type 4 unused bit 26 garbage not rejected");
	(void)pm4_type7_header(0x2au, 5u, &header);
	words[0] = header | 0x00004000u;
	CHECK(pm4_parse_plan(words, 1u, out.infos, 8u, &count) ==
		PM4_INVALID_HEADER,
	    "type 7 unused bit 14 garbage not rejected");

	/* Capacity: three complete header-only packets, capacity 1 or 0. */
	(void)pm4_type7_header(0x01u, 0u, &header);
	words[0] = header;
	(void)pm4_type7_header(0x02u, 0u, &header);
	words[1] = header;
	(void)pm4_type7_header(0x03u, 0u, &header);
	words[2] = header;
	out_buf_fill(&out);
	CHECK(pm4_parse_plan(words, 3u, out.infos, 1u, &count) == PM4_CAPACITY,
	    "capacity underflow not reported");
	CHECK(out_buf_untouched(&out), "output written on capacity failure");
	CHECK(count == 0u, "out_count not zeroed on capacity failure");
	CHECK(pm4_parse_plan(words, 3u, out.infos, 0u, &count) == PM4_CAPACITY,
	    "capacity=0 with packets not reported");
	CHECK(out_buf_untouched(&out), "output written on capacity=0 failure");
	return 0;
}

static int test_parse_truncated_and_parity(void)
{
	uint32_t words[4];
	pm4_out_buf_t out;
	size_t count = 99u;
	uint32_t header;

	/* Payload missing exactly one word. */
	(void)pm4_type4_header(0x100u, 3u, &header);
	words[0] = header;
	words[1] = 1u;
	words[2] = 2u;
	out_buf_fill(&out);
	CHECK(pm4_parse_plan(words, 3u, out.infos, 8u, &count) ==
		PM4_TRUNCATED,
	    "truncated payload not reported");
	CHECK(out_buf_untouched(&out), "output written on truncation");
	CHECK(count == 0u, "out_count not zeroed on truncation");

	/* Parity bit tamper on type 4: bit 7 (count parity), bit 27 (reg
	 * parity). */
	(void)pm4_type4_header(0x123u, 4u, &header);
	out_buf_fill(&out);
	words[0] = header ^ (1u << 7);
	CHECK(pm4_parse_plan(words, 1u, out.infos, 8u, &count) ==
		PM4_INVALID_HEADER,
	    "type 4 bit 7 parity tamper not rejected");
	CHECK(out_buf_untouched(&out), "output written on parity tamper");
	words[0] = header ^ (1u << 27);
	CHECK(pm4_parse_plan(words, 1u, out.infos, 8u, &count) ==
		PM4_INVALID_HEADER,
	    "type 4 bit 27 parity tamper not rejected");

	/* Parity bit tamper on type 7: bit 15 (count parity), bit 23
	 * (opcode parity). */
	(void)pm4_type7_header(0x2au, 5u, &header);
	words[0] = header ^ (1u << 15);
	CHECK(pm4_parse_plan(words, 1u, out.infos, 8u, &count) ==
		PM4_INVALID_HEADER,
	    "type 7 bit 15 parity tamper not rejected");
	words[0] = header ^ (1u << 23);
	CHECK(pm4_parse_plan(words, 1u, out.infos, 8u, &count) ==
		PM4_INVALID_HEADER,
	    "type 7 bit 23 parity tamper not rejected");
	CHECK(out_buf_untouched(&out),
	    "output written on type 7 parity tamper");
	return 0;
}

static int test_parse_overlap(void)
{
	uint32_t buf[16];
	size_t count = 99u;
	size_t i;
	for (i = 0; i < 16; ++i) {
		buf[i] = SENTINEL32;
	}
	(void)pm4_type4_header(0x100u, 2u, &buf[0]);
	buf[1] = 1u;
	buf[2] = 2u;
	/* out overlaps the input range (input bytes [0,12), out bytes [8,16)). */
	CHECK(pm4_parse_plan(buf, 3u, (pm4_packet_info_t *)(buf + 2), 2u,
		  &count) == PM4_INVALID_ARGUMENT,
	    "overlapping in/out not rejected");
	CHECK(count == 0u, "out_count not zeroed on overlap");
	CHECK(buf[2] == 2u, "overlapping output slot 0 written");
	for (i = 3; i < 16; ++i) {
		CHECK(buf[i] == SENTINEL32, "memory written on overlap");
	}
	/* Non-overlapping out is accepted (input bytes [0,12), out [16,32)). */
	CHECK(pm4_parse_plan(buf, 3u, (pm4_packet_info_t *)(buf + 4), 2u,
		  &count) == PM4_OK,
	    "non-overlapping parse rejected");
	CHECK(count == 1u, "non-overlapping parse count wrong");
	return 0;
}

static void ring_snapshot(const pm4_ring_t *ring, uint32_t *snapshot)
{
	size_t i;
	for (i = 0; i < ring->ring_words; ++i) {
		snapshot[i] = ring->words[i];
	}
}

static int ring_unchanged(const pm4_ring_t *ring, const uint32_t *snapshot)
{
	size_t i;
	for (i = 0; i < ring->ring_words; ++i) {
		if (ring->words[i] != snapshot[i]) {
			return 0;
		}
	}
	return 1;
}

static int test_ring_init(void)
{
	uint32_t ring[8];
	pm4_ring_t state;
	size_t i;
	for (i = 0; i < 8; ++i) {
		ring[i] = RING_SENTINEL;
	}
	CHECK(pm4_ring_init(&state, ring, 8u, 0u) == PM4_OK,
	    "ring init rejected");
	CHECK(state.wptr == 0u && state.rptr == 0u, "ring init pointers wrong");
	CHECK(pm4_ring_init(&state, ring, 6u, 0u) == PM4_INVALID_ARGUMENT,
	    "non-power-of-two ring_words not rejected");
	CHECK(pm4_ring_init(&state, ring, 0u, 0u) == PM4_INVALID_ARGUMENT,
	    "zero ring_words not rejected");
	CHECK(pm4_ring_init(&state, ring, 8u, 8u) == PM4_INVALID_ARGUMENT,
	    "rptr >= ring_words not rejected");
	CHECK(pm4_ring_init(&state, NULL, 8u, 0u) == PM4_INVALID_ARGUMENT,
	    "NULL ring not rejected");
	CHECK(pm4_ring_init(NULL, ring, 8u, 0u) == PM4_INVALID_ARGUMENT,
	    "NULL state not rejected");
	return 0;
}

static int test_ring_append_and_wrap(void)
{
	uint32_t ring[8];
	pm4_ring_t state;
	uint32_t snapshot[8];
	uint32_t h1, h2, h4, h7;
	uint32_t pkt_a[3], pkt_b[3], pkt_c[4], pkt_d[2], pkt_e[4], pkt_g[3];
	size_t written = 99u;
	size_t i;

	for (i = 0; i < 8; ++i) {
		ring[i] = RING_SENTINEL;
	}
	CHECK(pm4_ring_init(&state, ring, 8u, 0u) == PM4_OK, "ring init");
	(void)pm4_type4_header(0x100u, 2u, &h1);
	(void)pm4_type4_header(0x200u, 2u, &h2);
	(void)pm4_type4_header(0x300u, 3u, &h4);
	(void)pm4_type7_header(0x05u, 1u, &h7);
	pkt_a[0] = h1;
	pkt_a[1] = 11u;
	pkt_a[2] = 12u;
	pkt_b[0] = h2;
	pkt_b[1] = 21u;
	pkt_b[2] = 22u;
	pkt_c[0] = h4;
	pkt_c[1] = 31u;
	pkt_c[2] = 32u;
	pkt_c[3] = 33u;
	pkt_d[0] = h7;
	pkt_d[1] = 77u;
	pkt_e[0] = h4;
	pkt_e[1] = 51u;
	pkt_e[2] = 52u;
	pkt_e[3] = 53u;
	(void)pm4_type4_header(0x400u, 2u, &h4);
	pkt_g[0] = h4;
	pkt_g[1] = 71u;
	pkt_g[2] = 72u;

	/* Append A (3 words) at 0..2, then B (3 words) at 3..5. */
	CHECK(pm4_ring_append_packet(&state, pkt_a, 3u, &written) == PM4_OK,
	    "append A failed");
	CHECK(written == 3u, "append A written_words wrong");
	CHECK(state.wptr == 3u, "append A wptr wrong");
	CHECK(ring[0] == pkt_a[0] && ring[1] == 11u && ring[2] == 12u,
	    "append A contents wrong");
	CHECK(pm4_ring_append_packet(&state, pkt_b, 3u, &written) == PM4_OK,
	    "append B failed");
	CHECK(state.wptr == 6u && ring[3] == pkt_b[0] && ring[4] == 21u &&
		ring[5] == 22u,
	    "append B contents wrong");

	/* wptr=6, rptr=0: free = 1 slot.  Wrap append of 4 words needs
	 * 2 NOP + 4 = 6 slots: rejected with zero change. */
	ring_snapshot(&state, snapshot);
	CHECK(pm4_ring_append_packet(&state, pkt_c, 4u, &written) ==
		PM4_CAPACITY,
	    "wrap capacity overflow not reported");
	CHECK(written == 0u, "written_words not zeroed on capacity failure");
	CHECK(state.wptr == 6u && state.rptr == 0u, "pointers moved on failure");
	CHECK(ring_unchanged(&state, snapshot),
	    "ring modified on capacity failure");

	/* No-wrap append of 2 words needs 2 slots > 1 free: rejected. */
	CHECK(pm4_ring_append_packet(&state, pkt_d, 2u, &written) ==
		PM4_CAPACITY,
	    "no-wrap capacity overflow not reported");
	CHECK(ring_unchanged(&state, snapshot), "ring modified (no-wrap)");

	/* Reader consumes two slots: free = (2+8-6-1) mod 8 = 3. */
	state.rptr = 2u;
	CHECK(pm4_ring_append_packet(&state, pkt_d, 2u, &written) == PM4_OK,
	    "append D after consume failed");
	CHECK(written == 2u, "append D written_words wrong");
	CHECK(state.wptr == 0u, "append D wptr wrap wrong");
	CHECK(ring[6] == pkt_d[0] && ring[7] == 77u, "append D contents wrong");

	/* wptr=0, rptr=2: free = 1.  Append E (4 words, no wrap) rejected. */
	ring_snapshot(&state, snapshot);
	CHECK(pm4_ring_append_packet(&state, pkt_e, 4u, &written) ==
		PM4_CAPACITY,
	    "append E capacity not reported");
	CHECK(ring_unchanged(&state, snapshot), "ring modified (append E)");

	/* Reader consumes to slot 6: free = (6+8-0-1) mod 8 = 5. */
	state.rptr = 6u;
	CHECK(pm4_ring_append_packet(&state, pkt_e, 4u, &written) == PM4_OK,
	    "append E failed");
	CHECK(written == 4u && state.wptr == 4u, "append E written/wptr wrong");
	CHECK(ring[0] == pkt_e[0] && ring[1] == 51u && ring[2] == 52u &&
		ring[3] == 53u,
	    "append E contents wrong");

	/* wptr=4, rptr=6: free = (6+8-4-1) mod 8 = 1.  Append D (2 words)
	 * rejected untouched. */
	ring_snapshot(&state, snapshot);
	CHECK(pm4_ring_append_packet(&state, pkt_d, 2u, &written) ==
		PM4_CAPACITY,
	    "append D capacity not reported");
	CHECK(ring_unchanged(&state, snapshot), "ring modified (append D)");
	/* Reader consumes to slot 4: free = 7.  D lands at 4..5. */
	state.rptr = 4u;
	CHECK(pm4_ring_append_packet(&state, pkt_d, 2u, &written) == PM4_OK,
	    "append D failed");
	CHECK(written == 2u && state.wptr == 6u, "append D written/wptr wrong");
	CHECK(ring[4] == pkt_d[0] && ring[5] == 77u, "append D contents wrong");

	/* Wrap append C (4 words) at wptr=6: wrap gap slots 6..7 filled with
	 * exactly 2 NOP words, packet at 0..3, written = 2 + 4 = 6.
	 * free = (4+8-6-1) mod 8 = 5 < 6 -> first rejected untouched. */
	ring_snapshot(&state, snapshot);
	CHECK(pm4_ring_append_packet(&state, pkt_c, 4u, &written) ==
		PM4_CAPACITY,
	    "wrap append C capacity not reported");
	CHECK(ring_unchanged(&state, snapshot), "ring modified (wrap C)");
	/* Reader consumes to slot 6: free = (6+8-6-1) mod 8 = 7 -> succeeds. */
	state.rptr = 6u;
	CHECK(pm4_ring_append_packet(&state, pkt_c, 4u, &written) == PM4_OK,
	    "wrap append C failed");
	CHECK(written == 6u, "wrap append C written_words wrong");
	CHECK(state.wptr == 4u, "wrap append C wptr wrong");
	CHECK(ring[6] == PM4_NOP_WORD && ring[7] == PM4_NOP_WORD,
	    "wrap gap not fully filled with NOP words");
	CHECK(ring[0] == pkt_c[0] && ring[1] == 31u && ring[2] == 32u &&
		ring[3] == 33u,
	    "wrap append C packet contents wrong");
	CHECK(ring[4] == pkt_d[0] && ring[5] == 77u,
	    "wrap append C clobbered live slots 4..5");

	/* Append G (3 words) at wptr=4 (no wrap, needs 3 slots):
	 * free = 1 -> rejected; then rptr=4 -> free = 7 -> lands 4..6,
	 * wptr = 7. */
	ring_snapshot(&state, snapshot);
	CHECK(pm4_ring_append_packet(&state, pkt_g, 3u, &written) ==
		PM4_CAPACITY,
	    "append G capacity not reported");
	CHECK(ring_unchanged(&state, snapshot), "ring modified (append G)");
	state.rptr = 4u;
	CHECK(pm4_ring_append_packet(&state, pkt_g, 3u, &written) == PM4_OK,
	    "append G failed");
	CHECK(written == 3u && state.wptr == 7u, "append G written/wptr wrong");
	CHECK(ring[4] == pkt_g[0] && ring[5] == 71u && ring[6] == 72u,
	    "append G contents wrong");

	/* Single-NOP wrap append E (4 words) at wptr=7: wrap gap is exactly
	 * slot 7 (1 NOP word), packet at 0..3, written = 1 + 4 = 5.
	 * Reader consumes to slot 6: free = (6+8-7-1) mod 8 = 6 -> succeeds. */
	state.rptr = 6u;
	CHECK(pm4_ring_append_packet(&state, pkt_e, 4u, &written) == PM4_OK,
	    "single-NOP wrap append E failed");
	CHECK(written == 5u, "wrap append E written_words wrong");
	CHECK(state.wptr == 4u, "wrap append E wptr wrong");
	CHECK(ring[7] == PM4_NOP_WORD, "wrap gap slot 7 not NOP");
	CHECK(ring[0] == pkt_e[0] && ring[1] == 51u && ring[2] == 52u &&
		ring[3] == 53u,
	    "wrap append E packet contents wrong");
	return 0;
}

static int test_ring_full_and_rejects(void)
{
	uint32_t ring[4];
	pm4_ring_t state;
	uint32_t snapshot[4];
	uint32_t header, h7nop;
	uint32_t pkt3[3], pkt1[1];
	uint32_t big[9];
	uint32_t bad_header[3];
	uint32_t short_pkt[2];
	uint32_t two[2];
	size_t written = 99u;
	size_t i;

	for (i = 0; i < 4; ++i) {
		ring[i] = RING_SENTINEL;
	}
	CHECK(pm4_ring_init(&state, ring, 4u, 0u) == PM4_OK, "ring4 init");
	(void)pm4_type4_header(0x100u, 2u, &header);
	pkt3[0] = header;
	pkt3[1] = 1u;
	pkt3[2] = 2u;
	(void)pm4_type7_header(0x05u, 0u, &h7nop);
	pkt1[0] = h7nop;

	CHECK(pm4_ring_append_packet(&state, pkt3, 3u, &written) == PM4_OK,
	    "ring4 append pkt3 failed");
	CHECK(written == 3u && state.wptr == 3u, "ring4 pkt3 written/wptr");
	/* Full ring: free = (0+4-3-1) mod 4 = 0. */
	ring_snapshot(&state, snapshot);
	CHECK(pm4_ring_append_packet(&state, pkt1, 1u, &written) ==
		PM4_CAPACITY,
	    "full ring capacity not reported");
	CHECK(ring_unchanged(&state, snapshot), "full ring snapshot changed");
	CHECK(state.wptr == 3u && state.rptr == 0u, "full ring pointers moved");
	/* Consume one slot: free = 1; header-only packet fits exactly. */
	state.rptr = 1u;
	CHECK(pm4_ring_append_packet(&state, pkt1, 1u, &written) == PM4_OK,
	    "ring4 append pkt1 failed");
	CHECK(written == 1u && state.wptr == 0u, "ring4 pkt1 written/wptr");
	CHECK(ring[3] == pkt1[0], "ring4 pkt1 contents wrong");
	/* Full again: free = (1+4-0-1) mod 4 = 0. */
	ring_snapshot(&state, snapshot);
	CHECK(pm4_ring_append_packet(&state, pkt1, 1u, &written) ==
		PM4_CAPACITY,
	    "refilled ring capacity not reported");
	CHECK(ring_unchanged(&state, snapshot), "refilled ring changed");

	/* Packet larger than the ring: rejected before any read. */
	CHECK(pm4_ring_append_packet(&state, big, 9u, &written) ==
		PM4_INVALID_ARGUMENT,
	    "oversized packet not rejected");
	CHECK(ring_unchanged(&state, snapshot), "ring modified (oversized)");

	/* Structurally invalid packet contents: rejected untouched. */
	(void)pm4_type4_header(0x200u, 2u, &header);
	bad_header[0] = header ^ (1u << 7);
	bad_header[1] = 1u;
	bad_header[2] = 2u;
	CHECK(pm4_ring_append_packet(&state, bad_header, 3u, &written) ==
		PM4_INVALID_HEADER,
	    "invalid packet header not rejected");
	CHECK(ring_unchanged(&state, snapshot), "ring modified (bad header)");
	short_pkt[0] = header; /* count=2 but only 1 payload word follows */
	short_pkt[1] = 1u;
	CHECK(pm4_ring_append_packet(&state, short_pkt, 2u, &written) ==
		PM4_TRUNCATED,
	    "truncated packet not rejected");
	CHECK(ring_unchanged(&state, snapshot),
	    "ring modified (truncated packet)");
	two[0] = h7nop; /* two header-only packets in one append */
	two[1] = h7nop;
	CHECK(pm4_ring_append_packet(&state, two, 2u, &written) != PM4_OK,
	    "two-packet append not rejected");
	CHECK(ring_unchanged(&state, snapshot), "ring modified (two packets)");

	CHECK(pm4_ring_append_packet(&state, NULL, 1u, &written) ==
		PM4_INVALID_ARGUMENT,
	    "NULL pkt_words not rejected");
	CHECK(pm4_ring_append_packet(&state, pkt1, 0u, &written) ==
		PM4_INVALID_ARGUMENT,
	    "zero-length packet not rejected");
	CHECK(pm4_ring_append_packet(NULL, pkt1, 1u, &written) ==
		PM4_INVALID_ARGUMENT,
	    "NULL state not rejected");
	return 0;
}

static int test_store_le32(void)
{
	uint8_t bytes[4] = { 0xffu, 0xffu, 0xffu, 0xffu };
	pm4_store_le32(bytes, 0x12345678u);
	CHECK(bytes[0] == 0x78u && bytes[1] == 0x56u && bytes[2] == 0x34u &&
		bytes[3] == 0x12u,
	    "pm4_store_le32 byte order wrong");
	pm4_store_le32(bytes, 0x00000001u);
	CHECK(bytes[0] == 0x01u && bytes[1] == 0x00u && bytes[2] == 0x00u &&
		bytes[3] == 0x00u,
	    "pm4_store_le32 low word wrong");
	return 0;
}

int main(void)
{
	g_failures = 0;
	(void)test_type4_known_vectors();
	(void)test_type4_rejects();
	(void)test_type7_known_vectors();
	(void)test_type7_rejects();
	(void)test_parse_valid_stream();
	(void)test_parse_edge_cases();
	(void)test_parse_truncated_and_parity();
	(void)test_parse_overlap();
	(void)test_ring_init();
	(void)test_ring_append_and_wrap();
	(void)test_ring_full_and_rejects();
	(void)test_store_le32();
	if (g_failures != 0) {
		printf("PM4-TEST: %d failure(s)\n", g_failures);
		return 1;
	}
	printf("PM4-TEST-OK\n");
	return 0;
}
