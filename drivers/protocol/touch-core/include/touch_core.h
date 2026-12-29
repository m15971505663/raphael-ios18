/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable Goodix GT9886 (DT compatible "goodix,gt9889") touch protocol core
 * for the raphael-ios18 touch subsystem (T-M2-07).
 *
 * Pure C11 logic: no I2C, MMIO, locking, IOKit, allocation or libc calls.
 * Board facts come from touch_core_facts.h (mirrored from
 * boards/raphael/board.toml [touch]); kernel glue performs I2C transfers and
 * GPIO/IRQ sequencing around the parsed frames and validated config blobs.
 *
 * Source selection:
 *   - Pinned mainline Linux commit
 *     adc218676eef25575469234709c2d87185ca223a (pins/linux-reference.toml):
 *     drivers/input/touchscreen/goodix.c has no "goodix,gt9889" OF match
 *     (lines 1529-1545) and limits config blobs to 240 B (lines 38-41), so it
 *     cannot describe the raphael GT9886 784 B config bin. It is still cited
 *     for the common 8-byte contact/max-10-contact/key-bit conventions
 *     (lines 34-36, 43-44, 402-415, 440-456).
 *   - Pinned raphael-dts commit
 *     59220a048d04516e7fe1dfc094507930166a1e60 (pins/linux-reference.toml):
 *     drivers/input/touchscreen/xiaomi/goodix_driver_gt9886/ implements the
 *     "goodix,gt9889" compatible (goodix_ts_i2c.c:32,2176-2181), the 784 B
 *     "normandy" config payload (goodix_cfg_bin.c:46-139, goodix_cfg_bin.h:
 *     30-76), checksum/bag validation (goodix_ts_i2c.c:1016-1101), version
 *     block checksum/masking (goodix_ts_i2c.c:730-795, goodix_ts_core.h:
 *     620-627), event frame/contacts/key (goodix_ts_i2c.c:1747-1811,
 *     1831-1905), coordinate transform (goodix_ts_i2c.c:1581-1597) and board
 *     DT limits (raphael-sm8150.dtsi:292-337).
 *
 * Frame layout (normandy; goodix_ts_i2c.c:1767-1811,1838-1883):
 *   [0] event flags: 0x80 touch, 0x40 request, 0x20 gesture, 0x10 hotknot
 *       (goodix_ts_core.h:76-79; goodix_ts_i2c.c:1924-1946)
 *   [1] touch state: low nibble = contact count, bit 4 = have_key
 *       (goodix_ts_i2c.c:1768-1770,1803-1805)
 *   [2 + 8*i ..] contact i: byte 0 id low nibble (bit 7 is pen, only used
 *       when pen_enable; raphael leaves pen-enable commented out at
 *       raphael-sm8150.dtsi:324), bytes 1-2 x LE16, bytes 3-4 y LE16,
 *       byte 5 width, byte 6 overlapping area, byte 7 area
 *       (goodix_ts_i2c.c:1839-1847,1875-1883)
 *   [2 + 8*N] key value, [3 + 8*N] checksum: sum of all 4+8*N bytes == 0
 *       (goodix_ts_i2c.c:1786-1799,1805)
 */
#ifndef RAPHAEL_TOUCH_CORE_H
#define RAPHAEL_TOUCH_CORE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

/* Config payload length of the public GT9886 "normandy" package. */
#define TOUCH_CORE_GT9886_CFG_LEN 784u
/* goodix_ts_i2c.c:71 TS_CFG_MAX_LEN, goodix_ts_core.h:64 GOODIX_CFG_MAX_SIZE. */
#define TOUCH_CORE_CFG_MAX_LEN 1024u
/* goodix_ts_i2c.c:72-74. */
#define TOUCH_CORE_CFG_HEAD_LEN 4u
#define TOUCH_CORE_CFG_BAG_NUM_INDEX 2u
#define TOUCH_CORE_CFG_BAG_START_INDEX 4u

