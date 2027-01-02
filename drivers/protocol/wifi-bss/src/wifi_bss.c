/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Pure-host Wi-Fi link-layer scan/association core implementation.
 *
 * Reference mechanism (independent rewrite, no hostap code copied):
 * wpa_supplicant 2.11 pinned commit d945ddd368085f255e68328f2d3b020ceea359af
 *   - src/common/ieee802_11_defs.h:43,49-58      FC type/subtype fields
 *   - src/common/ieee802_11_defs.h:93-94,105,109,123,132,136,138
 *                                                auth/capab/status codes
 *   - src/common/ieee802_11_defs.h:302-304,331-332,475   element IDs
 *   - src/common/ieee802_11_defs.h:989-1048      mgmt header + fixed bodies
 *                                                (24B header, beacon 36B,
 *                                                auth 30B, assoc_resp 30B,
 *                                                assoc_req IEs at 28)
 *   - src/common/ieee802_11_common.h:15-19,314-320,354-358
 *                                                2-byte element header,
 *                                                for_each_element advance
 *                                                rule, completed check
 *   - src/common/ieee802_11_common.c:433-482     SSID/DS_PARAMS/RATES/RSN
 *                                                extraction rules
 *   - src/common/ieee802_11_common.c:652-680     unknown counting and
 *                                                exact-consumption failure
 *   - src/common/wpa_common.h:54,63,66,71,106    RSN selector definitions
 *
 * Documented fail-closed deviations from upstream (README.md): the SSID IE
 * is mandatory, two different RSN IEs are fatal, an RSN body must end
 * exactly (0 or 2 trailing bytes; PMKID lists rejected), channels are
 * restricted to 1..14, and the RSN policy is fixed to WPA2-PSK
 * (00-0F-AC:2) with CCMP-128 (00-0F-AC:4). WPA1 vendor IEs (00:50:F2) are
 * never treated as RSN.
 *
 * Freestanding C11: no libc, no allocation, no recursion, no mutable
 * globals. Parse results are built in local temporaries and copied to the
 * caller only on success.
 */
#include "wifi_bss.h"

/* ------------------------------------------------------------------ */
/* Small helpers (no libc)                                             */
/* ------------------------------------------------------------------ */

/* Volatile byte loops: plain up-counting loops and aggregate struct
 * assignments are lowered to memset()/memcpy() calls by clang even under
 * -fno-builtin, which would break the freestanding nm -u contract. The
 * volatile qualifier prevents that lowering (performance is irrelevant on
 * this path). */
static void zero_bytes(uint8_t *dst, size_t len)
{
    volatile uint8_t *d = (volatile uint8_t *)dst;
    size_t i;

    for (i = 0; i < len; ++i) {
        d[i] = 0u;
    }
}

static void copy_bytes(uint8_t *dst, const uint8_t *src, size_t len)
{
    volatile uint8_t *d = (volatile uint8_t *)dst;
    size_t i;

    for (i = 0; i < len; ++i) {
        d[i] = src[i];
    }
}

