#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""IMG4 / AMFI trust cache interface bootstrap model (T-M1-PRE-12).

Pure standard-library host model accompanying
docs/img4-amfi-trustcache-interface-analysis.md. Pinned XNU commit
d4514f0bc1d3f944c22d92e68b646ac3fb40d452 (pins/xnu.toml:19).

This file reads ONLY tracked repository files via Path(__file__).resolve().parents[1].
It never accesses network, device nodes, /tmp scratch data, or paths outside the
repository. Mutation negative checks spawn a child python process that runs
exactly one test method (test_mutation_target_only) with an env-passed mode and a
recursion guard (no recursive test discovery).
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import os
from pathlib import Path
import struct
import subprocess
import sys
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
PATCH_DIR = REPO_ROOT / "kernel" / "patches" / "xnu-11215.81.4"
SERIES_FILE = PATCH_DIR / "series"
CORE_0001 = PATCH_DIR / "core" / "0001-adapt-darwinloader-boot-args-and-call-external-bringup.patch"
CORE_0008 = PATCH_DIR / "core" / "0008-defer-kprintf.patch"
CORE_0009 = PATCH_DIR / "core" / "0009-defer-printf.patch"
PINS_XNU = REPO_ROOT / "pins" / "xnu.toml"
KERNEL_YML = REPO_ROOT / ".github" / "workflows" / "kernel.yml"
ADTLIB_PY = REPO_ROOT / "boot" / "adt" / "adtlib.py"
INTEGRATE_PY = REPO_ROOT / "boot" / "integrate.py"
ANALYSIS_MD = REPO_ROOT / "docs" / "img4-amfi-trustcache-interface-analysis.md"
SERIES_TEST_FILES = (
    REPO_ROOT / "tests" / "test_xnu_tree.py",
    REPO_ROOT / "tests" / "test_kernel_boot_glue.py",
    REPO_ROOT / "tests" / "test_storage_glue.py",
)


class ModelError(AssertionError):
    """Raised when the img4/amfi interface model violates its invariants."""


# ---------------------------------------------------------------------------
# Pinned constants (verified against XNU d4514f0b headers)
# ---------------------------------------------------------------------------
IMG4_INTERFACE_VERSION = 20               # libkern/libkern/img4/interface.h:58 (20u)
KERN_AMFI_INTERFACE_VERSION = 6           # libkern/libkern/amfi/amfi.h:36 (no amfi_t.version field)
TRUST_CACHE_INTERFACE_VERSION = 3         # libkern/libkern/amfi/amfi.h:131 (3u)
OSENTITLEMENTS_INTERFACE_VERSION = 1      # libkern/libkern/amfi/amfi.h:66 (1u)
IMG4_RUNTIME_STRUCT_VERSION = 5           # EXTERNAL_HEADERS/img4/runtime.h:868 (5u)

MIN_TC_VERSION_RUNTIME_INIT = 2           # kern_trustcache.c:484 (< 2 panics)
MIN_TC_VERSION_LOAD_STATIC = 1            # kern_trustcache.c:1040 (< 1 returns)
MIN_TC_VERSION_CHECK_UUID = 3             # kern_trustcache.c:664 (< 3 returns KERN_NOT_SUPPORTED)
MIN_IMG4_VERSION_GET_PAYLOAD = 15         # kern_trustcache.c:803 (< 15 returns KERN_NOT_SUPPORTED)

# mach/kern_return.h exact numeric values
KERN_SUCCESS = 0
KERN_INVALID_ARGUMENT = 4
KERN_FAILURE = 5
KERN_ALREADY_IN_SET = 11
KERN_NOT_SUPPORTED = 46
KERN_DENIED = 53
KERN_NOT_FOUND = 56

# sys/errno.h values
EPERM = 1
ENOENT = 2
ENOTSUP = 45

# pexpert/pexpert/device_tree.h:129
DT_K_SUCCESS = 1

# TrustCache/Return.h:50-84 error codes
K_TCRETURN_SUCCESS = 0x00
K_TCRETURN_ERROR = 0x01
K_TCRETURN_UNSUPPORTED = 0x21
K_TCRETURN_DUPLICATE = 0x23
K_TCRETURN_NOT_FOUND = 0x24
K_TCRETURN_INVALID_ARGUMENTS = 0x25
K_TCRETURN_INVALID_MODULE = 0x22
K_TCRETURN_NOT_PERMITTED = 0x27
K_TCRETURN_INSUFFICIENT_LENGTH = 0x26

# TrustCache/Return.h:10-48 component codes used in this design
K_TCCOMPONENT_LOAD_MODULE = 0x00
K_TCCOMPONENT_LOAD = 0x01
K_TCCOMPONENT_CHECK_RUNTIME_FOR_UUID = 0x05
K_TCCOMPONENT_EXTRACT_MODULE = 0x06
K_TCCOMPONENT_QUERY = 0x10

# TrustCache/Types.h:11-253 type/query/capability constants
K_TC_TYPE_STATIC = 0x00
K_TC_TYPE_ENGINEERING = 0x01
K_TC_TYPE_LEGACY = 0x02
K_TC_TYPE_TOTAL = 0x18
K_TC_TYPE_INVALID = 0xFF

K_TC_QUERY_TYPE_ALL = 0x00
K_TC_QUERY_TYPE_STATIC = 0x01
K_TC_QUERY_TYPE_LOADABLE = 0x02
K_TC_QUERY_TYPE_TOTAL = 0x03

K_TCCAPABILITY_NONE = 0
K_TCCAPABILITY_HASH_TYPE = 1 << 0
K_TCCAPABILITY_FLAGS = 1 << 1
K_TCCAPABILITY_CONSTRAINTS_CATEGORY = 1 << 2

# RawTypes.h:13,16 + cs_blobs.h:142: kTCEntryHashSize = CCSHA1_OUTPUT_SIZE = 20 = CS_CDHASH_LEN
TC_ENTRY_HASH_SIZE = 20
UUID_SIZE = 16
# Packed module header: uint32 version (4) + uuid[16] + uint32 numEntries (4) = 24
TC_MODULE_HDR_SIZE = 24
TC_ENTRY_SIZES = {0: 20, 1: 22, 2: 24}

# STARTUP subsystem/rank constants (osfmk/kern/startup.h:73,74,81,129-130)
STARTUP_SUB_CODESIGNING = 11
STARTUP_SUB_OSLOG = 12
STARTUP_SUB_EARLY_BOOT = 17
STARTUP_SUB_LOCKDOWN = 0xFFFFFFFF
STARTUP_RANK_FIRST = 0
STARTUP_RANK_SECOND = 1


