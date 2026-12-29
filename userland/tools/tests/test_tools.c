/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for the portable userland tool cores (T-M2-11).
 *
 * Each check catches a concrete defect:
 *  - lax argument parsing or error mapping in fbsopen/sbswake/sweetreboot;
 *  - out-of-range coordinates, wrong event count, wrong interpolation or
 *    duration sum errors in sweettouch plans;
 *  - malformed binary plist / wrong MIG wire offsets / MIB id / port bits in
 *    sweetdhcp IPConfiguration requests and reply parsing;
 *  - DHCPv4 header/option encoding or parser acceptance of malformed replies.
 */
#include <math.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "fbsopen_core.h"
#include "raphael_tool_util.h"
#include "sbswake_core.h"
#include "sweetdhcp_core.h"
#include "sweetreboot_core.h"
#include "sweettouch_core.h"

static unsigned checks;
static unsigned failures;

#define CHECK(cond, ...) do { \
	checks++; \
	if (!(cond)) { \
		failures++; \
		printf("FAIL %s:%d: ", __FILE__, __LINE__); \
		printf(__VA_ARGS__); \
		printf("\n"); \
	} \
} while (0)

static void
test_util(void)
{
	uint32_t value = 0xdeadbeefu;

	CHECK(raphael_tool_parse_uint("0", 10u, &value) && value == 0u,
	    "parse 0");
	value = 0xdeadbeefu;
	CHECK(raphael_tool_parse_uint("375", 375u, &value) && value == 375u,
	    "parse upper bound");
	value = 0xdeadbeefu;
	CHECK(!raphael_tool_parse_uint("376", 375u, &value) && value == 0xdeadbeefu,
	    "reject value over max and leave output unchanged");
	value = 0xdeadbeefu;
	CHECK(!raphael_tool_parse_uint("-1", 375u, &value) && value == 0xdeadbeefu,
	    "reject negative");
	CHECK(!raphael_tool_parse_uint("+1", 375u, &value), "reject plus sign");
	CHECK(!raphael_tool_parse_uint(" 1", 375u, &value), "reject leading space");
	CHECK(!raphael_tool_parse_uint("1 ", 375u, &value), "reject trailing space");
	CHECK(!raphael_tool_parse_uint("12x", 375u, &value), "reject trailing char");
	CHECK(!raphael_tool_parse_uint("", 375u, &value), "reject empty");
	CHECK(!raphael_tool_parse_uint(NULL, 375u, &value), "reject NULL input");
	CHECK(!raphael_tool_parse_uint("1", 375u, NULL), "reject NULL output");
}

static void
test_fbsopen(void)
{
	struct fbsopen_request request;
	struct fbsopen_request sentinel;
	const char *good[] = { "fbsopen", "com.apple.Preferences" };
	const char *alias[] = { "fbsopen", "com.sweet.run" };
	const char *empty[] = { "fbsopen", "" };
	const char *no_dot[] = { "fbsopen", "Preferences" };
	const char *leading_dot[] = { "fbsopen", ".com.apple" };
	const char *trailing_dot[] = { "fbsopen", "com.apple." };
	const char *double_dot[] = { "fbsopen", "com..apple" };
	const char *slash[] = { "fbsopen", "com/apple" };
	const char *space[] = { "fbsopen", "com.apple Prefs" };
	const char *too_long[2];
	char long_bundle[FBSOPEN_BUNDLE_MAX + 2u];
	const char *extra[] = { "fbsopen", "com.apple.Preferences", "extra" };
	const char *missing[] = { "fbsopen" };

	memset(&request, 0xa5, sizeof(request));
	sentinel = request;
	CHECK(fbsopen_parse_args(2, good, &request) == FBSOPEN_OK,
	    "accept reverse-DNS bundle id");
	CHECK(strcmp(request.bundle_id, "com.apple.Preferences") == 0,
	    "bundle id copied verbatim");
	CHECK(fbsopen_parse_args(2, alias, &request) == FBSOPEN_OK &&
	    strcmp(request.bundle_id, "com.sweet.run") == 0,
	    "accept short bundle id with dot");
	request = sentinel;
	CHECK(fbsopen_parse_args(2, empty, &request) == FBSOPEN_ERR_INVALID_BUNDLE &&
	    memcmp(&request, &sentinel, sizeof(request)) == 0,
	    "reject empty bundle id without modifying output");
	CHECK(fbsopen_parse_args(2, no_dot, &request) == FBSOPEN_ERR_INVALID_BUNDLE,
	    "reject bundle id without dot");
	CHECK(fbsopen_parse_args(2, leading_dot, &request) == FBSOPEN_ERR_INVALID_BUNDLE,
	    "reject leading dot");
	CHECK(fbsopen_parse_args(2, trailing_dot, &request) == FBSOPEN_ERR_INVALID_BUNDLE,
	    "reject trailing dot");
	CHECK(fbsopen_parse_args(2, double_dot, &request) == FBSOPEN_ERR_INVALID_BUNDLE,
	    "reject empty label");
	CHECK(fbsopen_parse_args(2, slash, &request) == FBSOPEN_ERR_INVALID_BUNDLE,
	    "reject slash");
	CHECK(fbsopen_parse_args(2, space, &request) == FBSOPEN_ERR_INVALID_BUNDLE,
	    "reject whitespace");
	CHECK(fbsopen_parse_args(1, missing, &request) == FBSOPEN_ERR_USAGE,
	    "reject missing bundle id");
	CHECK(fbsopen_parse_args(3, extra, &request) == FBSOPEN_ERR_USAGE,
	    "reject extra argument");
	memset(long_bundle, 'a', sizeof(long_bundle) - 1u);
	long_bundle[sizeof(long_bundle) - 1u] = '\0';
	long_bundle[1] = '.';
	too_long[0] = "fbsopen";
	too_long[1] = long_bundle;
	CHECK(fbsopen_parse_args(2, too_long, &request) == FBSOPEN_ERR_INVALID_BUNDLE,
	    "reject 256-char bundle id");
	CHECK(strcmp(fbsopen_status_message(FBSOPEN_ERR_USAGE), "usage: fbsopen BUNDLE") == 0,
	    "usage message");
}

