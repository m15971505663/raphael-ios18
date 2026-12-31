/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host contract tests for the vendored MIT ArmSmmu4KPaged core
 * (drivers/soc/sm8150/gpu-core/src/arm_smmu4k/ArmSmmu4KPaged.c).
 *
 * The tests inject a fixed mock page pool through ArmSmmu4KPagedPages:
 * allocate/release/cpu/publish/owns.  Named checks map to source mutations
 * in tests/test_gpu_smmu4k_import.py:
 *   leaf_execute_clears_pxn_uxn: PXN/UXN encoding for non-execute leaves;
 *   leaf_writeback_sets_attr_index_1: AttrIndx bit for write-back leaves;
 *   map_rejects_unaligned_run_physical: physical run alignment validation;
 *   reserve_failure_rolls_back_allocated_pages: reserve rollback release;
 *   unmap_rejects_attribute_mismatch: unmap expected-attribute validation;
 *   tlb_plan_pages_at_exact_limit_512: TLBIVAL page-plan threshold boundary.
 */
#include "ArmSmmu4KPaged.h"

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

#define PAGE_BYTES UINT64_C(4096)
#define POOL_PAGES 256
#define POOL_BASE UINT64_C(0x10000000)
#define PA_MASK UINT64_C(0x0000fffffffff000)

static _Alignas(4096) uint64_t g_pool[POOL_PAGES][512];

typedef struct {
    int live[POOL_PAGES];
    int live_count;
    int alloc_calls;
    int alloc_failures;
    int alloc_budget; /* -1 unlimited; 0 fails the next allocation */
    int release_calls;
    int release_bad;
    int cpu_calls;
    int publish_calls;
    int publish_failures;
    int publish_budget; /* -1 unlimited; 0 fails the next publish */
    int publish_bad;
    int owns_calls;
} MockPool;

static MockPool g_mock;

static void mock_reset(void)
{
    int i;

    for (i = 0; i < POOL_PAGES; i++) {
        g_mock.live[i] = 0;
    }
    g_mock.live_count = 0;
    g_mock.alloc_calls = 0;
    g_mock.alloc_failures = 0;
    g_mock.alloc_budget = -1;
    g_mock.release_calls = 0;
    g_mock.release_bad = 0;
    g_mock.cpu_calls = 0;
    g_mock.publish_calls = 0;
    g_mock.publish_failures = 0;
    g_mock.publish_budget = -1;
    g_mock.publish_bad = 0;
    g_mock.owns_calls = 0;
}

static int mock_allocate(void *cookie, uint64_t *physical, volatile uint64_t **cpu)
{
    MockPool *m = (MockPool *)cookie;
    int i;
    int j;

    m->alloc_calls++;
    if (m->alloc_budget == 0) {
        m->alloc_failures++;
        return 1;
    }
    if (m->alloc_budget > 0) {
        m->alloc_budget--;
    }
    for (i = 0; i < POOL_PAGES; i++) {
        if (!m->live[i]) {
            break;
        }
    }
    if (i == POOL_PAGES) {
        m->alloc_failures++;
        return 1;
    }
    m->live[i] = 1;
    m->live_count++;
    for (j = 0; j < 512; j++) {
        g_pool[i][j] = UINT64_C(0xA5A5A5A5A5A5A5A5);
    }
    *physical = POOL_BASE + (uint64_t)i * PAGE_BYTES;
    *cpu = g_pool[i];
    return 0;
}

static void mock_release(void *cookie, uint64_t physical, volatile uint64_t *cpu)
{
    MockPool *m = (MockPool *)cookie;
    uint64_t index;

    m->release_calls++;
    if (physical < POOL_BASE || (physical & (PAGE_BYTES - 1u)) != 0) {
        m->release_bad++;
        return;
    }
    index = (physical - POOL_BASE) / PAGE_BYTES;
    if (index >= POOL_PAGES || !m->live[index] ||
        cpu != (volatile uint64_t *)g_pool[index]) {
        m->release_bad++;
        return;
    }
    m->live[index] = 0;
    m->live_count--;
}

static volatile uint64_t *mock_cpu(void *cookie, uint64_t physical)
{
    MockPool *m = (MockPool *)cookie;
    uint64_t index;

    m->cpu_calls++;
    if (physical < POOL_BASE || (physical & (PAGE_BYTES - 1u)) != 0) {
        return NULL;
    }
    index = (physical - POOL_BASE) / PAGE_BYTES;
    if (index >= POOL_PAGES || !m->live[index]) {
        return NULL;
    }
    return g_pool[index];
}

static int mock_publish(void *cookie, volatile uint64_t *cpu, size_t bytes)
{
    MockPool *m = (MockPool *)cookie;
    int valid = 0;
    int i;

    m->publish_calls++;
    if (bytes != PAGE_BYTES) {
        m->publish_bad++;
    }
    for (i = 0; i < POOL_PAGES; i++) {
        if ((const volatile void *)g_pool[i] == (const volatile void *)cpu &&
            m->live[i]) {
            valid = 1;
            break;
        }
    }
    if (!valid) {
        m->publish_bad++;
    }
    if (m->publish_budget == 0) {
        m->publish_failures++;
        return 1;
    }
    if (m->publish_budget > 0) {
        m->publish_budget--;
    }
    return 0;
}

static int mock_owns(void *cookie, uint64_t physical, uint64_t bytes)
{
    MockPool *m = (MockPool *)cookie;
    uint64_t end;
    int i;

    m->owns_calls++;
    if (bytes == 0 || physical > UINT64_MAX - bytes) {
        return 1;
    }
    end = physical + bytes;
    for (i = 0; i < POOL_PAGES; i++) {
        uint64_t page_start;
        if (!m->live[i]) {
            continue;
        }
        page_start = POOL_BASE + (uint64_t)i * PAGE_BYTES;
        if (physical < page_start + PAGE_BYTES && page_start < end) {
            return 1;
        }
    }
    return 0;
}

static ArmSmmu4KPagedPages pages_iface(void)
{
    ArmSmmu4KPagedPages pages;

    pages.cookie = &g_mock;
    pages.allocate = mock_allocate;
    pages.release = mock_release;
    pages.cpu = mock_cpu;
    pages.publish = mock_publish;
    pages.owns = mock_owns;
    return pages;
}

typedef struct {
    uint64_t base;
    uint64_t length;
    uint64_t bad_offset; /* UINT64_MAX when the run is always well formed */
    int calls;
} RunCtx;

static int mock_run(void *cookie, uint64_t offset, uint64_t *physical, uint64_t *bytes)
{
    RunCtx *run = (RunCtx *)cookie;

    run->calls++;
    if (offset >= run->length) {
        return 1;
    }
    *physical = run->base + offset;
    *bytes = run->length - offset;
    if (run->bad_offset != UINT64_MAX) {
        if (offset == run->bad_offset) {
            *physical = run->base + offset + 1;
            return 0;
        }
        if (offset < run->bad_offset && run->bad_offset < offset + *bytes) {
            *bytes = run->bad_offset - offset;
        }
    }
    return 0;
}

static ArmSmmu4KPagedAttrs make_attrs(unsigned permissions, unsigned writeback,
                                      unsigned shareability)
{
    ArmSmmu4KPagedAttrs attrs;

    attrs.permissions = permissions;
    attrs.writeback = writeback;
    attrs.shareability = shareability;
    return attrs;
}

static ArmSmmu4KStatus init_space_bits(ArmSmmu4KPagedSpace *space, unsigned input_bits,
                                       unsigned output_bits, uint64_t start, uint64_t end)
{
    ArmSmmu4KPagedConfig config;
    ArmSmmu4KPagedPages pages = pages_iface();

    config.input_bits = input_bits;
    config.output_bits = output_bits;
    config.iova_start = start;
    config.iova_end = end;
    return ArmSmmu4KPagedInit(space, &config, &pages);
}

static ArmSmmu4KStatus map_range(ArmSmmu4KPagedSpace *space, ArmSmmu4KPagedReservation *reservation,
                                 uint64_t iova, uint64_t bytes, uint64_t physical,
                                 const ArmSmmu4KPagedAttrs *attrs, ArmSmmu4KPagedPlan *plan)
{
    RunCtx run;
    ArmSmmu4KPagedRuns runs;

    run.base = physical;
    run.length = bytes;
    run.bad_offset = UINT64_MAX;
    run.calls = 0;
    runs.cookie = &run;
    runs.run = mock_run;
    return ArmSmmu4KPagedMap(space, reservation, iova, bytes, &runs, attrs, plan);
}

