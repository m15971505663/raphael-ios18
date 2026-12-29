/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for the SM8150/raphael DWC3 device event/TRB/EP0/CDC-ECM
 * transfer engine (sm8150_usb_xfer.c) with synthetic DWC3 MMIO/DMA and host
 * event injection.
 *
 * These checks catch:
 *   - event word decode errors (device/endpoint layouts, unknown events);
 *   - missing event buffer stale-count handling, GEVNTCOUNT acknowledge,
 *     lpos wrap and non-multiple/oversized count acceptance;
 *   - EP0 setup TRB/STARTTRANSFER errors, descriptor/string/class request
 *     handling, SET_ADDRESS DCFG programming, SET_CONFIGURATION endpoint
 *     enable/DEPSTARTCFG resource index, SET_INTERFACE notify/RX arming,
 *     control data/status phase sequencing, unsupported request stall;
 *   - TRB control/status misuse, STARTTRANSFER param ordering, endpoint
 *     command error/timeout propagation, CDC-ECM bulk TX/RX framing, ZLP,
 *     log UDP 5140 frame bytes and disconnect/reset state cleanup.
 */
#include <stdio.h>
#include <string.h>

#include "sm8150_clock_rpmh.h"
#include "sm8150_usb.h"
#include "sm8150_usb_glue.h"
#include "sm8150_usb_xfer.h"

struct mock {
    uint32_t gcc[SM8150_CLOCK_GCC_SIZE / 4u];
    uint32_t dwc[SM8150_USB_DWC3_SIZE / 4u];
    uint32_t phy[SM8150_USB_HS_PHY_SIZE / 4u];
    uint8_t cmd_db[256];
    size_t cmd_db_size;
    uint32_t gevent_count;
    int read_fail_at;
    int write_fail_at;
    int reads;
    int writes;
    bool ep_cmd_stuck;
    uint32_t ep_cmd_status;
    int start_count[SM8150_USB_XFER_MAX_PHYSICAL_EP];
    uint64_t last_trb_pa[SM8150_USB_XFER_MAX_PHYSICAL_EP];
    int setepcfg_count[SM8150_USB_XFER_MAX_PHYSICAL_EP];
    int setstall_count;
    int depstartcfg_count;
    uint32_t depstartcfg_param;
    int reset_calls;
    int phy_calls;
    int delay_calls;
};

static struct mock mock;
static struct sm8150_usb_xfer_state xfer;
static struct sm8150_usb_xfer_hw xfer_hw;
static uint8_t dma_buffer[SM8150_USB_XFER_DMA_SIZE] __attribute__((aligned(4096)));
static const uint64_t dma_pa = 0x20000000ull;
static uint8_t local_mac[6] = { 0x02u, 0xaau, 0xbbu, 0xccu, 0xddu, 0xeeu };
static uint8_t peer_mac[6] = { 0x02u, 0x11u, 0x22u, 0x33u, 0x44u, 0x55u };
static int failures;

static void check(int condition, const char *defect)
{
    if (!condition) {
        fprintf(stderr, "FAIL: %s\n", defect);
        failures++;
    }
}

static void put_le16(uint8_t *data, uint16_t value)
{
    data[0] = (uint8_t)(value & 0xffu);
    data[1] = (uint8_t)((value >> 8) & 0xffu);
}

static void put_le32(uint8_t *data, uint32_t value)
{
    data[0] = (uint8_t)(value & 0xffu);
    data[1] = (uint8_t)((value >> 8) & 0xffu);
    data[2] = (uint8_t)((value >> 16) & 0xffu);
    data[3] = (uint8_t)((value >> 24) & 0xffu);
}

static uint16_t get_le16(const uint8_t *data)
{
    return (uint16_t)((uint16_t)data[0] | ((uint16_t)data[1] << 8));
}

static uint32_t get_le32(const uint8_t *data)
{
    return (uint32_t)data[0] | ((uint32_t)data[1] << 8) |
           ((uint32_t)data[2] << 16) | ((uint32_t)data[3] << 24);
}

static size_t build_cmd_db(uint8_t *buf, size_t cap)
{
    static const uint8_t cxo_aux[4] = { 0x40u, 0x42u, 0x0fu, 0x00u };
    size_t total = SM8150_RPMH_CMD_DB_HEADER_SIZE +
                   SM8150_RPMH_CMD_DB_ENTRY_HDR_SIZE + sizeof(cxo_aux);

    if (total > cap) {
        return 0u;
    }
    memset(buf, 0, total);
    put_le32(buf, 1u);
    buf[4] = SM8150_RPMH_CMD_DB_MAGIC_0;
    buf[5] = SM8150_RPMH_CMD_DB_MAGIC_1;
    buf[6] = SM8150_RPMH_CMD_DB_MAGIC_2;
    buf[7] = SM8150_RPMH_CMD_DB_MAGIC_3;
    put_le16(buf + 8u, 3u);
    put_le16(buf + 10u, 0u);
    put_le16(buf + 12u, 24u);
    put_le16(buf + 14u, 1u);
    memcpy(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE, "xo.lvl", 6u);
    put_le32(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE + 16u, 0x00031234u);
    put_le16(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE + 20u, 4u);
    put_le16(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE + 22u, 0u);
    memcpy(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE +
               SM8150_RPMH_CMD_DB_ENTRY_HDR_SIZE,
           cxo_aux, sizeof(cxo_aux));
    return total;
}

static uint32_t gcc_offset(uint32_t address)
{
    if (address < SM8150_CLOCK_GCC_BASE ||
        address >= SM8150_CLOCK_GCC_BASE + SM8150_CLOCK_GCC_SIZE ||
        (address & 3u) != 0u) {
        return UINT32_MAX;
    }
    return address - SM8150_CLOCK_GCC_BASE;
}

