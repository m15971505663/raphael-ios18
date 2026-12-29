/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * SM8150/raphael USB DWC3 device + HS PHY + CDC-ECM + kernel-log UDP 5140
 * glue orchestration (T-M1-26).
 *
 * Sources are cited in include/sm8150_usb_glue.h. Portable C11: the caller
 * supplies MMIO mapping, delay and DMA callbacks (ports, PHY, DWC3 and
 * clock-rpmh are existing project modules). Runtime MACs are supplied by the
 * caller and never printed or compiled in.
 */
#include "sm8150_usb_glue.h"

#include "raphael_kernel_log.h"
#include "sm8150_clock_rpmh.h"

_Static_assert(SM8150_USB_GLUE_EVENT_BUFFER_SIZE ==
                   SM8150_USB_DWC3_EVENT_BUFFER_SIZE,
               "event buffer size mismatch");
_Static_assert(SM8150_USB_GLUE_EVENT_BUFFER_SIZE <=
                   SM8150_USB_XFER_DMA_EP0_TRB_OFFSET -
                       SM8150_USB_XFER_DMA_EVENT_OFFSET,
               "event buffer DMA region too small");
_Static_assert(SM8150_USB_GLUE_EP0_SETUP_TRB_LEN ==
                   SM8150_USB_XFER_EP0_SETUP_LEN,
               "EP0 setup TRB length mismatch");
_Static_assert(SM8150_USB_GLUE_EP0_BUFFER_SIZE ==
                   SM8150_USB_XFER_EP0_DATA_SIZE,
               "EP0 buffer size mismatch");
_Static_assert(SM8150_USB_GLUE_EP0_TRB_COUNT ==
                   SM8150_USB_XFER_EP0_TRB_COUNT,
               "EP0 TRB count mismatch");

struct sm8150_usb_glue_state {
    bool started;
    struct sm8150_usb_glue_ops ops;
    struct sm8150_usb_phy_state phy_state;
    struct sm8150_usb_xfer_state xfer;
    struct sm8150_usb_log_config log_config;
    uint8_t local_mac[6];
    uint8_t peer_mac[6];
    uint8_t log_frame[SM8150_USB_LOG_MAX_FRAME_SIZE];
    void *dma_va;
    uint64_t dma_pa;
    bool dma_allocated;
    uint32_t log_emitted;
};

static struct sm8150_usb_glue_state glue_state;

static bool mac_valid(const uint8_t mac[6])
{
    bool all_zero = true;
    size_t index;

    if (mac == NULL || (mac[0] & 0x01u) != 0u) {
        return false;
    }
    for (index = 0u; index < 6u; index++) {
        if (mac[index] != 0u) {
            all_zero = false;
        }
    }
    return !all_zero;
}

static bool strings_equal(const char *left, const char *right)
{
    size_t index;

    if (left == NULL || right == NULL) {
        return false;
    }
    for (index = 0u; left[index] != '\0' || right[index] != '\0'; index++) {
        if (left[index] != right[index]) {
            return false;
        }
    }
    return true;
}

static int state_read32(struct sm8150_usb_glue_state *state,
                        uint32_t base, uint32_t size, uint32_t offset,
                        uint32_t *value)
{
    if (state == NULL || state->ops.read32 == NULL || value == NULL ||
        (offset & 3u) != 0u || offset > size || size - offset < 4u) {
        return 1;
    }
    return state->ops.read32(state->ops.ctx, base + offset, value);
}

static int state_write32(struct sm8150_usb_glue_state *state,
                         uint32_t base, uint32_t size, uint32_t offset,
                         uint32_t value)
{
    if (state == NULL || state->ops.write32 == NULL || (offset & 3u) != 0u ||
        offset > size || size - offset < 4u) {
        return 1;
    }
    return state->ops.write32(state->ops.ctx, base + offset, value);
}

