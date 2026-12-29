/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Darwin/iOS glue for the recovery init process (T-M2-02).
 *
 * Implements struct raphael_recovery_ops using public POSIX/BSD APIs:
 *   - kern.bootargs read via sysctlbyname() (pinned XNU kern_sysctl.c);
 *   - ue0 IPv4/netmask/up via socket ioctls (SIOCSIFADDR/SIOCSIFNETMASK);
 *   - default route via PF_ROUTE RTM_ADD (EEXIST treated as idempotent);
 *   - /etc/resolv.conf nameserver line write;
 *   - runtime dir / .ssh / authorized_keys permissions check/repair;
 *   - bounded log file + captured dropbear stderr with fork/exec supervision.
 *
 * Device execution, AMFI/entitlements and runtime network behavior are not
 * verified here and remain T-M2-16 evidence.
 */
#include "raphael_recovery_payload.h"
#include "raphael_recovery_init.h"

#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdint.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/sysctl.h>
#include <sys/types.h>
#include <sys/uio.h>
#include <sys/wait.h>
#include <net/if.h>
#include <netinet/in.h>
#include <arpa/inet.h>
#include <unistd.h>

/*
 * Public BSD/Darwin ABI definitions not exported by the iPhoneOS SDK:
 *   - socket ioctl request codes: pinned XNU bsd/sys/sockio.h:83,88,89,91
 *     (the SDK sys/ioctl.h provides _IOW/_IOWR via sys/ioccom.h);
 *   - AF_ROUTE: pinned XNU bsd/sys/socket.h:408;
 *   - route socket message layout/constants: pinned XNU bsd/net/route.h:
 *     75-87 (rt_metrics), 158-171 (rt_msghdr), 192-244 (RTM/RTF/RTA).
 * These are open XNU BSD ABI constants, not Apple private frameworks.
 */
#ifndef AF_ROUTE
#define AF_ROUTE 17
#endif
#ifndef SIOCSIFADDR
#define SIOCSIFADDR _IOW('i', 12, struct ifreq)
#endif
#ifndef SIOCSIFFLAGS
#define SIOCSIFFLAGS _IOW('i', 16, struct ifreq)
#endif
#ifndef SIOCGIFFLAGS
#define SIOCGIFFLAGS _IOWR('i', 17, struct ifreq)
#endif
#ifndef SIOCSIFNETMASK
#define SIOCSIFNETMASK _IOW('i', 22, struct ifreq)
#endif

struct raphael_rt_metrics {
    uint32_t rmx_locks;
    uint32_t rmx_mtu;
    uint32_t rmx_hopcount;
    int32_t rmx_expire;
    uint32_t rmx_recvpipe;
    uint32_t rmx_sendpipe;
    uint32_t rmx_ssthresh;
    uint32_t rmx_rtt;
    uint32_t rmx_rttvar;
    uint32_t rmx_pksent;
    uint32_t rmx_filler[4];
};

struct raphael_rt_msghdr {
    uint16_t rtm_msglen;
    uint8_t rtm_version;
    uint8_t rtm_type;
    uint16_t rtm_index;
    int32_t rtm_flags;
    int32_t rtm_addrs;
    int32_t rtm_pid;
    int32_t rtm_seq;
    int32_t rtm_errno;
    int32_t rtm_use;
    uint32_t rtm_inits;
    struct raphael_rt_metrics rtm_rmx;
};

_Static_assert(sizeof(struct raphael_rt_msghdr) == 92u,
               "XNU bsd/net/route.h rt_msghdr layout");
_Static_assert(offsetof(struct raphael_rt_msghdr, rtm_flags) == 8u,
               "rt_msghdr rtm_flags offset");
_Static_assert(offsetof(struct raphael_rt_msghdr, rtm_addrs) == 12u,
               "rt_msghdr rtm_addrs offset");
_Static_assert(offsetof(struct raphael_rt_msghdr, rtm_errno) == 24u,
               "rt_msghdr rtm_errno offset");
_Static_assert(offsetof(struct raphael_rt_msghdr, rtm_rmx) == 36u,
               "rt_msghdr rtm_rmx offset");

#define RAPHAEL_RTM_VERSION 5
#define RAPHAEL_RTM_ADD 0x1
#define RAPHAEL_RTF_UP 0x1
#define RAPHAEL_RTF_GATEWAY 0x2
#define RAPHAEL_RTF_STATIC 0x800
#define RAPHAEL_RTA_DST 0x1
#define RAPHAEL_RTA_GATEWAY 0x2
#define RAPHAEL_RTA_NETMASK 0x4

