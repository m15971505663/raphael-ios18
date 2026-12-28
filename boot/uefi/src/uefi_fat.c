/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal read-only FAT16/FAT32 parser and file loader for boot/uefi
 * (T-M1-07). Every on-disk field is read with explicit little-endian byte
 * loads and validated before use; scratch memory is caller-owned (no heap).
 */
#include "uefi_fat.h"

#include "uefi_mem.h"

#define FAT_DIR_ENTRY_SIZE 32u
#define FAT_DIR_SECTOR_ALIGN 16u
#define FAT_ENTRY_EOC_16 0xfff8u
#define FAT_ENTRY_BAD_16 0xfff7u
#define FAT_ENTRY_EOC_32 0x0ffffff8u
#define FAT_ENTRY_BAD_32 0x0ffffff7u
#define FAT_CLUSTER_MAX_32 0x0fffffeeu
#define FAT_TYPE16_MIN_CLUSTERS 4085u
#define FAT_TYPE32_MIN_CLUSTERS 65525u
#define FAT_LFN_ENTRIES_MAX 20u
#define FAT_LFN_CHARS_PER_ENTRY 13u
#define FAT_LFN_CHARS_MAX (FAT_LFN_ENTRIES_MAX * FAT_LFN_CHARS_PER_ENTRY)

typedef struct fat_scan_state {
    const char *target;
    uint32_t target_length;
    int found;
    uefi_fat_file_info_t found_info;
    int lfn_active;
    int lfn_valid;
    uint32_t lfn_expected_seq;
    uint32_t lfn_total_entries;
    uint8_t lfn_checksum;
    uint16_t lfn_chars[FAT_LFN_CHARS_MAX];
} fat_scan_state_t;

static uint16_t fat_load_u16(const uint8_t *bytes)
{
    return (uint16_t)((uint16_t)bytes[0] | ((uint16_t)bytes[1] << 8));
}

static uint32_t fat_load_u32(const uint8_t *bytes)
{
    return (uint32_t)bytes[0] | ((uint32_t)bytes[1] << 8) |
           ((uint32_t)bytes[2] << 16) | ((uint32_t)bytes[3] << 24);
}

static uefi_status_t fat_validate_volume(const uefi_fat_volume_t *volume)
{
    uefi_status_t status;

    if (volume == NULL || volume->magic != UEFI_FAT_VOLUME_MAGIC ||
        volume->device == NULL || volume->scratch == NULL) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    if (volume->fat_type != 16u && volume->fat_type != 32u) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    if (volume->bytes_per_sector < 512u ||
        volume->bytes_per_sector > 4096u ||
        volume->scratch_size < volume->bytes_per_sector) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    status = uefi_block_validate(volume->device);
    if (status != UEFI_OK) {
        return status;
    }
    return UEFI_OK;
}

static uefi_status_t
fat_load_sector(const uefi_fat_volume_t *volume, uint32_t sector)
{
    if (sector >= volume->total_sectors) {
        return UEFI_ERR_CORRUPT;
    }
    return uefi_block_read(volume->device, (uint64_t)sector, 1u,
                           volume->scratch, (uint64_t)volume->scratch_size);
}

static int fat_cluster_valid(const uefi_fat_volume_t *volume, uint32_t cluster)
{
    return cluster >= 2u && cluster <= volume->cluster_count + 1u;
}

