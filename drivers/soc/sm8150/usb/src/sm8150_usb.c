/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal SM8150/raphael USB DWC3 device, CDC-ECM gadget and kernel log UDP
 * transport core (T-M1-14).
 *
 * All hardware values/encodings are cited in include/sm8150_usb.h and
 * README.md from boards/raphael/board.toml [usb] and the pinned mainline
 * Linux commit adc218676eef25575469234709c2d87185ca223a. Portable C11 only:
 * no libc, no allocation, no locks/IOKit, no embedded local MAC or keys.
 */
#include "sm8150_usb.h"
#include "sm8150_clock_rpmh.h"

__attribute__((used)) const char raphael_sm8150_usb_marker[] =
    "raphael-ios18-sm8150-usb-module";

struct sm8150_usb_runtime {
    bool backend_bound;
    bool initialized;
    struct sm8150_usb_backend backend;
};

static struct sm8150_usb_runtime usb_runtime;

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

static bool range_fits_u32(uint32_t base, uint32_t size)
{
    return base != 0u && size != 0u &&
           (uint64_t)base + (uint64_t)size - 1u <= UINT32_MAX;
}

static bool mac_is_valid_unicast(const uint8_t mac[6])
{
    bool all_zero = true;
    size_t index;

    if (mac == NULL) {
        return false;
    }
    if ((mac[0] & 0x01u) != 0u) {
        return false;
    }
    for (index = 0u; index < 6u; index++) {
        if (mac[index] != 0u) {
            all_zero = false;
        }
    }
    return !all_zero;
}

static void copy_bytes(uint8_t *dst, const uint8_t *src, size_t count)
{
    size_t index;

    for (index = 0u; index < count; index++) {
        dst[index] = src[index];
    }
}

static void zero_bytes(uint8_t *dst, size_t count)
{
    size_t index;

    for (index = 0u; index < count; index++) {
        dst[index] = 0u;
    }
}

static void put_le16(uint8_t *dst, uint16_t value)
{
    dst[0] = (uint8_t)(value & 0xffu);
    dst[1] = (uint8_t)((value >> 8) & 0xffu);
}

static void put_le32(uint8_t *dst, uint32_t value)
{
    dst[0] = (uint8_t)(value & 0xffu);
    dst[1] = (uint8_t)((value >> 8) & 0xffu);
    dst[2] = (uint8_t)((value >> 16) & 0xffu);
    dst[3] = (uint8_t)((value >> 24) & 0xffu);
}

static void put_be16(uint8_t *dst, uint16_t value)
{
    dst[0] = (uint8_t)((value >> 8) & 0xffu);
    dst[1] = (uint8_t)(value & 0xffu);
}

static void put_be32(uint8_t *dst, uint32_t value)
{
    dst[0] = (uint8_t)((value >> 24) & 0xffu);
    dst[1] = (uint8_t)((value >> 16) & 0xffu);
    dst[2] = (uint8_t)((value >> 8) & 0xffu);
    dst[3] = (uint8_t)(value & 0xffu);
}

static uint16_t get_be16(const uint8_t *src)
{
    return (uint16_t)(((uint16_t)src[0] << 8) | (uint16_t)src[1]);
}

static uint32_t get_be32(const uint8_t *src)
{
    return ((uint32_t)src[0] << 24) | ((uint32_t)src[1] << 16) |
           ((uint32_t)src[2] << 8) | (uint32_t)src[3];
}

static const struct sm8150_usb_config board_config = {
    .controller = SM8150_USB_CONTROLLER,
    .dwc3_compatible = SM8150_USB_DWC3_COMPATIBLE,
    .mode = SM8150_USB_MODE,
    .max_speed = SM8150_USB_MAX_SPEED,
    .gadget = SM8150_USB_GADGET,
    .reset_name = SM8150_USB_RESET_NAME,
    .hs_phy = SM8150_USB_HS_PHY,
    .hs_phy_compatible = SM8150_USB_HS_PHY_COMPATIBLE,
    .hs_phy_clock = SM8150_USB_HS_PHY_CLOCK,
    .hs_phy_reset_name = SM8150_USB_HS_PHY_RESET_NAME,
    .host_address = SM8150_USB_HOST_ADDRESS,
    .device_address = SM8150_USB_DEVICE_ADDRESS,
    .dwc3_base = SM8150_USB_DWC3_BASE,
    .dwc3_size = SM8150_USB_DWC3_SIZE,
    .wrapper_base = SM8150_USB_WRAPPER_BASE,
    .wrapper_size = SM8150_USB_WRAPPER_SIZE,
    .hs_phy_base = SM8150_USB_HS_PHY_BASE,
    .hs_phy_size = SM8150_USB_HS_PHY_SIZE,
    .assigned_mock_utmi_hz = SM8150_USB_ASSIGNED_MOCK_UTMI_HZ,
    .assigned_master_hz = SM8150_USB_ASSIGNED_MASTER_HZ,
    .log_udp_port = (uint16_t)SM8150_USB_LOG_UDP_PORT,
    .dis_u2_susphy_quirk = SM8150_USB_DIS_U2_SUSPHY_QUIRK != 0u,
    .dis_enblslpm_quirk = SM8150_USB_DIS_ENBLSLPM_QUIRK != 0u,
};

static const struct sm8150_usb_phy_config phy_config = {
    .base = SM8150_USB_HS_PHY_BASE,
    .size = SM8150_USB_HS_PHY_SIZE,
    .compatible = SM8150_USB_HS_PHY_COMPATIBLE,
    .reset_name = SM8150_USB_HS_PHY_RESET_NAME,
    .clock_name = SM8150_USB_HS_PHY_CLOCK,
    .overrides = {
        { .offset = SM8150_USB_HS_PHY_OVERRIDE_0_OFFSET,
          .value = SM8150_USB_HS_PHY_OVERRIDE_0_VALUE },
        { .offset = SM8150_USB_HS_PHY_OVERRIDE_1_OFFSET,
          .value = SM8150_USB_HS_PHY_OVERRIDE_1_VALUE },
    },
    .override_count = SM8150_USB_HS_PHY_OVERRIDE_COUNT,
};

const struct sm8150_usb_config *sm8150_usb_board_config(void)
{
    return &board_config;
}

const struct sm8150_usb_phy_config *sm8150_usb_phy_config(void)
{
    return &phy_config;
}