/* Config-bin container layout: goodix_cfg_bin.h:7-16,30-76; parser c:46-139. */
#define TOUCH_CORE_CFG_BIN_HEAD_LEN 16u
#define TOUCH_CORE_CFG_BIN_VERSION_START_INDEX 5u
#define TOUCH_CORE_CFG_BIN_OFFSET_LEN 2u
#define TOUCH_CORE_CFG_PKG_CONST_INFO_LEN 56u
#define TOUCH_CORE_CFG_PKG_REG_INFO_LEN 65u
#define TOUCH_CORE_CFG_PKG_HEAD_LEN \
    (TOUCH_CORE_CFG_PKG_CONST_INFO_LEN + TOUCH_CORE_CFG_PKG_REG_INFO_LEN)
#define TOUCH_CORE_CFG_PKG_MAX 4u
/* goodix_cfg_bin.h:25-26. */
#define TOUCH_CORE_CFG_TYPE_NORMAL 0x01u
#define TOUCH_CORE_CFG_TYPE_HIGH_SENSE 0x03u

/* Version block rules: goodix_ts_i2c.c:730-795, goodix_ts_core.h:66-67. */
#define TOUCH_CORE_VERSION_MAX_LEN 255u
#define TOUCH_CORE_PID_MAX_LEN 8u
#define TOUCH_CORE_VID_MAX_LEN 8u
#define TOUCH_CORE_MAX_SENSOR_ID 5u

/* Event/state/contact conventions: goodix_ts_core.h:60-79,
 * goodix_ts_i2c.c:69,1767-1770,1801-1805; mainline goodix.c:34-36,43-44. */
#define TOUCH_CORE_MAX_CONTACTS 10u
#define TOUCH_CORE_CONTACT_SIZE 8u
#define TOUCH_CORE_MAX_KEYS 3u
#define TOUCH_CORE_EVENT_TOUCH 0x80u
#define TOUCH_CORE_EVENT_REQUEST 0x40u
#define TOUCH_CORE_EVENT_GESTURE 0x20u
#define TOUCH_CORE_EVENT_HOTKNOT 0x10u
#define TOUCH_CORE_STATE_COUNT_MASK 0x0Fu
#define TOUCH_CORE_STATE_HAVE_KEY 0x10u
#define TOUCH_CORE_FRAME_HEADER_SIZE 2u
#define TOUCH_CORE_FRAME_TRAILER_SIZE 2u
/* 2 header + 10*8 contacts + 1 key + 1 checksum = 84 bytes. */
#define TOUCH_CORE_FRAME_MAX_SIZE 84u

#if defined(__cplusplus)
static_assert(TOUCH_CORE_CFG_PKG_HEAD_LEN == 121u,
              "GT9886 package header must be 56 + 65 bytes");
static_assert(TOUCH_CORE_GT9886_CFG_LEN <= TOUCH_CORE_CFG_MAX_LEN,
              "GT9886 config must fit CFG_MAX_SIZE");
static_assert(TOUCH_CORE_FRAME_MAX_SIZE == 84u,
              "max GT9886 frame is 2 header + 10*8 contacts + key + checksum");
#else
_Static_assert(TOUCH_CORE_CFG_PKG_HEAD_LEN == 121u,
               "GT9886 package header must be 56 + 65 bytes");
_Static_assert(TOUCH_CORE_GT9886_CFG_LEN <= TOUCH_CORE_CFG_MAX_LEN,
               "GT9886 config must fit CFG_MAX_SIZE");
_Static_assert(TOUCH_CORE_FRAME_MAX_SIZE == 84u,
               "max GT9886 frame is 2 header + 10*8 contacts + key + checksum");
#endif

enum touch_core_status {
    TOUCH_CORE_OK = 0,
    TOUCH_CORE_ERR_INVALID_ARGUMENT = 1,
    TOUCH_CORE_ERR_EVENT_TYPE = 2,
    TOUCH_CORE_ERR_FRAME_LENGTH = 3,
    TOUCH_CORE_ERR_CHECKSUM = 4,
    TOUCH_CORE_ERR_TOUCH_COUNT = 5,
    TOUCH_CORE_ERR_CONTACT_STATE = 6,
    TOUCH_CORE_ERR_CONTACT_BOUNDS = 7,
    TOUCH_CORE_ERR_KEY_MAP = 8,
    TOUCH_CORE_ERR_CONFIG_LENGTH = 9,
    TOUCH_CORE_ERR_CONFIG_CHECKSUM = 10,
    TOUCH_CORE_ERR_CONFIG_BAG = 11,
    TOUCH_CORE_ERR_CFG_BIN_LENGTH = 12,
    TOUCH_CORE_ERR_CFG_BIN_CHECKSUM = 13,
    TOUCH_CORE_ERR_CFG_BIN_PACKAGE = 14,
    TOUCH_CORE_ERR_VERSION_LAYOUT = 15,
    TOUCH_CORE_ERR_VERSION_CHECKSUM = 16,
};

