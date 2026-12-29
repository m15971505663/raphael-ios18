/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for the SM8150/raphael USB CDC-ECM ue0 ifnet bridge portable
 * core (sm8150_usb_ifnet.c) with a synthetic backend.
 *
 * These checks catch:
 *   - interface start/stop state machine or argument/config/MAC validation
 *     regressions (missing MAC, zero/multicast MAC accepted, repeated start
 *     or uninitialized calls accepted, open failure not cleaned up);
 *   - RX frame bounds, backend delivery error swallowing or stats errors;
 *   - TX queue bounds/backpressure (busy frames dropped or duplicated, queue
 *     full not reported, hard transmit error wedging the queue, frame order
 *     corruption, frame boundary drift);
 *   - runtime MAC not passed through open config or MTU/header/addr length
 *     drift from the bridged Ethernet constants;
 *   - xfer TX status mapping drift (busy/not-ready vs hard errors).
 */
#include <stdio.h>
#include <string.h>

#include "sm8150_usb_ifnet.h"

struct mock_backend {
    int open_calls;
    int close_calls;
    int rx_calls;
    int tx_calls;
    struct sm8150_usb_ifnet_config last_config;
    enum sm8150_usb_ifnet_status open_status;
    enum sm8150_usb_ifnet_status rx_status;
    enum sm8150_usb_ifnet_status tx_status;
    int tx_ok_before_busy;
    enum sm8150_usb_ifnet_status tx_error_status;
    int tx_error_at_call;
    uint8_t rx_frame[SM8150_USB_IFNET_FRAME_MAX];
    size_t rx_len;
    uint8_t tx_log[32][SM8150_USB_IFNET_FRAME_MAX];
    size_t tx_log_len[32];
};

static struct mock_backend backend;
static int failures;

static void check(int condition, const char *defect)
{
    if (!condition) {
        fprintf(stderr, "FAIL: %s\n", defect);
        failures++;
    }
}

static void reset_backend(void)
{
    memset(&backend, 0, sizeof(backend));
}

static void make_frame(uint8_t *frame, size_t len, uint8_t tag)
{
    size_t index;

    for (index = 0u; index < len; index++) {
        frame[index] = (uint8_t)(tag + index);
    }
}

static enum sm8150_usb_ifnet_status mock_open(
    void *ctx, const struct sm8150_usb_ifnet_config *config)
{
    struct mock_backend *mock = (struct mock_backend *)ctx;

    mock->open_calls++;
    mock->last_config = *config;
    return mock->open_status;
}

static void mock_close(void *ctx)
{
    struct mock_backend *mock = (struct mock_backend *)ctx;

    mock->close_calls++;
}

static enum sm8150_usb_ifnet_status mock_deliver_rx(
    void *ctx, const uint8_t *frame, size_t frame_len)
{
    struct mock_backend *mock = (struct mock_backend *)ctx;

    mock->rx_calls++;
    if (frame_len <= sizeof(mock->rx_frame)) {
        memcpy(mock->rx_frame, frame, frame_len);
        mock->rx_len = frame_len;
    }
    return mock->rx_status;
}

static enum sm8150_usb_ifnet_status mock_transmit(
    void *ctx, const uint8_t *frame, size_t frame_len)
{
    struct mock_backend *mock = (struct mock_backend *)ctx;
    int call = mock->tx_calls;

    mock->tx_calls++;
    if (call < (int)(sizeof(mock->tx_log) / sizeof(mock->tx_log[0])) &&
        frame_len <= sizeof(mock->tx_log[0])) {
        memcpy(mock->tx_log[call], frame, frame_len);
        mock->tx_log_len[call] = frame_len;
    }
    if (mock->tx_error_status != SM8150_USB_IFNET_OK &&
        mock->tx_error_at_call == (int)mock->tx_calls) {
        return mock->tx_error_status;
    }
    if (mock->tx_status == SM8150_USB_IFNET_ERR_BUSY &&
        mock->tx_ok_before_busy > 0) {
        mock->tx_ok_before_busy--;
        return SM8150_USB_IFNET_OK;
    }
    return mock->tx_status;
}

