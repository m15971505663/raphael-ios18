/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * SM8150/raphael DWC3 device event/TRB/EP0/CDC-ECM transfer engine
 * (T-M1-26).
 *
 * All register/bitfield/command/TRB encodings and sequences are cited in
 * include/sm8150_usb_xfer.h from the pinned mainline Linux commit
 * adc218676eef25575469234709c2d87185ca223a. Portable C11 only: no libc,
 * allocation, locks or IOKit; MMIO/DMA access goes through the supplied
 * callbacks.
 */
#include "sm8150_usb_xfer.h"

#include "sm8150_usb_glue.h"

enum ep0_state_value {
    EP0_STATE_UNCONNECTED = 0,
    EP0_STATE_SETUP = 1,
    EP0_STATE_DATA = 2,
    EP0_STATE_STATUS = 3,
};

enum ep0_next_value {
    EP0_NEXT_NONE = 0,
    EP0_NEXT_NRDY_DATA = 1,
    EP0_NEXT_NRDY_STATUS = 2,
};

enum device_state_value {
    DEVICE_STATE_DEFAULT = 0,
    DEVICE_STATE_ADDRESS = 1,
    DEVICE_STATE_CONFIGURED = 2,
};

_Static_assert(SM8150_USB_GLUE_EVENT_BUFFER_SIZE == 0x1000u,
               "event buffer size mismatch");
_Static_assert(SM8150_USB_GLUE_EP0_SETUP_TRB_LEN ==
                   SM8150_USB_XFER_EP0_SETUP_LEN,
               "EP0 setup TRB length mismatch");
_Static_assert(SM8150_USB_GLUE_EP0_BUFFER_SIZE ==
                   SM8150_USB_XFER_EP0_DATA_SIZE,
               "EP0 data buffer size mismatch");
_Static_assert(SM8150_USB_GLUE_EP0_TRB_COUNT ==
                   SM8150_USB_XFER_EP0_TRB_COUNT,
               "EP0 TRB count mismatch");

static uint8_t *dma_u8(struct sm8150_usb_xfer_state *state, uint32_t offset)
{
    return state->dma + offset;
}

static const uint8_t *dma_cu8(const struct sm8150_usb_xfer_state *state,
                              uint32_t offset)
{
    return state->dma + offset;
}

static uint64_t dma_pa_at(const struct sm8150_usb_xfer_state *state,
                          uint32_t offset)
{
    return state->dma_pa + offset;
}

static uint32_t ep0_trb_offset(uint32_t index)
{
    return SM8150_USB_XFER_DMA_EP0_TRB_OFFSET +
           index * SM8150_USB_XFER_TRB_SIZE;
}

static enum sm8150_usb_xfer_status xfer_reg_read(
    struct sm8150_usb_xfer_state *state, uint32_t offset, uint32_t *value)
{
    if (state->hw.read32(state->hw.ctx, offset, value) != 0) {
        return SM8150_USB_XFER_ERR_MMIO;
    }
    return SM8150_USB_XFER_OK;
}

static enum sm8150_usb_xfer_status xfer_reg_write(
    struct sm8150_usb_xfer_state *state, uint32_t offset, uint32_t value)
{
    if (state->hw.write32(state->hw.ctx, offset, value) != 0) {
        return SM8150_USB_XFER_ERR_MMIO;
    }
    return SM8150_USB_XFER_OK;
}

static enum sm8150_usb_xfer_status xfer_dma_sync(
    struct sm8150_usb_xfer_state *state, uint32_t offset, size_t length,
    bool invalidate)
{
    int rc;

    if (length == 0u) {
        return SM8150_USB_XFER_OK;
    }
    if (invalidate) {
        rc = state->hw.dma_invalidate(state->hw.ctx,
                                      dma_pa_at(state, offset), length);
    } else {
        rc = state->hw.dma_flush(state->hw.ctx,
                                 dma_pa_at(state, offset), length);
    }
    return rc == 0 ? SM8150_USB_XFER_OK : SM8150_USB_XFER_ERR_DMA;
}

static enum sm8150_usb_xfer_status status_from_child(
    enum sm8150_usb_status status)
{
    switch (status) {
    case SM8150_USB_OK:
        return SM8150_USB_XFER_OK;
    case SM8150_USB_ERR_INVALID_ARGUMENT:
        return SM8150_USB_XFER_ERR_INVALID_ARGUMENT;
    case SM8150_USB_ERR_NOT_INITIALIZED:
        return SM8150_USB_XFER_ERR_NOT_INITIALIZED;
    case SM8150_USB_ERR_INVALID_CONFIG:
        return SM8150_USB_XFER_ERR_CONFIG;
    case SM8150_USB_ERR_BUFFER_TOO_SMALL:
        return SM8150_USB_XFER_ERR_BUFFER_TOO_SMALL;
    case SM8150_USB_ERR_INVALID_STATE:
        return SM8150_USB_XFER_ERR_INVALID_STATE;
    case SM8150_USB_ERR_NO_DATA:
        return SM8150_USB_XFER_OK;
    case SM8150_USB_ERR_FILTERED:
        return SM8150_USB_XFER_ERR_FILTERED;
    case SM8150_USB_ERR_FRAME_TOO_SHORT:
        return SM8150_USB_XFER_ERR_FRAME_TOO_SHORT;
    case SM8150_USB_ERR_FRAME_TOO_LONG:
        return SM8150_USB_XFER_ERR_FRAME_TOO_LONG;
    case SM8150_USB_ERR_ENDPOINT:
        return SM8150_USB_XFER_ERR_ENDPOINT;
    case SM8150_USB_ERR_TIMEOUT:
        return SM8150_USB_XFER_ERR_TIMEOUT;
    case SM8150_USB_ERR_MMIO:
        return SM8150_USB_XFER_ERR_MMIO;
    case SM8150_USB_ERR_DELAY:
        return SM8150_USB_XFER_ERR_DELAY;
    default:
        return SM8150_USB_XFER_ERR_UNSUPPORTED;
    }
}

/*
 * dwc3_send_gadget_ep_cmd (gadget.c:308-455): clear GUSB2PHYCFG.SUSPHY and
 * ENBLSLPM while issuing an endpoint command in HS/FS mode, write DEPCMDPAR0
 * (param0), DEPCMDPAR1 (param1), DEPCMDPAR2 (param2), write DEPCMD with
 * CMDACT, poll up to 5000 times for CMDACT clear and require status 0.
 */
