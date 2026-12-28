/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Architecture entry/glue declarations for boot/darwin (T-M1-08/T-M1-18).
 */
#ifndef RAPHAEL_DARWIN_ARCH_H
#define RAPHAEL_DARWIN_ARCH_H

#include "darwin.h"
#include "xnu_boot_args.h"

#ifdef __cplusplus
extern "C" {
#endif

/*
 * aarch64 arch jump to the XNU arm64 entry (arch/aarch64/jump.S):
 *   C ABI: raphael_darwin_arch_jump_xnu(entry=x0, boot_args=x1)
 * Branches to entry with XNU entry register ABI:
 *   x0 = const raphael_xnu_boot_args_t * (physical boot_args pointer)
 * Evidence at pinned xnu-11215.81.4 commit
 * d4514f0bc1d3f944c22d92e68b646ac3fb40d452:
 *   osfmk/arm64/start.s:229-232,460-472 (x0 - Boot args; mov x20, x0).
 * Never returns.
 */
void raphael_darwin_arch_jump_xnu(uint64_t entry,
                                  const raphael_xnu_boot_args_t *boot_args);

/*
 * Device glue (src/darwin_arch_glue.c): prepare + jump via
 * raphael_darwin_arch_jump_xnu using the XNU arm64 boot_args entry ABI.
 */
raphael_boot_result_t
raphael_darwin_boot(const raphael_darwin_request_t *request,
                    const raphael_xnu_boot_params_t *boot_params,
                    raphael_darwin_xnu_prepared_t *prepared_storage);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_DARWIN_ARCH_H */
