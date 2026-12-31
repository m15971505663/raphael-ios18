"""Host proof/falsification model for PRE-MORTEM D2 UFS above-4G DMA
addressing and CAP_64AS (T-M2-PRE-01).

The model reproduces the hardware-visible DMA address fields of the
SM8150/raphael UFS backend and the UFSHCI capability boundary:

  - drivers/soc/sm8150/ufs/include/sm8150_ufs_backend.h:179-203 DMA layout
    (UTRL 0x0000, UTMRL 0x0400, UCD 0x1000, bounce 0x2000, DMA_SIZE 0x42000)
  - drivers/soc/sm8150/ufs/src/sm8150_ufs_backend.c:541-568 UTRL/UTMRL base
    low/high register writes, :783/784/884/885/969 UCD/bounce addresses,
    :828/830-834/837 and :920/921-925/926 and :986 read/write/flush writes
  - include/ufs/ufshci.h:77 MASK_64_ADDRESSING_SUPPORT = 0x01000000 (bit 24)
  - include/ufs/ufshci.h:477-482 PRD entry (__le64 addr + reserved + __le32
    size), :494-498 UCD layout, :544-558 UTRD command_desc_base_addr,
    :586-606 UTMRD has no embedded DMA address field
  - drivers/ufs/core/ufshcd.c:10310-10316 Linux sets a 32-bit DMA mask when
    CAP_64AS is clear and :2639-2645/:3984-3985 write 64-bit PRDT/UTRD fields

Two independent implementations are checked against each other:
  - closed-form evaluator: O(1) last-byte/offset arithmetic with explicit
    uint64 addition-overflow precheck;
  - page-granularity reference evaluator: walks the 4 KiB pages covered by
    the DMA block and explicitly splits every field address into its written
    low/high 32-bit words, checking each field against its CAP_64AS=0 max.

The suite catches off-by-one 4G endpoints, crossing blocks whose descriptors
still fit below 4G, low-32-bit truncation masking high physical addresses,
uint64 addition wraparound that would otherwise look like a low address,
missing fields in the field inventory, and CAP_64AS gating mistakes. Four
deliberately broken mutants are asserted to differ from the correct model.

No network, XNU cache, pinned source tree, private input or device is read by
this file.
"""
from __future__ import annotations

from dataclasses import dataclass
import unittest

# ---------------------------------------------------------------------------
# Pinned constants (sources are repository paths and pinned commits)
# ---------------------------------------------------------------------------
PINNED_LINUX_COMMIT = "adc218676eef25575469234709c2d87185ca223a"
PINNED_XNU_COMMIT = "d4514f0bc1d3f944c22d92e68b646ac3fb40d452"

UINT32_MAX = 0xFFFFFFFF
UINT64_MAX = 0xFFFFFFFFFFFFFFFF
ADDR_4G = 1 << 32
ADDR_4G_LAST_BYTE = ADDR_4G - 1
PAGE_STEP = 0x1000  # explicit 4 KiB page enumeration step for the model

# include/ufs/ufshci.h:25 REG_CONTROLLER_CAPABILITIES = 0x00
UFS_REG_CAPABILITIES = 0x00
# include/ufs/ufshci.h:77 MASK_64_ADDRESSING_SUPPORT = 0x01000000 (bit 24)
UFS_CAP_64AS_MASK = 0x01000000

# include/ufs/ufshci.h:42-43,47-48 base low/high register offsets
UFS_REG_UTRLBA = 0x50
UFS_REG_UTRLBA_H = 0x54
UFS_REG_UTMRLBA = 0x70
UFS_REG_UTMRLBA_H = 0x74

# drivers/soc/sm8150/ufs/include/sm8150_ufs_backend.h:188-203
# (include/ufs/ufshci.h:477-482 PRD entry is 16 bytes; :544-558 UTRD DW4-5)
DMA_UTRL_OFFSET = 0x0000
DMA_UTMRL_OFFSET = 0x0400
DMA_UCD_OFFSET = 0x1000
DMA_BOUNCE_OFFSET = 0x2000
BOUNCE_SIZE = 0x40000
DMA_SIZE = 0x42000
UTRL_ALIGN = 0x400
PRDT_ENTRY_SIZE = 16
UCD_PRDT_OFFSET = 1024

# boards/raphael/board.toml:50-59,125-128 and
# docs/ARCHITECTURE.md:609-626 (provisional, spec:docs/ARCHITECTURE.md#A.1)
DRAM_BASE = 0x80000000
XNU_OWNED_SIZE = 0xBE000000


