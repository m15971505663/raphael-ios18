/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for boot/uefi minimal environment (T-M1-07).
 *
 * Synthetic FAT16/FAT32 fixtures live entirely in this test file. Each check
 * prints the defect it catches:
 *   - memory-map merge/alignment/overflow/overlap/query bounds errors and
 *     stale output pointers/structs on failure;
 *   - device path malformed lengths/terminator/trailing bytes/UTF-16 errors;
 *   - handle database duplicate/missing protocol, capacity and stale outputs;
 *   - block device argument/bounds rejection and exact backend error
 *     propagation (backend never called on rejected reads);
 *   - console/input/timer validation and callback error propagation;
 *   - FAT16/FAT32 geometry, directory/LFN lookup, cluster-chain errors
 *     (loop, bad/out-of-range/EOC, truncated image), capacity/truncated file
 *     checks and block error propagation during mount/lookup/load.
 */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "uefi_block.h"
#include "uefi_console.h"
#include "uefi_device_path.h"
#include "uefi_fat.h"
#include "uefi_handle.h"
#include "uefi_input.h"
#include "uefi_mem.h"
#include "uefi_memory.h"
#include "uefi_runtime.h"
#include "uefi_timer.h"

static int failures;

static void check(int condition, const char *defect)
{
    if (!condition) {
        fprintf(stderr, "FAIL: %s\n", defect);
        failures++;
    }
}

/* ------------------------------------------------------------------ */
/* Test block device / FAT image helpers                              */
/* ------------------------------------------------------------------ */

#define FAT_TEST_SECTOR_SIZE 512u
#define FAT_TEST_MAX_ENTRIES_PER_SECTOR (FAT_TEST_SECTOR_SIZE / 32u)

typedef struct test_block_ctx {
    uint8_t *data;
    uint32_t block_size;
    uint64_t block_count;
    uint32_t calls;
    uefi_status_t forced_status;
    uint64_t forced_lba;
    int has_forced_lba;
} test_block_ctx_t;

static uefi_status_t
test_block_read(void *context, uint64_t lba, uint32_t count, void *buffer)
{
    test_block_ctx_t *ctx = (test_block_ctx_t *)context;
    uint64_t bytes;

    if (ctx == NULL || buffer == NULL || count == 0u) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    ctx->calls++;
    if (ctx->forced_status != UEFI_OK &&
        (!ctx->has_forced_lba || ctx->forced_lba == lba)) {
        return ctx->forced_status;
    }
    if (lba >= ctx->block_count ||
        (uint64_t)count > ctx->block_count - lba) {
        return UEFI_ERR_OUT_OF_BOUNDS;
    }
    if (ctx->data == NULL) {
        return UEFI_ERR_IO;
    }
    bytes = (uint64_t)count * (uint64_t)ctx->block_size;
    memcpy(buffer, ctx->data + (size_t)lba * ctx->block_size,
           (size_t)bytes);
    return UEFI_OK;
}

static void block_ctx_clear_forced(test_block_ctx_t *ctx)
{
    ctx->forced_status = UEFI_OK;
    ctx->forced_lba = 0u;
    ctx->has_forced_lba = 0;
}

static void put_le16(uint8_t *destination, uint16_t value)
{
    destination[0] = (uint8_t)(value & 0xffu);
    destination[1] = (uint8_t)((value >> 8) & 0xffu);
}

static void put_le32(uint8_t *destination, uint32_t value)
{
    destination[0] = (uint8_t)(value & 0xffu);
    destination[1] = (uint8_t)((value >> 8) & 0xffu);
    destination[2] = (uint8_t)((value >> 16) & 0xffu);
    destination[3] = (uint8_t)((value >> 24) & 0xffu);
}

typedef struct fat_test_image {
    uint8_t *bytes;
    uint32_t total_sectors;
    uint32_t fat_type;
    uint32_t sectors_per_cluster;
    uint32_t reserved_sectors;
    uint32_t num_fats;
    uint32_t fat_sectors;
    uint32_t root_entries;
    uint32_t root_dir_sectors;
    uint32_t root_dir_lba;
    uint32_t first_data_sector;
    uint32_t cluster_count;
    uint32_t next_free_cluster;
    test_block_ctx_t block_ctx;
    uefi_block_device_t device;
} fat_test_image_t;

typedef struct fat_dir_writer {
    fat_test_image_t *image;
    uint32_t cluster; /* 0 = FAT16 fixed root directory */
    uint32_t slot;
} fat_dir_writer_t;

static void fat_test_abort(const char *message)
{
    fprintf(stderr, "FAT fixture error: %s\n", message);
    exit(2);
}

static void fat_build_image(fat_test_image_t *image,
                            uint32_t fat_type,
                            uint32_t num_fats)
{
    uint8_t *boot;
    uint32_t copy;
    uint64_t layout;

    memset(image, 0, sizeof *image);
    image->fat_type = fat_type;
    image->sectors_per_cluster = 1u;
    image->num_fats = num_fats;
    image->reserved_sectors = fat_type == 16u ? 1u : 32u;
    image->fat_sectors = fat_type == 16u ? 16u : 513u;
    image->root_entries = fat_type == 16u ? 256u : 0u;
    image->total_sectors = fat_type == 16u ? 4139u : 66658u;
    image->root_dir_sectors =
        (image->root_entries * 32u) / FAT_TEST_SECTOR_SIZE;
    layout = (uint64_t)image->reserved_sectors +
             (uint64_t)image->num_fats * image->fat_sectors +
             image->root_dir_sectors;
    image->first_data_sector = (uint32_t)layout;
    image->root_dir_lba =
        image->reserved_sectors + image->num_fats * image->fat_sectors;
    image->cluster_count =
        (image->total_sectors - image->first_data_sector) /
        image->sectors_per_cluster;
    image->next_free_cluster = 3u;
    image->bytes = (uint8_t *)calloc((size_t)image->total_sectors,
                                     FAT_TEST_SECTOR_SIZE);
    if (image->bytes == NULL) {
        fat_test_abort("calloc failed");
    }
    boot = image->bytes;
    boot[0] = 0xebu;
    boot[1] = 0x3cu;
    boot[2] = 0x90u;
    memcpy(boot + 3, "RAPHAEL ", 8);
    put_le16(boot + 11, FAT_TEST_SECTOR_SIZE);
    boot[13] = (uint8_t)image->sectors_per_cluster;
    put_le16(boot + 14, (uint16_t)image->reserved_sectors);
    boot[16] = (uint8_t)image->num_fats;
    put_le16(boot + 17, (uint16_t)image->root_entries);
    if (fat_type == 16u) {
        put_le16(boot + 19, (uint16_t)image->total_sectors);
        put_le16(boot + 22, (uint16_t)image->fat_sectors);
    } else {
        put_le32(boot + 32, image->total_sectors);
        put_le32(boot + 36, image->fat_sectors);
        put_le16(boot + 40, 0u);
        put_le16(boot + 42, 0u);
        put_le32(boot + 44, 2u);
        put_le16(boot + 48, 1u);
        put_le16(boot + 50, 0u);
    }
    boot[21] = 0xf8u;
    put_le16(boot + 24, 18u);
    put_le16(boot + 26, 2u);
    boot[510] = 0x55u;
    boot[511] = 0xaau;

    for (copy = 0u; copy < image->num_fats; copy++) {
        uint8_t *fat = image->bytes +
                       (size_t)(image->reserved_sectors +
                                copy * image->fat_sectors) *
                           FAT_TEST_SECTOR_SIZE;
        if (fat_type == 16u) {
            put_le16(fat + 0, 0xfff8u);
            put_le16(fat + 2, 0xffffu);
        } else {
            put_le32(fat + 0, 0x0ffffff8u);
            put_le32(fat + 4, 0x0fffffffu);
        }
    }

    image->block_ctx.data = image->bytes;
    image->block_ctx.block_size = FAT_TEST_SECTOR_SIZE;
    image->block_ctx.block_count = image->total_sectors;
    block_ctx_clear_forced(&image->block_ctx);
    image->device.context = &image->block_ctx;
    image->device.block_size = FAT_TEST_SECTOR_SIZE;
    image->device.block_count = image->total_sectors;
    image->device.read_blocks = test_block_read;
}

static void fat_free_image(fat_test_image_t *image)
{
    free(image->bytes);
    memset(image, 0, sizeof *image);
}

static void fat_write_fat_entry(fat_test_image_t *image,
                                uint32_t cluster,
                                uint32_t value)
{
    uint32_t entry_size = image->fat_type == 16u ? 2u : 4u;
    uint32_t copy;

    for (copy = 0u; copy < image->num_fats; copy++) {
        uint32_t sector_offset = (cluster * entry_size) /
                                 FAT_TEST_SECTOR_SIZE;
        uint32_t within = (cluster * entry_size) % FAT_TEST_SECTOR_SIZE;
        uint8_t *fat;

        if (sector_offset >= image->fat_sectors) {
            fat_test_abort("FAT entry outside table");
        }
        fat = image->bytes +
              (size_t)(image->reserved_sectors + copy * image->fat_sectors +
                       sector_offset) *
                  FAT_TEST_SECTOR_SIZE;
        if (image->fat_type == 16u) {
            put_le16(fat + within, (uint16_t)value);
        } else {
            put_le32(fat + within, value);
        }
    }
}

static uint32_t fat_alloc_cluster(fat_test_image_t *image)
{
    uint32_t cluster = image->next_free_cluster;

    if (cluster < 2u || cluster > image->cluster_count + 1u) {
        fat_test_abort("cluster allocation past volume");
    }
    image->next_free_cluster++;
    return cluster;
}

static uint32_t fat_alloc_chain(fat_test_image_t *image,
                                const uint8_t *data,
                                uint32_t size)
{
    uint32_t needed;
    uint32_t first;
    uint32_t cluster;
    uint32_t index;
    uint32_t offset = 0u;

    if (size == 0u) {
        return 0u;
    }
    needed = (size + FAT_TEST_SECTOR_SIZE - 1u) / FAT_TEST_SECTOR_SIZE;
    first = image->next_free_cluster;
    for (index = 0u; index < needed; index++) {
        cluster = fat_alloc_cluster(image);
        fat_write_fat_entry(image, cluster,
                            index + 1u == needed
                                ? (image->fat_type == 16u ? 0xffffu
                                                          : 0x0fffffffu)
                                : cluster + 1u);
        if (data != NULL) {
            uint32_t chunk = size - offset;

            if (chunk > FAT_TEST_SECTOR_SIZE) {
                chunk = FAT_TEST_SECTOR_SIZE;
            }
            memcpy(image->bytes +
                       (size_t)(image->first_data_sector +
                                (cluster - 2u) *
                                    image->sectors_per_cluster) *
                           FAT_TEST_SECTOR_SIZE,
                   data + offset, chunk);
            offset += chunk;
        } else {
            memset(image->bytes +
                       (size_t)(image->first_data_sector +
                                (cluster - 2u) *
                                    image->sectors_per_cluster) *
                           FAT_TEST_SECTOR_SIZE,
                   0, FAT_TEST_SECTOR_SIZE);
        }
    }
    return first;
}

static uint32_t fat_dir_cluster_sector(const fat_test_image_t *image,
                                       uint32_t cluster,
                                       uint32_t sector_in_cluster)
{
    return image->first_data_sector +
           (cluster - 2u) * image->sectors_per_cluster + sector_in_cluster;
}

static uint8_t *fat_dir_slot(fat_dir_writer_t *writer)
{
    fat_test_image_t *image = writer->image;
    uint32_t sector;
    uint32_t slot_in_sector;

    if (writer->cluster == 0u) {
        if (writer->slot >= image->root_entries) {
            fat_test_abort("fixed root directory slot overflow");
        }
        sector = image->root_dir_lba +
                 writer->slot / FAT_TEST_MAX_ENTRIES_PER_SECTOR;
        slot_in_sector = writer->slot % FAT_TEST_MAX_ENTRIES_PER_SECTOR;
    } else {
        uint32_t slots_per_cluster =
            image->sectors_per_cluster * FAT_TEST_MAX_ENTRIES_PER_SECTOR;

        if (writer->slot >= slots_per_cluster) {
            fat_test_abort("directory cluster slot overflow");
        }
        sector = fat_dir_cluster_sector(image, writer->cluster,
                                        writer->slot /
                                            FAT_TEST_MAX_ENTRIES_PER_SECTOR);
        slot_in_sector = writer->slot % FAT_TEST_MAX_ENTRIES_PER_SECTOR;
    }
    return image->bytes + (size_t)sector * FAT_TEST_SECTOR_SIZE +
           slot_in_sector * 32u;
}

