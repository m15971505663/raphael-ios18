/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable recovery init core (T-M2-02).  No OS calls; all effects go
 * through struct raphael_recovery_ops.  See boot/recovery/README.md and
 * include/raphael_recovery_init.h.
 */
#include "raphael_recovery_init.h"
#include "raphael_recovery_payload.h"

#include <stdint.h>
#include <stdio.h>
#include <string.h>

static int copy_cstr(char *dst, size_t cap, const char *src) {
    size_t i = 0;
    if (dst == NULL || src == NULL || cap == 0) {
        return -1;
    }
    while (src[i] != '\0') {
        if (i + 1 >= cap) {
            return -1;
        }
        dst[i] = src[i];
        i++;
    }
    dst[i] = '\0';
    return 0;
}

static int fixed_eq(const char *value, size_t len, const char *expected) {
    size_t expected_len = strlen(expected);
    return len == expected_len && memcmp(value, expected, expected_len) == 0;
}

static int parse_uint(const char *value, size_t len, unsigned int *out) {
    unsigned int result = 0;
    size_t i;
    if (value == NULL || out == NULL || len == 0 || len > 10) {
        return -1;
    }
    for (i = 0; i < len; i++) {
        unsigned int digit;
        if (value[i] < '0' || value[i] > '9') {
            return -1;
        }
        digit = (unsigned int)(value[i] - '0');
        if (result > (UINT32_MAX - digit) / 10u) {
            return -1;
        }
        result = result * 10u + digit;
    }
    *out = result;
    return 0;
}

int raphael_recovery_bootargs_has_marker(const char *bootargs, size_t len) {
    static const char marker[] = RAPHAEL_RECOVERY_PROFILE_BOOTARG;
    const size_t marker_len = sizeof(marker) - 1u;
    size_t i = 0;
    if (bootargs == NULL) {
        return 0;
    }
    while (i < len) {
        size_t start;
        size_t end;
        while (i < len) {
            char ch = bootargs[i];
            if (ch == ' ' || ch == '\t' || ch == '\n' || ch == '\r' ||
                ch == '\0') {
                i++;
            } else {
                break;
            }
        }
        if (i >= len) {
            break;
        }
        start = i;
        while (i < len) {
            char ch = bootargs[i];
            if (ch == ' ' || ch == '\t' || ch == '\n' || ch == '\r' ||
                ch == '\0') {
                break;
            }
            i++;
        }
        end = i;
        if (end - start == marker_len &&
            memcmp(bootargs + start, marker, marker_len) == 0) {
            return 1;
        }
    }
    return 0;
}

