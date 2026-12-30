# SM8150/raphael USB DWC3 device + CDC-ECM + UDP 5140 log glue + ue0 ifnet bridge (T-M1-14 / T-M1-26 / T-M2-17 / T-M1-30)

<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->

`drivers/soc/sm8150/usb` is the portable USB bring-up core and real-device
glue for the M1 diagnostic channel:

- **DWC3 device core** (`src/sm8150_usb.c`, T-M1-14): validates board facts,
  resets the wrapper via glue, configures the six DT GCC USB clocks through
  `soc/sm8150/clock-rpmh` (mock_utmi 19.2 MHz, master 200 MHz, then cfg_noc,
  core, iface, sleep, mock_utmi, xo in DT order), invokes the HS PHY glue,
  validates `GSNPSID`, forces `GCTL.PRTCAPDIR=device`, applies the two DTS
  USB2 quirks, soft-resets the core, programs high-speed `DCFG`, installs the
  4096-byte event buffer DMA address, enables common device events, configures
  EP0 OUT/IN (64-byte high speed) and sets `DCTL.RunStop`.
- **CDC-ECM gadget logic** (`src/sm8150_usb.c`): builds the 18-byte device
  descriptor, 88-byte configuration descriptor (IAD + control/data interfaces +
  CDC header/union/Ethernet descriptors + HS notify/bulk endpoints), uppercase
  26-byte MAC string descriptor, tracks configuration/interface altsettings
  and notifications (network connection + 425,984,000 bit/s speed change),
  handles `SET_ETHERNET_PACKET_FILTER`, enforces Ethernet frame bounds
  (14..1514 bytes), Linux CDC filter rules and ZLP/padding framing on exact
  max-packet multiples.
- **Kernel log UDP 5140 framing** (`src/sm8150_usb.c`): builds and parses
  Ethernet + IPv4 + UDP frames for device `192.168.7.2` -> host `192.168.7.1`
  port 5140 with a maximum 1472-byte payload per 1514-byte ECM frame, full
  IPv4/UDP checksums, strict length/truncation/address/port validation and no
  partial writes on error. Local/peer MACs are injected at runtime (private
  lock / ADT runtime properties); no MAC, key or secret is stored here.
- **HS PHY femto-v2 sequence** (`src/sm8150_usb_phy.c`, T-M1-26): reset
  assert -> 100..150 us delay -> deassert -> the exact sm8150 init order
  (`CFG0`, `UTMI_CTRL5`, `COMMON0/1/2`, `CTRL1/2`, `UTMI_CTRL0`,
  `REFCLK_CTRL`), then the raphael `qcom,param-override-seq` pairs written as
  full 32-bit values at offsets 0x70/0x74, preserving unrelated bits under
  masks, with an optional power-on hook for the still-unmapped regulator
  rails.
- **DWC3 event/TRB/EP0/ECM engine** (`src/sm8150_usb_xfer.c`, T-M1-26):
  drains the 4096-byte event buffer (`GEVNTCOUNT` mask/EHB, 4-byte events),
  decodes device/endpoint events (device/endpoint layout from `core.h`),
  handles device reset/disconnect/connect-done, EP0 control transfers
  (`GET_STATUS`, `SET_ADDRESS` DCFG, `GET_DESCRIPTOR` device/config/language/
  runtime MAC string, `GET_CONFIGURATION`, `SET_CONFIGURATION` with
  `DEPSTARTCFG` resource index 2 and ECM endpoint enable, `GET/SET_INTERFACE`,
  CDC class `SET_ETHERNET_PACKET_FILTER`, stall/restart on unsupported
  requests), single-slot TRB transfers for notify/bulk IN/bulk OUT, CDC-ECM
  RX delivery callback, TX with ZLP framing, and error/length/state
  propagation.
- **Glue orchestration + kernel-log sink** (`src/sm8150_usb_glue.c`, T-M1-26):
  validates runtime MACs, maps DWC3/HS PHY/GCC windows, powers
  `USB30_PRIM_GDSC`, allocates the aligned DMA arena via injected callbacks,
  enables the PHY `RPMH_CXO_CLK` reference vote, runs `sm8150_usb_init`,
  starts the xfer engine with the runtime identity, binds a
  `common/kernel-log` sink that emits each record as a newline-terminated UDP
  5140 frame over ECM bulk IN, and pumps events + flush on demand. A sink
  busy result keeps the record queued (no loss, no retry loop inside the
  sink).
