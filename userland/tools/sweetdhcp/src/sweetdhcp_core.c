/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include "sweetdhcp_core.h"

#include <string.h>

/* ---- small portable helpers ------------------------------------------- */

static bool
sweetdhcp_interface_char(char c)
{
	return (c >= 'A' && c <= 'Z') ||
	    (c >= 'a' && c <= 'z') ||
	    (c >= '0' && c <= '9') ||
	    c == '.' || c == '_' || c == '-';
}

static bool
sweetdhcp_interface_valid(const char *name)
{
	size_t length;

	if (name == NULL) {
		return false;
	}
	length = strlen(name);
	if (length < 1u || length > SWEETDHCP_INTERFACE_MAX) {
		return false;
	}
	if (name[0] == '-' || name[0] == '.') {
		return false;
	}
	for (size_t i = 0; i < length; i++) {
		if (!sweetdhcp_interface_char(name[i])) {
			return false;
		}
	}
	return true;
}

static void
store_le32(uint8_t *p, uint32_t v)
{
	p[0] = (uint8_t)(v & 0xffu);
	p[1] = (uint8_t)((v >> 8) & 0xffu);
	p[2] = (uint8_t)((v >> 16) & 0xffu);
	p[3] = (uint8_t)((v >> 24) & 0xffu);
}

static void
store_le64(uint8_t *p, uint64_t v)
{
	for (unsigned i = 0; i < 8u; i++) {
		p[i] = (uint8_t)((v >> (8u * i)) & 0xffu);
	}
}

static uint32_t
load_le32(const uint8_t *p)
{
	return (uint32_t)p[0] | ((uint32_t)p[1] << 8) |
	    ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static int32_t
load_le_i32(const uint8_t *p)
{
	return (int32_t)load_le32(p);
}

static void
store_be32(uint8_t *p, uint32_t v)
{
	p[0] = (uint8_t)((v >> 24) & 0xffu);
	p[1] = (uint8_t)((v >> 16) & 0xffu);
	p[2] = (uint8_t)((v >> 8) & 0xffu);
	p[3] = (uint8_t)(v & 0xffu);
}

static void
store_be64(uint8_t *p, uint64_t v)
{
	for (unsigned i = 0; i < 8u; i++) {
		p[i] = (uint8_t)((v >> (56u - 8u * i)) & 0xffu);
	}
}

static uint32_t
load_be32(const uint8_t *p)
{
	return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) |
	    ((uint32_t)p[2] << 8) | (uint32_t)p[3];
}

static bool
sweetdhcp_ip_nonzero(const uint8_t ip[4])
{
	return ip != NULL && (ip[0] | ip[1] | ip[2] | ip[3]) != 0u;
}

/* ----, argument parsing -------------------------------------------------- */

enum sweetdhcp_status
sweetdhcp_parse_args(int argc, const char *const *argv, char out_interface[SWEETDHCP_INTERFACE_MAX + 1u])
{
	const char *name = SWEETDHCP_DEFAULT_INTERFACE;

	if (argv == NULL || out_interface == NULL) {
		return SWEETDHCP_ERR_USAGE;
	}
	if (argc == 2) {
		if (argv[1] == NULL) {
			return SWEETDHCP_ERR_USAGE;
		}
		name = argv[1];
	} else if (argc != 1) {
		return SWEETDHCP_ERR_USAGE;
	}
	if (!sweetdhcp_interface_valid(name)) {
		return SWEETDHCP_ERR_ARGUMENT;
	}
	memset(out_interface, 0, SWEETDHCP_INTERFACE_MAX + 1u);
	memcpy(out_interface, name, strlen(name));
	return SWEETDHCP_OK;
}

/* ---- binary plist {ConfigMethod: DHCP} --------------------------------- */

