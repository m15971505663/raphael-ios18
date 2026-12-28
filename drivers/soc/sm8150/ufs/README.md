# SM8150/raphael minimal UFS block device and read-only HFS+ root (T-M1-13)

<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->

`drivers/soc/sm8150/ufs` is the portable storage core for the M1 `userdata`
root volume:

- `sm8150_ufs_board_geometry()` / `sm8150_ufs_controller_config()` return the
  board.toml-mirrored facts; `sm8150_ufs_validate_geometry()` and
  `sm8150_ufs_validate_controller_config()` reject malformed block size,
  partition name, non-HFS+ root_fs, reversed/overflowing LBA ranges, size
  mismatches and invalid/overflowing controller/PHY windows without modifying
  caller output.
- `sm8150_ufs_init(backend)` validates the board geometry/configuration,
  requires `controller_init`/`read_sectors`/`mount_hfsplus_root` callbacks,
  invokes `controller_init` exactly once and stays uninitialized on failure.
  `sm8150_ufs_deinit()` clears state.
- `sm8150_ufs_prepare_clocks()` enables the pinned DT clock list in order
  through `soc/sm8150/clock-rpmh`, stopping at the first failure. Clock rates,
  `GCC_UFS_PHY_PHY_AUX_CLK`, `GCC_UFS_MEM_CLKREF_CLK`, reset deassertion and the
  QMP PHY sequence remain kernel-glue/pending-evidence work (see below).
- `sm8150_ufs_get_partition()` exposes the `boot` (size-only, not addressable)
  and `root` (`userdata` LBA range) descriptors; unknown ids fail with
  `INVALID_PARTITION` and leave output untouched.
- `sm8150_ufs_validate_read_descriptor()` / `sm8150_ufs_read_partition()` /
  `sm8150_ufs_read_root_sectors()` enforce absolute-LBA bounds inside
  `userdata`, sector count, 4096-byte alignment/size, buffer capacity and
  error propagation (`ERR_TRANSPORT`, no retries); backend is never called for
  rejected requests.
- `sm8150_ufs_write_partition()` is an unconditional read-only lock returning
  `SM8150_UFS_ERR_WRITE_PROTECTED`; the backend contract has no write callback.
- `sm8150_ufs_mount_root_read_only()` re-validates `root_fs == "hfsplus"` and
  passes the complete read-only mount descriptor to kernel glue's
  `mount_hfsplus_root` callback (failure -> `ERR_MOUNT`, no retry).

The module is portable C11 with no MMIO, libc, allocation, locking, filesystem
parser, retry or delay loop. Kernel glue supplies the controller/PHY/clock
bring-up, sector reads and root mount binding.

## Hardware sources

All numeric facts are mirrored in `boards/raphael/board.toml [storage]` and
checked by `tests/test_ufs_driver.py` against the pinned mainline commit
`adc218676eef25575469234709c2d87185ca223a` (`pins/linux-reference.toml`):

- **Controller compatible** — `sm8150.dtsi:2066-2068`
  (`qcom,sm8150-ufshc`, `qcom,ufshc`, `jedec,ufs-2.0`).
- **Controller/PHY windows** — `sm8150.dtsi:2069-2071` (std
  `0x01d84000 + 0x2500`; ICE `0x01d90000 + 0x8000` is recorded in the DTS but
  not used by the read-only path) and `sm8150.dtsi:2116-2118` (QMP UFS PHY
  `0x01d87000 + 0x1000`).
- **Lanes** — `sm8150.dtsi:2075` (`lanes-per-direction = <2>`).
- **Reset** — `sm8150.dtsi:2077-2078` (`resets = <&gcc GCC_UFS_PHY_BCR>`,
  `reset-names = "rst"`).
