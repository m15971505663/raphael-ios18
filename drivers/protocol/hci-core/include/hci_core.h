/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable HCI/H4 framing codec core for the raphael-ios18 bluetooth
 * subsystem (T-M3-02).
 *
 * Pure C11, freestanding: no allocation, no recursion, no libc calls, fixed
 * bounded buffers. The UART glue (GENI SE driver, later task) moves bytes;
 * this module owns the wire protocol only.
 *
 * Wire protocol facts for raphael (WCN3990), from
 * kernel/bsd/dev/hakios.raphael-bt.c lines 127-144 of the hackios-raphael
 * reference: the raphael Bluetooth UART carries plain H4 (Bluetooth Core
 * Specification Vol 4 Part A) - a one-byte packet indicator 0x01 command,
 * 0x02 ACL, 0x03 SCO, 0x04 event - followed by the HCI header and payload.
 * It is NOT BCSP; no CRC or slip escaping is implemented here.
 *
 * In addition, Qualcomm controllers (Linux hci_qca.c protocol, read as the
 * specification) may emit single-byte in-band sleep (IBS) control bytes
 * between packets: 0xfc WAKE_ACK, 0xfd WAKE_IND, 0xfe SLEEP_IND. They are
 * not H4 indicators. When IBS handling is enabled, the decoder reports them
 * through the sink as standalone one-byte messages whenever it is idle; in
 * mid-packet position they are ordinary payload bytes. IBS handling is
 * selected explicitly at decoder init (HCI_H4_IBS_ENABLED / HCI_H4_IBS_DISABLED).
 *
 * ISO (0x05) is deliberately unsupported: this device has no Bluetooth LE
 * audio path, and an unsupported indicator byte is discarded and counted as
 * a resynchronisation byte (see hci_h4_decoder_feed).
 *
 * Sources (idea-level reference only, independently reimplemented):
 *   - Linux drivers/bluetooth/hci_qca.c (IBS single-byte semantics),
 *     mainline commit adc218676eef25575469234709c2d87185ca223a pinned in
 *     pins/linux-reference.toml;
 *   - hackios-raphael kernel/bsd/dev/hakios.raphael-bt.c:127-144
 *     (raphael H4 line discipline and QCA vendor event 0xff after firmware
 *     download, vendor opcodes with OGF 0x3f).
 */
#ifndef RAPHAEL_HCI_CORE_H
#define RAPHAEL_HCI_CORE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* H4 packet indicator bytes (Bluetooth Core Spec Vol 4 Part A). */
#define HCI_H4_CMD 0x01u
#define HCI_H4_ACL 0x02u
#define HCI_H4_SCO 0x03u
#define HCI_H4_EVT 0x04u

/* Qualcomm in-band sleep (IBS) single-byte control messages. */
#define HCI_H4_IBS_WAKE_ACK 0xfcu
#define HCI_H4_IBS_WAKE_IND 0xfdu
#define HCI_H4_IBS_SLEEP_IND 0xfeu

/* Frequently used HCI event codes. */
#define HCI_H4_EVT_COMMAND_COMPLETE 0x0eu
#define HCI_H4_EVT_COMMAND_STATUS 0x0fu
#define HCI_H4_EVT_VENDOR 0xffu

/*
 * Decoder packet body capacity: 4104 = 4-byte ACL header + 4100 payload
 * bytes. Packets whose declared payload would push the body beyond this
 * bound are skipped whole (header consumed, payload discarded, decoder
 * returns to idle) instead of being buffered or truncated; see
 * hci_h4_decoder_feed. ACL host-test frames stay <= 1024 payload bytes.
 */
#define HCI_H4_MAX_PACKET_BODY 4104u

/* Status codes shared by every entry point. */
enum hci_h4_status {
    HCI_H4_OK = 0,
    HCI_H4_ERR_INVALID_ARG,    /* NULL out/input where a buffer is required */
    HCI_H4_ERR_TRUNCATED,      /* declared length != actual byte count */
    HCI_H4_ERR_BUFFER_TOO_SMALL, /* output capacity insufficient */
    HCI_H4_ERR_UNSUPPORTED_TYPE, /* event/parser input is not of that kind */
    HCI_H4_ERR_INVALID_PARAM   /* value outside its wire-format field width */
};

/*
 * Encode one H4 command packet into out: [0x01][opcode LE16][plen][params].
 * param_len must be <= 255 (uint8 field width) and opcode is full-range
 * uint16. Requires out_cap >= 4 + param_len. params must be non-NULL when
 * param_len > 0. On success writes *out_len = 4 + param_len; on any error
 * the output buffer is left completely untouched (all arguments are
 * validated before the first store).
 */
int hci_h4_encode_cmd(uint8_t *out, size_t out_cap, uint16_t opcode,
                      const uint8_t *params, size_t param_len,
                      size_t *out_len);

/*
 * Encode one H4 ACL packet into out: [0x02][h16 LE16][dlen LE16][data].
 * h16 = (handle & 0x0fff) | (pb_flag << 12) | (bc_flag << 14) with handle
 * 0..0x0fff and both flags 0..3. data_len must be <= 0xffff. Requires
 * out_cap >= 5 + data_len. On success writes *out_len = 5 + data_len; on
 * any error the output buffer is left completely untouched.
 */
