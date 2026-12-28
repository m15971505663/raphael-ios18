/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for drivers/soc/sm8150/usb.
 *
 * Each check names the defect it catches:
 *   - DWC3 board config drift and invalid config acceptance;
 *   - clock/reset/PHY/MMIO/endpoint command error swallowing, timeout drift,
 *     wrong DWC3 device/high-speed/event-buffer/EP0 register programming;
 *   - endpoint DEPCFG/SETTRANSFRESOURCE/DALEPENA encoding and arg rejection;
 *   - CDC-ECM descriptor lengths/bounds/fields, MAC string formatting and
 *     invalid identity/MAC acceptance;
 *   - ECM interface/alternate/class-request/filter/notification state and
 *     error propagation, frame min/max bounds, ZLP/padding alignment, buffer
 *     overflow/truncation and output-unchanged-on-error;
 *   - kernel log UDP/Ethernet frame construction length/layout/checksums,
 *     over-MTU rejection, capacity/truncation/out-of-bounds checks and
 *     parse rejection of malformed/corrupted frames.
 */
#include <stdio.h>
#include <string.h>

#include "sm8150_clock_rpmh.h"
#include "sm8150_usb.h"

struct mock_write {
    uint32_t address;
    uint32_t value;
};

struct mock {
    uint32_t gcc[SM8150_CLOCK_GCC_SIZE / 4u];
    uint32_t dwc[SM8150_USB_DWC3_SIZE / 4u];
    uint32_t phy[SM8150_USB_HS_PHY_SIZE / 4u];
    struct mock_write writes[4096];
    size_t write_count;
    size_t read_ops;
    size_t write_ops;
    uint32_t fail_read_addr;
    uint32_t fail_write_addr;
    size_t delay_calls;
    uint32_t last_delay_us;
    size_t fail_delay_at;
    size_t reset_calls;
    const char *last_reset_name;
    bool fail_reset;
    size_t phy_calls;
    struct sm8150_usb_phy_config phy_seen;
    bool fail_phy;
    bool soft_reset_stuck;
    bool ep_cmd_stuck;
    uint32_t ep_cmd_status;
    bool auto_clear_rcg;
    bool gevent_count_read;
};

static struct mock mock;
static int failures;
static uint8_t cmd_db[256];
static size_t cmd_db_size;
static const uint8_t cxo_aux[4] = { 0x40u, 0x42u, 0x0fu, 0x00u };
#define TEST_CXO_ADDR 0x00031234u

static void check(int condition, const char *defect)
{
    if (!condition) {
        fprintf(stderr, "FAIL: %s\n", defect);
        failures++;
    }
}

static void test_put_le16(uint8_t *data, uint16_t value)
{
    data[0] = (uint8_t)(value & 0xffu);
    data[1] = (uint8_t)(value >> 8);
}

static void test_put_le32(uint8_t *data, uint32_t value)
{
    data[0] = (uint8_t)(value & 0xffu);
    data[1] = (uint8_t)((value >> 8) & 0xffu);
    data[2] = (uint8_t)((value >> 16) & 0xffu);
    data[3] = (uint8_t)(value >> 24);
}

static uint16_t test_get_le16(const uint8_t *data)
{
    return (uint16_t)((uint16_t)data[0] | ((uint16_t)data[1] << 8));
}

static uint32_t test_get_le32(const uint8_t *data)
{
    return (uint32_t)data[0] | ((uint32_t)data[1] << 8) |
           ((uint32_t)data[2] << 16) | ((uint32_t)data[3] << 24);
}

static uint16_t test_get_be16(const uint8_t *data)
{
    return (uint16_t)(((uint16_t)data[0] << 8) | data[1]);
}

static uint32_t test_get_be32(const uint8_t *data)
{
    return ((uint32_t)data[0] << 24) | ((uint32_t)data[1] << 16) |
           ((uint32_t)data[2] << 8) | data[3];
}

static uint32_t gcc_addr(uint32_t offset)
{
    return SM8150_CLOCK_GCC_BASE + offset;
}

static uint32_t dwc_addr(uint32_t offset)
{
    return SM8150_USB_DWC3_BASE + offset;
}

static size_t build_cmd_db(uint8_t *buf, size_t cap, const char *id,
                           uint32_t addr, const uint8_t *aux, size_t aux_len)
{
    size_t id_len = strlen(id);
    size_t total;

    if (id_len > SM8150_RPMH_CMD_DB_ID_LEN) {
        return 0u;
    }
    total = SM8150_RPMH_CMD_DB_HEADER_SIZE + SM8150_RPMH_CMD_DB_ENTRY_HDR_SIZE +
            aux_len;
    if (total > cap) {
        return 0u;
    }
    memset(buf, 0, total);
    test_put_le32(buf + 0u, 1u);
    buf[4] = SM8150_RPMH_CMD_DB_MAGIC_0;
    buf[5] = SM8150_RPMH_CMD_DB_MAGIC_1;
    buf[6] = SM8150_RPMH_CMD_DB_MAGIC_2;
    buf[7] = SM8150_RPMH_CMD_DB_MAGIC_3;
    test_put_le16(buf + 8u + 0u, 3u);
    test_put_le16(buf + 8u + 2u, 0u);
    test_put_le16(buf + 8u + 4u, 24u);
    test_put_le16(buf + 8u + 6u, 1u);
    memcpy(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE, id, id_len);
    test_put_le32(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE + 16u, addr);
    test_put_le16(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE + 20u,
                  (uint16_t)aux_len);
    test_put_le16(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE + 22u, 0u);
    if (aux_len != 0u) {
        memcpy(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE +
                   SM8150_RPMH_CMD_DB_ENTRY_HDR_SIZE,
               aux, aux_len);
    }
    return total;
}

static uint32_t *mock_reg(uint32_t address)
{
    if (address >= SM8150_CLOCK_GCC_BASE &&
        address < SM8150_CLOCK_GCC_BASE + SM8150_CLOCK_GCC_SIZE &&
        (address & 3u) == 0u) {
        return &mock.gcc[(address - SM8150_CLOCK_GCC_BASE) / 4u];
    }
    if (address >= SM8150_USB_DWC3_BASE &&
        address < SM8150_USB_DWC3_BASE + SM8150_USB_DWC3_SIZE &&
        (address & 3u) == 0u) {
        return &mock.dwc[(address - SM8150_USB_DWC3_BASE) / 4u];
    }
    if (address >= SM8150_USB_HS_PHY_BASE &&
        address < SM8150_USB_HS_PHY_BASE + SM8150_USB_HS_PHY_SIZE &&
        (address & 3u) == 0u) {
        return &mock.phy[(address - SM8150_USB_HS_PHY_BASE) / 4u];
    }
    return NULL;
}

static bool is_depcmd_addr(uint32_t address)
{
    uint32_t offset;

    if (address < SM8150_USB_DWC3_BASE ||
        address >= SM8150_USB_DWC3_BASE + SM8150_USB_DWC3_SIZE) {
        return false;
    }
    offset = address - SM8150_USB_DWC3_BASE;
    if (offset < SM8150_USB_DWC3_DEP_BASE(0u) + SM8150_USB_DWC3_DEPCMD) {
        return false;
    }
    return (((offset - (SM8150_USB_DWC3_DEP_BASE(0u) +
                        SM8150_USB_DWC3_DEPCMD)) % 0x10u) == 0u);
}

static bool is_gevent_count_addr(uint32_t address)
{
    uint32_t offset;

    if (address < SM8150_USB_DWC3_BASE ||
        address >= SM8150_USB_DWC3_BASE + SM8150_USB_DWC3_SIZE) {
        return false;
    }
    offset = address - SM8150_USB_DWC3_BASE;
    if (offset < SM8150_USB_DWC3_GEVNTCOUNT(0u)) {
        return false;
    }
    return (((offset - SM8150_USB_DWC3_GEVNTCOUNT(0u)) % 0x10u) == 0u);
}

static int mock_read(void *ctx, uint32_t address, uint32_t *value)
{
    struct mock *m = (struct mock *)ctx;
    uint32_t *reg;

    m->read_ops++;
    if (address == m->fail_read_addr) {
        return 1;
    }
    reg = mock_reg(address);
    if (reg == NULL || value == NULL) {
        return 1;
    }
    if (m->auto_clear_rcg &&
        (address == gcc_addr(0xf01cu) || address == gcc_addr(0xf034u)) &&
        (*reg & 1u) != 0u) {
        *reg &= ~1u;
    }
    if (address == dwc_addr(SM8150_USB_DWC3_DCTL) &&
        (*reg & SM8150_USB_DWC3_DCTL_CSFTRST) != 0u &&
        !m->soft_reset_stuck) {
        *reg &= ~SM8150_USB_DWC3_DCTL_CSFTRST;
    }
    if (address == dwc_addr(SM8150_USB_DWC3_GEVNTCOUNT(0u))) {
        m->gevent_count_read = true;
    }
    *value = *reg;
    return 0;
}

