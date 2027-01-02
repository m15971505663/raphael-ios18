/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Wi-Fi CCMP-128 (AES-CCM, M=8, L=2, PN-48) encapsulation core.
 * See include/wifi_ccmp.h for the full contract documentation.
 *
 * Byte/algorithm contract reference: Linux v6.12 mac80211
 * (commit adc218676eef25575469234709c2d87185ca223a)
 *   net/mac80211/wpa.c:402-412   ccmp_pn2hdr
 *   net/mac80211/wpa.c:415-423   ccmp_hdr2pn
 *   net/mac80211/wpa.c:318-377   ccmp_gcmp_aad
 *   net/mac80211/wpa.c:392-399   ccmp_special_blocks (B_0 / A_i layout)
 *   net/mac80211/wpa.c:464-493   transmit frame layout
 *   net/mac80211/wpa.c:546-589   receive order / replay semantics
 *   include/linux/ieee80211.h    FC field masks, hdrlen rules
 * CCM construction: NIST SP 800-38C annex B, RFC 3610 section 2.2.
 * Independent rewrite; no Linux source text is copied.
 */
#include "wifi_ccmp.h"

/* ------------------------------------------------------------------ */
/* 802.11 frame-control field masks (include/linux/ieee80211.h)         */
/* ------------------------------------------------------------------ */

#define FC_FTYPE_MASK 0x000cu
#define FC_FTYPE_DATA_QOS (0x0008u | 0x0080u) /* data + QoS subtype */
#define FC_STYPE_DATA_MASK 0x0070u
#define FC_TODS 0x0100u
#define FC_FROMDS 0x0200u
#define FC_RETRY 0x0800u
#define FC_PM 0x1000u
#define FC_MOREDATA 0x2000u
#define FC_PROTECTED 0x4000u
#define FC_ORDER 0x8000u
#define STYPE_QOS_DATA 0x0080u
#define SCTL_FRAG 0x000fu
#define QOS_CTL_TID_MASK 0x0fu
#define QOS_CTL_A_MSDU_PRESENT 0x80u
#define NONCE_FLAG_MGMT 0x10u

/* ------------------------------------------------------------------ */
/* Small helpers (no libc: hand-rolled zero/copy/compare)              */
/* ------------------------------------------------------------------ */

static void mem_zero(uint8_t *dst, size_t n)
{
    size_t i;
    for (i = 0; i < n; i++) {
        dst[i] = 0u;
    }
}

static void mem_copy(uint8_t *dst, const uint8_t *src, size_t n)
{
    size_t i;
    for (i = 0; i < n; i++) {
        dst[i] = src[i];
    }
}

/* Scrub via a volatile pointer so -fno-builtin/-O2 cannot elide it. */
static void mem_scrub(volatile uint8_t *dst, size_t n)
{
    size_t i;
    for (i = 0; i < n; i++) {
        dst[i] = 0u;
    }
}

/* Constant-time equality over n bytes (no early exit). */
static int ct_equal(const uint8_t *a, const uint8_t *b, size_t n)
{
    uint8_t diff = 0u;
    size_t i;
    for (i = 0; i < n; i++) {
        diff |= (uint8_t)(a[i] ^ b[i]);
    }
    return diff == 0u;
}

/* 6-byte lexicographic compare == 48-bit big-endian integer compare. */
static int pn_cmp(const uint8_t a[WIFI_CCMP_PN_LEN],
                  const uint8_t b[WIFI_CCMP_PN_LEN])
{
    unsigned i;
    for (i = 0; i < WIFI_CCMP_PN_LEN; i++) {
        if (a[i] != b[i]) {
            return a[i] < b[i] ? -1 : 1;
        }
    }
    return 0;
}

/* ------------------------------------------------------------------ */
/* AES-128 encryption (FIPS-197)                                       */
/* ------------------------------------------------------------------ */

