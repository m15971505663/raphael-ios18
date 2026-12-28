/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal SM8150/raphael USB DWC3 device, CDC-ECM gadget and kernel log UDP
 * transport (T-M1-14).
 *
 * Hardware facts are mirrored from boards/raphael/board.toml [usb] and the
 * pinned sources in pins/linux-reference.toml:
 *   - Wrapper/DWC3/HS PHY DTS nodes and clocks/resets:
 *     mainline arch/arm64/boot/dts/qcom/sm8150.dtsi:3449-3460,3609-3684;
 *     raphael-dts raphael-sm8150.dtsi:219-247 (high-speed USB2-only,
 *     usb_nop_phy, HS PHY param override).
 *   - DWC3 register offsets/bitfields and commands:
 *     drivers/usb/dwc3/core.h:54-171,252-275,349-362,429-503,565-599,842-886;
 *     drivers/usb/dwc3/gadget.h:23-49;
 *     drivers/usb/dwc3/core.c:134-144,304-355,544-565,969-987;
 *     drivers/usb/dwc3/gadget.c:250-278,308-451,516-571,573-653,851-926,
 *     2507-2615,2762-2783,2835-2922,3137-3297.
 *   - CDC-ECM descriptors/classes/requests/notifications:
 *     drivers/usb/gadget/function/f_ecm.c:40-350,364-430,457-607,700-779;
 *     include/uapi/linux/usb/cdc.h:15-52,62-69,100-109,134-145,233-307;
 *     include/uapi/linux/usb/ch9.h:47-64,237-277,288-307,315-324,350-426,
 *     430-463; include/linux/usb/composite.h:55;
 *     drivers/usb/gadget/function/u_ether.c:53,221-272,490-573,683-709;
 *     drivers/usb/gadget/function/u_ether.h:85-88,282-293;
 *     include/uapi/linux/if_ether.h:32-38.
 *   - Network channel (host 192.168.7.1 / device 192.168.7.2 / UDP 5140):
 *     docs/ARCHITECTURE.md#8.2 and boards/raphael/board.toml [usb].
 *   - IPv4/UDP headers, checksums and 1500-byte Ethernet payload limit:
 *     RFC 791 / RFC 768 plus ETH_DATA_LEN (if_ether.h:36), giving a maximum
 *     kernel-log payload of 1500 - 20 - 8 = 1472 bytes per UDP datagram.
 *
 * Portable C11 only: no libc calls, no MMIO access outside the supplied
 * backend callbacks, no dynamic allocation, no locks/IOKit dependencies and no
 * embedded local MAC/keys. The backend supplies MMIO/delay/reset/PHY hooks,
 * the event-buffer DMA address and glue for the event/TRB data path. No
 * unsourced delay/retry/boot-arg is added.
 */
#ifndef RAPHAEL_SM8150_USB_H
#define RAPHAEL_SM8150_USB_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Board facts mirrored from boards/raphael/board.toml [usb] (test-synced). */
#define SM8150_USB_CONTROLLER "qcom,sm8150-dwc3"
#define SM8150_USB_DWC3_COMPATIBLE "snps,dwc3"
#define SM8150_USB_MODE "device"
#define SM8150_USB_MAX_SPEED "high-speed"
#define SM8150_USB_GADGET "cdc-ecm"
#define SM8150_USB_DWC3_BASE 0x0a600000u
#define SM8150_USB_DWC3_SIZE 0xcd00u
#define SM8150_USB_WRAPPER_BASE 0x0a6f8800u
#define SM8150_USB_WRAPPER_SIZE 0x400u
#define SM8150_USB_RESET_NAME "GCC_USB30_PRIM_BCR"
#define SM8150_USB_CLOCK_COUNT 6u
#define SM8150_USB_ASSIGNED_MOCK_UTMI_HZ 19200000u
#define SM8150_USB_ASSIGNED_MASTER_HZ 200000000u
#define SM8150_USB_DIS_U2_SUSPHY_QUIRK 1u
#define SM8150_USB_DIS_ENBLSLPM_QUIRK 1u
#define SM8150_USB_HS_PHY "usb2_phy0"
#define SM8150_USB_HS_PHY_COMPATIBLE "qcom,sm8150-usb-hs-phy"
#define SM8150_USB_HS_PHY_BASE 0x088e2000u
#define SM8150_USB_HS_PHY_SIZE 0x400u
#define SM8150_USB_HS_PHY_CLOCK "RPMH_CXO_CLK"
#define SM8150_USB_HS_PHY_RESET_NAME "GCC_QUSB2PHY_PRIM_BCR"
#define SM8150_USB_HS_PHY_OVERRIDE_COUNT 2u
#define SM8150_USB_HS_PHY_OVERRIDE_0_OFFSET 0x83u
#define SM8150_USB_HS_PHY_OVERRIDE_0_VALUE 0x70u
#define SM8150_USB_HS_PHY_OVERRIDE_1_OFFSET 0x2cu
#define SM8150_USB_HS_PHY_OVERRIDE_1_VALUE 0x74u
#define SM8150_USB_HOST_ADDRESS "192.168.7.1"
#define SM8150_USB_DEVICE_ADDRESS "192.168.7.2"
#define SM8150_USB_HOST_IPV4 0xc0a80701u
#define SM8150_USB_DEVICE_IPV4 0xc0a80702u
#define SM8150_USB_LOG_UDP_PORT 5140u

