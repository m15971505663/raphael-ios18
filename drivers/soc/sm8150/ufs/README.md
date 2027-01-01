# SM8150/raphael UFS + XNU HFS+ root glue (T-M1-13 / T-M1-25 / T-M2-05)

<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->

`drivers/soc/sm8150/ufs` is the storage module for the M1 `userdata` root
volume. It has three layers:

1. **Portable core** (`src/sm8150_ufs.c`, API in `include/sm8150_ufs.h`):
   - `sm8150_ufs_board_geometry()` / `sm8150_ufs_controller_config()` return
     the board.toml-mirrored facts; `sm8150_ufs_validate_geometry()` and
     `sm8150_ufs_validate_controller_config()` reject malformed block size,
     partition name, non-HFS+ root_fs, reversed/overflowing LBA ranges, size
     mismatches and invalid/overflowing controller/PHY windows.
   - `sm8150_ufs_init(backend)` validates geometry/configuration, requires
     `controller_init`/`read_sectors`/`mount_hfsplus_root`, invokes
     `controller_init` exactly once and stays uninitialized on failure.
     `sm8150_ufs_deinit()` clears state.
   - `sm8150_ufs_prepare_clocks()` enables the pinned DT GCC/RPMH clock list
     in order through `soc/sm8150/clock-rpmh`, stopping at the first failure.
   - `sm8150_ufs_get_partition()` / `sm8150_ufs_validate_read_descriptor()` /
     `sm8150_ufs_read_partition()` / `sm8150_ufs_read_root_sectors()` enforce
     absolute-LBA bounds inside `userdata`, sector count, 4096-byte
     alignment/size, buffer capacity and error propagation (`ERR_TRANSPORT`,
     no retries); rejected requests never call the backend.
   - The default write lock is still unconditional: `sm8150_ufs_write_partition()`
     returns `SM8150_UFS_ERR_WRITE_PROTECTED` before init, before
     `sm8150_ufs_unlock_root_writes()`, and after `sm8150_ufs_lock_writes()` /
     `deinit`. The explicit unlock validates the board whitelist
     (`[storage].write_whitelist = ["userdata"]`, `root_fs = "hfsplus"`) and
     requires non-NULL write/flush backend callbacks. Only `ROOT` whose name
     equals the whitelist with `read_only == false` is writable; boot, unknown
     or non-whitelisted partition descriptors are rejected before any backend
     call. `sm8150_ufs_validate_write_descriptor()` adds the same LBA/count/
     buffer-capacity bounds as reads, and `sm8150_ufs_flush()` propagates
     backend flush failures as `ERR_FLUSH` without retry.
   - `sm8150_ufs_mount_root_read_only()` re-validates `root_fs == "hfsplus"`
     and passes the complete read-only mount descriptor to kernel glue's
     `mount_hfsplus_root` callback (failure -> `ERR_MOUNT`, no retry);
     `sm8150_ufs_mount_root_read_write()` requires the explicit unlock and
     passes `read_only = false` with the same board geometry. The module
     intentionally contains **no filesystem parser**: it reuses XNU's existing
     HFS+ implementation.