static void test_init_validation(void)
{
    ArmSmmu4KPagedAttrs rw = make_attrs(ArmSmmu4KRead | ArmSmmu4KWrite, 1, 3);

    {
        ArmSmmu4KPagedSpace space = {0};
        mock_reset();
        EXPECT_NAMED("init_rejects_invalid_input_bits",
                     init_space_bits(&space, 31, 32, 0, 0) == ArmSmmu4KArgument &&
                         init_space_bits(&space, 49, 32, 0, 0) == ArmSmmu4KArgument &&
                         !space.prepared && space.root == NULL &&
                         space.config.input_bits == 0 && space.pages.allocate == NULL &&
                         g_mock.live_count == 0 && g_mock.alloc_calls == 0);
        EXPECT_NAMED("init_rejects_invalid_output_bits",
                     init_space_bits(&space, 39, 33, 0, 0) == ArmSmmu4KArgument &&
                         init_space_bits(&space, 39, 46, 0, 0) == ArmSmmu4KArgument &&
                         init_space_bits(&space, 39, 0, 0, 0) == ArmSmmu4KArgument &&
                         !space.prepared && g_mock.live_count == 0);
    }
    {
        ArmSmmu4KPagedSpace space = {0};
        ArmSmmu4KPagedConfig config;
        ArmSmmu4KPagedPages pages;
        config.input_bits = 39;
        config.output_bits = 32;
        config.iova_start = 0;
        config.iova_end = 0;
        pages = pages_iface();
        mock_reset();
        pages.allocate = NULL;
        EXPECT_NAMED("init_rejects_missing_hooks",
                     ArmSmmu4KPagedInit(&space, &config, &pages) == ArmSmmu4KArgument &&
                         (pages = pages_iface(), pages.release = NULL,
                          ArmSmmu4KPagedInit(&space, &config, &pages) == ArmSmmu4KArgument) &&
                         (pages = pages_iface(), pages.cpu = NULL,
                          ArmSmmu4KPagedInit(&space, &config, &pages) == ArmSmmu4KArgument) &&
                         (pages = pages_iface(), pages.publish = NULL,
                          ArmSmmu4KPagedInit(&space, &config, &pages) == ArmSmmu4KArgument) &&
                         !space.prepared && g_mock.live_count == 0);
        pages = pages_iface();
        pages.owns = NULL;
        EXPECT_NAMED("init_optional_owns_hook_accepted_and_null_args_rejected",
                     ArmSmmu4KPagedInit(NULL, &config, &pages) == ArmSmmu4KArgument &&
                         ArmSmmu4KPagedInit(&space, NULL, &pages) == ArmSmmu4KArgument &&
                         ArmSmmu4KPagedInit(&space, &config, NULL) == ArmSmmu4KArgument &&
                         ArmSmmu4KPagedInit(&space, &config, &pages) == ArmSmmu4KSuccess &&
                         space.prepared == 1 && g_mock.live_count == 1);
        (void)ArmSmmu4KPagedTeardown(&space);
    }
    {
        ArmSmmu4KPagedSpace space = {0};
        mock_reset();
        EXPECT_NAMED("init_rejects_bad_iova_range",
                     init_space_bits(&space, 39, 32, 1, 0) == ArmSmmu4KBadRange &&
                         init_space_bits(&space, 39, 32, 0, 1) == ArmSmmu4KBadRange &&
                         init_space_bits(&space, 39, 32, UINT64_C(4096), UINT64_C(4096)) ==
                             ArmSmmu4KBadRange &&
                         init_space_bits(&space, 32, 32, 0, (UINT64_C(1) << 32) + PAGE_BYTES) ==
                             ArmSmmu4KBadRange &&
                         !space.prepared && space.root == NULL &&
                         space.config.input_bits == 0 &&
                         g_mock.alloc_calls == 0 && g_mock.live_count == 0);
    }
    {
        ArmSmmu4KPagedSpace space = {0};
        mock_reset();
        g_mock.alloc_budget = 0;
        EXPECT_NAMED("init_alloc_failure_returns_capacity",
                     init_space_bits(&space, 39, 32, 0, 0) == ArmSmmu4KCapacity &&
                         !space.prepared && space.root == NULL &&
                         space.counters.allocations == 1 &&
                         space.counters.allocation_failures == 1 &&
                         g_mock.live_count == 0);
    }
    {
        ArmSmmu4KPagedSpace space = {0};
        mock_reset();
        g_mock.publish_budget = 0;
        EXPECT_NAMED("init_root_publish_failure_releases_page",
                     init_space_bits(&space, 39, 32, 0, 0) == ArmSmmu4KIoError &&
                         !space.prepared && space.root == NULL &&
                         g_mock.publish_calls == 1 && g_mock.publish_failures == 1 &&
                         g_mock.release_calls == 1 && g_mock.live_count == 0 &&
                         g_mock.release_bad == 0 && g_mock.publish_bad == 0);
    }
    {
        static const unsigned input_bits[] = {32, 39, 40, 42, 44, 48};
        static const unsigned output_bits[] = {32, 36, 40, 42, 44, 48};
        static const unsigned start_levels[] = {1, 1, 0, 0, 0, 0};
        size_t i;

        for (i = 0; i < sizeof(input_bits) / sizeof(input_bits[0]); i++) {
            ArmSmmu4KPagedSpace space = {0};
            mock_reset();
            EXPECT_NAMED("init_accepts_valid_profiles",
                         init_space_bits(&space, input_bits[i], output_bits[i], 0, 0) ==
                                 ArmSmmu4KSuccess &&
                             space.prepared == 1 &&
                             space.start_level == start_levels[i] &&
                             space.root_entries == (1u << (space.start_level == 1
                                                                ? input_bits[i] - 30u
                                                                : input_bits[i] - 39u)) &&
                             space.counters.table_pages == 1 &&
                             space.counters.level_pages[start_levels[i]] == 1 &&
                             g_mock.live_count == 1 &&
                             ArmSmmu4KPagedTeardown(&space) == ArmSmmu4KSuccess &&
                             !space.prepared && space.counters.table_pages == 0 &&
                             g_mock.live_count == 0);
        }
    }
    {
        ArmSmmu4KPagedSpace space = {0};
        ArmSmmu4KPagedSpace dirty = {0};
        ArmSmmu4KPagedSpace poisoned = {0};
        ArmSmmu4KPagedReservation reservation = {0};
        ArmSmmu4KPagedPlan plan;
        mock_reset();
        EXPECT_NAMED("init_valid_config_succeeds",
                     init_space_bits(&space, 39, 32, 0, 0) == ArmSmmu4KSuccess &&
                         space.prepared == 1 && space.poisoned == 0 &&
                         space.start_level == 1 && space.root_entries == 512 &&
                         space.root_physical == POOL_BASE &&
                         space.root == (volatile uint64_t *)g_pool[0] &&
                         space.counters.table_pages == 1 && space.counters.leaves == 0 &&
                         space.counters.published_pages == 1 &&
                         g_mock.publish_calls == 1 && g_mock.live_count == 1);
        dirty.root = (volatile uint64_t *)UINT64_C(0x1);
        poisoned.poisoned = 1;
        EXPECT_NAMED("init_rejects_prepared_or_dirty_space",
                     init_space_bits(&space, 39, 32, 0, 0) == ArmSmmu4KArgument &&
                         space.prepared == 1 && g_mock.live_count == 1 &&
                         init_space_bits(&dirty, 39, 32, 0, 0) == ArmSmmu4KArgument &&
                         !dirty.prepared && g_mock.live_count == 1 &&
                         init_space_bits(&poisoned, 39, 32, 0, 0) == ArmSmmu4KArgument &&
                         !poisoned.prepared && g_mock.live_count == 1);
        EXPECT_NAMED("reserve_setup_ok",
                     ArmSmmu4KPagedReserve(&space, 2, &reservation) == ArmSmmu4KSuccess &&
                         reservation.pages == 2 && g_mock.live_count == 3 &&
                         space.counters.reserved == 2);
        g_mock.publish_budget = 0;
        EXPECT_NAMED("map_publish_failure_poisons_space",
                     map_range(&space, &reservation, 0x100000, PAGE_BYTES, 0x20000000, &rw,
                               &plan) == ArmSmmu4KIoError &&
                         space.poisoned == 1 && g_mock.publish_failures == 1);
        EXPECT_NAMED("poisoned_space_rejects_further_changes",
                     ArmSmmu4KPagedNeed(&space, 0x200000, PAGE_BYTES, NULL) ==
                             ArmSmmu4KArgument &&
                         ArmSmmu4KPagedReserve(&space, 1, &reservation) ==
                             ArmSmmu4KArgument &&
                         map_range(&space, &reservation, 0x200000, PAGE_BYTES, 0x20000000, &rw,
                                   &plan) == ArmSmmu4KArgument &&
                         ArmSmmu4KPagedUnmap(&space, 0x200000, PAGE_BYTES, NULL, NULL, 0,
                                             &plan) == ArmSmmu4KArgument &&
                         ArmSmmu4KPagedTrim(&space, NULL, 0, &plan) == ArmSmmu4KArgument &&
                         ArmSmmu4KPagedShare(&space, 0, NULL) == ArmSmmu4KArgument &&
                         ArmSmmu4KPagedLinkShared(&space, 0, POOL_BASE) == ArmSmmu4KArgument);
        (void)ArmSmmu4KPagedTeardown(&space);
    }
}