/*
 * DWC3 register offsets from the DWC3 base (core.h:84-171) and bitfields
 * (core.h:252-275,300-308,349-362,430-503; core.c/gadget.c citations above).
 */
#define SM8150_USB_DWC3_GCTL 0xc110u
#define SM8150_USB_DWC3_GSNPSID 0xc120u
#define SM8150_USB_DWC3_GHWPARAMS0 0xc140u
#define SM8150_USB_DWC3_GUSB2PHYCFG(index) (0xc200u + ((index) * 0x04u))
#define SM8150_USB_DWC3_GEVNTADRLO(index) (0xc400u + ((index) * 0x10u))
#define SM8150_USB_DWC3_GEVNTADRHI(index) (0xc404u + ((index) * 0x10u))
#define SM8150_USB_DWC3_GEVNTSIZ(index) (0xc408u + ((index) * 0x10u))
#define SM8150_USB_DWC3_GEVNTCOUNT(index) (0xc40cu + ((index) * 0x10u))
#define SM8150_USB_DWC3_DCFG 0xc700u
#define SM8150_USB_DWC3_DCTL 0xc704u
#define SM8150_USB_DWC3_DEVTEN 0xc708u
#define SM8150_USB_DWC3_DSTS 0xc70cu
#define SM8150_USB_DWC3_DALEPENA 0xc720u
#define SM8150_USB_DWC3_DEP_BASE(index) (0xc800u + ((index) * 0x10u))
#define SM8150_USB_DWC3_DEPCMDPAR2 0x00u
#define SM8150_USB_DWC3_DEPCMDPAR1 0x04u
#define SM8150_USB_DWC3_DEPCMDPAR0 0x08u
#define SM8150_USB_DWC3_DEPCMD 0x0cu

#define SM8150_USB_DWC3_EVENT_BUFFER_SIZE 4096u
#define SM8150_USB_DWC3_EVENT_BUFFER_INDEX 0u
#define SM8150_USB_DWC3_ENDPOINTS_NUM 32u

/* GSNPSID IDs (core.h:80-82,1246-1248; core.c:969-987). */
#define SM8150_USB_DWC3_IP_ID_SHIFT 16u
#define SM8150_USB_DWC3_IP_DWC3 0x5533u
#define SM8150_USB_DWC3_IP_DWC31 0x3331u
#define SM8150_USB_DWC3_IP_DWC32 0x3332u

/* GHWPARAMS0 mode (core.h:354-357). */
#define SM8150_USB_DWC3_MODE_MASK 0x3u
#define SM8150_USB_DWC3_MODE_GADGET 0u
#define SM8150_USB_DWC3_MODE_HOST 1u
#define SM8150_USB_DWC3_MODE_DRD 2u

/* GCTL (core.h:262-275; core.c:134-144). */
#define SM8150_USB_DWC3_GCTL_PRTCAP_DIR_SHIFT 12u
#define SM8150_USB_DWC3_GCTL_PRTCAP_DIR_MASK 0x3u
#define SM8150_USB_DWC3_GCTL_PRTCAP_DEVICE 2u

