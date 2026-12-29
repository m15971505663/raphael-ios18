# boot/uefi

Minimal self-developed UEFI-like runtime environment for the boot chain
(T-M1-07, `docs/ARCHITECTURE.md` 4.2, ADR-0003). It provides the pieces needed
by the boot menu and later DarwinLoader stages: memory-map construction/query,
device-path parsing, a handle/protocol database, a read-only block-device
abstraction, FAT16/FAT32 read-only lookup/loading, and console/input/timer
callbacks plus a small runtime aggregator.

No upstream EDK2/Aloha/UniXNU/DarwinBoot code or headers are used. All sources
are freestanding C11 with no libc calls, no heap allocation, no MMIO, no
hard-coded board addresses and no timing/retry heuristics.

## Files

- `include/uefi_types.h`: status codes and `uefi_guid_t`.
- `include/uefi_mem.h`, `src/uefi_mem.c`: freestanding
  `uefi_memcpy/memmove/memset/memcmp/strlen_bounded`.
- `include/uefi_memory.h`, `src/uefi_memory.c`: `uefi_memory_map_t`
  (`RAPHAEL_BOOT_MAX_MEMORY_REGIONS` entries) builder/query/contract view.
  Validates 4 KiB page alignment (`UEFI_PAGE_SIZE`, UEFI 2.10 `EFI_PAGE_SIZE`),
  non-zero size, kind range, base+size overflow and overlap; sorts by base and
  merges adjacent regions with identical kind+attributes. Query returns only a
  region completely containing the requested range and leaves the output
  pointer untouched on failure.
- `include/uefi_device_path.h`, `src/uefi_device_path.c`: strict device-path
  node walking with 4-byte little-endian node headers
  `{type, sub_type, length}` and a 4-byte end node `{0x7f, 0xff, 4}`; rejects
  short/past-end nodes, bad end nodes and trailing bytes. Decodes the first
  Media/FilePath node (`0x04/0x04`, UEFI 2.10) from UTF-16LE to printable
  ASCII (0x20..0x7e); non-ASCII/control characters return `UNSUPPORTED`.
- `include/uefi_handle.h`, `src/uefi_handle.c`: fixed-capacity handle table
  (16 handles, up to 8 protocol GUID/interface pairs per handle) with
  registration, protocol install/lookup, device-path getter and exact
  device-path lookup. Device paths are validated on registration; caller
  memory stays owned by the caller. No unregister operation exists.
- `include/uefi_block.h`, `src/uefi_block.c`: read-only block device
  (`block_size`, `block_count`, `read_blocks` callback). Validates power-of-two
  block size, non-zero geometry, buffer size and LBA bounds before calling the
  backend; backend status values propagate unchanged.