static void fat_make_short_name(const char *name, uint8_t out[11])
{
    uint32_t index;
    uint32_t base_index = 0u;
    uint32_t ext_index = 0u;
    int in_ext = 0;

    memset(out, ' ', 11u);
    for (index = 0u; name[index] != '\0'; index++) {
        char ch = name[index];

        if (ch == '.') {
            in_ext = 1;
            continue;
        }
        if (ch >= 'a' && ch <= 'z') {
            ch = (char)(ch - 'a' + 'A');
        }
        if (!in_ext) {
            if (base_index < 8u) {
                out[base_index++] = (uint8_t)ch;
            }
        } else if (ext_index < 3u) {
            out[8u + ext_index++] = (uint8_t)ch;
        }
    }
}

static uint8_t fat_test_checksum(const uint8_t short_name[11])
{
    uint8_t sum = 0u;
    uint32_t index;

    for (index = 0u; index < 11u; index++) {
        sum = (uint8_t)(((sum & 1u) != 0u ? 0x80u : 0u) + (sum >> 1) +
                        short_name[index]);
    }
    return sum;
}

static void fat_dir_write_short(fat_dir_writer_t *writer,
                                const uint8_t short_name[11],
                                uint8_t attributes,
                                uint32_t first_cluster,
                                uint32_t size)
{
    uint8_t *entry = fat_dir_slot(writer);

    memset(entry, 0, 32u);
    memcpy(entry, short_name, 11u);
    entry[11] = attributes;
    put_le16(entry + 20, (uint16_t)(first_cluster >> 16));
    put_le16(entry + 26, (uint16_t)(first_cluster & 0xffffu));
    put_le32(entry + 28, size);
    writer->slot++;
}

static void fat_dir_write_lfn_entry(fat_dir_writer_t *writer,
                                    uint32_t total_entries,
                                    uint32_t seq,
                                    uint8_t checksum,
                                    const char *name,
                                    uint32_t name_length)
{
    static const uint32_t offsets[13] = {1u,  3u,  5u,  7u,  9u,  14u, 16u,
                                         18u, 20u, 22u, 24u, 28u, 30u};
    uint8_t *entry = fat_dir_slot(writer);
    uint32_t index;

    memset(entry, 0, 32u);
    entry[0] = (uint8_t)(seq | (seq == total_entries ? 0x40u : 0u));
    entry[11] = 0x0fu;
    entry[12] = 0u;
    entry[13] = checksum;
    for (index = 0u; index < 13u; index++) {
        uint32_t name_index = (seq - 1u) * 13u + index;
        uint16_t code;

        if (name_index < name_length) {
            code = (uint16_t)(uint8_t)name[name_index];
        } else if (name_index == name_length) {
            code = 0u;
        } else {
            code = 0xffffu;
        }
        put_le16(entry + offsets[index], code);
    }
    writer->slot++;
}

static void fat_dir_write_file(fat_dir_writer_t *writer,
                               const char *short_name,
                               const char *long_name,
                               uint8_t attributes,
                               uint32_t first_cluster,
                               uint32_t size,
                               int corrupt_checksum)
{
    uint8_t short11[11];
    uint8_t checksum;

    fat_make_short_name(short_name, short11);
    if (long_name != NULL) {
        uint32_t length = (uint32_t)strlen(long_name);
        uint32_t total = (length + 12u) / 13u;
        uint32_t seq;

        if (total == 0u) {
            total = 1u;
        }
        checksum = fat_test_checksum(short11);
        if (corrupt_checksum) {
            checksum ^= 0x5au;
        }
        for (seq = total; seq > 0u; seq--) {
            fat_dir_write_lfn_entry(writer, total, seq, checksum, long_name,
                                    length);
        }
    }
    fat_dir_write_short(writer, short11, attributes, first_cluster, size);
}

static void fill_pattern(uint8_t *buffer, uint32_t size, uint8_t seed)
{
    uint32_t index;

    for (index = 0u; index < size; index++) {
        buffer[index] = (uint8_t)(seed + (uint8_t)(index * 7u) +
                                  (uint8_t)(index >> 3));
    }
}

static uint8_t *fat_find_root_short_entry(fat_test_image_t *image,
                                          const char *short_name)
{
    uint8_t short11[11];
    uint32_t sector;

    fat_make_short_name(short_name, short11);
    if (image->fat_type != 16u) {
        return NULL;
    }
    for (sector = 0u; sector < image->root_dir_sectors; sector++) {
        uint8_t *base = image->bytes +
                        (size_t)(image->root_dir_lba + sector) *
                            FAT_TEST_SECTOR_SIZE;
        uint32_t slot;

        for (slot = 0u; slot < FAT_TEST_MAX_ENTRIES_PER_SECTOR; slot++) {
            uint8_t *entry = base + slot * 32u;

            if (memcmp(entry, short11, 11u) == 0) {
                return entry;
            }
        }
    }
    return NULL;
}

/* ------------------------------------------------------------------ */
/* Test fixtures for FAT16/FAT32                                      */
/* ------------------------------------------------------------------ */

typedef struct fat16_fixture_info {
    uint32_t efi_cluster;
    uint32_t boot_cluster;
    uint32_t readme_cluster;
    uint32_t longname_cluster;
    uint32_t badlfn_cluster;
} fat16_fixture_info_t;

static void build_fat16_fixture(fat_test_image_t *image,
                                fat16_fixture_info_t *info)
{
    fat_dir_writer_t root;
    fat_dir_writer_t efi_writer;
    fat_dir_writer_t boot_writer;
    uint8_t data[1024];
    uint32_t efi_cluster;
    uint32_t boot_cluster;
    uint32_t readme_cluster;
    uint32_t bootaa_cluster;
    uint32_t longname_cluster;
    uint32_t badlfn_cluster;

    fat_build_image(image, 16u, 2u);
    memset(&root, 0, sizeof root);
    memset(&efi_writer, 0, sizeof efi_writer);
    memset(&boot_writer, 0, sizeof boot_writer);

    fill_pattern(data, 600u, 0x11u);
    readme_cluster = fat_alloc_chain(image, data, 600u);
    efi_cluster = fat_alloc_cluster(image);
    fat_write_fat_entry(image, efi_cluster, 0xffffu);
    boot_cluster = fat_alloc_cluster(image);
    fat_write_fat_entry(image, boot_cluster, 0xffffu);
    fill_pattern(data, 1024u, 0x22u);
    bootaa_cluster = fat_alloc_chain(image, data, 1024u);
    fill_pattern(data, 11u, 0x33u);
    longname_cluster = fat_alloc_chain(image, data, 11u);
    fill_pattern(data, 5u, 0x44u);
    badlfn_cluster = fat_alloc_chain(image, data, 5u);

    root.image = image;
    root.cluster = 0u;
    fat_dir_write_file(&root, "README.TXT", NULL, 0x20u, readme_cluster,
                       600u, 0);
    {
        uint8_t short11[11];

        fat_make_short_name("EFI", short11);
        fat_dir_write_short(&root, short11, 0x10u, efi_cluster, 0u);
    }
    efi_writer.image = image;
    efi_writer.cluster = efi_cluster;
    {
        uint8_t short11[11];

        fat_make_short_name("BOOT", short11);
        fat_dir_write_short(&efi_writer, short11, 0x10u, boot_cluster, 0u);
    }
    boot_writer.image = image;
    boot_writer.cluster = boot_cluster;
    fat_dir_write_file(&boot_writer, "BOOTAA64.EFI", NULL, 0x20u,
                       bootaa_cluster, 1024u, 0);
    fat_dir_write_file(&root, "LONGNA~1.TXT", "VeryLongFileName.txt", 0x20u,
                       longname_cluster, 11u, 0);
    fat_dir_write_file(&root, "BADLFN.TXT", "DifferentName.txt", 0x20u,
                       badlfn_cluster, 5u, 1);
    fat_dir_write_file(&root, "EMPTY.TXT", NULL, 0x20u, 0u, 0u, 0);

    if (info != NULL) {
        info->efi_cluster = efi_cluster;
        info->boot_cluster = boot_cluster;
        info->readme_cluster = readme_cluster;
        info->longname_cluster = longname_cluster;
        info->badlfn_cluster = badlfn_cluster;
    }
}

typedef struct fat32_fixture_info {
    uint32_t kernel_cluster;
    uint32_t longfat_cluster;
    uint32_t efi_cluster;
    uint32_t boot_cluster;
} fat32_fixture_info_t;

static void build_fat32_fixture(fat_test_image_t *image,
                                fat32_fixture_info_t *info)
{
    fat_dir_writer_t root;
    fat_dir_writer_t efi_writer;
    uint8_t data[1024];
    uint32_t kernel_cluster;
    uint32_t longfat_cluster;
    uint32_t efi_cluster;
    uint32_t boot_cluster;
    uint32_t slot;

    fat_build_image(image, 32u, 2u);
    memset(&root, 0, sizeof root);
    memset(&efi_writer, 0, sizeof efi_writer);

    /* Root directory chain spans cluster 2 (all deleted) -> cluster 3. */
    image->next_free_cluster = 4u;
    fat_write_fat_entry(image, 2u, 3u);
    fat_write_fat_entry(image, 3u, 0x0fffffffu);
    for (slot = 0u; slot < FAT_TEST_MAX_ENTRIES_PER_SECTOR; slot++) {
        uint8_t *entry = image->bytes +
                         (size_t)fat_dir_cluster_sector(image, 2u, 0u) *
                             FAT_TEST_SECTOR_SIZE +
                         slot * 32u;
        memset(entry, 0, 32u);
        entry[0] = 0xe5u;
    }

    fill_pattern(data, 600u, 0x55u);
    kernel_cluster = fat_alloc_chain(image, data, 600u);
    fill_pattern(data, 10u, 0x66u);
    longfat_cluster = fat_alloc_chain(image, data, 10u);
    efi_cluster = fat_alloc_cluster(image);
    fat_write_fat_entry(image, efi_cluster, 0x0fffffffu);
    fill_pattern(data, 128u, 0x77u);
    boot_cluster = fat_alloc_chain(image, data, 128u);

    root.image = image;
    root.cluster = 3u;
    fat_dir_write_file(&root, "KERNEL.BIN", NULL, 0x20u, kernel_cluster,
                       600u, 0);
    fat_dir_write_file(&root, "LONGFI~1.TXT", "LongFat.txt", 0x20u,
                       longfat_cluster, 10u, 0);
    {
        uint8_t short11[11];

        fat_make_short_name("EFI", short11);
        fat_dir_write_short(&root, short11, 0x10u, efi_cluster, 0u);
    }
    efi_writer.image = image;
    efi_writer.cluster = efi_cluster;
    fat_dir_write_file(&efi_writer, "BOOTAA64.EFI", NULL, 0x20u,
                       boot_cluster, 128u, 0);

    if (info != NULL) {
        info->kernel_cluster = kernel_cluster;
        info->longfat_cluster = longfat_cluster;
        info->efi_cluster = efi_cluster;
        info->boot_cluster = boot_cluster;
    }
}

/* ------------------------------------------------------------------ */
/* Runtime / memory primitives / memory map                           */
/* ------------------------------------------------------------------ */

static void test_mem_primitives(void)
{
    uint8_t buffer[16];
    uint8_t source[8] = {1, 2, 3, 4, 5, 6, 7, 8};
    uint32_t index;

    uefi_memset(buffer, 0x5a, sizeof buffer);
    check(buffer[0] == 0x5au && buffer[15] == 0x5au,
          "uefi_memset must fill the full byte range");
    uefi_memcpy(buffer, source, sizeof source);
    check(uefi_memcmp(buffer, source, sizeof source) == 0,
          "uefi_memcpy must copy bytes exactly");
    check(uefi_memcmp(buffer, source, sizeof source - 1u) == 0,
          "uefi_memcmp must report equal prefixes");
    buffer[3] ^= 0xffu;
    check(uefi_memcmp(buffer, source, sizeof source) != 0,
          "uefi_memcmp must detect differing bytes");
    for (index = 0u; index < 8u; index++) {
        buffer[index] = (uint8_t)index;
    }
    uefi_memmove(buffer + 2u, buffer, 6u);
    check(buffer[0] == 0u && buffer[1] == 1u && buffer[2] == 0u &&
              buffer[3] == 1u && buffer[7] == 5u,
          "uefi_memmove must handle overlapping forward shifts");
    for (index = 0u; index < 8u; index++) {
        buffer[index] = (uint8_t)index;
    }
    uefi_memmove(buffer, buffer + 2u, 6u);
    check(buffer[0] == 2u && buffer[5] == 7u && buffer[6] == 6u &&
              buffer[7] == 7u,
          "uefi_memmove must handle overlapping backward shifts");
    check(uefi_strlen_bounded("abc", 8u) == 3u &&
              uefi_strlen_bounded("abcd", 3u) == 3u,
          "uefi_strlen_bounded must stop at NUL or max_count");
}