/* Aggregate struct assignment replacement (same volatile rationale). */
static void copy_struct(void *dst, const void *src, size_t len)
{
    copy_bytes((uint8_t *)dst, (const uint8_t *)src, len);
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

/* Lexicographic byte comparison: negative when a < b. */
static int bytes_cmp(const uint8_t *a, const uint8_t *b, size_t len)
{
    size_t i;

    for (i = 0; i < len; ++i) {
        if (a[i] != b[i]) {
            return a[i] < b[i] ? -1 : 1;
        }
    }
    return 0;
}

static uint16_t load_le16(const uint8_t *p)
{
    return (uint16_t)((uint16_t)p[0] | ((uint16_t)p[1] << 8));
}

static void store_le16(uint8_t *p, uint16_t v)
{
    p[0] = (uint8_t)(v & 0xffu);
    p[1] = (uint8_t)((v >> 8) & 0xffu);
}

/* RSN cipher/AKM suite selectors (wpa_common.h:54 RSN_SELECTOR_LEN = 4;
 * :106 RSN_CIPHER_SUITE_CCMP = 00:0F:AC:04; :71
 * RSN_AUTH_KEY_MGMT_PSK_OVER_802_1X = 00:0F:AC:02). Exact 4-byte compares
 * only: the WPA1 vendor OUI 00:50:F2 (wpa_common.h:63,66) must never match. */
static const uint8_t RSN_SEL_CCMP[4] = { 0x00u, 0x0fu, 0xacu, 0x04u };
static const uint8_t RSN_SEL_AKM_PSK[4] = { 0x00u, 0x0fu, 0xacu, 0x02u };

static bool suite_is(const uint8_t *suite, const uint8_t selector[4])
{
    return bytes_equal(suite, selector, 4u);
}

/* ------------------------------------------------------------------ */
/* RSN IE body (IE data without the 2-byte element header)             */
/* ------------------------------------------------------------------ */

/* Layout (task card; wpa_common.h selectors):
 *   @0..1   version LE16, policy requires == 1
 *   @2..5   group data cipher suite, policy requires CCMP-128
 *   @6..7   pairwise count LE16, then count*4 suite bytes
 *           (policy: at least one CCMP-128)
 *   then    akm count LE16, then count*4 suite bytes
 *           (policy: at least one PSK 00-0F-AC:02)
 *   then    exactly 0 bytes (old-style short IE) or exactly 2 bytes
 *           (RSN capabilities LE16, recorded only). Anything else,
 *           including PMKID lists, is a format error.
 * Counts are stepped exactly against the remaining length (no hard-coded
 * 20-byte assumption, multi-suite lists supported, no underflow). */
static int rsn_body_parse(const uint8_t *body, size_t body_len,
                          bool *psk_ok, bool *has_capab, uint16_t *capab)
{
    size_t off;
    size_t rem;
    size_t i;
    uint16_t version;
    uint16_t pairwise_count;
    uint16_t akm_count;
    const uint8_t *group;
    bool pairwise_ccmp = false;
    bool akm_psk = false;

    *psk_ok = false;
    *has_capab = false;
    *capab = 0u;

    if (body_len < 2u) {
        return -1;
    }
    version = load_le16(body);
    off = 2u;

    if (body_len - off < 4u) {
        return -1;
    }
    group = body + off;
    off += 4u;

    if (body_len - off < 2u) {
        return -1;
    }
    pairwise_count = load_le16(body + off);
    off += 2u;
    if ((size_t)pairwise_count * 4u > body_len - off) {
        return -1;
    }
    for (i = 0; i < pairwise_count; ++i) {
        if (suite_is(body + off + i * 4u, RSN_SEL_CCMP)) {
            pairwise_ccmp = true;
        }
    }
    off += (size_t)pairwise_count * 4u;

    if (body_len - off < 2u) {
        return -1;
    }
    akm_count = load_le16(body + off);
    off += 2u;
    if ((size_t)akm_count * 4u > body_len - off) {
        return -1;
    }
    for (i = 0; i < akm_count; ++i) {
        if (suite_is(body + off + i * 4u, RSN_SEL_AKM_PSK)) {
            akm_psk = true;
        }
    }
    off += (size_t)akm_count * 4u;

    rem = body_len - off;
    if (rem == 0u) {
        /* short form without RSN capabilities */
    } else if (rem == 2u) {
        *has_capab = true;
        *capab = load_le16(body + off);
    } else {
        /* trailing fragment or PMKID list: strict exact-consumption rule */
        return -1;
    }

    *psk_ok = version == 1u && suite_is(group, RSN_SEL_CCMP) &&
              pairwise_ccmp && akm_psk;
    return 0;
}

/* ------------------------------------------------------------------ */
/* Beacon / Probe Response parsing                                     */
/* ------------------------------------------------------------------ */

enum wifi_bss_status wifi_bss_parse_bss(const uint8_t *frame, size_t frame_len,
                                        uint8_t fallback_channel,
                                        int8_t rssi_dbm,
                                        struct wifi_bss_info *out)
{
    struct wifi_bss_info tmp;
    const uint8_t *pos;
    size_t remaining;
    uint16_t fc;
    uint16_t capab;
    bool ssid_seen = false;
    bool ds_seen = false;
    uint8_t ds_channel = 0u;
    bool rsn_seen = false;

    if (out == NULL || frame == NULL) {
        return WIFI_BSS_ERR_ARGUMENT;
    }
    zero_bytes((uint8_t *)&tmp, sizeof(tmp));
    tmp.rssi_dbm = rssi_dbm;

    if (frame_len < WIFI_BSS_BEACON_MIN_LEN) {
        return WIFI_BSS_ERR_FRAME;
    }
    fc = load_le16(frame);
    if ((fc & WIFI_BSS_FC_VERSION_MASK) != 0u) {
        return WIFI_BSS_ERR_FRAME;
    }
    if ((fc & WIFI_BSS_FC_TYPE_MASK) !=
        (WIFI_BSS_FC_TYPE_MGMT << 2)) {
        return WIFI_BSS_ERR_FRAME;
    }
    {
        uint8_t subtype = (uint8_t)((fc & WIFI_BSS_FC_STYPE_MASK) >> 4);

        if (subtype != WIFI_BSS_FC_STYPE_BEACON &&
            subtype != WIFI_BSS_FC_STYPE_PROBE_RESP) {
            return WIFI_BSS_ERR_FRAME;
        }
    }

    copy_bytes(tmp.bssid, frame + 16u, WIFI_BSS_MAC_LEN);
    tmp.beacon_int = load_le16(frame + 32u);
    capab = load_le16(frame + 34u);
    tmp.capab_info = capab;
    tmp.privacy = (capab & WIFI_BSS_CAPAB_PRIVACY) != 0u;

    /* IE walk (hostap for_each_element/for_each_element_completed rule:
     * advance only while remaining >= 2 and remaining >= 2 + datalen; the
     * walk must consume the IE area exactly, otherwise the frame is
     * malformed and no half-parsed structure is produced). */
    pos = frame + WIFI_BSS_BEACON_MIN_LEN;
    remaining = frame_len - WIFI_BSS_BEACON_MIN_LEN;
    while (remaining > 0u) {
        uint8_t eid;
        uint8_t elen;

        if (remaining < 2u) {
            /* trailing 1-byte fragment */
            return WIFI_BSS_ERR_PARSE;
        }
        eid = pos[0];
        elen = pos[1];
        if (remaining - 2u < (size_t)elen) {
            /* datalen overruns the remaining bytes */
            return WIFI_BSS_ERR_PARSE;
        }

        switch (eid) {
        case WIFI_BSS_EID_SSID:
            /* ieee802_11_common.c:433-447: over-long SSID IEs are ignored;
             * the first legal SSID IE wins and later duplicates are
             * ignored. len 0 = hidden/wildcard SSID. */
            if (elen > WIFI_BSS_SSID_MAX_LEN) {
                break;
            }
            if (!ssid_seen) {
                copy_bytes(tmp.ssid, pos + 2u, elen);
                tmp.ssid_len = elen;
                tmp.hidden = elen == 0u;
                ssid_seen = true;
            }
            break;
        case WIFI_BSS_EID_SUPP_RATES:
            /* first valid (elen >= 1) IE wins, duplicates ignored */
            if (elen >= 1u && tmp.supp_rates_len == 0u) {
                copy_bytes(tmp.supp_rates, pos + 2u, elen);
                tmp.supp_rates_len = elen;
            }
            break;
        case 3u: /* WLAN_EID_DS_PARAMS */
            /* ieee802_11_common.c:452-456: elen 0 is skipped */
            if (elen >= 1u && !ds_seen) {
                ds_seen = true;
                ds_channel = pos[2];
            }
            break;
        case WIFI_BSS_EID_RSN:
            /* first RSN IE wins; an identical duplicate is ignored, a
             * different one is treated as malformed (fail-closed
             * tightening over hostap, which just keeps the first) */
            if (rsn_seen) {
                if ((size_t)elen != (size_t)tmp.rsn_ie_len ||
                    !bytes_equal(pos + 2u, tmp.rsn_ie_data, elen)) {
                    return WIFI_BSS_ERR_PARSE;
                }
            } else {
                copy_bytes(tmp.rsn_ie_data, pos + 2u, elen);
                tmp.rsn_ie_len = elen;
                rsn_seen = true;
            }
            break;
        case WIFI_BSS_EID_EXT_SUPP_RATES:
            if (elen >= 1u && tmp.ext_supp_rates_len == 0u) {
                copy_bytes(tmp.ext_supp_rates, pos + 2u, elen);
                tmp.ext_supp_rates_len = elen;
            }
            break;
        case WIFI_BSS_EID_VENDOR_SPECIFIC:
            /* vendor IEs (incl. WPA1 00:50:F2) are recognized but never
             * interpreted as RSN */
            break;
        default:
            /* unknown elements only bump the counter (ParseUnknown), the
             * frame itself is still fine */
            if (tmp.unknown_ie_count != 0xffffu) {
                tmp.unknown_ie_count++;
            }
            break;
        }

        pos += 2u + (size_t)elen;
        remaining -= 2u + (size_t)elen;
    }

    if (!ssid_seen) {
        return WIFI_BSS_ERR_MISSING_SSID;
    }

    if (ds_seen) {
        if (ds_channel < WIFI_BSS_CHANNEL_MIN ||
            ds_channel > WIFI_BSS_CHANNEL_MAX) {
            return WIFI_BSS_ERR_CHANNEL;
        }
        tmp.channel = ds_channel;
    } else if (fallback_channel >= WIFI_BSS_CHANNEL_MIN &&
               fallback_channel <= WIFI_BSS_CHANNEL_MAX) {
        tmp.channel = fallback_channel;
    } else {
        return WIFI_BSS_ERR_CHANNEL;
    }

    if (rsn_seen) {
        bool psk_ok = false;
        bool has_capab = false;
        uint16_t rsn_capab = 0u;

        if (rsn_body_parse(tmp.rsn_ie_data, tmp.rsn_ie_len, &psk_ok,
                           &has_capab, &rsn_capab) != 0) {
            return WIFI_BSS_ERR_RSN;
        }
        tmp.security = WIFI_BSS_SECURITY_RSN;
        tmp.rsn_psk_ccmp_supported = psk_ok;
        tmp.has_rsn_capab = has_capab;
        tmp.rsn_capab = rsn_capab;
    } else {
        /* no RSN: OPEN, or WEP/static-WPA when PRIVACY is set; the
         * selection layer rejects PRIVACY networks unconditionally and
         * open networks only when allow_open is false */
        tmp.security = WIFI_BSS_SECURITY_OPEN;
    }

    copy_struct(out, &tmp, sizeof(tmp));
    return WIFI_BSS_OK;
}

/* ------------------------------------------------------------------ */
/* Auth / Assoc Response parsing                                       */
/* ------------------------------------------------------------------ */

/* Shared mgmt-frame prologue: version 0, type mgmt, exact subtype. */
static enum wifi_bss_status mgmt_prologue(const uint8_t *frame,
                                          size_t frame_len,
                                          size_t min_len, uint8_t stype)
{
    uint16_t fc;

    if (frame == NULL) {
        return WIFI_BSS_ERR_ARGUMENT;
    }
    if (frame_len < min_len) {
        return WIFI_BSS_ERR_FRAME;
    }
    fc = load_le16(frame);
    if ((fc & WIFI_BSS_FC_VERSION_MASK) != 0u) {
        return WIFI_BSS_ERR_FRAME;
    }
    if ((fc & WIFI_BSS_FC_TYPE_MASK) != (WIFI_BSS_FC_TYPE_MGMT << 2)) {
        return WIFI_BSS_ERR_FRAME;
    }
    if ((uint8_t)((fc & WIFI_BSS_FC_STYPE_MASK) >> 4) != stype) {
        return WIFI_BSS_ERR_FRAME;
    }
    return WIFI_BSS_OK;
}

enum wifi_bss_status wifi_bss_parse_auth_resp(const uint8_t *frame,
                                              size_t frame_len,
                                              struct wifi_bss_auth_resp *out)
{
    struct wifi_bss_auth_resp tmp;
    enum wifi_bss_status rc;

    if (out == NULL) {
        return WIFI_BSS_ERR_ARGUMENT;
    }
    rc = mgmt_prologue(frame, frame_len, WIFI_BSS_AUTH_MIN_LEN,
                       WIFI_BSS_FC_STYPE_AUTH);
    if (rc != WIFI_BSS_OK) {
        return rc;
    }
    /* trailing elements after byte 30 are allowed and ignored */
    tmp.auth_alg = load_le16(frame + 24u);
    tmp.auth_transaction = load_le16(frame + 26u);
    tmp.status_code = load_le16(frame + 28u);
    copy_struct(out, &tmp, sizeof(tmp));
    return WIFI_BSS_OK;
}

enum wifi_bss_status wifi_bss_parse_assoc_resp(const uint8_t *frame,
                                               size_t frame_len,
                                               struct wifi_bss_assoc_resp *out)
{
    struct wifi_bss_assoc_resp tmp;
    enum wifi_bss_status rc;

    if (out == NULL) {
        return WIFI_BSS_ERR_ARGUMENT;
    }
    rc = mgmt_prologue(frame, frame_len, WIFI_BSS_ASSOC_RESP_MIN_LEN,
                       WIFI_BSS_FC_STYPE_ASSOC_RESP);
    if (rc != WIFI_BSS_OK) {
        return rc;
    }
    tmp.capab_info = load_le16(frame + 24u);
    tmp.status_code = load_le16(frame + 26u);
    tmp.aid = load_le16(frame + 28u);
    copy_struct(out, &tmp, sizeof(tmp));
    return WIFI_BSS_OK;
}

/* ------------------------------------------------------------------ */
/* Frame building                                                      */
/* ------------------------------------------------------------------ */

enum wifi_bss_status wifi_bss_build_auth_req(uint8_t out[WIFI_BSS_AUTH_FRAME_LEN],
                                             const uint8_t da[WIFI_BSS_MAC_LEN],
                                             const uint8_t sa[WIFI_BSS_MAC_LEN],
                                             const uint8_t bssid[WIFI_BSS_MAC_LEN],
                                             uint16_t seq_ctrl)
{
    if (out == NULL || da == NULL || sa == NULL || bssid == NULL) {
        return WIFI_BSS_ERR_ARGUMENT;
    }
    zero_bytes(out, WIFI_BSS_AUTH_FRAME_LEN);
    store_le16(out, WIFI_BSS_AUTH_FC); /* duration stays 0 */
    copy_bytes(out + 4u, da, WIFI_BSS_MAC_LEN);
    copy_bytes(out + 10u, sa, WIFI_BSS_MAC_LEN);
    copy_bytes(out + 16u, bssid, WIFI_BSS_MAC_LEN);
    store_le16(out + 22u, seq_ctrl);
    store_le16(out + 24u, WIFI_BSS_AUTH_ALG_OPEN);
    store_le16(out + 26u, WIFI_BSS_AUTH_TRANSACTION_REQ);
    store_le16(out + 28u, 0u); /* WLAN_STATUS_SUCCESS */
    return WIFI_BSS_OK;
}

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
                                              size_t rsn_ie_len)
{
    size_t total;
    size_t off;

    if (out == NULL || written == NULL || da_bssid == NULL ||
        sa_mac == NULL || bssid == NULL) {
        return WIFI_BSS_ERR_ARGUMENT;
    }
    if (ssid_len > WIFI_BSS_SSID_MAX_LEN || (ssid == NULL && ssid_len > 0u)) {
        return WIFI_BSS_ERR_ARGUMENT;
    }
    if (supp_rates == NULL || supp_rates_len < 1u ||
        supp_rates_len > WIFI_BSS_RSN_IE_DATA_MAX) {
        /* never send an empty SUPP_RATES IE to the AP */
        return WIFI_BSS_ERR_ARGUMENT;
    }
    if (rsn_ie_len > WIFI_BSS_RSN_IE_DATA_MAX ||
        (rsn_ie_data == NULL && rsn_ie_len > 0u)) {
        return WIFI_BSS_ERR_ARGUMENT;
    }

    total = WIFI_BSS_ASSOC_REQ_FIXED_OFF + 2u + ssid_len +
            2u + supp_rates_len;
    if (rsn_ie_len > 0u) {
        total += 2u + rsn_ie_len;
    }
    if (out_cap < total) {
        /* capacity error: not a single byte is written */
        return WIFI_BSS_ERR_CAPACITY;
    }

    zero_bytes(out, total);
    store_le16(out, (uint16_t)((WIFI_BSS_FC_STYPE_ASSOC_REQ << 4) |
                               (WIFI_BSS_FC_TYPE_MGMT << 2)));
    copy_bytes(out + 4u, da_bssid, WIFI_BSS_MAC_LEN);
    copy_bytes(out + 10u, sa_mac, WIFI_BSS_MAC_LEN);
    copy_bytes(out + 16u, bssid, WIFI_BSS_MAC_LEN);
    store_le16(out + 22u, seq_ctrl);
    store_le16(out + 24u, capab_info);
    store_le16(out + 26u, listen_interval);

    off = WIFI_BSS_ASSOC_REQ_FIXED_OFF;
    out[off] = WIFI_BSS_EID_SSID;
    out[off + 1u] = (uint8_t)ssid_len;
    copy_bytes(out + off + 2u, ssid, ssid_len);
    off += 2u + ssid_len;

    out[off] = WIFI_BSS_EID_SUPP_RATES;
    out[off + 1u] = (uint8_t)supp_rates_len;
    copy_bytes(out + off + 2u, supp_rates, supp_rates_len);
    off += 2u + supp_rates_len;

    if (rsn_ie_len > 0u) {
        out[off] = WIFI_BSS_EID_RSN;
        out[off + 1u] = (uint8_t)rsn_ie_len;
        copy_bytes(out + off + 2u, rsn_ie_data, rsn_ie_len);
        off += 2u + rsn_ie_len;
    }

    *written = off;
    return WIFI_BSS_OK;
}