2. **Real UFSHCI/QMP PHY block backend** (`src/sm8150_ufs_backend.c`, API in
   `include/sm8150_ufs_backend.h`):
   - Hardware reset (`reset_core` assert/deassert), QMP UFS PHY v4 init/power/
     PCS table programming (sm8150 serdes/TX/RX/PCS plus HS-G4 overlays for
     both lanes), UniPro mode select, UFSHCI capabilities/HCE enable,
     `DME_LINK_STARTUP` UIC command with completion/result checks, device
     present/ready-list checks and UTRL/UTMRL setup. Every register offset,
     bitfield, table entry and timing bound is mirrored from `board.toml
     [ufs]` and cited below.
   - One contiguous DMA allocation (`dma_alloc`; XNU glue supplies
     `IOMallocContiguous`, `IOFreeContiguous`, `flush_dcache64`): UTRL at 0x0,
     UTMRL at 0x400, UCD slot 0 at 0x1000 (512 B command UPIU + 512 B response
     UPIU + one 16 B PRDT entry), 256 KiB bounce buffer at 0x2000
     (`DMA_SIZE=0x42000`).
   - **DMA allocation / `dma_free` contract and `CAP_64AS` `<4 GiB` guard**
     (T-M2-20): `hw->dma_free(ctx, va, size)` is a required callback alongside
     `dma_alloc` (root ops `dma_free` is required and forwarded to `hw`). After
     a successful `dma_alloc` with non-NULL `va` and non-zero `pa`, any init
     failure (alignment/`UINT64_MAX` overflow check, `CAP_64AS` check, initial
     `dma_flush`, HCE enable, UIC link startup or make-operational) calls
     `dma_free` exactly once with the exact `va` and `size` passed to
     `dma_alloc` before returning and leaves `initialized == 0` and
     `dma_va == NULL`. If `dma_alloc` itself fails or returns NULL/zero `pa`,
     `dma_free` is not called (no owned allocation).
   - `CAP_64AS` (`SM8150_UFS_CAP_64_ADDRESSING = 0x01000000`, bit 24, pinned
     Linux `include/ufs/ufshci.h:77` `MASK_64_ADDRESSING_SUPPORT`) gates the
     32-bit DMA bound: pinned Linux `drivers/ufs/core/ufshcd.c:10310-10316`
     (`ufshcd_set_dma_mask`, called before host DMA allocation at
     `ufshcd.c:10411-10424`) selects 64-bit DMA mask only when `CAP_64AS` is
     set and otherwise falls back to `DMA_BIT_MASK(32)`. Accordingly, when
     `!(capabilities & SM8150_UFS_CAP_64_ADDRESSING)` the backend requires
     `dma_pa + dma_size - 1 <= UINT32_MAX` (after the non-wrapping overflow
     check `dma_pa <= UINT64_MAX - dma_size`), rejecting cross-4-GiB and
     above-4-GiB blocks with `SM8150_UFS_BACKEND_ERR_DMA` after `dma_free`.
     The last byte `0xFFFFFFFF` is accepted; `0x100000000` is rejected. This
     check runs before UTRL/UTMRL base register programming in
     `ufs_make_operational` and before descriptor/PRDT address writes, so no
     truncated DMA address is ever handed to the controller. When `CAP_64AS=1`
     high addresses pass (subject to alignment and overflow checks). Normal
     `sm8150_ufs_backend_deinit` / `sm8150_ufs_root_deinit` lifecycle is
     unchanged (state cleared, no DMA release); descriptor high-32-bit field
     writes are unchanged.
   - Polled single-slot SCSI READ(10) (opcode 0x28) in up to 64-sector /
     256 KiB chunks (`PRDT_MAX_BYTES=0x40000`), explicit DMA flush before the
     doorbell, invalidate after completion, descriptor/UPIU response/OCS/
     residual validation, doorbell timeout with UTRLCLR (~slot 0), and strict
     argument/LBA/overflow/buffer checks before any MMIO.
   - `sm8150_ufs_backend_set_writable()` is the explicit backend lock; reads
     keep working locked, while writes/flush return `WRITE_PROTECTED` until
     unlocked. `sm8150_ufs_backend_write_sectors()` issues polled SCSI
     WRITE(10) (opcode `0x2a`, UPIU flags `UPIU_CMD_FLAGS_WRITE = 0x20`,
     UTRD data direction `UTP_HOST_TO_DEVICE = 1`, CDB byte 1 = 0; FUA bit
     `0x8` from `sd.c:1371` is not set because durability uses explicit
     SYNCHRONIZE CACHE), up to 64 sectors / 256 KiB per command with
     descriptor+bounce DMA flush before the doorbell, invalidate after
     completion and OCS/UPIU response/status/residual validation (no retry).
     `sm8150_ufs_backend_flush()` issues SCSI SYNCHRONIZE CACHE(10) (opcode
     `0x35`, UPIU flags `NONE`, UTRD data direction `NO_DATA_TRANSFER = 0`,
     PRDT length 0) using the same pinned completion polling/timeout bounds
     and error propagation. Trim/UNMAP, FUA and journal features are not
     implemented; no new timing or retry constant is invented.
   - Unimplemented/pending hardware items are injected via `struct
     sm8150_ufs_backend_hw` (regulator/power rail hook, clock rate selection,
     AUX/CLKREF/SYS1CLK_1US programming, interrupts) and are not invented.

