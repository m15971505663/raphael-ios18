/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * SM8150/raphael DWC3 device event/TRB/EP0/CDC-ECM transfer engine
 * (T-M1-26).
 *
 * Hardware facts are cited from the pinned mainline Linux commit
 * adc218676eef25575469234709c2d87185ca223a (pins/linux-reference.toml):
 *   - event buffer layout/registers and device/endpoint event encodings:
 *     drivers/usb/dwc3/core.h:54-79,147-150,350-351,1405-1536;
 *     drivers/usb/dwc3/core.c:544-565 (GEVNTADRLO/HI, GEVNTSIZ, stale
 *     GEVNTCOUNT clear); drivers/usb/dwc3/gadget.c:4382-4460,4460-4520
 *     (event decode, mask/copy/ack, 4-byte entries); DWC3_GEVNTCOUNT_MASK
 *     0xfffc (core.h:78).
 *   - TRB format/control/status: drivers/usb/dwc3/core.h:713,838-886.
 *   - endpoint command encoding/sequence and poll timeout 5000:
 *     drivers/usb/dwc3/core.h:566-591; drivers/usb/dwc3/gadget.c:283-455
 *     (clear SUSPHY/ENBLSLPM for HS/FS, DEPCMDPAR0/1/2, CMDACT/status poll),
 *     456-476 (SETTRANSFRESOURCE), 538-571 (DEPSTARTCFG 0/2),
 *     573-653 (SETEPCONFIG), 1200-1356 (normal/control TRB flags),
 *     1603-1692 (STARTTRANSFER param0=upper/param1=lower TRB address),
 *     2835-2922/3940-4138 (gadget start/EP0 init/reset/conndone),
 *     3636-3660 (XferComplete giveback); drivers/usb/dwc3/ep0.c:36-87
 *     (EP0 TRB flags/STARTTRANSFER), 223-303 (stall/restart, 8-byte setup
 *     TRB into ep0_trb), 595-690 (SET_ADDRESS/SET_CONFIGURATION),
 *     789-980 (standard/control setup, data and status completion),
 *     1067-1220 (status TRB, XferNotReady, EP0 event dispatch).
 *   - standard/CDC descriptor/class constants:
 *     include/uapi/linux/usb/ch9.h:48-87,237-242,288-307;
 *     drivers/usb/gadget/function/f_ecm.c:364-455,457-607;
 *     include/uapi/linux/usb/cdc.h:233-307.
 *   - DMA buffer layout is project design (see offsets below); event buffer
 *     4096 B / EP0 buffer 512 B / 2 EP0 TRBs mirror Linux core.h:48,54 and
 *     gadget.c:4569-4578.
 *
 * Portable C11 only: no libc, allocation, MMIO outside callbacks, locks or
 * IOKit. Single event pump context; not reentrant. Errors propagate without
 * retries; a failed event pump returns the first error after acknowledging
 * the consumed event count.
 */
#ifndef RAPHAEL_SM8150_USB_XFER_H
#define RAPHAEL_SM8150_USB_XFER_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "sm8150_usb.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Register/command/TRB constants not already in sm8150_usb.h. */
#define SM8150_USB_XFER_DCFG_DEVADDR_SHIFT 3u
#define SM8150_USB_XFER_DCFG_DEVADDR_MASK (0x7fu << 3)
#define SM8150_USB_XFER_DEPCMD_STARTTRANSFER 0x06u
#define SM8150_USB_XFER_DEPCMD_SETSTALL 0x04u
#define SM8150_USB_XFER_DEPCMD_ENDTRANSFER 0x08u
#define SM8150_USB_XFER_DEPCMD_CMDIOC 0x00000100u
#define SM8150_USB_XFER_DEPCMD_STATUS_SHIFT 12u
#define SM8150_USB_XFER_DEPCMD_STATUS_MASK 0x0fu
#define SM8150_USB_XFER_DEPCMD_CMDACT 0x00000400u
#define SM8150_USB_XFER_DEPCMD_PARAM_SHIFT 16u
#define SM8150_USB_XFER_DEPCMD_POLL_COUNT 5000u

