/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * SM8150/raphael USB DWC3 device + HS PHY + CDC-ECM + kernel-log UDP 5140
 * glue orchestration (T-M1-26).
 *
 * Board facts are mirrored from boards/raphael/board.toml [usb_glue] and
 * [usb]; citations follow the pinned mainline Linux commit
 * adc218676eef25575469234709c2d87185ca223a (pins/linux-reference.toml):
 *   - DWC3 GIC SPI 133: arch/arm64/boot/dts/qcom/sm8150.dtsi:3657;
 *   - event buffer size/Gevntcount mask/EHB/GEVNTSIZ_INTMASK:
 *     drivers/usb/dwc3/core.h:54,78-79,350;
 *   - EP0 setup TRB length 8: drivers/usb/dwc3/ep0.c:288-289;
 *   - EP0 buffer 512/2 TRBs: drivers/usb/dwc3/core.h:48,
 *     drivers/usb/dwc3/gadget.c:4569-4578;
 *   - Run/Stop poll interval 1000 us: drivers/usb/dwc3/gadget.c:2606;
 *   - wrapper/PHY BCR offsets: drivers/clk/qcom/gcc-sm8150.c:3717,3706;
 *     reset write/readback + 1 us default delay: drivers/clk/qcom/reset.c:19,
 *     25-42; GCC USB30_PRIM_GDSC gdscr 0xf004 and CFG_GDSCR poll flags:
 *     drivers/clk/qcom/gcc-sm8150.c:3460-3467; drivers/clk/qcom/gdsc.c:26-34,
 *     49,103-116,139-187,279-293;
 *   - CDC-ECM descriptors/requests/notifications:
 *     drivers/usb/gadget/function/f_ecm.c:364-607;
 *   - gadget descriptor identity defaults (VID 0x0525/NetChip, PID 0xa4a1
 *     Linux-USB Ethernet Gadget, language 0x0409):
 *     drivers/usb/gadget/legacy/ether.c:115-116,180; bcdDevice 0x0100 and
 *     bMaxPower 0x32 (100 mA in USB 2.0 2 mA units) are project gadget
 *     identity values (no sensitive data).
 *   - kernel log channel addresses/port: boards/raphael/board.toml [usb]
 *     (192.168.7.2 -> 192.168.7.1:5140, docs/ARCHITECTURE.md#8.2).
 *
 * Runtime MAC injection: local/peer MACs are passed in by the caller (XNU
 * glue reads them from /chosen properties generated at runtime from the
 * gitignored private lock); no MAC is compiled in and no MAC is printed.
 */
#ifndef RAPHAEL_SM8150_USB_GLUE_H
#define RAPHAEL_SM8150_USB_GLUE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "sm8150_usb.h"
#include "sm8150_usb_phy.h"
#include "sm8150_usb_xfer.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Board facts mirrored from boards/raphael/board.toml [usb_glue] (test-synced). */
#define SM8150_USB_GLUE_IRQ_GIC_SPI 133u
#define SM8150_USB_GLUE_EVENT_BUFFER_SIZE 4096u
#define SM8150_USB_GLUE_EVENT_COUNT_MASK 0xfffcu
#define SM8150_USB_GLUE_EVENT_COUNT_EHB 0x80000000u
#define SM8150_USB_GLUE_GEVENTSIZ_INTMASK 0x80000000u
#define SM8150_USB_GLUE_EP0_SETUP_TRB_LEN 8u
#define SM8150_USB_GLUE_EP0_BUFFER_SIZE 512u
#define SM8150_USB_GLUE_EP0_TRB_COUNT 2u
#define SM8150_USB_GLUE_STATUS_POLL_INTERVAL_US 1000u
#define SM8150_USB_GLUE_USB30_PRIM_BCR_OFFSET 0xf000u
#define SM8150_USB_GLUE_QUSB2PHY_PRIM_BCR_OFFSET 0x12000u
#define SM8150_USB_GLUE_RESET_MASK 0x1u
#define SM8150_USB_GLUE_RESET_DELAY_US 1u
#define SM8150_USB_GLUE_GDSC_GDSCR_OFFSET 0xf004u
#define SM8150_USB_GLUE_GDSC_CFG_OFFSET 0x4u
#define SM8150_USB_GLUE_GDSC_SW_COLLAPSE_MASK 0x1u
#define SM8150_USB_GLUE_GDSC_POWER_UP_COMPLETE 0x10000u
#define SM8150_USB_GLUE_GDSC_POWER_DOWN_COMPLETE 0x8000u
#define SM8150_USB_GLUE_GDSC_STATUS_POLL_TIMEOUT_US 1500u
#define SM8150_USB_GLUE_GDSC_ENABLE_DELAY_US 1u

/* 1 us poll granularity inside the 1500 us timeout (gdsc.c:49,103-116,293). */
#define SM8150_USB_GLUE_GDSC_POLL_INTERVAL_US 1u

/* Gadget descriptor identity (project values; sources in header comment). */
#define SM8150_USB_GLUE_ID_VENDOR 0x0525u
#define SM8150_USB_GLUE_ID_PRODUCT 0xa4a1u
#define SM8150_USB_GLUE_BCD_DEVICE 0x0100u
#define SM8150_USB_GLUE_CONFIG_ATTRIBUTES SM8150_USB_ECM_CONFIG_ATT_ONE
#define SM8150_USB_GLUE_CONFIG_MAX_POWER 0x32u
#define SM8150_USB_GLUE_STRING_INDEX_MAC 1u

enum sm8150_usb_glue_status {
    SM8150_USB_GLUE_OK = 0,
    SM8150_USB_GLUE_ERR_INVALID_ARGUMENT,
    SM8150_USB_GLUE_ERR_ALREADY_STARTED,
    SM8150_USB_GLUE_ERR_MAP,
    SM8150_USB_GLUE_ERR_POWER,
    SM8150_USB_GLUE_ERR_CLOCK,
    SM8150_USB_GLUE_ERR_CONFIG,
    SM8150_USB_GLUE_ERR_DMA,
    SM8150_USB_GLUE_ERR_RESET,
    SM8150_USB_GLUE_ERR_PHY,
    SM8150_USB_GLUE_ERR_MMIO,
    SM8150_USB_GLUE_ERR_DELAY,
    SM8150_USB_GLUE_ERR_TIMEOUT,
    SM8150_USB_GLUE_ERR_ENDPOINT,
    SM8150_USB_GLUE_ERR_CONTROLLER,
    SM8150_USB_GLUE_ERR_ECM,
    SM8150_USB_GLUE_ERR_LOG,
    SM8150_USB_GLUE_ERR_NOT_STARTED,
};

struct sm8150_usb_glue_ops {
    void *ctx;
    int (*map_mmio)(void *ctx, uint64_t phys, uint64_t size,
                    volatile uint32_t **out);
    int (*read32)(void *ctx, uint32_t address, uint32_t *value);
    int (*write32)(void *ctx, uint32_t address, uint32_t value);
    int (*delay_us)(void *ctx, uint32_t microseconds);
    int (*dma_alloc)(void *ctx, size_t size, size_t alignment, void **va,
                     uint64_t *pa);
    void (*dma_free)(void *ctx, void *va, size_t size);
    int (*dma_flush)(void *ctx, uint64_t pa, size_t size);
    int (*dma_invalidate)(void *ctx, uint64_t pa, size_t size);
    /* Optional PHY supply hook; raphael regulator mapping is pending
     * T-M1-16 evidence (phy-qcom-snps-femto-v2.c:75-78 names only). */
    int (*phy_power)(void *ctx, bool on);
};

/*
 * Power the USB30_PRIM_GDSC, map the DWC3/HS PHY/GCC windows, enable the
 * PHY RPMH CXO reference vote, allocate the DMA arena, run sm8150_usb_init
 * (wrapper reset, six clocks, PHY init, DWC3 device core), start the transfer
 * engine with a runtime-injected local/peer MAC identity, bind the
 * raphael kernel-log UDP 5140 sink and queue the init milestone. On any
 * failure all state is cleaned up and the failing stage status is returned.
 */
enum sm8150_usb_glue_status sm8150_usb_glue_start(
    const struct sm8150_usb_glue_ops *ops,
    const uint8_t local_mac[6], const uint8_t peer_mac[6]);

void sm8150_usb_glue_stop(void);

/*
 * One event-pump step: drain DWC3 events, then if CDC-ECM data altsetting 1
 * is active flush queued raphael kernel-log records through the UDP 5140
 * sink. A sink busy result keeps the record queued and is not an error.
 */
enum sm8150_usb_glue_status sm8150_usb_glue_poll(void);

bool sm8150_usb_glue_started(void);
bool sm8150_usb_glue_ecm_ready(void);
const struct sm8150_usb_xfer_stats *sm8150_usb_glue_stats(void);
const struct sm8150_usb_xfer_state *sm8150_usb_glue_xfer(void);
uint32_t sm8150_usb_glue_log_emitted(void);

/*
 * T-M2-17 additive wrappers for the ue0 ifnet bridge (existing T-M1-26
 * entry points and behavior are unchanged):
 *   - set_rx_callback binds the xfer engine's CDC-ECM RX delivery callback
 *     (cleared by sm8150_usb_xfer_deinit/glue stop); passing NULL clears it;
 *   - tx_ecm forwards one Ethernet frame to the shared single-slot bulk IN
 *     path.  SM8150_USB_XFER_ERR_BUSY means a log sink frame or previous ECM
 *     frame is in flight and the caller must keep the frame queued.
 * Both return SM8150_USB_XFER_ERR_NOT_INITIALIZED before glue start.
 */
enum sm8150_usb_xfer_status sm8150_usb_glue_set_rx_callback(
    sm8150_usb_xfer_rx_fn callback, void *ctx);
enum sm8150_usb_xfer_status sm8150_usb_glue_tx_ecm(
    const uint8_t *frame, size_t frame_len);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_SM8150_USB_GLUE_H */