static void test_reserve_and_map_paths(void)
{
    ArmSmmu4KPagedAttrs rw = make_attrs(ArmSmmu4KRead | ArmSmmu4KWrite, 1, 3);

    {
        ArmSmmu4KPagedSpace space = {0};
        ArmSmmu4KPagedReservation reservation = {0};
        size_t pages = 99;
        mock_reset();
        EXPECT_NAMED("need_worstcase_fresh_space",
                     init_space_bits(&space, 39, 32, 0, 0) == ArmSmmu4KSuccess &&
                         ArmSmmu4KPagedNeed(&space, 0x100000, PAGE_BYTES, &pages) ==
                             ArmSmmu4KSuccess &&
                         pages == 2 &&
                         ArmSmmu4KPagedWorstCase(&space, 0x100000, PAGE_BYTES) == 2 &&
                         ArmSmmu4KPagedWorstCase(&space, 0, UINT64_C(4) * 1024 * 1024) == 3);
        EXPECT_NAMED("reserve_need_worstcase_and_cancel",
                     ArmSmmu4KPagedReserve(&space, 2, &reservation) == ArmSmmu4KSuccess &&
                         reservation.pages == 2 && g_mock.live_count == 3 &&
                         space.counters.reserved == 2 &&
                         (ArmSmmu4KPagedCancel(&space, &reservation), reservation.pages == 0 &&
                          g_mock.live_count == 1 && space.counters.cancelled == 2) &&
                         ArmSmmu4KPagedTeardown(&space) == ArmSmmu4KSuccess &&
                         g_mock.live_count == 0);
    }
    {
        ArmSmmu4KPagedSpace space = {0};
        ArmSmmu4KPagedReservation reservation = {0};
        ArmSmmu4KPagedPlan plan;
        uint64_t desc = 0;
        uint64_t expected = ArmSmmu4KPagedLeaf(&rw, 0x20000000);
        size_t need = 99;
        volatile uint64_t *level2 = NULL;
        volatile uint64_t *level3 = NULL;
        uint64_t entry2 = 0;
        uint64_t entry3 = 0;
        int view_ok = 0;

        mock_reset();
        EXPECT_NAMED("map_setup_ok",
                     init_space_bits(&space, 39, 32, 0, 0) == ArmSmmu4KSuccess &&
                         ArmSmmu4KPagedReserve(&space, 2, &reservation) == ArmSmmu4KSuccess &&
                         reservation.pages == 2);
        EXPECT_NAMED("map_single_page_reserve_commit_plan",
                     map_range(&space, &reservation, 0x100000, PAGE_BYTES, 0x20000000, &rw,
                               &plan) == ArmSmmu4KSuccess &&
                         plan.kind == ArmSmmu4KPagedTlbNone && plan.iova == 0x100000 &&
                         plan.pages == 1 && plan.leaves == 1 && plan.tables_new == 2 &&
                         plan.rolled_back == 0 && plan.retired == 0 &&
                         reservation.pages == 0 &&
                         space.counters.maps == 1 && space.counters.leaves == 1 &&
                         space.counters.table_pages == 3 &&
                         space.counters.table_pages_peak == 3 &&
                         space.counters.level_pages[1] == 1 &&
                         space.counters.level_pages[2] == 1 &&
                         space.counters.level_pages[3] == 1 &&
                         g_mock.live_count == 3);
        EXPECT_NAMED("map_leaf_and_lookup_encoding",
                     ArmSmmu4KPagedLookup(&space, 0x100000, &desc) == ArmSmmu4KSuccess &&
                         desc == expected && (desc & UINT64_C(3)) == UINT64_C(3) &&
                         (desc & (UINT64_C(1) << 10)) != 0 &&
                         (desc & PA_MASK) == UINT64_C(0x20000000));
        if (space.root == (volatile uint64_t *)g_pool[0] &&
            space.root[0] != 0 && (space.root[0] & ~PA_MASK) == UINT64_C(3)) {
            entry2 = space.root[0];
            level2 = mock_cpu(&g_mock, entry2 & PA_MASK);
        }
        if (level2 != NULL &&
            (level2[(0x100000 >> 21) & 0x1ffu] & UINT64_C(3)) == UINT64_C(3)) {
            entry3 = level2[(0x100000 >> 21) & 0x1ffu];
            level3 = mock_cpu(&g_mock, entry3 & PA_MASK);
        }
        if (level3 != NULL) {
            view_ok = level3[(0x100000 >> 12) & 0x1ffu] == desc &&
                      g_mock.publish_bad == 0 && g_mock.release_bad == 0;
        }
        EXPECT_NAMED("map_leaf_matches_cpu_table_view",
                     space.root == (volatile uint64_t *)g_pool[0] &&
                         entry2 != 0 && entry3 != 0 && view_ok);
        EXPECT_NAMED("need_after_map_same_table_zero_and_overlap",
                     ArmSmmu4KPagedNeed(&space, 0x101000, PAGE_BYTES, &need) ==
                             ArmSmmu4KSuccess &&
                         need == 0 &&
                         ArmSmmu4KPagedNeed(&space, 0x100000, PAGE_BYTES, &need) ==
                             ArmSmmu4KOverlap &&
                         ArmSmmu4KPagedNeed(&space, 0x200000, PAGE_BYTES, &need) ==
                             ArmSmmu4KSuccess &&
                         need == 1 &&
                         ArmSmmu4KPagedNeed(&space, 0x40000000, PAGE_BYTES, &need) ==
                             ArmSmmu4KSuccess &&
                         need == 2);
        EXPECT_NAMED("map_reservation_short_is_read_only",
                     map_range(&space, &reservation, 0x200000, PAGE_BYTES, 0x20000000, &rw,
                               &plan) == ArmSmmu4KCapacity &&
                         space.counters.table_pages == 3 && g_mock.live_count == 3 &&
                         ArmSmmu4KPagedLookup(&space, 0x200000, &desc) == ArmSmmu4KSuccess &&
                         desc == 0);
        EXPECT_NAMED("map_with_extra_reservation_and_remaining_pages",
                     ArmSmmu4KPagedReserve(&space, 2, &reservation) == ArmSmmu4KSuccess &&
                         map_range(&space, &reservation, 0x200000, PAGE_BYTES, 0x20001000, &rw,
                                   &plan) == ArmSmmu4KSuccess &&
                         plan.tables_new == 1 && plan.leaves == 1 &&
                         reservation.pages == 1 &&
                         space.counters.leaves == 2 && g_mock.live_count == 5);
        EXPECT_NAMED("map_rejects_overlap_existing_leaf",
                     map_range(&space, &reservation, 0x100000, PAGE_BYTES, 0x20002000, &rw,
                               &plan) == ArmSmmu4KOverlap &&
                         map_range(&space, &reservation, 0x100000, 2 * PAGE_BYTES, 0x20002000,
                                   &rw, &plan) == ArmSmmu4KOverlap &&
                         map_range(&space, &reservation, 0x0ff000, 2 * PAGE_BYTES, 0x20002000,
                                   &rw, &plan) == ArmSmmu4KOverlap &&
                         reservation.pages == 1 && space.counters.maps == 2 &&
                         ArmSmmu4KPagedLookup(&space, 0x100000, &desc) == ArmSmmu4KSuccess &&
                         desc == expected);
        EXPECT_NAMED("map_teardown_releases_all_pages",
                     (ArmSmmu4KPagedCancel(&space, &reservation), reservation.pages == 0) &&
                         ArmSmmu4KPagedTeardown(&space) == ArmSmmu4KSuccess &&
                         space.prepared == 0 && space.counters.table_pages == 0 &&
                         g_mock.live_count == 0 && g_mock.release_bad == 0 &&
                         g_mock.publish_bad == 0 &&
                         ArmSmmu4KPagedTeardown(&space) == ArmSmmu4KArgument);
    }
    {
        ArmSmmu4KPagedSpace space = {0};
        ArmSmmu4KPagedReservation reservation = {0};
        uint64_t old_head;
        uint64_t old_tail;

        mock_reset();
        EXPECT_NAMED("reserve_failure_setup",
                     init_space_bits(&space, 39, 32, 0, 0) == ArmSmmu4KSuccess &&
                         g_mock.live_count == 1);
        g_mock.alloc_budget = 1;
        EXPECT_NAMED("reserve_failure_rolls_back_allocated_pages",
                     ArmSmmu4KPagedReserve(&space, 3, &reservation) == ArmSmmu4KCapacity &&
                         reservation.pages == 0 && reservation.head == 0 &&
                         reservation.tail == 0 && g_mock.live_count == 1 &&
                         g_mock.alloc_calls == 3 && g_mock.alloc_failures == 1 &&
                         space.counters.reserved == 0 &&
                         space.counters.allocation_failures == 1);
        g_mock.alloc_budget = -1;
        EXPECT_NAMED("reserve_failure_keeps_existing_reservation",
                     ArmSmmu4KPagedReserve(&space, 1, &reservation) == ArmSmmu4KSuccess &&
                         reservation.pages == 1 && g_mock.live_count == 2 &&
                         (old_head = reservation.head, old_tail = reservation.tail,
                          old_head != 0 && old_head == old_tail) &&
                         (g_mock.alloc_budget = 1,
                          ArmSmmu4KPagedReserve(&space, 3, &reservation) ==
                              ArmSmmu4KCapacity) &&
                         reservation.pages == 1 && reservation.head == old_head &&
                         reservation.tail == old_tail && g_mock.live_count == 2 &&
                         space.counters.reserved == 1 &&
                         (ArmSmmu4KPagedCancel(&space, &reservation), reservation.pages == 0 &&
                          g_mock.live_count == 1 && space.counters.cancelled == 1) &&
                         ArmSmmu4KPagedTeardown(&space) == ArmSmmu4KSuccess &&
                         g_mock.live_count == 0 && g_mock.release_bad == 0);
    }
}

