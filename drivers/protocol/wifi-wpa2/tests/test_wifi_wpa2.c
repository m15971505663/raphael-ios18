/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for drivers/protocol/wifi-wpa2.
 *
 * Two modes:
 *   1. no argument: self-test. Official vectors (RFC 3174 SHA-1, RFC 2202
 *      HMAC-SHA1 cases 1-7, RFC 6070 PBKDF2 c=4096, FIPS-197 AES-128,
 *      RFC 3394 §4.1 unwrap), strict EAPOL/RSN codec checks, and a full
 *      4-way handshake simulation with a mock RNG. The PTK/MIC/wrapped
 *      Key Data known-answer constants below were derived independently
 *      with Python hashlib/hmac plus a pure-Python AES (dynamically
 *      computed S-box); tests/test_wifi_wpa2.py recomputes them at runtime
 *      and cross-checks the C implementation through harness mode.
 *   2. --harness: line protocol on stdin (hex fields), one result line per
 *      command, driven by tests/test_wifi_wpa2.py which acts as the AP and
 *      computes every expectation with the Python standard library.
 *
 * Each check prints the defect it catches.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "wifi_wpa2.h"

/* ------------------------------------------------------------------ */
/* Shared fixed handshake parameters (must match tests/test_wifi_wpa2.py) */
/* ------------------------------------------------------------------ */

static const uint8_t FIX_PMK[32] = {
    0x00, 0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08, 0x09, 0x0a, 0x0b,
    0x0c, 0x0d, 0x0e, 0x0f, 0x10, 0x11, 0x12, 0x13, 0x14, 0x15, 0x16, 0x17,
    0x18, 0x19, 0x1a, 0x1b, 0x1c, 0x1d, 0x1e, 0x1f
};
static const uint8_t FIX_STA_MAC[6] = { 0x02, 0x00, 0x00, 0x00, 0x00, 0x01 };
static const uint8_t FIX_AP_MAC[6] = { 0x02, 0x00, 0x00, 0x00, 0x00, 0x02 };
static const uint8_t FIX_ANONCE[32] = {
    0x10, 0x11, 0x12, 0x13, 0x14, 0x15, 0x16, 0x17, 0x18, 0x19, 0x1a, 0x1b,
    0x1c, 0x1d, 0x1e, 0x1f, 0x20, 0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27,
    0x28, 0x29, 0x2a, 0x2b, 0x2c, 0x2d, 0x2e, 0x2f
};
static const uint8_t FIX_SNONCE[32] = {
    0x40, 0x41, 0x42, 0x43, 0x44, 0x45, 0x46, 0x47, 0x48, 0x49, 0x4a, 0x4b,
    0x4c, 0x4d, 0x4e, 0x4f, 0x50, 0x51, 0x52, 0x53, 0x54, 0x55, 0x56, 0x57,
    0x58, 0x59, 0x5a, 0x5b, 0x5c, 0x5d, 0x5e, 0x5f
};
static const uint8_t FIX_GTK[16] = {
    0x60, 0x61, 0x62, 0x63, 0x64, 0x65, 0x66, 0x67, 0x68, 0x69, 0x6a, 0x6b,
    0x6c, 0x6d, 0x6e, 0x6f
};
static const uint8_t FIX_REPLAY1[8] = { 0x00, 0x01, 0x02, 0x03, 0x04, 0x05,
                                        0x06, 0x07 };
static const uint8_t FIX_REPLAY2[8] = { 0x00, 0x01, 0x02, 0x03, 0x04, 0x05,
                                        0x06, 0x08 };
/* Python oracle (hashlib/hmac PRF-384, "Pairwise key expansion" incl. NUL):
 * PTK over FIX_PMK, FIX_STA_MAC, FIX_AP_MAC, FIX_ANONCE, FIX_SNONCE. */
static const uint8_t FIX_PTK[48] = {
    0x93, 0xdd, 0x00, 0xa5, 0x95, 0xf9, 0xee, 0xd3, 0xf6, 0x5b, 0x78, 0x5c,
    0x49, 0xd1, 0xbd, 0x2d, 0x14, 0x7b, 0x93, 0x9b, 0xf5, 0xfb, 0x45, 0x5f,
    0xc8, 0x97, 0x1d, 0x76, 0xaf, 0x8f, 0x02, 0xc9, 0x70, 0x1d, 0xc3, 0x74,
    0xd1, 0x94, 0x41, 0x95, 0x82, 0x45, 0x5c, 0xd9, 0xc1, 0x57, 0x83, 0x96
}; /* 93dd00a5...783996 (48 bytes, Python PRF-384 oracle) */
/* Python-computed msg2 MIC (HMAC-SHA1(KCK, frame with MIC field zeroed))
 * for the fixed msg2 built below. */
static const uint8_t FIX_MSG2_MIC[16] = {
    0x5b, 0x95, 0x2c, 0x34, 0x4a, 0x73, 0x20, 0x44, 0x69, 0xfb, 0x2e, 0xaf,
    0x8c, 0x49, 0x2e, 0x83
};
/* msg3 Key Data plaintext: 20B RSN IE + 22B GTK KDE = 42 bytes. */
static const uint8_t FIX_KEYDATA_PLAIN[42] = {
    0x30, 0x12, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x04, 0x01, 0x00, 0x00, 0x0f,
    0xac, 0x04, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x02, 0xdd, 0x14, 0x00, 0x0f,
    0xac, 0x01, 0x60, 0x61, 0x62, 0x63, 0x64, 0x65, 0x66, 0x67, 0x68, 0x69,
    0x6a, 0x6b, 0x6c, 0x6d, 0x6e, 0x6f
};
/* The same Key Data zero-padded to 48 bytes and RFC 3394 wrapped with the
 * fixed KEK (PTK[16..31]) by the pure-Python AES model. */
static const uint8_t FIX_KEYDATA_WRAPPED[56] = {
    0xf7, 0x7b, 0x84, 0xa4, 0x47, 0xf1, 0x25, 0x82, 0x36, 0x4d, 0x77, 0xca,
    0x1f, 0xd0, 0x8c, 0x31, 0xf9, 0x6c, 0x95, 0x4d, 0xad, 0x86, 0xfe, 0x81,
    0x6d, 0x48, 0x34, 0x28, 0x6e, 0x2b, 0xac, 0x32, 0x45, 0xbf, 0xed, 0xe0,
    0xeb, 0x6e, 0x29, 0x20, 0x07, 0x79, 0x68, 0xcb, 0x5a, 0x25, 0xf6, 0x7d,
    0x2d, 0x4f, 0x6f, 0x48, 0x78, 0x2e, 0x65, 0x84
};

static int failures;

static void check(int condition, const char *defect)
{
    if (!condition) {
        fprintf(stderr, "FAIL: %s\n", defect);
        failures++;
    }
}

/* ------------------------------------------------------------------ */
/* Small helpers                                                       */
/* ------------------------------------------------------------------ */

static size_t parse_hex(const char *s, uint8_t *out, size_t max)
{
    size_t n = 0;

    while (s[0] != '\0' && s[1] != '\0' && n < max) {
        int hi = s[0];
        int lo = s[1];
        int hv;
        int lv;

        if (hi >= '0' && hi <= '9') {
            hv = hi - '0';
        } else if (hi >= 'a' && hi <= 'f') {
            hv = hi - 'a' + 10;
        } else if (hi >= 'A' && hi <= 'F') {
            hv = hi - 'A' + 10;
        } else {
            break;
        }
        if (lo >= '0' && lo <= '9') {
            lv = lo - '0';
        } else if (lo >= 'a' && lo <= 'f') {
            lv = lo - 'a' + 10;
        } else if (lo >= 'A' && lo <= 'F') {
            lv = lo - 'A' + 10;
        } else {
            break;
        }
        out[n++] = (uint8_t)((hv << 4) | lv);
        s += 2;
    }
    return n;
}

static void print_hex(const uint8_t *b, size_t n)
{
    size_t i;

    for (i = 0; i < n; ++i) {
        printf("%02x", b[i]);
    }
}

static uint32_t lcg_state;

static uint8_t lcg_next(void)
{
    lcg_state = lcg_state * 1103515245u + 12345u;
    return (uint8_t)(lcg_state >> 16);
}

static int mock_rng(void *user, uint8_t *out, size_t len)
{
    const uint8_t *seed = (const uint8_t *)user;
    size_t i;

    if (seed == NULL) {
        return 1;
    }
    for (i = 0; i < len; ++i) {
        out[i] = seed[i % 32];
    }
    return 0;
}

static int failing_rng(void *user, uint8_t *out, size_t len)
{
    (void)user;
    (void)out;
    (void)len;
    return 1;
}

/* Build an EAPOL-Key frame for the AP side (msg1/msg3) in the tests. */
static size_t build_ap_frame(uint8_t *f, uint16_t key_info,
                             const uint8_t replay[8], const uint8_t nonce[32],
                             const uint8_t *key_data, size_t key_data_len,
                             const uint8_t kck[16], int valid_mic)
{
    size_t frame_len = 99u + key_data_len;
    uint8_t expected_mic[16];

    memset(f, 0, frame_len);
    f[0] = 2u;
    f[1] = 3u;
    f[2] = (uint8_t)((95u + key_data_len) >> 8);
    f[3] = (uint8_t)(95u + key_data_len);
    f[4] = 2u;
    f[5] = (uint8_t)(key_info >> 8);
    f[6] = (uint8_t)key_info;
    f[7] = 0u;
    f[8] = 0u;
    memcpy(&f[9], replay, 8);
    if (nonce != NULL) {
        memcpy(&f[17], nonce, 32);
    }
    f[97] = (uint8_t)(key_data_len >> 8);
    f[98] = (uint8_t)key_data_len;
    if (key_data_len > 0u && key_data != NULL) {
        memcpy(&f[99], key_data, key_data_len);
    }
    if (kck != NULL) {
        if (wifi_wpa2_eapol_key_mic(kck, f, frame_len, expected_mic) !=
            WIFI_WPA2_OK) {
            fprintf(stderr, "FAIL: test-side AP frame MIC computation\n");
            failures++;
        }
        memcpy(&f[81], expected_mic, 16);
    }
    if (!valid_mic) {
        f[96] = (uint8_t)(f[96] ^ 0x01u); /* tamper last MIC byte */
    }
    return frame_len;
}