#define SM8150_USB_XFER_TRB_SIZE_MASK 0x00ffffffu
#define SM8150_USB_XFER_TRB_TRBSTS_SHIFT 28u
#define SM8150_USB_XFER_TRB_TRBSTS_MASK 0x0fu
#define SM8150_USB_XFER_TRB_STS_SETUP_PENDING 2u
#define SM8150_USB_XFER_TRB_CTRL_HWO 0x00000001u
#define SM8150_USB_XFER_TRB_CTRL_LST 0x00000002u
#define SM8150_USB_XFER_TRB_CTRL_CHN 0x00000004u
#define SM8150_USB_XFER_TRB_CTRL_CSP 0x00000008u
#define SM8150_USB_XFER_TRB_CTRL_TRBCTL(n) (((n) & 0x3fu) << 4)
#define SM8150_USB_XFER_TRB_CTRL_ISP_IMI 0x00000400u
#define SM8150_USB_XFER_TRB_CTRL_IOC 0x00000800u
#define SM8150_USB_XFER_TRBCTL_NORMAL SM8150_USB_XFER_TRB_CTRL_TRBCTL(1u)
#define SM8150_USB_XFER_TRBCTL_CONTROL_SETUP \
    SM8150_USB_XFER_TRB_CTRL_TRBCTL(2u)
#define SM8150_USB_XFER_TRBCTL_CONTROL_STATUS2 \
    SM8150_USB_XFER_TRB_CTRL_TRBCTL(3u)
#define SM8150_USB_XFER_TRBCTL_CONTROL_STATUS3 \
    SM8150_USB_XFER_TRB_CTRL_TRBCTL(4u)
#define SM8150_USB_XFER_TRBCTL_CONTROL_DATA \
    SM8150_USB_XFER_TRB_CTRL_TRBCTL(5u)

/* Event word layout (core.h:1405-1536). */
#define SM8150_USB_XFER_EVENT_IS_DEVSPEC 0x00000001u
#define SM8150_USB_XFER_EVENT_TYPE7_SHIFT 1u
#define SM8150_USB_XFER_EVENT_TYPE7_MASK 0x0000007fu
#define SM8150_USB_XFER_EVENT_TYPE_SHIFT 8u
#define SM8150_USB_XFER_EVENT_TYPE_MASK 0x0000000fu
#define SM8150_USB_XFER_EVENT_INFO_SHIFT 16u
#define SM8150_USB_XFER_EVENT_INFO_MASK 0x000001ffu
#define SM8150_USB_XFER_DEPEVT_EP_SHIFT 1u
#define SM8150_USB_XFER_DEPEVT_EP_MASK 0x0000001fu
#define SM8150_USB_XFER_DEPEVT_EVENT_SHIFT 6u
#define SM8150_USB_XFER_DEPEVT_EVENT_MASK 0x0000000fu
#define SM8150_USB_XFER_DEPEVT_STATUS_SHIFT 12u
#define SM8150_USB_XFER_DEPEVT_STATUS_MASK 0x0000000fu
#define SM8150_USB_XFER_DEPEVT_PARAM_SHIFT 16u
#define SM8150_USB_XFER_DEPEVT_PARAM_MASK 0x0000ffffu

#define SM8150_USB_XFER_DEPEVT_XFERCOMPLETE 0x01u
#define SM8150_USB_XFER_DEPEVT_XFERINPROGRESS 0x02u
#define SM8150_USB_XFER_DEPEVT_XFERNOTREADY 0x03u
#define SM8150_USB_XFER_DEPEVT_RXTXFIFOEVT 0x04u
#define SM8150_USB_XFER_DEPEVT_STREAMEVT 0x06u
#define SM8150_USB_XFER_DEPEVT_EPCMDCMPLT 0x07u
#define SM8150_USB_XFER_DEPEVT_STATUS_CONTROL_DATA 1u
#define SM8150_USB_XFER_DEPEVT_STATUS_CONTROL_STATUS 2u
#define SM8150_USB_XFER_DEPEVT_STATUS_BUSERR 0x01u

