/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Pure-host Wi-Fi link-layer scan/association core.
 *
 * Self-contained portable C11 freestanding codecs and state machine for the
 * link-layer phase that precedes the WPA2 4-way handshake (drivers/protocol/
 * wifi-wpa2): management-frame parsing, BSS selection, open-system
 * authentication and association, with explicit timeout / rejection paths.
 *
 * Byte layout and field semantics follow wpa_supplicant 2.11, pinned commit
 * d945ddd368085f255e68328f2d3b020ceea359af, tag hostap_2_11
 * (see README.md for the per-line source citations and the documented
 * fail-closed deviations from upstream).
 *
 * Freestanding rules: only <stdint.h>/<stddef.h>/<stdbool.h>, no libc calls,
 * no allocation, no recursion, no global mutable state. Every multi-byte
 * field is assembled with explicit byte shifts; unaligned pointer casts are
 * never used. Parse outputs are computed in local temporaries and written to
 * the caller only after every validation has passed.
 */
#ifndef WIFI_BSS_H
#define WIFI_BSS_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Fixed protocol lengths (bytes). Sources are the pinned hostap 2.11
 * src/common/ieee802_11_defs.h line numbers cited in README.md. */
#define WIFI_BSS_MAC_LEN 6u
#define WIFI_BSS_MGMT_HDR_LEN 24u        /* ieee80211_mgmt header */
#define WIFI_BSS_BEACON_FIXED_LEN 12u    /* timestamp[8]+beacon_int+capab_info */
#define WIFI_BSS_BEACON_MIN_LEN 36u      /* 24 + 12; IE area starts at 36 */
#define WIFI_BSS_AUTH_MIN_LEN 30u        /* 24 + alg/txn/status; IEs at 30 */
#define WIFI_BSS_AUTH_FRAME_LEN 30u      /* built open-system Auth request */
#define WIFI_BSS_ASSOC_RESP_MIN_LEN 30u  /* 24 + capab/status/aid; IEs at 30 */
#define WIFI_BSS_ASSOC_REQ_FIXED_OFF 28u /* 24 + capab/listen_interval */
#define WIFI_BSS_SSID_MAX_LEN 32u        /* hostap src/utils/common.h:488 */
#define WIFI_BSS_RSN_IE_DATA_MAX 255u    /* u8 element length upper bound */
#define WIFI_BSS_MAX_CANDIDATES 16u      /* scan candidate set capacity */
#define WIFI_BSS_EVENT_QUEUE_LEN 16u     /* action event queue capacity */

/* Largest wifi_bss_build_assoc_req output:
 * 24 hdr + 4 fixed + (2+32) SSID IE + (2+255) rates IE + (2+255) RSN IE
 * = 28 + 34 + 257 + 257 = 576 bytes. Event frame buffers are sized so the
 * state machine can never overflow when embedding a built frame. */
#define WIFI_BSS_MAX_FRAME_BUILD 576u

/* frame_control (LE16): bits 0..1 version, 2..3 type, 4..7 subtype
 * (ieee802_11_defs.h:49-50,54-55,58 subtypes; type 0 = management :43). */
#define WIFI_BSS_FC_STYPE_ASSOC_REQ 0u
#define WIFI_BSS_FC_STYPE_ASSOC_RESP 1u
#define WIFI_BSS_FC_STYPE_PROBE_RESP 5u
#define WIFI_BSS_FC_STYPE_BEACON 8u
#define WIFI_BSS_FC_STYPE_AUTH 11u
#define WIFI_BSS_FC_TYPE_MGMT 0u
#define WIFI_BSS_FC_VERSION_MASK 0x0003u
#define WIFI_BSS_FC_TYPE_MASK 0x000cu
#define WIFI_BSS_FC_STYPE_MASK 0x00f0u

/* Capability bits (ieee802_11_defs.h:105,109). */
#define WIFI_BSS_CAPAB_ESS 0x0001u
#define WIFI_BSS_CAPAB_PRIVACY 0x0010u

/* Element IDs (ieee802_11_defs.h:302-304,331-332,475). */
#define WIFI_BSS_EID_SSID 0u
#define WIFI_BSS_EID_SUPP_RATES 1u
#define WIFI_BSS_EID_VENDOR_SPECIFIC 221u /* WPA1 vendor IE is never an RSN */
#define WIFI_BSS_EID_RSN 48u
#define WIFI_BSS_EID_EXT_SUPP_RATES 50u

/* 2.4 GHz channel scope of this card (5 GHz / DFS out of scope). */
#define WIFI_BSS_CHANNEL_MIN 1u
#define WIFI_BSS_CHANNEL_MAX 14u

