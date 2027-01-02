/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for drivers/protocol/wifi-ccmp.
 *
 * Two modes:
 *   1. no argument: self-test. FIPS-197 AES-128 vector, the dual-library
 *      verified CCMP KAT (AES-128 key schedule + CCM M=8/L=2 checked
 *      against an independent pure-Python GF(2^8) oracle AND mbedTLS, 100
 *      random vectors byte-identical), CCMP header/PN codec round trips,
 *      hand-computed AAD mask vectors for the four 802.11 header shapes,
 *      and the receive-side safety invariants (replay ordering, MIC
 *      failure scrubbing, capacity-before-side-effect ordering, tampered
 *      AAD/PN rejection, 4096/4097 payload boundary). The defect each
 *      check catches is printed on failure.
 *   2. --harness: line protocol on stdin (hex fields, "-" = empty), one
 *      result line per command, driven by tests/test_wifi_ccmp.py which
 *      recomputes every expectation with an embedded pure-Python
 *      AES/CCM oracle.
 *
 * The Python driver additionally proves freestanding cleanliness (nm -u
 * empty), UBSan/ASan runs, and >= 6 real source mutants that must compile
 * and must fail these tests.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "wifi_ccmp.h"

/* ------------------------------------------------------------------ */
/* Test scaffolding                                                    */
/* ------------------------------------------------------------------ */

static int checks_run;
static int checks_failed;

#define CHECK(cond, what)                                                  \
    do {                                                                   \
        checks_run++;                                                      \
        if (!(cond)) {                                                     \
            checks_failed++;                                               \
            printf("FAIL: %s\n", (what));                                  \
        }                                                                  \
    } while (0)

#define CHECK_BYTES(got, want, n, what)                                    \
    do {                                                                   \
        const uint8_t *g_ = (const uint8_t *)(got);                        \
        const uint8_t *w_ = (const uint8_t *)(want);                       \
        size_t n_ = (n);                                                   \
        checks_run++;                                                      \
        if (memcmp(g_, w_, n_) != 0) {                                     \
            size_t i_;                                                     \
            checks_failed++;                                               \
            printf("FAIL: %s (got ", (what));                              \
            for (i_ = 0; i_ < n_; i_++) printf("%02x", g_[i_]);            \
            printf(" want ");                                              \
            for (i_ = 0; i_ < n_; i_++) printf("%02x", w_[i_]);            \
            printf(")\n");                                                 \
        }                                                                  \
    } while (0)

/* Parse a hex string into out (max bytes); returns length or -1. */
static int parse_hex(const char *s, uint8_t *out, size_t max)
{
    size_t n = strlen(s);
    size_t i;
    if (n % 2u != 0u || n / 2u > max) {
        return -1;
    }
    for (i = 0; i < n / 2u; i++) {
        unsigned hi = (unsigned)s[2u * i];
        unsigned lo = (unsigned)s[2u * i + 1u];
        if (hi >= '0' && hi <= '9') hi -= '0';
        else if (hi >= 'a' && hi <= 'f') hi = hi - 'a' + 10u;
        else if (hi >= 'A' && hi <= 'F') hi = hi - 'A' + 10u;
        else return -1;
        if (lo >= '0' && lo <= '9') lo -= '0';
        else if (lo >= 'a' && lo <= 'f') lo = lo - 'a' + 10u;
        else if (lo >= 'A' && lo <= 'F') lo = lo - 'A' + 10u;
        else return -1;
        out[i] = (uint8_t)((hi << 4) | lo);
    }
    return (int)(n / 2u);
}

/* Empty-field marker: "-" means empty. */
static int parse_hex_opt(const char *s, uint8_t *out, size_t max)
{
    if (strcmp(s, "-") == 0) {
        return 0;
    }
    return parse_hex(s, out, max);
}

/* ------------------------------------------------------------------ */
/* Fixed KAT constants (dual-library verified)                         */
/* ------------------------------------------------------------------ */

static const uint8_t KAT_KEY[16] = {
    0x10, 0x11, 0x12, 0x13, 0x14, 0x15, 0x16, 0x17,
    0x18, 0x19, 0x1a, 0x1b, 0x1c, 0x1d, 0x1e, 0x1f
};
static const uint8_t KAT_NONCE[13] = {
    0x03, 0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x01
};
static const uint8_t KAT_AAD[22] = {
    0x08, 0x41, 0xa0, 0xa1, 0xa2, 0xa3, 0xa4, 0xa5, 0xa0, 0xa1, 0xa2, 0xa3,
    0xa4, 0xa5, 0xa0, 0xa1, 0xa2, 0xa3, 0xa4, 0xa5, 0x12, 0x00
};
static const uint8_t KAT_PT[32] = {
    0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08, 0x09, 0x0a, 0x0b, 0x0c,
    0x0d, 0x0e, 0x0f, 0x10, 0x11, 0x12, 0x13, 0x14, 0x15, 0x16, 0x17, 0x18,
    0x19, 0x1a, 0x1b, 0x1c, 0x1d, 0x1e, 0x1f, 0x20
};
static const uint8_t KAT_CT[32] = {
    0xc2, 0x7a, 0xb8, 0x16, 0x76, 0x0a, 0x71, 0x2d, 0x63, 0x0d, 0xb0, 0xdb,
    0xae, 0xbd, 0x36, 0x0d, 0xa3, 0x68, 0xc4, 0xfe, 0xf5, 0xdc, 0x4e, 0x94,
    0x6f, 0xb5, 0x11, 0x31, 0xe8, 0xde, 0xdf, 0xa3
};
static const uint8_t KAT_MIC[8] = {
    0x9d, 0x34, 0x1b, 0x38, 0x6a, 0x46, 0x67, 0xf7
};

/* ------------------------------------------------------------------ */
/* Frame builders for the RX safety tests                              */
/* ------------------------------------------------------------------ */

/* Build a plain 802.11 data frame (TODS|data): 24-byte header + payload.
 * A1 = STA, A2 = AP, A3 = broadcast; payload bytes = i mod 251 + 1. */
