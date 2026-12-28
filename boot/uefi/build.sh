#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Repeatable aarch64-none-elf freestanding build for boot/uefi (T-M1-07).
# Outputs go to a gitignored directory (default artifacts/boot-uefi).
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
out_dir=${1:-"$root/artifacts/boot-uefi"}

cc_bin=${CC:-}
if [ -z "$cc_bin" ]; then
    for candidate in clang clang-18; do
        if command -v "$candidate" >/dev/null 2>&1; then
            cc_bin=$candidate
            break
        fi
    done
fi
if [ -z "$cc_bin" ]; then
    echo "boot/uefi: no clang found (tried clang, clang-18; set CC)" >&2
    exit 2
fi

ld_bin=${LD:-}
if [ -z "$ld_bin" ]; then
    for candidate in ld.lld ld.lld-18 lld; do
        if command -v "$candidate" >/dev/null 2>&1; then
            ld_bin=$candidate
            break
        fi
    done
fi
if [ -z "$ld_bin" ]; then
    echo "boot/uefi: no lld linker found (tried ld.lld, ld.lld-18, lld; set LD)" >&2
    exit 2
fi

nm_bin=${NM:-}
if [ -z "$nm_bin" ]; then
    for candidate in llvm-nm nm; do
        if command -v "$candidate" >/dev/null 2>&1; then
            nm_bin=$candidate
            break
        fi
    done
fi
if [ -z "$nm_bin" ]; then
    echo "boot/uefi: no nm found (tried llvm-nm, nm; set NM)" >&2
    exit 2
fi

mkdir -p "$out_dir"

sources="uefi_mem uefi_memory uefi_device_path uefi_handle uefi_block \
    uefi_fat uefi_console uefi_input uefi_timer uefi_runtime"
for name in $sources; do
    "$cc_bin" --target=aarch64-none-elf -std=c11 -Wall -Wextra -Werror -O2 \
        -ffreestanding -fno-builtin -fno-stack-protector \
        -fno-asynchronous-unwind-tables -mgeneral-regs-only \
        -I"$root/boot/common/include" -I"$root/boot/uefi/include" \
        -c "$root/boot/uefi/src/$name.c" -o "$out_dir/$name.o"
done

# Partial link into one relocatable object for later boot integration.
"$ld_bin" -m aarch64elf -r --fatal-warnings \
    "$out_dir/uefi_mem.o" \
    "$out_dir/uefi_memory.o" \
    "$out_dir/uefi_device_path.o" \
    "$out_dir/uefi_handle.o" \
    "$out_dir/uefi_block.o" \
    "$out_dir/uefi_fat.o" \
    "$out_dir/uefi_console.o" \
    "$out_dir/uefi_input.o" \
    "$out_dir/uefi_timer.o" \
    "$out_dir/uefi_runtime.o" \
    -o "$out_dir/raphael_uefi.o"

undefined=$("$nm_bin" --undefined-only "$out_dir/raphael_uefi.o" 2>/dev/null || true)
if [ -n "$undefined" ]; then
    echo "boot/uefi: combined object has undefined symbols:" >&2
    echo "$undefined" >&2
    exit 1
fi

if command -v sha256sum >/dev/null 2>&1; then
    sha256sum \
        "$out_dir/uefi_mem.o" \
        "$out_dir/uefi_memory.o" \
        "$out_dir/uefi_device_path.o" \
        "$out_dir/uefi_handle.o" \
        "$out_dir/uefi_block.o" \
        "$out_dir/uefi_fat.o" \
        "$out_dir/uefi_console.o" \
        "$out_dir/uefi_input.o" \
        "$out_dir/uefi_timer.o" \
        "$out_dir/uefi_runtime.o" \
        "$out_dir/raphael_uefi.o"
fi