/* ------------------------------------------------------------------ */
/* State machine internals                                             */
/* ------------------------------------------------------------------ */

static struct wifi_bss_event *queue_event(struct wifi_bss_sm *sm,
                                          enum wifi_bss_event_type type)
{
    struct wifi_bss_event *ev;
    size_t idx;

    if (sm->queue_len >= WIFI_BSS_EVENT_QUEUE_LEN) {
        return NULL;
    }
    idx = sm->queue_head + sm->queue_len;
    if (idx >= WIFI_BSS_EVENT_QUEUE_LEN) {
        idx -= WIFI_BSS_EVENT_QUEUE_LEN;
    }
    ev = &sm->queue[idx];
    zero_bytes((uint8_t *)ev, sizeof(*ev));
    ev->type = type;
    sm->queue_len++;
    return ev;
}

/* Transition to FAILED and queue the CONNECT_FAIL event. */
static void fail_now(struct wifi_bss_sm *sm, enum wifi_bss_fail_reason reason,
                     uint16_t status_code)
{
    struct wifi_bss_event *ev = queue_event(sm, WIFI_BSS_EV_CONNECT_FAIL);

    sm->state = WIFI_BSS_STATE_FAILED;
    if (ev != NULL) {
        ev->reason = reason;
        ev->status_code = status_code;
    }
}