static int glue_gcc_reset_line(struct sm8150_usb_glue_state *state,
                               uint32_t offset, bool assert_reset)
{
    uint32_t value = 0u;
    uint32_t readback = 0u;

    if (state_read32(state, SM8150_CLOCK_GCC_BASE, SM8150_CLOCK_GCC_SIZE,
                     offset, &value) != 0) {
        return 1;
    }
    if (assert_reset) {
        value |= SM8150_USB_GLUE_RESET_MASK;
    } else {
        value &= ~SM8150_USB_GLUE_RESET_MASK;
    }
    if (state_write32(state, SM8150_CLOCK_GCC_BASE, SM8150_CLOCK_GCC_SIZE,
                      offset, value) != 0) {
        return 1;
    }
    /* Read back to ensure write completion (reset.c:38-39). */
    if (state_read32(state, SM8150_CLOCK_GCC_BASE, SM8150_CLOCK_GCC_SIZE,
                     offset, &readback) != 0) {
        return 1;
    }
    return 0;
}

static int glue_gdsc_power_on(struct sm8150_usb_glue_state *state)
{
    uint32_t value = 0u;
    uint32_t cfg_offset = SM8150_USB_GLUE_GDSC_GDSCR_OFFSET +
                          SM8150_USB_GLUE_GDSC_CFG_OFFSET;
    uint32_t poll;
    bool complete = false;

    /* gdsc.c:139-150: clear SW_COLLAPSE; gdsc.c:60-81,103-116: poll
     * CFG_GDSCR.POWER_UP_COMPLETE for STATUS_POLL_TIMEOUT_US. */
    if (state_read32(state, SM8150_CLOCK_GCC_BASE, SM8150_CLOCK_GCC_SIZE,
                     SM8150_USB_GLUE_GDSC_GDSCR_OFFSET, &value) != 0) {
        return 1;
    }
    value &= ~SM8150_USB_GLUE_GDSC_SW_COLLAPSE_MASK;
    if (state_write32(state, SM8150_CLOCK_GCC_BASE, SM8150_CLOCK_GCC_SIZE,
                      SM8150_USB_GLUE_GDSC_GDSCR_OFFSET, value) != 0) {
        return 1;
    }
    for (poll = 0u;
         poll < SM8150_USB_GLUE_GDSC_STATUS_POLL_TIMEOUT_US /
                    SM8150_USB_GLUE_GDSC_POLL_INTERVAL_US;
         poll++) {
        if (state_read32(state, SM8150_CLOCK_GCC_BASE,
                         SM8150_CLOCK_GCC_SIZE, cfg_offset, &value) != 0) {
            return 1;
        }
        if ((value & SM8150_USB_GLUE_GDSC_POWER_UP_COMPLETE) != 0u) {
            complete = true;
            break;
        }
        if (state->ops.delay_us(state->ops.ctx,
                                SM8150_USB_GLUE_GDSC_POLL_INTERVAL_US) != 0) {
            return 1;
        }
    }
    if (!complete) {
        return 1;
    }
    /* gdsc.c:293: memory retention to clock enable delay. */
    if (state->ops.delay_us(state->ops.ctx,
                            SM8150_USB_GLUE_GDSC_ENABLE_DELAY_US) != 0) {
        return 1;
    }
    return 0;
}

static int glue_dwc3_read(void *ctx, uint32_t offset, uint32_t *value)
{
    struct sm8150_usb_glue_state *state =
        (struct sm8150_usb_glue_state *)ctx;

    if (state == NULL) {
        return 1;
    }
    return state_read32(state, SM8150_USB_DWC3_BASE, SM8150_USB_DWC3_SIZE,
                        offset, value);
}

static int glue_dwc3_write(void *ctx, uint32_t offset, uint32_t value)
{
    struct sm8150_usb_glue_state *state =
        (struct sm8150_usb_glue_state *)ctx;

    if (state == NULL) {
        return 1;
    }
    return state_write32(state, SM8150_USB_DWC3_BASE, SM8150_USB_DWC3_SIZE,
                         offset, value);
}