struct darwin_ctx {
    int log_fd;
    size_t log_used;
    int log_truncated;
};

static volatile sig_atomic_t g_stop;
static volatile sig_atomic_t g_sigchld;
static volatile pid_t g_child_pid;

static void stop_handler(int signo) {
    (void)signo;
    g_stop = 1;
    if (g_child_pid > 0) {
        (void)kill(g_child_pid, SIGTERM);
    }
}

static void chld_handler(int signo) {
    (void)signo;
    g_sigchld = 1;
}

static int write_all(int fd, const char *buf, size_t len) {
    size_t written = 0;
    while (written < len) {
        ssize_t rc = write(fd, buf + written, len - written);
        if (rc < 0) {
            if (errno == EINTR) {
                continue;
            }
            return -1;
        }
        if (rc == 0) {
            return -1;
        }
        written += (size_t)rc;
    }
    return 0;
}

static int read_bootargs(void *opaque, char *buf, size_t cap,
                         size_t *out_len) {
    size_t len = cap;
    (void)opaque;
    if (buf == NULL || out_len == NULL || cap == 0u) {
        return -1;
    }
    if (sysctlbyname("kern.bootargs", buf, &len, NULL, 0) != 0) {
        return -1;
    }
    if (len > cap) {
        return -1;
    }
    *out_len = len;
    return 0;
}

static int read_file_op(void *opaque, const char *path, char *buf, size_t cap,
                        size_t *out_len) {
    int fd;
    size_t used = 0;
    (void)opaque;
    if (path == NULL || buf == NULL || out_len == NULL || cap == 0u) {
        return -1;
    }
    fd = open(path, O_RDONLY);
    if (fd < 0) {
        return -1;
    }
    for (;;) {
        char extra;
        ssize_t rc;
        if (used >= cap) {
            /* Reject files larger than the caller-bound configuration cap. */
            rc = read(fd, &extra, 1);
            if (rc < 0 && errno == EINTR) {
                continue;
            }
            (void)close(fd);
            return -1;
        }
        rc = read(fd, buf + used, cap - used);
        if (rc < 0) {
            if (errno == EINTR) {
                continue;
            }
            (void)close(fd);
            return -1;
        }
        if (rc == 0) {
            break;
        }
        used += (size_t)rc;
    }
    (void)close(fd);
    *out_len = used;
    return 0;
}

static int mkdir_private(const char *path) {
    struct stat st;
    if (mkdir(path, 0700) != 0 && errno != EEXIST) {
        return -1;
    }
    if (lstat(path, &st) != 0 || !S_ISDIR(st.st_mode) ||
        S_ISLNK(st.st_mode)) {
        return -1;
    }
    if (chmod(path, 0700) != 0) {
        return -1;
    }
    return 0;
}

static int prepare_runtime(void *opaque) {
    struct darwin_ctx *ctx = (struct darwin_ctx *)opaque;
    char parent[sizeof(RAPHAEL_RECOVERY_AUTHORIZED_KEYS_PATH)];
    char *slash;
    struct stat st;
    char log_path[160];
    int written;

    if (ctx == NULL || getuid() != 0) {
        return -1;
    }
    if (mkdir_private(RAPHAEL_RECOVERY_RUNTIME_DIR) != 0) {
        return -1;
    }
    if (mkdir_private(RAPHAEL_RECOVERY_LOG_DIR) != 0) {
        return -1;
    }
    if (strlen(RAPHAEL_RECOVERY_AUTHORIZED_KEYS_PATH) >= sizeof(parent)) {
        return -1;
    }
    (void)snprintf(parent, sizeof(parent), "%s",
                   RAPHAEL_RECOVERY_AUTHORIZED_KEYS_PATH);
    slash = strrchr(parent, '/');
    if (slash == NULL || slash == parent) {
        return -1;
    }
    *slash = '\0';
    if (mkdir_private(parent) != 0) {
        return -1;
    }
    /* Never overwrite authorized_keys content; repair permissions only. */
    if (lstat(RAPHAEL_RECOVERY_AUTHORIZED_KEYS_PATH, &st) != 0 ||
        !S_ISREG(st.st_mode) || S_ISLNK(st.st_mode) || st.st_size <= 0) {
        return -1;
    }
    if (chmod(RAPHAEL_RECOVERY_AUTHORIZED_KEYS_PATH, 0600) != 0) {
        return -1;
    }
    written = snprintf(log_path, sizeof(log_path), "%s/init.log",
                       RAPHAEL_RECOVERY_LOG_DIR);
    if (written <= 0 || (size_t)written >= sizeof(log_path)) {
        return -1;
    }
    if (ctx->log_fd >= 0) {
        (void)close(ctx->log_fd);
        ctx->log_fd = -1;
    }
    ctx->log_fd = open(log_path, O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW,
                       0600);
    if (ctx->log_fd < 0) {
        return -1;
    }
    ctx->log_used = 0;
    ctx->log_truncated = 0;
    return 0;
}