/* Uniform time rule for entries taking now_ms. Sets *fired when the current
 * phase timed out (the FAILED transition and CONNECT_FAIL event have been
 * performed on return). */
static enum wifi_bss_status time_entry(struct wifi_bss_sm *sm, uint32_t now_ms,
                                       bool *fired)
{
    uint32_t limit;
    bool timed_out = false;

    *fired = false;
    if (now_ms < sm->last_now_ms) {
        return WIFI_BSS_ERR_TIME;
    }
    sm->last_now_ms = now_ms;

    switch (sm->state) {
    case WIFI_BSS_STATE_SCANNING:
        limit = sm->cfg.scan_timeout_ms;
        break;
    case WIFI_BSS_STATE_AUTH_SENT:
        limit = sm->cfg.auth_timeout_ms;
        break;
    case WIFI_BSS_STATE_ASSOC_SENT:
        limit = sm->cfg.assoc_timeout_ms;
        break;
    default:
        return WIFI_BSS_OK;
    }

    /* exact equality fires: now - start == timeout is a timeout */
    if (now_ms - sm->phase_start_ms >= limit) {
        enum wifi_bss_fail_reason reason = WIFI_BSS_FAIL_NONE;

        if (sm->state == WIFI_BSS_STATE_SCANNING) {
            reason = WIFI_BSS_FAIL_TIMEOUT_SCAN;
        } else if (sm->state == WIFI_BSS_STATE_AUTH_SENT) {
            reason = WIFI_BSS_FAIL_TIMEOUT_AUTH;
        } else {
            reason = WIFI_BSS_FAIL_TIMEOUT_ASSOC;
        }
        fail_now(sm, reason, 0u);
        timed_out = true;
    }
    *fired = timed_out;
    return WIFI_BSS_OK;
}

