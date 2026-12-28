/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * M1 bring-up host integration harness (T-M1-22).
 *
 * Links the real portable SM8150/raphael cores:
 *   protocol/power-policy, soc/sm8150/clock-rpmh, soc/sm8150/platform,
 *   soc/sm8150/cpu, soc/sm8150/ufs, soc/sm8150/usb
 * against one shared synthetic backend set (cmd-db/RPMh/GCC MMIO/DWC3 MMIO,
 * SPMI/PMIC registers, PSCI calls, UFS controller/read/mount, USB reset/PHY)
 * and runs the M1 initialization order:
 *
 *   clock-rpmh init -> platform init (PON/RTC) -> CPU init/version/prepare
 *   CPUSS clocks -> UFS init/prepare clocks/read root/mount read-only ->
 *   USB init/prepare clocks/ECM init/log frame build.
 *
 * Each check names the defect it catches:
 *   - operations accepted before initialization or after failed init/rollback;
 *   - wrong cross-module call order or wrong board-derived parameters
 *     (GCC/RPMh clock write sequence, SPMI PON/RTC addresses, UFS controller/
 *     root geometry, USB clock/PHY/DWC3 programming, log UDP addresses/port);
 *   - backend failure swallowing (MMIO/RPMh/SPMI/PSCI/controller/mount/PHY/
 *     clock/reset/delay) or continuing after the first failure;
 *   - read-only root violations (write path reaching storage, mount not
 *     read-only) or USB log/ECM frame boundary/checksum/output-preservation
 *     defects;
 *   - RPMh CXO vote release/rollback or platform<->CPU trigger adapter
 *     regressions in integrated context.
 *
 * This is a host-only synthetic test: no real MMIO/interrupt/firmware/XNU or
 * device access is performed.
 */
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "power_policy.h"
#include "sm8150_clock_rpmh.h"
#include "sm8150_cpu.h"
#include "sm8150_platform.h"
#include "sm8150_ufs.h"
#include "sm8150_usb.h"

#define M1_MAX_EVENTS 4096u
#define M1_SPMI_REG_COUNT 0x10000u
#define M1_CMD_DB_CAPACITY 256u
#define M1_TEST_CXO_ADDR 0x00031234u
#define M1_TEST_EVENT_DMA 0x0000000012345000ull
#define M1_TEST_PON_REV 2u
#define M1_TEST_RTC_SECONDS 0x6789abcdu
#define M1_TEST_PSCI_VERSION 0x00010000u
#define M1_TEST_ENTRY_POINT 0x80080000ull
#define M1_TEST_CONTEXT_ID 0x42ull

/* Board-derived facts checked against boards/raphael/board.toml by
 * tests/test_m1_bringup.py. */
#define M1_EXPECT_CLOCK_GCC_BASE 0x100000u
#define M1_EXPECT_RPMH_CMD_DB_BASE 0x85f20000u
#define M1_EXPECT_RPMH_CMD_DB_SIZE 0x20000u
#define M1_EXPECT_RPMH_CXO_HZ 19200000u
#define M1_EXPECT_PON_REV2_ADDR 0x801u
#define M1_EXPECT_RTC_CTRL_ADDR 0x6046u
#define M1_EXPECT_RTC_READ_ADDR 0x6048u
#define M1_EXPECT_PON_SPARE_ADDR 0x88fu
#define M1_EXPECT_PON_RESET_CTL_ADDR 0x85au
#define M1_EXPECT_PON_RESET_CTL2_ADDR 0x85bu
#define M1_EXPECT_UFS_CONTROLLER_BASE 0x1d84000u
#define M1_EXPECT_UFS_CONTROLLER_SIZE 0x2500u
#define M1_EXPECT_UFS_PHY_BASE 0x1d87000u
#define M1_EXPECT_UFS_PHY_SIZE 0x1000u
#define M1_EXPECT_UFS_ROOT_LBA_START 507904ull
#define M1_EXPECT_UFS_ROOT_LBA_END 123365370ull
#define M1_EXPECT_UFS_ROOT_SIZE_BYTES 0x752A7FB000ull
#define M1_EXPECT_UFS_SECTOR_SIZE 4096u
#define M1_EXPECT_CPU_CORE_COUNT 8u
#define M1_EXPECT_CPU_CAPACITY_LOW 488u
#define M1_EXPECT_CPU_CAPACITY_HIGH 1024u
#define M1_EXPECT_CPU_FREQ_DOMAINS 3u
#define M1_EXPECT_USB_DWC3_BASE 0x0a600000u
#define M1_EXPECT_USB_DWC3_SIZE 0xcd00u
#define M1_EXPECT_USB_HS_PHY_BASE 0x088e2000u
#define M1_EXPECT_USB_HS_PHY_SIZE 0x400u
#define M1_EXPECT_USB_HOST_IPV4 0xc0a80701u
#define M1_EXPECT_USB_DEVICE_IPV4 0xc0a80702u
#define M1_EXPECT_USB_LOG_PORT 5140u
#define M1_EXPECT_USB_LOG_MAX_PAYLOAD 1472u
#define M1_EXPECT_USB_LOG_MAX_FRAME 1514u

/* Synthetic locally administered MACs (never real device addresses). */
static const uint8_t m1_device_mac[6] = {0x02u, 0x00u, 0x00u, 0x00u, 0x00u, 0x02u};
static const uint8_t m1_host_mac[6] = {0x02u, 0x00u, 0x00u, 0x00u, 0x00u, 0x01u};

enum m1_event_kind {
    M1_EV_MMIO_READ,
    M1_EV_MMIO_WRITE,
    M1_EV_DELAY,
    M1_EV_RPMH_SEND,
    M1_EV_SPMI_READ,
    M1_EV_SPMI_WRITE,
    M1_EV_PLATFORM_DELAY,
    M1_EV_PLATFORM_TRIGGER,
    M1_EV_PSCI_CALL,
    M1_EV_UFS_CONTROLLER,
    M1_EV_UFS_READ,
    M1_EV_UFS_MOUNT,
    M1_EV_USB_RESET,
    M1_EV_USB_PHY,
};

enum m1_event_domain {
    M1_DOMAIN_NONE = 0,
    M1_DOMAIN_CLOCK,
    M1_DOMAIN_PLATFORM,
    M1_DOMAIN_CPU,
    M1_DOMAIN_UFS,
    M1_DOMAIN_USB,
};

struct m1_event {
    enum m1_event_kind kind;
    enum m1_event_domain domain;
    bool failed;
    uint32_t addr;
    uint32_t value;
    uint32_t aux;
    uint32_t len;
    uint64_t a0;
    uint64_t a1;
    uint64_t a2;
    uint64_t a3;
    uint64_t result;
    uint8_t data[8];
    char text[48];
    char text2[48];
    char text3[48];
};

struct m1_env {
    uint32_t gcc[SM8150_CLOCK_GCC_SIZE / 4u];
    uint32_t dwc3[SM8150_USB_DWC3_SIZE / 4u];
    uint8_t spmi[M1_SPMI_REG_COUNT];
    uint8_t cmd_db[M1_CMD_DB_CAPACITY];
    size_t cmd_db_size;

    struct m1_event events[M1_MAX_EVENTS];
    size_t event_count;
    bool log_overflow;

    uint32_t clock_fail_read_addr;
    uint32_t clock_fail_write_addr;
    bool clock_fail_delay;
    size_t clock_delay_count;
    size_t rpmh_calls;
    size_t rpmh_fail_at_call;
    bool rpmh_fail_all;

    bool spmi_fail_read_enabled;
    uint16_t spmi_fail_read_addr;
    uint32_t spmi_fail_read_allow;
    uint32_t spmi_fail_read_hits;
    bool spmi_fail_write_enabled;
    uint16_t spmi_fail_write_addr;
    uint32_t spmi_fail_write_allow;
    uint32_t spmi_fail_write_hits;
    bool platform_fail_delay;

    uint64_t psci_version_result;
    uint64_t psci_affinity_result;
    uint64_t psci_system_off_result;
    uint64_t psci_system_reset_result;
    bool cpu_on_fail_enabled;
    uint64_t cpu_on_fail_mpidr;
    uint64_t cpu_on_fail_result;
    size_t psci_calls;
    size_t psci_fail_at_call;

    size_t ufs_controller_calls;
    size_t ufs_read_calls;
    size_t ufs_mount_calls;
    bool ufs_fail_controller;
    bool ufs_fail_read;
    bool ufs_fail_mount;

    uint32_t usb_fail_read_addr;
    uint32_t usb_fail_write_addr;
    size_t usb_delay_calls;
    size_t usb_fail_delay_at;
    size_t usb_reset_calls;
    bool usb_fail_reset;
    size_t usb_phy_calls;
    bool usb_fail_phy;
    bool usb_soft_reset_stuck;
    bool usb_ep_cmd_stuck;
    uint32_t usb_ep_cmd_status;
    uint64_t usb_event_dma;
};

struct m1_write_expect {
    uint32_t offset;
    uint32_t value;
};

/*
 * Expected GCC clock writes in M1 bring-up order. Offsets are relative to the
 * GCC base (board.toml [clock].gcc_base) and are verified against board.toml
 * by tests/test_m1_bringup.py.
 */

/* BEGIN EXPECTED CPUSS CLOCK WRITES */
static const struct m1_write_expect m1_expected_cpuss_clock_writes[] = {
    { 0x48190u, 0x1u },
    { 0x52004u, 0x400000u },
    { 0x48008u, 0x1u },
};
/* END EXPECTED CPUSS CLOCK WRITES */

/* BEGIN EXPECTED UFS CLOCK WRITES */
static const struct m1_write_expect m1_expected_ufs_clock_writes[] = {
    { 0x77010u, 0x1u },
    { 0x770c0u, 0x1u },
    { 0x77014u, 0x1u },
    { 0x77058u, 0x1u },
    { 0x77018u, 0x1u },
    { 0x7701cu, 0x1u },
    { 0x770acu, 0x1u },
    { 0x7705cu, 0x1u },
};
/* END EXPECTED UFS CLOCK WRITES */

/* BEGIN EXPECTED USB CLOCK WRITES */
static const struct m1_write_expect m1_expected_usb_clock_writes[] = {
    { 0xf038u, 0x1u },
    { 0xf034u, 0x1u },
    { 0xf020u, 0x105u },
    { 0xf01cu, 0x1u },
    { 0xf078u, 0x1u },
    { 0xf010u, 0x1u },
    { 0xf07cu, 0x1u },
    { 0xf014u, 0x1u },
    { 0xf018u, 0x1u },
    { 0x8c028u, 0x1u },
};
/* END EXPECTED USB CLOCK WRITES */

static struct m1_env m1_env_store;
static int failures;

static void check(int condition, const char *defect)
{
    if (!condition) {
        fprintf(stderr, "FAIL: %s\n", defect);
        failures++;
    }
}

static void m1_copy_text(char *dst, size_t capacity, const char *src)
{
    size_t index = 0u;

    if (capacity == 0u) {
        return;
    }
    if (src != NULL) {
        while (index + 1u < capacity && src[index] != '\0') {
            dst[index] = src[index];
            index++;
        }
    }
    dst[index] = '\0';
}

static void m1_put_le16(uint8_t *data, uint16_t value)
{
    data[0] = (uint8_t)(value & 0xffu);
    data[1] = (uint8_t)((value >> 8) & 0xffu);
}

static void m1_put_le32(uint8_t *data, uint32_t value)
{
    data[0] = (uint8_t)(value & 0xffu);
    data[1] = (uint8_t)((value >> 8) & 0xffu);
    data[2] = (uint8_t)((value >> 16) & 0xffu);
    data[3] = (uint8_t)((value >> 24) & 0xffu);
}

static uint16_t m1_get_le16(const uint8_t *data)
{
    return (uint16_t)((uint16_t)data[0] | ((uint16_t)data[1] << 8));
}

static uint32_t m1_get_le32(const uint8_t *data)
{
    return (uint32_t)data[0] | ((uint32_t)data[1] << 8) |
           ((uint32_t)data[2] << 16) | ((uint32_t)data[3] << 24);
}

static uint16_t m1_get_be16(const uint8_t *data)
{
    return (uint16_t)(((uint16_t)data[0] << 8) | (uint16_t)data[1]);
}

static uint32_t m1_get_be32(const uint8_t *data)
{
    return ((uint32_t)data[0] << 24) | ((uint32_t)data[1] << 16) |
           ((uint32_t)data[2] << 8) | (uint32_t)data[3];
}

static uint64_t m1_psci_error(int32_t code)
{
    return (uint64_t)(uint32_t)code;
}

static size_t m1_build_cmd_db(uint8_t *buf, size_t cap, const char *id,
                              uint32_t addr, const uint8_t *aux,
                              size_t aux_len)
{
    size_t id_len = strlen(id);
    size_t total;

    if (id_len > SM8150_RPMH_CMD_DB_ID_LEN) {
        return 0u;
    }
    total = SM8150_RPMH_CMD_DB_HEADER_SIZE +
            SM8150_RPMH_CMD_DB_ENTRY_HDR_SIZE + aux_len;
    if (total > cap) {
        return 0u;
    }
    memset(buf, 0, total);
    m1_put_le32(buf + 0u, 1u);
    buf[4] = SM8150_RPMH_CMD_DB_MAGIC_0;
    buf[5] = SM8150_RPMH_CMD_DB_MAGIC_1;
    buf[6] = SM8150_RPMH_CMD_DB_MAGIC_2;
    buf[7] = SM8150_RPMH_CMD_DB_MAGIC_3;
    m1_put_le16(buf + 8u + 0u, 3u);
    m1_put_le16(buf + 8u + 2u, 0u);
    m1_put_le16(buf + 8u + 4u, 24u);
    m1_put_le16(buf + 8u + 6u, 1u);
    memcpy(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE, id, id_len);
    m1_put_le32(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE + 16u, addr);
    m1_put_le16(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE + 20u,
                (uint16_t)aux_len);
    m1_put_le16(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE + 22u, 0u);
    if (aux_len != 0u) {
        memcpy(buf + SM8150_RPMH_CMD_DB_HEADER_SIZE +
                   SM8150_RPMH_CMD_DB_ENTRY_HDR_SIZE,
               aux, aux_len);
    }
    return total;
}

static struct m1_event *m1_event_new(struct m1_env *env,
                                     enum m1_event_kind kind,
                                     enum m1_event_domain domain)
{
    struct m1_event *ev;

    if (env->event_count >= M1_MAX_EVENTS) {
        env->log_overflow = true;
        return &env->events[M1_MAX_EVENTS - 1u];
    }
    ev = &env->events[env->event_count++];
    memset(ev, 0, sizeof(*ev));
    ev->kind = kind;
    ev->domain = domain;
    return ev;
}

static const struct m1_event *m1_find_event(
    const struct m1_env *env, size_t start, enum m1_event_kind kind,
    enum m1_event_domain domain, size_t ordinal)
{
    size_t seen = 0u;
    size_t index;

    for (index = start; index < env->event_count; index++) {
        const struct m1_event *ev = &env->events[index];

        if (ev->kind != kind) {
            continue;
        }
        if (domain != M1_DOMAIN_NONE && ev->domain != domain) {
            continue;
        }
        if (seen == ordinal) {
            return ev;
        }
        seen++;
    }
    return NULL;
}

static size_t m1_count_events(const struct m1_env *env, size_t start,
                              enum m1_event_kind kind,
                              enum m1_event_domain domain)
{
    size_t count = 0u;
    size_t index;

    for (index = start; index < env->event_count; index++) {
        const struct m1_event *ev = &env->events[index];

        if (ev->kind != kind) {
            continue;
        }
        if (domain != M1_DOMAIN_NONE && ev->domain != domain) {
            continue;
        }
        count++;
    }
    return count;
}

static long m1_find_success_write_index(const struct m1_env *env, size_t start,
                                        enum m1_event_domain domain,
                                        uint32_t address)
{
    size_t index;

    for (index = start; index < env->event_count; index++) {
        const struct m1_event *ev = &env->events[index];

        if (ev->kind == M1_EV_MMIO_WRITE && ev->domain == domain &&
            !ev->failed && ev->addr == address) {
            return (long)index;
        }
    }
    return -1;
}

static size_t m1_find_event_index(const struct m1_env *env, size_t start,
                                  enum m1_event_kind kind,
                                  enum m1_event_domain domain, size_t ordinal)
{
    size_t seen = 0u;
    size_t index;

    for (index = start; index < env->event_count; index++) {
        const struct m1_event *ev = &env->events[index];

        if (ev->kind != kind) {
            continue;
        }
        if (domain != M1_DOMAIN_NONE && ev->domain != domain) {
            continue;
        }
        if (seen == ordinal) {
            return index;
        }
        seen++;
    }
    return (size_t)-1;
}

static uint32_t *m1_clock_reg(struct m1_env *env, uint32_t address)
{
    uint64_t offset;

    if (address < M1_EXPECT_CLOCK_GCC_BASE ||
        address >= M1_EXPECT_CLOCK_GCC_BASE + SM8150_CLOCK_GCC_SIZE ||
        (address & 3u) != 0u) {
        return NULL;
    }
    offset = (uint64_t)address - (uint64_t)M1_EXPECT_CLOCK_GCC_BASE;
    return &env->gcc[(size_t)(offset / 4u)];
}

static uint32_t *m1_usb_reg(struct m1_env *env, uint32_t address)
{
    uint64_t offset;

    if (address < M1_EXPECT_USB_DWC3_BASE ||
        address >= M1_EXPECT_USB_DWC3_BASE + SM8150_USB_DWC3_SIZE ||
        (address & 3u) != 0u) {
        return NULL;
    }
    offset = (uint64_t)address - (uint64_t)M1_EXPECT_USB_DWC3_BASE;
    return &env->dwc3[(size_t)(offset / 4u)];
}

static bool m1_is_rcg_cmd_addr(uint32_t address)
{
    uint32_t offset;

    if (address < M1_EXPECT_CLOCK_GCC_BASE ||
        address >= M1_EXPECT_CLOCK_GCC_BASE + SM8150_CLOCK_GCC_SIZE) {
        return false;
    }
    offset = address - M1_EXPECT_CLOCK_GCC_BASE;
    return offset == 0x77020u || offset == 0x77060u || offset == 0x77078u ||
           offset == 0xf01cu || offset == 0xf034u;
}

static bool m1_is_usb_depcmd_addr(uint32_t address)
{
    uint32_t offset;
    uint32_t first;

    if (address < M1_EXPECT_USB_DWC3_BASE ||
        address >= M1_EXPECT_USB_DWC3_BASE + SM8150_USB_DWC3_SIZE) {
        return false;
    }
    offset = address - M1_EXPECT_USB_DWC3_BASE;
    first = SM8150_USB_DWC3_DEP_BASE(0u) + SM8150_USB_DWC3_DEPCMD;
    if (offset < first) {
        return false;
    }
    return ((offset - first) % 0x10u) == 0u;
}

static int m1_clock_mmio_read(void *ctx, uint32_t address, uint32_t *value)
{
    struct m1_env *env = (struct m1_env *)ctx;
    struct m1_event *ev =
        m1_event_new(env, M1_EV_MMIO_READ, M1_DOMAIN_CLOCK);
    uint32_t *reg;

    ev->addr = address;
    if (value == NULL ||
        (env->clock_fail_read_addr != UINT32_MAX &&
         env->clock_fail_read_addr == address)) {
        ev->failed = true;
        return 1;
    }
    reg = m1_clock_reg(env, address);
    if (reg == NULL) {
        ev->failed = true;
        return 1;
    }
    if (m1_is_rcg_cmd_addr(address) && (*reg & 1u) != 0u) {
        /* Simulate hardware clearing CMD_RCGR UPDATE after it is latched. */
        *reg &= ~1u;
    }
    ev->value = *reg;
    *value = *reg;
    return 0;
}

static int m1_clock_mmio_write(void *ctx, uint32_t address, uint32_t value)
{
    struct m1_env *env = (struct m1_env *)ctx;
    struct m1_event *ev =
        m1_event_new(env, M1_EV_MMIO_WRITE, M1_DOMAIN_CLOCK);
    uint32_t *reg;

    ev->addr = address;
    ev->value = value;
    if (env->clock_fail_write_addr != UINT32_MAX &&
        env->clock_fail_write_addr == address) {
        ev->failed = true;
        return 1;
    }
    reg = m1_clock_reg(env, address);
    if (reg == NULL) {
        ev->failed = true;
        return 1;
    }
    *reg = value;
    return 0;
}

static int m1_clock_delay(void *ctx, uint32_t microseconds)
{
    struct m1_env *env = (struct m1_env *)ctx;
    struct m1_event *ev = m1_event_new(env, M1_EV_DELAY, M1_DOMAIN_CLOCK);

    env->clock_delay_count++;
    ev->value = microseconds;
    if (env->clock_fail_delay) {
        ev->failed = true;
        return 1;
    }
    return 0;
}

static int m1_clock_rpmh_send(void *ctx, enum sm8150_rpmh_state state,
                              const struct sm8150_rpmh_cmd *cmds, size_t count,
                              bool wait_for_completion)
{
    struct m1_env *env = (struct m1_env *)ctx;
    struct m1_event *ev = m1_event_new(env, M1_EV_RPMH_SEND, M1_DOMAIN_CLOCK);
    bool fail;

    env->rpmh_calls++;
    ev->a0 = (uint64_t)state;
    ev->aux = wait_for_completion ? 1u : 0u;
    ev->len = (uint32_t)count;
    if (cmds != NULL && count > 0u) {
        ev->addr = cmds[0].addr;
        ev->value = cmds[0].data;
    }
    fail = env->rpmh_fail_all ||
           (env->rpmh_fail_at_call != 0u &&
            env->rpmh_calls == env->rpmh_fail_at_call);
    if (fail) {
        ev->failed = true;
        return 1;
    }
    return 0;
}

