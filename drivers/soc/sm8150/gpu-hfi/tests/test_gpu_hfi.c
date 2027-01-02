/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host test for the Adreno 640 GMU HFI protocol core (T-M3-05).
 *
 * Catches: header word0 bitfields drifting from the pinned layout (seqnum
 * bits 31:20, type bits 19:16, dword-size bits 15:8, id bits 7:0), the
 * seqnum modulus drifting from % 0xFFF to % 0x1000, H2F payload dword
 * counts or PERF_TABLE level bounds drifting from a6xx_hfi.h:85-180,
 * encoders writing before all validation passes, CIRC_SPACE off-by-one
 * that would overwrite unread ring data, missing 0xfafafafa alignment
 * padding or read-index alignment on the non-legacy (A640) path, legacy
 * path bleeding padding/alignment in, fail-closed read guarantees
 * (oversized/torn/forged headers must not advance read_index or crash),
 * full-ring drops that mutate the ring, and ACK matching that treats
 * stale-seqnum late responses as success, misses F2H error codes, or
 * mis-clamps the payload copy against min(out_cap, min(avail, 16)).
 *
 * "fuzz" mode reads 32-bit little-endian words from stdin: word 0 is the
 * PRNG seed, then [op, arg] pairs drive random ring init/write/read
 * sequences and print a summary line; tests/test_gpu_hfi.py mirrors the
 * exact same model independently in Python and compares every field.
 */
#include "gpu_hfi.h"

#include <inttypes.h>
#include <stdio.h>
#include <string.h>

#define DIM(a) (sizeof(a) / sizeof((a)[0]))

static int failures;