static uefi_status_t
fat_next_cluster(const uefi_fat_volume_t *volume,
                 uint32_t cluster,
                 uint32_t *out_next,
                 int *out_eoc)
{
    uint32_t entry_size = volume->fat_type == 16u ? 2u : 4u;
    uint64_t offset;
    uint32_t sector_offset;
    uint32_t within_sector;
    uint32_t sector;
    const uint8_t *bytes;
    uint32_t value;
    uefi_status_t status;

    if (!fat_cluster_valid(volume, cluster)) {
        return UEFI_ERR_CORRUPT;
    }
    offset = (uint64_t)cluster * (uint64_t)entry_size;
    sector_offset = (uint32_t)(offset / (uint64_t)volume->bytes_per_sector);
    within_sector = (uint32_t)(offset %
                               (uint64_t)volume->bytes_per_sector);
    if (sector_offset >= volume->fat_sectors) {
        return UEFI_ERR_CORRUPT;
    }
    sector = volume->reserved_sectors + sector_offset;
    status = fat_load_sector(volume, sector);
    if (status != UEFI_OK) {
        return status;
    }
    bytes = (const uint8_t *)volume->scratch + within_sector;
    if (volume->fat_type == 16u) {
        value = fat_load_u16(bytes);
        if (value == FAT_ENTRY_BAD_16) {
            return UEFI_ERR_CORRUPT;
        }
        if (value >= FAT_ENTRY_EOC_16) {
            *out_eoc = 1;
            *out_next = 0u;
            return UEFI_OK;
        }
    } else {
        value = fat_load_u32(bytes) & 0x0fffffffu;
        if (value == FAT_ENTRY_BAD_32) {
            return UEFI_ERR_CORRUPT;
        }
        if (value >= FAT_ENTRY_EOC_32) {
            *out_eoc = 1;
            *out_next = 0u;
            return UEFI_OK;
        }
    }
    if (value < 2u || value > volume->cluster_count + 1u) {
        return UEFI_ERR_CORRUPT;
    }
    *out_eoc = 0;
    *out_next = value;
    return UEFI_OK;
}

static uint8_t fat_short_checksum(const uint8_t short_name[11])
{
    uint8_t sum = 0u;
    uint32_t index;

    for (index = 0u; index < 11u; index++) {
        sum = (uint8_t)(((sum & 1u) != 0u ? 0x80u : 0u) + (sum >> 1) +
                        short_name[index]);
    }
    return sum;
}

static void fat_scan_reset_lfn(fat_scan_state_t *state)
{
    state->lfn_active = 0;
    state->lfn_valid = 0;
    state->lfn_expected_seq = 0u;
    state->lfn_total_entries = 0u;
    state->lfn_checksum = 0u;
}

static void
fat_scan_store_lfn_chars(fat_scan_state_t *state,
                         const uint8_t *entry,
                         uint32_t seq)
{
    uint32_t base = (seq - 1u) * FAT_LFN_CHARS_PER_ENTRY;
    uint32_t index;

    for (index = 0u; index < 5u; index++) {
        state->lfn_chars[base + index] =
            fat_load_u16(entry + 1u + index * 2u);
    }
    for (index = 0u; index < 6u; index++) {
        state->lfn_chars[base + 5u + index] =
            fat_load_u16(entry + 14u + index * 2u);
    }
    for (index = 0u; index < 2u; index++) {
        state->lfn_chars[base + 11u + index] =
            fat_load_u16(entry + 28u + index * 2u);
    }
}

static void
fat_scan_lfn_entry(fat_scan_state_t *state, const uint8_t *entry)
{
    uint8_t ordinal = entry[0];
    uint32_t seq = (uint32_t)(ordinal & 0x1fu);
    int is_last = (ordinal & 0x40u) != 0u;
    uint32_t index;

    if ((ordinal & 0x80u) != 0u || seq == 0u ||
        seq > FAT_LFN_ENTRIES_MAX || entry[12] != 0u || entry[26] != 0u ||
        entry[27] != 0u) {
        state->lfn_active = 0;
        state->lfn_valid = 0;
        return;
    }
    if (is_last) {
        for (index = 0u; index < FAT_LFN_CHARS_MAX; index++) {
            state->lfn_chars[index] = 0xffffu;
        }
        state->lfn_active = 1;
        state->lfn_valid = 1;
        state->lfn_total_entries = seq;
        state->lfn_expected_seq = seq - 1u;
        state->lfn_checksum = entry[13];
        fat_scan_store_lfn_chars(state, entry, seq);
        return;
    }
    if (!state->lfn_active || !state->lfn_valid ||
        seq != state->lfn_expected_seq || entry[13] != state->lfn_checksum) {
        state->lfn_active = 0;
        state->lfn_valid = 0;
        return;
    }
    fat_scan_store_lfn_chars(state, entry, seq);
    state->lfn_expected_seq = seq - 1u;
}

