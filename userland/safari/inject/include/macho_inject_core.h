/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#ifndef RAPHAEL_MACHO_INJECT_CORE_H
#define RAPHAEL_MACHO_INJECT_CORE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define MACHO_INJECT_MAX_PATH 1023

enum macho_inject_error {
	MACHO_INJECT_OK = 0,
	MACHO_INJECT_ERR_ARGUMENT,
	MACHO_INJECT_ERR_FORMAT,
	MACHO_INJECT_ERR_TRUNCATED,
	MACHO_INJECT_ERR_COMMAND_BOUNDS,
	MACHO_INJECT_ERR_ALREADY_PRESENT,
	MACHO_INJECT_ERR_NO_SLACK,
	MACHO_INJECT_ERR_SLACK_NONZERO,
	MACHO_INJECT_ERR_NOT_INJECTED,
	MACHO_INJECT_ERR_DUPLICATE_DYLIB,
	MACHO_INJECT_ERR_SIGNATURE_MISSING,
	MACHO_INJECT_ERR_SIGNATURE_INVALID,
	MACHO_INJECT_ERR_NOT_ADHOC,
	MACHO_INJECT_ERR_IDENTIFIER_MISMATCH,
	MACHO_INJECT_ERR_ENTITLEMENTS_MISSING,
};

struct macho_inject_info {
	uint32_t ncmds_before;
	uint32_t ncmds_after;
	uint32_t sizeofcmds_before;
	uint32_t sizeofcmds_after;
	uint32_t injected_cmdsize;
	size_t slack_offset;
	size_t slack_size;
};

const char *macho_inject_error_string(enum macho_inject_error error);
bool macho_inject_identifier_valid(const char *identifier);
bool macho_inject_dylib_path_valid(const char *path);

/* Mutates buf in place; output file size is unchanged until ldid re-signs. */
int macho_inject_dylib(uint8_t *buf, size_t len, const char *dylib_path,
    struct macho_inject_info *info, enum macho_inject_error *error);

int macho_verify_dylib(const uint8_t *buf, size_t len, const char *dylib_path,
    enum macho_inject_error *error);

int macho_verify_adhoc_signature(const uint8_t *buf, size_t len,
    const char *expected_identifier, bool require_entitlements,
    enum macho_inject_error *error);

#endif /* RAPHAEL_MACHO_INJECT_CORE_H */