/* ------------------------------------------------------------------ */
/* Self-test sections                                                  */
/* ------------------------------------------------------------------ */

static void test_sha1(void)
{
    struct wifi_wpa2_sha1_ctx ctx;
    uint8_t digest[20];
    static const uint8_t abc[] = { 'a', 'b', 'c' };
    static const uint8_t msg2[] =
        "abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq";
    static const uint8_t exp_abc[20] = {
        0xa9, 0x99, 0x3e, 0x36, 0x47, 0x06, 0x81, 0x6a, 0xba, 0x3e, 0x25,
        0x71, 0x78, 0x50, 0xc2, 0x6c, 0x9c, 0xd0, 0xd8, 0x9d
    };
    static const uint8_t exp_56[20] = {
        0x84, 0x98, 0x3e, 0x44, 0x1c, 0x3b, 0xd2, 0x6e, 0xba, 0xae, 0x4a,
        0xa1, 0xf9, 0x51, 0x29, 0xe5, 0xe5, 0x46, 0x70, 0xf1
    };
    static const uint8_t exp_1m[20] = {
        0x34, 0xaa, 0x97, 0x3c, 0xd4, 0xc4, 0xda, 0xa4, 0xf6, 0x1e, 0xeb,
        0x2b, 0xdb, 0xad, 0x27, 0x31, 0x65, 0x34, 0x01, 0x6f
    };
    uint8_t chunk[1000];
    size_t i;

    wifi_wpa2_sha1_init(&ctx);
    wifi_wpa2_sha1_update(&ctx, abc, sizeof(abc));
    wifi_wpa2_sha1_final(&ctx, digest);
    check(memcmp(digest, exp_abc, 20) == 0, "SHA-1 RFC 3174 \"abc\" mismatch");

    wifi_wpa2_sha1_init(&ctx);
    wifi_wpa2_sha1_update(&ctx, msg2, sizeof(msg2) - 1u);
    wifi_wpa2_sha1_final(&ctx, digest);
    check(memcmp(digest, exp_56, 20) == 0,
          "SHA-1 RFC 3174 56-byte vector mismatch");

    memset(chunk, 'a', sizeof(chunk));
    wifi_wpa2_sha1_init(&ctx);
    for (i = 0; i < 1000u; ++i) {
        wifi_wpa2_sha1_update(&ctx, chunk, sizeof(chunk));
    }
    wifi_wpa2_sha1_final(&ctx, digest);
    check(memcmp(digest, exp_1m, 20) == 0,
          "SHA-1 RFC 3174 1,000,000 x 'a' mismatch");
}

static void test_hmac(void)
{
    static const struct {
        const char *key_hex;
        const char *data_hex;
        const char *mac_hex;
    } cases[] = {
        { "0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b0b",
          "4869205468657265",
          "b617318655057264e28bc0b6fb378c8ef146be00" },
        { "4a656665",
          "7768617420646f2079612077616e7420666f72206e6f7468696e673f",
          "effcdf6ae5eb2fa2d27416d5f184df9c259a7c79" },
        { "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
          "dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd"
          "dddddddddddddddddddddddddddddddddddd",
          "125d7342b9ac11cd91a39af48aa17b4f63f175d3" },
        { "0102030405060708090a0b0c0d0e0f10111213141516171819",
          "cdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcd"
          "cdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcdcd",
          "4c9007f4026250c6bc8414f9bf50c86c2d7235da" },
        { "0c0c0c0c0c0c0c0c0c0c0c0c0c0c0c0c0c0c0c0c",
          "546573742057697468205472756e636174696f6e",
          "4c1a03424b55e07fe7f27be1d58bb9324a9a5a04" },
        { "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
          "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
          "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
          "54657374205573696e67204c6172676572205468616e20426c6f636b2d53697a"
          "65204b6579202d2048617368204b6579204669727374",
          "aa4ae5e15272d00e95705637ce8a3b55ed402112" },
        { "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
          "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
          "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
          "54657374205573696e67204c6172676572205468616e20426c6f636b2d53697a"
          "65204b657920616e64204c6172676572205468616e204f6e6520426c6f636b2d"
          "53697a652044617461",
          "e8e99d0f45237d786d6bbaa7965c7808bbff1a91" }
    };
    size_t c;
    uint8_t key[256];
    uint8_t data[256];
    uint8_t mac[20];
    uint8_t expect[20];
    size_t key_len;
    size_t data_len;
    size_t expect_len;

    for (c = 0; c < sizeof(cases) / sizeof(cases[0]); ++c) {
        key_len = parse_hex(cases[c].key_hex, key, sizeof(key));
        data_len = parse_hex(cases[c].data_hex, data, sizeof(data));
        expect_len = parse_hex(cases[c].mac_hex, expect, sizeof(expect));
        check(key_len > 0u && data_len > 0u && expect_len == 20u,
              "RFC 2202 vector hex parsing");
        check(wifi_wpa2_hmac_sha1(key, key_len, data, data_len, mac) ==
                  WIFI_WPA2_OK,
              "HMAC-SHA1 one-shot must return OK");
        check(memcmp(mac, expect, 20) == 0,
              "HMAC-SHA1 RFC 2202 known-answer mismatch");
    }
}

static void test_pbkdf2(void)
{
    static const uint8_t pass_password[] = { 'p', 'a', 's', 's', 'w', 'o', 'r', 'd' };
    static const uint8_t salt_salt[] = { 's', 'a', 'l', 't' };
    static const uint8_t pass_long[] = {
        'p', 'a', 's', 's', 'w', 'o', 'r', 'd', 'P', 'A', 'S', 'S', 'W', 'O',
        'R', 'D', 'p', 'a', 's', 's', 'w', 'o', 'r', 'd'
    };
    static const uint8_t salt_long[36] = {
        's', 'a', 'l', 't', 'S', 'A', 'L', 'T', 's', 'a', 'l', 't', 'S', 'A',
        'L', 'T', 's', 'a', 'l', 't', 'S', 'A', 'L', 'T', 's', 'a', 'l', 't',
        'S', 'A', 'L', 'T', 's', 'a', 'l', 't'
    };
    uint8_t out[32];
    static const uint8_t exp_c1[20] = {
        0x0c, 0x60, 0xc8, 0x0f, 0x96, 0x1f, 0x0e, 0x71, 0xf3, 0xa9, 0xb5,
        0x24, 0xaf, 0x60, 0x12, 0x06, 0x2f, 0xe0, 0x37, 0xa6
    };
    static const uint8_t exp_c2[20] = {
        0xea, 0x6c, 0x01, 0x4d, 0xc7, 0x2d, 0x6f, 0x8c, 0xcd, 0x1e, 0xd9,
        0x2a, 0xce, 0x1d, 0x41, 0xf0, 0xd8, 0xde, 0x89, 0x57
    };
    static const uint8_t exp_c4096_20[20] = {
        0x4b, 0x00, 0x79, 0x01, 0xb7, 0x65, 0x48, 0x9a, 0xbe, 0xad, 0x49,
        0xd9, 0x26, 0xf7, 0x21, 0xd0, 0x65, 0xa4, 0x29, 0xc1
    };
    static const uint8_t exp_c4096_25[25] = {
        0x3d, 0x2e, 0xec, 0x4f, 0xe4, 0x1c, 0x84, 0x9b, 0x80, 0xc8, 0xd8,
        0x36, 0x62, 0xc0, 0xe4, 0x4a, 0x8b, 0x29, 0x1a, 0x96, 0x4c, 0xf2,
        0xf0, 0x70, 0x38
    };

    check(wifi_wpa2_pbkdf2_sha1(pass_password, sizeof(pass_password),
                                salt_salt, sizeof(salt_salt), 1u, out, 20u) ==
              WIFI_WPA2_OK,
          "PBKDF2 c=1 must succeed");
    check(memcmp(out, exp_c1, 20) == 0, "PBKDF2 RFC 6070 c=1 mismatch");

    check(wifi_wpa2_pbkdf2_sha1(pass_password, sizeof(pass_password),
                                salt_salt, sizeof(salt_salt), 2u, out, 20u) ==
              WIFI_WPA2_OK,
          "PBKDF2 c=2 must succeed");
    check(memcmp(out, exp_c2, 20) == 0, "PBKDF2 RFC 6070 c=2 mismatch");

    check(wifi_wpa2_pbkdf2_sha1(pass_password, sizeof(pass_password),
                                salt_salt, sizeof(salt_salt), 4096u, out,
                                20u) == WIFI_WPA2_OK,
          "PBKDF2 c=4096 dkLen=20 must succeed");
    check(memcmp(out, exp_c4096_20, 20) == 0,
          "PBKDF2 RFC 6070 c=4096 dkLen=20 mismatch");

    check(wifi_wpa2_pbkdf2_sha1(pass_long, sizeof(pass_long), salt_long,
                                sizeof(salt_long), 4096u, out, 25u) ==
              WIFI_WPA2_OK,
          "PBKDF2 c=4096 dkLen=25 must succeed");
    check(memcmp(out, exp_c4096_25, 25) == 0,
          "PBKDF2 RFC 6070 c=4096 dkLen=25 cross-block mismatch");

    /* Argument validation: passphrase rules. */
    check(wifi_wpa2_pbkdf2_sha1(pass_password, 7u, salt_salt, 4u, 4096u, out,
                                20u) == WIFI_WPA2_ERR_ARGUMENT,
          "PBKDF2 passphrase shorter than 8 bytes must be rejected");
    check(wifi_wpa2_pbkdf2_sha1(pass_password, 64u, salt_salt, 4u, 4096u, out,
                                20u) == WIFI_WPA2_ERR_ARGUMENT,
          "PBKDF2 passphrase longer than 63 bytes must be rejected");
    {
        uint8_t nonprint[9] = { 'p', 'a', 's', 's', 'w', 'o', 'r', 0x01, 'd' };

        check(wifi_wpa2_pbkdf2_sha1(nonprint, 9u, salt_salt, 4u, 4096u, out,
                                    20u) == WIFI_WPA2_ERR_ARGUMENT,
              "PBKDF2 non-printable passphrase byte must be rejected");
    }
    check(wifi_wpa2_pbkdf2_sha1(pass_password, sizeof(pass_password),
                                salt_salt, 4u, 4096u, out, 33u) ==
              WIFI_WPA2_ERR_ARGUMENT,
          "PBKDF2 out_len above 32 must be rejected");
    check(wifi_wpa2_pmk_from_passphrase(pass_password, sizeof(pass_password),
                                        NULL, 0u, out) == WIFI_WPA2_ERR_ARGUMENT,
          "empty SSID must be rejected");
    check(wifi_wpa2_pmk_from_passphrase(pass_password, sizeof(pass_password),
                                        salt_salt, 33u, out) ==
              WIFI_WPA2_ERR_ARGUMENT,
          "SSID longer than 32 bytes must be rejected");
}