static void bind_ops(struct sm8150_usb_ifnet_ops *ops)
{
    ops->ctx = &backend;
    ops->open = mock_open;
    ops->close = mock_close;
    ops->deliver_rx = mock_deliver_rx;
    ops->transmit = mock_transmit;
}

static const uint8_t test_mac[6] = { 0x02u, 0x10u, 0x20u, 0x30u, 0x40u, 0x50u };

static void test_lifecycle(void)
{
    struct sm8150_usb_ifnet_state state;
    struct sm8150_usb_ifnet_ops ops;
    uint8_t zero_mac[6] = { 0u };
    uint8_t multicast_mac[6] = { 0x01u, 0x10u, 0x20u, 0x30u, 0x40u, 0x50u };
    uint8_t frame[60];

    reset_backend();
    sm8150_usb_ifnet_init(&state);
    bind_ops(&ops);
    make_frame(frame, sizeof(frame), 1u);

    check(sm8150_usb_ifnet_rx(&state, frame, sizeof(frame)) ==
              SM8150_USB_IFNET_ERR_NOT_INITIALIZED,
          "rx on uninitialized bridge must be rejected");
    check(sm8150_usb_ifnet_tx_submit(&state, frame, sizeof(frame)) ==
              SM8150_USB_IFNET_ERR_NOT_INITIALIZED,
          "tx submit on uninitialized bridge must be rejected");
    check(sm8150_usb_ifnet_poll(&state) ==
              SM8150_USB_IFNET_ERR_NOT_INITIALIZED,
          "poll on uninitialized bridge must be rejected");
    check(sm8150_usb_ifnet_stop(&state) ==
              SM8150_USB_IFNET_ERR_NOT_INITIALIZED,
          "stop on uninitialized bridge must be rejected");

    check(sm8150_usb_ifnet_start(NULL, &ops, test_mac) ==
              SM8150_USB_IFNET_ERR_INVALID_ARGUMENT,
          "NULL state must be rejected");
    check(sm8150_usb_ifnet_start(&state, NULL, test_mac) ==
              SM8150_USB_IFNET_ERR_INVALID_ARGUMENT,
          "NULL ops must be rejected");
    check(sm8150_usb_ifnet_start(&state, &ops, NULL) ==
              SM8150_USB_IFNET_ERR_INVALID_ARGUMENT,
          "missing runtime MAC must be rejected");
    {
        struct sm8150_usb_ifnet_ops bad = ops;

        bad.open = NULL;
        check(sm8150_usb_ifnet_start(&state, &bad, test_mac) ==
                  SM8150_USB_IFNET_ERR_INVALID_ARGUMENT,
              "missing open callback must be rejected");
        bad = ops;
        bad.close = NULL;
        check(sm8150_usb_ifnet_start(&state, &bad, test_mac) ==
                  SM8150_USB_IFNET_ERR_INVALID_ARGUMENT,
              "missing close callback must be rejected");
        bad = ops;
        bad.deliver_rx = NULL;
        check(sm8150_usb_ifnet_start(&state, &bad, test_mac) ==
                  SM8150_USB_IFNET_ERR_INVALID_ARGUMENT,
              "missing deliver_rx callback must be rejected");
        bad = ops;
        bad.transmit = NULL;
        check(sm8150_usb_ifnet_start(&state, &bad, test_mac) ==
                  SM8150_USB_IFNET_ERR_INVALID_ARGUMENT,
              "missing transmit callback must be rejected");
    }
    check(sm8150_usb_ifnet_start(&state, &ops, zero_mac) ==
              SM8150_USB_IFNET_ERR_INVALID_CONFIG,
          "all-zero runtime MAC must be rejected");
    check(sm8150_usb_ifnet_start(&state, &ops, multicast_mac) ==
              SM8150_USB_IFNET_ERR_INVALID_CONFIG,
          "multicast runtime MAC must be rejected");
    check(backend.open_calls == 0,
          "invalid MAC/ops must not reach the open callback");

    backend.open_status = SM8150_USB_IFNET_ERR_BACKEND;
    check(sm8150_usb_ifnet_start(&state, &ops, test_mac) ==
              SM8150_USB_IFNET_ERR_BACKEND,
          "open failure must propagate");
    check(!state.initialized && !state.running && backend.close_calls == 0,
          "failed start must clear state and not call close");

    reset_backend();
    check(sm8150_usb_ifnet_start(&state, &ops, test_mac) ==
              SM8150_USB_IFNET_OK,
          "valid start must succeed");
    check(state.initialized && state.running && backend.open_calls == 1,
          "start must mark the bridge running and call open once");
    check(backend.last_config.name != NULL &&
              strcmp(backend.last_config.name, SM8150_USB_IFNET_NAME) == 0 &&
              backend.last_config.unit == SM8150_USB_IFNET_UNIT &&
              backend.last_config.mtu == SM8150_USB_IFNET_MTU &&
              backend.last_config.addr_len == SM8150_USB_IFNET_ADDR_LEN &&
              backend.last_config.hdr_len == SM8150_USB_IFNET_HDR_LEN &&
              backend.last_config.up,
          "open config must expose ue0/MTU/addr/header/up facts");
    check(memcmp(backend.last_config.local_mac, test_mac, 6u) == 0,
          "runtime MAC must be injected unchanged into open config");

    check(sm8150_usb_ifnet_start(&state, &ops, test_mac) ==
              SM8150_USB_IFNET_ERR_INVALID_STATE &&
              backend.open_calls == 1,
          "repeated start must be rejected without reopening");

    check(sm8150_usb_ifnet_stop(&state) == SM8150_USB_IFNET_OK &&
              backend.close_calls == 1 && !state.initialized &&
              !state.running,
          "stop must call close and clear state");
    check(sm8150_usb_ifnet_stop(&state) ==
              SM8150_USB_IFNET_ERR_NOT_INITIALIZED,
          "second stop must report not initialized");
    check(sm8150_usb_ifnet_rx(&state, frame, sizeof(frame)) ==
              SM8150_USB_IFNET_ERR_NOT_INITIALIZED &&
              sm8150_usb_ifnet_tx_submit(&state, frame, sizeof(frame)) ==
                  SM8150_USB_IFNET_ERR_NOT_INITIALIZED &&
              sm8150_usb_ifnet_poll(&state) ==
                  SM8150_USB_IFNET_ERR_NOT_INITIALIZED,
          "rx/tx/poll after stop must be rejected");

    check(sm8150_usb_ifnet_start(&state, &ops, test_mac) ==
              SM8150_USB_IFNET_OK &&
              backend.open_calls == 2,
          "stop must allow a clean restart");
    (void)sm8150_usb_ifnet_stop(&state);
}