static int clock_read(void *ctx, uint32_t address, uint32_t *value)
{
    uint32_t offset;

    (void)ctx;
    offset = gcc_offset(address);
    if (offset == UINT32_MAX || value == NULL) {
        return 1;
    }
    if ((offset == 0xf01cu || offset == 0xf034u) &&
        (mock.gcc[offset / 4u] & 1u) != 0u) {
        mock.gcc[offset / 4u] &= ~1u;
    }
    *value = mock.gcc[offset / 4u];
    return 0;
}

static int clock_write(void *ctx, uint32_t address, uint32_t value)
{
    uint32_t offset;

    (void)ctx;
    offset = gcc_offset(address);
    if (offset == UINT32_MAX) {
        return 1;
    }
    mock.gcc[offset / 4u] = value;
    return 0;
}

static int clock_delay(void *ctx, uint32_t microseconds)
{
    (void)ctx;
    (void)microseconds;
    return 0;
}

static int clock_send(void *ctx, enum sm8150_rpmh_state state,
                      const struct sm8150_rpmh_cmd *cmds, size_t count,
                      bool wait)
{
    (void)ctx;
    (void)state;
    (void)cmds;
    (void)count;
    (void)wait;
    return 0;
}

static bool is_depcmd_offset(uint32_t offset)
{
    uint32_t cmd0 = SM8150_USB_DWC3_DEP_BASE(0u) + SM8150_USB_DWC3_DEPCMD;

    if (offset < cmd0) {
        return false;
    }
    return ((offset - cmd0) % 0x10u) == 0u;
}

static int dwc_read(uint32_t offset, uint32_t *value)
{
    uint32_t *reg;

    mock.reads++;
    if (mock.read_fail_at != 0 && mock.reads == mock.read_fail_at) {
        return 1;
    }
    if (offset == SM8150_USB_DWC3_GEVNTCOUNT(0u)) {
        *value = mock.gevent_count;
        return 0;
    }
    if (offset == SM8150_USB_DWC3_DSTS) {
        *value = 0u;
        return 0;
    }
    if ((offset & 3u) != 0u || offset + 4u > SM8150_USB_DWC3_SIZE) {
        return 1;
    }
    reg = &mock.dwc[offset / 4u];
    if (offset == SM8150_USB_DWC3_DCTL &&
        (*reg & SM8150_USB_DWC3_DCTL_CSFTRST) != 0u) {
        *reg &= ~SM8150_USB_DWC3_DCTL_CSFTRST;
    }
    *value = *reg;
    return 0;
}

static int dwc_write(uint32_t offset, uint32_t value)
{
    uint32_t *reg;

    mock.writes++;
    if (mock.write_fail_at != 0 && mock.writes == mock.write_fail_at) {
        return 1;
    }
    if ((offset & 3u) != 0u || offset + 4u > SM8150_USB_DWC3_SIZE) {
        return 1;
    }
    if (offset == SM8150_USB_DWC3_GEVNTCOUNT(0u)) {
        mock.gevent_count = 0u;
        return 0;
    }
    reg = &mock.dwc[offset / 4u];
    *reg = value;
    if (is_depcmd_offset(offset)) {
        uint32_t ep = (offset - SM8150_USB_DWC3_DEP_BASE(0u)) / 0x10u;
        uint32_t cmd = value & 0x0fu;
        uint32_t base = SM8150_USB_DWC3_DEP_BASE(ep);

        if (ep < SM8150_USB_XFER_MAX_PHYSICAL_EP) {
            if (cmd == SM8150_USB_DWC3_DEPCMD_SETEPCONFIG) {
                mock.setepcfg_count[ep]++;
            } else if (cmd == SM8150_USB_DWC3_DEPCMD_DEPSTARTCFG) {
                mock.depstartcfg_count++;
                mock.depstartcfg_param =
                    (value >> SM8150_USB_XFER_DEPCMD_PARAM_SHIFT) & 0x7fu;
            } else if (cmd == SM8150_USB_XFER_DEPCMD_SETSTALL) {
                mock.setstall_count++;
            } else if (cmd == SM8150_USB_XFER_DEPCMD_STARTTRANSFER) {
                uint64_t pa = ((uint64_t)mock.dwc[(base +
                                                   SM8150_USB_DWC3_DEPCMDPAR0) /
                                                  4u]
                               << 32) |
                              mock.dwc[(base + SM8150_USB_DWC3_DEPCMDPAR1) / 4u];
                mock.start_count[ep]++;
                mock.last_trb_pa[ep] = pa;
            }
        }
        if (mock.ep_cmd_stuck) {
            *reg = value;
        } else {
            *reg = (value & ~SM8150_USB_XFER_DEPCMD_CMDACT) |
                   ((mock.ep_cmd_status & SM8150_USB_XFER_DEPCMD_STATUS_MASK)
                    << SM8150_USB_XFER_DEPCMD_STATUS_SHIFT);
        }
        return 0;
    }
    return 0;
}

static int usb_mmio_read(void *ctx, uint32_t address, uint32_t *value)
{
    (void)ctx;
    if (address < SM8150_USB_DWC3_BASE ||
        address - SM8150_USB_DWC3_BASE >= SM8150_USB_DWC3_SIZE) {
        return 1;
    }
    return dwc_read(address - SM8150_USB_DWC3_BASE, value) == 0 ? 0 : 1;
}

static int usb_mmio_write(void *ctx, uint32_t address, uint32_t value)
{
    (void)ctx;
    if (address < SM8150_USB_DWC3_BASE ||
        address - SM8150_USB_DWC3_BASE >= SM8150_USB_DWC3_SIZE) {
        return 1;
    }
    return dwc_write(address - SM8150_USB_DWC3_BASE, value) == 0 ? 0 : 1;
}

