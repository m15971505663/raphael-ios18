/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Pure-host WPA2-PSK (CCMP-128) four-way handshake core implementation.
 *
 * Reference mechanism (independent rewrite, no hostap code copied):
 * wpa_supplicant 2.11 pinned commit d945ddd368085f255e68328f2d3b020ceea359af
 *   - src/common/wpa_common.h:19-240   lengths, key_info bits, key struct
 *   - src/common/eapol_common.h:36-50  EAPOL version 2 / EAPOL_KEY / RSN
 *   - src/common/wpa_common.c:393-437  wpa_pmk_to_ptk (76B PRF data, min/max
 *                                      lexicographic ordering)
 *   - src/crypto/sha1-prf.c:29-69      PRF with counter from 0
 *   - src/common/wpa.c:3648-3905       EAPOL-Key RX parsing / msg dispatch
 *   - src/common/wpa.c:610-621,2266-2290  msg2/msg4 construction
 *
 * Strict deviations from upstream (documented in README.md): trailing
 * garbage after EAPOL-Key is rejected instead of ignored, only EAPOL
 * version 2 and key_info type HMAC_SHA1_AES (2) are accepted, and an
 * initial msg3 without a 16-byte GTK KDE is refused.
 *
 * Freestanding C11: no libc, no allocation, no recursion, no mutable
 * globals. Sensitive stack buffers are burned with volatile byte writes
 * before return so dead stores cannot be eliminated.
 */
#include "wifi_wpa2.h"

/* ------------------------------------------------------------------ */
/* Small helpers (no libc)                                             */
/* ------------------------------------------------------------------ */

/* Volatile byte loop: the compiler must not turn this into memset() and
 * must not remove the stores as dead (used on key material). */
static void burn(void *ptr, size_t len)
{
    volatile uint8_t *p = (volatile uint8_t *)ptr;

    while (len-- > 0) {
        *p++ = 0u;
    }
}

static void copy_bytes(uint8_t *dst, const uint8_t *src, size_t len)
{
    size_t i;

    for (i = 0; i < len; ++i) {
        dst[i] = src[i];
    }
}

static bool bytes_equal(const uint8_t *a, const uint8_t *b, size_t len)
{
    size_t i;

    for (i = 0; i < len; ++i) {
        if (a[i] != b[i]) {
            return false;
        }
    }
    return true;
}

/* Constant-time equality: fixed-length XOR accumulation, no early exit. */
static bool constant_time_equal(const uint8_t *a, const uint8_t *b, size_t len)
{
    uint8_t diff = 0u;
    size_t i;

    for (i = 0; i < len; ++i) {
        diff |= (uint8_t)(a[i] ^ b[i]);
    }
    return diff == 0u;
}

static void zero_bytes(uint8_t *dst, size_t len)
{
    size_t i;

    for (i = 0; i < len; ++i) {
        dst[i] = 0u;
    }
}

static uint16_t load_be16(const uint8_t *p)
{
    return (uint16_t)(((uint16_t)p[0] << 8) | (uint16_t)p[1]);
}

static uint16_t load_le16(const uint8_t *p)
{
    return (uint16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8));
}

static void store_be16(uint8_t *p, uint16_t v)
{
    p[0] = (uint8_t)(v >> 8);
    p[1] = (uint8_t)v;
}

/* Big-endian 32-bit load used by SHA-1 message word assembly. */
static uint32_t load_be32(const uint8_t *p)
{
    return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) |
           ((uint32_t)p[2] << 8) | (uint32_t)p[3];
}

/* ------------------------------------------------------------------ */
/* SHA-1 (FIPS 180-1 / RFC 3174)                                       */
/* ------------------------------------------------------------------ */

void wifi_wpa2_sha1_init(struct wifi_wpa2_sha1_ctx *ctx)
{
    ctx->state[0] = 0x67452301u;
    ctx->state[1] = 0xEFCDAB89u;
    ctx->state[2] = 0x98BADCFEu;
    ctx->state[3] = 0x10325476u;
    ctx->state[4] = 0xC3D2E1F0u;
    ctx->bits = 0u;
    ctx->used = 0u;
}

static void sha1_compress(uint32_t state[5], const uint8_t block[64])
{
    uint32_t w[80];
    uint32_t a, b, c, d, e;
    uint32_t t;
    int i;

    for (i = 0; i < 16; ++i) {
        w[i] = load_be32(&block[i * 4u]);
    }
    for (i = 16; i < 80; ++i) {
        t = w[i - 3] ^ w[i - 8] ^ w[i - 14] ^ w[i - 16];
        w[i] = (t << 1) | (t >> 31);
    }

    a = state[0];
    b = state[1];
    c = state[2];
    d = state[3];
    e = state[4];

    for (i = 0; i < 80; ++i) {
        uint32_t f;
        uint32_t k;

        if (i < 20) {
            f = (b & c) | ((~b) & d);
            k = 0x5A827999u;
        } else if (i < 40) {
            f = b ^ c ^ d;
            k = 0x6ED9EBA1u;
        } else if (i < 60) {
            f = (b & c) | (b & d) | (c & d);
            k = 0x8F1BBCDCu;
        } else {
            f = b ^ c ^ d;
            k = 0xCA62C1D6u;
        }
        t = ((a << 5) | (a >> 27)) + f + e + k + w[i];
        e = d;
        d = c;
        c = (b << 30) | (b >> 2);
        b = a;
        a = t;
    }

    state[0] += a;
    state[1] += b;
    state[2] += c;
    state[3] += d;
    state[4] += e;
}

void wifi_wpa2_sha1_update(struct wifi_wpa2_sha1_ctx *ctx, const uint8_t *data,
                           size_t len)
{
    ctx->bits += (uint64_t)len * 8u;

    if (ctx->used > 0u) {
        size_t take = 64u - ctx->used;

        if (take > len) {
            take = len;
        }
        copy_bytes(&ctx->block[ctx->used], data, take);
        ctx->used += take;
        data += take;
        len -= take;
        if (ctx->used == 64u) {
            sha1_compress(ctx->state, ctx->block);
            ctx->used = 0u;
        }
    }
    while (len >= 64u) {
        sha1_compress(ctx->state, data);
        data += 64u;
        len -= 64u;
    }
    if (len > 0u) {
        copy_bytes(ctx->block, data, len);
        ctx->used = len;
    }
}

void wifi_wpa2_sha1_final(struct wifi_wpa2_sha1_ctx *ctx,
                          uint8_t out[WIFI_WPA2_SHA1_DIGEST_LEN])
{
    uint64_t bits = ctx->bits;
    uint8_t pad;
    uint8_t len_bytes[8];
    int i;
    int j;

    pad = 0x80u;
    wifi_wpa2_sha1_update(ctx, &pad, 1u);
    pad = 0x00u;
    while (ctx->used != 56u) {
        wifi_wpa2_sha1_update(ctx, &pad, 1u);
    }
    /* 64-bit big-endian bit length. */
    for (j = 0; j < 8; ++j) {
        len_bytes[j] = (uint8_t)(bits >> (56 - 8 * j));
    }
    wifi_wpa2_sha1_update(ctx, len_bytes, 8u);

    for (i = 0; i < 5; ++i) {
        out[i * 4u] = (uint8_t)(ctx->state[i] >> 24);
        out[i * 4u + 1u] = (uint8_t)(ctx->state[i] >> 16);
        out[i * 4u + 2u] = (uint8_t)(ctx->state[i] >> 8);
        out[i * 4u + 3u] = (uint8_t)ctx->state[i];
    }
    burn(ctx, sizeof(*ctx));
}

/* ------------------------------------------------------------------ */
/* HMAC-SHA1 (RFC 2104, block size 64)                                 */
/* ------------------------------------------------------------------ */