static int set_sockaddr_addr(const char *ifname, int request,
                             const char *ipv4, in_addr_t mask_host) {
    int fd = socket(AF_INET, SOCK_DGRAM, 0);
    struct ifreq ifr;
    struct sockaddr_in *sin;
    int rc;
    if (fd < 0) {
        return -1;
    }
    memset(&ifr, 0, sizeof(ifr));
    if (strlen(ifname) >= sizeof(ifr.ifr_name)) {
        (void)close(fd);
        return -1;
    }
    (void)snprintf(ifr.ifr_name, sizeof(ifr.ifr_name), "%s", ifname);
    memset(&ifr.ifr_addr, 0, sizeof(ifr.ifr_addr));
    sin = (struct sockaddr_in *)&ifr.ifr_addr;
    sin->sin_len = (uint8_t)sizeof(*sin);
    sin->sin_family = AF_INET;
    if (mask_host != 0u) {
        sin->sin_addr.s_addr = htonl(mask_host);
    } else if (inet_pton(AF_INET, ipv4, &sin->sin_addr) != 1) {
        (void)close(fd);
        return -1;
    }
    rc = ioctl(fd, request, &ifr);
    (void)close(fd);
    return rc == 0 ? 0 : -1;
}

static int add_default_route(const char *gateway, const char *ifname) {
    int fd;
    unsigned char msg[256];
    struct raphael_rt_msghdr *rtm;
    struct sockaddr_in dst;
    struct sockaddr_in gw;
    struct sockaddr_in mask;
    size_t off;
    ssize_t rc;

    fd = socket(AF_ROUTE, SOCK_RAW, 0);
    if (fd < 0) {
        return -1;
    }
    memset(msg, 0, sizeof(msg));
    rtm = (struct raphael_rt_msghdr *)msg;
    off = sizeof(struct raphael_rt_msghdr);
    if (off + 3u * sizeof(struct sockaddr_in) > sizeof(msg)) {
        (void)close(fd);
        return -1;
    }
    memset(&dst, 0, sizeof(dst));
    dst.sin_len = (uint8_t)sizeof(dst);
    dst.sin_family = AF_INET;
    dst.sin_addr.s_addr = htonl(INADDR_ANY);
    memset(&gw, 0, sizeof(gw));
    gw.sin_len = (uint8_t)sizeof(gw);
    gw.sin_family = AF_INET;
    if (inet_pton(AF_INET, gateway, &gw.sin_addr) != 1) {
        (void)close(fd);
        return -1;
    }
    memset(&mask, 0, sizeof(mask));
    mask.sin_len = (uint8_t)sizeof(mask);
    mask.sin_family = AF_INET;
    mask.sin_addr.s_addr = htonl(INADDR_ANY);
    memcpy(msg + off, &dst, sizeof(dst));
    off += sizeof(dst);
    memcpy(msg + off, &gw, sizeof(gw));
    off += sizeof(gw);
    memcpy(msg + off, &mask, sizeof(mask));
    off += sizeof(mask);
    rtm->rtm_msglen = (uint16_t)off;
    rtm->rtm_version = RAPHAEL_RTM_VERSION;
    rtm->rtm_type = RAPHAEL_RTM_ADD;
    rtm->rtm_flags = RAPHAEL_RTF_UP | RAPHAEL_RTF_GATEWAY | RAPHAEL_RTF_STATIC;
    rtm->rtm_addrs = RAPHAEL_RTA_DST | RAPHAEL_RTA_GATEWAY | RAPHAEL_RTA_NETMASK;
    rtm->rtm_pid = (int32_t)getpid();
    rtm->rtm_seq = 1;
    rtm->rtm_index = (uint16_t)if_nametoindex(ifname);
    if (rtm->rtm_index == 0u) {
        (void)close(fd);
        return -1;
    }
    do {
        rc = write(fd, msg, off);
    } while (rc < 0 && errno == EINTR);
    if (rc < 0) {
        int saved = errno;
        (void)close(fd);
        return saved == EEXIST ? 0 : -1;
    }
    {
        struct raphael_rt_msghdr ack;
        int err = 0;
        memset(&ack, 0, sizeof(ack));
        for (;;) {
            rc = read(fd, &ack, sizeof(ack));
            if (rc < 0 && errno == EINTR) {
                continue;
            }
            break;
        }
        if (rc < 0) {
            (void)close(fd);
            return -1;
        }
        if ((size_t)rc >= sizeof(ack)) {
            err = ack.rtm_errno;
        }
        (void)close(fd);
        if (err == 0 || err == EEXIST) {
            return 0;
        }
        return -1;
    }
}

