/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Pure-host WPA2-PSK (CCMP-128, AKM 00-0F-AC:2) four-way handshake core.
 *
 * Self-contained portable C11 freestanding crypto and EAPOL-Key/RSN codecs:
 *   - SHA-1 (FIPS 180-1 / RFC 3174), HMAC-SHA1 (RFC 2104, RFC 2202 vectors);
 *   - PBKDF2-HMAC-SHA1 PMK derivation (RFC 2898, IEEE 802.11i: 4096
 *     iterations, 32-byte output; RFC 6070 vectors);
 *   - PRF-384 PTK derivation ("Pairwise key expansion" label including the
 *     trailing NUL, per wpa_supplicant 2.11 src/crypto/sha1-prf.c:29-69 and
 *     src/common/wpa_common.c:393-437, pinned commit
 *     d945ddd368085f255e68328f2d3b020ceea359af, tag hostap_2_11);
 *   - AES-128 decrypt (FIPS-197) and RFC 3394 AES Key Unwrap for msg3
 *     encrypted Key Data;
 *   - strict EAPOL-Key frame codec (byte offsets fixed by the card) and RSN
 *     IE body validation/construction;
 *   - 4-way handshake state machine with constant-time MIC checks, monotonic
 *     replay counters, idempotent msg2 retransmission and GTK KDE extraction.
 *
 * Freestanding rules: only <stdint.h>/<stddef.h>/<stdbool.h>, no libc calls,
 * no allocation, no recursion, no global mutable state. Every multi-byte
 * field is assembled with explicit byte shifts; unaligned pointer casts are
 * never used.
 */
#ifndef WIFI_WPA2_H
#define WIFI_WPA2_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Fixed protocol lengths (bytes). */
#define WIFI_WPA2_MAC_LEN 6u
#define WIFI_WPA2_NONCE_LEN 32u
#define WIFI_WPA2_REPLAY_COUNTER_LEN 8u
#define WIFI_WPA2_SHA1_DIGEST_LEN 20u
#define WIFI_WPA2_SHA1_BLOCK_LEN 64u
#define WIFI_WPA2_MIC_LEN 16u
#define WIFI_WPA2_PMK_LEN 32u
#define WIFI_WPA2_PTK_LEN 48u
#define WIFI_WPA2_KCK_LEN 16u
#define WIFI_WPA2_KEK_LEN 16u
#define WIFI_WPA2_TK_LEN 16u
#define WIFI_WPA2_GTK_LEN 16u

/* Software fixed upper bound for EAPOL-Key Data (no allocation allowed, so
 * the codec copies frames into a stack buffer bounded by this constant;
 * 1024 bytes covers every realistic GTK/RSN KDE payload). */
#define WIFI_WPA2_MAX_KEY_DATA 1024u

/* Full EAPOL-Key frame with key_data_len == 0:
 * 4B EAPOL header + 77B wpa_eapol_key fixed part + 16B MIC + 2B
 * key_data_length = 99 bytes; total frame length is 99 + key_data_len. */
#define WIFI_WPA2_EAPOL_KEY_BASE_LEN 99u
#define WIFI_WPA2_EAPOL_MIC_OFFSET 81u /* key_mic at buf[81..96] */
#define WIFI_WPA2_EAPOL_KEY_DATA_LEN_OFFSET 97u /* BE16 at buf[97..98] */

/* Complete 20-byte RSN IE sent in msg2 Key Data (element header included:
 * id 0x30, len 18, version 1, group CCMP-128, 1x pairwise CCMP-128,
 * 1x AKM PSK). */
#define WIFI_WPA2_RSN_IE_LEN 20u

/* Passphrase/SSID bounds (IEEE 802.11): passphrase 8..63 printable ASCII
 * (0x20..0x7E), SSID 1..32 bytes, PBKDF2 iterations fixed at 4096. */
#define WIFI_WPA2_PASSPHRASE_MIN_LEN 8u
#define WIFI_WPA2_PASSPHRASE_MAX_LEN 63u
#define WIFI_WPA2_SSID_MIN_LEN 1u
#define WIFI_WPA2_SSID_MAX_LEN 32u
#define WIFI_WPA2_PBKDF2_ITERATIONS 4096u
#define WIFI_WPA2_PBKDF2_MAX_OUT_LEN 32u