static int m1_spmi_read(void *ctx, uint8_t opcode, uint8_t usid, uint16_t addr,
                        uint8_t *buf, size_t len)
{
    struct m1_env *env = (struct m1_env *)ctx;
    struct m1_event *ev = m1_event_new(env, M1_EV_SPMI_READ, M1_DOMAIN_PLATFORM);
    size_t index;

    ev->a0 = opcode;
    ev->a1 = usid;
    ev->addr = addr;
    ev->len = (uint32_t)len;
    if (buf == NULL || len == 0u || len > sizeof(ev->data) ||
        (size_t)addr + len > M1_SPMI_REG_COUNT) {
        ev->failed = true;
        return 1;
    }
    if (env->spmi_fail_read_enabled &&
        env->spmi_fail_read_addr == addr) {
        env->spmi_fail_read_hits++;
        if (env->spmi_fail_read_hits > env->spmi_fail_read_allow) {
            ev->failed = true;
            return 1;
        }
    }
    for (index = 0u; index < len; index++) {
        buf[index] = env->spmi[(size_t)addr + index];
        ev->data[index] = buf[index];
    }
    return 0;
}

static int m1_spmi_write(void *ctx, uint8_t opcode, uint8_t usid, uint16_t addr,
                         const uint8_t *buf, size_t len)
{
    struct m1_env *env = (struct m1_env *)ctx;
    struct m1_event *ev =
        m1_event_new(env, M1_EV_SPMI_WRITE, M1_DOMAIN_PLATFORM);
    size_t index;

    ev->a0 = opcode;
    ev->a1 = usid;
    ev->addr = addr;
    ev->len = (uint32_t)len;
    if (buf == NULL || len == 0u || len > sizeof(ev->data) ||
        (size_t)addr + len > M1_SPMI_REG_COUNT) {
        ev->failed = true;
        return 1;
    }
    for (index = 0u; index < len; index++) {
        ev->data[index] = buf[index];
    }
    if (env->spmi_fail_write_enabled &&
        env->spmi_fail_write_addr == addr) {
        env->spmi_fail_write_hits++;
        if (env->spmi_fail_write_hits > env->spmi_fail_write_allow) {
            ev->failed = true;
            return 1;
        }
    }
    for (index = 0u; index < len; index++) {
        env->spmi[(size_t)addr + index] = buf[index];
    }
    return 0;
}

static int m1_platform_delay(void *ctx, uint32_t min_us, uint32_t max_us)
{
    struct m1_env *env = (struct m1_env *)ctx;
    struct m1_event *ev =
        m1_event_new(env, M1_EV_PLATFORM_DELAY, M1_DOMAIN_PLATFORM);

    ev->a0 = min_us;
    ev->a1 = max_us;
    if (env->platform_fail_delay) {
        ev->failed = true;
        return 1;
    }
    return 0;
}

static int m1_platform_trigger(void *ctx, bool poweroff)
{
    struct m1_env *env = (struct m1_env *)ctx;
    struct m1_event *ev =
        m1_event_new(env, M1_EV_PLATFORM_TRIGGER, M1_DOMAIN_PLATFORM);
    int rc;

    ev->aux = poweroff ? 1u : 0u;
    rc = sm8150_cpu_platform_trigger(ctx, poweroff);
    if (rc != 0) {
        ev->failed = true;
    }
    return rc;
}

static int m1_psci_call(void *ctx, uint32_t function_id, uint64_t arg0,
                        uint64_t arg1, uint64_t arg2, uint64_t *result)
{
    struct m1_env *env = (struct m1_env *)ctx;
    struct m1_event *ev = m1_event_new(env, M1_EV_PSCI_CALL, M1_DOMAIN_CPU);
    uint64_t value = 0u;

    env->psci_calls++;
    ev->addr = function_id;
    ev->a0 = arg0;
    ev->a1 = arg1;
    ev->a2 = arg2;
    if (result == NULL ||
        (env->psci_fail_at_call != 0u &&
         env->psci_calls == env->psci_fail_at_call)) {
        ev->failed = true;
        return 1;
    }
    switch (function_id) {
    case SM8150_PSCI_FN_VERSION:
        value = env->psci_version_result;
        break;
    case SM8150_PSCI_FN_CPU_ON:
        if (env->cpu_on_fail_enabled && arg0 == env->cpu_on_fail_mpidr) {
            value = env->cpu_on_fail_result;
        }
        break;
    case SM8150_PSCI_FN_AFFINITY_INFO:
        value = env->psci_affinity_result;
        break;
    case SM8150_PSCI_FN_SYSTEM_OFF:
        value = env->psci_system_off_result;
        break;
    case SM8150_PSCI_FN_SYSTEM_RESET:
        value = env->psci_system_reset_result;
        break;
    default:
        value = 0u;
        break;
    }
    ev->result = value;
    *result = value;
    return 0;
}

static int m1_ufs_controller_init(
    void *ctx, const struct sm8150_ufs_controller_config *config)
{
    struct m1_env *env = (struct m1_env *)ctx;
    struct m1_event *ev =
        m1_event_new(env, M1_EV_UFS_CONTROLLER, M1_DOMAIN_UFS);

    env->ufs_controller_calls++;
    if (config != NULL) {
        ev->addr = config->base;
        ev->value = config->size;
        ev->a0 = config->phy_base;
        ev->a1 = config->phy_size;
        ev->aux = config->lanes_per_direction;
        m1_copy_text(ev->text, sizeof(ev->text), config->reset_name);
    }
    if (config == NULL || env->ufs_fail_controller) {
        ev->failed = true;
        return 1;
    }
    return 0;
}

static uint8_t m1_ufs_pattern(uint64_t lba, size_t offset)
{
    return (uint8_t)(0x5au ^ (uint8_t)(lba + (uint64_t)(offset >> 12)));
}

static int m1_ufs_read_sectors(void *ctx, uint64_t lba, uint32_t sector_count,
                               void *buffer, size_t buffer_size)
{
    struct m1_env *env = (struct m1_env *)ctx;
    struct m1_event *ev = m1_event_new(env, M1_EV_UFS_READ, M1_DOMAIN_UFS);
    size_t index;

    env->ufs_read_calls++;
    ev->a0 = lba;
    ev->a1 = sector_count;
    ev->a2 = buffer_size;
    if (buffer == NULL || env->ufs_fail_read) {
        ev->failed = true;
        return 1;
    }
    for (index = 0u; index < buffer_size; index++) {
        ((uint8_t *)buffer)[index] = m1_ufs_pattern(lba, index);
    }
    return 0;
}

static int m1_ufs_mount_hfsplus_root(
    void *ctx, const struct sm8150_ufs_root_mount *mount)
{
    struct m1_env *env = (struct m1_env *)ctx;
    struct m1_event *ev = m1_event_new(env, M1_EV_UFS_MOUNT, M1_DOMAIN_UFS);

    env->ufs_mount_calls++;
    if (mount != NULL) {
        ev->a0 = mount->lba_start;
        ev->a1 = mount->lba_end;
        ev->a2 = mount->sector_size;
        ev->a3 = mount->size_bytes;
        ev->aux = mount->read_only ? 1u : 0u;
        m1_copy_text(ev->text, sizeof(ev->text), mount->partition_name);
        m1_copy_text(ev->text2, sizeof(ev->text2), mount->fs_type);
    }
    if (mount == NULL || env->ufs_fail_mount) {
        ev->failed = true;
        return 1;
    }
    return 0;
}

static int m1_usb_mmio_read(void *ctx, uint32_t address, uint32_t *value)
{
    struct m1_env *env = (struct m1_env *)ctx;
    struct m1_event *ev = m1_event_new(env, M1_EV_MMIO_READ, M1_DOMAIN_USB);
    uint32_t *reg;
    uint32_t result;

    ev->addr = address;
    if (value == NULL ||
        (env->usb_fail_read_addr != UINT32_MAX &&
         env->usb_fail_read_addr == address)) {
        ev->failed = true;
        return 1;
    }
    reg = m1_usb_reg(env, address);
    if (reg == NULL) {
        ev->failed = true;
        return 1;
    }
    result = *reg;
    if (address == M1_EXPECT_USB_DWC3_BASE + SM8150_USB_DWC3_DCTL &&
        !env->usb_soft_reset_stuck &&
        (result & SM8150_USB_DWC3_DCTL_CSFTRST) != 0u) {
        result &= ~SM8150_USB_DWC3_DCTL_CSFTRST;
        *reg = result;
    }
    ev->value = result;
    *value = result;
    return 0;
}

static int m1_usb_mmio_write(void *ctx, uint32_t address, uint32_t value)
{
    struct m1_env *env = (struct m1_env *)ctx;
    struct m1_event *ev = m1_event_new(env, M1_EV_MMIO_WRITE, M1_DOMAIN_USB);
    uint32_t *reg;

    ev->addr = address;
    ev->value = value;
    if (env->usb_fail_write_addr != UINT32_MAX &&
        env->usb_fail_write_addr == address) {
        ev->failed = true;
        return 1;
    }
    reg = m1_usb_reg(env, address);
    if (reg == NULL) {
        ev->failed = true;
        return 1;
    }
    if (m1_is_usb_depcmd_addr(address)) {
        if (env->usb_ep_cmd_stuck) {
            *reg = value;
        } else {
            *reg = (value & ~SM8150_USB_DWC3_DEPCMD_CMDACT) |
                   ((env->usb_ep_cmd_status &
                     SM8150_USB_DWC3_DEPCMD_STATUS_MASK)
                    << SM8150_USB_DWC3_DEPCMD_STATUS_SHIFT);
        }
        return 0;
    }
    if (address == M1_EXPECT_USB_DWC3_BASE + SM8150_USB_DWC3_GEVNTCOUNT(0u)) {
        *reg = 0u;
        return 0;
    }
    *reg = value;
    return 0;
}

static int m1_usb_delay(void *ctx, uint32_t microseconds)
{
    struct m1_env *env = (struct m1_env *)ctx;
    struct m1_event *ev = m1_event_new(env, M1_EV_DELAY, M1_DOMAIN_USB);

    env->usb_delay_calls++;
    ev->value = microseconds;
    if (env->usb_fail_delay_at != 0u &&
        env->usb_delay_calls == env->usb_fail_delay_at) {
        ev->failed = true;
        return 1;
    }
    return 0;
}

static int m1_usb_reset(void *ctx, const char *reset_name)
{
    struct m1_env *env = (struct m1_env *)ctx;
    struct m1_event *ev = m1_event_new(env, M1_EV_USB_RESET, M1_DOMAIN_USB);

    env->usb_reset_calls++;
    m1_copy_text(ev->text, sizeof(ev->text), reset_name);
    if (reset_name == NULL || env->usb_fail_reset) {
        ev->failed = true;
        return 1;
    }
    return 0;
}

static int m1_usb_phy_init(void *ctx,
                           const struct sm8150_usb_phy_config *config)
{
    struct m1_env *env = (struct m1_env *)ctx;
    struct m1_event *ev = m1_event_new(env, M1_EV_USB_PHY, M1_DOMAIN_USB);

    env->usb_phy_calls++;
    if (config != NULL) {
        size_t index;

        ev->a0 = config->base;
        ev->a1 = config->size;
        ev->aux = (uint32_t)config->override_count;
        m1_copy_text(ev->text, sizeof(ev->text), config->compatible);
        m1_copy_text(ev->text2, sizeof(ev->text2), config->reset_name);
        m1_copy_text(ev->text3, sizeof(ev->text3), config->clock_name);
        for (index = 0u;
             index < config->override_count &&
             index * 2u + 1u < sizeof(ev->data);
             index++) {
            ev->data[index * 2u] = config->overrides[index].offset;
            ev->data[index * 2u + 1u] = config->overrides[index].value;
        }
    }
    if (config == NULL || env->usb_fail_phy) {
        ev->failed = true;
        return 1;
    }
    return 0;
}

static struct m1_env *m1_env_reset(void)
{
    static const uint8_t cxo_aux[4] = {0x40u, 0x42u, 0x0fu, 0x00u};
    struct m1_env *env = &m1_env_store;

    memset(env, 0, sizeof(*env));
    env->clock_fail_read_addr = UINT32_MAX;
    env->clock_fail_write_addr = UINT32_MAX;
    env->usb_fail_read_addr = UINT32_MAX;
    env->usb_fail_write_addr = UINT32_MAX;
    env->usb_event_dma = M1_TEST_EVENT_DMA;
    env->psci_version_result = M1_TEST_PSCI_VERSION;
    env->spmi[M1_EXPECT_PON_REV2_ADDR] = M1_TEST_PON_REV;
    env->spmi[M1_EXPECT_RTC_READ_ADDR + 0u] =
        (uint8_t)(M1_TEST_RTC_SECONDS & 0xffu);
    env->spmi[M1_EXPECT_RTC_READ_ADDR + 1u] =
        (uint8_t)((M1_TEST_RTC_SECONDS >> 8) & 0xffu);
    env->spmi[M1_EXPECT_RTC_READ_ADDR + 2u] =
        (uint8_t)((M1_TEST_RTC_SECONDS >> 16) & 0xffu);
    env->spmi[M1_EXPECT_RTC_READ_ADDR + 3u] =
        (uint8_t)((M1_TEST_RTC_SECONDS >> 24) & 0xffu);
    env->cmd_db_size = m1_build_cmd_db(
        env->cmd_db, sizeof(env->cmd_db), "xo.lvl", M1_TEST_CXO_ADDR,
        cxo_aux, sizeof(cxo_aux));
    return env;
}

static void m1_reset_modules(void)
{
    sm8150_clock_rpmh_deinit();
    sm8150_cpu_deinit();
    sm8150_ufs_deinit();
    sm8150_usb_deinit();
}

static void m1_usb_prepare_hw(struct m1_env *env)
{
    env->dwc3[SM8150_USB_DWC3_GSNPSID / 4u] = 0x55332010u;
    env->dwc3[SM8150_USB_DWC3_GHWPARAMS0 / 4u] = 0u;
    env->dwc3[SM8150_USB_DWC3_GCTL / 4u] = 0x00003001u;
    env->dwc3[SM8150_USB_DWC3_GUSB2PHYCFG(0u) / 4u] =
        SM8150_USB_DWC3_GUSB2PHYCFG_SUSPHY |
        SM8150_USB_DWC3_GUSB2PHYCFG_ENBLSLPM;
    env->dwc3[SM8150_USB_DWC3_DCFG / 4u] = 4u;
    env->dwc3[SM8150_USB_DWC3_GEVNTCOUNT(0u) / 4u] = 0x1234u;
}

static struct sm8150_clock_rpmh_backend m1_clock_backend(struct m1_env *env)
{
    struct sm8150_clock_rpmh_backend backend;

    memset(&backend, 0, sizeof(backend));
    backend.ctx = env;
    backend.mmio_read32 = m1_clock_mmio_read;
    backend.mmio_write32 = m1_clock_mmio_write;
    backend.delay_us = m1_clock_delay;
    backend.rpmh_send = m1_clock_rpmh_send;
    backend.cmd_db = env->cmd_db;
    backend.cmd_db_size = env->cmd_db_size;
    return backend;
}

static struct platform_backend m1_platform_backend(struct m1_env *env)
{
    struct platform_backend backend;

    memset(&backend, 0, sizeof(backend));
    backend.ctx = env;
    backend.read = m1_spmi_read;
    backend.write = m1_spmi_write;
    backend.delay_us = m1_platform_delay;
    backend.trigger = m1_platform_trigger;
    return backend;
}

static struct sm8150_cpu_backend m1_cpu_backend(struct m1_env *env)
{
    struct sm8150_cpu_backend backend;

    memset(&backend, 0, sizeof(backend));
    backend.ctx = env;
    backend.conduit = SM8150_CPU_CONDUIT_SMC;
    backend.psci_call = m1_psci_call;
    return backend;
}

static struct sm8150_ufs_backend m1_ufs_backend(struct m1_env *env)
{
    struct sm8150_ufs_backend backend;

    memset(&backend, 0, sizeof(backend));
    backend.ctx = env;
    backend.controller_init = m1_ufs_controller_init;
    backend.read_sectors = m1_ufs_read_sectors;
    backend.mount_hfsplus_root = m1_ufs_mount_hfsplus_root;
    return backend;
}

static struct sm8150_usb_backend m1_usb_backend(struct m1_env *env)
{
    struct sm8150_usb_backend backend;

    memset(&backend, 0, sizeof(backend));
    backend.ctx = env;
    backend.mmio_read32 = m1_usb_mmio_read;
    backend.mmio_write32 = m1_usb_mmio_write;
    backend.delay_us = m1_usb_delay;
    backend.reset_controller = m1_usb_reset;
    backend.phy_init = m1_usb_phy_init;
    backend.event_buffer_dma = env->usb_event_dma;
    return backend;
}

static int m1_clock_writes_match(const struct m1_env *env, size_t start,
                                 const struct m1_write_expect *expected,
                                 size_t expected_count)
{
    size_t found = 0u;
    size_t index;

    for (index = start; index < env->event_count; index++) {
        const struct m1_event *ev = &env->events[index];

        if (ev->kind != M1_EV_MMIO_WRITE || ev->domain != M1_DOMAIN_CLOCK ||
            ev->failed) {
            continue;
        }
        if (found >= expected_count) {
            return 0;
        }
        if (ev->addr != M1_EXPECT_CLOCK_GCC_BASE + expected[found].offset ||
            ev->value != expected[found].value) {
            return 0;
        }
        found++;
    }
    return found == expected_count;
}

static int m1_spmi_event_is(const struct m1_event *ev,
                            enum m1_event_kind kind, uint8_t opcode,
                            uint8_t usid, uint16_t addr, const uint8_t *data,
                            size_t len)
{
    return ev != NULL && !ev->failed && ev->domain == M1_DOMAIN_PLATFORM &&
           ev->kind == kind && ev->a0 == opcode && ev->a1 == usid &&
           ev->addr == addr && ev->len == len &&
           (len == 0u || (data != NULL && memcmp(ev->data, data, len) == 0));
}

static int m1_rpmh_event_is(const struct m1_event *ev,
                            enum sm8150_rpmh_state state, uint32_t addr,
                            uint32_t data, bool wait)
{
    return ev != NULL && !ev->failed && ev->domain == M1_DOMAIN_CLOCK &&
           ev->kind == M1_EV_RPMH_SEND && ev->a0 == (uint64_t)state &&
           ev->addr == addr && ev->value == data &&
           ev->aux == (wait ? 1u : 0u);
}

static int m1_psci_event_is(const struct m1_event *ev, uint32_t function_id,
                            uint64_t arg0, uint64_t arg1, uint64_t arg2,
                            uint64_t result)
{
    return ev != NULL && !ev->failed && ev->domain == M1_DOMAIN_CPU &&
           ev->kind == M1_EV_PSCI_CALL && ev->addr == function_id &&
           ev->a0 == arg0 && ev->a1 == arg1 && ev->a2 == arg2 &&
           ev->result == result;
}

static struct sm8150_usb_ecm_identity m1_ecm_identity(void)
{
    struct sm8150_usb_ecm_identity identity;

    memset(&identity, 0, sizeof(identity));
    identity.bcd_usb = SM8150_USB_ECM_BCD_USB;
    identity.id_vendor = 0x1209u;
    identity.id_product = 0x0001u;
    identity.bcd_device = 0x0100u;
    identity.i_manufacturer = 1u;
    identity.i_product = 2u;
    identity.i_serial = 3u;
    identity.i_configuration = 4u;
    identity.i_interface = 5u;
    identity.i_mac = 6u;
    identity.config_attributes = SM8150_USB_ECM_CONFIG_ATT_ONE;
    identity.config_max_power = 0x32u;
    memcpy(identity.mac, m1_device_mac, sizeof(identity.mac));
    return identity;
}

/* ------------------------------------------------------------------------- */
/* 1. Operations before initialization must fail without touching backends.   */
/* ------------------------------------------------------------------------- */

