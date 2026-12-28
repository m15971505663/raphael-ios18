# boot/darwin

Minimal self-developed DarwinLoader/DarwinBoot handoff for the boot chain
(T-M1-08, `docs/ARCHITECTURE.md` 4.2, ADR-0003). It consumes the profile
selection produced by `boot/menu`, assembles deterministic canonical bootargs
from registered profile/subsystem configuration, validates the memory
map/reserved regions, transfers the ADT location/size, builds the shared
`raphael_boot_handoff_t` block and wraps the jump to the XNU entry.

No upstream DarwinBoot/UniXNU code is imported. All C sources are freestanding
C11 with no libc calls, heap allocation, MMIO, hardware retries or timing
heuristics. XNU kernel sources/patches are not modified here.

## Files

- `include/darwin.h`: freestanding C11 request/prepared structures, bootargs
  encoding contract, error semantics and compile-time layout assertions.
- `include/darwin_arch.h`: `raphael_darwin_arch_jump_xnu` declaration.
- `src/darwin.c`: pure logic (`raphael_darwin_assemble_bootargs`,
  `raphael_darwin_prepare`, `raphael_darwin_enter`).
- `src/darwin_arch_glue.c`: `raphael_darwin_boot` device glue connecting
  `raphael_darwin_enter` to the aarch64 asm jump.
- `arch/aarch64/jump.S`: `raphael_darwin_arch_jump_xnu` register shuffle and
  branch to the validated XNU entry; never returns.
- `config.py`: host generator from `boards/profiles/<name>.toml` + subsystem
  manifests `[[boot_args]]` to a deterministic `raphael_boot_config_t`
  initializer header (no board/profile data copied into C code).
- `tests/test_darwin.c`: standalone C11 host tests (`darwin_host`).
- `run_tests.sh`: host test entry (outputs to gitignored
  `artifacts/boot-darwin/`).
- `build.sh`: repeatable `aarch64-none-elf` freestanding cross-compile
  (objects + partial-linked `raphael_darwin.o`, verifies no undefined symbols;
  outputs to gitignored `artifacts/boot-darwin/`).

## Data flow and selection

`boot/menu` (`boot_menu_select`) resolves the one-shot request / default /
fallback order and produces `raphael_boot_menu_selection_t`. `boot/darwin`
only consumes that selection result and the originating `menu_config` (for the
selected profile name): it never re-selects, never silently falls back, and
contains no diagnostic switches or timing loops. The selected profile name
(`menu_config->entries[selection->primary_index].name`) must exist in the
`raphael_boot_config_t` profile list; otherwise the handoff fails with
`UNKNOWN_PROFILE`.

`config.py` is the host-side bridge from configuration truth to C:

```sh
python3 boot/darwin/config.py generate --root . \
  --output artifacts/boot-darwin/darwin_config.h
```

It reads `boards/profiles/*.toml` plus `kernel/subsystems/*/manifest.toml`
`[[boot_args]]` registrations, rejects unknown boot-args, duplicate references,
daily references to `debug-only`/`diagnostic-temp` entries, invalid boot-arg
names/values, malformed profiles/manifests and contract-bound overflow, and
emits sorted profile entries plus one model-owned raw bootargs blob. Output is
deterministic; generated headers are never committed.

## Bootargs contract

### Configuration input (`raphael_boot_config_t`)

- `version == RAPHAEL_BOOT_CONTRACT_VERSION`; `1..RAPHAEL_BOOT_MAX_PROFILES`
  unique canonical NUL-padded profile names.
- `profiles[i].bootargs_count` selects consecutive raw entries from the single
  `config.bootargs` byte range: profile 0 owns the first count entries, profile
  1 the next, etc. The total entry count must equal the sum of all profile
  counts and consume the byte range exactly.
- The byte range is a sequence of non-empty NUL-terminated entries; each entry
  is `name` (flag) or `name=value` (non-empty value). Empty bootargs must be
  encoded as `data == NULL, size == 0`; any other NULL/size combination fails.
- `name` is 1..N ASCII characters from `[A-Za-z0-9_.-]` (no whitespace, `=`,
  quote, backslash, control or non-ASCII bytes).
- `value` is printable ASCII `0x20..0x7e`; control bytes and non-ASCII bytes
  are rejected. `=` is allowed inside a value (split on the first `=`).
- Duplicate boot-arg names within one profile are rejected with
  `RAPHAEL_BOOT_ERR_DUPLICATE_ENTRY` (no first/last-wins rule). The same name
  may appear in different profiles.

### Canonical output (`raphael_boot_bootargs_t`)

- Selected profile tokens are emitted in configuration order (no sorting).
- Tokens are separated by exactly one ASCII space `0x20`; no leading/trailing
  space; output is NUL-terminated; `size` excludes the trailing NUL.