static bool candidate_matches(const struct wifi_bss_sm *sm,
                              const struct wifi_bss_info *info)
{
    if (info->security == WIFI_BSS_SECURITY_RSN) {
        if (!info->rsn_psk_ccmp_supported) {
            return false;
        }
    } else {
        /* OPEN classification with PRIVACY set is WEP/static-WPA: never
         * selectable, regardless of allow_open */
        if (info->privacy) {
            return false;
        }
        if (!sm->cfg.allow_open) {
            return false;
        }
    }
    if (sm->target_ssid_len == 0u) {
        /* wildcard target: any non-hidden SSID */
        return info->ssid_len > 0u;
    }
    return (size_t)info->ssid_len == (size_t)sm->target_ssid_len &&
           bytes_equal(info->ssid, sm->target_ssid, sm->target_ssid_len);
}

static void candidate_add(struct wifi_bss_sm *sm,
                          const struct wifi_bss_info *info)
{
    size_t i;
    size_t min_idx = 0u;

    /* a repeated BSSID replaces its previous entry (last scan wins) */
    for (i = 0; i < sm->candidate_count; ++i) {
        if (bytes_equal(sm->candidates[i].bssid, info->bssid,
                        WIFI_BSS_MAC_LEN)) {
            copy_struct(&sm->candidates[i], info, sizeof(*info));
            return;
        }
    }

    if (sm->candidate_count < WIFI_BSS_MAX_CANDIDATES) {
        copy_struct(&sm->candidates[sm->candidate_count], info,
                    sizeof(*info));
        sm->candidate_count++;
        return;
    }

    /* full set: only a strictly stronger RSSI replaces the weakest
     * candidate (first weakest index on ties: fully deterministic) */
    for (i = 1; i < sm->candidate_count; ++i) {
        if (sm->candidates[i].rssi_dbm < sm->candidates[min_idx].rssi_dbm) {
            min_idx = i;
        }
    }
    if (info->rssi_dbm > sm->candidates[min_idx].rssi_dbm) {
        copy_struct(&sm->candidates[min_idx], info, sizeof(*info));
    } else {
        sm->ignored_frames++;
    }
}