enum wifi_wpa2_status wifi_wpa2_hmac_sha1_init(struct wifi_wpa2_hmac_sha1_ctx *ctx,
                                               const uint8_t *key, size_t key_len)
{
    uint8_t key_block[64];
    uint8_t key_digest[20];
    uint8_t ipad[64];
    uint8_t opad[64];
    size_t i;

    if (ctx == NULL || key == NULL || key_len == 0u) {
        return WIFI_WPA2_ERR_ARGUMENT;
    }

    zero_bytes(key_block, sizeof(key_block));
    if (key_len > WIFI_WPA2_SHA1_BLOCK_LEN) {
        /* RFC 2104: keys longer than the block size are first hashed. */
        struct wifi_wpa2_sha1_ctx sha;

        wifi_wpa2_sha1_init(&sha);
        wifi_wpa2_sha1_update(&sha, key, key_len);
        wifi_wpa2_sha1_final(&sha, key_digest);
        copy_bytes(key_block, key_digest, sizeof(key_digest));
        burn(key_digest, sizeof(key_digest));
    } else {
        copy_bytes(key_block, key, key_len);
    }

    for (i = 0; i < 64u; ++i) {
        ipad[i] = (uint8_t)(key_block[i] ^ 0x36u);
        opad[i] = (uint8_t)(key_block[i] ^ 0x5cu);
    }

    wifi_wpa2_sha1_init(&ctx->inner);
    wifi_wpa2_sha1_update(&ctx->inner, ipad, sizeof(ipad));
    wifi_wpa2_sha1_init(&ctx->outer);
    wifi_wpa2_sha1_update(&ctx->outer, opad, sizeof(opad));

    burn(key_block, sizeof(key_block));
    burn(ipad, sizeof(ipad));
    burn(opad, sizeof(opad));
    return WIFI_WPA2_OK;
}

void wifi_wpa2_hmac_sha1_update(struct wifi_wpa2_hmac_sha1_ctx *ctx,
                                const uint8_t *data, size_t data_len)
{
    wifi_wpa2_sha1_update(&ctx->inner, data, data_len);
}

void wifi_wpa2_hmac_sha1_final(struct wifi_wpa2_hmac_sha1_ctx *ctx,
                               uint8_t out[WIFI_WPA2_SHA1_DIGEST_LEN])
{
    uint8_t inner_digest[WIFI_WPA2_SHA1_DIGEST_LEN];

    wifi_wpa2_sha1_final(&ctx->inner, inner_digest);
    wifi_wpa2_sha1_update(&ctx->outer, inner_digest, sizeof(inner_digest));
    wifi_wpa2_sha1_final(&ctx->outer, out);
    burn(inner_digest, sizeof(inner_digest));
}

enum wifi_wpa2_status wifi_wpa2_hmac_sha1(const uint8_t *key, size_t key_len,
                                          const uint8_t *data, size_t data_len,
                                          uint8_t out[WIFI_WPA2_SHA1_DIGEST_LEN])
{
    struct wifi_wpa2_hmac_sha1_ctx ctx;
    enum wifi_wpa2_status res;

    if (data == NULL && data_len != 0u) {
        return WIFI_WPA2_ERR_ARGUMENT;
    }
    res = wifi_wpa2_hmac_sha1_init(&ctx, key, key_len);
    if (res != WIFI_WPA2_OK) {
        return res;
    }
    if (data_len > 0u) {
        wifi_wpa2_hmac_sha1_update(&ctx, data, data_len);
    }
    wifi_wpa2_hmac_sha1_final(&ctx, out);
    return WIFI_WPA2_OK;
}

/* ------------------------------------------------------------------ */
/* PRF (wpa_supplicant sha1-prf.c mechanism)                           */
/* ------------------------------------------------------------------ */

enum wifi_wpa2_status wifi_wpa2_prf_sha1(const uint8_t *key, size_t key_len,
                                         const uint8_t *label, size_t label_len,
                                         const uint8_t *data, size_t data_len,
                                         uint8_t *out, size_t out_len)
{
    size_t pos = 0u;
    uint8_t counter = 0u;
    uint8_t digest[WIFI_WPA2_SHA1_DIGEST_LEN];

    if (key == NULL || key_len == 0u || label == NULL || label_len == 0u ||
        (data == NULL && data_len != 0u) || out == NULL || out_len == 0u) {
        return WIFI_WPA2_ERR_ARGUMENT;
    }

    while (pos < out_len) {
        struct wifi_wpa2_hmac_sha1_ctx ctx;
        enum wifi_wpa2_status res;
        size_t take;

        res = wifi_wpa2_hmac_sha1_init(&ctx, key, key_len);
        if (res != WIFI_WPA2_OK) {
            burn(digest, sizeof(digest));
            return res;
        }
        wifi_wpa2_hmac_sha1_update(&ctx, label, label_len);
        if (data_len > 0u) {
            wifi_wpa2_hmac_sha1_update(&ctx, data, data_len);
        }
        wifi_wpa2_hmac_sha1_update(&ctx, &counter, 1u);
        wifi_wpa2_hmac_sha1_final(&ctx, digest);

        take = out_len - pos;
        if (take > sizeof(digest)) {
            take = sizeof(digest);
        }
        copy_bytes(&out[pos], digest, take);
        pos += take;
        ++counter;
    }
    burn(digest, sizeof(digest));
    return WIFI_WPA2_OK;
}

/* ------------------------------------------------------------------ */
/* PBKDF2-HMAC-SHA1 (RFC 2898)                                         */
/* ------------------------------------------------------------------ */

static bool passphrase_ok(const uint8_t *pass, size_t len)
{
    size_t i;

    if (len < WIFI_WPA2_PASSPHRASE_MIN_LEN || len > WIFI_WPA2_PASSPHRASE_MAX_LEN) {
        return false;
    }
    for (i = 0; i < len; ++i) {
        if (pass[i] < 0x20u || pass[i] > 0x7Eu) {
            return false;
        }
    }
    return true;
}

