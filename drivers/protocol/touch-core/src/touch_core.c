/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable Goodix GT9886 touch protocol core.
 *
 * Sources and pending evidence are documented in include/touch_core.h and
 * README.md. This translation unit intentionally uses no I2C, MMIO, locks,
 * IOKit, allocation or libc calls.
 */
#include "touch_core.h"
#include "touch_core_facts.h"

__attribute__((used)) const char raphael_touch_core_marker[] =
    "raphael-ios18-touch-core-module";

static uint16_t read_le16(const uint8_t *data)
{
    return (uint16_t)((uint16_t)data[0] | ((uint16_t)data[1] << 8));
}

static uint32_t read_le32(const uint8_t *data)
{
    return (uint32_t)data[0] | ((uint32_t)data[1] << 8) |
           ((uint32_t)data[2] << 16) | ((uint32_t)data[3] << 24);
}

static void copy_bytes(uint8_t *destination, const uint8_t *source,
                       size_t count)
{
    size_t index;

    for (index = 0u; index < count; index++) {
        destination[index] = source[index];
    }
}

static uint8_t checksum_u8(const uint8_t *data, size_t count)
{
    uint8_t checksum = 0u;
    size_t index;

    for (index = 0u; index < count; index++) {
        checksum = (uint8_t)(checksum + data[index]);
    }
    return checksum;
}

static bool bytes_equal(const uint8_t *left, const char *right, size_t count)
{
    size_t index;

    for (index = 0u; index < count; index++) {
        if (left[index] != (uint8_t)right[index]) {
            return false;
        }
    }
    return true;
}

static void copy_cfg_bin(struct touch_core_cfg_bin *destination,
                         const struct touch_core_cfg_bin *source)
{
    size_t index;
    size_t field;

    destination->pkg_count = source->pkg_count;
    for (index = 0u; index < 4u; index++) {
        destination->version[index] = source->version[index];
    }
    for (index = 0u; index < TOUCH_CORE_CFG_PKG_MAX; index++) {
        destination->pkgs[index].offset = source->pkgs[index].offset;
        destination->pkgs[index].length = source->pkgs[index].length;
        destination->pkgs[index].cfg = source->pkgs[index].cfg;
        destination->pkgs[index].cfg_len = source->pkgs[index].cfg_len;
        destination->pkgs[index].cfg_type = source->pkgs[index].cfg_type;
        destination->pkgs[index].sensor_id = source->pkgs[index].sensor_id;
        for (field = 0u; field < sizeof(source->pkgs[index].ic_type); field++) {
            destination->pkgs[index].ic_type[field] =
                source->pkgs[index].ic_type[field];
        }
        destination->pkgs[index].version_base =
            source->pkgs[index].version_base;
        destination->pkgs[index].version_len = source->pkgs[index].version_len;
        destination->pkgs[index].pid_addr = source->pkgs[index].pid_addr;
        destination->pkgs[index].pid_len = source->pkgs[index].pid_len;
        destination->pkgs[index].vid_addr = source->pkgs[index].vid_addr;
        destination->pkgs[index].vid_len = source->pkgs[index].vid_len;
        destination->pkgs[index].sensor_id_addr =
            source->pkgs[index].sensor_id_addr;
        destination->pkgs[index].sensor_id_mask =
            source->pkgs[index].sensor_id_mask;
        destination->pkgs[index].cfg_addr = source->pkgs[index].cfg_addr;
        destination->pkgs[index].command_addr = source->pkgs[index].command_addr;
        destination->pkgs[index].coord_addr = source->pkgs[index].coord_addr;
        destination->pkgs[index].esd_addr = source->pkgs[index].esd_addr;
    }
}

static void clear_cfg_pkg(struct touch_core_cfg_pkg *pkg)
{
    size_t index;

    pkg->offset = 0u;
    pkg->length = 0u;
    pkg->cfg = NULL;
    pkg->cfg_len = 0u;
    pkg->cfg_type = 0u;
    pkg->sensor_id = 0u;
    for (index = 0u; index < sizeof(pkg->ic_type); index++) {
        pkg->ic_type[index] = '\0';
    }
    pkg->version_base = 0u;
    pkg->version_len = 0u;
    pkg->pid_addr = 0u;
    pkg->pid_len = 0u;
    pkg->vid_addr = 0u;
    pkg->vid_len = 0u;
    pkg->sensor_id_addr = 0u;
    pkg->sensor_id_mask = 0u;
    pkg->cfg_addr = 0u;
    pkg->command_addr = 0u;
    pkg->coord_addr = 0u;
    pkg->esd_addr = 0u;
}

