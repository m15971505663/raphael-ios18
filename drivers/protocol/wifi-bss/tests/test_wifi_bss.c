/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for drivers/protocol/wifi-bss.
 *
 * Two modes:
 *   1. no argument: self-test. Hand-built Beacon / ProbeResp / Auth /
 *      AssocResp frames (plus deliberately malformed variants) cover every
 *      parser rule, every state machine branch, the exact timeout
 *      boundaries, BSSID/DA mismatch handling, candidate-set replacement,
 *      AID bounds and the build_assoc_req capacity canary. The frame
 *      builders below are written independently of the module under test.
 *   2. --harness: line protocol on stdin (hex fields), one result line per
 *      command, driven by tests/test_wifi_bss.py whose pure-Python 802.11
 *      oracle computes every expectation independently of the C code.
 *
 * Each failing check prints FAIL <name> and the process exits non-zero.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "wifi_bss.h"

static int g_failures;

static void check(int ok, const char *name)
{
    if (!ok) {
        printf("FAIL %s\n", name);
        g_failures++;
    }
}

/* ------------------------------------------------------------------ */
/* Shared fixed parameters (must match tests/test_wifi_bss.py)         */
/* ------------------------------------------------------------------ */

static const uint8_t STA_MAC[6] = { 0x02, 0x00, 0x00, 0x00, 0x00, 0x01 };
static const uint8_t AP1[6] = { 0x02, 0x00, 0x00, 0x00, 0x00, 0x02 };
static const uint8_t AP2[6] = { 0x02, 0x00, 0x00, 0x00, 0x00, 0x03 };
static const uint8_t AP3[6] = { 0x02, 0x00, 0x00, 0x00, 0x00, 0x04 };
static const uint8_t BCAST[6] = { 0xff, 0xff, 0xff, 0xff, 0xff, 0xff };

/* Canonical 20-byte RSN IE data (version 1, group CCMP, 1x pairwise CCMP,
 * 1x AKM PSK, capabilities 0x0000). */
static const uint8_t RSN_DATA20[20] = {
    0x01, 0x00,
    0x00, 0x0f, 0xac, 0x04,
    0x01, 0x00,
    0x00, 0x0f, 0xac, 0x04,
    0x01, 0x00,
    0x00, 0x0f, 0xac, 0x02,
    0x00, 0x00
};
/* 18-byte short form without capabilities. */
static const uint8_t RSN_DATA18[18] = {
    0x01, 0x00,
    0x00, 0x0f, 0xac, 0x04,
    0x01, 0x00,
    0x00, 0x0f, 0xac, 0x04,
    0x01, 0x00,
    0x00, 0x0f, 0xac, 0x02
};
/* 802.11b/g example rate encoding, test-only (not a module default). */
static const uint8_t RATES_BG[8] = { 0x82, 0x84, 0x8b, 0x96, 0x0c, 0x12,
                                     0x18, 0x24 };
static const uint8_t SSID_OK[12] = "raphael-wifi";

/* ------------------------------------------------------------------ */
/* Independent frame builders                                          */
/* ------------------------------------------------------------------ */

struct ie {
    uint8_t id;
    uint8_t len;
    const uint8_t *data;
};

static void put_le16(uint8_t *p, uint16_t v)
{
    p[0] = (uint8_t)(v & 0xffu);
    p[1] = (uint8_t)(v >> 8);
}

/* 24-byte mgmt header (fc, duration 0, da, sa, bssid, seq_ctrl 0). */
static size_t mgmt_hdr(uint8_t *buf, uint8_t stype, const uint8_t *sa,
                       const uint8_t *bssid)
{
    put_le16(buf, (uint16_t)((stype << 4) | (0u << 2)));
    buf[2] = 0u;
    buf[3] = 0u;
    memcpy(buf + 4, BCAST, 6);
    memcpy(buf + 10, sa, 6);
    memcpy(buf + 16, bssid, 6);
    buf[22] = 0u;
    buf[23] = 0u;
    return 24u;
}

/* Beacon / ProbeResp: 24B header + 12B fixed body + IEs. */
static size_t mk_beacon(uint8_t *buf, uint8_t stype, const uint8_t *bssid,
                        uint16_t capab, uint16_t bcn_int,
                        const struct ie *ies, size_t n_ies)
{
    size_t off = mgmt_hdr(buf, stype, bssid, bssid);
    size_t i;

    memset(buf + off, 0, 8); /* timestamp */
    off += 8u;
    put_le16(buf + off, bcn_int);
    off += 2u;
    put_le16(buf + off, capab);
    off += 2u;
    for (i = 0; i < n_ies; ++i) {
        buf[off] = ies[i].id;
        buf[off + 1] = ies[i].len;
        if (ies[i].len > 0) {
            memcpy(buf + off + 2, ies[i].data, ies[i].len);
        }
        off += 2u + ies[i].len;
    }
    return off;
}

static size_t mk_auth_resp(uint8_t *buf, const uint8_t *bssid,
                           const uint8_t *da, uint16_t alg, uint16_t txn,
                           uint16_t status)
{
    size_t off = mgmt_hdr(buf, 11u, bssid, bssid);

    memcpy(buf + 4, da, 6); /* DA must be the STA for accepted frames */
    put_le16(buf + off, alg);
    put_le16(buf + off + 2, txn);
    put_le16(buf + off + 4, status);
    return off + 6u;
}

static size_t mk_assoc_resp(uint8_t *buf, const uint8_t *bssid,
                            const uint8_t *da, uint16_t capab,
                            uint16_t status, uint16_t aid)
{
    size_t off = mgmt_hdr(buf, 1u, bssid, bssid);

    memcpy(buf + 4, da, 6);
    put_le16(buf + off, capab);
    put_le16(buf + off + 2, status);
    put_le16(buf + off + 4, aid);
    return off + 6u;
}

/* Standard RSN BSS beacon (PRIVACY + RSN IE + DS_PARAMS + SSID + rates +
 * one unknown element id). */
static size_t mk_rsn_beacon(uint8_t *buf, const uint8_t *bssid,
                            const uint8_t *ssid, size_t ssid_len,
                            uint8_t channel)
{
    uint8_t ds[1];
    uint8_t marker[1];
    struct ie ies[5];

    ds[0] = channel;
    marker[0] = 0x55;
    ies[0].id = 0u;
    ies[0].len = (uint8_t)ssid_len;
    ies[0].data = ssid;
    ies[1].id = 1u;
    ies[1].len = sizeof(RATES_BG);
    ies[1].data = RATES_BG;
    ies[2].id = 3u;
    ies[2].len = 1u;
    ies[2].data = ds;
    ies[3].id = 48u;
    ies[3].len = sizeof(RSN_DATA20);
    ies[3].data = RSN_DATA20;
    ies[4].id = 74u; /* unknown element id -> ParseUnknown */
    ies[4].len = 1u;
    ies[4].data = marker;
    return mk_beacon(buf, 8u, bssid, 0x0431, 100u, ies, 5u);
}

static size_t mk_open_beacon(uint8_t *buf, const uint8_t *bssid,
                             const uint8_t *ssid, size_t ssid_len,
                             uint8_t channel, uint16_t capab)
{
    uint8_t ds[1];
    struct ie ies[3];

    ds[0] = channel;
    ies[0].id = 0u;
    ies[0].len = (uint8_t)ssid_len;
    ies[0].data = ssid;
    ies[1].id = 1u;
    ies[1].len = sizeof(RATES_BG);
    ies[1].data = RATES_BG;
    ies[2].id = 3u;
    ies[2].len = 1u;
    ies[2].data = ds;
    return mk_beacon(buf, 8u, bssid, capab, 100u, ies, 3u);
}

/* ------------------------------------------------------------------ */
/* Parser tests                                                        */
/* ------------------------------------------------------------------ */

static void test_parse_bss_basic(void)
{
    uint8_t buf[512];
    size_t len;
    struct wifi_bss_info info;

    len = mk_rsn_beacon(buf, AP1, SSID_OK, sizeof(SSID_OK), 6u);
    check(wifi_bss_parse_bss(buf, len, 0u, -51, &info) == WIFI_BSS_OK,
          "good RSN beacon parses");
    check(memcmp(info.bssid, AP1, 6) == 0, "beacon bssid extracted");
    check(info.beacon_int == 100u, "beacon interval extracted");
    check(info.capab_info == 0x0431u, "capab_info extracted");
    check(info.privacy, "PRIVACY bit4 recorded");
    check(info.channel == 6u, "DS_PARAMS channel extracted");
    check((size_t)info.ssid_len == sizeof(SSID_OK) &&
              memcmp(info.ssid, SSID_OK, sizeof(SSID_OK)) == 0,
          "ssid bytes copied");
    check(!info.hidden, "non-empty ssid not hidden");
    check(info.security == WIFI_BSS_SECURITY_RSN, "RSN classified");
    check(info.rsn_psk_ccmp_supported, "canonical RSN policy passes");
    check(info.has_rsn_capab && info.rsn_capab == 0x0000u,
          "RSN capabilities recorded");
    check(info.unknown_ie_count == 1u, "unknown IE counted");
    check((size_t)info.rsn_ie_len == sizeof(RSN_DATA20) &&
              memcmp(info.rsn_ie_data, RSN_DATA20, sizeof(RSN_DATA20)) == 0,
          "RSN IE data embedded");
    check((size_t)info.supp_rates_len == sizeof(RATES_BG),
          "SUPP_RATES length recorded");
    check(info.rssi_dbm == -51, "caller rssi metadata stored");

    /* ProbeResp subtype accepted too */
    len = mk_beacon(buf, 5u, AP1, 0x0501, 100u, (struct ie[2]) {
        { 0, sizeof(SSID_OK), SSID_OK },
        { 3, 1, (const uint8_t[1]) { 11u } }
    }, 2);
    check(wifi_bss_parse_bss(buf, len, 0u, -50, &info) == WIFI_BSS_OK &&
              info.channel == 11u,
          "probe resp accepted");

    /* short form without capabilities */
    len = mk_beacon(buf, 8u, AP1, 0x0001, 100u, (struct ie[3]) {
        { 0, sizeof(SSID_OK), SSID_OK },
        { 3, 1, (const uint8_t[1]) { 1u } },
        { 48, sizeof(RSN_DATA18), RSN_DATA18 }
    }, 3);
    check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) == WIFI_BSS_OK,
          "18B RSN without capab parses");
    check(info.rsn_psk_ccmp_supported && !info.has_rsn_capab,
          "short-form RSN policy passes, capab absent");

    /* multi pairwise + multi AKM containing CCMP and PSK */
    {
        uint8_t body[30];
        size_t bl = 0u;
        static const uint8_t ccmp[4] = { 0x00, 0x0f, 0xac, 0x04 };
        static const uint8_t tkip[4] = { 0x00, 0x0f, 0xac, 0x02 };
        static const uint8_t psk[4] = { 0x00, 0x0f, 0xac, 0x02 };
        static const uint8_t sae[4] = { 0x00, 0x0f, 0xac, 0x08 };

        body[bl++] = 0x01;
        body[bl++] = 0x00;
        memcpy(body + bl, ccmp, 4);
        bl += 4; /* group CCMP */
        body[bl++] = 0x02;
        body[bl++] = 0x00; /* 2 pairwise */
        memcpy(body + bl, tkip, 4);
        bl += 4;
        memcpy(body + bl, ccmp, 4);
        bl += 4;
        body[bl++] = 0x02;
        body[bl++] = 0x00; /* 2 AKM */
        memcpy(body + bl, sae, 4);
        bl += 4;
        memcpy(body + bl, psk, 4);
        bl += 4;
        put_le16(body + bl, 0x000c);
        bl += 2; /* capabilities */
        len = mk_beacon(buf, 8u, AP1, 0x0001, 100u, (struct ie[3]) {
            { 0, sizeof(SSID_OK), SSID_OK },
            { 3, 1, (const uint8_t[1]) { 14u } },
            { 48, (uint8_t)bl, body }
        }, 3);
        check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) == WIFI_BSS_OK,
              "multi-suite RSN parses");
        check(info.rsn_psk_ccmp_supported && info.channel == 14u,
              "multi-suite RSN policy passes");
    }
}

