# SPDX-License-Identifier: BSD-2-Clause-Patent
"""T-M1-76: host tests for the builtin TrustCache/AMFI/img4 runtime patch.

Compiles the raphael_trust_runtime.c delivered by core/0012 against a
self-contained declaration shim (extracted from a base64 tarball generated
from the pinned libkern interface.h/amfi.h and the CI-restored
xnu-8796.101.5 TrustCache headers, struct sizes/offsets cross-verified)
and exercises: startup registration, trust_cache_runtime_init check chain,
packed v0/v1/v2 module loading, linked-list state, CDHash/UUID queries,
per-version capabilities, fail-closed img4/OSEntitlements callbacks, plus
a Python model cross-validation and four compiled mutation negative cases.
Catches: registration failure, wrong interface versions/ABI, fake query
hits/misses, linked-list corruption, buffer-overflow acceptance on hostile
module headers, fail-open verification or entitlement paths.
"""

from __future__ import annotations

import base64
import io
import pathlib
import struct
import subprocess
import tarfile
import tempfile
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
PATCH_REL = "core/0013-builtin-trust-runtime-interfaces.patch"
PATCH_DIR = ROOT / "kernel" / "patches" / "xnu-11215.81.4"
PATCH_PATH = PATCH_DIR / PATCH_REL
LICENSE_PATH = PATCH_PATH.with_name(PATCH_PATH.name + ".license")
SERIES_PATH = PATCH_DIR / "series"
RUNTIME_REL = "libkern/amfi/raphael_trust_runtime.c"
CONF_REL = "libkern/conf/files"
EXPECTED_SERIES = [
    "link/0001-add-external-module-object-link-hook.patch",
    "core/0001-adapt-darwinloader-boot-args-and-call-external-bringup.patch",
    "core/0002-add-built-in-apple-oss-hfs-filesystem.patch",
    "core/0003-bind-read-only-ufs-root-to-hfs-mount.patch",
    "core/0004-start-usb-glue-before-root-mount.patch",
    "core/0005-enable-read-write-hfs-root-with-flush-durability.patch",
    "core/0006-expose-boot-metadata-from-chosen-for-health-marker.patch",
    "core/0007-add-overnight-arm-init-checkpoint-bars-for-m1-window.patch",
    "core/0008-defer-kprintf.patch",
    "core/0009-gate-pre-oslog-vprintf-on-guard-experiment-branch.patch",
    "core/0010-expand-arm-vm-init-early-l3-window-by-one-twig.patch",
    "core/0011-add-software-crypto-functions-runtime-and-registration.patch",
    "core/0012-make-read-random-and-write-random-safe-before-prng-install.patch",
    "core/0013-builtin-trust-runtime-interfaces.patch",
    "core/0014-add-bsd-init-stage-trace-probes-for-guard.patch",
    "core/0015-builtin-platform-expert-personality.patch",
    "core/0016-add-pe-lockdown-and-expert-start-probes-for-guard.patch",
    "core/0017-route-sm8150-vtimer-ppi19-through-gicv3-group1-irq.patch",
    "core/0018-draw-guard-timer-irq-count-bars-for-exp46.patch",
    "core/0019-register-raphael-boot-cpu-and-set-max-cpus.patch",
    "core/0020-add-exp47-boot-cpu-and-timer-dual-count-guard-probes.patch",
    "core/0021-add-built-in-libpthread-kernel-provider-for-raphael.patch",
]
STRICT_FLAGS = [
    "clang",
    "-std=c11",
    "-O2",
    "-Wall",
    "-Wextra",
    "-Werror",
    "-Wshorten-64-to-32",
    "-Wsign-conversion",
    "-Wimplicit-int-conversion",
    "-Wcast-align",
    "-DKERNEL=1",
    "-DKERNEL_PRIVATE",
    "-DXNU_KERNEL_PRIVATE=1",
    "-DMACH_KERNEL_PRIVATE=1",
]

SHIM_TAR_GZ_B64 = (
    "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"
    "5H/+P1NL8ysACAIA"
)

SHIM_EXTRA_HEADERS = {
    "kern/startup.h": (
        "#ifndef RAPHAEL_SHIM_KERN_STARTUP_H\n"
        "#define RAPHAEL_SHIM_KERN_STARTUP_H\n"
        "#define STARTUP(subsystem, rank, func) \\\n"
        "\tstatic void (*const __attribute__((unused)) "
        "raphael_trust_startup_ref_##func)(void) = (func)\n"
        "#endif\n"
    ),
    "sys/errno.h": "#pragma once\n#include <errno.h>\n",
}


def _extract_source() -> str:
    patch_text = PATCH_PATH.read_text(encoding="utf-8")
    start_marker = f"diff --git a/{RUNTIME_REL} b/{RUNTIME_REL}"
    collecting = False
    out = []
    for line in patch_text.splitlines():
        if line.startswith("diff --git "):
            if line == start_marker:
                collecting = True
                continue
            if collecting:
                break
        if not collecting:
            continue
        if line.startswith("+++ ") or line.startswith("--- "):
            continue
        if line.startswith("@@"):
            continue
        if line.startswith("+"):
            out.append(line[1:])
    return "\n".join(out) + "\n"


def _function_body(source: str, signature: str) -> str:
    """Return the body of a static function, from its signature line to the
    first line that is exactly '}' at column zero after the opening brace."""
    idx = source.index(signature)
    open_idx = source.index("{", idx)
    end_idx = source.index("\n}\n", open_idx)
    return source[open_idx:end_idx]


def _compile_harness(workdir: pathlib.Path, source_text: str,
                     extra_flags: list[str]) -> pathlib.Path:
    include_dir = workdir / "include"
    include_dir.mkdir(parents=True)
    raw = base64.b64decode(SHIM_TAR_GZ_B64)
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tf:
        for member in tf.getmembers():
            if not member.isfile():
                continue
            name = member.name
            if name.startswith("/") or ".." in pathlib.PurePosixPath(name).parts:
                raise AssertionError(f"unsafe shim member: {name}")
            target = include_dir / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(tf.extractfile(member).read())
    for rel, content in SHIM_EXTRA_HEADERS.items():
        path = include_dir / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    (workdir / "raphael_trust_runtime.c").write_text(source_text,
                                                     encoding="utf-8")
    (workdir / "harness.c").write_text(HARNESS_C, encoding="utf-8")
    exe = workdir / "harness"
    cp = subprocess.run(
        [*STRICT_FLAGS, *extra_flags, "-I", str(include_dir),
         str(workdir / "harness.c"), "-o", str(exe)],
        capture_output=True, text=True, timeout=180,
    )
    if cp.returncode != 0:
        raise AssertionError(
            f"clang failed ({cp.returncode}):\n{cp.stdout}\n{cp.stderr}"
        )
    return exe


def _run(exe: pathlib.Path, args: list[str],
         timeout: int = 120) -> subprocess.CompletedProcess:
    return subprocess.run([str(exe), *args], capture_output=True, text=True,
                          timeout=timeout)


# ---------------------------------------------------------------------------
# Python model of the builtin runtime semantics, used to cross-check the C
# implementation over an identical module bank.
# ---------------------------------------------------------------------------

BANK_SLOT = 128


def _pattern(seed: int, length: int) -> bytes:
    return bytes(((seed * 37 + 11) + i * 3) & 0xFF for i in range(length))


def _entry_v0(cdhash: bytes) -> bytes:
    return cdhash


def _entry_v1(cdhash: bytes, hash_type: int, flags: int) -> bytes:
    return cdhash + bytes((hash_type, flags))


def _entry_v2(cdhash: bytes, hash_type: int, flags: int,
              category: int) -> bytes:
    return cdhash + bytes((hash_type, flags, category, 0))


def _module_bytes(version: int, uuid: bytes, entries: list[bytes],
                  num_entries: int | None = None) -> bytes:
    declared = len(entries) if num_entries is None else num_entries
    return struct.pack("<I", version) + uuid + struct.pack("<I", declared) + \
        b"".join(entries)


_H101 = _pattern(101, 20)
_H102 = _pattern(102, 20)
_H103 = _pattern(103, 20)
_H201 = _pattern(201, 20)
_H202 = _pattern(202, 20)
_H301 = _pattern(301, 20)
_H302 = _pattern(302, 20)
_H401 = _pattern(401, 20)
_MISS = _pattern(999, 20)
_TAMPER = bytes((_H101[0] ^ 0x01,)) + _H101[1:]