static void
test_sbswake(void)
{
	struct sbswake_command command;
	struct sbswake_command sentinel;
	const char *none[] = { "sbswake" };
	const char *undim[] = { "sbswake", "u" };
	const char *upper[] = { "sbswake", "U" };
	const char *extra[] = { "sbswake", "u", "x" };
	const char *bad[] = { "sbswake", "wake" };

	command.undim = true;
	CHECK(sbswake_parse_args(1, none, &command) == SBSWAKE_OK && !command.undim,
	    "no argument means status only");
	CHECK(sbswake_parse_args(2, undim, &command) == SBSWAKE_OK && command.undim,
	    "single u means undim");
	sentinel.undim = true;
	command = sentinel;
	CHECK(sbswake_parse_args(2, upper, &command) == SBSWAKE_ERR_USAGE &&
	    command.undim == sentinel.undim,
	    "reject uppercase U and leave output unchanged");
	CHECK(sbswake_parse_args(3, extra, &command) == SBSWAKE_ERR_USAGE,
	    "reject extra argument");
	CHECK(sbswake_parse_args(2, bad, &command) == SBSWAKE_ERR_USAGE,
	    "reject unknown subcommand");
}

static uint32_t
plan_delay_sum(const struct sweettouch_plan *plan)
{
	uint32_t total = 0;

	for (uint32_t i = 0; i < plan->count; i++) {
		total += plan->events[i].delay_ms;
	}
	return total;
}