enum touch_core_status
touch_core_get_board_facts(struct touch_core_board_facts *out)
{
    if (out == NULL) {
        return TOUCH_CORE_ERR_INVALID_ARGUMENT;
    }
    out->i2c_addr = TOUCH_CORE_FACT_I2C_ADDR;
    out->i2c_clock_hz = TOUCH_CORE_FACT_I2C_CLOCK_HZ;
    out->i2c_irq_gic_spi = TOUCH_CORE_FACT_I2C_IRQ_GIC_SPI;
    out->i2c_max_transfer = TOUCH_CORE_FACT_I2C_MAX_TRANSFER;
    out->register_addr_bytes = TOUCH_CORE_FACT_REGISTER_ADDR_BYTES;
    out->reset_gpio = TOUCH_CORE_FACT_RESET_GPIO;
    out->irq_gpio = TOUCH_CORE_FACT_IRQ_GPIO;
    out->vdd_gpio = TOUCH_CORE_FACT_VDD_GPIO;
    out->avdd_gpio = TOUCH_CORE_FACT_AVDD_GPIO;
    out->irq_flags = TOUCH_CORE_FACT_IRQ_FLAGS;
    out->vtouch_load = TOUCH_CORE_FACT_VTOUCH_LOAD;
    out->panel_max_id = TOUCH_CORE_FACT_PANEL_MAX_ID;
    out->panel_max_x = TOUCH_CORE_FACT_PANEL_MAX_X;
    out->panel_max_y = TOUCH_CORE_FACT_PANEL_MAX_Y;
    out->panel_max_w = TOUCH_CORE_FACT_PANEL_MAX_W;
    out->panel_max_p = TOUCH_CORE_FACT_PANEL_MAX_P;
    out->panel_max_fod = TOUCH_CORE_FACT_PANEL_MAX_FOD;
    out->power_on_delay_us = TOUCH_CORE_FACT_POWER_ON_DELAY_US;
    out->power_off_delay_us = TOUCH_CORE_FACT_POWER_OFF_DELAY_US;
    out->reset_assert_us = TOUCH_CORE_FACT_RESET_ASSERT_US;
    out->reset_release_ms = TOUCH_CORE_FACT_RESET_RELEASE_MS;
    out->reset_assert_level = TOUCH_CORE_FACT_RESET_ASSERT_LEVEL;
    out->reset_release_level = TOUCH_CORE_FACT_RESET_RELEASE_LEVEL;
    out->irq_gpio_init_level = TOUCH_CORE_FACT_IRQ_GPIO_INIT_LEVEL;
    out->pinctrl_active_drive_strength =
        TOUCH_CORE_FACT_PINCTRL_ACTIVE_DRIVE_STRENGTH;
    out->pinctrl_suspend_int_drive_strength =
        TOUCH_CORE_FACT_PINCTRL_SUSPEND_INT_DRIVE_STRENGTH;
    out->pinctrl_suspend_reset_drive_strength =
        TOUCH_CORE_FACT_PINCTRL_SUSPEND_RESET_DRIVE_STRENGTH;
    return TOUCH_CORE_OK;
}

