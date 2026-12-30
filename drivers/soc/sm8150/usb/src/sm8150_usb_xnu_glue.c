/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * XNU glue for the SM8150/raphael USB DWC3/CDC-ECM module (T-M1-26).
 *
 * XNU symbols used (pinned xnu-11215.81.4 commit
 * d4514f0bc1d3f944c22d92e68b646ac3fb40d452; pins/xnu.toml [usb]):
 *   - ml_io_map(phys,size): osfmk/arm64/machine_routines.c:1788-1794,
 *     osfmk/arm/machine_routines.h:597-606;
 *   - delay(usec): osfmk/kern/clock.c:1632-1636;
 *   - IOMallocContiguous/IOFreeContiguous: iokit/IOKit/IOLib.h:243-260,
 *     iokit/Kernel/IOLib.cpp:850-905 (config/IOKit.exports:23,46);
 *   - flush_dcache64(addr,len,phys): osfmk/arm/caches_internal.h:43,
 *     osfmk/arm64/caches_asm.s:440-447;
 *   - SecureDTLookupEntry/SecureDTGetProperty + kSuccess==1:
 *     pexpert/pexpert/device_tree.h:126-130,234,303-304; /chosen lookup
 *     example osfmk/arm/arm_init.c:545-549;
 *   - IOCreateThread: iokit/IOKit/IOLib.h:102-103,563-570,
 *     iokit/Kernel/IOLib.cpp:254-268 (config/IOKit.exports:12);
 *   - assert_wait_timeout/thread_block with THREAD_UNINT (0) and
 *     NSEC_PER_MSEC (1000000): osfmk/kern/sched_prim.h:765-769,778-782,
 *     osfmk/kern/sched_prim.c:1345-1390, osfmk/kern/kern_types.h:179,
 *     osfmk/mach/clock_types.h:87.
 * Availability before root mount (T-M1-30): IOLibInit() runs in InitIOKit()
 * from PE_init_iokit() before bsd_init() (iokit/Kernel/IOStartIOKit.cpp:143;
 * iokit/Kernel/IOLib.cpp:180-221), and bsd_bufferinit() already starts a
 * kernel thread (bsd/vfs/vfs_bio.c:4623-4629); ml_io_map/delay/SecureDT are
 * available since arm_init() (T-M1-24).
 *
 * This file is compiled in macOS kernel CI (-mkernel arm64e); host tests
 * compile it freestanding and statically check the bindings. The runtime MAC
 * values are read from ADT properties and never printed or stored in the
 * repository.
 */
#include "sm8150_usb_xnu.h"

#include "raphael_kernel_log.h"
#include "sm8150_clock_rpmh.h"
#include "sm8150_usb_glue.h"
#include "sm8150_usb_ifnet_xnu.h"

extern uint64_t ml_io_map(uint64_t phys_addr, uint64_t size);
extern void delay(int usec);
extern void *IOMallocContiguous(uint64_t size, uint64_t alignment,
                                uint64_t *physical_address);
extern void IOFreeContiguous(void *address, uint64_t size);
extern void flush_dcache64(uint64_t addr, unsigned count, int phys);
extern void *IOCreateThread(void (*function)(void *), void *argument);
typedef int xnu_wait_result_t;
typedef void (*xnu_thread_continue_t)(void);
extern xnu_wait_result_t assert_wait_timeout(void *event,
                                             int interruptible,
                                             uint32_t interval,
                                             uint32_t scale_factor);
extern xnu_wait_result_t thread_block(xnu_thread_continue_t continuation);
extern int SecureDTLookupEntry(const void *search_point, const char *path,
                               const void **found_entry);
extern int SecureDTGetProperty(const void *entry, const char *name,
                               const void **value, unsigned int *size);

#define XNU_USB_DT_SUCCESS 1
#define XNU_USB_THREAD_UNINT 0
#define XNU_USB_NSEC_PER_MSEC 1000000u
#define XNU_USB_WAIT_MS \
    (SM8150_USB_GLUE_STATUS_POLL_INTERVAL_US / 1000u)

_Static_assert(XNU_USB_WAIT_MS > 0u, "poll interval must be >= 1 ms");

static int xnu_usb_wait_event;
static uint8_t xnu_usb_started;

struct xnu_usb_windows {
    volatile uint32_t *dwc3;
    volatile uint32_t *phy;
    volatile uint32_t *gcc;
};