3. **Root orchestration and XNU glue** (`src/sm8150_ufs_root.c` +
   `include/sm8150_ufs_root.h`, `src/sm8150_ufs_xnu_glue.c` +
   `include/sm8150_ufs_xnu.h`):
   - Portable `sm8150_ufs_root_mount(ops)` maps UFSHCI/PHY/GCC windows through
     injected callbacks, prepares clocks, initializes the portable backend
     (`sm8150_ufs_init`), then performs the single read-only HFS+ root mount
     (`sm8150_ufs_mount_root_read_only`). Failure returns stable status codes
     1..4 or panics in `bsd_init` (no fallback root loop).
     `sm8150_ufs_root_mount_read_write(ops)` runs the same sequence but unlocks
     the whitelisted root writes (backend + core), mounts with `read_only=0`,
     and rolls the lock/backend/core state back on every failure (fail closed).
   - `sm8150_ufs_root_read_bytes()` / `sm8150_ufs_root_write_bytes()` serve
     XNU HFS+ sector I/O through a 4096-byte sector cache with strict
     offset/length/overflow validation and transport error propagation. Byte
     I/O must be 512-byte aligned (`DEV_BSIZE`, pinned
     `bsd/arm/param.h:67-68`); partial 4096-byte device sectors use
     read-modify-write through the cache, cache-hit reads stay coherent after
     writes, rejected requests never touch the backend/caller buffer and a
     failed write invalidates the cache. `sm8150_ufs_root_flush()` forwards the
     durability flush (`ERR_FLUSH` propagation) and is rejected on read-only
     mounts.
   - `src/sm8150_ufs_xnu_glue.c` binds to pinned XNU symbols `ml_io_map`,
     `delay`, `IOMallocContiguous`, `IOFreeContiguous` and `flush_dcache64` and
     exposes `raphael_kernel_mount_root()` (read-write mount path),
     `raphael_ufs_kernel_read_bytes()`, `raphael_ufs_kernel_write_bytes()` and
     `raphael_ufs_kernel_flush()`. Its `xnu_dma_alloc` releases via
     `IOFreeContiguous(address, (uint64_t)size)` on every post-allocation
     failure path and re-checks the `<4 GiB` last-byte bound explicitly even
     though pinned XNU `IOMallocContiguous(..., &physical)` already computes
     `physicalMask = 0xFFFFFFFF ^ (alignment - 1)`
     (`iokit/Kernel/IOLib.cpp:873-877`); `xnu_dma_free` calls `IOFreeContiguous`
     with the exact allocation `size` (pinned `iokit/IOKit/IOLib.h:254-260`,
     `iokit/Kernel/IOLib.cpp:903-935`, `assert(size)` at `IOLib.cpp:915`).
   - Tree patches (managed by `tools/xnu-tree`, source staged by
     `kernel/setup/10-stage-hfs-source.py` from pinned `pins/xnu.toml [hfs]`
     `hfs-677.81.4`, never copied into this repository):
     `core/0002-add-built-in-apple-oss-hfs-filesystem.patch` registers the
     built-in HFS+ filesystem right after `vfsinit()`;
     `core/0003-bind-read-only-ufs-root-to-hfs-mount.patch` adds
     `bsd/dev/raphael_ufs_root.c`, a bdevsw plus `bsd_init` binding that calls
     `raphael_kernel_mount_root()` in place of `setconf()`/`vfs_mountroot()`,
     skips `IOSecureBSDRoot` for this unsealed research root and treats the
     expected `FSIOC_KERNEL_ROOTAUTH` failure as a logged warning instead of a
     panic (the T-M1-25 read-only patch remains unchanged and its read-only
     portable API/tests still pass).
     `core/0005-enable-read-write-hfs-root-with-flush-durability.patch` extends
     that file to serve `B_WRITE` strategy requests via
     `raphael_ufs_kernel_write_bytes()`, report `DKIOCISWRITABLE=1` only for
     an explicitly read-write mount, implement `DKIOCSYNCHRONIZE` via
     `raphael_ufs_kernel_flush()` (propagating failures as `EIO`; `DKIOCUNMAP`
     remains `EROFS`), roll back the writable flag on mount failure, and add
     the `raphael_xnu_root_mount_rw()` hook consumed at the single
     `MNT_RDONLY | MNT_ROOTFS` assignment in
     `bsd/vfs/vfs_subr.c:1146` (pinned XNU) so HFS+ itself mounts read-write
     through normal VFS/HFS semantics. HFS+ was not modified: it already keys
     writability on `DKIOCISWRITABLE` (`core/hfs_vfsops.c:1120,1350-1352,
     1392-1397`), syncs through `hfs_sync`/`hfs_fsync`
     (`core/hfs_vfsops.c:2399-2520`, `core/hfs_vnops.c:3095-3245`) and issues
     `DKIOCSYNCHRONIZE` via `hfs_flush` (`core/hfs_vfsutils.c:3483-3545`).
     T-M2-14 consumes this read-write root in the host-tested XNU
     `bsd_init`→`bsdinit_task`→`load_init_program`→`/sbin/launchd` path;
     boot metadata in `/chosen` is exposed read-only by `core/0006` so the
     userland earlyfix job can record boot version/kernel sha in the health
     marker (real-device execution remains T-M2-16).

