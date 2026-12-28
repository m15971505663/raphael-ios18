/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Architecture jump declarations for boot/darwin (T-M1-08).
 */
#ifndef RAPHAEL_DARWIN_ARCH_H
#define RAPHAEL_DARWIN_ARCH_H

#include "darwin.h"

#ifdef __cplusplus
extern "C" {
#endif

/*
 * aarch64 arch jump to the XNU entry (arch/aarch64/jump.S):
 *   x0 = entry, x1 = handoff, x2 = bootargs, x3 = bootargs_size
 * Branches to entry with:
 *   x0 = handoff (raphael_boot_handoff_t *)
 *   x1 = bootargs (canonical NUL-terminated string)
 *   x2 = bootargs_size (bytes excluding trailing NUL)
 * Never returns.
 */
void raphael_darwin_arch_jump_xnu(uint64_t entry,
                                  const raphael_boot_handoff_t *handoff,
                                  const char *bootargs,
                                  uint32_t bootargs_size);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_DARWIN_ARCH_H */