static int
fat_scan_decode_lfn(const fat_scan_state_t *state,
                    char *out_name,
                    uint32_t *out_length,
                    int *out_ascii_ok)
{
    uint32_t max_chars = state->lfn_total_entries * FAT_LFN_CHARS_PER_ENTRY;
    uint32_t length = 0u;
    uint32_t index;
    int ascii_ok = 1;

    if (!state->lfn_active || !state->lfn_valid ||
        state->lfn_expected_seq != 0u || state->lfn_total_entries == 0u) {
        return 0;
    }
    while (length < max_chars && state->lfn_chars[length] != 0u &&
           state->lfn_chars[length] != 0xffffu) {
        length++;
    }
    if (length == 0u || length > UEFI_FAT_MAX_NAME) {
        return 0;
    }
    for (index = length; index < max_chars; index++) {
        if (state->lfn_chars[index] != 0u &&
            state->lfn_chars[index] != 0xffffu) {
            return 0;
        }
    }
    for (index = 0u; index < length; index++) {
        uint16_t code = state->lfn_chars[index];

        if (code < 0x20u || code > 0x7eu || code == (uint16_t)'/' ||
            code == (uint16_t)'\\') {
            ascii_ok = 0;
            out_name[index] = '?';
        } else {
            out_name[index] = (char)code;
        }
    }
    out_name[length] = '\0';
    *out_length = length;
    *out_ascii_ok = ascii_ok;
    return 1;
}

static void
fat_scan_build_short(const uint8_t *entry,
                     char *out_name,
                     uint32_t *out_length,
                     int *out_ascii_ok)
{
    uint32_t base_length = 8u;
    uint32_t ext_length = 3u;
    uint32_t index;
    int ascii_ok = 1;
    uint32_t length = 0u;

    while (base_length > 0u && entry[base_length - 1u] == ' ') {
        base_length--;
    }
    while (ext_length > 0u && entry[8u + ext_length - 1u] == ' ') {
        ext_length--;
    }
    if (base_length == 0u) {
        ascii_ok = 0;
    }
    for (index = 0u; index < base_length; index++) {
        uint8_t byte = entry[index];

        if (byte < 0x21u || byte > 0x7eu || byte == '/' ||
            byte == '\\' || (index == 0u && byte == 0x05u)) {
            ascii_ok = 0;
        }
    }
    for (index = 0u; index < ext_length; index++) {
        uint8_t byte = entry[8u + index];

        if (byte < 0x21u || byte > 0x7eu || byte == '/' ||
            byte == '\\') {
            ascii_ok = 0;
        }
    }
    for (index = 0u; index < base_length; index++) {
        out_name[length++] = (char)entry[index];
    }
    if (ext_length > 0u) {
        out_name[length++] = '.';
        for (index = 0u; index < ext_length; index++) {
            out_name[length++] = (char)entry[8u + index];
        }
    }
    out_name[length] = '\0';
    *out_length = length;
    *out_ascii_ok = ascii_ok;
}

static int
fat_char_equal_ci(char left, char right)
{
    if (left >= 'a' && left <= 'z') {
        left = (char)(left - 'a' + 'A');
    }
    if (right >= 'a' && right <= 'z') {
        right = (char)(right - 'a' + 'A');
    }
    return left == right;
}

static int
fat_name_matches(const char *name,
                 uint32_t name_length,
                 const char *target,
                 uint32_t target_length)
{
    uint32_t index;

    if (name_length != target_length) {
        return 0;
    }
    for (index = 0u; index < name_length; index++) {
        if (!fat_char_equal_ci(name[index], target[index])) {
            return 0;
        }
    }
    return 1;
}

