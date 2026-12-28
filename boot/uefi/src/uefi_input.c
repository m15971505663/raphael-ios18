/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/* Minimal key input abstraction for boot/uefi (T-M1-07). */
#include "uefi_input.h"

static int input_valid(const uefi_input_t *input)
{
    return input != NULL && input->magic == UEFI_INPUT_MAGIC &&
           input->poll != NULL;
}

uefi_status_t
uefi_input_init(uefi_input_t *input,
                void *context,
                uefi_input_poll_fn poll)
{
    if (input == NULL || poll == NULL) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    input->magic = UEFI_INPUT_MAGIC;
    input->context = context;
    input->poll = poll;
    return UEFI_OK;
}

uefi_status_t uefi_input_poll(uefi_input_t *input, uefi_boot_key_t *out_key)
{
    uefi_boot_key_t key = UEFI_BOOT_KEY_NONE;
    uefi_status_t status;

    if (!input_valid(input) || out_key == NULL) {
        return UEFI_ERR_INVALID_ARGUMENT;
    }
    status = input->poll(input->context, &key);
    if (status != UEFI_OK) {
        return status;
    }
    if (key != UEFI_BOOT_KEY_NONE && key != UEFI_BOOT_KEY_VOLUME_UP &&
        key != UEFI_BOOT_KEY_VOLUME_DOWN && key != UEFI_BOOT_KEY_POWER) {
        return UEFI_ERR_CORRUPT;
    }
    *out_key = key;
    return UEFI_OK;
}
