#!/usr/bin/env python3
# SPDX-License-Identifier: BSD-2-Clause-Patent
"""Host tests for T-M1-81 boot-CPU registration, cpus=1 profile and SGI1 helpers.

Catches: missing ml_set_max_cpus wakeup, wrong ordering or duplicate CPU boot,
matching non-boot CPU nubs or multi-CPU topology, platform expert touching
NVRAM options or skipping ADT cpus nubs, wrong SGI1R bitfield packing, missing
native `cpus` boot-arg registration on debug profile (or leaking into daily),
and missing core/0019 series/license wiring on guard (core/0020 is guard probe).
"""
from __future__ import annotations

import os
import pathlib
import re
import shutil
import subprocess
import tempfile
import tomllib
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
PATCH_DIR = ROOT / "kernel" / "patches" / "xnu-11215.81.4"
SERIES_PATH = PATCH_DIR / "series"
C0015_REL = "core/0019-register-raphael-boot-cpu-and-set-max-cpus.patch"
C0013_REL = "core/0015-builtin-platform-expert-personality.patch"
C0016_REL = "core/0016-add-pe-lockdown-and-expert-start-probes-for-guard.patch"
EXPERT_REL = "iokit/Kernel/RaphaelPlatformExpert.cpp"
CPU_REL = "iokit/Kernel/RaphaelCPU.cpp"


def _extract_new_file(patch_text: str, rel_path: str) -> str:
    lines = patch_text.splitlines()
    inside = False
    body_lines: list[str] = []
    for ln in lines:
        if ln.startswith("diff --git "):
            inside = f"a/{rel_path}" in ln and f"b/{rel_path}" in ln
            continue
        if inside:
            if ln.startswith("+++"):
                continue
            if ln.startswith("+"):
                body_lines.append(ln[1:])
    if not body_lines:
        raise AssertionError(f"new file section not found in patch: {rel_path}")
    return "\n".join(body_lines) + "\n"


def _reconstruct_sources(tmp: pathlib.Path) -> tuple[str, str]:
    c13 = (PATCH_DIR / C0013_REL).read_text(encoding="utf-8")
    expert_old = _extract_new_file(c13, EXPERT_REL)
    exp_path = tmp / EXPERT_REL
    exp_path.parent.mkdir(parents=True, exist_ok=True)
    exp_path.write_text(expert_old, encoding="utf-8")
    cp16 = subprocess.run(
        ["git", "apply", f"--include={EXPERT_REL}", str(PATCH_DIR / C0016_REL)],
        cwd=tmp, capture_output=True, text=True,
    )
    if cp16.returncode != 0:
        raise AssertionError(f"git apply core/0016 cpp failed: {cp16.stderr}")
    cp = subprocess.run(
        [
            "git", "apply",
            f"--include={EXPERT_REL}",
            f"--include={CPU_REL}",
            str(PATCH_DIR / C0015_REL),
        ],
        cwd=tmp, capture_output=True, text=True,
    )
    if cp.returncode != 0:
        raise AssertionError(f"git apply core/0015 cpp failed: {cp.stderr}")
    return (
        exp_path.read_text(encoding="utf-8"),
        (tmp / CPU_REL).read_text(encoding="utf-8"),
    )