/* AID validity (ieee802_11_defs.h:1014-1020 aid; low 14 bits usable). */
#define WIFI_BSS_AID_MASK 0x3fffu
#define WIFI_BSS_AID_MIN 1u
#define WIFI_BSS_AID_MAX 2007u

/* Open-system Auth request fixed fields (WLAN_AUTH_OPEN 0, transaction 1,
 * status success; frame_control = subtype 11 << 4 = 0x00B0 LE16). */
#define WIFI_BSS_AUTH_FC 0x00B0u
#define WIFI_BSS_AUTH_ALG_OPEN 0u
#define WIFI_BSS_AUTH_TRANSACTION_REQ 1u
#define WIFI_BSS_AUTH_TRANSACTION_RESP 2u

/* Association request listen interval, expressed in beacon periods
 * (IEEE 802.11: wake up every N beacons; 1 is the protocol minimum). Fixed
 * policy of this core, not a tunable threshold. */
#define WIFI_BSS_LISTEN_INTERVAL 1u

/* Three-state IE-walk verdict (hostap ieee802_11_common.h:194:
 * ParseOK=0, ParseUnknown=1, ParseFailed=-1). The state machine accepts
 * both OK and UNKNOWN and rejects FAILED. */
enum wifi_bss_parse_status {
    WIFI_BSS_PARSE_FAILED = -1,
    WIFI_BSS_PARSE_OK = 0,
    WIFI_BSS_PARSE_UNKNOWN = 1
};

/* API status codes. */
enum wifi_bss_status {
    WIFI_BSS_OK = 0,
    WIFI_BSS_ERR_ARGUMENT,  /* NULL pointer or impossible argument */
    WIFI_BSS_ERR_FRAME,     /* length / FC version / type / subtype mismatch */
    WIFI_BSS_ERR_PARSE,     /* IE area not exactly consumed, or two
                             * different RSN IEs (fail-closed tightening) */
    WIFI_BSS_ERR_MISSING_SSID, /* beacon/probe resp without any SSID IE */
    WIFI_BSS_ERR_CHANNEL,   /* no usable channel in 1..14 */
    WIFI_BSS_ERR_RSN,       /* RSN body structurally malformed */
    WIFI_BSS_ERR_CAPACITY,  /* output buffer too small (nothing written) */
    WIFI_BSS_ERR_STATE,     /* event not applicable in the current state */
    WIFI_BSS_ERR_TIME,      /* now_ms went backwards */
    WIFI_BSS_ERR_EMPTY      /* event queue empty */
};

/* Association state machine states. FAILED is terminal for the current
 * transaction; wifi_bss_start_scan() from FAILED starts a fresh one. */
enum wifi_bss_state {
    WIFI_BSS_STATE_IDLE = 0,
    WIFI_BSS_STATE_SCANNING = 1,
    WIFI_BSS_STATE_AUTH_SENT = 2,
    WIFI_BSS_STATE_ASSOC_SENT = 3,
    WIFI_BSS_STATE_ASSOCIATED = 4,
    WIFI_BSS_STATE_FAILED = 5
};

/* Security classification of a scanned BSS. PRIVACY without RSN is reported
 * as SECURITY_OPEN with privacy set (WEP/static-WPA: never selectable). */
enum wifi_bss_security {
    WIFI_BSS_SECURITY_OPEN = 0,
    WIFI_BSS_SECURITY_RSN = 1
};

/* Action events popped from the state machine queue. Frame-producing events
 * embed the complete frame bytes to transmit. */
enum wifi_bss_event_type {
    WIFI_BSS_EV_NONE = 0,
    WIFI_BSS_EV_START_SCAN = 1,   /* ask the glue/firmware to scan */
    WIFI_BSS_EV_SEND_AUTH = 2,    /* frame_len == 30 auth request */
    WIFI_BSS_EV_SEND_ASSOC = 3,   /* frame_len == built assoc request */
    WIFI_BSS_EV_ASSOCIATED = 4,   /* hand BSSID/channel/SSID to wifi-wpa2 */
    WIFI_BSS_EV_CONNECT_FAIL = 5, /* terminal failure of the transaction */
    WIFI_BSS_EV_DISCONNECTED = 6
};

/* Failure reasons for WIFI_BSS_EV_CONNECT_FAIL. No automatic retry is ever
 * performed: after a timeout or rejection the caller decides what is next. */