## Hardware sources

All numeric facts are mirrored in `boards/raphael/board.toml [storage]` /
`[ufs]` and checked by `tests/test_ufs_driver.py` and
`tests/test_storage_glue.py` against pinned mainline Linux commit
`adc218676eef25575469234709c2d87185ca223a` (`pins/linux-reference.toml`):

- **Controller compatible / windows / lanes** — `sm8150.dtsi:2066-2068`
  (`qcom,sm8150-ufshc`, `qcom,ufshc`, `jedec,ufs-2.0`), `sm8150.dtsi:2069-2071`
  (std `0x01d84000 + 0x2500`; ICE `0x01d90000 + 0x8000` is recorded in the DTS
  but not used by the read-only path), `sm8150.dtsi:2116-2118` (QMP UFS PHY
  `0x01d87000 + 0x1000`), `sm8150.dtsi:2075` (`lanes-per-direction = <2>`).
- **Reset** — `sm8150.dtsi:2077-2078` (`resets = <&gcc GCC_UFS_PHY_BCR>`,
  `reset-names = "rst"`); GCC reset write/readback semantics in
  `drivers/clk/qcom/reset.c:25-42`, `GCC_UFS_PHY_BCR` offset in
  `drivers/clk/qcom/gcc-sm8150.c:3690-3723`.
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
- **UFSHCI/QMP/UniPro register and sequence map** — complete per-field list
  below in `[ufs.sources]`; source headers are
  `include/ufs/ufshci.h`, `include/ufs/ufs.h`, `include/uapi/scsi/scsi_bsg_ufs.h`,
  `include/scsi/scsi_proto.h`, `drivers/ufs/core/ufshcd.c`,
  `drivers/ufs/core/ufshcd-priv.h`, `drivers/ufs/host/ufs-qcom.c/.h`,
  `drivers/ufs/host/ufshcd-pltfrm.c`,
  `drivers/phy/qualcomm/phy-qcom-qmp-ufs.c` and QMP headers, and
  `drivers/clk/qcom/reset.c`.

## T-M1-25 source map (`[ufs.sources]`)

Every scalar/table fact in `board.toml [ufs]` has a pinned mainline
path+line citation (raw HTTP 200 verified at the pinned commit):