def build_tcret(component: int, error: int, unique_error: int = 0) -> int:
    """Model TrustCache/Return.h:108-120 buildTCRet packed uint32 rawValue."""
    return ((unique_error & 0xFFFF) << 16) | ((error & 0xFF) << 8) | (component & 0xFF)


def tcret_error(raw: int) -> int:
    return (raw >> 8) & 0xFF


def tcret_component(raw: int) -> int:
    return raw & 0xFF


# ---------------------------------------------------------------------------
# Callback semantics taxonomy (never FAKE_SUCCESS)
# ---------------------------------------------------------------------------
SEM_REAL_QUERY = "REAL_QUERY"
SEM_REAL_LOAD = "REAL_LOAD"
SEM_SAFE_FAIL = "SAFE_FAIL_UNSUPPORTED"
SEM_FAKE_SUCCESS = "FAKE_SUCCESS"

ALLOWED_SEMANTICS = frozenset({SEM_REAL_QUERY, SEM_REAL_LOAD, SEM_SAFE_FAIL})

# Exact callback-to-semantics assignment of the recommended design (section 3.4.3).
EXPECTED_CALLBACK_SEMANTICS: dict[str, str] = {
    "TrustCache.loadModule": SEM_REAL_LOAD,
    "TrustCache.load": SEM_SAFE_FAIL,
    "TrustCache.query": SEM_REAL_QUERY,
    "TrustCache.getCapabilities": SEM_REAL_QUERY,
    "TrustCache.queryGetTCType": SEM_REAL_QUERY,
    "TrustCache.queryGetCapabilities": SEM_REAL_QUERY,
    "TrustCache.queryGetHashType": SEM_REAL_QUERY,
    "TrustCache.queryGetFlags": SEM_REAL_QUERY,
    "TrustCache.queryGetConstraintCategory": SEM_REAL_QUERY,
    "TrustCache.constructInvalid": SEM_REAL_LOAD,
    "TrustCache.checkRuntimeForUUID": SEM_REAL_QUERY,
    "TrustCache.extractModule": SEM_SAFE_FAIL,
    "TrustCache.getModule": SEM_REAL_QUERY,
    "TrustCache.getUUID": SEM_REAL_QUERY,
    # OSEntitlements queries/adjustments are fail-closed (KERN_DENIED/KERN_NOT_FOUND),
    # never KERN_SUCCESS privilege grants.
    "OSEntitlements.queryEntitlementBoolean": SEM_SAFE_FAIL,
    "OSEntitlements.queryEntitlementBooleanWithProc": SEM_SAFE_FAIL,
    "OSEntitlements.queryEntitlementString": SEM_SAFE_FAIL,
    "OSEntitlements.queryEntitlementStringWithProc": SEM_SAFE_FAIL,
    "OSEntitlements.copyEntitlementAsOSObject": SEM_SAFE_FAIL,
    "OSEntitlements.copyEntitlementAsOSObjectWithProc": SEM_SAFE_FAIL,
    "OSEntitlements.adjustContextWithMonitor": SEM_SAFE_FAIL,
    "OSEntitlements.adjustContextWithoutMonitor": SEM_SAFE_FAIL,
}

# M1 boot dereferences (data fields only; zero function callbacks invoked to net_init_run).
M1_DEREFERENCED_DATA_FIELDS = frozenset({
    "img4if",
    "amfi",
    "amfi->TrustCache.version",
    "img4if->i4if_v7.runtime_default",
})
M1_INVOKED_CALLBACKS: frozenset[str] = frozenset()


# ---------------------------------------------------------------------------
# (a) trust_cache_runtime_init model (kern_trustcache.c:457-498, #else branch)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Img4InterfaceState:
    is_null: bool = True
    i4if_version: int = IMG4_INTERFACE_VERSION
    # Pointer value of img4if->i4if_v7.runtime_default; stored into image4RT only,
    # target memory is never dereferenced during M1 boot.
    runtime_default_ptr: int = 0x1000


@dataclass(frozen=True)
class AmfiInterfaceState:
    is_null: bool = True
    tc_version: int = TRUST_CACHE_INTERFACE_VERSION


@dataclass(frozen=True)
class RuntimeInitResult:
    panic_message: str | None
    rt_initialized: bool
    mutable_rt_initialized: bool
    image4_rt_stored: int | None
    lock_initialized: bool
    callbacks_invoked: tuple[str, ...]
    # Flags mirrored from kern_trustcache.c:460-474 on RAPHAEL RELEASE:
    # CONFIG_SECOND_STATIC_TRUST_CACHE=1, TRUST_CACHE_INCLUDE_INTERNAL_CODE=0.
    allow_second_static_tc: bool = True
    allow_engineering_tc: bool = False


def simulate_trust_cache_runtime_init(img4: Img4InterfaceState, mfi: AmfiInterfaceState) -> RuntimeInitResult:
    if img4.is_null:
        return RuntimeInitResult("image4 interface not available", False, False, None, False, ())
    if mfi.is_null:
        return RuntimeInitResult("amfi interface not available", False, False, None, False, ())
    if mfi.tc_version < MIN_TC_VERSION_RUNTIME_INIT:
        return RuntimeInitResult("amfi interface is stale", False, False, None, False, ())
    # trustCacheInitializeRuntime (restored EXTERNAL_HEADERS/TrustCache/API.h:28-50):
    # static inline memset + pointer/flag stores only; stores runtime_default_ptr,
    # never dereferences image4RT target and never invokes an interface callback.
    return RuntimeInitResult(
        panic_message=None,
        rt_initialized=True,
        mutable_rt_initialized=True,
        image4_rt_stored=img4.runtime_default_ptr,
        lock_initialized=True,
        callbacks_invoked=(),
    )


# ---------------------------------------------------------------------------
# (b) load_static_trust_cache model (kern_trustcache.c:1023-1159)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class StaticLoadResult:
    panic_message: str | None
    return_reason: str
    static_init_flag: bool
    static_loaded: bool
    callbacks_invoked: tuple[str, ...]


