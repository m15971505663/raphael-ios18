/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Freestanding C glue connecting DarwinLoader handoff preparation to the
 * aarch64 XNU boot_args entry jump (T-M1-18).
 *
 * Validation/assembly lives in src/darwin.c and src/darwin_xnu.c; the XNU
 * entry register ABI (x0 = boot_args) lives in arch/aarch64/jump.S. No libc
 * calls or hidden switches.
 */
#include "darwin.h"
#include "darwin_arch.h"
#include "xnu_boot_args.h"

raphael_boot_result_t
raphael_darwin_boot(const raphael_darwin_request_t *request,
                    const raphael_xnu_boot_params_t *boot_params,
                    raphael_darwin_xnu_prepared_t *prepared_storage)
{
    return raphael_darwin_xnu_enter(request, boot_params, prepared_storage,
                                    raphael_darwin_arch_jump_xnu);
}
