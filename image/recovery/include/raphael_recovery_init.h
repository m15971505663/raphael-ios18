/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Portable core contract for the recovery init process (T-M2-02).
 *
 * The marker/network-config/dropbear-argv logic is kept OS-independent so it
 * can be compiled and tested on the Linux host.  The Darwin glue in
 * src/init_darwin.c implements the syscall/network/process operations.
 *
 * Sources:
 *   - boot/recovery/README.md sections 4/5/7 (init flow, network constants,
 *     dropbear runtime arguments, bounded logs, failure semantics)
 *   - boot/common/include/raphael_recovery_payload.h (frozen constants)
 */
#ifndef RAPHAEL_RECOVERY_INIT_H
#define RAPHAEL_RECOVERY_INIT_H

#include <stddef.h>

/* Bounded sizes: contract boot/recovery/README.md 4.2/5.1/7.2 requires
 * lightweight bounded recovery logs and single-pass parsing; values are
 * implementation bounds documented in image/recovery/README.md. */
#define RAPHAEL_RECOVERY_BOOTARGS_MAX 4096u
#define RAPHAEL_RECOVERY_CONFIG_MAX 4096u
#define RAPHAEL_RECOVERY_LOG_BYTES_LIMIT 65536u

struct raphael_recovery_net_config {
    char interface[8];
    char ipv4[16];
    unsigned int prefix_len;
    char gateway[16];
    char dns[16];
    unsigned int log_udp_port;
    unsigned int ssh_port;
};

#define RAPHAEL_RECOVERY_DROPBEAR_ARG_MAX 16
struct raphael_recovery_invocation {
    char sshd_path[96];
    char listen_addr[32];
    char pidfile[128];
    char *argv[RAPHAEL_RECOVERY_DROPBEAR_ARG_MAX];
};

/*
 * OS operations supplied by the Darwin glue (or a host test mock).
 * All functions return 0 on success, -1 on failure.
 *   log_line: bounded informational/error log line; content must never
 *             include authorized_keys material or full bootargs.
 */
struct raphael_recovery_ops {
    int (*read_bootargs)(void *ctx, char *buf, size_t cap, size_t *out_len);
    int (*read_file)(void *ctx, const char *path, char *buf, size_t cap,
                     size_t *out_len);
    int (*prepare_runtime)(void *ctx);
    int (*configure_network)(void *ctx,
                             const struct raphael_recovery_net_config *net);
    int (*configure_dns)(void *ctx, const char *dns_ipv4);
    int (*log_line)(void *ctx, const char *line, size_t len);
    int (*start_dropbear)(void *ctx, char *const argv[]);
};

/* Returns 1 iff bootargs contains the exact recovery profile marker token. */
int raphael_recovery_bootargs_has_marker(const char *bootargs, size_t len);

/* Strictly parses and validates network.conf against the contract header. */
int raphael_recovery_parse_network_conf(
    const char *text, size_t len, struct raphael_recovery_net_config *out);

/* Builds the fixed dropbear argv (no shell, no password/forwarding). */
int raphael_recovery_build_dropbear_argv(
    const struct raphael_recovery_net_config *net,
    struct raphael_recovery_invocation *out);

/* Pure bounded-log accounting: accepted bytes for an incoming chunk. */
size_t raphael_recovery_log_accept(size_t used, size_t limit,
                                   size_t incoming_len);

/*
 * Runs the recovery init flow; returns 0 when marker is absent (no network
 * touched) or when the dropbear supervision completes cleanly; returns -1 on
 * any configuration/operation failure with a fixed error message in errbuf.
 */
int raphael_recovery_init_run(const struct raphael_recovery_ops *ops,
                              void *ctx, char *errbuf, size_t errcap);

#endif /* RAPHAEL_RECOVERY_INIT_H */
