# boot/menu

Minimal config validation and profile selector for the self-developed boot
menu (T-M1-05, `docs/ARCHITECTURE.md` 4.2).

## Files

- `include/boot_menu.h`: freestanding C11 selector API and fixed-size
  `raphael_boot_menu_config_t` / `raphael_boot_menu_selection_t`.
- `src/boot_menu.c`: pure selector implementation (no libc, allocation,
  hardware access or timing).
- `tests/test_boot_menu.c`: standalone C11 host test (`boot_menu_host`).
- `menu.toml`: selection policy only (`schema_version = 1`,
  `default_profile`, `fallback_order`); profile entries come from
  `boards/profiles/<name>.toml`.
- `config.py`: host generator that validates `boards/profiles/` + `menu.toml`
  and emits a deterministic C initializer header for
  `raphael_boot_menu_config_t` (macro
  `RAPHAEL_BOOT_MENU_GENERATED_CONFIG_INITIALIZER`); output goes to stdout
  or `--output` (gitignored, never committed).
- `run_tests.sh`: standalone compile-and-run test entry.

## Selection policy

Inputs: generated/host-provided `raphael_boot_menu_config_t` and optional
one-shot `raphael_boot_request_t` (NULL or `kind = NONE` means absent).

1. Validate config ABI version, entry bound, names, duplicates, default
   profile, fallback bound and fallback references. Any violation returns an
   explicit error and leaves `*out_selection` untouched.
2. Validate the one-shot request if present: ABI version, kind, non-empty
   profile name; unknown requested profile returns
   `RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE` (never silently falls back to default).
3. Primary candidate = requested profile if present, else configured default.
4. Candidate list = primary followed by configured `fallback_order`, skipping
   any fallback entry equal to the primary; `candidate_indices[0]` is always
   `primary_index`.

Error codes: `INVALID_ARGUMENT`, `BAD_VERSION`, `EMPTY_CONFIG`,
`INVALID_CONFIG`, `DUPLICATE_ENTRY`, `UNKNOWN_PROFILE` (all negative, `OK = 0`).
No magic delays, retries, bootargs or diagnostics exist in this selector;
bootargs assembly belongs to `boot/darwin` (T-M1-08).

## Config truth flow

`boards/profiles/{daily,debug,recovery}.toml` (validated by `tools/check`)
are the only source of profile names/bootarg counts. `menu.toml` only selects
`default_profile = "daily"` and `fallback_order = ["recovery"]` for the
current M1 recovery/watchdog profile. `config.py` rejects bad schema
versions, unknown/duplicate profiles, unknown default/fallback, malformed
TOML and contract-bound overflow.

```sh
python3 boot/menu/config.py generate --output artifacts/boot-menu/menu_config.h
./boot/menu/run_tests.sh
python3 -m unittest tests/test_boot_menu.py -v
```