static raphael_boot_memory_region_t
make_region(uint64_t base, uint64_t size, uint32_t kind, uint32_t attributes)
{
    raphael_boot_memory_region_t region;

    region.base = base;
    region.size = size;
    region.kind = kind;
    region.attributes = attributes;
    return region;
}

static void test_memory_map(void)
{
    raphael_boot_memory_region_t descriptors[33];
    uefi_memory_map_t map;
    uefi_memory_map_t sentinel_map;
    const raphael_boot_memory_region_t *region = NULL;
    const raphael_boot_memory_region_t marker =
        make_region(0x1000u, 0x1000u, RAPHAEL_BOOT_MEMORY_RESERVED, 0u);
    raphael_boot_memory_map_t view;
    uint32_t index;

    descriptors[0] =
        make_region(0x90000000u, 0x100000u, RAPHAEL_BOOT_MEMORY_RESERVED, 0u);
    descriptors[1] =
        make_region(0x80000000u, 0x200000u, RAPHAEL_BOOT_MEMORY_USABLE, 0u);
    descriptors[2] =
        make_region(0x80200000u, 0x100000u, RAPHAEL_BOOT_MEMORY_USABLE, 0u);
    descriptors[3] =
        make_region(0x90300000u, 0x100000u, RAPHAEL_BOOT_MEMORY_USABLE, 0u);
    memset(&map, 0x5a, sizeof map);
    memset(&sentinel_map, 0x5a, sizeof sentinel_map);
    check(uefi_memory_map_build(&map, descriptors, 4u) == UEFI_OK,
          "valid memory descriptors must build a map");
    check(map.version == UEFI_MEMORY_MAP_VERSION && map.region_count == 3u,
          "map builder must sort and merge adjacent compatible regions");
    check(map.regions[0].base == 0x80000000u &&
              map.regions[0].size == 0x300000u &&
              map.regions[0].kind == RAPHAEL_BOOT_MEMORY_USABLE &&
              map.regions[1].base == 0x90000000u &&
              map.regions[2].base == 0x90300000u,
          "merged/sorted map must preserve bases sizes and kinds");
    region = &marker;
    check(uefi_memory_map_find_region(&map, 0x80001000u, 0x200000u,
                                      &region) == UEFI_OK &&
              region == &map.regions[0],
          "query must return containing merged region");
    region = &marker;
    check(uefi_memory_map_find_region(&map, 0x802ff000u, 0x1000u,
                                      &region) == UEFI_OK &&
              region == &map.regions[0],
          "query ending exactly at region end must succeed");
    region = &marker;
    check(uefi_memory_map_find_region(&map, 0x80280000u, 0x200000u,
                                      &region) == UEFI_ERR_OUT_OF_BOUNDS &&
              region == &marker,
          "query crossing a region end must fail without writing pointer");
    region = &marker;
    check(uefi_memory_map_find_region(&map, 0x80300000u, 0x1000u,
                                      &region) == UEFI_ERR_OUT_OF_BOUNDS &&
              region == &marker,
          "query in a map hole must fail without leaking a pointer");
    region = &marker;
    check(uefi_memory_map_find_region(&map, 0xfffffffffffff000u, 0x2000u,
                                      &region) == UEFI_ERR_OVERFLOW &&
              region == &marker,
          "query with base+size overflow must fail without writing pointer");
    region = &marker;
    check(uefi_memory_map_find_region(&map, 0x80000000u, 0u, &region) ==
                  UEFI_ERR_INVALID_ARGUMENT &&
              region == &marker,
          "zero-size query must fail without writing pointer");

    /* Adjacent regions with differing attributes must not merge. */
    descriptors[0] = make_region(0x80000000u, 0x10000u,
                                 RAPHAEL_BOOT_MEMORY_USABLE, 0u);
    descriptors[1] = make_region(0x80010000u, 0x10000u,
                                 RAPHAEL_BOOT_MEMORY_USABLE, 1u);
    check(uefi_memory_map_build(&map, descriptors, 2u) == UEFI_OK &&
              map.region_count == 2u,
          "adjacent regions with different attributes must stay separate");

    /* Overlap rejection leaves output untouched. */
    descriptors[0] = make_region(0x80000000u, 0x200000u,
                                 RAPHAEL_BOOT_MEMORY_USABLE, 0u);
    descriptors[1] = make_region(0x80100000u, 0x200000u,
                                 RAPHAEL_BOOT_MEMORY_RESERVED, 0u);
    map = sentinel_map;
    check(uefi_memory_map_build(&map, descriptors, 2u) == UEFI_ERR_OVERLAP &&
              memcmp(&map, &sentinel_map, sizeof map) == 0,
          "overlapping memory regions must fail as OVERLAP untouched");

    /* Page alignment errors. */
    descriptors[0] = make_region(0x80000001u, 0x1000u,
                                 RAPHAEL_BOOT_MEMORY_USABLE, 0u);
    map = sentinel_map;
    check(uefi_memory_map_build(&map, descriptors, 1u) == UEFI_ERR_ALIGNMENT &&
              memcmp(&map, &sentinel_map, sizeof map) == 0,
          "unaligned region base page must fail as ALIGNMENT untouched");
    descriptors[0] = make_region(0x80000000u, 0x1001u,
                                 RAPHAEL_BOOT_MEMORY_USABLE, 0u);
    map = sentinel_map;
    check(uefi_memory_map_build(&map, descriptors, 1u) == UEFI_ERR_ALIGNMENT &&
              memcmp(&map, &sentinel_map, sizeof map) == 0,
          "unaligned region size page must fail as ALIGNMENT untouched");

    /* Overflow/size/kind/count failures. */
    descriptors[0] = make_region(0xfffffffffffff000u, 0x2000u,
                                 RAPHAEL_BOOT_MEMORY_USABLE, 0u);
    map = sentinel_map;
    check(uefi_memory_map_build(&map, descriptors, 1u) == UEFI_ERR_OVERFLOW &&
              memcmp(&map, &sentinel_map, sizeof map) == 0,
          "region base+size overflow must fail as OVERFLOW untouched");
    descriptors[0] = make_region(0x80000000u, 0u,
                                 RAPHAEL_BOOT_MEMORY_USABLE, 0u);
    map = sentinel_map;
    check(uefi_memory_map_build(&map, descriptors, 1u) ==
                  UEFI_ERR_INVALID_ARGUMENT &&
              memcmp(&map, &sentinel_map, sizeof map) == 0,
          "zero-size region must fail as INVALID_ARGUMENT untouched");
    descriptors[0] = make_region(0x80000000u, 0x1000u,
                                 RAPHAEL_BOOT_MEMORY_ADT + 1u, 0u);
    check(uefi_memory_map_build(&map, descriptors, 1u) ==
                  UEFI_ERR_INVALID_ARGUMENT &&
              memcmp(&map, &sentinel_map, sizeof map) == 0,
          "unknown region kind must fail as INVALID_ARGUMENT untouched");
    check(uefi_memory_map_build(&map, NULL, 1u) == UEFI_ERR_INVALID_ARGUMENT &&
              uefi_memory_map_build(NULL, descriptors, 1u) ==
                  UEFI_ERR_INVALID_ARGUMENT &&
              uefi_memory_map_build(&map, descriptors, 0u) ==
                  UEFI_ERR_INVALID_ARGUMENT,
          "NULL/zero-count map build arguments must fail");
    descriptors[0] = make_region(0x80000000u, 0x1000u,
                                 RAPHAEL_BOOT_MEMORY_USABLE, 0u);
    for (index = 1u; index < 33u; index++) {
        descriptors[index] = make_region(0x80000000u + (uint64_t)index * 0x1000u,
                                         0x1000u,
                                         RAPHAEL_BOOT_MEMORY_USABLE, 0u);
    }
    map = sentinel_map;
    check(uefi_memory_map_build(&map, descriptors, 33u) == UEFI_ERR_CAPACITY &&
              memcmp(&map, &sentinel_map, sizeof map) == 0,
          "region count above contract maximum must fail as CAPACITY");

    /* 32 non-adjacent pages accepted. */
    for (index = 0u; index < 32u; index++) {
        descriptors[index] =
            make_region(0x80000000u + (uint64_t)index * 0x2000u, 0x1000u,
                        RAPHAEL_BOOT_MEMORY_RESERVED, 0u);
    }
    check(uefi_memory_map_build(&map, descriptors, 32u) == UEFI_OK &&
              map.region_count == 32u,
          "contract-maximum 32 regions must be accepted");

    /* Contract view preserves pointer and rejects malformed map untouched. */
    memset(&view, 0x5a, sizeof view);
    check(uefi_memory_map_contract_view(&map, &view) == UEFI_OK &&
              view.version == RAPHAEL_BOOT_CONTRACT_VERSION &&
              view.region_count == 32u && view.regions == map.regions,
          "contract view must expose map regions pointer and version");
    map.version = 0u;
    memset(&view, 0x5a, sizeof view);
    {
        raphael_boot_memory_map_t view_sentinel;

        memset(&view_sentinel, 0x5a, sizeof view_sentinel);
        check(uefi_memory_map_contract_view(&map, &view) ==
                      UEFI_ERR_CORRUPT &&
                  memcmp(&view, &view_sentinel, sizeof view) == 0,
              "contract view must fail untouched on invalid map");
    }
}

/* ------------------------------------------------------------------ */
/* Device path                                                        */
/* ------------------------------------------------------------------ */

static uint32_t build_test_device_path(uint8_t *buffer,
                                       const char *ascii_path,
                                       int include_generic)
{
    uint32_t offset = 0u;
    uint32_t length;

    if (include_generic) {
        buffer[0] = 0x01u;
        buffer[1] = 0x01u;
        put_le16(buffer + 2, 8u);
        put_le32(buffer + 4, 0x11223344u);
        offset += 8u;
    }
    length = 4u + 2u * ((uint32_t)strlen(ascii_path) + 1u);
    buffer[offset + 0] = UEFI_DEVICE_PATH_TYPE_MEDIA;
    buffer[offset + 1] = UEFI_DEVICE_PATH_SUBTYPE_FILE_PATH;
    put_le16(buffer + offset + 2, (uint16_t)length);
    {
        uint32_t index;

        for (index = 0u; ascii_path[index] != '\0'; index++) {
            put_le16(buffer + offset + 4u + index * 2u,
                     (uint16_t)(uint8_t)ascii_path[index]);
        }
        put_le16(buffer + offset + 4u + index * 2u, 0u);
    }
    offset += length;
    buffer[offset + 0] = UEFI_DEVICE_PATH_TYPE_END;
    buffer[offset + 1] = UEFI_DEVICE_PATH_SUBTYPE_END;
    put_le16(buffer + offset + 2, 4u);
    return offset + 4u;
}