static void test_rx_path(void)
{
    struct sm8150_usb_ifnet_state state;
    struct sm8150_usb_ifnet_ops ops;
    uint8_t frame[SM8150_USB_IFNET_FRAME_MAX + 1u];

    reset_backend();
    sm8150_usb_ifnet_init(&state);
    bind_ops(&ops);
    check(sm8150_usb_ifnet_start(&state, &ops, test_mac) ==
              SM8150_USB_IFNET_OK,
          "rx test start must succeed");

    make_frame(frame, 60u, 0x10u);
    check(sm8150_usb_ifnet_rx(&state, frame, 60u) == SM8150_USB_IFNET_OK &&
              backend.rx_calls == 1 && backend.rx_len == 60u &&
              memcmp(backend.rx_frame, frame, 60u) == 0,
          "valid RX frame must be delivered to the backend unchanged");
    check(state.stats.rx_frames == 1u && state.stats.rx_bytes == 60u &&
              state.stats.rx_errors == 0u,
          "RX success must update frame/byte stats");

    make_frame(frame, SM8150_USB_IFNET_FRAME_MIN, 0x20u);
    check(sm8150_usb_ifnet_rx(&state, frame,
                              SM8150_USB_IFNET_FRAME_MIN) ==
              SM8150_USB_IFNET_OK,
          "minimum 14-byte Ethernet frame must be accepted");
    make_frame(frame, SM8150_USB_IFNET_FRAME_MAX, 0x30u);
    check(sm8150_usb_ifnet_rx(&state, frame,
                              SM8150_USB_IFNET_FRAME_MAX) ==
              SM8150_USB_IFNET_OK,
          "maximum 1514-byte Ethernet frame must be accepted");

    make_frame(frame, SM8150_USB_IFNET_FRAME_MIN - 1u, 0x40u);
    check(sm8150_usb_ifnet_rx(&state, frame,
                              SM8150_USB_IFNET_FRAME_MIN - 1u) ==
              SM8150_USB_IFNET_ERR_FRAME_TOO_SHORT,
          "13-byte RX frame must be rejected");
    make_frame(frame, SM8150_USB_IFNET_FRAME_MAX + 1u, 0x50u);
    check(sm8150_usb_ifnet_rx(&state, frame,
                              SM8150_USB_IFNET_FRAME_MAX + 1u) ==
              SM8150_USB_IFNET_ERR_FRAME_TOO_LONG,
          "1515-byte RX frame must be rejected");
    check(sm8150_usb_ifnet_rx(&state, NULL, 60u) ==
              SM8150_USB_IFNET_ERR_INVALID_ARGUMENT,
          "NULL RX frame must be rejected");
    check(backend.rx_calls == 3u,
          "rejected RX frames must not reach the backend");

    backend.rx_status = SM8150_USB_IFNET_ERR_RX;
    make_frame(frame, 60u, 0x60u);
    check(sm8150_usb_ifnet_rx(&state, frame, 60u) ==
              SM8150_USB_IFNET_ERR_RX,
          "deliver_rx failure must propagate");
    check(state.stats.rx_frames == 3u && state.stats.rx_errors == 4u,
          "RX failures must increment rx_errors only");
    (void)sm8150_usb_ifnet_stop(&state);
}