static uefi_status_t
fat_scan_sector(const uefi_fat_volume_t *volume,
                fat_scan_state_t *state,
                const uint8_t *sector,
                int *out_stop)
{
    uint32_t entries_per_sector = volume->bytes_per_sector / FAT_DIR_ENTRY_SIZE;
    uint32_t slot;

    for (slot = 0u; slot < entries_per_sector; slot++) {
        const uint8_t *entry = sector + slot * FAT_DIR_ENTRY_SIZE;
        uint8_t first = entry[0];
        uint8_t attributes = entry[11];
        char short_name[13];
        uint32_t short_length = 0u;
        int short_ascii_ok = 0;
        char lfn_name[UEFI_FAT_MAX_NAME + 1u];
        uint32_t lfn_length = 0u;
        int lfn_ascii_ok = 0;
        int lfn_decoded = 0;
        int match_short;
        int match_lfn;
        const char *chosen_name;
        uint32_t chosen_length;
        uint32_t first_cluster;
        uint32_t file_size;
        int is_directory;

        if (first == 0x00u) {
            fat_scan_reset_lfn(state);
            *out_stop = 1;
            return UEFI_OK;
        }
        if (first == 0xe5u) {
            fat_scan_reset_lfn(state);
            continue;
        }
        if (attributes == 0x0fu) {
            fat_scan_lfn_entry(state, entry);
            continue;
        }
        if ((attributes & 0x08u) != 0u) {
            fat_scan_reset_lfn(state);
            continue;
        }

        fat_scan_build_short(entry, short_name, &short_length,
                             &short_ascii_ok);
        if (state->lfn_active && state->lfn_valid &&
            state->lfn_expected_seq == 0u &&
            state->lfn_checksum == fat_short_checksum(entry)) {
            lfn_decoded = fat_scan_decode_lfn(state, lfn_name, &lfn_length,
                                              &lfn_ascii_ok);
        }
        match_short = short_ascii_ok &&
                      fat_name_matches(short_name, short_length, state->target,
                                       state->target_length);
        match_lfn = lfn_decoded && lfn_ascii_ok &&
                    fat_name_matches(lfn_name, lfn_length, state->target,
                                     state->target_length);
        if (!match_short && !match_lfn) {
            fat_scan_reset_lfn(state);
            continue;
        }

        if (lfn_decoded && lfn_ascii_ok) {
            chosen_name = lfn_name;
            chosen_length = lfn_length;
        } else {
            chosen_name = short_name;
            chosen_length = short_length;
        }
        is_directory = (attributes & 0x10u) != 0u ? 1 : 0;
        file_size = fat_load_u32(entry + 28);
        first_cluster = (uint32_t)fat_load_u16(entry + 26);
        if (volume->fat_type == 32u) {
            first_cluster |= (uint32_t)fat_load_u16(entry + 20) << 16;
            first_cluster &= 0x0fffffffu;
        }
        if (is_directory || file_size > 0u) {
            if (!fat_cluster_valid(volume, first_cluster)) {
                return UEFI_ERR_CORRUPT;
            }
        } else if (first_cluster != 0u &&
                   !fat_cluster_valid(volume, first_cluster)) {
            return UEFI_ERR_CORRUPT;
        }

        uefi_memset(&state->found_info, 0, sizeof state->found_info);
        state->found_info.attributes = attributes;
        state->found_info.size = file_size;
        state->found_info.first_cluster = first_cluster;
        state->found_info.is_directory = (uint8_t)is_directory;
        uefi_memcpy(state->found_info.name, chosen_name, chosen_length + 1u);
        state->found = 1;
        fat_scan_reset_lfn(state);
        *out_stop = 1;
        return UEFI_OK;
    }
    *out_stop = 0;
    return UEFI_OK;
}