- **XNU glue** (`src/sm8150_usb_xnu_glue.c`, T-M1-26/T-M1-30): implements
  `raphael_kernel_usb_start()` and `raphael_kernel_usb_stage()` called from
  the exported XNU patch
  `kernel/patches/xnu-11215.81.4/core/0004-start-usb-glue-before-root-mount.patch`
  in `bsd_init()` after `net_init_run()` and before `inittodr()`/root mount
  (`raphael_kernel_mount_root()` in the HFS+ build, `vfs_mountroot()` in the
  generic path): reads runtime MACs from ADT `/chosen` properties
  (`raphael-usb-mac` / `raphael-usb-peer-mac`, generated outside the
  repository from the gitignored device lock, never printed), maps windows
  with `ml_io_map`, allocates DMA with `IOMallocContiguous`, binds
  `flush_dcache64`, `delay` and `IOFreeContiguous`, and spawns the event-pump
  kernel thread via `IOCreateThread` sleeping with
  `assert_wait_timeout`/`thread_block` at the pinned 1 ms DWC3 run/stop poll
  interval. T-M2-17 starts the `ue0` ifnet bridge after the glue start
  succeeds (failure cleans both up and returns a nonzero status without
  panic), polls its bounded TX queue in the same kernel thread, and stops the
  bridge before the glue on thread-creation failure. Successive successful
  calls are idempotent; the patch reports a nonzero start error with `printf`
  and never prevents root mount. `raphael_kernel_usb_stage()` appends the
  `stage: bsd_init pre-root-mount` and `stage: root mounted` markers to the
  existing `common/kernel-log` ring (no new boot-arg/switch); queued
  `raphael_kernel_bringup` records are preserved (no ring reset) and flushed
  by the pump thread once ECM data altsetting 1 is active.
  Earliest-safe-point evidence (T-M1-30, pinned XNU): `PE_init_iokit()` /
  `InitIOKit()` / `IOLibInit()` run before `bsd_init()`
  (`osfmk/kern/startup.c:691-717,806-824`; `iokit/Kernel/IOStartIOKit.cpp:143`;
  `iokit/Kernel/IOLib.cpp:180-221,254-268,850-901`), and `bsd_bufferinit()`
  already starts a kernel thread (`bsd/vfs/vfs_bio.c:4623-4629`), so
  `IOCreateThread`/`IOMallocContiguous`/DMA are available at `bsd_init`
  entry; `ml_io_map`/`delay`/`SecureDT` are available since `arm_init`
  (`osfmk/arm/io_map.c:101-131`; `osfmk/arm/arm_init.c:382`;
  `pexpert/arm/pe_init.c:251-380,408-444`). Because the single glue entry
  also registers `ue0`, the hook sits after `mbinit`/`dlil_init`/
  `socketinit`/`domaininit`/`bsd_autoconf`/`ether_family_init`/`net_init_run`
  (`bsd/kern/bsd_init.c:688-699,714-715,751-780,802-803,829-833,873-878`) and
  before `inittodr()`/root mount (`bsd/kern/bsd_init.c:880-913`).
- **`ue0` BSD ifnet portable core** (`include/sm8150_usb_ifnet.h`,
  `src/sm8150_usb_ifnet.c`, T-M2-17): implements ADR-0009's `ue0` Ethernet
  bridge policy without XNU dependencies: runtime MAC validation (non-zero
  unicast 6-byte value supplied by the caller; no MAC is stored), interface
  config (`ue`/unit 0, MTU 1500 = `ETH_DATA_LEN`, header 14, addr 6),
  initialized/running state machine, 14..1514-byte frame validation, RX
  delivery to the backend callback with error propagation/stats, bounded
  8-frame (8 x 1514 B) TX queue with explicit `QUEUE_FULL` backpressure,
  poll-driven transmit that retains the head frame on `ERR_BUSY` and drops
  only the failed frame on hard errors (no wedged queue), and xfer TX status
  mapping (`OK->OK`, `BUSY`/`INVALID_STATE->BUSY` link backpressure,
  frame-bounds mapping, other hard errors -> `ERR_TX`). The module carries
  the `raphael-ios18-sm8150-usb-ifnet-module` marker.