static int glue_usb_mmio_read32(void *ctx, uint32_t address,
                                uint32_t *value)
{
    uint32_t offset;

    if (address < SM8150_USB_DWC3_BASE) {
        return 1;
    }
    offset = address - SM8150_USB_DWC3_BASE;
    return glue_dwc3_read(ctx, offset, value);
}

static int glue_usb_mmio_write32(void *ctx, uint32_t address,
                                 uint32_t value)
{
    uint32_t offset;

    if (address < SM8150_USB_DWC3_BASE) {
        return 1;
    }
    offset = address - SM8150_USB_DWC3_BASE;
    return glue_dwc3_write(ctx, offset, value);
}

static int glue_usb_delay_us(void *ctx, uint32_t microseconds)
{
    struct sm8150_usb_glue_state *state =
        (struct sm8150_usb_glue_state *)ctx;

    if (state == NULL || state->ops.delay_us == NULL) {
        return 1;
    }
    return state->ops.delay_us(state->ops.ctx, microseconds);
}

static int glue_usb_reset_controller(void *ctx, const char *reset_name)
{
    struct sm8150_usb_glue_state *state =
        (struct sm8150_usb_glue_state *)ctx;
    int rc;

    if (state == NULL || !strings_equal(reset_name, SM8150_USB_RESET_NAME)) {
        return 1;
    }
    /* reset.c:14-23: assert -> 1 us default delay -> deassert; wrapper
     * BCR offset from gcc-sm8150.c:3717. */
    rc = glue_gcc_reset_line(state,
                             SM8150_USB_GLUE_USB30_PRIM_BCR_OFFSET, true);
    if (rc != 0) {
        return rc;
    }
    if (state->ops.delay_us(state->ops.ctx,
                            SM8150_USB_GLUE_RESET_DELAY_US) != 0) {
        return 1;
    }
    return glue_gcc_reset_line(state,
                               SM8150_USB_GLUE_USB30_PRIM_BCR_OFFSET, false);
}

static int glue_phy_read(void *ctx, uint32_t offset, uint32_t *value)
{
    struct sm8150_usb_glue_state *state =
        (struct sm8150_usb_glue_state *)ctx;

    if (state == NULL) {
        return 1;
    }
    return state_read32(state, SM8150_USB_HS_PHY_BASE,
                        SM8150_USB_HS_PHY_SIZE, offset, value);
}

static int glue_phy_write(void *ctx, uint32_t offset, uint32_t value)
{
    struct sm8150_usb_glue_state *state =
        (struct sm8150_usb_glue_state *)ctx;

    if (state == NULL) {
        return 1;
    }
    return state_write32(state, SM8150_USB_HS_PHY_BASE,
                         SM8150_USB_HS_PHY_SIZE, offset, value);
}

static int glue_phy_power(void *ctx, bool on)
{
    struct sm8150_usb_glue_state *state =
        (struct sm8150_usb_glue_state *)ctx;

    if (state == NULL || state->ops.phy_power == NULL) {
        return 0;
    }
    return state->ops.phy_power(state->ops.ctx, on);
}

static int glue_phy_reset_line(void *ctx, const char *reset_name,
                               bool assert_reset)
{
    struct sm8150_usb_glue_state *state =
        (struct sm8150_usb_glue_state *)ctx;

    if (state == NULL || !strings_equal(reset_name,
                                        SM8150_USB_HS_PHY_RESET_NAME)) {
        return 1;
    }
    return glue_gcc_reset_line(state,
                               SM8150_USB_GLUE_QUSB2PHY_PRIM_BCR_OFFSET,
                               assert_reset);
}

