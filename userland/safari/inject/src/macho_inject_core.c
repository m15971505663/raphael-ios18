/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include "macho_inject_core.h"

#include <string.h>

#define MACHO_MAGIC_64 0xFEEDFACFu
#define CPU_TYPE_ARM64 0x0100000Cu
#define MH_EXECUTE 2u
#define MH_DYLIB 6u

#define LC_SYMTAB 0x00000002u
#define LC_LOAD_DYLIB 0x0000000Cu
#define LC_SEGMENT_64 0x00000019u
#define LC_CODE_SIGNATURE 0x0000001Du

#define CSMAGIC_EMBEDDED_SIGNATURE 0xFADE0CC0u
#define CSMAGIC_CODEDIRECTORY 0xFADE0C02u
#define CSMAGIC_EMBEDDED_ENTITLEMENTS 0xFADE7171u
#define CSSLOT_CODEDIRECTORY 0u
#define CSSLOT_ENTITLEMENTS 5u
#define CS_ADHOC 0x00000002u

#define MACHO_HEADER_SIZE 32u
#define LC_LOAD_DYLIB_MIN_SIZE 24u
#define LC_CODE_SIGNATURE_SIZE 16u
#define LC_SEGMENT_64_MIN_SIZE 72u
#define SECTION_64_SIZE 80u

struct macho_scan {
	uint32_t ncmds;
	uint32_t sizeofcmds;
	size_t cmds_end;
	size_t first_data;
	size_t code_sig_count;
	size_t code_sig_cmd_offset;
	uint32_t code_sig_dataoff;
	uint32_t code_sig_datasize;
	size_t dylib_matches;
};

