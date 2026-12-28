#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Standalone C11 host test entry for boot/common contract + boot/uefi.
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
out_dir=${1:-"$root/artifacts/boot-uefi"}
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
    echo "boot/uefi: no C compiler found (tried clang, gcc, cc; set CC)" >&2
    exit 2
fi

mkdir -p "$out_dir"
exe="$out_dir/uefi_host"
"$cc_bin" -std=c11 -Wall -Wextra -Werror -O2 -fno-builtin \
    -I"$root/boot/common/include" \
    -I"$root/boot/uefi/include" \
    "$root/boot/uefi/src/uefi_mem.c" \
    "$root/boot/uefi/src/uefi_memory.c" \
    "$root/boot/uefi/src/uefi_device_path.c" \
    "$root/boot/uefi/src/uefi_handle.c" \
    "$root/boot/uefi/src/uefi_block.c" \
    "$root/boot/uefi/src/uefi_fat.c" \
    "$root/boot/uefi/src/uefi_console.c" \
    "$root/boot/uefi/src/uefi_input.c" \
    "$root/boot/uefi/src/uefi_timer.c" \
    "$root/boot/uefi/src/uefi_runtime.c" \
    "$root/boot/uefi/tests/test_uefi.c" \
    -o "$exe"
"$exe"