static void test_aes_unwrap(void)
{
    static const uint8_t kek[16] = {
        0x00, 0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x07, 0x08, 0x09, 0x0a,
        0x0b, 0x0c, 0x0d, 0x0e, 0x0f
    };
    static const uint8_t cipher_block[16] = {
        0x69, 0xc4, 0xe0, 0xd8, 0x6a, 0x7b, 0x04, 0x30, 0xd8, 0xcd, 0xb7,
        0x80, 0x70, 0xb4, 0xc5, 0x5a
    };
    static const uint8_t plain_block[16] = {
        0x00, 0x11, 0x22, 0x33, 0x44, 0x55, 0x66, 0x77, 0x88, 0x99, 0xaa,
        0xbb, 0xcc, 0xdd, 0xee, 0xff
    };
    static const uint8_t rfc3394_ct[24] = {
        0x1f, 0xa6, 0x8b, 0x0a, 0x81, 0x12, 0xb4, 0x47, 0xae, 0xf3, 0x4b,
        0xd8, 0xfb, 0x5a, 0x7b, 0x82, 0x9d, 0x3e, 0x86, 0x23, 0x71, 0xd2,
        0xcf, 0xe5
    };
    uint8_t out[64];
    uint8_t sentinel[64];
    size_t out_len = 0u;
    size_t i;
    uint8_t tampered[24];

    check(wifi_wpa2_aes128_decrypt(kek, cipher_block, out) == WIFI_WPA2_OK,
          "AES-128 decrypt must return OK");
    check(memcmp(out, plain_block, 16) == 0,
          "AES-128 FIPS-197 decrypt vector mismatch");

    memset(out, 0xAA, sizeof(out));
    check(wifi_wpa2_aes_key_unwrap(kek, rfc3394_ct, sizeof(rfc3394_ct), out,
                                   sizeof(out), &out_len) == WIFI_WPA2_OK,
          "RFC 3394 unwrap must succeed");
    check(out_len == 16u, "RFC 3394 unwrap output length must be 16");
    check(memcmp(out, plain_block, 16) == 0,
          "RFC 3394 §4.1 unwrap vector mismatch");
    check(wifi_wpa2_aes_key_unwrap(FIX_PTK + WIFI_WPA2_KEK_LEN,
                                   FIX_KEYDATA_WRAPPED,
                                   sizeof(FIX_KEYDATA_WRAPPED), out,
                                   sizeof(out), &out_len) == WIFI_WPA2_OK,
          "unwrap of the wrapped msg3 Key Data must succeed");
    check(out_len == 48u, "wrapped msg3 Key Data unwraps to 48 bytes");
    check(memcmp(out, FIX_KEYDATA_PLAIN, 42) == 0 &&
              out[42] == 0u && out[43] == 0u && out[44] == 0u &&
              out[45] == 0u && out[46] == 0u && out[47] == 0u,
          "wrapped msg3 Key Data plaintext mismatch (42B payload + zero pad)");

    /* Integrity failure: tampered ciphertext -> ERR_UNWRAP, sentinel unchanged. */
    memcpy(tampered, rfc3394_ct, sizeof(rfc3394_ct));
    tampered[10] = (uint8_t)(tampered[10] ^ 0x80u);
    memset(out, 0xAA, sizeof(out));
    memcpy(sentinel, out, sizeof(out));
    check(wifi_wpa2_aes_key_unwrap(kek, tampered, sizeof(tampered), out,
                                   sizeof(out), &out_len) == WIFI_WPA2_ERR_UNWRAP,
          "unwrap with tampered ciphertext must fail the IV check");
    for (i = 0; i < sizeof(out); ++i) {
        if (out[i] != sentinel[i]) {
            break;
        }
    }
    check(i == sizeof(out),
          "failed unwrap must not write a single byte into the output buffer");

    /* Length validation. */
    check(wifi_wpa2_aes_key_unwrap(kek, rfc3394_ct, 16u, out, sizeof(out),
                                   &out_len) == WIFI_WPA2_ERR_ARGUMENT,
          "unwrap of a 16-byte input (n<2) must be rejected");
    check(wifi_wpa2_aes_key_unwrap(kek, rfc3394_ct, 23u, out, sizeof(out),
                                   &out_len) == WIFI_WPA2_ERR_ARGUMENT,
          "unwrap of a non-multiple-of-8 input must be rejected");
    check(wifi_wpa2_aes_key_unwrap(kek, rfc3394_ct, 24u, out, 15u, &out_len) ==
              WIFI_WPA2_ERR_CAPACITY,
          "unwrap with too-small output capacity must report CAPACITY");
}

static void test_prf_ptk(void)
{
    uint8_t ptk[48];
    uint8_t data[76];

    check(wifi_wpa2_pmk_to_ptk(FIX_PMK, FIX_STA_MAC, FIX_AP_MAC, FIX_ANONCE,
                               FIX_SNONCE, ptk) == WIFI_WPA2_OK,
          "PTK derivation must succeed");
    check(memcmp(ptk, FIX_PTK, 48) == 0,
          "PTK known-answer mismatch (Python oracle PRF-384)");

    /* Symmetry: swapping MAC or nonce order must give the identical PTK. */
    check(wifi_wpa2_pmk_to_ptk(FIX_PMK, FIX_AP_MAC, FIX_STA_MAC, FIX_ANONCE,
                               FIX_SNONCE, ptk) == WIFI_WPA2_OK &&
              memcmp(ptk, FIX_PTK, 48) == 0,
          "PTK must be symmetric in the MAC pair");
    check(wifi_wpa2_pmk_to_ptk(FIX_PMK, FIX_STA_MAC, FIX_AP_MAC, FIX_SNONCE,
                               FIX_ANONCE, ptk) == WIFI_WPA2_OK &&
              memcmp(ptk, FIX_PTK, 48) == 0,
          "PTK must be symmetric in the nonce pair");
    check(wifi_wpa2_pmk_to_ptk(FIX_PMK, FIX_AP_MAC, FIX_STA_MAC, FIX_SNONCE,
                               FIX_ANONCE, ptk) == WIFI_WPA2_OK &&
              memcmp(ptk, FIX_PTK, 48) == 0,
          "PTK must be symmetric when both pairs are swapped");

    {
        uint8_t other[48];

        check(wifi_wpa2_pmk_to_ptk(FIX_PMK, FIX_STA_MAC, FIX_AP_MAC, FIX_SNONCE,
                                   FIX_SNONCE, other) == WIFI_WPA2_OK &&
                  memcmp(other, FIX_PTK, 48) != 0,
              "different nonces must yield a different PTK");
    }

    /* PRF label contract: the "Pairwise key expansion" label must include
     * the trailing NUL (23 bytes); a 76-byte data domain. */
    memset(data, 0xAB, sizeof(data));
    check(wifi_wpa2_prf_sha1(FIX_PMK, 32u,
                             (const uint8_t *)"Pairwise key expansion", 23u,
                             data, sizeof(data), ptk, 48u) == WIFI_WPA2_OK,
          "PRF-384 with explicit 23-byte label must succeed");
}