/* FIPS-197 table 3 (standard S-box). */
static const uint8_t AES_SBOX[256] = {
    0x63, 0x7c, 0x77, 0x7b, 0xf2, 0x6b, 0x6f, 0xc5, 0x30, 0x01, 0x67, 0x2b,
    0xfe, 0xd7, 0xab, 0x76, 0xca, 0x82, 0xc9, 0x7d, 0xfa, 0x59, 0x47, 0xf0,
    0xad, 0xd4, 0xa2, 0xaf, 0x9c, 0xa4, 0x72, 0xc0, 0xb7, 0xfd, 0x93, 0x26,
    0x36, 0x3f, 0xf7, 0xcc, 0x34, 0xa5, 0xe5, 0xf1, 0x71, 0xd8, 0x31, 0x15,
    0x04, 0xc7, 0x23, 0xc3, 0x18, 0x96, 0x05, 0x9a, 0x07, 0x12, 0x80, 0xe2,
    0xeb, 0x27, 0xb2, 0x75, 0x09, 0x83, 0x2c, 0x1a, 0x1b, 0x6e, 0x5a, 0xa0,
    0x52, 0x3b, 0xd6, 0xb3, 0x29, 0xe3, 0x2f, 0x84, 0x53, 0xd1, 0x00, 0xed,
    0x20, 0xfc, 0xb1, 0x5b, 0x6a, 0xcb, 0xbe, 0x39, 0x4a, 0x4c, 0x58, 0xcf,
    0xd0, 0xef, 0xaa, 0xfb, 0x43, 0x4d, 0x33, 0x85, 0x45, 0xf9, 0x02, 0x7f,
    0x50, 0x3c, 0x9f, 0xa8, 0x51, 0xa3, 0x40, 0x8f, 0x92, 0x9d, 0x38, 0xf5,
    0xbc, 0xb6, 0xda, 0x21, 0x10, 0xff, 0xf3, 0xd2, 0xcd, 0x0c, 0x13, 0xec,
    0x5f, 0x97, 0x44, 0x17, 0xc4, 0xa7, 0x7e, 0x3d, 0x64, 0x5d, 0x19, 0x73,
    0x60, 0x81, 0x4f, 0xdc, 0x22, 0x2a, 0x90, 0x88, 0x46, 0xee, 0xb8, 0x14,
    0xde, 0x5e, 0x0b, 0xdb, 0xe0, 0x32, 0x3a, 0x0a, 0x49, 0x06, 0x24, 0x5c,
    0xc2, 0xd3, 0xac, 0x62, 0x91, 0x95, 0xe4, 0x79, 0xe7, 0xc8, 0x37, 0x6d,
    0x8d, 0xd5, 0x4e, 0xa9, 0x6c, 0x56, 0xf4, 0xea, 0x65, 0x7a, 0xae, 0x08,
    0xba, 0x78, 0x25, 0x2e, 0x1c, 0xa6, 0xb4, 0xc6, 0xe8, 0xdd, 0x74, 0x1f,
    0x4b, 0xbd, 0x8b, 0x8a, 0x70, 0x3e, 0xb5, 0x66, 0x48, 0x03, 0xf6, 0x0e,
    0x61, 0x35, 0x57, 0xb9, 0x86, 0xc1, 0x1d, 0x9e, 0xe1, 0xf8, 0x98, 0x11,
    0x69, 0xd9, 0x8e, 0x94, 0x9b, 0x1e, 0x87, 0xe9, 0xce, 0x55, 0x28, 0xdf,
    0x8c, 0xa1, 0x89, 0x0d, 0xbf, 0xe6, 0x42, 0x68, 0x41, 0x99, 0x2d, 0x0f,
    0xb0, 0x54, 0xbb, 0x16
};

/* FIPS-197 round constants for the key expansion (first 10). */
static const uint8_t AES_RCON[10] = {
    0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1b, 0x36
};

#define AES_NR 10u /* rounds for AES-128 */
#define AES_NK 4u  /* key words */
#define AES_NB 4u  /* state columns */

/* Expand a 16-byte key into 44 words (11 round keys). */
static void aes128_expand_key(const uint8_t key[16], uint8_t rk[AES_NB * (AES_NR + 1u)][4])
{
    unsigned i, j;

    for (i = 0; i < AES_NK; i++) {
        for (j = 0; j < 4u; j++) {
            rk[i][j] = key[(size_t)i * 4u + j];
        }
    }
    for (i = AES_NK; i < AES_NB * (AES_NR + 1u); i++) {
        uint8_t t[4];
        for (j = 0; j < 4u; j++) {
            t[j] = rk[i - 1u][j];
        }
        if ((i % AES_NK) == 0u) {
            uint8_t tmp = t[0];
            t[0] = AES_SBOX[t[1]] ^ AES_RCON[(i / AES_NK) - 1u];
            t[1] = AES_SBOX[t[2]];
            t[2] = AES_SBOX[t[3]];
            t[3] = AES_SBOX[tmp];
        }
        for (j = 0; j < 4u; j++) {
            rk[i][j] = (uint8_t)(rk[i - AES_NK][j] ^ t[j]);
        }
    }
}