#define CHECK(cond)                                                          \
    do {                                                                     \
        if (!(cond)) {                                                       \
            printf("FAIL: %s:%d: %s\n", __FILE__, __LINE__, #cond);          \
            failures++;                                                      \
        }                                                                    \
    } while (0)

#define CHECK_EQ_U32(actual, expected)                                       \
    do {                                                                     \
        uint32_t a_ = (actual);                                              \
        uint32_t e_ = (expected);                                            \
        if (a_ != e_) {                                                      \
            printf("FAIL: %s:%d: %s == %" PRIu32 ", want %" PRIu32 "\n",     \
                   __FILE__, __LINE__, #actual, a_, e_);                     \
            failures++;                                                      \
        }                                                                    \
    } while (0)

static uint32_t header_word(uint32_t id, uint32_t type, uint32_t dwords,
                            uint32_t seqnum)
{
    return (seqnum << 20) | (type << 16) | (dwords << 8) | id;
}

static void test_header_codec(void)
{
    uint32_t word = 0xDEADBEEFu;
    uint32_t id = 9u;
    uint32_t type = 9u;
    uint32_t dwords = 9u;
    uint32_t seqnum = 9u;
    int rc;

    /* Known vector: START(10), CMD type 0, 1 dword, seqnum 1. */
    rc = gpu_hfi_encode_header(10u, GPU_HFI_MSG_CMD, 1u, 1u, &word);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
    CHECK_EQ_U32(word, 0x10010Au);

    /* Maximum boundary: id=0xFF, type=ACK_V1, dwords=255, seqnum=0xFFE. */
    rc = gpu_hfi_encode_header(0xFFu, GPU_HFI_MSG_ACK_V1, 255u, 0xFFEu, &word);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
    CHECK_EQ_U32(word, header_word(0xFFu, 2u, 255u, 0xFFEu));
    rc = gpu_hfi_decode_header(word, &id, &type, &dwords, &seqnum);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
    CHECK_EQ_U32(id, 0xFFu);
    CHECK_EQ_U32(type, 2u);
    CHECK_EQ_U32(dwords, 255u);
    CHECK_EQ_U32(seqnum, 0xFFEu);

    /* seqnum 0 roundtrip (wrap produces it). */
    rc = gpu_hfi_encode_header(5u, GPU_HFI_MSG_CMD, 1u, 0u, &word);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
    rc = gpu_hfi_decode_header(word, &id, &type, &dwords, &seqnum);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
    CHECK_EQ_U32(id, 5u);
    CHECK_EQ_U32(type, 0u);
    CHECK_EQ_U32(dwords, 1u);
    CHECK_EQ_U32(seqnum, 0u);

    /* Rejections leave the output untouched. */
    word = 0x5A5A5A5Au;
    CHECK_EQ_U32((uint32_t)gpu_hfi_encode_header(10u, 0u, 0u, 1u, &word),
                 (uint32_t)GPU_HFI_ERR_INVALID_ARG);
    CHECK_EQ_U32(word, 0x5A5A5A5Au);
    CHECK_EQ_U32((uint32_t)gpu_hfi_encode_header(10u, 0u, 256u, 1u, &word),
                 (uint32_t)GPU_HFI_ERR_INVALID_ARG);
    CHECK_EQ_U32(word, 0x5A5A5A5Au);
    CHECK_EQ_U32((uint32_t)gpu_hfi_encode_header(0x100u, 0u, 1u, 1u, &word),
                 (uint32_t)GPU_HFI_ERR_INVALID_ARG);
    CHECK_EQ_U32(word, 0x5A5A5A5Au);
    CHECK_EQ_U32((uint32_t)gpu_hfi_encode_header(10u, 0u, 1u, 0x1000u, &word),
                 (uint32_t)GPU_HFI_ERR_INVALID_ARG);
    CHECK_EQ_U32(word, 0x5A5A5A5Au);
    CHECK_EQ_U32((uint32_t)gpu_hfi_encode_header(10u, 0u, 1u, 1u, NULL),
                 (uint32_t)GPU_HFI_ERR_INVALID_ARG);

    /* Strict decoder: unknown message types and zero dword size rejected. */
    id = 1u;
    type = 1u;
    dwords = 1u;
    seqnum = 1u;
    CHECK_EQ_U32(
        (uint32_t)gpu_hfi_decode_header(header_word(7u, 3u, 2u, 4u), &id,
                                        &type, &dwords, &seqnum),
        (uint32_t)GPU_HFI_ERR_INVALID_ARG);
    CHECK_EQ_U32(id, 1u);
    CHECK_EQ_U32(type, 1u);
    CHECK_EQ_U32(dwords, 1u);
    CHECK_EQ_U32(seqnum, 1u);
    CHECK_EQ_U32(
        (uint32_t)gpu_hfi_decode_header(header_word(7u, 0u, 0u, 4u), &id,
                                        &type, &dwords, &seqnum),
        (uint32_t)GPU_HFI_ERR_INVALID_ARG);
    CHECK_EQ_U32(dwords, 1u);
}

static void test_h2f_builds(void)
{
    static const struct {
        uint32_t id;
        uint32_t payload_dwords;
    } table[9] = {
        { GPU_HFI_H2F_MSG_INIT, 4u },
        { GPU_HFI_H2F_MSG_FW_VERSION, 1u },
        { GPU_HFI_H2F_MSG_BW_TABLE, 159u },
        { GPU_HFI_H2F_MSG_PERF_TABLE, 58u },
        { GPU_HFI_H2F_MSG_TEST, 0u },
        { GPU_HFI_H2F_MSG_START, 0u },
        { GPU_HFI_H2F_MSG_CORE_FW_START, 1u },
        { GPU_HFI_H2F_MSG_GX_BW_PERF_VOTE, 3u },
        { GPU_HFI_H2F_MSG_PREPARE_SLUMBER, 2u },
    };
    uint32_t payload[160];
    uint32_t out[256];
    size_t out_dwords = 99u;
    uint32_t seq = 0x123u;
    uint32_t i;
    int rc;

    for (i = 0u; i < DIM(payload); i++) {
        payload[i] = i * 3u + 1u;
    }

    for (i = 0u; i < DIM(table); i++) {
        size_t k;
        for (k = 0u; k < DIM(out); k++) {
            out[k] = 0xA5A5A5A5u;
        }
        rc = gpu_hfi_build_h2f_cmd(table[i].id, table[i].payload_dwords,
                                   table[i].payload_dwords > 0u ? payload
                                                                : NULL,
                                   seq, out, DIM(out), &out_dwords);
        CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
        CHECK_EQ_U32((uint32_t)out_dwords, table[i].payload_dwords + 1u);
        CHECK_EQ_U32(out[0],
                     header_word(table[i].id, GPU_HFI_MSG_CMD,
                                 table[i].payload_dwords + 1u, seq));
        for (k = 0u; k < table[i].payload_dwords; k++) {
            CHECK_EQ_U32(out[k + 1u], payload[k]);
        }
        for (k = out_dwords; k < DIM(out); k++) {
            CHECK_EQ_U32(out[k], 0xA5A5A5A5u);
        }
    }

    /* FW_VERSION with the reference-supported version value. */
    payload[0] = GPU_HFI_SUPPORTED_FW_VERSION;
    rc = gpu_hfi_build_h2f_cmd(GPU_HFI_H2F_MSG_FW_VERSION, 1u, payload, seq,
                               out, DIM(out), &out_dwords);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
    CHECK_EQ_U32(out[1], 0x100A0000u);

    /* PERF_TABLE level bounds: 16/4 pass, 17 or 5 rejected. */
    payload[0] = 16u;
    payload[1] = 4u;
    rc = gpu_hfi_build_h2f_cmd(GPU_HFI_H2F_MSG_PERF_TABLE, 58u, payload, seq,
                               out, DIM(out), &out_dwords);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
    payload[0] = 17u;
    out_dwords = 7u;
    memset(out, 0x5A, sizeof(out));
    rc = gpu_hfi_build_h2f_cmd(GPU_HFI_H2F_MSG_PERF_TABLE, 58u, payload, seq,
                               out, DIM(out), &out_dwords);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_ERR_INVALID_ARG);
    CHECK_EQ_U32((uint32_t)out_dwords, 0u);
    CHECK_EQ_U32(out[0], 0x5A5A5A5Au);
    payload[0] = 16u;
    payload[1] = 5u;
    rc = gpu_hfi_build_h2f_cmd(GPU_HFI_H2F_MSG_PERF_TABLE, 58u, payload, seq,
                               out, DIM(out), &out_dwords);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_ERR_INVALID_ARG);
    CHECK_EQ_U32(out[0], 0x5A5A5A5Au);

    /* BW_TABLE: exactly 159 payload dwords; 158/160 rejected. */
    payload[0] = 0u;
    payload[1] = 0u;
    rc = gpu_hfi_build_h2f_cmd(GPU_HFI_H2F_MSG_BW_TABLE, 159u, payload, seq,
                               out, DIM(out), &out_dwords);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
    CHECK_EQ_U32((uint32_t)out_dwords, 160u);
    rc = gpu_hfi_build_h2f_cmd(GPU_HFI_H2F_MSG_BW_TABLE, 158u, payload, seq,
                               out, DIM(out), &out_dwords);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_ERR_INVALID_ARG);
    rc = gpu_hfi_build_h2f_cmd(GPU_HFI_H2F_MSG_BW_TABLE, 160u, payload, seq,
                               out, DIM(out), &out_dwords);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_ERR_INVALID_ARG);

    /* Unsupported ids leave out untouched and report UNSUPPORTED_ID. */
    {
        static const uint32_t bad_ids[7] = { 2u, 6u, 7u, 8u, 9u, 100u, 126u };
        uint32_t j;
        for (j = 0u; j < DIM(bad_ids); j++) {
            memset(out, 0x5A, sizeof(out));
            out_dwords = 42u;
            rc = gpu_hfi_build_h2f_cmd(bad_ids[j], 1u, payload, seq, out,
                                       DIM(out), &out_dwords);
            CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_ERR_UNSUPPORTED_ID);
            CHECK_EQ_U32((uint32_t)out_dwords, 0u);
            CHECK_EQ_U32(out[0], 0x5A5A5A5Au);
        }
    }

    /* Zero-payload ids accept NULL payload. */
    rc = gpu_hfi_build_h2f_cmd(GPU_HFI_H2F_MSG_TEST, 0u, NULL, seq, out,
                               DIM(out), &out_dwords);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
    CHECK_EQ_U32(out[0], header_word(GPU_HFI_H2F_MSG_TEST, 0u, 1u, seq));

    /* Argument failures: NULL payload with dwords, small out_cap, big
     * seqnum, and overlapping in/out regions. */
    rc = gpu_hfi_build_h2f_cmd(GPU_HFI_H2F_MSG_INIT, 4u, NULL, seq, out,
                               DIM(out), &out_dwords);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_ERR_INVALID_ARG);
    rc = gpu_hfi_build_h2f_cmd(GPU_HFI_H2F_MSG_INIT, 4u, payload, seq, out, 4u,
                               &out_dwords);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_ERR_INVALID_ARG);
    rc = gpu_hfi_build_h2f_cmd(GPU_HFI_H2F_MSG_INIT, 4u, payload, 0x1000u, out,
                               DIM(out), &out_dwords);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_ERR_INVALID_ARG);
    rc = gpu_hfi_build_h2f_cmd(GPU_HFI_H2F_MSG_INIT, 4u, payload, seq, out,
                               DIM(out), NULL);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
    {
        uint32_t *alias = out; /* in-place: rejected */
        rc = gpu_hfi_build_h2f_cmd(GPU_HFI_H2F_MSG_INIT, 4u, alias, seq, out,
                                   DIM(out), &out_dwords);
        CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_ERR_INVALID_ARG);
        alias = out + 2u; /* overlapping tails: rejected */
        rc = gpu_hfi_build_h2f_cmd(GPU_HFI_H2F_MSG_INIT, 4u, alias, seq, out,
                                   DIM(out), &out_dwords);
        CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_ERR_INVALID_ARG);
    }
}