@dataclass(frozen=True)
class DmaField:
    """One hardware-visible DMA address written by the UFS backend."""

    name: str
    offset: int
    storage_bits: int
    write_sites: tuple[str, ...]


# Complete hardware-visible address inventory. UTMRD is deliberately absent:
# the backend never constructs UTMRD entries (only UTMRL base registers are
# programmed at sm8150_ufs_backend.c:562-567), and include/ufs/ufshci.h:586-606
# shows struct utp_task_req_desc carries no embedded DMA address field.
FIELD_INVENTORY: tuple[DmaField, ...] = (
    DmaField(
        "utrl_base",
        DMA_UTRL_OFFSET,
        64,
        (
            "sm8150_ufs_backend.c:541,554-559 UTRLBA/UTRLBA_H low/high writes",
        ),
    ),
    DmaField(
        "utmrl_base",
        DMA_UTMRL_OFFSET,
        64,
        (
            "sm8150_ufs_backend.c:542,562-567 UTMRLBA/UTMRLBA_H low/high writes",
        ),
    ),
    DmaField(
        "utrd_ucd_base",
        DMA_UCD_OFFSET,
        64,
        (
            "sm8150_ufs_backend.c:783,828 read UTRD DW4/DW5 ufs_put_le64",
            "sm8150_ufs_backend.c:884,920 write UTRD DW4/DW5 ufs_put_le64",
            "sm8150_ufs_backend.c:969,986 flush UTRD DW4/DW5 ufs_put_le64",
        ),
    ),
    DmaField(
        "prdt_bounce_addr",
        DMA_BOUNCE_OFFSET,
        64,
        (
            "sm8150_ufs_backend.c:784,837 read PRDT DW0/DW1 ufs_put_le64",
            "sm8150_ufs_backend.c:885,926 write PRDT DW0/DW1 ufs_put_le64",
        ),
    ),
)


@dataclass(frozen=True)
class DmaBoundaryReport:
    status: str  # "checked" or "overflow"
    block_last: int | None
    block_within_32bit: bool
    pages_checked: int
    violations: tuple[str, ...]
    effective_addresses: tuple[tuple[str, int], ...]


def _overflow_report() -> DmaBoundaryReport:
    return DmaBoundaryReport(
        status="overflow",
        block_last=None,
        block_within_32bit=False,
        pages_checked=0,
        violations=(),
        effective_addresses=(),
    )


def _validate_args(dma_pa: int, dma_size: int) -> None:
    if not isinstance(dma_pa, int) or not isinstance(dma_size, int):
        raise TypeError("dma_pa and dma_size must be integers")
    if dma_pa < 0 or dma_pa > UINT64_MAX:
        raise ValueError("dma_pa outside uint64")
    if dma_size <= 0 or dma_size > UINT64_MAX:
        raise ValueError("dma_size outside (0, UINT64_MAX]")


def dma_block_within_32bit(dma_pa: int, dma_size: int) -> bool:
    """Closed-form block predicate: last byte <= 0xffffffff, no overflow.

    Mirrors the existing uint64 precheck at sm8150_ufs_backend.c:673
    (dma_pa > UINT64_MAX - dma_size), i.e. an addition pa + size that would
    wrap in uint64_t is reported as overflow rather than as a wrapping block.
    """
    _validate_args(dma_pa, dma_size)
    if dma_pa + dma_size > UINT64_MAX:
        return False
    return dma_pa + dma_size - 1 <= ADDR_4G_LAST_BYTE


def evaluate_fields_closed_form(
    cap_64as: int,
    dma_pa: int,
    dma_size: int,
    fields: tuple[DmaField, ...] = FIELD_INVENTORY,
) -> DmaBoundaryReport:
    """Implementation 1: closed-form offset/last-byte predicate per field."""
    if cap_64as not in (0, 1):
        raise ValueError("cap_64as must be 0 or 1")
    _validate_args(dma_pa, dma_size)
    if dma_pa + dma_size > UINT64_MAX:
        return _overflow_report()
    block_last = dma_pa + dma_size - 1
    within = block_last <= ADDR_4G_LAST_BYTE
    pages = block_last // PAGE_STEP - dma_pa // PAGE_STEP + 1
    max_addr = UINT32_MAX if cap_64as == 0 else UINT64_MAX
    violations: list[str] = []
    effective: list[tuple[str, int]] = []
    for field in sorted(fields, key=lambda item: item.name):
        addr = dma_pa + field.offset
        if addr > UINT64_MAX:
            return _overflow_report()
        if addr > max_addr:
            violations.append(field.name)
        effective.append(
            (field.name, addr & UINT32_MAX if cap_64as == 0 else addr)
        )
    return DmaBoundaryReport(
        status="checked",
        block_last=block_last,
        block_within_32bit=within,
        pages_checked=pages,
        violations=tuple(violations),
        effective_addresses=tuple(effective),
    )