static int xfer_read(void *ctx, uint32_t offset, uint32_t *value)
{
    (void)ctx;
    return dwc_read(offset, value) == 0 ? 0 : 1;
}

static int xfer_write(void *ctx, uint32_t offset, uint32_t value)
{
    (void)ctx;
    return dwc_write(offset, value) == 0 ? 0 : 1;
}

static int usb_delay(void *ctx, uint32_t microseconds)
{
    (void)ctx;
    (void)microseconds;
    mock.delay_calls++;
    return 0;
}

static int usb_reset_controller(void *ctx, const char *reset_name)
{
    (void)ctx;
    mock.reset_calls++;
    return reset_name != NULL &&
                   strcmp(reset_name, SM8150_USB_RESET_NAME) == 0
               ? 0
               : 1;
}

static int usb_phy_init(void *ctx, const struct sm8150_usb_phy_config *config)
{
    (void)ctx;
    (void)config;
    mock.phy_calls++;
    return 0;
}

static int xfer_dma_flush(void *ctx, uint64_t pa, size_t size)
{
    (void)ctx;
    (void)pa;
    (void)size;
    return 0;
}

static void reset_mock(void)
{
    memset(&mock, 0, sizeof(mock));
}

static int setup_clock(void)
{
    struct sm8150_clock_rpmh_backend backend;

    mock.cmd_db_size = build_cmd_db(mock.cmd_db, sizeof(mock.cmd_db));
    if (mock.cmd_db_size == 0u) {
        return 0;
    }
    memset(&backend, 0, sizeof(backend));
    backend.ctx = &mock;
    backend.mmio_read32 = clock_read;
    backend.mmio_write32 = clock_write;
    backend.delay_us = clock_delay;
    backend.rpmh_send = clock_send;
    backend.cmd_db = mock.cmd_db;
    backend.cmd_db_size = mock.cmd_db_size;
    return sm8150_clock_rpmh_init(&backend) == SM8150_CLOCK_RPMH_OK;
}

static struct sm8150_usb_ecm_identity identity_fixture(void)
{
    struct sm8150_usb_ecm_identity identity;

    memset(&identity, 0, sizeof(identity));
    identity.bcd_usb = SM8150_USB_ECM_BCD_USB;
    identity.id_vendor = 0x0525u;
    identity.id_product = 0xa4a1u;
    identity.bcd_device = 0x0100u;
    identity.i_mac = 1u;
    identity.config_attributes = SM8150_USB_ECM_CONFIG_ATT_ONE;
    identity.config_max_power = 0x32u;
    memcpy(identity.mac, local_mac, sizeof(local_mac));
    return identity;
}

static int init_fixture(void)
{
    struct sm8150_usb_backend usb_backend;
    struct sm8150_usb_ecm_identity identity = identity_fixture();

    reset_mock();
    mock.dwc[SM8150_USB_DWC3_GSNPSID / 4u] = 0x5533320au;
    mock.dwc[SM8150_USB_DWC3_GHWPARAMS0 / 4u] = 2u;
    if (!setup_clock()) {
        return 0;
    }
    memset(&usb_backend, 0, sizeof(usb_backend));
    usb_backend.ctx = &mock;
    usb_backend.mmio_read32 = usb_mmio_read;
    usb_backend.mmio_write32 = usb_mmio_write;
    usb_backend.delay_us = usb_delay;
    usb_backend.reset_controller = usb_reset_controller;
    usb_backend.phy_init = usb_phy_init;
    usb_backend.event_buffer_dma = dma_pa + SM8150_USB_XFER_DMA_EVENT_OFFSET;
    if (sm8150_usb_init(&usb_backend) != SM8150_USB_OK) {
        return 0;
    }
    memset(&xfer_hw, 0, sizeof(xfer_hw));
    xfer_hw.ctx = &mock;
    xfer_hw.read32 = xfer_read;
    xfer_hw.write32 = xfer_write;
    xfer_hw.delay_us = usb_delay;
    xfer_hw.dma_flush = xfer_dma_flush;
    xfer_hw.dma_invalidate = xfer_dma_flush;
    memset(&xfer, 0, sizeof(xfer));
    return sm8150_usb_xfer_init(&xfer, &xfer_hw, dma_buffer, dma_pa,
                                &identity) == SM8150_USB_XFER_OK;
}

static struct sm8150_usb_trb *trb_at(uint32_t offset)
{
    return (struct sm8150_usb_trb *)(void *)(dma_buffer + offset);
}

static uint32_t ep_event(uint32_t ep, uint32_t event, uint32_t status)
{
    return ((ep & 0x1fu) << SM8150_USB_XFER_DEPEVT_EP_SHIFT) |
           ((event & 0xfu) << SM8150_USB_XFER_DEPEVT_EVENT_SHIFT) |
           ((status & 0xfu) << SM8150_USB_XFER_DEPEVT_STATUS_SHIFT);
}

static uint32_t dev_event(uint32_t type, uint32_t info)
{
    return SM8150_USB_XFER_EVENT_IS_DEVSPEC |
           ((type & SM8150_USB_XFER_EVENT_TYPE_MASK)
            << SM8150_USB_XFER_EVENT_TYPE_SHIFT) |
           ((info & SM8150_USB_XFER_EVENT_INFO_MASK)
            << SM8150_USB_XFER_EVENT_INFO_SHIFT);
}

static void inject_event(uint32_t raw)
{
    uint8_t *slot = dma_buffer + SM8150_USB_XFER_DMA_EVENT_OFFSET +
                    xfer.event_lpos;
    put_le32(slot, raw);
    mock.gevent_count = 4u;
}