/* GUSB2PHYCFG (core.h:302-308; core.c:705-782). */
#define SM8150_USB_DWC3_GUSB2PHYCFG_SUSPHY 0x00000040u
#define SM8150_USB_DWC3_GUSB2PHYCFG_ENBLSLPM 0x00000100u

/* DCFG/DCTL/DSTS (core.h:435-439,448-450,518-533). */
#define SM8150_USB_DWC3_DCFG_SPEED_MASK 0x7u
#define SM8150_USB_DWC3_DCFG_HIGHSPEED 0x0u
#define SM8150_USB_DWC3_DCTL_RUN_STOP 0x80000000u
#define SM8150_USB_DWC3_DCTL_CSFTRST 0x40000000u
#define SM8150_USB_DWC3_DSTS_DEVCTRLHLT 0x00400000u

/* Event buffer size field (core.h:349-351; core.c:544-565). */
#define SM8150_USB_DWC3_GEVNTSIZ_SIZE_MASK 0xffffu

/* DEVTEN common interrupt mask (core.h:492-503; gadget.c:2762-2783). */
#define SM8150_USB_DWC3_DEVTEN_DISCONNEVTEN 0x00000001u
#define SM8150_USB_DWC3_DEVTEN_USBRSTEN 0x00000002u
#define SM8150_USB_DWC3_DEVTEN_CONNECTDONEEN 0x00000004u
#define SM8150_USB_DWC3_DEVTEN_WKUPEVTEN 0x00000010u
#define SM8150_USB_DWC3_DEVTEN_ERRTICERREN 0x00000200u
#define SM8150_USB_DWC3_DEVTEN_CMDCMPLTEN 0x00000400u
#define SM8150_USB_DWC3_DEVTEN_EVNTOVERFLOWEN 0x00000800u
#define SM8150_USB_DWC3_DEVTEN_COMMON_MASK                                        \
    (SM8150_USB_DWC3_DEVTEN_EVNTOVERFLOWEN |                                      \
     SM8150_USB_DWC3_DEVTEN_CMDCMPLTEN |                                          \
     SM8150_USB_DWC3_DEVTEN_ERRTICERREN |                                         \
     SM8150_USB_DWC3_DEVTEN_WKUPEVTEN |                                           \
     SM8150_USB_DWC3_DEVTEN_CONNECTDONEEN |                                       \
     SM8150_USB_DWC3_DEVTEN_USBRSTEN |                                            \
     SM8150_USB_DWC3_DEVTEN_DISCONNEVTEN)

/* Endpoint DEPCFG fields (gadget.h:23-49; gadget.c:573-653). */
#define SM8150_USB_DWC3_DEPCFG_EP_TYPE_SHIFT 1u
#define SM8150_USB_DWC3_DEPCFG_EP_TYPE_MASK 0x3u
#define SM8150_USB_DWC3_DEPCFG_MAX_PACKET_SIZE_SHIFT 3u
#define SM8150_USB_DWC3_DEPCFG_MAX_PACKET_SIZE_MASK 0x7ffu
#define SM8150_USB_DWC3_DEPCFG_FIFO_NUMBER_SHIFT 17u
#define SM8150_USB_DWC3_DEPCFG_FIFO_NUMBER_MASK 0x1fu
#define SM8150_USB_DWC3_DEPCFG_BINTERVAL_M1_SHIFT 16u
#define SM8150_USB_DWC3_DEPCFG_XFER_COMPLETE_EN 0x00000100u
#define SM8150_USB_DWC3_DEPCFG_XFER_IN_PROGRESS_EN 0x00000200u
#define SM8150_USB_DWC3_DEPCFG_XFER_NOT_READY_EN 0x00000400u
#define SM8150_USB_DWC3_DEPCFG_BINTERVAL_M1_MASK 0xffu
#define SM8150_USB_DWC3_DEPCFG_EP_NUMBER_SHIFT 25u
#define SM8150_USB_DWC3_DEPCFG_EP_NUMBER_MASK 0x1fu
#define SM8150_USB_DWC3_DEPCFG_ACTION_INIT 0x0u

