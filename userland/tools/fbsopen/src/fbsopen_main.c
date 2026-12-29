/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * fbsopen: request that FrontBoardServices launch an application and unlock
 * the device if needed.
 *
 * Evidence: workspace record 2026-12-26-firstboot (FrontBoardServices
 * FBSOpenApplicationOptions/Service SPI, UnlockDevice/PromptUnlockDevice
 * keys) and 2026-12-26-opt4 (fbsopen com.apple.Preferences launches Settings).
 * Private framework symbols are resolved at runtime with dlopen/dlsym; no
 * Apple private headers are used. Actual app launch completion is
 * asynchronous and is not observed by this minimal tool; exit 0 means the
 * request was handed to FrontBoardServices (pending T-M2-16 verification on
 * the new rootfs/kernel).
 */
#include "fbsopen_core.h"

#include <dlfcn.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

typedef const void *cf_type_ref;
typedef const void *cf_allocator_ref;
typedef const void *cf_string_ref;
typedef const void *cf_dictionary_ref;
typedef void *fbs_id;
typedef void *fbs_sel;
typedef void *fbs_class;

typedef cf_string_ref (*cf_string_create_cstr_fn)(cf_allocator_ref, const char *, uint32_t);
typedef cf_dictionary_ref (*cf_dictionary_create_fn)(
    cf_allocator_ref, const void *const *, const void *const *, long, const void *, const void *);
typedef void (*cf_release_fn)(cf_type_ref);
typedef fbs_class (*objc_get_class_fn)(const char *);
typedef fbs_sel (*sel_register_name_fn)(const char *);
typedef fbs_id (*msg0_fn)(fbs_id, fbs_sel);
typedef fbs_id (*msg1_fn)(fbs_id, fbs_sel, fbs_id);
typedef void (*msg3_void_fn)(fbs_id, fbs_sel, fbs_id, fbs_id, fbs_id);