int hci_h4_encode_acl(uint8_t *out, size_t out_cap, uint16_t handle,
                      unsigned pb_flag, unsigned bc_flag,
                      const uint8_t *data, size_t data_len, size_t *out_len);

/*
 * Parse one HCI event packet body. Input contract: buf is the H4 packet
 * WITHOUT the one-byte indicator - [event_code][param_len][params...] -
 * exactly as delivered by the decoder sink. Requires len >= 2 and strict
 * equality len == 2 + buf[1]; a shorter or longer byte count returns
 * HCI_H4_ERR_TRUNCATED. On success *event_code is the event code and
 * (*params, *param_len) describe the parameter octets (possibly length 0
 * with *params == buf + 2).
 */
int hci_h4_parse_event(const uint8_t *buf, size_t len, uint8_t *event_code,
                       const uint8_t **params, size_t *param_len);

/*
 * Parse the parameter block of a Command Complete event (event code 0x0e):
 * [num_packets][opcode LE16][return parameters...]. Input contract: params
 * is the event parameter block as produced by hci_h4_parse_event (for a
 * Command Complete event its length is buf[1] of the event body). Requires
 * param_len >= 3. On success *num_packets and *opcode are filled.
 */
int hci_h4_parse_cmd_complete(const uint8_t *params, size_t param_len,
                              uint8_t *num_packets, uint16_t *opcode);

/*
 * Parse one HCI ACL packet body. Input contract: buf is the H4 packet
 * WITHOUT the one-byte indicator - [h16 LE16][dlen LE16][data...]. Requires
 * len >= 4 and strict equality len == 4 + dlen (else HCI_H4_ERR_TRUNCATED).
 * On success *handle is the low 12 bits, *pb_flag = (h16 >> 12) & 3 and
 * *bc_flag = (h16 >> 14) & 3, and (*data, *data_len) describe the payload
 * (possibly length 0 with *data == buf + 4).
 */
int hci_h4_parse_acl(const uint8_t *buf, size_t len, uint16_t *handle,
                     unsigned *pb_flag, unsigned *bc_flag,
                     const uint8_t **data, size_t *data_len);

/* IBS decoder mode, selected explicitly at init. */
#define HCI_H4_IBS_DISABLED 0
#define HCI_H4_IBS_ENABLED 1

/*
 * Incremental H4 byte-stream decoder. Feed arbitrary byte slices (single
 * bytes, header-split chunks, bulk streams); the delivery sequence depends
 * only on the concatenated byte stream, never on the slice boundaries.
 * Zero allocation, fixed 4104-byte buffer, no recursion.
 *
 * The sink is called once per delivered item with (ctx, type, body, len):
 *   - complete packet: type = HCI_H4_CMD/ACL/SCO/EVT, body = the packet
 *     body WITHOUT the indicator byte (header + payload), len = body
 *     length (header + payload, so a zero-payload event delivers len 2);
 *   - IBS message (only when IBS is enabled and the decoder is idle):
 *     type = the IBS byte (0xfc/0xfd/0xfe), body = NULL, len = 0.
 *
 * Byte classification while idle:
 *   - a valid indicator starts a packet;
 *   - an IBS byte (when enabled) is reported and the decoder stays idle;
 *   - anything else is dropped and counted as one resynchronisation byte.
 * While a packet is being received every byte - including values equal to
 * indicators or IBS bytes - is payload, so payloads containing 0x01/0x04/
 * 0xfc are never split.
 *
 * Oversized packets: once the header declares a payload that would exceed
 * HCI_H4_MAX_PACKET_BODY, the whole packet (header + declared payload) is
 * consumed and discarded, oversized_dropped counts it, and the decoder
 * only returns to idle after the declared end - the stale remainder can
 * never be misread as new packet headers.
 */
struct hci_h4_decoder {
    uint8_t buf[HCI_H4_MAX_PACKET_BODY];
    size_t have;        /* body bytes buffered for the current packet */
    size_t need;        /* total body bytes of the current packet */
    size_t header_len;  /* header bytes of the current packet type */
    uint8_t type;       /* 0 = idle, else HCI_H4_CMD/ACL/SCO/EVT */
    bool in_skip;       /* discarding an oversized packet remainder */
    bool ibs_enabled;
    uint64_t frames_ok;
    uint64_t ibs_count;
    uint64_t resync_bytes;
    uint64_t oversized_dropped;
};

void hci_h4_decoder_init(struct hci_h4_decoder *dec, int ibs_mode);

/*
 * Consume n bytes. sink may be NULL (counters still advance); ctx is
 * passed through to every sink call and never dereferenced here.
 */
void hci_h4_decoder_feed(struct hci_h4_decoder *dec, const uint8_t *in,
                         size_t n, void (*sink)(void *ctx, uint8_t type,
                                                const uint8_t *body,
                                                size_t len),
                         void *ctx);

/* True while no partial packet is buffered (between packets). */
bool hci_h4_decoder_idle(const struct hci_h4_decoder *dec);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_HCI_CORE_H */