/* Endpoint command register and commands (core.h:565-599). */
#define SM8150_USB_DWC3_DEPCMD_PARAM_SHIFT 16u
#define SM8150_USB_DWC3_DEPCMD_STATUS_SHIFT 12u
#define SM8150_USB_DWC3_DEPCMD_STATUS_MASK 0x0fu
#define SM8150_USB_DWC3_DEPCMD_CMDACT 0x00000400u
#define SM8150_USB_DWC3_DEPCMD_SETEPCONFIG 0x01u
#define SM8150_USB_DWC3_DEPCMD_SETTRANSFRESOURCE 0x02u
#define SM8150_USB_DWC3_DEPCMD_DEPSTARTCFG 0x09u
#define SM8150_USB_DWC3_DEPCMD_CMD_MASK 0x0fu
#define SM8150_USB_DWC3_DEPXFERCFG_NUM_XFER_RES(n) ((n) & 0xffffu)

/* Polling bounds copied from Linux (core.c:307,339; gadget.c:313,2579,2606). */
#define SM8150_USB_DWC3_SOFT_RESET_POLL_COUNT 1000u
#define SM8150_USB_DWC3_SOFT_RESET_DELAY_US 1u
#define SM8150_USB_DWC3_EP_CMD_POLL_COUNT 5000u
#define SM8150_USB_DWC3_RUN_STOP_POLL_COUNT 2000u
#define SM8150_USB_DWC3_RUN_STOP_DELAY_US 1000u
#define SM8150_USB_DWC3_EP0_MAX_PACKET_HS 64u
#define SM8150_USB_DWC3_BINTERVAL_M1_MAX 13u

/* CDC-ECM descriptor/class constants (ch9.h/cdc.h/f_ecm.c as cited above). */
#define SM8150_USB_ECM_DEVICE_DESC_SIZE 18u
#define SM8150_USB_ECM_CONFIG_DESC_SIZE 88u
#define SM8150_USB_ECM_MAC_STRING_DESC_SIZE 26u
#define SM8150_USB_ECM_BCD_USB 0x0200u
#define SM8150_USB_ECM_BCD_CDC 0x0110u
#define SM8150_USB_ECM_CONFIGURATION_VALUE 1u
#define SM8150_USB_ECM_INTERFACE_COUNT 2u
#define SM8150_USB_ECM_CONTROL_INTERFACE 0u
#define SM8150_USB_ECM_DATA_INTERFACE 1u
#define SM8150_USB_ECM_CONTROL_ALT 0u
#define SM8150_USB_ECM_DATA_ALT_NOP 0u
#define SM8150_USB_ECM_DATA_ALT_ACTIVE 1u
#define SM8150_USB_ECM_NOTIFY_EP_ADDR 0x81u
#define SM8150_USB_ECM_BULK_IN_EP_ADDR 0x82u
#define SM8150_USB_ECM_BULK_OUT_EP_ADDR 0x02u
#define SM8150_USB_ECM_NOTIFY_PHYS_EP 3u
#define SM8150_USB_ECM_BULK_IN_PHYS_EP 5u
#define SM8150_USB_ECM_BULK_OUT_PHYS_EP 4u
#define SM8150_USB_ECM_HS_BULK_MAX_PACKET 512u
#define SM8150_USB_ECM_NOTIFY_MAX_PACKET 16u
#define SM8150_USB_ECM_NOTIFY_INTERVAL_MS 32u
#define SM8150_USB_ECM_NOTIFY_HS_INTERVAL 9u
#define SM8150_USB_ECM_ETH_MAX_SEGMENT 1514u
#define SM8150_USB_ECM_FRAME_MIN 14u
#define SM8150_USB_ECM_FRAME_MAX 1514u
#define SM8150_USB_ECM_DEFAULT_PACKET_FILTER 0x0fu
#define SM8150_USB_ECM_HS_BITRATE_BPS 425984000u
#define SM8150_USB_ECM_NOTIFY_CONNECT_SIZE 8u
#define SM8150_USB_ECM_NOTIFY_SPEED_SIZE 16u
#define SM8150_USB_ECM_CONFIG_ATT_ONE 0x80u
#define SM8150_USB_ECM_CLASS_COMM 0x02u
#define SM8150_USB_ECM_CLASS_CDC_DATA 0x0au
#define SM8150_USB_ECM_SUBCLASS_ETHERNET 0x06u
#define SM8150_USB_ECM_PROTO_NONE 0x00u
#define SM8150_USB_ECM_CDC_HEADER_TYPE 0x00u
#define SM8150_USB_ECM_CDC_UNION_TYPE 0x06u
#define SM8150_USB_ECM_CDC_ETHERNET_TYPE 0x0fu
#define SM8150_USB_ECM_DT_CS_INTERFACE 0x24u
#define SM8150_USB_ECM_DT_INTERFACE_ASSOCIATION 0x0bu
#define SM8150_USB_ECM_SET_ETHERNET_PACKET_FILTER 0x43u
#define SM8150_USB_ECM_REQ_TYPE_CLASS_INTERFACE_OUT 0x21u
#define SM8150_USB_ECM_PACKET_TYPE_PROMISCUOUS 0x0001u
#define SM8150_USB_ECM_PACKET_TYPE_ALL_MULTICAST 0x0002u
#define SM8150_USB_ECM_PACKET_TYPE_DIRECTED 0x0004u
#define SM8150_USB_ECM_PACKET_TYPE_BROADCAST 0x0008u
#define SM8150_USB_ECM_NOTIFY_NETWORK_CONNECTION 0x00u
#define SM8150_USB_ECM_NOTIFY_SPEED_CHANGE 0x2au
#define SM8150_USB_ECM_NOTIFY_REQUEST_TYPE 0xa1u

