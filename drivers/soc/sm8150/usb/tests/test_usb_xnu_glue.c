/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for the SM8150/raphael USB XNU glue entry points
 * (sm8150_usb_xnu_glue.c) with synthetic XNU/glue/ifnet mocks and the real
 * raphael kernel-log ring.
 *
 * These checks catch:
 *   - runtime MAC property lookup/size/unicast validation regressions;
 *   - glue failure status mapping, missing ifnet/thread cleanup or advancing
 *     xnu_usb_started on a failed start;
 *   - non-idempotent repeated start (duplicate glue start/thread/log);
 *   - pump thread poll order, 1 ms THREAD_UNINT wait arguments or missing
 *     kernel-log milestone;
 *   - early-start ring preservation: queued bringup records are not reset by
 *     raphael_kernel_usb_start() and stage markers are appended through the
 *     existing kernel-log ring;
 *   - XNU mmap/DMA/delay callback binding regressions.
 */
#include <setjmp.h>
#include <stdio.h>
#include <string.h>

#include "raphael_kernel_log.h"
#include "sm8150_clock_rpmh.h"
#include "sm8150_usb_glue.h"
#include "sm8150_usb_ifnet_xnu.h"
#include "sm8150_usb_xnu.h"

static int failures;

static void check(int condition, const char *defect)
{
    if (!condition) {
        fprintf(stderr, "FAIL: %s\n", defect);
        failures++;
    }
}

/* ---- Mock device tree (/chosen runtime MAC properties) ---- */

static const int dt_chosen_marker;
static uint8_t dt_local_mac[6] = { 0x02u, 0xaau, 0xbbu, 0xccu, 0xddu, 0xeeu };
static uint8_t dt_peer_mac[6] = { 0x02u, 0x11u, 0x22u, 0x33u, 0x44u, 0x55u };
static int dt_lookup_fail;
static int dt_local_missing;
static int dt_peer_missing;
static unsigned int dt_local_size = 6u;
static unsigned int dt_peer_size = 6u;
static int dt_zero_mac;
static int dt_multicast_mac;
static int dt_lookup_calls;
static int dt_property_calls;

int SecureDTLookupEntry(const void *search_point, const char *path,
                        const void **found_entry)
{
    dt_lookup_calls++;
    if (search_point != NULL || path == NULL || found_entry == NULL) {
        return 0;
    }
    if (strcmp(path, "/chosen") != 0 || dt_lookup_fail) {
        return 0;
    }
    *found_entry = &dt_chosen_marker;
    return 1;
}

int SecureDTGetProperty(const void *entry, const char *name,
                        const void **value, unsigned int *size)
{
    uint8_t *bytes;
    unsigned int length;

    dt_property_calls++;
    if (entry != &dt_chosen_marker || name == NULL || value == NULL ||
        size == NULL) {
        return 0;
    }
    if (strcmp(name, RAPHAEL_USB_XNU_MAC_PROPERTY) == 0) {
        if (dt_local_missing) {
            return 0;
        }
        bytes = dt_local_mac;
        length = dt_local_size;
    } else if (strcmp(name, RAPHAEL_USB_XNU_PEER_MAC_PROPERTY) == 0) {
        if (dt_peer_missing) {
            return 0;
        }
        bytes = dt_peer_mac;
        length = dt_peer_size;
    } else {
        return 0;
    }
    *value = bytes;
    *size = length;
    return 1;
}

/* ---- Mock XNU kernel services ---- */

static uint32_t mock_dwc3_window[64];
static uint32_t mock_phy_window[64];
static uint32_t mock_gcc_window[SM8150_CLOCK_GCC_SIZE / 4u];
static uint64_t mock_ml_io_map_fail_phys;
static int mock_ml_io_map_calls;
static int mock_delay_calls;
static int mock_delay_last_us;
static int mock_dma_alloc_calls;
static int mock_dma_free_calls;
static int mock_flush_calls;
static uint64_t mock_flush_last_pa;
static unsigned int mock_flush_last_size;
static int mock_flush_last_phys;
static int mock_dma_alloc_unaligned;
static uint8_t mock_dma_buffer[SM8150_USB_XFER_DMA_SIZE]
    __attribute__((aligned(SM8150_USB_XFER_DMA_ALIGN)));
static const uint64_t mock_dma_pa = 0x31000000ull;

