/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for the SM8150/raphael USB glue orchestration
 * (sm8150_usb_glue.c) with synthetic MMIO/DMA/control transfers and the
 * real raphael kernel-log ring/sink.
 *
 * These checks catch:
 *   - missing window mapping / reset / GDSC power-on / CXO vote / DMA
 *     allocation ordering or failure propagation;
 *   - HS PHY and DWC3 core init not bound to the glue callbacks;
 *   - runtime MAC injection bypass, invalid MAC acceptance or MAC leakage
 *     into the log frame/descriptor;
 *   - kernel-log UDP 5140 sink not flushing queued boot milestones, wrong
 *     frame/MAC/IP/port/payload bytes, busy-sink retry loss or flush before
 *     ECM data altsetting 1 is active;
 *   - cleanup not releasing DMA/sink, repeated start acceptance or operation
 *     after stop.
 */
#include <stdio.h>
#include <string.h>

#include "raphael_kernel_log.h"
#include "sm8150_clock_rpmh.h"
#include "sm8150_usb.h"
#include "sm8150_usb_glue.h"
#include "sm8150_usb_ifnet.h"

struct mock {
    uint32_t gcc[SM8150_CLOCK_GCC_SIZE / 4u];
    uint32_t dwc[SM8150_USB_DWC3_SIZE / 4u];
    uint32_t phy[SM8150_USB_HS_PHY_SIZE / 4u];
    uint8_t cmd_db[256];
    size_t cmd_db_size;
    uint32_t gevent_count;
    uint32_t dummy_mapping;
    int map_calls;
    int map_fail_at;
    int read_calls;
    int write_calls;
    uint32_t fail_read_addr;
    uint32_t fail_write_addr;
    int delay_calls;
    int dma_alloc_calls;
    bool dma_alloc_fail;
    int dma_free_calls;
    int flush_calls;
    int invalidate_calls;
    int phy_power_calls;
    int start_count[SM8150_USB_XFER_MAX_PHYSICAL_EP];
    uint64_t last_trb_pa[SM8150_USB_XFER_MAX_PHYSICAL_EP];
    int setepcfg_count[SM8150_USB_XFER_MAX_PHYSICAL_EP];
    int setstall_count;
    int depstartcfg_count;
    uint32_t depstartcfg_param;
    int rpmh_sends;
    bool gdsc_never_ready;
};

static struct mock mock;
static uint8_t dma_buffer[SM8150_USB_XFER_DMA_SIZE] __attribute__((aligned(4096)));
static const uint64_t dma_pa = 0x30000000ull;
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

static bool is_depcmd_offset(uint32_t offset)
{
    uint32_t cmd0 = SM8150_USB_DWC3_DEP_BASE(0u) + SM8150_USB_DWC3_DEPCMD;

    if (offset < cmd0) {
        return false;
    }
    return ((offset - cmd0) % 0x10u) == 0u;
}

static int mock_read32(void *ctx, uint32_t address, uint32_t *value)
{
    (void)ctx;
    mock.read_calls++;
    if (mock.fail_read_addr != 0u && address == mock.fail_read_addr) {
        return 1;
    }
    if (value == NULL) {
        return 1;
    }
    if (address >= SM8150_USB_DWC3_BASE &&
        address - SM8150_USB_DWC3_BASE < SM8150_USB_DWC3_SIZE) {
        uint32_t offset = address - SM8150_USB_DWC3_BASE;
        uint32_t *reg;

        if ((offset & 3u) != 0u) {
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
        reg = &mock.dwc[offset / 4u];
        if (offset == SM8150_USB_DWC3_DCTL &&
            (*reg & SM8150_USB_DWC3_DCTL_CSFTRST) != 0u) {
            *reg &= ~SM8150_USB_DWC3_DCTL_CSFTRST;
        }
        *value = *reg;
        return 0;
    }
    if (address >= SM8150_USB_HS_PHY_BASE &&
        address - SM8150_USB_HS_PHY_BASE < SM8150_USB_HS_PHY_SIZE) {
        uint32_t offset = address - SM8150_USB_HS_PHY_BASE;

        if ((offset & 3u) != 0u) {
            return 1;
        }
        *value = mock.phy[offset / 4u];
        return 0;
    }
    if (address >= SM8150_CLOCK_GCC_BASE &&
        address - SM8150_CLOCK_GCC_BASE < SM8150_CLOCK_GCC_SIZE) {
        uint32_t offset = address - SM8150_CLOCK_GCC_BASE;
        uint32_t *reg;

        if ((offset & 3u) != 0u) {
            return 1;
        }
        if ((offset == 0xf01cu || offset == 0xf034u) &&
            (mock.gcc[offset / 4u] & 1u) != 0u) {
            mock.gcc[offset / 4u] &= ~1u;
        }
        if (offset == SM8150_USB_GLUE_GDSC_GDSCR_OFFSET +
                          SM8150_USB_GLUE_GDSC_CFG_OFFSET &&
            mock.gdsc_never_ready) {
            mock.gcc[offset / 4u] &=
                ~SM8150_USB_GLUE_GDSC_POWER_UP_COMPLETE;
        }
        reg = &mock.gcc[offset / 4u];
        *value = *reg;
        return 0;
    }
    return 1;
}

static int mock_write32(void *ctx, uint32_t address, uint32_t value)
{
    (void)ctx;
    mock.write_calls++;
    if (mock.fail_write_addr != 0u && address == mock.fail_write_addr) {
        return 1;
    }
    if (address >= SM8150_USB_DWC3_BASE &&
        address - SM8150_USB_DWC3_BASE < SM8150_USB_DWC3_SIZE) {
        uint32_t offset = address - SM8150_USB_DWC3_BASE;
        uint32_t *reg;

        if ((offset & 3u) != 0u) {
            return 1;
        }
        if (offset == SM8150_USB_DWC3_GEVNTCOUNT(0u)) {
            mock.gevent_count = 0u;
            return 0;
        }
        reg = &mock.dwc[offset / 4u];
        *reg = value;
        if (is_depcmd_offset(offset)) {
            uint32_t ep =
                (offset - SM8150_USB_DWC3_DEP_BASE(0u)) / 0x10u;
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
                    uint64_t pa =
                        ((uint64_t)mock.dwc[(base +
                                             SM8150_USB_DWC3_DEPCMDPAR0) /
                                            4u]
                         << 32) |
                        mock.dwc[(base + SM8150_USB_DWC3_DEPCMDPAR1) / 4u];
                    mock.start_count[ep]++;
                    mock.last_trb_pa[ep] = pa;
                }
            }
            *reg = value & ~SM8150_USB_XFER_DEPCMD_CMDACT;
        }
        return 0;
    }
    if (address >= SM8150_USB_HS_PHY_BASE &&
        address - SM8150_USB_HS_PHY_BASE < SM8150_USB_HS_PHY_SIZE) {
        uint32_t offset = address - SM8150_USB_HS_PHY_BASE;

        if ((offset & 3u) != 0u) {
            return 1;
        }
        mock.phy[offset / 4u] = value;
        return 0;
    }
    if (address >= SM8150_CLOCK_GCC_BASE &&
        address - SM8150_CLOCK_GCC_BASE < SM8150_CLOCK_GCC_SIZE) {
        uint32_t offset = address - SM8150_CLOCK_GCC_BASE;

        if ((offset & 3u) != 0u) {
            return 1;
        }
        mock.gcc[offset / 4u] = value;
        return 0;
    }
    return 1;
}