/* Kernel-log UDP/Ethernet frame layout (RFC 791/768; if_ether.h:32-38). */
#define SM8150_USB_LOG_ETH_HEADER_SIZE 14u
#define SM8150_USB_LOG_IPV4_HEADER_SIZE 20u
#define SM8150_USB_LOG_UDP_HEADER_SIZE 8u
#define SM8150_USB_LOG_FRAME_OVERHEAD 42u
#define SM8150_USB_LOG_ETH_MAX_PAYLOAD 1500u
#define SM8150_USB_LOG_MAX_PAYLOAD 1472u
#define SM8150_USB_LOG_MAX_FRAME_SIZE 1514u
#define SM8150_USB_LOG_ETH_TYPE_IPV4 0x0800u
#define SM8150_USB_LOG_IP_PROTOCOL_UDP 17u

enum sm8150_usb_status {
    SM8150_USB_OK = 0,
    SM8150_USB_ERR_INVALID_ARGUMENT,
    SM8150_USB_ERR_NOT_INITIALIZED,
    SM8150_USB_ERR_INVALID_CONFIG,
    SM8150_USB_ERR_UNSUPPORTED,
    SM8150_USB_ERR_CLOCK,
    SM8150_USB_ERR_RESET,
    SM8150_USB_ERR_PHY,
    SM8150_USB_ERR_MMIO,
    SM8150_USB_ERR_DELAY,
    SM8150_USB_ERR_TIMEOUT,
    SM8150_USB_ERR_ENDPOINT,
    SM8150_USB_ERR_BUFFER_TOO_SMALL,
    SM8150_USB_ERR_INVALID_STATE,
    SM8150_USB_ERR_NO_DATA,
    SM8150_USB_ERR_FILTERED,
    SM8150_USB_ERR_FRAME_TOO_SHORT,
    SM8150_USB_ERR_FRAME_TOO_LONG,
    SM8150_USB_ERR_TRUNCATED,
    SM8150_USB_ERR_CHECKSUM,
    SM8150_USB_ERR_PROTOCOL,
};

struct sm8150_usb_config {
    const char *controller;
    const char *dwc3_compatible;
    const char *mode;
    const char *max_speed;
    const char *gadget;
    const char *reset_name;
    const char *hs_phy;
    const char *hs_phy_compatible;
    const char *hs_phy_clock;
    const char *hs_phy_reset_name;
    const char *host_address;
    const char *device_address;
    uint32_t dwc3_base;
    uint32_t dwc3_size;
    uint32_t wrapper_base;
    uint32_t wrapper_size;
    uint32_t hs_phy_base;
    uint32_t hs_phy_size;
    uint32_t assigned_mock_utmi_hz;
    uint32_t assigned_master_hz;
    uint16_t log_udp_port;
    bool dis_u2_susphy_quirk;
    bool dis_enblslpm_quirk;
};