- `bit_controller_disable` — `linux:mainline:include/ufs/ufshci.h:231-234`
- `bit_controller_enable` — `linux:mainline:include/ufs/ufshci.h:231-234`
- `bit_device_present` — `linux:mainline:include/ufs/ufshci.h:209-220`
- `bit_is_uic_command_compl` — `linux:mainline:include/ufs/ufshci.h:175-187`
- `bit_is_utp_transfer_req_compl` — `linux:mainline:include/ufs/ufshci.h:175-187`
- `bit_qunipro_g4_sel` — `linux:mainline:drivers/ufs/host/ufs-qcom.h:82-83`
- `bit_qunipro_sel` — `linux:mainline:drivers/ufs/host/ufs-qcom.h:82-91`
- `bit_ufs_phy_soft_reset` — `linux:mainline:drivers/ufs/host/ufs-qcom.h:82-91`
- `bit_uic_command_ready` — `linux:mainline:include/ufs/ufshci.h:209-220`
- `bit_utmrl_ready` — `linux:mainline:include/ufs/ufshci.h:209-220`
- `bit_utrl_ready` — `linux:mainline:include/ufs/ufshci.h:209-220`
- `cmd_complete_poll_interval_us` — `linux:mainline:drivers/ufs/core/ufshcd.c:3083-3116`
- `cmd_complete_timeout_ms` — `linux:mainline:drivers/ufs/core/ufshcd.c:3083-3116`
- `controller` — `linux:mainline:arch/arm64/boot/dts/qcom/sm8150.dtsi:2066-2068`
- `hce_disable_poll_interval_us` — `linux:mainline:drivers/ufs/core/ufshcd.c:4792-4810`
- `hce_disable_timeout_ms` — `linux:mainline:drivers/ufs/core/ufshcd.c:4792-4810`
- `hce_enable_delay_us` — `linux:mainline:drivers/ufs/core/ufshcd.c:8952-8954`
- `hce_enable_poll_count` — `linux:mainline:drivers/ufs/core/ufshcd.c:4823-4875`
- `hce_enable_poll_interval_us` — `linux:mainline:drivers/ufs/core/ufshcd.c:4823-4875`
- `hce_enable_retries` — `linux:mainline:drivers/ufs/core/ufshcd.c:4823-4875`
- `hw_version_major_mask` — `linux:mainline:drivers/ufs/host/ufs-qcom.h:20-27`
- `hw_version_major_shift` — `linux:mainline:drivers/ufs/host/ufs-qcom.h:20-27`
- `mask_ocs` — `linux:mainline:include/ufs/ufshci.h:446-464`
- `mask_task_mgmt_slots` — `linux:mainline:include/ufs/ufshci.h:70-75`
- `mask_transfer_req_slots` — `linux:mainline:include/ufs/ufshci.h:70-75`
- `max_task_mgmt_slots` — `linux:mainline:drivers/ufs/core/ufshcd.c:2409-2421`
- `max_transfer_req_slots` — `linux:mainline:include/ufs/ufshci.h:70-75`
- `ocs_invalid_command_status` — `linux:mainline:include/ufs/ufshci.h:446-464`
- `ocs_success` — `linux:mainline:include/ufs/ufshci.h:446-464`
- `phy` — `linux:mainline:arch/arm64/boot/dts/qcom/sm8150.dtsi:2116-2118`
- `prdt_max_bytes` — `linux:mainline:include/ufs/ufshci.h:466-469`
- `qmp_hs_g4_pcs` — `linux:mainline:drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:570-573`
- `qmp_hs_g4_rx` — `linux:mainline:drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:541-558`
- `qmp_hs_g4_tx` — `linux:mainline:drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:500-502`
- `qmp_pcs` — `linux:mainline:drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:560-568`
- `qmp_pcs_offset` — `linux:mainline:drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:1053-1060`
- `qmp_pcs_power_down_control_offset` — `linux:mainline:drivers/phy/qualcomm/phy-qcom-qmp-pcs-ufs-v4.h:9-30`
- `qmp_pcs_ready_mask` — `linux:mainline:drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:35-38`
- `qmp_pcs_ready_status_offset` — `linux:mainline:drivers/phy/qualcomm/phy-qcom-qmp-pcs-ufs-v4.h:9-30`
- `qmp_pcs_start_offset` — `linux:mainline:drivers/phy/qualcomm/phy-qcom-qmp-pcs-ufs-v4.h:9-30`
- `qmp_pcs_sw_reset_offset` — `linux:mainline:drivers/phy/qualcomm/phy-qcom-qmp-pcs-ufs-v4.h:9-30`
- `qmp_poll_interval_us` — `linux:mainline:drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:1680-1711`
- `qmp_ready_timeout_us` — `linux:mainline:drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:35-38`
- `qmp_reset_assert_delay_us` — `linux:mainline:drivers/ufs/host/ufs-qcom.c:292-331`
- `qmp_reset_deassert_delay_us` — `linux:mainline:drivers/ufs/host/ufs-qcom.c:292-331`
- `qmp_rx` — `linux:mainline:drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:504-539`
- `qmp_rx2_offset` — `linux:mainline:drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:1053-1060`
- `qmp_rx_offset` — `linux:mainline:drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:1053-1060`
- `qmp_serdes` — `linux:mainline:drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:460-485`
- `qmp_serdes_offset` — `linux:mainline:drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:1053-1060`
- `qmp_serdes_start_mask` — `linux:mainline:drivers/phy/qualcomm/phy-qcom-qmp.h:55-63`
- `qmp_sw_pwrdn_mask` — `linux:mainline:drivers/phy/qualcomm/phy-qcom-qmp.h:55-63`
- `qmp_sw_reset_mask` — `linux:mainline:drivers/phy/qualcomm/phy-qcom-qmp.h:55-63`
- `qmp_tx` — `linux:mainline:drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:491-498`
- `qmp_tx2_offset` — `linux:mainline:drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:1053-1060`
- `qmp_tx_offset` — `linux:mainline:drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:1053-1060`
- `reg_capabilities` — `linux:mainline:include/ufs/ufshci.h:24-55`
- `reg_doorbell` — `linux:mainline:include/ufs/ufshci.h:24-55`
- `reg_hce` — `linux:mainline:include/ufs/ufshci.h:24-55`
- `reg_hcs` — `linux:mainline:include/ufs/ufshci.h:24-55`
- `reg_ie` — `linux:mainline:include/ufs/ufshci.h:24-55`
- `reg_is` — `linux:mainline:include/ufs/ufshci.h:24-55`
- `reg_uic_arg1` — `linux:mainline:include/ufs/ufshci.h:24-55`
- `reg_uic_arg2` — `linux:mainline:include/ufs/ufshci.h:24-55`
- `reg_uic_arg3` — `linux:mainline:include/ufs/ufshci.h:24-55`
- `reg_uic_command` — `linux:mainline:include/ufs/ufshci.h:24-55`
- `reg_utmrlba` — `linux:mainline:include/ufs/ufshci.h:24-55`
- `reg_utmrlba_h` — `linux:mainline:include/ufs/ufshci.h:24-55`
- `reg_utmrlrsr` — `linux:mainline:include/ufs/ufshci.h:24-55`
- `reg_utrlba` — `linux:mainline:include/ufs/ufshci.h:24-55`
- `reg_utrlba_h` — `linux:mainline:include/ufs/ufshci.h:24-55`
- `reg_utrlclr` — `linux:mainline:include/ufs/ufshci.h:24-55`
- `reg_utrlrsr` — `linux:mainline:include/ufs/ufshci.h:24-55`
- `reg_vendor_cfg0` — `linux:mainline:drivers/ufs/host/ufs-qcom.h:28-45`
- `reg_vendor_cfg1` — `linux:mainline:drivers/ufs/host/ufs-qcom.h:28-45`
- `reg_vendor_hw_version` — `linux:mainline:drivers/ufs/host/ufs-qcom.h:28-45`
- `reg_version` — `linux:mainline:include/ufs/ufshci.h:24-55`
- `reset_mask` — `linux:mainline:drivers/clk/qcom/reset.c:25-42`
- `reset_register` — `linux:mainline:drivers/clk/qcom/gcc-sm8150.c:3690-3723`
- `uic_opcode_dme_link_startup` — `linux:mainline:include/ufs/ufshci.h:320-355`
- `uic_poll_interval_us` — `linux:mainline:drivers/ufs/core/ufshcd.c:2464-2470`
- `uic_result_mask` — `linux:mainline:include/ufs/ufshci.h:320-355`
- `uic_timeout_ms` — `linux:mainline:drivers/ufs/core/ufshcd.c:53-57`
- `upiu_flags_read` — `linux:mainline:include/ufs/ufs.h:102-114`
- `upiu_flags_write` — `linux:mainline:include/ufs/ufs.h:102-108`
- `upiu_flags_none` — `linux:mainline:include/ufs/ufs.h:102-108`
- `upiu_transaction_command` — `linux:mainline:include/ufs/ufs.h:82-100`
- `upiu_transaction_response` — `linux:mainline:include/ufs/ufs.h:82-100`
- `utp_device_to_host` — `linux:mainline:include/ufs/ufshci.h:439-444`
- `utp_host_to_device` — `linux:mainline:include/ufs/ufshci.h:439-444`
- `utp_no_data_transfer` — `linux:mainline:include/ufs/ufshci.h:439-444`
- `scsi_read_10_opcode` — `linux:mainline:include/scsi/scsi_proto.h:49`
- `scsi_write_10_opcode` — `linux:mainline:include/scsi/scsi_proto.h:50`
- `scsi_synchronize_cache_opcode` — `linux:mainline:include/scsi/scsi_proto.h:61`