def simulate_load_static_trust_cache(
    mfi: AmfiInterfaceState,
    *,
    rt_is_null: bool = False,
    memory_map_lookup_err: int = 0,       # SecureDTLookupEntry error != kSuccess(1)
    has_tc_property: bool = False,
    tc_prop_length: int = 16,             # sizeof(DTTrustCacheRange) = 16
    segment_length: int = 0,
    num_caches: int = 0,
    loadmodule_error: int = K_TCRETURN_SUCCESS,
    allow_engineering_tc: bool = False,   # RAPHAEL RELEASE = False
) -> StaticLoadResult:
    # :1033 sets trust_cache_static_init = true before any early return.
    static_init_flag = True
    if rt_is_null:
        return StaticLoadResult(None, "rt_null", static_init_flag, False, ())
    if mfi.tc_version < MIN_TC_VERSION_LOAD_STATIC:
        return StaticLoadResult(None, "version_lt_1", static_init_flag, False, ())
    if memory_map_lookup_err != DT_K_SUCCESS:
        # :1047-1050: chosen/memory-map absent -> safe return, zero callbacks.
        return StaticLoadResult(None, "no_chosen_memory_map", static_init_flag, False, ())

    tc_offsets_nonnull = has_tc_property
    effective_segment_length = segment_length if has_tc_property else 0
    if has_tc_property and tc_prop_length != 16:
        return StaticLoadResult("unexpected size for TrustCache property", "panic", static_init_flag, False, ())
    if effective_segment_length == 0:
        if tc_offsets_nonnull and num_caches != 0:
            return StaticLoadResult(
                "trust cache segment is zero length but trust caches are available",
                "panic", static_init_flag, False, (),
            )
        # :1070-1071: no external trust caches -> safe return, zero callbacks.
        return StaticLoadResult(None, "segment_length_zero", static_init_flag, False, ())

    if num_caches == 0:
        return StaticLoadResult(
            "trust cache segment isn't zero but no trust caches available",
            "panic", static_init_flag, False, (),
        )

    invoked: list[str] = []
    static_loaded = False
    for i in range(num_caches):
        is_static = i == 0
        if not is_static and not allow_engineering_tc:
            continue  # :1123-1126 engineering skipped on RAPHAEL RELEASE
        invoked.append("TrustCache.loadModule")
        if loadmodule_error != K_TCRETURN_SUCCESS:
            if is_static:
                return StaticLoadResult(
                    "failed to load static trust cache module",
                    "panic", static_init_flag, static_loaded, tuple(invoked),
                )
            continue
        if is_static:
            static_loaded = True
    return StaticLoadResult(None, "completed_loop", static_init_flag, static_loaded, tuple(invoked))


# ---------------------------------------------------------------------------
# (c) Startup timing model
# STAGE_ID -> (source description, monotonic execution order)
# ---------------------------------------------------------------------------
BOOT_STAGES: tuple[tuple[str, str], ...] = (
    ("startup_qsort", "osfmk/kern/startup.c:279 qsort of __BOOTDATA,__init_entry_set"),
    ("cs_init_startup", "kern_cs.c:190 STARTUP(CODESIGNING, STARTUP_RANK_FIRST, cs_init)"),
    ("recommended_interface_register", "STARTUP(CODESIGNING, STARTUP_RANK_SECOND, ...) inside startup.c:453"),
    ("oslog_callbacks", "osfmk/kern/startup.c:453 upto(STARTUP_SUB_OSLOG) subsystem 12 callbacks"),
    ("code_signing_init_config", "osfmk/kern/startup.c:534-535 code_signing_init/code_signing_configuration"),
    ("pe_init_iokit", "osfmk/kern/startup.c:708 PE_init_iokit()"),
    ("early_boot_callbacks", "osfmk/kern/startup.c:717 upto(STARTUP_SUB_EARLY_BOOT)"),
    ("spllo", "osfmk/kern/startup.c:723 spllo()"),
    ("mac_policy_initmach", "osfmk/kern/startup.c:738 mac_policy_initmach()"),
    ("trust_cache_runtime_init", "osfmk/kern/startup.c:769 trust_cache_runtime_init()"),
    ("load_static_trust_cache", "osfmk/kern/startup.c:772 load_static_trust_cache()"),
    ("startup_sub_lockdown", "osfmk/kern/startup.c:774 upto(STARTUP_SUB_LOCKDOWN)"),
    ("oskext_remove_kext_bootstrap", "osfmk/kern/startup.c:783 OSKextRemoveKextBootstrap()"),
    ("machine_lockdown_entry", "osfmk/kern/startup.c:794 machine_lockdown()"),
    ("machine_lockdown_ro_data_const", "machine_routines.c:561 -> arm_vm_init.c:1750 arm_vm_page_granular_RNX(DATA_CONST)"),
    ("pe_lockdown_iokit", "osfmk/kern/startup.c:807 PE_lockdown_iokit()"),
    ("bsd_init", "osfmk/kern/startup.c:824 bsd_init()"),
    ("iokit_initialize_time", "bsd/kern/bsd_init.c:695 IOKitInitializeTime()"),
    ("bsd_autoconf", "bsd/kern/bsd_init.c:803 bsd_autoconf()"),
    ("bsd_net_init_run", "bsd/kern/bsd_init.c:874 net_init_run()"),
)
STAGE_INDEX = {sid: idx for idx, (sid, _src) in enumerate(BOOT_STAGES)}

TRUST_INIT_STAGE = "trust_cache_runtime_init"
MACHINE_LOCKDOWN_RO_STAGE = "machine_lockdown_ro_data_const"

# All TrustCache / OSEntitlements callbacks we implement must be non-NULL pointers
# (none are None in this dict because it maps name -> semantic class string).
RECOMMENDED_CALLBACKS: dict[str, str] = dict(EXPECTED_CALLBACK_SEMANTICS)


@dataclass(frozen=True)
class RegistrationPlan:
    subsystem: int = STARTUP_SUB_CODESIGNING
    subsystem_name: str = "CODESIGNING"
    rank: int = STARTUP_RANK_SECOND
    register_stage: str = "recommended_interface_register"
    img4_registered: bool = True
    amfi_registered: bool = True
    tc_version: int = TRUST_CACHE_INTERFACE_VERSION
    i4if_version: int = IMG4_INTERFACE_VERSION
    ose_version: int = OSENTITLEMENTS_INTERFACE_VERSION
    runtime_default_is_valid_struct: bool = True
    callbacks: dict[str, str] = field(default_factory=lambda: dict(RECOMMENDED_CALLBACKS))


RECOMMENDED_PLAN = RegistrationPlan()