enum wifi_bss_fail_reason {
    WIFI_BSS_FAIL_NONE = 0,
    WIFI_BSS_FAIL_NO_BSS = 1,          /* scan finished without a match */
    WIFI_BSS_FAIL_TIMEOUT_SCAN = 2,
    WIFI_BSS_FAIL_TIMEOUT_AUTH = 3,
    WIFI_BSS_FAIL_TIMEOUT_ASSOC = 4,
    WIFI_BSS_FAIL_AUTH_REJECTED = 5,   /* status_code from the AP frame */
    WIFI_BSS_FAIL_ASSOC_REJECTED = 6,  /* status_code from the AP frame */
    WIFI_BSS_FAIL_NO_RATES = 7         /* selected BSS published no rates */
};

/* Scanned BSS summary. All variable-length data is copied into fixed
 * embedded arrays so the struct never dangles into the caller's frame
 * buffer (scan callbacks typically own stack frames). */
struct wifi_bss_info {
    uint8_t bssid[WIFI_BSS_MAC_LEN];
    uint16_t beacon_int;
    uint16_t capab_info;
    bool privacy;                /* capab_info bit 4 */
    uint8_t channel;             /* 1..14 (DS_PARAMS or fallback) */
    uint8_t ssid[WIFI_BSS_SSID_MAX_LEN];
    uint8_t ssid_len;            /* 0..32 */
    bool hidden;                 /* SSID IE present with length 0 */
    enum wifi_bss_security security;
    bool rsn_psk_ccmp_supported; /* WPA2-PSK 00-0F-AC:2 + CCMP-128 00-0F-AC:4 */
    bool has_rsn_capab;
    uint16_t rsn_capab;
    uint16_t unknown_ie_count;   /* unrecognized element ids (saturating) */
    uint8_t rsn_ie_data[WIFI_BSS_RSN_IE_DATA_MAX];
    uint8_t rsn_ie_len;          /* 0 when no RSN IE present */
    uint8_t supp_rates[WIFI_BSS_RSN_IE_DATA_MAX];
    uint8_t supp_rates_len;      /* first valid SUPP_RATES IE wins */
    uint8_t ext_supp_rates[WIFI_BSS_RSN_IE_DATA_MAX];
    uint8_t ext_supp_rates_len;  /* first valid EXT_SUPP_RATES IE wins */
    int8_t rssi_dbm;             /* caller-supplied scan metadata */
};

/* Parsed fixed body of an Authentication frame (subtype 11). */
struct wifi_bss_auth_resp {
    uint16_t auth_alg;
    uint16_t auth_transaction;
    uint16_t status_code;
};

/* Parsed fixed body of an Association Response frame (subtype 1). */
struct wifi_bss_assoc_resp {
    uint16_t capab_info;
    uint16_t status_code;
    uint16_t aid;
};

/* One action event. frame/frame_len carry the bytes to transmit for
 * SEND_AUTH/SEND_ASSOC; bssid/channel/ssid/security carry the ASSOCIATED
 * payload; reason/status_code carry the CONNECT_FAIL payload. */
struct wifi_bss_event {
    enum wifi_bss_event_type type;
    enum wifi_bss_fail_reason reason;
    uint16_t status_code;
    uint16_t frame_len;
    uint8_t bssid[WIFI_BSS_MAC_LEN];
    uint8_t channel;
    enum wifi_bss_security security;
    uint8_t ssid[WIFI_BSS_SSID_MAX_LEN];
    uint8_t ssid_len;
    uint8_t frame[WIFI_BSS_MAX_FRAME_BUILD];
};

/* Caller-provided configuration. All three timeouts are in milliseconds
 * (the same unit as now_ms) and must be > 0. */
struct wifi_bss_config {
    uint8_t sta_mac[WIFI_BSS_MAC_LEN];
    uint32_t scan_timeout_ms;
    uint32_t auth_timeout_ms;
    uint32_t assoc_timeout_ms;
    bool allow_open;
};

/* Station association state machine. Candidates and the selected BSS hold
 * embedded copies; events queue internally and are drained with
 * wifi_bss_pop_event(). */
struct wifi_bss_sm {
    struct wifi_bss_config cfg;
    enum wifi_bss_state state;
    uint32_t last_now_ms;   /* strict monotonicity: going back is an error */
    uint32_t phase_start_ms; /* scan / auth / assoc phase start */
    uint8_t target_ssid[WIFI_BSS_SSID_MAX_LEN];
    uint8_t target_ssid_len; /* 0 = accept any non-hidden SSID */
    struct wifi_bss_info candidates[WIFI_BSS_MAX_CANDIDATES];
    size_t candidate_count;
    struct wifi_bss_info selected;
    bool selected_valid;
    size_t dropped_frames;  /* frames rejected by the parser while scanning */
    size_t ignored_frames;  /* late / mismatched / filtered frames */
    struct wifi_bss_event queue[WIFI_BSS_EVENT_QUEUE_LEN];
    size_t queue_head;
    size_t queue_len;
};