- **`ue0` XNU ifnet/dlil glue** (`include/sm8150_usb_ifnet_xnu.h`,
  `src/sm8150_usb_ifnet_xnu.c`, T-M2-17): registers `ue0` through the pinned
  XNU KPI (`ifnet_allocate` legacy `ifnet_init_params` with
  `IFNET_FAMILY_ETHERNET`/`IFT_ETHER`, `ether_demux`/`ether_add_proto`/
  `ether_del_proto`/`ether_check_multi`/`ether_frameout` callbacks,
  Ethernet broadcast, `ifnet_attach`, `ifnet_set_addrlen/hdrlen/mtu/baudrate`,
  runtime-injected `ifnet_set_lladdr`, `IFF_BROADCAST|IFF_MULTICAST|IFF_SIMPLEX|
  IFF_UP|IFF_RUNNING`), limits `SIOCSIFMTU` to 1500, converts output mbufs to
  the portable queue (freeing every mbuf, `ENOBUFS` on queue full), builds RX
  mbufs with `mbuf_gethdr`/`mbuf_copyback`/`mbuf_pkthdr_setrcvif`/
  `mbuf_pkthdr_setheader` + `mbuf_adj(14)` and `ifnet_input`, binds the xfer
  RX callback via the additive T-M2-17 glue wrapper
  `sm8150_usb_glue_set_rx_callback`, and transmits queued frames through
  `sm8150_usb_glue_tx_ecm` (the same single-slot ECM bulk IN path as the UDP
  5140 log sink; busy frames remain queued so neither path drops data). A
  mutex serializes the bridge across stack output and pump contexts.
  T-M1-26 portable APIs/behavior are unchanged; the two glue wrappers are
  additive.
- **T-M2-17 XNU KPI sources** (`pins/xnu.toml [usb_ifnet]`, pinned
  `xnu-11215.81.4` commit `d4514f0bc1d3f944c22d92e68b646ac3fb40d452`):
  `bsd/net/kpi_interface.c:181` (`ifnet_allocate`),
  `bsd/net/kpi_interface.c:650-696,1369-1377,1392-1400,1409-1417,1443-1455,2450-2453`
  (flags/MTU/addrlen/hdrlen/baudrate/lladdr),
  `bsd/net/dlil.c:8600-9100,9244-9430` (`ifnet_attach`/`ifnet_detach`),
  `bsd/net/dlil.c:3542-3547,6551-7059` (`ifnet_input`/`dlil_output`),
  `bsd/net/kpi_interface.c:1342-1353` (`ifnet_output`),
  `bsd/net/ether_if_module.c:448-589,625-687,730-747` (Ethernet family
  helpers/plumber),
  `bsd/net/ether_inet_pr_module.c:173-235,560-589` (IPv4 input/attach),
  `bsd/net/if_fake.c:3406-3417,3557-3667,3701-3708,3863-3891` (legacy ifnet
  reference shape), `bsd/sys/kpi_mbuf.h:397,638,783,832,858,1013,1070,1088`
  and `bsd/net/if_stf.c:807-827` (RX mbuf construction). The existing
  `bsd_init()` hook patch `core/0004-start-usb-glue-before-root-mount.patch`
  remains the single tree-internal change (no new patch added).

## Hardware sources

All board facts are mirrored in `boards/raphael/board.toml` `[usb]`,
`[usb_phy]`, `[usb_glue]` and checked by `tests/test_usb_driver.py` and
`tests/test_usb_glue.py` against the pinned mainline commit
`adc218676eef25575469234709c2d87185ca223a` and raphael-dts commit
`59220a048d04516e7fe1dfc094507930166a1e60` (`pins/linux-reference.toml`):

- **Wrapper/DWC3/HS PHY windows** — `sm8150.dtsi:3609-3611` (`usb@a6f8800`
  `0x400`), `sm8150.dtsi:3654-3656` (`usb@a600000` `0xcd00`),
  `sm8150.dtsi:3449-3460` (`usb_1_hsphy` `0x88e2000` `0x400`, RPMH CXO,
  `GCC_QUSB2PHY_PRIM_BCR`), wrapper reset `GCC_USB30_PRIM_BCR`
  (`sm8150.dtsi:3648`), DWC3 GIC SPI 133 `sm8150.dtsi:3657`.