static void test_tx_queue_and_backpressure(void)
{
    struct sm8150_usb_ifnet_state state;
    struct sm8150_usb_ifnet_ops ops;
    uint8_t frame[SM8150_USB_IFNET_FRAME_MAX + 1u];
    size_t index;

    reset_backend();
    sm8150_usb_ifnet_init(&state);
    bind_ops(&ops);
    check(sm8150_usb_ifnet_start(&state, &ops, test_mac) ==
              SM8150_USB_IFNET_OK,
          "tx test start must succeed");

    for (index = 0u; index < SM8150_USB_IFNET_TX_QUEUE_DEPTH; index++) {
        make_frame(frame, 60u, (uint8_t)(0x80u + index));
        check(sm8150_usb_ifnet_tx_submit(&state, frame, 60u) ==
                  SM8150_USB_IFNET_OK,
              "queue slots must accept frames");
    }
    make_frame(frame, 60u, 0xeeu);
    check(sm8150_usb_ifnet_tx_submit(&state, frame, 60u) ==
              SM8150_USB_IFNET_ERR_QUEUE_FULL,
          "full TX queue must report backpressure");
    check(sm8150_usb_ifnet_tx_pending(&state) ==
                  SM8150_USB_IFNET_TX_QUEUE_DEPTH &&
              state.stats.queue_drops == 1u,
          "queue full must keep existing frames and count drops");

    backend.tx_status = SM8150_USB_IFNET_ERR_BUSY;
    check(sm8150_usb_ifnet_poll(&state) == SM8150_USB_IFNET_ERR_BUSY,
          "busy ECM TX must be reported as backpressure");
    check(backend.tx_calls == 1 &&
              sm8150_usb_ifnet_tx_pending(&state) ==
                  SM8150_USB_IFNET_TX_QUEUE_DEPTH &&
              state.stats.tx_busy == 1u && state.stats.tx_dropped == 0u,
          "busy TX must retain the head frame");

    backend.tx_status = SM8150_USB_IFNET_OK;
    check(sm8150_usb_ifnet_poll(&state) == SM8150_USB_IFNET_OK &&
              sm8150_usb_ifnet_tx_pending(&state) == 0u,
          "non-busy poll must drain the TX queue");
    check(backend.tx_calls == 9 &&
              state.stats.tx_frames == SM8150_USB_IFNET_TX_QUEUE_DEPTH &&
              state.stats.tx_bytes == 60u * SM8150_USB_IFNET_TX_QUEUE_DEPTH,
          "drained TX queue must count every frame/byte");
    for (index = 0u; index < SM8150_USB_IFNET_TX_QUEUE_DEPTH; index++) {
        check(backend.tx_log_len[index + 1u] == 60u &&
                  backend.tx_log[index + 1u][0] ==
                      (uint8_t)(0x80u + index),
              "TX queue must preserve FIFO frame order");
    }

    /* Partial drain: first OK then BUSY leaves the rest queued. */
    memset(&backend, 0, sizeof(backend));
    backend.tx_status = SM8150_USB_IFNET_ERR_BUSY;
    backend.tx_ok_before_busy = 1;
    make_frame(frame, 64u, 0x11u);
    check(sm8150_usb_ifnet_tx_submit(&state, frame, 64u) ==
              SM8150_USB_IFNET_OK,
          "partial drain frame A submit");
    make_frame(frame, 64u, 0x22u);
    check(sm8150_usb_ifnet_tx_submit(&state, frame, 64u) ==
              SM8150_USB_IFNET_OK,
          "partial drain frame B submit");
    check(sm8150_usb_ifnet_poll(&state) == SM8150_USB_IFNET_ERR_BUSY &&
              sm8150_usb_ifnet_tx_pending(&state) == 1u &&
              backend.tx_calls == 2 && backend.tx_log[0][0] == 0x11u &&
              backend.tx_log[1][0] == 0x22u,
          "partial drain must pop only the accepted frame");
    backend.tx_ok_before_busy = 0;
    backend.tx_status = SM8150_USB_IFNET_OK;
    check(sm8150_usb_ifnet_poll(&state) == SM8150_USB_IFNET_OK &&
              sm8150_usb_ifnet_tx_pending(&state) == 0u &&
              backend.tx_calls == 3 && backend.tx_log[2][0] == 0x22u,
          "retry poll must send the retained frame once");

    /* Hard transmit error: failed frame dropped, remaining frame kept. */
    memset(&backend, 0, sizeof(backend));
    backend.tx_status = SM8150_USB_IFNET_OK;
    backend.tx_error_status = SM8150_USB_IFNET_ERR_TX;
    backend.tx_error_at_call = 1;
    make_frame(frame, 64u, 0x33u);
    check(sm8150_usb_ifnet_tx_submit(&state, frame, 64u) ==
              SM8150_USB_IFNET_OK,
          "error test frame C submit");
    make_frame(frame, 64u, 0x44u);
    check(sm8150_usb_ifnet_tx_submit(&state, frame, 64u) ==
              SM8150_USB_IFNET_OK,
          "error test frame D submit");
    check(sm8150_usb_ifnet_poll(&state) == SM8150_USB_IFNET_ERR_TX &&
              sm8150_usb_ifnet_tx_pending(&state) == 1u &&
              state.stats.tx_errors == 1u &&
              state.stats.tx_dropped == 1u,
          "hard TX error must propagate and drop only the failed frame");
    check(sm8150_usb_ifnet_poll(&state) == SM8150_USB_IFNET_OK &&
              sm8150_usb_ifnet_tx_pending(&state) == 0u &&
              backend.tx_log[1][0] == 0x44u,
          "frame after a failed TX must still be delivered");

    make_frame(frame, SM8150_USB_IFNET_FRAME_MIN - 1u, 0x55u);
    check(sm8150_usb_ifnet_tx_submit(&state, frame,
                                     SM8150_USB_IFNET_FRAME_MIN - 1u) ==
              SM8150_USB_IFNET_ERR_FRAME_TOO_SHORT,
          "short TX frame must be rejected");
    make_frame(frame, SM8150_USB_IFNET_FRAME_MAX + 1u, 0x66u);
    check(sm8150_usb_ifnet_tx_submit(&state, frame,
                                     SM8150_USB_IFNET_FRAME_MAX + 1u) ==
              SM8150_USB_IFNET_ERR_FRAME_TOO_LONG,
          "oversize TX frame must be rejected");
    check(sm8150_usb_ifnet_tx_submit(&state, NULL, 60u) ==
              SM8150_USB_IFNET_ERR_INVALID_ARGUMENT &&
              sm8150_usb_ifnet_tx_pending(&state) == 0u,
          "NULL TX frame must be rejected without queueing");

    (void)sm8150_usb_ifnet_stop(&state);
}

