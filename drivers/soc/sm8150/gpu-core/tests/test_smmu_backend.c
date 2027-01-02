/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host contract tests for the SM8150 SMMU backend core
 * (drivers/soc/sm8150/gpu-core/src/sm8150_smmu_backend.c).
 *
 * Named checks map to source mutations in tests/test_gpu_smmu_backend.py:
 *   tlbi_sync_writes_invalidate_before_sync: fixed invalidate -> sync order;
 *   tlbi_sync_poll_budget_is_hard_limit: timeout at exactly max_polls polls;
 *   bridge_release_skipped_on_timeout: no ArmSmmu4KPagedRelease after a
 *     sync timeout (retired table pages stay pending);
 *   asid_scan_skips_inactive_bank_ttbr: TTBR words of inactive banks are
 *     never read.
 * The bridge checks assert the exact event sequence
 * UNMAP < INV_WRITE < SYNC_WRITE < STATUS_READ < RELEASE against a merged
 * mock-MMIO/trace log, plus the timeout variant without RELEASE.
 */
#include "sm8150_smmu_backend.h"

#include <stdio.h>

static int g_failures = 0;
static int g_checks = 0;

#define EXPECT_NAMED(name, ...)                                        \
    do {                                                               \
        ++g_checks;                                                    \
        if (!(__VA_ARGS__)) {                                          \
            ++g_failures;                                              \
            fprintf(stderr, "FAIL %s\n", (name));                      \
        }                                                              \
    } while (0)

/* Mock MMIO: sparse register file plus the status/busy semantics. */
enum {
    EV_OTHER = 0,
    EV_UNMAP,
    EV_INV_WRITE,
    EV_SYNC_WRITE,
    EV_STATUS_READ,
    EV_RELEASE,
};

#define LOG_CAP 512
static struct {
    int event;
    uint32_t offset;
    uint32_t value;
} g_log[LOG_CAP];
static size_t g_log_len = 0;

static void log_ev(int event, uint32_t offset, uint32_t value)
{
    if (g_log_len < LOG_CAP) {
        g_log[g_log_len].event = event;
        g_log[g_log_len].offset = offset;
        g_log[g_log_len].value = value;
        ++g_log_len;
    }
}

static void log_reset(void)
{
    g_log_len = 0;
}

static int first_index_of(int event)
{
    for (size_t i = 0; i < g_log_len; ++i) {
        if (g_log[i].event == event) {
            return (int)i;
        }
    }
    return -1;
}

static size_t count_events(int event)
{
    size_t n = 0;
    for (size_t i = 0; i < g_log_len; ++i) {
        if (g_log[i].event == event) {
            ++n;
        }
    }
    return n;
}

static size_t count_reads_at(uint32_t offset)
{
    size_t n = 0;
    for (size_t i = 0; i < g_log_len; ++i) {
        if (g_log[i].event == EV_OTHER && g_log[i].offset == offset) {
            ++n;
        }
    }
    return n;
}

static int logged_write(int event, uint32_t offset, uint32_t value)
{
    for (size_t i = 0; i < g_log_len; ++i) {
        if (g_log[i].event == event && g_log[i].offset == offset &&
            g_log[i].value == value) {
            return 1;
        }
    }
    return 0;
}

#define REG_CAP 32
struct mock_io_ctx {
    uint32_t invalidate_offset;
    uint32_t sync_offset;
    uint32_t status_offset;
    struct {
        uint32_t offset;
        uint32_t value;
    } regs[REG_CAP];
    size_t reg_count;
    uint32_t busy_polls; /* remaining status reads that report busy */
    uint32_t status_reads;
};

static void mock_reset(struct mock_io_ctx *m)
{
    m->invalidate_offset = UINT32_MAX;
    m->sync_offset = UINT32_MAX;
    m->status_offset = UINT32_MAX;
    m->reg_count = 0;
    m->busy_polls = 0;
    m->status_reads = 0;
}

static void mock_set_reg(struct mock_io_ctx *m, uint32_t offset, uint32_t value)
{
    if (m->reg_count < REG_CAP) {
        m->regs[m->reg_count].offset = offset;
        m->regs[m->reg_count].value = value;
        ++m->reg_count;
    }
}

static uint32_t mock_read(void *ctx, uint32_t offset)
{
    struct mock_io_ctx *m = ctx;
    if (offset == m->status_offset) {
        uint32_t busy = m->busy_polls ? 1u : 0u;
        ++m->status_reads;
        if (m->busy_polls) {
            --m->busy_polls;
        }
        log_ev(EV_STATUS_READ, offset, busy);
        return busy;
    }
    for (size_t i = 0; i < m->reg_count; ++i) {
        if (m->regs[i].offset == offset) {
            log_ev(EV_OTHER, offset, m->regs[i].value);
            return m->regs[i].value;
        }
    }
    log_ev(EV_OTHER, offset, 0);
    return 0;
}

