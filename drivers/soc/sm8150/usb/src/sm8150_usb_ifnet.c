/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * SM8150/raphael USB CDC-ECM BSD ifnet bridge portable core (T-M2-17).
 *
 * Sources and queue design are documented in include/sm8150_usb_ifnet.h.
 * Portable C11 only: no libc, allocation, MMIO, locks or IOKit; the XNU glue
 * supplies the ifnet/dlil and ECM callbacks.
 */
#include "sm8150_usb_ifnet.h"

_Static_assert(SM8150_USB_IFNET_MTU ==
                   SM8150_USB_IFNET_FRAME_MAX - SM8150_USB_IFNET_HDR_LEN,
               "MTU must equal max Ethernet frame minus header");
_Static_assert(SM8150_USB_IFNET_HDR_LEN == SM8150_USB_IFNET_FRAME_MIN,
               "Ethernet header length must match ECM frame minimum");
_Static_assert(SM8150_USB_IFNET_TX_QUEUE_DEPTH <= 255u,
               "TX queue depth must fit in the 8-bit ring counters");

__attribute__((used)) const char raphael_sm8150_usb_ifnet_marker[] =
    "raphael-ios18-sm8150-usb-ifnet-module";

static void ifnet_zero_bytes(void *buffer, size_t length)
{
    uint8_t *bytes = (uint8_t *)buffer;
    size_t index;

    for (index = 0u; index < length; index++) {
        bytes[index] = 0u;
    }
}

static void ifnet_copy_bytes(uint8_t *dst, const uint8_t *src, size_t length)
{
    size_t index;

    for (index = 0u; index < length; index++) {
        dst[index] = src[index];
    }
}

static bool ifnet_mac_valid(const uint8_t mac[6])
{
    bool all_zero = true;
    size_t index;

    if (mac == NULL || (mac[0] & 0x01u) != 0u) {
        return false;
    }
    for (index = 0u; index < 6u; index++) {
        if (mac[index] != 0u) {
            all_zero = false;
        }
    }
    return !all_zero;
}

void sm8150_usb_ifnet_init(struct sm8150_usb_ifnet_state *state)
{
    if (state != NULL) {
        ifnet_zero_bytes(state, sizeof(*state));
    }
}

enum sm8150_usb_ifnet_status sm8150_usb_ifnet_start(
    struct sm8150_usb_ifnet_state *state,
    const struct sm8150_usb_ifnet_ops *ops, const uint8_t local_mac[6])
{
    enum sm8150_usb_ifnet_status status;
    size_t index;

    if (state == NULL || ops == NULL || ops->open == NULL ||
        ops->close == NULL || ops->deliver_rx == NULL ||
        ops->transmit == NULL || local_mac == NULL) {
        return SM8150_USB_IFNET_ERR_INVALID_ARGUMENT;
    }
    if (state->initialized) {
        return SM8150_USB_IFNET_ERR_INVALID_STATE;
    }
    if (!ifnet_mac_valid(local_mac)) {
        return SM8150_USB_IFNET_ERR_INVALID_CONFIG;
    }
    ifnet_zero_bytes(state, sizeof(*state));
    state->ops = *ops;
    state->config.name = SM8150_USB_IFNET_NAME;
    state->config.unit = SM8150_USB_IFNET_UNIT;
    state->config.mtu = SM8150_USB_IFNET_MTU;
    state->config.addr_len = SM8150_USB_IFNET_ADDR_LEN;
    state->config.hdr_len = SM8150_USB_IFNET_HDR_LEN;
    for (index = 0u; index < SM8150_USB_IFNET_ADDR_LEN; index++) {
        state->config.local_mac[index] = local_mac[index];
    }
    state->config.up = true;
    status = state->ops.open(state->ops.ctx, &state->config);
    if (status != SM8150_USB_IFNET_OK) {
        ifnet_zero_bytes(state, sizeof(*state));
        return status;
    }
    state->initialized = true;
    state->running = true;
    return SM8150_USB_IFNET_OK;
}

enum sm8150_usb_ifnet_status sm8150_usb_ifnet_stop(
    struct sm8150_usb_ifnet_state *state)
{
    if (state == NULL) {
        return SM8150_USB_IFNET_ERR_INVALID_ARGUMENT;
    }
    if (!state->initialized) {
        return SM8150_USB_IFNET_ERR_NOT_INITIALIZED;
    }
    if (!state->running) {
        return SM8150_USB_IFNET_ERR_INVALID_STATE;
    }
    state->running = false;
    state->ops.close(state->ops.ctx);
    ifnet_zero_bytes(state, sizeof(*state));
    return SM8150_USB_IFNET_OK;
}

static enum sm8150_usb_ifnet_status ifnet_frame_bounds(
    const uint8_t *frame, size_t frame_len)
{
    if (frame == NULL) {
        return SM8150_USB_IFNET_ERR_INVALID_ARGUMENT;
    }
    if (frame_len < SM8150_USB_IFNET_FRAME_MIN) {
        return SM8150_USB_IFNET_ERR_FRAME_TOO_SHORT;
    }
    if (frame_len > SM8150_USB_IFNET_FRAME_MAX) {
        return SM8150_USB_IFNET_ERR_FRAME_TOO_LONG;
    }
    return SM8150_USB_IFNET_OK;
}

