/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Minimal handle/protocol database for boot/uefi (T-M1-07). */
#include "uefi_handle.h"

#include "uefi_device_path.h"
#include "uefi_mem.h"

static int handle_table_valid(const uefi_handle_table_t *table)
{
    return table != NULL && table->magic == UEFI_HANDLE_TABLE_MAGIC;
}

static int handle_guid_equal(const uefi_guid_t *left, const uefi_guid_t *right)
{
    return uefi_memcmp(left->bytes, right->bytes, sizeof left->bytes) == 0;
}

static uefi_handle_entry_t *
handle_lookup(uefi_handle_table_t *table, uefi_handle_t handle)
{
    uint32_t slot;

    if (!handle_table_valid(table) || handle == UEFI_INVALID_HANDLE ||
        handle > UEFI_HANDLE_MAX) {
        return NULL;
    }
    slot = handle - 1u;
    if (!table->entries[slot].active) {
        return NULL;
    }
    return &table->entries[slot];
}

static const uefi_handle_entry_t *
handle_lookup_const(const uefi_handle_table_t *table, uefi_handle_t handle)
{
    return handle_lookup((uefi_handle_table_t *)(uintptr_t)table, handle);
}

uefi_status_t uefi_handle_table_init(uefi_handle_table_t *table)
{
    if (table == NULL) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    uefi_memset(table, 0, sizeof *table);
    table->magic = UEFI_HANDLE_TABLE_MAGIC;
    return UEFI_OK;
}

uefi_status_t
uefi_handle_register(uefi_handle_table_t *table,
                     const void *device_path,
                     uint32_t device_path_size,
                     uefi_handle_t *out_handle)
{
    uint32_t slot;
    uefi_status_t status;

    if (!handle_table_valid(table) || out_handle == NULL) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    if (device_path == NULL) {
        if (device_path_size != 0u) {
            return UEFI_ERR_INVALID_ARGUMENT;
        }
    } else {
        status = uefi_device_path_validate(device_path, device_path_size);
        if (status != UEFI_OK) {
            return status;
        }
    }
    for (slot = 0u; slot < UEFI_HANDLE_MAX; slot++) {
        if (!table->entries[slot].active) {
            uefi_handle_entry_t *entry = &table->entries[slot];

            uefi_memset(entry, 0, sizeof *entry);
            entry->active = 1u;
            entry->device_path = device_path;
            entry->device_path_size = device_path_size;
            entry->protocol_count = 0u;
            *out_handle = slot + 1u;
            return UEFI_OK;
        }
    }
    return UEFI_ERR_CAPACITY;
}

uefi_status_t
uefi_handle_install_protocol(uefi_handle_table_t *table,
                             uefi_handle_t handle,
                             const uefi_guid_t *guid,
                             void *interface)
{
    uefi_handle_entry_t *entry;
    uint32_t index;

    if (!handle_table_valid(table) || guid == NULL || interface == NULL) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    entry = handle_lookup(table, handle);
    if (entry == NULL) {
        return UEFI_ERR_NOT_FOUND;
    }
    for (index = 0u; index < entry->protocol_count; index++) {
        if (handle_guid_equal(&entry->protocols[index].guid, guid)) {
            return UEFI_ERR_ALREADY_EXISTS;
        }
    }
    if (entry->protocol_count >= UEFI_HANDLE_PROTOCOLS_MAX) {
        return UEFI_ERR_CAPACITY;
    }
    entry->protocols[entry->protocol_count].guid = *guid;
    entry->protocols[entry->protocol_count].interface = interface;
    entry->protocol_count++;
    return UEFI_OK;
}

uefi_status_t
uefi_handle_get_protocol(const uefi_handle_table_t *table,
                         uefi_handle_t handle,
                         const uefi_guid_t *guid,
                         void **out_interface)
{
    const uefi_handle_entry_t *entry;
    uint32_t index;

    if (!handle_table_valid(table) || guid == NULL || out_interface == NULL) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    entry = handle_lookup_const(table, handle);
    if (entry == NULL) {
        return UEFI_ERR_NOT_FOUND;
    }
    for (index = 0u; index < entry->protocol_count; index++) {
        if (handle_guid_equal(&entry->protocols[index].guid, guid)) {
            *out_interface = entry->protocols[index].interface;
            return UEFI_OK;
        }
    }
    return UEFI_ERR_NOT_FOUND;
}

uefi_status_t
uefi_handle_locate_protocol(const uefi_handle_table_t *table,
                            const uefi_guid_t *guid,
                            uefi_handle_t *out_handle,
                            void **out_interface)
{
    uint32_t slot;
    uint32_t index;

    if (!handle_table_valid(table) || guid == NULL ||
        (out_handle == NULL && out_interface == NULL)) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    for (slot = 0u; slot < UEFI_HANDLE_MAX; slot++) {
        const uefi_handle_entry_t *entry = &table->entries[slot];

        if (!entry->active) {
            continue;
        }
        for (index = 0u; index < entry->protocol_count; index++) {
            if (handle_guid_equal(&entry->protocols[index].guid, guid)) {
                if (out_handle != NULL) {
                    *out_handle = slot + 1u;
                }
                if (out_interface != NULL) {
                    *out_interface = entry->protocols[index].interface;
                }
                return UEFI_OK;
            }
        }
    }
    return UEFI_ERR_NOT_FOUND;
}

uefi_status_t
uefi_handle_get_device_path(const uefi_handle_table_t *table,
                            uefi_handle_t handle,
                            const void **out_path,
                            uint32_t *out_size)
{
    const uefi_handle_entry_t *entry;

    if (!handle_table_valid(table) || out_path == NULL || out_size == NULL) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    entry = handle_lookup_const(table, handle);
    if (entry == NULL || entry->device_path == NULL) {
        return UEFI_ERR_NOT_FOUND;
    }
    *out_path = entry->device_path;
    *out_size = entry->device_path_size;
    return UEFI_OK;
}

uefi_status_t
uefi_handle_locate_by_device_path(const uefi_handle_table_t *table,
                                  const void *device_path,
                                  uint32_t device_path_size,
                                  uefi_handle_t *out_handle)
{
    uint32_t slot;
    uefi_status_t status;

    if (!handle_table_valid(table) || device_path == NULL ||
        out_handle == NULL) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    status = uefi_device_path_validate(device_path, device_path_size);
    if (status != UEFI_OK) {
        return status;
    }
    for (slot = 0u; slot < UEFI_HANDLE_MAX; slot++) {
        const uefi_handle_entry_t *entry = &table->entries[slot];

        if (!entry->active || entry->device_path == NULL ||
            entry->device_path_size != device_path_size) {
            continue;
        }
        if (uefi_memcmp(entry->device_path, device_path, device_path_size) ==
            0) {
            *out_handle = slot + 1u;
            return UEFI_OK;
        }
    }
    return UEFI_ERR_NOT_FOUND;
}