static void test_parse_bss_frame_errors(void)
{
    uint8_t buf[512];
    size_t len;
    struct wifi_bss_info info;

    len = mk_rsn_beacon(buf, AP1, SSID_OK, sizeof(SSID_OK), 6u);
    check(wifi_bss_parse_bss(NULL, len, 0u, 0, &info) ==
              WIFI_BSS_ERR_ARGUMENT,
          "NULL frame rejected");
    check(wifi_bss_parse_bss(buf, len, 0u, 0, NULL) == WIFI_BSS_ERR_ARGUMENT,
          "NULL out rejected");

    check(wifi_bss_parse_bss(buf, 35u, 0u, 0, &info) == WIFI_BSS_ERR_FRAME,
          "35-byte frame too short");

    buf[0] |= 0x03; /* FC version 3 */
    check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) == WIFI_BSS_ERR_FRAME,
          "FC version != 0 rejected");
    buf[0] = 0xb4; /* type 1 (ctrl), subtype 11 */
    check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) == WIFI_BSS_ERR_FRAME,
          "type != mgmt rejected");
    buf[0] = 0x40; /* type mgmt, subtype 4 (probe req) */
    check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) == WIFI_BSS_ERR_FRAME,
          "probe req subtype rejected");
    buf[0] = 0x00; /* assoc req subtype 0 */
    check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) == WIFI_BSS_ERR_FRAME,
          "assoc req subtype rejected");
}

static void test_ie_walk(void)
{
    uint8_t buf[512];
    size_t len;
    struct wifi_bss_info info;

    /* trailing 1-byte fragment */
    len = mk_rsn_beacon(buf, AP1, SSID_OK, sizeof(SSID_OK), 6u);
    buf[len] = 0xdd;
    check(wifi_bss_parse_bss(buf, len + 1u, 0u, 0, &info) ==
              WIFI_BSS_ERR_PARSE,
          "IE area trailing fragment fails");

    /* datalen overruns the IE area */
    len = mk_rsn_beacon(buf, AP1, SSID_OK, sizeof(SSID_OK), 6u);
    buf[len - 3] = 40u; /* last IE declares far more data than present */
    check(wifi_bss_parse_bss(buf, len - 1u, 0u, 0, &info) ==
              WIFI_BSS_ERR_PARSE,
          "IE datalen overrun fails");

    /* unknown IE ids do not fail the parse (ParseUnknown) */
    len = mk_rsn_beacon(buf, AP1, SSID_OK, sizeof(SSID_OK), 6u);
    check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) == WIFI_BSS_OK &&
              info.unknown_ie_count == 1u,
          "unknown IE tolerated with count");

    /* vendor IE 221 (incl. a WPA1-shaped payload) is not unknown and never
     * an RSN */
    {
        static const uint8_t wpa1[] = { 0x00, 0x50, 0xf2, 0x01, 0x01, 0x00,
                                        0x00, 0x50, 0xf2, 0x02, 0x01, 0x00,
                                        0x00, 0x50, 0xf2, 0x02 };
        len = mk_beacon(buf, 8u, AP1, 0x0011, 100u, (struct ie[3]) {
            { 0, sizeof(SSID_OK), SSID_OK },
            { 3, 1, (const uint8_t[1]) { 6u } },
            { 221, sizeof(wpa1), wpa1 }
        }, 3);
        check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) == WIFI_BSS_OK,
              "WPA1 vendor IE tolerated");
        check(info.security == WIFI_BSS_SECURITY_OPEN &&
                  info.rsn_ie_len == 0u && !info.rsn_psk_ccmp_supported,
              "WPA1 vendor IE never classified as RSN");
        check(info.unknown_ie_count == 0u,
              "vendor IE id is recognized, not unknown");
    }
}

static void test_ssid_rules(void)
{
    uint8_t buf[512];
    size_t len;
    struct wifi_bss_info info;
    uint8_t ssid32[32];
    uint8_t ssid33[33];
    size_t i;

    for (i = 0; i < 32; ++i) {
        ssid32[i] = (uint8_t)(0x41u + i);
    }
    memcpy(ssid33, ssid32, 32);
    ssid33[32] = 0x61u;

    /* 32-byte SSID ok */
    len = mk_beacon(buf, 8u, AP1, 0x0001, 100u, (struct ie[2]) {
        { 0, 32, ssid32 },
        { 3, 1, (const uint8_t[1]) { 6u } }
    }, 2);
    check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) == WIFI_BSS_OK &&
              info.ssid_len == 32u,
          "32-byte SSID accepted");

    /* 33-byte SSID IE ignored -> no SSID at all -> MISSING_SSID */
    len = mk_beacon(buf, 8u, AP1, 0x0001, 100u, (struct ie[2]) {
        { 0, 33, ssid33 },
        { 3, 1, (const uint8_t[1]) { 6u } }
    }, 2);
    check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) ==
              WIFI_BSS_ERR_MISSING_SSID,
          "33-byte SSID IE ignored, missing SSID reported");

    /* no SSID IE at all */
    len = mk_beacon(buf, 8u, AP1, 0x0001, 100u, (struct ie[1]) {
        { 3, 1, (const uint8_t[1]) { 6u } }
    }, 1);
    check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) ==
              WIFI_BSS_ERR_MISSING_SSID,
          "beacon without SSID IE rejected");

    /* duplicate SSID: first wins */
    len = mk_beacon(buf, 8u, AP1, 0x0001, 100u, (struct ie[3]) {
        { 0, 4, (const uint8_t[4]) { 'f', 'i', 'r', 's' } },
        { 0, 4, (const uint8_t[4]) { 's', 'e', 'c', 'o' } },
        { 3, 1, (const uint8_t[1]) { 6u } }
    }, 3);
    check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) == WIFI_BSS_OK &&
              info.ssid_len == 4u && memcmp(info.ssid, "firs", 4) == 0,
          "duplicate SSID IE: first wins");

    /* hidden SSID (len 0) */
    len = mk_beacon(buf, 8u, AP1, 0x0001, 100u, (struct ie[2]) {
        { 0, 0, NULL },
        { 3, 1, (const uint8_t[1]) { 6u } }
    }, 2);
    check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) == WIFI_BSS_OK &&
              info.ssid_len == 0u && info.hidden,
          "len-0 SSID IE accepted as hidden");
}

static void test_channel_rules(void)
{
    uint8_t buf[512];
    size_t len;
    struct wifi_bss_info info;

    /* DS_PARAMS len 0 skipped -> fallback decides */
    len = mk_beacon(buf, 8u, AP1, 0x0001, 100u, (struct ie[2]) {
        { 0, 4, (const uint8_t[4]) { 't', 'e', 's', 't' } },
        { 3, 0, NULL }
    }, 2);
    check(wifi_bss_parse_bss(buf, len, 9u, 0, &info) == WIFI_BSS_OK &&
              info.channel == 9u,
          "empty DS_PARAMS skipped, fallback channel used");
    check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) == WIFI_BSS_ERR_CHANNEL,
          "no DS_PARAMS and no fallback -> CHANNEL error");
    check(wifi_bss_parse_bss(buf, len, 15u, 0, &info) == WIFI_BSS_ERR_CHANNEL,
          "fallback channel 15 out of range");

    /* DS bounds 1 and 14 */
    len = mk_beacon(buf, 8u, AP1, 0x0001, 100u, (struct ie[2]) {
        { 0, 4, (const uint8_t[4]) { 't', 'e', 's', 't' } },
        { 3, 1, (const uint8_t[1]) { 1u } }
    }, 2);
    check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) == WIFI_BSS_OK &&
              info.channel == 1u,
          "channel 1 accepted");
    buf[len - 1] = 14u;
    check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) == WIFI_BSS_OK &&
              info.channel == 14u,
          "channel 14 accepted");
    buf[len - 1] = 0u;
    check(wifi_bss_parse_bss(buf, len, 5u, 0, &info) == WIFI_BSS_ERR_CHANNEL,
          "DS channel 0 rejected even with fallback");
    buf[len - 1] = 15u;
    check(wifi_bss_parse_bss(buf, len, 5u, 0, &info) == WIFI_BSS_ERR_CHANNEL,
          "DS channel 15 rejected even with fallback");
}

static void test_rsn_rules(void)
{
    uint8_t buf[512];
    uint8_t body[40];
    size_t len;
    size_t bl;
    struct wifi_bss_info info;
    static const uint8_t tkip[4] = { 0x00, 0x0f, 0xac, 0x02 };
    static const uint8_t psk256[4] = { 0x00, 0x0f, 0xac, 0x06 };
    static const uint8_t sae[4] = { 0x00, 0x0f, 0xac, 0x08 };
    static const uint8_t dot1x[4] = { 0x00, 0x0f, 0xac, 0x01 };
    static const uint8_t wpa1_akm[4] = { 0x00, 0x50, 0xf2, 0x02 };
    static const uint8_t wpa1_oui[4] = { 0x00, 0x50, 0xf2, 0x01 };

#define MK_RSN(bd, bdl)                                                     \
    do {                                                                    \
        len = mk_beacon(buf, 8u, AP1, 0x0001, 100u, (struct ie[3]) {        \
            { 0, 4, (const uint8_t[4]) { 't', 'e', 's', 't' } },            \
            { 3, 1, (const uint8_t[1]) { 6u } },                            \
            { 48, (uint8_t)(bdl), bd }                                      \
        }, 3);                                                              \
    } while (0)

    /* version != 1: structurally fine, policy rejects */
    memcpy(body, RSN_DATA20, sizeof(RSN_DATA20));
    body[0] = 0x02;
    MK_RSN(body, sizeof(RSN_DATA20));
    check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) == WIFI_BSS_OK &&
              info.security == WIFI_BSS_SECURITY_RSN &&
              !info.rsn_psk_ccmp_supported,
          "RSN version 2 parsed but policy-rejected");

    /* group cipher TKIP: policy rejects */
    memcpy(body, RSN_DATA20, sizeof(RSN_DATA20));
    memcpy(body + 2, tkip, 4);
    MK_RSN(body, sizeof(RSN_DATA20));
    check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) == WIFI_BSS_OK &&
              !info.rsn_psk_ccmp_supported,
          "TKIP group cipher policy-rejected");

    /* pairwise without CCMP */
    memcpy(body, RSN_DATA20, sizeof(RSN_DATA20));
    memcpy(body + 8, dot1x, 4);
    MK_RSN(body, sizeof(RSN_DATA20));
    check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) == WIFI_BSS_OK &&
              !info.rsn_psk_ccmp_supported,
          "pairwise without CCMP policy-rejected");

    /* AKM only SAE / 802.1X / PSK-SHA256 / WPA1-shaped */
    memcpy(body, RSN_DATA20, sizeof(RSN_DATA20));
    memcpy(body + 14, sae, 4);
    MK_RSN(body, sizeof(RSN_DATA20));
    check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) == WIFI_BSS_OK &&
              !info.rsn_psk_ccmp_supported,
          "AKM SAE only policy-rejected");
    memcpy(body + 14, dot1x, 4);
    MK_RSN(body, sizeof(RSN_DATA20));
    check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) == WIFI_BSS_OK &&
              !info.rsn_psk_ccmp_supported,
          "AKM 802.1X only policy-rejected");
    memcpy(body + 14, psk256, 4);
    MK_RSN(body, sizeof(RSN_DATA20));
    check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) == WIFI_BSS_OK &&
              !info.rsn_psk_ccmp_supported,
          "AKM PSK-SHA256 only policy-rejected");
    memcpy(body + 14, wpa1_akm, 4);
    MK_RSN(body, sizeof(RSN_DATA20));
    check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) == WIFI_BSS_OK &&
              !info.rsn_psk_ccmp_supported,
          "WPA1-shaped AKM selector policy-rejected");

    /* WPA1 OUI as group cipher */
    memcpy(body, RSN_DATA20, sizeof(RSN_DATA20));
    memcpy(body + 2, wpa1_oui, 4);
    MK_RSN(body, sizeof(RSN_DATA20));
    check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) == WIFI_BSS_OK &&
              !info.rsn_psk_ccmp_supported,
          "WPA1 OUI group cipher policy-rejected");

    /* pairwise count overruns the body */
    memcpy(body, RSN_DATA20, sizeof(RSN_DATA20));
    body[6] = 0x02;
    MK_RSN(body, sizeof(RSN_DATA20));
    check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) == WIFI_BSS_ERR_RSN,
          "pairwise count overflow rejected");

    /* akm count overruns the body */
    memcpy(body, RSN_DATA20, sizeof(RSN_DATA20));
    body[12] = 0x02;
    MK_RSN(body, sizeof(RSN_DATA20));
    check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) == WIFI_BSS_ERR_RSN,
          "akm count overflow rejected");

    /* trailing garbage: 21-byte body with 1 byte after capabilities */
    memcpy(body, RSN_DATA20, sizeof(RSN_DATA20));
    bl = sizeof(RSN_DATA20);
    body[bl++] = 0x77;
    MK_RSN(body, bl);
    check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) == WIFI_BSS_ERR_RSN,
          "RSN body trailing garbage rejected");

    /* RSN body shorter than the version field */
    body[0] = 0x01;
    MK_RSN(body, 1u);
    check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) == WIFI_BSS_ERR_RSN,
          "1-byte RSN body rejected");

    /* body cut right after the group cipher */
    memcpy(body, RSN_DATA20, 6u);
    MK_RSN(body, 6u);
    check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) == WIFI_BSS_ERR_RSN,
          "truncated RSN body rejected");

    /* duplicate RSN IE: identical content ignored, different content fatal */
    len = mk_beacon(buf, 8u, AP1, 0x0001, 100u, (struct ie[4]) {
        { 0, 4, (const uint8_t[4]) { 't', 'e', 's', 't' } },
        { 3, 1, (const uint8_t[1]) { 6u } },
        { 48, sizeof(RSN_DATA20), RSN_DATA20 },
        { 48, sizeof(RSN_DATA20), RSN_DATA20 }
    }, 4);
    check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) == WIFI_BSS_OK &&
              info.rsn_psk_ccmp_supported,
          "identical duplicate RSN IE ignored");
    len = mk_beacon(buf, 8u, AP1, 0x0001, 100u, (struct ie[4]) {
        { 0, 4, (const uint8_t[4]) { 't', 'e', 's', 't' } },
        { 3, 1, (const uint8_t[1]) { 6u } },
        { 48, sizeof(RSN_DATA20), RSN_DATA20 },
        { 48, sizeof(RSN_DATA18), RSN_DATA18 }
    }, 4);
    check(wifi_bss_parse_bss(buf, len, 0u, 0, &info) == WIFI_BSS_ERR_PARSE,
          "different duplicate RSN IE is fatal");