static void test_preinit_contracts(void)
{
    struct m1_env *env;
    struct sm8150_usb_backend usb_backend;
    struct sm8150_usb_ecm_state ecm;
    struct sm8150_cpu_topology topology;
    uint32_t rate = 0xdeadbeefu;
    uint32_t version = 0xdeadbeefu;
    uint32_t mask = 0xdeadbeefu;
    uint32_t seconds = 0xdeadbeefu;
    enum sm8150_cpu_affinity_state affinity = SM8150_CPU_AFFINITY_OFF;
    uint8_t byte = 0u;
    uint8_t buffer[SM8150_UFS_SECTOR_SIZE];
    size_t start;

    m1_reset_modules();
    env = m1_env_reset();
    start = env->event_count;

    check(sm8150_clock_enable(SM8150_CLOCK_GCC_CPUSS_DVM_BUS) ==
              SM8150_CLOCK_RPMH_ERR_NOT_INITIALIZED,
          "clock enable before init must return NOT_INITIALIZED");
    check(sm8150_clock_disable(SM8150_CLOCK_RPMH_CXO) ==
              SM8150_CLOCK_RPMH_ERR_NOT_INITIALIZED,
          "clock disable before init must return NOT_INITIALIZED");
    check(sm8150_clock_set_rate(SM8150_CLOCK_GCC_USB30_PRIM_MASTER,
                                200000000u) ==
              SM8150_CLOCK_RPMH_ERR_NOT_INITIALIZED,
          "clock set_rate before init must return NOT_INITIALIZED");
    check(sm8150_clock_get_rate(SM8150_CLOCK_RPMH_CXO, &rate) ==
              SM8150_CLOCK_RPMH_ERR_NOT_INITIALIZED &&
              rate == 0xdeadbeefu,
          "clock get_rate before init must fail without writing output");
    check(sm8150_rpmh_vote(SM8150_RPMH_ACTIVE, M1_TEST_CXO_ADDR, 0x3u, true) ==
              SM8150_CLOCK_RPMH_ERR_NOT_INITIALIZED,
          "RPMh vote before init must return NOT_INITIALIZED");

    check(platform_spmi_read(PLATFORM_PM8150_USID, 0x800u, &byte, 1u) ==
              PLATFORM_ERR_NOT_INITIALIZED,
          "platform SPMI read before init must return NOT_INITIALIZED");
    check(platform_spmi_write(PLATFORM_PM8150_USID, 0x6046u, &byte, 1u) ==
              PLATFORM_ERR_NOT_INITIALIZED,
          "platform SPMI write before init must return NOT_INITIALIZED");
    check(platform_rtc_get(&seconds) == PLATFORM_ERR_NOT_INITIALIZED &&
              seconds == 0xdeadbeefu,
          "platform RTC get before init must fail without writing output");
    check(platform_rtc_set(1u) == PLATFORM_ERR_NOT_INITIALIZED,
          "platform RTC set before init must return NOT_INITIALIZED");
    check(platform_reboot("normal") == PLATFORM_ERR_NOT_INITIALIZED,
          "platform reboot before init must return NOT_INITIALIZED");
    check(platform_halt() == PLATFORM_ERR_NOT_INITIALIZED,
          "platform halt before init must return NOT_INITIALIZED");
    check(platform_poweroff() == PLATFORM_ERR_NOT_INITIALIZED,
          "platform poweroff before init must return NOT_INITIALIZED");

    check(sm8150_cpu_core_count() == M1_EXPECT_CPU_CORE_COUNT,
          "CPU core count must come from board facts before init");
    check(sm8150_cpu_cluster_count() == 1u,
          "CPU cluster count must come from board facts before init");
    check(sm8150_cpu_freq_domain_count() == M1_EXPECT_CPU_FREQ_DOMAINS,
          "CPU freq-domain count must come from board facts before init");
    check(sm8150_cpu_get_topology(0u, &topology) == SM8150_CPU_OK &&
              topology.index == 0u && topology.mpidr == 0u &&
              topology.capacity_dmips_mhz == M1_EXPECT_CPU_CAPACITY_LOW,
          "CPU topology accessors must remain usable before init");
    check(sm8150_cpu_get_topology(M1_EXPECT_CPU_CORE_COUNT, &topology) ==
              SM8150_CPU_ERR_INVALID_CORE,
          "CPU topology must reject out-of-range core indexes");
    check(sm8150_cpu_psci_version(&version) == SM8150_CPU_ERR_NOT_INITIALIZED &&
              version == 0xdeadbeefu,
          "CPU version before init must fail without writing output");
    check(sm8150_cpu_prepare_clocks() == SM8150_CPU_ERR_NOT_INITIALIZED,
          "CPU prepare_clocks before init must return NOT_INITIALIZED");
    check(sm8150_cpu_start_core(1u, M1_TEST_ENTRY_POINT, 0u) ==
              SM8150_CPU_ERR_NOT_INITIALIZED,
          "CPU start_core before init must return NOT_INITIALIZED");
    check(sm8150_cpu_start_secondaries(M1_TEST_ENTRY_POINT, 0u, &mask) ==
              SM8150_CPU_ERR_NOT_INITIALIZED &&
              mask == 0xdeadbeefu,
          "CPU start_secondaries before init must fail without writing mask");
    check(sm8150_cpu_affinity_info(1u, &affinity) ==
              SM8150_CPU_ERR_NOT_INITIALIZED,
          "CPU affinity_info before init must return NOT_INITIALIZED");
    check(sm8150_cpu_system_off() == SM8150_CPU_ERR_NOT_INITIALIZED &&
              sm8150_cpu_system_reset() == SM8150_CPU_ERR_NOT_INITIALIZED,
          "CPU system calls before init must return NOT_INITIALIZED");
    check(sm8150_cpu_platform_trigger(NULL, true) != 0,
          "CPU platform trigger before init must fail");

    check(sm8150_ufs_read_root_sectors(M1_EXPECT_UFS_ROOT_LBA_START, 1u,
                                       buffer, sizeof(buffer)) ==
              SM8150_UFS_ERR_NOT_INITIALIZED,
          "UFS root read before init must return NOT_INITIALIZED");
    check(sm8150_ufs_mount_root_read_only() ==
              SM8150_UFS_ERR_NOT_INITIALIZED,
          "UFS root mount before init must return NOT_INITIALIZED");
    check(sm8150_ufs_write_partition(SM8150_UFS_PARTITION_ROOT,
                                     M1_EXPECT_UFS_ROOT_LBA_START, 1u,
                                     buffer, sizeof(buffer)) ==
              SM8150_UFS_ERR_WRITE_PROTECTED,
          "UFS write path must be unconditionally read-only before init");
    check(sm8150_ufs_prepare_clocks() == SM8150_UFS_ERR_CLOCK,
          "UFS prepare_clocks before clock init must return CLOCK");

    check(sm8150_usb_prepare_clocks() == SM8150_USB_ERR_CLOCK,
          "USB prepare_clocks before clock init must return CLOCK");
    check(sm8150_usb_dwc3_ep_enable(0u, 0u, 64u, 0u) ==
              SM8150_USB_ERR_NOT_INITIALIZED,
          "USB endpoint enable before init must return NOT_INITIALIZED");
    memset(&ecm, 0, sizeof(ecm));
    check(sm8150_usb_ecm_set_configuration(&ecm, 1u) ==
              SM8150_USB_ERR_NOT_INITIALIZED,
          "ECM state operation before ECM init must return NOT_INITIALIZED");

    check(env->event_count == start,
          "pre-init rejected operations must not touch any backend");

    usb_backend = m1_usb_backend(env);
    start = env->event_count;
    check(sm8150_usb_init(&usb_backend) == SM8150_USB_ERR_CLOCK,
          "USB init before clock init must propagate CLOCK after reset");
    check(env->usb_reset_calls == 1u,
          "USB init clock failure must occur after wrapper reset attempt");
    check(env->usb_phy_calls == 0u,
          "USB init clock failure must not touch PHY");
    check(m1_count_events(env, start, M1_EV_MMIO_WRITE, M1_DOMAIN_CLOCK) == 0u,
          "USB init clock failure must not write GCC registers");
    check(m1_count_events(env, start, M1_EV_MMIO_READ, M1_DOMAIN_USB) == 0u &&
              m1_count_events(env, start, M1_EV_MMIO_WRITE, M1_DOMAIN_USB) == 0u,
          "USB init clock failure must not touch DWC3 registers");
    check(sm8150_usb_dwc3_ep_enable(0u, 0u, 64u, 0u) ==
              SM8150_USB_ERR_NOT_INITIALIZED,
          "failed USB init must leave module uninitialized");
    check(!env->log_overflow, "event log must not overflow");
}

/* ------------------------------------------------------------------------- */
/* 2. clock-rpmh initialization, command DB failure and RPMh votes.           */
/* ------------------------------------------------------------------------- */

static void test_clock_rpmh_init_and_votes(void)
{
    struct m1_env *env = m1_env_reset();
    struct sm8150_clock_rpmh_backend backend;
    uint32_t rate = 0u;
    size_t start;

    m1_reset_modules();
    env = m1_env_reset();

    check(sm8150_clock_rpmh_init(NULL) ==
              SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "clock init NULL backend must be rejected");

    backend = m1_clock_backend(env);
    backend.mmio_read32 = NULL;
    check(sm8150_clock_rpmh_init(&backend) ==
              SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "clock init missing mmio_read32 must be rejected");
    backend = m1_clock_backend(env);
    backend.mmio_write32 = NULL;
    check(sm8150_clock_rpmh_init(&backend) ==
              SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "clock init missing mmio_write32 must be rejected");
    backend = m1_clock_backend(env);
    backend.delay_us = NULL;
    check(sm8150_clock_rpmh_init(&backend) ==
              SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "clock init missing delay_us must be rejected");
    backend = m1_clock_backend(env);
    backend.rpmh_send = NULL;
    check(sm8150_clock_rpmh_init(&backend) ==
              SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "clock init missing rpmh_send must be rejected");
    backend = m1_clock_backend(env);
    backend.cmd_db = NULL;
    check(sm8150_clock_rpmh_init(&backend) ==
              SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "clock init missing cmd-db must be rejected");
    backend = m1_clock_backend(env);
    backend.cmd_db_size = 0u;
    check(sm8150_clock_rpmh_init(&backend) ==
              SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "clock init empty cmd-db must be rejected");
    check(sm8150_clock_enable(SM8150_CLOCK_RPMH_CXO) ==
              SM8150_CLOCK_RPMH_ERR_NOT_INITIALIZED,
          "failed clock init must leave module uninitialized");
    check(env->event_count == 0u,
          "clock init argument failures must not touch MMIO/RPMh");

    env = m1_env_reset();
    env->cmd_db[4] = 0u;
    backend = m1_clock_backend(env);
    check(sm8150_clock_rpmh_init(&backend) ==
              SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "clock init bad cmd-db magic must be rejected");
    check(sm8150_clock_enable(SM8150_CLOCK_RPMH_CXO) ==
              SM8150_CLOCK_RPMH_ERR_NOT_INITIALIZED,
          "bad cmd-db init failure must leave module uninitialized");

    env = m1_env_reset();
    env->cmd_db_size = m1_build_cmd_db(env->cmd_db, sizeof(env->cmd_db),
                                       "other.id", M1_TEST_CXO_ADDR,
                                       NULL, 0u);
    backend = m1_clock_backend(env);
    check(sm8150_clock_rpmh_init(&backend) ==
              SM8150_CLOCK_RPMH_ERR_NOT_FOUND,
          "clock init missing xo.lvl resource must return NOT_FOUND");

    env = m1_env_reset();
    env->cmd_db_size = m1_build_cmd_db(env->cmd_db, sizeof(env->cmd_db),
                                       "xo.lvl", 0u, NULL, 0u);
    backend = m1_clock_backend(env);
    check(sm8150_clock_rpmh_init(&backend) ==
              SM8150_CLOCK_RPMH_ERR_NOT_FOUND,
          "clock init zero cmd-db resource address must return NOT_FOUND");

    env = m1_env_reset();
    env->cmd_db_size = SM8150_RPMH_CMD_DB_HEADER_SIZE - 1u;
    backend = m1_clock_backend(env);
    check(sm8150_clock_rpmh_init(&backend) ==
              SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT,
          "clock init truncated cmd-db header must be rejected");

    env = m1_env_reset();
    backend = m1_clock_backend(env);
    start = env->event_count;
    check(sm8150_clock_rpmh_init(&backend) == SM8150_CLOCK_RPMH_OK,
          "clock init with valid cmd-db must succeed");
    check(env->event_count == start && env->rpmh_calls == 0u,
          "clock init must resolve xo.lvl from memory without MMIO/RPMh ops");

    check(sm8150_clock_get_rate(SM8150_CLOCK_RPMH_CXO, &rate) ==
              SM8150_CLOCK_RPMH_OK &&
              rate == M1_EXPECT_RPMH_CXO_HZ,
          "RPMh CXO fixed rate must be half the board XO rate");
    check(sm8150_clock_get_rate(SM8150_CLOCK_RPMH_CXO_A, &rate) ==
              SM8150_CLOCK_RPMH_OK &&
              rate == M1_EXPECT_RPMH_CXO_HZ,
          "RPMh CXO_A fixed rate must be half the board XO rate");

    start = env->event_count;
    check(sm8150_rpmh_vote(SM8150_RPMH_ACTIVE, M1_TEST_CXO_ADDR, 0x3u, true) ==
              SM8150_CLOCK_RPMH_OK,
          "RPMh active vote must succeed after init");
    check(m1_count_events(env, start, M1_EV_RPMH_SEND, M1_DOMAIN_CLOCK) == 1u &&
              m1_rpmh_event_is(
                  m1_find_event(env, start, M1_EV_RPMH_SEND,
                                M1_DOMAIN_CLOCK, 0u),
                  SM8150_RPMH_ACTIVE, M1_TEST_CXO_ADDR, 0x3u, true),
          "RPMh vote must forward state/address/data/wait to the backend");

    start = env->event_count;
    check(sm8150_rpmh_vote((enum sm8150_rpmh_state)3, M1_TEST_CXO_ADDR, 1u,
                           false) == SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT &&
              sm8150_rpmh_vote(SM8150_RPMH_SLEEP, 0u, 1u, false) ==
                  SM8150_CLOCK_RPMH_ERR_INVALID_ARGUMENT &&
              env->event_count == start,
          "RPMh vote must reject invalid state/zero address before backend");

    start = env->event_count;
    {
        size_t rpmh_before = env->rpmh_calls;

        env->rpmh_fail_at_call = env->rpmh_calls + 1u;
        check(sm8150_rpmh_vote(SM8150_RPMH_WAKE, M1_TEST_CXO_ADDR, 0x3u,
                               false) == SM8150_CLOCK_RPMH_ERR_TRANSPORT,
              "RPMh vote transport failure must propagate as TRANSPORT");
        check(env->rpmh_calls == rpmh_before + 1u &&
                  env->event_count == start + 1u &&
                  env->events[start].failed,
              "RPMh vote failure must be attempted once without retry");
    }
    env->rpmh_fail_at_call = 0u;
    check(sm8150_rpmh_vote(SM8150_RPMH_WAKE, M1_TEST_CXO_ADDR, 0x3u, false) ==
              SM8150_CLOCK_RPMH_OK,
          "RPMh vote must recover after a clearable transport failure");

    sm8150_clock_rpmh_deinit();
    start = env->event_count;
    check(sm8150_clock_enable(SM8150_CLOCK_RPMH_CXO) ==
              SM8150_CLOCK_RPMH_ERR_NOT_INITIALIZED &&
              env->event_count == start,
          "clock deinit must reject later operations without backend access");
    check(!env->log_overflow, "event log must not overflow");
}

/* ------------------------------------------------------------------------- */
/* 3. platform PON/RTC initialization, sequences and failure propagation.     */
/* ------------------------------------------------------------------------- */

static void test_platform_init_rtc_and_failures(void)
{
    struct m1_env *env;
    struct platform_backend backend;
    static const uint8_t rtc_set_payload[3] = {0x33u, 0x22u, 0x11u};
    uint8_t byte = 0u;
    uint8_t value = 0x80u;
    uint32_t seconds = 0u;
    size_t start;
    size_t index;

    m1_reset_modules();
    env = m1_env_reset();

    env->spmi_fail_read_enabled = true;
    env->spmi_fail_read_addr = M1_EXPECT_PON_REV2_ADDR;
    backend = m1_platform_backend(env);
    start = env->event_count;
    check(platform_init(&backend) == PLATFORM_ERR_TRANSPORT,
          "platform init PON revision read failure must propagate");
    check(env->event_count == start + 1u && env->events[start].failed &&
              env->events[start].kind == M1_EV_SPMI_READ &&
              env->events[start].a0 == PLATFORM_SPMI_CMD_EXT_READL &&
              env->events[start].a1 == PLATFORM_PM8150_USID &&
              env->events[start].addr == M1_EXPECT_PON_REV2_ADDR &&
              env->events[start].len == 1u,
          "failed PON revision probe must be the only failed SPMI op");
    check(platform_rtc_get(&seconds) == PLATFORM_ERR_NOT_INITIALIZED &&
              platform_spmi_read(PLATFORM_PM8150_USID,
                                 M1_EXPECT_RTC_CTRL_ADDR, &byte, 1u) ==
                  PLATFORM_ERR_NOT_INITIALIZED &&
              env->event_count == start + 1u,
          "failed platform init must leave platform uninitialized");

    env = m1_env_reset();
    env->spmi_fail_read_enabled = true;
    env->spmi_fail_read_addr = M1_EXPECT_RTC_CTRL_ADDR;
    backend = m1_platform_backend(env);
    start = env->event_count;
    check(platform_init(&backend) == PLATFORM_ERR_TRANSPORT,
          "platform init RTC control read failure must propagate");
    check(env->event_count == start + 2u && env->events[start + 1u].failed,
          "RTC control read failure must stop after the failed read");
    check(platform_rtc_set(1u) == PLATFORM_ERR_NOT_INITIALIZED,
          "RTC control read failure must leave platform uninitialized");

    env = m1_env_reset();
    env->spmi_fail_write_enabled = true;
    env->spmi_fail_write_addr = M1_EXPECT_RTC_CTRL_ADDR;
    backend = m1_platform_backend(env);
    start = env->event_count;
    check(platform_init(&backend) == PLATFORM_ERR_TRANSPORT,
          "platform init RTC enable write failure must propagate");
    check(env->event_count == start + 3u && env->events[start + 2u].failed &&
              env->events[start + 2u].kind == M1_EV_SPMI_WRITE &&
              env->events[start + 2u].addr == M1_EXPECT_RTC_CTRL_ADDR &&
              env->events[start + 2u].data[0] == 0x80u,
          "RTC enable write failure must stop after the failed 0x80 write");
    check(platform_reboot("normal") == PLATFORM_ERR_NOT_INITIALIZED,
          "RTC enable write failure must leave platform uninitialized");

    env = m1_env_reset();
    backend = m1_platform_backend(env);
    start = env->event_count;
    check(platform_init(&backend) == PLATFORM_OK,
          "platform init with valid SPMI backend must succeed");
    check(env->event_count == start + 3u,
          "platform init must perform exactly three SPMI operations");
    if (env->event_count >= start + 3u) {
        const uint8_t rev = M1_TEST_PON_REV;
        const uint8_t ctrl_old = 0x00u;
        const uint8_t ctrl_new = 0x80u;

        check(m1_spmi_event_is(&env->events[start], M1_EV_SPMI_READ,
                               PLATFORM_SPMI_CMD_EXT_READL,
                               PLATFORM_PM8150_USID,
                               M1_EXPECT_PON_REV2_ADDR, &rev, 1u),
              "platform init must read PON_REV2 with EXT_READL");
        check(m1_spmi_event_is(&env->events[start + 1u], M1_EV_SPMI_READ,
                               PLATFORM_SPMI_CMD_EXT_READL,
                               PLATFORM_PM8150_USID,
                               M1_EXPECT_RTC_CTRL_ADDR, &ctrl_old, 1u),
              "platform init must read RTC control register");
        check(m1_spmi_event_is(&env->events[start + 2u], M1_EV_SPMI_WRITE,
                               PLATFORM_SPMI_CMD_EXT_WRITEL,
                               PLATFORM_PM8150_USID,
                               M1_EXPECT_RTC_CTRL_ADDR, &ctrl_new, 1u),
              "platform init must set RTC enable bit 7");
    }
    check(env->spmi[M1_EXPECT_RTC_CTRL_ADDR] == 0x80u,
          "platform init must leave RTC enabled");

    start = env->event_count;
    check(platform_spmi_write(PLATFORM_PM8150_USID, PLATFORM_PON_BASE,
                              &value, 1u) == PLATFORM_ERR_NOT_ALLOWED &&
              env->event_count == start,
          "public SPMI write to PON block must be rejected without backend");
    check(platform_spmi_read(PLATFORM_PM8150_USID,
                             PLATFORM_PON_BASE + PLATFORM_PON_BLOCK_SIZE,
                             &byte, 1u) == PLATFORM_ERR_NOT_ALLOWED &&
              env->event_count == start,
          "public SPMI read outside PON/RTC windows must be rejected");

    start = env->event_count;
    seconds = 0xdeadbeefu;
    check(platform_rtc_get(&seconds) == PLATFORM_OK &&
              seconds == M1_TEST_RTC_SECONDS,
          "platform RTC get must return little-endian board RTC seconds");
    check(env->event_count == start + 2u &&
              env->events[start].kind == M1_EV_SPMI_READ &&
              env->events[start].addr == M1_EXPECT_RTC_READ_ADDR &&
              env->events[start].len == 4u &&
              env->events[start + 1u].kind == M1_EV_SPMI_READ &&
              env->events[start + 1u].addr == M1_EXPECT_RTC_READ_ADDR &&
              env->events[start + 1u].len == 1u,
          "RTC get must bulk-read 4 bytes then re-read LSB");

    start = env->event_count;
    env->spmi_fail_read_enabled = true;
    env->spmi_fail_read_addr = M1_EXPECT_RTC_READ_ADDR;
    seconds = 0xdeadbeefu;
    check(platform_rtc_get(&seconds) == PLATFORM_ERR_TRANSPORT &&
              seconds == 0xdeadbeefu &&
              env->event_count == start + 1u && env->events[start].failed,
          "RTC get transport failure must propagate without retry/output change");
    env->spmi_fail_read_enabled = false;

    env->spmi[0x6146] = 0x80u;
    start = env->event_count;
    check(platform_rtc_set(0x11223344u) == PLATFORM_OK,
          "platform RTC set must succeed in integrated context");
    check(env->event_count == start + 11u,
          "RTC set must execute the full alarm/RTC/write/restore sequence");
    if (env->event_count == start + 11u) {
        const uint8_t zero = 0x00u;
        const uint8_t lsb = 0x44u;
        const uint8_t enable = 0x80u;

        check(m1_spmi_event_is(&env->events[start], M1_EV_SPMI_READ,
                               PLATFORM_SPMI_CMD_EXT_READL,
                               PLATFORM_PM8150_USID, 0x6146u, &enable, 1u) &&
                  m1_spmi_event_is(&env->events[start + 1u],
                                   M1_EV_SPMI_WRITE,
                                   PLATFORM_SPMI_CMD_EXT_WRITEL,
                                   PLATFORM_PM8150_USID, 0x6146u, &zero, 1u),
              "RTC set must disable and remember an enabled alarm");
        check(m1_spmi_event_is(&env->events[start + 2u], M1_EV_SPMI_READ,
                               PLATFORM_SPMI_CMD_EXT_READL,
                               PLATFORM_PM8150_USID,
                               M1_EXPECT_RTC_CTRL_ADDR, &enable, 1u) &&
                  m1_spmi_event_is(&env->events[start + 3u],
                                   M1_EV_SPMI_WRITE,
                                   PLATFORM_SPMI_CMD_EXT_WRITEL,
                                   PLATFORM_PM8150_USID,
                                   M1_EXPECT_RTC_CTRL_ADDR, &zero, 1u),
              "RTC set must disable RTC control before programming time");
        check(m1_spmi_event_is(&env->events[start + 4u],
                               M1_EV_SPMI_WRITE,
                               PLATFORM_SPMI_CMD_EXT_WRITEL,
                               PLATFORM_PM8150_USID, 0x6040u, &zero, 1u) &&
                  m1_spmi_event_is(&env->events[start + 5u],
                                   M1_EV_SPMI_WRITE,
                                   PLATFORM_SPMI_CMD_EXT_WRITEL,
                                   PLATFORM_PM8150_USID, 0x6041u,
                                   rtc_set_payload, 3u) &&
                  m1_spmi_event_is(&env->events[start + 6u],
                                   M1_EV_SPMI_WRITE,
                                   PLATFORM_SPMI_CMD_EXT_WRITEL,
                                   PLATFORM_PM8150_USID, 0x6040u, &lsb, 1u),
              "RTC set must write 0 to LSB, bytes 1..3, then LSB value");
        check(m1_spmi_event_is(&env->events[start + 7u], M1_EV_SPMI_READ,
                               PLATFORM_SPMI_CMD_EXT_READL,
                               PLATFORM_PM8150_USID,
                               M1_EXPECT_RTC_CTRL_ADDR, &zero, 1u) &&
                  m1_spmi_event_is(&env->events[start + 8u],
                                   M1_EV_SPMI_WRITE,
                                   PLATFORM_SPMI_CMD_EXT_WRITEL,
                                   PLATFORM_PM8150_USID,
                                   M1_EXPECT_RTC_CTRL_ADDR, &enable, 1u) &&
                  m1_spmi_event_is(&env->events[start + 9u],
                                   M1_EV_SPMI_READ,
                                   PLATFORM_SPMI_CMD_EXT_READL,
                                   PLATFORM_PM8150_USID, 0x6146u, &zero,
                                   1u) &&
                  m1_spmi_event_is(&env->events[start + 10u],
                                   M1_EV_SPMI_WRITE,
                                   PLATFORM_SPMI_CMD_EXT_WRITEL,
                                   PLATFORM_PM8150_USID, 0x6146u, &enable,
                                   1u),
              "RTC set must re-enable RTC and restore alarm state");
    }
    check(m1_get_le32(&env->spmi[0x6040]) == 0x11223344u,
          "RTC set must leave little-endian seconds in 0x6040..0x6043");
    check(env->spmi[M1_EXPECT_RTC_CTRL_ADDR] == 0x80u &&
              env->spmi[0x6146] == 0x80u,
          "RTC set must restore RTC/alarm enable bits");

    env = m1_env_reset();
    backend = m1_platform_backend(env);
    check(platform_init(&backend) == PLATFORM_OK,
          "RTC set failure setup init must succeed");
    env->spmi[0x6146] = 0x80u;
    env->spmi_fail_write_enabled = true;
    env->spmi_fail_write_addr = 0x6040u;
    start = env->event_count;
    check(platform_rtc_set(0xdeadbeefu) == PLATFORM_ERR_TRANSPORT,
          "RTC set write failure must propagate as TRANSPORT");
    check(env->event_count == start + 5u &&
              env->events[start + 4u].failed &&
              env->events[start + 4u].addr == 0x6040u,
          "RTC set failure must stop immediately at the failed write");

    env = m1_env_reset();
    backend = m1_platform_backend(env);
    backend.trigger = NULL;
    check(platform_init(&backend) == PLATFORM_OK,
          "platform init without trigger must still initialize PON/RTC");
    start = env->event_count;
    check(platform_reboot("bootloader") == PLATFORM_ERR_UNSUPPORTED,
          "reboot without trigger callback must return UNSUPPORTED");
    check(env->spmi[M1_EXPECT_PON_SPARE_ADDR] == 0x04u &&
              env->spmi[M1_EXPECT_PON_RESET_CTL_ADDR] == 0x07u &&
              env->spmi[M1_EXPECT_PON_RESET_CTL2_ADDR] == 0x80u,
          "reboot without trigger must still program PON spare/reset/enable");
    for (index = start; index < env->event_count; index++) {
        check(env->events[index].kind != M1_EV_PSCI_CALL,
              "reboot without trigger must not call PSCI");
    }
    check(!env->log_overflow, "event log must not overflow");
}