/* State is stored flat: s[r + 4*c], r = row, c = column. */
static void aes_add_round_key(uint8_t s[16], const uint8_t rk[AES_NB * (AES_NR + 1u)][4],
                              unsigned round)
{
    unsigned c, r;
    for (c = 0; c < AES_NB; c++) {
        for (r = 0; r < 4u; r++) {
            s[(size_t)r + 4u * c] ^= rk[(size_t)round * AES_NB + c][r];
        }
    }
}

static void aes_shift_rows(uint8_t s[16])
{
    uint8_t old[16];
    unsigned r, c;
    mem_copy(old, s, 16u);
    for (r = 0; r < 4u; r++) {
        for (c = 0; c < AES_NB; c++) {
            s[(size_t)r + 4u * c] = old[(size_t)r + 4u * ((c + r) % AES_NB)];
        }
    }
}

/* GF(2^8) multiply by 2 (xtime). */
static uint8_t gf2_mul2(uint8_t a)
{
    return (uint8_t)((a << 1) ^ ((a & 0x80u) ? 0x1bu : 0x00u));
}

/* GF(2^8) multiply by a fixed small constant (2 or 3). */
static uint8_t gf2_mul(uint8_t a, uint8_t b)
{
    uint8_t r = 0u;
    while (b != 0u) {
        if ((b & 1u) != 0u) {
            r ^= a;
        }
        a = gf2_mul2(a);
        b >>= 1;
    }
    return r;
}

static void aes_mix_columns(uint8_t s[16])
{
    unsigned c;
    for (c = 0; c < AES_NB; c++) {
        uint8_t a0 = s[(size_t)0 + 4u * c];
        uint8_t a1 = s[(size_t)1 + 4u * c];
        uint8_t a2 = s[(size_t)2 + 4u * c];
        uint8_t a3 = s[(size_t)3 + 4u * c];
        s[(size_t)0 + 4u * c] = (uint8_t)(gf2_mul(a0, 2u) ^ gf2_mul(a1, 3u) ^ a2 ^ a3);
        s[(size_t)1 + 4u * c] = (uint8_t)(a0 ^ gf2_mul(a1, 2u) ^ gf2_mul(a2, 3u) ^ a3);
        s[(size_t)2 + 4u * c] = (uint8_t)(a0 ^ a1 ^ gf2_mul(a2, 2u) ^ gf2_mul(a3, 3u));
        s[(size_t)3 + 4u * c] = (uint8_t)(gf2_mul(a0, 3u) ^ a1 ^ a2 ^ gf2_mul(a3, 2u));
    }
}

/* Flat-pointer core: rounds with an already-expanded key schedule. */
static void aes_rounds(const uint8_t *rk_flat, const uint8_t *in, uint8_t *out)
{
    const uint8_t (*rk)[4] = (const uint8_t (*)[4])rk_flat;
    uint8_t s[16];
    unsigned round;

    mem_copy(s, in, 16u);
    aes_add_round_key(s, rk, 0u);

    for (round = 1u; round <= AES_NR; round++) {
        unsigned i;
        for (i = 0; i < 16u; i++) {
            s[i] = AES_SBOX[s[i]];
        }
        aes_shift_rows(s);
        if (round != AES_NR) {
            aes_mix_columns(s);
        }
        aes_add_round_key(s, rk, round);
    }

    mem_copy(out, s, 16u);
    mem_scrub(s, 16u);
}

/* One-shot: expand key and encrypt a single block. */
static void aes_enc(const uint8_t *key, const uint8_t *in, uint8_t *out)
{
    uint8_t rk[AES_NB * (AES_NR + 1u)][4];
    aes128_expand_key(key, rk);
    aes_rounds(&rk[0][0], in, out);
    mem_scrub(&rk[0][0], sizeof(rk));
}

void wifi_ccmp_aes128_encrypt_block(const uint8_t key[16],
                                    const uint8_t in[16],
                                    uint8_t out[16])
{
    aes_enc(key, in, out);
}

/* ------------------------------------------------------------------ */
/* AES-CCM (M=8, L=2)                                                  */
/* ------------------------------------------------------------------ */

/* B_0 flag byte: Adata(bit6) | (M-2)/2<<3 (0x18 for M=8) | L-1 (0x01). */
#define CCM_B0_FLAGS_ADATA 0x40u
#define CCM_B0_FLAGS_M8_L2 0x18u
#define CCM_CTR_FLAGS_L2 0x01u

static void xor16(uint8_t *dst, const uint8_t *src)
{
    unsigned i;
    for (i = 0; i < 16u; i++) {
        dst[i] ^= src[i];
    }
}