uint64_t ml_io_map(uint64_t phys_addr, uint64_t size)
{
    mock_ml_io_map_calls++;
    (void)size;
    if (phys_addr == mock_ml_io_map_fail_phys) {
        return 0u;
    }
    if (phys_addr == SM8150_USB_DWC3_BASE) {
        return (uint64_t)(uintptr_t)mock_dwc3_window;
    }
    if (phys_addr == SM8150_USB_HS_PHY_BASE) {
        return (uint64_t)(uintptr_t)mock_phy_window;
    }
    if (phys_addr == SM8150_CLOCK_GCC_BASE) {
        return (uint64_t)(uintptr_t)mock_gcc_window;
    }
    return 0u;
}

void delay(int usec)
{
    mock_delay_calls++;
    mock_delay_last_us = usec;
}

void *IOMallocContiguous(uint64_t size, uint64_t alignment,
                         uint64_t *physical_address)
{
    mock_dma_alloc_calls++;
    if (physical_address == NULL || size != SM8150_USB_XFER_DMA_SIZE ||
        alignment != SM8150_USB_XFER_DMA_ALIGN) {
        return NULL;
    }
    *physical_address = mock_dma_pa;
    if (mock_dma_alloc_unaligned) {
        return mock_dma_buffer + 1;
    }
    return mock_dma_buffer;
}

void IOFreeContiguous(void *address, uint64_t size)
{
    mock_dma_free_calls++;
    (void)address;
    (void)size;
}

void flush_dcache64(uint64_t addr, unsigned count, int phys)
{
    mock_flush_calls++;
    mock_flush_last_pa = addr;
    mock_flush_last_size = count;
    mock_flush_last_phys = phys;
}

/* ---- Mock kernel thread creation / wait ---- */

static int mock_thread_calls;
static int mock_thread_fail;
static void (*mock_thread_fn)(void *);
static void *mock_thread_arg;
static int mock_thread_token;

static int mock_assert_wait_calls;
static void *mock_wait_event;
static int mock_wait_interruptible;
static uint32_t mock_wait_interval;
static uint32_t mock_wait_scale;
static int mock_thread_block_calls;
static int mock_thread_block_break;
static jmp_buf mock_thread_break;
static char mock_poll_order[4];
static int mock_poll_order_len;

void *IOCreateThread(void (*function)(void *), void *argument)
{
    mock_thread_calls++;
    if (mock_thread_fail || function == NULL) {
        return NULL;
    }
    mock_thread_fn = function;
    mock_thread_arg = argument;
    return &mock_thread_token;
}

int assert_wait_timeout(void *event, int interruptible, uint32_t interval,
                        uint32_t scale_factor)
{
    mock_assert_wait_calls++;
    mock_wait_event = event;
    mock_wait_interruptible = interruptible;
    mock_wait_interval = interval;
    mock_wait_scale = scale_factor;
    return 0;
}

int thread_block(void (*continuation)(void))
{
    mock_thread_block_calls++;
    (void)continuation;
    if (mock_thread_block_break) {
        longjmp(mock_thread_break, 1);
    }
    return 0;
}

/* ---- Mock USB glue / ifnet entry points ---- */

static enum sm8150_usb_glue_status mock_glue_start_status;
static int mock_glue_start_calls;
static int mock_glue_stop_calls;
static int mock_glue_poll_calls;
static struct sm8150_usb_glue_ops mock_glue_ops;
static uint8_t mock_glue_local_mac[6];
static uint8_t mock_glue_peer_mac[6];

static int mock_ifnet_start_status;
static int mock_ifnet_start_calls;
static int mock_ifnet_stop_calls;
static int mock_ifnet_poll_calls;
static uint8_t mock_ifnet_local_mac[6];

enum sm8150_usb_glue_status sm8150_usb_glue_start(
    const struct sm8150_usb_glue_ops *ops, const uint8_t local_mac[6],
    const uint8_t peer_mac[6])
{
    mock_glue_start_calls++;
    if (ops != NULL) {
        mock_glue_ops = *ops;
    }
    if (local_mac != NULL) {
        memcpy(mock_glue_local_mac, local_mac, 6u);
    }
    if (peer_mac != NULL) {
        memcpy(mock_glue_peer_mac, peer_mac, 6u);
    }
    return mock_glue_start_status;
}

