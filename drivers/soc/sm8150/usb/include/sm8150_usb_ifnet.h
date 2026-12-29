/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * SM8150/raphael USB CDC-ECM BSD ifnet bridge portable core (T-M2-17).
 *
 * ADR-0009 (docs/adr/0009-recovery-payload-abi.md) requires a `ue0` Ethernet
 * interface on top of the T-M1-26 DWC3/CDC-ECM transfer engine.  This module
 * owns the portable frame validation, bounded TX queue/backpressure state
 * machine and status mapping; the XNU glue (sm8150_usb_ifnet_xnu.c) owns the
 * pinned BSD `ifnet`/dlil KPI bindings.
 *
 * Frame/MTU facts are shared with the accepted T-M1-14/T-M1-26 portable core
 * (include/sm8150_usb.h) and come from pinned Linux
 * `include/uapi/linux/if_ether.h:32-38` (ETH_HLEN=14, ETH_FRAME_LEN=1514,
 * ETH_DATA_LEN=1500) and the network channel in boards/raphael/board.toml
 * [usb] (192.168.7.1 / 192.168.7.2 / UDP 5140):
 *   - interface name/unit `ue0`: ADR-0009 section 3.4 and
 *     docs/ARCHITECTURE.md#8.2;
 *   - MTU 1500 = ETH_DATA_LEN and 14..1514 byte Ethernet frames:
 *     sm8150_usb.h SM8150_USB_ECM_FRAME_MIN/MAX and
 *     SM8150_USB_LOG_ETH_HEADER_SIZE (if_ether.h:32-38);
 *   - bounded TX queue depth 8 is a project design budget (8 * 1514 B =
 *     12,112 B static storage) so TX backpressure is explicit and bounded
 *     without dynamic allocation.
 *
 * The local MAC is runtime-injected by the caller (XNU glue receives it from
 * the ADT /chosen property generated outside the repository); no MAC, key or
 * secret is compiled in and values are never printed.  Portable C11 only: no
 * libc, allocation, MMIO, locks or IOKit.
 */
#ifndef RAPHAEL_SM8150_USB_IFNET_H
#define RAPHAEL_SM8150_USB_IFNET_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "sm8150_usb.h"
#include "sm8150_usb_xfer.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Interface identity and bounds (ADR-0009; if_ether.h:32-38). */
#define SM8150_USB_IFNET_NAME "ue"
#define SM8150_USB_IFNET_UNIT 0u
#define SM8150_USB_IFNET_UNIQUEID "ue0"
#define SM8150_USB_IFNET_MTU 1500u
#define SM8150_USB_IFNET_ADDR_LEN 6u
#define SM8150_USB_IFNET_HDR_LEN SM8150_USB_LOG_ETH_HEADER_SIZE
#define SM8150_USB_IFNET_FRAME_MIN SM8150_USB_ECM_FRAME_MIN
#define SM8150_USB_IFNET_FRAME_MAX SM8150_USB_ECM_FRAME_MAX
#define SM8150_USB_IFNET_TX_QUEUE_DEPTH 8u

enum sm8150_usb_ifnet_status {
    SM8150_USB_IFNET_OK = 0,
    SM8150_USB_IFNET_ERR_INVALID_ARGUMENT,
    SM8150_USB_IFNET_ERR_INVALID_CONFIG,
    SM8150_USB_IFNET_ERR_NOT_INITIALIZED,
    SM8150_USB_IFNET_ERR_INVALID_STATE,
    SM8150_USB_IFNET_ERR_FRAME_TOO_SHORT,
    SM8150_USB_IFNET_ERR_FRAME_TOO_LONG,
    SM8150_USB_IFNET_ERR_QUEUE_FULL,
    SM8150_USB_IFNET_ERR_BUSY,
    SM8150_USB_IFNET_ERR_BACKEND,
    SM8150_USB_IFNET_ERR_RX,
    SM8150_USB_IFNET_ERR_TX,
};

struct sm8150_usb_ifnet_config {
    const char *name;
    uint32_t unit;
    uint32_t mtu;
    uint32_t addr_len;
    uint32_t hdr_len;
    uint8_t local_mac[6];
    bool up;
};