## T-M2-05 write/flush source additions

- `include/scsi/scsi_proto.h:49` READ(10), `:50` WRITE(10), `:61`
  SYNCHRONIZE CACHE.
- `drivers/scsi/sd.c:1154-1164` flush CDB length/zeroed CDB,
  `drivers/scsi/sd.c:1230-1243` WRITE(10)/READ(10) CDB layout (LBA bytes 2-5,
  count bytes 7-8), `drivers/scsi/sd.c:1371` FUA bit `0x8` in CDB byte 1
  (documented but not set because durability is explicit cache flush),
  `drivers/scsi/sd.c:1778-1786` SYNCHRONIZE CACHE command.
- `include/ufs/ufs.h:102-108` `UPIU_CMD_FLAGS_NONE/WRITE/READ`;
  `include/ufs/ufshci.h:439-444` `UTP_NO_DATA_TRANSFER/HOST_TO_DEVICE/
  DEVICE_TO_HOST`; `include/ufs/ufshci.h:466-469` PRDT max 256 KiB.
- `drivers/ufs/core/ufshcd.c:2700-2781` UTRD data direction/UPIU flags/SCSI
  CDB copy and `drivers/ufs/core/ufshcd.c:3965-4002` response/PRDT offsets
  (already pinned for T-M1-25); `pins/linux-reference.toml` adds
  `drivers/scsi/sd.c` (raw HTTP 200 verified at the pinned mainline commit).