def validate_registration_plan(plan: RegistrationPlan) -> None:
    """Validate recommended interface plan; raises ModelError on any violation."""
    if plan.register_stage not in STAGE_INDEX:
        raise ModelError(f"registration timing invariant unknown register_stage {plan.register_stage!r}")
    reg_idx = STAGE_INDEX[plan.register_stage]
    tc_idx = STAGE_INDEX[TRUST_INIT_STAGE]
    ro_idx = STAGE_INDEX[MACHINE_LOCKDOWN_RO_STAGE]
    if not (reg_idx < tc_idx < ro_idx):
        raise ModelError(
            "registration timing invariant violated: require "
            "register_stage < trust_cache_runtime_init_stage < machine_lockdown_ro_stage "
            "(__DATA_CONST read-only at arm_vm_init.c:1750; STARTUP_SUB_LOCKDOWN also too late)"
        )
    # Also enforce that STARTUP subsystem/rank selection really runs before OSLOG
    # and is not placed in the post-trust-cache STARTUP_SUB_LOCKDOWN bucket.
    if plan.subsystem == STARTUP_SUB_LOCKDOWN or plan.subsystem >= STARTUP_SUB_OSLOG:
        raise ModelError(
            "registration timing invariant violated: subsystem must be CODESIGNING "
            "so it executes before OSLOG and before trust_cache_runtime_init"
        )
    if plan.subsystem == STARTUP_SUB_CODESIGNING and plan.rank <= STARTUP_RANK_FIRST:
        # Must not race/tie with cs_init at rank FIRST; we use STARTUP_RANK_SECOND.
        raise ModelError("registration rank must be STARTUP_RANK_SECOND (after cs_init rank FIRST)")

    # Trust cache runtime check matrix: img4if must be registered to a valid struct
    # with a valid runtime_default struct pointer for IMG4_RUNTIME_DEFAULT read.
    if not plan.img4_registered or not plan.runtime_default_is_valid_struct:
        raise ModelError("img4if interface must be registered with a valid img4_interface_t struct")
    if not plan.amfi_registered:
        raise ModelError("amfi interface not available: amfi must be registered")
    if plan.tc_version < MIN_TC_VERSION_RUNTIME_INIT:
        raise ModelError(f"amfi TrustCache.version {plan.tc_version} < {MIN_TC_VERSION_RUNTIME_INIT} (amfi interface is stale)")
    if plan.tc_version != TRUST_CACHE_INTERFACE_VERSION:
        raise ModelError("TrustCache.version must equal TRUST_CACHE_INTERFACE_VERSION (3u)")
    if plan.i4if_version != IMG4_INTERFACE_VERSION:
        raise ModelError("i4if_version must equal IMG4_INTERFACE_VERSION (20u)")
    if plan.ose_version != OSENTITLEMENTS_INTERFACE_VERSION:
        raise ModelError("OSEntitlements.version must equal OSENTITLEMENTS_INTERFACE_VERSION (1u)")

    for name, sem in plan.callbacks.items():
        if sem == SEM_FAKE_SUCCESS or sem not in ALLOWED_SEMANTICS:
            raise ModelError(f"callback {name} uses forbidden semantics {sem} (FAKE_SUCCESS forbidden)")
    for required_name, expected_sem in EXPECTED_CALLBACK_SEMANTICS.items():
        got = plan.callbacks.get(required_name)
        if got is None:
            raise ModelError(f"required callback {required_name} has NULL/None implementation")
        if got != expected_sem:
            raise ModelError(
                f"callback {required_name} semantics {got} != expected {expected_sem}"
            )

    # End-to-end simulation on RAPHAEL default ADT must pass without invoking callbacks.
    init_res = simulate_trust_cache_runtime_init(
        Img4InterfaceState(is_null=not plan.img4_registered, i4if_version=plan.i4if_version, runtime_default_ptr=0x4242),
        AmfiInterfaceState(is_null=not plan.amfi_registered, tc_version=plan.tc_version),
    )
    if init_res.panic_message is not None:
        raise ModelError(f"recommended plan would panic in trust_cache_runtime_init: {init_res.panic_message}")
    static_res = simulate_load_static_trust_cache(
        AmfiInterfaceState(is_null=not plan.amfi_registered, tc_version=plan.tc_version)
    )
    if static_res.panic_message is not None or static_res.callbacks_invoked:
        raise ModelError("load_static_trust_cache on default RAPHAEL ADT must not panic or invoke callbacks")


# ---------------------------------------------------------------------------
# Behavioral model of the recommended REAL_LOAD / REAL_QUERY runtime
# (parses real packed TrustCache v0/v1/v2 module bytes; never fakes load/query)
# ---------------------------------------------------------------------------
@dataclass
class _TCObject:
    tc_type: int
    module_bytes: bytes
    version: int
    uuid: bytes
    num_entries: int

    def entry_offset(self, idx: int) -> int:
        return TC_MODULE_HDR_SIZE + idx * TC_ENTRY_SIZES[self.version]