static size_t build_plain_frame(uint8_t *f, size_t payload_len)
{
    size_t i;
    memset(f, 0, 24u);
    f[0] = 0x08;
    f[1] = 0x01; /* ToDS, data */
    f[2] = 0x34;
    f[3] = 0x12; /* duration */
    for (i = 0; i < 6u; i++) f[4 + i] = (uint8_t)(0x02);        /* A1 */
    for (i = 0; i < 6u; i++) f[10 + i] = (uint8_t)(0x10 + i);   /* A2 */
    for (i = 0; i < 6u; i++) f[16 + i] = (uint8_t)(0x20 + i);   /* A3 */
    f[22] = 0x00;
    f[23] = 0x00; /* seq ctrl */
    for (i = 0; i < payload_len; i++) {
        f[24u + i] = (uint8_t)((i % 251u) + 1u);
    }
    return 24u + payload_len;
}

/* ------------------------------------------------------------------ */
/* Self-tests                                                          */
/* ------------------------------------------------------------------ */

static void test_aes128_fips(void)
{
    static const uint8_t key[16] = {
        0x00, 0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07,
        0x08, 0x09, 0x0a, 0x0b, 0x0c, 0x0d, 0x0e, 0x0f
    };
    static const uint8_t in[16] = {
        0x00, 0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x77,
        0x88, 0x99, 0xaa, 0xbb, 0xcc, 0xdd, 0xee, 0xff
    };
    static const uint8_t want[16] = {
        0x69, 0xc4, 0xe0, 0xd8, 0x6a, 0x7b, 0x04, 0x30,
        0xd8, 0xcd, 0xb7, 0x80, 0x70, 0xb4, 0xc5, 0x5a
    };
    uint8_t out[16];
    wifi_ccmp_aes128_encrypt_block(key, in, out);
    CHECK_BYTES(out, want, 16u, "FIPS-197 AES-128 known answer");
}

static void test_ccm_kat(void)
{
    uint8_t ct[32];
    uint8_t mic[8];
    uint8_t pt[32];
    int rc;

    rc = wifi_ccmp_ccm_encrypt(KAT_KEY, KAT_NONCE, KAT_AAD, sizeof(KAT_AAD),
                               KAT_PT, sizeof(KAT_PT), ct, sizeof(ct), mic);
    CHECK(rc == WIFI_CCMP_OK, "CCM KAT encrypt rc");
    CHECK_BYTES(ct, KAT_CT, 32u, "CCM KAT ciphertext");
    CHECK_BYTES(mic, KAT_MIC, 8u, "CCM KAT MIC");

    rc = wifi_ccmp_ccm_decrypt_verify(KAT_KEY, KAT_NONCE, KAT_AAD,
                                      sizeof(KAT_AAD), KAT_CT, sizeof(KAT_CT),
                                      KAT_MIC, pt, sizeof(pt));
    CHECK(rc == WIFI_CCMP_OK, "CCM KAT decrypt rc");
    CHECK_BYTES(pt, KAT_PT, 32u, "CCM KAT roundtrip plaintext");

    /* MIC mismatch: ERR_MIC, output scrubbed to zero, canary untouched. */
    {
        uint8_t bad_mic[8];
        uint8_t big[48];
        int i;
        memcpy(bad_mic, KAT_MIC, 8u);
        bad_mic[3] ^= 0x01u;
        memset(big, 0xAA, sizeof(big));
        rc = wifi_ccmp_ccm_decrypt_verify(KAT_KEY, KAT_NONCE, KAT_AAD,
                                          sizeof(KAT_AAD), KAT_CT,
                                          sizeof(KAT_CT), bad_mic, big, 32u);
        CHECK(rc == WIFI_CCMP_ERR_MIC, "CCM bad MIC returns ERR_MIC");
        for (i = 0; i < 32; i++) {
            if (big[i] != 0x00u) {
                break;
            }
        }
        CHECK(i == 32, "CCM bad MIC scrubs pt_out[0..ct_len) to zero");
        CHECK(big[32] == 0xAAu && big[47] == 0xAAu,
              "CCM bad MIC leaves canary after ct_len untouched");
    }

    /* Argument/length bounds. */
    CHECK(wifi_ccmp_ccm_encrypt(KAT_KEY, KAT_NONCE, NULL, 0, KAT_PT, 32, ct,
                                0, mic) == WIFI_CCMP_ERR_CAP,
          "CCM encrypt ct_cap too small");
    CHECK(wifi_ccmp_ccm_encrypt(KAT_KEY, KAT_NONCE, KAT_AAD, 33, KAT_PT, 32,
                                ct, 32, mic) == WIFI_CCMP_ERR_ARG,
          "CCM encrypt rejects aad_len > 32");
    CHECK(wifi_ccmp_ccm_encrypt(KAT_KEY, KAT_NONCE, KAT_AAD, 22, KAT_PT,
                                65536, ct, 65536, mic) == WIFI_CCMP_ERR_LEN,
          "CCM encrypt rejects pt_len > 65535");
    CHECK(wifi_ccmp_ccm_encrypt(KAT_KEY, KAT_NONCE, KAT_AAD, 22, NULL, 32,
                                ct, 32, mic) == WIFI_CCMP_ERR_ARG,
          "CCM encrypt rejects NULL pt with nonzero len");
    CHECK(wifi_ccmp_ccm_decrypt_verify(KAT_KEY, KAT_NONCE, KAT_AAD, 22,
                                       KAT_CT, 32, KAT_MIC, pt, 31) ==
              WIFI_CCMP_ERR_CAP,
          "CCM decrypt pt_cap too small");
}