static void test_seqnum_generator(void)
{
    uint32_t counter = 0u;
    uint32_t seq = 0xFFFFu;
    uint32_t i;

    CHECK_EQ_U32((uint32_t)gpu_hfi_next_seqnum(&counter, &seq),
                 (uint32_t)GPU_HFI_OK);
    CHECK_EQ_U32(seq, 1u);
    CHECK_EQ_U32((uint32_t)gpu_hfi_next_seqnum(&counter, &seq),
                 (uint32_t)GPU_HFI_OK);
    CHECK_EQ_U32(seq, 2u);
    CHECK_EQ_U32((uint32_t)gpu_hfi_next_seqnum(&counter, &seq),
                 (uint32_t)GPU_HFI_OK);
    CHECK_EQ_U32(seq, 3u);

    /* Wrap boundary: calls 4093..4097 return 4093, 4094, 0, 1, 2 - the
     * modulus is 0xFFF (4095), so 0xFFF itself is never produced. */
    counter = 4092u;
    CHECK_EQ_U32((uint32_t)gpu_hfi_next_seqnum(&counter, &seq),
                 (uint32_t)GPU_HFI_OK);
    CHECK_EQ_U32(seq, 4093u);
    CHECK_EQ_U32((uint32_t)gpu_hfi_next_seqnum(&counter, &seq),
                 (uint32_t)GPU_HFI_OK);
    CHECK_EQ_U32(seq, 4094u);
    CHECK_EQ_U32((uint32_t)gpu_hfi_next_seqnum(&counter, &seq),
                 (uint32_t)GPU_HFI_OK);
    CHECK_EQ_U32(seq, 0u);
    CHECK_EQ_U32((uint32_t)gpu_hfi_next_seqnum(&counter, &seq),
                 (uint32_t)GPU_HFI_OK);
    CHECK_EQ_U32(seq, 1u);
    CHECK_EQ_U32((uint32_t)gpu_hfi_next_seqnum(&counter, &seq),
                 (uint32_t)GPU_HFI_OK);
    CHECK_EQ_U32(seq, 2u);

    counter = 0u;
    for (i = 0u; i < 8200u; i++) {
        CHECK((gpu_hfi_next_seqnum(&counter, &seq) == GPU_HFI_OK));
        CHECK(seq != 0xFFFu);
        if (failures != 0) {
            return;
        }
    }
    CHECK_EQ_U32((uint32_t)gpu_hfi_next_seqnum(NULL, &seq),
                 (uint32_t)GPU_HFI_ERR_INVALID_ARG);
}

static void test_ring_basic_non_legacy(void)
{
    static uint32_t data[16];
    static uint32_t out[16];
    struct gpu_hfi_ring ring;
    uint32_t n = 99u;
    uint32_t i;
    int rc;

    memset(data, 0, sizeof(data));
    memset(out, 0, sizeof(out));
    CHECK_EQ_U32((uint32_t)gpu_hfi_ring_init(&ring, data, 16u, 1),
                 (uint32_t)GPU_HFI_OK);
    CHECK_EQ_U32(ring.read_index, 0u);
    CHECK_EQ_U32(ring.write_index, 0u);
    CHECK_EQ_U32(ring.dropped, 0u);
    CHECK_EQ_U32(ring.rx_request, 0u);

    /* Empty read: rx_request set, zero dwords, out untouched. */
    out[0] = 0xC0DEC0DEu;
    rc = gpu_hfi_ring_read(&ring, out, DIM(out), &n);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
    CHECK_EQ_U32(n, 0u);
    CHECK_EQ_U32(ring.rx_request, 1u);
    CHECK_EQ_U32(out[0], 0xC0DEC0DEu);

    /* One-dword TEST packet: non-legacy pads 1..3 with 0xfafafafa. */
    {
        uint32_t pkt[1];
        pkt[0] = header_word(GPU_HFI_H2F_MSG_TEST, 0u, 1u, 1u);
        rc = gpu_hfi_ring_write(&ring, pkt, 1u);
        CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
        CHECK_EQ_U32(ring.write_index, 4u);
        CHECK_EQ_U32(ring.read_index, 0u);
        CHECK_EQ_U32(data[0], pkt[0]);
        for (i = 1u; i <= 3u; i++) {
            CHECK_EQ_U32(data[i], GPU_HFI_PAD_WORD);
        }
    }
    rc = gpu_hfi_ring_read(&ring, out, DIM(out), &n);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
    CHECK_EQ_U32(n, 1u);
    CHECK_EQ_U32(out[0], header_word(GPU_HFI_H2F_MSG_TEST, 0u, 1u, 1u));
    /* Read index aligned 4 (1 -> 4). */
    CHECK_EQ_U32(ring.read_index, 4u);

    /* Full-ring drop: three 4-dword packets fill the ring up to the one
     * reserved slot (w wraps to 0, r=4 leaves space 3); the fourth packet
     * is dropped with ring contents and indices untouched. */
    {
        uint32_t pkt[4];
        uint32_t snapshot[16];
        pkt[0] = header_word(GPU_HFI_H2F_MSG_TEST, 0u, 4u, 2u);
        pkt[1] = 11u;
        pkt[2] = 22u;
        pkt[3] = 33u;
        for (i = 0u; i < 3u; i++) {
            rc = gpu_hfi_ring_write(&ring, pkt, 4u);
            CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
        }
        /* 4 + 3*4 = 16 dwords consumed by writes; write index wraps to 0. */
        CHECK_EQ_U32(ring.write_index, 0u);
        CHECK_EQ_U32(ring.read_index, 4u);
        memcpy(snapshot, data, sizeof(data));
        rc = gpu_hfi_ring_write(&ring, pkt, 4u);
        CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_ERR_NOSPC);
        CHECK_EQ_U32(ring.dropped, 1u);
        CHECK_EQ_U32(ring.write_index, 0u);
        CHECK_EQ_U32(ring.read_index, 4u);
        CHECK(memcmp(snapshot, data, sizeof(data)) == 0);
    }
}