static void mock_write(void *ctx, uint32_t offset, uint32_t value)
{
    struct mock_io_ctx *m = ctx;
    if (offset == m->invalidate_offset && value == SM8150_SMMU_TLBI_VALUE) {
        log_ev(EV_INV_WRITE, offset, value);
    } else if (offset == m->sync_offset && value == SM8150_SMMU_TLBI_VALUE) {
        log_ev(EV_SYNC_WRITE, offset, value);
    } else {
        log_ev(EV_OTHER, offset, value);
    }
}

static void mock_trace(void *ctx, sm8150_smmu_event event)
{
    (void)ctx;
    log_ev(event == SM8150_SMMU_EVENT_UNMAP ? EV_UNMAP : EV_RELEASE, 0, 0);
}

/* Mock table-page pool + device runs for the real ArmSmmu4KPaged space. */
#define POOL_PAGES 32
#define POOL_BASE UINT64_C(0x50000000)
#define DEV_BASE UINT64_C(0x60000000)
#define DEV_RUN_BYTES UINT64_C(8192)
#define SPACE_START UINT64_C(0x00400000)
#define SPACE_END UINT64_C(0x00c00000)

static _Alignas(4096) uint64_t g_pool[POOL_PAGES][512];

struct mock_pool {
    int live[POOL_PAGES];
    int alloc_calls;
    int alloc_fail_budget; /* -1 unlimited; 0 refuses the next allocation */
    int release_calls;
};

static struct mock_pool g_pool_mock;

static void pool_reset(void)
{
    for (int i = 0; i < POOL_PAGES; ++i) {
        g_pool_mock.live[i] = 0;
    }
    g_pool_mock.alloc_calls = 0;
    g_pool_mock.alloc_fail_budget = -1;
    g_pool_mock.release_calls = 0;
}

static int pool_alloc(void *cookie, uint64_t *physical, volatile uint64_t **cpu)
{
    struct mock_pool *p = cookie;
    ++p->alloc_calls;
    if (p->alloc_fail_budget == 0) {
        return 1;
    }
    if (p->alloc_fail_budget > 0) {
        --p->alloc_fail_budget;
    }
    for (int i = 0; i < POOL_PAGES; ++i) {
        if (!p->live[i]) {
            p->live[i] = 1;
            *physical = POOL_BASE + (uint64_t)i * SM8150_SMMU_PAGE_BYTES;
            *cpu = g_pool[i];
            return 0;
        }
    }
    return 1;
}

static void pool_release(void *cookie, uint64_t physical, volatile uint64_t *cpu)
{
    struct mock_pool *p = cookie;
    (void)cpu;
    ++p->release_calls;
    if (physical >= POOL_BASE &&
        physical < POOL_BASE + (uint64_t)POOL_PAGES * SM8150_SMMU_PAGE_BYTES) {
        p->live[(physical - POOL_BASE) / SM8150_SMMU_PAGE_BYTES] = 0;
    }
}

static volatile uint64_t *pool_cpu(void *cookie, uint64_t physical)
{
    (void)cookie;
    if (physical < POOL_BASE ||
        physical >= POOL_BASE + (uint64_t)POOL_PAGES * SM8150_SMMU_PAGE_BYTES) {
        return NULL;
    }
    return g_pool[(physical - POOL_BASE) / SM8150_SMMU_PAGE_BYTES];
}

static int pool_publish(void *cookie, volatile uint64_t *cpu, size_t bytes)
{
    (void)cookie;
    (void)cpu;
    (void)bytes;
    return 0;
}

static int dev_run(void *cookie, uint64_t offset, uint64_t *physical, uint64_t *bytes)
{
    (void)cookie;
    if (offset >= DEV_RUN_BYTES) {
        return 1;
    }
    *physical = DEV_BASE + offset;
    *bytes = DEV_RUN_BYTES - offset;
    return 0;
}

static void zero_bytes(void *ptr, size_t bytes)
{
    unsigned char *p = ptr;
    for (size_t i = 0; i < bytes; ++i) {
        p[i] = 0;
    }
}