static enum sm8150_usb_xfer_status xfer_ep_command(
    struct sm8150_usb_xfer_state *state, uint8_t physical_ep,
    uint32_t command, uint32_t param0, uint32_t param1, uint32_t param2)
{
    enum sm8150_usb_xfer_status status;
    uint32_t config = 0u;
    uint32_t saved = 0u;
    uint32_t base;
    uint32_t value = 0u;
    uint32_t poll;

    if (physical_ep >= SM8150_USB_DWC3_ENDPOINTS_NUM) {
        return SM8150_USB_XFER_ERR_INVALID_ARGUMENT;
    }
    status = xfer_reg_read(state, SM8150_USB_DWC3_GUSB2PHYCFG(0u), &config);
    if (status != SM8150_USB_XFER_OK) {
        return status;
    }
    if ((config & SM8150_USB_DWC3_GUSB2PHYCFG_SUSPHY) != 0u) {
        saved |= SM8150_USB_DWC3_GUSB2PHYCFG_SUSPHY;
        config &= ~SM8150_USB_DWC3_GUSB2PHYCFG_SUSPHY;
    }
    if ((config & SM8150_USB_DWC3_GUSB2PHYCFG_ENBLSLPM) != 0u) {
        saved |= SM8150_USB_DWC3_GUSB2PHYCFG_ENBLSLPM;
        config &= ~SM8150_USB_DWC3_GUSB2PHYCFG_ENBLSLPM;
    }
    if (saved != 0u) {
        status = xfer_reg_write(state, SM8150_USB_DWC3_GUSB2PHYCFG(0u),
                                config);
        if (status != SM8150_USB_XFER_OK) {
            return status;
        }
    }

    base = SM8150_USB_DWC3_DEP_BASE(physical_ep);
    status = xfer_reg_write(state, base + SM8150_USB_DWC3_DEPCMDPAR0,
                            param0);
    if (status != SM8150_USB_XFER_OK) {
        goto restore;
    }
    status = xfer_reg_write(state, base + SM8150_USB_DWC3_DEPCMDPAR1,
                            param1);
    if (status != SM8150_USB_XFER_OK) {
        goto restore;
    }
    status = xfer_reg_write(state, base + SM8150_USB_DWC3_DEPCMDPAR2,
                            param2);
    if (status != SM8150_USB_XFER_OK) {
        goto restore;
    }
    status = xfer_reg_write(state, base + SM8150_USB_DWC3_DEPCMD,
                            command | SM8150_USB_XFER_DEPCMD_CMDACT);
    if (status != SM8150_USB_XFER_OK) {
        goto restore;
    }
    status = SM8150_USB_XFER_ERR_TIMEOUT;
    for (poll = 0u; poll < SM8150_USB_XFER_DEPCMD_POLL_COUNT; poll++) {
        status = xfer_reg_read(state, base + SM8150_USB_DWC3_DEPCMD,
                               &value);
        if (status != SM8150_USB_XFER_OK) {
            goto restore;
        }
        if ((value & SM8150_USB_XFER_DEPCMD_CMDACT) == 0u) {
            if (((value >> SM8150_USB_XFER_DEPCMD_STATUS_SHIFT) &
                 SM8150_USB_XFER_DEPCMD_STATUS_MASK) != 0u) {
                status = SM8150_USB_XFER_ERR_ENDPOINT;
            } else {
                status = SM8150_USB_XFER_OK;
            }
            break;
        }
    }

restore:
    if (saved != 0u) {
        uint32_t current = 0u;
        enum sm8150_usb_xfer_status restore_status;

        restore_status = xfer_reg_read(
            state, SM8150_USB_DWC3_GUSB2PHYCFG(0u), &current);
        if (restore_status == SM8150_USB_XFER_OK) {
            restore_status = xfer_reg_write(
                state, SM8150_USB_DWC3_GUSB2PHYCFG(0u), current | saved);
        }
        if (restore_status != SM8150_USB_XFER_OK &&
            status == SM8150_USB_XFER_OK) {
            status = restore_status;
        }
    }
    return status;
}

static void xfer_prepare_trb(struct sm8150_usb_xfer_state *state,
                             uint32_t trb_offset, uint64_t buffer_pa,
                             uint32_t length, uint32_t ctrl_flags)
{
    struct sm8150_usb_trb *trb =
        (struct sm8150_usb_trb *)(void *)(state->dma + trb_offset);

    trb->bpl = (uint32_t)(buffer_pa & 0xffffffffu);
    trb->bph = (uint32_t)(buffer_pa >> 32);
    trb->size = length & SM8150_USB_XFER_TRB_SIZE_MASK;
    /* Data book 4.2.3.2: write HWO (DWORD4) last with a barrier. */
    __atomic_thread_fence(__ATOMIC_RELEASE);
    trb->ctrl = ctrl_flags | SM8150_USB_XFER_TRB_CTRL_HWO;
}

static enum sm8150_usb_xfer_status xfer_start_transfer(
    struct sm8150_usb_xfer_state *state, uint8_t physical_ep,
    uint32_t trb_offset)
{
    enum sm8150_usb_xfer_status status;
    uint64_t trb_pa = dma_pa_at(state, trb_offset);

    status = xfer_dma_sync(state, trb_offset, SM8150_USB_XFER_TRB_SIZE,
                           false);
    if (status != SM8150_USB_XFER_OK) {
        return status;
    }
    status = xfer_ep_command(
        state, physical_ep, SM8150_USB_XFER_DEPCMD_STARTTRANSFER,
        (uint32_t)(trb_pa >> 32), (uint32_t)(trb_pa & 0xffffffffu), 0u);
    if (status == SM8150_USB_XFER_OK) {
        state->trb_in_flight[physical_ep] = true;
    }
    return status;
}

static uint16_t read_le16(const uint8_t *data)
{
    return (uint16_t)((uint16_t)data[0] | ((uint16_t)data[1] << 8));
}

static uint32_t read_le32(const uint8_t *data)
{
    return (uint32_t)data[0] | ((uint32_t)data[1] << 8) |
           ((uint32_t)data[2] << 16) | ((uint32_t)data[3] << 24);
}

static enum sm8150_usb_xfer_status ep0_arm_setup(
    struct sm8150_usb_xfer_state *state)
{
    uint32_t index = state->ep0_trb_index;
    uint32_t offset = ep0_trb_offset(index);
    enum sm8150_usb_xfer_status status;

    state->ep0_trb_index = (uint8_t)((index + 1u) %
                                     SM8150_USB_XFER_EP0_TRB_COUNT);
    xfer_prepare_trb(state, offset, dma_pa_at(state, offset),
                     SM8150_USB_XFER_EP0_SETUP_LEN,
                     SM8150_USB_XFER_TRBCTL_CONTROL_SETUP |
                         SM8150_USB_XFER_TRB_CTRL_ISP_IMI |
                         SM8150_USB_XFER_TRB_CTRL_IOC |
                         SM8150_USB_XFER_TRB_CTRL_LST);
    state->ep0_state = EP0_STATE_SETUP;
    state->ep0_active_trb = (uint8_t)index;
    state->ep0_active_endpoint = SM8150_USB_XFER_PHYS_EP0_OUT;
    status = xfer_start_transfer(state, SM8150_USB_XFER_PHYS_EP0_OUT,
                                 offset);
    if (status == SM8150_USB_XFER_OK) {
        state->ep0_next_event = EP0_NEXT_NONE;
        state->setup_packet_pending = false;
    }
    return status;
}

static enum sm8150_usb_xfer_status ep0_start_status(
    struct sm8150_usb_xfer_state *state, uint8_t physical_ep)
{
    uint32_t index = state->ep0_trb_index;
    uint32_t offset = ep0_trb_offset(index);
    uint32_t type = state->three_stage_setup
                        ? SM8150_USB_XFER_TRBCTL_CONTROL_STATUS3
                        : SM8150_USB_XFER_TRBCTL_CONTROL_STATUS2;
    enum sm8150_usb_xfer_status status;

    state->ep0_trb_index = (uint8_t)((index + 1u) %
                                     SM8150_USB_XFER_EP0_TRB_COUNT);
    xfer_prepare_trb(state, offset, dma_pa_at(state, offset), 0u,
                     type | SM8150_USB_XFER_TRB_CTRL_ISP_IMI |
                         SM8150_USB_XFER_TRB_CTRL_IOC |
                         SM8150_USB_XFER_TRB_CTRL_LST);
    state->ep0_state = EP0_STATE_STATUS;
    state->ep0_active_trb = (uint8_t)index;
    state->ep0_active_endpoint = physical_ep;
    status = xfer_start_transfer(state, physical_ep, offset);
    if (status == SM8150_USB_XFER_OK) {
        state->ep0_next_event = EP0_NEXT_NONE;
    }
    return status;
}

