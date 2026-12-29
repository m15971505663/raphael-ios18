/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * XNU entry points for the SM8150/raphael USB ECM `ue0` BSD ifnet bridge
 * (T-M2-17).
 *
 * Called from sm8150_usb_xnu_glue.c after sm8150_usb_glue_start() succeeds:
 *   - raphael_kernel_usb_ifnet_start(local_mac) registers `ue0` with the
 *     pinned BSD ifnet/dlil KPI (Ethernet family, runtime-injected MAC,
 *     MTU 1500, link up) and binds the xfer RX callback;
 *   - raphael_kernel_usb_ifnet_poll() drains the bounded TX queue into the
 *     shared CDC-ECM bulk IN path (same polled kernel thread as the USB
 *     event pump; UDP 5140 log sink keeps priority and busy frames remain
 *     queued);
 *   - raphael_kernel_usb_ifnet_stop() clears the RX callback and detaches
 *     the interface.
 *
 * Errors: 0 on success, RAPHAEL_USB_IFNET_XNU_ERR_LOCK if the lock could not
 * be allocated, else RAPHAEL_USB_IFNET_XNU_STATUS_BASE + the portable
 * sm8150_usb_ifnet_status value.
 */
#ifndef RAPHAEL_SM8150_USB_IFNET_XNU_H
#define RAPHAEL_SM8150_USB_IFNET_XNU_H

#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define RAPHAEL_USB_IFNET_XNU_OK 0
#define RAPHAEL_USB_IFNET_XNU_ERR_LOCK 1
#define RAPHAEL_USB_IFNET_XNU_STATUS_BASE 100

int raphael_kernel_usb_ifnet_start(const uint8_t local_mac[6]);
void raphael_kernel_usb_ifnet_poll(void);
void raphael_kernel_usb_ifnet_stop(void);
bool raphael_kernel_usb_ifnet_started(void);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_SM8150_USB_IFNET_XNU_H */