static int bridge_setup(struct sm8150_gpu_iova_bridge *iova_bridge,
    ArmSmmu4KPagedSpace *space, struct sm8150_gpu_iova_alloc *alloc,
    uint64_t bytes, uint64_t *out_iova)
{
    static const ArmSmmu4KPagedPages pages_hooks = {
        &g_pool_mock, pool_alloc, pool_release, pool_cpu, pool_publish, NULL,
    };
    const ArmSmmu4KPagedConfig config = {
        32u, 32u, SPACE_START, SPACE_END,
    };
    static struct sm8150_gpu_iova_region regions[8];
    static struct sm8150_gpu_iova_region used[8];
    static const ArmSmmu4KPagedRuns runs = {NULL, dev_run};
    static const ArmSmmu4KPagedAttrs attrs = {3u, 1u, 2u};
    ArmSmmu4KPagedReservation reservation = {0, 0, 0};
    ArmSmmu4KPagedPlan map_plan = {0};

    *out_iova = 0;
    zero_bytes(space, sizeof(*space));
    zero_bytes(alloc, sizeof(*alloc));
    zero_bytes(regions, sizeof(regions));
    zero_bytes(used, sizeof(used));
    if (ArmSmmu4KPagedInit(space, &config, &pages_hooks) != ArmSmmu4KSuccess) {
        return 0;
    }
    if (sm8150_gpu_iova_init(alloc, SPACE_START, SPACE_END, SM8150_SMMU_PAGE_BYTES,
            (struct sm8150_gpu_iova_region *)regions, 8,
            (struct sm8150_gpu_iova_region *)used, 8) != ArmSmmu4KSuccess) {
        return 0;
    }
    if (sm8150_gpu_iova_bridge_init(iova_bridge, space, alloc) != ArmSmmu4KSuccess) {
        return 0;
    }
    if (sm8150_gpu_iova_map(iova_bridge, bytes, &runs, &attrs, &reservation,
            out_iova, &map_plan) != ArmSmmu4KSuccess) {
        return 0;
    }
    return 1;
}

static void test_register_offsets(void)
{
    EXPECT_NAMED("cb_register_offsets", SM8150_SMMU_CB_SCTLR == 0x0u &&
        SM8150_SMMU_CB_TCR2 == 0x10u && SM8150_SMMU_CB_TTBR0 == 0x20u &&
        SM8150_SMMU_CB_TTBR0_HI == 0x24u && SM8150_SMMU_CB_TTBR1 == 0x28u &&
        SM8150_SMMU_CB_TTBR1_HI == 0x2cu && SM8150_SMMU_CB_TCR == 0x30u &&
        SM8150_SMMU_CB_CONTEXTIDR == 0x34u && SM8150_SMMU_CB_MAIR0 == 0x38u &&
        SM8150_SMMU_CB_MAIR1 == 0x3cu && SM8150_SMMU_CB_FSR == 0x58u &&
        SM8150_SMMU_CB_FAR == 0x60u && SM8150_SMMU_CB_FSYNR0 == 0x68u);
    EXPECT_NAMED("cb_sync_offsets", SM8150_SMMU_CB_TLBIALL == 0x618u &&
        SM8150_SMMU_CB_TLBSYNC == 0x7f0u &&
        SM8150_SMMU_CB_TLBSTATUS == 0x7f4u);
    EXPECT_NAMED("global_sync_offsets", SM8150_SMMU_GLB_TLBIALL == 0x68u &&
        SM8150_SMMU_GLB_TLBSYNC == 0x70u &&
        SM8150_SMMU_GLB_TLBSTATUS == 0x74u);
    EXPECT_NAMED("stream_register_offsets",
        SM8150_SMMU_SMR_OFFSET(0) == 0x800u &&
        SM8150_SMMU_S2CR_OFFSET(0) == 0xc00u &&
        SM8150_SMMU_CBAR_OFFSET(0) == 0x1000u &&
        SM8150_SMMU_CBAR_OFFSET(7) == 0x101cu);
    EXPECT_NAMED("smmu_status_ok_is_zero", SM8150_SMMU_OK == 0);
}

static void test_cb_base_offset(void)
{
    uint32_t base = 0;
    EXPECT_NAMED("cb_base_first_bank",
        sm8150_smmu_cb_base_offset(2u, 0u, &base) && base == 8192u);
    EXPECT_NAMED("cb_base_later_bank",
        sm8150_smmu_cb_base_offset(16u, 3u, &base) &&
        base == 19u * SM8150_SMMU_PAGE_BYTES);
    EXPECT_NAMED("cb_base_null_out_rejected",
        !sm8150_smmu_cb_base_offset(1u, 0u, NULL));
    EXPECT_NAMED("cb_base_index_overflow_rejected",
        !sm8150_smmu_cb_base_offset(UINT32_MAX, 1u, &base));
    EXPECT_NAMED("cb_base_scale_overflow_rejected",
        !sm8150_smmu_cb_base_offset(UINT32_MAX / 4096u + 1u, 0u, &base));
}

