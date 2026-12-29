/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable sweetdhcp contract:
 *  - interface argument validation;
 *  - binary plist {ConfigMethod=DHCP} encoder;
 *  - IPConfiguration MIG setservice request/response wire codec (MIB
 *    subsystem 20000, routine 20011, out-of-line binary plist);
 *  - RFC 2131 DHCPv4 DISCOVER/REQUEST builders and OFFER/ACK parser
 *    (portable network path codec; the iOS glue currently uses configd's
 *    IPConfiguration trigger as evidenced in workspace records).
 */
#ifndef SWEETDHCP_CORE_H
#define SWEETDHCP_CORE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

#define SWEETDHCP_DEFAULT_INTERFACE "en0"
#define SWEETDHCP_INTERFACE_MAX 15u
#define SWEETDHCP_SERVICE_NAME "com.apple.network.IPConfiguration"
#define SWEETDHCP_MIB_SUBSYSTEM 20000u
#define SWEETDHCP_MIB_SET_SERVICE 20011u
#define SWEETDHCP_REQUEST_SIZE 72u
#define SWEETDHCP_REPLY_SIZE 168u
#define SWEETDHCP_SERVICE_FIELD_SIZE 128u
#define SWEETDHCP_CONFIG_PLIST_SIZE 64u
#define SWEETDHCP_MACH_MSG_MAX 512u
#define SWEETDHCP_PLIST_MAX 4096u

enum sweetdhcp_status {
	SWEETDHCP_OK = 0,
	SWEETDHCP_ERR_USAGE = 1,
	SWEETDHCP_ERR_ARGUMENT = 2,
	SWEETDHCP_ERR_BUFFER = 3,
};

/* Parse `sweetdhcp [interface]`; default interface is "en0".
 * Interface: 1..15 chars [A-Za-z0-9._-], not starting with '-' or '.'.
 * On failure out_interface is left untouched. */
enum sweetdhcp_status
sweetdhcp_parse_args(int argc, const char *const *argv, char out_interface[SWEETDHCP_INTERFACE_MAX + 1u]);

/* Deterministically encode bplist00 {"ConfigMethod":"DHCP"} (64 bytes). */
enum sweetdhcp_status
sweetdhcp_build_config_plist(uint8_t *out, size_t cap, size_t *out_len);

/* Build the 72-byte ipconfig_set_service MIG request message.
 * plist_address is the in-process address of the out-of-line plist buffer. */
enum sweetdhcp_status
sweetdhcp_build_set_service_request(uint8_t *out, size_t cap, size_t *out_len,
    const char *interface, uint64_t plist_address, uint32_t plist_length,
    uint32_t remote_port, uint32_t local_port);

struct sweetdhcp_reply {
	int32_t result;
	char service[SWEETDHCP_SERVICE_FIELD_SIZE + 1u];
	int32_t status;
};

/* Parse the fixed 168-byte setservice MIG reply; out untouched on failure. */
enum sweetdhcp_status
sweetdhcp_parse_set_service_reply(const uint8_t *buffer, size_t length,
    struct sweetdhcp_reply *out);

/* Human-readable IPConfiguration status code (0..7, else "unknown"). */
const char *
sweetdhcp_status_name(int32_t status);

const char *
sweetdhcp_error_message(enum sweetdhcp_status status);

/* ---- RFC 2131 DHCPv4 portable codec ------------------------------------ */

#define SWEETDHCP_DHCP_COOKIE 0x63825363u
#define SWEETDHCP_DHCP_MIN_PACKET 240u
#define SWEETDHCP_DHCP_MAX_PACKET 576u
#define SWEETDHCP_DHCP_BOOTREQUEST 1u
#define SWEETDHCP_DHCP_BOOTREPLY 2u
#define SWEETDHCP_DHCP_DISCOVER 1u
#define SWEETDHCP_DHCP_OFFER 2u
#define SWEETDHCP_DHCP_REQUEST 3u
#define SWEETDHCP_DHCP_ACK 5u

enum sweetdhcp_dhcp_status {
	SWEETDHCP_DHCP_OK = 0,
	SWEETDHCP_DHCP_ERR_ARGUMENT = 1,
	SWEETDHCP_DHCP_ERR_BUFFER = 2,
	SWEETDHCP_DHCP_ERR_MALFORMED = 3,
};

struct sweetdhcp_dhcp_reply {
	uint8_t message_type;
	uint32_t xid;
	uint8_t yiaddr[4];
	uint8_t server_id[4];
	bool has_server_id;
	uint8_t subnet_mask[4];
	bool has_subnet_mask;
	uint8_t router[4];
	bool has_router;
	uint8_t dns[4];
	bool has_dns;
	uint32_t lease_time;
	bool has_lease_time;
};

enum sweetdhcp_dhcp_status
sweetdhcp_build_dhcp_discover(uint8_t *packet, size_t cap, uint32_t xid,
    const uint8_t chaddr[6], size_t *out_len);

enum sweetdhcp_dhcp_status
sweetdhcp_build_dhcp_request(uint8_t *packet, size_t cap, uint32_t xid,
    const uint8_t chaddr[6], const uint8_t requested_ip[4],
    const uint8_t server_id[4], size_t *out_len);

enum sweetdhcp_dhcp_status
sweetdhcp_parse_dhcp_reply(const uint8_t *packet, size_t length,
    uint32_t expected_xid, struct sweetdhcp_dhcp_reply *out);

#ifdef __cplusplus
}
#endif

#endif /* SWEETDHCP_CORE_H */
