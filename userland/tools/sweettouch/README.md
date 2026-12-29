# sweettouch

<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->

Synthetic digitizer command tool:

```text
sweettouch tap X Y
sweettouch swipe X1 Y1 X2 Y2 DURATION_MS
```

- `src/sweettouch_core.c` / `include/sweettouch_core.h`: portable parsing and
  deterministic event plan:
  - logical coordinates from workspace evidence: 375x812 inclusive
    (`0..375`, `0..812`), normalized to `[0,1]` for HID;
  - `SWEETTOUCH_FRAME_MS = 17` derived from `boards/raphael/board.toml`
    `[display].refresh_hz = 60` (`ceil(1000/60)`);
  - tap = DOWN + UP with one-frame dwell; swipe duration `1..60000` ms,
    `steps = max(2, duration/17)`, DOWN at origin, linear MOVE samples, UP at
    destination, event delays sum exactly to `duration_ms`.
- `src/sweettouch_main.c`: resolves IOKit HID event system symbols and
  CoreFoundation `CFRelease` dynamically (`IOHIDEventSystemClientCreate`,
  `IOHIDEventSystemClientDispatchEvent`, `IOHIDEventCreateDigitizerEvent`,
  `IOHIDEventCreateDigitizerFingerEvent`, `IOHIDEventAppendEvent`,
  `IOHIDEventSetIntegerValue`), emits hand + finger digitizer events with
  normalized coordinates, and sleeps the plan delays.

Exit codes: `0` events dispatched; `2` usage/argument/range; `3`
dlopen/dlsym failure; `4` client/event allocation failure.

Evidence/limits: `调试记录/2026-12-26-display-seam/结论.md:13` documents the
375x812 coordinate invocation; `调试记录/2026-12-26-opt4/结论.md:36` shows
swipe/tap worked on the old kernel; `调试记录/2026-12-26-firstboot/结论.md:56`
shows that without a HID event-system responder dispatch is a no-op. The new
kernel currently provides only the hardware GT9886 touch-core path, so
on-device synthetic dispatch is unverified pending T-M2-16; the tool cannot
detect silent event-system drops.