enum sweetdhcp_status
sweetdhcp_build_config_plist(uint8_t *out, size_t cap, size_t *out_len)
{
	uint8_t plist[SWEETDHCP_CONFIG_PLIST_SIZE];
	static const char header[8] = { 'b', 'p', 'l', 'i', 's', 't', '0', '0' };
	static const char key[] = "ConfigMethod";
	static const char value[] = "DHCP";
	const size_t dict_offset = 8u;
	const size_t key_offset = dict_offset + 3u;
	const size_t value_offset = key_offset + 1u + sizeof(key) - 1u;
	const size_t table_offset = value_offset + 1u + sizeof(value) - 1u;
	const size_t total = table_offset + 3u + 32u;
	size_t pos = 0;

	if (out == NULL || out_len == NULL) {
		return SWEETDHCP_ERR_ARGUMENT;
	}
	if (cap < SWEETDHCP_CONFIG_PLIST_SIZE || total != SWEETDHCP_CONFIG_PLIST_SIZE) {
		return SWEETDHCP_ERR_BUFFER;
	}
	memset(plist, 0, sizeof(plist));
	memcpy(plist, header, sizeof(header));
	pos = dict_offset;
	plist[pos++] = 0xd1u; /* dict with 1 key/value pair */
	plist[pos++] = 0x01u; /* key object ref */
	plist[pos++] = 0x02u; /* value object ref */
	plist[pos++] = (uint8_t)(0x50u | (sizeof(key) - 1u)); /* ASCII string */
	memcpy(&plist[pos], key, sizeof(key) - 1u);
	pos += sizeof(key) - 1u;
	plist[pos++] = (uint8_t)(0x50u | (sizeof(value) - 1u));
	memcpy(&plist[pos], value, sizeof(value) - 1u);
	pos += sizeof(value) - 1u;
	plist[pos++] = (uint8_t)dict_offset;
	plist[pos++] = (uint8_t)key_offset;
	plist[pos++] = (uint8_t)value_offset;
	/* trailer: 6 unused, offset_int_size, object_ref_size, num_objects,
	 * top_object, offset_table_offset */
	plist[pos++] = 0u;
	plist[pos++] = 0u;
	plist[pos++] = 0u;
	plist[pos++] = 0u;
	plist[pos++] = 0u;
	plist[pos++] = 0u;
	plist[pos++] = 1u;
	plist[pos++] = 1u;
	store_be64(&plist[pos], 3u);
	pos += 8u;
	store_be64(&plist[pos], 0u);
	pos += 8u;
	store_be64(&plist[pos], (uint64_t)table_offset);
	pos += 8u;
	if (pos != SWEETDHCP_CONFIG_PLIST_SIZE) {
		return SWEETDHCP_ERR_BUFFER;
	}
	memcpy(out, plist, sizeof(plist));
	*out_len = sizeof(plist);
	return SWEETDHCP_OK;
}

/* ---- IPConfiguration MIG setservice wire codec -------------------------- */

enum sweetdhcp_status
sweetdhcp_build_set_service_request(uint8_t *out, size_t cap, size_t *out_len,
    const char *interface, uint64_t plist_address, uint32_t plist_length,
    uint32_t remote_port, uint32_t local_port)
{
	uint8_t request[SWEETDHCP_REQUEST_SIZE];
	const uint32_t mach_bits_complex = 0x80000000u;
	const uint32_t mach_msg_type_copy_send = 19u;
	const uint32_t mach_msg_type_make_send_once = 21u;
	const uint32_t msgh_bits = mach_bits_complex |
	    mach_msg_type_copy_send | (mach_msg_type_make_send_once << 8);
	size_t interface_len;

	if (out == NULL || out_len == NULL || !sweetdhcp_interface_valid(interface)) {
		return SWEETDHCP_ERR_ARGUMENT;
	}
	if (plist_address == 0u || plist_length == 0u ||
	    plist_length > SWEETDHCP_PLIST_MAX) {
		return SWEETDHCP_ERR_ARGUMENT;
	}
	if (cap < SWEETDHCP_REQUEST_SIZE) {
		return SWEETDHCP_ERR_BUFFER;
	}
	memset(request, 0, sizeof(request));
	store_le32(&request[0], msgh_bits);
	store_le32(&request[4], (uint32_t)SWEETDHCP_REQUEST_SIZE);
	store_le32(&request[8], remote_port);
	store_le32(&request[12], local_port);
	store_le32(&request[16], 0u);
	store_le32(&request[20], SWEETDHCP_MIB_SET_SERVICE);
	store_le32(&request[24], 1u); /* msgh_descriptor_count */
	store_le64(&request[28], plist_address);
	request[36] = 0u; /* deallocate */
	request[37] = 1u; /* MACH_MSG_VIRTUAL_COPY */
	request[38] = 0u; /* pad1 */
	request[39] = 1u; /* MACH_MSG_OOL_DESCRIPTOR */
	store_le32(&request[40], plist_length);
	request[44] = 0u;
	request[45] = 0u;
	request[46] = 0u;
	request[47] = 0u;
	request[48] = 1u; /* NDR_PROTOCOL_2_0, little-endian */
	request[49] = 0u;
	request[50] = 0u;
	request[51] = 0u;
	interface_len = strlen(interface);
	memcpy(&request[52], interface, interface_len);
	request[68] = (uint8_t)(plist_length & 0xffu);
	request[69] = (uint8_t)((plist_length >> 8) & 0xffu);
	request[70] = (uint8_t)((plist_length >> 16) & 0xffu);
	request[71] = (uint8_t)((plist_length >> 24) & 0xffu);
	memcpy(out, request, sizeof(request));
	*out_len = sizeof(request);
	return SWEETDHCP_OK;
}

