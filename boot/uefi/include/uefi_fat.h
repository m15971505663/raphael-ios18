/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal read-only FAT16/FAT32 parser and file loader for boot/uefi (T-M1-07).
 *
 * Supports:
 *   - BPB validation, FAT12 rejection, FAT type classification by cluster
 *     count (Microsoft FAT32 specification thresholds 4085 / 65525);
 *   - fixed FAT16 root directory and FAT32 cluster-chained root/subdirectories;
 *   - 8.3 names, ASCII subset of LFN entries (checksum verified) and nested
 *     case-insensitive ASCII path lookup;
 *   - full cluster-chain validation (loop/bounds/bad/EOC/capacity) and file
 *     loading into caller-provided buffers;
 *   - read-only operation; no write paths.
 *
 * The partition's BPB bytes_per_sector must equal the block device logical
 * block size (translation adapters belong to the hardware block backend).
 * LFN characters outside 0x20..0x7e are ignored for path matching/name output.
 */
#ifndef UEFI_FAT_H
#define UEFI_FAT_H

#include "uefi_block.h"
#include "uefi_types.h"

#ifdef __cplusplus
extern "C" {
#endif

/* Microsoft FAT specification maximum long filename length in characters. */
#define UEFI_FAT_MAX_NAME 255u
#define UEFI_FAT_VOLUME_MAGIC 0x56415446u /* "FATV" little-endian */

typedef struct uefi_fat_volume {
    uint32_t magic;
    const uefi_block_device_t *device;
    void *scratch;
    uint32_t scratch_size;
    uint32_t fat_type; /* 16 or 32 */
    uint32_t bytes_per_sector;
    uint32_t sectors_per_cluster;
    uint32_t cluster_bytes;
    uint32_t reserved_sectors;
    uint32_t num_fats;
    uint32_t fat_sectors;
    uint32_t root_entries;
    uint32_t root_dir_sectors;
    uint32_t root_dir_lba;
    uint32_t root_cluster;
    uint32_t total_sectors;
    uint32_t first_data_sector;
    uint32_t cluster_count;
} uefi_fat_volume_t;

typedef struct uefi_fat_file_info {
    uint32_t attributes;
    uint32_t size;
    uint32_t first_cluster;
    uint8_t is_directory;
    char name[UEFI_FAT_MAX_NAME + 1u];
} uefi_fat_file_info_t;

/*
 * Mount a FAT16/FAT32 volume from block 0. `scratch` is caller-owned work
 * memory of at least max(device->block_size, 512) bytes used for one sector
 * at a time; it is reused by all subsequent calls on this read-only volume.
 * On failure *out_volume is left untouched; backend errors are propagated.
 */
uefi_status_t uefi_fat_mount(uefi_fat_volume_t *out_volume,
                             const uefi_block_device_t *device,
                             void *scratch,
                             uint32_t scratch_size);

/*
 * Resolve an ASCII path (leading '/' or '\' optional, '/' or '\' separators,
 * case-insensitive) to a file or directory entry. "." / ".." / empty segments
 * are rejected. On failure *out_info is left untouched.
 */
uefi_status_t uefi_fat_lookup(const uefi_fat_volume_t *volume,
                              const char *path,
                              uefi_fat_file_info_t *out_info);

/*
 * Load a complete regular file into buffer (capacity bytes). The whole cluster
 * chain is validated before data is copied; a too-small buffer fails with
 * BUFFER_TOO_SMALL without touching buffer or *out_size. Directories fail with
 * IS_DIRECTORY. Backend errors propagate unchanged. On failure *out_size is
 * left untouched (data buffer may contain partial data if an I/O error occurs
 * during the copy pass).
 */
uefi_status_t uefi_fat_read_file(const uefi_fat_volume_t *volume,
                                 const char *path,
                                 void *buffer,
                                 uint32_t capacity,
                                 uint32_t *out_size);

#ifdef __cplusplus
}
#endif

#endif /* UEFI_FAT_H */