/* ------------------------------------------------------------------------- */
/* 4. CPU PSCI init/topology/CPUSS clocks/secondary failure propagation.      */
/* ------------------------------------------------------------------------- */

static void test_cpu_psci_init_topology_clocks_and_failures(void)
{
    struct m1_env *env;
    struct sm8150_cpu_backend cpu_backend;
    struct sm8150_clock_rpmh_backend clock_backend;
    struct sm8150_cpu_topology topology;
    static const struct m1_write_expect expected_retry_writes[] = {
        { 0x52004u, 0x400000u },
        { 0x48008u, 0x1u },
    };
    uint32_t version = 0u;
    uint32_t mask = 0u;
    uint64_t mpidr = 0u;
    uint32_t mapped_index = 0u;
    uint32_t index;
    size_t start;
    size_t count;
    size_t event_index;

    m1_reset_modules();
    env = m1_env_reset();
    cpu_backend = m1_cpu_backend(env);

    check(sm8150_cpu_init(NULL) == SM8150_CPU_ERR_INVALID_ARGUMENT,
          "CPU init NULL backend must be rejected");
    {
        struct sm8150_cpu_backend bad = cpu_backend;

        bad.psci_call = NULL;
        check(sm8150_cpu_init(&bad) == SM8150_CPU_ERR_INVALID_ARGUMENT,
              "CPU init missing psci_call must be rejected");
        bad = cpu_backend;
        bad.conduit = SM8150_CPU_CONDUIT_HVC;
        check(sm8150_cpu_init(&bad) == SM8150_CPU_ERR_NOT_SUPPORTED &&
                  env->psci_calls == 0u,
              "CPU init must require the DT-declared SMC conduit");
    }

    env->psci_fail_at_call = 1u;
    check(sm8150_cpu_init(&cpu_backend) == SM8150_CPU_ERR_BACKEND,
          "CPU init PSCI_VERSION transport failure must propagate as BACKEND");
    check(env->psci_calls == 1u &&
              sm8150_cpu_psci_version(&version) ==
                  SM8150_CPU_ERR_NOT_INITIALIZED &&
              env->psci_calls == 1u,
          "failed CPU init must stay uninitialized without later PSCI calls");

    env = m1_env_reset();
    env->psci_version_result = m1_psci_error(SM8150_PSCI_RET_NOT_SUPPORTED);
    cpu_backend = m1_cpu_backend(env);
    check(sm8150_cpu_init(&cpu_backend) == SM8150_CPU_ERR_NOT_SUPPORTED,
          "CPU init must map negative PSCI_VERSION to a PSCI error");
    env = m1_env_reset();
    env->psci_version_result = 0x00000001u;
    cpu_backend = m1_cpu_backend(env);
    check(sm8150_cpu_init(&cpu_backend) == SM8150_CPU_ERR_PSCI_VERSION,
          "CPU init must reject PSCI versions older than 0.2");

    env = m1_env_reset();
    cpu_backend = m1_cpu_backend(env);
    start = env->event_count;
    check(sm8150_cpu_init(&cpu_backend) == SM8150_CPU_OK,
          "CPU init with valid SMC/PSCI 1.0 backend must succeed");
    event_index = m1_find_event_index(env, start, M1_EV_PSCI_CALL,
                                      M1_DOMAIN_CPU, 0u);
    check(event_index != (size_t)-1 &&
              m1_psci_event_is(&env->events[event_index],
                               SM8150_PSCI_FN_VERSION, 0u, 0u, 0u,
                               M1_TEST_PSCI_VERSION),
          "CPU init must probe PSCI_VERSION with zero arguments");
    check(sm8150_cpu_psci_version(&version) == SM8150_CPU_OK &&
              version == M1_TEST_PSCI_VERSION &&
              sm8150_psci_version_major(version) == 1u &&
              sm8150_psci_version_minor(version) == 0u,
          "CPU psci_version must return the probed version");

    for (index = 0u; index < M1_EXPECT_CPU_CORE_COUNT; index++) {
        check(sm8150_cpu_get_topology(index, &topology) == SM8150_CPU_OK,
              "CPU topology lookup for every board core must succeed");
        check(topology.index == index &&
                  topology.mpidr == (uint64_t)index * 0x100u &&
                  topology.cluster == 0u &&
                  topology.capacity_dmips_mhz ==
                      (index < 4u ? M1_EXPECT_CPU_CAPACITY_LOW
                                  : M1_EXPECT_CPU_CAPACITY_HIGH) &&
                  topology.freq_domain ==
                      (index < 4u ? 0u : (index < 7u ? 1u : 2u)),
              "CPU topology must match board MPIDR/capacity/freq-domain facts");
        check(sm8150_cpu_index_to_mpidr(index, &mpidr) == SM8150_CPU_OK &&
                  mpidr == (uint64_t)index * 0x100u,
              "CPU index_to_mpidr must match board MPIDR facts");
        check(sm8150_cpu_mpidr_to_index(mpidr, &mapped_index) ==
                      SM8150_CPU_OK &&
                  mapped_index == index,
              "CPU mpidr_to_index roundtrip must match");
    }

    sm8150_clock_rpmh_deinit();
    start = env->event_count;
    check(sm8150_cpu_prepare_clocks() == SM8150_CPU_ERR_CLOCK &&
              env->event_count == start,
          "CPU prepare_clocks without clock init must fail without MMIO");

    clock_backend = m1_clock_backend(env);
    check(sm8150_clock_rpmh_init(&clock_backend) == SM8150_CLOCK_RPMH_OK,
          "CPU clock prerequisite fixture init must succeed");
    env->clock_fail_write_addr = M1_EXPECT_CLOCK_GCC_BASE + 0x52004u;
    start = env->event_count;
    check(sm8150_cpu_prepare_clocks() == SM8150_CPU_ERR_CLOCK,
          "CPU prepare_clocks MMIO failure must propagate as CLOCK");
    check(m1_count_events(env, start, M1_EV_MMIO_WRITE, M1_DOMAIN_CLOCK) >= 2u,
          "CPU clock failure must include the failed write attempt");
    count = 0u;
    for (event_index = start; event_index < env->event_count; event_index++) {
        const struct m1_event *ev = &env->events[event_index];

        if (ev->kind != M1_EV_MMIO_WRITE || ev->domain != M1_DOMAIN_CLOCK) {
            continue;
        }
        if (!ev->failed) {
            check(ev->addr == M1_EXPECT_CLOCK_GCC_BASE + 0x48190u &&
                      ev->value == 1u,
                  "first CPUSS clock must be dvm_bus before the failure");
            count++;
        } else {
            check(ev->addr == M1_EXPECT_CLOCK_GCC_BASE + 0x52004u,
                  "CPUSS clock failure must occur at gnoc enable register");
        }
    }
    check(count == 1u,
          "CPUSS clock failure must stop before enabling rbcpr");
    check(env->gcc[0x48190u / 4u] == 1u &&
              env->gcc[0x52004u / 4u] == 0u &&
              env->gcc[0x48008u / 4u] == 0u,
          "CPUSS clock failure must not enable later clocks");
    env->clock_fail_write_addr = UINT32_MAX;
    start = env->event_count;
    check(sm8150_cpu_prepare_clocks() == SM8150_CPU_OK,
          "CPU prepare_clocks must recover once the backend failure clears");
    check(m1_clock_writes_match(env, start, expected_retry_writes,
                                sizeof(expected_retry_writes) /
                                    sizeof(expected_retry_writes[0])),
          "CPUSS clock retry must enable only the remaining clocks in order");
    check(env->gcc[0x48190u / 4u] == 1u &&
              env->gcc[0x52004u / 4u] == 0x400000u &&
              env->gcc[0x48008u / 4u] == 1u,
          "all CPUSS prerequisite clocks must be enabled after retry");

    start = env->event_count;
    mask = 0xdeadbeefu;
    check(sm8150_cpu_start_secondaries(M1_TEST_ENTRY_POINT,
                                       M1_TEST_CONTEXT_ID, &mask) ==
              SM8150_CPU_OK &&
              mask == 0xfeu,
          "CPU secondary bring-up must start cores 1..7 with mask 0xfe");
    count = m1_count_events(env, start, M1_EV_PSCI_CALL, M1_DOMAIN_CPU);
    check(count == 7u,
          "CPU secondary bring-up must issue exactly seven CPU_ON calls");
    for (index = 0u; index < count && index < 7u; index++) {
        const struct m1_event *ev = m1_find_event(
            env, start, M1_EV_PSCI_CALL, M1_DOMAIN_CPU, index);

        check(m1_psci_event_is(ev, SM8150_PSCI_FN_CPU_ON,
                               (uint64_t)(index + 1u) * 0x100u,
                               M1_TEST_ENTRY_POINT, M1_TEST_CONTEXT_ID, 0u),
              "CPU_ON must use board MPIDR/entry/context in ascending order");
    }

    env->cpu_on_fail_enabled = true;
    env->cpu_on_fail_mpidr = 0x400u;
    env->cpu_on_fail_result =
        m1_psci_error(SM8150_PSCI_RET_ALREADY_ON);
    start = env->event_count;
    mask = 0xdeadbeefu;
    check(sm8150_cpu_start_secondaries(M1_TEST_ENTRY_POINT, 0u, &mask) ==
              SM8150_CPU_ERR_ALREADY_ON &&
              mask == 0x0eu,
          "secondaries must stop at PSCI ALREADY_ON and report partial mask");
    count = m1_count_events(env, start, M1_EV_PSCI_CALL, M1_DOMAIN_CPU);
    check(count == 4u,
          "secondaries must not call PSCI for cores after the failure");
    env->cpu_on_fail_enabled = false;

    env->psci_fail_at_call = env->psci_calls + 1u;
    start = env->event_count;
    mask = 0xdeadbeefu;
    check(sm8150_cpu_start_secondaries(M1_TEST_ENTRY_POINT, 0u, &mask) ==
              SM8150_CPU_ERR_BACKEND &&
              mask == 0u,
          "PSCI backend failure during bring-up must propagate as BACKEND");
    check(m1_count_events(env, start, M1_EV_PSCI_CALL, M1_DOMAIN_CPU) == 1u &&
              env->events[env->event_count - 1u].failed,
          "PSCI backend failure must stop without retry");
    env->psci_fail_at_call = 0u;

    start = env->event_count;
    mask = 0xdeadbeefu;
    check(sm8150_cpu_start_secondaries(0u, 0u, &mask) ==
              SM8150_CPU_ERR_INVALID_ARGUMENT &&
              mask == 0xdeadbeefu &&
              env->event_count == start,
          "zero secondary entry point must be rejected without PSCI calls");
    check(!env->log_overflow, "event log must not overflow");
}

/* ------------------------------------------------------------------------- */
/* 5. UFS init/clocks/read-only root/mount and failure propagation.           */
/* ------------------------------------------------------------------------- */