static void test_device_path(void)
{
    static const char path_text[] = "\\EFI\\BOOT\\BOOTAA64.EFI";
    uint8_t buffer[128];
    uint8_t malformed[128];
    uint32_t size;
    char output[64];
    char sentinel[64];
    uint32_t length = 0xdeadbeefu;

    size = build_test_device_path(buffer, path_text, 1);
    check(uefi_device_path_validate(buffer, size) == UEFI_OK,
          "valid generic+filepath device path must validate");
    memset(output, 'Z', sizeof output);
    check(uefi_device_path_file_path(buffer, size, output, sizeof output,
                                     &length) == UEFI_OK &&
              strcmp(output, path_text) == 0 &&
              length == (uint32_t)strlen(path_text),
          "filepath node must decode UTF-16LE ASCII path with length");
    memset(output, 'Z', sizeof output);
    length = 0xdeadbeefu;
    check(uefi_device_path_file_path(buffer, size, output, 4u, &length) ==
                  UEFI_ERR_BUFFER_TOO_SMALL &&
              output[0] == 'Z' && length == 0xdeadbeefu,
          "too-small filepath output must fail without touching outputs");

    check(uefi_device_path_validate(NULL, size) == UEFI_ERR_INVALID_ARGUMENT &&
              uefi_device_path_validate(buffer, 0u) ==
                  UEFI_ERR_INVALID_ARGUMENT &&
              uefi_device_path_validate(buffer, 2u) == UEFI_ERR_CORRUPT,
          "device path NULL/zero/too-short arguments must fail");

    memcpy(malformed, buffer, size);
    check(uefi_device_path_validate(malformed, size - 1u) == UEFI_ERR_CORRUPT,
          "truncated end node must fail validation");
    memcpy(malformed, buffer, size);
    memcpy(malformed + size, "\x00", 1u);
    check(uefi_device_path_validate(malformed, size + 1u) == UEFI_ERR_CORRUPT,
          "trailing bytes after end node must fail validation");
    memcpy(malformed, buffer, size);
    put_le16(malformed + 2, 2u);
    check(uefi_device_path_validate(malformed, size) == UEFI_ERR_CORRUPT,
          "node length below header size must fail validation");
    memcpy(malformed, buffer, size);
    put_le16(malformed + 2, (uint16_t)(size + 8u));
    check(uefi_device_path_validate(malformed, size) == UEFI_ERR_CORRUPT,
          "node length past buffer end must fail validation");
    memcpy(malformed, buffer, size);
    put_le16(malformed + size - 2u, 6u);
    check(uefi_device_path_validate(malformed, size) == UEFI_ERR_CORRUPT,
          "end node with non-4 length must fail validation");
    memcpy(malformed, buffer, size);
    malformed[size - 4u] = 0x01u;
    check(uefi_device_path_validate(malformed, size) == UEFI_ERR_CORRUPT,
          "mismatched end type/subtype must fail validation");

    /* No FilePath node -> NOT_FOUND, outputs untouched. */
    {
        uint32_t only_generic = 8u + 4u;

        memcpy(malformed, buffer, 8u);
        malformed[8] = UEFI_DEVICE_PATH_TYPE_END;
        malformed[9] = UEFI_DEVICE_PATH_SUBTYPE_END;
        put_le16(malformed + 10, 4u);
        memset(output, 'Q', sizeof output);
        memcpy(sentinel, output, sizeof output);
        length = 0x12345678u;
        check(uefi_device_path_file_path(malformed, only_generic, output,
                                         sizeof output, &length) ==
                      UEFI_ERR_NOT_FOUND &&
                  memcmp(output, sentinel, sizeof output) == 0 &&
                  length == 0x12345678u,
              "missing filepath node must fail untouched");
    }

    /* Odd payload length and missing NUL fail as CORRUPT. */
    {
        uint8_t filepath_only[32];

        memset(filepath_only, 0, sizeof filepath_only);
        filepath_only[0] = UEFI_DEVICE_PATH_TYPE_MEDIA;
        filepath_only[1] = UEFI_DEVICE_PATH_SUBTYPE_FILE_PATH;
        put_le16(filepath_only + 2, 5u);
        filepath_only[4] = 'A';
        filepath_only[5] = UEFI_DEVICE_PATH_TYPE_END;
        filepath_only[6] = UEFI_DEVICE_PATH_SUBTYPE_END;
        put_le16(filepath_only + 7, 4u);
        check(uefi_device_path_file_path(filepath_only, 11u, output,
                                         sizeof output, NULL) ==
                  UEFI_ERR_CORRUPT,
              "odd filepath payload must fail as CORRUPT");

        memset(filepath_only, 0, sizeof filepath_only);
        filepath_only[0] = UEFI_DEVICE_PATH_TYPE_MEDIA;
        filepath_only[1] = UEFI_DEVICE_PATH_SUBTYPE_FILE_PATH;
        put_le16(filepath_only + 2, 8u);
        put_le16(filepath_only + 4, 'A');
        put_le16(filepath_only + 6, 'B');
        filepath_only[8] = UEFI_DEVICE_PATH_TYPE_END;
        filepath_only[9] = UEFI_DEVICE_PATH_SUBTYPE_END;
        put_le16(filepath_only + 10, 4u);
        check(uefi_device_path_file_path(filepath_only, 12u, output,
                                         sizeof output, NULL) ==
                  UEFI_ERR_CORRUPT,
              "filepath payload without UTF-16 NUL must fail as CORRUPT");

        /* Empty path (only NUL) fails as CORRUPT. */
        memset(filepath_only, 0, sizeof filepath_only);
        filepath_only[0] = UEFI_DEVICE_PATH_TYPE_MEDIA;
        filepath_only[1] = UEFI_DEVICE_PATH_SUBTYPE_FILE_PATH;
        put_le16(filepath_only + 2, 6u);
        filepath_only[4] = UEFI_DEVICE_PATH_TYPE_END;
        filepath_only[5] = UEFI_DEVICE_PATH_SUBTYPE_END;
        put_le16(filepath_only + 6, 4u);
        check(uefi_device_path_file_path(filepath_only, 10u, output,
                                         sizeof output, NULL) ==
                  UEFI_ERR_CORRUPT,
              "empty filepath node must fail as CORRUPT");

        /* Non-ASCII UTF-16 code unit fails as UNSUPPORTED. */
        memset(filepath_only, 0, sizeof filepath_only);
        filepath_only[0] = UEFI_DEVICE_PATH_TYPE_MEDIA;
        filepath_only[1] = UEFI_DEVICE_PATH_SUBTYPE_FILE_PATH;
        put_le16(filepath_only + 2, 8u);
        put_le16(filepath_only + 4, 0x00e9u);
        put_le16(filepath_only + 6, 0u);
        filepath_only[8] = UEFI_DEVICE_PATH_TYPE_END;
        filepath_only[9] = UEFI_DEVICE_PATH_SUBTYPE_END;
        put_le16(filepath_only + 10, 4u);
        check(uefi_device_path_file_path(filepath_only, 12u, output,
                                         sizeof output, NULL) ==
                  UEFI_ERR_UNSUPPORTED,
              "non-ASCII filepath code unit must fail as UNSUPPORTED");
    }

    /* Exact capacity (chars + NUL) succeeds. */
    memset(output, 'Z', sizeof output);
    check(uefi_device_path_file_path(buffer, size, output,
                                     (uint32_t)strlen(path_text) + 1u,
                                     &length) == UEFI_OK &&
              strcmp(output, path_text) == 0,
          "exact-capacity filepath output must succeed");
    check(uefi_device_path_file_path(buffer, size, NULL, sizeof output,
                                     &length) == UEFI_ERR_INVALID_ARGUMENT &&
              uefi_device_path_file_path(buffer, size, output, 0u, NULL) ==
                  UEFI_ERR_INVALID_ARGUMENT,
          "NULL/zero-capacity filepath arguments must fail");
}

/* ------------------------------------------------------------------ */
/* Handles                                                            */
/* ------------------------------------------------------------------ */

static uefi_guid_t make_guid(uint8_t seed)
{
    uefi_guid_t guid;
    uint32_t index;

    for (index = 0u; index < 16u; index++) {
        guid.bytes[index] = (uint8_t)(seed + index);
    }
    return guid;
}

static void test_handles(void)
{
    static const char path_text[] = "\\EFI\\BOOT";
    uint8_t path[64];
    uint32_t path_size =
        build_test_device_path(path, path_text, 0);
    uefi_handle_table_t table;
    uefi_handle_t handle1 = 0u;
    uefi_handle_t handle2 = 0u;
    uefi_handle_t located = 0u;
    uefi_handle_t sentinel_handle = 0xdeadbeefu;
    uefi_guid_t guid1 = make_guid(1u);
    uefi_guid_t guid2 = make_guid(2u);
    uefi_guid_t unknown = make_guid(9u);
    int interface1 = 1;
    int interface2 = 2;
    void *found_interface = NULL;
    const void *stored_path = NULL;
    uint32_t stored_size = 0u;
    uint32_t index;

    check(uefi_handle_table_init(&table) == UEFI_OK &&
              table.magic == UEFI_HANDLE_TABLE_MAGIC,
          "handle table init must initialize magic");
    check(uefi_handle_table_init(NULL) == UEFI_ERR_INVALID_ARGUMENT,
          "handle table NULL init must fail");
    check(uefi_handle_register(&table, path, path_size, &handle1) == UEFI_OK &&
              handle1 != UEFI_INVALID_HANDLE,
          "valid handle registration with device path must succeed");
    check(uefi_handle_register(&table, NULL, 0u, &handle2) == UEFI_OK &&
              handle2 != handle1,
          "handle registration without device path must succeed");
    check(uefi_handle_install_protocol(&table, handle1, &guid1,
                                       &interface1) == UEFI_OK &&
              uefi_handle_install_protocol(&table, handle1, &guid2,
                                           &interface2) == UEFI_OK,
          "protocol installation on valid handle must succeed");
    check(uefi_handle_install_protocol(&table, handle1, &guid1,
                                       &interface1) ==
              UEFI_ERR_ALREADY_EXISTS,
          "duplicate protocol GUID on same handle must fail");
    found_interface = NULL;
    check(uefi_handle_get_protocol(&table, handle1, &guid1,
                                   &found_interface) == UEFI_OK &&
              found_interface == &interface1,
          "get_protocol must return installed interface");
    found_interface = &interface1;
    check(uefi_handle_get_protocol(&table, handle1, &unknown,
                                   &found_interface) == UEFI_ERR_NOT_FOUND &&
              found_interface == &interface1,
          "get_protocol unknown GUID must fail without touching output");
    located = 0u;
    found_interface = NULL;
    check(uefi_handle_locate_protocol(&table, &guid2, &located,
                                      &found_interface) == UEFI_OK &&
              located == handle1 && found_interface == &interface2,
          "locate_protocol must return handle and interface");
    located = sentinel_handle;
    found_interface = &interface1;
    check(uefi_handle_locate_protocol(&table, &unknown, &located,
                                      &found_interface) ==
                  UEFI_ERR_NOT_FOUND &&
              located == sentinel_handle &&
              found_interface == &interface1,
          "locate_protocol unknown GUID must fail untouched");
    located = 0u;
    check(uefi_handle_locate_protocol(&table, &guid1, &located, NULL) ==
              UEFI_OK &&
              located == handle1,
          "locate_protocol must support handle-only lookup");
    found_interface = NULL;
    check(uefi_handle_locate_protocol(&table, &guid1, NULL,
                                      &found_interface) == UEFI_OK &&
              found_interface == &interface1,
          "locate_protocol must support interface-only lookup");
    check(uefi_handle_locate_protocol(&table, &guid1, NULL, NULL) ==
              UEFI_ERR_INVALID_ARGUMENT,
          "locate_protocol with no output pointers must fail");

    check(uefi_handle_get_device_path(&table, handle1, &stored_path,
                                      &stored_size) == UEFI_OK &&
              stored_path == path && stored_size == path_size,
          "get_device_path must return registered path");
    stored_path = path;
    stored_size = 123u;
    check(uefi_handle_get_device_path(&table, handle2, &stored_path,
                                      &stored_size) == UEFI_ERR_NOT_FOUND &&
              stored_path == path && stored_size == 123u,
          "get_device_path on pathless handle must fail untouched");
    located = 0u;
    check(uefi_handle_locate_by_device_path(&table, path, path_size,
                                            &located) == UEFI_OK &&
              located == handle1,
          "locate_by_device_path must find matching handle");
    check(uefi_handle_locate_by_device_path(&table, path, path_size - 1u,
                                            &located) == UEFI_ERR_CORRUPT,
          "malformed device path lookup must fail");
    check(uefi_handle_locate_by_device_path(&table, path, path_size, NULL) ==
              UEFI_ERR_INVALID_ARGUMENT,
          "NULL locate_by_device_path output must fail");

    /* Invalid registration/installation arguments and capacity. */
    located = sentinel_handle;
    check(uefi_handle_register(&table, path, 0u, &located) ==
                  UEFI_ERR_INVALID_ARGUMENT &&
              located == sentinel_handle,
          "invalid device path registration must fail untouched");
    check(uefi_handle_register(&table, NULL, path_size, &located) ==
              UEFI_ERR_INVALID_ARGUMENT,
          "NULL device path with non-zero size must fail");
    check(uefi_handle_install_protocol(&table, 99u, &guid1, &interface1) ==
              UEFI_ERR_NOT_FOUND,
          "installing protocol on unknown handle must fail");
    check(uefi_handle_get_protocol(&table, handle1, NULL, &found_interface) ==
              UEFI_ERR_INVALID_ARGUMENT &&
              uefi_handle_get_protocol(&table, handle1, &guid1, NULL) ==
                  UEFI_ERR_INVALID_ARGUMENT,
          "NULL protocol GUID/interface outputs must fail");

    for (index = 0u; index < UEFI_HANDLE_PROTOCOLS_MAX - 2u; index++) {
        uefi_guid_t extra = make_guid((uint8_t)(30u + index));

        check(uefi_handle_install_protocol(&table, handle1, &extra,
                                           &interface1) == UEFI_OK,
              "installing protocols up to per-handle capacity must succeed");
    }
    {
        uefi_guid_t overflow = make_guid(90u);

        check(uefi_handle_install_protocol(&table, handle1, &overflow,
                                           &interface1) ==
                  UEFI_ERR_CAPACITY,
              "protocol count above per-handle capacity must fail");
    }

    for (index = 2u; index < UEFI_HANDLE_MAX; index++) {
        uefi_handle_t extra_handle = 0u;

        check(uefi_handle_register(&table, NULL, 0u, &extra_handle) ==
                  UEFI_OK,
              "registering handles up to table capacity must succeed");
    }
    located = sentinel_handle;
    check(uefi_handle_register(&table, NULL, 0u, &located) ==
                  UEFI_ERR_CAPACITY &&
              located == sentinel_handle,
          "registering handle above capacity must fail untouched");
}