static enum sm8150_usb_xfer_status ep0_start_data_in(
    struct sm8150_usb_xfer_state *state, uint32_t length)
{
    uint32_t index = state->ep0_trb_index;
    uint32_t offset = ep0_trb_offset(index);
    enum sm8150_usb_xfer_status status;

    if (length == 0u || length > SM8150_USB_XFER_EP0_DATA_SIZE) {
        return SM8150_USB_XFER_ERR_INVALID_ARGUMENT;
    }
    status = xfer_dma_sync(state, SM8150_USB_XFER_DMA_EP0_DATA_OFFSET,
                           length, false);
    if (status != SM8150_USB_XFER_OK) {
        return status;
    }
    state->ep0_trb_index = (uint8_t)((index + 1u) %
                                     SM8150_USB_XFER_EP0_TRB_COUNT);
    xfer_prepare_trb(state, offset,
                     dma_pa_at(state, SM8150_USB_XFER_DMA_EP0_DATA_OFFSET),
                     length,
                     SM8150_USB_XFER_TRBCTL_CONTROL_DATA |
                         SM8150_USB_XFER_TRB_CTRL_ISP_IMI |
                         SM8150_USB_XFER_TRB_CTRL_IOC |
                         SM8150_USB_XFER_TRB_CTRL_LST);
    state->ep0_state = EP0_STATE_DATA;
    state->ep0_active_trb = (uint8_t)index;
    state->ep0_active_endpoint = SM8150_USB_XFER_PHYS_EP0_IN;
    status = xfer_start_transfer(state, SM8150_USB_XFER_PHYS_EP0_IN,
                                 offset);
    if (status == SM8150_USB_XFER_OK) {
        state->ep0_next_event = EP0_NEXT_NONE;
    }
    return status;
}

static enum sm8150_usb_xfer_status ep0_stall_and_restart(
    struct sm8150_usb_xfer_state *state)
{
    enum sm8150_usb_xfer_status status;

    status = xfer_ep_command(state, SM8150_USB_XFER_PHYS_EP0_OUT,
                             SM8150_USB_XFER_DEPCMD_SETSTALL, 0u, 0u, 0u);
    if (status != SM8150_USB_XFER_OK) {
        state->stats.errors++;
        return status;
    }
    state->stats.ep0_stalls++;
    state->trb_in_flight[SM8150_USB_XFER_PHYS_EP0_OUT] = false;
    state->trb_in_flight[SM8150_USB_XFER_PHYS_EP0_IN] = false;
    state->three_stage_setup = false;
    state->ep0_expect_in = false;
    state->ep0_next_event = EP0_NEXT_NONE;
    state->setup_packet_pending = false;
    return ep0_arm_setup(state);
}

static enum sm8150_usb_xfer_status arm_bulk_out(
    struct sm8150_usb_xfer_state *state)
{
    uint32_t offset = SM8150_USB_XFER_DMA_BULK_OUT_TRB_OFFSET;
    enum sm8150_usb_xfer_status status;

    if (!sm8150_usb_xfer_ecm_ready(state)) {
        return SM8150_USB_XFER_OK;
    }
    if (state->trb_in_flight[SM8150_USB_XFER_PHYS_BULK_OUT]) {
        return SM8150_USB_XFER_OK;
    }
    xfer_prepare_trb(state, offset,
                     dma_pa_at(state, SM8150_USB_XFER_DMA_BULK_OUT_OFFSET),
                     SM8150_USB_XFER_DMA_BULK_BUF_SIZE,
                     SM8150_USB_XFER_TRBCTL_NORMAL |
                         SM8150_USB_XFER_TRB_CTRL_CSP |
                         SM8150_USB_XFER_TRB_CTRL_IOC);
    state->bulk_out_requested =
        (uint16_t)SM8150_USB_XFER_DMA_BULK_BUF_SIZE;
    status = xfer_start_transfer(state, SM8150_USB_XFER_PHYS_BULK_OUT,
                                 offset);
    return status;
}

static enum sm8150_usb_xfer_status kick_notify(
    struct sm8150_usb_xfer_state *state)
{
    uint8_t *buffer =
        dma_u8(state, SM8150_USB_XFER_DMA_NOTIFY_BUF_OFFSET);
    size_t length = 0u;
    enum sm8150_usb_xfer_status status;
    uint32_t offset = SM8150_USB_XFER_DMA_NOTIFY_TRB_OFFSET;

    if (state->notify_in_flight ||
        state->trb_in_flight[SM8150_USB_XFER_PHYS_NOTIFY_IN]) {
        return SM8150_USB_XFER_OK;
    }
    {
        enum sm8150_usb_status usb_status = sm8150_usb_ecm_next_notify(
            &state->ecm, buffer, SM8150_USB_XFER_DMA_NOTIFY_BUF_SIZE,
            &length);

        if (usb_status == SM8150_USB_ERR_NO_DATA) {
            return SM8150_USB_XFER_OK;
        }
        status = status_from_child(usb_status);
        if (status != SM8150_USB_XFER_OK) {
            return status;
        }
    }
    if (length == 0u || length > SM8150_USB_XFER_DMA_NOTIFY_BUF_SIZE) {
        return SM8150_USB_XFER_ERR_PROTOCOL;
    }
    status = xfer_dma_sync(state, SM8150_USB_XFER_DMA_NOTIFY_BUF_OFFSET,
                           length, false);
    if (status != SM8150_USB_XFER_OK) {
        return status;
    }
    xfer_prepare_trb(state, offset,
                     dma_pa_at(state, SM8150_USB_XFER_DMA_NOTIFY_BUF_OFFSET),
                     (uint32_t)length,
                     SM8150_USB_XFER_TRBCTL_NORMAL |
                         SM8150_USB_XFER_TRB_CTRL_IOC);
    status = xfer_start_transfer(state, SM8150_USB_XFER_PHYS_NOTIFY_IN,
                                 offset);
    if (status == SM8150_USB_XFER_OK) {
        state->notify_in_flight = true;
    }
    return status;
}

bool sm8150_usb_xfer_ecm_ready(const struct sm8150_usb_xfer_state *state)
{
    if (state == NULL || !state->initialized || !state->connected ||
        !state->ecm.initialized || !state->ecm.configured) {
        return false;
    }
    return state->ecm.data_alt == SM8150_USB_ECM_DATA_ALT_ACTIVE;
}

static enum sm8150_usb_xfer_status enable_ecm_endpoints(
    struct sm8150_usb_xfer_state *state)
{
    enum sm8150_usb_status status;