enum touch_core_status
touch_core_validate_board_facts(const struct touch_core_board_facts *facts)
{
    if (facts == NULL) {
        return TOUCH_CORE_ERR_INVALID_ARGUMENT;
    }
    if (facts->i2c_addr > 0x7Fu) {
        return TOUCH_CORE_ERR_INVALID_ARGUMENT;
    }
    if (facts->i2c_clock_hz != 100000u && facts->i2c_clock_hz != 400000u &&
        facts->i2c_clock_hz != 1000000u) {
        return TOUCH_CORE_ERR_INVALID_ARGUMENT;
    }
    if (facts->register_addr_bytes != 2u || facts->i2c_max_transfer == 0u) {
        return TOUCH_CORE_ERR_INVALID_ARGUMENT;
    }
    if (facts->irq_flags == 0u) {
        return TOUCH_CORE_ERR_INVALID_ARGUMENT;
    }
    if (facts->panel_max_id == 0u ||
        facts->panel_max_id > TOUCH_CORE_MAX_CONTACTS ||
        facts->panel_max_x == 0u || facts->panel_max_y == 0u ||
        facts->panel_max_w == 0u || facts->panel_max_w > 0xFFu ||
        facts->panel_max_p == 0u || facts->panel_max_p > 0xFFu ||
        facts->panel_max_fod == 0u || facts->panel_max_fod > 0xFFu) {
        return TOUCH_CORE_ERR_CONTACT_BOUNDS;
    }
    if (facts->power_on_delay_us == 0u ||
        facts->power_on_delay_us > 1000000u ||
        facts->power_off_delay_us == 0u ||
        facts->power_off_delay_us > 1000000u ||
        facts->reset_assert_us == 0u || facts->reset_release_ms == 0u) {
        return TOUCH_CORE_ERR_INVALID_ARGUMENT;
    }
    if (facts->reset_assert_level > 1u || facts->reset_release_level > 1u ||
        facts->reset_assert_level == facts->reset_release_level ||
        facts->irq_gpio_init_level > 1u) {
        return TOUCH_CORE_ERR_INVALID_ARGUMENT;
    }
    if (facts->pinctrl_active_drive_strength == 0u ||
        facts->pinctrl_suspend_int_drive_strength == 0u ||
        facts->pinctrl_suspend_reset_drive_strength == 0u) {
        return TOUCH_CORE_ERR_INVALID_ARGUMENT;
    }
    if (facts->reset_gpio == facts->irq_gpio ||
        facts->reset_gpio == facts->vdd_gpio ||
        facts->reset_gpio == facts->avdd_gpio ||
        facts->irq_gpio == facts->vdd_gpio ||
        facts->irq_gpio == facts->avdd_gpio ||
        facts->vdd_gpio == facts->avdd_gpio) {
        return TOUCH_CORE_ERR_INVALID_ARGUMENT;
    }
    return TOUCH_CORE_OK;
}

enum touch_core_status
touch_core_validate_config(const uint8_t *cfg, size_t len,
                           uint8_t *out_bag_count)
{
    size_t bag_start;
    size_t bag_end;
    size_t index;
    uint8_t bag_num;
    uint8_t bag;
    uint8_t checksum;

    if (cfg == NULL || out_bag_count == NULL) {
        return TOUCH_CORE_ERR_INVALID_ARGUMENT;
    }
    if (len != TOUCH_CORE_GT9886_CFG_LEN) {
        return TOUCH_CORE_ERR_CONFIG_LENGTH;
    }
    if (checksum_u8(cfg, TOUCH_CORE_CFG_HEAD_LEN) != 0u) {
        return TOUCH_CORE_ERR_CONFIG_CHECKSUM;
    }
    bag_num = cfg[TOUCH_CORE_CFG_BAG_NUM_INDEX];
    bag_start = TOUCH_CORE_CFG_BAG_START_INDEX;
    for (bag = 0u; bag < bag_num; bag++) {
        if (bag_start + 1u >= len) {
            return TOUCH_CORE_ERR_CONFIG_BAG;
        }
        bag_end = bag_start + (size_t)cfg[bag_start + 1u] + 3u;
        if (bag_end > len) {
            return TOUCH_CORE_ERR_CONFIG_BAG;
        }
        checksum = 0u;
        for (index = bag_start; index < bag_end; index++) {
            checksum = (uint8_t)(checksum + cfg[index]);
        }
        if (checksum != 0u) {
            return TOUCH_CORE_ERR_CONFIG_CHECKSUM;
        }
        bag_start = bag_end;
    }
    if (bag_start != len) {
        return TOUCH_CORE_ERR_CONFIG_BAG;
    }
    *out_bag_count = bag_num;
    return TOUCH_CORE_OK;
}

static enum touch_core_status
parse_cfg_package(const uint8_t *bin, const uint8_t *cfg,
                  uint16_t offset, uint16_t length,
                  struct touch_core_cfg_pkg *pkg)
{
    const uint8_t *reg_info;
    uint8_t bags;