static void test_pn_and_hdr(void)
{
    uint8_t pn[6];
    uint8_t hdr[8];
    uint64_t v;

    /* 48-bit boundary. */
    CHECK(wifi_ccmp_pn64_to_bytes(0ULL, pn) == WIFI_CCMP_OK, "pn64 0 ok");
    CHECK(pn[0] == 0 && pn[1] == 0 && pn[2] == 0 && pn[3] == 0 && pn[4] == 0 &&
              pn[5] == 0,
          "pn64 0 bytes");
    CHECK(wifi_ccmp_pn64_to_bytes((1ULL << 48) - 1ULL, pn) == WIFI_CCMP_OK,
          "pn64 2^48-1 accepted");
    CHECK(pn[0] == 0xff && pn[1] == 0xff && pn[2] == 0xff && pn[3] == 0xff &&
              pn[4] == 0xff && pn[5] == 0xff,
          "pn64 2^48-1 all-FF bytes");
    CHECK(wifi_ccmp_pn64_to_bytes(1ULL << 48, pn) == WIFI_CCMP_ERR_ARG,
          "pn64 2^48 rejected");
    CHECK(wifi_ccmp_pn64_to_bytes(0xFFFFFFFFFFFFFFFFULL, pn) ==
              WIFI_CCMP_ERR_ARG,
          "pn64 all-ones rejected");
    CHECK(wifi_ccmp_pn64_to_bytes(0, NULL) == WIFI_CCMP_ERR_ARG,
          "pn64_to_bytes NULL out");
    CHECK(wifi_ccmp_pn_bytes_to_u64(NULL, &v) == WIFI_CCMP_ERR_ARG,
          "pn_bytes_to_u64 NULL pn");

    /* 0x010203040506 round trip. */
    CHECK(wifi_ccmp_pn64_to_bytes(0x010203040506ULL, pn) == WIFI_CCMP_OK,
          "pn64 conversion ok");
    CHECK(pn[0] == 0x01 && pn[1] == 0x02 && pn[2] == 0x03 && pn[3] == 0x04 &&
              pn[4] == 0x05 && pn[5] == 0x06,
          "pn byte layout (big-endian array)");
    CHECK(wifi_ccmp_pn_bytes_to_u64(pn, &v) == WIFI_CCMP_OK, "pn bytes->u64");
    CHECK(v == 0x010203040506ULL, "pn roundtrip value");

    /* Header pack: hdr[3] = 0x20 | key_id<<6; key_id=2 -> 0xA0. */
    CHECK(wifi_ccmp_pack_ccmp_hdr(pn, 2u, hdr) == WIFI_CCMP_OK, "pack hdr");
    CHECK(hdr[0] == 0x06 && hdr[1] == 0x05, "hdr[0..1] = pn LSBs");
    CHECK(hdr[2] == 0x00, "hdr[2] reserved zero");
    CHECK(hdr[3] == 0xA0, "hdr[3] = 0x20 | (2<<6) = 0xA0");
    CHECK(hdr[4] == 0x04 && hdr[5] == 0x03 && hdr[6] == 0x02 &&
              hdr[7] == 0x01,
          "hdr[4..7] = pn[3..0]");
    {
        uint8_t pn2[6];
        wifi_ccmp_unpack_ccmp_hdr(hdr, pn2);
        CHECK_BYTES(pn2, pn, 6u, "pack/unpack roundtrip");
    }
    CHECK(wifi_ccmp_pack_ccmp_hdr(pn, 4u, hdr) == WIFI_CCMP_ERR_ARG,
          "key_id 4 rejected");
    CHECK(wifi_ccmp_pack_ccmp_hdr(NULL, 0u, hdr) == WIFI_CCMP_ERR_ARG,
          "pack NULL pn rejected");
    CHECK(wifi_ccmp_pn_bytes_to_u64(pn, NULL) == WIFI_CCMP_ERR_ARG,
          "unpack NULL out rejected");
}

