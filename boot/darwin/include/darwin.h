/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal freestanding DarwinLoader/DarwinBoot handoff (T-M1-08,
 * docs/ARCHITECTURE.md 4.2, ADR-0003).
 *
 * boot/darwin consumes:
 *   - the profile selection produced by boot/menu (boot_menu_select):
 *     menu_config + selection (the one-shot request was already resolved by
 *     the menu; this stage never re-selects or silently falls back);
 *   - the profile/bootargs configuration (raphael_boot_config_t) generated
 *     from boards/profiles/<name>.toml + subsystem manifests [[boot_args]];
 *   - the memory map delivered by stage0/uefi (raphael_boot_memory_map_t);
 *   - the ADT base/size produced by boot/adt;
 *   - the XNU kernel entry address.
 *
 * Bootargs configuration encoding (raphael_boot_config_t):
 *   - config->profiles[] are ordered profile entries. Their
 *     bootargs_count values select consecutive tokens from the single
 *     config->bootargs byte range: profile 0 owns the first
 *     profiles[0].bootargs_count tokens, profile 1 the next tokens, etc.
 *   - The byte range is a sequence of non-empty NUL-terminated raw entries.
 *     Empty bootargs must be encoded as data == NULL and size == 0.
 *   - Each raw entry is either:
 *       name          (flag, emitted unchanged)
 *       name=value    (value length >= 1)
 *     name is 1..N ASCII [A-Za-z0-9_.-] characters (no '=', quotes,
 *     whitespace, control or non-ASCII bytes). value is printable ASCII
 *     (0x20..0x7e); otherwise the entry is rejected.
 *   - The total token count in the byte range must equal the sum of all
 *     profile bootargs_count values and exactly consume the range.
 *   - Duplicate boot-arg names within one profile are rejected with
 *     RAPHAEL_BOOT_ERR_DUPLICATE_ENTRY (no last-wins/first-wins rule).
 *
 * Canonical bootargs output (raphael_darwin_assemble_bootargs /
 * raphael_darwin_prepare):
 *   - Tokens of the selected profile are emitted in configuration order
 *     (profile list order is preserved; no sorting, no deduplication).
 *   - Tokens are separated by exactly one ASCII space (0x20); the output is
 *     NUL-terminated and has no leading/trailing space.
 *   - A flag token is emitted as name.
 *   - A value token is emitted as name=value when every value byte is
 *     printable ASCII other than space (0x20), double quote (0x22) and
 *     backslash (0x5c). Otherwise it is emitted as name="escaped" where each
 *     double quote becomes \" and each backslash becomes \\ (all other
 *     value bytes are emitted verbatim).
 *   - An empty selected profile bootargs produces an empty string: out size 0
 *     and buffer[0] == '\0' (capacity >= 1 is still required).
 *   - If the canonical string (including trailing NUL) does not fit the
 *     caller buffer, assembly fails with RAPHAEL_BOOT_ERR_INVALID_CONFIG
 *     before writing any byte.
 *
 * Memory map handoff (raphael_boot_memory_map_t):
 *   - version must equal RAPHAEL_BOOT_CONTRACT_VERSION;
 *   - 1..RAPHAEL_BOOT_MAX_MEMORY_REGIONS regions, non-NULL when count > 0;
 *   - each region has size > 0, kind <= RAPHAEL_BOOT_MEMORY_ADT,
 *     attributes == 0 and base + size without overflow;
 *   - regions must not overlap (adjacent half-open ranges allowed);
 *   - reserved (RAPHAEL_BOOT_MEMORY_RESERVED) regions are validated and
 *     handed off unchanged, identical to every other input region.
 *
 * ADT handoff (raphael_boot_adt_region_t):
 *   - base != NULL, size > 0, base 4-byte aligned (boot/adt/adtlib.py node
 *     format aligns node headers/properties to 4 bytes), base + size without
 *     overflow;
 *   - [base, base + size) must be completely contained in one
 *     RAPHAEL_BOOT_MEMORY_ADT memory-map region; base/size are passed through
 *     unchanged in handoff.adt.
 *
 * XNU entry validation:
 *   - kernel_entry != 0, 4-byte aligned (AArch64 instruction alignment) and
 *     must fall inside a RAPHAEL_BOOT_MEMORY_KERNEL region with at least 4
 *     bytes remaining.
 *
 * Error semantics (all failures leave *out_prepared, *out_bootargs,
 * *out_count and the caller bootargs buffer untouched):
 *   RAPHAEL_BOOT_ERR_INVALID_ARGUMENT: NULL request/output/required pointer
 *     fields, NULL adt.base, NULL memory_map.regions/profiles/buffer/jump.
 *   RAPHAEL_BOOT_ERR_BAD_VERSION: menu_config/selection/boot_config/
 *     memory_map contract version mismatch.
 *   RAPHAEL_BOOT_ERR_EMPTY_CONFIG: boot_config profile_count == 0 (or an
 *     empty menu config passed to assembly).
 *   RAPHAEL_BOOT_ERR_DUPLICATE_ENTRY: duplicate profile names in
 *     boot_config or duplicate boot-arg names within one profile.
 *   RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE: selected menu profile name is absent
 *     from boot_config->profiles[].
 *   RAPHAEL_BOOT_ERR_BAD_ALIGNMENT: out_prepared/prepared_storage not
 *     8-byte aligned, ADT base not 4-byte aligned, or kernel_entry not
 *     4-byte aligned.
 *   RAPHAEL_BOOT_ERR_OVERLAP: any two memory-map regions overlap.
 *   RAPHAEL_BOOT_ERR_INVALID_CONFIG: malformed selection/config/bootarg
 *     encoding/duplicates-in-config, memory-region bounds/kind/attributes/
 *     overflow, ADT size/overflow/containment, entry outside KERNEL region,
 *     or assembled bootargs exceeding caller capacity.
 */
