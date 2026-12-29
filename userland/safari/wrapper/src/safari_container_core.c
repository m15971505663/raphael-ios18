/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#if !defined(_POSIX_C_SOURCE)
#define _POSIX_C_SOURCE 200809L
#endif

#include "safari_container_core.h"

#include <dirent.h>
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>

static bool
component_char_ok(unsigned char c)
{
	return (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
	    (c >= '0' && c <= '9') || c == '.' || c == '_' || c == '-';
}

const char *
safari_container_status_message(enum safari_container_status status)
{
	switch (status) {
	case SAFARI_CONTAINER_OK:
		return "ok";
	case SAFARI_CONTAINER_NOT_FOUND:
		return "matching container not found";
	case SAFARI_CONTAINER_INVALID_ARGUMENT:
		return "invalid argument";
	case SAFARI_CONTAINER_IO_ERROR:
		return "container directory I/O error";
	case SAFARI_CONTAINER_BUFFER_TOO_SMALL:
		return "output buffer too small";
	}
	return "unknown container status";
}

bool
safari_container_component_valid(const char *name)
{
	size_t len;
	size_t i;

	if (name == NULL)
		return false;
	len = strlen(name);
	if (len == 0 || len > 128)
		return false;
	if (name[0] == '.')
		return false;
	for (i = 0; i < len; i++) {
		if (!component_char_ok((unsigned char)name[i]))
			return false;
	}
	return true;
}

bool
safari_container_identifier_valid(const char *identifier)
{
	size_t len;
	size_t i;

	if (identifier == NULL)
		return false;
	len = strlen(identifier);
	if (len == 0 || len > 255)
		return false;
	for (i = 0; i < len; i++) {
		if (!component_char_ok((unsigned char)identifier[i]))
			return false;
	}
	if (strstr(identifier, "..") != NULL)
		return false;
	return true;
}

static int
join_path(const char *left, const char *right, char *out, size_t out_capacity)
{
	size_t left_len;
	size_t right_len;
	bool slash;

	if (left == NULL || right == NULL || out == NULL || out_capacity == 0 ||
	    left[0] == '\0' || right[0] == '\0')
		return SAFARI_CONTAINER_INVALID_ARGUMENT;
	left_len = strlen(left);
	right_len = strlen(right);
	slash = left[left_len - 1] != '/';
	if (left_len + (slash ? 1u : 0u) + right_len + 1u > out_capacity)
		return SAFARI_CONTAINER_BUFFER_TOO_SMALL;
	memcpy(out, left, left_len);
	if (slash)
		out[left_len] = '/';
	memcpy(out + left_len + (slash ? 1u : 0u), right, right_len + 1u);
	return SAFARI_CONTAINER_OK;
}

int
safari_container_metadata_path(const char *containers_root,
    const char *component, char *out, size_t out_capacity)
{
	char leaf[160];
	int status;

	if (!safari_container_component_valid(component))
		return SAFARI_CONTAINER_INVALID_ARGUMENT;
	if (snprintf(leaf, sizeof(leaf), "%s/%s", component,
	    SAFARI_METADATA_FILENAME) >= (int)sizeof(leaf))
		return SAFARI_CONTAINER_BUFFER_TOO_SMALL;
	status = join_path(containers_root, leaf, out, out_capacity);
	return status;
}

int
safari_container_resolve(const char *containers_root, const char *identifier,
    safari_identifier_reader_fn reader, void *context, char *out_path,
    size_t out_capacity)
{
	DIR *dir;
	struct dirent *entry;
	char best[160];
	bool found = false;

	if (containers_root == NULL || identifier == NULL || reader == NULL ||
	    out_path == NULL || out_capacity == 0 ||
	    !safari_container_identifier_valid(identifier))
		return SAFARI_CONTAINER_INVALID_ARGUMENT;
	dir = opendir(containers_root);
	if (dir == NULL) {
		if (errno == ENOENT)
			return SAFARI_CONTAINER_NOT_FOUND;
		return SAFARI_CONTAINER_IO_ERROR;
	}
	while ((entry = readdir(dir)) != NULL) {
		char metadata_path[512];
		char candidate_id[256];
		struct stat st;
		int status;

		if (!safari_container_component_valid(entry->d_name))
			continue;
		status = safari_container_metadata_path(containers_root,
		    entry->d_name, metadata_path, sizeof(metadata_path));
		if (status != SAFARI_CONTAINER_OK)
			continue;
		if (stat(metadata_path, &st) != 0 || !S_ISREG(st.st_mode))
			continue;
		memset(candidate_id, 0, sizeof(candidate_id));
		if (reader(metadata_path, candidate_id, sizeof(candidate_id),
		    context) != 0)
			continue;
		candidate_id[sizeof(candidate_id) - 1u] = '\0';
		if (strcmp(candidate_id, identifier) != 0)
			continue;
		if (!found || strcmp(entry->d_name, best) < 0) {
			size_t len = strlen(entry->d_name);
			if (len >= sizeof(best))
				continue;
			memcpy(best, entry->d_name, len + 1u);
			found = true;
		}
	}
	closedir(dir);
	if (!found)
		return SAFARI_CONTAINER_NOT_FOUND;
	return join_path(containers_root, best, out_path, out_capacity);
}
