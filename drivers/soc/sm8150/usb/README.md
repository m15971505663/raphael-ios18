# SM8150/raphael minimal USB DWC3 device + CDC-ECM + UDP log (T-M1-14)

<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->

`drivers/soc/sm8150/usb` is the portable USB bring-up core for the M1
diagnostic channel:

- **DWC3 device core** (`sm8150_usb_init`, `sm8150_usb_prepare_clocks`,
  `sm8150_usb_dwc3_ep_enable`): validates board facts, resets the wrapper via
  kernel glue, configures the six DT GCC USB clocks through
  `soc/sm8150/clock-rpmh` (mock_utmi 19.2 MHz, master 200 MHz, then cfg_noc,
  core, iface, sleep, mock_utmi, xo in DT order), invokes the HS PHY glue,
  validates `GSNPSID`, forces `GCTL.PRTCAPDIR=device`, applies the two DTS
  USB2 quirks, soft-resets the core, programs high-speed `DCFG`, installs the
  4096-byte event buffer DMA address, enables the common device events,
  configures EP0 OUT/IN (64-byte high speed) and sets `DCTL.RunStop`.
- **CDC-ECM gadget logic**: builds the 18-byte device descriptor, 88-byte
  configuration descriptor (IAD + control/data interfaces + CDC header/union/
  Ethernet descriptors + HS notify/bulk endpoints), uppercase 26-byte MAC
  string descriptor, tracks configuration/interface altsettings and
  notifications (network connection + 425,984,000 bit/s speed change), handles
  `SET_ETHERNET_PACKET_FILTER`, and enforces Ethernet frame bounds
  (14..1514 bytes), Linux CDC filter rules and ZLP/padding framing on exact
  max-packet multiples.
- **Kernel log UDP 5140 framing**: builds and parses Ethernet + IPv4 + UDP
  frames for device `192.168.7.2` → host `192.168.7.1` port 5140 with a
  maximum 1472-byte payload per 1514-byte ECM frame, full IPv4/UDP checksums,
  strict length/truncation/address/port validation and no partial writes on
  error. Local/peer MACs are injected at runtime (private lock/glue); no MAC,
  key or secret is stored in the repository.

Portable C11 only: no libc calls, no allocation, no locks/IOKit, no embedded
board constants outside the public header/board sync tests.

## Hardware sources

All board facts are mirrored in `boards/raphael/board.toml [usb]` and checked
by `tests/test_usb_driver.py` against the pinned mainline commit
`adc218676eef25575469234709c2d87185ca223a` (`pins/linux-reference.toml`) and
raphael-dts commit `59220a048d04516e7fe1dfc094507930166a1e60`:

- **Wrapper/DWC3/HS PHY windows** — `sm8150.dtsi:3609-3611` (`usb@a6f8800`
  `0x400`), `sm8150.dtsi:3654-3656` (`usb@a600000` `0xcd00`),
  `sm8150.dtsi:3449-3460` (`usb_1_hsphy` `0x88e2000` `0x400`, RPMH CXO,
  `GCC_QUSB2PHY_PRIM_BCR`), wrapper reset `GCC_USB30_PRIM_BCR`
  (`sm8150.dtsi:3648`).
- **Clocks** — `sm8150.dtsi:3618-3629` (cfg_noc/core/iface/sleep/mock_utmi/xo)
  and assigned rates `sm8150.dtsi:3631-3633` (19.2 MHz mock_utmi, 200 MHz
  master); GCC branch/RCG encodings are in `[clock]` from
  `gcc-sm8150.c` (T-M1-11).
- **Board USB2-only/quirks** — raphael-dts `raphael-sm8150.dtsi:219-247`:
  `usb2_phy0` + `usb_nop_phy`, `maximum-speed = "high-speed"`, QMP USB3/DP
  PHY disabled, HS PHY param override pairs `<0x83 0x70 0x2c 0x74>`.
  `sm8150.dtsi:3659-3660` provides the `dis_u2_susphy_quirk` and
  `dis_enblslpm_quirk` flags.