- Flag tokens emit `name`.
- Value tokens emit `name=value` when every value byte is printable ASCII
  except space `0x20`, double quote `0x22` and backslash `0x5c`. Otherwise they
  emit `name="escaped"`: `"` becomes `\"` and `\` becomes `\\`; all other
  value bytes are emitted verbatim (controls/non-ASCII already rejected).
- An empty selected profile emits an empty string (`size == 0`,
  `buffer[0] == '\0'`); capacity must still be at least 1.
- Capacity includes the trailing NUL. If the canonical string does not fit,
  assembly fails with `RAPHAEL_BOOT_ERR_INVALID_CONFIG` before writing any
  byte (no partial bootargs, no retry/truncation).

## Memory map, ADT and XNU entry

- Memory map: `version == 1`, `1..RAPHAEL_BOOT_MAX_MEMORY_REGIONS` non-NULL
  regions, `size > 0`, `kind <= RAPHAEL_BOOT_MEMORY_ADT`, `attributes == 0`,
  no `base + size` overflow and no pairwise overlap (adjacent half-open ranges
  allowed). `RESERVED` regions are validated and handed off unchanged together
  with every other input region (DarwinLoader does not allocate/modify memory).
- ADT: non-NULL base, `size > 0`, 4-byte aligned base (`boot/adt/adtlib.py`
  aligns ADT node headers/properties to 4 bytes), no overflow, and
  `[base, base + size)` completely contained in one
  `RAPHAEL_BOOT_MEMORY_ADT` region. Base/size are passed unchanged into
  `handoff.adt`.
- XNU entry: non-zero, 4-byte aligned (AArch64 instruction alignment) and
  inside a `RAPHAEL_BOOT_MEMORY_KERNEL` region with at least 4 bytes remaining.
- On success the handoff carries `version = 1`, exact
  `struct_size = sizeof(raphael_boot_handoff_t)`, the validated memory map,
  ADT base/size, `config` pointer, zero-padded `selected_profile`, and zeroed
  `reserved[]`. Prepared output carries the canonical bootargs (pointing into
  the caller buffer), token count, validated entry and zeroed reserved field.

## XNU jump wrapper (arch/asm split)

`raphael_darwin_enter` prepares into local storage and only copies/writes the
prepared block and output buffer on success; failures never invoke the jump
callback. On device `raphael_darwin_boot` calls
`raphael_darwin_arch_jump_xnu` (`arch/aarch64/jump.S`):

```text
C:   raphael_darwin_arch_jump_xnu(entry=x0, handoff=x1, bootargs=x2, size=x3)
ASM: branch to entry with
       x0 = const raphael_boot_handoff_t *handoff
       x1 = const char *canonical bootargs
       x2 = uint32_t bootargs_size
```

This is the boot-chain staging ABI for the entry jump. Mapping the handoff to
Apple's `struct boot_args` / XNU kernel-side adaptation (deviceTreeP/
deviceTreeLength/CommandLine and any kernel changes) is deferred to kernel
integration tasks; T-M1-08 deliberately does not modify XNU sources/patches.

## Error semantics

All failures return a negative `raphael_boot_result_t` and leave
`*out_prepared`, `*out_bootargs`, `*out_count` and the caller bootargs buffer
untouched (see `include/darwin.h` for the complete mapping):

- `INVALID_ARGUMENT`: NULL required pointer/fields, NULL ADT base.
- `BAD_VERSION`: menu config/selection/boot config/memory map version != 1.
- `EMPTY_CONFIG`: empty boot config profile list/menu entries.
- `DUPLICATE_ENTRY`: duplicate profile names or duplicate boot-arg names in a
  profile.
- `UNKNOWN_PROFILE`: selected menu profile absent from boot config.
- `BAD_ALIGNMENT`: misaligned prepared storage, ADT base or kernel entry.
- `OVERLAP`: overlapping memory-map regions.
- `INVALID_CONFIG`: malformed config/bootarg entries, count/blob mismatch,
  memory-map bounds/kind/attributes, ADT bounds/containment, entry outside a
  `KERNEL` region, or canonical bootargs not fitting caller capacity.

## Build and tests

```sh
./boot/darwin/run_tests.sh            # C11 host tests -> artifacts/boot-darwin/darwin_host
./boot/darwin/build.sh [output-dir]   # default artifacts/boot-darwin (gitignored)
python3 -m unittest tests/test_boot_darwin.py -v
```

`run_tests.sh` compiles with `-std=c11 -Wall -Wextra -Werror -O2
-fno-builtin` and links `boot/menu/src/boot_menu.c` for selection fixtures.
`build.sh` compiles `darwin.c`, `darwin_arch_glue.c` and `jump.S` with
`clang --target=aarch64-none-elf -std=c11 -Wall -Wextra -Werror -O2
-ffreestanding -fno-builtin -fno-stack-protector
-fno-asynchronous-unwind-tables -mgeneral-regs-only`, partial-links with
`ld.lld -m aarch64elf -r --fatal-warnings` into `raphael_darwin.o`, verifies
no undefined symbols with `nm --undefined-only`, and prints SHA256 hashes.
Outputs are gitignored and never committed; two builds are byte-identical.

C host tests cover normal/empty/ordered/quoted bootargs, exact capacity and
length expansion, duplicate/illegal characters, malformed token/blob count,
unknown profile, menu-selection integration, memory-map versions/overlap/
reserved pass-through, ADT pointer/size/alignment/region containment, XNU
entry validation, failure untouched outputs, no-jump-on-failure, jump payload
and contract layout. `tests/test_boot_darwin.py` additionally runs mutation
checks (escaping, separator, capacity, duplicates, overlap, ADT containment,
entry kind, selection priority, handoff version, failure jump), generator
tests (deterministic repository/fixture headers, generated config driving
bootargs and handoff, invalid profile/manifest rejection, CLI failure), and
reproducible cross-compile checks.

## Not in this task

- UEFI memory discovery/block/FAT (already in `boot/uefi`) and boot v2
  packaging/loading (`boot/pack`, `tools/build boot` T-M1-09).
- XNU kernel changes/patches and Apple `boot_args` bridging.
- Real-device RAM boot and runtime evidence (T-M1-09/T-M1-16).