/* ------------------------------------------------------------------ */
/* Block device                                                       */
/* ------------------------------------------------------------------ */

static void test_block_device(void)
{
    uint8_t image[4u * 512u];
    uint8_t buffer[1024];
    uint8_t sentinel[1024];
    test_block_ctx_t ctx;
    uefi_block_device_t device;
    uint32_t index;

    for (index = 0u; index < sizeof image; index++) {
        image[index] = (uint8_t)(index * 13u + 7u);
    }
    memset(&ctx, 0, sizeof ctx);
    ctx.data = image;
    ctx.block_size = 512u;
    ctx.block_count = 4u;
    block_ctx_clear_forced(&ctx);
    device.context = &ctx;
    device.block_size = 512u;
    device.block_count = 4u;
    device.read_blocks = test_block_read;

    check(uefi_block_validate(&device) == UEFI_OK,
          "valid block device must pass validation");
    memset(buffer, 0, sizeof buffer);
    check(uefi_block_read(&device, 1u, 2u, buffer, sizeof buffer) == UEFI_OK &&
              memcmp(buffer, image + 512u, 1024u) == 0 &&
              ctx.calls == 1u,
          "block read must copy requested blocks and call backend once");

    ctx.calls = 0u;
    memset(buffer, 0xaa, sizeof buffer);
    memset(sentinel, 0xaa, sizeof buffer);
    check(uefi_block_read(&device, 1u, 2u, buffer, 1023u) ==
                  UEFI_ERR_BUFFER_TOO_SMALL &&
              memcmp(buffer, sentinel, sizeof buffer) == 0 && ctx.calls == 0u,
          "too-small buffer_size must fail before backend call");
    check(uefi_block_read(&device, 1u, 0u, buffer, sizeof buffer) ==
                  UEFI_ERR_INVALID_ARGUMENT &&
              uefi_block_read(&device, 1u, 1u, NULL, sizeof buffer) ==
                  UEFI_ERR_INVALID_ARGUMENT &&
              ctx.calls == 0u,
          "zero count/NULL buffer must fail before backend call");
    check(uefi_block_read(&device, 4u, 1u, buffer, sizeof buffer) ==
                  UEFI_ERR_OUT_OF_BOUNDS &&
              uefi_block_read(&device, 3u, 2u, buffer, sizeof buffer) ==
                  UEFI_ERR_OUT_OF_BOUNDS &&
              uefi_block_read(&device, UINT64_MAX, 1u, buffer,
                              sizeof buffer) == UEFI_ERR_OUT_OF_BOUNDS &&
              ctx.calls == 0u,
          "out-of-range/overflow LBA reads must fail before backend call");

    ctx.forced_status = -4242;
    ctx.has_forced_lba = 1;
    ctx.forced_lba = 2u;
    check(uefi_block_read(&device, 2u, 1u, buffer, sizeof buffer) == -4242 &&
              ctx.calls == 1u,
          "backend error must propagate unchanged from block read");
    ctx.calls = 0u;
    check(uefi_block_read(&device, 1u, 1u, buffer, sizeof buffer) == UEFI_OK &&
              ctx.calls == 1u,
          "forced error at another LBA must not affect other reads");
    block_ctx_clear_forced(&ctx);

    {
        uefi_block_device_t bad = device;

        bad.block_size = 0u;
        check(uefi_block_validate(&bad) == UEFI_ERR_INVALID_ARGUMENT,
              "zero block size must fail validation");
        bad.block_size = 500u;
        check(uefi_block_validate(&bad) == UEFI_ERR_INVALID_ARGUMENT,
              "non-power-of-two block size must fail validation");
        bad = device;
        bad.block_count = 0u;
        check(uefi_block_validate(&bad) == UEFI_ERR_INVALID_ARGUMENT,
              "zero block count must fail validation");
        bad = device;
        bad.read_blocks = NULL;
        check(uefi_block_validate(&bad) == UEFI_ERR_INVALID_ARGUMENT,
              "missing read callback must fail validation");
        check(uefi_block_validate(NULL) == UEFI_ERR_INVALID_ARGUMENT &&
                  uefi_block_read(NULL, 0u, 1u, buffer, sizeof buffer) ==
                      UEFI_ERR_INVALID_ARGUMENT,
              "NULL block device must fail validation/read");
    }
}

/* ------------------------------------------------------------------ */
/* Console / input / timer                                            */
/* ------------------------------------------------------------------ */

typedef struct console_capture {
    char text[128];
    uint32_t length;
    uefi_status_t result;
    uint32_t calls;
} console_capture_t;

static uefi_status_t
console_capture_write(void *context, const char *data, uint32_t length)
{
    console_capture_t *capture = (console_capture_t *)context;

    capture->calls++;
    if (capture->result != UEFI_OK) {
        return capture->result;
    }
    if (capture->length + length >= sizeof capture->text) {
        return UEFI_ERR_BUFFER_TOO_SMALL;
    }
    memcpy(capture->text + capture->length, data, length);
    capture->length += length;
    capture->text[capture->length] = '\0';
    return UEFI_OK;
}

static void test_console(void)
{
    console_capture_t capture;
    uefi_console_t console;

    memset(&capture, 0, sizeof capture);
    check(uefi_console_init(&console, &capture, NULL) ==
                  UEFI_ERR_INVALID_ARGUMENT &&
              uefi_console_init(NULL, &capture, console_capture_write) ==
                  UEFI_ERR_INVALID_ARGUMENT,
          "console init with NULL callback/console must fail");
    check(uefi_console_init(&console, &capture, console_capture_write) ==
              UEFI_OK,
          "console init with callback must succeed");
    check(uefi_console_puts(&console, "boot: ") == UEFI_OK &&
              uefi_console_put_hex64(&console, 0x0123456789abcdefu) ==
                  UEFI_OK &&
              uefi_console_write(&console, " ok", 3u) == UEFI_OK &&
              strcmp(capture.text, "boot: 0x0123456789abcdef ok") == 0,
          "console output must concatenate strings and 16-digit hex");
    check(uefi_console_write(&console, NULL, 0u) == UEFI_OK &&
              uefi_console_write(&console, NULL, 1u) ==
                  UEFI_ERR_INVALID_ARGUMENT &&
              uefi_console_puts(&console, NULL) == UEFI_ERR_INVALID_ARGUMENT,
          "console NULL/zero writes must follow argument contracts");
    capture.result = -555;
    check(uefi_console_puts(&console, "x") == -555,
          "console callback errors must propagate unchanged");
    check(uefi_console_puts(NULL, "x") == UEFI_ERR_INVALID_ARGUMENT &&
              uefi_console_put_hex64(NULL, 1u) ==
                  UEFI_ERR_INVALID_ARGUMENT,
          "console APIs must reject uninitialized/NULL console");
}

typedef struct input_sequence {
    uefi_boot_key_t keys[4];
    uint32_t count;
    uint32_t index;
    uefi_status_t result;
} input_sequence_t;

static uefi_status_t input_next(void *context, uefi_boot_key_t *out_key)
{
    input_sequence_t *sequence = (input_sequence_t *)context;

    if (sequence->result != UEFI_OK) {
        return sequence->result;
    }
    if (sequence->index >= sequence->count) {
        *out_key = UEFI_BOOT_KEY_NONE;
        return UEFI_OK;
    }
    *out_key = sequence->keys[sequence->index++];
    return UEFI_OK;
}

static void test_input(void)
{
    input_sequence_t sequence;
    uefi_input_t input;
    uefi_boot_key_t key = UEFI_BOOT_KEY_NONE;
    uint32_t index;

    memset(&sequence, 0, sizeof sequence);
    sequence.keys[0] = UEFI_BOOT_KEY_VOLUME_UP;
    sequence.keys[1] = UEFI_BOOT_KEY_VOLUME_DOWN;
    sequence.keys[2] = UEFI_BOOT_KEY_POWER;
    sequence.keys[3] = (uefi_boot_key_t)99;
    sequence.count = 4u;
    check(uefi_input_init(&input, &sequence, NULL) ==
                  UEFI_ERR_INVALID_ARGUMENT &&
              uefi_input_init(NULL, &sequence, input_next) ==
                  UEFI_ERR_INVALID_ARGUMENT,
          "input init must reject NULL callback/input");
    check(uefi_input_init(&input, &sequence, input_next) == UEFI_OK,
          "input init with callback must succeed");
    for (index = 0u; index < 3u; index++) {
        key = UEFI_BOOT_KEY_NONE;
        check(uefi_input_poll(&input, &key) == UEFI_OK &&
                  key == sequence.keys[index],
              "input poll must return callback key sequence");
    }
    key = (uefi_boot_key_t)7;
    check(uefi_input_poll(&input, &key) == UEFI_ERR_CORRUPT &&
              key == (uefi_boot_key_t)7,
          "unknown callback key must fail as CORRUPT untouched");
    sequence.result = -321;
    sequence.index = 0u;
    check(uefi_input_poll(&input, &key) == -321,
          "input callback error must propagate unchanged");
    check(uefi_input_poll(&input, NULL) == UEFI_ERR_INVALID_ARGUMENT &&
              uefi_input_poll(NULL, &key) == UEFI_ERR_INVALID_ARGUMENT,
          "input poll NULL arguments must fail");
}

typedef struct timer_source {
    uint64_t value;
    uefi_status_t result;
} timer_source_t;

static uefi_status_t timer_read(void *context, uint64_t *out_ms)
{
    timer_source_t *source = (timer_source_t *)context;

    if (source->result != UEFI_OK) {
        return source->result;
    }
    *out_ms = source->value;
    return UEFI_OK;
}

static void test_timer(void)
{
    timer_source_t source;
    uefi_timer_t timer;
    uint64_t now = 0u;
    uint64_t sentinel = 0xdeadbeefu;

    source.value = 123456u;
    source.result = UEFI_OK;
    check(uefi_timer_init(&timer, &source, NULL) ==
                  UEFI_ERR_INVALID_ARGUMENT &&
              uefi_timer_init(NULL, &source, timer_read) ==
                  UEFI_ERR_INVALID_ARGUMENT,
          "timer init must reject NULL callback/timer");
    check(uefi_timer_init(&timer, &source, timer_read) == UEFI_OK,
          "timer init with callback must succeed");
    check(uefi_timer_now_ms(&timer, &now) == UEFI_OK && now == 123456u,
          "timer now must return callback milliseconds");
    check(uefi_timer_elapsed_ms(0xfffffffffffffff0u, 0x10u) == 0x20u,
          "timer elapsed must be wrap-safe across 64-bit rollover");
    check(uefi_timer_expired(100u, 199u, 100u) == 0 &&
              uefi_timer_expired(100u, 200u, 100u) != 0 &&
              uefi_timer_expired(100u, 500u, 0u) != 0 &&
              uefi_timer_expired(0xfffffffffffffff0u, 0x10u, 0x20u) != 0,
          "timer deadline check must handle wrap/timeout boundaries");
    source.result = -654;
    now = sentinel;
    check(uefi_timer_now_ms(&timer, &now) == -654 && now == sentinel,
          "timer callback error must propagate without touching output");
    check(uefi_timer_now_ms(&timer, NULL) == UEFI_ERR_INVALID_ARGUMENT &&
              uefi_timer_now_ms(NULL, &now) == UEFI_ERR_INVALID_ARGUMENT,
          "timer NULL arguments must fail");
}