static int mock_write(void *ctx, uint32_t address, uint32_t value)
{
    struct mock *m = (struct mock *)ctx;
    uint32_t *reg;

    m->write_ops++;
    if (address == m->fail_write_addr) {
        return 1;
    }
    reg = mock_reg(address);
    if (reg == NULL) {
        return 1;
    }
    if (m->write_count < sizeof(m->writes) / sizeof(m->writes[0])) {
        m->writes[m->write_count].address = address;
        m->writes[m->write_count].value = value;
        m->write_count++;
    }
    if (is_depcmd_addr(address)) {
        if (m->ep_cmd_stuck) {
            *reg = value;
        } else {
            *reg = (value & ~SM8150_USB_DWC3_DEPCMD_CMDACT) |
                   ((m->ep_cmd_status &
                     SM8150_USB_DWC3_DEPCMD_STATUS_MASK)
                    << SM8150_USB_DWC3_DEPCMD_STATUS_SHIFT);
        }
        return 0;
    }
    if (is_gevent_count_addr(address)) {
        *reg = 0u;
        return 0;
    }
    *reg = value;
    return 0;
}

static int mock_delay(void *ctx, uint32_t microseconds)
{
    struct mock *m = (struct mock *)ctx;

    m->delay_calls++;
    m->last_delay_us = microseconds;
    if (m->fail_delay_at != 0u && m->delay_calls == m->fail_delay_at) {
        return 1;
    }
    return 0;
}

static int mock_send(void *ctx, enum sm8150_rpmh_state state,
                     const struct sm8150_rpmh_cmd *cmds, size_t count,
                     bool wait)
{
    (void)ctx;
    (void)state;
    (void)cmds;
    (void)count;
    (void)wait;
    return 0;
}

static int mock_reset(void *ctx, const char *reset_name)
{
    struct mock *m = (struct mock *)ctx;

    m->reset_calls++;
    m->last_reset_name = reset_name;
    return m->fail_reset ? 1 : 0;
}

static int mock_phy_init(void *ctx, const struct sm8150_usb_phy_config *config)
{
    struct mock *m = (struct mock *)ctx;

    m->phy_calls++;
    if (config != NULL) {
        m->phy_seen = *config;
    }
    return m->fail_phy ? 1 : 0;
}

static void reset_mock(void)
{
    memset(&mock, 0, sizeof(mock));
    mock.fail_read_addr = UINT32_MAX;
    mock.fail_write_addr = UINT32_MAX;
    mock.auto_clear_rcg = true;
}

static struct sm8150_usb_backend usb_backend;

static void setup_clock(void)
{
    struct sm8150_clock_rpmh_backend clock_backend;

    memset(&clock_backend, 0, sizeof(clock_backend));
    cmd_db_size = build_cmd_db(cmd_db, sizeof(cmd_db), "xo.lvl",
                               TEST_CXO_ADDR, cxo_aux, sizeof(cxo_aux));
    clock_backend.ctx = &mock;
    clock_backend.mmio_read32 = mock_read;
    clock_backend.mmio_write32 = mock_write;
    clock_backend.delay_us = mock_delay;
    clock_backend.rpmh_send = mock_send;
    clock_backend.cmd_db = cmd_db;
    clock_backend.cmd_db_size = cmd_db_size;
    check(sm8150_clock_rpmh_init(&clock_backend) == SM8150_CLOCK_RPMH_OK,
          "clock fixture init must succeed");
}

static struct sm8150_usb_ecm_identity test_identity(void)
{
    struct sm8150_usb_ecm_identity identity;

    memset(&identity, 0, sizeof(identity));
    identity.bcd_usb = SM8150_USB_ECM_BCD_USB;
    identity.id_vendor = 0x1234u;
    identity.id_product = 0x5678u;
    identity.bcd_device = 0x0100u;
    identity.i_manufacturer = 1u;
    identity.i_product = 2u;
    identity.i_serial = 3u;
    identity.i_configuration = 4u;
    identity.i_interface = 5u;
    identity.i_mac = 6u;
    identity.config_attributes = SM8150_USB_ECM_CONFIG_ATT_ONE;
    identity.config_max_power = 0x32u;
    identity.mac[0] = 0x02u;
    identity.mac[1] = 0xaau;
    identity.mac[2] = 0xbbu;
    identity.mac[3] = 0xccu;
    identity.mac[4] = 0xddu;
    identity.mac[5] = 0xeeu;
    return identity;
}