static void test_ufs_init_clocks_read_mount_and_failures(void)
{
    struct m1_env *env;
    struct sm8150_ufs_backend ufs_backend;
    struct sm8150_clock_rpmh_backend clock_backend;
    const struct sm8150_ufs_geometry *geometry;
    const struct sm8150_ufs_controller_config *controller;
    struct sm8150_ufs_partition partition;
    static const struct m1_write_expect expected_retry_writes[] = {
        { 0x77058u, 0x1u },
        { 0x77018u, 0x1u },
        { 0x7701cu, 0x1u },
        { 0x770acu, 0x1u },
        { 0x7705cu, 0x1u },
    };
    uint8_t buffer[SM8150_UFS_SECTOR_SIZE];
    size_t start;
    size_t before_events;
    size_t before_reads;
    size_t before_mounts;
    size_t event_index;
    size_t index;
    long write_index;
    long rpmh_index;

    m1_reset_modules();
    env = m1_env_reset();
    clock_backend = m1_clock_backend(env);
    check(sm8150_clock_rpmh_init(&clock_backend) == SM8150_CLOCK_RPMH_OK,
          "UFS fixture clock init must succeed");
    ufs_backend = m1_ufs_backend(env);

    check(sm8150_ufs_init(NULL) == SM8150_UFS_ERR_INVALID_ARGUMENT,
          "UFS init NULL backend must be rejected");
    {
        struct sm8150_ufs_backend bad = ufs_backend;

        bad.controller_init = NULL;
        check(sm8150_ufs_init(&bad) == SM8150_UFS_ERR_INVALID_ARGUMENT,
              "UFS init missing controller_init must be rejected");
        bad = ufs_backend;
        bad.read_sectors = NULL;
        check(sm8150_ufs_init(&bad) == SM8150_UFS_ERR_INVALID_ARGUMENT,
              "UFS init missing read_sectors must be rejected");
        bad = ufs_backend;
        bad.mount_hfsplus_root = NULL;
        check(sm8150_ufs_init(&bad) == SM8150_UFS_ERR_INVALID_ARGUMENT,
              "UFS init missing mount_hfsplus_root must be rejected");
        check(env->ufs_controller_calls == 0u,
              "UFS invalid backend must not invoke controller_init");
    }

    env->ufs_fail_controller = true;
    start = env->event_count;
    check(sm8150_ufs_init(&ufs_backend) == SM8150_UFS_ERR_CONTROLLER,
          "UFS controller_init failure must propagate as CONTROLLER");
    check(env->ufs_controller_calls == 1u &&
              env->event_count == start + 1u &&
              env->events[start].failed,
          "UFS controller failure must be attempted once and logged");
    before_reads = env->ufs_read_calls;
    before_mounts = env->ufs_mount_calls;
    check(sm8150_ufs_read_root_sectors(M1_EXPECT_UFS_ROOT_LBA_START, 1u,
                                       buffer, sizeof(buffer)) ==
              SM8150_UFS_ERR_NOT_INITIALIZED &&
              sm8150_ufs_mount_root_read_only() ==
                  SM8150_UFS_ERR_NOT_INITIALIZED &&
              env->ufs_read_calls == before_reads &&
              env->ufs_mount_calls == before_mounts,
          "failed UFS init must leave read/mount uninitialized without calls");
    env->ufs_fail_controller = false;

    start = env->event_count;
    check(sm8150_ufs_init(&ufs_backend) == SM8150_UFS_OK,
          "UFS init with valid controller/read/mount callbacks must succeed");
    event_index = m1_find_event_index(env, start, M1_EV_UFS_CONTROLLER,
                                      M1_DOMAIN_UFS, 0u);
    check(event_index != (size_t)-1 &&
              !env->events[event_index].failed &&
              env->events[event_index].addr ==
                  M1_EXPECT_UFS_CONTROLLER_BASE &&
              env->events[event_index].value ==
                  M1_EXPECT_UFS_CONTROLLER_SIZE &&
              env->events[event_index].a0 == M1_EXPECT_UFS_PHY_BASE &&
              env->events[event_index].a1 == M1_EXPECT_UFS_PHY_SIZE &&
              env->events[event_index].aux == 2u &&
              strcmp(env->events[event_index].text,
                     "GCC_UFS_PHY_BCR") == 0,
          "UFS controller_init must receive board controller/PHY/reset facts");

    geometry = sm8150_ufs_board_geometry();
    controller = sm8150_ufs_controller_config();
    check(geometry != NULL &&
              geometry->boot_size_bytes == 0x8000000ull &&
              geometry->root_lba_start == M1_EXPECT_UFS_ROOT_LBA_START &&
              geometry->root_lba_end == M1_EXPECT_UFS_ROOT_LBA_END &&
              geometry->root_size_bytes == M1_EXPECT_UFS_ROOT_SIZE_BYTES &&
              geometry->sector_size == M1_EXPECT_UFS_SECTOR_SIZE &&
              strcmp(geometry->root_partition, "userdata") == 0 &&
              strcmp(geometry->root_fs, "hfsplus") == 0,
          "UFS board geometry must mirror board.toml storage facts");
    check(controller != NULL &&
              controller->base == M1_EXPECT_UFS_CONTROLLER_BASE &&
              controller->size == M1_EXPECT_UFS_CONTROLLER_SIZE &&
              controller->phy_base == M1_EXPECT_UFS_PHY_BASE &&
              controller->phy_size == M1_EXPECT_UFS_PHY_SIZE &&
              controller->lanes_per_direction == 2u &&
              strcmp(controller->reset_name, "GCC_UFS_PHY_BCR") == 0,
          "UFS controller config must mirror board.toml storage facts");

    check(sm8150_ufs_get_partition(SM8150_UFS_PARTITION_ROOT, &partition) ==
              SM8150_UFS_OK &&
              strcmp(partition.name, "userdata") == 0 &&
              partition.lba_start == M1_EXPECT_UFS_ROOT_LBA_START &&
              partition.lba_end == M1_EXPECT_UFS_ROOT_LBA_END &&
              partition.sector_size == M1_EXPECT_UFS_SECTOR_SIZE &&
              partition.size_bytes == M1_EXPECT_UFS_ROOT_SIZE_BYTES &&
              partition.addressable && partition.read_only,
          "UFS root partition descriptor must be addressable and read-only");
    check(sm8150_ufs_get_partition(SM8150_UFS_PARTITION_BOOT, &partition) ==
              SM8150_UFS_OK &&
              strcmp(partition.name, "boot") == 0 &&
              partition.size_bytes == 0x8000000ull &&
              !partition.addressable && partition.read_only,
          "UFS boot partition must remain size-only and read-only");
    check(sm8150_ufs_get_partition((enum sm8150_ufs_partition_id)99,
                                   &partition) ==
              SM8150_UFS_ERR_INVALID_PARTITION,
          "UFS partition lookup must reject unknown partition ids");

    env->clock_fail_write_addr = M1_EXPECT_CLOCK_GCC_BASE + 0x77058u;
    start = env->event_count;
    check(sm8150_ufs_prepare_clocks() == SM8150_UFS_ERR_CLOCK,
          "UFS prepare_clocks MMIO failure must propagate as CLOCK");
    check(m1_count_events(env, start, M1_EV_RPMH_SEND, M1_DOMAIN_CLOCK) == 0u,
          "UFS clock failure before ref_clk must not vote RPMh CXO");
    index = 0u;
    for (event_index = start; event_index < env->event_count; event_index++) {
        const struct m1_event *ev = &env->events[event_index];

        if (ev->kind == M1_EV_MMIO_WRITE && ev->domain == M1_DOMAIN_CLOCK &&
            !ev->failed) {
            check(ev->addr == M1_EXPECT_CLOCK_GCC_BASE + 0x77010u ||
                      ev->addr == M1_EXPECT_CLOCK_GCC_BASE + 0x770c0u ||
                      ev->addr == M1_EXPECT_CLOCK_GCC_BASE + 0x77014u,
                  "UFS clock failure must stop before later UFS branches");
            check(ev->value == 1u,
                  "UFS branch enable masks must be bit0 from board facts");
            index++;
        }
    }
    check(index == 3u,
          "UFS clock failure at unipro must enable exactly three prior clocks");
    check(env->gcc[0x77010u / 4u] == 1u &&
              env->gcc[0x770c0u / 4u] == 1u &&
              env->gcc[0x77014u / 4u] == 1u &&
              env->gcc[0x77058u / 4u] == 0u &&
              env->gcc[0x77018u / 4u] == 0u,
          "UFS clock failure must leave only earlier branches enabled");
    env->clock_fail_write_addr = UINT32_MAX;
    start = env->event_count;
    check(sm8150_ufs_prepare_clocks() == SM8150_UFS_OK,
          "UFS prepare_clocks must recover after clearing the backend failure");
    check(m1_clock_writes_match(env, start, expected_retry_writes,
                                sizeof(expected_retry_writes) /
                                    sizeof(expected_retry_writes[0])),
          "UFS clock retry must enable remaining branches in DT order");
    check(m1_count_events(env, start, M1_EV_RPMH_SEND, M1_DOMAIN_CLOCK) == 3u &&
              m1_rpmh_event_is(m1_find_event(env, start, M1_EV_RPMH_SEND,
                                             M1_DOMAIN_CLOCK, 0u),
                               SM8150_RPMH_SLEEP, M1_TEST_CXO_ADDR, 0x3u,
                               false) &&
              m1_rpmh_event_is(m1_find_event(env, start, M1_EV_RPMH_SEND,
                                             M1_DOMAIN_CLOCK, 1u),
                               SM8150_RPMH_WAKE, M1_TEST_CXO_ADDR, 0x3u,
                               false) &&
              m1_rpmh_event_is(m1_find_event(env, start, M1_EV_RPMH_SEND,
                                             M1_DOMAIN_CLOCK, 2u),
                               SM8150_RPMH_ACTIVE, M1_TEST_CXO_ADDR, 0x3u,
                               true),
          "UFS ref_clk must vote RPMh CXO sleep/wake/active with active wait");
    write_index = m1_find_success_write_index(
        env, start, M1_DOMAIN_CLOCK, M1_EXPECT_CLOCK_GCC_BASE + 0x77058u);
    rpmh_index = (long)m1_find_event_index(env, start, M1_EV_RPMH_SEND,
                                           M1_DOMAIN_CLOCK, 0u);
    check(write_index >= 0 && rpmh_index >= 0 && write_index < rpmh_index,
          "UFS unipro clock must be enabled before the ref_clk RPMh vote");
    write_index = m1_find_success_write_index(
        env, start, M1_DOMAIN_CLOCK, M1_EXPECT_CLOCK_GCC_BASE + 0x77018u);
    check(write_index >= 0 && rpmh_index < write_index,
          "UFS TX symbol clock must be enabled after the ref_clk RPMh vote");
    check(env->gcc[0x77010u / 4u] == 1u &&
              env->gcc[0x770c0u / 4u] == 1u &&
              env->gcc[0x77014u / 4u] == 1u &&
              env->gcc[0x77058u / 4u] == 1u &&
              env->gcc[0x77018u / 4u] == 1u &&
              env->gcc[0x7701cu / 4u] == 1u &&
              env->gcc[0x770acu / 4u] == 1u &&
              env->gcc[0x7705cu / 4u] == 1u,
          "all eight UFS GCC branch clocks must be enabled");

    before_events = env->event_count;
    before_reads = env->ufs_read_calls;
    memset(buffer, 0x11, sizeof(buffer));
    check(sm8150_ufs_read_partition(SM8150_UFS_PARTITION_BOOT, 0u, 1u,
                                    buffer, sizeof(buffer)) ==
              SM8150_UFS_ERR_NOT_SUPPORTED &&
              sm8150_ufs_read_root_sectors(
                  M1_EXPECT_UFS_ROOT_LBA_START - 1u, 1u, buffer,
                  sizeof(buffer)) == SM8150_UFS_ERR_OUT_OF_RANGE &&
              sm8150_ufs_read_root_sectors(
                  M1_EXPECT_UFS_ROOT_LBA_END + 1u, 1u, buffer,
                  sizeof(buffer)) == SM8150_UFS_ERR_OUT_OF_RANGE &&
              sm8150_ufs_read_root_sectors(M1_EXPECT_UFS_ROOT_LBA_END, 2u,
                                           buffer, sizeof(buffer)) ==
                  SM8150_UFS_ERR_OUT_OF_RANGE &&
              sm8150_ufs_read_root_sectors(M1_EXPECT_UFS_ROOT_LBA_START, 0u,
                                           buffer, sizeof(buffer)) ==
                  SM8150_UFS_ERR_INVALID_ARGUMENT &&
              sm8150_ufs_read_root_sectors(M1_EXPECT_UFS_ROOT_LBA_START, 1u,
                                           NULL, sizeof(buffer)) ==
                  SM8150_UFS_ERR_INVALID_ARGUMENT &&
              sm8150_ufs_read_root_sectors(M1_EXPECT_UFS_ROOT_LBA_START, 1u,
                                           buffer, sizeof(buffer) - 1u) ==
                  SM8150_UFS_ERR_BUFFER_TOO_SMALL &&
              sm8150_ufs_read_partition((enum sm8150_ufs_partition_id)99,
                                        0u, 1u, buffer, sizeof(buffer)) ==
                  SM8150_UFS_ERR_INVALID_PARTITION &&
              env->event_count == before_events &&
              env->ufs_read_calls == before_reads,
          "rejected UFS reads must fail before backend and preserve bounds");
    check(buffer[0] == 0x11u,
          "rejected UFS reads must not modify the caller buffer");

    before_reads = env->ufs_read_calls;
    before_mounts = env->ufs_mount_calls;
    check(sm8150_ufs_write_partition(SM8150_UFS_PARTITION_ROOT,
                                     M1_EXPECT_UFS_ROOT_LBA_START, 1u,
                                     buffer, sizeof(buffer)) ==
              SM8150_UFS_ERR_WRITE_PROTECTED &&
              sm8150_ufs_write_partition(SM8150_UFS_PARTITION_BOOT, 0u, 1u,
                                         buffer, sizeof(buffer)) ==
                  SM8150_UFS_ERR_WRITE_PROTECTED &&
              env->event_count == before_events &&
              env->ufs_read_calls == before_reads &&
              env->ufs_mount_calls == before_mounts,
          "UFS write attempts must always be rejected without backend access");

    start = env->event_count;
    memset(buffer, 0, sizeof(buffer));
    before_reads = env->ufs_read_calls;
    check(sm8150_ufs_read_root_sectors(M1_EXPECT_UFS_ROOT_LBA_START, 1u,
                                       buffer, sizeof(buffer)) ==
              SM8150_UFS_OK,
          "UFS root first-sector read must succeed");
    check(env->ufs_read_calls == before_reads + 1u &&
              m1_count_events(env, start, M1_EV_UFS_READ, M1_DOMAIN_UFS) ==
                  1u,
          "UFS root read must invoke read_sectors once");
    event_index = m1_find_event_index(env, start, M1_EV_UFS_READ,
                                      M1_DOMAIN_UFS, 0u);
    check(event_index != (size_t)-1 &&
              env->events[event_index].a0 == M1_EXPECT_UFS_ROOT_LBA_START &&
              env->events[event_index].a1 == 1u &&
              env->events[event_index].a2 == M1_EXPECT_UFS_SECTOR_SIZE &&
              !env->events[event_index].failed,
          "UFS root read must pass board absolute LBA/sector/buffer to glue");
    check(buffer[0] == m1_ufs_pattern(M1_EXPECT_UFS_ROOT_LBA_START, 0u) &&
              buffer[sizeof(buffer) - 1u] ==
                  m1_ufs_pattern(M1_EXPECT_UFS_ROOT_LBA_START,
                                 sizeof(buffer) - 1u),
          "UFS root read must copy the backend sector verbatim");

    start = env->event_count;
    memset(buffer, 0, sizeof(buffer));
    check(sm8150_ufs_read_root_sectors(M1_EXPECT_UFS_ROOT_LBA_END, 1u,
                                       buffer, sizeof(buffer)) ==
              SM8150_UFS_OK,
          "UFS root last-sector read must succeed");
    event_index = m1_find_event_index(env, start, M1_EV_UFS_READ,
                                      M1_DOMAIN_UFS, 0u);
    check(event_index != (size_t)-1 &&
              env->events[event_index].a0 == M1_EXPECT_UFS_ROOT_LBA_END &&
              buffer[0] == m1_ufs_pattern(M1_EXPECT_UFS_ROOT_LBA_END, 0u),
          "UFS root read must accept the inclusive root_lba_end boundary");

    env->ufs_fail_read = true;
    start = env->event_count;
    before_reads = env->ufs_read_calls;
    check(sm8150_ufs_read_root_sectors(M1_EXPECT_UFS_ROOT_LBA_START, 1u,
                                       buffer, sizeof(buffer)) ==
              SM8150_UFS_ERR_TRANSPORT,
          "UFS read_sectors failure must propagate as TRANSPORT");
    check(env->ufs_read_calls == before_reads + 1u &&
              env->event_count == start + 1u &&
              env->events[start].failed,
          "UFS read failure must not retry or continue");
    env->ufs_fail_read = false;

    before_reads = env->ufs_read_calls;
    before_mounts = env->ufs_mount_calls;
    start = env->event_count;
    check(sm8150_ufs_mount_root_read_only() == SM8150_UFS_OK,
          "UFS read-only root mount callback success must propagate");
    check(env->ufs_mount_calls == before_mounts + 1u &&
              env->ufs_read_calls == before_reads,
          "UFS root mount must invoke glue once without custom parsing reads");
    event_index = m1_find_event_index(env, start, M1_EV_UFS_MOUNT,
                                      M1_DOMAIN_UFS, 0u);
    check(event_index != (size_t)-1 &&
              !env->events[event_index].failed &&
              env->events[event_index].a0 ==
                  M1_EXPECT_UFS_ROOT_LBA_START &&
              env->events[event_index].a1 == M1_EXPECT_UFS_ROOT_LBA_END &&
              env->events[event_index].a2 == M1_EXPECT_UFS_SECTOR_SIZE &&
              env->events[event_index].a3 ==
                  M1_EXPECT_UFS_ROOT_SIZE_BYTES &&
              env->events[event_index].aux == 1u &&
              strcmp(env->events[event_index].text, "userdata") == 0 &&
              strcmp(env->events[event_index].text2, "hfsplus") == 0,
          "UFS root mount request must carry board geometry and read_only");

    env->ufs_fail_mount = true;
    start = env->event_count;
    before_mounts = env->ufs_mount_calls;
    check(sm8150_ufs_mount_root_read_only() == SM8150_UFS_ERR_MOUNT,
          "UFS HFS+ mount failure must propagate as MOUNT");
    check(env->ufs_mount_calls == before_mounts + 1u &&
              env->event_count == start + 1u &&
              env->events[start].failed,
          "UFS mount failure must not retry");
    env->ufs_fail_mount = false;
    check(!env->log_overflow, "event log must not overflow");
}

/* ------------------------------------------------------------------------- */
/* 6. USB init failure stages (reset/clock/PHY/MMIO/timeouts).                */
/* ------------------------------------------------------------------------- */

static struct m1_env *m1_usb_fixture(void)
{
    struct m1_env *env;
    struct sm8150_clock_rpmh_backend clock_backend;

    m1_reset_modules();
    env = m1_env_reset();
    m1_usb_prepare_hw(env);
    clock_backend = m1_clock_backend(env);
    check(sm8150_clock_rpmh_init(&clock_backend) == SM8150_CLOCK_RPMH_OK,
          "USB failure fixture clock init must succeed");
    return env;
}

static void test_usb_init_failures(void)
{
    struct m1_env *env;
    struct sm8150_usb_backend usb_backend;
    uint32_t rate = 0u;
    size_t start;

    m1_reset_modules();
    env = m1_env_reset();

    check(sm8150_usb_init(NULL) == SM8150_USB_ERR_INVALID_ARGUMENT,
          "USB init NULL backend must be rejected");
    usb_backend = m1_usb_backend(env);
    {
        struct sm8150_usb_backend bad = usb_backend;

        bad.mmio_read32 = NULL;
        check(sm8150_usb_init(&bad) == SM8150_USB_ERR_INVALID_ARGUMENT,
              "USB init missing mmio_read32 must be rejected");
        bad = usb_backend;
        bad.mmio_write32 = NULL;
        check(sm8150_usb_init(&bad) == SM8150_USB_ERR_INVALID_ARGUMENT,
              "USB init missing mmio_write32 must be rejected");
        bad = usb_backend;
        bad.delay_us = NULL;
        check(sm8150_usb_init(&bad) == SM8150_USB_ERR_INVALID_ARGUMENT,
              "USB init missing delay_us must be rejected");
        bad = usb_backend;
        bad.reset_controller = NULL;
        check(sm8150_usb_init(&bad) == SM8150_USB_ERR_INVALID_ARGUMENT,
              "USB init missing reset_controller must be rejected");
        bad = usb_backend;
        bad.phy_init = NULL;
        check(sm8150_usb_init(&bad) == SM8150_USB_ERR_INVALID_ARGUMENT,
              "USB init missing phy_init must be rejected");
        bad = usb_backend;
        bad.event_buffer_dma = 0u;
        check(sm8150_usb_init(&bad) == SM8150_USB_ERR_INVALID_ARGUMENT,
              "USB init zero event-buffer DMA must be rejected");
        check(env->event_count == 0u && env->usb_reset_calls == 0u,
              "USB init argument failures must not invoke reset/MMIO");
    }

    env = m1_usb_fixture();
    usb_backend = m1_usb_backend(env);
    env->usb_fail_reset = true;
    start = env->event_count;
    check(sm8150_usb_init(&usb_backend) == SM8150_USB_ERR_RESET,
          "USB reset_controller failure must propagate as RESET");
    check(env->usb_reset_calls == 1u && env->usb_phy_calls == 0u &&
              env->event_count == start + 1u &&
              env->events[start].kind == M1_EV_USB_RESET &&
              env->events[start].failed &&
              strcmp(env->events[start].text, "GCC_USB30_PRIM_BCR") == 0 &&
              m1_count_events(env, start, M1_EV_MMIO_WRITE,
                              M1_DOMAIN_CLOCK) == 0u &&
              m1_count_events(env, start, M1_EV_MMIO_READ,
                              M1_DOMAIN_USB) == 0u,
          "USB reset failure must stop before clocks/PHY/DWC3 MMIO");
    check(sm8150_usb_dwc3_ep_enable(0u, 0u, 64u, 0u) ==
              SM8150_USB_ERR_NOT_INITIALIZED,
          "failed USB reset must leave module uninitialized");

    env = m1_usb_fixture();
    usb_backend = m1_usb_backend(env);
    env->clock_fail_write_addr = M1_EXPECT_CLOCK_GCC_BASE + 0xf038u;
    start = env->event_count;
    check(sm8150_usb_init(&usb_backend) == SM8150_USB_ERR_CLOCK,
          "USB mock_utmi rate MMIO failure must propagate as CLOCK");
    check(env->usb_reset_calls == 1u && env->usb_phy_calls == 0u &&
              m1_count_events(env, start, M1_EV_MMIO_WRITE,
                              M1_DOMAIN_CLOCK) >= 1u,
          "USB clock failure must stop before PHY and later clocks");
    for (size_t i = start; i < env->event_count; i++) {
        const struct m1_event *ev = &env->events[i];

        if (ev->kind == M1_EV_MMIO_WRITE && ev->domain == M1_DOMAIN_CLOCK) {
            check(ev->failed &&
                      ev->addr == M1_EXPECT_CLOCK_GCC_BASE + 0xf038u,
                  "USB rate failure must be the only clock write attempt");
        }
    }
    check(m1_count_events(env, start, M1_EV_MMIO_READ, M1_DOMAIN_USB) == 0u &&
              m1_count_events(env, start, M1_EV_MMIO_WRITE,
                              M1_DOMAIN_USB) == 0u,
          "USB clock failure must not touch DWC3 registers");
    check(sm8150_usb_dwc3_ep_enable(0u, 0u, 64u, 0u) ==
              SM8150_USB_ERR_NOT_INITIALIZED,
          "failed USB clock prep must leave module uninitialized");

    env = m1_usb_fixture();
    usb_backend = m1_usb_backend(env);
    env->clock_fail_write_addr = M1_EXPECT_CLOCK_GCC_BASE + 0xf010u;
    start = env->event_count;
    check(sm8150_usb_init(&usb_backend) == SM8150_USB_ERR_CLOCK,
          "USB branch clock failure must propagate as CLOCK");
    check(env->gcc[0xf078u / 4u] == 1u &&
              env->gcc[0xf010u / 4u] == 0u &&
              env->gcc[0xf07cu / 4u] == 0u &&
              env->gcc[0x8c028u / 4u] == 0u &&
              env->usb_phy_calls == 0u,
          "USB branch clock failure must stop at the failed enable");
    for (size_t i = start; i < env->event_count; i++) {
        const struct m1_event *ev = &env->events[i];

        if (ev->kind == M1_EV_MMIO_WRITE && ev->domain == M1_DOMAIN_CLOCK &&
            ev->failed) {
            check(ev->addr == M1_EXPECT_CLOCK_GCC_BASE + 0xf010u,
                  "USB branch clock failure address must be the DT second clock");
        }
    }

    env = m1_usb_fixture();
    usb_backend = m1_usb_backend(env);
    env->usb_fail_phy = true;
    start = env->event_count;
    check(sm8150_usb_init(&usb_backend) == SM8150_USB_ERR_PHY,
          "USB PHY init failure must propagate as PHY");
    check(env->usb_phy_calls == 1u &&
              m1_count_events(env, start, M1_EV_MMIO_READ,
                              M1_DOMAIN_USB) == 0u &&
              m1_count_events(env, start, M1_EV_MMIO_WRITE,
                              M1_DOMAIN_USB) == 0u,
          "USB PHY failure must stop before DWC3 MMIO validation");
    check(sm8150_usb_dwc3_ep_enable(0u, 0u, 64u, 0u) ==
              SM8150_USB_ERR_NOT_INITIALIZED,
          "failed USB PHY init must leave module uninitialized");

    env = m1_usb_fixture();
    usb_backend = m1_usb_backend(env);
    env->usb_fail_read_addr = M1_EXPECT_USB_DWC3_BASE + SM8150_USB_DWC3_GCTL;
    start = env->event_count;
    check(sm8150_usb_init(&usb_backend) == SM8150_USB_ERR_MMIO,
          "USB DWC3 MMIO read failure must propagate as MMIO");
    check(env->usb_phy_calls == 1u &&
              m1_count_events(env, start, M1_EV_MMIO_READ, M1_DOMAIN_USB) > 0u,
          "USB MMIO failure must occur after PHY/clock setup");
    check(sm8150_usb_dwc3_ep_enable(0u, 0u, 64u, 0u) ==
              SM8150_USB_ERR_NOT_INITIALIZED,
          "failed USB MMIO init must leave module uninitialized");

    env = m1_usb_fixture();
    usb_backend = m1_usb_backend(env);
    env->usb_fail_write_addr = M1_EXPECT_USB_DWC3_BASE + SM8150_USB_DWC3_GCTL;
    check(sm8150_usb_init(&usb_backend) == SM8150_USB_ERR_MMIO &&
              env->dwc3[SM8150_USB_DWC3_GCTL / 4u] == 0x00003001u,
          "USB DWC3 MMIO write failure must propagate without register write");
    check(sm8150_usb_dwc3_ep_enable(0u, 0u, 64u, 0u) ==
              SM8150_USB_ERR_NOT_INITIALIZED,
          "failed USB MMIO write init must leave module uninitialized");

    env = m1_usb_fixture();
    usb_backend = m1_usb_backend(env);
    env->dwc3[SM8150_USB_DWC3_GSNPSID / 4u] = 0x12340000u;
    check(sm8150_usb_init(&usb_backend) == SM8150_USB_ERR_UNSUPPORTED,
          "USB init must reject unknown DWC3 GSNPSID");
    env = m1_usb_fixture();
    usb_backend = m1_usb_backend(env);
    env->dwc3[SM8150_USB_DWC3_GHWPARAMS0 / 4u] = 1u;
    check(sm8150_usb_init(&usb_backend) == SM8150_USB_ERR_UNSUPPORTED,
          "USB init must reject host-only GHWPARAMS0 mode");

    env = m1_usb_fixture();
    usb_backend = m1_usb_backend(env);
    env->usb_soft_reset_stuck = true;
    start = env->event_count;
    check(sm8150_usb_init(&usb_backend) == SM8150_USB_ERR_TIMEOUT,
          "stuck USB core soft reset must timeout");
    check(env->usb_delay_calls == SM8150_USB_DWC3_SOFT_RESET_POLL_COUNT &&
              env->events[env->event_count - 1u].kind == M1_EV_DELAY &&
              env->events[env->event_count - 1u].value ==
                  SM8150_USB_DWC3_SOFT_RESET_DELAY_US,
          "soft reset timeout must honor the pinned poll count/delay");
    check(env->event_count - start >
              SM8150_USB_DWC3_SOFT_RESET_POLL_COUNT,
          "soft reset timeout must poll and delay at the pinned bounds");

    env = m1_usb_fixture();
    usb_backend = m1_usb_backend(env);
    env->usb_soft_reset_stuck = true;
    env->usb_fail_delay_at = 1u;
    check(sm8150_usb_init(&usb_backend) == SM8150_USB_ERR_DELAY &&
              env->usb_delay_calls == 1u,
          "USB delay failure during soft reset must propagate as DELAY");

    env = m1_usb_fixture();
    usb_backend = m1_usb_backend(env);
    env->usb_ep_cmd_status = 1u;
    check(sm8150_usb_init(&usb_backend) == SM8150_USB_ERR_ENDPOINT,
          "USB endpoint command error status must propagate as ENDPOINT");
    check(sm8150_usb_dwc3_ep_enable(0u, 0u, 64u, 0u) ==
              SM8150_USB_ERR_NOT_INITIALIZED,
          "failed USB endpoint command init must leave module uninitialized");

    env = m1_usb_fixture();
    usb_backend = m1_usb_backend(env);
    start = env->event_count;
    check(sm8150_usb_prepare_clocks() == SM8150_USB_OK,
          "standalone sm8150_usb_prepare_clocks must succeed with clock init");
    check(m1_clock_writes_match(env, start, m1_expected_usb_clock_writes,
                                sizeof(m1_expected_usb_clock_writes) /
                                    sizeof(m1_expected_usb_clock_writes[0])),
          "standalone USB clock prep must match board rates/order");
    check(sm8150_clock_get_rate(SM8150_CLOCK_GCC_USB30_PRIM_MOCK_UTMI,
                                &rate) == SM8150_CLOCK_RPMH_OK &&
              rate == 19200000u,
          "USB mock_utmi rate must read back as board assigned rate");
    check(sm8150_clock_get_rate(SM8150_CLOCK_GCC_USB30_PRIM_MASTER, &rate) ==
              SM8150_CLOCK_RPMH_OK &&
              rate == 200000000u,
          "USB master rate must read back as board assigned rate");
    (void)rate;
    check(!env->log_overflow, "event log must not overflow");
}

