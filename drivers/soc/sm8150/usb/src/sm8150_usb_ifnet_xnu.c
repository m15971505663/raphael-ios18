/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * XNU BSD ifnet/dlil glue for the SM8150/raphael USB CDC-ECM `ue0` bridge
 * (T-M2-17).
 *
 * Pinned XNU KPI references (xnu-11215.81.4 commit
 * d4514f0bc1d3f944c22d92e68b646ac3fb40d452; pins/xnu.toml [usb_ifnet]):
 *   - ifnet_allocate/legacy ifnet_init_params: bsd/net/kpi_interface.c:181,
 *     138-172; KPI contract bsd/net/kpi_interface.h:720-743,1257-1288;
 *   - interface attribute setters: bsd/net/kpi_interface.c:1369-1377 (MTU),
 *     1392-1400 (addrlen), 1409-1417 (hdrlen), 1443-1455 (baudrate),
 *     650-696 (flags/updown), 2450-2453 (lladdr);
 *   - attach/detach/input/output: bsd/net/dlil.c:8600-9100 (ifnet_attach),
 *     9244-9430 (ifnet_detach), 3542-3547 (ifnet_input), 6551-7059
 *     (dlil_output); bsd/net/kpi_interface.c:1342-1353 (ifnet_output);
 *   - Ethernet family helpers: bsd/net/ether_if_module.c:448-589
 *     (ether_demux/add_proto/del_proto/check_multi), 625-687
 *     (ether_frameout_extended), 730-747 (PF_INET/PF_INET6 plumber
 *     registration); bsd/net/ether_inet_pr_module.c:173-235,560-589
 *     (ether_inet_input/ether_attach_inet);
 *   - legacy ifnet reference shape: bsd/net/if_fake.c:3406-3417,3557-3667
 *     (allocate/attrs/attach/lladdr), 3701-3708 (ifnet_input), 3863-3891
 *     (legacy output callback);
 *   - mbuf RX construction: bsd/sys/kpi_mbuf.h:397,638,783,832,858,1013,
 *     1070,1088; bsd/kern/kpi_mbuf.c (mbuf_gethdr/copyback/adj/header) and
 *     bsd/net/if_stf.c:807-827 (header pointer + mbuf_adj + ifnet_input).
 *
 * The runtime-injected local MAC arrives from ADT /chosen via
 * sm8150_usb_xnu_glue.c and is never printed.  The XNU glue only performs
 * ifnet/dlil/mbuf ABI translation; frame validation, bounded TX queueing and
 * status mapping live in the portable sm8150_usb_ifnet.c core.
 */
#include "sm8150_usb_ifnet_xnu.h"

#include "sm8150_usb_glue.h"
#include "sm8150_usb_ifnet.h"

#include <kern/locks.h>
#include <net/ethernet.h>
#include <net/if.h>
#include <net/if_ether.h>
#include <net/if_types.h>
#include <net/kpi_interface.h>
#include <sys/errno.h>
#include <sys/kpi_mbuf.h>
#include <sys/mbuf.h>
#include <sys/sockio.h>

/*
 * Standard IEEE 802.3 broadcast address.  XNU's etherbroadcastaddr is not
 * exposed without BSD_KERNEL_PRIVATE in the SDK headers; keep the local
 * constant only for the ifnet broadcast_addr parameter.
 */
static const uint8_t ue_broadcast_addr[SM8150_USB_IFNET_ADDR_LEN] = {
    0xffu, 0xffu, 0xffu, 0xffu, 0xffu, 0xffu
};

struct xnu_ue_ifnet_ctx {
    ifnet_t ifp;
};

static struct xnu_ue_ifnet_ctx ue_xnu_ctx;
static struct sm8150_usb_ifnet_state ue_ifnet_state;
static bool ue_ifnet_started;
static lck_grp_t *ue_ifnet_lock_group;
static lck_mtx_t *ue_ifnet_lock;

static bool xnu_ue_lock_init(void)
{
    if (ue_ifnet_lock != NULL) {
        return true;
    }
    ue_ifnet_lock_group =
        lck_grp_alloc_init("raphael-usb-ifnet", LCK_GRP_ATTR_NULL);
    if (ue_ifnet_lock_group == NULL) {
        return false;
    }
    ue_ifnet_lock =
        lck_mtx_alloc_init(ue_ifnet_lock_group, LCK_ATTR_NULL);
    if (ue_ifnet_lock == NULL) {
        lck_grp_free(ue_ifnet_lock_group);
        ue_ifnet_lock_group = NULL;
        return false;
    }
    return true;
}