class TrustCacheRuntimeModel:
    """Real linked-list + module-byte query model (mirrors Types.h/RawTypes.h)."""

    def __init__(self, *, allow_engineering_tc: bool = False, allow_legacy_tc: bool = False) -> None:
        self.allow_engineering_tc = allow_engineering_tc
        self.allow_legacy_tc = allow_legacy_tc
        self.static_list: list[_TCObject] = []
        self.engineering_list: list[_TCObject] = []
        self.loadable_list: list[_TCObject] = []

    def _all_lists(self) -> tuple[list[_TCObject], ...]:
        return (self.static_list, self.engineering_list, self.loadable_list)

    def _find_uuid(self, uuid: bytes) -> _TCObject | None:
        for lst in self._all_lists():
            for tc in lst:
                if tc.uuid == uuid:
                    return tc
        return None

    def load_module(self, tc_type: int, data: bytes) -> int:
        """Model TrustCache.loadModule -> TCReturn_t raw uint32."""
        if data is None or len(data) < TC_MODULE_HDR_SIZE:
            return build_tcret(K_TCCOMPONENT_LOAD_MODULE, K_TCRETURN_INSUFFICIENT_LENGTH)
        version, = struct.unpack_from("<I", data, 0)
        if version not in TC_ENTRY_SIZES:
            return build_tcret(K_TCCOMPONENT_LOAD_MODULE, K_TCRETURN_INVALID_MODULE)
        num_entries, = struct.unpack_from("<I", data, 20)
        entry_size = TC_ENTRY_SIZES[version]
        if num_entries * entry_size > len(data) - TC_MODULE_HDR_SIZE:
            return build_tcret(K_TCCOMPONENT_LOAD_MODULE, K_TCRETURN_INVALID_MODULE)
        if tc_type not in (K_TC_TYPE_STATIC, K_TC_TYPE_ENGINEERING, K_TC_TYPE_LEGACY):
            return build_tcret(K_TCCOMPONENT_LOAD_MODULE, K_TCRETURN_INVALID_ARGUMENTS)
        if tc_type == K_TC_TYPE_ENGINEERING and not self.allow_engineering_tc:
            return build_tcret(K_TCCOMPONENT_LOAD_MODULE, K_TCRETURN_NOT_PERMITTED)
        if tc_type == K_TC_TYPE_LEGACY and not self.allow_legacy_tc:
            return build_tcret(K_TCCOMPONENT_LOAD_MODULE, K_TCRETURN_NOT_PERMITTED)
        uuid = data[4:4 + UUID_SIZE]
        if self._find_uuid(uuid) is not None:
            return build_tcret(K_TCCOMPONENT_LOAD_MODULE, K_TCRETURN_DUPLICATE)

        tc = _TCObject(tc_type, bytes(data), version, uuid, num_entries)
        if tc_type == K_TC_TYPE_STATIC:
            self.static_list.append(tc)
        elif tc_type == K_TC_TYPE_ENGINEERING:
            self.engineering_list.append(tc)
        else:
            self.loadable_list.append(tc)
        return build_tcret(K_TCCOMPONENT_LOAD_MODULE, K_TCRETURN_SUCCESS)

    def query(self, query_type: int, cdhash: bytes) -> tuple[int, tuple[_TCObject, int] | None]:
        """Model TrustCache.query: (TCReturn_t, (tc, entry_offset) or None)."""
        if cdhash is None or len(cdhash) < TC_ENTRY_HASH_SIZE or query_type >= K_TC_QUERY_TYPE_TOTAL:
            return build_tcret(K_TCCOMPONENT_QUERY, K_TCRETURN_INVALID_ARGUMENTS), None
        pools: list[list[_TCObject]] = []
        if query_type in (K_TC_QUERY_TYPE_ALL, K_TC_QUERY_TYPE_STATIC):
            pools.append(self.static_list)
            pools.append(self.engineering_list)
        if query_type in (K_TC_QUERY_TYPE_ALL, K_TC_QUERY_TYPE_LOADABLE):
            pools.append(self.loadable_list)
        for pool in pools:
            for tc in pool:
                esz = TC_ENTRY_SIZES[tc.version]
                # Binary search for sorted v1/v2 modules, linear scan for v0.
                if tc.version == 0:
                    indices: list[int] = list(range(tc.num_entries))
                else:
                    lo, hi = 0, tc.num_entries - 1
                    indices = []
                    while lo <= hi:
                        mid = (lo + hi) // 2
                        off = tc.entry_offset(mid)
                        cand = tc.module_bytes[off:off + TC_ENTRY_HASH_SIZE]
                        if cand == cdhash:
                            indices = [mid]
                            break
                        if cand < cdhash:
                            lo = mid + 1
                        else:
                            hi = mid - 1
                for idx in indices:
                    off = tc.entry_offset(idx)
                    if tc.module_bytes[off:off + TC_ENTRY_HASH_SIZE] == cdhash:
                        return (
                            build_tcret(K_TCCOMPONENT_QUERY, K_TCRETURN_SUCCESS),
                            (tc, off),
                        )
        return build_tcret(K_TCCOMPONENT_QUERY, K_TCRETURN_NOT_FOUND), None

    @staticmethod
    def query_get_tc_type(token: tuple[_TCObject, int] | None) -> tuple[int, int]:
        if token is None:
            return build_tcret(K_TCCOMPONENT_QUERY, K_TCRETURN_INVALID_ARGUMENTS), K_TC_TYPE_INVALID
        tc, _off = token
        return build_tcret(K_TCCOMPONENT_QUERY, K_TCRETURN_SUCCESS), tc.tc_type

    @staticmethod
    def query_get_flags(token: tuple[_TCObject, int] | None) -> tuple[int, int]:
        if token is None:
            return build_tcret(K_TCCOMPONENT_QUERY, K_TCRETURN_INVALID_ARGUMENTS), 0
        tc, off = token
        if tc.version == 0:
            return build_tcret(K_TCCOMPONENT_QUERY, K_TCRETURN_UNSUPPORTED), 0
        return build_tcret(K_TCCOMPONENT_QUERY, K_TCRETURN_SUCCESS), tc.module_bytes[off + 21]

    @staticmethod
    def query_get_hash_type(token: tuple[_TCObject, int] | None) -> tuple[int, int]:
        if token is None:
            return build_tcret(K_TCCOMPONENT_QUERY, K_TCRETURN_INVALID_ARGUMENTS), 0
        tc, off = token
        if tc.version == 0:
            return build_tcret(K_TCCOMPONENT_QUERY, K_TCRETURN_UNSUPPORTED), 0
        return build_tcret(K_TCCOMPONENT_QUERY, K_TCRETURN_SUCCESS), tc.module_bytes[off + 20]

    @staticmethod
    def get_capabilities(tc: _TCObject | None) -> tuple[int, int]:
        if tc is None:
            return build_tcret(K_TCCOMPONENT_QUERY, K_TCRETURN_INVALID_ARGUMENTS), 0
        if tc.version == 0:
            caps = K_TCCAPABILITY_NONE
        elif tc.version == 1:
            caps = K_TCCAPABILITY_HASH_TYPE | K_TCCAPABILITY_FLAGS
        else:
            caps = K_TCCAPABILITY_HASH_TYPE | K_TCCAPABILITY_FLAGS | K_TCCAPABILITY_CONSTRAINTS_CATEGORY
        return build_tcret(K_TCCOMPONENT_QUERY, K_TCRETURN_SUCCESS), caps

    def check_runtime_for_uuid(self, uuid: bytes) -> int:
        if self._find_uuid(uuid) is None:
            return build_tcret(K_TCCOMPONENT_CHECK_RUNTIME_FOR_UUID, K_TCRETURN_NOT_FOUND)
        return build_tcret(K_TCCOMPONENT_CHECK_RUNTIME_FOR_UUID, K_TCRETURN_SUCCESS)

    def load_img4_verified(self, payload: bytes, manifest: bytes) -> int:
        """Model TrustCache.load: cryptographic image4 validation unavailable.

        Never returns kTCReturnSuccess and never links into runtime lists.
        """
        return build_tcret(K_TCCOMPONENT_LOAD, K_TCRETURN_UNSUPPORTED, 1)


def xnu_query_trust_cache_model(rt: TrustCacheRuntimeModel, query_type: int, cdhash: bytes) -> tuple[int, object]:
    """Model kern_trustcache.c:620-656 mapping TCReturn_t -> kern_return_t."""
    raw, token = rt.query(query_type, cdhash)
    err = tcret_error(raw)
    if err == K_TCRETURN_SUCCESS:
        return KERN_SUCCESS, token
    if err == K_TCRETURN_NOT_FOUND:
        return KERN_NOT_FOUND, None
    return KERN_FAILURE, None


def plan_next_core_patch_entry(base_series: list[str], slug: str) -> str:
    """Compute the next free core/NNNN patch entry (0011 for current main series)."""
    nums: list[int] = []
    for entry in base_series:
        if entry.startswith("core/") and len(entry) >= len("core/0000"):
            digits = entry[len("core/"):len("core/") + 4]
            if digits.isdigit():
                nums.append(int(digits))
    nxt = max(nums) + 1 if nums else 1
    return f"core/{nxt:04d}-{slug}.patch"