static uefi_status_t
fat_find_in_directory(const uefi_fat_volume_t *volume,
                      uint32_t directory_cluster,
                      const char *target,
                      uint32_t target_length,
                      uefi_fat_file_info_t *out_info,
                      int *out_found)
{
    fat_scan_state_t state;
    uefi_status_t status;

    uefi_memset(&state, 0, sizeof state);
    state.target = target;
    state.target_length = target_length;

    if (directory_cluster == 0u) {
        uint32_t sector_index;

        if (volume->fat_type != 16u || volume->root_dir_sectors == 0u) {
            return UEFI_ERR_CORRUPT;
        }
        for (sector_index = 0u; sector_index < volume->root_dir_sectors;
             sector_index++) {
            int stop = 0;

            status = fat_load_sector(volume,
                                     volume->root_dir_lba + sector_index);
            if (status != UEFI_OK) {
                return status;
            }
            status = fat_scan_sector(volume, &state,
                                     (const uint8_t *)volume->scratch, &stop);
            if (status != UEFI_OK) {
                return status;
            }
            if (stop) {
                break;
            }
        }
    } else {
        uint32_t cluster = directory_cluster;
        uint32_t visited = 0u;
        int done = 0;

        while (!done) {
            uint32_t sector_index;
            int eoc = 0;
            uint32_t next_cluster = 0u;

            if (!fat_cluster_valid(volume, cluster)) {
                return UEFI_ERR_CORRUPT;
            }
            visited++;
            if (visited > volume->cluster_count) {
                return UEFI_ERR_CORRUPT;
            }
            for (sector_index = 0u;
                 sector_index < volume->sectors_per_cluster; sector_index++) {
                uint64_t sector64 =
                    (uint64_t)volume->first_data_sector +
                    ((uint64_t)cluster - 2u) *
                        (uint64_t)volume->sectors_per_cluster +
                    (uint64_t)sector_index;
                int stop = 0;

                if (sector64 >= (uint64_t)volume->total_sectors) {
                    return UEFI_ERR_CORRUPT;
                }
                status = fat_load_sector(volume, (uint32_t)sector64);
                if (status != UEFI_OK) {
                    return status;
                }
                status = fat_scan_sector(volume, &state,
                                         (const uint8_t *)volume->scratch,
                                         &stop);
                if (status != UEFI_OK) {
                    return status;
                }
                if (stop) {
                    done = 1;
                    break;
                }
            }
            if (done) {
                break;
            }
            status = fat_next_cluster(volume, cluster, &next_cluster, &eoc);
            if (status != UEFI_OK) {
                return status;
            }
            if (eoc) {
                break;
            }
            cluster = next_cluster;
        }
    }

    if (state.found) {
        uefi_memcpy(out_info, &state.found_info, sizeof state.found_info);
        *out_found = 1;
    } else {
        *out_found = 0;
    }
    return UEFI_OK;
}

static int
fat_path_segment_valid(const char *segment, uint32_t length)
{
    uint32_t index;

    if (length == 0u || length > UEFI_FAT_MAX_NAME) {
        return 0;
    }
    if ((length == 1u && segment[0] == '.') ||
        (length == 2u && segment[0] == '.' && segment[1] == '.')) {
        return 0;
    }
    for (index = 0u; index < length; index++) {
        unsigned char byte = (unsigned char)segment[index];

        if (byte < 0x20u || byte > 0x7eu || byte == '/' || byte == '\\') {
            return 0;
        }
    }
    return 1;
}

