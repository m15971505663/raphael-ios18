/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * sweetdhcp: ask configd's IPConfiguration plugin to configure an interface
 * by DHCP using the evidenced ipconfig_set_service MIG call (subsystem 20000,
 * routine 20011) with an out-of-line binary plist {ConfigMethod = DHCP}.
 *
 * Evidence: workspace 2026-12-26-opt4 records (sweetdhcp returns 0 /
 * setservice en0 DHCP; sweet-wifinet.sh asks IPConfiguration for DHCP).
 * The Mach/MIG wire layout is built by portable sweetdhcp_core; no Apple
 * private headers are used. Run as root. Service availability and actual
 * lease behavior on the new rootfs/kernel remain pending T-M2-16.
 */
#include "sweetdhcp_core.h"

#include <stdint.h>
#include <stdio.h>
#include <string.h>

typedef uint32_t mach_port_t;
typedef int kern_return_t;

extern mach_port_t bootstrap_port;
extern kern_return_t bootstrap_look_up(mach_port_t bootstrap, const char *service,
    mach_port_t *port);
extern mach_port_t mig_get_reply_port(void);
extern kern_return_t mach_msg(void *msg, unsigned int option, uint32_t send_size,
    uint32_t rcv_size, mach_port_t rcv_name, unsigned int timeout, mach_port_t notify);

#define MACH_SEND_MSG 0x00000001u
#define MACH_RCV_MSG 0x00000002u

int
main(int argc, char **argv)
{
	char interface[SWEETDHCP_INTERFACE_MAX + 1u];
	uint8_t plist[SWEETDHCP_CONFIG_PLIST_SIZE];
	size_t plist_len = 0;
	_Alignas(8) uint8_t request[SWEETDHCP_REQUEST_SIZE];
	size_t request_len = 0;
	_Alignas(8) uint8_t reply_raw[SWEETDHCP_MACH_MSG_MAX];
	struct sweetdhcp_reply reply;
	mach_port_t server = 0;
	mach_port_t reply_port;
	enum sweetdhcp_status status;
	kern_return_t kr;

	status = sweetdhcp_parse_args(argc, (const char *const *)argv, interface);
	if (status != SWEETDHCP_OK) {
		fprintf(stderr, "sweetdhcp: %s\n", sweetdhcp_error_message(status));
		return 2;
	}
	status = sweetdhcp_build_config_plist(plist, sizeof(plist), &plist_len);
	if (status != SWEETDHCP_OK) {
		fprintf(stderr, "sweetdhcp: config plist encode failed\n");
		return 3;
	}
	reply_port = mig_get_reply_port();
	kr = bootstrap_look_up(bootstrap_port, SWEETDHCP_SERVICE_NAME, &server);
	if (kr != 0) {
		fprintf(stderr, "sweetdhcp: IPConfiguration service not found: %#x\n",
		    (unsigned)kr);
		return 4;
	}
	status = sweetdhcp_build_set_service_request(request, sizeof(request), &request_len,
	    interface, (uint64_t)(uintptr_t)plist, (uint32_t)plist_len, server, reply_port);
	if (status != SWEETDHCP_OK || request_len != SWEETDHCP_REQUEST_SIZE) {
		fprintf(stderr, "sweetdhcp: request encode failed\n");
		return 3;
	}
	memset(reply_raw, 0, sizeof(reply_raw));
	kr = mach_msg(request, MACH_SEND_MSG | MACH_RCV_MSG,
	    (uint32_t)request_len, (uint32_t)sizeof(reply_raw), reply_port, 0u, 0u);
	if (kr != 0) {
		fprintf(stderr, "sweetdhcp: mach_msg failed: %#x\n", (unsigned)kr);
		return 5;
	}
	status = sweetdhcp_parse_set_service_reply(reply_raw, sizeof(reply_raw), &reply);
	if (status != SWEETDHCP_OK) {
		fprintf(stderr, "sweetdhcp: malformed reply\n");
		return 5;
	}
	if (reply.result != 0) {
		fprintf(stderr, "sweetdhcp: IPConfiguration rejected request: %d\n",
		    (int)reply.result);
		return 6;
	}
	printf("sweetdhcp: setservice %s DHCP -> %d (%s) service %s\n",
	    interface, (int)reply.status,
	    sweetdhcp_status_name(reply.status), reply.service);
	return reply.status == 0 ? 0 : 7;
}