/* ------------------------------------------------------------------ */
/* State machine API                                                   */
/* ------------------------------------------------------------------ */

enum wifi_bss_status wifi_bss_sm_init(struct wifi_bss_sm *sm,
                                      const struct wifi_bss_config *cfg)
{
    if (sm == NULL || cfg == NULL) {
        return WIFI_BSS_ERR_ARGUMENT;
    }
    if (cfg->scan_timeout_ms == 0u || cfg->auth_timeout_ms == 0u ||
        cfg->assoc_timeout_ms == 0u) {
        return WIFI_BSS_ERR_ARGUMENT;
    }
    zero_bytes((uint8_t *)sm, sizeof(*sm));
    sm->cfg = *cfg;
    sm->state = WIFI_BSS_STATE_IDLE;
    return WIFI_BSS_OK;
}

enum wifi_bss_status wifi_bss_set_target_ssid(struct wifi_bss_sm *sm,
                                              const uint8_t *ssid,
                                              size_t ssid_len)
{
    if (sm == NULL) {
        return WIFI_BSS_ERR_ARGUMENT;
    }
    if (ssid_len > WIFI_BSS_SSID_MAX_LEN || (ssid == NULL && ssid_len > 0u)) {
        return WIFI_BSS_ERR_ARGUMENT;
    }
    zero_bytes(sm->target_ssid, sizeof(sm->target_ssid));
    if (ssid_len > 0u) {
        copy_bytes(sm->target_ssid, ssid, ssid_len);
    }
    sm->target_ssid_len = (uint8_t)ssid_len;
    return WIFI_BSS_OK;
}

enum wifi_bss_status wifi_bss_pop_event(struct wifi_bss_sm *sm,
                                        struct wifi_bss_event *out)
{
    if (sm == NULL || out == NULL) {
        return WIFI_BSS_ERR_ARGUMENT;
    }
    if (sm->queue_len == 0u) {
        return WIFI_BSS_ERR_EMPTY;
    }
    copy_struct(out, &sm->queue[sm->queue_head], sizeof(*out));
    sm->queue_head++;
    if (sm->queue_head >= WIFI_BSS_EVENT_QUEUE_LEN) {
        sm->queue_head = 0u;
    }
    sm->queue_len--;
    return WIFI_BSS_OK;
}

enum wifi_bss_status wifi_bss_tick(struct wifi_bss_sm *sm, uint32_t now_ms)
{
    bool fired;

    if (sm == NULL) {
        return WIFI_BSS_ERR_ARGUMENT;
    }
    return time_entry(sm, now_ms, &fired);
}

enum wifi_bss_status wifi_bss_start_scan(struct wifi_bss_sm *sm, uint32_t now_ms)
{
    struct wifi_bss_event *ev;
    bool fired;
    enum wifi_bss_status rc;

    if (sm == NULL) {
        return WIFI_BSS_ERR_ARGUMENT;
    }
    rc = time_entry(sm, now_ms, &fired);
    if (rc != WIFI_BSS_OK) {
        return rc;
    }
    if (fired) {
        return WIFI_BSS_ERR_STATE;
    }
    if (sm->state != WIFI_BSS_STATE_IDLE &&
        sm->state != WIFI_BSS_STATE_FAILED) {
        return WIFI_BSS_ERR_STATE;
    }
    sm->candidate_count = 0u;
    sm->selected_valid = false;
    sm->state = WIFI_BSS_STATE_SCANNING;
    sm->phase_start_ms = now_ms;
    ev = queue_event(sm, WIFI_BSS_EV_START_SCAN);
    if (ev == NULL) {
        return WIFI_BSS_ERR_CAPACITY;
    }
    return WIFI_BSS_OK;
}

