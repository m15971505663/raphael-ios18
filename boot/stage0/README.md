# boot/stage0

Minimal ABL-loaded early entry for the self-developed boot chain (T-M1-06,
`docs/ARCHITECTURE.md` 4.2, ADR-0003). It parses the exact-size payload,
validates every bound/field, constructs the initial handoff context and jumps
to the next-stage entry (T-M1-07 UEFI). It does not touch filesystems, block
devices, displays, the kernel entry or device flash.

## Files

- `include/stage0.h`: freestanding C11 payload/context ABI, fixed-size
  little-endian `raphael_stage0_payload_header_t`, `raphael_stage0_context_t`
  and compile-time layout assertions.
- `include/stage0_arch_defs.h`: stack size/alignment shared with the asm entry.
- `include/stage0_arch.h`: next-stage jump declaration used by C glue.
- `src/stage0.c`: pure logic (`raphael_stage0_prepare`,
  `raphael_stage0_enter`); no libc calls, allocation, hardware access, timing
  or retries. Payload fields are read with explicit little-endian byte loads
  and all lengths are checked before reading beyond the header.
- `src/stage0_main.c`: freestanding C glue called by the asm entry; context
  storage lives in `.bss` (8-byte aligned) and stays live for the next stage.
- `arch/aarch64/entry.S`: freestanding aarch64 entry and static 4 KiB stack
  with failure halt loop.
- `arch/aarch64/jump.S`: shared `raphael_stage0_arch_jump` next-stage branch
  (`entry=x0, handoff=x1, request=x2`), split from `entry.S` in T-M1-23 so
  the linked `boot/device` chain can reuse the exact next-stage ABI without
  the stage0 ABL payload entry wrapper.
- `arch/aarch64/linker.ld`: linked at LMA 0 as a relocatable-layout image
  (PC-relative `adrp`/`bl`; no absolute relocations; entry at offset 0). The
  packer/loader (T-M1-09) chooses the final load address and entry offset.
- `tests/test_stage0.c`: standalone C11 host tests (`stage0_host`).
- `run_tests.sh`: host test entry (outputs to gitignored `artifacts/boot-stage0/`).
- `build.sh`: repeatable aarch64-none-elf freestanding cross-compile entry
  (outputs objects/ELF/raw binary to gitignored `artifacts/boot-stage0/`);
  depends only on clang, lld and python3 (no objcopy dependency).
- `elf2bin.py`: pure-Python deterministic ELF64 AArch64 loadable-section
  extractor used by `build.sh`; validates ELF type/machine/section bounds/
  overlap and rejects malformed input instead of writing a bad binary. Its
  output matches `llvm-objcopy -O binary` byte-for-byte on the stage0 linked
  image.
- `payload.py`: deterministic stage0 payload generator/validator (T-M1-17)
  implementing the exact little-endian header + region table layout above
  from the shared contract, with `NONE`/`PROFILE` one-shot requests,
  region/next_entry/ADT boundary validation, maximum 32 regions, endpoint
  boundaries, overlap/overflow/alignment rejection, CLI
  `generate`/`validate`, and the documented host-integration placeholder
  layout used by `boot/integrate.py` (`build_integration_payload`). Output is
  deterministic bytes; malformed input raises `PayloadError` without writing
  output.

## Payload format (little-endian, 8-byte aligned, exact size)

Header (72 bytes; `sizeof(raphael_stage0_payload_header_t)`):

| Offset | Size | Field | Constraint |
| --- | --- | --- | --- |
| 0 | 4 | `magic` | `0x31305352` ("RS01" little-endian) |
| 4 | 2 | `format_version` | `1` (`RAPHAEL_STAGE0_FORMAT_VERSION`) |
| 6 | 2 | `header_size` | must equal 72 |
| 8 | 4 | `total_size` | must equal ABL `payload_size` and `72 + 24 * region_count` |
| 12 | 4 | `flags` | must be 0 |
| 16 | 8 | `next_entry` | non-zero, 4-byte aligned; must fall inside a USABLE/RESERVED/BOOTLOADER region with >= 4 bytes remaining |
| 24 | 8 | `adt_base` | non-zero; `[adt_base, adt_base + adt_size)` must fit inside one ADT-kind region |
| 32 | 8 | `adt_size` | non-zero; `adt_base + adt_size` must not overflow |
| 40 | 24 | `request` | embedded `raphael_boot_request_t`: `version == RAPHAEL_BOOT_CONTRACT_VERSION`, `kind` NONE/PROFILE, canonical profile bytes |
| 64 | 4 | `region_count` | `1 .. RAPHAEL_BOOT_MAX_MEMORY_REGIONS` (32) |
| 68 | 4 | `reserved` | must be 0 |