MOCK_C_ABI_H = r"""
#pragma once
#include <stdint.h>
#include <stddef.h>
#include <string.h>
#ifdef __cplusplus
extern "C" {
#endif
typedef void *cpu_id_t;
typedef int kern_return_t;
typedef int boolean_t;
typedef void *processor_t;
typedef void (*ipi_handler_t)(void);
typedef void (*perfmon_interrupt_handler_func)(void);

typedef struct ml_topology_cpu {
    unsigned int cpu_id;
    uint32_t phys_id;
    unsigned int cluster_id;
    unsigned int die_id;
    int cluster_type;
    uint32_t l2_access_penalty;
    uint32_t l2_cache_size;
    uint32_t l2_cache_id;
    uint32_t l3_cache_size;
    uint32_t l3_cache_id;
} ml_topology_cpu_t;

typedef struct ml_topology_info {
    unsigned int version;
    unsigned int num_cpus;
    unsigned int max_cpu_id;
    ml_topology_cpu_t *cpus;
    ml_topology_cpu_t *boot_cpu;
} ml_topology_info_t;

struct ml_processor_info {
    cpu_id_t cpu_id;
    uint64_t start_paddr;
    uint32_t supports_nap;
    void *platform_cache_dispatch;
    void *time_base_enable;
    void *processor_idle;
    void *idle_tickle;
    void *idle_timer;
    void *idle_timer_refcon;
    uint64_t powergate_stub_addr;
    uint32_t powergate_stub_length;
    uint32_t powergate_latency;
    void *platform_error_handler;
    uint64_t regmap_paddr;
    uint32_t phys_id;
    uint32_t log_id;
    uint32_t l2_access_penalty;
    uint32_t cluster_id;
    int cluster_type;
    uint32_t l2_cache_id;
    uint32_t l2_cache_size;
    uint32_t l3_cache_id;
    uint32_t l3_cache_size;
};
typedef struct ml_processor_info ml_processor_info_t;

const ml_topology_info_t *ml_get_topology_info(void);
int ml_get_boot_cpu_number(void);
int ml_get_cpu_number(uint32_t phys_id);
int ml_processor_register(ml_processor_info_t *in, processor_t *proc_out, ipi_handler_t *ipi_out, perfmon_interrupt_handler_func *pmi_out);
void ml_cpu_init_completed(void);
void ml_set_max_cpus(unsigned int n);
void ml_cpu_up(void);
void panic(const char *fmt, ...);
int sm8150_gicv3_send_sgi1(uint64_t target_aff);
#ifdef __cplusplus
}
#endif
"""

