#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Standalone C11 host test entry for the boot-chain end-to-end harness:
# stage0 -> boot/menu -> boot/darwin -> mock XNU entry.
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
out_dir=${1:-"$root/artifacts/boot-e2e"}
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
    echo "boot/e2e: no C compiler found (tried clang, gcc, cc; set CC)" >&2
    exit 2
fi

mkdir -p "$out_dir"
exe="$out_dir/e2e_host"
"$cc_bin" -std=c11 -Wall -Wextra -Werror -O2 -fno-builtin \
    -I"$root/boot/common/include" \
    -I"$root/boot/stage0/include" \
    -I"$root/boot/menu/include" \
    -I"$root/boot/darwin/include" \
    "$root/boot/stage0/src/stage0.c" \
    "$root/boot/menu/src/boot_menu.c" \
    "$root/boot/darwin/src/darwin.c" \
    "$root/boot/e2e/tests/test_e2e.c" \
    -o "$exe"
"$exe"
