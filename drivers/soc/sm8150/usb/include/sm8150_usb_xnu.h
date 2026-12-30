/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * XNU glue entry points for the SM8150/raphael USB DWC3/CDC-ECM module
 * (T-M1-26).
 *
 * raphael_kernel_usb_start() is called once from the minimal bsd_init patch
 * before root mount, after the BSD network stack is ready
 * (kernel/patches/xnu-11215.81.4/core/
 * 0004-start-usb-glue-before-root-mount.patch; T-M1-30). It reads the
 * runtime-injected local/peer MACs from the ADT /chosen properties (generated
 * outside the repository from the gitignored private lock; never printed),
 * maps the DWC3/HS PHY/GCC windows with ml_io_map, allocates the DMA arena
 * with IOMallocContiguous, starts the portable USB/PHY/xfer/log glue and
 * spawns the polled event-pump kernel thread (assert_wait_timeout/thread_block
 * at the pinned 1 ms DWC3 run/stop poll interval). Successive calls are
 * idempotent; a failure returns a nonzero status without panicking so bsd_init
 * continues the root mount.
 *
 * raphael_kernel_usb_stage() appends one raw kernel-log ring record so bsd_init
 * can mark the pre-root-mount and root-mounted stages over the same UDP 5140
 * transport without adding a boot-arg or diagnostic switch.
 */
#ifndef RAPHAEL_SM8150_USB_XNU_H
#define RAPHAEL_SM8150_USB_XNU_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* ADT /chosen binary property names carrying 6-byte runtime MACs. */
#define RAPHAEL_USB_XNU_MAC_PROPERTY "raphael-usb-mac"
#define RAPHAEL_USB_XNU_PEER_MAC_PROPERTY "raphael-usb-peer-mac"

enum raphael_usb_xnu_status {
    RAPHAEL_USB_XNU_OK = 0,
    RAPHAEL_USB_XNU_ERR_MAC = 1,
    RAPHAEL_USB_XNU_ERR_GLUE_BASE = 10,
    RAPHAEL_USB_XNU_ERR_THREAD = 40,
    RAPHAEL_USB_XNU_ERR_IFNET = 80,
};

int raphael_kernel_usb_start(void);
void raphael_kernel_usb_stage(const char *stage);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_SM8150_USB_XNU_H */