int raphael_recovery_parse_network_conf(
    const char *text, size_t len, struct raphael_recovery_net_config *out) {
    unsigned int seen = 0;
    size_t pos = 0;
    if (text == NULL || out == NULL) {
        return -1;
    }
    memset(out, 0, sizeof(*out));
    if (len == 0u) {
        return -1;
    }
    /* Reject embedded NULs or CRs: configuration must be plain LF text. */
    if (memchr(text, '\0', len) != NULL || memchr(text, '\r', len) != NULL) {
        return -1;
    }
    while (pos < len) {
        size_t line_start = pos;
        size_t line_end;
        size_t eq;
        const char *key;
        size_t key_len;
        const char *value;
        size_t value_len;
        while (pos < len && text[pos] != '\n') {
            pos++;
        }
        line_end = pos;
        if (pos < len && text[pos] == '\n') {
            pos++;
        }
        if (line_end == line_start) {
            /* Empty line (including a trailing blank line) is rejected to
             * keep the generated network.conf deterministic and strict. */
            return -1;
        }
        eq = line_start;
        while (eq < line_end && text[eq] != '=') {
            eq++;
        }
        if (eq == line_start || eq >= line_end || eq + 1 >= line_end) {
            return -1;
        }
        key = text + line_start;
        key_len = eq - line_start;
        value = text + eq + 1;
        value_len = line_end - (eq + 1);
        if (fixed_eq(key, key_len, "interface")) {
            if ((seen & 1u) != 0u ||
                !fixed_eq(value, value_len, RAPHAEL_RECOVERY_NET_IFNAME) ||
                copy_cstr(out->interface, sizeof(out->interface),
                          RAPHAEL_RECOVERY_NET_IFNAME) != 0) {
                return -1;
            }
            seen |= 1u;
        } else if (fixed_eq(key, key_len, "ipv4")) {
            if ((seen & 2u) != 0u ||
                !fixed_eq(value, value_len,
                          RAPHAEL_RECOVERY_NET_DEVICE_IPV4) ||
                copy_cstr(out->ipv4, sizeof(out->ipv4),
                          RAPHAEL_RECOVERY_NET_DEVICE_IPV4) != 0) {
                return -1;
            }
            seen |= 2u;
        } else if (fixed_eq(key, key_len, "prefix")) {
            unsigned int prefix = 0;
            if ((seen & 4u) != 0u ||
                parse_uint(value, value_len, &prefix) != 0 ||
                prefix != RAPHAEL_RECOVERY_NET_PREFIX_LEN) {
                return -1;
            }
            out->prefix_len = prefix;
            seen |= 4u;
        } else if (fixed_eq(key, key_len, "gateway")) {
            if ((seen & 8u) != 0u ||
                !fixed_eq(value, value_len,
                          RAPHAEL_RECOVERY_NET_GATEWAY_IPV4) ||
                copy_cstr(out->gateway, sizeof(out->gateway),
                          RAPHAEL_RECOVERY_NET_GATEWAY_IPV4) != 0) {
                return -1;
            }
            seen |= 8u;
        } else if (fixed_eq(key, key_len, "dns")) {
            if ((seen & 16u) != 0u ||
                !fixed_eq(value, value_len, RAPHAEL_RECOVERY_NET_DNS_IPV4) ||
                copy_cstr(out->dns, sizeof(out->dns),
                          RAPHAEL_RECOVERY_NET_DNS_IPV4) != 0) {
                return -1;
            }
            seen |= 16u;
        } else if (fixed_eq(key, key_len, "log_udp_port")) {
            unsigned int port = 0;
            if ((seen & 32u) != 0u ||
                parse_uint(value, value_len, &port) != 0 ||
                port != RAPHAEL_RECOVERY_LOG_UDP_PORT) {
                return -1;
            }
            out->log_udp_port = port;
            seen |= 32u;
        } else if (fixed_eq(key, key_len, "ssh_port")) {
            unsigned int port = 0;
            if ((seen & 64u) != 0u ||
                parse_uint(value, value_len, &port) != 0 ||
                port != RAPHAEL_RECOVERY_SSH_PORT) {
                return -1;
            }
            out->ssh_port = port;
            seen |= 64u;
        } else {
            return -1;
        }
    }
    if (seen != 127u) {
        return -1;
    }
    return 0;
}

int raphael_recovery_build_dropbear_argv(
    const struct raphael_recovery_net_config *net,
    struct raphael_recovery_invocation *out) {
    int written;
    if (net == NULL || out == NULL) {
        return -1;
    }
    memset(out, 0, sizeof(*out));
    if (net->ssh_port == 0u || net->ssh_port > 65535u ||
        net->ipv4[0] == '\0') {
        return -1;
    }
    if (copy_cstr(out->sshd_path, sizeof(out->sshd_path),
                  RAPHAEL_RECOVERY_SSHD_PATH) != 0) {
        return -1;
    }
    written = snprintf(out->listen_addr, sizeof(out->listen_addr), "%s:%u",
                       net->ipv4, net->ssh_port);
    if (written <= 0 || (size_t)written >= sizeof(out->listen_addr)) {
        return -1;
    }
    written = snprintf(out->pidfile, sizeof(out->pidfile),
                       "%s/dropbear.pid", RAPHAEL_RECOVERY_RUNTIME_DIR);
    if (written <= 0 || (size_t)written >= sizeof(out->pidfile)) {
        return -1;
    }
    out->argv[0] = out->sshd_path;
    out->argv[1] = "-F"; /* foreground; init captures stderr and supervises */
    out->argv[2] = "-E"; /* log to stderr */
    out->argv[3] = "-R"; /* runtime host keys under RUNTIME_DIR */
    out->argv[4] = "-s"; /* disabled password auth (compile-time too) */
    out->argv[5] = "-j"; /* no local port forwarding */
    out->argv[6] = "-k"; /* no remote port forwarding */
    out->argv[7] = "-p";
    out->argv[8] = out->listen_addr;
    out->argv[9] = "-P";
    out->argv[10] = out->pidfile;
    out->argv[11] = NULL;
    return 0;
}

