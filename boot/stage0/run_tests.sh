#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Standalone C11 host test entry for boot/common contract + boot/stage0.
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
out_dir=${1:-"$root/artifacts/boot-stage0"}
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
    echo "boot/stage0: no C compiler found (tried clang, gcc, cc; set CC)" >&2
    exit 2
fi

mkdir -p "$out_dir"
exe="$out_dir/stage0_host"
"$cc_bin" -std=c11 -Wall -Wextra -Werror -O2 \
    -I"$root/boot/common/include" \
    -I"$root/boot/stage0/include" \
    "$root/boot/stage0/src/stage0.c" \
    "$root/boot/stage0/tests/test_stage0.c" \
    -o "$exe"
"$exe"
