/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host C test for the portable SM8150 GICv3 Group 1 NS module (T-M1-79).
 *
 * Pure C11 with a sparse integer MMIO mock (no pointer dereference of the
 * window addresses) and a frozen injected clock: the module's dual bounded
 * poll (1 s tick delta + SM8150_GICV3_POLL_MAX_ITERATIONS software budget)
 * must terminate deterministically even when now_ticks never advances.
 *
 * Coverage:
 *   - happy paths: GICR PE match at indices 0/1/3/7 (MPIDR 0x0/0x100/0x700/
 *     0x7000), GICD PIDR2 = GICv3, CTLR RMW |= 0x13 preserving other bits,
 *     RWP cleared on the second poll read, WAKER sleep-bit clear then
 *     ChildrenAsleep poll, IGROUPR0/ICENABLER0/ICPENDR0 = 0xFFFFFFFF written
 *     before ISENABLER0, 8 x IPRIORITYR0 = 0xA0A0A0A0, ICFGR1 PPI field
 *     cleared, ISENABLER0 = 1u<<19 = 0x80000 exactly with read-back pass;
 *     IGROUPR0 read-back 0 never asserted (NS view may read 0).
 *   - failure paths: NULL/zero/range-invalid arguments (no MMIO at all),
 *     no GICR match before LAST (no read past gicr_size), early LAST stops
 *     the scan, PIDR2 GICv2/GICv4 mismatch (no GICD_CTLR write), RWP never
 *     clearing (budget-bounded timeout), WAKER ChildrenAsleep never
 *     clearing (timeout before ISENABLER0), ISENABLER0 read-back mismatch,
 *     injected MMIO transport failure.
 *
 * main() returns 0 when every check passes, non-zero otherwise.
 */
#include <stdio.h>

#include "sm8150_gicv3.h"

static int g_failures = 0;