static void test_as_id_in_use(void)
{
    struct mock_io_ctx m;
    struct sm8150_smmu_io io = {&m, mock_read, mock_write};
    bool in_use = true;
    const uint32_t pages = 2u;
    const uint32_t banks = 3u;
    const uint32_t skip = 1u;
    /* cb_base(bank b) = (pages + b) * 4096. */
    const uint32_t cb0 = (pages + 0u) * SM8150_SMMU_PAGE_BYTES;
    const uint32_t cb1 = (pages + 1u) * SM8150_SMMU_PAGE_BYTES;
    const uint32_t cb2 = (pages + 2u) * SM8150_SMMU_PAGE_BYTES;

    mock_reset(&m);
    /* bank0 is inactive (SCTLR.M=0) and precedes the conflicting bank2, so a
     * correct scan reaches bank2 without ever reading bank0's TTBR words. */
    mock_set_reg(&m, cb0 + SM8150_SMMU_CB_SCTLR, 0u); /* inactive */
    mock_set_reg(&m, cb2 + SM8150_SMMU_CB_SCTLR, 1u);
    mock_set_reg(&m, SM8150_SMMU_CBAR_OFFSET(2), UINT32_C(0x1f300));
    mock_set_reg(&m, cb2 + SM8150_SMMU_CB_TTBR0_HI, 9u << 16);
    mock_set_reg(&m, cb2 + SM8150_SMMU_CB_TTBR1_HI, 7u << 16);
    log_reset();
    EXPECT_NAMED("asid_conflict_found",
        sm8150_smmu_as_id_in_use(&io, pages, banks, skip, 7u, &in_use) ==
            SM8150_SMMU_OK && in_use);
    /* bank0 was skipped (SCTLR.M=0): its TTBR words were never read. */
    EXPECT_NAMED("asid_scan_skips_inactive_bank_ttbr",
        count_reads_at(cb0 + SM8150_SMMU_CB_TTBR0_HI) == 0 &&
        count_reads_at(cb0 + SM8150_SMMU_CB_TTBR1_HI) == 0);
    /* skip_bank itself was never probed either. */
    EXPECT_NAMED("asid_scan_skips_skip_bank_ttbr",
        count_reads_at(cb1 + SM8150_SMMU_CB_TTBR0_HI) == 0);

    mock_reset(&m);
    mock_set_reg(&m, cb0 + SM8150_SMMU_CB_SCTLR, 1u);
    mock_set_reg(&m, SM8150_SMMU_CBAR_OFFSET(0), UINT32_C(0x1f300));
    mock_set_reg(&m, cb0 + SM8150_SMMU_CB_TTBR0_HI, 9u << 16);
    mock_set_reg(&m, cb0 + SM8150_SMMU_CB_TTBR1_HI,
        (SM8150_SMMU_ASID_MAX & UINT32_C(0x1234)) << 16);
    log_reset();
    in_use = true;
    EXPECT_NAMED("asid_zero_not_matched",
        sm8150_smmu_as_id_in_use(&io, pages, banks, skip, 0u, &in_use) ==
            SM8150_SMMU_OK && !in_use);
    EXPECT_NAMED("asid_max_matched",
        sm8150_smmu_as_id_in_use(&io, pages, banks, skip,
            SM8150_SMMU_ASID_MAX & UINT32_C(0x1234), &in_use) == SM8150_SMMU_OK &&
        in_use);

    /* Argument rejections. */
    in_use = false;
    EXPECT_NAMED("asid_scan_rejects_null_io",
        sm8150_smmu_as_id_in_use(NULL, pages, banks, skip, 1u, &in_use) ==
            SM8150_SMMU_ERR_ARGUMENT);
    EXPECT_NAMED("asid_scan_rejects_zero_banks",
        sm8150_smmu_as_id_in_use(&io, pages, 0u, skip, 1u, &in_use) ==
            SM8150_SMMU_ERR_ARGUMENT);
    EXPECT_NAMED("asid_scan_rejects_oversized_banks",
        sm8150_smmu_as_id_in_use(&io, pages, SM8150_SMMU_BANKS_MAX + 1u, skip, 1u,
            &in_use) == SM8150_SMMU_ERR_ARGUMENT);
    EXPECT_NAMED("asid_scan_rejects_bad_skip_bank",
        sm8150_smmu_as_id_in_use(&io, pages, banks, banks, 1u, &in_use) ==
            SM8150_SMMU_ERR_ARGUMENT);
    EXPECT_NAMED("asid_scan_rejects_asid_overflow",
        sm8150_smmu_as_id_in_use(&io, pages, banks, skip,
            SM8150_SMMU_ASID_MAX + 1u, &in_use) == SM8150_SMMU_ERR_ARGUMENT);
    EXPECT_NAMED("asid_scan_rejects_zero_pages",
        sm8150_smmu_as_id_in_use(&io, 0u, banks, skip, 1u, &in_use) ==
            SM8150_SMMU_ERR_ARGUMENT);

    /* Claim wrapper: conflict -> ASID_CONFLICT, free -> OK. */
    mock_reset(&m);
    mock_set_reg(&m, cb0 + SM8150_SMMU_CB_SCTLR, 1u);
    mock_set_reg(&m, SM8150_SMMU_CBAR_OFFSET(0), UINT32_C(0x1f300));
    mock_set_reg(&m, cb0 + SM8150_SMMU_CB_TTBR0_HI, 42u << 16);
    EXPECT_NAMED("claim_conflict_is_error",
        sm8150_smmu_context_bank_claim_asid(&io, pages, banks, skip, 42u) ==
            SM8150_SMMU_ERR_ASID_CONFLICT);
    EXPECT_NAMED("claim_free_asid_ok",
        sm8150_smmu_context_bank_claim_asid(&io, pages, banks, skip, 43u) ==
            SM8150_SMMU_OK);
}