enum sm8150_usb_status sm8150_usb_validate_config(
    const struct sm8150_usb_config *config)
{
    if (config == NULL) {
        return SM8150_USB_ERR_INVALID_ARGUMENT;
    }
    if (!strings_equal(config->controller, SM8150_USB_CONTROLLER) ||
        !strings_equal(config->dwc3_compatible, SM8150_USB_DWC3_COMPATIBLE) ||
        !strings_equal(config->mode, SM8150_USB_MODE) ||
        !strings_equal(config->max_speed, SM8150_USB_MAX_SPEED) ||
        !strings_equal(config->gadget, SM8150_USB_GADGET) ||
        !strings_equal(config->reset_name, SM8150_USB_RESET_NAME) ||
        !strings_equal(config->hs_phy, SM8150_USB_HS_PHY) ||
        !strings_equal(config->hs_phy_compatible,
                       SM8150_USB_HS_PHY_COMPATIBLE) ||
        !strings_equal(config->hs_phy_clock, SM8150_USB_HS_PHY_CLOCK) ||
        !strings_equal(config->hs_phy_reset_name,
                       SM8150_USB_HS_PHY_RESET_NAME) ||
        !strings_equal(config->host_address, SM8150_USB_HOST_ADDRESS) ||
        !strings_equal(config->device_address, SM8150_USB_DEVICE_ADDRESS)) {
        return SM8150_USB_ERR_INVALID_CONFIG;
    }
    if (config->dwc3_base != SM8150_USB_DWC3_BASE ||
        config->dwc3_size != SM8150_USB_DWC3_SIZE ||
        config->wrapper_base != SM8150_USB_WRAPPER_BASE ||
        config->wrapper_size != SM8150_USB_WRAPPER_SIZE ||
        config->hs_phy_base != SM8150_USB_HS_PHY_BASE ||
        config->hs_phy_size != SM8150_USB_HS_PHY_SIZE) {
        return SM8150_USB_ERR_INVALID_CONFIG;
    }
    if (!range_fits_u32(config->dwc3_base, config->dwc3_size) ||
        !range_fits_u32(config->wrapper_base, config->wrapper_size) ||
        !range_fits_u32(config->hs_phy_base, config->hs_phy_size)) {
        return SM8150_USB_ERR_INVALID_CONFIG;
    }
    if (config->assigned_mock_utmi_hz != SM8150_USB_ASSIGNED_MOCK_UTMI_HZ ||
        config->assigned_master_hz != SM8150_USB_ASSIGNED_MASTER_HZ ||
        config->log_udp_port != (uint16_t)SM8150_USB_LOG_UDP_PORT) {
        return SM8150_USB_ERR_INVALID_CONFIG;
    }
    if (config->dis_u2_susphy_quirk !=
            (SM8150_USB_DIS_U2_SUSPHY_QUIRK != 0u) ||
        config->dis_enblslpm_quirk !=
            (SM8150_USB_DIS_ENBLSLPM_QUIRK != 0u)) {
        return SM8150_USB_ERR_INVALID_CONFIG;
    }
    return SM8150_USB_OK;
}

static enum sm8150_usb_status usb_mmio_read(uint32_t offset, uint32_t *value)
{
    int rc;

    if (value == NULL) {
        return SM8150_USB_ERR_INVALID_ARGUMENT;
    }
    if (!usb_runtime.backend_bound ||
        usb_runtime.backend.mmio_read32 == NULL) {
        return SM8150_USB_ERR_NOT_INITIALIZED;
    }
    rc = usb_runtime.backend.mmio_read32(
        usb_runtime.backend.ctx, SM8150_USB_DWC3_BASE + offset, value);
    return rc == 0 ? SM8150_USB_OK : SM8150_USB_ERR_MMIO;
}

static enum sm8150_usb_status usb_mmio_write(uint32_t offset, uint32_t value)
{
    int rc;

    if (!usb_runtime.backend_bound ||
        usb_runtime.backend.mmio_write32 == NULL) {
        return SM8150_USB_ERR_NOT_INITIALIZED;
    }
    rc = usb_runtime.backend.mmio_write32(
        usb_runtime.backend.ctx, SM8150_USB_DWC3_BASE + offset, value);
    return rc == 0 ? SM8150_USB_OK : SM8150_USB_ERR_MMIO;
}

static enum sm8150_usb_status usb_delay(uint32_t microseconds)
{
    int rc;

    if (!usb_runtime.backend_bound ||
        usb_runtime.backend.delay_us == NULL) {
        return SM8150_USB_ERR_NOT_INITIALIZED;
    }
    rc = usb_runtime.backend.delay_us(usb_runtime.backend.ctx, microseconds);
    return rc == 0 ? SM8150_USB_OK : SM8150_USB_ERR_DELAY;
}

static enum sm8150_usb_status usb_ep_command(uint8_t physical_ep,
                                             uint32_t command,
                                             uint32_t param0,
                                             uint32_t param1,
                                             uint32_t param2)
{
    uint32_t base = SM8150_USB_DWC3_DEP_BASE(physical_ep);
    uint32_t value = 0u;
    uint32_t poll;
    enum sm8150_usb_status status;

    status = usb_mmio_write(base + SM8150_USB_DWC3_DEPCMDPAR2, param2);
    if (status != SM8150_USB_OK) {
        return status;
    }
    status = usb_mmio_write(base + SM8150_USB_DWC3_DEPCMDPAR1, param1);
    if (status != SM8150_USB_OK) {
        return status;
    }
    status = usb_mmio_write(base + SM8150_USB_DWC3_DEPCMDPAR0, param0);
    if (status != SM8150_USB_OK) {
        return status;
    }
    status = usb_mmio_write(base + SM8150_USB_DWC3_DEPCMD,
                            (command & 0xffffu) |
                                SM8150_USB_DWC3_DEPCMD_CMDACT);
    if (status != SM8150_USB_OK) {
        return status;
    }
    for (poll = 0u; poll < SM8150_USB_DWC3_EP_CMD_POLL_COUNT; poll++) {
        status = usb_mmio_read(base + SM8150_USB_DWC3_DEPCMD, &value);
        if (status != SM8150_USB_OK) {
            return status;
        }
        if ((value & SM8150_USB_DWC3_DEPCMD_CMDACT) == 0u) {
            if (((value >> SM8150_USB_DWC3_DEPCMD_STATUS_SHIFT) &
                 SM8150_USB_DWC3_DEPCMD_STATUS_MASK) != 0u) {
                return SM8150_USB_ERR_ENDPOINT;
            }
            return SM8150_USB_OK;
        }
    }
    return SM8150_USB_ERR_TIMEOUT;
}

static enum sm8150_usb_status dwc3_ep_enable_internal(uint8_t physical_ep,
                                                      uint8_t ep_type,
                                                      uint16_t max_packet_size,
                                                      uint8_t b_interval)
{
    uint32_t param0 = 0u;
    uint32_t param1 = 0u;
    uint32_t dalepena = 0u;
    enum sm8150_usb_status status;

    if (physical_ep >= SM8150_USB_DWC3_ENDPOINTS_NUM ||
        ep_type > 3u || max_packet_size == 0u ||
        max_packet_size > SM8150_USB_DWC3_DEPCFG_MAX_PACKET_SIZE_MASK) {
        return SM8150_USB_ERR_INVALID_ARGUMENT;
    }
    if (physical_ep <= 1u) {
        if (ep_type != 0u) {
            return SM8150_USB_ERR_INVALID_ARGUMENT;
        }
    } else if (ep_type == 0u) {
        return SM8150_USB_ERR_INVALID_ARGUMENT;
    }
    if (ep_type == 3u && b_interval == 0u) {
        return SM8150_USB_ERR_INVALID_ARGUMENT;
    }

    param0 = ((uint32_t)(ep_type & SM8150_USB_DWC3_DEPCFG_EP_TYPE_MASK)
              << SM8150_USB_DWC3_DEPCFG_EP_TYPE_SHIFT) |
             ((uint32_t)max_packet_size
              << SM8150_USB_DWC3_DEPCFG_MAX_PACKET_SIZE_SHIFT) |
             SM8150_USB_DWC3_DEPCFG_ACTION_INIT;
    if ((physical_ep & 1u) != 0u) {
        param0 |= ((uint32_t)(physical_ep >> 1) &
                   SM8150_USB_DWC3_DEPCFG_FIFO_NUMBER_MASK)
                  << SM8150_USB_DWC3_DEPCFG_FIFO_NUMBER_SHIFT;
    }
    if (ep_type == 0u) {
        param1 |= SM8150_USB_DWC3_DEPCFG_XFER_COMPLETE_EN;
    }
    if (physical_ep <= 1u) {
        param1 |= SM8150_USB_DWC3_DEPCFG_XFER_NOT_READY_EN;
    }
    if (ep_type != 0u) {
        param1 |= SM8150_USB_DWC3_DEPCFG_XFER_IN_PROGRESS_EN;
    }
    param1 |= ((uint32_t)physical_ep &
               SM8150_USB_DWC3_DEPCFG_EP_NUMBER_MASK)
              << SM8150_USB_DWC3_DEPCFG_EP_NUMBER_SHIFT;
    if (b_interval != 0u) {
        uint32_t interval_m1 = (uint32_t)b_interval - 1u;

        if (interval_m1 > SM8150_USB_DWC3_BINTERVAL_M1_MAX) {
            interval_m1 = SM8150_USB_DWC3_BINTERVAL_M1_MAX;
        }
        param1 |= (interval_m1 &
                   SM8150_USB_DWC3_DEPCFG_BINTERVAL_M1_MASK)
                  << SM8150_USB_DWC3_DEPCFG_BINTERVAL_M1_SHIFT;
    }
    status = usb_ep_command(physical_ep,
                            SM8150_USB_DWC3_DEPCMD_SETEPCONFIG, param0,
                            param1, 0u);
    if (status != SM8150_USB_OK) {
        return status;
    }
    status = usb_ep_command(
        physical_ep, SM8150_USB_DWC3_DEPCMD_SETTRANSFRESOURCE,
        SM8150_USB_DWC3_DEPXFERCFG_NUM_XFER_RES(1u), 0u, 0u);
    if (status != SM8150_USB_OK) {
        return status;
    }
    status = usb_mmio_read(SM8150_USB_DWC3_DALEPENA, &dalepena);
    if (status != SM8150_USB_OK) {
        return status;
    }
    dalepena |= 1u << physical_ep;
    return usb_mmio_write(SM8150_USB_DWC3_DALEPENA, dalepena);
}