Immediately after the header: `region_count` records of
`raphael_boot_memory_region_t` (24 bytes each: `base` u64, `size` u64,
`kind` u32, `attributes` u32). Each region must have `size > 0`,
`kind <= RAPHAEL_BOOT_MEMORY_ADT`, `attributes == 0`, no `base + size`
overflow, and must not overlap any other region (adjacent half-open ranges are
allowed). Trailing or missing bytes relative to the declared region count are
rejected.

One-shot request profile rules: kind `NONE` requires all 16 profile bytes to
be zero; kind `PROFILE` requires a non-empty NUL-terminated name inside the
16-byte field and all bytes after the NUL to be zero. The request is forwarded
unchanged (one-shot `PROFILE` keeps priority over the menu default and is
never downgraded silently; unknown profile resolution stays fail-closed in
`boot/menu`).

## Error semantics

Failures return `raphael_boot_result_t` and leave caller storage untouched;
`raphael_stage0_enter` never calls the jump callback on failure (the asm entry
halts in a `wfe` loop instead of silently jumping):

- `INVALID_ARGUMENT`: NULL payload/context/jump, zero payload size, invalid
  request kind or non-canonical request profile;
- `BAD_VERSION`: payload format version or request contract version mismatch;
- `BAD_ALIGNMENT`: payload base or context storage not 8-byte aligned;
- `INVALID_CONFIG`: bad magic, header_size/total_size/flags/reserved mismatch,
  truncated/extra region bytes, zero-size/unknown region kind/attributes,
  arithmetic overflow, invalid/misaligned/out-of-map `next_entry`, missing or
  out-of-region/overflowing ADT;
- `OVERLAP`: overlapping memory regions.

## Output context and next-stage ABI

`raphael_stage0_context_t` (104 bytes, 8-byte aligned):

- offset 0: `raphael_boot_handoff_t handoff` with
  `version = RAPHAEL_BOOT_CONTRACT_VERSION`,
  `struct_size = sizeof(raphael_boot_handoff_t)`, `memory_map.version = 1`,
  `memory_map.region_count`, `memory_map.regions` pointing at the validated
  payload region array, `adt.base/size` from the payload, `config = NULL`
  (filled by boot/menu later), `selected_profile` zeroed (selection happens in
  boot/menu) and `reserved[] = {0, 0}`;
- offset 72: `raphael_boot_request_t request` (validated one-shot request);
- offset 96: `next_entry` (validated next-stage entry address).

Next-stage entry ABI after `br` (see `arch/aarch64/jump.S`):

- `x0 = const raphael_boot_handoff_t *handoff`
- `x1 = const raphael_boot_request_t *request`

ABL entry ABI used by `raphael_stage0_entry`: `x0 = payload base`,
`x1 = payload size`. The first-stage image is linked at LMA 0 and is
position-independent for PC-relative references, so T-M1-09 selects the load
address/entry offset. The 4 KiB stack is one ARM64 minimum page (stage0 has no
recursion/allocation; parser context is 104 bytes) and is only a structural
minimum, not a timing/heuristic value.

## Host tests and cross-compile

```sh
./boot/stage0/run_tests.sh            # C11 host tests -> artifacts/boot-stage0/stage0_host
./boot/stage0/build.sh [output-dir]   # default artifacts/boot-stage0 (gitignored)
python3 -m unittest tests/test_boot_stage0.py -v
python3 -m unittest tests/test_boot_e2e.py -v   # payload generator + stage0->menu->darwin E2E
```

Payload generator CLI (T-M1-17; bytes deterministic, rejects malformed input):