static void test_board_config_and_descriptors(void)
{
    const struct sm8150_usb_config *config = sm8150_usb_board_config();
    const struct sm8150_usb_phy_config *phy = sm8150_usb_phy_config();
    struct sm8150_usb_config bad;
    struct sm8150_usb_ecm_identity identity = test_identity();
    struct sm8150_usb_ecm_identity bad_identity;
    struct sm8150_usb_ecm_state state;
    uint8_t buffer[128];
    uint8_t sentinel[128];
    size_t out_len = 0u;
    size_t index;
    size_t total = 0u;

    check(config != NULL && sm8150_usb_validate_config(config) == SM8150_USB_OK,
          "board config must validate");
    check(config->dwc3_base == SM8150_USB_DWC3_BASE &&
              config->dwc3_size == SM8150_USB_DWC3_SIZE &&
              config->wrapper_base == SM8150_USB_WRAPPER_BASE &&
              config->wrapper_size == SM8150_USB_WRAPPER_SIZE &&
              config->hs_phy_base == SM8150_USB_HS_PHY_BASE &&
              config->hs_phy_size == SM8150_USB_HS_PHY_SIZE,
          "board DWC3/wrapper/HS PHY windows must mirror constants");
    check(strcmp(config->controller, SM8150_USB_CONTROLLER) == 0 &&
              strcmp(config->dwc3_compatible, SM8150_USB_DWC3_COMPATIBLE) == 0 &&
              strcmp(config->mode, "device") == 0 &&
              strcmp(config->max_speed, "high-speed") == 0 &&
              strcmp(config->gadget, "cdc-ecm") == 0 &&
              strcmp(config->host_address, "192.168.7.1") == 0 &&
              strcmp(config->device_address, "192.168.7.2") == 0 &&
              config->log_udp_port == 5140u,
          "board strings/network channel must mirror constants");
    check(sm8150_usb_validate_config(NULL) == SM8150_USB_ERR_INVALID_ARGUMENT,
          "NULL config must be rejected");
    bad = *config;
    bad.controller = "other";
    check(sm8150_usb_validate_config(&bad) == SM8150_USB_ERR_INVALID_CONFIG,
          "wrong controller compatible must be rejected");
    bad = *config;
    bad.mode = "host";
    check(sm8150_usb_validate_config(&bad) == SM8150_USB_ERR_INVALID_CONFIG,
          "non-device mode must be rejected");
    bad = *config;
    bad.max_speed = "super-speed";
    check(sm8150_usb_validate_config(&bad) == SM8150_USB_ERR_INVALID_CONFIG,
          "non-high-speed max_speed must be rejected");
    bad = *config;
    bad.gadget = "mass-storage";
    check(sm8150_usb_validate_config(&bad) == SM8150_USB_ERR_INVALID_CONFIG,
          "non-CDC-ECM gadget must be rejected");
    bad = *config;
    bad.dwc3_base = 0u;
    check(sm8150_usb_validate_config(&bad) == SM8150_USB_ERR_INVALID_CONFIG,
          "zero DWC3 base must be rejected");
    bad = *config;
    bad.dwc3_size = 0xffffffffu;
    check(sm8150_usb_validate_config(&bad) == SM8150_USB_ERR_INVALID_CONFIG,
          "overflowing DWC3 window must be rejected");
    bad = *config;
    bad.wrapper_base += 4u;
    check(sm8150_usb_validate_config(&bad) == SM8150_USB_ERR_INVALID_CONFIG,
          "wrapper base drift must be rejected");
    bad = *config;
    bad.assigned_mock_utmi_hz = 0u;
    check(sm8150_usb_validate_config(&bad) == SM8150_USB_ERR_INVALID_CONFIG,
          "zero assigned mock_utmi rate must be rejected");
    bad = *config;
    bad.log_udp_port = 5141u;
    check(sm8150_usb_validate_config(&bad) == SM8150_USB_ERR_INVALID_CONFIG,
          "log UDP port drift must be rejected");
    bad = *config;
    bad.dis_enblslpm_quirk = false;
    check(sm8150_usb_validate_config(&bad) == SM8150_USB_ERR_INVALID_CONFIG,
          "ENBLSLPM quirk drift must be rejected");
    bad = *config;
    bad.device_address = "192.168.7.3";
    check(sm8150_usb_validate_config(&bad) == SM8150_USB_ERR_INVALID_CONFIG,
          "network address drift must be rejected");

    check(phy != NULL && phy->base == SM8150_USB_HS_PHY_BASE &&
              phy->size == SM8150_USB_HS_PHY_SIZE &&
              strcmp(phy->compatible, SM8150_USB_HS_PHY_COMPATIBLE) == 0 &&
              strcmp(phy->reset_name, SM8150_USB_HS_PHY_RESET_NAME) == 0 &&
              strcmp(phy->clock_name, SM8150_USB_HS_PHY_CLOCK) == 0 &&
              phy->override_count == 2u &&
              phy->overrides[0].offset == 0x83u &&
              phy->overrides[0].value == 0x70u &&
              phy->overrides[1].offset == 0x2cu &&
              phy->overrides[1].value == 0x74u,
          "HS PHY config must mirror board/DTS facts");

    check(sm8150_usb_ecm_init(&state, &identity) == SM8150_USB_OK &&
              state.initialized && !state.configured &&
              state.data_alt == 0u &&
              state.packet_filter == SM8150_USB_ECM_DEFAULT_PACKET_FILTER,
          "valid ECM state init must succeed");
    bad_identity = identity;
    bad_identity.bcd_usb = 0x0210u;
    check(sm8150_usb_ecm_init(&state, &bad_identity) ==
              SM8150_USB_ERR_INVALID_CONFIG,
          "non-USB2.0 bcdUSB identity must be rejected");
    bad_identity = identity;
    bad_identity.i_mac = 0u;
    check(sm8150_usb_ecm_init(&state, &bad_identity) ==
              SM8150_USB_ERR_INVALID_CONFIG,
          "zero MAC string index must be rejected");
    bad_identity = identity;
    bad_identity.config_attributes = 0u;
    check(sm8150_usb_ecm_init(&state, &bad_identity) ==
              SM8150_USB_ERR_INVALID_CONFIG,
          "config descriptor without bit7 must be rejected");
    bad_identity = identity;
    memset(bad_identity.mac, 0, 6u);
    check(sm8150_usb_ecm_init(&state, &bad_identity) ==
              SM8150_USB_ERR_INVALID_CONFIG,
          "all-zero MAC must be rejected");
    bad_identity = identity;
    bad_identity.mac[0] = 0x01u;
    check(sm8150_usb_ecm_init(&state, &bad_identity) ==
              SM8150_USB_ERR_INVALID_CONFIG,
          "multicast source MAC must be rejected");

    check(sm8150_usb_ecm_init(&state, &identity) == SM8150_USB_OK,
          "ECM state re-init failed");
    memset(buffer, 0xa5, sizeof(buffer));
    memset(sentinel, 0xa5, sizeof(sentinel));
    check(sm8150_usb_build_device_descriptor(&identity, buffer, 17u, &out_len) ==
              SM8150_USB_ERR_BUFFER_TOO_SMALL &&
              memcmp(buffer, sentinel, sizeof(buffer)) == 0,
          "short device descriptor buffer must fail without writing");
    check(sm8150_usb_build_device_descriptor(&identity, buffer,
                                             sizeof(buffer), &out_len) ==
              SM8150_USB_OK && out_len == 18u,
          "device descriptor build must return 18 bytes");
    check(buffer[0] == 18u && buffer[1] == 0x01u &&
              test_get_le16(buffer + 2u) == 0x0200u &&
              buffer[4] == 0u && buffer[5] == 0u && buffer[6] == 0u &&
              buffer[7] == 64u &&
              test_get_le16(buffer + 8u) == 0x1234u &&
              test_get_le16(buffer + 10u) == 0x5678u &&
              test_get_le16(buffer + 12u) == 0x0100u &&
              buffer[14] == 1u && buffer[15] == 2u &&
              buffer[16] == 3u && buffer[17] == 1u,
          "device descriptor fields/length mismatch");

    memset(buffer, 0xa5, sizeof(buffer));
    memset(sentinel, 0xa5, sizeof(sentinel));
    check(sm8150_usb_build_config_descriptor(&identity, buffer, 87u,
                                             &out_len) ==
              SM8150_USB_ERR_BUFFER_TOO_SMALL &&
              memcmp(buffer, sentinel, sizeof(buffer)) == 0,
          "short config descriptor buffer must fail without writing");
    check(sm8150_usb_build_config_descriptor(&identity, buffer,
                                             sizeof(buffer), &out_len) ==
              SM8150_USB_OK && out_len == SM8150_USB_ECM_CONFIG_DESC_SIZE,
          "config descriptor build must return 88 bytes");
    check(test_get_le16(buffer + 2u) == SM8150_USB_ECM_CONFIG_DESC_SIZE &&
              buffer[4] == 2u && buffer[5] == 1u && buffer[6] == 4u &&
              buffer[7] == 0x80u && buffer[8] == 0x32u,
          "config descriptor header mismatch");
    check(buffer[9] == 8u && buffer[10] == 0x0bu &&
              buffer[11] == 0u && buffer[12] == 2u &&
              buffer[13] == 2u && buffer[14] == 0x06u &&
              buffer[15] == 0u && buffer[16] == 5u,
          "IAD descriptor fields mismatch");
    check(buffer[17] == 9u && buffer[18] == 0x04u && buffer[19] == 0u &&
              buffer[20] == 0u && buffer[21] == 1u &&
              buffer[22] == 0x02u && buffer[23] == 0x06u &&
              buffer[24] == 0u && buffer[25] == 5u,
          "CDC control interface descriptor mismatch");
    check(buffer[26] == 5u && buffer[27] == 0x24u && buffer[28] == 0u &&
              test_get_le16(buffer + 29u) == 0x0110u,
          "CDC header functional descriptor mismatch");
    check(buffer[31] == 5u && buffer[32] == 0x24u && buffer[33] == 0x06u &&
              buffer[34] == 0u && buffer[35] == 1u,
          "CDC union functional descriptor mismatch");
    check(buffer[36] == 13u && buffer[37] == 0x24u && buffer[38] == 0x0fu &&
              buffer[39] == 6u && test_get_le32(buffer + 40u) == 0u &&
              test_get_le16(buffer + 44u) == 1514u &&
              test_get_le16(buffer + 46u) == 0u && buffer[48] == 0u,
          "CDC Ethernet functional descriptor mismatch");
    check(buffer[49] == 7u && buffer[50] == 0x05u && buffer[51] == 0x81u &&
              buffer[52] == 0x03u &&
              test_get_le16(buffer + 53u) == 16u && buffer[55] == 9u,
          "HS notify endpoint descriptor mismatch");
    check(buffer[56] == 9u && buffer[57] == 0x04u && buffer[58] == 1u &&
              buffer[59] == 0u && buffer[60] == 0u &&
              buffer[61] == 0x0au && buffer[64] == 0u,
          "CDC data alt0 interface descriptor mismatch");
    check(buffer[65] == 9u && buffer[66] == 0x04u && buffer[67] == 1u &&
              buffer[68] == 1u && buffer[69] == 2u &&
              buffer[70] == 0x0au && buffer[73] == 5u,
          "CDC data alt1 interface descriptor mismatch");
    check(buffer[74] == 7u && buffer[75] == 0x05u && buffer[76] == 0x82u &&
              buffer[77] == 0x02u && test_get_le16(buffer + 78u) == 512u &&
              buffer[80] == 0u,
          "HS bulk IN endpoint descriptor mismatch");
    check(buffer[81] == 7u && buffer[82] == 0x05u && buffer[83] == 0x02u &&
              buffer[84] == 0x02u && test_get_le16(buffer + 85u) == 512u &&
              buffer[87] == 0u,
          "HS bulk OUT endpoint descriptor mismatch");
    for (index = 0u; index < out_len;) {
        check(buffer[index] >= 2u && index + buffer[index] <= out_len,
              "config descriptor bLength must stay within total length");
        if (buffer[index] < 2u || index + buffer[index] > out_len) {
            break;
        }
        total += buffer[index];
        index += buffer[index];
    }
    check(total == SM8150_USB_ECM_CONFIG_DESC_SIZE && index == out_len,
          "embedded descriptor lengths must sum to wTotalLength");

    memset(buffer, 0xa5, sizeof(buffer));
    memset(sentinel, 0xa5, sizeof(sentinel));
    check(sm8150_usb_ecm_mac_string_descriptor(&identity, buffer, 25u,
                                               &out_len) ==
              SM8150_USB_ERR_BUFFER_TOO_SMALL &&
              memcmp(buffer, sentinel, sizeof(buffer)) == 0,
          "short MAC string buffer must fail without writing");
    check(sm8150_usb_ecm_mac_string_descriptor(&identity, buffer,
                                               sizeof(buffer), &out_len) ==
              SM8150_USB_OK && out_len == 26u,
          "MAC string descriptor must return 26 bytes");
    {
        static const char expected[] = "02AABBCCDDEE";
        size_t char_index;

        check(buffer[0] == 26u && buffer[1] == 0x03u,
              "MAC string descriptor header mismatch");
        for (char_index = 0u; char_index < 12u; char_index++) {
            check(buffer[2u + char_index * 2u] ==
                      (uint8_t)expected[char_index] &&
                      buffer[3u + char_index * 2u] == 0u,
                  "MAC string descriptor must be uppercase UTF-16LE");
        }
    }
}

