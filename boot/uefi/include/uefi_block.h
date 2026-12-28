/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal read-only block device abstraction for boot/uefi (T-M1-07).
 *
 * Hardware transport backends are intentionally not embedded here: SM8150 UFS
 * controller initialization is deferred until its register/clock/power facts
 * are sourced in board.toml and the UFS module (T-M1-13). This layer validates
 * geometry, bounds and buffer size, then dispatches to the registered
 * read_blocks callback and propagates its status unchanged.
 */
#ifndef UEFI_BLOCK_H
#define UEFI_BLOCK_H

#include "uefi_types.h"

#ifdef __cplusplus
extern "C" {
#endif

/*
 * Read `count` logical blocks starting at `lba` into `buffer`.
 * On success returns UEFI_OK; on failure returns a negative uefi_status_t
 * (backend statuses are propagated unchanged).
 */
typedef uefi_status_t (*uefi_block_read_fn)(void *context,
                                            uint64_t lba,
                                            uint32_t count,
                                            void *buffer);

typedef struct uefi_block_device {
    void *context;
    uint32_t block_size;
    uint64_t block_count;
    uefi_block_read_fn read_blocks;
} uefi_block_device_t;

/*
 * Validate device geometry/callback: non-NULL device, block_size > 0 and a
 * power of two, block_count > 0, read_blocks != NULL.
 */
uefi_status_t uefi_block_validate(const uefi_block_device_t *device);

/*
 * Read count blocks at lba. Rejects NULL buffer/count==0 (INVALID_ARGUMENT),
 * too-small explicit buffer_size (BUFFER_TOO_SMALL) and out-of-range or
 * overflowing lba/count (OUT_OF_BOUNDS) before invoking the backend. Backend
 * errors are returned unchanged; the backend is never called on argument/
 * bounds failure.
 */
uefi_status_t uefi_block_read(const uefi_block_device_t *device,
                              uint64_t lba,
                              uint32_t count,
                              void *buffer,
                              uint64_t buffer_size);

#ifdef __cplusplus
}
#endif

#endif /* UEFI_BLOCK_H */