enum wifi_bss_status wifi_bss_scan_result(struct wifi_bss_sm *sm,
                                          uint32_t now_ms,
                                          const uint8_t *frame,
                                          size_t frame_len, int8_t rssi_dbm)
{
    struct wifi_bss_info info;
    enum wifi_bss_status rc;
    bool fired;

    if (sm == NULL || frame == NULL) {
        return WIFI_BSS_ERR_ARGUMENT;
    }
    rc = time_entry(sm, now_ms, &fired);
    if (rc != WIFI_BSS_OK) {
        return rc;
    }
    if (fired) {
        return WIFI_BSS_ERR_STATE;
    }
    if (sm->state != WIFI_BSS_STATE_SCANNING) {
        sm->ignored_frames++;
        return WIFI_BSS_ERR_STATE;
    }

    /* the state machine has no channel metadata of its own: beacons
     * without DS_PARAMS are unusable here (fallback_channel 0) */
    rc = wifi_bss_parse_bss(frame, frame_len, 0u, rssi_dbm, &info);
    if (rc != WIFI_BSS_OK) {
        sm->dropped_frames++;
        return WIFI_BSS_OK;
    }
    if (!candidate_matches(sm, &info)) {
        sm->ignored_frames++;
        return WIFI_BSS_OK;
    }
    candidate_add(sm, &info);
    return WIFI_BSS_OK;
}

enum wifi_bss_status wifi_bss_scan_done(struct wifi_bss_sm *sm, uint32_t now_ms)
{
    bool fired;
    enum wifi_bss_status rc;
    size_t i;
    size_t best = 0u;
    struct wifi_bss_event *ev;

    if (sm == NULL) {
        return WIFI_BSS_ERR_ARGUMENT;
    }
    rc = time_entry(sm, now_ms, &fired);
    if (rc != WIFI_BSS_OK) {
        return rc;
    }
    if (fired) {
        return WIFI_BSS_ERR_STATE;
    }
    if (sm->state != WIFI_BSS_STATE_SCANNING) {
        return WIFI_BSS_ERR_STATE;
    }

    if (sm->candidate_count == 0u) {
        fail_now(sm, WIFI_BSS_FAIL_NO_BSS, 0u);
        return WIFI_BSS_OK;
    }

    /* strongest RSSI wins; ties go to the lexicographically smaller BSSID */
    for (i = 1u; i < sm->candidate_count; ++i) {
        const struct wifi_bss_info *cand = &sm->candidates[i];
        const struct wifi_bss_info *best_cand = &sm->candidates[best];

        if (cand->rssi_dbm > best_cand->rssi_dbm ||
            (cand->rssi_dbm == best_cand->rssi_dbm &&
             bytes_cmp(cand->bssid, best_cand->bssid,
                       WIFI_BSS_MAC_LEN) < 0)) {
            best = i;
        }
    }

    copy_struct(&sm->selected, &sm->candidates[best], sizeof(sm->selected));
    sm->selected_valid = true;
    sm->candidate_count = 0u;
    sm->state = WIFI_BSS_STATE_AUTH_SENT;
    sm->phase_start_ms = now_ms;

    ev = queue_event(sm, WIFI_BSS_EV_SEND_AUTH);
    if (ev == NULL) {
        return WIFI_BSS_ERR_CAPACITY;
    }
    if (wifi_bss_build_auth_req(ev->frame, sm->selected.bssid, sm->cfg.sta_mac,
                                sm->selected.bssid, 0u) != WIFI_BSS_OK) {
        return WIFI_BSS_ERR_ARGUMENT;
    }
    ev->frame_len = WIFI_BSS_AUTH_FRAME_LEN;
    return WIFI_BSS_OK;
}