- **Clocks** — `sm8150.dtsi:3618-3629` (cfg_noc/core/iface/sleep/mock_utmi/xo)
  and assigned rates `sm8150.dtsi:3631-3633` (19.2 MHz mock_utmi, 200 MHz
  master); GCC branch/RCG encodings are in `[clock]` from
  `gcc-sm8150.c` (T-M1-11).
- **Board USB2-only/quirks** — raphael-dts `raphael-sm8150.dtsi:219-247`:
  `usb2_phy0` + `usb_nop_phy`, `maximum-speed = "high-speed"`, QMP USB3/DP
  PHY disabled, HS PHY param override pairs `<0x83 0x70 0x2c 0x74>` at
  `raphael-sm8150.dtsi:226-230`. The downstream sequence writer
  `drivers/usb/phy/phy-msm-snps-hs.c:335-349,418-420` (pinned raphael-dts)
  writes each pair as `<value offset>` full 32-bit register writes; the
  property parser is at `:891-916`. `sm8150.dtsi:3659-3660` provides the
  `dis_u2_susphy_quirk` and `dis_enblslpm_quirk` flags.
- **DWC3 register/command encodings** — `drivers/usb/dwc3/core.h:54-171,
  252-275,349-362,429-503,565-599,842-886,1405-1536`; `gadget.h:23-49`;
  `core.c:134-144,304-355,544-565,969-987`;
  `gadget.c:250-278,308-451,516-571,573-653,851-926,1200-1356,2507-2615,
  2762-2783,2835-2922,3137-3297,3636-3660,4382-4520` (polling bounds 1000x1 us
  soft reset, 5000 EP command reads, 2000x1000 us Run/Stop);
  `ep0.c:36-87,223-303,595-690,789-980,1067-1220`.
- **HS PHY femto-v2 sequence** — `drivers/phy/qualcomm/phy-qcom-snps-femto-v2.c`:
  register offsets/bitfields `:20-21,30-31,33-36,39-41,43-44,46-47,49-52,
  54-58,60-62,64-66`; write-mask readback `:169-180`; compatible match
  `:499`; init reset/delay/sequence `:403-465`; regulator names `:75-78`.
- **GCC reset/PDSC** — `drivers/clk/qcom/gcc-sm8150.c:3460-3467`
  (`usb30_prim_gdsc` gdscr 0xf004, POLL_CFG_GDSCR), `:3706` (PHY BCR
  0x12000), `:3717` (wrapper BCR 0xf000); `drivers/clk/qcom/reset.c:19,25-42`
  (assert/deassert write/readback and 1 us default delay);
  `drivers/clk/qcom/gdsc.c:20-34,49,60-81,103-116,139-187,279-293`
  (SW_COLLAPSE, POWER_UP_COMPLETE bit16, 1500 us poll, 1 us post-enable).
- **CDC-ECM descriptors/requests** — `f_ecm.c:40-350,364-430,457-607,
  700-779`; `uapi/linux/usb/cdc.h:15-52,62-69,100-109,134-145,233-307`;
  `uapi/linux/usb/ch9.h:47-64,237-277,288-307,315-324,350-426,430-463`;
  `include/linux/usb/composite.h:55` (`USB_MS_TO_HS_INTERVAL(32) = 9`);
  `u_ether.c:53,221-272,490-573,683-709`; `u_ether.h:85-88,282-293`;
  `uapi/linux/if_ether.h:32-38` (ETH_HLEN=14, ETH_FRAME_LEN=1514,
  ETH_DATA_LEN=1500).
- **Gadget identity** — `drivers/usb/gadget/legacy/ether.c:115-116,180`
  (VID 0x0525 / PID 0xa4a1 / language 0x0409); `bcdDevice` 0x0100 and
  `bMaxPower` 0x32 (100 mA) are project descriptor choices.
- **Network channel** — `docs/ARCHITECTURE.md#8.2` and `AGENTS.md`:
  host `192.168.7.1` / device `192.168.7.2`, UDP 5140; `tools/device logs`
  appends datagram payload bytes verbatim. IPv4/UDP headers/checksums follow
  RFC 791/RFC 768; max log payload = 1500 - 20 - 8 = 1472 bytes.