void sm8150_usb_glue_stop(void)
{
    mock_glue_stop_calls++;
}

enum sm8150_usb_glue_status sm8150_usb_glue_poll(void)
{
    mock_glue_poll_calls++;
    if (mock_poll_order_len < (int)sizeof(mock_poll_order)) {
        mock_poll_order[mock_poll_order_len++] = 'G';
    }
    return SM8150_USB_GLUE_OK;
}

int raphael_kernel_usb_ifnet_start(const uint8_t local_mac[6])
{
    mock_ifnet_start_calls++;
    if (local_mac != NULL) {
        memcpy(mock_ifnet_local_mac, local_mac, 6u);
    }
    return mock_ifnet_start_status;
}

void raphael_kernel_usb_ifnet_poll(void)
{
    mock_ifnet_poll_calls++;
    if (mock_poll_order_len < (int)sizeof(mock_poll_order)) {
        mock_poll_order[mock_poll_order_len++] = 'I';
    }
}

void raphael_kernel_usb_ifnet_stop(void)
{
    mock_ifnet_stop_calls++;
}

static void reset_mocks(void)
{
    dt_local_mac[0] = 0x02u;
    dt_local_mac[1] = 0xaau;
    dt_local_mac[2] = 0xbbu;
    dt_local_mac[3] = 0xccu;
    dt_local_mac[4] = 0xddu;
    dt_local_mac[5] = 0xeeu;
    dt_peer_mac[0] = 0x02u;
    dt_peer_mac[1] = 0x11u;
    dt_peer_mac[2] = 0x22u;
    dt_peer_mac[3] = 0x33u;
    dt_peer_mac[4] = 0x44u;
    dt_peer_mac[5] = 0x55u;
    dt_lookup_fail = 0;
    dt_local_missing = 0;
    dt_peer_missing = 0;
    dt_local_size = 6u;
    dt_peer_size = 6u;
    dt_zero_mac = 0;
    dt_multicast_mac = 0;
    dt_lookup_calls = 0;
    dt_property_calls = 0;

    memset(mock_dwc3_window, 0, sizeof(mock_dwc3_window));
    memset(mock_phy_window, 0, sizeof(mock_phy_window));
    memset(mock_gcc_window, 0, sizeof(mock_gcc_window));
    mock_ml_io_map_fail_phys = 0u;
    mock_ml_io_map_calls = 0;
    mock_delay_calls = 0;
    mock_delay_last_us = 0;
    mock_dma_alloc_calls = 0;
    mock_dma_free_calls = 0;
    mock_flush_calls = 0;
    mock_flush_last_pa = 0u;
    mock_flush_last_size = 0u;
    mock_flush_last_phys = 0;
    mock_dma_alloc_unaligned = 0;
    memset(mock_dma_buffer, 0xa5, sizeof(mock_dma_buffer));

    mock_thread_calls = 0;
    mock_thread_fail = 0;
    mock_thread_fn = NULL;
    mock_thread_arg = NULL;
    mock_assert_wait_calls = 0;
    mock_wait_event = NULL;
    mock_wait_interruptible = -1;
    mock_wait_interval = 0u;
    mock_wait_scale = 0u;
    mock_thread_block_calls = 0;
    mock_thread_block_break = 0;
    mock_poll_order_len = 0;
    memset(mock_poll_order, 0, sizeof(mock_poll_order));

    mock_glue_start_status = SM8150_USB_GLUE_OK;
    mock_glue_start_calls = 0;
    mock_glue_stop_calls = 0;
    mock_glue_poll_calls = 0;
    memset(&mock_glue_ops, 0, sizeof(mock_glue_ops));
    memset(mock_glue_local_mac, 0, sizeof(mock_glue_local_mac));
    memset(mock_glue_peer_mac, 0, sizeof(mock_glue_peer_mac));
    mock_ifnet_start_status = RAPHAEL_USB_IFNET_XNU_OK;
    mock_ifnet_start_calls = 0;
    mock_ifnet_stop_calls = 0;
    mock_ifnet_poll_calls = 0;
    memset(mock_ifnet_local_mac, 0, sizeof(mock_ifnet_local_mac));

    raphael_kernel_log_reset();
}

