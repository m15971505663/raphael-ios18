# btqca-core — WCN3990 EDL TLV download core (T-M3-04)

Pure C11 freestanding core for the Qualcomm WCN3990 UART Bluetooth
firmware/config download protocol: EDL TLV image parsing/validation, the
WCN3990 NVM tag overrides, the whole-file 243-byte segment slicing plan,
the H4 vendor command packet encoding (opcode `0xFC00`) and the WCN3990
vendor event response validation. No UART, GENI, MMIO, allocation,
recursion or libc calls — the UART glue task moves bytes, this module owns
the protocol only. Zero coupling to `hci-core` (T-M3-02 plain H4/IBS
framing); the host test cross-verifies segment packets byte-for-byte
against `hci_h4_encode_cmd` without linking the two cores together in the
kernel build.

raphael ships a **WCN3990** (`boards/raphael/board.toml [bluetooth]`:
`compatible = "qcom,wcn3990-bt"`), which is `soc_type < QCA_WCN3991`
(pinned `hci_qca.c:2047-2048,2694`). Every `soc_type >= QCA_WCN3991`
branch of the pinned Linux reference therefore does NOT apply here.

Protocol facts are taken from pinned Linux v6.12
(`pins/linux-reference.toml`, commit `adc21867`):
`drivers/bluetooth/btqca.h:8-89,100-145`, `drivers/bluetooth/btqca.c`
and `drivers/bluetooth/hci_qca.c`, cited per line in
`include/btqca_core.h`.

## TLV image parsing contract

The parser dispatches on the `type` field of the file's **first 4-byte
TLV header** (`type_len`, LE32: `type = type_len & 0xFF`,
`length = type_len >> 8`, pinned `btqca.c:353-356`):

- `type == 1` (patch): requires `fw_size >= 4 + 24` (`btqca.c:306`); the
  24-byte fixed patch header at file offset 4 is exposed as metadata
  (`total_size`, `data_length`, `format_version`, `signature`,
  `download_mode` @byte 10, `product_id`, `rom_build`, `patch_version`,
  `entry`). No invented `total_size`/`data_length` equality rejection —
  the reference does not enforce one and a stricter check could kill
  valid firmware.
- `type == 2` (NVM): requires `fw_size >= 4 + length` (equivalent of
  `btqca.c:378`); walks 12-byte tag headers (`tag_id` LE16 @0, `tag_len`
  LE16 @2, reserved @4..11, data from offset 12, next tag at
  `12 + tag_len`, pinned `btqca.c:419/432`). The walk only runs when
  `length >= 12`: the reference's int-semantics loop bound
  `idx < length - 12` (`btqca.c:384`) would wrap under `size_t`, so the
  explicit guard preserves the reference behaviour (zero iterations)
  without the underflow. Per-tag validation: BD_ADDR (2) `tag_len == 6`
  (`btqca.c:395`), HCI (17) `tag_len >= 3` (`btqca.c:403`), deep sleep
  (27) `tag_len >= 1` (`btqca.c:421`), tag data inside the length field
  (`btqca.c:389`); unknown tag ids are skipped unchanged.
- `type == 4` (multi-tag wrapper): requires `fw_size >= 8`
  (`btqca.c:362`); the header at offset 4 is re-read and the walk
  continues as for `type == 2`. A wrapper whose inner type is not 2 is a
  **successful skip** with zero tags — the reference's
  `if (type != 2) break` (`btqca.c:375-376`) leaves
  `qca_tlv_check_data` returning 0.
- any other `type`: rejected (`BTQCA_ERR_UNSUPPORTED_TYPE`).

Metadata is written only on success; a failing parse leaves the caller's
`struct btqca_tlv_meta` byte-for-byte unchanged (0xAA-sentinel tested).

## WCN3990 NVM tag overrides (`btqca_nvm_override`)

Applies the reference's tag modifications in place on a writable copy.
A full validation pass runs first (the read-only parse), so a failing
image is left byte-for-byte unchanged. On this machine
`soc_is_wcn3991_plus == 0`:

- tag 2 (BD_ADDR): `tag_len` must be 6; when the optional
  `bd_addr_override` pointer is non-NULL its 6 bytes replace the tag
  data (enhancement over the reference, which only reads the address);
- tag 17 (HCI): `tag_len >= 3`; `data[0] |= 0x80` (`btqca.c:410`) and
  the baud-rate byte goes to **tag-data offset 2**, i.e. `data[2]` —
  the reference's
  `soc_type >= QCA_WCN3991` branch writes `data[1]` (offset 1)
  (`btqca.c:414-416`) and must NOT be copied for a WCN3990;
  `nvm_baud_rate` must be `<= 18` or the `0xFE` auto sentinel,
  else `BTQCA_ERR_BAD_BAUD`;
- tag 27 (deep sleep): `tag_len >= 1`; `data[0] |= 0x01`
  (`btqca.c:427`);
- unknown tag ids stay untouched.

## Segment slicing plan (`btqca_segment_plan_next`)

