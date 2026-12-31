/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host contract tests for the self-written IOVA interval allocator and the
 * thin ArmSmmu4KPaged bridge (drivers/soc/sm8150/gpu-core/src/sm8150_gpu_iova.c).
 *
 * Named checks map to source mutations in tests/test_gpu_iova_bridge.py:
 *   alloc_aligns_up_within_region: align_up of the region start;
 *   alloc_exact_window_fill_allowed: window_end boundary (end == window_end ok);
 *   free_merges_adjacent_regions: adjacent free-region merge on release;
 *   alloc_capacity_failure_preserves_state: Capacity refusal must not mutate;
 *   alloc_rejects_overflow_and_window_bounds: aligned + bytes overflow check;
 *   bridge_map_malformed_run_returns_iova: map failure returns the IOVA;
 *   bridge_map_malformed_run_returns_reserved_pages: map failure cancels pages;
 *   bridge_unmap_mismatch_keeps_iova: unmap failure must not free the IOVA.
 */
#include "sm8150_gpu_iova.h"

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
#define POOL_PAGES 128
#define POOL_BASE UINT64_C(0x10000000)
#define PA_MASK UINT64_C(0x0000fffffffff000)
#define SPACE_START UINT64_C(0x200000)
#define SPACE_END UINT64_C(0x800000)
#define WIN_START UINT64_C(0x200000)
#define WIN_END UINT64_C(0x400000)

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
    int publish_budget;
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