#undef MK_RSN
}

static void test_auth_assoc_parse(void)
{
    uint8_t buf[128];
    size_t len;
    struct wifi_bss_auth_resp auth;
    struct wifi_bss_assoc_resp assoc;

    len = mk_auth_resp(buf, AP1, STA_MAC, 0u, 2u, 0u);
    check(wifi_bss_parse_auth_resp(buf, len, &auth) == WIFI_BSS_OK,
          "auth resp parses");
    check(auth.auth_alg == 0u && auth.auth_transaction == 2u &&
              auth.status_code == 0u,
          "auth resp fields extracted");

    /* trailing bytes after the fixed body are allowed */
    check(wifi_bss_parse_auth_resp(buf, len + 5u, &auth) == WIFI_BSS_OK,
          "auth resp trailing bytes allowed");

    len = mk_auth_resp(buf, AP1, STA_MAC, 0u, 2u, 16u);
    check(wifi_bss_parse_auth_resp(buf, len, &auth) == WIFI_BSS_OK &&
              auth.status_code == 16u,
          "auth timeout status parsed");
    check(wifi_bss_parse_auth_resp(buf, 29u, &auth) == WIFI_BSS_ERR_FRAME,
          "29-byte auth frame too short");
    buf[0] = 0x10; /* assoc resp subtype */
    check(wifi_bss_parse_auth_resp(buf, len, &auth) == WIFI_BSS_ERR_FRAME,
          "wrong auth subtype rejected");
    buf[0] = 0xb3; /* version 3 */
    check(wifi_bss_parse_auth_resp(buf, len, &auth) == WIFI_BSS_ERR_FRAME,
          "auth FC version rejected");
    buf[0] = 0x00;
    check(wifi_bss_parse_auth_resp(NULL, 30u, &auth) == WIFI_BSS_ERR_ARGUMENT,
          "auth NULL frame rejected");
    check(wifi_bss_parse_auth_resp(buf, 30u, NULL) == WIFI_BSS_ERR_ARGUMENT,
          "auth NULL out rejected");

    len = mk_assoc_resp(buf, AP1, STA_MAC, 0x0001u, 0u, 2007u);
    check(wifi_bss_parse_assoc_resp(buf, len, &assoc) == WIFI_BSS_OK &&
              assoc.status_code == 0u && assoc.aid == 2007u &&
              assoc.capab_info == 0x0001u,
          "assoc resp parses");
    len = mk_assoc_resp(buf, AP1, STA_MAC, 0x0001u, 18u, 5u);
    check(wifi_bss_parse_assoc_resp(buf, len, &assoc) == WIFI_BSS_OK &&
              assoc.status_code == 18u && assoc.aid == 5u,
          "assoc resp status/aid extracted");
    check(wifi_bss_parse_assoc_resp(buf, 29u, &assoc) == WIFI_BSS_ERR_FRAME,
          "29-byte assoc frame too short");
    buf[0] = 0x80; /* beacon subtype */
    check(wifi_bss_parse_assoc_resp(buf, len, &assoc) == WIFI_BSS_ERR_FRAME,
          "wrong assoc resp subtype rejected");
    check(wifi_bss_parse_assoc_resp(NULL, 30u, &assoc) ==
              WIFI_BSS_ERR_ARGUMENT,
          "assoc NULL frame rejected");
}

/* ------------------------------------------------------------------ */
/* Builder tests                                                       */
/* ------------------------------------------------------------------ */

static void test_build_auth(void)
{
    uint8_t out[WIFI_BSS_AUTH_FRAME_LEN];

    check(wifi_bss_build_auth_req(out, AP1, STA_MAC, AP1, 0x1234u) ==
              WIFI_BSS_OK,
          "auth request builds");
    check(out[0] == 0xb0 && out[1] == 0x00, "auth FC = 0x00B0 LE16");
    check(out[2] == 0 && out[3] == 0, "auth duration 0");
    check(memcmp(out + 4, AP1, 6) == 0, "auth da = bssid");
    check(memcmp(out + 10, STA_MAC, 6) == 0, "auth sa = sta mac");
    check(memcmp(out + 16, AP1, 6) == 0, "auth bssid field");
    check(out[22] == 0x34 && out[23] == 0x12, "auth seq_ctrl LE16");
    check(out[24] == 0 && out[25] == 0, "auth_alg 0");
    check(out[26] == 1 && out[27] == 0, "auth_transaction 1");
    check(out[28] == 0 && out[29] == 0, "auth status 0");
    check(wifi_bss_build_auth_req(NULL, AP1, STA_MAC, AP1, 0) ==
              WIFI_BSS_ERR_ARGUMENT,
          "auth build NULL out rejected");
}

static void test_build_assoc(void)
{
    uint8_t out[WIFI_BSS_MAX_FRAME_BUILD + 8u];
    size_t written = 99u;
    size_t expect;

    expect = 24u + 4u + 2u + sizeof(SSID_OK) + 2u + sizeof(RATES_BG) +
             2u + sizeof(RSN_DATA20);

    memset(out, 0xa5, sizeof(out));
    check(wifi_bss_build_assoc_req(out, sizeof(out), &written, AP1, STA_MAC,
                                   AP1, 0x4321u, 0x0501u, 1u, SSID_OK,
                                   sizeof(SSID_OK), RATES_BG,
                                   sizeof(RATES_BG), RSN_DATA20,
                                   sizeof(RSN_DATA20)) == WIFI_BSS_OK,
          "assoc request builds");
    check(written == expect, "assoc length exact");
    {
        size_t i;
        int intact = 1;
        for (i = expect; i < sizeof(out); ++i) {
            if (out[i] != 0xa5u) {
                intact = 0;
            }
        }
        check(intact, "assoc build wrote no byte beyond total");
    }
    check(out[0] == 0x00 && out[1] == 0x00, "assoc FC = 0x0000");
    check(out[2] == 0 && out[3] == 0, "assoc duration 0");
    check(memcmp(out + 4, AP1, 6) == 0, "assoc da = bssid");
    check(memcmp(out + 10, STA_MAC, 6) == 0, "assoc sa");
    check(memcmp(out + 16, AP1, 6) == 0, "assoc bssid");
    check(out[22] == 0x21 && out[23] == 0x43, "assoc seq_ctrl LE16");
    check(out[24] == 0x01 && out[25] == 0x05, "assoc capab LE16");
    check(out[26] == 1 && out[27] == 0, "assoc listen interval 1");
    check(out[28] == 0u && out[29] == sizeof(SSID_OK), "ssid IE header");
    check(memcmp(out + 30, SSID_OK, sizeof(SSID_OK)) == 0, "ssid IE bytes");
    check(out[30 + sizeof(SSID_OK)] == 1u &&
              out[31 + sizeof(SSID_OK)] == sizeof(RATES_BG),
          "rates IE header");
    check(out[32 + (size_t)sizeof(SSID_OK) + sizeof(RATES_BG)] == 48u &&
              out[33 + (size_t)sizeof(SSID_OK) + sizeof(RATES_BG)] ==
                  sizeof(RSN_DATA20),
          "rsn IE header");

    /* no RSN IE */
    check(wifi_bss_build_assoc_req(out, sizeof(out), &written, AP1, STA_MAC,
                                   AP1, 0u, 0x0001u, 1u, SSID_OK,
                                   sizeof(SSID_OK), RATES_BG,
                                   sizeof(RATES_BG), NULL, 0u) == WIFI_BSS_OK,
          "assoc request without RSN builds");
    check(written == expect - 2u - sizeof(RSN_DATA20),
          "assoc length without RSN exact");

    /* capacity canary: exactly one byte short must not write anything */
    memset(out, 0xa5, sizeof(out));
    written = 99u;
    check(wifi_bss_build_assoc_req(out, expect - 1u, &written, AP1, STA_MAC,
                                   AP1, 0u, 0x0001u, 1u, SSID_OK,
                                   sizeof(SSID_OK), RATES_BG,
                                   sizeof(RATES_BG), RSN_DATA20,
                                   sizeof(RSN_DATA20)) == WIFI_BSS_ERR_CAPACITY,
          "assoc capacity error reported");
    check(written == 99u, "capacity error leaves written untouched");
    {
        size_t i;
        int intact = 1;
        for (i = 0; i < sizeof(out); ++i) {
            if (out[i] != 0xa5u) {
                intact = 0;
            }
        }
        check(intact, "capacity error wrote no byte (canary intact)");
    }
    /* exact capacity succeeds */
    check(wifi_bss_build_assoc_req(out, expect, &written, AP1, STA_MAC,
                                   AP1, 0u, 0x0001u, 1u, SSID_OK,
                                   sizeof(SSID_OK), RATES_BG,
                                   sizeof(RATES_BG), RSN_DATA20,
                                   sizeof(RSN_DATA20)) == WIFI_BSS_OK &&
              written == expect,
          "exact capacity succeeds");

    /* argument validation */
    check(wifi_bss_build_assoc_req(out, sizeof(out), &written, AP1, STA_MAC,
                                   AP1, 0u, 1u, 1u, SSID_OK, 33u, RATES_BG, 8u,
                                   NULL, 0u) == WIFI_BSS_ERR_ARGUMENT,
          "ssid_len 33 rejected");
    check(wifi_bss_build_assoc_req(out, sizeof(out), &written, AP1, STA_MAC,
                                   AP1, 0u, 1u, 1u, NULL, 4u, RATES_BG, 8u,
                                   NULL, 0u) == WIFI_BSS_ERR_ARGUMENT,
          "NULL ssid with len>0 rejected");
    check(wifi_bss_build_assoc_req(out, sizeof(out), &written, AP1, STA_MAC,
                                   AP1, 0u, 1u, 1u, SSID_OK, 4u, NULL, 0u,
                                   NULL, 0u) == WIFI_BSS_ERR_ARGUMENT,
          "empty rates rejected");
    check(wifi_bss_build_assoc_req(out, sizeof(out), &written, AP1, STA_MAC,
                                   AP1, 0u, 1u, 1u, SSID_OK, 4u, RATES_BG, 256u,
                                   NULL, 0u) == WIFI_BSS_ERR_ARGUMENT,
          "rates_len 256 rejected");
    check(wifi_bss_build_assoc_req(out, sizeof(out), &written, AP1, STA_MAC,
                                   AP1, 0u, 1u, 1u, SSID_OK, 4u, RATES_BG, 8u,
                                   RSN_DATA20, 256u) == WIFI_BSS_ERR_ARGUMENT,
          "rsn_len 256 rejected");
    check(wifi_bss_build_assoc_req(out, sizeof(out), NULL, AP1, STA_MAC,
                                   AP1, 0u, 1u, 1u, SSID_OK, 4u, RATES_BG, 8u,
                                   NULL, 0u) == WIFI_BSS_ERR_ARGUMENT,
          "NULL written rejected");
}