def evaluate_fields_reference(
    cap_64as: int,
    dma_pa: int,
    dma_size: int,
    fields: tuple[DmaField, ...] = FIELD_INVENTORY,
) -> DmaBoundaryReport:
    """Implementation 2: page-enumeration and explicit 32/64-bit word model."""
    if cap_64as not in (0, 1):
        raise ValueError("cap_64as must be 0 or 1")
    _validate_args(dma_pa, dma_size)
    if dma_pa + dma_size > UINT64_MAX:
        return _overflow_report()
    block_end = dma_pa + dma_size  # exclusive
    cursor = dma_pa
    pages = 0
    within = True
    while cursor < block_end:
        page_base = cursor & ~(PAGE_STEP - 1)
        chunk_end = page_base + PAGE_STEP
        if chunk_end > block_end:
            chunk_end = block_end
        # Every byte of this page chunk lies in [cursor, chunk_end).
        if chunk_end - 1 > ADDR_4G_LAST_BYTE:
            within = False
        pages += 1
        cursor = chunk_end
    violations: list[str] = []
    effective: list[tuple[str, int]] = []
    for field in sorted(fields, key=lambda item: item.name):
        addr = dma_pa + field.offset
        if addr > UINT64_MAX:
            return _overflow_report()
        # The backend writes either two 32-bit base registers or one le64
        # descriptor field; either way split the address into two 32-bit words.
        low_word = addr & UINT32_MAX
        high_word = (addr >> 32) & UINT32_MAX
        written_addr = low_word | (high_word << 32)
        if cap_64as == 0:
            # CAP_64AS=0: only the low 32-bit word is a representable address;
            # a nonzero high word is a truncation violation.
            if high_word != 0:
                violations.append(field.name)
            effective.append((field.name, low_word))
        else:
            if written_addr > UINT64_MAX:
                return _overflow_report()
            effective.append((field.name, written_addr))
    return DmaBoundaryReport(
        status="checked",
        block_last=block_end - 1,
        block_within_32bit=within,
        pages_checked=pages,
        violations=tuple(violations),
        effective_addresses=tuple(effective),
    )


def c_add_u64(left: int, right: int) -> int:
    """Simulate unchecked C uint64_t addition (wraps modulo 2^64)."""
    return (left + right) & UINT64_MAX


def ram_bytes_above_4g(base: int, size: int) -> int:
    """Bytes of [base, base + size) at physical addresses >= 4 GiB."""
    if base < 0 or size <= 0:
        raise ValueError("invalid RAM window")
    end = base + size
    start = max(base, ADDR_4G)
    return max(0, end - start)


def _matrix_sizes() -> tuple[int, ...]:
    return (DMA_SIZE, DMA_SIZE + 1, 0x44000, 0x80000, 0x100000)


def _matrix_addresses(size: int) -> tuple[int, ...]:
    candidates = {
        0,
        PAGE_STEP,
        DRAM_BASE,
        DRAM_BASE + XNU_OWNED_SIZE - 1,
        ADDR_4G - size - PAGE_STEP,
        ADDR_4G - size,
        ADDR_4G - size + 1,
        ADDR_4G - size + 2,
        ADDR_4G - size + PAGE_STEP,
        ADDR_4G - 0x400,
        ADDR_4G,
        ADDR_4G + PAGE_STEP,
        0x1FFFFF000,
        UINT64_MAX - size,
        UINT64_MAX - size + 1,
        UINT64_MAX - PAGE_STEP,
        UINT64_MAX,
    }
    return tuple(sorted(value for value in candidates if value >= 0))


