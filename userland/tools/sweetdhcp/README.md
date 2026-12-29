# sweetdhcp

<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->

`sweetdhcp [interface]` (default `en0`) asks configd's IPConfiguration plugin
to configure the interface by DHCP using the evidenced `ipconfig_set_service`
MIG request (subsystem 20000, routine 20011) with an out-of-line binary plist
`{ConfigMethod = DHCP}`.

- `src/sweetdhcp_core.c` / `include/sweetdhcp_core.h`:
  - interface validation: 1..15 chars `[A-Za-z0-9._-]`, not starting with
    `-`/`.`; default `en0`;
  - deterministic 64-byte bplist00 encoder for `{"ConfigMethod":"DHCP"}`;
  - 72-byte Mach MIG request builder: complex header bits
    (`COPY_SEND`/`MAKE_SEND_ONCE`), `msgh_id=20011`, one OOL descriptor
    (`MACH_MSG_VIRTUAL_COPY`, `MACH_MSG_OOL_DESCRIPTOR`, plist pointer/size),
    NDR little-endian record, 16-byte NUL-padded interface name,
    `method_length`;
  - 168-byte reply parser: `msgh_size` bounds, `result`, `service[128]`
    (bounded NUL termination), `status`; status names 0..7 + unknown;
  - RFC 2131 DHCPv4 portable codec: DISCOVER (251 B) / REQUEST (263 B)
    builders and OFFER/ACK parser (option 53/50/54/55/1/3/6/51, magic cookie,
    broadcast flag, truncation/malformed checks).
- `src/sweetdhcp_main.c`: declares the Mach/bootstrap symbols against
  libSystem, looks up `com.apple.network.IPConfiguration`, sends the request
  via `mach_msg`, parses the reply, and prints
  `sweetdhcp: setservice <if> DHCP -> <status> (<name>) service <service>`.

Exit codes: `0` status 0; `2` usage/invalid interface; `3` encode failure;
`4` service lookup failure; `5` mach_msg failure/malformed reply; `6` remote
`result` non-zero; `7` setservice status non-zero.

Evidence/limits: workspace `2026-12-26-opt4` records (setservice en0 DHCP,
`sweet-wifinet.sh` retry helper) and the workspace binary/source wire layout
were used as leads. On iOS 18 the configd/IPConfiguration plugin owns the
actual DHCP frame exchange, so the tool triggers configuration rather than
reimplementing a socket DHCP client; the RFC 2131 codec is linked and
host-tested for the future raw `ue0`/recovery path. Service availability and
lease effect on the new rootfs/kernel remain pending T-M2-16.