/* ------------------------------------------------------------------ */
/* State machine tests                                                 */
/* ------------------------------------------------------------------ */

static struct wifi_bss_sm g_sm;

static void sm_init_default(int allow_open)
{
    struct wifi_bss_config cfg;

    memcpy(cfg.sta_mac, STA_MAC, 6);
    cfg.scan_timeout_ms = 1000u;
    cfg.auth_timeout_ms = 500u;
    cfg.assoc_timeout_ms = 500u;
    cfg.allow_open = allow_open != 0;
    check(wifi_bss_sm_init(&g_sm, &cfg) == WIFI_BSS_OK, "sm init");
    check(wifi_bss_set_target_ssid(&g_sm, SSID_OK, sizeof(SSID_OK)) ==
              WIFI_BSS_OK,
          "target ssid set");
}

static void drain_events(uint16_t *last_fail_status)
{
    struct wifi_bss_event ev;

    if (last_fail_status != NULL) {
        *last_fail_status = 0xdeadu;
    }
    while (wifi_bss_pop_event(&g_sm, &ev) == WIFI_BSS_OK) {
        if (ev.type == WIFI_BSS_EV_CONNECT_FAIL && last_fail_status != NULL) {
            *last_fail_status = ev.status_code;
        }
    }
}

static void test_sm_config(void)
{
    struct wifi_bss_config cfg;
    struct wifi_bss_sm sm;

    memcpy(cfg.sta_mac, STA_MAC, 6);
    cfg.scan_timeout_ms = 100u;
    cfg.auth_timeout_ms = 0u;
    cfg.assoc_timeout_ms = 100u;
    cfg.allow_open = false;
    check(wifi_bss_sm_init(&sm, &cfg) == WIFI_BSS_ERR_ARGUMENT,
          "zero auth timeout rejected");
    cfg.auth_timeout_ms = 100u;
    cfg.scan_timeout_ms = 0u;
    check(wifi_bss_sm_init(&sm, &cfg) == WIFI_BSS_ERR_ARGUMENT,
          "zero scan timeout rejected");
    cfg.scan_timeout_ms = 100u;
    cfg.assoc_timeout_ms = 0u;
    check(wifi_bss_sm_init(&sm, &cfg) == WIFI_BSS_ERR_ARGUMENT,
          "zero assoc timeout rejected");
    cfg.assoc_timeout_ms = 100u;
    check(wifi_bss_sm_init(&sm, &cfg) == WIFI_BSS_OK && sm.state ==
                                                            WIFI_BSS_STATE_IDLE,
          "valid config accepted");
    check(wifi_bss_sm_init(NULL, &cfg) == WIFI_BSS_ERR_ARGUMENT,
          "NULL sm rejected");
    check(wifi_bss_sm_init(&sm, NULL) == WIFI_BSS_ERR_ARGUMENT,
          "NULL cfg rejected");
    check(wifi_bss_set_target_ssid(&sm, SSID_OK, 33u) == WIFI_BSS_ERR_ARGUMENT,
          "target ssid 33 rejected");
}

static void test_sm_happy_path(void)
{
    uint8_t beacon[512];
    uint8_t frame[512];
    size_t blen;
    size_t alen;
    size_t rlen;
    size_t expect_assoc;
    struct wifi_bss_event ev;

    sm_init_default(0);

    check(wifi_bss_start_scan(&g_sm, 100u) == WIFI_BSS_OK,
          "start scan from IDLE");
    check(g_sm.state == WIFI_BSS_STATE_SCANNING, "state SCANNING");
    check(wifi_bss_pop_event(&g_sm, &ev) == WIFI_BSS_OK &&
              ev.type == WIFI_BSS_EV_START_SCAN,
          "START_SCAN event queued");
    check(wifi_bss_pop_event(&g_sm, &ev) == WIFI_BSS_ERR_EMPTY,
          "queue empty after drain");

    blen = mk_rsn_beacon(beacon, AP1, SSID_OK, sizeof(SSID_OK), 6u);
    check(wifi_bss_scan_result(&g_sm, 200u, beacon, blen, -40) == WIFI_BSS_OK,
          "scan result accepted");
    check(g_sm.candidate_count == 1u, "candidate stored");
    check(wifi_bss_scan_done(&g_sm, 300u) == WIFI_BSS_OK, "scan done");
    check(g_sm.state == WIFI_BSS_STATE_AUTH_SENT && g_sm.selected_valid &&
              g_sm.candidate_count == 0u,
          "AUTH_SENT with selected BSS");
    check(wifi_bss_pop_event(&g_sm, &ev) == WIFI_BSS_OK &&
              ev.type == WIFI_BSS_EV_SEND_AUTH && ev.frame_len == 30u,
          "SEND_AUTH event with 30B frame");
    check(ev.frame[0] == 0xb0 && ev.frame[1] == 0x00 &&
              memcmp(ev.frame + 4, AP1, 6) == 0 &&
              memcmp(ev.frame + 10, STA_MAC, 6) == 0 &&
              memcmp(ev.frame + 16, AP1, 6) == 0 && ev.frame[24] == 0u &&
              ev.frame[26] == 1u && ev.frame[28] == 0u,
          "auth frame bytes verified");

    alen = mk_auth_resp(frame, AP1, STA_MAC, 0u, 2u, 0u);
    check(wifi_bss_auth_resp(&g_sm, 400u, frame, alen) == WIFI_BSS_OK,
          "auth resp accepted");
    check(g_sm.state == WIFI_BSS_STATE_ASSOC_SENT, "state ASSOC_SENT");
    check(wifi_bss_pop_event(&g_sm, &ev) == WIFI_BSS_OK &&
              ev.type == WIFI_BSS_EV_SEND_ASSOC,
          "SEND_ASSOC event");
    expect_assoc = 24u + 4u + 2u + sizeof(SSID_OK) + 2u + sizeof(RATES_BG) +
                   2u + sizeof(RSN_DATA20);
    check((size_t)ev.frame_len == expect_assoc, "assoc frame length");
    check(ev.frame[0] == 0x00 && ev.frame[1] == 0x00 &&
              memcmp(ev.frame + 4, AP1, 6) == 0 &&
              memcmp(ev.frame + 30, SSID_OK, sizeof(SSID_OK)) == 0,
          "assoc frame bytes verified");
    check(ev.frame[24] == 0x31 && ev.frame[25] == 0x04,
          "assoc echoes BSS capab");
    check(ev.frame[26] == 1u && ev.frame[27] == 0u, "assoc listen interval 1");
    check(ev.frame[expect_assoc - 2u - sizeof(RSN_DATA20)] == 48u,
          "assoc carries RSN IE");

    rlen = mk_assoc_resp(frame, AP1, STA_MAC, 0x0001u, 0u, 1942u);
    check(wifi_bss_assoc_resp(&g_sm, 500u, frame, rlen) == WIFI_BSS_OK,
          "assoc resp accepted");
    check(g_sm.state == WIFI_BSS_STATE_ASSOCIATED, "state ASSOCIATED");
    check(wifi_bss_pop_event(&g_sm, &ev) == WIFI_BSS_OK &&
              ev.type == WIFI_BSS_EV_ASSOCIATED &&
              memcmp(ev.bssid, AP1, 6) == 0 && ev.channel == 6u &&
              ev.security == WIFI_BSS_SECURITY_RSN &&
              (size_t)ev.ssid_len == sizeof(SSID_OK),
          "ASSOCIATED event payload");

    check(wifi_bss_disconnect(&g_sm) == WIFI_BSS_OK, "disconnect");
    check(g_sm.state == WIFI_BSS_STATE_IDLE && !g_sm.selected_valid,
          "back to IDLE");
    check(wifi_bss_pop_event(&g_sm, &ev) == WIFI_BSS_OK &&
              ev.type == WIFI_BSS_EV_DISCONNECTED,
          "DISCONNECTED event");
    check(wifi_bss_pop_event(&g_sm, &ev) == WIFI_BSS_ERR_EMPTY,
          "queue drained");
}

static void test_sm_filtering(void)
{
    uint8_t beacon[512];
    uint8_t hidden[512];
    size_t blen;
    size_t hlen;

    /* wildcard target accepts any non-hidden SSID */
    sm_init_default(0);
    check(wifi_bss_set_target_ssid(&g_sm, NULL, 0u) == WIFI_BSS_OK,
          "wildcard target set");
    check(wifi_bss_start_scan(&g_sm, 10u) == WIFI_BSS_OK, "scan start");
    blen = mk_rsn_beacon(beacon, AP1, SSID_OK, sizeof(SSID_OK), 6u);
    check(wifi_bss_scan_result(&g_sm, 20u, beacon, blen, -40) == WIFI_BSS_OK &&
              g_sm.candidate_count == 1u,
          "wildcard target accepts non-hidden");

    /* wildcard target rejects hidden SSIDs */
    hlen = mk_beacon(hidden, 8u, AP2, 0x0501, 100u, (struct ie[4]) {
        { 0, 0, NULL },
        { 1, sizeof(RATES_BG), RATES_BG },
        { 3, 1, (const uint8_t[1]) { 6u } },
        { 48, sizeof(RSN_DATA20), RSN_DATA20 }
    }, 4);
    check(wifi_bss_scan_result(&g_sm, 30u, hidden, hlen, -30) == WIFI_BSS_OK &&
              g_sm.candidate_count == 1u,
          "hidden RSN BSS rejected by wildcard target");

    /* wrong SSID rejected; target match accepts */
    sm_init_default(0);
    check(wifi_bss_start_scan(&g_sm, 10u) == WIFI_BSS_OK, "scan start 2");
    static const uint8_t ssid_other[5] = { 'o', 't', 'h', 'e', 'r' };
    blen = mk_rsn_beacon(beacon, AP1, ssid_other, sizeof(ssid_other), 6u);
    check(wifi_bss_scan_result(&g_sm, 20u, beacon, blen, -40) == WIFI_BSS_OK &&
              g_sm.candidate_count == 0u,
          "SSID mismatch ignored");
    blen = mk_rsn_beacon(beacon, AP1, SSID_OK, sizeof(SSID_OK), 6u);
    check(wifi_bss_scan_result(&g_sm, 30u, beacon, blen, -40) == WIFI_BSS_OK &&
              g_sm.candidate_count == 1u,
          "SSID match accepted");

    /* RSN with failing policy is skipped */
    {
        uint8_t body[20];
        memcpy(body, RSN_DATA20, 20);
        body[0] = 0x02; /* version 2 */
        blen = mk_beacon(beacon, 8u, AP2, 0x0501, 100u, (struct ie[4]) {
            { 0, sizeof(SSID_OK), SSID_OK },
            { 1, sizeof(RATES_BG), RATES_BG },
            { 3, 1, (const uint8_t[1]) { 6u } },
            { 48, 20, body }
        }, 4);
        check(wifi_bss_scan_result(&g_sm, 40u, beacon, blen, -20) ==
                  WIFI_BSS_OK && g_sm.candidate_count == 1u,
              "RSN policy-failing BSS skipped");
    }

    /* open network rejected when allow_open false */
    blen = mk_open_beacon(beacon, AP3, SSID_OK, sizeof(SSID_OK), 11u, 0x0001);
    check(wifi_bss_scan_result(&g_sm, 50u, beacon, blen, -10) == WIFI_BSS_OK &&
              g_sm.candidate_count == 1u,
          "open BSS rejected without allow_open");

    /* open network accepted with allow_open, WEP never */
    sm_init_default(1);
    check(wifi_bss_start_scan(&g_sm, 10u) == WIFI_BSS_OK, "scan start 3");
    blen = mk_open_beacon(beacon, AP3, SSID_OK, sizeof(SSID_OK), 11u, 0x0001);
    check(wifi_bss_scan_result(&g_sm, 20u, beacon, blen, -10) == WIFI_BSS_OK &&
              g_sm.candidate_count == 1u,
          "open BSS accepted with allow_open");
    blen = mk_open_beacon(beacon, AP2, SSID_OK, sizeof(SSID_OK), 6u, 0x0011);
    check(wifi_bss_scan_result(&g_sm, 30u, beacon, blen, -5) == WIFI_BSS_OK &&
              g_sm.candidate_count == 1u,
          "WEP (PRIVACY without RSN) never accepted");

    /* malformed frames count as drops without interrupting the scan */
    sm_init_default(0);
    check(wifi_bss_start_scan(&g_sm, 10u) == WIFI_BSS_OK, "scan start 4");
    check(wifi_bss_scan_result(&g_sm, 20u, beacon, 35u, -40) == WIFI_BSS_OK,
          "malformed frame ignored");
    check(g_sm.dropped_frames == 1u && g_sm.state == WIFI_BSS_STATE_SCANNING,
          "drop counted, scan continues");
    check(wifi_bss_scan_result(&g_sm, 20u, NULL, 0u, -40) ==
              WIFI_BSS_ERR_ARGUMENT,
          "NULL frame to scan_result rejected");
    drain_events(NULL);
}