static void
test_sweettouch(void)
{
	struct sweettouch_plan plan;
	struct sweettouch_plan sentinel;
	const char *tap[] = { "sweettouch", "tap", "187", "680" };
	const char *tap_edges[] = { "sweettouch", "tap", "375", "812" };
	const char *tap_bad_x[] = { "sweettouch", "tap", "376", "0" };
	const char *tap_bad_y[] = { "sweettouch", "tap", "0", "813" };
	const char *tap_neg[] = { "sweettouch", "tap", "-1", "0" };
	const char *tap_missing[] = { "sweettouch", "tap", "187" };
	const char *tap_extra[] = { "sweettouch", "tap", "1", "2", "3" };
	const char *swipe[] = { "sweettouch", "swipe", "187", "680", "187", "260", "300" };
	const char *swipe_short[] = { "sweettouch", "swipe", "0", "0", "375", "812", "1" };
	const char *swipe_zero[] = { "sweettouch", "swipe", "0", "0", "375", "812", "0" };
	const char *swipe_long[] = { "sweettouch", "swipe", "0", "0", "375", "812", "60001" };
	const char *swipe_bad[] = { "sweettouch", "swipe", "0", "0", "375", "812", "x" };
	const char *unknown[] = { "sweettouch", "drag", "0", "0", "1", "1", "10" };

	memset(&plan, 0x5a, sizeof(plan));
	CHECK(sweettouch_plan_from_args(4, tap, &plan) == SWEETTOUCH_OK,
	    "tap accepted");
	CHECK(plan.command == SWEETTOUCH_TAP && plan.count == 2u,
	    "tap has two events");
	CHECK(plan.events[0].type == SWEETTOUCH_DOWN &&
	    plan.events[0].x == 187u && plan.events[0].y == 680u &&
	    plan.events[1].type == SWEETTOUCH_UP &&
	    plan.events[1].x == 187u && plan.events[1].y == 680u,
	    "tap down/up at same coordinates");
	CHECK(plan_delay_sum(&plan) == SWEETTOUCH_FRAME_MS,
	    "tap dwell sums to one frame");
	CHECK(sweettouch_plan_from_args(4, tap_edges, &plan) == SWEETTOUCH_OK &&
	    plan.events[0].x == 375u && plan.events[0].y == 812u,
	    "inclusive edge coordinates accepted");
	sentinel = plan;
	memset(&plan, 0x5a, sizeof(plan));
	sentinel = plan;
	CHECK(sweettouch_plan_from_args(4, tap_bad_x, &plan) == SWEETTOUCH_ERR_RANGE &&
	    memcmp(&plan, &sentinel, sizeof(plan)) == 0,
	    "reject x > 375 without modifying plan");
	CHECK(sweettouch_plan_from_args(4, tap_bad_y, &plan) == SWEETTOUCH_ERR_RANGE,
	    "reject y > 812");
	CHECK(sweettouch_plan_from_args(4, tap_neg, &plan) == SWEETTOUCH_ERR_ARGUMENT,
	    "reject negative coordinate");
	CHECK(sweettouch_plan_from_args(3, tap_missing, &plan) == SWEETTOUCH_ERR_USAGE,
	    "reject missing tap coordinate");
	CHECK(sweettouch_plan_from_args(5, tap_extra, &plan) == SWEETTOUCH_ERR_USAGE,
	    "reject extra tap argument");

	CHECK(sweettouch_plan_from_args(7, swipe, &plan) == SWEETTOUCH_OK,
	    "swipe accepted");
	CHECK(plan.command == SWEETTOUCH_SWIPE && plan.duration_ms == 300u &&
	    plan.count == 18u,
	    "300 ms swipe yields 16 steps + endpoints");
	CHECK(plan.events[0].type == SWEETTOUCH_DOWN &&
	    plan.events[0].x == 187u && plan.events[0].y == 680u &&
	    plan.events[0].delay_ms == 0u,
	    "swipe starts with down at origin");
	CHECK(plan.events[plan.count - 1u].type == SWEETTOUCH_UP &&
	    plan.events[plan.count - 1u].x == 187u &&
	    plan.events[plan.count - 1u].y == 260u,
	    "swipe ends with up at destination");
	CHECK(plan_delay_sum(&plan) == 300u,
	    "swipe delays sum to requested duration");
	for (uint32_t i = 1u; i < plan.count; i++) {
		CHECK(plan.events[i].x == 187u, "vertical swipe keeps x");
		CHECK(plan.events[i].y <= plan.events[i - 1u].y,
		    "vertical swipe moves monotonically");
		CHECK(plan.events[i].y >= 260u && plan.events[i].y <= 680u,
		    "interpolated point stays within endpoints");
	}
	CHECK(sweettouch_plan_from_args(7, swipe_short, &plan) == SWEETTOUCH_OK &&
	    plan.duration_ms == 1u && plan.count == 3u && plan_delay_sum(&plan) == 1u,
	    "short swipe clamps to 2 steps and preserves duration");
	CHECK(sweettouch_plan_from_args(7, swipe_zero, &plan) == SWEETTOUCH_ERR_RANGE,
	    "reject zero duration");
	CHECK(sweettouch_plan_from_args(7, swipe_long, &plan) == SWEETTOUCH_ERR_RANGE,
	    "reject duration above max");
	CHECK(sweettouch_plan_from_args(7, swipe_bad, &plan) == SWEETTOUCH_ERR_ARGUMENT,
	    "reject non-numeric duration");
	CHECK(sweettouch_plan_from_args(7, unknown, &plan) == SWEETTOUCH_ERR_USAGE,
	    "reject unknown command");
	CHECK(sweettouch_normalized_x(0u) == 0.0 && sweettouch_normalized_x(375u) == 1.0 &&
	    sweettouch_normalized_y(812u) == 1.0,
	    "normalized endpoints");
	CHECK(fabs(sweettouch_normalized_x(187u) - 187.0 / 375.0) < 1e-12,
	    "normalized x scaling");
}