/*
 * CBC-MAC over B_0 || encode_aad(aad) || zero-padded pt.
 * data may alias nothing; it is only read.
 */
static void ccm_cbc_mac(const uint8_t *rk_flat, const uint8_t nonce13[13],
                        const uint8_t *aad, size_t aad_len,
                        const uint8_t *data, size_t data_len, uint8_t t_out[16])
{
    uint8_t b[16];
    uint8_t x[16];
    size_t off;

    /* B_0: flags | nonce13 | BE16(data_len). aad_len is always > 0 here
     * except for callers passing aad_len == 0; compute flags generically. */
    b[0] = (uint8_t)(CCM_B0_FLAGS_M8_L2 | CCM_CTR_FLAGS_L2 |
                     ((aad_len > 0u) ? CCM_B0_FLAGS_ADATA : 0x00u));
    mem_copy(&b[1], nonce13, 13u);
    b[14] = (uint8_t)(data_len >> 8);
    b[15] = (uint8_t)(data_len & 0xffu);
    mem_zero(x, 16u);
    xor16(x, b);
    aes_rounds(rk_flat, x, x);

    /* AAD: 2-byte BE length prefix + raw AAD, zero-padded to a block. */
    if (aad_len > 0u) {
        uint8_t ad[2u + WIFI_CCMP_MAX_AAD + 15u]; /* 49 bytes: worst pad */
        size_t ad_len = aad_len + 2u;
        ad[0] = (uint8_t)(aad_len >> 8);
        ad[1] = (uint8_t)(aad_len & 0xffu);
        mem_copy(&ad[2], aad, aad_len);
        mem_zero(&ad[ad_len], (2u + WIFI_CCMP_MAX_AAD + 15u) - ad_len);
        for (off = 0; off < ad_len; off += 16u) {
            xor16(x, &ad[off]);
            aes_rounds(rk_flat, x, x);
        }
    }

    /* Plaintext: zero-padded final block, whole 16-byte blocks. */
    for (off = 0; off < data_len; off += 16u) {
        uint8_t blk[16];
        size_t n = data_len - off;
        if (n > 16u) {
            n = 16u;
        }
        mem_copy(blk, &data[off], n);
        if (n < 16u) {
            mem_zero(&blk[n], 16u - n);
        }
        xor16(x, blk);
        aes_rounds(rk_flat, x, x);
    }

    mem_copy(t_out, x, 16u);
    mem_scrub(x, 16u);
    mem_scrub(b, 16u);
}

/* CTR keystream block A_i: flags = L-1 (0x01), nonce13, BE16 counter. */
static void ccm_ctr_block(const uint8_t nonce13[13], uint16_t counter,
                          uint8_t out[16])
{
    out[0] = CCM_CTR_FLAGS_L2;
    mem_copy(&out[1], nonce13, 13u);
    out[14] = (uint8_t)(counter >> 8);
    out[15] = (uint8_t)(counter & 0xffu);
}

/* XOR data with the S_1..S_n CTR keystream (in place of out). */
static void ccm_ctr_xor(const uint8_t *rk_flat, const uint8_t nonce13[13],
                        const uint8_t *in, size_t len, uint8_t *out)
{
    size_t off;
    uint16_t ctr = 1u;
    for (off = 0; off < len; off += 16u) {
        uint8_t a[16];
        uint8_t ks[16];
        size_t n = len - off;
        unsigned i;
        if (n > 16u) {
            n = 16u;
        }
        ccm_ctr_block(nonce13, ctr, a);
        aes_rounds(rk_flat, a, ks);
        for (i = 0; i < n; i++) {
            out[off + i] = (uint8_t)(in[off + i] ^ ks[i]);
        }
        ctr++;
    }
}

/* Shared parameter checks for the generic CCM API. */
static int ccm_check_args(const uint8_t *aad, size_t aad_len,
                          size_t data_len, size_t cap)
{
    if (aad == NULL && aad_len != 0u) {
        return WIFI_CCMP_ERR_ARG;
    }
    if (aad_len > WIFI_CCMP_MAX_AAD) {
        return WIFI_CCMP_ERR_ARG;
    }
    if (data_len > WIFI_CCMP_CCM_MAX_PT) {
        return WIFI_CCMP_ERR_LEN;
    }
    if (cap < data_len) {
        return WIFI_CCMP_ERR_CAP;
    }
    return WIFI_CCMP_OK;
}

/* Shared workhorse for ENCRYPT: expand key, MAC the plaintext, S_0 tag
 * mask, CTR-encrypt the plaintext into stream_out. */
