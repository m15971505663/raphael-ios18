/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * mtl_plugin_contract.h - C ABI contract boundary for iOS 18.7.8 Metal
 * driver-plugin loading and MTLCompiler compiler plugins (host-verified thin
 * header; no Apple private headers are copied here).
 *
 * Source of truth:
 *   docs/gpu-metal-ios18-spi-forensics.md
 *   tests/gpu_ios18_spi_contract.json  (task T-M3-PRE-02, confirmed-static)
 *
 * Only static-evidence ("confirmed-static") facts are expressed as C types or
 * constants.  Unconfirmed details stay in comments marked "open-item" and are
 * deliberately not encoded as structs, field layouts or numeric bit values.
 *
 * Freestanding C11: includes only <stdint.h> and <stddef.h> and calls no libc
 * functions, so the header can be compiled for host tests or iOS userland.
 */
#ifndef MTL_PLUGIN_CONTRACT_H
#define MTL_PLUGIN_CONTRACT_H

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* ------------------------------------------------------------------------- */
/* MTLCompiler plugin exported C entry names (confirmed-static)              */
/*                                                                           */
/* dlsym() resolves the C source names below; Mach-O export symbols carry    */
/* one leading underscore.  The lookup sequence observed in 32023/32024      */
/* MTLCompilerPluginInterface::init is: Create, Delete,                      */
/* BuildRequestWithOptions (falling back to BuildRequest),                   */
/* BuildRequestWithSerializedBitcode, ReleaseReply.                          */
/* ------------------------------------------------------------------------- */

#define MTL_COMPILER_ENTRY_CREATE "MTLCompilerCreate"
#define MTL_COMPILER_ENTRY_DELETE "MTLCompilerDelete"
#define MTL_COMPILER_ENTRY_BUILD_REQUEST "MTLCompilerBuildRequest"
#define MTL_COMPILER_ENTRY_BUILD_REQUEST_WITH_OPTIONS "MTLCompilerBuildRequestWithOptions"
#define MTL_COMPILER_ENTRY_BUILD_REQUEST_SERIALIZED "MTLCompilerBuildRequestWithSerializedBitcode"
#define MTL_COMPILER_ENTRY_RELEASE_REPLY "MTLCompilerReleaseReply"

/* Matching Mach-O symbol spellings (one leading underscore). */
#define MTL_COMPILER_SYMBOL_CREATE "_MTLCompilerCreate"
#define MTL_COMPILER_SYMBOL_DELETE "_MTLCompilerDelete"
#define MTL_COMPILER_SYMBOL_BUILD_REQUEST "_MTLCompilerBuildRequest"
#define MTL_COMPILER_SYMBOL_BUILD_REQUEST_WITH_OPTIONS "_MTLCompilerBuildRequestWithOptions"
#define MTL_COMPILER_SYMBOL_BUILD_REQUEST_SERIALIZED "_MTLCompilerBuildRequestWithSerializedBitcode"
#define MTL_COMPILER_SYMBOL_RELEASE_REPLY "_MTLCompilerReleaseReply"

/* ------------------------------------------------------------------------- */
/* MTLCompiler plugin loading path contract (confirmed-static)               */
/* ------------------------------------------------------------------------- */

/* Value observed at the dlopen call: RTLD_LAZY | RTLD_LOCAL. */
#define MTL_COMPILER_PLUGIN_DLOPEN_MODE 5

/* validPathPrefixes from MTLCompilerPluginInterface::init. */
#define MTL_COMPILER_PLUGIN_PREFIX_EXTENSIONS "/System/Library/Extensions/"
#define MTL_COMPILER_PLUGIN_PREFIX_PRIVATE_FRAMEWORKS "/System/Library/PrivateFrameworks/"

/* validPluginSuffixes from MTLCompilerPluginInterface::init. */
#define MTL_COMPILER_PLUGIN_SUFFIX_FRAMEWORK ".framework"
#define MTL_COMPILER_PLUGIN_SUFFIX_BUNDLE ".bundle"

#define MTL_COMPILER_PLUGIN_PREFIX_COUNT 2
#define MTL_COMPILER_PLUGIN_SUFFIX_COUNT 2

static inline int mtl_compiler_plugin_has_prefix(const char *path, const char *prefix) {
    size_t i = 0;
    while (prefix[i] != '\0') {
        if (path[i] != prefix[i]) {
            return 0;
        }
        i++;
    }
    return 1;
}

static inline int mtl_compiler_plugin_has_suffix(const char *path, const char *suffix) {
    size_t path_len = 0;
    size_t suffix_len = 0;
    size_t i = 0;
    while (path[path_len] != '\0') {
        path_len++;
    }
    while (suffix[suffix_len] != '\0') {
        suffix_len++;
    }
    if (suffix_len > path_len) {
        return 0;
    }
    while (i < suffix_len) {
        if (path[path_len - suffix_len + i] != suffix[i]) {
            return 0;
        }
        i++;
    }
    return 1;
}

/*
 * Pure C path whitelist matching MTLCompilerPluginInterface::init:
 *   - non-empty
 *   - prefix is one of the two validPathPrefixes
 *   - suffix is one of the two validPluginSuffixes
 *   - no ".." path component
 * The internal simulatorDummyPlugin special case is intentionally not
 * accepted here; self-built plugins must live under the standard paths.
 */