static void test_ring_wrap_and_align(void)
{
    static uint32_t data[16];
    static uint32_t out[16];
    struct gpu_hfi_ring ring;
    uint32_t n;
    uint32_t i;
    int rc;

    /* Write-side wrap with padding: w=14, r=8, space=9; a 3-dword packet
     * lands on 14,15,0 and pads 1..3 with 0xfafafafa (all inside the free
     * region), ending aligned at w=4. */
    memset(data, 0, sizeof(data));
    CHECK_EQ_U32((uint32_t)gpu_hfi_ring_init(&ring, data, 16u, 1),
                 (uint32_t)GPU_HFI_OK);
    {
        uint32_t pkt[3] = { 0x11111111u, 0x22222222u, 0x33333333u };

        ring.read_index = 8u;
        ring.write_index = 14u;
        rc = gpu_hfi_ring_write(&ring, pkt, 3u);
        CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
        CHECK_EQ_U32(data[14], 0x11111111u);
        CHECK_EQ_U32(data[15], 0x22222222u);
        CHECK_EQ_U32(data[0], 0x33333333u);
        for (i = 1u; i <= 3u; i++) {
            CHECK_EQ_U32(data[i], GPU_HFI_PAD_WORD);
        }
        CHECK_EQ_U32(ring.write_index, 4u);
        CHECK_EQ_U32(ring.read_index, 8u);
    }

    /* Read across the ring tail: build a real lockstep stream of 3-dword
     * packets until the last packet straddles the tail: it lands on
     * 12,13,14 with a pad at 15, wrapping the write index to 0. */
    memset(data, 0, sizeof(data));
    CHECK_EQ_U32((uint32_t)gpu_hfi_ring_init(&ring, data, 16u, 1),
                 (uint32_t)GPU_HFI_OK);
    {
        uint32_t pktD[3] = { header_word(7u, 0u, 3u, 5u), 0x44444444u,
                             0x55555555u };
        uint32_t k;

        for (k = 0u; k < 3u; k++) {
            rc = gpu_hfi_ring_write(&ring, pktD, 3u);
            CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
            CHECK_EQ_U32(ring.write_index, (k + 1u) * 4u);
            rc = gpu_hfi_ring_read(&ring, out, DIM(out), &n);
            CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
            CHECK_EQ_U32(n, 3u);
            CHECK_EQ_U32(ring.read_index, (k + 1u) * 4u);
        }
        /* Fourth packet wraps: data on 12,13,14, pad on 15, w -> 0. */
        rc = gpu_hfi_ring_write(&ring, pktD, 3u);
        CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
        CHECK_EQ_U32(ring.write_index, 0u);
        CHECK_EQ_U32(data[12], pktD[0]);
        CHECK_EQ_U32(data[13], 0x44444444u);
        CHECK_EQ_U32(data[14], 0x55555555u);
        CHECK_EQ_U32(data[15], GPU_HFI_PAD_WORD);

        memset(out, 0, sizeof(out));
        rc = gpu_hfi_ring_read(&ring, out, DIM(out), &n);
        CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
        CHECK_EQ_U32(n, 3u);
        CHECK_EQ_U32(out[0], header_word(7u, 0u, 3u, 5u));
        CHECK_EQ_U32(out[1], 0x44444444u);
        CHECK_EQ_U32(out[2], 0x55555555u);
        /* 12 + 3 = 15 -> ALIGN(15, 4) = 16 -> wraps to 0. */
        CHECK_EQ_U32(ring.read_index, 0u);
    }

    /* Read alignment skips over trailing pad mid-ring: a 2-dword packet at
     * 4,5 with pads at 6,7; the read consumes it and lands on 8. */
    memset(data, 0, sizeof(data));
    CHECK_EQ_U32((uint32_t)gpu_hfi_ring_init(&ring, data, 16u, 1),
                 (uint32_t)GPU_HFI_OK);
    {
        uint32_t pkt[2] = { header_word(10u, 0u, 2u, 3u), 0x66666666u };

        rc = gpu_hfi_ring_write(&ring, pkt, 2u);
        CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
        CHECK_EQ_U32(ring.write_index, 4u);
        CHECK_EQ_U32(data[2], GPU_HFI_PAD_WORD);
        CHECK_EQ_U32(data[3], GPU_HFI_PAD_WORD);
        memset(out, 0, sizeof(out));
        rc = gpu_hfi_ring_read(&ring, out, DIM(out), &n);
        CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
        CHECK_EQ_U32(n, 2u);
        CHECK_EQ_U32(out[0], header_word(10u, 0u, 2u, 3u));
        CHECK_EQ_U32(out[1], 0x66666666u);
        CHECK_EQ_U32(ring.read_index, 4u);
        /* Second packet of header+payload at 4,5 with pads 6,7: the read
         * consumes it and ALIGN(6, 4) lands on 8. */
        {
            uint32_t pkt2[2] = { header_word(11u, 0u, 2u, 4u), 0x77777777u };

            rc = gpu_hfi_ring_write(&ring, pkt2, 2u);
            CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
            CHECK_EQ_U32(ring.write_index, 8u);
            CHECK_EQ_U32(data[6], GPU_HFI_PAD_WORD);
            CHECK_EQ_U32(data[7], GPU_HFI_PAD_WORD);
            memset(out, 0, sizeof(out));
            rc = gpu_hfi_ring_read(&ring, out, DIM(out), &n);
            CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
            CHECK_EQ_U32(n, 2u);
            CHECK_EQ_U32(out[0], header_word(11u, 0u, 2u, 4u));
            CHECK_EQ_U32(out[1], 0x77777777u);
            CHECK_EQ_U32(ring.read_index, 8u);
        }
    }
}