static int glue_phy_init(void *ctx, const struct sm8150_usb_phy_config *config)
{
    struct sm8150_usb_glue_state *state =
        (struct sm8150_usb_glue_state *)ctx;
    struct sm8150_usb_phy_hw phy_hw;

    (void)config;
    if (state == NULL) {
        return 1;
    }
    phy_hw.ctx = state;
    phy_hw.read32 = glue_phy_read;
    phy_hw.write32 = glue_phy_write;
    phy_hw.delay_us = glue_usb_delay_us;
    phy_hw.reset = glue_phy_reset_line;
    phy_hw.power_on = glue_phy_power;
    return sm8150_usb_phy_init(&state->phy_state, &phy_hw) ==
                   SM8150_USB_PHY_OK
               ? 0
               : 1;
}

static int glue_xfer_read32(void *ctx, uint32_t offset, uint32_t *value)
{
    return glue_dwc3_read(ctx, offset, value);
}

static int glue_xfer_write32(void *ctx, uint32_t offset, uint32_t value)
{
    return glue_dwc3_write(ctx, offset, value);
}

static int glue_xfer_delay_us(void *ctx, uint32_t microseconds)
{
    struct sm8150_usb_glue_state *state =
        (struct sm8150_usb_glue_state *)ctx;

    if (state == NULL || state->ops.delay_us == NULL) {
        return 1;
    }
    return state->ops.delay_us(state->ops.ctx, microseconds);
}

static int glue_xfer_dma_flush(void *ctx, uint64_t pa, size_t size)
{
    struct sm8150_usb_glue_state *state =
        (struct sm8150_usb_glue_state *)ctx;

    if (state == NULL || state->ops.dma_flush == NULL) {
        return 1;
    }
    return state->ops.dma_flush(state->ops.ctx, pa, size);
}

static int glue_xfer_dma_invalidate(void *ctx, uint64_t pa, size_t size)
{
    struct sm8150_usb_glue_state *state =
        (struct sm8150_usb_glue_state *)ctx;

    if (state == NULL || state->ops.dma_invalidate == NULL) {
        return 1;
    }
    return state->ops.dma_invalidate(state->ops.ctx, pa, size);
}

static enum sm8150_usb_glue_status map_usb_status(
    enum sm8150_usb_status status)
{
    switch (status) {
    case SM8150_USB_OK:
        return SM8150_USB_GLUE_OK;
    case SM8150_USB_ERR_RESET:
        return SM8150_USB_GLUE_ERR_RESET;
    case SM8150_USB_ERR_CLOCK:
        return SM8150_USB_GLUE_ERR_CLOCK;
    case SM8150_USB_ERR_PHY:
        return SM8150_USB_GLUE_ERR_PHY;
    case SM8150_USB_ERR_MMIO:
        return SM8150_USB_GLUE_ERR_MMIO;
    case SM8150_USB_ERR_DELAY:
        return SM8150_USB_GLUE_ERR_DELAY;
    case SM8150_USB_ERR_TIMEOUT:
        return SM8150_USB_GLUE_ERR_TIMEOUT;
    case SM8150_USB_ERR_ENDPOINT:
        return SM8150_USB_GLUE_ERR_ENDPOINT;
    case SM8150_USB_ERR_INVALID_CONFIG:
        return SM8150_USB_GLUE_ERR_CONFIG;
    default:
        return SM8150_USB_GLUE_ERR_CONTROLLER;
    }
}

static enum sm8150_usb_glue_status map_xfer_status(
    enum sm8150_usb_xfer_status status)
{
    switch (status) {
    case SM8150_USB_XFER_OK:
        return SM8150_USB_GLUE_OK;
    case SM8150_USB_XFER_ERR_MMIO:
        return SM8150_USB_GLUE_ERR_MMIO;
    case SM8150_USB_XFER_ERR_DMA:
        return SM8150_USB_GLUE_ERR_DMA;
    case SM8150_USB_XFER_ERR_DELAY:
        return SM8150_USB_GLUE_ERR_DELAY;
    case SM8150_USB_XFER_ERR_TIMEOUT:
        return SM8150_USB_GLUE_ERR_TIMEOUT;
    case SM8150_USB_XFER_ERR_ENDPOINT:
        return SM8150_USB_GLUE_ERR_ENDPOINT;
    case SM8150_USB_XFER_ERR_CONFIG:
        return SM8150_USB_GLUE_ERR_ECM;
    case SM8150_USB_XFER_ERR_INVALID_ARGUMENT:
        return SM8150_USB_GLUE_ERR_INVALID_ARGUMENT;
    default:
        return SM8150_USB_GLUE_ERR_CONTROLLER;
    }
}