static int mock_map_mmio(void *ctx, uint64_t phys, uint64_t size,
                         volatile uint32_t **out)
{
    (void)ctx;
    mock.map_calls++;
    if (mock.map_fail_at == mock.map_calls || out == NULL) {
        return 1;
    }
    if ((phys == SM8150_USB_DWC3_BASE && size == SM8150_USB_DWC3_SIZE) ||
        (phys == SM8150_USB_HS_PHY_BASE &&
         size == SM8150_USB_HS_PHY_SIZE) ||
        (phys == SM8150_CLOCK_GCC_BASE && size == SM8150_CLOCK_GCC_SIZE)) {
        *out = &mock.dummy_mapping;
        return 0;
    }
    return 1;
}

static int mock_delay(void *ctx, uint32_t microseconds)
{
    (void)ctx;
    (void)microseconds;
    mock.delay_calls++;
    return 0;
}

static int mock_dma_alloc(void *ctx, size_t size, size_t alignment,
                          void **va, uint64_t *pa)
{
    (void)ctx;
    mock.dma_alloc_calls++;
    if (mock.dma_alloc_fail || size != SM8150_USB_XFER_DMA_SIZE ||
        alignment != SM8150_USB_XFER_DMA_ALIGN || va == NULL || pa == NULL) {
        return 1;
    }
    *va = dma_buffer;
    *pa = dma_pa;
    return 0;
}

static void mock_dma_free(void *ctx, void *va, size_t size)
{
    (void)ctx;
    (void)va;
    (void)size;
    mock.dma_free_calls++;
}

static int mock_dma_flush(void *ctx, uint64_t pa, size_t size)
{
    (void)ctx;
    (void)pa;
    (void)size;
    mock.flush_calls++;
    return 0;
}

static int mock_dma_invalidate(void *ctx, uint64_t pa, size_t size)
{
    (void)ctx;
    (void)pa;
    (void)size;
    mock.invalidate_calls++;
    return 0;
}

static int mock_phy_power(void *ctx, bool on)
{
    (void)ctx;
    check(on, "PHY power hook must be called with on=true");
    mock.phy_power_calls++;
    return 0;
}

static int clock_rpmh_send(void *ctx, enum sm8150_rpmh_state state,
                           const struct sm8150_rpmh_cmd *cmds, size_t count,
                           bool wait)
{
    (void)ctx;
    (void)state;
    (void)cmds;
    (void)count;
    (void)wait;
    mock.rpmh_sends++;
    return 0;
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
    backend.mmio_read32 = mock_read32;
    backend.mmio_write32 = mock_write32;
    backend.delay_us = mock_delay;
    backend.rpmh_send = clock_rpmh_send;
    backend.cmd_db = mock.cmd_db;
    backend.cmd_db_size = mock.cmd_db_size;
    return sm8150_clock_rpmh_init(&backend) == SM8150_CLOCK_RPMH_OK;
}

