/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Host tests for image/recovery/src/init_core.c (portable recovery init core).
 * Compiled and run by tests/test_recovery_payload.py; uses mock OS operations
 * so no device, network or filesystem state is required.
 */
#include "raphael_recovery_init.h"
#include "raphael_recovery_payload.h"

#include <stdio.h>
#include <string.h>

#define CHECK(cond)                                                           \
    do {                                                                      \
        if (!(cond)) {                                                        \
            fprintf(stderr, "FAIL %s:%d: %s\n", __FILE__, __LINE__, #cond);   \
            return 1;                                                         \
        }                                                                     \
    } while (0)

static const char VALID_CONF[] =
    "interface=ue0\n"
    "ipv4=192.168.7.2\n"
    "prefix=24\n"
    "gateway=192.168.7.1\n"
    "dns=192.168.7.1\n"
    "log_udp_port=5140\n"
    "ssh_port=22\n";

struct mock {
    const char *bootargs;
    const char *conf;
    int fail_read_bootargs;
    int fail_read_file;
    int fail_prepare;
    int fail_network;
    int fail_dns;
    int fail_start;
    int network_calls;
    int dns_calls;
    int prepare_calls;
    int start_calls;
    char dns_seen[32];
    char network_if[16];
    char network_ipv4[32];
    int network_prefix;
    size_t log_len;
    char log_buf[512];
    size_t argv_count;
    char argv_seen[16][128];
};

static int mock_read_bootargs(void *opaque, char *buf, size_t cap,
                              size_t *out_len) {
    struct mock *m = (struct mock *)opaque;
    size_t len;
    if (m->fail_read_bootargs) {
        return -1;
    }
    len = strlen(m->bootargs);
    if (len > cap) {
        return -1;
    }
    memcpy(buf, m->bootargs, len);
    *out_len = len;
    return 0;
}

static int mock_read_file(void *opaque, const char *path, char *buf,
                          size_t cap, size_t *out_len) {
    struct mock *m = (struct mock *)opaque;
    size_t len;
    if (m->fail_read_file) {
        return -1;
    }
    if (strcmp(path, RAPHAEL_RECOVERY_NETWORK_CONFIG_PATH) != 0) {
        return -1;
    }
    len = strlen(m->conf);
    if (len > cap) {
        return -1;
    }
    memcpy(buf, m->conf, len);
    *out_len = len;
    return 0;
}

static int mock_prepare(void *opaque) {
    struct mock *m = (struct mock *)opaque;
    m->prepare_calls++;
    return m->fail_prepare ? -1 : 0;
}

static int mock_network(void *opaque,
                        const struct raphael_recovery_net_config *net) {
    struct mock *m = (struct mock *)opaque;
    m->network_calls++;
    if (m->fail_network) {
        return -1;
    }
    snprintf(m->network_if, sizeof(m->network_if), "%s", net->interface);
    snprintf(m->network_ipv4, sizeof(m->network_ipv4), "%s", net->ipv4);
    m->network_prefix = (int)net->prefix_len;
    return 0;
}

static int mock_dns(void *opaque, const char *dns) {
    struct mock *m = (struct mock *)opaque;
    m->dns_calls++;
    if (m->fail_dns) {
        return -1;
    }
    snprintf(m->dns_seen, sizeof(m->dns_seen), "%s", dns);
    return 0;
}

static int mock_log(void *opaque, const char *line, size_t len) {
    struct mock *m = (struct mock *)opaque;
    size_t room = sizeof(m->log_buf) - 1u - m->log_len;
    size_t copy = len < room ? len : room;
    if (copy > 0u) {
        memcpy(m->log_buf + m->log_len, line, copy);
        m->log_len += copy;
        m->log_buf[m->log_len] = '\0';
    }
    return 0;
}

static int mock_start(void *opaque, char *const argv[]) {
    struct mock *m = (struct mock *)opaque;
    size_t i;
    m->start_calls++;
    if (m->fail_start) {
        return -1;
    }
    m->argv_count = 0;
    for (i = 0; argv[i] != NULL; i++) {
        if (i >= 16u) {
            return -1;
        }
        snprintf(m->argv_seen[i], sizeof(m->argv_seen[i]), "%s", argv[i]);
        m->argv_count++;
    }
    return 0;
}

static void init_ops(struct raphael_recovery_ops *ops) {
    ops->read_bootargs = mock_read_bootargs;
    ops->read_file = mock_read_file;
    ops->prepare_runtime = mock_prepare;
    ops->configure_network = mock_network;
    ops->configure_dns = mock_dns;
    ops->log_line = mock_log;
    ops->start_dropbear = mock_start;
}

static int test_marker(void) {
    const char bos[] = "raphael_recovery=1";
    const char mid[] = "console=foo\traphael_recovery=1 bar";
    const char end[] = "foo raphael_recovery=1";
    const char nul[] = "raphael_recovery=1\0tail";
    const char bad10[] = "raphael_recovery=10";
    const char badx[] = "xraphael_recovery=1";
    const char zero[] = "raphael_recovery=0";
    const char pref[] = "foo=raphael_recovery=1";
    CHECK(raphael_recovery_bootargs_has_marker(bos, sizeof(bos) - 1u) == 1);
    CHECK(raphael_recovery_bootargs_has_marker(mid, sizeof(mid) - 1u) == 1);
    CHECK(raphael_recovery_bootargs_has_marker(end, sizeof(end) - 1u) == 1);
    CHECK(raphael_recovery_bootargs_has_marker(nul, sizeof(nul)) == 1);
    CHECK(raphael_recovery_bootargs_has_marker(bad10, sizeof(bad10) - 1u) == 0);
    CHECK(raphael_recovery_bootargs_has_marker(badx, sizeof(badx) - 1u) == 0);
    CHECK(raphael_recovery_bootargs_has_marker(zero, sizeof(zero) - 1u) == 0);
    CHECK(raphael_recovery_bootargs_has_marker(pref, sizeof(pref) - 1u) == 0);
    CHECK(raphael_recovery_bootargs_has_marker("", 0) == 0);
    CHECK(raphael_recovery_bootargs_has_marker(NULL, 10) == 0);
    return 0;
}

static int test_network_conf(void) {
    struct raphael_recovery_net_config cfg;
    const char *bad_cases[] = {
        "interface=ue0\nipv4=192.168.7.2\nprefix=24\ngateway=192.168.7.1\n",
        "interface=ue0\nipv4=192.168.7.2\nprefix=24\ngateway=192.168.7.1\ndns=192.168.7.1\nlog_udp_port=5140\nssh_port=22\n"
        "interface=ue0\n",
        "interface=ue0\nipv4=192.168.7.20\nprefix=24\ngateway=192.168.7.1\ndns=192.168.7.1\nlog_udp_port=5140\nssh_port=22\n",
        "interface=ue0\nipv4=192.168.7.2\nprefix=16\ngateway=192.168.7.1\ndns=192.168.7.1\nlog_udp_port=5140\nssh_port=22\n",
        "interface=ue0\nipv4=192.168.7.2\nprefix=24\ngateway=192.168.7.1\ndns=192.168.7.1\nlog_udp_port=5140\nssh_port=2222\n",
        "interface=ue0\nipv4=192.168.7.2\nprefix=24\ngateway=192.168.7.1\ndns=192.168.7.1\nlog_udp_port=5140\nssh_port=22\n\n",
        "interface=ue0\nipv4=192.168.7.2\nprefix=24\ngateway=192.168.7.1\ndns=192.168.7.1\nlog_udp_port=5140\nssh_port=22\nextra=1\n",
        "interface=ue0\r\nipv4=192.168.7.2\r\n",
        NULL,
    };
    size_t i;
    CHECK(raphael_recovery_parse_network_conf(
              VALID_CONF, sizeof(VALID_CONF) - 1u, &cfg) == 0);
    CHECK(strcmp(cfg.interface, "ue0") == 0);
    CHECK(strcmp(cfg.ipv4, "192.168.7.2") == 0);
    CHECK(cfg.prefix_len == 24u);
    CHECK(strcmp(cfg.gateway, "192.168.7.1") == 0);
    CHECK(strcmp(cfg.dns, "192.168.7.1") == 0);
    CHECK(cfg.log_udp_port == 5140u);
    CHECK(cfg.ssh_port == 22u);
    CHECK(raphael_recovery_parse_network_conf(VALID_CONF, 0, &cfg) != 0);
    CHECK(raphael_recovery_parse_network_conf(NULL, 1, &cfg) != 0);
    for (i = 0; bad_cases[i] != NULL; i++) {
        CHECK(raphael_recovery_parse_network_conf(
                  bad_cases[i], strlen(bad_cases[i]), &cfg) != 0);
    }
    /* Duplicate key rejected. */
    {
        const char dup[] =
            "interface=ue0\nipv4=192.168.7.2\nprefix=24\ngateway=192.168.7.1\n"
            "dns=192.168.7.1\nlog_udp_port=5140\nssh_port=22\ndns=192.168.7.1\n";
        CHECK(raphael_recovery_parse_network_conf(dup, sizeof(dup) - 1u, &cfg) != 0);
    }
    return 0;
}

static int test_argv_and_log(void) {
    struct raphael_recovery_net_config cfg;
    struct raphael_recovery_invocation inv;
    size_t i;
    CHECK(raphael_recovery_parse_network_conf(
              VALID_CONF, sizeof(VALID_CONF) - 1u, &cfg) == 0);
    CHECK(raphael_recovery_build_dropbear_argv(&cfg, &inv) == 0);
    CHECK(strcmp(inv.argv[0], RAPHAEL_RECOVERY_SSHD_PATH) == 0);
    CHECK(strcmp(inv.argv[1], "-F") == 0);
    CHECK(strcmp(inv.argv[2], "-E") == 0);
    CHECK(strcmp(inv.argv[3], "-R") == 0);
    CHECK(strcmp(inv.argv[4], "-s") == 0);
    CHECK(strcmp(inv.argv[5], "-j") == 0);
    CHECK(strcmp(inv.argv[6], "-k") == 0);
    CHECK(strcmp(inv.argv[7], "-p") == 0);
    CHECK(strcmp(inv.argv[8], "192.168.7.2:22") == 0);
    CHECK(strcmp(inv.argv[9], "-P") == 0);
    CHECK(strcmp(inv.argv[10], "/private/var/tmp/raphael-recovery/dropbear.pid") == 0);
    CHECK(inv.argv[11] == NULL);
    for (i = 0; inv.argv[i] != NULL; i++) {
        CHECK(strstr(inv.argv[i], "/bin/sh") == NULL);
    }
    CHECK(raphael_recovery_log_accept(0, 10, 3) == 3u);
    CHECK(raphael_recovery_log_accept(8, 10, 5) == 2u);
    CHECK(raphael_recovery_log_accept(10, 10, 5) == 0u);
    CHECK(raphael_recovery_log_accept(11, 10, 5) == 0u);
    return 0;
}

static int test_flow_not_recovery(void) {
    struct raphael_recovery_ops ops;
    struct mock m;
    char errbuf[128];
    memset(&m, 0, sizeof(m));
    m.bootargs = "console=serial raphael_recovery=0";
    m.conf = VALID_CONF;
    init_ops(&ops);
    CHECK(raphael_recovery_init_run(&ops, &m, errbuf, sizeof(errbuf)) == 0);
    CHECK(m.network_calls == 0);
    CHECK(m.dns_calls == 0);
    CHECK(m.prepare_calls == 0);
    CHECK(m.start_calls == 0);
    CHECK(strstr(m.log_buf, "not recovery profile") != NULL);
    return 0;
}

static int test_flow_recovery_and_idempotent(void) {
    struct raphael_recovery_ops ops;
    struct mock m;
    char errbuf[128];
    memset(&m, 0, sizeof(m));
    m.bootargs = "console=serial raphael_recovery=1";
    m.conf = VALID_CONF;
    init_ops(&ops);
    CHECK(raphael_recovery_init_run(&ops, &m, errbuf, sizeof(errbuf)) == 0);
    CHECK(m.network_calls == 1);
    CHECK(strcmp(m.network_if, "ue0") == 0);
    CHECK(strcmp(m.network_ipv4, "192.168.7.2") == 0);
    CHECK(m.network_prefix == 24);
    CHECK(m.dns_calls == 1);
    CHECK(strcmp(m.dns_seen, "192.168.7.1") == 0);
    CHECK(m.prepare_calls == 1);
    CHECK(m.start_calls == 1);
    CHECK(m.argv_count == 11u);
    CHECK(strcmp(m.argv_seen[4], "-s") == 0);
    CHECK(strcmp(m.argv_seen[8], "192.168.7.2:22") == 0);
    CHECK(strstr(m.log_buf, "starting dropbear") != NULL);
    /* Second run is idempotent: same calls/success, no error. */
    CHECK(raphael_recovery_init_run(&ops, &m, errbuf, sizeof(errbuf)) == 0);
    CHECK(m.network_calls == 2);
    CHECK(m.dns_calls == 2);
    CHECK(m.prepare_calls == 2);
    CHECK(m.start_calls == 2);
    CHECK(m.argv_count == 11u);
    CHECK(strcmp(m.argv_seen[8], "192.168.7.2:22") == 0);
    return 0;
}

static int test_flow_failures(void) {
    struct raphael_recovery_ops ops;
    struct mock m;
    char errbuf[128];
    init_ops(&ops);

    memset(&m, 0, sizeof(m));
    m.bootargs = "raphael_recovery=1";
    m.conf = VALID_CONF;
    m.fail_read_bootargs = 1;
    CHECK(raphael_recovery_init_run(&ops, &m, errbuf, sizeof(errbuf)) != 0);
    CHECK(errbuf[0] != '\0');
    CHECK(m.network_calls == 0 && m.start_calls == 0);

    memset(&m, 0, sizeof(m));
    m.bootargs = "raphael_recovery=1";
    m.conf = VALID_CONF;
    m.fail_read_file = 1;
    CHECK(raphael_recovery_init_run(&ops, &m, errbuf, sizeof(errbuf)) != 0);
    CHECK(m.network_calls == 0);

    memset(&m, 0, sizeof(m));
    m.bootargs = "raphael_recovery=1";
    m.conf = "interface=ue0\nipv4=10.0.0.2\n";
    CHECK(raphael_recovery_init_run(&ops, &m, errbuf, sizeof(errbuf)) != 0);
    CHECK(m.network_calls == 0 && m.start_calls == 0);

    memset(&m, 0, sizeof(m));
    m.bootargs = "raphael_recovery=1";
    m.conf = VALID_CONF;
    m.fail_network = 1;
    CHECK(raphael_recovery_init_run(&ops, &m, errbuf, sizeof(errbuf)) != 0);
    CHECK(m.network_calls == 1);
    CHECK(m.dns_calls == 0 && m.prepare_calls == 0 && m.start_calls == 0);

    memset(&m, 0, sizeof(m));
    m.bootargs = "raphael_recovery=1";
    m.conf = VALID_CONF;
    m.fail_dns = 1;
    CHECK(raphael_recovery_init_run(&ops, &m, errbuf, sizeof(errbuf)) != 0);
    CHECK(m.dns_calls == 1);
    CHECK(m.prepare_calls == 0 && m.start_calls == 0);

    memset(&m, 0, sizeof(m));
    m.bootargs = "raphael_recovery=1";
    m.conf = VALID_CONF;
    m.fail_prepare = 1;
    CHECK(raphael_recovery_init_run(&ops, &m, errbuf, sizeof(errbuf)) != 0);
    CHECK(m.prepare_calls == 1 && m.start_calls == 0);

    memset(&m, 0, sizeof(m));
    m.bootargs = "raphael_recovery=1";
    m.conf = VALID_CONF;
    m.fail_start = 1;
    CHECK(raphael_recovery_init_run(&ops, &m, errbuf, sizeof(errbuf)) != 0);
    CHECK(m.start_calls == 1);
    CHECK(errbuf[0] != '\0');
    /* Failure messages never echo network.conf content. */
    CHECK(strstr(errbuf, "10.0.0.2") == NULL);
    return 0;
}

int main(void) {
    if (test_marker() != 0) return 1;
    if (test_network_conf() != 0) return 1;
    if (test_argv_and_log() != 0) return 1;
    if (test_flow_not_recovery() != 0) return 1;
    if (test_flow_recovery_and_idempotent() != 0) return 1;
    if (test_flow_failures() != 0) return 1;
    printf("init_core_host: PASS\n");
    return 0;
}