static void poll_ok(const char *defect)
{
    enum sm8150_usb_xfer_status status = sm8150_usb_xfer_poll(&xfer);
    if (status != SM8150_USB_XFER_OK) {
        fprintf(stderr, "FAIL: poll failed (%d) while checking %s\n",
                (int)status, defect);
        failures++;
    }
}

static void setup_packet(uint8_t bm, uint8_t req, uint16_t value,
                         uint16_t index, uint16_t length)
{
    uint8_t *slot = dma_buffer + SM8150_USB_XFER_DMA_EP0_TRB_OFFSET +
                    (uint32_t)xfer.ep0_active_trb *
                        SM8150_USB_XFER_TRB_SIZE;

    slot[0] = bm;
    slot[1] = req;
    put_le16(slot + 2u, value);
    put_le16(slot + 4u, index);
    put_le16(slot + 6u, length);
}

static void deliver_setup(uint8_t bm, uint8_t req, uint16_t value,
                          uint16_t index, uint16_t length,
                          const char *defect)
{
    setup_packet(bm, req, value, index, length);
    inject_event(ep_event(SM8150_USB_XFER_PHYS_EP0_OUT,
                          SM8150_USB_XFER_DEPEVT_XFERCOMPLETE, 0u));
    poll_ok(defect);
}

static void complete_ep0_data(const char *defect)
{
    uint32_t offset = SM8150_USB_XFER_DMA_EP0_TRB_OFFSET +
                      (uint32_t)xfer.ep0_active_trb *
                          SM8150_USB_XFER_TRB_SIZE;
    struct sm8150_usb_trb *trb = trb_at(offset);

    trb->size = 0u;
    inject_event(ep_event(xfer.ep0_active_endpoint,
                          SM8150_USB_XFER_DEPEVT_XFERCOMPLETE, 0u));
    poll_ok(defect);
}

static void complete_ep0_status(uint32_t physical_ep, const char *defect)
{
    inject_event(ep_event(physical_ep, SM8150_USB_XFER_DEPEVT_XFERCOMPLETE,
                          0u));
    poll_ok(defect);
}

static void status_nrdy(uint32_t physical_ep, const char *defect)
{
    inject_event(ep_event(physical_ep, SM8150_USB_XFER_DEPEVT_XFERNOTREADY,
                          SM8150_USB_XFER_DEPEVT_STATUS_CONTROL_STATUS));
    poll_ok(defect);
}

static uint8_t *ep0_data(void)
{
    return dma_buffer + SM8150_USB_XFER_DMA_EP0_DATA_OFFSET;
}

static int rx_seen;
static uint8_t rx_copy[SM8150_USB_ECM_FRAME_MAX];
static size_t rx_copy_len;

static int rx_callback(void *ctx, const uint8_t *frame, size_t length)
{
    (void)ctx;
    rx_seen++;
    if (length <= sizeof(rx_copy)) {
        memcpy(rx_copy, frame, length);
        rx_copy_len = length;
    }
    return 0;
}