static void test_map_validation_and_malformed_runs(void)
{
    ArmSmmu4KPagedAttrs rw = make_attrs(ArmSmmu4KRead | ArmSmmu4KWrite, 1, 3);

    {
        ArmSmmu4KPagedSpace space = {0};
        ArmSmmu4KPagedReservation reservation = {0};
        ArmSmmu4KPagedPlan plan;
        ArmSmmu4KPagedAttrs no_read = make_attrs(ArmSmmu4KWrite, 1, 3);
        ArmSmmu4KPagedAttrs extra_bits = make_attrs(ArmSmmu4KRead | 0x10u, 1, 3);
        ArmSmmu4KPagedAttrs bad_wb = make_attrs(ArmSmmu4KRead, 2, 3);
        ArmSmmu4KPagedAttrs bad_share_lo = make_attrs(ArmSmmu4KRead, 1, 1);
        ArmSmmu4KPagedAttrs bad_share_hi = make_attrs(ArmSmmu4KRead, 1, 4);
        uint64_t refusals_before;

        mock_reset();
        EXPECT_NAMED("map_invalid_attrs_setup",
                     init_space_bits(&space, 39, 32, 0, 0) == ArmSmmu4KSuccess &&
                         ArmSmmu4KPagedReserve(&space, 4, &reservation) == ArmSmmu4KSuccess);
        refusals_before = space.counters.refusals;
        EXPECT_NAMED("map_rejects_invalid_attrs",
                     map_range(&space, &reservation, 0x100000, PAGE_BYTES, 0x20000000, &no_read,
                               &plan) == ArmSmmu4KBadRange &&
                         map_range(&space, &reservation, 0x100000, PAGE_BYTES, 0x20000000,
                                   &extra_bits, &plan) == ArmSmmu4KBadRange &&
                         map_range(&space, &reservation, 0x100000, PAGE_BYTES, 0x20000000,
                                   &bad_wb, &plan) == ArmSmmu4KBadRange &&
                         map_range(&space, &reservation, 0x100000, PAGE_BYTES, 0x20000000,
                                   &bad_share_lo, &plan) == ArmSmmu4KBadRange &&
                         map_range(&space, &reservation, 0x100000, PAGE_BYTES, 0x20000000,
                                   &bad_share_hi, &plan) == ArmSmmu4KBadRange &&
                         map_range(&space, &reservation, 0x100000, PAGE_BYTES, 0x20000000, NULL,
                                   &plan) == ArmSmmu4KBadRange &&
                         space.counters.refusals == refusals_before + 6 &&
                         reservation.pages == 4 && space.counters.table_pages == 1);
        EXPECT_NAMED("map_rejects_unaligned_or_empty_range",
                     map_range(&space, &reservation, 1, PAGE_BYTES, 0x20000000, &rw, &plan) ==
                             ArmSmmu4KBadRange &&
                         map_range(&space, &reservation, 0x100000, 0, 0x20000000, &rw, &plan) ==
                             ArmSmmu4KBadRange &&
                         map_range(&space, &reservation, 0x100000, 1, 0x20000000, &rw, &plan) ==
                             ArmSmmu4KBadRange &&
                         map_range(&space, &reservation, 0x100000, PAGE_BYTES + 1, 0x20000000,
                                   &rw, &plan) == ArmSmmu4KBadRange &&
                         space.counters.table_pages == 1 && reservation.pages == 4 &&
                         g_mock.live_count == 5);
        EXPECT_NAMED("map_rejects_null_arguments",
                     ArmSmmu4KPagedMap(NULL, &reservation, 0x100000, PAGE_BYTES, NULL, &rw,
                                       &plan) == ArmSmmu4KArgument &&
                         ArmSmmu4KPagedMap(&space, NULL, 0x100000, PAGE_BYTES, NULL, &rw,
                                           &plan) == ArmSmmu4KArgument &&
                         ArmSmmu4KPagedMap(&space, &reservation, 0x100000, PAGE_BYTES, NULL,
                                           &rw, &plan) == ArmSmmu4KArgument &&
                         ArmSmmu4KPagedMap(&space, &reservation, 0x100000, PAGE_BYTES, NULL,
                                           &rw, NULL) == ArmSmmu4KArgument);
        (void)ArmSmmu4KPagedCancel(&space, &reservation);
        (void)ArmSmmu4KPagedTeardown(&space);
    }
    {
        ArmSmmu4KPagedSpace space = {0};
        ArmSmmu4KPagedReservation reservation = {0};
        ArmSmmu4KPagedPlan plan;
        uint64_t desc = 99;

        mock_reset();
        EXPECT_NAMED("map_subrange_setup",
                     init_space_bits(&space, 39, 32, 0x200000, 0x400000) == ArmSmmu4KSuccess &&
                         ArmSmmu4KPagedReserve(&space, 2, &reservation) == ArmSmmu4KSuccess &&
                         space.config.iova_start == 0x200000 &&
                         space.config.iova_end == 0x400000);
        EXPECT_NAMED("map_rejects_out_of_space_range",
                     map_range(&space, &reservation, 0x1ff000, PAGE_BYTES, 0x20000000, &rw,
                               &plan) == ArmSmmu4KBadRange &&
                         map_range(&space, &reservation, 0x3ff000, 2 * PAGE_BYTES, 0x20000000,
                                   &rw, &plan) == ArmSmmu4KBadRange &&
                         map_range(&space, &reservation, 0x400000, PAGE_BYTES, 0x20000000,
                                   &rw, &plan) == ArmSmmu4KBadRange &&
                         ArmSmmu4KPagedLookup(&space, 0x200000, &desc) == ArmSmmu4KSuccess &&
                         desc == 0 &&
                         map_range(&space, &reservation, 0x200000, PAGE_BYTES, 0x20000000, &rw,
                                   &plan) == ArmSmmu4KSuccess &&
                         plan.leaves == 1 &&
                         ArmSmmu4KPagedLookup(&space, 0x200000, &desc) == ArmSmmu4KSuccess &&
                         desc != 0);
        (void)ArmSmmu4KPagedTeardown(&space);
    }
    {
        ArmSmmu4KPagedSpace space = {0};
        ArmSmmu4KPagedReservation reservation = {0};
        ArmSmmu4KPagedPlan plan;
        uint64_t desc = 99;

        mock_reset();
        EXPECT_NAMED("map_input_limit_setup",
                     init_space_bits(&space, 32, 32, 0, 0) == ArmSmmu4KSuccess &&
                         ArmSmmu4KPagedReserve(&space, 2, &reservation) == ArmSmmu4KSuccess);
        EXPECT_NAMED("map_rejects_crossing_input_space_end",
                     map_range(&space, &reservation, (UINT64_C(1) << 32) - PAGE_BYTES,
                               2 * PAGE_BYTES, 0x20000000, &rw, &plan) ==
                             ArmSmmu4KBadRange &&
                         ArmSmmu4KPagedLookup(&space, (UINT64_C(1) << 32) - PAGE_BYTES, &desc) ==
                             ArmSmmu4KSuccess &&
                         desc == 0);
        (void)ArmSmmu4KPagedCancel(&space, &reservation);
        (void)ArmSmmu4KPagedTeardown(&space);
    }
    {
        ArmSmmu4KPagedSpace space = {0};
        ArmSmmu4KPagedReservation reservation = {0};
        ArmSmmu4KPagedPlan plan;
        RunCtx run;
        ArmSmmu4KPagedRuns runs;
        uint64_t desc = 99;

        mock_reset();
        EXPECT_NAMED("map_unaligned_run_setup",
                     init_space_bits(&space, 39, 32, 0, 0) == ArmSmmu4KSuccess &&
                         ArmSmmu4KPagedReserve(&space, 2, &reservation) == ArmSmmu4KSuccess);
        run.base = 0x20000001;
        run.length = PAGE_BYTES;
        run.bad_offset = UINT64_MAX;
        run.calls = 0;
        runs.cookie = &run;
        runs.run = mock_run;
        EXPECT_NAMED("map_rejects_unaligned_run_physical",
                     ArmSmmu4KPagedMap(&space, &reservation, 0x100000, PAGE_BYTES, &runs, &rw,
                                       &plan) == ArmSmmu4KBadRange &&
                         plan.rolled_back == 1 &&
                         plan.kind == ArmSmmu4KPagedTlbAsid &&
                         ArmSmmu4KPagedLookup(&space, 0x100000, &desc) == ArmSmmu4KSuccess &&
                         desc == 0);
        EXPECT_NAMED("map_unaligned_run_does_not_leak_or_poison",
                     space.poisoned == 0 && space.counters.table_pages == 1 &&
                         space.counters.leaves == 0 && reservation.pages == 2 &&
                         g_mock.live_count == 3 && g_mock.release_bad == 0);
        (void)ArmSmmu4KPagedTeardown(&space);
    }
    {
        ArmSmmu4KPagedSpace space = {0};
        ArmSmmu4KPagedReservation reservation = {0};
        ArmSmmu4KPagedPlan plan;
        RunCtx run;
        ArmSmmu4KPagedRuns runs;
        uint64_t desc = 99;
        int all_zero = 1;
        unsigned page;

        mock_reset();
        EXPECT_NAMED("map_partial_run_setup",
                     init_space_bits(&space, 39, 32, 0, 0) == ArmSmmu4KSuccess &&
                         ArmSmmu4KPagedReserve(&space, 2, &reservation) == ArmSmmu4KSuccess);
        run.base = 0x20000000;
        run.length = 4 * PAGE_BYTES;
        run.bad_offset = 2 * PAGE_BYTES;
        run.calls = 0;
        runs.cookie = &run;
        runs.run = mock_run;
        EXPECT_NAMED("map_partial_run_failure_rolls_back_leaves",
                     ArmSmmu4KPagedMap(&space, &reservation, 0x100000, 4 * PAGE_BYTES, &runs, &rw,
                                       &plan) == ArmSmmu4KBadRange &&
                         plan.rolled_back == 1 &&
                         plan.kind == ArmSmmu4KPagedTlbAsid && plan.leaves == 0 &&
                         space.counters.rollbacks == 1 &&
                         space.counters.plans_asid == 1);
        for (page = 0; page < 4; page++) {
            if (ArmSmmu4KPagedLookup(&space, 0x100000 + (uint64_t)page * PAGE_BYTES, &desc) !=
                    ArmSmmu4KSuccess ||
                desc != 0) {
                all_zero = 0;
            }
        }
        EXPECT_NAMED("map_partial_run_failure_clears_written_leaves",
                     all_zero && space.poisoned == 0 && space.counters.leaves == 0);
        EXPECT_NAMED("map_partial_run_failure_returns_new_tables",
                     space.counters.table_pages == 1 && reservation.pages == 2 &&
                         g_mock.live_count == 3 && g_mock.release_bad == 0);
        EXPECT_NAMED("map_after_rollback_succeeds",
                     map_range(&space, &reservation, 0x100000, 4 * PAGE_BYTES, 0x20000000, &rw,
                               &plan) == ArmSmmu4KSuccess &&
                         plan.tables_new == 2 && plan.leaves == 4 &&
                         space.counters.leaves == 4 && reservation.pages == 0 &&
                         ArmSmmu4KPagedTeardown(&space) == ArmSmmu4KSuccess &&
                         g_mock.live_count == 0);
    }
    {
        ArmSmmu4KPagedSpace space = {0};
        ArmSmmu4KPagedReservation reservation = {0};
        ArmSmmu4KPagedPlan plan;
        RunCtx run;
        ArmSmmu4KPagedRuns runs;
        uint64_t desc = 99;

        mock_reset();
        EXPECT_NAMED("map_table_page_run_setup",
                     init_space_bits(&space, 39, 32, 0, 0) == ArmSmmu4KSuccess &&
                         ArmSmmu4KPagedReserve(&space, 2, &reservation) == ArmSmmu4KSuccess);
        run.base = space.root_physical;
        run.length = PAGE_BYTES;
        run.bad_offset = UINT64_MAX;
        run.calls = 0;
        runs.cookie = &run;
        runs.run = mock_run;
        EXPECT_NAMED("map_rejects_run_on_owned_table_page",
                     ArmSmmu4KPagedMap(&space, &reservation, 0x100000, PAGE_BYTES, &runs, &rw,
                                       &plan) == ArmSmmu4KBadRange &&
                         plan.rolled_back == 1 && g_mock.owns_calls > 0 &&
                         ArmSmmu4KPagedLookup(&space, 0x100000, &desc) == ArmSmmu4KSuccess &&
                         desc == 0 && space.counters.table_pages == 1 &&
                         reservation.pages == 2 && g_mock.live_count == 3);
        (void)ArmSmmu4KPagedTeardown(&space);
    }
    {
        ArmSmmu4KPagedSpace space = {0};
        ArmSmmu4KPagedReservation reservation = {0};
        ArmSmmu4KPagedPlan plan;
        RunCtx run;
        ArmSmmu4KPagedRuns runs;
        uint64_t desc = 99;

        mock_reset();
        EXPECT_NAMED("map_past_output_setup",
                     init_space_bits(&space, 39, 32, 0, 0) == ArmSmmu4KSuccess &&
                         ArmSmmu4KPagedReserve(&space, 2, &reservation) == ArmSmmu4KSuccess);
        run.base = UINT64_C(0xFFFFF000);
        run.length = 2 * PAGE_BYTES;
        run.bad_offset = UINT64_MAX;
        run.calls = 0;
        runs.cookie = &run;
        runs.run = mock_run;
        EXPECT_NAMED("map_rejects_run_past_output_limit",
                     ArmSmmu4KPagedMap(&space, &reservation, 0x100000, 2 * PAGE_BYTES, &runs, &rw,
                                       &plan) == ArmSmmu4KBadRange &&
                         plan.rolled_back == 1 &&
                         ArmSmmu4KPagedLookup(&space, 0x100000, &desc) == ArmSmmu4KSuccess &&
                         desc == 0 && space.counters.table_pages == 1 &&
                         reservation.pages == 2 && g_mock.live_count == 3);
        (void)ArmSmmu4KPagedTeardown(&space);
    }
}