static void ccm_core(const uint8_t key[16], const uint8_t nonce13[13],
                     const uint8_t *aad, size_t aad_len,
                     const uint8_t *data, size_t data_len,
                     uint8_t *stream_out, uint8_t tag_out[8],
                     uint8_t t_raw[16])
{
    uint8_t rk[AES_NB * (AES_NR + 1u)][4];
    uint8_t a0[16];
    uint8_t s0[16];
    unsigned i;

    aes128_expand_key(key, rk);
    ccm_cbc_mac(&rk[0][0], nonce13, aad, aad_len, data, data_len, t_raw);
    ccm_ctr_block(nonce13, 0u, a0);
    aes_rounds(&rk[0][0], a0, s0);
    for (i = 0; i < 8u; i++) {
        tag_out[i] = (uint8_t)(t_raw[i] ^ s0[i]);
    }
    ccm_ctr_xor(&rk[0][0], nonce13, data, data_len, stream_out);
    mem_scrub(s0, 16u);
    mem_scrub(&rk[0][0], sizeof(rk));
}

int wifi_ccmp_ccm_encrypt(const uint8_t key[16],
                          const uint8_t nonce13[13],
                          const uint8_t *aad, size_t aad_len,
                          const uint8_t *pt, size_t pt_len,
                          uint8_t *ct_out, size_t ct_cap,
                          uint8_t mic_out[8])
{
    uint8_t t[16];
    int rc;

    if (key == NULL || nonce13 == NULL || mic_out == NULL ||
        (pt == NULL && pt_len != 0u) || (ct_out == NULL && pt_len != 0u)) {
        return WIFI_CCMP_ERR_ARG;
    }
    rc = ccm_check_args(aad, aad_len, pt_len, ct_cap);
    if (rc != WIFI_CCMP_OK) {
        return rc;
    }
    ccm_core(key, nonce13, aad, aad_len, pt, pt_len, ct_out, mic_out, t);
    mem_scrub(t, 16u);
    return WIFI_CCMP_OK;
}

int wifi_ccmp_ccm_decrypt_verify(const uint8_t key[16],
                                 const uint8_t nonce13[13],
                                 const uint8_t *aad, size_t aad_len,
                                 const uint8_t *ct, size_t ct_len,
                                 const uint8_t mic[8],
                                 uint8_t *pt_out, size_t pt_cap)
{
    int rc;

    if (key == NULL || nonce13 == NULL || mic == NULL ||
        (ct == NULL && ct_len != 0u) || (pt_out == NULL && ct_len != 0u)) {
        return WIFI_CCMP_ERR_ARG;
    }
    rc = ccm_check_args(aad, aad_len, ct_len, pt_cap);
    if (rc != WIFI_CCMP_OK) {
        return rc;
    }
    /* CCM decrypt: CTR-decrypt first, then MAC over the decrypted
     * PLAINTEXT (SP 800-38C); the tag is masked with S_0 and compared in
     * constant time. The plaintext streams into pt_out while it is
     * produced, so a tag mismatch scrubs it below. */
    {
        uint8_t rk[AES_NB * (AES_NR + 1u)][4];
        uint8_t t[16];
        uint8_t a0[16];
        uint8_t s0[16];
        uint8_t tag[8];
        unsigned i;

        aes128_expand_key(key, rk);
        ccm_ctr_xor(&rk[0][0], nonce13, ct, ct_len, pt_out);
        ccm_cbc_mac(&rk[0][0], nonce13, aad, aad_len, pt_out, ct_len, t);
        ccm_ctr_block(nonce13, 0u, a0);
        aes_rounds(&rk[0][0], a0, s0);
        for (i = 0; i < 8u; i++) {
            tag[i] = (uint8_t)(t[i] ^ s0[i]);
        }
        rc = ct_equal(tag, mic, 8u) ? WIFI_CCMP_OK : WIFI_CCMP_ERR_MIC;
        if (rc != WIFI_CCMP_OK) {
            mem_zero(pt_out, ct_len); /* scrub the streamed plaintext */
        }
        mem_scrub(t, 16u);
        mem_scrub(s0, 16u);
        mem_scrub(tag, 8u);
        mem_scrub(&rk[0][0], sizeof(rk));
    }
    return rc;
}

/* ------------------------------------------------------------------ */
/* Packet number and CCMP header codec                                 */
/* ------------------------------------------------------------------ */