enum wifi_wpa2_status wifi_wpa2_pbkdf2_sha1(const uint8_t *password,
                                            size_t password_len,
                                            const uint8_t *salt, size_t salt_len,
                                            uint32_t iterations, uint8_t *out,
                                            size_t out_len)
{
    uint8_t u[WIFI_WPA2_SHA1_DIGEST_LEN];
    uint8_t acc[WIFI_WPA2_SHA1_DIGEST_LEN];
    uint8_t salt_block[WIFI_WPA2_MAX_KEY_DATA];
    size_t blocks;
    size_t block;

    if (password == NULL || salt == NULL || out == NULL || iterations == 0u) {
        return WIFI_WPA2_ERR_ARGUMENT;
    }
    if (!passphrase_ok(password, password_len)) {
        return WIFI_WPA2_ERR_ARGUMENT;
    }
    if (salt_len == 0u || salt_len > WIFI_WPA2_MAX_KEY_DATA) {
        return WIFI_WPA2_ERR_ARGUMENT;
    }
    if (out_len == 0u || out_len > WIFI_WPA2_PBKDF2_MAX_OUT_LEN) {
        return WIFI_WPA2_ERR_ARGUMENT;
    }

    blocks = (out_len + WIFI_WPA2_SHA1_DIGEST_LEN - 1u) /
             WIFI_WPA2_SHA1_DIGEST_LEN;

    for (block = 1u; block <= blocks; ++block) {
        struct wifi_wpa2_hmac_sha1_ctx ctx;
        enum wifi_wpa2_status res;
        uint32_t iter;
        size_t i;

        /* U_1 = PRF(P, S || INT_MSB_BE(i)) */
        copy_bytes(salt_block, salt, salt_len);
        salt_block[salt_len] = (uint8_t)(block >> 24);
        salt_block[salt_len + 1u] = (uint8_t)(block >> 16);
        salt_block[salt_len + 2u] = (uint8_t)(block >> 8);
        salt_block[salt_len + 3u] = (uint8_t)block;

        res = wifi_wpa2_hmac_sha1_init(&ctx, password, password_len);
        if (res != WIFI_WPA2_OK) {
            burn(salt_block, sizeof(salt_block));
            return res;
        }
        wifi_wpa2_hmac_sha1_update(&ctx, salt_block, salt_len + 4u);
        wifi_wpa2_hmac_sha1_final(&ctx, u);
        copy_bytes(acc, u, sizeof(acc));

        /* U_j = PRF(P, U_{j-1}); T_i = U_1 XOR ... XOR U_c. */
        for (iter = 1u; iter < iterations; ++iter) {
            res = wifi_wpa2_hmac_sha1(password, password_len, u, sizeof(u), u);
            if (res != WIFI_WPA2_OK) {
                burn(u, sizeof(u));
                burn(acc, sizeof(acc));
                burn(salt_block, sizeof(salt_block));
                return res;
            }
            for (i = 0; i < sizeof(acc); ++i) {
                acc[i] = (uint8_t)(acc[i] ^ u[i]);
            }
        }

        {
            size_t off = (block - 1u) * WIFI_WPA2_SHA1_DIGEST_LEN;
            size_t take = out_len - off;

            if (take > sizeof(acc)) {
                take = sizeof(acc);
            }
            copy_bytes(&out[off], acc, take);
        }
        burn(u, sizeof(u));
        burn(acc, sizeof(acc));
    }
    burn(salt_block, sizeof(salt_block));
    return WIFI_WPA2_OK;
}

enum wifi_wpa2_status wifi_wpa2_pmk_from_passphrase(const uint8_t *passphrase,
                                                    size_t passphrase_len,
                                                    const uint8_t *ssid,
                                                    size_t ssid_len,
                                                    uint8_t pmk[WIFI_WPA2_PMK_LEN])
{
    if (pmk == NULL) {
        return WIFI_WPA2_ERR_ARGUMENT;
    }
    if (ssid == NULL || ssid_len < WIFI_WPA2_SSID_MIN_LEN ||
        ssid_len > WIFI_WPA2_SSID_MAX_LEN) {
        return WIFI_WPA2_ERR_ARGUMENT;
    }
    return wifi_wpa2_pbkdf2_sha1(passphrase, passphrase_len, ssid, ssid_len,
                                 WIFI_WPA2_PBKDF2_ITERATIONS, pmk,
                                 WIFI_WPA2_PMK_LEN);
}

/* ------------------------------------------------------------------ */
/* AES-128 decrypt (FIPS-197 InvCipher; encryption is not required)     */
/* ------------------------------------------------------------------ */