/* Hand-computed AAD mask vectors for all four 802.11 header shapes. */
static void test_aad_masks(void)
{
    uint8_t f[64];
    uint8_t aad[32];
    uint8_t nonce[13];
    uint32_t aad_len;
    size_t hdrlen;
    bool mgmt;
    uint8_t tid;
    uint8_t pn[6] = { 0xAB, 0xCD, 0xEF, 0x12, 0x34, 0x56 };
    size_t i;
    int rc;

    /* --- V1: QoS data (no A4) with Retry|PM|MoreData|Order|Protected set.
     * fc = 0xF888. mask: clear 0x3800 -> 0xC088; non-mgmt clear 0x0070
     * (no-op on 0x88); |0x4000 (already set); QoS clear 0x8000 -> 0x4088. */
    memset(f, 0x11, sizeof(f));
    f[0] = 0x88;
    f[1] = 0xF8;
    f[24] = 0x05; /* QC: tid 5 */
    rc = wifi_ccmp_build_aad_nonce(f, 26u, pn, false, aad, &aad_len, nonce,
                                   &hdrlen, &mgmt, &tid);
    CHECK(rc == WIFI_CCMP_OK, "V1 build rc");
    CHECK(aad_len == 24u, "V1 aad_len 24");
    CHECK(hdrlen == 26u, "V1 hdrlen 26");
    CHECK(mgmt == false, "V1 not mgmt");
    CHECK(tid == 0x05, "V1 qos_tid 5");
    CHECK(aad[0] == 0x88 && aad[1] == 0x40, "V1 mask_fc LE = 0x4088");
    for (i = 0; i < 18u; i++) {
        if (aad[2u + i] != f[4u + i]) break;
    }
    CHECK(i == 18u, "V1 A1A2A3 = frame[4..21]");
    CHECK(aad[20] == (f[22] & 0x0fu) && aad[21] == 0x00,
          "V1 SC frag-only mask");
    CHECK(aad[22] == 0x05 && aad[23] == 0x00, "V1 QC bytes = tid,0");
    CHECK(aad[24] == 0x00 && aad[31] == 0x00, "V1 AAD tail zeroed");
    CHECK(nonce[0] == 0x05, "V1 nonce flags = tid only");
    CHECK(nonce[1] == f[10] && nonce[6] == f[15], "V1 nonce A2");
    CHECK(nonce[7] == 0xAB && nonce[12] == 0x56, "V1 nonce big-endian PN");

    /* --- V2: same frame, A-MSDU-present QC bit kept only with spp_amsdu. */
    f[24] = 0x85;
    rc = wifi_ccmp_build_aad_nonce(f, 26u, pn, false, aad, &aad_len, nonce,
                                   &hdrlen, &mgmt, &tid);
    CHECK(rc == WIFI_CCMP_OK && tid == 0x05, "V2 spp=off drops 0x80 bit");
    rc = wifi_ccmp_build_aad_nonce(f, 26u, pn, true, aad, &aad_len, nonce,
                                   &hdrlen, &mgmt, &tid);
    CHECK(rc == WIFI_CCMP_OK && tid == 0x85, "V2 spp=on keeps 0x80 bit");
    CHECK(nonce[0] == 0x85, "V2 nonce flags include A-MSDU bit");

    /* --- V3: management frame (beacon subtype 0xB0) with retry/protected/
     * order bits. fc = 0xC8B0. mgmt: keep subtype, no 0x0070 clear, no
     * ORDER clear (non-QoS). mask = 0xC0B0. */
    memset(f, 0x22, sizeof(f));
    f[0] = 0xB0;
    f[1] = 0xC8;
    rc = wifi_ccmp_build_aad_nonce(f, 24u, pn, false, aad, &aad_len, nonce,
                                   &hdrlen, &mgmt, &tid);
    CHECK(rc == WIFI_CCMP_OK, "V3 build rc");
    CHECK(mgmt == true, "V3 is mgmt");
    CHECK(hdrlen == 24u && aad_len == 22u, "V3 hdrlen 24 / aad_len 22");
    CHECK(tid == 0x00, "V3 qos_tid 0");
    CHECK(aad[0] == 0xB0 && aad[1] == 0xC0, "V3 mask_fc LE = 0xC0B0");
    CHECK(aad[20] == (f[22] & 0x0fu) && aad[21] == 0x00, "V3 SC mask");
    CHECK(aad[22] == 0x00 && aad[23] == 0x00 && aad[24] == 0x00 &&
              aad[31] == 0x00,
          "V3 AAD tail beyond aad_len is ZEROED to 32 bytes");
    CHECK(nonce[0] == 0x10, "V3 nonce flags = mgmt bit 0x10");

    /* --- V4: 4-address QoS data. fc = 0x0388. mask = 0x4388 (PROTECTED
     * set, ORDER cleared, no variable bits present). hdrlen 32, QC@30. */
    memset(f, 0x33, sizeof(f));
    f[0] = 0x88;
    f[1] = 0x03;
    f[30] = 0x03; /* QC at offset 30 */
    rc = wifi_ccmp_build_aad_nonce(f, 32u, pn, false, aad, &aad_len, nonce,
                                   &hdrlen, &mgmt, &tid);
    CHECK(rc == WIFI_CCMP_OK, "V4 build rc");
    CHECK(hdrlen == 32u, "V4 hdrlen 32");
    CHECK(aad_len == 30u, "V4 aad_len 30");
    CHECK(tid == 0x03, "V4 qos_tid 3");
    CHECK(aad[0] == 0x88 && aad[1] == 0x43, "V4 mask_fc LE = 0x4388");
    for (i = 0; i < 6u; i++) {
        if (aad[22u + i] != f[24u + i]) break;
    }
    CHECK(i == 6u, "V4 A4 = frame[24..29]");
    CHECK(aad[28] == 0x03 && aad[29] == 0x00, "V4 QC bytes");
    CHECK(aad[30] == 0x00 && aad[31] == 0x00, "V4 AAD tail zeroed");

    /* --- V5: plain data (no QoS, no A4) with subtype garbage bits.
     * fc = 0x0018 -> non-mgmt clears 0x0070 -> mask 0x4008. */
    memset(f, 0x44, sizeof(f));
    f[0] = 0x18;
    f[1] = 0x00;
    rc = wifi_ccmp_build_aad_nonce(f, 24u, pn, false, aad, &aad_len, nonce,
                                   &hdrlen, &mgmt, &tid);
    CHECK(rc == WIFI_CCMP_OK, "V5 build rc");
    CHECK(hdrlen == 24u && aad_len == 22u, "V5 hdrlen 24 / aad_len 22");
    CHECK(aad[0] == 0x08 && aad[1] == 0x40, "V5 mask_fc LE = 0x4008");

    /* Short frames. */
    CHECK(wifi_ccmp_build_aad_nonce(f, 23u, pn, false, aad, &aad_len, nonce,
                                    &hdrlen, &mgmt, &tid) == WIFI_CCMP_ERR_LEN,
          "len 23 rejected");
    f[0] = 0x88;
    f[1] = 0x00; /* QoS data: needs 26 bytes */
    CHECK(wifi_ccmp_build_aad_nonce(f, 25u, pn, false, aad, &aad_len, nonce,
                                    &hdrlen, &mgmt, &tid) == WIFI_CCMP_ERR_LEN,
          "QoS frame len 25 rejected");
    CHECK(wifi_ccmp_build_aad_nonce(NULL, 24u, pn, false, aad, &aad_len,
                                    nonce, &hdrlen, &mgmt, &tid) ==
              WIFI_CCMP_ERR_ARG,
          "NULL frame rejected");
}