static void test_eapol_codec(void)
{
    uint8_t msg2[119];
    uint8_t kd[20];
    struct wifi_wpa2_eapol_key key;
    uint8_t kck[16];
    uint8_t mic[16];
    uint8_t frame[99];
    size_t i;

    memcpy(kck, FIX_PTK, 16); /* KCK = PTK[0..15] */
    memcpy(kd, FIX_KEYDATA_PLAIN, 20); /* RSN IE */

    /* Build the fixed msg2 via the state machine helpers indirectly: use a
     * real SM run (below in test_state_machine); here exercise the codec on
     * a hand-built frame. */
    memset(msg2, 0, sizeof(msg2));
    msg2[0] = 2u;
    msg2[1] = 3u;
    msg2[2] = (uint8_t)(115u >> 8);
    msg2[3] = 115u;
    msg2[4] = 2u;
    msg2[5] = 0x01u;
    msg2[6] = 0x0Au;
    memcpy(&msg2[9], FIX_REPLAY1, 8);
    memcpy(&msg2[17], FIX_SNONCE, 32);
    msg2[97] = (uint8_t)(20u >> 8);
    msg2[98] = 20u;
    memcpy(&msg2[99], kd, 20);
    check(wifi_wpa2_eapol_key_mic(kck, msg2, sizeof(msg2), mic) == WIFI_WPA2_OK,
          "msg2 MIC computation must succeed");
    check(memcmp(mic, FIX_MSG2_MIC, 16) == 0,
          "msg2 MIC known-answer mismatch (Python oracle)");
    memcpy(&msg2[81], mic, 16); /* fill the frame MIC for verify_mic below */
    check(wifi_wpa2_eapol_key_verify_mic(kck, msg2, sizeof(msg2)) ==
              WIFI_WPA2_OK,
          "verify_mic must accept a correct msg2");
    msg2[96] = (uint8_t)(msg2[96] ^ 0x01u);
    check(wifi_wpa2_eapol_key_verify_mic(kck, msg2, sizeof(msg2)) ==
              WIFI_WPA2_ERR_MIC,
          "verify_mic must reject a msg2 with a tampered last MIC byte");
    msg2[96] = (uint8_t)(msg2[96] ^ 0x01u); /* restore for the checks below */

    /* Input frame must not be modified by the MIC computation. */
    memcpy(frame, msg2, sizeof(frame));
    check(wifi_wpa2_eapol_key_mic(kck, frame, sizeof(frame), mic) ==
              WIFI_WPA2_OK,
          "MIC computation on a 99-byte frame must succeed");
    check(memcmp(frame, msg2, sizeof(frame)) == 0,
          "eapol_key_mic must not modify the input frame");

    /* Strict parse of a good frame. */
    check(wifi_wpa2_parse_eapol_key(msg2, sizeof(msg2), &key) == WIFI_WPA2_OK,
          "strict parse must accept a well-formed msg2");
    check(key.version == 2u && key.type == 3u && key.length == 115u,
          "parsed version/type/length fields");
    check(key.key_info == 0x010Au, "parsed key_info must be 0x010A");
    check(memcmp(key.replay_counter, FIX_REPLAY1, 8) == 0,
          "parsed replay counter must match buf[9..16]");
    check(memcmp(key.key_nonce, FIX_SNONCE, 32) == 0,
          "parsed nonce must match buf[17..48]");
    check(key.key_data_len == 20u && key.key_data == msg2 + 99u,
          "parsed Key Data must point at buf[99]");

    /* Strict rejects. */
    check(wifi_wpa2_parse_eapol_key(msg2, 98u, &key) == WIFI_WPA2_ERR_FRAME,
          "98-byte frame must be rejected as too short");
    msg2[0] = 1u;
    check(wifi_wpa2_parse_eapol_key(msg2, sizeof(msg2), &key) ==
              WIFI_WPA2_ERR_VERSION,
          "EAPOL version != 2 must be rejected");
    msg2[0] = 2u;
    msg2[1] = 4u;
    check(wifi_wpa2_parse_eapol_key(msg2, sizeof(msg2), &key) ==
              WIFI_WPA2_ERR_TYPE,
          "non-EAPOL-Key type must be rejected");
    msg2[1] = 3u;
    msg2[4] = 1u;
    check(wifi_wpa2_parse_eapol_key(msg2, sizeof(msg2), &key) ==
              WIFI_WPA2_ERR_TYPE,
          "non-RSN key type must be rejected");
    msg2[4] = 2u;
    msg2[3] = 114u; /* length field no longer 95 + 20 */
    check(wifi_wpa2_parse_eapol_key(msg2, sizeof(msg2), &key) ==
              WIFI_WPA2_ERR_FRAME,
          "wrong EAPOL length field must be rejected");
    msg2[3] = 115u;
    msg2[98] = 19u; /* key_data_length field inconsistent */
    check(wifi_wpa2_parse_eapol_key(msg2, sizeof(msg2), &key) ==
              WIFI_WPA2_ERR_FRAME,
          "wrong key_data_length field must be rejected");
    msg2[98] = 20u;
    {
        uint8_t garbage[120];

        memcpy(garbage, msg2, sizeof(msg2));
        garbage[119] = 0x00u;
        check(wifi_wpa2_parse_eapol_key(garbage, sizeof(garbage), &key) ==
                  WIFI_WPA2_ERR_FRAME,
              "trailing garbage byte must be rejected (strict framing)");
    }

    /* Constant-time MIC compare exercises exactly 16 bytes: tamper byte 0
     * and byte 15 both must be rejected. */
    msg2[98] = 20u;
    check(wifi_wpa2_parse_eapol_key(msg2, sizeof(msg2), &key) == WIFI_WPA2_OK,
          "restored frame parses");
    for (i = 0; i < 16u; ++i) {
        uint8_t tam[119];

        memcpy(tam, msg2, sizeof(msg2));
        tam[81u + i] = (uint8_t)(tam[81u + i] ^ 0x01u);
        check(wifi_wpa2_eapol_key_verify_mic(kck, tam, sizeof(tam)) ==
                  WIFI_WPA2_ERR_MIC,
              "every tampered MIC byte position must fail verification");
    }
}

static void test_rsn_ie(void)
{
    uint8_t ie[20];
    static const uint8_t body[18] = {
        0x01, 0x00, 0x00, 0x0f, 0xac, 0x04, 0x01, 0x00, 0x00, 0x0f, 0xac,
        0x04, 0x01, 0x00, 0x00, 0x0f, 0xac, 0x02
    };
    uint8_t bad[18];

    check(wifi_wpa2_build_rsn_ie(ie) == WIFI_WPA2_OK, "build_rsn_ie OK");
    check(ie[0] == 0x30u && ie[1] == 0x12u && ie[2] == 0x01u && ie[3] == 0x00u &&
              ie[4] == 0x00u && ie[5] == 0x0Fu && ie[6] == 0xACu && ie[7] == 0x04u &&
              ie[8] == 0x01u && ie[9] == 0x00u && ie[10] == 0x00u &&
              ie[11] == 0x0Fu && ie[12] == 0xACu && ie[13] == 0x04u &&
              ie[14] == 0x01u && ie[15] == 0x00u && ie[16] == 0x00u &&
              ie[17] == 0x0Fu && ie[18] == 0xACu && ie[19] == 0x02u,
          "the 20-byte RSN IE bytes must match the card layout exactly");
    check(wifi_wpa2_validate_rsn_ie_body(body, sizeof(body)) == WIFI_WPA2_OK,
          "the 18-byte minimal RSN body must validate");

    memcpy(bad, body, sizeof(bad));
    bad[4] = 0x02u; /* group cipher TKIP */
    check(wifi_wpa2_validate_rsn_ie_body(bad, sizeof(bad)) ==
              WIFI_WPA2_ERR_KEY_DATA,
          "non-CCMP group cipher must be rejected");

    memcpy(bad, body, sizeof(bad));
    bad[16] = 0x06u; /* AKM PSK-SHA256 */
    check(wifi_wpa2_validate_rsn_ie_body(bad, sizeof(bad)) ==
              WIFI_WPA2_ERR_KEY_DATA,
          "AKM other than 00-0F-AC:2 must be rejected");

    memcpy(bad, body, sizeof(bad));
    bad[6] = 0x02u; /* pairwise count 2 but no second suite present */
    check(wifi_wpa2_validate_rsn_ie_body(bad, sizeof(bad)) ==
              WIFI_WPA2_ERR_KEY_DATA,
          "pairwise count exceeding the body must be rejected");

    memcpy(bad, body, sizeof(bad));
    bad[14] = 0x02u; /* akm count 2, truncated */
    check(wifi_wpa2_validate_rsn_ie_body(bad, sizeof(bad)) ==
              WIFI_WPA2_ERR_KEY_DATA,
          "akm count exceeding the body must be rejected");

    memcpy(bad, body, sizeof(bad));
    bad[0] = 0x02u; /* version 2 */
    check(wifi_wpa2_validate_rsn_ie_body(bad, sizeof(bad)) ==
              WIFI_WPA2_ERR_KEY_DATA,
          "RSN IE version != 1 must be rejected");

    memcpy(bad, body, sizeof(bad));
    bad[10] = 0x01u; /* pairwise suite not CCMP */
    check(wifi_wpa2_validate_rsn_ie_body(bad, sizeof(bad)) ==
              WIFI_WPA2_ERR_KEY_DATA,
          "no CCMP pairwise suite must be rejected");

    check(wifi_wpa2_validate_rsn_ie_body(body, 17u) == WIFI_WPA2_ERR_KEY_DATA,
          "body shorter than 18 bytes must be rejected");
    check(wifi_wpa2_validate_rsn_ie_body(NULL, 18u) == WIFI_WPA2_ERR_ARGUMENT,
          "NULL body must be rejected");
}

