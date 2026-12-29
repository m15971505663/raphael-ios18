#!/bin/sh
# SPDX-License-Identifier: BSD-2-Clause-Patent
#
# raphael early boot fix (T-M2-13/T-M2-14, docs/ARCHITECTURE.md 6.2/6.3).
#
# Runs once at boot from LaunchDaemon org.raphael.earlyfix (RunAtLoad, not
# KeepAlive), idempotently:
#   1. sets kern.sweet_surf_rowalign=2 so IOSurface row pitch is 64-byte
#      aligned (evidence: 2026-12-26-firstboot / 2026-12-26-display-seam);
#   2. repairs container entries created by containermanagerd as
#      nobody(4294967294):000 under /private/var/containers/{Shared,Data}
#      to mobile 501:501 with u+rwX,go-rwx (evidence: 2026-12-26-opt4,
#      2026-12-27-bluetooth-wifi; same 501:501 owner as the baseline fix);
#   3. reads the XNU read-only boot metadata sysctls
#      kern.raphael_boot_version / kern.raphael_kernel_sha256 (core/0006,
#      populated from /chosen by boot/integrate.py; missing/invalid is
#      degraded and visible);
#   4. writes bounded log /private/var/tmp/raphael-earlyfix.log and health
#      marker /private/var/tmp/raphael-boot-healthy (overwritten, never
#      grows across boots).
#
# Host tests may set RAPHAEL_EARLYFIX_ROOT to an absolute temporary fixture
# directory; on device it is unset and paths resolve from /.
set -u
umask 022