static int test_baseline(void)
{
    const struct sm8150_usb_xfer_stats *stats;
    struct sm8150_usb_log_config log_config;
    uint8_t log_frame[SM8150_USB_LOG_MAX_FRAME_SIZE];
    size_t log_len = 0u;
    static const uint8_t log_payload[] = "bringup: ready\n";
    struct sm8150_usb_trb *trb;
    uint8_t *buffer;

    if (!init_fixture()) {
        return 0;
    }
    stats = sm8150_usb_xfer_stats(&xfer);
    check(stats != NULL, "stats pointer must be available");
    check(xfer.initialized && xfer.ecm.initialized &&
              xfer.connected == false && xfer.ecm.configured == false,
          "xfer init must start unconnected and initialized");
    check(mock.start_count[0] == 1 &&
              mock.last_trb_pa[0] ==
                  dma_pa + SM8150_USB_XFER_DMA_EP0_TRB_OFFSET,
          "xfer init must arm EP0 SETUP TRB via STARTTRANSFER");
    trb = trb_at(SM8150_USB_XFER_DMA_EP0_TRB_OFFSET);
    check(trb->bpl == (uint32_t)(dma_pa + SM8150_USB_XFER_DMA_EP0_TRB_OFFSET) &&
              trb->bph == (uint32_t)(dma_pa >> 32) &&
              trb->size == SM8150_USB_XFER_EP0_SETUP_LEN &&
              (trb->ctrl & SM8150_USB_XFER_TRB_CTRL_HWO) != 0u &&
              (trb->ctrl & SM8150_USB_XFER_TRB_CTRL_IOC) != 0u &&
              (trb->ctrl & SM8150_USB_XFER_TRB_CTRL_LST) != 0u &&
              (trb->ctrl & (0x3fu << 4)) == SM8150_USB_XFER_TRBCTL_CONTROL_SETUP,
          "initial EP0 SETUP TRB fields/flags mismatch");

    /* Device RESET (type 1) resets address/config and re-arms setup. */
    mock.dwc[SM8150_USB_DWC3_DCFG / 4u] = 0x7fu << 3;
    mock.start_count[0] = 0;
    inject_event(dev_event(SM8150_USB_XFER_DEV_EVT_RESET, 0u));
    poll_ok("device reset event");
    check(stats->device_resets == 1u && xfer.connected &&
              (mock.dwc[SM8150_USB_DWC3_DCFG / 4u] &
               SM8150_USB_XFER_DCFG_DEVADDR_MASK) == 0u &&
              mock.start_count[0] == 1,
          "RESET must clear DCFG address and arm EP0 setup");
    mock.dwc[SM8150_USB_DWC3_DSTS / 4u] = 0u;
    inject_event(dev_event(SM8150_USB_XFER_DEV_EVT_CONNECT_DONE, 0u));
    poll_ok("connect done event");
    check(stats->connect_done == 1u && stats->last_speed == 0u,
          "CONNECT_DONE must record high-speed DSTS");

    /* GET_DESCRIPTOR(device): setup -> data IN -> status OUT. */
    mock.start_count[1] = 0;
    deliver_setup(0x80u, SM8150_USB_XFER_USB_REQ_GET_DESCRIPTOR, 0x0100u,
                  0u, 64u, "GET_DESCRIPTOR device");
    check(stats->ep0_setups == 1u && stats->ep0_requests_ok == 1u &&
              xfer.ep0_state == 2u && xfer.ep0_active_endpoint == 1u &&
              mock.start_count[1] == 1,
          "device descriptor request must start EP0 IN data stage");
    trb = trb_at(SM8150_USB_XFER_DMA_EP0_TRB_OFFSET +
                 (uint32_t)xfer.ep0_active_trb *
                     SM8150_USB_XFER_TRB_SIZE);
    check(trb->size == 18u &&
              trb->bpl ==
                  (uint32_t)(dma_pa + SM8150_USB_XFER_DMA_EP0_DATA_OFFSET) &&
              trb->bph == (uint32_t)(dma_pa >> 32) &&
              (trb->ctrl & (0x3fu << 4)) == SM8150_USB_XFER_TRBCTL_CONTROL_DATA,
          "EP0 data TRB must point to 18-byte device descriptor");
    check(ep0_data()[0] == 18u && ep0_data()[1] == 0x01u &&
              get_le16(ep0_data() + 2u) == 0x0200u &&
              ep0_data()[7] == 64u &&
              get_le16(ep0_data() + 8u) == 0x0525u &&
              get_le16(ep0_data() + 10u) == 0xa4a1u,
          "device descriptor data mismatch");
    inject_event(ep_event(1u, SM8150_USB_XFER_DEPEVT_XFERNOTREADY,
                          SM8150_USB_XFER_DEPEVT_STATUS_CONTROL_DATA));
    poll_ok("xfer not ready data ignored");
    check(xfer.ep0_state == 2u, "matching DATA NRDY must be ignored");
    complete_ep0_data("device descriptor data complete");
    check(stats->ep0_data_completed == 1u &&
              xfer.ep0_next_event == 2u,
          "DATA completion must wait for status NRDY");
    mock.start_count[0] = 0;
    status_nrdy(SM8150_USB_XFER_PHYS_EP0_OUT, "status NRDY");
    check(xfer.ep0_state == 3u && mock.start_count[0] == 1,
          "status NRDY must start STATUS3 TRB on EP0 OUT");
    trb = trb_at(SM8150_USB_XFER_DMA_EP0_TRB_OFFSET +
                 (uint32_t)xfer.ep0_active_trb *
                     SM8150_USB_XFER_TRB_SIZE);
    check(trb->size == 0u &&
              (trb->ctrl & (0x3fu << 4)) ==
                  SM8150_USB_XFER_TRBCTL_CONTROL_STATUS3 &&
              (trb->ctrl & SM8150_USB_XFER_TRB_CTRL_HWO) != 0u,
          "control IN status TRB must be zero-length STATUS3");
    mock.start_count[0] = 0;
    complete_ep0_status(0u, "device descriptor status complete");
    check(stats->ep0_status_completed == 1u && xfer.ep0_state == 1u &&
              mock.start_count[0] == 1,
          "status completion must return to setup and re-arm setup TRB");

    /* SET_ADDRESS writes DCFG and uses STATUS2 on EP0 IN. */
    deliver_setup(0x00u, SM8150_USB_XFER_USB_REQ_SET_ADDRESS, 7u, 0u, 0u,
                  "SET_ADDRESS");
    check(xfer.device_address == 7u &&
              xfer.device_state == 1u &&
              (mock.dwc[SM8150_USB_DWC3_DCFG / 4u] &
               SM8150_USB_XFER_DCFG_DEVADDR_MASK) == (7u << 3) &&
              xfer.ep0_next_event == 2u && stats->ep0_requests_ok == 2u,
          "SET_ADDRESS must program DCFG.DeviceAddress and wait status");
    mock.start_count[1] = 0;
    status_nrdy(1u, "SET_ADDRESS status NRDY");
    check(xfer.ep0_state == 3u && mock.start_count[1] == 1,
          "no-data control request status must use EP0 IN");
    trb = trb_at(SM8150_USB_XFER_DMA_EP0_TRB_OFFSET +
                 (uint32_t)xfer.ep0_active_trb *
                     SM8150_USB_XFER_TRB_SIZE);
    check((trb->ctrl & (0x3fu << 4)) ==
                  SM8150_USB_XFER_TRBCTL_CONTROL_STATUS2 &&
              trb->size == 0u,
          "two-stage control status TRB must be STATUS2");
    complete_ep0_status(1u, "SET_ADDRESS status complete");

    /* SET_CONFIGURATION enables ECM endpoints with resource index 2. */
    mock.depstartcfg_count = 0;
    mock.setepcfg_count[3] = 0;
    mock.setepcfg_count[4] = 0;
    mock.setepcfg_count[5] = 0;
    deliver_setup(0x00u, SM8150_USB_XFER_USB_REQ_SET_CONFIGURATION, 1u, 0u,
                  0u, "SET_CONFIGURATION 1");
    check(mock.depstartcfg_count == 1 && mock.depstartcfg_param == 2u &&
              mock.setepcfg_count[3] == 1 &&
              mock.setepcfg_count[4] == 1 &&
              mock.setepcfg_count[5] == 1 &&
              xfer.configured && xfer.device_state == 2u &&
              xfer.ecm.configured && xfer.ecm.data_alt == 0u,
          "SET_CONFIGURATION must reset resources (2) and enable ECM EPs");
    status_nrdy(1u, "SET_CONFIGURATION status NRDY");
    complete_ep0_status(1u, "SET_CONFIGURATION status complete");

    /* GET_DESCRIPTOR(config) returns the 88-byte descriptor. */
    deliver_setup(0x80u, SM8150_USB_XFER_USB_REQ_GET_DESCRIPTOR, 0x0200u,
                  0u, 255u, "GET_DESCRIPTOR config");
    check(xfer.ep0_state == 2u &&
              ep0_data()[0] == 9u && ep0_data()[1] == 0x02u &&
              get_le16(ep0_data() + 2u) ==
                  SM8150_USB_ECM_CONFIG_DESC_SIZE &&
              ep0_data()[4] == 2u && ep0_data()[5] == 1u,
          "config descriptor data mismatch");
    complete_ep0_data("config descriptor data complete");
    status_nrdy(0u, "config descriptor status NRDY");
    complete_ep0_status(0u, "config descriptor status complete");

    /* String descriptors: language 0 and runtime MAC index 1. */
    deliver_setup(0x80u, SM8150_USB_XFER_USB_REQ_GET_DESCRIPTOR, 0x0300u,
                  0u, 255u, "GET_DESCRIPTOR string 0");
    check(xfer.ep0_state == 2u && ep0_data()[0] == 4u &&
              ep0_data()[1] == 0x03u && ep0_data()[2] == 0x09u &&
              ep0_data()[3] == 0x04u,
          "language string descriptor mismatch");
    complete_ep0_data("lang string data complete");
    status_nrdy(0u, "lang string status NRDY");
    complete_ep0_status(0u, "lang string status complete");
    deliver_setup(0x80u, SM8150_USB_XFER_USB_REQ_GET_DESCRIPTOR, 0x0301u,
                  0x0409u, 255u, "GET_DESCRIPTOR MAC string");
    check(xfer.ep0_state == 2u && ep0_data()[0] == 26u &&
              ep0_data()[1] == 0x03u &&
              ep0_data()[2] == '0' && ep0_data()[3] == 0u &&
              ep0_data()[24] == 'E' && ep0_data()[25] == 0u,
          "MAC string descriptor mismatch");
    complete_ep0_data("MAC string data complete");
    status_nrdy(0u, "MAC string status NRDY");
    complete_ep0_status(0u, "MAC string status complete");

    /* SET_INTERFACE(data,1) queues notifications and arms bulk OUT. */
    mock.start_count[3] = 0;
    mock.start_count[4] = 0;
    deliver_setup(0x01u, SM8150_USB_XFER_USB_REQ_SET_INTERFACE, 1u, 1u, 0u,
                  "SET_INTERFACE data 1");
    check(xfer.ecm.data_alt == 1u && mock.start_count[3] == 1 &&
              mock.start_count[4] == 1 &&
              xfer.trb_in_flight[3] && xfer.trb_in_flight[4],
          "SET_INTERFACE alt1 must queue notify and arm bulk OUT");
    buffer = dma_buffer + SM8150_USB_XFER_DMA_NOTIFY_BUF_OFFSET;
    check(buffer[0] == 0xa1u && buffer[1] == 0x00u &&
              get_le16(buffer + 2u) == 1u &&
              get_le16(buffer + 4u) == 0u &&
              get_le16(buffer + 6u) == 0u,
          "first notification must be NETWORK_CONNECTION(1)");
    status_nrdy(1u, "SET_INTERFACE status NRDY");
    complete_ep0_status(1u, "SET_INTERFACE status complete");
    mock.start_count[3] = 0;
    inject_event(ep_event(3u, SM8150_USB_XFER_DEPEVT_XFERCOMPLETE, 0u));
    poll_ok("notify complete 1");
    check(mock.start_count[3] == 1 && stats->notify_completed == 1u &&
              xfer.notify_in_flight,
          "notify completion must start speed-change notification");
    buffer = dma_buffer + SM8150_USB_XFER_DMA_NOTIFY_BUF_OFFSET;
    check(buffer[0] == 0xa1u && buffer[1] == 0x2au &&
              get_le16(buffer + 2u) == 0u &&
              get_le16(buffer + 6u) == 8u &&
              get_le32(buffer + 8u) == SM8150_USB_ECM_HS_BITRATE_BPS &&
              get_le32(buffer + 12u) == SM8150_USB_ECM_HS_BITRATE_BPS,
          "second notification must be SPEED_CHANGE(425984000)");
    mock.start_count[3] = 0;
    inject_event(ep_event(3u, SM8150_USB_XFER_DEPEVT_XFERCOMPLETE, 0u));
    poll_ok("notify complete 2");
    check(stats->notify_completed == 2u && !xfer.notify_in_flight &&
              mock.start_count[3] == 0,
          "notification sequence must finish after speed change");

    /* CDC SET_ETHERNET_PACKET_FILTER class request. */
    deliver_setup(0x21u, SM8150_USB_ECM_SET_ETHERNET_PACKET_FILTER, 0x0fu,
                  0u, 0u, "SET_ETHERNET_PACKET_FILTER");
    check(xfer.ecm.packet_filter == 0x0fu && xfer.ep0_next_event == 2u,
          "CDC packet filter class request must update filter");
    status_nrdy(1u, "class request status NRDY");
    complete_ep0_status(1u, "class request status complete");

    /* Unsupported GET_DESCRIPTOR type stalls EP0 and re-arms setup. */
    mock.setstall_count = 0;
    mock.start_count[0] = 0;
    deliver_setup(0x80u, SM8150_USB_XFER_USB_REQ_GET_DESCRIPTOR, 0x0600u,
                  0u, 10u, "unsupported descriptor");
    check(mock.setstall_count == 1 && stats->ep0_stalls == 1u &&
              mock.start_count[0] == 1 && xfer.ep0_state == 1u,
          "unsupported request must SETSTALL EP0 and restart setup");

    /* Bulk OUT RX frame delivery and callback. */
    sm8150_usb_xfer_set_rx_callback(&xfer, rx_callback, NULL);
    rx_seen = 0;
    rx_copy_len = 0u;
    {
        uint8_t frame[60];

        memset(frame, 0, sizeof(frame));
        memcpy(frame, local_mac, 6u);
        memcpy(frame + 6u, peer_mac, 6u);
        frame[12] = 0x08u;
        frame[13] = 0x00u;
        frame[14] = 0x45u;
        frame[59] = 0x5au;
        memcpy(dma_buffer + SM8150_USB_XFER_DMA_BULK_OUT_OFFSET, frame,
               sizeof(frame));
        trb = trb_at(SM8150_USB_XFER_DMA_BULK_OUT_TRB_OFFSET);
        trb->size = SM8150_USB_XFER_DMA_BULK_BUF_SIZE - (uint32_t)sizeof(frame);
        mock.start_count[4] = 0;
        inject_event(ep_event(4u, SM8150_USB_XFER_DEPEVT_XFERCOMPLETE, 0u));
        poll_ok("bulk OUT complete");
        check(rx_seen == 1 && rx_copy_len == 60u &&
                  memcmp(rx_copy, frame, 60u) == 0 &&
                  stats->rx_delivered == 1u &&
                  mock.start_count[4] == 1,
              "bulk OUT frame must be delivered and RX re-armed");
    }

    /* Bulk IN log UDP 5140 frame and completion. */
    check(sm8150_usb_log_default_config(local_mac, peer_mac, &log_config) ==
              SM8150_USB_OK,
          "log config must accept runtime MACs");
    check(sm8150_usb_log_build_frame(&log_config, log_payload,
                                     sizeof(log_payload) - 1u, log_frame,
                                     sizeof(log_frame), &log_len) ==
              SM8150_USB_OK,
          "log frame fixture must build");
    mock.start_count[5] = 0;
    check(sm8150_usb_xfer_tx_ecm(&xfer, log_frame, log_len) ==
              SM8150_USB_XFER_OK,
          "bulk IN log frame TX must start");
    check(mock.start_count[5] == 1 && stats->tx_frames == 1u &&
              memcmp(dma_buffer + SM8150_USB_XFER_DMA_BULK_IN_OFFSET,
                     log_frame, log_len) == 0,
          "TX buffer must contain log frame");
    trb = trb_at(SM8150_USB_XFER_DMA_BULK_IN_TRB_OFFSET);
    check(trb->size == (uint32_t)log_len &&
              trb->bpl ==
                  (uint32_t)(dma_pa + SM8150_USB_XFER_DMA_BULK_IN_OFFSET) &&
              (trb->ctrl & (0x3fu << 4)) == SM8150_USB_XFER_TRBCTL_NORMAL &&
              (trb->ctrl & SM8150_USB_XFER_TRB_CTRL_IOC) != 0u,
          "bulk IN TRB mismatch");
    check(sm8150_usb_xfer_tx_ecm(&xfer, log_frame, log_len) ==
              SM8150_USB_XFER_ERR_BUSY,
          "second TX while first is in flight must return BUSY");
    inject_event(ep_event(5u, SM8150_USB_XFER_DEPEVT_XFERCOMPLETE, 0u));
    poll_ok("bulk IN complete");
    check(stats->tx_completed == 1u &&
              !xfer.trb_in_flight[SM8150_USB_XFER_PHYS_BULK_IN],
          "bulk IN completion must clear in-flight state");

    /* ZLP framing on a 512-byte ECM frame (42+470). */
    {
        uint8_t big_log[470];

        memset(big_log, 0x41u, sizeof(big_log));
        check(sm8150_usb_log_build_frame(&log_config, big_log,
                                         sizeof(big_log), log_frame,
                                         sizeof(log_frame), &log_len) ==
                  SM8150_USB_OK &&
                  log_len == 512u,
              "470-byte payload must yield a 512-byte frame");
        mock.start_count[5] = 0;
        check(sm8150_usb_xfer_tx_ecm(&xfer, log_frame, log_len) ==
                  SM8150_USB_XFER_OK,
              "512-byte frame TX must start");
        trb = trb_at(SM8150_USB_XFER_DMA_BULK_IN_TRB_OFFSET);
        check(mock.start_count[5] == 1 && trb->size == 512u,
              "first chunk must be 512 bytes");
        mock.start_count[5] = 0;
        inject_event(ep_event(5u, SM8150_USB_XFER_DEPEVT_XFERCOMPLETE, 0u));
        poll_ok("512-byte frame complete");
        check(mock.start_count[5] == 1 && stats->tx_zlp == 1u &&
                  trb_at(SM8150_USB_XFER_DMA_BULK_IN_TRB_OFFSET)->size == 0u,
              "exact max-packet multiple must send a zero-length ZLP TRB");
        inject_event(ep_event(5u, SM8150_USB_XFER_DEPEVT_XFERCOMPLETE, 0u));
        poll_ok("ZLP complete");
        check(!xfer.trb_in_flight[SM8150_USB_XFER_PHYS_BULK_IN] &&
                  !xfer.bulk_in_zlp_pending,
              "ZLP completion must finish transfer");
    }

    /* Disconnect clears state and rejects TX. */
    inject_event(dev_event(SM8150_USB_XFER_DEV_EVT_DISCONNECT, 0u));
    poll_ok("disconnect");
    check(!xfer.connected && !xfer.ecm.configured &&
              stats->device_disconnects == 1u &&
              sm8150_usb_xfer_tx_ecm(&xfer, log_frame, log_len) ==
                  SM8150_USB_XFER_ERR_INVALID_STATE,
          "disconnect must clear connected/configured state");
    return 1;
}