MOCK_ALL_H = r"""
#pragma once
#include <map>
#include <string>
#include <vector>
#include "MockCAbi.h"

#define APPLE_KEXT_OVERRIDE
#define __unused __attribute__((unused))
#define LIBKERN_CONSUMED
#define kIODTExclusive 1
#define OSDeclareDefaultStructors(cls) public: cls(); virtual ~cls(); static const struct OSMetaClass *metaClass;
#define OSDefineMetaClassAndStructors(cls, supercls) \
    const struct OSMetaClass *cls::metaClass = nullptr; \
    cls::cls() : supercls() {} \
    cls::~cls() {}
#define OSDynamicCast(type, ptr) dynamic_cast<type *>((OSObject *)(ptr))
#define OSSafeReleaseNULL(p) do { (p) = nullptr; } while (0)

typedef uint32_t UInt32;
typedef int32_t SInt32;
typedef uint64_t vm_offset_t;
static const kern_return_t KERN_SUCCESS_VAL = 0;
#define KERN_SUCCESS 0
#define KERN_NOT_SUPPORTED (-4)

extern std::vector<std::string> g_log;

struct OSMetaClass { int dummy; };
class OSObject { public: virtual ~OSObject() {} };

class OSSymbol : public OSObject {
public:
    const char *str;
    explicit OSSymbol(const char *s) : str(s) {}
    static OSSymbol *withCStringNoCopy(const char *s) { return new OSSymbol(s); }
    static OSSymbol *withCString(const char *s) { return new OSSymbol(s); }
};
class OSBoolean : public OSObject {};
extern OSBoolean *kOSBooleanTrue;
extern const OSSymbol *gIOAllCPUInitializedKey;

class OSData : public OSObject {
public:
    uint8_t buf[1024];
    size_t len;
    OSData() : len(0) { for (size_t i = 0; i < sizeof(buf); i++) buf[i] = 0; }
    void set(const void *src, size_t n) { const uint8_t *s = (const uint8_t *)src; for (size_t i = 0; i < n; i++) buf[i] = s[i]; len = n; }
    size_t getLength() const { return len; }
    const void *getBytesNoCopy() const { return buf; }
};
class OSNumber : public OSObject {
public:
    uint32_t v;
    explicit OSNumber(uint32_t val) : v(val) {}
    uint32_t unsigned32BitValue() const { return v; }
};

class IORegistryEntry : public OSObject {
public:
    std::map<std::string, OSObject *> props;
    std::map<std::string, IORegistryEntry *> child_map;
    OSObject *getProperty(const char *k) { auto it = props.find(k); return it == props.end() ? nullptr : it->second; }
    bool setProperty(const char *k, OSObject *o) { props[k] = o; return true; }
    bool setProperty(const char *k, bool b) { props[k] = b ? kOSBooleanTrue : nullptr; return true; }
    void release() { g_log.push_back("entry_release"); }
    IORegistryEntry *childFromPath(const char *p, const void *plane) { (void)plane; auto it = child_map.find(p); return it == child_map.end() ? nullptr : it->second; }
};

class OSIterator : public OSObject {
public:
    std::vector<IORegistryEntry *> items;
    size_t idx;
    explicit OSIterator(const std::vector<IORegistryEntry *> &v) : items(v), idx(0) {}
    OSObject *getNextObject() { return idx < items.size() ? items[idx++] : nullptr; }
    void release() { g_log.push_back("iter_release"); }
};

class IOService : public IORegistryEntry {
public:
    virtual bool start(IOService *provider) { g_log.push_back("IOService_start"); return provider != nullptr; }
    virtual void free() { g_log.push_back("IOService_free"); }
    virtual IOService *probe(IOService *provider, SInt32 *score) { (void)provider; (void)score; return this; }
    virtual bool configure(IOService *provider) { (void)provider; return true; }
    void registerService() { g_log.push_back("registerService"); }
    static void publishResource(const OSSymbol *key, OSObject *val) { (void)key; (void)val; g_log.push_back("publishResource"); }
};

class IOPlatformExpert : public IOService {
public:
    virtual bool start(IOService *provider) { if (!IOService::start(provider)) return false; return configure(provider); }
};

class IODTPlatformExpert : public IOPlatformExpert {
public:
    virtual void processTopLevel(IORegistryEntry *root) { (void)root; }
    virtual const char *deleteList(void) = 0;
    virtual const char *excludeList(void) = 0;
    virtual bool configure(IOService *provider) { processTopLevel(provider); return true; }
    virtual bool createNubs(IOService *parent, OSIterator *iter) {
        int cnt = 0;
        while (iter->getNextObject() != nullptr) cnt++;
        iter->release();
        (void)parent;
        g_log.push_back(std::string("createNubs:") + std::to_string(cnt));
        return true;
    }
    void publishNVRAM() { g_log.push_back("publishNVRAM"); }
    virtual bool getTargetName(char *n, int l) { (void)n; (void)l; return false; }
    virtual bool getProductName(char *n, int l) { (void)n; (void)l; return false; }
};

static const void *gIODTPlane = (const void *)0x1;

static inline OSIterator *IODTFindMatchingEntries(IORegistryEntry *entry, unsigned int t, const char *excl) {
    (void)t;
    std::vector<IORegistryEntry *> out;
    if (excl != nullptr) {
        std::string ex(excl);
        for (auto &kv : entry->child_map) {
            std::string probe = "'" + kv.first + "'";
            if (ex.find(probe) == std::string::npos) out.push_back(kv.second);
        }
    } else {
        for (auto &kv : entry->child_map) out.push_back(kv.second);
    }
    return new OSIterator(out);
}

class IOCPU : public IOService {
protected:
    processor_t machProcessor;
    ipi_handler_t ipi_handler;
    uint32_t _num;
    uint32_t _state;
public:
    IOCPU() : machProcessor(nullptr), ipi_handler(nullptr), _num(0), _state(0) {}
    virtual ~IOCPU() {}
    virtual bool start(IOService *provider) { g_log.push_back("IOCPU_start"); _num = 0; _state = 0; return provider != nullptr; }
    virtual void free() { g_log.push_back("IOCPU_free"); }
    virtual void setCPUNumber(UInt32 n) { _num = n; }
    virtual UInt32 getCPUNumber() const { return _num; }
    virtual void setCPUState(UInt32 s) { _state = s; }
    virtual UInt32 getCPUState() const { return _state; }
    virtual void initCPU(bool boot) = 0;
    virtual void quiesceCPU(void) = 0;
    virtual kern_return_t startCPU(vm_offset_t s, vm_offset_t a) = 0;
    virtual void haltCPU(void) = 0;
    virtual void signalCPU(IOCPU *target) { (void)target; }
    virtual const OSSymbol *getCPUName(void) = 0;
};
enum { kIOCPUStateRunning = 3 };
"""