- **DWC3 register/command encodings** — `drivers/usb/dwc3/core.h:54-171,
  252-275,349-362,429-503,565-599,842-886`; `gadget.h:23-49`;
  `core.c:134-144,304-355,544-565,969-987`;
  `gadget.c:250-278,308-451,516-571,573-653,851-926,2507-2615,2762-2783,
  2835-2922,3137-3297` (polling bounds 1000×1 us soft reset, 5000 EP command
  reads, 2000×1000 us Run/Stop).
- **CDC-ECM descriptors/requests** — `f_ecm.c:40-350,364-430,457-607,
  700-779`; `uapi/linux/usb/cdc.h:15-52,62-69,100-109,134-145,233-307`;
  `uapi/linux/usb/ch9.h:47-64,237-277,288-307,315-324,350-426,430-463`;
  `include/linux/usb/composite.h:55` (`USB_MS_TO_HS_INTERVAL(32) = 9`);
  `u_ether.c:53,221-272,490-573,683-709`; `u_ether.h:85-88,282-293`;
  `uapi/linux/if_ether.h:32-38` (ETH_HLEN=14, ETH_FRAME_LEN=1514,
  ETH_DATA_LEN=1500).
- **Network channel** — `docs/ARCHITECTURE.md#8.2` and `AGENTS.md`:
  host `192.168.7.1` / device `192.168.7.2`, UDP 5140; tools/device logs
  appends datagram payload bytes verbatim. IPv4/UDP headers/checksums follow
  RFC 791/RFC 768; max log payload = 1500 − 20 − 8 = 1472 bytes.

## Pending evidence / deliberate limits

- **Kernel-glue MMIO/PHY/event/TRB/IOKit path not implemented here.** The
  portable core calls `mmio_read32/write32`, `delay_us`, `reset_controller`,
  `phy_init` and consumes a 4096-byte event-buffer DMA address from glue.
  Actual HS PHY register sequence (including the two DTS override pairs),
  wrapper bus/reset/clock sequencing, DWC3 event/TRB ring handling, EP0
  setup/control transfer loop and XNU IOKit attachment remain kernel-glue
  work; no unsourced register/delay is invented.
- **USB3/QMP PHY is intentionally not supported** (board is high-speed USB2
  with `usb_nop_phy`, QMP USB3/DP PHY disabled in the raphael DTS).
- **Local MAC is runtime-injected only**; no real MAC/keys in repo. The ECM
  descriptor exposes the runtime MAC string (uppercase 12-hex UTF-16LE), and
  log frames require both MACs from glue/private lock.
- **No SSH server (T-M1-15), Wi-Fi, USB host/mass storage, control-transfer
  engine, retries or diagnostic boot-args** are in scope. No on-device
  enumeration/UDP 5140 evidence yet (T-M1-16).

## Files and verification

- `include/sm8150_usb.h` — public constants, register/descriptor/frame facts,
  status codes, backend/ECM/log contracts and source citations.
- `src/sm8150_usb.c` — DWC3 init/clocks/EP config, ECM descriptors/state/
  notify/filter/frame logic and UDP log builder/parser; link_check symbol
  `sm8150_usb_init`, marker `raphael-ios18-sm8150-usb-module`.
- `tests/test_usb.c` — host tests (`sm8150_usb_host`) covering board config,
  DWC3 init sequence/failure propagation/timeouts, endpoint encoding, ECM
  descriptors/bounds/filter/ZLP/notify/class requests and log UDP frame
  length/checksum/truncation/out-of-bounds.
- `module.json` — `subsystem = "usb"`, depends on `soc/sm8150/clock-rpmh`,
  exports `include/sm8150_usb.h`.
- `tests/test_usb_driver.py` — board/header/source pin sync, schema negative
  cases, module wiring and mutation checks that force the C host test to fail
  when descriptor lengths, buffer bounds, ECM frame bounds/alignment, log UDP
  limits/checksums or error propagation are broken.

Commands:

```sh
./tools/build drivers
./tools/check
```
