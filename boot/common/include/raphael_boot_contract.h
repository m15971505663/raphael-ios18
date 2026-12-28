/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Shared freestanding C ABI/handoff contract for the self-developed
 * raphael-ios18 boot chain (docs/ARCHITECTURE.md 4.2, ADR-0003, T-M1-05).
 *
 * Ownership:
 *   - boot/stage0 parses the ABL payload and populates a one-shot boot
 *     request, then hands control to the next stage.
 *   - boot/menu consumes the one-shot request plus menu configuration and
 *     selects a profile entry (see boot/menu/include/boot_menu.h).
 *   - boot/uefi owns memory-map discovery, block/FAT loading and runtime
 *     services; boot/darwin fills bootargs/ADT and jumps to the XNU entry.
 *
 * This header contains only POD contract types, version/error constants,
 * alignment rules and compile-time ABI assertions. It has no libc calls,
 * no hardware constants and no policy logic so every stage can include it
 * under -ffreestanding.
 */
#ifndef RAPHAEL_BOOT_CONTRACT_H
#define RAPHAEL_BOOT_CONTRACT_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
#define RAPHAEL_BOOT_STATIC_ASSERT(cond, msg) static_assert((cond), msg)
#define RAPHAEL_BOOT_ALIGNOF(type) alignof(type)
#else
#define RAPHAEL_BOOT_STATIC_ASSERT(cond, msg) _Static_assert((cond), msg)
#define RAPHAEL_BOOT_ALIGNOF(type) _Alignof(type)
#endif

/* ABI version carried by requests, configs, memory maps and handoff blocks. */
#define RAPHAEL_BOOT_CONTRACT_VERSION 1u

/*
 * Structural bounds for freestanding stages (no dynamic allocation):
 *   - profile names come from boards/profiles/<name>.toml (currently daily, debug,
 *     recovery; max 8 bytes), so 16 bytes includes NUL and leaves margin;
 *   - profile entries cover the three registered profiles plus one spare
 *     menu slot; fallbacks exclude the primary candidate;
 *   - memory regions cover loader/UEFI/ADT/kernel reservations with margin.
 */
#define RAPHAEL_BOOT_PROFILE_NAME_MAX 16u
#define RAPHAEL_BOOT_MAX_PROFILES 4u
#define RAPHAEL_BOOT_MAX_FALLBACKS 3u
#define RAPHAEL_BOOT_MAX_MEMORY_REGIONS 32u

/*
 * Handoff alignment required for the final boot handoff structure. This is
 * an ABI structural guarantee (not a hardware register value).
 */
#define RAPHAEL_BOOT_HANDOFF_ALIGN 8u

typedef enum raphael_boot_result {
    RAPHAEL_BOOT_OK = 0,
    RAPHAEL_BOOT_ERR_INVALID_ARGUMENT = -1,
    RAPHAEL_BOOT_ERR_BAD_VERSION = -2,
    RAPHAEL_BOOT_ERR_EMPTY_CONFIG = -3,
    RAPHAEL_BOOT_ERR_DUPLICATE_ENTRY = -4,
    RAPHAEL_BOOT_ERR_UNKNOWN_PROFILE = -5,
    RAPHAEL_BOOT_ERR_INVALID_CONFIG = -6,
    RAPHAEL_BOOT_ERR_BAD_ALIGNMENT = -7,
    RAPHAEL_BOOT_ERR_OVERLAP = -8,
} raphael_boot_result_t;

/*
 * One-shot boot request produced by stage0 for the current boot attempt only
 * (never persisted). kind NONE means "no request"; kind PROFILE requests the
 * named profile and has priority over the configured default. An unknown
 * requested profile is an explicit error: the menu must not fall back to the
 * default when a request was made.
 */
typedef enum raphael_boot_request_kind {
    RAPHAEL_BOOT_REQUEST_NONE = 0,
    RAPHAEL_BOOT_REQUEST_PROFILE = 1,
} raphael_boot_request_kind_t;

typedef struct raphael_boot_request {
    uint32_t version;
    uint32_t kind;
    char profile[RAPHAEL_BOOT_PROFILE_NAME_MAX];
} raphael_boot_request_t;

/*
 * Boot profile entry. bootargs_count is the number of registered bootargs
 * selected by the profile (the bootargs bytes themselves are carried by
 * raphael_boot_config_t and assembled by boot/darwin in T-M1-08).
 */
typedef struct raphael_boot_profile {
    char name[RAPHAEL_BOOT_PROFILE_NAME_MAX];
    uint32_t bootargs_count;
} raphael_boot_profile_t;

/* Bootargs byte range passed from the menu/config stage to DarwinLoader. */
typedef struct raphael_boot_bootargs {
    const char *data;
    uint32_t size;
    uint32_t reserved;
} raphael_boot_bootargs_t;

/*
 * Profile/bootargs configuration consumed by the boot chain. Generated from
 * boards/profiles/<name>.toml + boot/menu/menu.toml by boot/menu/config.py (or
 * supplied by a host tool); the C stages never copy board constants.
 */
typedef struct raphael_boot_config {
    uint32_t version;
    uint32_t profile_count;
    const raphael_boot_profile_t *profiles;
    raphael_boot_bootargs_t bootargs;
} raphael_boot_config_t;

typedef enum raphael_boot_memory_kind {
    RAPHAEL_BOOT_MEMORY_USABLE = 0,
    RAPHAEL_BOOT_MEMORY_RESERVED = 1,
    RAPHAEL_BOOT_MEMORY_BOOTLOADER = 2,
    RAPHAEL_BOOT_MEMORY_KERNEL = 3,
    RAPHAEL_BOOT_MEMORY_ADT = 4,
} raphael_boot_memory_kind_t;