static void test_ecm_state_notify_and_frames(void)
{
    struct sm8150_usb_ecm_identity identity = test_identity();
    struct sm8150_usb_ecm_state state;
    struct sm8150_usb_ctrlrequest request;
    uint8_t buffer[1600];
    uint8_t sentinel[1600];
    uint8_t frame[1515];
    size_t out_len = 0u;
    bool needs_zlp = false;
    size_t index;
    uint8_t alt = 0xffu;

    memset(frame, 0x11, sizeof(frame));
    frame[0] = 0x02u; /* unicast destination */
    frame[1] = 0x00u;
    frame[2] = 0x00u;
    frame[3] = 0x00u;
    frame[4] = 0x00u;
    frame[5] = 0x01u;

    check(sm8150_usb_ecm_init(&state, &identity) == SM8150_USB_OK,
          "ECM state init failed");
    check(sm8150_usb_ecm_set_interface(&state, 1u, 1u) ==
              SM8150_USB_ERR_INVALID_STATE,
          "set_interface before configuration must fail");
    check(sm8150_usb_ecm_set_configuration(&state, 2u) ==
              SM8150_USB_ERR_INVALID_ARGUMENT,
          "unknown configuration value must be rejected");
    check(sm8150_usb_ecm_set_configuration(&state, 1u) == SM8150_USB_OK &&
              state.configured,
          "configuration 1 must succeed");
    check(sm8150_usb_ecm_set_configuration(&state, 0u) == SM8150_USB_OK &&
              !state.configured && state.data_alt == 0u,
          "configuration 0 must clear configured state");
    check(sm8150_usb_ecm_set_configuration(&state, 1u) == SM8150_USB_OK,
          "re-configuration failed");
    check(sm8150_usb_ecm_set_interface(&state, 0u, 1u) ==
              SM8150_USB_ERR_INVALID_ARGUMENT,
          "control interface altsetting 1 must be rejected");
    check(sm8150_usb_ecm_set_interface(&state, 1u, 2u) ==
              SM8150_USB_ERR_INVALID_ARGUMENT,
          "data interface altsetting 2 must be rejected");
    check(sm8150_usb_ecm_set_interface(&state, 2u, 0u) ==
              SM8150_USB_ERR_INVALID_ARGUMENT,
          "unknown interface must be rejected");
    check(sm8150_usb_ecm_get_interface(&state, 0u, &alt) == SM8150_USB_OK &&
              alt == 0u,
          "control get_interface must return 0");
    check(sm8150_usb_ecm_get_interface(&state, 1u, &alt) == SM8150_USB_OK &&
              alt == 0u,
          "data get_interface before alt1 must return 0");
    check(sm8150_usb_ecm_set_interface(&state, 1u, 1u) == SM8150_USB_OK &&
              state.data_alt == 1u &&
              state.packet_filter == SM8150_USB_ECM_DEFAULT_PACKET_FILTER &&
              state.notify_stage == 1u,
          "data alt1 activation must set default filter and queue notify");
    check(sm8150_usb_ecm_get_interface(&state, 1u, &alt) == SM8150_USB_OK &&
              alt == 1u,
          "data get_interface after alt1 must return 1");

    request.bm_request_type = SM8150_USB_ECM_REQ_TYPE_CLASS_INTERFACE_OUT;
    request.b_request = SM8150_USB_ECM_SET_ETHERNET_PACKET_FILTER;
    request.w_value = 0x02u;
    request.w_index = 0u;
    request.w_length = 0u;
    check(sm8150_usb_ecm_handle_class_request(&state, &request, NULL, 0u,
                                              &out_len) == SM8150_USB_OK &&
              out_len == 0u && state.packet_filter == 0x02u,
          "SET_ETHERNET_PACKET_FILTER must update filter");
    request.w_index = 1u;
    check(sm8150_usb_ecm_handle_class_request(&state, &request, NULL, 0u,
                                              &out_len) ==
              SM8150_USB_ERR_UNSUPPORTED &&
              state.packet_filter == 0x02u,
          "wrong packet-filter interface must fail without state change");
    request.w_index = 0u;
    request.w_length = 1u;
    check(sm8150_usb_ecm_handle_class_request(&state, &request, NULL, 0u,
                                              &out_len) ==
              SM8150_USB_ERR_UNSUPPORTED &&
              state.packet_filter == 0x02u,
          "non-zero packet-filter wLength must fail without state change");
    request.w_length = 0u;
    request.bm_request_type = 0x20u;
    check(sm8150_usb_ecm_handle_class_request(&state, &request, NULL, 0u,
                                              &out_len) ==
              SM8150_USB_ERR_UNSUPPORTED,
          "non-class request type must be rejected");
    request.bm_request_type = SM8150_USB_ECM_REQ_TYPE_CLASS_INTERFACE_OUT;
    request.b_request = 0x44u;
    check(sm8150_usb_ecm_handle_class_request(&state, &request, NULL, 0u,
                                              &out_len) ==
              SM8150_USB_ERR_UNSUPPORTED,
          "unsupported ECM class request must be rejected");
    request.bm_request_type = SM8150_USB_ECM_REQ_TYPE_CLASS_INTERFACE_OUT;
    request.b_request = SM8150_USB_ECM_SET_ETHERNET_PACKET_FILTER;
    request.w_index = 0u;
    request.w_length = 0u;

    check(sm8150_usb_ecm_queue_notify(&state, false) == SM8150_USB_OK,
          "notify queue failed");
    memset(buffer, 0xa5, sizeof(buffer));
    memset(sentinel, 0xa5, sizeof(sentinel));
    check(sm8150_usb_ecm_next_notify(&state, buffer, 7u, &out_len) ==
              SM8150_USB_ERR_BUFFER_TOO_SMALL &&
              memcmp(buffer, sentinel, sizeof(buffer)) == 0 &&
              state.notify_stage == 1u,
          "short notify buffer must fail without advancing state");
    check(sm8150_usb_ecm_next_notify(&state, buffer, 8u, &out_len) ==
              SM8150_USB_OK && out_len == 8u,
          "network-connection notification must be 8 bytes");
    check(buffer[0] == 0xa1u && buffer[1] == 0x00u &&
              test_get_le16(buffer + 2u) == 0u &&
              test_get_le16(buffer + 4u) == 0u &&
              test_get_le16(buffer + 6u) == 0u &&
              state.notify_stage == 2u,
          "network-connection(disconnected) fields mismatch");
    memset(buffer, 0xa5, sizeof(buffer));
    memset(sentinel, 0xa5, sizeof(sentinel));
    check(sm8150_usb_ecm_next_notify(&state, buffer, 15u, &out_len) ==
              SM8150_USB_ERR_BUFFER_TOO_SMALL &&
              memcmp(buffer, sentinel, sizeof(buffer)) == 0 &&
              state.notify_stage == 2u,
          "short speed-change buffer must fail without advancing state");
    check(sm8150_usb_ecm_next_notify(&state, buffer, 16u, &out_len) ==
              SM8150_USB_OK && out_len == 16u,
          "speed-change notification must be 16 bytes");
    check(buffer[0] == 0xa1u && buffer[1] == 0x2au &&
              test_get_le16(buffer + 2u) == 0u &&
              test_get_le16(buffer + 4u) == 0u &&
              test_get_le16(buffer + 6u) == 8u &&
              test_get_le32(buffer + 8u) == 425984000u &&
              test_get_le32(buffer + 12u) == 425984000u &&
              state.notify_stage == 0u,
          "speed-change notification fields mismatch");
    check(sm8150_usb_ecm_next_notify(&state, buffer, sizeof(buffer),
                                     &out_len) == SM8150_USB_ERR_NO_DATA,
          "no pending notification must return NO_DATA");
    check(sm8150_usb_ecm_queue_notify(&state, true) == SM8150_USB_OK &&
              sm8150_usb_ecm_next_notify(&state, buffer, sizeof(buffer),
                                         &out_len) == SM8150_USB_OK &&
              test_get_le16(buffer + 2u) == 1u,
          "network-connection(connected) wValue must be 1");

    /* Frame bounds and buffer protection. */
    check(sm8150_usb_ecm_tx_prepare(&state, frame, 13u, 512u, true, buffer,
                                    sizeof(buffer), &out_len,
                                    &needs_zlp) ==
              SM8150_USB_ERR_FRAME_TOO_SHORT,
          "13-byte Ethernet frame must be rejected");
    check(sm8150_usb_ecm_tx_prepare(&state, frame, 1515u, 512u, true, buffer,
                                    sizeof(buffer), &out_len,
                                    &needs_zlp) ==
              SM8150_USB_ERR_FRAME_TOO_LONG,
          "1515-byte Ethernet frame must be rejected");
    memset(buffer, 0xa5, sizeof(buffer));
    memset(sentinel, 0xa5, sizeof(sentinel));
    check(sm8150_usb_ecm_tx_prepare(&state, frame, 14u, 512u, true, buffer,
                                    13u, &out_len, &needs_zlp) ==
              SM8150_USB_ERR_BUFFER_TOO_SMALL &&
              memcmp(buffer, sentinel, sizeof(buffer)) == 0,
          "too-small TX buffer must fail without writing");
    check(sm8150_usb_ecm_tx_prepare(&state, frame, 14u, 512u, true, buffer,
                                    sizeof(buffer), &out_len,
                                    &needs_zlp) == SM8150_USB_OK &&
              out_len == 14u && !needs_zlp,
          "minimum 14-byte ECM frame must pass");
    memset(buffer, 0xa5, sizeof(buffer));
    memset(sentinel, 0xa5, sizeof(sentinel));
    check(sm8150_usb_ecm_tx_prepare(&state, frame, 512u, 512u, false, buffer,
                                    512u, &out_len, &needs_zlp) ==
              SM8150_USB_ERR_BUFFER_TOO_SMALL &&
              memcmp(buffer, sentinel, sizeof(buffer)) == 0,
          "padding byte capacity must be enforced");
    check(sm8150_usb_ecm_tx_prepare(&state, frame, 512u, 512u, true, buffer,
                                    sizeof(buffer), &out_len,
                                    &needs_zlp) == SM8150_USB_OK &&
              out_len == 512u && needs_zlp,
          "exact max-packet multiple must request ZLP when supported");
    check(sm8150_usb_ecm_tx_prepare(&state, frame, 512u, 512u, false, buffer,
                                    sizeof(buffer), &out_len,
                                    &needs_zlp) == SM8150_USB_OK &&
              out_len == 513u && !needs_zlp && buffer[512] == 0u,
          "exact max-packet multiple must zero-pad when ZLP unsupported");
    check(sm8150_usb_ecm_tx_prepare(&state, frame, 1514u, 512u, true, buffer,
                                    sizeof(buffer), &out_len,
                                    &needs_zlp) == SM8150_USB_OK &&
              out_len == 1514u && !needs_zlp,
          "maximum 1514-byte ECM frame must pass");

    /* CDC packet filter rules. */
    check(sm8150_usb_ecm_set_interface(&state, 1u, 1u) == SM8150_USB_OK,
          "reactivate data alt1 failed");
    request.w_value = SM8150_USB_ECM_PACKET_TYPE_BROADCAST;
    check(sm8150_usb_ecm_handle_class_request(&state, &request, NULL, 0u,
                                              &out_len) == SM8150_USB_OK,
          "broadcast-only filter set failed");
    check(sm8150_usb_ecm_tx_prepare(&state, frame, 64u, 512u, true, sentinel,
                                    sizeof(sentinel), &out_len,
                                    &needs_zlp) == SM8150_USB_OK,
          "unicast must pass Linux filter (directed bit ignored)");
    frame[0] = 0x01u;
    check(sm8150_usb_ecm_tx_prepare(&state, frame, 64u, 512u, true, buffer,
                                    sizeof(buffer), &out_len,
                                    &needs_zlp) == SM8150_USB_ERR_FILTERED,
          "non-broadcast multicast must be filtered");
    memset(frame, 0xff, 6u);
    check(sm8150_usb_ecm_tx_prepare(&state, frame, 64u, 512u, true, buffer,
                                    sizeof(buffer), &out_len, &needs_zlp) ==
              SM8150_USB_OK,
          "broadcast must pass broadcast filter");
    request.w_value = SM8150_USB_ECM_PACKET_TYPE_ALL_MULTICAST;
    check(sm8150_usb_ecm_handle_class_request(&state, &request, NULL, 0u,
                                              &out_len) == SM8150_USB_OK,
          "multicast-only filter set failed");
    check(sm8150_usb_ecm_tx_prepare(&state, frame, 64u, 512u, true, buffer,
                                    sizeof(buffer), &out_len, &needs_zlp) ==
              SM8150_USB_ERR_FILTERED,
          "broadcast must be filtered under multicast-only filter");
    frame[0] = 0x01u;
    check(sm8150_usb_ecm_tx_prepare(&state, frame, 64u, 512u, true, buffer,
                                    sizeof(buffer), &out_len, &needs_zlp) ==
              SM8150_USB_OK,
          "multicast must pass all-multicast filter");
    request.w_value = SM8150_USB_ECM_PACKET_TYPE_PROMISCUOUS;
    check(sm8150_usb_ecm_handle_class_request(&state, &request, NULL, 0u,
                                              &out_len) == SM8150_USB_OK &&
              sm8150_usb_ecm_tx_prepare(&state, frame, 64u, 512u, true,
                                        buffer, sizeof(buffer), &out_len,
                                        &needs_zlp) == SM8150_USB_OK,
          "promiscuous filter must accept multicast");

    /* RX path bounds and state. */
    for (index = 0u; index < sizeof(frame); index++) {
        frame[index] = (uint8_t)(index & 0xffu);
    }
    check(sm8150_usb_ecm_rx_frame(&state, frame, 13u, buffer, sizeof(buffer),
                                  &out_len) ==
              SM8150_USB_ERR_FRAME_TOO_SHORT,
          "RX 13-byte frame must be rejected");
    check(sm8150_usb_ecm_rx_frame(&state, frame, 1515u, buffer,
                                  sizeof(buffer), &out_len) ==
              SM8150_USB_ERR_FRAME_TOO_LONG,
          "RX 1515-byte frame must be rejected");
    memset(buffer, 0xa5, sizeof(buffer));
    memset(sentinel, 0xa5, sizeof(sentinel));
    check(sm8150_usb_ecm_rx_frame(&state, frame, 14u, buffer, 13u,
                                  &out_len) ==
              SM8150_USB_ERR_BUFFER_TOO_SMALL &&
              memcmp(buffer, sentinel, sizeof(buffer)) == 0,
          "too-small RX buffer must fail without writing");
    check(sm8150_usb_ecm_rx_frame(&state, frame, 14u, buffer, sizeof(buffer),
                                  &out_len) == SM8150_USB_OK &&
              out_len == 14u && memcmp(buffer, frame, 14u) == 0,
          "minimum RX frame must copy verbatim");
    check(sm8150_usb_ecm_rx_frame(&state, frame, 1514u, buffer,
                                  sizeof(buffer), &out_len) == SM8150_USB_OK &&
              out_len == 1514u && memcmp(buffer, frame, 1514u) == 0,
          "maximum RX frame must copy verbatim");
    check(sm8150_usb_ecm_set_interface(&state, 1u, 0u) == SM8150_USB_OK,
          "data alt0 deactivation failed");
    check(sm8150_usb_ecm_tx_prepare(&state, frame, 64u, 512u, true, buffer,
                                    sizeof(buffer), &out_len,
                                    &needs_zlp) ==
              SM8150_USB_ERR_INVALID_STATE &&
              sm8150_usb_ecm_rx_frame(&state, frame, 64u, buffer,
                                      sizeof(buffer), &out_len) ==
                  SM8150_USB_ERR_INVALID_STATE,
          "TX/RX must require data alt1");
}

