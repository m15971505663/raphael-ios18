# Userland synthetic examples (T-M2-19)

Minimal clean-room sources used by `.github/workflows/userland.yml` to validate
the plan B macOS CI toolchain (Xcode iPhoneOS SDK + pinned `ldid -Cadhoc`):

- `hello.c` + `hello.entitlements.plist`: minimal `MH_EXECUTE` with adhoc
  signing and an embedded entitlements plist.
- `libexample.c` + `include/example.h`: minimal `MH_DYLIB` with
  `install_name = "@rpath/libexample.dylib"`.
- `targets.toml`: target manifest consumed by `tools/build userland`.

These are synthetic build/signing samples only; real userland tools and
Safari/WebContent fixes are implemented by T-M2-11/T-M2-12.

Build on macOS (CI uses the same command):

```sh
./tools/build userland --xcode-sdk \
  --ldid inputs/userland/toolchain/ldid_macosx_x86_64 \
  --manifest userland/examples/targets.toml \
  --output artifacts/userland-examples/0.1.0
./tools/build userland --verify artifacts/userland-examples/0.1.0
```
