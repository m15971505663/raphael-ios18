#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Standalone C11 host test entry for boot/device stage1 planning (T-M1-23):
# stage0 parser -> UEFI runtime memory map -> boot/menu -> boot/darwin XNU
# boot_args -> mock XNU jump.
set -eu

case "$0" in
    */*) script_dir=${0%/*} ;;
    *) script_dir=. ;;
esac
root=$(CDPATH= cd -- "$script_dir/../.." && pwd)
out_dir=${1:-"$root/artifacts/boot-device"}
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
    echo "boot/device: no C compiler found (tried clang, gcc, cc; set CC)" >&2
    exit 2
fi

mkdir -p "$out_dir"
exe="$out_dir/device_host"
"$cc_bin" -std=c11 -Wall -Wextra -Werror -O2 -fno-builtin \
    -I"$root/boot/common/include" \
    -I"$root/boot/stage0/include" \
    -I"$root/boot/menu/include" \
    -I"$root/boot/darwin/include" \
    -I"$root/boot/uefi/include" \
    -I"$root/boot/device/include" \
    "$root/boot/device/src/device_plan.c" \
    "$root/boot/stage0/src/stage0.c" \
    "$root/boot/menu/src/boot_menu.c" \
    "$root/boot/darwin/src/darwin.c" \
    "$root/boot/darwin/src/darwin_xnu.c" \
    "$root/boot/uefi/src/uefi_mem.c" \
    "$root/boot/uefi/src/uefi_memory.c" \
    "$root/boot/uefi/src/uefi_device_path.c" \
    "$root/boot/uefi/src/uefi_handle.c" \
    "$root/boot/uefi/src/uefi_runtime.c" \
    "$root/boot/device/tests/test_device.c" \
    -o "$exe"
"$exe"