static errno_t ue_if_ioctl(ifnet_t ifp, unsigned long cmd, void *data)
{
    struct ifreq *ifr = (struct ifreq *)data;

    if (ifp == NULL || ifr == NULL) {
        return EINVAL;
    }
    switch (cmd) {
    case SIOCSIFMTU:
        if (ifr->ifr_mtu != (int)SM8150_USB_IFNET_MTU) {
            return EINVAL;
        }
        return ifnet_set_mtu(ifp, SM8150_USB_IFNET_MTU);
    default:
        return EOPNOTSUPP;
    }
}

static errno_t ue_if_output(ifnet_t ifp, mbuf_t m)
{
    uint8_t frame[SM8150_USB_IFNET_FRAME_MAX];
    size_t frame_len;
    errno_t error;
    enum sm8150_usb_ifnet_status status;

    if (m == NULL) {
        return 0;
    }
    if (ifp == NULL || ifp != ue_xnu_ctx.ifp || ue_ifnet_lock == NULL) {
        mbuf_freem(m);
        return ENXIO;
    }
    frame_len = mbuf_pkthdr_len(m);
    if (frame_len < SM8150_USB_IFNET_FRAME_MIN ||
        frame_len > SM8150_USB_IFNET_FRAME_MAX) {
        mbuf_freem(m);
        return EMSGSIZE;
    }
    error = mbuf_copydata(m, 0, frame_len, frame);
    mbuf_freem(m);
    if (error != 0) {
        return error;
    }
    lck_mtx_lock(ue_ifnet_lock);
    status = sm8150_usb_ifnet_tx_submit(&ue_ifnet_state, frame, frame_len);
    lck_mtx_unlock(ue_ifnet_lock);
    if (status == SM8150_USB_IFNET_OK) {
        return 0;
    }
    if (status == SM8150_USB_IFNET_ERR_QUEUE_FULL) {
        return ENOBUFS;
    }
    if (status == SM8150_USB_IFNET_ERR_FRAME_TOO_SHORT ||
        status == SM8150_USB_IFNET_ERR_FRAME_TOO_LONG) {
        return EMSGSIZE;
    }
    return EIO;
}

static enum sm8150_usb_ifnet_status ue_ifnet_open(
    void *ctx, const struct sm8150_usb_ifnet_config *config)
{
    struct xnu_ue_ifnet_ctx *ifnet_ctx = (struct xnu_ue_ifnet_ctx *)ctx;
    struct ifnet_init_params init;
    ifnet_t ifp = NULL;
    errno_t error;

    if (ifnet_ctx == NULL || config == NULL || ifnet_ctx->ifp != NULL ||
        config->name == NULL || config->unit != SM8150_USB_IFNET_UNIT ||
        config->mtu != SM8150_USB_IFNET_MTU ||
        config->addr_len != SM8150_USB_IFNET_ADDR_LEN ||
        config->hdr_len != SM8150_USB_IFNET_HDR_LEN) {
        return SM8150_USB_IFNET_ERR_BACKEND;
    }
    init.uniqueid = SM8150_USB_IFNET_UNIQUEID;
    init.uniqueid_len = (uint32_t)(sizeof(SM8150_USB_IFNET_UNIQUEID) - 1u);
    init.name = config->name;
    init.unit = config->unit;
    init.family = IFNET_FAMILY_ETHERNET;
    init.type = IFT_ETHER;
    init.output = ue_if_output;
    init.demux = ether_demux;
    init.add_proto = ether_add_proto;
    init.del_proto = ether_del_proto;
    init.check_multi = ether_check_multi;
    init.framer = ether_frameout;
    init.softc = ifnet_ctx;
    init.ioctl = ue_if_ioctl;
    init.set_bpf_tap = NULL;
    init.detach = NULL;
    init.event = NULL;
    init.broadcast_addr = ue_broadcast_addr;
    init.broadcast_len = SM8150_USB_IFNET_ADDR_LEN;
    error = ifnet_allocate(&init, &ifp);
    if (error != 0 || ifp == NULL) {
        return SM8150_USB_IFNET_ERR_BACKEND;
    }
    error = ifnet_set_addrlen(ifp, (u_char)SM8150_USB_IFNET_ADDR_LEN);
    if (error == 0) {
        error = ifnet_set_hdrlen(ifp, (u_char)SM8150_USB_IFNET_HDR_LEN);
    }
    if (error == 0) {
        error = ifnet_set_mtu(ifp, SM8150_USB_IFNET_MTU);
    }
    if (error == 0) {
        error = ifnet_set_baudrate(ifp, SM8150_USB_ECM_HS_BITRATE_BPS);
    }
    if (error != 0) {
        (void)ifnet_release(ifp);
        return SM8150_USB_IFNET_ERR_BACKEND;
    }
    error = ifnet_attach(ifp, NULL);
    if (error != 0) {
        (void)ifnet_release(ifp);
        return SM8150_USB_IFNET_ERR_BACKEND;
    }
    error = ifnet_set_lladdr(ifp, config->local_mac,
                             SM8150_USB_IFNET_ADDR_LEN);
    if (error == 0) {
        error = ifnet_set_flags(ifp,
                                IFF_BROADCAST | IFF_MULTICAST | IFF_SIMPLEX |
                                    IFF_UP | IFF_RUNNING,
                                0xffffu);
    }
    if (error != 0) {
        (void)ifnet_detach(ifp);
        return SM8150_USB_IFNET_ERR_BACKEND;
    }
    ifnet_ctx->ifp = ifp;
    return SM8150_USB_IFNET_OK;
}