static void glue_cleanup(void)
{
    struct sm8150_usb_glue_ops ops = glue_state.ops;
    void *dma_va = glue_state.dma_va;
    bool dma_allocated = glue_state.dma_allocated;

    raphael_kernel_log_set_sink(NULL);
    sm8150_usb_xfer_deinit(&glue_state.xfer);
    sm8150_usb_deinit();
    if (dma_allocated && ops.dma_free != NULL && dma_va != NULL) {
        ops.dma_free(ops.ctx, dma_va, SM8150_USB_XFER_DMA_SIZE);
    }
    {
        size_t index;

        for (index = 0u; index < sizeof(glue_state); index++) {
            ((uint8_t *)&glue_state)[index] = 0u;
        }
    }
}

static int glue_log_emit(void *ctx,
                         const struct raphael_kernel_log_record *record)
{
    struct sm8150_usb_glue_state *state =
        (struct sm8150_usb_glue_state *)ctx;
    uint8_t payload[RAPHAEL_KERNEL_LOG_TEXT_MAX + 1u];
    size_t text_len = 0u;
    size_t frame_len = 0u;
    enum sm8150_usb_status status;

    if (state == NULL || record == NULL || !state->started ||
        !sm8150_usb_xfer_ecm_ready(&state->xfer)) {
        return 1;
    }
    while (text_len + 1u < RAPHAEL_KERNEL_LOG_TEXT_MAX &&
           record->text[text_len] != '\0') {
        payload[text_len] = (uint8_t)record->text[text_len];
        text_len++;
    }
    payload[text_len++] = '\n';
    status = sm8150_usb_log_build_frame(
        &state->log_config, payload, text_len, state->log_frame,
        sizeof(state->log_frame), &frame_len);
    if (status != SM8150_USB_OK) {
        return 1;
    }
    if (sm8150_usb_xfer_tx_ecm(&state->xfer, state->log_frame,
                               frame_len) != SM8150_USB_XFER_OK) {
        return 1;
    }
    state->log_emitted++;
    return 0;
}