static ArmSmmu4KStatus init_space(ArmSmmu4KPagedSpace *space, unsigned input_bits,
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

static ArmSmmu4KStatus direct_map(ArmSmmu4KPagedSpace *space, uint64_t iova,
                                  uint64_t bytes, uint64_t physical,
                                  const ArmSmmu4KPagedAttrs *attrs,
                                  ArmSmmu4KPagedPlan *plan)
{
    ArmSmmu4KPagedReservation reservation = {0};
    ArmSmmu4KPagedRuns runs;
    RunCtx run;
    size_t need = 0;
    ArmSmmu4KStatus status;

    run.base = physical;
    run.length = bytes;
    run.bad_offset = UINT64_MAX;
    run.calls = 0;
    runs.cookie = &run;
    runs.run = mock_run;
    status = ArmSmmu4KPagedNeed(space, iova, bytes, &need);
    if (status != ArmSmmu4KSuccess) {
        return status;
    }
    status = ArmSmmu4KPagedReserve(space, need, &reservation);
    if (status != ArmSmmu4KSuccess) {
        ArmSmmu4KPagedCancel(space, &reservation);
        return status;
    }
    status = ArmSmmu4KPagedMap(space, &reservation, iova, bytes, &runs, attrs, plan);
    ArmSmmu4KPagedCancel(space, &reservation);
    return status;
}

static void test_allocator_init(void)
{
    struct sm8150_gpu_iova_alloc a;
    struct sm8150_gpu_iova_region regions[4];
    struct sm8150_gpu_iova_region used[4];

    EXPECT_NAMED("init_rejects_null_context",
                 sm8150_gpu_iova_init(NULL, WIN_START, WIN_END, PAGE_BYTES, regions, 4,
                                      used, 4) == ArmSmmu4KArgument);
    EXPECT_NAMED("init_rejects_inverted_or_unaligned_window",
                 sm8150_gpu_iova_init(&a, WIN_END, WIN_START, PAGE_BYTES, regions, 4,
                                      used, 4) == ArmSmmu4KBadRange &&
                     !a.ready &&
                     sm8150_gpu_iova_init(&a, WIN_START, WIN_START, PAGE_BYTES, regions,
                                          4, used, 4) == ArmSmmu4KBadRange &&
                     !a.ready &&
                     sm8150_gpu_iova_init(&a, WIN_START + 1u, WIN_END, PAGE_BYTES,
                                          regions, 4, used, 4) == ArmSmmu4KBadRange &&
                     !a.ready &&
                     sm8150_gpu_iova_init(&a, WIN_START, WIN_END + 1u, PAGE_BYTES,
                                          regions, 4, used, 4) == ArmSmmu4KBadRange &&
                     !a.ready);
    EXPECT_NAMED("init_rejects_bad_align",
                 sm8150_gpu_iova_init(&a, WIN_START, WIN_END, 0, regions, 4, used, 4) ==
                         ArmSmmu4KArgument &&
                     !a.ready &&
                     sm8150_gpu_iova_init(&a, WIN_START, WIN_END, 2048, regions, 4, used,
                                          4) == ArmSmmu4KArgument &&
                     !a.ready &&
                     sm8150_gpu_iova_init(&a, WIN_START, WIN_END, 0x3000, regions, 4, used,
                                          4) == ArmSmmu4KArgument &&
                     !a.ready);
    EXPECT_NAMED("init_rejects_null_arrays_and_zero_capacity",
                 sm8150_gpu_iova_init(&a, WIN_START, WIN_END, PAGE_BYTES, NULL, 4, used,
                                      4) == ArmSmmu4KArgument &&
                     !a.ready &&
                     sm8150_gpu_iova_init(&a, WIN_START, WIN_END, PAGE_BYTES, regions, 0,
                                          used, 4) == ArmSmmu4KArgument &&
                     !a.ready &&
                     sm8150_gpu_iova_init(&a, WIN_START, WIN_END, PAGE_BYTES, regions, 4,
                                          NULL, 4) == ArmSmmu4KArgument &&
                     !a.ready &&
                     sm8150_gpu_iova_init(&a, WIN_START, WIN_END, PAGE_BYTES, regions, 4,
                                          used, 0) == ArmSmmu4KArgument &&
                     !a.ready);
    EXPECT_NAMED("init_sets_single_free_region",
                 sm8150_gpu_iova_init(&a, WIN_START, WIN_END, PAGE_BYTES, regions, 4,
                                      used, 4) == ArmSmmu4KSuccess &&
                     a.ready && a.count == 1 && a.used_count == 0 &&
                     a.regions[0].start == WIN_START &&
                     a.regions[0].bytes == WIN_END - WIN_START &&
                     sm8150_gpu_iova_allocated_bytes(&a) == 0 &&
                     sm8150_gpu_iova_free_bytes(&a) == WIN_END - WIN_START &&
                     sm8150_gpu_iova_free_regions(&a) == 1 &&
                     !sm8150_gpu_iova_owns_range(&a, WIN_START, PAGE_BYTES));
}

static void test_allocator_alloc_free(void)
{
    struct sm8150_gpu_iova_alloc a;
    struct sm8150_gpu_iova_region regions[8];
    struct sm8150_gpu_iova_region used[8];
    uint64_t iova = 0;
    uint64_t a_addr = 0;
    uint64_t b_addr = 0;
    uint64_t c_addr = 0;

    {
        struct sm8150_gpu_iova_alloc zeroed = {0};

        EXPECT_NAMED("uninitialized_context_rejects_operations",
                     sm8150_gpu_iova_alloc_range(&zeroed, PAGE_BYTES, &iova) ==
                             ArmSmmu4KStateMismatch &&
                         sm8150_gpu_iova_free_range(&zeroed, WIN_START, PAGE_BYTES) ==
                             ArmSmmu4KStateMismatch &&
                         sm8150_gpu_iova_allocated_bytes(&zeroed) == 0 &&
                         sm8150_gpu_iova_free_bytes(&zeroed) == 0 &&
                         sm8150_gpu_iova_free_regions(&zeroed) == 0 &&
                         !sm8150_gpu_iova_owns_range(&zeroed, WIN_START, PAGE_BYTES));
    }
    {
        uint64_t base = UINT64_C(0x200000);
        uint64_t end = base + 8u * PAGE_BYTES;

        EXPECT_NAMED("allocator_setup_basic",
                     sm8150_gpu_iova_init(&a, base, end, PAGE_BYTES, regions, 8, used, 8) ==
                         ArmSmmu4KSuccess);
        EXPECT_NAMED("alloc_rejects_bad_arguments",
                     sm8150_gpu_iova_alloc_range(NULL, PAGE_BYTES, &iova) ==
                             ArmSmmu4KArgument &&
                         sm8150_gpu_iova_alloc_range(&a, PAGE_BYTES, NULL) ==
                             ArmSmmu4KArgument &&
                         sm8150_gpu_iova_alloc_range(&a, 0, &iova) == ArmSmmu4KArgument &&
                         sm8150_gpu_iova_alloc_range(&a, 1, &iova) == ArmSmmu4KArgument &&
                         sm8150_gpu_iova_alloc_range(&a, PAGE_BYTES + 1u, &iova) ==
                             ArmSmmu4KArgument &&
                         sm8150_gpu_iova_allocated_bytes(&a) == 0 &&
                         sm8150_gpu_iova_free_regions(&a) == 1);
        EXPECT_NAMED("alloc_sequential_ascending_no_overlap",
                     sm8150_gpu_iova_alloc_range(&a, PAGE_BYTES, &a_addr) ==
                             ArmSmmu4KSuccess &&
                         a_addr == base &&
                         sm8150_gpu_iova_alloc_range(&a, 2u * PAGE_BYTES, &b_addr) ==
                             ArmSmmu4KSuccess &&
                         b_addr == base + PAGE_BYTES &&
                         sm8150_gpu_iova_alloc_range(&a, PAGE_BYTES, &c_addr) ==
                             ArmSmmu4KSuccess &&
                         c_addr == base + 3u * PAGE_BYTES &&
                         a_addr + PAGE_BYTES <= b_addr &&
                         b_addr + 2u * PAGE_BYTES <= c_addr &&
                         sm8150_gpu_iova_owns_range(&a, a_addr, PAGE_BYTES) &&
                         sm8150_gpu_iova_owns_range(&a, b_addr, 2u * PAGE_BYTES) &&
                         sm8150_gpu_iova_owns_range(&a, c_addr, PAGE_BYTES) &&
                         sm8150_gpu_iova_allocated_bytes(&a) == 4u * PAGE_BYTES &&
                         sm8150_gpu_iova_free_bytes(&a) == 4u * PAGE_BYTES &&
                         sm8150_gpu_iova_free_regions(&a) == 1);
        EXPECT_NAMED("alloc_first_fit_reuses_lowest_hole",
                     sm8150_gpu_iova_free_range(&a, b_addr, 2u * PAGE_BYTES) ==
                             ArmSmmu4KSuccess &&
                         sm8150_gpu_iova_free_regions(&a) == 2 &&
                         sm8150_gpu_iova_alloc_range(&a, PAGE_BYTES, &iova) ==
                             ArmSmmu4KSuccess &&
                         iova == b_addr &&
                         sm8150_gpu_iova_free_range(&a, iova, PAGE_BYTES) ==
                             ArmSmmu4KSuccess &&
                         sm8150_gpu_iova_alloc_range(&a, 2u * PAGE_BYTES, &iova) ==
                             ArmSmmu4KSuccess &&
                         iova == b_addr &&
                         sm8150_gpu_iova_free_range(&a, iova, 2u * PAGE_BYTES) ==
                             ArmSmmu4KSuccess &&
                         sm8150_gpu_iova_free_regions(&a) == 2);
        EXPECT_NAMED("free_rejects_invalid_and_mismatch",
                     sm8150_gpu_iova_free_range(NULL, base, PAGE_BYTES) ==
                             ArmSmmu4KArgument &&
                         sm8150_gpu_iova_free_range(&a, base, 0) == ArmSmmu4KArgument &&
                         sm8150_gpu_iova_free_range(&a, base + 1u, PAGE_BYTES) ==
                             ArmSmmu4KArgument &&
                         sm8150_gpu_iova_free_range(&a, base, PAGE_BYTES - 1u) ==
                             ArmSmmu4KArgument &&
                         sm8150_gpu_iova_free_range(&a, base - PAGE_BYTES, PAGE_BYTES) ==
                             ArmSmmu4KBadRange &&
                         sm8150_gpu_iova_free_range(&a, end, PAGE_BYTES) ==
                             ArmSmmu4KBadRange &&
                         sm8150_gpu_iova_free_range(&a, end - PAGE_BYTES,
                                                    2u * PAGE_BYTES) == ArmSmmu4KBadRange &&
                         sm8150_gpu_iova_free_range(&a, a_addr, 2u * PAGE_BYTES) ==
                             ArmSmmu4KStateMismatch &&
                         sm8150_gpu_iova_free_range(&a, a_addr,
                                                    2u * PAGE_BYTES) ==
                             ArmSmmu4KStateMismatch &&
                         sm8150_gpu_iova_owns_range(&a, a_addr, PAGE_BYTES) &&
                         sm8150_gpu_iova_owns_range(&a, c_addr, PAGE_BYTES) &&
                         sm8150_gpu_iova_allocated_bytes(&a) == 2u * PAGE_BYTES &&
                         sm8150_gpu_iova_free_regions(&a) == 2);
        EXPECT_NAMED("free_duplicate_rejected_without_change",
                     sm8150_gpu_iova_free_range(&a, a_addr, PAGE_BYTES) ==
                             ArmSmmu4KSuccess &&
                         !sm8150_gpu_iova_owns_range(&a, a_addr, PAGE_BYTES) &&
                         sm8150_gpu_iova_free_range(&a, a_addr, PAGE_BYTES) ==
                             ArmSmmu4KStateMismatch &&
                         sm8150_gpu_iova_allocated_bytes(&a) == PAGE_BYTES &&
                         sm8150_gpu_iova_owns_range(&a, c_addr, PAGE_BYTES));
        EXPECT_NAMED("free_merges_adjacent_regions",
                     sm8150_gpu_iova_free_range(&a, c_addr, PAGE_BYTES) ==
                             ArmSmmu4KSuccess &&
                         sm8150_gpu_iova_free_regions(&a) == 1 &&
                         sm8150_gpu_iova_allocated_bytes(&a) == 0 &&
                         sm8150_gpu_iova_free_bytes(&a) == end - base &&
                         a.regions[0].start == base &&
                         a.regions[0].bytes == end - base &&
                         sm8150_gpu_iova_alloc_range(&a, end - base, &iova) ==
                             ArmSmmu4KSuccess &&
                         iova == base &&
                         sm8150_gpu_iova_free_regions(&a) == 0 &&
                         sm8150_gpu_iova_free_range(&a, iova, end - base) ==
                             ArmSmmu4KSuccess &&
                         sm8150_gpu_iova_free_regions(&a) == 1);
    }
    {
        uint64_t base = UINT64_C(0x200000);
        uint64_t end = base + 4u * PAGE_BYTES;
        uint64_t a1 = 0;
        uint64_t a2 = 0;
        uint64_t a3 = 0;

        EXPECT_NAMED("free_merges_both_neighbors_and_window_edges",
                     sm8150_gpu_iova_init(&a, base, end, PAGE_BYTES, regions, 8, used, 8) ==
                             ArmSmmu4KSuccess &&
                         sm8150_gpu_iova_alloc_range(&a, PAGE_BYTES, &a1) ==
                             ArmSmmu4KSuccess &&
                         sm8150_gpu_iova_alloc_range(&a, PAGE_BYTES, &a2) ==
                             ArmSmmu4KSuccess &&
                         sm8150_gpu_iova_alloc_range(&a, PAGE_BYTES, &a3) ==
                             ArmSmmu4KSuccess &&
                         a1 == base && a2 == base + PAGE_BYTES &&
                         a3 == base + 2u * PAGE_BYTES &&
                         sm8150_gpu_iova_free_range(&a, a2, PAGE_BYTES) ==
                             ArmSmmu4KSuccess &&
                         sm8150_gpu_iova_free_regions(&a) == 2 &&
                         sm8150_gpu_iova_free_range(&a, a3, PAGE_BYTES) ==
                             ArmSmmu4KSuccess &&
                         sm8150_gpu_iova_free_regions(&a) == 1 &&
                         sm8150_gpu_iova_free_range(&a, a1, PAGE_BYTES) ==
                             ArmSmmu4KSuccess &&
                         sm8150_gpu_iova_free_regions(&a) == 1 &&
                         a.regions[0].start == base &&
                         a.regions[0].bytes == end - base &&
                         sm8150_gpu_iova_allocated_bytes(&a) == 0);
    }
}

static void test_allocator_align_capacity_and_bounds(void)
{
    struct sm8150_gpu_iova_alloc a;
    struct sm8150_gpu_iova_region regions[8];
    struct sm8150_gpu_iova_region used[8];
    uint64_t iova = 0;
    uint64_t iova1 = 0;
    uint64_t iova2 = 0;
    uint64_t iova3 = 0;

    {
        uint64_t base = UINT64_C(0x200000);
        uint64_t end = base + 16u * PAGE_BYTES;

        EXPECT_NAMED("alloc_aligns_up_within_region",
                     sm8150_gpu_iova_init(&a, base, end, 2u * PAGE_BYTES, regions, 8, used,
                                          8) == ArmSmmu4KSuccess &&
                         sm8150_gpu_iova_alloc_range(&a, PAGE_BYTES, &iova1) ==
                             ArmSmmu4KSuccess &&
                         iova1 == base &&
                         sm8150_gpu_iova_alloc_range(&a, PAGE_BYTES, &iova2) ==
                             ArmSmmu4KSuccess &&
                         iova2 == base + 2u * PAGE_BYTES &&
                         sm8150_gpu_iova_free_regions(&a) == 2 &&
                         a.regions[0].start == base + PAGE_BYTES &&
                         a.regions[0].bytes == PAGE_BYTES &&
                         a.regions[1].start == base + 3u * PAGE_BYTES &&
                         sm8150_gpu_iova_owns_range(&a, iova2, PAGE_BYTES) &&
                         sm8150_gpu_iova_alloc_range(&a, PAGE_BYTES, &iova3) ==
                             ArmSmmu4KSuccess &&
                         iova3 == base + 4u * PAGE_BYTES &&
                         sm8150_gpu_iova_allocated_bytes(&a) == 3u * PAGE_BYTES);
    }
    {
        uint64_t base = UINT64_C(0x200000);
        uint64_t end = base + 16u * PAGE_BYTES;
        uint64_t snapshot_start;
        uint64_t snapshot_bytes;
        uint64_t sentinel = UINT64_C(0x12345678);

        EXPECT_NAMED("alloc_capacity_setup",
                     sm8150_gpu_iova_init(&a, base, end, 2u * PAGE_BYTES, regions, 2, used,
                                          8) == ArmSmmu4KSuccess &&
                         sm8150_gpu_iova_alloc_range(&a, PAGE_BYTES, &iova1) ==
                             ArmSmmu4KSuccess &&
                         sm8150_gpu_iova_alloc_range(&a, PAGE_BYTES, &iova2) ==
                             ArmSmmu4KSuccess &&
                         sm8150_gpu_iova_free_regions(&a) == 2 &&
                         iova1 == base && iova2 == base + 2u * PAGE_BYTES);
        snapshot_start = a.regions[0].start;
        snapshot_bytes = a.regions[0].bytes;
        iova = sentinel;
        EXPECT_NAMED("alloc_capacity_failure_preserves_state",
                     sm8150_gpu_iova_alloc_range(&a, PAGE_BYTES, &iova) ==
                             ArmSmmu4KCapacity &&
                         iova == sentinel && a.count == 2 &&
                         a.regions[0].start == snapshot_start &&
                         a.regions[0].bytes == snapshot_bytes &&
                         a.regions[1].start == base + 3u * PAGE_BYTES &&
                         a.regions[1].bytes == end - (base + 3u * PAGE_BYTES) &&
                         a.allocated_bytes == 2u * PAGE_BYTES &&
                         a.used_count == 2 &&
                         sm8150_gpu_iova_owns_range(&a, iova1, PAGE_BYTES) &&
                         sm8150_gpu_iova_owns_range(&a, iova2, PAGE_BYTES) &&
                         !sm8150_gpu_iova_owns_range(&a, base + 4u * PAGE_BYTES,
                                                     PAGE_BYTES));
    }
    {
        uint64_t base = UINT64_C(0x200000);
        uint64_t end = base + 4u * PAGE_BYTES;
        uint64_t sentinel = UINT64_C(0x55);

        EXPECT_NAMED("alloc_used_capacity_failure_preserves_state",
                     sm8150_gpu_iova_init(&a, base, end, PAGE_BYTES, regions, 8, used, 1) ==
                             ArmSmmu4KSuccess &&
                         sm8150_gpu_iova_alloc_range(&a, PAGE_BYTES, &iova1) ==
                             ArmSmmu4KSuccess &&
                         iova1 == base &&
                         (iova = sentinel,
                          sm8150_gpu_iova_alloc_range(&a, PAGE_BYTES, &iova) ==
                              ArmSmmu4KCapacity) &&
                         iova == sentinel && a.count == 1 &&
                         a.regions[0].start == base + PAGE_BYTES &&
                         a.regions[0].bytes == end - (base + PAGE_BYTES) &&
                         a.used_count == 1 && a.allocated_bytes == PAGE_BYTES);
    }
    {
        uint64_t base = UINT64_C(0x200000);
        uint64_t end = base + 8u * PAGE_BYTES;

        EXPECT_NAMED("alloc_rejects_overflow_and_window_bounds",
                     sm8150_gpu_iova_init(&a, base, end, PAGE_BYTES, regions, 8, used, 8) ==
                             ArmSmmu4KSuccess &&
                         sm8150_gpu_iova_alloc_range(&a, 9u * PAGE_BYTES, &iova) ==
                             ArmSmmu4KBadRange &&
                         sm8150_gpu_iova_alloc_range(&a, UINT64_MAX & ~(PAGE_BYTES - 1u),
                                                     &iova) == ArmSmmu4KBadRange &&
                         a.count == 1 && a.allocated_bytes == 0);
        EXPECT_NAMED("alloc_exact_window_fill_allowed",
                     sm8150_gpu_iova_alloc_range(&a, end - base, &iova) ==
                             ArmSmmu4KSuccess &&
                         iova == base && a.count == 0 &&
                         sm8150_gpu_iova_allocated_bytes(&a) == end - base &&
                         sm8150_gpu_iova_free_bytes(&a) == 0 &&
                         sm8150_gpu_iova_alloc_range(&a, PAGE_BYTES, &iova) ==
                             ArmSmmu4KCapacity &&
                         sm8150_gpu_iova_free_range(&a, base, end - base) ==
                             ArmSmmu4KSuccess &&
                         a.count == 1 && sm8150_gpu_iova_free_bytes(&a) == end - base);
    }
    {
        uint64_t base = UINT64_C(0xFFFFFFFFFFF00000);
        uint64_t end = UINT64_C(0xFFFFFFFFFFFFF000);
        uint64_t span = end - base;
        uint64_t first = 0;

        EXPECT_NAMED("alloc_rejects_aligned_end_overflow",
                     sm8150_gpu_iova_init(&a, base, end, PAGE_BYTES, regions, 8, used, 8) ==
                             ArmSmmu4KSuccess &&
                         sm8150_gpu_iova_alloc_range(&a, PAGE_BYTES, &first) ==
                             ArmSmmu4KSuccess &&
                         first == base &&
                         sm8150_gpu_iova_alloc_range(&a, span, &iova) ==
                             ArmSmmu4KBadRange &&
                         a.count == 1 &&
                         a.regions[0].start == base + PAGE_BYTES &&
                         a.regions[0].bytes == span - PAGE_BYTES &&
                         a.allocated_bytes == PAGE_BYTES &&
                         sm8150_gpu_iova_owns_range(&a, first, PAGE_BYTES) &&
                         sm8150_gpu_iova_free_range(&a, first, PAGE_BYTES) ==
                             ArmSmmu4KSuccess &&
                         a.count == 1 && a.regions[0].start == base &&
                         a.regions[0].bytes == span);
    }
}

static void test_bridge_init_and_validation(void)
{
    ArmSmmu4KPagedSpace space = {0};
    ArmSmmu4KPagedSpace wide = {0};
    struct sm8150_gpu_iova_alloc alloc;
    struct sm8150_gpu_iova_region regions[8];
    struct sm8150_gpu_iova_region used[8];
    struct sm8150_gpu_iova_alloc bad_alloc = {0};
    struct sm8150_gpu_iova_bridge bridge;
    struct sm8150_gpu_iova_bridge bad_bridge = {0};

    mock_reset();
    EXPECT_NAMED("bridge_init_setup",
                 init_space(&space, 32, 32, SPACE_START, SPACE_END) ==
                         ArmSmmu4KSuccess &&
                     sm8150_gpu_iova_init(&alloc, WIN_START, WIN_END, PAGE_BYTES, regions,
                                          8, used, 8) == ArmSmmu4KSuccess);
    EXPECT_NAMED("bridge_init_rejects_null_and_unprepared",
                 sm8150_gpu_iova_bridge_init(NULL, &space, &alloc) ==
                         ArmSmmu4KArgument &&
                     sm8150_gpu_iova_bridge_init(&bridge, NULL, &alloc) ==
                         ArmSmmu4KArgument &&
                     sm8150_gpu_iova_bridge_init(&bridge, &space, NULL) ==
                         ArmSmmu4KArgument &&
                     sm8150_gpu_iova_bridge_init(&bridge, &space, &bad_alloc) ==
                         ArmSmmu4KArgument &&
                     sm8150_gpu_iova_bridge_init(&bridge, &wide, &alloc) ==
                         ArmSmmu4KArgument &&
                     bridge.space == NULL && bridge.alloc == NULL);
    EXPECT_NAMED("bridge_init_rejects_window_outside_space",
                 sm8150_gpu_iova_init(&alloc, SPACE_START - PAGE_BYTES, WIN_END, PAGE_BYTES,
                                      regions, 8, used, 8) == ArmSmmu4KSuccess &&
                     sm8150_gpu_iova_bridge_init(&bridge, &space, &alloc) ==
                         ArmSmmu4KBadRange &&
                     bridge.space == NULL && bridge.alloc == NULL &&
                     sm8150_gpu_iova_init(&alloc, WIN_START, SPACE_END + PAGE_BYTES,
                                          PAGE_BYTES, regions, 8, used, 8) ==
                         ArmSmmu4KSuccess &&
                     sm8150_gpu_iova_bridge_init(&bridge, &space, &alloc) ==
                         ArmSmmu4KBadRange &&
                     bridge.space == NULL && bridge.alloc == NULL);
    EXPECT_NAMED("bridge_init_accepts_window_inside_space",
                 sm8150_gpu_iova_init(&alloc, WIN_START, WIN_END, PAGE_BYTES, regions, 8,
                                      used, 8) == ArmSmmu4KSuccess &&
                     sm8150_gpu_iova_bridge_init(&bridge, &space, &alloc) ==
                         ArmSmmu4KSuccess &&
                     bridge.space == &space && bridge.alloc == &alloc);
    EXPECT_NAMED("bridge_init_whole_input_range_space",
                 init_space(&wide, 32, 32, 0, 0) == ArmSmmu4KSuccess &&
                     sm8150_gpu_iova_init(&alloc, UINT64_C(0x100000), UINT64_C(0x200000),
                                          PAGE_BYTES, regions, 8, used, 8) ==
                         ArmSmmu4KSuccess &&
                     sm8150_gpu_iova_bridge_init(&bridge, &wide, &alloc) ==
                         ArmSmmu4KSuccess &&
                     sm8150_gpu_iova_bridge_init(&bad_bridge, &wide, &alloc) ==
                         ArmSmmu4KSuccess);
    EXPECT_NAMED("bridge_init_cleanup",
                 ArmSmmu4KPagedTeardown(&wide) == ArmSmmu4KSuccess &&
                     ArmSmmu4KPagedTeardown(&space) == ArmSmmu4KSuccess &&
                     g_mock.live_count == 0 && g_mock.release_bad == 0);
}

static void test_bridge_map_unmap_roundtrip(void)
{
    ArmSmmu4KPagedSpace space = {0};
    struct sm8150_gpu_iova_alloc alloc;
    struct sm8150_gpu_iova_region regions[16];
    struct sm8150_gpu_iova_region used[16];
    struct sm8150_gpu_iova_bridge bridge;
    ArmSmmu4KPagedReservation reservation = {0};
    ArmSmmu4KPagedPlan plan;
    ArmSmmu4KPagedAttrs rw = make_attrs(ArmSmmu4KRead | ArmSmmu4KWrite, 1, 3);
    ArmSmmu4KPagedRuns runs;
    RunCtx run;
    uint64_t iova = 0;
    uint64_t reused = 0;
    uint64_t desc = 0;
    uint64_t retired[4] = {0, 0, 0, 0};
    unsigned cycle;
    int cycle_ok = 1;

    mock_reset();
    EXPECT_NAMED("bridge_roundtrip_setup",
                 init_space(&space, 32, 32, SPACE_START, SPACE_END) ==
                         ArmSmmu4KSuccess &&
                     sm8150_gpu_iova_init(&alloc, WIN_START, WIN_END, PAGE_BYTES, regions,
                                          16, used, 16) == ArmSmmu4KSuccess &&
                     sm8150_gpu_iova_bridge_init(&bridge, &space, &alloc) ==
                         ArmSmmu4KSuccess &&
                     g_mock.live_count == 1);
    run.base = UINT64_C(0x20000000);
    run.length = 2u * PAGE_BYTES;
    run.bad_offset = UINT64_MAX;
    run.calls = 0;
    runs.cookie = &run;
    runs.run = mock_run;
    EXPECT_NAMED("bridge_map_roundtrip_lookup",
                 sm8150_gpu_iova_map(&bridge, 2u * PAGE_BYTES, &runs, &rw, &reservation,
                                     &iova, &plan) == ArmSmmu4KSuccess &&
                     iova == WIN_START && reservation.pages == 0 &&
                     reservation.head == 0 && reservation.tail == 0 &&
                     sm8150_gpu_iova_owns_range(&alloc, iova, 2u * PAGE_BYTES) &&
                     sm8150_gpu_iova_allocated_bytes(&alloc) == 2u * PAGE_BYTES &&
                     plan.kind == ArmSmmu4KPagedTlbNone && plan.leaves == 2 &&
                     plan.tables_new == 2 && g_mock.live_count == 3 &&
                     ArmSmmu4KPagedLookup(&space, WIN_START, &desc) ==
                         ArmSmmu4KSuccess &&
                     desc == ArmSmmu4KPagedLeaf(&rw, UINT64_C(0x20000000)) &&
                     ArmSmmu4KPagedLookup(&space, WIN_START + PAGE_BYTES, &desc) ==
                         ArmSmmu4KSuccess &&
                     desc == ArmSmmu4KPagedLeaf(&rw, UINT64_C(0x20001000)));
    EXPECT_NAMED("bridge_unmap_roundtrip_releases_iova",
                 sm8150_gpu_iova_unmap(&bridge, WIN_START, 2u * PAGE_BYTES, &rw, retired, 4,
                                       &plan) == ArmSmmu4KSuccess &&
                     plan.leaves == 2 && plan.retired == 2 &&
                     !sm8150_gpu_iova_owns_range(&alloc, WIN_START, 2u * PAGE_BYTES) &&
                     sm8150_gpu_iova_allocated_bytes(&alloc) == 0 &&
                     sm8150_gpu_iova_free_bytes(&alloc) == WIN_END - WIN_START &&
                     sm8150_gpu_iova_free_regions(&alloc) == 1 &&
                     sm8150_gpu_iova_alloc_range(&alloc, 2u * PAGE_BYTES, &reused) ==
                         ArmSmmu4KSuccess &&
                     reused == WIN_START &&
                     sm8150_gpu_iova_free_range(&alloc, reused, 2u * PAGE_BYTES) ==
                         ArmSmmu4KSuccess &&
                     g_mock.live_count == 3);
    ArmSmmu4KPagedRelease(&space, retired, plan.retired);
    EXPECT_NAMED("bridge_release_after_simulated_tlbsync",
                 g_mock.live_count == 1 && space.counters.retired_pending == 0 &&
                     space.counters.released == 2 && g_mock.release_bad == 0 &&
                     g_mock.publish_bad == 0);
    for (cycle = 0; cycle < 3; cycle++) {
        run.base = UINT64_C(0x20000000) + (uint64_t)cycle * PAGE_BYTES;
        run.length = PAGE_BYTES;
        run.bad_offset = UINT64_MAX;
        run.calls = 0;
        iova = 0;
        if (sm8150_gpu_iova_map(&bridge, PAGE_BYTES, &runs, &rw, &reservation, &iova,
                                &plan) != ArmSmmu4KSuccess ||
            iova != WIN_START ||
            !sm8150_gpu_iova_owns_range(&alloc, iova, PAGE_BYTES)) {
            cycle_ok = 0;
            break;
        }
        if (sm8150_gpu_iova_unmap(&bridge, WIN_START, PAGE_BYTES, &rw, retired, 4,
                                  &plan) != ArmSmmu4KSuccess ||
            plan.retired != 2 ||
            sm8150_gpu_iova_owns_range(&alloc, iova, PAGE_BYTES)) {
            cycle_ok = 0;
            break;
        }
        ArmSmmu4KPagedRelease(&space, retired, plan.retired);
        if (g_mock.live_count != 1 || sm8150_gpu_iova_free_bytes(&alloc) !=
                                           WIN_END - WIN_START) {
            cycle_ok = 0;
            break;
        }
    }
    EXPECT_NAMED("bridge_map_unmap_cycles_no_leak",
                 cycle_ok && ArmSmmu4KPagedTeardown(&space) == ArmSmmu4KSuccess &&
                     g_mock.live_count == 0 && g_mock.release_bad == 0 &&
                     g_mock.publish_bad == 0);
}

static void test_bridge_map_failures(void)
{
    ArmSmmu4KPagedSpace space = {0};
    struct sm8150_gpu_iova_alloc alloc;
    struct sm8150_gpu_iova_region regions[16];
    struct sm8150_gpu_iova_region used[16];
    struct sm8150_gpu_iova_bridge bridge;
    struct sm8150_gpu_iova_bridge bad_bridge = {0};
    ArmSmmu4KPagedReservation reservation = {0};
    ArmSmmu4KPagedPlan plan;
    ArmSmmu4KPagedAttrs rw = make_attrs(ArmSmmu4KRead | ArmSmmu4KWrite, 1, 3);
    ArmSmmu4KPagedAttrs no_read = make_attrs(ArmSmmu4KWrite, 1, 3);
    ArmSmmu4KPagedRuns runs;
    RunCtx run;
    uint64_t iova = 0;
    uint64_t desc = 99;
    uint64_t retired[4] = {0, 0, 0, 0};

    mock_reset();
    EXPECT_NAMED("bridge_failure_setup",
                 init_space(&space, 32, 32, SPACE_START, SPACE_END) ==
                         ArmSmmu4KSuccess &&
                     sm8150_gpu_iova_init(&alloc, WIN_START, WIN_END, PAGE_BYTES, regions,
                                          16, used, 16) == ArmSmmu4KSuccess &&
                     sm8150_gpu_iova_bridge_init(&bridge, &space, &alloc) ==
                         ArmSmmu4KSuccess);
    run.base = UINT64_C(0x20000000);
    run.length = PAGE_BYTES;
    run.bad_offset = UINT64_MAX;
    run.calls = 0;
    runs.cookie = &run;
    runs.run = mock_run;
    {
        ArmSmmu4KPagedReservation busy = {0, 0, 1};

        EXPECT_NAMED("bridge_map_rejects_bad_arguments",
                     sm8150_gpu_iova_map(NULL, PAGE_BYTES, &runs, &rw, &reservation, &iova,
                                         &plan) == ArmSmmu4KArgument &&
                         sm8150_gpu_iova_map(&bad_bridge, PAGE_BYTES, &runs, &rw,
                                             &reservation, &iova, &plan) ==
                             ArmSmmu4KArgument &&
                         sm8150_gpu_iova_map(&bridge, 0, &runs, &rw, &reservation, &iova,
                                             &plan) == ArmSmmu4KArgument &&
                         sm8150_gpu_iova_map(&bridge, PAGE_BYTES + 1u, &runs, &rw,
                                             &reservation, &iova, &plan) ==
                             ArmSmmu4KArgument &&
                         sm8150_gpu_iova_map(&bridge, PAGE_BYTES, NULL, &rw, &reservation,
                                             &iova, &plan) == ArmSmmu4KArgument &&
                         sm8150_gpu_iova_map(&bridge, PAGE_BYTES, &runs, NULL, &reservation,
                                             &iova, &plan) == ArmSmmu4KArgument &&
                         sm8150_gpu_iova_map(&bridge, PAGE_BYTES, &runs, &rw, NULL, &iova,
                                             &plan) == ArmSmmu4KArgument &&
                         sm8150_gpu_iova_map(&bridge, PAGE_BYTES, &runs, &rw, &reservation,
                                             NULL, &plan) == ArmSmmu4KArgument &&
                         sm8150_gpu_iova_map(&bridge, PAGE_BYTES, &runs, &rw, &reservation,
                                             &iova, NULL) == ArmSmmu4KArgument &&
                         sm8150_gpu_iova_map(&bridge, PAGE_BYTES, &runs, &rw, &busy, &iova,
                                             &plan) == ArmSmmu4KArgument &&
                         sm8150_gpu_iova_allocated_bytes(&alloc) == 0 &&
                         sm8150_gpu_iova_free_regions(&alloc) == 1 &&
                         g_mock.live_count == 1);
    }
    EXPECT_NAMED("bridge_map_invalid_attrs_rolls_back",
                 sm8150_gpu_iova_map(&bridge, PAGE_BYTES, &runs, &no_read, &reservation,
                                     &iova, &plan) == ArmSmmu4KBadRange &&
                     reservation.pages == 0 && reservation.head == 0 &&
                     reservation.tail == 0 &&
                     !sm8150_gpu_iova_owns_range(&alloc, WIN_START, PAGE_BYTES) &&
                     sm8150_gpu_iova_allocated_bytes(&alloc) == 0 &&
                     sm8150_gpu_iova_free_bytes(&alloc) == WIN_END - WIN_START &&
                     sm8150_gpu_iova_free_regions(&alloc) == 1 &&
                     g_mock.live_count == 1 &&
                     ArmSmmu4KPagedLookup(&space, WIN_START, &desc) ==
                         ArmSmmu4KSuccess &&
                     desc == 0);
    {
        ArmSmmu4KPagedReservation external = {0};
        ArmSmmu4KPagedPlan external_plan;
        size_t need = 0;

        EXPECT_NAMED("bridge_map_need_failure_setup",
                     ArmSmmu4KPagedNeed(&space, WIN_START, PAGE_BYTES, &need) ==
                             ArmSmmu4KSuccess &&
                         ArmSmmu4KPagedReserve(&space, need, &external) ==
                             ArmSmmu4KSuccess &&
                         ArmSmmu4KPagedMap(&space, &external, WIN_START, PAGE_BYTES, &runs,
                                           &rw, &external_plan) == ArmSmmu4KSuccess &&
                         g_mock.live_count == 3);
        iova = UINT64_C(0xdead);
        EXPECT_NAMED("bridge_map_need_failure_releases_iova",
                     sm8150_gpu_iova_map(&bridge, PAGE_BYTES, &runs, &rw, &reservation,
                                         &iova, &plan) == ArmSmmu4KOverlap &&
                     reservation.pages == 0 &&
                     !sm8150_gpu_iova_owns_range(&alloc, WIN_START, PAGE_BYTES) &&
                     sm8150_gpu_iova_allocated_bytes(&alloc) == 0 &&
                     sm8150_gpu_iova_free_bytes(&alloc) == WIN_END - WIN_START &&
                     sm8150_gpu_iova_free_regions(&alloc) == 1 &&
                     g_mock.live_count == 3);
        {
            ArmSmmu4KStatus unmap_status;

            unmap_status = ArmSmmu4KPagedUnmap(&space, WIN_START, PAGE_BYTES, NULL,
                                               retired, 4, &external_plan);
            if (unmap_status == ArmSmmu4KSuccess) {
                ArmSmmu4KPagedRelease(&space, retired, external_plan.retired);
            }
            EXPECT_NAMED("bridge_map_need_failure_cleanup",
                         unmap_status == ArmSmmu4KSuccess &&
                             external_plan.retired == 2 &&
                             g_mock.live_count == 1);
        }
    }
    {
        ArmSmmu4KStatus status;
        int releases_before;
        bool ok;

        releases_before = g_mock.release_calls;
        g_mock.alloc_budget = 0;
        status = sm8150_gpu_iova_map(&bridge, PAGE_BYTES, &runs, &rw, &reservation, &iova,
                                     &plan);
        EXPECT_NAMED("bridge_map_reserve_failure_rolls_back_iova_and_pages",
                     status == ArmSmmu4KCapacity && reservation.pages == 0 &&
                         reservation.head == 0 && reservation.tail == 0 &&
                         !sm8150_gpu_iova_owns_range(&alloc, WIN_START, PAGE_BYTES) &&
                         sm8150_gpu_iova_allocated_bytes(&alloc) == 0 &&
                         sm8150_gpu_iova_free_bytes(&alloc) == WIN_END - WIN_START &&
                         sm8150_gpu_iova_free_regions(&alloc) == 1 &&
                         g_mock.live_count == 1 &&
                         g_mock.release_calls == releases_before);
        g_mock.alloc_budget = -1;
        ok = sm8150_gpu_iova_map(&bridge, PAGE_BYTES, &runs, &rw, &reservation, &iova,
                                 &plan) == ArmSmmu4KSuccess &&
             iova == WIN_START;
        if (ok) {
            ok = sm8150_gpu_iova_unmap(&bridge, WIN_START, PAGE_BYTES, &rw, retired, 4,
                                       &plan) == ArmSmmu4KSuccess;
        }
        if (ok) {
            ArmSmmu4KPagedRelease(&space, retired, plan.retired);
        }
        EXPECT_NAMED("bridge_map_after_reserve_failure_reuses_iova",
                     ok && g_mock.live_count == 1);
    }
    {
        RunCtx bad_run;

        bad_run.base = UINT64_C(0x20000001);
        bad_run.length = PAGE_BYTES;
        bad_run.bad_offset = UINT64_MAX;
        bad_run.calls = 0;
        runs.cookie = &bad_run;
        runs.run = mock_run;
        iova = 0;
        EXPECT_NAMED("bridge_map_malformed_run_returns_iova",
                     sm8150_gpu_iova_map(&bridge, PAGE_BYTES, &runs, &rw, &reservation,
                                         &iova, &plan) == ArmSmmu4KBadRange &&
                         plan.rolled_back == 1 &&
                         !sm8150_gpu_iova_owns_range(&alloc, WIN_START, PAGE_BYTES) &&
                         sm8150_gpu_iova_allocated_bytes(&alloc) == 0 &&
                         sm8150_gpu_iova_free_bytes(&alloc) == WIN_END - WIN_START &&
                         sm8150_gpu_iova_free_regions(&alloc) == 1);
        EXPECT_NAMED("bridge_map_malformed_run_returns_reserved_pages",
                     reservation.pages == 0 && reservation.head == 0 &&
                         reservation.tail == 0 && g_mock.live_count == 1 &&
                         space.poisoned == 0 && space.counters.leaves == 0 &&
                         ArmSmmu4KPagedLookup(&space, WIN_START, &desc) ==
                             ArmSmmu4KSuccess &&
                         desc == 0 && g_mock.release_bad == 0);
    }
    {
        RunCtx partial;

        partial.base = UINT64_C(0x20000000);
        partial.length = 2u * PAGE_BYTES;
        partial.bad_offset = PAGE_BYTES;
        partial.calls = 0;
        runs.cookie = &partial;
        runs.run = mock_run;
        iova = 0;
        EXPECT_NAMED("bridge_map_partial_run_rolls_back",
                     sm8150_gpu_iova_map(&bridge, 2u * PAGE_BYTES, &runs, &rw, &reservation,
                                         &iova, &plan) == ArmSmmu4KBadRange &&
                         plan.rolled_back == 1 &&
                         plan.kind == ArmSmmu4KPagedTlbAsid &&
                         reservation.pages == 0 && reservation.head == 0 &&
                         reservation.tail == 0 &&
                         !sm8150_gpu_iova_owns_range(&alloc, WIN_START,
                                                     2u * PAGE_BYTES) &&
                         sm8150_gpu_iova_allocated_bytes(&alloc) == 0 &&
                         sm8150_gpu_iova_free_regions(&alloc) == 1 &&
                         g_mock.live_count == 1 && space.counters.leaves == 0 &&
                         ArmSmmu4KPagedLookup(&space, WIN_START, &desc) ==
                             ArmSmmu4KSuccess &&
                         desc == 0 &&
                         ArmSmmu4KPagedLookup(&space, WIN_START + PAGE_BYTES, &desc) ==
                             ArmSmmu4KSuccess &&
                         desc == 0);
    }
    {
        RunCtx good;

        good.base = UINT64_C(0x20000000);
        good.length = 2u * PAGE_BYTES;
        good.bad_offset = UINT64_MAX;
        good.calls = 0;
        runs.cookie = &good;
        runs.run = mock_run;
        iova = 0;
        EXPECT_NAMED("bridge_map_after_failures_succeeds",
                     sm8150_gpu_iova_map(&bridge, 2u * PAGE_BYTES, &runs, &rw, &reservation,
                                         &iova, &plan) == ArmSmmu4KSuccess &&
                         iova == WIN_START && plan.leaves == 2 &&
                         sm8150_gpu_iova_owns_range(&alloc, WIN_START,
                                                    2u * PAGE_BYTES) &&
                         sm8150_gpu_iova_unmap(&bridge, WIN_START, 2u * PAGE_BYTES, &rw,
                                               retired, 4, &plan) == ArmSmmu4KSuccess &&
                         plan.retired == 2);
        ArmSmmu4KPagedRelease(&space, retired, plan.retired);
        EXPECT_NAMED("bridge_failure_cleanup",
                     ArmSmmu4KPagedTeardown(&space) == ArmSmmu4KSuccess &&
                         g_mock.live_count == 0 && g_mock.release_bad == 0 &&
                         g_mock.publish_bad == 0);
    }
}

static void test_bridge_unmap_paths(void)
{
    ArmSmmu4KPagedSpace space = {0};
    struct sm8150_gpu_iova_alloc alloc;
    struct sm8150_gpu_iova_region regions[16];
    struct sm8150_gpu_iova_region used[16];
    struct sm8150_gpu_iova_bridge bridge;
    struct sm8150_gpu_iova_bridge bad_bridge = {0};
    ArmSmmu4KPagedReservation reservation = {0};
    ArmSmmu4KPagedPlan plan;
    ArmSmmu4KPagedAttrs rw = make_attrs(ArmSmmu4KRead | ArmSmmu4KWrite, 1, 3);
    ArmSmmu4KPagedAttrs wrong = make_attrs(ArmSmmu4KRead | ArmSmmu4KWrite, 0, 3);
    ArmSmmu4KPagedRuns runs;
    RunCtx run;
    uint64_t iova = 0;
    uint64_t desc = 0;
    uint64_t retired[4] = {0, 0, 0, 0};

    mock_reset();
    EXPECT_NAMED("bridge_unmap_setup",
                 init_space(&space, 32, 32, SPACE_START, SPACE_END) ==
                         ArmSmmu4KSuccess &&
                     sm8150_gpu_iova_init(&alloc, WIN_START, WIN_END, PAGE_BYTES, regions,
                                          16, used, 16) == ArmSmmu4KSuccess &&
                     sm8150_gpu_iova_bridge_init(&bridge, &space, &alloc) ==
                         ArmSmmu4KSuccess);
    run.base = UINT64_C(0x20000000);
    run.length = 2u * PAGE_BYTES;
    run.bad_offset = UINT64_MAX;
    run.calls = 0;
    runs.cookie = &run;
    runs.run = mock_run;
    EXPECT_NAMED("bridge_unmap_setup_map",
                 sm8150_gpu_iova_map(&bridge, 2u * PAGE_BYTES, &runs, &rw, &reservation,
                                     &iova, &plan) == ArmSmmu4KSuccess &&
                     iova == WIN_START &&
                     sm8150_gpu_iova_owns_range(&alloc, WIN_START, 2u * PAGE_BYTES));
    EXPECT_NAMED("bridge_unmap_rejects_null_bridge",
                 sm8150_gpu_iova_unmap(NULL, WIN_START, 2u * PAGE_BYTES, &rw, retired, 4,
                                       &plan) == ArmSmmu4KArgument &&
                     sm8150_gpu_iova_unmap(&bad_bridge, WIN_START, 2u * PAGE_BYTES, &rw,
                                           retired, 4, &plan) == ArmSmmu4KArgument &&
                     sm8150_gpu_iova_unmap(&bridge, WIN_START, 2u * PAGE_BYTES, &rw,
                                           retired, 4, NULL) == ArmSmmu4KArgument &&
                     sm8150_gpu_iova_owns_range(&alloc, WIN_START, 2u * PAGE_BYTES));
    EXPECT_NAMED("bridge_unmap_mismatch_keeps_iova",
                 sm8150_gpu_iova_unmap(&bridge, WIN_START, 2u * PAGE_BYTES, &wrong, retired,
                                       4, &plan) == ArmSmmu4KStateMismatch &&
                     sm8150_gpu_iova_owns_range(&alloc, WIN_START, 2u * PAGE_BYTES) &&
                     sm8150_gpu_iova_allocated_bytes(&alloc) == 2u * PAGE_BYTES &&
                     sm8150_gpu_iova_free_bytes(&alloc) ==
                         WIN_END - WIN_START - 2u * PAGE_BYTES &&
                     ArmSmmu4KPagedLookup(&space, WIN_START, &desc) ==
                         ArmSmmu4KSuccess &&
                     desc == ArmSmmu4KPagedLeaf(&rw, UINT64_C(0x20000000)));
    EXPECT_NAMED("bridge_unmap_unmapped_range_keeps_iova",
                 sm8150_gpu_iova_unmap(&bridge, WIN_START + 2u * PAGE_BYTES, PAGE_BYTES,
                                       NULL, retired, 4, &plan) == ArmSmmu4KStateMismatch &&
                     sm8150_gpu_iova_owns_range(&alloc, WIN_START, 2u * PAGE_BYTES) &&
                     sm8150_gpu_iova_allocated_bytes(&alloc) == 2u * PAGE_BYTES);
    EXPECT_NAMED("bridge_unmap_retry_with_matching_expect_succeeds",
                 sm8150_gpu_iova_unmap(&bridge, WIN_START, 2u * PAGE_BYTES, &rw, retired, 4,
                                       &plan) == ArmSmmu4KSuccess &&
                     plan.leaves == 2 && plan.retired == 2 &&
                     !sm8150_gpu_iova_owns_range(&alloc, WIN_START, 2u * PAGE_BYTES) &&
                     sm8150_gpu_iova_allocated_bytes(&alloc) == 0 &&
                     sm8150_gpu_iova_free_bytes(&alloc) == WIN_END - WIN_START);
    ArmSmmu4KPagedRelease(&space, retired, plan.retired);
    EXPECT_NAMED("bridge_unmap_cleanup",
                 g_mock.live_count == 1 && g_mock.release_bad == 0);
    {
        ArmSmmu4KPagedPlan external_plan;

        EXPECT_NAMED("bridge_unmap_external_mapping_setup",
                     direct_map(&space, UINT64_C(0x500000), PAGE_BYTES,
                                UINT64_C(0x20000000), &rw, &external_plan) ==
                             ArmSmmu4KSuccess &&
                         g_mock.live_count == 3);
        EXPECT_NAMED("bridge_unmap_external_mapping_leaves_allocator_unchanged",
                     sm8150_gpu_iova_unmap(&bridge, UINT64_C(0x500000), PAGE_BYTES, NULL,
                                           retired, 4, &plan) == ArmSmmu4KSuccess &&
                         plan.retired == 2 &&
                         !sm8150_gpu_iova_owns_range(&alloc, UINT64_C(0x500000),
                                                     PAGE_BYTES) &&
                         sm8150_gpu_iova_allocated_bytes(&alloc) == 0 &&
                         sm8150_gpu_iova_free_bytes(&alloc) == WIN_END - WIN_START &&
                         sm8150_gpu_iova_free_regions(&alloc) == 1 &&
                         alloc.used_count == 0);
        ArmSmmu4KPagedRelease(&space, retired, plan.retired);
        EXPECT_NAMED("bridge_unmap_cleanup_teardown",
                     ArmSmmu4KPagedTeardown(&space) == ArmSmmu4KSuccess &&
                         g_mock.live_count == 0 && g_mock.release_bad == 0 &&
                         g_mock.publish_bad == 0);
    }
}

int main(void)
{
    test_allocator_init();
    test_allocator_alloc_free();
    test_allocator_align_capacity_and_bounds();
    test_bridge_init_and_validation();
    test_bridge_map_unmap_roundtrip();
    test_bridge_map_failures();
    test_bridge_unmap_paths();
    if (g_failures == 0) {
        printf("sm8150_gpu_iova: ok (%d checks)\n", g_checks);
        return 0;
    }
    fprintf(stderr, "sm8150_gpu_iova: %d/%d checks failed\n", g_failures, g_checks);
    return 1;
}