enum sweetdhcp_status
sweetdhcp_parse_set_service_reply(const uint8_t *buffer, size_t length,
    struct sweetdhcp_reply *out)
{
	struct sweetdhcp_reply parsed;
	uint32_t msg_size;
	size_t service_len = 0;

	if (buffer == NULL || out == NULL) {
		return SWEETDHCP_ERR_ARGUMENT;
	}
	if (length < SWEETDHCP_REPLY_SIZE) {
		return SWEETDHCP_ERR_BUFFER;
	}
	msg_size = load_le32(&buffer[4]);
	if (msg_size < SWEETDHCP_REPLY_SIZE || msg_size > length) {
		return SWEETDHCP_ERR_BUFFER;
	}
	memset(&parsed, 0, sizeof(parsed));
	parsed.result = load_le_i32(&buffer[32]);
	while (service_len < SWEETDHCP_SERVICE_FIELD_SIZE &&
	    buffer[36u + service_len] != 0u) {
		service_len++;
	}
	memcpy(parsed.service, &buffer[36], service_len);
	parsed.service[service_len] = '\0';
	parsed.status = load_le_i32(&buffer[164]);
	*out = parsed;
	return SWEETDHCP_OK;
}

const char *
sweetdhcp_status_name(int32_t status)
{
	switch (status) {
	case 0:
		return "success";
	case 1:
		return "permission denied";
	case 2:
		return "no such interface";
	case 3:
		return "invalid parameter";
	case 4:
		return "invalid operation";
	case 5:
		return "allocation failed";
	case 6:
		return "internal error";
	case 7:
		return "not supported";
	default:
		return "unknown";
	}
}

const char *
sweetdhcp_error_message(enum sweetdhcp_status status)
{
	switch (status) {
	case SWEETDHCP_OK:
		return "ok";
	case SWEETDHCP_ERR_USAGE:
		return "usage: sweetdhcp [interface]";
	case SWEETDHCP_ERR_ARGUMENT:
		return "invalid argument";
	case SWEETDHCP_ERR_BUFFER:
		return "buffer too small or malformed";
	default:
		return "unknown status";
	}
}

/* ---- RFC 2131 DHCPv4 packet codec --------------------------------------- */

static enum sweetdhcp_dhcp_status
sweetdhcp_dhcp_header(uint8_t *packet, size_t cap, uint32_t xid,
    const uint8_t chaddr[6])
{
	if (packet == NULL || chaddr == NULL || xid == 0u) {
		return SWEETDHCP_DHCP_ERR_ARGUMENT;
	}
	if (cap < SWEETDHCP_DHCP_MIN_PACKET) {
		return SWEETDHCP_DHCP_ERR_BUFFER;
	}
	memset(packet, 0, 236u);
	packet[0] = SWEETDHCP_DHCP_BOOTREQUEST;
	packet[1] = 1u; /* Ethernet */
	packet[2] = 6u; /* hlen */
	packet[3] = 0u; /* hops */
	store_be32(&packet[4], xid);
	packet[10] = 0x80u; /* broadcast flag (RFC 2131 3.1/4.1) */
	packet[11] = 0x00u;
	memcpy(&packet[28], chaddr, 6u);
	store_be32(&packet[236], SWEETDHCP_DHCP_COOKIE);
	return SWEETDHCP_DHCP_OK;
}