static void test_key_data_gtk(void)
{
    uint8_t gtk[16];
    uint8_t padded[48];

    check(wifi_wpa2_parse_key_data_gtk(FIX_KEYDATA_PLAIN,
                                       sizeof(FIX_KEYDATA_PLAIN), gtk) ==
              WIFI_WPA2_OK,
          "GTK KDE extraction from RSN IE + GTK KDE must succeed");
    check(memcmp(gtk, FIX_GTK, 16) == 0, "extracted GTK must match");

    /* Zero-padded Key Data (48B = 42B payload + 6 zero bytes). */
    memset(padded, 0, sizeof(padded));
    memcpy(padded, FIX_KEYDATA_PLAIN, sizeof(FIX_KEYDATA_PLAIN));
    check(wifi_wpa2_parse_key_data_gtk(padded, sizeof(padded), gtk) ==
              WIFI_WPA2_OK,
          "zero-padded Key Data must parse (trailing zero padding rule)");
    check(memcmp(gtk, FIX_GTK, 16) == 0, "padded Key Data GTK must match");

    /* Non-zero trailing remainder shorter than 2 bytes is rejected. */
    {
        uint8_t oddpad[43];

        memcpy(oddpad, FIX_KEYDATA_PLAIN, sizeof(FIX_KEYDATA_PLAIN));
        oddpad[42] = 0x01u;
        check(wifi_wpa2_parse_key_data_gtk(oddpad, sizeof(oddpad), gtk) ==
                  WIFI_WPA2_ERR_KEY_DATA,
              "non-zero odd trailing byte must be rejected");
    }

    /* No GTK KDE at all. */
    check(wifi_wpa2_parse_key_data_gtk(FIX_KEYDATA_PLAIN, 20u, gtk) ==
              WIFI_WPA2_ERR_GTK,
          "Key Data without a GTK KDE must be rejected");

    /* Truncated IE (declared length runs past the buffer). */
    {
        uint8_t trunc[30];

        memcpy(trunc, FIX_KEYDATA_PLAIN, sizeof(trunc));
        trunc[21] = 0x40u; /* KDE declares 64 bytes of content */
        check(wifi_wpa2_parse_key_data_gtk(trunc, sizeof(trunc), gtk) ==
                  WIFI_WPA2_ERR_KEY_DATA,
              "truncated KDE must be rejected");
    }

    /* Two GTK KDEs: the first one wins. */
    {
        uint8_t two[64];
        size_t off = sizeof(FIX_KEYDATA_PLAIN);
        static const uint8_t other_gtk[16] = {
            0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15
        };

        memcpy(two, FIX_KEYDATA_PLAIN, off);
        two[off++] = 0xDDu;
        two[off++] = 0x14u;
        two[off++] = 0x00u;
        two[off++] = 0x0Fu;
        two[off++] = 0xACu;
        two[off++] = 0x01u;
        memcpy(&two[off], other_gtk, 16);
        off += 16u;
        check(wifi_wpa2_parse_key_data_gtk(two, off, gtk) == WIFI_WPA2_OK,
              "Key Data with two GTK KDEs must parse");
        check(memcmp(gtk, FIX_GTK, 16) == 0,
              "the first valid GTK KDE must be taken");
    }
}

/* Shared fixed parameters for the state-machine tests. */
#define MSG2_LEN 119u
#define MSG4_LEN 99u

static void test_state_machine(void)
{
    uint8_t out[512];
    size_t out_len = 0u;
    enum wifi_wpa2_event event = WIFI_WPA2_EVENT_NONE;
    struct wifi_wpa2_sm sm;
    uint8_t msg1[99];
    uint8_t msg3[141];
    uint8_t tk[16];
    uint8_t gtk[16];
    size_t msg1_len;
    size_t msg3_len;
    enum wifi_wpa2_status res;

    /* ---- msg1 -> msg2 ---- */
    msg1_len = build_ap_frame(msg1, 0x008Au /* ACK|KEY_TYPE|ver */, FIX_REPLAY1,
                              FIX_ANONCE, NULL, 0u, NULL, 1);
    check(msg1_len == 99u, "msg1 frame length must be 99");

    check(wifi_wpa2_sm_init(&sm, FIX_PMK, FIX_STA_MAC, FIX_AP_MAC, mock_rng,
                            (void *)FIX_SNONCE) == WIFI_WPA2_OK,
          "sm_init must succeed");
    check(sm.state == WIFI_WPA2_STATE_IDLE, "initial state must be IDLE");

    res = wifi_wpa2_sm_rx(&sm, msg1, msg1_len, out, sizeof(out), &out_len,
                          &event);
    check(res == WIFI_WPA2_OK && event == WIFI_WPA2_EVENT_SEND_MSG2,
          "valid msg1 must produce SEND_MSG2");
    check(out_len == MSG2_LEN, "msg2 must be 119 bytes");
    check(out[0] == 2u && out[1] == 3u && out[2] == 0u && out[3] == 115u,
          "msg2 EAPOL header: version 2, type 3, length 115");
    check(out[4] == 2u, "msg2 wpa_eapol_key type must be RSN (2)");
    check(out[5] == 0x01u && out[6] == 0x0Au,
          "msg2 key_info must be 0x010A (ver|KEY_TYPE|MIC)");
    check(out[7] == 0u && out[8] == 0u, "msg2 key_length must be 0");
    check(memcmp(&out[9], FIX_REPLAY1, 8) == 0,
          "msg2 replay counter must copy the msg1 replay counter");
    check(memcmp(&out[17], FIX_SNONCE, 32) == 0,
          "msg2 nonce must be the mock RNG SNonce");
    check(out[49] == 0u && out[64] == 0u && out[80] == 0u,
          "msg2 key_iv/key_rsc/key_id must be zero");
    check(memcmp(&out[81], FIX_MSG2_MIC, 16) == 0,
          "msg2 MIC must match the Python oracle KAT");
    check(out[97] == 0u && out[98] == 20u,
          "msg2 key_data_length must be BE16(20)");
    check(memcmp(&out[99], FIX_KEYDATA_PLAIN, 20) == 0,
          "msg2 Key Data must be the 20-byte RSN IE");
    check(wifi_wpa2_eapol_key_verify_mic(FIX_PTK, out, out_len) == WIFI_WPA2_OK,
          "msg2 MIC must verify with the known KCK");

    /* ---- duplicate msg1 in WAIT_M3: idempotent cached msg2 resend ---- */
    {
        uint8_t resent[512];
        size_t resent_len = 0u;
        enum wifi_wpa2_event ev2 = WIFI_WPA2_EVENT_NONE;
        enum wifi_wpa2_status res2;

        res2 = wifi_wpa2_sm_rx(&sm, msg1, msg1_len, resent, sizeof(resent),
                               &resent_len, &ev2);
        check(res2 == WIFI_WPA2_OK && ev2 == WIFI_WPA2_EVENT_SEND_MSG2,
              "duplicate msg1 in WAIT_M3 must resend msg2");
        check(resent_len == out_len && memcmp(resent, out, out_len) == 0,
              "resent msg2 must be byte-identical to the cached msg2");
        check(memcmp(&resent[17], FIX_SNONCE, 32) == 0,
              "duplicate msg1 must not rotate the SNonce");
    }

    /* ---- msg3 (wrong ANonce) ---- */
    {
        static const uint8_t wrong_anonce[32] = {
            0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15,
            16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 32
        };
        uint8_t bad[141];

        msg3_len = build_ap_frame(bad, 0x03CAu, FIX_REPLAY2, wrong_anonce,
                                  FIX_KEYDATA_PLAIN, sizeof(FIX_KEYDATA_PLAIN),
                                  FIX_PTK, 1);
        check(wifi_wpa2_sm_rx(&sm, bad, msg3_len, out, sizeof(out), &out_len,
                              &event) == WIFI_WPA2_ERR_ANONCE,
              "msg3 with a different ANonce must be rejected");
        check(sm.state == WIFI_WPA2_STATE_WAIT_M3,
              "state must stay WAIT_M3 after an ANonce mismatch");
    }

    /* ---- msg3 with equal replay counter ---- */
    {
        uint8_t bad[141];

        msg3_len = build_ap_frame(bad, 0x03CAu, FIX_REPLAY1, FIX_ANONCE,
                                  FIX_KEYDATA_PLAIN, sizeof(FIX_KEYDATA_PLAIN),
                                  FIX_PTK, 1);
        check(wifi_wpa2_sm_rx(&sm, bad, msg3_len, out, sizeof(out), &out_len,
                              &event) == WIFI_WPA2_ERR_REPLAY,
              "msg3 with an equal replay counter must be rejected");
        check(sm.state == WIFI_WPA2_STATE_WAIT_M3 &&
                  memcmp(sm.rx_replay_counter, FIX_REPLAY1, 8) == 0,
              "equal-replay rejection must not touch state or rx_replay_counter");
    }

    /* ---- msg3 with tampered MIC ---- */
    {
        uint8_t bad[141];
        uint8_t replay_before[8];

        memcpy(replay_before, sm.rx_replay_counter, 8);
        msg3_len = build_ap_frame(bad, 0x03CAu, FIX_REPLAY2, FIX_ANONCE,
                                  FIX_KEYDATA_PLAIN, sizeof(FIX_KEYDATA_PLAIN),
                                  FIX_PTK, 0 /* invalid MIC */);
        check(wifi_wpa2_sm_rx(&sm, bad, msg3_len, out, sizeof(out), &out_len,
                              &event) == WIFI_WPA2_ERR_MIC,
              "msg3 with a tampered MIC must be rejected");
        check(sm.state == WIFI_WPA2_STATE_WAIT_M3 &&
                  memcmp(sm.rx_replay_counter, replay_before, 8) == 0 &&
                  !sm.gtk_set && !sm.keys_taken,
              "MIC failure must not update state, replay counter, GTK");
        /* A correct msg3 must still succeed afterwards. */
        msg3_len = build_ap_frame(msg3, 0x03CAu, FIX_REPLAY2, FIX_ANONCE,
                                  FIX_KEYDATA_PLAIN, sizeof(FIX_KEYDATA_PLAIN),
                                  FIX_PTK, 1);
        check(wifi_wpa2_sm_rx(&sm, msg3, msg3_len, out, sizeof(out), &out_len,
                              &event) == WIFI_WPA2_OK &&
                  event == WIFI_WPA2_EVENT_SEND_MSG4,
              "correct msg3 after a rejected one must still complete");
    }

    /* ---- msg4 checks ---- */
    check(out_len == MSG4_LEN, "msg4 must be 99 bytes");
    check(out[0] == 2u && out[1] == 3u && out[2] == 0u && out[3] == 95u,
          "msg4 EAPOL header: length BE16(95)");
    check(out[5] == 0x03u && out[6] == 0x0Au,
          "msg4 key_info must be 0x030A when msg3 carries SECURE");
    check(memcmp(&out[9], FIX_REPLAY2, 8) == 0,
          "msg4 replay counter must copy the msg3 replay counter");
    check(out[17] == 0u && out[48] == 0u, "msg4 nonce must be zero");
    check(out[97] == 0u && out[98] == 0u, "msg4 key_data_length must be 0");
    check(wifi_wpa2_eapol_key_verify_mic(FIX_PTK, out, out_len) == WIFI_WPA2_OK,
          "msg4 MIC must verify with the known KCK");
    check(sm.state == WIFI_WPA2_STATE_COMPLETED, "state must be COMPLETED");
    check(memcmp(sm.rx_replay_counter, FIX_REPLAY2, 8) == 0,
          "rx_replay_counter must be committed to the msg3 value");

    check(wifi_wpa2_install_keys(&sm, tk, gtk) == WIFI_WPA2_OK,
          "install_keys must succeed once in COMPLETED");
    check(memcmp(tk, &FIX_PTK[32], 16) == 0, "TK must be PTK[32..47]");
    check(memcmp(gtk, FIX_GTK, 16) == 0, "GTK must match the KDE value");
    check(wifi_wpa2_install_keys(&sm, tk, gtk) == WIFI_WPA2_ERR_KEYS_TAKEN,
          "install_keys must be one-shot");
    check(wifi_wpa2_sm_rx(&sm, msg1, msg1_len, out, sizeof(out), &out_len,
                          &event) == WIFI_WPA2_ERR_STATE,
          "msg1 in COMPLETED must be a state error");
    {
        uint8_t bad[141];

        msg3_len = build_ap_frame(bad, 0x03CAu, FIX_REPLAY2, FIX_ANONCE,
                                  FIX_KEYDATA_PLAIN, sizeof(FIX_KEYDATA_PLAIN),
                                  FIX_PTK, 1);
        check(wifi_wpa2_sm_rx(&sm, bad, msg3_len, out, sizeof(out), &out_len,
                              &event) == WIFI_WPA2_ERR_STATE,
              "msg3 in COMPLETED must be a state error");
    }
}

