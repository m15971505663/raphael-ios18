/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Freestanding C glue called by arch/aarch64/entry.S (T-M1-06).
 *
 * ABL entry arguments: payload_base in x0, payload_size in x1. The context
 * storage lives in .bss and stays live for the next stage; on success
 * raphael_stage0_arch_jump transfers control without returning. On failure the
 * asm entry halts in a wfe loop (no silent jump to the next stage).
 */
#include "stage0.h"
#include "stage0_arch.h"

_Alignas(RAPHAEL_BOOT_HANDOFF_ALIGN)
static raphael_stage0_context_t stage0_context;

int64_t raphael_stage0_main(uint64_t payload_base, uint64_t payload_size)
{
    raphael_boot_result_t result;

    result = raphael_stage0_enter((const void *)(uintptr_t)payload_base,
                                  payload_size, &stage0_context,
                                  raphael_stage0_arch_jump);
    return (int64_t)result;
}
