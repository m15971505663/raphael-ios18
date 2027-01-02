/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for drivers/protocol/ufs-scsi (T-M2-23 UFS SCSI CDB core).
 *
 * Two modes:
 *   1. no arguments: self-test covering every CDB constructor byte layout,
 *      all error paths and unchanged-output guarantees, 32-byte command
 *      UPIU packing, response outcome classification priority, fixed-sense
 *      parsing boundaries and OCS/tag/format validation.
 *   2. --harness: stdin line protocol driven by tests/test_ufs_scsi.py for
 *      the independent Python byte oracle, board.toml cross-check and
 *      >=5000 randomized model comparison.
 *
 * Every check prints the defect it catches on failure.
 */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "ufs_scsi.h"

static int g_fail = 0;

#define CHECK(cond)                                                          \
    do {                                                                     \
        if (!(cond)) {                                                       \
            fprintf(stderr, "FAIL: %s:%d: %s\n", __FILE__, __LINE__, #cond); \
            g_fail++;                                                        \
        }                                                                    \
    } while (0)

#define CHECK_EQ(a, b)                                                       \
    do {                                                                     \
        long long va_ = (long long)(a);                                      \
        long long vb_ = (long long)(b);                                      \
        if (va_ != vb_) {                                                    \
            fprintf(stderr, "FAIL: %s:%d: %s == %lld, want %lld\n",          \
                    __FILE__, __LINE__, #a, va_, vb_);                       \
            g_fail++;                                                        \
        }                                                                    \
    } while (0)

static void fill_bytes(uint8_t *p, size_t n, uint8_t v)
{
    size_t i;

    for (i = 0u; i < n; i++) {
        p[i] = v;
    }
}

static int all_byte(const uint8_t *p, size_t n, uint8_t v)
{
    size_t i;

    for (i = 0u; i < n; i++) {
        if (p[i] != v) {
            return 0;
        }
    }
    return 1;
}

static void print_hex(const uint8_t *p, size_t n)
{
    size_t i;

    for (i = 0u; i < n; i++) {
        printf("%02x", (unsigned)p[i]);
    }
}

static int hex_nibble(int c)
{
    if (c >= '0' && c <= '9') {
        return c - '0';
    }
    if (c >= 'a' && c <= 'f') {
        return c - 'a' + 10;
    }
    if (c >= 'A' && c <= 'F') {
        return c - 'A' + 10;
    }
    return -1;
}

static int hex_decode(const char *s, uint8_t *out, size_t cap)
{
    size_t len = strlen(s);
    size_t n;
    size_t i;

    if ((len % 2u) != 0u) {
        return -1;
    }
    n = len / 2u;
    if (n > cap) {
        return -1;
    }
    for (i = 0u; i < n; i++) {
        int hi = hex_nibble((int)(unsigned char)s[2u * i]);
        int lo = hex_nibble((int)(unsigned char)s[2u * i + 1u]);
        if (hi < 0 || lo < 0) {
            return -1;
        }
        out[i] = (uint8_t)((hi << 4) | lo);
    }
    return (int)n;
}

/* ------------------------------------------------------------------ */
/* Self-test helpers                                                   */
/* ------------------------------------------------------------------ */

static void reset_cdb(uint8_t cdb[16])
{
    fill_bytes(cdb, 16u, 0xAAu);
}

static int cdb_is_sentinel(const uint8_t cdb[16])
{
    return all_byte(cdb, 16u, 0xAAu);
}

static void init_sense_sentinel(struct ufs_scsi_sense *s)
{
    s->response_code = 0x61u;
    s->sense_key = 0x62u;
    s->information = 0x13371337u;
    s->has_asc = false;
    s->asc = 0x63u;
    s->ascq = 0x64u;
}

static int sense_is_sentinel(const struct ufs_scsi_sense *s)
{
    return s->response_code == 0x61u && s->sense_key == 0x62u &&
           s->information == 0x13371337u && !s->has_asc &&
           s->asc == 0x63u && s->ascq == 0x64u;
}

static void init_resp_sentinel(struct ufs_scsi_response *r)
{
    r->task_tag = 0x5Au;
    r->ocs = 0x5Bu;
    r->response = 0x5Cu;
    r->status = 0x5Du;
    r->residual_bytes = 0xDEADBEEFu;
    r->sense_len = 0x1234u;
    r->outcome = (enum ufs_scsi_outcome)77;
    r->short_transfer = true;
    r->is_clean_success = false;
    r->sense_valid = true;
    init_sense_sentinel(&r->sense);
}

static int resp_is_sentinel(const struct ufs_scsi_response *r)
{
    return r->task_tag == 0x5Au && r->ocs == 0x5Bu &&
           r->response == 0x5Cu && r->status == 0x5Du &&
           r->residual_bytes == 0xDEADBEEFu && r->sense_len == 0x1234u &&
           (int)r->outcome == 77 && r->short_transfer &&
           !r->is_clean_success && r->sense_valid &&
           sense_is_sentinel(&r->sense);
}

static void make_rsp(uint8_t rsp[52], uint8_t tag, uint8_t response,
                     uint8_t status, uint32_t residual, uint16_t sense_len)
{
    memset(rsp, 0, 52u);
    rsp[0] = 0x21u;
    rsp[3] = tag;
    rsp[4] = 0x00u;
    rsp[6] = response;
    rsp[7] = status;
    rsp[12] = (uint8_t)(residual >> 24);
    rsp[13] = (uint8_t)((residual >> 16) & 0xFFu);
    rsp[14] = (uint8_t)((residual >> 8) & 0xFFu);
    rsp[15] = (uint8_t)(residual & 0xFFu);
    rsp[32] = (uint8_t)(sense_len >> 8);
    rsp[33] = (uint8_t)(sense_len & 0xFFu);
}

static void put_fixed_sense(uint8_t *dst, uint8_t rcbyte, uint8_t keybyte,
                            uint32_t info, uint8_t add_len, uint8_t asc,
                            uint8_t ascq)
{
    dst[0] = rcbyte;
    dst[2] = keybyte;
    dst[3] = (uint8_t)(info >> 24);
    dst[4] = (uint8_t)((info >> 16) & 0xFFu);
    dst[5] = (uint8_t)((info >> 8) & 0xFFu);
    dst[6] = (uint8_t)(info & 0xFFu);
    dst[7] = add_len;
    if (add_len >= 5u) {
        dst[12] = asc;
        dst[13] = ascq;
    }
}

/* ------------------------------------------------------------------ */
/* CDB byte vectors and validation                                     */
/* ------------------------------------------------------------------ */

static void test_cdb_tur_rs_inquiry_sync(void)
{
    uint8_t cdb[16];
    uint8_t size;
    uint8_t exp[16];

    /* TEST_UNIT_READY: opcode 0x00, 6 bytes, rest zero. */
    reset_cdb(cdb);
    size = 0xEEu;
    CHECK_EQ(ufs_scsi_build_tur(cdb, &size), UFS_SCSI_OK);
    CHECK_EQ(size, 6);
    CHECK(all_byte(cdb, 16u, 0x00u));
    CHECK_EQ(ufs_scsi_build_tur((uint8_t *)0, &size), UFS_SCSI_ERR_ARG);
    CHECK_EQ(ufs_scsi_build_tur(cdb, (uint8_t *)0), UFS_SCSI_ERR_ARG);

    /* REQUEST_SENSE alloc_len 18 -> 03 00 00 00 12 00. */
    reset_cdb(cdb);
    size = 0xEEu;
    CHECK_EQ(ufs_scsi_build_request_sense(cdb, &size, 18u), UFS_SCSI_OK);
    CHECK_EQ(size, 6);
    memset(exp, 0, sizeof(exp));
    exp[0] = 0x03u;
    exp[4] = 0x12u;
    CHECK(memcmp(cdb, exp, 16u) == 0);
    reset_cdb(cdb);
    size = 0xEEu;
    CHECK_EQ(ufs_scsi_build_request_sense(cdb, &size, 0u),
             UFS_SCSI_ERR_PARAM);
    CHECK_EQ(size, 0xEE);
    CHECK(cdb_is_sentinel(cdb));
    reset_cdb(cdb);
    size = 0xEEu;
    CHECK_EQ(ufs_scsi_build_request_sense(cdb, &size, 256u),
             UFS_SCSI_ERR_PARAM);
    CHECK_EQ(size, 0xEE);
    CHECK(cdb_is_sentinel(cdb));
    CHECK_EQ(ufs_scsi_build_request_sense(cdb, &size, 255u), UFS_SCSI_OK);
    CHECK_EQ(cdb[4], 0xFF);

    /* INQUIRY standard alloc_len 36 -> 12 00 00 00 24 00. */
    reset_cdb(cdb);
    size = 0xEEu;
    CHECK_EQ(ufs_scsi_build_inquiry(cdb, &size, false, 0u, 36u),
             UFS_SCSI_OK);
    CHECK_EQ(size, 6);
    memset(exp, 0, sizeof(exp));
    exp[0] = 0x12u;
    exp[4] = 0x24u;
    CHECK(memcmp(cdb, exp, 16u) == 0);
    /* EVPD with page code 0x80 and max alloc_len 255. */
    reset_cdb(cdb);
    size = 0xEEu;
    CHECK_EQ(ufs_scsi_build_inquiry(cdb, &size, true, 0x80u, 255u),
             UFS_SCSI_OK);
    memset(exp, 0, sizeof(exp));
    exp[0] = 0x12u;
    exp[1] = 0x01u;
    exp[2] = 0x80u;
    exp[4] = 0xFFu;
    CHECK(memcmp(cdb, exp, 16u) == 0);
    /* Non-zero page code without EVPD is invalid; alloc_len bounds. */
    reset_cdb(cdb);
    size = 0xEEu;
    CHECK_EQ(ufs_scsi_build_inquiry(cdb, &size, false, 1u, 36u),
             UFS_SCSI_ERR_PARAM);
    CHECK_EQ(size, 0xEE);
    CHECK(cdb_is_sentinel(cdb));
    CHECK_EQ(ufs_scsi_build_inquiry(cdb, &size, false, 0u, 0u),
             UFS_SCSI_ERR_PARAM);
    CHECK_EQ(ufs_scsi_build_inquiry(cdb, &size, true, 0u, 256u),
             UFS_SCSI_ERR_PARAM);

    /* SYNCHRONIZE_CACHE(10): opcode 0x35, 10 bytes, all else zero. */
    reset_cdb(cdb);
    size = 0xEEu;
    CHECK_EQ(ufs_scsi_build_synchronize_cache10(cdb, &size), UFS_SCSI_OK);
    CHECK_EQ(size, 10);
    memset(exp, 0, sizeof(exp));
    exp[0] = 0x35u;
    CHECK(memcmp(cdb, exp, 16u) == 0);
    CHECK_EQ(ufs_scsi_build_synchronize_cache10((uint8_t *)0, &size),
             UFS_SCSI_ERR_ARG);
    CHECK_EQ(ufs_scsi_build_synchronize_cache10(cdb, (uint8_t *)0),
             UFS_SCSI_ERR_ARG);
}

static void test_cdb_capacity_and_rw_vectors(void)
{
    uint8_t cdb[16];
    uint8_t size;
    uint8_t exp[16];
    enum ufs_scsi_direction dir;
    uint32_t xfer;

    /* READ_CAPACITY(10): opcode 0x25, BE32 LBA at 2..5, PMI at 8. */
    reset_cdb(cdb);
    size = 0xEEu;
    CHECK_EQ(ufs_scsi_build_read_capacity10(cdb, &size, 0x12345678u, 1u),
             UFS_SCSI_OK);
    CHECK_EQ(size, 10);
    memset(exp, 0, sizeof(exp));
    exp[0] = 0x25u;
    exp[2] = 0x12u;
    exp[3] = 0x34u;
    exp[4] = 0x56u;
    exp[5] = 0x78u;
    exp[8] = 0x01u;
    CHECK(memcmp(cdb, exp, 16u) == 0);
    reset_cdb(cdb);
    size = 0xEEu;
    CHECK_EQ(ufs_scsi_build_read_capacity10(cdb, &size, 0u, 2u),
             UFS_SCSI_ERR_PARAM);
    CHECK_EQ(size, 0xEE);
    CHECK(cdb_is_sentinel(cdb));

    /* READ_CAPACITY(16): 9e 10 + BE64 LBA + BE32 alloc_len. */
    reset_cdb(cdb);
    size = 0xEEu;
    CHECK_EQ(ufs_scsi_build_read_capacity16(
                 cdb, &size, 0x123456789ABCDEF0ULL, 32u),
             UFS_SCSI_OK);
    CHECK_EQ(size, 16);
    memset(exp, 0, sizeof(exp));
    exp[0] = 0x9Eu;
    exp[1] = 0x10u;
    exp[2] = 0x12u;
    exp[3] = 0x34u;
    exp[4] = 0x56u;
    exp[5] = 0x78u;
    exp[6] = 0x9Au;
    exp[7] = 0xBCu;
    exp[8] = 0xDEu;
    exp[9] = 0xF0u;
    exp[13] = 0x20u;
    CHECK(memcmp(cdb, exp, 16u) == 0);
    reset_cdb(cdb);
    size = 0xEEu;
    CHECK_EQ(ufs_scsi_build_read_capacity16(cdb, &size, 0u, 4096u),
             UFS_SCSI_OK);
    CHECK_EQ(cdb[10], 0x00);
    CHECK_EQ(cdb[11], 0x00);
    CHECK_EQ(cdb[12], 0x10);
    CHECK_EQ(cdb[13], 0x00);
    reset_cdb(cdb);
    size = 0xEEu;
    CHECK_EQ(ufs_scsi_build_read_capacity16(cdb, &size, 0u, 31u),
             UFS_SCSI_ERR_PARAM);
    CHECK_EQ(size, 0xEE);
    CHECK(cdb_is_sentinel(cdb));
    CHECK_EQ(ufs_scsi_build_read_capacity16(cdb, &size, 0u, 4097u),
             UFS_SCSI_ERR_PARAM);
    CHECK_EQ(ufs_scsi_build_read_capacity16((uint8_t *)0, &size, 0u, 32u),
             UFS_SCSI_ERR_ARG);
    CHECK_EQ(ufs_scsi_build_read_capacity16(cdb, (uint8_t *)0, 0u, 32u),
             UFS_SCSI_ERR_ARG);

    /* READ(10): lba=0x12345678, blocks=0x0102, sector=4096. */
    reset_cdb(cdb);
    size = 0xEEu;
    dir = (enum ufs_scsi_direction)99;
    xfer = 0xDEADBEEFu;
    CHECK_EQ(ufs_scsi_build_rw(cdb, &size, false, false, 0x12345678ULL,
                               0x0102u, 4096u, 0u, &dir, &xfer),
             UFS_SCSI_OK);
    CHECK_EQ(size, 10);
    CHECK_EQ((int)dir, (int)UFS_SCSI_DIR_READ);
    CHECK_EQ(xfer, 0x0102000u); /* 258 * 4096 = 1056768 */
    memset(exp, 0, sizeof(exp));
    exp[0] = 0x28u;
    exp[2] = 0x12u;
    exp[3] = 0x34u;
    exp[4] = 0x56u;
    exp[5] = 0x78u;
    exp[7] = 0x01u;
    exp[8] = 0x02u;
    CHECK(memcmp(cdb, exp, 16u) == 0);

    /* WRITE(10) at the highest legal 32-bit LBA. */
    reset_cdb(cdb);
    size = 0xEEu;
    dir = (enum ufs_scsi_direction)99;
    xfer = 0xDEADBEEFu;
    CHECK_EQ(ufs_scsi_build_rw(cdb, &size, true, false, 0xFFFFFFFFULL, 1u,
                               512u, 0u, &dir, &xfer),
             UFS_SCSI_OK);
    CHECK_EQ(size, 10);
    CHECK_EQ((int)dir, (int)UFS_SCSI_DIR_WRITE);
    CHECK_EQ(xfer, 512);
    memset(exp, 0, sizeof(exp));
    exp[0] = 0x2Au;
    exp[2] = 0xFFu;
    exp[3] = 0xFFu;
    exp[4] = 0xFFu;
    exp[5] = 0xFFu;
    exp[8] = 0x01u;
    CHECK(memcmp(cdb, exp, 16u) == 0);

    /* READ(16) with 64-bit LBA. */
    reset_cdb(cdb);
    size = 0xEEu;
    dir = (enum ufs_scsi_direction)99;
    xfer = 0xDEADBEEFu;
    CHECK_EQ(ufs_scsi_build_rw(cdb, &size, false, true,
                               0x123456789ABCDEF0ULL, 0x00010203u, 4096u, 0u,
                               &dir, &xfer),
             UFS_SCSI_OK);
    CHECK_EQ(size, 16);
    CHECK_EQ((int)dir, (int)UFS_SCSI_DIR_READ);
    CHECK_EQ(xfer, 0x10203000u);
    memset(exp, 0, sizeof(exp));
    exp[0] = 0x88u;
    exp[2] = 0x12u;
    exp[3] = 0x34u;
    exp[4] = 0x56u;
    exp[5] = 0x78u;
    exp[6] = 0x9Au;
    exp[7] = 0xBCu;
    exp[8] = 0xDEu;
    exp[9] = 0xF0u;
    exp[10] = 0x00u;
    exp[11] = 0x01u;
    exp[12] = 0x02u;
    exp[13] = 0x03u;
    CHECK(memcmp(cdb, exp, 16u) == 0);

    /* WRITE(16). */
    reset_cdb(cdb);
    size = 0xEEu;
    dir = (enum ufs_scsi_direction)99;
    xfer = 0xDEADBEEFu;
    CHECK_EQ(ufs_scsi_build_rw(cdb, &size, true, true,
                               0x0102030405060708ULL, 2u, 512u, 0u, &dir,
                               &xfer),
             UFS_SCSI_OK);
    CHECK_EQ(size, 16);
    CHECK_EQ((int)dir, (int)UFS_SCSI_DIR_WRITE);
    CHECK_EQ(xfer, 1024);
    memset(exp, 0, sizeof(exp));
    exp[0] = 0x8Au;
    exp[2] = 0x01u;
    exp[3] = 0x02u;
    exp[4] = 0x03u;
    exp[5] = 0x04u;
    exp[6] = 0x05u;
    exp[7] = 0x06u;
    exp[8] = 0x07u;
    exp[9] = 0x08u;
    exp[13] = 0x02u;
    CHECK(memcmp(cdb, exp, 16u) == 0);
}

static void test_rw_validation_boundaries(void)
{
    uint8_t cdb[16];
    uint8_t size;
    enum ufs_scsi_direction dir;
    uint32_t xfer;

#define RW_RESET()                                                            \
    do {                                                                      \
        reset_cdb(cdb);                                                       \
        size = 0xEEu;                                                         \
        dir = (enum ufs_scsi_direction)99;                                    \
        xfer = 0xDEADBEEFu;                                                   \
    } while (0)

#define RW_CHECK_UNTOUCHED()                                                  \
    do {                                                                      \
        CHECK_EQ(size, 0xEE);                                                 \
        CHECK_EQ((int)dir, 99);                                               \
        CHECK_EQ(xfer, 0xDEADBEEFu);                                          \
        CHECK(cdb_is_sentinel(cdb));                                          \
    } while (0)

    /* blocks == 0 rejected. */
    RW_RESET();
    CHECK_EQ(ufs_scsi_build_rw(cdb, &size, false, false, 0u, 0u, 512u, 0u,
                               &dir, &xfer),
             UFS_SCSI_ERR_PARAM);
    RW_CHECK_UNTOUCHED();
    /* sector_size == 0 or not a power of two rejected. */
    RW_RESET();
    CHECK_EQ(ufs_scsi_build_rw(cdb, &size, false, false, 0u, 1u, 0u, 0u,
                               &dir, &xfer),
             UFS_SCSI_ERR_PARAM);
    RW_CHECK_UNTOUCHED();
    RW_RESET();
    CHECK_EQ(ufs_scsi_build_rw(cdb, &size, false, false, 0u, 1u, 3000u, 0u,
                               &dir, &xfer),
             UFS_SCSI_ERR_PARAM);
    RW_CHECK_UNTOUCHED();
    /* NULL outputs. */
    CHECK_EQ(ufs_scsi_build_rw((uint8_t *)0, &size, false, false, 0u, 1u,
                               512u, 0u, &dir, &xfer),
             UFS_SCSI_ERR_ARG);
    CHECK_EQ(ufs_scsi_build_rw(cdb, (uint8_t *)0, false, false, 0u, 1u,
                               512u, 0u, &dir, &xfer),
             UFS_SCSI_ERR_ARG);
    CHECK_EQ(ufs_scsi_build_rw(cdb, &size, false, false, 0u, 1u, 512u, 0u,
                               (enum ufs_scsi_direction *)0, &xfer),
             UFS_SCSI_ERR_ARG);
    CHECK_EQ(ufs_scsi_build_rw(cdb, &size, false, false, 0u, 1u, 512u, 0u,
                               &dir, (uint32_t *)0),
             UFS_SCSI_ERR_ARG);

    /* READ(10) block-count boundaries 65535 accepted / 65536 rejected. */
    RW_RESET();
    CHECK_EQ(ufs_scsi_build_rw(cdb, &size, false, false, 0u, 65535u, 512u, 0u,
                               &dir, &xfer),
             UFS_SCSI_OK);
    RW_RESET();
    CHECK_EQ(ufs_scsi_build_rw(cdb, &size, false, false, 0u, 65536u, 512u, 0u,
                               &dir, &xfer),
             UFS_SCSI_ERR_RANGE);
    RW_CHECK_UNTOUCHED();

    /* READ(10) LBA 0xffffffff + 1 block accepted, + 2 blocks rejected. */
    RW_RESET();
    CHECK_EQ(ufs_scsi_build_rw(cdb, &size, false, false, 0xFFFFFFFFULL, 1u,
                               512u, 0u, &dir, &xfer),
             UFS_SCSI_OK);
    RW_RESET();
    CHECK_EQ(ufs_scsi_build_rw(cdb, &size, false, false, 0xFFFFFFFFULL, 2u,
                               512u, 0u, &dir, &xfer),
             UFS_SCSI_ERR_RANGE);
    RW_CHECK_UNTOUCHED();
    /* 10-byte LBA beyond 32 bits rejected. */
    RW_RESET();
    CHECK_EQ(ufs_scsi_build_rw(cdb, &size, false, false, 0x100000000ULL, 1u,
                               512u, 0u, &dir, &xfer),
             UFS_SCSI_ERR_RANGE);
    RW_CHECK_UNTOUCHED();

    /* Capacity boundary: [98, 100) accepted; beyond rejected. */
    RW_RESET();
    CHECK_EQ(ufs_scsi_build_rw(cdb, &size, false, true, 98u, 2u, 4096u, 100u,
                               &dir, &xfer),
             UFS_SCSI_OK);
    RW_RESET();
    CHECK_EQ(ufs_scsi_build_rw(cdb, &size, false, true, 99u, 2u, 4096u, 100u,
                               &dir, &xfer),
             UFS_SCSI_ERR_RANGE);
    RW_CHECK_UNTOUCHED();
    RW_RESET();
    CHECK_EQ(ufs_scsi_build_rw(cdb, &size, false, true, 100u, 1u, 4096u, 100u,
                               &dir, &xfer),
             UFS_SCSI_ERR_RANGE);
    RW_CHECK_UNTOUCHED();

    /* Transfer byte overflow beyond BE32 max rejected. */
    RW_RESET();
    CHECK_EQ(ufs_scsi_build_rw(cdb, &size, false, true, 0u, 0x00100000u,
                               4096u, 0u, &dir, &xfer),
             UFS_SCSI_ERR_RANGE);
    RW_CHECK_UNTOUCHED();
    RW_RESET();
    CHECK_EQ(ufs_scsi_build_rw(cdb, &size, false, true, 0u, 2u, 0x80000000u,
                               0u, &dir, &xfer),
             UFS_SCSI_ERR_RANGE);
    RW_CHECK_UNTOUCHED();

#undef RW_RESET
#undef RW_CHECK_UNTOUCHED
}

/* ------------------------------------------------------------------ */
/* Command UPIU packing                                                */
/* ------------------------------------------------------------------ */

static void test_command_upiu(void)
{
    uint8_t cdb[16];
    uint8_t cdb_size;
    enum ufs_scsi_direction dir;
    uint32_t xfer;
    uint8_t out[40];
    uint8_t exp[32];
    uint8_t pattern[16];
    uint8_t i;

    CHECK_EQ(ufs_scsi_build_rw(cdb, &cdb_size, false, false, 0x12345678ULL,
                               0x0102u, 4096u, 0u, &dir, &xfer),
             UFS_SCSI_OK);
    fill_bytes(out, 40u, 0xAAu);
    CHECK_EQ(ufs_scsi_build_command_upiu(out, 32u, 0u, 0u, dir, xfer, cdb),
             UFS_SCSI_OK);
    memset(exp, 0, sizeof(exp));
    exp[0] = 0x01u;
    exp[1] = 0x40u;
    exp[2] = 0x00u;
    exp[3] = 0x00u;
    exp[4] = 0x00u;
    exp[12] = 0x00u;
    exp[13] = 0x10u;
    exp[14] = 0x20u;
    exp[15] = 0x00u;
    exp[16] = 0x28u;
    exp[18] = 0x12u;
    exp[19] = 0x34u;
    exp[20] = 0x56u;
    exp[21] = 0x78u;
    exp[23] = 0x01u;
    exp[24] = 0x02u;
    CHECK(memcmp(out, exp, 32u) == 0);
    CHECK(all_byte(out + 32, 8u, 0xAAu));

    /* WRITE with max LUN/tag, large BE32 length and copy of all 16 CDB bytes. */
    for (i = 0u; i < 16u; i++) {
        pattern[i] = (uint8_t)(0x10u + i);
    }
    fill_bytes(out, 40u, 0xAAu);
    CHECK_EQ(ufs_scsi_build_command_upiu(out, 40u, 0x7Fu, 0xFEu,
                                         UFS_SCSI_DIR_WRITE, 0xDEADBEEFu,
                                         pattern),
             UFS_SCSI_OK);
    memset(exp, 0, sizeof(exp));
    exp[0] = 0x01u;
    exp[1] = 0x20u;
    exp[2] = 0x7Fu;
    exp[3] = 0xFEu;
    exp[12] = 0xDEu;
    exp[13] = 0xADu;
    exp[14] = 0xBEu;
    exp[15] = 0xEFu;
    memcpy(exp + 16, pattern, 16u);
    CHECK(memcmp(out, exp, 32u) == 0);
    CHECK(all_byte(out + 32, 8u, 0xAAu));

    /* No-data direction: flags 0, expected length 0. */
    fill_bytes(out, 40u, 0xAAu);
    memset(pattern, 0, sizeof(pattern));
    pattern[0] = 0x35u;
    CHECK_EQ(ufs_scsi_build_command_upiu(out, 40u, 0u, 5u,
                                         UFS_SCSI_DIR_NONE, 0u, pattern),
             UFS_SCSI_OK);
    CHECK_EQ(out[1], 0x00u);
    CHECK_EQ(out[3], 5u);
    CHECK_EQ(out[16], 0x35u);

    /* Every rejection leaves all 40 canary bytes untouched. */
    fill_bytes(out, 40u, 0xAAu);
    CHECK_EQ(ufs_scsi_build_command_upiu((uint8_t *)0, 32u, 0u, 0u,
                                         UFS_SCSI_DIR_READ, 8u, cdb),
             UFS_SCSI_ERR_ARG);
    CHECK_EQ(ufs_scsi_build_command_upiu(out, 32u, 0u, 0u,
                                         UFS_SCSI_DIR_READ, 8u,
                                         (const uint8_t *)0),
             UFS_SCSI_ERR_ARG);
    CHECK_EQ(ufs_scsi_build_command_upiu(out, 31u, 0u, 0u,
                                         UFS_SCSI_DIR_READ, 8u, cdb),
             UFS_SCSI_ERR_LEN);
    CHECK_EQ(ufs_scsi_build_command_upiu(out, 32u, 0x80u, 0u,
                                         UFS_SCSI_DIR_READ, 8u, cdb),
             UFS_SCSI_ERR_LUN);
    CHECK_EQ(ufs_scsi_build_command_upiu(out, 32u, 0u, 0u,
                                         (enum ufs_scsi_direction)3, 8u, cdb),
             UFS_SCSI_ERR_PARAM);
    CHECK_EQ(ufs_scsi_build_command_upiu(out, 32u, 0u, 0u,
                                         UFS_SCSI_DIR_NONE, 1u, cdb),
             UFS_SCSI_ERR_DIR);
    CHECK_EQ(ufs_scsi_build_command_upiu(out, 32u, 0u, 0u,
                                         UFS_SCSI_DIR_READ, 0u, cdb),
             UFS_SCSI_ERR_DIR);
    CHECK_EQ(ufs_scsi_build_command_upiu(out, 32u, 0u, 0u,
                                         UFS_SCSI_DIR_WRITE, 0u, cdb),
             UFS_SCSI_ERR_DIR);
    CHECK(all_byte(out, 40u, 0xAAu));
}

/* ------------------------------------------------------------------ */
/* Response evaluation                                                 */
/* ------------------------------------------------------------------ */

static void test_response_outcomes(void)
{
    uint8_t rsp[52];
    struct ufs_scsi_response r;

    /* GOOD: OCS 0, response 0, status 0, residual 0. */
    make_rsp(rsp, 7u, 0u, 0x00u, 0u, 0u);
    init_resp_sentinel(&r);
    CHECK_EQ(ufs_scsi_evaluate_response(rsp, 52u, 0x00u, false, 0u, &r),
             UFS_SCSI_OK);
    CHECK_EQ(r.task_tag, 7);
    CHECK_EQ(r.ocs, 0);
    CHECK_EQ(r.response, 0);
    CHECK_EQ(r.status, 0x00);
    CHECK_EQ(r.residual_bytes, 0);
    CHECK_EQ(r.sense_len, 0);
    CHECK_EQ((int)r.outcome, (int)UFS_SCSI_OUTCOME_SUCCESS);
    CHECK(!r.short_transfer);
    CHECK(r.is_clean_success);
    CHECK(!r.sense_valid);
    CHECK_EQ(r.sense.response_code, 0);
    CHECK_EQ(r.sense.sense_key, 0);

    /* ocs_raw high nibble masked off (0x10 -> ocs 0). */
    make_rsp(rsp, 69u, 0u, 0x00u, 0u, 0u);
    init_resp_sentinel(&r);
    CHECK_EQ(ufs_scsi_evaluate_response(rsp, 52u, 0xF0u, false, 0u, &r),
             UFS_SCSI_OK);
    CHECK_EQ(r.ocs, 0);
    CHECK_EQ((int)r.outcome, (int)UFS_SCSI_OUTCOME_SUCCESS);

    /* Residual bytes mark short_transfer but keep outcome SUCCESS. */
    make_rsp(rsp, 1u, 0u, 0x00u, 0x1234u, 0u);
    init_resp_sentinel(&r);
    CHECK_EQ(ufs_scsi_evaluate_response(rsp, 52u, 0u, false, 0u, &r),
             UFS_SCSI_OK);
    CHECK_EQ(r.residual_bytes, 0x1234);
    CHECK_EQ((int)r.outcome, (int)UFS_SCSI_OUTCOME_SUCCESS);
    CHECK(r.short_transfer);
    CHECK(!r.is_clean_success);

    /* OCS error has priority over UPIU response and CHECK CONDITION. */
    make_rsp(rsp, 3u, 1u, 0x02u, 0x00000042u, 18u);
    put_fixed_sense(rsp + 34, 0x70u, 0x06u, 0x12345678u, 10u, 0x29u, 0x00u);
    init_resp_sentinel(&r);
    CHECK_EQ(ufs_scsi_evaluate_response(rsp, 52u, 0x03u, false, 0u, &r),
             UFS_SCSI_OK);
    CHECK_EQ(r.ocs, 3);
    CHECK_EQ(r.response, 1);
    CHECK_EQ(r.status, 0x02);
    CHECK_EQ(r.residual_bytes, 0x42);
    CHECK_EQ(r.sense_len, 18);
    CHECK_EQ((int)r.outcome, (int)UFS_SCSI_OUTCOME_OCS_ERROR);
    CHECK(!r.sense_valid);
    CHECK_EQ(r.sense.sense_key, 0);

    /* UPIU response error has priority over CHECK CONDITION; no sense parse. */
    make_rsp(rsp, 3u, 1u, 0x02u, 0u, 18u);
    put_fixed_sense(rsp + 34, 0x70u, 0x06u, 0x12345678u, 10u, 0x29u, 0x00u);
    init_resp_sentinel(&r);
    CHECK_EQ(ufs_scsi_evaluate_response(rsp, 52u, 0u, false, 0u, &r),
             UFS_SCSI_OK);
    CHECK_EQ(r.response, 1);
    CHECK_EQ(r.status, 0x02);
    CHECK_EQ(r.sense_len, 18);
    CHECK_EQ((int)r.outcome, (int)UFS_SCSI_OUTCOME_UPIU_ERROR);
    CHECK(!r.sense_valid);

    /* CHECK CONDITION with a complete fixed sense and matching tag. */
    make_rsp(rsp, 7u, 0u, 0x02u, 0u, 18u);
    put_fixed_sense(rsp + 34, 0x70u, 0x06u, 0x12345678u, 10u, 0x29u, 0x00u);
    init_resp_sentinel(&r);
    CHECK_EQ(ufs_scsi_evaluate_response(rsp, 52u, 0u, true, 7u, &r),
             UFS_SCSI_OK);
    CHECK_EQ((int)r.outcome, (int)UFS_SCSI_OUTCOME_SCSI_CHECK_CONDITION);
    CHECK(r.sense_valid);
    CHECK_EQ(r.sense.response_code, 0x70);
    CHECK_EQ(r.sense.sense_key, 6);
    CHECK_EQ(r.sense.information, 0x12345678);
    CHECK(r.sense.has_asc);
    CHECK_EQ(r.sense.asc, 0x29);
    CHECK_EQ(r.sense.ascq, 0x00);

    /* High group/id bits tolerated: 0x61 & 0x3f == 0x21, rsp[4] id nibble. */
    make_rsp(rsp, 7u, 0u, 0x02u, 0u, 12u);
    rsp[0] = 0x61u;
    rsp[4] = 0x10u;
    put_fixed_sense(rsp + 34, 0x70u, 0x05u, 0x01020304u, 4u, 0xAAu, 0xBBu);
    init_resp_sentinel(&r);
    CHECK_EQ(ufs_scsi_evaluate_response(rsp, 52u, 0u, false, 0u, &r),
             UFS_SCSI_OK);
    CHECK_EQ((int)r.outcome, (int)UFS_SCSI_OUTCOME_SCSI_CHECK_CONDITION);
    CHECK(r.sense_valid);
    CHECK_EQ(r.sense.sense_key, 5);
    CHECK_EQ(r.sense.information, 0x01020304);
    CHECK(!r.sense.has_asc);
    CHECK_EQ(r.sense.asc, 0);
    CHECK_EQ(r.sense.ascq, 0);

    /* Descriptor-format sense: response still usable, sense_valid false. */
    make_rsp(rsp, 1u, 0u, 0x02u, 0u, 8u);
    rsp[34] = 0x72u;
    rsp[35] = 0x06u;
    init_resp_sentinel(&r);
    CHECK_EQ(ufs_scsi_evaluate_response(rsp, 52u, 0u, false, 0u, &r),
             UFS_SCSI_OK);
    CHECK_EQ((int)r.outcome, (int)UFS_SCSI_OUTCOME_SCSI_CHECK_CONDITION);
    CHECK_EQ(r.status, 0x02);
    CHECK_EQ(r.sense_len, 8);
    CHECK(!r.sense_valid);
    CHECK_EQ(r.sense.sense_key, 0);

    /* Truncated fixed sense (add_len says 10, only 12 bytes delivered). */
    make_rsp(rsp, 1u, 0u, 0x02u, 0u, 12u);
    put_fixed_sense(rsp + 34, 0x70u, 0x06u, 0x11111111u, 10u, 0x28u, 0x00u);
    init_resp_sentinel(&r);
    CHECK_EQ(ufs_scsi_evaluate_response(rsp, 52u, 0u, false, 0u, &r),
             UFS_SCSI_OK);
    CHECK_EQ((int)r.outcome, (int)UFS_SCSI_OUTCOME_SCSI_CHECK_CONDITION);
    CHECK(!r.sense_valid);

    /* Other status (BUSY) keeps raw status byte. */
    make_rsp(rsp, 2u, 0u, 0x08u, 0u, 0u);
    init_resp_sentinel(&r);
    CHECK_EQ(ufs_scsi_evaluate_response(rsp, 52u, 0u, false, 0u, &r),
             UFS_SCSI_OK);
    CHECK_EQ(r.status, 0x08);
    CHECK_EQ((int)r.outcome, (int)UFS_SCSI_OUTCOME_SCSI_STATUS_OTHER);
    CHECK(!r.sense_valid);
}

static void test_response_format_errors(void)
{
    uint8_t rsp[52];
    struct ufs_scsi_response r;

    make_rsp(rsp, 7u, 0u, 0x00u, 0u, 0u);
    init_resp_sentinel(&r);
    CHECK_EQ(ufs_scsi_evaluate_response((const uint8_t *)0, 52u, 0u, false,
                                        0u, &r),
             UFS_SCSI_ERR_ARG);
    CHECK(resp_is_sentinel(&r));
    CHECK_EQ(ufs_scsi_evaluate_response(rsp, 52u, 0u, false, 0u,
                                        (struct ufs_scsi_response *)0),
             UFS_SCSI_ERR_ARG);
    CHECK_EQ(ufs_scsi_evaluate_response(rsp, 51u, 0u, false, 0u, &r),
             UFS_SCSI_ERR_LEN);
    CHECK(resp_is_sentinel(&r));
    rsp[0] = 0x20u;
    CHECK_EQ(ufs_scsi_evaluate_response(rsp, 52u, 0u, false, 0u, &r),
             UFS_SCSI_ERR_TRANSACTION);
    CHECK(resp_is_sentinel(&r));
    make_rsp(rsp, 7u, 0u, 0x00u, 0u, 0u);
    rsp[4] = 0x01u;
    CHECK_EQ(ufs_scsi_evaluate_response(rsp, 52u, 0u, false, 0u, &r),
             UFS_SCSI_ERR_COMMAND_SET);
    CHECK(resp_is_sentinel(&r));
    make_rsp(rsp, 7u, 0u, 0x00u, 0u, 0u);
    rsp[32] = 0x00u;
    rsp[33] = 19u;
    CHECK_EQ(ufs_scsi_evaluate_response(rsp, 52u, 0u, false, 0u, &r),
             UFS_SCSI_ERR_SENSE_LEN);
    CHECK(resp_is_sentinel(&r));
    make_rsp(rsp, 4u, 0u, 0x00u, 0u, 0u);
    CHECK_EQ(ufs_scsi_evaluate_response(rsp, 52u, 0u, true, 5u, &r),
             UFS_SCSI_ERR_TAG);
    CHECK(resp_is_sentinel(&r));
    /* Tag check disabled ignores a mismatched tag. */
    CHECK_EQ(ufs_scsi_evaluate_response(rsp, 52u, 0u, false, 5u, &r),
             UFS_SCSI_OK);
    CHECK_EQ(r.task_tag, 4);
    CHECK_EQ((int)r.outcome, (int)UFS_SCSI_OUTCOME_SUCCESS);
}

/* ------------------------------------------------------------------ */
/* Fixed format sense parsing                                          */
/* ------------------------------------------------------------------ */

static void test_sense_parse(void)
{
    uint8_t data[24];
    struct ufs_scsi_sense s;

    /* Canonical 18-byte fixed sense with ASC/ASCQ. */
    memset(data, 0, sizeof(data));
    put_fixed_sense(data, 0x70u, 0x06u, 0xDEADBEEFu, 10u, 0x29u, 0x14u);
    init_sense_sentinel(&s);
    CHECK_EQ(ufs_scsi_parse_sense_fixed(data, 18u, &s), UFS_SCSI_SENSE_OK);
    CHECK_EQ(s.response_code, 0x70);
    CHECK_EQ(s.sense_key, 6);
    CHECK_EQ(s.information, 0xDEADBEEFu);
    CHECK(s.has_asc);
    CHECK_EQ(s.asc, 0x29);
    CHECK_EQ(s.ascq, 0x14);

    /* Deferred-error response code 0x71, add_len=4 (no ASC/ASCQ). */
    memset(data, 0, sizeof(data));
    put_fixed_sense(data, 0x71u, 0x82u, 0x01020304u, 4u, 0u, 0u);
    init_sense_sentinel(&s);
    CHECK_EQ(ufs_scsi_parse_sense_fixed(data, 12u, &s), UFS_SCSI_SENSE_OK);
    CHECK_EQ(s.response_code, 0x71);
    CHECK_EQ(s.sense_key, 2);
    CHECK_EQ(s.information, 0x01020304);
    CHECK(!s.has_asc);
    CHECK_EQ(s.asc, 0);
    CHECK_EQ(s.ascq, 0);

    /* Valid bit (0x80) masked: 0xF0 -> 0x70, filemark bit kept out of key. */
    memset(data, 0, sizeof(data));
    put_fixed_sense(data, 0xF0u, 0x86u, 0xFFFFFFFFu, 18u, 0xABu, 0xCDu);
    init_sense_sentinel(&s);
    CHECK_EQ(ufs_scsi_parse_sense_fixed(data, 26u, &s), UFS_SCSI_SENSE_OK);
    CHECK_EQ(s.response_code, 0x70);
    CHECK_EQ(s.sense_key, 6);
    CHECK_EQ(s.information, 0xFFFFFFFFu);
    CHECK(s.has_asc);
    CHECK_EQ(s.asc, 0xAB);
    CHECK_EQ(s.ascq, 0xCD);

    /* Truncation: total 8+10=18 > data_len 15. */
    memset(data, 0, sizeof(data));
    put_fixed_sense(data, 0x70u, 0x06u, 0x11111111u, 10u, 0x29u, 0x00u);
    init_sense_sentinel(&s);
    CHECK_EQ(ufs_scsi_parse_sense_fixed(data, 15u, &s),
             UFS_SCSI_SENSE_ERR_TRUNCATED);
    CHECK(sense_is_sentinel(&s));
    /* add_len=4 total 12 > data_len 11. */
    memset(data, 0, sizeof(data));
    put_fixed_sense(data, 0x70u, 0x05u, 0x11111111u, 4u, 0u, 0u);
    CHECK_EQ(ufs_scsi_parse_sense_fixed(data, 11u, &s),
             UFS_SCSI_SENSE_ERR_TRUNCATED);
    CHECK(sense_is_sentinel(&s));
    /* data_len < 8 is truncated. */
    memset(data, 0, sizeof(data));
    data[0] = 0x70u;
    CHECK_EQ(ufs_scsi_parse_sense_fixed(data, 7u, &s),
             UFS_SCSI_SENSE_ERR_TRUNCATED);
    CHECK_EQ(ufs_scsi_parse_sense_fixed(data, 0u, &s),
             UFS_SCSI_SENSE_ERR_TRUNCATED);
    CHECK(sense_is_sentinel(&s));

    /* Descriptor formats 0x72/0x73 are not accepted. */
    memset(data, 0, sizeof(data));
    data[0] = 0x72u;
    data[7] = 10u;
    CHECK_EQ(ufs_scsi_parse_sense_fixed(data, 18u, &s),
             UFS_SCSI_SENSE_ERR_UNSUPPORTED_FORMAT);
    CHECK(sense_is_sentinel(&s));
    data[0] = 0x73u;
    CHECK_EQ(ufs_scsi_parse_sense_fixed(data, 18u, &s),
             UFS_SCSI_SENSE_ERR_UNSUPPORTED_FORMAT);
    CHECK(sense_is_sentinel(&s));

    /* add_len=5 boundary: total=13 always bounds asc=data[12]; ascq is
     * only in the buffer when data_len >= 14. */
    memset(data, 0, sizeof(data));
    data[0] = 0x70u;
    data[2] = 0x05u;
    data[7] = 0x05u;
    data[12] = 0xABu;
    data[13] = 0xCDu;
    init_sense_sentinel(&s);
    CHECK_EQ(ufs_scsi_parse_sense_fixed(data, 13u, &s), UFS_SCSI_SENSE_OK);
    CHECK(s.has_asc);
    CHECK_EQ(s.asc, 0xAB);
    CHECK_EQ(s.ascq, 0);
    init_sense_sentinel(&s);
    CHECK_EQ(ufs_scsi_parse_sense_fixed(data, 14u, &s), UFS_SCSI_SENSE_OK);
    CHECK(s.has_asc);
    CHECK_EQ(s.asc, 0xAB);
    CHECK_EQ(s.ascq, 0xCD);

    /* NULL arguments. */
    CHECK_EQ(ufs_scsi_parse_sense_fixed((const uint8_t *)0, 18u, &s),
             UFS_SCSI_SENSE_ERR_ARG);
    CHECK_EQ(ufs_scsi_parse_sense_fixed(data, 18u,
                                        (struct ufs_scsi_sense *)0),
             UFS_SCSI_SENSE_ERR_ARG);
}

/* ------------------------------------------------------------------ */
/* Line-protocol harness                                               */
/* ------------------------------------------------------------------ */

static int split_tokens(char *line, char *tok[], int max_tokens)
{
    int n = 0;
    char *p = line;

    while (*p != '\0' && n < max_tokens) {
        while (*p == ' ' || *p == '\t' || *p == '\r' || *p == '\n') {
            p++;
        }
        if (*p == '\0') {
            break;
        }
        tok[n++] = p;
        while (*p != '\0' && *p != ' ' && *p != '\t' && *p != '\r' &&
               *p != '\n') {
            p++;
        }
        if (*p != '\0') {
            *p = '\0';
            p++;
        }
    }
    return n;
}

static void print_cdb_result(const char *tag, int rc, uint8_t size,
                             const uint8_t cdb[16])
{
    printf("%s %d %u ", tag, rc, (unsigned)size);
    print_hex(cdb, 16u);
    printf("\n");
}

static void print_rw_result(int rc, uint8_t size,
                            enum ufs_scsi_direction dir, uint32_t xfer,
                            const uint8_t cdb[16])
{
    printf("RW %d %u %d %u ", rc, (unsigned)size, (int)dir, (unsigned)xfer);
    print_hex(cdb, 16u);
    printf("\n");
}

static int run_harness(void)
{
    char line[4096];
    char *tok[12];
    int nt;
    uint8_t cdb[16];
    uint8_t out[40];
    uint8_t rsp_buf[256];
    uint8_t sense_buf[640];

    while (fgets(line, (int)sizeof(line), stdin) != (char *)0) {
        nt = split_tokens(line, tok, 12);
        if (nt <= 0) {
            continue;
        }
        if (strcmp(tok[0], "TUR") == 0) {
            uint8_t size = 0xEEu;
            int rc;
            fill_bytes(cdb, 16u, 0xAAu);
            rc = ufs_scsi_build_tur(cdb, &size);
            print_cdb_result("TUR", rc, size, cdb);
        } else if (strcmp(tok[0], "RS") == 0) {
            uint8_t size = 0xEEu;
            uint32_t alloc = (uint32_t)strtoul(tok[1], (char **)0, 10);
            int rc;
            fill_bytes(cdb, 16u, 0xAAu);
            rc = ufs_scsi_build_request_sense(cdb, &size, alloc);
            print_cdb_result("RS", rc, size, cdb);
        } else if (strcmp(tok[0], "INQ") == 0) {
            uint8_t size = 0xEEu;
            uint32_t evpd = (uint32_t)strtoul(tok[1], (char **)0, 10);
            uint32_t page = (uint32_t)strtoul(tok[2], (char **)0, 10);
            uint32_t alloc = (uint32_t)strtoul(tok[3], (char **)0, 10);
            int rc;
            fill_bytes(cdb, 16u, 0xAAu);
            rc = ufs_scsi_build_inquiry(cdb, &size, evpd != 0u,
                                        (uint8_t)page, alloc);
            print_cdb_result("INQ", rc, size, cdb);
        } else if (strcmp(tok[0], "RC10") == 0) {
            uint8_t size = 0xEEu;
            uint32_t lba = (uint32_t)strtoul(tok[1], (char **)0, 10);
            uint32_t pmi = (uint32_t)strtoul(tok[2], (char **)0, 10);
            int rc;
            fill_bytes(cdb, 16u, 0xAAu);
            rc = ufs_scsi_build_read_capacity10(cdb, &size, lba, pmi);
            print_cdb_result("RC10", rc, size, cdb);
        } else if (strcmp(tok[0], "RC16") == 0) {
            uint8_t size = 0xEEu;
            uint64_t lba = (uint64_t)strtoull(tok[1], (char **)0, 10);
            uint32_t alloc = (uint32_t)strtoul(tok[2], (char **)0, 10);
            int rc;
            fill_bytes(cdb, 16u, 0xAAu);
            rc = ufs_scsi_build_read_capacity16(cdb, &size, lba, alloc);
            print_cdb_result("RC16", rc, size, cdb);
        } else if (strcmp(tok[0], "SYNC") == 0) {
            uint8_t size = 0xEEu;
            int rc;
            fill_bytes(cdb, 16u, 0xAAu);
            rc = ufs_scsi_build_synchronize_cache10(cdb, &size);
            print_cdb_result("SYNC", rc, size, cdb);
        } else if (strcmp(tok[0], "RW") == 0) {
            uint8_t size = 0xEEu;
            enum ufs_scsi_direction dir = (enum ufs_scsi_direction)99;
            uint32_t xfer = 0xDEADBEEFu;
            uint32_t is_write = (uint32_t)strtoul(tok[1], (char **)0, 10);
            uint32_t use_16 = (uint32_t)strtoul(tok[2], (char **)0, 10);
            uint64_t lba = (uint64_t)strtoull(tok[3], (char **)0, 10);
            uint32_t blocks = (uint32_t)strtoul(tok[4], (char **)0, 10);
            uint32_t sector = (uint32_t)strtoul(tok[5], (char **)0, 10);
            uint64_t cap = (uint64_t)strtoull(tok[6], (char **)0, 10);
            int rc;
            fill_bytes(cdb, 16u, 0xAAu);
            rc = ufs_scsi_build_rw(cdb, &size, is_write != 0u,
                                   use_16 != 0u, lba, blocks, sector, cap,
                                   &dir, &xfer);
            print_rw_result(rc, size, dir, xfer, cdb);
        } else if (strcmp(tok[0], "U") == 0) {
            size_t cap = (size_t)strtoul(tok[1], (char **)0, 10);
            uint8_t lun = (uint8_t)strtoul(tok[2], (char **)0, 10);
            uint8_t tag = (uint8_t)strtoul(tok[3], (char **)0, 10);
            uint32_t dir = (uint32_t)strtoul(tok[4], (char **)0, 10);
            uint32_t xfer = (uint32_t)strtoul(tok[5], (char **)0, 10);
            int rc;
            fill_bytes(out, 40u, 0xAAu);
            if (hex_decode(tok[6], cdb, 16u) != 16) {
                printf("BADHEX\n");
                continue;
            }
            rc = ufs_scsi_build_command_upiu(
                out, cap, lun, tag, (enum ufs_scsi_direction)dir, xfer, cdb);
            printf("U %d ", rc);
            print_hex(out, 40u);
            printf("\n");
        } else if (strcmp(tok[0], "R") == 0) {
            int rlen = 0;
            if (nt >= 2 && strcmp(tok[1], "-") != 0) {
                rlen = hex_decode(tok[1], rsp_buf, sizeof(rsp_buf));
            }
            uint8_t ocs_raw = (uint8_t)strtoul(tok[2], (char **)0, 10);
            bool check_stack = strtoul(tok[3], (char **)0, 10) != 0u;
            uint8_t expected_tag = (uint8_t)strtoul(tok[4], (char **)0, 10);
            struct ufs_scsi_response r;
            int rc;
            init_resp_sentinel(&r);
            if (rlen < 0) {
                printf("BADHEX\n");
                continue;
            }
            rc = ufs_scsi_evaluate_response(rsp_buf, (size_t)rlen, ocs_raw,
                                            check_stack, expected_tag, &r);
            printf("R %d %u %u %u %u %u %u %d %d %d %d %u %u %u %d %u %u\n",
                   rc, (unsigned)r.task_tag, (unsigned)r.ocs,
                   (unsigned)r.response, (unsigned)r.status,
                   (unsigned)r.residual_bytes, (unsigned)r.sense_len,
                   (int)r.outcome, r.short_transfer ? 1 : 0,
                   r.is_clean_success ? 1 : 0, r.sense_valid ? 1 : 0,
                   (unsigned)r.sense.response_code,
                   (unsigned)r.sense.sense_key,
                   (unsigned)r.sense.information,
                   r.sense.has_asc ? 1 : 0, (unsigned)r.sense.asc,
                   (unsigned)r.sense.ascq);
        } else if (strcmp(tok[0], "S") == 0) {
            int slen = 0;
            if (nt >= 2 && strcmp(tok[1], "-") != 0) {
                slen = hex_decode(tok[1], sense_buf, sizeof(sense_buf));
            }
            struct ufs_scsi_sense s;
            int rc;
            init_sense_sentinel(&s);
            if (slen < 0) {
                printf("BADHEX\n");
                continue;
            }
            rc = ufs_scsi_parse_sense_fixed(sense_buf, (size_t)slen, &s);
            printf("S %d %u %u %u %d %u %u\n", rc,
                   (unsigned)s.response_code, (unsigned)s.sense_key,
                   (unsigned)s.information, s.has_asc ? 1 : 0,
                   (unsigned)s.asc, (unsigned)s.ascq);
        } else {
            printf("ERR\n");
        }
    }
    return 0;
}

int main(int argc, char **argv)
{
    if (argc == 2 && strcmp(argv[1], "--harness") == 0) {
        return run_harness();
    }
    g_fail = 0;
    test_cdb_tur_rs_inquiry_sync();
    test_cdb_capacity_and_rw_vectors();
    test_rw_validation_boundaries();
    test_command_upiu();
    test_response_outcomes();
    test_response_format_errors();
    test_sense_parse();
    if (g_fail != 0) {
        printf("UFS-SCSI-TEST-FAIL %d\n", g_fail);
        return 1;
    }
    printf("UFS-SCSI-TEST-OK\n");
    return 0;
}