static uefi_status_t
fat_lookup_internal(const uefi_fat_volume_t *volume,
                    const char *path,
                    uefi_fat_file_info_t *out_info)
{
    const char *cursor;
    uint32_t directory_cluster;
    uefi_fat_file_info_t entry;
    uefi_status_t status;

    if (path == NULL || path[0] == '\0') {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    cursor = path;
    if (*cursor == '/' || *cursor == '\\') {
        cursor++;
    }
    if (*cursor == '\0') {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    directory_cluster = volume->fat_type == 32u ? volume->root_cluster : 0u;

    for (;;) {
        const char *segment = cursor;
        uint32_t segment_length;
        int has_more;
        int found = 0;

        while (*cursor != '\0' && *cursor != '/' && *cursor != '\\') {
            cursor++;
        }
        segment_length = (uint32_t)(cursor - segment);
        if (!fat_path_segment_valid(segment, segment_length)) {
            return UEFI_ERR_INVALID_ARGUMENT;
        }
        has_more = (*cursor != '\0');
        status = fat_find_in_directory(volume, directory_cluster, segment,
                                       segment_length, &entry, &found);
        if (status != UEFI_OK) {
            return status;
        }
        if (!found) {
            return UEFI_ERR_NOT_FOUND;
        }
        if (!has_more) {
            uefi_memcpy(out_info, &entry, sizeof entry);
            return UEFI_OK;
        }
        if (!entry.is_directory) {
            return UEFI_ERR_NOT_FOUND;
        }
        cursor++;
        if (*cursor == '\0' || *cursor == '/' || *cursor == '\\') {
            return UEFI_ERR_INVALID_ARGUMENT;
        }
        directory_cluster = entry.first_cluster;
    }
}

static uefi_status_t
fat_mount_parse(const uefi_block_device_t *device,
                void *scratch,
                uint32_t scratch_size,
                uefi_fat_volume_t *out_volume)
{
    const uint8_t *boot = (const uint8_t *)scratch;
    uefi_fat_volume_t temp;
    uint32_t bytes_per_sector;
    uint32_t sectors_per_cluster;
    uint32_t reserved_sectors;
    uint32_t num_fats;
    uint32_t root_entries;
    uint32_t total16;
    uint32_t total32;
    uint32_t fat16;
    uint32_t fat32;
    uint32_t root_cluster;
    uint32_t total_sectors;
    uint32_t fat_sectors;
    uint32_t root_dir_sectors;
    uint64_t root_dir_bytes;
    uint64_t layout_sectors;
    uint64_t data_sectors;
    uint64_t cluster_count64;
    uint64_t fat_bytes;
    uint64_t fat_entries;
    uefi_status_t status;

    status = uefi_block_validate(device);
    if (status != UEFI_OK) {
        return status;
    }
    if (scratch == NULL) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    if (device->block_size < 512u || device->block_size > 4096u) {
        return UEFI_ERR_UNSUPPORTED;
    }
    if (scratch_size < device->block_size) {
        return UEFI_ERR_BUFFER_TOO_SMALL;
    }
    status = uefi_block_read(device, 0u, 1u, scratch,
                             (uint64_t)scratch_size);
    if (status != UEFI_OK) {
        return status;
    }
    if (boot[510] != 0x55u || boot[511] != 0xaau) {
        return UEFI_ERR_CORRUPT;
    }

    bytes_per_sector = fat_load_u16(boot + 11);
    sectors_per_cluster = boot[13];
    reserved_sectors = fat_load_u16(boot + 14);
    num_fats = boot[16];
    root_entries = fat_load_u16(boot + 17);
    total16 = fat_load_u16(boot + 19);
    fat16 = fat_load_u16(boot + 22);
    total32 = fat_load_u32(boot + 32);
    fat32 = fat_load_u32(boot + 36);
    root_cluster = fat_load_u32(boot + 44);

    if (bytes_per_sector != 512u && bytes_per_sector != 1024u &&
        bytes_per_sector != 2048u && bytes_per_sector != 4096u) {
        return UEFI_ERR_UNSUPPORTED;
    }
    if (bytes_per_sector != device->block_size) {
        return UEFI_ERR_UNSUPPORTED;
    }
    if (sectors_per_cluster == 0u || sectors_per_cluster > 128u ||
        (sectors_per_cluster & (sectors_per_cluster - 1u)) != 0u) {
        return UEFI_ERR_CORRUPT;
    }
    if (reserved_sectors == 0u || num_fats < 1u || num_fats > 2u) {
        return UEFI_ERR_CORRUPT;
    }
    if ((total16 != 0u && total32 != 0u) ||
        (total16 == 0u && total32 == 0u)) {
        return UEFI_ERR_CORRUPT;
    }
    if ((fat16 != 0u && fat32 != 0u) || (fat16 == 0u && fat32 == 0u)) {
        return UEFI_ERR_CORRUPT;
    }
    total_sectors = total16 != 0u ? total16 : total32;
    fat_sectors = fat16 != 0u ? fat16 : fat32;

    root_dir_bytes = (uint64_t)root_entries * 32u;
    if (root_entries != 0u &&
        (root_dir_bytes % (uint64_t)bytes_per_sector) != 0u) {
        return UEFI_ERR_CORRUPT;
    }
    root_dir_sectors = (uint32_t)(root_dir_bytes /
                                  (uint64_t)bytes_per_sector);
    layout_sectors = (uint64_t)reserved_sectors +
                     (uint64_t)num_fats * (uint64_t)fat_sectors +
                     (uint64_t)root_dir_sectors;
    if (layout_sectors >= (uint64_t)total_sectors) {
        return UEFI_ERR_CORRUPT;
    }
    data_sectors = (uint64_t)total_sectors - layout_sectors;
    cluster_count64 = data_sectors / (uint64_t)sectors_per_cluster;
    if (cluster_count64 == 0u) {
        return UEFI_ERR_CORRUPT;
    }
    if (cluster_count64 > (uint64_t)FAT_CLUSTER_MAX_32) {
        return UEFI_ERR_CORRUPT;
    }

    uefi_memset(&temp, 0, sizeof temp);
    temp.device = device;
    temp.scratch = scratch;
    temp.scratch_size = scratch_size;
    temp.bytes_per_sector = bytes_per_sector;
    temp.sectors_per_cluster = sectors_per_cluster;
    temp.cluster_bytes = sectors_per_cluster * bytes_per_sector;
    temp.reserved_sectors = reserved_sectors;
    temp.num_fats = num_fats;
    temp.fat_sectors = fat_sectors;
    temp.root_entries = root_entries;
    temp.root_dir_sectors = root_dir_sectors;
    temp.root_cluster = root_cluster;
    temp.total_sectors = total_sectors;
    temp.first_data_sector = (uint32_t)layout_sectors;
    temp.cluster_count = (uint32_t)cluster_count64;
    temp.root_dir_lba =
        reserved_sectors + num_fats * fat_sectors;

    if (cluster_count64 < (uint64_t)FAT_TYPE16_MIN_CLUSTERS) {
        return UEFI_ERR_UNSUPPORTED;
    }
    if (cluster_count64 < (uint64_t)FAT_TYPE32_MIN_CLUSTERS) {
        if (fat16 == 0u || fat32 != 0u || root_entries == 0u) {
            return UEFI_ERR_CORRUPT;
        }
        temp.fat_type = 16u;
    } else {
        if (fat32 == 0u || fat16 != 0u || root_entries != 0u ||
            root_cluster < 2u ||
            root_cluster > cluster_count64 + 1u) {
            return UEFI_ERR_CORRUPT;
        }
        temp.fat_type = 32u;
    }

    fat_bytes = (uint64_t)fat_sectors * (uint64_t)bytes_per_sector;
    fat_entries = temp.fat_type == 16u ? fat_bytes / 2u : fat_bytes / 4u;
    if (fat_entries < cluster_count64 + 2u) {
        return UEFI_ERR_CORRUPT;
    }
    if ((uint64_t)total_sectors > device->block_count) {
        return UEFI_ERR_CORRUPT;
    }
    temp.magic = UEFI_FAT_VOLUME_MAGIC;
    uefi_memcpy(out_volume, &temp, sizeof temp);
    return UEFI_OK;
}

uefi_status_t
uefi_fat_mount(uefi_fat_volume_t *out_volume,
               const uefi_block_device_t *device,
               void *scratch,
               uint32_t scratch_size)
{
    if (out_volume == NULL || device == NULL) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    return fat_mount_parse(device, scratch, scratch_size, out_volume);
}

uefi_status_t
uefi_fat_lookup(const uefi_fat_volume_t *volume,
                const char *path,
                uefi_fat_file_info_t *out_info)
{
    uefi_status_t status;

    if (out_info == NULL) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    status = fat_validate_volume(volume);
    if (status != UEFI_OK) {
        return status;
    }
    return fat_lookup_internal(volume, path, out_info);
}

static uefi_status_t
fat_validate_chain(const uefi_fat_volume_t *volume,
                   uint32_t first_cluster,
                   uint32_t needed_clusters)
{
    uint32_t cluster = first_cluster;
    uint32_t steps = 0u;
    uefi_status_t status;

    for (;;) {
        int eoc = 0;
        uint32_t next_cluster = 0u;

        if (!fat_cluster_valid(volume, cluster)) {
            return UEFI_ERR_CORRUPT;
        }
        steps++;
        if (steps > volume->cluster_count) {
            return UEFI_ERR_CORRUPT;
        }
        status = fat_next_cluster(volume, cluster, &next_cluster, &eoc);
        if (status != UEFI_OK) {
            return status;
        }
        if (eoc) {
            if (steps < needed_clusters) {
                return UEFI_ERR_CORRUPT;
            }
            return UEFI_OK;
        }
        cluster = next_cluster;
    }
}

uefi_status_t
uefi_fat_read_file(const uefi_fat_volume_t *volume,
                   const char *path,
                   void *buffer,
                   uint32_t capacity,
                   uint32_t *out_size)
{
    uefi_fat_file_info_t info;
    uint32_t needed_clusters;
    uint32_t cluster;
    uint32_t remaining;
    uint32_t offset = 0u;
    uint64_t needed64;
    uint8_t *destination = (uint8_t *)buffer;
    uefi_status_t status;

    if (out_size == NULL || (buffer == NULL && capacity > 0u)) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    status = fat_validate_volume(volume);
    if (status != UEFI_OK) {
        return status;
    }
    status = fat_lookup_internal(volume, path, &info);
    if (status != UEFI_OK) {
        return status;
    }
    if (info.is_directory) {
        return UEFI_ERR_IS_DIRECTORY;
    }
    if (info.size > capacity) {
        return UEFI_ERR_BUFFER_TOO_SMALL;
    }
    if (info.size == 0u) {
        *out_size = 0u;
        return UEFI_OK;
    }
    needed64 = ((uint64_t)info.size +
                (uint64_t)volume->cluster_bytes - 1u) /
               (uint64_t)volume->cluster_bytes;
    if (needed64 > (uint64_t)volume->cluster_count) {
        return UEFI_ERR_CORRUPT;
    }
    needed_clusters = (uint32_t)needed64;
    if (!fat_cluster_valid(volume, info.first_cluster)) {
        return UEFI_ERR_CORRUPT;
    }
    status = fat_validate_chain(volume, info.first_cluster, needed_clusters);
    if (status != UEFI_OK) {
        return status;
    }

    cluster = info.first_cluster;
    remaining = info.size;
    while (remaining > 0u) {
        uint32_t sector_index;
        int eoc = 0;
        uint32_t next_cluster = 0u;

        for (sector_index = 0u;
             sector_index < volume->sectors_per_cluster && remaining > 0u;
             sector_index++) {
            uint64_t sector64 =
                (uint64_t)volume->first_data_sector +
                ((uint64_t)cluster - 2u) *
                    (uint64_t)volume->sectors_per_cluster +
                (uint64_t)sector_index;
            uint32_t chunk = remaining < volume->bytes_per_sector
                                 ? remaining
                                 : volume->bytes_per_sector;

            if (sector64 >= (uint64_t)volume->total_sectors) {
                return UEFI_ERR_CORRUPT;
            }
            status = fat_load_sector(volume, (uint32_t)sector64);
            if (status != UEFI_OK) {
                return status;
            }
            uefi_memcpy(destination + offset, volume->scratch, chunk);
            offset += chunk;
            remaining -= chunk;
        }
        if (remaining > 0u) {
            status = fat_next_cluster(volume, cluster, &next_cluster, &eoc);
            if (status != UEFI_OK) {
                return status;
            }
            if (eoc) {
                return UEFI_ERR_CORRUPT;
            }
            cluster = next_cluster;
        }
    }
    *out_size = info.size;
    return UEFI_OK;
}