static struct xnu_usb_windows xnu_usb_windows;

static int xnu_map_mmio(void *ctx, uint64_t phys, uint64_t size,
                        volatile uint32_t **out)
{
    uint64_t mapped;
    struct xnu_usb_windows *windows = (struct xnu_usb_windows *)ctx;

    if (windows == NULL || out == NULL || size == 0u) {
        return 1;
    }
    *out = NULL;
    mapped = ml_io_map(phys, size);
    if (mapped == 0u) {
        return 1;
    }
    *out = (volatile uint32_t *)(uintptr_t)mapped;
    if (phys == SM8150_USB_DWC3_BASE) {
        windows->dwc3 = *out;
    } else if (phys == SM8150_USB_HS_PHY_BASE) {
        windows->phy = *out;
    } else if (phys == SM8150_CLOCK_GCC_BASE) {
        windows->gcc = *out;
    } else {
        *out = NULL;
        return 1;
    }
    return 0;
}

static volatile uint32_t *xnu_window_base(struct xnu_usb_windows *windows,
                                          uint32_t address,
                                          uint32_t *offset)
{
    if (windows == NULL || offset == NULL) {
        return NULL;
    }
    if (address >= SM8150_USB_DWC3_BASE &&
        address - SM8150_USB_DWC3_BASE < SM8150_USB_DWC3_SIZE) {
        *offset = address - SM8150_USB_DWC3_BASE;
        return windows->dwc3;
    }
    if (address >= SM8150_USB_HS_PHY_BASE &&
        address - SM8150_USB_HS_PHY_BASE < SM8150_USB_HS_PHY_SIZE) {
        *offset = address - SM8150_USB_HS_PHY_BASE;
        return windows->phy;
    }
    if (address >= SM8150_CLOCK_GCC_BASE &&
        address - SM8150_CLOCK_GCC_BASE < SM8150_CLOCK_GCC_SIZE) {
        *offset = address - SM8150_CLOCK_GCC_BASE;
        return windows->gcc;
    }
    return NULL;
}

static int xnu_read32(void *ctx, uint32_t address, uint32_t *value)
{
    struct xnu_usb_windows *windows = (struct xnu_usb_windows *)ctx;
    uint32_t offset = 0u;
    volatile uint32_t *base =
        xnu_window_base(windows, address, &offset);

    if (base == NULL || value == NULL || (offset & 3u) != 0u) {
        return 1;
    }
    *value = base[offset / 4u];
    return 0;
}

static int xnu_write32(void *ctx, uint32_t address, uint32_t value)
{
    struct xnu_usb_windows *windows = (struct xnu_usb_windows *)ctx;
    uint32_t offset = 0u;
    volatile uint32_t *base =
        xnu_window_base(windows, address, &offset);

    if (base == NULL || (offset & 3u) != 0u) {
        return 1;
    }
    base[offset / 4u] = value;
    return 0;
}

static int xnu_delay_us(void *ctx, uint32_t microseconds)
{
    (void)ctx;
    if (microseconds > 0x7fffffffu) {
        return 1;
    }
    delay((int)microseconds);
    return 0;
}

static int xnu_dma_alloc(void *ctx, size_t size, size_t alignment,
                         void **va, uint64_t *pa)
{
    uint64_t physical = 0u;
    void *address;
    uint8_t *bytes;
    size_t index;

    (void)ctx;
    if (va == NULL || pa == NULL || size == 0u || alignment == 0u) {
        return 1;
    }
    *va = NULL;
    *pa = 0u;
    address = IOMallocContiguous((uint64_t)size, (uint64_t)alignment,
                                 &physical);
    if (address == NULL || physical == 0u ||
        ((uintptr_t)address & (alignment - 1u)) != 0u ||
        (physical & (alignment - 1u)) != 0u) {
        return 1;
    }
    bytes = (uint8_t *)address;
    for (index = 0u; index < size; index++) {
        bytes[index] = 0u;
    }
    *va = address;
    *pa = physical;
    return 0;
}

static void xnu_dma_free(void *ctx, void *va, size_t size)
{
    (void)ctx;
    if (va != NULL && size != 0u) {
        IOFreeContiguous(va, (uint64_t)size);
    }
}

