/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Freestanding C glue connecting DarwinLoader handoff preparation to the
 * aarch64 XNU entry jump (T-M1-08).
 *
 * Validation/assembly lives in src/darwin.c; the register shuffle and branch
 * live in arch/aarch64/jump.S. No libc calls or hidden switches.
 */
#include "darwin.h"
#include "darwin_arch.h"

raphael_boot_result_t
raphael_darwin_boot(const raphael_darwin_request_t *request,
                    raphael_darwin_prepared_t *prepared_storage)
{
    return raphael_darwin_enter(request, prepared_storage,
                                raphael_darwin_arch_jump_xnu);
}