static void ue_ifnet_close(void *ctx)
{
    struct xnu_ue_ifnet_ctx *ifnet_ctx = (struct xnu_ue_ifnet_ctx *)ctx;
    ifnet_t ifp;

    if (ifnet_ctx == NULL) {
        return;
    }
    ifp = ifnet_ctx->ifp;
    ifnet_ctx->ifp = NULL;
    if (ifp != NULL) {
        (void)ifnet_set_flags(ifp, 0, IFF_UP);
        (void)ifnet_detach(ifp);
    }
}

static enum sm8150_usb_ifnet_status ue_ifnet_deliver_rx(
    void *ctx, const uint8_t *frame, size_t frame_len)
{
    struct xnu_ue_ifnet_ctx *ifnet_ctx = (struct xnu_ue_ifnet_ctx *)ctx;
    struct ifnet_stat_increment_param stats;
    mbuf_t m = NULL;
    void *header;
    errno_t error;

    if (ifnet_ctx == NULL || ifnet_ctx->ifp == NULL || frame == NULL ||
        frame_len <= SM8150_USB_IFNET_HDR_LEN ||
        frame_len > SM8150_USB_IFNET_FRAME_MAX) {
        return SM8150_USB_IFNET_ERR_RX;
    }
    error = mbuf_gethdr(MBUF_DONTWAIT, MBUF_TYPE_DATA, &m);
    if (error != 0 || m == NULL) {
        return SM8150_USB_IFNET_ERR_RX;
    }
    error = mbuf_copyback(m, 0, frame_len, frame, MBUF_DONTWAIT);
    if (error != 0) {
        mbuf_freem(m);
        return SM8150_USB_IFNET_ERR_RX;
    }
    header = mbuf_data(m);
    if (header == NULL) {
        mbuf_freem(m);
        return SM8150_USB_IFNET_ERR_RX;
    }
    if (mbuf_pkthdr_setrcvif(m, ifnet_ctx->ifp) != 0) {
        mbuf_freem(m);
        return SM8150_USB_IFNET_ERR_RX;
    }
    mbuf_pkthdr_setheader(m, header);
    mbuf_adj(m, (int)SM8150_USB_IFNET_HDR_LEN);
    stats.packets_in = 1;
    stats.bytes_in = (u_int32_t)frame_len;
    stats.errors_in = 0;
    stats.packets_out = 0;
    stats.bytes_out = 0;
    stats.errors_out = 0;
    stats.collisions = 0;
    stats.dropped = 0;
    error = ifnet_input(ifnet_ctx->ifp, m, &stats);
    if (error != 0) {
        return SM8150_USB_IFNET_ERR_RX;
    }
    return SM8150_USB_IFNET_OK;
}

static enum sm8150_usb_ifnet_status ue_ifnet_transmit(
    void *ctx, const uint8_t *frame, size_t frame_len)
{
    enum sm8150_usb_xfer_status xfer_status;

    (void)ctx;
    xfer_status = sm8150_usb_glue_tx_ecm(frame, frame_len);
    return sm8150_usb_ifnet_status_from_xfer(xfer_status);
}