static uint32_t test_checksum_add(const uint8_t *data, size_t length,
                                  uint32_t sum)
{
    size_t index = 0u;

    while (index + 1u < length) {
        sum += ((uint32_t)data[index] << 8) | data[index + 1u];
        index += 2u;
    }
    if (index < length) {
        sum += (uint32_t)data[index] << 8;
    }
    while ((sum >> 16) != 0u) {
        sum = (sum & 0xffffu) + (sum >> 16);
    }
    return sum;
}

static void test_log_udp_frames(void)
{
    struct sm8150_usb_log_config config;
    struct sm8150_usb_log_config bad;
    const uint8_t src_mac[6] = { 0x02u, 0x10u, 0x20u, 0x30u, 0x40u, 0x50u };
    const uint8_t dst_mac[6] = { 0x02u, 0x60u, 0x70u, 0x80u, 0x90u, 0xa0u };
    uint8_t frame[1600];
    uint8_t sentinel[1600];
    uint8_t payload[1600];
    uint8_t data[1473];
    size_t out_len = 0u;
    size_t payload_len = 0u;
    size_t index;
    uint8_t corrupt[1600];

    for (index = 0u; index < sizeof(data); index++) {
        data[index] = (uint8_t)(index & 0xffu);
    }
    check(sm8150_usb_log_default_config(NULL, dst_mac, &config) ==
              SM8150_USB_ERR_INVALID_ARGUMENT,
          "NULL source MAC must be rejected");
    check(sm8150_usb_log_default_config(src_mac, dst_mac, &config) ==
              SM8150_USB_OK &&
              config.src_ipv4 == 0xc0a80702u &&
              config.dst_ipv4 == 0xc0a80701u &&
              config.src_port == 5140u && config.dst_port == 5140u &&
              config.ttl == 64u &&
              memcmp(config.src_mac, src_mac, 6u) == 0 &&
              memcmp(config.dst_mac, dst_mac, 6u) == 0,
          "default log config must use board/network channel addresses");
    bad = config;
    memset(bad.src_mac, 0, 6u);
    check(sm8150_usb_log_default_config(bad.src_mac, dst_mac, &bad) ==
              SM8150_USB_ERR_INVALID_CONFIG,
          "zero log MAC must be rejected");
    bad = config;
    bad.src_mac[0] = 0x01u;
    check(sm8150_usb_log_default_config(bad.src_mac, dst_mac, &bad) ==
              SM8150_USB_ERR_INVALID_CONFIG,
          "multicast log MAC must be rejected");

    memset(frame, 0xa5, sizeof(frame));
    memset(sentinel, 0xa5, sizeof(sentinel));
    check(sm8150_usb_log_build_frame(&config, data, 5u, frame, 46u,
                                     &out_len) ==
              SM8150_USB_ERR_BUFFER_TOO_SMALL &&
              memcmp(frame, sentinel, sizeof(frame)) == 0,
          "too-small log frame buffer must fail without writing");
    check(sm8150_usb_log_build_frame(&config, data, 0u, frame,
                                     sizeof(frame), &out_len) ==
              SM8150_USB_ERR_INVALID_ARGUMENT,
          "zero-length log payload must be rejected");
    check(sm8150_usb_log_build_frame(&config, data, 1473u, frame,
                                     sizeof(frame), &out_len) ==
              SM8150_USB_ERR_FRAME_TOO_LONG,
          "over-MTU log payload must be rejected");
    check(sm8150_usb_log_build_frame(&config, data, 5u, frame,
                                     sizeof(frame), &out_len) ==
              SM8150_USB_OK && out_len == 47u,
          "log frame build must return 42 + payload bytes");
    check(memcmp(frame, dst_mac, 6u) == 0 &&
              memcmp(frame + 6u, src_mac, 6u) == 0 &&
              test_get_be16(frame + 12u) == 0x0800u,
          "log Ethernet header mismatch");
    check(frame[14] == 0x45u && test_get_be16(frame + 16u) == 33u &&
              frame[22] == 64u && frame[23] == 17u &&
              test_get_be32(frame + 26u) == 0xc0a80702u &&
              test_get_be32(frame + 30u) == 0xc0a80701u,
          "log IPv4 header fields mismatch");
    check(test_checksum_add(frame + 14u, 20u, 0u) == 0xffffu,
          "log IPv4 header checksum must validate");
    check(test_get_be16(frame + 34u) == 5140u &&
              test_get_be16(frame + 36u) == 5140u &&
              test_get_be16(frame + 38u) == 13u &&
              test_get_be16(frame + 40u) != 0u &&
              memcmp(frame + 42u, data, 5u) == 0,
          "log UDP header/payload mismatch");
    {
        uint32_t sum = 0u;

        sum = test_checksum_add(frame + 26u, 8u, sum);
        sum += 17u;
        sum += 13u;
        sum = test_checksum_add(frame + 34u, 13u, sum);
        check((sum & 0xffffu) == 0xffffu,
              "log UDP checksum must validate");
    }
    memset(payload, 0xa5, sizeof(payload));
    check(sm8150_usb_log_parse_frame(frame, out_len, 0xc0a80701u, 5140u,
                                     payload, 4u, &payload_len) ==
              SM8150_USB_ERR_BUFFER_TOO_SMALL &&
              payload[0] == 0xa5u,
          "log parse short payload buffer must fail without writing");
    check(sm8150_usb_log_parse_frame(frame, out_len, 0xc0a80701u, 5140u,
                                     payload, sizeof(payload),
                                     &payload_len) == SM8150_USB_OK &&
              payload_len == 5u && memcmp(payload, data, 5u) == 0,
          "log parse must return original payload");
    check(sm8150_usb_log_parse_frame(frame, out_len, 0xc0a80702u, 5140u,
                                     payload, sizeof(payload),
                                     &payload_len) ==
              SM8150_USB_ERR_PROTOCOL,
          "log parse wrong destination IP must fail");
    check(sm8150_usb_log_parse_frame(frame, out_len, 0xc0a80701u, 5141u,
                                     payload, sizeof(payload),
                                     &payload_len) ==
              SM8150_USB_ERR_PROTOCOL,
          "log parse wrong destination port must fail");
    check(sm8150_usb_log_parse_frame(frame, 41u, 0xc0a80701u, 5140u,
                                     payload, sizeof(payload),
                                     &payload_len) ==
              SM8150_USB_ERR_FRAME_TOO_SHORT,
          "log parse short frame must fail");

    memcpy(corrupt, frame, out_len);
    corrupt[12] = 0x86u; /* IPv6 ethertype */
    check(sm8150_usb_log_parse_frame(corrupt, out_len, 0xc0a80701u, 5140u,
                                     payload, sizeof(payload),
                                     &payload_len) ==
              SM8150_USB_ERR_PROTOCOL,
          "log parse wrong ethertype must fail");
    memcpy(corrupt, frame, out_len);
    corrupt[14] = 0x46u;
    check(sm8150_usb_log_parse_frame(corrupt, out_len, 0xc0a80701u, 5140u,
                                     payload, sizeof(payload),
                                     &payload_len) ==
              SM8150_USB_ERR_PROTOCOL,
          "log parse non-IPv4-IHL5 must fail");
    memcpy(corrupt, frame, out_len);
    corrupt[24] ^= 0x01u;
    check(sm8150_usb_log_parse_frame(corrupt, out_len, 0xc0a80701u, 5140u,
                                     payload, sizeof(payload),
                                     &payload_len) ==
              SM8150_USB_ERR_CHECKSUM,
          "log parse bad IPv4 checksum must fail");
    memcpy(corrupt, frame, out_len);
    corrupt[23] = 6u;
    check(sm8150_usb_log_parse_frame(corrupt, out_len, 0xc0a80701u, 5140u,
                                     payload, sizeof(payload),
                                     &payload_len) ==
              SM8150_USB_ERR_PROTOCOL,
          "log parse non-UDP protocol must fail");
    memcpy(corrupt, frame, out_len);
    corrupt[39] = 0u; /* UDP length 13 -> 0 */
    check(sm8150_usb_log_parse_frame(corrupt, out_len, 0xc0a80701u, 5140u,
                                     payload, sizeof(payload),
                                     &payload_len) ==
              SM8150_USB_ERR_TRUNCATED,
          "log parse inconsistent UDP length must fail");
    memcpy(corrupt, frame, out_len);
    corrupt[40] ^= 0x01u;
    check(sm8150_usb_log_parse_frame(corrupt, out_len, 0xc0a80701u, 5140u,
                                     payload, sizeof(payload),
                                     &payload_len) ==
              SM8150_USB_ERR_CHECKSUM,
          "log parse bad UDP checksum must fail");
    memcpy(corrupt, frame, out_len);
    corrupt[42] ^= 0x01u;
    check(sm8150_usb_log_parse_frame(corrupt, out_len, 0xc0a80701u, 5140u,
                                     payload, sizeof(payload),
                                     &payload_len) ==
              SM8150_USB_ERR_CHECKSUM,
          "log parse payload corruption must fail checksum");
    memcpy(corrupt, frame, out_len);
    corrupt[16] = 0x00u;
    corrupt[17] = 0x40u; /* IP total length larger than frame */
    check(sm8150_usb_log_parse_frame(corrupt, out_len, 0xc0a80701u, 5140u,
                                     payload, sizeof(payload),
                                     &payload_len) ==
              SM8150_USB_ERR_TRUNCATED,
          "log parse IP total length past frame must fail");
    memcpy(corrupt, frame, out_len);
    corrupt[out_len] = 0u;
    check(sm8150_usb_log_parse_frame(corrupt, out_len + 1u, 0xc0a80701u,
                                     5140u, payload, sizeof(payload),
                                     &payload_len) ==
              SM8150_USB_ERR_PROTOCOL,
          "log parse trailing frame bytes must fail");

    check(sm8150_usb_log_build_frame(&config, data, 1472u, frame,
                                     sizeof(frame), &out_len) ==
              SM8150_USB_OK &&
              out_len == SM8150_USB_LOG_MAX_FRAME_SIZE,
          "maximum log payload must produce 1514-byte frame");
    check(sm8150_usb_log_parse_frame(frame, out_len, 0xc0a80701u, 5140u,
                                     payload, sizeof(payload),
                                     &payload_len) == SM8150_USB_OK &&
              payload_len == 1472u,
          "maximum log frame must parse");
    bad = config;
    bad.src_ipv4 = 0u;
    check(sm8150_usb_log_build_frame(&bad, data, 5u, frame, sizeof(frame),
                                     &out_len) ==
              SM8150_USB_ERR_INVALID_CONFIG,
          "zero source IP must be rejected");
    bad = config;
    bad.dst_ipv4 = bad.src_ipv4;
    check(sm8150_usb_log_build_frame(&bad, data, 5u, frame, sizeof(frame),
                                     &out_len) ==
              SM8150_USB_ERR_INVALID_CONFIG,
          "equal source/destination IP must be rejected");
    bad = config;
    bad.dst_port = 0u;
    check(sm8150_usb_log_build_frame(&bad, data, 5u, frame, sizeof(frame),
                                     &out_len) ==
              SM8150_USB_ERR_INVALID_CONFIG,
          "zero destination port must be rejected");
    bad = config;
    bad.ttl = 0u;
    check(sm8150_usb_log_build_frame(&bad, data, 5u, frame, sizeof(frame),
                                     &out_len) ==
              SM8150_USB_ERR_INVALID_CONFIG,
          "zero TTL must be rejected");
}