static int xnu_dma_sync(void *ctx, uint64_t pa, size_t size)
{
    (void)ctx;
    if (pa == 0u || size == 0u || size > 0xffffffffu) {
        return 1;
    }
    flush_dcache64(pa, (unsigned)size, 1);
    return 0;
}

static int xnu_read_mac_property(const char *name, uint8_t mac[6])
{
    const void *chosen = NULL;
    const void *value = NULL;
    unsigned int size = 0u;
    uint8_t seen = 0u;
    size_t index;

    if (name == NULL || mac == NULL) {
        return 1;
    }
    if (SecureDTLookupEntry(NULL, "/chosen", &chosen) != XNU_USB_DT_SUCCESS ||
        chosen == NULL) {
        return 1;
    }
    if (SecureDTGetProperty(chosen, name, &value, &size) !=
            XNU_USB_DT_SUCCESS ||
        value == NULL || size != 6u) {
        return 1;
    }
    for (index = 0u; index < 6u; index++) {
        mac[index] = ((const uint8_t *)value)[index];
        if (mac[index] != 0u) {
            seen = 1u;
        }
    }
    if (seen == 0u || (mac[0] & 0x01u) != 0u) {
        for (index = 0u; index < 6u; index++) {
            mac[index] = 0u;
        }
        return 1;
    }
    return 0;
}

static void xnu_usb_thread(void *argument)
{
    (void)argument;
    for (;;) {
        (void)sm8150_usb_glue_poll();
        raphael_kernel_usb_ifnet_poll();
        (void)assert_wait_timeout(&xnu_usb_wait_event, XNU_USB_THREAD_UNINT,
                                  XNU_USB_WAIT_MS, XNU_USB_NSEC_PER_MSEC);
        (void)thread_block((xnu_thread_continue_t)0);
    }
}

int raphael_kernel_usb_start(void)
{
    struct sm8150_usb_glue_ops ops;
    uint8_t local_mac[6];
    uint8_t peer_mac[6];
    enum sm8150_usb_glue_status status;

    if (xnu_usb_started != 0u) {
        return RAPHAEL_USB_XNU_OK;
    }
    if (xnu_read_mac_property(RAPHAEL_USB_XNU_MAC_PROPERTY, local_mac) != 0 ||
        xnu_read_mac_property(RAPHAEL_USB_XNU_PEER_MAC_PROPERTY, peer_mac) !=
            0) {
        return RAPHAEL_USB_XNU_ERR_MAC;
    }
    xnu_usb_windows.dwc3 = NULL;
    xnu_usb_windows.phy = NULL;
    xnu_usb_windows.gcc = NULL;
    ops.ctx = &xnu_usb_windows;
    ops.map_mmio = xnu_map_mmio;
    ops.read32 = xnu_read32;
    ops.write32 = xnu_write32;
    ops.delay_us = xnu_delay_us;
    ops.dma_alloc = xnu_dma_alloc;
    ops.dma_free = xnu_dma_free;
    ops.dma_flush = xnu_dma_sync;
    ops.dma_invalidate = xnu_dma_sync;
    ops.phy_power = NULL;
    status = sm8150_usb_glue_start(&ops, local_mac, peer_mac);
    if (status != SM8150_USB_GLUE_OK) {
        return RAPHAEL_USB_XNU_ERR_GLUE_BASE + (int)status;
    }
    if (raphael_kernel_usb_ifnet_start(local_mac) !=
        RAPHAEL_USB_IFNET_XNU_OK) {
        raphael_kernel_usb_ifnet_stop();
        sm8150_usb_glue_stop();
        return RAPHAEL_USB_XNU_ERR_IFNET;
    }
    if (IOCreateThread(xnu_usb_thread, NULL) == NULL) {
        raphael_kernel_usb_ifnet_stop();
        sm8150_usb_glue_stop();
        return RAPHAEL_USB_XNU_ERR_THREAD;
    }
    xnu_usb_started = 1u;
    (void)raphael_kernel_log_emit(RAPHAEL_KERNEL_LOG_INFO,
                                  "usb: pump thread started");
    return RAPHAEL_USB_XNU_OK;
}

void raphael_kernel_usb_stage(const char *stage)
{
    if (stage == NULL) {
        return;
    }
    (void)raphael_kernel_log_emit(RAPHAEL_KERNEL_LOG_INFO, stage);
}