    /* DEPSTARTCFG resource index 2 resets non-control endpoints on
     * SET_CONFIGURATION (gadget.c:538-571, ep0.c:637-690). */
    {
        enum sm8150_usb_xfer_status cmd_status = xfer_ep_command(
            state, SM8150_USB_XFER_PHYS_EP0_OUT,
            SM8150_USB_DWC3_DEPCMD_DEPSTARTCFG |
                (2u << SM8150_USB_XFER_DEPCMD_PARAM_SHIFT),
            0u, 0u, 0u);
        if (cmd_status != SM8150_USB_XFER_OK) {
            return cmd_status;
        }
    }
    status = sm8150_usb_dwc3_ep_enable(
        SM8150_USB_XFER_PHYS_NOTIFY_IN, 3u,
        SM8150_USB_ECM_NOTIFY_MAX_PACKET, SM8150_USB_ECM_NOTIFY_HS_INTERVAL);
    if (status != SM8150_USB_OK) {
        return SM8150_USB_XFER_ERR_ENDPOINT;
    }
    status = sm8150_usb_dwc3_ep_enable(SM8150_USB_XFER_PHYS_BULK_OUT, 2u,
                                       SM8150_USB_ECM_HS_BULK_MAX_PACKET,
                                       0u);
    if (status != SM8150_USB_OK) {
        return SM8150_USB_XFER_ERR_ENDPOINT;
    }
    status = sm8150_usb_dwc3_ep_enable(SM8150_USB_XFER_PHYS_BULK_IN, 2u,
                                       SM8150_USB_ECM_HS_BULK_MAX_PACKET,
                                       0u);
    if (status != SM8150_USB_OK) {
        return SM8150_USB_XFER_ERR_ENDPOINT;
    }
    return SM8150_USB_XFER_OK;
}

static enum sm8150_usb_xfer_status ep0_handle_request(
    struct sm8150_usb_xfer_state *state,
    const struct sm8150_usb_ctrlrequest *request, uint32_t *response_len)
{
    uint8_t *data = dma_u8(state, SM8150_USB_XFER_DMA_EP0_DATA_OFFSET);
    uint8_t type = request->bm_request_type;
    uint16_t w_value = request->w_value;
    uint16_t w_index = request->w_index;
    uint16_t w_length = request->w_length;
    enum sm8150_usb_status usb_status;
    size_t length = 0u;

    *response_len = 0u;
    if ((type & SM8150_USB_XFER_USB_TYPE_MASK) ==
        SM8150_USB_XFER_USB_TYPE_STANDARD) {
        switch (request->b_request) {
        case SM8150_USB_XFER_USB_REQ_GET_STATUS:
            if (type != SM8150_USB_XFER_USB_DIR_IN ||
                w_value != 0u || w_length == 0u) {
                return SM8150_USB_XFER_ERR_UNSUPPORTED;
            }
            data[0] = 0u;
            data[1] = 0u;
            *response_len = 2u;
            return SM8150_USB_XFER_OK;
        case SM8150_USB_XFER_USB_REQ_SET_ADDRESS: {
            uint32_t dcfg = 0u;
            enum sm8150_usb_xfer_status status;

            if (type != 0u || w_length != 0u || w_value > 127u ||
                state->device_state == DEVICE_STATE_CONFIGURED) {
                return SM8150_USB_XFER_ERR_UNSUPPORTED;
            }
            status = xfer_reg_read(state, SM8150_USB_DWC3_DCFG, &dcfg);
            if (status != SM8150_USB_XFER_OK) {
                return status;
            }
            dcfg &= ~SM8150_USB_XFER_DCFG_DEVADDR_MASK;
            dcfg |= ((uint32_t)w_value << SM8150_USB_XFER_DCFG_DEVADDR_SHIFT) &
                    SM8150_USB_XFER_DCFG_DEVADDR_MASK;
            status = xfer_reg_write(state, SM8150_USB_DWC3_DCFG, dcfg);
            if (status != SM8150_USB_XFER_OK) {
                return status;
            }
            state->device_address = (uint8_t)w_value;
            state->device_state = (w_value == 0u)
                                      ? DEVICE_STATE_DEFAULT
                                      : DEVICE_STATE_ADDRESS;
            return SM8150_USB_XFER_OK;
        }
        case SM8150_USB_XFER_USB_REQ_GET_DESCRIPTOR: {
            uint8_t desc_type = (uint8_t)((w_value >> 8) & 0xffu);
            uint8_t desc_index = (uint8_t)(w_value & 0xffu);

            if (type != SM8150_USB_XFER_USB_DIR_IN ||
                (desc_type != SM8150_USB_XFER_USB_DT_STRING &&
                 w_index != 0u) ||
                (desc_type == SM8150_USB_XFER_USB_DT_STRING &&
                 w_index != 0u &&
                 w_index != SM8150_USB_XFER_USB_LANGID_EN_US)) {
                return SM8150_USB_XFER_ERR_UNSUPPORTED;
            }
            if (desc_type == SM8150_USB_XFER_USB_DT_DEVICE) {
                usb_status = sm8150_usb_build_device_descriptor(
                    &state->identity, data,
                    SM8150_USB_XFER_EP0_DATA_SIZE, &length);
            } else if (desc_type == SM8150_USB_XFER_USB_DT_CONFIG) {
                usb_status = sm8150_usb_build_config_descriptor(
                    &state->identity, data,
                    SM8150_USB_XFER_EP0_DATA_SIZE, &length);
            } else if (desc_type == SM8150_USB_XFER_USB_DT_STRING) {
                if (desc_index == 0u) {
                    data[0] = 4u;
                    data[1] = SM8150_USB_XFER_USB_DT_STRING;
                    data[2] =
                        (uint8_t)(SM8150_USB_XFER_USB_LANGID_EN_US & 0xffu);
                    data[3] =
                        (uint8_t)(SM8150_USB_XFER_USB_LANGID_EN_US >> 8);
                    length = 4u;
                    usb_status = SM8150_USB_OK;
                } else if (desc_index == state->identity.i_mac) {
                    usb_status = sm8150_usb_ecm_mac_string_descriptor(
                        &state->identity, data,
                        SM8150_USB_XFER_EP0_DATA_SIZE, &length);
                } else {
                    return SM8150_USB_XFER_ERR_UNSUPPORTED;
                }
            } else {
                return SM8150_USB_XFER_ERR_UNSUPPORTED;
            }
            if (usb_status != SM8150_USB_OK) {
                return status_from_child(usb_status);
            }
            *response_len = (uint32_t)length;
            return SM8150_USB_XFER_OK;
        }
        case SM8150_USB_XFER_USB_REQ_SET_CONFIGURATION: {
            enum sm8150_usb_xfer_status status;

            if (type != 0u || w_length != 0u || w_value > 1u) {
                return SM8150_USB_XFER_ERR_UNSUPPORTED;
            }
            if (w_value == 1u) {
                if (state->device_state == DEVICE_STATE_DEFAULT) {
                    return SM8150_USB_XFER_ERR_UNSUPPORTED;
                }
                status = enable_ecm_endpoints(state);
                if (status != SM8150_USB_XFER_OK) {
                    return status;
                }
                usb_status =
                    sm8150_usb_ecm_set_configuration(&state->ecm, 1u);
                if (usb_status != SM8150_USB_OK) {
                    return status_from_child(usb_status);
                }
                state->configured = true;
                state->device_state = DEVICE_STATE_CONFIGURED;
            } else {
                usb_status =
                    sm8150_usb_ecm_set_configuration(&state->ecm, 0u);
                if (usb_status != SM8150_USB_OK) {
                    return status_from_child(usb_status);
                }
                state->configured = false;
                state->device_state =
                    (state->device_address != 0u)
                        ? DEVICE_STATE_ADDRESS
                        : DEVICE_STATE_DEFAULT;
            }
            return SM8150_USB_XFER_OK;
        }
        case SM8150_USB_XFER_USB_REQ_GET_CONFIGURATION:
            if (type != SM8150_USB_XFER_USB_DIR_IN || w_value != 0u ||
                w_index != 0u || w_length == 0u) {
                return SM8150_USB_XFER_ERR_UNSUPPORTED;
            }
            data[0] = state->configured ? 1u : 0u;
            *response_len = 1u;
            return SM8150_USB_XFER_OK;
        case SM8150_USB_XFER_USB_REQ_SET_INTERFACE: {
            enum sm8150_usb_xfer_status status;

            if (type != SM8150_USB_XFER_USB_RECIP_INTERFACE ||
                w_length != 0u || (w_index & 0xff00u) != 0u ||
                w_value > 1u) {
                return SM8150_USB_XFER_ERR_UNSUPPORTED;
            }
            usb_status = sm8150_usb_ecm_set_interface(
                &state->ecm, (uint8_t)(w_index & 0xffu),
                (uint8_t)w_value);
            if (usb_status != SM8150_USB_OK) {
                return status_from_child(usb_status);
            }
            if ((uint8_t)(w_index & 0xffu) ==
                SM8150_USB_ECM_DATA_INTERFACE) {
                usb_status = sm8150_usb_ecm_queue_notify(
                    &state->ecm, w_value == SM8150_USB_ECM_DATA_ALT_ACTIVE);
                if (usb_status != SM8150_USB_OK) {
                    return status_from_child(usb_status);
                }
                status = kick_notify(state);
                if (status != SM8150_USB_XFER_OK) {
                    return status;
                }
                if (w_value == SM8150_USB_ECM_DATA_ALT_ACTIVE) {
                    status = arm_bulk_out(state);
                    if (status != SM8150_USB_XFER_OK) {
                        return status;
                    }
                }
            }
            return SM8150_USB_XFER_OK;
        }
        case SM8150_USB_XFER_USB_REQ_GET_INTERFACE: {
            uint8_t alt = 0u;

            if (type != (SM8150_USB_XFER_USB_DIR_IN |
                         SM8150_USB_XFER_USB_RECIP_INTERFACE) ||
                w_value != 0u || w_length == 0u ||
                (w_index & 0xff00u) != 0u) {
                return SM8150_USB_XFER_ERR_UNSUPPORTED;
            }
            usb_status = sm8150_usb_ecm_get_interface(
                &state->ecm, (uint8_t)(w_index & 0xffu), &alt);
            if (usb_status != SM8150_USB_OK) {
                return status_from_child(usb_status);
            }
            data[0] = alt;
            *response_len = 1u;
            return SM8150_USB_XFER_OK;
        }
        default:
            return SM8150_USB_XFER_ERR_UNSUPPORTED;
        }
    }
    if ((type & SM8150_USB_XFER_USB_TYPE_MASK) ==
        SM8150_USB_XFER_USB_TYPE_CLASS) {
        usb_status = sm8150_usb_ecm_handle_class_request(
            &state->ecm, request, data, SM8150_USB_XFER_EP0_DATA_SIZE,
            &length);
        if (usb_status != SM8150_USB_OK) {
            return status_from_child(usb_status);
        }
        *response_len = (uint32_t)length;
        return SM8150_USB_XFER_OK;
    }
    return SM8150_USB_XFER_ERR_UNSUPPORTED;
}