static int set_contains_ap3(void)
{
    size_t i;

    for (i = 0; i < g_sm.candidate_count; ++i) {
        if (memcmp(g_sm.candidates[i].bssid, AP3, 6) == 0) {
            return 1;
        }
    }
    return 0;
}

static void test_sm_candidates(void)
{
    uint8_t beacon[512];
    size_t blen;
    size_t i;
    struct wifi_bss_event ev;

    /* 17 distinct BSSes: the 17th only enters when strictly stronger */
    sm_init_default(0);
    check(wifi_bss_start_scan(&g_sm, 10u) == WIFI_BSS_OK, "scan start");
    for (i = 0; i < 17u; ++i) {
        uint8_t bssid[6];
        int8_t rssi = (int8_t)(-60 - (int)i);

        memcpy(bssid, AP1, 6);
        bssid[5] = (uint8_t)(0x10u + i);
        blen = mk_rsn_beacon(beacon, bssid, SSID_OK, sizeof(SSID_OK), 6u);
        check(wifi_bss_scan_result(&g_sm, 20u + (uint32_t)i, beacon, blen,
                                   rssi) == WIFI_BSS_OK,
              "candidate feed");
        if (i < 16u) {
            check(g_sm.candidate_count == i + 1u, "candidate added");
        } else {
            check(g_sm.candidate_count == 16u,
                  "set full: weaker candidate not added");
        }
    }
    /* same BSSID again replaces its entry */
    {
        uint8_t bssid[6];
        memcpy(bssid, AP1, 6);
        bssid[5] = 0x10u;
        blen = mk_rsn_beacon(beacon, bssid, SSID_OK, sizeof(SSID_OK), 6u);
        check(wifi_bss_scan_result(&g_sm, 100u, beacon, blen, -42) ==
                  WIFI_BSS_OK && g_sm.candidate_count == 16u &&
                  g_sm.candidates[0].rssi_dbm == -42,
              "repeated BSSID replaces entry");
    }
    /* strictly stronger candidate replaces the weakest (-76) */
    blen = mk_rsn_beacon(beacon, AP2, SSID_OK, sizeof(SSID_OK), 6u);
    check(wifi_bss_scan_result(&g_sm, 110u, beacon, blen, -30) ==
              WIFI_BSS_OK && g_sm.candidate_count == 16u,
          "stronger candidate replaces weakest");
    /* equal-strength candidate (== current minimum -74) does not replace */
    blen = mk_rsn_beacon(beacon, AP3, SSID_OK, sizeof(SSID_OK), 6u);
    check(wifi_bss_scan_result(&g_sm, 120u, beacon, blen, -74) == WIFI_BSS_OK &&
              g_sm.candidate_count == 16u && !set_contains_ap3(),
          "equal-RSSI candidate ignored");

    /* selection: max RSSI, tie -> smaller BSSID */
    sm_init_default(0);
    check(wifi_bss_start_scan(&g_sm, 10u) == WIFI_BSS_OK, "scan start tie");
    drain_events(NULL);
    blen = mk_rsn_beacon(beacon, AP2, SSID_OK, sizeof(SSID_OK), 6u);
    check(wifi_bss_scan_result(&g_sm, 20u, beacon, blen, -40) == WIFI_BSS_OK,
          "candidate AP2");
    blen = mk_rsn_beacon(beacon, AP1, SSID_OK, sizeof(SSID_OK), 6u);
    check(wifi_bss_scan_result(&g_sm, 30u, beacon, blen, -40) == WIFI_BSS_OK,
          "candidate AP1 same rssi");
    check(wifi_bss_scan_done(&g_sm, 40u) == WIFI_BSS_OK &&
              memcmp(g_sm.selected.bssid, AP1, 6) == 0,
          "RSSI tie selects smaller BSSID");
    check(wifi_bss_pop_event(&g_sm, &ev) == WIFI_BSS_OK &&
              ev.type == WIFI_BSS_EV_SEND_AUTH,
          "auth queued after selection");
    drain_events(NULL);

    /* strongest RSSI strictly wins over tie rule */
    sm_init_default(0);
    check(wifi_bss_start_scan(&g_sm, 10u) == WIFI_BSS_OK, "scan start str");
    drain_events(NULL);
    blen = mk_rsn_beacon(beacon, AP2, SSID_OK, sizeof(SSID_OK), 6u);
    check(wifi_bss_scan_result(&g_sm, 20u, beacon, blen, -30) == WIFI_BSS_OK,
          "candidate AP2 stronger");
    blen = mk_rsn_beacon(beacon, AP1, SSID_OK, sizeof(SSID_OK), 6u);
    check(wifi_bss_scan_result(&g_sm, 30u, beacon, blen, -40) == WIFI_BSS_OK,
          "candidate AP1 weaker");
    check(wifi_bss_scan_done(&g_sm, 40u) == WIFI_BSS_OK &&
              memcmp(g_sm.selected.bssid, AP2, 6) == 0,
          "stronger RSSI wins regardless of BSSID order");
    drain_events(NULL);

    /* no candidates -> FAILED NO_BSS; restart from FAILED works */
    sm_init_default(0);
    check(wifi_bss_start_scan(&g_sm, 10u) == WIFI_BSS_OK, "scan start empty");
    drain_events(NULL);
    check(wifi_bss_scan_done(&g_sm, 20u) == WIFI_BSS_OK &&
              g_sm.state == WIFI_BSS_STATE_FAILED,
          "empty scan -> FAILED");
    check(wifi_bss_pop_event(&g_sm, &ev) == WIFI_BSS_OK &&
              ev.type == WIFI_BSS_EV_CONNECT_FAIL &&
              ev.reason == WIFI_BSS_FAIL_NO_BSS,
          "CONNECT_FAIL(NO_BSS) queued");
    check(wifi_bss_pop_event(&g_sm, &ev) == WIFI_BSS_ERR_EMPTY, "drained");
    check(wifi_bss_start_scan(&g_sm, 30u) == WIFI_BSS_OK &&
              g_sm.state == WIFI_BSS_STATE_SCANNING &&
              g_sm.candidate_count == 0u && !g_sm.selected_valid,
          "start_scan from FAILED restarts");
    drain_events(NULL);
}

static void test_sm_auth_paths(void)
{
    uint8_t beacon[512];
    uint8_t frame[512];
    size_t blen;
    size_t alen;
    struct wifi_bss_event ev;

    sm_init_default(0);
    check(wifi_bss_start_scan(&g_sm, 10u) == WIFI_BSS_OK, "scan");
    blen = mk_rsn_beacon(beacon, AP1, SSID_OK, sizeof(SSID_OK), 6u);
    check(wifi_bss_scan_result(&g_sm, 20u, beacon, blen, -40) == WIFI_BSS_OK,
          "candidate");
    check(wifi_bss_scan_done(&g_sm, 30u) == WIFI_BSS_OK, "scan done");
    drain_events(NULL);

    /* BSSID mismatch ignored; DA mismatch ignored; malformed ignored */
    alen = mk_auth_resp(frame, AP2, STA_MAC, 0u, 2u, 0u);
    check(wifi_bss_auth_resp(&g_sm, 40u, frame, alen) == WIFI_BSS_OK,
          "bssid-mismatched auth resp processed");
    check(g_sm.state == WIFI_BSS_STATE_AUTH_SENT && g_sm.ignored_frames == 1u,
          "bssid mismatch counted, state unchanged");

    alen = mk_auth_resp(frame, AP1, AP2, 0u, 2u, 0u);
    check(wifi_bss_auth_resp(&g_sm, 50u, frame, alen) == WIFI_BSS_OK,
          "da-mismatched auth resp processed");
    check(g_sm.state == WIFI_BSS_STATE_AUTH_SENT && g_sm.ignored_frames == 2u,
          "da mismatch counted, state unchanged");

    alen = mk_auth_resp(frame, AP1, STA_MAC, 0u, 2u, 0u);
    check(wifi_bss_auth_resp(&g_sm, 60u, frame, 29u) == WIFI_BSS_OK &&
              g_sm.ignored_frames == 3u && g_sm.state == WIFI_BSS_STATE_AUTH_SENT,
          "malformed auth resp ignored");

    /* wrong subtype but right state -> ignored, not state change */
    frame[0] = 0x10;
    check(wifi_bss_auth_resp(&g_sm, 65u, frame, 30u) == WIFI_BSS_OK &&
              g_sm.ignored_frames == 4u && g_sm.state == WIFI_BSS_STATE_AUTH_SENT,
          "wrong-subtype auth resp ignored");
    alen = mk_auth_resp(frame, AP1, STA_MAC, 0u, 2u, 0u);

    /* correct auth resp completes */
    check(wifi_bss_auth_resp(&g_sm, 70u, frame, alen) == WIFI_BSS_OK &&
              g_sm.state == WIFI_BSS_STATE_ASSOC_SENT,
          "auth resp -> ASSOC_SENT");
    drain_events(NULL);
    check(wifi_bss_auth_resp(&g_sm, 80u, frame, alen) == WIFI_BSS_ERR_STATE &&
              g_sm.ignored_frames == 5u &&
              g_sm.state == WIFI_BSS_STATE_ASSOC_SENT,
          "late auth resp in ASSOC_SENT ignored");

    /* rejection statuses 1 / 16 / 18 */
    {
        static const uint16_t statuses[] = { 1u, 16u, 18u };
        size_t s;

        for (s = 0; s < sizeof(statuses) / sizeof(statuses[0]); ++s) {
            sm_init_default(0);
            check(wifi_bss_start_scan(&g_sm, 10u) == WIFI_BSS_OK, "scan r");
            check(wifi_bss_scan_result(&g_sm, 20u, beacon, blen, -40) ==
                      WIFI_BSS_OK,
                  "candidate r");
            check(wifi_bss_scan_done(&g_sm, 30u) == WIFI_BSS_OK, "done r");
            drain_events(NULL);
            alen = mk_auth_resp(frame, AP1, STA_MAC, 0u, 2u, statuses[s]);
            check(wifi_bss_auth_resp(&g_sm, 40u, frame, alen) == WIFI_BSS_OK &&
                      g_sm.state == WIFI_BSS_STATE_FAILED,
                  "auth rejection status -> FAILED");
            check(wifi_bss_pop_event(&g_sm, &ev) == WIFI_BSS_OK &&
                      ev.type == WIFI_BSS_EV_CONNECT_FAIL &&
                      ev.reason == WIFI_BSS_FAIL_AUTH_REJECTED &&
                      ev.status_code == statuses[s],
                  "AUTH_REJECTED carries the AP status");
            check(wifi_bss_pop_event(&g_sm, &ev) == WIFI_BSS_ERR_EMPTY,
                  "drained");
        }
    }

    /* wrong transaction / alg rejected */
    sm_init_default(0);
    check(wifi_bss_start_scan(&g_sm, 10u) == WIFI_BSS_OK, "scan 3");
    check(wifi_bss_scan_result(&g_sm, 20u, beacon, blen, -40) == WIFI_BSS_OK,
          "candidate 3");
    check(wifi_bss_scan_done(&g_sm, 30u) == WIFI_BSS_OK, "done 3");
    drain_events(NULL);
    alen = mk_auth_resp(frame, AP1, STA_MAC, 0u, 1u, 0u);
    check(wifi_bss_auth_resp(&g_sm, 40u, frame, alen) == WIFI_BSS_OK &&
              g_sm.state == WIFI_BSS_STATE_FAILED,
          "transaction 1 rejected");
    drain_events(NULL);
    sm_init_default(0);
    check(wifi_bss_start_scan(&g_sm, 10u) == WIFI_BSS_OK, "scan 4");
    check(wifi_bss_scan_result(&g_sm, 20u, beacon, blen, -40) == WIFI_BSS_OK,
          "candidate 4");
    check(wifi_bss_scan_done(&g_sm, 30u) == WIFI_BSS_OK, "done 4");
    drain_events(NULL);
    alen = mk_auth_resp(frame, AP1, STA_MAC, 1u, 2u, 0u);
    check(wifi_bss_auth_resp(&g_sm, 40u, frame, alen) == WIFI_BSS_OK &&
              g_sm.state == WIFI_BSS_STATE_FAILED,
          "shared-key alg rejected (policy: open only)");
    drain_events(NULL);
}