/* ------------------------------------------------------------------------- */
/* 7. USB CDC-ECM state and UDP 5140 log frame boundaries/checksums.          */
/* ------------------------------------------------------------------------- */

static void test_usb_ecm_log_frames(void)
{
    struct sm8150_usb_ecm_identity identity = m1_ecm_identity();
    struct sm8150_usb_ecm_identity bad_identity;
    struct sm8150_usb_ecm_state ecm;
    struct sm8150_usb_ecm_state filtered;
    struct sm8150_usb_ctrlrequest request;
    struct sm8150_usb_log_config log_config;
    struct sm8150_usb_log_config bad_config;
    static uint8_t payload[M1_EXPECT_USB_LOG_MAX_PAYLOAD];
    static uint8_t parsed[M1_EXPECT_USB_LOG_MAX_PAYLOAD];
    static uint8_t frame[M1_EXPECT_USB_LOG_MAX_FRAME + 16u];
    static uint8_t sentinel[M1_EXPECT_USB_LOG_MAX_FRAME + 16u];
    static uint8_t out[M1_EXPECT_USB_LOG_MAX_FRAME + 16u];
    uint8_t descriptor[128];
    uint8_t small_frame[520];
    uint8_t small_out[520];
    size_t out_len = 0u;
    size_t parsed_len = 0u;
    size_t index;
    uint8_t alt = 0xffu;
    bool needs_zlp = false;

    memset(payload, 0, sizeof(payload));
    for (index = 0u; index < sizeof(payload); index++) {
        payload[index] = (uint8_t)((index * 37u) + 11u);
    }
    memset(&ecm, 0, sizeof(ecm));
    memset(&bad_identity, 0, sizeof(bad_identity));

    check(sm8150_usb_ecm_init(NULL, &identity) ==
              SM8150_USB_ERR_INVALID_ARGUMENT,
          "ECM init NULL state must be rejected");
    check(sm8150_usb_ecm_init(&ecm, NULL) == SM8150_USB_ERR_INVALID_ARGUMENT,
          "ECM init NULL identity must be rejected");
    bad_identity = identity;
    bad_identity.bcd_usb = 0x0210u;
    check(sm8150_usb_ecm_init(&ecm, &bad_identity) ==
              SM8150_USB_ERR_INVALID_CONFIG &&
              !ecm.initialized,
          "ECM init must reject non-USB2.0 bcdUSB without initializing");
    bad_identity = identity;
    bad_identity.i_mac = 0u;
    check(sm8150_usb_ecm_init(&ecm, &bad_identity) ==
              SM8150_USB_ERR_INVALID_CONFIG,
          "ECM init must require a MAC string index");
    bad_identity = identity;
    bad_identity.config_attributes = 0u;
    check(sm8150_usb_ecm_init(&ecm, &bad_identity) ==
              SM8150_USB_ERR_INVALID_CONFIG,
          "ECM init must require config attributes bit 7");
    bad_identity = identity;
    memset(bad_identity.mac, 0, sizeof(bad_identity.mac));
    check(sm8150_usb_ecm_init(&ecm, &bad_identity) ==
              SM8150_USB_ERR_INVALID_CONFIG,
          "ECM init must reject all-zero MAC");
    bad_identity = identity;
    bad_identity.mac[0] = 0x01u;
    check(sm8150_usb_ecm_init(&ecm, &bad_identity) ==
              SM8150_USB_ERR_INVALID_CONFIG,
          "ECM init must reject multicast MAC");

    check(sm8150_usb_ecm_init(&ecm, &identity) == SM8150_USB_OK &&
              ecm.initialized && !ecm.configured &&
              ecm.data_alt == 0u && ecm.notify_stage == 0u &&
              ecm.packet_filter == SM8150_USB_ECM_DEFAULT_PACKET_FILTER,
          "ECM init with valid identity must initialize default state");
    check(sm8150_usb_ecm_set_configuration(&ecm, 1u) == SM8150_USB_OK &&
              ecm.configured,
          "ECM set_configuration(1) must mark configured");
    check(sm8150_usb_ecm_set_configuration(&ecm, 2u) ==
              SM8150_USB_ERR_INVALID_ARGUMENT &&
              ecm.configured,
          "ECM set_configuration must reject unknown configuration value");
    check(sm8150_usb_ecm_set_interface(&ecm, SM8150_USB_ECM_CONTROL_INTERFACE,
                                       1u) ==
              SM8150_USB_ERR_INVALID_ARGUMENT &&
              sm8150_usb_ecm_set_interface(&ecm,
                                          SM8150_USB_ECM_DATA_INTERFACE, 2u) ==
                  SM8150_USB_ERR_INVALID_ARGUMENT &&
              sm8150_usb_ecm_set_interface(&ecm, 2u,
                                          SM8150_USB_ECM_DATA_ALT_ACTIVE) ==
                  SM8150_USB_ERR_INVALID_ARGUMENT,
          "ECM set_interface must reject invalid interface/alt values");
    check(sm8150_usb_ecm_set_interface(&ecm, SM8150_USB_ECM_DATA_INTERFACE,
                                       SM8150_USB_ECM_DATA_ALT_ACTIVE) ==
              SM8150_USB_OK &&
              ecm.data_alt == SM8150_USB_ECM_DATA_ALT_ACTIVE &&
              ecm.notify_stage == 1u,
          "ECM data interface altsetting 1 must activate data path");
    check(sm8150_usb_ecm_get_interface(&ecm,
                                       SM8150_USB_ECM_DATA_INTERFACE,
                                       &alt) == SM8150_USB_OK &&
              alt == SM8150_USB_ECM_DATA_ALT_ACTIVE,
          "ECM get_interface must report active data alt");

    memset(&request, 0, sizeof(request));
    request.bm_request_type = SM8150_USB_ECM_REQ_TYPE_CLASS_INTERFACE_OUT;
    request.b_request = SM8150_USB_ECM_SET_ETHERNET_PACKET_FILTER;
    request.w_value = 0x0cu;
    request.w_index = SM8150_USB_ECM_CONTROL_INTERFACE;
    request.w_length = 0u;
    out_len = 0xdeadbeefu;
    check(sm8150_usb_ecm_handle_class_request(&ecm, &request, out,
                                              sizeof(out), &out_len) ==
              SM8150_USB_OK &&
              ecm.packet_filter == 0x0cu && out_len == 0u,
          "ECM SET_ETHERNET_PACKET_FILTER class request must update filter");
    request.w_length = 1u;
    check(sm8150_usb_ecm_handle_class_request(&ecm, &request, out,
                                              sizeof(out), &out_len) ==
              SM8150_USB_ERR_UNSUPPORTED &&
              ecm.packet_filter == 0x0cu,
          "ECM class request with payload length must be rejected unchanged");

    check(sm8150_usb_ecm_queue_notify(&ecm, true) == SM8150_USB_OK &&
              ecm.notify_stage == 1u,
          "ECM queue_notify must stage network connection notification");
    memset(out, 0, 16u);
    check(sm8150_usb_ecm_next_notify(&ecm, out, sizeof(out), &out_len) ==
              SM8150_USB_OK &&
              out_len == SM8150_USB_ECM_NOTIFY_CONNECT_SIZE &&
              out[0] == SM8150_USB_ECM_NOTIFY_REQUEST_TYPE &&
              out[1] == SM8150_USB_ECM_NOTIFY_NETWORK_CONNECTION &&
              m1_get_le16(out + 2u) == 1u &&
              m1_get_le16(out + 4u) == SM8150_USB_ECM_CONTROL_INTERFACE &&
              ecm.notify_stage == 2u,
          "ECM connect notification must encode network connection state");
    memset(out, 0, 16u);
    check(sm8150_usb_ecm_next_notify(&ecm, out, sizeof(out), &out_len) ==
              SM8150_USB_OK &&
              out_len == SM8150_USB_ECM_NOTIFY_SPEED_SIZE &&
              out[0] == SM8150_USB_ECM_NOTIFY_REQUEST_TYPE &&
              out[1] == SM8150_USB_ECM_NOTIFY_SPEED_CHANGE &&
              m1_get_le32(out + 8u) == SM8150_USB_ECM_HS_BITRATE_BPS &&
              m1_get_le32(out + 12u) == SM8150_USB_ECM_HS_BITRATE_BPS &&
              ecm.notify_stage == 0u,
          "ECM speed-change notification must encode HS bitrate pair");
    check(sm8150_usb_ecm_next_notify(&ecm, out, sizeof(out), &out_len) ==
              SM8150_USB_ERR_NO_DATA,
          "ECM next_notify must return NO_DATA when no notification is staged");

    memset(descriptor, 0, sizeof(descriptor));
    out_len = 0u;
    check(sm8150_usb_build_device_descriptor(&identity, descriptor,
                                             sizeof(descriptor),
                                             &out_len) == SM8150_USB_OK &&
              out_len == SM8150_USB_ECM_DEVICE_DESC_SIZE &&
              descriptor[0] == 18u && descriptor[1] == 0x01u &&
              m1_get_le16(descriptor + 2u) == SM8150_USB_ECM_BCD_USB &&
              descriptor[7] == 64u &&
              m1_get_le16(descriptor + 8u) == identity.id_vendor &&
              m1_get_le16(descriptor + 10u) == identity.id_product,
          "ECM device descriptor must use board/identity fields and HS EP0");
    out_len = 0u;
    check(sm8150_usb_build_config_descriptor(&identity, descriptor,
                                             sizeof(descriptor),
                                             &out_len) == SM8150_USB_OK &&
              out_len == SM8150_USB_ECM_CONFIG_DESC_SIZE &&
              m1_get_le16(descriptor + 2u) ==
                  SM8150_USB_ECM_CONFIG_DESC_SIZE &&
              descriptor[4] == SM8150_USB_ECM_INTERFACE_COUNT &&
              descriptor[5] == SM8150_USB_ECM_CONFIGURATION_VALUE &&
              m1_get_le16(descriptor + 44u) ==
                  SM8150_USB_ECM_ETH_MAX_SEGMENT,
          "ECM configuration descriptor must expose CDC-ECM HS layout");
    out_len = 0u;
    check(sm8150_usb_ecm_mac_string_descriptor(&identity, descriptor,
                                               sizeof(descriptor),
                                               &out_len) == SM8150_USB_OK &&
              out_len == SM8150_USB_ECM_MAC_STRING_DESC_SIZE &&
              descriptor[0] == 26u && descriptor[1] == 0x03u &&
              descriptor[2] == '0' && descriptor[4] == '2',
          "ECM MAC string descriptor must format the runtime MAC");

    memset(&filtered, 0, sizeof(filtered));
    check(sm8150_usb_ecm_init(&filtered, &identity) == SM8150_USB_OK &&
              sm8150_usb_ecm_set_configuration(&filtered, 1u) ==
                  SM8150_USB_OK &&
              sm8150_usb_ecm_set_interface(
                  &filtered, SM8150_USB_ECM_DATA_INTERFACE,
                  SM8150_USB_ECM_DATA_ALT_ACTIVE) == SM8150_USB_OK,
          "ECM filter fixture setup must succeed");
    for (index = 0u; index < 14u; index++) {
        small_frame[index] = (uint8_t)(0xfc + index);
    }
    {
        struct sm8150_usb_ecm_state fresh;
        struct sm8150_usb_ecm_state unconfigured;

        memset(&fresh, 0, sizeof(fresh));
        memset(&unconfigured, 0, sizeof(unconfigured));
        check(sm8150_usb_ecm_init(&unconfigured, &identity) == SM8150_USB_OK,
              "ECM unconfigured state fixture init must succeed");
        check(sm8150_usb_ecm_tx_prepare(&fresh, small_frame, 14u, 64u, true,
                                        small_out, sizeof(small_out),
                                        &out_len, &needs_zlp) ==
                  SM8150_USB_ERR_NOT_INITIALIZED,
              "ECM TX before ECM init must return NOT_INITIALIZED");
        check(sm8150_usb_ecm_tx_prepare(&unconfigured, small_frame, 14u, 64u,
                                        true, small_out, sizeof(small_out),
                                        &out_len, &needs_zlp) ==
                  SM8150_USB_ERR_INVALID_STATE,
              "ECM TX before configuration must return INVALID_STATE");
    }
    memset(small_out, 0xa5, sizeof(small_out));
    check(sm8150_usb_ecm_tx_prepare(&filtered, small_frame, 13u, 64u, true,
                                    small_out, sizeof(small_out), &out_len,
                                    &needs_zlp) ==
              SM8150_USB_ERR_FRAME_TOO_SHORT,
          "ECM TX must reject frames shorter than Ethernet header");
    check(sm8150_usb_ecm_tx_prepare(&filtered, small_frame,
                                    SM8150_USB_ECM_FRAME_MAX + 1u, 512u,
                                    true, small_out, sizeof(small_out),
                                    &out_len, &needs_zlp) ==
              SM8150_USB_ERR_FRAME_TOO_LONG,
          "ECM TX must reject frames longer than ETH_FRAME_LEN");
    check(sm8150_usb_ecm_tx_prepare(&filtered, small_frame, 14u, 0u, true,
                                    small_out, sizeof(small_out), &out_len,
                                    &needs_zlp) ==
              SM8150_USB_ERR_INVALID_ARGUMENT,
          "ECM TX must reject zero max-packet-size");
    memset(small_out, 0xa5, sizeof(small_out));
    check(sm8150_usb_ecm_tx_prepare(&filtered, small_frame, 14u, 64u, true,
                                    small_out, 13u, &out_len, &needs_zlp) ==
              SM8150_USB_ERR_BUFFER_TOO_SMALL &&
              small_out[0] == 0xa5u,
          "ECM TX buffer failure must not modify output");
    check(sm8150_usb_ecm_tx_prepare(&filtered, small_frame, 14u, 64u, true,
                                    small_out, sizeof(small_out), &out_len,
                                    &needs_zlp) == SM8150_USB_OK &&
              out_len == 14u && !needs_zlp &&
              memcmp(small_out, small_frame, 14u) == 0,
          "ECM TX must copy a minimum Ethernet frame without ZLP");
    memset(small_frame, 0x5a, sizeof(small_frame));
    memset(small_out, 0xa5, sizeof(small_out));
    check(sm8150_usb_ecm_tx_prepare(&filtered, small_frame, 512u, 512u, true,
                                    small_out, sizeof(small_out), &out_len,
                                    &needs_zlp) == SM8150_USB_OK &&
              out_len == 512u && needs_zlp &&
              memcmp(small_out, small_frame, 512u) == 0,
          "ECM TX exact max-packet multiple must request a ZLP");
    memset(small_out, 0xa5, sizeof(small_out));
    check(sm8150_usb_ecm_tx_prepare(&filtered, small_frame, 512u, 512u,
                                    false, small_out, sizeof(small_out),
                                    &out_len, &needs_zlp) == SM8150_USB_OK &&
              out_len == 513u && !needs_zlp && small_out[512] == 0u,
          "ECM TX without ZLP support must append a zero pad byte");
    memset(small_out, 0xa5, sizeof(small_out));
    check(sm8150_usb_ecm_tx_prepare(&filtered, small_frame, 512u, 512u,
                                    false, small_out, 512u, &out_len,
                                    &needs_zlp) ==
              SM8150_USB_ERR_BUFFER_TOO_SMALL &&
              small_out[0] == 0xa5u,
          "ECM TX must account for the pad byte in capacity checks");
    filtered.packet_filter = SM8150_USB_ECM_PACKET_TYPE_BROADCAST;
    memset(small_frame, 0xff, 6u);
    for (index = 6u; index < 14u; index++) {
        small_frame[index] = 0u;
    }
    check(sm8150_usb_ecm_tx_prepare(&filtered, small_frame, 14u, 64u, true,
                                    small_out, sizeof(small_out), &out_len,
                                    &needs_zlp) == SM8150_USB_OK,
          "ECM TX filter must pass broadcast frames when broadcast is enabled");
    filtered.packet_filter = SM8150_USB_ECM_PACKET_TYPE_DIRECTED;
    check(sm8150_usb_ecm_tx_prepare(&filtered, small_frame, 14u, 64u, true,
                                    small_out, sizeof(small_out), &out_len,
                                    &needs_zlp) == SM8150_USB_ERR_FILTERED,
          "ECM TX filter must drop broadcast frames when not allowed");
    memset(small_frame, 0x01, 6u);
    check(sm8150_usb_ecm_tx_prepare(&filtered, small_frame, 14u, 64u, true,
                                    small_out, sizeof(small_out), &out_len,
                                    &needs_zlp) == SM8150_USB_ERR_FILTERED,
          "ECM TX filter must drop multicast frames when not allowed");
    filtered.packet_filter = SM8150_USB_ECM_PACKET_TYPE_ALL_MULTICAST;
    check(sm8150_usb_ecm_tx_prepare(&filtered, small_frame, 14u, 64u, true,
                                    small_out, sizeof(small_out), &out_len,
                                    &needs_zlp) == SM8150_USB_OK,
          "ECM TX filter must pass multicast when all-multicast is enabled");

    memset(out, 0xa5, 16u);
    check(sm8150_usb_ecm_rx_frame(&filtered, small_frame, 13u, out, 16u,
                                  &out_len) == SM8150_USB_ERR_FRAME_TOO_SHORT &&
              out[0] == 0xa5u,
          "ECM RX must reject short frames without modifying output");
    check(sm8150_usb_ecm_rx_frame(&filtered, small_frame,
                                  SM8150_USB_ECM_FRAME_MAX + 1u, out, 16u,
                                  &out_len) == SM8150_USB_ERR_FRAME_TOO_LONG,
          "ECM RX must reject oversized frames");
    memset(out, 0xa5, 16u);
    check(sm8150_usb_ecm_rx_frame(&filtered, small_frame, 14u, out, 13u,
                                  &out_len) ==
              SM8150_USB_ERR_BUFFER_TOO_SMALL &&
              out[0] == 0xa5u,
          "ECM RX capacity failure must not modify output");
    check(sm8150_usb_ecm_rx_frame(&filtered, small_frame, 14u, out, 16u,
                                  &out_len) == SM8150_USB_OK &&
              out_len == 14u && memcmp(out, small_frame, 14u) == 0,
          "ECM RX must copy a valid Ethernet frame verbatim");

    check(sm8150_usb_log_default_config(NULL, m1_host_mac, &log_config) ==
              SM8150_USB_ERR_INVALID_ARGUMENT,
          "USB log default config must reject NULL source MAC");
    {
        uint8_t zero_mac[6] = {0u, 0u, 0u, 0u, 0u, 0u};
        uint8_t multicast_mac[6] = {0x01u, 0u, 0u, 0u, 0u, 0x01u};

        check(sm8150_usb_log_default_config(zero_mac, m1_host_mac,
                                            &log_config) ==
                  SM8150_USB_ERR_INVALID_CONFIG &&
                  sm8150_usb_log_default_config(m1_device_mac,
                                                multicast_mac,
                                                &log_config) ==
                      SM8150_USB_ERR_INVALID_CONFIG,
              "USB log default config must require valid unicast MACs");
    }
    check(sm8150_usb_log_default_config(m1_device_mac, m1_host_mac,
                                        &log_config) == SM8150_USB_OK &&
              log_config.src_ipv4 == M1_EXPECT_USB_DEVICE_IPV4 &&
              log_config.dst_ipv4 == M1_EXPECT_USB_HOST_IPV4 &&
              log_config.src_port == M1_EXPECT_USB_LOG_PORT &&
              log_config.dst_port == M1_EXPECT_USB_LOG_PORT &&
              log_config.ttl == 64u && log_config.ip_id == 0u &&
              memcmp(log_config.src_mac, m1_device_mac, 6u) == 0 &&
              memcmp(log_config.dst_mac, m1_host_mac, 6u) == 0,
          "USB log default config must use board device->host IP/port facts");

    memset(frame, 0xa5, sizeof(frame));
    memset(sentinel, 0xa5, sizeof(sentinel));
    out_len = 0u;
    check(sm8150_usb_log_build_frame(&log_config, payload, 0u, frame,
                                     sizeof(frame), &out_len) ==
              SM8150_USB_ERR_INVALID_ARGUMENT &&
              memcmp(frame, sentinel, sizeof(frame)) == 0,
          "log frame build must reject zero-length payload without write");
    check(sm8150_usb_log_build_frame(&log_config, payload,
                                     M1_EXPECT_USB_LOG_MAX_PAYLOAD + 1u,
                                     frame, sizeof(frame), &out_len) ==
              SM8150_USB_ERR_FRAME_TOO_LONG &&
              memcmp(frame, sentinel, sizeof(frame)) == 0,
          "log frame build must reject payloads above 1472 bytes");
    check(sm8150_usb_log_build_frame(&log_config, payload, 1u, frame,
                                     SM8150_USB_LOG_FRAME_OVERHEAD - 1u,
                                     &out_len) ==
              SM8150_USB_ERR_BUFFER_TOO_SMALL &&
              memcmp(frame, sentinel, sizeof(frame)) == 0,
          "log frame build must check capacity before writing");
    check(sm8150_usb_log_build_frame(&log_config, payload, 1u, frame,
                                     sizeof(frame), &out_len) ==
              SM8150_USB_OK &&
              out_len == SM8150_USB_LOG_FRAME_OVERHEAD + 1u,
          "log frame build must accept the minimum 1-byte payload");
    memset(frame, 0xa5, sizeof(frame));
    out_len = 0u;
    check(sm8150_usb_log_build_frame(&log_config, payload,
                                     M1_EXPECT_USB_LOG_MAX_PAYLOAD, frame,
                                     sizeof(frame), &out_len) ==
              SM8150_USB_OK &&
              out_len == M1_EXPECT_USB_LOG_MAX_FRAME,
          "log frame build must accept the 1472-byte maximum payload");
    check(out_len == 1514u &&
              memcmp(frame, m1_host_mac, 6u) == 0 &&
              memcmp(frame + 6u, m1_device_mac, 6u) == 0 &&
              m1_get_be16(frame + 12u) == SM8150_USB_LOG_ETH_TYPE_IPV4 &&
              frame[14] == 0x45u &&
              m1_get_be16(frame + 16u) ==
                  SM8150_USB_LOG_IPV4_HEADER_SIZE +
                      SM8150_USB_LOG_UDP_HEADER_SIZE +
                      M1_EXPECT_USB_LOG_MAX_PAYLOAD &&
              m1_get_be16(frame + 18u) == 0u &&
              frame[22] == 64u &&
              frame[23] == SM8150_USB_LOG_IP_PROTOCOL_UDP &&
              m1_get_be32(frame + 26u) == M1_EXPECT_USB_DEVICE_IPV4 &&
              m1_get_be32(frame + 30u) == M1_EXPECT_USB_HOST_IPV4 &&
              m1_get_be16(frame + 34u) == M1_EXPECT_USB_LOG_PORT &&
              m1_get_be16(frame + 36u) == M1_EXPECT_USB_LOG_PORT &&
              m1_get_be16(frame + 38u) ==
                  SM8150_USB_LOG_UDP_HEADER_SIZE +
                      M1_EXPECT_USB_LOG_MAX_PAYLOAD &&
              memcmp(frame + SM8150_USB_LOG_FRAME_OVERHEAD, payload,
                     M1_EXPECT_USB_LOG_MAX_PAYLOAD) == 0,
          "maximum log frame headers/fields must match board network facts");

    memset(parsed, 0xa5, sizeof(parsed));
    parsed_len = 0u;
    check(sm8150_usb_log_parse_frame(frame, out_len,
                                     M1_EXPECT_USB_HOST_IPV4,
                                     M1_EXPECT_USB_LOG_PORT, parsed,
                                     sizeof(parsed), &parsed_len) ==
              SM8150_USB_OK &&
              parsed_len == M1_EXPECT_USB_LOG_MAX_PAYLOAD &&
              memcmp(parsed, payload, sizeof(payload)) == 0,
          "log frame parse must roundtrip the maximum payload");
    memset(parsed, 0xa5, sizeof(parsed));
    parsed_len = 0u;
    check(sm8150_usb_log_parse_frame(frame, out_len,
                                     M1_EXPECT_USB_DEVICE_IPV4,
                                     M1_EXPECT_USB_LOG_PORT, parsed,
                                     sizeof(parsed), &parsed_len) ==
              SM8150_USB_ERR_PROTOCOL &&
              parsed[0] == 0xa5u,
          "log frame parse must reject wrong destination IPv4 unchanged");
    check(sm8150_usb_log_parse_frame(frame, out_len,
                                     M1_EXPECT_USB_HOST_IPV4,
                                     M1_EXPECT_USB_LOG_PORT + 1u, parsed,
                                     sizeof(parsed), &parsed_len) ==
              SM8150_USB_ERR_PROTOCOL,
          "log frame parse must reject wrong destination UDP port");
    check(sm8150_usb_log_parse_frame(frame, out_len - 1u,
                                     M1_EXPECT_USB_HOST_IPV4,
                                     M1_EXPECT_USB_LOG_PORT, parsed,
                                     sizeof(parsed), &parsed_len) ==
              SM8150_USB_ERR_TRUNCATED &&
              parsed[0] == 0xa5u,
          "log frame parse must reject truncated frames unchanged");
    check(sm8150_usb_log_parse_frame(frame,
                                     SM8150_USB_LOG_FRAME_OVERHEAD - 1u,
                                     M1_EXPECT_USB_HOST_IPV4,
                                     M1_EXPECT_USB_LOG_PORT, parsed,
                                     sizeof(parsed), &parsed_len) ==
              SM8150_USB_ERR_FRAME_TOO_SHORT &&
              sm8150_usb_log_parse_frame(frame,
                                         M1_EXPECT_USB_LOG_MAX_FRAME + 1u,
                                         M1_EXPECT_USB_HOST_IPV4,
                                         M1_EXPECT_USB_LOG_PORT, parsed,
                                         sizeof(parsed), &parsed_len) ==
                  SM8150_USB_ERR_FRAME_TOO_LONG,
          "log frame parse must enforce frame length bounds");
    memset(parsed, 0xa5, sizeof(parsed));
    check(sm8150_usb_log_parse_frame(frame, out_len,
                                     M1_EXPECT_USB_HOST_IPV4,
                                     M1_EXPECT_USB_LOG_PORT, parsed,
                                     M1_EXPECT_USB_LOG_MAX_PAYLOAD - 1u,
                                     &parsed_len) ==
              SM8150_USB_ERR_BUFFER_TOO_SMALL &&
              parsed[0] == 0xa5u,
          "log frame parse capacity failure must not modify output");
    check(sm8150_usb_log_parse_frame(frame, out_len,
                                     M1_EXPECT_USB_HOST_IPV4,
                                     M1_EXPECT_USB_LOG_PORT, NULL,
                                     sizeof(parsed), &parsed_len) ==
              SM8150_USB_ERR_INVALID_ARGUMENT,
          "log frame parse must reject NULL payload output");

    frame[24] ^= 0xffu;
    check(sm8150_usb_log_parse_frame(frame, out_len,
                                     M1_EXPECT_USB_HOST_IPV4,
                                     M1_EXPECT_USB_LOG_PORT, parsed,
                                     sizeof(parsed), &parsed_len) ==
              SM8150_USB_ERR_CHECKSUM,
          "log frame parse must reject a corrupted IPv4 checksum");
    frame[24] ^= 0xffu;
    frame[40] ^= 0xffu;
    check(sm8150_usb_log_parse_frame(frame, out_len,
                                     M1_EXPECT_USB_HOST_IPV4,
                                     M1_EXPECT_USB_LOG_PORT, parsed,
                                     sizeof(parsed), &parsed_len) ==
              SM8150_USB_ERR_CHECKSUM,
          "log frame parse must reject a corrupted UDP checksum");
    frame[40] ^= 0xffu;
    frame[12] ^= 0x01u;
    check(sm8150_usb_log_parse_frame(frame, out_len,
                                     M1_EXPECT_USB_HOST_IPV4,
                                     M1_EXPECT_USB_LOG_PORT, parsed,
                                     sizeof(parsed), &parsed_len) ==
              SM8150_USB_ERR_PROTOCOL,
          "log frame parse must reject a non-IPv4 ethertype");
    frame[12] ^= 0x01u;

    memset(&bad_config, 0, sizeof(bad_config));
    bad_config = log_config;
    bad_config.dst_port = 0u;
    check(sm8150_usb_log_build_frame(&bad_config, payload, 1u, frame,
                                     sizeof(frame), &out_len) ==
              SM8150_USB_ERR_INVALID_CONFIG,
          "log frame build must reject a zero destination port");
    bad_config = log_config;
    bad_config.ttl = 0u;
    check(sm8150_usb_log_build_frame(&bad_config, payload, 1u, frame,
                                     sizeof(frame), &out_len) ==
              SM8150_USB_ERR_INVALID_CONFIG,
          "log frame build must reject a zero TTL");
    bad_config = log_config;
    bad_config.dst_ipv4 = bad_config.src_ipv4;
    check(sm8150_usb_log_build_frame(&bad_config, payload, 1u, frame,
                                     sizeof(frame), &out_len) ==
              SM8150_USB_ERR_INVALID_CONFIG,
          "log frame build must reject equal source/destination IPv4");

    memset(out, 0, sizeof(out));
    check(sm8150_usb_log_build_frame(&log_config, payload,
                                     M1_EXPECT_USB_LOG_MAX_PAYLOAD, frame,
                                     sizeof(frame), &out_len) ==
              SM8150_USB_OK,
          "log frame rebuild for ECM TX must succeed");
    out_len = 0u;
    needs_zlp = false;
    check(sm8150_usb_ecm_tx_prepare(&ecm, frame,
                                    M1_EXPECT_USB_LOG_MAX_FRAME, 512u, true,
                                    out, sizeof(out), &out_len,
                                    &needs_zlp) == SM8150_USB_OK &&
              out_len == M1_EXPECT_USB_LOG_MAX_FRAME && !needs_zlp &&
              memcmp(out, frame, M1_EXPECT_USB_LOG_MAX_FRAME) == 0,
          "ECM TX must carry a maximum-size log frame unmodified");
    check(sm8150_usb_ecm_tx_prepare(&ecm, frame, 1514u, 512u, true, NULL,
                                    sizeof(out), &out_len, &needs_zlp) ==
              SM8150_USB_ERR_INVALID_ARGUMENT,
          "ECM TX must reject NULL frame/output pointers");
}