typedef struct raphael_boot_memory_region {
    uint64_t base;
    uint64_t size;
    uint32_t kind;
    uint32_t attributes;
} raphael_boot_memory_region_t;

typedef struct raphael_boot_memory_map {
    uint32_t version;
    uint32_t region_count;
    const raphael_boot_memory_region_t *regions;
} raphael_boot_memory_map_t;

/* ADT location/size passed unchanged from boot/adt output to XNU. */
typedef struct raphael_boot_adt_region {
    const void *base;
    uint64_t size;
} raphael_boot_adt_region_t;

/*
 * Final handoff block passed between boot stages.
 *   - version must equal RAPHAEL_BOOT_CONTRACT_VERSION;
 *   - struct_size must equal sizeof(raphael_boot_handoff_t);
 *   - memory_map, adt and config point to live data for the next stage;
 *   - selected_profile names the entry chosen by boot/menu;
 *   - reserved[] must be zeroed.
 */
typedef struct raphael_boot_handoff {
    uint32_t version;
    uint32_t struct_size;
    raphael_boot_memory_map_t memory_map;
    raphael_boot_adt_region_t adt;
    const raphael_boot_config_t *config;
    char selected_profile[RAPHAEL_BOOT_PROFILE_NAME_MAX];
    uint32_t reserved[2];
} raphael_boot_handoff_t;

RAPHAEL_BOOT_STATIC_ASSERT(RAPHAEL_BOOT_CONTRACT_VERSION == 1u,
                           "handoff ABI version must stay explicit");
RAPHAEL_BOOT_STATIC_ASSERT(RAPHAEL_BOOT_PROFILE_NAME_MAX == 16u,
                           "profile name bound is part of the ABI layout");
RAPHAEL_BOOT_STATIC_ASSERT(RAPHAEL_BOOT_MAX_PROFILES == 4u,
                           "menu entry bound is part of the ABI layout");
RAPHAEL_BOOT_STATIC_ASSERT(RAPHAEL_BOOT_MAX_FALLBACKS == 3u,
                           "fallback bound is part of the ABI layout");
RAPHAEL_BOOT_STATIC_ASSERT(RAPHAEL_BOOT_MAX_MEMORY_REGIONS == 32u,
                           "memory region bound is part of the ABI layout");
RAPHAEL_BOOT_STATIC_ASSERT(sizeof(raphael_boot_request_t) == 24u &&
                               RAPHAEL_BOOT_ALIGNOF(raphael_boot_request_t) == 4u,
                           "raphael_boot_request_t ABI layout changed");
RAPHAEL_BOOT_STATIC_ASSERT(offsetof(raphael_boot_request_t, profile) == 8u,
                           "raphael_boot_request_t profile offset changed");
RAPHAEL_BOOT_STATIC_ASSERT(sizeof(raphael_boot_profile_t) == 20u &&
                               RAPHAEL_BOOT_ALIGNOF(raphael_boot_profile_t) == 4u,
                           "raphael_boot_profile_t ABI layout changed");
RAPHAEL_BOOT_STATIC_ASSERT(sizeof(raphael_boot_bootargs_t) == 16u &&
                               RAPHAEL_BOOT_ALIGNOF(raphael_boot_bootargs_t) == 8u,
                           "raphael_boot_bootargs_t ABI layout changed");
RAPHAEL_BOOT_STATIC_ASSERT(sizeof(raphael_boot_config_t) == 32u &&
                               RAPHAEL_BOOT_ALIGNOF(raphael_boot_config_t) == 8u,
                           "raphael_boot_config_t ABI layout changed");
RAPHAEL_BOOT_STATIC_ASSERT(sizeof(raphael_boot_memory_region_t) == 24u &&
                               RAPHAEL_BOOT_ALIGNOF(raphael_boot_memory_region_t) == 8u,
                           "raphael_boot_memory_region_t ABI layout changed");
RAPHAEL_BOOT_STATIC_ASSERT(sizeof(raphael_boot_memory_map_t) == 16u &&
                               RAPHAEL_BOOT_ALIGNOF(raphael_boot_memory_map_t) == 8u,
                           "raphael_boot_memory_map_t ABI layout changed");
RAPHAEL_BOOT_STATIC_ASSERT(offsetof(raphael_boot_memory_map_t, regions) == 8u,
                           "raphael_boot_memory_map_t regions offset changed");
RAPHAEL_BOOT_STATIC_ASSERT(sizeof(raphael_boot_adt_region_t) == 16u &&
                               RAPHAEL_BOOT_ALIGNOF(raphael_boot_adt_region_t) == 8u,
                           "raphael_boot_adt_region_t ABI layout changed");
RAPHAEL_BOOT_STATIC_ASSERT(sizeof(raphael_boot_handoff_t) == 72u &&
                               RAPHAEL_BOOT_ALIGNOF(raphael_boot_handoff_t) ==
                                   RAPHAEL_BOOT_HANDOFF_ALIGN,
                           "raphael_boot_handoff_t ABI layout/alignment changed");
RAPHAEL_BOOT_STATIC_ASSERT(offsetof(raphael_boot_handoff_t, memory_map) == 8u &&
                               offsetof(raphael_boot_handoff_t, adt) == 24u &&
                               offsetof(raphael_boot_handoff_t, config) == 40u &&
                               offsetof(raphael_boot_handoff_t, selected_profile) == 48u,
                           "raphael_boot_handoff_t field offsets changed");

#endif /* RAPHAEL_BOOT_CONTRACT_H */