static void test_sm_assoc_paths(void)
{
    uint8_t beacon[512];
    uint8_t frame[512];
    size_t blen;
    size_t rlen;
    size_t a;
    struct wifi_bss_event ev;
    uint16_t status;

    /* aid bounds: 0 and 2008 fail, 1 / 2007 / 0xC001 (masked to 1) pass */
    {
        static const uint16_t aids[] = { 0u, 2008u, 1u, 2007u, 0xC001u };
        uint8_t abuf[512];

        for (a = 0; a < sizeof(aids) / sizeof(aids[0]); ++a) {
            uint16_t masked = (uint16_t)(aids[a] & 0x3fffu);
            int expect_ok = masked >= 1u && masked <= 2007u;

            sm_init_default(0);
            check(wifi_bss_start_scan(&g_sm, 10u) == WIFI_BSS_OK, "scan a");
            blen = mk_rsn_beacon(beacon, AP1, SSID_OK, sizeof(SSID_OK), 6u);
            check(wifi_bss_scan_result(&g_sm, 20u, beacon, blen, -40) ==
                      WIFI_BSS_OK,
                  "candidate a");
            check(wifi_bss_scan_done(&g_sm, 30u) == WIFI_BSS_OK, "done a");
            drain_events(NULL);
            rlen = mk_auth_resp(abuf, AP1, STA_MAC, 0u, 2u, 0u);
            check(wifi_bss_auth_resp(&g_sm, 40u, abuf, rlen) == WIFI_BSS_OK,
                  "auth ok a");
            drain_events(NULL);
            rlen = mk_assoc_resp(frame, AP1, STA_MAC, 0x0001u, 0u, aids[a]);
            check(wifi_bss_assoc_resp(&g_sm, 50u, frame, rlen) == WIFI_BSS_OK,
                  "assoc resp processed");
            if (expect_ok) {
                check(g_sm.state == WIFI_BSS_STATE_ASSOCIATED,
                      "valid aid associates");
            } else {
                check(g_sm.state == WIFI_BSS_STATE_FAILED,
                      "invalid aid fails");
                check(wifi_bss_pop_event(&g_sm, &ev) == WIFI_BSS_OK &&
                          ev.type == WIFI_BSS_EV_CONNECT_FAIL &&
                          ev.reason == WIFI_BSS_FAIL_ASSOC_REJECTED,
                      "ASSOC_REJECTED event");
            }
            drain_events(NULL);
        }
    }

    /* assoc status != 0 rejected */
    sm_init_default(0);
    check(wifi_bss_start_scan(&g_sm, 10u) == WIFI_BSS_OK, "scan b");
    blen = mk_rsn_beacon(beacon, AP1, SSID_OK, sizeof(SSID_OK), 6u);
    check(wifi_bss_scan_result(&g_sm, 20u, beacon, blen, -40) == WIFI_BSS_OK,
          "candidate b");
    check(wifi_bss_scan_done(&g_sm, 30u) == WIFI_BSS_OK, "done b");
    drain_events(NULL);
    rlen = mk_auth_resp(frame, AP1, STA_MAC, 0u, 2u, 0u);
    check(wifi_bss_auth_resp(&g_sm, 40u, frame, rlen) == WIFI_BSS_OK,
          "auth ok b");
    drain_events(NULL);
    rlen = mk_assoc_resp(frame, AP1, STA_MAC, 0x0001u, 12u, 5u);
    check(wifi_bss_assoc_resp(&g_sm, 50u, frame, rlen) == WIFI_BSS_OK &&
              g_sm.state == WIFI_BSS_STATE_FAILED,
          "assoc status 12 -> FAILED");
    check(wifi_bss_pop_event(&g_sm, &ev) == WIFI_BSS_OK && ev.status_code == 12u,
          "ASSOC_REJECTED carries status 12");
    drain_events(NULL);

    /* BSSID/DA mismatch and wrong-state handling */
    sm_init_default(0);
    check(wifi_bss_start_scan(&g_sm, 10u) == WIFI_BSS_OK, "scan c");
    blen = mk_rsn_beacon(beacon, AP1, SSID_OK, sizeof(SSID_OK), 6u);
    check(wifi_bss_scan_result(&g_sm, 20u, beacon, blen, -40) == WIFI_BSS_OK,
          "candidate c");
    check(wifi_bss_scan_done(&g_sm, 30u) == WIFI_BSS_OK, "done c");
    drain_events(NULL);
    rlen = mk_auth_resp(frame, AP1, STA_MAC, 0u, 2u, 0u);
    check(wifi_bss_auth_resp(&g_sm, 40u, frame, rlen) == WIFI_BSS_OK,
          "auth ok c");
    drain_events(NULL);
    rlen = mk_assoc_resp(frame, AP2, STA_MAC, 0x0001u, 0u, 5u);
    check(wifi_bss_assoc_resp(&g_sm, 50u, frame, rlen) == WIFI_BSS_OK &&
              g_sm.state == WIFI_BSS_STATE_ASSOC_SENT &&
              g_sm.ignored_frames == 1u,
          "assoc resp bssid mismatch ignored");
    rlen = mk_assoc_resp(frame, AP1, AP2, 0x0001u, 0u, 5u);
    check(wifi_bss_assoc_resp(&g_sm, 60u, frame, rlen) == WIFI_BSS_OK &&
              g_sm.state == WIFI_BSS_STATE_ASSOC_SENT &&
              g_sm.ignored_frames == 2u,
          "assoc resp da mismatch ignored");
    rlen = mk_assoc_resp(frame, AP1, STA_MAC, 0x0001u, 0u, 5u);
    check(wifi_bss_assoc_resp(&g_sm, 70u, frame, rlen) == WIFI_BSS_OK &&
              g_sm.state == WIFI_BSS_STATE_ASSOCIATED,
          "correct assoc resp completes");
    drain_events(NULL);
    check(wifi_bss_assoc_resp(&g_sm, 80u, frame, rlen) == WIFI_BSS_ERR_STATE &&
              g_sm.state == WIFI_BSS_STATE_ASSOCIATED &&
              g_sm.ignored_frames == 3u,
          "late assoc resp ignored");
    (void)status;
}

static void test_sm_timeouts(void)
{
    uint8_t beacon[512];
    uint8_t frame[512];
    size_t blen;
    struct wifi_bss_event ev;

    blen = mk_rsn_beacon(beacon, AP1, SSID_OK, sizeof(SSID_OK), 6u);

    /* scan timeout boundary: 999ms ok, 1000ms fires */
    sm_init_default(0);
    check(wifi_bss_start_scan(&g_sm, 0u) == WIFI_BSS_OK, "scan t0");
    drain_events(NULL);
    check(wifi_bss_tick(&g_sm, 999u) == WIFI_BSS_OK &&
              g_sm.state == WIFI_BSS_STATE_SCANNING,
          "scan timeout-1 not fired");
    check(wifi_bss_tick(&g_sm, 1000u) == WIFI_BSS_OK &&
              g_sm.state == WIFI_BSS_STATE_FAILED,
          "scan timeout exact fires");
    check(wifi_bss_pop_event(&g_sm, &ev) == WIFI_BSS_OK &&
              ev.type == WIFI_BSS_EV_CONNECT_FAIL &&
              ev.reason == WIFI_BSS_FAIL_TIMEOUT_SCAN,
          "TIMEOUT_SCAN event");
    check(wifi_bss_pop_event(&g_sm, &ev) == WIFI_BSS_ERR_EMPTY, "drained");

    /* entry-timeout rule: scan_result at the exact timeout refuses */
    sm_init_default(0);
    check(wifi_bss_start_scan(&g_sm, 0u) == WIFI_BSS_OK, "scan t1");
    drain_events(NULL);
    check(wifi_bss_scan_result(&g_sm, 1000u, beacon, blen, -40) ==
              WIFI_BSS_ERR_STATE,
          "scan_result at exact timeout refuses");
    check(g_sm.state == WIFI_BSS_STATE_FAILED,
          "timeout inside scan_result transitions FAILED");
    drain_events(NULL);

    /* auth timeout */
    sm_init_default(0);
    check(wifi_bss_start_scan(&g_sm, 0u) == WIFI_BSS_OK, "scan a");
    check(wifi_bss_scan_result(&g_sm, 10u, beacon, blen, -40) == WIFI_BSS_OK,
          "candidate a");
    check(wifi_bss_scan_done(&g_sm, 20u) == WIFI_BSS_OK, "done a");
    drain_events(NULL);
    check(wifi_bss_tick(&g_sm, 20u + 499u) == WIFI_BSS_OK &&
              g_sm.state == WIFI_BSS_STATE_AUTH_SENT,
          "auth timeout-1 not fired");
    check(wifi_bss_tick(&g_sm, 20u + 500u) == WIFI_BSS_OK &&
              g_sm.state == WIFI_BSS_STATE_FAILED,
          "auth timeout exact fires");
    check(wifi_bss_pop_event(&g_sm, &ev) == WIFI_BSS_OK &&
              ev.reason == WIFI_BSS_FAIL_TIMEOUT_AUTH,
          "TIMEOUT_AUTH event");
    check(wifi_bss_tick(&g_sm, 20u + 501u) == WIFI_BSS_OK &&
              g_sm.state == WIFI_BSS_STATE_FAILED,
          "tick in FAILED is a no-op");

    /* assoc timeout */
    sm_init_default(0);
    check(wifi_bss_start_scan(&g_sm, 0u) == WIFI_BSS_OK, "scan b");
    check(wifi_bss_scan_result(&g_sm, 10u, beacon, blen, -40) == WIFI_BSS_OK,
          "candidate b");
    check(wifi_bss_scan_done(&g_sm, 20u) == WIFI_BSS_OK, "done b");
    drain_events(NULL);
    memset(frame, 0, 30);
    frame[0] = 0xb0;
    memcpy(frame + 4, STA_MAC, 6);
    memcpy(frame + 10, AP1, 6);
    memcpy(frame + 16, AP1, 6);
    frame[26] = 2u; /* transaction 2, alg/status 0 */
    check(wifi_bss_auth_resp(&g_sm, 30u, frame, 30u) == WIFI_BSS_OK,
          "auth ok b");
    drain_events(NULL);
    check(wifi_bss_tick(&g_sm, 30u + 499u) == WIFI_BSS_OK &&
              g_sm.state == WIFI_BSS_STATE_ASSOC_SENT,
          "assoc timeout-1 not fired");
    check(wifi_bss_tick(&g_sm, 30u + 500u) == WIFI_BSS_OK &&
              g_sm.state == WIFI_BSS_STATE_FAILED,
          "assoc timeout exact fires");
    check(wifi_bss_pop_event(&g_sm, &ev) == WIFI_BSS_OK &&
              ev.reason == WIFI_BSS_FAIL_TIMEOUT_ASSOC,
          "TIMEOUT_ASSOC event");

    /* time regression */
    sm_init_default(0);
    check(wifi_bss_start_scan(&g_sm, 100u) == WIFI_BSS_OK, "scan c");
    drain_events(NULL);
    check(wifi_bss_tick(&g_sm, 99u) == WIFI_BSS_ERR_TIME &&
              g_sm.state == WIFI_BSS_STATE_SCANNING,
          "time regression rejected, state intact");
    check(wifi_bss_tick(&g_sm, 100u) == WIFI_BSS_OK, "same ms accepted");
    /* regression through a frame entry too */
    check(wifi_bss_scan_result(&g_sm, 50u, beacon, blen, -40) ==
              WIFI_BSS_ERR_TIME,
          "time regression via scan_result rejected");
}