static void
test_sweetreboot(void)
{
	enum sweetreboot_mode mode = SWEETREBOOT_MODE_RECOVERY;
	enum sweetreboot_mode sentinel = mode;
	const char *normal[] = { "sweetreboot", "normal" };
	const char *bootloader[] = { "sweetreboot", "bootloader" };
	const char *recovery[] = { "sweetreboot", "recovery" };
	const char *fastboot[] = { "sweetreboot", "fastboot" };
	const char *upper[] = { "sweetreboot", "FASTBOOT" };
	const char *unknown[] = { "sweetreboot", "boot" };
	const char *missing[] = { "sweetreboot" };
	const char *extra[] = { "sweetreboot", "normal", "x" };

	CHECK(sweetreboot_parse_args(2, normal, &mode) == SWEETREBOOT_OK &&
	    mode == SWEETREBOOT_MODE_NORMAL, "normal mode");
	CHECK(sweetreboot_parse_args(2, bootloader, &mode) == SWEETREBOOT_OK &&
	    mode == SWEETREBOOT_MODE_BOOTLOADER, "bootloader mode");
	CHECK(sweetreboot_parse_args(2, recovery, &mode) == SWEETREBOOT_OK &&
	    mode == SWEETREBOOT_MODE_RECOVERY, "recovery mode");
	CHECK(sweetreboot_parse_args(2, fastboot, &mode) == SWEETREBOOT_OK &&
	    mode == SWEETREBOOT_MODE_BOOTLOADER &&
	    strcmp(sweetreboot_mode_name(mode), "bootloader") == 0,
	    "fastboot aliases bootloader and reports canonical kernel string");
	mode = sentinel;
	CHECK(sweetreboot_parse_args(2, upper, &mode) == SWEETREBOOT_ERR_UNKNOWN_MODE &&
	    mode == sentinel, "reject uppercase mode without modifying output");
	CHECK(sweetreboot_parse_args(2, unknown, &mode) == SWEETREBOOT_ERR_UNKNOWN_MODE,
	    "reject unknown mode");
	CHECK(sweetreboot_parse_args(1, missing, &mode) == SWEETREBOOT_ERR_USAGE,
	    "reject missing mode");
	CHECK(sweetreboot_parse_args(3, extra, &mode) == SWEETREBOOT_ERR_USAGE,
	    "reject extra argument");
	CHECK(sweetreboot_mode_name(SWEETREBOOT_MODE_RECOVERY) != NULL &&
	    sweetreboot_mode_name((enum sweetreboot_mode)99) == NULL,
	    "mode name rejects invalid enum");
}