static int configure_network(void *opaque,
                             const struct raphael_recovery_net_config *net) {
    int fd;
    struct ifreq ifr;
    in_addr_t mask;
    (void)opaque;
    if (net == NULL || net->prefix_len == 0u || net->prefix_len > 32u) {
        return -1;
    }
    if (if_nametoindex(net->interface) == 0u) {
        return -1;
    }
    fd = socket(AF_INET, SOCK_DGRAM, 0);
    if (fd < 0) {
        return -1;
    }
    memset(&ifr, 0, sizeof(ifr));
    if (strlen(net->interface) >= sizeof(ifr.ifr_name)) {
        (void)close(fd);
        return -1;
    }
    (void)snprintf(ifr.ifr_name, sizeof(ifr.ifr_name), "%s", net->interface);
    if (ioctl(fd, SIOCGIFFLAGS, &ifr) != 0) {
        (void)close(fd);
        return -1;
    }
    ifr.ifr_flags = (short)(ifr.ifr_flags | IFF_UP);
    if (ioctl(fd, SIOCSIFFLAGS, &ifr) != 0) {
        (void)close(fd);
        return -1;
    }
    (void)close(fd);
    if (set_sockaddr_addr(net->interface, SIOCSIFADDR, net->ipv4, 0u) != 0) {
        return -1;
    }
    mask = (in_addr_t)(0xFFFFFFFFu << (32u - net->prefix_len));
    if (set_sockaddr_addr(net->interface, SIOCSIFNETMASK, NULL, mask) != 0) {
        return -1;
    }
    return add_default_route(net->gateway, net->interface);
}

static int configure_dns(void *opaque, const char *dns_ipv4) {
    int fd;
    char line[64];
    int written;
    (void)opaque;
    if (dns_ipv4 == NULL) {
        return -1;
    }
    written = snprintf(line, sizeof(line), "nameserver %s\n", dns_ipv4);
    if (written <= 0 || (size_t)written >= sizeof(line)) {
        return -1;
    }
    fd = open("/etc/resolv.conf", O_WRONLY | O_CREAT | O_TRUNC, 0644);
    if (fd < 0) {
        return -1;
    }
    if (write_all(fd, line, (size_t)written) != 0 || fsync(fd) != 0) {
        (void)close(fd);
        return -1;
    }
    if (close(fd) != 0) {
        return -1;
    }
    return 0;
}

static int log_line(void *opaque, const char *line, size_t len) {
    struct darwin_ctx *ctx = (struct darwin_ctx *)opaque;
    size_t accepted;
    if (ctx == NULL || line == NULL) {
        return -1;
    }
    if (ctx->log_fd < 0) {
        /* Non-recovery or pre-runtime messages go to launchd's stderr log. */
        return write_all(STDERR_FILENO, line, len);
    }
    accepted = raphael_recovery_log_accept(
        ctx->log_used, RAPHAEL_RECOVERY_LOG_BYTES_LIMIT, len);
    if (accepted > 0u) {
        if (write_all(ctx->log_fd, line, accepted) != 0) {
            return -1;
        }
        ctx->log_used += accepted;
    }
    if (accepted < len && ctx->log_truncated == 0) {
        static const char marker[] =
            "raphael-recovery-init: log limit reached\n";
        size_t marker_len = sizeof(marker) - 1u;
        size_t remaining = RAPHAEL_RECOVERY_LOG_BYTES_LIMIT - ctx->log_used;
        size_t to_write = marker_len < remaining ? marker_len : remaining;
        if (to_write > 0u) {
            if (write_all(ctx->log_fd, marker, to_write) != 0) {
                return -1;
            }
            ctx->log_used += to_write;
        }
        ctx->log_truncated = 1;
    }
    return 0;
}