static int test_failures(void)
{
    struct sm8150_usb_xfer_hw bad_hw = xfer_hw;
    struct sm8150_usb_ecm_identity identity = identity_fixture();
    struct sm8150_usb_xfer_state state;

    if (!init_fixture()) {
        return 0;
    }
    /* Event count validation. */
    mock.gevent_count = 2u;
    check(sm8150_usb_xfer_poll(&xfer) == SM8150_USB_XFER_OK &&
              mock.gevent_count == 2u,
          "GEVNTCOUNT mask must mask low two bits and skip empty count");
    mock.gevent_count = SM8150_USB_XFER_DMA_SIZE;
    check(sm8150_usb_xfer_poll(&xfer) == SM8150_USB_XFER_ERR_PROTOCOL,
          "oversized event count must be rejected");
    mock.gevent_count = 0u;

    /* Unknown/invalid device event is counted but does not fail poll. */
    {
        uint32_t errors_before =
            sm8150_usb_xfer_stats(&xfer)->errors;

        inject_event(dev_event(15u, 0u));
        poll_ok("unknown device event");
        check(sm8150_usb_xfer_stats(&xfer)->errors == errors_before + 1u,
              "unknown device event must increment error counter");
    }

    /* MMIO read failure in poll propagates. */
    mock.gevent_count = 4u;
    mock.read_fail_at = mock.reads + 1;
    check(sm8150_usb_xfer_poll(&xfer) == SM8150_USB_XFER_ERR_MMIO,
          "event count MMIO read failure must propagate");
    mock.read_fail_at = 0;
    mock.gevent_count = 0u;

    /* Endpoint command error propagation. */
    xfer.connected = true;
    xfer.device_state = 2u;
    check(sm8150_usb_ecm_set_configuration(&xfer.ecm, 1u) == SM8150_USB_OK &&
              sm8150_usb_ecm_set_interface(&xfer.ecm, 1u, 1u) ==
                  SM8150_USB_OK,
          "ECM fixture setup failed");
    xfer.configured = true;
    {
        uint8_t frame[SM8150_USB_ECM_FRAME_MIN];
        uint8_t short_frame[10];
        struct sm8150_usb_log_config config;

        memset(frame, 0, sizeof(frame));
        memcpy(frame, peer_mac, 6u);
        memcpy(frame + 6u, local_mac, 6u);
        frame[12] = 0x08u;
        frame[13] = 0x00u;
        memset(short_frame, 0, sizeof(short_frame));
        check(sm8150_usb_log_default_config(local_mac, peer_mac, &config) ==
                  SM8150_USB_OK,
              "log config fixture failed");
        mock.ep_cmd_status = 2u;
        check(sm8150_usb_xfer_tx_ecm(&xfer, frame, sizeof(frame)) ==
                  SM8150_USB_XFER_ERR_ENDPOINT,
              "STARTTRANSFER command status must propagate");
        mock.ep_cmd_status = 0u;
        check(sm8150_usb_xfer_tx_ecm(&xfer, short_frame,
                                     sizeof(short_frame)) ==
                  SM8150_USB_XFER_ERR_FRAME_TOO_SHORT,
              "short ECM frame must be rejected");
    }

    /* Init argument errors. */
    check(sm8150_usb_xfer_init(NULL, &xfer_hw, dma_buffer, dma_pa,
                               &identity) ==
              SM8150_USB_XFER_ERR_INVALID_ARGUMENT,
          "NULL state must be rejected");
    bad_hw.dma_flush = NULL;
    check(sm8150_usb_xfer_init(&state, &bad_hw, dma_buffer, dma_pa,
                               &identity) ==
              SM8150_USB_XFER_ERR_INVALID_ARGUMENT,
          "missing dma_flush callback must be rejected");
    check(sm8150_usb_xfer_init(&state, &xfer_hw, dma_buffer,
                               dma_pa + 4u, &identity) ==
              SM8150_USB_XFER_ERR_INVALID_ARGUMENT,
          "unaligned DMA address must be rejected");
    {
        struct sm8150_usb_ecm_identity bad_identity = identity;

        memset(bad_identity.mac, 0, sizeof(bad_identity.mac));
        check(sm8150_usb_xfer_init(&state, &xfer_hw, dma_buffer, dma_pa,
                                   &bad_identity) ==
                  SM8150_USB_XFER_ERR_CONFIG,
              "all-zero runtime MAC must be rejected by ECM init");
    }
    check(sm8150_usb_xfer_tx_ecm(NULL, (const uint8_t *)"x", 1u) ==
              SM8150_USB_XFER_ERR_INVALID_ARGUMENT,
          "NULL state TX must be rejected");
    sm8150_usb_xfer_deinit(&xfer);
    check(sm8150_usb_xfer_poll(&xfer) == SM8150_USB_XFER_ERR_NOT_INITIALIZED,
          "poll after deinit must fail");
    return 1;
}

int main(void)
{
    check(test_baseline(), "baseline fixture setup failed");
    check(test_failures(), "failure fixture setup failed");
    if (failures != 0) {
        return 1;
    }
    printf("sm8150_usb_xfer_host: all checks passed\n");
    return 0;
}
