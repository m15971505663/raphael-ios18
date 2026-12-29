#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Repeatable aarch64-none-elf linked device boot-chain build (T-M1-23).
# Usage: ./boot/device/build.sh [output-dir] --image-base 0x80080000
# Default output: artifacts/boot-device (gitignored).
set -eu

case "$0" in
    */*) script_dir=${0%/*} ;;
    *) script_dir=. ;;
esac
root=$(CDPATH= cd -- "$script_dir/../.." && pwd)
out_dir="$root/artifacts/boot-device"
if [ $# -gt 0 ]; then
    case "$1" in
        -*)
            ;;
        *)
            out_dir=$1
            shift
            ;;
    esac
fi

python_bin=${PYTHON:-}
if [ -z "$python_bin" ]; then
    for candidate in python3 python; do
        if command -v "$candidate" >/dev/null 2>&1; then
            python_bin=$candidate
            break
        fi
    done
fi
if [ -z "$python_bin" ]; then
    echo "boot/device: no python interpreter found (set PYTHON)" >&2
    exit 2
fi

exec "$python_bin" "$root/boot/device/build.py" \
    --root "$root" --output "$out_dir" "$@"
