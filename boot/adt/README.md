# boot/adt

Minimal Apple Device Tree (ADT) generator/validator for M0 (`T-M0-10`).

- `adtlib.py`: parses/serializes the Apple ADT binary node format (node =
  `u32 nprops, u32 nchildren`, properties = 32-byte key + 32-bit
  length/flags + 4-byte-aligned value), validates structure, applies
  `boards/raphael/board.toml` `[adt]` identity fields to a private Apple D22AP
  template, and produces deterministic output plus a JSON manifest.
- `adt.py`: CLI:
  - `generate`: read private template (`--template` or resolved from
    `boards/raphael/firmware.lock.toml` `apple.d22ap.adt` + sha256) and
    `board.toml`, write output ADT + `<output>.manifest.json` (default
    `artifacts/adt/kernel.adt`, gitignored).
  - `validate`: parse/validate structure and check identity fields against
    `board.toml`.

Applied identity fields: root `model`, `target-type`, `target-sub-type`,
`compatible`; `/product/product-name`; `/chosen/crypto-hash-method`.

CPU facts (T-M1-16): when the template has a `/cpus` node, `generate` also
applies `[cpu]` facts from `board.toml`: every CPU node gets the sourced
`timebase-frequency` (`timebase_frequency_hz`) and `reg` MPIDR (from
`[[cpu.core]]`), CPU nodes are extended to `core_count` by cloning the last
template CPU node with fresh `AAPL,phandle` values, `cpu0` carries the sourced
`clock-frequency` (`cpu0_max_frequency_hz`) and only `cpu0` is `state=running`.
The D22AP template's zero CPU timebase would otherwise panic XNU
`rtclock_early_init()` before bring-up. `validate` rejects a `/cpus` tree with
zero/wrong timebase, wrong MPIDR or the wrong running CPU. Synthetic templates
without `/cpus` are unchanged.
`adtlib.set_chosen_properties(data, properties)` is a deterministic helper
used by `boot/integrate.py` (T-M2-14) to stamp additional NUL-terminated
string properties under `/chosen` (`raphael-boot-version`,
`raphael-kernel-sha256`); it rejects malformed input, missing `/chosen` or
invalid keys/values and never mutates the caller's input bytes. It also clears
Apple ADT property placeholder flags (length bit 31) on the kernel-facing ADT:
iBoot resolves those syscfg placeholders before XNU sees the tree, while XNU
`SecureDT` (`pexpert/gen/device_tree.c`) uses the raw 32-bit length word and
panics past `DTEnd` if bit 31 is set.
Optional runtime MAC injection (`generate --usb-mac-from-lock [--device-lock
<path>]`, T-M1-26): reads the gitignored private device lock at runtime
(`[private_note].usb_mac` falling back to `wifi_mac`, plus
`[private_note].usb_peer_mac`), validates both as non-zero unicast MACs, and
adds 6-byte binary `/chosen` properties `raphael-usb-mac` and
`raphael-usb-peer-mac` consumed by the XNU USB glue. Values are never printed
or copied into the repository; the manifest only records
`usb_mac_injected`/`usb_peer_mac_injected` booleans. Tests use synthetic MACs.
The template never enters git; tests use synthetic minimal ADT fixtures.
This is an M0 generator/validator only — on-device ADT boot validation is M1.