static void test_mac_failures(void)
{
    reset_mocks();
    dt_lookup_fail = 1;
    check(raphael_kernel_usb_start() == RAPHAEL_USB_XNU_ERR_MAC,
          "missing /chosen lookup must fail with ERR_MAC");
    check(mock_glue_start_calls == 0 && mock_ifnet_start_calls == 0 &&
              mock_thread_calls == 0 && raphael_kernel_log_pending() == 0u,
          "MAC lookup failure must not start glue/ifnet/thread or log");

    reset_mocks();
    dt_local_missing = 1;
    check(raphael_kernel_usb_start() == RAPHAEL_USB_XNU_ERR_MAC &&
              mock_glue_start_calls == 0,
          "missing local MAC property must fail before glue start");

    reset_mocks();
    dt_peer_missing = 1;
    check(raphael_kernel_usb_start() == RAPHAEL_USB_XNU_ERR_MAC &&
              mock_glue_start_calls == 0,
          "missing peer MAC property must fail before glue start");

    reset_mocks();
    dt_local_size = 5u;
    check(raphael_kernel_usb_start() == RAPHAEL_USB_XNU_ERR_MAC &&
              mock_glue_start_calls == 0,
          "non-6-byte MAC property must be rejected");

    reset_mocks();
    dt_local_mac[0] = 0u;
    dt_local_mac[1] = 0u;
    dt_local_mac[2] = 0u;
    dt_local_mac[3] = 0u;
    dt_local_mac[4] = 0u;
    dt_local_mac[5] = 0u;
    check(raphael_kernel_usb_start() == RAPHAEL_USB_XNU_ERR_MAC,
          "all-zero runtime MAC must be rejected");

    reset_mocks();
    dt_local_mac[0] |= 0x01u;
    check(raphael_kernel_usb_start() == RAPHAEL_USB_XNU_ERR_MAC,
          "multicast runtime MAC must be rejected");
}

static void test_glue_ifnet_thread_failures(void)
{
    reset_mocks();
    mock_glue_start_status = SM8150_USB_GLUE_ERR_PHY;
    check(raphael_kernel_usb_start() ==
              RAPHAEL_USB_XNU_ERR_GLUE_BASE + SM8150_USB_GLUE_ERR_PHY,
          "glue start failure status must map to ERR_GLUE_BASE + status");
    check(mock_ifnet_start_calls == 0 && mock_thread_calls == 0 &&
              mock_glue_stop_calls == 0 && raphael_kernel_log_pending() == 0u,
          "glue start failure must not touch ifnet/thread or emit started log");

    reset_mocks();
    mock_ifnet_start_status = 156;
    check(raphael_kernel_usb_start() == RAPHAEL_USB_XNU_ERR_IFNET,
          "ifnet start failure must return ERR_IFNET");
    check(mock_glue_start_calls == 1 && mock_ifnet_start_calls == 1 &&
              mock_ifnet_stop_calls == 1 && mock_glue_stop_calls == 1 &&
              mock_thread_calls == 0 && raphael_kernel_log_pending() == 0u,
          "ifnet failure must stop ifnet/glue and skip pump thread/log");

    reset_mocks();
    mock_thread_fail = 1;
    check(raphael_kernel_usb_start() == RAPHAEL_USB_XNU_ERR_THREAD,
          "thread creation failure must return ERR_THREAD");
    check(mock_ifnet_start_calls == 1 && mock_ifnet_stop_calls == 1 &&
              mock_glue_stop_calls == 1 && mock_thread_calls == 1 &&
              raphael_kernel_log_pending() == 0u,
          "thread failure must clean up ifnet/glue and not log started");
    check(raphael_kernel_log_emit(RAPHAEL_KERNEL_LOG_INFO, "bringup: ready") ==
              RAPHAEL_KERNEL_LOG_OK &&
              raphael_kernel_log_pending() == 1u,
          "ring must remain usable after failed starts");
    raphael_kernel_usb_stage(NULL);
    check(raphael_kernel_log_pending() == 1u,
          "NULL stage must be ignored without touching the ring");
}