enum sm8150_usb_status sm8150_usb_dwc3_ep_enable(
    uint8_t physical_ep, uint8_t ep_type, uint16_t max_packet_size,
    uint8_t b_interval)
{
    if (!usb_runtime.initialized) {
        return SM8150_USB_ERR_NOT_INITIALIZED;
    }
    return dwc3_ep_enable_internal(physical_ep, ep_type, max_packet_size,
                                   b_interval);
}

enum sm8150_usb_status sm8150_usb_prepare_clocks(void)
{
    static const enum sm8150_clock_id usb_clock_sequence[] = {
        SM8150_CLOCK_GCC_CFG_NOC_USB3_PRIM_AXI,
        SM8150_CLOCK_GCC_USB30_PRIM_MASTER,
        SM8150_CLOCK_GCC_AGGRE_USB3_PRIM_AXI,
        SM8150_CLOCK_GCC_USB30_PRIM_SLEEP,
        SM8150_CLOCK_GCC_USB30_PRIM_MOCK_UTMI,
        SM8150_CLOCK_GCC_USB3_SEC_CLKREF,
    };
    size_t index;
    enum sm8150_clock_rpmh_status status;

    status = sm8150_clock_set_rate(SM8150_CLOCK_GCC_USB30_PRIM_MOCK_UTMI,
                                   SM8150_USB_ASSIGNED_MOCK_UTMI_HZ);
    if (status != SM8150_CLOCK_RPMH_OK) {
        return SM8150_USB_ERR_CLOCK;
    }
    status = sm8150_clock_set_rate(SM8150_CLOCK_GCC_USB30_PRIM_MASTER,
                                   SM8150_USB_ASSIGNED_MASTER_HZ);
    if (status != SM8150_CLOCK_RPMH_OK) {
        return SM8150_USB_ERR_CLOCK;
    }
    for (index = 0u;
         index < sizeof(usb_clock_sequence) / sizeof(usb_clock_sequence[0]);
         index++) {
        status = sm8150_clock_enable(usb_clock_sequence[index]);
        if (status != SM8150_CLOCK_RPMH_OK) {
            return SM8150_USB_ERR_CLOCK;
        }
    }
    return SM8150_USB_OK;
}

void sm8150_usb_deinit(void)
{
    zero_bytes((uint8_t *)&usb_runtime, sizeof(usb_runtime));
}

static enum sm8150_usb_status usb_init_fail(enum sm8150_usb_status status)
{
    sm8150_usb_deinit();
    return status;
}

