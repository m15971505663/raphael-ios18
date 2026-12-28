# hello external module

`drivers/common/hello/` is the minimal external driver module for the M0
kernel link-hook spike (`T-M0-08`).

- `module.json` declares the module schema fields, source list, and the
  link-check symbol/marker.
- `hello.c` is intentionally self-contained (no kernel headers, no external
  symbols) so it can be compiled to an independent object and appended to the
  XNU kernel link file list through the `EXTERNAL_MODULE_OBJECTS` link hook in
  `kernel/patches/xnu-11215.81.4/link/0001-add-external-module-object-link-hook.patch`.
- The CI workflow `.github/workflows/kernel.yml` compiles all modules enabled in
  `boards/raphael/modules.toml` for the pinned arm64e macOS target, links them
  into a vanilla XNU `VMAPPLE` kernel, and verifies that every `link_check`
  marker is present in the resulting `kernel.macho`.
- Host tests: `tests` declares `hello_host` (`tests/test_hello.c`), built and run
  by `./tools/build drivers`; Python contract/manifest tests live in
  `tests/test_hello_module.py`, `tests/test_module_contract.py` and
  `tests/test_kernel_manifest.py`.