static void test_success_and_idempotence(void)
{
    const uint8_t expected_local[6] = { 0x02u, 0xaau, 0xbbu,
                                        0xccu, 0xddu, 0xeeu };
    const uint8_t expected_peer[6] = { 0x02u, 0x11u, 0x22u,
                                       0x33u, 0x44u, 0x55u };
    int jumped;

    reset_mocks();
    check(raphael_kernel_log_emit(RAPHAEL_KERNEL_LOG_INFO,
                                  "bringup: boot_args accepted") ==
              RAPHAEL_KERNEL_LOG_OK &&
              raphael_kernel_log_emit(RAPHAEL_KERNEL_LOG_INFO,
                                      "bringup: ready") ==
                  RAPHAEL_KERNEL_LOG_OK &&
              raphael_kernel_log_pending() == 2u,
          "early bringup ring fixture must hold two queued records");

    check(raphael_kernel_usb_start() == RAPHAEL_USB_XNU_OK,
          "valid runtime MACs and mocks must start the glue");
    check(mock_glue_start_calls == 1 && mock_ifnet_start_calls == 1 &&
              mock_thread_calls == 1 && mock_thread_fn != NULL &&
              mock_thread_arg == NULL,
          "success must start glue, ifnet and one pump thread");
    check(memcmp(mock_glue_local_mac, expected_local, 6u) == 0 &&
              memcmp(mock_glue_peer_mac, expected_peer, 6u) == 0 &&
              memcmp(mock_ifnet_local_mac, expected_local, 6u) == 0,
          "runtime local/peer MACs must reach glue and ifnet unchanged");
    check(mock_glue_ops.ctx != NULL && mock_glue_ops.map_mmio != NULL &&
              mock_glue_ops.read32 != NULL && mock_glue_ops.write32 != NULL &&
              mock_glue_ops.delay_us != NULL &&
              mock_glue_ops.dma_alloc != NULL &&
              mock_glue_ops.dma_free != NULL &&
              mock_glue_ops.dma_flush != NULL &&
              mock_glue_ops.dma_invalidate != NULL &&
              mock_glue_ops.phy_power == NULL,
          "XNU glue must bind all callbacks and keep phy_power optional");
    check(raphael_kernel_log_pending() == 3u &&
              raphael_kernel_log_next_sequence() == 3u,
          "early bringup ring must be preserved and started log appended");
    {
        struct raphael_kernel_log_record record;

        check(raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_OK &&
                  strcmp(record.text, "bringup: boot_args accepted") == 0 &&
                  raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_OK &&
                  strcmp(record.text, "bringup: ready") == 0 &&
                  raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_OK &&
                  strcmp(record.text, "usb: pump thread started") == 0,
              "queued bringup records must precede the USB started record");
        check(raphael_kernel_log_pending() == 0u,
              "ring drain must consume exactly the three records");
    }

    check(raphael_kernel_usb_start() == RAPHAEL_USB_XNU_OK &&
              mock_glue_start_calls == 1 && mock_ifnet_start_calls == 1 &&
              mock_thread_calls == 1 && raphael_kernel_log_pending() == 0u,
          "repeated successful start must be idempotent without new log");

    raphael_kernel_usb_stage("stage: bsd_init pre-root-mount");
    raphael_kernel_usb_stage("stage: root mounted");
    check(raphael_kernel_log_pending() == 2u &&
              raphael_kernel_log_next_sequence() == 5u,
          "stage markers must append to the kernel-log ring");
    {
        struct raphael_kernel_log_record record;

        check(raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_OK &&
                  strcmp(record.text, "stage: bsd_init pre-root-mount") == 0 &&
                  raphael_kernel_log_pop(&record) == RAPHAEL_KERNEL_LOG_OK &&
                  strcmp(record.text, "stage: root mounted") == 0 &&
                  raphael_kernel_log_pending() == 0u,
              "stage markers must keep their exact text and order");
    }

    jumped = 0;
    mock_thread_block_break = 1;
    if (setjmp(mock_thread_break) == 0) {
        mock_thread_fn(mock_thread_arg);
        jumped = 1;
    }
    check(jumped == 0, "pump thread must reach thread_block");
    check(mock_poll_order_len == 2 && mock_poll_order[0] == 'G' &&
              mock_poll_order[1] == 'I' && mock_glue_poll_calls == 1 &&
              mock_ifnet_poll_calls == 1,
          "pump thread must poll glue then ifnet once per iteration");
    check(mock_assert_wait_calls == 1 && mock_wait_event != NULL &&
              mock_wait_interruptible == 0 && mock_wait_interval == 1u &&
              mock_wait_scale == 1000000u && mock_thread_block_calls == 1,
          "pump thread must block THREAD_UNINT for 1 ms at 1,000,000 ns");
}