static void test_leaf_attribute_encoding(void)
{
    ArmSmmu4KPagedAttrs ro_nc_outer = make_attrs(ArmSmmu4KRead, 0, 2);
    ArmSmmu4KPagedAttrs rwx_wb_inner = make_attrs(
        ArmSmmu4KRead | ArmSmmu4KWrite | ArmSmmu4KExecute, 1, 3);
    ArmSmmu4KPagedAttrs rwx_priv_wb_inner = make_attrs(
        ArmSmmu4KRead | ArmSmmu4KWrite | ArmSmmu4KExecute | ArmSmmu4KPrivileged, 1, 3);
    const uint64_t base_attrs = (UINT64_C(1) << 11) | (UINT64_C(1) << 10) | UINT64_C(3);
    uint64_t leaf;

    leaf = ArmSmmu4KPagedLeaf(&ro_nc_outer, 0);
    EXPECT_NAMED("leaf_read_only_nc_outer_share_bits",
                 leaf == (base_attrs | (UINT64_C(2) << 8) | (UINT64_C(3) << 53) |
                          (UINT64_C(1) << 6) | (UINT64_C(1) << 7)) &&
                     (leaf & UINT64_C(3)) == UINT64_C(3) &&
                     (leaf & (UINT64_C(1) << 10)) != 0 &&
                     (leaf & (UINT64_C(1) << 11)) != 0 &&
                     (leaf & (UINT64_C(3) << 8)) == (UINT64_C(2) << 8) &&
                     (leaf & (UINT64_C(1) << 2)) == 0 &&
                     (leaf & (UINT64_C(1) << 6)) != 0 &&
                     (leaf & (UINT64_C(1) << 7)) != 0 &&
                     (leaf & (UINT64_C(3) << 53)) == (UINT64_C(3) << 53));

    leaf = ArmSmmu4KPagedLeaf(&rwx_priv_wb_inner, 0);
    EXPECT_NAMED("leaf_rw_wb1_inner_share_exec_priv_bits",
                 leaf == (base_attrs | (UINT64_C(3) << 8) | (UINT64_C(1) << 2)) &&
                     (leaf & (UINT64_C(3) << 53)) == 0 &&
                     (leaf & (UINT64_C(1) << 6)) == 0 &&
                     (leaf & (UINT64_C(1) << 7)) == 0 &&
                     (leaf & (UINT64_C(1) << 2)) != 0 &&
                     (leaf & (UINT64_C(3) << 8)) == (UINT64_C(3) << 8));

    {
        uint64_t no_exec = ArmSmmu4KPagedLeaf(&ro_nc_outer, 0);
        uint64_t with_exec = ArmSmmu4KPagedLeaf(&rwx_wb_inner, 0);
        EXPECT_NAMED("leaf_execute_clears_pxn_uxn",
                     (no_exec & (UINT64_C(3) << 53)) == (UINT64_C(3) << 53) &&
                         (with_exec & (UINT64_C(3) << 53)) == 0 &&
                         ((no_exec ^ with_exec) & (UINT64_C(3) << 53)) ==
                             (UINT64_C(3) << 53));
    }
    {
        ArmSmmu4KPagedAttrs priv = make_attrs(ArmSmmu4KRead | ArmSmmu4KPrivileged, 0, 2);
        uint64_t unpriv_leaf = ArmSmmu4KPagedLeaf(&ro_nc_outer, 0);
        uint64_t priv_leaf = ArmSmmu4KPagedLeaf(&priv, 0);
        EXPECT_NAMED("leaf_privileged_clears_ap1",
                     (unpriv_leaf & (UINT64_C(1) << 6)) != 0 &&
                         (priv_leaf & (UINT64_C(1) << 6)) == 0 &&
                         (unpriv_leaf ^ priv_leaf) == (UINT64_C(1) << 6));
    }
    {
        ArmSmmu4KPagedAttrs wo = make_attrs(ArmSmmu4KRead | ArmSmmu4KWrite, 0, 2);
        uint64_t ro_leaf = ArmSmmu4KPagedLeaf(&ro_nc_outer, 0);
        uint64_t rw_leaf = ArmSmmu4KPagedLeaf(&wo, 0);
        EXPECT_NAMED("leaf_write_clears_ap2",
                     (ro_leaf & (UINT64_C(1) << 7)) != 0 &&
                         (rw_leaf & (UINT64_C(1) << 7)) == 0 &&
                         (ro_leaf ^ rw_leaf) == (UINT64_C(1) << 7));
    }
    {
        ArmSmmu4KPagedAttrs wb = make_attrs(ArmSmmu4KRead, 1, 2);
        uint64_t nc_leaf = ArmSmmu4KPagedLeaf(&ro_nc_outer, 0);
        uint64_t wb_leaf = ArmSmmu4KPagedLeaf(&wb, 0);
        EXPECT_NAMED("leaf_writeback_sets_attr_index_1",
                     (nc_leaf & (UINT64_C(7) << 2)) == 0 &&
                         (wb_leaf & (UINT64_C(7) << 2)) == (UINT64_C(1) << 2) &&
                         (nc_leaf ^ wb_leaf) == (UINT64_C(1) << 2));
    }
    {
        ArmSmmu4KPagedAttrs inner = make_attrs(ArmSmmu4KRead, 0, 3);
        uint64_t outer_leaf = ArmSmmu4KPagedLeaf(&ro_nc_outer, 0);
        uint64_t inner_leaf = ArmSmmu4KPagedLeaf(&inner, 0);
        EXPECT_NAMED("leaf_shareability_outer_inner_values",
                     (outer_leaf & (UINT64_C(3) << 8)) == (UINT64_C(2) << 8) &&
                         (inner_leaf & (UINT64_C(3) << 8)) == (UINT64_C(3) << 8) &&
                         (outer_leaf ^ inner_leaf) == (UINT64_C(1) << 8));
    }
    {
        uint64_t physical = UINT64_C(0x0000000123400000);
        uint64_t expected = physical | base_attrs | (UINT64_C(3) << 8) |
                            (UINT64_C(1) << 2) | (UINT64_C(1) << 6);
        leaf = ArmSmmu4KPagedLeaf(&rwx_wb_inner, physical);
        EXPECT_NAMED("leaf_physical_address_preserved_without_bleed",
                     leaf == expected &&
                         (leaf & UINT64_C(0x0000fffffffff000)) ==
                             (physical & UINT64_C(0x0000fffffffff000)) &&
                         (leaf & ~(expected)) == 0);
    }
}

