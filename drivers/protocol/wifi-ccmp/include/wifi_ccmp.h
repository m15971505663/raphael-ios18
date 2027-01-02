/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Wi-Fi CCMP-128 (AES-CCM, M=8, L=2, PN-48) encapsulation core.
 *
 * Pure portable C11 freestanding protocol core covering the 802.11 data /
 * management frame link after the WPA2-PSK 4-way handshake produced a
 * 16-byte CCMP temporary key (TK):
 *   - AES-128 single block encryption (FIPS-197);
 *   - generic AES-CCM encrypt / decrypt-verify with M=8, L=2
 *     (NIST SP 800-38C annex B, RFC 3610 section 2.2);
 *   - PN-48 <-> byte array and CCMP 8-byte header pack/unpack;
 *   - 802.11 AAD construction with the exact field masks, frame header
 *     length rules and CCM nonce derivation, byte-for-byte matching the
 *     pinned Linux v6.12 mac80211 implementation (commit
 *     adc218676eef25575469234709c2d87185ca223a,
 *     net/mac80211/wpa.c ccmp_pn2hdr/ccmp_hdr2pn/ccmp_gcmp_aad and
 *     ccmp_special_blocks; include/linux/ieee80211.h constants). The code
 *     is an independent rewrite that only follows the byte/algorithm
 *     contract; the mechanism reference was verified line by line by the
 *     card owner against that pinned source.
 *   - frame-level CCMP encapsulation (MAC header | 8B CCMP header |
 *     ciphertext | 8B MIC) and frame-level decapsulation with replay
 *     protection whose state updates strictly follow the mac80211 order:
 *     replay check before any decryption, MIC failure never advances the
 *     PN, capacity shortage checked before any side effect.
 *
 * Freestanding rules: only <stdint.h>/<stddef.h>/<stdbool.h>, no libc
 * calls, no allocation, no recursion, no global mutable state. All
 * multi-byte fields are assembled with explicit byte shifts; unaligned
 * pointer casts are never used.
 */
#ifndef WIFI_CCMP_H
#define WIFI_CCMP_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Fixed protocol lengths (bytes). */
#define WIFI_CCMP_KEY_LEN 16u    /* CCMP-128 TK */
#define WIFI_CCMP_PN_LEN 6u      /* 48-bit packet number */
#define WIFI_CCMP_HDR_LEN 8u     /* CCMP header in the frame */
#define WIFI_CCMP_MIC_LEN 8u     /* M=8 authentication tag */
#define WIFI_CCMP_NONCE_LEN 13u  /* CCM nonce (L=2) */
#define WIFI_CCMP_BLK_LEN 16u    /* AES block */
#define WIFI_CCMP_AAD_CAP 32u    /* output buffer size for build_aad_nonce */
#define WIFI_CCMP_MAX_AAD 32u    /* accepted AAD length for the CCM API */

/*
 * Frame-level payload ceiling. IEEE 802.11 caps a single MSDU at 2304
 * octets; this implementation fixes the accepted limit at 4096 bytes for
 * headroom (A-MSDU subframes and implementation margin) while keeping the
 * check a compile-time constant. There is no internal temporary frame
 * buffer: encryption/decryption stream directly between caller buffers,
 * so nothing of this size is ever on the stack.
 */
#define WIFI_CCMP_MAX_PAYLOAD 4096u

/*
 * Generic CCM plaintext length ceiling: with L=2 the CCM length field is
 * two bytes, so pt_len must stay below 2^16 (SP 800-38C also forbids
 * pt_len >= 2^(8*L) = 65536).
 */
#define WIFI_CCMP_CCM_MAX_PT 65535u

/* Status codes (non-zero on failure). */
#define WIFI_CCMP_OK 0
#define WIFI_CCMP_ERR_ARG 1    /* NULL argument, key_id > 3, pn >= 2^48, ... */
#define WIFI_CCMP_ERR_LEN 2    /* frame too short for its header type / CCM length out of range */
#define WIFI_CCMP_ERR_CAP 3    /* caller output buffer too small (no side effects) */
#define WIFI_CCMP_ERR_MIC 4    /* authentication tag mismatch */
#define WIFI_CCMP_ERR_REPLAY 5 /* packet number replay detected */

/* ------------------------------------------------------------------ */
/* AES-128 primitive                                                   */
/* ------------------------------------------------------------------ */

/* FIPS-197 single block encryption. in/out may alias. */
void wifi_ccmp_aes128_encrypt_block(const uint8_t key[WIFI_CCMP_KEY_LEN],
                                    const uint8_t in[WIFI_CCMP_BLK_LEN],
                                    uint8_t out[WIFI_CCMP_BLK_LEN]);

/* ------------------------------------------------------------------ */
/* Generic AES-CCM (M=8, L=2, 13-byte nonce)                           */
/* ------------------------------------------------------------------ */

/*
 * Encrypt pt (pt_len bytes, 0 <= pt_len <= 65535) under key with the
 * 13-byte nonce and associated data aad (aad_len <= 32; aad may be NULL
 * iff aad_len == 0). Requires ct_cap >= pt_len. The 8-byte tag is written
 * to mic_out. Returns WIFI_CCMP_OK or an error code; on error nothing is
 * written to ct_out/mic_out.
 */