enum wifi_bss_status wifi_bss_auth_resp(struct wifi_bss_sm *sm,
                                        uint32_t now_ms,
                                        const uint8_t *frame, size_t frame_len)
{
    struct wifi_bss_auth_resp auth;
    enum wifi_bss_status rc;
    bool fired;

    if (sm == NULL || frame == NULL) {
        return WIFI_BSS_ERR_ARGUMENT;
    }
    rc = time_entry(sm, now_ms, &fired);
    if (rc != WIFI_BSS_OK) {
        return rc;
    }
    if (fired) {
        return WIFI_BSS_ERR_STATE;
    }
    if (sm->state != WIFI_BSS_STATE_AUTH_SENT) {
        sm->ignored_frames++;
        return WIFI_BSS_ERR_STATE;
    }
    if (wifi_bss_parse_auth_resp(frame, frame_len, &auth) != WIFI_BSS_OK) {
        sm->ignored_frames++;
        return WIFI_BSS_OK;
    }
    if (!bytes_equal(frame + 16u, sm->selected.bssid, WIFI_BSS_MAC_LEN) ||
        !bytes_equal(frame + 4u, sm->cfg.sta_mac, WIFI_BSS_MAC_LEN)) {
        sm->ignored_frames++;
        return WIFI_BSS_OK;
    }

    if (auth.auth_alg != WIFI_BSS_AUTH_ALG_OPEN ||
        auth.auth_transaction != WIFI_BSS_AUTH_TRANSACTION_RESP ||
        auth.status_code != 0u) {
        fail_now(sm, WIFI_BSS_FAIL_AUTH_REJECTED, auth.status_code);
        return WIFI_BSS_OK;
    }

    {
        /* rates: SUPP_RATES first, EXT_SUPP_RATES as fallback; neither
         * published -> association cannot even be attempted */
        const uint8_t *rates = NULL;
        size_t rates_len = 0u;
        const uint8_t *rsn = NULL;
        size_t rsn_len = 0u;
        uint8_t abuf[WIFI_BSS_MAX_FRAME_BUILD];
        size_t written = 0u;
        struct wifi_bss_event *ev;

        if (sm->selected.supp_rates_len > 0u) {
            rates = sm->selected.supp_rates;
            rates_len = sm->selected.supp_rates_len;
        } else if (sm->selected.ext_supp_rates_len > 0u) {
            rates = sm->selected.ext_supp_rates;
            rates_len = sm->selected.ext_supp_rates_len;
        } else {
            fail_now(sm, WIFI_BSS_FAIL_NO_RATES, 0u);
            return WIFI_BSS_OK;
        }
        if (sm->selected.security == WIFI_BSS_SECURITY_RSN &&
            sm->selected.rsn_ie_len > 0u) {
            rsn = sm->selected.rsn_ie_data;
            rsn_len = sm->selected.rsn_ie_len;
        }

        /* capability bits are echoed from the selected BSS; the listen
         * interval is the fixed 1-beacon policy; seq_ctrl 0 until the
         * glue layer allocates sequence numbers */
        if (wifi_bss_build_assoc_req(abuf, sizeof(abuf), &written,
                                     sm->selected.bssid, sm->cfg.sta_mac,
                                     sm->selected.bssid, 0u,
                                     sm->selected.capab_info,
                                     WIFI_BSS_LISTEN_INTERVAL,
                                     sm->selected.ssid, sm->selected.ssid_len,
                                     rates, rates_len, rsn, rsn_len) !=
            WIFI_BSS_OK) {
            fail_now(sm, WIFI_BSS_FAIL_NO_RATES, 0u);
            return WIFI_BSS_OK;
        }

        ev = queue_event(sm, WIFI_BSS_EV_SEND_ASSOC);
        if (ev == NULL) {
            return WIFI_BSS_ERR_CAPACITY;
        }
        copy_bytes(ev->frame, abuf, written);
        ev->frame_len = (uint16_t)written;
        sm->state = WIFI_BSS_STATE_ASSOC_SENT;
        sm->phase_start_ms = now_ms;
    }
    return WIFI_BSS_OK;
}

enum wifi_bss_status wifi_bss_assoc_resp(struct wifi_bss_sm *sm,
                                         uint32_t now_ms,
                                         const uint8_t *frame, size_t frame_len)
{
    struct wifi_bss_assoc_resp assoc;
    enum wifi_bss_status rc;
    bool fired;
    uint16_t aid;

    if (sm == NULL || frame == NULL) {
        return WIFI_BSS_ERR_ARGUMENT;
    }
    rc = time_entry(sm, now_ms, &fired);
    if (rc != WIFI_BSS_OK) {
        return rc;
    }
    if (fired) {
        return WIFI_BSS_ERR_STATE;
    }
    if (sm->state != WIFI_BSS_STATE_ASSOC_SENT) {
        sm->ignored_frames++;
        return WIFI_BSS_ERR_STATE;
    }
    if (wifi_bss_parse_assoc_resp(frame, frame_len, &assoc) != WIFI_BSS_OK) {
        sm->ignored_frames++;
        return WIFI_BSS_OK;
    }
    if (!bytes_equal(frame + 16u, sm->selected.bssid, WIFI_BSS_MAC_LEN) ||
        !bytes_equal(frame + 4u, sm->cfg.sta_mac, WIFI_BSS_MAC_LEN)) {
        sm->ignored_frames++;
        return WIFI_BSS_OK;
    }

    aid = (uint16_t)(assoc.aid & WIFI_BSS_AID_MASK);
    if (assoc.status_code == 0u && aid >= WIFI_BSS_AID_MIN &&
        aid <= WIFI_BSS_AID_MAX) {
        struct wifi_bss_event *ev = queue_event(sm, WIFI_BSS_EV_ASSOCIATED);

        if (ev == NULL) {
            return WIFI_BSS_ERR_CAPACITY;
        }
        sm->state = WIFI_BSS_STATE_ASSOCIATED;
        copy_bytes(ev->bssid, sm->selected.bssid, WIFI_BSS_MAC_LEN);
        ev->channel = sm->selected.channel;
        ev->security = sm->selected.security;
        copy_bytes(ev->ssid, sm->selected.ssid, sm->selected.ssid_len);
        ev->ssid_len = sm->selected.ssid_len;
        return WIFI_BSS_OK;
    }

    fail_now(sm, WIFI_BSS_FAIL_ASSOC_REJECTED, assoc.status_code);
    return WIFI_BSS_OK;
}

enum wifi_bss_status wifi_bss_disconnect(struct wifi_bss_sm *sm)
{
    struct wifi_bss_event *ev;

    if (sm == NULL) {
        return WIFI_BSS_ERR_ARGUMENT;
    }
    if (sm->state == WIFI_BSS_STATE_IDLE) {
        return WIFI_BSS_OK;
    }
    sm->state = WIFI_BSS_STATE_IDLE;
    sm->candidate_count = 0u;
    sm->selected_valid = false;
    ev = queue_event(sm, WIFI_BSS_EV_DISCONNECTED);
    if (ev == NULL) {
        return WIFI_BSS_ERR_CAPACITY;
    }
    return WIFI_BSS_OK;
}
