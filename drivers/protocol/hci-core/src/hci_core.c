/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable HCI/H4 framing codec core implementation for the bluetooth
 * subsystem (T-M3-02). Protocol facts, wire-format field widths and the
 * IBS semantics are documented in include/hci_core.h; this translation
 * unit uses no MMIO, locks, allocation, recursion or libc calls.
 */
#include "hci_core.h"

static bool is_ibs_byte(uint8_t b)
{
    return b == HCI_H4_IBS_WAKE_ACK || b == HCI_H4_IBS_WAKE_IND ||
           b == HCI_H4_IBS_SLEEP_IND;
}

static size_t header_len_for(uint8_t type)
{
    switch (type) {
    case HCI_H4_CMD:
        return 3u;
    case HCI_H4_ACL:
        return 4u;
    case HCI_H4_SCO:
        return 3u;
    case HCI_H4_EVT:
        return 2u;
    default:
        return 0u;
    }
}

static size_t payload_len_of(const struct hci_h4_decoder *dec)
{
    switch (dec->type) {
    case HCI_H4_CMD:
        return (size_t)dec->buf[2];
    case HCI_H4_ACL:
        return (size_t)dec->buf[2] | ((size_t)dec->buf[3] << 8);
    case HCI_H4_SCO:
        return (size_t)dec->buf[2];
    case HCI_H4_EVT:
        return (size_t)dec->buf[1];
    default:
        return 0u;
    }
}

int hci_h4_encode_cmd(uint8_t *out, size_t out_cap, uint16_t opcode,
                      const uint8_t *params, size_t param_len, size_t *out_len)
{
    if (out == NULL || out_len == NULL) {
        return HCI_H4_ERR_INVALID_ARG;
    }
    if (param_len > 255u) {
        return HCI_H4_ERR_INVALID_PARAM;
    }
    if (param_len > 0u && params == NULL) {
        return HCI_H4_ERR_INVALID_ARG;
    }
    if (out_cap < 4u + param_len) {
        return HCI_H4_ERR_BUFFER_TOO_SMALL;
    }
    out[0] = HCI_H4_CMD;
    out[1] = (uint8_t)(opcode & 0xffu);
    out[2] = (uint8_t)((opcode >> 8) & 0xffu);
    out[3] = (uint8_t)param_len;
    for (size_t i = 0u; i < param_len; ++i) {
        out[4u + i] = params[i];
    }
    *out_len = 4u + param_len;
    return HCI_H4_OK;
}

int hci_h4_encode_acl(uint8_t *out, size_t out_cap, uint16_t handle,
                      unsigned pb_flag, unsigned bc_flag, const uint8_t *data,
                      size_t data_len, size_t *out_len)
{
    if (out == NULL || out_len == NULL) {
        return HCI_H4_ERR_INVALID_ARG;
    }
    if (handle > 0x0fffu) {
        return HCI_H4_ERR_INVALID_PARAM;
    }
    if (pb_flag > 3u || bc_flag > 3u) {
        return HCI_H4_ERR_INVALID_PARAM;
    }
    if (data_len > 0xffffu) {
        return HCI_H4_ERR_INVALID_PARAM;
    }
    if (data_len > 0u && data == NULL) {
        return HCI_H4_ERR_INVALID_ARG;
    }
    if (out_cap < 5u + data_len) {
        return HCI_H4_ERR_BUFFER_TOO_SMALL;
    }
    const uint16_t h16 = (uint16_t)(handle |
                                    (uint16_t)((pb_flag & 3u) << 12) |
                                    (uint16_t)((bc_flag & 3u) << 14));
    out[0] = HCI_H4_ACL;
    out[1] = (uint8_t)(h16 & 0xffu);
    out[2] = (uint8_t)((h16 >> 8) & 0xffu);
    out[3] = (uint8_t)(data_len & 0xffu);
    out[4] = (uint8_t)((data_len >> 8) & 0xffu);
    for (size_t i = 0u; i < data_len; ++i) {
        out[5u + i] = data[i];
    }
    *out_len = 5u + data_len;
    return HCI_H4_OK;
}

int hci_h4_parse_event(const uint8_t *buf, size_t len, uint8_t *event_code,
                       const uint8_t **params, size_t *param_len)
{
    if (buf == NULL || event_code == NULL || params == NULL ||
        param_len == NULL) {
        return HCI_H4_ERR_INVALID_ARG;
    }
    if (len < 2u) {
        return HCI_H4_ERR_TRUNCATED;
    }
    if (len != (size_t)buf[1] + 2u) {
        return HCI_H4_ERR_TRUNCATED;
    }
    *event_code = buf[0];
    *params = buf + 2;
    *param_len = len - 2u;
    return HCI_H4_OK;
}