enum sm8150_usb_status sm8150_usb_init(
    const struct sm8150_usb_backend *backend)
{
    enum sm8150_usb_status status;
    uint32_t value = 0u;
    uint32_t dma_low;
    uint32_t dma_high;
    uint32_t poll;

    if (backend == NULL) {
        return SM8150_USB_ERR_INVALID_ARGUMENT;
    }
    sm8150_usb_deinit();
    if (sm8150_usb_validate_config(&board_config) != SM8150_USB_OK) {
        return SM8150_USB_ERR_INVALID_CONFIG;
    }
    if (backend->mmio_read32 == NULL || backend->mmio_write32 == NULL ||
        backend->delay_us == NULL || backend->reset_controller == NULL ||
        backend->phy_init == NULL || backend->event_buffer_dma == 0u) {
        return SM8150_USB_ERR_INVALID_ARGUMENT;
    }
    usb_runtime.backend = *backend;
    usb_runtime.backend_bound = true;

    if (backend->reset_controller(backend->ctx, SM8150_USB_RESET_NAME) != 0) {
        return usb_init_fail(SM8150_USB_ERR_RESET);
    }
    status = sm8150_usb_prepare_clocks();
    if (status != SM8150_USB_OK) {
        return usb_init_fail(SM8150_USB_ERR_CLOCK);
    }
    if (backend->phy_init(backend->ctx, &phy_config) != 0) {
        return usb_init_fail(SM8150_USB_ERR_PHY);
    }

    status = usb_mmio_read(SM8150_USB_DWC3_GSNPSID, &value);
    if (status != SM8150_USB_OK) {
        return usb_init_fail(status);
    }
    value >>= SM8150_USB_DWC3_IP_ID_SHIFT;
    if (value != SM8150_USB_DWC3_IP_DWC3 &&
        value != SM8150_USB_DWC3_IP_DWC31 &&
        value != SM8150_USB_DWC3_IP_DWC32) {
        return usb_init_fail(SM8150_USB_ERR_UNSUPPORTED);
    }

    status = usb_mmio_read(SM8150_USB_DWC3_GHWPARAMS0, &value);
    if (status != SM8150_USB_OK) {
        return usb_init_fail(status);
    }
    value &= SM8150_USB_DWC3_MODE_MASK;
    if (value == SM8150_USB_DWC3_MODE_HOST || value > SM8150_USB_DWC3_MODE_DRD) {
        return usb_init_fail(SM8150_USB_ERR_UNSUPPORTED);
    }

    status = usb_mmio_read(SM8150_USB_DWC3_GCTL, &value);
    if (status != SM8150_USB_OK) {
        return usb_init_fail(status);
    }
    value &= ~(SM8150_USB_DWC3_GCTL_PRTCAP_DIR_MASK
               << SM8150_USB_DWC3_GCTL_PRTCAP_DIR_SHIFT);
    value |= SM8150_USB_DWC3_GCTL_PRTCAP_DEVICE
             << SM8150_USB_DWC3_GCTL_PRTCAP_DIR_SHIFT;
    status = usb_mmio_write(SM8150_USB_DWC3_GCTL, value);
    if (status != SM8150_USB_OK) {
        return usb_init_fail(status);
    }

    status = usb_mmio_read(SM8150_USB_DWC3_GUSB2PHYCFG(0u), &value);
    if (status != SM8150_USB_OK) {
        return usb_init_fail(status);
    }
    value &= ~SM8150_USB_DWC3_GUSB2PHYCFG_SUSPHY;
    if (board_config.dis_enblslpm_quirk) {
        value &= ~SM8150_USB_DWC3_GUSB2PHYCFG_ENBLSLPM;
    } else {
        value |= SM8150_USB_DWC3_GUSB2PHYCFG_ENBLSLPM;
    }
    status = usb_mmio_write(SM8150_USB_DWC3_GUSB2PHYCFG(0u), value);
    if (status != SM8150_USB_OK) {
        return usb_init_fail(status);
    }

    status = usb_mmio_read(SM8150_USB_DWC3_DCTL, &value);
    if (status != SM8150_USB_OK) {
        return usb_init_fail(status);
    }
    value |= SM8150_USB_DWC3_DCTL_CSFTRST;
    value &= ~SM8150_USB_DWC3_DCTL_RUN_STOP;
    status = usb_mmio_write(SM8150_USB_DWC3_DCTL, value);
    if (status != SM8150_USB_OK) {
        return usb_init_fail(status);
    }
    for (poll = 0u; poll < SM8150_USB_DWC3_SOFT_RESET_POLL_COUNT; poll++) {
        status = usb_mmio_read(SM8150_USB_DWC3_DCTL, &value);
        if (status != SM8150_USB_OK) {
            return usb_init_fail(status);
        }
        if ((value & SM8150_USB_DWC3_DCTL_CSFTRST) == 0u) {
            break;
        }
        status = usb_delay(SM8150_USB_DWC3_SOFT_RESET_DELAY_US);
        if (status != SM8150_USB_OK) {
            return usb_init_fail(status);
        }
    }
    if (poll == SM8150_USB_DWC3_SOFT_RESET_POLL_COUNT) {
        return usb_init_fail(SM8150_USB_ERR_TIMEOUT);
    }

    status = usb_mmio_read(SM8150_USB_DWC3_DCFG, &value);
    if (status != SM8150_USB_OK) {
        return usb_init_fail(status);
    }
    value &= ~SM8150_USB_DWC3_DCFG_SPEED_MASK;
    value |= SM8150_USB_DWC3_DCFG_HIGHSPEED;
    status = usb_mmio_write(SM8150_USB_DWC3_DCFG, value);
    if (status != SM8150_USB_OK) {
        return usb_init_fail(status);
    }

    dma_low = (uint32_t)(usb_runtime.backend.event_buffer_dma & 0xffffffffu);
    dma_high = (uint32_t)(usb_runtime.backend.event_buffer_dma >> 32);
    status = usb_mmio_write(
        SM8150_USB_DWC3_GEVNTADRLO(SM8150_USB_DWC3_EVENT_BUFFER_INDEX),
        dma_low);
    if (status != SM8150_USB_OK) {
        return usb_init_fail(status);
    }
    status = usb_mmio_write(
        SM8150_USB_DWC3_GEVNTADRHI(SM8150_USB_DWC3_EVENT_BUFFER_INDEX),
        dma_high);
    if (status != SM8150_USB_OK) {
        return usb_init_fail(status);
    }
    status = usb_mmio_write(
        SM8150_USB_DWC3_GEVNTSIZ(SM8150_USB_DWC3_EVENT_BUFFER_INDEX),
        SM8150_USB_DWC3_EVENT_BUFFER_SIZE &
            SM8150_USB_DWC3_GEVNTSIZ_SIZE_MASK);
    if (status != SM8150_USB_OK) {
        return usb_init_fail(status);
    }
    status = usb_mmio_read(
        SM8150_USB_DWC3_GEVNTCOUNT(SM8150_USB_DWC3_EVENT_BUFFER_INDEX),
        &value);
    if (status != SM8150_USB_OK) {
        return usb_init_fail(status);
    }
    status = usb_mmio_write(
        SM8150_USB_DWC3_GEVNTCOUNT(SM8150_USB_DWC3_EVENT_BUFFER_INDEX),
        value);
    if (status != SM8150_USB_OK) {
        return usb_init_fail(status);
    }

    status = usb_ep_command(0u, SM8150_USB_DWC3_DEPCMD_DEPSTARTCFG, 0u, 0u,
                            0u);
    if (status != SM8150_USB_OK) {
        return usb_init_fail(status);
    }
    status = dwc3_ep_enable_internal(
        0u, 0u, SM8150_USB_DWC3_EP0_MAX_PACKET_HS, 0u);
    if (status != SM8150_USB_OK) {
        return usb_init_fail(status);
    }
    status = dwc3_ep_enable_internal(
        1u, 0u, SM8150_USB_DWC3_EP0_MAX_PACKET_HS, 0u);
    if (status != SM8150_USB_OK) {
        return usb_init_fail(status);
    }

    status = usb_mmio_write(SM8150_USB_DWC3_DEVTEN,
                            SM8150_USB_DWC3_DEVTEN_COMMON_MASK);
    if (status != SM8150_USB_OK) {
        return usb_init_fail(status);
    }
    status = usb_mmio_read(SM8150_USB_DWC3_DCTL, &value);
    if (status != SM8150_USB_OK) {
        return usb_init_fail(status);
    }
    value |= SM8150_USB_DWC3_DCTL_RUN_STOP;
    status = usb_mmio_write(SM8150_USB_DWC3_DCTL, value);
    if (status != SM8150_USB_OK) {
        return usb_init_fail(status);
    }
    for (poll = 0u; poll < SM8150_USB_DWC3_RUN_STOP_POLL_COUNT; poll++) {
        status = usb_delay(SM8150_USB_DWC3_RUN_STOP_DELAY_US);
        if (status != SM8150_USB_OK) {
            return usb_init_fail(status);
        }
        status = usb_mmio_read(SM8150_USB_DWC3_DSTS, &value);
        if (status != SM8150_USB_OK) {
            return usb_init_fail(status);
        }
        if ((value & SM8150_USB_DWC3_DSTS_DEVCTRLHLT) == 0u) {
            break;
        }
    }
    if (poll == SM8150_USB_DWC3_RUN_STOP_POLL_COUNT) {
        return usb_init_fail(SM8150_USB_ERR_TIMEOUT);
    }

    usb_runtime.initialized = true;
    return SM8150_USB_OK;
}

static enum sm8150_usb_status validate_identity(
    const struct sm8150_usb_ecm_identity *identity)
{
    if (identity == NULL) {
        return SM8150_USB_ERR_INVALID_ARGUMENT;
    }
    if (identity->bcd_usb != SM8150_USB_ECM_BCD_USB ||
        identity->i_mac == 0u ||
        (identity->config_attributes & SM8150_USB_ECM_CONFIG_ATT_ONE) == 0u) {
        return SM8150_USB_ERR_INVALID_CONFIG;
    }
    if (!mac_is_valid_unicast(identity->mac)) {
        return SM8150_USB_ERR_INVALID_CONFIG;
    }
    return SM8150_USB_OK;
}

enum sm8150_usb_status sm8150_usb_ecm_init(
    struct sm8150_usb_ecm_state *state,
    const struct sm8150_usb_ecm_identity *identity)
{
    enum sm8150_usb_status status;

    if (state == NULL) {
        return SM8150_USB_ERR_INVALID_ARGUMENT;
    }
    status = validate_identity(identity);
    if (status != SM8150_USB_OK) {
        return status;
    }
    zero_bytes((uint8_t *)state, sizeof(*state));
    state->identity = *identity;
    state->initialized = true;
    state->packet_filter = SM8150_USB_ECM_DEFAULT_PACKET_FILTER;
    return SM8150_USB_OK;
}