The whole firmware file is downloaded as its **raw bytes from offset 0**
(TLV/patch headers included, nothing stripped — `btqca.c:593-596`),
sliced into `min(243, remaining)` chunks. The **last segment always
expects an ack**: when a chunk consumes the file or is shorter than 243
the effective download mode is forced to `QCA_SKIP_EVT_NONE` regardless
of `download_mode` (`btqca.c:597-599`); every other full chunk keeps the
caller's mode. Slices alias the caller's buffer (no copy); concatenating
all slices reproduces the file byte-for-byte. A zero-size file completes
immediately (`BTQCA_DONE`) without producing a segment. `download_mode`
must be one of the four known enum values 0..3; the reference passes the
raw header byte through unvalidated, this core rejects unknown modes
upfront (`BTQCA_ERR_INVALID_ARG`) so a corrupt header cannot silently
select undefined response behaviour.

## Skip-VSE semantics (`btqca_segment_skips_vse`)

True **only** for modes 1 (`QCA_SKIP_EVT_VSE`) and 3
(`QCA_SKIP_EVT_VSE_CC`), exactly the pinned `btqca.c:461` branch
condition. Mode 2 (`QCA_SKIP_EVT_CC`) is deliberately false: the
reference's `:461` test does not include it, so a mode-2 segment still
waits for the vendor event on a WCN3990. `btqca_segment_check_response`
returns `BTQCA_ERR_SKIPPED_VSE` when called for a skip-VSE segment, so a
stale packet can never be "validated" for a segment that expects no
synchronous event.

## Segment command packet (`btqca_segment_encode_cmd`)

Full H4 packet for opcode `0xFC00` carrying the `0x1E`
(`EDL_PATCH_TLV_REQ_CMD`) subcommand and one raw segment
(`btqca.c:457-458, 462`):

```
01 00 FC <seg_size+2> 1E <seg_size> <seg_size raw bytes>
```

Total length `seg_size + 6`, so `out[3] == out_len - 4` always holds.
`seg_size` must be 1..243; on any error the output buffer is untouched
and `*out_len` is 0. The host test's `xcross` mode asserts byte equality
with `hci_h4_encode_cmd(0xFC00, params=[0x1E, seg_size] + data)` from
the T-M3-02 `hci-core` (read-only dependency in tests only).

## Response validation (`btqca_segment_check_response`, WCN3990)

Expected synchronous vendor event (modes that do not skip VSE): the full
H4 packet `04 FF 03 00 04 00` — `ev[0] = 0x04` (H4 event),
`ev[1] = 0xFF` (vendor), `ev[2] = 3` and `ev_len == 3 + ev[2]` strictly
(the reference's `rlen = edl_event_hdr 2B + tlv_seg_resp 1B`,
`btqca.c:455, 473-477`), `ev[3] = cresp == 0x00`, `ev[4] = rtype ==
0x04`, `ev[5] = tlv_seg_resp.result == 0x00`. Each malformed field has
its own status code.

**Intentional tightening over the pinned reference:** `btqca.c:501-504`
only *logs* a nonzero `tlv_seg_resp.result` and still returns success;
this core returns `BTQCA_ERR_BAD_RESULT` so a controller-reported
download error cannot be swallowed. Documented here and in the header.

## Power pulses — deliberately NOT implemented

The WCN3990 power on/off pulses (`btqca.h:36-37`: `0xFC` on, `0xC0`
off) are **not HCI vendor commands**: pinned `hci_qca.c:1383-1408`
writes the single raw byte straight to the UART at the power-on baudrate
with flow control disabled, relying on an external Tx-pin circuit. There
is no packet framing to encode; this is left to the UART glue task,
which owns baudrate switching and flow-control toggling.

## Freestanding guarantees

`src/btqca_core.c` uses only `include/btqca_core.h` (which includes
`<stdbool.h>`/`<stddef.h>`/`<stdint.h>`), no libc calls (no
`memcpy`/`memset` — hand-written loops), no allocation, no recursion, no
global mutable state, and all LE16/LE32 access is explicit
shift-and-or at explicit byte offsets (input pointers are never cast to
packed struct pointers). Compiled with
`-std=c11 -O2 -fno-builtin -ffreestanding -Wall -Wextra -Werror
-Wsign-conversion`, `nm -u` on the object shows zero undefined symbols
(asserted by `tests/test_btqca_core.py`).

## Tests

`tests/test_btqca_core.py` builds `tests/test_btqca_core.c` (plain,
UBSan, ASan) and runs: known-answer vectors for all five function groups
(metadata byte offsets, WCN3990/WCN3991 baud-position difference, tag
validation boundaries, `length` 11/12 underflow edges, slicing plans for
sizes 1/243/244/486/487/1000, packet byte layout with sentinel buffers,
every distinct response error status), the `xcross` byte-equality
cross-verification against `hci-core`, 2000 deterministic random byte
streams through parser/override/planner/encoder/checker under UBSan, the
zero-undefined-symbol freestanding check, and five seeded C source
mutations (WCN3990 baud rate written at the WCN3991 position, segment
cap 243→255, nonzero `result` check weakened, `type_len` type/length
extraction swapped, last-segment forced-ack removed) that must compile
and then fail the C test at runtime. ASan runs whenever the host can map
the ASan shadow (verified with a minimal probe); CI runners execute it
unconditionally.
