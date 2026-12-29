/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * MobileSafari container URL wrapper (clean-room).
 *
 * Root cause recorded in workspace evidence 2026-12-26-opt4 (结论.md:97-98):
 * system MobileSafari has LaunchServices _containerized=0, so its data
 * container URL resolves to nil and NSURL initFileURLWithPath:isDirectory:
 * raises NSInvalidArgumentException. SafariCore also asks NSFileManager for
 * the mobileSafari container, the mobileSafari group container, and arbitrary
 * application-group containers. This wrapper replaces those three
 * NSFileManager instance methods in-process (no execve: execve changes
 * pidversion and invalidates RunningBoard's cached audit token), resolves
 * containers by reading each container's metadata identifier, and then calls
 * MobileSafariUI's MobileSafariUIMain from the already-loaded framework.
 *
 * No Apple headers or private headers are included; Objective-C runtime and
 * Foundation classes are resolved dynamically with dlopen/dlsym.
 */
#if !defined(_POSIX_C_SOURCE)
#define _POSIX_C_SOURCE 200809L
#endif

#include "safari_container_core.h"

#include <dlfcn.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

typedef void *safari_id;
typedef void *safari_sel;
typedef void *safari_class;
typedef void *safari_method;

typedef safari_class (*objc_get_class_fn)(const char *);
typedef safari_sel (*sel_register_name_fn)(const char *);
typedef safari_method (*class_get_instance_method_fn)(safari_class,
    safari_sel);
typedef void *(*method_set_implementation_fn)(safari_method, void *);
typedef void *(*objc_autorelease_pool_push_fn)(void);
typedef void (*objc_autorelease_pool_pop_fn)(void *);
typedef safari_id (*msg_send_class_cstr_fn)(safari_id, safari_sel,
    const char *);
typedef safari_id (*msg_send_obj1_fn)(safari_id, safari_sel, safari_id);
typedef safari_id (*msg_send_obj1_bool_fn)(safari_id, safari_sel, safari_id,
    bool);
typedef const char *(*msg_send_utf8_fn)(safari_id, safari_sel);

struct wrapper_runtime {
	void *objc_handle;
	void *foundation_handle;
	objc_get_class_fn get_class;
	sel_register_name_fn register_name;
	class_get_instance_method_fn get_instance_method;
	method_set_implementation_fn set_method_implementation;
	objc_autorelease_pool_push_fn pool_push;
	objc_autorelease_pool_pop_fn pool_pop;
	void *msg_send;
	safari_class nsstring_class;
	safari_class nsdictionary_class;
	safari_class nsurl_class;
	safari_sel sel_string_utf8;
	safari_sel sel_dictionary_contents;
	safari_sel sel_object_for_key;
	safari_sel sel_utf8_string;
	safari_sel sel_file_url;
};

static struct wrapper_runtime g_rt;

static safari_id
send_class_cstr(safari_class cls, safari_sel sel, const char *value)
{
	msg_send_class_cstr_fn fn = (msg_send_class_cstr_fn)g_rt.msg_send;

	return fn(cls, sel, value);
}

static safari_id
send_obj1(safari_id obj, safari_sel sel, safari_id arg)
{
	msg_send_obj1_fn fn = (msg_send_obj1_fn)g_rt.msg_send;

	return fn(obj, sel, arg);
}

static safari_id
send_obj1_bool(safari_id obj, safari_sel sel, safari_id arg, bool flag)
{
	msg_send_obj1_bool_fn fn = (msg_send_obj1_bool_fn)g_rt.msg_send;

	return fn(obj, sel, arg, flag);
}

static const char *
send_utf8(safari_id obj)
{
	msg_send_utf8_fn fn = (msg_send_utf8_fn)g_rt.msg_send;

	return fn(obj, g_rt.sel_utf8_string);
}

static int
foundation_read_identifier(const char *metadata_path, char *out,
    size_t out_capacity, void *context)
{
	safari_id path_string = NULL;
	safari_id dictionary = NULL;
	safari_id key = NULL;
	safari_id value = NULL;
	const char *utf8;
	void *pool = NULL;
	size_t len;

	(void)context;
	if (metadata_path == NULL || out == NULL || out_capacity == 0)
		return -1;
	if (g_rt.pool_push != NULL)
		pool = g_rt.pool_push();
	path_string = send_class_cstr(g_rt.nsstring_class, g_rt.sel_string_utf8,
	    metadata_path);
	if (path_string != NULL) {
		dictionary = send_obj1(g_rt.nsdictionary_class,
		    g_rt.sel_dictionary_contents, path_string);
	}
	if (dictionary != NULL) {
		key = send_class_cstr(g_rt.nsstring_class,
		    g_rt.sel_string_utf8, "MCMMetadataIdentifier");
	}
	if (key != NULL)
		value = send_obj1(dictionary, g_rt.sel_object_for_key, key);
	if (value != NULL) {
		utf8 = send_utf8(value);
		if (utf8 != NULL) {
			len = strlen(utf8);
			if (len > 0 && len < out_capacity) {
				memcpy(out, utf8, len + 1u);
				if (g_rt.pool_pop != NULL && pool != NULL)
					g_rt.pool_pop(pool);
				return 0;
			}
		}
	}
	if (g_rt.pool_pop != NULL && pool != NULL)
		g_rt.pool_pop(pool);
	return -1;
}

static safari_id
resolve_container_url(const char *containers_root, const char *identifier)
{
	char container_path[1024];
	safari_id path_string;
	int status;

	status = safari_container_resolve(containers_root, identifier,
	    foundation_read_identifier, NULL, container_path,
	    sizeof(container_path));
	if (status != SAFARI_CONTAINER_OK)
		return NULL;
	path_string = send_class_cstr(g_rt.nsstring_class, g_rt.sel_string_utf8,
	    container_path);
	if (path_string == NULL)
		return NULL;
	return send_obj1_bool(g_rt.nsurl_class, g_rt.sel_file_url, path_string,
	    true);
}

static safari_id
safari_mobile_safari_container_url(safari_id self, safari_sel cmd)
{
	(void)self;
	(void)cmd;
	return resolve_container_url(SAFARI_DATA_CONTAINERS_ROOT,
	    SAFARI_APP_CONTAINER_ID);
}

static safari_id
safari_mobile_safari_group_container_url(safari_id self, safari_sel cmd)
{
	(void)self;
	(void)cmd;
	return resolve_container_url(SAFARI_GROUP_CONTAINERS_ROOT,
	    SAFARI_GROUP_CONTAINER_ID);
}

static safari_id
safari_group_container_url_for(safari_id self, safari_sel cmd,
    safari_id group_identifier)
{
	const char *identifier;
	char local_id[256];

	(void)self;
	(void)cmd;
	if (group_identifier == NULL)
		return NULL;
	identifier = send_utf8(group_identifier);
	if (identifier == NULL || strlen(identifier) >= sizeof(local_id))
		return NULL;
	memcpy(local_id, identifier, strlen(identifier) + 1u);
	if (!safari_container_identifier_valid(local_id))
		return NULL;
	return resolve_container_url(SAFARI_GROUP_CONTAINERS_ROOT, local_id);
}

static int
install_method(safari_class cls, const char *selector_name, void *replacement)
{
	safari_sel selector = g_rt.register_name(selector_name);
	safari_method method;

	if (selector == NULL)
		return -1;
	method = g_rt.get_instance_method(cls, selector);
	if (method == NULL) {
		fprintf(stderr, "safari-wrapper: NSFileManager method %s not found\n",
		    selector_name);
		return -1;
	}
	if (g_rt.set_method_implementation(method, replacement) == NULL) {
		fprintf(stderr, "safari-wrapper: cannot replace %s\n",
		    selector_name);
		return -1;
	}
	return 0;
}

static void *
open_library(const char *path, const char *label)
{
	void *handle = dlopen(path, RTLD_NOW);

	if (handle == NULL) {
		fprintf(stderr, "safari-wrapper: dlopen %s failed: %s\n", label,
		    dlerror() != NULL ? dlerror() : "unknown error");
	}
	return handle;
}

static void *
resolve_symbol(void *handle, const char *name)
{
	return dlsym(handle, name);
}

int
main(int argc, char **argv, char **envp)
{
	void *mobile_safari_ui;
	safari_class file_manager_class;
	int (*mobile_safari_ui_main)(int, char **, char **);

	g_rt.objc_handle = open_library("/usr/lib/libobjc.A.dylib", "libobjc");
	g_rt.foundation_handle = open_library(
	    "/System/Library/Frameworks/Foundation.framework/Foundation",
	    "Foundation");
	mobile_safari_ui = open_library(
	    "/System/Library/PrivateFrameworks/MobileSafariUI.framework/"
	    "MobileSafariUI", "MobileSafariUI");
	if (g_rt.objc_handle == NULL || g_rt.foundation_handle == NULL ||
	    mobile_safari_ui == NULL)
		return 2;

	g_rt.get_class = (objc_get_class_fn)resolve_symbol(g_rt.objc_handle,
	    "objc_getClass");
	g_rt.register_name = (sel_register_name_fn)resolve_symbol(
	    g_rt.objc_handle, "sel_registerName");
	g_rt.get_instance_method =
	    (class_get_instance_method_fn)resolve_symbol(g_rt.objc_handle,
	    "class_getInstanceMethod");
	g_rt.set_method_implementation =
	    (method_set_implementation_fn)resolve_symbol(g_rt.objc_handle,
	    "method_setImplementation");
	g_rt.pool_push = (objc_autorelease_pool_push_fn)resolve_symbol(
	    g_rt.objc_handle, "objc_autoreleasePoolPush");
	g_rt.pool_pop = (objc_autorelease_pool_pop_fn)resolve_symbol(
	    g_rt.objc_handle, "objc_autoreleasePoolPop");
	g_rt.msg_send = resolve_symbol(g_rt.objc_handle, "objc_msgSend");
	if (g_rt.get_class == NULL || g_rt.register_name == NULL ||
	    g_rt.get_instance_method == NULL ||
	    g_rt.set_method_implementation == NULL || g_rt.msg_send == NULL) {
		fprintf(stderr, "safari-wrapper: required libobjc symbols missing\n");
		return 2;
	}

	g_rt.nsstring_class = g_rt.get_class("NSString");
	g_rt.nsdictionary_class = g_rt.get_class("NSDictionary");
	g_rt.nsurl_class = g_rt.get_class("NSURL");
	file_manager_class = g_rt.get_class("NSFileManager");
	if (g_rt.nsstring_class == NULL || g_rt.nsdictionary_class == NULL ||
	    g_rt.nsurl_class == NULL || file_manager_class == NULL) {
		fprintf(stderr, "safari-wrapper: Foundation classes missing\n");
		return 2;
	}
	g_rt.sel_string_utf8 = g_rt.register_name("stringWithUTF8String:");
	g_rt.sel_dictionary_contents =
	    g_rt.register_name("dictionaryWithContentsOfFile:");
	g_rt.sel_object_for_key = g_rt.register_name("objectForKey:");
	g_rt.sel_utf8_string = g_rt.register_name("UTF8String");
	g_rt.sel_file_url = g_rt.register_name("fileURLWithPath:isDirectory:");
	if (g_rt.sel_string_utf8 == NULL || g_rt.sel_dictionary_contents == NULL ||
	    g_rt.sel_object_for_key == NULL || g_rt.sel_utf8_string == NULL ||
	    g_rt.sel_file_url == NULL) {
		fprintf(stderr, "safari-wrapper: Foundation selectors missing\n");
		return 2;
	}

	if (install_method(file_manager_class,
	    "safari_mobileSafariContainerDirectoryURL",
	    (void *)safari_mobile_safari_container_url) != 0 ||
	    install_method(file_manager_class,
	    "safari_mobileSafariGroupContainerDirectoryURL",
	    (void *)safari_mobile_safari_group_container_url) != 0 ||
	    install_method(file_manager_class,
	    "containerURLForSecurityApplicationGroupIdentifier:",
	    (void *)safari_group_container_url_for) != 0)
		return 3;

	mobile_safari_ui_main = (int (*)(int, char **, char **))resolve_symbol(
	    mobile_safari_ui, "MobileSafariUIMain");
	if (mobile_safari_ui_main == NULL) {
		fprintf(stderr, "safari-wrapper: MobileSafariUIMain not found: %s\n",
		    dlerror() != NULL ? dlerror() : "unknown error");
		return 2;
	}
	return mobile_safari_ui_main(argc, argv, envp);
}