/* ------------------------------------------------------------------ */
/* Frame parsing                                                       */
/* ------------------------------------------------------------------ */

/* Parse a Beacon (subtype 8) or Probe Response (subtype 5) into *out.
 * frame_len must be >= 36 and the IE area must be consumed exactly.
 * fallback_channel (0 = unknown) is used only when the frame carries no
 * DS_PARAMS element; a DS_PARAMS channel outside 1..14 is always rejected.
 * Returns WIFI_BSS_OK and writes *out only on success; *out is untouched on
 * any error. */
enum wifi_bss_status wifi_bss_parse_bss(const uint8_t *frame, size_t frame_len,
                                        uint8_t fallback_channel,
                                        int8_t rssi_dbm,
                                        struct wifi_bss_info *out);

/* Parse the fixed 30-byte body of an Authentication frame. Trailing
 * elements after byte 30 are allowed and ignored (pure parse, no policy). */
enum wifi_bss_status wifi_bss_parse_auth_resp(const uint8_t *frame,
                                              size_t frame_len,
                                              struct wifi_bss_auth_resp *out);

/* Parse the fixed 30-byte body of an Association Response frame. Trailing
 * elements after byte 30 are allowed and ignored (pure parse, no policy). */
enum wifi_bss_status wifi_bss_parse_assoc_resp(const uint8_t *frame,
                                               size_t frame_len,
                                               struct wifi_bss_assoc_resp *out);

/* ------------------------------------------------------------------ */
/* Frame building                                                      */
/* ------------------------------------------------------------------ */

/* Build the fixed 30-byte open-system Authentication request
 * (frame_control 0x00B0, duration 0, da/bssid = bssid, seq_ctrl as given,
 * alg 0, transaction 1, status 0). Sequence-number allocation is left to
 * the glue layer (pass 0 until then). */
enum wifi_bss_status wifi_bss_build_auth_req(uint8_t out[WIFI_BSS_AUTH_FRAME_LEN],
                                             const uint8_t da[WIFI_BSS_MAC_LEN],
                                             const uint8_t sa[WIFI_BSS_MAC_LEN],
                                             const uint8_t bssid[WIFI_BSS_MAC_LEN],
                                             uint16_t seq_ctrl);

/* Build an Association Request: 24B header + capab_info/listen_interval +
 * SSID IE (id 0) + SUPP_RATES IE (id 1, 1..255 bytes, caller-supplied) +
 * optional RSN IE (id 48, rsn_ie_data is the IE data without the 2-byte
 * element header). On WIFI_BSS_ERR_CAPACITY nothing is written. seq_ctrl 0
 * until the glue layer allocates sequence numbers. */
enum wifi_bss_status wifi_bss_build_assoc_req(uint8_t *out, size_t out_cap,
                                              size_t *written,
                                              const uint8_t da_bssid[WIFI_BSS_MAC_LEN],
                                              const uint8_t sa_mac[WIFI_BSS_MAC_LEN],
                                              const uint8_t bssid[WIFI_BSS_MAC_LEN],
                                              uint16_t seq_ctrl,
                                              uint16_t capab_info,
                                              uint16_t listen_interval,
                                              const uint8_t *ssid,
                                              size_t ssid_len,
                                              const uint8_t *supp_rates,
                                              size_t supp_rates_len,
                                              const uint8_t *rsn_ie_data,
                                              size_t rsn_ie_len);

/* ------------------------------------------------------------------ */
/* Station association state machine                                   */
/* ------------------------------------------------------------------ */

/* Initialize the machine; validates that all three timeouts are > 0.
 * Timeouts are never invented here: every threshold comes from cfg. */
enum wifi_bss_status wifi_bss_sm_init(struct wifi_bss_sm *sm,
                                      const struct wifi_bss_config *cfg);

/* Set the scan target. ssid_len == 0 means "accept any non-hidden SSID";
 * ssid_len > 0 requires a byte-exact SSID match. */
enum wifi_bss_status wifi_bss_set_target_ssid(struct wifi_bss_sm *sm,
                                              const uint8_t *ssid,
                                              size_t ssid_len);

