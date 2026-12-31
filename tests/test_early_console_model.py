"""Host geometry and ring-buffer model for early console options after arm_init
(T-M1-PRE-03).

The model validates the screen-log region geometry proposed in
docs/early-console-options-analysis.md against the sourced ABL continuous-splash
framebuffer and the existing T-M1-33 fault-page cell grid, and validates the
screen line-ring wrap/capacity arithmetic that forwards the last N kernel-log
lines:

  - drivers/common/early-stage/include/raphael_early_stage_facts.h:35-50
    (0x9C000000 frame, 1080x2340, 32 bpp, 4320-byte stride, 0x9A3F80 active
    frame, 36 MiB reserved region, 128-row failure band)
  - drivers/common/early-stage/include/raphael_early_stage.h:155-163
    (12x20 fault grid, origin 60,170, 80x100 cells)
  - drivers/common/kernel-log/include/raphael_kernel_log.h:30-31
    (32-record FIFO ring, 96-byte text width)
  - board.toml [display].early_fb_* (lines 234-240)

Two independent implementations are checked against each other:
  - closed_form_geometry(): endpoint and floor-division formulas;
  - reference_geometry(): cell-by-cell, pixel-by-pixel address enumeration
    (tracking min/max address, pixel count and coordinate extents);
  - closed_form_ring_state(): slicing plus modular index arithmetic;
  - reference_ring_state(): step-by-step fixed-buffer list simulation.

The suite also fixes four deliberately broken model mutants that the
assertions must catch (missing BPP/8 scaling, ignored failure-band overlap,
ring wrap off-by-one at the full-capacity boundary, and ceiling cols_max).

No network, /tmp download, repository file or device is accessed by this file.
"""
from __future__ import annotations

from dataclasses import dataclass
import unittest

# ---------------------------------------------------------------------------
# Sourced constants (see per-line comments for exact origin)
# ---------------------------------------------------------------------------
# drivers/common/early-stage/include/raphael_early_stage_facts.h:35-43,
# mirrored from boards/raphael/board.toml [display].early_fb_* (:234-240).
FB_BASE = 0x9C000000
FB_RESERVED_SIZE = 0x02400000
FB_WIDTH = 1080
FB_HEIGHT = 2340
FB_BPP = 32
FB_STRIDE_BYTES = 4320
FB_FRAME_BYTES = 0x9A3F80
FB_FORMAT_BGRX8888 = 2

# raphael_early_stage_facts.h:50 (first 128 rows are the failure/panic band).
FAILURE_BAND_ROWS = 128

# drivers/common/early-stage/include/raphael_early_stage.h:155-163
# (machine-readable fault page grid; reused as the screen-log character grid).
FAULT_RECORD_BYTES = 30
FAULT_GRID_COLS = 12
FAULT_GRID_ROWS = 20
FAULT_GRID_X = 60
FAULT_GRID_Y = 170
FAULT_CELL_WIDTH = 80
FAULT_CELL_HEIGHT = 100

# Proposed screen log geometry reuses the sourced fault grid cell size and
# origin, which is disjoint from the failure band and symmetric in margins.
SCREEN_LOG_ORIGIN_X = FAULT_GRID_X
SCREEN_LOG_ORIGIN_Y = FAULT_GRID_Y
SCREEN_LOG_COLS = FAULT_GRID_COLS
SCREEN_LOG_ROWS = FAULT_GRID_ROWS
SCREEN_LOG_CELL_W = FAULT_CELL_WIDTH
SCREEN_LOG_CELL_H = FAULT_CELL_HEIGHT

# drivers/common/kernel-log/include/raphael_kernel_log.h:30-31
KERNEL_LOG_CAPACITY = 32
KERNEL_LOG_TEXT_MAX = 96

# Screen line ring forwards at most the 20 visible grid rows.
SCREEN_LOG_RING_CAPACITY = SCREEN_LOG_ROWS