    clear_cfg_pkg(pkg);
    if (length < TOUCH_CORE_CFG_PKG_HEAD_LEN) {
        return TOUCH_CORE_ERR_CFG_BIN_PACKAGE;
    }
    if (read_le32(&bin[offset]) != (uint32_t)length) {
        return TOUCH_CORE_ERR_CFG_BIN_PACKAGE;
    }
    pkg->cfg_type = bin[offset + 19u];
    if (pkg->cfg_type != TOUCH_CORE_CFG_TYPE_NORMAL &&
        pkg->cfg_type != TOUCH_CORE_CFG_TYPE_HIGH_SENSE) {
        return TOUCH_CORE_ERR_CFG_BIN_PACKAGE;
    }
    pkg->sensor_id = bin[offset + 20u];
    if (pkg->sensor_id > TOUCH_CORE_MAX_SENSOR_ID) {
        return TOUCH_CORE_ERR_CFG_BIN_PACKAGE;
    }
    if (!bytes_equal(&bin[offset + 4u], "normandy", 8u)) {
        return TOUCH_CORE_ERR_CFG_BIN_PACKAGE;
    }
    copy_bytes((uint8_t *)pkg->ic_type, &bin[offset + 4u], 15u);
    pkg->offset = offset;
    pkg->length = length;
    pkg->cfg = cfg;
    pkg->cfg_len = (uint16_t)(length - TOUCH_CORE_CFG_PKG_HEAD_LEN);
    {
        enum touch_core_status status = touch_core_validate_config(
            cfg, pkg->cfg_len, &bags);
        if (status != TOUCH_CORE_OK) {
            return status;
        }
    }

    reg_info = &bin[offset + TOUCH_CORE_CFG_PKG_CONST_INFO_LEN];
    pkg->version_base = read_le16(&reg_info[4u * 1u]);
    pkg->version_len = reg_info[4u * 1u + 2u];
    pkg->pid_addr = read_le16(&reg_info[4u * 2u]);
    pkg->pid_len = reg_info[4u * 2u + 2u];
    pkg->vid_addr = read_le16(&reg_info[4u * 3u]);
    pkg->vid_len = reg_info[4u * 3u + 2u];
    pkg->sensor_id_addr = read_le16(&reg_info[4u * 4u]);
    pkg->sensor_id_mask = reg_info[4u * 4u + 2u];
    pkg->cfg_addr = read_le16(&reg_info[4u * 7u]);
    pkg->esd_addr = read_le16(&reg_info[4u * 8u]);
    pkg->command_addr = read_le16(&reg_info[4u * 9u]);
    pkg->coord_addr = read_le16(&reg_info[4u * 10u]);

    if (pkg->version_base == 0u || pkg->version_len == 0u ||
        pkg->version_len > TOUCH_CORE_VERSION_MAX_LEN ||
        pkg->pid_addr == 0u || pkg->pid_len == 0u ||
        pkg->pid_len > TOUCH_CORE_PID_MAX_LEN ||
        pkg->vid_addr == 0u || pkg->vid_len == 0u ||
        pkg->vid_len > TOUCH_CORE_VID_MAX_LEN ||
        pkg->sensor_id_addr == 0u || pkg->cfg_addr == 0u ||
        pkg->command_addr == 0u || pkg->coord_addr == 0u) {
        return TOUCH_CORE_ERR_CFG_BIN_PACKAGE;
    }
    return TOUCH_CORE_OK;
}

enum touch_core_status
touch_core_parse_cfg_bin(const uint8_t *bin, size_t len,
                         struct touch_core_cfg_bin *out)
{
    struct touch_core_cfg_bin parsed;
    uint16_t offsets[TOUCH_CORE_CFG_PKG_MAX];
    uint32_t declared_len;
    uint16_t offset;
    uint16_t end;
    uint8_t pkg_num;
    uint8_t pkg;
    uint8_t index;
    bool has_normal = false;
    enum touch_core_status status;