# slot -> module description
MODULES = [
    {"version": 0, "bytes": _module_bytes(
        0, _pattern(1, 16), [_entry_v0(_H101), _entry_v0(_H102),
        _entry_v0(_H103)]),
     "hashes": [_H101, _H102, _H103]},
    {"version": 1, "bytes": _module_bytes(
        1, _pattern(2, 16), [_entry_v1(_H201, 2, 0x01),
        _entry_v1(_H202, 3, 0x02)]),
     "hashes": [_H201, _H202]},
    {"version": 2, "bytes": _module_bytes(
        2, _pattern(3, 16), [_entry_v2(_H301, 2, 0x03, 1),
        _entry_v2(_H302, 2, 0x00, 2)]),
     "hashes": [_H301, _H302]},
    {"version": 0, "bytes": _module_bytes(0, _pattern(4, 16), []),
     "hashes": []},
    {"version": 2, "bytes": _module_bytes(
        2, _pattern(5, 16), [_entry_v2(_H401, 3, 0x02, 4)]),
     "hashes": [_H401]},
    {"version": 1, "bytes": _module_bytes(
        1, _pattern(6, 16), [_entry_v1(_H202, 2, 0x01)],
        num_entries=0xFFFFFFFF),
     "hashes": []},
    {"version": 3, "bytes": _module_bytes(
        3, _pattern(7, 16), [_entry_v2(_H202, 2, 0x00, 0)]),
     "hashes": []},
    {"version": 1, "bytes": struct.pack("<I", 1) + _pattern(8, 12),
     "hashes": []},
    {"version": 0, "bytes": None, "hashes": []},  # duplicate of slot 0
]
MODULES[8]["bytes"] = MODULES[0]["bytes"]

ERR = {
    "success": 0x00,
    "unsupported": 0x21,
    "invalidmodule": 0x22,
    "duplicate": 0x23,
    "notfound": 0x24,
    "invalidarguments": 0x25,
    "notpermitted": 0x27,
}

# (runtime, type, slot, expected error name); data size = len(module bytes)
OPS = [
    ("A", "static", 0, "success"),
    ("A", "static", 3, "success"),
    ("B", "engineering", 1, "success"),
    ("B", "legacy", 2, "success"),
    ("B", "static", 4, "success"),
    ("A", "engineering", 1, "notpermitted"),
    ("A", "legacy", 2, "notpermitted"),
    ("A", "static", 8, "duplicate"),
    ("A", "static", 5, "invalidmodule"),
    ("A", "static", 6, "invalidmodule"),
    ("A", "static", 7, "invalidarguments"),
]


def _model_chains() -> dict[str, dict[str, list[int]]]:
    chains: dict[str, dict[str, list[int]]] = {
        "A": {"static": [], "engineering": [], "loadable": []},
        "B": {"static": [], "engineering": [], "loadable": []},
    }
    for rt, kind, slot, expected in OPS:
        if expected == "success":
            key = "loadable" if kind == "legacy" else kind
            chains[rt][key].insert(0, slot)
    return chains


def _model_query(chains: dict[str, dict[str, list[int]]], rt: str,
                 qtype: int, cdhash: bytes):
    if qtype == 0:
        order = chains[rt]["static"] + chains[rt]["engineering"] + \
            chains[rt]["loadable"]
    elif qtype == 1:
        order = chains[rt]["static"] + chains[rt]["engineering"]
    elif qtype == 2:
        order = chains[rt]["loadable"]
    else:
        return (ERR["invalidarguments"], None)
    for slot in order:
        for idx, entry_hash in enumerate(MODULES[slot]["hashes"]):
            if entry_hash == cdhash:
                return (ERR["success"], (slot, idx))
    return (ERR["notfound"], None)


def _model_vectors() -> list[tuple[int, int, bytes]]:
    vectors = []
    for entry_hash, rt in [
        (_H101, "A"), (_H102, "A"), (_H103, "A"),
        (_H201, "B"), (_H202, "B"),
        (_H301, "B"), (_H302, "B"), (_H401, "B"),
    ]:
        for qtype in (0, 1, 2):
            vectors.append((0 if rt == "A" else 1, qtype, entry_hash))
    for rt in (0, 1):
        for qtype in (0, 1, 2):
            vectors.append((rt, qtype, _MISS))
            vectors.append((rt, qtype, _TAMPER))
    vectors.append((0, 3, _H101))
    vectors.append((1, 255, _MISS))
    return vectors


def _bank_bytes() -> bytes:
    bank = bytearray(BANK_SLOT * len(MODULES))
    for idx, mod in enumerate(MODULES):
        bank[idx * BANK_SLOT:idx * BANK_SLOT + len(mod["bytes"])] = \
            mod["bytes"]
    return bytes(bank)


def _ops_text() -> str:
    lines = []
    for rt, kind, slot, _expected in OPS:
        lines.append(f"{rt} {kind} {slot} {len(MODULES[slot]['bytes'])}")
    return "\n".join(lines) + "\n"


def _queries_text() -> str:
    lines = []
    for rt, qtype, cdhash in _model_vectors():
        lines.append(f"{rt} {qtype} {cdhash.hex()}")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------------------
# C harness source
# ---------------------------------------------------------------------------