static enum sweetdhcp_dhcp_status
sweetdhcp_dhcp_option(uint8_t *packet, size_t cap, size_t *offset,
    uint8_t code, uint8_t length, const uint8_t *data)
{
	if (*offset + 2u + (size_t)length > cap) {
		return SWEETDHCP_DHCP_ERR_BUFFER;
	}
	packet[(*offset)++] = code;
	packet[(*offset)++] = length;
	if (length > 0u) {
		if (data == NULL) {
			return SWEETDHCP_DHCP_ERR_ARGUMENT;
		}
		memcpy(&packet[*offset], data, length);
		*offset += length;
	}
	return SWEETDHCP_DHCP_OK;
}

static enum sweetdhcp_dhcp_status
sweetdhcp_dhcp_params(uint8_t *packet, size_t cap, size_t *offset)
{
	static const uint8_t params[5] = { 1u, 3u, 6u, 51u, 54u };
	return sweetdhcp_dhcp_option(packet, cap, offset, 55u, 5u, params);
}

enum sweetdhcp_dhcp_status
sweetdhcp_build_dhcp_discover(uint8_t *packet, size_t cap, uint32_t xid,
    const uint8_t chaddr[6], size_t *out_len)
{
	uint8_t temp[SWEETDHCP_DHCP_MAX_PACKET];
	size_t offset = 240u;
	enum sweetdhcp_dhcp_status status;

	if (packet == NULL || chaddr == NULL || out_len == NULL) {
		return SWEETDHCP_DHCP_ERR_ARGUMENT;
	}
	status = sweetdhcp_dhcp_header(temp, sizeof(temp), xid, chaddr);
	if (status != SWEETDHCP_DHCP_OK) {
		return status;
	}
	{
		const uint8_t discover = SWEETDHCP_DHCP_DISCOVER;
		status = sweetdhcp_dhcp_option(temp, sizeof(temp), &offset, 53u, 1u, &discover);
	}
	if (status == SWEETDHCP_DHCP_OK) {
		status = sweetdhcp_dhcp_params(temp, sizeof(temp), &offset);
	}
	if (status == SWEETDHCP_DHCP_OK) {
		if (offset + 1u > sizeof(temp)) {
			return SWEETDHCP_DHCP_ERR_BUFFER;
		}
		temp[offset++] = 255u;
	}
	if (status != SWEETDHCP_DHCP_OK) {
		return status;
	}
	if (cap < offset) {
		return SWEETDHCP_DHCP_ERR_BUFFER;
	}
	memcpy(packet, temp, offset);
	*out_len = offset;
	return SWEETDHCP_DHCP_OK;
}

enum sweetdhcp_dhcp_status
sweetdhcp_build_dhcp_request(uint8_t *packet, size_t cap, uint32_t xid,
    const uint8_t chaddr[6], const uint8_t requested_ip[4],
    const uint8_t server_id[4], size_t *out_len)
{
	uint8_t temp[SWEETDHCP_DHCP_MAX_PACKET];
	size_t offset = 240u;
	enum sweetdhcp_dhcp_status status;

	if (packet == NULL || chaddr == NULL || out_len == NULL ||
	    !sweetdhcp_ip_nonzero(requested_ip) || !sweetdhcp_ip_nonzero(server_id)) {
		return SWEETDHCP_DHCP_ERR_ARGUMENT;
	}
	status = sweetdhcp_dhcp_header(temp, sizeof(temp), xid, chaddr);
	if (status != SWEETDHCP_DHCP_OK) {
		return status;
	}
	{
		const uint8_t request = SWEETDHCP_DHCP_REQUEST;
		status = sweetdhcp_dhcp_option(temp, sizeof(temp), &offset, 53u, 1u, &request);
	}
	if (status == SWEETDHCP_DHCP_OK) {
		status = sweetdhcp_dhcp_option(temp, sizeof(temp), &offset, 50u, 4u, requested_ip);
	}
	if (status == SWEETDHCP_DHCP_OK) {
		status = sweetdhcp_dhcp_option(temp, sizeof(temp), &offset, 54u, 4u, server_id);
	}
	if (status == SWEETDHCP_DHCP_OK) {
		status = sweetdhcp_dhcp_params(temp, sizeof(temp), &offset);
	}
	if (status == SWEETDHCP_DHCP_OK) {
		if (offset + 1u > sizeof(temp)) {
			return SWEETDHCP_DHCP_ERR_BUFFER;
		}
		temp[offset++] = 255u;
	}
	if (status != SWEETDHCP_DHCP_OK) {
		return status;
	}
	if (cap < offset) {
		return SWEETDHCP_DHCP_ERR_BUFFER;
	}
	memcpy(packet, temp, offset);
	*out_len = offset;
	return SWEETDHCP_DHCP_OK;
}