static void test_unmap_trim_and_tlb_plans(void)
{
    ArmSmmu4KPagedAttrs rw = make_attrs(ArmSmmu4KRead | ArmSmmu4KWrite, 1, 3);

    {
        ArmSmmu4KPagedSpace space = {0};
        ArmSmmu4KPagedReservation reservation = {0};
        ArmSmmu4KPagedPlan plan;
        uint64_t desc = 0;
        uint64_t retired[4] = {0, 0, 0, 0};
        uint64_t page0_leaf;

        mock_reset();
        EXPECT_NAMED("unmap_exact_setup",
                     init_space_bits(&space, 39, 32, 0, 0) == ArmSmmu4KSuccess &&
                         ArmSmmu4KPagedReserve(&space, 2, &reservation) == ArmSmmu4KSuccess &&
                         map_range(&space, &reservation, 0x100000, 3 * PAGE_BYTES, 0x20000000,
                                   &rw, &plan) == ArmSmmu4KSuccess &&
                         ArmSmmu4KPagedLookup(&space, 0x100000, &page0_leaf) ==
                             ArmSmmu4KSuccess &&
                         page0_leaf != 0);
        EXPECT_NAMED("unmap_exact_range_generates_page_plan",
                     ArmSmmu4KPagedUnmap(&space, 0x100000, 2 * PAGE_BYTES, &rw, retired, 4,
                                         &plan) == ArmSmmu4KSuccess &&
                         plan.kind == ArmSmmu4KPagedTlbPages &&
                         plan.iova == 0x100000 && plan.pages == 2 && plan.leaves == 2 &&
                         plan.walk == 0 && plan.rolled_back == 0 && plan.retired == 0 &&
                         plan.kept_empty == 0 &&
                         ArmSmmu4KPagedLookup(&space, 0x100000, &desc) == ArmSmmu4KSuccess &&
                         desc == 0 &&
                         ArmSmmu4KPagedLookup(&space, 0x101000, &desc) == ArmSmmu4KSuccess &&
                         desc == 0 &&
                         ArmSmmu4KPagedLookup(&space, 0x102000, &desc) == ArmSmmu4KSuccess &&
                         desc == ArmSmmu4KPagedLeaf(&rw, 0x20002000) &&
                         space.counters.unmaps == 1 && space.counters.leaves == 1 &&
                         g_mock.publish_bad == 0);
        EXPECT_NAMED("unmap_last_leaf_unlinks_tables_and_requires_asid_walk",
                     ArmSmmu4KPagedUnmap(&space, 0x102000, PAGE_BYTES, NULL, retired, 4,
                                         &plan) == ArmSmmu4KSuccess &&
                         plan.kind == ArmSmmu4KPagedTlbAsid && plan.walk == 1 &&
                         plan.retired == 2 && plan.leaves == 1 && plan.kept_empty == 0 &&
                         space.counters.retired_pending == 2 &&
                         space.counters.table_pages == 1 &&
                         retired[0] != 0 && retired[1] != 0 && retired[0] != retired[1] &&
                         g_mock.live_count == 3);
        ArmSmmu4KPagedRelease(&space, retired, plan.retired);
        EXPECT_NAMED("release_after_tlbsync_returns_unlinked_pages",
                     g_mock.live_count == 1 && space.counters.retired_pending == 0 &&
                         space.counters.released == 2 && g_mock.release_bad == 0 &&
                         ArmSmmu4KPagedTeardown(&space) == ArmSmmu4KSuccess &&
                         g_mock.live_count == 0);
    }
    {
        ArmSmmu4KPagedSpace space = {0};
        ArmSmmu4KPagedReservation reservation = {0};
        ArmSmmu4KPagedPlan plan;
        uint64_t desc = 0;
        uint64_t original_leaf = 0;
        uint64_t retired[4];
        ArmSmmu4KPagedAttrs wrong = make_attrs(
            ArmSmmu4KRead | ArmSmmu4KWrite, 0, 3);
        ArmSmmu4KPagedAttrs invalid_expect = make_attrs(ArmSmmu4KWrite, 1, 3);
        uint64_t refusals_before;

        mock_reset();
        EXPECT_NAMED("unmap_mismatch_setup",
                     init_space_bits(&space, 39, 32, 0, 0) == ArmSmmu4KSuccess &&
                         ArmSmmu4KPagedReserve(&space, 2, &reservation) == ArmSmmu4KSuccess &&
                         map_range(&space, &reservation, 0x100000, 2 * PAGE_BYTES, 0x20000000,
                                   &rw, &plan) == ArmSmmu4KSuccess &&
                         ArmSmmu4KPagedLookup(&space, 0x100000, &original_leaf) ==
                             ArmSmmu4KSuccess &&
                         original_leaf != 0);
        refusals_before = space.counters.refusals;
        EXPECT_NAMED("unmap_rejects_unmapped_leaf",
                     ArmSmmu4KPagedUnmap(&space, 0x200000, PAGE_BYTES, NULL, retired, 4,
                                         &plan) == ArmSmmu4KStateMismatch &&
                         space.counters.refusals == refusals_before + 1 &&
                         space.counters.leaves == 2);
        EXPECT_NAMED("unmap_rejects_attribute_mismatch",
                     ArmSmmu4KPagedUnmap(&space, 0x100000, PAGE_BYTES, &wrong, retired, 4,
                                         &plan) == ArmSmmu4KStateMismatch &&
                         space.counters.refusals == refusals_before + 2 &&
                         space.counters.leaves == 2 &&
                         ArmSmmu4KPagedLookup(&space, 0x100000, &desc) == ArmSmmu4KSuccess &&
                         desc == original_leaf);
        EXPECT_NAMED("unmap_rejects_invalid_expect_attrs",
                     ArmSmmu4KPagedUnmap(&space, 0x100000, PAGE_BYTES, &invalid_expect,
                                         retired, 4, &plan) == ArmSmmu4KArgument);
        EXPECT_NAMED("unmap_with_matching_expect_succeeds",
                     ArmSmmu4KPagedUnmap(&space, 0x100000, 2 * PAGE_BYTES, &rw, retired, 4,
                                         &plan) == ArmSmmu4KSuccess &&
                         plan.leaves == 2 && plan.retired == 2 &&
                         space.counters.leaves == 0);
        ArmSmmu4KPagedRelease(&space, retired, plan.retired);
        EXPECT_NAMED("unmap_mismatch_cleanup",
                     ArmSmmu4KPagedTeardown(&space) == ArmSmmu4KSuccess &&
                         g_mock.live_count == 0 && g_mock.release_bad == 0);
    }
    {
        ArmSmmu4KPagedSpace space = {0};
        ArmSmmu4KPagedReservation reservation = {0};
        ArmSmmu4KPagedPlan plan;
        uint64_t retired[4] = {0, 0, 0, 0};

        mock_reset();
        EXPECT_NAMED("unmap_capacity_zero_setup",
                     init_space_bits(&space, 39, 32, 0, 0) == ArmSmmu4KSuccess &&
                         ArmSmmu4KPagedReserve(&space, 2, &reservation) == ArmSmmu4KSuccess &&
                         map_range(&space, &reservation, 0x100000, PAGE_BYTES, 0x20000000,
                                   &rw, &plan) == ArmSmmu4KSuccess);
        EXPECT_NAMED("unmap_no_capacity_keeps_empty_table_linked",
                     ArmSmmu4KPagedUnmap(&space, 0x100000, PAGE_BYTES, &rw, NULL, 0, &plan) ==
                             ArmSmmu4KSuccess &&
                         plan.kind == ArmSmmu4KPagedTlbPages && plan.pages == 1 &&
                         plan.leaves == 1 && plan.retired == 0 &&
                         plan.kept_empty == 1 && plan.walk == 0 &&
                         space.counters.table_pages == 3 && space.counters.leaves == 0 &&
                         g_mock.live_count == 3);
        EXPECT_NAMED("trim_retires_empty_tables_with_asid_walk_plan",
                     ArmSmmu4KPagedTrim(&space, retired, 4, &plan) == ArmSmmu4KSuccess &&
                         plan.kind == ArmSmmu4KPagedTlbAsid && plan.walk == 1 &&
                         plan.retired == 2 && plan.kept_empty == 0 && plan.leaves == 0 &&
                         space.counters.trims == 1 && space.counters.table_pages == 1 &&
                         space.counters.retired_pending == 2 &&
                         g_mock.live_count == 3);
        ArmSmmu4KPagedRelease(&space, retired, plan.retired);
        EXPECT_NAMED("trim_release_and_teardown_zero_live_pages",
                     g_mock.live_count == 1 && space.counters.released == 2 &&
                         ArmSmmu4KPagedTeardown(&space) == ArmSmmu4KSuccess &&
                         g_mock.live_count == 0 && g_mock.release_bad == 0);
    }
    {
        ArmSmmu4KPagedSpace space = {0};
        ArmSmmu4KPagedReservation reservation = {0};
        ArmSmmu4KPagedPlan plan;
        uint64_t retired[4];

        mock_reset();
        EXPECT_NAMED("trim_no_empty_setup",
                     init_space_bits(&space, 39, 32, 0, 0) == ArmSmmu4KSuccess &&
                         ArmSmmu4KPagedReserve(&space, 2, &reservation) == ArmSmmu4KSuccess &&
                         map_range(&space, &reservation, 0x100000, PAGE_BYTES, 0x20000000,
                                   &rw, &plan) == ArmSmmu4KSuccess);
        EXPECT_NAMED("trim_without_empty_tables_is_noop_plan",
                     ArmSmmu4KPagedTrim(&space, retired, 4, &plan) == ArmSmmu4KSuccess &&
                         plan.kind == ArmSmmu4KPagedTlbNone && plan.leaves == 0 &&
                         plan.retired == 0 && plan.kept_empty == 0 && plan.walk == 0 &&
                         space.counters.table_pages == 3 && g_mock.live_count == 3 &&
                         ArmSmmu4KPagedTeardown(&space) == ArmSmmu4KSuccess &&
                         g_mock.live_count == 0);
    }
    {
        ArmSmmu4KPagedSpace space = {0};
        ArmSmmu4KPagedReservation reservation = {0};
        ArmSmmu4KPagedPlan plan;
        uint64_t retired[4] = {0, 0, 0, 0};

        mock_reset();
        EXPECT_NAMED("tlb_limit_setup",
                     ArmSmmu4KPagedTlbPageLimit == 512 &&
                         init_space_bits(&space, 39, 32, 0, 0) == ArmSmmu4KSuccess &&
                         ArmSmmu4KPagedReserve(&space, 3, &reservation) == ArmSmmu4KSuccess &&
                         map_range(&space, &reservation, 0, UINT64_C(1024) * PAGE_BYTES,
                                   0x20000000, &rw, &plan) == ArmSmmu4KSuccess &&
                         plan.tables_new == 3 && space.counters.table_pages == 4);
        EXPECT_NAMED("tlb_plan_pages_at_exact_limit_512",
                     ArmSmmu4KPagedUnmap(&space, 0x100000, UINT64_C(512) * PAGE_BYTES, &rw,
                                         retired, 4, &plan) == ArmSmmu4KSuccess &&
                         plan.kind == ArmSmmu4KPagedTlbPages &&
                         plan.walk == 0 && plan.retired == 0 && plan.leaves == 512 &&
                         plan.pages == 512 && plan.iova == 0x100000 &&
                         space.counters.plans_pages == 1 &&
                         ArmSmmu4KPagedTeardown(&space) == ArmSmmu4KSuccess &&
                         g_mock.live_count == 0);
    }
    {
        ArmSmmu4KPagedSpace space = {0};
        ArmSmmu4KPagedReservation reservation = {0};
        ArmSmmu4KPagedPlan plan;
        uint64_t retired[4] = {0, 0, 0, 0};

        mock_reset();
        EXPECT_NAMED("tlb_above_limit_setup",
                     init_space_bits(&space, 39, 32, 0, 0) == ArmSmmu4KSuccess &&
                         ArmSmmu4KPagedReserve(&space, 3, &reservation) == ArmSmmu4KSuccess &&
                         map_range(&space, &reservation, 0, UINT64_C(1024) * PAGE_BYTES,
                                   0x20000000, &rw, &plan) == ArmSmmu4KSuccess);
        EXPECT_NAMED("tlb_plan_asid_above_limit",
                     ArmSmmu4KPagedUnmap(&space, 100 * PAGE_BYTES, UINT64_C(513) * PAGE_BYTES,
                                         &rw, retired, 4, &plan) == ArmSmmu4KSuccess &&
                         plan.kind == ArmSmmu4KPagedTlbAsid && plan.walk == 0 &&
                         plan.retired == 0 && plan.leaves == 513 && plan.pages == 0 &&
                         space.counters.plans_asid == 1 &&
                         ArmSmmu4KPagedTeardown(&space) == ArmSmmu4KSuccess &&
                         g_mock.live_count == 0);
    }
}