HARNESS_C = r"""
/* Host test harness for libkern/amfi/raphael_trust_runtime.c.
 * Not part of the kernel image; compiled by tests/test_trust_runtime.py. */
#include <stdlib.h>
#include <stdio.h>
#include <string.h>

#include "raphael_trust_runtime.c"

const img4_interface_t *img4if = NULL;
const amfi_t *amfi = NULL;
static unsigned img4_reg_calls;
static unsigned amfi_reg_calls;

void
img4_interface_register(const img4_interface_t *p)
{
	if (img4_reg_calls != 0u) {
		_Exit(3);
	}
	img4_reg_calls++;
	img4if = p;
}

void
amfi_interface_register(const amfi_t *p)
{
	if (amfi_reg_calls != 0u) {
		_Exit(3);
	}
	amfi_reg_calls++;
	amfi = p;
}

static void
h_fail(const char *what)
{
	printf("FAIL: %s\n", what);
	_Exit(9);
}

static void
h_put32(uint8_t *p, uint32_t v)
{
	memcpy(p, &v, sizeof(v));
}

static void
h_init_runtime(TrustCacheRuntime_t *rt, TrustCacheMutableRuntime_t *mrt,
    bool eng, bool legacy)
{
	memset(rt, 0, sizeof(*rt));
	memset(mrt, 0, sizeof(*mrt));
	rt->mutableRT = mrt;
	rt->allowSecondStaticTC = true;
	rt->allowEngineeringTC = eng;
	rt->allowLegacyTC = legacy;
	rt->image4RT = img4if->i4if_v7.runtime_default;
}

static void
h_check_abi(void)
{
	const img4_runtime_t *rt;
	const unsigned char *ce;
	size_t i;

	if (img4_reg_calls != 1u || amfi_reg_calls != 1u) {
		h_fail("register calls");
	}
	if (img4if == NULL) {
		h_fail("img4if null");
	}
	if (amfi == NULL) {
		h_fail("amfi null");
	}
	if (img4if->i4if_version != IMG4_INTERFACE_VERSION) {
		h_fail("i4if version");
	}
	if (amfi->TrustCache.version != TRUST_CACHE_INTERFACE_VERSION) {
		h_fail("tc version");
	}
	if (amfi->OSEntitlements.version != OSENTITLEMENTS_INTERFACE_VERSION) {
		h_fail("ose version");
	}
	if (sizeof(img4_interface_t) != 968u || sizeof(amfi_t) != 472u ||
	    sizeof(img4_runtime_t) != 160u || sizeof(TrustCache_t) != 40u ||
	    sizeof(TrustCacheRuntime_t) != 40u ||
	    sizeof(TrustCacheMutableRuntime_t) != 8u ||
	    sizeof(TrustCacheQueryToken_t) != 16u ||
	    sizeof(TrustCacheModule0_t) != 24u ||
	    sizeof(TrustCacheEntry1_t) != 22u ||
	    sizeof(TrustCacheEntry2_t) != 24u || sizeof(TCReturn_t) != 4u) {
		h_fail("struct sizes");
	}
	if (__builtin_offsetof(TrustCacheModule0_t, uuid) != 4 ||
	    __builtin_offsetof(TrustCacheModule0_t, numEntries) != 20 ||
	    __builtin_offsetof(TrustCacheEntry1_t, hashType) != 20 ||
	    __builtin_offsetof(TrustCacheEntry1_t, flags) != 21 ||
	    __builtin_offsetof(TrustCacheEntry2_t, constraintCategory) != 22) {
		h_fail("struct offsets");
	}
	rt = img4if->i4if_v7.runtime_default;
	if (rt == NULL || rt != img4if->i4if_v7.runtime_pmap_cs) {
		h_fail("runtime pointers");
	}
	if (rt->i4rt_version != IMG4_RUNTIME_STRUCT_VERSION) {
		h_fail("i4rt version");
	}
	if (rt->i4rt_name == NULL ||
	    strcmp(rt->i4rt_name, "raphael-builtin-no-image4-verify") != 0) {
		h_fail("i4rt name");
	}
	if (rt->i4rt_alloc != NULL || rt->i4rt_dealloc != NULL ||
	    rt->i4rt_init != NULL || rt->i4rt_alloc_type != NULL ||
	    rt->i4rt_dealloc_type != NULL) {
		h_fail("runtime allocators null");
	}
	if (rt->i4rt_copy_nonce == NULL || rt->i4rt_execute_object == NULL ||
	    rt->i4rt_copy_object == NULL || rt->i4rt_set_nonce == NULL ||
	    rt->i4rt_roll_nonce == NULL) {
		h_fail("runtime callbacks nonnull");
	}
	if (img4if->i4if_init != NULL || img4if->i4if_set_nonce != NULL ||
	    img4if->i4if_get_trusted_payload != NULL ||
	    img4if->i4if_get_trusted_external_payload != NULL ||
	    img4if->i4if_destroy != NULL || img4if->i4if_payload_init != NULL ||
	    img4if->i4if_payload_destroy != NULL ||
	    img4if->i4if_environment_platform != NULL ||
	    img4if->i4if_environment_reserved != NULL ||
	    img4if->i4if_environment_trust_cache != NULL ||
	    img4if->i4if_v1.set_nonce_domain != NULL ||
	    img4if->i4if_v2.payload_init_with_vnode_4xnu != NULL ||
	    img4if->i4if_v4.environment_init_identity != NULL ||
	    img4if->i4if_v5.environment_t2 != NULL ||
	    img4if->i4if_v5.environment_init_from_identity != NULL ||
	    img4if->i4if_v5.identity_init_from_environment != NULL ||
	    img4if->i4if_v6.environment_x86 != NULL ||
	    img4if->i4if_v1.nonce_domain_trust_cache != NULL ||
	    img4if->i4if_v3.nonce_domain_pdi != NULL ||
	    img4if->i4if_v3.nonce_domain_cryptex != NULL ||
	    img4if->i4if_v7.chip_ap_sha1 != NULL ||
	    img4if->i4if_v7.chip_ap_sha2_384 != NULL ||
	    img4if->i4if_v7.chip_ap_hybrid != NULL ||
	    img4if->i4if_v7.chip_ap_reduced != NULL ||
	    img4if->i4if_v7.chip_ap_software_ff00 != NULL ||
	    img4if->i4if_v7.chip_ap_software_ff01 != NULL ||
	    img4if->i4if_v7.chip_x86 != NULL ||
	    img4if->i4if_v7.chip_x86_software_8012 != NULL ||
	    img4if->i4if_v7.firmware_spec != NULL ||
	    img4if->i4if_v7.chip_spec != NULL ||
	    img4if->i4if_v7.chip_init_from_buff == NULL ||
	    img4if->i4if_v7.chip_select_personalized_ap == NULL ||
	    img4if->i4if_v7.chip_select_effective_ap == NULL ||
	    img4if->i4if_v7.chip_instantiate == NULL ||
	    img4if->i4if_v7.chip_custom == NULL ||
	    img4if->i4if_v7.firmware_new == NULL ||
	    img4if->i4if_v7.firmware_new_from_vnode_4xnu == NULL ||
	    img4if->i4if_v7.firmware_init_from_buff == NULL ||
	    img4if->i4if_v7.firmware_init == NULL ||
	    img4if->i4if_v7.firmware_attach_manifest == NULL ||
	    img4if->i4if_v7.firmware_execute == NULL ||
	    img4if->i4if_v7.firmware_destroy == NULL ||
	    img4if->i4if_v7.image_get_bytes == NULL ||
	    img4if->i4if_v7.image_get_property_bool == NULL ||
	    img4if->i4if_v7.image_get_property_uint32 == NULL ||
	    img4if->i4if_v7.image_get_property_uint64 == NULL ||
	    img4if->i4if_v7.image_get_property_data == NULL ||
	    img4if->i4if_v7.buff_dealloc == NULL ||
	    img4if->i4if_v8.chip_ap_permissive != NULL ||
	    img4if->i4if_v8.chip_ap_hybrid_medium != NULL ||
	    img4if->i4if_v8.chip_ap_hybrid_relaxed != NULL ||
	    img4if->i4if_v9.firmware_evaluate == NULL ||
	    img4if->i4if_v10.firmware_select_chip == NULL ||
	    img4if->i4if_v11.chip_ap_ddi != NULL ||
	    img4if->i4if_v11.runtime_object_spec_supplemental_root != NULL ||
	    img4if->i4if_v11.runtime_find_object_spec == NULL ||
	    img4if->i4if_v11.runtime_execute_object == NULL ||
	    img4if->i4if_v11.runtime_copy_object == NULL ||
	    img4if->i4if_v12.chip_select_categorized_ap == NULL ||
	    img4if->i4if_v12.chip_ap_category_ff02 != NULL ||
	    img4if->i4if_v13.pmap_data_spec != NULL ||
	    img4if->i4if_v14.nonce_domain_preroll_nonce == NULL ||
	    img4if->i4if_v15.get_manifest == NULL ||
	    img4if->i4if_v15.get_payload == NULL ||
	    img4if->i4if_v16.chip_select_personalized_sep == NULL ||
	    img4if->i4if_v16.nonce_domain_cryptex1_boot != NULL ||
	    img4if->i4if_v17.chip_select_cryptex1_boot == NULL ||
	    img4if->i4if_v17.chip_select_cryptex1_preboot == NULL ||
	    img4if->i4if_v17.chip_cryptex1_boot != NULL ||
	    img4if->i4if_v18.chip_get_cryptex1_boot == NULL ||
	    img4if->i4if_v18.chip_get_cryptex1_boot_proposal == NULL ||
	    img4if->i4if_v18.image_get_entitlement_bool == NULL ||
	    img4if->i4if_v18.image_get_entitlement_uint32 == NULL ||
	    img4if->i4if_v18.image_get_entitlement_uint64 == NULL ||
	    img4if->i4if_v18.image_get_entitlement_data == NULL ||
	    img4if->i4if_v18.runtime_object_spec_local_policy != NULL ||
	    img4if->i4if_v18.chip_ap_local_blessed != NULL ||
	    img4if->i4if_v19.nonce_domain_peek_nonce == NULL ||
	    img4if->i4if_v20.nonce_domain_get_from_handle == NULL ||
	    img4if->i4if_v20.chip_cryptex1_generic != NULL) {
		h_fail("img4 slot map");
	}
	if (amfi->OSEntitlements_invalidate == NULL ||
	    amfi->OSEntitlements_asdict == NULL ||
	    amfi->OSEntitlements_query == NULL ||
	    amfi->OSEntitlements_get_transmuted == NULL ||
	    amfi->OSEntitlements_get_xml == NULL ||
	    amfi->get_legacy_profile_exemptions == NULL ||
	    amfi->get_udid == NULL ||
	    amfi->query_context_to_object == NULL ||
	    amfi->TrustCache.loadModule == NULL ||
	    amfi->TrustCache.load == NULL || amfi->TrustCache.query == NULL ||
	    amfi->TrustCache.getCapabilities == NULL ||
	    amfi->TrustCache.queryGetTCType == NULL ||
	    amfi->TrustCache.queryGetCapabilities == NULL ||
	    amfi->TrustCache.queryGetHashType == NULL ||
	    amfi->TrustCache.queryGetFlags == NULL ||
	    amfi->TrustCache.queryGetConstraintCategory == NULL ||
	    amfi->TrustCache.constructInvalid == NULL ||
	    amfi->TrustCache.checkRuntimeForUUID == NULL ||
	    amfi->TrustCache.extractModule == NULL ||
	    amfi->TrustCache.getModule == NULL ||
	    amfi->TrustCache.getUUID == NULL) {
		h_fail("amfi slot map");
	}
	ce = (const unsigned char *)(const void *)&amfi->CoreEntitlements;
	for (i = 0; i < sizeof(coreentitlements_t); i++) {
		if (ce[i] != 0) {
			h_fail("core entitlements zero");
		}
	}
}

static void
h_check_fail_closed_img4(void)
{
	img4_firmware_t fw;
	img4_buff_t buff;
	img4_buff_t storage;
	img4_buff_t payload;
	uint8_t dummy[8];
	size_t len = 0;
	static uint8_t area[64];

	if (img4if->i4if_v15.get_manifest(dummy, sizeof(dummy), &storage) !=
	    NULL ||
	    img4if->i4if_v15.get_payload(dummy, sizeof(dummy), &storage) !=
	    NULL) {
		h_fail("img4 get manifest payload null");
	}
	if (img4if->i4if_v9.firmware_evaluate(NULL, NULL, NULL) != ENOTSUP) {
		h_fail("img4 enotsup");
	}
	if (img4if->i4if_v1.nonce_domain_copy_nonce(NULL, NULL) != ENOTSUP ||
	    img4if->i4if_v1.nonce_domain_roll_nonce(NULL) != ENOTSUP ||
	    img4if->i4if_v11.runtime_execute_object(
	    (const img4_runtime_t *)(const void *)area,
	    (const img4_runtime_object_spec_t *)(const void *)area,
	    (const img4_buff_t *)&payload, (const img4_buff_t *)&buff) !=
	    ENOTSUP ||
	    img4if->i4if_v11.runtime_copy_object(
	    (const img4_runtime_t *)(const void *)area,
	    (const img4_runtime_object_spec_t *)(const void *)area,
	    &payload, &len) != ENOTSUP ||
	    img4if->i4if_v14.nonce_domain_preroll_nonce(NULL, NULL) != ENOTSUP ||
	    img4if->i4if_v19.nonce_domain_peek_nonce(NULL, NULL) != ENOTSUP ||
	    img4if->i4if_v7.chip_instantiate(NULL, NULL) != ENOTSUP) {
		h_fail("img4 enotsup");
	}
	if (img4if->i4if_v7.chip_init_from_buff(NULL, 0) != NULL ||
	    img4if->i4if_v7.chip_select_personalized_ap() != NULL ||
	    img4if->i4if_v7.chip_custom(NULL, NULL) != NULL ||
	    img4if->i4if_v7.firmware_new(NULL, NULL, 0, NULL, 0) != NULL ||
	    img4if->i4if_v7.image_get_bytes(NULL) != NULL ||
	    img4if->i4if_v7.image_get_property_bool(NULL, 0, NULL) != NULL ||
	    img4if->i4if_v7.image_get_property_uint32(NULL, 0, NULL) != NULL ||
	    img4if->i4if_v7.image_get_property_uint64(NULL, 0, NULL) != NULL ||
	    img4if->i4if_v7.image_get_property_data(NULL, 0, NULL) != NULL ||
	    img4if->i4if_v10.firmware_select_chip(NULL, NULL, 0) != NULL ||
	    img4if->i4if_v11.runtime_find_object_spec(0) != NULL ||
	    img4if->i4if_v12.chip_select_categorized_ap() != NULL ||
	    img4if->i4if_v20.nonce_domain_get_from_handle(0) != NULL) {
		h_fail("img4 null returns");
	}
	fw = (img4_firmware_t)(uintptr_t)0x1234;
	img4if->i4if_v7.firmware_destroy(&fw);
	if (fw != NULL) {
		h_fail("firmware destroy");
	}
	memset(&buff, 0, sizeof(buff));
	buff.i4b_bytes = (uint8_t *)(uintptr_t)0x5678;
	buff.i4b_len = 5;
	img4if->i4if_v7.buff_dealloc(&buff);
	if (buff.i4b_bytes != NULL || buff.i4b_len != 0) {
		h_fail("buff dealloc");
	}
	img4if->i4if_v7.firmware_init(NULL, NULL, NULL, 0, NULL, 0);
	img4if->i4if_v7.firmware_attach_manifest(NULL, NULL);
	img4if->i4if_v7.firmware_execute(NULL, NULL, NULL);
	img4if->i4if_v7.firmware_destroy(NULL);
	img4if->i4if_v7.buff_dealloc(NULL);
}

static void
h_check_fail_closed_ose(void)
{
	void *obj;
	uint8_t out_bytes[8];

	if (amfi->OSEntitlements.queryEntitlementBoolean(NULL, "x") !=
	    KERN_DENIED ||
	    amfi->OSEntitlements.queryEntitlementBooleanWithProc(NULL, "x") !=
	    KERN_DENIED ||
	    amfi->OSEntitlements.queryEntitlementString(NULL, "x", "y") !=
	    KERN_DENIED ||
	    amfi->OSEntitlements.queryEntitlementStringWithProc(NULL, "x", "y") !=
	    KERN_DENIED ||
	    amfi->OSEntitlements.adjustContextWithMonitor(NULL, NULL, NULL,
	    NULL, 0) != KERN_DENIED ||
	    amfi->OSEntitlements.adjustContextWithoutMonitor(NULL, NULL) !=
	    KERN_DENIED) {
		h_fail("ose denied");
	}
	obj = (void *)(uintptr_t)0x1234;
	if (amfi->OSEntitlements.copyEntitlementAsOSObject(NULL, "x", &obj) !=
	    KERN_NOT_FOUND ||
	    obj != NULL) {
		h_fail("ose copy not found");
	}
	if (amfi->OSEntitlements.copyEntitlementAsOSObjectWithProc(NULL, "x",
	    &obj) != KERN_NOT_FOUND) {
		h_fail("ose copy not found");
	}
	obj = (void *)(uintptr_t)0x5678;
	(void)amfi->OSEntitlements.copyEntitlementAsOSObject(NULL, "x", &obj);
	if (obj != NULL) {
		h_fail("ose copy clears out");
	}
	(void)amfi->OSEntitlements.copyEntitlementAsOSObject(NULL, "x", NULL);
	memset(out_bytes, 0x5A, sizeof(out_bytes));
	if (amfi->OSEntitlements_asdict(NULL) != NULL ||
	    amfi->OSEntitlements_query(NULL, NULL, NULL, 0) != NULL ||
	    amfi->query_context_to_object(NULL) != NULL ||
	    amfi->OSEntitlements_get_transmuted(NULL, NULL) ||
	    amfi->OSEntitlements_get_xml(NULL, NULL) ||
	    amfi->get_legacy_profile_exemptions(NULL, NULL) ||
	    amfi->get_udid(NULL, NULL)) {
		h_fail("ose top null false");
	}
	if (amfi->OSEntitlements_get_transmuted(NULL, NULL) != false ||
	    amfi->OSEntitlements_get_xml(NULL, NULL) != false) {
		h_fail("ose top bool false");
	}
	amfi->OSEntitlements_invalidate(NULL);
}

static void
h_build_modules(uint8_t *v0, size_t v0_cap, uint8_t *v1, size_t v1_cap,
    uint8_t *v2, size_t v2_cap, uint8_t *badver, size_t badver_cap,
    uint8_t *overflow, size_t overflow_cap)
{
	const uint8_t uuid_v0[16] = {
		1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16
	};
	const uint8_t uuid_v1[16] = {
		17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 27, 28, 29, 30, 31,
		32
	};
	const uint8_t uuid_v2[16] = {
		33, 34, 35, 36, 37, 38, 39, 40, 41, 42, 43, 44, 45, 46, 47,
		48
	};
	const uint8_t uuid_bad[16] = {
		49, 50, 51, 52, 53, 54, 55, 56, 57, 58, 59, 60, 61, 62, 63,
		64
	};
	const uint8_t cd0[20] = {
		0xA0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15,
		16, 17, 18, 19
	};
	const uint8_t cd1[20] = {
		0xB0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15,
		16, 17, 18, 19
	};
	const uint8_t cd2[20] = {
		0xC0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15,
		16, 17, 18, 19
	};
	const uint8_t cd3[20] = {
		0xD0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15,
		16, 17, 18, 19
	};

	(void)v0_cap;
	(void)v1_cap;
	(void)v2_cap;
	(void)badver_cap;
	(void)overflow_cap;
	/* v0: 3 entries of 20 bytes */
	memset(v0, 0, 24 + 3u * 20u);
	h_put32(v0, 0);
	memcpy(v0 + 4, uuid_v0, 16);
	h_put32(v0 + 20, 3);
	memcpy(v0 + 24, cd0, 20);
	memcpy(v0 + 44, cd1, 20);
	memcpy(v0 + 64, cd2, 20);
	/* v1: 2 entries of 22 bytes */
	memset(v1, 0, 24 + 2u * 22u);
	h_put32(v1, 1);
	memcpy(v1 + 4, uuid_v1, 16);
	h_put32(v1 + 20, 2);
	memcpy(v1 + 24, cd1, 20);
	v1[44] = 2;
	v1[45] = 0x01;
	memcpy(v1 + 46, cd2, 20);
	v1[66] = 3;
	v1[67] = 0x82;
	/* v2: 2 entries of 24 bytes */
	memset(v2, 0, 24 + 2u * 24u);
	h_put32(v2, 2);
	memcpy(v2 + 4, uuid_v2, 16);
	h_put32(v2 + 20, 2);
	memcpy(v2 + 24, cd3, 20);
	v2[44] = 2;
	v2[45] = 0x03;
	v2[46] = 1;
	v2[47] = 0;
	memcpy(v2 + 48, cd0, 20);
	v2[68] = 2;
	v2[69] = 0x00;
	v2[70] = 2;
	v2[71] = 0;
	/* bad version 3 */
	memset(badver, 0, 24 + 24u);
	h_put32(badver, 3);
	memcpy(badver + 4, uuid_bad, 16);
	h_put32(badver + 20, 1);
	memcpy(badver + 24, cd0, 20);
	/* overflow claim */
	memset(overflow, 0, 24 + 22u);
	h_put32(overflow, 1);
	memcpy(overflow + 4, uuid_bad, 16);
	h_put32(overflow + 20, 0xFFFFFFFFu);
	memcpy(overflow + 24, cd1, 20);
}

static void
h_test_all(void)
{
	TrustCacheRuntime_t rta;
	TrustCacheMutableRuntime_t mrta;
	TrustCacheRuntime_t rtb;
	TrustCacheMutableRuntime_t mrtb;
	TrustCache_t tc_v0;
	TrustCache_t tc_v0b;
	TrustCache_t tc_v1;
	TrustCache_t tc_v2;
	TrustCache_t tc_v2b;
	TrustCache_t tc_sentinel;
	TrustCache_t tc_pristine;
	TrustCacheQueryToken_t tok;
	TrustCacheQueryToken_t tok_copy;
	TCReturn_t r;
	static uint8_t mod_v0[24 + 3u * 20u];
	static uint8_t mod_v1[24 + 2u * 22u];
	static uint8_t mod_v2[24 + 2u * 24u];
	static uint8_t mod_badver[24 + 24u];
	static uint8_t mod_overflow[24 + 22u];
	uint8_t miss_hash[20];
	TCCapabilities_t caps;
	TCType_t tctype;
	uint8_t hash_type;
	uint8_t category;
	uint64_t flags;
	uint32_t canary;
	const uint8_t *mod_ptr;
	size_t mod_size;
	uint8_t uuid_out[16];

	h_check_abi();

	/* Simulated kern_trustcache.c:477/482/484 check chain */
	if (img4if == NULL) {
		h_fail("image4 interface not available");
	}
	if (amfi == NULL) {
		h_fail("amfi interface not available");
	}
	if (amfi->TrustCache.version < 2u) {
		h_fail("amfi interface is stale");
	}

	h_build_modules(mod_v0, sizeof(mod_v0), mod_v1, sizeof(mod_v1),
	    mod_v2, sizeof(mod_v2), mod_badver, sizeof(mod_badver),
	    mod_overflow, sizeof(mod_overflow));

	/* Rejection gates before any successful load */
	h_init_runtime(&rta, &mrta, false, false);
	memset(&tc_sentinel, 0x5A, sizeof(tc_sentinel));
	memcpy(&tc_pristine, &tc_sentinel, sizeof(tc_pristine));
	r = amfi->TrustCache.loadModule(&rta, (TCType_t)0x55, &tc_sentinel,
	    (uintptr_t)mod_v0, sizeof(mod_v0));
	if (r.error != kTCReturnNotPermitted) {
		h_fail("load type gate");
	}
	r = amfi->TrustCache.loadModule(&rta, kTCTypeStatic, &tc_sentinel,
	    (uintptr_t)mod_overflow, sizeof(mod_overflow));
	if (r.error != kTCReturnInvalidModule) {
		h_fail("module overflow");
	}
	r = amfi->TrustCache.loadModule(&rta, kTCTypeStatic, &tc_sentinel,
	    (uintptr_t)mod_badver, sizeof(mod_badver));
	if (r.error != kTCReturnInvalidModule) {
		h_fail("module version gate");
	}
	r = amfi->TrustCache.loadModule(&rta, kTCTypeStatic, &tc_sentinel,
	    (uintptr_t)mod_badver, 16u);
	if (r.error != kTCReturnInvalidArguments) {
		h_fail("module header gate");
	}
	r = amfi->TrustCache.loadModule(&rta, kTCTypeStatic, &tc_sentinel, 0,
	    sizeof(mod_v0));
	if (r.error != kTCReturnInvalidArguments) {
		h_fail("load null addr gate");
	}
	r = amfi->TrustCache.loadModule(NULL, kTCTypeStatic, &tc_sentinel,
	    (uintptr_t)mod_v0, sizeof(mod_v0));
	if (r.error != kTCReturnInvalidArguments) {
		h_fail("load null runtime gate");
	}
	r = amfi->TrustCache.loadModule(&rta, kTCTypeStatic, NULL,
	    (uintptr_t)mod_v0, sizeof(mod_v0));
	if (r.error != kTCReturnInvalidArguments) {
		h_fail("load null trustcache gate");
	}
	r = amfi->TrustCache.loadModule(&rta, kTCTypeEngineering, &tc_sentinel,
	    (uintptr_t)mod_v1, sizeof(mod_v1));
	if (r.error != kTCReturnNotPermitted || rta.engineeringTCHead != NULL) {
		h_fail("engineering denied");
	}
	r = amfi->TrustCache.loadModule(&rta, kTCTypeLegacy, &tc_sentinel,
	    (uintptr_t)mod_v2, sizeof(mod_v2));
	if (r.error != kTCReturnNotPermitted || mrta.loadableTCHead != NULL) {
		h_fail("legacy denied");
	}
	if (rta.staticTCHead != NULL) {
		h_fail("rejected loads left chain");
	}
	if (memcmp(&tc_sentinel, &tc_pristine, sizeof(tc_sentinel)) != 0) {
		h_fail("rejected load touched node");
	}

	/* Positive loads: v0/v2 static in runtime A */
	memset(&tc_v0, 0, sizeof(tc_v0));
	r = amfi->TrustCache.loadModule(&rta, kTCTypeStatic, &tc_v0,
	    (uintptr_t)mod_v0, sizeof(mod_v0));
	if (r.error != kTCReturnSuccess || rta.staticTCHead != &tc_v0 ||
	    tc_v0.prev != NULL || tc_v0.next != NULL ||
	    tc_v0.type != kTCTypeStatic || tc_v0.moduleSize != sizeof(mod_v0) ||
	    tc_v0.module != (const TrustCacheModuleBase_t *)(uintptr_t)mod_v0) {
		h_fail("tc load static");
	}
	memset(&tc_v2, 0, sizeof(tc_v2));
	r = amfi->TrustCache.loadModule(&rta, kTCTypeStatic, &tc_v2,
	    (uintptr_t)mod_v2, sizeof(mod_v2));
	if (r.error != kTCReturnSuccess || rta.staticTCHead != &tc_v2 ||
	    tc_v2.next != &tc_v0 || tc_v0.prev != &tc_v2) {
		h_fail("tc load static second");
	}

	/* Engineering + legacy in runtime B land on the right chains */
	h_init_runtime(&rtb, &mrtb, true, true);
	memset(&tc_v1, 0, sizeof(tc_v1));
	r = amfi->TrustCache.loadModule(&rtb, kTCTypeEngineering, &tc_v1,
	    (uintptr_t)mod_v1, sizeof(mod_v1));
	if (r.error != kTCReturnSuccess || rtb.engineeringTCHead != &tc_v1 ||
	    rtb.staticTCHead != NULL) {
		h_fail("tc load engineering");
	}
	memset(&tc_v2b, 0, sizeof(tc_v2b));
	r = amfi->TrustCache.loadModule(&rtb, kTCTypeLegacy, &tc_v2b,
	    (uintptr_t)mod_v2, sizeof(mod_v2));
	if (r.error != kTCReturnSuccess ||
	    mrtb.loadableTCHead != &tc_v2b || rtb.staticTCHead != NULL) {
		h_fail("tc load legacy loadable");
	}

	/* Duplicate UUID rejected without touching the chain */
	memset(&tc_v0b, 0, sizeof(tc_v0b));
	r = amfi->TrustCache.loadModule(&rta, kTCTypeStatic, &tc_v0b,
	    (uintptr_t)mod_v0, sizeof(mod_v0));
	if (r.error != kTCReturnDuplicate || rta.staticTCHead != &tc_v2 ||
	    tc_v0b.module != NULL) {
		h_fail("tc load duplicate");
	}

	/* Query: exact hits with exact token contents (head-first order) */
	memset(&tok, 0, sizeof(tok));
	r = amfi->TrustCache.query(&rta, kTCQueryTypeAll, mod_v0 + 44, &tok);
	if (r.error != kTCReturnSuccess || tok.trustCache != &tc_v0 ||
	    tok.trustCacheEntry != (const void *)(uintptr_t)(mod_v0 + 44)) {
		h_fail("query hit");
	}
	memset(&tok, 0, sizeof(tok));
	r = amfi->TrustCache.query(&rta, kTCQueryTypeStatic, mod_v2 + 48, &tok);
	if (r.error != kTCReturnSuccess || tok.trustCache != &tc_v2 ||
	    tok.trustCacheEntry != (const void *)(uintptr_t)(mod_v2 + 48)) {
		h_fail("query hit v2 static");
	}
	r = amfi->TrustCache.query(&rta, kTCQueryTypeAll, mod_v0 + 44, NULL);
	if (r.error != kTCReturnSuccess) {
		h_fail("query null token hit");
	}
	r = amfi->TrustCache.query(&rtb, kTCQueryTypeStatic, mod_v1 + 24, &tok);
	if (r.error != kTCReturnSuccess || tok.trustCache != &tc_v1) {
		h_fail("query static includes engineering");
	}
	r = amfi->TrustCache.query(&rtb, kTCQueryTypeLoadable, mod_v2 + 24,
	    &tok);
	if (r.error != kTCReturnSuccess || tok.trustCache != &tc_v2b) {
		h_fail("query loadable");
	}
	r = amfi->TrustCache.query(&rtb, kTCQueryTypeStatic, mod_v2 + 24, &tok);
	if (r.error != kTCReturnNotFound) {
		h_fail("query static excludes loadable");
	}
	r = amfi->TrustCache.query(&rta, kTCQueryTypeLoadable, mod_v0 + 24,
	    &tok);
	if (r.error != kTCReturnNotFound) {
		h_fail("query loadable excludes static");
	}

	/* Miss leaves the token untouched */
	memcpy(miss_hash, mod_v0 + 24, sizeof(miss_hash));
	miss_hash[0] ^= 0x01;
	memset(&tok, 0xAA, sizeof(tok));
	memcpy(&tok_copy, &tok, sizeof(tok));
	r = amfi->TrustCache.query(&rta, kTCQueryTypeAll, miss_hash, &tok);
	if (r.error != kTCReturnNotFound ||
	    memcmp(&tok, &tok_copy, sizeof(tok)) != 0) {
		h_fail("query miss sentinel");
	}
	r = amfi->TrustCache.query(&rta, kTCQueryTypeAll, miss_hash, &tok);
	if (r.error != kTCReturnNotFound) {
		h_fail("query miss");
	}
	r = amfi->TrustCache.query(&rta, kTCQueryTypeTotal, mod_v0 + 24, &tok);
	if (r.error != kTCReturnInvalidArguments) {
		h_fail("query args type");
	}
	r = amfi->TrustCache.query(&rta, (TCQueryType_t)0xFF, mod_v0 + 24, &tok);
	if (r.error != kTCReturnInvalidArguments) {
		h_fail("query args type 0xff");
	}
	r = amfi->TrustCache.query(&rta, kTCQueryTypeAll, NULL, &tok);
	if (r.error != kTCReturnInvalidArguments) {
		h_fail("query args cdhash");
	}
	r = amfi->TrustCache.query(NULL, kTCQueryTypeAll, mod_v0 + 24, &tok);
	if (r.error != kTCReturnInvalidArguments) {
		h_fail("query args runtime");
	}

	/* Capabilities matrix */
	memset(&caps, 0xB5, sizeof(caps));
	r = amfi->TrustCache.getCapabilities(&tc_v0, &caps);
	if (r.error != kTCReturnSuccess || caps != (TCCapabilities_t)0) {
		h_fail("caps v0");
	}
	r = amfi->TrustCache.getCapabilities(&tc_v1, &caps);
	if (r.error != kTCReturnSuccess ||
	    caps != (TCCapabilities_t)(kTCCapabilityHashType |
	    kTCCapabilityFlags)) {
		h_fail("caps v1");
	}
	r = amfi->TrustCache.getCapabilities(&tc_v2, &caps);
	if (r.error != kTCReturnSuccess || caps != (TCCapabilities_t)7) {
		h_fail("caps v2");
	}
	caps = 0x1234;
	r = amfi->TrustCache.getCapabilities(NULL, &caps);
	if (r.error != kTCReturnInvalidArguments || caps != 0x1234) {
		h_fail("caps null");
	}

	/* queryGetTCType / queryGetCapabilities (token from a real hit) */
	memset(&tok, 0, sizeof(tok));
	(void)amfi->TrustCache.query(&rta, kTCQueryTypeAll, mod_v0 + 44, &tok);
	tctype = (TCType_t)0xEE;
	r = amfi->TrustCache.queryGetTCType(&tok, &tctype);
	if (r.error != kTCReturnSuccess || tctype != kTCTypeStatic) {
		h_fail("query get tctype");
	}
	r = amfi->TrustCache.queryGetTCType(NULL, &tctype);
	if (r.error != kTCReturnInvalidArguments) {
		h_fail("query get tctype null");
	}
	caps = 0;
	r = amfi->TrustCache.queryGetCapabilities(&tok, &caps);
	if (r.error != kTCReturnSuccess || caps != (TCCapabilities_t)0) {
		h_fail("query get caps");
	}
	r = amfi->TrustCache.queryGetCapabilities(NULL, &caps);
	if (r.error != kTCReturnInvalidArguments) {
		h_fail("query get caps null");
	}

	/* Version-gated attribute queries on a v0 token */
	memset(&tok, 0, sizeof(tok));
	(void)amfi->TrustCache.query(&rta, kTCQueryTypeAll, mod_v0 + 44, &tok);
	hash_type = 0x77;
	r = amfi->TrustCache.queryGetHashType(&tok, &hash_type);
	if (r.error != kTCReturnUnsupported || hash_type != 0x77) {
		h_fail("v0 hashtype unsupported");
	}
	flags = 0x9999;
	r = amfi->TrustCache.queryGetFlags(&tok, &flags);
	if (r.error != kTCReturnUnsupported || flags != 0x9999) {
		h_fail("v0 flags unsupported");
	}
	category = 0x77;
	r = amfi->TrustCache.queryGetConstraintCategory(&tok, &category);
	if (r.error != kTCReturnUnsupported || category != 0x77) {
		h_fail("v0 category unsupported");
	}

	/* v1 token: hashType + flags supported, category not */
	memset(&tok, 0, sizeof(tok));
	(void)amfi->TrustCache.query(&rtb, kTCQueryTypeStatic, mod_v1 + 24,
	    &tok);
	hash_type = 0;
	r = amfi->TrustCache.queryGetHashType(&tok, &hash_type);
	if (r.error != kTCReturnSuccess || hash_type != 2u) {
		h_fail("v1 hashtype");
	}
	canary = 0x5A5A5A5Au;
	flags = 0;
	r = amfi->TrustCache.queryGetFlags(&tok, &flags);
	if (r.error != kTCReturnSuccess || flags != 0x01u ||
	    canary != 0x5A5A5A5Au) {
		h_fail("v1 flags canary");
	}
	category = 0x33;
	r = amfi->TrustCache.queryGetConstraintCategory(&tok, &category);
	if (r.error != kTCReturnUnsupported || category != 0x33) {
		h_fail("v1 category unsupported");
	}

	/* v2 token: all three supported */
	memset(&tok, 0, sizeof(tok));
	(void)amfi->TrustCache.query(&rta, kTCQueryTypeAll, mod_v2 + 24, &tok);
	hash_type = 0;
	flags = 0;
	category = 0;
	r = amfi->TrustCache.queryGetHashType(&tok, &hash_type);
	if (r.error != kTCReturnSuccess || hash_type != 2u) {
		h_fail("v2 hashtype");
	}
	r = amfi->TrustCache.queryGetFlags(&tok, &flags);
	if (r.error != kTCReturnSuccess || flags != 0x03u) {
		h_fail("v2 flags");
	}
	r = amfi->TrustCache.queryGetConstraintCategory(&tok, &category);
	if (r.error != kTCReturnSuccess || category != 1u) {
		h_fail("v2 category");
	}

	/* checkRuntimeForUUID */
	{
		const TrustCache_t *found = &tc_v1;
		const uint8_t *uuid_ptr = mod_v0 + 4;

		r = amfi->TrustCache.checkRuntimeForUUID(&rta, uuid_ptr, &found);
		if (r.error != kTCReturnSuccess || found != &tc_v0) {
			h_fail("uuid hit");
		}
		found = &tc_v1;
		{
			const uint8_t bogus[16] = { 9, 9, 9, 9, 9, 9, 9, 9,
			    9, 9, 9, 9, 9, 9, 9, 9 };
			r = amfi->TrustCache.checkRuntimeForUUID(&rta, bogus,
			    &found);
		}
		if (r.error != kTCReturnNotFound || found != &tc_v1) {
			h_fail("uuid miss sentinel");
		}
		r = amfi->TrustCache.checkRuntimeForUUID(NULL, mod_v0 + 4,
		    &found);
		if (r.error != kTCReturnInvalidArguments) {
			h_fail("uuid args");
		}
	}

	/* constructInvalid never joins a runtime chain */
	{
		TrustCache_t tc_inv;
		static uint8_t mod_inv[24 + 22u];
		const uint8_t uuid_inv[16] = {
			81, 82, 83, 84, 85, 86, 87, 88, 89, 90, 91, 92, 93,
			94, 95, 96
		};
		const uint8_t cd4[20] = {
			0xE0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14,
			15, 16, 17, 18, 19
		};

		memset(mod_inv, 0, sizeof(mod_inv));
		h_put32(mod_inv, 1);
		memcpy(mod_inv + 4, uuid_inv, 16);
		h_put32(mod_inv + 20, 1);
		memcpy(mod_inv + 24, cd4, 20);
		mod_inv[44] = 2;
		mod_inv[45] = 0x01;
		memset(&tc_inv, 0, sizeof(tc_inv));
		r = amfi->TrustCache.constructInvalid(&tc_inv, mod_inv,
		    sizeof(mod_inv));
		if (r.error != kTCReturnSuccess ||
		    tc_inv.type != (TCType_t)kTCTypeInvalid ||
		    tc_inv.module != (const TrustCacheModuleBase_t *)(uintptr_t)
		    mod_inv ||
		    tc_inv.moduleSize != sizeof(mod_inv) ||
		    tc_inv.next != NULL || tc_inv.prev != NULL) {
			h_fail("construct invalid");
		}
		memset(&tok, 0xAA, sizeof(tok));
		memcpy(&tok_copy, &tok, sizeof(tok));
		r = amfi->TrustCache.query(&rta, kTCQueryTypeAll, mod_inv + 24,
		    &tok);
		if (r.error != kTCReturnNotFound ||
		    memcmp(&tok, &tok_copy, sizeof(tok)) != 0) {
			h_fail("construct not linked");
		}
		r = amfi->TrustCache.constructInvalid(NULL, mod_inv,
		    sizeof(mod_inv));
		if (r.error != kTCReturnInvalidArguments) {
			h_fail("construct args");
		}
	}

	/* getModule / getUUID */
	mod_ptr = NULL;
	mod_size = 0;
	r = amfi->TrustCache.getModule(&tc_v0, &mod_ptr, &mod_size);
	if (r.error != kTCReturnSuccess ||
	    mod_ptr != (const uint8_t *)(uintptr_t)mod_v0 ||
	    mod_size != sizeof(mod_v0)) {
		h_fail("get module");
	}
	r = amfi->TrustCache.getModule(NULL, &mod_ptr, &mod_size);
	if (r.error != kTCReturnInvalidArguments) {
		h_fail("get module args");
	}
	memset(uuid_out, 0, sizeof(uuid_out));
	r = amfi->TrustCache.getUUID(&tc_v0, uuid_out);
	if (r.error != kTCReturnSuccess ||
	    memcmp(uuid_out, mod_v0 + 4, 16) != 0) {
		h_fail("get uuid");
	}
	r = amfi->TrustCache.getUUID(&tc_v0, NULL);
	if (r.error != kTCReturnInvalidArguments) {
		h_fail("get uuid args");
	}

	/* load / extractModule stay unsupported and side-effect free */
	memset(&tc_sentinel, 0, sizeof(tc_sentinel));
	tc_sentinel.type = (TCType_t)0x77;
	r = amfi->TrustCache.load(&rta, kTCTypeStatic, &tc_sentinel,
	    (uintptr_t)mod_v0, sizeof(mod_v0), (uintptr_t)mod_v0, 16u);
	if (r.error != kTCReturnUnsupported || tc_sentinel.type != 0x77 ||
	    tc_sentinel.module != NULL || tc_sentinel.next != NULL ||
	    rta.staticTCHead != &tc_v2) {
		h_fail("tc load unsupported");
	}
	r = amfi->TrustCache.extractModule(&tc_sentinel, mod_v0,
	    sizeof(mod_v0));
	if (r.error != kTCReturnUnsupported || tc_sentinel.module != NULL) {
		h_fail("tc extract unsupported");
	}

	h_check_fail_closed_ose();
	h_check_fail_closed_img4();

	/* runtime nonce/alloc fail-closed behaviour */
	{
		const img4_runtime_t *irt = img4if->i4if_v7.runtime_default;
		img4_nonce_t nonce;

		memset(&nonce, 0, sizeof(nonce));
		irt->i4rt_set_nonce(irt, IMG4_NONCE_DOMAIN_INDEX_TEST, &nonce);
		irt->i4rt_roll_nonce(irt, IMG4_NONCE_DOMAIN_INDEX_TEST);
		if (irt->i4rt_copy_nonce(irt, IMG4_NONCE_DOMAIN_INDEX_TEST,
		    &nonce) != ENOTSUP) {
			h_fail("runtime copy nonce enotsup");
		}
	}
	printf("SELFTEST OK\n");
}

static void
h_print_chain(const uint8_t *bank, TrustCache_t *head, const char *rt,
    const char *name)
{
	TrustCache_t *it;

	printf("C %s %s", rt, name);
	for (it = head; it != NULL; it = it->next) {
		long slot = (long)(((const uint8_t *)(uintptr_t)it->module -
		    bank) / 128);
		printf(" %ld", slot);
	}
	printf("\n");
}

static int
h_hex2bin(const char *hex, uint8_t *out, size_t cap)
{
	size_t n = strlen(hex) / 2u;
	size_t i;

	if (n != cap) {
		return -1;
	}
	for (i = 0; i < n; i++) {
		unsigned int b;
		if (sscanf(hex + 2u * i, "%2x", &b) != 1) {
			return -1;
		}
		out[i] = (uint8_t)b;
	}
	return 0;
}

static int
h_cmd_cross(const char *bank_path, const char *ops_path,
    const char *queries_path)
{
	FILE *fp;
	uint8_t *bank;
	long bank_len;
	TrustCacheRuntime_t rts[2];
	TrustCacheMutableRuntime_t mrts[2];
	static TrustCache_t nodes[64];
	char line[512];
	unsigned op_idx = 0;
	unsigned q_idx = 0;

	fp = fopen(bank_path, "rb");
	if (fp == NULL) {
		h_fail("open bank");
	}
	{
		long want = 128 * 9;

		(void)fseek(fp, 0, SEEK_END);
		bank_len = ftell(fp);
		(void)fseek(fp, 0, SEEK_SET);
		if (bank_len != want) {
			h_fail("bank size");
		}
	}
	bank = malloc((size_t)bank_len);
	if (bank == NULL || fread(bank, 1, (size_t)bank_len, fp) !=
	    (size_t)bank_len) {
		h_fail("read bank");
	}
	fclose(fp);

	{
		unsigned k;

		for (k = 0; k < 2u; k++) {
			memset(&rts[k], 0, sizeof(rts[k]));
			memset(&mrts[k], 0, sizeof(mrts[k]));
			rts[k].mutableRT = &mrts[k];
			rts[k].allowSecondStaticTC = true;
			rts[k].allowEngineeringTC = (k == 1u);
			rts[k].allowLegacyTC = (k == 1u);
			rts[k].image4RT = img4if->i4if_v7.runtime_default;
		}
	}

	fp = fopen(ops_path, "r");
	if (fp == NULL) {
		h_fail("open ops");
	}
	while (fgets(line, sizeof(line), fp) != NULL) {
		char rtid;
		char kind[32];
		unsigned slot = 0;
		unsigned long dsize = 0;
		unsigned rt_i;
		TCType_t type;
		TCReturn_t r;

		if (sscanf(line, " %c %31s %u %lu", &rtid, kind, &slot,
		    &dsize) != 4) {
			h_fail("ops parse");
		}
		rt_i = (rtid == 'B') ? 1u : 0u;
		if (strcmp(kind, "static") == 0) {
			type = kTCTypeStatic;
		} else if (strcmp(kind, "engineering") == 0) {
			type = kTCTypeEngineering;
		} else {
			type = kTCTypeLegacy;
		}
		memset(&nodes[op_idx], 0, sizeof(nodes[op_idx]));
		r = amfi->TrustCache.loadModule(&rts[rt_i], type,
		    &nodes[op_idx], (uintptr_t)(bank + 128u * slot),
		    (size_t)dsize);
		printf("L %u 0x%02x\n", op_idx, (unsigned)r.error);
		op_idx++;
		if (op_idx >= 64u) {
			h_fail("ops overflow");
		}
	}
	fclose(fp);

	h_print_chain(bank, rts[0].staticTCHead, "A", "static");
	h_print_chain(bank, rts[0].engineeringTCHead, "A", "engineering");
	h_print_chain(bank, mrts[0].loadableTCHead, "A", "loadable");
	h_print_chain(bank, rts[1].staticTCHead, "B", "static");
	h_print_chain(bank, rts[1].engineeringTCHead, "B", "engineering");
	h_print_chain(bank, mrts[1].loadableTCHead, "B", "loadable");

	fp = fopen(queries_path, "r");
	if (fp == NULL) {
		h_fail("open queries");
	}
	while (fgets(line, sizeof(line), fp) != NULL) {
		unsigned rt_i = 0;
		unsigned qtype = 0;
		char hex[64];
		uint8_t cdhash[20];
		TrustCacheQueryToken_t tok;
		TCReturn_t r;

		if (sscanf(line, " %u %u %63s", &rt_i, &qtype, hex) != 3) {
			h_fail("queries parse");
		}
		if (h_hex2bin(hex, cdhash, sizeof(cdhash)) != 0) {
			h_fail("queries hex");
		}
		memset(&tok, 0, sizeof(tok));
		r = amfi->TrustCache.query(&rts[rt_i], (TCQueryType_t)qtype,
		    cdhash, &tok);
		if (r.error == kTCReturnSuccess) {
			const uint8_t *mod_bytes = (const uint8_t *)(uintptr_t)
			    tok.trustCache->module;
			const uint8_t *entry = (const uint8_t *)
			    tok.trustCacheEntry;
			uint32_t version = raphael_tc_read_u32(mod_bytes);
			size_t esz = raphael_tc_entry_size(version);
			long slot = (long)((mod_bytes - bank) / 128);
			long eidx = (long)((size_t)(entry - mod_bytes - 24) /
			    esz);
			printf("Q %u 0x%02x %ld %ld\n", q_idx,
			    (unsigned)r.error, slot, eidx);
		} else {
			printf("Q %u 0x%02x -1 -1\n", q_idx,
			    (unsigned)r.error);
		}
		q_idx++;
	}
	fclose(fp);
	free(bank);
	return 0;
}

int
main(int argc, char **argv)
{
	setvbuf(stdout, NULL, _IONBF, 0);
	if (argc < 2) {
		return 2;
	}
	if (strcmp(argv[1], "unregistered") == 0) {
		/* Old-baseline simulation: nothing registered yet. */
		if (img4if == NULL) {
			printf("FAIL: image4 interface not available\n");
			_Exit(31);
		}
		if (amfi == NULL) {
			printf("FAIL: amfi interface not available\n");
			_Exit(32);
		}
		if (amfi->TrustCache.version < 2u) {
			printf("FAIL: amfi interface is stale\n");
			_Exit(33);
		}
		return 0;
	}
	if (strcmp(argv[1], "double_register") == 0) {
		raphael_trust_if_register_startup();
		raphael_trust_if_register_startup();
		return 0;
	}
	raphael_trust_if_register_startup();
	if (img4_reg_calls != 1u || amfi_reg_calls != 1u) {
		h_fail("startup registration");
	}
	if (strcmp(argv[1], "all") == 0) {
		h_test_all();
		return 0;
	}
	if (strcmp(argv[1], "cross") == 0 && argc == 5) {
		return h_cmd_cross(argv[2], argv[3], argv[4]);
	}
	return 2;
}
"""