/* Board facts mirrored from boards/raphael/board.toml [touch] via facts.h. */
struct touch_core_board_facts {
    uint16_t i2c_addr;
    uint32_t i2c_clock_hz;
    uint16_t i2c_irq_gic_spi;
    uint16_t i2c_max_transfer;
    uint8_t register_addr_bytes;
    uint16_t reset_gpio;
    uint16_t irq_gpio;
    uint16_t vdd_gpio;
    uint16_t avdd_gpio;
    uint8_t irq_flags;
    uint32_t vtouch_load;
    uint16_t panel_max_id;
    uint16_t panel_max_x;
    uint16_t panel_max_y;
    uint16_t panel_max_w;
    uint16_t panel_max_p;
    uint16_t panel_max_fod;
    uint32_t power_on_delay_us;
    uint32_t power_off_delay_us;
    uint32_t reset_assert_us;
    uint32_t reset_release_ms;
    uint8_t reset_assert_level;
    uint8_t reset_release_level;
    uint8_t irq_gpio_init_level;
    uint8_t pinctrl_active_drive_strength;
    uint8_t pinctrl_suspend_int_drive_strength;
    uint8_t pinctrl_suspend_reset_drive_strength;
};

/* Version block layout derived from the selected GT9886 config package
 * (goodix_cfg_bin.c:482-505; goodix_ts_i2c.c:749-795). */
struct touch_core_version_layout {
    uint16_t block_len;
    uint16_t pid_offset;
    uint8_t pid_len;
    uint16_t vid_offset;
    uint8_t vid_len;
    uint16_t sensor_id_offset;
    uint8_t sensor_id_mask;
};

struct touch_core_version {
    uint8_t pid[TOUCH_CORE_PID_MAX_LEN];
    uint8_t vid[TOUCH_CORE_VID_MAX_LEN];
    uint8_t pid_len;
    uint8_t vid_len;
    uint8_t sensor_id;
};

struct touch_core_cfg_pkg {
    uint16_t offset;
    uint16_t length;
    const uint8_t *cfg;
    uint16_t cfg_len;
    uint8_t cfg_type;
    uint8_t sensor_id;
    char ic_type[16];
    uint16_t version_base;
    uint8_t version_len;
    uint16_t pid_addr;
    uint8_t pid_len;
    uint16_t vid_addr;
    uint8_t vid_len;
    uint16_t sensor_id_addr;
    uint8_t sensor_id_mask;
    uint16_t cfg_addr;
    uint16_t command_addr;
    uint16_t coord_addr;
    uint16_t esd_addr;
};

struct touch_core_cfg_bin {
    uint8_t pkg_count;
    uint8_t version[4];
    struct touch_core_cfg_pkg pkgs[TOUCH_CORE_CFG_PKG_MAX];
};

struct touch_core_contact {
    uint8_t id;
    uint16_t x;
    uint16_t y;
    uint8_t w;
    uint8_t overlap;
    uint8_t area;
};

struct touch_core_frame {
    uint8_t event_flags;
    uint8_t touch_count;
    bool have_key;
    uint8_t key_value;
    struct touch_core_contact contacts[TOUCH_CORE_MAX_CONTACTS];
};

/* Coordinate transform matching goodix_swap_coords (goodix_ts_i2c.c:1581-1597)
 * and the swapped axis maxima set in goodix_ts_core.c:1433-1434. */
struct touch_core_transform {
    bool swap_axis;
    bool invert_x;
    bool invert_y;
};

