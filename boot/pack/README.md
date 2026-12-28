# boot/pack

Minimal Android boot image v2 packer/parser/validator for M0 (`T-M0-09`).

- `bootimg.py`: header v2 struct (AOSP `BOOT_IMAGE_HEADER_V2_SIZE = 1660`),
  deterministic packer, parser/validator (magic, header version/size, page
  alignment, section bounds/offsets, recovery_dtbo offset, SHA-1 id).
- `pack.py`: CLI `pack` / `inspect` / `validate`.

The boot v2 data layout used here is:

```text
header page | kernel pages | ramdisk pages | second pages |
recovery_dtbo pages | dtb pages
```

Each section is page-aligned and zero-padded.  M1 boot integration (`boot/integrate.py`,
T-M1-09) maps kernel to the kernel section, the deterministic boot-chain tar
bundle (stage0/UEFI/DarwinLoader/configs) to ramdisk, and the generated ADT to
the dtb section; `boot/pack` itself still provides only the header/section
container and validation.  `pack` reads default
page size (`storage.sector_size`) and boot partition size limit
(`storage.boot_size_bytes`) from `boards/raphael/board.toml` unless
`--page-size`/`--no-board-limit` is given.

M0 does not append an AVB footer or claim bootability on device.

```sh
boot/pack/pack.py pack --kernel K --ramdisk R --dtb D --output boot.img \
  --base 0x... --kernel-offset 0x... --ramdisk-offset 0x... \
  --tags-offset 0x... --dtb-offset 0x... --name raphael --cmdline '...'
boot/pack/pack.py inspect boot.img
boot/pack/pack.py validate boot.img
```
