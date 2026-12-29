#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
# Repeatable aarch64-none-elf freestanding build for boot/stage0 (T-M1-06).
# Outputs go to a gitignored directory (default artifacts/boot-stage0).
# Requires only clang, lld and python3 (no objcopy/nm dependency; nm check is
# optional when available).
set -eu

case "$0" in
    */*) script_dir=${0%/*} ;;
    *) script_dir=. ;;
esac
root=$(CDPATH= cd -- "$script_dir/../.." && pwd)
out_dir=${1:-"$root/artifacts/boot-stage0"}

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
    echo "boot/stage0: no clang found (tried clang, clang-18; set CC)" >&2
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
    echo "boot/stage0: no lld linker found (tried ld.lld, ld.lld-18, lld; set LD)" >&2
    exit 2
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
    echo "boot/stage0: no python interpreter found (tried python3, python; set PYTHON)" >&2
    exit 2
fi

"$python_bin" -c 'import os, sys; os.makedirs(sys.argv[1], exist_ok=True)' "$out_dir"

# Freestanding C flags: no libc/builtins, no stack protector, no unwind tables,
# no FP/SIMD registers (ABL may enter with FP/SIMD unavailable), strict
# warnings as errors, explicit little-endian aarch64-none-elf target.
"$cc_bin" --target=aarch64-none-elf -std=c11 -Wall -Wextra -Werror -O2 \
    -ffreestanding -fno-builtin -fno-stack-protector \
    -fno-asynchronous-unwind-tables -mgeneral-regs-only \
    -I"$root/boot/common/include" -I"$root/boot/stage0/include" \
    -c "$root/boot/stage0/src/stage0.c" -o "$out_dir/stage0.o"
"$cc_bin" --target=aarch64-none-elf -std=c11 -Wall -Wextra -Werror -O2 \
    -ffreestanding -fno-builtin -fno-stack-protector \
    -fno-asynchronous-unwind-tables -mgeneral-regs-only \
    -I"$root/boot/common/include" -I"$root/boot/stage0/include" \
    -c "$root/boot/stage0/src/stage0_main.c" -o "$out_dir/stage0_main.o"
"$cc_bin" --target=aarch64-none-elf -fno-asynchronous-unwind-tables \
    -I"$root/boot/stage0/include" \
    -c "$root/boot/stage0/arch/aarch64/entry.S" -o "$out_dir/entry.o"
"$cc_bin" --target=aarch64-none-elf -fno-asynchronous-unwind-tables \
    -I"$root/boot/stage0/include" \
    -c "$root/boot/stage0/arch/aarch64/jump.S" -o "$out_dir/jump.o"

"$ld_bin" -m aarch64elf --no-undefined --fatal-warnings \
    -T "$root/boot/stage0/arch/aarch64/linker.ld" \
    -e raphael_stage0_entry \
    "$out_dir/entry.o" "$out_dir/jump.o" "$out_dir/stage0.o" \
    "$out_dir/stage0_main.o" \
    -o "$out_dir/raphael_stage0.elf"

# Pure Python ELF loadable-section extraction avoids objcopy entirely: Ubuntu
# runners may lack llvm-objcopy while x86_64 GNU objcopy cannot read AArch64.
"$python_bin" "$root/boot/stage0/elf2bin.py" \
    "$out_dir/raphael_stage0.elf" "$out_dir/raphael_stage0.bin"

nm_bin=${NM:-}
if [ -z "$nm_bin" ]; then
    for candidate in llvm-nm nm; do
        if command -v "$candidate" >/dev/null 2>&1; then
            nm_bin=$candidate
            break
        fi
    done
fi
if [ -n "$nm_bin" ]; then
    undefined=$("$nm_bin" --undefined-only "$out_dir/raphael_stage0.elf" 2>/dev/null || true)
    if [ -n "$undefined" ]; then
        echo "boot/stage0: linked image has undefined symbols:" >&2
        echo "$undefined" >&2
        exit 1
    fi
fi

if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "$out_dir/stage0.o" "$out_dir/stage0_main.o" \
        "$out_dir/entry.o" "$out_dir/jump.o" "$out_dir/raphael_stage0.elf" \
        "$out_dir/raphael_stage0.bin"
fi
