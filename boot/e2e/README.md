# boot/e2e

Host-side end-to-end harness for the self-developed boot chain (T-M1-17,
`docs/ARCHITECTURE.md` 4.2, ADR-0003). It links the real freestanding C
components and drives one complete handoff on the host without any device
hardware, private inputs or upstream boot code.

## Data flow exercised

```text
stage0 payload bytes (built by boot/stage0/payload.py)
  └─▶ raphael_stage0_enter / stage0_jump
        - validates header, exact bounds, regions, next_entry, ADT, request
        - initial handoff (config=NULL, selected_profile empty) + one-shot request
        └─▶ boot/menu: boot_menu_select
              - one-shot PROFILE > default profile > ordered fallback
              - unknown request profile fails explicitly (no fallback)
              └─▶ boot/darwin: raphael_darwin_enter
                    - canonical bootargs, memory map/ADT/entry validation
                    - final handoff (selected_profile/config/ADT/map)
                    └─▶ mock XNU entry callback
                          - records entry, handoff and bootargs/size
```

## Files

- `tests/test_e2e.c`: standalone C11 host harness (`e2e_host`). It constructs
  synthetic stage0 payloads, ADT/memory-map/kernel-entry fixtures and a
  profile/bootargs configuration, runs the full chain and checks every stage
  output. Failure cases assert that no downstream jump occurs and that
  caller storage/buffers (`context`, `prepared`, bootargs buffer, menu
  selection) remain untouched.
- `run_tests.sh`: compiles `boot/stage0/src/stage0.c`, `boot/menu/src/boot_menu.c`,
  `boot/darwin/src/darwin.c` and `tests/test_e2e.c` with
  `-std=c11 -Wall -Wextra -Werror -O2 -fno-builtin`, outputs to gitignored
  `artifacts/boot-e2e/` by default and runs the harness.

Coverage includes:

- `NONE` request selects the configured default profile; `PROFILE` requests
  for `debug`/`recovery` outrank the default and produce the expected
  canonical bootargs (including quoting and empty-profile output);
- fallback candidate ordering and duplicate-primary removal;
- unknown one-shot profile returns `RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE` with no
  darwin/XNU jump and untouched outputs;
- maximum 32 adjacent regions accepted, 33 rejected; endpoint boundaries
  (last 4-byte entry, ADT exactly filling its region, adjacent regions);
- malformed payloads (magic/version/header/total_size/flags/reserved,
  zero/unknown regions, attributes, overflow, overlap, bad next_entry/ADT,
  invalid/non-canonical requests, truncation/trailing bytes, alignment);
- menu failures (bad version/duplicate entry/unknown default) stop before
  darwin;
- darwin failures (misaligned/outside kernel entry, misaligned/empty ADT,
  bad/overlapping memory map, missing/duplicate profile, malformed bootarg,
  too-small bootargs buffer) never reach the mock XNU entry and leave outputs
  untouched.

## Not integrated here

- No real UEFI hardware backend (memory map discovery, block/FAT, console,
  keys, timer) and no device flash access.
- No XNU kernel-side patches (later device glue task) and no kernel
  execution; `boot/darwin` provides the host-tested XNU arm64 `boot_args`
  mapping/entry ABI (T-M1-18), while this harness still records the T-M1-08
  shared staging handoff callback via `raphael_darwin_enter`.
- The stage0 payload layout used by `boot/integrate.py` is a documented
  host-contract placeholder (synthetic fixture addresses), not a device
  memory map; real ABL/RAM addresses remain pending T-M1-16 evidence.

## Commands

```sh
./boot/e2e/run_tests.sh [output-dir]          # C11 host harness
python3 -m unittest tests/test_boot_e2e.py -v # payload generator + C E2E + mutations
python3 boot/stage0/payload.py --help
```

`tests/test_boot_e2e.py` (part of `./tools/check`) also compiles generated
payloads into the real C stage0/menu/darwin chain, checks contract constants
against the C headers, verifies malformed payload byte mutations receive the
exact stage0 error codes, runs the repository-generated `menu_config.h` /
`darwin_config.h` through the chain, and proves test failures under source
mutations (request downgrade, failure jump, ignored profile priority, ignored
selection, disabled overlap/ADT checks, wrong payload magic).