/* Pop one queued action event; WIFI_BSS_ERR_EMPTY when the queue is empty. */
enum wifi_bss_status wifi_bss_pop_event(struct wifi_bss_sm *sm,
                                        struct wifi_bss_event *out);

/* Uniform time rule for every entry taking now_ms (ms, strict monotonic):
 *  1. now_ms < last_now_ms -> WIFI_BSS_ERR_TIME, nothing changes;
 *  2. otherwise last_now_ms = now_ms;
 *  3. if the current phase (SCANNING/AUTH_SENT/ASSOC_SENT) has exceeded its
 *     configured timeout (now - start >= timeout, exact equality fires) the
 *     machine transitions to FAILED and queues WIFI_BSS_EV_CONNECT_FAIL
 *     with the matching TIMEOUT_* reason. wifi_bss_tick() reports this as
 *     WIFI_BSS_OK; every other entry refuses the requested operation with
 *     WIFI_BSS_ERR_STATE and drops its input frame (never half-processed).
 * Timeouts never trigger automatic retransmission or retry. */
enum wifi_bss_status wifi_bss_tick(struct wifi_bss_sm *sm, uint32_t now_ms);

/* Start a new transaction: legal from IDLE and FAILED only (WIFI_BSS_ERR_STATE
 * otherwise). Clears candidates and the selected BSS, enters SCANNING and
 * queues WIFI_BSS_EV_START_SCAN. */
enum wifi_bss_status wifi_bss_start_scan(struct wifi_bss_sm *sm, uint32_t now_ms);

/* Feed one scan result (Beacon or Probe Response) while SCANNING. Malformed
 * frames are counted in dropped_frames and otherwise ignored; frames that
 * parse but do not match the target SSID / security policy are counted in
 * ignored_frames. Matching candidates are stored as embedded copies (a
 * repeated BSSID replaces its entry; a full set is only disturbed by a
 * strictly stronger RSSI, which replaces the weakest candidate). */
enum wifi_bss_status wifi_bss_scan_result(struct wifi_bss_sm *sm,
                                          uint32_t now_ms,
                                          const uint8_t *frame,
                                          size_t frame_len, int8_t rssi_dbm);

/* Finish scanning while SCANNING: select the strongest candidate (RSSI ties
 * broken by the lexicographically smaller BSSID). No match -> FAILED +
 * WIFI_BSS_EV_CONNECT_FAIL(NO_BSS). A match -> selected BSS recorded,
 * candidates cleared, state AUTH_SENT, WIFI_BSS_EV_SEND_AUTH queued with
 * the 30-byte authentication request. */
enum wifi_bss_status wifi_bss_scan_done(struct wifi_bss_sm *sm, uint32_t now_ms);

/* Feed an Authentication response while AUTH_SENT. Frames whose BSSID is
 * not the selected BSSID or whose DA is not sta_mac are counted and ignored;
 * auth_alg != 0, transaction != 2 or status_code != 0 -> FAILED +
 * WIFI_BSS_EV_CONNECT_FAIL(AUTH_REJECTED, status). Success -> ASSOC_SENT +
 * WIFI_BSS_EV_SEND_ASSOC queued with the built association request (rate
 * bytes from the selected BSS SUPP_RATES, else EXT_SUPP_RATES; neither
 * published -> FAILED + NO_RATES; RSN networks attach their RSN IE). */
enum wifi_bss_status wifi_bss_auth_resp(struct wifi_bss_sm *sm,
                                        uint32_t now_ms,
                                        const uint8_t *frame, size_t frame_len);

/* Feed an Association response while ASSOC_SENT. BSSID/DA mismatches are
 * counted and ignored; status_code != 0 or AID (low 14 bits) outside
 * 1..2007 -> FAILED + WIFI_BSS_EV_CONNECT_FAIL(ASSOC_REJECTED, status).
 * Success -> ASSOCIATED + WIFI_BSS_EV_ASSOCIATED queued with the selected
 * BSSID / channel / SSID / security for the wifi-wpa2 4-way handshake. */
enum wifi_bss_status wifi_bss_assoc_resp(struct wifi_bss_sm *sm,
                                         uint32_t now_ms,
                                         const uint8_t *frame, size_t frame_len);

/* Leave any non-IDLE state for IDLE (clears candidates and the selected
 * BSS) and queue WIFI_BSS_EV_DISCONNECTED. In IDLE this is a no-op. */
enum wifi_bss_status wifi_bss_disconnect(struct wifi_bss_sm *sm);

#ifdef __cplusplus
}
#endif

#endif /* WIFI_BSS_H */