static void test_state_machine_encrypted(void)
{
    uint8_t out[512];
    size_t out_len = 0u;
    enum wifi_wpa2_event event = WIFI_WPA2_EVENT_NONE;
    struct wifi_wpa2_sm sm;
    uint8_t msg1[99];
    uint8_t msg3[155];
    uint8_t msg3_bad[155];
    uint8_t tk[16];
    uint8_t gtk[16];
    size_t msg1_len;
    size_t msg3_len;
    uint8_t replay_before[8];

    msg1_len = build_ap_frame(msg1, 0x008Au, FIX_REPLAY1, FIX_ANONCE, NULL, 0u,
                              NULL, 1);
    check(wifi_wpa2_sm_init(&sm, FIX_PMK, FIX_STA_MAC, FIX_AP_MAC, mock_rng,
                            (void *)FIX_SNONCE) == WIFI_WPA2_OK,
          "encrypted-case sm_init");
    check(wifi_wpa2_sm_rx(&sm, msg1, msg1_len, out, sizeof(out), &out_len,
                          &event) == WIFI_WPA2_OK,
          "encrypted-case msg1 accepted");

    /* ENCR_KEY_DATA msg3 with the wrapped Key Data (Python wrap oracle). */
    msg3_len = build_ap_frame(msg3, 0x13CAu /* +ENCR_KEY_DATA */, FIX_REPLAY2,
                              FIX_ANONCE, FIX_KEYDATA_WRAPPED,
                              sizeof(FIX_KEYDATA_WRAPPED), FIX_PTK, 1);
    check(msg3_len == 155u, "encrypted msg3 frame length must be 155");
    memcpy(replay_before, sm.rx_replay_counter, 8);
    check(wifi_wpa2_sm_rx(&sm, msg3, msg3_len, out, sizeof(out), &out_len,
                          &event) == WIFI_WPA2_OK &&
              event == WIFI_WPA2_EVENT_SEND_MSG4,
          "encrypted msg3 must complete the handshake");
    check(out_len == MSG4_LEN && out[5] == 0x03u && out[6] == 0x0Au,
          "encrypted-case msg4 header and key_info 0x030A");
    check(wifi_wpa2_install_keys(&sm, tk, gtk) == WIFI_WPA2_OK,
          "encrypted-case install_keys");
    check(memcmp(gtk, FIX_GTK, 16) == 0 &&
              memcmp(tk, &FIX_PTK[32], 16) == 0,
          "encrypted-case TK/GTK must match the Python model");

    /* Tampered wrapped Key Data -> unwrap integrity failure, no state change,
     * and the handshake can still be completed afterwards (fresh SM). */
    check(wifi_wpa2_sm_init(&sm, FIX_PMK, FIX_STA_MAC, FIX_AP_MAC, mock_rng,
                            (void *)FIX_SNONCE) == WIFI_WPA2_OK,
          "fresh sm for tamper case");
    check(wifi_wpa2_sm_rx(&sm, msg1, msg1_len, out, sizeof(out), &out_len,
                          &event) == WIFI_WPA2_OK,
          "tamper-case msg1 accepted");
    memcpy(msg3_bad, msg3, msg3_len);
    msg3_bad[110] = (uint8_t)(msg3_bad[110] ^ 0x01u);
    /* The MIC covers Key Data: recompute it so the tamper is isolated to
     * the unwrap integrity layer (otherwise the MIC check rejects first). */
    {
        uint8_t remic[16];

        check(wifi_wpa2_eapol_key_mic(FIX_PTK, msg3_bad, msg3_len, remic) ==
                  WIFI_WPA2_OK,
              "re-MIC after KD tamper");
        memcpy(&msg3_bad[81], remic, 16);
    }
    memcpy(replay_before, sm.rx_replay_counter, 8);
    check(wifi_wpa2_sm_rx(&sm, msg3_bad, msg3_len, out, sizeof(out), &out_len,
                          &event) == WIFI_WPA2_ERR_UNWRAP,
          "tampered wrapped Key Data must fail unwrap");
    check(sm.state == WIFI_WPA2_STATE_WAIT_M3 &&
              memcmp(sm.rx_replay_counter, replay_before, 8) == 0 &&
              !sm.gtk_set,
          "unwrap failure must not mutate state/replay/GTK");
    check(wifi_wpa2_install_keys(&sm, tk, gtk) == WIFI_WPA2_ERR_NOT_COMPLETE,
          "install_keys before COMPLETED must be refused");
    check(wifi_wpa2_sm_rx(&sm, msg3, msg3_len, out, sizeof(out), &out_len,
                          &event) == WIFI_WPA2_OK,
          "correct encrypted msg3 after a tampered one must complete");
}