struct sm8150_usb_phy_override {
    uint8_t offset;
    uint8_t value;
};

struct sm8150_usb_phy_config {
    uint32_t base;
    uint32_t size;
    const char *compatible;
    const char *reset_name;
    const char *clock_name;
    struct sm8150_usb_phy_override overrides[SM8150_USB_HS_PHY_OVERRIDE_COUNT];
    size_t override_count;
};

/*
 * Kernel-glue backend. All callbacks return 0 on success and nonzero on
 * failure; failures propagate immediately without retries. mmio callbacks
 * take absolute physical addresses (DWC3 base already included).
 * event_buffer_dma is the physical DMA address of the 4096-byte event buffer
 * (DWC3_EVENT_BUFFERS_SIZE, core.h:54; core.c:544-565), allocated by glue.
 */
struct sm8150_usb_backend {
    void *ctx;
    int (*mmio_read32)(void *ctx, uint32_t address, uint32_t *value);
    int (*mmio_write32)(void *ctx, uint32_t address, uint32_t value);
    int (*delay_us)(void *ctx, uint32_t microseconds);
    int (*reset_controller)(void *ctx, const char *reset_name);
    int (*phy_init)(void *ctx, const struct sm8150_usb_phy_config *config);
    uint64_t event_buffer_dma;
};

struct sm8150_usb_ecm_identity {
    uint16_t bcd_usb;
    uint16_t id_vendor;
    uint16_t id_product;
    uint16_t bcd_device;
    uint8_t i_manufacturer;
    uint8_t i_product;
    uint8_t i_serial;
    uint8_t i_configuration;
    uint8_t i_interface;
    uint8_t i_mac;
    uint8_t config_attributes;
    uint8_t config_max_power;
    uint8_t mac[6];
};

struct sm8150_usb_ecm_state {
    struct sm8150_usb_ecm_identity identity;
    bool initialized;
    bool configured;
    bool is_open;
    uint8_t data_alt;
    uint8_t notify_stage;
    uint16_t packet_filter;
};

struct sm8150_usb_ctrlrequest {
    uint8_t bm_request_type;
    uint8_t b_request;
    uint16_t w_value;
    uint16_t w_index;
    uint16_t w_length;
};

struct sm8150_usb_log_config {
    uint32_t src_ipv4;
    uint32_t dst_ipv4;
    uint16_t src_port;
    uint16_t dst_port;
    uint16_t ip_id;
    uint8_t ttl;
    uint8_t src_mac[6];
    uint8_t dst_mac[6];
};

/* Board/config facts (valid before init; tests verify board.toml sync). */
const struct sm8150_usb_config *sm8150_usb_board_config(void);
const struct sm8150_usb_phy_config *sm8150_usb_phy_config(void);
enum sm8150_usb_status sm8150_usb_validate_config(
    const struct sm8150_usb_config *config);

/*
 * Bind the backend, reset the wrapper, configure/enable the DT USB clocks
 * (mock_utmi 19.2 MHz, master 200 MHz, then cfg_noc/core/iface/sleep/
 * mock_utmi/xo in DT order) through soc/sm8150/clock-rpmh, initialize the HS
 * PHY through glue, validate GSNPSID, force device mode, apply the two DTS
 * USB2 PHY quirks, soft-reset the core, program high-speed DCFG, install the
 * event buffer address/size, enable common device events, configure EP0
 * in/out (64-byte high-speed) and set DCTL.RunStop. On any failure the module
 * stays uninitialized and returns NOT_INITIALIZED on later operations.
 */
enum sm8150_usb_status sm8150_usb_init(
    const struct sm8150_usb_backend *backend);
void sm8150_usb_deinit(void);

/* Candidate clock preparation sequence; usable by glue before sm8150_usb_init. */
enum sm8150_usb_status sm8150_usb_prepare_clocks(void);

/*
 * Configure one physical DWC3 endpoint (physical 0/1 are EP0 OUT/IN; physical
 * number = (USB endpoint number << 1) | direction_IN; core.h:590,
 * gadget.c:615-621). Issues SETEPCONFIG and SETTRANSFRESOURCE commands and
 * sets the DALEPENA bit; DEPSTARTCFG is issued once during init.
 */