enum sm8150_usb_glue_status sm8150_usb_glue_start(
    const struct sm8150_usb_glue_ops *ops,
    const uint8_t local_mac[6], const uint8_t peer_mac[6])
{
    struct sm8150_usb_backend usb_backend;
    struct sm8150_usb_xfer_hw xfer_hw;
    struct sm8150_usb_ecm_identity identity;
    struct raphael_kernel_log_sink sink;
    enum sm8150_usb_glue_status status;
    enum sm8150_usb_xfer_status xfer_status;
    uint8_t *dma_bytes = NULL;
    uint64_t dma_pa = 0u;
    size_t index;

    if (glue_state.started) {
        return SM8150_USB_GLUE_ERR_ALREADY_STARTED;
    }
    if (ops == NULL || ops->map_mmio == NULL || ops->read32 == NULL ||
        ops->write32 == NULL || ops->delay_us == NULL ||
        ops->dma_alloc == NULL || ops->dma_free == NULL ||
        ops->dma_flush == NULL || ops->dma_invalidate == NULL ||
        !mac_valid(local_mac) || !mac_valid(peer_mac)) {
        return SM8150_USB_GLUE_ERR_INVALID_ARGUMENT;
    }
    {
        size_t clear;

        for (clear = 0u; clear < sizeof(glue_state); clear++) {
            ((uint8_t *)&glue_state)[clear] = 0u;
        }
    }
    glue_state.ops = *ops;
    for (index = 0u; index < 6u; index++) {
        glue_state.local_mac[index] = local_mac[index];
        glue_state.peer_mac[index] = peer_mac[index];
    }

    {
        volatile uint32_t *mapped = NULL;

        if (ops->map_mmio(ops->ctx, SM8150_USB_DWC3_BASE,
                          SM8150_USB_DWC3_SIZE, &mapped) != 0 ||
            mapped == NULL) {
            glue_cleanup();
            return SM8150_USB_GLUE_ERR_MAP;
        }
        mapped = NULL;
        if (ops->map_mmio(ops->ctx, SM8150_USB_HS_PHY_BASE,
                          SM8150_USB_HS_PHY_SIZE, &mapped) != 0 ||
            mapped == NULL) {
            glue_cleanup();
            return SM8150_USB_GLUE_ERR_MAP;
        }
        mapped = NULL;
        if (ops->map_mmio(ops->ctx, SM8150_CLOCK_GCC_BASE,
                          SM8150_CLOCK_GCC_SIZE, &mapped) != 0 ||
            mapped == NULL) {
            glue_cleanup();
            return SM8150_USB_GLUE_ERR_MAP;
        }
    }

    if (glue_gdsc_power_on(&glue_state) != 0) {
        glue_cleanup();
        return SM8150_USB_GLUE_ERR_POWER;
    }

    if (ops->dma_alloc(ops->ctx, SM8150_USB_XFER_DMA_SIZE,
                       SM8150_USB_XFER_DMA_ALIGN, (void **)&dma_bytes,
                       &dma_pa) != 0 ||
        dma_bytes == NULL || dma_pa == 0u ||
        (dma_pa & (SM8150_USB_XFER_DMA_ALIGN - 1u)) != 0u ||
        ((uintptr_t)dma_bytes & (SM8150_USB_XFER_DMA_ALIGN - 1u)) != 0u) {
        glue_cleanup();
        return SM8150_USB_GLUE_ERR_DMA;
    }
    glue_state.dma_va = dma_bytes;
    glue_state.dma_pa = dma_pa;
    glue_state.dma_allocated = true;
    for (index = 0u; index < SM8150_USB_XFER_DMA_SIZE; index++) {
        dma_bytes[index] = 0u;
    }

    /* HS PHY reference clock RPMH_CXO_CLK (sm8150.dtsi:3456-3457). */
    if (sm8150_clock_enable(SM8150_CLOCK_RPMH_CXO) != SM8150_CLOCK_RPMH_OK) {
        glue_cleanup();
        return SM8150_USB_GLUE_ERR_CLOCK;
    }

    usb_backend.ctx = &glue_state;
    usb_backend.mmio_read32 = glue_usb_mmio_read32;
    usb_backend.mmio_write32 = glue_usb_mmio_write32;
    usb_backend.delay_us = glue_usb_delay_us;
    usb_backend.reset_controller = glue_usb_reset_controller;
    usb_backend.phy_init = glue_phy_init;
    usb_backend.event_buffer_dma =
        dma_pa + SM8150_USB_XFER_DMA_EVENT_OFFSET;
    status = map_usb_status(sm8150_usb_init(&usb_backend));
    if (status != SM8150_USB_GLUE_OK) {
        glue_cleanup();
        return status;
    }

    for (index = 0u; index < sizeof(identity); index++) {
        ((uint8_t *)&identity)[index] = 0u;
    }
    identity.bcd_usb = (uint16_t)SM8150_USB_ECM_BCD_USB;
    identity.id_vendor = (uint16_t)SM8150_USB_GLUE_ID_VENDOR;
    identity.id_product = (uint16_t)SM8150_USB_GLUE_ID_PRODUCT;
    identity.bcd_device = (uint16_t)SM8150_USB_GLUE_BCD_DEVICE;
    identity.i_mac = SM8150_USB_GLUE_STRING_INDEX_MAC;
    identity.config_attributes = SM8150_USB_GLUE_CONFIG_ATTRIBUTES;
    identity.config_max_power = SM8150_USB_GLUE_CONFIG_MAX_POWER;
    for (index = 0u; index < 6u; index++) {
        identity.mac[index] = glue_state.local_mac[index];
    }

    xfer_hw.ctx = &glue_state;
    xfer_hw.read32 = glue_xfer_read32;
    xfer_hw.write32 = glue_xfer_write32;
    xfer_hw.delay_us = glue_xfer_delay_us;
    xfer_hw.dma_flush = glue_xfer_dma_flush;
    xfer_hw.dma_invalidate = glue_xfer_dma_invalidate;
    xfer_status = sm8150_usb_xfer_init(
        &glue_state.xfer, &xfer_hw, glue_state.dma_va, glue_state.dma_pa,
        &identity);
    if (xfer_status != SM8150_USB_XFER_OK) {
        glue_cleanup();
        return map_xfer_status(xfer_status);
    }
    if (sm8150_usb_log_default_config(
            glue_state.local_mac, glue_state.peer_mac,
            &glue_state.log_config) != SM8150_USB_OK) {
        glue_cleanup();
        return SM8150_USB_GLUE_ERR_ECM;
    }

    glue_state.started = true;
    sink.ctx = &glue_state;
    sink.emit = glue_log_emit;
    raphael_kernel_log_set_sink(&sink);
    (void)raphael_kernel_log_emit(RAPHAEL_KERNEL_LOG_INFO,
                                  "usb: controller up");
    return SM8150_USB_GLUE_OK;
}