/* Frame-level TX: layout, Protected bit, capacity, payload boundary. */
static void test_encrypt_frame_layout(void)
{
    uint8_t key[16];
    uint8_t plain[200];
    uint8_t out[256];
    size_t out_len;
    size_t flen;
    int rc;
    unsigned i;

    for (i = 0; i < 16u; i++) key[i] = (uint8_t)i;
    flen = build_plain_frame(plain, 100u);

    rc = wifi_ccmp_encrypt_frame(key, 5u, 0u, false, plain, flen, out,
                                 sizeof(out), &out_len);
    CHECK(rc == WIFI_CCMP_OK, "encrypt_frame rc");
    CHECK(out_len == flen + 16u, "total length = frame_in_len + 16");
    CHECK(out[0] == plain[0] && memcmp(&out[2], &plain[2], 22u) == 0,
          "MAC header copied (byte 1 apart: Protected bit)");
    CHECK(out[1] == 0x41, "Protected bit forced on (out[1] |= 0x40)");
    CHECK(out[24] == 0x05 && out[25] == 0x00, "CCMP hdr pn LSB / reserved");
    CHECK(out[27] == 0x20, "CCMP hdr hdr[3] = 0x20 for key_id 0");
    CHECK(out[31] == 0x00, "CCMP hdr pn MSB (pn=5)");
    CHECK(memcmp(&out[out_len - 8u], &out[32u], 8u) != 0 ||
              memcmp(&out[out_len - 8u], key, 8u) != 0,
          "MIC tail present");

    /* Capacity too small: no bytes written (canary). */
    memset(out, 0xAA, sizeof(out));
    rc = wifi_ccmp_encrypt_frame(key, 5u, 0u, false, plain, flen, out,
                                 flen + 15u, &out_len);
    CHECK(rc == WIFI_CCMP_ERR_CAP, "out_cap = total-1 rejected");
    for (i = 0; i < sizeof(out); i++) {
        if (out[i] != 0xAAu) break;
    }
    CHECK(i == sizeof(out), "capacity failure writes nothing");

    /* Argument/length bounds. */
    CHECK(wifi_ccmp_encrypt_frame(key, 5u, 4u, false, plain, flen, out,
                                  sizeof(out), &out_len) == WIFI_CCMP_ERR_ARG,
          "key_id 4 rejected at frame level");
    CHECK(wifi_ccmp_encrypt_frame(key, 1ULL << 48, 0u, false, plain, flen,
                                  out, sizeof(out), &out_len) ==
              WIFI_CCMP_ERR_ARG,
          "pn >= 2^48 rejected at frame level");
    CHECK(wifi_ccmp_encrypt_frame(key, 1u, 0u, false, plain, 23u, out,
                                  sizeof(out), &out_len) == WIFI_CCMP_ERR_LEN,
          "frame shorter than MAC header rejected");

    /* Payload boundary: 4096 passes, 4097 rejected. */
    {
        static uint8_t big[4200];
        static uint8_t bigout[4300];
        size_t blen;
        blen = build_plain_frame(big, 4096u);
        rc = wifi_ccmp_encrypt_frame(key, 1u, 0u, false, big, blen, bigout,
                                     sizeof(bigout), &out_len);
        CHECK(rc == WIFI_CCMP_OK && out_len == blen + 16u,
              "4096-byte payload accepted");
        blen = build_plain_frame(big, 4097u);
        rc = wifi_ccmp_encrypt_frame(key, 1u, 0u, false, big, blen, bigout,
                                     sizeof(bigout), &out_len);
        CHECK(rc == WIFI_CCMP_ERR_LEN, "4097-byte payload rejected");
    }
}

/* AAD invariance: input Protected bit must not change the output frame
 * (mask_fc forces PROTECTED, clearing it on the TX header). */
static void test_aad_protected_invariance(void)
{
    uint8_t key[16];
    uint8_t plain[64];
    uint8_t plain2[64];
    uint8_t out1[96];
    uint8_t out2[96];
    size_t l1;
    size_t l2;
    size_t flen;
    int rc;
    unsigned i;

    for (i = 0; i < 16u; i++) key[i] = (uint8_t)(0x40 + i);
    flen = build_plain_frame(plain, 40u);
    memcpy(plain2, plain, flen);
    plain2[1] = (uint8_t)(plain2[1] | 0x40u); /* Protected already set */

    rc = wifi_ccmp_encrypt_frame(key, 9u, 1u, false, plain, flen, out1,
                                 sizeof(out1), &l1);
    CHECK(rc == WIFI_CCMP_OK, "invariance enc1");
    rc = wifi_ccmp_encrypt_frame(key, 9u, 1u, false, plain2, flen, out2,
                                 sizeof(out2), &l2);
    CHECK(rc == WIFI_CCMP_OK, "invariance enc2");
    CHECK(l1 == l2, "invariance lengths equal");
    CHECK_BYTES(out2, out1, l1,
                "output frame identical regardless of input Protected bit");
}

