/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#ifndef RAPHAEL_SAFARI_CONTAINER_CORE_H
#define RAPHAEL_SAFARI_CONTAINER_CORE_H

#include <stdbool.h>
#include <stddef.h>

#define SAFARI_METADATA_FILENAME ".com.apple.mobile_container_manager.metadata.plist"
#define SAFARI_APP_CONTAINER_ID "com.apple.mobilesafari"
#define SAFARI_GROUP_CONTAINER_ID "group.com.apple.safari"
#define SAFARI_DATA_CONTAINERS_ROOT "/private/var/mobile/Containers/Data/Application"
#define SAFARI_GROUP_CONTAINERS_ROOT "/private/var/mobile/Containers/Shared/AppGroup"

enum safari_container_status {
	SAFARI_CONTAINER_OK = 0,
	SAFARI_CONTAINER_NOT_FOUND,
	SAFARI_CONTAINER_INVALID_ARGUMENT,
	SAFARI_CONTAINER_IO_ERROR,
	SAFARI_CONTAINER_BUFFER_TOO_SMALL,
};

typedef int (*safari_identifier_reader_fn)(const char *metadata_path,
    char *out, size_t out_capacity, void *context);

const char *safari_container_status_message(enum safari_container_status status);
bool safari_container_component_valid(const char *name);
bool safari_container_identifier_valid(const char *identifier);
int safari_container_metadata_path(const char *containers_root,
    const char *component, char *out, size_t out_capacity);
int safari_container_resolve(const char *containers_root,
    const char *identifier, safari_identifier_reader_fn reader, void *context,
    char *out_path, size_t out_capacity);

#endif /* RAPHAEL_SAFARI_CONTAINER_CORE_H */