/* ------------------------------------------------------------------------- */
/* 8. Full M1 sequence plus integrated RPMh recovery and power trigger tests. */
/* ------------------------------------------------------------------------- */

static void test_full_m1_bringup_sequence(void)
{
    struct m1_env *env;
    struct sm8150_clock_rpmh_backend clock_backend;
    struct platform_backend platform_backend;
    struct sm8150_cpu_backend cpu_backend;
    struct sm8150_ufs_backend ufs_backend;
    struct sm8150_usb_backend usb_backend;
    struct sm8150_usb_ecm_identity identity = m1_ecm_identity();
    struct sm8150_usb_ecm_state ecm;
    struct sm8150_usb_log_config log_config;
    const struct sm8150_usb_config *usb_config;
    static const uint8_t expected_spmi_rev[1] = {M1_TEST_PON_REV};
    static const uint8_t expected_rtc_old[1] = {0x00u};
    static const uint8_t expected_rtc_new[1] = {0x80u};
    uint8_t root_buffer[M1_EXPECT_UFS_SECTOR_SIZE];
    uint8_t descriptor[128];
    uint8_t notify[16];
    uint8_t frame[1600];
    uint8_t parsed[64];
    uint8_t tx[1600];
    static const char log_message[] = "raphael-ios18 m1 bringup log frame";
    uint32_t seconds = 0u;
    uint32_t version = 0u;
    uint32_t mask = 0u;
    uint32_t rate = 0u;
    size_t desc_len = 0u;
    size_t frame_len = 0u;
    size_t parsed_len = 0u;
    size_t tx_len = 0u;
    size_t start;
    size_t phase_platform;
    size_t phase_cpu;
    size_t phase_cpuss;
    size_t phase_ufs_controller;
    size_t phase_ufs_clocks;
    size_t phase_read;
    size_t phase_mount;
    size_t phase_usb;
    long idx_a;
    long idx_b;
    bool needs_zlp = false;
    const struct m1_event *ev;

    m1_reset_modules();
    env = m1_env_reset();
    m1_usb_prepare_hw(env);
    clock_backend = m1_clock_backend(env);
    platform_backend = m1_platform_backend(env);
    cpu_backend = m1_cpu_backend(env);
    ufs_backend = m1_ufs_backend(env);
    usb_backend = m1_usb_backend(env);

    /* 1. clock-rpmh init. */
    start = env->event_count;
    check(sm8150_clock_rpmh_init(&clock_backend) == SM8150_CLOCK_RPMH_OK,
          "M1 sequence: clock-rpmh init must succeed");
    check(env->event_count == start && env->rpmh_calls == 0u,
          "M1 sequence: clock init must not touch MMIO/RPMh");
    check(sm8150_clock_get_rate(SM8150_CLOCK_RPMH_CXO, &rate) ==
              SM8150_CLOCK_RPMH_OK &&
              rate == M1_EXPECT_RPMH_CXO_HZ,
          "M1 sequence: clock init must expose board-derived CXO rate");

    /* 2. platform init (PON/RTC) and RTC read. */
    phase_platform = env->event_count;
    check(platform_init(&platform_backend) == PLATFORM_OK,
          "M1 sequence: platform init must succeed");
    check(env->event_count == phase_platform + 3u &&
              m1_spmi_event_is(&env->events[phase_platform],
                               M1_EV_SPMI_READ,
                               PLATFORM_SPMI_CMD_EXT_READL,
                               PLATFORM_PM8150_USID,
                               M1_EXPECT_PON_REV2_ADDR, expected_spmi_rev,
                               1u) &&
              m1_spmi_event_is(&env->events[phase_platform + 1u],
                               M1_EV_SPMI_READ,
                               PLATFORM_SPMI_CMD_EXT_READL,
                               PLATFORM_PM8150_USID,
                               M1_EXPECT_RTC_CTRL_ADDR, expected_rtc_old,
                               1u) &&
              m1_spmi_event_is(&env->events[phase_platform + 2u],
                               M1_EV_SPMI_WRITE,
                               PLATFORM_SPMI_CMD_EXT_WRITEL,
                               PLATFORM_PM8150_USID,
                               M1_EXPECT_RTC_CTRL_ADDR, expected_rtc_new,
                               1u),
          "M1 sequence: platform init must probe PON revision and enable RTC");
    check(platform_rtc_get(&seconds) == PLATFORM_OK &&
              seconds == M1_TEST_RTC_SECONDS,
          "M1 sequence: platform RTC read must return board RTC seconds");
    check(env->event_count == phase_platform + 5u,
          "M1 sequence: RTC read must perform bulk + LSB reads only");

    /* 3. CPU init/version/topology and CPUSS clocks. */
    phase_cpu = env->event_count;
    check(sm8150_cpu_init(&cpu_backend) == SM8150_CPU_OK,
          "M1 sequence: CPU init must succeed after platform/clock init");
    check(env->event_count == phase_cpu + 1u &&
              m1_psci_event_is(&env->events[phase_cpu],
                               SM8150_PSCI_FN_VERSION, 0u, 0u, 0u,
                               M1_TEST_PSCI_VERSION),
          "M1 sequence: CPU init must issue only PSCI_VERSION");
    check(sm8150_cpu_psci_version(&version) == SM8150_CPU_OK &&
              version == M1_TEST_PSCI_VERSION &&
              sm8150_cpu_core_count() == M1_EXPECT_CPU_CORE_COUNT &&
              sm8150_cpu_freq_domain_count() ==
                  M1_EXPECT_CPU_FREQ_DOMAINS,
          "M1 sequence: CPU version/core facts must match board facts");
    check(sm8150_cpu_start_secondaries(M1_TEST_ENTRY_POINT,
                                       M1_TEST_CONTEXT_ID, &mask) ==
              SM8150_CPU_OK &&
              mask == 0xfeu,
          "M1 sequence: CPU secondary cores 1..7 must start in order");
    phase_cpuss = env->event_count;
    check(sm8150_cpu_prepare_clocks() == SM8150_CPU_OK,
          "M1 sequence: CPU CPUSS clock preparation must succeed");
    check(m1_clock_writes_match(env, phase_cpuss,
                                m1_expected_cpuss_clock_writes,
                                sizeof(m1_expected_cpuss_clock_writes) /
                                    sizeof(m1_expected_cpuss_clock_writes[0])),
          "M1 sequence: CPUSS clock enables must match board facts/order");
    check(m1_count_events(env, phase_cpuss, M1_EV_RPMH_SEND,
                          M1_DOMAIN_CLOCK) == 0u,
          "M1 sequence: CPUSS GCC clocks must not send RPMh votes");

    /* 4. UFS init/prepare clocks/read root/mount read-only. */
    phase_ufs_controller = env->event_count;
    check(sm8150_ufs_init(&ufs_backend) == SM8150_UFS_OK,
          "M1 sequence: UFS init must succeed after clock init");
    check(env->event_count == phase_ufs_controller + 1u,
          "M1 sequence: UFS init must invoke controller_init exactly once");
    ev = &env->events[phase_ufs_controller];
    check(!ev->failed && ev->kind == M1_EV_UFS_CONTROLLER &&
              ev->addr == M1_EXPECT_UFS_CONTROLLER_BASE &&
              ev->value == M1_EXPECT_UFS_CONTROLLER_SIZE &&
              ev->a0 == M1_EXPECT_UFS_PHY_BASE &&
              ev->a1 == M1_EXPECT_UFS_PHY_SIZE &&
              ev->aux == 2u &&
              strcmp(ev->text, "GCC_UFS_PHY_BCR") == 0,
          "M1 sequence: UFS controller glue must receive board facts");

    phase_ufs_clocks = env->event_count;
    check(sm8150_ufs_prepare_clocks() == SM8150_UFS_OK,
          "M1 sequence: UFS clock preparation must succeed");
    check(m1_clock_writes_match(env, phase_ufs_clocks,
                                m1_expected_ufs_clock_writes,
                                sizeof(m1_expected_ufs_clock_writes) /
                                    sizeof(m1_expected_ufs_clock_writes[0])),
          "M1 sequence: UFS clock enables must match DT/board order");
    check(m1_count_events(env, phase_ufs_clocks, M1_EV_RPMH_SEND,
                          M1_DOMAIN_CLOCK) == 3u &&
              m1_rpmh_event_is(
                  m1_find_event(env, phase_ufs_clocks, M1_EV_RPMH_SEND,
                                M1_DOMAIN_CLOCK, 0u),
                  SM8150_RPMH_SLEEP, M1_TEST_CXO_ADDR, 0x3u, false) &&
              m1_rpmh_event_is(
                  m1_find_event(env, phase_ufs_clocks, M1_EV_RPMH_SEND,
                                M1_DOMAIN_CLOCK, 1u),
                  SM8150_RPMH_WAKE, M1_TEST_CXO_ADDR, 0x3u, false) &&
              m1_rpmh_event_is(
                  m1_find_event(env, phase_ufs_clocks, M1_EV_RPMH_SEND,
                                M1_DOMAIN_CLOCK, 2u),
                  SM8150_RPMH_ACTIVE, M1_TEST_CXO_ADDR, 0x3u, true),
          "M1 sequence: UFS ref_clk CXO vote must use cmd-db address/on value");
    idx_a = m1_find_success_write_index(
        env, phase_ufs_clocks, M1_DOMAIN_CLOCK,
        M1_EXPECT_CLOCK_GCC_BASE + 0x77058u);
    idx_b = (long)m1_find_event_index(env, phase_ufs_clocks, M1_EV_RPMH_SEND,
                                      M1_DOMAIN_CLOCK, 0u);
    check(idx_a >= 0 && idx_b >= 0 && idx_a < idx_b,
          "M1 sequence: UFS unipro clock must precede CXO vote");
    idx_a = m1_find_success_write_index(
        env, phase_ufs_clocks, M1_DOMAIN_CLOCK,
        M1_EXPECT_CLOCK_GCC_BASE + 0x77018u);
    check(idx_b >= 0 && idx_a >= 0 && idx_b < idx_a,
          "M1 sequence: CXO vote must precede post-ref UFS symbol clocks");

    phase_read = env->event_count;
    memset(root_buffer, 0, sizeof(root_buffer));
    check(sm8150_ufs_read_root_sectors(M1_EXPECT_UFS_ROOT_LBA_START, 1u,
                                       root_buffer, sizeof(root_buffer)) ==
              SM8150_UFS_OK,
          "M1 sequence: UFS root first-sector read must succeed");
    check(env->event_count == phase_read + 1u &&
              env->events[phase_read].kind == M1_EV_UFS_READ &&
              env->events[phase_read].a0 == M1_EXPECT_UFS_ROOT_LBA_START &&
              env->events[phase_read].a1 == 1u &&
              env->events[phase_read].a2 == M1_EXPECT_UFS_SECTOR_SIZE &&
              root_buffer[0] ==
                  m1_ufs_pattern(M1_EXPECT_UFS_ROOT_LBA_START, 0u),
          "M1 sequence: UFS root read must pass board LBA and copy data");

    phase_mount = env->event_count;
    check(sm8150_ufs_mount_root_read_only() == SM8150_UFS_OK,
          "M1 sequence: UFS read-only root mount must succeed");
    check(env->event_count == phase_mount + 1u &&
              env->events[phase_mount].kind == M1_EV_UFS_MOUNT &&
              !env->events[phase_mount].failed &&
              env->events[phase_mount].a0 ==
                  M1_EXPECT_UFS_ROOT_LBA_START &&
              env->events[phase_mount].a1 ==
                  M1_EXPECT_UFS_ROOT_LBA_END &&
              env->events[phase_mount].a2 == M1_EXPECT_UFS_SECTOR_SIZE &&
              env->events[phase_mount].a3 ==
                  M1_EXPECT_UFS_ROOT_SIZE_BYTES &&
              env->events[phase_mount].aux == 1u &&
              strcmp(env->events[phase_mount].text, "userdata") == 0 &&
              strcmp(env->events[phase_mount].text2, "hfsplus") == 0,
          "M1 sequence: UFS root mount descriptor must preserve read_only");
    start = env->event_count;
    check(sm8150_ufs_write_partition(SM8150_UFS_PARTITION_ROOT,
                                     M1_EXPECT_UFS_ROOT_LBA_START, 1u,
                                     root_buffer, sizeof(root_buffer)) ==
              SM8150_UFS_ERR_WRITE_PROTECTED &&
              env->event_count == start,
          "M1 sequence: post-mount root write must be rejected without backend");

    /* 5. USB init/prepare clocks/ECM init/log frame build. */
    phase_usb = env->event_count;
    check(sm8150_usb_init(&usb_backend) == SM8150_USB_OK,
          "M1 sequence: USB init must succeed after clock/UFS bring-up");
    check(m1_clock_writes_match(env, phase_usb,
                                m1_expected_usb_clock_writes,
                                sizeof(m1_expected_usb_clock_writes) /
                                    sizeof(m1_expected_usb_clock_writes[0])),
          "M1 sequence: USB rates and clock enables must match board facts");
    check(sm8150_clock_get_rate(SM8150_CLOCK_GCC_USB30_PRIM_MOCK_UTMI,
                                &rate) == SM8150_CLOCK_RPMH_OK &&
              rate == 19200000u &&
              sm8150_clock_get_rate(SM8150_CLOCK_GCC_USB30_PRIM_MASTER,
                                    &rate) == SM8150_CLOCK_RPMH_OK &&
              rate == 200000000u,
          "M1 sequence: USB assigned clock rates must read back correctly");
    ev = m1_find_event(env, phase_usb, M1_EV_USB_RESET, M1_DOMAIN_USB, 0u);
    check(ev != NULL && !ev->failed &&
              strcmp(ev->text, "GCC_USB30_PRIM_BCR") == 0,
          "M1 sequence: USB reset hook must use board reset name");
    check(env->usb_reset_calls == 1u && env->usb_phy_calls == 1u,
          "M1 sequence: USB reset and PHY hooks must run once");
    ev = m1_find_event(env, phase_usb, M1_EV_USB_PHY, M1_DOMAIN_USB, 0u);
    check(ev != NULL && !ev->failed &&
              ev->a0 == M1_EXPECT_USB_HS_PHY_BASE &&
              ev->a1 == M1_EXPECT_USB_HS_PHY_SIZE &&
              ev->aux == 2u && ev->data[0] == 0x83u && ev->data[1] == 0x70u &&
              ev->data[2] == 0x2cu && ev->data[3] == 0x74u &&
              strcmp(ev->text, "qcom,sm8150-usb-hs-phy") == 0 &&
              strcmp(ev->text2, "GCC_QUSB2PHY_PRIM_BCR") == 0 &&
              strcmp(ev->text3, "RPMH_CXO_CLK") == 0,
          "M1 sequence: USB PHY hook must use board PHY window/overrides");
    check(env->dwc3[SM8150_USB_DWC3_GCTL / 4u] == 0x00002001u,
          "M1 sequence: DWC3 GCTL must force device mode preserving other bits");
    check(env->dwc3[SM8150_USB_DWC3_GUSB2PHYCFG(0u) / 4u] == 0u,
          "M1 sequence: DWC3 USB2 quirks must disable SUSPHY/ENBLSLPM");
    check((env->dwc3[SM8150_USB_DWC3_DCFG / 4u] & 0x7u) == 0u,
          "M1 sequence: DWC3 DCFG must select high-speed");
    check(env->dwc3[SM8150_USB_DWC3_GEVNTADRLO(0u) / 4u] ==
              (uint32_t)(M1_TEST_EVENT_DMA & 0xffffffffu) &&
              env->dwc3[SM8150_USB_DWC3_GEVNTADRHI(0u) / 4u] == 0u &&
              env->dwc3[SM8150_USB_DWC3_GEVNTSIZ(0u) / 4u] == 4096u &&
              env->dwc3[SM8150_USB_DWC3_GEVNTCOUNT(0u) / 4u] == 0u,
          "M1 sequence: event buffer DMA/size/clear must be programmed");
    check(env->dwc3[SM8150_USB_DWC3_DALEPENA / 4u] == 0x3u &&
              env->dwc3[SM8150_USB_DWC3_DEVTEN / 4u] ==
                  SM8150_USB_DWC3_DEVTEN_COMMON_MASK &&
              env->dwc3[SM8150_USB_DWC3_DCTL / 4u] ==
                  SM8150_USB_DWC3_DCTL_RUN_STOP,
          "M1 sequence: EP0/DALEPENA/DEVTEN/RunStop final state mismatch");
    check(env->usb_delay_calls == 1u,
          "M1 sequence: RunStop poll must perform one settled 1000us delay");
    check(sm8150_usb_dwc3_ep_enable(4u, 0x02u, 512u, 0u) == SM8150_USB_OK &&
              env->dwc3[SM8150_USB_DWC3_DALEPENA / 4u] == 0x13u,
          "M1 sequence: post-init endpoint enable must update DALEPENA");
    usb_config = sm8150_usb_board_config();
    check(usb_config != NULL &&
              strcmp(usb_config->host_address, "192.168.7.1") == 0 &&
              strcmp(usb_config->device_address, "192.168.7.2") == 0 &&
              usb_config->log_udp_port == M1_EXPECT_USB_LOG_PORT,
          "M1 sequence: USB board network facts must be host .1/device .2:5140");

    check(sm8150_usb_ecm_init(&ecm, &identity) == SM8150_USB_OK,
          "M1 sequence: ECM init must succeed after USB init");
    desc_len = 0u;
    check(sm8150_usb_build_device_descriptor(&identity, descriptor,
                                             sizeof(descriptor),
                                             &desc_len) == SM8150_USB_OK &&
              desc_len == SM8150_USB_ECM_DEVICE_DESC_SIZE,
          "M1 sequence: ECM device descriptor build must succeed");
    desc_len = 0u;
    check(sm8150_usb_build_config_descriptor(&identity, descriptor,
                                             sizeof(descriptor),
                                             &desc_len) == SM8150_USB_OK &&
              desc_len == SM8150_USB_ECM_CONFIG_DESC_SIZE,
          "M1 sequence: ECM config descriptor build must succeed");
    desc_len = 0u;
    check(sm8150_usb_ecm_mac_string_descriptor(&identity, descriptor,
                                               sizeof(descriptor),
                                               &desc_len) == SM8150_USB_OK &&
              desc_len == SM8150_USB_ECM_MAC_STRING_DESC_SIZE,
          "M1 sequence: ECM MAC string descriptor build must succeed");
    check(sm8150_usb_ecm_set_configuration(&ecm, 1u) == SM8150_USB_OK &&
              sm8150_usb_ecm_set_interface(
                  &ecm, SM8150_USB_ECM_DATA_INTERFACE,
                  SM8150_USB_ECM_DATA_ALT_ACTIVE) == SM8150_USB_OK &&
              sm8150_usb_ecm_queue_notify(&ecm, true) == SM8150_USB_OK,
          "M1 sequence: ECM configuration/data interface/notify setup");
    desc_len = 0u;
    check(sm8150_usb_ecm_next_notify(&ecm, notify, sizeof(notify),
                                     &desc_len) == SM8150_USB_OK &&
              desc_len == SM8150_USB_ECM_NOTIFY_CONNECT_SIZE,
          "M1 sequence: ECM connect notification must be queued");
    desc_len = 0u;
    check(sm8150_usb_ecm_next_notify(&ecm, notify, sizeof(notify),
                                     &desc_len) == SM8150_USB_OK &&
              desc_len == SM8150_USB_ECM_NOTIFY_SPEED_SIZE,
          "M1 sequence: ECM speed notification must be queued");

    check(sm8150_usb_log_default_config(m1_device_mac, m1_host_mac,
                                        &log_config) == SM8150_USB_OK,
          "M1 sequence: USB log config from runtime MACs must succeed");
    check(sm8150_usb_log_build_frame(
              &log_config, (const uint8_t *)log_message,
              strlen(log_message), frame, sizeof(frame), &frame_len) ==
              SM8150_USB_OK &&
              frame_len == SM8150_USB_LOG_FRAME_OVERHEAD +
                              strlen(log_message),
          "M1 sequence: USB log frame build must succeed");
    check(sm8150_usb_log_parse_frame(
              frame, frame_len, M1_EXPECT_USB_HOST_IPV4,
              M1_EXPECT_USB_LOG_PORT, parsed, sizeof(parsed), &parsed_len) ==
              SM8150_USB_OK &&
              parsed_len == strlen(log_message) &&
              memcmp(parsed, log_message, parsed_len) == 0,
          "M1 sequence: USB log frame must parse back on host address/port");
    check(memcmp(frame, m1_host_mac, 6u) == 0 &&
              memcmp(frame + 6u, m1_device_mac, 6u) == 0 &&
              m1_get_be32(frame + 26u) == M1_EXPECT_USB_DEVICE_IPV4 &&
              m1_get_be32(frame + 30u) == M1_EXPECT_USB_HOST_IPV4 &&
              m1_get_be16(frame + 34u) == M1_EXPECT_USB_LOG_PORT &&
              m1_get_be16(frame + 36u) == M1_EXPECT_USB_LOG_PORT,
          "M1 sequence: log frame must use runtime MACs and board IP/port");
    tx_len = 0u;
    needs_zlp = false;
    check(sm8150_usb_ecm_tx_prepare(&ecm, frame, frame_len, 512u, true, tx,
                                    sizeof(tx), &tx_len, &needs_zlp) ==
              SM8150_USB_OK &&
              tx_len == frame_len && !needs_zlp &&
              memcmp(tx, frame, frame_len) == 0,
          "M1 sequence: built log frame must pass ECM TX framing");

    /* Cross-module ordering checks. */
    check(phase_platform == 0u && phase_cpu > phase_platform &&
              phase_cpuss > phase_cpu &&
              phase_ufs_controller > phase_cpuss &&
              phase_ufs_clocks > phase_ufs_controller &&
              phase_read > phase_ufs_clocks &&
              phase_mount > phase_read && phase_usb > phase_mount,
          "M1 sequence phases must execute in clock->platform->cpu->ufs->usb order");
    idx_a = (long)m1_find_event_index(env, 0u, M1_EV_PSCI_CALL,
                                      M1_DOMAIN_CPU, 0u);
    idx_b = (long)m1_find_success_write_index(
        env, 0u, M1_DOMAIN_CLOCK, M1_EXPECT_CLOCK_GCC_BASE + 0x48190u);
    check(idx_a >= 0 && idx_b >= 0 && idx_a < idx_b,
          "CPU VERSION probe must precede CPUSS clock writes");
    idx_a = (long)m1_find_event_index(env, 0u, M1_EV_UFS_CONTROLLER,
                                      M1_DOMAIN_UFS, 0u);
    idx_b = (long)m1_find_event_index(env, 0u, M1_EV_USB_RESET,
                                      M1_DOMAIN_USB, 0u);
    check(idx_a >= 0 && idx_b >= 0 && idx_a < idx_b,
          "UFS controller init must precede USB reset in M1 startup");

    /* 6. Integrated RPMh CXO release/rollback/vote recovery. */
    start = env->event_count;
    check(sm8150_clock_disable(SM8150_CLOCK_RPMH_CXO) ==
              SM8150_CLOCK_RPMH_OK,
          "post-bring-up CXO release must succeed");
    check(m1_count_events(env, start, M1_EV_RPMH_SEND, M1_DOMAIN_CLOCK) == 3u &&
              m1_rpmh_event_is(m1_find_event(env, start, M1_EV_RPMH_SEND,
                                             M1_DOMAIN_CLOCK, 0u),
                               SM8150_RPMH_SLEEP, M1_TEST_CXO_ADDR, 0u,
                               false) &&
              m1_rpmh_event_is(m1_find_event(env, start, M1_EV_RPMH_SEND,
                                             M1_DOMAIN_CLOCK, 1u),
                               SM8150_RPMH_WAKE, M1_TEST_CXO_ADDR, 0u,
                               false) &&
              m1_rpmh_event_is(m1_find_event(env, start, M1_EV_RPMH_SEND,
                                             M1_DOMAIN_CLOCK, 2u),
                               SM8150_RPMH_ACTIVE, M1_TEST_CXO_ADDR, 0u,
                               false),
          "CXO disable must release sleep/wake/active votes with zero data");

    start = env->event_count;
    env->rpmh_fail_at_call = env->rpmh_calls + 1u;
    check(sm8150_clock_enable(SM8150_CLOCK_RPMH_CXO) ==
              SM8150_CLOCK_RPMH_ERR_TRANSPORT,
          "CXO enable RPMh failure must propagate as TRANSPORT");
    check(env->event_count == start + 1u &&
              env->events[start].kind == M1_EV_RPMH_SEND &&
              env->events[start].failed &&
              env->events[start].a0 == SM8150_RPMH_SLEEP,
          "failed CXO enable must stop at the first failed RPMh state");
    env->rpmh_fail_at_call = 0u;
    start = env->event_count;
    check(sm8150_clock_enable(SM8150_CLOCK_RPMH_CXO_A) ==
              SM8150_CLOCK_RPMH_OK,
          "CXO_A enable after CXO rollback must succeed");
    check(m1_count_events(env, start, M1_EV_RPMH_SEND, M1_DOMAIN_CLOCK) == 2u &&
              m1_rpmh_event_is(m1_find_event(env, start, M1_EV_RPMH_SEND,
                                             M1_DOMAIN_CLOCK, 0u),
                               SM8150_RPMH_WAKE, M1_TEST_CXO_ADDR, 0x3u,
                               false) &&
              m1_rpmh_event_is(m1_find_event(env, start, M1_EV_RPMH_SEND,
                                             M1_DOMAIN_CLOCK, 1u),
                               SM8150_RPMH_ACTIVE, M1_TEST_CXO_ADDR, 0x3u,
                               true),
          "failed CXO enable must roll back state so CXO_A votes only WAKE/ACTIVE");
    start = env->event_count;
    check(sm8150_clock_disable(SM8150_CLOCK_RPMH_CXO_A) ==
              SM8150_CLOCK_RPMH_OK,
          "CXO_A release after rollback check must succeed");
    check(m1_count_events(env, start, M1_EV_RPMH_SEND, M1_DOMAIN_CLOCK) == 2u &&
              m1_rpmh_event_is(m1_find_event(env, start, M1_EV_RPMH_SEND,
                                             M1_DOMAIN_CLOCK, 0u),
                               SM8150_RPMH_WAKE, M1_TEST_CXO_ADDR, 0u,
                               false) &&
              m1_rpmh_event_is(m1_find_event(env, start, M1_EV_RPMH_SEND,
                                             M1_DOMAIN_CLOCK, 1u),
                               SM8150_RPMH_ACTIVE, M1_TEST_CXO_ADDR, 0u,
                               false),
          "CXO_A disable must release WAKE/ACTIVE votes");
    start = env->event_count;
    check(sm8150_clock_enable(SM8150_CLOCK_RPMH_CXO) ==
              SM8150_CLOCK_RPMH_OK,
          "CXO retry after rollback check must succeed");
    check(m1_count_events(env, start, M1_EV_RPMH_SEND, M1_DOMAIN_CLOCK) == 3u &&
              m1_rpmh_event_is(m1_find_event(env, start, M1_EV_RPMH_SEND,
                                             M1_DOMAIN_CLOCK, 2u),
                               SM8150_RPMH_ACTIVE, M1_TEST_CXO_ADDR, 0x3u,
                               true),
          "CXO retry must send SLEEP/WAKE/ACTIVE with active wait");
    start = env->event_count;
    check(sm8150_rpmh_vote(SM8150_RPMH_ACTIVE, M1_TEST_CXO_ADDR, 0x3u,
                           true) == SM8150_CLOCK_RPMH_OK &&
              m1_count_events(env, start, M1_EV_RPMH_SEND,
                              M1_DOMAIN_CLOCK) == 1u &&
              m1_rpmh_event_is(m1_find_event(env, start, M1_EV_RPMH_SEND,
                                             M1_DOMAIN_CLOCK, 0u),
                               SM8150_RPMH_ACTIVE, M1_TEST_CXO_ADDR, 0x3u,
                               true),
          "integrated single-resource RPMh vote must work after recovery");

    /* 7. Integrated platform<->CPU trigger adapter paths. */
    env->psci_system_reset_result = 0u;
    env->psci_system_off_result = 0u;
    start = env->event_count;
    check(platform_reboot("bootloader") == PLATFORM_OK,
          "platform reboot bootloader via CPU PSCI trigger must succeed");
    check(env->spmi[M1_EXPECT_PON_SPARE_ADDR] == 0x04u &&
              env->spmi[M1_EXPECT_PON_RESET_CTL_ADDR] == 0x07u &&
              env->spmi[M1_EXPECT_PON_RESET_CTL2_ADDR] == 0x80u,
          "bootloader reboot must program spare/reason/reset type/enable");
    check(m1_count_events(env, start, M1_EV_PSCI_CALL, M1_DOMAIN_CPU) == 1u &&
              m1_psci_event_is(m1_find_event(env, start, M1_EV_PSCI_CALL,
                                             M1_DOMAIN_CPU, 0u),
                               SM8150_PSCI_FN_SYSTEM_RESET, 0u, 0u, 0u,
                               0u),
          "bootloader reboot must trigger PSCI SYSTEM_RESET once");
    idx_a = (long)m1_find_event_index(env, start, M1_EV_PLATFORM_DELAY,
                                      M1_DOMAIN_PLATFORM, 0u);
    idx_b = (long)m1_find_event_index(env, start, M1_EV_PLATFORM_TRIGGER,
                                      M1_DOMAIN_PLATFORM, 0u);
    check(idx_a >= 0 && idx_b >= 0 && idx_a < idx_b &&
              env->events[idx_a].a0 ==
                  PLATFORM_PON_ENABLE_DELAY_MIN_US &&
              env->events[idx_a].a1 ==
                  PLATFORM_PON_ENABLE_DELAY_MAX_US &&
              env->events[idx_b].aux == 0u,
          "reboot must wait 100..1000us then trigger hard reset (poweroff=false)");

    env->psci_system_reset_result =
        m1_psci_error(SM8150_PSCI_RET_DENIED);
    start = env->event_count;
    check(platform_reboot("normal") == PLATFORM_ERR_TRIGGER,
          "PSCI reset failure must propagate from platform as TRIGGER");
    check(m1_count_events(env, start, M1_EV_PSCI_CALL, M1_DOMAIN_CPU) == 1u &&
              env->events[env->event_count - 1u].result ==
                  m1_psci_error(SM8150_PSCI_RET_DENIED),
          "failed platform trigger must not retry PSCI");
    env->psci_system_reset_result = 0u;

    env->psci_system_off_result =
        m1_psci_error(SM8150_PSCI_RET_DENIED);
    start = env->event_count;
    check(platform_halt() == PLATFORM_OK,
          "halt primary PSCI failure must fall back to hard reset");
    check(m1_count_events(env, start, M1_EV_PSCI_CALL, M1_DOMAIN_CPU) == 2u &&
              m1_psci_event_is(m1_find_event(env, start, M1_EV_PSCI_CALL,
                                             M1_DOMAIN_CPU, 0u),
                               SM8150_PSCI_FN_SYSTEM_OFF, 0u, 0u, 0u,
                               m1_psci_error(SM8150_PSCI_RET_DENIED)) &&
              m1_psci_event_is(m1_find_event(env, start, M1_EV_PSCI_CALL,
                                             M1_DOMAIN_CPU, 1u),
                               SM8150_PSCI_FN_SYSTEM_RESET, 0u, 0u, 0u,
                               0u) &&
              m1_count_events(env, start, M1_EV_PLATFORM_TRIGGER,
                              M1_DOMAIN_PLATFORM) == 2u &&
              m1_find_event(env, start, M1_EV_PLATFORM_TRIGGER,
                            M1_DOMAIN_PLATFORM, 0u)->aux == 1u &&
              m1_find_event(env, start, M1_EV_PLATFORM_TRIGGER,
                            M1_DOMAIN_PLATFORM, 1u)->aux == 0u,
          "halt must try SYSTEM_OFF then fallback SYSTEM_RESET with trigger polarity");
    env->psci_system_off_result = 0u;
    start = env->event_count;
    check(platform_poweroff() == PLATFORM_OK &&
              m1_count_events(env, start, M1_EV_PSCI_CALL,
                              M1_DOMAIN_CPU) == 1u &&
              m1_psci_event_is(m1_find_event(env, start, M1_EV_PSCI_CALL,
                                             M1_DOMAIN_CPU, 0u),
                               SM8150_PSCI_FN_SYSTEM_OFF, 0u, 0u, 0u,
                               0u) &&
              env->spmi[M1_EXPECT_PON_RESET_CTL_ADDR] == 0x04u,
          "poweroff must use shutdown reset type and PSCI SYSTEM_OFF");
    check(m1_count_events(env, start, M1_EV_PLATFORM_TRIGGER,
                          M1_DOMAIN_PLATFORM) == 1u,
          "poweroff must stop after a successful shutdown trigger");

    env->spmi_fail_write_enabled = true;
    env->spmi_fail_write_addr = M1_EXPECT_PON_RESET_CTL_ADDR;
    start = env->event_count;
    check(platform_reboot("bootloader") == PLATFORM_ERR_TRANSPORT &&
              m1_count_events(env, start, M1_EV_PSCI_CALL,
                              M1_DOMAIN_CPU) == 0u &&
              m1_count_events(env, start, M1_EV_PLATFORM_TRIGGER,
                              M1_DOMAIN_PLATFORM) == 0u,
          "SPMI failure during reboot must stop before CPU trigger");
    env->spmi_fail_write_enabled = false;

    check(!env->log_overflow, "event log must not overflow");
}

int main(void)
{
    test_preinit_contracts();
    test_clock_rpmh_init_and_votes();
    test_platform_init_rtc_and_failures();
    test_cpu_psci_init_topology_clocks_and_failures();
    test_ufs_init_clocks_read_mount_and_failures();
    test_usb_init_failures();
    test_usb_ecm_log_frames();
    test_full_m1_bringup_sequence();

    if (failures != 0) {
        fprintf(stderr, "%d check(s) failed\n", failures);
        return 1;
    }
    printf("m1_bringup_host: all checks passed\n");
    return 0;
}