static enum sm8150_usb_xfer_status ep0_inspect_setup(
    struct sm8150_usb_xfer_state *state, const uint8_t setup[8])
{
    struct sm8150_usb_ctrlrequest request;
    uint32_t response_len = 0u;
    enum sm8150_usb_xfer_status status;

    request.bm_request_type = setup[0];
    request.b_request = setup[1];
    request.w_value = read_le16(setup + 2u);
    request.w_index = read_le16(setup + 4u);
    request.w_length = read_le16(setup + 6u);

    state->three_stage_setup = request.w_length != 0u;
    state->ep0_expect_in =
        (request.bm_request_type & SM8150_USB_XFER_USB_DIR_IN) != 0u;
    state->ep0_next_event = state->three_stage_setup ? EP0_NEXT_NRDY_DATA
                                                     : EP0_NEXT_NRDY_STATUS;

    status = ep0_handle_request(state, &request, &response_len);
    if (status == SM8150_USB_XFER_ERR_UNSUPPORTED) {
        return ep0_stall_and_restart(state);
    }
    if (status != SM8150_USB_XFER_OK) {
        state->stats.errors++;
        return status;
    }
    state->stats.ep0_requests_ok++;

    if (response_len > 0u) {
        uint32_t data_len = response_len;

        if (!state->ep0_expect_in) {
            return ep0_stall_and_restart(state);
        }
        if (data_len > request.w_length) {
            data_len = request.w_length;
        }
        if (data_len == 0u ||
            data_len > SM8150_USB_XFER_EP0_DATA_SIZE) {
            return ep0_stall_and_restart(state);
        }
        status = ep0_start_data_in(state, data_len);
        if (status != SM8150_USB_XFER_OK) {
            state->stats.errors++;
        }
        return status;
    }
    if (!state->three_stage_setup) {
        state->ep0_next_event = EP0_NEXT_NRDY_STATUS;
    }
    return SM8150_USB_XFER_OK;
}

static enum sm8150_usb_xfer_status ep0_complete(
    struct sm8150_usb_xfer_state *state, uint8_t physical_ep,
    uint32_t event_status)
{
    uint32_t trb_offset;
    enum sm8150_usb_xfer_status status;

    if (physical_ep != state->ep0_active_endpoint ||
        !state->trb_in_flight[physical_ep]) {
        return SM8150_USB_XFER_OK;
    }
    state->trb_in_flight[physical_ep] = false;
    trb_offset = ep0_trb_offset(state->ep0_active_trb);
    state->setup_packet_pending = false;

    switch (state->ep0_state) {
    case EP0_STATE_SETUP: {
        uint8_t setup[SM8150_USB_XFER_EP0_SETUP_LEN];
        size_t index;

        status = xfer_dma_sync(state, trb_offset,
                               SM8150_USB_XFER_TRB_SIZE, true);
        if (status != SM8150_USB_XFER_OK) {
            state->stats.errors++;
            return status;
        }
        state->stats.ep0_setups++;
        for (index = 0u; index < sizeof(setup); index++) {
            setup[index] =
                dma_cu8(state, trb_offset)[index];
        }
        return ep0_inspect_setup(state, setup);
    }
    case EP0_STATE_DATA: {
        uint32_t size;
        uint32_t trb_status;

        status = xfer_dma_sync(state, trb_offset,
                               SM8150_USB_XFER_TRB_SIZE, true);
        if (status != SM8150_USB_XFER_OK) {
            state->stats.errors++;
            return status;
        }
        size = read_le32(dma_cu8(state, trb_offset) + 8u);
        trb_status = (size >> SM8150_USB_XFER_TRB_TRBSTS_SHIFT) &
                     SM8150_USB_XFER_TRB_TRBSTS_MASK;
        if (trb_status == SM8150_USB_XFER_TRB_STS_SETUP_PENDING) {
            state->setup_packet_pending = true;
            state->ep0_next_event = EP0_NEXT_NRDY_STATUS;
            return SM8150_USB_XFER_OK;
        }
        if ((event_status & SM8150_USB_XFER_DEPEVT_STATUS_BUSERR) != 0u) {
            state->stats.errors++;
            return ep0_stall_and_restart(state);
        }
        state->stats.ep0_data_completed++;
        state->ep0_next_event = EP0_NEXT_NRDY_STATUS;
        return SM8150_USB_XFER_OK;
    }
    case EP0_STATE_STATUS:
        state->stats.ep0_status_completed++;
        state->ep0_state = EP0_STATE_SETUP;
        state->ep0_next_event = EP0_NEXT_NONE;
        return ep0_arm_setup(state);
    default:
        return SM8150_USB_XFER_OK;
    }
}