int wifi_ccmp_ccm_encrypt(const uint8_t key[WIFI_CCMP_KEY_LEN],
                          const uint8_t nonce13[WIFI_CCMP_NONCE_LEN],
                          const uint8_t *aad, size_t aad_len,
                          const uint8_t *pt, size_t pt_len,
                          uint8_t *ct_out, size_t ct_cap,
                          uint8_t mic_out[WIFI_CCMP_MIC_LEN]);

/*
 * Decrypt ct (ct_len bytes) and verify mic. On success the plaintext is
 * written to pt_out (requires pt_cap >= ct_len) and WIFI_CCMP_OK is
 * returned. On tag mismatch the first ct_len bytes of pt_out are
 * overwritten with 0x00 (decryption streams into pt_out while it runs, so
 * the failure path scrubs whatever was written) and WIFI_CCMP_ERR_MIC is
 * returned; bytes after ct_len are never touched.
 */
int wifi_ccmp_ccm_decrypt_verify(const uint8_t key[WIFI_CCMP_KEY_LEN],
                                 const uint8_t nonce13[WIFI_CCMP_NONCE_LEN],
                                 const uint8_t *aad, size_t aad_len,
                                 const uint8_t *ct, size_t ct_len,
                                 const uint8_t mic[WIFI_CCMP_MIC_LEN],
                                 uint8_t *pt_out, size_t pt_cap);

/* ------------------------------------------------------------------ */
/* Packet number and CCMP header codec                                 */
/* ------------------------------------------------------------------ */

/*
 * Split a 48-bit packet number into the 6-byte big-endian array
 * convention (pn[0] = bits 47..40, pn[5] = bits 7..0), matching
 * mac80211 ccmp_pn2hdr's input format. Rejects pn64 >= 2^48.
 */
int wifi_ccmp_pn64_to_bytes(uint64_t pn64, uint8_t pn[WIFI_CCMP_PN_LEN]);

/* Inverse of wifi_ccmp_pn64_to_bytes. */
int wifi_ccmp_pn_bytes_to_u64(const uint8_t pn[WIFI_CCMP_PN_LEN],
                              uint64_t *out_pn64);

/*
 * Pack the 8-byte CCMP header (mac80211 ccmp_pn2hdr, wpa.c:402-412):
 *   hdr[0]=pn[5], hdr[1]=pn[4], hdr[2]=0, hdr[3]=0x20|(key_id<<6),
 *   hdr[4]=pn[3], hdr[5]=pn[2], hdr[6]=pn[1], hdr[7]=pn[0].
 * key_id must be <= 3.
 */
int wifi_ccmp_pack_ccmp_hdr(const uint8_t pn[WIFI_CCMP_PN_LEN],
                            uint8_t key_id, uint8_t hdr8[WIFI_CCMP_HDR_LEN]);

/*
 * Inverse mapping (mac80211 ccmp_hdr2pn, wpa.c:415-423). Like Linux, the
 * reserved byte hdr[2] and the Key ID / ExtIV bits of hdr[3] are NOT
 * validated on receive; only the PN is recovered.
 */
void wifi_ccmp_unpack_ccmp_hdr(const uint8_t hdr8[WIFI_CCMP_HDR_LEN],
                               uint8_t pn[WIFI_CCMP_PN_LEN]);

/* ------------------------------------------------------------------ */
/* 802.11 AAD and CCM nonce construction                              */
/* ------------------------------------------------------------------ */

/*
 * Build the raw (no 2-byte length prefix) 802.11 AAD and the full 13-byte
 * CCM nonce for the frame, exactly following mac80211 ccmp_gcmp_aad
 * (wpa.c:318-377) and ccmp_special_blocks (wpa.c:392-399):
 *   - out_aad[0..1]   masked Frame Control, little-endian
 *     (clears RETRY 0x0800 / PM 0x1000 / MOREDATA 0x2000; non-management
 *     also clears subtype bits 0x0070; sets PROTECTED 0x4000; QoS data
 *     also clears ORDER 0x8000);
 *   - out_aad[2..19]  A1 A2 A3 (frame bytes 4..21);
 *   - out_aad[20]     frame[22] & 0x0f (fragment number only),
 *     out_aad[21]     0x00;
 *   - if 4-address:   out_aad[22..27] = frame bytes 24..29 (A4);
 *   - if QoS data:    two QC bytes = qos_tid, 0x00;
 *   - aad_len = 22 + (a4 ? 6 : 0) + (qos ? 2 : 0) <= 30.
 * All out_aad bytes after aad_len (up to the 32-byte buffer) are set to
 * 0x00. qos_tid is frame[qc_offset] & 0x0f (qc_offset = 30 if a4 else 24);
 * with spp_amsdu the A-MSDU-present bit 0x80 is kept as well.
 * out_nonce13[0] = qos_tid | (is_mgmt ? 0x10 : 0), [1..6] = A2 (frame
 * bytes 10..15), [7..12] = big-endian pn.
 * len must be >= the MAC header length implied by the frame control
 * (hdrlen = 24 + (a4 ? 6 : 0) + (qos ? 2 : 0) <= 32); otherwise
 * WIFI_CCMP_ERR_LEN is returned. out_is_mgmt and out_qos_tid are optional
 * and may be NULL. Outputs are written only on success.
 */