static const struct sm8150_usb_ifnet_ops ue_ifnet_ops = {
    .ctx = &ue_xnu_ctx,
    .open = ue_ifnet_open,
    .close = ue_ifnet_close,
    .deliver_rx = ue_ifnet_deliver_rx,
    .transmit = ue_ifnet_transmit,
};

static int ue_ifnet_rx_callback(void *ctx, const uint8_t *frame,
                                size_t frame_len)
{
    enum sm8150_usb_ifnet_status status;

    (void)ctx;
    if (ue_ifnet_lock == NULL) {
        return 1;
    }
    lck_mtx_lock(ue_ifnet_lock);
    if (!ue_ifnet_started) {
        lck_mtx_unlock(ue_ifnet_lock);
        return 1;
    }
    status = sm8150_usb_ifnet_rx(&ue_ifnet_state, frame, frame_len);
    lck_mtx_unlock(ue_ifnet_lock);
    return status == SM8150_USB_IFNET_OK ? 0 : 1;
}

int raphael_kernel_usb_ifnet_start(const uint8_t local_mac[6])
{
    enum sm8150_usb_ifnet_status status;
    enum sm8150_usb_xfer_status xfer_status;

    if (local_mac == NULL) {
        return RAPHAEL_USB_IFNET_XNU_STATUS_BASE +
               (int)SM8150_USB_IFNET_ERR_INVALID_ARGUMENT;
    }
    if (!xnu_ue_lock_init()) {
        return RAPHAEL_USB_IFNET_XNU_ERR_LOCK;
    }
    lck_mtx_lock(ue_ifnet_lock);
    if (ue_ifnet_started) {
        lck_mtx_unlock(ue_ifnet_lock);
        return RAPHAEL_USB_IFNET_XNU_STATUS_BASE +
               (int)SM8150_USB_IFNET_ERR_INVALID_STATE;
    }
    ue_xnu_ctx.ifp = NULL;
    sm8150_usb_ifnet_init(&ue_ifnet_state);
    status = sm8150_usb_ifnet_start(&ue_ifnet_state, &ue_ifnet_ops,
                                    local_mac);
    if (status != SM8150_USB_IFNET_OK) {
        lck_mtx_unlock(ue_ifnet_lock);
        return RAPHAEL_USB_IFNET_XNU_STATUS_BASE + (int)status;
    }
    xfer_status = sm8150_usb_glue_set_rx_callback(ue_ifnet_rx_callback, NULL);
    if (xfer_status != SM8150_USB_XFER_OK) {
        (void)sm8150_usb_ifnet_stop(&ue_ifnet_state);
        lck_mtx_unlock(ue_ifnet_lock);
        return RAPHAEL_USB_IFNET_XNU_STATUS_BASE +
               (int)SM8150_USB_IFNET_ERR_BACKEND;
    }
    ue_ifnet_started = true;
    lck_mtx_unlock(ue_ifnet_lock);
    return RAPHAEL_USB_IFNET_XNU_OK;
}

void raphael_kernel_usb_ifnet_poll(void)
{
    if (ue_ifnet_lock == NULL) {
        return;
    }
    lck_mtx_lock(ue_ifnet_lock);
    if (ue_ifnet_started) {
        (void)sm8150_usb_ifnet_poll(&ue_ifnet_state);
    }
    lck_mtx_unlock(ue_ifnet_lock);
}

void raphael_kernel_usb_ifnet_stop(void)
{
    if (ue_ifnet_lock == NULL) {
        return;
    }
    lck_mtx_lock(ue_ifnet_lock);
    if (ue_ifnet_started) {
        (void)sm8150_usb_glue_set_rx_callback(NULL, NULL);
        (void)sm8150_usb_ifnet_stop(&ue_ifnet_state);
        ue_ifnet_started = false;
    }
    lck_mtx_unlock(ue_ifnet_lock);
}

bool raphael_kernel_usb_ifnet_started(void)
{
    bool started;

    if (ue_ifnet_lock == NULL) {
        return false;
    }
    lck_mtx_lock(ue_ifnet_lock);
    started = ue_ifnet_started;
    lck_mtx_unlock(ue_ifnet_lock);
    return started;
}