static void test_ring_legacy_comparison(void)
{
    static uint32_t data[16];
    static uint32_t out[16];
    struct gpu_hfi_ring ring;
    uint32_t n;
    int rc;

    /* legacy path (non_legacy = 0): no pad writes, no read alignment. */
    memset(data, 0xA5, sizeof(data));
    CHECK_EQ_U32((uint32_t)gpu_hfi_ring_init(&ring, data, 16u, 0),
                 (uint32_t)GPU_HFI_OK);
    {
        uint32_t pkt[2] = { header_word(5u, 0u, 2u, 9u), 0x12345678u };

        rc = gpu_hfi_ring_write(&ring, pkt, 2u);
        CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
        CHECK_EQ_U32(ring.write_index, 2u);
        CHECK_EQ_U32(data[0], pkt[0]);
        CHECK_EQ_U32(data[1], 0x12345678u);
        CHECK_EQ_U32(data[2], 0xA5A5A5A5u);
        CHECK_EQ_U32(data[3], 0xA5A5A5A5u);

        memset(out, 0, sizeof(out));
        rc = gpu_hfi_ring_read(&ring, out, DIM(out), &n);
        CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
        CHECK_EQ_U32(n, 2u);
        CHECK_EQ_U32(out[0], pkt[0]);
        CHECK_EQ_U32(out[1], 0x12345678u);
        CHECK_EQ_U32(ring.read_index, 2u);
    }
}

static void test_ring_fail_closed(void)
{
    static uint32_t data[16];
    static uint32_t out[16];
    struct gpu_hfi_ring ring;
    uint32_t n = 99u;
    uint32_t i;
    int rc;

    memset(data, 0, sizeof(data));
    memset(out, 0, sizeof(out));
    CHECK_EQ_U32((uint32_t)gpu_hfi_ring_init(&ring, data, 16u, 1),
                 (uint32_t)GPU_HFI_OK);
    ring.write_index = 8u;

    /* Forged header claiming 200 dwords (> out_cap 16): capacity error,
     * no advance, out untouched, no crash. */
    data[0] = header_word(4u, 0u, 200u, 1u);
    out[0] = 0xC0DEC0DEu;
    rc = gpu_hfi_ring_read(&ring, out, DIM(out), &n);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_ERR_CAPACITY);
    CHECK_EQ_U32(n, 0u);
    CHECK_EQ_U32(ring.read_index, 0u);
    CHECK_EQ_U32(out[0], 0xC0DEC0DEu);

    /* Header claiming one dword more than CIRC_CNT: torn packet guard. */
    data[0] = header_word(4u, 0u, 9u, 1u);
    rc = gpu_hfi_ring_read(&ring, out, DIM(out), &n);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_ERR_MALFORMED);
    CHECK_EQ_U32(ring.read_index, 0u);

    /* Zero-size header: malformed. */
    data[0] = header_word(4u, 0u, 0u, 1u);
    rc = gpu_hfi_ring_read(&ring, out, DIM(out), &n);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_ERR_MALFORMED);
    CHECK_EQ_U32(ring.read_index, 0u);

    /* n > out_cap: capacity error, no advance. */
    data[0] = header_word(4u, 0u, 8u, 1u);
    rc = gpu_hfi_ring_read(&ring, out, 4u, &n);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_ERR_CAPACITY);
    CHECK_EQ_U32(ring.read_index, 0u);

    /* Exactly n == CIRC_CNT passes and consumes the whole ring. */
    for (i = 0u; i < 8u; i++) {
        data[i] = header_word(4u, 0u, 8u, 1u) + i;
    }
    rc = gpu_hfi_ring_read(&ring, out, DIM(out), &n);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
    CHECK_EQ_U32(n, 8u);
    for (i = 0u; i < 8u; i++) {
        CHECK_EQ_U32(out[i], header_word(4u, 0u, 8u, 1u) + i);
    }
    CHECK_EQ_U32(ring.read_index, 8u);

    /* init validation: NULL data, non-power-of-two size, too small. */
    CHECK_EQ_U32((uint32_t)gpu_hfi_ring_init(&ring, NULL, 16u, 1),
                 (uint32_t)GPU_HFI_ERR_INVALID_ARG);
    CHECK_EQ_U32((uint32_t)gpu_hfi_ring_init(&ring, data, 100u, 1),
                 (uint32_t)GPU_HFI_ERR_INVALID_ARG);
    CHECK_EQ_U32((uint32_t)gpu_hfi_ring_init(&ring, data, 8u, 1),
                 (uint32_t)GPU_HFI_ERR_INVALID_ARG);
}

static void test_ring_standard_size(void)
{
    static uint32_t data[1024];
    static uint32_t out[1024];
    static uint32_t payload[159];
    static uint32_t pkt[160];
    struct gpu_hfi_ring ring;
    size_t pkt_dwords = 0u;
    uint32_t n = 0u;
    uint32_t i;
    int rc;

    memset(data, 0, sizeof(data));
    memset(out, 0, sizeof(out));
    for (i = 0u; i < DIM(payload); i++) {
        payload[i] = 0x3000u + i;
    }
    rc = gpu_hfi_build_h2f_cmd(GPU_HFI_H2F_MSG_BW_TABLE, 159u, payload, 7u,
                               pkt, DIM(pkt), &pkt_dwords);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
    CHECK_EQ_U32((uint32_t)pkt_dwords, 160u);

    CHECK_EQ_U32((uint32_t)gpu_hfi_ring_init(&ring, data, 1024u, 1),
                 (uint32_t)GPU_HFI_OK);
    rc = gpu_hfi_ring_write(&ring, pkt, 160u);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
    CHECK_EQ_U32(ring.write_index, 160u);
    rc = gpu_hfi_ring_read(&ring, out, DIM(out), &n);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
    CHECK_EQ_U32(n, 160u);
    for (i = 0u; i < 160u; i++) {
        CHECK_EQ_U32(out[i], pkt[i]);
    }
    CHECK_EQ_U32(ring.read_index, 160u);
    CHECK_EQ_U32(ring.dropped, 0u);
}