enum sweetdhcp_dhcp_status
sweetdhcp_parse_dhcp_reply(const uint8_t *packet, size_t length,
    uint32_t expected_xid, struct sweetdhcp_dhcp_reply *out)
{
	struct sweetdhcp_dhcp_reply parsed;
	size_t offset = 240u;
	bool saw_end = false;

	if (packet == NULL || out == NULL || expected_xid == 0u) {
		return SWEETDHCP_DHCP_ERR_ARGUMENT;
	}
	if (length < SWEETDHCP_DHCP_MIN_PACKET || length > SWEETDHCP_DHCP_MAX_PACKET) {
		return SWEETDHCP_DHCP_ERR_BUFFER;
	}
	if (packet[0] != SWEETDHCP_DHCP_BOOTREPLY ||
	    packet[1] != 1u || packet[2] != 6u) {
		return SWEETDHCP_DHCP_ERR_MALFORMED;
	}
	if (load_be32(&packet[4]) != expected_xid ||
	    load_be32(&packet[236]) != SWEETDHCP_DHCP_COOKIE) {
		return SWEETDHCP_DHCP_ERR_MALFORMED;
	}
	memset(&parsed, 0, sizeof(parsed));
	parsed.xid = expected_xid;
	memcpy(parsed.yiaddr, &packet[16], 4u);
	while (offset < length) {
		uint8_t code = packet[offset++];
		uint8_t opt_len;
		const uint8_t *data;

		if (code == 0u) {
			continue;
		}
		if (code == 255u) {
			saw_end = true;
			break;
		}
		if (offset + 1u > length) {
			return SWEETDHCP_DHCP_ERR_MALFORMED;
		}
		opt_len = packet[offset++];
		if (offset + opt_len > length) {
			return SWEETDHCP_DHCP_ERR_MALFORMED;
		}
		data = &packet[offset];
		switch (code) {
		case 53u:
			if (opt_len != 1u) {
				return SWEETDHCP_DHCP_ERR_MALFORMED;
			}
			parsed.message_type = data[0];
			break;
		case 1u:
			if (opt_len != 4u) {
				return SWEETDHCP_DHCP_ERR_MALFORMED;
			}
			memcpy(parsed.subnet_mask, data, 4u);
			parsed.has_subnet_mask = true;
			break;
		case 3u:
			if (opt_len < 4u || (opt_len % 4u) != 0u) {
				return SWEETDHCP_DHCP_ERR_MALFORMED;
			}
			memcpy(parsed.router, data, 4u);
			parsed.has_router = true;
			break;
		case 6u:
			if (opt_len < 4u || (opt_len % 4u) != 0u) {
				return SWEETDHCP_DHCP_ERR_MALFORMED;
			}
			memcpy(parsed.dns, data, 4u);
			parsed.has_dns = true;
			break;
		case 51u:
			if (opt_len != 4u) {
				return SWEETDHCP_DHCP_ERR_MALFORMED;
			}
			parsed.lease_time = load_be32(data);
			parsed.has_lease_time = true;
			break;
		case 54u:
			if (opt_len != 4u) {
				return SWEETDHCP_DHCP_ERR_MALFORMED;
			}
			memcpy(parsed.server_id, data, 4u);
			parsed.has_server_id = true;
			break;
		default:
			break;
		}
		offset += opt_len;
	}
	if (!saw_end || parsed.message_type == 0u) {
		return SWEETDHCP_DHCP_ERR_MALFORMED;
	}
	*out = parsed;
	return SWEETDHCP_DHCP_OK;
}