enum sm8150_usb_status sm8150_usb_build_device_descriptor(
    const struct sm8150_usb_ecm_identity *identity, uint8_t *out,
    size_t capacity, size_t *out_len)
{
    enum sm8150_usb_status status;

    status = validate_identity(identity);
    if (status != SM8150_USB_OK) {
        return status;
    }
    if (out == NULL || out_len == NULL) {
        return SM8150_USB_ERR_INVALID_ARGUMENT;
    }
    if (capacity < SM8150_USB_ECM_DEVICE_DESC_SIZE) {
        return SM8150_USB_ERR_BUFFER_TOO_SMALL;
    }
    out[0] = 18u;
    out[1] = 0x01u;
    put_le16(out + 2u, identity->bcd_usb);
    out[4] = 0x00u;
    out[5] = 0x00u;
    out[6] = 0x00u;
    out[7] = (uint8_t)SM8150_USB_DWC3_EP0_MAX_PACKET_HS;
    put_le16(out + 8u, identity->id_vendor);
    put_le16(out + 10u, identity->id_product);
    put_le16(out + 12u, identity->bcd_device);
    out[14] = identity->i_manufacturer;
    out[15] = identity->i_product;
    out[16] = identity->i_serial;
    out[17] = SM8150_USB_ECM_CONFIGURATION_VALUE;
    *out_len = SM8150_USB_ECM_DEVICE_DESC_SIZE;
    return SM8150_USB_OK;
}

enum sm8150_usb_status sm8150_usb_build_config_descriptor(
    const struct sm8150_usb_ecm_identity *identity, uint8_t *out,
    size_t capacity, size_t *out_len)
{
    size_t offset = 0u;
    enum sm8150_usb_status status;

    status = validate_identity(identity);
    if (status != SM8150_USB_OK) {
        return status;
    }
    if (out == NULL || out_len == NULL) {
        return SM8150_USB_ERR_INVALID_ARGUMENT;
    }
    if (capacity < SM8150_USB_ECM_CONFIG_DESC_SIZE) {
        return SM8150_USB_ERR_BUFFER_TOO_SMALL;
    }

    /* Configuration descriptor (ch9.h:350-368). */
    out[offset++] = 9u;
    out[offset++] = 0x02u;
    put_le16(out + offset, SM8150_USB_ECM_CONFIG_DESC_SIZE);
    offset += 2u;
    out[offset++] = SM8150_USB_ECM_INTERFACE_COUNT;
    out[offset++] = SM8150_USB_ECM_CONFIGURATION_VALUE;
    out[offset++] = identity->i_configuration;
    out[offset++] = identity->config_attributes;
    out[offset++] = identity->config_max_power;

    /* Interface association: CDC ECM control + data (f_ecm.c:89-100). */
    out[offset++] = 8u;
    out[offset++] = SM8150_USB_ECM_DT_INTERFACE_ASSOCIATION;
    out[offset++] = SM8150_USB_ECM_CONTROL_INTERFACE;
    out[offset++] = 2u;
    out[offset++] = SM8150_USB_ECM_CLASS_COMM;
    out[offset++] = SM8150_USB_ECM_SUBCLASS_ETHERNET;
    out[offset++] = SM8150_USB_ECM_PROTO_NONE;
    out[offset++] = identity->i_interface;

    /* CDC communication control interface (f_ecm.c:103-114). */
    out[offset++] = 9u;
    out[offset++] = 0x04u;
    out[offset++] = SM8150_USB_ECM_CONTROL_INTERFACE;
    out[offset++] = SM8150_USB_ECM_CONTROL_ALT;
    out[offset++] = 1u;
    out[offset++] = SM8150_USB_ECM_CLASS_COMM;
    out[offset++] = SM8150_USB_ECM_SUBCLASS_ETHERNET;
    out[offset++] = SM8150_USB_ECM_PROTO_NONE;
    out[offset++] = identity->i_interface;

    /* CDC header functional descriptor (f_ecm.c:116-122, cdc.h:62-69). */
    out[offset++] = 5u;
    out[offset++] = SM8150_USB_ECM_DT_CS_INTERFACE;
    out[offset++] = SM8150_USB_ECM_CDC_HEADER_TYPE;
    put_le16(out + offset, SM8150_USB_ECM_BCD_CDC);
    offset += 2u;

    /* CDC union functional descriptor (f_ecm.c:124-130, cdc.h:100-109). */
    out[offset++] = 5u;
    out[offset++] = SM8150_USB_ECM_DT_CS_INTERFACE;
    out[offset++] = SM8150_USB_ECM_CDC_UNION_TYPE;
    out[offset++] = SM8150_USB_ECM_CONTROL_INTERFACE;
    out[offset++] = SM8150_USB_ECM_DATA_INTERFACE;

    /* CDC Ethernet networking functional descriptor (f_ecm.c:132-143). */
    out[offset++] = 13u;
    out[offset++] = SM8150_USB_ECM_DT_CS_INTERFACE;
    out[offset++] = SM8150_USB_ECM_CDC_ETHERNET_TYPE;
    out[offset++] = identity->i_mac;
    put_le32(out + offset, 0u);
    offset += 4u;
    put_le16(out + offset, SM8150_USB_ECM_ETH_MAX_SEGMENT);
    offset += 2u;
    put_le16(out + offset, 0u);
    offset += 2u;
    out[offset++] = 0u;

    /* High-speed interrupt notification endpoint (f_ecm.c:83-84,224-232). */
    out[offset++] = 7u;
    out[offset++] = 0x05u;
    out[offset++] = SM8150_USB_ECM_NOTIFY_EP_ADDR;
    out[offset++] = 0x03u;
    put_le16(out + offset, SM8150_USB_ECM_NOTIFY_MAX_PACKET);
    offset += 2u;
    out[offset++] = SM8150_USB_ECM_NOTIFY_HS_INTERVAL;

    /* Data interface altsetting 0 (no endpoints) (f_ecm.c:147-158). */
    out[offset++] = 9u;
    out[offset++] = 0x04u;
    out[offset++] = SM8150_USB_ECM_DATA_INTERFACE;
    out[offset++] = SM8150_USB_ECM_DATA_ALT_NOP;
    out[offset++] = 0u;
    out[offset++] = SM8150_USB_ECM_CLASS_CDC_DATA;
    out[offset++] = 0u;
    out[offset++] = 0u;
    out[offset++] = 0u;

    /* Data interface altsetting 1 (two bulk endpoints) (f_ecm.c:162-173). */
    out[offset++] = 9u;
    out[offset++] = 0x04u;
    out[offset++] = SM8150_USB_ECM_DATA_INTERFACE;
    out[offset++] = SM8150_USB_ECM_DATA_ALT_ACTIVE;
    out[offset++] = 2u;
    out[offset++] = SM8150_USB_ECM_CLASS_CDC_DATA;
    out[offset++] = 0u;
    out[offset++] = 0u;
    out[offset++] = identity->i_interface;

    /* Bulk IN endpoint 0x82 (512 bytes, high-speed) (f_ecm.c:234-241). */
    out[offset++] = 7u;
    out[offset++] = 0x05u;
    out[offset++] = SM8150_USB_ECM_BULK_IN_EP_ADDR;
    out[offset++] = 0x02u;
    put_le16(out + offset, SM8150_USB_ECM_HS_BULK_MAX_PACKET);
    offset += 2u;
    out[offset++] = 0u;

    /* Bulk OUT endpoint 0x02 (512 bytes, high-speed) (f_ecm.c:243-250). */
    out[offset++] = 7u;
    out[offset++] = 0x05u;
    out[offset++] = SM8150_USB_ECM_BULK_OUT_EP_ADDR;
    out[offset++] = 0x02u;
    put_le16(out + offset, SM8150_USB_ECM_HS_BULK_MAX_PACKET);
    offset += 2u;
    out[offset++] = 0u;

    if (offset != SM8150_USB_ECM_CONFIG_DESC_SIZE) {
        return SM8150_USB_ERR_INVALID_STATE;
    }
    *out_len = offset;
    return SM8150_USB_OK;
}

