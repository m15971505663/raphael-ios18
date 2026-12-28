/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal boot/uefi runtime aggregator (T-M1-07).
 *
 * The runtime owns the validated memory map and handle database for one boot
 * session. Console/input/timer services are initialized separately by their
 * own init functions so callers only enable services they really have. No
 * heap allocation, global state or hardware access is performed here.
 */
#ifndef UEFI_RUNTIME_H
#define UEFI_RUNTIME_H

#include "uefi_console.h"
#include "uefi_handle.h"
#include "uefi_input.h"
#include "uefi_memory.h"
#include "uefi_timer.h"
#include "uefi_types.h"

#ifdef __cplusplus
extern "C" {
#endif

/* "UEFR" little-endian; identifies an initialized runtime structure. */
#define UEFI_RUNTIME_MAGIC 0x52464555u

typedef struct uefi_runtime_config {
    const raphael_boot_memory_region_t *regions;
    uint32_t region_count;
} uefi_runtime_config_t;

typedef struct uefi_runtime {
    uint32_t magic;
    uefi_memory_map_t memory_map;
    uefi_handle_table_t handles;
    uefi_console_t console;
    uefi_input_t input;
    uefi_timer_t timer;
} uefi_runtime_t;

/*
 * Validate/build the memory map and reset the handle table. On failure
 * *runtime is left untouched. Console/input/timer remain uninitialized until
 * their own init functions are called.
 */
uefi_status_t uefi_runtime_init(uefi_runtime_t *runtime,
                                const uefi_runtime_config_t *config);

#ifdef __cplusplus
}
#endif

#endif /* UEFI_RUNTIME_H */