ROOT_PREFIX="${RAPHAEL_EARLYFIX_ROOT:-}"
if [ -n "$ROOT_PREFIX" ]; then
  case "$ROOT_PREFIX" in
    /*) ;;
    *)
      echo "raphael-earlyfix: fixture root must be absolute" >&2
      exit 2
      ;;
  esac
  if [ ! -d "$ROOT_PREFIX" ]; then
    echo "raphael-earlyfix: fixture root is not a directory" >&2
    exit 2
  fi
fi

TMP_DIR="${ROOT_PREFIX}/private/var/tmp"
LOG_PATH="${TMP_DIR}/raphael-earlyfix.log"
MARKER_PATH="${TMP_DIR}/raphael-boot-healthy"

if ! mkdir -p "$TMP_DIR"; then
  echo "raphael-earlyfix: cannot create $TMP_DIR" >&2
  exit 1
fi
if ! : > "$LOG_PATH"; then
  echo "raphael-earlyfix: cannot write $LOG_PATH" >&2
  exit 1
fi

EARLYFIX_STATUS="ok"
EARLYFIX_REPAIRED=0
EARLYFIX_FAILED=0
ROWALIGN_RC="skipped"
BOOT_VERSION="unknown"
KERNEL_SHA="unknown"
BOOTINFO_STATUS="missing"

log_line() {
  printf '%s\n' "$*" >> "$LOG_PATH"
}

# 1. Runtime display surface alignment.
if command -v sysctl >/dev/null 2>&1; then
  if sysctl -w kern.sweet_surf_rowalign=2 >>"$LOG_PATH" 2>&1; then
    ROWALIGN_RC="ok"
  else
    ROWALIGN_RC="error"
    EARLYFIX_STATUS="degraded"
    log_line "raphael-earlyfix: warning: sysctl kern.sweet_surf_rowalign=2 failed"
  fi
else
  ROWALIGN_RC="missing"
  EARLYFIX_STATUS="degraded"
  log_line "raphael-earlyfix: warning: sysctl not found"
fi

# 2. Boot metadata from XNU read-only sysctls (T-M2-14; /chosen properties
#    stamped by boot/integrate.py and loaded by core/0006). Missing or
#    malformed metadata keeps the defaults and marks the marker degraded.
if command -v sysctl >/dev/null 2>&1; then
  boot_version_raw=""
  kernel_sha_raw=""
  metadata_ok=1
  if ! boot_version_raw=$(sysctl -n kern.raphael_boot_version 2>/dev/null); then
    boot_version_raw=""
    metadata_ok=0
  fi
  if [ -n "$boot_version_raw" ] && [ "${#boot_version_raw}" -le 63 ]; then
    case "$boot_version_raw" in
      *[!A-Za-z0-9._+-]*) metadata_ok=0 ;;
      *) BOOT_VERSION="$boot_version_raw" ;;
    esac
  else
    metadata_ok=0
  fi
  if ! kernel_sha_raw=$(sysctl -n kern.raphael_kernel_sha256 2>/dev/null); then
    kernel_sha_raw=""
    metadata_ok=0
  fi
  if [ "${#kernel_sha_raw}" -eq 64 ]; then
    case "$kernel_sha_raw" in
      *[!0-9a-f]*) metadata_ok=0 ;;
      *) KERNEL_SHA="$kernel_sha_raw" ;;
    esac
  else
    metadata_ok=0
  fi
  if [ "$metadata_ok" -eq 1 ]; then
    BOOTINFO_STATUS="ok"
  else
    BOOTINFO_STATUS="error"
    EARLYFIX_STATUS="degraded"
    log_line "raphael-earlyfix: warning: boot metadata unavailable or invalid"
  fi
else
  BOOTINFO_STATUS="missing"
  EARLYFIX_STATUS="degraded"
  log_line "raphael-earlyfix: warning: sysctl not found (boot metadata)"
fi

# 3. Repair containermanagerd nobody(4294967294):000 entries (audit uids only;
#    never touches host outside ROOT_PREFIX/device root).
repair_base() {
  repair_dir="$1"
  if [ ! -d "$repair_dir" ]; then
    return 0
  fi
  repair_matches=$(find "$repair_dir" -xdev -uid 4294967294 -gid 0 -print 2>>"$LOG_PATH")
  find_rc=$?
  if [ "$find_rc" -ne 0 ]; then
    EARLYFIX_STATUS="degraded"
    EARLYFIX_FAILED=$((EARLYFIX_FAILED + 1))
    log_line "raphael-earlyfix: find failed for $repair_dir rc=$find_rc"
    return 0
  fi
  if [ -z "$repair_matches" ]; then
    return 0
  fi
  old_ifs=$IFS
  IFS='
'
  set -f
  for repair_path in $repair_matches; do
    if [ -z "$repair_path" ]; then
      continue
    fi
    if chown 501:501 "$repair_path" && chmod u+rwX,go-rwx "$repair_path"; then
      EARLYFIX_REPAIRED=$((EARLYFIX_REPAIRED + 1))
    else
      EARLYFIX_STATUS="degraded"
      EARLYFIX_FAILED=$((EARLYFIX_FAILED + 1))
      log_line "raphael-earlyfix: failed to repair $repair_path"
    fi
  done
  set +f
  IFS=$old_ifs
}

repair_base "${ROOT_PREFIX}/private/var/containers/Shared"
repair_base "${ROOT_PREFIX}/private/var/containers/Data"

# 4. Bounded log + boot health marker (rewrite atomically each run).
kernel_release=$(uname -r 2>/dev/null || printf 'unknown')
now_epoch=$(date +%s 2>/dev/null || printf '0')
now_iso=$(date -u +%Y-%m-%dT%H:%M:%SZ 2>/dev/null || printf 'unknown')
log_line "raphael-earlyfix: status=$EARLYFIX_STATUS repaired=$EARLYFIX_REPAIRED failed=$EARLYFIX_FAILED rowalign=$ROWALIGN_RC bootinfo=$BOOTINFO_STATUS boot_version=$BOOT_VERSION kernel_sha=$KERNEL_SHA"

marker_tmp="${MARKER_PATH}.tmp"
if {
  printf 'status=%s\n' "$EARLYFIX_STATUS"
  printf 'boot_version=%s\n' "$BOOT_VERSION"
  printf 'kernel_sha=%s\n' "$KERNEL_SHA"
  printf 'time=%s\n' "$now_iso"
  printf 'epoch=%s\n' "$now_epoch"
  printf 'kernel=%s\n' "$kernel_release"
  printf 'rowalign=%s\n' "$ROWALIGN_RC"
  printf 'bootinfo=%s\n' "$BOOTINFO_STATUS"
  printf 'repaired=%s\n' "$EARLYFIX_REPAIRED"
  printf 'failed=%s\n' "$EARLYFIX_FAILED"
} > "$marker_tmp" && mv -f "$marker_tmp" "$MARKER_PATH"; then
  :
else
  rm -f "$marker_tmp" 2>/dev/null || true
  log_line "raphael-earlyfix: failed to write health marker"
  exit 1
fi

if [ "$EARLYFIX_STATUS" = "ok" ]; then
  exit 0
fi
exit 1