enum sm8150_usb_ifnet_status sm8150_usb_ifnet_rx(
    struct sm8150_usb_ifnet_state *state, const uint8_t *frame,
    size_t frame_len)
{
    enum sm8150_usb_ifnet_status status;

    if (state == NULL) {
        return SM8150_USB_IFNET_ERR_INVALID_ARGUMENT;
    }
    if (!state->initialized) {
        return SM8150_USB_IFNET_ERR_NOT_INITIALIZED;
    }
    if (!state->running) {
        return SM8150_USB_IFNET_ERR_INVALID_STATE;
    }
    status = ifnet_frame_bounds(frame, frame_len);
    if (status != SM8150_USB_IFNET_OK) {
        state->stats.rx_errors++;
        return status;
    }
    status = state->ops.deliver_rx(state->ops.ctx, frame, frame_len);
    if (status != SM8150_USB_IFNET_OK) {
        state->stats.rx_errors++;
        return status;
    }
    state->stats.rx_frames++;
    state->stats.rx_bytes += (uint32_t)frame_len;
    return SM8150_USB_IFNET_OK;
}

enum sm8150_usb_ifnet_status sm8150_usb_ifnet_tx_submit(
    struct sm8150_usb_ifnet_state *state, const uint8_t *frame,
    size_t frame_len)
{
    enum sm8150_usb_ifnet_status status;

    if (state == NULL) {
        return SM8150_USB_IFNET_ERR_INVALID_ARGUMENT;
    }
    if (!state->initialized) {
        return SM8150_USB_IFNET_ERR_NOT_INITIALIZED;
    }
    if (!state->running) {
        return SM8150_USB_IFNET_ERR_INVALID_STATE;
    }
    status = ifnet_frame_bounds(frame, frame_len);
    if (status != SM8150_USB_IFNET_OK) {
        return status;
    }
    if (state->tx_count >= SM8150_USB_IFNET_TX_QUEUE_DEPTH) {
        state->stats.queue_drops++;
        return SM8150_USB_IFNET_ERR_QUEUE_FULL;
    }
    ifnet_copy_bytes(state->tx_frames[state->tx_tail], frame, frame_len);
    state->tx_lengths[state->tx_tail] = (uint16_t)frame_len;
    state->tx_tail =
        (uint8_t)((state->tx_tail + 1u) % SM8150_USB_IFNET_TX_QUEUE_DEPTH);
    state->tx_count++;
    return SM8150_USB_IFNET_OK;
}

static void ifnet_tx_pop(struct sm8150_usb_ifnet_state *state)
{
    state->tx_head =
        (uint8_t)((state->tx_head + 1u) % SM8150_USB_IFNET_TX_QUEUE_DEPTH);
    state->tx_count--;
}

enum sm8150_usb_ifnet_status sm8150_usb_ifnet_poll(
    struct sm8150_usb_ifnet_state *state)
{
    if (state == NULL) {
        return SM8150_USB_IFNET_ERR_INVALID_ARGUMENT;
    }
    if (!state->initialized) {
        return SM8150_USB_IFNET_ERR_NOT_INITIALIZED;
    }
    if (!state->running) {
        return SM8150_USB_IFNET_ERR_INVALID_STATE;
    }
    while (state->tx_count > 0u) {
        const uint8_t *frame = state->tx_frames[state->tx_head];
        size_t frame_len = (size_t)state->tx_lengths[state->tx_head];
        enum sm8150_usb_ifnet_status status =
            state->ops.transmit(state->ops.ctx, frame, frame_len);

        if (status == SM8150_USB_IFNET_OK) {
            ifnet_tx_pop(state);
            state->stats.tx_frames++;
            state->stats.tx_bytes += (uint32_t)frame_len;
            continue;
        }
        if (status == SM8150_USB_IFNET_ERR_BUSY) {
            state->stats.tx_busy++;
            return SM8150_USB_IFNET_ERR_BUSY;
        }
        ifnet_tx_pop(state);
        state->stats.tx_errors++;
        state->stats.tx_dropped++;
        return status;
    }
    return SM8150_USB_IFNET_OK;
}

uint32_t sm8150_usb_ifnet_tx_pending(
    const struct sm8150_usb_ifnet_state *state)
{
    if (state == NULL) {
        return 0u;
    }
    return (uint32_t)state->tx_count;
}

enum sm8150_usb_ifnet_status sm8150_usb_ifnet_status_from_xfer(
    enum sm8150_usb_xfer_status status)
{
    switch (status) {
    case SM8150_USB_XFER_OK:
        return SM8150_USB_IFNET_OK;
    case SM8150_USB_XFER_ERR_BUSY:
        return SM8150_USB_IFNET_ERR_BUSY;
    case SM8150_USB_XFER_ERR_INVALID_STATE:
        /* ECM data altsetting not active yet: link backpressure, keep queued. */
        return SM8150_USB_IFNET_ERR_BUSY;
    case SM8150_USB_XFER_ERR_NOT_INITIALIZED:
        return SM8150_USB_IFNET_ERR_NOT_INITIALIZED;
    case SM8150_USB_XFER_ERR_FRAME_TOO_SHORT:
        return SM8150_USB_IFNET_ERR_FRAME_TOO_SHORT;
    case SM8150_USB_XFER_ERR_FRAME_TOO_LONG:
        return SM8150_USB_IFNET_ERR_FRAME_TOO_LONG;
    default:
        return SM8150_USB_IFNET_ERR_TX;
    }
}