assert FB_STRIDE_BYTES == FB_WIDTH * (FB_BPP // 8)
assert FB_FRAME_BYTES == FB_STRIDE_BYTES * FB_HEIGHT
assert FB_FRAME_BYTES <= FB_RESERVED_SIZE
assert SCREEN_LOG_ORIGIN_X + SCREEN_LOG_COLS * SCREEN_LOG_CELL_W <= FB_WIDTH
assert SCREEN_LOG_ORIGIN_Y + SCREEN_LOG_ROWS * SCREEN_LOG_CELL_H <= FB_HEIGHT
assert SCREEN_LOG_ORIGIN_Y >= FAILURE_BAND_ROWS


@dataclass(frozen=True)
class ScreenGeometry:
    origin_x: int
    origin_y: int
    cols: int
    rows: int
    cell_w: int
    cell_h: int
    cols_max: int
    rows_max: int
    first_pixel_addr: int | None
    last_pixel_addr: int | None
    pixel_count: int
    fits_frame: bool
    fits_reserved: bool
    overlaps_failure_band: bool
    offset_fits_u32: bool
    safe: bool


def _validate_geometry_args(origin_x: int, origin_y: int, cols: int,
                            rows: int, cell_w: int, cell_h: int) -> None:
    for name, value in (("origin_x", origin_x), ("origin_y", origin_y),
                        ("cols", cols), ("rows", rows)):
        if type(value) is not int or value < 0:
            raise ValueError(f"{name} must be a non-negative int: {value!r}")
    for name, value in (("cell_w", cell_w), ("cell_h", cell_h)):
        if type(value) is not int or value <= 0:
            raise ValueError(f"{name} must be a positive int: {value!r}")


def closed_form_geometry(origin_x: int, origin_y: int, cols: int, rows: int,
                         cell_w: int, cell_h: int) -> ScreenGeometry:
    """Closed-form geometry/capacity model (no pixel iteration)."""
    _validate_geometry_args(origin_x, origin_y, cols, rows, cell_w, cell_h)
    bytes_per_pixel = FB_BPP // 8
    end_x = origin_x + cols * cell_w
    end_y = origin_y + rows * cell_h
    cols_max = ((FB_WIDTH - origin_x) // cell_w
                if origin_x <= FB_WIDTH else 0)
    rows_max = ((FB_HEIGHT - origin_y) // cell_h
                if origin_y <= FB_HEIGHT else 0)
    max_x = end_x - 1
    max_y = end_y - 1
    if cols > 0 and rows > 0:
        first = FB_BASE + origin_y * FB_STRIDE_BYTES + \
            origin_x * bytes_per_pixel
        last = FB_BASE + max_y * FB_STRIDE_BYTES + max_x * bytes_per_pixel
        pixel_count = cols * rows * cell_w * cell_h
        offset_fits_u32 = (last - FB_BASE) <= 0xFFFFFFFF
    else:
        first = None
        last = None
        pixel_count = 0
        offset_fits_u32 = True
    fits_frame = end_x <= FB_WIDTH and end_y <= FB_HEIGHT
    if first is not None and last is not None:
        fits_frame = fits_frame and first >= FB_BASE and \
            last < FB_BASE + FB_FRAME_BYTES
    fits_reserved = FB_FRAME_BYTES <= FB_RESERVED_SIZE and \
        (last is None or (first is not None and
                          FB_BASE <= first and
                          last < FB_BASE + FB_RESERVED_SIZE))
    overlaps_failure_band = rows > 0 and origin_y < FAILURE_BAND_ROWS and \
        (origin_y + rows * cell_h) > 0
    safe = fits_frame and fits_reserved and offset_fits_u32 and \
        not overlaps_failure_band
    return ScreenGeometry(
        origin_x=origin_x, origin_y=origin_y, cols=cols, rows=rows,
        cell_w=cell_w, cell_h=cell_h, cols_max=cols_max, rows_max=rows_max,
        first_pixel_addr=first, last_pixel_addr=last, pixel_count=pixel_count,
        fits_frame=fits_frame, fits_reserved=fits_reserved,
        overlaps_failure_band=overlaps_failure_band,
        offset_fits_u32=offset_fits_u32, safe=safe)


def reference_geometry(origin_x: int, origin_y: int, cols: int, rows: int,
                       cell_w: int, cell_h: int) -> ScreenGeometry:
    """Independent cell-by-cell, pixel-by-pixel simulation reference."""
    _validate_geometry_args(origin_x, origin_y, cols, rows, cell_w, cell_h)
    bytes_per_pixel = FB_BPP // 8
    first = None
    last = None
    pixel_count = 0
    max_x_seen = -1
    max_y_seen = -1
    for row in range(rows):
        y0 = origin_y + row * cell_h
        for col in range(cols):
            x0 = origin_x + col * cell_w
            for dy in range(cell_h):
                y = y0 + dy
                row_base = FB_BASE + y * FB_STRIDE_BYTES
                addr = row_base + x0 * bytes_per_pixel
                for _dx in range(cell_w):
                    if first is None or addr < first:
                        first = addr
                    if last is None or addr > last:
                        last = addr
                    pixel_count += 1
                    addr += bytes_per_pixel
                if y > max_y_seen:
                    max_y_seen = y
            cell_last_x = x0 + cell_w - 1
            if cols > 0 and cell_last_x > max_x_seen:
                max_x_seen = cell_last_x
    end_x = max_x_seen + 1 if max_x_seen >= 0 else origin_x
    end_y = max_y_seen + 1 if max_y_seen >= 0 else origin_y
    cols_max = 0
    while origin_x + (cols_max + 1) * cell_w <= FB_WIDTH:
        cols_max += 1
    rows_max = 0
    while origin_y + (rows_max + 1) * cell_h <= FB_HEIGHT:
        rows_max += 1
    fits_frame = end_x <= FB_WIDTH and end_y <= FB_HEIGHT
    if first is not None and last is not None:
        fits_frame = fits_frame and first >= FB_BASE and \
            last < FB_BASE + FB_FRAME_BYTES
    fits_reserved = FB_FRAME_BYTES <= FB_RESERVED_SIZE and \
        (last is None or (first is not None and
                          FB_BASE <= first and
                          last < FB_BASE + FB_RESERVED_SIZE))
    overlaps = False
    if rows > 0 and first is not None:
        for row in range(rows):
            row_lo = origin_y + row * cell_h
            row_hi = row_lo + cell_h - 1
            if row_lo <= FAILURE_BAND_ROWS - 1 and row_hi >= 0:
                overlaps = True
                break
    offset_fits_u32 = True if last is None else \
        (last - FB_BASE) <= 0xFFFFFFFF
    safe = fits_frame and fits_reserved and offset_fits_u32 and \
        not overlaps
    return ScreenGeometry(
        origin_x=origin_x, origin_y=origin_y, cols=cols, rows=rows,
        cell_w=cell_w, cell_h=cell_h, cols_max=cols_max, rows_max=rows_max,
        first_pixel_addr=first, last_pixel_addr=last, pixel_count=pixel_count,
        fits_frame=fits_frame, fits_reserved=fits_reserved,
        overlaps_failure_band=overlaps, offset_fits_u32=offset_fits_u32,
        safe=safe)


def reference_pixel_address(x: int, y: int, bytes_per_pixel: int = 4) -> int:
    return FB_BASE + y * FB_STRIDE_BYTES + x * bytes_per_pixel


@dataclass(frozen=True)
class RingState:
    ordered: tuple[str, ...]
    next_index: int
    count: int
    oldest_index: int
    total_appended: int


def closed_form_ring_state(capacity: int, values: list[str],
                           start_next: int = 0) -> RingState:
    """Closed-form wrap ring state (retain the newest `capacity` lines)."""
    if type(capacity) is not int or capacity <= 0:
        raise ValueError("capacity must be a positive int")
    if type(start_next) is not int:
        raise ValueError("start_next must be an int")
    total = len(values)
    count = min(total, capacity)
    ordered = tuple(values[-count:]) if count else ()
    next_index = (start_next + total) % capacity
    oldest_index = (next_index - count) % capacity
    return RingState(ordered=ordered, next_index=next_index, count=count,
                     oldest_index=oldest_index, total_appended=total)


def reference_ring_state(capacity: int, values: list[str],
                         start_next: int = 0) -> RingState:
    """Step-by-step fixed-buffer list simulation of the wrap ring."""
    if type(capacity) is not int or capacity <= 0:
        raise ValueError("capacity must be a positive int")
    if type(start_next) is not int:
        raise ValueError("start_next must be an int")
    buffer: list[str | None] = [None] * capacity
    cursor = start_next % capacity
    count = 0
    for value in values:
        buffer[cursor] = value
        cursor += 1
        if cursor == capacity:
            cursor = 0
        if count < capacity:
            count += 1
    oldest = (cursor - count) % capacity
    ordered: list[str] = []
    index = oldest
    for _ in range(count):
        item = buffer[index]
        assert item is not None
        ordered.append(item)
        index += 1
        if index == capacity:
            index = 0
    return RingState(ordered=tuple(ordered), next_index=cursor, count=count,
                     oldest_index=oldest, total_appended=len(values))


# ---------------------------------------------------------------------------
# Deliberately broken model mutants (assertions must detect each)
# ---------------------------------------------------------------------------
def mutant_geometry_missing_bpp_scale(origin_x: int, origin_y: int, cols: int,
                                      rows: int, cell_w: int,
                                      cell_h: int) -> ScreenGeometry:
    """Bug: treats byte stride/x as 1-byte steps (drops BPP/8 scaling)."""
    base = closed_form_geometry(origin_x, origin_y, cols, rows, cell_w, cell_h)
    if cols == 0 or rows == 0:
        return base
    max_x = origin_x + cols * cell_w - 1
    max_y = origin_y + rows * cell_h - 1
    buggy_last = FB_BASE + max_y * FB_STRIDE_BYTES + max_x
    return ScreenGeometry(
        **{**base.__dict__, "last_pixel_addr": buggy_last,
           "offset_fits_u32": (buggy_last - FB_BASE) <= 0xFFFFFFFF})


def mutant_geometry_ignore_failure_band(origin_x: int, origin_y: int,
                                        cols: int, rows: int, cell_w: int,
                                        cell_h: int) -> ScreenGeometry:
    """Bug: never checks overlap with the 128-row failure band."""
    base = closed_form_geometry(origin_x, origin_y, cols, rows, cell_w, cell_h)
    return ScreenGeometry(
        **{**base.__dict__, "overlaps_failure_band": False,
           "safe": base.fits_frame and base.fits_reserved and
           base.offset_fits_u32})


def mutant_cols_max_ceiling(origin_x: int, origin_y: int, cols: int,
                            rows: int, cell_w: int,
                            cell_h: int) -> ScreenGeometry:
    """Bug: uses ceiling instead of floor for max columns."""
    base = closed_form_geometry(origin_x, origin_y, cols, rows, cell_w, cell_h)
    if origin_x <= FB_WIDTH:
        bad_cols_max = (FB_WIDTH - origin_x + cell_w - 1) // cell_w
    else:
        bad_cols_max = 0
    return ScreenGeometry(**{**base.__dict__, "cols_max": bad_cols_max})


def mutant_ring_wrap_after_cap_plus_one(capacity: int, values: list[str],
                                        start_next: int = 0) -> RingState:
    """Bug: wrap guard `if cursor > capacity: cursor = 0` with extra slot."""
    if type(capacity) is not int or capacity <= 0:
        raise ValueError("capacity must be a positive int")
    buffer: list[str | None] = [None] * (capacity + 1)
    cursor = start_next % capacity
    count = 0
    for value in values:
        buffer[cursor] = value
        cursor += 1
        if cursor > capacity:
            cursor = 0
        if count < capacity:
            count += 1
    oldest = (cursor - capacity) % capacity
    ordered: list[str] = []
    index = oldest
    for _ in range(count):
        item = buffer[index]
        assert item is not None
        ordered.append(item)
        index += 1
        if index > capacity:
            index = 0
    return RingState(ordered=tuple(ordered), next_index=cursor, count=count,
                     oldest_index=oldest, total_appended=len(values))


class EarlyConsoleConstantsTest(unittest.TestCase):
    def test_sourced_framebuffer_and_grid_self_consistency(self) -> None:
        self.assertEqual(FB_BASE, 0x9C000000)
        self.assertEqual(FB_RESERVED_SIZE, 0x02400000)
        self.assertEqual(FB_STRIDE_BYTES, FB_WIDTH * 4)
        self.assertEqual(FB_FRAME_BYTES, 0x9A3F80)
        self.assertEqual(FB_FRAME_BYTES, FB_STRIDE_BYTES * FB_HEIGHT)
        self.assertLessEqual(FB_FRAME_BYTES, FB_RESERVED_SIZE)
        self.assertEqual(FB_BPP, 32)
        self.assertEqual(FB_FORMAT_BGRX8888, 2)
        self.assertEqual(FAILURE_BAND_ROWS, 128)
        self.assertEqual(SCREEN_LOG_ORIGIN_X, 60)
        self.assertEqual(SCREEN_LOG_ORIGIN_Y, 170)
        self.assertEqual(SCREEN_LOG_CELL_W, 80)
        self.assertEqual(SCREEN_LOG_CELL_H, 100)
        self.assertEqual(SCREEN_LOG_COLS, 12)
        self.assertEqual(SCREEN_LOG_ROWS, 20)
        self.assertGreaterEqual(SCREEN_LOG_ORIGIN_Y, FAILURE_BAND_ROWS)
        self.assertEqual(SCREEN_LOG_ORIGIN_X +
                         SCREEN_LOG_COLS * SCREEN_LOG_CELL_W, 1020)
        self.assertEqual(SCREEN_LOG_ORIGIN_Y +
                         SCREEN_LOG_ROWS * SCREEN_LOG_CELL_H, 2170)
        self.assertEqual(FAULT_RECORD_BYTES * 8,
                         FAULT_GRID_COLS * FAULT_GRID_ROWS)
        self.assertEqual(KERNEL_LOG_CAPACITY, 32)
        self.assertEqual(KERNEL_LOG_TEXT_MAX, 96)
        self.assertEqual(SCREEN_LOG_RING_CAPACITY, 20)


class EarlyConsoleDualImplementationTest(unittest.TestCase):
    def test_board_screen_log_geometry_closed_equals_reference(self) -> None:
        closed = closed_form_geometry(SCREEN_LOG_ORIGIN_X,
                                      SCREEN_LOG_ORIGIN_Y,
                                      SCREEN_LOG_COLS, SCREEN_LOG_ROWS,
                                      SCREEN_LOG_CELL_W, SCREEN_LOG_CELL_H)
        ref = reference_geometry(SCREEN_LOG_ORIGIN_X, SCREEN_LOG_ORIGIN_Y,
                                 SCREEN_LOG_COLS, SCREEN_LOG_ROWS,
                                 SCREEN_LOG_CELL_W, SCREEN_LOG_CELL_H)
        self.assertEqual(closed, ref)
        self.assertTrue(closed.safe)
        self.assertFalse(closed.overlaps_failure_band)
        self.assertEqual(closed.pixel_count, 12 * 20 * 80 * 100)
        self.assertEqual(closed.pixel_count, 1_920_000)
        expected_first = (FB_BASE + 170 * FB_STRIDE_BYTES + 60 * 4)
        expected_last = (FB_BASE + 2169 * FB_STRIDE_BYTES + 1019 * 4)
        self.assertEqual(closed.first_pixel_addr, expected_first)
        self.assertEqual(closed.last_pixel_addr, expected_last)
        self.assertLess(closed.last_pixel_addr, FB_BASE + FB_FRAME_BYTES)
        self.assertLessEqual(closed.last_pixel_addr - FB_BASE, 0xFFFFFFFF)
        self.assertEqual(closed.cols_max, 12)
        self.assertEqual(closed.rows_max, 21)
        self.assertEqual(
            closed.last_pixel_addr,
            reference_pixel_address(1019, 2169))

    def test_pixel_address_formula_samples(self) -> None:
        # Every sampled cell corner must equal the closed-form pixel formula
        # and stay inside the active frame and reserved region.
        for row, col in ((0, 0), (0, 11), (11, 0), (11, 5),
                         (19, 11), (5, 3)):
            x0 = SCREEN_LOG_ORIGIN_X + col * SCREEN_LOG_CELL_W
            y0 = SCREEN_LOG_ORIGIN_Y + row * SCREEN_LOG_CELL_H
            for dx, dy in ((0, 0),
                           (SCREEN_LOG_CELL_W - 1, 0),
                           (0, SCREEN_LOG_CELL_H - 1),
                           (SCREEN_LOG_CELL_W - 1,
                            SCREEN_LOG_CELL_H - 1)):
                addr = reference_pixel_address(x0 + dx, y0 + dy)
                self.assertGreaterEqual(addr, FB_BASE)
                self.assertLess(addr, FB_BASE + FB_FRAME_BYTES)
                self.assertLess(addr, FB_BASE + FB_RESERVED_SIZE)
                self.assertEqual((addr - FB_BASE) % 4, 0)

    def test_boundary_matrix_closed_equals_reference(self) -> None:
        cases = (
            # origin_x, origin_y, cols, rows, cw, ch
            (60, 170, 12, 20, 80, 100),
            (60, 170, 12, 21, 80, 100),
            (60, 170, 13, 20, 80, 100),
            (60, 170, 12, 22, 80, 100),
            (60, 128, 12, 1, 80, 100),   # first row at band boundary
            (60, 127, 12, 1, 80, 100),   # one row overlaps band
            (0, 0, 12, 1, 80, 100),      # whole row inside band
            (60, 128, 12, 22, 80, 100),  # last row exactly at bottom edge
            (60, 128, 12, 23, 80, 100),  # one cell-row beyond bottom
            (1, 130, 13, 2, 80, 100),    # remainder 39 px after 13 cols
            (1, 130, 14, 2, 80, 100),    # one col beyond remainder
            (41, 130, 12, 1, 80, 100),
            (41, 130, 13, 1, 80, 100),
            (61, 130, 12, 1, 80, 100),
            (1000, 128, 1, 1, 80, 100),  # last col exactly at right edge
            (1001, 128, 1, 1, 80, 100),  # one pixel beyond right edge
            (1079, 128, 1, 1, 80, 100),  # starts inside, spills by 79 px
            (1080, 128, 1, 1, 80, 100),  # starts exactly at edge
            (0, 128, 1, 1, 1, 1),        # 1x1 pixel cell at band boundary
            (0, 127, 1, 1, 1, 1),        # 1x1 pixel cell overlapping band
            (0, 128, 1080, 1, 1, 1),     # full row
            (0, 128, 1081, 1, 1, 1),     # one pixel too wide
            (0, 128, 0, 0, 80, 100),     # empty cell set
            (500, 1400, 3, 2, 17, 23),   # odd cell dimensions
            (7, 130, 3, 2, 5, 4),        # small per-pixel case
        )
        for case in cases:
            with self.subTest(case=case):
                closed = closed_form_geometry(*case)
                ref = reference_geometry(*case)
                self.assertEqual(closed, ref)

    def test_cols_and_rows_max_formulas_at_remainder_boundaries(self) -> None:
        # (1080 - 1) // 80 = 13 with remainder 39 px.
        g = closed_form_geometry(1, 130, 13, 1, 80, 100)
        self.assertEqual(g.cols_max, 13)
        self.assertTrue(g.fits_frame)
        g2 = closed_form_geometry(1, 130, 14, 1, 80, 100)
        self.assertEqual(g2.cols_max, 13)
        self.assertFalse(g2.fits_frame)
        self.assertFalse(g2.safe)
        # (2340 - 128) // 99 = 22 with remainder 34 px (last row fits).
        r = closed_form_geometry(60, 128, 1, 22, 80, 99)
        self.assertEqual(r.rows_max, 22)
        self.assertTrue(r.fits_frame)
        r2 = closed_form_geometry(60, 128, 1, 23, 80, 99)
        self.assertFalse(r2.fits_frame)
        # Exact right/bottom edges and one pixel over.
        exact = closed_form_geometry(1000, 128, 1, 1, 80, 100)
        self.assertEqual(exact.origin_x + exact.cols * exact.cell_w, 1080)
        self.assertTrue(exact.fits_frame and exact.safe)
        over = closed_form_geometry(1001, 128, 1, 1, 80, 100)
        self.assertFalse(over.fits_frame)
        self.assertFalse(over.safe)
        self.assertEqual(over.cols_max, 0)
        # Full-frame single-row layout starting at y=128 fits with margin.
        full = closed_form_geometry(0, 128, 1080, 1, 1, 1)
        self.assertTrue(full.safe)
        self.assertEqual(full.last_pixel_addr - FB_BASE,
                         128 * FB_STRIDE_BYTES + 1079 * 4)

    def test_failure_band_overlap_boundary(self) -> None:
        inside = closed_form_geometry(60, 0, 12, 1, 80, 100)
        self.assertTrue(inside.overlaps_failure_band)
        self.assertFalse(inside.safe)
        last_band_row = closed_form_geometry(60, 127, 12, 1, 80, 100)
        self.assertTrue(last_band_row.overlaps_failure_band)
        self.assertFalse(last_band_row.safe)
        first_safe_row = closed_form_geometry(60, 128, 12, 1, 80, 100)
        self.assertFalse(first_safe_row.overlaps_failure_band)
        self.assertTrue(first_safe_row.safe)
        # Empty layout at y=0 has no pixels and therefore no band overlap.
        empty = closed_form_geometry(60, 0, 0, 0, 80, 100)
        self.assertFalse(empty.overlaps_failure_band)
        self.assertTrue(empty.safe)
        self.assertIsNone(empty.first_pixel_addr)
        self.assertIsNone(empty.last_pixel_addr)

    def test_invalid_arguments_raise(self) -> None:
        for args in ((-1, 128, 1, 1, 80, 100),
                     (60, -1, 1, 1, 80, 100),
                     (60, 128, -1, 1, 80, 100),
                     (60, 128, 1, 1, 0, 100),
                     (60, 128, 1, 1, 80, 0)):
            with self.assertRaises(ValueError):
                closed_form_geometry(*args)
            with self.assertRaises(ValueError):
                reference_geometry(*args)

    def test_ring_wrap_closed_equals_reference(self) -> None:
        values = [f"line-{i:02d}" for i in range(45)]
        for capacity in (1, 2, 5, 20):
            for count in (0, 1, 1, capacity - 1, capacity, capacity + 1,
                          capacity * 2, capacity * 2 + 1):
                if count < 0 or count > len(values):
                    continue
                for start_next in (0, 1, capacity - 1):
                    with self.subTest(capacity=capacity, count=count,
                                      start_next=start_next):
                        closed = closed_form_ring_state(
                            capacity, values[:count], start_next)
                        ref = reference_ring_state(
                            capacity, values[:count], start_next)
                        self.assertEqual(closed, ref)
        with self.assertRaises(ValueError):
            closed_form_ring_state(0, [])
        with self.assertRaises(ValueError):
            reference_ring_state(0, [])

    def test_ring_capacity_boundary_content_order(self) -> None:
        capacity = SCREEN_LOG_RING_CAPACITY
        values = [f"L{i}" for i in range(60)]
        empty = closed_form_ring_state(capacity, [])
        self.assertEqual(empty.ordered, ())
        self.assertEqual(empty.count, 0)
        self.assertEqual(empty.next_index, 0)
        self.assertEqual(empty.oldest_index, 0)
        one = closed_form_ring_state(capacity, values[:1])
        self.assertEqual(one.ordered, ("L0",))
        almost = closed_form_ring_state(capacity, values[:capacity - 1])
        self.assertEqual(almost.ordered, tuple(values[:capacity - 1]))
        self.assertEqual(almost.count, capacity - 1)
        full = closed_form_ring_state(capacity, values[:capacity])
        self.assertEqual(full.ordered, tuple(values[:capacity]))
        self.assertEqual(full.next_index, 0)
        self.assertEqual(full.oldest_index, 0)
        overflow_one = closed_form_ring_state(
            capacity, values[:capacity + 1])
        self.assertEqual(overflow_one.ordered, tuple(values[1:capacity + 1]))
        self.assertEqual(overflow_one.oldest_index, 1)
        self.assertEqual(overflow_one.next_index, 1)
        appended = capacity * 2 + 7
        multiple = closed_form_ring_state(capacity, values[:appended])
        self.assertEqual(multiple.ordered,
                         tuple(values[appended - capacity:appended]))
        self.assertEqual(multiple.total_appended, appended)
        self.assertEqual(multiple.ordered[-1], values[appended - 1])
        # start_next nonzero preserves write cursor and oldest alignment.
        offset = closed_form_ring_state(capacity, values[:capacity + 3], 7)
        self.assertEqual(offset.ordered, tuple(values[3:capacity + 3]))
        self.assertEqual(offset.next_index, (7 + capacity + 3) % capacity)
        self.assertEqual(offset.oldest_index,
                         (offset.next_index - capacity) % capacity)

    def test_ring_large_start_index_does_not_wrap_int(self) -> None:
        huge = 10**18 + 7
        values = [f"T{i}" for i in range(25)]
        closed = closed_form_ring_state(SCREEN_LOG_RING_CAPACITY, values,
                                        huge)
        ref = reference_ring_state(SCREEN_LOG_RING_CAPACITY, values, huge)
        self.assertEqual(closed, ref)
        self.assertLess(closed.next_index, SCREEN_LOG_RING_CAPACITY)
        self.assertLess(closed.oldest_index, SCREEN_LOG_RING_CAPACITY)
        self.assertEqual(closed.ordered, tuple(values[-20:]))


class EarlyConsoleMutationTest(unittest.TestCase):
    def test_mutant_missing_bpp_scale_changes_pixel_addresses(self) -> None:
        args = (60, 170, 12, 20, 80, 100)
        ref = closed_form_geometry(*args)
        mutant = mutant_geometry_missing_bpp_scale(*args)
        self.assertNotEqual(mutant.last_pixel_addr, ref.last_pixel_addr)
        last_x = 60 + 12 * 80 - 1
        self.assertEqual(ref.last_pixel_addr - mutant.last_pixel_addr,
                         last_x * 3)
        self.assertEqual(mutant.first_pixel_addr, ref.first_pixel_addr)

    def test_mutant_ignore_failure_band_marks_band_layout_safe(self) -> None:
        args = (60, 0, 12, 1, 80, 100)
        ref = closed_form_geometry(*args)
        mutant = mutant_geometry_ignore_failure_band(*args)
        self.assertTrue(ref.overlaps_failure_band)
        self.assertFalse(ref.safe)
        self.assertNotEqual(mutant.overlaps_failure_band,
                            ref.overlaps_failure_band)
        self.assertNotEqual(mutant.safe, ref.safe)
        self.assertTrue(mutant.safe)

    def test_mutant_cols_max_ceiling_accepts_one_pixel_overflow(self) -> None:
        args = (1001, 128, 1, 1, 80, 100)
        ref = closed_form_geometry(*args)
        mutant = mutant_cols_max_ceiling(*args)
        self.assertEqual(ref.cols_max, 0)
        self.assertEqual(mutant.cols_max, 1)
        self.assertNotEqual(mutant.cols_max, ref.cols_max)
        self.assertFalse(ref.fits_frame)

    def test_mutant_ring_wrap_off_by_one_at_full_boundary(self) -> None:
        capacity = SCREEN_LOG_RING_CAPACITY
        values = [f"M{i}" for i in range(capacity + 1)]
        ref_full = reference_ring_state(capacity, values[:capacity])
        mutant_full = mutant_ring_wrap_after_cap_plus_one(
            capacity, values[:capacity])
        self.assertNotEqual(mutant_full.next_index, ref_full.next_index)
        self.assertEqual(ref_full.next_index, 0)
        self.assertEqual(mutant_full.next_index, capacity)
        ref_over = reference_ring_state(capacity, values)
        mutant_over = mutant_ring_wrap_after_cap_plus_one(capacity, values)
        self.assertNotEqual(mutant_over.ordered, ref_over.ordered)
        # Reference keeps the newest capacity lines; the mutant drops the
        # wrong (older) window when starting at cursor 0.
        self.assertEqual(ref_over.ordered, tuple(values[1:capacity + 1]))
        self.assertEqual(mutant_over.ordered, tuple(values[:capacity]))


if __name__ == "__main__":
    unittest.main()