static void make_ops(struct sm8150_usb_glue_ops *ops, bool with_power)
{
    memset(ops, 0, sizeof(*ops));
    ops->ctx = &mock;
    ops->map_mmio = mock_map_mmio;
    ops->read32 = mock_read32;
    ops->write32 = mock_write32;
    ops->delay_us = mock_delay;
    ops->dma_alloc = mock_dma_alloc;
    ops->dma_free = mock_dma_free;
    ops->dma_flush = mock_dma_flush;
    ops->dma_invalidate = mock_dma_invalidate;
    ops->phy_power = with_power ? mock_phy_power : NULL;
}

static void reset_fixture(void)
{
    sm8150_usb_glue_stop();
    memset(&mock, 0, sizeof(mock));
    memset(dma_buffer, 0, sizeof(dma_buffer));
    mock.dwc[SM8150_USB_DWC3_GSNPSID / 4u] = 0x5533320au;
    mock.dwc[SM8150_USB_DWC3_GHWPARAMS0 / 4u] = 2u;
    mock.gcc[SM8150_USB_GLUE_GDSC_GDSCR_OFFSET / 4u] =
        SM8150_USB_GLUE_GDSC_SW_COLLAPSE_MASK;
    mock.gcc[(SM8150_USB_GLUE_GDSC_GDSCR_OFFSET +
              SM8150_USB_GLUE_GDSC_CFG_OFFSET) /
             4u] = SM8150_USB_GLUE_GDSC_POWER_UP_COMPLETE;
    raphael_kernel_log_reset();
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

static void glue_poll_ok(const char *defect)
{
    enum sm8150_usb_glue_status status = sm8150_usb_glue_poll();
    if (status != SM8150_USB_GLUE_OK) {
        fprintf(stderr, "FAIL: glue poll failed (%d) while checking %s\n",
                (int)status, defect);
        failures++;
    }
}

static void inject_glue_event(uint32_t raw, const char *defect)
{
    const struct sm8150_usb_xfer_state *xs = sm8150_usb_glue_xfer();

    check(xs != NULL, "glue xfer accessor must be available");
    if (xs == NULL) {
        return;
    }
    put_le32(dma_buffer + SM8150_USB_XFER_DMA_EVENT_OFFSET +
                 xs->event_lpos,
             raw);
    mock.gevent_count = 4u;
    glue_poll_ok(defect);
}

static void deliver_setup(uint8_t bm, uint8_t req, uint16_t value,
                          uint16_t index, uint16_t length,
                          const char *defect)
{
    const struct sm8150_usb_xfer_state *xs = sm8150_usb_glue_xfer();
    uint8_t *slot;

    check(xs != NULL, "glue xfer accessor must exist for setup");
    if (xs == NULL) {
        return;
    }
    slot = dma_buffer + SM8150_USB_XFER_DMA_EP0_TRB_OFFSET +
           (uint32_t)xs->ep0_active_trb * SM8150_USB_XFER_TRB_SIZE;
    slot[0] = bm;
    slot[1] = req;
    put_le16(slot + 2u, value);
    put_le16(slot + 4u, index);
    put_le16(slot + 6u, length);
    inject_glue_event(ep_event(SM8150_USB_XFER_PHYS_EP0_OUT,
                               SM8150_USB_XFER_DEPEVT_XFERCOMPLETE, 0u),
                      defect);
}

static void complete_status(uint32_t physical_ep, const char *defect)
{
    inject_glue_event(ep_event(physical_ep,
                               SM8150_USB_XFER_DEPEVT_XFERCOMPLETE, 0u),
                      defect);
}

static void status_nrdy(uint32_t physical_ep, const char *defect)
{
    inject_glue_event(ep_event(physical_ep,
                               SM8150_USB_XFER_DEPEVT_XFERNOTREADY,
                               SM8150_USB_XFER_DEPEVT_STATUS_CONTROL_STATUS),
                      defect);
}

static void check_tx_frame(const char *expected_text)
{
    const struct sm8150_usb_xfer_state *xs = sm8150_usb_glue_xfer();
    uint8_t payload[SM8150_USB_LOG_MAX_PAYLOAD];
    size_t payload_len = 0u;
    const uint8_t *frame = dma_buffer + SM8150_USB_XFER_DMA_BULK_IN_OFFSET;
    uint32_t offset = SM8150_USB_XFER_DMA_BULK_IN_TRB_OFFSET;
    uint32_t frame_len =
        dma_buffer[offset + 8u] |
        ((uint32_t)dma_buffer[offset + 9u] << 8) |
        ((uint32_t)dma_buffer[offset + 10u] << 16) |
        ((uint32_t)dma_buffer[offset + 11u] << 24);
    size_t expected_len = strlen(expected_text);

    check(xs != NULL && xs->trb_in_flight[SM8150_USB_XFER_PHYS_BULK_IN],
          "log flush must leave bulk IN transfer in flight");
    check(frame_len > SM8150_USB_LOG_FRAME_OVERHEAD &&
              frame_len <= SM8150_USB_LOG_MAX_FRAME_SIZE,
          "log UDP frame length must fit ECM frame bounds");
    check(memcmp(frame, peer_mac, 6u) == 0 &&
              memcmp(frame + 6u, local_mac, 6u) == 0,
          "log frame must use runtime peer/local MACs");
    check(sm8150_usb_log_parse_frame(frame, frame_len,
                                     SM8150_USB_HOST_IPV4,
                                     SM8150_USB_LOG_UDP_PORT, payload,
                                     sizeof(payload), &payload_len) ==
              SM8150_USB_OK,
          "log frame must parse as UDP 5140 device->host packet");
    check(payload_len == expected_len &&
              memcmp(payload, expected_text, expected_len) == 0,
          "log frame payload must be the kernel-log text + newline");
}

static void test_start_and_log_path(void)
{
    struct sm8150_usb_glue_ops ops;
    const struct sm8150_usb_xfer_state *xs;
    const struct sm8150_usb_xfer_stats *stats;

    reset_fixture();
    check(setup_clock(), "clock fixture must initialize");
    check(raphael_kernel_log_emit(RAPHAEL_KERNEL_LOG_INFO,
                                  "bringup: clock-rpmh init ok") ==
              RAPHAEL_KERNEL_LOG_OK &&
              raphael_kernel_log_emit(RAPHAEL_KERNEL_LOG_INFO,
                                      "bringup: ready") ==
                  RAPHAEL_KERNEL_LOG_OK &&
              raphael_kernel_log_pending() == 2u,
          "boot milestone queue fixture must have two records");
    make_ops(&ops, true);
    check(sm8150_usb_glue_start(&ops, local_mac, peer_mac) ==
              SM8150_USB_GLUE_OK,
          "glue start must succeed");
    check(sm8150_usb_glue_started() &&
              sm8150_usb_glue_start(&ops, local_mac, peer_mac) ==
                  SM8150_USB_GLUE_ERR_ALREADY_STARTED,
          "repeated glue start must be rejected");
    check(mock.map_calls == 3 && mock.dma_alloc_calls == 1 &&
              mock.phy_power_calls == 1,
          "glue must map three windows, allocate DMA and run PHY power hook");
    check((mock.gcc[SM8150_USB_GLUE_GDSC_GDSCR_OFFSET / 4u] &
           SM8150_USB_GLUE_GDSC_SW_COLLAPSE_MASK) == 0u &&
              (mock.gcc[SM8150_USB_GLUE_USB30_PRIM_BCR_OFFSET / 4u] &
               SM8150_USB_GLUE_RESET_MASK) == 0u &&
              (mock.gcc[SM8150_USB_GLUE_QUSB2PHY_PRIM_BCR_OFFSET / 4u] &
               SM8150_USB_GLUE_RESET_MASK) == 0u,
          "glue must power GDSC and leave wrapper/PHY resets deasserted");
    check(mock.phy[SM8150_USB_PHY_OVERRIDE_X1_OFFSET / 4u] == 0x83u &&
              mock.phy[SM8150_USB_PHY_OVERRIDE_X2_OFFSET / 4u] == 0x2cu &&
              mock.phy[SM8150_USB_PHY_CFG0_OFFSET / 4u] == 0u,
          "glue must run the sourced HS PHY sequence with overrides");
    check((mock.dwc[SM8150_USB_DWC3_GCTL / 4u] & 0x3000u) ==
              0x2000u &&
              mock.dwc[SM8150_USB_DWC3_DEVTEN / 4u] ==
                  SM8150_USB_DWC3_DEVTEN_COMMON_MASK &&
              (mock.dwc[SM8150_USB_DWC3_GEVNTADRLO(0u) / 4u] ==
               (uint32_t)dma_pa) &&
              (mock.dwc[SM8150_USB_DWC3_GEVNTADRHI(0u) / 4u] ==
               (uint32_t)(dma_pa >> 32)) &&
              mock.dwc[SM8150_USB_DWC3_GEVNTSIZ(0u) / 4u] ==
                  SM8150_USB_GLUE_EVENT_BUFFER_SIZE,
          "glue must initialize DWC3 device core with event buffer DMA");
    xs = sm8150_usb_glue_xfer();
    check(xs != NULL && xs->initialized && !sm8150_usb_glue_ecm_ready() &&
              raphael_kernel_log_pending() == 3u &&
              sm8150_usb_glue_log_emitted() == 0u,
          "glue must register sink and queue usb milestone without flush");
    check(raphael_kernel_log_flush() == RAPHAEL_KERNEL_LOG_ERR_SINK &&
              raphael_kernel_log_pending() == 3u,
          "log flush must keep records queued before ECM is configured");

    /* Host enumeration: reset, connect, address, configuration, alt1. */
    inject_glue_event(dev_event(SM8150_USB_XFER_DEV_EVT_RESET, 0u),
                      "device reset");
    check(xs->connected && xs->stats.device_resets == 1u,
          "reset event must connect device");
    inject_glue_event(dev_event(SM8150_USB_XFER_DEV_EVT_CONNECT_DONE, 0u),
                      "connect done");
    deliver_setup(0x00u, SM8150_USB_XFER_USB_REQ_SET_ADDRESS, 3u, 0u, 0u,
                  "SET_ADDRESS");
    status_nrdy(1u, "SET_ADDRESS status");
    complete_status(1u, "SET_ADDRESS complete");
    deliver_setup(0x00u, SM8150_USB_XFER_USB_REQ_SET_CONFIGURATION, 1u, 0u,
                  0u, "SET_CONFIGURATION");
    status_nrdy(1u, "SET_CONFIGURATION status");
    complete_status(1u, "SET_CONFIGURATION complete");
    check(xs->configured && xs->ecm.configured &&
              mock.depstartcfg_count == 2 &&
              mock.depstartcfg_param == 2u &&
              mock.setepcfg_count[3] == 1 &&
              mock.setepcfg_count[4] == 1 &&
              mock.setepcfg_count[5] == 1,
          "glue enumeration must configure ECM endpoints");

    mock.start_count[5] = 0;
    deliver_setup(0x01u, SM8150_USB_XFER_USB_REQ_SET_INTERFACE, 1u, 1u, 0u,
                  "SET_INTERFACE data 1");
    check(sm8150_usb_glue_ecm_ready() && xs->ecm.data_alt == 1u &&
              mock.start_count[3] == 1 && mock.start_count[4] == 1 &&
              mock.start_count[5] == 1 && xs->trb_in_flight[5],
          "alt1 must arm notify/RX and flush first log frame");
    check_tx_frame("bringup: clock-rpmh init ok\n");
    check(raphael_kernel_log_pending() == 2u &&
              sm8150_usb_glue_log_emitted() == 1u,
          "busy sink must keep remaining boot logs queued");
    status_nrdy(1u, "SET_INTERFACE status");
    complete_status(1u, "SET_INTERFACE complete");

    /* Complete the two ECM notifications. */
    inject_glue_event(ep_event(3u, SM8150_USB_XFER_DEPEVT_XFERCOMPLETE, 0u),
                      "notify connect complete");
    check(xs->stats.notify_completed == 1u && xs->notify_in_flight,
          "second notification must be in flight");
    inject_glue_event(ep_event(3u, SM8150_USB_XFER_DEPEVT_XFERCOMPLETE, 0u),
                      "notify speed complete");
    check(xs->stats.notify_completed == 2u && !xs->notify_in_flight,
          "notification sequence must finish");

    /* Drain queued boot milestones one bulk-IN transfer at a time. */
    inject_glue_event(ep_event(5u, SM8150_USB_XFER_DEPEVT_XFERCOMPLETE, 0u),
                      "first log TX complete");
    check(sm8150_usb_glue_log_emitted() == 2u &&
              raphael_kernel_log_pending() == 1u,
          "second boot log must flush after TX completion");
    check_tx_frame("bringup: ready\n");
    inject_glue_event(ep_event(5u, SM8150_USB_XFER_DEPEVT_XFERCOMPLETE, 0u),
                      "second log TX complete");
    check(sm8150_usb_glue_log_emitted() == 3u &&
              raphael_kernel_log_pending() == 0u,
          "third boot log must flush after TX completion");
    check_tx_frame("usb: controller up\n");
    inject_glue_event(ep_event(5u, SM8150_USB_XFER_DEPEVT_XFERCOMPLETE, 0u),
                      "third log TX complete");
    check(!xs->trb_in_flight[5] &&
              raphael_kernel_log_pending() == 0u,
          "log queue must drain completely");

    /* New log emitted after boot is flushed on the next poll with no events. */
    check(raphael_kernel_log_emit(RAPHAEL_KERNEL_LOG_INFO,
                                  "usb: log milestone") ==
              RAPHAEL_KERNEL_LOG_OK &&
              raphael_kernel_log_pending() == 1u,
          "new milestone must queue");
    glue_poll_ok("flush new milestone without events");
    check(sm8150_usb_glue_log_emitted() == 4u &&
              raphael_kernel_log_pending() == 0u && xs->trb_in_flight[5],
          "new milestone must be sent on poll");
    check_tx_frame("usb: log milestone\n");
    stats = sm8150_usb_glue_stats();
    check(stats != NULL && stats->tx_frames == 4u,
          "glue stats must count four log frames");

    sm8150_usb_glue_stop();
    check(!sm8150_usb_glue_started() && sm8150_usb_glue_stats() == NULL &&
              sm8150_usb_glue_xfer() == NULL &&
              mock.dma_free_calls == 1 &&
              sm8150_usb_glue_poll() ==
                  SM8150_USB_GLUE_ERR_NOT_STARTED,
          "stop must release DMA/sink and disable glue");
    check(raphael_kernel_log_emit(RAPHAEL_KERNEL_LOG_INFO, "orphan") ==
              RAPHAEL_KERNEL_LOG_OK &&
              raphael_kernel_log_flush() == RAPHAEL_KERNEL_LOG_ERR_NO_SINK,
          "stop must clear kernel log sink");
}

static void test_failures(void)
{
    struct sm8150_usb_glue_ops ops;
    uint8_t bad_mac[6] = { 0u, 0u, 0u, 0u, 0u, 0u };

    reset_fixture();
    check(setup_clock(), "clock fixture must initialize");
    make_ops(&ops, false);
    check(sm8150_usb_glue_start(NULL, local_mac, peer_mac) ==
              SM8150_USB_GLUE_ERR_INVALID_ARGUMENT &&
              sm8150_usb_glue_start(&ops, bad_mac, peer_mac) ==
                  SM8150_USB_GLUE_ERR_INVALID_ARGUMENT &&
              sm8150_usb_glue_start(&ops, local_mac, bad_mac) ==
                  SM8150_USB_GLUE_ERR_INVALID_ARGUMENT,
          "invalid ops/MAC must be rejected");
    {
        uint8_t multicast[6] = { 0x03u, 0x11u, 0x22u, 0x33u, 0x44u, 0x55u };
        check(sm8150_usb_glue_start(&ops, multicast, peer_mac) ==
                  SM8150_USB_GLUE_ERR_INVALID_ARGUMENT,
              "multicast runtime MAC must be rejected");
    }
    {
        struct sm8150_usb_glue_ops bad = ops;
        bad.read32 = NULL;
        check(sm8150_usb_glue_start(&bad, local_mac, peer_mac) ==
                  SM8150_USB_GLUE_ERR_INVALID_ARGUMENT,
              "missing read32 callback must be rejected");
    }

    {
        int fail_at;

        for (fail_at = 1; fail_at <= 3; fail_at++) {
            reset_fixture();
            check(setup_clock(), "clock fixture must initialize");
            make_ops(&ops, false);
            mock.map_fail_at = fail_at;
            check(sm8150_usb_glue_start(&ops, local_mac, peer_mac) ==
                      SM8150_USB_GLUE_ERR_MAP &&
                      mock.map_calls == fail_at &&
                      mock.dma_alloc_calls == 0 &&
                      !sm8150_usb_glue_started(),
                  "map_mmio failure must propagate at each window");
        }
    }

    reset_fixture();
    check(setup_clock(), "clock fixture must initialize");
    make_ops(&ops, false);
    mock.gdsc_never_ready = true;
    check(sm8150_usb_glue_start(&ops, local_mac, peer_mac) ==
              SM8150_USB_GLUE_ERR_POWER &&
              mock.dma_alloc_calls == 0 &&
              mock.delay_calls >=
                  (int)(SM8150_USB_GLUE_GDSC_STATUS_POLL_TIMEOUT_US /
                        SM8150_USB_GLUE_GDSC_POLL_INTERVAL_US),
          "GDSC timeout must propagate before DMA allocation");

    reset_fixture();
    check(setup_clock(), "clock fixture must initialize");
    make_ops(&ops, false);
    mock.dma_alloc_fail = true;
    check(sm8150_usb_glue_start(&ops, local_mac, peer_mac) ==
              SM8150_USB_GLUE_ERR_DMA && !sm8150_usb_glue_started(),
          "DMA allocation failure must propagate");

    reset_fixture();
    check(setup_clock(), "clock fixture must initialize");
    make_ops(&ops, false);
    mock.fail_write_addr = SM8150_USB_HS_PHY_BASE +
                           SM8150_USB_PHY_CFG0_OFFSET;
    check(sm8150_usb_glue_start(&ops, local_mac, peer_mac) ==
              SM8150_USB_GLUE_ERR_PHY && !sm8150_usb_glue_started() &&
              mock.dma_free_calls == 1,
          "PHY init failure must propagate and free DMA");

    reset_fixture();
    check(setup_clock(), "clock fixture must initialize");
    make_ops(&ops, false);
    mock.dwc[SM8150_USB_DWC3_GSNPSID / 4u] = 0x12340000u;
    check(sm8150_usb_glue_start(&ops, local_mac, peer_mac) ==
              SM8150_USB_GLUE_ERR_CONTROLLER &&
              !sm8150_usb_glue_started() && mock.dma_free_calls == 1,
          "unsupported DWC3 GSNPSID must propagate and free DMA");

    reset_fixture();
    make_ops(&ops, false);
    sm8150_clock_rpmh_deinit();
    check(sm8150_usb_glue_start(&ops, local_mac, peer_mac) ==
              SM8150_USB_GLUE_ERR_CLOCK &&
              !sm8150_usb_glue_started() && mock.dma_free_calls == 1,
          "missing clock-rpmh backend must propagate as clock error");
    check(setup_clock(), "clock fixture must reinitialize");
}

struct ifnet_coexist_ctx {
    int rx_calls;
    uint8_t rx_frame[SM8150_USB_IFNET_FRAME_MAX];
    size_t rx_len;
};

static struct sm8150_usb_ifnet_state ifnet_coexist_state;
static struct ifnet_coexist_ctx ifnet_coexist_ctx;

static enum sm8150_usb_ifnet_status coexist_open(
    void *ctx, const struct sm8150_usb_ifnet_config *config)
{
    (void)ctx;
    return config != NULL && config->name != NULL
               ? SM8150_USB_IFNET_OK
               : SM8150_USB_IFNET_ERR_BACKEND;
}

static void coexist_close(void *ctx)
{
    (void)ctx;
}

static enum sm8150_usb_ifnet_status coexist_deliver_rx(
    void *ctx, const uint8_t *frame, size_t frame_len)
{
    struct ifnet_coexist_ctx *capture = (struct ifnet_coexist_ctx *)ctx;

    capture->rx_calls++;
    if (frame_len <= sizeof(capture->rx_frame)) {
        memcpy(capture->rx_frame, frame, frame_len);
        capture->rx_len = frame_len;
    }
    return SM8150_USB_IFNET_OK;
}

static enum sm8150_usb_ifnet_status coexist_transmit(
    void *ctx, const uint8_t *frame, size_t frame_len)
{
    (void)ctx;
    return sm8150_usb_ifnet_status_from_xfer(
        sm8150_usb_glue_tx_ecm(frame, frame_len));
}

static int coexist_glue_rx(void *ctx, const uint8_t *frame, size_t frame_len)
{
    (void)ctx;
    return sm8150_usb_ifnet_rx(&ifnet_coexist_state, frame, frame_len) ==
                   SM8150_USB_IFNET_OK
               ? 0
               : 1;
}

static void test_ifnet_bridge_coexist_with_log_sink(void)
{
    struct sm8150_usb_glue_ops ops;
    struct sm8150_usb_ifnet_ops ifnet_ops;
    const struct sm8150_usb_xfer_state *xs;
    uint8_t ifnet_frame[60];
    uint8_t rx_frame[60];
    uint32_t frame_len;
    struct sm8150_usb_trb *trb;

    reset_fixture();
    memset(&ifnet_coexist_ctx, 0, sizeof(ifnet_coexist_ctx));
    sm8150_usb_ifnet_init(&ifnet_coexist_state);
    check(setup_clock(), "coexist clock fixture must initialize");
    make_ops(&ops, true);
    check(sm8150_usb_glue_start(&ops, local_mac, peer_mac) ==
              SM8150_USB_GLUE_OK,
          "coexist glue start must succeed");
    xs = sm8150_usb_glue_xfer();
    check(xs != NULL, "coexist glue xfer accessor");

    inject_glue_event(dev_event(SM8150_USB_XFER_DEV_EVT_RESET, 0u),
                      "coexist reset");
    inject_glue_event(dev_event(SM8150_USB_XFER_DEV_EVT_CONNECT_DONE, 0u),
                      "coexist connect");
    deliver_setup(0x00u, SM8150_USB_XFER_USB_REQ_SET_ADDRESS, 4u, 0u, 0u,
                  "coexist SET_ADDRESS");
    status_nrdy(1u, "coexist SET_ADDRESS status");
    complete_status(1u, "coexist SET_ADDRESS complete");
    deliver_setup(0x00u, SM8150_USB_XFER_USB_REQ_SET_CONFIGURATION, 1u, 0u,
                  0u, "coexist SET_CONFIGURATION");
    status_nrdy(1u, "coexist SET_CONFIGURATION status");
    complete_status(1u, "coexist SET_CONFIGURATION complete");
    deliver_setup(0x01u, SM8150_USB_XFER_USB_REQ_SET_INTERFACE, 1u, 1u, 0u,
                  "coexist SET_INTERFACE");
    check(sm8150_usb_glue_ecm_ready() && sm8150_usb_glue_log_emitted() == 1u &&
              raphael_kernel_log_pending() == 0u &&
              xs->trb_in_flight[SM8150_USB_XFER_PHYS_BULK_IN],
          "coexist first log frame must be in flight");
    check_tx_frame("usb: controller up\n");
    status_nrdy(1u, "coexist SET_INTERFACE status");
    complete_status(1u, "coexist SET_INTERFACE complete");
    inject_glue_event(ep_event(3u, SM8150_USB_XFER_DEPEVT_XFERCOMPLETE, 0u),
                      "coexist notify 1");
    inject_glue_event(ep_event(3u, SM8150_USB_XFER_DEPEVT_XFERCOMPLETE, 0u),
                      "coexist notify 2");
    inject_glue_event(ep_event(5u, SM8150_USB_XFER_DEPEVT_XFERCOMPLETE, 0u),
                      "coexist controller-up log complete");

    ifnet_ops.ctx = &ifnet_coexist_ctx;
    ifnet_ops.open = coexist_open;
    ifnet_ops.close = coexist_close;
    ifnet_ops.deliver_rx = coexist_deliver_rx;
    ifnet_ops.transmit = coexist_transmit;
    check(sm8150_usb_ifnet_start(&ifnet_coexist_state, &ifnet_ops,
                                 local_mac) == SM8150_USB_IFNET_OK,
          "coexist ifnet bridge start");
    check(sm8150_usb_glue_set_rx_callback(coexist_glue_rx, NULL) ==
              SM8150_USB_XFER_OK,
          "coexist glue rx callback binding");
    check(sm8150_usb_glue_set_rx_callback(NULL, NULL) ==
              SM8150_USB_XFER_OK &&
              sm8150_usb_glue_set_rx_callback(coexist_glue_rx, NULL) ==
                  SM8150_USB_XFER_OK,
          "coexist glue rx callback clear/rebind");

    check(raphael_kernel_log_emit(RAPHAEL_KERNEL_LOG_INFO,
                                  "coexist: log one") ==
              RAPHAEL_KERNEL_LOG_OK &&
              raphael_kernel_log_pending() == 1u,
          "coexist log one emit");
    glue_poll_ok("coexist log one flush");
    check(sm8150_usb_glue_log_emitted() == 2u &&
              raphael_kernel_log_pending() == 0u &&
              xs->trb_in_flight[SM8150_USB_XFER_PHYS_BULK_IN],
          "coexist log one must occupy bulk IN");
    check_tx_frame("coexist: log one\n");

    memset(ifnet_frame, 0, sizeof(ifnet_frame));
    memset(ifnet_frame, 0xff, 6u);
    memcpy(ifnet_frame + 6u, local_mac, 6u);
    ifnet_frame[12] = 0x08u;
    ifnet_frame[13] = 0x06u;
    check(sm8150_usb_ifnet_tx_submit(&ifnet_coexist_state, ifnet_frame,
                                     sizeof(ifnet_frame)) ==
              SM8150_USB_IFNET_OK,
          "coexist ifnet TX enqueue");
    check(sm8150_usb_ifnet_poll(&ifnet_coexist_state) ==
              SM8150_USB_IFNET_ERR_BUSY &&
              sm8150_usb_ifnet_tx_pending(&ifnet_coexist_state) == 1u &&
              ifnet_coexist_state.stats.tx_busy == 1u,
          "ifnet TX must wait for in-flight log frame without loss");

    inject_glue_event(ep_event(5u, SM8150_USB_XFER_DEPEVT_XFERCOMPLETE, 0u),
                      "coexist log one complete");
    check(sm8150_usb_ifnet_poll(&ifnet_coexist_state) ==
              SM8150_USB_IFNET_OK &&
              sm8150_usb_ifnet_tx_pending(&ifnet_coexist_state) == 0u &&
              ifnet_coexist_state.stats.tx_frames == 1u,
          "ifnet TX must drain after log frame completion");
    check(xs->trb_in_flight[SM8150_USB_XFER_PHYS_BULK_IN],
          "ifnet TX must leave bulk IN in flight");
    frame_len = dma_buffer[SM8150_USB_XFER_DMA_BULK_IN_TRB_OFFSET + 8u] |
                ((uint32_t)dma_buffer[SM8150_USB_XFER_DMA_BULK_IN_TRB_OFFSET +
                                      9u] << 8) |
                ((uint32_t)dma_buffer[SM8150_USB_XFER_DMA_BULK_IN_TRB_OFFSET +
                                      10u] << 16) |
                ((uint32_t)dma_buffer[SM8150_USB_XFER_DMA_BULK_IN_TRB_OFFSET +
                                      11u] << 24);
    check(frame_len == sizeof(ifnet_frame) &&
              memcmp(dma_buffer + SM8150_USB_XFER_DMA_BULK_IN_OFFSET,
                     ifnet_frame, sizeof(ifnet_frame)) == 0,
          "bulk IN DMA buffer must contain the ifnet Ethernet frame");

    check(raphael_kernel_log_emit(RAPHAEL_KERNEL_LOG_INFO,
                                  "coexist: log two") ==
              RAPHAEL_KERNEL_LOG_OK &&
              raphael_kernel_log_pending() == 1u,
          "coexist log two emit");
    glue_poll_ok("coexist log two blocked by ifnet TX");
    check(sm8150_usb_glue_log_emitted() == 2u &&
              raphael_kernel_log_pending() == 1u &&
              xs->trb_in_flight[SM8150_USB_XFER_PHYS_BULK_IN],
          "log sink must keep log two queued while ifnet TX in flight");

    inject_glue_event(ep_event(5u, SM8150_USB_XFER_DEPEVT_XFERCOMPLETE, 0u),
                      "coexist ifnet TX complete");
    check(sm8150_usb_glue_log_emitted() == 3u &&
              raphael_kernel_log_pending() == 0u &&
              xs->trb_in_flight[SM8150_USB_XFER_PHYS_BULK_IN],
          "log two must flush after ifnet TX completion");
    check_tx_frame("coexist: log two\n");
    inject_glue_event(ep_event(5u, SM8150_USB_XFER_DEPEVT_XFERCOMPLETE, 0u),
                      "coexist log two complete");

    /* Bulk OUT ECM frame goes through the glue rx callback into the bridge. */
    memset(rx_frame, 0, sizeof(rx_frame));
    memcpy(rx_frame, local_mac, 6u);
    memcpy(rx_frame + 6u, peer_mac, 6u);
    rx_frame[12] = 0x08u;
    rx_frame[13] = 0x00u;
    rx_frame[14] = 0x45u;
    memcpy(dma_buffer + SM8150_USB_XFER_DMA_BULK_OUT_OFFSET, rx_frame,
           sizeof(rx_frame));
    trb = (struct sm8150_usb_trb *)(void *)(dma_buffer +
                                             SM8150_USB_XFER_DMA_BULK_OUT_TRB_OFFSET);
    trb->size = SM8150_USB_XFER_DMA_BULK_BUF_SIZE - (uint32_t)sizeof(rx_frame);
    inject_glue_event(ep_event(4u, SM8150_USB_XFER_DEPEVT_XFERCOMPLETE, 0u),
                      "coexist bulk OUT RX");
    check(ifnet_coexist_ctx.rx_calls == 1 &&
              ifnet_coexist_ctx.rx_len == sizeof(rx_frame) &&
              memcmp(ifnet_coexist_ctx.rx_frame, rx_frame,
                     sizeof(rx_frame)) == 0 &&
              ifnet_coexist_state.stats.rx_frames == 1u,
          "bulk OUT RX frame must reach the ifnet bridge callback");

    check(sm8150_usb_glue_set_rx_callback(NULL, NULL) ==
              SM8150_USB_XFER_OK,
          "coexist clear rx callback");
    check(sm8150_usb_ifnet_stop(&ifnet_coexist_state) ==
              SM8150_USB_IFNET_OK,
          "coexist ifnet stop");
    sm8150_usb_glue_stop();
    check(!sm8150_usb_glue_started() &&
              sm8150_usb_ifnet_tx_pending(&ifnet_coexist_state) == 0u,
          "coexist cleanup must stop glue and ifnet");
}

int main(void)
{
    test_start_and_log_path();
    test_ifnet_bridge_coexist_with_log_sink();
    test_failures();
    if (failures != 0) {
        return 1;
    }
    printf("sm8150_usb_glue_host: all checks passed\n");
    return 0;
}
