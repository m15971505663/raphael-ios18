/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal handle/protocol database for boot/uefi (T-M1-07).
 *
 * Fixed-capacity, no allocation. A handle optionally points at a caller-owned
 * validated device path buffer and carries up to
 * UEFI_HANDLE_PROTOCOLS_MAX protocol interfaces addressed by 16-byte GUID.
 * Caller memory for device paths and protocol interfaces must stay live while
 * the handle is registered (boot stages use static/arena storage).
 */
#ifndef UEFI_HANDLE_H
#define UEFI_HANDLE_H

#include "uefi_types.h"

#ifdef __cplusplus
extern "C" {
#endif

#define UEFI_HANDLE_MAX 16u
#define UEFI_HANDLE_PROTOCOLS_MAX 8u
#define UEFI_HANDLE_TABLE_MAGIC 0x544c4448u /* "HDLT" little-endian */
#define UEFI_INVALID_HANDLE 0u

typedef uint32_t uefi_handle_t;

typedef struct uefi_protocol_entry {
    uefi_guid_t guid;
    void *interface;
} uefi_protocol_entry_t;

typedef struct uefi_handle_entry {
    uint32_t active;
    const void *device_path;
    uint32_t device_path_size;
    uint32_t protocol_count;
    uefi_protocol_entry_t protocols[UEFI_HANDLE_PROTOCOLS_MAX];
} uefi_handle_entry_t;

typedef struct uefi_handle_table {
    uint32_t magic;
    uefi_handle_entry_t entries[UEFI_HANDLE_MAX];
} uefi_handle_table_t;

uefi_status_t uefi_handle_table_init(uefi_handle_table_t *table);

/*
 * Register a handle. device_path may be NULL only when device_path_size == 0;
 * otherwise it must be a valid device path (see uefi_device_path_validate).
 * Handle ids are (slot + 1) and remain stable; slots are not reused after
 * registration because there is no unregister operation in this minimal model.
 */
uefi_status_t uefi_handle_register(uefi_handle_table_t *table,
                                   const void *device_path,
                                   uint32_t device_path_size,
                                   uefi_handle_t *out_handle);

/*
 * Install one protocol interface on an existing handle. Duplicate GUID on the
 * same handle fails with ALREADY_EXISTS; exceeding per-handle capacity fails
 * with CAPACITY. Failure leaves the table and outputs untouched.
 */
uefi_status_t uefi_handle_install_protocol(uefi_handle_table_t *table,
                                           uefi_handle_t handle,
                                           const uefi_guid_t *guid,
                                           void *interface);

uefi_status_t uefi_handle_get_protocol(const uefi_handle_table_t *table,
                                       uefi_handle_t handle,
                                       const uefi_guid_t *guid,
                                       void **out_interface);

/*
 * Locate the first handle/protocol matching guid. At least one output pointer
 * must be non-NULL; on failure outputs are untouched.
 */
uefi_status_t uefi_handle_locate_protocol(const uefi_handle_table_t *table,
                                          const uefi_guid_t *guid,
                                          uefi_handle_t *out_handle,
                                          void **out_interface);

/*
 * Return the handle's stored device path pointer/size (both outputs required).
 * A handle registered without a device path returns NOT_FOUND and leaves
 * outputs untouched.
 */
uefi_status_t uefi_handle_get_device_path(const uefi_handle_table_t *table,
                                          uefi_handle_t handle,
                                          const void **out_path,
                                          uint32_t *out_size);

/*
 * Locate the first active handle whose device path matches the given valid
 * device path bytes exactly. On failure *out_handle is untouched.
 */
uefi_status_t uefi_handle_locate_by_device_path(const uefi_handle_table_t *table,
                                                const void *device_path,
                                                uint32_t device_path_size,
                                                uefi_handle_t *out_handle);

#ifdef __cplusplus
}
#endif

#endif /* UEFI_HANDLE_H */