static void test_xnu_callbacks(void)
{
    volatile uint32_t *mapped = NULL;
    uint32_t value = 0u;
    void *va = NULL;
    uint64_t pa = 0u;

    check(mock_glue_ops.ctx != NULL,
          "callback test requires the started glue mock ops");
    check(mock_glue_ops.map_mmio(mock_glue_ops.ctx, SM8150_USB_DWC3_BASE,
                                 SM8150_USB_DWC3_SIZE, &mapped) == 0 &&
              mapped != NULL && mock_ml_io_map_calls == 1,
          "map_mmio must map the DWC3 window through ml_io_map");
    check(mock_glue_ops.write32(mock_glue_ops.ctx, SM8150_USB_DWC3_BASE + 4u,
                                0x12345678u) == 0 &&
              mock_glue_ops.read32(mock_glue_ops.ctx,
                                   SM8150_USB_DWC3_BASE + 4u, &value) == 0 &&
              value == 0x12345678u,
          "read32/write32 must translate the DWC3 window offset");
    check(mock_glue_ops.read32(mock_glue_ops.ctx, SM8150_USB_DWC3_BASE + 2u,
                               &value) != 0 &&
              mock_glue_ops.write32(mock_glue_ops.ctx, 0x1000u, 1u) != 0,
          "unaligned or out-of-window accesses must be rejected");
    check(mock_glue_ops.delay_us(mock_glue_ops.ctx, 2500u) == 0 &&
              mock_delay_calls == 1 && mock_delay_last_us == 2500,
          "delay_us must wrap XNU delay()");
    check(mock_glue_ops.delay_us(mock_glue_ops.ctx, 0x80000000u) != 0 &&
              mock_delay_calls == 1,
          "delay_us must reject values outside int range");

    memset(mock_dma_buffer, 0xa5, sizeof(mock_dma_buffer));
    check(mock_glue_ops.dma_alloc(mock_glue_ops.ctx,
                                  SM8150_USB_XFER_DMA_SIZE,
                                  SM8150_USB_XFER_DMA_ALIGN, &va, &pa) == 0 &&
              va == mock_dma_buffer && pa == mock_dma_pa &&
              mock_dma_buffer[0] == 0u &&
              mock_dma_buffer[sizeof(mock_dma_buffer) - 1u] == 0u,
          "dma_alloc must allocate aligned zeroed contiguous DMA");
    check(mock_glue_ops.dma_flush(mock_glue_ops.ctx, pa, 64u) == 0 &&
              mock_flush_calls == 1 && mock_flush_last_pa == pa &&
              mock_flush_last_size == 64u && mock_flush_last_phys == 1,
          "dma_flush must call flush_dcache64(pa, size, phys=1)");
    check(mock_glue_ops.dma_invalidate(mock_glue_ops.ctx, pa, 32u) == 0 &&
              mock_flush_calls == 2,
          "dma_invalidate must share the cache sync path");
    mock_glue_ops.dma_free(mock_glue_ops.ctx, va, 64u);
    check(mock_dma_free_calls == 1, "dma_free must call IOFreeContiguous");

    mock_dma_alloc_unaligned = 1;
    check(mock_glue_ops.dma_alloc(mock_glue_ops.ctx,
                                  SM8150_USB_XFER_DMA_SIZE,
                                  SM8150_USB_XFER_DMA_ALIGN, &va, &pa) != 0,
          "dma_alloc must reject an unaligned DMA allocation");
    check(mock_glue_ops.dma_flush(mock_glue_ops.ctx, 0u, 64u) != 0 &&
              mock_glue_ops.dma_flush(mock_glue_ops.ctx, mock_dma_pa, 0u) !=
                  0 &&
              mock_glue_ops.dma_flush(mock_glue_ops.ctx, mock_dma_pa,
                                      0x100000000ull) != 0,
          "dma_flush must reject NULL physical or zero/oversize length");
}

int main(void)
{
    test_mac_failures();
    test_glue_ifnet_thread_failures();
    test_success_and_idempotence();
    test_xnu_callbacks();

    if (failures != 0) {
        fprintf(stderr, "sm8150_usb_xnu_glue_host: %d failure(s)\n",
                failures);
        return 1;
    }
    printf("sm8150_usb_xnu_glue_host: all checks passed\n");
    return 0;
}