/*
 * Backend callbacks supplied by the XNU glue (or the host synthetic backend):
 *   open        register/attach/bring up the interface with config; nonzero
 *               status aborts start and the state is cleared.
 *   close       stop/detach the interface (void; bridge state is cleared).
 *   deliver_rx  deliver one validated Ethernet frame to dlil; returns
 *               OK or an error status propagated to the xfer rx callback.
 *   transmit    hand one queued Ethernet frame to the ECM engine; returns OK,
 *               ERR_BUSY (link/TRB busy, keep queued) or another error.
 */
struct sm8150_usb_ifnet_ops {
    void *ctx;
    enum sm8150_usb_ifnet_status (*open)(
        void *ctx, const struct sm8150_usb_ifnet_config *config);
    void (*close)(void *ctx);
    enum sm8150_usb_ifnet_status (*deliver_rx)(
        void *ctx, const uint8_t *frame, size_t frame_len);
    enum sm8150_usb_ifnet_status (*transmit)(
        void *ctx, const uint8_t *frame, size_t frame_len);
};

struct sm8150_usb_ifnet_stats {
    uint32_t rx_frames;
    uint32_t rx_bytes;
    uint32_t rx_errors;
    uint32_t tx_frames;
    uint32_t tx_bytes;
    uint32_t tx_busy;
    uint32_t tx_errors;
    uint32_t tx_dropped;
    uint32_t queue_drops;
};

struct sm8150_usb_ifnet_state {
    bool initialized;
    bool running;
    struct sm8150_usb_ifnet_ops ops;
    struct sm8150_usb_ifnet_config config;
    uint8_t tx_frames[SM8150_USB_IFNET_TX_QUEUE_DEPTH]
                     [SM8150_USB_IFNET_FRAME_MAX];
    uint16_t tx_lengths[SM8150_USB_IFNET_TX_QUEUE_DEPTH];
    uint8_t tx_head;
    uint8_t tx_tail;
    uint8_t tx_count;
    struct sm8150_usb_ifnet_stats stats;
};

/* Clear a caller-provided state (required before first start). */
void sm8150_usb_ifnet_init(struct sm8150_usb_ifnet_state *state);

/*
 * Validate ops/config/runtime MAC (non-zero unicast 6 bytes), invoke
 * ops->open and mark the bridge running.  Rejects an already-initialized
 * state; on open failure the state is cleared and the backend status is
 * returned.
 */
enum sm8150_usb_ifnet_status sm8150_usb_ifnet_start(
    struct sm8150_usb_ifnet_state *state,
    const struct sm8150_usb_ifnet_ops *ops, const uint8_t local_mac[6]);

/* Stop the bridge, invoke ops->close and clear all state/queue. */
enum sm8150_usb_ifnet_status sm8150_usb_ifnet_stop(
    struct sm8150_usb_ifnet_state *state);

/*
 * RX entry called from the xfer rx callback: validates initialized/running
 * state and 14..1514-byte Ethernet frame bounds, then calls deliver_rx.
 * Errors increment rx_errors and propagate without retry.
 */
enum sm8150_usb_ifnet_status sm8150_usb_ifnet_rx(
    struct sm8150_usb_ifnet_state *state, const uint8_t *frame,
    size_t frame_len);

/*
 * TX enqueue called from the XNU output callback: validates state/frame
 * bounds, copies the frame into the bounded queue and returns QUEUE_FULL
 * when full.  Transmission happens in sm8150_usb_ifnet_poll() so the dlil
 * output path never touches DMA/MMIO.
 */
enum sm8150_usb_ifnet_status sm8150_usb_ifnet_tx_submit(
    struct sm8150_usb_ifnet_state *state, const uint8_t *frame,
    size_t frame_len);

/*
 * Drain the TX queue through ops->transmit.  Returns OK when empty, ERR_BUSY
 * when the head frame must stay queued (backpressure), or the backend error
 * for a dropped failed frame (remaining frames stay queued).  On hard
 * transmit errors the failed head frame is dropped and counted, avoiding a
 * stuck queue.
 */
enum sm8150_usb_ifnet_status sm8150_usb_ifnet_poll(
    struct sm8150_usb_ifnet_state *state);

uint32_t sm8150_usb_ifnet_tx_pending(
    const struct sm8150_usb_ifnet_state *state);

/* Map the T-M1-26 xfer TX status onto the bridge status (test-synced). */
enum sm8150_usb_ifnet_status sm8150_usb_ifnet_status_from_xfer(
    enum sm8150_usb_xfer_status status);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_SM8150_USB_IFNET_H */