static void test_state_machine_edge_cases(void)
{
    uint8_t out[512];
    size_t out_len = 0u;
    enum wifi_wpa2_event event = WIFI_WPA2_EVENT_NONE;
    struct wifi_wpa2_sm sm;
    uint8_t msg1[99];
    uint8_t msg3[141];
    size_t msg1_len;
    size_t msg3_len;

    msg1_len = build_ap_frame(msg1, 0x008Au, FIX_REPLAY1, FIX_ANONCE, NULL, 0u,
                              NULL, 1);
    msg3_len = build_ap_frame(msg3, 0x03CAu, FIX_REPLAY2, FIX_ANONCE,
                              FIX_KEYDATA_PLAIN, sizeof(FIX_KEYDATA_PLAIN),
                              FIX_PTK, 1);

    /* msg3 in IDLE. */
    check(wifi_wpa2_sm_init(&sm, FIX_PMK, FIX_STA_MAC, FIX_AP_MAC, mock_rng,
                            (void *)FIX_SNONCE) == WIFI_WPA2_OK,
          "edge-case sm_init");
    check(wifi_wpa2_sm_rx(&sm, msg3, msg3_len, out, sizeof(out), &out_len,
                          &event) == WIFI_WPA2_ERR_STATE,
          "msg3 in IDLE must be a state error");
    check(sm.state == WIFI_WPA2_STATE_IDLE, "state must stay IDLE");

    /* msg1 with the MIC bit set. */
    {
        uint8_t bad[99];

        msg1_len = build_ap_frame(bad, 0x018Au /* ACK|KEY_TYPE|MIC|ver */,
                                  FIX_REPLAY1, FIX_ANONCE, NULL, 0u, NULL, 1);
        /* With the MIC bit set the frame is msg3-class, and in IDLE the
         * msg3 handler rejects it by state before anything else. */
        check(wifi_wpa2_sm_rx(&sm, bad, 99u, out, sizeof(out), &out_len,
                              &event) == WIFI_WPA2_ERR_STATE,
              "msg1 carrying the MIC bit must be rejected");
    }

    /* msg1 without ACK. */
    {
        uint8_t bad[99];

        msg1_len = build_ap_frame(bad, 0x000Au /* KEY_TYPE|ver, no ACK */,
                                  FIX_REPLAY1, FIX_ANONCE, NULL, 0u, NULL, 1);
        check(wifi_wpa2_sm_rx(&sm, bad, 99u, out, sizeof(out), &out_len,
                              &event) == WIFI_WPA2_ERR_KEY_INFO,
              "msg1 without ACK must be rejected");
    }

    /* Reserved key_index bits, REQUEST, SMK bits. */
    {
        uint8_t bad[99];

        msg1_len = build_ap_frame(bad, 0x009Au /* +key_index bit 4 */,
                                  FIX_REPLAY1, FIX_ANONCE, NULL, 0u, NULL, 1);
        check(wifi_wpa2_sm_rx(&sm, bad, 99u, out, sizeof(out), &out_len,
                              &event) == WIFI_WPA2_ERR_KEY_INFO,
              "reserved key_index bits must be rejected");
    }
    {
        uint8_t bad[99];

        msg1_len = build_ap_frame(bad, 0x088Au /* +REQUEST */,
                                  FIX_REPLAY1, FIX_ANONCE, NULL, 0u, NULL, 1);
        check(wifi_wpa2_sm_rx(&sm, bad, 99u, out, sizeof(out), &out_len,
                              &event) == WIFI_WPA2_ERR_KEY_INFO,
              "REQUEST bit must be rejected");
    }
    {
        uint8_t bad[99];

        msg1_len = build_ap_frame(bad, 0x288Au /* +SMK */,
                                  FIX_REPLAY1, FIX_ANONCE, NULL, 0u, NULL, 1);
        check(wifi_wpa2_sm_rx(&sm, bad, 99u, out, sizeof(out), &out_len,
                              &event) == WIFI_WPA2_ERR_KEY_INFO,
              "SMK_MESSAGE bit must be rejected");
    }

    /* Non-HMAC-SHA1 key_info type (e.g. ver=1 MD5 or ver=3 CMAC). */
    {
        uint8_t bad[99];

        msg1_len = build_ap_frame(bad, 0x0089u /* ver=1 */,
                                  FIX_REPLAY1, FIX_ANONCE, NULL, 0u, NULL, 1);
        check(wifi_wpa2_parse_eapol_key(bad, 99u, &(struct wifi_wpa2_eapol_key){0}) ==
                  WIFI_WPA2_OK,
              "ver=1 frame is structurally valid");
        check(wifi_wpa2_sm_rx(&sm, bad, 99u, out, sizeof(out), &out_len,
                              &event) == WIFI_WPA2_ERR_KEY_INFO,
              "key_info type != HMAC_SHA1_AES must be rejected");
    }

    /* RNG failure must not corrupt state. */
    check(wifi_wpa2_sm_init(&sm, FIX_PMK, FIX_STA_MAC, FIX_AP_MAC,
                            failing_rng, NULL) == WIFI_WPA2_OK,
          "failing-rng sm_init");
    check(wifi_wpa2_sm_rx(&sm, msg1, msg1_len, out, sizeof(out), &out_len,
                          &event) == WIFI_WPA2_ERR_RNG,
          "RNG failure must produce ERR_RNG");
    check(sm.state == WIFI_WPA2_STATE_IDLE && !sm.ptk_set && !sm.snonce_set,
          "RNG failure must leave the state machine untouched");

    /* Output capacity too small. */
    check(wifi_wpa2_sm_init(&sm, FIX_PMK, FIX_STA_MAC, FIX_AP_MAC, mock_rng,
                            (void *)FIX_SNONCE) == WIFI_WPA2_OK,
          "capacity-case sm_init");
    check(wifi_wpa2_sm_rx(&sm, msg1, msg1_len, out, 50u, &out_len, &event) ==
              WIFI_WPA2_ERR_CAPACITY,
          "msg2 output buffer smaller than 119 must report CAPACITY");
    check(wifi_wpa2_sm_rx(&sm, msg1, msg1_len, out, sizeof(out), &out_len,
                          &event) == WIFI_WPA2_OK,
          "capacity rejection must not consume the msg1");
}

static void test_self_fuzz(void)
{
    uint8_t frame[1123];
    uint8_t out[512];
    size_t out_len = 0u;
    enum wifi_wpa2_event event = WIFI_WPA2_EVENT_NONE;
    struct wifi_wpa2_sm sm;
    struct wifi_wpa2_eapol_key key;
    uint8_t gtk[16];
    uint8_t unwrap_out[1024];
    size_t unwrap_len = 0u;
    int i;

    lcg_state = 0x57415041u; /* "WAPA" */
    check(wifi_wpa2_sm_init(&sm, FIX_PMK, FIX_STA_MAC, FIX_AP_MAC, mock_rng,
                            (void *)FIX_SNONCE) == WIFI_WPA2_OK,
          "fuzz sm_init");

    for (i = 0; i < 3000; ++i) {
        size_t len = (size_t)(lcg_next() | (lcg_next() << 8)) % 1124u;
        size_t k;

        for (k = 0; k < len; ++k) {
            frame[k] = lcg_next();
        }
        /* Structural parse, RSN validation, GTK extraction, unwrap, and the
         * state machine must all survive arbitrary garbage. */
        (void)wifi_wpa2_parse_eapol_key(frame, len, &key);
        (void)wifi_wpa2_validate_rsn_ie_body(frame, len);
        (void)wifi_wpa2_parse_key_data_gtk(frame, len, gtk);
        (void)wifi_wpa2_aes_key_unwrap(FIX_PTK, frame, len, unwrap_out,
                                       sizeof(unwrap_out), &unwrap_len);
        (void)wifi_wpa2_sm_rx(&sm, frame, len, out, sizeof(out), &out_len,
                              &event);
    }
    check(failures == 0, "fuzzing found no crash (process still alive)");
}

/* ------------------------------------------------------------------ */
/* Harness mode (driven by tests/test_wifi_wpa2.py)                    */
/* ------------------------------------------------------------------ */

static struct wifi_wpa2_sm g_sm;
static uint8_t g_snonce_seed[32];
static int g_snonce_seeded;

static int harness_rng(void *user, uint8_t *out, size_t len)
{
    size_t i;

    if (g_snonce_seeded) {
        for (i = 0; i < len; ++i) {
            out[i] = g_snonce_seed[i % 32];
        }
    } else {
        for (i = 0; i < len; ++i) {
            out[i] = lcg_next();
        }
    }
    (void)user;
    return 0;
}

static void sm_reset(void)
{
    memset(&g_sm, 0, sizeof(g_sm));
    g_snonce_seeded = 0;
    lcg_state = 0x31323334u;
}