/* ------------------------------------------------------------------ */
/* Runtime aggregator                                                 */
/* ------------------------------------------------------------------ */

static void test_runtime(void)
{
    raphael_boot_memory_region_t regions[2];
    uefi_runtime_t runtime;
    uefi_runtime_t sentinel;
    uefi_runtime_config_t config;

    regions[0] = make_region(0x80000000u, 0x200000u,
                             RAPHAEL_BOOT_MEMORY_BOOTLOADER, 0u);
    regions[1] = make_region(0x90000000u, 0x100000u,
                             RAPHAEL_BOOT_MEMORY_USABLE, 0u);
    config.regions = regions;
    config.region_count = 2u;
    memset(&runtime, 0x5a, sizeof runtime);
    memset(&sentinel, 0x5a, sizeof sentinel);
    check(uefi_runtime_init(&runtime, &config) == UEFI_OK &&
              runtime.magic == UEFI_RUNTIME_MAGIC &&
              runtime.memory_map.region_count == 2u &&
              runtime.handles.magic == UEFI_HANDLE_TABLE_MAGIC,
          "runtime init must build map and initialize handle table");
    check(runtime.console.magic == 0u && runtime.input.magic == 0u &&
              runtime.timer.magic == 0u,
          "runtime init must leave optional services uninitialized");
    check(uefi_runtime_init(&runtime, NULL) == UEFI_ERR_INVALID_ARGUMENT &&
              uefi_runtime_init(NULL, &config) == UEFI_ERR_INVALID_ARGUMENT,
          "runtime init NULL arguments must fail");
    regions[0] = make_region(0x80000000u, 0x200000u,
                             RAPHAEL_BOOT_MEMORY_USABLE, 0u);
    regions[1] = make_region(0x80100000u, 0x100000u,
                             RAPHAEL_BOOT_MEMORY_USABLE, 0u);
    runtime = sentinel;
    check(uefi_runtime_init(&runtime, &config) == UEFI_ERR_OVERLAP &&
              memcmp(&runtime, &sentinel, sizeof runtime) == 0,
          "runtime init failure must leave runtime untouched");
}

/* ------------------------------------------------------------------ */
/* FAT16 tests                                                        */
/* ------------------------------------------------------------------ */

static uefi_status_t
mount_fixture(fat_test_image_t *image,
              uefi_fat_volume_t *volume,
              uint8_t *scratch,
              uint32_t scratch_size)
{
    return uefi_fat_mount(volume, &image->device, scratch, scratch_size);
}

static void test_fat16_valid(void)
{
    fat_test_image_t image;
    fat16_fixture_info_t info;
    uefi_fat_volume_t volume;
    uefi_fat_file_info_t entry;
    uefi_fat_file_info_t sentinel_entry;
    uint8_t scratch[512];
    uint8_t expected[1024];
    uint8_t buffer[2048];
    uint8_t buffer_copy[2048];
    uint32_t size;
    uefi_status_t status;

    build_fat16_fixture(&image, &info);
    memset(&volume, 0x5a, sizeof volume);
    memset(&sentinel_entry, 0x5a, sizeof sentinel_entry);
    status = mount_fixture(&image, &volume, scratch, sizeof scratch);
    check(status == UEFI_OK, "valid FAT16 fixture must mount");
    check(volume.fat_type == 16u && volume.bytes_per_sector == 512u &&
              volume.sectors_per_cluster == 1u &&
              volume.root_entries == 256u && volume.root_dir_sectors == 16u &&
              volume.cluster_count == 4090u &&
              volume.total_sectors == 4139u,
          "FAT16 mount must expose validated geometry");
    check(mount_fixture(&image, &volume, scratch, 511u) ==
                  UEFI_ERR_BUFFER_TOO_SMALL,
          "too-small scratch buffer must fail mount");

    /* Root file lookup, case-insensitivity, leading slash. */
    memset(&entry, 0x5a, sizeof entry);
    check(uefi_fat_lookup(&volume, "README.TXT", &entry) == UEFI_OK &&
              entry.size == 600u && entry.attributes == 0x20u &&
              entry.first_cluster == info.readme_cluster &&
              entry.is_directory == 0u && strcmp(entry.name, "README.TXT") == 0,
          "FAT16 root 8.3 lookup must return file metadata");
    check(uefi_fat_lookup(&volume, "readme.txt", &entry) == UEFI_OK &&
              strcmp(entry.name, "README.TXT") == 0,
          "FAT16 lookup must be ASCII case-insensitive");
    check(uefi_fat_lookup(&volume, "/README.TXT", &entry) == UEFI_OK,
          "FAT16 lookup must allow a leading '/'");
    check(uefi_fat_lookup(&volume, "\\README.TXT", &entry) == UEFI_OK,
          "FAT16 lookup must allow a leading backslash");

    /* Nested directories and mixed separators. */
    check(uefi_fat_lookup(&volume, "EFI", &entry) == UEFI_OK &&
              entry.is_directory == 1u &&
              entry.first_cluster == info.efi_cluster,
          "FAT16 directory lookup must report directory cluster");
    check(uefi_fat_lookup(&volume, "EFI/BOOT", &entry) == UEFI_OK &&
              entry.is_directory == 1u &&
              entry.first_cluster == info.boot_cluster,
          "FAT16 nested directory lookup must traverse subdirectories");
    check(uefi_fat_lookup(&volume, "/efi\\boot/bootaa64.efi", &entry) ==
                  UEFI_OK &&
              entry.size == 1024u && entry.is_directory == 0u &&
              strcmp(entry.name, "BOOTAA64.EFI") == 0,
          "FAT16 nested mixed-separator lookup must resolve boot file");

    /* Multi-entry LFN and short alias, malformed LFN checksum fallback. */
    check(uefi_fat_lookup(&volume, "VeryLongFileName.txt", &entry) == UEFI_OK &&
              entry.size == 11u &&
              strcmp(entry.name, "VeryLongFileName.txt") == 0,
          "FAT16 long filename must resolve via multi-entry LFN");
    check(uefi_fat_lookup(&volume, "VERYLONGFILENAME.TXT", &entry) ==
                  UEFI_OK &&
              strcmp(entry.name, "VeryLongFileName.txt") == 0,
          "FAT16 LFN lookup must be case-insensitive");
    check(uefi_fat_lookup(&volume, "LONGNA~1.TXT", &entry) == UEFI_OK &&
              strcmp(entry.name, "VeryLongFileName.txt") == 0,
          "FAT16 short alias must resolve file with valid LFN");
    check(uefi_fat_lookup(&volume, "BADLFN.TXT", &entry) == UEFI_OK &&
              entry.size == 5u && strcmp(entry.name, "BADLFN.TXT") == 0,
          "FAT16 bad-checksum LFN must fall back to short name");
    check(uefi_fat_lookup(&volume, "DifferentName.txt", &entry) ==
                  UEFI_ERR_NOT_FOUND,
          "FAT16 bad-checksum LFN must not match long name");
    check(uefi_fat_lookup(&volume, "EMPTY.TXT", &entry) == UEFI_OK &&
              entry.size == 0u && entry.first_cluster == 0u,
          "FAT16 empty file metadata must be preserved");

    /* Missing and invalid paths fail untouched. */
    entry = sentinel_entry;
    check(uefi_fat_lookup(&volume, "NOPE.TXT", &entry) ==
                  UEFI_ERR_NOT_FOUND &&
              memcmp(&entry, &sentinel_entry, sizeof entry) == 0,
          "missing FAT16 path must fail NOT_FOUND untouched");
    check(uefi_fat_lookup(&volume, "EFI/NOPE", &entry) ==
              UEFI_ERR_NOT_FOUND,
          "missing file inside FAT16 subdirectory must be NOT_FOUND");
    check(uefi_fat_lookup(&volume, "README.TXT/CHILD", &entry) ==
              UEFI_ERR_NOT_FOUND,
          "trying to traverse through a regular file must fail");
    check(uefi_fat_lookup(&volume, "", &entry) ==
                  UEFI_ERR_INVALID_ARGUMENT &&
              uefi_fat_lookup(&volume, "/", &entry) ==
                  UEFI_ERR_INVALID_ARGUMENT &&
              uefi_fat_lookup(&volume, "EFI/", &entry) ==
                  UEFI_ERR_INVALID_ARGUMENT &&
              uefi_fat_lookup(&volume, "EFI//BOOT", &entry) ==
                  UEFI_ERR_INVALID_ARGUMENT &&
              uefi_fat_lookup(&volume, ".", &entry) ==
                  UEFI_ERR_INVALID_ARGUMENT &&
              uefi_fat_lookup(&volume, "..", &entry) ==
                  UEFI_ERR_INVALID_ARGUMENT &&
              uefi_fat_lookup(&volume, "EFI/../README.TXT", &entry) ==
                  UEFI_ERR_INVALID_ARGUMENT &&
              uefi_fat_lookup(&volume, NULL, &entry) ==
                  UEFI_ERR_INVALID_ARGUMENT,
          "empty/dot/dotdot/duplicate-separator FAT paths must fail");
    check(uefi_fat_lookup(&volume, "README.TXT", NULL) ==
              UEFI_ERR_INVALID_ARGUMENT,
          "FAT lookup with NULL output must fail");

    /* File loading including exact capacity and multi-cluster chains. */
    fill_pattern(expected, 600u, 0x11u);
    memset(buffer, 0xaa, sizeof buffer);
    memset(buffer_copy, 0xaa, sizeof buffer_copy);
    size = 0xdeadbeefu;
    check(uefi_fat_read_file(&volume, "README.TXT", buffer, 600u,
                             &size) == UEFI_OK &&
              size == 600u && memcmp(buffer, expected, 600u) == 0 &&
              buffer[600] == 0xaau,
          "FAT16 multi-cluster file load must copy exact bytes");
    check(uefi_fat_read_file(&volume, "readme.txt", buffer, sizeof buffer,
                             &size) == UEFI_OK &&
              size == 600u && memcmp(buffer, expected, 600u) == 0,
          "FAT16 read_file must be case-insensitive");

    fill_pattern(expected, 1024u, 0x22u);
    memset(buffer, 0, sizeof buffer);
    check(uefi_fat_read_file(&volume, "EFI/BOOT/BOOTAA64.EFI", buffer,
                             1024u, &size) == UEFI_OK &&
              size == 1024u && memcmp(buffer, expected, 1024u) == 0,
          "FAT16 nested boot file load must match fixture bytes");

    fill_pattern(expected, 11u, 0x33u);
    memset(buffer, 0, sizeof buffer);
    check(uefi_fat_read_file(&volume, "VeryLongFileName.txt", buffer, 11u,
                             &size) == UEFI_OK &&
              size == 11u && memcmp(buffer, expected, 11u) == 0,
          "FAT16 multi-entry LFN file load must match fixture bytes");

    /* Too-small capacity fails before modifying buffer/out_size. */
    memset(buffer, 0xaa, sizeof buffer);
    memset(buffer_copy, 0xaa, sizeof buffer_copy);
    size = 0xdeadbeefu;
    check(uefi_fat_read_file(&volume, "README.TXT", buffer, 599u, &size) ==
                  UEFI_ERR_BUFFER_TOO_SMALL &&
              size == 0xdeadbeefu &&
              memcmp(buffer, buffer_copy, sizeof buffer) == 0,
          "too-small file buffer must fail without touching outputs");

    /* Empty file and directory rejection. */
    size = 0xdeadbeefu;
    check(uefi_fat_read_file(&volume, "EMPTY.TXT", NULL, 0u, &size) ==
                  UEFI_OK &&
              size == 0u,
          "empty file read with NULL/zero buffer must succeed");
    memset(buffer, 0xaa, sizeof buffer);
    size = 0xdeadbeefu;
    check(uefi_fat_read_file(&volume, "EMPTY.TXT", buffer, sizeof buffer,
                             &size) == UEFI_OK &&
              size == 0u && buffer[0] == 0xaau,
          "empty file load must not modify buffer");
    size = 0xdeadbeefu;
    check(uefi_fat_read_file(&volume, "EFI", buffer, sizeof buffer, &size) ==
                  UEFI_ERR_IS_DIRECTORY &&
              size == 0xdeadbeefu,
          "loading a directory must fail as IS_DIRECTORY untouched");
    size = 0xdeadbeefu;
    check(uefi_fat_read_file(&volume, "NOPE.TXT", buffer, sizeof buffer,
                             &size) == UEFI_ERR_NOT_FOUND &&
              size == 0xdeadbeefu,
          "loading a missing file must fail as NOT_FOUND");
    check(uefi_fat_read_file(&volume, "README.TXT", buffer, 600u, NULL) ==
                  UEFI_ERR_INVALID_ARGUMENT &&
              uefi_fat_read_file(&volume, "README.TXT", NULL, 600u,
                                 &size) == UEFI_ERR_INVALID_ARGUMENT,
          "read_file NULL output/buffer arguments must fail");

    /* Block error propagation during lookup, load and mount. */
    image.block_ctx.forced_status = -889;
    image.block_ctx.has_forced_lba = 1;
    image.block_ctx.forced_lba = volume.root_dir_lba;
    entry = sentinel_entry;
    check(uefi_fat_lookup(&volume, "README.TXT", &entry) == -889 &&
              memcmp(&entry, &sentinel_entry, sizeof entry) == 0,
          "lookup must propagate block error and leave output untouched");
    block_ctx_clear_forced(&image.block_ctx);

    image.block_ctx.forced_status = -777;
    image.block_ctx.has_forced_lba = 1;
    image.block_ctx.forced_lba =
        volume.first_data_sector + (info.readme_cluster - 2u);
    memset(buffer, 0xaa, sizeof buffer);
    memset(buffer_copy, 0xaa, sizeof buffer_copy);
    size = 0xdeadbeefu;
    check(uefi_fat_read_file(&volume, "README.TXT", buffer, 600u, &size) ==
                  -777 &&
              size == 0xdeadbeefu &&
              memcmp(buffer, buffer_copy, sizeof buffer) == 0,
          "file load must propagate data block error untouched");
    block_ctx_clear_forced(&image.block_ctx);

    image.block_ctx.forced_status = -555;
    image.block_ctx.has_forced_lba = 1;
    image.block_ctx.forced_lba = 0u;
    {
        uefi_fat_volume_t mount_sentinel;
        uefi_fat_volume_t mount_volume;

        memset(&mount_sentinel, 0x5a, sizeof mount_sentinel);
        mount_volume = mount_sentinel;
        status = mount_fixture(&image, &mount_volume, scratch,
                               sizeof scratch);
        check(status == -555 &&
                  memcmp(&mount_volume, &mount_sentinel,
                         sizeof mount_volume) == 0,
              "mount must propagate block error and leave volume untouched");
    }
    block_ctx_clear_forced(&image.block_ctx);

    fat_free_image(&image);
}