static void test_status_mapping(void)
{
    check(sm8150_usb_ifnet_status_from_xfer(SM8150_USB_XFER_OK) ==
              SM8150_USB_IFNET_OK,
          "xfer OK must map to OK");
    check(sm8150_usb_ifnet_status_from_xfer(SM8150_USB_XFER_ERR_BUSY) ==
              SM8150_USB_IFNET_ERR_BUSY,
          "xfer busy must map to busy backpressure");
    check(sm8150_usb_ifnet_status_from_xfer(
              SM8150_USB_XFER_ERR_INVALID_STATE) ==
              SM8150_USB_IFNET_ERR_BUSY,
          "xfer not-ready state must map to busy backpressure");
    check(sm8150_usb_ifnet_status_from_xfer(
              SM8150_USB_XFER_ERR_NOT_INITIALIZED) ==
              SM8150_USB_IFNET_ERR_NOT_INITIALIZED,
          "xfer not-initialized must propagate");
    check(sm8150_usb_ifnet_status_from_xfer(
              SM8150_USB_XFER_ERR_FRAME_TOO_SHORT) ==
              SM8150_USB_IFNET_ERR_FRAME_TOO_SHORT &&
              sm8150_usb_ifnet_status_from_xfer(
                  SM8150_USB_XFER_ERR_FRAME_TOO_LONG) ==
                  SM8150_USB_IFNET_ERR_FRAME_TOO_LONG,
          "xfer frame bound errors must map to frame errors");
    check(sm8150_usb_ifnet_status_from_xfer(SM8150_USB_XFER_ERR_MMIO) ==
              SM8150_USB_IFNET_ERR_TX &&
              sm8150_usb_ifnet_status_from_xfer(
                  SM8150_USB_XFER_ERR_ENDPOINT) ==
                  SM8150_USB_IFNET_ERR_TX &&
              sm8150_usb_ifnet_status_from_xfer(
                  SM8150_USB_XFER_ERR_FILTERED) ==
                  SM8150_USB_IFNET_ERR_TX &&
              sm8150_usb_ifnet_status_from_xfer(
                  SM8150_USB_XFER_ERR_TIMEOUT) ==
                  SM8150_USB_IFNET_ERR_TX,
          "hard xfer failures must map to ERR_TX");
}

int main(void)
{
    test_lifecycle();
    test_rx_path();
    test_tx_queue_and_backpressure();
    test_status_mapping();
    if (failures != 0) {
        return 1;
    }
    printf("sm8150_usb_ifnet_host: all checks passed\n");
    return 0;
}