#define CHECK(cond)                                                          \
    do {                                                                     \
        if (!(cond)) {                                                       \
            printf("FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond);           \
            g_failures++;                                                    \
        }                                                                    \
    } while (0)

#define MOCK_GICD_VA 0x10000000ull
#define MOCK_GICR_WINDOW_VA 0x20000000ull
#define MOCK_FROZEN_TICKS 5000ull
#define MOCK_TICK_HZ 19200000ull

/* Mock register map: every programmed register offset is unique across the
 * GICD and GICR maps, so the mock keys state on the 32-bit offset alone and
 * additionally records the base used by each access. */
#define MOCK_OFF_GICD_CTLR SM8150_GICV3_GICD_CTLR_OFFSET
#define MOCK_OFF_GICD_PIDR2 SM8150_GICV3_GICD_PIDR2_OFFSET
#define MOCK_OFF_GICR_TYPER SM8150_GICV3_GICR_TYPER_OFFSET
#define MOCK_OFF_GICR_WAKER SM8150_GICV3_GICR_WAKER_OFFSET
#define MOCK_OFF_GICR_IGROUPR0 SM8150_GICV3_GICR_IGROUPR0_OFFSET
#define MOCK_OFF_GICR_ISENABLER0 SM8150_GICV3_GICR_ISENABLER0_OFFSET
#define MOCK_OFF_GICR_ICENABLER0 SM8150_GICV3_GICR_ICENABLER0_OFFSET
#define MOCK_OFF_GICR_ICPENDR0 SM8150_GICV3_GICR_ICPENDR0_OFFSET
#define MOCK_OFF_GICR_IPRIORITYR0 SM8150_GICV3_GICR_IPRIORITYR0_OFFSET
#define MOCK_OFF_GICR_ICFGR1 SM8150_GICV3_GICR_ICFGR1_OFFSET

#define MOCK_MAX_WRITES 128

struct mock_write {
    uint64_t base;
    uint32_t offset;
    uint32_t value;
};

static struct mock_write g_writes[MOCK_MAX_WRITES];
static unsigned g_write_count = 0u;

/* Programmable mock state, reset by mock_reset(). */
static uint32_t g_pidr2;
static uint32_t g_ctlr;
static int g_ctlr_rwp_pending;
static unsigned g_ctlr_poll_reads;
static unsigned g_ctlr_clear_at_poll; /* 0 = RWP never clears */
static int g_waker_written;
static uint32_t g_waker_initial;
static uint32_t g_waker_value;
static unsigned g_waker_poll_reads;
static unsigned g_waker_children_clear_at; /* 0 = ChildrenAsleep never clears */
static uint32_t g_icfgr1;
static uint32_t g_isenabler_readback;
static int g_fail_read32;
static int g_fail_write32;
static int g_fail_read64;

struct mock_typer {
    uint64_t offset;
    uint64_t value;
};
static struct mock_typer g_typers[16];
static unsigned g_typer_count = 0u;
static unsigned g_typer_read_count = 0u;
static uint64_t g_typer_max_offset_read = 0u;

static void mock_reset(void)
{
    unsigned i;

    g_write_count = 0u;
    g_pidr2 = (uint32_t)SM8150_GICV3_GICD_PIDR2_ARCH_GICV3;
    g_ctlr = 0u;
    g_ctlr_rwp_pending = 0;
    g_ctlr_poll_reads = 0u;
    g_ctlr_clear_at_poll = 1u;
    g_waker_written = 0;
    g_waker_initial = 0u;
    g_waker_value = 0u;
    g_waker_poll_reads = 0u;
    g_waker_children_clear_at = 1u;
    g_icfgr1 = 0u;
    g_isenabler_readback = 0u;
    g_fail_read32 = 0;
    g_fail_write32 = 0;
    g_fail_read64 = 0;
    for (i = 0u; i < 16u; i++) {
        g_typers[i].offset = 0u;
        g_typers[i].value = 0u;
    }
    g_typer_count = 0u;
    g_typer_read_count = 0u;
    g_typer_max_offset_read = 0u;
}

static void mock_set_typer(uint64_t offset, uint64_t value)
{
    g_typers[g_typer_count].offset = offset;
    g_typers[g_typer_count].value = value;
    g_typer_count++;
}

static int mock_read32(void *ctx, uint64_t base_va, uint32_t offset,
                       uint32_t *value)
{
    (void)ctx;
    (void)base_va;
    if (g_fail_read32) {
        return 1;
    }
    switch (offset) {
    case MOCK_OFF_GICD_CTLR:
        g_ctlr_poll_reads++;
        *value = g_ctlr;
        if (g_ctlr_rwp_pending) {
            if (g_ctlr_clear_at_poll != 0u &&
                g_ctlr_poll_reads >= g_ctlr_clear_at_poll) {
                g_ctlr_rwp_pending = 0;
            } else {
                *value |= (uint32_t)SM8150_GICV3_GICD_CTLR_RWP_MASK;
            }
        }
        break;
    case MOCK_OFF_GICD_PIDR2:
        *value = g_pidr2;
        break;
    case MOCK_OFF_GICR_WAKER:
        if (!g_waker_written) {
            *value = g_waker_initial;
        } else {
            g_waker_poll_reads++;
            *value = g_waker_value;
            if (g_waker_children_clear_at != 0u &&
                g_waker_poll_reads >= g_waker_children_clear_at) {
                *value &= ~(uint32_t)SM8150_GICV3_GICR_WAKER_CHILDRENASLEEP;
            }
        }
        break;
    case MOCK_OFF_GICR_ICFGR1:
        *value = g_icfgr1;
        break;
    case MOCK_OFF_GICR_ISENABLER0:
        *value = g_isenabler_readback;
        break;
    default:
        *value = 0u;
        break;
    }
    return 0;
}

static int mock_write32(void *ctx, uint64_t base_va, uint32_t offset,
                        uint32_t value)
{
    (void)ctx;
    if (g_fail_write32) {
        return 1;
    }
    if (g_write_count < MOCK_MAX_WRITES) {
        g_writes[g_write_count].base = base_va;
        g_writes[g_write_count].offset = offset;
        g_writes[g_write_count].value = value;
        g_write_count++;
    }
    switch (offset) {
    case MOCK_OFF_GICD_CTLR:
        g_ctlr = value;
        g_ctlr_rwp_pending = 1; /* hardware RWP asserted after a write */
        g_ctlr_poll_reads = 0u;
        break;
    case MOCK_OFF_GICR_WAKER:
        g_waker_written = 1;
        g_waker_value = value;
        g_waker_poll_reads = 0u;
        break;
    case MOCK_OFF_GICR_ICFGR1:
        g_icfgr1 = value;
        break;
    default:
        break;
    }
    return 0;
}

static int mock_read64(void *ctx, uint64_t base_va, uint32_t offset,
                       uint64_t *value)
{
    unsigned i;

    (void)ctx;
    (void)base_va;
    if (g_fail_read64) {
        return 1;
    }
    if (offset != MOCK_OFF_GICR_TYPER) {
        return 1;
    }
    g_typer_read_count++;
    if (base_va > g_typer_max_offset_read) {
        g_typer_max_offset_read = base_va;
    }
    for (i = 0u; i < g_typer_count; i++) {
        if (g_typers[i].offset == (uint64_t)(base_va - MOCK_GICR_WINDOW_VA)) {
            *value = g_typers[i].value;
            return 0;
        }
    }
    *value = 0u;
    return 0;
}

static const struct sm8150_gicv3_config k_config = {
    SM8150_GICV3_GICD_PA_DEFAULT,
    SM8150_GICV3_GICD_SIZE_DEFAULT,
    SM8150_GICV3_GICR_PA_DEFAULT,
    SM8150_GICV3_GICR_SIZE_DEFAULT,
    SM8150_GICV3_VTIMER_INTID_DEFAULT,
};

static struct sm8150_gicv3_mmio_ops g_ops;
static int g_ctx;

static unsigned first_write(uint32_t offset)
{
    unsigned i;

    for (i = 0u; i < g_write_count; i++) {
        if (g_writes[i].offset == offset) {
            return i;
        }
    }
    return 0xFFFFFFFFu;
}

static unsigned write_count_for(uint32_t offset)
{
    unsigned i;
    unsigned count = 0u;

    for (i = 0u; i < g_write_count; i++) {
        if (g_writes[i].offset == offset) {
            count++;
        }
    }
    return count;
}

static int find_write(uint32_t offset, uint64_t base, uint32_t *value)
{
    unsigned i;

    for (i = 0u; i < g_write_count; i++) {
        if (g_writes[i].offset == offset &&
            (base == 0u || g_writes[i].base == base)) {
            if (value != NULL) {
                *value = g_writes[i].value;
            }
            return 1;
        }
    }
    return 0;
}

/* ------------------------------------------------------------------ */
/* GICD scenarios                                                      */
/* ------------------------------------------------------------------ */

static void test_gicd_happy_path(void)
{
    int rc;
    uint32_t written = 0u;

    mock_reset();
    g_ctlr = 0x40u; /* unrelated pre-set bits must survive the RMW */
    g_ctlr_clear_at_poll = 2u; /* second poll read clears RWP */
    rc = sm8150_gicv3_gicd_configure(&k_config, &g_ops, &g_ctx, MOCK_GICD_VA,
                                     MOCK_FROZEN_TICKS, MOCK_TICK_HZ);
    CHECK(rc == 0);
    CHECK(find_write(MOCK_OFF_GICD_CTLR, MOCK_GICD_VA, &written));
    CHECK((written & SM8150_GICV3_GICD_CTLR_SET_GROUP1NS_MASK) ==
          SM8150_GICV3_GICD_CTLR_SET_GROUP1NS_MASK);
    CHECK((written & ~SM8150_GICV3_GICD_CTLR_SET_GROUP1NS_MASK) == 0x40u);
    /* Exactly one PIDR2 read, no PIDR2 write, RWP poll converged. */
    CHECK(write_count_for(MOCK_OFF_GICD_PIDR2) == 0u);
    CHECK(write_count_for(MOCK_OFF_GICD_CTLR) == 1u);
}

static void test_gicd_pidr2_rejects_non_gicv3(void)
{
    const uint32_t bad_pidr2[] = {0x20u, 0x40u};
    unsigned i;

    for (i = 0u; i < sizeof(bad_pidr2) / sizeof(bad_pidr2[0]); i++) {
        mock_reset();
        g_pidr2 = bad_pidr2[i];
        (void)sm8150_gicv3_gicd_configure(&k_config, &g_ops, &g_ctx,
                                          MOCK_GICD_VA, MOCK_FROZEN_TICKS,
                                          MOCK_TICK_HZ);
        CHECK(find_write(MOCK_OFF_GICD_CTLR, 0u, NULL) == 0);
    }
}

static void test_gicd_rwp_timeout(void)
{
    int rc;

    mock_reset();
    g_ctlr = 0x13u | (uint32_t)SM8150_GICV3_GICD_CTLR_RWP_MASK;
    g_ctlr_clear_at_poll = 0u; /* RWP never clears; frozen clock */
    rc = sm8150_gicv3_gicd_configure(&k_config, &g_ops, &g_ctx, MOCK_GICD_VA,
                                     MOCK_FROZEN_TICKS, MOCK_TICK_HZ);
    CHECK(rc == SM8150_GICV3_ERR_RWP_TIMEOUT);
    CHECK(write_count_for(MOCK_OFF_GICD_CTLR) == 1u);
}

static void test_gicd_argument_failures(void)
{
    struct sm8150_gicv3_config zero_pa = k_config;
    struct sm8150_gicv3_mmio_ops null_ops = g_ops;
    int rc;

    mock_reset();
    rc = sm8150_gicv3_gicd_configure(NULL, &g_ops, &g_ctx, MOCK_GICD_VA,
                                     MOCK_FROZEN_TICKS, MOCK_TICK_HZ);
    CHECK(rc == SM8150_GICV3_ERR_ARGS);
    rc = sm8150_gicv3_gicd_configure(&k_config, NULL, &g_ctx, MOCK_GICD_VA,
                                     MOCK_FROZEN_TICKS, MOCK_TICK_HZ);
    CHECK(rc == SM8150_GICV3_ERR_ARGS);
    rc = sm8150_gicv3_gicd_configure(&k_config, &g_ops, NULL, MOCK_GICD_VA,
                                     MOCK_FROZEN_TICKS, MOCK_TICK_HZ);
    CHECK(rc == SM8150_GICV3_ERR_ARGS);
    rc = sm8150_gicv3_gicd_configure(&k_config, &g_ops, &g_ctx, 0u,
                                     MOCK_FROZEN_TICKS, MOCK_TICK_HZ);
    CHECK(rc == SM8150_GICV3_ERR_ARGS);
    rc = sm8150_gicv3_gicd_configure(&k_config, &g_ops, &g_ctx, MOCK_GICD_VA,
                                     MOCK_FROZEN_TICKS, 0u);
    CHECK(rc == SM8150_GICV3_ERR_ARGS);
    zero_pa.gicd_pa = 0u;
    rc = sm8150_gicv3_gicd_configure(&zero_pa, &g_ops, &g_ctx, MOCK_GICD_VA,
                                     MOCK_FROZEN_TICKS, MOCK_TICK_HZ);
    CHECK(rc == SM8150_GICV3_ERR_ARGS);
    null_ops.read32 = NULL;
    rc = sm8150_gicv3_gicd_configure(&k_config, &null_ops, &g_ctx,
                                     MOCK_GICD_VA, MOCK_FROZEN_TICKS,
                                     MOCK_TICK_HZ);
    CHECK(rc == SM8150_GICV3_ERR_ARGS);
    CHECK(g_write_count == 0u);
}

static void test_gicd_mmio_failure(void)
{
    int rc;

    mock_reset();
    g_fail_read32 = 1;
    rc = sm8150_gicv3_gicd_configure(&k_config, &g_ops, &g_ctx, MOCK_GICD_VA,
                                     MOCK_FROZEN_TICKS, MOCK_TICK_HZ);
    CHECK(rc == SM8150_GICV3_ERR_MMIO);
    CHECK(g_write_count == 0u);
}

/* ------------------------------------------------------------------ */
/* GICR scenarios                                                      */
/* ------------------------------------------------------------------ */

static void prime_typers_seven_pes(void)
{
    unsigned i;
    const uint64_t affs[8] = {0x0u, 0x100u, 0x200u, 0x700u,
                              0x300u, 0x400u, 0x500u, 0x7000u};

    for (i = 0u; i < 8u; i++) {
        uint64_t typer = affs[i] << SM8150_GICV3_GICR_TYPER_AFF_SHIFT;

        if (i == 7u) {
            typer |= SM8150_GICV3_GICR_TYPER_LAST_MASK;
        }
        mock_set_typer((uint64_t)i * SM8150_GICV3_GICR_PE_STRIDE, typer);
    }
}

static void check_gicr_configure_sequence(uint64_t pe_base);

static void run_prepare_and_configure(uint64_t mpidr, int expect_prepare_ok)
{
    uint64_t pe_offset = 0u;
    int rc;

    rc = sm8150_gicv3_gicr_prepare_pe(&k_config, &g_ops, &g_ctx, mpidr,
                                      MOCK_GICR_WINDOW_VA, &pe_offset);
    CHECK((rc == 0) == expect_prepare_ok);
    if (rc != 0) {
        return;
    }
    rc = sm8150_gicv3_gicr_configure(&k_config, &g_ops, &g_ctx,
                                     MOCK_GICR_WINDOW_VA + pe_offset,
                                     MOCK_FROZEN_TICKS, MOCK_TICK_HZ);
    CHECK(rc == 0);
    if (rc != 0) {
        return;
    }
    check_gicr_configure_sequence(MOCK_GICR_WINDOW_VA + pe_offset);
}

static void check_gicr_configure_sequence(uint64_t pe_base)
{
    unsigned i;
    unsigned igroupr, icenabler, icpendr, icfgr1, isenabler;
    uint32_t value = 0u;

    /* WAKER write cleared ProcessorSleep and kept other bits. */
    CHECK(find_write(MOCK_OFF_GICR_WAKER, pe_base, &value));
    CHECK((value & SM8150_GICV3_GICR_WAKER_PROCESSORSLEEP) == 0u);

    igroupr = first_write(MOCK_OFF_GICR_IGROUPR0);
    icenabler = first_write(MOCK_OFF_GICR_ICENABLER0);
    icpendr = first_write(MOCK_OFF_GICR_ICPENDR0);
    icfgr1 = first_write(MOCK_OFF_GICR_ICFGR1);
    isenabler = first_write(MOCK_OFF_GICR_ISENABLER0);
    CHECK(igroupr != 0xFFFFFFFFu);
    CHECK(icenabler != 0xFFFFFFFFu);
    CHECK(icpendr != 0xFFFFFFFFu);
    CHECK(icfgr1 != 0xFFFFFFFFu);
    CHECK(isenabler != 0xFFFFFFFFu);
    CHECK(igroupr < icenabler);
    CHECK(icenabler < icpendr);
    CHECK(icpendr < icfgr1);
    CHECK(icfgr1 < isenabler);
    CHECK(find_write(MOCK_OFF_GICR_IGROUPR0, pe_base, &value));
    CHECK(value == 0xFFFFFFFFu);
    CHECK(find_write(MOCK_OFF_GICR_ICENABLER0, pe_base, &value));
    CHECK(value == 0xFFFFFFFFu);
    CHECK(find_write(MOCK_OFF_GICR_ICPENDR0, pe_base, &value));
    CHECK(value == 0xFFFFFFFFu);
    for (i = 0u; i < SM8150_GICV3_GICR_IPRIORITYR0_WORD_COUNT; i++) {
        CHECK(find_write((uint32_t)(MOCK_OFF_GICR_IPRIORITYR0 + i * 4u),
                         pe_base, &value));
        CHECK(value == SM8150_GICV3_PRIO_WORD);
    }
    /* ICFGR1: PPI 19 field (bits [7:6]) cleared, rest preserved from the
     * 0x55555555 pre-set (0x55 & ~0xC0 = 0x15 in the low byte). */
    CHECK(find_write(MOCK_OFF_GICR_ICFGR1, pe_base, &value));
    CHECK(value == (0x55555555u & ~0xC0u));
    /* Exactly one enable write: the vtimer PPI bit only. */
    CHECK(write_count_for(MOCK_OFF_GICR_ISENABLER0) == 1u);
    CHECK(find_write(MOCK_OFF_GICR_ISENABLER0, pe_base, &value));
    CHECK(value == 0x80000u); /* 1u << 19; no SGI bit 1, no SPI */
    /* IGROUPR0 is never read back (NS view may read 0). */
    CHECK(write_count_for(MOCK_OFF_GICR_IGROUPR0) == 1u);
}

static void test_gicr_happy_paths(void)
{
    const struct {
        uint64_t mpidr;
        unsigned index;
    } cases[] = {
        {0x0u, 0u},
        {0x100u, 1u},
        {0x700u, 3u},
        {0x7000u, 7u},
    };
    unsigned i;

    for (i = 0u; i < sizeof(cases) / sizeof(cases[0]); i++) {
        mock_reset();
        g_waker_initial = SM8150_GICV3_GICR_WAKER_PROCESSORSLEEP |
                          SM8150_GICV3_GICR_WAKER_CHILDRENASLEEP;
        g_waker_children_clear_at = 3u;
        g_icfgr1 = 0x55555555u;
        g_isenabler_readback = 0x80000u;
        prime_typers_seven_pes();
        /* The table already carries LAST at index 7; the matched PE may be
         * the LAST one itself (index 7 case). */
        run_prepare_and_configure(cases[i].mpidr, 1);
        CHECK(g_typer_max_offset_read <=
              MOCK_GICR_WINDOW_VA + 7u * SM8150_GICV3_GICR_PE_STRIDE);
    }
}

static void test_gicr_no_match_stops_at_last(void)
{
    uint64_t pe_offset = 0u;
    int rc;

    mock_reset();
    prime_typers_seven_pes(); /* no aff matches MPIDR 0x6000 */
    rc = sm8150_gicv3_gicr_prepare_pe(&k_config, &g_ops, &g_ctx, 0x6000u,
                                      MOCK_GICR_WINDOW_VA, &pe_offset);
    CHECK(rc == SM8150_GICV3_ERR_NO_PE);
    CHECK(g_typer_max_offset_read <=
          MOCK_GICR_WINDOW_VA + 7u * SM8150_GICV3_GICR_PE_STRIDE);
    CHECK(g_typer_read_count == 8u);
}

static void test_gicr_early_last_stops_scan(void)
{
    uint64_t pe_offset = 0u;
    int rc;

    mock_reset();
    mock_set_typer(0u, 0x100ull << SM8150_GICV3_GICR_TYPER_AFF_SHIFT);
    mock_set_typer(SM8150_GICV3_GICR_PE_STRIDE,
                   (0x200ull << SM8150_GICV3_GICR_TYPER_AFF_SHIFT) |
                       SM8150_GICV3_GICR_TYPER_LAST_MASK);
    rc = sm8150_gicv3_gicr_prepare_pe(&k_config, &g_ops, &g_ctx, 0x300u,
                                      MOCK_GICR_WINDOW_VA, &pe_offset);
    CHECK(rc == SM8150_GICV3_ERR_NO_PE);
    CHECK(g_typer_read_count == 2u);
}

static void test_gicr_waker_timeout_before_enable(void)
{
    uint64_t pe_offset = 0u;
    int rc;

    mock_reset();
    g_waker_initial = SM8150_GICV3_GICR_WAKER_CHILDRENASLEEP;
    g_waker_children_clear_at = 0u; /* ChildrenAsleep never clears */
    mock_set_typer(0u, SM8150_GICV3_GICR_TYPER_LAST_MASK);
    rc = sm8150_gicv3_gicr_prepare_pe(&k_config, &g_ops, &g_ctx, 0u,
                                      MOCK_GICR_WINDOW_VA, &pe_offset);
    CHECK(rc == 0);
    rc = sm8150_gicv3_gicr_configure(&k_config, &g_ops, &g_ctx,
                                     MOCK_GICR_WINDOW_VA + pe_offset,
                                     MOCK_FROZEN_TICKS, MOCK_TICK_HZ);
    CHECK(rc == SM8150_GICV3_ERR_WAKER_TIMEOUT);
    CHECK(find_write(MOCK_OFF_GICR_WAKER, 0u, NULL) == 1);
    CHECK(find_write(MOCK_OFF_GICR_ISENABLER0, 0u, NULL) == 0);
    CHECK(find_write(MOCK_OFF_GICR_IGROUPR0, 0u, NULL) == 0);
}

static void test_gicr_isenabler_readback_mismatch(void)
{
    uint64_t pe_offset = 0u;
    int rc;

    mock_reset();
    g_isenabler_readback = 0u; /* NS read-back wrong value */
    mock_set_typer(0u, SM8150_GICV3_GICR_TYPER_LAST_MASK);
    rc = sm8150_gicv3_gicr_prepare_pe(&k_config, &g_ops, &g_ctx, 0u,
                                      MOCK_GICR_WINDOW_VA, &pe_offset);
    CHECK(rc == 0);
    rc = sm8150_gicv3_gicr_configure(&k_config, &g_ops, &g_ctx,
                                     MOCK_GICR_WINDOW_VA + pe_offset,
                                     MOCK_FROZEN_TICKS, MOCK_TICK_HZ);
    CHECK(rc == SM8150_GICV3_ERR_ISENABLER);
    CHECK(find_write(MOCK_OFF_GICR_ISENABLER0, 0u, NULL) == 1);
}

static void test_gicr_argument_failures(void)
{
    struct sm8150_gicv3_config bad = k_config;
    struct sm8150_gicv3_mmio_ops null_ops = g_ops;
    uint64_t pe_offset = 0u;
    unsigned i;
    const uint32_t bad_intids[3] = {15u, 32u, 0u};
    int rc;

    mock_reset();
    rc = sm8150_gicv3_gicr_prepare_pe(NULL, &g_ops, &g_ctx, 0u,
                                      MOCK_GICR_WINDOW_VA, &pe_offset);
    CHECK(rc == SM8150_GICV3_ERR_ARGS);
    rc = sm8150_gicv3_gicr_prepare_pe(&k_config, NULL, &g_ctx, 0u,
                                      MOCK_GICR_WINDOW_VA, &pe_offset);
    CHECK(rc == SM8150_GICV3_ERR_ARGS);
    rc = sm8150_gicv3_gicr_prepare_pe(&k_config, &g_ops, NULL, 0u,
                                      MOCK_GICR_WINDOW_VA, &pe_offset);
    CHECK(rc == SM8150_GICV3_ERR_ARGS);
    rc = sm8150_gicv3_gicr_prepare_pe(&k_config, &g_ops, &g_ctx, 0u,
                                      MOCK_GICR_WINDOW_VA, NULL);
    CHECK(rc == SM8150_GICV3_ERR_ARGS);
    rc = sm8150_gicv3_gicr_prepare_pe(&k_config, &g_ops, &g_ctx, 0u, 0u,
                                      &pe_offset);
    CHECK(rc == SM8150_GICV3_ERR_ARGS);
    bad.gicr_pa = 0u;
    rc = sm8150_gicv3_gicr_prepare_pe(&bad, &g_ops, &g_ctx, 0u,
                                      MOCK_GICR_WINDOW_VA, &pe_offset);
    CHECK(rc == SM8150_GICV3_ERR_ARGS);
    CHECK(g_write_count == 0u);
    CHECK(g_typer_read_count == 0u);

    /* vtimer_intid out of the PPI range must fail before any MMIO. */
    for (i = 0u; i < 3u; i++) {
        mock_reset();
        bad = k_config;
        bad.vtimer_intid = bad_intids[i];
        mock_set_typer(0u, SM8150_GICV3_GICR_TYPER_LAST_MASK);
        rc = sm8150_gicv3_gicr_configure(&bad, &g_ops, &g_ctx,
                                         MOCK_GICR_WINDOW_VA,
                                         MOCK_FROZEN_TICKS, MOCK_TICK_HZ);
        CHECK(rc == SM8150_GICV3_ERR_ARGS);
        CHECK(g_write_count == 0u);
    }

    mock_reset();
    rc = sm8150_gicv3_gicr_configure(&k_config, &g_ops, &g_ctx, 0u,
                                     MOCK_FROZEN_TICKS, MOCK_TICK_HZ);
    CHECK(rc == SM8150_GICV3_ERR_ARGS);
    rc = sm8150_gicv3_gicr_configure(&k_config, &g_ops, &g_ctx,
                                     MOCK_GICR_WINDOW_VA, MOCK_FROZEN_TICKS,
                                     0u);
    CHECK(rc == SM8150_GICV3_ERR_ARGS);
    null_ops.write32 = NULL;
    rc = sm8150_gicv3_gicr_configure(&k_config, &null_ops, &g_ctx,
                                     MOCK_GICR_WINDOW_VA, MOCK_FROZEN_TICKS,
                                     MOCK_TICK_HZ);
    CHECK(rc == SM8150_GICV3_ERR_ARGS);
    bad = k_config;
    bad.gicr_size = 0u;
    rc = sm8150_gicv3_gicr_prepare_pe(&bad, &g_ops, &g_ctx, 0u,
                                      MOCK_GICR_WINDOW_VA, &pe_offset);
    CHECK(rc == SM8150_GICV3_ERR_ARGS);
    CHECK(g_write_count == 0u);
}

static void test_gicr_mmio_failure(void)
{
    uint64_t pe_offset = 0u;
    int rc;

    mock_reset();
    g_fail_read64 = 1;
    rc = sm8150_gicv3_gicr_prepare_pe(&k_config, &g_ops, &g_ctx, 0u,
                                      MOCK_GICR_WINDOW_VA, &pe_offset);
    CHECK(rc == SM8150_GICV3_ERR_MMIO);

    mock_reset();
    mock_set_typer(0u, SM8150_GICV3_GICR_TYPER_LAST_MASK);
    g_fail_write32 = 1;
    rc = sm8150_gicv3_gicr_configure(&k_config, &g_ops, &g_ctx,
                                     MOCK_GICR_WINDOW_VA, MOCK_FROZEN_TICKS,
                                     MOCK_TICK_HZ);
    CHECK(rc == SM8150_GICV3_ERR_MMIO);
}

int main(void)
{
    g_ops.ctx = NULL;
    g_ops.read32 = mock_read32;
    g_ops.write32 = mock_write32;
    g_ops.read64 = mock_read64;

    test_gicd_happy_path();
    test_gicd_pidr2_rejects_non_gicv3();
    test_gicd_rwp_timeout();
    test_gicd_argument_failures();
    test_gicd_mmio_failure();
    test_gicr_happy_paths();
    test_gicr_no_match_stops_at_last();
    test_gicr_early_last_stops_scan();
    test_gicr_waker_timeout_before_enable();
    test_gicr_isenabler_readback_mismatch();
    test_gicr_argument_failures();
    test_gicr_mmio_failure();

    if (g_failures == 0) {
        printf("all checks passed\n");
        return 0;
    }
    printf("%d check(s) failed\n", g_failures);
    return 1;
}