/* Receive-side ordering and safety invariants. */
static void test_rx_safety(void)
{
    uint8_t key[16];
    uint8_t plain[128];
    uint8_t enc[160];
    uint8_t enc5[160];
    uint8_t enc7[160];
    uint8_t out[160];
    size_t plen;
    size_t elen;
    size_t olen;
    wifi_ccmp_rx_ctx_t ctx;
    int rc;
    unsigned i;

    for (i = 0; i < 16u; i++) key[i] = (uint8_t)(0xE0 + i);
    plen = build_plain_frame(plain, 60u);
    rc = wifi_ccmp_encrypt_frame(key, 5u, 0u, false, plain, plen, enc,
                                 sizeof(enc), &elen);
    CHECK(rc == WIFI_CCMP_OK && elen == plen + 16u, "rx setup enc pn=5");
    memcpy(enc5, enc, elen);
    rc = wifi_ccmp_encrypt_frame(key, 7u, 0u, false, plain, plen, enc7,
                                 sizeof(enc7), &olen);
    CHECK(rc == WIFI_CCMP_OK, "rx setup enc pn=7");

    /* Fresh ctx: first frame accepted regardless of pn_valid=false. */
    wifi_ccmp_rx_init(&ctx);
    memset(out, 0xAA, sizeof(out));
    rc = wifi_ccmp_decrypt_frame(&ctx, key, false, false, enc5, elen, out,
                                 sizeof(out), &olen);
    CHECK(rc == WIFI_CCMP_OK, "first rx accepted");
    CHECK(olen == plen, "out_plain_len = hdrlen + ct_len");
    CHECK(memcmp(out, enc5, 24u) == 0, "rx MAC header copied unchanged");
    for (i = 0; i < 60u; i++) {
        if (out[24u + i] != plain[24u + i]) break;
    }
    CHECK(i == 60u, "rx payload decrypted");
    CHECK(ctx.pn_valid == true && ctx.last_pn[5] == 5u && ctx.last_pn[0] == 0u,
          "last_pn updated to pn=5");
    CHECK(ctx.replay_drops == 0u && ctx.mic_fail_drops == 0u, "no drops yet");

    /* Same PN, allow_same_pn=false: replay, no state change. */
    memset(out, 0xAA, sizeof(out));
    rc = wifi_ccmp_decrypt_frame(&ctx, key, false, false, enc5, elen, out,
                                 sizeof(out), &olen);
    CHECK(rc == WIFI_CCMP_ERR_REPLAY, "same pn rejected when !allow_same");
    CHECK(ctx.replay_drops == 1u, "replay_drops incremented");
    CHECK(ctx.mic_fail_drops == 0u, "replay does not count as MIC failure");
    CHECK(ctx.last_pn[5] == 5u, "last_pn unchanged on replay");
    for (i = 0; i < sizeof(out); i++) {
        if (out[i] != 0xAAu) break;
    }
    CHECK(i == sizeof(out), "replay writes no output bytes");
    CHECK(olen == 0u, "replay reports zero plain length");

    /* Same PN, allow_same_pn=true: accepted. */
    rc = wifi_ccmp_decrypt_frame(&ctx, key, false, true, enc5, elen, out,
                                 sizeof(out), &olen);
    CHECK(rc == WIFI_CCMP_OK, "same pn accepted when allow_same_pn");
    CHECK(ctx.replay_drops == 1u, "replay counter unchanged on success");

    /* Older PN: replay again. */
    rc = wifi_ccmp_decrypt_frame(&ctx, key, false, true, enc5, elen, out,
                                 sizeof(out), &olen);
    CHECK(rc == WIFI_CCMP_OK, "pn==last with allow_same ok (second)");
    /* now advance to pn=7 then feed pn=5 -> replay */
    rc = wifi_ccmp_decrypt_frame(&ctx, key, false, false, enc7, elen, out,
                                 sizeof(out), &olen);
    CHECK(rc == WIFI_CCMP_OK, "pn=7 accepted after 5");
    rc = wifi_ccmp_decrypt_frame(&ctx, key, false, true, enc5, elen, out,
                                 sizeof(out), &olen);
    CHECK(rc == WIFI_CCMP_ERR_REPLAY, "pn=5 replayed after pn=7 rejected");
    CHECK(ctx.replay_drops == 2u, "replay_drops == 2");
    CHECK(ctx.last_pn[5] == 7u, "last_pn still 7 after replay");

    /* MIC tamper: last byte flip. No state change; output scrubbed. */
    {
        uint8_t bad[160];
        memcpy(bad, enc7, elen);
        bad[elen - 1u] ^= 0x01u;
        wifi_ccmp_rx_init(&ctx);
        memset(out, 0xAA, sizeof(out));
        rc = wifi_ccmp_decrypt_frame(&ctx, key, false, false, bad, elen, out,
                                     sizeof(out), &olen);
        CHECK(rc == WIFI_CCMP_ERR_MIC, "MIC tamper returns ERR_MIC");
        CHECK(ctx.mic_fail_drops == 1u, "mic_fail_drops incremented");
        CHECK(ctx.replay_drops == 0u, "MIC failure does not count replay");
        CHECK(ctx.pn_valid == false, "MIC failure does not advance pn_valid");
        CHECK(ctx.last_pn[5] == 0u, "MIC failure leaves last_pn zero");
        for (i = 0; i < 24u; i++) {
            if (out[i] != 0xAAu) break;
        }
        CHECK(i == 24u, "MIC failure leaves MAC-header area untouched");
        for (i = 24u; i < elen - 16u; i++) {
            if (out[i] != 0x00u) break;
        }
        CHECK(i == elen - 16u, "MIC failure scrubs plaintext area to zero");
        for (i = elen - 16u; i < sizeof(out); i++) {
            if (out[i] != 0xAAu) break;
        }
        CHECK(i == sizeof(out), "MIC failure leaves canary beyond ct_len");
        CHECK(olen == 0u, "MIC failure reports zero plain length");
    }

    /* Tampered AAD bytes (A1/A2/A3/SC) must fail the MIC. */
    {
        static const size_t off[4] = { 4u, 10u, 16u, 22u };
        for (i = 0; i < 4u; i++) {
            uint8_t bad[160];
            wifi_ccmp_rx_ctx_t c2;
            memcpy(bad, enc7, elen);
            bad[off[i]] ^= 0x01u;
            wifi_ccmp_rx_init(&c2);
            rc = wifi_ccmp_decrypt_frame(&c2, key, false, false, bad, elen,
                                         out, sizeof(out), &olen);
            CHECK(rc == WIFI_CCMP_ERR_MIC, "AAD byte tamper fails MIC");
            CHECK(c2.pn_valid == false, "AAD tamper does not advance PN");
        }
    }

    /* Tampered PN in the CCMP header: fresh ctx -> MIC failure; after a
     * valid pn=7 frame the decremented pn is also replay-rejected. */
    {
        uint8_t bad[160];
        wifi_ccmp_rx_ctx_t c2;
        memcpy(bad, enc7, elen);
        bad[31u] ^= 0x01u; /* hdr[7] = pn[0] MSB: changes the PN */
        wifi_ccmp_rx_init(&c2);
        rc = wifi_ccmp_decrypt_frame(&c2, key, false, false, bad, elen, out,
                                     sizeof(out), &olen);
        CHECK(rc == WIFI_CCMP_ERR_MIC, "PN tamper (fresh ctx) fails MIC");
        /* after advancing to pn=7, a pn=6 frame is older: replay */
        wifi_ccmp_rx_init(&c2);
        rc = wifi_ccmp_decrypt_frame(&c2, key, false, false, enc7, elen, out,
                                     sizeof(out), &olen);
        CHECK(rc == WIFI_CCMP_OK, "setup pn=7 for replay check");
        memcpy(bad, enc7, elen);
        bad[24u] = 6u;
        bad[25u] = 0u; /* pn = 6 */
        rc = wifi_ccmp_decrypt_frame(&c2, key, false, true, bad, elen, out,
                                     sizeof(out), &olen);
        CHECK(rc == WIFI_CCMP_ERR_REPLAY,
              "downgraded PN rejected as replay before MIC work");
    }

    /* Capacity-before-side-effect: short out_cap fails, PN not advanced,
     * a retry with enough capacity on the same frame then succeeds. */
    wifi_ccmp_rx_init(&ctx);
    rc = wifi_ccmp_decrypt_frame(&ctx, key, false, false, enc5, elen, out,
                                 plen - 1u, &olen);
    CHECK(rc == WIFI_CCMP_ERR_CAP, "out_cap short returns ERR_CAP");
    CHECK(ctx.pn_valid == false, "ERR_CAP does not advance pn_valid");
    CHECK(ctx.replay_drops == 0u && ctx.mic_fail_drops == 0u,
          "ERR_CAP does not bump counters");
    rc = wifi_ccmp_decrypt_frame(&ctx, key, false, false, enc5, elen, out,
                                 sizeof(out), &olen);
    CHECK(rc == WIFI_CCMP_OK, "retry with enough capacity succeeds");
    CHECK(ctx.pn_valid == true, "successful retry advances pn_valid");

    /* Short frame / zero-length payload edge. */
    {
        uint8_t zplain[24];
        uint8_t zenc[48];
        size_t zlen;
        wifi_ccmp_rx_ctx_t c2;
        build_plain_frame(zplain, 0u);
        rc = wifi_ccmp_encrypt_frame(key, 2u, 0u, false, zplain, 24u, zenc,
                                     sizeof(zenc), &zlen);
        CHECK(rc == WIFI_CCMP_OK && zlen == 40u,
              "zero-payload frame encrypts to +16");
        wifi_ccmp_rx_init(&c2);
        olen = 99u;
        rc = wifi_ccmp_decrypt_frame(&c2, key, false, false, zenc, 39u, out,
                                     sizeof(out), &olen);
        CHECK(rc == WIFI_CCMP_ERR_LEN && olen == 0u,
              "frame one byte short rejected as LEN");
        rc = wifi_ccmp_decrypt_frame(&c2, key, false, false, zenc, zlen, out,
                                     sizeof(out), &olen);
        CHECK(rc == WIFI_CCMP_OK && olen == 24u,
              "zero-payload frame decrypts to bare header");
    }

    /* NULL arguments. */
    CHECK(wifi_ccmp_decrypt_frame(NULL, key, false, false, enc5, elen, out,
                                  sizeof(out), &olen) == WIFI_CCMP_ERR_ARG,
          "NULL ctx rejected");
    wifi_ccmp_rx_init(&ctx);
    CHECK(wifi_ccmp_decrypt_frame(&ctx, key, false, false, NULL, elen, out,
                                  sizeof(out), &olen) == WIFI_CCMP_ERR_ARG,
          "NULL frame_in rejected");
    CHECK(wifi_ccmp_decrypt_frame(&ctx, key, false, false, enc5, elen, out,
                                  sizeof(out), NULL) == WIFI_CCMP_ERR_ARG,
          "NULL out_plain_len rejected");
}