- **Clock bindings** — `sm8150.dtsi:2082-2101`: `core_clk`
  (`GCC_UFS_PHY_AXI_CLK`), `bus_aggr_clk` (`GCC_AGGRE_UFS_PHY_AXI_CLK`),
  `iface_clk` (`GCC_UFS_PHY_AHB_CLK`), `core_clk_unipro`
  (`GCC_UFS_PHY_UNIPRO_CORE_CLK`), `ref_clk` (`RPMH_CXO_CLK`),
  `tx_lane0_sync_clk` (`GCC_UFS_PHY_TX_SYMBOL_0_CLK`), `rx_lane0_sync_clk`
  (`GCC_UFS_PHY_RX_SYMBOL_0_CLK`), `rx_lane1_sync_clk`
  (`GCC_UFS_PHY_RX_SYMBOL_1_CLK`), `ice_core_clk`
  (`GCC_UFS_PHY_ICE_CORE_CLK`). Branch/RCG register facts are in
  `boards/raphael/board.toml [clock]` from the pinned `gcc-sm8150.c`.
- **Raphael board enable** — pinned raphael-dts
  `xiaomi-sm8150-common.dtsi:440-453` enables `&ufshc_mem` and lists its
  supplies; `sm8150.dtsi:2102-2111` lists the controller frequency ranges
  (`37500000..300000000` for core/unipro, `0..300000000` for ICE core).
- **Partition/root geometry** — `boards/raphael/board.toml [storage]`
  (evidence `2026-12-28-board-toml`): `boot` size `0x8000000`, `userdata`
  root `hfsplus`, LBA `507904..123365370`, size `0x752A7FB000`, sector
  `4096`.

## HFS+ root mount reuse (no custom parser)

The module does not parse HFS+. `SM8150_UFS_ROOT_FS` is `"hfsplus"` and
`sm8150_ufs_mount_root_read_only()` rejects any other root_fs before invoking
the backend. Kernel glue implements `mount_hfsplus_root()` by calling XNU's
existing HFS+ VFS mount with the supplied read-only descriptor; no filesystem
format code is added here. This task does not modify XNU configuration or
patches, so the final XNU glue hook (translating the backend call into XNU's
HFS+ mount entry) is pending integration and is exercised by the mock callback
in host tests.

## Pending evidence / deliberate limits

- **Controller/PHY/clock MMIO bring-up is not implemented.** Actual UFSHCI
  register programming, QMP UFS PHY init, reset assertion/deassertion, supply
  sequencing, SMMU/ICE configuration and the exact clock rates are kernel-glue
  follow-up work; no unsourced register, timeout, retry or delay value is
  invented here. `controller_init` receives the validated DTS windows/name and
  its failure propagates as `ERR_CONTROLLER`.
- **Clock preparation covers the DT GCC/RPMH clocks only.** `prepare_clocks()`
  enables the 8 GCC UFS branches plus RPMH CXO using existing `clock-rpmh`
  facts; rates, PHY AUX/CLKREF clocks, reset BCR and power rails remain pending
  evidence/kernel glue.
- **Boot partition is size-only.** `board.toml` has no boot LBA range, so boot
  reads return `ERR_NOT_SUPPORTED`; only the `userdata` root range is
  addressable, and writes are rejected everywhere.
- **Read-only path only.** No write/flush/durability/recovery journal, no rootfs
  image build (M2) and no on-device validation (T-M1-16) are in scope.
- No boot-arg, diagnostic switch, retry or unsourced delay is added.

## Files and verification

- `include/sm8150_ufs.h` — public constants, descriptors, status codes, backend
  contract and source citations.
- `src/sm8150_ufs.c` — geometry/controller validation, partition lookup,
  read-only block read path, write lock, clock preparation and root mount
  contract; link_check symbol `sm8150_ufs_init`, marker
  `raphael-ios18-sm8150-ufs-module`.
- `tests/test_ufs.c` — host tests (`sm8150_ufs_host`) covering geometry/block
  size/partition/controller negative cases, descriptor/LBA boundaries, read
  error propagation, write protection, root mount descriptor and clock
  preparation order/failure.
- `module.json` — `subsystem = "storage"`, depends on `soc/sm8150/clock-rpmh`,
  exports `include/sm8150_ufs.h`.
- `tests/test_ufs_driver.py` — board/header sync, pinned DTS citations,
  validator negative cases, module wiring and mutation checks that force the C
  host test to fail when bounds/block-size/root_fs/buffer/write-lock/error
  propagation is broken.

Commands:

```sh
./tools/build drivers
./tools/check
```