void sm8150_usb_glue_stop(void)
{
    glue_cleanup();
}

enum sm8150_usb_glue_status sm8150_usb_glue_poll(void)
{
    enum sm8150_usb_xfer_status xfer_status;
    enum raphael_kernel_log_status log_status;

    if (!glue_state.started) {
        return SM8150_USB_GLUE_ERR_NOT_STARTED;
    }
    xfer_status = sm8150_usb_xfer_poll(&glue_state.xfer);
    if (xfer_status != SM8150_USB_XFER_OK) {
        return map_xfer_status(xfer_status);
    }
    if (sm8150_usb_xfer_ecm_ready(&glue_state.xfer)) {
        log_status = raphael_kernel_log_flush();
        if (log_status != RAPHAEL_KERNEL_LOG_OK &&
            log_status != RAPHAEL_KERNEL_LOG_ERR_SINK) {
            return SM8150_USB_GLUE_ERR_LOG;
        }
    }
    return SM8150_USB_GLUE_OK;
}

bool sm8150_usb_glue_started(void)
{
    return glue_state.started;
}

bool sm8150_usb_glue_ecm_ready(void)
{
    return glue_state.started &&
           sm8150_usb_xfer_ecm_ready(&glue_state.xfer);
}

const struct sm8150_usb_xfer_stats *sm8150_usb_glue_stats(void)
{
    if (!glue_state.started) {
        return NULL;
    }
    return &glue_state.xfer.stats;
}

const struct sm8150_usb_xfer_state *sm8150_usb_glue_xfer(void)
{
    if (!glue_state.started) {
        return NULL;
    }
    return &glue_state.xfer;
}

uint32_t sm8150_usb_glue_log_emitted(void)
{
    return glue_state.log_emitted;
}

enum sm8150_usb_xfer_status sm8150_usb_glue_set_rx_callback(
    sm8150_usb_xfer_rx_fn callback, void *ctx)
{
    if (!glue_state.started) {
        return SM8150_USB_XFER_ERR_NOT_INITIALIZED;
    }
    sm8150_usb_xfer_set_rx_callback(&glue_state.xfer, callback, ctx);
    return SM8150_USB_XFER_OK;
}

enum sm8150_usb_xfer_status sm8150_usb_glue_tx_ecm(
    const uint8_t *frame, size_t frame_len)
{
    if (!glue_state.started) {
        return SM8150_USB_XFER_ERR_NOT_INITIALIZED;
    }
    return sm8150_usb_xfer_tx_ecm(&glue_state.xfer, frame, frame_len);
}