static void
test_sweetdhcp_core(void)
{
	char iface[SWEETDHCP_INTERFACE_MAX + 1u];
	char iface_sentinel[SWEETDHCP_INTERFACE_MAX + 1u];
	const char *no_arg[] = { "sweetdhcp" };
	const char *en0[] = { "sweetdhcp", "en0" };
	const char *ue0[] = { "sweetdhcp", "ue0" };
	const char *bad_if[] = { "sweetdhcp", "en/0" };
	const char *long_if[] = { "sweetdhcp", "abcdefghijklmnop" };
	const char *dash_if[] = { "sweetdhcp", "-en0" };
	const char *extra[] = { "sweetdhcp", "en0", "extra" };
	uint8_t plist[SWEETDHCP_CONFIG_PLIST_SIZE];
	size_t plist_len = 0;
	uint8_t request[SWEETDHCP_REQUEST_SIZE];
	size_t request_len = 0;
	uint8_t reply[SWEETDHCP_REPLY_SIZE];
	struct sweetdhcp_reply parsed;
	struct sweetdhcp_reply reply_sentinel;
	uint8_t fake_plist[SWEETDHCP_CONFIG_PLIST_SIZE];
	const uint64_t plist_addr = (uint64_t)(uintptr_t)fake_plist;

	memset(iface, 0x7f, sizeof(iface));
	CHECK(sweetdhcp_parse_args(1, no_arg, iface) == SWEETDHCP_OK &&
	    strcmp(iface, "en0") == 0, "default interface en0");
	CHECK(sweetdhcp_parse_args(2, en0, iface) == SWEETDHCP_OK &&
	    strcmp(iface, "en0") == 0, "explicit interface en0");
	CHECK(sweetdhcp_parse_args(2, ue0, iface) == SWEETDHCP_OK &&
	    strcmp(iface, "ue0") == 0, "explicit interface ue0");
	memcpy(iface_sentinel, iface, sizeof(iface));
	CHECK(sweetdhcp_parse_args(2, bad_if, iface) == SWEETDHCP_ERR_ARGUMENT &&
	    memcmp(iface, iface_sentinel, sizeof(iface)) == 0,
	    "reject slash in interface without modifying output");
	CHECK(sweetdhcp_parse_args(2, long_if, iface) == SWEETDHCP_ERR_ARGUMENT,
	    "reject 16-char interface");
	CHECK(sweetdhcp_parse_args(2, dash_if, iface) == SWEETDHCP_ERR_ARGUMENT,
	    "reject option-like interface");
	CHECK(sweetdhcp_parse_args(3, extra, iface) == SWEETDHCP_ERR_USAGE,
	    "reject extra argument");
	CHECK(strcmp(sweetdhcp_status_name(0), "success") == 0 &&
	    strcmp(sweetdhcp_status_name(2), "no such interface") == 0 &&
	    strcmp(sweetdhcp_status_name(7), "not supported") == 0 &&
	    strcmp(sweetdhcp_status_name(99), "unknown") == 0,
	    "status name mapping");

	plist_len = 123u;
	CHECK(sweetdhcp_build_config_plist(plist, sizeof(plist) - 1u, &plist_len) ==
	    SWEETDHCP_ERR_BUFFER && plist_len == 123u,
	    "reject short plist buffer without modifying out_len");
	CHECK(sweetdhcp_build_config_plist(plist, sizeof(plist), &plist_len) ==
	    SWEETDHCP_OK && plist_len == SWEETDHCP_CONFIG_PLIST_SIZE,
	    "build config plist");
	CHECK(memcmp(plist, "bplist00", 8u) == 0,
	    "plist magic bplist00");
	CHECK(plist[8] == 0xd1u && plist[9] == 0x01u && plist[10] == 0x02u,
	    "single-entry dict object");
	CHECK(plist[11] == 0x5cu && memcmp(&plist[12], "ConfigMethod", 12u) == 0,
	    "ConfigMethod key object");
	CHECK(plist[24] == 0x54u && memcmp(&plist[25], "DHCP", 4u) == 0,
	    "DHCP value object");
	CHECK(plist[29] == 8u && plist[30] == 11u && plist[31] == 24u,
	    "offset table entries");
	CHECK(plist[38] == 1u && plist[39] == 1u &&
	    plist[47] == 3u && plist[63] == 29u,
	    "trailer sizes/count/table offset");

	request_len = 999u;
	CHECK(sweetdhcp_build_set_service_request(request, sizeof(request) - 1u,
	    &request_len, "en0", plist_addr, 64u, 0x1111u, 0x2222u) ==
	    SWEETDHCP_ERR_BUFFER && request_len == 999u,
	    "reject short request buffer");
	CHECK(sweetdhcp_build_set_service_request(request, sizeof(request),
	    &request_len, "en0", plist_addr, 64u, 0x1111u, 0x2222u) ==
	    SWEETDHCP_OK && request_len == SWEETDHCP_REQUEST_SIZE,
	    "build setservice request");
	CHECK(request[0] == 0x13u && request[1] == 0x15u &&
	    request[2] == 0x00u && request[3] == 0x80u,
	    "complex MACH_MSGH_BITS with COPY_SEND/MAKE_SEND_ONCE");
	CHECK(request[4] == 72u && request[5] == 0u && request[6] == 0u &&
	    request[7] == 0u, "request msgh_size 72");
	CHECK(request[8] == 0x11u && request[9] == 0x11u &&
	    request[12] == 0x22u && request[13] == 0x22u,
	    "remote and local ports little-endian");
	CHECK(request[20] == 0x2bu && request[21] == 0x4eu &&
	    request[22] == 0x00u && request[23] == 0x00u,
	    "routine id 20011");
	CHECK(request[24] == 1u && request[25] == 0u,
	    "one descriptor");
	CHECK((uint64_t)request[28] == (plist_addr & 0xffu) &&
	    ((uint64_t)request[28] | ((uint64_t)request[29] << 8) |
	    ((uint64_t)request[30] << 16) | ((uint64_t)request[31] << 24) |
	    ((uint64_t)request[32] << 32) | ((uint64_t)request[33] << 40) |
	    ((uint64_t)request[34] << 48) | ((uint64_t)request[35] << 56)) == plist_addr,
	    "OOL address pointer");
	CHECK(request[36] == 0u && request[37] == 1u &&
	    request[38] == 0u && request[39] == 1u,
	    "OOL descriptor copy/type fields");
	CHECK(request[40] == 64u && request[44] == 0u &&
	    request[48] == 1u && request[51] == 0u,
	    "OOL size and NDR record");
	CHECK(memcmp(&request[52], "en0", 4u) == 0 &&
	    request[52] == 'e' && request[53] == 'n' && request[54] == '0' &&
	    request[55] == 0u, "interface name NUL padded");
	CHECK(request[68] == 64u && request[69] == 0u,
	    "method_length mirrors plist length");
	request_len = 0u;
	CHECK(sweetdhcp_build_set_service_request(request, sizeof(request),
	    &request_len, "en/0", plist_addr, 64u, 1u, 2u) ==
	    SWEETDHCP_ERR_ARGUMENT, "reject invalid interface in request");
	CHECK(sweetdhcp_build_set_service_request(request, sizeof(request),
	    &request_len, "en0", 0u, 64u, 1u, 2u) == SWEETDHCP_ERR_ARGUMENT,
	    "reject null plist address");
	CHECK(sweetdhcp_build_set_service_request(request, sizeof(request),
	    &request_len, "en0", plist_addr, 0u, 1u, 2u) == SWEETDHCP_ERR_ARGUMENT,
	    "reject zero plist length");

	memset(reply, 0, sizeof(reply));
	reply[4] = (uint8_t)SWEETDHCP_REPLY_SIZE;
	reply[32] = 0u;
	memcpy(&reply[36], "en0", 3u);
	reply[164] = 0u;
	memset(&parsed, 0xa5, sizeof(parsed));
	reply_sentinel = parsed;
	CHECK(sweetdhcp_parse_set_service_reply(reply, sizeof(reply) - 1u, &parsed) ==
	    SWEETDHCP_ERR_BUFFER &&
	    memcmp(&parsed, &reply_sentinel, sizeof(parsed)) == 0,
	    "reject short reply without modifying output");
	CHECK(sweetdhcp_parse_set_service_reply(reply, sizeof(reply), &parsed) ==
	    SWEETDHCP_OK && parsed.result == 0 && parsed.status == 0 &&
	    strcmp(parsed.service, "en0") == 0,
	    "parse successful reply");
	reply[164] = 7u;
	CHECK(sweetdhcp_parse_set_service_reply(reply, sizeof(reply), &parsed) ==
	    SWEETDHCP_OK && parsed.status == 7, "parse status code");
	reply[4] = 200u;
	CHECK(sweetdhcp_parse_set_service_reply(reply, sizeof(reply), &parsed) ==
	    SWEETDHCP_ERR_BUFFER, "reject msgh_size below 168");
	reply[4] = 2u;
	CHECK(sweetdhcp_parse_set_service_reply(reply, sizeof(reply), &parsed) ==
	    SWEETDHCP_ERR_BUFFER, "reject msgh_size larger than buffer");
	memset(&reply[36], 'x', SWEETDHCP_SERVICE_FIELD_SIZE);
	reply[4] = (uint8_t)SWEETDHCP_REPLY_SIZE;
	CHECK(sweetdhcp_parse_set_service_reply(reply, sizeof(reply), &parsed) ==
	    SWEETDHCP_OK && strlen(parsed.service) == SWEETDHCP_SERVICE_FIELD_SIZE,
	    "unterminated service field is bounded and NUL terminated");
}