static inline int mtl_compiler_plugin_path_allowed(const char *path) {
    size_t i = 0;
    int prefix_ok;
    int suffix_ok;

    if (path == (const char *)0 || path[0] == '\0') {
        return 0;
    }

    while (path[i] != '\0') {
        if (path[i] == '.' && path[i + 1] == '.') {
            int at_start = (i == 0) || (path[i - 1] == '/');
            int at_end = (path[i + 2] == '\0') || (path[i + 2] == '/');
            if (at_start && at_end) {
                return 0;
            }
        }
        i++;
    }

    prefix_ok = mtl_compiler_plugin_has_prefix(path, MTL_COMPILER_PLUGIN_PREFIX_EXTENSIONS) ||
                mtl_compiler_plugin_has_prefix(path, MTL_COMPILER_PLUGIN_PREFIX_PRIVATE_FRAMEWORKS);
    suffix_ok = mtl_compiler_plugin_has_suffix(path, MTL_COMPILER_PLUGIN_SUFFIX_FRAMEWORK) ||
                mtl_compiler_plugin_has_suffix(path, MTL_COMPILER_PLUGIN_SUFFIX_BUNDLE);
    return prefix_ok && suffix_ok;
}

/* ------------------------------------------------------------------------- */
/* Confirmed-static C entry typedefs (4 of the 6 exported symbols)           */
/* ------------------------------------------------------------------------- */

/*
 * MTLCompilerCreate: x0 = target_data, x1 = size; returns x0 pointer; no x8
 * sret.  open-item: the target_data buffer layout.  Static AGX code reads a
 * 12-byte header plus two variable payloads, while the TurnipMetal host
 * reference treats size == 4 as a 4-byte chip number.  This header therefore
 * exposes only (const void *, size_t) and defines no buffer struct, field or
 * offset constant.
 */
typedef void *(*mtl_compiler_create_fn)(const void *target_data, size_t size);

/* MTLCompilerDelete: x0 = plugin; returns void. */
typedef void (*mtl_compiler_delete_fn)(void *plugin);

/* MTLCompilerReleaseReply: x0 = plugin only; it never reads x1; returns void. */
typedef void (*mtl_compiler_release_reply_fn)(void *plugin);

/*
 * MTLCompilerBuildRequestWithSerializedBitcode: 13 argument slots confirmed-
 * static (x0..x7 plus 5 stack slots): plugin, key bytes/size, a uint32_t slot
 * (width confirmed, exact meaning open-item), bitcode bytes/size, then six
 * output pointers alternating const void ** and size_t * (binary, statistics,
 * compile_time in the TurnipMetal host reference order; exact AGX semantics
 * open-item) and a final const char ** error slot.  Returns int w0; no x8
 * sret.  Static observation of AGXCompilerCore: this entry zeroes the six
 * outputs, writes *error and returns 1; whether the runtime uses this path is
 * an open-item.
 */
typedef int (*mtl_compiler_build_serialized_fn)(
    void *plugin,
    const void *key_bytes,
    size_t key_size,
    uint32_t flags_or_version,
    const void *bitcode,
    size_t bitcode_size,
    const void **binary,
    size_t *binary_size,
    const void **statistics,
    size_t *statistics_size,
    const void **compile_time,
    size_t *compile_time_size,
    const char **error);

/*
 * MTLCompilerBuildRequest and MTLCompilerBuildRequestWithOptions:
 * confirmed-static: both symbols exist, return int w0 and have no x8 sret.
 * open-item: exact input/output types and stack-slot mapping are unconfirmed,
 * so no C function-pointer typedef is provided for either symbol; downstream
 * code must not assume an unverified prototype.  Only the symbol-name string
 * macros above are exposed until an on-device trace unlocks the types.
 */

/* ------------------------------------------------------------------------- */
/* Metal driver plugin loading constants (confirmed-static)                  */
/*                                                                           */
/* Metal matches IOKit service IOAcceleratorES.  MetalPluginName (required   */
/* CFString) and MetalPluginClassName (optional CFString) are IOKit service  */
/* registry property keys, not Info.plist keys.  The bundle path is          */
/* /System/Library/Extensions/<MetalPluginName>.bundle.                      */
/* Candidate classes must be subclasses of _MTLDevice.  The loader           */
/* instantiates the class with the single-argument selector                 */
/* initWithAcceleratorPort: (ObjC method signature (id, SEL, io_service_t),  */
/* port in x2).  The two-argument initWithAcceleratorPort:options: selector  */
/* is only the IOGPU internal forward with options = 0.  NSPrincipalClass is  */
/* reached only through the -[NSBundle principalClass] fallback.             */
/* ------------------------------------------------------------------------- */

#define MTL_PLUGIN_IOKIT_SERVICE_NAME "IOAcceleratorES"
#define MTL_PLUGIN_IOKIT_PROPERTY_NAME "MetalPluginName"
#define MTL_PLUGIN_IOKIT_PROPERTY_CLASS_NAME "MetalPluginClassName"
#define MTL_PLUGIN_INSTALL_DIR "/System/Library/Extensions/"
#define MTL_PLUGIN_BUNDLE_SUFFIX ".bundle"
#define MTL_PLUGIN_DEVICE_INIT_SELECTOR "initWithAcceleratorPort:"
#define MTL_PLUGIN_DEVICE_INIT_OPTIONS_SELECTOR "initWithAcceleratorPort:options:"

/*
 * open-item: actual raphael IOAcceleratorES service property values, AMFI /
 * code-signing / entitlement requirements for a self-built bundle, and
 * NSPrincipalClass runtime resolution require on-device authorized probes.
 * service flag bit values and chip-id constants are intentionally absent.
 */

#ifdef __cplusplus
}
#endif

#endif /* MTL_PLUGIN_CONTRACT_H */