/* wpa_supplicant 2.11 wpa_common.h:206-223 key_info bits (stored BE16). */
#define WIFI_WPA2_KEY_INFO_TYPE_MASK 0x0007u
#define WIFI_WPA2_KEY_INFO_TYPE_HMAC_SHA1_AES 0x0002u
#define WIFI_WPA2_KEY_INFO_KEY_TYPE 0x0008u /* 1 = pairwise */
#define WIFI_WPA2_KEY_INFO_INSTALL 0x0040u
#define WIFI_WPA2_KEY_INFO_ACK 0x0080u
#define WIFI_WPA2_KEY_INFO_MIC 0x0100u
#define WIFI_WPA2_KEY_INFO_SECURE 0x0200u
#define WIFI_WPA2_KEY_INFO_ERROR 0x0400u
#define WIFI_WPA2_KEY_INFO_REQUEST 0x0800u
#define WIFI_WPA2_KEY_INFO_ENCR_KEY_DATA 0x1000u
#define WIFI_WPA2_KEY_INFO_SMK_MESSAGE 0x2000u
#define WIFI_WPA2_KEY_INFO_KEY_INDEX_MASK 0x0030u /* reserved, must be 0 */

/* Status codes. */
enum wifi_wpa2_status {
    WIFI_WPA2_OK = 0,
    WIFI_WPA2_ERR_ARGUMENT,    /* NULL pointer or impossible argument */
    WIFI_WPA2_ERR_STATE,       /* unexpected state machine state */
    WIFI_WPA2_ERR_FRAME,       /* strict EAPOL length/field validation */
    WIFI_WPA2_ERR_VERSION,     /* EAPOL version != 2 */
    WIFI_WPA2_ERR_TYPE,        /* pkt[1] != 3 or wpa_eapol_key type != 2 */
    WIFI_WPA2_ERR_KEY_INFO,    /* unsupported/forbidden key_info bits */
    WIFI_WPA2_ERR_REPLAY,      /* replay counter not strictly increasing */
    WIFI_WPA2_ERR_MIC,         /* MIC mismatch (constant-time check) */
    WIFI_WPA2_ERR_ANONCE,      /* msg3 ANonce differs from msg1 */
    WIFI_WPA2_ERR_KEY_DATA,    /* malformed Key Data IE sequence */
    WIFI_WPA2_ERR_UNWRAP,      /* RFC 3394 unwrap integrity check failed */
    WIFI_WPA2_ERR_GTK,         /* no 16-byte GTK KDE found */
    WIFI_WPA2_ERR_RNG,         /* injected RNG failed */
    WIFI_WPA2_ERR_CAPACITY,    /* caller output buffer too small */
    WIFI_WPA2_ERR_KEYS_TAKEN,  /* install_keys already called once */
    WIFI_WPA2_ERR_NOT_COMPLETE /* handshake not COMPLETED yet */
};

/* State machine states. */
enum wifi_wpa2_state {
    WIFI_WPA2_STATE_IDLE = 0,
    WIFI_WPA2_STATE_WAIT_M3 = 1,
    WIFI_WPA2_STATE_COMPLETED = 2
};

/* Events returned by wifi_wpa2_sm_rx(); the produced frame (if any) is
 * written to the caller-provided output buffer. Pure return-value style:
 * no hidden callbacks or I/O. The values are offset above every status code
 * so internal helpers can return either without collision. */
enum wifi_wpa2_event {
    WIFI_WPA2_EVENT_NONE = 0,
    WIFI_WPA2_EVENT_SEND_MSG2 = 100,
    WIFI_WPA2_EVENT_SEND_MSG4 = 101
};

/* Streaming SHA-1 context (RFC 3174): update() accepts arbitrary chunk
 * lengths, final() writes the 20-byte digest and leaves the context
 * consumed. */
