# hello external module

`drivers/common/hello/` is the minimal external driver module for the M0
kernel link-hook spike (`T-M0-08`).

- `module.json` declares the module schema fields, source list, and the
  link-check symbol/marker.
- `hello.c` is intentionally self-contained (no kernel headers, no external
  symbols) so it can be compiled to an independent object and appended to the
  XNU kernel link file list through the `EXTERNAL_MODULE_OBJECTS` link hook in
  `kernel/patches/xnu-11215.81.4/link/0001-add-external-module-object-link-hook.patch`.
- The CI workflow `.github/workflows/kernel.yml` compiles `hello.c` for the
  pinned arm64e macOS target, links it into a vanilla XNU `VMAPPLE` kernel, and
  verifies that the marker string is present in the resulting `kernel.macho`.
- Host tests: `tests/test_hello_module.py` and `tests/test_kernel_manifest.py`.