static int start_dropbear(void *opaque, char *const argv[]) {
    struct darwin_ctx *ctx = (struct darwin_ctx *)opaque;
    int pipefd[2];
    pid_t pid;
    int status = 0;
    int exited = 0;
    struct sigaction sa_chld;
    struct sigaction sa_stop;
    struct sigaction sa_old_chld;
    struct sigaction sa_old_stop;
    struct sigaction sa_old_hup;

    if (ctx == NULL || argv == NULL || argv[0] == NULL || ctx->log_fd < 0) {
        return -1;
    }
    if (pipe(pipefd) != 0) {
        return -1;
    }
    pid = fork();
    if (pid < 0) {
        (void)close(pipefd[0]);
        (void)close(pipefd[1]);
        return -1;
    }
    if (pid == 0) {
        (void)close(pipefd[0]);
        if (dup2(pipefd[1], STDOUT_FILENO) < 0 ||
            dup2(pipefd[1], STDERR_FILENO) < 0) {
            _exit(126);
        }
        if (pipefd[1] > STDERR_FILENO) {
            (void)close(pipefd[1]);
        }
        execv(argv[0], argv);
        _exit(127);
    }
    (void)close(pipefd[1]);
    memset(&sa_chld, 0, sizeof(sa_chld));
    sa_chld.sa_handler = chld_handler;
    (void)sigemptyset(&sa_chld.sa_mask);
    sa_chld.sa_flags = 0;
    memset(&sa_stop, 0, sizeof(sa_stop));
    sa_stop.sa_handler = stop_handler;
    (void)sigemptyset(&sa_stop.sa_mask);
    sa_stop.sa_flags = 0;
    (void)sigaction(SIGCHLD, &sa_chld, &sa_old_chld);
    (void)sigaction(SIGTERM, &sa_stop, &sa_old_stop);
    (void)sigaction(SIGINT, &sa_stop, NULL);
    (void)sigaction(SIGHUP, &sa_stop, &sa_old_hup);
    g_child_pid = pid;
    g_stop = 0;
    g_sigchld = 0;

    for (;;) {
        char buf[1024];
        ssize_t rc;
        pid_t waited;
        if (g_sigchld) {
            g_sigchld = 0;
            waited = waitpid(pid, &status, WNOHANG);
            if (waited == pid) {
                exited = 1;
                break;
            }
        }
        if (g_stop) {
            (void)kill(pid, SIGTERM);
            break;
        }
        rc = read(pipefd[0], buf, sizeof(buf));
        if (rc < 0) {
            if (errno == EINTR) {
                continue;
            }
            break;
        }
        if (rc == 0) {
            break;
        }
        (void)log_line(ctx, buf, (size_t)rc);
    }
    (void)close(pipefd[0]);
    if (g_stop && !exited) {
        while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {
        }
        exited = 1;
    } else if (!exited) {
        while (waitpid(pid, &status, 0) < 0) {
            if (errno == EINTR) {
                continue;
            }
            break;
        }
        exited = 1;
    }
    g_child_pid = 0;
    (void)sigaction(SIGCHLD, &sa_old_chld, NULL);
    (void)sigaction(SIGTERM, &sa_old_stop, NULL);
    (void)sigaction(SIGHUP, &sa_old_hup, NULL);
    if (g_stop) {
        return 0;
    }
    if (WIFEXITED(status) && WEXITSTATUS(status) == 0) {
        return 0;
    }
    (void)log_line(ctx, "raphael-recovery-init: dropbear exited\n",
                   sizeof("raphael-recovery-init: dropbear exited\n") - 1u);
    return -1;
}

int main(int argc, char **argv) {
    struct darwin_ctx ctx;
    struct raphael_recovery_ops ops;
    char errbuf[192];
    char message[256];
    int rc;

    (void)argc;
    (void)argv;
    ctx.log_fd = -1;
    ctx.log_used = 0;
    ctx.log_truncated = 0;
    ops.read_bootargs = read_bootargs;
    ops.read_file = read_file_op;
    ops.prepare_runtime = prepare_runtime;
    ops.configure_network = configure_network;
    ops.configure_dns = configure_dns;
    ops.log_line = log_line;
    ops.start_dropbear = start_dropbear;

    rc = raphael_recovery_init_run(&ops, &ctx, errbuf, sizeof(errbuf));
    if (rc != 0) {
        int written = snprintf(message, sizeof(message), "%s\n",
                               errbuf[0] != '\0' ? errbuf : "raphael-recovery-init: failed");
        if (written > 0) {
            size_t len = (size_t)written < sizeof(message)
                             ? (size_t)written
                             : sizeof(message) - 1u;
            (void)write_all(STDERR_FILENO, message, len);
            if (ctx.log_fd >= 0) {
                (void)write_all(ctx.log_fd, message, len);
            }
        }
    }
    if (ctx.log_fd >= 0) {
        (void)close(ctx.log_fd);
    }
    return rc == 0 ? 0 : 1;
}