static enum sm8150_usb_xfer_status ep0_xfer_not_ready(
    struct sm8150_usb_xfer_state *state, uint8_t physical_ep,
    uint32_t event_status)
{
    uint32_t phase = event_status;

    if (phase == SM8150_USB_XFER_DEPEVT_STATUS_CONTROL_STATUS) {
        enum sm8150_usb_xfer_status status;

        if (state->ep0_next_event != EP0_NEXT_NRDY_STATUS) {
            return SM8150_USB_XFER_OK;
        }
        if (state->setup_packet_pending) {
            return ep0_stall_and_restart(state);
        }
        status = ep0_start_status(state, physical_ep);
        if (status != SM8150_USB_XFER_OK) {
            state->stats.errors++;
        }
        return status;
    }
    if (phase == SM8150_USB_XFER_DEPEVT_STATUS_CONTROL_DATA) {
        if (!state->connected) {
            return SM8150_USB_XFER_OK;
        }
        if ((physical_ep == SM8150_USB_XFER_PHYS_EP0_IN) !=
            state->ep0_expect_in) {
            state->stats.errors++;
            return ep0_stall_and_restart(state);
        }
        return SM8150_USB_XFER_OK;
    }
    return SM8150_USB_XFER_OK;
}

static enum sm8150_usb_xfer_status complete_bulk_in(
    struct sm8150_usb_xfer_state *state, uint32_t event_status)
{
    uint32_t offset = SM8150_USB_XFER_DMA_BULK_IN_TRB_OFFSET;
    enum sm8150_usb_xfer_status status;

    if (!state->trb_in_flight[SM8150_USB_XFER_PHYS_BULK_IN]) {
        return SM8150_USB_XFER_OK;
    }
    state->trb_in_flight[SM8150_USB_XFER_PHYS_BULK_IN] = false;
    state->stats.tx_completed++;
    if ((event_status & SM8150_USB_XFER_DEPEVT_STATUS_BUSERR) != 0u) {
        state->stats.errors++;
        state->bulk_in_zlp_pending = false;
        return SM8150_USB_XFER_OK;
    }
    if (state->bulk_in_zlp_pending) {
        state->bulk_in_zlp_pending = false;
        xfer_prepare_trb(state, offset,
                         dma_pa_at(state, SM8150_USB_XFER_DMA_BULK_IN_OFFSET),
                         0u,
                         SM8150_USB_XFER_TRBCTL_NORMAL |
                             SM8150_USB_XFER_TRB_CTRL_IOC);
        status = xfer_start_transfer(state, SM8150_USB_XFER_PHYS_BULK_IN,
                                     offset);
        if (status == SM8150_USB_XFER_OK) {
            state->stats.tx_zlp++;
        } else {
            state->stats.errors++;
        }
        return status;
    }
    return SM8150_USB_XFER_OK;
}

static enum sm8150_usb_xfer_status complete_bulk_out(
    struct sm8150_usb_xfer_state *state, uint32_t event_status)
{
    uint32_t trb_offset = SM8150_USB_XFER_DMA_BULK_OUT_TRB_OFFSET;
    uint32_t buffer_offset = SM8150_USB_XFER_DMA_BULK_OUT_OFFSET;
    uint32_t residual;
    uint32_t actual;
    enum sm8150_usb_xfer_status status;
    enum sm8150_usb_status usb_status;

    if (!state->trb_in_flight[SM8150_USB_XFER_PHYS_BULK_OUT]) {
        return SM8150_USB_XFER_OK;
    }
    state->trb_in_flight[SM8150_USB_XFER_PHYS_BULK_OUT] = false;
    status = xfer_dma_sync(state, trb_offset, SM8150_USB_XFER_TRB_SIZE,
                           true);
    if (status != SM8150_USB_XFER_OK) {
        state->stats.rx_errors++;
        return status;
    }
    status = xfer_dma_sync(state, buffer_offset,
                           SM8150_USB_XFER_DMA_BULK_BUF_SIZE, true);
    if (status != SM8150_USB_XFER_OK) {
        state->stats.rx_errors++;
        return status;
    }
    residual = read_le32(dma_cu8(state, trb_offset) + 8u) &
               SM8150_USB_XFER_TRB_SIZE_MASK;
    if ((event_status & SM8150_USB_XFER_DEPEVT_STATUS_BUSERR) != 0u ||
        residual > state->bulk_out_requested) {
        state->stats.rx_errors++;
        state->stats.errors++;
    } else {
        actual = (uint32_t)state->bulk_out_requested - residual;
        if (actual > 0u) {
            size_t frame_len = 0u;

            usb_status = sm8150_usb_ecm_rx_frame(
                &state->ecm, dma_cu8(state, buffer_offset), actual,
                state->rx_frame, sizeof(state->rx_frame), &frame_len);
            if (usb_status == SM8150_USB_OK) {
                state->stats.rx_completed++;
                state->stats.rx_delivered++;
                if (state->rx_callback != NULL) {
                    (void)state->rx_callback(state->rx_ctx,
                                             state->rx_frame, frame_len);
                }
            } else {
                state->stats.rx_errors++;
            }
        }
    }
    return arm_bulk_out(state);
}

static enum sm8150_usb_xfer_status process_endpoint_event(
    struct sm8150_usb_xfer_state *state, uint32_t raw)
{
    uint8_t physical_ep =
        (uint8_t)((raw >> SM8150_USB_XFER_DEPEVT_EP_SHIFT) &
                  SM8150_USB_XFER_DEPEVT_EP_MASK);
    uint32_t event = (raw >> SM8150_USB_XFER_DEPEVT_EVENT_SHIFT) &
                     SM8150_USB_XFER_DEPEVT_EVENT_MASK;
    uint32_t event_status = (raw >> SM8150_USB_XFER_DEPEVT_STATUS_SHIFT) &
                            SM8150_USB_XFER_DEPEVT_STATUS_MASK;