/* One response frame builder: header / ret_header / error / payload... */
static uint32_t resp_frame(uint32_t *pkt, uint32_t pkt_id, uint32_t pkt_dwords,
                           uint32_t ret_seqnum, uint32_t error,
                           const uint32_t *payload, uint32_t payload_dwords)
{
    uint32_t i;

    pkt[0] = header_word(pkt_id, GPU_HFI_MSG_ACK, pkt_dwords, ret_seqnum);
    pkt[1] = (ret_seqnum << 20) | (GPU_HFI_MSG_ACK << 16) | (pkt_dwords << 8) |
             pkt_id;
    pkt[2] = error;
    for (i = 0u; i < payload_dwords; i++) {
        pkt[3u + i] = payload[i];
    }
    return pkt_dwords;
}

static void test_ack_matching(void)
{
    static uint32_t pkt[32];
    static uint32_t payload_out[24];
    struct gpu_hfi_ack_wait w;
    uint32_t copied = 99u;
    uint32_t err = 0u;
    uint32_t i;
    int rc;
    uint32_t payload[6];

    for (i = 0u; i < DIM(payload); i++) {
        payload[i] = 0x700u + i;
    }

    /* Happy path: stale response, F2H error 100 with code 7, then the
     * matching OK frame carrying 5 payload dwords. */
    CHECK_EQ_U32((uint32_t)gpu_hfi_ack_init(&w, GPU_HFI_H2F_MSG_START, 7u, 4u),
                 (uint32_t)GPU_HFI_OK);
    CHECK_EQ_U32(w.state, (uint32_t)GPU_HFI_ACK_STATE_ACTIVE);
    CHECK_EQ_U32(w.poll_budget_remaining, 4u);

    (void)resp_frame(pkt, 126u, 4u, 6u, 0u, payload, 1u);
    rc = gpu_hfi_ack_feed(&w, pkt, 4u, payload_out, DIM(payload_out), &copied,
                          &err);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_ACK_NEED_MORE);
    CHECK_EQ_U32(w.state, (uint32_t)GPU_HFI_ACK_STATE_ACTIVE);
    CHECK_EQ_U32(w.poll_budget_remaining, 3u);
    CHECK_EQ_U32(copied, 0u);

    /* F2H error notification (4 dwords: header, code, payload[2]): the
     * code is recorded and the frame is skipped. */
    memset(pkt, 0, sizeof(pkt));
    pkt[0] = header_word(GPU_HFI_F2H_MSG_ERROR, GPU_HFI_MSG_ACK, 4u, 0u);
    pkt[1] = 7u; /* error code dword */
    rc = gpu_hfi_ack_feed(&w, pkt, 4u, payload_out, DIM(payload_out), &copied,
                          &err);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_ACK_NEED_MORE);
    CHECK_EQ_U32(w.last_gmu_error_code, 7u);
    CHECK_EQ_U32(w.poll_budget_remaining, 2u);

    (void)resp_frame(pkt, 126u, 8u, 7u, 0u, payload, 5u);
    memset(payload_out, 0, sizeof(payload_out));
    rc = gpu_hfi_ack_feed(&w, pkt, 8u, payload_out, DIM(payload_out), &copied,
                          &err);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_ACK_OK);
    CHECK_EQ_U32(w.state, (uint32_t)GPU_HFI_ACK_STATE_DONE_OK);
    CHECK_EQ_U32(w.matched_count, 1u);
    CHECK_EQ_U32(w.poll_budget_remaining, 1u);
    CHECK_EQ_U32(copied, 5u);
    for (i = 0u; i < 5u; i++) {
        CHECK_EQ_U32(payload_out[i], 0x700u + i);
    }
    for (i = 5u; i < DIM(payload_out); i++) {
        CHECK_EQ_U32(payload_out[i], 0u);
    }

    /* Terminal idempotence: DONE_OK replays OK without re-writing out. */
    copied = 0u;
    payload_out[0] = 0xBEEFBEEDu;
    rc = gpu_hfi_ack_feed(&w, pkt, 8u, payload_out, DIM(payload_out), &copied,
                          &err);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_ACK_OK);
    CHECK_EQ_U32(copied, 0u);
    CHECK_EQ_U32(payload_out[0], 0xBEEFBEEDu);
    CHECK_EQ_U32((uint32_t)gpu_hfi_ack_tick_empty(&w), (uint32_t)GPU_HFI_ACK_OK);
    CHECK_EQ_U32(w.matched_count, 1u);

    /* Command error: matched seqnum with error 0xDEAD -> terminal error. */
    CHECK_EQ_U32((uint32_t)gpu_hfi_ack_init(&w, 4u, 9u, 3u),
                 (uint32_t)GPU_HFI_OK);
    (void)resp_frame(pkt, 126u, 3u, 9u, 0xDEADu, payload, 0u);
    copied = 5u;
    rc = gpu_hfi_ack_feed(&w, pkt, 3u, payload_out, DIM(payload_out), &copied,
                          &err);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_ERR_COMMAND_ERROR);
    CHECK_EQ_U32(err, 0xDEADu);
    CHECK_EQ_U32(w.state, (uint32_t)GPU_HFI_ACK_STATE_DONE_ERROR);
    CHECK_EQ_U32(w.last_command_error, 0xDEADu);
    CHECK_EQ_U32(copied, 0u);
    err = 0u;
    rc = gpu_hfi_ack_feed(&w, pkt, 3u, payload_out, DIM(payload_out), &copied,
                          &err);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_ERR_COMMAND_ERROR);
    CHECK_EQ_U32(err, 0xDEADu);
    CHECK_EQ_U32(copied, 0u);

    /* Payload clamp: out_cap below avail copies only out_cap. */
    CHECK_EQ_U32((uint32_t)gpu_hfi_ack_init(&w, 4u, 2u, 3u),
                 (uint32_t)GPU_HFI_OK);
    (void)resp_frame(pkt, 126u, 8u, 2u, 0u, payload, 5u);
    memset(payload_out, 0, sizeof(payload_out));
    rc = gpu_hfi_ack_feed(&w, pkt, 8u, payload_out, 3u, &copied, &err);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_ACK_OK);
    CHECK_EQ_U32(copied, 3u);
    CHECK_EQ_U32(payload_out[3], 0u);

    /* Payload clamp: packet claims more payload than 16 -> clamp to 16. */
    CHECK_EQ_U32((uint32_t)gpu_hfi_ack_init(&w, 4u, 3u, 3u),
                 (uint32_t)GPU_HFI_OK);
    for (i = 0u; i < 18u; i++) {
        pkt[3u + i] = 0x900u + i;
    }
    pkt[0] = header_word(126u, 1u, 21u, 3u);
    pkt[1] = (3u << 20) | (1u << 16) | (21u << 8) | 126u;
    pkt[2] = 0u;
    rc = gpu_hfi_ack_feed(&w, pkt, 21u, payload_out, DIM(payload_out), &copied,
                          &err);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_ACK_OK);
    CHECK_EQ_U32(copied, 16u);

    /* Malformed short frame (dwords < 3): MALFORMED, stays ACTIVE. */
    CHECK_EQ_U32((uint32_t)gpu_hfi_ack_init(&w, 4u, 4u, 4u),
                 (uint32_t)GPU_HFI_OK);
    pkt[0] = header_word(126u, 1u, 2u, 4u);
    pkt[1] = (4u << 20);
    rc = gpu_hfi_ack_feed(&w, pkt, 2u, payload_out, DIM(payload_out), &copied,
                          &err);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_ERR_MALFORMED);
    CHECK_EQ_U32(w.state, (uint32_t)GPU_HFI_ACK_STATE_ACTIVE);
    CHECK_EQ_U32(w.poll_budget_remaining, 3u);
    /* A good frame afterwards still completes the match. */
    (void)resp_frame(pkt, 126u, 3u, 4u, 0u, payload, 0u);
    rc = gpu_hfi_ack_feed(&w, pkt, 3u, payload_out, DIM(payload_out), &copied,
                          &err);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_ACK_OK);

    /* Budget exhaustion: budget=1 with a stale frame times out. */
    CHECK_EQ_U32((uint32_t)gpu_hfi_ack_init(&w, 4u, 5u, 1u),
                 (uint32_t)GPU_HFI_OK);
    (void)resp_frame(pkt, 126u, 3u, 4u, 0u, payload, 0u);
    rc = gpu_hfi_ack_feed(&w, pkt, 3u, payload_out, DIM(payload_out), &copied,
                          &err);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_ERR_TIMEOUT);
    CHECK_EQ_U32(w.state, (uint32_t)GPU_HFI_ACK_STATE_DONE_TIMEOUT);
    rc = gpu_hfi_ack_feed(&w, pkt, 3u, payload_out, DIM(payload_out), &copied,
                          &err);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_ERR_TIMEOUT);

    /* Empty-poll budget: budget=3 -> two NEED_MORE ticks then TIMEOUT. */
    CHECK_EQ_U32((uint32_t)gpu_hfi_ack_init(&w, 4u, 6u, 3u),
                 (uint32_t)GPU_HFI_OK);
    CHECK_EQ_U32((uint32_t)gpu_hfi_ack_tick_empty(&w),
                 (uint32_t)GPU_HFI_ACK_NEED_MORE);
    CHECK_EQ_U32(w.poll_budget_remaining, 2u);
    CHECK_EQ_U32((uint32_t)gpu_hfi_ack_tick_empty(&w),
                 (uint32_t)GPU_HFI_ACK_NEED_MORE);
    CHECK_EQ_U32(w.poll_budget_remaining, 1u);
    CHECK_EQ_U32((uint32_t)gpu_hfi_ack_tick_empty(&w),
                 (uint32_t)GPU_HFI_ERR_TIMEOUT);
    CHECK_EQ_U32(w.state, (uint32_t)GPU_HFI_ACK_STATE_DONE_TIMEOUT);
    CHECK_EQ_U32((uint32_t)gpu_hfi_ack_tick_empty(&w),
                 (uint32_t)GPU_HFI_ERR_TIMEOUT);

    /* budget=1: the match-completing frame wins over the exhausted budget. */
    CHECK_EQ_U32((uint32_t)gpu_hfi_ack_init(&w, 4u, 8u, 1u),
                 (uint32_t)GPU_HFI_OK);
    (void)resp_frame(pkt, 126u, 3u, 8u, 0u, payload, 0u);
    rc = gpu_hfi_ack_feed(&w, pkt, 3u, payload_out, DIM(payload_out), &copied,
                          &err);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_ACK_OK);
    CHECK_EQ_U32(w.poll_budget_remaining, 0u);

    /* Budget 0 at init: immediate timeout semantics. */
    CHECK_EQ_U32((uint32_t)gpu_hfi_ack_init(&w, 4u, 9u, 0u),
                 (uint32_t)GPU_HFI_OK);
    CHECK_EQ_U32(w.state, (uint32_t)GPU_HFI_ACK_STATE_DONE_TIMEOUT);
    (void)resp_frame(pkt, 126u, 3u, 9u, 0u, payload, 0u);
    rc = gpu_hfi_ack_feed(&w, pkt, 3u, payload_out, DIM(payload_out), &copied,
                          &err);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_ERR_TIMEOUT);

    CHECK_EQ_U32((uint32_t)gpu_hfi_ack_init(&w, 4u, 1u, 4u),
                 (uint32_t)GPU_HFI_OK);
    CHECK_EQ_U32((uint32_t)gpu_hfi_ack_feed(&w, NULL, 3u, payload_out,
                                            DIM(payload_out), &copied, &err),
                 (uint32_t)GPU_HFI_ERR_INVALID_ARG);
    CHECK_EQ_U32((uint32_t)gpu_hfi_ack_feed(&w, pkt, 0u, payload_out,
                                            DIM(payload_out), &copied, &err),
                 (uint32_t)GPU_HFI_ERR_INVALID_ARG);
}

