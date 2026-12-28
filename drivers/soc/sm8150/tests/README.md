# SM8150/raphael M1 bring-up host integration harness (T-M1-22)

<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->

`m1_bringup_host.c` links the already-accepted portable cores
(`protocol/power-policy`, `soc/sm8150/clock-rpmh`, `soc/sm8150/platform`,
`soc/sm8150/cpu`, `soc/sm8150/ufs`, `soc/sm8150/usb`) against one shared
synthetic backend set and runs the M1 initialization order without touching a
device or real hardware:

```
clock-rpmh init -> platform init (PON/RTC) -> CPU init/version/topology/
CPUSS clocks -> UFS init/prepare clocks/read root/mount read-only ->
USB init/prepare clocks/ECM init/log frame build
```

Synthetic backends and state recording:

- `cmd_db` image with `xo.lvl` at a synthetic resource address; the clock
  module must resolve it and use it for CXO/CXO_A votes.
- GCC MMIO register bank (`[clock].gcc_base..+size`) with RCG update-bit
  auto-clear and per-address read/write failure injection.
- SPMI PMIC register array (PON/RTC windows) with per-address failure
  injection, PON revision and RTC seconds fixture.
- PSCI call recorder returning configurable version/CPU_ON/SYSTEM_OFF/
  SYSTEM_RESET results and transport failure injection.
- UFS controller/read/mount callbacks with synthetic sector contents and
  per-callback failure injection.
- USB DWC3 register bank + wrapper reset/PHY callbacks (synthetic event-buffer
  DMA and runtime MACs passed by test fixtures, never board/private values).
- Unified event log recording MMIO/RPMh/SPMI/PSCI/UFS/USB-hook calls, args,
  failures and ordering; Python tests verify the expected GCC write sequence
  and board-derived macros against `boards/raphael/board.toml`.

## Result and failure matrix covered

| Area | Happy-path checks | Failure / negative checks |
| --- | --- | --- |
| Pre-init guards | topology accessors valid before init | clock/platform/cpu/ufs/usb operations reject uninitialized state without backend access |
| clock-rpmh | cmd-db `xo.lvl` resolution, fixed CXO rate, vote forwarding | NULL/missing callbacks, bad magic, missing/zero resource, truncated header, invalid state/address, RPMh send transport failure without retry |
| platform | PON revision read, RTC enable, RTC read/write sequence, SPMI whitelist, reboot without trigger | PON revision read, RTC ctrl read, RTC enable write, RTC get/set transport failures; out-of-window/PON public writes; no trigger returns `UNSUPPORTED` |
| cpu | PSCI_VERSION probe, 8-core MPIDR/capacity/freq-domain topology, CPUSS clock order, secondary core start, platform trigger adapter | NULL/missing callback, HVC conduit, PSCI transport failure, negative version, PSCI < 0.2, CPUSS clock write failure + recovery, partial secondary start on PSCI error/transport failure, zero entry rejection |
| ufs | controller config/init once, DT clock order + CXO vote, root partition geometry, start/end LBA reads, read-only mount descriptor | NULL/missing callbacks, controller failure, clock failure before ref_clk + recovery, rejected reads (boot/out-of-range/cross-end/zero sectors/NULL/small buffer/invalid id), unconditional write lock, read/mount transport failure without retry |
| usb | reset -> clocks/rates -> PHY -> DWC3 device/high-speed/event-buffer/EP0/RunStop, post-init endpoint enable, assigned rate readback, board network facts | invalid backend args, reset/clock/rate/PHY/MMIO read+write/delay failures, unknown GSNPSID, host mode, soft-reset timeout at pinned poll bounds, EP command error, standalone clock prep sequence |
| ECM / log UDP | descriptor sizes/fields, configuration/data interface/notify, class request, TX/RX framing/ZLP/filter, 1..1472-byte log frames, Ethernet+IPv4+UDP header/check/address/port roundtrip | invalid identity/MAC, ECM state guards, filter drop, frame too short/long, buffer too small with output unchanged, zero/oversized log payload, wrong dest IP/port, rotated/truncated/checksum errors, parse output unchanged |
| integrated | full cross-module phase order, combined clock write sequence, PON/RTC/UFS/USB board params, UFS read then read-only mount then rejected write, ECM/log frame via USB, RPMh CXO release/rollback/CXO_A aggregation/vote recovery, platform reboot/halt/poweroff via CPU PSCI trigger | RPMh failure rollback observable via peer aggregation, PSCI reset failure propagates as `PLATFORM_ERR_TRIGGER`, halt primary SYSTEM_OFF failure falls back to hard reset, SPMI failure during reboot stops before trigger |

## Running

```sh
./drivers/soc/sm8150/tests/run_tests.sh [output-dir]
python3 -m unittest tests.test_m1_bringup -v
./tools/check
./tools/build drivers   # existing 7/7 module tests remain unchanged
```

`tests/test_m1_bringup.py` is discovered by `./tools/check`. It also mutates
temporary copies of module sources (RPMh rollback, platform RTC failure
swallowing, CPU clock failure swallowing, UFS clock order, UFS write lock,
UFS read-only mount flag, USB reset failure swallowing, USB log payload limit)
and requires the C harness to fail each time.

## Not covered (real-device glue remains T-M1-16)

No XNU/IOKit glue, real GCC/RPMh RSC/TCS MMIO/DMA transport, SPMI PMIC arbiter
transport, PSCI SMC/ATF execution, UFSHCI/QMP PHY/XNU HFS+ VFS mount binding,
DWC3 HS PHY register sequence/event/TRB engine, runtime MAC injection,
interrupts, firmware loading, rootfs or on-device enumeration/log evidence is
implemented or claimed here. All hardware addresses/parameters come from the
existing module contracts and board facts; this harness is host-only.