#define SM8150_USB_XFER_DEV_EVT_DISCONNECT 0u
#define SM8150_USB_XFER_DEV_EVT_RESET 1u
#define SM8150_USB_XFER_DEV_EVT_CONNECT_DONE 2u
#define SM8150_USB_XFER_DEV_EVT_LINK_STATUS_CHANGE 3u
#define SM8150_USB_XFER_DEV_EVT_WAKEUP 4u
#define SM8150_USB_XFER_DEV_EVT_HIBER_REQ 5u
#define SM8150_USB_XFER_DEV_EVT_SUSPEND 6u
#define SM8150_USB_XFER_DEV_EVT_SOF 7u
#define SM8150_USB_XFER_DEV_EVT_ERRATIC_ERROR 9u
#define SM8150_USB_XFER_DEV_EVT_CMD_CMPL 10u
#define SM8150_USB_XFER_DEV_EVT_OVERFLOW 11u

/* Standard request constants (include/uapi/linux/usb/ch9.h:48-87,237-242). */
#define SM8150_USB_XFER_USB_DIR_IN 0x80u
#define SM8150_USB_XFER_USB_TYPE_MASK 0x60u
#define SM8150_USB_XFER_USB_TYPE_STANDARD 0x00u
#define SM8150_USB_XFER_USB_TYPE_CLASS 0x20u
#define SM8150_USB_XFER_USB_RECIP_MASK 0x1fu
#define SM8150_USB_XFER_USB_RECIP_DEVICE 0x00u
#define SM8150_USB_XFER_USB_RECIP_INTERFACE 0x01u
#define SM8150_USB_XFER_USB_RECIP_ENDPOINT 0x02u
#define SM8150_USB_XFER_USB_REQ_GET_STATUS 0x00u
#define SM8150_USB_XFER_USB_REQ_SET_ADDRESS 0x05u
#define SM8150_USB_XFER_USB_REQ_GET_DESCRIPTOR 0x06u
#define SM8150_USB_XFER_USB_REQ_GET_CONFIGURATION 0x08u
#define SM8150_USB_XFER_USB_REQ_SET_CONFIGURATION 0x09u
#define SM8150_USB_XFER_USB_REQ_GET_INTERFACE 0x0au
#define SM8150_USB_XFER_USB_REQ_SET_INTERFACE 0x0bu
#define SM8150_USB_XFER_USB_DT_DEVICE 0x01u
#define SM8150_USB_XFER_USB_DT_CONFIG 0x02u
#define SM8150_USB_XFER_USB_DT_STRING 0x03u
#define SM8150_USB_XFER_USB_LANGID_EN_US 0x0409u
#define SM8150_USB_XFER_USB_STRING_DESC_HEADER 2u

/* Continuation/DMA layout (project design; sizes mirror pinned Linux). */
#define SM8150_USB_XFER_DMA_EVENT_OFFSET 0x0000u
#define SM8150_USB_XFER_DMA_EP0_TRB_OFFSET 0x1000u
#define SM8150_USB_XFER_DMA_EP0_DATA_OFFSET 0x1040u
#define SM8150_USB_XFER_DMA_NOTIFY_BUF_OFFSET 0x1240u
#define SM8150_USB_XFER_DMA_NOTIFY_BUF_SIZE 0x20u
#define SM8150_USB_XFER_DMA_BULK_IN_OFFSET 0x1280u
#define SM8150_USB_XFER_DMA_BULK_OUT_OFFSET 0x1a80u
#define SM8150_USB_XFER_DMA_BULK_BUF_SIZE 0x800u
#define SM8150_USB_XFER_DMA_NOTIFY_TRB_OFFSET 0x2280u
#define SM8150_USB_XFER_DMA_BULK_IN_TRB_OFFSET 0x2290u
#define SM8150_USB_XFER_DMA_BULK_OUT_TRB_OFFSET 0x22a0u
#define SM8150_USB_XFER_DMA_SIZE 0x3000u
#define SM8150_USB_XFER_DMA_ALIGN 0x1000u
#define SM8150_USB_XFER_TRB_SIZE 16u
#define SM8150_USB_XFER_EP0_TRB_COUNT 2u
#define SM8150_USB_XFER_EP0_SETUP_LEN 8u
#define SM8150_USB_XFER_EP0_DATA_SIZE 512u
#define SM8150_USB_XFER_MAX_PHYSICAL_EP 6u