MUTATIONS = [
    (
        "load_fail_open",
        "return buildTCRet(kTCComponentLoad, kTCReturnUnsupported, 1);",
        "return buildTCRet(kTCComponentLoad, kTCReturnSuccess, 0);",
        "FAIL: tc load unsupported",
    ),
    (
        "query_match_invert",
        "memcmp(entry, cdhash, kTCEntryHashSize) == 0",
        "memcmp(entry, cdhash, kTCEntryHashSize) == 1",
        "FAIL: query hit",
    ),
    (
        "overflow_guard_disabled",
        "numEntries <= (dataSize - TC_MODULE_HDR_SIZE) / entrySize",
        "(dataSize + entrySize + numEntries) != 0",
        "FAIL: module overflow",
    ),
    (
        "ose_entitlement_pass",
        "\treturn KERN_DENIED;",
        "\treturn KERN_SUCCESS;",
        "FAIL: ose denied",
    ),
]


class TrustRuntimePatchTests(unittest.TestCase):
    def test_patch_contract_and_source_extraction(self) -> None:
        self.assertTrue(PATCH_PATH.is_file())
        self.assertTrue(LICENSE_PATH.is_file())
        self.assertIn("SPDX-License-Identifier: APSL-2.0",
                      LICENSE_PATH.read_text(encoding="utf-8"))
        patch_text = PATCH_PATH.read_text(encoding="utf-8")
        diff_headers = [
            line for line in patch_text.splitlines()
            if line.startswith("diff --git ")
        ]
        self.assertEqual(diff_headers, [
            f"diff --git a/{RUNTIME_REL} b/{RUNTIME_REL}",
            f"diff --git a/{CONF_REL} b/{CONF_REL}",
        ])
        source = _extract_source()
        self.assertTrue(source.strip())
        self.assertIn("raphael_trust_if_register_startup", source)
        self.assertIn("STARTUP(CODESIGNING, STARTUP_RANK_SECOND", source)
        self.assertIn("img4_interface_register(&raphael_img4_interface)",
                      source)
        self.assertIn("amfi_interface_register(&raphael_amfi_interface)",
                      source)
        self.assertIn("TRUST_CACHE_INTERFACE_VERSION", source)
        self.assertNotIn("__startup_func", source)
        self.assertNotIn("__startup_const", source)
        self.assertNotIn("__startup_data", source)
        self.assertNotIn("__security_const_late", source)
        self.assertNotIn("/home/", source)
        self.assertNotIn("/Users/", source)
        self.assertNotIn("/home/", patch_text)
        self.assertNotIn("/Users/", patch_text)

        conf_lines = [
            line for line in patch_text.splitlines()
            if line.startswith("+libkern/amfi/raphael_trust_runtime.c")
        ]
        self.assertEqual(conf_lines,
                         ["+libkern/amfi/raphael_trust_runtime.c\t\tstandard"])
        self.assertIn(" libkern/amfi/amfi.c \t\tstandard", patch_text)

        series = [
            line.strip()
            for line in SERIES_PATH.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        self.assertEqual(series, EXPECTED_SERIES)

    def test_source_fail_closed_invariants(self) -> None:
        source = _extract_source()
        load_body = _function_body(source, "raphael_tc_load(")
        extract_body = _function_body(source,
                                      "raphael_tc_extract_module(")
        self.assertNotIn("kTCReturnSuccess", load_body)
        self.assertNotIn("kTCReturnSuccess", extract_body)
        self.assertIn("kTCReturnUnsupported", load_body)
        self.assertIn("kTCReturnUnsupported", extract_body)
        for name, _old, _new, _marker in MUTATIONS:
            self.assertEqual(source.count(_old), 1, name)

    def test_strict_compile_and_internal_semantics(self) -> None:
        source = _extract_source()
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            for idx, extra in enumerate((["-fno-strict-aliasing"], [])):
                work = base / f"build{idx}"
                work.mkdir()
                exe = _compile_harness(work, source, extra)
                cp = _run(exe, ["all"])
                self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)
                self.assertIn("SELFTEST OK", cp.stdout)
                self.assertNotIn("FAIL", cp.stdout + cp.stderr)

    def test_unregistered_baseline_fails(self) -> None:
        source = _extract_source()
        with tempfile.TemporaryDirectory() as td:
            work = pathlib.Path(td)
            exe = _compile_harness(work, source, ["-fno-strict-aliasing"])
            cp = _run(exe, ["unregistered"])
            self.assertNotEqual(cp.returncode, 0)
            self.assertIn("FAIL: image4 interface not available", cp.stdout)
            cp = _run(exe, ["double_register"])
            self.assertEqual(cp.returncode, 3, cp.stdout + cp.stderr)

    def test_cross_model_vectors(self) -> None:
        source = _extract_source()
        with tempfile.TemporaryDirectory() as td:
            work = pathlib.Path(td)
            exe = _compile_harness(work, source, ["-fno-strict-aliasing"])
            bank = work / "bank.bin"
            ops = work / "ops.txt"
            queries = work / "queries.txt"
            bank.write_bytes(_bank_bytes())
            ops.write_text(_ops_text(), encoding="utf-8")
            queries.write_text(_queries_text(), encoding="utf-8")
            cp = _run(exe, ["cross", str(bank), str(ops), str(queries)])
            self.assertEqual(cp.returncode, 0, cp.stdout + cp.stderr)

            l_results = {}
            c_results = []
            q_results = {}
            for line in cp.stdout.splitlines():
                if line.startswith("L "):
                    _, op, err = line.split()
                    l_results[int(op)] = int(err, 16)
                elif line.startswith("C "):
                    parts = line.split()
                    c_results.append((parts[1], parts[2],
                                      [int(x) for x in parts[3:]]))
                elif line.startswith("Q "):
                    _, idx, err, slot, entry = line.split()
                    q_results[int(idx)] = (int(err, 16), int(slot),
                                           int(entry))

            # ops: observed errors equal the model expectations
            for i, (_rt, _kind, _slot, expected) in enumerate(OPS):
                self.assertEqual(l_results[i], ERR[expected],
                                 f"op {i} expected {expected}")
            # chains: head-first order exactly as the model predicts
            chains = _model_chains()
            expected_dump = [
                ("A", "static", chains["A"]["static"]),
                ("A", "engineering", chains["A"]["engineering"]),
                ("A", "loadable", chains["A"]["loadable"]),
                ("B", "static", chains["B"]["static"]),
                ("B", "engineering", chains["B"]["engineering"]),
                ("B", "loadable", chains["B"]["loadable"]),
            ]
            self.assertEqual(c_results, expected_dump)
            # queries: error code plus exact (module slot, entry index)
            for i, (rt, qtype, cdhash) in enumerate(_model_vectors()):
                want_err, want_target = _model_query(chains, "AB"[rt],
                                                     qtype, cdhash)
                got_err, got_slot, got_entry = q_results[i]
                self.assertEqual(got_err, want_err, f"query {i}")
                if want_target is None:
                    self.assertEqual((got_slot, got_entry), (-1, -1),
                                     f"query {i} target must stay unset")
                else:
                    self.assertEqual((got_slot, got_entry), want_target,
                                     f"query {i} target")
            self.assertGreaterEqual(len(l_results), 11)
            self.assertGreaterEqual(len(q_results), 38)

    def test_mutation_negative_cases(self) -> None:
        source = _extract_source()
        with tempfile.TemporaryDirectory() as td:
            base = pathlib.Path(td)
            for name, old, new, marker in MUTATIONS:
                self.assertEqual(source.count(old), 1, name)
                mutated = source.replace(old, new)
                work = base / name
                work.mkdir()
                exe = _compile_harness(work, mutated,
                                       ["-fno-strict-aliasing"])
                cp = _run(exe, ["all"])
                self.assertNotEqual(cp.returncode, 0,
                                    f"{name} mutation survived")
                output = cp.stdout + cp.stderr
                self.assertIn(marker, output, f"{name}: {output}")
            self.assertGreaterEqual(len(MUTATIONS), 4)


if __name__ == "__main__":
    unittest.main()