int wifi_ccmp_build_aad_nonce(const uint8_t *frame, size_t len,
                              const uint8_t pn[WIFI_CCMP_PN_LEN],
                              bool spp_amsdu, uint8_t out_aad[WIFI_CCMP_AAD_CAP],
                              uint32_t *out_aad_len,
                              uint8_t out_nonce13[WIFI_CCMP_NONCE_LEN],
                              size_t *out_hdrlen, bool *out_is_mgmt,
                              uint8_t *out_qos_tid);

/* ------------------------------------------------------------------ */
/* Frame-level encapsulation (TX)                                      */
/* ------------------------------------------------------------------ */

/*
 * CCMP-protect one plaintext 802.11 frame:
 *   frame_in = MAC header (hdrlen bytes, derived from the frame control)
 *              followed by pt_len = frame_in_len - hdrlen plaintext bytes;
 *   output   = MAC header with the Protected bit (fc bit 0x4000, i.e.
 *              output byte frame_out[1] bit 0x40) forced on, then the
 *              8-byte CCMP header for tx_pn64/key_id, then the ciphertext
 *              and the 8-byte MIC; total length frame_in_len + 16.
 * Checks: frame_in_len >= hdrlen; pt_len <= WIFI_CCMP_MAX_PAYLOAD;
 * tx_pn64 < 2^48; key_id <= 3; out_cap >= frame_in_len + 16. Nothing is
 * written to frame_out on error. frame_in and frame_out must not overlap.
 */
int wifi_ccmp_encrypt_frame(const uint8_t key[WIFI_CCMP_KEY_LEN],
                            uint64_t tx_pn64, uint8_t key_id,
                            bool spp_amsdu, const uint8_t *frame_in,
                            size_t frame_in_len, uint8_t *frame_out,
                            size_t out_cap, size_t *out_frame_len);

/* ------------------------------------------------------------------ */
/* Frame-level decapsulation with replay protection (RX)               */
/* ------------------------------------------------------------------ */

/*
 * Receive context. last_pn is the 6-byte big-endian array form of the
 * highest accepted packet number; pn_valid starts false (first frame of a
 * fresh key is always accepted regardless of PN). The drop counters are
 * pure diagnostics and are only ever incremented.
 */
typedef struct {
    uint8_t last_pn[WIFI_CCMP_PN_LEN];
    bool pn_valid;
    uint32_t replay_drops;
    uint32_t mic_fail_drops;
} wifi_ccmp_rx_ctx_t;

/* Zeroes all fields; pn_valid = false. */
void wifi_ccmp_rx_init(wifi_ccmp_rx_ctx_t *ctx);

/*
 * De-CCMP one received frame with strict side-effect ordering
 * (mac80211 ccmp_decrypt_skb semantics, wpa.c:546-589):
 *   1. validate arguments and frame length: frame_in_len >=
 *      hdrlen + 8 + 8, ct_len = frame_in_len - hdrlen - 16 <=
 *      WIFI_CCMP_MAX_PAYLOAD; out_cap >= hdrlen + ct_len (WIFI_CCMP_ERR_CAP
 *      before ANY state change or output write);
 *   2. replay check on the unpacked PN (6-byte lexicographic compare,
 *      equivalent to comparing 48-bit big-endian integers): with
 *      pn_valid set, pn < last_pn, or pn == last_pn while !allow_same_pn,
 *      returns WIFI_CCMP_ERR_REPLAY, increments replay_drops and changes
 *      no state;
 *   3. CCM decrypt-verify: on MIC mismatch returns WIFI_CCMP_ERR_MIC,
 *      increments mic_fail_drops, never updates last_pn/pn_valid, leaves
 *      *out_plain_len = 0 and the first ct_len bytes of the plaintext area
 *      of frame_out scrubbed to 0x00;
 *   4. only after a verified MIC: last_pn = pn, pn_valid = true, the
 *      hdrlen MAC header bytes are copied unchanged (the received
 *      Protected bit is kept, matching Linux receive behaviour) followed
 *      by the ct_len plaintext bytes; *out_plain_len = hdrlen + ct_len.
 * allow_same_pn relaxes the equal-PN rejection for callers that need it
 * (e.g. some retransmission handling); pass false for normal operation.
 */
int wifi_ccmp_decrypt_frame(wifi_ccmp_rx_ctx_t *ctx,
                            const uint8_t key[WIFI_CCMP_KEY_LEN],
                            bool spp_amsdu, bool allow_same_pn,
                            const uint8_t *frame_in, size_t frame_in_len,
                            uint8_t *frame_out, size_t out_cap,
                            size_t *out_plain_len);

#ifdef __cplusplus
}
#endif

#endif /* WIFI_CCMP_H */
