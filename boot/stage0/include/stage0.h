/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Minimal freestanding entry contract for boot/stage0 (T-M1-06,
 * docs/ARCHITECTURE.md 4.2, ADR-0003).
 *
 * stage0 is loaded by ABL and receives an exact-size, 8-byte aligned,
 * little-endian payload:
 *
 *   raphael_stage0_payload_header_t
 *   raphael_boot_memory_region_t regions[region_count]
 *
 * The payload carries the one-shot boot request for this boot attempt
 * (never persisted), the next-stage entry address and the ADT location.
 * stage0 validates every bound/field before constructing a
 * raphael_stage0_context_t containing:
 *   - the shared raphael_boot_handoff_t contract block at offset 0;
 *   - the validated one-shot raphael_boot_request_t at offset 72;
 *   - the validated next-stage entry address at offset 96.
 *
 * The next-stage entry ABI is freestanding and position-independent:
 *   x0 = const raphael_boot_handoff_t *  (memory map/ADT; config is NULL
 *                                        until boot/menu selects a profile)
 *   x1 = const raphael_boot_request_t *  (one-shot request; kind NONE or
 *                                         PROFILE)
 * stage0 never jumps on a validation failure; the arch entry halts instead.
 *
 * Error semantics (all failures leave caller storage untouched):
 *   RAPHAEL_BOOT_ERR_INVALID_ARGUMENT: NULL payload/storage/jump, zero
 *     payload size, invalid request kind or non-canonical request profile.
 *   RAPHAEL_BOOT_ERR_BAD_VERSION: payload format version or request/contract
 *     version mismatch.
 *   RAPHAEL_BOOT_ERR_BAD_ALIGNMENT: payload base or context storage is not
 *     8-byte aligned (RAPHAEL_BOOT_HANDOFF_ALIGN).
 *   RAPHAEL_BOOT_ERR_INVALID_CONFIG: bad magic, header_size/total_size/flags/
 *     reserved mismatch, truncated/extra region bytes, zero-size or unknown
 *     region kind/attributes, arithmetic overflow, next_entry outside a
 *     non-kernel/non-ADT region, ADT missing/overflowing/outside an ADT region.
 *   RAPHAEL_BOOT_ERR_OVERLAP: any two memory regions overlap.
 */
#ifndef RAPHAEL_STAGE0_H
#define RAPHAEL_STAGE0_H

#include <stdint.h>

#include "raphael_boot_contract.h"

#ifdef __cplusplus
extern "C" {
#endif

/* "RS01" stored little-endian (bytes 0x52 0x53 0x30 0x31). */
#define RAPHAEL_STAGE0_PAYLOAD_MAGIC 0x31305352u
#define RAPHAEL_STAGE0_FORMAT_VERSION 1u

/*
 * Fixed payload header (72 bytes, 8-byte aligned). total_size must equal
 * header_size + region_count * sizeof(raphael_boot_memory_region_t) and must
 * equal the payload_size passed by ABL; header_size must equal
 * sizeof(raphael_stage0_payload_header_t). request is embedded verbatim at
 * offset 40 with its contract version/kind/profile bytes.
 */
typedef struct raphael_stage0_payload_header {
    uint32_t magic;
    uint16_t format_version;
    uint16_t header_size;
    uint32_t total_size;
    uint32_t flags;
    uint64_t next_entry;
    uint64_t adt_base;
    uint64_t adt_size;
    raphael_boot_request_t request;
    uint32_t region_count;
    uint32_t reserved;
} raphael_stage0_payload_header_t;

/*
 * Stage0 output for the next stage (104 bytes, 8-byte aligned). handoff is
 * the shared contract handoff block and sits at offset 0 so its pointer and
 * the context pointer have the same numeric address.
 */
typedef struct raphael_stage0_context {
    raphael_boot_handoff_t handoff;
    raphael_boot_request_t request;
    uint64_t next_entry;
} raphael_stage0_context_t;

/*
 * Next-stage jump callback. On device raphael_stage0_arch_jump is implemented
 * in arch/aarch64/entry.S and never returns; host tests use a recording
 * callback to verify success/failure behavior.
 */
typedef void (*raphael_stage0_jump_fn)(uint64_t entry,
                                       const raphael_boot_handoff_t *handoff,
                                       const raphael_boot_request_t *request);

RAPHAEL_BOOT_STATIC_ASSERT(sizeof(raphael_stage0_payload_header_t) == 72u &&
                               RAPHAEL_BOOT_ALIGNOF(raphael_stage0_payload_header_t) ==
                                   RAPHAEL_BOOT_HANDOFF_ALIGN,
                           "stage0 payload header ABI layout changed");
RAPHAEL_BOOT_STATIC_ASSERT(
    offsetof(raphael_stage0_payload_header_t, magic) == 0u &&
        offsetof(raphael_stage0_payload_header_t, next_entry) == 16u &&
        offsetof(raphael_stage0_payload_header_t, adt_base) == 24u &&
        offsetof(raphael_stage0_payload_header_t, adt_size) == 32u &&
        offsetof(raphael_stage0_payload_header_t, request) == 40u &&
        offsetof(raphael_stage0_payload_header_t, region_count) == 64u &&
        offsetof(raphael_stage0_payload_header_t, reserved) == 68u,
    "stage0 payload header field offsets changed");
RAPHAEL_BOOT_STATIC_ASSERT(sizeof(raphael_stage0_context_t) == 104u &&
                               RAPHAEL_BOOT_ALIGNOF(raphael_stage0_context_t) ==
                                   RAPHAEL_BOOT_HANDOFF_ALIGN,
                           "stage0 context ABI layout changed");
RAPHAEL_BOOT_STATIC_ASSERT(
    offsetof(raphael_stage0_context_t, handoff) == 0u &&
        offsetof(raphael_stage0_context_t, request) == 72u &&
        offsetof(raphael_stage0_context_t, next_entry) == 96u,
    "stage0 context field offsets changed");

/*
 * Validate payload and build the initial handoff/request context.
 * On failure *out_context is left untouched. Does not jump.
 */
raphael_boot_result_t
raphael_stage0_prepare(const void *payload,
                       uint64_t payload_size,
                       raphael_stage0_context_t *out_context);

/*
 * Validate payload, populate *context_storage and invoke jump(entry, handoff,
 * request) exactly once on success. On any failure jump is not invoked and
 * *context_storage is left untouched.
 */
raphael_boot_result_t
raphael_stage0_enter(const void *payload,
                     uint64_t payload_size,
                     raphael_stage0_context_t *context_storage,
                     raphael_stage0_jump_fn jump);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_STAGE0_H */