int wifi_ccmp_pn64_to_bytes(uint64_t pn64, uint8_t pn[6])
{
    unsigned i;

    if (pn == NULL) {
        return WIFI_CCMP_ERR_ARG;
    }
    if (pn64 >= (1ULL << 48)) {
        return WIFI_CCMP_ERR_ARG;
    }
    for (i = 0; i < WIFI_CCMP_PN_LEN; i++) {
        pn[WIFI_CCMP_PN_LEN - 1u - i] = (uint8_t)(pn64 >> (8u * i));
    }
    return WIFI_CCMP_OK;
}

int wifi_ccmp_pn_bytes_to_u64(const uint8_t pn[6], uint64_t *out_pn64)
{
    uint64_t v = 0u;
    unsigned i;

    if (pn == NULL || out_pn64 == NULL) {
        return WIFI_CCMP_ERR_ARG;
    }
    for (i = 0; i < WIFI_CCMP_PN_LEN; i++) {
        v = (v << 8) | pn[i];
    }
    *out_pn64 = v;
    return WIFI_CCMP_OK;
}

int wifi_ccmp_pack_ccmp_hdr(const uint8_t pn[6], uint8_t key_id,
                            uint8_t hdr8[8])
{
    if (pn == NULL || hdr8 == NULL) {
        return WIFI_CCMP_ERR_ARG;
    }
    if (key_id > 3u) {
        return WIFI_CCMP_ERR_ARG;
    }
    hdr8[0] = pn[5];
    hdr8[1] = pn[4];
    hdr8[2] = 0x00u;
    hdr8[3] = (uint8_t)(0x20u | (uint8_t)(key_id << 6));
    hdr8[4] = pn[3];
    hdr8[5] = pn[2];
    hdr8[6] = pn[1];
    hdr8[7] = pn[0];
    return WIFI_CCMP_OK;
}

void wifi_ccmp_unpack_ccmp_hdr(const uint8_t hdr8[8], uint8_t pn[6])
{
    pn[0] = hdr8[7];
    pn[1] = hdr8[6];
    pn[2] = hdr8[5];
    pn[3] = hdr8[4];
    pn[4] = hdr8[1];
    pn[5] = hdr8[0];
}

/* ------------------------------------------------------------------ */
/* 802.11 AAD and CCM nonce construction                              */
/* ------------------------------------------------------------------ */

/* Shared 802.11 MAC header length/layout derivation from the frame
 * control field. len must be >= hdrlen on return. */
static int frame_header_layout(const uint8_t *frame, size_t len,
                               uint16_t *out_fc, bool *out_a4, bool *out_qos,
                               size_t *out_hdrlen)
{
    uint16_t fc;
    bool a4;
    bool qos;
    size_t hdrlen;

    if (len < 24u) {
        return WIFI_CCMP_ERR_LEN;
    }
    fc = (uint16_t)frame[0] | ((uint16_t)frame[1] << 8);
    a4 = (fc & (FC_TODS | FC_FROMDS)) == (FC_TODS | FC_FROMDS);
    /* ieee80211_is_data_qos: type == data AND subtype QoS bit set. */
    qos = (fc & (FC_FTYPE_MASK | STYPE_QOS_DATA)) == FC_FTYPE_DATA_QOS;
    hdrlen = 24u + (a4 ? 6u : 0u) + (qos ? 2u : 0u);
    if (len < hdrlen) {
        return WIFI_CCMP_ERR_LEN;
    }
    *out_fc = fc;
    *out_a4 = a4;
    *out_qos = qos;
    *out_hdrlen = hdrlen;
    return WIFI_CCMP_OK;
}