    if (bin == NULL || out == NULL) {
        return TOUCH_CORE_ERR_INVALID_ARGUMENT;
    }
    if (len < TOUCH_CORE_CFG_BIN_HEAD_LEN) {
        return TOUCH_CORE_ERR_CFG_BIN_LENGTH;
    }
    declared_len = read_le32(&bin[0]);
    if (declared_len != (uint32_t)len) {
        return TOUCH_CORE_ERR_CFG_BIN_LENGTH;
    }
    if (checksum_u8(&bin[TOUCH_CORE_CFG_BIN_VERSION_START_INDEX],
                    len - TOUCH_CORE_CFG_BIN_VERSION_START_INDEX) != bin[4]) {
        return TOUCH_CORE_ERR_CFG_BIN_CHECKSUM;
    }
    pkg_num = bin[9];
    if (pkg_num == 0u || pkg_num > TOUCH_CORE_CFG_PKG_MAX ||
        TOUCH_CORE_CFG_BIN_HEAD_LEN +
                (size_t)pkg_num * TOUCH_CORE_CFG_BIN_OFFSET_LEN >
            len) {
        return TOUCH_CORE_ERR_CFG_BIN_PACKAGE;
    }
    for (index = 0u; index < pkg_num; index++) {
        offsets[index] = read_le16(
            &bin[TOUCH_CORE_CFG_BIN_HEAD_LEN +
                 (size_t)index * TOUCH_CORE_CFG_BIN_OFFSET_LEN]);
        if (offsets[index] <
            TOUCH_CORE_CFG_BIN_HEAD_LEN +
                (size_t)pkg_num * TOUCH_CORE_CFG_BIN_OFFSET_LEN) {
            return TOUCH_CORE_ERR_CFG_BIN_PACKAGE;
        }
    }

    parsed.pkg_count = pkg_num;
    copy_bytes(parsed.version, &bin[TOUCH_CORE_CFG_BIN_VERSION_START_INDEX],
               4u);
    for (index = 0u; index < TOUCH_CORE_CFG_PKG_MAX; index++) {
        clear_cfg_pkg(&parsed.pkgs[index]);
    }
    for (pkg = 0u; pkg < pkg_num; pkg++) {
        offset = offsets[pkg];
        if ((size_t)pkg + 1u < pkg_num) {
            if (offsets[pkg + 1u] <= offset || offsets[pkg + 1u] > len) {
                return TOUCH_CORE_ERR_CFG_BIN_PACKAGE;
            }
            end = offsets[pkg + 1u];
        } else {
            if (offset >= len) {
                return TOUCH_CORE_ERR_CFG_BIN_PACKAGE;
            }
            end = (uint16_t)len;
        }
        status = parse_cfg_package(bin, &bin[offset +
                                           TOUCH_CORE_CFG_PKG_HEAD_LEN],
                                   offset, (uint16_t)(end - offset),
                                   &parsed.pkgs[pkg]);
        if (status != TOUCH_CORE_OK) {
            return status;
        }
        if (parsed.pkgs[pkg].cfg_type == TOUCH_CORE_CFG_TYPE_NORMAL) {
            has_normal = true;
        }
    }
    if (!has_normal) {
        return TOUCH_CORE_ERR_CFG_BIN_PACKAGE;
    }
    copy_cfg_bin(out, &parsed);
    return TOUCH_CORE_OK;
}

enum touch_core_status
touch_core_parse_version(const uint8_t *block, size_t len,
                         const struct touch_core_version_layout *layout,
                         struct touch_core_version *out)
{
    struct touch_core_version parsed;
    uint8_t raw_sensor;
    size_t index;

    if (block == NULL || layout == NULL || out == NULL) {
        return TOUCH_CORE_ERR_INVALID_ARGUMENT;
    }
    if (layout->block_len == 0u ||
        layout->block_len > TOUCH_CORE_VERSION_MAX_LEN ||
        len != layout->block_len) {
        return TOUCH_CORE_ERR_VERSION_LAYOUT;
    }
    if (layout->pid_len == 0u || layout->pid_len > TOUCH_CORE_PID_MAX_LEN ||
        layout->vid_len == 0u || layout->vid_len > TOUCH_CORE_VID_MAX_LEN ||
        (size_t)layout->pid_offset + layout->pid_len > len ||
        (size_t)layout->vid_offset + layout->vid_len > len ||
        (size_t)layout->sensor_id_offset >= len) {
        return TOUCH_CORE_ERR_VERSION_LAYOUT;
    }
    if (checksum_u8(block, len) != 0u) {
        return TOUCH_CORE_ERR_VERSION_CHECKSUM;
    }