struct sm8150_usb_trb {
    uint32_t bpl;
    uint32_t bph;
    uint32_t size;
    uint32_t ctrl;
};
_Static_assert(sizeof(struct sm8150_usb_trb) == SM8150_USB_XFER_TRB_SIZE,
               "DWC3 TRB must be 16 bytes (core.h:875-886)");

/* Physical endpoint numbers (sm8150_usb.h:209-211). */
#define SM8150_USB_XFER_PHYS_EP0_OUT 0u
#define SM8150_USB_XFER_PHYS_EP0_IN 1u
#define SM8150_USB_XFER_PHYS_NOTIFY_IN SM8150_USB_ECM_NOTIFY_PHYS_EP
#define SM8150_USB_XFER_PHYS_BULK_OUT SM8150_USB_ECM_BULK_OUT_PHYS_EP
#define SM8150_USB_XFER_PHYS_BULK_IN SM8150_USB_ECM_BULK_IN_PHYS_EP

enum sm8150_usb_xfer_status {
    SM8150_USB_XFER_OK = 0,
    SM8150_USB_XFER_ERR_INVALID_ARGUMENT,
    SM8150_USB_XFER_ERR_NOT_INITIALIZED,
    SM8150_USB_XFER_ERR_CONFIG,
    SM8150_USB_XFER_ERR_MMIO,
    SM8150_USB_XFER_ERR_DMA,
    SM8150_USB_XFER_ERR_DELAY,
    SM8150_USB_XFER_ERR_TIMEOUT,
    SM8150_USB_XFER_ERR_ENDPOINT,
    SM8150_USB_XFER_ERR_INVALID_STATE,
    SM8150_USB_XFER_ERR_BUSY,
    SM8150_USB_XFER_ERR_BUFFER_TOO_SMALL,
    SM8150_USB_XFER_ERR_PROTOCOL,
    SM8150_USB_XFER_ERR_FILTERED,
    SM8150_USB_XFER_ERR_FRAME_TOO_SHORT,
    SM8150_USB_XFER_ERR_FRAME_TOO_LONG,
    SM8150_USB_XFER_ERR_UNSUPPORTED,
};

struct sm8150_usb_xfer_hw {
    void *ctx;
    int (*read32)(void *ctx, uint32_t offset, uint32_t *value);
    int (*write32)(void *ctx, uint32_t offset, uint32_t value);
    int (*delay_us)(void *ctx, uint32_t microseconds);
    int (*dma_flush)(void *ctx, uint64_t pa, size_t size);
    int (*dma_invalidate)(void *ctx, uint64_t pa, size_t size);
};

struct sm8150_usb_xfer_stats {
    uint32_t events;
    uint32_t device_events;
    uint32_t endpoint_events;
    uint32_t device_resets;
    uint32_t device_disconnects;
    uint32_t connect_done;
    uint32_t link_state_changes;
    uint32_t ep0_setups;
    uint32_t ep0_data_completed;
    uint32_t ep0_status_completed;
    uint32_t ep0_stalls;
    uint32_t ep0_requests_ok;
    uint32_t notify_completed;
    uint32_t tx_frames;
    uint32_t tx_completed;
    uint32_t tx_zlp;
    uint32_t rx_completed;
    uint32_t rx_delivered;
    uint32_t rx_errors;
    uint32_t errors;
    uint32_t last_speed;
    uint32_t last_link_state;
};