struct wifi_wpa2_sha1_ctx {
    uint32_t state[5];
    uint64_t bits;   /* total message length in bits */
    uint8_t block[64];
    size_t used;
};

/* Streaming HMAC-SHA1 context (RFC 2104, block size 64). Keys longer than
 * 64 bytes are first compressed with SHA-1 (RFC 2202 cases 6/7). */
struct wifi_wpa2_hmac_sha1_ctx {
    struct wifi_wpa2_sha1_ctx inner;
    struct wifi_wpa2_sha1_ctx outer;
};

/* Parsed strict EAPOL-Key frame (absolute offsets per the task card).
 * key_data points into the caller's input buffer; the struct is only
 * written after every validation has passed. */
struct wifi_wpa2_eapol_key {
    uint8_t version;                /* buf[0], must be 2 */
    uint8_t type;                   /* buf[1], must be 3 */
    uint16_t length;                /* buf[2..3] BE16, == 95 + key_data_len */
    uint16_t key_info;              /* buf[5..6] BE16 */
    uint16_t key_length;            /* buf[7..8] BE16 */
    uint8_t replay_counter[8];      /* buf[9..16] */
    uint8_t key_nonce[32];          /* buf[17..48] */
    uint16_t key_data_len;          /* BE16(buf[97..98]) */
    const uint8_t *key_data;        /* buf[99..], points into input frame */
};

/* Injected RNG for SNonce generation (returns 0 on success, non-zero on
 * failure). Pure function-pointer injection; no global state. */
typedef int (*wifi_wpa2_rng_fn)(void *user, uint8_t *out, size_t len);

/* 4-way handshake state machine. All key material lives here; the caller
 * copies it out via wifi_wpa2_install_keys() after COMPLETED. */
struct wifi_wpa2_sm {
    uint8_t pmk[WIFI_WPA2_PMK_LEN];
    uint8_t sta_mac[WIFI_WPA2_MAC_LEN];
    uint8_t ap_mac[WIFI_WPA2_MAC_LEN];
    wifi_wpa2_rng_fn rng;
    void *rng_user;

    enum wifi_wpa2_state state;
    uint8_t anonce[WIFI_WPA2_NONCE_LEN];
    uint8_t snonce[WIFI_WPA2_NONCE_LEN];
    bool snonce_set;
    uint8_t ptk[WIFI_WPA2_PTK_LEN]; /* KCK 16 || KEK 16 || TK 16 */
    bool ptk_set;
    uint8_t rx_replay_counter[WIFI_WPA2_REPLAY_COUNTER_LEN];
    bool replay_set;
    uint8_t gtk[WIFI_WPA2_GTK_LEN];
    bool gtk_set;
    bool keys_taken;
    uint8_t msg2_cache[WIFI_WPA2_EAPOL_KEY_BASE_LEN + WIFI_WPA2_RSN_IE_LEN];
    bool msg2_cached;
};

/* ------------------------------------------------------------------ */
/* SHA-1 / HMAC-SHA1 / PRF / PBKDF2                                    */
/* ------------------------------------------------------------------ */

void wifi_wpa2_sha1_init(struct wifi_wpa2_sha1_ctx *ctx);
void wifi_wpa2_sha1_update(struct wifi_wpa2_sha1_ctx *ctx, const uint8_t *data,
                           size_t len);
void wifi_wpa2_sha1_final(struct wifi_wpa2_sha1_ctx *ctx,
                          uint8_t out[WIFI_WPA2_SHA1_DIGEST_LEN]);

/* One-shot HMAC-SHA1. key_len may exceed the 64-byte block size. */
enum wifi_wpa2_status wifi_wpa2_hmac_sha1(const uint8_t *key, size_t key_len,
                                          const uint8_t *data, size_t data_len,
                                          uint8_t out[WIFI_WPA2_SHA1_DIGEST_LEN]);
enum wifi_wpa2_status wifi_wpa2_hmac_sha1_init(struct wifi_wpa2_hmac_sha1_ctx *ctx,
                                               const uint8_t *key, size_t key_len);
void wifi_wpa2_hmac_sha1_update(struct wifi_wpa2_hmac_sha1_ctx *ctx,
                                const uint8_t *data, size_t data_len);
