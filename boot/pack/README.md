# boot/pack

Deterministic Android boot image v0/v2 packer/parser/validator (`T-M0-09`,
`T-M1-20`).

- `bootimg.py`: public AOSP boot header v0 (1632 B, kernel/ramdisk/second)
  and v2 (1660 B, adds recovery_dtbo/dtb), deterministic packer,
  auto-detecting parser/validator (magic, header version/size, page
  alignment, section bounds/offsets, recovery_dtbo offset, v0/v2 SHA-1 id
  formulas, address width/overflow/load-range checks).
- `pack.py`: CLI `pack` / `inspect` / `validate`; `inspect` and `validate`
  auto-detect header v0 vs v2.

## Appended FDT validation (T-M1-28)

Stock raphael boot v0 puts a gzip-compressed arm64 Image followed directly by
one or more flattened device trees (FDT, magic `0xd00dfeed`) inside the kernel
section; the boot image's page padding applies only after the whole kernel
section.  `parse_boot_image`/`validate_boot_image` therefore validate any
kernel section that starts with the gzip magic (`1f 8b`):

- the gzip member must be complete (zlib CRC32/ISIZE checked, `eof` before
  the kernel section end) and its trailing bytes are never consumed by the
  decompressor;
- trailing bytes must be a non-empty sequence of complete FDTs (`totalsize`
  must fit the remaining bytes, header bounds/alignment, memory reservation
  terminator, structure/strings block bounds and tokens, NUL-terminated
  names, exact `FDT_END`); rejects missing FDT, bad magic, truncated/trailing
  FDT, garbage between FDTs and duplicate identical FDT blobs;
- multiple distinct FDT variants remain accepted (stock boot v0 has four);
  a raw non-gzip kernel section (for example host-target boot v2 kernels) is
  unchanged.

`boot/integrate.py --target device` appends exactly one explicitly supplied
validated FDT and records its source id/hash/size/offset plus the full kernel
section size/hash in `boot-manifest.json`; `validate_boot_manifest` re-checks
the gzip/FDT split, FDT bounds/hash and canonical gzip separately.

Data layouts (all sections page-aligned and zero-padded):

```text
v0: header page | kernel pages | ramdisk pages | second pages
v2: header page | kernel pages | ramdisk pages | second pages |
    recovery_dtbo pages | dtb pages
```

Version rules:

- v0 id = `SHA1(kernel || u32 kernel_size || ramdisk || u32 ramdisk_size ||
  second || u32 second_size)`.  v0 must not carry `dtb` or `recovery_dtbo`.
- v2 id = v0 fields plus `recovery_dtbo || u32 size` and `dtb || u32 size`;
  v2 requires a non-empty `dtb` section.
- Header version 1 (and any other value) is rejected.

## Board facts and CLI defaults

`pack` reads `boards/raphael/board.toml` (`--board` overrides path):

- `[boot].header_version`, `[boot].page_size` (falling back to
  `[storage].sector_size`), load addresses `[boot].{kernel,ramdisk,second,
  tags,dtb}_addr`, and boot partition size from `[storage].boot_size_bytes`;
- `[boot].partition_lba_start/end` is cross-checked against
  `[storage].sector_size` and `boot_size_bytes` (mismatch fails); if
  `boot_size_bytes` is absent the LBA-derived size is used.

CLI `--header-version`, `--page-size` and `--base`/`--*-offset` override the
board defaults; with no offset flags the stock board [boot] absolute
addresses are used.  `validate` enforces the board boot partition size limit.
The stock raphael boot image observed read-only in `T-M1-19` is a **v0**
header (`page_size=4096`, `kernel_addr=0x8000`, `ramdisk_addr=0x0`,
`tags_addr=0x100`, no dtb/dtbo/second, no AVB footer).  ABL acceptance of
the v2 header, v2 dtb section and custom load addresses has **not** been
verified on device; it remains a `T-M1-16` RAM-boot item.  `boot/integrate.py`
(`T-M1-09`) explicitly requests header v2 (kernel + boot-chain tar ramdisk +
generated ADT dtb) and its device bootability is likewise unverified.

M1 does not implement AVB footer/vbmeta signing; no output here is claimed to
be signed or verified by ABL.

```sh
# v0 using board [boot] defaults (stock layout facts: v0, page 4096, addrs)
boot/pack/pack.py pack --kernel K --ramdisk R --name raphael \
  --cmdline 'console=ttyMSM0' --output boot-v0.img
boot/pack/pack.py inspect boot-v0.img
boot/pack/pack.py validate boot-v0.img

# v2 (explicit header version + dtb + addresses)
boot/pack/pack.py pack --header-version 2 --kernel K --ramdisk R --dtb D \
  --base 0x10000000 --kernel-offset 0x8000 --ramdisk-offset 0x1000000 \
  --tags-offset 0x100 --dtb-offset 0x1f00000 --name raphael \
  --cmdline '...' --output boot-v2.img
```