static int run_self_test(void)
{
    test_aes128_fips();
    test_ccm_kat();
    test_pn_and_hdr();
    test_aad_masks();
    test_encrypt_frame_layout();
    test_aad_protected_invariance();
    test_rx_safety();

    printf("checks=%d failed=%d\n", checks_run, checks_failed);
    if (checks_failed == 0u) {
        printf("CCMP-TEST-OK\n");
        return 0;
    }
    return 1;
}

/* ------------------------------------------------------------------ */
/* --harness: line protocol for tests/test_wifi_ccmp.py               */
/* Fields are blank-separated hex ("-" = empty). One result line per   */
/* command. Error lines: "<status_code> <last_pn6> <pn_valid> <replays>*/
/* <micfails> <out_len>" for rxdec, plain "<status_code>" otherwise.   */
/* ------------------------------------------------------------------ */

#define HR_BUF 4352u /* 4096 payload + 32 MAC hdr + 8 CCMP hdr + 8 MIC */
#define HR_LINE (2u * HR_BUF + 256u)

static wifi_ccmp_rx_ctx_t h_rxctx;

static void print_hex_sp(const uint8_t *b, size_t n)
{
    size_t i;
    for (i = 0; i < n; i++) {
        printf("%02x", b[i]);
    }
}

/* Split a command line into blank-separated fields (terminates each
 * field in place; line must be writable). */
static int split_fields(char *line, const char *fields[], int maxf)
{
    char *p = line;
    int nf = 0;
    while (*p == ' ') {
        p++;
    }
    while (*p != '\0' && nf < maxf) {
        fields[nf++] = p;
        while (*p != '\0' && *p != ' ') {
            p++;
        }
        if (*p == ' ') {
            *p = '\0';
            p++;
            while (*p == ' ') {
                p++;
            }
        }
    }
    return nf;
}