void wifi_wpa2_hmac_sha1_final(struct wifi_wpa2_hmac_sha1_ctx *ctx,
                               uint8_t out[WIFI_WPA2_SHA1_DIGEST_LEN]);

/* IEEE 802.11 PRF (wpa_supplicant sha1-prf.c): per counter byte c = 0, 1, 2,
 * ... compute HMAC-SHA1(key, label || data || c) and concatenate digests
 * until out_len bytes are produced. label_len INCLUDES the trailing NUL
 * (callers pass sizeof("...")). Streaming updates feed label, data and the
 * counter byte without building a concatenated buffer. */
enum wifi_wpa2_status wifi_wpa2_prf_sha1(const uint8_t *key, size_t key_len,
                                         const uint8_t *label, size_t label_len,
                                         const uint8_t *data, size_t data_len,
                                         uint8_t *out, size_t out_len);

/* Generic PBKDF2-HMAC-SHA1 (RFC 2898). 1 <= out_len <= 32 (at most two
 * 20-byte blocks). Validates the 802.11 passphrase rules: length 8..63 and
 * every byte printable ASCII 0x20..0x7E. */
enum wifi_wpa2_status wifi_wpa2_pbkdf2_sha1(const uint8_t *password,
                                            size_t password_len,
                                            const uint8_t *salt, size_t salt_len,
                                            uint32_t iterations, uint8_t *out,
                                            size_t out_len);

/* IEEE 802.11i PMK = PBKDF2-HMAC-SHA1(passphrase, ssid, 4096, 32).
 * Validates passphrase (8..63 printable ASCII) and SSID (1..32 bytes). */
enum wifi_wpa2_status wifi_wpa2_pmk_from_passphrase(const uint8_t *passphrase,
                                                    size_t passphrase_len,
                                                    const uint8_t *ssid,
                                                    size_t ssid_len,
                                                    uint8_t pmk[WIFI_WPA2_PMK_LEN]);

/* ------------------------------------------------------------------ */
/* AES-128 decrypt and RFC 3394 key unwrap                             */
/* ------------------------------------------------------------------ */

/* Single AES-128 block decrypt (FIPS-197 InvCipher; encryption is not
 * needed because RFC 3394 unwrap only decrypts). */
enum wifi_wpa2_status wifi_wpa2_aes128_decrypt(const uint8_t key[16],
                                               const uint8_t in[16],
                                               uint8_t out[16]);

/* RFC 3394 §2.2.2 AES-128 Key Unwrap. in_len must be >= 24, a multiple of
 * 8 and <= WIFI_WPA2_MAX_KEY_DATA. On success writes n*8 = in_len - 8
 * plaintext bytes to out (*out_len set) and returns WIFI_WPA2_OK. On the
 * 0xA6 IV check failure nothing is written to out (the integrity verdict
 * is computed on an internal stack buffer first). */
enum wifi_wpa2_status wifi_wpa2_aes_key_unwrap(const uint8_t kek[16],
                                               const uint8_t *in, size_t in_len,
                                               uint8_t *out, size_t out_cap,
                                               size_t *out_len);

/* ------------------------------------------------------------------ */
/* EAPOL-Key codec, MIC, PTK, RSN IE                                   */
/* ------------------------------------------------------------------ */

/* Strict EAPOL-Key frame parse (see struct comment for offsets). Rejects
 * trailing garbage (frame length must be exactly 99 + key_data_len). */
enum wifi_wpa2_status wifi_wpa2_parse_eapol_key(const uint8_t *frame,
                                                size_t frame_len,
                                                struct wifi_wpa2_eapol_key *out);

/* HMAC-SHA1 MIC over the complete EAPOL frame (EAPOL header included) with
 * the MIC bytes at buf[81..96] zeroed, keyed with the 16-byte KCK, first 16
 * digest bytes. The input frame is not modified. */
enum wifi_wpa2_status wifi_wpa2_eapol_key_mic(const uint8_t kck[16],
                                              const uint8_t *frame,
                                              size_t frame_len,
                                              uint8_t mic_out[16]);