enum sm8150_usb_status sm8150_usb_ecm_mac_string_descriptor(
    const struct sm8150_usb_ecm_identity *identity, uint8_t *out,
    size_t capacity, size_t *out_len)
{
    static const char hex_digits[] = "0123456789ABCDEF";
    size_t index;
    size_t offset = 2u;
    enum sm8150_usb_status status;

    status = validate_identity(identity);
    if (status != SM8150_USB_OK) {
        return status;
    }
    if (out == NULL || out_len == NULL) {
        return SM8150_USB_ERR_INVALID_ARGUMENT;
    }
    if (capacity < SM8150_USB_ECM_MAC_STRING_DESC_SIZE) {
        return SM8150_USB_ERR_BUFFER_TOO_SMALL;
    }
    out[0] = (uint8_t)SM8150_USB_ECM_MAC_STRING_DESC_SIZE;
    out[1] = 0x03u;
    for (index = 0u; index < 6u; index++) {
        out[offset++] = (uint8_t)hex_digits[identity->mac[index] >> 4];
        out[offset++] = 0u;
        out[offset++] = (uint8_t)hex_digits[identity->mac[index] & 0x0fu];
        out[offset++] = 0u;
    }
    if (offset != SM8150_USB_ECM_MAC_STRING_DESC_SIZE) {
        return SM8150_USB_ERR_INVALID_STATE;
    }
    *out_len = offset;
    return SM8150_USB_OK;
}

enum sm8150_usb_status sm8150_usb_ecm_set_configuration(
    struct sm8150_usb_ecm_state *state, uint8_t configuration_value)
{
    if (state == NULL) {
        return SM8150_USB_ERR_INVALID_ARGUMENT;
    }
    if (!state->initialized) {
        return SM8150_USB_ERR_NOT_INITIALIZED;
    }
    if (configuration_value == 0u) {
        state->configured = false;
        state->is_open = false;
        state->data_alt = 0u;
        state->notify_stage = 0u;
        state->packet_filter = SM8150_USB_ECM_DEFAULT_PACKET_FILTER;
        return SM8150_USB_OK;
    }
    if (configuration_value != SM8150_USB_ECM_CONFIGURATION_VALUE) {
        return SM8150_USB_ERR_INVALID_ARGUMENT;
    }
    state->configured = true;
    state->is_open = false;
    state->data_alt = 0u;
    state->notify_stage = 0u;
    state->packet_filter = SM8150_USB_ECM_DEFAULT_PACKET_FILTER;
    return SM8150_USB_OK;
}

enum sm8150_usb_status sm8150_usb_ecm_set_interface(
    struct sm8150_usb_ecm_state *state, uint8_t interface, uint8_t alt)
{
    if (state == NULL) {
        return SM8150_USB_ERR_INVALID_ARGUMENT;
    }
    if (!state->initialized) {
        return SM8150_USB_ERR_NOT_INITIALIZED;
    }
    if (!state->configured) {
        return SM8150_USB_ERR_INVALID_STATE;
    }
    if (interface == SM8150_USB_ECM_CONTROL_INTERFACE) {
        if (alt != SM8150_USB_ECM_CONTROL_ALT) {
            return SM8150_USB_ERR_INVALID_ARGUMENT;
        }
        return SM8150_USB_OK;
    }
    if (interface != SM8150_USB_ECM_DATA_INTERFACE ||
        (alt != SM8150_USB_ECM_DATA_ALT_NOP &&
         alt != SM8150_USB_ECM_DATA_ALT_ACTIVE)) {
        return SM8150_USB_ERR_INVALID_ARGUMENT;
    }
    if (alt == SM8150_USB_ECM_DATA_ALT_ACTIVE) {
        state->data_alt = SM8150_USB_ECM_DATA_ALT_ACTIVE;
        state->packet_filter = SM8150_USB_ECM_DEFAULT_PACKET_FILTER;
    } else {
        state->data_alt = SM8150_USB_ECM_DATA_ALT_NOP;
    }
    state->notify_stage = 1u;
    return SM8150_USB_OK;
}

enum sm8150_usb_status sm8150_usb_ecm_get_interface(
    const struct sm8150_usb_ecm_state *state, uint8_t interface, uint8_t *alt)
{
    if (state == NULL || alt == NULL) {
        return SM8150_USB_ERR_INVALID_ARGUMENT;
    }
    if (!state->initialized) {
        return SM8150_USB_ERR_NOT_INITIALIZED;
    }
    if (interface == SM8150_USB_ECM_CONTROL_INTERFACE) {
        *alt = SM8150_USB_ECM_CONTROL_ALT;
        return SM8150_USB_OK;
    }
    if (interface == SM8150_USB_ECM_DATA_INTERFACE) {
        *alt = state->data_alt;
        return SM8150_USB_OK;
    }
    return SM8150_USB_ERR_INVALID_ARGUMENT;
}

enum sm8150_usb_status sm8150_usb_ecm_handle_class_request(
    struct sm8150_usb_ecm_state *state,
    const struct sm8150_usb_ctrlrequest *request, uint8_t *out,
    size_t capacity, size_t *out_len)
{
    (void)out;
    (void)capacity;

    if (state == NULL || request == NULL || out_len == NULL) {
        return SM8150_USB_ERR_INVALID_ARGUMENT;
    }
    if (!state->initialized) {
        return SM8150_USB_ERR_NOT_INITIALIZED;
    }
    if (!state->configured) {
        return SM8150_USB_ERR_INVALID_STATE;
    }
    if (request->bm_request_type !=
            SM8150_USB_ECM_REQ_TYPE_CLASS_INTERFACE_OUT ||
        request->b_request != SM8150_USB_ECM_SET_ETHERNET_PACKET_FILTER ||
        request->w_index != SM8150_USB_ECM_CONTROL_INTERFACE ||
        request->w_length != 0u) {
        return SM8150_USB_ERR_UNSUPPORTED;
    }
    state->packet_filter = request->w_value;
    *out_len = 0u;
    return SM8150_USB_OK;
}

enum sm8150_usb_status sm8150_usb_ecm_queue_notify(
    struct sm8150_usb_ecm_state *state, bool is_open)
{
    if (state == NULL) {
        return SM8150_USB_ERR_INVALID_ARGUMENT;
    }
    if (!state->initialized) {
        return SM8150_USB_ERR_NOT_INITIALIZED;
    }
    state->is_open = is_open;
    state->notify_stage = 1u;
    return SM8150_USB_OK;
}

