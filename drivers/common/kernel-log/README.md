# Kernel boot log ring (T-M1-24)

<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->

`drivers/common/kernel-log` is the minimal, transport-agnostic kernel log
sink/ring reserved for the USB CDC-ECM / UDP 5140 log glue (T-M1-26):

- `raphael_kernel_log_reset()` clears the queue, counters and sink.
- `raphael_kernel_log_emit(level, text)` appends a bounded NUL-terminated
  record in FIFO order, truncating text to `RAPHAEL_KERNEL_LOG_TEXT_MAX - 1`
  characters. When the fixed ring is full the record is dropped and counted
  (`raphael_kernel_log_dropped()`), preserving earlier boot milestones.
- `raphael_kernel_log_set_sink(sink)` registers/clears a push callback
  (`emit(ctx, record)`); `raphael_kernel_log_flush()` drains oldest-first and
  stops at the first sink error, leaving that record and all later records
  queued and returning `RAPHAEL_KERNEL_LOG_ERR_SINK` (no internal retry loop).
- `raphael_kernel_log_pop(record)` removes the oldest record (tests and
  pull-style consumers); `pending()`/`next_sequence()` expose counters.

The default ring capacity (32 records) and text width (96 bytes) are explicit
project design bounds, not hardware facts or timing constants; no boot-arg,
diagnostic switch, libc call, allocation or lock is used. Boot is
single-threaded when the bring-up glue emits milestones; the ring is not
reentrant.

The bring-up glue (`drivers/board/raphael/bringup`) records boot milestones
here. T-M1-26 owns mapping these records/frames to the USB ECM UDP 5140 sink;
this module performs no MMIO, networking or USB work.

## Verification

- `tools/build drivers` builds and runs `kernel_log_host`
  (`tests/test_kernel_log.c`); it fails on reordered/lost records, uncounted
  overflow, bad truncation, invalid arguments accepted, sink errors swallowed,
  automatic retry after failure, or pending records dropped on no-sink flush.
- `tests/test_kernel_boot_glue.py` mutates the ring/sink logic to prove the
  host test catches record loss, overflow miscounting and swallowed sink
  errors.