def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Unit tests
# ---------------------------------------------------------------------------
class Img4AmfiTrustCacheModelTests(unittest.TestCase):
    def test_trust_cache_runtime_init_matrix_and_exact_panics(self) -> None:
        r0 = simulate_trust_cache_runtime_init(Img4InterfaceState(is_null=True), AmfiInterfaceState(is_null=True))
        self.assertEqual(r0.panic_message, "image4 interface not available")
        self.assertFalse(r0.rt_initialized)
        self.assertEqual(r0.callbacks_invoked, ())

        # img4if non-NULL but amfi NULL -> second panic string (proves order img4 before amfi).
        r1 = simulate_trust_cache_runtime_init(Img4InterfaceState(is_null=False), AmfiInterfaceState(is_null=True))
        self.assertEqual(r1.panic_message, "amfi interface not available")

        # amfi non-NULL but version 1 -> stale panic.
        for bad_ver in (0, 1):
            r2 = simulate_trust_cache_runtime_init(
                Img4InterfaceState(is_null=False),
                AmfiInterfaceState(is_null=False, tc_version=bad_ver),
            )
            self.assertEqual(r2.panic_message, "amfi interface is stale")
            self.assertFalse(r2.rt_initialized)

        # Good interfaces: no panic, image4RT gets img4if->i4if_v7.runtime_default,
        # zero function callbacks invoked.
        r3 = simulate_trust_cache_runtime_init(
            Img4InterfaceState(is_null=False, runtime_default_ptr=0xABC000),
            AmfiInterfaceState(is_null=False, tc_version=3),
        )
        self.assertIsNone(r3.panic_message)
        self.assertTrue(r3.rt_initialized and r3.mutable_rt_initialized and r3.lock_initialized)
        self.assertEqual(r3.image4_rt_stored, 0xABC000)
        self.assertEqual(r3.callbacks_invoked, ())
        self.assertTrue(r3.allow_second_static_tc)
        self.assertFalse(r3.allow_engineering_tc)

    def test_load_static_trust_cache_matrix(self) -> None:
        good_amfi = AmfiInterfaceState(is_null=False, tc_version=3)
        # Default RAPHAEL ADT: no chosen/memory-map -> safe return, zero callbacks.
        r_def = simulate_load_static_trust_cache(good_amfi, memory_map_lookup_err=-1)
        self.assertIsNone(r_def.panic_message)
        self.assertEqual(r_def.return_reason, "no_chosen_memory_map")
        self.assertTrue(r_def.static_init_flag)
        self.assertFalse(r_def.static_loaded)
        self.assertEqual(r_def.callbacks_invoked, ())

        # chosen/memory-map node present but no TrustCache property -> tc_segment_length == 0 branch.
        r_nolong = simulate_load_static_trust_cache(
            good_amfi, memory_map_lookup_err=DT_K_SUCCESS, has_tc_property=False
        )
        self.assertIsNone(r_nolong.panic_message)
        self.assertEqual(r_nolong.return_reason, "segment_length_zero")
        self.assertEqual(r_nolong.callbacks_invoked, ())

        # version < 1 safe return without callbacks.
        r_v0 = simulate_load_static_trust_cache(
            AmfiInterfaceState(is_null=False, tc_version=0), memory_map_lookup_err=DT_K_SUCCESS
        )
        self.assertIsNone(r_v0.panic_message)
        self.assertEqual(r_v0.return_reason, "version_lt_1")
        self.assertEqual(r_v0.callbacks_invoked, ())

        # panic branches before/inside module load.
        r_badlen = simulate_load_static_trust_cache(
            good_amfi, memory_map_lookup_err=DT_K_SUCCESS, has_tc_property=True, tc_prop_length=8
        )
        self.assertEqual(r_badlen.panic_message, "unexpected size for TrustCache property")
        self.assertEqual(r_badlen.callbacks_invoked, ())

        r_static_fail = simulate_load_static_trust_cache(
            good_amfi,
            memory_map_lookup_err=DT_K_SUCCESS,
            has_tc_property=True,
            segment_length=256,
            num_caches=1,
            loadmodule_error=K_TCRETURN_INVALID_MODULE,
        )
        self.assertEqual(r_static_fail.panic_message, "failed to load static trust cache module")
        self.assertEqual(r_static_fail.callbacks_invoked, ("TrustCache.loadModule",))

    def test_timing_invariant_register_before_trust_init_before_data_const_ro(self) -> None:
        validate_registration_plan(RECOMMENDED_PLAN)
        idx = STAGE_INDEX
        self.assertLess(
            idx[RECOMMENDED_PLAN.register_stage],
            idx["trust_cache_runtime_init"],
        )
        self.assertLess(
            idx["trust_cache_runtime_init"],
            idx["machine_lockdown_ro_data_const"],
        )
        # STARTUP(CODESIGNING, STARTUP_RANK_SECOND) runs before OSLOG (subsystem 12)
        # and hence before the mainline's oslog_init_firehose obstacle.
        self.assertEqual(STARTUP_SUB_CODESIGNING, 11)
        self.assertLess(STARTUP_SUB_CODESIGNING, STARTUP_SUB_OSLOG)
        self.assertLess(
            idx["recommended_interface_register"],
            idx["oslog_callbacks"],
        )
        # STARTUP(LOCKDOWN, ...) is too late for trust_cache_runtime_init even though
        # it precedes machine_lockdown; validate_registration_plan must reject it.
        late_for_tc = replace(RECOMMENDED_PLAN, register_stage="startup_sub_lockdown")
        self.assertLess(idx["startup_sub_lockdown"], idx["machine_lockdown_ro_data_const"])
        with self.assertRaises(ModelError) as ctx:
            validate_registration_plan(late_for_tc)
        self.assertIn("registration timing invariant", str(ctx.exception))

    def test_constants_and_callback_semantics_classification(self) -> None:
        self.assertEqual(TRUST_CACHE_INTERFACE_VERSION, 3)
        self.assertGreaterEqual(TRUST_CACHE_INTERFACE_VERSION, 2)
        self.assertGreaterEqual(TRUST_CACHE_INTERFACE_VERSION, 3)
        self.assertEqual(IMG4_INTERFACE_VERSION, 20)
        self.assertGreaterEqual(IMG4_INTERFACE_VERSION, MIN_IMG4_VERSION_GET_PAYLOAD)
        self.assertEqual(OSENTITLEMENTS_INTERFACE_VERSION, 1)
        self.assertEqual(KERN_AMFI_INTERFACE_VERSION, 6)
        self.assertEqual(K_TCRETURN_SUCCESS, 0)
        self.assertNotEqual(K_TCRETURN_UNSUPPORTED, K_TCRETURN_SUCCESS)

        # M1 path invokes zero callbacks and only dereferences 4 known data fields.
        self.assertEqual(M1_INVOKED_CALLBACKS, frozenset())
        self.assertEqual(len(M1_DEREFERENCED_DATA_FIELDS), 4)

        # Every TrustCache callback in the recommended plan has expected semantics,
        # and forbidden FAKE_SUCCESS / unknown labels are rejected in-process too.
        for name, expected in EXPECTED_CALLBACK_SEMANTICS.items():
            self.assertEqual(RECOMMENDED_PLAN.callbacks.get(name), expected)
            self.assertNotEqual(RECOMMENDED_PLAN.callbacks.get(name), SEM_FAKE_SUCCESS)
        bad_cbs = dict(RECOMMENDED_PLAN.callbacks)
        bad_cbs["TrustCache.load"] = SEM_FAKE_SUCCESS
        with self.assertRaises(ModelError):
            validate_registration_plan(replace(RECOMMENDED_PLAN, callbacks=bad_cbs))
        missing_cbs = dict(RECOMMENDED_PLAN.callbacks)
        del missing_cbs["TrustCache.query"]
        with self.assertRaises(ModelError):
            validate_registration_plan(replace(RECOMMENDED_PLAN, callbacks=missing_cbs))

    def test_real_runtime_model_queries_and_refuses_unsigned_load(self) -> None:
        rt = TrustCacheRuntimeModel(allow_engineering_tc=False)
        # Build two synthetic packed v1 modules with sorted CDHashes (real RawTypes layout).
        hash_a = bytes(range(1, 21))
        hash_b = bytes(range(101, 121))

        def make_v1(uuid_byte: int, entries: list[tuple[bytes, int, int]]) -> bytes:
            hdr = struct.pack("<I", 1) + bytes([uuid_byte]) * 16 + struct.pack("<I", len(entries))
            body = b"".join(h + bytes([ht, fl]) for h, ht, fl in sorted(entries, key=lambda e: e[0]))
            return hdr + body

        mod_a = make_v1(0x11, [(hash_a, 2, 0x1), (hash_b, 2, 0x0)])
        ret = rt.load_module(K_TC_TYPE_STATIC, mod_a)
        self.assertEqual(tcret_error(ret), K_TCRETURN_SUCCESS)
        self.assertEqual(tcret_component(ret), K_TCCOMPONENT_LOAD_MODULE)

        # Duplicate UUID rejected with kTCReturnDuplicate, list unchanged.
        dup = rt.load_module(K_TC_TYPE_STATIC, mod_a)
        self.assertEqual(tcret_error(dup), K_TCRETURN_DUPLICATE)
        self.assertEqual(len(rt.static_list), 1)

        # Found entry: query returns real KERN_SUCCESS and real flags/hash_type.
        kr, token = xnu_query_trust_cache_model(rt, K_TC_QUERY_TYPE_ALL, hash_a)
        self.assertEqual(kr, KERN_SUCCESS)
        f_raw, flags = rt.query_get_flags(token)  # type: ignore[arg-type]
        t_raw, tc_type = rt.query_get_tc_type(token)  # type: ignore[arg-type]
        self.assertEqual(tcret_error(f_raw), K_TCRETURN_SUCCESS)
        self.assertEqual(flags, 0x1)
        self.assertEqual(tcret_error(t_raw), K_TCRETURN_SUCCESS)
        self.assertEqual(tc_type, K_TC_TYPE_STATIC)
        caps_raw, caps = rt.get_capabilities(token[0])  # type: ignore[index]
        self.assertEqual(tcret_error(caps_raw), K_TCRETURN_SUCCESS)
        self.assertEqual(caps, K_TCCAPABILITY_HASH_TYPE | K_TCCAPABILITY_FLAGS)

        # Missing CDHash: returns KERN_NOT_FOUND (never fake KERN_SUCCESS).
        absent = bytes([0xEE]) * 20
        kr_nf, token_nf = xnu_query_trust_cache_model(rt, K_TC_QUERY_TYPE_ALL, absent)
        self.assertEqual(kr_nf, KERN_NOT_FOUND)
        self.assertIsNone(token_nf)

        # UUID check reflects actual loaded UUIDs.
        self.assertEqual(tcret_error(rt.check_runtime_for_uuid(bytes([0x11]) * 16)), K_TCRETURN_SUCCESS)
        self.assertEqual(tcret_error(rt.check_runtime_for_uuid(bytes([0x99]) * 16)), K_TCRETURN_NOT_FOUND)

        # Engineering module blocked by allowEngineeringTC=False (RAPHAEL RELEASE).
        self.assertEqual(
            tcret_error(rt.load_module(K_TC_TYPE_ENGINEERING, make_v1(0x22, []))),
            K_TCRETURN_NOT_PERMITTED,
        )

        # Unverified image4 load must NEVER succeed and must NEVER add trust cache.
        before_count = len(rt.static_list) + len(rt.engineering_list) + len(rt.loadable_list)
        lret = rt.load_img4_verified(b"arbitrary-payload", b"forged-manifest")
        self.assertNotEqual(tcret_error(lret), K_TCRETURN_SUCCESS)
        self.assertEqual(tcret_error(lret), K_TCRETURN_UNSUPPORTED)
        after_count = len(rt.static_list) + len(rt.engineering_list) + len(rt.loadable_list)
        self.assertEqual(before_count, after_count)

    def test_repository_contract_reads_offline(self) -> None:
        pins = read_text(PINS_XNU)
        self.assertIn("d4514f0bc1d3f944c22d92e68b646ac3fb40d452", pins)
        self.assertIn("663906528d1cd5ea8fde7de6f16de73db9511549", pins)

        kyml = read_text(KERNEL_YML)
        self.assertIn("./tools/xnu-tree sync", kyml)
        self.assertIn("bash build.sh", kyml)
        self.assertIn("EXTERNAL_MODULE_OBJECTS", kyml)

        p0001 = read_text(CORE_0001)
        self.assertIn("config/MASTER.arm64.raphael", p0001)
        self.assertIn("config_imageboot", p0001)
        self.assertNotIn("config_imageboot_img4", p0001)
        self.assertNotIn("#define XNU_MONITOR", p0001)
        self.assertNotIn("#define CONFIG_SPTM", p0001)
        # series must contain current main core/0001..0009 after link/0001.
        series_lines = [
            ln.strip() for ln in read_text(SERIES_FILE).splitlines()
            if ln.strip() and not ln.lstrip().startswith("#")
        ]
        core_in_series = [e for e in series_lines if e.startswith("core/")]
        self.assertEqual(len(core_in_series), len(set(core_in_series)))
        for idx in range(1, 10):
            matches = [e for e in series_lines if e.startswith(f"core/{idx:04d}-")]
            self.assertEqual(len(matches), 1, f"missing core/{idx:04d} in series")
        pos = [series_lines.index(m) for m in [next(e for e in series_lines if e.startswith(f"core/{i:04d}-")) for i in range(1, 10)]]
        self.assertEqual(pos, sorted(pos))
        # Deterministic tools/xnu-tree export numbering: counters['core'] counts core
        # commits from 1, so next number == max existing core/NNNN + 1 (0010 on current
        # main with core/0001..0009; 0011 if a core/0010 was merged first).
        core_nums = [
            int(e[len("core/"):len("core/") + 4]) for e in series_lines if e.startswith("core/")
        ]
        expected_next_num = max(core_nums) + 1
        nxt = plan_next_core_patch_entry(series_lines, "builtin-trust-runtime-interfaces")
        self.assertEqual(nxt, f"core/{expected_next_num:04d}-builtin-trust-runtime-interfaces.patch")
        fake9 = [f"core/{i:04d}-x.patch" for i in range(1, 10)]
        self.assertEqual(
            plan_next_core_patch_entry(fake9, "builtin-trust-runtime-interfaces"),
            "core/0010-builtin-trust-runtime-interfaces.patch",
        )
        fake10 = fake9 + ["core/0010-other.patch"]
        self.assertEqual(
            plan_next_core_patch_entry(fake10, "builtin-trust-runtime-interfaces"),
            "core/0011-builtin-trust-runtime-interfaces.patch",
        )

        for adt_file in (ADTLIB_PY, INTEGRATE_PY):
            text = read_text(adt_file)
            self.assertNotIn("TrustCache", text)
            self.assertNotIn("memory-map", text)

        for stf in SERIES_TEST_FILES:
            self.assertTrue(stf.is_file(), f"missing series test {stf.name}")
        # 3 hardcoded series list files each still contain core/0009 entry (sync points).
        for stf in SERIES_TEST_FILES:
            self.assertIn("core/0009-defer-printf.patch", read_text(stf))
        self.assertTrue(read_text(CORE_0008).strip())
        self.assertTrue(read_text(CORE_0009).strip())

        # Ensure no user-specific absolute paths embedded in this test source.
        self_src = read_text(Path(__file__).resolve())
        bad_home = "/" + "home/"
        bad_users = "/" + "Users/"
        self.assertNotIn(bad_home, self_src)
        self.assertNotIn(bad_users, self_src)
        self.assertNotIn("/tmp/" + "T-M1", self_src)

    def test_analysis_document_mentions_key_conclusions(self) -> None:
        self.assertTrue(ANALYSIS_MD.is_file(), "analysis document must exist")
        text = read_text(ANALYSIS_MD)
        for needle in (
            "trust_cache_runtime_init",
            "load_static_trust_cache",
            "image4 interface not available",
            "amfi interface not available",
            "amfi interface is stale",
            "d4514f0bc1d3f944c22d92e68b646ac3fb40d452",
            "SECURITY_READ_ONLY_LATE",
            "__DATA_CONST",
            "arm_vm_prot_finalize",
            "arm_vm_init.c:1750",
            "machine_lockdown",
            "IMG4_RUNTIME_DEFAULT",
            "i4if_v7.runtime_default",
            "IMG4_INTERFACE_VERSION",
            "TRUST_CACHE_INTERFACE_VERSION",
            "3u",
            "20u",
            "STARTUP(CODESIGNING, STARTUP_RANK_SECOND",
            "core/0010-builtin-trust-runtime-interfaces.patch",
            "core/0011",
            "libkern/amfi/raphael_trust_runtime.c",
            "libkern/conf/files",
            "tests/test_xnu_tree.py",
            "tests/test_kernel_boot_glue.py",
            "tests/test_storage_glue.py",
            "REAL_QUERY",
            "REAL_LOAD",
            "SAFE_FAIL_UNSUPPORTED",
            "FAKE_SUCCESS",
            "kTCReturnUnsupported",
            "kTCReturnNotFound",
            "register_stage < trust_cache_runtime_init_stage < machine_lockdown_ro_stage",
            "IOKitInitializeTime",
            "55s",
        ):
            self.assertIn(needle, text, f"missing key conclusion in report: {needle!r}")

    # ---- mutation negative checks (child runs ONLY test_mutation_target_only) ----
    def _run_child_mutation(self, mode: str, expected_marker: str) -> None:
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "PYTHONPATH": str(REPO_ROOT),
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "PRE12_MUTATION_MODE": mode,
            "PRE12_MUTATION_DEPTH": "1",
        }
        cmd = [
            sys.executable,
            "-m",
            "unittest",
            "tests.test_img4_amfi_trustcache_model."
            "Img4AmfiTrustCacheModelTests.test_mutation_target_only",
            "-v",
        ]
        proc = subprocess.run(
            cmd,
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        combined = proc.stdout + proc.stderr
        self.assertNotEqual(proc.returncode, 0, f"mutation {mode} unexpectedly passed:\n{combined}")
        self.assertIn("ModelError", combined, combined)
        self.assertIn(expected_marker, combined, combined)

    def test_mutation_1_unregistered_img4if_detected(self) -> None:
        self._run_child_mutation("unregistered_img4", "img4if")

    def test_mutation_2_stale_trustcache_version_1_detected(self) -> None:
        self._run_child_mutation("stale_tc_version", "TrustCache.version")

    def test_mutation_3_fake_success_callback_detected(self) -> None:
        self._run_child_mutation("fake_success_callback", "FAKE_SUCCESS")

    def test_mutation_4_registration_after_data_const_readonly_detected(self) -> None:
        self._run_child_mutation("late_registration_after_data_const", "registration timing invariant")

    def test_mutation_target_only(self) -> None:
        mode = os.environ.get("PRE12_MUTATION_MODE")
        if not mode:
            # Normal full-suite discovery: helper target is a no-op pass; mutation
            # coverage is enforced by the 4 parent tests above via subprocess.
            return
        if os.environ.get("PRE12_MUTATION_DEPTH") != "1":
            raise ModelError("recursion guard: mutation child must set PRE12_MUTATION_DEPTH=1")
        if mode == "unregistered_img4":
            plan = replace(RECOMMENDED_PLAN, img4_registered=False)
        elif mode == "stale_tc_version":
            plan = replace(RECOMMENDED_PLAN, tc_version=1)
        elif mode == "fake_success_callback":
            cbs = dict(RECOMMENDED_PLAN.callbacks)
            cbs["TrustCache.query"] = SEM_FAKE_SUCCESS
            plan = replace(RECOMMENDED_PLAN, callbacks=cbs)
        elif mode == "late_registration_after_data_const":
            plan = replace(RECOMMENDED_PLAN, register_stage="pe_lockdown_iokit")
        else:
            raise ModelError(f"unknown mutation mode {mode!r}")
        validate_registration_plan(plan)
        self.fail(f"mutation {mode!r} was NOT rejected by validate_registration_plan")


if __name__ == "__main__":
    unittest.main()
