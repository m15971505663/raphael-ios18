# gpu-hfi — Adreno 640 GMU HFI protocol core (T-M3-05)

Pure-host, freestanding C11 library owning the three protocol layers of the
Adreno 640 GMU Host-Firmware Interface for raphael (SM8150): H2F message
encoding, the HFI ring-buffer discipline, and the ACK matching state
machine. The GMU glue (MMIO queue headers, clocks, power, zap firmware, a
later task) moves bytes and maps the poll budget onto real time.

This directory deliberately has **no `module.json`**: it is not a kernel
module yet, only a protocol core library host-tested from
`tests/test_gpu_hfi.py` at the repository root.

## Reference and pin

All protocol facts come from the pinned Linux mainline source (commit
`adc218676eef25575469234709c2d87185ca223a` in `pins/linux-reference.toml`),
read as a specification and independently reimplemented (no code copied):

- `drivers/gpu/drm/msm/adreno/a6xx_hfi.h:55-57` — header field macros:
  id bits `[7:0]`, size bits `[15:8]` (unit: dwords), seqnum bits
  `[31:20]`; `:16-29` queue header dword indices; `:50-53` queue ids;
  `:60` response payload 16 dwords; `:64-82` message types, the 19-dword
  response (`header`, `ret_header`, `error`, `payload[16]`) and the 4-dword
  F2H error (`header`, `code`, `payload[2]`); `:85-180` the nine H2F ids
  with fixed payload dword counts.
- `drivers/gpu/drm/msm/adreno/a6xx_hfi.c:67-97` — queue write
  (CIRC_SPACE free-space accounting, `dropped++` when full, non-legacy
  4-dword alignment padding); `:28-64` queue read; `:177-182` the header
  word0 construction with `seqnum = ++counter % 0xfff`; `:105-166` the ACK
  wait loop; `:223` supported FW version `0x100A0000` ("version 1.10").
- `include/linux/circ_buf.h` — `CIRC_CNT` / `CIRC_SPACE`; the size must be
  a power of two with one slot reserved to distinguish full from empty.
- `drivers/gpu/drm/msm/adreno/a6xx_gmu.c:1726-1744` — only the A630 family
  sets `gmu->legacy`; the A640 family leaves it false, so raphael uses the
  **non-legacy** queue discipline.

## Protocol contract

### Header word0

```
word0 = (seqnum << 20) | (msg_type << 16) | (dwords << 8) | id
```

`dwords` is the packet size in **dwords including the header** (minimum 1,
maximum 255). The encoder accepts any 4-bit `msg_type` (0..15) for raw
diagnostics; the decoder is strict and only accepts
`HFI_MSG_CMD(0) / ACK(1) / ACK_V1(2)` and a non-zero size field.

### Seqnum generator

`++counter % 0xFFF` — the modulus is **4095, not 4096**; the value `0xFFF`
is never produced. With the counter initialised to 0 the first value is 1,
the 4094th is 4094 (`0xFFE`), the 4095th is 0, the 4096th is 1 again.

### H2F command packets

Nine supported ids with fixed payload dword counts (excluding the header):
INIT(0)=4, FW_VERSION(1)=1, BW_TABLE(3)=159, PERF_TABLE(4)=58 (with
`num_gpu_levels` <= 16 and `num_gmu_levels` <= 4 checked in payload[0]/[1]),
TEST(5)=0, START(10)=0, CORE_FW_START(14)=1, GX_BW_PERF_VOTE(30)=3,
PREPARE_SLUMBER(33)=2. `build_h2f_cmd` validates everything before writing
a single output dword; overlapping `out`/`payload` regions are rejected.

### Ring discipline (non-legacy = Adreno 640)

- Free space is `CIRC_SPACE(write, read, size) = (read - write - 1) &
  (size - 1)`; `size` must be a power of two (>= 16 here; the reference
  queue is 1024 dwords, `a6xx_hfi.c:813`).
- Full: the write is dropped — `dropped++`, ring data and both indices
  unchanged (`a6xx_hfi.c:76`).
- After the data words the non-legacy path pads to the next 4-dword
  boundary with `0xfafafafa` (`a6xx_hfi.c:83-86`). The caller mirrors the
  firmware-side guarantee that the pad never overtakes unread data.