- **XNU glue anchors** — `pins/xnu.toml [usb]`:
  `bsd/kern/bsd_init.c:873-878,880-913` (T-M1-30 early-log hook after
  `net_init_run` before `inittodr`/root mount),
  `osfmk/kern/startup.c:623-643,691-717,806-824`,
  `iokit/Kernel/IOStartIOKit.cpp:131-160`,
  `iokit/Kernel/IOLib.cpp:180-221,254-268,850-901`,
  `bsd/vfs/vfs_bio.c:4623-4629`, `bsd/kern/bsd_init.c:688-699,714-715,
  751-780,802-803,829-833,873-878`,
  `osfmk/arm/io_map.c:101-131`, `osfmk/arm/arm_init.c:382`,
  `pexpert/arm/pe_init.c:251-380,408-444`,
  `osfmk/arm64/machine_routines.c:1788-1794`,
  `osfmk/kern/clock.c:1632-1636`, `iokit/IOKit/IOLib.h:243-260`,
  `osfmk/arm/caches_internal.h:43`,
  `osfmk/arm64/caches_asm.s:440-447`, `pexpert/pexpert/device_tree.h:126-130,
  234,303-304`, `osfmk/arm/arm_init.c:545-549`,
  `osfmk/kern/sched_prim.h:765-766,778-782`.

## Runtime MAC injection

- `boot/adt/adt.py generate --usb-mac-from-lock [--device-lock <path>]` reads
  the gitignored private device lock at runtime (`[private_note].usb_mac`
  falling back to `wifi_mac`, plus `[private_note].usb_peer_mac`), validates
  both as non-zero unicast MACs, and writes 6-byte binary `/chosen` properties
  `raphael-usb-mac` / `raphael-usb-peer-mac` into the generated ADT. The tool
  never prints either value; the manifest records only
  `usb_mac_injected` / `usb_peer_mac_injected` booleans.
- The XNU glue reads those properties with `SecureDTLookupEntry` /
  `SecureDTGetProperty`; values remain in memory only, are never printed and
  never enter the repository. Tests use synthetic MAC byte arrays only.
- The current private lock has `wifi_mac` but no `usb_peer_mac`; T-M1-16 must
  add `usb_peer_mac` (matching the host USB interface address) to the
  gitignored lock before generating the runtime ADT, or configure the host
  interface to the injected peer MAC. This pending input is tracked in
  `docs/STATUS.md`.

## Pending evidence / deliberate limits

- **Regulators/GDSC**: USB30_PRIM_GDSC is powered on using the pinned GDSC
  sequence; HS PHY regulator rails (`vdda-pll`/`vdda33`/`vdda18`, named only
  in femto-v2) have no raphael board mapping yet, so `phy_power` stays an
  optional injected hook and T-M1-16 must verify rail state.
- **Interrupts**: DWC3 GIC SPI 133 (`sm8150.dtsi:3657`) is recorded but XNU's
  Apple-interrupt-controller path is not adapted for SM8150; the minimal
  glue polls the event buffer from a kernel thread at the pinned 1 ms
  run/stop poll interval. No interrupt-controller binding is claimed.
- **USB3/QMP PHY is intentionally not supported** (board is high-speed USB2
  with `usb_nop_phy`, QMP USB3/DP PHY disabled in the raphael DTS).
- **Local MAC is runtime-injected only**; no real MAC/keys in repo. The ECM
  descriptor exposes the runtime MAC string (uppercase 12-hex UTF-16LE), and
  log frames require both MACs from glue/ADT runtime injection.
- **No SSH server (T-M1-15), Wi-Fi, USB host/mass storage, retries or
  diagnostic boot-args** are in scope. No on-device enumeration/UDP 5140
  evidence yet (T-M1-16).