- XNU/HFS anchors in `pins/xnu.toml [hfs]` (`rw_mount_sources`,
  `rw_flush_sources`, `dev_bsize_source`): `core/hfs_vfsops.c:1120,1350-1352,
  1392-1397,2399-2520`, `core/hfs_vnops.c:3095-3245`,
  `core/hfs_vfsutils.c:3483-3545`, and `bsd/arm/param.h:67-68` (`DEV_BSIZE`
  512). `bsd/sys/disk.h:193,203` defines `DKIOCSYNCHRONIZE`/`DKIOCISWRITABLE`;
  `bsd/vfs/vfs_subr.c:1146` is the root mount flag assignment hooked by
  patch 0005.

## Tests and verification

- `tests/test_ufs_driver.py` (T-M1-13/T-M2-05): board/header sync, pinned DTS
  citations, storage whitelist/validator negatives, module wiring and
  portable-core C host mutations (default write lock, root whitelist/descriptor
  bounds, unlock/relock, write/flush failure propagation, read-only vs
  read-write mount).
- `tests/test_storage_glue.py` (T-M1-25/T-M2-05): board/header/QMP-table sync,
  `[ufs]` validator negatives, pins/README citation completeness, module/
  manifest wiring, XNU patch/series/setup-hook checks, synthetic setup-hook
  staging/transform/failure tests, and C host test mutations for the backend
  (locked write, WRITE(10) opcode/flags/direction, SYNCHRONIZE CACHE no-data
  command, LBA overflow, OCS/residual checks, doorbell timeout, QMP table,
  DMA flush order, write/flush failure propagation) and root glue (clocks,
  read-only/read-write mount arguments, mount failure rollback, write
  alignment/RMW/cache/whitelist, flush failure, read-only guard, mount LBA).
