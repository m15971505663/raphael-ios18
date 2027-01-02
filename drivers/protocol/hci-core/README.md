# hci-core portable protocol module (HCI/H4 framing codec)

<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->

`drivers/protocol/hci-core` is the pure C11 Bluetooth HCI/H4 framing core for
the raphael-ios18 `bluetooth` subsystem (task T-M3-02). It owns the wire
format only: H4 packet indicators, HCI command/ACL encoding, HCI event/ACL
body parsing, and an incremental byte-stream decoder with Qualcomm in-band
sleep (IBS) handling. No UART/GENI access, no MMIO, no locking, no
allocation, no recursion, no libc calls; the UART glue (later task) moves
bytes and this module frames them.

## Line protocol facts (raphael, WCN3990)

- The raphael Bluetooth UART carries **plain H4** (Bluetooth Core Spec
  Vol 4 Part A): a one-byte packet indicator `0x01` command, `0x02` ACL,
  `0x03` SCO, `0x04` event, followed by the HCI header and payload. It is
  **not BCSP** — no CRC, no slip escaping, no frame sync octets are
  implemented here (reference: hackios-raphael
  `kernel/bsd/dev/hakios.raphael-bt.c:144`).
- After QCA firmware/NVM download the controller answers with the vendor
  event `04 ff ...` (event code `0xff`) and vendor commands use OGF `0x3f`
  (same source, lines 127-134); the parser helpers therefore treat event
  codes as plain bytes with no OGF filtering.
- Qualcomm IBS single-byte control messages (`0xfc` WAKE_ACK, `0xfd`
  WAKE_IND, `0xfe` SLEEP_IND, Linux `drivers/bluetooth/hci_qca.c` semantics)
  appear **between** packets. They are not H4 indicators.

## Files

- `include/hci_core.h` exported C11 interface and ABI constants.
- `src/hci_core.c` pure codec implementation.
- `tests/test_hci_core.c` host test (known-answer vectors, streaming
  equivalence over 50 deterministic random slicing schemes, resync,
  oversized-drop, boundary frames, plus a `fuzz` argv mode that consumes
  repeated `[4-byte LE length][bytes]` groups, one fresh decoder per group).
- `tests/test_hci_core.py` host test runner: compiles the C test with
  `-std=c11 -O2 -fno-builtin -Wall -Wextra -Werror -Wsign-conversion`
  (zero warnings), runs it, verifies zero undefined symbols in the
  freestanding object with `nm`, runs a strict UBSan build, feeds 2000
  deterministic random byte streams (heavy in `0x01`/`0x04`/`0xfc`
  decoys) through the `fuzz` mode, and checks four C source mutation
  negative cases. An ASan+UBSan build is additionally compiled and run;
  on hosts whose kernel refuses ASan's shadow mapping (checked with a
  minimal probe, as on the current development host) that run is skipped
  with an explicit skip reason and still executes in CI.

## Buffer bound and oversized policy

The decoder body buffer is `HCI_H4_MAX_PACKET_BODY = 4104` bytes
(4-byte ACL header + 4100 payload). Once a packet header declares a payload
long enough to exceed that bound, the packet is **skipped whole**: the
header bytes already consumed count toward the packet, the declared payload
bytes are consumed and discarded without buffering, `oversized_dropped`
counts the packet, and the decoder returns to idle only after the declared
end. The stale remainder of a corrupt long packet is therefore never
reinterpreted as packet headers; a well-formed packet following an
oversized one is delivered intact. Bytes already inside a packet are always
payload — indicator-like values (`0x01`, `0x04`) and IBS-like values
(`0xfc`) inside a payload never split a packet.

## IBS semantics

IBS handling is selected explicitly at `hci_h4_decoder_init` via
`HCI_H4_IBS_ENABLED` / `HCI_H4_IBS_DISABLED`. When enabled, an IBS byte
encountered **while the decoder is idle** is reported through the sink as a
standalone one-byte message (type = the IBS byte, body = NULL, len = 0) and
counted in `ibs_count`; the decoder stays idle. An IBS byte encountered
mid-packet is an ordinary payload byte. When IBS is disabled, `0xfc`/
`0xfd`/`0xfe` encountered while idle are invalid indicator bytes and count
as resynchronisation bytes.

ISO (`0x05`) is deliberately unsupported (no BLE audio path on this
device): an idle-state `0x05` is discarded and counted as a resynchronisation
byte, same as any other unknown indicator.

## Interface summary

| Function | Contract |
| --- | --- |
| `hci_h4_encode_cmd` | validates `param_len <= 255`, `params != NULL` when `param_len > 0`, capacity `>= 4 + param_len` **before** the first store; writes `[0x01][opcode LE16][plen][params]`; on error the output buffer is untouched |
| `hci_h4_encode_acl` | validates `handle <= 0x0fff`, `pb_flag/bc_flag <= 3`, `data_len <= 0xffff`, `data != NULL` when `data_len > 0`, capacity `>= 5 + data_len` before the first store; writes `[0x02][h16 LE16][dlen LE16][data]` with `h16 = handle \| (pb << 12) \| (bc << 14)`; on error untouched |
| `hci_h4_parse_event` | input is the packet **body without the indicator byte**; requires `len >= 2` and strict `len == 2 + buf[1]` (shorter or longer → `HCI_H4_ERR_TRUNCATED`); outputs code + parameter slice |
| `hci_h4_parse_cmd_complete` | input is a Command Complete parameter block; requires `param_len >= 3`; outputs `num_packets` and `opcode` LE16 |
| `hci_h4_parse_acl` | input is the packet body without the indicator byte; requires `len >= 4` and strict `len == 4 + dlen`; outputs 12-bit handle, `(h16 >> 12)` flag nibble split as `pb_flag = (h16 >> 12) & 3` / `bc_flag = (h16 >> 14) & 3`, and the data slice |
| `hci_h4_decoder_init/feed/idle` | streaming decoder as described above; identical delivery for any slice boundaries |

Decoder statistics: `frames_ok`, `ibs_count`, `resync_bytes`,
`oversized_dropped`. A sink of NULL still advances the counters.

## Sources

- Bluetooth Core Specification Vol 4 Part A (H4 packet indicators and
  packet header layouts); idea-level reference only, independently
  reimplemented.
- Linux `drivers/bluetooth/hci_qca.c` (Qualcomm IBS single-byte semantics),
  mainline commit `adc218676eef25575469234709c2d87185ca223a` pinned in
  `pins/linux-reference.toml`.
- hackios-raphael `kernel/bsd/dev/hakios.raphael-bt.c:127-144` (raphael
  plain-H4 line discipline, QCA vendor event `0xff` after firmware download).

## Limits / untested

- Portable host-side codec only: not registered in `boards/raphael/
  modules.toml` (no `module.json`), not linked into the kernel build, not
  connected to the UART/GENI driver, no on-device verification. Real
  traffic framing (firmware download `04 ff` vendor events, IBS timing
  against the WCN3990 UART) remains untested until the UART glue task.
- ACL stream frames in the mixed-stream host test stay <= 1024 payload
  bytes; the 4104 bound is exercised exactly at both edges (a declared
  4100-payload ACL frame is delivered whole, a declared 4101-payload ACL
  frame is skipped whole) plus a declared 0xffff-payload recovery test.
