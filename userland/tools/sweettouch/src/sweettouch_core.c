/* SPDX-License-Identifier: BSD-2-Clause-Patent */
#include "sweettouch_core.h"

#include "raphael_tool_util.h"

#include <stddef.h>
#include <string.h>

/* Parse a coordinate numerically first; range is checked after all fields. */
static bool
sweettouch_parse_coord(const char *text, uint32_t *out)
{
	return raphael_tool_parse_uint(text, 1000000u, out);
}

static int32_t
sweettouch_interp(uint32_t start, uint32_t end, uint32_t index, uint32_t steps)
{
	int64_t delta = (int64_t)end - (int64_t)start;
	int64_t numerator = delta * (int64_t)index;
	int64_t offset;

	if (numerator >= 0) {
		offset = (numerator + (int64_t)(steps / 2u)) / (int64_t)steps;
	} else {
		offset = (numerator - (int64_t)(steps / 2u)) / (int64_t)steps;
	}
	return (int32_t)start + (int32_t)offset;
}

static enum sweettouch_status
sweettouch_build_tap(uint32_t x, uint32_t y, struct sweettouch_plan *plan)
{
	plan->command = SWEETTOUCH_TAP;
	plan->duration_ms = SWEETTOUCH_FRAME_MS;
	plan->count = 2u;
	plan->events[0].type = SWEETTOUCH_DOWN;
	plan->events[0].x = x;
	plan->events[0].y = y;
	plan->events[0].delay_ms = SWEETTOUCH_FRAME_MS;
	plan->events[1].type = SWEETTOUCH_UP;
	plan->events[1].x = x;
	plan->events[1].y = y;
	plan->events[1].delay_ms = 0;
	return SWEETTOUCH_OK;
}

static enum sweettouch_status
sweettouch_build_swipe(uint32_t x1, uint32_t y1, uint32_t x2, uint32_t y2,
    uint32_t duration_ms, struct sweettouch_plan *plan)
{
	uint32_t steps = duration_ms / SWEETTOUCH_FRAME_MS;
	uint32_t base_delay;
	uint32_t remainder;
	uint32_t index;

	if (duration_ms < 1u || duration_ms > SWEETTOUCH_MAX_DURATION_MS) {
		return SWEETTOUCH_ERR_RANGE;
	}
	if (steps < 2u) {
		steps = 2u;
	}
	if (steps + 1u > SWEETTOUCH_MAX_EVENTS) {
		return SWEETTOUCH_ERR_RANGE;
	}

	base_delay = duration_ms / steps;
	remainder = duration_ms % steps;

	plan->command = SWEETTOUCH_SWIPE;
	plan->duration_ms = duration_ms;
	plan->count = steps + 1u;

	plan->events[0].type = SWEETTOUCH_DOWN;
	plan->events[0].x = x1;
	plan->events[0].y = y1;
	plan->events[0].delay_ms = 0;

	for (index = 1u; index < steps; index++) {
		struct sweettouch_event *event = &plan->events[index];
		int32_t ix = sweettouch_interp(x1, x2, index, steps);
		int32_t iy = sweettouch_interp(y1, y2, index, steps);

		event->type = SWEETTOUCH_MOVE;
		event->x = ix < 0 ? 0u : (uint32_t)ix;
		event->y = iy < 0 ? 0u : (uint32_t)iy;
		event->delay_ms = base_delay + (index <= remainder ? 1u : 0u);
	}
	plan->events[steps].type = SWEETTOUCH_UP;
	plan->events[steps].x = x2;
	plan->events[steps].y = y2;
	plan->events[steps].delay_ms = base_delay + (steps <= remainder ? 1u : 0u);
	return SWEETTOUCH_OK;
}

enum sweettouch_status
sweettouch_plan_from_args(int argc, const char *const *argv, struct sweettouch_plan *out)
{
	struct sweettouch_plan plan;
	enum sweettouch_status status;

	if (argv == NULL || out == NULL) {
		return SWEETTOUCH_ERR_USAGE;
	}
	memset(&plan, 0, sizeof(plan));
	if (argc < 2 || argv[1] == NULL) {
		return SWEETTOUCH_ERR_USAGE;
	}
	if (strcmp(argv[1], "tap") == 0) {
		uint32_t x = 0, y = 0;

		if (argc != 4 || argv[2] == NULL || argv[3] == NULL) {
			return SWEETTOUCH_ERR_USAGE;
		}
		if (!sweettouch_parse_coord(argv[2], &x) ||
		    !sweettouch_parse_coord(argv[3], &y)) {
			return SWEETTOUCH_ERR_ARGUMENT;
		}
		if (x > SWEETTOUCH_LOGICAL_WIDTH || y > SWEETTOUCH_LOGICAL_HEIGHT) {
			return SWEETTOUCH_ERR_RANGE;
		}
		status = sweettouch_build_tap(x, y, &plan);
	} else if (strcmp(argv[1], "swipe") == 0) {
		uint32_t x1 = 0, y1 = 0, x2 = 0, y2 = 0, duration = 0;

		if (argc != 7) {
			return SWEETTOUCH_ERR_USAGE;
		}
		for (int i = 2; i <= 6; i++) {
			if (argv[i] == NULL) {
				return SWEETTOUCH_ERR_USAGE;
			}
		}
		if (!sweettouch_parse_coord(argv[2], &x1) ||
		    !sweettouch_parse_coord(argv[3], &y1) ||
		    !sweettouch_parse_coord(argv[4], &x2) ||
		    !sweettouch_parse_coord(argv[5], &y2) ||
		    !raphael_tool_parse_uint(argv[6], SWEETTOUCH_MAX_DURATION_MS + 1u, &duration)) {
			return SWEETTOUCH_ERR_ARGUMENT;
		}
		if (x1 > SWEETTOUCH_LOGICAL_WIDTH || y1 > SWEETTOUCH_LOGICAL_HEIGHT ||
		    x2 > SWEETTOUCH_LOGICAL_WIDTH || y2 > SWEETTOUCH_LOGICAL_HEIGHT ||
		    duration < 1u || duration > SWEETTOUCH_MAX_DURATION_MS) {
			return SWEETTOUCH_ERR_RANGE;
		}
		status = sweettouch_build_swipe(x1, y1, x2, y2, duration, &plan);
	} else {
		return SWEETTOUCH_ERR_USAGE;
	}
	if (status != SWEETTOUCH_OK) {
		return status;
	}
	*out = plan;
	return SWEETTOUCH_OK;
}

const char *
sweettouch_status_message(enum sweettouch_status status)
{
	switch (status) {
	case SWEETTOUCH_OK:
		return "ok";
	case SWEETTOUCH_ERR_USAGE:
		return "usage: sweettouch tap X Y | sweettouch swipe X1 Y1 X2 Y2 DURATION_MS";
	case SWEETTOUCH_ERR_ARGUMENT:
		return "invalid numeric argument";
	case SWEETTOUCH_ERR_RANGE:
		return "argument out of range";
	default:
		return "unknown status";
	}
}

double
sweettouch_normalized_x(uint32_t x)
{
	return (double)x / (double)SWEETTOUCH_LOGICAL_WIDTH;
}

double
sweettouch_normalized_y(uint32_t y)
{
	return (double)y / (double)SWEETTOUCH_LOGICAL_HEIGHT;
}
