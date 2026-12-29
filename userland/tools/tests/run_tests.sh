#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Host test runner for portable userland tool cores (no iOS SDK, no device).
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/../../.." && pwd)
out=${1:-"$root/artifacts/userland-tools-host"}
mkdir -p "$out"

cc_bin=${CC:-clang}
if ! command -v "$cc_bin" >/dev/null 2>&1; then
	cc_bin=gcc
fi
if ! command -v "$cc_bin" >/dev/null 2>&1; then
	echo "run_tests.sh: no C compiler found (set CC)" >&2
	exit 2
fi

"$cc_bin" -std=c11 -Wall -Wextra -Werror -O2 \
	-I"$root/userland/tools/common/include" \
	-I"$root/userland/tools/fbsopen/include" \
	-I"$root/userland/tools/sbswake/include" \
	-I"$root/userland/tools/sweettouch/include" \
	-I"$root/userland/tools/sweetreboot/include" \
	-I"$root/userland/tools/sweetdhcp/include" \
	"$root/userland/tools/common/src/raphael_tool_util.c" \
	"$root/userland/tools/fbsopen/src/fbsopen_core.c" \
	"$root/userland/tools/sbswake/src/sbswake_core.c" \
	"$root/userland/tools/sweettouch/src/sweettouch_core.c" \
	"$root/userland/tools/sweetreboot/src/sweetreboot_core.c" \
	"$root/userland/tools/sweetdhcp/src/sweetdhcp_core.c" \
	"$root/userland/tools/tests/test_tools.c" \
	-lm \
	-o "$out/tools_host"

"$out/tools_host"