static void test_tlbi_sync(void)
{
    struct mock_io_ctx m;
    struct sm8150_smmu_io io = {&m, mock_read, mock_write};
    const uint32_t inv = 0x618u;
    const uint32_t sync = 0x7f0u;
    const uint32_t status = 0x7f4u;
    sm8150_smmu_status status_rc;

    mock_reset(&m);
    m.invalidate_offset = inv;
    m.sync_offset = sync;
    m.status_offset = status;
    m.busy_polls = 3u;
    log_reset();
    status_rc = sm8150_smmu_tlbi_sync(&io, inv, sync, status, 8u);
    EXPECT_NAMED("tlbi_sync_clears_after_busy",
        status_rc == SM8150_SMMU_OK && m.status_reads == 4u);
    EXPECT_NAMED("tlbi_sync_writes_invalidate_before_sync",
        g_log_len >= 3 && g_log[0].event == EV_INV_WRITE &&
        g_log[0].offset == inv && g_log[0].value == SM8150_SMMU_TLBI_VALUE &&
        g_log[1].event == EV_SYNC_WRITE && g_log[1].offset == sync &&
        g_log[1].value == SM8150_SMMU_TLBI_VALUE &&
        g_log[2].event == EV_STATUS_READ && g_log[2].offset == status);

    mock_reset(&m);
    m.invalidate_offset = inv;
    m.sync_offset = sync;
    m.status_offset = status;
    m.busy_polls = UINT32_MAX;
    log_reset();
    status_rc = sm8150_smmu_tlbi_sync(&io, inv, sync, status, 5u);
    EXPECT_NAMED("tlbi_sync_timeout_at_budget",
        status_rc == SM8150_SMMU_ERR_TIMEOUT && m.status_reads == 5u);
    EXPECT_NAMED("tlbi_sync_timeout_writes_first",
        first_index_of(EV_INV_WRITE) == 0 && first_index_of(EV_SYNC_WRITE) == 1);

    EXPECT_NAMED("tlbi_sync_rejects_zero_budget",
        sm8150_smmu_tlbi_sync(&io, inv, sync, status, 0u) ==
            SM8150_SMMU_ERR_ARGUMENT);
    EXPECT_NAMED("tlbi_sync_rejects_null_io",
        sm8150_smmu_tlbi_sync(NULL, inv, sync, status, 8u) ==
            SM8150_SMMU_ERR_ARGUMENT);

    /* Deterministic sweep of the poll budget 1..50. */
    for (uint32_t budget = 1u; budget <= 50u; ++budget) {
        mock_reset(&m);
        m.invalidate_offset = inv;
        m.sync_offset = sync;
        m.status_offset = status;
        m.busy_polls = budget - 1u; /* clears exactly on the last allowed poll */
        if (sm8150_smmu_tlbi_sync(&io, inv, sync, status, budget) !=
                SM8150_SMMU_OK ||
            m.status_reads != budget) {
            ++g_failures;
            fprintf(stderr, "FAIL tlbi_sync_budget_sweep_clear (%u)\n", budget);
        }
        ++g_checks;
        mock_reset(&m);
        m.invalidate_offset = inv;
        m.sync_offset = sync;
        m.status_offset = status;
        m.busy_polls = UINT32_MAX; /* never clears */
        if (sm8150_smmu_tlbi_sync(&io, inv, sync, status, budget) !=
                SM8150_SMMU_ERR_TIMEOUT ||
            m.status_reads != budget) {
            ++g_failures;
            fprintf(stderr, "FAIL tlbi_sync_budget_sweep_timeout (%u)\n", budget);
        }
        ++g_checks;
    }
}