    if (physical_ep == SM8150_USB_XFER_PHYS_EP0_OUT ||
        physical_ep == SM8150_USB_XFER_PHYS_EP0_IN) {
        if (event == SM8150_USB_XFER_DEPEVT_XFERCOMPLETE) {
            return ep0_complete(state, physical_ep, event_status);
        }
        if (event == SM8150_USB_XFER_DEPEVT_XFERNOTREADY) {
            return ep0_xfer_not_ready(state, physical_ep, event_status);
        }
        return SM8150_USB_XFER_OK;
    }
    if (physical_ep == SM8150_USB_XFER_PHYS_NOTIFY_IN) {
        if (event == SM8150_USB_XFER_DEPEVT_XFERCOMPLETE) {
            enum sm8150_usb_xfer_status status;

            if (!state->trb_in_flight[SM8150_USB_XFER_PHYS_NOTIFY_IN]) {
                return SM8150_USB_XFER_OK;
            }
            state->trb_in_flight[SM8150_USB_XFER_PHYS_NOTIFY_IN] = false;
            state->notify_in_flight = false;
            if ((event_status & SM8150_USB_XFER_DEPEVT_STATUS_BUSERR) !=
                0u) {
                state->stats.errors++;
                return SM8150_USB_XFER_OK;
            }
            state->stats.notify_completed++;
            status = kick_notify(state);
            if (status != SM8150_USB_XFER_OK) {
                state->stats.errors++;
            }
            return status;
        }
        if (event == SM8150_USB_XFER_DEPEVT_XFERNOTREADY) {
            enum sm8150_usb_xfer_status status = kick_notify(state);
            if (status != SM8150_USB_XFER_OK) {
                state->stats.errors++;
            }
            return status;
        }
        return SM8150_USB_XFER_OK;
    }
    if (physical_ep == SM8150_USB_XFER_PHYS_BULK_OUT) {
        if (event == SM8150_USB_XFER_DEPEVT_XFERCOMPLETE) {
            enum sm8150_usb_xfer_status status =
                complete_bulk_out(state, event_status);
            if (status != SM8150_USB_XFER_OK) {
                state->stats.errors++;
            }
            return status;
        }
        if (event == SM8150_USB_XFER_DEPEVT_XFERNOTREADY) {
            enum sm8150_usb_xfer_status status = arm_bulk_out(state);
            if (status != SM8150_USB_XFER_OK) {
                state->stats.errors++;
            }
            return status;
        }
        return SM8150_USB_XFER_OK;
    }
    if (physical_ep == SM8150_USB_XFER_PHYS_BULK_IN) {
        if (event == SM8150_USB_XFER_DEPEVT_XFERCOMPLETE) {
            enum sm8150_usb_xfer_status status =
                complete_bulk_in(state, event_status);
            if (status != SM8150_USB_XFER_OK) {
                state->stats.errors++;
            }
            return status;
        }
        return SM8150_USB_XFER_OK;
    }
    return SM8150_USB_XFER_OK;
}

static enum sm8150_usb_xfer_status reset_endpoint_state(
    struct sm8150_usb_xfer_state *state)
{
    size_t index;

    for (index = 0u; index < SM8150_USB_XFER_MAX_PHYSICAL_EP; index++) {
        state->trb_in_flight[index] = false;
    }
    state->notify_in_flight = false;
    state->bulk_in_zlp_pending = false;
    state->bulk_out_requested = 0u;
    state->ep0_state = EP0_STATE_UNCONNECTED;
    state->ep0_next_event = EP0_NEXT_NONE;
    state->three_stage_setup = false;
    state->ep0_expect_in = false;
    state->setup_packet_pending = false;
    state->configured = false;
    state->device_state = DEVICE_STATE_DEFAULT;
    state->device_address = 0u;
    (void)sm8150_usb_ecm_set_configuration(&state->ecm, 0u);
    return SM8150_USB_XFER_OK;
}

static enum sm8150_usb_xfer_status process_device_event(
    struct sm8150_usb_xfer_state *state, uint32_t raw)
{
    uint32_t event_type = (raw >> SM8150_USB_XFER_EVENT_TYPE_SHIFT) &
                          SM8150_USB_XFER_EVENT_TYPE_MASK;
    uint32_t event_info = (raw >> SM8150_USB_XFER_EVENT_INFO_SHIFT) &
                          SM8150_USB_XFER_EVENT_INFO_MASK;

    switch (event_type) {
    case SM8150_USB_XFER_DEV_EVT_DISCONNECT: {
        enum sm8150_usb_xfer_status status = reset_endpoint_state(state);

        state->stats.device_disconnects++;
        state->connected = false;
        return status;
    }
    case SM8150_USB_XFER_DEV_EVT_RESET: {
        enum sm8150_usb_xfer_status status;
        uint32_t dcfg = 0u;

        status = reset_endpoint_state(state);
        if (status != SM8150_USB_XFER_OK) {
            return status;
        }
        status = xfer_reg_read(state, SM8150_USB_DWC3_DCFG, &dcfg);
        if (status != SM8150_USB_XFER_OK) {
            state->stats.errors++;
            return status;
        }
        dcfg &= ~SM8150_USB_XFER_DCFG_DEVADDR_MASK;
        status = xfer_reg_write(state, SM8150_USB_DWC3_DCFG, dcfg);
        if (status != SM8150_USB_XFER_OK) {
            state->stats.errors++;
            return status;
        }
        state->connected = true;
        state->stats.device_resets++;
        status = ep0_arm_setup(state);
        if (status != SM8150_USB_XFER_OK) {
            state->stats.errors++;
        }
        return status;
    }
    case SM8150_USB_XFER_DEV_EVT_CONNECT_DONE: {
        uint32_t dsts = 0u;
        enum sm8150_usb_xfer_status status;

        status = xfer_reg_read(state, SM8150_USB_DWC3_DSTS, &dsts);
        if (status != SM8150_USB_XFER_OK) {
            state->stats.errors++;
            return status;
        }
        state->stats.last_speed = dsts & 0x7u;
        state->stats.connect_done++;
        if (!state->connected) {
            state->connected = true;
        }
        return SM8150_USB_XFER_OK;
    }
    case SM8150_USB_XFER_DEV_EVT_LINK_STATUS_CHANGE:
        state->stats.last_link_state = event_info & 0x0fu;
        state->stats.link_state_changes++;
        return SM8150_USB_XFER_OK;
    case SM8150_USB_XFER_DEV_EVT_WAKEUP:
    case SM8150_USB_XFER_DEV_EVT_HIBER_REQ:
    case SM8150_USB_XFER_DEV_EVT_SUSPEND:
    case SM8150_USB_XFER_DEV_EVT_SOF:
    case SM8150_USB_XFER_DEV_EVT_ERRATIC_ERROR:
    case SM8150_USB_XFER_DEV_EVT_CMD_CMPL:
    case SM8150_USB_XFER_DEV_EVT_OVERFLOW:
        return SM8150_USB_XFER_OK;
    default:
        state->stats.errors++;
        return SM8150_USB_XFER_OK;
    }
}

static enum sm8150_usb_xfer_status process_event(
    struct sm8150_usb_xfer_state *state, uint32_t raw)
{
    if ((raw & SM8150_USB_XFER_EVENT_IS_DEVSPEC) == 0u) {
        state->stats.endpoint_events++;
        return process_endpoint_event(state, raw);
    }
    if (((raw >> SM8150_USB_XFER_EVENT_TYPE7_SHIFT) &
         SM8150_USB_XFER_EVENT_TYPE7_MASK) != 0u) {
        state->stats.errors++;
        return SM8150_USB_XFER_OK;
    }
    state->stats.device_events++;
    return process_device_event(state, raw);
}