class TestUfsDmaConstantsAndInventory(unittest.TestCase):
    def test_pinned_constants_match_sources(self) -> None:
        self.assertEqual(PINNED_LINUX_COMMIT[:12], "adc218676eef")
        self.assertEqual(PINNED_XNU_COMMIT[:8], "d4514f0b")
        self.assertEqual(UFS_REG_CAPABILITIES, 0x00)
        self.assertEqual(UFS_CAP_64AS_MASK, 1 << 24)
        self.assertEqual(
            (UFS_REG_UTRLBA, UFS_REG_UTRLBA_H), (0x50, 0x54)
        )
        self.assertEqual(
            (UFS_REG_UTMRLBA, UFS_REG_UTMRLBA_H), (0x70, 0x74)
        )
        self.assertEqual(DMA_SIZE, 0x42000)
        self.assertEqual(UTRL_ALIGN, 0x400)
        self.assertEqual(PRDT_ENTRY_SIZE, 16)
        self.assertEqual(UCD_PRDT_OFFSET, 1024)
        self.assertEqual(
            DMA_BOUNCE_OFFSET + BOUNCE_SIZE, DMA_SIZE
        )
        self.assertEqual(DRAM_BASE, 0x80000000)
        self.assertEqual(XNU_OWNED_SIZE, 0xBE000000)

    def test_field_inventory_covers_all_backend_addresses(self) -> None:
        offsets = {field.name: field.offset for field in FIELD_INVENTORY}
        self.assertEqual(
            offsets,
            {
                "utrl_base": DMA_UTRL_OFFSET,
                "utmrl_base": DMA_UTMRL_OFFSET,
                "utrd_ucd_base": DMA_UCD_OFFSET,
                "prdt_bounce_addr": DMA_BOUNCE_OFFSET,
            },
        )
        self.assertEqual(len(FIELD_INVENTORY), 4)
        self.assertTrue(
            all(field.storage_bits == 64 for field in FIELD_INVENTORY)
        )
        # Every field lies inside the single DMA allocation and all field
        # authors (read, write, flush, UTRL/UTMRL base) are cited.
        for field in FIELD_INVENTORY:
            self.assertGreaterEqual(field.offset, 0)
            self.assertLess(field.offset + 4, DMA_SIZE)
            self.assertTrue(field.write_sites)
        self.assertNotIn("utmrd_base_or_payload", offsets)


