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
The template never enters git; tests use synthetic minimal ADT fixtures.
This is an M0 generator/validator only — on-device ADT boot validation is M1.