- Empty response queue: `rx_request = 1`, zero dwords, `out` untouched
  (`a6xx_hfi.c:43-45`).
- The legacy path (`non_legacy = 0`, A630 only) writes no padding and does
  not align the read index; both branches are tested against each other.

### Read hardening (differences from the reference, fail-closed)

The reference `BUG()`s when a response header claims more dwords than the
read buffer (`a6xx_hfi.c:52`). This core never panics; instead, without
advancing `read_index`, writing `out`, or touching the ring:

- `n == 0` → `GPU_HFI_ERR_MALFORMED`;
- `n > out_cap` → `GPU_HFI_ERR_CAPACITY`;
- `n > CIRC_CNT` (a header claiming more than the ring currently holds —
  torn/forged packet) → `GPU_HFI_ERR_MALFORMED`.

This is a deliberate security hardening over the reference "trust the
firmware" assumption. The 12-dword hardware queue header and the optional
`history` diagnostic bookkeeping of the reference are not modelled; the
struct mirrors only the software-visible indices and counters.

### ACK matching state machine

One `gpu_hfi_ack_wait` per outstanding command. The reference poll
interval/total timeout (100 us / 5000 us, `a6xx_hfi.c:113-114`) is
abstracted into a caller-owned `poll_budget`: every `gpu_hfi_ack_feed` or
`gpu_hfi_ack_tick_empty` call consumes exactly one budget slot; when the
budget reaches 0 without a completed match the state becomes
`DONE_TIMEOUT`. Budget 0 at init means "time out immediately".

| Cycle result | Returned | Next state |
| --- | --- | --- |
| `packet_dwords < 3` | `GPU_HFI_ERR_MALFORMED` | ACTIVE (budget already consumed) |
| header id == 100 (F2H error), code recorded in `last_gmu_error_code` | `GPU_HFI_ACK_NEED_MORE` | ACTIVE |
| `ret_header` seqnum != expected (stale late response) | `GPU_HFI_ACK_NEED_MORE` | ACTIVE |
| matched, `error != 0` | `GPU_HFI_ERR_COMMAND_ERROR` (`*result_error` = error) | `DONE_ERROR` |
| matched, `error == 0` | `GPU_HFI_ACK_OK`, payload copy `min(out_cap, min(avail, 16))` | `DONE_OK` |
| no match and budget exhausted by this cycle | `GPU_HFI_ERR_TIMEOUT` | `DONE_TIMEOUT` |

Budget exhaustion takes precedence over the frame report of the same
cycle. Terminal states are idempotent: `DONE_OK` replays OK without
rewriting the payload, `DONE_ERROR` replays the command error with
`last_command_error`, `DONE_TIMEOUT` replays the timeout. `expected_id` is
diagnostics bookkeeping only — the reference matcher keys on the
`ret_header` seqnum (`a6xx_hfi.c:147-153`). The `last_command_error`
struct field is an addition over the reference so the terminal replay can
carry the error value.

## Files

- `include/gpu_hfi.h` / `src/gpu_hfi.c` — the core (source includes no
  system header, calls no libc function; compiled with
  `-fno-builtin -ffreestanding` the object has zero undefined symbols).
- `tests/test_gpu_hfi.c` — host test binary (`PASS` on success; `fuzz`
  mode reads a seeded random op stream on stdin and prints a summary line).
- `tests/test_gpu_hfi.py` (repository root) — builds and runs the C tests
  (baseline, strict UBSan, ASan when the host can map the shadow), asserts
  the freestanding symbol contract, cross-checks `fuzz` against an
  independent Python ring model over 50 seeded random sequences, and seeds
  five real C source mutations (header shift, CIRC_SPACE off-by-one,
  missing pad word, dropped seqnum comparison, modulus 0x1000) that must
  compile and then fail the suite.

## Untested / limits

Pure-host only: no MMIO, no GMU clocks/power/zap firmware, no real GMU
firmware exchange — all queue memory and counters are host test buffers.
Device-side validation depends on the later GMU glue task and on-device
Adreno revision/preemption evidence (T-M3-PRE-04). M3 Gate not passed.
