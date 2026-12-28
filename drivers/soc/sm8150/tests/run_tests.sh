#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Standalone C11 host integration test entry for T-M1-22 M1 bring-up:
# clock-rpmh -> platform -> cpu -> ufs -> usb -> ECM/UDP log frame.
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/../../../.." && pwd)
out_dir=${1:-"$root/artifacts/m1-bringup"}
cc_bin=${CC:-}
if [ -z "$cc_bin" ]; then
    for candidate in clang gcc cc; do
        if command -v "$candidate" >/dev/null 2>&1; then
            cc_bin=$candidate
            break
        fi
    done
fi
if [ -z "$cc_bin" ]; then
    echo "m1-bringup: no C compiler found (tried clang, gcc, cc; set CC)" >&2
    exit 2
fi

mkdir -p "$out_dir"
exe="$out_dir/m1_bringup_host"
"$cc_bin" -std=c11 -Wall -Wextra -Werror -O2 \
    -I"$root/drivers/protocol/power-policy/include" \
    -I"$root/drivers/soc/sm8150/clock-rpmh/include" \
    -I"$root/drivers/soc/sm8150/platform/include" \
    -I"$root/drivers/soc/sm8150/cpu/include" \
    -I"$root/drivers/soc/sm8150/ufs/include" \
    -I"$root/drivers/soc/sm8150/usb/include" \
    "$root/drivers/protocol/power-policy/src/power_policy.c" \
    "$root/drivers/soc/sm8150/clock-rpmh/src/sm8150_clock_rpmh.c" \
    "$root/drivers/soc/sm8150/platform/src/sm8150_platform.c" \
    "$root/drivers/soc/sm8150/cpu/src/sm8150_cpu.c" \
    "$root/drivers/soc/sm8150/ufs/src/sm8150_ufs.c" \
    "$root/drivers/soc/sm8150/usb/src/sm8150_usb.c" \
    "$root/drivers/soc/sm8150/tests/m1_bringup_host.c" \
    -o "$exe"
"$exe"