enum sm8150_usb_status sm8150_usb_dwc3_ep_enable(
    uint8_t physical_ep, uint8_t ep_type, uint16_t max_packet_size,
    uint8_t b_interval);

/* CDC-ECM identity/state, descriptors, requests, notifications and frames. */
enum sm8150_usb_status sm8150_usb_ecm_init(
    struct sm8150_usb_ecm_state *state,
    const struct sm8150_usb_ecm_identity *identity);
enum sm8150_usb_status sm8150_usb_build_device_descriptor(
    const struct sm8150_usb_ecm_identity *identity, uint8_t *out,
    size_t capacity, size_t *out_len);
enum sm8150_usb_status sm8150_usb_build_config_descriptor(
    const struct sm8150_usb_ecm_identity *identity, uint8_t *out,
    size_t capacity, size_t *out_len);
enum sm8150_usb_status sm8150_usb_ecm_mac_string_descriptor(
    const struct sm8150_usb_ecm_identity *identity, uint8_t *out,
    size_t capacity, size_t *out_len);
enum sm8150_usb_status sm8150_usb_ecm_set_configuration(
    struct sm8150_usb_ecm_state *state, uint8_t configuration_value);
enum sm8150_usb_status sm8150_usb_ecm_set_interface(
    struct sm8150_usb_ecm_state *state, uint8_t interface, uint8_t alt);
enum sm8150_usb_status sm8150_usb_ecm_get_interface(
    const struct sm8150_usb_ecm_state *state, uint8_t interface, uint8_t *alt);
enum sm8150_usb_status sm8150_usb_ecm_handle_class_request(
    struct sm8150_usb_ecm_state *state,
    const struct sm8150_usb_ctrlrequest *request, uint8_t *out,
    size_t capacity, size_t *out_len);
enum sm8150_usb_status sm8150_usb_ecm_queue_notify(
    struct sm8150_usb_ecm_state *state, bool is_open);
enum sm8150_usb_status sm8150_usb_ecm_next_notify(
    struct sm8150_usb_ecm_state *state, uint8_t *out, size_t capacity,
    size_t *out_len);

/*
 * USB bulk transfer framing for an active CDC-ECM data interface (altsetting
 * 1): validates Ethernet frame bounds (ETH_HLEN..ETH_FRAME_LEN), applies the
 * Linux CDC filter rules and ZLP/padding framing on exact max-packet multiples
 * (u_ether.c:490-573). Returns FILTERED without touching output when dropped.
 */
enum sm8150_usb_status sm8150_usb_ecm_tx_prepare(
    const struct sm8150_usb_ecm_state *state, const uint8_t *frame,
    size_t frame_len, uint16_t max_packet_size, bool zlp_supported,
    uint8_t *out, size_t capacity, size_t *out_len, bool *needs_zlp);
enum sm8150_usb_status sm8150_usb_ecm_rx_frame(
    const struct sm8150_usb_ecm_state *state, const uint8_t *frame,
    size_t frame_len, uint8_t *out, size_t capacity, size_t *out_len);

/*
 * Kernel log UDP 5140 framing over CDC-ECM (raw Ethernet + IPv4 + UDP frame;
 * tools/device logs appends datagram bytes verbatim). Local/peer MACs are
 * supplied at runtime (private lock/glue), never compiled in. Length must be
 * 1..1472 bytes; capacity is checked before writing and packets include IPv4
 * and UDP checksums. parse_frame enforces exact frame/IP/UDP lengths,
 * addresses/ports and checksums and copies the payload only after validation.
 */
enum sm8150_usb_status sm8150_usb_log_default_config(
    const uint8_t src_mac[6], const uint8_t dst_mac[6],
    struct sm8150_usb_log_config *out);
enum sm8150_usb_status sm8150_usb_log_build_frame(
    const struct sm8150_usb_log_config *config, const uint8_t *log_data,
    size_t log_len, uint8_t *out, size_t capacity, size_t *out_len);
enum sm8150_usb_status sm8150_usb_log_parse_frame(
    const uint8_t *frame, size_t frame_len, uint32_t expected_dst_ipv4,
    uint16_t expected_dst_port, uint8_t *payload_out, size_t payload_capacity,
    size_t *payload_len);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_SM8150_USB_H */