    for (index = 0u; index < TOUCH_CORE_PID_MAX_LEN; index++) {
        parsed.pid[index] = 0u;
    }
    for (index = 0u; index < TOUCH_CORE_VID_MAX_LEN; index++) {
        parsed.vid[index] = 0u;
    }
    parsed.pid_len = layout->pid_len;
    parsed.vid_len = layout->vid_len;
    copy_bytes(parsed.pid, &block[layout->pid_offset], layout->pid_len);
    copy_bytes(parsed.vid, &block[layout->vid_offset], layout->vid_len);
    raw_sensor = block[layout->sensor_id_offset];
    if (layout->sensor_id_mask != 0u) {
        parsed.sensor_id = (uint8_t)(raw_sensor & layout->sensor_id_mask);
    } else {
        parsed.sensor_id = raw_sensor;
    }
    if (parsed.sensor_id > TOUCH_CORE_MAX_SENSOR_ID) {
        return TOUCH_CORE_ERR_VERSION_LAYOUT;
    }
    *out = parsed;
    return TOUCH_CORE_OK;
}

enum touch_core_status
touch_core_parse_frame(const uint8_t *buf, size_t len,
                       const struct touch_core_board_facts *facts,
                       struct touch_core_frame *out)
{
    struct touch_core_frame parsed;
    size_t expected_len;
    size_t base;
    size_t index;
    uint8_t touch_state;
    uint8_t count;
    uint8_t raw_id;
    uint8_t contact_id;
    size_t previous;
    enum touch_core_status facts_status;

    if (buf == NULL || facts == NULL || out == NULL) {
        return TOUCH_CORE_ERR_INVALID_ARGUMENT;
    }
    facts_status = touch_core_validate_board_facts(facts);
    if (facts_status != TOUCH_CORE_OK) {
        return facts_status;
    }
    if (len < TOUCH_CORE_FRAME_HEADER_SIZE + TOUCH_CORE_FRAME_TRAILER_SIZE) {
        return TOUCH_CORE_ERR_FRAME_LENGTH;
    }
    if ((buf[0] & TOUCH_CORE_EVENT_TOUCH) == 0u) {
        return TOUCH_CORE_ERR_EVENT_TYPE;
    }
    touch_state = buf[1];
    count = (uint8_t)(touch_state & TOUCH_CORE_STATE_COUNT_MASK);
    if (count > facts->panel_max_id || count > TOUCH_CORE_MAX_CONTACTS) {
        return TOUCH_CORE_ERR_TOUCH_COUNT;
    }
    expected_len = (size_t)TOUCH_CORE_FRAME_HEADER_SIZE +
                   (size_t)count * TOUCH_CORE_CONTACT_SIZE +
                   TOUCH_CORE_FRAME_TRAILER_SIZE;
    if (len != expected_len) {
        return TOUCH_CORE_ERR_FRAME_LENGTH;
    }
    if (checksum_u8(buf, len) != 0u) {
        return TOUCH_CORE_ERR_CHECKSUM;
    }

    parsed.event_flags = buf[0];
    parsed.touch_count = count;
    parsed.have_key = (touch_state & TOUCH_CORE_STATE_HAVE_KEY) != 0u;
    parsed.key_value =
        buf[TOUCH_CORE_FRAME_HEADER_SIZE +
            (size_t)count * TOUCH_CORE_CONTACT_SIZE];
    for (index = 0u; index < TOUCH_CORE_MAX_CONTACTS; index++) {
        parsed.contacts[index].id = 0u;
        parsed.contacts[index].x = 0u;
        parsed.contacts[index].y = 0u;
        parsed.contacts[index].w = 0u;
        parsed.contacts[index].overlap = 0u;
        parsed.contacts[index].area = 0u;
    }
    for (index = 0u; index < count; index++) {
        base = TOUCH_CORE_FRAME_HEADER_SIZE + index * TOUCH_CORE_CONTACT_SIZE;
        raw_id = buf[base];
        if ((raw_id & 0xF0u) != 0u) {
            return TOUCH_CORE_ERR_CONTACT_STATE;
        }
        contact_id = raw_id;
        if (contact_id >= facts->panel_max_id) {
            return TOUCH_CORE_ERR_CONTACT_STATE;
        }
        for (previous = 0u; previous < index; previous++) {
            if (parsed.contacts[previous].id == contact_id) {
                return TOUCH_CORE_ERR_CONTACT_STATE;
            }
        }
        parsed.contacts[index].id = contact_id;
        parsed.contacts[index].x = read_le16(&buf[base + 1u]);
        parsed.contacts[index].y = read_le16(&buf[base + 3u]);
        parsed.contacts[index].w = buf[base + 5u];
        parsed.contacts[index].overlap = buf[base + 6u];
        parsed.contacts[index].area = buf[base + 7u];
        if (parsed.contacts[index].x > facts->panel_max_x ||
            parsed.contacts[index].y > facts->panel_max_y ||
            parsed.contacts[index].w > facts->panel_max_w ||
            parsed.contacts[index].overlap > facts->panel_max_fod ||
            parsed.contacts[index].area > facts->panel_max_p) {
            return TOUCH_CORE_ERR_CONTACT_BOUNDS;
        }
    }
    *out = parsed;
    return TOUCH_CORE_OK;
}