struct touch_core_keymap {
    uint8_t count;
    uint16_t codes[TOUCH_CORE_MAX_KEYS];
};

struct touch_core_key_state {
    uint32_t pressed_mask;
    uint8_t pressed_count;
    uint16_t codes[TOUCH_CORE_MAX_KEYS];
};

enum touch_core_status
touch_core_get_board_facts(struct touch_core_board_facts *out);

enum touch_core_status
touch_core_validate_board_facts(const struct touch_core_board_facts *facts);

/*
 * Validate a GT9886 "normandy" config block (length must be 784):
 *   - header first 4 bytes sum mod 256 == 0, bag count at index 2
 *     (goodix_ts_i2c.c:1045-1056);
 *   - bag_start begins at 4; each bag length is cfg[start+1] + 3 bytes,
 *     must stay inside 784 bytes and sum mod 256 == 0 (c:1065-1095);
 *   - every byte must belong to the header or one of the bags.
 */
enum touch_core_status
touch_core_validate_config(const uint8_t *cfg, size_t len,
                           uint8_t *out_bag_count);

/*
 * Parse the GT9886 cfg-bin container (goodix_cfg_bin.c:46-139):
 *   header {le32 bin_len, u8 checksum, u8 version[4], u8 pkg_num, 6 reserved}
 *   followed by pkg_num le16 offsets; checksum is sum(bytes[5..bin_len-1])
 *   mod 256 (c:76-86); packages carry a 121-byte const/reg header and a
 *   784-byte "normandy" config validated by touch_core_validate_config.
 */
enum touch_core_status
touch_core_parse_cfg_bin(const uint8_t *bin, size_t len,
                         struct touch_core_cfg_bin *out);

/*
 * Parse a version block: exact layout length, in-range pid/vid/sensor fields,
 * 8-bit checksum sum over the whole block == 0 (goodix_ts_i2c.c:766-795),
 * sensor id masked when mask != 0 and bounded by TOUCH_CORE_MAX_SENSOR_ID
 * (goodix_ts_i2c.c:311-314, goodix_ts_core.h:620-627).
 */
enum touch_core_status
touch_core_parse_version(const uint8_t *block, size_t len,
                         const struct touch_core_version_layout *layout,
                         struct touch_core_version *out);

/*
 * Parse one touch event frame. Requires:
 *   - event_flags has TOUCH bit set, no request/gesture/hotknot-only frame;
 *   - len == 4 + 8*count (truncated/oversized frames rejected);
 *   - count <= min(facts.panel_max_id, 10);
 *   - checksum sum over all 4+8*count bytes mod 256 == 0;
 *   - contact id byte <= 0x0F (pen/reserved bits rejected), id unique and
 *     < facts.panel_max_id;
 *   - x <= panel_max_x, y <= panel_max_y, w <= panel_max_w,
 *     overlap <= panel_max_fod, area <= panel_max_p
 *     (raphael-sm8150.dtsi:311-316; goodix_ts_i2c.c:98-130).
 * On failure *out is left untouched.
 */
enum touch_core_status
touch_core_parse_frame(const uint8_t *buf, size_t len,
                       const struct touch_core_board_facts *facts,
                       struct touch_core_frame *out);

/*
 * Apply swap/invert scaling to one parsed contact (goodix_ts_i2c.c:1581-1597)
 * after rechecking raw bounds. On failure *out is left untouched.
 */
enum touch_core_status
touch_core_transform_contact(const struct touch_core_board_facts *facts,
                             const struct touch_core_transform *transform,
                             const struct touch_core_contact *in,
                             struct touch_core_contact *out);

/*
 * Map a frame key value through a keymap (up to 3 keys; goodix_ts_core.h:62,
 * goodix_ts_core.c:1449-1453; mainline goodix.c:440-456). When have_key is
 * false every key is released; when true key_value bit i presses keymap i and
 * bits outside keymap count are rejected.
 */
enum touch_core_status
touch_core_map_keys(const struct touch_core_frame *frame,
                    const struct touch_core_keymap *keymap,
                    struct touch_core_key_state *out);

#ifdef __cplusplus
}
#endif

#endif /* RAPHAEL_TOUCH_CORE_H */