DRIVER_CPP = r"""
#include <vector>
#include <string>
#include <cstdio>
#include "MockAll.h"

std::vector<std::string> g_log;
OSBoolean *kOSBooleanTrue = new OSBoolean();
const OSSymbol *gIOAllCPUInitializedKey = new OSSymbol("IOAllCPUInitialized");

static ml_topology_cpu_t g_cpus[8];
static ml_topology_info_t g_topo;
static int g_boot_proc_calls = 0;
static int g_completed_calls = 0;
static int g_max_cpus_calls = 0;
static int g_panic_calls = 0;
static int g_reg_calls = 0;

const ml_topology_info_t *ml_get_topology_info(void) { return &g_topo; }
int ml_get_boot_cpu_number(void) { return 0; }
int ml_get_cpu_number(uint32_t phys_id) { return (int)(phys_id / 0x100u); }
int ml_processor_register(ml_processor_info_t *in, processor_t *proc_out, ipi_handler_t *ipi_out, perfmon_interrupt_handler_func *pmi_out) {
    (void)in;
    *proc_out = (processor_t)0x1234;
    *ipi_out = nullptr;
    *pmi_out = nullptr;
    g_reg_calls++;
    g_log.push_back("ml_processor_register");
    g_boot_proc_calls++;
    g_log.push_back("processor_boot_internal");
    return KERN_SUCCESS;
}
void ml_cpu_init_completed(void) { g_completed_calls++; g_log.push_back("ml_cpu_init_completed"); }
void ml_set_max_cpus(unsigned int n) { (void)n; g_max_cpus_calls++; g_log.push_back("ml_set_max_cpus"); }
void ml_cpu_up(void) {}
int sm8150_gicv3_send_sgi1(uint64_t aff) { (void)aff; g_log.push_back("send_sgi1"); return 0; }
void panic(const char *fmt, ...) { g_panic_calls++; g_log.push_back(std::string("panic:") + fmt); }

extern "C" void *test_make_expert(void);
extern "C" bool test_expert_process(void *, void *);
extern "C" bool test_expert_start(void *, void *);
extern "C" void *test_make_cpu(void);
extern "C" void *test_cpu_probe(void *, void *);
extern "C" bool test_cpu_start(void *, void *);

static IOService *make_cpu_nub(uint32_t logical_id, uint32_t reg_val, bool with_logical = true) {
    auto *n = new IOService();
    auto *dt = new OSData(); const char dtb[4] = {'c','p','u',0}; dt->set(dtb, 4); n->setProperty("device_type", dt);
    auto *r = new OSData(); r->set(&reg_val, 4); n->setProperty("reg", r);
    if (with_logical) n->setProperty("logical-cpu-id", new OSNumber(logical_id));
    return n;
}

int main(void) {
    for (int i = 0; i < 8; i++) { g_cpus[i].cpu_id = i; g_cpus[i].phys_id = i * 0x100u; }
    g_topo.num_cpus = 1; g_topo.max_cpu_id = 0; g_topo.cpus = g_cpus; g_topo.boot_cpu = &g_cpus[0];
    bool ok = true;

    {
        void *pe = test_make_expert();
        auto *root = new IORegistryEntry();
        auto *cpus = new IORegistryEntry();
        cpus->child_map["cpu0"] = new IORegistryEntry();
        cpus->child_map["cpu1"] = new IORegistryEntry();
        root->child_map["cpus"] = cpus;
        root->child_map["serial"] = new IORegistryEntry();
        root->child_map["chosen"] = new IORegistryEntry();
        g_log.clear();
        test_expert_process(pe, root);
        bool saw_cpus = false, saw_top = false, saw_nvram = false;
        for (auto &s : g_log) {
            if (s == "createNubs:2") saw_cpus = true;
            if (s == "createNubs:1") saw_top = true;
            if (s == "publishNVRAM") saw_nvram = true;
        }
        if (!saw_cpus || !saw_top || saw_nvram) {
            printf("FAIL: processTopLevel wrong (cpus=%d top=%d nvram=%d)\n", saw_cpus, saw_top, saw_nvram);
            ok = false;
        }
        g_log.clear();
        if (!test_expert_start(pe, root)) { printf("FAIL: expert start false\n"); ok = false; }
        bool reg = false;
        for (auto &s : g_log) if (s == "registerService") reg = true;
        if (!reg) { printf("FAIL: expert start no registerService\n"); ok = false; }
    }

    {
        void *c = test_make_cpu();
        g_topo.num_cpus = 1;
        if (test_cpu_probe(c, make_cpu_nub(0, 0)) != c) { printf("FAIL: boot probe rejected\n"); ok = false; }
        if (test_cpu_probe(c, make_cpu_nub(1, 0x100)) != nullptr) { printf("FAIL: non-boot probe accepted\n"); ok = false; }
        if (test_cpu_probe(c, make_cpu_nub(0, 0, false)) != nullptr) { printf("FAIL: missing logical-id accepted\n"); ok = false; }
        g_topo.num_cpus = 8;
        if (test_cpu_probe(c, make_cpu_nub(0, 0)) != nullptr) { printf("FAIL: num_cpus=8 probe accepted\n"); ok = false; }
        g_topo.num_cpus = 1;
    }

    {
        void *c2 = test_make_cpu();
        g_log.clear();
        g_reg_calls = g_boot_proc_calls = g_completed_calls = g_max_cpus_calls = g_panic_calls = 0;
        bool st = test_cpu_start(c2, make_cpu_nub(0, 0));
        std::vector<std::string> want = {
            "IOCPU_start", "ml_processor_register", "processor_boot_internal",
            "ml_cpu_init_completed", "registerService", "publishResource", "ml_set_max_cpus"
        };
        if (!st || g_log != want) {
            printf("FAIL: start sequence mismatch st=%d got=[", st);
            for (auto &s : g_log) printf("%s,", s.c_str());
            printf("]\n");
            ok = false;
        }
        if (g_boot_proc_calls != 1 || g_completed_calls != 1 || g_max_cpus_calls != 1 || g_panic_calls != 0) {
            printf("FAIL: counters reg/boot/completed/maxcpu/panic = %d/%d/%d/%d\n", g_reg_calls, g_completed_calls, g_max_cpus_calls, g_panic_calls);
            ok = false;
        }
        void *c3 = test_make_cpu();
        g_log.clear();
        if (test_cpu_start(c3, make_cpu_nub(0, 0)) || !g_log.empty()) {
            printf("FAIL: duplicate start not blocked\n"); ok = false;
        }
    }

    if (!ok) return 1;
    printf("harness OK\n");
    return 0;
}
"""