enum sm8150_usb_status sm8150_usb_ecm_next_notify(
    struct sm8150_usb_ecm_state *state, uint8_t *out, size_t capacity,
    size_t *out_len)
{
    if (state == NULL || out == NULL || out_len == NULL) {
        return SM8150_USB_ERR_INVALID_ARGUMENT;
    }
    if (!state->initialized) {
        return SM8150_USB_ERR_NOT_INITIALIZED;
    }
    if (state->notify_stage == 0u) {
        return SM8150_USB_ERR_NO_DATA;
    }
    if (state->notify_stage == 1u) {
        if (capacity < SM8150_USB_ECM_NOTIFY_CONNECT_SIZE) {
            return SM8150_USB_ERR_BUFFER_TOO_SMALL;
        }
        out[0] = SM8150_USB_ECM_NOTIFY_REQUEST_TYPE;
        out[1] = SM8150_USB_ECM_NOTIFY_NETWORK_CONNECTION;
        put_le16(out + 2u, state->is_open ? 1u : 0u);
        put_le16(out + 4u, SM8150_USB_ECM_CONTROL_INTERFACE);
        put_le16(out + 6u, 0u);
        state->notify_stage = 2u;
        *out_len = SM8150_USB_ECM_NOTIFY_CONNECT_SIZE;
        return SM8150_USB_OK;
    }
    if (state->notify_stage == 2u) {
        if (capacity < SM8150_USB_ECM_NOTIFY_SPEED_SIZE) {
            return SM8150_USB_ERR_BUFFER_TOO_SMALL;
        }
        out[0] = SM8150_USB_ECM_NOTIFY_REQUEST_TYPE;
        out[1] = SM8150_USB_ECM_NOTIFY_SPEED_CHANGE;
        put_le16(out + 2u, 0u);
        put_le16(out + 4u, SM8150_USB_ECM_CONTROL_INTERFACE);
        put_le16(out + 6u, 8u);
        put_le32(out + 8u, SM8150_USB_ECM_HS_BITRATE_BPS);
        put_le32(out + 12u, SM8150_USB_ECM_HS_BITRATE_BPS);
        state->notify_stage = 0u;
        *out_len = SM8150_USB_ECM_NOTIFY_SPEED_SIZE;
        return SM8150_USB_OK;
    }
    return SM8150_USB_ERR_INVALID_STATE;
}

static bool ecm_frame_filtered(const struct sm8150_usb_ecm_state *state,
                               const uint8_t *frame)
{
    bool broadcast = true;
    size_t index;

    if ((state->packet_filter & SM8150_USB_ECM_PACKET_TYPE_PROMISCUOUS) !=
        0u) {
        return false;
    }
    if ((frame[0] & 0x01u) == 0u) {
        /* Linux u_ether ignores USB_CDC_PACKET_TYPE_DIRECTED (u_ether.c:509). */
        return false;
    }
    for (index = 0u; index < 6u; index++) {
        if (frame[index] != 0xffu) {
            broadcast = false;
        }
    }
    if (broadcast) {
        return (state->packet_filter &
                SM8150_USB_ECM_PACKET_TYPE_BROADCAST) == 0u;
    }
    return (state->packet_filter &
            SM8150_USB_ECM_PACKET_TYPE_ALL_MULTICAST) == 0u;
}

enum sm8150_usb_status sm8150_usb_ecm_tx_prepare(
    const struct sm8150_usb_ecm_state *state, const uint8_t *frame,
    size_t frame_len, uint16_t max_packet_size, bool zlp_supported,
    uint8_t *out, size_t capacity, size_t *out_len, bool *needs_zlp)
{
    size_t transfer_len;
    bool add_zlp = false;

    if (state == NULL || out == NULL || out_len == NULL ||
        needs_zlp == NULL || (frame == NULL && frame_len != 0u)) {
        return SM8150_USB_ERR_INVALID_ARGUMENT;
    }
    if (!state->initialized) {
        return SM8150_USB_ERR_NOT_INITIALIZED;
    }
    if (!state->configured ||
        state->data_alt != SM8150_USB_ECM_DATA_ALT_ACTIVE) {
        return SM8150_USB_ERR_INVALID_STATE;
    }
    if (max_packet_size == 0u || max_packet_size > 1024u) {
        return SM8150_USB_ERR_INVALID_ARGUMENT;
    }
    if (frame_len < SM8150_USB_ECM_FRAME_MIN) {
        return SM8150_USB_ERR_FRAME_TOO_SHORT;
    }
    if (frame_len > SM8150_USB_ECM_FRAME_MAX) {
        return SM8150_USB_ERR_FRAME_TOO_LONG;
    }
    if (ecm_frame_filtered(state, frame)) {
        return SM8150_USB_ERR_FILTERED;
    }
    transfer_len = frame_len;
    if ((frame_len % (size_t)max_packet_size) == 0u) {
        if (zlp_supported) {
            add_zlp = true;
        } else {
            transfer_len = frame_len + 1u;
        }
    }
    if (capacity < transfer_len) {
        return SM8150_USB_ERR_BUFFER_TOO_SMALL;
    }
    copy_bytes(out, frame, frame_len);
    if (transfer_len > frame_len) {
        out[frame_len] = 0u;
    }
    *out_len = transfer_len;
    *needs_zlp = add_zlp;
    return SM8150_USB_OK;
}

enum sm8150_usb_status sm8150_usb_ecm_rx_frame(
    const struct sm8150_usb_ecm_state *state, const uint8_t *frame,
    size_t frame_len, uint8_t *out, size_t capacity, size_t *out_len)
{
    if (state == NULL || frame == NULL || out == NULL || out_len == NULL) {
        return SM8150_USB_ERR_INVALID_ARGUMENT;
    }
    if (!state->initialized) {
        return SM8150_USB_ERR_NOT_INITIALIZED;
    }
    if (!state->configured ||
        state->data_alt != SM8150_USB_ECM_DATA_ALT_ACTIVE) {
        return SM8150_USB_ERR_INVALID_STATE;
    }
    if (frame_len < SM8150_USB_ECM_FRAME_MIN) {
        return SM8150_USB_ERR_FRAME_TOO_SHORT;
    }
    if (frame_len > SM8150_USB_ECM_FRAME_MAX) {
        return SM8150_USB_ERR_FRAME_TOO_LONG;
    }
    if (capacity < frame_len) {
        return SM8150_USB_ERR_BUFFER_TOO_SMALL;
    }
    copy_bytes(out, frame, frame_len);
    *out_len = frame_len;
    return SM8150_USB_OK;
}

enum sm8150_usb_status sm8150_usb_log_default_config(
    const uint8_t src_mac[6], const uint8_t dst_mac[6],
    struct sm8150_usb_log_config *out)
{
    if (src_mac == NULL || dst_mac == NULL || out == NULL) {
        return SM8150_USB_ERR_INVALID_ARGUMENT;
    }
    if (!mac_is_valid_unicast(src_mac) || !mac_is_valid_unicast(dst_mac)) {
        return SM8150_USB_ERR_INVALID_CONFIG;
    }
    zero_bytes((uint8_t *)out, sizeof(*out));
    out->src_ipv4 = SM8150_USB_DEVICE_IPV4;
    out->dst_ipv4 = SM8150_USB_HOST_IPV4;
    out->src_port = (uint16_t)SM8150_USB_LOG_UDP_PORT;
    out->dst_port = (uint16_t)SM8150_USB_LOG_UDP_PORT;
    out->ip_id = 0u;
    out->ttl = 64u; /* RFC 791 default TTL */
    copy_bytes(out->src_mac, src_mac, 6u);
    copy_bytes(out->dst_mac, dst_mac, 6u);
    return SM8150_USB_OK;
}

static uint32_t checksum_add(const uint8_t *data, size_t length,
                             uint32_t sum)
{
    size_t index = 0u;

    while (index + 1u < length) {
        sum += ((uint32_t)data[index] << 8) | (uint32_t)data[index + 1u];
        index += 2u;
    }
    if (index < length) {
        sum += (uint32_t)data[index] << 8;
    }
    return sum;
}

static uint16_t checksum_finish(uint32_t sum)
{
    while ((sum >> 16) != 0u) {
        sum = (sum & 0xffffu) + (sum >> 16);
    }
    return (uint16_t)(~sum & 0xffffu);
}

static enum sm8150_usb_status validate_log_config(
    const struct sm8150_usb_log_config *config)
{
    if (config == NULL) {
        return SM8150_USB_ERR_INVALID_ARGUMENT;
    }
    if (config->src_ipv4 == 0u || config->dst_ipv4 == 0u ||
        config->src_ipv4 == config->dst_ipv4 || config->src_port == 0u ||
        config->dst_port == 0u || config->ttl == 0u ||
        !mac_is_valid_unicast(config->src_mac) ||
        !mac_is_valid_unicast(config->dst_mac)) {
        return SM8150_USB_ERR_INVALID_CONFIG;
    }
    return SM8150_USB_OK;
}