static void test_sm_assoc_rates(void)
{
    uint8_t beacon[512];
    uint8_t frame[512];
    size_t blen;
    size_t flen;
    size_t expect;
    struct wifi_bss_event ev;

    /* BSS publishing only EXT_SUPP_RATES: assoc uses the ext rates */
    sm_init_default(0);
    check(wifi_bss_start_scan(&g_sm, 10u) == WIFI_BSS_OK, "scan ext");
    blen = mk_beacon(beacon, 8u, AP1, 0x0501, 100u, (struct ie[4]) {
        { 0, sizeof(SSID_OK), SSID_OK },
        { 3, 1, (const uint8_t[1]) { 6u } },
        { 48, sizeof(RSN_DATA20), RSN_DATA20 },
        { 50, 4, (const uint8_t[4]) { 0x0c, 0x12, 0x18, 0x24 } }
    }, 4);
    check(wifi_bss_scan_result(&g_sm, 20u, beacon, blen, -40) == WIFI_BSS_OK,
          "ext-only candidate");
    check(wifi_bss_scan_done(&g_sm, 30u) == WIFI_BSS_OK, "done ext");
    drain_events(NULL);
    memset(frame, 0, 30);
    frame[0] = 0xb0;
    memcpy(frame + 4, STA_MAC, 6);
    memcpy(frame + 10, AP1, 6);
    memcpy(frame + 16, AP1, 6);
    frame[26] = 2u;
    check(wifi_bss_auth_resp(&g_sm, 40u, frame, 30u) == WIFI_BSS_OK,
          "auth ok ext");
    check(wifi_bss_pop_event(&g_sm, &ev) == WIFI_BSS_OK &&
              ev.type == WIFI_BSS_EV_SEND_ASSOC,
          "assoc built from ext rates");
    expect = 24u + 4u + 2u + sizeof(SSID_OK) + 2u + 4u + 2u + sizeof(RSN_DATA20);
    check((size_t)ev.frame_len == expect, "ext-rate assoc length");
    check(ev.frame[30 + sizeof(SSID_OK)] == 1u &&
              ev.frame[31 + sizeof(SSID_OK)] == 4u,
          "rates IE carries ext rates bytes");
    drain_events(NULL);

    /* BSS without any rates: FAILED NO_RATES */
    sm_init_default(0);
    check(wifi_bss_start_scan(&g_sm, 10u) == WIFI_BSS_OK, "scan nr");
    blen = mk_beacon(beacon, 8u, AP1, 0x0501, 100u, (struct ie[3]) {
        { 0, sizeof(SSID_OK), SSID_OK },
        { 3, 1, (const uint8_t[1]) { 6u } },
        { 48, sizeof(RSN_DATA20), RSN_DATA20 }
    }, 3);
    check(wifi_bss_scan_result(&g_sm, 20u, beacon, blen, -40) == WIFI_BSS_OK,
          "rateless candidate");
    check(wifi_bss_scan_done(&g_sm, 30u) == WIFI_BSS_OK, "done nr");
    drain_events(NULL);
    check(wifi_bss_auth_resp(&g_sm, 40u, frame, 30u) == WIFI_BSS_OK &&
              g_sm.state == WIFI_BSS_STATE_FAILED,
          "no rates -> FAILED");
    check(wifi_bss_pop_event(&g_sm, &ev) == WIFI_BSS_OK &&
              ev.reason == WIFI_BSS_FAIL_NO_RATES,
          "NO_RATES event");
    flen = 0u;
    (void)flen;
}

static void test_sm_state_guards(void)
{
    uint8_t beacon[512];
    size_t blen;
    struct wifi_bss_event ev;

    sm_init_default(0);
    blen = mk_rsn_beacon(beacon, AP1, SSID_OK, sizeof(SSID_OK), 6u);

    check(wifi_bss_scan_result(&g_sm, 10u, beacon, blen, -40) ==
              WIFI_BSS_ERR_STATE,
          "scan_result in IDLE refused");
    check(wifi_bss_scan_done(&g_sm, 10u) == WIFI_BSS_ERR_STATE,
          "scan_done in IDLE refused");
    check(wifi_bss_start_scan(&g_sm, 10u) == WIFI_BSS_OK, "scan s1");
    check(wifi_bss_start_scan(&g_sm, 20u) == WIFI_BSS_ERR_STATE,
          "start_scan in SCANNING refused");
    check(wifi_bss_scan_result(&g_sm, 25u, beacon, blen, -40) == WIFI_BSS_OK,
          "candidate s1");
    check(wifi_bss_scan_done(&g_sm, 30u) == WIFI_BSS_OK, "done s1");
    drain_events(NULL);
    check(wifi_bss_start_scan(&g_sm, 40u) == WIFI_BSS_ERR_STATE,
          "start_scan in AUTH_SENT refused");
    check(wifi_bss_disconnect(&g_sm) == WIFI_BSS_OK &&
              g_sm.state == WIFI_BSS_STATE_IDLE,
          "disconnect from AUTH_SENT");
    drain_events(NULL);
    check(wifi_bss_disconnect(&g_sm) == WIFI_BSS_OK,
          "disconnect in IDLE no-op");
    check(wifi_bss_pop_event(&g_sm, &ev) == WIFI_BSS_ERR_EMPTY,
          "disconnect in IDLE queues nothing");
}

/* ------------------------------------------------------------------ */
/* Harness mode (driven by tests/test_wifi_bss.py)                     */
/* ------------------------------------------------------------------ */

#define HARNESS_BUF 4096

static int hex_nibble(int c)
{
    if (c >= '0' && c <= '9') {
        return c - '0';
    }
    if (c >= 'a' && c <= 'f') {
        return c - 'a' + 10;
    }
    if (c >= 'A' && c <= 'F') {
        return c - 'A' + 10;
    }
    return -1;
}

static int hex_decode(const char *s, uint8_t *out, size_t cap, size_t *len)
{
    size_t n = strlen(s);
    size_t i;

    if (n % 2 != 0u || n / 2u > cap) {
        return -1;
    }
    for (i = 0; i < n; i += 2u) {
        int hi = hex_nibble(s[i]);
        int lo = hex_nibble(s[i + 1u]);

        if (hi < 0 || lo < 0) {
            return -1;
        }
        out[i / 2u] = (uint8_t)((hi << 4) | lo);
    }
    *len = n / 2u;
    return 0;
}

static void print_hex(const uint8_t *p, size_t len)
{
    size_t i;

    if (len == 0u) {
        fputs("-", stdout);
        return;
    }
    for (i = 0; i < len; ++i) {
        printf("%02x", p[i]);
    }
}

static void harness_parse_bss(const char *chan_s, const char *rssi_s,
                              const char *hex)
{
    static uint8_t frame[HARNESS_BUF];
    size_t flen = 0u;
    struct wifi_bss_info info;
    enum wifi_bss_status rc;
    unsigned chan = 0u;
    int rssi = 0;

    if (hex_decode(hex, frame, sizeof(frame), &flen) != 0 ||
        sscanf(chan_s, "%u", &chan) != 1 || sscanf(rssi_s, "%d", &rssi) != 1) {
        printf("PB %d\n", (int)WIFI_BSS_ERR_ARGUMENT);
        return;
    }
    rc = wifi_bss_parse_bss(frame, flen, (uint8_t)chan, (int8_t)rssi, &info);
    if (rc != WIFI_BSS_OK) {
        printf("PB %d\n", (int)rc);
        return;
    }
    printf("PB 0 %u %u %u ", (unsigned)info.unknown_ie_count,
           info.hidden ? 1u : 0u, (unsigned)info.ssid_len);
    print_hex(info.ssid, info.ssid_len);
    printf(" %u %u %u %u %u %u %u %u %u ", (unsigned)info.channel,
           (unsigned)info.security, info.privacy ? 1u : 0u,
           info.rsn_psk_ccmp_supported ? 1u : 0u, (unsigned)info.beacon_int,
           (unsigned)info.capab_info, info.has_rsn_capab ? 1u : 0u,
           (unsigned)info.rsn_capab, (unsigned)info.rsn_ie_len);
    print_hex(info.rsn_ie_data, info.rsn_ie_len);
    printf(" %u ", (unsigned)info.supp_rates_len);
    print_hex(info.supp_rates, info.supp_rates_len);
    printf(" %u ", (unsigned)info.ext_supp_rates_len);
    print_hex(info.ext_supp_rates, info.ext_supp_rates_len);
    printf("\n");
}

static void harness_parse_auth(const char *hex)
{
    static uint8_t frame[HARNESS_BUF];
    size_t flen = 0u;
    struct wifi_bss_auth_resp out;
    enum wifi_bss_status rc;

    if (hex_decode(hex, frame, sizeof(frame), &flen) != 0) {
        printf("AR %d\n", (int)WIFI_BSS_ERR_ARGUMENT);
        return;
    }
    rc = wifi_bss_parse_auth_resp(frame, flen, &out);
    if (rc != WIFI_BSS_OK) {
        printf("AR %d\n", (int)rc);
    } else {
        printf("AR 0 %u %u %u\n", (unsigned)out.auth_alg,
               (unsigned)out.auth_transaction, (unsigned)out.status_code);
    }
}

static void harness_parse_assoc(const char *hex)
{
    static uint8_t frame[HARNESS_BUF];
    size_t flen = 0u;
    struct wifi_bss_assoc_resp out;
    enum wifi_bss_status rc;

    if (hex_decode(hex, frame, sizeof(frame), &flen) != 0) {
        printf("A2 %d\n", (int)WIFI_BSS_ERR_ARGUMENT);
        return;
    }
    rc = wifi_bss_parse_assoc_resp(frame, flen, &out);
    if (rc != WIFI_BSS_OK) {
        printf("A2 %d\n", (int)rc);
    } else {
        printf("A2 0 %u %u %u\n", (unsigned)out.capab_info,
               (unsigned)out.status_code, (unsigned)out.aid);
    }
}