static uint32_t
rd32le(const uint8_t *p)
{
	return ((uint32_t)p[0]) | ((uint32_t)p[1] << 8) |
	    ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

static uint64_t
rd64le(const uint8_t *p)
{
	return (uint64_t)rd32le(p) | ((uint64_t)rd32le(p + 4) << 32);
}

static uint32_t
rd32be(const uint8_t *p)
{
	return ((uint32_t)p[0] << 24) | ((uint32_t)p[1] << 16) |
	    ((uint32_t)p[2] << 8) | ((uint32_t)p[3]);
}

static void
wr32le(uint8_t *p, uint32_t value)
{
	p[0] = (uint8_t)(value & 0xFFu);
	p[1] = (uint8_t)((value >> 8) & 0xFFu);
	p[2] = (uint8_t)((value >> 16) & 0xFFu);
	p[3] = (uint8_t)((value >> 24) & 0xFFu);
}

static size_t
align8(size_t value)
{
	return (value + 7u) & ~(size_t)7u;
}

const char *
macho_inject_error_string(enum macho_inject_error error)
{
	switch (error) {
	case MACHO_INJECT_OK:
		return "ok";
	case MACHO_INJECT_ERR_ARGUMENT:
		return "invalid argument";
	case MACHO_INJECT_ERR_FORMAT:
		return "unsupported or malformed Mach-O header";
	case MACHO_INJECT_ERR_TRUNCATED:
		return "truncated Mach-O file";
	case MACHO_INJECT_ERR_COMMAND_BOUNDS:
		return "Mach-O load command out of bounds";
	case MACHO_INJECT_ERR_ALREADY_PRESENT:
		return "LC_LOAD_DYLIB already present";
	case MACHO_INJECT_ERR_NO_SLACK:
		return "insufficient Mach-O header slack";
	case MACHO_INJECT_ERR_SLACK_NONZERO:
		return "Mach-O header slack is not zero";
	case MACHO_INJECT_ERR_NOT_INJECTED:
		return "expected LC_LOAD_DYLIB is missing";
	case MACHO_INJECT_ERR_DUPLICATE_DYLIB:
		return "duplicate LC_LOAD_DYLIB entries";
	case MACHO_INJECT_ERR_SIGNATURE_MISSING:
		return "LC_CODE_SIGNATURE is missing";
	case MACHO_INJECT_ERR_SIGNATURE_INVALID:
		return "invalid adhoc Mach-O code signature";
	case MACHO_INJECT_ERR_NOT_ADHOC:
		return "CodeDirectory flags lack CS_ADHOC";
	case MACHO_INJECT_ERR_IDENTIFIER_MISMATCH:
		return "CodeDirectory identifier mismatch";
	case MACHO_INJECT_ERR_ENTITLEMENTS_MISSING:
		return "embedded entitlements slot is missing";
	}
	return "unknown Mach-O error";
}

bool
macho_inject_identifier_valid(const char *identifier)
{
	size_t len;
	size_t i;

	if (identifier == NULL)
		return false;
	len = strlen(identifier);
	if (len == 0 || len > 255)
		return false;
	if (!((identifier[0] >= 'A' && identifier[0] <= 'Z') ||
	    (identifier[0] >= 'a' && identifier[0] <= 'z') ||
	    (identifier[0] >= '0' && identifier[0] <= '9')))
		return false;
	for (i = 1; i < len; i++) {
		unsigned char c = (unsigned char)identifier[i];

		if (!((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
		    (c >= '0' && c <= '9') || c == '.' || c == '_' ||
		    c == '-'))
			return false;
	}
	return true;
}

bool
macho_inject_dylib_path_valid(const char *path)
{
	size_t len;
	size_t i;
	bool absolute;
	bool at_prefix;

	if (path == NULL)
		return false;
	len = strlen(path);
	if (len == 0 || len > MACHO_INJECT_MAX_PATH)
		return false;
	absolute = path[0] == '/';
	at_prefix = strncmp(path, "@rpath/", 7) == 0 ||
	    strncmp(path, "@loader_path/", 13) == 0 ||
	    strncmp(path, "@executable_path/", 17) == 0;
	if (!absolute && !at_prefix)
		return false;
	if (strstr(path, "..") != NULL)
		return false;
	for (i = 0; i < len; i++) {
		unsigned char c = (unsigned char)path[i];

		if (c <= 0x20 || c >= 0x7f)
			return false;
	}
	return true;
}

static int
scan_macho(const uint8_t *buf, size_t len, const char *dylib_path,
    struct macho_scan *out, enum macho_inject_error *error)
{
	uint32_t magic;
	uint32_t cputype;
	uint32_t filetype;
	uint32_t ncmds;
	uint32_t sizeofcmds;
	size_t cmds_end;
	size_t offset;
	size_t first_data;
	size_t i;
	size_t dylib_len;
	size_t code_sig_count = 0;
	size_t code_sig_cmd_offset = 0;
	uint32_t code_sig_dataoff = 0;
	uint32_t code_sig_datasize = 0;
	size_t dylib_matches = 0;

	if (buf == NULL || out == NULL || len < MACHO_HEADER_SIZE) {
		*error = MACHO_INJECT_ERR_TRUNCATED;
		return -1;
	}
	magic = rd32le(buf);
	cputype = rd32le(buf + 4);
	filetype = rd32le(buf + 12);
	if (magic != MACHO_MAGIC_64 || cputype != CPU_TYPE_ARM64 ||
	    (filetype != MH_EXECUTE && filetype != MH_DYLIB)) {
		*error = MACHO_INJECT_ERR_FORMAT;
		return -1;
	}
	ncmds = rd32le(buf + 16);
	sizeofcmds = rd32le(buf + 20);
	if (ncmds == 0 || ncmds > 4096 || sizeofcmds < 8 ||
	    (uint64_t)MACHO_HEADER_SIZE + sizeofcmds > (uint64_t)len) {
		*error = MACHO_INJECT_ERR_TRUNCATED;
		return -1;
	}
	cmds_end = MACHO_HEADER_SIZE + (size_t)sizeofcmds;
	first_data = len;
	offset = MACHO_HEADER_SIZE;
	dylib_len = dylib_path != NULL ? strlen(dylib_path) : 0;
	for (i = 0; i < ncmds; i++) {
		uint32_t cmd;
		uint32_t cmdsize;
		const uint8_t *command;

		if (offset + 8u > cmds_end) {
			*error = MACHO_INJECT_ERR_COMMAND_BOUNDS;
			return -1;
		}
		command = buf + offset;
		cmd = rd32le(command);
		cmdsize = rd32le(command + 4);
		if (cmdsize < 8u || (cmdsize % 8u) != 0u ||
		    offset + (size_t)cmdsize > cmds_end) {
			*error = MACHO_INJECT_ERR_COMMAND_BOUNDS;
			return -1;
		}
		if (cmd == LC_LOAD_DYLIB) {
			uint32_t name_offset;
			size_t start;
			size_t max;
			size_t ulen;

			if (cmdsize < LC_LOAD_DYLIB_MIN_SIZE) {
				*error = MACHO_INJECT_ERR_COMMAND_BOUNDS;
				return -1;
			}
			name_offset = rd32le(command + 8);
			if (name_offset < LC_LOAD_DYLIB_MIN_SIZE ||
			    name_offset >= cmdsize) {
				*error = MACHO_INJECT_ERR_COMMAND_BOUNDS;
				return -1;
			}
			start = offset + name_offset;
			max = offset + cmdsize;
			while (start < max && buf[start] != 0)
				start++;
			if (start >= max) {
				*error = MACHO_INJECT_ERR_COMMAND_BOUNDS;
				return -1;
			}
			ulen = start - (offset + name_offset);
			if (dylib_path != NULL && ulen == dylib_len &&
			    memcmp(buf + offset + name_offset, dylib_path,
			    ulen) == 0)
				dylib_matches++;
		} else if (cmd == LC_CODE_SIGNATURE) {
			uint32_t dataoff;
			uint32_t datasize;

			if (cmdsize < LC_CODE_SIGNATURE_SIZE ||
			    code_sig_count > 0) {
				*error = MACHO_INJECT_ERR_SIGNATURE_INVALID;
				return -1;
			}
			dataoff = rd32le(command + 8);
			datasize = rd32le(command + 12);
			if (datasize == 0 || dataoff > len ||
			    datasize > len - dataoff) {
				*error = MACHO_INJECT_ERR_SIGNATURE_INVALID;
				return -1;
			}
			code_sig_count = 1;
			code_sig_cmd_offset = offset;
			code_sig_dataoff = dataoff;
			code_sig_datasize = datasize;
		} else if (cmd == LC_SEGMENT_64) {
			uint32_t nsects;
			size_t sect_index;

			if (cmdsize < LC_SEGMENT_64_MIN_SIZE) {
				*error = MACHO_INJECT_ERR_COMMAND_BOUNDS;
				return -1;
			}
			nsects = rd32le(command + 64);
			if ((uint64_t)LC_SEGMENT_64_MIN_SIZE +
			    (uint64_t)nsects * SECTION_64_SIZE > cmdsize) {
				*error = MACHO_INJECT_ERR_COMMAND_BOUNDS;
				return -1;
			}
			for (sect_index = 0; sect_index < nsects; sect_index++) {
				const uint8_t *section =
				    command + LC_SEGMENT_64_MIN_SIZE +
				    sect_index * SECTION_64_SIZE;
				uint32_t soff = rd32le(section + 48);
				uint64_t ssize = rd64le(section + 40);

				if (soff == 0)
					continue;
				if ((uint64_t)soff > (uint64_t)len ||
				    ssize > (uint64_t)len - (uint64_t)soff) {
					*error = MACHO_INJECT_ERR_TRUNCATED;
					return -1;
				}
				if (ssize > 0 && (size_t)soff < first_data)
					first_data = (size_t)soff;
			}
		} else if (cmd == LC_SYMTAB) {
			uint32_t symoff;
			uint32_t nsyms;
			uint32_t stroff;
			uint32_t strsize;

			if (cmdsize < 24u) {
				*error = MACHO_INJECT_ERR_COMMAND_BOUNDS;
				return -1;
			}
			symoff = rd32le(command + 8);
			nsyms = rd32le(command + 12);
			stroff = rd32le(command + 16);
			strsize = rd32le(command + 20);
			if (nsyms > 0) {
				if ((uint64_t)symoff +
				    (uint64_t)nsyms * 16u > (uint64_t)len ||
				    symoff == 0) {
					*error = MACHO_INJECT_ERR_TRUNCATED;
					return -1;
				}
				if ((size_t)symoff < first_data)
					first_data = (size_t)symoff;
			}
			if (strsize > 0) {
				if ((uint64_t)stroff + (uint64_t)strsize >
				    (uint64_t)len || stroff == 0) {
					*error = MACHO_INJECT_ERR_TRUNCATED;
					return -1;
				}
				if ((size_t)stroff < first_data)
					first_data = (size_t)stroff;
			}
		}
		offset += (size_t)cmdsize;
	}
	if (offset != cmds_end || first_data < cmds_end) {
		*error = MACHO_INJECT_ERR_COMMAND_BOUNDS;
		return -1;
	}
	out->ncmds = ncmds;
	out->sizeofcmds = sizeofcmds;
	out->cmds_end = cmds_end;
	out->first_data = first_data;
	out->code_sig_count = code_sig_count;
	out->code_sig_cmd_offset = code_sig_cmd_offset;
	out->code_sig_dataoff = code_sig_dataoff;
	out->code_sig_datasize = code_sig_datasize;
	out->dylib_matches = dylib_matches;
	*error = MACHO_INJECT_OK;
	return 0;
}

int
macho_inject_dylib(uint8_t *buf, size_t len, const char *dylib_path,
    struct macho_inject_info *info, enum macho_inject_error *error)
{
	struct macho_scan scan;
	enum macho_inject_error local_error = MACHO_INJECT_OK;
	size_t path_len;
	size_t cmdsize;
	size_t new_end;
	size_t i;
	uint8_t *command;

	if (buf == NULL || dylib_path == NULL || info == NULL || error == NULL) {
		if (error != NULL)
			*error = MACHO_INJECT_ERR_ARGUMENT;
		return -1;
	}
	if (!macho_inject_dylib_path_valid(dylib_path)) {
		*error = MACHO_INJECT_ERR_ARGUMENT;
		return -1;
	}
	if (scan_macho(buf, len, dylib_path, &scan, &local_error) != 0) {
		*error = local_error;
		return -1;
	}
	if (scan.dylib_matches > 0) {
		*error = MACHO_INJECT_ERR_ALREADY_PRESENT;
		return -1;
	}
	path_len = strlen(dylib_path);
	cmdsize = LC_LOAD_DYLIB_MIN_SIZE + align8(path_len + 1u);
	if (cmdsize > 0xFFFFFFFFu || cmdsize > len ||
	    scan.cmds_end > len - cmdsize) {
		*error = MACHO_INJECT_ERR_NO_SLACK;
		return -1;
	}
	new_end = scan.cmds_end + cmdsize;
	if (scan.first_data < new_end) {
		*error = MACHO_INJECT_ERR_NO_SLACK;
		return -1;
	}
	for (i = scan.cmds_end; i < scan.first_data; i++) {
		if (buf[i] != 0) {
			*error = MACHO_INJECT_ERR_SLACK_NONZERO;
			return -1;
		}
	}
	command = buf + scan.cmds_end;
	wr32le(command + 0, LC_LOAD_DYLIB);
	wr32le(command + 4, (uint32_t)cmdsize);
	wr32le(command + 8, LC_LOAD_DYLIB_MIN_SIZE);
	wr32le(command + 12, 0);
	wr32le(command + 16, 0);
	wr32le(command + 20, 0);
	memcpy(command + LC_LOAD_DYLIB_MIN_SIZE, dylib_path, path_len + 1u);
	wr32le(buf + 16, scan.ncmds + 1u);
	wr32le(buf + 20, scan.sizeofcmds + (uint32_t)cmdsize);
	info->ncmds_before = scan.ncmds;
	info->ncmds_after = scan.ncmds + 1u;
	info->sizeofcmds_before = scan.sizeofcmds;
	info->sizeofcmds_after = scan.sizeofcmds + (uint32_t)cmdsize;
	info->injected_cmdsize = (uint32_t)cmdsize;
	info->slack_offset = scan.cmds_end;
	info->slack_size = scan.first_data - scan.cmds_end;
	*error = MACHO_INJECT_OK;
	return 0;
}

int
macho_verify_dylib(const uint8_t *buf, size_t len, const char *dylib_path,
    enum macho_inject_error *error)
{
	struct macho_scan scan;
	enum macho_inject_error local_error = MACHO_INJECT_OK;

	if (buf == NULL || dylib_path == NULL || error == NULL) {
		if (error != NULL)
			*error = MACHO_INJECT_ERR_ARGUMENT;
		return -1;
	}
	if (!macho_inject_dylib_path_valid(dylib_path)) {
		*error = MACHO_INJECT_ERR_ARGUMENT;
		return -1;
	}
	if (scan_macho(buf, len, dylib_path, &scan, &local_error) != 0) {
		*error = local_error;
		return -1;
	}
	if (scan.dylib_matches == 0) {
		*error = MACHO_INJECT_ERR_NOT_INJECTED;
		return -1;
	}
	if (scan.dylib_matches > 1) {
		*error = MACHO_INJECT_ERR_DUPLICATE_DYLIB;
		return -1;
	}
	*error = MACHO_INJECT_OK;
	return 0;
}

int
macho_verify_adhoc_signature(const uint8_t *buf, size_t len,
    const char *expected_identifier, bool require_entitlements,
    enum macho_inject_error *error)
{
	struct macho_scan scan;
	enum macho_inject_error local_error = MACHO_INJECT_OK;
	const uint8_t *blob;
	uint32_t magic;
	uint32_t blob_length;
	uint32_t slot_count;
	size_t slot_index;
	size_t cd_offset = 0;
	size_t cd_length = 0;
	bool cd_found = false;
	bool ent_found = false;
	uint32_t flags;
	uint32_t ident_offset;
	size_t ident_start;
	size_t ident_end;

	if (buf == NULL || error == NULL) {
		if (error != NULL)
			*error = MACHO_INJECT_ERR_ARGUMENT;
		return -1;
	}
	if (scan_macho(buf, len, NULL, &scan, &local_error) != 0) {
		*error = local_error;
		return -1;
	}
	if (scan.code_sig_count == 0) {
		*error = MACHO_INJECT_ERR_SIGNATURE_MISSING;
		return -1;
	}
	blob = buf + scan.code_sig_dataoff;
	blob_length = scan.code_sig_datasize;
	if (blob_length < 12u) {
		*error = MACHO_INJECT_ERR_SIGNATURE_INVALID;
		return -1;
	}
	magic = rd32be(blob);
	blob_length = rd32be(blob + 4);
	slot_count = rd32be(blob + 8);
	if (magic != CSMAGIC_EMBEDDED_SIGNATURE || blob_length < 12u ||
	    blob_length > scan.code_sig_datasize || slot_count == 0 ||
	    slot_count > (blob_length - 12u) / 8u) {
		*error = MACHO_INJECT_ERR_SIGNATURE_INVALID;
		return -1;
	}
	for (slot_index = 0; slot_index < slot_count; slot_index++) {
		size_t entry = 12u + slot_index * 8u;
		uint32_t slot_type = rd32be(blob + entry);
		uint32_t slot_offset = rd32be(blob + entry + 4);
		uint32_t slot_magic;
		uint32_t slot_length;

		if (slot_offset < 12u + slot_count * 8u ||
		    slot_offset > blob_length ||
		    blob_length - slot_offset < 8u) {
			*error = MACHO_INJECT_ERR_SIGNATURE_INVALID;
			return -1;
		}
		slot_magic = rd32be(blob + slot_offset);
		slot_length = rd32be(blob + slot_offset + 4);
		if (slot_length < 8u ||
		    (uint32_t)(blob_length - slot_offset) < slot_length) {
			*error = MACHO_INJECT_ERR_SIGNATURE_INVALID;
			return -1;
		}
		if (slot_type == CSSLOT_CODEDIRECTORY) {
			if (cd_found || slot_magic != CSMAGIC_CODEDIRECTORY ||
			    slot_length < 44u) {
				*error = MACHO_INJECT_ERR_SIGNATURE_INVALID;
				return -1;
			}
			cd_found = true;
			cd_offset = slot_offset;
			cd_length = slot_length;
		} else if (slot_type == CSSLOT_ENTITLEMENTS) {
			if (ent_found || slot_magic != CSMAGIC_EMBEDDED_ENTITLEMENTS ||
			    slot_length <= 8u) {
				*error = MACHO_INJECT_ERR_SIGNATURE_INVALID;
				return -1;
			}
			ent_found = true;
		}
	}
	if (!cd_found) {
		*error = MACHO_INJECT_ERR_SIGNATURE_INVALID;
		return -1;
	}
	flags = rd32be(blob + cd_offset + 12);
	if ((flags & CS_ADHOC) == 0u) {
		*error = MACHO_INJECT_ERR_NOT_ADHOC;
		return -1;
	}
	ident_offset = rd32be(blob + cd_offset + 20);
	if (ident_offset == 0u || ident_offset >= cd_length) {
		*error = MACHO_INJECT_ERR_SIGNATURE_INVALID;
		return -1;
	}
	ident_start = cd_offset + ident_offset;
	ident_end = ident_start;
	while (ident_end < cd_offset + cd_length && blob[ident_end] != 0)
		ident_end++;
	if (ident_end >= cd_offset + cd_length || ident_end == ident_start) {
		*error = MACHO_INJECT_ERR_SIGNATURE_INVALID;
		return -1;
	}
	if (expected_identifier != NULL) {
		size_t expected_len = strlen(expected_identifier);
		if (expected_len != ident_end - ident_start ||
		    memcmp(blob + ident_start, expected_identifier,
		    expected_len) != 0) {
			*error = MACHO_INJECT_ERR_IDENTIFIER_MISMATCH;
			return -1;
		}
	}
	if (require_entitlements && !ent_found) {
		*error = MACHO_INJECT_ERR_ENTITLEMENTS_MISSING;
		return -1;
	}
	*error = MACHO_INJECT_OK;
	return 0;
}
