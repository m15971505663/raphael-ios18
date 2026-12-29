#!/usr/bin/env bash
# SPDX-License-Identifier: BSD-2-Clause-Patent
# One-shot container-side rootfs assembly helper (T-M2-04, ADR-0006).
#
# Implemented contract stage:
#   - strict argument validation and required-tool checks
#   - IPSW size + sha256 fingerprint verification inside the container
#   - ZIP unpack into a private temporary directory
#   - explicit refusal (exit 4) before publishing an incomplete image:
#     Apple root filesystem extraction/adaptation (DMG/APFS, arm64e PAC)
#     and HFS+ payload population are not implemented in T-M2-04.
#
# Exit codes:
#   0  success (reserved for a future complete assembly implementation)
#   1  input/fingerprint failure
#   2  usage/unpack failure
#   3  missing required container tool
#   4  unsupported assembly stage (explicit refusal, no output image)

set -euo pipefail

die() {
    local rc="$1"
    shift
    printf 'assemble_rootfs: %s\n' "$*" >&2
    exit "$rc"
}

usage() {
    cat >&2 <<'EOF'
usage: assemble_rootfs.sh --ipsw PATH --ipsw-sha256 HEX --ipsw-size BYTES \
    --output PATH --image-size BYTES --sector-size BYTES --volume-label NAME
EOF
}

ipsw=""
expected_sha=""
expected_size=""
output=""
image_size=""
sector_size=""
volume_label=""

while [ "$#" -gt 0 ]; do
    case "$1" in
        --ipsw)
            [ "$#" -ge 2 ] || die 2 "--ipsw requires a value"
            ipsw="$2"
            shift 2
            ;;
        --ipsw-sha256)
            [ "$#" -ge 2 ] || die 2 "--ipsw-sha256 requires a value"
            expected_sha="$2"
            shift 2
            ;;
        --ipsw-size)
            [ "$#" -ge 2 ] || die 2 "--ipsw-size requires a value"
            expected_size="$2"
            shift 2
            ;;
        --output)
            [ "$#" -ge 2 ] || die 2 "--output requires a value"
            output="$2"
            shift 2
            ;;
        --image-size)
            [ "$#" -ge 2 ] || die 2 "--image-size requires a value"
            image_size="$2"
            shift 2
            ;;
        --sector-size)
            [ "$#" -ge 2 ] || die 2 "--sector-size requires a value"
            sector_size="$2"
            shift 2
            ;;
        --volume-label)
            [ "$#" -ge 2 ] || die 2 "--volume-label requires a value"
            volume_label="$2"
            shift 2
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            usage
            die 2 "unknown argument: $1"
            ;;
    esac
done

[ -n "$ipsw" ] || die 2 "missing --ipsw"
[ -n "$expected_sha" ] || die 2 "missing --ipsw-sha256"
[ -n "$expected_size" ] || die 2 "missing --ipsw-size"
[ -n "$output" ] || die 2 "missing --output"
[ -n "$image_size" ] || die 2 "missing --image-size"
[ -n "$sector_size" ] || die 2 "missing --sector-size"
[ -n "$volume_label" ] || die 2 "missing --volume-label"

[[ "$expected_sha" =~ ^[0-9a-f]{64}$ ]] || die 1 "invalid --ipsw-sha256"
[[ "$expected_size" =~ ^[0-9]+$ ]] || die 1 "invalid --ipsw-size"
[[ "$image_size" =~ ^[0-9]+$ ]] || die 1 "invalid --image-size"
[[ "$sector_size" =~ ^[0-9]+$ ]] || die 1 "invalid --sector-size"
[ "$image_size" -gt 0 ] || die 1 "--image-size must be > 0"
[ "$sector_size" -gt 0 ] || die 1 "--sector-size must be > 0"
[ $((image_size % sector_size)) -eq 0 ] || die 1 "--image-size must be sector aligned"

for tool in sha256sum stat unzip mktemp rm; do
    command -v "$tool" >/dev/null 2>&1 || die 3 "missing required container tool: $tool"
done

[ -f "$ipsw" ] || die 1 "IPSW not found: $ipsw"
actual_size="$(stat -c %s "$ipsw")" || die 1 "cannot stat IPSW: $ipsw"
[ "$actual_size" = "$expected_size" ] || \
    die 1 "IPSW size mismatch: got $actual_size expected $expected_size"
sha_line="$(sha256sum "$ipsw")" || die 1 "cannot hash IPSW: $ipsw"
actual_sha="${sha_line%% *}"
[ "$actual_sha" = "$expected_sha" ] || die 1 "IPSW sha256 mismatch"

work="$(mktemp -d "${TMPDIR:-/tmp}/raphael-rootfs.XXXXXX")"
trap 'rm -rf "$work"' EXIT
unpack="$work/ipsw"
if ! unzip -q "$ipsw" -d "$unpack"; then
    die 2 "IPSW unpack failed"
fi
[ -d "$unpack" ] || die 2 "IPSW unpack produced no directory"

# T-M2-04 deliberately stops before creating/publishing an image: turning the
# unpacked Apple payload into a bootable rootfs requires Apple DMG/APFS
# extraction, arm64e PAC adaptation and HFS+ population, none of which are
# implemented or specified by a pinned tool in this task.  Emitting an image
# here would be an incomplete artifact, so fail explicitly.
die 4 "unsupported: Apple root filesystem extraction/adaptation (DMG/APFS, arm64e PAC) and HFS+ payload population are not implemented; refusing to publish incomplete rootfs (image_size=$image_size sector_size=$sector_size volume_label=$volume_label output=$output)"