typedef int (*sm8150_usb_xfer_rx_fn)(void *ctx, const uint8_t *frame,
                                     size_t frame_len);

struct sm8150_usb_xfer_state {
    bool initialized;
    struct sm8150_usb_xfer_hw hw;
    struct sm8150_usb_ecm_state ecm;
    struct sm8150_usb_ecm_identity identity;
    uint8_t *dma;
    uint64_t dma_pa;
    uint32_t event_lpos;

    uint8_t ep0_state;
    uint8_t ep0_next_event;
    uint8_t device_state;
    uint8_t device_address;
    uint8_t ep0_active_trb;
    uint8_t ep0_active_endpoint;
    uint8_t ep0_trb_index;
    bool connected;
    bool configured;
    bool three_stage_setup;
    bool ep0_expect_in;
    bool setup_packet_pending;
    bool trb_in_flight[SM8150_USB_XFER_MAX_PHYSICAL_EP];
    bool notify_in_flight;
    bool bulk_in_zlp_pending;
    uint16_t bulk_in_frame_len;
    uint16_t bulk_out_requested;
    sm8150_usb_xfer_rx_fn rx_callback;
    void *rx_ctx;
    uint8_t rx_frame[SM8150_USB_ECM_FRAME_MAX];
    struct sm8150_usb_xfer_stats stats;
};

/*
 * Initialize the engine on an already-initialized DWC3 core (sm8150_usb_init)
 * and 4096-byte aligned DMA arena of at least SM8150_USB_XFER_DMA_SIZE from
 * the same physical/virtual pair. Copies identity (including the runtime
 * MAC) and initializes ECM state; no transfer is started before the host
 * RESET/CONNECT_DONE events (except the initial EP0 SETUP TRB, mirroring
 * dwc3_gadget_start() -> dwc3_ep0_out_start()).
 */
enum sm8150_usb_xfer_status sm8150_usb_xfer_init(
    struct sm8150_usb_xfer_state *state,
    const struct sm8150_usb_xfer_hw *hw,
    void *dma_base, uint64_t dma_base_pa,
    const struct sm8150_usb_ecm_identity *identity);

void sm8150_usb_xfer_deinit(struct sm8150_usb_xfer_state *state);

/*
 * Drain all pending DWC3 events (GEVNTCOUNT & event buffer, 4-byte entries),
 * acknowledge the consumed count and dispatch device/endpoint events.
 * Returns OK when no events or all handled; on a handler failure still
 * acknowledges the consumed count and returns the first error.
 */
enum sm8150_usb_xfer_status sm8150_usb_xfer_poll(
    struct sm8150_usb_xfer_state *state);

/*
 * Transmit one Ethernet frame over CDC-ECM bulk IN (altsetting 1): validates
 * state, applies sm8150_usb_ecm_tx_prepare (bounds/filter/ZLP framing),
 * arms the single bulk IN TRB and issues STARTTRANSFER. Returns ERR_BUSY if
 * a previous frame/ZLP is still in flight; completion is driven by
 * sm8150_usb_xfer_poll.
 */
enum sm8150_usb_xfer_status sm8150_usb_xfer_tx_ecm(
    struct sm8150_usb_xfer_state *state, const uint8_t *frame,
    size_t frame_len);

/* True when configured, data altsetting 1 is active and connected. */
bool sm8150_usb_xfer_ecm_ready(const struct sm8150_usb_xfer_state *state);

void sm8150_usb_xfer_set_rx_callback(struct sm8150_usb_xfer_state *state,
                                     sm8150_usb_xfer_rx_fn callback,
                                     void *ctx);

const struct sm8150_usb_xfer_stats *sm8150_usb_xfer_stats(
    const struct sm8150_usb_xfer_state *state);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_SM8150_USB_XFER_H */