enum touch_core_status
touch_core_transform_contact(const struct touch_core_board_facts *facts,
                             const struct touch_core_transform *transform,
                             const struct touch_core_contact *in,
                             struct touch_core_contact *out)
{
    struct touch_core_contact parsed;
    uint32_t x;
    uint32_t y;
    uint32_t max_x;
    uint32_t max_y;

    if (facts == NULL || transform == NULL || in == NULL || out == NULL) {
        return TOUCH_CORE_ERR_INVALID_ARGUMENT;
    }
    if (in->x > facts->panel_max_x || in->y > facts->panel_max_y ||
        in->w > facts->panel_max_w || in->overlap > facts->panel_max_fod ||
        in->area > facts->panel_max_p) {
        return TOUCH_CORE_ERR_CONTACT_BOUNDS;
    }
    x = in->x;
    y = in->y;
    max_x = facts->panel_max_x;
    max_y = facts->panel_max_y;
    if (transform->swap_axis) {
        uint32_t temp = x;
        x = y;
        y = temp;
        temp = max_x;
        max_x = max_y;
        max_y = temp;
    }
    if (transform->invert_x) {
        if (x > max_x) {
            return TOUCH_CORE_ERR_CONTACT_BOUNDS;
        }
        x = max_x - x;
    }
    if (transform->invert_y) {
        if (y > max_y) {
            return TOUCH_CORE_ERR_CONTACT_BOUNDS;
        }
        y = max_y - y;
    }
    parsed = *in;
    parsed.x = (uint16_t)x;
    parsed.y = (uint16_t)y;
    *out = parsed;
    return TOUCH_CORE_OK;
}

enum touch_core_status
touch_core_map_keys(const struct touch_core_frame *frame,
                    const struct touch_core_keymap *keymap,
                    struct touch_core_key_state *out)
{
    struct touch_core_key_state parsed;
    uint8_t valid_mask;
    uint8_t index;

    if (frame == NULL || keymap == NULL || out == NULL) {
        return TOUCH_CORE_ERR_INVALID_ARGUMENT;
    }
    if (keymap->count > TOUCH_CORE_MAX_KEYS) {
        return TOUCH_CORE_ERR_KEY_MAP;
    }
    parsed.pressed_mask = 0u;
    parsed.pressed_count = 0u;
    for (index = 0u; index < TOUCH_CORE_MAX_KEYS; index++) {
        parsed.codes[index] = 0u;
    }
    if (!frame->have_key) {
        *out = parsed;
        return TOUCH_CORE_OK;
    }
    valid_mask = (uint8_t)((1u << keymap->count) - 1u);
    if ((frame->key_value & (uint8_t)~valid_mask) != 0u) {
        return TOUCH_CORE_ERR_KEY_MAP;
    }
    for (index = 0u; index < keymap->count; index++) {
        if ((frame->key_value & (uint8_t)(1u << index)) != 0u) {
            parsed.pressed_mask |= (uint32_t)1u << index;
            parsed.codes[parsed.pressed_count] = keymap->codes[index];
            parsed.pressed_count++;
        }
    }
    *out = parsed;
    return TOUCH_CORE_OK;
}