class BootCpuWiringTest(unittest.TestCase):
    def _compile_and_run_harness(self, expert_src: str, cpu_src: str):
        cc = shutil.which("clang++") or shutil.which("g++")
        self.assertIsNotNone(cc, "C++ compiler required")
        with tempfile.TemporaryDirectory() as td:
            t = pathlib.Path(td)
            inc = t / "inc"
            inc.mkdir(parents=True, exist_ok=True)
            (inc / "MockCAbi.h").write_text(MOCK_C_ABI_H)
            (inc / "MockAll.h").write_text(MOCK_ALL_H)

            cxx_wrappers = [
                "IOKit/IOPlatformExpert.h", "IOKit/IODeviceTreeSupport.h",
                "IOKit/IOCPU.h", "IOKit/IOLib.h", "IOKit/IOService.h",
                "libkern/libkern.h", "libkern/c++/OSBoolean.h",
                "libkern/c++/OSData.h", "libkern/c++/OSNumber.h",
            ]
            for rel in cxx_wrappers:
                p = inc / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text('#pragma once\n#include "MockAll.h"\n')
            c_wrappers = {
                "pexpert/arm64/board_config.h": "#pragma once\n#define RAPHAEL 1\n",
                "cpu_topology.h": '#pragma once\n#include "MockCAbi.h"\n',
                "machine/machine_routines.h": '#pragma once\n#include "MockCAbi.h"\n',
            }
            for rel, txt in c_wrappers.items():
                p = inc / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(txt)

            wrapper_exp = expert_src + """
extern "C" void raphael_trace6(unsigned int i, unsigned int v) { (void)i; (void)v; }
extern "C" void *test_make_expert(void) { return new RaphaelPlatformExpert(); }
extern "C" bool test_expert_process(void *p, void *r) { static_cast<RaphaelPlatformExpert *>(p)->processTopLevel(static_cast<IORegistryEntry *>(r)); return true; }
extern "C" bool test_expert_start(void *p, void *r) { return static_cast<RaphaelPlatformExpert *>(p)->start(static_cast<IOService *>(r)); }
"""
            wrapper_cpu = cpu_src + """
extern "C" void *test_make_cpu(void) { return new RaphaelCPU(); }
extern "C" void *test_cpu_probe(void *c, void *n) { return static_cast<RaphaelCPU *>(c)->probe(static_cast<IOService *>(n), nullptr); }
extern "C" bool test_cpu_start(void *c, void *n) { return static_cast<RaphaelCPU *>(c)->start(static_cast<IOService *>(n)); }
"""
            (t / "expert_wrap.cpp").write_text(wrapper_exp)
            (t / "cpu_wrap.cpp").write_text(wrapper_cpu)
            (t / "driver.cpp").write_text(DRIVER_CPP)

            cmd = [
                cc, "-std=c++17", "-Wall", "-Wextra", "-Werror", "-O1",
                f"-I{inc}", str(t / "expert_wrap.cpp"), str(t / "cpu_wrap.cpp"), str(t / "driver.cpp"),
                "-o", str(t / "harness"),
            ]
            comp = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            run = None
            if comp.returncode == 0:
                run = subprocess.run([str(t / "harness")], capture_output=True, text=True, timeout=30)
            return comp, run

    def test_01_series_and_patch_shape(self):
        lines = [l.strip() for l in SERIES_PATH.read_text().splitlines() if l.strip() and not l.lstrip().startswith("#")]
        self.assertEqual(len(lines), 22)
        self.assertEqual(lines[-3], C0015_REL)
        self.assertEqual(lines[-2], "core/0020-add-exp47-boot-cpu-and-timer-dual-count-guard-probes.patch")
        self.assertEqual(lines[-1], "core/0021-add-built-in-libpthread-kernel-provider-for-raphael.patch")
        lic = (PATCH_DIR / (C0015_REL + ".license")).read_text()
        self.assertIn("SPDX-License-Identifier: APSL-2.0", lic)
        ptxt = (PATCH_DIR / C0015_REL).read_text()
        self.assertIn("Subject: [PATCH] core: register raphael boot CPU and set max cpus", ptxt)
        pairs = re.findall(r"^diff --git a/(\S+) b/(\S+)$", ptxt, re.M)
        rels = {b for a, b in pairs}
        self.assertEqual(rels, {
            "iokit/Kernel/IOCPU.cpp",
            "iokit/Kernel/RaphaelCPU.cpp",
            "iokit/Kernel/RaphaelPlatformExpert.cpp",
            "iokit/KernelConfigTables.cpp",
            "iokit/conf/files",
            "osfmk/arm64/machine_routines.c",
            "osfmk/arm64/sleh.c",
            "pexpert/arm/pe_fiq.c",
        })
        self.assertNotIn("17a60000", ptxt.lower())
        self.assertNotIn("/home/", ptxt)
        self.assertNotIn("/Users/", ptxt)

    def test_02_cpp_mock_harness_baseline(self):
        with tempfile.TemporaryDirectory() as td:
            expert_src, cpu_src = _reconstruct_sources(pathlib.Path(td))
        comp, run = self._compile_and_run_harness(expert_src, cpu_src)
        self.assertEqual(comp.returncode, 0, f"compile failed:\n{comp.stderr}")
        self.assertIsNotNone(run)
        self.assertEqual(run.returncode, 0, f"stdout={run.stdout}\nstderr={run.stderr}")
        self.assertIn("harness OK", run.stdout)

    def test_03_cpus_boot_arg_and_debug_profile(self):
        subs = tomllib.loads((ROOT / "kernel/subsystems/cpu/manifest.toml").read_text())
        boot_args = subs.get("boot_args", [])
        matches = [b for b in boot_args if b.get("name") == "cpus"]
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0]["kind"], "debug-only")
        self.assertEqual(matches[0]["default"], "1")
        dbg = tomllib.loads((ROOT / "boards/profiles/debug.toml").read_text())
        daily = tomllib.loads((ROOT / "boards/profiles/daily.toml").read_text())
        self.assertEqual(dbg["bootargs"], ["cpus"])
        self.assertEqual(daily["bootargs"], [])
        with tempfile.TemporaryDirectory() as td:
            out = pathlib.Path(td) / "cfg.h"
            cp = subprocess.run(
                ["python3", str(ROOT / "boot/darwin/config.py"), "generate", "--output", str(out)],
                cwd=ROOT, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(cp.returncode, 0, cp.stderr)
            hdr = out.read_text()
            self.assertIn('{ .name = "debug", .bootargs_count = 1u },', hdr)
            self.assertIn('{ .name = "daily", .bootargs_count = 0u },', hdr)
            self.assertIn("cpus=1", hdr)

    def test_04_sgi1r_packing_and_freestanding_nm(self):
        cc = shutil.which("clang") or shutil.which("cc")
        self.assertIsNotNone(cc)
        mod_dir = ROOT / "drivers/soc/sm8150/platform"
        src_c = mod_dir / "src/sm8150_gicv3.c"
        hdr_inc = mod_dir / "include"
        cases = []
        for k in range(8):
            aff = k * 0x100
            tlist = 1 << (aff & 0xF)
            aff1 = ((aff >> 8) & 0xFF) << 16
            aff2 = ((aff >> 16) & 0xFF) << 32
            rs = ((aff >> 4) & 0xF) << 44
            aff3 = ((aff >> 24) & 0xFF) << 48
            exp = tlist | aff1 | (1 << 24) | aff2 | rs | aff3
            cases.append((aff, exp))
        with tempfile.TemporaryDirectory() as td:
            t = pathlib.Path(td)
            arr = ",\n".join(f"{{{hex(a)}ULL, {hex(e)}ULL}}" for a, e in cases)
            harness = f"""
#include <stdint.h>
#include <stdio.h>
#include "sm8150_gicv3.h"
struct pair {{ uint64_t aff; uint64_t want; }};
int main(void) {{
    struct pair p[] = {{{arr}}};
    for (unsigned i = 0; i < sizeof(p)/sizeof(p[0]); i++) {{
        uint64_t got = sm8150_gicv3_sgi1r_value(p[i].aff, 1u);
        if (got != p[i].want) {{ printf("FAIL: SGI1R mismatch idx %u\\n", i); return 1; }}
    }}
    printf("sgi1r OK\\n");
    return 0;
}}
"""
            (t / "sgih.c").write_text(harness)
            exe = t / "sgih"
            cp = subprocess.run([cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-O2", f"-I{hdr_inc}", str(src_c), str(t / "sgih.c"), "-o", str(exe)], capture_output=True, text=True)
            self.assertEqual(cp.returncode, 0, cp.stderr)
            run = subprocess.run([str(exe)], capture_output=True, text=True, timeout=10)
            self.assertEqual(run.returncode, 0, run.stdout)

            obj = t / "gic.o"
            nm_env = dict(os.environ, LC_ALL="C")
            cp2 = subprocess.run([cc, "-std=c11", "-Wall", "-Wextra", "-Werror", "-fno-builtin", "-ffreestanding", "-O2", f"-I{hdr_inc}", "-c", str(src_c), "-o", str(obj)], capture_output=True, text=True, env=nm_env)
            self.assertEqual(cp2.returncode, 0, cp2.stderr)
            nm = subprocess.run(["nm", "-u", str(obj)], capture_output=True, text=True)
            undef = [l for l in nm.stdout.splitlines() if l.strip()]
            self.assertEqual(undef, [], f"unexpected undefined symbols: {undef}")

    def test_05_sgi1_xnu_glue_and_iocpu_hooks_wired(self):
        gx = (ROOT / "drivers/soc/sm8150/platform/src/sm8150_gicv3_xnu.c").read_text()
        for sym in ("sm8150_gicv3_enable_ipi_sgi1", "sm8150_gicv3_send_sgi1", "ICC_SGI1R_EL1", "dsb ishst"):
            self.assertIn(sym, gx)
        ptxt = (PATCH_DIR / C0015_REL).read_text()
        m = re.search(r"diff --git a/iokit/Kernel/IOCPU\.cpp.*?(?=\ndiff --git |\Z)", ptxt, re.S)
        self.assertIsNotNone(m)
        sec = m.group(0)
        plus = "\n".join(l[1:] for l in sec.splitlines() if l.startswith("+") and not l.startswith("+++"))
        self.assertIn("raphael_pe_send_ipi1", plus)
        self.assertNotIn("IOCPU *targetCPU = (IOCPU *)target;", plus)
        self.assertIn("else if (r_intid == 1u)", ptxt)
        self.assertIn("cpu_signal_handler();", ptxt)
        self.assertIn("sm8150_gicv3_enable_ipi_sgi1();", ptxt)
        self.assertIn("> topology_info.num_cpus", ptxt)
        self.assertIn("\tsourceCPU->signalCPU(targetCPU);", sec)
        self.assertIn("extern void cpu_signal_handler(void);", ptxt)
        self.assertNotIn("<cpu_topology.h>", ptxt)

    def test_06_mutation_negatives(self):
        with tempfile.TemporaryDirectory() as td:
            expert_src, cpu_src = _reconstruct_sources(pathlib.Path(td))

        old1 = "ml_set_max_cpus(topology->max_cpu_id + 1);"
        assert cpu_src.count(old1) == 1
        old2 = "\tml_cpu_init_completed();\n"
        assert cpu_src.count(old2) == 1
        tmp_tok = "\t__order_swap_marker__;\n"
        s2 = cpu_src.replace(old2, tmp_tok, 1).replace(old1, old2.strip("\n"), 1).replace(tmp_tok, old1, 1)
        old4 = "topology->num_cpus != 1 ||"
        assert cpu_src.count(old4) == 1
        old5 = "	if (root == NULL) {\n		return;\n	}\n"
        assert expert_src.count(old5) == 1
        old6 = "	createNubs(this, IODTFindMatchingEntries(cpus, kIODTExclusive, NULL));"
        assert expert_src.count(old6) == 1

        mutations = [
            ("no_ml_set_max_cpus", expert_src, cpu_src.replace(old1, "(void)topology;", 1)),
            ("order_swap", expert_src, s2),
            ("allow_multi_cpu_topo", expert_src, cpu_src.replace(old4, "", 1)),
            ("expert_publish_nvram", expert_src.replace(old5, old5 + "\tpublishNVRAM();\n", 1), cpu_src),
            ("skip_cpus_nubs", expert_src.replace(old6, "(void)cpus;", 1), cpu_src),
        ]

        for name, e_src, c_src in mutations:
            with self.subTest(mutation=name):
                comp, run = self._compile_and_run_harness(e_src, c_src)
                self.assertEqual(comp.returncode, 0, f"mutation {name} failed to compile (invalid negative): {comp.stderr[:500]}")
                self.assertIsNotNone(run)
                self.assertNotEqual(run.returncode, 0, f"mutation {name} unexpectedly passed harness")
                self.assertIn("FAIL", run.stdout + run.stderr, f"mutation {name} missing FAIL output")


if __name__ == "__main__":
    unittest.main()