static void fat_expect_boot_mutation(fat_test_image_t *image,
                                     const uint8_t *original_boot,
                                     const char *label,
                                     uint32_t offset,
                                     uint32_t value,
                                     uint32_t width,
                                     uefi_status_t expected)
{
    uint8_t *boot = image->bytes;
    uint8_t scratch[512];
    uint8_t volume_color[sizeof(uefi_fat_volume_t)];
    uefi_fat_volume_t volume;
    uefi_status_t status;

    memcpy(boot, original_boot, 512u);
    if (width == 1u) {
        boot[offset] = (uint8_t)value;
    } else if (width == 2u) {
        put_le16(boot + offset, (uint16_t)value);
    } else {
        put_le32(boot + offset, value);
    }
    memset(volume_color, 0x5a, sizeof volume_color);
    memcpy(&volume, volume_color, sizeof volume);
    status = mount_fixture(image, &volume, scratch, sizeof scratch);
    check(status == expected, label);
    check(memcmp(&volume, volume_color, sizeof volume) == 0,
          "failed FAT mount must leave volume untouched");
    memcpy(boot, original_boot, 512u);
}

static void test_fat16_bad_images(void)
{
    fat_test_image_t image;
    fat16_fixture_info_t info;
    uint8_t boot[512];
    uint8_t scratch[1024];
    uefi_fat_volume_t volume;
    uefi_fat_volume_t sentinel_volume;
    uefi_status_t status;

    build_fat16_fixture(&image, &info);
    memcpy(boot, image.bytes, 512u);
    memset(&sentinel_volume, 0x5a, sizeof sentinel_volume);

    /* Basic argument failures. */
    volume = sentinel_volume;
    check(uefi_fat_mount(&volume, NULL, scratch, sizeof scratch) ==
                  UEFI_ERR_INVALID_ARGUMENT &&
              uefi_fat_mount(NULL, &image.device, scratch,
                             sizeof scratch) ==
                  UEFI_ERR_INVALID_ARGUMENT &&
              memcmp(&volume, &sentinel_volume, sizeof volume) == 0,
          "mount NULL arguments must fail untouched");
    volume = sentinel_volume;
    status = mount_fixture(&image, &volume, NULL, sizeof scratch);
    check(status == UEFI_ERR_INVALID_ARGUMENT &&
              memcmp(&volume, &sentinel_volume, sizeof volume) == 0,
          "mount NULL scratch must fail untouched");
    volume = sentinel_volume;
    status = mount_fixture(&image, &volume, scratch, 511u);
    check(status == UEFI_ERR_BUFFER_TOO_SMALL &&
              memcmp(&volume, &sentinel_volume, sizeof volume) == 0,
          "mount small scratch must fail untouched");

    /* BPB field failures. */
    {
        uint8_t bytes[512];

        memcpy(bytes, image.bytes, 512u);
        bytes[510] = 0u;
        memcpy(image.bytes, bytes, 512u);
        volume = sentinel_volume;
        status = mount_fixture(&image, &volume, scratch, sizeof scratch);
        check(status == UEFI_ERR_CORRUPT &&
                  memcmp(&volume, &sentinel_volume, sizeof volume) == 0,
              "bad FAT boot signature must fail as CORRUPT untouched");
        memcpy(image.bytes, boot, 512u);
    }
    fat_expect_boot_mutation(&image, boot,
                             "FAT bytes_per_sector 256 must fail UNSUPPORTED",
                             11u, 256u, 2u, UEFI_ERR_UNSUPPORTED);
    fat_expect_boot_mutation(&image, boot,
                             "FAT bytes_per_sector mismatch must fail UNSUPPORTED",
                             11u, 1024u, 2u, UEFI_ERR_UNSUPPORTED);
    fat_expect_boot_mutation(&image, boot,
                             "FAT zero sectors_per_cluster must fail CORRUPT",
                             13u, 0u, 1u, UEFI_ERR_CORRUPT);
    fat_expect_boot_mutation(&image, boot,
                             "FAT non-power-of-two cluster size must fail CORRUPT",
                             13u, 3u, 1u, UEFI_ERR_CORRUPT);
    fat_expect_boot_mutation(&image, boot,
                             "FAT sectors_per_cluster > 128 must fail CORRUPT",
                             13u, 255u, 1u, UEFI_ERR_CORRUPT);
    fat_expect_boot_mutation(&image, boot,
                             "FAT zero reserved sectors must fail CORRUPT",
                             14u, 0u, 2u, UEFI_ERR_CORRUPT);
    fat_expect_boot_mutation(&image, boot,
                             "FAT zero FAT copies must fail CORRUPT",
                             16u, 0u, 1u, UEFI_ERR_CORRUPT);
    fat_expect_boot_mutation(&image, boot,
                             "FAT more than two FAT copies must fail CORRUPT",
                             16u, 3u, 1u, UEFI_ERR_CORRUPT);
    fat_expect_boot_mutation(&image, boot,
                             "FAT both total sector fields zero must fail CORRUPT",
                             19u, 0u, 2u, UEFI_ERR_CORRUPT);
    fat_expect_boot_mutation(&image, boot,
                             "FAT both total sector fields set must fail CORRUPT",
                             32u, 4139u, 4u, UEFI_ERR_CORRUPT);
    fat_expect_boot_mutation(&image, boot,
                             "FAT both FAT size fields zero must fail CORRUPT",
                             22u, 0u, 2u, UEFI_ERR_CORRUPT);
    fat_expect_boot_mutation(&image, boot,
                             "FAT both FAT size fields set must fail CORRUPT",
                             36u, 16u, 4u, UEFI_ERR_CORRUPT);
    fat_expect_boot_mutation(&image, boot,
                             "FAT16 zero root entries must fail CORRUPT",
                             17u, 0u, 2u, UEFI_ERR_CORRUPT);
    fat_expect_boot_mutation(&image, boot,
                             "FAT16 unaligned root entry count must fail CORRUPT",
                             17u, 1u, 2u, UEFI_ERR_CORRUPT);
    fat_expect_boot_mutation(&image, boot,
                             "FAT12 range cluster count must fail UNSUPPORTED",
                             19u, 149u, 2u, UEFI_ERR_UNSUPPORTED);
    fat_expect_boot_mutation(&image, boot,
                             "FAT table too small for clusters must fail CORRUPT",
                             22u, 1u, 2u, UEFI_ERR_CORRUPT);

    /* FAT32 field in FAT16 cluster range must be rejected. */
    {
        uint8_t bytes[512];

        memcpy(bytes, image.bytes, 512u);
        put_le16(bytes + 22, 0u);
        put_le32(bytes + 36, 16u);
        memcpy(image.bytes, bytes, 512u);
        volume = sentinel_volume;
        status = mount_fixture(&image, &volume, scratch, sizeof scratch);
        check(status == UEFI_ERR_CORRUPT &&
                  memcmp(&volume, &sentinel_volume, sizeof volume) == 0,
              "inconsistent FAT16/FAT32 geometry fields must fail CORRUPT");
        memcpy(image.bytes, boot, 512u);
    }

    /* Device geometry mismatch / unsupported device block sizes. */
    {
        uefi_block_device_t mismatch = image.device;

        mismatch.block_size = 1024u;
        image.block_ctx.block_size = 1024u;
        volume = sentinel_volume;
        status = uefi_fat_mount(&volume, &mismatch, scratch, sizeof scratch);
        check(status == UEFI_ERR_UNSUPPORTED &&
                  memcmp(&volume, &sentinel_volume, sizeof volume) == 0,
              "block device block size mismatch must fail UNSUPPORTED");
        image.block_ctx.block_size = 512u;
    }
    {
        uefi_block_device_t small = image.device;

        small.block_size = 256u;
        volume = sentinel_volume;
        status = uefi_fat_mount(&volume, &small, scratch, sizeof scratch);
        check(status == UEFI_ERR_UNSUPPORTED &&
                  memcmp(&volume, &sentinel_volume, sizeof volume) == 0,
              "block size below 512 must fail UNSUPPORTED");
        small = image.device;
        small.block_size = 8192u;
        volume = sentinel_volume;
        status = uefi_fat_mount(&volume, &small, scratch, sizeof scratch);
        check(status == UEFI_ERR_UNSUPPORTED &&
                  memcmp(&volume, &sentinel_volume, sizeof volume) == 0,
              "block size above 4096 must fail UNSUPPORTED");
    }
    fat_free_image(&image);
}

