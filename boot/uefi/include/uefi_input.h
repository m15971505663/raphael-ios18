/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal key input abstraction for boot/uefi (T-M1-07).
 *
 * Board GPIO/PMIC key mapping is a backend responsibility (board.toml lists
 * power/volume-up/volume-down sources); this layer only validates and polls
 * the logical key callback needed by the boot menu and recovery selection.
 */
#ifndef UEFI_INPUT_H
#define UEFI_INPUT_H

#include "uefi_types.h"

#ifdef __cplusplus
extern "C" {
#endif

#define UEFI_INPUT_MAGIC 0x50544e49u /* "INTP" little-endian */

typedef enum uefi_boot_key {
    UEFI_BOOT_KEY_NONE = 0,
    UEFI_BOOT_KEY_VOLUME_UP = 1,
    UEFI_BOOT_KEY_VOLUME_DOWN = 2,
    UEFI_BOOT_KEY_POWER = 3,
} uefi_boot_key_t;

/*
 * Poll callback: returns UEFI_OK and sets *out_key (NONE when no key is
 * pressed), or a negative status propagated unchanged by uefi_input_poll.
 */
typedef uefi_status_t (*uefi_input_poll_fn)(void *context,
                                            uefi_boot_key_t *out_key);

typedef struct uefi_input {
    uint32_t magic;
    void *context;
    uefi_input_poll_fn poll;
} uefi_input_t;

uefi_status_t uefi_input_init(uefi_input_t *input,
                              void *context,
                              uefi_input_poll_fn poll);

/*
 * Poll one key. NULL input/output -> INVALID_ARGUMENT. Callback errors are
 * propagated unchanged; unknown key values from the callback fail with CORRUPT
 * and leave *out_key untouched.
 */
uefi_status_t uefi_input_poll(uefi_input_t *input, uefi_boot_key_t *out_key);

#ifdef __cplusplus
}
#endif

#endif /* UEFI_INPUT_H */
