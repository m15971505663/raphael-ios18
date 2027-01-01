#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Post-pmap_startup bootstrap sequence/gate model (T-M1-PRE-11).

Pure standard-library host model accompanying
docs/post-pmap-startup-bootstrap-analysis.md. Pinned XNU commit
d4514f0bc1d3f944c22d92e68b646ac3fb40d452 (pins/xnu.toml:19).

This file reads ONLY repository files under kernel/patches/ and boot/ via
Path(__file__).resolve().parents[1]. It never accesses network, device nodes,
/tmp, or paths outside the repository. Mutation negative checks spawn a child
python process that runs exactly one helper test method (no recursive test
discovery).
"""
from __future__ import annotations

from dataclasses import dataclass, replace
import os
from pathlib import Path
import subprocess
import sys
import unittest

REPO_ROOT = Path(__file__).resolve().parents[1]
CORE_PATCH_DIR = REPO_ROOT / "kernel" / "patches" / "xnu-11215.81.4" / "core"

CORE_0001 = CORE_PATCH_DIR / "0001-adapt-darwinloader-boot-args-and-call-external-bringup.patch"
CORE_0002 = CORE_PATCH_DIR / "0002-add-built-in-apple-oss-hfs-filesystem.patch"
CORE_0003 = CORE_PATCH_DIR / "0003-bind-read-only-ufs-root-to-hfs-mount.patch"
CORE_0004 = CORE_PATCH_DIR / "0004-start-usb-glue-before-root-mount.patch"
CORE_0006 = CORE_PATCH_DIR / "0006-expose-boot-metadata-from-chosen-for-health-marker.patch"
CORE_0008 = CORE_PATCH_DIR / "0008-defer-kprintf.patch"
ADTLIB_PY = REPO_ROOT / "boot" / "adt" / "adtlib.py"
INTEGRATE_PY = REPO_ROOT / "boot" / "integrate.py"
ANALYSIS_MD = REPO_ROOT / "docs" / "post-pmap-startup-bootstrap-analysis.md"


class ModelError(AssertionError):
    """Raised when the startup model or its RAPHAEL macro configuration is invalid."""


# ---------------------------------------------------------------------------
# STARTUP subsystem numbers (pinned osfmk/kern/startup.h:58-82)
# ---------------------------------------------------------------------------
STARTUP_SUB_NONE = 0
STARTUP_SUB_TUNABLES = 1
STARTUP_SUB_TIMEOUTS = 2
STARTUP_SUB_LOCKS = 3
STARTUP_SUB_KPRINTF = 4
STARTUP_SUB_PMAP_STEAL = 5
STARTUP_SUB_KMEM = 6
STARTUP_SUB_ZALLOC = 7
STARTUP_SUB_KTRACE = 8
STARTUP_SUB_PERCPU = 9
STARTUP_SUB_EVENT = 10
STARTUP_SUB_CODESIGNING = 11
STARTUP_SUB_OSLOG = 12
STARTUP_SUB_MACH_IPC = 13
STARTUP_SUB_THREAD_CALL = 14
STARTUP_SUB_SYSCTL = 15
STARTUP_SUB_EXCLAVES = 16
STARTUP_SUB_EARLY_BOOT = 17
STARTUP_SUB_LOCKDOWN = 0xFFFFFFFF

RANK_FIRST = 0
RANK_SECOND = 1
RANK_THIRD = 2
RANK_FOURTH = 3
RANK_MIDDLE = 0x7FFFFFFF
RANK_LAST = 0xFFFFFFFF

RANK_NAMES = {
    RANK_FIRST: "FIRST",
    RANK_SECOND: "SECOND",
    RANK_THIRD: "THIRD",
    RANK_FOURTH: "FOURTH",
    RANK_MIDDLE: "MIDDLE",
    RANK_LAST: "LAST",
}

# ---------------------------------------------------------------------------
# RAPHAEL compile-time macro model (core/0001 RAPHAEL.h/board_config.h;
# docs/post-arm-vm-init-startup-analysis.md section 0.2).
# ---------------------------------------------------------------------------
RAPHAEL_MACROS: dict[str, bool] = {
    "__arm64__": True,
    "__x86_64__": False,
    "__i386__": False,
    "RAPHAEL": True,
    "NO_MONITOR": True,
    "NO_ECORE": True,
    "ARM_ARCH_TIMER": True,
    "NO_MONITOR_BOARD": True,
    "HAS_GIC_V3": False,
    "HAS_IPI": False,
    "USE_APPLEARMSMP": False,
    "HAS_CLUSTER": False,
    "APPLE_ARM64_ARCH_FAMILY": False,
    "HAS_APPLE_GENERIC_TIMER": False,
    "MONITOR": False,
    "XNU_MONITOR": False,
    "CONFIG_SPTM": False,
    "PMAP_CS_PPL_MONITOR": False,
    "KERNEL_INTEGRITY_KTRR": False,
    "KERNEL_INTEGRITY_CTRR": False,
    "KERNEL_INTEGRITY_WT": False,
    "MACH_ASSERT": False,
    "DEVELOPMENT": False,
    "DEBUG": False,
    "KPERF": True,
    "CONFIG_MACF": True,
    "CONFIG_VNGUARD": False,
    "CONFIG_COALITIONS": True,
    "CONFIG_THREAD_GROUPS": True,
    "CONFIG_SCHED_SFI": True,
    "CONFIG_DTRACE": True,
    "CONFIG_TELEMETRY": True,
    "CONFIG_BTI_TELEMETRY": True,
    "CONFIG_ATM": True,
    "CONFIG_XNUPOST": False,
    "CONFIG_EXCLAVES": False,
    "CONFIG_PROB_GZALLOC": False,
    "CONFIG_DEFERRED_RECLAIM": True,
    "CONFIG_IOTRACE": False,
    "CONFIG_KCOV": False,
    "CONFIG_MBUF_MCACHE": True,
    "CONFIG_PROC_UUID_POLICY": True,
    "CONFIG_AUDIT": True,
    "CONFIG_MEMORYSTATUS": True,
    "CONFIG_FREEZE": True,
    "XNU_HANDLE_MCC": False,
    "SOCKETS": True,
    "IOKIT": True,
    "MACH_BSD": True,
    "MACH_KDP": True,
    "HYPERVISOR": False,
    "ALTERNATE_DEBUGGER": False,
    "PAGE_SLEEP_WITH_INHERITOR": True,
    "IOPOLLED_COREFILE": True,
    "XNU_TARGET_OS_OSX": True,
    "SKYWALK": True,
    "NECP": True,
    "IPSEC": True,
    "MPTCP": True,
    "REMOTE_VIF": True,
    "IF_REDIRECT": True,
    "NLOOP": True,
    "NETHER": True,
    "NGIF": True,
    "PFLOG": False,
    "KCTL_TEST": False,
    "RAPHAEL_HFS": True,
    # Model facts derived from pinned XNU source / this repository (see report):
    # no AMFI/AppleImage4 kext or external module calls *_interface_register(),
    # and boot/adt never injects /chosen/memory-map or TrustCache.
    "AMFI_REGISTERED": False,
    "IMG4IF_REGISTERED": False,
    "ADT_HAS_MEMORY_MAP": False,
    "ADT_HAS_TRUSTCACHE": False,
}


def derive_macros(cfg: dict[str, bool]) -> dict[str, object]:
    """Derive dependent monitor/lockdown/trust-cache facts from base macros."""
    pmap_cs_ppl_monitor = False if cfg["CONFIG_SPTM"] else bool(cfg["XNU_MONITOR"])
    if cfg["CONFIG_SPTM"]:
        code_signing_monitor = "txm"
        code_signing_monitor_enabled = True
    elif pmap_cs_ppl_monitor:
        code_signing_monitor = "ppl"
        code_signing_monitor_enabled = True
    else:
        code_signing_monitor = "xnu"
        code_signing_monitor_enabled = False
    # pe_fiq.c:173-176 compiles an empty body when HAS_GIC_V3 is not defined.
    pe_init_fiq_empty = not cfg["HAS_GIC_V3"]
    # kern_trustcache.c:477-485: #else branch panics unless both interfaces
    # are registered and amfi->TrustCache.version >= 2.
    trust_cache_runtime_panics = not (cfg["AMFI_REGISTERED"] and cfg["IMG4IF_REGISTERED"])
    trust_cache_panic_message = (
        "image4 interface not available"
        if not cfg["IMG4IF_REGISTERED"]
        else ("amfi interface not available" if not cfg["AMFI_REGISTERED"] else None)
    )
    machine_lockdown_ppl = bool(cfg["XNU_MONITOR"])
    machine_lockdown_ktrr_ctrr = bool(
        cfg["KERNEL_INTEGRITY_KTRR"] or cfg["KERNEL_INTEGRITY_CTRR"]
    )
    machine_lockdown_rorgn = bool(
        cfg["KERNEL_INTEGRITY_KTRR"] or cfg["KERNEL_INTEGRITY_CTRR"]
    )
    return {
        "pmap_cs_ppl_monitor": pmap_cs_ppl_monitor,
        "code_signing_monitor": code_signing_monitor,
        "code_signing_monitor_enabled": code_signing_monitor_enabled,
        "pe_init_fiq_empty": pe_init_fiq_empty,
        "trust_cache_runtime_panics": trust_cache_runtime_panics,
        "trust_cache_panic_message": trust_cache_panic_message,
        "machine_lockdown_ppl": machine_lockdown_ppl,
        "machine_lockdown_ktrr_ctrr": machine_lockdown_ktrr_ctrr,
        "machine_lockdown_rorgn": machine_lockdown_rorgn,
        "spllo_unmasks_irq_fiq": True,
        "gic_initialized": not pe_init_fiq_empty,
    }


# Macros that RAPHAEL.h / board_config.h / MakeInc.def must NOT enable.
FORBIDDEN_RAPHAEL_MACROS = (
    "HAS_GIC_V3",
    "USE_APPLEARMSMP",
    "MONITOR",
    "XNU_MONITOR",
    "CONFIG_SPTM",
    "KERNEL_INTEGRITY_KTRR",
    "KERNEL_INTEGRITY_CTRR",
    "KERNEL_INTEGRITY_WT",
    "APPLE_ARM64_ARCH_FAMILY",
    "HAS_CLUSTER",
    "HAS_APPLE_GENERIC_TIMER",
)


def validate_configuration(cfg: dict[str, bool]) -> dict[str, object]:
    derived = derive_macros(cfg)
    if not cfg["RAPHAEL"]:
        raise ModelError("configuration must describe RAPHAEL")
    if not cfg["__arm64__"]:
        raise ModelError("RAPHAEL is arm64 only")
    if not cfg["NO_MONITOR"]:
        raise ModelError("RAPHAEL.h must define NO_MONITOR")
    if not cfg["ARM_ARCH_TIMER"]:
        raise ModelError("RAPHAEL.h must define ARM_ARCH_TIMER")
    if cfg["PMAP_CS_PPL_MONITOR"] != derived["pmap_cs_ppl_monitor"]:
        raise ModelError("PMAP_CS_PPL_MONITOR must be derived, not forced")
    for macro in FORBIDDEN_RAPHAEL_MACROS:
        if cfg.get(macro, False):
            raise ModelError(f"macro {macro} must not be enabled in RAPHAEL")
    if derived["code_signing_monitor"] != "xnu":
        raise ModelError("RAPHAEL CODE_SIGNING_MONITOR_PREFIX must resolve to xnu")
    if not derived["pe_init_fiq_empty"]:
        raise ModelError("pe_init_fiq must be empty without HAS_GIC_V3")
    if not derived["trust_cache_runtime_panics"]:
        raise ModelError(
            "with no AMFI/Image4 interface registration, trust_cache_runtime_init must be modeled as panicking"
        )
    if derived["trust_cache_panic_message"] != "image4 interface not available":
        raise ModelError("first trust cache panic must be the img4if NULL panic")
    if derived["machine_lockdown_ppl"] or derived["machine_lockdown_ktrr_ctrr"]:
        raise ModelError("RAPHAEL machine_lockdown has no PPL/KTRR/CTRR branch")
    return derived


def gate_active(gate: str, cfg: dict[str, bool]) -> bool:
    """Evaluate a simple gate expression against cfg."""
    aliases = {
        "always": "True",
        "not_x86": "not __x86_64__ and not __i386__",
        "x86_only": "__x86_64__ or __i386__",
        "macos_arm64": "XNU_TARGET_OS_OSX and __arm64__",
        "sockets": "SOCKETS",
        "iokit": "IOKIT",
        "macf": "CONFIG_MACF",
        "coalitions": "CONFIG_COALITIONS",
        "thread_groups": "CONFIG_THREAD_GROUPS",
        "sfi": "CONFIG_SCHED_SFI",
        "macos_gated": "XNU_TARGET_OS_OSX",
    }
    expr = aliases.get(gate, gate)
    tokens = set()
    pos = 0
    while pos < len(expr):
        ch = expr[pos]
        if ch.isalpha() or ch == "_":
            end = pos
            while end < len(expr) and (expr[end].isalnum() or expr[end] == "_"):
                end += 1
            tokens.add(expr[pos:end])
            pos = end
        else:
            pos += 1
    env = {name: bool(cfg.get(name, False)) for name in tokens}
    try:
        return bool(eval(expr, {"__builtins__": {}}, env))
    except Exception as exc:  # noqa: BLE001
        raise ModelError(f"bad gate expression {gate!r}: {exc}") from exc


# ---------------------------------------------------------------------------
# STARTUP callback registry model (named callbacks + macro-family counts)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class StartupCallback:
    subsystem: int
    subsystem_name: str
    rank: int
    func: str
    source: str
    gate: str = "always"


def cb(sub: int, name: str, rank: int, func: str, source: str, gate: str = "always") -> StartupCallback:
    return StartupCallback(sub, name, rank, func, source, gate)


STARTUP_CALLBACKS: tuple[StartupCallback, ...] = (
    # STARTUP_SUB_KMEM (6)
    cb(STARTUP_SUB_KMEM, "KMEM", RANK_FIRST, "zone_set_map_sizes", "osfmk/kern/zalloc.c:10459"),
    cb(STARTUP_SUB_KMEM, "KMEM", RANK_FIRST, "vm_compressor_set_size", "osfmk/vm/vm_compressor.c:986"),
    cb(STARTUP_SUB_KMEM, "KMEM", RANK_SECOND, "kmem_range_startup_init", "osfmk/vm/vm_kern_xnu.h:386,393"),
    cb(STARTUP_SUB_KMEM, "KMEM", RANK_THIRD, "kmem_range_init", "osfmk/vm/vm_kern.c:4015"),
    cb(STARTUP_SUB_KMEM, "KMEM", RANK_LAST, "io_map_init", "osfmk/arm/io_map.c:81"),
    # STARTUP_SUB_ZALLOC (7) named entries (zone/kheap/site macro families omitted here)
    cb(STARTUP_SUB_ZALLOC, "ZALLOC", RANK_FIRST, "zone_init", "osfmk/kern/zalloc.c:10570"),
    cb(STARTUP_SUB_ZALLOC, "ZALLOC", RANK_FIRST, "kmem_log_init", "osfmk/vm/vm_kern.c:4028"),
    cb(STARTUP_SUB_ZALLOC, "ZALLOC", RANK_FIRST, "vm_btlog_init", "osfmk/vm/vm_resident.c:9601"),
    cb(STARTUP_SUB_ZALLOC, "ZALLOC", RANK_SECOND, "zleak_init", "osfmk/kern/zalloc.c:3508"),
    cb(STARTUP_SUB_ZALLOC, "ZALLOC", RANK_SECOND, "vm_kernel_boostraped", "osfmk/vm/vm_map.c:1459"),
    cb(STARTUP_SUB_ZALLOC, "ZALLOC", RANK_SECOND, "vm_page_module_init", "osfmk/vm/vm_resident.c:1694"),
    cb(STARTUP_SUB_ZALLOC, "ZALLOC", RANK_THIRD, "kalloc_init", "osfmk/kern/kalloc.c:2005"),
    cb(STARTUP_SUB_ZALLOC, "ZALLOC", RANK_FOURTH, "zone_create_startup", "osfmk/kern/zalloc.h:2536"),
    cb(STARTUP_SUB_ZALLOC, "ZALLOC", RANK_FOURTH, "thread_zone_startup", "osfmk/kern/thread.c:259"),
    cb(STARTUP_SUB_ZALLOC, "ZALLOC", RANK_MIDDLE, "zone_view_startup_init", "osfmk/kern/zalloc.h:2049"),
    cb(STARTUP_SUB_ZALLOC, "ZALLOC", RANK_MIDDLE, "kheap_startup_init", "osfmk/kern/kalloc.h:186"),
    cb(STARTUP_SUB_ZALLOC, "ZALLOC", RANK_MIDDLE, "vm_compressor_slots_init", "osfmk/vm/vm_compressor_pager.c:707"),
    cb(STARTUP_SUB_ZALLOC, "ZALLOC", RANK_MIDDLE, "vm_rtfault_record_init", "osfmk/vm/vm_fault.c:379"),
    cb(STARTUP_SUB_ZALLOC, "ZALLOC", RANK_MIDDLE, "__zone_site_register", "osfmk/kern/zalloc.h:2571"),
    cb(STARTUP_SUB_ZALLOC, "ZALLOC", RANK_LAST, "__smr_domain_init", "osfmk/kern/smr.h:847"),
    cb(STARTUP_SUB_ZALLOC, "ZALLOC", RANK_LAST, "__btlib_init", "osfmk/kern/btlog.c:672"),
    cb(STARTUP_SUB_ZALLOC, "ZALLOC", RANK_LAST, "vm_page_delayed_work_init_ctx", "osfmk/vm/vm_pageout.c:5731"),
    cb(STARTUP_SUB_ZALLOC, "ZALLOC", RANK_LAST, "vm_paging_map_init", "osfmk/vm/vm_pageout.c:9010"),
    cb(STARTUP_SUB_ZALLOC, "ZALLOC", RANK_LAST, "devzerobuf_init", "bsd/dev/mem.c:263"),
    cb(STARTUP_SUB_ZALLOC, "ZALLOC", RANK_LAST, "kauth_cred_init", "bsd/kern/kern_credential.c:3417"),
    cb(STARTUP_SUB_ZALLOC, "ZALLOC", RANK_LAST, "__sk_tag_make", "bsd/skywalk/core/skywalk_common.h:907", "SKYWALK"),
    # STARTUP_SUB_KTRACE (8)
    cb(STARTUP_SUB_KTRACE, "KTRACE", RANK_FIRST, "ktrace_startup", "bsd/kern/kern_ktrace.c:165"),
    # STARTUP_SUB_PERCPU (9)
    cb(STARTUP_SUB_PERCPU, "PERCPU", RANK_SECOND, "scalable_counter_static_init", "osfmk/kern/counter.h:134"),
    cb(STARTUP_SUB_PERCPU, "PERCPU", RANK_LAST, "recount_startup", "osfmk/kern/recount.c:153"),
    # STARTUP_SUB_EVENT (10)
    cb(STARTUP_SUB_EVENT, "EVENT", RANK_FIRST, "event_register_handler", "osfmk/kern/startup.h:831"),
    # STARTUP_SUB_CODESIGNING (11)
    cb(STARTUP_SUB_CODESIGNING, "CODESIGNING", RANK_FIRST, "cs_init", "bsd/kern/kern_cs.c:190"),
    # STARTUP_SUB_OSLOG (12)
    cb(STARTUP_SUB_OSLOG, "OSLOG", RANK_FIRST, "oslog_init", "libkern/os/log.c:312"),
    cb(STARTUP_SUB_OSLOG, "OSLOG", RANK_SECOND, "oslog_init_logmem", "libkern/os/log.c:336"),
    cb(STARTUP_SUB_OSLOG, "OSLOG", RANK_SECOND, "oslog_init_firehose", "bsd/kern/subr_log.c:534"),
    cb(STARTUP_SUB_OSLOG, "OSLOG", RANK_SECOND, "oslog_init_log_queues", "libkern/os/log_queue.c:670"),
    cb(STARTUP_SUB_OSLOG, "OSLOG", RANK_SECOND, "oslog_stream_init", "bsd/kern/subr_log_stream.c:1058"),
    cb(STARTUP_SUB_OSLOG, "OSLOG", RANK_SECOND, "oslog_init_msgbuf", "bsd/kern/subr_log.c:845", "CONFIG_XNUPOST"),
    # STARTUP_SUB_MACH_IPC (13)
    cb(STARTUP_SUB_MACH_IPC, "MACH_IPC", RANK_FIRST, "bank_init", "osfmk/bank/bank.c:214"),
    cb(STARTUP_SUB_MACH_IPC, "MACH_IPC", RANK_FIRST, "ipc_voucher_init", "osfmk/ipc/ipc_voucher.c:188"),
    cb(STARTUP_SUB_MACH_IPC, "MACH_IPC", RANK_FIRST, "user_data_attr_manager_init", "osfmk/ipc/ipc_voucher.c:2735"),
    cb(STARTUP_SUB_MACH_IPC, "MACH_IPC", RANK_FIRST, "waitq_bootstrap", "osfmk/kern/waitq.c:670"),
    cb(STARTUP_SUB_MACH_IPC, "MACH_IPC", RANK_FIRST, "mig_init", "osfmk/kern/ipc_kobject.c:296"),
    cb(STARTUP_SUB_MACH_IPC, "MACH_IPC", RANK_FIRST, "ipc_kobject_register_startup", "osfmk/kern/ipc_kobject.h:224"),
    cb(STARTUP_SUB_MACH_IPC, "MACH_IPC", RANK_FIRST, "ipc_pthread_priority_init", "osfmk/voucher/ipc_pthread_priority.c:122"),
    cb(STARTUP_SUB_MACH_IPC, "MACH_IPC", RANK_LAST, "ipc_importance_init", "osfmk/ipc/ipc_importance.c:3813"),
    cb(STARTUP_SUB_MACH_IPC, "MACH_IPC", RANK_LAST, "ipc_init", "osfmk/ipc/ipc_init.c:204"),
    # STARTUP_SUB_THREAD_CALL (14)
    cb(STARTUP_SUB_THREAD_CALL, "THREAD_CALL", RANK_FIRST, "thread_call_initialize", "osfmk/kern/thread_call.c:551"),
    cb(STARTUP_SUB_THREAD_CALL, "THREAD_CALL", RANK_MIDDLE, "ipc_importance_thread_call_init", "osfmk/ipc/ipc_importance.c:3835"),
    cb(STARTUP_SUB_THREAD_CALL, "THREAD_CALL", RANK_MIDDLE, "work_interval_subsystem_init", "osfmk/kern/work_interval.c:533"),
    cb(STARTUP_SUB_THREAD_CALL, "THREAD_CALL", RANK_MIDDLE, "vm_analytics_init", "osfmk/vm/analytics.c:278"),
    cb(STARTUP_SUB_THREAD_CALL, "THREAD_CALL", RANK_MIDDLE, "unp_gc_setup", "bsd/kern/uipc_usrreq.c:228", "SOCKETS"),
    cb(STARTUP_SUB_THREAD_CALL, "THREAD_CALL", RANK_MIDDLE, "mcc_logging_init", "osfmk/kern/ecc_logging.c:213", "XNU_HANDLE_MCC"),
    cb(STARTUP_SUB_THREAD_CALL, "THREAD_CALL", RANK_LAST, "__smr_cpu_init_thread", "osfmk/kern/smr.c:2048"),
    # STARTUP_SUB_SYSCTL (15) named entries (SYSCTL OID macro family omitted here)
    cb(STARTUP_SUB_SYSCTL, "SYSCTL", RANK_MIDDLE, "entropy_analysis_sysctl_startup", "bsd/crypto/entropy/entropy_sysctl.c:144"),
    cb(STARTUP_SUB_SYSCTL, "SYSCTL", RANK_MIDDLE, "sysctl_load_brand_string", "bsd/dev/arm64/sysctl.c:253"),
    cb(STARTUP_SUB_SYSCTL, "SYSCTL", RANK_MIDDLE, "hvg_sysctl_init", "bsd/kern/hvg_sysctl.c:212"),
    cb(STARTUP_SUB_SYSCTL, "SYSCTL", RANK_MIDDLE, "sysctl_load_devicetree_entries", "bsd/kern/kern_mib.c:736"),
    cb(STARTUP_SUB_SYSCTL, "SYSCTL", RANK_MIDDLE, "sysctl_mib_startup", "bsd/kern/kern_mib.c:1497"),
    cb(STARTUP_SUB_SYSCTL, "SYSCTL", RANK_MIDDLE, "atboot_stackshot_entitlement", "bsd/kern/stackshot.c:417"),
    cb(STARTUP_SUB_SYSCTL, "SYSCTL", RANK_MIDDLE, "sysctl_register_oid_early", "bsd/sys/sysctl.h:417,427,443"),
    # STARTUP_SUB_EXCLAVES (16)
    cb(STARTUP_SUB_EXCLAVES, "EXCLAVES", RANK_FIRST, "exclaves_check_sk", "osfmk/kern/exclaves_boot.c:153", "CONFIG_EXCLAVES"),
    # STARTUP_SUB_EARLY_BOOT (17)
    cb(STARTUP_SUB_EARLY_BOOT, "EARLY_BOOT", RANK_FIRST, "procinit", "bsd/kern/kern_proc.c:280"),
    cb(STARTUP_SUB_EARLY_BOOT, "EARLY_BOOT", RANK_FIRST, "ulock_initialize", "bsd/kern/sys_ulock.c:279"),
    cb(STARTUP_SUB_EARLY_BOOT, "EARLY_BOOT", RANK_FIRST, "cleanup_csegbufsz_experiment", "osfmk/vm/vm_compressor.c:808", "macos_arm64"),
    cb(STARTUP_SUB_EARLY_BOOT, "EARLY_BOOT", RANK_FIRST, "socd_client_set_primary_kernelcache_uuid", "osfmk/kern/socd_client.c:97"),
    cb(STARTUP_SUB_EARLY_BOOT, "EARLY_BOOT", RANK_MIDDLE, "set_awl_scratch_exists_flag_and_subscribe_for_pm", "osfmk/kern/debug.c:2331"),
    cb(STARTUP_SUB_EARLY_BOOT, "EARLY_BOOT", RANK_MIDDLE, "pgz_init", "osfmk/kern/zalloc.c:5652", "CONFIG_PROB_GZALLOC"),
    cb(STARTUP_SUB_EARLY_BOOT, "EARLY_BOOT", RANK_MIDDLE, "telemetry_init(core_analytics)", "osfmk/kern/core_analytics.c:127", "CONFIG_TELEMETRY"),
    cb(STARTUP_SUB_EARLY_BOOT, "EARLY_BOOT", RANK_MIDDLE, "exe_boothash_salt_generate", "bsd/kern/kern_exec.c:6148"),
    cb(STARTUP_SUB_EARLY_BOOT, "EARLY_BOOT", RANK_MIDDLE, "IOResolveCoreFilePath", "iokit/bsddev/IOKitBSDInit.cpp:1226", "IOPOLLED_COREFILE"),
    cb(STARTUP_SUB_EARLY_BOOT, "EARLY_BOOT", RANK_MIDDLE, "kmem_crypto_init", "osfmk/vm/vm_kern.c:2791"),
    cb(STARTUP_SUB_EARLY_BOOT, "EARLY_BOOT", RANK_MIDDLE, "vm_deferred_reclamation_init", "osfmk/vm/vm_reclaim.c:1503", "CONFIG_DEFERRED_RECLAIM"),
    cb(STARTUP_SUB_EARLY_BOOT, "EARLY_BOOT", RANK_MIDDLE, "vm_pageout_create_gc_thread", "osfmk/vm/vm_pageout.c:5131"),
    cb(STARTUP_SUB_EARLY_BOOT, "EARLY_BOOT", RANK_MIDDLE, "iotrace_init", "osfmk/kern/iotrace.c:85", "CONFIG_IOTRACE"),
    cb(STARTUP_SUB_EARLY_BOOT, "EARLY_BOOT", RANK_MIDDLE, "initialize_exclaves_ranges", "osfmk/kern/exclaves.c:2575", "CONFIG_EXCLAVES"),
    cb(STARTUP_SUB_EARLY_BOOT, "EARLY_BOOT", RANK_MIDDLE, "initialize_exclaves_upcall_range", "osfmk/kern/exclaves_upcalls.c:593", "CONFIG_EXCLAVES"),
    cb(STARTUP_SUB_EARLY_BOOT, "EARLY_BOOT", RANK_LAST, "kcov_init", "san/coverage/kcov.c:101", "CONFIG_KCOV"),
    cb(STARTUP_SUB_EARLY_BOOT, "EARLY_BOOT", RANK_LAST, "lockdown_mode_init", "bsd/kern/lockdown_mode.c:83", "not_x86"),
    cb(STARTUP_SUB_EARLY_BOOT, "EARLY_BOOT", RANK_LAST, "lockdown_mode_init_async", "bsd/kern/lockdown_mode.c:81", "x86_only"),
)


def active_callbacks(cfg: dict[str, bool]) -> list[StartupCallback]:
    return [c for c in STARTUP_CALLBACKS if gate_active(c.gate, cfg)]


def callbacks_by_subsystem(cfg: dict[str, bool]) -> dict[int, list[StartupCallback]]:
    out: dict[int, list[StartupCallback]] = {}
    for c in active_callbacks(cfg):
        out.setdefault(c.subsystem, []).append(c)
    return out


# Counts observed in the built RAPHAEL kernel.macho __BOOTDATA,__init_entry_set
# table (CI artifact cross-check; totals include macro-generated families).
EXPECTED_TABLE_COUNTS = {
    STARTUP_SUB_KMEM: 17,
    STARTUP_SUB_ZALLOC: 129,
    STARTUP_SUB_KTRACE: 1,
    STARTUP_SUB_PERCPU: 56,
    STARTUP_SUB_EVENT: 1,
    STARTUP_SUB_CODESIGNING: 1,
    STARTUP_SUB_OSLOG: 5,
    STARTUP_SUB_MACH_IPC: 42,
    STARTUP_SUB_THREAD_CALL: 6,
    STARTUP_SUB_SYSCTL: 1735,
    STARTUP_SUB_EXCLAVES: 0,
    STARTUP_SUB_EARLY_BOOT: 12,
    STARTUP_SUB_LOCKDOWN: 0,
}


# ---------------------------------------------------------------------------
# Stage ordering model (kernel_bootstrap -> kernel_bootstrap_thread -> bsd_init)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Stage:
    stage_id: str
    source: str
    gate: str = "always"


def st(stage_id: str, source: str, gate: str = "always") -> Stage:
    return Stage(stage_id, source, gate)


KERNEL_BOOTSTRAP_STAGES: tuple[Stage, ...] = (
    st("vm_mem_bootstrap", "osfmk/vm/vm_init.c:103"),
    st("upto_KMEM", "osfmk/vm/vm_init.c:134"),
    st("upto_ZALLOC", "osfmk/vm/vm_init.c:139"),
    st("upto_OSLOG", "osfmk/kern/startup.c:453"),
    st("console_init", "osfmk/kern/startup.c:486"),
    st("stackshot_init", "osfmk/kern/startup.c:489"),
    st("sched_init", "osfmk/kern/startup.c:492"),
    st("mac_policy_init", "osfmk/kern/startup.c:496", "macf"),
    st("upto_MACH_IPC", "osfmk/kern/startup.c:499"),
    st("PMAP_ACTIVATE_KERNEL", "osfmk/kern/startup.c:506"),
    st("mapping_free_prime", "osfmk/kern/startup.c:509"),
    st("machine_init", "osfmk/kern/startup.c:512"),
    st("thread_machine_init_template", "osfmk/kern/startup.c:515"),
    st("clock_init", "osfmk/kern/startup.c:518"),
    st("thread_group_init", "osfmk/kern/startup.c:525", "thread_groups"),
    st("coalitions_init", "osfmk/kern/startup.c:530", "coalitions"),
    st("code_signing_init", "osfmk/kern/startup.c:534"),
    st("code_signing_configuration", "osfmk/kern/startup.c:535"),
    st("task_init", "osfmk/kern/startup.c:543"),
    st("thread_init", "osfmk/kern/startup.c:546"),
    st("restartable_init", "osfmk/kern/startup.c:549"),
    st("workq_init", "osfmk/kern/startup.c:552"),
    st("turnstiles_init", "osfmk/kern/startup.c:555"),
    st("page_worker_init", "osfmk/kern/startup.c:559", "PAGE_SLEEP_WITH_INHERITOR"),
    st("mach_init_activity_id", "osfmk/kern/startup.c:563"),
    st("host_statistics_init", "osfmk/kern/startup.c:566"),
    st("exception_init", "osfmk/kern/startup.c:570"),
    st("sfi_init", "osfmk/kern/startup.c:574", "sfi"),
    st("kernel_thread_create", "osfmk/kern/startup.c:582"),
    st("load_context", "osfmk/kern/startup.c:596"),
)

KERNEL_BOOTSTRAP_THREAD_STAGES: tuple[Stage, ...] = (
    st("kbt_idle_thread_create", "osfmk/kern/startup.c:623"),
    st("kbt_sched_startup", "osfmk/kern/startup.c:632"),
    st("kbt_thread_daemon_init", "osfmk/kern/startup.c:638"),
    st("kbt_upto_THREAD_CALL", "osfmk/kern/startup.c:643"),
    st("kbt_suspend_cluster_powerdown", "osfmk/kern/startup.c:650"),
    st("kbt_thread_bind", "osfmk/kern/startup.c:651"),
    st("kbt_mapping_adjust", "osfmk/kern/startup.c:657"),
    st("kbt_clock_service_create", "osfmk/kern/startup.c:663"),
    st("kbt_device_service_create", "osfmk/kern/startup.c:668"),
    st("kbt_phys_carveout_init", "osfmk/kern/startup.c:670"),
    st("kbt_kdp_init", "osfmk/kern/startup.c:674", "MACH_KDP"),
    st("kbt_alternate_debugger_init", "osfmk/kern/startup.c:678", "ALTERNATE_DEBUGGER"),
    st("kbt_hv_support_init", "osfmk/kern/startup.c:683", "HYPERVISOR"),
    st("kbt_bootprofile_init", "osfmk/kern/startup.c:688", "CONFIG_TELEMETRY"),
    st("kbt_upto_SYSCTL", "osfmk/kern/startup.c:691"),
    st("kbt_addrperm", "osfmk/kern/startup.c:700"),
    st("kbt_PE_init_iokit", "osfmk/kern/startup.c:708", "iokit"),
    st("kbt_assert_ints_disabled", "osfmk/kern/startup.c:711"),
    st("kbt_upto_EARLY_BOOT", "osfmk/kern/startup.c:717"),
    st("kbt_spllo", "osfmk/kern/startup.c:723"),
    st("kbt_initialize_screen", "osfmk/kern/startup.c:728"),
    st("kbt_vm_commpage_init", "osfmk/kern/startup.c:733"),
    st("kbt_vm_commpage_text_init", "osfmk/kern/startup.c:734"),
    st("kbt_mac_policy_initmach", "osfmk/kern/startup.c:738", "macf"),
    st("kbt_vnguard_policy_init", "osfmk/kern/startup.c:741", "CONFIG_VNGUARD"),
    st("kbt_dtrace_early_init", "osfmk/kern/startup.c:747", "CONFIG_DTRACE"),
    st("kbt_sdt_early_init", "osfmk/kern/startup.c:748", "CONFIG_DTRACE"),
    st("kbt_trust_cache_runtime_init", "osfmk/kern/startup.c:769"),
    st("kbt_load_static_trust_cache", "osfmk/kern/startup.c:772"),
    st("kbt_upto_LOCKDOWN", "osfmk/kern/startup.c:774"),
    st("kbt_OSKextRemoveKextBootstrap", "osfmk/kern/startup.c:783"),
    st("kbt_mbuf_tag_init", "osfmk/kern/startup.c:789", "sockets"),
    st("kbt_machine_lockdown", "osfmk/kern/startup.c:794"),
    st("kbt_PE_lockdown_iokit", "osfmk/kern/startup.c:807", "iokit"),
    st("kbt_vm_set_restrictions", "osfmk/kern/startup.c:813"),
    st("kbt_kperf_init_early", "osfmk/kern/startup.c:817", "KPERF"),
    st("kbt_bsd_init", "osfmk/kern/startup.c:824", "MACH_BSD"),
)

BSD_INIT_STAGES: tuple[Stage, ...] = (
    st("bsd_throttle_init", "bsd/kern/bsd_init.c:506"),
    st("bsd_kauth_init", "bsd/kern/bsd_init.c:517"),
    st("bsd_kernproc_setup", "bsd/kern/bsd_init.c:520"),
    st("bsd_mac_policy_initbsd", "bsd/kern/bsd_init.c:578", "macf"),
    st("bsd_session_pgrp", "bsd/kern/bsd_init.c:597"),
    st("bsd_kmem_suballoc", "bsd/kern/bsd_init.c:673"),
    st("bsd_bufferinit", "bsd/kern/bsd_init.c:689"),
    st("bsd_IOKitInitializeTime", "bsd/kern/bsd_init.c:695"),
    st("bsd_vfsinit", "bsd/kern/bsd_init.c:699"),
    st("bsd_raphael_hfs_register", "core/0002 patch + bsd/kern/bsd_init.c:702", "RAPHAEL_HFS"),
    st("bsd_proc_uuid_policy_init", "bsd/kern/bsd_init.c:704", "CONFIG_PROC_UUID_POLICY"),
    st("bsd_mcache_init", "bsd/kern/bsd_init.c:710", "CONFIG_MBUF_MCACHE"),
    st("bsd_mbinit", "bsd/kern/bsd_init.c:715", "sockets"),
    st("bsd_restricted_in_port_init", "bsd/kern/bsd_init.c:716", "sockets"),
    st("bsd_audit_init", "bsd/kern/bsd_init.c:725", "CONFIG_AUDIT"),
    st("bsd_knote_init", "bsd/kern/bsd_init.c:730"),
    st("bsd_eventhandler_init", "bsd/kern/bsd_init.c:734"),
    st("bsd_aio_init", "bsd/kern/bsd_init.c:738"),
    st("bsd_pthread_init", "bsd/kern/bsd_init.c:740"),
    st("bsd_pshm_cache_init", "bsd/kern/bsd_init.c:743"),
    st("bsd_psem_cache_init", "bsd/kern/bsd_init.c:745"),
    st("bsd_nwk_wq_init", "bsd/kern/bsd_init.c:753", "XNU_TARGET_OS_OSX"),
    st("bsd_dlil_init", "bsd/kern/bsd_init.c:755", "XNU_TARGET_OS_OSX"),
    st("bsd_socketinit", "bsd/kern/bsd_init.c:759", "sockets"),
    st("bsd_domaininit", "bsd/kern/bsd_init.c:761", "sockets"),
    st("bsd_iptap_init", "bsd/kern/bsd_init.c:762", "sockets"),
    st("bsd_skywalk_init", "bsd/kern/bsd_init.c:769", "SKYWALK"),
    st("bsd_necp_init", "bsd/kern/bsd_init.c:774", "NECP"),
    st("bsd_netagent_init", "bsd/kern/bsd_init.c:776", "XNU_TARGET_OS_OSX"),
    st("bsd_memorystatus_freeze_init", "bsd/kern/bsd_init.c:785", "CONFIG_FREEZE"),
    st("bsd_memorystatus_init", "bsd/kern/bsd_init.c:791", "CONFIG_MEMORYSTATUS"),
    st("bsd_sysctl_mib_init", "bsd/kern/bsd_init.c:800"),
    st("bsd_bsd_autoconf", "bsd/kern/bsd_init.c:803"),
    st("bsd_dtrace_postinit", "bsd/kern/bsd_init.c:806", "CONFIG_DTRACE"),
    st("bsd_loopattach", "bsd/kern/bsd_init.c:817", "NLOOP"),
    st("bsd_gif_init", "bsd/kern/bsd_init.c:821", "NGIF"),
    st("bsd_pfloginit", "bsd/kern/bsd_init.c:826", "PFLOG"),
    st("bsd_ether_family_init", "bsd/kern/bsd_init.c:832", "NETHER"),
    st("bsd_utun_register_control", "bsd/kern/bsd_init.c:847", "XNU_TARGET_OS_OSX"),
    st("bsd_ipsec_init", "bsd/kern/bsd_init.c:849", "IPSEC"),
    st("bsd_netsrc_init", "bsd/kern/bsd_init.c:851", "XNU_TARGET_OS_OSX"),
    st("bsd_nstat_init", "bsd/kern/bsd_init.c:852", "XNU_TARGET_OS_OSX"),
    st("bsd_mptcp_control_register", "bsd/kern/bsd_init.c:854", "MPTCP"),
    st("bsd_rvi_init", "bsd/kern/bsd_init.c:858", "REMOTE_VIF"),
    st("bsd_if_redirect_init", "bsd/kern/bsd_init.c:862", "IF_REDIRECT"),
    st("bsd_kctl_test_init", "bsd/kern/bsd_init.c:866", "KCTL_TEST"),
    st("bsd_net_init_run", "bsd/kern/bsd_init.c:874"),
    st("bsd_raphael_kernel_usb_start", "core/0004 patch after bsd/kern/bsd_init.c:874", "RAPHAEL"),
    st("bsd_inittodr", "bsd/kern/bsd_init.c:878"),
)

ALL_STAGES: tuple[Stage, ...] = (
    KERNEL_BOOTSTRAP_STAGES + KERNEL_BOOTSTRAP_THREAD_STAGES + BSD_INIT_STAGES
)


def stage_index(cfg: dict[str, bool]) -> dict[str, int]:
    """Return 0-based position among active stages (model execution order)."""
    idx: dict[str, int] = {}
    n = 0
    for stage in ALL_STAGES:
        if gate_active(stage.gate, cfg):
            idx[stage.stage_id] = n
            n += 1
    return idx


# ---------------------------------------------------------------------------
# 16 recommended observation anchors (report table code 1..16)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Anchor:
    code: int
    stage_id: str
    source: str
    line: int
    context: str
    pre_screen_risk: bool


ANCHORS: tuple[Anchor, ...] = (
    Anchor(1, "upto_OSLOG", "osfmk/kern/startup.c", 453,
           "kernel_startup_initialize_upto(STARTUP_SUB_OSLOG); 之后", True),
    Anchor(2, "upto_MACH_IPC", "osfmk/kern/startup.c", 499,
           "kernel_startup_initialize_upto(STARTUP_SUB_MACH_IPC); 之后", True),
    Anchor(3, "code_signing_configuration", "osfmk/kern/startup.c", 535,
           "code_signing_configuration(NULL, &cs_config); 之后", True),
    Anchor(4, "load_context", "osfmk/kern/startup.c", 596,
           "thread_deallocate(thread); 之后、load_context(thread); 之前", True),
    Anchor(5, "kbt_thread_daemon_init", "osfmk/kern/startup.c", 638,
           "thread_daemon_init(); 之后、STARTUP_SUB_THREAD_CALL 之前", True),
    Anchor(6, "kbt_upto_THREAD_CALL", "osfmk/kern/startup.c", 643,
           "kernel_startup_initialize_upto(STARTUP_SUB_THREAD_CALL); 之后", True),
    Anchor(7, "kbt_upto_SYSCTL", "osfmk/kern/startup.c", 691,
           "kernel_startup_initialize_upto(STARTUP_SUB_SYSCTL); 之后", True),
    Anchor(8, "kbt_PE_init_iokit", "osfmk/kern/startup.c", 708,
           "PE_init_iokit(); 之后", True),
    Anchor(9, "kbt_upto_EARLY_BOOT", "osfmk/kern/startup.c", 717,
           "kernel_startup_initialize_upto(STARTUP_SUB_EARLY_BOOT); 之后", True),
    Anchor(10, "kbt_spllo", "osfmk/kern/startup.c", 723,
            "(void) spllo(); 之后、initialize_screen() 之前", True),
    Anchor(11, "kbt_vm_commpage_text_init", "osfmk/kern/startup.c", 734,
            "initialize_screen(NULL, kPEAcquireScreen); 与 vm_commpage_text_init(); 之后", False),
    Anchor(12, "kbt_trust_cache_runtime_init", "osfmk/kern/startup.c", 766,
            "kernel_bootstrap_log(\"trust_cache_init\"); 之后、trust_cache_runtime_init(); 之前", False),
    Anchor(13, "kbt_load_static_trust_cache", "osfmk/kern/startup.c", 772,
            "load_static_trust_cache(); 之后、STARTUP_SUB_LOCKDOWN 之前", False),
    Anchor(14, "kbt_PE_lockdown_iokit", "osfmk/kern/startup.c", 807,
            "PE_lockdown_iokit(); 之后、bsd_init(); 之前", False),
    Anchor(15, "bsd_bsd_autoconf", "bsd/kern/bsd_init.c", 803,
            "bsd_autoconf(); 之后、dtrace/loopattach/ether_family_init 之前", False),
    Anchor(16, "bsd_net_init_run", "bsd/kern/bsd_init.c", 874,
            "net_init_run(); 之后、core/0004 插入的 raphael_kernel_usb_start() 之前", False),
)

SCREEN_CLEAR_STAGE = "kbt_initialize_screen"
FIRST_POST_SCREEN_ANCHOR_CODE = 11


def validate_anchors(
    anchors: tuple[Anchor, ...] | list[Anchor], cfg: dict[str, bool]
) -> None:
    if len(anchors) != 16:
        raise ModelError(f"expected 16 anchors, got {len(anchors)}")
    codes = [a.code for a in anchors]
    if codes != list(range(1, 17)):
        raise ModelError(f"anchor codes must be 1..16 in order, got {codes}")
    # unique (file, line) contexts => non-overlapping anchors
    seen_pos: set[tuple[str, int]] = set()
    for a in anchors:
        if (a.source, a.line) in seen_pos:
            raise ModelError(f"overlapping anchor source position {a.source}:{a.line}")
        seen_pos.add((a.source, a.line))
    idxs = stage_index(cfg)
    if SCREEN_CLEAR_STAGE not in idxs:
        raise ModelError("initialize_screen stage is inactive; screen grouping is invalid")
    screen_idx = idxs[SCREEN_CLEAR_STAGE]
    prev = -1
    seen_stages: set[str] = set()
    for a in anchors:
        if a.stage_id not in idxs:
            raise ModelError(f"anchor {a.code} references inactive stage {a.stage_id}")
        if a.stage_id in seen_stages:
            raise ModelError(f"duplicate stage anchor {a.stage_id}")
        seen_stages.add(a.stage_id)
        cur = idxs[a.stage_id]
        if cur <= prev:
            raise ModelError(f"anchor {a.code} ({a.stage_id}) is not strictly increasing")
        prev = cur
        expected_pre = cur < screen_idx or (
            cur == screen_idx and a.stage_id != "kbt_initialize_screen"
        )
        # initialize_screen itself is not an anchor; pre-screen iff before it.
        expected_pre = cur < screen_idx
        if a.pre_screen_risk != expected_pre:
            raise ModelError(
                f"anchor {a.code} pre_screen_risk={a.pre_screen_risk} conflicts with stage order"
            )
    # per-file line numbers must increase in execution order
    per_file: dict[str, list[int]] = {}
    for a in anchors:
        per_file.setdefault(a.source, []).append(a.line)
    for source, lines in per_file.items():
        if any(b <= a for a, b in zip(lines, lines[1:])):
            raise ModelError(f"anchor line order not strictly increasing in {source}: {lines}")
    pre_codes = [a.code for a in anchors if a.pre_screen_risk]
    post_codes = [a.code for a in anchors if not a.pre_screen_risk]
    if pre_codes != list(range(1, FIRST_POST_SCREEN_ANCHOR_CODE)):
        raise ModelError(f"pre-screen anchors must be 1..10, got {pre_codes}")
    if post_codes != list(range(FIRST_POST_SCREEN_ANCHOR_CODE, 17)):
        raise ModelError(f"post-screen anchors must be 11..16, got {post_codes}")


def validate_startup_model(cfg: dict[str, bool]) -> None:
    derived = validate_configuration(cfg)
    by_sub = callbacks_by_subsystem(cfg)
    # exact-count subsystems whose named registrations are modeled explicitly
    counts = {sub: len(by_sub.get(sub, [])) for sub in EXPECTED_TABLE_COUNTS}
    # KMEM: 4 explicit + 13 KMEM_RANGE_REGISTER_* expansions = 17
    if counts[STARTUP_SUB_KMEM] != 5:
        raise ModelError("named KMEM callback model drifted")
    if len(by_sub.get(STARTUP_SUB_KMEM, [])) + 12 != EXPECTED_TABLE_COUNTS[STARTUP_SUB_KMEM]:
        raise ModelError("KMEM family count must reconcile to 17")
    # PERCPU 1 explicit + 55 scalable counter expansions = 56
    if counts[STARTUP_SUB_PERCPU] != 2:
        raise ModelError("named PERCPU callback model drifted")
    if counts[STARTUP_SUB_PERCPU] + 54 != EXPECTED_TABLE_COUNTS[STARTUP_SUB_PERCPU]:
        raise ModelError("PERCPU family count must reconcile to 56")
    # MACH_IPC 8 explicit + 34 ipc_kobject expansions = 42
    if counts[STARTUP_SUB_MACH_IPC] != 9:
        raise ModelError("named MACH_IPC callback model drifted")
    if counts[STARTUP_SUB_MACH_IPC] + 33 != EXPECTED_TABLE_COUNTS[STARTUP_SUB_MACH_IPC]:
        raise ModelError("MACH_IPC family count must reconcile to 42")
    expected_fixed = {
        STARTUP_SUB_KTRACE: 1,
        STARTUP_SUB_EVENT: 1,
        STARTUP_SUB_CODESIGNING: 1,
        STARTUP_SUB_OSLOG: 5,
        STARTUP_SUB_THREAD_CALL: 6,
        STARTUP_SUB_EXCLAVES: 0,
        STARTUP_SUB_EARLY_BOOT: 12,
        STARTUP_SUB_LOCKDOWN: 0,
    }
    for sub, expected in expected_fixed.items():
        got = counts[sub]
        if got != expected:
            raise ModelError(
                f"subsystem {sub} active callback count {got} != expected {expected}"
            )
    if derived["trust_cache_runtime_panics"] is not True:
        raise ModelError("trust_cache_runtime_init must still be modeled as pre-bsd_init panic")
    # ensure trust cache runtime init precedes OSKext removal / lockdown / bsd_init
    idxs = stage_index(cfg)
    if not (
        idxs["kbt_trust_cache_runtime_init"]
        < idxs["kbt_OSKextRemoveKextBootstrap"]
        < idxs["kbt_machine_lockdown"]
        < idxs["kbt_PE_lockdown_iokit"]
        < idxs["kbt_bsd_init"]
        < idxs["bsd_net_init_run"]
        < idxs["bsd_raphael_kernel_usb_start"]
        < idxs["bsd_inittodr"]
    ):
        raise ModelError("trust/lockdown/bsd_init/USB ordering violated")


# ---------------------------------------------------------------------------
# Repository patch/ADT contract reads (offline, relative to REPO_ROOT)
# ---------------------------------------------------------------------------
def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def patch_line_index(text: str, needle: str) -> int:
    idx = text.find(needle)
    if idx < 0:
        raise ModelError(f"missing expected patch context: {needle!r}")
    return idx


class PostPmapStartupBootstrapModelTests(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = dict(RAPHAEL_MACROS)

    # ---- macro gating model ----
    def test_raphael_macro_configuration_and_derived_facts(self) -> None:
        derived = validate_configuration(self.cfg)
        self.assertTrue(derived["pe_init_fiq_empty"])
        self.assertEqual(derived["code_signing_monitor"], "xnu")
        self.assertFalse(derived["code_signing_monitor_enabled"])
        self.assertTrue(derived["trust_cache_runtime_panics"])
        self.assertEqual(derived["trust_cache_panic_message"], "image4 interface not available")
        self.assertFalse(derived["machine_lockdown_ppl"])
        self.assertFalse(derived["machine_lockdown_ktrr_ctrr"])
        self.assertFalse(self.cfg["HAS_GIC_V3"])
        self.assertFalse(self.cfg["USE_APPLEARMSMP"])
        self.assertEqual(STARTUP_SUB_LOCKDOWN, 0xFFFFFFFF)

    def test_callbacks_only_active_under_matching_macros(self) -> None:
        by_sub = callbacks_by_subsystem(self.cfg)
        names = {c.func for c in active_callbacks(self.cfg)}
        # OSLOG: xnuPost-only msgbuf callback is absent in RELEASE
        self.assertEqual(len(by_sub.get(STARTUP_SUB_OSLOG, [])), 5)
        self.assertNotIn("oslog_init_msgbuf", names)
        cfg_xnupost = dict(self.cfg)
        cfg_xnupost["CONFIG_XNUPOST"] = True
        self.assertIn("oslog_init_msgbuf", {c.func for c in active_callbacks(cfg_xnupost)})
        # THREAD_CALL: XNU_HANDLE_MCC undefined drops mcc_logging_init
        self.assertEqual(len(by_sub.get(STARTUP_SUB_THREAD_CALL, [])), 6)
        self.assertNotIn("mcc_logging_init", names)
        cfg_mcc = dict(self.cfg)
        cfg_mcc["XNU_HANDLE_MCC"] = True
        self.assertIn("mcc_logging_init", {c.func for c in active_callbacks(cfg_mcc)})
        # EARLY_BOOT: 12 active on RAPHAEL; pgz_init requires CONFIG_PROB_GZALLOC,
        # mcc-independent exclaves/iotrace/kcov absent, non-x86 lockdown_mode_init.
        early = {c.func for c in by_sub.get(STARTUP_SUB_EARLY_BOOT, [])}
        self.assertEqual(len(early), 12)
        for absent in (
            "pgz_init",
            "iotrace_init",
            "kcov_init",
            "initialize_exclaves_ranges",
            "initialize_exclaves_upcall_range",
            "lockdown_mode_init_async",
        ):
            self.assertNotIn(absent, early)
        self.assertIn("lockdown_mode_init", early)
        self.assertIn("cleanup_csegbufsz_experiment", early)
        self.assertIn("IOResolveCoreFilePath", early)
        cfg_pgz = dict(self.cfg)
        cfg_pgz["CONFIG_PROB_GZALLOC"] = True
        self.assertIn("pgz_init", {c.func for c in active_callbacks(cfg_pgz)})
        cfg_x86 = dict(self.cfg)
        cfg_x86["__arm64__"] = False
        cfg_x86["__x86_64__"] = True
        self.assertIn(
            "lockdown_mode_init_async", {c.func for c in active_callbacks(cfg_x86)}
        )
        # EXCLAVES / LOCKDOWN have no active entries on RAPHAEL
        self.assertEqual(by_sub.get(STARTUP_SUB_EXCLAVES, []), [])
        self.assertEqual(by_sub.get(STARTUP_SUB_LOCKDOWN, []), [])
        cfg_exclaves = dict(self.cfg)
        cfg_exclaves["CONFIG_EXCLAVES"] = True
        self.assertIn(
            STARTUP_SUB_EXCLAVES,
            {c.subsystem for c in active_callbacks(cfg_exclaves)},
        )

    def test_registry_model_reconciles_to_built_table_counts(self) -> None:
        validate_startup_model(self.cfg)
        by_sub = callbacks_by_subsystem(self.cfg)
        self.assertEqual(len(by_sub.get(STARTUP_SUB_OSLOG, [])), 5)
        self.assertEqual(len(by_sub.get(STARTUP_SUB_CODESIGNING, [])), 1)
        self.assertEqual(len(by_sub.get(STARTUP_SUB_KTRACE, [])), 1)
        self.assertEqual(len(by_sub.get(STARTUP_SUB_EVENT, [])), 1)
        self.assertEqual(len(by_sub.get(STARTUP_SUB_EARLY_BOOT, [])), 12)

    # ---- (a) anchor order / non-overlap ----
    def test_anchor_order_strict_and_non_overlapping(self) -> None:
        validate_anchors(ANCHORS, self.cfg)
        anchors = list(ANCHORS)
        self.assertEqual([a.code for a in anchors], list(range(1, 17)))
        self.assertEqual(len({(a.source, a.line) for a in anchors}), 16)
        # same-file startup.c anchors strictly increasing; bsd_init anchors too
        startup = [a.line for a in anchors if a.source.endswith("startup.c")]
        self.assertEqual(startup, sorted(set(startup)))
        bsd = [a.line for a in anchors if a.source.endswith("bsd_init.c")]
        self.assertEqual(bsd, [803, 874])
        # validate all 16 anchor stage ids are active and follow ALL_STAGES order
        idxs = stage_index(self.cfg)
        positions = [idxs[a.stage_id] for a in anchors]
        self.assertTrue(all(b > a for a, b in zip(positions, positions[1:])))

    # ---- (b) screen-clear risk grouping ----
    def test_screen_clear_risk_grouping_matches_order_facts(self) -> None:
        validate_anchors(ANCHORS, self.cfg)
        idxs = stage_index(self.cfg)
        screen_idx = idxs[SCREEN_CLEAR_STAGE]
        pre = [a.code for a in ANCHORS if a.pre_screen_risk]
        post = [a.code for a in ANCHORS if not a.pre_screen_risk]
        self.assertEqual(pre, list(range(1, 11)))
        self.assertEqual(post, list(range(11, 17)))
        # code 10 is spllo before initialize_screen; code 11 is after it (and
        # after vm_commpage_text_init); every pre anchor stage index < screen.
        self.assertLess(idxs["kbt_spllo"], screen_idx)
        self.assertLess(screen_idx, idxs["kbt_vm_commpage_text_init"])
        self.assertTrue(all(idxs[a.stage_id] < screen_idx for a in ANCHORS if a.pre_screen_risk))
        self.assertTrue(all(idxs[a.stage_id] > screen_idx for a in ANCHORS if not a.pre_screen_risk))
        code_by_id = {a.code: a for a in ANCHORS}
        self.assertEqual(code_by_id[10].stage_id, "kbt_spllo")
        self.assertEqual(code_by_id[11].stage_id, "kbt_vm_commpage_text_init")
        self.assertEqual(code_by_id[16].stage_id, "bsd_net_init_run")

    # ---- (c) main patch / ADT context reads ----
    def test_main_patch_context_and_adt_facts(self) -> None:
        p0001 = read_text(CORE_0001)
        # RAPHAEL.h / board_config / MakeInc.def facts relied on by the model
        self.assertIn("MACHINE_FLAGS_ARM64_RAPHAEL", p0001)
        self.assertIn("-DARM64_BOARD_CONFIG_RAPHAEL", p0001)
        self.assertIn("-fno-ptrauth-calls", p0001)
        self.assertIn("#define NO_MONITOR                       1", p0001)
        self.assertIn("#define ARM_ARCH_TIMER", p0001)
        self.assertNotIn("#define HAS_GIC_V3", p0001)
        self.assertNotIn("#define XNU_MONITOR", p0001)
        self.assertNotIn("#define CONFIG_SPTM", p0001)
        self.assertNotIn("#define KERNEL_INTEGRITY_KTRR", p0001)
        self.assertNotIn("#define KERNEL_INTEGRITY_CTRR", p0001)

        p0004 = read_text(CORE_0004)
        i_net = patch_line_index(p0004, "net_init_run();")
        i_usb_call = patch_line_index(p0004, "raphael_kernel_usb_start();")
        i_stage = patch_line_index(p0004, 'raphael_kernel_usb_stage("stage: bsd_init pre-root-mount")')
        i_todr = patch_line_index(p0004, "inittodr(0);")
        self.assertLess(i_net, i_usb_call)
        self.assertLess(i_usb_call, i_stage)
        self.assertLess(i_stage, i_todr)
        self.assertIn("The hook is therefore placed after net_init_run", p0004)
        self.assertIn('"stage: root mounted"', p0004)

        p0002 = read_text(CORE_0002)
        i_vfs = patch_line_index(p0002, "vfsinit();")
        i_hfs = patch_line_index(p0002, "if (raphael_hfs_register() != 0)")
        i_uuid = patch_line_index(p0002, "calling proc_uuid_policy_init")
        self.assertLess(i_vfs, i_hfs)
        self.assertLess(i_hfs, i_uuid)
        self.assertIn("failed to register built-in HFS+", p0002)

        p0008 = read_text(CORE_0008)
        self.assertIn("startup_phase >= STARTUP_SUB_OSLOG", p0008)
        self.assertIn("EARLY_KLOG_CAP", p0008)
        self.assertIn("early_klog_done", p0008)

        p0006 = read_text(CORE_0006)
        self.assertIn('"raphael-boot-version"', p0006)
        self.assertIn('"raphael-kernel-sha256"', p0006)

        adtlib = read_text(ADTLIB_PY)
        self.assertIn('"raphael-usb-mac"', adtlib)
        self.assertIn('"raphael-usb-peer-mac"', adtlib)
        self.assertNotIn("TrustCache", adtlib)
        self.assertNotIn("AuxKC", adtlib)
        integrate = read_text(INTEGRATE_PY)
        self.assertIn("raphael-boot-version", integrate)
        self.assertIn("raphael-kernel-sha256", integrate)
        self.assertIn("random-seed", integrate)
        self.assertNotIn("TrustCache", integrate)
        self.assertNotIn("AuxKC", integrate)

    def test_analysis_document_mentions_key_conclusions(self) -> None:
        self.assertTrue(ANALYSIS_MD.is_file(), "analysis doc must exist")
        text = read_text(ANALYSIS_MD)
        for needle in (
            "trust_cache_runtime_init",
            "image4 interface not available",
            "machine_lockdown",
            "initialize_screen(NULL, kPEAcquireScreen)",
            "spllo",
            "raphael_kernel_usb_start",
            "startup.c:453",
            "kernel_bootstrap_thread",
            "code 16",
        ):
            self.assertIn(needle, text)

    # ---- (d) mutation negative checks ----
    def _run_child_mutation(self, mode: str) -> subprocess.CompletedProcess[str]:
        env = {
            "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
            "PYTHONPATH": str(REPO_ROOT),
            "LANG": "C.UTF-8",
            "LC_ALL": "C.UTF-8",
            "PRE11_MUTATION_MODE": mode,
        }
        cmd = [
            sys.executable,
            "-m",
            "unittest",
            "tests.test_post_pmap_startup_bootstrap_model."
            "PostPmapStartupBootstrapModelTests.test_mutation_target_only",
            "-v",
        ]
        return subprocess.run(
            cmd,
            cwd=str(REPO_ROOT),
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )

    def test_mutation_1_forbidden_macro_has_gic_v3_enabled(self) -> None:
        proc = self._run_child_mutation("macro_has_gic_v3")
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("HAS_GIC_V3", proc.stdout + proc.stderr)

    def test_mutation_2_swapped_anchor_order_detected(self) -> None:
        proc = self._run_child_mutation("anchor_swap")
        self.assertNotEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("strictly increasing", proc.stdout + proc.stderr)

    def test_mutation_target_only(self) -> None:
        mode = os.environ.get("PRE11_MUTATION_MODE")
        if not mode:
            self.skipTest("single-method mutation target; run by parent mutation tests")
        if mode == "macro_has_gic_v3":
            cfg = dict(RAPHAEL_MACROS)
            cfg["HAS_GIC_V3"] = True
            validate_startup_model(cfg)  # must raise ModelError
        elif mode == "anchor_swap":
            mutated = list(ANCHORS)
            # keep codes 1..16 but swap the stage order of codes 9 and 10
            mutated[8] = replace(ANCHORS[8], stage_id=ANCHORS[9].stage_id)
            mutated[9] = replace(ANCHORS[9], stage_id=ANCHORS[8].stage_id)
            validate_anchors(mutated, RAPHAEL_MACROS)  # must raise
        else:
            self.fail(f"unknown mutation mode {mode!r}")


if __name__ == "__main__":
    unittest.main()
