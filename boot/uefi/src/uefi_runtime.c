/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Minimal runtime aggregator for boot/uefi (T-M1-07). */
#include "uefi_runtime.h"

#include "uefi_mem.h"

uefi_status_t
uefi_runtime_init(uefi_runtime_t *runtime, const uefi_runtime_config_t *config)
{
    uefi_runtime_t temp;
    uefi_status_t status;

    if (runtime == NULL || config == NULL) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    uefi_memset(&temp, 0, sizeof temp);
    status = uefi_memory_map_build(&temp.memory_map, config->regions,
                                   config->region_count);
    if (status != UEFI_OK) {
        return status;
    }
    status = uefi_handle_table_init(&temp.handles);
    if (status != UEFI_OK) {
        return status;
    }
    temp.magic = UEFI_RUNTIME_MAGIC;
    uefi_memcpy(runtime, &temp, sizeof temp);
    return UEFI_OK;
}
