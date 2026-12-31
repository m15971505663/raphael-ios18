/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Versioned GPU ABI handshake for the SM8150/Adreno 640 GPU subsystem
 * (ADR-0004 B1, T-M3-PRE-03).
 *
 * Pure C11 portable header shared by the GPU core module and future GPU
 * kernel modules. It carries only independent contract identifiers: no
 * Qualcomm/Apple register constants, firmware layouts or hardware addresses.
 * Versioning follows the TurnipMetal gpu_abi.h handshake idea (version +
 * struct_size probing), re-expressed for this repository's BSD-2-Clause-Patent
 * C API rather than copied from the upstream file.
 */
#ifndef RAPHAEL_SM8150_GPU_ABI_H
#define RAPHAEL_SM8150_GPU_ABI_H

#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* ABI contract version and magic for the SM8150 GPU kernel/user boundary. */
#define SM8150_GPU_ABI_VERSION 1u
#define SM8150_GPU_ABI_MAGIC 0x47505531u /* "GPU1" */

enum sm8150_gpu_result {
    SM8150_GPU_OK = 0,
    SM8150_GPU_ERR_WRONG_STATE = 1,
    SM8150_GPU_ERR_BAD_CONFIG_VERSION = 2,
    SM8150_GPU_ERR_BAD_CONFIG_SIZE = 3,
    SM8150_GPU_ERR_BAD_DESC_VERSION = 4,
    SM8150_GPU_ERR_BAD_DESC_SIZE = 5,
    SM8150_GPU_ERR_INVALID_ARGUMENT = 6,
    SM8150_GPU_ERR_INVALID_HANDLE = 7,
    SM8150_GPU_ERR_CLOSED = 8,
    SM8150_GPU_ERR_NO_RESOURCES = 9,
    SM8150_GPU_ERR_BUSY = 10,
    SM8150_GPU_ERR_EVENT_BACKWARDS = 11,
};

struct sm8150_gpu_abi_info {
    uint32_t magic;
    uint32_t abi_version;
    uint32_t struct_size;
    uint32_t core_version;
};

/*
 * Fill *out with the ABI magic/version and expected info struct size.
 * Returns SM8150_GPU_ERR_INVALID_ARGUMENT when out is NULL.
 */
enum sm8150_gpu_result sm8150_gpu_abi_probe(struct sm8150_gpu_abi_info *out);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_SM8150_GPU_ABI_H */