static void
test_sweetdhcp_dhcpv4(void)
{
	uint8_t packet[SWEETDHCP_DHCP_MAX_PACKET];
	size_t packet_len = 0;
	const uint8_t chaddr[6] = { 0x02, 0x00, 0x00, 0x00, 0x00, 0x01 };
	const uint8_t requested_ip[4] = { 192, 168, 5, 56 };
	const uint8_t server_id[4] = { 192, 168, 5, 1 };
	const uint8_t zero_ip[4] = { 0, 0, 0, 0 };
	struct sweetdhcp_dhcp_reply reply;
	struct sweetdhcp_dhcp_reply reply_sentinel;
	uint8_t offer[512];
	size_t off;

	packet_len = 123u;
	CHECK(sweetdhcp_build_dhcp_discover(packet, sizeof(packet), 0u, chaddr,
	    &packet_len) == SWEETDHCP_DHCP_ERR_ARGUMENT && packet_len == 123u,
	    "discover rejects zero xid without modifying out_len");
	CHECK(sweetdhcp_build_dhcp_discover(packet, 240u, 0x12345678u, chaddr,
	    &packet_len) == SWEETDHCP_DHCP_ERR_BUFFER,
	    "discover rejects short buffer");
	CHECK(sweetdhcp_build_dhcp_discover(packet, sizeof(packet), 0x12345678u,
	    chaddr, &packet_len) == SWEETDHCP_DHCP_OK && packet_len == 251u,
	    "discover packet length 251");
	CHECK(packet[0] == 1u && packet[1] == 1u && packet[2] == 6u &&
	    packet[3] == 0u, "discover header op/htype/hlen/hops");
	CHECK(packet[4] == 0x12u && packet[5] == 0x34u &&
	    packet[6] == 0x56u && packet[7] == 0x78u,
	    "discover xid big-endian");
	CHECK(packet[10] == 0x80u && packet[11] == 0x00u,
	    "discover broadcast flag");
	CHECK(memcmp(&packet[28], chaddr, 6u) == 0, "discover chaddr");
	CHECK(packet[236] == 0x63u && packet[237] == 0x82u &&
	    packet[238] == 0x53u && packet[239] == 0x63u,
	    "discover magic cookie");
	CHECK(packet[240] == 53u && packet[241] == 1u && packet[242] == 1u,
	    "discover option 53=DISCOVER");
	CHECK(packet[243] == 55u && packet[244] == 5u &&
	    packet[245] == 1u && packet[246] == 3u && packet[247] == 6u &&
	    packet[248] == 51u && packet[249] == 54u,
	    "discover parameter request list");
	CHECK(packet[250] == 255u, "discover end option");

	CHECK(sweetdhcp_build_dhcp_request(packet, sizeof(packet), 0x12345678u,
	    chaddr, zero_ip, server_id, &packet_len) == SWEETDHCP_DHCP_ERR_ARGUMENT,
	    "request rejects zero requested IP");
	CHECK(sweetdhcp_build_dhcp_request(packet, sizeof(packet), 0x12345678u,
	    chaddr, requested_ip, zero_ip, &packet_len) == SWEETDHCP_DHCP_ERR_ARGUMENT,
	    "request rejects zero server id");
	CHECK(sweetdhcp_build_dhcp_request(packet, sizeof(packet), 0x12345678u,
	    chaddr, requested_ip, server_id, &packet_len) == SWEETDHCP_DHCP_OK &&
	    packet_len == 263u, "request packet length 263");
	CHECK(packet[240] == 53u && packet[241] == 1u && packet[242] == 3u,
	    "request option 53=REQUEST");
	CHECK(packet[243] == 50u && packet[244] == 4u &&
	    memcmp(&packet[245], requested_ip, 4u) == 0,
	    "request option 50 requested IP");
	CHECK(packet[249] == 54u && packet[250] == 4u &&
	    memcmp(&packet[251], server_id, 4u) == 0,
	    "request option 54 server id");

	/* Synthetic OFFER reply */
	memset(offer, 0, sizeof(offer));
	offer[0] = 2u;
	offer[1] = 1u;
	offer[2] = 6u;
	offer[4] = 0x12u;
	offer[5] = 0x34u;
	offer[6] = 0x56u;
	offer[7] = 0x78u;
	memcpy(&offer[16], requested_ip, 4u);
	offer[236] = 0x63u;
	offer[237] = 0x82u;
	offer[238] = 0x53u;
	offer[239] = 0x63u;
	off = 240u;
	offer[off++] = 53u;
	offer[off++] = 1u;
	offer[off++] = SWEETDHCP_DHCP_OFFER;
	offer[off++] = 1u;
	offer[off++] = 4u;
	offer[off++] = 255u;
	offer[off++] = 255u;
	offer[off++] = 255u;
	offer[off++] = 0u;
	offer[off++] = 3u;
	offer[off++] = 4u;
	offer[off++] = 192u;
	offer[off++] = 168u;
	offer[off++] = 5u;
	offer[off++] = 1u;
	offer[off++] = 6u;
	offer[off++] = 4u;
	offer[off++] = 8u;
	offer[off++] = 8u;
	offer[off++] = 8u;
	offer[off++] = 8u;
	offer[off++] = 51u;
	offer[off++] = 4u;
	offer[off++] = 0u;
	offer[off++] = 0u;
	offer[off++] = 0x0eu;
	offer[off++] = 0x10u;
	offer[off++] = 54u;
	offer[off++] = 4u;
	memcpy(&offer[off], server_id, 4u);
	off += 4u;
	offer[off++] = 255u;
	memset(&reply, 0xa5, sizeof(reply));
	CHECK(sweetdhcp_parse_dhcp_reply(offer, off, 0x12345678u, &reply) ==
	    SWEETDHCP_DHCP_OK, "parse synthetic OFFER");
	CHECK(reply.message_type == SWEETDHCP_DHCP_OFFER &&
	    reply.xid == 0x12345678u &&
	    memcmp(reply.yiaddr, requested_ip, 4u) == 0 &&
	    reply.has_subnet_mask && reply.subnet_mask[0] == 255u &&
	    reply.subnet_mask[3] == 0u && reply.has_router &&
	    reply.router[3] == 1u && reply.has_dns &&
	    reply.dns[0] == 8u && reply.dns[3] == 8u &&
	    reply.has_lease_time && reply.lease_time == 3600u &&
	    reply.has_server_id && memcmp(reply.server_id, server_id, 4u) == 0,
	    "OFFER fields/options decoded");
	CHECK(reply.has_server_id && reply.has_lease_time, "reply flags present");

	/* malformed / error paths */
	reply_sentinel = reply;
	CHECK(sweetdhcp_parse_dhcp_reply(offer, 239u, 0x12345678u, &reply) ==
	    SWEETDHCP_DHCP_ERR_BUFFER, "reject short DHCP reply");
	offer[236] = 0u;
	CHECK(sweetdhcp_parse_dhcp_reply(offer, off, 0x12345678u, &reply) ==
	    SWEETDHCP_DHCP_ERR_MALFORMED, "reject wrong magic cookie");
	offer[236] = 0x63u;
	CHECK(sweetdhcp_parse_dhcp_reply(offer, off, 0x87654321u, &reply) ==
	    SWEETDHCP_DHCP_ERR_MALFORMED &&
	    memcmp(&reply, &reply_sentinel, sizeof(reply)) == 0,
	    "reject xid mismatch without modifying output");
	offer[0] = 1u;
	CHECK(sweetdhcp_parse_dhcp_reply(offer, off, 0x12345678u, &reply) ==
	    SWEETDHCP_DHCP_ERR_MALFORMED, "reject BOOTREQUEST as reply");
	offer[0] = 2u;
	CHECK(sweetdhcp_parse_dhcp_reply(offer, SWEETDHCP_DHCP_MAX_PACKET + 1u,
	    0x12345678u, &reply) == SWEETDHCP_DHCP_ERR_BUFFER,
	    "reject oversized DHCP reply");
	CHECK(sweetdhcp_parse_dhcp_reply(offer, off, 0x12345678u, &reply) ==
	    SWEETDHCP_DHCP_OK, "reparse valid OFFER");
	offer[off - 1u] = 0u;
	offer[off - 2u] = 0u;
	CHECK(sweetdhcp_parse_dhcp_reply(offer, off, 0x12345678u, &reply) ==
	    SWEETDHCP_DHCP_ERR_MALFORMED, "reject option list without end marker");
	CHECK(sweetdhcp_parse_dhcp_reply(offer, 242u, 0x12345678u, &reply) ==
	    SWEETDHCP_DHCP_ERR_MALFORMED,
	    "reject truncated option length");
	for (size_t i = 240u; i < sizeof(offer); i++) {
		offer[i] = 0u;
	}
	offer[240] = 53u;
	offer[241] = 1u;
	offer[242] = SWEETDHCP_DHCP_OFFER;
	offer[243] = 255u;
	CHECK(sweetdhcp_parse_dhcp_reply(offer, 244u, 0x12345678u, &reply) ==
	    SWEETDHCP_DHCP_OK && reply.message_type == SWEETDHCP_DHCP_OFFER &&
	    !reply.has_router && !reply.has_dns && !reply.has_lease_time &&
	    !reply.has_server_id && !reply.has_subnet_mask,
	    "minimal reply clears absent optional fields");
	offer[240] = 53u;
	offer[241] = 2u;
	offer[242] = 2u;
	offer[243] = 0u;
	offer[244] = 255u;
	CHECK(sweetdhcp_parse_dhcp_reply(offer, 245u, 0x12345678u, &reply) ==
	    SWEETDHCP_DHCP_ERR_MALFORMED, "reject option 53 with bad length");
	offer[240] = 51u;
	offer[241] = 3u;
	offer[242] = 0u;
	offer[243] = 0u;
	offer[244] = 0u;
	offer[245] = 255u;
	CHECK(sweetdhcp_parse_dhcp_reply(offer, 246u, 0x12345678u, &reply) ==
	    SWEETDHCP_DHCP_ERR_MALFORMED,
	    "reject bad lease option length");
}

int
main(void)
{
	test_util();
	test_fbsopen();
	test_sbswake();
	test_sweettouch();
	test_sweetreboot();
	test_sweetdhcp_core();
	test_sweetdhcp_dhcpv4();
	if (failures != 0u) {
		printf("tools_host: FAIL (%u/%u checks failed)\n", failures, checks);
		return 1;
	}
	printf("tools_host: PASS (%u checks)\n", checks);
	return 0;
}