static void test_shared_subtree_and_teardown(void)
{
    ArmSmmu4KPagedAttrs rw = make_attrs(ArmSmmu4KRead | ArmSmmu4KWrite, 1, 3);

    {
        ArmSmmu4KPagedSpace owner = {0};
        ArmSmmu4KPagedSpace guest = {0};
        ArmSmmu4KPagedReservation reservation = {0};
        ArmSmmu4KPagedPlan plan;
        uint64_t shared = 0;
        uint64_t desc_owner = 0;
        uint64_t desc_guest = 0;
        uint64_t retired[4];

        mock_reset();
        EXPECT_NAMED("shared_setup",
                     init_space_bits(&owner, 39, 32, 0, 0) == ArmSmmu4KSuccess &&
                         init_space_bits(&guest, 39, 32, 0, 0) == ArmSmmu4KSuccess &&
                         ArmSmmu4KPagedReserve(&owner, 2, &reservation) == ArmSmmu4KSuccess &&
                         map_range(&owner, &reservation, 0x100000, PAGE_BYTES, 0x20000000, &rw,
                                   &plan) == ArmSmmu4KSuccess &&
                         ArmSmmu4KPagedLookup(&owner, 0x100000, &desc_owner) ==
                             ArmSmmu4KSuccess &&
                         desc_owner != 0 && g_mock.live_count == 4 &&
                         owner.counters.table_pages == 3 && guest.counters.table_pages == 1);
        EXPECT_NAMED("share_pins_existing_root_slot",
                     ArmSmmu4KPagedShare(&owner, 0, &shared) == ArmSmmu4KSuccess &&
                         (shared & (PAGE_BYTES - 1u)) == 0 && shared != 0 &&
                         shared == (owner.root[0] & PA_MASK) &&
                         (owner.pinned[0] & UINT64_C(1)) != 0 &&
                         owner.counters.table_pages == 3 && g_mock.live_count == 4);
        EXPECT_NAMED("link_shared_visible_from_guest_root",
                     ArmSmmu4KPagedLinkShared(&guest, 0, shared) == ArmSmmu4KSuccess &&
                         guest.root[0] == (shared | UINT64_C(3)) &&
                         (guest.foreign[0] & UINT64_C(1)) != 0 &&
                         guest.counters.table_pages == 1 &&
                         ArmSmmu4KPagedLookup(&guest, 0x100000, &desc_guest) ==
                             ArmSmmu4KSuccess &&
                         desc_guest == desc_owner && g_mock.live_count == 4);
        EXPECT_NAMED("guest_shared_slot_rejects_map_and_unmap",
                     map_range(&guest, &reservation, 0x100000, PAGE_BYTES, 0x20000000, &rw,
                               &plan) == ArmSmmu4KOverlap &&
                         ArmSmmu4KPagedUnmap(&guest, 0x100000, PAGE_BYTES, NULL, retired, 4,
                                             &plan) == ArmSmmu4KOverlap &&
                         guest.counters.refusals == 2);
        EXPECT_NAMED("trim_skips_foreign_shared_slot",
                     ArmSmmu4KPagedTrim(&guest, retired, 4, &plan) == ArmSmmu4KSuccess &&
                         plan.kind == ArmSmmu4KPagedTlbNone && plan.retired == 0 &&
                         plan.walk == 0 && guest.counters.table_pages == 1 &&
                         g_mock.live_count == 4);
        EXPECT_NAMED("guest_teardown_clears_foreign_link_without_freeing_shared",
                     ArmSmmu4KPagedTeardown(&guest) == ArmSmmu4KSuccess &&
                         guest.prepared == 0 && guest.root == NULL &&
                         g_mock.live_count == 3 &&
                         ArmSmmu4KPagedLookup(&owner, 0x100000, &desc_owner) ==
                             ArmSmmu4KSuccess &&
                         desc_owner != 0 &&
                         ArmSmmu4KPagedTeardown(&guest) == ArmSmmu4KArgument);
        EXPECT_NAMED("owner_teardown_releases_shared_and_owned_pages",
                     ArmSmmu4KPagedTeardown(&owner) == ArmSmmu4KSuccess &&
                         owner.prepared == 0 && owner.counters.table_pages == 0 &&
                         g_mock.live_count == 0 && g_mock.release_bad == 0 &&
                         g_mock.publish_bad == 0);
    }
    {
        ArmSmmu4KPagedSpace owner = {0};
        ArmSmmu4KPagedSpace guest = {0};
        ArmSmmu4KPagedReservation reservation = {0};
        ArmSmmu4KPagedPlan plan;
        uint64_t shared = 0;
        uint64_t shared_again = 0;
        uint64_t retired[4];
        uint64_t desc = 0;

        mock_reset();
        EXPECT_NAMED("share_allocates_pins_empty_slot",
                     init_space_bits(&owner, 39, 32, 0, 0) == ArmSmmu4KSuccess &&
                         ArmSmmu4KPagedShare(&owner, 0, &shared) == ArmSmmu4KSuccess &&
                         shared != 0 && (shared & (PAGE_BYTES - 1u)) == 0 &&
                         owner.root[0] == (shared | UINT64_C(3)) &&
                         (owner.pinned[0] & UINT64_C(1)) != 0 &&
                         owner.counters.table_pages == 2 &&
                         owner.counters.published_pages == 3 &&
                         owner.generation == 1 && g_mock.live_count == 2 &&
                         g_mock.publish_calls == 3);
        EXPECT_NAMED("share_is_idempotent_on_pinned_slot",
                     ArmSmmu4KPagedShare(&owner, 0, &shared_again) == ArmSmmu4KSuccess &&
                         shared_again == shared && owner.generation == 1 &&
                         g_mock.live_count == 2);
        EXPECT_NAMED("share_rejects_bad_index_and_null_output",
                     ArmSmmu4KPagedShare(&owner, 512, &shared_again) ==
                             ArmSmmu4KArgument &&
                         ArmSmmu4KPagedShare(&owner, 0, NULL) == ArmSmmu4KArgument &&
                         shared_again == 0 && g_mock.live_count == 2);
        EXPECT_NAMED("shared_slot_map_uses_shared_table",
                     ArmSmmu4KPagedReserve(&owner, 1, &reservation) == ArmSmmu4KSuccess &&
                         map_range(&owner, &reservation, 0x100000, PAGE_BYTES, 0x20000000, &rw,
                                   &plan) == ArmSmmu4KSuccess &&
                         plan.tables_new == 1 && owner.counters.table_pages == 3 &&
                         g_mock.live_count == 3);
        EXPECT_NAMED("guest_occupied_slot_link_overlap_rejected",
                     init_space_bits(&guest, 39, 32, 0, 0) == ArmSmmu4KSuccess &&
                         ArmSmmu4KPagedReserve(&guest, 2, &reservation) ==
                             ArmSmmu4KSuccess &&
                         map_range(&guest, &reservation, 0x40000000, PAGE_BYTES, 0x20001000,
                                   &rw, &plan) == ArmSmmu4KSuccess &&
                         guest.counters.table_pages == 3 &&
                         ArmSmmu4KPagedLinkShared(&guest, 1, shared) == ArmSmmu4KOverlap);
        EXPECT_NAMED("link_shared_rejects_bad_table_arguments",
                     ArmSmmu4KPagedLinkShared(&guest, 0, shared + 1) ==
                             ArmSmmu4KArgument &&
                         ArmSmmu4KPagedLinkShared(&guest, 512, shared) ==
                             ArmSmmu4KArgument &&
                         ArmSmmu4KPagedLinkShared(&guest, 0, UINT64_C(1) << 32) ==
                             ArmSmmu4KBadRange &&
                         ArmSmmu4KPagedLinkShared(&guest, 0, 0x30000000) ==
                             ArmSmmu4KBadRange);
        EXPECT_NAMED("pinned_shared_table_not_retired_by_unmap",
                     ArmSmmu4KPagedUnmap(&owner, 0x100000, PAGE_BYTES, &rw, retired, 4,
                                         &plan) == ArmSmmu4KSuccess &&
                         plan.kind == ArmSmmu4KPagedTlbAsid && plan.walk == 1 &&
                         plan.retired == 1 && plan.kept_empty == 0 &&
                         owner.counters.table_pages == 2 &&
                         g_mock.live_count == 6);
        ArmSmmu4KPagedRelease(&owner, retired, plan.retired);
        EXPECT_NAMED("pinned_shared_table_survives_trim",
                     g_mock.live_count == 5 &&
                         ArmSmmu4KPagedTrim(&owner, retired, 4, &plan) == ArmSmmu4KSuccess &&
                         plan.retired == 0 && plan.walk == 0 &&
                         owner.counters.table_pages == 2 &&
                         ArmSmmu4KPagedLookup(&owner, 0x100000, &desc) ==
                             ArmSmmu4KSuccess &&
                         desc == 0 && g_mock.live_count == 5);
        EXPECT_NAMED("shared_scenario_teardown_zero_live_pages",
                     ArmSmmu4KPagedTeardown(&guest) == ArmSmmu4KSuccess &&
                         g_mock.live_count == 2 &&
                         ArmSmmu4KPagedTeardown(&owner) == ArmSmmu4KSuccess &&
                         owner.counters.table_pages == 0 &&
                         g_mock.live_count == 0 && g_mock.release_bad == 0 &&
                         g_mock.publish_bad == 0);
    }
}

int main(void)
{
    test_init_validation();
    test_reserve_and_map_paths();
    test_map_validation_and_malformed_runs();
    test_leaf_attribute_encoding();
    test_unmap_trim_and_tlb_plans();
    test_shared_subtree_and_teardown();
    if (g_failures == 0) {
        printf("arm_smmu4k_paged: ok (%d checks)\n", g_checks);
        return 0;
    }
    fprintf(stderr, "arm_smmu4k_paged: %d/%d checks failed\n", g_failures, g_checks);
    return 1;
}