enum sm8150_usb_xfer_status sm8150_usb_xfer_init(
    struct sm8150_usb_xfer_state *state,
    const struct sm8150_usb_xfer_hw *hw,
    void *dma_base, uint64_t dma_base_pa,
    const struct sm8150_usb_ecm_identity *identity)
{
    enum sm8150_usb_xfer_status status;
    enum sm8150_usb_status usb_status;
    size_t index;

    if (state == NULL) {
        return SM8150_USB_XFER_ERR_INVALID_ARGUMENT;
    }
    state->initialized = false;
    if (hw == NULL || hw->read32 == NULL || hw->write32 == NULL ||
        hw->delay_us == NULL || hw->dma_flush == NULL ||
        hw->dma_invalidate == NULL || dma_base == NULL ||
        dma_base_pa == 0u ||
        (dma_base_pa & (SM8150_USB_XFER_DMA_ALIGN - 1u)) != 0u ||
        ((uintptr_t)dma_base & (SM8150_USB_XFER_DMA_ALIGN - 1u)) != 0u) {
        return SM8150_USB_XFER_ERR_INVALID_ARGUMENT;
    }
    for (index = 0u; index < SM8150_USB_XFER_DMA_SIZE; index++) {
        ((uint8_t *)dma_base)[index] = 0u;
    }
    state->hw = *hw;
    state->dma = (uint8_t *)dma_base;
    state->dma_pa = dma_base_pa;
    state->event_lpos = 0u;
    state->ep0_state = EP0_STATE_UNCONNECTED;
    state->ep0_next_event = EP0_NEXT_NONE;
    state->device_state = DEVICE_STATE_DEFAULT;
    state->device_address = 0u;
    state->ep0_active_trb = 0u;
    state->ep0_active_endpoint = 0u;
    state->ep0_trb_index = 0u;
    state->connected = false;
    state->configured = false;
    state->three_stage_setup = false;
    state->ep0_expect_in = false;
    state->setup_packet_pending = false;
    state->notify_in_flight = false;
    state->bulk_in_zlp_pending = false;
    state->bulk_in_frame_len = 0u;
    state->bulk_out_requested = 0u;
    state->rx_callback = NULL;
    state->rx_ctx = NULL;
    for (index = 0u; index < SM8150_USB_XFER_MAX_PHYSICAL_EP; index++) {
        state->trb_in_flight[index] = false;
    }
    for (index = 0u; index < sizeof(state->stats); index++) {
        ((uint8_t *)&state->stats)[index] = 0u;
    }
    usb_status = sm8150_usb_ecm_init(&state->ecm, identity);
    if (usb_status != SM8150_USB_OK) {
        return status_from_child(usb_status);
    }
    state->identity = *identity;
    state->initialized = true;
    /* dwc3_gadget_start() -> dwc3_ep0_out_start() (gadget.c:2835-2922). */
    status = ep0_arm_setup(state);
    if (status != SM8150_USB_XFER_OK) {
        state->initialized = false;
        return status;
    }
    return SM8150_USB_XFER_OK;
}

void sm8150_usb_xfer_deinit(struct sm8150_usb_xfer_state *state)
{
    if (state == NULL) {
        return;
    }
    state->initialized = false;
}

enum sm8150_usb_xfer_status sm8150_usb_xfer_poll(
    struct sm8150_usb_xfer_state *state)
{
    enum sm8150_usb_xfer_status status;
    enum sm8150_usb_xfer_status first_error = SM8150_USB_XFER_OK;
    uint32_t count = 0u;
    uint32_t processed = 0u;

    if (state == NULL) {
        return SM8150_USB_XFER_ERR_INVALID_ARGUMENT;
    }
    if (!state->initialized) {
        return SM8150_USB_XFER_ERR_NOT_INITIALIZED;
    }
    status = xfer_reg_read(
        state, SM8150_USB_DWC3_GEVNTCOUNT(0u), &count);
    if (status != SM8150_USB_XFER_OK) {
        return status;
    }
    count &= SM8150_USB_GLUE_EVENT_COUNT_MASK;
    if (count == 0u) {
        return SM8150_USB_XFER_OK;
    }
    if ((count & 0x3u) != 0u ||
        count > SM8150_USB_GLUE_EVENT_BUFFER_SIZE) {
        state->stats.errors++;
        return SM8150_USB_XFER_ERR_PROTOCOL;
    }
    status = xfer_dma_sync(state, SM8150_USB_XFER_DMA_EVENT_OFFSET,
                           SM8150_USB_GLUE_EVENT_BUFFER_SIZE, true);
    if (status != SM8150_USB_XFER_OK) {
        state->stats.errors++;
        return status;
    }
    while (processed < count) {
        uint32_t raw = read_le32(
            dma_cu8(state, SM8150_USB_XFER_DMA_EVENT_OFFSET +
                               state->event_lpos));

        state->stats.events++;
        status = process_event(state, raw);
        if (status != SM8150_USB_XFER_OK &&
            first_error == SM8150_USB_XFER_OK) {
            first_error = status;
        }
        state->event_lpos = (state->event_lpos + 4u) %
                            SM8150_USB_GLUE_EVENT_BUFFER_SIZE;
        processed += 4u;
    }
    status = xfer_reg_write(state, SM8150_USB_DWC3_GEVNTCOUNT(0u), count);
    if (status != SM8150_USB_XFER_OK) {
        state->stats.errors++;
        return status;
    }
    return first_error;
}

enum sm8150_usb_xfer_status sm8150_usb_xfer_tx_ecm(
    struct sm8150_usb_xfer_state *state, const uint8_t *frame,
    size_t frame_len)
{
    uint8_t *buffer;
    size_t out_len = 0u;
    bool needs_zlp = false;
    enum sm8150_usb_status usb_status;
    enum sm8150_usb_xfer_status status;
    uint32_t offset = SM8150_USB_XFER_DMA_BULK_IN_TRB_OFFSET;

    if (state == NULL || frame == NULL) {
        return SM8150_USB_XFER_ERR_INVALID_ARGUMENT;
    }
    if (!state->initialized) {
        return SM8150_USB_XFER_ERR_NOT_INITIALIZED;
    }
    if (!sm8150_usb_xfer_ecm_ready(state)) {
        return SM8150_USB_XFER_ERR_INVALID_STATE;
    }
    if (state->trb_in_flight[SM8150_USB_XFER_PHYS_BULK_IN] ||
        state->bulk_in_zlp_pending) {
        return SM8150_USB_XFER_ERR_BUSY;
    }
    buffer = dma_u8(state, SM8150_USB_XFER_DMA_BULK_IN_OFFSET);
    usb_status = sm8150_usb_ecm_tx_prepare(
        &state->ecm, frame, frame_len, SM8150_USB_ECM_HS_BULK_MAX_PACKET,
        true, buffer, SM8150_USB_XFER_DMA_BULK_BUF_SIZE, &out_len,
        &needs_zlp);
    if (usb_status != SM8150_USB_OK) {
        return status_from_child(usb_status);
    }
    if (out_len == 0u || out_len > SM8150_USB_XFER_DMA_BULK_BUF_SIZE) {
        return SM8150_USB_XFER_ERR_PROTOCOL;
    }
    status = xfer_dma_sync(state, SM8150_USB_XFER_DMA_BULK_IN_OFFSET,
                           out_len, false);
    if (status != SM8150_USB_XFER_OK) {
        return status;
    }
    xfer_prepare_trb(state, offset,
                     dma_pa_at(state, SM8150_USB_XFER_DMA_BULK_IN_OFFSET),
                     (uint32_t)out_len,
                     SM8150_USB_XFER_TRBCTL_NORMAL |
                         SM8150_USB_XFER_TRB_CTRL_IOC);
    status = xfer_start_transfer(state, SM8150_USB_XFER_PHYS_BULK_IN,
                                 offset);
    if (status != SM8150_USB_XFER_OK) {
        state->stats.errors++;
        return status;
    }
    state->bulk_in_frame_len = (uint16_t)out_len;
    state->bulk_in_zlp_pending = needs_zlp;
    state->stats.tx_frames++;
    return SM8150_USB_XFER_OK;
}

void sm8150_usb_xfer_set_rx_callback(struct sm8150_usb_xfer_state *state,
                                     sm8150_usb_xfer_rx_fn callback,
                                     void *ctx)
{
    if (state == NULL) {
        return;
    }
    state->rx_callback = callback;
    state->rx_ctx = ctx;
}

const struct sm8150_usb_xfer_stats *sm8150_usb_xfer_stats(
    const struct sm8150_usb_xfer_state *state)
{
    if (state == NULL) {
        return NULL;
    }
    return &state->stats;
}
