/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * sweettouch: dispatch synthetic digitizer tap/swipe events through the
 * IOKit HID event system (IOHIDEventSystemClientDispatchEvent), matching the
 * workspace evidence in 2026-12-26-firstboot/opt4 and hackios HID interface
 * observations. All private symbols are resolved dynamically; no Apple
 * private headers are used. On-device dispatch requires a HID event system
 * responder and remains pending T-M2-16 verification on the new kernel.
 */
#include "sweettouch_core.h"

#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>

typedef void *iohid_event_ref;
typedef void *iohid_client_ref;
typedef const void *cf_allocator_ref;
typedef long cf_index;

typedef iohid_client_ref (*client_create_fn)(cf_allocator_ref);
typedef void (*client_dispatch_fn)(iohid_client_ref, iohid_event_ref);
typedef iohid_event_ref (*create_digitizer_fn)(cf_allocator_ref, uint64_t, uint32_t,
    uint32_t, uint32_t, uint32_t, uint32_t, double, double, double, double, double,
    double, unsigned char, unsigned char, uint32_t);
typedef iohid_event_ref (*create_finger_fn)(cf_allocator_ref, uint64_t, uint32_t,
    uint32_t, uint32_t, double, double, double, double, double, unsigned char,
    unsigned char, uint32_t);
typedef void (*event_append_fn)(iohid_event_ref, iohid_event_ref, uint32_t);
typedef void (*event_set_int_fn)(iohid_event_ref, uint32_t, cf_index);
typedef void (*cf_release_fn)(const void *);

#define IOKIT_FRAMEWORK_PATH "/System/Library/Frameworks/IOKit.framework/IOKit"
#define CORE_FOUNDATION_PATH \
	"/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"

/* HID digitizer constants from hackios HID interface observations. */
#define HID_TRANSDUCER_HAND 3u
#define HID_MASK_RANGE 0x1u
#define HID_MASK_TOUCH 0x2u
#define HID_MASK_POSITION 0x4u
#define HID_FIELD_IS_BUILT_IN 0x4u
#define HID_FIELD_DISPLAY_INTEGRATED 0xb0019u

extern uint64_t mach_absolute_time(void);

static int
sweettouch_dispatch(const struct sweettouch_plan *plan)
{
	void *iokit = NULL;
	void *cf = NULL;
	iohid_client_ref client = NULL;
	client_create_fn client_create = NULL;
	client_dispatch_fn client_dispatch = NULL;
	create_digitizer_fn create_digitizer = NULL;
	create_finger_fn create_finger = NULL;
	event_append_fn event_append = NULL;
	event_set_int_fn event_set_int = NULL;
	cf_release_fn cf_release = NULL;
	int rc = 0;

	iokit = dlopen(IOKIT_FRAMEWORK_PATH, RTLD_NOW);
	cf = dlopen(CORE_FOUNDATION_PATH, RTLD_NOW);
	if (iokit == NULL || cf == NULL) {
		fprintf(stderr, "sweettouch: dlopen failed (iokit=%s cf=%s)\n",
		    iokit ? "ok" : "fail", cf ? "ok" : "fail");
		rc = 3;
		goto out;
	}
	*(void **)(&client_create) = dlsym(iokit, "IOHIDEventSystemClientCreate");
	*(void **)(&client_dispatch) = dlsym(iokit, "IOHIDEventSystemClientDispatchEvent");
	*(void **)(&create_digitizer) = dlsym(iokit, "IOHIDEventCreateDigitizerEvent");
	*(void **)(&create_finger) = dlsym(iokit, "IOHIDEventCreateDigitizerFingerEvent");
	*(void **)(&event_append) = dlsym(iokit, "IOHIDEventAppendEvent");
	*(void **)(&event_set_int) = dlsym(iokit, "IOHIDEventSetIntegerValue");
	*(void **)(&cf_release) = dlsym(cf, "CFRelease");
	if (client_create == NULL || client_dispatch == NULL || create_digitizer == NULL ||
	    create_finger == NULL || event_append == NULL || event_set_int == NULL ||
	    cf_release == NULL) {
		fprintf(stderr, "sweettouch: required IOKit HID symbol missing\n");
		rc = 3;
		goto out;
	}

	client = client_create(NULL);
	if (client == NULL) {
		fprintf(stderr, "sweettouch: IOHIDEventSystemClientCreate failed\n");
		rc = 4;
		goto out;
	}

	for (uint32_t i = 0; i < plan->count; i++) {
		const struct sweettouch_event *item = &plan->events[i];
		unsigned char touching = item->type != SWEETTOUCH_UP ? 1u : 0u;
		uint32_t change = item->type == SWEETTOUCH_MOVE ?
		    HID_MASK_POSITION : (HID_MASK_RANGE | HID_MASK_TOUCH);
		uint32_t hand_mask = change & ~HID_MASK_RANGE;
		double x = sweettouch_normalized_x(item->x);
		double y = sweettouch_normalized_y(item->y);
		uint64_t now = mach_absolute_time();
		iohid_event_ref hand = create_digitizer(NULL, now, HID_TRANSDUCER_HAND,
		    0, 0, hand_mask, 0, x, y, 0.0, 0.0, 0.0, 0.0, touching, touching, 0);
		iohid_event_ref finger = NULL;

		if (hand == NULL) {
			fprintf(stderr, "sweettouch: digitizer hand event creation failed\n");
			rc = 4;
			goto out;
		}
		event_set_int(hand, HID_FIELD_DISPLAY_INTEGRATED, 1);
		event_set_int(hand, HID_FIELD_IS_BUILT_IN, 1);
		finger = create_finger(NULL, now, 1, 2, change, x, y, 0.0,
		    touching ? 1.0 : 0.0, 0.0, touching, touching, 0);
		if (finger == NULL) {
			fprintf(stderr, "sweettouch: digitizer finger event creation failed\n");
			cf_release(hand);
			rc = 4;
			goto out;
		}
		event_set_int(finger, HID_FIELD_DISPLAY_INTEGRATED, 1);
		event_append(hand, finger, 0);
		cf_release(finger);
		client_dispatch(client, hand);
		cf_release(hand);
		if (item->delay_ms > 0u) {
			usleep(item->delay_ms * 1000u);
		}
	}
	printf("sweettouch: dispatched %s events=%u duration_ms=%u\n",
	    plan->command == SWEETTOUCH_TAP ? "tap" : "swipe", plan->count,
	    plan->duration_ms);

out:
	if (client != NULL && cf_release != NULL) {
		cf_release(client);
	}
	if (cf != NULL) {
		dlclose(cf);
	}
	if (iokit != NULL) {
		dlclose(iokit);
	}
	return rc;
}

int
main(int argc, char **argv)
{
	struct sweettouch_plan plan;
	enum sweettouch_status status = sweettouch_plan_from_args(
	    argc, (const char *const *)argv, &plan);

	if (status != SWEETTOUCH_OK) {
		fprintf(stderr, "sweettouch: %s\n", sweettouch_status_message(status));
		return 2;
	}
	return sweettouch_dispatch(&plan);
}