class TestDualModelEquivalence(unittest.TestCase):
    def test_closed_form_and_reference_agree_on_boundary_matrix(self) -> None:
        cases = 0
        statuses = {"checked": 0, "overflow": 0}
        for size in _matrix_sizes():
            for dma_pa in _matrix_addresses(size):
                for cap_64as in (0, 1):
                    closed = evaluate_fields_closed_form(
                        cap_64as, dma_pa, size
                    )
                    reference = evaluate_fields_reference(
                        cap_64as, dma_pa, size
                    )
                    self.assertEqual(
                        closed,
                        reference,
                        msg=(
                            f"model mismatch cap={cap_64as} "
                            f"pa={dma_pa:#x} size={size:#x}"
                        ),
                    )
                    self.assertEqual(
                        closed.block_within_32bit,
                        dma_block_within_32bit(dma_pa, size),
                    )
                    self.assertEqual(
                        closed.status == "overflow",
                        dma_pa > UINT64_MAX - size,
                    )
                    if closed.status == "overflow":
                        self.assertIsNone(closed.block_last)
                        self.assertEqual(closed.violations, ())
                        self.assertEqual(closed.effective_addresses, ())
                    else:
                        self.assertEqual(
                            closed.block_last, dma_pa + size - 1
                        )
                    statuses[closed.status] += 1
                    cases += 1
        self.assertGreaterEqual(cases, 150)
        self.assertGreater(statuses["overflow"], 0)
        self.assertGreater(statuses["checked"], 0)

    def test_page_enumeration_catches_block_crossing_4g(self) -> None:
        # Block starts below 4 GiB but its last byte is the first byte of 4 GiB.
        dma_pa = ADDR_4G - DMA_SIZE + 1
        report = evaluate_fields_reference(0, dma_pa, DMA_SIZE)
        self.assertEqual(report.status, "checked")
        self.assertEqual(report.block_last, ADDR_4G)
        self.assertFalse(report.block_within_32bit)
        self.assertEqual(report.pages_checked, DMA_SIZE // PAGE_STEP + 1)


class TestBoundaryConsequences(unittest.TestCase):
    def test_exact_4g_last_byte_is_safe_endpoint(self) -> None:
        dma_pa = ADDR_4G - DMA_SIZE
        for cap_64as in (0, 1):
            closed = evaluate_fields_closed_form(cap_64as, dma_pa, DMA_SIZE)
            reference = evaluate_fields_reference(cap_64as, dma_pa, DMA_SIZE)
            self.assertEqual(closed, reference)
            self.assertEqual(closed.block_last, 0xFFFFFFFF)
            self.assertTrue(closed.block_within_32bit)
            self.assertEqual(closed.violations, ())
        self.assertTrue(dma_block_within_32bit(dma_pa, DMA_SIZE))

    def test_last_byte_at_4g_is_first_unsafe_endpoint(self) -> None:
        dma_pa = ADDR_4G - DMA_SIZE + 1
        report = evaluate_fields_closed_form(0, dma_pa, DMA_SIZE)
        self.assertEqual(report.block_last, 0x100000000)
        self.assertFalse(report.block_within_32bit)
        # Every descriptor base is still below 4 GiB, so only the block-level
        # last-byte check (not the per-field addresses) catches this crossing.
        self.assertEqual(report.violations, ())
        self.assertFalse(dma_block_within_32bit(dma_pa, DMA_SIZE))

    def test_block_at_4g_truncates_all_fields_to_low_aliases(self) -> None:
        dma_pa = ADDR_4G
        report = evaluate_fields_closed_form(0, dma_pa, DMA_SIZE)
        self.assertFalse(report.block_within_32bit)
        self.assertEqual(
            report.violations,
            (
                "prdt_bounce_addr",
                "utmrl_base",
                "utrd_ucd_base",
                "utrl_base",
            ),
        )
        effective = dict(report.effective_addresses)
        self.assertEqual(effective["utrl_base"], 0x0)
        self.assertEqual(effective["utmrl_base"], 0x400)
        self.assertEqual(effective["utrd_ucd_base"], 0x1000)
        self.assertEqual(effective["prdt_bounce_addr"], 0x2000)

        allowed = evaluate_fields_closed_form(1, dma_pa, DMA_SIZE)
        self.assertEqual(allowed.violations, ())
        effective64 = dict(allowed.effective_addresses)
        self.assertEqual(effective64["utrl_base"], 0x100000000)
        self.assertEqual(effective64["utmrl_base"], 0x100000400)
        self.assertEqual(effective64["utrd_ucd_base"], 0x100001000)
        self.assertEqual(effective64["prdt_bounce_addr"], 0x100002000)

    def test_fields_cross_4g_mid_block_show_truncated_addresses(self) -> None:
        # UTRL/UTMRL stay below 4 GiB; UCD/bounce base addresses cross it.
        dma_pa = 0xFFFFF000
        report = evaluate_fields_closed_form(0, dma_pa, DMA_SIZE)
        self.assertFalse(report.block_within_32bit)
        self.assertEqual(
            report.violations,
            ("prdt_bounce_addr", "utrd_ucd_base"),
        )
        effective = dict(report.effective_addresses)
        self.assertEqual(effective["utrl_base"], 0xFFFFF000)
        self.assertEqual(effective["utmrl_base"], 0xFFFFF400)
        self.assertEqual(effective["utrd_ucd_base"], 0x0)
        self.assertEqual(effective["prdt_bounce_addr"], 0x1000)

    def test_uint64_addition_overflow_is_rejected_before_wrap(self) -> None:
        # Existing guard boundary: pa + size == UINT64_MAX is checked, not wrapped.
        accepted_pa = UINT64_MAX - DMA_SIZE
        accepted = evaluate_fields_closed_form(0, accepted_pa, DMA_SIZE)
        self.assertEqual(accepted.status, "checked")
        self.assertEqual(accepted.block_last, UINT64_MAX - 1)
        self.assertEqual(len(accepted.violations), 4)

        # One byte higher: pa + size == 2^64 in Python but wraps to 0 in C.
        overflow_pa = UINT64_MAX - DMA_SIZE + 1
        self.assertGreater(overflow_pa + DMA_SIZE, UINT64_MAX)
        self.assertEqual(c_add_u64(overflow_pa, DMA_SIZE), 0)
        self.assertLess(c_add_u64(overflow_pa, DMA_SIZE), overflow_pa)
        for cap_64as in (0, 1):
            report = evaluate_fields_closed_form(
                cap_64as, overflow_pa, DMA_SIZE
            )
            self.assertEqual(report.status, "overflow")
            self.assertIsNone(report.block_last)
            self.assertFalse(report.block_within_32bit)
            self.assertEqual(report.violations, ())
            self.assertEqual(report.effective_addresses, ())

    def test_provisional_ram_window_overlaps_4g(self) -> None:
        self.assertEqual(ram_bytes_above_4g(DRAM_BASE, 0x80000000), 0)
        self.assertEqual(ram_bytes_above_4g(DRAM_BASE, 0x80000001), 1)
        self.assertEqual(
            ram_bytes_above_4g(DRAM_BASE, XNU_OWNED_SIZE), 0x3E000000
        )
        self.assertEqual(DRAM_BASE + XNU_OWNED_SIZE, 0x13E000000)


class TestModelMutations(unittest.TestCase):
    """Deliberately wrong models that the assertions above must distinguish."""

    def test_mutation_start_only_misses_crossing_block(self) -> None:
        def mutant_start_only(pa: int, size: int) -> bool:
            del size
            return pa <= ADDR_4G_LAST_BYTE

        dma_pa = 0xFFFFF000
        self.assertTrue(mutant_start_only(dma_pa, DMA_SIZE))
        self.assertNotEqual(
            mutant_start_only(dma_pa, DMA_SIZE),
            dma_block_within_32bit(dma_pa, DMA_SIZE),
        )

    def test_mutation_truncated_high_address_masks_violations(self) -> None:
        def mutant_truncated_report(
            cap_64as: int, pa: int, size: int
        ) -> DmaBoundaryReport:
            truncated = pa & UINT32_MAX
            return evaluate_fields_closed_form(
                cap_64as, truncated, size
            )

        dma_pa = ADDR_4G
        correct = evaluate_fields_closed_form(0, dma_pa, DMA_SIZE)
        mutant = mutant_truncated_report(0, dma_pa, DMA_SIZE)
        self.assertEqual(mutant.violations, ())
        self.assertTrue(mutant.block_within_32bit)
        self.assertNotEqual(mutant, correct)

    def test_mutation_wrapping_c_uint64_addition(self) -> None:
        def mutant_wrapping_report(
            pa: int, size: int
        ) -> DmaBoundaryReport:
            wrapped_last = (pa + size - 1) & UINT64_MAX
            return DmaBoundaryReport(
                status="checked",
                block_last=wrapped_last,
                block_within_32bit=wrapped_last <= ADDR_4G_LAST_BYTE,
                pages_checked=1,
                violations=(),
                effective_addresses=(),
            )

        dma_pa = (1 << 64) - 0x1000
        correct = evaluate_fields_closed_form(0, dma_pa, DMA_SIZE)
        mutant = mutant_wrapping_report(dma_pa, DMA_SIZE)
        self.assertEqual(correct.status, "overflow")
        self.assertEqual(mutant.status, "checked")
        self.assertEqual(mutant.block_last, 0x40FFF)
        self.assertTrue(mutant.block_within_32bit)
        self.assertNotEqual(mutant, correct)

    def test_mutation_inventory_missing_prdt_field(self) -> None:
        mutant_fields = tuple(
            field
            for field in FIELD_INVENTORY
            if field.name != "prdt_bounce_addr"
        )
        dma_pa = 0xFFFFE000
        correct = evaluate_fields_closed_form(
            0, dma_pa, DMA_SIZE, FIELD_INVENTORY
        )
        mutant = evaluate_fields_closed_form(
            0, dma_pa, DMA_SIZE, mutant_fields
        )
        self.assertEqual(correct.violations, ("prdt_bounce_addr",))
        self.assertEqual(mutant.violations, ())
        self.assertNotEqual(mutant, correct)

    def test_mutation_cap_64as_gating_ignored(self) -> None:
        dma_pa = ADDR_4G
        correct = evaluate_fields_closed_form(0, dma_pa, DMA_SIZE)
        mutant = evaluate_fields_closed_form(1, dma_pa, DMA_SIZE)
        self.assertEqual(len(correct.violations), 4)
        self.assertEqual(mutant.violations, ())
        self.assertNotEqual(mutant, correct)

    def test_mutation_strict_less_than_rejects_exact_safe_endpoint(self) -> None:
        def mutant_strict(pa: int, size: int) -> bool:
            return pa + size - 1 < ADDR_4G_LAST_BYTE

        dma_pa = ADDR_4G - DMA_SIZE
        self.assertTrue(dma_block_within_32bit(dma_pa, DMA_SIZE))
        self.assertFalse(mutant_strict(dma_pa, DMA_SIZE))
        self.assertNotEqual(
            mutant_strict(dma_pa, DMA_SIZE),
            dma_block_within_32bit(dma_pa, DMA_SIZE),
        )


if __name__ == "__main__":
    unittest.main()
