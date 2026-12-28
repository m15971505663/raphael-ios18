#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Repeatable aarch64-none-elf freestanding build for boot/darwin (T-M1-08/T-M1-18).
# Outputs go to a gitignored directory (default artifacts/boot-darwin).
set -eu

root=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
out_dir=${1:-"$root/artifacts/boot-darwin"}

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
    echo "boot/darwin: no clang found (tried clang, clang-18; set CC)" >&2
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
    echo "boot/darwin: no lld linker found (tried ld.lld, ld.lld-18, lld; set LD)" >&2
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
    echo "boot/darwin: no nm found (tried llvm-nm, nm; set NM)" >&2
    exit 2
fi

mkdir -p "$out_dir"

# Freestanding C flags matching boot/stage0 and boot/uefi: no libc/builtins,
# no stack protector, no unwind tables, no FP/SIMD registers, warnings as
# errors, explicit little-endian aarch64-none-elf target.
"$cc_bin" --target=aarch64-none-elf -std=c11 -Wall -Wextra -Werror -O2 \
    -ffreestanding -fno-builtin -fno-stack-protector \
    -fno-asynchronous-unwind-tables -mgeneral-regs-only \
    -I"$root/boot/common/include" -I"$root/boot/menu/include" \
    -I"$root/boot/darwin/include" \
    -c "$root/boot/darwin/src/darwin.c" -o "$out_dir/darwin.o"
"$cc_bin" --target=aarch64-none-elf -std=c11 -Wall -Wextra -Werror -O2 \
    -ffreestanding -fno-builtin -fno-stack-protector \
    -fno-asynchronous-unwind-tables -mgeneral-regs-only \
    -I"$root/boot/common/include" -I"$root/boot/menu/include" \
    -I"$root/boot/darwin/include" \
    -c "$root/boot/darwin/src/darwin_xnu.c" -o "$out_dir/darwin_xnu.o"
"$cc_bin" --target=aarch64-none-elf -std=c11 -Wall -Wextra -Werror -O2 \
    -ffreestanding -fno-builtin -fno-stack-protector \
    -fno-asynchronous-unwind-tables -mgeneral-regs-only \
    -I"$root/boot/common/include" -I"$root/boot/menu/include" \
    -I"$root/boot/darwin/include" \
    -c "$root/boot/darwin/src/darwin_arch_glue.c" \
    -o "$out_dir/darwin_arch_glue.o"
"$cc_bin" --target=aarch64-none-elf -fno-asynchronous-unwind-tables \
    -I"$root/boot/darwin/include" \
    -c "$root/boot/darwin/arch/aarch64/jump.S" -o "$out_dir/jump.o"

# Partial link into one relocatable object for later boot-chain integration.
"$ld_bin" -m aarch64elf -r --fatal-warnings \
    "$out_dir/darwin.o" "$out_dir/darwin_xnu.o" \
    "$out_dir/darwin_arch_glue.o" "$out_dir/jump.o" \
    -o "$out_dir/raphael_darwin.o"

undefined=$("$nm_bin" --undefined-only "$out_dir/raphael_darwin.o" 2>/dev/null || true)
if [ -n "$undefined" ]; then
    echo "boot/darwin: combined object has undefined symbols:" >&2
    echo "$undefined" >&2
    exit 1
fi

if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$out_dir/darwin.o" "$out_dir/darwin_xnu.o" \
        "$out_dir/darwin_arch_glue.o" "$out_dir/jump.o" \
        "$out_dir/raphael_darwin.o"
fi