static void test_context_bank_ops(void)
{
    struct mock_io_ctx m;
    struct sm8150_smmu_io io = {&m, mock_read, mock_write};
    const uint32_t cb = 0x10000u;

    mock_reset(&m);
    m.invalidate_offset = cb + SM8150_SMMU_CB_TLBIALL;
    m.sync_offset = cb + SM8150_SMMU_CB_TLBSYNC;
    m.status_offset = cb + SM8150_SMMU_CB_TLBSTATUS;
    log_reset();
    EXPECT_NAMED("cb_invalidate_uses_bank_window",
        sm8150_smmu_context_bank_invalidate(&io, cb, 4u) == SM8150_SMMU_OK &&
        logged_write(EV_INV_WRITE, cb + SM8150_SMMU_CB_TLBIALL,
            SM8150_SMMU_TLBI_VALUE) &&
        logged_write(EV_SYNC_WRITE, cb + SM8150_SMMU_CB_TLBSYNC,
            SM8150_SMMU_TLBI_VALUE));
    EXPECT_NAMED("cb_invalidate_rejects_unaligned_base",
        sm8150_smmu_context_bank_invalidate(&io, cb + 4u, 4u) ==
            SM8150_SMMU_ERR_ARGUMENT);
    EXPECT_NAMED("cb_invalidate_rejects_zero_base",
        sm8150_smmu_context_bank_invalidate(&io, 0u, 4u) ==
            SM8150_SMMU_ERR_ARGUMENT);

    /* configure_ttbr: argument rejections touch no register. */
    mock_reset(&m);
    m.invalidate_offset = cb + SM8150_SMMU_CB_TLBIALL;
    m.sync_offset = cb + SM8150_SMMU_CB_TLBSYNC;
    m.status_offset = cb + SM8150_SMMU_CB_TLBSTATUS;
    log_reset();
    EXPECT_NAMED("ttbr_unaligned_rejected",
        sm8150_smmu_context_bank_configure_ttbr(&io, cb,
            UINT64_C(0x123456789abc), 1u, 4u) == SM8150_SMMU_ERR_ARGUMENT);
    EXPECT_NAMED("ttbr_asid_overflow_rejected",
        sm8150_smmu_context_bank_configure_ttbr(&io, cb,
            UINT64_C(0x123456789000), SM8150_SMMU_ASID_MAX + 1u, 4u) ==
            SM8150_SMMU_ERR_ARGUMENT);
    EXPECT_NAMED("ttbr_rejects_touch_no_register", g_log_len == 0);

    /* configure_ttbr: exact low/high words then a bank TLBI + sync. */
    mock_reset(&m);
    m.invalidate_offset = cb + SM8150_SMMU_CB_TLBIALL;
    m.sync_offset = cb + SM8150_SMMU_CB_TLBSYNC;
    m.status_offset = cb + SM8150_SMMU_CB_TLBSTATUS;
    m.busy_polls = 1u;
    log_reset();
    EXPECT_NAMED("ttbr_write_words_then_sync",
        sm8150_smmu_context_bank_configure_ttbr(&io, cb,
            UINT64_C(0x123456789000), 0x2au, 8u) == SM8150_SMMU_OK &&
        logged_write(EV_OTHER, cb + SM8150_SMMU_CB_TTBR0,
            UINT32_C(0x56789000)) &&
        logged_write(EV_OTHER, cb + SM8150_SMMU_CB_TTBR0_HI,
            UINT32_C(0x002a1234)) &&
        logged_write(EV_INV_WRITE, cb + SM8150_SMMU_CB_TLBIALL,
            SM8150_SMMU_TLBI_VALUE) &&
        logged_write(EV_SYNC_WRITE, cb + SM8150_SMMU_CB_TLBSYNC,
            SM8150_SMMU_TLBI_VALUE) &&
        m.status_reads == 2u);

    mock_reset(&m);
    m.invalidate_offset = cb + SM8150_SMMU_CB_TLBIALL;
    m.sync_offset = cb + SM8150_SMMU_CB_TLBSYNC;
    m.status_offset = cb + SM8150_SMMU_CB_TLBSTATUS;
    m.busy_polls = UINT32_MAX;
    log_reset();
    EXPECT_NAMED("ttbr_sync_timeout_propagates",
        sm8150_smmu_context_bank_configure_ttbr(&io, cb,
            UINT64_C(0x123456789000), 0x2au, 6u) == SM8150_SMMU_ERR_TIMEOUT);
}

