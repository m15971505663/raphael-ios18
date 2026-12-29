#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Host tests for Safari/WebContent clean-room fixes (no SDK/device/network).
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/../../.." && pwd)
cd "$root"
exec python3 -m unittest tests/test_userland_safari.py -v