```sh
python3 boot/stage0/payload.py generate \
  --layout-preset integration --adt-size 0x20000 \
  --request profile --profile daily --output artifacts/boot-stage0/payload.bin
python3 boot/stage0/payload.py validate artifacts/boot-stage0/payload.bin
```

Explicit layout form accepts repeatable
`--region BASE:SIZE:KIND[:ATTRIBUTES]` plus `--next-entry`, `--adt-base`,
`--adt-size`; `KIND` is `usable`/`reserved`/`bootloader`/`kernel`/`adt` or
an integer. `boot/e2e/` chains the generated payload through the real C
stage0 -> boot/menu -> boot/darwin -> mock XNU entry host harness.

`build.sh` runs (overridable via `CC`/`LD`/`PYTHON`/`NM`; only clang, lld and
python3 are required):

```sh
clang --target=aarch64-none-elf -std=c11 -Wall -Wextra -Werror -O2 \
  -ffreestanding -fno-builtin -fno-stack-protector \
  -fno-asynchronous-unwind-tables -mgeneral-regs-only \
  -Iboot/common/include -Iboot/stage0/include \
  -c boot/stage0/src/stage0.c -o artifacts/boot-stage0/stage0.o
clang --target=aarch64-none-elf -std=c11 -Wall -Wextra -Werror -O2 \
  -ffreestanding -fno-builtin -fno-stack-protector \
  -fno-asynchronous-unwind-tables -mgeneral-regs-only \
  -Iboot/common/include -Iboot/stage0/include \
  -c boot/stage0/src/stage0_main.c -o artifacts/boot-stage0/stage0_main.o
clang --target=aarch64-none-elf -fno-asynchronous-unwind-tables \
  -Iboot/stage0/include -c boot/stage0/arch/aarch64/entry.S \
  -o artifacts/boot-stage0/entry.o
clang --target=aarch64-none-elf -fno-asynchronous-unwind-tables \
  -Iboot/stage0/include -c boot/stage0/arch/aarch64/jump.S \
  -o artifacts/boot-stage0/jump.o
ld.lld -m aarch64elf --no-undefined --fatal-warnings \
  -T boot/stage0/arch/aarch64/linker.ld -e raphael_stage0_entry \
  artifacts/boot-stage0/entry.o artifacts/boot-stage0/jump.o \
  artifacts/boot-stage0/stage0.o \
  artifacts/boot-stage0/stage0_main.o -o artifacts/boot-stage0/raphael_stage0.elf
python3 boot/stage0/elf2bin.py artifacts/boot-stage0/raphael_stage0.elf \
  artifacts/boot-stage0/raphael_stage0.bin
```

The raw binary is extracted by `elf2bin.py` (not objcopy), so the build works
on Ubuntu runners that lack `llvm-objcopy` or where x86_64 GNU `objcopy`
cannot read AArch64 ELF. The script verifies there are no undefined symbols in
the linked ELF when `llvm-nm`/`nm` is available and prints SHA256 hashes when
`sha256sum` is available. Outputs are gitignored and never committed; two
builds are byte-identical. `tests/test_boot_stage0.py` runs the C tests,
freestanding no-libc/no-undefined-symbol checks, mutation checks (request
priority dropped, bounds/overlap/version disabled, failure jumping, handoff
version missing), aarch64-none-elf cross-compile reproducibility checks,
minimal-PATH/no-objcopy and failing-GNU-objcopy runner regressions,
`elf2bin.py` extraction/malformed-input tests and the stage0->menu request
priority probe; it is part of `./tools/check`.

## Not in this task

- UEFI runtime/memory map (T-M1-07) and the real-device boot/device linked
  chain stage1 planner (T-M1-23) consume the stage0 output; block/FAT/display/
  keys backends, menu config execution (T-M1-05), DarwinLoader/XNU
  jump/bootargs/ADT handoff (T-M1-08/T-M1-18), and boot image packing/load
  address integration live in their own directories.
- Real device payload/hardware behavior and RAM boot evidence: T-M1-16.
- Physical memory-map discovery is UEFI's responsibility; stage0 only
  validates the payload-delivered map and containment rules.