static int run_harness_line(char *line)
{
    const char *f[8];
    uint8_t key[16];
    uint8_t nonce[13];
    uint8_t aad[64];
    uint8_t mic[8];
    uint8_t pn[6];
    static uint8_t inbuf[HR_BUF];
    static uint8_t outbuf[HR_BUF];
    int nf = split_fields(line, f, 8);
    int l1;
    int l2;
    int la;
    int lc;

    if (nf < 1) {
        printf("ERR fields\n");
        return 1;
    }
    if (strcmp(f[0], "rxinit") == 0) {
        wifi_ccmp_rx_init(&h_rxctx);
        printf("OK\n");
        return 1;
    }
    if (strcmp(f[0], "aes128") == 0 && nf == 3) {
        uint8_t out[16];
        if (parse_hex(f[1], key, 16u) != 16 || parse_hex(f[2], inbuf, 16u) != 16) {
            printf("ERR arglen\n");
            return 1;
        }
        wifi_ccmp_aes128_encrypt_block(key, inbuf, out);
        print_hex_sp(out, 16u);
        printf("\n");
        return 1;
    }
    if (strcmp(f[0], "ccmenc") == 0 && nf == 5) {
        size_t plen;
        la = parse_hex_opt(f[3], aad, 64u);
        lc = parse_hex_opt(f[4], inbuf, HR_BUF);
        if (parse_hex(f[1], key, 16u) != 16 || parse_hex(f[2], nonce, 13u) != 13 ||
            la < 0 || lc < 0) {
            printf("ERR arglen\n");
            return 1;
        }
        plen = (size_t)lc;
        if (wifi_ccmp_ccm_encrypt(key, nonce, aad, (size_t)la, inbuf, plen,
                                  outbuf, sizeof(outbuf), mic) != WIFI_CCMP_OK) {
            printf("ERR\n");
            return 1;
        }
        print_hex_sp(outbuf, plen);
        printf(" ");
        print_hex_sp(mic, 8u);
        printf("\n");
        return 1;
    }
    if (strcmp(f[0], "ccmdec") == 0 && nf == 6) {
        size_t clen;
        la = parse_hex_opt(f[3], aad, 64u);
        lc = parse_hex_opt(f[4], inbuf, HR_BUF);
        l2 = parse_hex(f[5], mic, 8u);
        if (parse_hex(f[1], key, 16u) != 16 || parse_hex(f[2], nonce, 13u) != 13 ||
            la < 0 || lc < 0 || l2 != 8) {
            printf("ERR arglen\n");
            return 1;
        }
        clen = (size_t)lc;
        lc = wifi_ccmp_ccm_decrypt_verify(key, nonce, aad, (size_t)la, inbuf,
                                          clen, mic, outbuf, sizeof(outbuf));
        if (lc != WIFI_CCMP_OK) {
            /* failure contract: pt_out[0..clen) must now be all zero */
            size_t i;
            for (i = 0; i < clen; i++) {
                if (outbuf[i] != 0x00u) {
                    printf("ERR scrub\n");
                    return 1;
                }
            }
            printf("%d\n", lc);
            return 1;
        }
        print_hex_sp(outbuf, clen);
        printf("\n");
        return 1;
    }
    if (strcmp(f[0], "pnconv") == 0 && nf == 2) {
        uint64_t v = strtoull(f[1], NULL, 10);
        if (wifi_ccmp_pn64_to_bytes(v, pn) != WIFI_CCMP_OK) {
            printf("%d\n", WIFI_CCMP_ERR_ARG);
            return 1;
        }
        print_hex_sp(pn, 6u);
        printf("\n");
        return 1;
    }
    if (strcmp(f[0], "pn6") == 0 && nf == 2) {
        uint64_t v;
        if (parse_hex(f[1], pn, 6u) != 6 ||
            wifi_ccmp_pn_bytes_to_u64(pn, &v) != WIFI_CCMP_OK) {
            printf("ERR\n");
            return 1;
        }
        printf("%llu\n", (unsigned long long)v);
        return 1;
    }
    if (strcmp(f[0], "packhdr") == 0 && nf == 3) {
        uint8_t hdr[8];
        unsigned kid = (unsigned)strtoul(f[2], NULL, 10);
        if (parse_hex(f[1], pn, 6u) != 6 ||
            wifi_ccmp_pack_ccmp_hdr(pn, (uint8_t)kid, hdr) != WIFI_CCMP_OK) {
            printf("%d\n", WIFI_CCMP_ERR_ARG);
            return 1;
        }
        print_hex_sp(hdr, 8u);
        printf("\n");
        return 1;
    }
    if (strcmp(f[0], "unpackhdr") == 0 && nf == 2) {
        uint8_t hdr[8];
        if (parse_hex(f[1], hdr, 8u) != 8) {
            printf("ERR arglen\n");
            return 1;
        }
        wifi_ccmp_unpack_ccmp_hdr(hdr, pn);
        print_hex_sp(pn, 6u);
        printf("\n");
        return 1;
    }
    if (strcmp(f[0], "aadnonce") == 0 && nf == 4) {
        uint8_t aad32[32];
        uint8_t nonce13[13];
        uint32_t aad_len;
        size_t hdrlen;
        bool mgmt;
        uint8_t tid;
        int rc;
        l1 = parse_hex(f[1], inbuf, HR_BUF);
        l2 = parse_hex(f[2], pn, 6u);
        if (l1 < 0 || l2 != 6) {
            printf("ERR arglen\n");
            return 1;
        }
        rc = wifi_ccmp_build_aad_nonce(inbuf, (size_t)l1, pn, f[3][0] == '1',
                                       aad32, &aad_len, nonce13, &hdrlen,
                                       &mgmt, &tid);
        if (rc != WIFI_CCMP_OK) {
            printf("%d\n", rc);
            return 1;
        }
        printf("%u ", aad_len);
        print_hex_sp(aad32, 32u);
        printf(" ");
        print_hex_sp(nonce13, 13u);
        printf(" %d %d %02x\n", (int)hdrlen, mgmt ? 1 : 0, tid);
        return 1;
    }
    if (strcmp(f[0], "encframe") == 0 && nf == 6) {
        uint64_t pn64 = strtoull(f[2], NULL, 10);
        unsigned kid = (unsigned)strtoul(f[3], NULL, 10);
        size_t olen;
        int rc;
        if (parse_hex(f[1], key, 16u) != 16) {
            printf("ERR arglen\n");
            return 1;
        }
        l2 = parse_hex(f[5], inbuf, HR_BUF);
        if (l2 < 0) {
            printf("ERR arglen\n");
            return 1;
        }
        rc = wifi_ccmp_encrypt_frame(key, pn64, (uint8_t)kid, f[4][0] == '1',
                                     inbuf, (size_t)l2, outbuf, sizeof(outbuf),
                                     &olen);
        if (rc != WIFI_CCMP_OK) {
            printf("%d\n", rc);
            return 1;
        }
        print_hex_sp(outbuf, olen);
        printf("\n");
        return 1;
    }
    if (strcmp(f[0], "rxdec") == 0 && nf == 6) {
        size_t olen;
        size_t ocap;
        int rc;
        if (parse_hex(f[1], key, 16u) != 16) {
            printf("ERR arglen\n");
            return 1;
        }
        l2 = parse_hex(f[4], inbuf, HR_BUF);
        ocap = (size_t)strtoul(f[5], NULL, 10);
        if (l2 < 0) {
            printf("ERR arglen\n");
            return 1;
        }
        rc = wifi_ccmp_decrypt_frame(&h_rxctx, key, f[2][0] == '1',
                                     f[3][0] == '1', inbuf, (size_t)l2,
                                     outbuf, ocap, &olen);
        printf("%d ", rc);
        if (rc == WIFI_CCMP_OK) {
            print_hex_sp(outbuf, olen);
            printf(" ");
        }
        print_hex_sp(h_rxctx.last_pn, 6u);
        printf(" %d %u %u %d\n", h_rxctx.pn_valid ? 1 : 0,
               h_rxctx.replay_drops, h_rxctx.mic_fail_drops, (int)olen);
        return 1;
    }
    printf("ERR op\n");
    return 1;
}

int main(int argc, char **argv)
{
    if (argc == 2 && strcmp(argv[1], "--harness") == 0) {
        static char line[HR_LINE];
        while (fgets(line, sizeof(line), stdin) != NULL) {
            size_t n = strlen(line);
            while (n > 0 && (line[n - 1u] == '\n' || line[n - 1u] == '\r')) {
                line[--n] = '\0';
            }
            if (n == 0u) {
                continue;
            }
            run_harness_line(line);
            fflush(stdout);
        }
        return 0;
    }
    return run_self_test();
}