enum sm8150_usb_status sm8150_usb_log_build_frame(
    const struct sm8150_usb_log_config *config, const uint8_t *log_data,
    size_t log_len, uint8_t *out, size_t capacity, size_t *out_len)
{
    enum sm8150_usb_status status;
    size_t frame_len;
    uint16_t ip_total_len;
    uint16_t udp_len;
    uint32_t sum;
    uint16_t checksum;

    status = validate_log_config(config);
    if (status != SM8150_USB_OK) {
        return status;
    }
    if ((log_data == NULL && log_len != 0u) || out == NULL ||
        out_len == NULL) {
        return SM8150_USB_ERR_INVALID_ARGUMENT;
    }
    if (log_len == 0u) {
        return SM8150_USB_ERR_INVALID_ARGUMENT;
    }
    if (log_len > SM8150_USB_LOG_MAX_PAYLOAD) {
        return SM8150_USB_ERR_FRAME_TOO_LONG;
    }
    frame_len = SM8150_USB_LOG_FRAME_OVERHEAD + log_len;
    if (capacity < frame_len) {
        return SM8150_USB_ERR_BUFFER_TOO_SMALL;
    }
    ip_total_len = (uint16_t)(SM8150_USB_LOG_IPV4_HEADER_SIZE +
                              SM8150_USB_LOG_UDP_HEADER_SIZE + log_len);
    udp_len = (uint16_t)(SM8150_USB_LOG_UDP_HEADER_SIZE + log_len);

    /* Ethernet header. */
    copy_bytes(out, config->dst_mac, 6u);
    copy_bytes(out + 6u, config->src_mac, 6u);
    put_be16(out + 12u, SM8150_USB_LOG_ETH_TYPE_IPV4);

    /* IPv4 header. */
    out[14] = 0x45u;
    out[15] = 0u;
    put_be16(out + 16u, ip_total_len);
    put_be16(out + 18u, config->ip_id);
    put_be16(out + 20u, 0u);
    out[22] = config->ttl;
    out[23] = SM8150_USB_LOG_IP_PROTOCOL_UDP;
    out[24] = 0u;
    out[25] = 0u;
    put_be32(out + 26u, config->src_ipv4);
    put_be32(out + 30u, config->dst_ipv4);
    sum = checksum_add(out + 14u, SM8150_USB_LOG_IPV4_HEADER_SIZE, 0u);
    checksum = checksum_finish(sum);
    put_be16(out + 24u, checksum);

    /* UDP header plus payload (payload copied after all bounds checks). */
    put_be16(out + 34u, config->src_port);
    put_be16(out + 36u, config->dst_port);
    put_be16(out + 38u, udp_len);
    put_be16(out + 40u, 0u);
    copy_bytes(out + SM8150_USB_LOG_FRAME_OVERHEAD, log_data, log_len);

    /* UDP checksum pseudo header: src/dst IPv4, zero, protocol, UDP length. */
    sum = 0u;
    sum = checksum_add(out + 26u, 8u, sum);
    sum += SM8150_USB_LOG_IP_PROTOCOL_UDP;
    sum += (uint32_t)udp_len;
    sum = checksum_add(out + 34u, (size_t)SM8150_USB_LOG_UDP_HEADER_SIZE +
                                   log_len, sum);
    checksum = checksum_finish(sum);
    if (checksum == 0u) {
        checksum = 0xffffu;
    }
    put_be16(out + 40u, checksum);

    *out_len = frame_len;
    return SM8150_USB_OK;
}

enum sm8150_usb_status sm8150_usb_log_parse_frame(
    const uint8_t *frame, size_t frame_len, uint32_t expected_dst_ipv4,
    uint16_t expected_dst_port, uint8_t *payload_out, size_t payload_capacity,
    size_t *payload_len)
{
    uint16_t ip_total_len;
    uint16_t udp_len;
    uint16_t udp_checksum;
    size_t udp_payload_len;
    uint32_t sum;
    size_t index;

    if (frame == NULL || payload_len == NULL || expected_dst_ipv4 == 0u ||
        expected_dst_port == 0u) {
        return SM8150_USB_ERR_INVALID_ARGUMENT;
    }
    if (frame_len < SM8150_USB_LOG_FRAME_OVERHEAD) {
        return SM8150_USB_ERR_FRAME_TOO_SHORT;
    }
    if (frame_len > SM8150_USB_LOG_MAX_FRAME_SIZE) {
        return SM8150_USB_ERR_FRAME_TOO_LONG;
    }
    if (get_be16(frame + 12u) != SM8150_USB_LOG_ETH_TYPE_IPV4) {
        return SM8150_USB_ERR_PROTOCOL;
    }
    if (frame[14] != 0x45u) {
        return SM8150_USB_ERR_PROTOCOL;
    }
    ip_total_len = get_be16(frame + 16u);
    if (ip_total_len < SM8150_USB_LOG_IPV4_HEADER_SIZE +
                           SM8150_USB_LOG_UDP_HEADER_SIZE + 1u) {
        return SM8150_USB_ERR_TRUNCATED;
    }
    if ((size_t)ip_total_len + SM8150_USB_LOG_ETH_HEADER_SIZE > frame_len) {
        return SM8150_USB_ERR_TRUNCATED;
    }
    if ((size_t)ip_total_len + SM8150_USB_LOG_ETH_HEADER_SIZE != frame_len) {
        return SM8150_USB_ERR_PROTOCOL;
    }
    if (frame[23] != SM8150_USB_LOG_IP_PROTOCOL_UDP) {
        return SM8150_USB_ERR_PROTOCOL;
    }
    sum = checksum_add(frame + 14u, SM8150_USB_LOG_IPV4_HEADER_SIZE, 0u);
    if (checksum_finish(sum) != 0u) {
        return SM8150_USB_ERR_CHECKSUM;
    }
    if (get_be32(frame + 30u) != expected_dst_ipv4) {
        return SM8150_USB_ERR_PROTOCOL;
    }
    udp_len = get_be16(frame + 38u);
    if (udp_len < SM8150_USB_LOG_UDP_HEADER_SIZE + 1u ||
        (size_t)udp_len + SM8150_USB_LOG_IPV4_HEADER_SIZE !=
            (size_t)ip_total_len) {
        return SM8150_USB_ERR_TRUNCATED;
    }
    if (get_be16(frame + 36u) != expected_dst_port) {
        return SM8150_USB_ERR_PROTOCOL;
    }
    udp_payload_len = (size_t)udp_len - SM8150_USB_LOG_UDP_HEADER_SIZE;
    if (payload_capacity < udp_payload_len) {
        return SM8150_USB_ERR_BUFFER_TOO_SMALL;
    }
    if (payload_out == NULL) {
        return SM8150_USB_ERR_INVALID_ARGUMENT;
    }
    udp_checksum = get_be16(frame + 40u);
    if (udp_checksum != 0u) {
        sum = 0u;
        sum = checksum_add(frame + 26u, 8u, sum);
        sum += SM8150_USB_LOG_IP_PROTOCOL_UDP;
        sum += (uint32_t)udp_len;
        sum = checksum_add(frame + 34u, (size_t)udp_len, sum);
        if (checksum_finish(sum) != 0u) {
            return SM8150_USB_ERR_CHECKSUM;
        }
    }
    for (index = 0u; index < udp_payload_len; index++) {
        payload_out[index] = frame[SM8150_USB_LOG_FRAME_OVERHEAD + index];
    }
    *payload_len = udp_payload_len;
    return SM8150_USB_OK;
}