static void test_bridge_ordering(void)
{
    struct mock_io_ctx m;
    struct sm8150_gpu_iova_bridge iova_bridge = {NULL, NULL};
    ArmSmmu4KPagedSpace space;
    struct sm8150_gpu_iova_alloc alloc;
    struct sm8150_smmu_bridge bridge = {&iova_bridge, {&m, mock_read, mock_write},
        mock_trace, NULL};
    uint64_t retired[8];
    ArmSmmu4KPagedPlan plan;
    uint64_t iova = 0;
    const uint32_t cb = 0x10000u;
    int release_calls_before;
    size_t release_events_before;
    sm8150_smmu_status rc;
    int unmap_at;
    int inv_at;
    int sync_at;
    int status_at;
    int release_at;

    pool_reset();
    EXPECT_NAMED("bridge_setup_map_ok",
        bridge_setup(&iova_bridge, &space, &alloc, SM8150_SMMU_PAGE_BYTES, &iova));

    /* Context-bank mode, sync succeeds: exact UNMAP < INV < SYNC < STATUS <
     * RELEASE order. */
    mock_reset(&m);
    m.invalidate_offset = cb + SM8150_SMMU_CB_TLBIALL;
    m.sync_offset = cb + SM8150_SMMU_CB_TLBSYNC;
    m.status_offset = cb + SM8150_SMMU_CB_TLBSTATUS;
    m.busy_polls = 2u;
    mock_set_reg(&m, cb + SM8150_SMMU_CB_SCTLR, 1u); /* bank enabled */
    log_reset();
    release_calls_before = g_pool_mock.release_calls;
    rc = sm8150_smmu_bridge_unmap_and_release(&bridge, cb,
        SM8150_SMMU_BRIDGE_SYNC_CONTEXT_BANK, 16u, iova,
        SM8150_SMMU_PAGE_BYTES, NULL, retired, 8, &plan);
    EXPECT_NAMED("bridge_context_sync_ok", rc == SM8150_SMMU_OK);
    EXPECT_NAMED("bridge_released_retired_pages",
        plan.retired >= 1 &&
        g_pool_mock.release_calls == release_calls_before + (int)plan.retired);
    unmap_at = first_index_of(EV_UNMAP);
    inv_at = first_index_of(EV_INV_WRITE);
    sync_at = first_index_of(EV_SYNC_WRITE);
    status_at = first_index_of(EV_STATUS_READ);
    release_at = first_index_of(EV_RELEASE);
    EXPECT_NAMED("bridge_event_sequence",
        unmap_at >= 0 && inv_at >= 0 && sync_at >= 0 && status_at >= 0 &&
        release_at >= 0 && unmap_at < inv_at && inv_at < sync_at &&
        sync_at < status_at && status_at < release_at);
    EXPECT_NAMED("bridge_context_offsets_used",
        g_log[inv_at].offset == cb + SM8150_SMMU_CB_TLBIALL &&
        g_log[sync_at].offset == cb + SM8150_SMMU_CB_TLBSYNC &&
        g_log[status_at].offset == cb + SM8150_SMMU_CB_TLBSTATUS);

    /* Context-bank mode, sync times out: ERR_TIMEOUT, no Release event, the
     * retired table pages stay pending in the space. */
    EXPECT_NAMED("bridge_setup_second_map_ok",
        bridge_setup(&iova_bridge, &space, &alloc, SM8150_SMMU_PAGE_BYTES,
            &iova));
    mock_reset(&m);
    m.invalidate_offset = cb + SM8150_SMMU_CB_TLBIALL;
    m.sync_offset = cb + SM8150_SMMU_CB_TLBSYNC;
    m.status_offset = cb + SM8150_SMMU_CB_TLBSTATUS;
    m.busy_polls = UINT32_MAX;
    mock_set_reg(&m, cb + SM8150_SMMU_CB_SCTLR, 1u);
    log_reset();
    release_calls_before = g_pool_mock.release_calls;
    release_events_before = count_events(EV_RELEASE);
    rc = sm8150_smmu_bridge_unmap_and_release(&bridge, cb,
        SM8150_SMMU_BRIDGE_SYNC_CONTEXT_BANK, 6u, iova,
        SM8150_SMMU_PAGE_BYTES, NULL, retired, 8, &plan);
    EXPECT_NAMED("bridge_timeout_reported", rc == SM8150_SMMU_ERR_TIMEOUT);
    EXPECT_NAMED("bridge_release_skipped_on_timeout",
        count_events(EV_RELEASE) == release_events_before &&
        g_pool_mock.release_calls == release_calls_before &&
        space.counters.retired_pending == plan.retired);
    EXPECT_NAMED("bridge_timeout_poll_budget",
        m.status_reads == 6u && first_index_of(EV_UNMAP) >= 0);

    /* Global mode: 0x68/0x70/0x74 window, no bank-active probe. */
    EXPECT_NAMED("bridge_setup_third_map_ok",
        bridge_setup(&iova_bridge, &space, &alloc, SM8150_SMMU_PAGE_BYTES,
            &iova));
    mock_reset(&m);
    m.invalidate_offset = SM8150_SMMU_GLB_TLBIALL;
    m.sync_offset = SM8150_SMMU_GLB_TLBSYNC;
    m.status_offset = SM8150_SMMU_GLB_TLBSTATUS;
    log_reset();
    rc = sm8150_smmu_bridge_unmap_and_release(&bridge, 0,
        SM8150_SMMU_BRIDGE_SYNC_GLOBAL, 8u, iova, SM8150_SMMU_PAGE_BYTES, NULL,
        retired, 8, &plan);
    EXPECT_NAMED("bridge_global_sync_ok", rc == SM8150_SMMU_OK);
    EXPECT_NAMED("bridge_global_offsets_used",
        logged_write(EV_INV_WRITE, SM8150_SMMU_GLB_TLBIALL,
            SM8150_SMMU_TLBI_VALUE) &&
        logged_write(EV_SYNC_WRITE, SM8150_SMMU_GLB_TLBSYNC,
            SM8150_SMMU_TLBI_VALUE) &&
        first_index_of(EV_STATUS_READ) >= 0 &&
        first_index_of(EV_RELEASE) > first_index_of(EV_STATUS_READ));
    EXPECT_NAMED("bridge_global_no_bank_probe",
        count_reads_at(cb + SM8150_SMMU_CB_SCTLR) == 0);

    /* Disabled bank: refused before any TLBI write. */
    EXPECT_NAMED("bridge_setup_fourth_map_ok",
        bridge_setup(&iova_bridge, &space, &alloc, SM8150_SMMU_PAGE_BYTES,
            &iova));
    mock_reset(&m);
    m.invalidate_offset = cb + SM8150_SMMU_CB_TLBIALL;
    m.sync_offset = cb + SM8150_SMMU_CB_TLBSYNC;
    m.status_offset = cb + SM8150_SMMU_CB_TLBSTATUS;
    mock_set_reg(&m, cb + SM8150_SMMU_CB_SCTLR, 0u); /* bank disabled */
    log_reset();
    rc = sm8150_smmu_bridge_unmap_and_release(&bridge, cb,
        SM8150_SMMU_BRIDGE_SYNC_CONTEXT_BANK, 8u, iova,
        SM8150_SMMU_PAGE_BYTES, NULL, retired, 8, &plan);
    EXPECT_NAMED("bridge_disabled_bank_refused",
        rc == SM8150_SMMU_ERR_BANK_DISABLED);
    EXPECT_NAMED("bridge_disabled_bank_no_tlb_write",
        count_events(EV_INV_WRITE) == 0 && count_events(EV_SYNC_WRITE) == 0 &&
        count_events(EV_RELEASE) == 0);

    /* Argument rejections. */
    EXPECT_NAMED("bridge_rejects_null_bridge",
        sm8150_smmu_bridge_unmap_and_release(NULL, cb,
            SM8150_SMMU_BRIDGE_SYNC_CONTEXT_BANK, 8u, iova,
            SM8150_SMMU_PAGE_BYTES, NULL, retired, 8, &plan) ==
            SM8150_SMMU_ERR_ARGUMENT);
    EXPECT_NAMED("bridge_rejects_zero_budget",
        sm8150_smmu_bridge_unmap_and_release(&bridge, cb,
            SM8150_SMMU_BRIDGE_SYNC_CONTEXT_BANK, 0u, iova,
            SM8150_SMMU_PAGE_BYTES, NULL, retired, 8, &plan) ==
            SM8150_SMMU_ERR_ARGUMENT);
    EXPECT_NAMED("bridge_rejects_unknown_mode",
        sm8150_smmu_bridge_unmap_and_release(&bridge, cb,
            (sm8150_smmu_bridge_sync)99, 8u, iova, SM8150_SMMU_PAGE_BYTES,
            NULL, retired, 8, &plan) == SM8150_SMMU_ERR_ARGUMENT);

    /* Unmap failure (range outside any mapping) -> ERR_UNMAP, no TLBI. */
    mock_reset(&m);
    m.invalidate_offset = cb + SM8150_SMMU_CB_TLBIALL;
    m.sync_offset = cb + SM8150_SMMU_CB_TLBSYNC;
    m.status_offset = cb + SM8150_SMMU_CB_TLBSTATUS;
    mock_set_reg(&m, cb + SM8150_SMMU_CB_SCTLR, 1u);
    log_reset();
    rc = sm8150_smmu_bridge_unmap_and_release(&bridge, cb,
        SM8150_SMMU_BRIDGE_SYNC_CONTEXT_BANK, 8u, iova + SM8150_SMMU_PAGE_BYTES,
        SM8150_SMMU_PAGE_BYTES, NULL, retired, 8, &plan);
    EXPECT_NAMED("bridge_unmap_failure_reported", rc == SM8150_SMMU_ERR_UNMAP);
    EXPECT_NAMED("bridge_unmap_failure_no_tlb_write",
        count_events(EV_INV_WRITE) == 0 && count_events(EV_SYNC_WRITE) == 0);
}

int main(void)
{
    test_register_offsets();
    test_cb_base_offset();
    test_as_id_in_use();
    test_tlbi_sync();
    test_context_bank_ops();
    test_bridge_ordering();
    if (g_failures == 0) {
        printf("sm8150_smmu_backend: ok (%d checks)\n", g_checks);
        return 0;
    }
    fprintf(stderr, "sm8150_smmu_backend: %d failures (%d checks)\n", g_failures,
        g_checks);
    return 1;
}