size_t raphael_recovery_log_accept(size_t used, size_t limit,
                                   size_t incoming_len) {
    if (used >= limit) {
        return 0u;
    }
    if (incoming_len > limit - used) {
        return limit - used;
    }
    return incoming_len;
}

static int set_error(char *errbuf, size_t errcap, const char *message) {
    if (errbuf != NULL && errcap > 0u) {
        (void)snprintf(errbuf, errcap, "%s", message);
    }
    return -1;
}

static void log_if_available(const struct raphael_recovery_ops *ops, void *ctx,
                             const char *line) {
    if (ops->log_line != NULL) {
        (void)ops->log_line(ctx, line, strlen(line));
    }
}

int raphael_recovery_init_run(const struct raphael_recovery_ops *ops,
                              void *ctx, char *errbuf, size_t errcap) {
    char bootargs[RAPHAEL_RECOVERY_BOOTARGS_MAX];
    char conf[RAPHAEL_RECOVERY_CONFIG_MAX];
    size_t bootargs_len = 0;
    size_t conf_len = 0;
    struct raphael_recovery_net_config net;
    struct raphael_recovery_invocation inv;

    if (errbuf != NULL && errcap > 0u) {
        errbuf[0] = '\0';
    }
    if (ops == NULL || ops->read_bootargs == NULL ||
        ops->read_file == NULL || ops->prepare_runtime == NULL ||
        ops->configure_network == NULL || ops->configure_dns == NULL ||
        ops->start_dropbear == NULL) {
        return set_error(errbuf, errcap,
                         "raphael-recovery-init: incomplete ops table");
    }
    if (ops->read_bootargs(ctx, bootargs, sizeof(bootargs),
                           &bootargs_len) != 0 ||
        bootargs_len > sizeof(bootargs)) {
        log_if_available(ops, ctx,
                         "raphael-recovery-init: failed to read kern.bootargs\n");
        return set_error(errbuf, errcap,
                         "raphael-recovery-init: failed to read kern.bootargs");
    }
    if (!raphael_recovery_bootargs_has_marker(bootargs, bootargs_len)) {
        log_if_available(ops, ctx, "recovery: not recovery profile\n");
        return 0;
    }
    if (ops->read_file(ctx, RAPHAEL_RECOVERY_NETWORK_CONFIG_PATH, conf,
                       sizeof(conf), &conf_len) != 0 ||
        conf_len > sizeof(conf)) {
        log_if_available(ops, ctx,
                         "raphael-recovery-init: failed to read network.conf\n");
        return set_error(errbuf, errcap,
                         "raphael-recovery-init: failed to read network.conf");
    }
    if (raphael_recovery_parse_network_conf(conf, conf_len, &net) != 0) {
        log_if_available(ops, ctx,
                         "raphael-recovery-init: invalid network.conf\n");
        return set_error(errbuf, errcap,
                         "raphael-recovery-init: invalid network.conf");
    }
    if (ops->configure_network(ctx, &net) != 0) {
        log_if_available(ops, ctx,
                         "raphael-recovery-init: failed to configure ue0\n");
        return set_error(errbuf, errcap,
                         "raphael-recovery-init: failed to configure ue0");
    }
    if (ops->configure_dns(ctx, net.dns) != 0) {
        log_if_available(ops, ctx,
                         "raphael-recovery-init: failed to write resolv.conf\n");
        return set_error(errbuf, errcap,
                         "raphael-recovery-init: failed to write resolv.conf");
    }
    if (ops->prepare_runtime(ctx) != 0) {
        log_if_available(ops, ctx,
                         "raphael-recovery-init: runtime/authorized_keys check failed\n");
        return set_error(
            errbuf, errcap,
            "raphael-recovery-init: runtime/authorized_keys check failed");
    }
    log_if_available(ops, ctx,
                     "recovery: marker present; network configured\n");
    if (raphael_recovery_build_dropbear_argv(&net, &inv) != 0) {
        log_if_available(ops, ctx,
                         "raphael-recovery-init: failed to build dropbear argv\n");
        return set_error(errbuf, errcap,
                         "raphael-recovery-init: failed to build dropbear argv");
    }
    log_if_available(ops, ctx, "recovery: starting dropbear\n");
    if (ops->start_dropbear(ctx, inv.argv) != 0) {
        log_if_available(ops, ctx,
                         "raphael-recovery-init: dropbear supervision failed\n");
        return set_error(
            errbuf, errcap,
            "raphael-recovery-init: dropbear supervision failed");
    }
    return 0;
}