static void test_fat16_chain_errors(void)
{
    fat_test_image_t image;
    fat16_fixture_info_t info;
    uefi_fat_volume_t volume;
    uefi_fat_file_info_t entry;
    uint8_t scratch[512];
    uint8_t buffer[1024];
    uint8_t buffer_color[1024];
    uint32_t size;
    uint8_t *entry_ptr;
    uint8_t saved_entry[32];
    uint32_t first;

    build_fat16_fixture(&image, &info);
    check(mount_fixture(&image, &volume, scratch, sizeof scratch) == UEFI_OK,
          "FAT16 chain-error fixture must mount");
    check(uefi_fat_lookup(&volume, "README.TXT", &entry) == UEFI_OK,
          "FAT16 chain fixture must find README.TXT");
    first = entry.first_cluster;

    /* Loop in file chain. */
    fat_write_fat_entry(&image, first + 1u, first);
    memset(buffer, 0xaa, sizeof buffer);
    memset(buffer_color, 0xaa, sizeof buffer_color);
    size = 0xdeadbeefu;
    check(uefi_fat_read_file(&volume, "README.TXT", buffer, sizeof buffer,
                             &size) == UEFI_ERR_CORRUPT &&
              size == 0xdeadbeefu &&
              memcmp(buffer, buffer_color, sizeof buffer) == 0,
          "file cluster chain loop must fail CORRUPT untouched");
    fat_write_fat_entry(&image, first + 1u,
                        volume.fat_type == 16u ? 0xffffu : 0x0fffffffu);

    /* Out-of-range next cluster. */
    fat_write_fat_entry(&image, first, volume.cluster_count + 2u);
    size = 0xdeadbeefu;
    check(uefi_fat_read_file(&volume, "README.TXT", buffer, sizeof buffer,
                             &size) == UEFI_ERR_CORRUPT &&
              size == 0xdeadbeefu,
          "file chain out-of-range cluster must fail CORRUPT");
    fat_write_fat_entry(&image, first, first + 1u);

    /* Bad cluster marker. */
    fat_write_fat_entry(&image, first, 0xfff7u);
    size = 0xdeadbeefu;
    check(uefi_fat_read_file(&volume, "README.TXT", buffer, sizeof buffer,
                             &size) == UEFI_ERR_CORRUPT &&
              size == 0xdeadbeefu,
          "file chain bad cluster marker must fail CORRUPT");
    fat_write_fat_entry(&image, first, first + 1u);

    /* Truncated chain (EOC before file size fulfilled): validation must fail
     * before any data bytes are copied into the caller buffer. */
    fat_write_fat_entry(&image, first, 0xffffu);
    memset(buffer, 0xaa, sizeof buffer);
    memset(buffer_color, 0xaa, sizeof buffer_color);
    size = 0xdeadbeefu;
    check(uefi_fat_read_file(&volume, "README.TXT", buffer, sizeof buffer,
                             &size) == UEFI_ERR_CORRUPT &&
              size == 0xdeadbeefu &&
              memcmp(buffer, buffer_color, sizeof buffer) == 0,
          "truncated cluster chain must fail CORRUPT before copying data");
    fat_write_fat_entry(&image, first, first + 1u);
    fat_write_fat_entry(&image, first + 1u, 0xffffu);

    /* Directory entry with invalid first cluster. */
    entry_ptr = fat_find_root_short_entry(&image, "README.TXT");
    check(entry_ptr != NULL, "fixture must expose README.TXT raw entry");
    if (entry_ptr != NULL) {
        memcpy(saved_entry, entry_ptr, 32u);
        put_le16(entry_ptr + 26, 1u);
        put_le16(entry_ptr + 20, 0u);
        check(uefi_fat_lookup(&volume, "README.TXT", &entry) ==
                  UEFI_ERR_CORRUPT,
              "directory entry with invalid cluster must fail CORRUPT");
        /* Also test nonzero size with cluster zero. */
        put_le16(entry_ptr + 26, 0u);
        entry_ptr[31] = 1u;
        entry_ptr[28] = 1u;
        entry_ptr[29] = 0u;
        entry_ptr[30] = 0u;
        check(uefi_fat_lookup(&volume, "README.TXT", &entry) ==
                  UEFI_ERR_CORRUPT,
              "non-empty file with cluster zero must fail CORRUPT");
        memcpy(entry_ptr, saved_entry, 32u);
    }

    /* Subdirectory chain loop detected while scanning for missing entry.
     * Fill remaining directory slots with deleted markers so the scan reaches
     * the cluster chain instead of stopping at an end-of-directory marker. */
    {
        uint8_t *efi_sector =
            image.bytes +
            (size_t)fat_dir_cluster_sector(&image, info.efi_cluster, 0u) *
                FAT_TEST_SECTOR_SIZE;
        uint32_t slot;

        for (slot = 1u; slot < FAT_TEST_MAX_ENTRIES_PER_SECTOR; slot++) {
            efi_sector[slot * 32u] = 0xe5u;
        }
    }
    fat_write_fat_entry(&image, info.efi_cluster, info.efi_cluster);
    check(uefi_fat_lookup(&volume, "EFI/NOPE", &entry) ==
              UEFI_ERR_CORRUPT,
          "directory cluster chain loop must fail CORRUPT");
    fat_write_fat_entry(&image, info.efi_cluster, 0xffffu);

    /* Root directory chain corruption on FAT16 fixed root not applicable;
     * directory entry chain in FAT32 covered below. */
    fat_free_image(&image);
}

/* ------------------------------------------------------------------ */
/* FAT32 tests                                                        */
/* ------------------------------------------------------------------ */

static void test_fat32(void)
{
    fat_test_image_t image;
    fat32_fixture_info_t info;
    uefi_fat_volume_t volume;
    uefi_fat_file_info_t entry;
    uefi_fat_file_info_t sentinel_entry;
    uint8_t scratch[512];
    uint8_t expected[1024];
    uint8_t buffer[2048];
    uint8_t buffer_color[2048];
    uint32_t size;
    uefi_status_t status;
    uint8_t original_total[4];

    build_fat32_fixture(&image, &info);
    memset(&volume, 0x5a, sizeof volume);
    memset(&sentinel_entry, 0x5a, sizeof sentinel_entry);
    status = mount_fixture(&image, &volume, scratch, sizeof scratch);
    check(status == UEFI_OK, "valid FAT32 fixture must mount");
    check(volume.fat_type == 32u && volume.bytes_per_sector == 512u &&
              volume.sectors_per_cluster == 1u &&
              volume.root_entries == 0u && volume.root_dir_sectors == 0u &&
              volume.root_cluster == 2u &&
              volume.cluster_count == 65600u &&
              volume.total_sectors == 66658u,
          "FAT32 mount must expose validated geometry");

    /* Root directory entry is in second root-directory cluster. */
    check(uefi_fat_lookup(&volume, "KERNEL.BIN", &entry) == UEFI_OK &&
              entry.size == 600u && entry.attributes == 0x20u &&
              entry.first_cluster == info.kernel_cluster &&
              entry.is_directory == 0u,
          "FAT32 root chain lookup must find KERNEL.BIN in chained cluster");
    fill_pattern(expected, 600u, 0x55u);
    memset(buffer, 0xaa, sizeof buffer);
    size = 0xdeadbeefu;
    check(uefi_fat_read_file(&volume, "KERNEL.BIN", buffer, 600u, &size) ==
                  UEFI_OK &&
              size == 600u && memcmp(buffer, expected, 600u) == 0 &&
              buffer[600] == 0xaau,
          "FAT32 multi-cluster file load must copy exact bytes");

    check(uefi_fat_lookup(&volume, "LongFat.txt", &entry) == UEFI_OK &&
              entry.size == 10u && strcmp(entry.name, "LongFat.txt") == 0,
          "FAT32 LFN lookup must resolve long filename");
    fill_pattern(expected, 10u, 0x66u);
    memset(buffer, 0, sizeof buffer);
    check(uefi_fat_read_file(&volume, "LONGFI~1.TXT", buffer, 10u,
                             &size) == UEFI_OK &&
              size == 10u && memcmp(buffer, expected, 10u) == 0,
          "FAT32 short alias and LFN load must resolve same file");
    fill_pattern(expected, 128u, 0x77u);
    memset(buffer, 0, sizeof buffer);
    check(uefi_fat_read_file(&volume, "EFI/BOOTAA64.EFI", buffer, 128u,
                             &size) == UEFI_OK &&
              size == 128u && memcmp(buffer, expected, 128u) == 0,
          "FAT32 nested directory file load must match fixture");
    entry = sentinel_entry;
    check(uefi_fat_lookup(&volume, "MISSING.BIN", &entry) ==
                  UEFI_ERR_NOT_FOUND &&
              memcmp(&entry, &sentinel_entry, sizeof entry) == 0,
          "missing FAT32 path must fail NOT_FOUND untouched");

    /* Capacity failure leaves buffer/out_size untouched. */
    memset(buffer, 0xaa, sizeof buffer);
    memset(buffer_color, 0xaa, sizeof buffer_color);
    size = 0xdeadbeefu;
    check(uefi_fat_read_file(&volume, "KERNEL.BIN", buffer, 599u, &size) ==
                  UEFI_ERR_BUFFER_TOO_SMALL &&
              size == 0xdeadbeefu &&
              memcmp(buffer, buffer_color, sizeof buffer) == 0,
          "FAT32 too-small buffer must fail without modifying outputs");

    /* Truncated declared volume (total sectors > device blocks). */
    memcpy(original_total, image.bytes + 32, 4u);
    put_le32(image.bytes + 32, image.total_sectors + 1u);
    {
        uefi_fat_volume_t sentinel_volume;
        uefi_fat_volume_t failed_volume;

        memset(&sentinel_volume, 0x5a, sizeof sentinel_volume);
        failed_volume = sentinel_volume;
        status = mount_fixture(&image, &failed_volume, scratch,
                               sizeof scratch);
        check(status == UEFI_ERR_CORRUPT &&
                  memcmp(&failed_volume, &sentinel_volume,
                         sizeof failed_volume) == 0,
              "FAT32 truncated device image must fail CORRUPT untouched");
    }
    memcpy(image.bytes + 32, original_total, 4u);

    /* FAT32 file chain errors. */
    fat_write_fat_entry(&image, info.kernel_cluster,
                        volume.cluster_count + 2u);
    size = 0xdeadbeefu;
    check(uefi_fat_read_file(&volume, "KERNEL.BIN", buffer, 600u, &size) ==
                  UEFI_ERR_CORRUPT &&
              size == 0xdeadbeefu,
          "FAT32 out-of-range chain cluster must fail CORRUPT");
    fat_write_fat_entry(&image, info.kernel_cluster, info.kernel_cluster + 1u);

    fat_write_fat_entry(&image, info.kernel_cluster, 0x0ffffff7u);
    size = 0xdeadbeefu;
    check(uefi_fat_read_file(&volume, "KERNEL.BIN", buffer, 600u, &size) ==
                  UEFI_ERR_CORRUPT &&
              size == 0xdeadbeefu,
          "FAT32 bad cluster marker must fail CORRUPT");
    fat_write_fat_entry(&image, info.kernel_cluster, info.kernel_cluster + 1u);

    fat_write_fat_entry(&image, info.kernel_cluster, 0x0fffffffu);
    size = 0xdeadbeefu;
    check(uefi_fat_read_file(&volume, "KERNEL.BIN", buffer, 600u, &size) ==
                  UEFI_ERR_CORRUPT &&
              size == 0xdeadbeefu,
          "FAT32 truncated cluster chain must fail CORRUPT");
    fat_write_fat_entry(&image, info.kernel_cluster, info.kernel_cluster + 1u);
    fat_write_fat_entry(&image, info.kernel_cluster + 1u, 0x0fffffffu);

    /* FAT32 root directory chain error propagates during lookup. */
    fat_write_fat_entry(&image, 2u, 0x0ffffff7u);
    entry = sentinel_entry;
    check(uefi_fat_lookup(&volume, "KERNEL.BIN", &entry) ==
                  UEFI_ERR_CORRUPT &&
              memcmp(&entry, &sentinel_entry, sizeof entry) == 0,
          "FAT32 root chain bad cluster must fail CORRUPT untouched");
    fat_write_fat_entry(&image, 2u, 3u);

    /* FAT32 block error during data read propagates unchanged. */
    image.block_ctx.forced_status = -999;
    image.block_ctx.has_forced_lba = 1;
    image.block_ctx.forced_lba =
        volume.first_data_sector + (info.kernel_cluster - 2u);
    memset(buffer, 0xaa, sizeof buffer);
    memset(buffer_color, 0xaa, sizeof buffer_color);
    size = 0xdeadbeefu;
    check(uefi_fat_read_file(&volume, "KERNEL.BIN", buffer, 600u, &size) ==
                  -999 &&
              size == 0xdeadbeefu &&
              memcmp(buffer, buffer_color, sizeof buffer) == 0,
          "FAT32 data block error must propagate exact status");
    block_ctx_clear_forced(&image.block_ctx);

    fat_free_image(&image);
}

int main(void)
{
    test_mem_primitives();
    test_memory_map();
    test_device_path();
    test_handles();
    test_block_device();
    test_console();
    test_input();
    test_timer();
    test_runtime();
    test_fat16_valid();
    test_fat16_bad_images();
    test_fat16_chain_errors();
    test_fat32();

    if (failures != 0) {
        fprintf(stderr, "uefi_host: FAIL (%d failure(s))\n", failures);
        return 1;
    }
    printf("uefi_host: PASS\n");
    return 0;
}
