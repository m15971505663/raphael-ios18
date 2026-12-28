#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Standalone C11 host test entry for boot/common contract + boot/menu +
# boot/darwin handoff logic.
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
out_dir=${1:-"$root/artifacts/boot-darwin"}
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
    echo "boot/darwin: no C compiler found (tried clang, gcc, cc; set CC)" >&2
    exit 2
fi

mkdir -p "$out_dir"
exe="$out_dir/darwin_host"
"$cc_bin" -std=c11 -Wall -Wextra -Werror -O2 -fno-builtin \
    -I"$root/boot/common/include" \
    -I"$root/boot/menu/include" \
    -I"$root/boot/darwin/include" \
    "$root/boot/menu/src/boot_menu.c" \
    "$root/boot/darwin/src/darwin.c" \
    "$root/boot/darwin/src/darwin_xnu.c" \
    "$root/boot/darwin/tests/test_darwin.c" \
    -o "$exe"
"$exe"