int wifi_ccmp_build_aad_nonce(const uint8_t *frame, size_t len,
                              const uint8_t pn[6],
                              bool spp_amsdu, uint8_t out_aad[32],
                              uint32_t *out_aad_len,
                              uint8_t out_nonce13[13],
                              size_t *out_hdrlen, bool *out_is_mgmt,
                              uint8_t *out_qos_tid)
{
    uint16_t fc;
    bool mgmt;
    bool a4;
    bool qos;
    size_t hdrlen;
    size_t qc_off;
    uint8_t qos_tid;
    uint16_t mask;
    size_t aad_len;

    if (frame == NULL || pn == NULL || out_aad == NULL ||
        out_aad_len == NULL || out_nonce13 == NULL || out_hdrlen == NULL) {
        return WIFI_CCMP_ERR_ARG;
    }
    if (frame_header_layout(frame, len, &fc, &a4, &qos, &hdrlen) !=
        WIFI_CCMP_OK) {
        return WIFI_CCMP_ERR_LEN;
    }
    mgmt = (fc & FC_FTYPE_MASK) == 0x0000u;

    qc_off = a4 ? 30u : 24u;
    qos_tid = qos ? (uint8_t)(frame[qc_off] & QOS_CTL_TID_MASK) : 0x00u;
    if (qos && spp_amsdu && (frame[qc_off] & QOS_CTL_A_MSDU_PRESENT) != 0u) {
        qos_tid |= QOS_CTL_A_MSDU_PRESENT;
    }

    /* mask_fc: clear the per-transmission variable bits, force Protected. */
    mask = fc;
    mask = (uint16_t)(mask & (uint16_t)~(FC_RETRY | FC_PM | FC_MOREDATA));
    if (!mgmt) {
        mask = (uint16_t)(mask & (uint16_t)~0x0070u);
    }
    mask |= FC_PROTECTED;
    if (qos) {
        mask = (uint16_t)(mask & (uint16_t)~FC_ORDER);
    }

    aad_len = 22u;
    out_aad[0] = (uint8_t)(mask & 0xffu);
    out_aad[1] = (uint8_t)(mask >> 8);
    mem_copy(&out_aad[2], &frame[4], 18u); /* A1 A2 A3 */
    out_aad[20] = (uint8_t)(frame[22] & SCTL_FRAG);
    out_aad[21] = 0x00u;
    if (a4) {
        mem_copy(&out_aad[22], &frame[24], 6u); /* A4 */
        aad_len += 6u;
    }
    if (qos) {
        out_aad[aad_len] = qos_tid;
        out_aad[aad_len + 1u] = 0x00u;
        aad_len += 2u;
    }
    mem_zero(&out_aad[aad_len], WIFI_CCMP_AAD_CAP - aad_len);

    out_nonce13[0] = (uint8_t)(qos_tid | (mgmt ? NONCE_FLAG_MGMT : 0x00u));
    mem_copy(&out_nonce13[1], &frame[10], 6u); /* A2 */
    mem_copy(&out_nonce13[7], pn, 6u);         /* big-endian PN */

    *out_aad_len = (uint32_t)aad_len;
    *out_hdrlen = hdrlen;
    if (out_is_mgmt != NULL) {
        *out_is_mgmt = mgmt;
    }
    if (out_qos_tid != NULL) {
        *out_qos_tid = qos_tid;
    }
    return WIFI_CCMP_OK;
}

/* ------------------------------------------------------------------ */
/* Frame-level encapsulation / decapsulation                           */
/* ------------------------------------------------------------------ */

int wifi_ccmp_encrypt_frame(const uint8_t key[16], uint64_t tx_pn64,
                            uint8_t key_id, bool spp_amsdu,
                            const uint8_t *frame_in, size_t frame_in_len,
                            uint8_t *frame_out, size_t out_cap,
                            size_t *out_frame_len)
{
    uint8_t pn[6];
    uint8_t aad[WIFI_CCMP_AAD_CAP];
    uint8_t nonce13[13];
    uint32_t aad_len;
    size_t hdrlen;
    size_t pt_len;
    uint8_t *hdr_pos;
    uint8_t mic[WIFI_CCMP_MIC_LEN];
    int rc;

    if (key == NULL || frame_in == NULL || frame_out == NULL ||
        out_frame_len == NULL) {
        return WIFI_CCMP_ERR_ARG;
    }
    if (key_id > 3u) {
        return WIFI_CCMP_ERR_ARG;
    }
    rc = wifi_ccmp_pn64_to_bytes(tx_pn64, pn);
    if (rc != WIFI_CCMP_OK) {
        return rc;
    }
    rc = wifi_ccmp_build_aad_nonce(frame_in, frame_in_len, pn, spp_amsdu, aad,
                                   &aad_len, nonce13, &hdrlen, NULL, NULL);
    if (rc != WIFI_CCMP_OK) {
        return rc;
    }
    pt_len = frame_in_len - hdrlen;
    if (pt_len > WIFI_CCMP_MAX_PAYLOAD) {
        return WIFI_CCMP_ERR_LEN;
    }
    if (out_cap < frame_in_len + 2u * WIFI_CCMP_HDR_LEN) {
        return WIFI_CCMP_ERR_CAP;
    }

    /* MAC header with the Protected bit forced on (wpa.c:503
     * ieee80211_tx_set_protected). */
    mem_copy(frame_out, frame_in, hdrlen);
    frame_out[1] = (uint8_t)(frame_out[1] | 0x40u);
    hdr_pos = &frame_out[hdrlen];
    (void)wifi_ccmp_pack_ccmp_hdr(pn, key_id, hdr_pos);
    rc = wifi_ccmp_ccm_encrypt(key, nonce13, aad, aad_len,
                               &frame_in[hdrlen], pt_len,
                               &hdr_pos[WIFI_CCMP_HDR_LEN], out_cap - hdrlen - WIFI_CCMP_HDR_LEN,
                               mic);
    if (rc != WIFI_CCMP_OK) {
        return rc;
    }
    mem_copy(&hdr_pos[WIFI_CCMP_HDR_LEN + pt_len], mic, WIFI_CCMP_MIC_LEN);
    *out_frame_len = frame_in_len + WIFI_CCMP_HDR_LEN + WIFI_CCMP_MIC_LEN;
    return WIFI_CCMP_OK;
}