- `include/uefi_fat.h`, `src/uefi_fat.c`: read-only FAT16/FAT32 mount, lookup
  and file loading:
  - BPB validation, boot signature, FAT12 rejection and FAT type
    classification by cluster count using the Microsoft FAT specification
    thresholds (`< 4085` FAT12, `< 65525` FAT16, else FAT32);
  - fixed FAT16 root directory and cluster-chained FAT32 root/subdirectories;
  - 8.3 names and ASCII LFN entries with checksum/sequence validation (bad LFN
    entries fall back to the short alias); case-insensitive nested path lookup
    with `/` or `\` separators; `.`/`..` and empty segments rejected;
  - cluster-chain validation (reserved/bad/EOC markers, out-of-range clusters,
    loops bounded by `cluster_count`, truncated chain) before copying file
    bytes; capacity checked before touching the output buffer; failure leaves
    `*out_size` untouched;
  - read-only (no write/format/delete APIs).
- `include/uefi_console.h`, `src/uefi_console.c`: callback console with
  `write`, `puts` and 16-digit hex output.
- `include/uefi_input.h`, `src/uefi_input.c`: logical boot key
  (`VOLUME_UP`, `VOLUME_DOWN`, `POWER`, `NONE`) callback abstraction; board
  key mapping belongs to the board/backend integration.
- `include/uefi_timer.h`, `src/uefi_timer.c`: monotonic millisecond callback
  plus wrap-safe elapsed/expired helpers.
- `include/uefi_runtime.h`, `src/uefi_runtime.c`: `uefi_runtime_t` aggregator
  owning the validated memory map and handle table; console/input/timer are
  initialized through their own init functions.
- `tests/test_uefi.c`: standalone C11 host tests with synthetic FAT16/FAT32
  image fixtures built in memory (no binary fixture files committed).
- `run_tests.sh`: host test entry (outputs to gitignored `artifacts/boot-uefi/`).
- `build.sh`: repeatable `aarch64-none-elf` freestanding build; produces one
  `.o` per source plus partial-linked `raphael_uefi.o` and verifies there are
  no undefined symbols.

## Reference basis and deferred hardware

- Device-path node/end encoding and 4 KiB page size: pinned
  `pins/boot.toml` `[references.uefi]` UEFI Specification 2.10.
- FAT BPB/FAT-type thresholds (`4085`/`65525`), FAT16/FAT32 chain markers and
  255-character LFN maximum: Microsoft FAT32 File System Specification.
- Key logical names correspond to `boards/raphael/board.toml` `[keys]`
  (`KEY_POWER`, `KEY_VOLUMEUP`, `KEY_VOLUMEDOWN`); the hardware GPIO/PMIC
  mapping and debounce are not hard-coded here.
- Hardware backends are deliberately not fabricated in this task:
  - SM8150 UFS block backend (controller register/clock/power/FAT sector
    translation) is deferred to the storage/UFS task with pinned Linux/board
    sources; this layer only defines the read-only block abstraction and
    propagates backend errors. FAT mount requires the block device logical
    block size to equal the BPB `bytes_per_sector` (512/1024/2048/4096);
    translation for differing device/sector sizes belongs to that backend.
  - Physical memory-map discovery from the platform/ABL payload, hardware
    timer source, key polling backend and console output backend are supplied
    by later boot integration (`boot/stage0`/`boot/darwin`/platform) once their
    sources are recorded. The T-M1-23 real-device chain (`boot/device`) uses
    only `uefi_runtime_init` to take ownership of the validated stage0
    memory map before menu/DarwinLoader; it does not enable block/FAT,
    console, input or timer backends.
  - Display panel initialisation is out of scope (`docs/TASKS.md` T-M1-07
    non-goals); console output is callback-only.
  - No complete UEFI Shell, networking, load-image/OS-loader protocols, block
    write, FAT write or exFAT support exist.

## Build and tests

```sh
./boot/uefi/run_tests.sh            # C11 host tests -> artifacts/boot-uefi/uefi_host
./boot/uefi/build.sh [output-dir]   # default artifacts/boot-uefi (gitignored)
python3 -m unittest tests/test_boot_uefi.py -v
```

`run_tests.sh` compiles every source with
`-std=c11 -Wall -Wextra -Werror -O2 -fno-builtin`. `build.sh` compiles with
`clang --target=aarch64-none-elf -std=c11 -Wall -Wextra -Werror -O2
-ffreestanding -fno-builtin -fno-stack-protector
-fno-asynchronous-unwind-tables -mgeneral-regs-only`, partial-links with
`ld.lld -m aarch64elf -r --fatal-warnings` and verifies no undefined symbols
with `nm --undefined-only`. Outputs are gitignored and never committed; two
builds are byte-identical.

C host coverage includes memory-map merge/merge-boundaries/alignment/overflow/
overlap/query bounds and untouched outputs, device-path malformed structures/
UTF-16 decoding, handle capacity/duplicate protocol/locating, block bounds and
exact backend error propagation, console/input/timer/runtime error paths, and
synthetic FAT16/FAT32 fixtures for geometry, 8.3+LFN lookup, nested paths,
multi-cluster loads, bad signatures/BPB/FAT12 rejection, bad/looping/
out-of-range/truncated chains, truncated volume image, too-small buffer
capacity and I/O error injection. `tests/test_boot_uefi.py` additionally checks
freestanding include hygiene, runs mutation tests that must make the C tests
fail when critical bounds/merge/overlap/error/capacity/truncation checks are
disabled, and verifies reproducible cross-compilation without undefined
symbols.