static void test_mutant_visible_gaps(void)
{
    /* Extra guards that make each seeded mutation observable even in
     * isolation: sequence-wrap uniqueness is asserted in the seqnum test;
     * here we assert the CIRC_SPACE free-space invariant directly through
     * behaviour (write until one slot short is accepted, one more drops). */
    static uint32_t data[16];
    static uint32_t out[16];
    struct gpu_hfi_ring ring;
    uint32_t pkt[15];
    uint32_t n;
    uint32_t i;
    int rc;

    memset(data, 0, sizeof(data));
    CHECK_EQ_U32((uint32_t)gpu_hfi_ring_init(&ring, data, 16u, 0),
                 (uint32_t)GPU_HFI_OK);
    for (i = 0u; i < DIM(pkt); i++) {
        pkt[i] = 0x1000u + i;
    }
    pkt[0] = header_word(4u, 0u, 15u, 1u);
    /* Legacy path: exactly size-1 dwords fit; the next single dword drops. */
    rc = gpu_hfi_ring_write(&ring, pkt, 15u);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
    CHECK_EQ_U32(ring.write_index, 15u);
    rc = gpu_hfi_ring_write(&ring, pkt, 1u);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_ERR_NOSPC);
    CHECK_EQ_U32(ring.dropped, 1u);
    CHECK_EQ_U32(ring.write_index, 15u);
    rc = gpu_hfi_ring_read(&ring, out, DIM(out), &n);
    CHECK_EQ_U32((uint32_t)rc, (uint32_t)GPU_HFI_OK);
    CHECK_EQ_U32(n, 15u);
    for (i = 0u; i < 15u; i++) {
        CHECK_EQ_U32(out[i], pkt[i]);
    }
    CHECK_EQ_U32(ring.read_index, 15u);
}