static int run_harness_line(const char *line)
{
    char cmd[32];
    char a1[4600];
    char a2[4600];
    char a3[4600];
    char a4[4600];
    char a5[4600];
    uint8_t buf1[2304];
    uint8_t buf2[2304];
    uint8_t out[2304];
    size_t l1;
    size_t l2;
    size_t out_len = 0u;
    enum wifi_wpa2_event event = WIFI_WPA2_EVENT_NONE;
    a1[0] = '\0';
    a2[0] = '\0';
    a3[0] = '\0';
    a4[0] = '\0';
    a5[0] = '\0';
    int n = sscanf(line, "%31s %4599s %4599s %4599s %4599s %4599s", cmd, a1, a2, a3,
                   a4, a5);

    if (n < 1) {
        return 0;
    }
    l1 = parse_hex(a1, buf1, sizeof(buf1));
    l2 = parse_hex(a2, buf2, sizeof(buf2));

    if (strcmp(cmd, "SHA1") == 0) {
        struct wifi_wpa2_sha1_ctx ctx;
        uint8_t digest[20];

        wifi_wpa2_sha1_init(&ctx);
        wifi_wpa2_sha1_update(&ctx, buf1, l1);
        wifi_wpa2_sha1_final(&ctx, digest);
        printf("SHA1 ");
        print_hex(digest, 20);
        printf("\n");
    } else if (strcmp(cmd, "HMAC") == 0) {
        uint8_t mac[20];

        if (wifi_wpa2_hmac_sha1(buf1, l1, buf2, l2, mac) != WIFI_WPA2_OK) {
            printf("HMAC ERR\n");
        } else {
            printf("HMAC ");
            print_hex(mac, 20);
            printf("\n");
        }
    } else if (strcmp(cmd, "PBKDF2") == 0 && n >= 5) {
        uint32_t iter;
        uint32_t dklen;

        sscanf(a3, "%u", &iter);
        sscanf(a4, "%u", &dklen);
        {
            enum wifi_wpa2_status pbr =
                wifi_wpa2_pbkdf2_sha1(buf1, l1, buf2, l2, iter, out, dklen);
            if (pbr == WIFI_WPA2_OK) {
                printf("PBKDF2 ");
                print_hex(out, dklen);
                printf("\n");
            } else {
                printf("PBKDF2 ERR %d\n", (int)pbr);
            }
        }
    } else if (strcmp(cmd, "PRF") == 0 && n >= 5) {
        uint8_t data[1024];
        uint8_t prf_out[1024];
        uint32_t outlen = 0u;
        size_t ld = parse_hex(a3, data, sizeof(data));

        sscanf(a4, "%u", &outlen);
        if (wifi_wpa2_prf_sha1(buf1, l1, buf2, l2, data, ld, prf_out,
                               outlen) == WIFI_WPA2_OK) {
            printf("PRF ");
            print_hex(prf_out, outlen);
            printf("\n");
        } else {
            printf("PRF ERR\n");
        }
    } else if (strcmp(cmd, "PTK") == 0 && n >= 6) {
        uint8_t pmk[32];
        uint8_t sta[6];
        uint8_t ap[6];
        uint8_t anonce[32];
        uint8_t snonce[32];
        uint8_t ptk[48];
        size_t lpmk = parse_hex(a1, pmk, sizeof(pmk));
        size_t lsta = parse_hex(a2, sta, sizeof(sta));
        size_t lap = parse_hex(a3, ap, sizeof(ap));
        size_t lan = parse_hex(a4, anonce, sizeof(anonce));
        size_t lsn = parse_hex(a5, snonce, sizeof(snonce));

        if (lpmk != 32u || lsta != 6u || lap != 6u || lan != 32u || lsn != 32u) {
            printf("PTK ERR\n");
        } else if (wifi_wpa2_pmk_to_ptk(pmk, sta, ap, anonce, snonce, ptk) ==
                   WIFI_WPA2_OK) {
            printf("PTK ");
            print_hex(ptk, 48);
            printf("\n");
        } else {
            printf("PTK ERR\n");
        }
    } else if (strcmp(cmd, "AESDEC") == 0) {
        uint8_t block[16];

        if (l1 != 16u || l2 != 16u ||
            wifi_wpa2_aes128_decrypt(buf1, buf2, block) != WIFI_WPA2_OK) {
            printf("AESDEC ERR\n");
        } else {
            printf("AESDEC ");
            print_hex(block, 16);
            printf("\n");
        }
    } else if (strcmp(cmd, "UNWRAP") == 0) {
        size_t out_len2 = 0u;
        enum wifi_wpa2_status r;

        memset(out, 0xAA, sizeof(out));
        r = wifi_wpa2_aes_key_unwrap(buf1, buf2, l2, out, sizeof(out),
                                     &out_len2);
        if (r == WIFI_WPA2_OK) {
            printf("UNWRAP ");
            print_hex(out, out_len2);
            printf("\n");
        } else {
            printf("UNWRAP ERR %d ", (int)r);
            print_hex(out, 8); /* sentinel prefix for the Python check */
            printf("\n");
        }
    } else if (strcmp(cmd, "RSN") == 0) {
        enum wifi_wpa2_status r = wifi_wpa2_validate_rsn_ie_body(buf1, l1);

        printf("RSN %s %d\n", r == WIFI_WPA2_OK ? "OK" : "ERR", (int)r);
    } else if (strcmp(cmd, "KDGTK") == 0) {
        uint8_t gtk[16];
        enum wifi_wpa2_status r = wifi_wpa2_parse_key_data_gtk(buf1, l1, gtk);

        if (r == WIFI_WPA2_OK) {
            printf("KDGTK OK ");
            print_hex(gtk, 16);
            printf("\n");
        } else {
            printf("KDGTK ERR %d\n", (int)r);
        }
    } else if (strcmp(cmd, "PARSE") == 0) {
        struct wifi_wpa2_eapol_key key;
        enum wifi_wpa2_status r = wifi_wpa2_parse_eapol_key(buf1, l1, &key);

        if (r == WIFI_WPA2_OK) {
            printf("PARSE OK ki=%04x kl=%u kdlen=%u rc=", key.key_info,
                   (unsigned)key.key_length, (unsigned)key.key_data_len);
            print_hex(key.replay_counter, 8);
            printf("\n");
        } else {
            printf("PARSE ERR %d\n", (int)r);
        }
    } else if (strcmp(cmd, "MIC") == 0 && n >= 3) {
        /* MIC <kckhex> <framehex>: verify + compute. */
        uint8_t mic[16];

        if (l1 != 16u) {
            printf("MIC ERR\n");
        } else if (wifi_wpa2_eapol_key_mic(buf1, buf2, l2, mic) !=
                   WIFI_WPA2_OK) {
            printf("MIC ERR\n");
        } else {
            printf("MIC ");
            print_hex(mic, 16);
            printf(" v=%d\n",
                   wifi_wpa2_eapol_key_verify_mic(buf1, buf2, l2) ==
                           WIFI_WPA2_OK
                       ? 1
                       : 0);
        }
    } else if (strcmp(cmd, "SM_INIT") == 0 && n >= 4) {
        uint8_t snonce_in[32];
        uint8_t ap[6];
        size_t ls = 0u;
        size_t l3;

        sm_reset();
        if (strcmp(a4, "-") != 0) {
            ls = parse_hex(a4, snonce_in, sizeof(snonce_in));
            if (ls == 32u) {
                memcpy(g_snonce_seed, snonce_in, 32);
                g_snonce_seeded = 1;
            }
        }
        l3 = parse_hex(a3, ap, sizeof(ap));
        if (l1 != 32u || l2 != 6u || l3 != 6u) {
            printf("SM_INIT ERR\n");
        } else if (wifi_wpa2_sm_init(&g_sm, buf1, buf2, ap, harness_rng,
                                     NULL) == WIFI_WPA2_OK) {
            printf("SM_INIT OK\n");
        } else {
            printf("SM_INIT ERR\n");
        }
    } else if (strcmp(cmd, "SM_RX") == 0) {
        enum wifi_wpa2_status r;

        memset(out, 0, sizeof(out));
        r = wifi_wpa2_sm_rx(&g_sm, buf1, l1, out, sizeof(out), &out_len,
                            &event);
        if (r == WIFI_WPA2_OK) {
            printf("SM_RX EV=%d LEN=%zu ", (int)event, out_len);
            print_hex(out, out_len);
            printf("\n");
        } else {
            printf("SM_RX ERR %d\n", (int)r);
        }
    } else if (strcmp(cmd, "SM_STATE") == 0) {
        printf("SM_STATE %d\n", (int)g_sm.state);
    } else if (strcmp(cmd, "SM_REPLAY") == 0) {
        printf("SM_REPLAY ");
        print_hex(g_sm.rx_replay_counter, 8);
        printf("\n");
    } else if (strcmp(cmd, "SM_SNONCE") == 0) {
        printf("SM_SNONCE ");
        print_hex(g_sm.snonce, 32);
        printf("\n");
    } else if (strcmp(cmd, "SM_KEYS") == 0) {
        uint8_t tk[16];
        uint8_t gtk[16];
        enum wifi_wpa2_status r = wifi_wpa2_install_keys(&g_sm, tk, gtk);

        if (r == WIFI_WPA2_OK) {
            printf("SM_KEYS ");
            print_hex(tk, 16);
            printf(" ");
            print_hex(gtk, 16);
            printf("\n");
        } else {
            printf("SM_KEYS ERR %d\n", (int)r);
        }
    } else if (strcmp(cmd, "FZ") == 0 && n >= 2) {
        /* FZ <count>: feed <count> pseudo-random frames to SM_RX/PARSE/RSN. */
        uint32_t count = 0u;
        uint8_t frame[1123];
        uint32_t k;

        sscanf(a1, "%u", &count);
        for (k = 0; k < count; ++k) {
            size_t len = (size_t)(lcg_next() | ((size_t)lcg_next() << 8)) %
                         1124u;
            size_t j;
            struct wifi_wpa2_eapol_key key;
            uint8_t gtk[16];

            for (j = 0; j < len; ++j) {
                frame[j] = lcg_next();
            }
            (void)wifi_wpa2_parse_eapol_key(frame, len, &key);
            (void)wifi_wpa2_validate_rsn_ie_body(frame, len);
            (void)wifi_wpa2_parse_key_data_gtk(frame, len, gtk);
            (void)wifi_wpa2_sm_rx(&g_sm, frame, len, out, sizeof(out),
                                  &out_len, &event);
        }
        printf("FZ OK %u\n", count);
    } else {
        printf("UNKNOWN\n");
    }
    fflush(stdout);
    return 0;
}

static void run_harness(void)
{
    char line[8192];

    lcg_state = 0x31323334u;
    memset(&g_sm, 0, sizeof(g_sm));
    while (fgets(line, sizeof(line), stdin) != NULL) {
        size_t len = strlen(line);

        while (len > 0u && (line[len - 1] == '\n' || line[len - 1] == '\r')) {
            line[--len] = '\0';
        }
        if (len == 0u) {
            continue;
        }
        run_harness_line(line);
    }
}

int main(int argc, char **argv)
{
    if (argc > 1 && strcmp(argv[1], "--harness") == 0) {
        run_harness();
        return 0;
    }

    test_sha1();
    test_hmac();
    test_pbkdf2();
    test_aes_unwrap();
    test_prf_ptk();
    test_eapol_codec();
    test_rsn_ie();
    test_key_data_gtk();
    test_state_machine();
    test_state_machine_encrypted();
    test_state_machine_edge_cases();
    test_self_fuzz();

    if (failures != 0) {
        fprintf(stderr, "FAIL: %d check(s) failed\n", failures);
        return 1;
    }
    printf("WPA2-TEST-OK\n");
    return 0;
}