/* Constant-time MIC verification: fixed 16-iteration XOR accumulation, no
 * early exit. Returns WIFI_WPA2_OK or WIFI_WPA2_ERR_MIC. */
enum wifi_wpa2_status wifi_wpa2_eapol_key_verify_mic(const uint8_t kck[16],
                                                     const uint8_t *frame,
                                                     size_t frame_len);

/* PTK = PRF-384(PMK, "Pairwise key expansion" (incl. NUL), 76B data) where
 * data = min(MAC) || max(MAC) || min(nonce) || max(nonce) with lexicographic
 * byte ordering; result split KCK 16 || KEK 16 || TK 16. Symmetric: swapping
 * the MAC pair or nonce pair yields the identical PTK. */
enum wifi_wpa2_status wifi_wpa2_pmk_to_ptk(const uint8_t pmk[32],
                                           const uint8_t mac1[6],
                                           const uint8_t mac2[6],
                                           const uint8_t nonce1[32],
                                           const uint8_t nonce2[32],
                                           uint8_t ptk[WIFI_WPA2_PTK_LEN]);

/* Validate an RSN IE body (without the 2-byte 0x30/len element header):
 * version 1, group cipher CCMP-128 (00-0F-AC:4), at least one pairwise
 * CCMP-128, at least one AKM PSK (00-0F-AC:2); counts must fit in the
 * remaining body length (strict bounds, no underflow). Trailing optional
 * fields (caps/PMKID/...) are allowed. */
enum wifi_wpa2_status wifi_wpa2_validate_rsn_ie_body(const uint8_t *body,
                                                     size_t body_len);

/* Build the fixed 20-byte RSN IE (element header included) announced in
 * msg2 Key Data. */
enum wifi_wpa2_status wifi_wpa2_build_rsn_ie(uint8_t ie[WIFI_WPA2_RSN_IE_LEN]);

/* Extract the GTK from msg3 Key Data: walk the IE sequence (element length
 * 2 + p[1], step never zero), validate any RSN IE (0x30) bodies, and take
 * the first GroupKey KDE (0xDD, selector 00-0F-AC:01) carrying exactly 16
 * GTK bytes. A trailing remainder shorter than 2 bytes must be all-zero
 * padding (IEEE 802.11 pads Key Data to the RFC 3394 block size before
 * wrapping). */
enum wifi_wpa2_status wifi_wpa2_parse_key_data_gtk(const uint8_t *key_data,
                                                   size_t key_data_len,
                                                   uint8_t gtk_out[16]);

/* ------------------------------------------------------------------ */
/* 4-way handshake state machine                                       */
/* ------------------------------------------------------------------ */

/* Initialize the state machine with the derived PMK and endpoint MACs. */
enum wifi_wpa2_status wifi_wpa2_sm_init(struct wifi_wpa2_sm *sm,
                                        const uint8_t pmk[WIFI_WPA2_PMK_LEN],
                                        const uint8_t sta_mac[6],
                                        const uint8_t ap_mac[6],
                                        wifi_wpa2_rng_fn rng, void *rng_user);

/* Feed one received EAPOL frame. On WIFI_WPA2_EVENT_SEND_MSG2/SEND_MSG4 the
 * complete EAPOL frame to transmit (119 or 99 bytes) is written to out and
 * *out_len set. Failure codes never mutate the state machine. */
enum wifi_wpa2_status wifi_wpa2_sm_rx(struct wifi_wpa2_sm *sm,
                                      const uint8_t *frame, size_t frame_len,
                                      uint8_t *out, size_t out_cap,
                                      size_t *out_len,
                                      enum wifi_wpa2_event *event);

/* Copy the negotiated TK (PTK[32..47]) and GTK out of the state machine.
 * Callable exactly once, only in WIFI_WPA2_STATE_COMPLETED. */
enum wifi_wpa2_status wifi_wpa2_install_keys(struct wifi_wpa2_sm *sm,
                                             uint8_t tk[16], uint8_t gtk[16]);

#ifdef __cplusplus
}
#endif

#endif /* WIFI_WPA2_H */