/* ---- fuzz mode: random ring sequences mirrored by tests/test_gpu_hfi.py ---- */

static uint32_t fuzz_next(uint32_t *state)
{
    uint32_t s = *state;

    s ^= s << 13;
    s ^= s >> 17;
    s ^= s << 5;
    *state = s;
    return s;
}

static int fuzz_read_word(uint32_t *out)
{
    unsigned char buf[4];
    size_t got = fread(buf, 1, 4, stdin);

    if (got != 4u) {
        return 0;
    }
    *out = (uint32_t)buf[0] | ((uint32_t)buf[1] << 8) |
           ((uint32_t)buf[2] << 16) | ((uint32_t)buf[3] << 24);
    return 1;
}

static void run_fuzz(void)
{
    static uint32_t ring_data[1024];
    static uint32_t out[256];
    static uint32_t words[64];
    struct gpu_hfi_ring ring;
    uint32_t write_ok = 0u;
    uint32_t write_fail = 0u;
    uint32_t read_ok = 0u;
    uint32_t read_fail = 0u;
    uint32_t read_total = 0u;
    uint32_t checksum = 0u;
    uint32_t state = 0u;
    uint32_t seed = 0u;
    int have_ring = 0;

    if (!fuzz_read_word(&seed)) {
        printf("FAIL: fuzz input missing seed\n");
        failures++;
        return;
    }
    state = (seed != 0u) ? seed : 0x9E3779B9u;
    memset(&ring, 0, sizeof(ring));

    for (;;) {
        uint32_t op = 0u;
        uint32_t arg = 0u;

        if (!fuzz_read_word(&op) || !fuzz_read_word(&arg)) {
            break;
        }
        if (op == 0u || op == 1u) {
            uint32_t size = 16u << (arg % 7u);

            gpu_hfi_ring_init(&ring, ring_data, size, op == 0u ? 1 : 0);
            have_ring = 1;
        } else if (op == 2u) {
            uint32_t dwords = (arg % 63u) + 1u;
            uint32_t i;
            int rc;

            for (i = 0u; i < dwords; i++) {
                words[i] = fuzz_next(&state);
            }
            if (have_ring) {
                rc = gpu_hfi_ring_write(&ring, words, dwords);
            } else {
                rc = GPU_HFI_ERR_INVALID_ARG;
            }
            if (rc == GPU_HFI_OK) {
                write_ok++;
            } else {
                write_fail++;
            }
        } else if (op == 3u) {
            uint32_t out_cap = (arg % 200u) + 1u;
            uint32_t n = 0u;
            uint32_t i;
            int rc;

            if (have_ring) {
                rc = gpu_hfi_ring_read(&ring, out, out_cap, &n);
            } else {
                rc = GPU_HFI_ERR_INVALID_ARG;
            }
            if (rc == GPU_HFI_OK) {
                read_ok++;
                read_total += n;
                for (i = 0u; i < n; i++) {
                    checksum += out[i];
                }
            } else {
                read_fail++;
            }
        }
    }
    printf("%" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu32
           " %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu32 " %" PRIu32 "\n",
           write_ok, write_fail, read_ok, read_fail, read_total, checksum,
           have_ring ? ring.dropped : 0u,
           have_ring ? ring.rx_request : 0u,
           have_ring ? ring.write_index : 0u,
           have_ring ? ring.read_index : 0u);
}

int main(int argc, char **argv)
{
    if (argc > 1 && strcmp(argv[1], "fuzz") == 0) {
        run_fuzz();
        return failures == 0 ? 0 : 1;
    }

    test_header_codec();
    test_h2f_builds();
    test_seqnum_generator();
    test_ring_basic_non_legacy();
    test_ring_wrap_and_align();
    test_ring_legacy_comparison();
    test_ring_fail_closed();
    test_ring_standard_size();
    test_ack_matching();
    test_mutant_visible_gaps();

    if (failures == 0) {
        printf("PASS: gpu_hfi host tests\n");
        return 0;
    }
    printf("FAIL: %d gpu_hfi host test failure(s)\n", failures);
    return 1;
}