- **T-M2-17 limits**: the ue0 bridge is host-tested with synthetic
  ifnet/mbuf/glue backends and compiled locally against XNU KPI references;
  no full XNU link or on-device IPv4/DHCP/default-route/SSH evidence yet
  (T-M2-16, after T-M1-16/T-M2-02/T-M2-10/T-M2-03/T-M2-13/T-M2-14). The
  interface is created up/running at glue start; `IFF_RUNNING` is not toggled
  on USB connect/disconnect events, only `SIOCSIFMTU`=1500 is handled by the
  ioctl (no SIOCSIFLLADDR/multicast filter programming), and userland payload
  setup (ifconfig/route/DNS, init/SSH) is out of scope.

## Files and verification

- `include/sm8150_usb.h`, `src/sm8150_usb.c` — T-M1-14 core; link_check symbol
  `sm8150_usb_init`, marker `raphael-ios18-sm8150-usb-module`.
- `include/sm8150_usb_phy.h`, `src/sm8150_usb_phy.c` — HS PHY sequence.
- `include/sm8150_usb_xfer.h`, `src/sm8150_usb_xfer.c` — event/TRB/EP0/ECM
  engine.
- `include/sm8150_usb_glue.h`, `src/sm8150_usb_glue.c` — orchestration, GDSC,
  DMA, kernel-log UDP 5140 sink.
- `include/sm8150_usb_xnu.h`, `src/sm8150_usb_xnu_glue.c` — XNU glue entry
  `raphael_kernel_usb_start()` and event-pump thread.
- `include/sm8150_usb_ifnet.h`, `src/sm8150_usb_ifnet.c` — T-M2-17 portable
  `ue0` ifnet bridge core (MAC/frame validation, bounded TX queue/backpressure,
  RX delivery, xfer status mapping).
- `include/sm8150_usb_ifnet_xnu.h`, `src/sm8150_usb_ifnet_xnu.c` — T-M2-17
  XNU ifnet/dlil/mbuf glue for `ue0` (registration/attrs/flags/lladdr/RX/TX/
  stop) using the additive `sm8150_usb_glue_set_rx_callback` /
  `sm8150_usb_glue_tx_ecm` wrappers.
- `tests/test_usb.c` (`sm8150_usb_host`), `tests/test_usb_phy.c`
  (`sm8150_usb_phy_host`), `tests/test_usb_xfer.c`
  (`sm8150_usb_xfer_host`), `tests/test_usb_glue.c`
  (`sm8150_usb_glue_host`, including log-sink/ifnet TX coexistence and
  pre-populated bringup ring flushing), `tests/test_usb_ifnet.c`
  (`sm8150_usb_ifnet_host`), `tests/test_usb_xnu_glue.c`
  (`sm8150_usb_xnu_glue_host`, T-M1-30: synthetic XNU/glue/ifnet mocks with
  the real kernel-log ring for MAC failure, glue/ifnet/thread failure
  cleanup, idempotent start, pump wait/poll order, stage markers and
  callback bindings) — host tests with synthetic backends;
  `tests/test_usb_ifnet_xnu.c` is compiled by `tests/test_usb_ifnet.py`
  against synthetic XNU KPI headers.
- `tests/test_usb_driver.py`, `tests/test_usb_glue.py`,
  `tests/test_usb_ifnet.py` — board/header/pin sync, validator negatives,
  module/manifest/patch wiring, runtime MAC injection tests, XNU glue mock
  harness and C host test mutations (portable core + XNU glue).
- `module.json` — `subsystem = "usb"`, depends on `common/kernel-log` and
  `soc/sm8150/clock-rpmh`, exports all public headers.

Commands:

```sh
./tools/build drivers
./tools/check
RAPHAEL_HFS_TARBALL=<cached hfs tarball> ./tools/xnu-tree verify <worktree>
```

## T-M1-26 source map (`[usb_phy]` / `[usb_glue]`)

Every hardware/register/timing fact in the new board sections has a pinned
citation (raw HTTP 200 verified for the new mainline/raphael-dts paths):