static void test_dwc3_init_and_errors(void)
{
    struct sm8150_usb_backend bad_backend;
    uint32_t *reg;
    size_t before_writes;

    reset_mock();
    sm8150_clock_rpmh_deinit();
    memset(&usb_backend, 0, sizeof(usb_backend));
    usb_backend.ctx = &mock;
    usb_backend.mmio_read32 = mock_read;
    usb_backend.mmio_write32 = mock_write;
    usb_backend.delay_us = mock_delay;
    usb_backend.reset_controller = mock_reset;
    usb_backend.phy_init = mock_phy_init;
    usb_backend.event_buffer_dma = 0x1122334455667788ull;
    check(sm8150_usb_init(NULL) == SM8150_USB_ERR_INVALID_ARGUMENT,
          "NULL backend must be rejected");
    check(sm8150_usb_prepare_clocks() == SM8150_USB_ERR_CLOCK,
          "clock preparation without clock init must fail");

    reset_mock();
    setup_clock();
    bad_backend = usb_backend;
    bad_backend.ctx = &mock;
    check(sm8150_usb_init(NULL) == SM8150_USB_ERR_INVALID_ARGUMENT,
          "NULL backend must be rejected on fresh state");
    {
        struct sm8150_usb_backend missing = bad_backend;

        missing.mmio_read32 = NULL;
        check(sm8150_usb_init(&missing) == SM8150_USB_ERR_INVALID_ARGUMENT,
              "missing mmio_read32 must be rejected");
        missing = bad_backend;
        missing.mmio_write32 = NULL;
        check(sm8150_usb_init(&missing) == SM8150_USB_ERR_INVALID_ARGUMENT,
              "missing mmio_write32 must be rejected");
        missing = bad_backend;
        missing.delay_us = NULL;
        check(sm8150_usb_init(&missing) == SM8150_USB_ERR_INVALID_ARGUMENT,
              "missing delay_us must be rejected");
        missing = bad_backend;
        missing.reset_controller = NULL;
        check(sm8150_usb_init(&missing) == SM8150_USB_ERR_INVALID_ARGUMENT,
              "missing reset_controller must be rejected");
        missing = bad_backend;
        missing.phy_init = NULL;
        check(sm8150_usb_init(&missing) == SM8150_USB_ERR_INVALID_ARGUMENT,
              "missing phy_init must be rejected");
        missing = bad_backend;
        missing.event_buffer_dma = 0u;
        check(sm8150_usb_init(&missing) == SM8150_USB_ERR_INVALID_ARGUMENT,
              "zero event buffer DMA must be rejected");
    }

    /* Failure propagation at each init stage. */
    reset_mock();
    setup_clock();
    mock.fail_reset = true;
    check(sm8150_usb_init(&bad_backend) == SM8150_USB_ERR_RESET &&
              mock.reset_calls == 1u && mock.phy_calls == 0u,
          "reset failure must propagate without PHY init");
    check(sm8150_usb_dwc3_ep_enable(0u, 0u, 64u, 0u) ==
              SM8150_USB_ERR_NOT_INITIALIZED,
          "failed init must leave module uninitialized");

    reset_mock();
    setup_clock();
    mock.fail_write_addr = gcc_addr(0xf078u);
    check(sm8150_usb_init(&bad_backend) == SM8150_USB_ERR_CLOCK &&
              mock.phy_calls == 0u,
          "clock enable failure must propagate as CLOCK");

    reset_mock();
    setup_clock();
    mock.fail_phy = true;
    check(sm8150_usb_init(&bad_backend) == SM8150_USB_ERR_PHY &&
              mock.phy_calls == 1u,
          "PHY init failure must propagate as PHY");

    reset_mock();
    setup_clock();
    mock.dwc[SM8150_USB_DWC3_GSNPSID / 4u] = 0x12340000u;
    check(sm8150_usb_init(&bad_backend) == SM8150_USB_ERR_UNSUPPORTED,
          "unknown GSNPSID core must be rejected");
    reset_mock();
    setup_clock();
    mock.dwc[SM8150_USB_DWC3_GSNPSID / 4u] = 0x33310000u;
    mock.dwc[SM8150_USB_DWC3_GHWPARAMS0 / 4u] = 1u;
    check(sm8150_usb_init(&bad_backend) == SM8150_USB_ERR_UNSUPPORTED,
          "host-only GHWPARAMS0 mode must be rejected");
    reset_mock();
    setup_clock();
    mock.dwc[SM8150_USB_DWC3_GSNPSID / 4u] = 0x55330000u;
    mock.dwc[SM8150_USB_DWC3_GHWPARAMS0 / 4u] = 3u;
    check(sm8150_usb_init(&bad_backend) == SM8150_USB_ERR_UNSUPPORTED,
          "reserved GHWPARAMS0 mode must be rejected");

    reset_mock();
    mock.dwc[SM8150_USB_DWC3_GSNPSID / 4u] = 0x5533320au;
    mock.dwc[SM8150_USB_DWC3_GHWPARAMS0 / 4u] = 2u;
    setup_clock();
    mock.fail_read_addr = dwc_addr(SM8150_USB_DWC3_GCTL);
    check(sm8150_usb_init(&bad_backend) == SM8150_USB_ERR_MMIO,
          "MMIO read failure must propagate as MMIO");

    reset_mock();
    mock.dwc[SM8150_USB_DWC3_GSNPSID / 4u] = 0x5533320au;
    mock.dwc[SM8150_USB_DWC3_GHWPARAMS0 / 4u] = 2u;
    setup_clock();
    mock.soft_reset_stuck = true;
    check(sm8150_usb_init(&bad_backend) == SM8150_USB_ERR_TIMEOUT &&
              mock.delay_calls == SM8150_USB_DWC3_SOFT_RESET_POLL_COUNT &&
              mock.last_delay_us == SM8150_USB_DWC3_SOFT_RESET_DELAY_US,
          "stuck core soft reset must timeout at pinned poll bound");

    reset_mock();
    mock.dwc[SM8150_USB_DWC3_GSNPSID / 4u] = 0x5533320au;
    mock.dwc[SM8150_USB_DWC3_GHWPARAMS0 / 4u] = 2u;
    setup_clock();
    mock.soft_reset_stuck = true;
    mock.fail_delay_at = 1u;
    check(sm8150_usb_init(&bad_backend) == SM8150_USB_ERR_DELAY &&
              mock.delay_calls == 1u,
          "delay failure during soft reset must propagate");

    reset_mock();
    mock.dwc[SM8150_USB_DWC3_GSNPSID / 4u] = 0x5533320au;
    mock.dwc[SM8150_USB_DWC3_GHWPARAMS0 / 4u] = 2u;
    setup_clock();
    mock.dwc[SM8150_USB_DWC3_DSTS / 4u] = SM8150_USB_DWC3_DSTS_DEVCTRLHLT;
    check(sm8150_usb_init(&bad_backend) == SM8150_USB_ERR_TIMEOUT &&
              mock.last_delay_us == SM8150_USB_DWC3_RUN_STOP_DELAY_US,
          "stuck Run/Stop must timeout at pinned poll bound");

    reset_mock();
    mock.dwc[SM8150_USB_DWC3_GSNPSID / 4u] = 0x5533320au;
    mock.dwc[SM8150_USB_DWC3_GHWPARAMS0 / 4u] = 2u;
    setup_clock();
    mock.ep_cmd_status = 1u;
    check(sm8150_usb_init(&bad_backend) == SM8150_USB_ERR_ENDPOINT,
          "endpoint command error status must propagate");

    reset_mock();
    mock.dwc[SM8150_USB_DWC3_GSNPSID / 4u] = 0x5533320au;
    mock.dwc[SM8150_USB_DWC3_GHWPARAMS0 / 4u] = 2u;
    setup_clock();
    mock.ep_cmd_stuck = true;
    check(sm8150_usb_init(&bad_backend) == SM8150_USB_ERR_TIMEOUT,
          "stuck endpoint command must timeout");

    /* Successful init programs sourced register fields and callbacks. */
    reset_mock();
    mock.dwc[SM8150_USB_DWC3_GSNPSID / 4u] = 0x5533320au;
    mock.dwc[SM8150_USB_DWC3_GHWPARAMS0 / 4u] = 2u;
    mock.dwc[SM8150_USB_DWC3_GCTL / 4u] = 0x00003001u;
    mock.dwc[SM8150_USB_DWC3_GUSB2PHYCFG(0u) / 4u] =
        SM8150_USB_DWC3_GUSB2PHYCFG_SUSPHY |
        SM8150_USB_DWC3_GUSB2PHYCFG_ENBLSLPM;
    mock.dwc[SM8150_USB_DWC3_DCFG / 4u] = 4u;
    mock.dwc[SM8150_USB_DWC3_GEVNTCOUNT(0u) / 4u] = 0x1234u;
    setup_clock();
    check(sm8150_usb_init(&usb_backend) == SM8150_USB_OK,
          "normal USB init must succeed");
    check(mock.reset_calls == 1u &&
              strcmp(mock.last_reset_name, SM8150_USB_RESET_NAME) == 0 &&
              mock.phy_calls == 1u &&
              mock.phy_seen.base == SM8150_USB_HS_PHY_BASE &&
              mock.phy_seen.override_count == 2u,
          "reset/PHY hooks must be called once with board facts");
    reg = &mock.dwc[SM8150_USB_DWC3_GCTL / 4u];
    check(((*reg >> 12) & 0x3u) == SM8150_USB_DWC3_GCTL_PRTCAP_DEVICE,
          "GCTL PRTCAPDIR must be forced to device mode");
    check(mock.dwc[SM8150_USB_DWC3_GUSB2PHYCFG(0u) / 4u] == 0u,
          "GUSB2PHYCFG SUSPHY/ENBLSLPM quirks must be applied");
    check((mock.dwc[SM8150_USB_DWC3_DCFG / 4u] &
           SM8150_USB_DWC3_DCFG_SPEED_MASK) == 0u,
          "DCFG speed must be cleared to high-speed");
    check(mock.dwc[SM8150_USB_DWC3_GEVNTADRLO(0u) / 4u] == 0x55667788u &&
              mock.dwc[SM8150_USB_DWC3_GEVNTADRHI(0u) / 4u] == 0x11223344u &&
              mock.dwc[SM8150_USB_DWC3_GEVNTSIZ(0u) / 4u] == 4096u &&
              mock.dwc[SM8150_USB_DWC3_GEVNTCOUNT(0u) / 4u] == 0u &&
              mock.gevent_count_read,
          "event buffer DMA/size/stale count handling mismatch");
    check(mock.dwc[SM8150_USB_DWC3_DEVTEN / 4u] ==
              SM8150_USB_DWC3_DEVTEN_COMMON_MASK,
          "DEVTEN common event mask mismatch");
    check((mock.dwc[SM8150_USB_DWC3_DALEPENA / 4u] & 0x3u) == 0x3u,
          "EP0 in/out must be enabled in DALEPENA");
    check((mock.dwc[SM8150_USB_DWC3_DCTL / 4u] &
           SM8150_USB_DWC3_DCTL_RUN_STOP) != 0u &&
              (mock.dwc[SM8150_USB_DWC3_DCTL / 4u] &
               SM8150_USB_DWC3_DCTL_CSFTRST) == 0u,
          "DCTL RunStop must be set and reset cleared");
    check(mock.dwc[SM8150_USB_DWC3_GCTL / 4u] != 0x3001u,
          "GCTL write must actually update register");

    /* Clock programming order/rates and branch enables. */
    check((mock.gcc[0xf010u / 4u] & 1u) != 0u &&
              (mock.gcc[0xf014u / 4u] & 1u) != 0u &&
              (mock.gcc[0xf018u / 4u] & 1u) != 0u &&
              (mock.gcc[0xf078u / 4u] & 1u) != 0u &&
              (mock.gcc[0xf07cu / 4u] & 1u) != 0u &&
              (mock.gcc[0x8c028u / 4u] & 1u) != 0u,
          "all six DT USB GCC branches must be enabled");
    check(mock.gcc[0xf038u / 4u] != 0u && mock.gcc[0xf020u / 4u] != 0u,
          "mock_utmi and master RCG CFG must be programmed");

    /* Public endpoint config encoding and error paths. */
    mock.write_count = 0u;
    before_writes = mock.write_ops;
    check(sm8150_usb_dwc3_ep_enable(3u, 3u, 16u, 9u) == SM8150_USB_OK,
          "notify IN endpoint config must succeed");
    check(mock.writes[0].address ==
              dwc_addr(SM8150_USB_DWC3_DEP_BASE(3u) +
                       SM8150_USB_DWC3_DEPCMDPAR2) &&
              mock.writes[0].value == 0u &&
              mock.writes[1].address ==
                  dwc_addr(SM8150_USB_DWC3_DEP_BASE(3u) +
                           SM8150_USB_DWC3_DEPCMDPAR1) &&
              mock.writes[1].value == 0x06080200u &&
              mock.writes[2].address ==
                  dwc_addr(SM8150_USB_DWC3_DEP_BASE(3u) +
                           SM8150_USB_DWC3_DEPCMDPAR0) &&
              mock.writes[2].value == 0x00020086u &&
              mock.writes[3].value ==
                  (SM8150_USB_DWC3_DEPCMD_SETEPCONFIG |
                   SM8150_USB_DWC3_DEPCMD_CMDACT) &&
              mock.writes[6].value ==
                  SM8150_USB_DWC3_DEPXFERCFG_NUM_XFER_RES(1u) &&
              mock.writes[7].address ==
                  dwc_addr(SM8150_USB_DWC3_DEP_BASE(3u) +
                           SM8150_USB_DWC3_DEPCMD) &&
              mock.writes[7].value ==
                  (SM8150_USB_DWC3_DEPCMD_SETTRANSFRESOURCE |
                   SM8150_USB_DWC3_DEPCMD_CMDACT),
          "notify DEPCFG command parameters mismatch");
    check((mock.dwc[SM8150_USB_DWC3_DALEPENA / 4u] & (1u << 3)) != 0u,
          "notify endpoint must set DALEPENA bit 3");
    mock.write_count = 0u;
    check(sm8150_usb_dwc3_ep_enable(5u, 2u, 512u, 0u) == SM8150_USB_OK &&
              mock.writes[1].value == 0x0a000200u &&
              mock.writes[2].value == 0x00041004u,
          "bulk IN DEPCFG parameters mismatch");
    mock.write_count = 0u;
    check(sm8150_usb_dwc3_ep_enable(4u, 2u, 512u, 0u) == SM8150_USB_OK &&
              mock.writes[1].value == 0x08000200u &&
              mock.writes[2].value == 0x00001004u,
          "bulk OUT DEPCFG parameters mismatch");
    mock.write_count = 0u;
    check(sm8150_usb_dwc3_ep_enable(0u, 0u, 64u, 0u) == SM8150_USB_OK &&
              mock.writes[1].value == 0x00000500u &&
              mock.writes[2].value == 0x00000200u,
          "EP0 OUT DEPCFG parameters mismatch");
    mock.write_count = 0u;
    check(sm8150_usb_dwc3_ep_enable(1u, 0u, 64u, 0u) == SM8150_USB_OK &&
              mock.writes[1].value == 0x02000500u &&
              mock.writes[2].value == 0x00000200u,
          "EP0 IN DEPCFG parameters mismatch");

    before_writes = mock.write_ops;
    check(sm8150_usb_dwc3_ep_enable(32u, 2u, 512u, 0u) ==
              SM8150_USB_ERR_INVALID_ARGUMENT &&
              sm8150_usb_dwc3_ep_enable(2u, 4u, 512u, 0u) ==
                  SM8150_USB_ERR_INVALID_ARGUMENT &&
              sm8150_usb_dwc3_ep_enable(2u, 2u, 0u, 0u) ==
                  SM8150_USB_ERR_INVALID_ARGUMENT &&
              sm8150_usb_dwc3_ep_enable(2u, 2u, 2048u, 0u) ==
                  SM8150_USB_ERR_INVALID_ARGUMENT &&
              sm8150_usb_dwc3_ep_enable(0u, 2u, 64u, 0u) ==
                  SM8150_USB_ERR_INVALID_ARGUMENT &&
              sm8150_usb_dwc3_ep_enable(2u, 0u, 64u, 0u) ==
                  SM8150_USB_ERR_INVALID_ARGUMENT &&
              sm8150_usb_dwc3_ep_enable(3u, 3u, 16u, 0u) ==
                  SM8150_USB_ERR_INVALID_ARGUMENT &&
              mock.write_ops == before_writes,
          "invalid endpoint configs must be rejected before writes");
    mock.ep_cmd_status = 1u;
    check(sm8150_usb_dwc3_ep_enable(3u, 3u, 16u, 9u) ==
              SM8150_USB_ERR_ENDPOINT,
          "endpoint command status failure must propagate");
    mock.ep_cmd_status = 0u;
    mock.ep_cmd_stuck = true;
    check(sm8150_usb_dwc3_ep_enable(3u, 3u, 16u, 9u) ==
              SM8150_USB_ERR_TIMEOUT,
          "stuck endpoint command must timeout");
    mock.ep_cmd_stuck = false;

    sm8150_usb_deinit();
    check(sm8150_usb_dwc3_ep_enable(0u, 0u, 64u, 0u) ==
              SM8150_USB_ERR_NOT_INITIALIZED,
          "deinit must clear initialized state");
}

int main(void)
{
    test_board_config_and_descriptors();
    test_ecm_state_notify_and_frames();
    test_log_udp_frames();
    test_dwc3_init_and_errors();
    if (failures != 0) {
        return 1;
    }
    printf("sm8150_usb_host: all checks passed\n");
    return 0;
}
