/* SPDX-License-Identifier: BSD-2-Clause-Patent */
/*
 * Recovery diagnostic payload contract for raphael-ios18 (T-M2-01,
 * docs/adr/0009-recovery-payload-abi.md, boot/recovery/README.md).
 *
 * This is a contract header only: it defines the frozen constants shared by
 * the payload build (image/recovery/, T-M2-02), the recovery init/launchd
 * configuration and the host contract tests. It contains no implementation,
 * no hardware constants beyond the sourced project contract values, and no
 * private data. It is freestanding C11 so host tests can include it without
 * libc.
 *
 * Sources:
 *   - network endpoint/port: boards/raphael/board.toml [usb].host_address
 *     (192.168.7.1), [usb].device_address (192.168.7.2), [usb].log_udp_port
 *     (5140), docs/ARCHITECTURE.md#8.2 (ue0);
 *   - prefix length /24, default route and DNS at the USB host endpoint:
 *     boot/recovery/README.md#network and docs/TASKS.md T-M2-01;
 *   - init/launchd/keys paths and recovery profile marker: this contract
 *     (boot/recovery/README.md); the marker boot-arg is pending registration
 *     in kernel/subsystems/core-kernel/manifest.toml and
 *     boards/profiles/recovery.toml (see the ADR blockers).
 */
#ifndef RAPHAEL_RECOVERY_PAYLOAD_H
#define RAPHAEL_RECOVERY_PAYLOAD_H

#include <stdint.h>

#define RAPHAEL_RECOVERY_PAYLOAD_CONTRACT_VERSION 1u

/* Target ABI / outer payload format identifiers in manifest.json. */
#define RAPHAEL_RECOVERY_TARGET_ABI_DARWIN_MACHO_ARM64 1u
#define RAPHAEL_RECOVERY_PAYLOAD_FORMAT_USTAR 1u

/* USB CDC-ECM diagnostic network (docs/ARCHITECTURE.md#8.2). */
#define RAPHAEL_RECOVERY_NET_IFNAME "ue0"
#define RAPHAEL_RECOVERY_NET_DEVICE_IPV4 "192.168.7.2"
#define RAPHAEL_RECOVERY_NET_HOST_IPV4 "192.168.7.1"
#define RAPHAEL_RECOVERY_NET_PREFIX_LEN 24u
#define RAPHAEL_RECOVERY_NET_GATEWAY_IPV4 "192.168.7.1"
#define RAPHAEL_RECOVERY_NET_DNS_IPV4 "192.168.7.1"
#define RAPHAEL_RECOVERY_LOG_UDP_PORT 5140u
#define RAPHAEL_RECOVERY_SSH_PORT 22u

/*
 * Recovery profile marker read from sysctl kern.bootargs. The marker must be
 * registered as a boot-arg in the owning subsystem manifest and added to
 * boards/profiles/recovery.toml before device integration; it is not
 * registered in T-M2-01.
 */
#define RAPHAEL_RECOVERY_PROFILE_BOOTARG "raphael_recovery=1"
#define RAPHAEL_RECOVERY_PROFILE_MARKER "raphael_recovery"

/* Payload installation paths (inside the recovery root / rootfs payload). */
#define RAPHAEL_RECOVERY_INIT_PATH "/usr/local/libexec/raphael-recovery/init"
#define RAPHAEL_RECOVERY_SSHD_PATH "/usr/local/libexec/raphael-recovery/dropbear"
#define RAPHAEL_RECOVERY_CONFIG_DIR "/etc/raphael/recovery"
#define RAPHAEL_RECOVERY_NETWORK_CONFIG_PATH "/etc/raphael/recovery/network.conf"
#define RAPHAEL_RECOVERY_AUTHORIZED_KEYS_PATH "/private/var/root/.ssh/authorized_keys"
#define RAPHAEL_RECOVERY_LAUNCHD_PLIST_PATH "/System/Library/LaunchDaemons/org.raphael.recovery.plist"
#define RAPHAEL_RECOVERY_RUNTIME_DIR "/private/var/tmp/raphael-recovery"
#define RAPHAEL_RECOVERY_LOG_DIR "/private/var/log/raphael-recovery"

#define RAPHAEL_RECOVERY_STATIC_ASSERT(cond, msg) _Static_assert((cond), msg)

RAPHAEL_RECOVERY_STATIC_ASSERT(RAPHAEL_RECOVERY_PAYLOAD_CONTRACT_VERSION == 1u,
                               "recovery payload contract version must stay explicit");
RAPHAEL_RECOVERY_STATIC_ASSERT(RAPHAEL_RECOVERY_TARGET_ABI_DARWIN_MACHO_ARM64 == 1u,
                               "target ABI identifier changed");
RAPHAEL_RECOVERY_STATIC_ASSERT(RAPHAEL_RECOVERY_PAYLOAD_FORMAT_USTAR == 1u,
                               "payload format identifier changed");
RAPHAEL_RECOVERY_STATIC_ASSERT(RAPHAEL_RECOVERY_NET_PREFIX_LEN == 24u,
                               "USB ECM recovery subnet must remain /24");
RAPHAEL_RECOVERY_STATIC_ASSERT(RAPHAEL_RECOVERY_LOG_UDP_PORT == 5140u,
                               "kernel log UDP port is fixed by board.toml [usb]");
RAPHAEL_RECOVERY_STATIC_ASSERT(RAPHAEL_RECOVERY_SSH_PORT == 22u,
                               "recovery SSH port is fixed by the contract");

#endif /* RAPHAEL_RECOVERY_PAYLOAD_H */