void wifi_ccmp_rx_init(wifi_ccmp_rx_ctx_t *ctx)
{
    mem_zero(&ctx->last_pn[0], WIFI_CCMP_PN_LEN);
    ctx->pn_valid = false;
    ctx->replay_drops = 0u;
    ctx->mic_fail_drops = 0u;
}

int wifi_ccmp_decrypt_frame(wifi_ccmp_rx_ctx_t *ctx,
                            const uint8_t key[16],
                            bool spp_amsdu, bool allow_same_pn,
                            const uint8_t *frame_in, size_t frame_in_len,
                            uint8_t *frame_out, size_t out_cap,
                            size_t *out_plain_len)
{
    uint8_t pn[6];
    uint8_t aad[WIFI_CCMP_AAD_CAP];
    uint8_t nonce13[13];
    uint32_t aad_len;
    uint16_t fc;
    bool a4;
    bool qos;
    size_t hdrlen;
    size_t ct_len;
    int rc;

    if (ctx == NULL || key == NULL || frame_in == NULL || frame_out == NULL ||
        out_plain_len == NULL) {
        return WIFI_CCMP_ERR_ARG;
    }
    *out_plain_len = 0u;

    /* Derive hdrlen first so the CCMP header (and thus the PN) can be
     * located before any AAD/nonce construction. */
    rc = frame_header_layout(frame_in, frame_in_len, &fc, &a4, &qos, &hdrlen);
    if (rc != WIFI_CCMP_OK) {
        return rc;
    }
    if (frame_in_len < hdrlen + WIFI_CCMP_HDR_LEN + WIFI_CCMP_MIC_LEN) {
        return WIFI_CCMP_ERR_LEN;
    }
    ct_len = frame_in_len - hdrlen - WIFI_CCMP_HDR_LEN - WIFI_CCMP_MIC_LEN;
    if (ct_len > WIFI_CCMP_MAX_PAYLOAD) {
        return WIFI_CCMP_ERR_LEN;
    }
    /* Capacity check BEFORE any state change or output write. */
    if (out_cap < hdrlen + ct_len) {
        return WIFI_CCMP_ERR_CAP;
    }

    /* Replay gate before touching any crypto or state (wpa.c:553-563). */
    wifi_ccmp_unpack_ccmp_hdr(&frame_in[hdrlen], pn);
    if (ctx->pn_valid) {
        int cmp = pn_cmp(pn, ctx->last_pn);
        if ((cmp < 0) || (cmp == 0 && !allow_same_pn)) {
            ctx->replay_drops++;
            return WIFI_CCMP_ERR_REPLAY;
        }
    }

    rc = wifi_ccmp_build_aad_nonce(frame_in, frame_in_len, pn, spp_amsdu, aad,
                                   &aad_len, nonce13, &hdrlen, NULL,
                                   NULL);
    if (rc != WIFI_CCMP_OK) {
        return rc;
    }
    /* MIC at the tail; CCMP header right after the MAC header. */
    rc = wifi_ccmp_ccm_decrypt_verify(key, nonce13, aad, aad_len,
                                      &frame_in[hdrlen + WIFI_CCMP_HDR_LEN],
                                      ct_len,
                                      &frame_in[frame_in_len - WIFI_CCMP_MIC_LEN],
                                      &frame_out[hdrlen], out_cap - hdrlen);
    if (rc != WIFI_CCMP_OK) {
        if (rc == WIFI_CCMP_ERR_MIC) {
            ctx->mic_fail_drops++;
        }
        return rc;
    }

    /* Verified: advance the PN window last (wpa.c:580). */
    mem_copy(ctx->last_pn, pn, WIFI_CCMP_PN_LEN);
    ctx->pn_valid = true;
    mem_copy(frame_out, frame_in, hdrlen);
    *out_plain_len = hdrlen + ct_len;
    return WIFI_CCMP_OK;
}