#ifndef RAPHAEL_DARWIN_H
#define RAPHAEL_DARWIN_H

#include <stdint.h>

#include "boot_menu.h"
#include "raphael_boot_contract.h"

#ifdef __cplusplus
extern "C" {
#endif

/*
 * Inputs required by DarwinLoader/DarwinBoot to build the handoff.
 * All pointers and the bootargs buffer stay owned by the caller and must
 * remain live for the next stage (XNU).
 */
typedef struct raphael_darwin_request {
    const raphael_boot_menu_config_t *menu_config;
    const raphael_boot_menu_selection_t *selection;
    const raphael_boot_config_t *boot_config;
    const raphael_boot_memory_map_t *memory_map;
    raphael_boot_adt_region_t adt;
    uint64_t kernel_entry;
    char *bootargs_buffer;
    uint64_t bootargs_capacity;
} raphael_darwin_request_t;

/*
 * Direct/fixed-profile inputs for the M1 boot/device -> XNU chain. The
 * one-shot stage0 request names the single profile embedded in the image at
 * build time; there is no menu configuration or fallback selection. The
 * request must be kind PROFILE and its name must exist in boot_config.
 */
typedef struct raphael_darwin_fixed_request {
    const raphael_boot_config_t *boot_config;
    const raphael_boot_request_t *request;
    const raphael_boot_memory_map_t *memory_map;
    raphael_boot_adt_region_t adt;
    uint64_t kernel_entry;
    char *bootargs_buffer;
    uint64_t bootargs_capacity;
} raphael_darwin_fixed_request_t;

/*
 * Prepared handoff passed to the XNU entry jump.
 *   - handoff is the shared raphael_boot_handoff_t contract block;
 *   - bootargs points into the caller bootargs buffer (NUL-terminated, size
 *     excludes the trailing NUL);
 *   - kernel_entry is the validated XNU entry address;
 *   - bootargs_count is the number of emitted tokens.
 */
typedef struct raphael_darwin_prepared {
    raphael_boot_handoff_t handoff;
    raphael_boot_bootargs_t bootargs;
    uint64_t kernel_entry;
    uint32_t bootargs_count;
    uint32_t reserved;
} raphael_darwin_prepared_t;

/*
 * Staging jump callback (T-M1-08 shared handoff contract, retained for host
 * E2E compatibility). The final XNU arm64 entry ABI (x0 = boot_args pointer)
 * lives in include/xnu_boot_args.h and arch/aarch64/jump.S (T-M1-18).
 *   entry        = validated XNU kernel entry address
 *   handoff      = shared handoff block (x0 to the entry point)
 *   bootargs     = canonical NUL-terminated bootargs string (x1)
 *   bootargs_size= bootargs length excluding NUL (x2)
 */
typedef void (*raphael_darwin_jump_fn)(uint64_t entry,
                                       const raphael_boot_handoff_t *handoff,
                                       const char *bootargs,
                                       uint32_t bootargs_size);

RAPHAEL_BOOT_STATIC_ASSERT(sizeof(raphael_darwin_request_t) == 72u &&
                               RAPHAEL_BOOT_ALIGNOF(raphael_darwin_request_t) == 8u,
                           "raphael_darwin_request_t ABI layout changed");
RAPHAEL_BOOT_STATIC_ASSERT(
    offsetof(raphael_darwin_request_t, menu_config) == 0u &&
        offsetof(raphael_darwin_request_t, selection) == 8u &&
        offsetof(raphael_darwin_request_t, boot_config) == 16u &&
        offsetof(raphael_darwin_request_t, memory_map) == 24u &&
        offsetof(raphael_darwin_request_t, adt) == 32u &&
        offsetof(raphael_darwin_request_t, kernel_entry) == 48u &&
        offsetof(raphael_darwin_request_t, bootargs_buffer) == 56u &&
        offsetof(raphael_darwin_request_t, bootargs_capacity) == 64u,
    "raphael_darwin_request_t field offsets changed");
RAPHAEL_BOOT_STATIC_ASSERT(sizeof(raphael_darwin_fixed_request_t) == 64u &&
                               RAPHAEL_BOOT_ALIGNOF(raphael_darwin_fixed_request_t) == 8u,
                           "raphael_darwin_fixed_request_t ABI layout changed");
RAPHAEL_BOOT_STATIC_ASSERT(
    offsetof(raphael_darwin_fixed_request_t, boot_config) == 0u &&
        offsetof(raphael_darwin_fixed_request_t, request) == 8u &&
        offsetof(raphael_darwin_fixed_request_t, memory_map) == 16u &&
        offsetof(raphael_darwin_fixed_request_t, adt) == 24u &&
        offsetof(raphael_darwin_fixed_request_t, kernel_entry) == 40u &&
        offsetof(raphael_darwin_fixed_request_t, bootargs_buffer) == 48u &&
        offsetof(raphael_darwin_fixed_request_t, bootargs_capacity) == 56u,
    "raphael_darwin_fixed_request_t field offsets changed");
RAPHAEL_BOOT_STATIC_ASSERT(sizeof(raphael_darwin_prepared_t) == 104u &&
                               RAPHAEL_BOOT_ALIGNOF(raphael_darwin_prepared_t) ==
                                   RAPHAEL_BOOT_HANDOFF_ALIGN,
                           "raphael_darwin_prepared_t ABI layout changed");
RAPHAEL_BOOT_STATIC_ASSERT(
    offsetof(raphael_darwin_prepared_t, handoff) == 0u &&
        offsetof(raphael_darwin_prepared_t, bootargs) == 72u &&
        offsetof(raphael_darwin_prepared_t, kernel_entry) == 88u &&
        offsetof(raphael_darwin_prepared_t, bootargs_count) == 96u &&
        offsetof(raphael_darwin_prepared_t, reserved) == 100u,
    "raphael_darwin_prepared_t field offsets changed");

/*
 * Assemble canonical bootargs for the profile named by selection->primary_index
 * (using menu_config->entries[primary].name to match boot_config->profiles[]).
 * Does not call boot_menu_select: selection must come from boot/menu.
 */
raphael_boot_result_t
raphael_darwin_assemble_bootargs(const raphael_boot_menu_config_t *menu_config,
                                 const raphael_boot_menu_selection_t *selection,
                                 const raphael_boot_config_t *boot_config,
                                 char *buffer,
                                 uint64_t capacity,
                                 raphael_boot_bootargs_t *out_bootargs,
                                 uint32_t *out_count);

/*
 * Validate all inputs and build the complete handoff in *out_prepared.
 * Does not jump. On failure *out_prepared and the bootargs buffer are
 * untouched.
 */
raphael_boot_result_t
raphael_darwin_prepare(const raphael_darwin_request_t *request,
                       raphael_darwin_prepared_t *out_prepared);

/*
 * Validate all fixed_profile inputs and build the complete handoff in
 * *out_prepared without boot/menu. The one-shot request must be kind PROFILE
 * and name one of boot_config->profiles[]; NONE fails with EMPTY_CONFIG and
 * an unknown name fails with UNKNOWN_PROFILE. Does not jump. On failure
 * *out_prepared and the bootargs buffer are untouched.
 */
raphael_boot_result_t
raphael_darwin_prepare_fixed(const raphael_darwin_fixed_request_t *request,
                             raphael_darwin_prepared_t *out_prepared);

/*
 * Prepare and jump to the XNU entry exactly once on success. On any failure
 * jump is not invoked and *prepared_storage and the bootargs buffer are
 * untouched.
 */
raphael_boot_result_t
raphael_darwin_enter(const raphael_darwin_request_t *request,
                     raphael_darwin_prepared_t *prepared_storage,
                     raphael_darwin_jump_fn jump);

/*
 * Device glue (src/darwin_arch_glue.c) is declared in darwin_arch.h and uses
 * the T-M1-18 XNU arm64 boot_args entry ABI.
 */

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_DARWIN_H */