- `[usb_glue] irq_gic_spi` — `arch/arm64/boot/dts/qcom/sm8150.dtsi:3657`
- `[usb_glue] gdsc_gdscr_offset` — `drivers/clk/qcom/gcc-sm8150.c:3460-3467`
- `[usb_glue] qusb2phy_prim_bcr_offset` — `drivers/clk/qcom/gcc-sm8150.c:3706`
- `[usb_glue] usb30_prim_bcr_offset` — `drivers/clk/qcom/gcc-sm8150.c:3717`
- `[usb_glue] gdsc_sw_collapse_mask` — `drivers/clk/qcom/gdsc.c:26`
- `[usb_glue] gdsc_enable_delay_us` — `drivers/clk/qcom/gdsc.c:293`
- `[usb_glue] gdsc_power_up_complete` — `drivers/clk/qcom/gdsc.c:31`
- `[usb_glue] gdsc_power_down_complete` — `drivers/clk/qcom/gdsc.c:32`
- `[usb_glue] gdsc_cfg_offset` — `drivers/clk/qcom/gdsc.c:34`
- `[usb_glue] gdsc_status_poll_timeout_us` — `drivers/clk/qcom/gdsc.c:49`
- `[usb_glue] reset_delay_us` — `drivers/clk/qcom/reset.c:19`
- `[usb_glue] reset_mask` — `drivers/clk/qcom/reset.c:25-42`
- `[usb_glue] geventsiz_intmask` — `drivers/usb/dwc3/core.h:350`
- `[usb_glue] ep0_buffer_size` — `drivers/usb/dwc3/core.h:48`
- `[usb_glue] event_buffer_size` — `drivers/usb/dwc3/core.h:54`
- `[usb_glue] event_count_mask` — `drivers/usb/dwc3/core.h:78`
- `[usb_glue] event_count_ehb` — `drivers/usb/dwc3/core.h:79`
- `[usb_glue] ep0_setup_trb_len` — `drivers/usb/dwc3/ep0.c:288-289`
- `[usb_glue] status_poll_interval_us` — `drivers/usb/dwc3/gadget.c:2606`
- `[usb_glue] ep0_trb_count` — `drivers/usb/dwc3/gadget.c:4569-4571`
- `[usb_phy] compatible` — `arch/arm64/boot/dts/qcom/sm8150.dtsi:3450-3451`
- `[usb_phy] param_override` — `arch/arm64/boot/dts/qcom/xiaomi/overlay/raphael/raphael-sm8150.dtsi:226-230`
- `[usb_phy] utmi_ctrl0_offset, utmi_ctrl0_sleepm` — `drivers/phy/qualcomm/phy-qcom-snps-femto-v2.c:20-21`
- `[usb_phy] utmi_ctrl5_offset, utmi_ctrl5_por` — `drivers/phy/qualcomm/phy-qcom-snps-femto-v2.c:30-31`
- `[usb_phy] ctrl_common0_fsel_mask, ctrl_common0_offset, ctrl_common0_siddq` — `drivers/phy/qualcomm/phy-qcom-snps-femto-v2.c:33-36`
- `[usb_phy] ctrl_common1_offset, ctrl_common1_pllbtune, ctrl_common1_vbusvldextsel0` — `drivers/phy/qualcomm/phy-qcom-snps-femto-v2.c:39-41`
- `[usb_phy] reset_delay_max_us, reset_delay_min_us` — `drivers/phy/qualcomm/phy-qcom-snps-femto-v2.c:409`
- `[usb_phy] ctrl_common2_offset, ctrl_common2_vregbypass` — `drivers/phy/qualcomm/phy-qcom-snps-femto-v2.c:43-44`
- `[usb_phy] ctrl1_offset, ctrl1_vbusvldext0` — `drivers/phy/qualcomm/phy-qcom-snps-femto-v2.c:46-47`
- `[usb_phy] ctrl2_offset, ctrl2_usb2_auto_resume, ctrl2_usb2_suspend_n, ctrl2_usb2_suspend_n_sel` — `drivers/phy/qualcomm/phy-qcom-snps-femto-v2.c:49-52`
- `[usb_phy] override_x0_offset, override_x1_offset, override_x2_offset, override_x3_offset, param_ovrd_mask` — `drivers/phy/qualcomm/phy-qcom-snps-femto-v2.c:54-58`
- `[usb_phy] cfg0_cmn_ctrl_override_en, cfg0_datapath_ctrl_override_en, cfg0_offset` — `drivers/phy/qualcomm/phy-qcom-snps-femto-v2.c:60-62`
- `[usb_phy] refclk_ctrl_offset, refclk_sel_default, refclk_sel_mask` — `drivers/phy/qualcomm/phy-qcom-snps-femto-v2.c:64-66`