static int
fbsopen_dispatch(const char *bundle)
{
	static const char core_foundation_path[] =
	    "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation";
	static const char frontboard_path[] =
	    "/System/Library/PrivateFrameworks/FrontBoardServices.framework/FrontBoardServices";
	static const char objc_path[] = "/usr/lib/libobjc.A.dylib";

	void *cf = NULL;
	void *fbs = NULL;
	void *objc = NULL;
	cf_dictionary_ref dictionary = NULL;
	cf_string_ref identifier = NULL;
	int rc = 3;

	cf = dlopen(core_foundation_path, RTLD_NOW);
	fbs = dlopen(frontboard_path, RTLD_NOW);
	objc = dlopen(objc_path, RTLD_NOW);
	if (cf == NULL || fbs == NULL || objc == NULL) {
		fprintf(stderr, "fbsopen: dlopen failed (cf=%s fbs=%s objc=%s)\n",
		    cf ? "ok" : "fail", fbs ? "ok" : "fail", objc ? "ok" : "fail");
		goto out;
	}

	cf_string_create_cstr_fn string_create =
	    (cf_string_create_cstr_fn)dlsym(cf, "CFStringCreateWithCString");
	cf_dictionary_create_fn dict_create =
	    (cf_dictionary_create_fn)dlsym(cf, "CFDictionaryCreate");
	cf_release_fn cf_release = (cf_release_fn)dlsym(cf, "CFRelease");
	const void *const *bool_true_sym = (const void *const *)dlsym(cf, "kCFBooleanTrue");
	const void *key_callbacks = dlsym(cf, "kCFTypeDictionaryKeyCallBacks");
	const void *value_callbacks = dlsym(cf, "kCFTypeDictionaryValueCallBacks");
	objc_get_class_fn get_class = (objc_get_class_fn)dlsym(objc, "objc_getClass");
	sel_register_name_fn register_name = (sel_register_name_fn)dlsym(objc, "sel_registerName");
	void *msg_send_symbol = dlsym(objc, "objc_msgSend");
	const void *const *unlock_key_sym =
	    (const void *const *)dlsym(fbs, FBSOPEN_KEY_UNLOCK_DEVICE);
	const void *const *prompt_key_sym =
	    (const void *const *)dlsym(fbs, FBSOPEN_KEY_PROMPT_UNLOCK_DEVICE);

	if (string_create == NULL || dict_create == NULL || cf_release == NULL ||
	    bool_true_sym == NULL || key_callbacks == NULL || value_callbacks == NULL ||
	    get_class == NULL || register_name == NULL || msg_send_symbol == NULL ||
	    unlock_key_sym == NULL || prompt_key_sym == NULL) {
		fprintf(stderr, "fbsopen: required FrontBoardServices/CoreFoundation symbol missing\n");
		goto out;
	}

	identifier = string_create(NULL, bundle, 0x08000100u /* kCFStringEncodingUTF8 */);
	if (identifier == NULL) {
		fprintf(stderr, "fbsopen: CFStringCreateWithCString failed\n");
		rc = 4;
		goto out;
	}

	const void *boolean_true = *bool_true_sym;
	const void *keys[2];
	const void *values[2];
	keys[0] = *unlock_key_sym;
	values[0] = boolean_true;
	keys[1] = *prompt_key_sym;
	values[1] = boolean_true;
	dictionary = dict_create(NULL, keys, values, 2, key_callbacks, value_callbacks);
	if (dictionary == NULL) {
		fprintf(stderr, "fbsopen: CFDictionaryCreate failed\n");
		rc = 4;
		goto out;
	}

	fbs_class options_class = get_class(FBSOPEN_CLASS_OPTIONS);
	fbs_class service_class = get_class(FBSOPEN_CLASS_SERVICE);
	if (options_class == NULL || service_class == NULL) {
		fprintf(stderr, "fbsopen: FBSOpenApplication class not found\n");
		rc = 4;
		goto out;
	}

	fbs_id (*msg_send_0)(fbs_id, fbs_sel) = (msg0_fn)msg_send_symbol;
	fbs_id (*msg_send_1)(fbs_id, fbs_sel, fbs_id) = (msg1_fn)msg_send_symbol;
	void (*msg_send_3)(fbs_id, fbs_sel, fbs_id, fbs_id, fbs_id) =
	    (msg3_void_fn)msg_send_symbol;

	fbs_id options = msg_send_1((fbs_id)options_class,
	    register_name(FBSOPEN_SEL_OPTIONS_WITH_DICTIONARY), (fbs_id)dictionary);
	fbs_id service = msg_send_0((fbs_id)service_class,
	    register_name(FBSOPEN_SEL_SERVICE_DEFAULT_ENDPOINT));
	if (options == NULL || service == NULL) {
		fprintf(stderr, "fbsopen: FBSOpenApplication options/service unavailable\n");
		rc = 4;
		goto out;
	}

	msg_send_3(service, register_name(FBSOPEN_SEL_OPEN_APPLICATION),
	    (fbs_id)identifier, options, NULL);
	printf("fbsopen: dispatched %s (async completion unobserved)\n", bundle);
	rc = 0;

out:
	fflush(stderr);
	if (dictionary != NULL && cf != NULL) {
		cf_release_fn cf_release = (cf_release_fn)dlsym(cf, "CFRelease");
		if (cf_release != NULL) {
			cf_release(dictionary);
		}
	}
	if (identifier != NULL && cf != NULL) {
		cf_release_fn cf_release = (cf_release_fn)dlsym(cf, "CFRelease");
		if (cf_release != NULL) {
			cf_release(identifier);
		}
	}
	if (objc != NULL) {
		dlclose(objc);
	}
	if (fbs != NULL) {
		dlclose(fbs);
	}
	if (cf != NULL) {
		dlclose(cf);
	}
	return rc;
}

int
main(int argc, char **argv)
{
	struct fbsopen_request request;
	enum fbsopen_status status = fbsopen_parse_args(argc, (const char *const *)argv, &request);

	if (status != FBSOPEN_OK) {
		fprintf(stderr, "fbsopen: %s\n", fbsopen_status_message(status));
		return 2;
	}
	return fbsopen_dispatch(request.bundle_id);
}
