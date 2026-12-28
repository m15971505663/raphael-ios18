/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Architecture entry/jump declarations for boot/stage0 (T-M1-06).
 */
#ifndef RAPHAEL_STAGE0_ARCH_H
#define RAPHAEL_STAGE0_ARCH_H

#include "stage0.h"
#include "stage0_arch_defs.h"

#ifdef __cplusplus
extern "C" {
#endif

RAPHAEL_BOOT_STATIC_ASSERT(RAPHAEL_STAGE0_STACK_SIZE > 0 &&
                               RAPHAEL_STAGE0_STACK_SIZE % RAPHAEL_STAGE0_STACK_ALIGN == 0,
                           "stage0 stack size must be a positive multiple of its alignment");

/*
 * aarch64 arch jump: x0 = entry, x1 = handoff, x2 = request.
 * Branches to entry with x0 = handoff, x1 = request; never returns.
 */
void raphael_stage0_arch_jump(uint64_t entry,
                              const raphael_boot_handoff_t *handoff,
                              const raphael_boot_request_t *request);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_STAGE0_ARCH_H */