static void harness_build_auth(const char *seq_s)
{
    uint8_t out[WIFI_BSS_AUTH_FRAME_LEN];
    unsigned seq = 0u;
    enum wifi_bss_status rc;

    if (sscanf(seq_s, "%u", &seq) != 1) {
        printf("BA %d -\n", (int)WIFI_BSS_ERR_ARGUMENT);
        return;
    }
    rc = wifi_bss_build_auth_req(out, AP1, STA_MAC, AP1, (uint16_t)seq);
    if (rc != WIFI_BSS_OK) {
        printf("BA %d -\n", (int)rc);
        return;
    }
    printf("BA 0 ");
    print_hex(out, WIFI_BSS_AUTH_FRAME_LEN);
    printf("\n");
}

static void harness_build_assoc(const char *capab_s, const char *listen_s,
                                const char *ssid_hex, const char *rates_hex,
                                const char *rsn_hex, const char *cap_s)
{
    static uint8_t ssid[WIFI_BSS_SSID_MAX_LEN];
    static uint8_t rates[WIFI_BSS_RSN_IE_DATA_MAX + 45u];
    static uint8_t rsn[WIFI_BSS_RSN_IE_DATA_MAX + 45u];
    static uint8_t out[WIFI_BSS_MAX_FRAME_BUILD];
    size_t ssid_len = 0u;
    size_t rates_len = 0u;
    size_t rsn_len = 0u;
    size_t written = 0u;
    unsigned capab = 0u;
    unsigned listen = 0u;
    unsigned cap = 0u;
    enum wifi_bss_status rc;

    /* '-' means an empty byte string in the line protocol */
    if (strcmp(ssid_hex, "-") == 0) {
        ssid_hex = "";
    }
    if (strcmp(rates_hex, "-") == 0) {
        rates_hex = "";
    }
    if (strcmp(rsn_hex, "-") == 0) {
        rsn_hex = "";
    }
    if (sscanf(capab_s, "%u", &capab) != 1 ||
        sscanf(listen_s, "%u", &listen) != 1 || sscanf(cap_s, "%u", &cap) != 1 ||
        hex_decode(ssid_hex, ssid, sizeof(ssid), &ssid_len) != 0 ||
        hex_decode(rates_hex, rates, sizeof(rates), &rates_len) != 0 ||
        hex_decode(rsn_hex, rsn, sizeof(rsn), &rsn_len) != 0) {
        printf("B2 %d - -\n", (int)WIFI_BSS_ERR_ARGUMENT);
        return;
    }
    rc = wifi_bss_build_assoc_req(out, cap, &written, AP1, STA_MAC, AP1,
                                  0x1234u, (uint16_t)capab, (uint16_t)listen,
                                  ssid, ssid_len, rates, rates_len,
                                  rsn_len > 0u ? rsn : NULL, rsn_len);
    if (rc != WIFI_BSS_OK) {
        printf("B2 %d - -\n", (int)rc);
        return;
    }
    printf("B2 0 %u ", (unsigned)written);
    print_hex(out, written);
    printf("\n");
}

static struct wifi_bss_sm g_hsm;
static int g_hsm_ready;

static void harness_sm_init(const char *scan_s, const char *auth_s,
                            const char *assoc_s, const char *open_s,
                            const char *target_hex)
{
    struct wifi_bss_config cfg;
    static uint8_t target[WIFI_BSS_SSID_MAX_LEN];
    size_t target_len = 0u;
    unsigned scan_to = 0u;
    unsigned auth_to = 0u;
    unsigned assoc_to = 0u;
    unsigned allow_open = 0u;
    enum wifi_bss_status rc;

    if (sscanf(scan_s, "%u", &scan_to) != 1 ||
        sscanf(auth_s, "%u", &auth_to) != 1 ||
        sscanf(assoc_s, "%u", &assoc_to) != 1 ||
        sscanf(open_s, "%u", &allow_open) != 1 ||
        hex_decode(target_hex, target, sizeof(target), &target_len) != 0) {
        printf("SM %d\n", (int)WIFI_BSS_ERR_ARGUMENT);
        return;
    }
    memcpy(cfg.sta_mac, STA_MAC, 6);
    cfg.scan_timeout_ms = scan_to;
    cfg.auth_timeout_ms = auth_to;
    cfg.assoc_timeout_ms = assoc_to;
    cfg.allow_open = allow_open != 0u;
    rc = wifi_bss_sm_init(&g_hsm, &cfg);
    if (rc == WIFI_BSS_OK) {
        g_hsm_ready = 1;
        rc = wifi_bss_set_target_ssid(&g_hsm, target, target_len);
    }
    printf("SM %d\n", (int)rc);
}

/* Returns 0 when the machine is not initialized (reply already printed). */
static int sm_guard(void)
{
    if (!g_hsm_ready) {
        printf("SM %d\n", (int)WIFI_BSS_ERR_ARGUMENT);
        return 0;
    }
    return 1;
}

static void harness_sm_start(const char *now_s)
{
    unsigned now = 0u;

    if (!sm_guard()) {
        return;
    }
    if (sscanf(now_s, "%u", &now) != 1) {
        printf("SM %d\n", (int)WIFI_BSS_ERR_ARGUMENT);
        return;
    }
    printf("SM %d\n", (int)wifi_bss_start_scan(&g_hsm, now));
}

static void harness_sm_scan_result(const char *now_s, const char *rssi_s,
                                   const char *hex)
{
    static uint8_t frame[HARNESS_BUF];
    size_t flen = 0u;
    unsigned now = 0u;
    int rssi = 0;

    if (!sm_guard()) {
        return;
    }
    if (sscanf(now_s, "%u", &now) != 1 || sscanf(rssi_s, "%d", &rssi) != 1 ||
        hex_decode(hex, frame, sizeof(frame), &flen) != 0) {
        printf("SM %d\n", (int)WIFI_BSS_ERR_ARGUMENT);
        return;
    }
    printf("SM %d\n",
           (int)wifi_bss_scan_result(&g_hsm, now, frame, flen, (int8_t)rssi));
}

static void harness_sm_scan_done(const char *now_s)
{
    unsigned now = 0u;

    if (!sm_guard()) {
        return;
    }
    if (sscanf(now_s, "%u", &now) != 1) {
        printf("SM %d\n", (int)WIFI_BSS_ERR_ARGUMENT);
        return;
    }
    printf("SM %d\n", (int)wifi_bss_scan_done(&g_hsm, now));
}

static void harness_sm_frame(const char *now_s, const char *hex, int is_auth)
{
    static uint8_t frame[HARNESS_BUF];
    size_t flen = 0u;
    unsigned now = 0u;

    if (!sm_guard()) {
        return;
    }
    if (sscanf(now_s, "%u", &now) != 1 ||
        hex_decode(hex, frame, sizeof(frame), &flen) != 0) {
        printf("SM %d\n", (int)WIFI_BSS_ERR_ARGUMENT);
        return;
    }
    if (is_auth) {
        printf("SM %d\n", (int)wifi_bss_auth_resp(&g_hsm, now, frame, flen));
    } else {
        printf("SM %d\n", (int)wifi_bss_assoc_resp(&g_hsm, now, frame, flen));
    }
}

static void harness_sm_tick(const char *now_s)
{
    unsigned now = 0u;

    if (!sm_guard()) {
        return;
    }
    if (sscanf(now_s, "%u", &now) != 1) {
        printf("SM %d\n", (int)WIFI_BSS_ERR_ARGUMENT);
        return;
    }
    printf("SM %d\n", (int)wifi_bss_tick(&g_hsm, now));
}

static void harness_sm_state(void)
{
    if (!sm_guard()) {
        return;
    }
    printf("SMST %d %u %u %u ", (int)g_hsm.state,
           (unsigned)g_hsm.dropped_frames, (unsigned)g_hsm.ignored_frames,
           g_hsm.selected_valid ? 1u : 0u);
    if (g_hsm.selected_valid) {
        print_hex(g_hsm.selected.bssid, WIFI_BSS_MAC_LEN);
        printf(" %u %u", (unsigned)g_hsm.selected.channel,
               (unsigned)g_hsm.selected.security);
    } else {
        fputs("- 0 0", stdout);
    }
    printf("\n");
}

static void sm_drain_and_print(void)
{
    struct wifi_bss_event ev;
    size_t n = 0u;

    fputs("SMPOP", stdout);
    while (wifi_bss_pop_event(&g_hsm, &ev) == WIFI_BSS_OK) {
        n++;
        printf(" %u:%u:%u:%u:", (unsigned)ev.type, (unsigned)ev.reason,
               (unsigned)ev.status_code, (unsigned)ev.frame_len);
        print_hex(ev.frame, ev.frame_len);
        printf(":");
        print_hex(ev.bssid, WIFI_BSS_MAC_LEN);
        printf(":%u:%u:", (unsigned)ev.channel, (unsigned)ev.security);
        print_hex(ev.ssid, ev.ssid_len);
        printf(":%u", (unsigned)ev.ssid_len);
    }
    if (n == 0u) {
        fputs(" 0", stdout);
    }
    printf("\n");
}

static void run_harness(void)
{
    char line[8192];

    while (fgets(line, sizeof(line), stdin) != NULL) {
        char a1[2048] = "";
        char a2[2048] = "";
        char a3[2048] = "";
        char a4[2048] = "";
        char a5[2048] = "";
        char a6[2048] = "";
        char cmd[32] = "";

        line[strcspn(line, "\r\n")] = '\0';
        if (line[0] == '\0') {
            continue;
        }
        if (sscanf(line, "%31s %2047s %2047s %2047s %2047s %2047s %2047s", cmd,
                   a1, a2, a3, a4, a5, a6) < 1) {
            continue;
        }
        if (strcmp(cmd, "PARSE") == 0) {
            harness_parse_bss(a1, a2, a3);
        } else if (strcmp(cmd, "AUTH") == 0) {
            harness_parse_auth(a1);
        } else if (strcmp(cmd, "ARESP") == 0) {
            harness_parse_assoc(a1);
        } else if (strcmp(cmd, "BAUTH") == 0) {
            harness_build_auth(a1);
        } else if (strcmp(cmd, "BASSOC") == 0) {
            harness_build_assoc(a1, a2, a3, a4, a5, a6);
        } else if (strcmp(cmd, "SMINIT") == 0) {
            harness_sm_init(a1, a2, a3, a4, a5);
        } else if (strcmp(cmd, "SMSTART") == 0) {
            harness_sm_start(a1);
        } else if (strcmp(cmd, "SMRESULT") == 0) {
            harness_sm_scan_result(a1, a2, a3);
        } else if (strcmp(cmd, "SMDONE") == 0) {
            harness_sm_scan_done(a1);
        } else if (strcmp(cmd, "SMAUTH") == 0) {
            harness_sm_frame(a1, a2, 1);
        } else if (strcmp(cmd, "SMARESP") == 0) {
            harness_sm_frame(a1, a2, 0);
        } else if (strcmp(cmd, "SMTICK") == 0) {
            harness_sm_tick(a1);
        } else if (strcmp(cmd, "SMDISC") == 0) {
            if (sm_guard()) {
                printf("SM %d\n", (int)wifi_bss_disconnect(&g_hsm));
            }
        } else if (strcmp(cmd, "SMSTATE") == 0) {
            harness_sm_state();
        } else if (strcmp(cmd, "SMPOP") == 0) {
            if (g_hsm_ready) {
                sm_drain_and_print();
            }
        } else {
            printf("ERR unknown command\n");
        }
        fflush(stdout);
    }
}

int main(int argc, char **argv)
{
    if (argc > 1 && strcmp(argv[1], "--harness") == 0) {
        run_harness();
        return 0;
    }

    test_parse_bss_basic();
    test_parse_bss_frame_errors();
    test_ie_walk();
    test_ssid_rules();
    test_channel_rules();
    test_rsn_rules();
    test_auth_assoc_parse();
    test_build_auth();
    test_build_assoc();
    test_sm_config();
    test_sm_happy_path();
    test_sm_filtering();
    test_sm_candidates();
    test_sm_auth_paths();
    test_sm_assoc_paths();
    test_sm_timeouts();
    test_sm_assoc_rates();
    test_sm_state_guards();

    if (g_failures == 0) {
        printf("WIFI-BSS-TEST-OK\n");
        return 0;
    }
    printf("WIFI-BSS-TEST-FAILURES %d\n", g_failures);
    return 1;
}