int hci_h4_parse_cmd_complete(const uint8_t *params, size_t param_len,
                              uint8_t *num_packets, uint16_t *opcode)
{
    if (params == NULL || num_packets == NULL || opcode == NULL) {
        return HCI_H4_ERR_INVALID_ARG;
    }
    if (param_len < 3u) {
        return HCI_H4_ERR_TRUNCATED;
    }
    *num_packets = params[0];
    *opcode = (uint16_t)((uint16_t)params[1] | ((uint16_t)params[2] << 8));
    return HCI_H4_OK;
}

int hci_h4_parse_acl(const uint8_t *buf, size_t len, uint16_t *handle,
                     unsigned *pb_flag, unsigned *bc_flag, const uint8_t **data,
                     size_t *data_len)
{
    if (buf == NULL || handle == NULL || pb_flag == NULL || bc_flag == NULL ||
        data == NULL || data_len == NULL) {
        return HCI_H4_ERR_INVALID_ARG;
    }
    if (len < 4u) {
        return HCI_H4_ERR_TRUNCATED;
    }
    const size_t dlen = (size_t)buf[2] | ((size_t)buf[3] << 8);
    if (len != dlen + 4u) {
        return HCI_H4_ERR_TRUNCATED;
    }
    const uint16_t h16 =
        (uint16_t)((uint16_t)buf[0] | ((uint16_t)buf[1] << 8));
    *handle = (uint16_t)(h16 & 0x0fffu);
    *pb_flag = (h16 >> 12) & 3u;
    *bc_flag = (h16 >> 14) & 3u;
    *data = buf + 4;
    *data_len = dlen;
    return HCI_H4_OK;
}

void hci_h4_decoder_init(struct hci_h4_decoder *dec, int ibs_mode)
{
    if (dec == NULL) {
        return;
    }
    dec->have = 0u;
    dec->need = 0u;
    dec->header_len = 0u;
    dec->type = 0u;
    dec->in_skip = false;
    dec->ibs_enabled = (ibs_mode == HCI_H4_IBS_ENABLED);
    dec->frames_ok = 0u;
    dec->ibs_count = 0u;
    dec->resync_bytes = 0u;
    dec->oversized_dropped = 0u;
}

void hci_h4_decoder_feed(struct hci_h4_decoder *dec, const uint8_t *in,
                         size_t n,
                         void (*sink)(void *ctx, uint8_t type,
                                      const uint8_t *body, size_t len),
                         void *ctx)
{
    if (dec == NULL || in == NULL) {
        return;
    }
    for (size_t i = 0u; i < n; ++i) {
        const uint8_t b = in[i];
        if (dec->type == 0u) {
            if (dec->ibs_enabled && is_ibs_byte(b)) {
                dec->ibs_count++;
                if (sink != NULL) {
                    sink(ctx, b, NULL, 0u);
                }
                continue;
            }
            const size_t header = header_len_for(b);
            if (header == 0u) {
                dec->resync_bytes++;
                continue;
            }
            dec->type = b;
            dec->header_len = header;
            dec->need = header;
            dec->have = 0u;
            dec->in_skip = false;
            continue;
        }
        if (!dec->in_skip) {
            if (dec->have < sizeof(dec->buf)) {
                dec->buf[dec->have] = b;
            } else {
                /* Unreachable while need <= sizeof(buf); degrade safely. */
                dec->in_skip = true;
            }
        }
        dec->have++;
        if (dec->have < dec->need) {
            continue;
        }
        if (dec->need == dec->header_len) {
            const size_t payload = payload_len_of(dec);
            dec->need = dec->header_len + payload;
            if (dec->need > sizeof(dec->buf)) {
                dec->in_skip = true;
                dec->oversized_dropped++;
            }
            if (payload != 0u) {
                continue;
            }
        }
        if (!dec->in_skip) {
            dec->frames_ok++;
            if (sink != NULL) {
                sink(ctx, dec->type, dec->buf, dec->have);
            }
        }
        dec->type = 0u;
    }
}

bool hci_h4_decoder_idle(const struct hci_h4_decoder *dec)
{
    return dec != NULL && dec->type == 0u;
}