static const uint8_t aes_sbox[256] = {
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

static const uint8_t aes_inv_sbox[256] = {
    0x52, 0x09, 0x6a, 0xd5, 0x30, 0x36, 0xa5, 0x38, 0xbf, 0x40, 0xa3, 0x9e,
    0x81, 0xf3, 0xd7, 0xfb, 0x7c, 0xe3, 0x39, 0x82, 0x9b, 0x2f, 0xff, 0x87,
    0x34, 0x8e, 0x43, 0x44, 0xc4, 0xde, 0xe9, 0xcb, 0x54, 0x7b, 0x94, 0x32,
    0xa6, 0xc2, 0x23, 0x3d, 0xee, 0x4c, 0x95, 0x0b, 0x42, 0xfa, 0xc3, 0x4e,
    0x08, 0x2e, 0xa1, 0x66, 0x28, 0xd9, 0x24, 0xb2, 0x76, 0x5b, 0xa2, 0x49,
    0x6d, 0x8b, 0xd1, 0x25, 0x72, 0xf8, 0xf6, 0x64, 0x86, 0x68, 0x98, 0x16,
    0xd4, 0xa4, 0x5c, 0xcc, 0x5d, 0x65, 0xb6, 0x92, 0x6c, 0x70, 0x48, 0x50,
    0xfd, 0xed, 0xb9, 0xda, 0x5e, 0x15, 0x46, 0x57, 0xa7, 0x8d, 0x9d, 0x84,
    0x90, 0xd8, 0xab, 0x00, 0x8c, 0xbc, 0xd3, 0x0a, 0xf7, 0xe4, 0x58, 0x05,
    0xb8, 0xb3, 0x45, 0x06, 0xd0, 0x2c, 0x1e, 0x8f, 0xca, 0x3f, 0x0f, 0x02,
    0xc1, 0xaf, 0xbd, 0x03, 0x01, 0x13, 0x8a, 0x6b, 0x3a, 0x91, 0x11, 0x41,
    0x4f, 0x67, 0xdc, 0xea, 0x97, 0xf2, 0xcf, 0xce, 0xf0, 0xb4, 0xe6, 0x73,
    0x96, 0xac, 0x74, 0x22, 0xe7, 0xad, 0x35, 0x85, 0xe2, 0xf9, 0x37, 0xe8,
    0x1c, 0x75, 0xdf, 0x6e, 0x47, 0xf1, 0x1a, 0x71, 0x1d, 0x29, 0xc5, 0x89,
    0x6f, 0xb7, 0x62, 0x0e, 0xaa, 0x18, 0xbe, 0x1b, 0xfc, 0x56, 0x3e, 0x4b,
    0xc6, 0xd2, 0x79, 0x20, 0x9a, 0xdb, 0xc0, 0xfe, 0x78, 0xcd, 0x5a, 0xf4,
    0x1f, 0xdd, 0xa8, 0x33, 0x88, 0x07, 0xc7, 0x31, 0xb1, 0x12, 0x10, 0x59,
    0x27, 0x80, 0xec, 0x5f, 0x60, 0x51, 0x7f, 0xa9, 0x19, 0xb5, 0x4a, 0x0d,
    0x2d, 0xe5, 0x7a, 0x9f, 0x93, 0xc9, 0x9c, 0xef, 0xa0, 0xe0, 0x3b, 0x4d,
    0xae, 0x2a, 0xf5, 0xb0, 0xc8, 0xeb, 0xbb, 0x3c, 0x83, 0x53, 0x99, 0x61,
    0x17, 0x2b, 0x04, 0x7e, 0xba, 0x77, 0xd6, 0x26, 0xe1, 0x69, 0x14, 0x63,
    0x55, 0x21, 0x0c, 0x7d
};

/* GF(2^8) multiply with the AES reduction polynomial x^8+x^4+x^3+x+1. */
static uint8_t gf_mul(uint8_t x, uint8_t y)
{
    uint8_t result = 0u;
    uint8_t a = x;
    uint8_t b = y;
    int i;

    for (i = 0; i < 8; ++i) {
        if ((b & 0x01u) != 0u) {
            result = (uint8_t)(result ^ a);
        }
        if ((a & 0x80u) != 0u) {
            a = (uint8_t)((uint8_t)(a << 1) ^ 0x1bu);
        } else {
            a = (uint8_t)(a << 1);
        }
        b = (uint8_t)(b >> 1);
    }
    return result;
}

/* Expand a 128-bit key into the 11 round keys (FIPS-197 key expansion). */
static void aes128_key_expand(const uint8_t key[16], uint8_t rk[11][16])
{
    uint8_t w[44][4];
    uint8_t rcon = 0x01u;
    int i;
    int j;

    for (i = 0; i < 4; ++i) {
        w[i][0] = key[i * 4u];
        w[i][1] = key[i * 4u + 1u];
        w[i][2] = key[i * 4u + 2u];
        w[i][3] = key[i * 4u + 3u];
    }
    for (i = 4; i < 44; ++i) {
        uint8_t temp[4];
        uint8_t t;

        temp[0] = w[i - 1][0];
        temp[1] = w[i - 1][1];
        temp[2] = w[i - 1][2];
        temp[3] = w[i - 1][3];
        if (i % 4 == 0) {
            /* RotWord + SubWord, then XOR Rcon into the first byte. */
            t = temp[0];
            temp[0] = (uint8_t)(aes_sbox[temp[1]] ^ rcon);
            temp[1] = aes_sbox[temp[2]];
            temp[2] = aes_sbox[temp[3]];
            temp[3] = aes_sbox[t];
            rcon = gf_mul(rcon, 2u); /* Rcon sequence 01 02 04 08 10 20 40 80 1B 36 */
        }
        for (j = 0; j < 4; ++j) {
            w[i][j] = (uint8_t)(w[i - 4][j] ^ temp[j]);
        }
    }
    for (i = 0; i < 11; ++i) {
        for (j = 0; j < 4; ++j) {
            rk[i][j * 4u] = w[i * 4u + j][0];
            rk[i][j * 4u + 1u] = w[i * 4u + j][1];
            rk[i][j * 4u + 2u] = w[i * 4u + j][2];
            rk[i][j * 4u + 3u] = w[i * 4u + j][3];
        }
    }
}

/* Inverse ShiftRows on the flat column-major state (index = row + 4*col):
 * row r is rotated right by r. */
static void inv_shift_rows(uint8_t *s)
{
    uint8_t t;

    t = s[13];
    s[13] = s[9];
    s[9] = s[5];
    s[5] = s[1];
    s[1] = t;

    t = s[2];
    s[2] = s[10];
    s[10] = t;
    t = s[6];
    s[6] = s[14];
    s[14] = t;

    t = s[3];
    s[3] = s[7];
    s[7] = s[11];
    s[11] = s[15];
    s[15] = t;
}

static void inv_sub_bytes(uint8_t *s)
{
    int i;

    for (i = 0; i < 16; ++i) {
        s[i] = aes_inv_sbox[s[i]];
    }
}

static void add_round_key(uint8_t *s, const uint8_t rk[16])
{
    int i;

    for (i = 0; i < 16; ++i) {
        s[i] = (uint8_t)(s[i] ^ rk[i]);
    }
}

static void inv_mix_columns(uint8_t *s)
{
    int c;

    for (c = 0; c < 4; ++c) {
        uint8_t a0 = s[c * 4u];
        uint8_t a1 = s[c * 4u + 1u];
        uint8_t a2 = s[c * 4u + 2u];
        uint8_t a3 = s[c * 4u + 3u];

        s[c * 4u] = (uint8_t)(gf_mul(a0, 14u) ^ gf_mul(a1, 11u) ^
                              gf_mul(a2, 13u) ^ gf_mul(a3, 9u));
        s[c * 4u + 1u] = (uint8_t)(gf_mul(a0, 9u) ^ gf_mul(a1, 14u) ^
                                   gf_mul(a2, 11u) ^ gf_mul(a3, 13u));
        s[c * 4u + 2u] = (uint8_t)(gf_mul(a0, 13u) ^ gf_mul(a1, 9u) ^
                                   gf_mul(a2, 14u) ^ gf_mul(a3, 11u));
        s[c * 4u + 3u] = (uint8_t)(gf_mul(a0, 11u) ^ gf_mul(a1, 13u) ^
                                   gf_mul(a2, 9u) ^ gf_mul(a3, 14u));
    }
}

enum wifi_wpa2_status wifi_wpa2_aes128_decrypt(const uint8_t key[16],
                                               const uint8_t in[16],
                                               uint8_t out[16])
{
    uint8_t rk[11][16];
    uint8_t state[16];
    int round;

    if (key == NULL || in == NULL || out == NULL) {
        return WIFI_WPA2_ERR_ARGUMENT;
    }
    aes128_key_expand(key, rk);
    copy_bytes(state, in, 16);

    add_round_key(state, rk[10]);
    for (round = 9; round >= 1; --round) {
        inv_shift_rows(state);
        inv_sub_bytes(state);
        add_round_key(state, rk[round]);
        inv_mix_columns(state);
    }
    inv_shift_rows(state);
    inv_sub_bytes(state);
    add_round_key(state, rk[0]);

    copy_bytes(out, state, 16);
    burn(state, sizeof(state));
    burn(rk, sizeof(rk));
    return WIFI_WPA2_OK;
}

/* ------------------------------------------------------------------ */
/* RFC 3394 AES-128 key unwrap                                         */
/* ------------------------------------------------------------------ */

enum wifi_wpa2_status wifi_wpa2_aes_key_unwrap(const uint8_t kek[16],
                                               const uint8_t *in, size_t in_len,
                                               uint8_t *out, size_t out_cap,
                                               size_t *out_len)
{
    uint8_t tmp[WIFI_WPA2_MAX_KEY_DATA];
    uint8_t a[8];
    uint8_t b[16];
    size_t n;
    int j;
    size_t i;
    uint8_t iv_diff = 0u;

    if (kek == NULL || in == NULL || out == NULL || out_len == NULL) {
        return WIFI_WPA2_ERR_ARGUMENT;
    }
    /* C must be 2n*8 bytes with n >= 2: >= 24 bytes, multiple of 8. */
    if (in_len < 24u || (in_len % 8u) != 0u || in_len > WIFI_WPA2_MAX_KEY_DATA) {
        return WIFI_WPA2_ERR_ARGUMENT;
    }
    n = in_len / 8u - 1u;
    if (out_cap < n * 8u) {
        return WIFI_WPA2_ERR_CAPACITY;
    }

    copy_bytes(a, in, 8u);
    copy_bytes(tmp, in + 8u, n * 8u);

    /* RFC 3394 §2.2.2: for j = 5..0, i = n..1:
     *   B = AES-DEC(K, (A ^ t) | R[i])   with t = n*j + i (64-bit BE)
     *   A = MSB64(B);  R[i] = LSB64(B) */
    for (j = 5; j >= 0; --j) {
        for (i = n; i >= 1u; --i) {
            uint64_t t = (uint64_t)n * (uint64_t)j + (uint64_t)i;
            uint8_t t_be[8];
            int k;

            for (k = 0; k < 8; ++k) {
                t_be[k] = (uint8_t)(t >> (56 - 8 * k));
            }
            copy_bytes(b, a, 8u);
            copy_bytes(b + 8u, &tmp[(i - 1u) * 8u], 8u);
            for (k = 0; k < 8; ++k) {
                b[k] = (uint8_t)(b[k] ^ t_be[k]);
            }
            if (wifi_wpa2_aes128_decrypt(kek, b, b) != WIFI_WPA2_OK) {
                burn(tmp, sizeof(tmp));
                burn(a, sizeof(a));
                burn(b, sizeof(b));
                return WIFI_WPA2_ERR_UNWRAP;
            }
            copy_bytes(a, b, 8u);
            copy_bytes(&tmp[(i - 1u) * 8u], b + 8u, 8u);
        }
    }

    /* Constant-time check of A == IV(A6 x8); on failure nothing has been
     * written to the caller's out buffer. */
    for (i = 0; i < 8u; ++i) {
        iv_diff = (uint8_t)(iv_diff | (uint8_t)(a[i] ^ 0xA6u));
    }
    if (iv_diff != 0u) {
        burn(tmp, sizeof(tmp));
        burn(a, sizeof(a));
        burn(b, sizeof(b));
        return WIFI_WPA2_ERR_UNWRAP;
    }

    copy_bytes(out, tmp, n * 8u);
    *out_len = n * 8u;
    burn(tmp, sizeof(tmp));
    burn(a, sizeof(a));
    burn(b, sizeof(b));
    return WIFI_WPA2_OK;
}

/* ------------------------------------------------------------------ */
/* PTK derivation (wpa_supplicant wpa_common.c:393-437 mechanism)       */
/* ------------------------------------------------------------------ */

/* PTK label: sizeof() includes the trailing NUL (23 bytes total). */
static const char wifi_wpa2_ptk_label[] = "Pairwise key expansion";

/* Lexicographic byte ordering used for the MAC and nonce pairs. */
static int ptk_order_bytes(const uint8_t *a, const uint8_t *b, size_t len)
{
    size_t i;

    for (i = 0; i < len; ++i) {
        if (a[i] != b[i]) {
            return a[i] < b[i] ? -1 : 1;
        }
    }
    return 0;
}

enum wifi_wpa2_status wifi_wpa2_pmk_to_ptk(const uint8_t pmk[32],
                                           const uint8_t mac1[6],
                                           const uint8_t mac2[6],
                                           const uint8_t nonce1[32],
                                           const uint8_t nonce2[32],
                                           uint8_t ptk[WIFI_WPA2_PTK_LEN])
{
    uint8_t data[76];
    const uint8_t *mac_small;
    const uint8_t *mac_large;
    const uint8_t *nonce_small;
    const uint8_t *nonce_large;
    enum wifi_wpa2_status res;

    if (pmk == NULL || mac1 == NULL || mac2 == NULL || nonce1 == NULL ||
        nonce2 == NULL || ptk == NULL) {
        return WIFI_WPA2_ERR_ARGUMENT;
    }

    if (ptk_order_bytes(mac1, mac2, 6u) > 0) {
        mac_small = mac2;
        mac_large = mac1;
    } else {
        mac_small = mac1;
        mac_large = mac2;
    }
    if (ptk_order_bytes(nonce1, nonce2, 32u) > 0) {
        nonce_small = nonce2;
        nonce_large = nonce1;
    } else {
        nonce_small = nonce1;
        nonce_large = nonce2;
    }

    copy_bytes(&data[0], mac_small, 6u);
    copy_bytes(&data[6], mac_large, 6u);
    copy_bytes(&data[12], nonce_small, 32u);
    copy_bytes(&data[44], nonce_large, 32u);

    res = wifi_wpa2_prf_sha1(pmk, WIFI_WPA2_PMK_LEN,
                             (const uint8_t *)wifi_wpa2_ptk_label,
                             sizeof(wifi_wpa2_ptk_label), data, sizeof(data),
                             ptk, WIFI_WPA2_PTK_LEN);
    burn(data, sizeof(data));
    return res;
}

/* ------------------------------------------------------------------ */
/* EAPOL-Key codec and MIC                                             */
/* ------------------------------------------------------------------ */

enum wifi_wpa2_status wifi_wpa2_parse_eapol_key(const uint8_t *frame,
                                                size_t frame_len,
                                                struct wifi_wpa2_eapol_key *out)
{
    uint16_t eapol_length;
    uint16_t key_data_len;

    if (frame == NULL || out == NULL) {
        return WIFI_WPA2_ERR_ARGUMENT;
    }
    if (frame_len < WIFI_WPA2_EAPOL_KEY_BASE_LEN) {
        return WIFI_WPA2_ERR_FRAME;
    }
    if (frame[0] != 2u) {
        return WIFI_WPA2_ERR_VERSION;
    }
    if (frame[1] != 3u) {
        return WIFI_WPA2_ERR_TYPE;
    }
    if (frame[4] != 2u) { /* wpa_eapol_key.type == EAPOL_KEY_TYPE_RSN */
        return WIFI_WPA2_ERR_TYPE;
    }
    eapol_length = load_be16(&frame[2]);
    key_data_len = load_be16(&frame[WIFI_WPA2_EAPOL_KEY_DATA_LEN_OFFSET]);
    if (key_data_len > WIFI_WPA2_MAX_KEY_DATA) {
        return WIFI_WPA2_ERR_KEY_DATA;
    }
    if (eapol_length != (uint16_t)(95u + key_data_len)) {
        return WIFI_WPA2_ERR_FRAME;
    }
    if (frame_len != WIFI_WPA2_EAPOL_KEY_BASE_LEN + (size_t)key_data_len) {
        return WIFI_WPA2_ERR_FRAME; /* strict: reject trailing garbage */
    }

    out->version = frame[0];
    out->type = frame[1];
    out->length = eapol_length;
    out->key_info = load_be16(&frame[5]);
    out->key_length = load_be16(&frame[7]);
    copy_bytes(out->replay_counter, &frame[9], 8u);
    copy_bytes(out->key_nonce, &frame[17], 32u);
    out->key_data_len = key_data_len;
    out->key_data = frame + WIFI_WPA2_EAPOL_KEY_BASE_LEN;
    return WIFI_WPA2_OK;
}

enum wifi_wpa2_status wifi_wpa2_eapol_key_mic(const uint8_t kck[16],
                                              const uint8_t *frame,
                                              size_t frame_len,
                                              uint8_t mic_out[16])
{
    uint8_t buf[WIFI_WPA2_EAPOL_KEY_BASE_LEN + WIFI_WPA2_MAX_KEY_DATA];
    uint8_t digest[WIFI_WPA2_SHA1_DIGEST_LEN];
    enum wifi_wpa2_status res;

    if (kck == NULL || frame == NULL || mic_out == NULL) {
        return WIFI_WPA2_ERR_ARGUMENT;
    }
    if (frame_len < WIFI_WPA2_EAPOL_KEY_BASE_LEN ||
        frame_len > WIFI_WPA2_EAPOL_KEY_BASE_LEN + WIFI_WPA2_MAX_KEY_DATA) {
        return WIFI_WPA2_ERR_FRAME;
    }

    /* Copy the whole frame (EAPOL header included) and zero the MIC field
     * before HMAC-SHA1 with the 16-byte KCK. The input frame is untouched. */
    copy_bytes(buf, frame, frame_len);
    zero_bytes(&buf[WIFI_WPA2_EAPOL_MIC_OFFSET], WIFI_WPA2_MIC_LEN);
    res = wifi_wpa2_hmac_sha1(kck, WIFI_WPA2_KCK_LEN, buf, frame_len, digest);
    if (res != WIFI_WPA2_OK) {
        burn(buf, sizeof(buf));
        return res;
    }
    copy_bytes(mic_out, digest, WIFI_WPA2_MIC_LEN);
    burn(buf, sizeof(buf));
    burn(digest, sizeof(digest));
    return WIFI_WPA2_OK;
}

enum wifi_wpa2_status wifi_wpa2_eapol_key_verify_mic(const uint8_t kck[16],
                                                     const uint8_t *frame,
                                                     size_t frame_len)
{
    uint8_t expected[WIFI_WPA2_MIC_LEN];
    enum wifi_wpa2_status res;

    res = wifi_wpa2_eapol_key_mic(kck, frame, frame_len, expected);
    if (res != WIFI_WPA2_OK) {
        return res;
    }
    /* Constant-time comparison over exactly 16 bytes. */
    if (!constant_time_equal(expected, frame + WIFI_WPA2_EAPOL_MIC_OFFSET,
                             WIFI_WPA2_MIC_LEN)) {
        burn(expected, sizeof(expected));
        return WIFI_WPA2_ERR_MIC;
    }
    burn(expected, sizeof(expected));
    return WIFI_WPA2_OK;
}

/* ------------------------------------------------------------------ */
/* RSN IE                                                              */
/* ------------------------------------------------------------------ */

static const uint8_t rsn_cipher_ccmp[4] = { 0x00u, 0x0fu, 0xacu, 0x04u };
static const uint8_t rsn_akm_psk[4] = { 0x00u, 0x0fu, 0xacu, 0x02u };

enum wifi_wpa2_status wifi_wpa2_validate_rsn_ie_body(const uint8_t *body,
                                                     size_t body_len)
{
    size_t pos;
    uint16_t count;
    size_t i;
    bool found;

    if (body == NULL) {
        return WIFI_WPA2_ERR_ARGUMENT;
    }
    /* Minimal body: version(2) + group(4) + pairwise_count(2) + pairwise(4)
     * + akm_count(2) + akm(4) = 18 bytes. */
    if (body_len < 18u) {
        return WIFI_WPA2_ERR_KEY_DATA;
    }
    if (body[0] != 0x01u || body[1] != 0x00u) { /* version = 1 (LE16) */
        return WIFI_WPA2_ERR_KEY_DATA;
    }
    if (!bytes_equal(&body[2], rsn_cipher_ccmp, 4u)) {
        return WIFI_WPA2_ERR_KEY_DATA; /* group cipher must be CCMP-128 */
    }

    pos = 6u;
    count = load_le16(&body[pos]);
    if (count < 1u || (body_len - pos - 2u) / 4u < (size_t)count) {
        return WIFI_WPA2_ERR_KEY_DATA;
    }
    pos += 2u;
    found = false;
    for (i = 0; i < count; ++i) {
        if (bytes_equal(&body[pos + i * 4u], rsn_cipher_ccmp, 4u)) {
            found = true;
        }
    }
    if (!found) {
        return WIFI_WPA2_ERR_KEY_DATA;
    }
    pos += (size_t)count * 4u;

    if (body_len - pos < 2u) {
        return WIFI_WPA2_ERR_KEY_DATA;
    }
    count = load_le16(&body[pos]);
    if (count < 1u || (body_len - pos - 2u) / 4u < (size_t)count) {
        return WIFI_WPA2_ERR_KEY_DATA;
    }
    pos += 2u;
    found = false;
    for (i = 0; i < count; ++i) {
        if (bytes_equal(&body[pos + i * 4u], rsn_akm_psk, 4u)) {
            found = true;
        }
    }
    if (!found) {
        return WIFI_WPA2_ERR_KEY_DATA;
    }
    /* Trailing caps/PMKID/group-management cipher extensions are allowed. */
    return WIFI_WPA2_OK;
}

enum wifi_wpa2_status wifi_wpa2_build_rsn_ie(uint8_t ie[WIFI_WPA2_RSN_IE_LEN])
{
    if (ie == NULL) {
        return WIFI_WPA2_ERR_ARGUMENT;
    }
    ie[0] = 0x30u;  /* WLAN_EID_RSN (ieee802_11_defs.h:331) */
    ie[1] = 0x12u;  /* body length 18 */
    ie[2] = 0x01u;  /* version 1 (LE16) */
    ie[3] = 0x00u;
    ie[4] = 0x00u;  /* group cipher CCMP-128 (00-0F-AC:4) */
    ie[5] = 0x0Fu;
    ie[6] = 0xACu;
    ie[7] = 0x04u;
    ie[8] = 0x01u;  /* pairwise count 1 (LE16) */
    ie[9] = 0x00u;
    ie[10] = 0x00u; /* pairwise CCMP-128 */
    ie[11] = 0x0Fu;
    ie[12] = 0xACu;
    ie[13] = 0x04u;
    ie[14] = 0x01u; /* AKM count 1 (LE16) */
    ie[15] = 0x00u;
    ie[16] = 0x00u; /* AKM PSK (00-0F-AC:2) */
    ie[17] = 0x0Fu;
    ie[18] = 0xACu;
    ie[19] = 0x02u;
    return WIFI_WPA2_OK;
}

/* ------------------------------------------------------------------ */
/* GTK KDE extraction from msg3 Key Data                               */
/* ------------------------------------------------------------------ */

/* RSN_KEY_DATA_GROUPKEY selector 00-0F-AC:01 (wpa_common.h:123). */
static const uint8_t gtk_kde_selector[4] = { 0x00u, 0x0fu, 0xacu, 0x01u };

enum wifi_wpa2_status wifi_wpa2_parse_key_data_gtk(const uint8_t *key_data,
                                                   size_t key_data_len,
                                                   uint8_t gtk_out[16])
{
    uint8_t gtk[WIFI_WPA2_GTK_LEN];
    size_t pos = 0u;
    bool have_gtk = false;

    if (key_data == NULL || gtk_out == NULL) {
        return WIFI_WPA2_ERR_ARGUMENT;
    }

    while (pos < key_data_len) {
        size_t rem = key_data_len - pos;
        size_t dlen;
        uint8_t eid;

        if (rem < 2u) {
            /* Trailing remainder shorter than 2 bytes must be all-zero
             * padding (added before RFC 3394 wrap to reach a multiple of 8;
             * documented in README.md). */
            size_t k;

            for (k = 0; k < rem; ++k) {
                if (key_data[pos + k] != 0x00u) {
                    return WIFI_WPA2_ERR_KEY_DATA;
                }
            }
            break;
        }
        eid = key_data[pos];
        dlen = 2u + (size_t)key_data[pos + 1u]; /* p[1]==0 still steps 2 */
        if (dlen > rem) {
            return WIFI_WPA2_ERR_KEY_DATA; /* truncated IE */
        }
        if (eid == 0x30u) {
            /* Any RSN IE carried in msg3 Key Data must be a valid body. */
            if (wifi_wpa2_validate_rsn_ie_body(&key_data[pos + 2u],
                                               dlen - 2u) != WIFI_WPA2_OK) {
                return WIFI_WPA2_ERR_KEY_DATA;
            }
        } else if (eid == 0xDDu && dlen >= 6u) {
            /* Vendor-specific KDE: 2B header + 4B selector; GTK data starts
             * at p+6 with length p[1] - 4 (wpa_common.c:3440-3488). */
            if (bytes_equal(&key_data[pos + 2u], gtk_kde_selector, 4u)) {
                size_t left = (size_t)key_data[pos + 1u] - 4u;

                if (left == WIFI_WPA2_GTK_LEN && !have_gtk) {
                    copy_bytes(gtk, &key_data[pos + 6u], WIFI_WPA2_GTK_LEN);
                    have_gtk = true;
                }
            }
        }
        pos += dlen;
    }

    if (!have_gtk) {
        return WIFI_WPA2_ERR_GTK;
    }
    copy_bytes(gtk_out, gtk, WIFI_WPA2_GTK_LEN);
    burn(gtk, sizeof(gtk));
    return WIFI_WPA2_OK;
}

/* ------------------------------------------------------------------ */
/* 4-way handshake state machine                                       */
/* ------------------------------------------------------------------ */

enum wifi_wpa2_status wifi_wpa2_sm_init(struct wifi_wpa2_sm *sm,
                                        const uint8_t pmk[WIFI_WPA2_PMK_LEN],
                                        const uint8_t sta_mac[6],
                                        const uint8_t ap_mac[6],
                                        wifi_wpa2_rng_fn rng, void *rng_user)
{
    if (sm == NULL || pmk == NULL || sta_mac == NULL || ap_mac == NULL ||
        rng == NULL) {
        return WIFI_WPA2_ERR_ARGUMENT;
    }
    zero_bytes((uint8_t *)sm, sizeof(*sm));
    copy_bytes(sm->pmk, pmk, WIFI_WPA2_PMK_LEN);
    copy_bytes(sm->sta_mac, sta_mac, 6u);
    copy_bytes(sm->ap_mac, ap_mac, 6u);
    sm->rng = rng;
    sm->rng_user = rng_user;
    sm->state = WIFI_WPA2_STATE_IDLE;
    return WIFI_WPA2_OK;
}

#define WIFI_WPA2_MSG2_LEN (WIFI_WPA2_EAPOL_KEY_BASE_LEN + WIFI_WPA2_RSN_IE_LEN)

/* Build msg2 (L = 119, key_data = the 20-byte RSN IE) into out_frame. */
static void sm_build_msg2(struct wifi_wpa2_sm *sm, const uint8_t replay[8],
                          uint8_t out_frame[WIFI_WPA2_MSG2_LEN])
{
    zero_bytes(out_frame, WIFI_WPA2_MSG2_LEN);
    out_frame[0] = 2u;  /* EAPOL version 2 */
    out_frame[1] = 3u;  /* IEEE802_1X_TYPE_EAPOL_KEY */
    store_be16(&out_frame[2], 95u + WIFI_WPA2_RSN_IE_LEN); /* 115 */
    out_frame[4] = 2u;  /* EAPOL_KEY_TYPE_RSN */
    /* key_info = ver | KEY_TYPE | MIC = 0x010A (no SECURE: PTK not yet
     * installed, wpa.c:610-616). */
    store_be16(&out_frame[5],
               WIFI_WPA2_KEY_INFO_TYPE_HMAC_SHA1_AES |
                   WIFI_WPA2_KEY_INFO_KEY_TYPE | WIFI_WPA2_KEY_INFO_MIC);
    store_be16(&out_frame[7], 0u); /* key_length = 0 for RSN msg2 */
    copy_bytes(&out_frame[9], replay, 8u);
    copy_bytes(&out_frame[17], sm->snonce, WIFI_WPA2_NONCE_LEN);
    /* key_iv/key_rsc/key_id stay zero; MIC zero until computed below. */
    store_be16(&out_frame[WIFI_WPA2_EAPOL_KEY_DATA_LEN_OFFSET],
               WIFI_WPA2_RSN_IE_LEN);
    (void)wifi_wpa2_build_rsn_ie(&out_frame[WIFI_WPA2_EAPOL_KEY_BASE_LEN]);
    (void)wifi_wpa2_eapol_key_mic(sm->ptk, out_frame, WIFI_WPA2_MSG2_LEN,
                                  &out_frame[WIFI_WPA2_EAPOL_MIC_OFFSET]);
}

/* Start (or restart after an ANonce change) the handshake from a valid
 * msg1: fresh SNonce via the injected RNG, PTK, cached msg2, WAIT_M3. */
static enum wifi_wpa2_status sm_start_handshake(struct wifi_wpa2_sm *sm,
                                                const uint8_t replay[8],
                                                const uint8_t anonce[32],
                                                uint8_t *out, size_t out_cap,
                                                size_t *out_len)
{
    uint8_t frame[WIFI_WPA2_MSG2_LEN];
    uint8_t snonce[WIFI_WPA2_NONCE_LEN];
    enum wifi_wpa2_status res;

    if (out_cap < WIFI_WPA2_MSG2_LEN) {
        return WIFI_WPA2_ERR_CAPACITY;
    }
    /* Fresh SNonce for every started/restarted handshake; the same-ANonce
     * msg1 retransmission path never reaches this function. */
    if (sm->rng(sm->rng_user, snonce, WIFI_WPA2_NONCE_LEN) != 0) {
        burn(snonce, sizeof(snonce));
        return WIFI_WPA2_ERR_RNG;
    }

    res = wifi_wpa2_pmk_to_ptk(sm->pmk, sm->sta_mac, sm->ap_mac, anonce,
                               snonce, sm->ptk);
    if (res != WIFI_WPA2_OK) {
        burn(snonce, sizeof(snonce));
        return res;
    }
    copy_bytes(sm->snonce, snonce, WIFI_WPA2_NONCE_LEN);
    burn(snonce, sizeof(snonce));
    sm->snonce_set = true;
    sm_build_msg2(sm, replay, frame);

    copy_bytes(sm->anonce, anonce, WIFI_WPA2_NONCE_LEN);
    copy_bytes(sm->rx_replay_counter, replay, 8u);
    sm->replay_set = true;
    sm->ptk_set = true;
    copy_bytes(sm->msg2_cache, frame, sizeof(frame));
    sm->msg2_cached = true;
    sm->state = WIFI_WPA2_STATE_WAIT_M3;

    copy_bytes(out, frame, WIFI_WPA2_MSG2_LEN);
    *out_len = WIFI_WPA2_MSG2_LEN;
    burn(frame, sizeof(frame));
    return (enum wifi_wpa2_status)WIFI_WPA2_EVENT_SEND_MSG2;
}

/* Handle a msg1-class frame (ACK|KEY_TYPE set, MIC/ENCR_KEY_DATA clear). */
static enum wifi_wpa2_status sm_rx_msg1(struct wifi_wpa2_sm *sm,
                                        const struct wifi_wpa2_eapol_key *key,
                                        uint8_t *out, size_t out_cap,
                                        size_t *out_len)
{
    /* A repeated msg1 carrying the same ANonce in WAIT_M3 is an AP
     * retransmission: resend the cached msg2 bytes unchanged so the SNonce
     * (and therefore the PTK) does not rotate (idempotent retransmit). */
    if (sm->state == WIFI_WPA2_STATE_WAIT_M3 && sm->msg2_cached &&
        bytes_equal(key->key_nonce, sm->anonce, WIFI_WPA2_NONCE_LEN)) {
        if (out_cap < WIFI_WPA2_MSG2_LEN) {
            return WIFI_WPA2_ERR_CAPACITY;
        }
        copy_bytes(out, sm->msg2_cache, WIFI_WPA2_MSG2_LEN);
        *out_len = WIFI_WPA2_MSG2_LEN;
        return (enum wifi_wpa2_status)WIFI_WPA2_EVENT_SEND_MSG2;
    }
    if (sm->state == WIFI_WPA2_STATE_COMPLETED) {
        return WIFI_WPA2_ERR_STATE;
    }
    return sm_start_handshake(sm, key->replay_counter, key->key_nonce, out,
                              out_cap, out_len);
}

/* Handle a msg3-class frame (MIC set). Order is fixed by the card:
 * replay counter -> MIC -> ANonce -> Key Data/GTK -> commit + msg4. */
static enum wifi_wpa2_status sm_rx_msg3(struct wifi_wpa2_sm *sm,
                                        const struct wifi_wpa2_eapol_key *key,
                                        const uint8_t *frame, size_t frame_len,
                                        uint8_t *out, size_t out_cap,
                                        size_t *out_len)
{
    uint8_t msg4[WIFI_WPA2_EAPOL_KEY_BASE_LEN];
    uint8_t plain[WIFI_WPA2_MAX_KEY_DATA];
    const uint8_t *kd_bytes;
    size_t kd_len;
    uint8_t gtk[WIFI_WPA2_GTK_LEN];
    enum wifi_wpa2_status res;
    size_t i;

    if (sm->state != WIFI_WPA2_STATE_WAIT_M3) {
        return WIFI_WPA2_ERR_STATE;
    }
    if ((key->key_info & WIFI_WPA2_KEY_INFO_ACK) == 0u) {
        return WIFI_WPA2_ERR_KEY_INFO;
    }

    /* 1) Replay counter must be strictly greater than the recorded value
     * (big-endian unsigned comparison, wpa.c:3737-3747). */
    if (sm->replay_set) {
        bool equal = true;
        bool greater = false;

        for (i = 0; i < 8u; ++i) {
            if (key->replay_counter[i] != sm->rx_replay_counter[i]) {
                equal = false;
                greater = key->replay_counter[i] > sm->rx_replay_counter[i];
                break;
            }
        }
        if (equal || !greater) {
            return WIFI_WPA2_ERR_REPLAY;
        }
    }

    /* 2) MIC verified before Key Data unwrapping or any state change. */
    res = wifi_wpa2_eapol_key_verify_mic(sm->ptk, frame, frame_len);
    if (res != WIFI_WPA2_OK) {
        return res;
    }

    /* 3) ANonce must match the msg1 that started this handshake. */
    if (!bytes_equal(key->key_nonce, sm->anonce, WIFI_WPA2_NONCE_LEN)) {
        return WIFI_WPA2_ERR_ANONCE;
    }

    /* 4) Key Data: RFC 3394 unwrap when ENCR_KEY_DATA, then GTK extraction. */
    if ((key->key_info & WIFI_WPA2_KEY_INFO_ENCR_KEY_DATA) != 0u) {
        size_t plain_len = 0u;

        res = wifi_wpa2_aes_key_unwrap(sm->ptk + WIFI_WPA2_KEK_LEN,
                                       key->key_data, key->key_data_len, plain,
                                       sizeof(plain), &plain_len);
        if (res != WIFI_WPA2_OK) {
            burn(plain, sizeof(plain));
            return res;
        }
        kd_bytes = plain;
        kd_len = plain_len;
    } else {
        kd_bytes = key->key_data;
        kd_len = key->key_data_len;
    }
    res = wifi_wpa2_parse_key_data_gtk(kd_bytes, kd_len, gtk);
    burn(plain, sizeof(plain));
    if (res != WIFI_WPA2_OK) {
        return res;
    }

    /* 5) All checks passed: commit replay counter + GTK, build msg4. */
    if (out_cap < WIFI_WPA2_EAPOL_KEY_BASE_LEN) {
        burn(gtk, sizeof(gtk));
        return WIFI_WPA2_ERR_CAPACITY;
    }
    copy_bytes(sm->rx_replay_counter, key->replay_counter, 8u);
    copy_bytes(sm->gtk, gtk, WIFI_WPA2_GTK_LEN);
    sm->gtk_set = true;
    burn(gtk, sizeof(gtk));

    zero_bytes(msg4, sizeof(msg4));
    msg4[0] = 2u;
    msg4[1] = 3u;
    store_be16(&msg4[2], 95u); /* key_data_len == 0 */
    msg4[4] = 2u;
    /* msg4 key_info = (msg3 key_info & SECURE) | ver | KEY_TYPE | MIC
     * (wpa.c:2266-2272): 0x030A when msg3 carries SECURE, 0x010A otherwise. */
    store_be16(&msg4[5],
               (uint16_t)((key->key_info & WIFI_WPA2_KEY_INFO_SECURE) |
                          WIFI_WPA2_KEY_INFO_TYPE_HMAC_SHA1_AES |
                          WIFI_WPA2_KEY_INFO_KEY_TYPE |
                          WIFI_WPA2_KEY_INFO_MIC));
    store_be16(&msg4[7], 0u);
    copy_bytes(&msg4[9], key->replay_counter, 8u);
    (void)wifi_wpa2_eapol_key_mic(sm->ptk, msg4, sizeof(msg4),
                                  &msg4[WIFI_WPA2_EAPOL_MIC_OFFSET]);

    copy_bytes(out, msg4, sizeof(msg4));
    *out_len = sizeof(msg4);
    sm->state = WIFI_WPA2_STATE_COMPLETED;
    burn(msg4, sizeof(msg4));
    return (enum wifi_wpa2_status)WIFI_WPA2_EVENT_SEND_MSG4;
}

enum wifi_wpa2_status wifi_wpa2_sm_rx(struct wifi_wpa2_sm *sm,
                                      const uint8_t *frame, size_t frame_len,
                                      uint8_t *out, size_t out_cap,
                                      size_t *out_len,
                                      enum wifi_wpa2_event *event)
{
    struct wifi_wpa2_eapol_key key;
    enum wifi_wpa2_status res;
    uint16_t key_info;

    if (sm == NULL || frame == NULL || out == NULL || out_len == NULL ||
        event == NULL) {
        return WIFI_WPA2_ERR_ARGUMENT;
    }
    *event = WIFI_WPA2_EVENT_NONE;
    res = wifi_wpa2_parse_eapol_key(frame, frame_len, &key);
    if (res != WIFI_WPA2_OK) {
        return res;
    }

    key_info = key.key_info;
    if ((key_info & WIFI_WPA2_KEY_INFO_TYPE_MASK) !=
        WIFI_WPA2_KEY_INFO_TYPE_HMAC_SHA1_AES) {
        return WIFI_WPA2_ERR_KEY_INFO;
    }
    if ((key_info & WIFI_WPA2_KEY_INFO_KEY_TYPE) == 0u) {
        return WIFI_WPA2_ERR_KEY_INFO; /* group-key messages not supported */
    }
    if ((key_info & (WIFI_WPA2_KEY_INFO_REQUEST | WIFI_WPA2_KEY_INFO_SMK_MESSAGE |
                     WIFI_WPA2_KEY_INFO_KEY_INDEX_MASK)) != 0u) {
        return WIFI_WPA2_ERR_KEY_INFO;
    }

    if ((key_info & (WIFI_WPA2_KEY_INFO_MIC | WIFI_WPA2_KEY_INFO_ENCR_KEY_DATA)) ==
        0u) {
        /* msg1: ACK required, MIC/ENCR_KEY_DATA clear. */
        if ((key_info & WIFI_WPA2_KEY_INFO_ACK) == 0u) {
            return WIFI_WPA2_ERR_KEY_INFO;
        }
        res = sm_rx_msg1(sm, &key, out, out_cap, out_len);
    } else {
        /* msg3: MIC must be set (INSTALL/SECURE/ENCR_KEY_DATA allowed). */
        if ((key_info & WIFI_WPA2_KEY_INFO_MIC) == 0u) {
            return WIFI_WPA2_ERR_KEY_INFO;
        }
        res = sm_rx_msg3(sm, &key, frame, frame_len, out, out_cap, out_len);
    }

    if (res == (enum wifi_wpa2_status)WIFI_WPA2_EVENT_SEND_MSG2) {
        *event = WIFI_WPA2_EVENT_SEND_MSG2;
        return WIFI_WPA2_OK;
    }
    if (res == (enum wifi_wpa2_status)WIFI_WPA2_EVENT_SEND_MSG4) {
        *event = WIFI_WPA2_EVENT_SEND_MSG4;
        return WIFI_WPA2_OK;
    }
    return res;
}

enum wifi_wpa2_status wifi_wpa2_install_keys(struct wifi_wpa2_sm *sm,
                                             uint8_t tk[16], uint8_t gtk[16])
{
    if (sm == NULL || tk == NULL || gtk == NULL) {
        return WIFI_WPA2_ERR_ARGUMENT;
    }
    if (sm->state != WIFI_WPA2_STATE_COMPLETED) {
        return WIFI_WPA2_ERR_NOT_COMPLETE;
    }
    if (sm->keys_taken) {
        return WIFI_WPA2_ERR_KEYS_TAKEN;
    }
    /* TK is the third PTK block: PTK[32..47] = KCK_LEN + KEK_LEN offset. */
    copy_bytes(tk, &sm->ptk[WIFI_WPA2_KCK_LEN + WIFI_WPA2_KEK_LEN],
               WIFI_WPA2_TK_LEN);
    copy_bytes(gtk, sm->gtk, WIFI_WPA2_GTK_LEN);
    sm->keys_taken = true;
    return WIFI_WPA2_OK;
}