- `drivers/soc/sm8150/ufs/tests/test_ufs_backend.c` (`sm8150_ufs_backend_host`):
  constants/QMP tables/init register sequence/failures/read chunking/error
  propagation/WRITE(10)/SYNCHRONIZE CACHE/flush/write lock with mock
  UFSHCI/QMP MMIO and DMA.
- `drivers/soc/sm8150/ufs/tests/test_ufs_xnu_glue.c`
  (`sm8150_ufs_xnu_glue_host`): mock clock/UFSHCI/QMP/mount backend exercising
  root mount failure paths, window mapping, clock failure, init/mount errors,
  root byte reads/writes/sector cache/RMW/alignment/flush/bounds/transport
  errors and read-only/write mount rollback.
- `tests/test_ufs_dma_cleanup.py` (T-M2-20): glue `IOFreeContiguous`/`dma_free`
  source contract assertions and C source mutation compile+run checks
  (`CAP_64AS` guard removal, `> UINT32_MAX` off-by-one, missing `dma_free` on
  the alignment/overflow failure branch), each requiring clean compilation
  under `-std=c11 -Wall -Wextra -Werror -O2` and non-zero C test exit with
  `FAIL:` output.
- `tests/test_xnu_tree.py`: setup hook execution/order/failure/non-executable
  checks plus sync/export/verify determinism.
- macOS kernel CI (`kernel.yml`) compiles all module sources with `-mkernel`,
  links `kernel.macho` via the external module link hook and validates
  `kernel-manifest.json` (module markers + XNU patch series hash).
- Architecture references: `osfmk/arm64/machine_routines.c:1788-1794`
  (`ml_io_map`), `osfmk/kern/clock.c:1632-1636` (`delay`),
  `iokit/IOKit/IOLib.h:243-252` / `iokit/Kernel/IOLib.cpp:851-902`
  (`IOMallocContiguous`), `iokit/IOKit/IOLib.h:254-260` /
  `iokit/Kernel/IOLib.cpp:903-935` (`IOFreeContiguous`), `osfmk/arm/caches_internal.h:43` /
  `osfmk/arm64/caches_asm.s:440-447` (`flush_dcache64`),
  `bsd/kern/bsd_init.c` root mount/root-auth path, `bsd/vfs/vfs_subr.c`
  `vfs_mountroot()` and `bsd/sys/mount.h` `vfs_fsadd()` ABI.

## Pending evidence / deliberate limits

- Regulators (`vdda-phy`/`vdda-pll`), UFS_PHY_GDSC power-up, exact GCC clock
  rates, PHY AUX/CLKREF clocks, SYS1CLK_1US programming, SMMU/ICE and
  interrupt-driven completion are not implemented/claimed here; only the
  pinned QMP/UFSHCI/reset sequence and injected power/clock hooks exist.
- Full UFS device enumeration (descriptors, query attributes, power-mode
  change, `fDeviceInit`, UIC LCC disable) and runtime gear negotiation are
  out of scope for the minimal read-only boot path; DME_LINK_STARTUP and
  DEVICE_PRESENT are checked and HS-G4 tables are programmed as Linux does
  for sm8150.
- `boot` partition is size-only/not addressable and never writable; trim/UNMAP
  is never exposed (`DKIOCUNMAP`/`DKIOCGETFEATURES` reject/disable it). No
  journal creation/replay, filesystem repair, external GPT partition write or
  rootfs image build is added; rootfs work stays with T-M2-04/T-M2-18.
- Write/flush hardware behavior (SM8150 UFS WRITE(10)/SYNCHRONIZE CACHE
  completion, residual/error paths, HFS+ read-write mount and durability) has
  host/CI coverage only; real-device verification is T-M2-16. The unsealed-root
  auth exemption does not add sealing/AMFI.
- No boot-arg, diagnostic switch, retry or unsourced delay is added; flush
  uses the same pinned poll timeout as READ(10) (no new timing constant).

