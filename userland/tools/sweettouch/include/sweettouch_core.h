/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable sweettouch contract: command-line parsing, logical 375x812
 * coordinate validation and deterministic tap/swipe event plan generation.
 */
#ifndef SWEETTOUCH_CORE_H
#define SWEETTOUCH_CORE_H

#include <stdbool.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/*
 * Logical coordinate space from workspace evidence (2026-12-26-display-seam:
 * "sweettouch swipe 187 680 187 260 300 (375x812 coordinates)"). The iOS
 * digitizer/HID event interface consumes normalized [0,1] coordinates, so
 * logical points are divided by these dimensions in the glue.
 */
#define SWEETTOUCH_LOGICAL_WIDTH 375u
#define SWEETTOUCH_LOGICAL_HEIGHT 812u

/*
 * One sample per display frame: boards/raphael/board.toml [display].refresh_hz
 * = 60 (pinned raphael-dts Visionox F66456 panel node). ceil(1000/60) = 17 ms.
 * Used for tap dwell and swipe interpolation steps.
 */
#define SWEETTOUCH_FRAME_MS 17u

#define SWEETTOUCH_MAX_DURATION_MS 60000u
#define SWEETTOUCH_MAX_EVENTS 4096u

enum sweettouch_status {
	SWEETTOUCH_OK = 0,
	SWEETTOUCH_ERR_USAGE = 1,
	SWEETTOUCH_ERR_ARGUMENT = 2,
	SWEETTOUCH_ERR_RANGE = 3,
};

enum sweettouch_command {
	SWEETTOUCH_TAP = 0,
	SWEETTOUCH_SWIPE = 1,
};

enum sweettouch_event_type {
	SWEETTOUCH_DOWN = 0,
	SWEETTOUCH_MOVE = 1,
	SWEETTOUCH_UP = 2,
};

struct sweettouch_event {
	enum sweettouch_event_type type;
	uint32_t x;
	uint32_t y;
	uint32_t delay_ms; /* sleep after dispatching this event */
};

struct sweettouch_plan {
	enum sweettouch_command command;
	uint32_t duration_ms;
	uint32_t count;
	struct sweettouch_event events[SWEETTOUCH_MAX_EVENTS];
};

/*
 * Parse argv (including argv[0]) into a deterministic plan:
 *   sweettouch tap X Y
 *   sweettouch swipe X1 Y1 X2 Y2 DURATION_MS
 * Coordinates are inclusive logical points 0..375 (x), 0..812 (y).
 * Swipe duration is 1..60000 ms; steps = max(2, duration_ms / 17), total
 * event delays sum exactly to duration_ms. Plan starts with DOWN and ends
 * with UP at the destination. On failure *out is left untouched.
 */
enum sweettouch_status
sweettouch_plan_from_args(int argc, const char *const *argv, struct sweettouch_plan *out);

const char *
sweettouch_status_message(enum sweettouch_status status);

/* Normalized HID coordinates in [0.0, 1.0]. */
double sweettouch_normalized_x(uint32_t x);
double sweettouch_normalized_y(uint32_t y);

#ifdef __cplusplus
}
#endif

#endif /* SWEETTOUCH_CORE_H */
